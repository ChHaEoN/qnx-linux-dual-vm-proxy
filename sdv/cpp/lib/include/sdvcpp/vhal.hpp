// vhal.hpp -- the AAOS bridge's checks every C++ launcher of the Orin's side runs (sdv/cpp, sdvcpp; the cpp-rewrite plan's
// CPP-0, its E1).
//
// Ports, held equal to their Python originals by tests/test_sdv_cpp_base.py on one fixture set (E1): vhal_form.serial_kind
// and vhal_orin's route_device, find_server, listeners and server_argv. Each takes and gives what the Python does and
// refuses with the Python's text, byte for byte; sdv/aaos/vhal_orin.py and vhal_form.py are not changed and stay the
// reference. Where the C++ is stricter it says so here:
//   - serial_kind's refusal names the rule, never the serial (the Python's text shows the value): no address in an output;
//   - route_device reads `ip -j route get` with the strict JSON reader (json.hpp): an answer with a duplicate key, NaN or
//     an int outside int64 is "not understood" where json.loads would take it;
//   - route_device refuses ("cannot be read there: the route cannot be checked") where /sys/class/net cannot be read at a
//     node of the route (a node this user may not search, a brif it may not list), where pathlib raises PermissionError;
//     it also refuses a node it may search but not list, which pathlib's glob passes over;
//   - listeners follows a link at net/tcp or net/tcp6 as vhal_orin's read_text does, but takes only a regular file within
//     its bound (a FIFO there gives nothing, where read_text would wait); an address is printed in Python 3.12's form
//     (3.13 prints an IPv4-mapped IPv6 address dotted).
// And where it is equal only in part: route_device's "not a unicast route (...)" text for a `type` that is a list or an
// object is vhal_orin's for ASCII and Latin-1 code points only; another code point str.isprintable() refuses (U+2028,
// U+200B, U+FEFF ...) Python's repr writes as a hex escape, the C++ keeps it and the printable filter then shows it as '?'.
// Only a broken or hostile `ip` answers so.
// A query runs through a Runner, as vhal_orin's does: the tool's stdout and stderr together, decoded as UTF-8 with
// replacement, its exit status (a signal as -N, as subprocess gives it), or the Python exception class the call would
// have raised (FileNotFoundError, PermissionError, OSError, TimeoutExpired). It differs from vl._run in two ways:
//   - run_query gives the tool the runner's fixed environment (PATH=/usr/sbin:/usr/bin:/sbin:/bin, LANG=C; no HOME, no
//     DOCKER_* variable, no XDG_RUNTIME_DIR), where vl._run passes the caller's: a tool that needs another environment
//     answers otherwise, and a caller that needs one names it through a Runner of its own;
//   - route_device takes an answer of at most 1 MiB (the JSON reader's bound): a longer one is "not understood", where
//     vhal_orin reads any length.
#ifndef SDVCPP_VHAL_HPP
#define SDVCPP_VHAL_HPP

#include <functional>
#include <optional>
#include <string>
#include <utility>
#include <vector>

namespace sdv {
namespace vhal {

// --- serial_kind (vhal_form) ---------------------------------------------------------------------------------------------
enum class SerialKind { Local, Network };
bool serial_kind(const std::string& serial, SerialKind& kind, std::string& refused);
const char* serial_kind_name(SerialKind k);              // "local", "network"

// --- the query runner ----------------------------------------------------------------------------------------------------
struct Answer {
    std::string exc;                                     // empty when the tool ran; else the exception class name
    int rc = 0;
    std::string text;                                    // UTF-8 (the tool's bytes decoded with replacement)
};
using Runner = std::function<Answer(const std::vector<std::string>& argv, double timeout_s)>;
Answer run_query(const std::vector<std::string>& argv, double timeout_s);    // sdvcpp's runner, stderr folded in

constexpr double QUERY_S = 30.0;                         // vhal_launch.QUERY_S
constexpr int STACK_DEPTH = 8;                           // vhal_orin.STACK_DEPTH
extern const char* const ADB_NAME;                       // "sdv-aaos-adb"

// --- route_device (vhal_orin) --------------------------------------------------------------------------------------------
// The interface `ip -j route get ADDR` names for the address: one unicast route, on-link, through an interface sys_net
// knows that is not wireless and stands on no wireless interface. false with the refusal (LaunchRefused's text).
bool route_device(const Runner& run, const std::string& ip, const std::string& addr, const std::string& sys_net,
                  std::string& dev, std::string& refused);

// --- find_server (vhal_orin) ---------------------------------------------------------------------------------------------
struct Server {
    std::string id, state, image;
};
enum class Query { Ok, Refused, Failed };                // Failed: `text` is the exception class name
Query find_server(const Runner& run, const std::string& docker, std::optional<Server>& found, std::string& text);

// --- listeners (vhal_orin) -----------------------------------------------------------------------------------------------
// (address as Python's ipaddress prints it, loopback?) of each TCP listener on port in proc_root/net/tcp and tcp6, each
// file read through a link at its own name (fs::Link::Follow), as vhal_orin reads it.
std::vector<std::pair<std::string, bool>> listeners(const std::string& proc_root, long long port);

// --- server_argv (vhal_orin) ---------------------------------------------------------------------------------------------
// The adb server's docker run line; false with the ValueError's text.
bool server_argv(const std::string& docker, const std::string& image_id, const std::string& nonce, long long uid,
                 long long gid, const std::string& home, const std::string& cpuset, std::vector<std::string>& argv,
                 std::string& error);

}  // namespace vhal
}  // namespace sdv

#endif
