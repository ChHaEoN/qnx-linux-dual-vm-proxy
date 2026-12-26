// pi4.cpp -- what the Pi 4 says of itself (sdv/cpp/display). See pi4.hpp.
#include "pi4.hpp"

#include <algorithm>
#include <cerrno>
#include <cstring>

#include <arpa/inet.h>
#include <netinet/ip_icmp.h>
#include <sys/socket.h>
#include <unistd.h>

namespace sdv {
namespace display {

namespace {
constexpr int AT_ONCE = 32;                              // datagrams looked at in one call: a flood does not hold the reads up
}

Sign sign_of(const unsigned char* d, std::size_t n) {
    if (n != SIGN_BYTES || std::memcmp(d, SIGN_MAGIC, 4) != 0 || d[4] > 1 || d[5] != 0 || d[6] != 0 || d[7] != 0) return Sign::None;
    return d[4] == 1 ? Sign::Picture : Sign::NoPicture;
}

Pi4::~Pi4() {
    if (fd_ >= 0) ::close(fd_);
}

std::string Pi4::open(const std::string& bind, const std::string& from, const std::string& dev) {
    sockaddr_in at{};
    at.sin_family = AF_INET;
    at.sin_port = htons(SIGN_PORT);
    if (inet_pton(AF_INET, bind.c_str(), &at.sin_addr) != 1 || inet_pton(AF_INET, from.c_str(), &from_) != 1) return "no address";
    fd_ = ::socket(AF_INET, SOCK_DGRAM | SOCK_NONBLOCK | SOCK_CLOEXEC, 0);
    if (fd_ < 0 || ::setsockopt(fd_, SOL_SOCKET, SO_BINDTODEVICE, dev.c_str(), static_cast<socklen_t>(dev.size())) != 0 ||
        ::bind(fd_, reinterpret_cast<const sockaddr*>(&at), sizeof at) != 0)
        return std::strerror(errno);
    return "";
}

Sign Pi4::heard() {
    Sign got = Sign::None;
    for (int k = 0; fd_ >= 0 && k < AT_ONCE; ++k) {
        unsigned char d[SIGN_BYTES + 1];                 // one more, so that a longer one shows
        sockaddr_in who{};
        socklen_t size = sizeof who;
        const ssize_t n = ::recvfrom(fd_, d, sizeof d, 0, reinterpret_cast<sockaddr*>(&who), &size);
        if (n < 0) break;
        if (who.sin_addr.s_addr == from_.s_addr) got = std::max(got, sign_of(d, static_cast<std::size_t>(n)));
    }
    return got;
}

Echo::~Echo() {
    if (fd_ >= 0) ::close(fd_);
}

std::string Echo::open(const std::string& to) {
    to_ = to;
    sockaddr_in at{};
    at.sin_family = AF_INET;
    if (inet_pton(AF_INET, to.c_str(), &at.sin_addr) != 1) return "no address";
    const int on = 1;
    fd_ = ::socket(AF_INET, SOCK_DGRAM | SOCK_NONBLOCK | SOCK_CLOEXEC, IPPROTO_ICMP);
    // a TTL of 1 and no gateway: no request leaves the link. connect: only this address is heard
    if (fd_ >= 0 && ::setsockopt(fd_, SOL_SOCKET, SO_DONTROUTE, &on, sizeof on) == 0 && ::setsockopt(fd_, IPPROTO_IP, IP_TTL, &on, sizeof on) == 0 &&
        ::connect(fd_, reinterpret_cast<const sockaddr*>(&at), sizeof at) == 0)
        return "";
    const std::string why = std::strerror(errno);
    if (fd_ >= 0) ::close(fd_);
    fd_ = -1;
    return why;
}

bool Echo::answered(std::int64_t mono_ns) {
    bool got = false;
    for (int k = 0; fd_ >= 0 && k < AT_ONCE; ++k) {
        icmphdr h{};
        const ssize_t n = ::recv(fd_, &h, sizeof h, 0);
        if (n < 0 && errno != EAGAIN && errno != EWOULDBLOCK) continue;          // an error the kernel kept, as of a request nobody took
        if (n < 0) break;
        got = got || (n == static_cast<ssize_t>(sizeof h) && h.type == ICMP_ECHOREPLY && asked_ns_ != 0 && ntohs(h.un.echo.sequence) == seq_);
    }
    if (got) unanswered_ = 0;
    if (!to_.empty() && (asked_ns_ == 0 || mono_ns - asked_ns_ >= ECHO_PERIOD_NS)) {
        asked_ns_ = mono_ns;
        if (fd_ < 0 && !open(std::string(to_)).empty()) return got;
        icmphdr h{};                                     // the kernel fills in the identifier and the checksum
        h.type = ICMP_ECHO;
        h.un.echo.sequence = htons(++seq_);
        // one that is lost has no answer, and that is what is shown; one that did not go out says nothing of the board
        if (::send(fd_, &h, sizeof h, MSG_NOSIGNAL) == static_cast<ssize_t>(sizeof h)) unanswered_ = std::min(unanswered_ + 1, NO_ANSWER + 1);
    }
    return got;
}

}  // namespace display
}  // namespace sdv
