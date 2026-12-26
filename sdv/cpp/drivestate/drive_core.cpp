// drive_core.cpp -- the rules of the engagement and the takeover level (sdv/cpp/drivestate). See drive_core.hpp.
#include "drive_core.hpp"

namespace sdv {
namespace drive {

namespace {

bool known(int mode) { return mode >= MODE_STOP && mode <= MODE_REMOTE; }

}  // namespace

// Only what somebody said: the vehicle that it is under manual control, or Autoware that its mode is LOCAL or REMOTE. Control
// that is off is not enough: it reads so too for a vehicle that is not ready, and for an Autoware node that has just started.
bool Drive::driver_has() const {
    return manual_ || (mode_ && (mode_->value.mode == MODE_LOCAL || mode_->value.mode == MODE_REMOTE));
}

// D2: after a silence, a state from before it is no longer known. One that arrived in it came from a stack that runs again.
bool Drive::on_heartbeat(std::int64_t at) {
    const bool silent = beat_ && at - *beat_ > HEARTBEAT_MAX_NS;
    if (silent) {
        if (mode_ && mode_->at - *beat_ <= HEARTBEAT_MAX_NS) mode_.reset();
        if (mrm_ && mrm_->at - *beat_ <= HEARTBEAT_MAX_NS) mrm_.reset();
    }
    beat_ = at;
    return silent;
}

void Drive::on_mode(std::int64_t at, const Mode& m) {
    if (m.mode != MODE_AUTONOMOUS && mode_ && mode_->value.mode == MODE_AUTONOMOUS && !driver_has()) left_ = at;
    if (known(m.mode) && m.control) manual_ = false;                                            // only a new report brings it back
    mode_ = Held<Mode>{at, m};
    judge(at);
}

void Drive::on_mrm(std::int64_t at, int state) {
    mrm_ = Held<int>{at, state};
    judge(at);
}

void Drive::on_control(std::int64_t at, int report) {
    manual_ = report == REPORT_MANUAL;
    judge(at);
}

// D4. Judged at each message, so a state that lasts less than a tick counts too.
void Drive::judge(std::int64_t at) {
    const int mrm = mrm_ ? mrm_->value : 0;
    if (driver_has()) left_.reset();
    const bool driving = (mode_ && mode_->value.mode == MODE_AUTONOMOUS) ||
                         (left_ && at - *left_ <= HEARTBEAT_MAX_NS);                             // the topics have no order
    if (mrm == MRM_NORMAL || driver_has())
        requested_ = false;
    else if (driving && mrm > MRM_NORMAL && mrm <= MRM_FAILED)
        requested_ = true;
}

std::optional<DriveState> Drive::at(std::int64_t now) const {
    if (beat_ && requested_) return DriveState{ENGAGE_ENDING, TAKEOVER_NOW};                     // D4: known or not
    if (!beat_ || now - *beat_ > HEARTBEAT_MAX_NS || !mode_ || !mrm_) return std::nullopt;       // D1, D2
    const Mode& m = mode_->value;
    if (!known(m.mode) || mrm_->value < MRM_NORMAL || mrm_->value > MRM_FAILED)
        return std::nullopt;                                                                    // D3
    if (mrm_->value != MRM_NORMAL && !driver_has()) return std::nullopt;                        // D6
    if (m.mode == MODE_AUTONOMOUS && m.control && !m.transition && !driver_has())
        return DriveState{ENGAGE_ENGAGED, TAKEOVER_NONE};                                       // D5
    return DriveState{};
}

}  // namespace drive
}  // namespace sdv
