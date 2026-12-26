"""The cluster feed under S-CORE's launch manager (sdv/score: lc_super.cpp, lc_feed.json, build_lifecycle.py), which
FEED_SUPER=lifecycle puts in cl-super's place.

What is tested, and how:

- Everywhere: the pin and the staged files of build_lifecycle.py; its build on a stand-in clone and a stand-in bazel; the
  configuration's order, attempts and end; that its times fit lc-super's own and cl-super's.
- With a POSIX shell on Linux: the switch of score-start.sh. Unset and cl-super give the arguments they always gave;
  lifecycle gives the same two children behind unshare and `lc-super up`; any other value is refused.
- With g++ on Linux: lc_super.cpp alone, with stand-ins for the launch manager and its library, held at each of its first
  readings of the clock for longer than its back-off. It starts its program all the same.
- With gcc and g++ on Linux, without S-CORE: lc_super.cpp on stand-ins for its two headers (STUB_CPP): the pause before a
  start under a clock that goes on between two reads; `run` and `up` when SIGCHLD was ignored where they were started.
- With the binaries build_lifecycle.py made for the sources as they are and this machine (skipped without them, failed under
  SDV_LIFECYCLE_REQUIRED=1), the real score-start.sh and the real launch manager, in a namespace of the test's own with a
  private /tmp and /dev/shm. cl-gw and cl-feed are stand-ins (STAND_C) that crash, hang, spin, never get ready or ignore
  SIGTERM when they are told to: the start order and the stop order; each one crashed, stopped or spinning and started
  again; one that never gets ready, and one that crashes each time, given up with a line and exit 1; what a program
  inherits; the lock; and after each end, a killed supervisor's too, no process, no file and no lock left.
- With cl-gw, cl-feed and libcl_score.so as built too: databroker -> cl-feed -> cl-gw -> UDP under the launch manager, the
  same bytes as feed.py's, and each of the two killed and back.

Every value sent is a simulated vehicle value; every time below is a design value or a margin.

What these tests do NOT show: the launch manager on the Orin or beside the running stack; any timing (a wait ends on what is
awaited); that a loop that turns also sends; any safety property.
"""
from __future__ import annotations

import contextlib
import json
import os
import platform
import re
import select
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

import test_sdv_score as tss
import test_sdv_score_orin as tso
from test_sdv_score import binaries  # noqa: F401 -- fixture
from test_sdv_score_orin import broker, cl_feed, driver, grpc_py, rig, scripts  # noqa: F401 -- fixtures

import build_lifecycle as bl  # isort: skip -- test_sdv_score puts sdv/score on the path

SCORE, CLUSTER = tss.SCORE, tss.CLUSTER
CONF = json.loads((SCORE / "lc_feed.json").read_text(encoding="ascii"))
REQUIRE_ENV = "SDV_LIFECYCLE_REQUIRED"
ARCH = "arm64" if platform.machine() == "aarch64" else "amd64"
WAIT_S = 90.0            # no wait is this long unless the test fails


# ============================================================ the pin, the build, the configuration

def test_the_pin_is_s_core_lifecycle_v0_12_1_and_the_staged_files_are_whole():
    assert bl.PIN == "f7b11caa0be010d32376f1467e2a78e7aae4426b"
    assert bl.main(["check"]) == 0
    overlay = (SCORE / bl.OVERLAY).read_text(encoding="ascii")
    assert set(re.findall(r'"([a-z_]+\.(?:cpp|c|h))"', overlay)) == {n for n in bl.STAGED if n.endswith((".c", ".cpp", ".h"))}


def test_the_order_is_the_gateway_then_the_feeder_and_giving_up_has_a_program_that_says_so():
    comps, targets = CONF["components"], CONF["run_targets"]
    assert comps["feed"]["component_properties"]["depends_on"] == ["gw"]
    assert "depends_on" not in comps["gw"]["component_properties"]
    assert [comps[n]["component_properties"]["process_arguments"] for n in ("gw", "feed", "down")] == [["run", "gw"], ["run", "feed"], ["down"]]
    assert CONF["initial_run_target"] == "Feed" and targets["Feed"]["depends_on"] == ["feed"]
    assert CONF["fallback_run_target"]["depends_on"] == ["down"]
    assert CONF["defaults"]["component_properties"]["application_profile"]["application_type"] == "Reporting_And_Supervised"


def test_the_configuration_s_times_fit_cl_super_s_and_lc_super_s():
    text = (CLUSTER / "cl_super.c").read_text(encoding="ascii")
    (row,) = re.findall(r"cl_super_design = \{([^;]*)\};", text)
    backoff = [int(n) for n in re.findall(r"\d+", re.sub(r"/\*.*?\*/", "", row, flags=re.S))]
    deploy = CONF["defaults"]["deployment_config"]
    pause, term = max(backoff[:3]), backoff[5]
    assert deploy["ready_timeout_ms"] >= pause + 5000, "the longest pause, then the program's own start"
    assert deploy["shutdown_timeout_ms"] > term, "lc-super ends its program before the launch manager ends lc-super"
    (stop,) = re.findall(r"STOP_MS = (\d+);", (SCORE / "lc_super.cpp").read_text(encoding="ascii"))
    off = CONF["run_targets"]["Off"]["transition_timeout_ms"]
    assert 2 * deploy["shutdown_timeout_ms"] < off < int(stop)
    assert CONF["run_targets"]["Feed"]["transition_timeout_ms"] > 2 * deploy["activation_attempts"] * deploy["ready_timeout_ms"]


BAZEL = r"""#!%s
import os, pathlib, sys
if os.environ.get("STAND_FAIL"):
    sys.exit(3)
assert os.environ["DO_NOT_TRACK"] == "1", "aspect_tools_telemetry sends a report without it"
here = pathlib.Path.cwd()
(here / "argv").write_text("\n".join(sys.argv[1:]))
assert sorted(p.name for p in (here / "sdv_lc").iterdir()) == ["BUILD", "cl_super.c", "cl_super.h", "lc_feed.json", "lc_super.cpp"]
base = here / "base"
bins = base / "execroot" / "_main" / "bazel-out"
for name, data in (("score/launch_manager/src/daemon/launch_manager", b"\x7fELF\x02\x01" + bytes(12) + bytes([62, 0])),
                   ("sdv_lc/lc-super", b"\x7fELF\x02\x01" + bytes(12) + bytes([62, 0])),
                   ("sdv_lc/feed_config/lc_feed.bin", b"conf")):
    p = here / "bazel-bin" / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
for name in ("score_baselibs+/NOTICE", "score_communication+/NOTICE",
             "score_baselibs++_repo_rules+acl-deb/usr/share/doc/libacl1-dev/copyright"):
    p = base / "external" / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(name)
bins.mkdir(parents=True, exist_ok=True)
if not (here / "bazel-out").exists():
    (here / "bazel-out").symlink_to(bins)
"""


@pytest.fixture
def clone(tmp_path, monkeypatch):
    if not sys.platform.startswith("linux") or not bl.LGPL_TEXT.is_file():
        pytest.skip("the build runs on Linux, with Debian's licence texts")
    c = tmp_path / "clone"
    (c / bl.COM).parent.mkdir(parents=True)
    for name in (bl.COM, "LICENSE", "NOTICE"):
        (c / name).write_text(name, encoding="ascii")

    def git(*args):
        return subprocess.run(["git", "-C", str(c), "-c", "user.name=t", "-c", "user.email=t@example.com", *args], check=True,
                              capture_output=True, text=True).stdout.strip()
    git("init", "-q")
    git("add", ".")
    git("commit", "-qm", "stand-in")
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "bazel").write_text(BAZEL % sys.executable, encoding="ascii")
    (tmp_path / "bin" / "bazel").chmod(0o755)
    monkeypatch.setenv("PATH", "%s:%s" % (tmp_path / "bin", os.environ["PATH"]))
    monkeypatch.setenv(bl.CACHE_ENV, str(tmp_path / "cache"))
    monkeypatch.setattr(bl, "PIN", git("rev-parse", "HEAD"))
    return c


def test_a_build_stores_the_whole_set_once_and_leaves_no_package(clone):
    assert bl.main(["build", "--clone", str(clone)]) == 0
    out = bl.built("amd64")
    assert out is not None and sorted(p.name for p in out.iterdir()) == sorted((*bl.RESULTS, bl.SUMS))
    argv = (clone / "argv").read_text().splitlines()
    assert argv[-3:] == list(bl.TARGETS) and "--jobs=4" in argv and "--config=x86_64-linux" in argv and "--nohome_rc" in argv
    assert "--repo_env=DO_NOT_TRACK=1" in argv
    assert "--lockfile_mode=error" in argv and argv.index("--lockfile_mode=error") > argv.index("build"), "the lock file is held"
    assert not (clone / bl.PACKAGE).exists()
    (clone / "argv").unlink()
    assert bl.main(["build", "--clone", str(clone)]) == 0 and not (clone / "argv").exists(), "built once"
    (out / "lc_feed.bin").write_bytes(b"other")
    assert bl.built("amd64") is None


def test_a_failed_build_exits_with_1_and_leaves_neither_a_package_nor_a_result(clone, monkeypatch):
    monkeypatch.setenv("STAND_FAIL", "1")
    assert bl.main(["build", "--clone", str(clone)]) == 1
    assert not (clone / bl.PACKAGE).exists() and bl.built("amd64") is None


@pytest.mark.parametrize("spoil", ["commit", "edit", "rc", "no clone"])
def test_a_clone_that_is_not_the_pin_unedited_is_refused(clone, monkeypatch, spoil):
    if spoil == "commit":
        monkeypatch.setattr(bl, "PIN", "0" * 40)
    elif spoil == "edit":
        (clone / "NOTICE").write_text("edited", encoding="ascii")
    elif spoil == "rc":
        (clone / "user.bazelrc").touch()
    assert bl.main(["build", "--clone", str(clone.parent if spoil == "no clone" else clone)]) == 2
    assert not (clone / "argv").exists()


# ============================================================ the switch

CHILDREN = ["--child", "gw", "--", "{d}/cl-gw", "out", "--config", "{d}/orin.json", "--instance", "sdv/cluster/orin",
            "--bind", "192.0.2.1", "--to", "192.0.2.2", ";",
            "--child", "feed", "--", "{d}/cl-feed", "--config", "{d}/orin.json", "--instance", "sdv/cluster/orin", ";"]


# unshare's stand-in: what follows its options, in no namespace.
UNSHARE = 'while [ "$1" != -- ] && [ "$1" != true ]; do shift; done\n[ "$1" = true ] && exit\nshift\nexec "$@"\n'


@pytest.mark.parametrize("value", ["cl-super", "lifecycle"])
def test_the_switch_changes_the_supervisor_and_not_the_two_programs(scripts, value):  # noqa: F811
    tso.script(scripts.bin / "unshare", UNSHARE)
    shutil.copy(scripts.set / "cl-super", scripts.set / "lc-super")
    scripts.env["FEED_SUPER"] = value
    scripts.start("score")
    first = {"cl-super": ["{d}/cl-super"], "lifecycle": ["unshare", "--map-root-user", "--map-auto", "--", "{d}/lc-super", "up"]}
    want = ["-c", "3,5", *first[value], *CHILDREN]
    assert scripts.argv.read_text().splitlines() == [a.replace("{d}", str(scripts.set)) for a in want]
    assert scripts.held()


def test_the_deploy_set_needs_the_chosen_supervisor_and_not_the_other(scripts):  # noqa: F811
    tso.script(scripts.bin / "unshare", UNSHARE)
    assert "lc-super is not beside this script" in scripts.refused("score", FEED_SUPER="lifecycle")
    (scripts.set / "cl-super").rename(scripts.set / "lc-super")
    assert "cl-super is not beside this script" in scripts.refused("score", FEED_SUPER="cl-super")
    assert not scripts.lock.exists()
    scripts.env["FEED_SUPER"] = "lifecycle"
    scripts.start("score")


@pytest.mark.parametrize("value", ["", "Lifecycle", "cl-super ", "launch_manager"])
def test_any_other_supervisor_is_refused(scripts, value):  # noqa: F811
    assert "FEED_SUPER" in scripts.refused("score", FEED_SUPER=value)
    assert not scripts.lock.exists()


def test_without_ranges_for_a_user_namespace_the_switch_is_refused_before_the_lock(scripts):  # noqa: F811
    tso.script(scripts.bin / "unshare", "exit 1\n")
    assert "/etc/subuid" in scripts.refused("score", FEED_SUPER="lifecycle")
    assert not scripts.lock.exists()


# ============================================================ lc_super.cpp alone

STUB_H = 'extern "C" {\nvoid *score_lcm_alive_initialize(const char *);\nvoid score_lcm_alive_report_alive(void *);\n' \
         'int score_mw_lifecycle_report_running();\n}\n'

# What lc-super calls of S-CORE; a clock that is 300 ms further at each read; and a poll that says so when it is given a time
# that has passed, which it would take for no end at all. -1 is asked for by name and goes on to the real one.
STUB_CPP = r"""
#include <poll.h>
#include <time.h>
#include <unistd.h>

#include "score/mw/lifecycle/alive.h"

void *score_lcm_alive_initialize(const char *) { static int alive; return &alive; }
void score_lcm_alive_report_alive(void *) {}
int score_mw_lifecycle_report_running() { return 0; }

extern "C" int __wrap_clock_gettime(clockid_t, struct timespec *ts)
{
	static long ms;

	ms += 300;
	ts->tv_sec = ms / 1000;
	ts->tv_nsec = ms % 1000 * 1000000;
	return 0;
}

extern "C" int __real_poll(struct pollfd *, nfds_t, int);
extern "C" int __wrap_poll(struct pollfd *p, nfds_t n, int ms)
{
	if (ms < -1)
		_exit(write(STDERR_FILENO, "a wait without an end\n", 22) == 22 ? 70 : 71);
	return __real_poll(p, n, ms);
}
"""


@pytest.fixture(scope="module")
def alone(tmp_path_factory):
    """The directory of lc-super as built from these sources on the stand-ins, with a launch manager that ends with 3."""
    gcc, gxx = tss._gcc(), shutil.which("g++")
    if gxx is None:
        tss._missing(tss.REQUIRE_GCC_ENV, "g++ on Linux")
    d = tmp_path_factory.mktemp("alone")
    (d / "score/mw/lifecycle").mkdir(parents=True)
    for name in ("alive.h", "report_running.h"):
        (d / "score/mw/lifecycle" / name).write_text(STUB_H, encoding="ascii")
    (d / "stub.cpp").write_text(STUB_CPP, encoding="ascii")
    subprocess.run([gcc, "-c", "-o", str(d / "cl_super.o"), str(CLUSTER / "cl_super.c")], check=True)
    subprocess.run([gxx, "-std=c++17", "-Wall", "-Wextra", "-Werror", "-I", str(d), "-I", str(CLUSTER), "-Wl,--wrap=poll,--wrap=clock_gettime",
                    "-o", str(d / "lc-super"), str(SCORE / "lc_super.cpp"), str(d / "stub.cpp"), str(d / "cl_super.o")], check=True)
    for name in ("lc_feed.bin", "lc_com.json", "lc_logging.json"):
        (d / name).touch()
    tso.script(d / "launch_manager", "exit 3\n")
    return d


def end_of(argv, cwd):
    """The exit code and the lines of a program that ends by itself. Nothing of it is left, whatever it does."""
    with subprocess.Popen(argv, cwd=str(cwd), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                          start_new_session=True) as p:
        try:
            return p.communicate(timeout=20)[0], p.returncode
        finally:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(p.pid, signal.SIGKILL)


def run_gw(alone, tmp_path, first=""):
    """`lc-super run gw` as the launch manager starts it, for a program that ends at once."""
    (tmp_path / "gw.cmd").write_bytes(b"/bin/true\0")
    tso.script(tmp_path / "launch_manager", '%s "%s" run gw\nexit $?\n' % (first, alone / "lc-super"))
    return end_of([str(tmp_path / "launch_manager")], tmp_path)


def test_the_pause_before_a_start_ends_though_the_clock_passes_its_end_between_two_reads(alone, tmp_path):
    (tmp_path / "gw.starts").write_bytes(bytes(8))       # one start before this one, at 0
    assert run_gw(alone, tmp_path) == ("lc-super: gw: exit 0, before it was ready\n", 1)


# A shell is no way to hand on an ignored SIGCHLD: dash takes it back at its start.
IGNORED = ["env", "--ignore-signal=CHLD"]


def test_the_end_of_a_program_is_seen_where_sigchld_was_ignored_at_the_start(alone, tmp_path):
    assert run_gw(alone, tmp_path, " ".join(IGNORED)) == ("lc-super: gw: exit 0, before it was ready\n", 1)


def test_the_end_of_the_launch_manager_is_seen_where_sigchld_was_ignored_at_the_start(alone, tmp_path):
    children = [w for name in ("gw", "feed") for w in ("--child", name, "--", "/bin/true", ";")]
    assert end_of([*IGNORED, str(alone / "lc-super"), "up", *children], tmp_path) == (
        "lc-super: the launch manager ended with exit 3: nothing of the feed runs\n", 1)


# ============================================================ the real launch manager on stand-ins

# cl-gw and cl-feed's stand-in. It is told what to do by the file NAME.do in its --config's directory, read at its start: a
# word or none. It writes what happens to it, a line each, to the file `events` there.
STAND_C = r"""
#define _GNU_SOURCE
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

static volatile sig_atomic_t stop, spin;
static char dir[4096];
static const char *name;

static void on(int sig) { if (sig == SIGTERM) stop = 1; else spin = 1; }

static void event(const char *what)
{
	char path[4200], line[256];
	int fd, n;

	snprintf(path, sizeof path, "%s/events", dir);
	fd = open(path, O_WRONLY | O_APPEND | O_CREAT, 0600);
	n = snprintf(line, sizeof line, "%s %s %d\n", name, what, (int)getpid());
	if (write(fd, line, (size_t)n) != n)
		_exit(9);
	close(fd);
}

int main(int argc, char **argv)
{
	char path[4200], word[32] = "";
	struct sigaction act;
	sigset_t mask;
	FILE *f;
	DIR *d;
	int i, fds = 0;

	name = strrchr(argv[0], '/') + 1;
	for (i = 1; i + 1 < argc; i++)
		if (strcmp(argv[i], "--config") == 0)
			snprintf(dir, sizeof dir, "%s", argv[i + 1]);
	*strrchr(dir, '/') = '\0';
	snprintf(path, sizeof path, "%s/%s.do", dir, name);
	if ((f = fopen(path, "r")) != NULL) {
		if (fscanf(f, "%31s", word) != 1)
			word[0] = '\0';
		fclose(f);
	}
	memset(&act, 0, sizeof act);
	act.sa_handler = strcmp(word, "deaf") == 0 ? SIG_IGN : on;
	sigaction(SIGTERM, &act, NULL);
	act.sa_handler = on;
	sigaction(SIGUSR1, &act, NULL);
	for (d = opendir("/proc/self/fd"); readdir(d) != NULL;)
		fds++;
	closedir(d);
	sigprocmask(SIG_BLOCK, NULL, &mask);
	event("start");
	if (fds != 6 || getenv("LCM_ALIVE_INTERFACE_PATH") != NULL || sigismember(&mask, SIGTERM) || sigismember(&mask, SIGCHLD))
		event("dirty");			/* . and .. and 0 1 2 and opendir's own */
	if (strcmp(word, "early") == 0)
		return 3;
	if (strcmp(word, "never") != 0) {
		usleep(100000);
		event("ready");
		fprintf(strcmp(name, "cl-gw") == 0 ? stdout : stderr, "%s: ready\n", name);
		fflush(stdout);
	}
	for (i = 0; !stop; i++) {
		poll(NULL, 0, 20);
		while (spin)
			;
		if (strcmp(word, "loud") == 0 && printf("%01000d\n", i) > 0)
			fflush(stdout);
		if (strcmp(word, "crash") == 0 && i == 10)
			return 3;
	}
	event("stop");
	usleep(50000);
	event("gone");
	return 0;
}
"""


@pytest.fixture(scope="module")
def lifecycle():
    found = bl.built(ARCH) if sys.platform.startswith("linux") else None
    if found is None:
        tss._missing(REQUIRE_ENV, "the launch manager's set of these sources (build_lifecycle.py build --clone DIR)")
    return found


@pytest.fixture(scope="module")
def stand(tmp_path_factory):
    out = tmp_path_factory.mktemp("stand") / "stand"
    out.with_suffix(".c").write_text(STAND_C, encoding="ascii")
    subprocess.run([tss._gcc(), "-O2", "-Wall", "-Wextra", "-Werror", "-o", str(out), str(out.with_suffix(".c"))], check=True)
    return out


def stat(pid):
    """The state and the parent of a process, or None."""
    try:
        f = Path("/proc/%d/stat" % pid).read_text().rsplit(")", 1)[1].split()
    except (FileNotFoundError, ProcessLookupError):
        return None
    return f[0], int(f[1])


def below(pid):
    """Every process below pid, each with its name."""
    out, todo = {}, [pid]
    while todo:
        try:
            new = tso.kids(todo.pop())
        except (FileNotFoundError, ProcessLookupError):
            continue
        out.update(new)
        todo += new
    return out


class Feed:
    """The deploy directory with the launch manager's set, and score-start.sh run in a user and mount namespace with a
    private /tmp and /dev/shm. In it root has ranges of its own, as the Orin's user has them."""

    def __init__(self, scripts, lifecycle, programs):  # noqa: F811
        self.s, self.dir = scripts, scripts.set
        for src in [*lifecycle.iterdir(), SCORE / "orin.json"]:
            shutil.copy(src, self.dir)
        for name, src in programs.items():
            (self.dir / name).unlink(missing_ok=True)
            shutil.copy(src, self.dir / name)
        root = self.dir.parent
        (root / "subid").write_text("root:1:65535\n", encoding="ascii")
        self.log, self.p, self.seen = root / "log", None, set()
        self.holder = subprocess.Popen(
            ["unshare", "--map-root-user", "--map-auto", "-m", "sh", "-c",
             'mount --bind "$0" /etc/subuid && mount --bind "$0" /etc/subgid && mount --bind "$1" /srv && '
             "mount -t tmpfs tmpfs /tmp && mount -t tmpfs tmpfs /dev/shm && echo up && exec cat", str(root / "subid"), str(root)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        assert self.holder.stdout is not None and self.holder.stdout.readline() == b"up\n", "no user namespace with ranges"
        self.enter = ["nsenter", "-t", str(self.holder.pid), "-U", "-m", "--preserve-credentials", "--"]
        self.env = {k: v.replace(str(root), "/srv") for k, v in scripts.env.items()}
        self.env["FEED_SUPER"] = "lifecycle"

    def do(self, **words):
        for name, word in words.items():
            (self.dir / ("cl-%s.do" % name)).write_text(word, encoding="ascii")

    def start(self, log=None):
        with open(self.log, "wb") if log is None else os.fdopen(os.dup(log), "wb") as log:
            self.p = subprocess.Popen(self.enter + ["sh", "/srv/set/score-start.sh"], env=self.env, stdin=subprocess.DEVNULL,
                                      stdout=log, stderr=log)
        return self

    def text(self):
        return self.log.read_text(encoding="utf-8", errors="replace")

    def ours(self):
        return [ln for ln in self.text().splitlines() if ln.startswith("lc-super: ")]

    def events(self):
        f = self.dir / "events"
        return [tuple(ln.split()) for ln in f.read_text().splitlines()] if f.exists() else []

    def wait(self, good, what):
        """What `good` gives, once it gives something."""
        end = time.monotonic() + WAIT_S
        while True:
            self.seen |= set(below(self.p.pid)) if self.p.poll() is None else set()
            got = good()
            if got:
                return got
            assert time.monotonic() < end, "%s: %s\n%s" % (what, self.events(), self.text())
            time.sleep(0.01)

    def ready(self, name, times=1):
        """The pid of the times-th `name` that got ready."""
        return int(self.wait(lambda: [e[2] for e in self.events() if e[:2] == (name, "ready")][times - 1:], name + " is not ready")[0])

    def ended(self):
        """The exit code, once it has ended by itself; and nothing of it is left."""
        self.wait(lambda: self.p.poll() is not None, "still up")
        self.nothing_left()
        return self.p.returncode

    def nothing_left(self):
        end = time.monotonic() + WAIT_S
        while any(stat(pid) is not None for pid in self.seen):
            assert time.monotonic() < end, "left: %s" % {p: stat(p) for p in self.seen if stat(p)}
            time.sleep(0.01)
        assert not self.s.held()

    def files(self):
        """What stands in the private /tmp and /dev/shm."""
        return subprocess.run(self.enter + ["find", "/tmp", "/dev/shm", "-mindepth", "1"], capture_output=True, text=True,
                              check=True).stdout.split()

    def stop(self):
        self.wait(lambda: True, "")
        self.p.send_signal(signal.SIGTERM)
        return self.ended()

    def close(self):
        if self.p is not None and self.p.poll() is None:
            self.p.terminate()
            try:
                self.p.wait(30)
            except subprocess.TimeoutExpired:
                self.p.kill()
                self.p.wait()
        self.holder.stdin.close()
        self.holder.wait(WAIT_S)
        self.holder.stdout.close()


@pytest.fixture
def feed(scripts, lifecycle, stand):  # noqa: F811
    f = Feed(scripts, lifecycle, {"cl-gw": stand, "cl-feed": stand})
    try:
        yield f
    finally:
        f.close()


def test_the_feeder_starts_once_the_gateway_is_ready_and_stops_before_it(feed):
    feed.start()
    feed.ready("cl-feed")
    assert feed.s.held()
    assert feed.stop() == 0
    assert [e[:2] for e in feed.events()] == [(n, w) for n, ws in (("cl-gw", ("start", "ready")), ("cl-feed", ("start", "ready")),
                                              ("cl-feed", ("stop", "gone")), ("cl-gw", ("stop", "gone"))) for w in ws]
    assert feed.ours() == ["lc-super: feed: stopped", "lc-super: gw: stopped"]
    assert not [f for f in feed.files() if f.startswith("/tmp/sdv-lc-")]
    assert "192.0.2" not in feed.text(), "no address in the log"


@pytest.mark.parametrize("name", ["cl-gw", "cl-feed"])
@pytest.mark.parametrize("how, cause", [(signal.SIGSEGV, "signal 11"), (signal.SIGSTOP, None), (signal.SIGUSR1, None)],
                         ids=["crashed", "stopped", "spinning"])
def test_a_program_that_crashes_or_hangs_is_started_again(feed, name, how, cause):
    feed.start()
    feed.ready("cl-feed")
    old = feed.ready(name)
    os.kill(old, how)
    new = feed.ready(name, 2)
    assert new != old and stat(old) is None, "the old one is gone before the new one runs"
    if cause:
        assert "lc-super: %s: %s" % (name[3:], cause) in feed.ours()
    feed.wait(lambda: feed.events()[-1][1] == "ready", "not steady")
    assert feed.stop() == 0


@pytest.mark.parametrize("name", ["gw", "feed"])
@pytest.mark.parametrize("word, cause", [("never", "not ready when it was stopped"), ("early", "exit 3, before it was ready")])
def test_a_program_that_never_gets_ready_is_reported_and_all_of_it_ends_with_1(feed, name, word, cause):
    feed.do(**{name: word})
    feed.start()
    assert feed.ended() == 1
    ours = feed.ours()
    assert sum(ln.startswith("lc-super: %s: %s" % (name, cause)) for ln in ours) >= 2, feed.text()
    assert "lc-super: down: the launch manager has given up, and both programs are stopped" in ours
    assert ours[-1] == "lc-super: given up: nothing of the feed runs"
    assert not [e for e in feed.events() if e[:2] == ("cl-" + name, "ready")]
    assert name == "feed" or not [e for e in feed.events() if e[0] == "cl-feed"], "the feeder never starts without its gateway"
    assert not [f for f in feed.files() if f.startswith("/tmp/sdv-lc-")]


def test_a_program_that_crashes_each_time_spends_cl_super_s_budget_and_is_given_up(feed):
    feed.do(feed="crash")
    feed.start()
    assert feed.ended() == 1
    assert sum(e[:2] == ("cl-feed", "start") for e in feed.events()) == 10
    assert "lc-super: feed: 10 starts in 60000 ms are spent" in feed.ours()
    assert feed.ours()[-1] == "lc-super: given up: nothing of the feed runs"
    assert [e[1] for e in feed.events() if e[0] == "cl-gw"][-1] == "gone", "the gateway was stopped, not killed"


def test_a_program_that_ignores_the_stop_is_killed_and_the_stop_is_still_clean(feed):
    feed.do(feed="deaf")
    feed.start()
    feed.ready("cl-feed")
    assert feed.stop() == 0
    assert feed.ours() == ["lc-super: feed: stopped, by SIGKILL", "lc-super: gw: stopped"]


def test_a_program_gets_the_standard_descriptors_and_a_clean_environment_and_the_supervisor_holds_the_lock(feed):
    feed.start()
    pids = [feed.ready("cl-gw"), feed.ready("cl-feed")]
    assert not [e for e in feed.events() if e[1] == "dirty"]
    lock = os.stat(feed.s.lock)
    holds = {pid for pid in feed.seen | {feed.p.pid} if stat(pid) and any(
        os.path.samestat(os.stat(f), lock) for f in Path("/proc/%d/fd" % pid).iterdir() if f.exists())}
    assert holds and not holds & set(pids)
    assert "another feeder holds the lock" in feed.s.refused("feeder")
    assert feed.stop() == 0


@pytest.mark.parametrize("victim", ["lc-super up", "launch_manager", "lc-super run"])
def test_a_killed_supervisor_leaves_nothing_running(feed, victim):
    feed.start()
    old = feed.ready("cl-feed")
    feed.wait(lambda: len(feed.seen) >= 5, "the tree")
    if victim == "lc-super up":
        os.kill(feed.p.pid, signal.SIGKILL)
        assert feed.p.wait(WAIT_S) == -signal.SIGKILL
        feed.nothing_left()
        return
    pid = next(p for p in feed.seen if stat(p) and tso.kids(p) and (
        Path("/proc/%d/comm" % p).read_text() == "launch_manager\n" if victim == "launch_manager" else old in tso.kids(p)))
    os.kill(pid, signal.SIGKILL)
    if victim == "launch_manager":
        assert feed.ended() == 1
        assert feed.ours()[-1] == "lc-super: the launch manager ended with signal 9: nothing of the feed runs"
        return
    feed.ready("cl-feed", 2)
    assert stat(old) is None
    assert feed.stop() == 0


def test_the_next_start_removes_what_a_killed_one_left_and_nothing_else(feed):
    """Left alone: a link by that name and what it points to, another user's, one that a process holds, another mode or name."""
    def inside(script):
        return subprocess.run(feed.enter + ["sh", "-ec", script], check=True, capture_output=True, text=True).stdout.split()
    feed.start()
    feed.ready("cl-feed")
    os.kill(feed.p.pid, signal.SIGKILL)
    feed.p.wait(WAIT_S)
    feed.nothing_left()
    (left,) = inside("ls -d /tmp/sdv-lc-*")
    assert "192.0.2.1" in inside("tr '\\0' ' ' < %s/gw.cmd" % left), "what is at stake"
    inside("mkdir -m 700 /tmp/target /tmp/sdv-lc-empty /tmp/sdv-lc-other /tmp/sdv-lc-held; mkdir -m 755 /tmp/sdv-lc-mode; "
           "for d in target sdv-lc-other sdv-lc-held sdv-lc-mode; do echo x > /tmp/$d/gw.cmd; done; "
           "chown 7 /tmp/sdv-lc-other; ln -s /tmp/target /tmp/sdv-lc-link; "
           "rm -f %s/feed.starts; ln -s /tmp/target/gw.cmd %s/feed.starts" % (left, left))
    holder = subprocess.Popen(feed.enter + ["flock", "/tmp/sdv-lc-held", "sh", "-c", "echo held; exec cat"], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE)
    try:
        assert holder.stdout.readline() == b"held\n"
        feed.start()
        feed.ready("cl-feed", 2)
        now = set(inside("ls -d /tmp/sdv-lc-*"))
        kept = {"/tmp/sdv-lc-" + n for n in ("other", "held", "mode", "link")}
        assert left not in now and kept < now and len(now - kept) == 1, now
        assert feed.stop() == 0
        assert set(inside("ls -d /tmp/sdv-lc-*")) == kept
        assert len(inside("cat /tmp/target/gw.cmd /tmp/sdv-lc-other/gw.cmd /tmp/sdv-lc-held/gw.cmd /tmp/sdv-lc-mode/gw.cmd")) == 4
    finally:
        holder.stdin.close()
        holder.wait(WAIT_S)
        holder.stdout.close()


def test_a_log_whose_reader_stalls_changes_nothing_for_the_feed(feed):
    feed.do(gw="loud")
    r, w = os.pipe()
    try:
        feed.start(log=w)
        feed.ready("cl-feed")
        feed.wait(lambda: not select.select([], [w], [], 0)[1], "the pipe is not full")
        fill = os.open("/proc/self/fd/%d" % w, os.O_WRONLY | os.O_NONBLOCK)      # to the last byte
        with contextlib.suppress(BlockingIOError):
            while True:
                os.write(fill, b"x")
        os.close(fill)
        before = feed.events()
        time.sleep(3 * CONF["defaults"]["component_properties"]["application_profile"]["alive_supervision"]["reporting_cycle_ms"] / 1000 + 3)
        assert feed.events() == before, "neither one was started again"
        os.kill(feed.ready("cl-feed"), signal.SIGKILL)
        feed.ready("cl-feed", 2)
        assert feed.stop() == 0
    finally:
        os.close(r)
        os.close(w)


@pytest.mark.parametrize("args, why", [
    (["up"], None), (["up", "--child", "gw", "--", "/bin/true", ";"], "gw and feed"), (["run", "gw"], "not started by the launch manager"),
    (["down"], "not started by the launch manager"), (["other"], "usage"), ([], "usage"),
    (["up", "--child", "gw", "--heartbeat", "100", "--", "/bin/true", ";", "--child", "feed", "--", "/bin/true", ";"], "no heartbeat"),
    (["up", "--child", "gw", "--", "/bin/true", ";", "--child", "two", "--", "/bin/true", ";"], "gw and feed")])
def test_lc_super_refuses_what_is_not_its_command_line(lifecycle, tmp_path, args, why):
    r = subprocess.run([str(lifecycle / "lc-super"), *args], cwd=str(tmp_path), capture_output=True, text=True, timeout=WAIT_S)
    assert r.returncode in (1, 2) and r.stderr and (why is None or why in r.stderr), r.stderr
    assert "/bin/true" not in r.stderr


# ============================================================ the back-off, on a clock that jumps

STUBS_H = """extern "C" {
void *score_lcm_alive_initialize(const char *);
void score_lcm_alive_report_alive(void *);
int score_mw_lifecycle_report_running(void);
}
"""
STUBS_CPP = """#include "score/mw/lifecycle/alive.h"
void *score_lcm_alive_initialize(const char *) { static int x; return &x; }
void score_lcm_alive_report_alive(void *) {}
int score_mw_lifecycle_report_running(void) { return 0; }
"""
# The process held for LATE_MS just before its reading number LATE_AT of CLOCK_MONOTONIC, as a stopped one sees it.
LATE_C = r"""#define _GNU_SOURCE
#include <stdlib.h>
#include <sys/syscall.h>
#include <time.h>
#include <unistd.h>
int clock_gettime(clockid_t id, struct timespec *ts)
{
	static int calls;
	static long late_ms;
	int r = (int)syscall(SYS_clock_gettime, id, ts);

	if (id == CLOCK_MONOTONIC && r == 0) {
		if (++calls == atoi(getenv("LATE_AT")))
			late_ms = atol(getenv("LATE_MS"));
		ts->tv_nsec += late_ms % 1000 * 1000000L;
		ts->tv_sec += late_ms / 1000 + ts->tv_nsec / 1000000000L;
		ts->tv_nsec %= 1000000000L;
	}
	return r;
}
"""
# A parent of the launch manager's name in a run directory where gw was started once already, so that this start waits.
PARENT_PY = """import os, struct, subprocess, sys, time
open("/proc/self/comm", "w").write("launch_manager")
with open("gw.starts", "wb") as f:
    f.write(struct.pack("=Q", time.monotonic_ns() // 1000000))
with open("gw.cmd", "wb") as f:
    f.write(b"/bin/sh\\0-c\\0echo sh: ready; exec sleep 60\\0")
p = subprocess.Popen([sys.argv[1], "run", "gw"], env=dict(os.environ, LD_PRELOAD=sys.argv[2]), stdout=subprocess.PIPE)
print(p.pid, flush=True)
sys.stdout.write(p.stdout.readline().decode())
sys.stdout.flush()
p.terminate()
sys.exit(p.wait())
"""


@pytest.fixture(scope="module")
def lc_alone(tmp_path_factory):
    if not sys.platform.startswith("linux") or not shutil.which("g++") or not shutil.which("gcc"):
        pytest.skip("needs gcc and g++ on Linux")
    d = tmp_path_factory.mktemp("lc-alone")
    (d / "score/mw/lifecycle").mkdir(parents=True)
    for name in ("alive.h", "report_running.h"):
        (d / "score/mw/lifecycle" / name).write_text("#pragma once\n" + STUBS_H, encoding="ascii")
    (d / "stubs.cpp").write_text(STUBS_CPP, encoding="ascii")
    (d / "late.c").write_text(LATE_C, encoding="ascii")
    (d / "parent.py").write_text(PARENT_PY, encoding="ascii")
    for cmd in (["gcc", "-O2", "-shared", "-fPIC", "-o", "late.so", "late.c"],
                ["gcc", "-std=c99", "-O2", "-c", "-I", str(CLUSTER), "-o", "cl_super.o", str(CLUSTER / "cl_super.c")],
                ["g++", "-std=c++17", "-O2", "-I", ".", "-I", str(CLUSTER), "-o", "lc-super", str(SCORE / "lc_super.cpp"), "stubs.cpp",
                 "cl_super.o"]):
        r = subprocess.run(cmd, cwd=str(d), capture_output=True, text=True, timeout=300)
        assert r.returncode == 0, r.stderr
    return d


@pytest.mark.parametrize("late_at", range(1, 9))
def test_a_hold_at_any_reading_of_the_clock_leaves_the_back_off_with_an_end(lc_alone, tmp_path, late_at):
    """The first readings are the back-off's: one that comes after its end must not make the wait an endless one."""
    p = subprocess.Popen([sys.executable, "-B", str(lc_alone / "parent.py"), str(lc_alone / "lc-super"), str(lc_alone / "late.so")],
                         cwd=str(tmp_path), env=dict(os.environ, LATE_AT=str(late_at), LATE_MS="600"),
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True)
    try:
        out, err = p.communicate(timeout=15)
    except subprocess.TimeoutExpired:
        os.killpg(p.pid, signal.SIGKILL)
        p.communicate()
        pytest.fail("the program was not started")
    assert out.splitlines()[1:] == ["sh: ready"] and p.returncode == 0, (out, err)


# ============================================================ the whole chain

def test_the_chain_under_the_launch_manager_sends_feed_py_s_bytes_and_survives_each_program(  # noqa: F811
        scripts, lifecycle, binaries, cl_feed, driver, broker):  # noqa: F811
    wire, ref, bind = tso.Wire(), tso.Wire(), tss.loopback()
    f = Feed(scripts, lifecycle, {"cl-gw": binaries / "cl-gw", "cl-feed": cl_feed / "cl-feed",
                                  "libcl_score.so": binaries / "libcl_score.so"})
    f.env.update(FEED_BIND=bind, FEED_TO=wire.addr)
    start = f.dir / "score-start.sh"            # with this test's ports put in
    text = start.read_text(encoding="ascii")
    for old, new in (('--to "$FEED_TO"', '--to "$FEED_TO" --port %d' % wire.port),
                     ("${token:+", "--databroker %s ${token:+" % broker.target)):
        assert text.count(old) == 1
        text = text.replace(old, new)
    start.write_text(text, encoding="ascii")

    def pids():
        return {name: pid for pid, name in below(f.p.pid).items() if name.startswith("cl-")}
    try:
        f.start()
        got, port = wire.next(tso.whole, f.text)
        first = pids()
        assert set(first) == {"cl-gw", "cl-feed"}
        py = subprocess.Popen([driver[0], "-I", "-B", str(CLUSTER / "feed.py"), "broker", "--feed", "v2", "--bind", "127.0.0.1",
                               "--to", ref.addr, "--port", str(ref.port), "--databroker", broker.target], stderr=subprocess.DEVNULL)
        try:
            want, _port = ref.next(tso.whole, lambda: "from feed.py")
        finally:
            py.terminate()
            py.wait(WAIT_S)
        assert tso.masked(got) == tso.masked(want)

        wire.next(lambda data, _p: int.from_bytes(data[8:16], "little") > 10, f.text)
        os.kill(first["cl-feed"], signal.SIGKILL)
        wire.next(lambda data, _p: int.from_bytes(data[8:16], "little") <= 10, f.text)
        os.kill(pids()["cl-gw"], signal.SIGKILL)
        wire.next(lambda data, p: p != port and tso.whole(data, p), f.text)
        assert not set(pids().values()) & set(first.values())
        assert f.stop() == 0
        assert bind not in f.text() and wire.addr not in f.text()
    finally:
        f.close()
        wire.s.close()
        ref.s.close()
