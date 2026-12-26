"""qnx-cluster --source score (sdv/cluster/cl_app.c over sdv/score): the cluster's feed over S-CORE inside a host. The
specification is in the project's design notes, not in this tree.

What is tested, and how, always cl_app.c behind tests/test_sdv_cluster_show.py's fake display, whose log here also holds a
number made from each posted frame's pixels:

- With a stand-in library written here (cl_score.h's reader, no S-CORE; its log lines go between the frames'): what each take
  is given and when; the drain's bound, its stop and its clock; a take that fails; a take that blocks past the stale bound; a
  library, a function, a configuration or an instance that is missing, an abort or a hang at the start, and the exit under
  cl-super; the
  backup source, the heartbeat and the clock beside it; every refusal on the command line.
- With the binaries build_score.py made (skipped without them, failed under SDV_SCORE_REQUIRED=1), in a box of
  tests/test_sdv_score.py: UDP -> cl-gw in -> the program, its dumps against v1's goldens and v2's one shot, and the same by
  --source feed; cl-gw killed and started again; the program stopped past the stale bound.

A wait ends on what is awaited. What is slept is a block under test, a design value past CL_STALE_MS.

What these tests do NOT show: the cluster on QNX or on a board: no Screen call and no qcc build is made here; any timing;
any safety property. Every value is simulated.
"""
from __future__ import annotations

import os
import re
import shutil
import signal
import socket
import subprocess
import threading
import time
from pathlib import Path

import pytest
import test_sdv_cluster_show as sh
import test_sdv_score as ts
from test_sdv_cluster_show import BACKUP, CLUSTER, NO_DATA, PRIMARY, V2, V2_ARGS, WAIT_S, cb, cf
from test_sdv_score import PI4, PI4_SPEC, SCORE, fd

# Fixtures of the other file, used here by name.
binaries, box, probe = ts.binaries, ts.box, ts.probe

SMALL = ("--size", "320x120")       # v1, quickly drawn
DRAIN_MAX = 64                      # cl_app.h's CL_APP_DRAIN_MAX
PROVE_MS = cf.PROVE_MS              # a new run's datagrams are held back this long
BLOCK_S = 1.5                       # past CL_STALE_MS

# The reader of cl_score.h with no S-CORE. PLAN is one letter a take, TAIL the letters repeated after it: d a datagram (DATA's
# bytes with the next seq), b the same after the clock has gone on by a millisecond, T the same after a SIGTERM to itself, . none,
# e an error, H never to return, A an abort as S-CORE's own.
# While the file HOLD is there, the next take removes it, blocks for HOLD_MS, hands out one datagram, and there is
# none after it. A take is a line in LOG: `take LETTER NOW END`, NOW what it was given and END its own clock at its end, in ns.
STUB_C = r"""
#define _POSIX_C_SOURCE 200809L
#include <inttypes.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#include "cl_score.h"

#define HOLD_MS 700

struct cl_score_rx { size_t n; uint64_t seq; int over; };
static struct cl_score_rx one;

static uint64_t now(void)
{
	struct timespec ts;

	clock_gettime(CLOCK_MONOTONIC, &ts);
	return (uint64_t)ts.tv_sec * 1000000000u + (uint64_t)ts.tv_nsec;
}

static void say(const char *text)
{
	FILE *f = fopen(getenv("LOG"), "a");

	if (!f)
		abort();
	fputs(text, f);
	fclose(f);
}

int cl_score_init(const char *config)
{
	if (strcmp(config, "abort") == 0)
		abort();
	while (strcmp(config, "hang") == 0)
		pause();
	return strcmp(config, "refused") ? 0 : -1;
}

#ifndef NO_RX_OPEN
cl_score_rx *cl_score_rx_open(const char *instance)
{
	return strcmp(instance, getenv("INSTANCE") ? getenv("INSTANCE") : "sdv/cluster/pi4") ? NULL : &one;
}
#endif

static int datagram(cl_score_rx *rx, unsigned char *buf, size_t size, size_t *len)
{
	FILE *f = fopen(getenv("DATA"), "rb");
	int i;

	if (!f)
		abort();
	*len = fread(buf, 1, size, f);
	fclose(f);
	rx->seq++;
	for (i = 0; i < 8; i++)
		buf[8 + i] = (unsigned char)(rx->seq >> 8 * i);
	return 1;
}

int cl_score_take(cl_score_rx *rx, uint64_t now_ns, unsigned char *buf, size_t size, size_t *len)
{
	const struct timespec hold = { 0, HOLD_MS * 1000000 };
	const char *plan = getenv("PLAN"), *tail = getenv("TAIL");
	char what, line[100];
	uint64_t from = now();
	int r;

	if (rx->n < strlen(plan))
		what = plan[rx->n];
	else
		what = tail[(rx->n - strlen(plan)) % strlen(tail)];
	rx->n++;
	if (rx->over)
		what = '.';
	if (getenv("HOLD") && unlink(getenv("HOLD")) == 0) {
		nanosleep(&hold, NULL);
		rx->over = 1;
		what = 'h';
	}
	while (what == 'H')
		pause();
	while (what == 'b' && now() < from + 1000000)
		;
	if (what == 'T')
		raise(SIGTERM);
	if (what == 'A')
		abort();
	r = what == '.' ? 0 : what == 'e' ? -1 : datagram(rx, buf, size, len);
	snprintf(line, sizeof line, "take %c %" PRIu64 " %" PRIu64 "\n", what, now_ns, now());
	say(line);
	return r;
}

void cl_score_rx_counts(const cl_score_rx *rx, uint64_t *late, uint64_t *bad)
{
	*late = rx == &one ? 5 : 0;
	*bad = 7;
}

void cl_score_rx_close(cl_score_rx *rx)
{
	say(rx == &one ? "rx_close\n" : "rx_close of another\n");
}
"""


def _app_c():
    """tests/test_sdv_cluster_show.py's program with the loader in its platform and the frame's number in its post line."""
    text = sh.APP_C
    for old, new in (('#include "cl_show.h"\n', '''#include "cl_show.h"

static unsigned long number(const cl_canvas *c)
{
	size_t i, n = (size_t)c->stride * (size_t)c->height;
	uint32_t h = 2166136261u;

	for (i = 0; i < n; i++)
		h = (h ^ c->pixels[i]) * 16777619u;
	return h;
}
'''),
                     (r'fprintf(logf, "post %ld\n", n);', r'fprintf(logf, "post %ld %08lx\n", n, number(&canvas));'),
                     ("\tp.r2 = &ops;\n", '\tp.r2 = &ops;\n\tp.score_open = getenv("NOT_BUILT_IN") ? NULL : cl_load_open;\n')):
        assert text.count(old) == 1, old
        text = text.replace(old, new)
    return text


@pytest.fixture(scope="module")
def app(tmp_path_factory):
    return sh.build(sh._gcc(), tmp_path_factory.mktemp("scoreapp"), "app", _app_c(), "-O2", "-Wl,--wrap=clock_gettime",
                    str(SCORE / "cl_load.c"), "-ldl")


def _stub(d, name, *more):
    (d / "stub.c").write_text(STUB_C, encoding="ascii")
    subprocess.run([sh._gcc(), *ts.CFLAGS, "-shared", "-fPIC", "-I", str(SCORE), "-o", str(d / name), str(d / "stub.c"), *more],
                   check=True)
    return d / name


@pytest.fixture(scope="module")
def stub(tmp_path_factory):
    return _stub(tmp_path_factory.mktemp("stub"), "lib.so")


live = sh.live      # its App starts this file's program


def score_args(lib, config="conf"):
    return ("--source", "score", "--score-lib", str(lib), "--score-config", str(config))


@pytest.fixture
def stand(live, stub, tmp_path):
    """Start the program on the stand-in library with its PLAN and TAIL."""
    (tmp_path / "data").write_bytes(cf.encode2(1, 0, **V2))

    def start(*args, plan="", tail=".", env=None, **kw):
        more = dict(PLAN=plan, TAIL=tail, DATA=str(tmp_path / "data"), HOLD=str(tmp_path / "hold"), **(env or {}))
        return live.start(*score_args(stub), *args, env=more, **kw)
    return start


def words(a):
    """The log without the v2 modes: ('take', letter, now, end), ('post', n, pixels), ('open',), ('rx_close',)."""
    return [tuple(ln.split(" ")) for ln in a.logged() if not ln.startswith("mode ")]


def counts(out):
    """The counts line as a dictionary, and its names in order."""
    (line,) = [ln for ln in out.splitlines() if ln.startswith("qnx-cluster: accepted ")]
    f = line[len("qnx-cluster: "):].replace("dropped ", "").split(" ")
    return {k: int(v) for k, v in zip(f[::2], f[1::2])}, f[::2]


TAKE_FAILED = "qnx-cluster: --source score: a take failed: counted as an error, and tried again"


def shown(a):
    """How many of the datagrams handed out are taken: all but those of the run's first moment (cl_step.h's CL_PROVE_MS)."""
    at = [int(w[2]) // 1_000_000 for w in words(a) if w[0] == "take" and w[1] == "d"]
    return sum(t - at[0] >= PROVE_MS for t in at)


# ============================================================ the drain, with the stand-in

def test_a_pass_takes_at_most_the_bound_and_the_frames_go_on_under_a_reader_that_is_never_empty(stand):
    a = stand(*SMALL, tail="d")
    a.wait(lambda: a.posts() >= 10, "frames under a reader that is never empty")
    log = words(a)
    assert [w[0] for w in log[:DRAIN_MAX + 2]] == ["open"] + ["take"] * DRAIN_MAX + ["post"]
    rc, out, err = a.stop()
    assert (rc, err) == (0, "")
    assert counts(out)[0]["accepted"] == shown(a) > DRAIN_MAX, "each datagram that was handed out reaches the step"


def test_no_take_follows_the_stop(stand):
    a = stand(*SMALL, plan="dddT", tail="d")
    assert a.p.wait(timeout=WAIT_S) == 0
    log = words(a)
    assert [w[1] for w in log if w[0] == "take"] == list("dddT") and log[-1] == ("rx_close",)


def test_the_clock_is_read_before_each_take(stand):
    """A block inside a pass: each take's time is no earlier than the end of the take before it, in the clock's us."""
    a = stand(*SMALL, plan="b" * 20)
    a.wait(lambda: a.posts() >= 1, "the first frame")
    takes = [w for w in words(a) if w[0] == "take"][:20]
    a.stop()
    assert [w[1] for w in takes] == ["b"] * 20
    times = [(int(now) // 1000, int(end) // 1000) for _take, _b, now, end in takes]
    assert all(at >= before for (_at, before), (at, _end) in zip(times, times[1:])), times
    assert all(at <= end for at, end in times)


def test_a_take_that_fails_ends_the_pass_is_counted_and_the_next_one_tries_again(stand):
    a = stand(*SMALL, plan="edeed", tail=".")
    a.wait(lambda: sum(w[0] == "take" for w in words(a)) > 5, "the plan")
    rc, out, err = a.stop()
    assert rc == 0 and err == TAKE_FAILED + "\n", "one line for all of them"
    log = words(a)
    assert [w[0] for w in log[:4]] == ["open", "take", "post", "take"] and log[1][1] == "e", "not again in the same pass"
    c, names = counts(out)
    assert (c["accepted"], c["late"], c["bad"], c["errors"]) == (shown(a), 5, 7, 3)
    assert names[-4:] == ["order", "late", "bad", "errors"]


def test_the_backup_source_goes_on_beside_a_reader_that_is_refused_at_every_look(stand, live):
    """A subscription that S-CORE refuses is a failed take at each look: the cluster draws what comes straight from the network."""
    a = stand(*V2_ARGS, tail="e")
    live.send(a.backup_port, lambda n: cb.encode(n, 0, 0, 15000, 2))
    a.shows("the backup beside a refused reader", source=BACKUP)
    rc, out, err = a.stop()
    assert (rc, err) == (0, TAKE_FAILED + "\n") and counts(out)[0]["errors"] >= 2


def test_a_datagram_handed_out_after_a_block_past_the_stale_bound_is_drawn_stale(stand, tmp_path):
    """The take itself blocks, as a program stopped between its clock and its take does: the datagram has the time before it."""
    silent = stand(*SMALL)
    silent.wait(lambda: silent.posts() >= 1, "NO DATA's frame")
    silent.stop()
    never = words(silent)[2][2]
    silent.log.unlink()             # one log for every program of a test
    a = stand(*SMALL, tail="d.")
    a.wait(lambda: a.posts() >= 5, "frames with values")
    (tmp_path / "hold").touch()

    def held():
        return [i for i, w in enumerate(words(a)) if w[:2] == ("take", "h")]
    a.wait(lambda: held() and any(w[0] == "post" for w in words(a)[held()[0]:]), "the frame after the block")
    log = words(a)
    posts = [w for w in log if w[0] == "post"]
    after = next(w for w in log[held()[0]:] if w[0] == "post")
    a.wait(lambda: a.posts() > int(after[1]) + 30, "it stays so")
    a.stop()
    assert posts[3][2] != never, "values were drawn before"
    assert {w[2] for w in words(a) if w[0] == "post" and int(w[1]) >= int(after[1])} == {never}


@pytest.mark.parametrize("args", [SMALL, V2_ARGS], ids=["v1", "v2"])
def test_the_feed_s_port_is_not_opened(stand, monkeypatch, args):
    """The test holds the port --source feed would bind from before the start."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as feed:
        feed.bind(("127.0.0.1", 0))
        monkeypatch.setattr(sh, "free_ports", lambda n: (feed.getsockname()[1], 0))
        a = stand(*args, tail="d.")
        a.wait(lambda: a.posts() >= 5, "it runs beside another owner of the port")
        if args == V2_ARGS:
            a.shows("S-CORE's datagrams", source=PRIMARY)
        rc, out, err = a.stop()
    assert (rc, err) == (0, "") and counts(out)[0]["accepted"] >= 1


def test_the_backup_source_the_heartbeat_and_the_clock_are_the_feed_s(stand, live):
    r, w = os.pipe()
    a = stand(*V2_ARGS, "--clock", "--heartbeat", env={"CLOCK": "754"}, fd3=w)
    os.close(w)
    live.send(a.backup_port, lambda n: cb.encode(n, 0, 0, 15000, 2))
    a.shows("the backup beside a silent reader", source=BACKUP, clock=754)
    rc, out, err = a.stop()
    assert (rc, err) == (0, "") and re.search(r"(?m)^qnx-cluster: backup accepted [1-9]", out)
    assert sh._beats(r) == a.posts()


# ============================================================ what cannot start

ABORTED = "qnx-cluster: --score-config: S-CORE cannot start on it"
HUNG = "qnx-cluster: --source score: S-CORE does not start in time"


@pytest.mark.parametrize("config, env, line", [
    ("refused", {}, "cl_load: cl_score_init refused the configuration"),
    ("conf", {"INSTANCE": "sdv/cluster/orin"}, "cl_load: the configuration does not name the instance"),
    ("abort", {}, ABORTED),
    ("hang", {}, HUNG)])
def test_a_reader_that_cannot_be_opened_is_one_line_and_exit_1(app, stub, tmp_path, config, env, line):
    _one_line(app, score_args(stub, config), tmp_path, line, **env)


def _one_line(app, args, tmp_path, line, **env):
    cp = subprocess.run([str(app), *args, *SMALL], capture_output=True, text=True, timeout=WAIT_S,
                        env=dict(os.environ, LOG=str(tmp_path / "log"), **env))
    assert (cp.returncode, cp.stdout) == (1, "") and cp.stderr.count("\n") == 1
    assert line in cp.stderr and "post" not in (tmp_path / "log").read_text(encoding="ascii")


def test_a_first_take_that_hangs_is_one_line_and_exit_1_before_any_frame(stand):
    a = stand(*SMALL, plan="H")
    assert a.p.wait(timeout=WAIT_S) == 1
    assert a.err.read_text(encoding="ascii") == HUNG + "\n" and a.logged() == ["open"]


def test_an_abort_in_the_first_pass_is_the_line_and_exit_1_and_a_later_one_the_signal(stand):
    """S-CORE judges some of the configuration only when it meets the provider, which is in a take."""
    a = stand(*SMALL, plan="A")
    assert a.p.wait(timeout=WAIT_S) == 1
    assert a.err.read_text(encoding="ascii") == ABORTED + "\n"
    a = stand(*SMALL, plan=".A")
    assert a.p.wait(timeout=WAIT_S) == -signal.SIGABRT and a.err.read_text(encoding="ascii") == ""


def test_a_library_that_is_missing_or_lacks_a_function_is_one_line_and_exit_1(app, tmp_path):
    _one_line(app, score_args(tmp_path / "no.so"), tmp_path, "cl_load: ")
    _one_line(app, score_args(_stub(tmp_path, "less.so", "-DNO_RX_OPEN")), tmp_path, "cl_load: a function of cl_score.h is missing")


def test_starts_that_hang_spend_cl_super_s_budget_so_the_next_choice_starts():
    """By the design values: the last start a window allows ends, and its back-off too, before the window does."""
    bound = re.search(r"(?m)^#define CL_APP_SCORE_START_S (\d+)$", (CLUSTER / "cl_app.h").read_text(encoding="ascii"))
    design = re.search(r"cl_super_design = \{ \{ (\d+), (\d+), (\d+) \}, (\d+), (\d+), (\d+), (\d+) \};",
                       (CLUSTER / "cl_super.c").read_text(encoding="ascii"))
    assert bound and design
    first, second, then, starts, window, _term, grace = map(int, design.groups())
    hang = 1000 * int(bound.group(1))
    opening = 1000          # a design allowance for what comes before S-CORE in each start: the program and the display
    assert starts * (opening + hang) + first + second + (starts - 2) * then < window
    assert opening + hang < grace, "the program's own line and exit come before cl-super's SIGTERM"


def test_cl_super_gives_up_on_a_program_whose_library_is_missing(app, tmp_path):
    """Exit 1 of cl-super is what a start line's next choice, --source feed, waits for."""
    cp = subprocess.run([sh._gcc(), *sh.CFLAGS, "-O2", "-o", str(tmp_path / "cl-super"), str(CLUSTER / "cl_super.c"),
                         str(CLUSTER / "cl_super_main.c")], capture_output=True, text=True, timeout=600)
    assert cp.returncode == 0, cp.stderr
    cp = subprocess.run([str(tmp_path / "cl-super"), "--child", "cluster", "--heartbeat", "1000", "--", str(app), *SMALL,
                         "--heartbeat", *score_args(tmp_path / "no.so"), ";"], capture_output=True, text=True, timeout=WAIT_S,
                        env=dict(os.environ, LOG=str(tmp_path / "log")))
    ends = [ln for ln in cp.stderr.splitlines() if ln.startswith("cl-super: ")]
    assert cp.returncode == 1 and all(ln.startswith("cl-super: cluster: exit 1; ") for ln in ends), cp.stderr
    assert ends[-1].endswith(" are spent")


# ============================================================ the command line

GIVEN = score_args("/nowhere/lib.so")


@pytest.mark.parametrize("args, why", [
    (("--source", "scores"), "--source: not feed, link or score"),
    (GIVEN[:2], "needs --score-lib and --score-config"),
    (GIVEN[:4], "needs --score-lib and --score-config"),
    (GIVEN[:2] + GIVEN[4:], "needs --score-lib and --score-config"),
    (GIVEN[2:4], "with --source score only"),
    (GIVEN[4:], "with --source score only"),
    (("--source", "feed") + GIVEN[2:], "with --source score only"),
    (("--source", "link") + GIVEN[2:4], "with --source score only"),
    (GIVEN + ("--render-state", "x", "--dump", "y"), "does not take --render-state or --pattern"),
    (GIVEN + ("--pattern",), "does not take --render-state or --pattern"),
    (GIVEN + ("--link", "udp"), "--source link only"),
    (GIVEN + ("--bind", "127.0.0.1"), "--source link only"),
    (GIVEN + ("--budget-check", "all"), "--budget-check takes"),
    (("--budget-check", "all") + GIVEN[2:], "with --source score only"),
    (GIVEN + GIVEN[2:4], "--score-lib is given twice"),
    (GIVEN[:-1], "--score-config needs a value")])
def test_a_refusal_exits_2_opens_nothing_and_prints_no_value(app, tmp_path, args, why):
    _refused(app, tmp_path, args, why)


def _refused(app, tmp_path, args, why, **env):
    cp = subprocess.run([str(app), *args], capture_output=True, text=True, timeout=WAIT_S,
                        env=dict(os.environ, LOG=str(tmp_path / "log"), **env))
    assert (cp.returncode, cp.stdout) == (2, "") and why in cp.stderr and cp.stderr.count("\n") == 1
    assert "nowhere" not in cp.stderr and (tmp_path / "log").read_text(encoding="ascii") == ""


def test_a_back_end_without_the_loader_refuses_the_source(app, tmp_path):
    _refused(app, tmp_path, GIVEN, "--source score is not built in", NOT_BUILT_IN="1")


def test_both_back_ends_hand_over_the_loader_and_the_portable_half_names_no_function_of_it():
    for name in ("qnx_cluster.c", "cluster_pc.c"):
        assert (CLUSTER / name).read_text(encoding="ascii").count("\tp.score_open = cl_load_open;\n") == 1, name
    code = re.sub(r"/\*.*?\*/", " ", (CLUSTER / "cl_app.c").read_text(encoding="ascii"), flags=re.S)
    assert not re.search(r"\b(cl_load_open|cl_score_\w+|dl(open|sym))\s*\(", code), "a build without the loader still links"
    header = (CLUSTER / "cl_app.h").read_text(encoding="ascii")
    assert '#define CL_APP_SCORE_INSTANCE "%s"\n' % PI4_SPEC in header


# ============================================================ UDP -> cl-gw in -> the program, with S-CORE

class Boxed(sh.App):
    """The program in the box, by --source score or feed, with the ways of the fake display's App."""

    def __init__(self, box, app, *args, source="score"):
        shutil.copy(app, box.dir / "app")
        self.port, self.backup_port = sh.free_ports(2)
        n = box.n + 1
        self.log = box.dir / ("log%d" % n)
        way = score_args(box.bin / "libcl_score.so", PI4) if source == "score" else ("--source", source)
        self.proc = box.start("app", "env", "LOG=/srv/log%d" % n, "PORT=%d" % self.port, "BACKUP_PORT=%d" % self.backup_port,
                              "/srv/app", *way, *args)
        self.p, self.out, self.err = self.proc.p, self.proc.out, self.proc.err
        self.proc.wait_line("qnx-cluster: ready")

    def dump(self, to):
        n = len(self.proc.lines("qnx-cluster: dump written"))
        self.p.send_signal(signal.SIGUSR1)
        self.proc.wait_line("qnx-cluster: dump written", after=n, timeout=WAIT_S)
        return ts.bs.sha256(to)


class Feed:
    """The feed to a UDP port, a tick every 100 ms, of what `values` holds then (None: silence)."""

    def __init__(self, addr, port, values=None, encode=cf.encode):
        self.values, self.encode, self.seq = values, encode, 0
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.to, self.off = (addr, port), threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        while not self.off.wait(fd.TICK_MS / 1000):
            values = self.values
            if values is not None:
                self.seq += 1
                self.sock.sendto(self.encode(self.seq, time.monotonic_ns(), **values), self.to)

    def end(self):
        self.off.set()
        self.thread.join(WAIT_S)
        self.sock.close()


@pytest.fixture
def hop(box, app):
    """hop(args, values, encode): cl-gw in, the program on it, and a feed to the gateway."""
    feeds = []

    def start(*args, values=None, encode=cf.encode2, source="score"):
        a = Boxed(box, app, *args, source=source)
        if source == "feed":
            addr, port = "127.0.0.1", a.port
        else:
            addr = ts.loopback()
            port = ts.free_port(addr)
            a.again = lambda: box.gw("in", PI4_SPEC, PI4, "--bind", addr, "--port", port)
            a.gw = a.again()
        feeds.append(Feed(addr, port, values, encode))
        return a, feeds[-1]
    yield start
    for f in feeds:
        f.end()


def _until(dump, want, what):
    end = time.monotonic() + WAIT_S
    while dump() != want:
        assert time.monotonic() < end, "%s is not drawn" % what


@pytest.mark.parametrize("source", ["score", "feed"])
def test_v1_s_dumps_are_the_goldens_by_either_source(box, hop, source):
    text = ts.PLAY.read_text(encoding="ascii")
    tags, states = re.findall(r"(?m)^# golden: (\S+)$", text), fd.parse_play(text)[1:]
    golden = {m.group(2): m.group(1) for m in re.finditer(r"(?m)^(\w{64})  ([a-z-]+)-1920x1080\.ppm$",
                                                          ts.MANIFEST.read_text(encoding="ascii"))}
    a, feed = hop("--size", "1920x1080", "--dump", "/srv/dump.ppm", encode=cf.encode, source=source)

    def dump():
        return a.dump(box.dir / "dump.ppm")
    assert dump() == golden["no-data"], "before the feed"
    for name, st in zip(tags, states):
        feed.values = st.values
        _until(dump, golden[name], name)
    feed.values = None
    _until(dump, golden["no-data"], "the feed's end")
    rc, out, _err = a.stop()
    c, names = counts(out)
    assert rc == 0 and c["accepted"] >= len(tags) and c["order"] == 0
    assert ("errors" in names) == (source == "score") and c.get("errors", 0) == c.get("bad", 0) == 0


@pytest.mark.parametrize("source", ["score", "feed"])
def test_v2_s_dump_is_the_one_shot_s_by_either_source(app, box, hop, tmp_path, source):
    values = dict(V2, a_x=0.0, a_y=0.0)     # the trail, which a one shot has not, stays on one point
    (tmp_path / "one").write_bytes(cf.encode2(1, 0, **values))
    subprocess.run([str(app), "--render-state", str(tmp_path / "one"), "--dump", str(tmp_path / "shot.ppm"), "--renderer", "v2"],
                   check=True, timeout=WAIT_S, env=dict(os.environ, LOG=str(tmp_path / "log")))
    a, _feed = hop(*V2_ARGS, "--dump", "/srv/dump.ppm", values=values, source=source)
    a.shows("the feed", source=PRIMARY)
    _until(lambda: a.dump(box.dir / "dump.ppm"), ts.bs.sha256(tmp_path / "shot.ppm"), "the one shot")
    assert a.stop()[0] == 0


def test_the_gateway_killed_is_no_data_and_started_again_the_values(hop):
    a, _feed = hop(*V2_ARGS, values=V2)
    a.shows("the feed", source=PRIMARY)
    a.gw.end(signal.SIGKILL)
    a.shows("the gateway is dead", source=NO_DATA)
    a.again()
    a.shows("the gateway is back", source=PRIMARY)
    rc, out, _err = a.stop()
    assert rc == 0 and counts(out)[0]["accepted"] >= 2


def test_s_core_s_own_refusal_of_a_configuration_is_exit_1_and_the_line(box, app):
    shutil.copy(app, box.dir / "app")
    (box.dir / "bad.json").write_text("{}", encoding="ascii")
    p = box.start("app", "env", "LOG=/srv/log", "/srv/app", *score_args(box.bin / "libcl_score.so", "/srv/bad.json"), *SMALL)
    assert p.p.wait(timeout=WAIT_S) == 1
    assert ABORTED in p.err.read_text(encoding="utf-8") and "post" not in (box.dir / "log").read_text(encoding="ascii")


def test_a_configuration_with_other_numbers_is_one_line_and_exit_1_and_the_feed_s_own_socket_takes_over(box, app, hop):
    """What cl-super's budget and a start line's next choice need: an exit with 1, at every start, not a death by a signal."""
    shutil.copy(app, box.dir / "app")
    text = PI4.read_text(encoding="ascii")
    assert text.count('"eventId": 1') == 1
    (box.dir / "unfit.json").write_text(text.replace('"eventId": 1', '"eventId": 2'), encoding="ascii")
    provider = box.send(PI4_SPEC, PI4)
    p = box.start("app", "env", "LOG=/srv/log", "/srv/app", *score_args(box.bin / "libcl_score.so", "/srv/unfit.json"), *SMALL)
    assert p.p.wait(timeout=WAIT_S) == 1
    assert "cl_load: cl_score_init refused the configuration" in p.err.read_text(encoding="utf-8")
    assert provider.p.poll() is None
    a, _feed = hop(*V2_ARGS, values=V2, source="feed")
    a.shows("the feed's own socket", source=PRIMARY)


@pytest.mark.parametrize("args, sender", [(V2_ARGS, "falls silent"), (V2_ARGS, "runs on"), (SMALL, "falls silent")],
                         ids=["v2, falls silent", "v2, runs on", "v1, falls silent"])
def test_the_program_stopped_past_the_stale_bound_never_draws_what_waited(hop, args, sender):
    a, feed = hop(*args, values=V2)
    a.wait(lambda: len({ln.split(" ")[2] for ln in a.logged() if ln.startswith("post ")}) > 1, "values after NO DATA")
    if args == V2_ARGS:
        a.shows("the feed", source=PRIMARY)
    never = next(ln for ln in a.logged() if ln.startswith("post 0 ")).split(" ")[2]
    a.proc.stopped()
    at = len(a.logged())
    if sender == "falls silent":
        # samples go on into shared memory while it stands, then the last one gets old
        seq = feed.seq
        a.wait(lambda: feed.seq >= seq + 4, "datagrams for a program that stands")
        feed.values = None
    time.sleep(BLOCK_S)
    a.p.send_signal(signal.SIGCONT)

    def after():
        """What was logged since the frame the stop fell into."""
        new = a.logged()[at:]
        return new[next((i for i, ln in enumerate(new) if ln.startswith("post ")), len(new)) + 1:]
    a.wait(lambda: sum(ln.startswith("post ") for ln in after()) >= 25, "frames after the block")
    log = after()
    a.stop()
    if args == V2_ARGS:
        modes = [ln for ln in a.logged()[at:] if ln.startswith("mode ")]
        assert modes[0].startswith("mode source=%d " % NO_DATA), modes
        assert sender == "runs on" or len(modes) == 1
    else:
        assert {ln.split(" ")[2] for ln in log if ln.startswith("post ")} == {never}


# ============================================================ the README and the files

def test_the_readme_s_section_states_the_options_the_rules_and_the_limits():
    text = (CLUSTER / "README.md").read_text(encoding="utf-8")
    head = "### The source score\n"
    assert text.count(head) == 1
    body = " ".join(text[text.index(head):text.index("\n## Tests\n")].split())
    for rule in ("--source score --score-lib FILE --score-config FILE`", "`cl-gw in`", "`sdv/cluster/pi4`", "`--source feed`",
                 "late N bad N errors N", "exit 1", "tests/test_sdv_cluster_score.py", "What these tests do not show"):
        assert rule in body, rule
    row = next(ln for ln in text.split("\n") if ln.startswith("| `cl_app.h`, `cl_app.c` |"))
    assert "`--source score`" in row


def test_this_file_is_ascii_with_lf_only():
    data = Path(__file__).read_bytes()
    assert b"\r" not in data
    data.decode("ascii")
