// run.cpp -- the runner (sdv/cpp, sdvcpp). See run.hpp.
#include "sdvcpp/run.hpp"

#include <cerrno>
#include <csignal>
#include <cstring>
#include <ctime>
#include <fcntl.h>
#include <poll.h>
#include <spawn.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <unistd.h>

extern char** environ;

namespace sdv {
namespace run {

std::vector<std::string> fixed_env() { return {"PATH=/usr/sbin:/usr/bin:/sbin:/bin", "LANG=C"}; }

const char* how_name(Result::How how) {
    switch (how) {
        case Result::How::Exited: return "exit";
        case Result::How::Signalled: return "signal";
        case Result::How::TimedOut: return "timeout";
        case Result::How::SpawnFailed: return "spawn-error";
    }
    return "spawn-error";
}

const char* errno_name(int e) {
    switch (e) {
        case ENOENT: return "ENOENT";
        case EACCES: return "EACCES";
        case ENOEXEC: return "ENOEXEC";
        case ENOTDIR: return "ENOTDIR";
        case EINVAL: return "EINVAL";
        case ENOMEM: return "ENOMEM";
        case EAGAIN: return "EAGAIN";
        case EMFILE: return "EMFILE";
        case ELOOP: return "ELOOP";
        case EPERM: return "EPERM";
        default: return "EOTHER";
    }
}

namespace {

double now_s() {
    timespec ts{};
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return static_cast<double>(ts.tv_sec) + static_cast<double>(ts.tv_nsec) / 1e9;
}

void close_fd(int& fd) {
    if (fd >= 0) ::close(fd);
    fd = -1;
}

// One write to the child's stdin with SIGPIPE held off this thread: a child that closed its stdin gives EPIPE here, never
// a signal that would end the caller.
ssize_t write_quiet(int fd, const char* p, std::size_t n) {
    sigset_t pipe_set, old;
    sigemptyset(&pipe_set);
    sigaddset(&pipe_set, SIGPIPE);
    sigset_t pending;
    sigemptyset(&pending);
    sigpending(&pending);
    bool was_pending = sigismember(&pending, SIGPIPE) == 1;
    pthread_sigmask(SIG_BLOCK, &pipe_set, &old);
    ssize_t w = ::write(fd, p, n);
    int saved = errno;
    if (w < 0 && saved == EPIPE && !was_pending) {
        timespec zero{0, 0};
        sigtimedwait(&pipe_set, nullptr, &zero);
    }
    pthread_sigmask(SIG_SETMASK, &old, nullptr);
    errno = saved;
    return w;
}

void take(std::string& into, const char* buf, std::size_t n, std::size_t bound, bool& truncated) {
    std::size_t room = into.size() < bound ? bound - into.size() : 0;
    if (n > room) truncated = true;
    into.append(buf, n < room ? n : room);
}

}  // namespace

Result run(const Options& o) {
    Result r;
    if (o.argv.empty() || o.argv[0].empty() || o.argv[0][0] != '/') {
        r.spawn_errno = o.argv.empty() ? EINVAL : o.argv[0].empty() ? EACCES : ENOENT;    // a program is named by its full path
        return r;
    }
    std::vector<std::string> argv = o.argv;
    int in[2] = {-1, -1}, out[2] = {-1, -1}, err[2] = {-1, -1};
    if (pipe2(in, O_CLOEXEC) != 0 || pipe2(out, O_CLOEXEC) != 0 || (!o.merge_stderr && pipe2(err, O_CLOEXEC) != 0)) {
        r.spawn_errno = errno;
        for (int* p : {in, out, err}) { close_fd(p[0]); close_fd(p[1]); }
        return r;
    }
    posix_spawn_file_actions_t fa;
    posix_spawn_file_actions_init(&fa);
    posix_spawn_file_actions_adddup2(&fa, in[0], 0);
    posix_spawn_file_actions_adddup2(&fa, out[1], 1);
    posix_spawn_file_actions_adddup2(&fa, o.merge_stderr ? out[1] : err[1], 2);
    posix_spawn_file_actions_addclosefrom_np(&fa, 3);     // after the dup2s: a descriptor the binary inherited never reaches the child
    if (!o.cwd.empty()) posix_spawn_file_actions_addchdir_np(&fa, o.cwd.c_str());
    posix_spawnattr_t at;
    posix_spawnattr_init(&at);
    sigset_t none, all;
    sigemptyset(&none);
    sigfillset(&all);
    posix_spawnattr_setflags(&at, POSIX_SPAWN_SETPGROUP | POSIX_SPAWN_SETSIGMASK | POSIX_SPAWN_SETSIGDEF);
    posix_spawnattr_setpgroup(&at, 0);                    // a process group of its own, named by the child's pid
    posix_spawnattr_setsigmask(&at, &none);
    posix_spawnattr_setsigdefault(&at, &all);
    std::vector<char*> av, ev;
    for (const auto& a : argv) av.push_back(const_cast<char*>(a.c_str()));
    av.push_back(nullptr);
    for (const auto& e : o.env) ev.push_back(const_cast<char*>(e.c_str()));
    ev.push_back(nullptr);
    char* const* envp = ev.data();
    pid_t pid = -1;
    int rc = posix_spawn(&pid, av[0], &fa, &at, av.data(), envp);
    posix_spawn_file_actions_destroy(&fa);
    posix_spawnattr_destroy(&at);
    close_fd(in[0]);
    close_fd(out[1]);
    close_fd(err[1]);
    if (rc != 0) {
        r.spawn_errno = rc;
        close_fd(in[1]);
        close_fd(out[0]);
        close_fd(err[0]);
        return r;
    }
    for (int fd : {in[1], out[0], err[0]})
        if (fd >= 0) fcntl(fd, F_SETFL, fcntl(fd, F_GETFL) | O_NONBLOCK);
    std::size_t sent = 0;
    if (o.stdin_bytes.empty()) close_fd(in[1]);
    const double deadline = now_s() + o.timeout_s;
    bool timed_out = false;
    int status = 0;
    bool reaped = false;
    char buf[65536];
    while (true) {
        if (!reaped) {
            pid_t w = waitpid(pid, &status, WNOHANG);
            if (w == pid) reaped = true;
        }
        if (reaped && out[0] < 0 && err[0] < 0) break;
        double left = deadline - now_s();
        if (left <= 0) { timed_out = true; break; }
        pollfd fds[3];
        nfds_t n = 0;
        if (in[1] >= 0) fds[n++] = {in[1], POLLOUT, 0};
        if (out[0] >= 0) fds[n++] = {out[0], POLLIN, 0};
        if (err[0] >= 0) fds[n++] = {err[0], POLLIN, 0};
        if (n == 0) {                                     // the streams are closed: wait for the child's end
            timespec nap{0, 5000000};
            nanosleep(&nap, nullptr);
            continue;
        }
        int ms = left > 0.05 ? 50 : static_cast<int>(left * 1000.0) + 1;    // clamped first: a huge timeout_s cannot overflow
        if (poll(fds, n, ms) < 0 && errno != EINTR) { timed_out = true; break; }
        for (nfds_t k = 0; k < n; ++k) {
            if (!fds[k].revents) continue;
            if (fds[k].fd == in[1]) {
                ssize_t w = write_quiet(in[1], o.stdin_bytes.data() + sent, o.stdin_bytes.size() - sent);
                if (w > 0) sent += static_cast<std::size_t>(w);
                if ((w < 0 && errno != EAGAIN && errno != EINTR) || sent >= o.stdin_bytes.size()) close_fd(in[1]);
                continue;
            }
            int& fd = fds[k].fd == out[0] ? out[0] : err[0];
            std::string& into = fds[k].fd == out[0] ? r.out : r.err;
            ssize_t got = ::read(fd, buf, sizeof buf);
            if (got > 0) take(into, buf, static_cast<std::size_t>(got), o.max_output, r.truncated);
            else if (got == 0 || (errno != EAGAIN && errno != EINTR)) close_fd(fd);
        }
    }
    if (timed_out) {
        ::kill(-pid, SIGKILL);                            // the whole group: nothing the run started outlives it
        if (!reaped) waitpid(pid, &status, 0);
        r.how = Result::How::TimedOut;
    } else if (WIFEXITED(status)) {
        r.how = Result::How::Exited;
        r.code = WEXITSTATUS(status);
    } else {
        r.how = Result::How::Signalled;
        r.code = WTERMSIG(status);
    }
    close_fd(in[1]);
    close_fd(out[0]);
    close_fd(err[0]);
    return r;
}

}  // namespace run
}  // namespace sdv
