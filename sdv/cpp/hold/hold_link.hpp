// hold_link.hpp -- the datagrams between the vehicle's side of sdv-hold and the guest's, and the files beside them (sdv/cpp/hold).
//
// A datagram is 64 hex digits, a space and one compact JSON object: HMAC-SHA256 under the vehicle's key over the object's bytes.
//   guest -> vehicle  {"to":"vehicle","ask":<32 hex>,"seen":<32 hex>,"prevent":<bool>}
//   vehicle -> guest  {"to":"guest","ask":<32 hex>,"n":<int>,"next":<32 hex>,"parked":<bool>,"inhibited":<bool>,"age_ms":<int>}
// `ask` is the guest's random number: a reply to another one, or one whose n is not higher than the last, is old. `seen` is the
// vehicle's random number from its last reply, which lives NUMBER_LIFE_NS: an ask that does not carry the current one, or carries it
// too late, renews nothing and ends nothing. No form
// carries the driver's act, so no datagram can end a hold but the one that ends the guest's own request.
#ifndef SDV_HOLD_LINK_HPP
#define SDV_HOLD_LINK_HPP

#include <cstdint>
#include <optional>
#include <string>

namespace sdv {
namespace hold {

constexpr std::size_t DATAGRAM_MAX = 512;
constexpr std::int64_t NUMBER_LIFE_NS = 2000000000;            // design: an ask held back for longer starts nothing; three may be lost

struct Ask {
    std::string ask, seen;
    bool prevent = false;
};
struct Reply {
    std::string ask, next;
    std::int64_t n = 0;
    bool parked = false, inhibited = false;
    std::int64_t age_ms = 0;
};

std::string hmac_sha256_hex(const std::string& key, const std::string& bytes);
std::string random_hex();                                      // 32 hex digits of the kernel's; "" when it has none
std::string seal(const std::string& key, const Ask& a);
std::string seal(const std::string& key, const Reply& r);
std::optional<Ask> open_ask(const std::string& key, const std::string& datagram);
std::optional<Reply> open_reply(const std::string& key, const std::string& datagram);

// The vehicle's side of the exchange: which asks count. Every time here is the monotonic clock's.
class Vehicle {
public:
    Vehicle(const std::string& first, std::int64_t now) : current_(first), since_(now) {}
    // Whether it counts. `next` is the number from now on when it does, and when the one before has lived out.
    bool counts(const Ask& a, const std::string& next, std::int64_t now);
    const std::string& current() const { return current_; }

private:
    std::string current_;
    std::int64_t since_;
};

// The guest's side: which replies count, and the time their word carries.
class Guest {
public:
    void sent(const std::string& ask, std::int64_t now) { ask_ = ask; sent_ = now; n_ = 0; }
    std::optional<std::int64_t> counts(const Reply& r);        // the time of the oldest value under the word
    const std::string& seen() const { return seen_; }

private:
    std::string ask_, seen_;
    std::int64_t sent_ = 0, n_ = 0;
};

// The key of the vehicle: 64 hex digits and a newline in a regular file no other account can read. "" and why otherwise.
std::string key_of(const std::string& path, std::string& why);
// ota_update.drive_requested: a request of the right form, not from the future and renewed within the last 15 s.
bool drive_requested(const std::string& path, std::int64_t wall_ns);
// This start of the kernel, by its own random id; "" when it cannot be read.
std::string boot_id();
// The vehicle's file as ota-lite reads it, through a rename, mode 0644: the word's time by both clocks, and the start they belong to.
bool write_word(const std::string& path, std::int64_t wall_ns, std::int64_t mono_ns, const std::string& boot, bool parked, bool inhibited);

}  // namespace hold
}  // namespace sdv

#endif
