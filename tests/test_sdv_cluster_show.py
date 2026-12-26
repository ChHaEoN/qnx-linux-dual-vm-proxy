"""Instrument cluster program under the renderer v2: the feed, the backup source, the mode, the view and the renderer joined
(sdv/cluster's cl_show.c and cl_app.c).

What is tested, and how:

- The goldens: each state of the cluster reached from a start by datagrams alone, through the real cl_step, cl_mode, cl_show
  and cl_r2, drawn by its dirty rectangles as the program draws it, equal to a whole draw of the same view, and held by
  sha256 to tests/fixtures/cluster/show/manifest-1920x1080.sha256 (no PPM is committed). Each one's view is also written out
  here by hand: the manifest holds the pixels, the fields hold what they mean.
- The transitions by 40 ms steps and at their edges: the bulb check's end, the loss and the return of each source, one lost
  slot, the autopilot's and the takeovers' layouts, a start again, one long step against many small ones.
- The properties over seeded streams of both sources with gaps, refusals and absent slots: what may never be in a view.
- The mapping, cl_show_view, on modes made by hand, for what cl_mode never gives.
- The program: cl_app.c behind a fake display, with two live senders, a flood on one port, the heartbeat's byte for each
  posted frame and its refusals, the end's counts, the one shot, and the program under the real cl-super built here: a hung
  post is killed, started again, and begins at the bulb check.
- cluster-pc, by the Makefile's target.

Nothing here is a result: every value is simulated and every number is a design value. The tests on real sockets and a real
clock hold an order of events or a count, never how long a thing took.

What this does NOT show: the QNX build, Screen, cl-super on a QNX host, that a display shows these pixels, any timing, a real
vehicle's values, and any safety property.

It needs gcc on Linux (WSL Ubuntu-24.04 or CI's tooling job); without it these tests skip, and under SDV_REQUIRE_GEN=1 they
fail instead. The manifest is rewritten, after a deliberate change of the renderer or of a state's script, with
`python3 -B tests/test_sdv_cluster_show.py regold` (gcc on Linux); `pictures DIR` in regold's place writes the pictures.
"""
import hashlib
import mmap
import os
import random
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
CLUSTER = REPO / "sdv" / "cluster"
MANIFEST = HERE / "fixtures" / "cluster" / "show" / "manifest-1920x1080.sha256"
SUFFIX = "-1920x1080.ppm"
REQUIRE_ENV = "SDV_REQUIRE_GEN"
WAIT_S = 60         # no wait is this long unless the test fails

_saved = sys.dont_write_bytecode
sys.dont_write_bytecode = True
if str(CLUSTER) not in sys.path:
    sys.path.insert(0, str(CLUSTER))
import clbackup as cb  # noqa: E402
import clfeed as cf  # noqa: E402

sys.dont_write_bytecode = _saved

CFLAGS = ("-std=c99", "-Wall", "-Wextra", "-ffp-contract=off")       # the design's
STRICT = ("-Werror", "-Wpedantic")
SAN = ("-O1", "-fsanitize=address,undefined", "-fno-sanitize-recover=all")
SOURCES = ("cl_app.c", "cl_step.c", "cl_feed.c", "cl_render.c", "cl_link.c", "cl_r2.c", "cl_r2_static.c", "cl_budget.c",
           "cl_show.c", "cl_net.c", "cl_layer.c", "cl_mode.c", "cl_backup.c")

# The numbers of cl_r2.h a view holds.
BOOT, NO_DATA, PRIMARY, BACKUP = range(4)
MANUAL, AUTO, TO1, TO2 = range(4)
E01, E02, E04 = 1, 2, 3
CHIP_E01, CHIP_E05, CHIP_E02, CHIP_E03_AUTOPILOT, CHIP_E03 = 1, 2, 3, 4, 5
STEP = 40           # cl_app.h's CL_APP_PERIOD_MS
STALE = 500         # cl_step.h's CL_STALE_MS


def _fields():
    """The view's fields by bit, from cl_r2.h's CL_VF_*."""
    text = (CLUSTER / "cl_r2.h").read_text(encoding="ascii")
    bits = {int(x, 16): n.lower() for n, x in re.findall(r"#define CL_VF_(\w+) (0x[0-9A-Fa-f]+)u", text)}
    return [bits[1 << i] for i in range(len(bits))]


FIELDS = _fields()

# One command a line. `at MS` sets the time, `feed HEX` and `backup HEX` take a datagram then, `qm 0|1` and `clock MIN` set an
# input, `view` makes one step and prints its view, `draw` draws it too, `frame OUT` also holds the canvas to a whole draw and
# writes it as a PPM (- for none), `policy BITS` sets cl_show's policy, `restart` begins the cluster again, `counts`
# prints the end's lines, and `pure SOURCE DRIVE CARD CHIPS MISSING COUNTDOWN SPEED_SRC GEAR_SRC` maps a mode made by hand
# with the step's state.
DRIVER_C = r"""
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "cl_app.h"
#include "cl_show.h"

static cl_step step;
static cl_show show;
static uint64_t now, gap;
static int clock_min = CL_SHOW_CLOCK_UNKNOWN;
static uint8_t policy;
static cl_canvas canvas, fresh;

static void make(cl_canvas *c)
{
	c->width = c->stride = CL_R2_W;
	c->height = CL_R2_H;
	c->pixels = calloc((size_t)CL_R2_W * CL_R2_H, sizeof(uint32_t));
	if (!c->pixels)
		exit(3);
}

static void begin(cl_r2 *r2)
{
	cl_step_init(&step);
	cl_show_init(&show, r2, CL_R2_LEVEL_DEFAULT);
	step.run.have = 1;		/* the scripts' run is followed from their first datagram on, not from the second */
	step.run.from = 1;
	show.policy = policy;
	gap = 0;
	clock_min = CL_SHOW_CLOCK_UNKNOWN;
}

static size_t bytes(const char *hex, unsigned char *b)
{
	size_t n = 0;
	unsigned int x;

	while (sscanf(hex + 2 * n, "%2x", &x) == 1)
		b[n++] = (unsigned char)x;
	return n;
}

static void print_view(const cl_view *v, int anim)
{
	printf("view t=%" PRIu64 " source=%d drive=%d anim=%d valid=%d hazard=%d gear=%d speed=%d needle=%d set=%d ax=%d "
		"ay=%d steer=%d odo=%d trip=%d range=%d temp=%d clock=%d takeover=%d", now, v->source, v->drive, anim, v->valid,
		v->hazard, (int)v->gear, (int)v->speed_kmh10, (int)v->needle_kmh10, (int)v->set_kmh10, (int)v->ax_cms2,
		(int)v->ay_cms2, (int)v->steer_d10, (int)v->odo_km, (int)v->trip_hm, (int)v->range_km, (int)v->temp_c,
		(int)v->clock_min, (int)v->takeover_s);
	printf(" age=%d e03=%d card=%d chip=%d speed_backup=%d gear_backup=%d reverse=%d qm=%d trail=%d dark=%d\n",
		(int)v->card_age_s, v->e03, v->card, v->chip, v->speed_backup, v->gear_backup, v->reverse, v->qm, v->n_trail,
		v->dark);
}

static void one_step(cl_view *v)
{
	cl_tick(&step, now);
	cl_show_step(&show, &step, gap, clock_min, now, v);
	gap = 0;
}

static void draw(const cl_view *v)
{
	if (cl_show_frame(&show, &canvas, v, now) != 0) {
		printf("err draw\n");
		exit(4);
	}
}

static void frame(const char *out)
{
	cl_view v;
	FILE *f;

	one_step(&v);
	draw(&v);
	if (cl_r2_draw(show.r2, &fresh, &v, now, show.mode.anim_q, show.level, 1, NULL) < 0 ||
		memcmp(canvas.pixels, fresh.pixels, (size_t)CL_R2_W * CL_R2_H * sizeof(uint32_t)) != 0) {
		printf("err the dirty frame is not the whole one\n");
		exit(4);
	}
	if (strcmp(out, "-") != 0) {
		f = fopen(out, "wb");
		if (!f || cl_ppm_write(f, &canvas) != 0 || fclose(f) != 0)
			exit(5);
	}
	print_view(&v, show.mode.anim_q);
}

static void pure(const char *s)
{
	int a[8];
	cl_mode m;
	cl_mode_in in;
	cl_view v;

	if (sscanf(s, "%d %d %d %d %d %d %d %d", &a[0], &a[1], &a[2], &a[3], &a[4], &a[5], &a[6], &a[7]) != 8)
		exit(2);
	cl_mode_init(&m);
	memset(&in, 0, sizeof in);
	cl_tick(&step, now);
	in.primary = step.state;
	in.since_accepted_ms = cl_step_since_accepted(&step);
	in.backup.speed_kmh10 = 333;
	in.backup.gear = -1;
	m.source = (uint8_t)a[0];
	m.drive = (uint8_t)a[1];
	m.card = (uint8_t)a[2];
	m.chips = (uint8_t)a[3];
	m.missing = (uint16_t)a[4];
	m.countdown = (uint8_t)a[5];
	m.speed_src = (uint8_t)a[6];
	m.gear_src = (uint8_t)a[7];
	memset(&v, 0xA5, sizeof v);
	cl_show_view(&m, &in, &v);
	print_view(&v, 0);
}

/* cl_show_args on the words after `args`: its return, the policy the next show has, and the words it left. */
static int args(int argc, char **argv)
{
	int i, r = cl_show_args(&argc, argv);
	cl_show *made = r == 0 ? cl_app_r2_ops.create(CL_R2_W, CL_R2_H, 0, 0) : NULL;

	printf("%d %d", r, made ? made->policy : -1);
	for (i = 1; r == 0 && i < argc; i++)
		printf(" %s", argv[i]);
	printf("\n");
	if (made)
		cl_app_r2_ops.destroy(made);
	return 0;
}

int main(int argc, char **argv)
{
	static char line[4096], op[16], arg[4000];
	static unsigned char b[4096];
	cl_r2 *r2;
	cl_view v;

	if (argc > 1)
		return args(argc - 1, argv + 1);
	r2 = cl_r2_create(CL_R2_W, CL_R2_H, 0);
	if (!r2)
		return 3;
	make(&canvas);
	make(&fresh);
	begin(r2);
	while (fgets(line, sizeof line, stdin)) {
		arg[0] = '\0';
		if (sscanf(line, "%15s %3999[^\n]", op, arg) < 1)
			continue;
		if (!strcmp(op, "at")) {
			now = strtoull(arg, NULL, 10);
		} else if (!strcmp(op, "feed")) {
			printf("feed %d\n", cl_app_take(&step, &gap, now, 1, b, bytes(arg, b)));
		} else if (!strcmp(op, "backup")) {
			printf("backup %d\n", cl_backup_rx_step(&show.backup, now, b, bytes(arg, b)));
		} else if (!strcmp(op, "qm")) {
			show.qm_fresh = (uint8_t)atoi(arg);
		} else if (!strcmp(op, "policy")) {
			show.policy = policy = (uint8_t)atoi(arg);
		} else if (!strcmp(op, "clock")) {
			clock_min = atoi(arg);
		} else if (!strcmp(op, "view")) {
			one_step(&v);
			print_view(&v, show.mode.anim_q);
		} else if (!strcmp(op, "draw")) {
			one_step(&v);
			draw(&v);
			print_view(&v, show.mode.anim_q);
		} else if (!strcmp(op, "frame")) {
			frame(arg);
		} else if (!strcmp(op, "pure")) {
			pure(arg);
		} else if (!strcmp(op, "restart")) {
			begin(r2);
		} else if (!strcmp(op, "counts")) {
			cl_show_counts(&show, &step, stdout);
		} else {
			return 2;
		}
	}
	free(canvas.pixels);
	free(fresh.pixels);
	cl_r2_destroy(r2);
	return 0;
}
"""

# cl_app_main behind a fake display. Each post is a line `post N` in the file LOG; the table is the real one, whose draw adds
# a line `mode ...` to LOG when what the cluster shows is another than the frame before. FAIL_POST=N: post N fails.
# HANG_POST=N: post N never returns, once (the file HANG_ONCE marks it). CLOCK=MIN: --clock's fake clock.
APP_C = r"""
#define _POSIX_C_SOURCE 200809L
#include <arpa/inet.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>
#include "cl_app.h"
#include "cl_show.h"

static cl_canvas canvas;
static FILE *logf;
static long posts;

static long env(const char *name, long def)
{
	const char *s = getenv(name);

	return s ? atol(s) : def;
}

static int fk_frame(void *impl, cl_canvas *c)
{
	(void)impl;
	*c = canvas;
	return 0;
}

static int fk_show(void *impl)
{
	long n = posts++;
	FILE *f;

	(void)impl;
	if (n == env("HANG_POST", -1)) {
		f = fopen(getenv("HANG_ONCE"), "r");
		if (!f) {
			f = fopen(getenv("HANG_ONCE"), "w");
			if (f)
				fclose(f);
			for (;;)
				pause();
		}
		fclose(f);
	}
	if (n == env("FAIL_POST", -1))
		return -1;
	fprintf(logf, "post %ld\n", n);
	fflush(logf);
	return 0;
}

static int fk_open(cl_app_display *d, int route, int width, int height)
{
	(void)route;
	canvas.width = canvas.stride = width ? width : CL_APP_FULL_W;
	canvas.height = width ? height : CL_APP_FULL_H;
	canvas.pixels = calloc((size_t)canvas.width * (size_t)canvas.height, sizeof(uint32_t));
	if (!canvas.pixels)
		return -1;
	fprintf(logf, "open\n");
	fflush(logf);
	d->width = canvas.width;
	d->height = canvas.height;
	d->frame = fk_frame;
	d->show = fk_show;
	d->impl = NULL;
	return 0;
}

static int fk_draw(void *r2, const cl_canvas *c, const cl_step *step, uint64_t longest_gap_ms, int clock_min, uint64_t now_ms)
{
	static char last[200];
	char s[200];
	int r = cl_app_r2_ops.draw(r2, c, step, longest_gap_ms, clock_min, now_ms);
	const cl_mode *m = &((cl_show *)r2)->mode;

	snprintf(s, sizeof s, "mode source=%d drive=%d card=%d chips=%d speed_src=%d gear_src=%d clock=%d level=%d", m->source,
		m->drive, m->card, m->chips, m->speed_src, m->gear_src, clock_min, ((cl_show *)r2)->level);
	if (strcmp(s, last) != 0) {
		fprintf(logf, "%s\n", s);
		fflush(logf);
		strcpy(last, s);
	}
	return r;
}

/* ECHO=1: each datagram of the backup source sends itself again to the same port before it is taken, so that its socket is
 * never empty. */
static void fk_backup(void *r2, uint64_t now_ms, uint64_t from, const unsigned char *buf, size_t len)
{
	static int fd = -1;
	struct sockaddr_in to;

	if (env("ECHO", 0)) {
		if (fd < 0)
			fd = socket(AF_INET, SOCK_DGRAM, 0);
		memset(&to, 0, sizeof to);
		to.sin_family = AF_INET;
		to.sin_port = htons((uint16_t)env("BACKUP_PORT", 0));
		to.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
		(void)sendto(fd, buf, len, 0, (const struct sockaddr *)&to, sizeof to);
	}
	cl_app_r2_ops.backup(r2, now_ms, from, buf, len);
}

/* REALTIME=S: the host's time of day stands at S; the linker's --wrap hands every clock_gettime here.
 * MONO=FILE: the monotonic clock stands at the ns in the file's first eight bytes until the test writes others. */
int __real_clock_gettime(clockid_t id, struct timespec *ts);
int __wrap_clock_gettime(clockid_t id, struct timespec *ts);

int __wrap_clock_gettime(clockid_t id, struct timespec *ts)
{
	if (id == CLOCK_REALTIME && getenv("REALTIME")) {
		ts->tv_sec = env("REALTIME", 0);
		ts->tv_nsec = 0;
		return 0;
	}
	if (id == CLOCK_MONOTONIC && getenv("MONO")) {
		static const volatile uint64_t *mono;
		uint64_t ns;

		if (!mono)
			mono = mmap(NULL, sizeof *mono, PROT_READ, MAP_SHARED, open(getenv("MONO"), O_RDONLY), 0);
		if ((const void *)mono == MAP_FAILED)
			return -1;
		ns = *mono;
		ts->tv_sec = (time_t)(ns / 1000000000u);
		ts->tv_nsec = (long)(ns % 1000000000u);
		return 0;
	}
	return __real_clock_gettime(id, ts);
}

static int fk_clock(void)
{
	return (int)env("CLOCK", -1);
}

int main(int argc, char **argv)
{
	static cl_app_r2 ops;
	cl_app_platform p;

	logf = fopen(getenv("LOG"), "a");
	if (!logf)
		return 99;
	if (cl_show_args(&argc, argv) != 0)
		return 2;
	ops = cl_app_r2_ops;
	ops.draw = fk_draw;
	ops.backup = fk_backup;
	memset(&p, 0, sizeof p);
	p.open = fk_open;
	p.addr = 0x7F000001u;
	p.port = (uint16_t)env("PORT", 0);
	p.backup_port = (uint16_t)env("BACKUP_PORT", 0);
	p.period_ms = CL_APP_PERIOD_MS;
	p.r2 = &ops;
	p.clock_min = getenv("CLOCK") ? fk_clock : NULL;
	return cl_app_main(argc, argv, &p);
}
"""


# ============================================================ the builds

def _missing(what):
    value = os.environ.get(REQUIRE_ENV)
    if value == "1":
        pytest.fail("%s=1 and the cluster show tests need %s" % (REQUIRE_ENV, what), pytrace=False)
    if value not in (None, "", "0"):
        pytest.fail("%s is %r: it is 1, or unset (a mistyped switch must not read as off)" % (REQUIRE_ENV, value),
                    pytrace=False)
    pytest.skip("needs %s" % what)


def _gcc():
    gcc = shutil.which("gcc")
    if gcc is None or not sys.platform.startswith("linux"):
        _missing("gcc on Linux")
    return gcc


def build(gcc, d, name, text, *opts):
    src = Path(d) / (name + ".c")
    src.write_text(text, encoding="ascii")
    out = Path(d) / name
    cp = subprocess.run([gcc, *CFLAGS, *STRICT, *opts, "-I", str(CLUSTER), "-o", str(out), str(src),
                         *(str(CLUSTER / s) for s in SOURCES), "-lm"], capture_output=True, text=True, timeout=600)
    assert cp.returncode == 0, cp.stderr
    return out


@pytest.fixture(scope="module")
def driver(tmp_path_factory):
    return build(_gcc(), tmp_path_factory.mktemp("show"), "show", DRIVER_C, "-O2")


@pytest.fixture(scope="module")
def app(tmp_path_factory):
    return build(_gcc(), tmp_path_factory.mktemp("showapp"), "app", APP_C, "-O2", "-Wl,--wrap=clock_gettime")


# ============================================================ the scripts

V1 = {"v": 20.0, "a_x": 0.8, "steer": 4.0, "ctl_v": 22.5, "gear": 3, "hazard": 0}
V2 = dict(V1, a_y=-1.2, odo_m=12345000, trip_m=54300, range_m=312000, temp=18.0, engage=0, takeover=0)
AUTOPILOT = dict(V2, engage=1)
TAKEOVER_1 = dict(AUTOPILOT, takeover=1, takeover_left_ms=8000)
TAKEOVER_2 = dict(AUTOPILOT, takeover=2, takeover_left_ms=3000)
BK = {"v_mms": 15000, "gear": 2}


class Script:
    """The driver's lines: datagrams of both sources with their own seqs, at the times given."""

    def __init__(self):
        self.lines = []
        self.seq = self.bseq = 0

    def op(self, *words):
        self.lines.append(" ".join(str(w) for w in words))
        return self

    def at(self, ms):
        return self.op("at", ms)

    def feed(self, slots):
        """A datagram of the feed: v2 when it names a slot v1 has not, v1 else; bytes as they are."""
        if isinstance(slots, bytes):
            return self.op("feed", slots.hex())
        self.seq += 1
        version = cf.encode2 if set(slots) - set(V1) else cf.encode
        return self.op("feed", version(self.seq, 0, **slots).hex())

    def backup(self, slots):
        if isinstance(slots, bytes):
            return self.op("backup", slots.hex())
        self.bseq += 1
        return self.op("backup", cb.encode(self.bseq, 0, **slots).hex())

    def run(self, start, end, feed=None, backup=None, each="view"):
        """Frames STEP apart over start <= t < end, each after its datagrams."""
        for t in range(start, end, STEP):
            self.at(t)
            if feed is not None:
                self.feed(feed)
            if backup is not None:
                self.backup(backup)
            if each:
                self.op(each)
        return self

    def see(self, t, what="view", feed=None, backup=None):
        return self.run(t, t + 1, feed, backup, what)

    def to(self, out):
        """The golden's frame written to out."""
        self.lines = [ln.replace("frame %s", "frame %s" % out) for ln in self.lines]
        return self


def play(drv, script):
    cp = subprocess.run([str(drv)], input="\n".join(script.lines) + "\n", capture_output=True, text=True, timeout=600)
    assert cp.returncode == 0, (cp.returncode, cp.stdout[-300:], cp.stderr[-2000:])
    return cp.stdout.splitlines()


def parse(line):
    d = {k: int(v) for k, v in (w.split("=") for w in line.split()[1:])}
    for key in ("valid", "e03"):
        d[key] = {f for i, f in enumerate(FIELDS) if d[key] >> i & 1}
    return d


def views(drv, script):
    return [parse(ln) for ln in play(drv, script) if ln.startswith("view ")]


def last(drv, script):
    return views(drv, script)[-1]


def without(slots, *names):
    return {k: v for k, v in slots.items() if k not in names}


BAD_V1 = cf.encode(1, 0, v=20.0)[:5] + b"\x81" + cf.encode(1, 0, v=20.0)[6:]
BAD_V2 = cf.encode2(1, 0, v=20.0)[:95] + b"\x01"
SETTLED = 4000      # past the bulb check, the hold and the layout's animation; the blink is lit


# ============================================================ the goldens

def g_boot():
    return Script().see(0, "frame %s", feed=V2)


def g_no_data_never():
    return Script().run(0, 2000).see(2000, "frame %s")


def g_no_data_lost():
    return Script().run(0, 3000, V2).run(3000, 6000).see(6000, "frame %s")


def _refused(bad):
    return Script().run(0, 3000, bad).see(3000, "frame %s", feed=bad)


def g_reject_order():
    old = cf.encode2(1, 0, **V2)
    return Script().run(0, 3000, V2).run(3000, 3640, old).see(3640, "frame %s", feed=old)


def _steady(slots, backup=None):
    return Script().run(0, SETTLED, slots, backup).see(SETTLED, "frame %s", slots, backup)


def g_hazard_dark():
    lit = dict(V2, hazard=1)
    return Script().run(0, SETTLED + 360, lit).see(SETTLED + 360, "frame %s", feed=lit)


def g_autopilot():
    s = Script().run(0, SETTLED - 400, AUTOPILOT)
    for i, t in enumerate(range(SETTLED - 400, SETTLED, STEP)):
        s.see(t, "draw", feed=dict(AUTOPILOT, a_x=0.1 * i, a_y=-0.12 * i))
    return s.see(SETTLED, "frame %s", feed=dict(AUTOPILOT, a_x=0.9, a_y=-1.2))


def g_autopilot_unknown():
    lost = without(AUTOPILOT, "takeover")
    return Script().run(0, SETTLED, AUTOPILOT).run(SETTLED, SETTLED + 600, lost).see(SETTLED + 600, "frame %s", feed=lost)


def _takeover(slots, after):
    s = Script().run(0, SETTLED, AUTOPILOT)
    return s.run(SETTLED, SETTLED + after, slots).see(SETTLED + after, "frame %s", feed=slots)


def g_scene_empty():
    return Script().op("qm", 1).run(0, SETTLED, V2).see(SETTLED, "frame %s", feed=V2)


ALL1 = {"speed", "set", "gear", "ax", "steer", "hazard"}
ALL2 = ALL1 | {"ay", "odo", "trip", "range", "temp"}
# What each slot of V1 and V2 is in a view.
IS1 = {"speed": 720, "needle": 720, "set": 810, "gear": 3, "ax": 80, "steer": 40}
IS2 = dict(IS1, ay=-120, odo=12345, trip=543, range=312, temp=18)
LIVE1 = dict(IS1, source=PRIMARY, valid=ALL1)
LIVE2 = dict(IS2, source=PRIMARY, valid=ALL2)
FROM_BACKUP = dict(speed=540, needle=540, gear=2, speed_backup=1, gear_backup=1)
ON_BACKUP = dict(FROM_BACKUP, source=BACKUP, valid={"speed", "gear"})
TIMED = dict(LIVE2, valid=ALL2 | {"takeover"})

# name: (the script, the view's fields that are not 0, empty or -1 for the age)
GOLDENS = {
    "boot": (g_boot, {}),
    "no-data-never": (g_no_data_never, dict(source=NO_DATA, card=E01)),
    "no-data-lost": (g_no_data_lost, dict(source=NO_DATA, card=E01, age=3)),
    "reject-v1": (lambda: _refused(BAD_V1), dict(source=NO_DATA, card=E02)),
    "reject-v2": (lambda: _refused(BAD_V2), dict(source=NO_DATA, card=E02)),
    "reject-order": (g_reject_order, dict(source=NO_DATA, card=E02, age=0)),
    "manual-v1": (lambda: _steady(V1), LIVE1),
    "manual-v2": (lambda: _steady(V2), LIVE2),
    "hazard-lit": (lambda: _steady(dict(V2, hazard=1)), dict(LIVE2, hazard=1)),
    "hazard-dark": (g_hazard_dark, dict(LIVE2, hazard=1)),
    "hazard-unknown": (lambda: _steady(without(V2, "hazard")),
                       dict(LIVE2, valid=ALL2 - {"hazard"}, e03={"hazard"}, chip=CHIP_E03)),
    "reverse": (lambda: _steady(dict(V2, gear=-1, v=1.0, ctl_v=1.5)),
                dict(LIVE2, gear=-1, speed=36, needle=36, set=54, reverse=1)),
    "values-missing": (lambda: _steady(without(V2, "v", "gear", "steer")),
                       dict(without(LIVE2, "speed", "needle", "gear", "steer"), valid=ALL2 - {"speed", "gear", "steer"},
                            e03={"speed", "gear", "steer"}, chip=CHIP_E03)),
    "autopilot": (g_autopilot, dict(LIVE2, drive=AUTO, anim=1000, ax=90, trail=8)),
    "autopilot-unknown": (g_autopilot_unknown, dict(LIVE2, e03={"autopilot"}, chip=CHIP_E03_AUTOPILOT)),
    "takeover-1-first": (lambda: _takeover(TAKEOVER_1, 0), dict(TIMED, drive=TO1, anim=1000, takeover=8)),
    "takeover-1-midway": (lambda: _takeover(TAKEOVER_1, 520), dict(TIMED, drive=TO1, anim=480, takeover=8)),
    "takeover-1-manual": (lambda: _takeover(TAKEOVER_1, 1040), dict(TIMED, drive=TO1, takeover=8)),
    "takeover-2-time": (lambda: _takeover(TAKEOVER_2, 0), dict(TIMED, drive=TO2, takeover=3)),
    "takeover-2-no-time": (lambda: _takeover(without(TAKEOVER_2, "takeover_left_ms"), 0), dict(LIVE2, drive=TO2)),
    "backup": (lambda: _steady(None, BK), dict(ON_BACKUP, chip=CHIP_E01)),
    "backup-rejects": (lambda: _steady(BAD_V2, BK), dict(ON_BACKUP, chip=CHIP_E02)),
    "disagreement": (lambda: _steady(V2, BK), {**LIVE2, **FROM_BACKUP, "chip": CHIP_E05}),
    "disagreement-autopilot": (lambda: _steady(AUTOPILOT, BK),
                               {**LIVE2, **FROM_BACKUP, "chip": CHIP_E05, "drive": AUTO, "anim": 1000}),
    "scene-empty": (g_scene_empty, dict(LIVE2, qm=1)),
}


def golden_frame(drv, name, out):
    return last(drv, GOLDENS[name][0]().to(out))


def full(**fields):
    """A view, every field not named as in an empty one."""
    want = dict.fromkeys(("source drive anim hazard gear speed needle set ax ay steer odo trip range temp clock takeover card "
                          "chip speed_backup gear_backup reverse qm trail dark").split(), 0)
    want.update(age=-1, valid=set(), e03=set())
    want.update(fields)
    return want


def manifest():
    pairs = (ln.split("  ") for ln in MANIFEST.read_text(encoding="ascii").splitlines())
    return {name: digest for digest, name in pairs}


@pytest.mark.parametrize("name", list(GOLDENS))
def test_each_state_reached_by_datagrams_has_its_view_and_its_pixels(driver, tmp_path, name):
    out = tmp_path / (name + SUFFIX)
    got = golden_frame(driver, name, out)
    del got["t"]
    assert got == full(**GOLDENS[name][1])
    assert hashlib.sha256(out.read_bytes()).hexdigest() == manifest()[name + SUFFIX], "the new render is %s" % out


def test_the_manifest_names_each_state_once_in_order():
    assert list(manifest()) == [n + SUFFIX for n in GOLDENS]
    raw = MANIFEST.read_bytes()
    assert b"\r" not in raw and raw.endswith(b"\n") and len(raw.splitlines()) == len(GOLDENS)


def test_the_goldens_differ_where_their_states_differ():
    m = {n[:-len(SUFFIX)]: h for n, h in manifest().items()}
    assert m["reject-v1"] == m["reject-v2"] == m["reject-order"]        # the same card, whichever rule refused
    rest = [h for n, h in m.items() if n not in ("reject-v2", "reject-order")]
    assert len(set(rest)) == len(rest)


def test_every_state_also_holds_under_the_sanitizers(tmp_path):
    gcc = _gcc()
    probe = tmp_path / "p.c"
    probe.write_text("int main(void) { return 0; }\n", encoding="ascii")
    made = subprocess.run([gcc, *SAN, "-o", str(tmp_path / "p"), str(probe)], capture_output=True, timeout=120)
    if made.returncode != 0 or subprocess.run([str(tmp_path / "p")], capture_output=True, timeout=120).returncode != 0:
        pytest.skip("gcc does not link and run a sanitizer build here")
    drv = build(gcc, tmp_path, "sanshow", DRIVER_C, *SAN)
    s = Script()
    for make, _want in GOLDENS.values():
        s.op("restart")
        s.lines += make().to("-").lines
    assert len(views(drv, s)) > 1000


def test_the_states_hold_at_o0_too(tmp_path):
    drv = build(_gcc(), tmp_path, "show0", DRIVER_C, "-O0")
    for name in ("autopilot", "backup"):
        out = tmp_path / "o0.ppm"
        golden_frame(drv, name, out)
        assert hashlib.sha256(out.read_bytes()).hexdigest() == manifest()[name + SUFFIX]


# ============================================================ the transitions

def test_the_bulb_check_ends_at_1500_ms_and_what_came_before_it_does_not_count(driver):
    s = Script().run(0, 1480, V2).see(1499).see(1500).run(1520, 2480, V2).see(2499, feed=V2).see(2500, feed=V2)
    got = {v["t"]: v["source"] for v in views(driver, s)}
    assert (got[1499], got[1500]) == (BOOT, NO_DATA)
    assert (got[2440], got[2499], got[2500]) == (NO_DATA, NO_DATA, PRIMARY)


@pytest.mark.parametrize("backup, then", [(None, NO_DATA), (BK, BACKUP)])
def test_a_source_is_lost_at_500_ms_and_the_primary_is_back_after_1000(driver, backup, then):
    s = Script().run(0, SETTLED, V2, backup)
    end = SETTLED - STEP                                # the last datagram's time
    for t in (end + 480, end + 499, end + 500, end + 540):
        s.see(t, backup=backup)
    back = end + 600
    s.run(back, back + 999, V2, backup).see(back + 999, feed=V2, backup=backup).see(back + 1000, feed=V2, backup=backup)
    got = {v["t"]: v for v in views(driver, s)}
    lost = got[end + 499]
    if backup is None:
        assert lost["speed"] == 720 and lost["valid"] == ALL2
    assert lost["source"] == PRIMARY
    assert got[end + 500]["source"] == then and got[end + 540]["source"] == then
    assert got[back + 999]["source"] == then and got[back + 1000]["source"] == PRIMARY
    if then == BACKUP:
        # the hold: the primary's own values stay away, its hazard is known again
        assert got[back + 999]["valid"] == {"speed", "gear", "hazard"} and got[back + 999]["speed"] == 540
        assert got[end + 540]["valid"] == {"speed", "gear"}


def test_the_backup_is_lost_at_500_ms_of_the_same_clock(driver):
    end = SETTLED - STEP
    got = views(driver, Script().run(0, SETTLED, None, BK).see(end + 499).see(end + 500))
    assert [v["source"] for v in got[-2:]] == [BACKUP, NO_DATA]


SLOT_OF = {"speed": "v", "set": "ctl_v", "gear": "gear", "ax": "a_x", "ay": "a_y", "steer": "steer", "odo": "odo_m",
           "trip": "trip_m", "range": "range_m", "temp": "temp"}


@pytest.mark.parametrize("field", list(SLOT_OF))
def test_a_slot_the_feed_stops_sending_keeps_its_value_until_500_ms_and_alone_becomes_an_em_dash(driver, field):
    less = without(V2, SLOT_OF[field])
    end = SETTLED - STEP
    s = Script().run(0, SETTLED, V2).run(SETTLED, SETTLED + 440, less).see(end + 499, feed=less).see(end + 500, feed=less)
    before, after = views(driver, s)[-2:]
    assert before["valid"] == ALL2 and before[field] == IS2[field] and before["chip"] == 0
    assert after["valid"] == ALL2 - {field} and after[field] == 0
    assert after["e03"] == {field} and after["chip"] == CHIP_E03
    assert {k: after[k] for k in IS2 if k not in (field, "needle")} == without(IS2, field, "needle")


def test_the_hazard_is_not_known_as_soon_as_a_datagram_comes_without_it(driver):
    s = Script().run(0, SETTLED, dict(V2, hazard=1)).see(SETTLED, feed=without(V2, "hazard"))
    got = views(driver, s)
    assert got[-2]["hazard"] == 1 and "hazard" in got[-2]["valid"]
    assert got[-1]["hazard"] == 0 and "hazard" not in got[-1]["valid"] and got[-1]["e03"] == {"hazard"}


def test_the_autopilot_s_layout_comes_and_goes_over_a_second_and_the_values_do_not_wait_for_it(driver):
    s = Script().run(0, SETTLED, V2).run(SETTLED, SETTLED + 1200, AUTOPILOT).run(SETTLED + 1200, SETTLED + 2400, V2)
    got = {v["t"]: v for v in views(driver, s)}
    assert [got[SETTLED + d]["anim"] for d in (0, 40, 520, 1000, 1160)] == [0, 40, 520, 1000, 1000]
    assert [got[SETTLED + 1200 + d]["anim"] for d in (40, 480, 1000)] == [960, 520, 0]
    assert all(v["speed"] == 720 and "speed" in v["valid"] for t, v in got.items() if t >= SETTLED)
    assert got[SETTLED]["drive"] == AUTO and got[SETTLED + 1200]["drive"] == MANUAL


def test_takeover_2_cuts_takeover_1_s_animation_short(driver):
    s = Script().run(0, SETTLED, AUTOPILOT).run(SETTLED, SETTLED + 400, TAKEOVER_1).see(SETTLED + 400, feed=TAKEOVER_2)
    got = views(driver, s)
    assert got[-2]["drive"] == TO1 and 0 < got[-2]["anim"] < 1000
    assert got[-1]["drive"] == TO2 and got[-1]["anim"] == 0 and got[-1]["takeover"] == 3


def test_a_time_left_is_only_shown_with_the_level_it_came_with(driver):
    nine = dict(TAKEOVER_1, takeover_left_ms=9000)
    s = Script().run(0, SETTLED, AUTOPILOT).run(SETTLED, SETTLED + 80, nine)
    s.see(SETTLED + 80, feed=without(TAKEOVER_2, "takeover_left_ms"))
    s.see(SETTLED + 120, feed=TAKEOVER_2).see(SETTLED + 160, feed=nine)
    got = views(driver, s)[-4:]
    assert [(v["drive"], v["takeover"], "takeover" in v["valid"]) for v in got] == [
        (TO1, 9, True), (TO2, 0, False), (TO2, 3, True), (TO2, 0, False)]


@pytest.mark.parametrize("name", [n for n in GOLDENS if n != "boot"])
def test_a_start_again_shows_the_bulb_check_and_nothing_of_the_state_before(driver, name):
    got = last(driver, GOLDENS[name][0]().to("-").op("restart").op("view"))
    del got["t"]
    assert got == full()


@pytest.mark.parametrize("state", ["manual-v2", "backup", "autopilot"])
def test_one_step_of_10_s_with_nothing_received_ends_as_250_small_ones_do(driver, state):
    ends = []
    for many in (False, True):
        s = GOLDENS[state][0]().to("-")
        if many:
            s.run(SETTLED + STEP, SETTLED + 10000)
        ends.append(last(driver, s.see(SETTLED + 10000)))
        del ends[-1]["trail"]                           # of drawn frames, and drawn under the primary alone
    assert ends[0] == ends[1] and ends[0]["source"] == NO_DATA and ends[0]["valid"] == set()


def test_a_long_step_over_a_feed_that_never_stopped_stays_and_one_over_a_gap_does_not(driver):
    for sent, source in ((range(0, 2000, 40), PRIMARY), ((0, 40, 1960), NO_DATA), ((0, 1900, 1940), NO_DATA),
                         ((1980,) * 9, NO_DATA)):
        s = Script().run(0, SETTLED, V2)
        for dt in sent:
            s.see(SETTLED + dt, None, feed=V2)
        assert last(driver, s.see(SETTLED + 1980))["source"] == source


@pytest.mark.parametrize("step, source", [(499, BACKUP), (500, NO_DATA), (3000, NO_DATA)])
def test_a_backup_datagram_read_after_a_long_step_is_not_taken_as_new(driver, step, source):
    s = Script().run(0, SETTLED, None, BK)
    end = SETTLED - STEP + step
    got = views(driver, s.see(end, backup=BK).run(end + STEP, end + 1040, None, BK))
    after = {v["t"]: v for v in got}
    assert after[end]["source"] == source
    if source == NO_DATA:
        assert after[end]["valid"] == set() and after[end + 960]["source"] == NO_DATA
        assert got[-1]["source"] == NO_DATA or got[-1]["t"] >= end + 1000


# ============================================================ each input on its own

def test_the_speed_and_the_gear_of_the_backup_are_taken_and_tagged_one_by_one(driver):
    only_speed = last(driver, Script().run(0, SETTLED, None, {"v_mms": 15000}))
    assert only_speed["valid"] == {"speed"} and (only_speed["speed_backup"], only_speed["gear_backup"]) == (1, 0)
    # the sources disagree on the speed, and the backup has no gear: the primary's gear stays, untagged
    mixed = last(driver, Script().run(0, SETTLED, V2, {"v_mms": 15000}))
    assert (mixed["speed"], mixed["speed_backup"]) == (540, 1) and (mixed["gear"], mixed["gear_backup"]) == (3, 0)
    assert mixed["chip"] == CHIP_E05 and mixed["valid"] == ALL2
    # they agree: the primary's are drawn, and no tag
    agree = last(driver, Script().run(0, SETTLED, V2, {"v_mms": 20000, "gear": 3}))
    assert (agree["speed_backup"], agree["gear_backup"], agree["chip"]) == (0, 0, 0)


def test_the_needle_is_the_eased_one_for_the_primary_and_the_speed_itself_for_the_backup(driver):
    fast, slow = dict(V2, v=40.0), dict(V2, v=10.0)
    got = last(driver, Script().run(0, SETTLED, V2).see(SETTLED, feed=fast))
    assert got["speed"] == got["needle"] == 1440, "up at once: never less than the speed (UN R39, 5.4)"
    got = last(driver, Script().run(0, SETTLED, V2).see(SETTLED, feed=slow).see(SETTLED + 40, feed=slow))
    assert got["speed"] == 360 and 360 < got["needle"] < 720, "down it eases"
    got = last(driver, Script().run(0, SETTLED, None, BK).see(SETTLED, backup={"v_mms": 30000, "gear": 2}))
    assert got["speed"] == got["needle"] == 1080


def test_a_reverse_gear_of_either_source_is_reverse(driver):
    assert last(driver, Script().run(0, SETTLED, None, {"v_mms": 500, "gear": -1}))["reverse"] == 1
    assert last(driver, Script().run(0, SETTLED, None, {"v_mms": 500, "gear": 0}))["reverse"] == 0


AFRESH = 1              # cl_mode.h's CL_MODE_ALERT_AFRESH


def test_a_new_request_flashes_the_edges_while_an_earlier_one_stands(driver):
    """--takeover-alert afresh: Autoware is normal again and asks a second time, and nobody has taken the car between."""
    def flashes(policy):
        s = Script().op("policy", policy).run(0, SETTLED, AUTOPILOT).run(SETTLED, SETTLED + 4000, TAKEOVER_2)
        s.run(SETTLED + 4000, SETTLED + 5000, AUTOPILOT).run(SETTLED + 5000, SETTLED + 9000, TAKEOVER_2)
        rows = [v for v in views(driver, s) if v["t"] >= SETTLED]
        assert all(v["drive"] == TO2 for v in rows)
        return {v["t"] - SETTLED for v in rows if v["dark"]}
    dark = flashes(AFRESH)
    assert dark and flashes(0) == set()
    assert {t // 1000 for t in dark} == {0, 1, 2, 5, 6, 7}, "three seconds from each request, and none between"
    assert all(t % 1000 % 500 >= 250 for t in dark)


@pytest.mark.parametrize("words, said", [
    ("--renderer v2", "0 1 --renderer v2"), ("--takeover-alert steady --renderer v2", "0 0 --renderer v2"), ("--takeover-alert steady", "0 0"),
    ("", "0 0"), ("--renderer v1", "0 0 --renderer v1"), ("--renderer v2 --takeover-alert steady", "0 0 --renderer v2"),
    ("--takeover-alert afresh --renderer v2 --clock", "0 1 --renderer v2 --clock"), ("--takeover-alert", "-1 -1"),
    ("--renderer v2 --takeover-alert red", "-1 -1"), ("--takeover-alert afresh --renderer v1", "-1 -1"),
    ("--takeover-alert steady --takeover-alert steady", "-1 -1"), ("--takeover-alert --renderer v2", "-1 -1")])
def test_the_policy_s_command_line(driver, words, said):
    """The renderer v2 alerts at each new request unless it is told not to; v1 knows no alert."""
    cp = subprocess.run([str(driver), "args", *words.split()], capture_output=True, text=True, timeout=60)
    assert (cp.returncode, cp.stdout) == (0, said + "\n") and bool(cp.stderr) == said.startswith("-1")


def test_both_back_ends_take_the_policy_s_options():
    for name in ("qnx_cluster.c", "cluster_pc.c"):
        assert "if (scene < 0 || cl_show_args(&argc, argv) != 0)" in (CLUSTER / name).read_text(encoding="ascii"), name


def test_the_time_of_day_is_shown_in_every_state_and_only_when_it_is_known(driver):
    for make in (g_boot, g_no_data_never, g_autopilot):
        s = make().to("-")
        unknown = last(driver, s)
        known = last(driver, s.op("clock", 754).op("view"))
        assert "clock" not in unknown["valid"] and unknown["clock"] == 0
        assert "clock" in known["valid"] and known["clock"] == 754


def test_the_card_s_age_is_whole_seconds_up_to_an_hour_and_none_before_the_first_datagram(driver):
    end = SETTLED - STEP
    s = Script().run(0, SETTLED, V2).see(end + 999).see(end + 1000).see(end + 3599999).see(end + 3600000)
    assert [v["age"] for v in views(driver, s)[-4:]] == [0, 1, 3599, -1]
    assert last(driver, Script().run(0, 2000))["age"] == -1


def test_the_trail_is_the_last_eight_drawn_frames_and_is_emptied_by_a_frame_with_no_point(driver):
    s = Script().run(0, SETTLED, V2).run(SETTLED, SETTLED + 360, V2, each="draw")
    s.run(SETTLED + 360, SETTLED + 960, without(V2, "a_y"), each="draw")
    got = {v["t"] - SETTLED: v for v in views(driver, s)}
    assert [got[i * STEP]["trail"] for i in range(9)] == [0, 1, 2, 3, 4, 5, 6, 7, 8]
    assert "ay" in got[800]["valid"] and got[800]["trail"] == 8         # still fresh
    gone = min(t for t, v in got.items() if t >= 0 and "ay" not in v["valid"])
    assert got[gone]["trail"] == 8 and got[gone + STEP]["trail"] == 0


def test_the_qm_scene_waits_a_second_and_goes_at_once(driver):
    s = Script().run(0, SETTLED, V2).op("qm", 1).run(SETTLED, SETTLED + 1040, V2).op("qm", 0).see(SETTLED + 1040, feed=V2)
    got = {v["t"]: v["qm"] for v in views(driver, s)}
    assert (got[SETTLED + 960], got[SETTLED + 1000], got[SETTLED + 1040]) == (0, 1, 0)


def _pure(source, drive=0, card=0, chips=0, missing=0, countdown=0, speed_src=1, gear_src=1):
    s = Script().run(0, 80, TAKEOVER_1, each=None)
    return s.op("pure", source, drive, card, chips, missing, countdown, speed_src, gear_src)


def test_the_mapping_never_gives_a_card_with_a_live_source_nor_a_drive_state_without_the_primary(driver):
    for source in (PRIMARY, BACKUP):
        assert last(driver, _pure(source, card=E04))["card"] == 0
    assert last(driver, _pure(NO_DATA, card=E02))["card"] == E02
    assert last(driver, _pure(PRIMARY, drive=TO1))["drive"] == TO1
    assert last(driver, _pure(BACKUP, drive=TO1))["drive"] == MANUAL
    for source in (BOOT, NO_DATA):
        v = last(driver, _pure(source, drive=TO1, chips=15, missing=0x3FFF, countdown=1))
        assert (v["valid"], v["drive"], v["chip"], v["e03"]) == (set(), 0, 0, set())
    assert last(driver, _pure(BOOT, card=E01))["card"] == 0


def test_one_chip_is_drawn_by_the_catalogue_s_order(driver):
    e01, e02, e03, e05 = 1, 2, 4, 8
    engage = 1 << 11
    for chips, missing, want in ((e01 | e05 | e02 | e03, 1, CHIP_E01), (e05 | e02 | e03, 1, CHIP_E05), (e02 | e03, 1, CHIP_E02),
                                 (e03, 1 | engage, CHIP_E03_AUTOPILOT), (e03, 1, CHIP_E03), (0, 0, 0)):
        assert last(driver, _pure(PRIMARY, chips=chips, missing=missing))["chip"] == want


def test_each_missing_bit_names_its_own_field_and_each_value_is_its_own_source_s(driver):
    order = ("speed", "ax", "steer", "gear", "hazard", "set", "ay", "odo", "trip", "range", "temp", "autopilot")
    for i, field in enumerate(order):
        assert last(driver, _pure(PRIMARY, missing=1 << i))["e03"] == {field}
    for i in (12, 13):                                          # the takeover's two: cl_mode names the autopilot instead
        assert last(driver, _pure(PRIMARY, missing=1 << i))["e03"] == set()
    v = last(driver, _pure(PRIMARY, speed_src=2, gear_src=1))
    assert (v["speed"], v["speed_backup"], v["gear"], v["gear_backup"]) == (333, 1, 3, 0)
    v = last(driver, _pure(PRIMARY, speed_src=1, gear_src=2))
    assert (v["speed"], v["speed_backup"], v["gear"], v["gear_backup"]) == (720, 0, -1, 1)
    assert not last(driver, _pure(PRIMARY, speed_src=0, gear_src=0))["valid"] & {"speed", "gear"}


# ============================================================ the drawn rules

def _pixels(path):
    data = path.read_bytes()
    assert data.startswith(b"P6\n1920 1080\n255\n")
    return data[-1920 * 1080 * 3:]


def _region(px, x0, y0, x1, y1):
    return b"".join(px[(y * 1920 + x0) * 3:(y * 1920 + x1) * 3] for y in range(y0, y1))


def _layout(name):
    text = "".join((CLUSTER / n).read_text(encoding="ascii") for n in ("cl_r2_layout.h", "cl_r2.c"))
    return int(re.search(r"#define %s \(?(\d+)" % name, text).group(1))


def test_an_unknown_hazard_is_never_drawn_as_a_hazard_that_is_off(driver, tmp_path):
    x, y = _layout("TT_WARN_X"), _layout("TT_Y")
    tri = {}
    for name in ("manual-v2", "hazard-unknown", "backup", "manual-v1"):
        golden_frame(driver, name, tmp_path / "f.ppm")
        tri[name] = _region(_pixels(tmp_path / "f.ppm"), x - 28, y - 26, x + 28, y + 26)
    assert tri["manual-v2"] == tri["manual-v1"]
    assert tri["hazard-unknown"] != tri["manual-v2"] and tri["backup"] != tri["manual-v2"]


@pytest.mark.parametrize("slots", [V2, AUTOPILOT])
@pytest.mark.parametrize("lost", ["a_x", "a_y"])
def test_the_ball_has_no_dot_while_one_of_its_two_values_is_not_known(driver, tmp_path, slots, lost):
    x0, y0, x1, y1 = (1460, 340, 1740, 620) if slots is V2 else (1790, 550, 1870, 630)
    none = without(slots, "a_x", "a_y")
    seen = []
    for k, s in enumerate((slots, without(slots, lost), none)):
        out = tmp_path / ("b%d.ppm" % k)
        last(driver, Script().run(0, SETTLED, s).see(SETTLED, "frame %s" % out, feed=s))
        seen.append(_region(_pixels(out), x0, y0, x1, y1))
    assert seen[0] != seen[2] and seen[1] == seen[2]


def test_the_spinner_turns_eight_places_a_second_and_nothing_else_of_no_data_moves(driver, tmp_path):
    frames = []
    for t in (2000, 2124, 2125, 2250, 3000):
        out = tmp_path / ("%d.ppm" % t)
        last(driver, Script().run(0, 1960).see(t, "frame %s" % out))
        frames.append(_pixels(out))
    assert frames[0] == frames[1] == frames[4]
    assert len({frames[0], frames[2], frames[3]}) == 3
    moved = [i // 3 for i, (a, b) in enumerate(zip(frames[0], frames[2])) if a != b]
    xs, ys = {i % 1920 for i in moved}, {i // 1920 for i in moved}
    assert max(xs) - min(xs) < 40 and max(ys) - min(ys) < 40


def test_every_chip_s_text_fits_inside_its_pill(driver, tmp_path):
    x0, x1 = _layout("CHIP_X0"), _layout("CHIP_X1")
    for name in ("backup", "backup-rejects", "disagreement", "autopilot-unknown", "values-missing"):
        golden_frame(driver, name, tmp_path / "c.ppm")
        px = _pixels(tmp_path / "c.ppm")
        for x in (x0 + 12, x1 - 13):            # a text that reached these columns would break their one colour
            col = _region(px, x, 48, x + 1, 64)
            assert len({col[i:i + 3] for i in range(0, 48, 3)}) == 1, (name, x)


# ============================================================ the properties

def _stream(rng, s, until):
    """A stream of both sources with gaps, refusals and absent slots into s, a step after each; what was sent and taken as
    (source, time, slots)."""
    sent = []
    t = 0
    on = {"feed": True, "backup": True}
    while t < until:
        t += rng.choice((7, 20, 40, 40, 40, 90))
        s.at(t)
        for source in on:
            if rng.random() < 0.02:
                on[source] = not on[source]
        if on["feed"]:
            level = rng.choice((0, 0, 0, 1, 2))
            slots = dict(V2, v=rng.randrange(0, 40) * 1.0, gear=rng.choice((-1, 0, 1, 2)), hazard=rng.randrange(2),
                         a_x=rng.randrange(-30, 30) * 0.1, a_y=rng.randrange(-30, 30) * 0.1, engage=rng.choice((0, 1, 1, 1, 2)),
                         takeover=level)
            if level and rng.random() < 0.7:
                slots["takeover_left_ms"] = rng.randrange(1, 12) * 1000
            for name in list(slots):
                if not name.startswith("takeover") and rng.random() < 0.08:
                    del slots[name]
            if rng.random() < 0.05:
                s.feed(BAD_V2)
            else:
                s.feed(slots)
                sent.append(("feed", t, slots))
        if on["backup"]:
            slots = {"v_mms": rng.randrange(0, 40) * 1000, "gear": rng.choice((-1, 0, 1, 2))}
            if rng.random() < 0.1:
                del slots["gear"]
            if rng.random() < 0.05:
                s.backup(b"QCB1")
            else:
                s.backup(slots)
                sent.append(("backup", t, slots))
        s.op("draw" if rng.random() < 0.02 else "view")
    return sent


SPEED = {"feed": ("v", lambda x: cf.speed_kmh10(cf.f32(x))), "backup": ("v_mms", cb.speed_kmh10)}


@pytest.mark.parametrize("seed", range(6))
def test_no_stream_gives_a_value_a_card_or_a_tag_that_it_did_not_earn(driver, seed):
    s = Script()
    sent = _stream(random.Random(20261219 + seed), s, 60000)
    seen = set()
    for v in views(driver, s):
        seen.add((v["source"], v["drive"]))

        def recent(source, slot, t=v["t"]):
            return [d[slot] for who, at, d in sent if who == source and t - STALE < at <= t and slot in d]

        if v["source"] in (BOOT, NO_DATA):
            assert v["valid"] == set() and v["chip"] == 0 and v["e03"] == set(), v
            assert (v["card"] != 0) == (v["source"] == NO_DATA), v
        else:
            assert v["card"] == 0, v
        if "speed" in v["valid"]:
            slot, conv = SPEED["backup" if v["speed_backup"] else "feed"]
            assert v["speed"] in {conv(x) for x in recent("backup" if v["speed_backup"] else "feed", slot)}, v
        if "gear" in v["valid"]:
            assert v["gear"] in recent("backup" if v["gear_backup"] else "feed", "gear"), v
        for field, conv in (("ax", cf.ax_cms2), ("ay", cf.ay_cms2)):
            if field in v["valid"]:
                assert v["source"] == PRIMARY and v[field] in {conv(cf.f32(x)) for x in recent("feed", SLOT_OF[field])}, v
        if v["drive"] != MANUAL or "takeover" in v["valid"]:
            assert v["source"] == PRIMARY, v
        if "takeover" in v["valid"]:
            assert v["drive"] in (TO1, TO2), v
        assert "hazard" in v["valid"] or v["hazard"] == 0, v
    assert {x[0] for x in seen} == {BOOT, NO_DATA, PRIMARY, BACKUP}
    assert {x[1] for x in seen} >= {MANUAL, TO2}


# ============================================================ the counts

def test_the_end_s_counts_name_each_rule_of_both_sources_with_its_own_number(driver):
    rules = list(cf.DROP2_CODES)[3:]
    bk_rules = [r for r in cb.DROP_CODES if r != "order"]
    feeds = {cf.drop_reasons2(d)[0]: d for _n, d in cf.vector2_records() if len(cf.drop_reasons2(d)) == 1}
    backups = {cb.drop_reasons(d)[0]: d for _n, d in cb.datagram_vectors() if len(cb.drop_reasons(d)) == 1}
    s = Script().at(0)
    for i, rule in enumerate(rules):
        for _ in range(i + 1):
            s.feed(feeds[rule])
    for i, rule in enumerate(bk_rules):
        for _ in range(i + 1):
            s.backup(backups[rule])
    s.backup(BK).backup(BK).backup(cb.encode(1, 0, 0, 1000)).op("counts")
    out = [ln for ln in play(driver, s) if ln.startswith("qnx-cluster")]
    assert out == ["qnx-cluster: feed2 dropped " + " ".join("%s %d" % (r, i + 1) for i, r in enumerate(rules)),
                   "qnx-cluster: backup accepted 2 restarts 0 dropped "
                   + " ".join("%s %d" % (r, i + 1) for i, r in enumerate(bk_rules)) + " order 1"]


# ============================================================ the program

def free_ports(n):
    socks = [socket.socket(socket.AF_INET, socket.SOCK_DGRAM) for _ in range(n)]
    for k in socks:
        k.bind(("127.0.0.1", 0))
    ports = [k.getsockname()[1] for k in socks]
    for k in socks:
        k.close()
    return ports


class App:
    """The program behind the fake display, live, with both its ports and its log; fd3 is what its descriptor 3 is."""

    def __init__(self, app, d, *args, env=None, fd3=None, wrap=()):
        self.log, self.out, self.err = (Path(d) / n for n in ("log", "out", "err"))
        self.port, self.backup_port = free_ports(2)
        cmd = [*wrap, str(app), *args, *([";"] if wrap else [])]
        with open(self.out, "wb") as out, open(self.err, "wb") as err:
            self.p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=out, stderr=err,
                                      env=dict(os.environ, LOG=str(self.log), PORT=str(self.port),
                                               BACKUP_PORT=str(self.backup_port), **(env or {})),
                                      preexec_fn=None if fd3 is None else lambda: os.dup2(fd3, 3),
                                      pass_fds=() if fd3 is None else (3,))

    def logged(self):
        return self.log.read_text(encoding="ascii").splitlines() if self.log.exists() else []

    def posts(self):
        return sum(ln.startswith("post ") for ln in self.logged())

    def modes(self):
        """What was shown, in order, each as its numbers by name."""
        return [{k: int(v) for k, v in (w.split("=") for w in ln.split()[1:])} for ln in self.logged()
                if ln.startswith("mode ") and "level=" in ln]

    def wait(self, what, why):
        end = time.monotonic() + WAIT_S
        while time.monotonic() < end:
            if what():
                return
            assert self.p.poll() is None, "%s: it ended with %s: %s" % (why, self.p.returncode, self.err.read_text())
            time.sleep(0.02)
        pytest.fail("%s: not within %d s; %s" % (why, WAIT_S, self.logged()[-5:]))

    def shows(self, why, **want):
        self.wait(lambda: [m for m in self.modes()[-1:] if all(m[k] == v for k, v in want.items())], why)

    def stop(self):
        self.p.send_signal(signal.SIGTERM)
        rc = self.p.wait(timeout=WAIT_S)
        return rc, self.out.read_text(encoding="ascii"), self.err.read_text(encoding="ascii")

    def close(self):
        if self.p.poll() is None:
            self.p.kill()
            self.p.wait()


class Sender:
    """A live sender: make(seq) to port every 40 ms (period 0: as fast as it goes) until it is stopped."""

    def __init__(self, port, make, period=0.04):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.port, self.make, self.period = port, make, period
        self.off = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        seq = 0
        while not self.off.is_set():
            seq += 1
            try:
                self.sock.sendto(self.make(seq), ("127.0.0.1", self.port))
            except OSError:         # no one is there yet, or no more
                pass
            if self.period:
                self.off.wait(self.period)

    def stop(self):
        self.off.set()
        self.thread.join()
        self.sock.close()


@pytest.fixture
def live(app, tmp_path):
    """start(*args, ...) an App and send(port, make, ...) a Sender; every one is ended after the test."""
    apps, senders = [], []

    class Live:
        @staticmethod
        def start(*args, **kw):
            apps.append(App(app, tmp_path, *args, **kw))
            return apps[-1]

        @staticmethod
        def send(*args, **kw):
            senders.append(Sender(*args, **kw))
            return senders[-1]

    yield Live
    for s in senders:
        if not s.off.is_set():
            s.stop()
    for a in apps:
        a.close()


V2_ARGS = ("--renderer", "v2", "--size", "1920x1080")


def test_two_live_senders_lead_the_program_through_its_sources_and_a_disagreement(live):
    a = live.start(*V2_ARGS)
    backup = live.send(a.backup_port, lambda n: cb.encode(n, 0, 0, 15000, 2))
    a.shows("S5, the backup after the bulb check", source=BACKUP, chips=1, speed_src=2, gear_src=2)
    feed = live.send(a.port, lambda n: cf.encode2(n, 0, **V2))
    a.shows("S9, the primary comes back", source=PRIMARY)
    a.shows("E4, the two disagree", source=PRIMARY, chips=8, speed_src=2, gear_src=2)
    backup.make = lambda n: cb.encode(n, 0, 0, 20000, 3)
    a.shows("E5, the two agree again", source=PRIMARY, chips=0, speed_src=1, gear_src=1)
    feed.stop()
    a.shows("S7, the primary is lost to the backup", source=BACKUP, chips=1)
    backup.stop()
    a.shows("S10, then the backup too", source=NO_DATA, card=E01)
    live.send(a.port, lambda n: cf.encode2(100000 + n, 0, **V2))
    a.shows("S4, the primary alone", source=PRIMARY)
    rc, out, err = a.stop()
    assert rc == 0 and err == ""
    lines = out.splitlines()
    assert lines[0] == "qnx-cluster: ready"
    assert [ln for ln in lines if "shows" in ln] == ["qnx-cluster: shows " + s for s in (
        "BOOT card none", "NO-DATA card E01", "BACKUP card none", "PRIMARY card none", "BACKUP card none", "NO-DATA card E01",
        "PRIMARY card none")]
    assert re.match(r"qnx-cluster: accepted [1-9]", lines[-3])
    assert lines[-2].startswith("qnx-cluster: feed2 dropped flags-reserved 0 ")
    assert re.match(r"qnx-cluster: backup accepted [1-9]\d* restarts 0 dropped length 0 magic 0 ", lines[-1])


def test_refusals_on_the_feed_are_the_e02_card_and_then_the_backup_s_chip(live):
    a = live.start(*V2_ARGS)
    a.shows("no feed at all", source=NO_DATA, card=E01)
    live.send(a.port, lambda n: BAD_V2)
    a.shows("the refused feed's card", source=NO_DATA, card=E02)
    live.send(a.backup_port, lambda n: cb.encode(n, 0, 0, 15000, 2))
    a.shows("its chip", source=BACKUP, card=0, chips=2)
    _rc, out, _err = a.stop()
    assert "shows NO-DATA card E01\nqnx-cluster: shows NO-DATA card E02\n" in out
    assert re.search(r"feed2 dropped flags-reserved 0 reserved-nonzero [1-9]", out)


@pytest.mark.parametrize("flooded", ["feed", "backup"])
def test_a_flood_on_one_port_starves_neither_the_other_nor_the_frames(live, flooded):
    a = live.start(*V2_ARGS)
    live.send(a.port if flooded == "feed" else a.backup_port, lambda n: b"\x00" * 40, period=0)
    if flooded == "feed":
        live.send(a.backup_port, lambda n: cb.encode(n, 0, 0, 15000, 2))
        a.shows("the backup under the feed's flood", source=BACKUP)
    else:
        live.send(a.port, lambda n: cf.encode2(n, 0, **V2))
        a.shows("the feed under the backup's flood", source=PRIMARY)
    at = a.posts()
    a.wait(lambda: a.posts() > at + 10, "the frames under a flood")
    rc, out, _err = a.stop()
    assert rc == 0
    feed, _feed2, backup = out.splitlines()[-3:]
    hit, other = (feed, backup) if flooded == "feed" else (backup, feed)
    assert re.search(r"dropped length [1-9]", hit) and "dropped length 0 " in other


def test_a_backup_socket_that_is_never_empty_does_not_hold_up_the_frames(live):
    """Each datagram read puts the next one in: a drain with no bound would never return."""
    a = live.start(*V2_ARGS, env={"ECHO": "1"})
    live.send(a.port, lambda n: cf.encode2(n, 0, **V2))
    a.wait(lambda: a.posts() >= 1, "the first frame")
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        for n in range(1, 6):           # a run that is taken, so that what comes again is refused and counted
            s.sendto(cb.encode(n, 0, 0, 15000, 2), ("127.0.0.1", a.backup_port))
            time.sleep(0.1)
    at = a.posts()
    a.wait(lambda: a.posts() > at + 10, "the frames beside a drain that never empties")
    a.shows("and the feed", source=PRIMARY)
    rc, out, _err = a.stop()
    assert rc == 0 and int(re.search(r"backup .* order (\d+)", out).group(1)) > 64


class Feeders:
    """Two feeders beside a program whose clock stands still between two steps: what waits in its socket, and in which order, is
    the test's. Each sends every 100 ms, the second one 50 ms after the first."""

    def __init__(self, file):
        self.ms, self.first, self.second, self.beside = 1000000, None, None, False
        self.seqs = [0, 0]
        file.write_bytes(bytes(8))
        with open(file, "r+b") as f:
            self.clock = mmap.mmap(f.fileno(), 8)
        self.at(self.ms)

    def at(self, ms):
        self.ms = ms
        self.clock[:] = (ms * 1000000).to_bytes(8, sys.byteorder)

    def follow(self, a):
        self.a, self.socks = a, [socket.socket(socket.AF_INET, socket.SOCK_DGRAM) for _ in range(2)]

    def state(self):
        return Path("/proc/%d/stat" % self.a.p.pid).read_text().rsplit(")", 1)[1].split()[0]

    def waiting(self):
        """Bytes in the socket of the feed, None before it is open."""
        rows = [ln.split() for ln in Path("/proc/net/udp").read_text().splitlines()[1:]]
        return next((int(r[4].split(":")[1], 16) for r in rows if r[1] == "0100007F:%04X" % self.a.port), None)

    def settled(self):
        """Everything sent was read, and the program sleeps in poll(): it has judged the last datagram by the clock as it stands."""
        self.a.wait(lambda: self.waiting() == 0 and self.state() == "S" and self.waiting() == 0, "the program at rest")

    def send(self, which, ms):
        self.seqs[which] += 1
        data = cf.encode2(self.seqs[which], ms * 1000000, **(AUTOPILOT if which else V2))
        self.socks[which].sendto(data, ("127.0.0.1", self.a.port))

    def tick(self):
        """100 ms of a program that keeps up."""
        self.at(self.ms + 50)
        if self.beside:
            self.send(1, self.ms)
        self.settled()
        self.at(self.ms + 50)
        self.send(0, self.ms)
        self.settled()

    def stall(self, ticks):
        """The program is stopped right after the first feeder's datagram, and both feeders go on: the second one's waits in front."""
        self.a.p.send_signal(signal.SIGSTOP)
        self.a.wait(lambda: self.state() == "T", "the program stopped")
        begun = self.ms
        self.at(begun + 100 * ticks)
        for n in range(ticks):
            self.send(1, begun + 100 * n + 50)
            self.send(0, begun + 100 * n + 100)
        self.a.p.send_signal(signal.SIGCONT)
        self.settled()

    def close(self):
        for s in self.socks:
            s.close()
        self.clock.close()


def test_a_program_that_stalls_beside_two_senders_goes_on_with_the_one_it_followed(live, tmp_path):
    """300 ms each time, more than CL_TAKEOVER_MS: both senders' datagrams wait in the socket, the second one's first."""
    two = Feeders(tmp_path / "mono")
    a = live.start(*V2_ARGS, env={"MONO": str(tmp_path / "mono")})
    two.follow(a)
    a.wait(lambda: two.waiting() is not None, "the feed's socket")
    for _ in range(200):
        two.tick()
        if a.modes() and a.modes()[-1]["source"] == PRIMARY:
            break
    a.shows("the first sender", source=PRIMARY, drive=0)
    two.beside = True
    for _ in range(12):
        for _n in range(3):
            two.tick()
        posts = a.posts()
        two.stall(3)
        assert a.posts() > posts, "a frame is drawn right after the stall"
    for _ in range(3):
        two.tick()
    drawn = a.modes()
    shown = drawn[[m["source"] for m in drawn].index(PRIMARY):]
    rc, out, _err = a.stop()
    two.close()
    assert rc == 0 and {(m["source"], m["drive"]) for m in shown} == {(PRIMARY, 0)}
    assert int(re.search(r"qnx-cluster: accepted \d+ restarts (\d+)", out).group(1)) == 24, "each stall lets the second one in and the first one back"


def test_a_block_of_the_program_leaves_no_old_value_of_the_backup_on_the_screen(live):
    a = live.start(*V2_ARGS)
    backup = live.send(a.backup_port, lambda n: cb.encode(n, 0, 0, 15000, 2))
    a.shows("the backup", source=BACKUP)
    a.p.send_signal(signal.SIGSTOP)
    at = a.posts()
    time.sleep(0.2)
    backup.stop()               # its last datagrams wait in the socket
    time.sleep(1.5)
    a.p.send_signal(signal.SIGCONT)
    a.shows("what waited is not shown", source=NO_DATA)
    log = a.logged()
    gone = max(i for i, ln in enumerate(log) if ln.startswith("mode source=1 "))
    assert sum(ln.startswith("post ") for ln in log[:gone]) <= at + 1      # the frame the stop fell into, at most


def test_a_backup_port_that_cannot_be_opened_is_one_line_and_the_cluster_runs_on(app, tmp_path):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as taken:
        taken.bind(("127.0.0.1", 0))
        env = dict(os.environ, LOG=str(tmp_path / "log"), PORT="0", BACKUP_PORT=str(taken.getsockname()[1]))
        line = "qnx-cluster: the backup source's socket cannot be opened: running without it\n"
        for args, want in ((V2_ARGS, line), (("--size", "640x360"), "")):           # v1 never opens it
            p = subprocess.Popen([str(app), *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
            try:
                assert p.stdout.readline() == "qnx-cluster: ready\n"
                p.send_signal(signal.SIGTERM)
                _out, err = p.communicate(timeout=WAIT_S)
            finally:
                p.kill()
                p.wait()
            assert (p.returncode, err) == (0, want)


# ------------------------------------------------------------ the heartbeat

def _beats(fd):
    """How many bytes are in the pipe, which is then closed."""
    os.set_blocking(fd, False)
    n = 0
    try:
        while True:
            got = os.read(fd, 65536)
            if not got:
                break
            n += len(got)
    except BlockingIOError:
        pass
    os.close(fd)
    return n


@pytest.mark.parametrize("args", [V2_ARGS, ("--size", "640x360"), ("--size", "640x360", "--pattern")])
def test_the_heartbeat_is_one_byte_for_each_posted_frame_under_both_renderers(live, args):
    r, w = os.pipe()
    a = live.start(*args, "--heartbeat", fd3=w)
    os.close(w)
    a.wait(lambda: a.posts() >= 8, "8 posts")
    rc, _out, err = a.stop()
    assert (rc, err) == (0, "")
    assert _beats(r) == a.posts()


def test_a_post_that_fails_gives_no_beat(live):
    r, w = os.pipe()
    a = live.start(*V2_ARGS, "--heartbeat", fd3=w, env={"FAIL_POST": "3"})
    os.close(w)
    assert a.p.wait(timeout=WAIT_S) == 1
    assert a.posts() == 3 and _beats(r) == 3


def test_a_full_pipe_drops_the_beat_and_a_reader_that_is_gone_ends_the_beats_not_the_frames(live):
    r, w = os.pipe()
    os.set_blocking(w, False)
    try:
        while True:
            os.write(w, b"x" * 4096)
    except BlockingIOError:
        pass
    os.set_blocking(w, True)
    a = live.start("--size", "640x360", "--heartbeat", fd3=w)
    os.close(w)
    a.wait(lambda: a.posts() >= 5, "posts over a full pipe")
    assert a.err.read_text() == ""
    os.close(r)
    at = a.posts()
    a.wait(lambda: a.posts() >= at + 5, "posts with no reader")
    rc, _out, err = a.stop()
    assert (rc, err) == (0, "qnx-cluster: the heartbeat cannot be written: no more beats\n")


@pytest.mark.parametrize("what", ["closed", "file", "reader"])
def test_the_heartbeat_s_descriptor_is_checked_before_anything_is_opened(app, tmp_path, what):
    r, w = os.pipe()
    with open(tmp_path / "f", "wb") as f:
        fd = {"closed": None, "file": f.fileno(), "reader": r}[what]
        cp = subprocess.run([str(app), *V2_ARGS, "--heartbeat"], capture_output=True, text=True, timeout=WAIT_S,
                            env=dict(os.environ, LOG=str(tmp_path / "log")),
                            preexec_fn=None if fd is None else lambda: os.dup2(fd, 3), pass_fds=() if fd is None else (3,))
    os.close(r)
    os.close(w)
    assert (cp.returncode, cp.stdout) == (2, "") and "--heartbeat" in cp.stderr
    assert not (tmp_path / "log").read_text(encoding="ascii")


def test_under_cl_super_a_hung_post_is_killed_and_the_next_start_shows_the_bulb_check(live, tmp_path):
    sup = tmp_path / "cl-super"
    cp = subprocess.run([_gcc(), *CFLAGS, *STRICT, "-O2", "-o", str(sup), str(CLUSTER / "cl_super.c"),
                         str(CLUSTER / "cl_super_main.c")], capture_output=True, text=True, timeout=600)
    assert cp.returncode == 0, cp.stderr
    a = live.start(*V2_ARGS, "--heartbeat", env={"HANG_POST": "45", "HANG_ONCE": str(tmp_path / "hung")},
                   wrap=(str(sup), "--child", "cluster", "--heartbeat", "1000", "--"))
    live.send(a.port, lambda n: cf.encode2(n, 0, **V2))
    a.wait(lambda: a.logged().count("open") == 2 and a.logged()[-1] != "open", "a second start and its first frame")
    a.shows("the second one's feed", source=PRIMARY)
    rc, out, err = a.stop()
    log = a.logged()
    assert log[len(log) - log[::-1].index("open")].startswith("mode source=0 ")
    assert out.count("qnx-cluster: shows BOOT card none") == 2
    assert rc == 0 and "cluster: no heartbeat, signal %d" % signal.SIGKILL in err


# ------------------------------------------------------------ the command line

@pytest.mark.parametrize("args, why", [
    (("--level", "1"), "--renderer v2 only"),
    (("--clock",), "--renderer v2 only"),
    (("--renderer", "v2", "--level", "3"), "--level"),
    (("--renderer", "v2", "--level", "01"), "--level"),
    (("--renderer", "v2", "--level", ""), "--level"),
    (("--renderer", "v2", "--budget-check", "2", "--level", "1"), "--budget-check"),
    (("--renderer", "v2", "--budget-check", "2", "--heartbeat"), "--budget-check"),
    (("--renderer", "v2", "--budget-check", "2", "--clock"), "--budget-check"),
    (("--renderer", "v2", "--render-state", "F", "--dump", "D", "--heartbeat"), "--render-state"),
    (("--renderer", "v2", "--render-state", "F", "--dump", "D", "--clock"), "--render-state"),
    (("--renderer", "v2", "--source", "link", "--link", "shmem"), "--renderer v1"),
    (("--renderer", "v2", "--pattern", "--heartbeat"), "--pattern"),
    (("--heartbeat", "--heartbeat"), "--heartbeat"),
])
def test_what_an_option_does_not_go_with_is_refused(app, tmp_path, args, why):
    cp = subprocess.run([str(app), *args], capture_output=True, text=True, timeout=WAIT_S,
                        env=dict(os.environ, LOG=str(tmp_path / "log")))
    assert (cp.returncode, cp.stdout) == (2, "") and why in cp.stderr.split("usage:")[0], cp.stderr
    assert not (tmp_path / "log").read_text(encoding="ascii")


def _one_shot(app, tmp_path, data, *args):
    (tmp_path / "d.bin").write_bytes(data)
    out = tmp_path / "d.ppm"
    out.unlink(missing_ok=True)
    cp = subprocess.run([str(app), "--render-state", str(tmp_path / "d.bin"), "--dump", str(out), *args], capture_output=True,
                        text=True, timeout=WAIT_S, env=dict(os.environ, LOG=str(tmp_path / "log")))
    return cp, out.read_bytes() if out.exists() else None


def test_the_one_shot_takes_both_feeds_and_shows_the_look_the_state_settles_in(app, driver, tmp_path):
    v2 = ("--renderer", "v2")
    for data, name in ((cf.encode(1, 0, **V1), "manual-v1"), (cf.encode2(1, 0, **V2), "manual-v2"),
                       (cf.encode2(1, 0, **dict(V2, hazard=1)), "hazard-lit"),
                       (cf.encode2(1, 0, **dict(V2, gear=-1, v=1.0, ctl_v=1.5)), "reverse")):
        cp, got = _one_shot(app, tmp_path, data, *v2)
        assert (cp.returncode, cp.stdout, cp.stderr) == (0, "", "")
        assert hashlib.sha256(got).hexdigest() == manifest()[name + SUFFIX], name
    # the autopilot's settled layout, with no trail
    _cp, got = _one_shot(app, tmp_path, cf.encode2(1, 0, **AUTOPILOT), *v2)
    want = tmp_path / "w.ppm"
    last(driver, Script().run(0, SETTLED, AUTOPILOT).see(SETTLED, "frame %s" % want, feed=AUTOPILOT))
    assert got == want.read_bytes()


def test_the_one_shot_names_the_rule_a_v2_datagram_breaks_and_v1_refuses_its_length(app, tmp_path):
    for data, args, why in ((BAD_V2, ("--renderer", "v2"), "dropped (reserved-nonzero)"),
                            (BAD_V1, ("--renderer", "v2"), "dropped (flags-reserved)"),
                            (cf.encode2(1, 0, **V2), (), "not one 48-byte datagram"),
                            (b"\x00" * 64, ("--renderer", "v2"), "48-byte or 96-byte")):
        cp, got = _one_shot(app, tmp_path, data, *args)
        assert (cp.returncode, got) == (2, None) and why in cp.stderr


def test_the_clock_is_shown_only_with_clock_and_the_level_is_the_one_given(live):
    a = live.start(*V2_ARGS, "--clock", "--level", "1", env={"CLOCK": "754"})
    a.shows("the clock and the level", clock=754, level=1)


def test_without_clock_the_host_s_time_is_not_shown_and_the_level_is_2(live):
    a = live.start(*V2_ARGS, env={"CLOCK": "754"})
    a.shows("no clock and the default level", clock=-1, level=2)


def test_clock_is_the_host_s_local_time(live):
    a = live.start(*V2_ARGS, "--clock", env={"TZ": "XXX-05:30"})
    a.wait(a.modes, "a frame")
    shown = a.modes()[0]["clock"]
    assert (int(time.time() // 60 + 330) - shown) % 1440 <= 2


@pytest.mark.parametrize("realtime, zone, want", [
    (0, "UTC0", -1), (1767225599, "UTC0", -1), (1767225600, "UTC0", 0),
    (1767225600 - 3600, "XXX-01:00", 0), (1767225600, "XXX01:00", -1)])    # the year is the local one
def test_a_date_before_2026_is_a_clock_nobody_set(live, realtime, zone, want):
    a = live.start(*V2_ARGS, "--clock", env={"REALTIME": str(realtime), "TZ": zone})
    a.wait(a.modes, "a frame")
    assert a.modes()[0]["clock"] == want


def test_a_dump_while_live_is_the_state_drawn_whole_at_t_0(live, driver, tmp_path):
    dump = tmp_path / "live.ppm"
    a = live.start(*V2_ARGS, "--dump", str(dump))
    live.send(a.port, lambda n: cf.encode2(n, 0, **dict(V2, hazard=1)))
    a.shows("the feed", source=PRIMARY)
    at = a.posts()
    a.wait(lambda: a.posts() > at + 8, "the trail's eight points")
    a.p.send_signal(signal.SIGUSR1)
    a.wait(lambda: dump.exists() and dump.stat().st_size >= 1920 * 1080 * 3 + 17, "the dump")
    assert a.stop()[0] == 0
    want = tmp_path / "want.ppm"
    lit = dict(V2, hazard=1)
    last(driver, Script().run(0, SETTLED, lit).run(SETTLED, SETTLED + 320, lit, each="draw")
         .see(SETTLED + 320, "frame %s" % want, feed=lit))
    assert dump.read_bytes() == want.read_bytes()


# ------------------------------------------------------------ cluster-pc and the source

def test_cluster_pc_builds_by_its_target_and_writes_the_pictures_it_is_asked_for(tmp_path):
    _gcc()
    if shutil.which("make") is None:
        _missing("make")
    cp = subprocess.run(["make", "-s", "-C", str(CLUSTER), "cluster-pc", "OUT=%s" % (tmp_path / "out")], capture_output=True,
                        text=True, timeout=600)
    assert cp.returncode == 0, cp.stderr
    tool, pics = tmp_path / "out" / "cluster-pc", tmp_path / "pics"
    pics.mkdir()
    for bad in ((), (str(pics), "0", "1"), (str(pics), "1"), (str(pics), "x", "1")):
        assert subprocess.run([str(tool), *bad], capture_output=True, timeout=WAIT_S).returncode == 2
    p = subprocess.Popen([str(tool), str(pics), "3", "2", "--pattern", "--size", "640x360"], stdout=subprocess.PIPE)
    try:
        end = time.monotonic() + WAIT_S
        while time.monotonic() < end and not (pics / "frame-000003.ppm").exists():
            time.sleep(0.02)
        time.sleep(0.5)             # past the next that would be due
    finally:
        p.send_signal(signal.SIGTERM)
        p.communicate(timeout=WAIT_S)
    assert p.returncode == 0
    assert sorted(x.name for x in pics.iterdir()) == ["frame-000000.ppm", "frame-000003.ppm"]
    assert (pics / "frame-000003.ppm").read_bytes().startswith(b"P6\n640 360\n255\n")


def _code(name):
    text = (CLUSTER / name).read_text(encoding="ascii")
    return re.sub(r'"(?:\\.|[^"\\])*"', '""', re.sub(r"/\*.*?\*/", " ", text, flags=re.S))


def test_cl_show_is_integer_only_and_calls_no_clock_socket_signal_or_file_by_name():
    for name in ("cl_show.h", "cl_show.c"):
        code = _code(name)
        for word in (r"\bfloat\b", r"\bdouble\b", r"\d\.\d", r"\btime\s*\(", r"\bclock_gettime\b", r"\bsocket\b", r"\brecv",
                     r"\bsignal\b", r"\bscreen_", r"\bfopen\b"):
            assert not re.search(word, code), (name, word)
        includes = set(re.findall(r"#include [<\"]([\w./]+)", (CLUSTER / name).read_text(encoding="ascii")))
        assert includes <= {"stdint.h", "stdio.h", "stdlib.h", "string.h", "cl_app.h", "cl_backup.h", "cl_budget.h", "cl_layer.h", "cl_net.h",
                            "cl_mode.h", "cl_r2.h", "cl_show.h", "cl_step.h"}, name


def test_the_package_s_files_are_ascii_with_lf_only_and_narrow():
    for path in (CLUSTER / "cl_show.h", CLUSTER / "cl_show.c", CLUSTER / "cluster_pc.c", Path(__file__)):
        raw = path.read_bytes()
        text = raw.decode("ascii")
        assert b"\r" not in raw and raw.endswith(b"\n")
        if path.suffix != ".py":
            assert all(len(ln.expandtabs(8)) <= 120 for ln in text.split("\n")), path.name


def test_the_drops_names_are_the_references():
    code = (CLUSTER / "cl_show.c").read_text(encoding="ascii")
    for array, codes in (("drop2_name", cf.DROP2_CODES), ("backup_drop_name", cb.DROP_CODES)):
        body = re.search(r" %s\[\w+\] = \{(.*?)\};" % array, code, re.S).group(1)
        assert re.findall(r'"([^"]*)"', body) == ["", *codes]


# ============================================================ regold

def write_goldens(gcc, out):
    """Every golden's picture into the directory out; the manifest's text."""
    lines = []
    with tempfile.TemporaryDirectory() as d:
        drv = build(gcc, d, "show", DRIVER_C, "-O2")
        for name in GOLDENS:
            path = Path(out) / (name + SUFFIX)
            golden_frame(drv, name, path)
            lines.append("%s  %s\n" % (hashlib.sha256(path.read_bytes()).hexdigest(), path.name))
    return "".join(lines)


def main(argv):
    if argv != ["regold"] and not (len(argv) == 2 and argv[0] == "pictures"):
        print("usage: python3 -B tests/test_sdv_cluster_show.py regold | pictures DIR", file=sys.stderr)
        return 2
    gcc = shutil.which("gcc")
    if gcc is None:
        print("%s: needs gcc" % argv[0], file=sys.stderr)
        return 2
    if argv[0] == "pictures":
        write_goldens(gcc, argv[1])
        return 0
    with tempfile.TemporaryDirectory() as d:
        text = write_goldens(gcc, d)
    MANIFEST.parent.mkdir(parents=True, exist_ok=True)
    MANIFEST.write_text(text, encoding="ascii", newline="\n")
    print("regold: wrote %d lines to %s" % (text.count("\n"), MANIFEST.name))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
