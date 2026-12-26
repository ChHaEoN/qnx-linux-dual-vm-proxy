// run.hpp -- the runner: one child process, no shell (sdv/cpp, sdvcpp).
//
// fork and exec of argv[0], an absolute path (one that does not start with '/' is refused with ENOENT before any spawn, an empty
// one with EACCES as vl._run's PermissionError, an argv with no program with EINVAL: never
// looked up on a PATH or in a directory, never through a shell), in Options.cwd when one is named (a directory the child
// cannot enter is a spawn failure, ENOENT for a missing one), in a process group of its own, with
// the environment the caller names (fixed_env() unless it names another; the parent's is never inherited), the bytes the
// caller gives on its stdin (then EOF), stdout and stderr read to their ends (or stderr folded into stdout, as
// subprocess.STDOUT folds it), each bounded. At the timeout the whole group gets SIGKILL and the child is reaped: no
// process of the run outlives it. A caller that dies during the run (a signal, by hand) takes the child with it: the kernel
// sends it SIGKILL when the thread that called run() ends (PR_SET_PDEATHSIG; the child only, not what it started). The child
// holds only descriptors 0, 1 and 2: every other one is close-on-exec there, whatever the binary inherited.
// A caller whose SIGCHLD is ignored (it keeps that from whoever started it) or has SA_NOCLDWAIT is refused with ECHILD before
// any spawn: the kernel would drop how the program ended, and a failure must not read as an exit of 0. A program of ours that
// runs others calls keep_child_ends() at its start, so that the refusal is only met by a caller that changes SIGCHLD later.
// The timeout runs on CLOCK_MONOTONIC, not on the clock seam (clock.hpp): it bounds a wait, it is not a time the
// components compute with.
#ifndef SDVCPP_RUN_HPP
#define SDVCPP_RUN_HPP

#include <cstddef>
#include <string>
#include <vector>

namespace sdv {
namespace run {

std::vector<std::string> fixed_env();                    // PATH=/usr/sbin:/usr/bin:/sbin:/bin, LANG=C

struct Options {
    std::vector<std::string> argv;                       // argv[0] is the program's absolute path
    std::vector<std::string> env = fixed_env();          // KEY=VALUE, exactly these
    std::string stdin_bytes;
    double timeout_s = 30.0;
    bool merge_stderr = false;                           // stderr into the stdout pipe
    std::size_t max_output = 16u << 20;                  // each stream's bound; more is read and dropped
    std::string cwd;                                     // empty: the caller's
};

struct Result {
    enum class How { Exited, Signalled, TimedOut, SpawnFailed };
    How how = How::SpawnFailed;
    int code = 0;                                        // the exit status, or the signal's number
    int spawn_errno = 0;                                 // when the program could not be started
    std::string out;
    std::string err;
    bool truncated = false;
};

void keep_child_ends();                                  // SIGCHLD back to its default: exec hands an ignored one on
Result run(const Options& o);
const char* how_name(Result::How how);                   // "exit", "signal", "timeout", "spawn-error"
const char* errno_name(int e);                           // "ENOENT", "EACCES", ... or "EOTHER"

}  // namespace run
}  // namespace sdv

#endif
