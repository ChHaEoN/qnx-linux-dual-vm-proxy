// sdv_scene_node.cpp -- the QM feed's live sender: six Autoware topics to one QCQ1 datagram every 50 ms (sdv/scenenode;
// sdv/cluster/QM-FEED.md).
//
//     sdv_scene_node --map-file F --pack P --bind A --to A [--to2 A] --utc-offset-min N
//     sdv_scene_node --sources        the digest of the sources it was built from
//
// The rclcpp shim over scene_core, as sdv-scene-send is its shim over a recording: the options, their refusals, the
// sockets and the line of counts are that sender's (sdv/cpp/scene). Every rule of what is shown is scene_core's. Here are
// the subscriptions, each message's fields as scene_core's plain structs, its arrival on the monotonic clock, and the end.
//
// THE NODE. sdv_scene_node subscribes to the topics of run() and publishes nothing: no topic of its own, no /rosout, no
// /parameter_events, no parameter service. The four streams are asked for BEST_EFFORT, VOLATILE, KEEP_LAST 1, which every
// publisher's offer meets and which never makes a publisher repeat or wait; the route and its state are latched, so they
// are asked for RELIABLE, TRANSIENT_LOCAL, KEEP_LAST 1.
//
// THE THREADS. The main thread sends and calls nothing of ROS after the start. Each subscription has a thread and an
// executor of its own, so that a message that takes long to read delays neither the sending nor another topic. The scene
// is behind one lock, held for one tick or for one converted message of bounded size. An exception out of a callback or
// an executor is counted, and that thread goes on.
//
// THE ORDER OF THE LATCHED TWO. ARRIVED counts for a route only when it came after it (README N2). A node that starts late
// gets both at once and in any order, so it goes by the order in which they were published (the writers' source
// timestamps, compared with each other only): tell_state().
//
// Exit status: 0 on SIGINT or SIGTERM, after one line of counts on stdout; 1 a refusal before anything is sent, or a
// failure; 2 a command line not of the form above. Both signals are taken from main()'s first line on. No line of its own
// holds an address, a path or a value.
#include <arpa/inet.h>
#include <netinet/in.h>
#include <sys/socket.h>
#include <sys/timex.h>
#include <unistd.h>

#include <algorithm>
#include <atomic>
#include <cerrno>
#include <cmath>
#include <csignal>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <limits>
#include <map>
#include <memory>
#include <mutex>
#include <optional>
#include <string>
#include <thread>
#include <utility>
#include <vector>

#include "autoware_adapi_v1_msgs/msg/route_state.hpp"
#include "autoware_internal_msgs/msg/mission_remaining_distance_time.hpp"
#include "autoware_perception_msgs/msg/detected_objects.hpp"
#include "autoware_planning_msgs/msg/lanelet_route.hpp"
#include "autoware_planning_msgs/msg/trajectory.hpp"
#include "nav_msgs/msg/odometry.hpp"
#include "rclcpp/rclcpp.hpp"
#include "rosgraph_msgs/msg/clock.hpp"
#include "scene_core.hpp"
#include "sdvcpp/clock.hpp"
#include "sdvcpp/fs.hpp"
#include "sdvcpp/sha256.hpp"

#ifndef SDV_SCENENODE_SOURCES
#error "SDV_SCENENODE_SOURCES names the sources digest (build_image.py passes it)"
#endif

namespace {

namespace scene = sdv::scene;
using autoware_adapi_v1_msgs::msg::RouteState;
using autoware_internal_msgs::msg::MissionRemainingDistanceTime;
using autoware_perception_msgs::msg::DetectedObject;
using autoware_perception_msgs::msg::DetectedObjects;
using autoware_perception_msgs::msg::Shape;
using autoware_planning_msgs::msg::LaneletRoute;
using autoware_planning_msgs::msg::Trajectory;
using nav_msgs::msg::Odometry;
using rosgraph_msgs::msg::Clock;

static_assert(RouteState::SET == scene::ROUTE_SET && RouteState::ARRIVED == scene::ROUTE_ARRIVED);

constexpr std::int64_t NS_PER_MS = 1000000, TICK_NS = 50 * NS_PER_MS;
constexpr std::size_t MAP_FILE_MAX_BYTES = std::size_t{256} << 20;   // design
constexpr std::size_t LANES_MAX = 4096, POINTS_MAX = 4096, ITEMS_MAX = 512;    // design: what one tick may go through
constexpr std::uint16_t PORT = 7194;
constexpr double UNIT_TOL = 0.01;                                    // design: how far a rotation's squared length may be off 1
constexpr double NAN_D = std::numeric_limits<double>::quiet_NaN();
const char* const USAGE = "usage: sdv_scene_node --map-file F --pack P --bind A --to A [--to2 A] --utc-offset-min N\n";

volatile std::sig_atomic_t stop = 0;
void on_signal(int) { stop = 1; }

struct Refused {
    int status;
    std::string why;
};

// --- the messages as scene_core's structs -------------------------------------------------------------------------------

// The heading of a rotation; a NaN, which scene_core leaves out, when it is not one (all zero, say).
double yaw_of(const geometry_msgs::msg::Quaternion& q) {
    const double n = q.w * q.w + q.x * q.x + q.y * q.y + q.z * q.z;
    if (!(std::fabs(n - 1.0) <= UNIT_TOL)) return NAN_D;
    return std::atan2(2.0 * (q.w * q.z + q.x * q.y), q.w * q.w + q.x * q.x - q.y * q.y - q.z * q.z);
}

scene::PoseMsg pose_of(const Odometry& m) {
    const auto& p = m.pose.pose;
    return {m.header.frame_id, p.position.x, p.position.y, yaw_of(p.orientation), m.twist.twist.linear.x, m.twist.twist.angular.z};
}

// One of too many lanes keeps its id and loses the lanes: the route is known, no place, turn or limit on it is.
scene::RouteMsg route_of(const LaneletRoute& m, bool& too_large) {
    scene::RouteMsg r;
    r.frame = m.header.frame_id;
    r.key.assign(m.uuid.uuid.begin(), m.uuid.uuid.end());
    if (r.key.find_first_not_of('\0') == std::string::npos) {        // no uuid: the header's stamp in its place
        r.key.clear();
        for (const std::uint32_t v : {static_cast<std::uint32_t>(m.header.stamp.sec), m.header.stamp.nanosec})
            for (int i = 0; i < 4; ++i) r.key += static_cast<char>(v >> (8 * i) & 0xFF);
    }
    too_large = m.segments.size() > LANES_MAX;
    if (!too_large)
        for (const auto& s : m.segments) r.lanes.push_back(s.preferred_primitive.id);
    r.goal_x = m.goal_pose.position.x;
    r.goal_y = m.goal_pose.position.y;
    return r;
}

// One of too many points is a path of none: there is no path, and not the one before it.
scene::PathMsg path_of(const Trajectory& m, bool& too_large) {
    scene::PathMsg p;
    p.frame = m.header.frame_id;
    too_large = m.points.size() > POINTS_MAX;
    if (!too_large)
        for (const auto& t : m.points) p.points.emplace_back(t.pose.position.x, t.pose.position.y);
    return p;
}

// The most probable class; "unknown" where none is given. A polygon's size is in its footprint and not in its dimensions,
// so it has none here.
scene::ObjectMsg object_of(const DetectedObject& o) {
    scene::ObjectMsg out;
    float best = -1.0F;
    for (const auto& c : o.classification)
        if (c.probability > best) {
            best = c.probability;
            out.label = c.label;
        }
    const auto& p = o.kinematics.pose_with_covariance.pose;
    const bool sized = o.shape.type == Shape::BOUNDING_BOX || o.shape.type == Shape::CYLINDER;
    out.x = p.position.x;
    out.y = p.position.y;
    out.yaw = yaw_of(p.orientation);
    out.length = sized ? o.shape.dimensions.x : NAN_D;
    out.width = sized ? o.shape.dimensions.y : NAN_D;
    out.height = sized ? o.shape.dimensions.z : NAN_D;
    return out;
}

// One of too many objects is one object the wire cannot hold: the cut bit and no section, since a count of 0 would say
// "sees nothing".
scene::ObjectsMsg objects_of(const DetectedObjects& m, bool& too_large) {
    scene::ObjectsMsg out;
    out.frame = m.header.frame_id;
    too_large = m.objects.size() > ITEMS_MAX;
    if (too_large) {
        out.items.emplace_back();
        out.items.back().x = NAN_D;
    } else {
        for (const auto& o : m.objects) out.items.push_back(object_of(o));
    }
    return out;
}

// --- the scene and its lock ---------------------------------------------------------------------------------------------

class Feed {
public:
    Feed(scene::Pack pack, int utc_offset_min) : scene_(std::move(pack), utc_offset_min) {}

    void on_pose(std::int64_t at, const Odometry& m) {
        const scene::PoseMsg p = pose_of(m);
        const std::lock_guard<std::mutex> hold(lock_);
        scene_.on_pose(at, p);
    }
    void on_path(std::int64_t at, const Trajectory& m) {
        bool too_large = false;
        const scene::PathMsg p = path_of(m, too_large);
        const std::lock_guard<std::mutex> hold(lock_);
        too_large_ += too_large;
        scene_.on_path(at, p);
    }
    void on_objects(std::int64_t at, const DetectedObjects& m) {
        bool too_large = false;
        const scene::ObjectsMsg o = objects_of(m, too_large);
        const std::lock_guard<std::mutex> hold(lock_);
        too_large_ += too_large;
        scene_.on_objects(at, o);
    }
    void on_remaining(std::int64_t at, const MissionRemainingDistanceTime& m) {
        const std::lock_guard<std::mutex> hold(lock_);
        scene_.on_remaining(at, scene::RemainingMsg{m.remaining_distance, m.remaining_time});
    }
    void on_clock(std::int64_t at, const Clock& m) {
        const std::lock_guard<std::mutex> hold(lock_);
        scene_.on_clock(at, std::int64_t{m.clock.sec} * 1000000000 + m.clock.nanosec);
    }
    // published: the writer's source timestamp
    void on_route(std::int64_t at, std::int64_t published, const LaneletRoute& m) {
        bool too_large = false;
        const scene::RouteMsg r = route_of(m, too_large);
        const std::uint32_t id = scene::route_id_of(r.key, r.lanes);
        const std::lock_guard<std::mutex> hold(lock_);
        too_large_ += too_large;
        if (route_ && route_->id == id) return;          // the same route sent again, which scene_core ignores too
        scene_.on_route(at, r);
        route_ = Route{id, at, published};
        tell_state();
    }
    void on_route_state(std::int64_t at, std::int64_t published, const RouteState& m) {
        const std::lock_guard<std::mutex> hold(lock_);
        state_ = State{m.state, at, published};
        tell_state();
    }

    std::string tick() {
        const bool synced = clock_synced();
        const std::lock_guard<std::mutex> hold(lock_);
        return scene_.tick(sdv::clock::mono_ns(), sdv::clock::wall_ns(), synced);
    }
    scene::Counts counts() {
        const std::lock_guard<std::mutex> hold(lock_);
        return scene_.counts();
    }
    std::uint64_t too_large() {
        const std::lock_guard<std::mutex> hold(lock_);
        return too_large_;
    }

private:
    struct Route {
        std::uint32_t id;
        std::int64_t at, published;
    };
    struct State {
        int state;
        std::int64_t at, published;
    };

    // The state held, told to scene_core as arrived after the route when it was published after it, else as before it.
    void tell_state() {
        if (!state_) return;
        std::int64_t at = state_->at;
        if (route_) at = state_->published >= route_->published ? std::max(at, route_->at) : route_->at - 1;
        scene_.on_route_state(at, state_->state);
    }

    // The kernel's word on the wall clock. No answer counts as not synchronised, and the arrival time is left out.
    static bool clock_synced() {
        timex t{};
        const int rc = ::adjtimex(&t);
        return rc >= 0 && rc != TIME_ERROR && (t.status & STA_UNSYNC) == 0;
    }

    std::mutex lock_;
    scene::Scene scene_;
    std::optional<Route> route_;
    std::optional<State> state_;
    std::uint64_t too_large_ = 0;
};

// --- ROS ----------------------------------------------------------------------------------------------------------------

// The node, its subscriptions and their threads, from construction to destruction.
class Listener {
public:
    explicit Listener(const char* program) {
        rclcpp::InitOptions init;
        init.auto_initialize_logging(false);             // no log file
        rclcpp::init(1, &program, init, rclcpp::SignalHandlerOptions::None);
        node_ = std::make_shared<rclcpp::Node>("sdv_scene_node", rclcpp::NodeOptions()
                                                                     .use_global_arguments(false)
                                                                     .enable_rosout(false)
                                                                     .start_parameter_services(false)
                                                                     .start_parameter_event_publisher(false)
                                                                     .parameter_overrides({{"start_type_description_service", false}}));
    }
    ~Listener() {
        rclcpp::shutdown();                              // ends every spin, one that has not begun included
        for (std::thread& t : threads_) t.join();
    }
    Listener(const Listener&) = delete;
    Listener& operator=(const Listener&) = delete;

    // on(arrival, source timestamp, message), on a thread of this subscription's own.
    template <class Msg, class On>
    void listen(const char* topic, const rclcpp::QoS& qos, On on) {
        const auto group = node_->create_callback_group(rclcpp::CallbackGroupType::MutuallyExclusive, false);
        rclcpp::SubscriptionOptions options;
        options.callback_group = group;
        subscriptions_.push_back(node_->create_subscription<Msg>(
            topic, qos,
            [this, on](const Msg& m, const rclcpp::MessageInfo& info) {
                const std::int64_t at = sdv::clock::mono_ns();
                try {
                    on(at, static_cast<std::int64_t>(info.get_rmw_message_info().source_timestamp), m);
                } catch (const std::exception&) {
                    ++failed_;
                }
            },
            options));
        const auto executor = std::make_shared<rclcpp::executors::SingleThreadedExecutor>();
        executor->add_callback_group(group, node_->get_node_base_interface());
        threads_.emplace_back([this, executor] {
            while (rclcpp::ok()) {
                try {
                    executor->spin();
                } catch (const std::exception&) {
                    ++failed_;
                    sdv::clock::sleep_ns(TICK_NS);       // a fault that stays must not take the processor
                }
            }
        });
    }
    std::uint64_t failed() const { return failed_; }

private:
    rclcpp::Node::SharedPtr node_;
    std::vector<rclcpp::SubscriptionBase::SharedPtr> subscriptions_;
    std::vector<std::thread> threads_;
    std::atomic<std::uint64_t> failed_{0};
};

// --- the command line and the destinations: sdv_scene_send.cpp's ----------------------------------------------------------

std::string read_file(const std::string& path, const char* what, std::size_t max_bytes) {
    std::string out;
    const sdv::fs::ReadError e = sdv::fs::read_regular(path, max_bytes, out);
    if (e != sdv::fs::ReadError::None) throw Refused{1, std::string(what) + ": " + sdv::fs::read_error_name(e)};
    return out;
}

// A decimal of one to five digits with no leading zero, or nullopt.
std::optional<int> small_decimal(const std::string& s) {
    if (s.empty() || s.size() > 5 || s.find_first_not_of("0123456789") != std::string::npos || (s.size() > 1 && s[0] == '0'))
        return std::nullopt;
    return std::stoi(s);
}

// An IPv4 literal in loopback or RFC 1918, in host order.
std::uint32_t address_of(const std::string& option, const std::string& s) {
    std::uint32_t ip = 0;
    std::size_t from = 0;
    for (int part = 0; part < 4; ++part) {
        const std::size_t dot = part < 3 ? s.find('.', from) : s.size();
        const auto v = dot == std::string::npos ? std::nullopt : small_decimal(s.substr(from, dot - from));
        if (!v || *v > 255) throw Refused{2, option + ": not an IPv4 literal in loopback or RFC 1918"};
        ip = ip << 8 | static_cast<std::uint32_t>(*v);
        from = dot + 1;
    }
    if (ip >> 24 != 127 && ip >> 24 != 10 && ip >> 20 != 0xAC1 && ip >> 16 != 0xC0A8)
        throw Refused{2, option + ": not an IPv4 literal in loopback or RFC 1918"};
    return ip;
}

std::map<std::string, std::string> options_of(int argc, char** argv) {
    std::map<std::string, std::string> out;
    const std::vector<std::string> known = {"--map-file", "--pack", "--bind", "--to", "--utc-offset-min", "--to2"};
    for (int i = 1; i < argc; i += 2) {
        bool taken = false;
        for (const std::string& k : known) taken = taken || k == argv[i];
        if (!taken || i + 1 >= argc || !out.emplace(argv[i], argv[i + 1]).second) throw Refused{2, "an unknown, repeated or unfinished option"};
    }
    for (std::size_t i = 0; i + 1 < known.size(); ++i)
        if (out.count(known[i]) == 0) throw Refused{2, known[i] + " is required"};
    return out;
}

struct Destination {
    const char* option;
    sockaddr_in from{}, to{};
    int fd = -1;
    std::uint64_t sent = 0, failed = 0;

    Destination(const char* name, std::uint32_t bind_ip, std::uint32_t to_ip) : option(name) {
        from.sin_family = to.sin_family = AF_INET;
        from.sin_addr.s_addr = htonl(bind_ip);
        to.sin_addr.s_addr = htonl(to_ip);
        to.sin_port = htons(PORT);
    }
    bool open() {
        if (fd >= 0) return true;
        const int s = ::socket(AF_INET, SOCK_DGRAM | SOCK_CLOEXEC | SOCK_NONBLOCK, 0);
        if (s < 0) return false;
        if (::bind(s, reinterpret_cast<const sockaddr*>(&from), sizeof from) != 0 ||
            ::connect(s, reinterpret_cast<const sockaddr*>(&to), sizeof to) != 0) {
            ::close(s);
            return false;
        }
        fd = s;
        return true;
    }
    void send(const std::string& b) {
        bool good = open();
        if (good) {
            ssize_t n = ::send(fd, b.data(), b.size(), 0);
            // a refusal here is an earlier datagram's, reported now: this one was not sent yet
            if (n < 0 && errno == ECONNREFUSED) {
                ++failed;
                --sent;
                n = ::send(fd, b.data(), b.size(), 0);
            }
            good = n == static_cast<ssize_t>(b.size());
        }
        ++(good ? sent : failed);
    }
};

int run(int argc, char** argv) {
    const std::map<std::string, std::string> opt = options_of(argc, argv);
    const std::uint32_t bind_ip = address_of("--bind", opt.at("--bind"));
    std::vector<Destination> to;
    to.emplace_back("--to", bind_ip, address_of("--to", opt.at("--to")));
    if (opt.count("--to2") != 0) {
        to.emplace_back("--to2", bind_ip, address_of("--to2", opt.at("--to2")));
        if (to[0].to.sin_addr.s_addr == to[1].to.sin_addr.s_addr) throw Refused{2, "--to2 is --to"};
    }
    const std::string& offset = opt.at("--utc-offset-min");
    const bool west = offset[0] == '-';
    const auto minutes = small_decimal(offset.substr(west ? 1 : 0));
    if (!minutes || *minutes > (west ? 720 : 840)) throw Refused{2, "--utc-offset-min: not whole minutes in -720..840"};

    scene::Pack pack;
    const int refusal = scene::open_pack(read_file(opt.at("--pack"), "the pack", scene::PACK_MAX_BYTES), pack);
    if (refusal != 0) throw Refused{1, "the pack: refused by rule " + std::to_string(refusal)};
    if (scene::map_id_of(sdv::sha256_hex(read_file(opt.at("--map-file"), "the map file", MAP_FILE_MAX_BYTES))) != pack.map_id)
        throw Refused{1, "the pack was not made from this map file"};
    bool any = false;
    for (Destination& d : to) any = d.open() || any;
    if (!any) throw Refused{1, "no destination's socket could be opened from --bind"};

    Feed feed(std::move(pack), west ? -*minutes : *minutes);
    std::uint64_t missed = 0, failed = 0;
    {
        Listener ros(argv[0]);
        const auto stream = rclcpp::QoS(rclcpp::KeepLast(1)).best_effort().durability_volatile();
        const auto latched = rclcpp::QoS(rclcpp::KeepLast(1)).reliable().transient_local();
        ros.listen<Odometry>("/localization/kinematic_state", stream,
                             [&feed](auto at, auto, const Odometry& m) { feed.on_pose(at, m); });
        ros.listen<LaneletRoute>("/planning/mission_planning/route", latched,
                                 [&feed](auto at, auto published, const LaneletRoute& m) { feed.on_route(at, published, m); });
        ros.listen<RouteState>("/api/routing/state", latched,
                               [&feed](auto at, auto published, const RouteState& m) { feed.on_route_state(at, published, m); });
        ros.listen<MissionRemainingDistanceTime>(
            "/planning/mission_remaining_distance_time", stream,
            [&feed](auto at, auto, const MissionRemainingDistanceTime& m) { feed.on_remaining(at, m); });
        ros.listen<Trajectory>("/planning/trajectory", stream, [&feed](auto at, auto, const Trajectory& m) { feed.on_path(at, m); });
        ros.listen<DetectedObjects>("/perception/object_recognition/detection/objects", stream,
                                    [&feed](auto at, auto, const DetectedObjects& m) { feed.on_objects(at, m); });
        ros.listen<Clock>("/clock", stream, [&feed](auto at, auto, const Clock& m) { feed.on_clock(at, m); });

        const std::int64_t start = sdv::clock::mono_ns();
        for (std::int64_t tick = 0; stop == 0;) {
            const std::int64_t due = start + tick * TICK_NS, now = sdv::clock::mono_ns();
            if (now < due) {
                sdv::clock::sleep_ns(due - now);
                continue;
            }
            const std::string datagram = feed.tick();
            for (Destination& d : to) d.send(datagram);
            const std::int64_t following = (now - start) / TICK_NS + 1;          // a tick that was missed is not made up for
            missed += static_cast<std::uint64_t>(following - tick - 1);
            tick = following;
        }
        failed = ros.failed();
    }
    const scene::Counts c = feed.counts();
    std::string line = "sdv_scene_node: datagrams " + std::to_string(c.datagrams);
    for (const Destination& d : to)
        line += std::string(", ") + d.option + " sent " + std::to_string(d.sent) + " failed " + std::to_string(d.failed);
    line += ", ticks missed " + std::to_string(missed) + ", wrong frame " + std::to_string(c.wrong_frame) + ", out of range " +
            std::to_string(c.out_of_range) + ", off the route " + std::to_string(c.off_route) + ", cut " + std::to_string(c.cut) +
            ", too large " + std::to_string(feed.too_large()) + ", exceptions " + std::to_string(failed) + "\n";
    std::fwrite(line.data(), 1, line.size(), stdout);
    return 0;
}

}  // namespace

int main(int argc, char** argv) {
    struct sigaction sa {};                              // first: a container's first process ignores a signal it does not take
    sa.sa_handler = on_signal;
    ::sigaction(SIGINT, &sa, nullptr);
    ::sigaction(SIGTERM, &sa, nullptr);
    if (argc == 2 && std::strcmp(argv[1], "--sources") == 0) {
        std::printf("%s\n", SDV_SCENENODE_SOURCES);
        return 0;
    }
    try {
        return run(argc, argv);
    } catch (const Refused& e) {
        std::fprintf(stderr, "%ssdv_scene_node: %s\n", e.status == 2 ? USAGE : "", e.why.c_str());
        return e.status;
    } catch (const std::exception&) {                    // its words are ROS's and may name a path
        std::fputs("sdv_scene_node: fatal: ROS did not start, or the sending failed\n", stderr);
        return 1;
    }
}
