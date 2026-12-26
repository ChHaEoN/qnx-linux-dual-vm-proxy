// sdv_car_state.cpp -- sdv-car-state: the producer of the cluster feed v2's lateral acceleration, odometer, trip, range and
// outside temperature (sdv/cpp/carstate). One host process beside the cluster feeder, on the loopback databroker.
//
//     sdv-car-state run --state-dir D [--databroker 127.0.0.1:55555] [--simulate range] [--simulate temp]
//     sdv-car-state init --state-dir D          a store at 0; refused when a slot file exists
//     sdv-car-state reset-trip --state-dir D    the trip to 0, with `run` stopped
//     sdv-car-state --sources                   the digest of the sources it was built from
//
// RUN reads Vehicle.DualVm.Motion.LongitudinalVelocity (m/s) and Vehicle.AngularVelocity.Yaw (degrees/s) every 50 ms
// through sdvcpp's kuksa client and publishes Vehicle.Acceleration.Lateral (when both inputs are fresh and a new yaw stamp
// came), and once a second Vehicle.TraveledDistance, Vehicle.TripMeterReading and, with --simulate, Vehicle.Powertrain.Range
// and Vehicle.Exterior.AirTemperature. The lateral acceleration is derived (v x yaw, the steady turn with no sideslip), not
// sensed. Only a SAVED odometer and trip are published (carstate.hpp: the store). The databroker stamps each datapoint on
// receipt, so a value is never written from an input that has gone silent. The state directory holds the store and one
// lock file: a second process is refused.
//
// stdout carries one compact JSON line per event (the start record names what is simulated: "simulated":["range","temp"]),
// stderr a refusal. Exit status: 0; 1 a refusal, a failed step or a final save that failed; 2 a command line not of the forms above.
//
// THE TEST SEAMS, in the -test variant only (the one linked with the virtual clock). Every databroker call has a 60 s deadline in
// place of the deployed 0.5 s, so that the load of the host cannot end a call in a test that owns the clock.
// SDV_CARSTATE_TEST_FAULT: "stop:N" ends the process (_exit 137) once step N of a save is done (1 temporary file written, 2 fsynced, 3 renamed,
// 4 directory fsynced); "fail:N" makes the first N saves fail as a full disk does.
#include <algorithm>
#include <csignal>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <memory>
#include <set>
#include <string>
#include <vector>

#include "carstate.hpp"
#include "sdvcpp/clock.hpp"
#include "sdvcpp/fs.hpp"
#include "sdvcpp/json.hpp"
#include "sdvcpp/kuksa.hpp"

#ifndef SDVCPP_SOURCES
#error "SDVCPP_SOURCES names the sources digest (build_image.py passes it)"
#endif

namespace sdv {
namespace carstate {
namespace {

const char* const PROG = "sdv-car-state";
const char* const USAGE =
    "usage: sdv-car-state run --state-dir D [--databroker 127.0.0.1:PORT] [--simulate range] [--simulate temp]\n"
    "       sdv-car-state init --state-dir D\n"
    "       sdv-car-state reset-trip --state-dir D\n";
const char* const DEFAULT_BROKER = "127.0.0.1:55555";
const char* const P_SPEED = "Vehicle.DualVm.Motion.LongitudinalVelocity";
const char* const P_YAW = "Vehicle.AngularVelocity.Yaw";
const char* const P_LATERAL = "Vehicle.Acceleration.Lateral";
const char* const P_ODO = "Vehicle.TraveledDistance";
const char* const P_TRIP = "Vehicle.TripMeterReading";
const char* const P_RANGE = "Vehicle.Powertrain.Range";
const char* const P_TEMP = "Vehicle.Exterior.AirTemperature";
constexpr double CALL_TIMEOUT_S = 0.5;                  // design value: one databroker call's deadline
constexpr double TEST_CALL_TIMEOUT_S = 60.0;            // the -test variant: its clock is virtual, so the load of the host never ends a call
constexpr std::int64_t COUNTS_EVERY_NS = 60000000000;   // design value: the counts line, when they changed

double call_timeout() { return std::string(clock::kind()) == "virtual" ? TEST_CALL_TIMEOUT_S : CALL_TIMEOUT_S; }

volatile std::sig_atomic_t g_stop = 0;
void on_signal(int) { g_stop = 1; }

void emit(const json::Value& v) {
    const std::string line = json::dump(v, true) + "\n";
    std::fwrite(line.data(), 1, line.size(), stdout);
    std::fflush(stdout);
}

json::Value event(const char* name) {
    json::Value v = json::Value::object();
    v.set("event", json::Value::string(name));
    return v;
}

int refuse(const std::string& why) {
    std::fprintf(stderr, "%s: %s\n", PROG, why.c_str());
    return 1;
}

int usage() {
    std::fputs(USAGE, stderr);
    return 2;
}

struct Args {
    std::string cmd, state_dir, broker = DEFAULT_BROKER;
    bool sim_range = false, sim_temp = false;
};

bool parse_args(const std::vector<std::string>& a, Args& out) {
    if (a.empty() || (a[0] != "run" && a[0] != "init" && a[0] != "reset-trip")) return false;
    out.cmd = a[0];
    bool have_dir = false, have_broker = false, have_sim = false;
    for (std::size_t i = 1; i < a.size(); i += 2) {
        if (i + 1 >= a.size()) return false;
        const std::string& k = a[i];
        const std::string& v = a[i + 1];
        if (k == "--state-dir" && !have_dir && !v.empty() && v[0] == '/') {
            out.state_dir = v;
            have_dir = true;
        } else if (k == "--databroker" && out.cmd == "run" && !have_broker) {
            out.broker = v;
            have_broker = true;
        } else if (k == "--simulate" && out.cmd == "run" && !have_sim) {
            have_sim = true;
            std::size_t from = 0;
            for (;;) {
                const std::size_t comma = v.find(',', from);
                const std::string word = v.substr(from, comma == std::string::npos ? std::string::npos : comma - from);
                if (word == "range") out.sim_range = true;
                else if (word == "temp") out.sim_temp = true;
                else return false;
                if (comma == std::string::npos) break;
                from = comma + 1;
            }
        } else {
            return false;
        }
    }
    return have_dir;
}

Faults faults_from_env() {
    Faults f;
    const char* e = std::string(clock::kind()) == "virtual" ? std::getenv("SDV_CARSTATE_TEST_FAULT") : nullptr;
    if (e == nullptr) return f;
    const std::string s = e;
    if (s.compare(0, 5, "stop:") == 0) f.stop_after_step = std::atoi(s.c_str() + 5);
    if (s.compare(0, 5, "fail:") == 0) f.fail_saves = std::atoi(s.c_str() + 5);
    return f;
}

Input input_of(const kuksa::Status& s, const kuksa::Datapoint& dp) {
    Input in;
    if (!s.ok() || !dp.has_ts) return in;
    if (dp.value.kind != kuksa::Value::Kind::Float && dp.value.kind != kuksa::Value::Kind::Double) return in;
    in.have = true;
    in.value = dp.value.d;
    in.ts_ns = dp.ts_ns;
    return in;
}

kuksa::Value float_value(double d) {
    kuksa::Value v;
    v.kind = kuksa::Value::Kind::Float;
    v.d = d;
    return v;
}

kuksa::Value uint_value(std::int64_t x) {
    kuksa::Value v;
    v.kind = kuksa::Value::Kind::Uint32;
    v.u = static_cast<std::uint64_t>(std::min<std::int64_t>(std::max<std::int64_t>(x, 0), 4294967295LL));
    return v;
}

json::Value counts_event(const Counts& c) {
    json::Value v = event("counts");
    v.set("ay_rejected", json::Value::integer(static_cast<std::int64_t>(c.ay_rejected)));
    v.set("backwards", json::Value::integer(static_cast<std::int64_t>(c.backwards)));
    v.set("gaps", json::Value::integer(static_cast<std::int64_t>(c.gaps)));
    v.set("save_failed", json::Value::integer(static_cast<std::int64_t>(c.save_failed)));
    v.set("speed_rejected", json::Value::integer(static_cast<std::int64_t>(c.speed_rejected)));
    return v;
}

// Opens the directory and takes its lock; the caller's `lock` holds it until the end.
int open_state(const Args& a, bool create, fs::Lock& lock) {
    std::string why;
    if (!check_dir(a.state_dir, create, why)) return refuse(why);
    switch (lock.take(a.state_dir + "/lock")) {
        case fs::Lock::Got::Taken: return 0;
        case fs::Lock::Got::Held: return refuse("another process holds the state directory");
        default: return refuse("the lock file cannot be taken");
    }
}

int cmd_init(const Args& a) {
    fs::Lock lock;
    if (int rc = open_state(a, true, lock)) return rc;
    Store store(a.state_dir, faults_from_env());
    std::string why;
    if (!store.init(why)) return refuse("init: " + why);
    emit(event("init"));
    return 0;
}

int cmd_reset_trip(const Args& a) {
    fs::Lock lock;
    if (int rc = open_state(a, false, lock)) return rc;
    Store store(a.state_dir, faults_from_env());
    std::vector<json::Value> events;
    const Store::State st = store.load(events);
    for (const json::Value& e : events) emit(e);
    if (st != Store::State::Ok) return refuse("reset-trip: there is no valid store");
    std::string why;
    if (!store.save(store.current().odo_mm, 0, why)) return refuse("reset-trip: the save failed (" + why + ")");
    emit(event("trip-reset"));
    return 0;
}

class Run {
public:
    Run(const Args& a, Store& store, bool store_ok)
        : args_(a), store_(store), store_ok_(store_ok), client_(new kuksa::Client(a.broker)) {
        if (store_ok_) {
            odo_mm_ = saved_odo_mm_ = store_.current().odo_mm;
            trip_mm_ = saved_trip_mm_ = store_.current().trip_mm;
        }
        const std::int64_t mono = clock::mono_ns();
        last_save_ = last_counts_ = mono;
        last_slow_ = mono - SLOW_EVERY_NS;
    }

    bool loop() {
        while (!g_stop) {
            step();
            clock::sleep_ns(STEP_NS);
        }
        if (store_ok_ && dirty_) save(clock::mono_ns());
        const bool lost_distance = store_ok_ && dirty_;                   // the last save failed: the changed distance is not on disk
        if (lost_distance) emit(event("final-save-failed"));
        emit(event("stop"));
        emit(counts_event(counts_));
        return !lost_distance;
    }

private:
    const Args& args_;
    Store& store_;
    bool store_ok_;
    std::unique_ptr<kuksa::Client> client_;
    double timeout_ = call_timeout();
    Lateral lateral_;
    Distance distance_;
    Counts counts_, logged_;
    std::int64_t odo_mm_ = 0, trip_mm_ = 0, saved_odo_mm_ = 0, saved_trip_mm_ = 0, since_save_mm_ = 0;
    std::int64_t last_save_ = 0, last_slow_ = 0, last_counts_ = 0;
    bool dirty_ = false, suspended_ = false, lost_ = false;
    int fails_ = 0;
    std::set<std::string> publish_bad_;                                  // the paths whose last publish was refused

    bool put(const char* path, const kuksa::Value& v) {
        const kuksa::Status s = client_->publish_value(path, v, nullptr, timeout_);
        if (!s.ok()) {
            if (publish_bad_.insert(path).second) {
                json::Value e = event("publish-failed");
                e.set("path", json::Value::string(path));
                e.set("code", json::Value::string(s.message));
                emit(e);
            }
            return false;
        }
        if (publish_bad_.erase(path) != 0) {
            json::Value e = event("publish-ok");
            e.set("path", json::Value::string(path));
            emit(e);
        }
        return true;
    }

    void save(std::int64_t mono) {
        std::string why;
        if (store_.save(odo_mm_, trip_mm_, why)) {
            saved_odo_mm_ = odo_mm_;
            saved_trip_mm_ = trip_mm_;
            dirty_ = false;
            since_save_mm_ = 0;
            last_save_ = mono;
            fails_ = 0;
            if (suspended_) {
                suspended_ = false;
                emit(event("distance-paths-resumed"));
            }
            return;
        }
        ++counts_.save_failed;                                           // the trigger still holds: the next step tries again
        if (++fails_ >= SAVE_FAILS_MAX && !suspended_) {
            suspended_ = true;
            json::Value e = event("distance-paths-stopped");
            e.set("reason", json::Value::string("save-failed"));
            emit(e);
        }
    }

    void step() {
        const std::int64_t mono = clock::mono_ns();
        kuksa::Datapoint dsp, dyaw;
        const kuksa::Status s1 = client_->get_value(P_SPEED, timeout_, dsp);
        const kuksa::Status s2 = client_->get_value(P_YAW, timeout_, dyaw);
        const std::int64_t now_wall = clock::wall_ns();
        const bool lost = !s1.ok() || !s2.ok();
        if (lost != lost_) {
            json::Value e = event("databroker");
            e.set("state", json::Value::string(lost ? "lost" : "back"));
            if (lost) e.set("code", json::Value::string(!s1.ok() ? s1.message : s2.message));
            emit(e);
            lost_ = lost;
        }
        const Input sp = input_of(s1, dsp), yw = input_of(s2, dyaw);
        bool broken = lost;

        double ay = 0.0;
        if (lateral_.step(sp, yw, now_wall, ay, counts_)) broken |= !put(P_LATERAL, float_value(ay));

        if (store_ok_) {
            const std::int64_t added = distance_.sample(sp, counts_);
            if (added > 0) {
                odo_mm_ = std::min(odo_mm_ + added, DIST_MAX_MM);
                trip_mm_ = std::min(trip_mm_ + added, DIST_MAX_MM);
                since_save_mm_ += added;
                dirty_ = true;
            }
            if (dirty_ && (since_save_mm_ >= SAVE_STEP_MM || mono - last_save_ >= SAVE_EVERY_NS)) save(mono);
        }

        if (!lost && mono - last_slow_ >= SLOW_EVERY_NS) {
            last_slow_ = mono;
            if (store_ok_ && !suspended_) {
                broken |= !put(P_ODO, uint_value(saved_odo_mm_ / 1000));
                broken |= !put(P_TRIP, uint_value(saved_trip_mm_ / 1000));
                if (args_.sim_range) broken |= !put(P_RANGE, uint_value(std::max<std::int64_t>(FULL_RANGE_M - saved_trip_mm_ / 1000, 0)));
            }
            if (args_.sim_temp) broken |= !put(P_TEMP, float_value(SIM_TEMP_C));
        }

        if (broken) client_.reset(new kuksa::Client(args_.broker));      // a fresh channel, as the feeder makes one
        if (!(counts_ == logged_) && mono - last_counts_ >= COUNTS_EVERY_NS) {
            emit(counts_event(counts_));
            logged_ = counts_;
            last_counts_ = mono;
        }
    }
};

int cmd_run(const Args& a) {
    if (!loopback_target(a.broker)) return refuse("--databroker must be an IPv4 loopback HOST:PORT");
    const std::string no_token = kuksa::token_problem(a.broker);
    if (!no_token.empty()) return refuse(no_token);
    fs::Lock lock;
    if (int rc = open_state(a, false, lock)) return rc;
    Store store(a.state_dir, faults_from_env());
    std::vector<json::Value> events;
    const Store::State st = store.load(events);
    for (const json::Value& e : events) emit(e);
    const bool ok = st == Store::State::Ok;
    json::Value start = event("start");
    start.set("program", json::Value::string(PROG));
    json::Value sim = json::Value::array();
    if (a.sim_range) sim.push(json::Value::string("range"));
    if (a.sim_temp) sim.push(json::Value::string("temp"));
    start.set("simulated", sim);
    start.set("store", json::Value::string(ok ? "ok" : st == Store::State::NoStore ? "none" : "bad"));
    emit(start);
    if (!ok) emit(event("distance-paths-off"));
    struct sigaction sa {};
    sa.sa_handler = on_signal;
    sigemptyset(&sa.sa_mask);
    sigaction(SIGTERM, &sa, nullptr);
    sigaction(SIGINT, &sa, nullptr);
    return Run(a, store, ok).loop() ? 0 : 1;
}

}  // namespace
}  // namespace carstate
}  // namespace sdv

int main(int argc, char** argv) {
    const std::vector<std::string> args(argv + 1, argv + argc);
    if (args.size() == 1 && args[0] == "--sources") {
        std::printf("%s\n", SDVCPP_SOURCES);
        return 0;
    }
    sdv::clock::init();
    sdv::carstate::Args a;
    if (!sdv::carstate::parse_args(args, a)) return sdv::carstate::usage();
    if (a.cmd == "init") return sdv::carstate::cmd_init(a);
    if (a.cmd == "reset-trip") return sdv::carstate::cmd_reset_trip(a);
    return sdv::carstate::cmd_run(a);
}
