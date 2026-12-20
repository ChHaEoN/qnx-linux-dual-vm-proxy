// clock_real.cpp -- the deployed binary's clock (sdv/cpp, sdvcpp). See clock.hpp.
#include "sdvcpp/clock.hpp"

#include <cerrno>
#include <ctime>

namespace sdv {
namespace clock {

namespace {

std::int64_t read(clockid_t id) {
    timespec ts{};
    clock_gettime(id, &ts);
    return static_cast<std::int64_t>(ts.tv_sec) * 1000000000 + ts.tv_nsec;
}

}  // namespace

void init() {}
const char* kind() { return "real"; }
std::int64_t mono_ns() { return read(CLOCK_MONOTONIC); }
std::int64_t wall_ns() { return read(CLOCK_REALTIME); }

void sleep_ns(std::int64_t ns) {
    if (ns <= 0) return;
    timespec left{static_cast<time_t>(ns / 1000000000), static_cast<long>(ns % 1000000000)};
    while (nanosleep(&left, &left) != 0 && errno == EINTR) {
    }
}

}  // namespace clock
}  // namespace sdv
