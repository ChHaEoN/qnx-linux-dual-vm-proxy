// clock.hpp -- the clock seam (sdv/cpp, sdvcpp; the cpp-rewrite plan's CPP-0, CPP.O11 (a): a link-time object).
//
// Every time a component computes with comes from here: the monotonic clock, the wall clock and sleeping. The library
// declares the functions and defines none; each binary links exactly one of two objects beside libsdvcpp.a:
//   clock_real.o     the deployed binary: CLOCK_MONOTONIC, CLOCK_REALTIME and nanosleep, nothing read from the
//                    environment;
//   clock_virtual.o  the -test variant only: the time and every sleep come from a control socket the test owns, its
//                    descriptor named by SDVCPP_CLOCK_FD ("now\n" is answered "<mono_ns> <wall_ns>\n", "sleep N\n" is
//                    answered "ok\n" once the test has moved its time on by N). The variant stops with exit status 2
//                    at init() when SDVCPP_CLOCK_FD is unset, not a number, negative or names no open descriptor
//                    (fcntl F_GETFD), and at any call when the socket closes, a time is not two numbers or a sleep is
//                    answered other than "ok".
// The deployed binary cannot take the virtual clock: it is not linked into it (the build's link maps show which object
// each binary holds). The runner's timeout (run.hpp) bounds a wait on the real monotonic clock and is not on this seam.
#ifndef SDVCPP_CLOCK_HPP
#define SDVCPP_CLOCK_HPP

#include <cstdint>

namespace sdv {
namespace clock {

void init();                          // the virtual clock checks its socket here; the real one does nothing
const char* kind();                   // "real" or "virtual"
std::int64_t mono_ns();
std::int64_t wall_ns();               // ns since the epoch
void sleep_ns(std::int64_t ns);

}  // namespace clock
}  // namespace sdv

#endif
