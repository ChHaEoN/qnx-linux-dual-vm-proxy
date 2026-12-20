// carstate.hpp -- the rules and the store of sdv-car-state (sdv/cpp/carstate; CL-P1).
//
// The rules are pure: a function of the inputs and the times it is given, so a test drives them with the virtual clock.
// The store is the odometer's file pair: two slots, each a format number, a sequence, the odometer and the trip in
// millimetres and a sha256 over the rest; a save goes to the older slot by temporary file, fsync, rename, directory fsync.
#ifndef SDV_CARSTATE_HPP
#define SDV_CARSTATE_HPP

#include <cstdint>
#include <string>
#include <vector>

#include "sdvcpp/json.hpp"

namespace sdv {
namespace carstate {

// ---- design values (none is a measurement) ----
constexpr std::int64_t MS = 1000000;
constexpr std::int64_t STEP_NS = 50 * MS;              // the input read period
constexpr std::int64_t INPUT_AGE_MAX_NS = 200 * MS;    // an input older than this makes no lateral acceleration
constexpr std::int64_t STAMP_SKEW_MAX_NS = 100 * MS;   // the two inputs' stamps lie within this of each other
constexpr std::int64_t GAP_MAX_NS = 500 * MS;          // a speed step longer than this adds no distance
constexpr double AY_ABS_MAX = 20.0;                    // m/s^2: a lateral acceleration beyond this is not written
constexpr double SPEED_ABS_MAX = 1000.0;               // m/s: a speed sample beyond this is refused, not integrated
constexpr std::int64_t SAVE_STEP_MM = 50000;           // a save every 50 m driven ...
constexpr std::int64_t SAVE_EVERY_NS = 10000000000;    // ... or every 10 s while the distance changed
constexpr std::int64_t SLOW_EVERY_NS = 1000000000;     // the slow paths are written once a second
constexpr int SAVE_FAILS_MAX = 3;                      // this many failed saves in a row stop the three distance paths
constexpr std::int64_t FULL_RANGE_M = 400000;          // --simulate range: a full range, 400 km
constexpr double SIM_TEMP_C = 15.0;                    // --simulate temp
constexpr std::int64_t DIST_MAX_MM = 4294967295LL * 1000;  // the uint32 path's largest value in millimetres
constexpr int FORMAT = 1;

struct Counts {
    std::uint64_t ay_rejected = 0;      // a lateral acceleration not finite or over AY_ABS_MAX in size
    std::uint64_t speed_rejected = 0;   // a speed sample not finite or over SPEED_ABS_MAX in size
    std::uint64_t gaps = 0;             // a speed step longer than GAP_MAX_NS
    std::uint64_t backwards = 0;        // a speed stamp earlier than the one before it
    std::uint64_t save_failed = 0;
    bool operator==(const Counts& o) const {
        return ay_rejected == o.ay_rejected && speed_rejected == o.speed_rejected && gaps == o.gaps &&
               backwards == o.backwards && save_failed == o.save_failed;
    }
};

// One read of an input: absent when the databroker gave no value, no stamp or a value that is not a float.
struct Input {
    bool have = false;
    double value = 0.0;
    std::int64_t ts_ns = 0;             // the databroker's stamp, ns since the epoch
};

// a_y = v x yaw x pi/180 (v in m/s, yaw in degrees/s), the steady-turn value with no sideslip: derived, not sensed.
class Lateral {
public:
    // true and `out` set when a value is to be written; now_wall_ns is read after both inputs were.
    bool step(const Input& speed, const Input& yaw, std::int64_t now_wall_ns, double& out, Counts& counts);

private:
    bool used_ = false;
    std::int64_t last_yaw_ts_ = 0;
};

// The trapezoid of |v| over the databroker's stamps, in whole millimetres; the remainder is carried.
class Distance {
public:
    // Takes a speed read; returns the millimetres it adds (0 for a held stamp, a gap, a backward step or a refused sample).
    std::int64_t sample(const Input& speed, Counts& counts);

private:
    bool have_ = false;
    std::int64_t ts_ns_ = 0;
    double abs_v_ = 0.0;
    double carry_mm_ = 0.0;
    bool rejected_ = false;             // the last refused sample was this stamp: counted once, not at every read
    std::int64_t rejected_ts_ = 0;
};

// ---- the store ----
struct Faults {                         // read in the -test variant only
    int stop_after_step = 0;            // _exit(137) once step N (1 temp written, 2 fsync, 3 rename, 4 directory fsync) is done
    int fail_saves = 0;                 // the first N saves fail as a full disk does, a partial temporary file left
};

struct Record {
    std::int64_t seq = 0;
    std::int64_t odo_mm = 0;
    std::int64_t trip_mm = 0;
};

std::string record_text(const Record& r);                       // the slot file's bytes: compact JSON, sorted keys, "\n"
bool record_parse(const std::string& text, Record& out);       // false on anything but a whole valid record

class Store {
public:
    enum class State { NoStore, Bad, Ok };   // no slot file; slot files but no valid one; a valid record is held
    Store(const std::string& dir, Faults faults) : dir_(dir), faults_(faults) {}
    // Reads both slots. One valid and one corrupt: the corrupt one is renamed to <slot>.bad-<other's sequence>, never
    // deleted. Events for the log are appended to `events`. A corrupt slot that cannot be renamed leaves the state Bad.
    State load(std::vector<json::Value>& events);
    // Writes {odo_mm, trip_mm} with the next sequence to the older slot.
    bool save(std::int64_t odo_mm, std::int64_t trip_mm, std::string& why);
    // A store at 0 where no slot file exists: refused (false, why) when either slot name exists.
    bool init(std::string& why);
    const Record& current() const { return cur_; }

private:
    std::string dir_;
    Faults faults_;
    Record cur_;
    bool have_ = false;
    char slot_ = 'a';                   // the slot cur_ is in
    bool write_file(const std::string& slot_name, const Record& r, std::string& why);
};

// The directory of the store: present, a directory (not a link), the caller's, mode 0700. With create, a missing one is
// made with mode 0700. false and `why` otherwise.
bool check_dir(const std::string& dir, bool create, std::string& why);

// Parses the address of the databroker: an IPv4 literal on 127.0.0.0/8 and a port, or false.
bool loopback_target(const std::string& target);

}  // namespace carstate
}  // namespace sdv

#endif
