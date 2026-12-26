// sdv_backup_node.cpp -- the cluster's backup source where the platform is fed from the driving stack's topics (sdv/scenenode).
//
//     sdv_backup_node --bind A --to A [--port 7193]
//     sdv_backup_node --sources  the digest of the sources it was built from
//
// sdv-cluster-backup (sdv/cpp/clbackup) reads the speed and the gear off the CAN bus, which carries nothing in such a run. This
// node reads them off the vehicle's own two reports and sends the same datagram, QCB1, one each 100 ms, with nothing of the first
// path between: no feeder, no databroker. Which of the two sources a value came from the cluster cannot tell; run one of them.
//
// The rules are clbackup_core's, unchanged: a report is given to it as the frame of slice.dbc that would carry it, with the time its
// writer sent it (DDS's source timestamp, on this host's own clock) where the frame has the kernel's. So a report that waited is as
// old as it is, a value is absent after 250 ms, and a report slice.dbc has no form for is counted and taken for none.
//
// It publishes nothing. One thread. Exit status: 0 on SIGINT or SIGTERM, with one line of counts; 1 a failure; 2 a command line not
// of the form above. No line names an argument's value. The line of counts also says the most publishers each topic
// had at once: with more than one the value sent is whichever came last.
#include <arpa/inet.h>
#include <netinet/in.h>
#include <sys/socket.h>
#include <unistd.h>

#include <algorithm>
#include <chrono>
#include <cinttypes>
#include <cmath>
#include <csignal>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <map>
#include <memory>
#include <optional>
#include <stdexcept>
#include <string>

#include "autoware_vehicle_msgs/msg/gear_report.hpp"
#include "autoware_vehicle_msgs/msg/velocity_report.hpp"
#include "clbackup_core.hpp"
#include "rclcpp/rclcpp.hpp"
#include "sdvcpp/clock.hpp"

#ifndef SDV_SCENENODE_SOURCES
#error "SDV_SCENENODE_SOURCES names the sources digest (build_image.py passes it)"
#endif

namespace {

namespace backup = sdv::clbackup;
using autoware_vehicle_msgs::msg::GearReport;
using autoware_vehicle_msgs::msg::VelocityReport;

volatile std::sig_atomic_t stop = 0;
void on_signal(int) { stop = 1; }

// The frame of a speed. A value outside its 16 bits, or none, has no form: a length that no frame has.
backup::Frame frame_of(const VelocityReport& m) {
    backup::Frame f;
    const double raw = std::nearbyint(static_cast<double>(m.longitudinal_velocity) * 1000.0 / backup::MMS_PER_RAW);
    f.id = backup::SPEED_ID;
    if (!(raw >= INT16_MIN && raw <= INT16_MAX)) return f;
    const auto u = static_cast<std::uint16_t>(static_cast<std::int16_t>(raw));
    f.len = backup::CAN_LENGTH;
    f.data[backup::SPEED_OFFSET] = static_cast<std::uint8_t>(u);
    f.data[backup::SPEED_OFFSET + 1] = static_cast<std::uint8_t>(u >> 8);
    return f;
}

// The frame of a gear, as sdv/rosvss/mapping.py's gear_value has it on the first path: 1 forward, -1 back, else 0.
backup::Frame frame_of(const GearReport& m) {
    backup::Frame f;
    int gear = 0;
    f.id = backup::GEAR_ID;
    if ((m.report >= GearReport::DRIVE && m.report <= GearReport::DRIVE_18) || m.report == GearReport::LOW || m.report == GearReport::LOW_2)
        gear = 1;
    else if (m.report == GearReport::REVERSE || m.report == GearReport::REVERSE_2)
        gear = -1;
    else if (m.report != GearReport::NONE && m.report != GearReport::NEUTRAL && m.report != GearReport::PARK)
        return f;
    f.len = backup::CAN_LENGTH;
    f.data[backup::GEAR_OFFSET] = static_cast<std::uint8_t>(gear);
    return f;
}

// Every report that waits in s, into the core.
template <typename M>
void take_all(rclcpp::Subscription<M>& s, backup::Core& core) {
    M m;
    rclcpp::MessageInfo info;
    while (s.take(m, info)) {
        backup::Frame f = frame_of(m);
        const std::int64_t sent = info.get_rmw_message_info().source_timestamp;
        if (sent > 0) f.stamp_wall_ns = sent;
        const std::int64_t mono = sdv::clock::mono_ns();         // before the wall clock: clbackup_core.hpp, Core::frame
        core.frame(f, sdv::clock::wall_ns(), mono);
    }
}

// An IPv4 literal in loopback or RFC 1918: sdv-cluster-backup's rule.
bool address(const std::string& s, in_addr& out) {
    if (inet_pton(AF_INET, s.c_str(), &out) != 1) return false;
    const std::uint32_t a = ntohl(out.s_addr);
    return a >> 24 == 127 || a >> 24 == 10 || a >> 20 == (172 << 4 | 1) || a >> 16 == (192 << 8 | 168);
}

// One UDP socket, bound then connected; -1 when it cannot be.
int open_udp(in_addr from, in_addr to, int port) {
    sockaddr_in here{}, there{};
    here.sin_family = there.sin_family = AF_INET;
    here.sin_addr = from;
    there.sin_addr = to;
    there.sin_port = htons(static_cast<std::uint16_t>(port));
    const int fd = socket(AF_INET, SOCK_DGRAM | SOCK_CLOEXEC | SOCK_NONBLOCK, 0);
    if (fd >= 0 && bind(fd, reinterpret_cast<const sockaddr*>(&here), sizeof here) == 0 &&
        connect(fd, reinterpret_cast<const sockaddr*>(&there), sizeof there) == 0)
        return fd;
    if (fd >= 0) close(fd);
    return -1;
}

int run(int udp) {
    rclcpp::Node node("sdv_backup_node", rclcpp::NodeOptions()
                                             .use_global_arguments(false)
                                             .enable_rosout(false)
                                             .start_parameter_services(false)
                                             .start_parameter_event_publisher(false)
                                             .parameter_overrides({{"start_type_description_service", false}}));
    const auto qos = rclcpp::QoS(rclcpp::KeepLast(1)).best_effort();      // any offer meets it
    backup::Core core(sdv::clock::wall_ns(), sdv::clock::mono_ns());        // before the subscriptions: nothing waited before
    const auto speed = node.create_subscription<VelocityReport>("/vehicle/status/velocity_status", qos, [](const VelocityReport&) {});
    const auto gear = node.create_subscription<GearReport>("/vehicle/status/gear_status", qos, [](const GearReport&) {});
    rclcpp::WaitSet waits({{speed}, {gear}});

    std::uint64_t sent = 0, failed = 0;
    std::size_t speed_from = 0, gear_from = 0;                             // the most publishers at once
    const std::int64_t tick = backup::TICK_MS * backup::NS_PER_MS;
    std::int64_t next = sdv::clock::mono_ns();
    while (stop == 0) {
        const std::int64_t mono = sdv::clock::mono_ns(), wall = sdv::clock::wall_ns();
        take_all(*speed, core);
        take_all(*gear, core);
        core.empty(wall, mono);
        const std::int64_t now = sdv::clock::mono_ns();
        if (now >= next) {
            const backup::Datagram d = core.datagram(now);
            if (send(udp, d.data(), d.size(), 0) == static_cast<ssize_t>(d.size())) sent++;
            else failed++;
            speed_from = std::max(speed_from, speed->get_publisher_count());
            gear_from = std::max(gear_from, gear->get_publisher_count());
            next += tick;
            if (next <= now) next = now + tick;                            // late ticks are not made up
        }
        const auto ready = waits.wait(std::chrono::nanoseconds(std::max<std::int64_t>(1, next - sdv::clock::mono_ns())));
        static_cast<void>(ready);                                          // the takes find what came
    }
    const backup::Counts& c = core.counts();
    std::printf("sdv_backup_node: sent %" PRIu64 ", failed %" PRIu64 ", speed %" PRIu64 ", gear %" PRIu64 ", malformed %" PRIu64
                ", unstamped %" PRIu64 ", publishers at once: speed %zu, gear %zu\n",
                sent, failed, c.speed, c.gear, c.malformed, c.unstamped, speed_from, gear_from);
    return 0;
}

int refuse(const char* why) {
    std::fprintf(stderr, "sdv_backup_node: %s\n", why);
    return 2;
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
    std::map<std::string, std::string> got;
    for (int k = 1; k < argc; k += 2) {
        const std::string name = argv[k];
        if (name != "--bind" && name != "--to" && name != "--port") return refuse("an argument that is no option of this program");
        if (k + 1 == argc || !got.emplace(name, argv[k + 1]).second) return refuse("an option has no value, or is given twice");
    }
    in_addr from{}, to{};
    if (!address(got["--bind"], from) || !address(got["--to"], to))
        return refuse("--bind and --to each need an IPv4 literal in loopback or RFC 1918");
    int port = backup::PORT;
    if (got.count("--port") != 0) {
        const std::string& p = got["--port"];
        port = !p.empty() && p.size() <= 5 && p[0] != '0' && p.find_first_not_of("0123456789") == std::string::npos ? std::atoi(p.c_str()) : 0;
        if (port < 1 || port > 65535) return refuse("--port is not a port");
    }
    sdv::clock::init();
    const int udp = open_udp(from, to, port);
    if (udp < 0) {
        std::fputs("sdv_backup_node: the UDP socket cannot be opened\n", stderr);
        return 1;
    }
    try {
        rclcpp::InitOptions init;
        init.auto_initialize_logging(false);             // no log file
        rclcpp::init(1, argv, init, rclcpp::SignalHandlerOptions::None);
        const int rc = run(udp);
        rclcpp::shutdown();
        return rc;
    } catch (const std::exception&) {                    // its words are ROS's and may name a path
        std::fputs("sdv_backup_node: fatal: ROS did not start, or a report cannot be read\n", stderr);
        return 1;
    }
}
