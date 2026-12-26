// feed.hpp -- the feed v2 datagram one read makes: its slots, the age rules and the encoder (sdv/cpp/clfeed).
//
// sdv/cluster/feed.py's pack2 and clfeed.py's encode2 for what broker mode can send, byte for byte and count for count on
// the cases of tests/test_sdv_score_orin.py. The layout is in sdv/cluster/cl_feed.h. No clock, socket or gRPC here.
#ifndef CLFEED_FEED_HPP
#define CLFEED_FEED_HPP

#include <array>
#include <cstddef>
#include <cstdint>
#include <string>

namespace sdv {
namespace clfeed {

// Design values, feed.py's.
constexpr int AGE_MAX_MS = 500;                          // FEED_AGE_MAX_MS: the age bound of the fast slots
constexpr int DRIVE_AGE_MAX_MS = 300;                    // the age bound of the engagement and the takeover level
constexpr int SLOW_AGE_MAX_MS = 5000;                    // the age bound of the slow ones
constexpr std::size_t FEED_BYTES = 96;
constexpr std::size_t SLOTS = 11;                        // the slots of a plain read, TABLE's first
constexpr std::size_t SLOTS_DRIVE = 13;                  // with --drive-state: the engagement and the takeover level too

// A stamp in ns: the API's seconds are an int64, so their ns do not fit one.
__extension__ typedef __int128 wide;

// The typed field that holds a data point's value. Other is every field that no slot takes.
enum class Kind { None, Float, Int32, Uint32, Bool, Other };

struct Point {
    Kind kind = Kind::None;
    float f = 0.0F;
    std::int64_t i = 0;                                  // int32, uint32 and bool
    bool has_stamp = false;
    wide stamp_ns = 0;
};
using Points = std::array<Point, SLOTS_DRIVE>;

// How a slot is aged: Fast makes the datagram's age, Slow has the longer bound and never enters it.
// The hazard is slow: its provider writes it again every second, so its stamp is that provider's last sign of life.
enum class Age { Fast, Slow };

struct Slot {
    const char* path;                                    // the databroker's signal
    Kind kind;
    Age age;
    unsigned bit;                                        // in the flags
    std::size_t offset;                                  // in the datagram
};
extern const std::array<Slot, SLOTS_DRIVE> TABLE;        // in the order the read asks for them, PATHS_DRIVE's

// feed.py's counters by its names. No `refused`: cl-feed has no socket.
struct Counts {
    unsigned long long ticks = 0, sent = 0, send_failed = 0, read_failed = 0, valueless = 0, wrong_type = 0, untimed = 0,
                       over_age = 0, not_finite = 0, age_negative = 0, level_rule = 0, late = 0;
};
std::string summary(const Counts& n);                    // "stopped: ticks=N sent=N ..."

// When each slot's stamp was first read, kept from tick to tick: its age then, and the monotonic time.
struct Ages {
    struct Held {
        bool have = false;
        wide stamp_ns = 0, age_ns = 0, mono_ns = 0;
    };
    std::array<Held, SLOTS_DRIVE> slots;
};

// The datagram of one read's first `slots` points, with the producer's rule: an engaged state that has no takeover level is
// sent with level 2. now_ns is the wall clock, the stamps' own, and mono_ns, read before it, goes into the
// datagram. The two are compared once per stamp, when it is first read; from then on its age grows with mono_ns, so a wall clock
// that is set makes no old value young. Each slot left out is counted in n by why.
std::array<unsigned char, FEED_BYTES> pack(const Points& points, std::size_t slots, std::uint64_t seq, std::int64_t now_ns,
                                           std::uint64_t mono_ns, Ages& ages, Counts& n);

}  // namespace clfeed
}  // namespace sdv

#endif
