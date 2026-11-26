"""Instrument cluster play walk: sdv/cluster/day2-play.jsonl.
The external play helper is in the project's local design notes, not in this tree.

What is tested, and how:

- The file is a `feed.py play` state file: feed.py's own parse_play takes its text, and load_play its path, to the same
  states; it is ASCII with LF only, and its path is one the play helper's `play` takes (letters, digits, `._/-`, no
  `..`).
- The walk: a lead-in first, with no `# golden:` line, then one state for each golden of WALK, each once, each right
  after a `# golden: <name>` line (the next line is the state itself) that names a line of
  tests/fixtures/cluster/render/manifest-1920x1080.sha256. Scheduled dump times are read from the file as the local tooling
  reads them (d2_dumps, the local parser written out here), so they fall in the middle of each tagged hold.
- The holds: each at least MIN_HOLD_MS, the lead-in at least LEAD_IN_MIN_MS, the whole walk under feed.py's
  HOLD_MAX_MS (an hour), each a whole number of feed.py's 100 ms ticks (parse_play's own rule).
- Each tagged state sends its golden's datagram (states.txt's last column) as feed.py's encoder writes it, and no
  state's settled picture is what its neighbour's golden draws (the hazard-lit dump is also compared with hazard-dark,
  as the comparison does, so its neighbours draw neither).
- Through the cluster's own step: feed.py's Player sends the file tick by tick into cl_feed_step on a stepped clock,
  through a driver written here and built by gcc with the specification's flags; at each scheduled dump time the driver
  calls cl_tick and cl_dump_ppm, as qnx-cluster's SIGUSR1 does, at 1920 x 1080. Each tagged state's dump has the
  manifest's sha256 for its golden, and its state is states.txt's row, with the feed started START_LAG_MS early, on
  time and START_LAG_MS late; every datagram is accepted; the lead-in's dump equals no line of the manifest.
- A slip, through the same step: dumps every SAMPLE_MS from 100 ms before each change of state to SETTLE_MS after it,
  the first CL_STALE_MS (read from cl_step.h) of the new hold included, while a slot the new state leaves out still
  shows its last value. No dump taken in a hold draws a neighbouring hold's golden, and each window ends on its hold's
  settled picture, so a dump that slips into a neighbouring hold reads as a difference, never as equal.

Nothing here is a result: every value the file sends is a simulated vehicle value, and every hold and margin is a
design value of this file or of sdv/cluster.

What this does NOT show: that board dumps equal these, the network
between the Orin and the Pi, any timing (START_LAG_MS is a margin the file is made to absorb, not a measured lag), the
hazard-dark golden (not in the walk: a dump is at the blink's lit phase), the no-data golden (not in the walk either,
though a `silent` line would reach it), the pictures between two slip samples (only the needle's easing moves there:
feed ticks and stale expiries fall on the samples), the end of the walk (the feed stops and the cluster is left on
frozen), and any safety property: the cluster judges nothing.

The step half needs gcc on Linux (WSL Ubuntu-24.04 or CI's tooling job); without it those tests skip, and under
SDV_REQUIRE_GEN=1 they fail instead.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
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
# A copy of the play helper's rule for play's file: the helper is the project's local tooling, not in this tree, so
# its rule cannot be read from here.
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
    """Scheduled dump times, as the local tooling reads them from the file: (n, second from play's start, golden)."""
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
    assert all("not in this tree" in w for w in (" ".join(head), words)), "the local notes are named as such"


def test_stale_ms_is_cl_step_h_s_own_and_on_the_slip_test_s_grid():
    found = re.findall(r"(?m)^#define CL_STALE_MS (\d+)\b", (CLUSTER / "cl_step.h").read_text(encoding="ascii"))
    assert found == [str(STALE_MS)], (found, STALE_MS)
    assert STALE_MS > 0 and STALE_MS % SAMPLE_MS == 0 and fd.TICK_MS % SAMPLE_MS == 0, (STALE_MS, SAMPLE_MS)
    assert SETTLE_MS > STALE_MS and MIN_HOLD_MS > 2 * SETTLE_MS


# ============================================================ through the cluster's own step

CFLAGS = ("-std=c99", "-Wall", "-Wextra", "-ffp-contract=off")       # the specification's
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
