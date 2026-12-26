// cockpit.hpp -- whether the Pi 5 is alive, from the cockpit agent's report on this host (sdv/cpp/display).
//
// sdv/aaos/cockpit_agent.py writes REPORT_DIR/report.json: `cockpit_link` is "up" when its last poll of the Pi 5 was
// answered, "down" when not, and it touches the file at every poll. Alive is a report that says "up" and is no older than
// REPORT_MAX_AGE_S, three of the agent's polls. A report that says "down", an old, missing or unreadable one, one of
// another form and one whose time is ahead of the clock are not. The file is only read, and a link in its place is refused.
#ifndef DISPLAY_COCKPIT_HPP
#define DISPLAY_COCKPIT_HPP

#include <cstddef>
#include <cstdint>
#include <string>

namespace sdv {
namespace display {

constexpr std::size_t REPORT_MAX_BYTES = 4096;           // sdv/aaos/app_status.py's bound
constexpr int REPORT_MAX_AGE_S = 15;                     // design value: 3 * cockpit_agent.py's POLL_S

bool pi5_alive(const std::string& report, std::int64_t now_ns);

}  // namespace display
}  // namespace sdv

#endif
