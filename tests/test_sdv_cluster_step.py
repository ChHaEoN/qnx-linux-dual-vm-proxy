"""Instrument cluster feed step: the feed step and cluster-sim (sdv/cluster).

What is tested, and how:

- The feed step (cl_step.h, cl_step.c), through a driver written here, with a stepped clock: now_ms is the caller's,
  so every case gives its own times and nothing reads a clock.
  - The decode and the drop counters: each drop rule of cl_feed_decode is counted under its own CL_DROP_* number and
    changes nothing else; a dropped datagram is no datagram for NO DATA.
  - The order rule: one run of one feeder at a time, by the datagram's seq and its sender's own clock. A late one of
    the feeder's earlier run, an earlier run that still sends and another host's feeder are dropped and counted under
    CL_DROP_ORDER while the one followed sends; a feeder that started again is taken at once and counted as a restart, a
    host that started again once RESTART_MS (1000) passed with nothing accepted; no honest datagram is refused for a late
    tick, a slow network or a lost one. cl_order's edges, and a seeded corpus, against clfeed.order and a rule written here.
  - STALE_MS (500), per slot: a periodic slot absent from the last datagram stays fresh with its last value until
    STALE_MS after it was last present, then is not fresh and holds 0; with no datagram accepted for STALE_MS the
    state is NO DATA, the zeroed state.
  - The hazard's own rule: the telltale follows the last accepted datagram's hazard slot, with no age bound (the
    backstop and STALE_MS keep it), and goes grey as soon as a datagram comes without it.
  - The needle: snapped to the speed when the speed becomes fresh or higher (never below it), eased down to a lower one
    per ms in integers (each ms a fiftieth of the distance, truncated, at least one tenth of a km/h), the same however the ms are split into calls;
    it never passes its target and settles from anywhere in the display range within 300 ms; hidden (0) while the
    speed is not fresh or under NO DATA.
  - A call with a clock earlier than one seen before is taken at the latest time seen.
  - Streams of datagrams driven through the step reach the renderer's goldens: each datagram golden as just
    accepted, and the stale slot, "feeder alive, stack frozen" and no data as a stream makes them, byte for byte at
    320 x 120 and by the manifest's sha256 at 1920 x 1080.
  - A reference model written here, held to the C on a seeded corpus of streams (good and malformed datagrams, seq
    runs, repeats, restarts, gaps, a clock that steps back, ticks).
- cluster-sim (cluster_sim.c), built here:
  - `--render-state FILE --dump PATH [--size WxH]`: one shot, no socket; FILE one 48-byte datagram taken as just
    accepted; the dump equals each golden at 320 x 120 and the manifest at the default 1920 x 1080; a datagram over the
    backstop draws the frozen golden; every refusal (sizes outside 320 x 120..16384 x 16384, a FILE that is not one
    datagram or is dropped, a missing or repeated option, both modes at once) exits 2 and writes nothing; a dump
    that cannot be written exits 1.
  - `--listen 127.0.0.1 --port PORT`: UDP from loopback only, on an ephemeral port this file chooses (never 7190),
    through cl_feed_step; it prints `cluster-sim: ready` once bound and, at SIGTERM, ticks to its clock, writes
    `--dump`, prints the counts and exits 0. Datagrams sent here, and by `feed.py play`, drive it to the stale-slot
    and frozen goldens; an empty and an oversized datagram are counted as length drops; `--frames DIR` writes the
    first frame as no data and stops at `--max-frames`; with frames far slower than the datagrams every datagram is
    still stepped; with no `--period-ms` a second holds more frames than one a 300 ms period gives; a frame held up
    past several periods is not followed by the missed ones back to back, nor the catching-up frame by the next;
    `--seconds` ends the run with the dump, no earlier than its seconds and, with a 60000 ms period, within a margin
    of them, long before the next frame would be due; a dump or a frame that cannot be written exits 1 with one
    counts line. The socket is bound to ADDR itself (127.0.0.2 takes no datagram sent to 127.0.0.1), and addresses
    outside loopback are refused, each refusal case run on an ephemeral port with `--seconds 1`, as are a number
    with a character just above or below '0'..'9', `--frames` naming a regular file or a device and
    `--max-frames 0` beside an existing directory.
- The build: gcc with the design's flags (-std=c99 -Wall -Wextra -ffp-contract=off, -lm) and -Werror
  -Wpedantic, at -O0, at -O2, and at -O1 under -fsanitize=address,undefined -fno-sanitize-recover=all where gcc links
  and runs it, into pytest's temporary directory. The step's C reads no clock and calls no socket or Screen function;
  only cluster_sim.c reads CLOCK_MONOTONIC.

Nothing here is a result: the values are simulated vehicle values a datagram can carry, and every number is a
design value of sdv/cluster.

What this does NOT show: the QNX back end and its build, that a display shows these pixels, any timing (the UDP
tests' sleeps are margins, not figures), the feeder on the Orin, and any safety property: the cluster judges nothing.

The C half needs gcc on Linux (WSL Ubuntu-24.04 or CI's tooling job); without it those tests skip, and under
SDV_REQUIRE_GEN=1 they fail instead. The sanitizer builds alone skip where gcc does not link and run them, under
SDV_REQUIRE_GEN=1 too: their runtimes are not on every machine. The UDP tests also need Linux.
"""
import hashlib
import os
import random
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
RENDER = HERE / "fixtures" / "cluster" / "render"
MANIFEST = RENDER / "manifest-1920x1080.sha256"
REQUIRE_ENV = "SDV_REQUIRE_GEN"

_saved = sys.dont_write_bytecode
sys.dont_write_bytecode = True
if str(CLUSTER) not in sys.path:
    sys.path.insert(0, str(CLUSTER))
import clfeed as cf  # noqa: E402
from cluster_runs import Runs  # noqa: E402

sys.dont_write_bytecode = _saved

CL2B_FILES = ("cl_step.h", "cl_step.c", "cluster_sim.c")
STALE_MS = 500          # design values: cl_step.h's CL_STALE_MS, CL_RESTART_MS and CL_NEEDLE_EASE_MS
RESTART_MS = 1000
TAKEOVER_MS = 250       # CL_TAKEOVER_MS
EASE_MS = 50
SEND_MS = 100           # both feeders' tick, and the backup sender's
MS = 1_000_000
SETTLE_MS = 300         # the needle settles from anywhere in the display range within this
ORDER = 11              # CL_DROP_ORDER: CL_DROP_COUNT, the first number after cl_feed.h's drop rules
DROPS = 12              # CL_STEP_DROPS
HELD = DROPS            # CL_STEP_HELD
SMALL = (320, 120)
FULL = (1920, 1080)
FEED_PORT = 7190

SLOTS = ("v", "a_x", "steer", "gear", "hazard", "ctl_v")
V, AX, STEER, GEAR, HAZARD, CTL = range(6)
VALUES = ("speed_kmh10", "ctl_kmh10", "ax_cms2", "steer_d10", "gear", "hazard", "needle_kmh10")
SLOT_VALUE = {V: "speed_kmh10", AX: "ax_cms2", STEER: "steer_d10", GEAR: "gear", HAZARD: "hazard", CTL: "ctl_kmh10"}
DROP_NAMES = dict((code, name) for name, code in cf.DROP_CODES.items())
DROP_NAMES[ORDER] = "order"

MOVING = dict(v=13.5, a_x=0.85, steer=6.5, gear=3, hazard=0)
# The renderer's goldens a datagram gives as just accepted (tests/fixtures/cluster/render/states.txt), by name: t_ms
# and the datagram's slots.
DATAGRAM_GOLDENS = (
    ("parked-n", 0, dict(v=0.0, a_x=0.0, steer=0.0, gear=0, hazard=0)),
    ("moving-d", 0, MOVING),
    ("reversing-r", 0, dict(v=-1.75, a_x=-0.4, steer=-12.0, gear=-1, hazard=0)),
    ("hazard-lit", 0, dict(MOVING, hazard=1)),
    ("hazard-dark", 500, dict(MOVING, hazard=1)),
    ("stale-steer", 0, dict(v=13.5, a_x=0.85, gear=3, hazard=0)),
    ("set-speed", 0, dict(MOVING, ctl_v=15.0)),
    ("frozen", 0, dict(hazard=1)),
)
DUMP_GOLDENS = tuple(g for g in DATAGRAM_GOLDENS if g[1] == 0)


def dg(seq=1, age_ms=0, **slots):
    return cf.encode(seq, 0, age_ms=age_ms, **slots)


def patch(buf, at, value):
    b = bytearray(buf)
    b[at] = value
    return bytes(b)


def zero_state():
    return {"mode": 0, "present": (0,) * 6, "fresh": (0,) * 6, **{k: 0 for k in VALUES}}


def feed_state(buf):
    """The state clfeed (and cl_feed.c) gives a datagram as just accepted."""
    s = cf.state_from_feed(cf.decode(buf))
    st = {"mode": s.mode, "present": tuple(int(b) for b in s.present), "fresh": tuple(int(b) for b in s.fresh)}
    for k in VALUES:
        st[k] = getattr(s, k)
    return st


def malformed():
    """One datagram for each drop rule of cl_feed_decode, by its number, as cl_feed.h orders them."""
    good = dg(seq=7, **MOVING)
    haz = dg(seq=7, hazard=1)
    seq0 = bytearray(good)
    seq0[8:16] = bytes(8)
    out = {
        1: [good[:47], good + b"\x00", b""],
        2: [b"QCF2" + good[4:]],
        3: [patch(good, 4, 2)],
        4: [patch(good, 5, good[5] | 0x40), patch(good, 5, good[5] | 0x80)],
        5: [patch(good, 47, 1), patch(good, 42, 0x80)],
        6: [patch(dg(seq=7, a_x=1.0), 24, 1), patch(haz, 40, 1)],
        7: [patch(haz, 6, 5)],
        8: [cf.pack_bits(7, 0, v_bits=0x7F800000), cf.pack_bits(7, 0, steer_bits=0x7FC00000)],
        9: [patch(haz, 41, 2)],
        10: [bytes(seq0)],
    }
    for code, bufs in out.items():
        for b in bufs:
            assert cf.drop_reasons(b)[:1] == [DROP_NAMES[code]], (code, b.hex())
    return out


# ============================================================ the reference model

def ease(pos, target, ms):
    """The needle's per-ms rule: up at once, down each ms by a fiftieth of the distance, truncated, at least 1."""
    pos = max(pos, target)
    while ms > 0 and pos != target:
        pos -= max((pos - target) // EASE_MS, 1)
        ms -= 1
    return pos


def order(last_seq, last_mono, waited, seq, mono):
    """cl_step.h's order rule, written here apart from cl_step.c and clfeed.py: "next", "restart" or "drop"."""
    if waited >= RESTART_MS:
        return "next" if seq > last_seq and mono >= last_mono else "restart"
    on = mono - last_mono                                     # ns, the sender's clock between the two
    if on < 0 or on >= (waited + RESTART_MS + 1) * MS:        # sent before, or by a host whose clock is not this one's
        return "drop"
    if seq > last_seq:                                        # more than the ticks between, the one under way and one: another run
        return "drop" if (seq - last_seq - 2) * SEND_MS * MS > on else "next"
    return "restart" if on and waited >= TAKEOVER_MS else "drop"       # sooner it is a second sender beside the first


class Model:
    """The feed step as the design states it, written here apart from cl_step.c."""

    def __init__(self):
        self.now = 0
        self.have = False
        self.last_seq = 0
        self.last_mono = 0
        self.last_ms = 0
        self.last_present = [0] * 6
        self.refreshed = [None] * 6         # the ms each slot was last present, None: never
        self.held = [0] * 6                 # each slot's value as last present
        self.needle_ms = 0
        self.accepted = 0
        self.restarts = 0
        self.drops = [0] * DROPS
        self.st = zero_state()

    def _clock(self, now):
        self.now = max(self.now, now)
        return self.now

    def _visible(self):
        return self.st["mode"] == 1 and self.st["fresh"][V] == 1

    def _advance(self, now):
        if now > self.needle_ms:
            if self._visible():
                self.st["needle_kmh10"] = ease(self.st["needle_kmh10"], self.st["speed_kmh10"], now - self.needle_ms)
            self.needle_ms = now
        self._view(now)

    def _view(self, now):
        was = self._visible()
        if not self.have or now - self.last_ms >= STALE_MS:
            self.st = zero_state()
            return
        st = dict(self.st)
        st["mode"] = 1
        st["present"] = tuple(self.last_present)
        fresh = []
        for s in range(6):
            if s == HAZARD:
                fresh.append(self.last_present[s])
            else:
                r = self.refreshed[s]
                fresh.append(int(r is not None and now - r < STALE_MS))
        st["fresh"] = tuple(fresh)
        for s, k in SLOT_VALUE.items():
            on = st["present"][s] if s == HAZARD else st["fresh"][s]
            st[k] = self.held[s] if on else 0
        if not st["fresh"][V]:
            st["needle_kmh10"] = 0
        elif not was or st["needle_kmh10"] < st["speed_kmh10"]:
            st["needle_kmh10"] = st["speed_kmh10"]
        self.st = st

    def feed(self, now, buf):
        now = self._clock(now)
        self._advance(now)
        reasons = cf.drop_reasons(buf)
        if reasons:
            code = cf.DROP_CODES[reasons[0]]
            self.drops[code] += 1
            return code
        f = cf.decode(buf)
        if self.have:
            what = order(self.last_seq, self.last_mono, now - self.last_ms, f.seq, f.mono_ns)
            if what == "drop":
                self.drops[ORDER] += 1
                return ORDER
            self.restarts += what == "restart"
        s = feed_state(buf)
        for i in range(6):
            self.last_present[i] = s["present"][i]
            if s["present"][i]:
                self.refreshed[i] = now
                self.held[i] = s[SLOT_VALUE[i]]
        self.have, self.last_seq, self.last_mono, self.last_ms = True, f.seq, f.mono_ns, now
        self.accepted += 1
        self._view(now)
        return 0

    def tick(self, now):
        self._advance(self._clock(now))
        return 0

    def snap(self, code):
        st = self.st
        return [code, st["mode"], *st["present"], *st["fresh"], *(st[k] for k in VALUES), self.accepted,
                self.restarts, *self.drops]


def parse_snap(line):
    """A driver reply: (code, state, accepted, restarts, drops)."""
    w = [int(x) for x in line.split()]
    assert len(w) == 1 + 20 + 2 + DROPS, line
    st = {"mode": w[1], "present": tuple(w[2:8]), "fresh": tuple(w[8:14])}
    for k, x in zip(VALUES, w[14:21]):
        st[k] = x
    return w[0], st, w[21], w[22], w[23:]


# ============================================================ the C build

CFLAGS = ("-std=c99", "-Wall", "-Wextra", "-ffp-contract=off")       # the design's
STRICT = ("-Werror", "-Wpedantic")
SAN = ("-O1", "-fsanitize=address,undefined", "-fno-sanitize-recover=all")

# The driver: one command per stdin line, one reply line each. A snapshot is the call's result, the 20 integers of
# cl_state (mode, present[6], fresh[6], speed_kmh10 ctl_kmh10 ax_cms2 steer_d10 gear hazard needle_kmh10), then
# accepted, restarts and drops[CL_STEP_DROPS].
#   init | zero              cl_step_init, or a cl_step zeroed by memset; a snapshot
#   feed NOW HEX             cl_feed_step with the bytes (HEX "-": none); a snapshot
#   live NOW FROM HEX        cl_feed_step_live, from the sender FROM; a snapshot
#   take NOW FROM S M        cl_run_take's result for the step's run
#   feednull NOW             cl_feed_step with buf NULL and len 0; a snapshot
#   tick NOW                 cl_tick; a snapshot
#   render OUT W H T         cl_render of the step's state at t_ms T into a W x H canvas, as a PPM to OUT
#   dump OUT W H             cl_dump_ppm of the step's state to OUT
#   consts                   CL_STALE_MS CL_RESTART_MS CL_NEEDLE_EASE_MS CL_DROP_ORDER CL_STEP_DROPS CL_DROP_COUNT CL_SEND_MS
#   order LS LM W S M        cl_order's result for the last seq and mono_ns, the ms waited, the seq and the mono_ns
DRIVER_C = r"""
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "cl_feed.h"
#include "cl_render.h"
#include "cl_state.h"
#include "cl_step.h"

static cl_step ctx;

static void snap(int code)
{
	const cl_state *s = &ctx.state;
	int i;

	printf("%d %d", code, (int)s->mode);
	for (i = 0; i < CL_SLOT_COUNT; i++)
		printf(" %d", (int)s->present[i]);
	for (i = 0; i < CL_SLOT_COUNT; i++)
		printf(" %d", (int)s->fresh[i]);
	printf(" %ld %ld %ld %ld", (long)s->speed_kmh10, (long)s->ctl_kmh10, (long)s->ax_cms2, (long)s->steer_d10);
	printf(" %d %d %ld", (int)s->gear, (int)s->hazard, (long)s->needle_kmh10);
	printf(" %" PRIu64 " %" PRIu64, ctx.accepted, ctx.restarts);
	for (i = 0; i < CL_STEP_DROPS; i++)
		printf(" %" PRIu64, ctx.drops[i]);
	printf("\n");
}

static int hexval(int c)
{
	if (c >= '0' && c <= '9')
		return c - '0';
	if (c >= 'a' && c <= 'f')
		return c - 'a' + 10;
	return -1;
}

static int render_to(const char *out, int w, int h, uint64_t t)
{
	cl_canvas c;
	FILE *f;
	int r;

	c.pixels = malloc((size_t)w * (size_t)h * sizeof *c.pixels);
	if (!c.pixels)
		return -1;
	c.width = w;
	c.height = h;
	c.stride = w;
	r = cl_render(&c, &ctx.state, t);
	f = fopen(out, "wb");
	if (!f)
		r = -1;
	else {
		if (r == 0)
			r = cl_ppm_write(f, &c);
		if (fclose(f) != 0)
			r = -1;
	}
	free(c.pixels);
	return r;
}

int main(void)
{
	static char line[8192];
	unsigned char buf[256];

	cl_step_init(&ctx);
	while (fgets(line, sizeof line, stdin)) {
		char *cmd = strtok(line, " \n");

		if (!cmd)
			return 3;
		if (!strcmp(cmd, "init")) {
			cl_step_init(&ctx);
			snap(0);
		} else if (!strcmp(cmd, "zero")) {
			memset(&ctx, 0, sizeof ctx);
			snap(0);
		} else if (!strcmp(cmd, "feed") || !strcmp(cmd, "live")) {
			int live = cmd[0] == 'l';
			uint64_t now = strtoull(strtok(NULL, " \n"), NULL, 10);
			uint64_t from = live ? strtoull(strtok(NULL, " \n"), NULL, 10) : 0;
			char *hx = strtok(NULL, " \n");
			size_t n = 0;

			if (strcmp(hx, "-") != 0) {
				size_t k = strlen(hx);

				if (k % 2 || k / 2 > sizeof buf)
					return 4;
				for (n = 0; n < k / 2; n++) {
					int hi = hexval(hx[2 * n]), lo = hexval(hx[2 * n + 1]);

					if (hi < 0 || lo < 0)
						return 4;
					buf[n] = (unsigned char)(hi * 16 + lo);
				}
			}
			snap(live ? cl_feed_step_live(&ctx, now, from, buf, n) : cl_feed_step(&ctx, now, buf, n));
		} else if (!strcmp(cmd, "feednull")) {
			uint64_t now = strtoull(strtok(NULL, " \n"), NULL, 10);

			snap(cl_feed_step(&ctx, now, NULL, 0));
		} else if (!strcmp(cmd, "tick")) {
			uint64_t now = strtoull(strtok(NULL, " \n"), NULL, 10);

			cl_tick(&ctx, now);
			snap(0);
		} else if (!strcmp(cmd, "render")) {
			char *out = strtok(NULL, " \n");
			int w = atoi(strtok(NULL, " \n")), h = atoi(strtok(NULL, " \n"));
			uint64_t t = strtoull(strtok(NULL, " \n"), NULL, 10);

			printf("%s\n", render_to(out, w, h, t) == 0 ? "ok" : "fail");
		} else if (!strcmp(cmd, "dump")) {
			char *out = strtok(NULL, " \n");
			int w = atoi(strtok(NULL, " \n")), h = atoi(strtok(NULL, " \n"));
			FILE *f = fopen(out, "wb");
			int r = f ? cl_dump_ppm(f, &ctx.state, w, h) : -1;

			if (f && fclose(f) != 0)
				r = -1;
			printf("%s\n", r == 0 ? "ok" : "fail");
		} else if (!strcmp(cmd, "consts")) {
			printf("%d %d %d", CL_STALE_MS, CL_RESTART_MS, CL_NEEDLE_EASE_MS);
			printf(" %d %d %d %d\n", CL_DROP_ORDER, CL_STEP_DROPS, CL_DROP_COUNT, CL_SEND_MS);
		} else if (!strcmp(cmd, "take")) {
			uint64_t a[4];
			int i;

			for (i = 0; i < 4; i++)
				a[i] = strtoull(strtok(NULL, " \n"), NULL, 10);
			printf("%d\n", cl_run_take(&ctx.run, a[0], a[1], a[2], a[3]));
		} else if (!strcmp(cmd, "order")) {
			uint64_t a[5];
			int i;

			for (i = 0; i < 5; i++)
				a[i] = strtoull(strtok(NULL, " \n"), NULL, 10);
			printf("%d\n", cl_order(a[0], a[1], a[2], a[3], a[4]));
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
        pytest.fail("%s=1 and an input of the cluster step tests is missing: %s" % (REQUIRE_ENV, what), pytrace=False)
    if value not in (None, "", "0"):
        pytest.fail("%s is %r: it is 1, or unset (a mistyped switch must not read as off)" % (REQUIRE_ENV, value),
                    pytrace=False)
    pytest.skip(what)


def _gcc():
    gcc = shutil.which("gcc")
    if gcc is None or not sys.platform.startswith("linux"):
        _missing("needs gcc on Linux: runs in WSL and in CI's tooling job")
    return gcc


def _compile(args):
    return subprocess.run(args, capture_output=True, text=True, timeout=300)


def _sanitizers_run(gcc, d):
    """Whether gcc here links a program under SAN and it runs clean: the runtimes are not on every machine."""
    src, exe = d / "san-probe.c", d / "san-probe"
    src.write_text("#include <stdlib.h>\n\nint main(void)\n{\n\tchar *p = malloc(4);\n\n\tif (!p)\n\t\treturn 1;\n"
                   "\tp[0] = 0;\n\tfree(p);\n\treturn 0;\n}\n", encoding="ascii")
    if _compile([gcc, *CFLAGS, *SAN, "-o", str(exe), str(src)]).returncode != 0:
        return False
    r = subprocess.run([str(exe)], capture_output=True, text=True, timeout=60)
    return r.returncode == 0 and not r.stderr


def _opts(request, gcc, d):
    if request.param == "san":
        if not _sanitizers_run(gcc, d):
            pytest.skip("gcc here does not link and run -fsanitize=address,undefined")
        return SAN
    return (request.param,)


def build_driver(gcc, d, *opts):
    src = d / "driver.c"
    src.write_text(DRIVER_C, encoding="ascii")
    out = d / "driver"
    r = _compile([gcc, *CFLAGS, *STRICT, *opts, "-I", str(CLUSTER), "-o", str(out), str(src),
                  str(CLUSTER / "cl_step.c"), str(CLUSTER / "cl_feed.c"), str(CLUSTER / "cl_render.c"), "-lm"])
    assert r.returncode == 0 and not r.stderr, r.stderr
    return str(out)


def build_sim(gcc, d, *opts):
    out = d / "cluster-sim"
    r = _compile([gcc, *CFLAGS, *STRICT, *opts, "-I", str(CLUSTER), "-o", str(out), str(CLUSTER / "cluster_sim.c"),
                  str(CLUSTER / "cl_step.c"), str(CLUSTER / "cl_feed.c"), str(CLUSTER / "cl_render.c"), "-lm"])
    assert r.returncode == 0 and not r.stderr, r.stderr
    return str(out)


@pytest.fixture(scope="module", params=["-O0", "-O2", "san"])
def driver(request, tmp_path_factory):
    gcc = _gcc()
    d = tmp_path_factory.mktemp("clstep-" + request.param.lstrip("-"))
    return build_driver(gcc, d, *_opts(request, gcc, d))


@pytest.fixture(scope="module", params=["-O2", "san"])
def sim(request, tmp_path_factory):
    gcc = _gcc()
    d = tmp_path_factory.mktemp("clsim-" + request.param.lstrip("-"))
    return build_sim(gcc, d, *_opts(request, gcc, d))


@pytest.fixture(scope="module")
def sim_o2(tmp_path_factory):
    """The -O2 build alone, for the tests that run it live over UDP."""
    if not sys.platform.startswith("linux"):
        _missing("the UDP tests need Linux")
    gcc = _gcc()
    return build_sim(gcc, tmp_path_factory.mktemp("clsim-live"), "-O2")


def run(driver, lines):
    r = subprocess.run([driver], input="".join(ln + "\n" for ln in lines), capture_output=True, text=True, timeout=600)
    assert r.returncode == 0 and not r.stderr, (r.returncode, r.stderr)
    out = r.stdout.split("\n")
    assert out[-1] == "" and len(out) == len(lines) + 1, r.stdout[-500:]
    return out[:-1]


def feed(now, buf):
    return "feed %d %s" % (now, buf.hex() if buf else "-")


def tick(now):
    return "tick %d" % now


def steps(driver, events):
    """Run events through one fresh step: a list of (code, state, accepted, restarts, drops), one per event."""
    return [parse_snap(ln) for ln in run(driver, ["init"] + list(events))[1:]]


def last_state(driver, events):
    return steps(driver, events)[-1][1]


def render_after(driver, out, events, t=0, size=SMALL):
    w, h = size
    lines = run(driver, ["init"] + list(events) + ["render %s %d %d %d" % (out, w, h, t)])
    assert lines[-1] == "ok"
    return Path(out).read_bytes()


def manifest():
    return {m.group(2): m.group(1) for m in re.finditer(r"(?m)^([0-9a-f]{64})  ([a-z-]+)-1920x1080\.ppm$",
                                                         MANIFEST.read_text(encoding="ascii"))}


def _mismatch(tmp_path_factory, name, data):
    d = tmp_path_factory.mktemp("step-mismatch")
    (d / name).write_bytes(data)
    return str(d / name)


# ============================================================ the step's constants and interface

def test_the_constants_are_the_design_values_and_order_follows_the_decode_s_rules(driver):
    assert run(driver, ["consts"]) == ["%d %d %d %d %d %d %d" % (STALE_MS, RESTART_MS, EASE_MS, ORDER, DROPS, 11, SEND_MS)]


def test_cl_step_h_declares_the_specification_s_calls():
    words = " ".join((CLUSTER / "cl_step.h").read_text(encoding="ascii").split())
    for decl in ("void cl_step_init(cl_step *ctx);",
                 "int cl_feed_step(cl_step *ctx, uint64_t now_ms, const unsigned char *buf, size_t len);",
                 "void cl_tick(cl_step *ctx, uint64_t now_ms);",
                 "int cl_order(uint64_t last_seq, uint64_t last_mono_ns, uint64_t waited_ms, uint64_t seq, uint64_t mono_ns);",
                 "cl_state state;", "uint64_t accepted;", "uint64_t restarts;", "uint64_t drops[CL_STEP_DROPS];"):
        assert decl in words, decl


def test_a_new_step_and_a_zeroed_one_are_no_data_and_stay_so_without_a_datagram(driver):
    for start in ("init", "zero"):
        got = [parse_snap(ln) for ln in run(driver, [start, tick(0), tick(499), tick(10 ** 6)])]
        for code, st, acc, rs, dr in got:
            assert (code, st, acc, rs, dr) == (0, zero_state(), 0, 0, [0] * DROPS), start


# ============================================================ the decode and the drop counters

def test_each_drop_rule_is_counted_under_its_number_and_changes_nothing_else(driver):
    for code, bufs in malformed().items():
        for buf in bufs:
            got = steps(driver, [feed(10, buf)])
            c, st, acc, rs, dr = got[0]
            want = [0] * DROPS
            want[code] = 1
            assert (c, st, acc, rs, dr) == (code, zero_state(), 0, 0, want), (code, buf.hex())


def test_a_drop_leaves_a_live_state_as_it_was_and_every_rule_counts_apart(driver):
    good = dg(seq=1, **MOVING)
    events, want = [feed(0, good)], [0] * DROPS
    for code, bufs in malformed().items():
        for buf in bufs:
            events.append(feed(10, buf))
            want[code] += 1
    events.append("feednull 10")
    want[1] += 1
    got = steps(driver, events)
    for _c, st, acc, _rs, _dr in got[1:]:
        assert st == feed_state(good) and acc == 1
    assert got[-1][0] == 1 and got[-1][4] == want


def test_a_dropped_datagram_is_no_datagram_for_no_data(driver):
    good = dg(seq=1, **MOVING)
    bad = patch(dg(seq=2, **MOVING), 4, 2)
    got = steps(driver, [feed(0, good), feed(300, bad), feed(499, bad), feed(500, bad)])
    assert got[2][1]["mode"] == 1 and got[3][1] == zero_state() and got[3][4][3] == 3


# ============================================================ the order rule and RESTART_MS

def test_a_seq_not_above_the_last_accepted_is_dropped_and_counted_as_order(driver):
    """Of the same stamp: a repeat, or no honest one. The seq is compared over its 64 bits."""
    top = 2 ** 64 - 1
    got = steps(driver, [feed(0, dg(seq=top - 2, **MOVING)), feed(100, dg(seq=top - 2, v=1.0)), feed(200, dg(seq=4, v=1.0)),
                         feed(300, dg(seq=top - 1, v=2.0)), feed(400, dg(seq=2 ** 63, v=3.0)),
                         feed(450, dg(seq=top, v=4.0)), feed(460, dg(seq=2 ** 32 - 1, v=5.0))])
    assert [g[0] for g in got] == [0, ORDER, ORDER, 0, ORDER, 0, ORDER]
    assert got[-1][4][ORDER] == 4 and got[-1][2] == 3 and got[-1][3] == 0
    assert got[2][1]["speed_kmh10"] == feed_state(dg(**MOVING))["speed_kmh10"], "a dropped datagram changes nothing"
    assert got[3][1]["speed_kmh10"] == 72 and got[5][1]["speed_kmh10"] == 144


def test_restart_ms_with_nothing_accepted_takes_a_lower_seq_as_a_feeder_restart(driver):
    got = steps(driver, [feed(1000, dg(seq=900, **MOVING)), feed(1999, dg(seq=1, v=1.0)),
                         feed(2000, dg(seq=1, v=1.0)), feed(2001, dg(seq=1, v=2.0)), feed(2100, dg(seq=2, v=2.0))])
    assert [g[0] for g in got] == [0, ORDER, 0, ORDER, 0]
    assert got[2][3] == 1 and got[-1][3] == 1 and got[-1][2] == 3
    assert got[2][1]["mode"] == 1 and got[2][1]["speed_kmh10"] == 36


def test_the_restart_gap_counts_from_the_last_accepted_datagram_not_from_a_dropped_one(driver):
    got = steps(driver, [feed(0, dg(seq=50, **MOVING)), feed(600, dg(seq=3, v=1.0)), feed(999, dg(seq=3, v=1.0)),
                         feed(1000, dg(seq=3, v=1.0))])
    assert [g[0] for g in got] == [0, ORDER, ORDER, 0] and got[-1][3] == 1
    assert got[1][1] == zero_state(), "between STALE_MS and RESTART_MS the cluster shows NO DATA and still drops it"


def test_a_higher_seq_after_a_long_gap_is_no_restart(driver):
    got = steps(driver, [feed(0, dg(seq=5, **MOVING)), feed(5000, dg(seq=6, **MOVING))])
    assert [g[0] for g in got] == [0, 0] and got[-1][3] == 0 and got[-1][1]["mode"] == 1


# ============================================================ one run at a time: the datagram's own clock

UP = 3_600_000          # the sending host has been up this long, in ms, when a case starts


def sent(seq, up_ms, **slots):
    """A datagram stamped with the sending host's own clock, as both feeders stamp it."""
    return cf.encode(seq, round(up_ms * MS), **slots)


def feeder(t0, t1, up, seq=1, v=1.0):
    """One feeder's datagrams from t0 up to t1, one per tick: (when each comes, the datagram)."""
    return [(t, sent(seq + k, up + t, v=v)) for k, t in enumerate(range(t0, t1, SEND_MS))]


def live(now, sender, buf):
    return "live %d %d %s" % (now, sender, buf.hex())


def play(driver, *streams, live=False):
    """The streams through one step in the order of time: for each stream its results, and the last state. With live each
    stream is one sender's, by cl_feed_step_live."""
    flat = sorted((t, i, buf) for i, st in enumerate(streams) for t, buf in st)
    got = steps(driver, ["live %d %d %s" % (t, i + 1, buf.hex()) if live else feed(t, buf) for t, i, buf in flat])
    out = [[] for _ in streams]
    for (_t, i, _b), g in zip(flat, got):
        out[i].append(g[0])
    return out, got


def test_one_late_datagram_of_the_feeders_earlier_run_is_dropped_and_the_running_one_goes_on(driver):
    before, now = feeder(0, 5000, UP, v=120 / 3.6), feeder(5200, 11000, UP, v=30 / 3.6)
    late = [(9020, sent(51, UP + 5000, v=120 / 3.6))]
    (old, new, one), got = play(driver, before, now, late)
    assert set(old) == {0} and set(new) == {0}, "every datagram of the running feeder is taken"
    assert one == [ORDER]
    assert {g[1]["speed_kmh10"] for g in got[len(before):]} == {300}, "the earlier run's speed is never drawn"


@pytest.mark.parametrize("call", ["step", "live"])
@pytest.mark.parametrize("down", [30, 100, 149, 150, 200, 249, 250, 300, 399])
def test_a_feeder_that_started_again_is_taken_within_the_stale_time_and_counted_as_a_restart(driver, down, call):
    """down: from the old one's last datagram to the new one's first."""
    old, new = feeder(0, 5000, UP, v=10.0), feeder(4900 + down, 6500, UP, v=20.0)
    (was, now), got = play(driver, old, new, live=call == "live")
    skipped = sum(t - 4900 < TAKEOVER_MS for t, _b in new)
    assert set(was[2:]) == {0} and now == [ORDER] * skipped + [0] * (len(new) - skipped) and got[-1][3] == 1
    taken = [t for (t, _b), r in zip(new, now) if r == 0][0]
    assert taken - 4900 < max(down + 1, TAKEOVER_MS + SEND_MS) < STALE_MS
    assert all(g[1]["mode"] == 1 for g in got[2:]) and got[len(old) + skipped][1]["speed_kmh10"] == 720


def ticks(t0, t1, up, every, seq, v):
    """One feeder's datagrams at a tick of its own."""
    return [(t, sent(seq + k, up + t, v=v)) for k, t in enumerate(range(t0, t1, every))]


@pytest.mark.parametrize("every", [20, 50, 70, 100, 130, 200])
@pytest.mark.parametrize("seq", [1, 25, 33, 5000])
def test_a_second_feeder_beside_a_running_one_never_shows_nor_when_it_stops(driver, every, seq):
    """On the same host. Its seq is below, near or far above the running one's, and at some ticks runs through it."""
    first, second = feeder(0, 9000, UP, v=8.0), ticks(3050, 6000, UP, every, seq, 33.0)
    (one, two), got = play(driver, first, second, live=True)
    assert one[:1] == [HELD] and set(one[1:]) == {0} and set(two) == {ORDER} and got[-1][3] == 0
    assert {g[1]["speed_kmh10"] for g in got[1:]} == {288}


def stalled(streams, start, ms):
    """The datagrams that come while the reader stalls, all read at its end, in the order they came."""
    flat = sorted((t, i, buf) for i, st in enumerate(streams, 1) for t, buf in st)
    return [(start + ms if start < t < start + ms else t, i, buf) for t, i, buf in flat]


@pytest.mark.parametrize("every", [20, 50, 100, 130])
@pytest.mark.parametrize("seq", [1, 5000])
@pytest.mark.parametrize("ms", [260, 300, 450, 900, 1300])
def test_a_reader_that_stalls_with_two_senders_waiting_goes_on_with_the_one_it_followed(driver, every, seq, ms):
    """What is drawn is the state once everything that waited is read. After RESTART_MS a run is proved again first."""
    for start in range(4000, 4100, 7):
        flat = stalled([feeder(0, 9000, UP, v=8.0), ticks(3050, 9000, UP, every, seq, 33.0)], start, ms)
        got = steps(driver, [live(t, i, b) for t, i, b in flat])
        drawn = [(flat[k][0], g[1]["speed_kmh10"]) for k, g in enumerate(got) if k + 1 == len(flat) or flat[k + 1][0] > flat[k][0]]
        assert {v for t, v in drawn[1:] if t < start or t > start + ms + 2 * SEND_MS} == {288}, start
        assert {v for _t, v in drawn[1:]} <= ({288} if ms < RESTART_MS else {288, 0}), start


def beside(phase, every, below, stall, lost):
    """[(when read, sender, seq, mono_ns)]: a feeder, a second one beside it whose seq is `below` its own, a reader that stalls
    for stall ms from 1000 on, and `lost` datagrams of the first one in a row before or in the stall."""
    one = [(phase + k * SEND_MS, 1, 500 + k) for k in range(30) if not 0 <= k - 9 < lost]
    two = [(t, 2, 506 + k - below) for k, t in enumerate(range(503, 3000, every))]
    return [(1000 + stall if 1000 < t < 1000 + stall else t, i, seq, UP + t * MS) for t, i, seq in sorted(one + two)]


@pytest.mark.parametrize("lost", [0, 1, 2, 3])
def test_beside_a_second_feeder_no_stall_of_the_reader_draws_it_and_after_a_loss_the_first_is_back_with_its_next(driver, lost):
    """At each place of the stall in the feeder's tick. What was read is drawn after a pass, never inside one."""
    most = 0
    for stall in (0, 100, 200, 260, 300, 400, 500, 600):
        for every in (20, 50, SEND_MS):
            lines, plan = [], []
            for phase in range(0, SEND_MS, 5):
                for below in (1, 60, 300):
                    seq = beside(phase, every, below, stall, lost)
                    lines += ["init"] + ["take %d %d %d %d" % x for x in seq]
                    plan.append(seq)
            got = iter(int(x.split()[0]) for x in run(driver, lines))
            for seq in plan:
                next(got)
                drawn, wrong = None, 0
                for k, (t, sender, _seq, _ns) in enumerate(seq):
                    if next(got) in (0, 1):
                        drawn = sender
                    after = seq[k + 1][0] if k + 1 < len(seq) else t
                    if drawn == 2 and after > t and t >= 500:
                        wrong += after - t
                assert drawn == 1
                most = max(most, wrong)
    assert most == max(0, (lost + 1) * SEND_MS - TAKEOVER_MS), "the first one's next datagram ends it"


@pytest.mark.parametrize("every", [20, 50, 100])
def test_a_feeder_whose_datagrams_were_lost_for_a_while_takes_its_place_back_with_its_next_one(driver, every):
    one = [(t, b) for t, b in feeder(0, 9000, UP, v=8.0) if not 4000 < t < 4600]
    (first, _two), got = play(driver, one, ticks(3050, 9000, UP, every, 1, 33.0), live=True)
    assert set(first[1:]) == {0} and got[-1][3] == (0 if every == 20 else 2), "at 20 ms its seq is too far ahead for its clock"
    assert got[-1][1]["speed_kmh10"] == 288


def test_a_late_datagram_of_the_feeder_that_ended_does_not_bring_it_back(driver):
    was, new = feeder(0, 4050, UP, v=8.0), feeder(4300, 6000, UP, v=33.0)
    late = [(4350, sent(len(was) + 1, UP + 4100, v=8.0)), (4351, sent(len(was) + 2, UP + 4200, v=8.0))]
    (_one, two, old), got = play(driver, was, new, [], live=True)
    assert set(two) == {0} and old == []
    got = steps(driver, [live(t, 1, b) for t, b in was] + [live(4300, 2, new[0][1])] + [live(t, 1, b) for t, b in late]
                + [live(t, 2, b) for t, b in new[1:]])[len(was):]
    assert [g[0] for g in got] == [0, ORDER, ORDER] + [0] * (len(new) - 1) and got[-1][3] == 1


@pytest.mark.parametrize("every", [50, 100, 130])
@pytest.mark.parametrize("seq", [1, 5000])
def test_when_the_first_of_two_feeders_stops_the_second_is_taken_and_the_first_shows_no_more(driver, every, seq):
    (one, two), got = play(driver, feeder(0, 5000, UP, v=8.0), ticks(3050, 9000, UP, every, seq, 33.0), live=True)
    assert set(one[1:]) == {0} and 0 in two and got[-1][3] == 1
    at = two.index(0)
    assert set(two[at:]) == {0} and 3050 + at * every - 4900 < (TAKEOVER_MS + every if seq == 1 else RESTART_MS + 2 * every)
    assert {g[1]["speed_kmh10"] for g in got[1:]} <= {288, 0, 1188}


def test_the_plain_step_refuses_a_second_feeder_whose_seq_is_below(driver):
    (one, two), got = play(driver, feeder(0, 6000, UP, v=8.0), feeder(1050, 6000, UP, v=33.0))
    assert set(one) == {0} and set(two) == {ORDER} and got[-1][3] == 0


def burst(t0, sent0, count, seq, v=33.0, gap_us=300):
    """`count` old datagrams of one tick each, the first sent at sent0, that come together from t0 on."""
    return [(t0 + k * gap_us // 1000, sent(seq + k, UP + sent0 + k * SEND_MS, v=v)) for k in range(count)]


@pytest.mark.parametrize("gap_us", [0, 300, 3000, 9000])
@pytest.mark.parametrize("quiet", [None, 1000, 1700, 30000])
def test_old_datagrams_that_come_together_into_a_silence_never_show(driver, quiet, gap_us):
    """quiet: since the last datagram of a run that was shown, or None at the start."""
    was = [] if quiet is None else feeder(0, 2000, UP, v=8.0)
    t0 = 40000 if quiet is None else 1900 + quiet
    old = burst(t0, t0 - 1600, 15, 21, gap_us=gap_us)
    end = [(t0 + 15 * gap_us // 1000 + k * 100, None) for k in range(12)]
    got = steps(driver, [live(t, 1, b) for t, b in was] + [live(t, 1, b) for t, b in old] + [tick(t) for t, _ in end])
    assert {g[0] for g in got[len(was):len(was) + 15]} == {HELD}
    assert {(g[1]["mode"], g[1]["speed_kmh10"]) for g in got[len(was):]} == {(0, 0)}
    assert got[-1][2] == max(0, len(was) - 1) and sum(got[-1][4]) == 0


@pytest.mark.parametrize("same", [True, False])
def test_a_feeder_that_sends_after_a_burst_of_old_datagrams_is_shown_with_its_second_and_they_are_not(driver, same):
    old, new = burst(5000, 3400, 15, 21), feeder(5060, 7000, UP, seq=36 if same else 1, v=8.0)
    got = steps(driver, [live(t, 1, b) for t, b in old] + [live(t, 1 if same else 2, b) for t, b in new])
    codes = [g[0] for g in got[15:]]
    assert codes.index(0) <= 3 and set(codes[codes.index(0):]) == {0}
    assert {g[1]["speed_kmh10"] for g in got} == {0, 288}


def test_a_real_start_shows_with_its_second_datagram_one_tick_later(driver):
    for t0, was in ((0, []), (60000, []), (9000, feeder(0, 5000, UP, v=33.0)), (9000, feeder(0, 5000, 7 * UP, v=33.0))):
        new = feeder(t0, t0 + 1500, UP, v=8.0)
        got = steps(driver, [live(t, 1, b) for t, b in was] + [live(t, 2, b) for t, b in new])[len(was):]
        assert [g[0] for g in got] == [HELD] + [0] * (len(new) - 1)
        assert got[0][1]["mode"] == 0 and got[1][1]["speed_kmh10"] == 288 and got[-1][3] == (1 if was else 0)


def test_a_run_whose_clock_runs_ahead_of_the_cluster_s_is_not_followed_on(driver):
    """Datagrams that were held up: the sender's clock went on faster than the cluster's since the run was taken."""
    was = feeder(0, 2000, UP, v=8.0)
    t0, seq = was[-1][0], len(was)
    got = steps(driver, [live(t, 1, b) for t, b in was]
                + [live(t0 + 100, 1, sent(seq + 1, UP + t0 + 100 + ms, v=33.0)) for ms in (201, 400, 900)]
                + [live(t0 + 100, 1, sent(seq + 1, UP + t0 + 100, v=8.0))])[len(was):]
    assert [g[0] for g in got] == [ORDER, ORDER, ORDER, 0] and {g[1]["speed_kmh10"] for g in got} == {288}


def test_a_new_run_is_one_sender_s_and_not_two_that_take_turns(driver):
    got = steps(driver, [live(t, 1 + k % 2, sent(1 + k, UP + t)) for k, t in enumerate(range(0, 240, 60))])
    assert [g[0] for g in got] == [HELD, HELD, 0, ORDER], "the third is the first sender's second one"


def test_a_real_start_with_late_and_lost_datagrams_shows_within_a_few_ticks(driver):
    """Read up to a frame late, one in ten lost, and sent up to a third of a tick late."""
    rng, worst = random.Random(11), 0
    for _ in range(300):
        ev, seen = [], 0
        for k in range(1, 30):
            t = 1000 + k * SEND_MS + rng.randrange(33)
            seen = max(seen, t + rng.randrange(34))
            if rng.random() < 0.9:
                ev.append((seen, sent(k, UP + t, v=8.0)))
        got = steps(driver, [live(t, 1, b) for t, b in ev])
        at = [g[0] for g in got].index(0)
        assert set(g[0] for g in got[at:]) == {0} and at <= 2
        worst = max(worst, at)
    assert worst >= 1


def test_the_live_rule_in_c_is_clfeed_s_on_a_seeded_corpus(driver):
    rng, seen = random.Random(250), []
    for _ in range(150):
        ref, now, streams, lines, want = cf.Run(), 0, [Runs(rng, rng.choice((UP, UP, 5, 9 * UP))) for _ in range(3)], ["init"], []
        for _k in range(120):
            now += rng.choice((0, 1, 7, 33, 50, 100, 100, 100, 249, 250, 400, 999, 1000, 1700))
            i = rng.choice((0, 0, 0, 0, 1, 2))
            for _b in range(rng.choice((1, 1, 1, 15))):
                seq, mono = streams[i].place(now)
                want.append(ref.take(now, i, seq, mono))
                lines.append("take %d %d %d %d" % (now, i, seq, mono))
        got = [int(x) for x in run(driver, lines)[1:]]
        assert got == want
        seen += got
    assert min(seen.count(r) for r in range(4)) > 100


def test_a_clock_below_the_runs_earliest_point_is_not_ahead_in_c_as_in_python(driver):
    """Sender 2 is taken after a gap and its next datagram comes sooner after its sending; sender 1's, sent between the two, is
    read after them. The first one takes its place back."""
    ns = [(k * SEND_MS, 1, k + 5, UP + k * SEND_MS) for k in range(5)]
    ns += [(700, 2, 1, UP + 640), (701, 2, 2, UP + 700), (702, 1, 10, UP + 660)]
    want = [cf.ORDER_HELD, 0, 0, 0, 0, 1, 0, 1]
    ref = cf.Run()
    assert [ref.take(t, i, seq, ms * MS) for t, i, seq, ms in ns] == want
    assert [int(x.split()[0]) for x in run(driver, ["init"] + ["take %d %d %d %d" % (t, i, s, ms * MS) for t, i, s, ms in ns])[1:]] == want


def test_the_live_rule_in_c_is_clfeed_s_on_random_sequences_with_reordering(driver):
    """Two or three senders with ticks of their own, delays that let one overtake another, bursts of losses and a stalling reader."""
    rng, lines, want, below = random.Random(2412), [], [], 0
    for _ in range(3000):
        sent_, off = [], (0, 0, rng.choice((0, -300, 400, 9 * UP)))
        for i in range(rng.choice((2, 2, 3))):
            t, seq, lost = rng.randrange(400), rng.choice((1, 8, 40)), 0
            while t < 3500:
                lost = lost - 1 if lost else rng.choice((0,) * 12 + (2, 3, 9))
                if not lost:
                    sent_.append((t + rng.choice((1, 2, 5, 60, 140)), i, seq, (UP + t + off[i]) * MS + rng.randrange(MS)))
                t, seq = t + rng.choice((95, 100, 105)), seq + 1
        ref, now, wake, top = cf.Run(), 0, 0, 0
        lines.append("init")
        want.append(None)
        for came, i, seq, mono in sorted(sent_):
            if came > wake:
                wake = came + rng.choice((0, 0, 0, 0, 33, 72, 300, 700))
            now = max(now, wake)
            want.append(ref.take(now, i, seq, mono))
            lines.append("take %d %d %d %d" % (now, i, seq, mono))
            below += mono < top
            top = max(top, mono)
    got = [int(x.split()[0]) for x in run(driver, lines)]
    assert below > 1000 and [g for g, w in zip(got, want) if w is not None] == [w for w in want if w is not None]


@pytest.mark.parametrize("off", [-UP, -5000, -200, 1500, 5000, UP], ids=str)
@pytest.mark.parametrize("seq", [1, 40, 5000])
def test_another_hosts_feeder_never_takes_the_place_of_one_that_sends(driver, off, seq):
    """Its host was started later or earlier, and its seq is below, near or far above the running one's."""
    (run_, other), got = play(driver, feeder(0, 6000, UP, seq=20), feeder(1050, 6000, UP + off, seq=seq, v=33.0))
    assert set(run_) == {0} and set(other) == {ORDER} and got[-1][3] == 0
    assert {g[1]["speed_kmh10"] for g in got} == {36}


def test_a_host_that_started_again_is_taken_restart_ms_after_the_last_datagram_and_no_later(driver):
    """Its clock is back near zero and its seq at 1, while the cluster ran on."""
    for gap, want in ((RESTART_MS - 1, ORDER), (RESTART_MS, 0)):
        got = steps(driver, [feed(5000, sent(900, UP, v=10.0)), feed(5000 + gap, sent(1, 20, v=2.0))])
        assert got[1][0] == want and got[1][3] == int(want == 0), gap
    got = steps(driver, [feed(0, sent(900, UP, v=10.0)), feed(600, sent(1, 20, v=2.0)), feed(1000, sent(5, 420, v=2.0)),
                         feed(1010, sent(901, UP + 100, v=10.0)), feed(1100, sent(6, 520, v=2.0))])
    assert [g[0] for g in got] == [0, ORDER, 0, ORDER, 0], "a dropped one holds nothing off, one of before the start is late"
    assert got[-1][1]["speed_kmh10"] == 72 and got[-1][3] == 1


def test_no_datagram_of_one_feeder_is_refused_for_lateness_or_loss(driver):
    """Ticks served late and skipped, datagrams under way for up to 400 ms, up to eight lost in a row, for several runs."""
    rng = random.Random(24)
    for _ in range(40):
        t, seq, up, now, ev = 0.0, 0, rng.uniform(0, UP), 0.0, []
        for _k in range(80):
            t = (int(t // SEND_MS) + 1) * SEND_MS + rng.choice((0, 0, 0.01, 3, 60, 99.99, 180))
            seq += 1
            now = max(now, 1000 + t + rng.choice((0, 0.2, 5, 90, 400)))
            if rng.random() < 0.7 or not ev:
                ev.append((now, sent(seq, up + t, v=1.0)))
        kept = [ev[0]]
        for e in ev[1:]:
            if e[0] - kept[-1][0] < RESTART_MS:         # a longer gap is the restart rule's, not this one's
                kept.append(e)
        got = steps(driver, [feed(int(now), buf) for now, buf in kept])
        assert {g[0] for g in got} == {0} and got[-1][3] == 0


ORDER_EDGES = [
    # last seq, last mono [ms], waited [ms], seq, mono [ms] -> what the datagram is
    (10, 5000, 100, 11, 5100, "next"), (10, 5000, 0, 11, 5000, "next"), (10, 5000, 0, 12, 5000, "next"), (10, 5000, 0, 13, 5000, "drop"),
    (10, 5000, 999, 21, 5900, "next"), (10, 5000, 999, 22, 5900, "drop"), (10, 5000, 999, 22, 5999.999999, "drop"),
    (10, 5000, 999, 22, 6000, "next"),
    (10, 5000, 100, 11, 4999.999999, "drop"), (10, 5000, 100, 1, 4999, "drop"), (10, 5000, 100, 9000, 0, "drop"),
    (10, 5000, 100, 11, 6100.999999, "next"), (10, 5000, 100, 11, 6101, "drop"), (10, 5000, 100, 1, 6100, "drop"),
    (10, 5000, 250, 1, 6250, "restart"), (10, 5000, 250, 1, 6251, "drop"), (10, 5000, 249, 1, 6000, "drop"),
    (10, 5000, 100, 10, 5000, "drop"), (10, 5000, 100, 9, 5000, "drop"), (10, 5000, 250, 10, 5000, "drop"),
    (10, 5000, 250, 10, 5000.000001, "restart"), (10, 5000, 249, 10, 5000.000001, "drop"), (10, 5000, 100, 1, 5100, "drop"),
    (10, 5000, 999, 1, 20, "drop"), (10, 5000, 1000, 1, 20, "restart"), (10, 5000, 1000, 9000, 20, "restart"), (10, 5000, 1000, 10, 5000, "restart"),
    (10, 5000, 1000, 11, 9_000_000, "next"), (10, 5000, 2 ** 64 - 1, 11, 5000, "next"),
]
RESULTS = ("next", "restart", "drop")          # cl_order's results by their number


def test_the_order_rule_s_edges_in_c_and_in_python(driver):
    cases = [(ls, round(lm * MS), w, s, round(m * MS)) for ls, lm, w, s, m, _r in ORDER_EDGES]
    want = [r for *_c, r in ORDER_EDGES]
    assert set(want) == set(RESULTS)
    assert [RESULTS[cf.order(*c)] for c in cases] == want == [order(*c) for c in cases]
    assert [RESULTS[int(x)] for x in run(driver, ["order %d %d %d %d %d" % c for c in cases])] == want


def test_the_order_rule_in_c_is_clfeed_s_and_the_one_written_here_on_a_seeded_corpus(driver):
    rng, cases, top = random.Random(7190), [], 2 ** 64 - 1
    for _ in range(20000):
        ls, lm = rng.choice((1, 2, 900, 2 ** 32, top)), rng.choice((0, 1, 5000 * MS, rng.getrandbits(42), top))
        w = rng.choice((0, 1, 99, 100, 101, 249, 250, 499, 998, 999, 1000, 1001, top, rng.randrange(1200)))
        s = rng.choice((1, ls, max(1, ls - 1), ls + rng.randrange(14), rng.getrandbits(64) or 1, top))
        m = rng.choice((lm, lm - 1, lm + 1, lm + rng.randrange(2200) * MS + rng.choice((-1, 0, 1)), rng.getrandbits(64)))
        cases.append((ls, lm, w, min(s, top), min(max(m, 0), top)))
    got = [RESULTS[int(x)] for x in run(driver, ["order %d %d %d %d %d" % c for c in cases])]
    bad = [(c, g, order(*c)) for c, g in zip(cases, got) if not g == RESULTS[cf.order(*c)] == order(*c)]
    assert not bad, (len(bad), bad[:3])
    assert min(got.count(r) for r in RESULTS) > 1000


def test_every_sender_ticks_no_faster_than_the_order_rule_counts_with():
    """A faster one that loses two datagrams in a row would be taken for an earlier run."""
    text = {n: (REPO / "sdv" / n).read_text(encoding="ascii") for n in ("cluster/feed.py", "cpp/clfeed/main.cpp", "cpp/clbackup/clbackup_core.hpp")}
    assert "TICK_MS = %d " % SEND_MS in text["cluster/feed.py"]
    assert "TICK_NS = %d * 1000000LL;" % SEND_MS in text["cpp/clfeed/main.cpp"]
    assert "TICK_MS = %d;" % SEND_MS in text["cpp/clbackup/clbackup_core.hpp"]
    assert (cf.SEND_MS, cf.RESTART_MS, cf.TAKEOVER_MS) == (SEND_MS, RESTART_MS, TAKEOVER_MS)
    header = (REPO / "sdv" / "cluster" / "cl_step.h").read_text(encoding="utf-8")
    for name in ("TAKEOVER_MS", "PROVE_MS", "AHEAD_MS", "RESTART_MS", "SEND_MS"):
        assert "#define CL_%s %d\t" % (name, getattr(cf, name)) in header, name
    assert "#define CL_ORDER_HELD %d\t" % cf.ORDER_HELD in header


# ============================================================ STALE_MS per slot and NO DATA

def test_an_absent_slot_stays_fresh_with_its_last_value_until_stale_ms_after_it_was_present(driver):
    full = feed_state(dg(**MOVING))
    events = [feed(0, dg(seq=1, **MOVING))] + [feed(t, dg(seq=t // 100 + 1, v=13.5, a_x=0.85, gear=3, hazard=0))
                                                 for t in range(100, 1001, 100)]
    events.insert(5, tick(499))
    got = steps(driver, events)
    by_time = {}
    for ev, g in zip(events, got):
        by_time[int(ev.split()[1])] = g[1]
    st = by_time[499]
    assert st["present"][STEER] == 0 and st["fresh"][STEER] == 1 and st["steer_d10"] == full["steer_d10"]
    st = by_time[500]
    assert st["present"][STEER] == 0 and st["fresh"][STEER] == 0 and st["steer_d10"] == 0
    for t in (500, 1000):
        assert by_time[t]["mode"] == 1 and by_time[t]["fresh"][V] == 1 and by_time[t]["speed_kmh10"] == 486


def test_a_slot_goes_stale_by_tick_alone_and_comes_back_fresh_when_present_again(driver):
    got = steps(driver, [feed(0, dg(seq=1, **MOVING)), feed(100, dg(seq=2, v=13.5)), tick(499), tick(500),
                         feed(550, dg(seq=3, v=13.5, steer=-3.0))])
    assert got[2][1]["fresh"][STEER] == 1 and got[3][1]["fresh"][STEER] == 0
    assert got[3][1]["fresh"][AX] == 0 and got[3][1]["fresh"][GEAR] == 0 and got[3][1]["fresh"][V] == 1
    assert got[4][1]["fresh"][STEER] == 1 and got[4][1]["present"][STEER] == 1 and got[4][1]["steer_d10"] == -30


def test_with_no_datagram_for_stale_ms_the_state_is_no_data_and_a_datagram_brings_it_back(driver):
    got = steps(driver, [feed(1000, dg(seq=1, **dict(MOVING, hazard=1))), tick(1499), tick(1500), tick(9000),
                         feed(9100, dg(seq=2, v=1.0))])
    assert got[1][1]["mode"] == 1 and got[1][1]["hazard"] == 1
    assert got[2][1] == zero_state() and got[3][1] == zero_state()
    back = got[4][1]
    assert back["mode"] == 1 and back["fresh"] == (1, 0, 0, 0, 0, 0) and back["speed_kmh10"] == 36
    assert back["needle_kmh10"] == 36, "the needle snaps to a speed that comes back"


def test_a_slot_never_present_is_never_fresh_and_never_drawn_as_a_zero(driver):
    got = steps(driver, [feed(0, dg(seq=1, hazard=0)), tick(1), feed(100, dg(seq=2, hazard=0))])
    for _c, st, *_r in got:
        assert st["mode"] == 1 and st["fresh"] == (0, 0, 0, 0, 1, 0) and st["present"] == (0, 0, 0, 0, 1, 0)


def test_the_backstop_through_the_step_accepts_but_refreshes_no_periodic_slot(driver):
    got = steps(driver, [feed(0, dg(seq=1, **MOVING)), feed(400, dg(seq=2, age_ms=501, **dict(MOVING, hazard=1))),
                         tick(499), tick(500)])
    st = got[1][1]
    assert got[1][0] == 0 and got[1][2] == 2 and st["present"] == (0, 0, 0, 0, 1, 0) and st["fresh"][V] == 1
    assert st["hazard"] == 1 and got[3][1]["fresh"] == (0, 0, 0, 0, 1, 0), "the speed was last refreshed at 0"


# ============================================================ the hazard's own rule

def test_the_hazard_follows_the_last_datagram_with_no_age_bound(driver):
    events = [feed(0, dg(seq=1, **dict(MOVING, hazard=1)))]
    events += [feed(t, dg(seq=t // 100 + 1, hazard=1)) for t in range(100, 60001, 100)]
    events += [feed(60050, dg(seq=602, age_ms=60000, v=1.0, hazard=1))]
    got = steps(driver, events)
    for _c, st, *_r in got:
        assert st["mode"] == 1 and st["present"][HAZARD] == 1 and st["fresh"][HAZARD] == 1 and st["hazard"] == 1
    assert got[-1][1]["fresh"][V] == 0


def test_the_hazard_goes_grey_as_soon_as_a_datagram_comes_without_it_unlike_a_periodic_slot(driver):
    got = steps(driver, [feed(0, dg(seq=1, **dict(MOVING, hazard=1))), feed(100, dg(seq=2, v=13.5)),
                         feed(200, dg(seq=3, v=13.5, hazard=0)), feed(300, dg(seq=4, v=13.5, hazard=1))])
    st = got[1][1]
    assert st["present"][HAZARD] == 0 and st["fresh"][HAZARD] == 0 and st["hazard"] == 0
    assert st["fresh"][STEER] == 1, "a periodic slot absent from the same datagram is still fresh"
    assert got[2][1]["present"][HAZARD] == 1 and got[2][1]["hazard"] == 0
    assert got[3][1]["hazard"] == 1


def test_the_hazard_is_grey_under_no_data_and_after_it(driver):
    got = steps(driver, [feed(0, dg(seq=1, hazard=1)), tick(500), feed(600, dg(seq=2, v=1.0))])
    assert got[1][1] == zero_state()
    assert got[2][1]["present"][HAZARD] == 0 and got[2][1]["hazard"] == 0


# ============================================================ the needle

def test_the_needle_snaps_to_the_first_speed_and_eases_per_ms_down_to_a_lower_one(driver):
    events = [feed(0, dg(seq=1, v=13.5)), feed(100, dg(seq=2, v=0.0))] + [tick(100 + k) for k in range(1, 400)]
    got = steps(driver, events)
    assert got[0][1]["needle_kmh10"] == 486 and got[1][1]["needle_kmh10"] == 486, "the target moved; no ms passed"
    pos = 486
    for k, g in enumerate(got[2:], start=1):
        pos = ease(pos, 0, 1)
        assert g[1]["needle_kmh10"] == pos, k
    assert [g[1]["needle_kmh10"] for g in got[2:6]] == [477, 468, 459, 450]
    assert got[-1][1]["needle_kmh10"] == 0


def test_the_needle_never_shows_less_than_the_speed(driver):
    """UN R39, 5.4: while the car gathers speed, and while it loses it, in every ms."""
    speeds = [0.0, 0.3, 2.0, 9.5, 21.0, 20.0, 34.0, 12.0, 12.1, 0.0, 5.0]
    events, now = [], 0
    for k, v in enumerate(speeds, start=1):
        events.append(feed(now, dg(seq=k, v=v)))
        events += [tick(now + ms) for ms in range(1, 100, 3)]
        now += 100
    for n, g in enumerate(steps(driver, events)):
        assert g[1]["needle_kmh10"] >= g[1]["speed_kmh10"], n


def test_the_needle_is_the_same_however_the_ms_are_split_into_calls(driver):
    base = [feed(0, dg(seq=1, v=60.0)), feed(10, dg(seq=2, v=40.0)), feed(60, dg(seq=3, v=2.0))]
    one = steps(driver, base + [tick(137)])[-1][1]["needle_kmh10"]
    many = steps(driver, base + [tick(t) for t in range(61, 138)])[-1][1]["needle_kmh10"]
    odd = steps(driver, base + [tick(61), tick(62), tick(99), tick(137)])[-1][1]["needle_kmh10"]
    want = ease(ease(2160, 1440, 50), 72, 77)
    assert one == many == odd == want and 72 < want < 2160


def test_the_needle_never_passes_its_target_and_settles_within_300_ms_from_anywhere():
    worst = 0
    for d in range(3001):
        pos, n = d, 0
        while pos != 0:
            nxt = ease(pos, 0, 1)
            assert 0 <= nxt < pos, d
            pos, n = nxt, n + 1
        worst = max(worst, n)
    assert worst <= SETTLE_MS


def test_the_needle_in_c_settles_from_the_top_of_the_dial_to_0_within_300_ms(driver):
    got = steps(driver, [feed(0, dg(seq=1, v=90.0)), feed(1, dg(seq=2, v=0.0)), tick(1 + SETTLE_MS - 1),
                         tick(1 + SETTLE_MS)])
    assert got[1][1]["needle_kmh10"] == 3000 and got[-1][1]["needle_kmh10"] == 0
    assert got[2][1]["needle_kmh10"] == ease(3000, 0, SETTLE_MS - 1)


def test_the_needle_is_hidden_while_the_speed_is_not_fresh_and_snaps_when_it_comes_back(driver):
    got = steps(driver, [feed(0, dg(seq=1, v=10.0)), feed(100, dg(seq=2, a_x=0.1)), tick(500),
                         feed(600, dg(seq=3, v=20.0)), tick(601)])
    assert got[1][1]["needle_kmh10"] == 360, "absent but fresh: still shown"
    assert got[2][1]["fresh"][V] == 0 and got[2][1]["needle_kmh10"] == 0 and got[2][1]["mode"] == 1
    assert got[3][1]["needle_kmh10"] == 720 and got[4][1]["needle_kmh10"] == 720


def test_an_earlier_clock_is_taken_at_the_latest_time_seen(driver):
    got = steps(driver, [feed(1000, dg(seq=1, **MOVING)), tick(1400), tick(5), feed(3, dg(seq=2, v=1.0)),
                         tick(1499), tick(1500)])
    assert got[2][1]["mode"] == 1 and got[3][0] == 0 and got[3][2] == 2
    assert got[4][1]["mode"] == 1 and got[4][1]["fresh"][STEER] == 1
    assert got[5][1]["mode"] == 1 and got[5][1]["fresh"][V] == 1 and got[5][1]["fresh"][STEER] == 0, \
        "seq 2 came at 1400 by the step's clock, the steering angle at 1000"
    assert steps(driver, [feed(1000, dg(seq=1, **MOVING)), tick(1400), tick(5), tick(1500)])[-1][1] == zero_state()


# ============================================================ streams to the goldens

def frozen_stream():
    """"Feeder alive, stack frozen": the stack moving with the hazard on, then every periodic slot absent (the feeder's
    age bound), the hazard still sent, one datagram per 100 ms tick."""
    ev = [feed(t, dg(seq=t // 100 + 1, **dict(MOVING, hazard=1))) for t in range(0, 500, 100)]
    ev += [feed(t, dg(seq=t // 100 + 1, hazard=1)) for t in range(500, 1300, 100)]
    return ev


def stale_steer_stream():
    """The steering angle stops coming while the rest keeps coming."""
    ev = [feed(t, dg(seq=t // 100 + 1, **MOVING)) for t in range(0, 500, 100)]
    ev += [feed(t, dg(seq=t // 100 + 1, v=13.5, a_x=0.85, gear=3, hazard=0)) for t in range(500, 1300, 100)]
    return ev


def no_data_stream():
    return stale_steer_stream() + [tick(1700), tick(1800)]


STREAMS = (("frozen", frozen_stream), ("stale-steer", stale_steer_stream), ("no-data", no_data_stream))


@pytest.mark.parametrize("name,make", STREAMS, ids=[s[0] for s in STREAMS])
def test_a_stream_through_the_step_reaches_the_golden_s_state_and_pixels(driver, tmp_path, tmp_path_factory, name,
                                                                          make):
    st = last_state(driver, make())
    lines = (RENDER / "states.txt").read_text(encoding="ascii").split("\n")
    row = next(ln.split("\t") for ln in lines if ln.startswith(name + "\t"))
    assert st["mode"] == int(row[3]) and "".join(map(str, st["present"])) == row[4]
    assert "".join(map(str, st["fresh"])) == row[5] and [str(st[k]) for k in VALUES] == row[6:13]
    got = render_after(driver, tmp_path / "s.ppm", make())
    if got != (RENDER / (name + ".ppm")).read_bytes():
        pytest.fail("%s from a stream differs from its golden; the render is %s"
                    % (name, _mismatch(tmp_path_factory, name + ".ppm", got)))
    full = render_after(driver, tmp_path / "f.ppm", make(), size=FULL)
    assert hashlib.sha256(full).hexdigest() == manifest()[name], name


@pytest.mark.parametrize("name,t,slots", DATAGRAM_GOLDENS, ids=[g[0] for g in DATAGRAM_GOLDENS])
def test_each_datagram_golden_through_one_step_is_its_state_as_just_accepted(driver, tmp_path, name, t, slots):
    buf = dg(seq=1, **slots)
    assert last_state(driver, [feed(12345, buf)]) == feed_state(buf)
    assert render_after(driver, tmp_path / "g.ppm", [feed(12345, buf)], t) == (RENDER / (name + ".ppm")).read_bytes()


def test_the_dump_of_the_step_s_state_is_the_golden_with_the_blink_lit(driver, tmp_path):
    out = tmp_path / "d.ppm"
    lines = run(driver, ["init"] + frozen_stream() + ["dump %s 320 120" % out])
    assert lines[-1] == "ok" and out.read_bytes() == (RENDER / "frozen.ppm").read_bytes()


# ============================================================ the model, held to the C on a seeded corpus

def _corpus(seed, n_events):
    rng = random.Random(seed)
    bad = [b for bufs in malformed().values() for b in bufs]
    now, ev = rng.choice([0, 7, 10 ** 9]), []
    runs = Runs(rng)
    for _ in range(n_events):
        now = max(0, now + rng.choice([0, 1, 3, 37, 99, 100, 100, 100, 101, 250, 499, 500, 501, 999, 1000, 1001,
                                       2500, -60]))
        r = rng.random()
        if r < 0.25:
            ev.append(tick(now))
            continue
        if r < 0.33:
            ev.append(feed(now, rng.choice(bad)))
            continue
        slots = {}
        for name in ("v", "a_x", "steer", "ctl_v"):
            if rng.random() < 0.7:
                slots[name] = rng.choice([0.0, -0.0, 13.5, -1.75, 0.85, 6.5, 83.4, -2000.0, 1e30,
                                          rng.uniform(-100.0, 100.0)])
        if rng.random() < 0.7:
            slots["gear"] = rng.randint(-128, 127)
        if rng.random() < 0.7:
            slots["hazard"] = rng.randint(0, 1)
        has_periodic = any(k in slots for k in ("v", "a_x", "steer", "ctl_v", "gear"))
        age = rng.choice([0, 0, 0, 120, 500, 501, 65535]) if has_periodic else 0
        if slots.get("v") == -0.0:
            slots["v"] = 0.0                    # an honest encoder sends 0.0 for a present zero too
        place = runs.place(now)
        ev.append(feed(now, cf.encode(*place, age_ms=age, **slots)))
    return ev


@pytest.mark.parametrize("seed", range(12))
def test_the_c_step_agrees_with_the_model_written_here_on_a_seeded_corpus(driver, seed):
    ev = _corpus(seed, 400)
    got = run(driver, ["init"] + ev)[1:]
    m = Model()
    for i, (line, e) in enumerate(zip(got, ev)):
        w = e.split()
        code = m.tick(int(w[1])) if w[0] == "tick" else m.feed(int(w[1]), bytes.fromhex(w[2]) if w[2] != "-" else b"")
        assert [int(x) for x in line.split()] == m.snap(code), (seed, i, e)


def test_the_corpus_reaches_every_rule():
    seen = set()
    for seed in range(12):
        m = Model()
        for e in _corpus(seed, 400):
            w = e.split()
            before = m.st["mode"]
            buf = bytes.fromhex(w[2]) if w[0] == "feed" and w[2] != "-" else b""
            code = m.tick(int(w[1])) if w[0] == "tick" else m.feed(int(w[1]), buf)
            seen.add(("code", code))
            if before == 1 and m.st["mode"] == 0:
                seen.add("no-data")
            if any(p == 0 and f == 1 for p, f in zip(m.st["present"], m.st["fresh"])):
                seen.add("absent-fresh")
        if m.restarts:
            seen.add("restart")
    assert {("code", c) for c in range(DROPS)} <= seen, sorted(map(str, seen))
    assert {"no-data", "absent-fresh", "restart"} <= seen


# ============================================================ the step's own rules

def _code(name):
    """A C file without its comments and string literals."""
    text = (CLUSTER / name).read_text(encoding="ascii")
    text = re.sub(r"/\*.*?\*/", " ", text, flags=re.S)
    return re.sub(r'"(?:\\.|[^"\\])*"', '""', text)


def test_the_step_reads_no_clock_and_calls_no_socket_or_screen_function_and_is_integer_only():
    for name in ("cl_step.h", "cl_step.c"):
        code = _code(name)
        assert not re.search(r"\b(clock_gettime|gettimeofday|time|clock|socket|bind|recv|recvfrom|poll|select|"
                             r"screen_\w+|signal|sigaction|fopen|open|printf|malloc)\s*\(", code), name
        assert not re.search(r"\b(float|double)\b|\b\d+\.\d*f?\b|\b\d+e\d+\b", code), name
        text = (CLUSTER / name).read_text(encoding="ascii")
        incs = set(re.findall(r'^\s*#\s*include\s+(\S+)', text, re.M))
        allowed = {"<stddef.h>", "<stdint.h>", "<string.h>", '"cl_state.h"', '"cl_feed.h"', '"cl_step.h"'}
        assert incs and incs <= allowed, incs


def test_only_cluster_sim_reads_the_clock_and_it_reads_clock_monotonic_only():
    code = _code("cluster_sim.c")
    assert re.findall(r"clock_gettime\s*\(\s*(\w+)", code) == ["CLOCK_MONOTONIC"]
    assert not re.search(r"\b(gettimeofday|time|clock)\s*\(|CLOCK_REALTIME|\bscreen_\w+", code)
    for name in ("cl_feed.c", "cl_render.c", "cl_step.c"):
        assert "clock_gettime" not in _code(name), name


def test_sdv_cluster_holds_step_files_and_no_init():
    names = {p.name for p in CLUSTER.iterdir()}
    assert set(CL2B_FILES) <= names and "__init__.py" not in names


def test_step_files_and_this_one_are_ascii_with_lf_only():
    for p in [CLUSTER / n for n in CL2B_FILES] + [Path(__file__)]:
        data = p.read_bytes()
        assert b"\r" not in data, p.name
        data.decode("ascii")


def test_the_readme_lists_step_files_after_the_sine_row_and_states_the_step_s_rules():
    text = (CLUSTER / "README.md").read_text(encoding="utf-8")
    table = text.split("## ", 1)[0].rstrip("\n").split("\n")
    rows = [ln for ln in table if ln.startswith("| `")]
    at = next(i for i, ln in enumerate(rows) if ln.startswith("| `cl_sine.h`"))
    assert rows[at + 1].startswith("| `cl_step.h`, `cl_step.c` |") and rows[at + 2].startswith("| `cluster_sim.c` |")
    assert text.index("## The renderer") < text.index("## The feed step") < text.index("## What is portable")
    assert text.index("## The feed step") < text.index("## Tests")
    words = " ".join(text.split())
    for rule in ("`cl_feed_step(&ctx, now_ms, buf, len)`", "`cl_tick(&ctx, now_ms)`", "`STALE_MS` (500)",
                 "`RESTART_MS` (1000)", "`CL_DROP_ORDER`", "a fiftieth of the distance", "within 300 ms",
                 "`--render-state FILE --dump PATH [--size WxH]`", "from 320 x 120 to 16384 x 16384",
                 "loopback only", "`cluster-sim: ready`", "tests/test_sdv_cluster_step.py",
                 "`cl_step.c` and `cl_step.h` are plain C99", "`cluster_sim.c` is the Linux back end"):
        assert rule in words, rule


# ============================================================ cluster-sim: --render-state

def sim_run(exe, *args, timeout=120):
    return subprocess.run([exe, *map(str, args)], capture_output=True, timeout=timeout)


@pytest.mark.parametrize("name,t,slots", DUMP_GOLDENS, ids=[g[0] for g in DUMP_GOLDENS])
def test_render_state_dumps_each_golden_at_320x120_and_by_default_at_1920x1080(sim, tmp_path, tmp_path_factory, name,
                                                                                 t, slots):
    state_file = tmp_path / "state.bin"
    state_file.write_bytes(dg(seq=1, **slots))
    small = tmp_path / "small.ppm"
    r = sim_run(sim, "--render-state", state_file, "--dump", small, "--size", "320x120")
    assert r.returncode == 0 and r.stdout == b"" and r.stderr == b"", r.stderr
    assert small.read_bytes() == (RENDER / (name + ".ppm")).read_bytes(), name
    full = tmp_path / "full.ppm"
    r = sim_run(sim, "--render-state", state_file, "--dump", full)
    assert r.returncode == 0, r.stderr
    data = full.read_bytes()
    assert data.startswith(b"P6\n1920 1080\n255\n")
    if hashlib.sha256(data).hexdigest() != manifest()[name]:
        pytest.fail("%s at 1920 x 1080 differs from the manifest; it is %s"
                    % (name, _mismatch(tmp_path_factory, name + "-1920x1080.ppm", data)))


def test_render_state_takes_any_size_in_bounds_and_the_options_in_any_order(sim, tmp_path):
    f = tmp_path / "s.bin"
    f.write_bytes(dg(seq=3, **MOVING))
    for size in ("320x120", "321x121", "640x120", "320x900", "16384x120"):
        out = tmp_path / ("o-%s.ppm" % size)
        r = sim_run(sim, "--size", size, "--dump", out, "--render-state", f)
        assert r.returncode == 0, (size, r.stderr)
        w, h = size.split("x")
        assert out.read_bytes().startswith(("P6\n%s %s\n255\n" % (w, h)).encode()), size


def test_render_state_draws_a_datagram_over_the_backstop_as_the_frozen_golden(sim, tmp_path):
    f = tmp_path / "s.bin"
    f.write_bytes(dg(seq=9, age_ms=501, **dict(MOVING, hazard=1)))
    out = tmp_path / "o.ppm"
    assert sim_run(sim, "--render-state", f, "--dump", out, "--size", "320x120").returncode == 0
    assert out.read_bytes() == (RENDER / "frozen.ppm").read_bytes()


def _refused(sim, tmp_path, *args):
    out = tmp_path / "never.ppm"
    r = sim_run(sim, *[out if a == "OUT" else a for a in args])
    assert r.returncode == 2 and r.stdout == b"" and r.stderr.startswith(b"cluster-sim: "), (args, r.stderr)
    assert not out.exists(), args
    return r.stderr.decode("ascii")


@pytest.mark.parametrize("size", ["319x120", "320x119", "16385x120", "320x16385", "0x0", "x120", "320x", "320",
                                  "320x120x1", "+320x120", "-320x120", "320 x120", "0320x0120x", "99999999999x120",
                                  "320X120", "abc", ""])
def test_render_state_refuses_a_size_out_of_bounds_or_malformed_and_draws_nothing(sim, tmp_path, size):
    f = tmp_path / "s.bin"
    f.write_bytes(dg(**MOVING))
    err = _refused(sim, tmp_path, "--render-state", f, "--dump", "OUT", "--size", size)
    assert "--size" in err and (not size or size not in err.replace("--size", "")), err


def test_render_state_refuses_a_file_that_is_not_one_accepted_datagram(sim, tmp_path):
    for name, data in (("short", dg()[:47]), ("long", dg() + b"\x00"), ("empty", b""),
                       ("magic", b"QCF2" + dg()[4:]), ("seq0", bytes(bytearray(dg())[:8]) + bytes(8) + dg()[16:])):
        f = tmp_path / ("s-%s.bin" % name)
        f.write_bytes(data)
        err = _refused(sim, tmp_path, "--render-state", f, "--dump", "OUT")
        if name in ("magic", "seq0"):
            assert ("dropped (%s)" % ("magic" if name == "magic" else "seq-zero")) in err, err
    err = _refused(sim, tmp_path, "--render-state", tmp_path / "no-such-file", "--dump", "OUT")
    assert "no-such-file" not in err


@pytest.mark.parametrize("args", [
    (), ("--render-state",), ("--render-state", "S"), ("--dump", "OUT"), ("--render-state", "S", "--dump"),
    ("--render-state", "S", "--dump", "OUT", "--render-state", "S"), ("--render-state", "S", "--dump", "OUT", "x"),
    ("--render-state", "S", "--dump", "OUT", "--size", "320x120", "--size", "320x120"),
    ("--render-state", "S", "--dump", "OUT", "--listen", "127.0.0.1"),
    ("--render-state", "S", "--dump", "OUT", "--frames", "D"), ("--render-state", "S", "--dump", "OUT", "--port", "1"),
    ("--render", "S", "--dump", "OUT"), ("--render-state=S", "--dump", "OUT"), ("-h",), ("--help", "x"),
    ("--render-state", "S", "--dump", "OUT", "--seconds", "1"),
    ("--render-state", "S", "--dump", "OUT", "--period-ms", "100"),
    ("--render-state", "S", "--dump", "OUT", "--max-frames", "3"),
    ("--dump", "OUT", "--dump", "OUT", "--render-state", "S"), ("--size", "320x120")])
def test_cluster_sim_refuses_a_command_line_that_is_not_one_of_its_modes(sim, tmp_path, args):
    s = tmp_path / "s.bin"
    s.write_bytes(dg(**MOVING))
    _refused(sim, tmp_path, *[s if a == "S" else (tmp_path if a == "D" else a) for a in args])


def test_render_state_exits_1_when_the_dump_cannot_be_written(sim, tmp_path):
    f = tmp_path / "s.bin"
    f.write_bytes(dg(**MOVING))
    if os.path.exists("/dev/full"):
        r = sim_run(sim, "--render-state", f, "--dump", "/dev/full", "--size", "320x120")
        assert r.returncode == 1 and b"cluster-sim: " in r.stderr
    r = sim_run(sim, "--render-state", f, "--dump", tmp_path / "no-dir" / "o.ppm")
    assert r.returncode == 1 and b"no-dir" not in r.stderr


# ============================================================ cluster-sim: UDP on loopback

def free_port():
    """An ephemeral UDP port on loopback, chosen here; never the feed's 7190."""
    while True:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        if port != FEED_PORT:
            return port


class Live:
    """cluster-sim --listen addr (127.0.0.1 by default, always in loopback) on a port of its own, until stop()."""

    def __init__(self, exe, *extra, addr="127.0.0.1"):
        self.port = free_port()
        self.addr = addr
        self.p = subprocess.Popen([exe, "--listen", addr, "--port", str(self.port), *map(str, extra)],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        assert self.p.stdout is not None
        ready, _w, _x = select.select([self.p.stdout], [], [], 30)
        line = self.p.stdout.readline() if ready else b""
        if line != b"cluster-sim: ready\n":
            self.p.kill()
            self.p.communicate(timeout=30)
            pytest.fail("cluster-sim did not report ready: %r" % line)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)

    def send(self, buf, to=None):
        self.sock.sendto(buf, (to or self.addr, self.port))

    def stop(self, keep=None, sig=signal.SIGTERM):
        """SIGTERM (or sig); with keep, a datagram from keep() is sent every 50 ms until cluster-sim has exited, so its
        dump follows a datagram however this machine is loaded."""
        self.p.send_signal(sig)
        deadline = time.monotonic() + 60
        while keep is not None and self.p.poll() is None and time.monotonic() < deadline:
            self.send(keep())
            time.sleep(0.05)
        self.sock.close()
        out, err = self.p.communicate(timeout=60)
        return self.p.returncode, out.decode("ascii"), err.decode("ascii")

    def kill(self):
        if self.p.poll() is None:
            self.p.kill()
            self.p.communicate(timeout=30)


def counts(out):
    m = re.search(r"(?m)^cluster-sim: accepted (\d+) restarts (\d+) dropped (.*)$", out)
    assert m, out
    pairs = m.group(3).split()
    return int(m.group(1)), int(m.group(2)), dict(zip(pairs[::2], (int(x) for x in pairs[1::2])))


def _stream(live, phases, seq=0):
    """Send each phase's slots once per 100 ms for its count of ticks, seq from seq + 1; returns the last seq."""
    for n, slots in phases:
        for _ in range(n):
            seq += 1
            live.send(dg(seq=seq, **slots))
            time.sleep(0.1)
    return seq


@pytest.mark.parametrize("name,phases", [
    ("stale-steer", [(5, MOVING), (25, dict(v=13.5, a_x=0.85, gear=3, hazard=0))]),
    ("frozen", [(5, dict(MOVING, hazard=1)), (25, dict(hazard=1))])], ids=["stale-steer", "frozen"])
def test_datagrams_over_udp_drive_cluster_sim_to_the_golden(sim_o2, tmp_path, name, phases):
    out = tmp_path / "d.ppm"
    live = Live(sim_o2, "--size", "320x120", "--dump", out)
    seq = [0]

    def keep():
        seq[0] += 1
        return dg(seq=seq[0], **phases[-1][1])

    try:
        seq[0] = _stream(live, phases)
        rc, so, se = live.stop(keep)
    finally:
        live.kill()
    assert rc == 0 and se == "", se
    acc, rs, dr = counts(so)
    assert acc >= 30 and rs == 0 and sum(dr.values()) == 0, so
    assert out.read_bytes() == (RENDER / (name + ".ppm")).read_bytes(), name


def test_cluster_sim_counts_each_drop_over_udp_an_empty_and_an_oversized_datagram_included(sim_o2, tmp_path):
    live = Live(sim_o2, "--size", "320x120")
    want = {n: 0 for c, n in sorted(DROP_NAMES.items())}
    try:
        live.send(dg(seq=10, **MOVING))
        for code, bufs in malformed().items():
            for buf in bufs:
                live.send(buf)
                want[DROP_NAMES[code]] += 1
        live.send(dg(seq=10, **MOVING))
        live.send(dg(seq=11, **MOVING) + bytes(2000))
        want["order"] += 1
        want["length"] += 1
        time.sleep(0.5)
        rc, so, se = live.stop()
    finally:
        live.kill()
    assert rc == 0 and se == ""
    acc, rs, dr = counts(so)
    assert acc == 1 and rs == 0 and dr == want, so
    assert list(dr) == [DROP_NAMES[c] for c in range(1, DROPS)], "in cl_feed.h's order, then order"


def test_cluster_sim_shows_no_data_before_a_datagram_and_with_none_dumps_the_no_data_golden(sim_o2, tmp_path):
    frames, out = tmp_path / "frames", tmp_path / "d.ppm"
    frames.mkdir()
    live = Live(sim_o2, "--size", "320x120", "--frames", frames, "--period-ms", "50", "--dump", out)
    try:
        time.sleep(0.4)
        _stream(live, [(4, MOVING)])
        time.sleep(0.8)
        rc, so, se = live.stop()
    finally:
        live.kill()
    assert rc == 0 and se == ""
    names = sorted(p.name for p in frames.iterdir())
    assert names[0] == "frame-000000.ppm" and names == ["frame-%06d.ppm" % i for i in range(len(names))]
    pix = [(frames / n).read_bytes() for n in names]
    assert pix[0] == (RENDER / "no-data.ppm").read_bytes()
    assert (RENDER / "moving-d.ppm").read_bytes() in pix
    assert out.read_bytes() == (RENDER / "no-data.ppm").read_bytes(), "over STALE_MS since the last datagram"


def test_cluster_sim_frames_go_stale_and_then_no_data_once_the_datagrams_stop(sim_o2, tmp_path):
    """Never old values redrawn as fresh: the per-frame tick ages the state while nothing arrives, so the last
    frame is the no data golden, not the last values drawn on."""
    frames = tmp_path / "frames"
    frames.mkdir()
    live = Live(sim_o2, "--size", "320x120", "--frames", frames, "--period-ms", "50", "--max-frames", "60")
    try:
        _stream(live, [(7, MOVING)])
        time.sleep(1.5)
        rc, so, se = live.stop()
    finally:
        live.kill()
    assert rc == 0 and se == ""
    names = sorted(p.name for p in frames.iterdir())
    assert names and names == ["frame-%06d.ppm" % i for i in range(len(names))]
    pix = [(frames / n).read_bytes() for n in names]
    assert (RENDER / "moving-d.ppm").read_bytes() in pix
    assert pix[-1] == (RENDER / "no-data.ppm").read_bytes(), "the last frame, over STALE_MS since the last datagram"


def test_cluster_sim_writes_at_most_max_frames(sim_o2, tmp_path):
    frames = tmp_path / "frames"
    frames.mkdir()
    live = Live(sim_o2, "--size", "320x120", "--frames", frames, "--period-ms", "20", "--max-frames", "3")
    try:
        time.sleep(0.5)
        rc, so, se = live.stop()
    finally:
        live.kill()
    assert rc == 0 and sorted(p.name for p in frames.iterdir()) == ["frame-%06d.ppm" % i for i in range(3)]


def test_cluster_sim_ends_by_itself_after_seconds_and_writes_the_dump(sim_o2, tmp_path):
    out = tmp_path / "d.ppm"
    t0 = time.monotonic()
    p = subprocess.run([sim_o2, "--listen", "127.0.0.1", "--port", str(free_port()), "--seconds", "1", "--size",
                        "320x120", "--dump", str(out)], capture_output=True, timeout=60)
    assert time.monotonic() - t0 >= 1.0, "the run lasts at least its --seconds"
    assert p.returncode == 0 and p.stdout.startswith(b"cluster-sim: ready\n"), p.stderr
    assert counts(p.stdout.decode("ascii"))[0] == 0
    assert out.read_bytes() == (RENDER / "no-data.ppm").read_bytes(), "no datagram: the dump is no data"


def test_cluster_sim_ends_at_its_seconds_not_at_the_next_frame_of_a_long_period(sim_o2):
    """--period-ms 60000: the only frame is at the start, so a wait that ran to the next frame would end the run a
    minute in, and one that ran a second past the end, or twice as long as it should, would end it two seconds in.
    The end is counted from cluster-sim's ready line, so a slow start is not counted; its bound, 0.7 s over
    --seconds, is a margin."""
    t0 = time.monotonic()
    live = Live(sim_o2, "--seconds", "1", "--size", "320x120", "--period-ms", "60000")
    try:
        live.sock.close()
        t_ready = time.monotonic()
        out, err = live.p.communicate(timeout=120)
        t_end = time.monotonic()
    finally:
        live.kill()
    assert live.p.returncode == 0 and err == b"", err
    assert t_end - t0 >= 1.0, "the run lasts at least its --seconds"
    assert t_end - t_ready < 1.7, "ends at --seconds, not later"
    assert out.decode("ascii").count("cluster-sim: accepted") == 1


def test_cluster_sim_frames_at_its_default_period_without_period_ms(sim_o2, tmp_path):
    """No --period-ms, --seconds 1: a 1000 ms period would give the frame at the start alone (the end comes before
    the next one) and a 300 ms period 4 frames at most; the default gives more, at least 5."""
    frames = tmp_path / "frames"
    frames.mkdir()
    p = subprocess.run([sim_o2, "--listen", "127.0.0.1", "--port", str(free_port()), "--seconds", "1", "--size",
                        "320x120", "--frames", str(frames)], capture_output=True, timeout=60)
    assert p.returncode == 0 and p.stderr == b"", p.stderr
    names = sorted(q.name for q in frames.iterdir())
    assert len(names) >= 5 and names == ["frame-%06d.ppm" % i for i in range(len(names))], names


def test_cluster_sim_live_exits_1_when_the_dump_cannot_be_written_with_one_counts_line(sim_o2):
    if not os.path.exists("/dev/full"):
        pytest.skip("needs /dev/full")
    p = subprocess.run([sim_o2, "--listen", "127.0.0.1", "--port", str(free_port()), "--seconds", "1", "--size",
                        "320x120", "--dump", "/dev/full"], capture_output=True, timeout=60)
    assert p.returncode == 1 and p.stderr.startswith(b"cluster-sim: --dump"), p.stderr
    assert p.stdout.decode("ascii").count("cluster-sim: accepted") == 1


def test_cluster_sim_exits_1_when_a_frame_cannot_be_written_with_one_counts_line(sim_o2, tmp_path):
    if not os.path.exists("/dev/full"):
        pytest.skip("needs /dev/full")
    frames = tmp_path / "frames"
    frames.mkdir()
    (frames / "frame-000000.ppm").symlink_to("/dev/full")
    p = subprocess.run([sim_o2, "--listen", "127.0.0.1", "--port", str(free_port()), "--seconds", "1", "--size",
                        "320x120", "--frames", str(frames)], capture_output=True, timeout=60)
    assert p.returncode == 1 and p.stderr.startswith(b"cluster-sim: --frames"), p.stderr
    assert p.stdout.decode("ascii").count("cluster-sim: accepted") == 1
    assert sorted(q.name for q in frames.iterdir()) == ["frame-000000.ppm"], "it stops at the first frame"


def test_cluster_sim_does_not_fire_the_frames_it_missed_back_to_back_after_a_slow_one(sim_o2, tmp_path):
    """The first frame is a FIFO no one reads for about a second, so its write holds the loop up past ten periods of
    100 ms. Taken from there, the frames go on one period apart, about ten more in the run's two seconds, and the run
    ends at its --seconds. A loop that kept the missed frames' times would be behind its clock: it would fire them back
    to back, about twenty in all, and its wait, taken to a frame time already past, would no longer be bounded. The
    second is counted from cluster-sim's ready line, so a late start does not shorten the hold-up, and the FIFO is
    read without blocking, so a run that ends before its first frame fails at once. The frame that catches up with
    the clock (the second) is followed by the third a period later, not at once (both times are the files' own). The
    bound on the count, the 20 ms between those two writes and the run's timeout are margins."""
    frames = tmp_path / "frames"
    frames.mkdir()
    fifo = frames / "frame-000000.ppm"
    os.mkfifo(str(fifo))
    live = Live(sim_o2, "--seconds", "2", "--size", "320x120", "--period-ms", "100", "--frames", frames)
    try:
        live.sock.close()
        time.sleep(1.0)
        got = b""
        fd = os.open(str(fifo), os.O_RDONLY | os.O_NONBLOCK)
        try:
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                try:
                    chunk = os.read(fd, 65536)
                except BlockingIOError:
                    chunk = None
                if chunk:
                    got += chunk
                elif chunk == b"" and (got or live.p.poll() is not None):
                    break
                else:
                    time.sleep(0.01)
        finally:
            os.close(fd)
        out, err = live.p.communicate(timeout=60)
    finally:
        live.kill()
    assert live.p.returncode == 0 and err == b"", err
    assert got == (RENDER / "no-data.ppm").read_bytes(), "the first frame went through the FIFO"
    names = sorted(q.name for q in frames.iterdir())
    assert names == ["frame-%06d.ppm" % i for i in range(len(names))]
    assert len(names) <= 15, "the missed frames were fired back to back"
    assert len(names) >= 3, names
    gap_ns = (frames / "frame-000002.ppm").stat().st_mtime_ns - (frames / "frame-000001.ppm").stat().st_mtime_ns
    assert gap_ns >= 20_000_000, "the frame after the catching-up one came at once, not a period later"


def test_cluster_sim_reads_every_waiting_datagram_before_each_frame_however_slow_its_frames(sim_o2, tmp_path):
    """Frames far slower than the datagrams (4096 x 4096 each ms, written to /dev/null): every datagram sent is still
    stepped, none left waiting behind the frames to be stepped late as new."""
    frames = tmp_path / "frames"
    frames.mkdir()
    n_frames = 5000
    for i in range(n_frames):
        (frames / ("frame-%06d.ppm" % i)).symlink_to(os.devnull)
    live = Live(sim_o2, "--size", "4096x4096", "--frames", frames, "--period-ms", "1", "--max-frames", n_frames)
    sent = 0
    try:
        t0 = time.monotonic()
        while time.monotonic() - t0 < 2.0:
            sent += 1
            live.send(dg(seq=sent, **MOVING))
            time.sleep(0.005)
        time.sleep(1.0)
        rc, so, se = live.stop()
    finally:
        live.kill()
    assert rc == 0 and se == "", se
    acc, rs, dr = counts(so)
    assert acc == sent and rs == 0 and sum(dr.values()) == 0, (sent, so)
    assert all((frames / ("frame-%06d.ppm" % i)).is_symlink() for i in range(n_frames)), "no frame file was made"


def test_cluster_sim_binds_the_listen_address_itself_and_no_other(sim_o2):
    """--listen 127.0.0.2: a datagram to 127.0.0.2 reaches the socket and one to 127.0.0.1 on the same port does not,
    so it is bound to ADDR, not to a fixed loopback address or the wildcard (the one sent elsewhere is a magic drop,
    so either would show in the counts)."""
    live = Live(sim_o2, "--size", "320x120", addr="127.0.0.2")
    try:
        live.send(b"QCF2" + dg(seq=1, **MOVING)[4:], to="127.0.0.1")
        live.send(dg(seq=2, **MOVING))
        time.sleep(0.3)
        rc, so, se = live.stop()
    finally:
        live.kill()
    assert rc == 0 and se == ""
    acc, rs, dr = counts(so)
    assert acc == 1 and rs == 0 and sum(dr.values()) == 0, so


@pytest.mark.parametrize("args", [
    ("--listen", "192.0.2.1"), ("--listen", "10.0.0.1"), ("--listen", "0.0.0.0"), ("--listen", "localhost"),
    ("--listen", "127.0.0.1", "--port", "0"), ("--listen", "127.0.0.1", "--port", "65536"),
    ("--listen", "127.0.0.1", "--port", "x"), ("--listen", "127.1"), ("--listen", "::1"),
    ("--listen", "127.0.0.1", "--period-ms", "0"), ("--listen", "127.0.0.1", "--seconds", "0"),
    ("--listen", "127.0.0.1", "--max-frames", "3"), ("--listen", "127.0.0.1", "--size", "100x100"),
    ("--listen", "127.0.0.1", "--frames", "NODIR"),
    ("--listen", "127.0.0.1", "--period-ms", "60001"), ("--listen", "127.0.0.1", "--seconds", "86401"),
    ("--listen", "127.0.0.1", "--max-frames", "0", "--frames", "NODIR"), ("--listen", "127.0.0.1", "--port", "-1"),
    ("--listen", "127.0.0.1.5"), ("--listen", "127.0.0.256"), ("--listen", "127.0.0.1", "--port", "12:"),
    ("--listen", "127.0.0.1", "--port", "12/"),
    ("--listen", "127.0.0.1", "--size", "320x12:"), ("--listen", "127.0.0.1", "--frames", "FILE"),
    ("--listen", "127.0.0.1", "--frames", "/dev/null"),
    ("--listen", "127.0.0.1", "--max-frames", "0", "--frames", "DIR")])
def test_cluster_sim_refuses_a_listen_command_line_it_cannot_take_and_binds_nothing(sim_o2, tmp_path, args):
    if "/dev/null" in args and not os.path.exists("/dev/null"):
        pytest.skip("needs /dev/null")
    # an ephemeral --port and --seconds 1 where the case gives none: were a refusal ever lost, the run would end by
    # itself within a second, on a port chosen here (never 7190), and fail on its return code; DIR is an existing
    # directory and FILE a regular file, so only the option beside them is refused
    (tmp_path / "file").write_bytes(b"")
    there = {"NODIR": tmp_path / "missing", "DIR": tmp_path, "FILE": tmp_path / "file"}
    argv = [there.get(a, a) for a in args]
    argv += [] if "--port" in args else ["--port", str(free_port())]
    argv += [] if "--seconds" in args else ["--seconds", "1"]
    r = sim_run(sim_o2, *argv, timeout=30)
    assert r.returncode == 2 and r.stdout == b"" and r.stderr.startswith(b"cluster-sim: "), (args, r.stderr)
    for a in args:
        if a.startswith(("192.", "10.", "127.1", "::1", "localhost", "0.0.0.0")):
            assert a.encode() not in r.stderr, "no argument's value is printed"


def test_feed_py_play_drives_cluster_sim_over_loopback_to_the_frozen_and_stale_steer_goldens(sim_o2, tmp_path):
    for name, lines in (
            ("frozen", ['{"hold_ms": 500, "v": 13.5, "a_x": 0.85, "steer": 6.5, "gear": 3, "hazard": true}',
                        '{"hold_ms": 6000, "hazard": true}']),
            ("stale-steer", ['{"hold_ms": 500, "v": 13.5, "a_x": 0.85, "steer": 6.5, "gear": 3, "hazard": false}',
                             '{"hold_ms": 6000, "v": 13.5, "a_x": 0.85, "gear": 3, "hazard": false}'])):
        play = tmp_path / (name + ".jsonl")
        play.write_text("\n".join(lines) + "\n", encoding="ascii")
        out = tmp_path / (name + ".ppm")
        live = Live(sim_o2, "--size", "320x120", "--dump", out)
        feeder = subprocess.Popen([sys.executable, "-B", str(CLUSTER / "feed.py"), "play", str(play), "--bind",
                                   "127.0.0.1", "--to", "127.0.0.1", "--port", str(live.port)],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=dict(os.environ,
                                                                                           PYTHONDONTWRITEBYTECODE="1"))
        try:
            time.sleep(3.0)
            assert feeder.poll() is None, feeder.communicate(timeout=30)
            rc, so, se = live.stop()
        finally:
            live.kill()
            feeder.send_signal(signal.SIGTERM)
            feeder.communicate(timeout=60)
        assert rc == 0 and se == ""
        acc, rs, dr = counts(so)
        assert acc >= 10 and rs == 0 and sum(dr.values()) == 0, so
        assert out.read_bytes() == (RENDER / (name + ".ppm")).read_bytes(), name


def test_cluster_sim_ends_a_run_by_sigint_with_the_dump_and_one_counts_line(sim_o2, tmp_path):
    out = tmp_path / "d.ppm"
    phases = [(5, dict(MOVING, hazard=1)), (12, dict(hazard=1))]
    live = Live(sim_o2, "--size", "320x120", "--dump", out)
    seq = [0]

    def keep():
        seq[0] += 1
        return dg(seq=seq[0], hazard=1)

    try:
        seq[0] = _stream(live, phases)
        rc, so, se = live.stop(keep, sig=signal.SIGINT)
    finally:
        live.kill()
    assert rc == 0 and se == "", se
    assert so.count("cluster-sim: accepted") == 1, so
    assert out.read_bytes() == (RENDER / "frozen.ppm").read_bytes()


def test_cluster_sim_dumps_the_state_as_it_then_is_with_a_final_tick_not_as_of_the_last_frame(sim_o2, tmp_path):
    """--period-ms 60000: the only frame tick is at the start, so a dump of the state as of the last tick would show
    the datagram; the final tick, STALE_MS on, makes it no data."""
    out = tmp_path / "d.ppm"
    live = Live(sim_o2, "--size", "320x120", "--period-ms", "60000", "--dump", out)
    try:
        live.send(dg(seq=1, **MOVING))
        time.sleep(0.9)
        rc, so, se = live.stop()
    finally:
        live.kill()
    assert rc == 0 and se == "", se
    assert out.read_bytes() == (RENDER / "no-data.ppm").read_bytes()


def test_cluster_sim_steps_a_live_datagram_at_its_own_time_not_at_zero(sim_o2, tmp_path):
    """--period-ms 60000, one datagram about 300 ms in, the end about 300 ms later: the datagram is 300 ms old at the
    final tick (fresh); taken at time 0 it would be over STALE_MS old (no data)."""
    out = tmp_path / "d.ppm"
    live = Live(sim_o2, "--size", "320x120", "--period-ms", "60000", "--dump", out)
    try:
        time.sleep(0.3)
        live.send(dg(seq=1, **MOVING))
        time.sleep(0.3)
        rc, so, se = live.stop()
    finally:
        live.kill()
    assert rc == 0 and se == "", se
    assert out.read_bytes() == (RENDER / "moving-d.ppm").read_bytes()


def test_cluster_sim_frames_blink_the_hazard_telltale_on_the_back_end_s_own_clock(sim_o2, tmp_path):
    frames = tmp_path / "frames"
    frames.mkdir()
    live = Live(sim_o2, "--size", "320x120", "--frames", frames, "--period-ms", "50", "--max-frames", "40")
    seq = [0]

    def lit():
        seq[0] += 1
        return dg(seq=seq[0], **dict(MOVING, hazard=1))

    try:
        for _ in range(30):
            live.send(lit())
            time.sleep(0.05)
        rc, so, se = live.stop(lit)
    finally:
        live.kill()
    assert rc == 0 and se == "", se
    pix = [p.read_bytes() for p in sorted(frames.iterdir())]
    assert (RENDER / "hazard-lit.ppm").read_bytes() in pix[1:]
    assert (RENDER / "hazard-dark.ppm").read_bytes() in pix[1:]
