// record.cpp -- one read of the databroker into one telemetry v2 record (sdv/cpp/display). See record.hpp.
#include "record.hpp"

#include <algorithm>
#include <cmath>

#include "sdvcpp/json.hpp"
#include "telemetry.hpp"

namespace sdv {
namespace display {

using json::Value;
using Kind = kuksa::Value::Kind;

const std::array<Row, ROWS> TABLE = {{
    {"speed_kmh", "Vehicle.Speed", Convert::AsIs},
    {"gear", "Vehicle.Powertrain.Transmission.CurrentGear", Convert::Gear},
    {"steering_deg", "Vehicle.Chassis.Axle.Row1.SteeringAngle", Convert::AsIs},
    {"steering_target_deg", "Vehicle.DualVm.ControlCommand.SteeringTireAngle", Convert::RadToDeg},
}};

namespace {

constexpr const char* HAZARD_PATH = "Vehicle.Body.Lights.Hazard.IsSignaling";
constexpr const char* ENGAGEMENT_PATH = "Vehicle.DualVm.DriveState.Engagement";
constexpr const char* LEVEL_PATH = "Vehicle.DualVm.DriveState.TakeoverLevel";
constexpr const char* MODE_ORIGIN = "vss:Vehicle.DualVm.DriveState";
constexpr std::uint64_t MANUAL = 0, ENGAGED = 1, ENDING = 2, NO_REQUEST = 0, TAKE_OVER_NOW = 2;
constexpr std::int64_t MAX_AGE_NS = static_cast<std::int64_t>(MAX_AGE_S * 1e9);

constexpr double PI = 3.14159265358979323846;

double seconds(std::int64_t ns) { return static_cast<double>(ns) / 1e9; }

bool converted(Convert how, const kuksa::Value& v, Value* out) {
    if (how == Convert::Gear) {
        if (v.kind != Kind::Int32 || v.i == 0) return false;
        *out = Value::string(v.i > 0 ? "D" : "R");
        return true;
    }
    if (v.kind != Kind::Float && v.kind != Kind::Double) return false;
    const double d = how == Convert::RadToDeg ? v.d * 180.0 / PI : v.d;
    if (!std::isfinite(d)) return false;                 // after the conversion: one infinity has the whole record refused
    *out = Value::number(d);
    return true;
}

// One drive-state value: whether it is there, fresh, and when it was given (now for a stamp that is missing or ahead).
struct Stated {
    bool given, stamped, fresh;
    std::uint64_t value;
    std::int64_t at;
    Stated(const kuksa::Datapoint& p, std::int64_t now)
        : given(p.value.kind == Kind::Uint32), stamped(given && p.has_ts && p.ts_ns <= now), fresh(stamped && now - p.ts_ns < MAX_AGE_NS),
          value(p.value.u), at(stamped ? p.ts_ns : now) {}
    bool is(std::uint64_t v) const { return given && value == v; }
};

}  // namespace

const char* path_of(std::size_t k) {
    return k < ROWS ? TABLE[k].path : k == HAZARD ? HAZARD_PATH : k == ENGAGEMENT ? ENGAGEMENT_PATH : LEVEL_PATH;
}

std::optional<std::pair<std::string, std::int64_t>> mode_of(const kuksa::Datapoint& engagement, const kuksa::Datapoint& level, std::int64_t now_ns) {
    const Stated e(engagement, now_ns), l(level, now_ns);
    const std::int64_t at = !e.given ? l.at : !l.given ? e.at : std::max(e.at, l.at);
    const bool ended = e.is(MANUAL) && e.stamped && l.given && e.at > l.at;
    if (e.is(ENDING) || (l.is(TAKE_OVER_NOW) && !ended)) return std::make_pair(std::string(TAKEOVER), at);       // M1
    if (!e.fresh || e.value > ENGAGED) return std::nullopt;                                                     // M4
    if (e.value == MANUAL) return std::make_pair(std::string("manual"), at);                                    // M3
    return std::make_pair(std::string(l.fresh && l.value == NO_REQUEST ? "autonomous" : TAKEOVER), at);         // M2
}

std::string make_record(const Points& points, const Alive& alive, std::int64_t seq, std::int64_t read_ns) {
    Value record = Value::object(), sampled = Value::object(), origin = Value::object(), beats = Value::object();
    record.set("schema_version", Value::integer(2));
    record.set("seq", Value::integer(seq));
    record.set("source", Value::string(SOURCE));
    record.set("timestamp", Value::number(seconds(read_ns)));
    for (std::size_t k = 0; k < ROWS; ++k) {
        const Row& row = TABLE[k];
        Value value;
        if (!points[k].has_ts || !converted(row.convert, points[k].value, &value)) continue;
        record.set(row.field, value);
        sampled.set(row.field, Value::number(seconds(points[k].ts_ns)));
        origin.set(row.field, Value::string(std::string("vss:") + row.path));
    }
    if (const auto mode = mode_of(points[ENGAGEMENT], points[LEVEL], read_ns)) {
        record.set("mode", Value::string(mode->first));
        sampled.set("mode", Value::number(seconds(mode->second)));
        origin.set("mode", Value::string(MODE_ORIGIN));
    }
    if (points[HAZARD].value.kind == Kind::Bool) {
        record.set("hazard", Value::string(points[HAZARD].value.b ? "on" : "off"));
        sampled.set("hazard", Value::number(seconds(read_ns)));
        origin.set("hazard", Value::string(std::string("vss:") + HAZARD_PATH));
    }
    beats.set("orin", Value::number(seconds(read_ns)));
    if (alive.pi5) beats.set("pi5", Value::number(seconds(read_ns)));
    if (alive.pi4 || alive.no_pi4) beats.set("pi4", Value::number(alive.pi4 ? seconds(read_ns) : 0.0));
    if (alive.cluster || alive.no_picture) beats.set("cluster", Value::number(alive.cluster ? seconds(read_ns) : 0.0));
    record.set("sampled_at", sampled);
    record.set("origin", origin);
    record.set("heartbeat", beats);
    return json::dump(record);
}

}  // namespace display
}  // namespace sdv
