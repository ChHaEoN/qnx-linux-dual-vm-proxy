// drive_core.hpp -- what the cluster is told of the automated driving: the engagement and the takeover level, from three
// Autoware AD API topics and the vehicle's own report of who controls it (sdv/cpp/drivestate). The rules are in README.md, by the ids used here.
//
// C++17 and its standard library only: no ROS header, file, socket or clock. Each call is given the time, in ns of one
// monotonic clock. Not for two threads at once.
#ifndef SDV_DRIVE_CORE_HPP
#define SDV_DRIVE_CORE_HPP

#include <cstdint>
#include <optional>

namespace sdv {
namespace drive {

// The heartbeat's silence that ends every value: three of the AD API's periods of 100 ms, so one lost heartbeat ends nothing,
// and less than the feeder's age bound and the cluster's stale bound (CL_STALE_MS). A design value.
constexpr std::int64_t HEARTBEAT_MAX_NS = 300 * std::int64_t{1000000};

// autoware_adapi_v1_msgs' constants; 0 is UNKNOWN in both.
enum : int { MODE_STOP = 1, MODE_AUTONOMOUS = 2, MODE_LOCAL = 3, MODE_REMOTE = 4 };              // OperationModeState.mode
enum : int { MRM_NORMAL = 1, MRM_OPERATING = 2, MRM_SUCCEEDED = 3, MRM_FAILED = 4 };             // MrmState.state
constexpr int REPORT_MANUAL = 4;                          // autoware_vehicle_msgs' ControlModeReport.mode, the one value that is used

// The cluster feed's values (sdv/cluster/cl_state.h).
enum : int { ENGAGE_MANUAL = 0, ENGAGE_ENGAGED = 1, ENGAGE_ENDING = 2 };
enum : int { TAKEOVER_NONE = 0, TAKEOVER_NOW = 2 };      // level 1 is never made: no state of the stack says one is coming

struct Mode {                                            // /api/operation_mode/state
    int mode = 0;
    bool control = false;                                // is_autoware_control_enabled
    bool transition = false;                             // is_in_transition
};

struct DriveState {
    int engagement = ENGAGE_MANUAL;
    int level = TAKEOVER_NONE;
    bool operator==(const DriveState& o) const { return engagement == o.engagement && level == o.level; }
};

class Drive {
public:
    // Each at its arrival. on_heartbeat says whether a silence longer than HEARTBEAT_MAX_NS ended with it (D2).
    bool on_heartbeat(std::int64_t at);
    void on_mode(std::int64_t at, const Mode& m);
    void on_mrm(std::int64_t at, int state);
    void on_control(std::int64_t at, int report);        // the vehicle's ControlModeReport; a source without it never calls this

    // The state at `now`; nullopt is "no value", and then nothing may be published.
    std::optional<DriveState> at(std::int64_t now) const;

private:
    template <class T>
    struct Held {
        std::int64_t at = 0;
        T value{};
    };
    bool driver_has() const;                             // README.md, "Who has the car"
    void judge(std::int64_t at);

    std::optional<std::int64_t> beat_;
    std::optional<Held<Mode>> mode_;
    std::optional<Held<int>> mrm_;
    std::optional<std::int64_t> left_;                   // when a mode message ended AUTONOMOUS, the driver not having the car
    bool manual_ = false;                                // the vehicle's last report was MANUAL, and no mode message since says control is on
    bool requested_ = false;                             // D4: a takeover request stands
};

}  // namespace drive
}  // namespace sdv

#endif
