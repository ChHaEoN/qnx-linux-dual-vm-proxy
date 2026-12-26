// sdv_drive_node.cpp -- three Autoware AD API topics and the vehicle's control mode to the lines
// sdv-drive-state reads (sdv/scenenode).
//
//     sdv_drive_node            the lines on stdout, until SIGINT or SIGTERM
//     sdv_drive_node --sources  the digest of the sources it was built from
//
// The ROS half of the engagement and takeover producer. The other half needs gRPC and the databroker, runs on the host and
// has every rule of what the cluster is told: sdv/cpp/drivestate, whose README has the form of a line. Here are the
// subscriptions and each message's arrival on the monotonic clock, which a container and its host share.
//
// The heartbeat is asked for BEST_EFFORT and VOLATILE, as it is offered; the operation mode and the MRM state are latched,
// so they are asked for RELIABLE and TRANSIENT_LOCAL. sdv-drive-state forgets both after a silence of the heartbeat
// (its D2). A stack that only stalled does not publish them again by itself, so this node asks for them anew at the
// heartbeat that ends such a silence. The vehicle's report of who controls it is asked for as Autoware's own nodes ask for it.
//
// It publishes nothing. One thread. Exit status: 0 on a signal; 1 the reader of stdout is gone, or a failure; 2 a command
// line not of the form above.
#include <unistd.h>

#include <cerrno>
#include <chrono>
#include <csignal>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <memory>
#include <optional>
#include <stdexcept>
#include <string>

#include "autoware_adapi_v1_msgs/msg/heartbeat.hpp"
#include "autoware_adapi_v1_msgs/msg/mrm_state.hpp"
#include "autoware_adapi_v1_msgs/msg/operation_mode_state.hpp"
#include "autoware_vehicle_msgs/msg/control_mode_report.hpp"
#include "drive_core.hpp"
#include "rclcpp/rclcpp.hpp"
#include "sdvcpp/clock.hpp"

#ifndef SDV_SCENENODE_SOURCES
#error "SDV_SCENENODE_SOURCES names the sources digest (build_image.py passes it)"
#endif

namespace {

namespace drive = sdv::drive;
using autoware_adapi_v1_msgs::msg::Heartbeat;
using autoware_adapi_v1_msgs::msg::MrmState;
using autoware_adapi_v1_msgs::msg::OperationModeState;
using autoware_vehicle_msgs::msg::ControlModeReport;

static_assert(OperationModeState::STOP == drive::MODE_STOP && OperationModeState::AUTONOMOUS == drive::MODE_AUTONOMOUS &&
              OperationModeState::LOCAL == drive::MODE_LOCAL && OperationModeState::REMOTE == drive::MODE_REMOTE);
static_assert(MrmState::NORMAL == drive::MRM_NORMAL && MrmState::MRM_OPERATING == drive::MRM_OPERATING &&
              MrmState::MRM_SUCCEEDED == drive::MRM_SUCCEEDED && MrmState::MRM_FAILED == drive::MRM_FAILED);
static_assert(ControlModeReport::MANUAL == drive::REPORT_MANUAL);

volatile std::sig_atomic_t stop = 0;
void on_signal(int) { stop = 1; }

std::int64_t now_ms() { return sdv::clock::mono_ns() / 1000000; }

// One line, whole.
void say(std::int64_t t_ms, const std::string& rest) {
    const std::string line = "{\"t\":" + std::to_string(t_ms) + ",\"type\":" + rest + "}\n";
    for (std::size_t from = 0; from < line.size();) {
        const ssize_t n = ::write(STDOUT_FILENO, line.data() + from, line.size() - from);
        if (n < 0 && errno != EINTR) throw std::runtime_error("stdout");
        if (n > 0) from += static_cast<std::size_t>(n);
    }
}

const char* word(bool b) { return b ? "true" : "false"; }

class Listener : public rclcpp::Node {
public:
    Listener()
        : Node("sdv_drive_node", rclcpp::NodeOptions()
                                     .use_global_arguments(false)
                                     .enable_rosout(false)
                                     .start_parameter_services(false)
                                     .start_parameter_event_publisher(false)
                                     .parameter_overrides({{"start_type_description_service", false}})) {
        ask();
        heartbeat_ = create_subscription<Heartbeat>("/api/system/heartbeat", rclcpp::QoS(rclcpp::KeepLast(10)).best_effort(),
                                                    [this](const Heartbeat&) {
                                                        const std::int64_t t = now_ms();
                                                        renew_ = renew_ || (beat_ && (t - *beat_) * 1000000 > drive::HEARTBEAT_MAX_NS);
                                                        beat_ = t;
                                                        say(t, "\"heartbeat\"");
                                                    });
        control_ = create_subscription<ControlModeReport>("/vehicle/status/control_mode", rclcpp::QoS(rclcpp::KeepLast(1)).reliable(),
                                                          [](const ControlModeReport& m) {
                                                              say(now_ms(), "\"control\",\"report\":" + std::to_string(m.mode));
                                                          });
    }
    // Outside the callbacks: the latched two asked for again when a silence has ended.
    void renew() {
        if (renew_) ask();
        renew_ = false;
    }

private:
    void ask() {
        const auto latched = rclcpp::QoS(rclcpp::KeepLast(1)).reliable().transient_local();
        mode_ = create_subscription<OperationModeState>("/api/operation_mode/state", latched, [](const OperationModeState& m) {
            say(now_ms(), "\"mode\",\"mode\":" + std::to_string(m.mode) + ",\"control\":" + word(m.is_autoware_control_enabled) +
                              ",\"transition\":" + word(m.is_in_transition));
        });
        mrm_ = create_subscription<MrmState>("/api/fail_safe/mrm_state", latched, [](const MrmState& m) {
            say(now_ms(), "\"mrm\",\"state\":" + std::to_string(m.state));
        });
    }

    rclcpp::SubscriptionBase::SharedPtr heartbeat_, control_, mode_, mrm_;
    std::optional<std::int64_t> beat_;
    bool renew_ = false;
};

}  // namespace

int main(int argc, char** argv) {
    struct sigaction sa {};                              // first: a container's first process ignores a signal it does not take
    sa.sa_handler = on_signal;
    ::sigaction(SIGINT, &sa, nullptr);
    ::sigaction(SIGTERM, &sa, nullptr);
    sa.sa_handler = SIG_IGN;                             // a reader that is gone is a failed write
    ::sigaction(SIGPIPE, &sa, nullptr);
    if (argc == 2 && std::strcmp(argv[1], "--sources") == 0) {
        std::printf("%s\n", SDV_SCENENODE_SOURCES);
        return 0;
    }
    if (argc != 1) {
        std::fputs("usage: sdv_drive_node\n", stderr);
        return 2;
    }
    try {
        rclcpp::InitOptions init;
        init.auto_initialize_logging(false);             // no log file
        rclcpp::init(1, argv, init, rclcpp::SignalHandlerOptions::None);
        {
            const auto node = std::make_shared<Listener>();
            rclcpp::executors::SingleThreadedExecutor executor;
            executor.add_node(node);
            while (stop == 0) {
                executor.spin_once(std::chrono::milliseconds(100));
                node->renew();
            }
        }
        rclcpp::shutdown();
        return 0;
    } catch (const std::exception&) {                    // its words are ROS's and may name a path
        std::fputs("sdv_drive_node: fatal: ROS did not start, or stdout is gone\n", stderr);
        return 1;
    }
}
