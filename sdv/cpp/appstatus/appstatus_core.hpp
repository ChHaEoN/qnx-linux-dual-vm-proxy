// appstatus_core.hpp -- the Orin-to-app status's sender in C++ (sdv/cpp/appstatus).
//
// A port of sdv/aaos/app_status.py (AP3's sender), which stays in the tree unchanged as the reference and is never
// deployed: the binary sdv-app-status is. Each function takes and gives what the Python's of the same name does, and a
// refusal's text is the Python's byte for byte (tests/test_sdv_aaos_app_status.py runs AP3's cases against both). It
// reads the OTA status file and the cockpit agent's report, refuses the whole send on one file off its rules, and sends
// the allowlisted keys as one explicit `am broadcast` over adb, the argv built word by word and run through sdvcpp's
// runner (no shell). The serial is held to sdvcpp's serial_kind (vhal_form's rule, E1).
//
// Where the C++ is stricter than the reference (each is a refusal of the whole send, so nothing is sent where the Python
// would send): the files are parsed by sdvcpp's strict JSON reader, which refuses an int outside int64, a float that
// overflows, a lone surrogate escape and nesting deeper than 64, all of which json.loads takes (a report the agent writes
// holds none of them). Where it differs and nothing reads the difference: adb runs with sdvcpp's fixed environment (PATH
// and LANG=C, the caller's is not passed on), and an `--adb` that is not an absolute path is resolved first as
// subprocess resolves it (a name on the caller's PATH, a relative path against the working directory), so the child's
// argv[0] is the resolved path. Where the two differ on output no real adb gives, the C++ failing safe (exit 1, nothing
// more sent): a completion line whose code has more than 4300 digits ends the Python in int()'s ValueError (a traceback,
// exit 1) and the C++ in "no completion line" (exit 1); output past the runner's bound (16 MiB) with the completion line
// after it is cut, so the C++ exits 1 where the Python reads the line; and a bare `--adb` name whose first hit on PATH is
// executable but no program (no format the kernel runs) ends the C++ in exit 1 where subprocess goes on to the next PATH
// entry. The one clock read here is the wall clock, for the report's age; the adb timeout is the runner's, on
// CLOCK_MONOTONIC.
#ifndef SDV_APPSTATUS_CORE_HPP
#define SDV_APPSTATUS_CORE_HPP

#include <functional>
#include <optional>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

#include "sdvcpp/json.hpp"

namespace sdv {
namespace appstatus {

extern const char* const PACKAGE;                        // "sdv.cockpit"
extern const char* const COMPONENT;                      // PACKAGE + "/.StatusReceiver"
extern const char* const ACTION;                         // "sdv.cockpit.action.STATUS"
extern const char* const LINK_KEY;                       // "cockpit_link"
extern const std::vector<std::string> OTA_KEYS;          // image_id, scenario, result: ota_lite's status record, in order
extern const std::vector<std::string> APP_KEYS;          // app_name, app_state: ota_lite's name and state, in order
extern const std::vector<std::string> WISH_KEYS;         // wish_key, wish_reason: the last refused wish
extern const std::vector<std::string> KEYS;              // OTA_KEYS + LINK_KEY + APP_KEYS + WISH_KEYS
extern const char* const WISH_FILE;                      // the agent's file beside its report: cockpit_rule's REFUSED_FILE
extern const std::vector<std::string> WISH_SETTINGS;     // cockpit_rule's SETTABLE
extern const std::vector<std::string> WISH_REASONS;      // cockpit_rule's REFUSALS
extern const std::vector<std::string> RESULTS;           // applied, rolled-back, refused
extern const std::vector<std::string> LINKS;             // up, down
extern const char* const IMAGE_ID_PATTERN;               // the Python's IMAGE_ID_RE, which image_id_ok implements
extern const char* const SCENARIO_PATTERN;               // SCENARIO_RE, which scenario_ok implements
extern const std::vector<std::string> APP_STATES;        // the file's: running, missing, missing-until-parked
extern const char* const APP_NOT_KNOWN;                  // the broadcast's fourth: nobody has looked at the app lately
extern const char* const APP_NAME_PATTERN;               // APP_NAME_RE, which app_name_ok implements
extern const char* const WORD_PATTERN;                   // WORD_RE, which word_ok implements
extern const char* const DONE_PATTERN;                   // DONE_RE, which completion_code implements
extern const char* const STATUS_PATH;                    // ota_lite's STATUS_DIR and STATUS_FILE
constexpr std::size_t STATUS_MAX_BYTES = 256;            // ota_lite's STATUS_MAX_BYTES
constexpr std::size_t REPORT_MAX_BYTES = 4096;           // design: the agent's report holds the table's keys and the link
constexpr double REPORT_MAX_AGE_S = 60.0;                // design: many polls of the agent, each of which sets the time
constexpr std::size_t APP_STATE_MAX_BYTES = 128;         // design: a name and a state fit
constexpr double APP_STATE_MAX_AGE_S = 60.0;             // design: ota_lite sets the time at each look; older, all but `missing` is not known
constexpr std::size_t WISH_MAX_BYTES = 128;              // design: the longest key and reason fit
constexpr double WISH_MAX_AGE_S = 60.0;                  // design: the report's
constexpr double WISH_AHEAD_S = 5.0;                     // design: one poll of the agent
constexpr double ADB_TIMEOUT_S = 4.0;                    // design: under cockpitpush's STATUS_TIMEOUT_NS
constexpr int TAKEN = 1;                                 // design: the receiver kept the status
constexpr int REFUSED = 2;                               // design: the receiver ran and refused it
constexpr std::size_t INT_MAX_STR_DIGITS = 4300;         // Python's sys.int_info.default_max_str_digits: int()'s limit

// A file, a key, a value or a serial outside the rules: nothing is sent. what() is the Python Refused's text.
class Refused : public std::runtime_error {
public:
    using std::runtime_error::runtime_error;
};

using Text = std::optional<std::string>;                 // a status value: a string, or the file's null
using Pairs = std::vector<std::pair<std::string, Text>>;

bool image_id_ok(const std::string& v);                  // IMAGE_ID_RE.fullmatch
bool scenario_ok(const std::string& v);                  // SCENARIO_RE.fullmatch
bool app_name_ok(const std::string& v);                  // APP_NAME_RE.fullmatch, at most 32 characters
bool word_ok(const std::string& w);                      // WORD_RE.match (to the end)

// Whether value is one the key may carry; never for a key outside KEYS (the allowlist).
bool value_ok(const std::string& key, const json::Value& value);
bool value_ok(const std::string& key, const Text& value);

// pathlib.Path(p) as a POSIX path: '' and '.' are '.', repeated and trailing slashes and '.' parts dropped.
std::string py_path(const std::string& p);

// The status file's three keys in OTA_KEYS' order, nullopt when there is no file; Refused when it is not ota_lite's form.
std::optional<Pairs> read_status(const std::string& path);
// The report's cockpit_link, nullopt when there is no file; or an `up` last touched more than REPORT_MAX_AGE_S ago;
// Refused when it has no link of its two values.
std::optional<std::string> read_link(const std::string& path);
// The app-state file's name and state as APP_KEYS' pairs. The state is APP_NOT_KNOWN for one but `missing` last touched more than
// APP_STATE_MAX_AGE_S ago, and, with a null name, when there is no file; Refused when it is not ota_lite's form.
Pairs read_app(const std::string& path);
// The last refused wish as WISH_KEYS' pairs, from WISH_FILE beside the report; nullopt when there is none to show: no file, one off its
// form or one last touched more than WISH_MAX_AGE_S ago or more than WISH_AHEAD_S ahead of the clock. It never throws: it is only information.
std::optional<Pairs> read_wish(const std::string& report_path);
// word, or Refused when it holds a character outside WORD_RE's set.
const std::string& device_word(const std::string& word);
// The adb argv of one explicit broadcast of pairs; Refused else.
std::vector<std::string> broadcast_argv(const std::string& adb, const std::string& serial, const Pairs& pairs);
Pairs pairs_of(const std::optional<Pairs>& status, const std::optional<std::string>& link, const std::optional<Pairs>& app,
               const std::optional<Pairs>& wish);

// The first completion line's result code as Python's int prints it ("-0" is "0", "007" is "7"), from adb's output
// decoded as UTF-8 with replacement and split as str.splitlines() splits; nullopt when no line opens with it, or when any
// line that does carries a code of more than INT_MAX_STR_DIGITS digits (the Python's int() raises on it).
std::optional<std::string> completion_code(const std::string& out);

struct AdbResult {
    int rc = -1;                                         // the exit status; -N for a signal N; -1 timed out or not started
    std::string out;                                     // stdout and stderr together
};
using Runner = std::function<AdbResult(const std::vector<std::string>& argv, double timeout_s)>;
AdbResult run_adb(const std::vector<std::string>& argv, double timeout_s);

// Read the files, send their allowlisted keys in one broadcast; the CLI's exit status, its lines appended to err.
int send(const std::string& adb, const std::string& serial, const std::string& status_path,
         const std::optional<std::string>& report_path, const std::optional<std::string>& app_path, const Runner& runner,
         std::string& err);

}  // namespace appstatus
}  // namespace sdv

#endif
