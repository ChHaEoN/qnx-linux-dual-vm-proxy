// pi4.hpp -- what the Pi 4 says of itself (sdv/cpp/display): QCH1, the datagram of its QNX host's cl-sign.
//
// Eight bytes over UDP (sdv/cluster/cl_sign.h has the layout): the board runs, and whether its cluster has posted a picture since
// the datagram before. The socket is on the switch's address and interface, takes what the one named address sends, and sends
// nothing, so the Pi 4 learns nothing from it. Anything of another length, magic or byte is dropped. A sender on the switch that
// uses the Pi 4's address is believed: what it can change is a word on the Display.
//
// Without cl-sign the board can still be asked: Echo sends one ICMP echo request a second, as ping does, and an answer says that the
// board's system runs. It says nothing of the cluster. It opens no port. While it has no socket, as before the link is up, it tries again.
#ifndef DISPLAY_PI4_HPP
#define DISPLAY_PI4_HPP

#include <cstddef>
#include <cstdint>
#include <string>

#include <netinet/in.h>

namespace sdv {
namespace display {

constexpr int SIGN_PORT = 7196;
constexpr std::size_t SIGN_BYTES = 8;
constexpr const char* SIGN_MAGIC = "QCH1";

enum class Sign { None, NoPicture, Picture };            // None: no such datagram
Sign sign_of(const unsigned char* d, std::size_t n);

class Pi4 {
public:
    Pi4() = default;
    Pi4(const Pi4&) = delete;
    Pi4& operator=(const Pi4&) = delete;
    ~Pi4();
    // Listen on this address and interface for the one at `from`. "" or why not.
    std::string open(const std::string& bind, const std::string& from, const std::string& dev);
    // What came since the last call: Picture when any of it said so. Never waits.
    Sign heard();

private:
    int fd_ = -1;
    in_addr from_{};
};

constexpr std::int64_t ECHO_PERIOD_NS = 1000000000;      // design value: cl-sign's own period
constexpr int NO_ANSWER = 3;                             // design value: so many requests in a row, the limit of a heartbeat in seconds

class Echo {
public:
    Echo() = default;
    Echo(const Echo&) = delete;
    Echo& operator=(const Echo&) = delete;
    ~Echo();
    // Ask this address, on a link of this host's own. "" or why not yet: the kernel may keep the socket from this login.
    std::string open(const std::string& to);
    // Whether the last request was answered since the call before; asks again when it is time. Never waits.
    bool answered(std::int64_t mono_ns);
    // The last NO_ANSWER requests or more went out and none was answered.
    bool silent() const { return unanswered_ > NO_ANSWER; }

private:
    std::string to_;
    int fd_ = -1;
    int unanswered_ = 0;                                 // requests since the last answer, the one under way too
    std::uint16_t seq_ = 0;                              // of the last request
    std::int64_t asked_ns_ = 0;
};

}  // namespace display
}  // namespace sdv

#endif
