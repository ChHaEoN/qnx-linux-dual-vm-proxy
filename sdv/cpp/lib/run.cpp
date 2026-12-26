// run.cpp -- the runner (sdv/cpp, sdvcpp). See run.hpp.
#include "sdvcpp/run.hpp"

#include <cerrno>
#include <csignal>
#include <cstring>
#include <ctime>
#include <fcntl.h>
#include <poll.h>
#include <sys/prctl.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <unistd.h>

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
        case ECHILD: return "ECHILD";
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

// The child's half of spawn, after the fork: async-signal-safe calls only. It returns the errno of the call that failed.
int child(char* const* av, char* const* ev, const std::string& cwd, const int (&std_fds)[3], pid_t parent, int nfds) {
    if (setpgid(0, 0) != 0) return errno;                 // a process group of its own, named by the child's pid
    if (prctl(PR_SET_PDEATHSIG, SIGKILL) != 0) return errno;
    if (getppid() != parent) _exit(127);                  // the caller died before the line above took hold
    struct sigaction dfl {};
    dfl.sa_handler = SIG_DFL;
    for (int s = 1; s < NSIG; ++s) sigaction(s, &dfl, nullptr);    // SIGKILL's, SIGSTOP's and libc's own answer EINVAL
    for (int k = 0; k < 3; ++k) if (dup2(std_fds[k], k) < 0) return errno;
    // a descriptor the binary inherited never reaches the program
    if (close_range(3, ~0u, CLOSE_RANGE_CLOEXEC) != 0)
        for (int fd = 3; fd < nfds; ++fd) fcntl(fd, F_SETFD, FD_CLOEXEC);
    if (!cwd.empty() && chdir(cwd.c_str()) != 0) return errno;
    sigset_t none;
    sigemptyset(&none);
    sigprocmask(SIG_SETMASK, &none, nullptr);
    execve(av[0], av, ev);
    return errno;
}

// fork and exec: 0 and the child's pid, or the errno of what failed in the child, which is then reaped. posix_spawn has
// no way to ask for PR_SET_PDEATHSIG. Every signal is blocked across the fork, so no handler of the caller runs in the child.
int spawn(char* const* av, char* const* ev, const std::string& cwd, int in, int out, int err, pid_t& pid) {
    int fds[4] = {-1, -1, -1, -1}, why[2] = {-1, -1};     // above 2: the dup2s cannot overwrite one another's source
    int rc = pipe2(why, O_CLOEXEC) == 0 ? 0 : errno;
    const int from[4] = {in, out, err, why[1]};
    for (int k = 0; k < 4 && rc == 0; ++k)
        if ((fds[k] = fcntl(from[k], F_DUPFD_CLOEXEC, 3)) < 0) rc = errno;
    close_fd(why[1]);
    if (rc == 0) {
        const int std_fds[3] = {fds[0], fds[1], fds[2]};
        const pid_t parent = getpid();
        const int nfds = static_cast<int>(sysconf(_SC_OPEN_MAX));
        sigset_t all, old;
        sigfillset(&all);
        pthread_sigmask(SIG_BLOCK, &all, &old);
        pid = fork();
        if (pid == 0) {
            int e = child(av, ev, cwd, std_fds, parent, nfds);
            ssize_t w = ::write(fds[3], &e, sizeof e);
            (void)w;
            _exit(127);
        }
        if (pid < 0) rc = errno;
        pthread_sigmask(SIG_SETMASK, &old, nullptr);
    }
    for (int& fd : fds) close_fd(fd);
    if (rc == 0) {
        int e = 0;
        ssize_t got;
        do {
            got = ::read(why[0], &e, sizeof e);           // the end of the pipe: the program runs
        } while (got < 0 && errno == EINTR);
        if (got == static_cast<ssize_t>(sizeof e)) {
            rc = e;
            waitpid(pid, nullptr, 0);
        }
    }
    close_fd(why[0]);
    return rc;
}

}  // namespace

void keep_child_ends() { std::signal(SIGCHLD, SIG_DFL); }

Result run(const Options& o) {
    Result r;
    if (o.argv.empty() || o.argv[0].empty() || o.argv[0][0] != '/') {
        r.spawn_errno = o.argv.empty() ? EINVAL : o.argv[0].empty() ? EACCES : ENOENT;    // a program is named by its full path
        return r;
    }
    struct sigaction chld {};
    sigaction(SIGCHLD, nullptr, &chld);
    if (chld.sa_handler == SIG_IGN || (chld.sa_flags & SA_NOCLDWAIT) != 0) {
        r.spawn_errno = ECHILD;                           // the kernel would drop how the program ended, and free its pid
        return r;
    }
    std::vector<std::string> argv = o.argv;
    int in[2] = {-1, -1}, out[2] = {-1, -1}, err[2] = {-1, -1};
    if (pipe2(in, O_CLOEXEC) != 0 || pipe2(out, O_CLOEXEC) != 0 || (!o.merge_stderr && pipe2(err, O_CLOEXEC) != 0)) {
        r.spawn_errno = errno;
        for (int* p : {in, out, err}) { close_fd(p[0]); close_fd(p[1]); }
        return r;
    }
    std::vector<char*> av, ev;
    for (const auto& a : argv) av.push_back(const_cast<char*>(a.c_str()));
    av.push_back(nullptr);
    for (const auto& e : o.env) ev.push_back(const_cast<char*>(e.c_str()));
    ev.push_back(nullptr);
    pid_t pid = -1;
    int rc = spawn(av.data(), ev.data(), o.cwd, in[0], out[1], o.merge_stderr ? out[1] : err[1], pid);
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
        ::kill(-pid, SIGKILL);                            // the whole group; work it handed to a daemon (systemd, docker) goes on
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
