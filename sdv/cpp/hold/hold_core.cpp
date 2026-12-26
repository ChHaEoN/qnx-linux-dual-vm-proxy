// hold_core.cpp -- see hold_core.hpp.
#include "hold_core.hpp"

#include <algorithm>
#include <cmath>

#include "sdvcpp/json.hpp"

namespace sdv {
namespace hold {

namespace {

bool flag(const json::Value& v, const char* key, bool& out) {
    const json::Value* x = v.get(key);
    if (x == nullptr || !x->is_bool()) return false;
    out = x->b;
    return true;
}

bool known_flag(const json::Value& v, const char* key, std::optional<bool>& out) {
    const json::Value* x = v.get(key);
    if (x == nullptr || !(x->is_null() || x->is_bool())) return false;
    if (x->is_bool()) out = x->b;
    return true;
}

// An object of so many members with a time.
bool line_of(const std::string& line, std::size_t members, json::Value& v, std::int64_t& t_ns) {
    json::Limits limits;
    limits.max_bytes = LINE_MAX_BYTES;
    std::string err;
    if (!json::parse(line, v, err, limits) || !v.is_object() || v.o.size() != members) return false;
    const json::Value* t = v.get("t");
    if (t == nullptr || !t->is_int() || t->i < 0 || t->i > INT64_MAX / 1000000) return false;
    t_ns = t->i * 1000000;
    return true;
}

}  // namespace

std::optional<Car> car_of(const std::string& line) {
    json::Value v;
    Car c;
    if (!line_of(line, 5, v, c.t)) return std::nullopt;
    const json::Value* speed = v.get("speed");
    if (speed == nullptr || !(speed->is_null() || speed->is_int() || speed->is_float())) return std::nullopt;
    if (!speed->is_null()) c.speed = speed->is_int() ? static_cast<double>(speed->i) : speed->f;
    if (!known_flag(v, "park", c.park) || !known_flag(v, "brake", c.brake) || !flag(v, "held", c.held)) return std::nullopt;
    return c;
}

std::optional<Controls> controls_of(const std::string& line) {
    json::Value v;
    Controls c;
    if (!line_of(line, 3, v, c.t) || !flag(v, "release", c.release) || !flag(v, "pedal", c.pedal)) return std::nullopt;
    return c;
}

const char* state_name(State s) {
    switch (s) {
        case State::Unknown: return "unknown";
        case State::NotParked: return "not-parked";
        case State::Standing: return "standing";
        case State::Parked: return "parked";
        case State::Holding: return "holding";
        case State::Held: return "held";
        case State::Overridden: return "overridden";
    }
    return "unknown";
}

void Hold::car(const Car& c) {
    if (car_ && c.t < car_->t) return;
    if (!(c.speed && *c.speed == 0.0 && c.park.value_or(false) && c.brake.value_or(false))) parked_since_.reset();    // between two ticks too
    car_ = c;
}

void Open::line(bool open, std::int64_t t) {
    if (!open) {
        since_.reset();
        return;
    }
    if (!since_ || t - last_ > ACT_GAP_NS) {
        since_ = t;
        lines_ = 0;
    }
    if (lines_ < OPEN_LINES) ++lines_;
    last_ = t;
}

// Both controls in every line for ACT_NS, no two lines further apart than ACT_GAP_NS, and the switch steadily open after the hold
// began: one line, a short press, a break, a switch that is stuck and one that bounces are none of them the act.
void Hold::controls(const Controls& c) {
    if (controls_t_ && c.t < *controls_t_) return;
    controls_t_ = c.t;
    release_open_.line(!c.release, c.t);
    pedal_open_.line(!c.pedal, c.t);
    if (release_open_.steady() && pedal_open_.steady()) pressed_ = false;
    if (!holding_ || overridden_) return;
    if (release_open_.steady()) let_go_ = true;
    if (!(let_go_ && c.release && c.pedal)) {
        act_since_.reset();
        return;
    }
    if (!act_since_ || c.t - act_last_ > ACT_GAP_NS) act_since_ = c.t;
    act_last_ = c.t;
    if (c.t - *act_since_ >= ACT_NS) {
        overridden_ = pressed_ = true;
        act_at_ = c.t;
    }
}

void Hold::engagement(std::optional<std::int64_t> value, std::int64_t t) {
    engagement_ = value;
    engagement_t_ = t;
}

void Hold::request(bool wanted, std::int64_t t) {
    if (!wanted) {
        asked_since_.reset();
        asked_last_.reset();
        return;
    }
    if (!asked_last_ || t - *asked_last_ > REQUEST_MAX_AGE_NS) asked_since_ = t;
    asked_last_ = t;
}

Word Hold::at(std::int64_t now) {
    const auto controls_within = [this, now](std::int64_t ns) { return controls_t_ && *controls_t_ <= now && now - *controls_t_ <= ns; };
    const bool asked = asked_last_ && now - *asked_last_ <= REQUEST_MAX_AGE_NS && now - *asked_since_ <= REQUEST_MAX_NS;
    if (holding_ && !overridden_ && !controls_within(CONTROLS_MAX_AGE_NS)) {        // the driver could not end it: the ten seconds begin again
        holding_ = false;
        act_since_.reset();
        parked_since_.reset();
    }
    if (!asked) {
        holding_ = overridden_ = let_go_ = false;
        act_since_.reset();
    }
    const auto fresh = [now](std::int64_t t) { return t <= now && now - t <= VALUE_MAX_AGE_NS; };
    const bool known = car_ && fresh(car_->t) && car_->speed && std::isfinite(*car_->speed) && car_->park && car_->brake && engagement_ &&
                       fresh(engagement_t_);
    const bool stands = known && *car_->speed == 0.0 && *car_->park && *car_->brake && *engagement_ == 0;
    if (!stands || pressed_) parked_since_.reset();
    else if (!parked_since_) parked_since_ = now;
    const bool parked = parked_since_ && now - *parked_since_ >= PARKED_FOR_NS;
    const bool paused = act_at_ && now - *act_at_ < HOLD_PAUSE_NS;

    if (asked && parked && !overridden_ && !holding_ && !paused && controls_within(VALUE_MAX_AGE_NS)) {
        holding_ = true;
        let_go_ = false;
        release_open_.reset();
    }
    // The word is taken back HOLD_KEPT_NS before the hold can end by itself or by the driver, so none that is on its way outlives it.
    const bool ends_soon = !asked || now - *asked_last_ > REQUEST_MAX_AGE_NS - HOLD_KEPT_NS || now - *asked_since_ > REQUEST_MAX_NS - HOLD_KEPT_NS ||
                           !controls_within(VALUE_MAX_AGE_NS) ||
                           (act_since_ && now - *act_since_ >= ACT_NS - HOLD_KEPT_NS);
    Word w;
    w.t = known ? std::min(car_->t, engagement_t_) : now;
    w.hold = holding_ && !overridden_;                         // kept while the values fail: the car is not let go by a lost line
    if (w.hold && act_since_ && now - act_last_ <= ACT_GAP_NS)
        w.release_in_s = static_cast<int>((ACT_NS - (act_last_ - *act_since_) + SEC - 1) / SEC);
    if (overridden_) w.state = State::Overridden;
    else if (!known) w.state = State::Unknown;
    else if (!stands) w.state = State::NotParked;
    else if (!parked) w.state = State::Standing;
    else {
        w.parked = true;
        w.inhibited = w.hold && car_->held && !ends_soon;
        w.state = w.inhibited ? State::Held : w.hold ? State::Holding : State::Parked;
    }
    return w;
}

}  // namespace hold
}  // namespace sdv
