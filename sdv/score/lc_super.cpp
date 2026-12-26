/*
 * lc_super.cpp -- lc-super, the feed over S-CORE under S-CORE's launch manager instead of cl-super (sdv/score).
 *
 *   lc-super up --child gw -- COMMAND [ARG...] ';' --child feed -- COMMAND [ARG...] ';'    what score-start.sh becomes
 *   lc-super run NAME        one program: the launch manager starts this, with lc_feed.json's arguments
 *   lc-super down            the launch manager starts this when it has given up
 *
 * The launch manager is upstream's, unedited. It decides: the start order and the stop order, what is ready, when a
 * program is started again and when to give up (lc_feed.json). This file joins it to cl-gw and cl-feed, which know
 * nothing of it.
 *
 * `up` takes cl-super's command line, by cl_super.c's own parser, with both names of lc_feed.json and no heartbeat. It
 * writes the commands into a directory of its own under /tmp (mode 0700), since the launch manager's configuration is
 * compiled and hands on no environment, and runs the launch manager there. SIGTERM, SIGINT and SIGHUP stop it: the
 * feeder first, then the gateway. It exits with 0 after a stop and with 1 in every other case, after a line that says so.
 * All that it started has ended before it does, and its directory is gone. After a SIGKILL of `up` itself the directory
 * stays, with the two addresses in it, until the next `up` of the same user, which removes it.
 *
 * `run` starts the program and passes its output on.
 *   READY: its line "PROGRAM: ready". Only then is it reported as running, so the feeder waits for the gateway, and a
 *     program that never says it is ended and started again by the launch manager, and in the end given up.
 *   ALIVE: its main thread went to sleep at least once since the last look. Both programs' main loops do that many times
 *     a second; one that hangs, spins or is stopped does not. Then nothing is reported, and the launch manager kills it.
 *     This says that the loop turns, not that data flows: with no databroker cl-feed is alive and sends nothing.
 *   ENDED: any end of the program is a failure, with one line that names the cause.
 *   THE BUDGET, which the launch manager lacks: cl_super_design's. At most `starts` starts in window_ms, and a pause of
 *     backoff_ms before the second, the third and each later one. One start too many is refused, and that is given up.
 *
 * NO LEFTOVERS. Each process has the kernel end it when its parent goes: a program with SIGKILL, `run` and the launch
 * manager with SIGTERM. Whoever is orphaned meanwhile becomes a child of `up`, which waits for it. `up` locks its
 * directory, and all of them but the two programs hold that lock, so a directory whose lock is free is nobody's any more.
 *
 * A LOG NOBODY READS. When the reader of a full pipe stalls, what `up` and `run` would write is dropped, not waited for: the
 * alive reports go on, and so does the feed. The launch manager's own lines do not wait either.
 *
 * Linux only. No line of lc-super's own holds an argument's value.
 */
#include <dirent.h>
#include <fcntl.h>
#include <poll.h>
#include <sys/file.h>
#include <sys/prctl.h>
#include <sys/signalfd.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#include <algorithm>
#include <cerrno>
#include <climits>
#include <csignal>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <iterator>
#include <string>
#include <vector>

#include "score/mw/lifecycle/alive.h"
#include "score/mw/lifecycle/report_running.h"

extern "C" {
#include "cl_super.h"
}

namespace
{
/* Design values. */
constexpr int LOOK_MS = 200;		/* `run` looks at the program's main thread this often */
constexpr std::uint64_t STOP_MS = 10000;	/* `up`: from the stop to SIGKILL; longer than lc_feed.json's Off */
constexpr std::uint64_t SWEEP_MS = 3000;	/* `up`: how long what is orphaned may take to end */

const char *const NAMES[] = { "gw", "feed" };	/* lc_feed.json's components, both needed */
const char *const RUN_FILES[] = { "gw.cmd", "gw.starts", "feed.cmd", "feed.starts", "down", "bin" };
const char *const RUN_ETC[] = { "mw_com_config.json", "logging.json" };
#define RUN_PREFIX "sdv-lc-"

/* Written, or dropped when fd is a pipe that is full: poll says there is room for 4096 bytes, and no call gives more. */
void put(int fd, const char *data, ssize_t len)
{
	struct pollfd p = { fd, POLLOUT, 0 };

	while (len > 0 && poll(&p, 1, 0) == 1) {
		const ssize_t w = write(fd, data, static_cast<std::size_t>(len));

		if (w < 0 && errno != EINTR)
			return;
		data += w > 0 ? w : 0;
		len -= w > 0 ? w : 0;
	}
}

int say(const std::string &line, int rc)
{
	const std::string text = "lc-super: " + line + "\n";

	put(STDERR_FILENO, text.data(), static_cast<ssize_t>(text.size()));
	return rc;
}

std::uint64_t mono_ms()
{
	struct timespec ts = {};

	clock_gettime(CLOCK_MONOTONIC, &ts);
	return static_cast<std::uint64_t>(ts.tv_sec) * 1000u + static_cast<std::uint64_t>(ts.tv_nsec) / 1000000u;
}

std::string slurp(const std::string &path)
{
	std::ifstream in(path, std::ios::binary);

	return std::string(std::istreambuf_iterator<char>(in), std::istreambuf_iterator<char>());
}

bool spill(const std::string &path, const std::string &data, int flags)
{
	const int fd = open(path.c_str(), O_WRONLY | O_CREAT | O_CLOEXEC | flags, 0600);
	const bool ok = fd >= 0 && write(fd, data.data(), data.size()) == static_cast<ssize_t>(data.size());

	if (fd >= 0)
		close(fd);
	return ok;
}

/* The signals this program waits for, blocked and read from a descriptor. *old is the mask a child gets back. */
int open_signals(sigset_t *old)
{
	sigset_t set;

	sigemptyset(&set);
	for (int sig : { SIGTERM, SIGINT, SIGHUP, SIGCHLD })
		sigaddset(&set, sig);
	std::signal(SIGPIPE, SIG_IGN);		/* a reader of the log that goes away ends no feed */
	std::signal(SIGCHLD, SIG_DFL);		/* inherited as ignored, it would hide every end from waitpid */
	if (sigprocmask(SIG_BLOCK, &set, old) != 0)
		return -1;
	return signalfd(-1, &set, SFD_CLOEXEC | SFD_NONBLOCK);
}

/* What came on the descriptor: true when a stop was among it. */
bool stop_among(int fd)
{
	struct signalfd_siginfo info;
	bool stop = false;

	while (read(fd, &info, sizeof info) == static_cast<ssize_t>(sizeof info))
		stop = stop || info.ssi_signo != static_cast<std::uint32_t>(SIGCHLD);
	return stop;
}

/* In a new child: the kernel's signal at its parent's end, the signals as a program expects them, and the program. */
[[noreturn]] void become(pid_t parent, int death, const sigset_t &mask, const std::vector<std::string> &argv)
{
	std::vector<char *> args;

	for (const std::string &a : argv)
		args.push_back(const_cast<char *>(a.c_str()));
	args.push_back(nullptr);
	std::signal(SIGPIPE, SIG_DFL);
	if (prctl(PR_SET_PDEATHSIG, death) == 0 && getppid() == parent && sigprocmask(SIG_SETMASK, &mask, nullptr) == 0)
		execv(args[0], args.data());
	_exit(127);
}

std::string cause(int status)
{
	return WIFSIGNALED(status) ? "signal " + std::to_string(WTERMSIG(status))
				   : "exit " + std::to_string(WEXITSTATUS(status));
}

/* ------------------------------------------------------------ run: one program */

/* The budget and the pause before this start: the pause in ms, or -1 when the starts are spent. */
long take_start(const std::string &name)
{
	const cl_super_values &v = cl_super_design;
	const std::string file = name + ".starts", old = slurp(file);
	const std::uint64_t now = mono_ms();
	int recent = 0;

	for (std::size_t at = 0; at + sizeof now <= old.size(); at += sizeof now) {
		std::uint64_t t = 0;

		std::memcpy(&t, old.data() + at, sizeof t);
		if (now - t < v.window_ms)
			recent++;
	}
	if (recent >= v.starts || !spill(file, std::string(reinterpret_cast<const char *>(&now), sizeof now), O_APPEND))
		return -1;
	return recent == 0 ? 0 : static_cast<long>(v.backoff_ms[std::min(recent, CL_SUPER_BACKOFFS) - 1]);
}

/* One of the program's two streams: passed on as it comes, and read for the ready line. */
struct stream {
	int from, to;
	std::string line;		/* the line that is being read, its first bytes */

	/* True when the ready line went by. */
	bool pass(const std::string &ready)
	{
		char buf[4096];
		bool seen = false;
		ssize_t n;

		while ((n = read(from, buf, sizeof buf)) > 0) {
			put(to, buf, n);
			for (ssize_t i = 0; i < n; i++) {
				if (buf[i] == '\n') {
					seen = seen || line == ready;
					line.clear();
				} else if (line.size() <= ready.size()) {
					line += buf[i];
				}
			}
		}
		if (n == 0) {
			close(from);
			from = -1;
		}
		return seen;
	}
};

/* How often the program's main thread went to sleep so far. */
std::string sleeps(pid_t pid)
{
	const std::string text = slurp("/proc/" + std::to_string(pid) + "/status"), key = "\nvoluntary_ctxt_switches:";
	const std::size_t at = text.find(key);

	return at == std::string::npos ? std::string() : text.substr(at + key.size(), text.find('\n', at + 1) - at - key.size());
}

int run(const std::string &name)
{
	const cl_super_values &v = cl_super_design;
	const std::string raw = slurp(name + ".cmd"), who = name + ": ";
	std::vector<std::string> argv;
	stream out = { -1, STDOUT_FILENO, {} }, err = { -1, STDERR_FILENO, {} };
	int outs[2], errs[2], status = 0;
	std::uint64_t kill_at = 0, look_at;
	bool ready = false, stopping = false, killed = false;
	std::string slept;
	sigset_t old;
	const int signals = open_signals(&old);
	const pid_t parent = getppid();

	/* A launch manager that ended before the first call is not the parent any more. */
	if (prctl(PR_SET_PDEATHSIG, SIGTERM) != 0 || getppid() != parent ||
	    slurp("/proc/" + std::to_string(parent) + "/comm") != "launch_manager\n")
		return say(who + "not started by the launch manager", 1);
	for (std::size_t at = 0; at < raw.size(); at += argv.back().size() + 1)
		argv.emplace_back(raw.c_str() + at);
	if (signals < 0 || argv.empty())
		return say(who + "no command is given, or no signal can be waited for", 1);
	void *const alive = score_lcm_alive_initialize(name.c_str());
	if (alive == nullptr)
		return say(who + "the launch manager's alive interface is not there", 1);

	const long pause = take_start(name);
	if (pause < 0)
		return say(who + std::to_string(v.starts) + " starts in " + std::to_string(v.window_ms) + " ms are spent", 1);
	/* The clock is read once a turn: a time that passed between two reads would be a wait without an end. */
	for (std::uint64_t now = mono_ms(), until = now + static_cast<std::uint64_t>(pause); now < until; now = mono_ms()) {
		struct pollfd p = { signals, POLLIN, 0 };

		(void)poll(&p, 1, static_cast<int>(until - now));
		if (stop_among(signals))
			return say(who + "stopped before its start", 0);
	}

	/* Nothing but the standard three goes on to the program: not the launch manager's channel, nor the feeder's lock. */
	for (int fd = 3; fd < static_cast<int>(sysconf(_SC_OPEN_MAX)) && fd < 65536; fd++) {
		const int flags = fcntl(fd, F_GETFD);

		if (flags >= 0)
			(void)fcntl(fd, F_SETFD, flags | FD_CLOEXEC);
	}
	if (pipe2(outs, O_CLOEXEC) != 0 || pipe2(errs, O_CLOEXEC) != 0)
		return say(who + "no pipe", 1);
	const pid_t self = getpid(), pid = fork();
	if (pid == 0) {
		unsetenv("LCM_ALIVE_INTERFACE_PATH");
		/* Not in the run directory: S-CORE's log would take the launch manager's etc/logging.json. */
		if (chdir("/") == 0 && dup2(outs[1], STDOUT_FILENO) >= 0 && dup2(errs[1], STDERR_FILENO) >= 0)
			become(self, SIGKILL, old, argv);
		_exit(127);
	}
	close(outs[1]);
	close(errs[1]);
	if (pid < 0)
		return say(who + "no process", 1);
	out.from = outs[0];
	err.from = errs[0];
	(void)fcntl(out.from, F_SETFL, O_NONBLOCK);
	(void)fcntl(err.from, F_SETFL, O_NONBLOCK);

	const std::string ready_line = argv[0].substr(argv[0].rfind('/') + 1) + ": ready";
	look_at = mono_ms();
	for (;;) {
		struct pollfd fds[] = { { signals, POLLIN, 0 }, { out.from, POLLIN, 0 }, { err.from, POLLIN, 0 } };

		(void)poll(fds, 3, LOOK_MS / 4);
		const bool ended = waitpid(pid, &status, WNOHANG) == pid;	/* before the last read of what it wrote */
		const bool seen_out = out.from >= 0 && out.pass(ready_line);
		const bool seen_err = err.from >= 0 && err.pass(ready_line);
		if (ended)
			break;
		if (stop_among(signals) && !stopping) {
			stopping = true;
			kill_at = mono_ms() + v.term_ms;
			(void)kill(pid, SIGTERM);
		}
		if (stopping && !killed && mono_ms() >= kill_at) {
			killed = true;
			(void)kill(pid, SIGKILL);
		}
		if (!ready && !stopping && (seen_out || seen_err)) {
			if (score_mw_lifecycle_report_running() != 0) {
				(void)kill(pid, SIGKILL);
				(void)waitpid(pid, &status, 0);
				return say(who + "the launch manager took no report", 1);
			}
			ready = true;
		}
		if (mono_ms() >= look_at) {
			const std::string now = sleeps(pid);

			look_at = mono_ms() + LOOK_MS;
			if (ready && !now.empty() && now != slept)
				score_lcm_alive_report_alive(alive);
			slept = now;
		}
	}
	if (stopping)
		return say(who + (ready ? "stopped" : "not ready when it was stopped") + (killed ? ", by SIGKILL" : ""), 0);
	return say(who + cause(status) + (ready ? "" : ", before it was ready"), 1);
}

/* ------------------------------------------------------------ down: the launch manager has given up */

int down()
{
	const bool noted = spill("down", "", 0);
	const pid_t parent = getppid();

	if (!noted || slurp("/proc/" + std::to_string(parent) + "/comm") != "launch_manager\n")
		return say("down: not started by the launch manager", 1);
	(void)say("down: the launch manager has given up, and both programs are stopped", 0);
	return kill(parent, SIGTERM) == 0 ? 0 : 1;
}

/* ------------------------------------------------------------ up: the launch manager */

/* The files of the run directory open as fd, and then dir itself. No link is followed. */
void clear_away(const std::string &dir, int fd)
{
	const int etc = openat(fd, "etc", O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);

	for (const char *name : RUN_FILES)
		(void)unlinkat(fd, name, 0);
	for (const char *name : RUN_ETC)
		if (etc >= 0)
			(void)unlinkat(etc, name, 0);
	if (etc >= 0)
		close(etc);
	(void)unlinkat(fd, "etc", AT_REMOVEDIR);
	if (rmdir(dir.c_str()) != 0)
		(void)say("a run directory under /tmp could not be removed", 0);
}

/* dir opened and locked, or -1: it is no directory, it is another user's, or a process of its `up` still runs. */
int own(const std::string &dir)
{
	struct stat st = {};
	const int fd = open(dir.c_str(), O_RDONLY | O_DIRECTORY | O_NOFOLLOW);

	if (fd >= 0 && fstat(fd, &st) == 0 && st.st_uid == geteuid() && (st.st_mode & 07777) == 0700 &&
	    flock(fd, LOCK_EX | LOCK_NB) == 0 && fstat(fd, &st) == 0 && st.st_nlink > 0)
		return fd;
	if (fd >= 0)
		close(fd);
	return -1;
}

/* What an `up` that was killed left under /tmp. */
void sweep()
{
	std::vector<std::string> found;
	DIR *const tmp = opendir("/tmp");

	for (const struct dirent *e; tmp != nullptr && (e = readdir(tmp)) != nullptr;)
		if (std::strncmp(e->d_name, RUN_PREFIX, sizeof RUN_PREFIX - 1) == 0)
			found.push_back(std::string("/tmp/") + e->d_name);
	if (tmp != nullptr)
		closedir(tmp);
	for (const std::string &dir : found) {
		const int fd = own(dir);

		if (fd >= 0) {
			clear_away(dir, fd);
			close(fd);
		}
	}
}

/* A new run directory, locked: its descriptor, which the launch manager and lc-super inherit, or -1. */
int make_dir(std::string *dir)
{
	for (int tries = 0; tries < 5; tries++) {	/* another `up`'s sweep may take the new one before its lock */
		char name[] = "/tmp/" RUN_PREFIX "XXXXXX";
		const int fd = mkdtemp(name) != nullptr ? own(name) : -1;

		if (fd >= 0) {
			*dir = name;
			return fd;
		}
	}
	return -1;
}

/* The run directory: the launch manager's working directory, which lc_feed.json names as /proc/self/cwd. */
bool lay_out(const std::string &dir, const std::string &here, const cl_super_spec *specs, int n)
{
	for (int i = 0; i < n; i++) {
		std::string raw;

		for (char *const *a = specs[i].argv; *a != nullptr; a++)
			raw.append(*a).push_back('\0');
		if (!spill(dir + "/" + specs[i].name + ".cmd", raw, O_EXCL))
			return false;
	}
	return mkdir((dir + "/etc").c_str(), 0700) == 0 && symlink(here.c_str(), (dir + "/bin").c_str()) == 0 &&
	       symlink((here + "/lc_com.json").c_str(), (dir + "/etc/mw_com_config.json").c_str()) == 0 &&
	       symlink((here + "/lc_logging.json").c_str(), (dir + "/etc/logging.json").c_str()) == 0;
}

int up(int argc, char **argv)
{
	cl_super_spec specs[CL_SUPER_CHILDREN_MAX];
	const int n = cl_super_parse(argc, argv, specs, CL_SUPER_CHILDREN_MAX);
	char exe[PATH_MAX];
	std::string dir;
	sigset_t old;
	std::uint64_t kill_at = 0;
	int status = 0;
	bool stopping = false, killed = false;

	if (n < 0)
		return 2;
	for (const char *name : NAMES)
		if (std::none_of(specs, specs + n, [&](const cl_super_spec &s) { return std::strcmp(s.name, name) == 0; }))
			return say("the children are gw and feed, both", 2);
	if (n != 2 || specs[0].silent_ms != 0 || specs[1].silent_ms != 0)
		return say("the children are gw and feed, with no heartbeat", 2);
	const ssize_t len = readlink("/proc/self/exe", exe, sizeof exe);
	if (len <= 0 || len == static_cast<ssize_t>(sizeof exe))
		return say("its own directory cannot be found", 1);
	std::string here(exe, static_cast<std::size_t>(len));
	here.erase(here.rfind('/'));
	for (const char *name : { "/launch_manager", "/lc_feed.bin", "/lc_com.json", "/lc_logging.json" })
		if (access((here + name).c_str(), R_OK) != 0)
			return say(std::string(name + 1) + " is not beside lc-super", 1);

	const int signals = open_signals(&old);
	if (signals < 0 || prctl(PR_SET_CHILD_SUBREAPER, 1) != 0)
		return say("cannot be set up", 1);
	sweep();
	const int dir_fd = make_dir(&dir);
	if (dir_fd < 0)
		return say("no run directory can be made under /tmp", 1);
	if (!lay_out(dir, here, specs, n)) {
		clear_away(dir, dir_fd);
		return say("the run directory cannot be written", 1);
	}
	const pid_t self = getpid(), lm = fork();
	if (lm == 0) {
		if (chdir(dir.c_str()) == 0)
			become(self, SIGTERM, old, { here + "/launch_manager", "-c", here + "/lc_feed.bin" });
		_exit(127);
	}
	for (bool running = lm > 0; running;) {
		struct pollfd p = { signals, POLLIN, 0 };
		int st = 0;

		(void)poll(&p, 1, stopping ? 50 : -1);
		if (stop_among(signals) && !stopping) {
			stopping = true;
			kill_at = mono_ms() + STOP_MS;
			(void)kill(lm, SIGTERM);
		}
		if (stopping && !killed && mono_ms() >= kill_at) {
			killed = true;
			(void)kill(lm, SIGKILL);
		}
		for (pid_t pid; (pid = waitpid(-1, &st, WNOHANG)) > 0;)
			if (pid == lm) {
				running = false;
				status = st;
			}
	}
	/* What the launch manager left, had it to be killed, ends by the kernel's signal and comes here. */
	bool left = true;
	for (const std::uint64_t until = mono_ms() + SWEEP_MS; mono_ms() < until;) {
		const pid_t pid = waitpid(-1, nullptr, WNOHANG);

		if (pid < 0 && errno == ECHILD) {
			left = false;
			break;
		}
		if (pid == 0)
			(void)poll(nullptr, 0, 10);
	}
	const bool gave_up = faccessat(dir_fd, "down", F_OK, 0) == 0;
	clear_away(dir, dir_fd);
	if (left)
		return say("a process it started is still there", 1);
	if (lm < 0)
		return say("no process for the launch manager", 1);
	if (gave_up)
		return say("given up: nothing of the feed runs", 1);
	if (killed || !WIFEXITED(status) || WEXITSTATUS(status) != 0)
		return say("the launch manager ended with " + cause(status) + ": nothing of the feed runs", 1);
	return stopping ? 0 : say("the launch manager ended unasked: nothing of the feed runs", 1);
}
}  // namespace

int main(int argc, char **argv)
{
	const std::string mode = argc > 1 ? argv[1] : "";

	if (mode == "up")
		return up(argc - 2, argv + 2);
	if (mode == "run" && argc == 3)
		return run(argv[2]);
	if (mode == "down" && argc == 2)
		return down();
	return say("usage: lc-super up --child gw -- COMMAND [ARG...] ';' --child feed -- COMMAND [ARG...] ';'", 2);
}
