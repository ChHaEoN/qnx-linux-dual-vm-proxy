// clock_virtual.cpp -- the -test variant's clock, driven over a control socket (sdv/cpp, sdvcpp). See clock.hpp.
//
// Written with the C library only, so that linking it in place of clock_real.o pulls no other archive member in: the
// two link maps of a target differ in this object alone.
#include "sdvcpp/clock.hpp"

#include <cerrno>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fcntl.h>
#include <unistd.h>

namespace sdv {
namespace clock {

namespace {

int fd = -1;

[[noreturn]] void stop(const char* why) {
    std::fprintf(stderr, "sdvcpp: the virtual clock: %s\n", why);
    std::exit(2);
}

void say(const char* line) {
    std::size_t n = std::strlen(line), off = 0;
    while (off < n) {
        ssize_t w = ::write(fd, line + off, n - off);
        if (w < 0 && errno == EINTR) continue;
        if (w <= 0) stop("the control socket closed");
        off += static_cast<std::size_t>(w);
    }
}

void hear(char* buf, std::size_t cap) {
    std::size_t n = 0;
    while (n + 1 < cap) {
        ssize_t r = ::read(fd, buf + n, 1);
        if (r < 0 && errno == EINTR) continue;
        if (r <= 0) stop("the control socket closed");
        if (buf[n] == '\n') break;
        ++n;
    }
    buf[n] = '\0';
}

void now(std::int64_t& mono, std::int64_t& wall) {
    char buf[128];
    say("now\n");
    hear(buf, sizeof buf);
    char* end = nullptr;
    errno = 0;
    long long m = std::strtoll(buf, &end, 10);
    char* end2 = nullptr;
    long long w = std::strtoll(end, &end2, 10);
    if (errno != 0 || end == buf || end2 == end || *end2 != '\0') stop("the control socket's time is not `<mono_ns> <wall_ns>`");
    mono = m;
    wall = w;
}

}  // namespace

void init() {
    const char* v = std::getenv("SDVCPP_CLOCK_FD");
    char* end = nullptr;
    long n = v != nullptr ? std::strtol(v, &end, 10) : -1;
    if (v == nullptr || *v == '\0' || *end != '\0' || n < 0 || n > 1 << 20) stop("SDVCPP_CLOCK_FD names no descriptor");
    if (::fcntl(static_cast<int>(n), F_GETFD) == -1) stop("SDVCPP_CLOCK_FD names a descriptor that is not open");
    fd = static_cast<int>(n);
}

const char* kind() { return "virtual"; }

std::int64_t mono_ns() {
    std::int64_t m = 0, w = 0;
    now(m, w);
    return m;
}

std::int64_t wall_ns() {
    std::int64_t m = 0, w = 0;
    now(m, w);
    return w;
}

void sleep_ns(std::int64_t ns) {
    char line[64];
    std::snprintf(line, sizeof line, "sleep %lld\n", static_cast<long long>(ns));
    say(line);
    char buf[16];
    hear(buf, sizeof buf);
    if (std::strcmp(buf, "ok") != 0) stop("the control socket did not answer a sleep with ok");
}

}  // namespace clock
}  // namespace sdv
