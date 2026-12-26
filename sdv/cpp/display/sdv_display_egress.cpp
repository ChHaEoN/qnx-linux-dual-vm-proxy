// sdv_display_egress.cpp -- sdv-display-egress: the Display's read-only service on the Orin (sdv/cpp/display).
//
//     sdv-display-egress --pages DIR [--databroker 127.0.0.1:PORT] [--port PORT] [--bind ADDR [--client ADDR]...]
//                        [--frame-origin http://127.0.0.1:PORT]... [--drive-state] [--cockpit-report F]
//                        [--pi4 ADDR | --pi4-echo ADDR]
//     sdv-display-egress --sources
//
// Each 100 ms it reads five signals from the vehicle's databroker (record.hpp), puts them through telemetry.py's rules
// (telemetry.hpp) and serves what is fresh, with sdv/display's pages, over HTTP (http.hpp). It calls the databroker's
// GetValues only and never writes to it. A read that fails keeps nothing: every field ages out 1.5 s after its sample
// and GET /telemetry is then 503; only a takeover stands (sdv/display/README.md, The driving mode).
//
// --drive-state reads the two drive-state values too, which give the driving mode. They are in sdv/vss/drive-state.json only,
// and one path the databroker does not know fails the whole read: give it for a databroker started on that file as well.
// --cockpit-report names the cockpit agent's report on this host, the Pi 5's sign of life (cockpit.hpp). --pi4 names the Pi 4's
// address on the switch and takes its sign of life and its cluster's on UDP port 7196 (pi4.hpp); it needs --bind.
// --pi4-echo opens no port: it asks that address with a ping's request each second, so the board is known and its cluster is not.
//
// It always listens on 127.0.0.1. --bind adds one address on the boards' switch, and then every laptop that may read is
// named with --client, at most four (link.hpp has the checks). There is no password: the reader is known by its address on
// a link with no uplink, and by the Host header.
//
// No page may show these in a frame, but one of a --frame-origin: a page the laptop itself serves, at most four.
//
// SIGTERM and SIGINT end it with 0, after one line of counts. 1 when a page file, the link or a socket fails; 2 for a
// refused argument. Lines go to stderr and hold no address.
#include <algorithm>
#include <chrono>
#include <condition_variable>
#include <csignal>
#include <cstdio>
#include <cstring>
#include <memory>
#include <mutex>
#include <set>
#include <string>
#include <thread>
#include <vector>

#include <arpa/inet.h>
#include <grpcpp/grpcpp.h>
#include <sys/signalfd.h>
#include <unistd.h>

#include "cockpit.hpp"
#include "http.hpp"
#include "kuksa/val/v2/types.pb.h"
#include "kuksa/val/v2/val.grpc.pb.h"
#include "link.hpp"
#include "pi4.hpp"
#include "record.hpp"
#include "sdvcpp/channel.hpp"
#include "sdvcpp/clock.hpp"
#include "sdvcpp/json.hpp"
#include "sdvcpp/kuksa.hpp"
#include "sdvcpp/run.hpp"
#include "telemetry.hpp"

namespace sdv {
namespace display {
namespace {

namespace pb = ::kuksa::val::v2;

constexpr auto TICK = std::chrono::milliseconds(100);    // design value: ten reads a second
constexpr int READ_DEADLINE_MS = 80;                     // design value: shorter than the tick
constexpr std::size_t MAX_CLIENTS = 4, MAX_FRAME_ORIGINS = 4;

double seconds(std::int64_t ns) { return static_cast<double>(ns) / 1e9; }

int say(int status, const std::string& line) {
    std::fprintf(stderr, "sdv-display-egress: %s\n", line.c_str());
    return status;
}

// --- the arguments -------------------------------------------------------------------------------------------------------

struct Options {
    std::string pages, databroker = "127.0.0.1:55555", bind, cockpit_report, pi4, pi4_echo;
    bool drive_state = false;
    std::vector<std::string> clients, frame_origins;
    int port = 8080;
};

// "" and *o filled, or why not.
std::string parse(int argc, char** argv, Options* o) {
    std::set<std::string> given;
    for (int k = 1; k < argc; k += 2) {
        const std::string name = argv[k];
        if (name == "--drive-state") {
            if (o->drive_state) return name + " is given twice";
            o->drive_state = true;
            --k;                                         // it has no value
            continue;
        }
        if (name != "--pages" && name != "--databroker" && name != "--port" && name != "--bind" && name != "--client" &&
            name != "--frame-origin" && name != "--cockpit-report" && name != "--pi4" && name != "--pi4-echo")
            return "usage: sdv-display-egress --pages DIR [--databroker 127.0.0.1:PORT] [--port PORT] [--bind ADDR [--client ADDR]...] "
                   "[--frame-origin http://127.0.0.1:PORT]... [--drive-state] [--cockpit-report F] [--pi4 ADDR | --pi4-echo ADDR]";
        if (k + 1 == argc) return name + " needs a value";
        if (!given.insert(name).second && name != "--client" && name != "--frame-origin") return name + " is given twice";
        const std::string value = argv[k + 1];
        in_addr addr{};
        if (name == "--pages") {
            o->pages = value;
        } else if (name == "--cockpit-report") {
            if (value.empty()) return name + " is empty";
            o->cockpit_report = value;
        } else if (name == "--databroker") {
            const std::string host = value.substr(0, value.rfind(':'));
            if (!kuksa::target_ok(value) || inet_pton(AF_INET, host.c_str(), &addr) != 1 || !is_loopback(addr))
                return "--databroker is not a loopback IPv4 address and a port";
            o->databroker = value;
        } else if (name == "--port") {
            if (value.empty() || value.size() > 5 || value.find_first_not_of("0123456789") != std::string::npos || std::stoi(value) < 1 || std::stoi(value) > 65535)
                return "--port must be 1..65535";
            o->port = std::stoi(value);
        } else if (name == "--frame-origin") {
            if (!check_frame_origin(value)) return "--frame-origin is not http://127.0.0.1:PORT or http://localhost:PORT";
            o->frame_origins.push_back(value);
        } else {
            const std::string why = check_address(value, &addr);
            if (!why.empty()) return name + " " + why;
            if (is_loopback(addr)) return name + " is a loopback address: loopback is always served";
            if (name == "--bind") o->bind = value;
            else if (name == "--pi4") o->pi4 = value;
            else if (name == "--pi4-echo") o->pi4_echo = value;
            else o->clients.push_back(value);
        }
    }
    if (o->pages.empty()) return "--pages is required";
    if (o->bind.empty() != o->clients.empty()) return "--bind and --client go together: the address on the switch, and who may read there";
    if (!o->pi4.empty() && !o->pi4_echo.empty()) return "--pi4 and --pi4-echo do not go together: the first tells the board too";
    if (!o->pi4.empty() && o->bind.empty()) return "--pi4 needs --bind: the address on the switch that it sends to";
    if (o->frame_origins.size() > MAX_FRAME_ORIGINS) return "--frame-origin is given more than " + std::to_string(MAX_FRAME_ORIGINS) + " times";
    if (o->clients.size() > MAX_CLIENTS) return "--client is given more than " + std::to_string(MAX_CLIENTS) + " times";
    return "";
}

// --- the reads -----------------------------------------------------------------------------------------------------------

kuksa::Datapoint point_of(const pb::Datapoint& dp) {
    kuksa::Datapoint out;
    out.has_ts = dp.has_timestamp();
    if (out.has_ts) out.ts_ns = kuksa::stamp_ns(dp.timestamp().seconds(), dp.timestamp().nanos());
    using Kind = kuksa::Value::Kind;
    switch (dp.value().typed_value_case()) {
        case pb::Value::TYPED_VALUE_NOT_SET: break;
        case pb::Value::kFloat: out.value.kind = Kind::Float; out.value.d = static_cast<double>(dp.value().float_()); break;
        case pb::Value::kDouble: out.value.kind = Kind::Double; out.value.d = dp.value().double_(); break;
        case pb::Value::kUint32: out.value.kind = Kind::Uint32; out.value.u = dp.value().uint32(); break;
        case pb::Value::kBool: out.value.kind = Kind::Bool; out.value.b = dp.value().bool_(); break;
        case pb::Value::kInt32: out.value.kind = Kind::Int32; out.value.i = dp.value().int32(); break;
        default: out.value.kind = Kind::Unsupported; break;
    }
    return out;
}

class Feed {
public:
    Feed(const Options& o, Pi4& pi4, Echo& echo)
        : pi4_(pi4), echo_(echo), address_(o.databroker), target_(kuksa::channel_target(o.databroker)), cockpit_report_(o.cockpit_report), asked_(o.drive_state ? READ_DRIVE : READ) {
        for (std::size_t k = 0; k < asked_; ++k) request_.add_signal_ids()->set_path(path_of(k));
    }

    std::pair<int, std::string> snapshot() {
        const std::lock_guard<std::mutex> hold(lock_);
        const auto got = telemetry_.snapshot(seconds(clock::mono_ns()), seconds(clock::wall_ns()));
        return {got.first, json::dump(got.second)};
    }

    void run() {
        std::unique_lock<std::mutex> hold(lock_);
        while (!stop_) {
            const auto next = std::chrono::steady_clock::now() + TICK;
            hold.unlock();
            Points points;
            const std::string why = read(&points);
            const Sign sign = pi4_.heard();              // after a failed read too: nothing old is left to be taken as new
            const bool answered = echo_.answered(clock::mono_ns());
            hold.lock();
            keep(points, why, sign, answered);
            wake_.wait_until(hold, next, [this] { return stop_; });
        }
    }

    void stop() {
        const std::lock_guard<std::mutex> hold(lock_);
        stop_ = true;
        wake_.notify_all();
    }

    std::string summary() const {
        return "stopped: accepted=" + std::to_string(accepted_) + " refused=" + std::to_string(refused_) + " read_failed=" + std::to_string(failed_);
    }

private:
    // One GetValues of the paths asked for: "" and *out, or a status code's name.
    std::string read(Points* out) {
        if (!stub_) {
            grpc::ChannelArguments args;
            args.SetInt(GRPC_ARG_ENABLE_HTTP_PROXY, 0);
            args.SetInt(GRPC_ARG_USE_LOCAL_SUBCHANNEL_POOL, 1);
            stub_ = pb::VAL::NewStub(grpc::CreateCustomChannel(target_, kuksa::channel_credentials(), args));
            opening_.opened();
        }
        grpc::ClientContext context;
        const std::string token = kuksa::bearer(address_);       // kuksa.hpp's THE TOKEN
        if (!token.empty()) context.AddMetadata("authorization", token);
        context.set_deadline(std::chrono::system_clock::now() + std::chrono::milliseconds(READ_DEADLINE_MS));
        pb::GetValuesResponse got;
        const grpc::Status status = stub_->GetValues(&context, request_, &got);
        if (!status.ok() || got.data_points_size() != static_cast<int>(asked_)) {
            if (!opening_.keep(status.error_code() == grpc::DEADLINE_EXCEEDED))
                stub_.reset();                           // the next read opens a new channel
            return status.ok() ? "another number of values" : kuksa::code_name(static_cast<int>(status.error_code()));
        }
        opening_.answered();
        for (std::size_t k = 0; k < asked_; ++k) (*out)[k] = point_of(got.data_points(static_cast<int>(k)));
        return "";
    }

    void keep(const Points& points, const std::string& why, Sign sign, bool answered) {
        if (!why.empty()) {
            ++failed_;
            if (failing_.insert(why).second) say(0, "the databroker's read failed (" + why + "): values age out until one succeeds");
            return;
        }
        if (!failing_.empty()) say(0, "the databroker is read again");
        failing_.clear();
        const std::int64_t now = clock::wall_ns();
        const Alive alive = {!cockpit_report_.empty() && pi5_alive(cockpit_report_, now), sign != Sign::None || answered, sign == Sign::Picture,
                             sign == Sign::NoPicture, echo_.silent()};
        const std::string code = telemetry_.ingest(make_record(points, alive, ++seq_, now), seconds(now), seconds(clock::mono_ns()));
        ++(code == "accepted" ? accepted_ : refused_);
    }

    Pi4& pi4_;                                           // these two the reading thread's own
    Echo& echo_;
    const std::string address_, target_, cockpit_report_;
    const std::size_t asked_;                            // READ or READ_DRIVE
    pb::GetValuesRequest request_;
    std::unique_ptr<pb::VAL::Stub> stub_;                // the reading thread's own
    kuksa::Opening opening_;
    std::mutex lock_;                                    // over everything below
    std::condition_variable wake_;
    Telemetry telemetry_;
    std::set<std::string> failing_;                      // the reasons logged since the last read that succeeded
    std::int64_t seq_ = 0;
    unsigned long long accepted_ = 0, refused_ = 0, failed_ = 0;
    bool stop_ = false;
};

int egress_main(int argc, char** argv) {
    Options o;
    const std::string refused = parse(argc, argv, &o);
    if (!refused.empty()) return say(2, refused);
    const std::string no_token = kuksa::token_problem(o.databroker);
    if (!no_token.empty()) return say(1, no_token);
    sigset_t stops;
    sigemptyset(&stops);
    sigaddset(&stops, SIGTERM);
    sigaddset(&stops, SIGINT);
    const int stop_fd = sigprocmask(SIG_BLOCK, &stops, nullptr) == 0 ? signalfd(-1, &stops, SFD_CLOEXEC) : -1;
    if (stop_fd < 0) return say(1, "the stop signals cannot be taken");
    clock::init();

    Site site;
    std::string why, dev;
    if (!load_assets(o.pages, site.assets, why)) return say(1, "--pages has no readable " + why);
    if (!o.frame_origins.empty()) {
        site.frame_ancestors.clear();
        for (const std::string& origin : o.frame_origins) site.frame_ancestors += (site.frame_ancestors.empty() ? "" : " ") + origin;
    }
    std::vector<Listener> listeners(1);
    in_addr addr{};
    addr.s_addr = htonl(INADDR_LOOPBACK);
    listeners[0].fd = listen_on(addr, o.port, "", &why);
    if (listeners[0].fd < 0) return say(1, "cannot listen on loopback: " + why);
    Pi4 pi4;
    std::vector<std::string> names = {"127.0.0.1", "localhost"};
    if (!o.bind.empty()) {
        std::vector<std::string> peers = o.clients;
        if (!o.pi4.empty()) peers.push_back(o.pi4);
        why = find_interface(o.bind, peers, &dev);
        if (!why.empty()) return say(1, why);
        if (!o.pi4.empty() && !(why = pi4.open(o.bind, o.pi4, dev)).empty()) return say(1, "cannot listen for the Pi 4: " + why);
        Listener on_switch;
        for (const std::string& client : o.clients) {
            inet_pton(AF_INET, client.c_str(), &addr);
            on_switch.clients.insert(addr.s_addr);
        }
        inet_pton(AF_INET, o.bind.c_str(), &addr);
        on_switch.fd = listen_on(addr, o.port, dev, &why);
        if (on_switch.fd < 0) return say(1, "cannot listen on the switch: " + why);
        listeners.push_back(on_switch);
        names.push_back(o.bind);
    }
    for (const std::string& name : names) {
        site.hosts.insert(name + ":" + std::to_string(o.port));
        if (o.port == 80) site.hosts.insert(name);       // a browser leaves the default port out of Host
    }

    Echo echo;
    if (!o.pi4_echo.empty() && !(why = echo.open(o.pi4_echo)).empty()) say(0, "the Pi 4 cannot be asked (" + why + "): it is shown as not known until it can be");
    Feed feed(o, pi4, echo);
    site.telemetry = [&feed] { return feed.snapshot(); };
    std::thread reads([&feed] { feed.run(); });
    say(0, o.bind.empty() ? "ready on loopback" : "ready on loopback and on the switch");
    serve(site, listeners, stop_fd);
    feed.stop();
    reads.join();
    return say(0, feed.summary());
}

}  // namespace
}  // namespace display
}  // namespace sdv

int main(int argc, char** argv) {
    if (argc == 2 && std::strcmp(argv[1], "--sources") == 0) {
        std::printf("%s\n", SDVCPP_SOURCES);
        return 0;
    }
    sdv::run::keep_child_ends();
    return sdv::display::egress_main(argc, argv);
}
