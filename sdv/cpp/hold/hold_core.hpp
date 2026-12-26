// hold_core.hpp -- the rules of sdv-hold: when the car is parked, when it is held, and what ends the hold (sdv/cpp/hold).
//
// Pure: it takes the car's lines, the engagement and the update's request with their times, and says at each tick what the word is
// and what is asked of the car. Every time is this host's monotonic clock in nanoseconds. README.md has the rules.
#ifndef SDV_HOLD_CORE_HPP
#define SDV_HOLD_CORE_HPP

#include <cstdint>
#include <optional>
#include <string>

namespace sdv {
namespace hold {

constexpr std::int64_t SEC = 1000000000;
constexpr std::int64_t TICK_NS = SEC / 10;
constexpr std::int64_t VALUE_MAX_AGE_NS = SEC;                 // ota_kuksa.MAX_AGE_S
constexpr std::int64_t PARKED_FOR_NS = 10 * SEC;               // ota_lite.STANDSTILL_S
constexpr std::int64_t REQUEST_MAX_AGE_NS = 15 * SEC;          // ota_update.DRIVE_REQUEST_MAX_AGE_S
constexpr std::int64_t REQUEST_MAX_NS = 7200 * SEC;            // ota_update.DRIVE_REQUEST_HOLD_S
constexpr std::int64_t ACT_NS = 3 * SEC;                       // the driver's act: this long without a break
constexpr std::int64_t ACT_GAP_NS = SEC / 2;                   // lines further apart than this are a break
constexpr std::int64_t WORD_MAX_AGE_NS = 3 * SEC / 2;          // ota_update.WORD_MAX_AGE_S: the oldest word an updater takes
constexpr std::int64_t HOLD_KEPT_NS = WORD_MAX_AGE_NS + SEC / 2;    // ota_update.HOLD_KEPT_S: the car keeps the hold this long after the last line
constexpr std::int64_t CONTROLS_MAX_AGE_NS = 3 * SEC;          // design: a hold whose driver's controls are not read ends after this
constexpr std::int64_t HOLD_PAUSE_NS = 60 * SEC;               // design: no new hold for this long after the driver's act
constexpr std::int64_t OPEN_NS = SEC / 5;                      // design: a control counts as let go after this long open ...
constexpr int OPEN_LINES = 3;                                  // ... and this many lines, whichever is longer
static_assert(ACT_NS > HOLD_KEPT_NS && CONTROLS_MAX_AGE_NS >= VALUE_MAX_AGE_NS + HOLD_KEPT_NS, "the word would outlive the hold");
constexpr std::size_t LINE_MAX_BYTES = 512;

// The car's values, one form of its lines. An empty optional is a value that the car does not know.
struct Car {
    std::int64_t t = 0;
    std::optional<double> speed;                               // km/h
    std::optional<bool> park, brake;                           // the park lock, the parking brake
    bool held = false;                                         // the car refuses the driver's release of the parking brake
};
// The driver's two controls, the other form: a line of their own, so that no value of the car can take them along when it is wrong.
struct Controls {
    std::int64_t t = 0;
    bool release = false, pedal = false;                       // the brake's release switch, the foot brake
};
// {"t":<ms>,"speed":..,"park":..,"brake":..,"held":..} and {"t":<ms>,"release":..,"pedal":..}: exactly these, nothing on another form.
std::optional<Car> car_of(const std::string& line);
std::optional<Controls> controls_of(const std::string& line);

enum class State { Unknown, NotParked, Standing, Parked, Holding, Held, Overridden };
const char* state_name(State s);

struct Word {
    State state = State::Unknown;
    bool parked = false, inhibited = false;
    std::int64_t t = 0;                                        // of the oldest value under it; the tick's own while there is none
    bool hold = false;                                         // asked of the car: refuse the release of the parking brake
    int release_in_s = -1;                                     // while the driver's act runs: the seconds left of it
};

// How long a control has been seen open without a break.
class Open {
public:
    void line(bool open, std::int64_t t);
    void reset() { since_.reset(); }
    bool steady() const { return since_ && lines_ >= OPEN_LINES && last_ - *since_ >= OPEN_NS; }

private:
    std::optional<std::int64_t> since_;
    std::int64_t last_ = 0;
    int lines_ = 0;
};

class Hold {
public:
    void car(const Car& c);                                    // a line; one earlier than the line before it is dropped
    void controls(const Controls& c);                          // the same
    void engagement(std::optional<std::int64_t> value, std::int64_t t);
    void request(bool wanted, std::int64_t t);                 // a word of the update's side: renewed, or ended at once
    Word at(std::int64_t now);

private:
    std::optional<Car> car_;
    std::optional<std::int64_t> controls_t_;
    Open release_open_, pedal_open_;
    std::optional<std::int64_t> engagement_;
    std::int64_t engagement_t_ = 0;
    std::optional<std::int64_t> asked_since_, asked_last_;
    std::optional<std::int64_t> parked_since_;
    bool holding_ = false;                                     // asked of the car since this request found it parked
    bool overridden_ = false;                                  // the driver ended it: until this request ends
    bool let_go_ = false;                                      // the release switch was steadily open since the hold began
    bool pressed_ = false;                                     // the act's controls are not let go yet: the car is not parked before that
    std::optional<std::int64_t> act_at_;                       // the last act, across requests
    std::optional<std::int64_t> act_since_;
    std::int64_t act_last_ = 0;
};

}  // namespace hold
}  // namespace sdv

#endif
