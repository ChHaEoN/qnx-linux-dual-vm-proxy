"""Instrument cluster supervisor: cl_super, which keeps the cluster's renderers running (sdv/cluster).

What is tested, and how:

- The life of one child (cl_super_life and its calls), through a driver written here with a stepped clock: the back-off
  and its cap, the restart budget over its window, the silence rule from the first byte on and the start-up grace before
  it, SIGTERM then SIGKILL after the kill grace, the stop. Nothing in these reads a clock, so each bound is held to the
  millisecond.
- The command line: `--child NAME [--heartbeat MS] -- ARGV... ;` groups and every refusal.
- The running supervisor on real children, a small C program this file builds (it exits at once, crashes, hangs after some
  beats, never beats, floods its pipe, ignores SIGTERM, closes its pipe and lives): what is restarted, killed, left
  alone and reaped, the descriptors each child has, the lines logged and the exit code. One child's failure changes
  nothing for another. These run with small injected design values; only lower bounds of time are asserted, and each wait
  ends on the event it waits for.
- cl-super itself, by the Makefile's target, and the source: C99 and POSIX, integers only, nothing of QNX's, no shell.

Every child this file starts ends by itself: it dies with its supervisor and after a lifetime of its own, and each test
checks that none is left. Nothing is found or stopped by name, and nothing this file did not start is signalled.

Nothing here is a result: every number is a design value or a test's own.

What this does NOT show: the supervisor built by qcc or on a QNX host, qnx-cluster under it, any timing (how long a
restart takes), what the display shows while a child is down, and any safety property.

It needs gcc on Linux (WSL Ubuntu-24.04 or CI's tooling job); without it these tests skip, and under SDV_REQUIRE_GEN=1
they fail instead. The sanitizer build alone skips where gcc does not link and run it.
"""
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
CLUSTER = REPO / "sdv" / "cluster"
REQUIRE_ENV = "SDV_REQUIRE_GEN"
FILES = ("cl_super.h", "cl_super.c", "cl_super_main.c")
WAIT_S = 60         # no wait is this long unless the test fails

CFLAGS = ("-std=c99", "-Wall", "-Wextra", "-ffp-contract=off")       # the design's
STRICT = ("-Werror", "-Wpedantic")
SAN = ("-O1", "-fsanitize=address,undefined", "-fno-sanitize-recover=all")

# `values`: the design values. `life SILENT B1,B2,B3,STARTS,WINDOW,TERM,GRACE`: one child's life, a call per line on stdin
# (`tick T`, `started T`, `beat T`, `exited T`, `stop T`), each answered `ACTION STATE DEADLINE` (`-` for none).
# `parse ARGS`: the table. `run B1,B2,B3,STARTS,WINDOW,TERM,GRACE ARGS`: the supervisor with injected values.
DRIVER_C = r"""
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "cl_super.h"

static int values(const char *s, cl_super_values *v)
{
	return sscanf(s, "%" SCNu32 ",%" SCNu32 ",%" SCNu32 ",%d,%" SCNu32 ",%" SCNu32 ",%" SCNu32, &v->backoff_ms[0],
			&v->backoff_ms[1], &v->backoff_ms[2], &v->starts, &v->window_ms, &v->term_ms, &v->grace_ms) == 7;
}

static int life(uint32_t silent, const cl_super_values *v)
{
	cl_super_life l;
	char op[16];
	uint64_t t;
	int first = 1;

	while (scanf("%15s %" SCNu64, op, &t) == 2) {
		int a = CL_SUPER_DO_NOTHING;
		uint64_t d;

		if (first)
			cl_super_life_init(&l, silent, t);
		first = 0;
		if (strcmp(op, "tick") == 0)
			a = cl_super_tick(&l, v, t);
		else if (strcmp(op, "started") == 0)
			cl_super_started(&l, v, t);
		else if (strcmp(op, "beat") == 0)
			cl_super_beat(&l, t);
		else if (strcmp(op, "exited") == 0)
			cl_super_exited(&l, v, t);
		else if (strcmp(op, "stop") == 0)
			a = cl_super_stop(&l, v, t);
		else
			return 2;
		d = cl_super_deadline(&l, v);
		if (d == CL_SUPER_NEVER)
			printf("%d %d -\n", a, l.state);
		else
			printf("%d %d %" PRIu64 "\n", a, l.state, d);
	}
	return 0;
}

int main(int argc, char **argv)
{
	cl_super_spec spec[CL_SUPER_CHILDREN_MAX];
	cl_super_values v;
	int i, j, n;

	if (argc == 2 && strcmp(argv[1], "values") == 0) {
		v = cl_super_design;
		printf("%d %d %d %d %d %d %d %d\n", (int)v.backoff_ms[0], (int)v.backoff_ms[1], (int)v.backoff_ms[2], v.starts,
			(int)v.window_ms, (int)v.term_ms, (int)v.grace_ms, CL_SUPER_SILENT_MS);
		return 0;
	}
	if (argc == 4 && strcmp(argv[1], "life") == 0 && values(argv[3], &v))
		return life((uint32_t)atoi(argv[2]), &v);
	if (argc >= 2 && strcmp(argv[1], "parse") == 0) {
		n = cl_super_parse(argc - 2, argv + 2, spec, CL_SUPER_CHILDREN_MAX);
		printf("%d\n", n);
		for (i = 0; i < n; i++) {
			printf("%s %d", spec[i].name, (int)spec[i].silent_ms);
			for (j = 0; spec[i].argv[j]; j++)
				printf(" [%s]", spec[i].argv[j]);
			printf("\n");
		}
		return 0;
	}
	if (argc >= 3 && strcmp(argv[1], "run") == 0 && values(argv[2], &v)) {
		n = cl_super_parse(argc - 3, argv + 3, spec, CL_SUPER_CHILDREN_MAX);
		return n < 1 ? 2 : cl_super_run(&v, spec, n);
	}
	if (argc >= 4 && strcmp(argv[1], "signed") == 0 && values(argv[2], &v)) {
		n = cl_super_parse(argc - 4, argv + 4, spec, CL_SUPER_CHILDREN_MAX);
		return n < 1 ? 2 : cl_super_run_signed(&v, spec, n, argv[3]);
	}
	return 2;
}
"""

# A child: FAKE MODE LOG [N]. It appends `start PID MS` to LOG (CLOCK_MONOTONIC), then does as MODE says. It dies with its
# parent (the supervisor) and at the latest after its own lifetime, whatever it ignores.
FAKE_C = r"""
#define _GNU_SOURCE
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/prctl.h>
#include <sys/resource.h>
#include <time.h>
#include <unistd.h>

static const char *path;

static void note(const char *what)
{
	char b[300];
	int fd = open(path, O_WRONLY | O_CREAT | O_APPEND | O_CLOEXEC, 0600);
	struct timespec ts;

	clock_gettime(CLOCK_MONOTONIC, &ts);
	snprintf(b, sizeof b, "%s %d %lld\n", what, (int)getpid(), (long long)ts.tv_sec * 1000 + ts.tv_nsec / 1000000);
	if (write(fd, b, strlen(b)) < 0)
		_exit(99);
	close(fd);
}

static void on_term(int sig)
{
	(void)sig;
	note("term");
	_exit(7);
}

/* How often this child was started before, by its log. */
static int started(void)
{
	char ln[300];
	int n = 0;
	FILE *f = fopen(path, "r");

	while (f && fgets(ln, sizeof ln, f))
		n += strncmp(ln, "start ", 6) == 0;
	if (f)
		fclose(f);
	return n;
}

static void nap(int ms)
{
	struct timespec ts = { ms / 1000, (ms % 1000) * 1000000L };

	nanosleep(&ts, NULL);
}

static void beat(void)
{
	if (write(3, "b", 1) != 1 && errno != EAGAIN)
		_exit(98);
}

static void fds(void)
{
	char b[200] = "fds", n[20];
	DIR *d = opendir("/proc/self/fd");
	struct dirent *e;
	int have[64], i;

	memset(have, 0, sizeof have);
	while ((e = readdir(d)) != NULL)
		if (e->d_name[0] != '.' && atoi(e->d_name) != dirfd(d) && atoi(e->d_name) < 64)
			have[atoi(e->d_name)] = 1;
	closedir(d);
	for (i = 0; i < 64; i++)
		if (have[i]) {
			snprintf(n, sizeof n, ",%d", i);
			strcat(b, n);
		}
	note(b);
}

static void dispositions(void)
{
	static const int sigs[] = { SIGTERM, SIGINT, SIGHUP, SIGCHLD, SIGPIPE };
	struct sigaction sa;
	sigset_t set;
	unsigned int i;
	int bad = 0;

	sigprocmask(SIG_SETMASK, NULL, &set);
	for (i = 0; i < sizeof sigs / sizeof sigs[0]; i++) {
		sigaction(sigs[i], NULL, &sa);
		bad += sa.sa_handler != SIG_DFL || sigismember(&set, sigs[i]);
	}
	note(bad ? "signals-changed" : "signals-default");
}

int main(int argc, char **argv)
{
	const char *mode = argv[1];
	int n = argc > 3 ? atoi(argv[3]) : 0, i;
	struct rlimit none = { 0, 0 };
	static char block[4096];
	char go[300];
	int first;

	path = argv[2];
	setrlimit(RLIMIT_CORE, &none);
	prctl(PR_SET_PDEATHSIG, SIGKILL);
	alarm(120);
	first = started() == 0;
	if (strcmp(mode, "fds") == 0) {
		fds();
		dispositions();
	}
	if (strcmp(mode, "silent") == 0)
		signal(SIGTERM, on_term);
	if (strcmp(mode, "stubborn") == 0)
		signal(SIGTERM, SIG_IGN);
	note("start");
	if (strcmp(mode, "beat-exit") == 0)
		beat();
	if (strcmp(mode, "exit") == 0 || strcmp(mode, "beat-exit") == 0)
		return n;
	if (strcmp(mode, "exit-once") == 0 && first)
		return n;
	if (strcmp(mode, "hang-once") == 0) {		/* a beat and no more, then an exit at every later start */
		if (!first)
			return n;
		beat();
	}
	if (strcmp(mode, "beat-exit-when-told") == 0 && first) {	/* told by a file LOG.go; a later start stays */
		snprintf(go, sizeof go, "%s.go", path);
		while (access(go, F_OK) != 0)
			nap(5);
		beat();
		return n;
	}
	if (strcmp(mode, "crash") == 0) {
		/* a core handler behind a pipe ignores the limit, and holds a crashed child up for a second */
		prctl(PR_SET_DUMPABLE, 0);
		raise(SIGSEGV);
	}
	if (strcmp(mode, "steady") == 0)
		for (;;) {
			beat();
			nap(20);
		}
	if (strcmp(mode, "flood") == 0)
		for (;;)
			if (write(3, block, sizeof block) < 0 && errno == EAGAIN)
				nap(1);
	if (strcmp(mode, "silent") == 0 || strcmp(mode, "stubborn") == 0)
		for (i = 0; i < n; i++) {
			beat();
			nap(10);
		}
	if (strcmp(mode, "closes") == 0) {
		beat();
		close(3);
	}
	for (;;)
		nap(1000);
}
"""


# The driver's calls to poll, fork and kill, taken over at the link (-Wl,--wrap), by the environment: WRAP_POLL_FAILS_WHEN
# NAME: poll() fails with ENOMEM once the file NAME exists (until then it waits at most 10 ms); WRAP_FORK_FAILS: fork() fails
# with EAGAIN; WRAP_KILL_ONLY_SAYS: kill() sends nothing and says `KILL PID SIGNAL` on stderr.
WRAP_C = r"""
#define _POSIX_C_SOURCE 200809L
#include <errno.h>
#include <poll.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <unistd.h>

int __real_poll(struct pollfd *fds, nfds_t n, int timeout);
pid_t __real_fork(void);
int __real_kill(pid_t pid, int sig);
ssize_t __real_read(int fd, void *buf, size_t n);

int __wrap_poll(struct pollfd *fds, nfds_t n, int timeout)
{
	const char *when = getenv("WRAP_POLL_FAILS_WHEN");
	struct stat st;

	if (when == NULL)
		return __real_poll(fds, n, timeout);
	if (stat(when, &st) == 0) {
		errno = ENOMEM;
		return -1;
	}
	return __real_poll(fds, n, timeout > 10 ? 10 : timeout);
}

pid_t __wrap_fork(void)
{
	pid_t pid;

	if (getenv("WRAP_FORK_FAILS") != NULL) {
		errno = EAGAIN;
		return -1;
	}
	pid = __real_fork();
	if (pid == 0 && getenv("WRAP_FORK_CHILD_TERMED") != NULL)
		raise(SIGTERM);
	return pid;
}

ssize_t __wrap_read(int fd, void *buf, size_t n)
{
	if (n == 4096 && getenv("WRAP_READ_NEVER_EMPTY") != NULL)
		return (ssize_t)n;
	return __real_read(fd, buf, n);
}

int __wrap_kill(pid_t pid, int sig)
{
	if (getenv("WRAP_KILL_ONLY_SAYS") != NULL) {
		fprintf(stderr, "KILL %d %d\n", (int)pid, sig);
		return 0;
	}
	return __real_kill(pid, sig);
}
"""


def _missing(what):
    """An input is not there: skip, or fail under SDV_REQUIRE_GEN=1 (read strictly: 1, or off)."""
    value = os.environ.get(REQUIRE_ENV)
    if value == "1":
        pytest.fail("%s=1 and an input of the cluster supervisor tests is missing: %s" % (REQUIRE_ENV, what), pytrace=False)
    if value not in (None, "", "0"):
        pytest.fail("%s is %r: it is 1, or unset (a mistyped switch must not read as off)" % (REQUIRE_ENV, value),
                    pytrace=False)
    pytest.skip(what)


def _tool(name):
    tool = shutil.which(name)
    if tool is None or not sys.platform.startswith("linux"):
        _missing("needs %s on Linux: runs in WSL and in CI's tooling job" % name)
    return tool


def _compile(args):
    return subprocess.run(args, capture_output=True, text=True, timeout=300)


def _sanitizers_run(gcc, d):
    """Whether gcc here links a program under SAN and it runs clean: the runtimes are not on every machine."""
    src, exe = d / "san-probe.c", d / "san-probe"
    src.write_text("int main(void)\n{\n\treturn 0;\n}\n", encoding="ascii")
    if _compile([gcc, *CFLAGS, *SAN, "-o", str(exe), str(src)]).returncode != 0:
        return False
    r = subprocess.run([str(exe)], capture_output=True, text=True, timeout=60)
    return r.returncode == 0 and not r.stderr


@pytest.fixture(scope="module", params=["-O2", "san"])
def driver(request, tmp_path_factory):
    gcc = _tool("gcc")
    d = tmp_path_factory.mktemp("clsuper" + request.param)
    opts = [request.param]
    if request.param == "san":
        if not _sanitizers_run(gcc, d):
            pytest.skip("gcc here does not link and run -fsanitize=address,undefined")
        opts = list(SAN)
    (d / "driver.c").write_text(DRIVER_C, encoding="ascii")
    out = d / "driver"
    r = _compile([gcc, *CFLAGS, *STRICT, *opts, "-I", str(CLUSTER), "-o", str(out), str(d / "driver.c"),
                  str(CLUSTER / "cl_super.c")])
    assert r.returncode == 0 and not r.stderr, r.stderr
    return str(out)


@pytest.fixture(scope="module")
def fake(tmp_path_factory):
    gcc = _tool("gcc")
    d = tmp_path_factory.mktemp("fake")
    (d / "fake.c").write_text(FAKE_C, encoding="ascii")
    r = _compile([gcc, "-std=c99", "-O2", "-Wall", "-o", str(d / "cl-fake-child"), str(d / "fake.c")])
    assert r.returncode == 0, r.stderr
    return str(d / "cl-fake-child")


@pytest.fixture(scope="module")
def wrapped(tmp_path_factory):
    """The driver with poll, fork and kill taken over (WRAP_C): it does what the environment says, otherwise the real ones."""
    gcc = _tool("gcc")
    d = tmp_path_factory.mktemp("wrapped")
    (d / "driver.c").write_text(DRIVER_C, encoding="ascii")
    (d / "wrap.c").write_text(WRAP_C, encoding="ascii")
    out = d / "driver"
    r = _compile([gcc, *CFLAGS, *STRICT, "-O2", "-I", str(CLUSTER), "-o", str(out), str(d / "driver.c"), str(d / "wrap.c"),
                  str(CLUSTER / "cl_super.c"), "-Wl,--wrap=poll,--wrap=fork,--wrap=kill,--wrap=read"])
    assert r.returncode == 0 and not r.stderr, r.stderr
    return str(out)


# ============================================================ one child's life, on a stepped clock

NOTHING, START, TERM, KILL = range(4)                           # the actions
WAITING, RUNNING, TERMED, KILLED, DOWN, STOPPED = range(6)      # the states
DESIGN = "500,1000,2000,10,60000,500,5000"


def life(driver, text, silent=1000, values=DESIGN):
    """Each line of text is `CALL = ACTION STATE DEADLINE`, the answer written by hand."""
    calls, want = [], []
    for ln in text.strip().split("\n"):
        call, answer = ln.split("=")
        calls.append(" ".join(call.split()))
        a, s, d = answer.split()
        want.append("%d %d %s" % (globals()[a], globals()[s], d))
    r = subprocess.run([driver, "life", str(silent), values], input="\n".join(calls) + "\n", capture_output=True, text=True,
                       timeout=60)
    assert r.returncode == 0 and not r.stderr, r.stderr
    got = r.stdout.splitlines()
    assert len(got) == len(want), r.stdout
    for i, (g, w) in enumerate(zip(got, want)):
        assert g == w, "call %d, %s: %s, want %s" % (i, calls[i], g, w)


def test_the_design_values(driver):
    r = subprocess.run([driver, "values"], capture_output=True, text=True, timeout=60)
    assert r.stdout.split() == ["500", "1000", "2000", "10", "60000", "500", "5000", "1000"]


def test_the_back_off_grows_to_its_cap_and_stays_there(driver):
    life(driver, """
        tick 100      = START   WAITING 100
        started 100   = NOTHING RUNNING 5100
        exited 150    = NOTHING WAITING 650
        tick 649      = NOTHING WAITING 650
        tick 650      = START   WAITING 650
        started 650   = NOTHING RUNNING 5650
        exited 700    = NOTHING WAITING 1700
        tick 1699     = NOTHING WAITING 1700
        tick 1700     = START   WAITING 1700
        started 1700  = NOTHING RUNNING 6700
        exited 1800   = NOTHING WAITING 3800
        tick 3799     = NOTHING WAITING 3800
        tick 3800     = START   WAITING 3800
        started 3800  = NOTHING RUNNING 8800
        exited 3900   = NOTHING WAITING 5900
    """)


def test_a_run_as_long_as_the_window_begins_the_back_off_again(driver):
    life(driver, """
        started 0     = NOTHING RUNNING -
        exited 10     = NOTHING WAITING 510
        started 510   = NOTHING RUNNING -
        exited 60509  = NOTHING WAITING 61509
        started 61509 = NOTHING RUNNING -
        exited 121509 = NOTHING WAITING 122009
    """, silent=0)


def test_the_silence_counts_from_the_first_byte_and_each_byte_moves_it(driver):
    life(driver, """
        started 0     = NOTHING RUNNING 5000
        tick 4999     = NOTHING RUNNING 5000
        beat 4999     = NOTHING RUNNING 5999
        tick 5000     = NOTHING RUNNING 5999
        beat 5500     = NOTHING RUNNING 6500
        tick 6499     = NOTHING RUNNING 6500
        tick 6500     = TERM    TERMED  7000
    """)


def test_a_child_that_never_beats_has_the_start_up_grace(driver):
    life(driver, """
        started 0     = NOTHING RUNNING 5000
        tick 1001     = NOTHING RUNNING 5000
        tick 4999     = NOTHING RUNNING 5000
        tick 5000     = TERM    TERMED  5500
    """)


def test_a_restarted_child_has_the_start_up_grace_again(driver):
    life(driver, """
        started 0     = NOTHING RUNNING 5000
        beat 100      = NOTHING RUNNING 1100
        exited 200    = NOTHING WAITING 700
        started 700   = NOTHING RUNNING 5700
    """)


def test_a_child_with_no_heartbeat_is_never_silent(driver):
    life(driver, """
        started 0     = NOTHING RUNNING -
        tick 9999999  = NOTHING RUNNING -
    """, silent=0)


def test_sigkill_follows_sigterm_after_the_kill_grace_once(driver):
    life(driver, """
        started 0     = NOTHING RUNNING 5000
        beat 10       = NOTHING RUNNING 1010
        tick 1010     = TERM    TERMED  1510
        tick 1011     = NOTHING TERMED  1510
        beat 1100     = NOTHING TERMED  1510
        tick 1509     = NOTHING TERMED  1510
        tick 1510     = KILL    KILLED  -
        tick 9999     = NOTHING KILLED  -
        exited 10000  = NOTHING WAITING 10500
    """)


def starts(n, gap, first=0):
    """n starts in a row, each child dead at once, the back-offs all gap: the lines of them, and the last one's answer."""
    lines, t = [], first
    for i in range(n):
        lines.append("started %d = NOTHING RUNNING -" % t)
        if i < n - 1:
            lines.append("exited %d = NOTHING WAITING %d" % (t, t + gap))
            t += gap
    return lines, t


def test_the_budget_is_ten_starts_and_the_eleventh_in_the_window_is_not_made(driver):
    lines, t = starts(10, 100)
    life(driver, "\n".join(lines + ["exited %d = NOTHING DOWN -" % t, "tick 999999 = NOTHING DOWN -"]), silent=0,
         values="100,100,100,10,60000,500,5000")


@pytest.mark.parametrize("gap,state", [(5999, "DOWN -"), (6000, "WAITING 60000")])
def test_the_budget_s_window_to_the_millisecond(driver, gap, state):
    """The eleventh start is due gap x 10 after the first: inside the window it is not made, at its end it is."""
    lines, t = starts(10, gap)
    life(driver, "\n".join(lines + ["exited %d = NOTHING %s" % (t, state)]), silent=0,
         values="%d,%d,%d,10,60000,500,5000" % (gap, gap, gap))


def test_the_budget_s_window_slides(driver):
    """After a long run the older starts are out of the window: what counts is the last ten."""
    lines, t = starts(9, 100)
    more, u = starts(10, 100, first=70000)
    life(driver, "\n".join(lines + ["exited 69900 = NOTHING WAITING 70000"] + more[:-1] + [more[-1]]
                           + ["exited %d = NOTHING DOWN -" % u]), silent=0, values="100,100,100,10,60000,500,5000")


def test_a_stop_ends_each_state(driver):
    life(driver, """
        started 0     = NOTHING RUNNING 5000
        stop 10       = TERM    TERMED  510
        tick 509      = NOTHING TERMED  510
        tick 510      = KILL    KILLED  -
        exited 520    = NOTHING STOPPED -
        tick 99999    = NOTHING STOPPED -
    """)
    life(driver, """
        started 0     = NOTHING RUNNING 5000
        exited 5      = NOTHING WAITING 505
        stop 10       = NOTHING STOPPED -
        tick 505      = NOTHING STOPPED -
    """)
    life(driver, """
        started 0     = NOTHING RUNNING 5000
        tick 5000     = TERM    TERMED  5500
        stop 5100     = NOTHING TERMED  5500
        tick 5500     = KILL    KILLED  -
        exited 5501   = NOTHING STOPPED -
    """)


def test_a_stop_leaves_a_child_that_is_down_down(driver):
    life(driver, """
        started 0     = NOTHING RUNNING -
        exited 5      = NOTHING DOWN -
        stop 10       = NOTHING DOWN -
    """, silent=0, values="100,100,100,1,60000,500,5000")


# ============================================================ the command line

def parse(driver, *args):
    r = subprocess.run([driver, "parse", *args], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    return r.stdout.splitlines(), r.stderr


def test_the_command_line_s_groups(driver):
    out, err = parse(driver, "--child", "cluster", "--heartbeat", "1000", "--", "/x/qnx-cluster", "--renderer", "v2", "", "--",
                     ";", "--child", "scene_2-b", "--", "/x/scene", ";")
    assert out == ["2", "cluster 1000 [/x/qnx-cluster] [--renderer] [v2] [] [--]", "scene_2-b 0 [/x/scene]"] and err == ""


def test_the_command_line_takes_eight_children(driver):
    group = [["--child", "c%d" % i, "--", "/x", ";"] for i in range(9)]
    assert parse(driver, *sum(group[:8], []))[0][0] == "8"
    out, err = parse(driver, *sum(group, []))
    assert out == ["-1"] and err


GOOD = ["--child", "a", "--heartbeat", "20", "--", "/x", ";"]
REFUSED = {
    "nothing": [],
    "no-child": ["--", "/x", ";"],
    "no-name": ["--child"],
    "empty-name": ["--child", "", "--", "/x", ";"],
    "a-name-with-a-space": ["--child", "a b", "--", "/x", ";"],
    "a-name-with-a-newline": ["--child", "a\nb", "--", "/x", ";"],
    "a-name-too-long": ["--child", "a" * 33, "--", "/x", ";"],
    "a-name-twice": GOOD + GOOD,
    "no-dashes": ["--child", "a", "/x", ";"],
    "no-command": ["--child", "a", "--", ";"],
    "an-empty-command": ["--child", "a", "--", "", ";"],
    "a-command-with-no-path": ["--child", "a", "--", "sh", "-c", "x", ";"],
    "no-end": ["--child", "a", "--", "/x", "y"],
    "a-second-group-with-no-end": GOOD + ["--child", "b", "--", "/x", "y"],
    "a-word-between": GOOD + ["x"],
    "heartbeat-none": ["--child", "a", "--heartbeat"],
    "heartbeat-0": ["--child", "a", "--heartbeat", "0", "--", "/x", ";"],
    "heartbeat-empty": ["--child", "a", "--heartbeat", "", "--", "/x", ";"],
    "heartbeat-negative": ["--child", "a", "--heartbeat", "-5", "--", "/x", ";"],
    "heartbeat-word": ["--child", "a", "--heartbeat", "5ms", "--", "/x", ";"],
    "heartbeat-too-long": ["--child", "a", "--heartbeat", "60001", "--", "/x", ";"],
    "heartbeat-over-32-bits": ["--child", "a", "--heartbeat", "4294967297", "--", "/x", ";"],
    "heartbeat-twice": ["--child", "a", "--heartbeat", "5", "--heartbeat", "5", "--", "/x", ";"],
}


@pytest.mark.parametrize("name", sorted(REFUSED))
def test_the_command_line_refuses(driver, name):
    out, err = parse(driver, *REFUSED[name])
    assert out == ["-1"], out
    assert err.startswith("cl-super: ") and err.count("\n") == 1, err


def test_the_command_line_takes_the_heartbeat_s_bounds(driver):
    for ms in ("1", "60000"):
        assert parse(driver, "--child", "a", "--heartbeat", ms, "--", "/x", ";")[0][0] == "1", ms


# ============================================================ the supervisor on real children

# back-offs, starts, window, kill grace, start-up grace: small, and a budget no test meets unless it asks for one.
# The budget's ring holds at most CL_SUPER_STARTS_MAX starts, so a short window, not a large count, keeps it out of the way.
QUICK = "20,20,20,16,100,300,20000"
SILENT = "400"
STEADY = "2000"         # for a child that has to live: wide, as the machine may be busy


class Super:
    """A supervisor run by this test, its log in files. On leaving, it is stopped if it still runs, and no child it started
    may be left."""

    def __init__(self, driver, tmp_path, *groups, values=QUICK, pass_fds=(), names=None, sign=None, **popen):
        self.dir = tmp_path
        self.logs = {}
        args = [driver, "run", values] if sign is None else [driver, "signed", values, str(sign)]
        for g in groups:
            name, beat, cmd = g[0], g[1], list(g[2:])
            self.logs[name] = tmp_path / (name + ".log")
            args += ["--child", name] + (["--heartbeat", beat] if beat else []) + ["--"] + cmd + [";"]
        self.err = tmp_path / "super.err"
        with open(self.err, "wb") as f:
            self.p = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=f, pass_fds=pass_fds, **popen)

    def __enter__(self):
        return self

    def __exit__(self, kind, value, tb):
        if self.p.poll() is None:
            self.p.terminate()
            try:
                self.p.wait(WAIT_S)
            except subprocess.TimeoutExpired:
                self.p.kill()       # its children die with it (PR_SET_PDEATHSIG)
                self.p.wait()
                if kind is None:
                    raise
        if kind is None:
            for name in self.logs:
                for pid in self.pids(name):
                    until(lambda pid=pid: not alive(pid), "child %d of %s is gone" % (pid, name))

    def lines(self, name, what="start"):
        """(pid, ms) of each line of the child's log that says what."""
        try:
            text = self.logs[name].read_text(encoding="ascii")
        except FileNotFoundError:
            return []
        rows = [ln.split() for ln in text.split("\n")[:-1]]
        return [(int(r[1]), int(r[2])) for r in rows if r[0] == what]

    def pids(self, name):
        return [pid for pid, _ms in self.lines(name)]

    def said(self, name):
        return [ln for ln in self.err.read_text(encoding="ascii").split("\n") if ln.startswith("cl-super: %s: " % name)]

    def wait_starts(self, name, n, within=WAIT_S):
        until(lambda: len(self.lines(name)) >= n or self.p.poll() is not None, "%d starts of %s" % (n, name), within)
        assert len(self.lines(name)) >= n, self.err.read_text(encoding="ascii")

    def stop(self, sig=signal.SIGTERM):
        self.p.send_signal(sig)
        return self.p.wait(WAIT_S)

    def finishes(self, within):
        """Its exit code. A supervisor still there after within seconds is killed (its children die with it) and the test
        fails: the test itself ends, instead of waiting for the end of a supervisor that does not come."""
        try:
            return self.p.wait(within)
        except subprocess.TimeoutExpired:
            self.p.kill()
            self.p.wait()
            pytest.fail("the supervisor did not end within %d s" % within, pytrace=False)


def until(cond, what, within=WAIT_S):
    end = time.monotonic() + within
    while not cond():
        assert time.monotonic() < end, "never came: " + what
        time.sleep(0.01)


def alive(pid):
    """Whether pid is one of this file's children still (a number used again by another program is not)."""
    try:
        stat = Path("/proc/%d/stat" % pid).read_text(encoding="ascii", errors="replace")
    except (FileNotFoundError, ProcessLookupError):
        return False
    return "(cl-fake-child)" in stat


def _comm(pid):
    """The name of a process that lives, not of a zombie; None without one."""
    try:
        name, rest = Path("/proc/%d/stat" % pid).read_text(encoding="ascii", errors="replace").split("(", 1)[1].rsplit(")", 1)
    except (FileNotFoundError, ProcessLookupError):
        return None
    return None if rest.split()[0] == "Z" else name


def children(pid):
    """(pid, state) of each process whose parent is pid."""
    out = []
    for d in Path("/proc").iterdir():
        if d.name.isdigit():
            try:
                rest = (d / "stat").read_text(encoding="ascii", errors="replace").rsplit(")", 1)[1].split()
            except (FileNotFoundError, ProcessLookupError, PermissionError):
                continue
            if int(rest[1]) == pid:
                out.append((int(d.name), rest[0]))
    return out


def used_ms(pid):
    """The processor time the process has used."""
    ticks = [int(x) for x in Path("/proc/%d/stat" % pid).read_text().rsplit(")", 1)[1].split()[11:13]]
    return sum(ticks) * 1000 // os.sysconf("SC_CLK_TCK")


def log(tmp_path, name):
    return str(tmp_path / (name + ".log"))


def test_a_child_that_exits_is_started_again_and_its_code_is_logged(driver, fake, tmp_path):
    with Super(driver, tmp_path, ("a", None, fake, "exit", log(tmp_path, "a"), "3")) as s:
        s.wait_starts("a", 4)
        assert s.stop() == 0
        said = s.said("a")
        assert said[0] == "cl-super: a: exit 3; start 2 in 20 ms", said
        assert said[1] == "cl-super: a: exit 3; start 3 in 20 ms", said
        assert len(set(s.pids("a"))) == len(s.pids("a"))


def test_a_child_that_exits_with_0_is_started_again_too(driver, fake, tmp_path):
    with Super(driver, tmp_path, ("a", None, fake, "exit", log(tmp_path, "a"), "0")) as s:
        s.wait_starts("a", 2)
        assert s.said("a")[0] == "cl-super: a: exit 0; start 2 in 20 ms"


def test_a_crash_is_started_again_and_its_signal_is_logged(driver, fake, tmp_path):
    with Super(driver, tmp_path, ("a", None, fake, "crash", log(tmp_path, "a"))) as s:
        s.wait_starts("a", 3)
        assert s.said("a")[0] == "cl-super: a: signal %d; start 2 in 20 ms" % signal.SIGSEGV


def test_the_back_off_is_kept_between_real_starts(driver, fake, tmp_path):
    with Super(driver, tmp_path, ("a", None, fake, "exit", log(tmp_path, "a"), "1"), values="60,120,240,16,100000,300,20000") as s:
        s.wait_starts("a", 5)
        ms = [t for _pid, t in s.lines("a")]
        for gap, least in zip([b - a for a, b in zip(ms, ms[1:])], (60, 120, 240, 240)):
            assert gap >= least - 1, ms


def test_the_budget_spent_the_supervisor_ends_with_1_and_one_line(driver, fake, tmp_path):
    with Super(driver, tmp_path, ("a", None, fake, "exit", log(tmp_path, "a"), "4"), values="5,5,5,4,60000,300,20000") as s:
        assert s.p.wait(WAIT_S) == 1
        assert len(s.lines("a")) == 4
        said = s.said("a")
        assert len(said) == 4 and said[-1] == "cl-super: a: exit 4; down: 4 starts in 60000 ms are spent", said


def test_a_child_that_is_down_leaves_the_others_running(driver, fake, tmp_path):
    with Super(driver, tmp_path, ("a", None, fake, "exit", log(tmp_path, "a"), "4"),
               ("b", STEADY, fake, "steady", log(tmp_path, "b")), values="5,5,5,3,60000,300,20000") as s:
        until(lambda: any("down" in ln for ln in s.said("a")), "a is down")
        time.sleep(1.0)
        assert s.p.poll() is None and len(s.lines("a")) == 3 and sum("down" in ln for ln in s.said("a")) == 1
        assert len(s.lines("b")) == 1 and alive(s.pids("b")[0]) and s.said("b") == []
        assert s.stop() == 0


def test_the_sign_is_there_from_the_moment_a_child_is_given_up_until_every_child_has_lasted_again(driver, fake, tmp_path):
    """The part a second party can read. The window is 1500 ms here."""
    sign, values = tmp_path / "given-up", "20,20,20,3,1500,300,20000"
    seen = []
    with Super(driver, tmp_path, ("a", None, fake, "exit", log(tmp_path, "a"), "4"), values=values, sign=sign) as s:
        while s.p.poll() is None:
            seen.append((len(s.lines("a")), sign.exists()))
            time.sleep(0.002)
        assert s.p.returncode == 1
    assert not any(there for starts, there in seen if starts < 3), "not while it is still started again"
    said = "a: exit 4; down: 3 starts in 1500 ms are spent\n"
    assert sign.read_text(encoding="ascii") == said, "it outlives the supervisor"
    (tmp_path / "a.log").unlink()
    with Super(driver, tmp_path, ("a", STEADY, fake, "steady", log(tmp_path, "a")), values=values, sign=sign) as s:
        s.wait_starts("a", 1)
        begun = s.lines("a")[0][1]
        assert sign.exists(), "a new start is no proof"
        until(lambda: not sign.exists(), "the sign goes")
        assert time.monotonic_ns() // 1_000_000 - begun >= 1500 - 100, "not before the child has lasted for the window"
    assert not list(tmp_path.glob("given-up*"))


def test_a_child_that_is_given_up_beside_one_that_runs_keeps_the_sign(driver, fake, tmp_path):
    sign = tmp_path / "given-up"
    with Super(driver, tmp_path, ("a", None, fake, "exit", log(tmp_path, "a"), "4"), ("b", STEADY, fake, "steady", log(tmp_path, "b")),
               values="20,20,20,3,300,300,20000", sign=sign) as s:
        until(sign.exists, "the sign")
        time.sleep(0.8)
        assert sign.read_text(encoding="ascii").startswith("a: exit 4; down: ") and s.stop() == 0
    assert sign.exists()


def test_a_sign_that_cannot_be_written_is_said_and_changes_nothing_else(driver, fake, tmp_path):
    with Super(driver, tmp_path, ("a", None, fake, "exit", log(tmp_path, "a"), "4"), values="20,20,20,3,60000,300,20000",
               sign=tmp_path / "no" / "given-up") as s:
        assert s.finishes(WAIT_S) == 1 and len(s.lines("a")) == 3
        assert s.err.read_text(encoding="ascii").count("cl-super: the sign is not written, error 2") == 1


def test_one_child_s_failures_do_not_touch_another(driver, fake, tmp_path):
    """Beside b, one child crashes over and over, one is killed for its silence by SIGKILL, and one floods its pipe."""
    with Super(driver, tmp_path, ("a", None, fake, "crash", log(tmp_path, "a")),
               ("h", SILENT, fake, "stubborn", log(tmp_path, "h"), "2"), ("f", STEADY, fake, "flood", log(tmp_path, "f")),
               ("b", STEADY, fake, "steady", log(tmp_path, "b"))) as s:
        s.wait_starts("a", 12)
        s.wait_starts("h", 3)
        assert len(s.lines("b")) == 1 and alive(s.pids("b")[0]) and s.said("b") == [], s.said("b")
        assert len(s.lines("f")) == 1 and alive(s.pids("f")[0]) and s.said("f") == [], s.said("f")
        crash = [t for _p, t in s.lines("a")]
        h1, h2 = [t for _p, t in s.lines("h")][:2]
        assert sum(h1 < t < h2 for t in crash) >= 2, "a starts again while h is being killed"


def test_a_child_whose_heartbeat_stops_is_sent_sigterm_and_started_again(driver, fake, tmp_path):
    with Super(driver, tmp_path, ("a", SILENT, fake, "silent", log(tmp_path, "a"), "3")) as s:
        s.wait_starts("a", 2)
        terms, begun = s.lines("a", "term"), s.lines("a")
        assert terms[0][0] == begun[0][0] and terms[0][1] - begun[0][1] >= int(SILENT) - 1, "after the silence, by SIGTERM"
        assert terms[0][1] - begun[0][1] < 20000, "a byte came, so the silence counts, not the start-up grace"
        assert s.said("a")[0] == "cl-super: a: no heartbeat, exit 7; start 2 in 20 ms"


def test_a_child_that_ignores_sigterm_is_killed(driver, fake, tmp_path):
    with Super(driver, tmp_path, ("a", SILENT, fake, "stubborn", log(tmp_path, "a"), "3")) as s:
        s.wait_starts("a", 2)
        ms = [t for _p, t in s.lines("a")]
        assert ms[1] - ms[0] >= int(SILENT) + 300 - 1, "the kill grace is kept"
        assert s.said("a")[0] == "cl-super: a: no heartbeat, signal 9; start 2 in 20 ms"


def test_a_child_that_never_beats_lives_through_its_start_up_grace_only(driver, fake, tmp_path):
    with Super(driver, tmp_path, ("a", "50", fake, "silent", log(tmp_path, "a"), "0"), values="20,20,20,16,100,300,700") as s:
        s.wait_starts("a", 2)
        assert s.lines("a", "term")[0][1] - s.lines("a")[0][1] >= 600, "the grace, not the silence"


def test_a_child_that_closes_its_pipe_and_lives_is_silent(driver, fake, tmp_path):
    """And the supervisor does not spin on the closed pipe: it closes its own end while the child lives, and uses next to
    no processor time meanwhile."""
    def pipes():
        n = 0
        for p in Path("/proc/%d/fd" % s.p.pid).iterdir():
            try:
                n += os.readlink(str(p)).startswith("pipe:")
            except FileNotFoundError:       # closed since it was listed
                pass
        return n

    with Super(driver, tmp_path, ("a", "3000", fake, "closes", log(tmp_path, "a"))) as s:
        s.wait_starts("a", 1)
        until(lambda: pipes() == 2, "only the supervisor's own pipe is open")
        assert alive(s.pids("a")[0]), "closed at the pipe's end, not at the child's"
        before = used_ms(s.p.pid)
        s.wait_starts("a", 2)
        after = used_ms(s.p.pid)
        ms = [t for _p, t in s.lines("a")]
        assert ms[1] - ms[0] >= 2999
        assert after - before < 500
        assert s.said("a")[0] == "cl-super: a: no heartbeat, signal 15; start 2 in 20 ms"


def test_the_supervisor_sleeps_again_after_a_child_was_reaped_and_started_again(driver, fake, tmp_path):
    """A signal wakes it once: with nothing more to do it waits in poll(), and uses next to no processor time."""
    with Super(driver, tmp_path, ("a", None, fake, "exit-once", log(tmp_path, "a"), "1")) as s:
        s.wait_starts("a", 2)
        before = used_ms(s.p.pid)
        time.sleep(3)
        after = used_ms(s.p.pid)
        assert len(s.lines("a")) == 2 and len(s.said("a")) == 1 and alive(s.pids("a")[1])
        assert after - before < 200, "%d ms of 3000" % (after - before)
        assert s.stop() == 0


def test_an_end_after_a_silence_is_logged_by_its_own_cause(driver, fake, tmp_path):
    with Super(driver, tmp_path, ("a", SILENT, fake, "hang-once", log(tmp_path, "a"), "5")) as s:
        s.wait_starts("a", 3)
        assert s.said("a")[:2] == ["cl-super: a: no heartbeat, signal 15; start 2 in 20 ms", "cl-super: a: exit 5; start 3 in 20 ms"]


def test_a_child_that_floods_its_pipe_is_not_silent_and_a_steady_one_lives_on(driver, fake, tmp_path):
    with Super(driver, tmp_path, ("f", STEADY, fake, "flood", log(tmp_path, "f")), ("b", STEADY, fake, "steady", log(tmp_path, "b"))) as s:
        s.wait_starts("f", 1)
        s.wait_starts("b", 1)
        time.sleep(2.5)
        assert (len(s.lines("f")), len(s.lines("b"))) == (1, 1) and s.said("f") + s.said("b") == []
        assert s.stop() == 0


def test_no_child_is_left_a_zombie_and_no_descriptor_leaks(driver, fake, tmp_path):
    with Super(driver, tmp_path, ("a", SILENT, fake, "beat-exit", log(tmp_path, "a"), "1"), ("b", None, fake, "idle", log(tmp_path, "b"))) as s:
        s.wait_starts("b", 1)
        s.wait_starts("a", 3)

        def count():
            return len(list(Path("/proc/%d/fd" % s.p.pid).iterdir()))

        # The fewest seen over some starts: a waits for its next one then, and nothing is open for it.
        before, end = count(), time.monotonic() + WAIT_S
        while len(s.lines("a")) < 10:
            before = min(before, count())
            assert time.monotonic() < end, "never came: 10 starts of a"
        s.wait_starts("a", 40)
        until(lambda: count() <= before, "no more descriptors than after the first starts")
        until(lambda: not [c for c in children(s.p.pid) if c[1] == "Z"], "no zombie stays")
        assert len(children(s.p.pid)) <= 2


def test_a_child_s_pipe_is_closed_at_its_end_though_a_byte_was_still_in_it(driver, fake, tmp_path):
    """The supervisor is stopped while the child writes its byte and ends, so it hears the byte and reaps the child in one turn."""
    def pipes():
        n = 0
        for p in Path("/proc/%d/fd" % s.p.pid).iterdir():
            try:
                n += os.readlink(str(p)).startswith("pipe:")
            except FileNotFoundError:       # closed since it was listed
                pass
        return n

    with Super(driver, tmp_path, ("a", "20000", fake, "beat-exit-when-told", log(tmp_path, "a"), "1")) as s:
        s.wait_starts("a", 1)
        until(lambda: pipes() == 3, "the supervisor's own pipe and a's read end")
        s.p.send_signal(signal.SIGSTOP)
        try:
            (tmp_path / "a.log.go").touch()
            until(lambda: children(s.p.pid) == [(s.pids("a")[0], "Z")], "a has ended and is not reaped")
        finally:
            s.p.send_signal(signal.SIGCONT)
        s.wait_starts("a", 2)
        until(lambda: pipes() == 3, "only the new child's read end beside the supervisor's own pipe", within=10)


def test_each_child_gets_the_standard_three_and_its_own_pipe_s_end_only(driver, fake, tmp_path):
    """Not another child's pipe, not the supervisor's own, not one the supervisor was started with; and the signals as
    a program expects them."""
    r, w = os.pipe()
    try:
        with Super(driver, tmp_path, ("a", STEADY, fake, "steady", log(tmp_path, "a")), ("b", "20000", fake, "fds", log(tmp_path, "b")),
                   ("c", None, fake, "fds", log(tmp_path, "c")), pass_fds=(r, w)) as s:
            s.wait_starts("b", 1)
            s.wait_starts("c", 1)
            assert len(s.lines("b", "fds,0,1,2,3")) == 1, s.logs["b"].read_text()
            assert len(s.lines("c", "fds,0,1,2")) == 1, s.logs["c"].read_text()
            assert len(s.lines("b", "signals-default")) == 1 and len(s.lines("c", "signals-default")) == 1
    finally:
        os.close(r)
        os.close(w)


def test_a_command_that_cannot_be_run_spends_its_budget(driver, tmp_path):
    with Super(driver, tmp_path, ("a", None, str(tmp_path / "nothing-here")), values="5,5,5,2,60000,300,20000") as s:
        assert s.p.wait(WAIT_S) == 1
        assert s.said("a") == ["cl-super: a: exit 127; start 2 in 5 ms", "cl-super: a: exit 127; down: 2 starts in 60000 ms are spent"]


@pytest.mark.parametrize("sig", ["SIGTERM", "SIGINT", "SIGHUP"])  # by name: Windows has no SIGHUP
def test_a_stop_ends_every_child_and_exits_0(driver, fake, tmp_path, sig):
    """One child dies of SIGTERM, one ignores it and is killed, one is between two starts."""
    with Super(driver, tmp_path, ("a", STEADY, fake, "steady", log(tmp_path, "a")), ("h", None, fake, "stubborn", log(tmp_path, "h")),
               ("w", None, fake, "exit", log(tmp_path, "w"), "1"), values="60000,60000,60000,16,100,300,20000") as s:
        for name in "ahw":
            s.wait_starts(name, 1)
        until(lambda: s.said("w"), "w waits for its next start")
        assert s.stop(getattr(signal, sig)) == 0
        assert children(s.p.pid) == [] and not any(alive(p) for n in "ahw" for p in s.pids(n))
        assert len(s.lines("w")) == 1 and len(s.lines("a")) == 1


@pytest.mark.parametrize("sig", [signal.SIGKILL, signal.SIGSEGV], ids=["killed", "crashed"])
def test_a_supervisor_that_ends_without_being_told_to_leaves_no_child_running(driver, tmp_path, sig):
    """On Linux as on the Orin. The children are a program that arranges nothing for this itself."""
    asleep = ["/bin/sleep", "300"]
    with Super(driver, tmp_path, ("a", None, *asleep), ("b", None, *asleep)) as s:
        until(lambda: len(children(s.p.pid)) == 2 and all(_comm(p) == "sleep" for p, _st in children(s.p.pid)), "two children")
        pids = [p for p, _st in children(s.p.pid)]
        s.p.send_signal(sig)
        s.p.wait(WAIT_S)
        try:
            until(lambda: not any(_comm(p) == "sleep" for p in pids), "both children are gone", within=5)
        finally:
            for p in pids:
                if _comm(p) == "sleep":
                    os.kill(p, signal.SIGKILL)


def test_a_second_stop_changes_nothing(driver, fake, tmp_path):
    with Super(driver, tmp_path, ("h", None, fake, "stubborn", log(tmp_path, "h")), values="20,20,20,16,100,600,20000") as s:
        s.wait_starts("h", 1)
        s.p.send_signal(signal.SIGTERM)
        time.sleep(0.1)
        assert s.stop() == 0 and len(s.lines("h")) == 1


def test_a_stop_works_though_the_signals_were_blocked_at_the_start(driver, fake, tmp_path):
    """A signal mask is inherited: one that blocks SIGTERM or SIGCHLD must not make a supervisor that hears neither."""
    old = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTERM, signal.SIGCHLD})
    try:
        s = Super(driver, tmp_path, ("a", None, fake, "exit", log(tmp_path, "a"), "1"))
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, old)
    with s:
        s.wait_starts("a", 3)
        s.p.send_signal(signal.SIGTERM)
        until(lambda: s.p.poll() is not None, "the supervisor has stopped")
        assert s.p.returncode == 0


def test_a_log_nobody_reads_any_more_ends_nothing(driver, fake, tmp_path):
    r, w = os.pipe()
    p = subprocess.Popen([driver, "run", QUICK, "--child", "a", "--", fake, "exit", log(tmp_path, "a"), "1", ";"], stderr=w)
    os.close(w)
    os.close(r)
    try:
        until(lambda: (tmp_path / "a.log").exists() and (tmp_path / "a.log").read_text().count("start ") >= 4, "four starts")
        assert p.poll() is None
        p.terminate()
        assert p.wait(WAIT_S) == 0
    finally:
        if p.poll() is None:
            p.kill()
            p.wait()


def test_the_supervisor_started_with_its_standard_three_closed_gives_none_of_them_its_own_pipes(driver, fake, tmp_path):
    """Were descriptor 0 free, the supervisor's first pipe would take it and every child would have it as its input."""
    args = [driver, "run", QUICK, "--child", "c", "--", fake, "fds", log(tmp_path, "c"), ";"]
    p = subprocess.Popen(["/bin/sh", "-c", 'exec "$@" <&- >&- 2>&-', "sh"] + args)
    try:
        until(lambda: (tmp_path / "c.log").exists() and " " in (tmp_path / "c.log").read_text(), "c has started")
        until(lambda: "start " in (tmp_path / "c.log").read_text(), "c has started")
        pid = [int(ln.split()[1]) for ln in (tmp_path / "c.log").read_text().splitlines() if ln.startswith("start ")][0]
        assert {os.readlink("/proc/%d/fd/%d" % (pid, i)) for i in range(3)} == {"/dev/null"}
        assert "fds,0,1,2 " in (tmp_path / "c.log").read_text()
        p.terminate()
        assert p.wait(WAIT_S) == 0
        until(lambda: not alive(pid), "c is gone")
    finally:
        if p.poll() is None:
            p.kill()
            p.wait()


def test_a_descriptor_3_the_supervisor_was_started_with_is_not_a_child_s_without_a_heartbeat(driver, fake, tmp_path):
    """Descriptor 3 is where a heartbeat's end goes: a child with none must not have another one there."""
    args = [driver, "run", QUICK, "--child", "c", "--", fake, "fds", log(tmp_path, "c"), ";"]
    p = subprocess.Popen(["/bin/sh", "-c", 'exec 3</dev/null; exec "$@"', "sh"] + args, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        until(lambda: (tmp_path / "c.log").exists() and "fds," in (tmp_path / "c.log").read_text(), "c has listed its descriptors")
        text = (tmp_path / "c.log").read_text()
        assert "fds,0,1,2 " in text, text
        pid = [int(ln.split()[1]) for ln in text.splitlines() if ln.startswith("start ")][0]
        p.terminate()
        assert p.wait(WAIT_S) == 0
        until(lambda: not alive(pid), "c is gone")
    finally:
        if p.poll() is None:
            p.kill()
            p.wait()


def test_one_child_s_deadline_is_never_another_one_s_wait(driver, fake, tmp_path):
    """b's only deadline is its start-up grace, 20 s away; a, before it in the table, has to be started again every 20 ms."""
    with Super(driver, tmp_path, ("a", None, fake, "exit", log(tmp_path, "a"), "1"),
               ("b", "20000", fake, "idle", log(tmp_path, "b"))) as s:
        s.wait_starts("b", 1)
        s.wait_starts("a", 4, within=10)
        assert len(s.lines("b")) == 1 and s.said("b") == []


def test_what_came_before_now_is_heard_before_the_silence_at_now_is_judged(driver, fake, tmp_path):
    """A supervisor that was not running for longer than a steady child's silence: the bytes that waited for it count."""
    with Super(driver, tmp_path, ("a", "800", fake, "steady", log(tmp_path, "a"))) as s:
        s.wait_starts("a", 1)
        time.sleep(0.3)
        s.p.send_signal(signal.SIGSTOP)
        try:
            time.sleep(1.6)
        finally:
            s.p.send_signal(signal.SIGCONT)
        time.sleep(0.6)
        assert len(s.lines("a")) == 1 and s.said("a") == []
        assert s.stop() == 0


def test_a_poll_that_fails_ends_the_supervisor_with_1_after_its_children_are_ended(wrapped, fake, tmp_path):
    """The clock goes on when poll() does not work: the child that ignores SIGTERM is sent SIGKILL after the kill grace."""
    mark = tmp_path / "a.log"       # the child writes it once it ignores SIGTERM
    with Super(wrapped, tmp_path, ("a", None, fake, "stubborn", str(mark)), env=dict(os.environ, WRAP_POLL_FAILS_WHEN=str(mark))) as s:
        assert s.finishes(10) == 1
        err = s.err.read_text(encoding="ascii")
        assert err.count("cannot wait for its children, error 12") == 1 and err.count("\n") == 1, err
        assert len(s.pids("a")) == 1


def test_a_start_that_cannot_make_its_pipe_is_a_failed_start_that_spends_the_budget(driver, fake, tmp_path):
    def few_files():
        import resource
        resource.setrlimit(resource.RLIMIT_NOFILE, (5, 5))     # 0, 1, 2 and the supervisor's own pipe

    with Super(driver, tmp_path, ("a", SILENT, fake, "steady", log(tmp_path, "a")), values="20,20,20,3,60000,300,500",
               preexec_fn=few_files, start_new_session=True) as s:
        assert s.finishes(10) == 1
        said = s.said("a")
        assert len(said) == 3 and all("no pipe, error 24; " in ln for ln in said), said
        assert said[0].endswith("; start 2 in 20 ms") and said[2].endswith("; down: 3 starts in 60000 ms are spent")
        assert s.lines("a") == []


def test_a_start_that_cannot_make_its_process_is_a_failed_start_and_signals_no_one(wrapped, fake, tmp_path):
    env = dict(os.environ, WRAP_FORK_FAILS="1", WRAP_KILL_ONLY_SAYS="1")
    with Super(wrapped, tmp_path, ("a", SILENT, fake, "steady", log(tmp_path, "a")), values="20,20,20,3,60000,300,500", env=env) as s:
        assert s.finishes(10) == 1
        said = s.said("a")
        assert len(said) == 3 and all("no process, error 11; " in ln for ln in said), said
        assert s.lines("a") == [] and "KILL" not in s.err.read_text(encoding="ascii")


def test_a_signal_before_the_child_s_program_runs_ends_the_child_and_not_by_the_supervisor_s_handler(wrapped, fake, tmp_path):
    with Super(wrapped, tmp_path, ("a", None, fake, "idle", log(tmp_path, "a")), values="20,20,20,3,60000,300,500",
               env=dict(os.environ, WRAP_FORK_CHILD_TERMED="1")) as s:
        assert s.finishes(10) == 1
        assert [ln.split(";")[0] for ln in s.said("a")] == ["cl-super: a: signal 15"] * 3 and s.lines("a") == []


def test_a_pipe_that_is_never_empty_holds_nobody_up(wrapped, fake, tmp_path):
    with Super(wrapped, tmp_path, ("f", STEADY, fake, "idle", log(tmp_path, "f")), ("a", None, fake, "exit", log(tmp_path, "a"), "1"),
               env=dict(os.environ, WRAP_READ_NEVER_EMPTY="1")) as s:
        # f's pipe is readable once f is gone: only then is it read, and only ever full
        s.wait_starts("f", 1)
        os.kill(s.pids("f")[0], signal.SIGTERM)
        s.wait_starts("f", 2, within=10)
        n = len(s.lines("a"))
        s.wait_starts("a", n + 3, within=10)


# ============================================================ cl-super, the Makefile and the source

def _env(**extra):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("QNX_", "MAKE"))}
    env.update(extra)
    return env


def test_make_cl_super_builds_with_no_warning_into_out_and_cl_super_runs(fake, tmp_path):
    _tool("gcc")
    out = tmp_path / "out"
    r = subprocess.run([_tool("make"), "--no-print-directory", "-C", str(CLUSTER), "cl-super", "OUT=%s" % out],
                       capture_output=True, text=True, timeout=300, env=_env())
    assert r.returncode == 0 and r.stderr == "", r.stderr
    exe = str(out / "cl-super")
    bad = subprocess.run([exe], capture_output=True, text=True, timeout=60)
    assert bad.returncode == 2 and bad.stdout == ""
    assert "usage: cl-super [--sign FILE] --child NAME [--heartbeat MS] -- COMMAND [ARG...] ';'" in bad.stderr
    for sign in ("nofolder", "/" + "x" * 200):
        bad = subprocess.run([exe, "--sign", sign, "--child", "a", "--", fake, ";"], capture_output=True, text=True, timeout=60)
        assert bad.returncode == 2 and "--sign takes a path" in bad.stderr
    p = subprocess.Popen([exe, "--sign", str(tmp_path / "s"), "--child", "a", "--heartbeat", "20000", "--", fake, "steady", log(tmp_path, "a"), ";"])
    try:
        until(lambda: (tmp_path / "a.log").exists() and "start " in (tmp_path / "a.log").read_text(), "a has started")
        p.terminate()
        assert p.wait(WAIT_S) == 0
    finally:
        if p.poll() is None:
            p.kill()
            p.wait()


def test_make_cl_super_refuses_an_out_in_the_repository():
    r = subprocess.run([_tool("make"), "--no-print-directory", "-C", str(CLUSTER), "-n", "cl-super", "OUT=%s" % (REPO / "out")],
                       capture_output=True, text=True, timeout=60, env=_env())
    assert r.returncode != 0 and "OUT is inside the repository" in r.stderr
    assert not (REPO / "out").exists()


def _code(name):
    text = (CLUSTER / name).read_text(encoding="ascii")
    return re.sub(r'"(?:[^"\\]|\\.)*"', '""', re.sub(r"/\*.*?\*/", " ", text, flags=re.S))


POSIX = {"<errno.h>", "<fcntl.h>", "<poll.h>", "<signal.h>", "<stdint.h>", "<stdio.h>", "<string.h>", "<sys/types.h>",
         "<sys/wait.h>", "<time.h>", "<unistd.h>"}


def test_the_source_is_posix_and_integer_only_with_no_shell_and_signals_only_its_own_children():
    for name in FILES:
        text, code = (CLUSTER / name).read_text(encoding="ascii"), _code(name)
        text = re.sub(r"(?ms)^#ifdef __linux__$(.*?)^(?=#else|#endif)", "", text)          # the one call beyond POSIX
        assert "prctl(" not in re.sub(r"(?s)/\*.*?\*/", "", text), name
        assert set(re.findall(r'^\s*#\s*include\s+(\S+)', text, re.M)) <= POSIX | {'"cl_super.h"'}, name
        assert not re.search(r"\b(float|double|system|popen|execvp|execlp|killpg|pipe2|__QNX\w*)\b", code), name
        assert not re.search(r"waitpid\(\s*-1|\bwait\(|kill\(\s*(-|0)", code), name
    code = _code("cl_super.c")
    assert re.findall(r"clock_gettime\s*\(\s*(\w+)", code) == ["CLOCK_MONOTONIC"]


def test_the_files_are_ascii_with_lf_only():
    for p in [CLUSTER / n for n in FILES] + [CLUSTER / "Makefile", Path(__file__)]:
        data = p.read_bytes()
        assert b"\r" not in data, p.name
        text = data.decode("ascii")
        if p.suffix in (".c", ".h"):
            assert not [ln for ln in text.split("\n") if len(ln.expandtabs(8)) > 120], p.name


# ============================================================ the README

def test_the_readme_s_section_stands_before_the_tests_and_lists_its_files():
    text = (CLUSTER / "README.md").read_text(encoding="utf-8")
    head = "### The modes and the supervisor\n"
    assert text.count(head) == 1
    body = text[text.index(head):text.index("\n## Tests\n")]
    assert not re.search(r"^## ", body, re.M), "directly before the Tests heading"
    rows = [ln for ln in body.split("\n") if ln.startswith("| `")]
    assert {n for ln in rows for n in re.findall(r"`([^`]+)`", ln.split("|")[1])} == {
        "cl_mode.h", "cl_mode.c", "clmode.py", "cl_super.h", "cl_super.c", "cl_super_main.c",
        "host/sdv-set.sh", "host/sdv-host.sh", "pi4-pins.json"}
    words = " ".join(body.split())
    for rule in ("tests/test_sdv_cluster_mode.py", "tests/test_sdv_cluster_super.py", "tests/fixtures/cluster/mode-vectors.txt",
                 "`make cl-super`", "S-CORE", "What these tests do not show"):
        assert rule in words, rule
