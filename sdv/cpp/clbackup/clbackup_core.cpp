// clbackup_core.cpp -- the cluster's backup sender without its sockets (sdv/cpp/clbackup). See clbackup_core.hpp.
#include "clbackup_core.hpp"

#include <algorithm>

namespace sdv {
namespace clbackup {

namespace {

constexpr std::uint8_t VERSION = 1;
constexpr std::uint8_t F_SPEED = 0x01;
constexpr std::uint8_t F_GEAR = 0x02;
constexpr std::int64_t AGE_FIELD_MAX = 0xFFFF;
constexpr std::int64_t FRAME_NS = 10 * NS_PER_MS;          // half of the speed frame's cycle (sdv/vss/slice.dbc, 20 ms)
constexpr std::int64_t AHEAD_MAX_NS = AGE_MAX_MS * NS_PER_MS / 2;          // the frames of AGE_MAX_MS, half a cycle each

void put(Datagram& d, std::size_t at, std::size_t n, std::uint64_t v) {
    for (std::size_t k = 0; k < n; k++) d[at + k] = static_cast<std::uint8_t>(v >> (8 * k));
}

bool all_zero(const std::uint8_t* p, std::size_t n) {
    return std::all_of(p, p + n, [](std::uint8_t b) { return b == 0; });
}

// An age never below 0: a tick read before the frame counts as no wait.
std::int64_t since(std::int64_t then, std::int64_t now) { return std::max<std::int64_t>(0, now - then); }

}  // namespace

Datagram encode(std::uint64_t seq, std::uint64_t mono_ns, std::int64_t age_ms, std::optional<std::int32_t> v_mms,
                std::optional<std::int8_t> gear) {
    Datagram d{};
    const std::uint8_t flags = static_cast<std::uint8_t>((v_mms ? F_SPEED : 0) | (gear ? F_GEAR : 0));

    d[0] = 'Q';
    d[1] = 'C';
    d[2] = 'B';
    d[3] = '1';
    d[4] = VERSION;
    d[5] = flags;
    put(d, 6, 2, flags != 0 ? static_cast<std::uint64_t>(std::clamp<std::int64_t>(age_ms, 0, AGE_FIELD_MAX)) : 0);
    put(d, 8, 8, seq);
    put(d, 16, 8, mono_ns);
    put(d, 24, 4, static_cast<std::uint32_t>(v_mms.value_or(0)));
    put(d, 28, 1, static_cast<std::uint8_t>(gear.value_or(0)));
    return d;
}

void Core::empty(std::int64_t wall_ns, std::int64_t mono_ns) {
    empty_wall_ns_ = wall_ns;
    empty_mono_ns_ = mono_ns;
}

Taken Core::frame(const Frame& f, std::int64_t wall_ns, std::int64_t mono_ns) {
    const bool speed = f.id == SPEED_ID && f.len == CAN_LENGTH;
    const bool gear = f.id == GEAR_ID && f.len == CAN_LENGTH && all_zero(f.data + GEAR_OFFSET + 1, CAN_LENGTH - 1);

    if (!speed && !gear) {
        counts_.malformed++;
        return Taken::Malformed;
    }
    if (!f.stamp_wall_ns) {
        counts_.unstamped++;
        return Taken::Unstamped;
    }
    const std::int64_t set_back = (mono_ns - empty_mono_ns_) - (wall_ns - empty_wall_ns_);
    const std::int64_t rx_mono_ns = *f.stamp_wall_ns > wall_ns || set_back >= NS_PER_MS
                                        ? std::min(empty_mono_ns_, mono_ns)
                                        : mono_ns - (wall_ns - *f.stamp_wall_ns);
    if (speed) {
        const std::uint16_t u = static_cast<std::uint16_t>(f.data[SPEED_OFFSET] | (f.data[SPEED_OFFSET + 1] << 8));
        // by the kernel's stamps, since frames that waited while the clock was set back all have one rx_mono_ns; never more than the
        // monotonic clock allows, when it was set on
        const std::int64_t passed = speed_ ? std::min(since(speed_stamp_ns_, *f.stamp_wall_ns), since(speed_empty_ns_, mono_ns)) : 0;
        ahead_ns_ = std::min(2 * AHEAD_MAX_NS, std::max<std::int64_t>(0, ahead_ns_ - passed) + FRAME_NS);
        speed_stamp_ns_ = *f.stamp_wall_ns;
        speed_empty_ns_ = empty_mono_ns_;
        speed_ = Held<std::int32_t>{static_cast<std::int16_t>(u) * MMS_PER_RAW, rx_mono_ns};
        counts_.speed++;
        return Taken::Speed;
    }
    gear_ = Held<std::int8_t>{static_cast<std::int8_t>(f.data[GEAR_OFFSET]), rx_mono_ns};
    counts_.gear++;
    return Taken::Gear;
}

Datagram Core::datagram(std::int64_t mono_ns) {
    std::optional<std::int32_t> v;
    std::optional<std::int8_t> g;
    std::int64_t oldest = 0;

    const bool old = ahead_ns_ > AHEAD_MAX_NS;          // until a frame comes at the car's own pace
    if (!old && speed_ && since(speed_->rx_mono_ns, mono_ns) <= AGE_MAX_MS * NS_PER_MS) {
        v = speed_->value;
        oldest = std::max(oldest, since(speed_->rx_mono_ns, mono_ns));
    }
    if (!old && gear_ && since(gear_->rx_mono_ns, mono_ns) <= AGE_MAX_MS * NS_PER_MS) {
        g = gear_->value;
        oldest = std::max(oldest, since(gear_->rx_mono_ns, mono_ns));
    }
    return encode(++seq_, static_cast<std::uint64_t>(mono_ns), (oldest + NS_PER_MS - 1) / NS_PER_MS, v, g);
}

}  // namespace clbackup
}  // namespace sdv
