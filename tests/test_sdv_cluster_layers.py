"""The cluster's two layers: qnx-cluster's picture above, the GPU's street scene below (sdv/cluster/cl_layer.c, cl_r2_open, and
sdv/cluster/scene's program qnx-cluster-scene).

- The rule of the opening, cl_layer_step, on cases worked by hand: a first count proves nothing, 1000 ms of movement open it,
  500 ms of silence cover it, a clock that runs back or a count that is gone starts again.
- The rule of the moment, cl_match_step: the street stays open only while its speed is the one the cluster shows, and after the two
  were apart they must go through a change of speed together.
- The words the two write, and --scene's command line.
- The open picture, for every settled look, at both ends of the layout and between: each pixel is either wholly transparent or
  exactly the closed picture's over a road without lines;
  a safety value is never lost; NO DATA and the bulb check are never open; a frame drawn by
  rectangles is a frame drawn whole.
- The two programs side by side in a namespace of their own (cluster-pc and cluster-scene-pc): with the scene drawing the picture
  opens, and it is covered again by the CPU renderer's own road when the scene is killed, stands still, or its data stops; it never
  opens with no GPU, with a renderer that draws with the CPU, or with no scene program at all.
- The scene's background is the CPU renderer's to a few steps of 255, so the picture goes on unbroken at the opening's edge.

The programs need gcc on Linux, the last two groups Mesa as tests/test_sdv_cluster_scene.py says (SDV_SCENE_GL_CFLAGS,
SDV_SCENE_GL_LIBS, SDV_SCENE_GL_REQUIRED=1), and unshare. What this does NOT show: Screen, its blending of two windows, a GPU, the
board, or any time.
"""
import os
import re
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
CLUSTER = REPO / "sdv" / "cluster"
SCENE = CLUSTER / "scene"
PORTABLE = ("cl_step.c", "cl_feed.c", "cl_render.c", "cl_r2.c", "cl_r2_static.c", "cl_budget.c", "cl_layer.c")
CFLAGS = ("-std=c99", "-Wall", "-Wextra", "-Werror", "-ffp-contract=off", "-O2")

DRIVER_C = r"""
#define _POSIX_C_SOURCE 200809L
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "cl_budget.h"
#include "cl_layer.h"
#include "cl_r2_layout.h"

static uint32_t shut[CL_R2_W * CL_R2_H], wide[CL_R2_W * CL_R2_H], part[CL_R2_W * CL_R2_H];

/* The largest step of green between a pixel and the one 4 to its right, over a part of a picture: a road line's edge is one. */
static int steepest(const uint32_t *p, int x0, int x1, int y0, int y1)
{
	int x, y, d, most = 0;

	for (y = y0; y < y1; y++)
		for (x = x0; x + 4 < x1; x++) {
			d = (int)(p[y * CL_R2_W + x + 4] >> 8 & 255u) - (int)(p[y * CL_R2_W + x] >> 8 & 255u);
			d = d < 0 ? -d : d;
			most = d > most ? d : most;
		}
	return most;
}

/* lines ANIM: the road beside the opening, left and right, closed and then open */
static void lines(int anim)
{
	const int auto_ = anim != 0, y0 = auto_ ? 1024 : 880, y1 = auto_ ? 1076 : 1000;
	const int l0 = auto_ ? 360 : 340, l1 = auto_ ? 800 : 556, r0 = auto_ ? 1200 : 1424, r1 = auto_ ? 1640 : 1700;
	cl_r2 *r = cl_r2_create(CL_R2_W, CL_R2_H, 0);
	cl_canvas a = { shut, CL_R2_W, CL_R2_H, CL_R2_W }, b = { wide, CL_R2_W, CL_R2_H, CL_R2_W };
	cl_view v;

	memset(&v, 0, sizeof v);
	v.source = CL_V_SRC_PRIMARY;
	cl_r2_draw(r, &a, &v, 0, anim, 2, 1, NULL);
	cl_r2_open(r, 1);		/* nothing yet: cl_r2_layered has not run */
	cl_r2_draw(r, &b, &v, 0, anim, 2, 1, NULL);
	printf("%d ", memcmp(shut, wide, sizeof shut) == 0);
	cl_r2_layered(r);
	cl_r2_open(r, 1);
	cl_r2_draw(r, &b, &v, 0, anim, 2, 1, NULL);
	printf("%d %d %d %d\n", steepest(shut, l0, l1, y0, y1), steepest(shut, r0, r1, y0, y1),
		steepest(wide, l0, l1, y0, y1), steepest(wide, r0, r1, y0, y1));
	cl_r2_destroy(r);
}

/* The closed picture's static layers and the open one's change places: closed, the road is then the one without lines. */
static void swap_road(cl_r2 *r)
{
	int k;

	for (k = 0; k < R2_STAT_OPEN - 1; k++) {
		uint32_t *was = r->stat[k];

		r->stat[k] = r->stat[R2_STAT_OPEN + k];
		r->stat[R2_STAT_OPEN + k] = was;
	}
}

/* open LOOK ANIM: transparent, wrong, transparent outside the area, in it, whole/dirty differences, the source is live. What
 * is not transparent is compared with the closed picture over the road without lines. */
static void open_look(int look, int anim)
{
	cl_r2 *r = cl_r2_create(CL_R2_W, CL_R2_H, 0);
	cl_canvas a = { shut, CL_R2_W, CL_R2_H, CL_R2_W }, b = { wide, CL_R2_W, CL_R2_H, CL_R2_W }, c = { part, CL_R2_W, CL_R2_H, CL_R2_W };
	long clear = 0, wrong = 0, outside = 0, other = 0;
	cl_r2_rect q;
	cl_view v;
	int i, x, y, own;

	cl_budget_look(look, &v, &own);
	v.qm = 0;
	memset(wide, 0x55, sizeof wide);
	memset(part, 0x55, sizeof part);
	/* the closed picture without the chip that is the layer below's: the renderer draws it only when closed */
	cl_r2_layered(r);
	swap_road(r);
	cl_r2_draw(r, &a, &v, 0, anim, 2, 1, NULL);
	swap_road(r);
	cl_r2_open(r, 1);
	cl_r2_draw(r, &b, &v, 0, anim, 2, 1, NULL);
	cl_r2_frame(r, &c, &v, 0, anim, 2, NULL);
	cl_r2_frame(r, &c, &v, 0, anim, 2, NULL);
	cl_r2_qm_area(v.source == CL_V_SRC_PRIMARY || v.source == CL_V_SRC_BACKUP ? anim : 0, &q);
	for (i = 0; i < CL_R2_W * CL_R2_H; i++) {
		x = i % CL_R2_W;
		y = i / CL_R2_W;
		other += wide[i] != part[i];
		if (wide[i] == 0) {
			clear++;
			outside += x < q.x0 || x >= q.x1 || y < q.y0 || y >= q.y1;
		} else if (wide[i] != shut[i]) {
			int cy = anim < 500 ? 940 : 168;	/* the chip's place */

			wrong += wide[i] >> 24 != 255u || y < cy - 31 || y > cy + 31;
		}
	}
	printf("%s %ld %ld %ld %ld %ld %d\n", cl_budget_look_name(look), clear, wrong, outside,
		(long)(q.x1 - q.x0) * (q.y1 - q.y0), other, v.source == CL_V_SRC_PRIMARY || v.source == CL_V_SRC_BACKUP);
	cl_r2_destroy(r);
}

int main(int argc, char **argv)
{
	cl_layer l;
	int i, anim = -7;

	memset(&l, 0, sizeof l);
	if (strcmp(argv[1], "rule") == 0) {
		for (i = 2; i + 1 < argc; i += 2)	/* TIME COUNT, the count - for none */
			printf("%d", cl_layer_step(&l, argv[i + 1][0] != '-', (uint32_t)strtoul(argv[i + 1], NULL, 10),
							strtoull(argv[i], NULL, 10)));
		printf("\n");
	} else if (strcmp(argv[1], "match") == 0) {
		cl_match m;

		memset(&m, 0, sizeof m);
		for (i = 2; i + 2 < argc; i += 3)	/* TIME SHOWN STREET, SHOWN - for a speed that is not known */
			printf("%d", cl_match_step(&m, argv[i + 1][0] != '-', atoi(argv[i + 1]), atoi(argv[i + 2]),
				strtoull(argv[i], NULL, 10)));
		printf(" %d\n", m.doubt);
	} else if (strcmp(argv[1], "speed") == 0) {
		uint32_t w = cl_layer_speed((int32_t)strtol(argv[2], NULL, 10));

		printf("%#x %d", (unsigned)w, cl_layer_kmh10(w, &anim));
		printf(" %d %d\n", anim, cl_layer_kmh10(w ^ 0x01000000u, &anim));
	} else if (strcmp(argv[1], "word") == 0) {
		printf("%d", cl_layer_anim((uint32_t)strtoul(argv[2], NULL, 0), &anim));
		printf(" %d\n", anim);
	} else if (strcmp(argv[1], "args") == 0) {
		int n = argc - 1, scene = cl_layer_args(&n, argv + 1);

		printf("%d", scene);
		for (i = 1; scene >= 0 && i < n; i++)
			printf(" %s", argv[1 + i]);
		printf("\n");
	} else if (strcmp(argv[1], "lines") == 0) {
		lines(atoi(argv[2]));
	} else {
		for (i = 0; i < cl_budget_looks(); i++)
			open_look(i, atoi(argv[2]));
	}
	return 0;
}
"""


@pytest.fixture(scope="module")
def drv(tmp_path_factory):
    if shutil.which("gcc") is None or not sys.platform.startswith("linux"):
        pytest.skip("needs gcc on Linux: runs in WSL and in CI's tooling job")
    d = tmp_path_factory.mktemp("layers")
    (d / "d.c").write_text(DRIVER_C, encoding="ascii")
    r = subprocess.run(["gcc", *CFLAGS, "-I", str(CLUSTER), "-o", str(d / "d"), str(d / "d.c"), *(str(CLUSTER / s) for s in PORTABLE), "-lm"],
                       capture_output=True, text=True, check=False)
    assert r.returncode == 0, r.stderr
    return str(d / "d")


def ask(drv, *args, rc=0):
    r = subprocess.run([drv, *map(str, args)], capture_output=True, text=True, timeout=300, check=False)
    assert r.returncode == rc, r.stderr
    return r.stdout


# ------------------------------------------------------------------------------------------------------------------ the rule

def steps(drv, *pairs):
    return ask(drv, "rule", *[x for p in pairs for x in p]).strip()


@pytest.mark.parametrize("pairs, want", [
    ([(0, 5), (5000, 5), (9000, 5)], "000"),                                           # a count that stands proves nothing
    ([(0, 5), (100, 6), (1099, 7), (1100, 8)], "0000"),                                # ... silent from 100 to 1099 on the way: covered
    ([(0, 5), (100, 6), (500, 7), (900, 8), (1099, 9), (1100, 9)], "000001"),          # 1000 ms after it began to move
    ([(0, 5), (100, 6), (500, 7), (900, 8), (1100, 9), (1599, 9), (1600, 9), (1700, 10)], "00001100"),     # 500 ms of silence cover
    ([(0, 5), (100, 6), (500, 7), (900, 8), (1100, 9), (1200, "-"), (1300, 10), (1400, 11)], "00001000"),  # the count is gone
    ([(1000, 5), (1100, 6), (1500, 7), (1900, 8), (2100, 9), (900, 10), (1000, 11)], "0000100"),           # the clock ran back
    ([(0, 4294967295), (100, 0), (500, 7), (900, 6), (1100, 5)], "00001"),             # a wrap and a step back are changes too
])
def test_the_opening_s_rule_on_cases_worked_by_hand(drv, pairs, want):
    assert steps(drv, *pairs) == want


def test_a_scene_that_comes_back_waits_the_whole_hold_again(drv):
    run = [(0, 0)] + [(100 * i, i) for i in range(1, 15)] + [(2000, 14)] + [(2000 + 100 * i, 20 + i) for i in range(1, 13)]
    got = steps(drv, *run)
    assert got == "0" * 11 + "1" * 4 + "0" + "0" * 10 + "1" * 2


def match(drv, *cases):
    return ask(drv, "match", *[x for c in cases for x in c]).strip()


def run(start, end, shown, street):
    return [(t, shown, street) for t in range(start, end, 100)]


def test_a_street_is_in_step_after_a_second_at_the_speed_shown_and_out_of_it_after_half_a_second_apart(drv):
    assert match(drv, *run(0, 1200, 300, 300)) == "0" * 10 + "11 0"
    # 5 km/h and 5 %: 65 of 300 is within them, 66 is not
    assert match(drv, *run(0, 1200, 300, 365), *run(1200, 2000, 300, 366)) == "0" * 10 + "11" + "11111000 1"
    assert match(drv, *run(0, 1200, 300, 300), *run(1200, 1700, 300, 0), *run(1700, 1900, 300, 300)) == "0" * 10 + "1" * 9 + " 0"


def test_a_frame_without_a_speed_does_not_cover_the_street_and_half_a_second_without_does(drv):
    assert match(drv, *run(0, 1200, 0, 0), (1200, "-", 0), *run(1300, 2400, 0, 0)) == "0" * 10 + "1" * 14 + " 0"
    assert match(drv, *run(0, 1200, 0, 0), *run(1200, 1800, "-", 0), *run(1800, 2900, 0, 0)) == "0" * 10 + "1" * 7 + "0" + "0" * 10 + "1 0"
    assert match(drv, *run(0, 1500, "-", 0)) == "0" * 15 + " 0"      # a scene program without the speed's word


def test_after_speeds_that_were_apart_two_standing_cars_prove_nothing(drv):
    apart = [*run(0, 1100, 300, 300), *run(1100, 1700, 300, 0)]
    begun = "0" * 10 + "1" + "11111" + "0"
    assert match(drv, *apart, *run(1700, 6700, 0, 0)) == begun + "0" * 50 + " 1"
    # ... and drive off together: open with the first speed beyond the tolerance of the one that stood
    off = [(6700 + 100 * i, 20 * i, 20 * i) for i in range(6)]
    assert match(drv, *apart, *run(1700, 6700, 0, 0), *off) == begun + "0" * 50 + "000111 0"
    # one drives off alone: they part again
    assert match(drv, *apart, *run(1700, 6700, 0, 0), *run(6700, 7500, 0, 200)) == begun + "0" * 50 + "0" * 8 + " 1"


def test_a_street_that_follows_a_change_of_speed_a_little_late_is_in_step(drv):
    late = [*run(0, 700, 300, 0), *run(700, 2000, 300, 300), *run(2000, 2400, 500, 300), *run(2400, 2700, 500, 500)]
    assert match(drv, *late) == "0" * 24 + "111 0"
    assert match(drv, *late[:20], *run(2000, 2600, 500, 300), *run(2600, 4000, 500, 500)) == "0" * 40 + " 1"      # half a second late


def hard_stop(top, dec, lag, stand=6000):
    """A drive at top [km/h] for 3 s, a stop at dec [m/s2] and a stand, each 16 ms; the street is lag [ms] behind, or ahead below 0."""
    down = 3000 + top / 3.6 / dec * 1000

    def speed(t):
        return round(36 * min(top / 3.6, max(0.0, (down - t) / 1000 * dec)))
    end = int(down) + abs(lag) + stand
    return [(t, speed(t - max(0, -lag)), speed(t - max(0, lag))) for t in range(0, end, 16)], int(down) + abs(lag)


@pytest.mark.parametrize("lag", [0, 200, 250, 400, 600, -200, -250, -400, -600])
@pytest.mark.parametrize("top, dec", [(50, 8), (100, 8), (130, 8), (50, 2)])
def test_a_hard_stop_with_one_feed_late_does_not_cover_the_street_for_the_stand(drv, top, dec, lag):
    cases, stopped = hard_stop(top, dec, lag)
    got, doubt = match(drv, *cases).split()
    assert doubt == "0" and {s for (t, _, _), s in zip(cases, got) if t >= stopped + 1000} == {"1"}
    assert got[70:].count("01") <= 1 and "1" in got[:70]       # no flicker


def test_another_street_that_comes_to_stand_at_0_too_stays_covered(drv):
    on = run(0, 1500, 300, 300)
    still = run(10000, 15000, 0, 0)

    def stand(*cases):
        return match(drv, *cases)[-52:]
    # the car drove and stopped, the street stood all along
    assert stand(*run(0, 1500, 0, 0), *[(1500 + 100 * i, 10 * min(i, 45 - i), 0) for i in range(45)], *still) == "0" * 50 + " 1"
    # the drive began again: the car jumps to 0, and the street comes to its stop soon after
    assert stand(*on, *[(1500 + 100 * i, 0, 300 - 10 * i) for i in range(30)], *run(4500, 10000, 0, 0), *still) == "0" * 50 + " 1"
    # never in step before, though their speeds crossed on the way
    assert stand(*run(0, 1000, 300, 150), *[(1000 + 100 * i, 300 - 20 * i, 150) for i in range(16)], *run(2600, 4000, 0, 150),
                 *run(4000, 10000, 0, 0), *still) == "0" * 50 + " 1"
    # in step once, then of another speed for longer than one feed is late
    assert stand(*on, *run(1500, 8000, 300, 200), *run(8000, 10000, 0, 0), *still) == "0" * 50 + " 1"
    # the limit: the same for a shorter time is taken for a late feed
    assert stand(*on, *run(1500, 5000, 300, 200), *run(5000, 10000, 0, 0), *still) == "1" * 50 + " 0"


def test_a_clock_that_ran_back_begins_the_step_anew(drv):
    assert match(drv, *run(5000, 6200, 300, 300), *run(100, 1200, 300, 300)) == "0" * 10 + "11" + "0" * 10 + "1 0"


def test_the_speed_s_word(drv):
    for cms, want in ((0, "0x5d000000 0 0 -1"), (1000, "0x5d000168 0 360 -1"), (-1000, "0x5d000168 0 360 -1"), (1, "0x5d000000 0 0 -1"),
                      (2, "0x5d000001 0 1 -1"), (-2147483648, "0x5dffffff 0 16777215 -1")):
        assert ask(drv, "speed", cms).strip() == want


def test_the_layout_s_word(drv):
    for word, want in ((0, "-1 -7"), (0x5C000000, "0 0"), (0x5C0003E8, "0 1000"), (0x5C0003E9, "-1 -7"), (0x5D000000, "-1 -7"), (1000, "-1 -7")):
        assert ask(drv, "word", word).strip() == want


def test_the_command_line(drv):
    assert ask(drv, "args", "--clock") == "0 --clock\n"
    assert ask(drv, "args", "--renderer", "v2", "--scene", "gpu", "--clock") == "1 --renderer v2 --clock\n"
    assert ask(drv, "args", "--scene", "none", "--renderer", "v2") == "2 --renderer v2\n"
    assert ask(drv, "args", "--scene", "cpu") == "0\n"
    for bad in (["--scene"], ["--scene", "GPU"], ["--scene", "gpu"], ["--scene", "gpu", "--renderer", "v1"],
                ["--renderer", "v2", "--scene", "gpu", "--scene", "gpu"]):
        assert ask(drv, "args", *bad) == "-1\n", bad


# ------------------------------------------------------------------------------------------------------------- the open picture

@pytest.mark.parametrize("anim", [0, 400, 1000])
def test_the_open_picture_is_transparent_or_the_closed_one(drv, anim):
    rows = [ln.split() for ln in ask(drv, "open", anim).splitlines()]
    assert len(rows) == 11
    for name, clear, wrong, outside, area, other, is_live in rows:
        assert int(wrong) == int(outside) == int(other) == 0, name
        if is_live == "1":
            assert 0.5 * int(area) < int(clear) < int(area), name
        else:
            assert int(clear) == 0, name


@pytest.mark.parametrize("anim", [0, 1000])
def test_beside_the_street_the_road_has_no_lines_of_its_own(drv, anim):
    """They would not meet the street's. Closed, the road beside the opening has one on each side; and before cl_r2_layered the
    picture does not open at all."""
    same, left, right, open_left, open_right = map(int, ask(drv, "lines", anim).split())
    assert same == 1 and min(left, right) > 24 and max(open_left, open_right) < 12


def test_qnx_cluster_links_no_gl_and_the_scene_owns_no_safety_value():
    make = (CLUSTER / "Makefile").read_text(encoding="utf-8")
    line = next(ln for ln in make.splitlines() if "-lhyp -lscreen" in ln and ln.startswith("\t"))
    assert "GL" not in line
    for name in ("cl_layer.c", "cl_show.c", "cl_r2.c", "qnx_cluster.c"):
        assert not re.search(r"#include <(EGL|GLES)", (CLUSTER / name).read_text(encoding="utf-8")), name
    app = (SCENE / "scene_app.cpp").read_text(encoding="utf-8")
    assert "cl_feed.h" not in app and "cl_state.h" not in app


def test_the_scene_s_window_lies_under_the_cluster_s_with_every_scene_option():
    """qnx-cluster sets a z-order with --scene gpu alone; without one its window is ordered at 0, so the scene is below 0."""
    screen, cluster = ((CLUSTER / n).read_text(encoding="utf-8") for n in ("scene/scene_screen.cpp", "qnx_cluster.c"))
    under = re.search(r"constexpr int kZUnder = (-?\d+);", screen)
    over = re.search(r"^#define BACK_Z_OVER (-?\d+)\b", cluster, re.M)
    assert under and over and int(under.group(1)) < 0 < int(over.group(1))
    assert re.search(r"\bz = kZUnder\b", screen) and "SCREEN_PROPERTY_ZORDER, &z)" in screen


# ------------------------------------------------------------------------------------------------------------- the two programs

# Runs inside the namespace: loopback up, a /dev/shm of its own. argv: cluster-pc, cluster-scene-pc, the pack, the scenario, a directory.
INNER = textwrap.dedent('''
    import os, signal, socket, subprocess, sys, threading, time
    sys.dont_write_bytecode = True
    clpc, scpc, pack, scenario, d, repo = sys.argv[1:7]
    sys.path.insert(0, repo + "/sdv/cluster")
    import clfeed, clmap, clqm
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    qm_on = [True]
    v = {"shown": 8.0, "street": 0.0 if scenario == "other" else 8.0}
    def feed():
        seq = 0
        while True:
            seq += 1
            sock.sendto(clfeed.encode2(seq, time.monotonic_ns(), v=v["shown"], gear=1, hazard=0), ("127.0.0.1", 7190))
            if qm_on[0]:
                at = time.monotonic_ns()
                sock.sendto(clqm.encode(seq, at, simulated=True, map_id=clmap.SAMPLE_MAP_ID, route_id=7,
                                        pose=dict(x=-4000, y=-90, heading=0, speed=round(100 * v["street"]), yaw=0, age=0),
                                        path=(0, [(i * 200, 0) for i in range(30)]),
                                        objects=(0, [(1, 2300, 0, 0, 45, 18, 15)])), ("127.0.0.1", 7194))
            time.sleep(0.05)
    def second():
        """Another program on the sender's host: twice a second, a seq far above, an empty road."""
        s, n = socket.socket(socket.AF_INET, socket.SOCK_DGRAM), 1 << 40
        while True:
            n += 1
            s.sendto(clqm.encode(n, time.monotonic_ns(), simulated=True), ("127.0.0.1", 7194))
            time.sleep(0.5)
    threading.Thread(target=feed, daemon=True).start()
    seen, cond = [], threading.Condition()
    def reader(p):
        for line in p.stdout:
            with cond:
                seen.append(line.strip()); cond.notify_all()
    def wait(text, limit, after=0):
        end = time.monotonic() + limit
        with cond:
            while text not in seen[after:]:
                if not cond.wait(end - time.monotonic()) and time.monotonic() >= end:
                    return False
        return True
    def kept():
        """Wait for three more of the cluster's kept frames, whatever time they take."""
        n, end = len(os.listdir(d + "/cl")), time.monotonic() + 60
        while len(os.listdir(d + "/cl")) < n + 3 and time.monotonic() < end:
            time.sleep(0.02)
    os.mkdir(d + "/cl")
    cl = subprocess.Popen([clpc, d + "/cl", "5", "4000", "--renderer", "v2", "--scene", "gpu", "--size", "1920x1080"],
                          stdout=subprocess.PIPE, text=True)
    threading.Thread(target=reader, args=(cl,), daemon=True).start()
    env = dict(os.environ, SCENE_PC_SHOT=d + "/scene.ppm", LP_NUM_THREADS="2")
    cmd = [scpc, "--bind", "127.0.0.1", "--pack", pack, "--size", "640x360", "--software"]
    if scenario == "cpu-renderer":
        cmd.remove("--software")
    if scenario == "no-gpu":
        env["__EGL_VENDOR_LIBRARY_FILENAMES"] = "/nonexistent"
    if scenario == "hang":
        env["SCENE_PC_STOP_AFTER"] = "120"
    if scenario == "foreign":
        cmd += ["--peer", "127.0.0.9"]
    if scenario in ("ends", "ends-foreign"):
        with open(d + "/net", "w") as f:
            f.write("HOST_ADDR=127.0.0.1\\nPEER_ADDR=127.0.0.%s\\n" % ("1" if scenario == "ends" else "9"))
        cmd[1:3] = ["--ends", d + "/net"]
    sc = None if scenario == "none" else subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env)
    if sc: threading.Thread(target=reader, args=(sc,), daemon=True).start()
    opens = scenario in ("second", "kill", "hang", "data", "short", "ends", "apart")
    print("opened", wait("qnx-cluster: scene open", 60 if opens else 5))
    if opens:
        # the bulb check and NO DATA are never open, and the scene may be up before they are over
        print("live", wait("qnx-cluster: shows PRIMARY card none", 60))
        kept()
        if scenario == "second":
            threading.Thread(target=second, daemon=True).start()
            print("told", wait("qnx-cluster-scene: a datagram of another sender is refused", 60))
            time.sleep(2)
            print("held open", "qnx-cluster: scene covered" not in seen)
            sc.terminate()
        if scenario in ("kill", "ends"): sc.kill()
        if scenario == "data": qm_on[0] = False
        if scenario == "apart": v["street"] = 0.0
        if scenario == "short":
            words = ["/dev/shm/cl-scene-" + name for name in ("beat", "layout", "speed")]
            for name in words: os.truncate(name, 0)
            time.sleep(3)
            print("words back", [os.path.getsize(name) for name in words] == [4, 4, 4])
            count = lambda: open(words[0], "rb").read()
            was = count(); time.sleep(2)
            print("scene goes on", sc.poll() is None and count() != was)
            print("open", [s for s in seen if s.startswith("qnx-cluster: scene ")][-1] == "qnx-cluster: scene open")
        else:
            print("covered", wait("qnx-cluster: scene covered", 60))
        if scenario == "data":
            n = len(seen); qm_on[0] = True
            print("again", wait("qnx-cluster: scene open", 60, n))
        if scenario == "apart":
            n = len(seen); v["street"] = 8.0
            print("too early", wait("qnx-cluster: scene open", 4, n))
            v["shown"] = v["street"] = 14.0
            print("again", wait("qnx-cluster: scene open", 60, n))
        kept()
    print("cluster runs", cl.poll() is None)
    if sc:
        if scenario in ("cpu-renderer", "no-gpu"): sc.wait(30)
        if sc.poll() is None: sc.terminate() if scenario != "hang" else sc.kill()
        print("scene rc", sc.wait(30))
    cl.terminate(); print("cluster rc", cl.wait(30))
    time.sleep(0.2)
    print("\\n".join("| " + s for s in seen))
''')


def gl_env():
    return os.environ.get("SDV_SCENE_GL_CFLAGS", ""), os.environ.get("SDV_SCENE_GL_LIBS", "-lEGL -lGLESv2")


def without_gl(why):
    if os.environ.get("SDV_SCENE_GL_REQUIRED") == "1":
        pytest.fail("SDV_SCENE_GL_REQUIRED=1 and the scene cannot be drawn here: " + why)
    pytest.skip("the scene cannot be drawn here: " + why)


@pytest.fixture(scope="module")
def built(drv, tmp_path_factory):
    d = tmp_path_factory.mktemp("two")
    cflags, libs = gl_env()
    probe = d / "p.cpp"
    probe.write_text("#include <EGL/egl.h>\n#include <GLES3/gl3.h>\n"
                     "int main() { return eglGetError() == EGL_SUCCESS ? int(glGetError()) : 1; }\n", encoding="ascii")
    if subprocess.run(["g++", "-o", str(d / "p"), str(probe), *cflags.split(), *libs.split()], capture_output=True, check=False).returncode != 0:
        without_gl("no headers or libraries of EGL and OpenGL ES 3")
    for make in (["-C", str(CLUSTER), "cluster-pc", "OUT=%s" % d],
                 ["-j2", "-f", str(SCENE / "Makefile"), "cluster-scene-pc", "scene-offscreen", "OUT=%s" % d,
                  "GL_CFLAGS=" + cflags, "GL_LIBS=" + libs]):
        r = subprocess.run(["make", *make], capture_output=True, text=True, check=False)
        assert r.returncode == 0, r.stderr
    sys.path.insert(0, str(CLUSTER))
    import clmap
    (d / "s.qcm").write_bytes(clmap.sample_pack())
    return d


def two(built, tmp, scenario):
    if subprocess.run(["unshare", "-rUnm", "true"], capture_output=True, check=False).returncode != 0:
        pytest.skip("no user, network and mount namespace here")
    (tmp / "inner.py").write_text(INNER, encoding="ascii")
    sh = "ip link set lo up && mount -t tmpfs none /dev/shm && exec %s -B %s %s" % (
        sys.executable, tmp / "inner.py",
        " ".join(map(str, (built / "cluster-pc", built / "cluster-scene-pc", built / "s.qcm", scenario, tmp, REPO))))
    r = subprocess.run(["unshare", "-rUnm", "sh", "-c", sh], capture_output=True, text=True, timeout=300, check=False,
                       env=dict(os.environ, PATH="/usr/sbin:/sbin:" + os.environ["PATH"]))
    assert r.returncode == 0, r.stderr[-3000:]
    out = dict(ln.rsplit(" ", 1) for ln in r.stdout.splitlines() if not ln.startswith("|"))
    return out, [ln[2:] for ln in r.stdout.splitlines() if ln.startswith("| ")]


def pictures(tmp):
    """The cluster's kept frames, each with the share of the manual opening that is transparent (black in a PPM)."""
    out = []
    for p in sorted((tmp / "cl").glob("*.ppm")):
        px = p.read_bytes()[len(b"P6\n1920 1080\n255\n"):]
        at = [(y * 1920 + x) * 3 for y in range(140, 1000, 20) for x in range(580, 1400, 20)]
        out.append(sum(px[i:i + 3] == b"\0\0\0" for i in at) / len(at))
    return out


# ends: the scene has both its addresses from the file the host writes
# apart: the street's car stands while the cluster's drives, then goes at its speed again, then both change theirs
@pytest.mark.parametrize("scenario, rc", [("kill", "-9"), ("hang", "-9"), ("data", "0"), ("ends", "-9"), ("apart", "0")])
def test_the_picture_opens_over_a_scene_that_draws_and_is_covered_when_it_stops(built, tmp_path, scenario, rc):
    out, lines = two(built, tmp_path, scenario)
    assert out["opened"] == out["live"] == out["covered"] == out["cluster runs"] == "True" and out["cluster rc"] == "0" and out["scene rc"] == rc, \
        (out, lines)
    assert out.get("again", "True") == "True"
    assert "qnx-cluster-scene: shows live" in lines
    assert out.get("too early", "False") == "False" and ("qnx-cluster: the street is of another speed" in lines) == (scenario == "apart")
    shares = pictures(tmp_path)
    assert shares[0] < 0.01 and max(shares) > 0.5                              # it starts covered, and was open over most of the area
    if scenario not in ("data", "apart"):
        assert shares[-1] < 0.01                                               # the CPU renderer's own road again, not an empty hole


def test_shared_words_that_are_cut_to_nothing_end_neither_program_and_are_made_again(built, tmp_path):
    out, lines = two(built, tmp_path, "short")
    assert out["opened"] == out["live"] == out["cluster runs"] == "True" and (out["cluster rc"], out["scene rc"]) == ("0", "0"), (out, lines)
    assert out["words back"] == out["scene goes on"] == out["open"] == "True", (out, lines)


def test_a_second_sender_changes_nothing_in_the_street_and_is_said(built, tmp_path):
    out, lines = two(built, tmp_path, "second")
    assert out["opened"] == out["live"] == out["told"] == out["held open"] == "True" and out["scene rc"] == "0", (out, lines)
    assert lines.count("qnx-cluster-scene: a datagram of another sender is refused") == 1, "at most once a minute"
    shows = [ln for ln in lines if ln.startswith("qnx-cluster-scene: shows") and ln != "qnx-cluster-scene: shows absent"]
    assert shows == ["qnx-cluster-scene: shows live"], lines
    end = next(ln for ln in lines if ln.startswith("qnx-cluster-scene: accepted")).split()
    assert int(end[end.index("another-sender") + 1]) >= 1 and end[-2:] == ["foreign", "0"], end


def test_the_scene_program_takes_its_socket_by_the_one_sender_rule_only():
    app = (SCENE / "scene_app.cpp").read_text(encoding="utf-8")
    assert app.count("cl_qm_step_live(") == 1 and "cl_qm_step(" not in app and "ntohs(from.sin_port)" in app


@pytest.mark.parametrize("scenario, rc, says", [
    ("none", None, None),
    ("no-gpu", "3", "no window with OpenGL ES 3.0"),
    ("cpu-renderer", "3", "this renderer draws with the CPU"),
    ("foreign", "0", "qnx-cluster-scene: shows absent"),
    ("other", "0", "qnx-cluster: the street is of another speed"),
    ("ends-foreign", "0", "qnx-cluster-scene: shows absent"),
])
def test_without_a_gpu_or_scene_data_the_cpu_renderer_s_picture_stays(built, tmp_path, scenario, rc, says):
    out, lines = two(built, tmp_path, scenario)
    assert out["opened"] == "False" and out["cluster runs"] == "True" and out["cluster rc"] == "0" and out.get("scene rc") == rc, (out, lines)
    assert says is None or any(says in ln for ln in lines), lines
    assert max(pictures(tmp_path)) < 0.01


@pytest.mark.parametrize("args", [[], ["--bind", "203.0.113.1"], ["--bind", "127.0.0.1", "--size", "10x10"], ["--bind", "127.0.0.1", "--peer", "x"],
                                  ["--bind"], ["--bind", "127.0.0.1", "--extra", "1"], ["--ends"],
                                  ["--ends", "/srv/absent", "--bind", "127.0.0.1"], ["--peer", "127.0.0.1", "--ends", "/srv/absent"]])
def test_the_scene_program_refuses_an_argument(built, args):
    r = subprocess.run([str(built / "cluster-scene-pc"), *args], capture_output=True, text=True, timeout=60, check=False)
    assert r.returncode == 2 and r.stderr.startswith("qnx-cluster-scene: usage")


@pytest.mark.parametrize("text", ["", "HOST_ADDR=127.0.0.1\n", "HOST_ADDR=127.0.0.1\nPEER_ADDR=203.0.113.1\n"])
def test_the_scene_program_refuses_a_file_without_the_two_addresses(built, tmp_path, text):
    (tmp_path / "net").write_text(text, encoding="ascii")
    r = subprocess.run([str(built / "cluster-scene-pc"), "--ends", str(tmp_path / "net")], capture_output=True, text=True, timeout=60, check=False)
    assert (r.returncode, r.stdout) == (2, "") and r.stderr == (
        "qnx-cluster-scene: --ends: the file does not give HOST_ADDR and PEER_ADDR, each an IPv4 literal in loopback or RFC 1918\n")


# ------------------------------------------------------------------------------------------- the same background as the CPU's

SHOT_C = r"""
#include <stdlib.h>
#include <string.h>
#include "cl_r2.h"
int main(int argc, char **argv)
{
	cl_view v;
	FILE *f = fopen(argv[2], "wb");

	memset(&v, 0, sizeof v);
	v.source = CL_V_SRC_PRIMARY;
	return argc != 3 || !f || cl_r2_dump_ppm(f, &v, 0, atoi(argv[1]), 2, CL_R2_W, CL_R2_H) != 0 || fclose(f) != 0;
}
"""


@pytest.mark.parametrize("anim, middle, area", [(0, 1015, (560, 1420)), (1000, 960, (230, 1690))])
def test_the_scene_s_road_and_sky_are_the_cpu_renderer_s(built, tmp_path, anim, middle, area):
    (tmp_path / "s.c").write_text(SHOT_C, encoding="ascii")
    subprocess.run(["gcc", *CFLAGS, "-I", str(CLUSTER), "-o", str(tmp_path / "s"), str(tmp_path / "s.c"),
                    *(str(CLUSTER / s) for s in PORTABLE), "-lm"], check=True)
    subprocess.run([str(tmp_path / "s"), str(anim), str(tmp_path / "cpu.ppm")], check=True)
    (tmp_path / "none.rec").write_text("", encoding="ascii")
    r = subprocess.run([str(built / "scene-offscreen"), "--rec", str(tmp_path / "none.rec"), "--shot", "0", str(anim), str(tmp_path / "gpu")],
                       capture_output=True, text=True, env=dict(os.environ, LP_NUM_THREADS="2"), check=False)
    if "no EGL context" in r.stderr:
        without_gl("Mesa gives no context of OpenGL ES 3.0 without a window")
    assert r.returncode == 0, r.stderr
    a, b = ((tmp_path / n).read_bytes()[len(b"P6\n1920 1080\n255\n"):] for n in ("cpu.ppm", "gpu.ppm"))
    far = n = 0
    chip = (870, 1000) if anim == 0 else (110, 250)
    for y in range(114, 1014, 4):
        for x in range(area[0], area[1], 4):
            if abs(x - middle) < 140 and y > 600 or abs(x - middle) < 330 and chip[0] < y < chip[1]:
                continue                                                       # the car's own drawing, and the chip's second line
            i = (y * 1920 + x) * 3
            n += 1
            far += max(abs(a[i + k] - b[i + k]) for k in range(3)) > 8
    assert n > 20000 and far < 0.03 * n                                        # what is left: the lane marks' edges
