// feed.cpp -- the slots, the age rules and the encoder of the feed v2 (sdv/cpp/clfeed). See feed.hpp.
#include "feed.hpp"

#include <algorithm>
#include <cmath>
#include <cstring>

namespace sdv {
namespace clfeed {

const std::array<Slot, SLOTS> TABLE = {{
    {"Vehicle.DualVm.Motion.LongitudinalVelocity", Kind::Float, Age::Fast, 0, 24},
    {"Vehicle.Acceleration.Longitudinal", Kind::Float, Age::Fast, 1, 28},
    {"Vehicle.Chassis.Axle.Row1.SteeringAngle", Kind::Float, Age::Fast, 2, 32},
    {"Vehicle.Powertrain.Transmission.CurrentGear", Kind::Int32, Age::Fast, 3, 64},
    {"Vehicle.Body.Lights.Hazard.IsSignaling", Kind::Bool, Age::Untimed, 4, 65},
    {"Vehicle.DualVm.ControlCommand.Velocity", Kind::Float, Age::Fast, 5, 36},
    {"Vehicle.Acceleration.Lateral", Kind::Float, Age::Fast, 6, 40},
    {"Vehicle.TraveledDistance", Kind::Uint32, Age::Slow, 7, 48},
    {"Vehicle.TripMeterReading", Kind::Uint32, Age::Slow, 8, 52},
    {"Vehicle.Powertrain.Range", Kind::Uint32, Age::Slow, 9, 56},
    {"Vehicle.Exterior.AirTemperature", Kind::Float, Age::Slow, 10, 44},
}};

namespace {

constexpr int GEAR_MIN = -128, GEAR_MAX = 127;           // the one int32 slot is the gear, an int8 on the wire
constexpr std::size_t O_VERSION = 4, O_FLAGS = 6, O_SEQ = 8, O_MONO = 16, O_AGE = 60;

// The low `bytes` bytes of v, little-endian.
void put(unsigned char* at, std::uint64_t v, int bytes) {
    for (int k = 0; k < bytes; ++k) at[k] = static_cast<unsigned char>(v >> (8 * k));
}

// Whether this point's slot is sent; *age_ms is its age when the slot has one. feed.py's _take, in its order.
bool taken(const Slot& slot, const Point& p, wide now_ns, Counts& n, int* age_ms) {
    if (p.kind == Kind::None) {
        ++n.valueless;
        return false;
    }
    if (p.kind != slot.kind || (slot.kind == Kind::Int32 && (p.i < GEAR_MIN || p.i > GEAR_MAX))) {
        ++n.wrong_type;
        return false;
    }
    if (slot.age == Age::Untimed) return true;
    if (!p.has_stamp) {
        ++n.untimed;
        return false;
    }
    wide age = now_ns - p.stamp_ns;
    if (age < 0) {
        ++n.age_negative;
        age = 0;
    }
    age /= 1000000;
    if (age > (slot.age == Age::Slow ? SLOW_AGE_MAX_MS : AGE_MAX_MS)) {
        ++n.over_age;
        return false;
    }
    if (slot.kind == Kind::Float && !std::isfinite(p.f)) {
        ++n.not_finite;
        return false;
    }
    *age_ms = static_cast<int>(age);
    return true;
}

}  // namespace

std::array<unsigned char, FEED_BYTES> pack(const Points& points, std::uint64_t seq, std::int64_t now_ns,
                                           std::uint64_t mono_ns, Counts& n) {
    std::array<unsigned char, FEED_BYTES> out{};
    unsigned flags = 0;
    int oldest = 0;
    for (std::size_t k = 0; k < SLOTS; ++k) {
        const Slot& slot = TABLE[k];
        const Point& p = points[k];
        unsigned char* at = out.data() + slot.offset;
        int age_ms = 0;
        if (!taken(slot, p, now_ns, n, &age_ms)) continue;
        flags |= 1U << slot.bit;
        if (slot.age == Age::Fast) oldest = std::max(oldest, age_ms);
        if (slot.kind == Kind::Float) {
            std::uint32_t bits = 0;
            std::memcpy(&bits, &p.f, sizeof bits);
            put(at, bits, 4);
        } else {
            put(at, static_cast<std::uint64_t>(p.i), slot.kind == Kind::Uint32 ? 4 : 1);
        }
    }
    std::memcpy(out.data(), "QCF2", 4);
    out[O_VERSION] = 2;
    put(out.data() + O_FLAGS, flags, 2);
    put(out.data() + O_SEQ, seq, 8);
    put(out.data() + O_MONO, mono_ns, 8);
    put(out.data() + O_AGE, static_cast<std::uint64_t>(oldest), 2);
    return out;
}

std::string summary(const Counts& n) {
    const struct {
        const char* name;
        unsigned long long value;
    } rows[] = {{"ticks", n.ticks}, {"sent", n.sent}, {"send_failed", n.send_failed}, {"read_failed", n.read_failed},
                {"valueless", n.valueless}, {"wrong_type", n.wrong_type}, {"untimed", n.untimed}, {"over_age", n.over_age},
                {"not_finite", n.not_finite}, {"age_negative", n.age_negative}, {"late", n.late}};
    std::string out = "stopped:";
    for (const auto& row : rows) out += " " + std::string(row.name) + "=" + std::to_string(row.value);
    return out;
}

}  // namespace clfeed
}  // namespace sdv
