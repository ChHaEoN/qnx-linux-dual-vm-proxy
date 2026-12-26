"""Instrument cluster play walk: sdv/cluster/day2-play.jsonl.
The external play helper is a tool outside this tree.

What is tested, and how:

- The file is a `feed.py play` state file: feed.py's own parse_play takes its text, and load_play its path, to the same
  states; it is ASCII with LF only, and its path is one the play helper's `play` takes (letters, digits, `._/-`, no
  `..`).
- The walk: a lead-in first, with no `# golden:` line, then one state for each golden of WALK, each once, each right
  after a `# golden: <name>` line (the next line is the state itself) that names a line of
  tests/fixtures/cluster/render/manifest-1920x1080.sha256. Scheduled dump times are read from the file as the play
  helper reads them (d2_dumps, the parser written out here), so they fall in the middle of each tagged hold.
- The holds: each at least MIN_HOLD_MS, the lead-in at least LEAD_IN_MIN_MS, the whole walk under feed.py's
  HOLD_MAX_MS (an hour), each a whole number of feed.py's 100 ms ticks (parse_play's own rule).
- Each tagged state sends its golden's datagram (states.txt's last column) as feed.py's encoder writes it, and no
  state's settled picture is what its neighbour's golden draws (the hazard-lit dump is also compared with hazard-dark,
  as the comparison does, so its neighbours draw neither).
- Through the cluster's own step: feed.py's Player sends the file tick by tick into cl_feed_step on a stepped clock,
  through a driver written here and built by gcc with the design's flags; at each scheduled dump time the driver
  calls cl_tick and cl_dump_ppm, as qnx-cluster's SIGUSR1 does, at 1920 x 1080. Each tagged state's dump has the
  manifest's sha256 for its golden, and its state is states.txt's row, with the feed started START_LAG_MS early, on
  time and START_LAG_MS late; every datagram is accepted; the lead-in's dump equals no line of the manifest.
- A slip, through the same step: dumps every SAMPLE_MS from 100 ms before each change of state to SETTLE_MS after it,
  the first CL_STALE_MS (read from cl_step.h) of the new hold included, while a slot the new state leaves out still
  shows its last value. No dump taken in a hold draws a neighbouring hold's golden, and each window ends on its hold's
  settled picture, so a dump that slips into a neighbouring hold reads as a difference, never as equal.
- Through both hops, the route of the guest and the QNX host on the Raspberry Pi 4, on Linux: feed.py play sends a short
  copy of the file (its lines, states and order as they are, the holds shortened to HOP_* here) to the guest's feed
  port; cl_guest_main (qnx-cluster-guest's portable half) publishes its QCS1 records; cl_app_main --source link
  (qnx-cluster's) draws them. On the Pi the host carries one application process, this client. Both run in one
  driver written here (HOPS_C), behind a platform in place of qnx_cl_guest.c and qnx_cluster.c: the region one POSIX
  shared-memory object the two processes share, loopback addresses and ephemeral ports (never 7190 or 7192), the
  command lines as on the Pi but for the addresses. On both link forms (--link shmem; --link udp, the guest --to the
  host's --bind, the host --peer the guest's address) a
  SIGUSR1 dump of the host at 1920 x 1080 equals each golden of WALK in turn (hazard-dark cannot come from a dump; a
  dump before the feed is no-data); the guest killed while the feed still runs, the host's dumps are the no-data golden
  after CL_LINK_STALE_MS; the host ends on SIGTERM with exit 0 and its counts line. At 320 x 120, with every frame
  kept, the guest stopped by SIGTERM (exit 0 and its counts line) or killed: every frame after the last of the live
  state is no-data, never the last values.
- The text both binaries share, read from their files: the region's name cl-qcs1 and its size in pages (the host's
  attach asks for the guest's CL_GUEST_REGION_PAGES), the frame period and the drain bound, the ports 7190 and 7192
  handed by both mains, the record (cl_link.h's, on both sides, 72 bytes as cllink.py's), and the pass strings
  (PASS_STRINGS: the ready, dump and counts lines, printed as written here and stated so in cl_guest.h and cl_app.h;
  the drop names cluster-sim's, the link's names cllink.py's codes 1..14 in order); and README's rows and sections
  that name the guest's files.

Nothing here is a result: every value the file sends is a simulated vehicle value, and every hold and margin is a
design value of this file or of sdv/cluster.

What this does NOT show: that board dumps equal these, the network
between the Orin and the Pi, any timing (START_LAG_MS is a margin the file is made to absorb, not a measured lag), the
hazard-dark golden (not in the walk: a dump is at the blink's lit phase), the no-data golden (not in the walk either,
though a `silent` line would reach it), the pictures between two slip samples (only the needle's easing moves there:
feed ticks and stale expiries fall on the samples), the end of the walk (the feed stops and the cluster is left on
frozen), and any safety property: the cluster judges nothing. Through both hops it does not show the QNX Hypervisor's
region (the factory, a host's attach to the guest's region, hyp_shm.h's units and the caching are not checked here;
qnx_cl_guest.c and qnx_cluster.c are read as text, never built or run here), the qcc builds, Screen or a display, the
hypervisor's virtio-net, or any timing (the holds and sleeps are margins, and a dump is retried until it equals its
golden or its hold has passed, and the dump right after that one must equal it too); the link's checks are input
validation, not integrity protection.

The step half needs gcc on Linux (WSL Ubuntu-24.04 or CI's tooling job), and the walk through both hops POSIX shared
memory and loopback as well; without them those tests skip, and under SDV_REQUIRE_GEN=1 they fail instead.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import select
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
CLUSTER = REPO / "sdv" / "cluster"
PLAY = CLUSTER / "day2-play.jsonl"
RENDER = HERE / "fixtures" / "cluster" / "render"
MANIFEST = RENDER / "manifest-1920x1080.sha256"
STATES = RENDER / "states.txt"
REQUIRE_ENV = "SDV_REQUIRE_GEN"

_saved = sys.dont_write_bytecode
sys.dont_write_bytecode = True
if str(CLUSTER) not in sys.path:
    sys.path.insert(0, str(CLUSTER))
import clfeed as cf  # noqa: E402
import cllink as cl  # noqa: E402
import feed as fd  # noqa: E402

sys.dont_write_bytecode = _saved


def _cl_stale_ms():
    """cl_step.h's CL_STALE_MS: a slot unrefreshed this long is stale; read, not copied."""
    found = re.findall(r"(?m)^#define CL_STALE_MS (\d+)\b", (CLUSTER / "cl_step.h").read_text(encoding="ascii"))
    assert len(found) == 1, "cl_step.h defines CL_STALE_MS once: %r" % found
    return int(found[0])


# The goldens the walk draws, in its order: hazard-lit sits between two states that draw neither it nor hazard-dark,
# and stale-steer, which leaves out steer, follows reversing-r, whose steer draws no golden beside its other slots.
WALK = ("parked-n", "moving-d", "reversing-r", "stale-steer", "hazard-lit", "set-speed", "frozen")
MIN_HOLD_MS = 20000      # design value: each hold, room for a dump in its middle and the start lag either side
LEAD_IN_MIN_MS = 60000   # design value: the lead-in, much longer than any start lag
START_LAG_MS = 5000      # design value: the start lag each dump absorbs, early or late (a margin, not a lag seen)
STALE_MS = _cl_stale_ms()
SAMPLE_MS = 50           # design value: the slip test's dump spacing, a divisor of feed.py's tick and of STALE_MS
SETTLE_MS = STALE_MS + 500   # design value: the slip test's window after a change, past the stale rule and the needle
BASE_MS = 100000         # the stepped clock's origin, so that a feed started early still has a time of its own
FULL = (1920, 1080)
VALUES = ("speed_kmh10", "ctl_kmh10", "ax_cms2", "steer_d10", "gear", "hazard", "needle_kmh10")
# A copy of the play helper's rule for play's file: the helper is a tool outside this tree, so its rule cannot be read
# from here.
HELPER_PATH = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]*$")


def play_text():
    return PLAY.read_text(encoding="utf-8")


def walk(text):
    """The file's states in order, as (golden, line number): golden is the name of the `# golden:` line right before
    the state, or None."""
    out, tag = [], None
    for n, raw in enumerate(text.split("\n"), 1):
        s = raw.strip()
        if s.startswith("# golden:"):
            tag = s.split(":", 1)[1].strip()
            continue
        if not s or s.startswith("#"):
            continue
        out.append((tag, n))
        tag = None
    return out


def d2_dumps(text):
    """Scheduled dump times, as the play helper reads them from the file: (n, second from play's start, golden)."""
    out = []
    t, n, g = 0, 0, None
    for line in text.split("\n"):
        s = line.strip()
        if s.startswith("# golden:"):
            g = s.split(":", 1)[1].strip()
            continue
        if not s or s.startswith("#"):
            continue
        h = json.loads(s)["hold_ms"]
        if g:
            n += 1
            out.append((n, (t + h // 2) // 1000, g))
        t += h
        g = None
    return out


def manifest():
    return {m.group(2): m.group(1) for m in re.finditer(r"(?m)^([0-9a-f]{64})  ([a-z-]+)-1920x1080\.ppm$",
                                                         MANIFEST.read_text(encoding="ascii"))}


def state_rows():
    rows = {}
    for ln in STATES.read_text(encoding="ascii").split("\n"):
        if ln and not ln.startswith("#"):
            f = ln.split("\t")
            rows[f[0]] = f
    return rows


def accepted(name):
    """The manifest's hashes a dump of `name` is taken as equal to: its own, and for hazard-lit the dark
    phase's too."""
    m = manifest()
    return {m[name]} | ({m["hazard-dark"]} if name == "hazard-lit" else set())


# ============================================================ the file and its walk

def test_the_file_parses_with_feed_py_s_own_parse_play_and_load_play():
    states = fd.parse_play(play_text())
    assert fd.load_play(str(PLAY)) == states
    assert len(states) == len(walk(play_text())) == 1 + len(WALK)
    assert all(s.values is not None for s in states), "no silent stretch: every state draws"


def test_the_file_is_ascii_with_lf_only_and_its_path_is_one_the_play_helper_s_play_takes():
    data = PLAY.read_bytes()
    assert b"\r" not in data and data.endswith(b"\n")
    data.decode("ascii")
    rel = PLAY.relative_to(REPO).as_posix()
    assert HELPER_PATH.match(rel) and ".." not in rel, rel
    assert b"\r" not in Path(__file__).read_bytes()


def test_every_golden_line_names_a_line_of_the_manifest_and_the_walk_is_the_seven_in_order():
    names = set(manifest())
    tags = [g for g, _n in walk(play_text()) if g is not None]
    assert set(tags) <= names, sorted(set(tags) - names)
    assert tuple(tags) == WALK


def test_each_golden_line_stands_right_before_its_state():
    lines = play_text().split("\n")
    at = [i for i, ln in enumerate(lines) if ln.strip().startswith("# golden:")]
    assert len(at) == len(WALK)
    for i in at:
        nxt = lines[i + 1].strip()
        assert nxt and not nxt.startswith("#"), "line %d: the state must follow its golden line at once" % (i + 1)
        obj = json.loads(nxt)
        assert isinstance(obj, dict) and "hold_ms" in obj, i + 1


def test_the_lead_in_comes_first_with_no_golden_and_every_state_after_it_has_one():
    w = walk(play_text())
    assert w[0][0] is None, "the lead-in is dumped by no one: no golden line before it"
    assert all(g is not None for g, _n in w[1:]), "every state after the lead-in draws a golden"
    states = fd.parse_play(play_text())
    assert states[0].hold_ms >= LEAD_IN_MIN_MS


def test_every_hold_is_at_least_the_design_minimum_and_the_walk_stays_under_an_hour():
    states = fd.parse_play(play_text())
    for i, s in enumerate(states):
        assert s.hold_ms >= MIN_HOLD_MS, i
        assert s.hold_ms % fd.TICK_MS == 0, i
    assert sum(s.hold_ms for s in states) <= fd.HOLD_MAX_MS


def test_scheduled_dumps_fall_in_the_middle_of_each_tagged_hold_with_the_start_lag_inside_it():
    text = play_text()
    states = fd.parse_play(text)
    dumps = d2_dumps(text)
    assert [g for _n, _s, g in dumps] == list(WALK)
    assert [n for n, _s, _g in dumps] == list(range(1, len(WALK) + 1))
    start = 0
    spans = []
    for s in states:
        spans.append((start, start + s.hold_ms))
        start += s.hold_ms
    for (_n, sec, _g), (a, b) in zip(dumps, spans[1:]):
        at = sec * 1000
        assert a + START_LAG_MS + STALE_MS < at and at + START_LAG_MS < b, (sec, a, b)


def test_each_tagged_state_sends_its_golden_s_datagram():
    rows = state_rows()
    for (g, _n), s in zip(walk(play_text()), fd.parse_play(play_text())):
        if g is None:
            continue
        assert s.values is not None
        assert cf.encode(1, 0, **s.values) == bytes.fromhex(rows[g][-1]), g


def test_no_state_s_settled_picture_is_what_its_neighbour_s_golden_draws():
    m = manifest()
    tags = [g for g, _n in walk(play_text()) if g is not None]
    for i, g in enumerate(tags):
        for j in (i - 1, i + 1):
            if 0 <= j < len(tags):
                assert m[tags[j]] not in accepted(g), (g, tags[j])


def test_the_readme_s_file_table_names_the_file_and_that_scheduled_play_uses_it():
    text = (CLUSTER / "README.md").read_text(encoding="utf-8")
    rows = [ln for ln in text.split("## ", 1)[0].split("\n") if ln.startswith("| `day2-play.jsonl` |")]
    assert len(rows) == 1, rows
    words = " ".join(rows[0].split())
    for want in ("play walk", "`play`", "`feed.py play`", "`# golden: <name>`", "manifest-1920x1080.sha256",
                 "`MIN_HOLD_MS` (20000)", "tests/test_sdv_cluster_play.py", "simulated",
                 "the next hold's first `CL_STALE_MS`",
                 "hazard-dark is not in the walk (a dump is at the blink's lit phase)",
                 "no-data is not either, though a `silent` line would reach it"):
        assert want in words, want
    assert "(%s)" % ", ".join(WALK) in words, "the row lists the walk in its order"
    assert text.count("`day2-play.jsonl`") == 1
    head = [ln for ln in play_text().splitlines() if ln.startswith("#")]
    assert any("simulated" in ln for ln in head), "the header says the values are simulated"
    assert "not in this tree" in " ".join(head), "the player is named as outside the tree"


def test_stale_ms_is_cl_step_h_s_own_and_on_the_slip_test_s_grid():
    found = re.findall(r"(?m)^#define CL_STALE_MS (\d+)\b", (CLUSTER / "cl_step.h").read_text(encoding="ascii"))
    assert found == [str(STALE_MS)], (found, STALE_MS)
    assert STALE_MS > 0 and STALE_MS % SAMPLE_MS == 0 and fd.TICK_MS % SAMPLE_MS == 0, (STALE_MS, SAMPLE_MS)
    assert SETTLE_MS > STALE_MS and MIN_HOLD_MS > 2 * SETTLE_MS


# ============================================================ through the cluster's own step

CFLAGS = ("-std=c99", "-Wall", "-Wextra", "-ffp-contract=off")       # the design's
STRICT = ("-Werror", "-Wpedantic")

# The driver: one command per stdin line, one reply line each.
#   feed NOW HEX          cl_feed_step with the datagram's bytes; its return code
#   dump NOW OUT W H      cl_tick to NOW, then cl_dump_ppm of the step's state to OUT, as qnx-cluster's SIGUSR1 does:
#                         the state's 19 integers (mode, present[6], fresh[6], speed_kmh10 ctl_kmh10 ax_cms2 steer_d10
#                         gear hazard needle_kmh10), then ok or fail
DRIVER_C = r"""
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "cl_feed.h"
#include "cl_render.h"
#include "cl_state.h"
#include "cl_step.h"

static cl_step ctx;

static int hexval(int c)
{
	if (c >= '0' && c <= '9')
		return c - '0';
	if (c >= 'a' && c <= 'f')
		return c - 'a' + 10;
	return -1;
}

int main(void)
{
	static char line[512];
	unsigned char buf[64];

	cl_step_init(&ctx);
	while (fgets(line, sizeof line, stdin)) {
		char *cmd = strtok(line, " \n");

		if (!cmd)
			return 3;
		if (!strcmp(cmd, "feed")) {
			uint64_t now = strtoull(strtok(NULL, " \n"), NULL, 10);
			char *hx = strtok(NULL, " \n");
			size_t k = strlen(hx), n;

			if (k % 2 || k / 2 > sizeof buf)
				return 4;
			for (n = 0; n < k / 2; n++) {
				int hi = hexval(hx[2 * n]), lo = hexval(hx[2 * n + 1]);

				if (hi < 0 || lo < 0)
					return 4;
				buf[n] = (unsigned char)(hi * 16 + lo);
			}
			printf("%d\n", cl_feed_step(&ctx, now, buf, n));
		} else if (!strcmp(cmd, "dump")) {
			uint64_t now = strtoull(strtok(NULL, " \n"), NULL, 10);
			char *out = strtok(NULL, " \n");
			int w = atoi(strtok(NULL, " \n")), h = atoi(strtok(NULL, " \n"));
			const cl_state *s = &ctx.state;
			FILE *f;
			int i, r;

			cl_tick(&ctx, now);
			printf("%d", (int)s->mode);
			for (i = 0; i < CL_SLOT_COUNT; i++)
				printf(" %d", (int)s->present[i]);
			for (i = 0; i < CL_SLOT_COUNT; i++)
				printf(" %d", (int)s->fresh[i]);
			printf(" %ld %ld %ld %ld", (long)s->speed_kmh10, (long)s->ctl_kmh10, (long)s->ax_cms2, (long)s->steer_d10);
			printf(" %d %d %ld", (int)s->gear, (int)s->hazard, (long)s->needle_kmh10);
			f = fopen(out, "wb");
			r = f ? cl_dump_ppm(f, s, w, h) : -1;
			if (f && fclose(f) != 0)
				r = -1;
			printf(" %s\n", r == 0 ? "ok" : "fail");
		} else
			return 5;
		fflush(stdout);
	}
	return 0;
}
"""


def _missing(what):
    """An input is not there: skip, or fail under SDV_REQUIRE_GEN=1 (read strictly: 1, or off)."""
    value = os.environ.get(REQUIRE_ENV)
    if value == "1":
        pytest.fail("%s=1 and an input of the cluster play tests is missing: %s" % (REQUIRE_ENV, what), pytrace=False)
    if value not in (None, "", "0"):
        pytest.fail("%s is %r: it is 1, or unset (a mistyped switch must not read as off)" % (REQUIRE_ENV, value),
                    pytrace=False)
    pytest.skip(what)


@pytest.fixture(scope="module")
def driver(tmp_path_factory):
    gcc = shutil.which("gcc")
    if gcc is None or not sys.platform.startswith("linux"):
        _missing("needs gcc on Linux: runs in WSL and in CI's tooling job")
    d = tmp_path_factory.mktemp("clplay")
    src, out = d / "driver.c", d / "driver"
    src.write_text(DRIVER_C, encoding="ascii")
    r = subprocess.run([gcc, *CFLAGS, *STRICT, "-O2", "-I", str(CLUSTER), "-o", str(out), str(src),
                        str(CLUSTER / "cl_step.c"), str(CLUSTER / "cl_feed.c"), str(CLUSTER / "cl_render.c"), "-lm"],
                       capture_output=True, text=True, timeout=300)
    assert r.returncode == 0 and not r.stderr, r.stderr
    return str(out)


def play_through_the_step(driver, out_dir, lag_ms):
    """feed.py's Player sends the file tick by tick (tick k at BASE_MS + lag_ms + 100 k) into the step; the dumps are
    taken at the scheduled times (BASE_MS + each second), the lead-in's in its middle. Returns {name: (state, ppm path)}, the
    lead-in under None, and the feed's return codes."""
    text = play_text()
    sent = []
    player = fd.Player(fd.parse_play(text), sent.append, monotonic_ns=lambda: len(sent) * fd.TICK_NS)
    events = []
    k = 0
    while not player.finished():
        datagram = player.tick()
        if datagram is not None:
            events.append((BASE_MS + lag_ms + k * fd.TICK_MS, 0, "feed %d %s" % (BASE_MS + lag_ms + k * fd.TICK_MS,
                                                                                 datagram.hex())))
        k += 1
    w, h = FULL
    names = []
    lead = fd.parse_play(text)[0].hold_ms // 2
    for name, at in [(None, BASE_MS + lead)] + [(g, BASE_MS + sec * 1000) for _n, sec, g in d2_dumps(text)]:
        path = out_dir / ("%s.ppm" % (name or "lead-in"))
        events.append((at, 1, "dump %d %s %d %d" % (at, path, w, h)))
        names.append((name, path))
    events.sort(key=lambda e: (e[0], e[1]))           # a datagram at a dump's ms is taken first, as the drain is
    r = subprocess.run([driver], input="".join(e[2] + "\n" for e in events), capture_output=True, text=True,
                       timeout=600)
    assert r.returncode == 0 and not r.stderr, (r.returncode, r.stderr)
    replies = r.stdout.split("\n")[:-1]
    assert len(replies) == len(events)
    codes, dumps = [], []
    for e, reply in zip(events, replies):
        if e[1] == 0:
            codes.append(int(reply))
        else:
            f = reply.split()
            assert f[-1] == "ok", reply
            dumps.append([int(x) for x in f[:-1]])
    return {n: (st, p) for (n, p), st in zip(names, dumps)}, codes


def _state_of(row):
    """states.txt's row as the driver's 19 integers."""
    return [int(row[3])] + [int(c) for c in row[4]] + [int(c) for c in row[5]] + [int(x) for x in row[6:13]]


@pytest.mark.parametrize("lag_ms", [-START_LAG_MS, -START_LAG_MS // 2, 0, START_LAG_MS // 2, START_LAG_MS],
                         ids=["feed-early", "feed-half-early", "on-time", "feed-half-late", "feed-late"])
def test_each_golden_state_through_the_step_dumps_the_manifest_s_ppm_in_the_middle_of_its_hold(
        driver, tmp_path, tmp_path_factory, lag_ms):
    got, codes = play_through_the_step(driver, tmp_path, lag_ms)
    assert codes and set(codes) == {0}, "every datagram of the walk is accepted"
    m, rows = manifest(), state_rows()
    for g in WALK:
        st, path = got[g]
        assert st == _state_of(rows[g]), g
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if digest != m[g]:
            d = tmp_path_factory.mktemp("play-mismatch")
            shutil.copy(str(path), str(d / path.name))
            pytest.fail("%s's dump differs from the manifest; the dump is %s" % (g, d / path.name))
    lead = hashlib.sha256(got[None][1].read_bytes()).hexdigest()
    assert lead not in set(m.values()), "the lead-in draws no golden, so a dump taken in it reads as a difference"


def slip_through_the_step(driver, ppm):
    """feed.py's Player sends the file on time into the step; a dump is taken every SAMPLE_MS from 100 ms before each
    change of state to SETTLE_MS after it, and in the middle of each hold. The driver is fed one line at a time and
    each dump is hashed before the next overwrites PPM. Returns [(ms from play's start, state index, sha256)] and the
    hold's middle hash per state index."""
    states = fd.parse_play(play_text())
    starts = [sum(s.hold_ms for s in states[:i]) for i in range(len(states))]
    sent = []
    player = fd.Player(states, sent.append, monotonic_ns=lambda: len(sent) * fd.TICK_NS)
    events = []
    k = 0
    while not player.finished():
        datagram = player.tick()
        if datagram is not None:
            events.append((k * fd.TICK_MS, 0, datagram.hex()))
        k += 1
    for i in range(1, len(states)):
        for off in range(-100, SETTLE_MS + 1, SAMPLE_MS):
            events.append((starts[i] + off, 1, "slip"))
    for i, s in enumerate(states):
        events.append((starts[i] + s.hold_ms // 2, 1, "middle"))
    events.sort(key=lambda e: (e[0], e[1]))           # a datagram at a dump's ms is taken first, as the drain is

    def index(ms):
        return max(i for i, a in enumerate(starts) if a <= ms)

    w, h = FULL
    samples, middle = [], {}
    proc = subprocess.Popen([driver], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True)
    try:
        assert proc.stdin is not None and proc.stdout is not None
        for ms, kind, arg in events:
            now = BASE_MS + ms
            if kind == 0:
                proc.stdin.write("feed %d %s\n" % (now, arg))
            else:
                proc.stdin.write("dump %d %s %d %d\n" % (now, ppm, w, h))
            proc.stdin.flush()
            reply = proc.stdout.readline()
            assert reply.endswith("\n"), "the driver stopped at %d ms: %r" % (ms, reply)
            if kind == 0:
                assert int(reply) == 0, (ms, reply)
                continue
            assert reply.split()[-1] == "ok", reply
            digest = hashlib.sha256(ppm.read_bytes()).hexdigest()
            if arg == "middle":
                middle[index(ms)] = digest
            else:
                samples.append((ms, index(ms), digest))
        proc.stdin.close()
        assert proc.wait(timeout=60) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    return samples, middle


def test_through_the_step_no_dump_in_a_neighbouring_hold_draws_a_hold_s_golden_so_a_slip_reads_as_a_difference(
        driver, tmp_path):
    samples, middle = slip_through_the_step(driver, tmp_path / "slip.ppm")
    tags = [None] + list(WALK)
    assert len(middle) == len(tags)
    for ms, i, digest in samples:
        for j in (i - 1, i + 1):
            g = tags[j] if 0 <= j < len(tags) else None
            if g is not None:
                assert digest not in accepted(g), "a dump at %d ms, in %s's hold, draws its neighbour %s" % (
                    ms, tags[i] or "the lead-in", g)
    states = fd.parse_play(play_text())
    at = {ms: (i, d) for ms, i, d in samples}
    for n in range(1, len(states)):
        b = sum(s.hold_ms for s in states[:n])
        before = tags[n - 1] or "the lead-in"
        assert at[b - 100] == (n - 1, middle[n - 1]), "%s is settled before its hold ends" % before
        assert at[b + SETTLE_MS] == (n, middle[n]), "%s has settled %d ms into its hold" % (tags[n], SETTLE_MS)


# ============================================================ through both hops: the guest and the host together

def _src(name, comments=False):
    """sdv/cluster/NAME's text, without its comments unless comments."""
    text = (CLUSTER / name).read_text(encoding="ascii")
    return text if comments else re.sub(r"/\*.*?\*/", " ", text, flags=re.S)


def _define(name, macro):
    """The value of `#define MACRO VALUE` in sdv/cluster/NAME, which defines it once."""
    found = re.findall(r"(?m)^#define %s[ \t]+(\S+)" % re.escape(macro), _src(name))
    assert len(found) == 1, (name, macro, found)
    return found[0]


def _number(name, macro):
    return int(_define(name, macro).rstrip("uU"))


HOP_PERIOD_MS = _number("cl_guest.h", "CL_GUEST_PERIOD_MS")   # the guest's frame period, and the host's (the text test)
LINK_STALE_MS = _number("cl_link.h", "CL_LINK_STALE_MS")      # the host's stale bound on the link hop
HOP_LEAD_MS = 1000       # design value: the lead-in's hold in the walk through both hops
HOP_HOLD_MS = 2000       # design value: each golden's hold there, room for the stale rule and a few dumps
HOP_REACH_MS = HOP_LEAD_MS + 2 * HOP_HOLD_MS   # the bound on the dumps that wait for a golden (both two-hop tests)
HOP_PAUSE_MS = 500       # design value: the kill test's wait on the live state before the guest is stopped
HOP_GONE_MS = 2 * LINK_STALE_MS + 500          # the wait after the guest ends: twice the link's stale bound and a margin
HOP_SLACK_MS = 3000      # design value: room on a loaded CI shard for the stops, the dumps and the play's start
HOP_LAST_MS = HOP_REACH_MS + HOP_GONE_MS + HOP_SLACK_MS   # the last hold (frozen's): the guest killed while the feed runs
HOP_KILL_MS = HOP_REACH_MS + HOP_PAUSE_MS + HOP_GONE_MS + HOP_SLACK_MS   # the kill test's one hold, the same way
FEED_ADDR = "127.0.0.2"  # the guest's feed socket, which feed.py play sends to (the Pi binds every address)
LINK_ADDR = "127.0.0.1"  # the host's --bind and --peer and the guest's --to on the udp form; feed.py's --bind
REGION_BYTES = 4096      # the region the test makes: CL_GUEST_REGION_PAGES (one) of the factory's 4096-byte pages
SMALL = (320, 120)
HOP_SOURCES = ("cl_guest.c", "cl_app.c", "cl_step.c", "cl_feed.c", "cl_render.c", "cl_link.c", "cl_layer.c")

# The lines a pass-strings file copies, N for each number: the guest's and the host's, as cl_guest.c and cl_app.c
# print them (the text test builds the counts lines from their format strings and name arrays).
PASS_STRINGS = {
    "guest-ready": "qnx-cluster-guest: ready",
    "guest-counts": "qnx-cluster-guest: published N accepted N restarts N dropped length N magic N version N "
                    "flags-reserved N reserved-nonzero N absent-nonzero N age-without-periodic N not-finite N "
                    "hazard-range N seq-zero N order N",
    "host-ready": "qnx-cluster: ready",
    "host-dump": "qnx-cluster: dump written",
    "host-counts": "qnx-cluster: link accepted N restarts N refused length N magic N version N mode N bits-reserved N "
                   "reserved-nonzero N range N needle N hazard N order N busy N torn N same N seq N foreign N",
}

# The tests' two processes, both hops' portable halves in one driver, each behind a platform written here.
#   hops guest FEED_ADDR FEED_PORT LINK_PORT PERIOD_MS [qnx-cluster-guest's arguments]
#       cl_guest_main with the feed socket on FEED_ADDR:FEED_PORT, the udp form's link port LINK_PORT and a publish
#       each PERIOD_MS; its region (asked for by name: "driver: region NAME") is the POSIX shared-memory object DRV_SHM
#       names, which the test made, mapped whole.
#   hops host FEED_ADDR FEED_PORT LINK_PORT PERIOD_MS DIR WxH MAX [qnx-cluster's arguments]
#       cl_app_main with the guest's feed address and port as its own feed socket's (so a link source that opened one
#       would take the guest's, and the guest would not come up), the link port LINK_PORT on --bind, frames each PERIOD_MS on a
#       display of its own size WxH; each frame is written to DIR/frame-NNNNNN.ppm ("-": nowhere), up to MAX. Its region ("driver: region") is the
#       same object, mapped whole.
HOPS_C = r"""
#define _POSIX_C_SOURCE 200809L

#include <arpa/inet.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <unistd.h>

#include "cl_app.h"
#include "cl_guest.h"
#include "cl_render.h"

static struct fake {
	int own_w, own_h;
	const char *dir;
	long max_frames, shown;
	cl_canvas c;
} fake;

/* The POSIX shared-memory object DRV_SHM names, mapped whole: 0, or -1 after a line. */
static int map_region(void **data, size_t *bytes)
{
	const char *name = getenv("DRV_SHM");
	struct stat st;
	void *p;
	int fd = name ? shm_open(name, O_RDWR, 0) : -1;

	if (fd < 0 || fstat(fd, &st) != 0 || st.st_size <= 0) {
		if (fd >= 0)
			close(fd);
		fprintf(stderr, "driver: the region cannot be opened\n");
		return -1;
	}
	p = mmap(NULL, (size_t)st.st_size, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
	close(fd);
	if (p == MAP_FAILED) {
		fprintf(stderr, "driver: the region cannot be mapped\n");
		return -1;
	}
	*data = p;
	*bytes = (size_t)st.st_size;
	return 0;
}

static int guest_region(const char *name, void **data, size_t *bytes)
{
	printf("driver: region %s\n", name);
	fflush(stdout);
	return map_region(data, bytes);
}

static int host_region(void **data, size_t *bytes)
{
	printf("driver: region\n");
	fflush(stdout);
	return map_region(data, bytes);
}

static int fk_frame(void *impl, cl_canvas *c)
{
	*c = ((struct fake *)impl)->c;
	return 0;
}

static int fk_show(void *impl)
{
	struct fake *f = impl;
	char path[4096];
	FILE *out;
	int r;

	if (strcmp(f->dir, "-") != 0 && f->shown < f->max_frames) {
		if (snprintf(path, sizeof path, "%s/frame-%06ld.ppm", f->dir, f->shown) >= (int)sizeof path)
			return -1;
		out = fopen(path, "wb");
		if (!out)
			return -1;
		r = cl_ppm_write(out, &f->c);
		if (fclose(out) != 0 || r != 0)
			return -1;
	}
	f->shown++;
	return 0;
}

static int fk_open(cl_app_display *d, int route, int width, int height)
{
	struct fake *f = &fake;
	int w = width ? width : f->own_w, h = width ? height : f->own_h;

	(void)route;
	if (w <= 0 || h <= 0)
		return -1;
	f->c.pixels = malloc((size_t)w * (size_t)h * sizeof *f->c.pixels);
	if (!f->c.pixels)
		return -1;
	f->c.width = w;
	f->c.height = h;
	f->c.stride = w;
	d->width = w;
	d->height = h;
	d->frame = fk_frame;
	d->show = fk_show;
	d->impl = f;
	return 0;
}

/* An IPv4 literal, in host order: 0, or -1. */
static int addr_of(const char *text, uint32_t *a)
{
	struct in_addr in;

	if (inet_pton(AF_INET, text, &in) != 1)
		return -1;
	*a = ntohl(in.s_addr);
	return 0;
}

int main(int argc, char **argv)
{
	static char guest_name[] = "qnx-cluster-guest", host_name[] = "qnx-cluster";
	char *args[64];
	int i, n;

	if (argc >= 6 && argc <= 60 && strcmp(argv[1], "guest") == 0) {
		cl_guest_platform g;

		memset(&g, 0, sizeof g);
		g.open_region = guest_region;
		if (addr_of(argv[2], &g.feed_addr) != 0)
			return 99;
		g.feed_port = (uint16_t)atoi(argv[3]);
		g.link_port = (uint16_t)atoi(argv[4]);
		g.period_ms = atoi(argv[5]);
		args[0] = guest_name;
		for (n = 1, i = 6; i < argc; i++, n++)
			args[n] = argv[i];
		args[n] = NULL;
		return cl_guest_main(n, args, &g);
	}
	if (argc >= 9 && argc <= 60 && strcmp(argv[1], "host") == 0) {
		cl_app_platform h;

		memset(&h, 0, sizeof h);
		h.open = fk_open;
		h.link_region = host_region;
		if (addr_of(argv[2], &h.addr) != 0)
			return 99;
		h.port = (uint16_t)atoi(argv[3]);
		h.link_port = (uint16_t)atoi(argv[4]);
		h.period_ms = atoi(argv[5]);
		fake.dir = argv[6];
		if (sscanf(argv[7], "%dx%d", &fake.own_w, &fake.own_h) != 2)
			return 99;
		fake.max_frames = atol(argv[8]);
		args[0] = host_name;
		for (n = 1, i = 9; i < argc; i++, n++)
			args[n] = argv[i];
		args[n] = NULL;
		return cl_app_main(n, args, &h);
	}
	return 99;
}
"""


@pytest.fixture(scope="module")
def hops(tmp_path_factory):
    """The driver, built by gcc with the design's flags and -Werror -Wpedantic at -O2."""
    gcc = shutil.which("gcc")
    if gcc is None or not sys.platform.startswith("linux") or not Path("/dev/shm").is_dir():
        _missing("needs gcc on Linux with POSIX shared memory: runs in WSL and in CI's tooling job")
    d = tmp_path_factory.mktemp("clhops")
    src, out = d / "hops.c", d / "hops"
    src.write_text(HOPS_C, encoding="ascii")
    r = subprocess.run([gcc, *CFLAGS, *STRICT, "-O2", "-I", str(CLUSTER), "-o", str(out), str(src),
                        *(str(CLUSTER / n) for n in HOP_SOURCES), "-lm", "-lrt"], capture_output=True, text=True,
                       timeout=300)
    assert r.returncode == 0 and not r.stderr, r.stderr
    return str(out)


def free_port():
    """An ephemeral UDP port on loopback, chosen here; never the feed's 7190 or the link's 7192."""
    while True:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.bind((LINK_ADDR, 0))
        port = s.getsockname()[1]
        s.close()
        if port not in (7190, 7192):
            return port


_REGIONS = [0]


def make_region():
    """A POSIX shared-memory object of REGION_BYTES zero bytes, this process's own: its name."""
    _REGIONS[0] += 1
    name = "/cl-play-test-%d-%d" % (os.getpid(), _REGIONS[0])
    Path("/dev/shm" + name).write_bytes(bytes(REGION_BYTES))
    return name


def drop_region(name):
    path = Path("/dev/shm" + name)
    if path.exists():
        path.unlink()


def sha(data):
    return hashlib.sha256(data).hexdigest()


class Hop:
    """One of the driver's processes, its stdout read line by line, until stop() or kill()."""

    def __init__(self, exe, *args, shm=None):
        env = {k: v for k, v in os.environ.items() if k != "DRV_SHM"}
        if shm:
            env["DRV_SHM"] = shm
        self.p = subprocess.Popen([exe, *map(str, args)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0,
                                  env=env)
        self.lines = []

    def expect(self, text, timeout=60):
        """Read stdout until a line equals text."""
        assert self.p.stdout is not None
        deadline = time.monotonic() + timeout
        while True:
            ready, _w, _x = select.select([self.p.stdout], [], [], max(0.0, deadline - time.monotonic()))
            line = self.p.stdout.readline() if ready else b""
            if not line:
                self.kill()
                pytest.fail("no line %r: %r" % (text, self.lines))
            self.lines.append(line.decode("ascii").rstrip("\n"))
            if self.lines[-1] == text:
                return

    def dump(self, path):
        """The host's SIGUSR1 dump: its bytes."""
        self.p.send_signal(signal.SIGUSR1)
        self.expect(PASS_STRINGS["host-dump"])
        return path.read_bytes()

    def dump_until(self, path, want, seconds):
        """SIGUSR1 dumps until one's sha256 is want or seconds have passed: the last one's sha256. The first dump equal
        to want is followed at once by one more, whose sha256 is returned, so a dump right only some of the time reads
        as wrong."""
        end = time.monotonic() + seconds
        while True:
            got = sha(self.dump(path))
            if got == want:
                return sha(self.dump(path))
            if time.monotonic() >= end:
                return got
            time.sleep(0.05)

    def stop(self, sig=signal.SIGTERM):
        self.p.send_signal(sig)
        out, err = self.p.communicate(timeout=60)
        self.lines += out.decode("ascii").split("\n")[:-1]
        return self.p.returncode, err.decode("ascii")

    def kill(self):
        if self.p.poll() is None:
            self.p.kill()
            self.p.communicate(timeout=30)


def hop_args(form):
    """The guest's and the host's command lines on a link form, as on the Pi but for the addresses."""
    if form == "udp":
        return ("--link", "udp", "--to", LINK_ADDR), ("--source", "link", "--link", "udp", "--bind", LINK_ADDR,
                                                     "--peer", LINK_ADDR)
    return ("--link", "shmem"), ("--source", "link", "--link", "shmem")


def start_hops(exe, form, shm, size, frames, *host_extra):
    """The host, then the guest, each up to its ready line: (host, guest, the guest's feed port)."""
    feed_port, link_port = free_port(), free_port()
    guest_args, host_args = hop_args(form)
    host = Hop(exe, "host", FEED_ADDR, feed_port, link_port, HOP_PERIOD_MS, frames, "%dx%d" % size, 100000,
               *host_args, *host_extra, shm=shm)
    try:
        host.expect(PASS_STRINGS["host-ready"])
        guest = Hop(exe, "guest", FEED_ADDR, feed_port, link_port, HOP_PERIOD_MS, *guest_args, shm=shm)
        try:
            guest.expect(PASS_STRINGS["guest-ready"])
        except BaseException:
            guest.kill()
            raise
    except BaseException:
        host.kill()
        raise
    return host, guest, feed_port


def hop_play(path, lead_ms, hold_ms, last_ms):
    """day2-play.jsonl written to path, its lines, states and order as they are but the holds: the lead-in's lead_ms,
    the last state's last_ms, every other hold_ms. The ticks feed.py play sends."""
    lines = play_text().split("\n")
    at = [i for i, ln in enumerate(lines) if ln.strip() and not ln.strip().startswith("#")]
    for k, i in enumerate(at):
        obj = json.loads(lines[i])
        obj["hold_ms"] = lead_ms if k == 0 else last_ms if k == len(at) - 1 else hold_ms
        lines[i] = json.dumps(obj)
    text = "\n".join(lines)
    path.write_text(text, encoding="ascii")
    assert walk(text) == walk(play_text())
    assert [s.values for s in fd.parse_play(text)] == [s.values for s in fd.parse_play(play_text())]
    return sum(s.hold_ms for s in fd.parse_play(text)) // fd.TICK_MS


def state_line(golden):
    """The state line of day2-play.jsonl right after `# golden: <golden>`, as its object."""
    lines = play_text().split("\n")
    i = lines.index("# golden: %s" % golden)
    return json.loads(lines[i + 1])


def start_play(path, port):
    return subprocess.Popen([sys.executable, "-I", "-B", str(CLUSTER / "feed.py"), "play", str(path), "--bind",
                             LINK_ADDR, "--to", FEED_ADDR, "--port", str(port)], stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE)


def counts(lines, key):
    """The one line among lines of PASS_STRINGS[key]'s shape: its numbers, by the name before each."""
    shape = PASS_STRINGS[key]
    words = shape.split()
    names = [words[i - 1] for i, w in enumerate(words) if w == "N"]
    rx = re.compile("^" + re.escape(shape).replace("N", r"(\d+)") + "$")
    found = [m for m in (rx.match(ln) for ln in lines) if m]
    assert len(found) == 1, (key, lines[-3:])
    return dict(zip(names, (int(x) for x in found[0].groups())))


def link_refusals_other_than(c, allowed):
    """The host's counts that are refusals or foreign datagrams, other than allowed, that are not 0."""
    return {k: v for k, v in c.items() if k not in ("accepted", "restarts") + tuple(allowed) and v}


def _finish(*procs):
    for p in procs:
        if p is not None and p.poll() is None:
            p.kill()
            p.communicate(timeout=30)


def test_the_two_hop_holds_outlast_the_waits_inside_them():
    """The last hold of the walk and the kill test's hold each outlast the waits the test makes inside them (a golden
    reached within HOP_REACH_MS, the pause, HOP_GONE_MS after the guest ends) with HOP_SLACK_MS to spare, so the check
    that the feed still runs cannot go red on a slow machine; each is a whole number of feed.py's ticks."""
    assert HOP_LAST_MS >= HOP_REACH_MS + HOP_GONE_MS + HOP_SLACK_MS, (HOP_LAST_MS, HOP_REACH_MS, HOP_GONE_MS)
    assert HOP_KILL_MS >= HOP_REACH_MS + HOP_PAUSE_MS + HOP_GONE_MS + HOP_SLACK_MS, (HOP_KILL_MS, HOP_REACH_MS)
    for ms in (HOP_LEAD_MS, HOP_HOLD_MS, HOP_LAST_MS, HOP_KILL_MS):
        assert 0 < ms <= fd.HOLD_MAX_MS and ms % fd.TICK_MS == 0, ms
    assert HOP_GONE_MS > 2 * LINK_STALE_MS and HOP_HOLD_MS > LINK_STALE_MS


class _Dumps:
    """A stand-in for Hop's dump: the given pictures in turn, the last one repeated."""

    def __init__(self, *pictures):
        self.pictures, self.taken = list(pictures), 0

    def dump(self, _path):
        self.taken += 1
        return self.pictures[min(self.taken, len(self.pictures)) - 1]


def test_dump_until_takes_one_more_dump_after_the_first_equal_one_and_returns_that():
    """A dump equal to its golden counts only when the dump taken right after it is equal too: an intermittently wrong
    dump (right once, wrong the next time) reads as wrong, not as reached."""
    want, wrong = b"golden", b"zero"
    d = _Dumps(wrong, want, wrong)
    assert Hop.dump_until(d, None, sha(want), 5.0) == sha(wrong) and d.taken == 3
    d = _Dumps(wrong, want, want, wrong)
    assert Hop.dump_until(d, None, sha(want), 5.0) == sha(want) and d.taken == 3
    d = _Dumps(wrong)
    assert Hop.dump_until(d, None, sha(want), 0.0) == sha(wrong) and d.taken == 1


@pytest.mark.parametrize("form", ["shmem", "udp"])
def test_feed_py_play_through_the_guest_and_the_host_dumps_each_golden_in_turn_and_no_data_once_the_guest_is_killed(
        hops, tmp_path, form):
    m = manifest()
    play_file, out = tmp_path / "play.jsonl", tmp_path / "dump.ppm"
    ticks = hop_play(play_file, HOP_LEAD_MS, HOP_HOLD_MS, HOP_LAST_MS)
    shm = make_region()
    host = guest = None
    play = None
    try:
        host, guest, feed_port = start_hops(hops, form, shm, FULL, "-", "--dump", out)
        assert sha(host.dump(out)) == m["no-data"], "no feed yet: NO DATA"
        play = start_play(play_file, feed_port)
        for g in WALK:
            got = host.dump_until(out, m[g], HOP_REACH_MS / 1000.0)
            assert got == m[g], "%s: no dump of the host equals its golden in its hold (%s form)" % (g, form)
        guest.kill()
        time.sleep(HOP_GONE_MS / 1000.0)
        tail = [sha(host.dump(out)) for _ in range(3)]
        assert play.poll() is None, "the feed still runs: the NO DATA is the link's stale rule, not the feed's"
        rc, err = host.stop()
        _o, perr = play.communicate(timeout=60)
    finally:
        _finish(*(x.p for x in (host, guest) if x is not None), play)
        drop_region(shm)
    assert tail == [m["no-data"]] * 3, "the guest killed: NO DATA after CL_LINK_STALE_MS, never frozen's values"
    assert rc == 0 and err == "", (rc, err)
    assert play.returncode == 0 and b" ticks=%d " % ticks in perr, perr[-300:]
    shmem = form == "shmem"
    assert [ln for ln in host.lines if ln.startswith("driver: region")] == (["driver: region"] if shmem else [])
    assert [ln for ln in guest.lines if ln.startswith("driver: region")] == (["driver: region cl-qcs1"] if shmem else [])
    c = counts(host.lines, "host-counts")
    assert c["accepted"] >= len(WALK) and c["restarts"] == 0, c
    assert link_refusals_other_than(c, ("same", "torn", "busy") if form == "shmem" else ()) == {}, c


@pytest.mark.parametrize("form", ["shmem", "udp"])
@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGINT, getattr(signal, "SIGKILL", None)], ids=["SIGTERM", "SIGINT", "SIGKILL"])
def test_the_guest_stopped_or_killed_while_the_feed_runs_every_later_frame_is_no_data_never_the_last_values(
        hops, tmp_path, form, sig):
    play_file, out, frames = tmp_path / "play.jsonl", tmp_path / "dump.ppm", tmp_path / "frames"
    frames.mkdir()
    state = dict(state_line("moving-d"), hold_ms=HOP_KILL_MS)
    play_file.write_text("# simulated values: moving-d's state of day2-play.jsonl\n" + json.dumps(state) + "\n",
                         encoding="ascii")
    live, none = (RENDER / "moving-d.ppm").read_bytes(), (RENDER / "no-data.ppm").read_bytes()
    shm = make_region()
    host = guest = None
    play = None
    try:
        host, guest, feed_port = start_hops(hops, form, shm, SMALL, str(frames), "--dump", out)
        play = start_play(play_file, feed_port)
        assert host.dump_until(out, sha(live), HOP_REACH_MS / 1000.0) == sha(live), "the play's state reached the host"
        time.sleep(HOP_PAUSE_MS / 1000.0)
        grc, gerr = guest.stop(sig)
        time.sleep(HOP_GONE_MS / 1000.0)
        shown = sorted(frames.iterdir())
        assert len(shown) >= 2 and shown[-2].read_bytes() == none, "the frames draw NO DATA before any dump's own tick"
        assert host.dump(out) == none, "NO DATA after CL_LINK_STALE_MS"
        assert play.poll() is None, "the feed still runs: the NO DATA is the link's stale rule, not the feed's"
        rc, err = host.stop()
        play.communicate(timeout=60)
    finally:
        _finish(*(x.p for x in (host, guest) if x is not None), play)
        drop_region(shm)
    assert rc == 0 and err == "", (rc, err)
    assert play.returncode == 0
    if sig in (signal.SIGTERM, signal.SIGINT):
        assert grc == 0 and gerr == "", (grc, gerr)
        g = counts(guest.lines, "guest-counts")
        assert guest.lines[-1].startswith("qnx-cluster-guest: published ") and g["published"] >= 1 and g["accepted"] >= 1
        assert not any(v for k, v in g.items() if k not in ("published", "accepted")), g
    else:
        assert grc == -signal.SIGKILL
    pix = sorted(frames.iterdir())
    assert [p.name for p in pix] == ["frame-%06d.ppm" % i for i in range(len(pix))]
    seen = [p.read_bytes() for p in pix]
    first = seen.index(live)
    gone = first + seen[first:].index(none)
    assert seen[-1] == none and set(seen[gone:]) == {none}, \
        "after the first NO DATA frame that follows the live ones, no frame draws the last values again"
    assert counts(host.lines, "host-counts")["accepted"] >= 1


# ============================================================ the text both binaries share

def _printed(name):
    """Every printf format string of sdv/cluster/NAME, as written (its escapes kept)."""
    return re.findall(r'\bprintf\s*\(\s*"((?:\\.|[^"\\])*)"', _src(name))


def _array(name, var):
    """The string literals of the C array var in sdv/cluster/NAME, in order."""
    m = re.search(r"\b%s\s*\[[^\]]*\]\s*=\s*\{(.*?)\};" % re.escape(var), _src(name), re.S)
    assert m, (name, var)
    return re.findall(r'"([^"]*)"', m.group(1))


def _function(name, fn):
    """The body of fn in sdv/cluster/NAME, without comments, on one line."""
    m = re.search(r"^\w[\w \t*]*\b%s\([^)]*\)\s*\{(.*?)^\}" % re.escape(fn), _src(name), re.S | re.M)
    assert m, (name, fn)
    return " ".join(m.group(1).split())


def _comment_words(name):
    return " ".join(_src(name, comments=True).replace("*", " ").split())


def test_the_region_s_name_and_size_agree_between_the_guest_and_the_host():
    name = _define("cl_guest.h", "CL_GUEST_REGION")
    assert name == _define("qnx_cluster.c", "BACK_REGION_NAME") == '"cl-qcs1"', name
    assert "open_region(CL_GUEST_REGION," in _function("cl_guest.c", "open_link"), "the guest asks for its region by name"
    attach = _function("qnx_cluster.c", "open_region")
    assert re.search(r"hyp_shm_attach_ext\(h, BACK_REGION_NAME, BACK_REGION_PAGES,", attach), attach
    pages = _number("cl_guest.h", "CL_GUEST_REGION_PAGES")
    assert _number("qnx_cluster.c", "BACK_REGION_PAGES") == pages, "the host's attach asks for the guest's size"
    assert "guest_shm_create(f, CL_GUEST_REGION_PAGES);" in _function("qnx_cl_guest.c", "open_region")
    assert "f->name[i] = name[i];" in _function("qnx_cl_guest.c", "open_region"), "the factory gets the name asked for"
    page = _number("qnx_cl_guest.c", "FACTORY_PAGE")
    assert _number("qnx_cluster.c", "BACK_PAGE_BYTES") == page == REGION_BYTES // pages, "one page unit on both sides"
    assert pages * page >= cl.SHM_BYTES, "the region holds the link's layout"


def test_the_period_the_drain_bound_and_the_ports_agree_between_the_guest_and_the_host():
    assert _number("cl_guest.h", "CL_GUEST_PERIOD_MS") == _number("cl_app.h", "CL_APP_PERIOD_MS") == 40
    assert _number("cl_guest.h", "CL_GUEST_DRAIN_MAX") == _number("cl_app.h", "CL_APP_DRAIN_MAX") == 64
    assert _number("cl_feed.h", "CL_FEED_PORT") == 7190 and _number("cl_link.h", "CL_LINK_PORT") == 7192
    guest, host = _function("qnx_cl_guest.c", "main"), _function("qnx_cluster.c", "main")
    for want in ("p.feed_addr = INADDR_ANY;", "p.feed_port = CL_FEED_PORT;", "p.link_port = CL_LINK_PORT;",
                 "p.period_ms = CL_GUEST_PERIOD_MS;"):
        assert want in guest, want
    for want in ("p.addr = INADDR_ANY;", "p.port = CL_FEED_PORT;", "p.link_port = CL_LINK_PORT;",
                 "p.period_ms = CL_APP_PERIOD_MS;"):
        assert want in host, want
    for name in ("cl_guest.h", "cl_guest.c", "qnx_cl_guest.c", "cl_app.h", "cl_app.c", "qnx_cluster.c"):
        assert not re.search(r"\b719[0-9]\b", _src(name)), "%s names no port of its own" % name


def test_the_record_is_cl_link_h_s_on_both_sides():
    assert _number("cl_link.h", "CL_LINK_BYTES") == cl.LINK_BYTES == 72
    assert _number("cl_link.h", "CL_LINK_SHM_RECORD") + cl.LINK_BYTES == cl.SHM_BYTES == 80
    for name in ("cl_guest.h", "cl_guest.c", "qnx_cl_guest.c", "cl_app.h", "cl_app.c", "qnx_cluster.c"):
        assert not re.search(r"(?m)^#define\s+CL_LINK_", _src(name)), "%s defines nothing of the record's" % name
        assert not re.search(r"\b72\b", _src(name)), "%s writes no size of its own" % name
    assert '#include "cl_link.h"' in _src("cl_guest.c") and '#include "cl_link.h"' in _src("cl_app.h")
    publish = _function("cl_guest.c", "publish")
    assert "cl_link_shm_publish(l->region, st, ms);" in publish and "cl_link_encode(buf, &rec);" in publish
    assert "sendto(l->fd, buf, CL_LINK_BYTES," in publish
    run = _function("cl_app.c", "run_link")
    assert "cl_link_rx_shm(&rx, now, region)" in run and "cl_app_link_drain(" in run
    assert "cl_link_rx_udp(" in _function("cl_app.c", "cl_app_link_drain")


def test_the_pass_strings_are_the_lines_both_binaries_print_and_their_headers_state():
    guest, host = _printed("cl_guest.c"), _printed("cl_app.c")
    assert guest.count(PASS_STRINGS["guest-ready"] + "\\n") == 1, guest
    assert host.count(PASS_STRINGS["host-ready"] + "\\n") >= 1 and host.count(PASS_STRINGS["host-dump"] + "\\n") == 1
    assert "qnx-cluster: ready\\n" in _function("cl_app.c", "run_link") and "dump_now(" in _function("cl_app.c", "run_link")
    drops = _array("cl_guest.c", "drop_name")
    assert drops == _array("cl_app.c", "drop_name") == _array("cluster_sim.c", "drop_name"), "the drop names: cluster-sim's"
    head = "qnx-cluster-guest: published %llu accepted %llu restarts %llu dropped"
    assert head in guest and "for (i = 1; i < CL_STEP_DROPS; i++) printf(\" %s %llu\", drop_name[i]," in \
        _function("cl_guest.c", "print_counts")
    assert drops[0] == "" and head.replace("%llu", "N") + "".join(" %s N" % d for d in drops[1:]) == \
        PASS_STRINGS["guest-counts"]
    links = _array("cl_app.c", "link_name")
    assert links[1:] == [n for n, _c in sorted(cl.CODES.items(), key=lambda kv: kv[1])] and links[0] == ""
    head = "qnx-cluster: link accepted %llu restarts %llu refused"
    body = _function("cl_app.c", "print_link_counts")
    assert head in host and " foreign %llu\\n" in host
    assert "for (i = 1; i < CL_LINK_CODES; i++) printf(\" %s %llu\", link_name[i]," in body
    assert head.replace("%llu", "N") + "".join(" %s N" % n for n in links[1:]) + " foreign N" == \
        PASS_STRINGS["host-counts"]
    for key, header in (("guest-ready", "cl_guest.h"), ("guest-counts", "cl_guest.h"), ("host-ready", "cl_app.h"),
                        ("host-dump", "cl_app.h"), ("host-counts", "cl_app.h")):
        words = PASS_STRINGS[key].split()
        if key.endswith("counts"):
            at = words.index("length")
            words = words[:at + 4] + ["..."] + words[-4:]
        assert " ".join(words) in _comment_words(header), (key, header)


def _readme_sections():
    out = []
    for ln in (CLUSTER / "README.md").read_text(encoding="utf-8").split("\n"):
        if ln.startswith("## "):
            out.append((ln[3:], []))
        elif out:
            out[-1][1].append(ln)
    return {h: " ".join(" ".join(b).split()) for h, b in out}


def test_the_readme_names_the_guest_s_files_where_it_names_the_host_s_and_this_file_s_two_hops():
    text = (CLUSTER / "README.md").read_text(encoding="utf-8")
    rows = {r.split(" | ", 1)[0]: " ".join(r.split()) for r in text.split("## ", 1)[0].split("\n") if r.startswith("| `")}
    assert "`guest.mk`" in rows["| `Makefile`"] and "`make -f guest.mk qnx-cluster-guest`" in rows["| `Makefile`"]
    assert "QC1's" not in rows["| `cl_link.h`, `cl_link.c`"], "no package id in the row"
    secs = _readme_sections()
    portable = secs["What is portable"]
    for want in ("`qnx_cluster.c` is the one file here that is not portable", "`qnx_cl_guest.c`", "`qvm/guest_shm.h`",
                 "`guest.mk`", "`cl_guest.c` and `cl_guest.h`"):
        assert want in portable, want
    assert portable.index("`qnx_cluster.c`") < portable.index("`qnx_cl_guest.c`")
    tests = secs["Tests"]
    for want in ("tests/test_sdv_cluster_play.py", "`feed.py play`", "`cl_guest_main`", "`cl_app_main --source link`",
                 "both link forms", "pass strings", "not under the QNX Hypervisor"):
        assert want in tests, want
