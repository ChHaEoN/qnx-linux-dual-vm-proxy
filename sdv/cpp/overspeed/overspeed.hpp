// overspeed.hpp -- the pure core of the overspeed-warning app (sdv/cpp/overspeed): its configuration, the freshness of
// its one input, the decision with its hysteresis, and the lifecycle state. No I/O and no clock: the caller gives the
// time. sdv_overspeed_warning.cpp holds the I/O; sdv/apps/overspeed-warning/README.md says what the app is.
//
// THE DECISION. The warning goes on once the speed has been above limit + margin for ON_HOLD_NS without a break, and off
// at once when the speed is at or below the limit, or when there is no fresh speed. Between the two it stays as it was.
// An app that cannot see the speed warns of nothing and says so by its state, degraded.
//
// Every number here is a design value.
#ifndef SDV_OVERSPEED_HPP
#define SDV_OVERSPEED_HPP

#include <cstdint>
#include <optional>
#include <string>

namespace sdv {
namespace overspeed {

extern const char* const APP_NAME;                          // "overspeed-warning", the manifest's name
constexpr std::int64_t STEP_NS = 100000000;                 // design: one read of the speed
constexpr std::int64_t HEARTBEAT_NS = 1000000000;           // the AppState schema's period
constexpr std::int64_t INPUT_DEADLINE_NS = 500000000;       // hard-brake-hazard's INPUT_DEADLINE_S
constexpr std::int64_t FUTURE_NS = 100000000;               // design: a stamp this far ahead of the clock is still taken
constexpr std::int64_t ON_HOLD_NS = 500000000;              // design: how long the speed must stay above
constexpr int LIMIT_MIN_KMH = 5, LIMIT_MAX_KMH = 250;       // the cluster's QM feed takes a limit up to 250
constexpr int MARGIN_MAX_KMH = 20;                          // design
constexpr double SPEED_MAX_KMH = 1000.0;                    // design: more is no speed of a car

struct Config {
    std::string app_version;
    int limit_kmh = 0, margin_kmh = 0;
};
// The image's config.json: exactly app, app_version, limit_kmh and margin_kmh. False with a reason, never a value.
bool parse_config(const std::string& text, Config& out, std::string& why);

bool image_id_ok(const std::string& v);                     // the AppState schema's image_id
bool loopback_target(const std::string& target);            // 127.a.b.c:PORT

// The speed if it can be decided on: finite, 0..SPEED_MAX_KMH, its stamp at most INPUT_DEADLINE_NS old.
std::optional<double> fresh_speed(bool have, double kmh, std::int64_t stamp_ns, std::int64_t now_ns);

class Decision {
public:
    explicit Decision(const Config& c) : limit_(c.limit_kmh), on_above_(c.limit_kmh + c.margin_kmh) {}
    bool step(std::optional<double> kmh, std::int64_t mono_ns);   // the warning after this read
    bool on() const { return on_; }

private:
    int limit_, on_above_;
    bool on_ = false, above_ = false;
    std::int64_t since_ns_ = 0;
};

const char* state_name(bool answered, bool fresh, bool stopping);   // starting, running, degraded, stopping

}  // namespace overspeed
}  // namespace sdv

#endif
