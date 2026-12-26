// feed.cpp -- the slots, the age rules and the encoder of the feed v2 (sdv/cpp/clfeed). See feed.hpp.
#include "feed.hpp"

#include <algorithm>
#include <cmath>
#include <cstring>

namespace sdv {
namespace clfeed {

const std::array<Slot, SLOTS_DRIVE> TABLE = {{
    {"Vehicle.DualVm.Motion.LongitudinalVelocity", Kind::Float, Age::Fast, 0, 24},
    {"Vehicle.Acceleration.Longitudinal", Kind::Float, Age::Fast, 1, 28},
    {"Vehicle.Chassis.Axle.Row1.SteeringAngle", Kind::Float, Age::Fast, 2, 32},
    {"Vehicle.Powertrain.Transmission.CurrentGear", Kind::Int32, Age::Fast, 3, 64},
    {"Vehicle.Body.Lights.Hazard.IsSignaling", Kind::Bool, Age::Slow, 4, 65},
    {"Vehicle.DualVm.ControlCommand.Velocity", Kind::Float, Age::Fast, 5, 36},
    {"Vehicle.Acceleration.Lateral", Kind::Float, Age::Fast, 6, 40},
    {"Vehicle.TraveledDistance", Kind::Uint32, Age::Slow, 7, 48},
    {"Vehicle.TripMeterReading", Kind::Uint32, Age::Slow, 8, 52},
    {"Vehicle.Powertrain.Range", Kind::Uint32, Age::Slow, 9, 56},
    {"Vehicle.Exterior.AirTemperature", Kind::Float, Age::Slow, 10, 44},
    {"Vehicle.DualVm.DriveState.Engagement", Kind::Uint32, Age::Fast, 11, 66},
    {"Vehicle.DualVm.DriveState.TakeoverLevel", Kind::Uint32, Age::Fast, 12, 67},
}};

namespace {

constexpr int GEAR_MIN = -128, GEAR_MAX = 127;           // the one int32 slot is the gear, an int8 on the wire
constexpr unsigned B_ENGAGE = 11, B_TAKEOVER = 12;       // the two drive states, a u8 on the wire
constexpr int ENGAGED = 1, DRIVE_STATE_MAX = 2;          // cl_state.h's CL_ENGAGE_ENGAGED; the highest value of either
constexpr std::size_t O_ENGAGE = 66, O_TAKEOVER = 67;
constexpr std::size_t O_VERSION = 4, O_FLAGS = 6, O_SEQ = 8, O_MONO = 16, O_AGE = 60;

bool drive_state(const Slot& slot) { return slot.bit == B_ENGAGE || slot.bit == B_TAKEOVER; }

// The low `bytes` bytes of v, little-endian.
void put(unsigned char* at, std::uint64_t v, int bytes) {
    for (int k = 0; k < bytes; ++k) at[k] = static_cast<unsigned char>(v >> (8 * k));
}

// The age of a value; below 0 when it cannot be known: its stamp was ahead of the wall clock when it was first read.
wide age_of(Ages::Held& held, wide stamp_ns, wide now_ns, wide mono_ns) {
    if (!held.have || held.stamp_ns != stamp_ns) held = {true, stamp_ns, now_ns - stamp_ns, mono_ns};
    return held.age_ns < 0 ? held.age_ns : held.age_ns + mono_ns - held.mono_ns;
}

// Whether this point's slot is sent; *age_ms is its age when the slot has one. feed.py's _take, in its order.
bool taken(const Slot& slot, const Point& p, wide now_ns, wide mono_ns, Ages::Held& held, Counts& n, int* age_ms) {
    if (p.kind == Kind::None) {
        ++n.valueless;
        return false;
    }
    if (p.kind != slot.kind || (slot.kind == Kind::Int32 && (p.i < GEAR_MIN || p.i > GEAR_MAX)) ||
        (drive_state(slot) && p.i > DRIVE_STATE_MAX)) {
        ++n.wrong_type;
        return false;
    }
    if (!p.has_stamp) {
        ++n.untimed;
        return false;
    }
    wide age = age_of(held, p.stamp_ns, now_ns, mono_ns);
    if (age < 0) {                                       // the clock was set back: how old the value is cannot be known
        ++n.age_negative;
        return false;
    }
    age /= 1000000;
    if (age > (slot.age == Age::Slow ? SLOW_AGE_MAX_MS : drive_state(slot) ? DRIVE_AGE_MAX_MS : AGE_MAX_MS)) {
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

std::array<unsigned char, FEED_BYTES> pack(const Points& points, std::size_t slots, std::uint64_t seq, std::int64_t now_ns,
                                           std::uint64_t mono_ns, Ages& ages, Counts& n) {
    std::array<unsigned char, FEED_BYTES> out{};
    unsigned flags = 0;
    int oldest = 0;
    for (std::size_t k = 0; k < slots; ++k) {
        const Slot& slot = TABLE[k];
        const Point& p = points[k];
        unsigned char* at = out.data() + slot.offset;
        int age_ms = 0;
        if (!taken(slot, p, now_ns, mono_ns, ages.slots[k], n, &age_ms)) continue;
        flags |= 1U << slot.bit;
        if (slot.age == Age::Fast) oldest = std::max(oldest, age_ms);
        if (slot.kind == Kind::Float) {
            std::uint32_t bits = 0;
            std::memcpy(&bits, &p.f, sizeof bits);
            put(at, bits, 4);
        } else {
            put(at, static_cast<std::uint64_t>(p.i), slot.kind == Kind::Uint32 && !drive_state(slot) ? 4 : 1);
        }
    }
    if ((flags >> B_ENGAGE & 1U) != 0 && out[O_ENGAGE] == ENGAGED && (flags >> B_TAKEOVER & 1U) == 0) {
        flags |= 1U << B_TAKEOVER;
        out[O_TAKEOVER] = DRIVE_STATE_MAX;
        ++n.level_rule;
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
                {"not_finite", n.not_finite}, {"age_negative", n.age_negative}, {"level_rule", n.level_rule}, {"late", n.late}};
    std::string out = "stopped:";
    for (const auto& row : rows) out += " " + std::string(row.name) + "=" + std::to_string(row.value);
    return out;
}

}  // namespace clfeed
}  // namespace sdv
