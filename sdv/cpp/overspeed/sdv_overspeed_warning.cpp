// sdv_overspeed_warning.cpp -- the overspeed-warning app's entry point (sdv/cpp/overspeed): the databroker I/O around
// overspeed.hpp's decision. It runs in the image of sdv/apps/overspeed-warning.
//
//     sdv-overspeed-warning             run until SIGTERM or SIGINT
//     sdv-overspeed-warning --sources   the digest of the sources it was built from
//
// It takes hard-brake-hazard's environment, so ota-lite starts it with no change:
//   APP_IMAGE_ID   required: the image ID the starter ran
//   KUKSA_ADDRESS  the databroker, an IPv4 loopback HOST:PORT; default 127.0.0.1:55555
//   HBH_LOG        the JSON-lines log (the updater's name for it); default /out/overspeed-warning.jsonl
// The limit, the margin and the version are the image's own (/app/config.json), so a new limit is a new image.
//
// THE LOG holds what a fault search needs: start, stop, a new State (the speed lost or back) and the databroker lost or
// back. It never holds that the warning went on or off, nor how often: a record of single cases of speeding is kept
// nowhere (Delegated Regulation (EU) 2021/1958, Annex I, 2.4.2). Who has to see the warning reads the databroker.
//
// Every STEP_NS it reads Vehicle.Speed (km/h) and decides on it. Once a second, and at each change of the warning, it
// publishes Vehicle.DualVm.Overspeed.IsWarning and .LimitKmh; once a second, and when the speed goes or comes back, also
// the eight AppState leaves under Vehicle.DualVm.AppState.OverspeedWarning, Seq last. Without a fresh speed it says
// degraded and does not repeat the warning, so an off nobody could judge grows old. It requests no actuator: IsHazardRequested is always false and
// ActuateResult always none. It reads nothing of the Monitor branch.
//
// Exit status: 0 after a stop; 2 a refused start. In the -test variant (the virtual clock) SDV_OVERSPEED_TEST_CONFIG names
// the config file and a databroker call has a longer deadline; the deployed binary reads neither.
#include <csignal>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <memory>
#include <string>

#include "overspeed.hpp"
#include "sdvcpp/clock.hpp"
#include "sdvcpp/fs.hpp"
#include "sdvcpp/json.hpp"
#include "sdvcpp/kuksa.hpp"

#ifndef SDVCPP_SOURCES
#error "SDVCPP_SOURCES names the sources digest (build_image.py passes it)"
#endif

namespace sdv {
namespace overspeed {
namespace {

const char* const PROG = "sdv-overspeed-warning";
const char* const CONFIG_FILE = "/app/config.json";
const char* const P_SPEED = "Vehicle.Speed";
const char* const P_WARNING = "Vehicle.DualVm.Overspeed.IsWarning";
const char* const P_LIMIT = "Vehicle.DualVm.Overspeed.LimitKmh";
const std::string BRANCH = "Vehicle.DualVm.AppState.OverspeedWarning.";
constexpr double CALL_TIMEOUT_S = 0.5;                  // design: one databroker call
constexpr double TEST_CALL_TIMEOUT_S = 60.0;            // the -test variant: the load of the host never ends a call

volatile std::sig_atomic_t g_stop = 0;
void on_signal(int) { g_stop = 1; }

bool testing() { return std::string(clock::kind()) == "virtual"; }

std::string env_or(const char* name, const std::string& fallback) {
    const char* v = std::getenv(name);
    return v != nullptr && *v != '\0' ? v : fallback;
}

int refuse(const std::string& why) {
    std::fprintf(stderr, "%s: refusing to start: %s\n", PROG, why.c_str());
    return 2;
}

kuksa::Value text_value(const std::string& s) {
    kuksa::Value v;
    v.kind = kuksa::Value::Kind::String;
    v.s = s;
    return v;
}
kuksa::Value bool_value(bool b) {
    kuksa::Value v;
    v.kind = kuksa::Value::Kind::Bool;
    v.b = b;
    return v;
}
kuksa::Value uint_value(std::uint64_t u) {              // the API carries uint8 as uint32
    kuksa::Value v;
    v.kind = kuksa::Value::Kind::Uint32;
    v.u = u;
    return v;
}

class Run {
public:
    Run(const Config& c, std::string image_id, std::string target, std::string log)
        : config_(c), image_id_(std::move(image_id)), target_(std::move(target)), log_(std::move(log)), decision_(c),
          client_(new kuksa::Client(target_)), next_beat_(clock::mono_ns()) {}

    void loop() {
        json::Value start = event("start");
        start.set("app", json::Value::string(APP_NAME));
        start.set("app_version", json::Value::string(config_.app_version));
        start.set("limit_kmh", json::Value::integer(config_.limit_kmh));
        start.set("margin_kmh", json::Value::integer(config_.margin_kmh));
        write(start);
        while (!g_stop) {
            step();
            clock::sleep_ns(STEP_NS);
        }
        stopping_ = true;
        decision_.step(std::nullopt, clock::mono_ns());  // the warning does not outlive the app
        heartbeat();
        publish_warning();
        write(event("stop"));
    }

private:
    const Config config_;
    const std::string image_id_, target_, log_;
    Decision decision_;
    std::unique_ptr<kuksa::Client> client_;
    std::int64_t next_beat_;
    std::uint32_t seq_ = 0;
    bool answered_ = false, fresh_ = false, stopping_ = false, broken_ = false, lost_ = false;
    std::string state_;

    static json::Value event(const char* name) {
        json::Value v = json::Value::object();
        v.set("event", json::Value::string(name));
        return v;
    }

    void write(json::Value v) {
        v.set("t", json::Value::integer(clock::mono_ns()));
        v.set("t_wall", json::Value::integer(clock::wall_ns()));
        std::printf("%s\n", json::dump(v, true).c_str());
        std::fflush(stdout);
        std::string why;                                 // the log on stdout stays when the file cannot be written
        fs::append_jsonl(log_, v, why);
    }

    double timeout() const { return testing() ? TEST_CALL_TIMEOUT_S : CALL_TIMEOUT_S; }

    void put(const std::string& path, const kuksa::Value& value) {
        if (broken_) return;                             // one failed call ends this step's writes: a fresh channel first
        if (!client_->publish_value(path, value, nullptr, timeout()).ok()) broken_ = true;
    }

    void publish_warning() {
        put(P_LIMIT, uint_value(static_cast<std::uint64_t>(config_.limit_kmh)));
        put(P_WARNING, bool_value(decision_.on()));
    }

    void heartbeat() {
        const std::string state = state_name(answered_, fresh_, stopping_);
        if (state != state_) {
            json::Value e = event("state");
            e.set("state", json::Value::string(state));
            write(e);
            state_ = state;
        }
        ++seq_;
        put(BRANCH + "SchemaVersion", uint_value(1));
        put(BRANCH + "App", text_value(APP_NAME));
        put(BRANCH + "AppVersion", text_value(config_.app_version));
        put(BRANCH + "ImageId", text_value(image_id_));
        put(BRANCH + "State", text_value(state));
        put(BRANCH + "IsHazardRequested", bool_value(false));
        put(BRANCH + "ActuateResult", text_value("none"));
        put(BRANCH + "Seq", uint_value(seq_));
    }

    void step() {
        kuksa::Datapoint dp;
        const kuksa::Status s = client_->get_value(P_SPEED, timeout(), dp);
        if (s.ok()) answered_ = true;
        else broken_ = true;
        const bool have = s.ok() && dp.has_ts &&
                          (dp.value.kind == kuksa::Value::Kind::Float || dp.value.kind == kuksa::Value::Kind::Double);
        const std::optional<double> speed = fresh_speed(have, dp.value.d, dp.ts_ns, clock::wall_ns());
        const bool was_fresh = fresh_;
        fresh_ = speed.has_value();
        const std::int64_t mono = clock::mono_ns();
        const bool was = decision_.on();
        const bool changed = decision_.step(speed, mono) != was;    // never logged: see THE LOG
        const bool due = mono >= next_beat_, beat = due || fresh_ != was_fresh;
        if (due) {
            next_beat_ += HEARTBEAT_NS;
            if (next_beat_ <= mono) next_beat_ = mono + HEARTBEAT_NS;   // a late step is not made up for by a burst
        }
        if (beat) heartbeat();
        if (changed || (beat && fresh_)) publish_warning();     // after the State, so a loss is degraded before it is off
        if (broken_ != lost_) {
            json::Value e = event("databroker");
            e.set("state", json::Value::string(broken_ ? "lost" : "back"));
            write(e);
            lost_ = broken_;
        }
        if (broken_) client_.reset(new kuksa::Client(target_));
        broken_ = false;
    }
};

int run() {
    const std::string image_id = env_or("APP_IMAGE_ID", "");
    if (!image_id_ok(image_id)) return refuse("APP_IMAGE_ID is not sha256: and 64 lower-case hex digits");
    const std::string target = env_or("KUKSA_ADDRESS", "127.0.0.1:55555");
    if (!loopback_target(target)) return refuse("KUKSA_ADDRESS is not an IPv4 loopback HOST:PORT");
    const std::string no_token = kuksa::token_problem(target);
    if (!no_token.empty()) return refuse(no_token);
    const std::string file = testing() ? env_or("SDV_OVERSPEED_TEST_CONFIG", CONFIG_FILE) : CONFIG_FILE;
    std::string text, why;
    Config config;
    if (fs::read_regular(file, 4096, text) != fs::ReadError::None) return refuse("the config file cannot be read");
    if (!parse_config(text, config, why)) return refuse("the config file: " + why);
    struct sigaction sa {};
    sa.sa_handler = on_signal;
    sigemptyset(&sa.sa_mask);
    sigaction(SIGTERM, &sa, nullptr);
    sigaction(SIGINT, &sa, nullptr);
    Run(config, image_id, target, env_or("HBH_LOG", "/out/overspeed-warning.jsonl")).loop();
    return 0;
}

}  // namespace
}  // namespace overspeed
}  // namespace sdv

int main(int argc, char** argv) {
    if (argc == 2 && std::string(argv[1]) == "--sources") {
        std::printf("%s\n", SDVCPP_SOURCES);
        return 0;
    }
    if (argc != 1) {
        std::fputs("usage: sdv-overspeed-warning [--sources]\n", stderr);
        return 2;
    }
    sdv::clock::init();
    return sdv::overspeed::run();
}
