// cockpitorin.hpp -- the checks of sdv-cockpit-orin, the cockpit agent's launcher on the Orin (sdv/cpp/cockpitorin; CKW
// with CPP-D). sdv_cockpit_orin.cpp holds the commands and what each does.
//
// Every refusal is a Stop, thrown before anything starts. No text here holds a serial, an address, a digest or a path:
// each names the thing ("the serial file", "the state directory"), never its value.
#ifndef SDV_COCKPITORIN_HPP
#define SDV_COCKPITORIN_HPP

#include <cstddef>
#include <string>

namespace sdv {
namespace cockpitorin {

struct Stop {                                            // the command ends with exit status 1 and this one line
    std::string text;
    bool refused = true;                                 // nothing started; false: a step failed
};
[[noreturn]] void refuse(const std::string& text);
[[noreturn]] void fail(const std::string& text);

// Where the files are and who runs: the -test variant (clock::kind() "virtual") may move each, the deployed one never.
struct Host {
    std::string root;                                    // before every path opened or run; "" on a real host
    std::string system, machine;                         // uname's
    long long uid = -1, gid = -1;
    std::string installed;                               // the directory above the binary's own bin/
    std::string deploy;                                  // <deploy>, whose sdv/aaos is read: `installed`, or --tree's
    std::string at(const std::string& path) const { return root + path; }
};

// A path that can stand on a unit's command line as it is: absolute, each name in [A-Za-z0-9._-], no "." or "..".
bool plain_path(const std::string& path);
bool under(const std::string& path, const std::string& dir);

// A word of a tool's that may be printed as it is: 1 to 24 of [a-z-] (a route's type, a container's state).
bool plain_word(const std::string& word);

// The content (a final LF taken off) of a file only its owner, uid, may read: opened through no link, a regular file, at
// most `most` bytes. "" when it is taken; else what is wrong, as words after the file's name ("is missing").
std::string read_own(const std::string& path, long long uid, std::size_t most, std::string& line, bool& missing);

// The Pi 5's adb address, HOST:PORT at an IPv4 address (the Python's: vhal_sink.read_serial_file, text for text).
std::string read_serial(const Host& h, const std::string& path);

// The agent's state directory: there, a directory, and neither it nor what it resolves to under /run, /tmp, /var/lib or
// the deploy tree.
void check_state_dir(const Host& h, const std::string& path);

// "" when `value` is a CPU list N[,N...] by the stack's rule (stack.container_cpuset), else why not.
std::string cpu_list_fault(const std::string& value);

struct AdbPin {
    std::string id, home;
    long long uid = 0, gid = 0;
};
AdbPin read_adb_pin(const Host& h);                      // <deploy>/sdv/aaos/adb_image.json, by adb_image.py's field rules

// `text` with the serial and every other IPv4 address but 127.0.0.1 and 0.0.0.0 replaced by "an address".
std::string no_address(std::string text, const std::string& serial);

}  // namespace cockpitorin
}  // namespace sdv

#endif
