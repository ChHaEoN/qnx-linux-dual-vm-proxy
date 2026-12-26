// clbackup_core.hpp -- the cluster's backup sender without its sockets (sdv/cpp/clbackup; the cluster's local design
// notes, not in this tree): which CAN frames carry a value, how old each value is, and the QCB1 datagram of a tick.
//
// The datagram and its receiver are sdv/cluster/cl_backup.h's; the rules here are clbackup.py's `Sender`, whose cases in
// tests/fixtures/cluster/qcb1-vectors.txt this is held to. Integers only. No socket, no clock: every time is the caller's.
#ifndef CLBACKUP_CORE_HPP
#define CLBACKUP_CORE_HPP

#include <array>
#include <cstddef>
#include <cstdint>
#include <optional>

namespace sdv {
namespace clbackup {

// sdv/vss/slice.dbc's two frames: LongVel, i16 at bytes 0..1, 0.01 m/s; CurrentGear, i8 at byte 0, bytes 1..7 zero
constexpr std::uint32_t SPEED_ID = 0x100;
constexpr std::uint32_t GEAR_ID = 0x101;
constexpr std::size_t CAN_LENGTH = 8;
constexpr std::size_t SPEED_OFFSET = 0;
constexpr std::size_t GEAR_OFFSET = 0;
constexpr std::int32_t MMS_PER_RAW = 10;

constexpr std::int64_t NS_PER_MS = 1000000;
constexpr std::int64_t AGE_MAX_MS = 250;                  // sdv/vss/profiles.toml's age_max_ms
constexpr std::int64_t TICK_MS = 100;                     // the feeder's period

constexpr std::size_t BYTES = 32;
constexpr int PORT = 7193;

using Datagram = std::array<std::uint8_t, BYTES>;

// One CAN frame as read. id holds the kernel's flag bits too, so an extended or a remote frame has no id of ours.
struct Frame {
    std::uint32_t id = 0;
    std::size_t len = 0;
    std::uint8_t data[CAN_LENGTH] = {};
    std::optional<std::int64_t> stamp_wall_ns;             // the kernel's receive time, CLOCK_REALTIME
};

enum class Taken { Speed, Gear, Malformed, Unstamped };

struct Counts {
    std::uint64_t speed = 0, gear = 0, malformed = 0, unstamped = 0;
};

// One datagram; an age over 0xFFFF is saturated, and one with no value present is 0.
Datagram encode(std::uint64_t seq, std::uint64_t mono_ns, std::int64_t age_ms, std::optional<std::int32_t> v_mms,
                std::optional<std::int8_t> gear);

class Core {
public:
    // The two clocks when the CAN socket held no frame: just before it was opened.
    Core(std::int64_t wall_ns, std::int64_t mono_ns) : empty_wall_ns_(wall_ns), empty_mono_ns_(mono_ns) {}

    // The CAN socket was read empty at mono_ns and wall_ns, both read before that read: a later frame came after it.
    void empty(std::int64_t wall_ns, std::int64_t mono_ns);

    // Take a frame read at mono_ns and wall_ns (the monotonic clock read first: a wait between the two reads then makes the
    // value older, never younger). What became of it, counted; only Speed and Gear change a value. Its wait is the wall
    // clock less its stamp. When that clock was set back since the socket was last empty, or the stamp is ahead of it, the
    // stamp tells nothing, and the wait is the longest it can be: all the time since then.
    Taken frame(const Frame& f, std::int64_t wall_ns, std::int64_t mono_ns);

    // The datagram of the tick at mono_ns: the values at most AGE_MAX_MS old, the older one's age in ms rounded up. None when more speed frames
    // came at once than the car sends in AGE_MAX_MS: a source that was held sends what it missed, and that is old though its frame is new.
    Datagram datagram(std::int64_t mono_ns);

    const Counts& counts() const { return counts_; }

private:
    template <typename T>
    struct Held {
        T value;
        std::int64_t rx_mono_ns;
    };
    std::optional<Held<std::int32_t>> speed_;
    std::optional<Held<std::int8_t>> gear_;
    std::int64_t ahead_ns_ = 0;                            // how far the speed frames are ahead of twice their own pace
    std::int64_t speed_stamp_ns_ = 0;                      // the last speed frame's stamp, on the wall clock
    std::int64_t speed_empty_ns_ = 0;                      // it came after this, on the monotonic clock
    std::int64_t empty_wall_ns_, empty_mono_ns_;
    std::uint64_t seq_ = 0;
    Counts counts_;
};

}  // namespace clbackup
}  // namespace sdv

#endif
