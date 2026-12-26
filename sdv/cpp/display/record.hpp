// record.hpp -- one read of the databroker into one telemetry v2 record (sdv/cpp/display): sdv/display/mapping.yaml's rows.
//
// Read are TABLE's four rows, the hazard lights and, when asked for, the two drive-state values. A point with no value, another type, no timestamp or a number that is not finite
// is left out of the record, and so is gear 0, which is park, neutral and none alike: a field left out is shown as no
// value. estop, battery_pct and orin_c have no source and are never written.
// A field's sample time is the datapoint's own; the record's time and the Orin's heartbeat are the time of the read, and so
// is the hazard lights' sample time, whose rule sdv/display/mapping.yaml has. The mode's rules are in sdv/display/README.md
// (The driving mode); telemetry.py's mode_of is the reference of the one here.
#ifndef DISPLAY_RECORD_HPP
#define DISPLAY_RECORD_HPP

#include <array>
#include <cstdint>
#include <optional>
#include <string>
#include <utility>

#include "sdvcpp/kuksa.hpp"

namespace sdv {
namespace display {

constexpr std::size_t ROWS = 4;
// what a read asks for: TABLE's rows, then these three; the last two only with --drive-state
constexpr std::size_t HAZARD = ROWS, ENGAGEMENT = ROWS + 1, LEVEL = ROWS + 2, READ = ROWS + 1, READ_DRIVE = ROWS + 3;
constexpr const char* SOURCE = "orin:databroker";        // the prefix "orin:" is what the pages label as the vehicle's

enum class Convert { AsIs, RadToDeg, Gear };
struct Row {
    const char* field;
    const char* path;
    Convert convert;
};
extern const std::array<Row, ROWS> TABLE;

const char* path_of(std::size_t k);                      // the path of the k-th point, k < READ_DRIVE

using Points = std::array<kuksa::Datapoint, READ_DRIVE>; // in that order; one not asked for has no value

// The mode and its sample time from the engagement and the takeover level, or none.
std::optional<std::pair<std::string, std::int64_t>> mode_of(const kuksa::Datapoint& engagement, const kuksa::Datapoint& level, std::int64_t now_ns);

// Who gave a sign of life since the read before: the Pi 5 (cockpit.hpp), the Pi 4 and its cluster (pi4.hpp). no_picture: the Pi 4
// said that its cluster posts none, which is written as a heartbeat at 0, older than any; with neither, the cluster is not known.
// no_pi4, the same for the board: it was asked and does not answer.
struct Alive {
    bool pi5 = false, pi4 = false, cluster = false, no_picture = false, no_pi4 = false;
};

// The record's bytes. read_ns is the wall clock after the read; seq starts at 1.
std::string make_record(const Points& points, const Alive& alive, std::int64_t seq, std::int64_t read_ns);

}  // namespace display
}  // namespace sdv

#endif
