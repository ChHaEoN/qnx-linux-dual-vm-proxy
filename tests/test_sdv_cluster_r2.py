"""Instrument cluster renderer v2: the settled look in integer C99, its glyph atlases and the verdict-only budget check
(sdv/cluster).

What is tested, and how:

- The goldens: each look of cl_budget.c's table (the ten settled looks and the bulb check), the hazard's dark phase, two
  frames of the manual-to-autopilot animation, the first look at detail levels 1 and 0, and the look with the CL-E02
  card, the CL-E04 card and the CL-E05 chip with its tagged values (fields of the view set by the driver), drawn whole by
  cl_r2_draw at 1920 x 1080 and held by sha256 to tests/fixtures/cluster/render2/manifest-1920x1080.sha256, whose lines
  name NAME-1920x1080.ppm (no PPM is committed). On a mismatch the new render is written to pytest's temporary
  directory.
- The key property: a frame drawn by its dirty rectangles (cl_r2_frame, onto a canvas that holds an earlier frame)
  equals the same state drawn whole onto a fresh canvas, over the budget check's whole script (every look, the hazard's
  blink, the autopilot animation, each detail level), into one canvas and into two that alternate as Screen's buffers
  do; and, frame by frame over the whole script, a copy of the renderer whose layouts are one rectangle (the design
  box) draws the same pixels as the real rectangles do.
- The view's gates: no value, chip, backup tag or takeover tag drawn while the source is BOOT or NO DATA, each missing
  field's em dash and its own amber mark, each backup tag, an unknown hazard, reverse, the needle beside the digits,
  the QM scene and the mask's QM bit only under the primary source above level 0, the takeover card only while the
  source is live, the PRND column and the strip's letter for a reverse gear, the G-ball's dot and its glow at the ends
  of its range as a dirty frame, the live path's blink, and the script's segments (takeover 1's return animation,
  takeover 2 snapped to the manual layout, the accent at every anim_q).
- Every visible pixel is written by a whole frame and none of the stride's padding by any frame; the canvas refusals
  (as v1's, with the v2 design size as the smallest canvas); a canvas of another size than the renderer's is refused.
- Between the layouts the speed's digits, or their em dash, are at full strength in exactly one place: the dial's below
  anim_q 500 and the side strip's from it, at every frame of the script's two animations and over anim_q 0 to 1000.
- The safety layer is the same at every detail level: outside the QM scene's area, and inside the cards' rectangles,
  levels 0, 1 and 2 draw the same pixels.
- The budget check's verdict and output on a fake clock: one line `CLB L<n> PASS` or `CLB L<n> FAIL` per level, L2 then
  L1 then L0 for `all`; PASS at no more than 1 overrun in 100 frames and FAIL at one more; a frame of exactly the period
  is no overrun; a frame without the safety layer fails the level; a clock that fails or goes back, or a post that
  fails, is an error with nothing printed for its level; the canvas it posts at frame i is a whole draw of the script's
  frame i; the clock is read before the frame and after the post. Its script covers every look, both hazard phases, the
  autopilot animation and takeover 1's return animation, over the design window of 60 s at the 40 ms frame period
  (CL_APP_PERIOD_MS).
- qnx-cluster's portable half (cl_app.c behind a fake display): --renderer v1|v2 (v1 the default, its frames unchanged),
  v2's first live frames equal the renderer's, the refusals of the new options, and --budget-check's output:
  one verdict line and nothing else, on the fake platform's clock (this PC's own clock is never read by a test), its
  1500 posts a level, SIGUSR1 ignored and SIGTERM ending it by its default action.
- A canvas larger than the design box: every pixel written, the box centred and equal to the design-size render, the
  border the background, a dirty frame's rectangles moved by the box's offset. A frame that failed
  leaves its canvas unseen.
- The glyph atlases: sdv/cluster/cl_font_inter.h is what sdv/cluster/clfont.py writes now from the committed
  outlines, and clfont.py's check refuses a stale header; the outlines carry their source and licence, and
  fonts/OFL-Inter.txt is the SIL Open Font License 1.1 with Inter's copyright line and no Reserved Font Name.
- The ego car's pictures: sdv/cluster/cl_car_ego.h's stamp is of sdv/cluster/clcar.py and clcar_draw.py as they are and
  of itself, for the cameras of cl_r2_layout.h, and clcar.py's check refuses a header edited or stale. Nothing is drawn
  again here: that needs numpy.
- The package's own rules: no allocation in any frame, integer arithmetic only, no clock, socket, signal or Screen call in the renderer or the
  budget check, C99's headers and the package's own only; ASCII and LF only; the README section, the licences row.

Nothing here is a result: every look is simulated display values, and every number is a design value. The budget
check's tests run on a fake clock; no frame time is printed, kept or compared.

What this does NOT show: that a display shows these pixels, any timing of the renderer on any host (the budget
check's verdict is not taken here), the QNX build, the post of dirty rectangles to Screen (qnx_cluster.c posts the
whole buffer), what makes a view from the feeds (tests/test_sdv_cluster_show.py), and any
safety property.

The C half needs gcc on Linux (WSL Ubuntu-24.04 or CI's tooling job); without it those tests skip, and under
SDV_REQUIRE_GEN=1 they fail instead. The manifest is rewritten, after a deliberate change of the renderer, with
`python3 -B tests/test_sdv_cluster_r2.py regold` (gcc on Linux).
"""
import hashlib
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
CLUSTER = REPO / "sdv" / "cluster"
FONTS = CLUSTER / "fonts"
RENDER2 = HERE / "fixtures" / "cluster" / "render2"
MANIFEST = RENDER2 / "manifest-1920x1080.sha256"
REQUIRE_ENV = "SDV_REQUIRE_GEN"

_saved = sys.dont_write_bytecode
sys.dont_write_bytecode = True
if str(CLUSTER) not in sys.path:
    sys.path.insert(0, str(CLUSTER))
import clfeed as cf  # noqa: E402

sys.dont_write_bytecode = _saved

R2_FILES = ("cl_r2.h", "cl_r2.c", "cl_r2_static.c", "cl_r2_layout.h", "cl_font_inter.h", "clfont.py", "cl_car_ego.h",
            "clcar.py", "clcar_draw.py", "cl_budget.h", "cl_budget.c")
FONT_FILES = ("OFL-Inter.txt", "inter-outlines.txt")
FULL = (1920, 1080)                 # the v2 design size, and its smallest canvas
CANVAS_MAX = 16384
PERIOD_MS = 40                      # cl_app.h's CL_APP_PERIOD_MS
WINDOW_MS = 60000
FULL_SUFFIX = "-1920x1080.ppm"

# cl_budget.c's looks, in its table's order.
LOOKS = ("live-later", "live-now", "hazard", "qm-missing", "values-missing", "backup-source", "no-data", "autopilot",
         "takeover-1", "takeover-2", "boot")
# The goldens: name, look, t_ms, anim_q (-1: the look's own), detail level, the view's fields set (KEY=VALUE).
GOLDENS = tuple((n, n, 0, -1, 2, ()) for n in LOOKS) + (
    ("hazard-dark", "hazard", 500, -1, 2, ()),
    ("anim-in-300", "autopilot", 0, 300, 2, ()),
    ("anim-in-700", "autopilot", 0, 700, 2, ()),
    ("live-later-l1", "live-later", 0, -1, 1, ()),
    ("live-later-l0", "live-later", 0, -1, 0, ()),
    ("card-e02", "live-later", 0, -1, 2, ("card=2",)),
    ("card-e04", "live-later", 0, -1, 2, ("card=3",)),
    ("chip-e05", "live-later", 0, -1, 2, ("speed_backup=1", "gear_backup=1", "chip=2")),
)
NAMES = tuple(g[0] for g in GOLDENS)


# ============================================================ the C build

CFLAGS = ("-std=c99", "-Wall", "-Wextra", "-ffp-contract=off")       # the design's
STRICT = ("-Werror", "-Wpedantic")
SAN = ("-O1", "-fsanitize=address,undefined", "-fno-sanitize-recover=all")
R2_SOURCES = ("cl_r2.c", "cl_r2_static.c", "cl_budget.c")
SHOW_SOURCES = ("cl_show.c", "cl_net.c", "cl_layer.c", "cl_mode.c", "cl_backup.c")     # qnx-cluster's table of v2, and what it is made of

# The driver: one command per stdin line, one reply line each (names: one line, the names joined by spaces).
#   names                                   the looks' names
#   render OUT LOOK T ANIM LEVEL STRIDE [KEY=VALUE ...]
#                                           cl_r2_draw whole onto a canvas filled with a sentinel, the stride's padding
#                                           another; "ok" when every visible pixel was written and no padding; PPM to
#                                           OUT (- for none). The KEY=VALUE tokens set fields of the look's view
#                                           (source drive qm card chip speed_backup gear_backup reverse trail hazard
#                                           gear speed needle set ax ay steer
#                                           takeover_s card_age; e03 valid vset vclr take CL_VF_ names joined by +)
#   seq BUFS FRAMES STEP                    the script's frames 0, STEP, 2 STEP ... below FRAMES, at each level, by
#                                           cl_r2_frame into BUFS canvases in turn, each held to a whole draw of the
#                                           same state on a fresh canvas: "frames N whole W dirty D differ X padding P"
#   levels LOOK T ANIM                      pixels that differ between levels 0, 1 and 2 outside the QM area, and inside
#                                           the rectangles of the cards the view shows: "outside N cards M"
#   refuse                                  cl_r2_draw's refusals: one "case ret touched" per case, on one line
#   budget LEVELS FRAMES SLOW EXACT MISS FAILCLK
#                                           cl_budget_check on a fake clock: frame SLOW takes the period + 1 us (-1:
#                                           none; SLOW2 below), frame EXACT the period exactly, frame MISS loses the
#                                           safety bit, the clock fails at call FAILCLK (-1: never). Prints what it
#                                           printed, " | " in place of each newline, then "ret R".
#                                           Then FAILSHOW (the post that fails, counting from 0), CLKBACK (the
#                                           frame whose second clock read is a us before its first) and NHASH (the
#                                           first posts' canvases hashed, appended after "ret R"), each -1, -1, 0
#                                           when absent. The fake holds the clock's order: a frame's canvas and post
#                                           come between its two reads, or they fail.
#   budget2 LEVELS FRAMES A B               as budget with frames A and B slow (two overruns)
#   scripthash LEVEL N                      the hashes of the script's first N frames drawn whole at LEVEL
#   hashseq FRAMES                          a hash of the script's frames at each level, by cl_r2_frame into one canvas
#   failkey                                 a failed frame onto an unseen canvas, then a real one: it is whole
#   big LOOK                                a look on a 2001 x 1203 canvas, and its dirty rectangles there
#   script                                  the script: "window W frames F looks L1,L2,... lit X dark Y anim A"
#   speedscript                             the speed's digits and em dash in the dial and in the side strip, at every
#                                           frame of the script between the layouts (cmd_speed, speed_at)
#   speedsweep LOOK LEVEL                   the same for a look over anim_q 0..1000
#   vreg X0 Y0 X1 Y1 LOOK T ANIM LEVEL [KEY=VALUE ...]
#                                           the look's view with those fields set, drawn whole: the hash of the region
#                                           and cl_r2_draw's drawn mask
#   vcards LOOK ANIM [KEY=VALUE ...]        cl_r2_card_rects of that view: three x0,y0,x1,y1
#   edge                                    the G-ball's dot at its range's ends as a dirty frame, and back: "frames N
#                                           differ D" from whole draws
#   scriptframes                            "drive:anim" of every frame of the script
DRIVER_C = r"""
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "cl_budget.h"
#include "cl_r2.h"
#include "cl_r2_layout.h"

#define FILL 0x5A5A5A5Au
#define PAD 0xA5A5A5A5u
#define MAXTOK 64

static char *tok[MAXTOK];
static int ntok, at;
static cl_r2 *R;

/* The linker's --wrap hands every malloc, calloc and realloc of the driver and the renderer to these. */
static long allocations;
void *__real_malloc(size_t n);
void *__real_calloc(size_t n, size_t size);
void *__real_realloc(void *p, size_t n);
void *__wrap_malloc(size_t n);
void *__wrap_calloc(size_t n, size_t size);
void *__wrap_realloc(void *p, size_t n);

void *__wrap_malloc(size_t n)
{
	allocations++;
	return __real_malloc(n);
}

void *__wrap_calloc(size_t n, size_t size)
{
	allocations++;
	return __real_calloc(n, size);
}

void *__wrap_realloc(void *p, size_t n)
{
	allocations++;
	return __real_realloc(p, n);
}

static long long num(void)
{
	if (at >= ntok) {
		printf("err missing\n");
		exit(2);
	}
	return strtoll(tok[at++], NULL, 0);
}

static uint32_t *make(cl_canvas *c, int w, int h, int stride)
{
	uint32_t *p = malloc((size_t)stride * (size_t)h * sizeof *p);
	int x, y;

	if (!p)
		exit(3);
	for (y = 0; y < h; y++)
		for (x = 0; x < stride; x++)
			p[(size_t)y * (size_t)stride + (size_t)x] = x < w ? FILL : PAD;
	c->pixels = p;
	c->width = w;
	c->height = h;
	c->stride = stride;
	return p;
}

static long count_fill(const cl_canvas *c)
{
	long n = 0;
	int x, y;

	for (y = 0; y < c->height; y++)
		for (x = 0; x < c->width; x++)
			n += c->pixels[(size_t)y * (size_t)c->stride + (size_t)x] == FILL;
	return n;
}

static int padding_ok(const cl_canvas *c)
{
	int x, y;

	for (y = 0; y < c->height; y++)
		for (x = c->width; x < c->stride; x++)
			if (c->pixels[(size_t)y * (size_t)c->stride + (size_t)x] != PAD)
				return 0;
	return 1;
}

static int look_of(const char *name)
{
	int i;

	for (i = 0; i < cl_budget_looks(); i++)
		if (!strcmp(cl_budget_look_name(i), name))
			return i;
	printf("err look\n");
	exit(2);
}

static void view_of(int look, int anim_arg, cl_view *v, int *anim)
{
	cl_budget_look(look, v, anim);
	if (anim_arg >= 0)
		*anim = anim_arg;
}

static void vary(cl_view *v);

static void cmd_render(void)
{
	const char *out = tok[at++];
	int look = look_of(tok[at++]);
	uint64_t t = (uint64_t)num();
	int anim_arg = (int)num(), level = (int)num(), stride = (int)num(), anim, r;
	cl_canvas c;
	cl_view v;
	cl_r2_rects d;

	view_of(look, anim_arg, &v, &anim);
	vary(&v);
	make(&c, CL_R2_W, CL_R2_H, stride);
	r = cl_r2_draw(R, &c, &v, t, anim, level, 1, &d);
	if (r < 0 || count_fill(&c) != 0 || !padding_ok(&c) || d.n != 1) {
		printf("err draw %d fill %ld padding %d rects %d\n", r, count_fill(&c), padding_ok(&c), d.n);
		free(c.pixels);
		return;
	}
	if (strcmp(out, "-") != 0) {
		FILE *f = fopen(out, "wb");
		int w = f ? cl_ppm_write(f, &c) : -1;

		if (!f || fclose(f) != 0 || w != 0) {
			printf("err write\n");
			free(c.pixels);
			return;
		}
	}
	printf("ok\n");
	free(c.pixels);
}

static int same(const cl_canvas *a, const cl_canvas *b)
{
	int y;

	for (y = 0; y < a->height; y++)
		if (memcmp(a->pixels + (size_t)y * (size_t)a->stride, b->pixels + (size_t)y * (size_t)b->stride,
				(size_t)a->width * sizeof(uint32_t)) != 0)
			return 0;
	return 1;
}

/* The visible pixels of a canvas, mixed into one 64-bit number (a word at a time). */
static uint64_t hash_canvas(const cl_canvas *c)
{
	uint64_t h = 1469598103934665603u;
	int x, y;

	for (y = 0; y < c->height; y++)
		for (x = 0; x < c->width; x++)
			h = (h ^ c->pixels[(size_t)y * (size_t)c->stride + (size_t)x]) * 1099511628211u;
	return h;
}

/* The next token as a number, or DEF when the line has none. */
static long opt(long def)
{
	return at < ntok ? (long)strtoll(tok[at++], NULL, 0) : def;
}

static void cmd_seq(void)
{
	int bufs = (int)num(), level;
	long frames = (long)num(), step = (long)num(), i, n = 0, whole = 0, dirty = 0, differ = 0, pad = 0;
	cl_canvas c[3], fresh;
	int k;

	for (k = 0; k < bufs; k++)
		make(&c[k], CL_R2_W, CL_R2_H, CL_R2_W + 8);
	make(&fresh, CL_R2_W, CL_R2_H, CL_R2_W);
	for (level = 2; level >= 0; level--)
		for (i = 0; i < frames; i += step) {
			cl_view v;
			uint64_t t;
			int anim;
			cl_r2_rects d, e;
			cl_canvas *cv = &c[n % bufs];

			cl_budget_script((unsigned)i, &v, &t, &anim);
			if (cl_r2_frame(R, cv, &v, t, anim, level, &d) < 0 ||
				cl_r2_draw(R, &fresh, &v, t, anim, level, 1, &e) < 0) {
				printf("err frame\n");
				return;
			}
			if (d.n == 1 && d.r[0].x0 == 0 && d.r[0].y0 == 0 && d.r[0].x1 == CL_R2_W && d.r[0].y1 == CL_R2_H)
				whole++;
			else
				dirty++;
			differ += !same(cv, &fresh);
			pad += !padding_ok(cv);
			n++;
		}
	printf("frames %ld whole %ld dirty %ld differ %ld padding %ld\n", n, whole, dirty, differ, pad);
	for (k = 0; k < bufs; k++)
		free(c[k].pixels);
	free(fresh.pixels);
}

static int in_rect(const cl_r2_rect *r, int x, int y)
{
	return x >= r->x0 && x < r->x1 && y >= r->y0 && y < r->y1;
}

static void cmd_levels(void)
{
	int look = look_of(tok[at++]);
	uint64_t t = (uint64_t)num();
	int anim_arg = (int)num(), anim, l, x, y, k;
	long outside = 0, cards = 0;
	cl_canvas c[3];
	cl_view v;
	cl_r2_rects d;
	cl_r2_rect qm, card[3];

	view_of(look, anim_arg, &v, &anim);
	for (l = 0; l < 3; l++) {
		make(&c[l], CL_R2_W, CL_R2_H, CL_R2_W);
		if (cl_r2_draw(R, &c[l], &v, t, anim, l, 1, &d) < 0) {
			printf("err draw\n");
			return;
		}
	}
	cl_r2_qm_area(anim, &qm);
	cl_r2_card_rects(&v, anim, card);
	for (y = 0; y < CL_R2_H; y++)
		for (x = 0; x < CL_R2_W; x++) {
			size_t i = (size_t)y * CL_R2_W + (size_t)x;
			int differs = c[0].pixels[i] != c[1].pixels[i] || c[1].pixels[i] != c[2].pixels[i];
			int in_card = 0;

			for (k = 0; k < 3; k++)
				in_card |= in_rect(&card[k], x, y);
			if (!in_rect(&qm, x, y))
				outside += differs;
			else if (in_card)
				cards += differs;
		}
	printf("outside %ld cards %ld\n", outside, cards);
	for (l = 0; l < 3; l++)
		free(c[l].pixels);
}

static void cmd_refuse(void)
{
	static const int sizes[][3] = { { 1919, 1080, 1919 }, { 1920, 1079, 1920 }, { 16385, 1080, 16385 },
					{ 1920, 16385, 1920 }, { 1920, 1080, 1919 }, { 2560, 1440, 2560 } };
	cl_view v;
	cl_canvas c;
	cl_r2_rects d;
	int anim, i, r;
	uint32_t one = FILL;

	cl_budget_look(0, &v, &anim);
	r = cl_r2_draw(R, NULL, &v, 0, anim, 2, 1, &d);
	printf("null-canvas %d -", r);
	make(&c, CL_R2_W, CL_R2_H, CL_R2_W);
	r = cl_r2_draw(R, &c, NULL, 0, anim, 2, 1, &d);
	printf(" null-view %d %s", r, count_fill(&c) == (long)CL_R2_W * CL_R2_H ? "untouched" : "written");
	r = cl_r2_draw(R, &c, &v, 0, anim, 3, 1, &d);
	printf(" level-3 %d %s", r, count_fill(&c) == (long)CL_R2_W * CL_R2_H ? "untouched" : "written");
	r = cl_r2_draw(R, &c, &v, 0, 1001, 2, 1, &d);
	printf(" anim-1001 %d %s", r, count_fill(&c) == (long)CL_R2_W * CL_R2_H ? "untouched" : "written");
	r = cl_r2_draw(NULL, &c, &v, 0, anim, 2, 1, &d);
	printf(" null-r2 %d %s", r, count_fill(&c) == (long)CL_R2_W * CL_R2_H ? "untouched" : "written");
	free(c.pixels);
	c.pixels = NULL;
	r = cl_r2_draw(R, &c, &v, 0, anim, 2, 1, &d);
	printf(" null-pixels %d -", r);
	for (i = 0; i < 6; i++) {
		c.pixels = &one;
		c.width = sizes[i][0];
		c.height = sizes[i][1];
		c.stride = sizes[i][2];
		r = cl_r2_draw(R, &c, &v, 0, anim, 2, 1, &d);
		printf(" size-%dx%d-%d %d %s", sizes[i][0], sizes[i][1], sizes[i][2], r,
			one == FILL ? "untouched" : "written");
	}
	printf(" create-1919 %s", cl_r2_create(1919, 1080, 0) ? "made" : "refused");
	printf(" create-1080 %s\n", cl_r2_create(1920, 1079, 0) ? "made" : "refused");
}

/* The fake clock: two reads a frame (before and after it); frame k's second read is its start + its duration. */
struct fake {
	long slow[2], exact, miss, failclk, calls, frame;
	long failshow, clkback, nhash, shown;
	uint64_t t, hashes[8];
	cl_canvas c;
};

static int fk_now(void *ctx, uint64_t *us)
{
	struct fake *f = ctx;
	long call = f->calls++;

	if (call == f->failclk)
		return -1;
	if (call % 2 == 1) {
		long k = f->frame;
		uint64_t dur = 1;

		if (k == f->clkback)
			dur = (uint64_t)0 - 1u;		/* the second read is one us before the first */
		else if (k == f->slow[0] || k == f->slow[1])
			dur = (uint64_t)CL_BUDGET_PERIOD_MS * 1000u + 1u;
		else if (k == f->exact)
			dur = (uint64_t)CL_BUDGET_PERIOD_MS * 1000u;
		f->t += dur;
		f->frame++;
	} else {
		f->t += 7;
	}
	*us = f->t;
	return 0;
}

/* The clock's order, held by the fake: frame k's canvas is asked for after the clock's first read of frame k and
 * before its second (calls is then 2k + 1), and so is the post. A check that reads the clock elsewhere fails. */
static int fk_frame(void *ctx, cl_canvas *c)
{
	struct fake *f = ctx;

	if (f->calls != 2 * f->frame + 1)
		return -1;
	*c = f->c;
	return 0;
}

static int fk_show(void *ctx)
{
	struct fake *f = ctx;
	long k = f->shown++;

	if (f->calls != 2 * f->frame + 1)
		return -1;
	if (k < f->nhash && k < 8)
		f->hashes[k] = hash_canvas(&f->c);
	return k == f->failshow ? -1 : 0;
}

static unsigned fk_mask(void *ctx, unsigned drawn)
{
	struct fake *f = ctx;

	return f->frame == f->miss ? drawn & ~(unsigned)CL_R2_DRAWN_SAFETY : drawn;
}

static void cmd_budget(int two)
{
	const char *levels = tok[at++];
	long frames = (long)num();
	struct fake f;
	cl_budget_io io;
	char buf[512];
	FILE *mem;
	cl_r2 *own;
	size_t n, i;
	int r;

	memset(&f, 0, sizeof f);
	f.slow[0] = (long)num();
	f.slow[1] = two ? (long)num() : -1;
	f.exact = two ? -1 : (long)num();
	f.miss = two ? -1 : (long)num();
	f.failclk = two ? -1 : (long)num();
	f.failshow = opt(-1);
	f.clkback = opt(-1);
	f.nhash = opt(0);
	make(&f.c, CL_R2_W, CL_R2_H, CL_R2_W);
	io.now_us = fk_now;
	io.frame = fk_frame;
	io.show = fk_show;
	io.mask = fk_mask;
	io.ctx = &f;
	mem = tmpfile();
	if (!mem) {
		printf("err tmpfile\n");
		return;
	}
	own = f.nhash ? cl_r2_create(CL_R2_W, CL_R2_H, 0) : NULL;
	r = cl_budget_check(own ? own : R, levels, (unsigned)frames, &io, mem);
	if (own)
		cl_r2_destroy(own);
	rewind(mem);
	n = fread(buf, 1, sizeof buf - 1, mem);
	fclose(mem);
	buf[n] = '\0';
	for (i = 0; i < n; i++) {
		if (buf[i] == '\n')
			printf(" | ");
		else
			putchar(buf[i]);
	}
	printf("ret %d", r);
	for (i = 0; i < (size_t)f.nhash && i < 8; i++)
		printf(" %016llx", (unsigned long long)f.hashes[i]);
	printf("\n");
	free(f.c.pixels);
}

/* The script's first N frames at LEVEL, each drawn whole onto a fresh canvas: their hashes, in order. */
static void cmd_scripthash(void)
{
	int level = (int)num(), n = (int)num(), i;
	cl_canvas c;

	make(&c, CL_R2_W, CL_R2_H, CL_R2_W);
	for (i = 0; i < n; i++) {
		cl_view v;
		uint64_t t;
		int anim;

		cl_budget_script((unsigned)i, &v, &t, &anim);
		if (cl_r2_draw(R, &c, &v, t, anim, level, 1, NULL) < 0) {
			printf("err draw\n");
			return;
		}
		printf(i ? " %016llx" : "%016llx", (unsigned long long)hash_canvas(&c));
	}
	printf("\n");
	free(c.pixels);
}

static void cmd_script(void)
{
	unsigned i, frames = cl_budget_frames();
	int seen[32] = { 0 }, lit = 0, dark = 0, anim_mid = 0, k;

	for (i = 0; i < frames; i++) {
		cl_view v;
		uint64_t t;
		int anim;

		k = cl_budget_script(i, &v, &t, &anim);
		if (k >= 0 && k < 32)
			seen[k] = 1;
		if (v.hazard && (v.valid & CL_VF_HAZARD) && v.source >= CL_V_SRC_PRIMARY)
			((3u * (unsigned)(t % 2000u)) % 2000u < 1000u ? &lit : &dark)[0]++;
		anim_mid += anim > 0 && anim < CL_R2_ANIM_ONE;
	}
	printf("window %d frames %u looks", CL_BUDGET_WINDOW_MS, frames);
	for (k = 0; k < 32; k++)
		if (seen[k])
			printf(" %s", cl_budget_look_name(k));
	printf(" lit %d dark %d anim %d\n", lit, dark, anim_mid);
}

/* LOOK drawn whole by a fresh renderer, its glows from sprites, then with the sprites off: "sprites N same S". */
static void cmd_sprites(void)
{
	int look = look_of(tok[at++]), anim, n;
	cl_r2 *r = cl_r2_create(CL_R2_W, CL_R2_H, 0);
	cl_canvas a, b;
	cl_view v;

	if (!r) {
		printf("err create\n");
		return;
	}
	cl_budget_look(look, &v, &anim);
	make(&a, CL_R2_W, CL_R2_H, CL_R2_W);
	make(&b, CL_R2_W, CL_R2_H, CL_R2_W);
	cl_r2_draw(r, &a, &v, 0, anim, 2, 1, NULL);
	n = r->n_glow;
	r->glow_off = 1;
	cl_r2_draw(r, &b, &v, 0, anim, 2, 1, NULL);
	printf("sprites %d same %d\n", n, same(&a, &b));
	free(a.pixels);
	free(b.pixels);
	cl_r2_destroy(r);
}

static void cmd_look(void)
{
	cl_view v;
	int anim;

	cl_budget_look(look_of(tok[at++]), &v, &anim);
	printf("anim %d drive %d\n", anim, v.drive);
}

/* The speed's two places: inside the dial's hub (clear of the needle, the arc and the dial's numbers) and the left of
 * the side strip's digits (clear of the strip's bar and of the dial's arc and its glow). */
static const cl_r2_rect speed_place[2] = { { 250, 555, 410, 655 }, { 56, 505, 98, 565 } };

static int luma(uint32_t p)
{
	return (int)((77u * (p >> 16 & 255u) + 150u * (p >> 8 & 255u) + 29u * (p & 255u)) >> 8);
}

/* The greatest difference of luminance between a and b in a place. */
static int contrast(const cl_canvas *a, const cl_canvas *b, const cl_r2_rect *q)
{
	int x, y, d, most = 0;

	for (y = q->y0; y < q->y1; y++)
		for (x = q->x0; x < q->x1; x++) {
			size_t i = (size_t)y * CL_R2_W + (size_t)x;

			d = luma(a->pixels[i]) - luma(b->pixels[i]);
			d = d < 0 ? -d : d;
			most = d > most ? d : most;
		}
	return most;
}

static long count_col(const cl_canvas *c, const cl_r2_rect *q, uint32_t col)
{
	long n = 0;
	int x, y;

	for (y = q->y0; y < q->y1; y++)
		for (x = q->x0; x < q->x1; x++)
			n += c->pixels[(size_t)y * CL_R2_W + (size_t)x] == col;
	return n;
}

/* View v at anim drawn with the speed 150, 288 (the needle the same, so that only the digits differ) and none.
 * For the dial and then the strip: the digits' contrast (150 against 288), the pixels of the digits' own colour, the
 * em dash's own colour without a speed, and whether the three pictures are the same there. */
static int speed_at(cl_canvas *c, const cl_view *view, uint64_t t, int anim, int level)
{
	static const int32_t speeds[2] = { 1500, 2880 };
	cl_view v = *view;
	int k;

	for (k = 0; k < 3; k++) {
		if (k < 2) {
			v.valid |= CL_VF_SPEED;
			v.speed_kmh10 = speeds[k];
			v.needle_kmh10 = 2400;
		} else {
			v.valid &= (uint16_t)~CL_VF_SPEED;
		}
		if (cl_r2_draw(R, &c[k], &v, t, anim, level, 1, NULL) < 0)
			return -1;
	}
	printf("%d:%d", v.drive, anim);
	for (k = 0; k < 2; k++) {
		const cl_r2_rect *q = &speed_place[k];

		printf(":%d:%ld:%ld:%d", contrast(&c[0], &c[1], q), count_col(&c[0], q, C_TEXT1),
			count_col(&c[2], q, C_TEXT2), !contrast(&c[0], &c[1], q) && !contrast(&c[0], &c[2], q));
	}
	return 0;
}

/* speedscript: every frame of the script between the layouts. speedsweep LOOK LEVEL: that look at anim_q 0, 25 ...
 * 1000 and beside the hand-over and the ends. One "drive:anim:DIAL x 4:STRIP x 4" a frame. */
static void cmd_speed(int script)
{
	static const int extra[] = { 1, 499, 501, 999 };
	int look = script ? 0 : look_of(tok[at++]), level = script ? 2 : (int)num(), anim, own, k;
	cl_canvas c[3];
	const char *sep = "";
	unsigned i;
	cl_view v;

	for (k = 0; k < 3; k++)
		make(&c[k], CL_R2_W, CL_R2_H, CL_R2_W);
	for (i = 0; i < (script ? cl_budget_frames() : 45u); i++) {
		uint64_t t = 0;

		if (script) {
			cl_budget_script(i, &v, &t, &anim);
			if (anim == 0 || anim == CL_R2_ANIM_ONE)
				continue;
		} else {
			cl_budget_look(look, &v, &own);
			anim = i < 41u ? (int)i * 25 : extra[i - 41u];
		}
		printf("%s", sep);
		sep = " ";
		if (speed_at(c, &v, t, anim, level) < 0) {
			printf("err draw\n");
			return;
		}
	}
	printf("\n");
	for (k = 0; k < 3; k++)
		free(c[k].pixels);
}

/* r2_static_draw's calls while the whole script is drawn at each level into two canvases in turn. */
static void cmd_statics(void)
{
	unsigned before = R->static_draws, i;
	cl_canvas c[2];
	int level, n = 0;
	long asked;

	make(&c[0], CL_R2_W, CL_R2_H, CL_R2_W);
	make(&c[1], CL_R2_W, CL_R2_H, CL_R2_W);
	asked = allocations;
	for (level = 2; level >= 0; level--)
		for (i = 0; i < cl_budget_frames(); i++) {
			cl_view v;
			uint64_t t;
			int anim;

			cl_budget_script(i, &v, &t, &anim);
			if (cl_r2_frame(R, &c[n++ % 2], &v, t, anim, level, NULL) < 0) {
				printf("err frame\n");
				return;
			}
		}
	asked = allocations - asked;
	printf("static %u created %u allocations %ld\n", R->static_draws - before, before, asked);
	free(c[0].pixels);
	free(c[1].pixels);
}

/* The live dump by renderers that have drawn, plain and swapped, against the dump by a renderer of its own. */
static void cmd_livedump(void)
{
	cl_r2 *r[2];
	FILE *want = tmpfile(), *got;
	int k, x, y, same;
	cl_view v;
	uint64_t t;
	int anim;

	cl_budget_script(0, &v, &t, &anim);
	if (!want || cl_r2_dump_ppm(want, &v, 0, anim, 2, CL_R2_W, CL_R2_H) != 0) {
		printf("err want\n");
		return;
	}
	for (k = 0; k < 2; k++) {
		unsigned before;

		r[k] = cl_r2_create(CL_R2_W, CL_R2_H, k);
		got = tmpfile();
		if (!r[k] || !got) {
			printf("err live\n");
			return;
		}
		before = r[k]->static_draws;
		x = cl_r2_dump_live(r[k], got, &v, 0, anim, 2, CL_R2_W, CL_R2_H);
		rewind(want);
		rewind(got);
		do {
			x |= ferror(got);
			y = getc(want);
			same = y == getc(got);
		} while (same && y != EOF);
		printf("%s%d %d %u %d", k ? " " : "", x, same, r[k]->static_draws - before,
			cl_r2_dump_live(r[k], got, &v, 0, anim, 2, CL_R2_W + 1, CL_R2_H));
		fclose(got);
		cl_r2_destroy(r[k]);
	}
	printf("\n");
	fclose(want);
}

static void cmd_probe(void)
{
	int look = look_of(tok[at++]);
	uint64_t t = (uint64_t)num();
	int anim_arg = (int)num(), level = (int)num(), x = (int)num(), y = (int)num(), anim;
	cl_canvas c;
	cl_view v;

	view_of(look, anim_arg, &v, &anim);
	make(&c, CL_R2_W, CL_R2_H, CL_R2_W);
	if (cl_r2_draw(R, &c, &v, t, anim, level, 1, NULL) < 0) {
		printf("err draw\n");
		return;
	}
	printf("px %08x\n", (unsigned)c.pixels[(size_t)y * CL_R2_W + (size_t)x]);
	free(c.pixels);
}

/* Look LOOK's view with one value set to an extreme: the k-th of the view's int32 values (and gear and n_obj). */
static int32_t *field(cl_view *v, int k)
{
	int32_t *f[] = { &v->speed_kmh10, &v->needle_kmh10, &v->set_kmh10, &v->ax_cms2, &v->ay_cms2, &v->steer_d10, &v->odo_km,
		&v->trip_hm, &v->range_km, &v->temp_c, &v->clock_min, &v->takeover_s, &v->card_age_s,
		&v->q.path_m, &v->q.light_x_cm, &v->q.light_z_cm, &v->q.nav_dist_m, &v->q.route_hm,
		&v->q.arrive_min, &v->q.obj[0].x_cm, &v->q.obj[0].z_cm, &v->q.obj[1].x_cm, &v->q.obj[1].z_cm };

	return k < (int)(sizeof f / sizeof f[0]) ? f[k] : NULL;
}

/* Every look below drawn whole with each value at INT32_MIN, -1, 0 and INT32_MAX, and gear and n_obj at their
 * extremes: "ok N" after N draws (the sanitizers end the driver on undefined behaviour). */
static void cmd_extreme(void)
{
	static const char *const looks[] = { "live-later", "autopilot", "takeover-1", "takeover-2", "hazard",
		"backup-source" };
	static const int32_t vals[] = { INT32_MIN, -1, 0, INT32_MAX };
	cl_canvas c;
	long n = 0;
	unsigned l;
	int k, j, anim;

	make(&c, CL_R2_W, CL_R2_H, CL_R2_W);
	for (l = 0; l < sizeof looks / sizeof looks[0]; l++)
		for (k = 0; k < 25; k++)
			for (j = 0; j < 4; j++) {
				cl_view v;
				int32_t *f;

				cl_budget_look(look_of(looks[l]), &v, &anim);
				f = field(&v, k);
				if (f)
					*f = vals[j];
				else if (k == 23)
					v.gear = (int8_t)(j < 2 ? -128 : 127);
				else
					v.q.n_obj = (uint8_t)(j < 2 ? 0 : 255);
				v.valid = 0xFFFFu;
				if (cl_r2_draw(R, &c, &v, 0, anim, 2, 1, NULL) < 0) {
					printf("err draw\n");
					return;
				}
				n++;
			}
	printf("ok %ld\n", n);
	free(c.pixels);
}

/* Views with values at their drawn ranges' edges (gears up to two digits, the G-ball's corners, the steering's ends),
 * with each chip, tag and missing field's mark in turn, REVERSE and the unknown hazard, each drawn as a dirty frame over
 * an earlier frame of the same layout and level, and held to a whole draw. */
static void cmd_seqx(void)
{
	static const char *const looks[] = { "live-later", "backup-source", "values-missing", "hazard", "autopilot",
		"takeover-2" };
	static const int ays[] = { -2000, -600, 0, 600, 2000 }, gears[] = { -12, -1, 0, 1, 9, 12 };
	cl_canvas c, fresh;
	long n = 0, differ = 0;
	uint64_t hash = 1469598103934665603u;
	cl_r2 *r = cl_r2_create(CL_R2_W, CL_R2_H, 0);
	unsigned l;
	int a, g, s, level, anim;

	if (!r) {
		printf("err create\n");
		return;
	}
	make(&c, CL_R2_W, CL_R2_H, CL_R2_W);
	make(&fresh, CL_R2_W, CL_R2_H, CL_R2_W);
	for (level = 2; level >= 0; level -= 2)
		for (l = 0; l < sizeof looks / sizeof looks[0]; l++)
			for (a = 0; a < 5; a++)
				for (g = 0; g < 6; g++)
					for (s = -1; s <= 1; s++) {
						cl_view v;

						cl_budget_look(look_of(looks[l]), &v, &anim);
						v.ay_cms2 = ays[a];
						v.ax_cms2 = ays[4 - a];
						v.gear = (int8_t)gears[g];
						v.steer_d10 = s * 9000;
						v.speed_kmh10 = s < 0 ? 0 : s ? 2400 : 999;
						v.needle_kmh10 = v.speed_kmh10;
						v.takeover_s = s < 0 ? 0 : s ? 99 : 7;
						v.chip = (uint8_t)((a + g) % 6);
						v.reverse = gears[g] < 0;
						v.speed_backup = (uint8_t)(a & 1);
						v.gear_backup = (uint8_t)(g & 1);
						v.e03 = (uint16_t)(g % 3 == 0 ? 0x3FFF : 0);
						if (a == 3)	/* every field missing, marked or not */
							v.valid = 0;
						if (cl_r2_frame(r, &c, &v, (uint64_t)(a * 333), anim, level, NULL) < 0 ||
						cl_r2_draw(r, &fresh, &v, (uint64_t)(a * 333), anim, level, 1, NULL) < 0) {
							printf("err frame\n");
							return;
						}
						differ += !same(&c, &fresh);
						hash = (hash ^ hash_canvas(&c)) * 1099511628211u;
						n++;
					}
	printf("frames %ld differ %ld hash %016llx\n", n, differ, (unsigned long long)hash);
	free(c.pixels);
	free(fresh.pixels);
	cl_r2_destroy(r);
}

/* The script's frames 0, 1, 2 ... at each level by cl_r2_frame into one canvas of a renderer of its own, a hash of
 * every canvas in turn: the real renderer and a build whose layouts are one rectangle must give the same. */
static void cmd_hashseq(void)
{
	long frames = (long)num(), n = 0, i;
	uint64_t hash = 1469598103934665603u;
	cl_r2 *r = cl_r2_create(CL_R2_W, CL_R2_H, 0);
	cl_canvas c;
	int level;

	if (!r) {
		printf("err create\n");
		return;
	}
	make(&c, CL_R2_W, CL_R2_H, CL_R2_W);
	for (level = 2; level >= 0; level--)
		for (i = 0; i < frames; i++) {
			cl_view v;
			uint64_t t;
			int anim;

			cl_budget_script((unsigned)i, &v, &t, &anim);
			if (cl_r2_frame(r, &c, &v, t, anim, level, NULL) < 0) {
				printf("err frame\n");
				return;
			}
			hash = (hash ^ hash_canvas(&c)) * 1099511628211u;
			n++;
		}
	printf("frames %ld hash %016llx\n", n, (unsigned long long)hash);
	free(c.pixels);
	cl_r2_destroy(r);
}

/* A frame that fails on a canvas the renderer has not seen, then a real frame onto it: the real one is whole. */
static void cmd_failkey(void)
{
	cl_r2 *r = cl_r2_create(CL_R2_W, CL_R2_H, 0);
	cl_canvas c, fresh;
	cl_r2_rects d;
	cl_view v;
	int anim, first, second;

	if (!r) {
		printf("err create\n");
		return;
	}
	make(&c, CL_R2_W, CL_R2_H, CL_R2_W);
	make(&fresh, CL_R2_W, CL_R2_H, CL_R2_W);
	cl_budget_look(look_of("live-later"), &v, &anim);
	first = cl_r2_frame(r, &c, NULL, 0, anim, 2, &d);
	second = cl_r2_frame(r, &c, &v, 0, anim, 2, &d);
	cl_r2_draw(r, &fresh, &v, 0, anim, 2, 1, NULL);
	printf("first %d second %d rects %d whole %d same %d\n", first, second > 0, d.n,
		d.n == 1 && d.r[0].x0 == 0 && d.r[0].y0 == 0 && d.r[0].x1 == CL_R2_W && d.r[0].y1 == CL_R2_H,
		same(&c, &fresh));
	free(c.pixels);
	free(fresh.pixels);
	cl_r2_destroy(r);
}

/* LOOK on a canvas larger than the design box (2001 x 1203, its stride padded) by a renderer made for that size:
 * a whole draw writes every pixel and no padding, the design box sits at the centre and equals the design-size render,
 * the border is the background; then two frames of the script (the second by dirty rectangles) and the second's
 * rectangles, which are the design-size ones moved by the box's offset, and its pixels equal a whole draw. */
static void cmd_big(void)
{
	enum { BW = 2001, BH = 1203, STRIDE = BW + 5, OX = (BW - CL_R2_W) / 2, OY = (BH - CL_R2_H) / 2 };
	int look = look_of(tok[at++]), anim, anim2, x, y, k, shifted = 1;
	cl_r2 *rb = cl_r2_create(BW, BH, 0), *rs = cl_r2_create(CL_R2_W, CL_R2_H, 0);
	cl_canvas cb, cs, cd, cw;
	cl_r2_rects db, ds;
	long unwritten = 0, box = 0, border = 0;
	cl_view v, v2;
	uint64_t t, t2;

	if (!rb || !rs) {
		printf("err create\n");
		return;
	}
	cl_budget_look(look, &v, &anim);
	make(&cb, BW, BH, STRIDE);
	make(&cs, CL_R2_W, CL_R2_H, CL_R2_W);
	if (cl_r2_draw(rb, &cb, &v, 0, anim, 2, 1, NULL) < 0 || cl_r2_draw(rs, &cs, &v, 0, anim, 2, 1, NULL) < 0) {
		printf("err draw\n");
		return;
	}
	for (y = 0; y < BH; y++)
		for (x = 0; x < BW; x++) {
			uint32_t px = cb.pixels[(size_t)y * STRIDE + (size_t)x];

			unwritten += px == FILL;
			if (x >= OX && x < OX + CL_R2_W && y >= OY && y < OY + CL_R2_H)
				box += px != cs.pixels[(size_t)(y - OY) * CL_R2_W + (size_t)(x - OX)];
			else
				border += px != C_BG_BOT;
		}
	printf("unwritten %ld padding %d box %ld border %ld", unwritten, padding_ok(&cb), box, border);
	/* the script's frames 10 and 11 (the same look, the same key): the second is drawn by dirty rectangles */
	free(cs.pixels);
	make(&cd, BW, BH, STRIDE);
	make(&cw, BW, BH, STRIDE);
	make(&cs, CL_R2_W, CL_R2_H, CL_R2_W);
	cl_budget_script(10, &v, &t, &anim);
	cl_budget_script(11, &v2, &t2, &anim2);
	cl_r2_frame(rb, &cd, &v, t, anim, 2, NULL);
	cl_r2_frame(rs, &cs, &v, t, anim, 2, NULL);
	if (cl_r2_frame(rb, &cd, &v2, t2, anim2, 2, &db) < 0 || cl_r2_frame(rs, &cs, &v2, t2, anim2, 2, &ds) < 0 ||
		cl_r2_draw(rb, &cw, &v2, t2, anim2, 2, 1, NULL) < 0) {
		printf("\nerr frame\n");
		return;
	}
	for (k = 0; k < ds.n && k < db.n; k++)
		shifted &= db.r[k].x0 == ds.r[k].x0 + OX && db.r[k].y0 == ds.r[k].y0 + OY &&
				db.r[k].x1 == ds.r[k].x1 + OX && db.r[k].y1 == ds.r[k].y1 + OY;
	printf(" rects %d shifted %d dirty-is-whole %d\n", db.n, shifted && db.n == ds.n, same(&cd, &cw));
	free(cb.pixels);
	free(cs.pixels);
	free(cd.pixels);
	free(cw.pixels);
	cl_r2_destroy(rb);
	cl_r2_destroy(rs);
}

/* ---- variants: a look's view with fields set from the KEY=VALUE tokens that end the line */

/* CL_VF_ names joined by '+' as a mask. */
static unsigned vf_bits(const char *s)
{
	static const struct {
		const char *name;
		unsigned bit;
	} names[] = {
		{ "SPEED", CL_VF_SPEED }, { "SET", CL_VF_SET }, { "GEAR", CL_VF_GEAR }, { "AX", CL_VF_AX },
		{ "AY", CL_VF_AY }, { "STEER", CL_VF_STEER }, { "HAZARD", CL_VF_HAZARD }, { "ODO", CL_VF_ODO },
		{ "TRIP", CL_VF_TRIP }, { "RANGE", CL_VF_RANGE }, { "TEMP", CL_VF_TEMP }, { "CLOCK", CL_VF_CLOCK },
		{ "TAKEOVER", CL_VF_TAKEOVER }, { "AUTOPILOT", CL_VF_AUTOPILOT }
	};
	unsigned bits = 0, i;

	while (*s) {
		size_t n = strcspn(s, "+");
		int found = 0;

		for (i = 0; i < sizeof names / sizeof names[0]; i++)
			if (strlen(names[i].name) == n && strncmp(names[i].name, s, n) == 0) {
				bits |= names[i].bit;
				found = 1;
			}
		if (!found) {
			printf("err vf\n");
			exit(2);
		}
		s += n;
		if (*s == '+')
			s++;
	}
	return bits;
}

static int key_is(const char *kv, size_t kl, const char *name)
{
	return strlen(name) == kl && strncmp(kv, name, kl) == 0;
}

/* The line's remaining tokens, each KEY=VALUE: source, drive, qm, card, chip, speed_backup, gear_backup, reverse, trail
 * (how many points), hazard, dark, gear, speed (the needle too), needle, set, ax, ay, steer, takeover_s and card_age (numbers);
 * e03, valid (set), vset (add) and vclr (remove) (CL_VF_ names). */
static void vary(cl_view *v)
{
	while (at < ntok) {
		const char *kv = tok[at++], *eq = strchr(kv, '=');
		size_t kl;
		long n;

		if (!eq) {
			printf("err kv\n");
			exit(2);
		}
		kl = (size_t)(eq - kv);
		n = strtol(eq + 1, NULL, 0);
		if (key_is(kv, kl, "source"))
			v->source = (uint8_t)n;
		else if (key_is(kv, kl, "drive"))
			v->drive = (uint8_t)n;
		else if (key_is(kv, kl, "qm"))
			v->qm = (uint8_t)n;
		else if (key_is(kv, kl, "card"))
			v->card = (uint8_t)n;
		else if (key_is(kv, kl, "dark"))
			v->dark = (uint8_t)n;
		else if (key_is(kv, kl, "chip"))
			v->chip = (uint8_t)n;
		else if (key_is(kv, kl, "speed_backup"))
			v->speed_backup = (uint8_t)n;
		else if (key_is(kv, kl, "gear_backup"))
			v->gear_backup = (uint8_t)n;
		else if (key_is(kv, kl, "reverse"))
			v->reverse = (uint8_t)n;
		else if (key_is(kv, kl, "trail"))
			v->n_trail = (uint8_t)n;
		else if (key_is(kv, kl, "hazard"))
			v->hazard = (uint8_t)n;
		else if (key_is(kv, kl, "gear"))
			v->gear = (int8_t)n;
		else if (key_is(kv, kl, "speed"))
			v->speed_kmh10 = v->needle_kmh10 = (int32_t)n;
		else if (key_is(kv, kl, "needle"))
			v->needle_kmh10 = (int32_t)n;
		else if (key_is(kv, kl, "set"))
			v->set_kmh10 = (int32_t)n;
		else if (key_is(kv, kl, "ax"))
			v->ax_cms2 = (int32_t)n;
		else if (key_is(kv, kl, "ay"))
			v->ay_cms2 = (int32_t)n;
		else if (key_is(kv, kl, "steer"))
			v->steer_d10 = (int32_t)n;
		else if (key_is(kv, kl, "takeover_s"))
			v->takeover_s = (int32_t)n;
		else if (key_is(kv, kl, "card_age"))
			v->card_age_s = (int32_t)n;
		else if (key_is(kv, kl, "e03"))
			v->e03 = (uint16_t)vf_bits(eq + 1);
		else if (key_is(kv, kl, "valid"))
			v->valid = (uint16_t)vf_bits(eq + 1);
		else if (key_is(kv, kl, "vset"))
			v->valid |= (uint16_t)vf_bits(eq + 1);
		else if (key_is(kv, kl, "vclr"))
			v->valid &= (uint16_t)~vf_bits(eq + 1);
		else {
			printf("err key\n");
			exit(2);
		}
	}
}

static uint64_t hash_region(const cl_canvas *c, int x0, int y0, int x1, int y1)
{
	uint64_t h = 1469598103934665603u;
	int x, y;

	for (y = y0; y < y1; y++)
		for (x = x0; x < x1; x++)
			h = (h ^ c->pixels[(size_t)y * (size_t)c->stride + (size_t)x]) * 1099511628211u;
	return h;
}

/* vreg X0 Y0 X1 Y1 LOOK T ANIM LEVEL [KEY=VALUE ...]: the variant drawn whole; the hash of the region and the mask. */
static void cmd_vreg(void)
{
	int x0 = (int)num(), y0 = (int)num(), x1 = (int)num(), y1 = (int)num();
	int look = look_of(tok[at++]);
	uint64_t t = (uint64_t)num();
	int anim_arg = (int)num(), level = (int)num(), anim, r;
	cl_canvas c;
	cl_view v;

	view_of(look, anim_arg, &v, &anim);
	vary(&v);
	make(&c, CL_R2_W, CL_R2_H, CL_R2_W);
	r = cl_r2_draw(R, &c, &v, t, anim, level, 1, NULL);
	if (r < 0)
		printf("err draw\n");
	else
		printf("%016llx %d\n", (unsigned long long)hash_region(&c, x0, y0, x1, y1), r);
	free(c.pixels);
}

/* vcards LOOK ANIM [KEY=VALUE ...]: cl_r2_card_rects of the variant, the three rectangles. */
static void cmd_vcards(void)
{
	int look = look_of(tok[at++]);
	int anim_arg = (int)num(), anim, k;
	cl_view v;
	cl_r2_rect card[3];

	view_of(look, anim_arg, &v, &anim);
	vary(&v);
	cl_r2_card_rects(&v, anim, card);
	for (k = 0; k < 3; k++)
		printf(k ? " %d,%d,%d,%d" : "%d,%d,%d,%d", card[k].x0, card[k].y0, card[k].x1, card[k].y1);
	printf("\n");
}

/* edge: the G-ball's dot at the ends of its range, as a dirty frame over a frame of the same layout, and the frame
 * after it back to the look: each held to a whole draw ("frames N differ D"). */
static void cmd_edge(void)
{
	static const int axs[] = { -600, -60, 0, 60, 600 }, ays[] = { -600, -550, -500, 0, 500, 550, 600 };
	cl_r2 *r = cl_r2_create(CL_R2_W, CL_R2_H, 0);
	cl_canvas c, fresh;
	long n = 0, differ = 0;
	unsigned a, b;
	int level, anim, look = look_of("live-later");

	if (!r) {
		printf("err create\n");
		return;
	}
	make(&c, CL_R2_W, CL_R2_H, CL_R2_W);
	make(&fresh, CL_R2_W, CL_R2_H, CL_R2_W);
	for (level = 2; level >= 0; level -= 2)
		for (a = 0; a < sizeof axs / sizeof axs[0]; a++)
			for (b = 0; b < sizeof ays / sizeof ays[0]; b++) {
				cl_view base, v;
				int step;

				cl_budget_look(look, &base, &anim);
				v = base;
				v.ax_cms2 = axs[a];
				v.ay_cms2 = ays[b];
				if (cl_r2_frame(r, &c, &base, 0, anim, level, NULL) < 0) {
					printf("err frame\n");
					return;
				}
				for (step = 0; step < 2; step++) {
					const cl_view *w = step ? &base : &v;

					if (cl_r2_frame(r, &c, w, 0, anim, level, NULL) < 0 ||
						cl_r2_draw(r, &fresh, w, 0, anim, level, 1, NULL) < 0) {
						printf("err frame\n");
						return;
					}
					differ += !same(&c, &fresh);
					n++;
				}
			}
	printf("frames %ld differ %ld\n", n, differ);
	free(c.pixels);
	free(fresh.pixels);
	cl_r2_destroy(r);
}

/* scriptframes: "drive:anim" of every frame of the script, in order. */
static void cmd_scriptframes(void)
{
	unsigned i;

	for (i = 0; i < cl_budget_frames(); i++) {
		cl_view v;
		uint64_t t;
		int anim;

		cl_budget_script(i, &v, &t, &anim);
		printf(i ? " %d:%d" : "%d:%d", (int)v.drive, anim);
	}
	printf("\n");
}

int main(void)
{
	static char line[4096];

	R = cl_r2_create(CL_R2_W, CL_R2_H, 0);
	if (!R) {
		printf("err create\n");
		return 1;
	}
	while (fgets(line, sizeof line, stdin)) {
		char *p = strtok(line, " \t\n");
		const char *cmd;

		ntok = at = 0;
		while (p && ntok < MAXTOK) {
			tok[ntok++] = p;
			p = strtok(NULL, " \t\n");
		}
		if (!ntok)
			continue;
		cmd = tok[at++];
		if (!strcmp(cmd, "names")) {
			int i;

			for (i = 0; i < cl_budget_looks(); i++)
				printf(i ? " %s" : "%s", cl_budget_look_name(i));
			printf("\n");
		} else if (!strcmp(cmd, "render")) {
			cmd_render();
		} else if (!strcmp(cmd, "seq")) {
			cmd_seq();
		} else if (!strcmp(cmd, "levels")) {
			cmd_levels();
		} else if (!strcmp(cmd, "refuse")) {
			cmd_refuse();
		} else if (!strcmp(cmd, "budget")) {
			cmd_budget(0);
		} else if (!strcmp(cmd, "budget2")) {
			cmd_budget(1);
		} else if (!strcmp(cmd, "script")) {
			cmd_script();
		} else if (!strcmp(cmd, "sprites")) {
			cmd_sprites();
		} else if (!strcmp(cmd, "look")) {
			cmd_look();
		} else if (!strcmp(cmd, "speedscript")) {
			cmd_speed(1);
		} else if (!strcmp(cmd, "speedsweep")) {
			cmd_speed(0);
		} else if (!strcmp(cmd, "statics")) {
			cmd_statics();
		} else if (!strcmp(cmd, "livedump")) {
			cmd_livedump();
		} else if (!strcmp(cmd, "probe")) {
			cmd_probe();
		} else if (!strcmp(cmd, "extreme")) {
			cmd_extreme();
		} else if (!strcmp(cmd, "seqx")) {
			cmd_seqx();
		} else if (!strcmp(cmd, "hashseq")) {
			cmd_hashseq();
		} else if (!strcmp(cmd, "scripthash")) {
			cmd_scripthash();
		} else if (!strcmp(cmd, "failkey")) {
			cmd_failkey();
		} else if (!strcmp(cmd, "big")) {
			cmd_big();
		} else if (!strcmp(cmd, "vreg")) {
			cmd_vreg();
		} else if (!strcmp(cmd, "vcards")) {
			cmd_vcards();
		} else if (!strcmp(cmd, "edge")) {
			cmd_edge();
		} else if (!strcmp(cmd, "scriptframes")) {
			cmd_scriptframes();
		} else {
			printf("err command\n");
		}
		fflush(stdout);
	}
	cl_r2_destroy(R);
	return 0;
}
"""

# qnx-cluster's portable half behind a fake display: the frames it posts are written as PPMs to DIR (frame-NNNNNN.ppm)
# up to MAX, and the fake raises SIGTERM after STOP posts; the display is W x H with a padded stride.
#   app DIR MAX STOP W H ARGS...
APP_C = r"""
#define _POSIX_C_SOURCE 200809L
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "cl_app.h"

#define SENTINEL 0x5A5A5A5Au
#define PAD 8

static struct fake {
	cl_canvas c;
	const char *dir;
	long shown, max, stop;
} fake;

static int fk_frame(void *impl, cl_canvas *c)
{
	struct fake *f = impl;

	*c = f->c;
	return 0;
}

static int fk_show(void *impl)
{
	struct fake *f = impl;
	char path[4096];
	FILE *out;
	int r, x, y;

	for (y = 0; y < f->c.height; y++)
		for (x = f->c.width; x < f->c.stride; x++)
			if (f->c.pixels[(size_t)y * (size_t)f->c.stride + (size_t)x] != SENTINEL) {
				fprintf(stderr, "driver: a frame wrote the padding\n");
				return -1;
			}
	if (strcmp(f->dir, "-") != 0 && f->shown < f->max) {
		snprintf(path, sizeof path, "%s/frame-%06ld.ppm", f->dir, f->shown);
		out = fopen(path, "wb");
		if (!out)
			return -1;
		r = cl_ppm_write(out, &f->c);
		if (fclose(out) != 0 || r != 0)
			return -1;
	}
	if (f->shown == 0 && getenv("SIGINFO")) {
		struct sigaction o;

		if (sigaction(SIGUSR1, NULL, &o) == 0)
			fprintf(stderr, "fake: sigusr1 %s\n", o.sa_handler == SIG_IGN ? "ignored" :
				o.sa_handler == SIG_DFL ? "default" : "handled");
	}
	f->shown++;
	if (f->stop > 0 && f->shown == f->stop)
		raise(SIGTERM);
	return 0;
}

static int fk_open(cl_app_display *d, int route, int width, int height)
{
	struct fake *f = &fake;
	size_t i, n;

	(void)route;
	n = (size_t)(width + PAD) * (size_t)height;
	f->c.pixels = malloc(n * sizeof *f->c.pixels);
	if (!f->c.pixels)
		return -1;
	for (i = 0; i < n; i++)
		f->c.pixels[i] = SENTINEL;
	f->c.width = width;
	f->c.height = height;
	f->c.stride = width + PAD;
	d->width = width;
	d->height = height;
	d->frame = fk_frame;
	d->show = fk_show;
	d->impl = f;
	return 0;
}

/* The display's own size, taken when no --size is given. */
static int own_w, own_h;

/* The fake clock (FAKE_US=STEP): each read STEP us after the one before. */
static uint64_t fk_t, fk_step;
static long fk_reads;

static int fk_now(uint64_t *us)
{
	fk_t += fk_step;
	fk_reads++;
	*us = fk_t;
	return 0;
}

static int fk_open_own(cl_app_display *d, int route, int width, int height)
{
	return fk_open(d, route, width ? width : own_w, width ? height : own_h);
}

int main(int argc, char **argv)
{
	cl_app_platform p;
	int r;

	if (argc < 7 || strcmp(argv[1], "app") != 0)
		return 99;
	fake.dir = argv[2];
	fake.max = atol(argv[3]);
	fake.stop = atol(argv[4]);
	own_w = atoi(argv[5]);
	own_h = atoi(argv[6]);
	memset(&p, 0, sizeof p);
	p.open = fk_open_own;
	p.addr = 0x7F000001u;
	p.port = 0;
	p.period_ms = 40;
	p.r2 = getenv("NO_R2") ? NULL : &cl_app_r2_ops;
	if (getenv("FAKE_US")) {
		fk_step = (uint64_t)strtoull(getenv("FAKE_US"), NULL, 10);
		p.now_us = fk_now;
	}
	argv[6] = argv[0];
	r = cl_app_main(argc - 6, argv + 6, &p);
	if (getenv("FAKE_US"))
		fprintf(stderr, "fake: posts %ld reads %ld\n", fake.shown, fk_reads);
	return r;
}
"""


def _missing(what):
    value = os.environ.get(REQUIRE_ENV)
    if value == "1":
        pytest.fail("%s=1 and an input of the cluster v2 tests is missing: %s" % (REQUIRE_ENV, what), pytrace=False)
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


def build_driver(gcc, d, *opts, tree=CLUSTER):
    src = d / "driver.c"
    src.write_text(DRIVER_C, encoding="ascii")
    out = d / "driver"
    r = _compile([gcc, *CFLAGS, *STRICT, *opts, "-I", str(tree), "-o", str(out), str(src),
                  *(str(tree / n) for n in R2_SOURCES), str(tree / "cl_render.c"), str(tree / "cl_step.c"),
                  str(tree / "cl_feed.c"), "-Wl,--wrap=malloc,--wrap=calloc,--wrap=realloc", "-lm"])
    assert r.returncode == 0 and not r.stderr, r.stderr
    return str(out)


def build_app(gcc, d, *opts):
    src = d / "app.c"
    src.write_text(APP_C, encoding="ascii")
    out = d / "app"
    r = _compile([gcc, *CFLAGS, *STRICT, *opts, "-I", str(CLUSTER), "-o", str(out), str(src),
                  str(CLUSTER / "cl_app.c"), *(str(CLUSTER / n) for n in R2_SOURCES + SHOW_SOURCES),
                  *(str(CLUSTER / n) for n in ("cl_step.c", "cl_feed.c", "cl_render.c", "cl_link.c")), "-lm"])
    assert r.returncode == 0 and not r.stderr, r.stderr
    return str(out)


def _sanitizers_run(gcc, d):
    src, exe = d / "san-probe.c", d / "san-probe"
    src.write_text("#include <stdlib.h>\n\nint main(void)\n{\n\tchar *p = malloc(4);\n\n\tif (!p)\n\t\treturn 1;\n"
                   "\tp[0] = 0;\n\tfree(p);\n\treturn 0;\n}\n", encoding="ascii")
    if _compile([gcc, *CFLAGS, *SAN, "-o", str(exe), str(src)]).returncode != 0:
        return False
    r = subprocess.run([str(exe)], capture_output=True, text=True, timeout=60)
    return r.returncode == 0 and not r.stderr


@pytest.fixture(scope="module")
def driver(tmp_path_factory):
    return build_driver(_gcc(), tmp_path_factory.mktemp("clr2"), "-O2")


@pytest.fixture(scope="module")
def san_driver(tmp_path_factory):
    gcc = _gcc()
    d = tmp_path_factory.mktemp("clr2-san")
    if not _sanitizers_run(gcc, d):
        pytest.skip("gcc here does not link and run -fsanitize=address,undefined")
    return build_driver(gcc, d, *SAN)


@pytest.fixture(scope="module")
def app(tmp_path_factory):
    return build_app(_gcc(), tmp_path_factory.mktemp("clr2-app"), "-O2")


def run(drv, lines, timeout=1200):
    r = subprocess.run([drv], input="".join(ln + "\n" for ln in lines), capture_output=True, text=True,
                       timeout=timeout)
    assert r.returncode == 0 and not r.stderr, (r.returncode, r.stderr[-2000:])
    out = r.stdout.split("\n")
    assert out[-1] == "" and len(out) == len(lines) + 1, r.stdout[-500:]
    return out[:-1]


def _words(*xs):
    return " ".join(str(x) for x in xs)


def render(drv, out, look, t=0, anim=-1, level=2, stride=FULL[0], kv=()):
    assert run(drv, [_words("render", out, look, t, anim, level, stride, *kv)]) == ["ok"]
    return Path(out).read_bytes() if out != "-" else b""


def manifest():
    out = {}
    for ln in MANIFEST.read_text(encoding="ascii").split("\n")[:-1]:
        digest, name = ln.split("  ")
        out[name[:-len(FULL_SUFFIX)]] = digest
    return out


def datagram(**slots):
    return cf.encode(1, 0, **slots)


# ============================================================ the goldens

def test_the_looks_are_cl_budget_c_s_table_in_its_order(driver):
    assert run(driver, ["names"]) == [" ".join(LOOKS)]


@pytest.mark.parametrize("name", NAMES)
def test_each_golden_draws_its_manifest_line(driver, tmp_path, name):
    _n, look, t, anim, level, kv = next(g for g in GOLDENS if g[0] == name)
    got = hashlib.sha256(render(driver, str(tmp_path / (name + FULL_SUFFIX)), look, t, anim, level, kv=kv)).hexdigest()
    assert got == manifest()[name], "the new render is in %s" % tmp_path


def test_the_manifest_names_each_golden_once_in_sha256sum_form_in_order():
    lines = MANIFEST.read_text(encoding="ascii").split("\n")
    assert lines[-1] == ""
    got = [re.fullmatch(r"([0-9a-f]{64})  ([a-z0-9-]+)-1920x1080\.ppm", ln) for ln in lines[:-1]]
    assert all(got), lines
    assert [m.group(2) for m in got] == list(NAMES)
    assert sorted(p.name for p in RENDER2.iterdir()) == [MANIFEST.name], "the manifest alone: no PPM is committed"


def test_the_goldens_differ_where_the_looks_differ_and_level_0_is_the_qm_missing_look():
    m = manifest()
    assert m["live-later-l0"] == m["qm-missing"], "level 0 draws the QM-missing look by design"
    del m["live-later-l0"]
    assert len(set(m.values())) == len(m), "no two other goldens alike"


# ============================================================ the key property: dirty frames equal whole ones

@pytest.mark.parametrize("bufs", [1, 2])
def test_every_dirty_rectangle_frame_equals_a_whole_draw_of_the_same_state(driver, bufs):
    """Over the budget check's script, every 7th frame (so the blink's two phases, each look's entry and the animation's
    every step fall at different frames), at each level, into one canvas or two that alternate."""
    out = run(driver, [_words("seq", bufs, 1500, 7)])[0]
    m = re.fullmatch(r"frames (\d+) whole (\d+) dirty (\d+) differ (\d+) padding (\d+)", out)
    assert m, out
    frames, whole, dirty, differ, pad = map(int, m.groups())
    assert frames == 3 * len(range(0, 1500, 7))
    assert differ == 0 and pad == 0, out
    assert dirty > frames // 2, "most frames are drawn by their dirty rectangles: " + out
    assert whole >= bufs, out


def test_the_dirty_property_holds_under_the_sanitizers(san_driver):
    out = run(san_driver, [_words("seq", 2, 1500, 41)])[0]
    assert re.fullmatch(r"frames \d+ whole \d+ dirty \d+ differ 0 padding 0", out), out


def test_every_frame_of_the_script_is_what_a_build_with_one_rectangle_for_the_layouts_draws(driver, tmp_path):
    """The layouts' rectangles are what a dirty frame draws inside. A copy of the renderer whose layouts are one
    rectangle, the design box, draws every part over all of it: the real renderer's canvas after each frame of the
    script (every one, at levels 2, 1 and 0) and after each view of the range edges is the same, so no rectangle
    cuts a part (the gear's number past the PRND rectangle would be one)."""
    gcc = _gcc()
    tree = tmp_path / "cluster"
    tree.mkdir()
    for f in CLUSTER.iterdir():
        if f.suffix in (".c", ".h"):
            shutil.copy(f, tree / f.name)
    (tmp_path / "score").mkdir()
    for name in ("cl_load.h", "cl_score.h"):       # cl_app.h includes the loader's header beside its directory
        shutil.copy(REPO / "sdv" / "score" / name, tmp_path / "score" / name)
    text = (tree / "cl_r2.c").read_text(encoding="ascii")
    old = "\t\trects = layout ? rects_a : rects_m;\n\t\tn = layout ? N_RECTS_A : N_RECTS_M;\n"
    assert text.count(old) == 1 and text.count('#include "cl_r2_layout.h"\n') == 1
    text = text.replace(old, "\t\trects = fullbox;\n\t\tn = 1;\n")
    text = text.replace('#include "cl_r2_layout.h"\n', '#include "cl_r2_layout.h"\n\n'
                        "static const cl_r2_rect fullbox[1] = { { 0, 0, CL_R2_W, CL_R2_H } };\n")
    (tree / "cl_r2.c").write_text(text, encoding="ascii", newline="\n")
    full = build_driver(gcc, tmp_path, "-O2", "-Wno-unused-const-variable", tree=tree)
    lines = [_words("hashseq", WINDOW_MS // PERIOD_MS), "seqx"]
    with ThreadPoolExecutor(max_workers=2) as pool:
        got_full = pool.submit(run, full, lines)
        got_real = pool.submit(run, driver, lines)
        full_out, real_out = got_full.result(), got_real.result()
    assert re.fullmatch(r"frames 4500 hash [0-9a-f]{16}", real_out[0]), real_out[0]
    assert real_out == full_out, (real_out, full_out)


# ============================================================ canvases, levels and the view

def test_a_whole_draw_writes_every_visible_pixel_and_no_padding(driver):
    for look in ("live-later", "no-data", "autopilot"):
        assert run(driver, [_words("render", "-", look, 0, -1, 2, FULL[0] + 13)]) == ["ok"]


def test_the_canvas_refusals_are_v1_s_at_the_v2_design_size_and_another_size_than_the_renderer_s(driver):
    out = run(driver, ["refuse"])[0].split()
    got = {out[i]: (out[i + 1], out[i + 2]) for i in range(0, len(out) - 4, 3)}
    for case in ("null-canvas", "null-pixels"):
        assert got[case][0] == "-1", case
    for case in ("null-view", "level-3", "anim-1001", "null-r2", "size-1919x1080-1919", "size-1920x1079-1920",
                 "size-16385x1080-16385", "size-1920x16385-1920", "size-1920x1080-1919", "size-2560x1440-2560"):
        assert got[case] == ("-1", "untouched"), (case, got[case])
    assert out[-4:] == ["create-1919", "refused", "create-1080", "refused"]


@pytest.mark.parametrize("look", ["live-later", "hazard", "values-missing", "no-data", "takeover-1", "autopilot"])
def test_the_safety_layer_is_the_same_at_every_detail_level(driver, look):
    out = run(driver, [_words("levels", look, 0, -1)])[0]
    assert out == "outside 0 cards 0", out


def test_the_levels_differ_inside_the_qm_area_where_the_scene_has_detail(driver, tmp_path):
    a = render(driver, str(tmp_path / "l2.ppm"), "live-later", level=2)
    b = render(driver, str(tmp_path / "l1.ppm"), "live-later", level=1)
    c = render(driver, str(tmp_path / "l0.ppm"), "live-later", level=0)
    assert a != b and b != c and a != c


def test_the_hazard_blinks_at_1_5_hz_from_t_0_and_t_selects_nothing_else_there(driver, tmp_path):
    lit = render(driver, str(tmp_path / "a.ppm"), "hazard", 0)
    dark = render(driver, str(tmp_path / "b.ppm"), "hazard", 500)
    assert lit != dark
    assert render(driver, str(tmp_path / "c.ppm"), "hazard", 2000) == lit, "one cycle is 2000/3 ms: 2000 ms is lit"
    assert render(driver, str(tmp_path / "d.ppm"), "hazard", 1166) == dark
    for t_ms, want in ((333, lit), (334, dark), (666, dark), (667, lit), (1000, dark), (1334, lit)):
        assert render(driver, str(tmp_path / "g.ppm"), "hazard", t_ms) == want, "the phase edge at t_ms %d" % t_ms
    for look in ("live-later", "backup-source", "autopilot"):
        assert render(driver, str(tmp_path / "e.ppm"), look, 0) == render(driver, str(tmp_path / "f.ppm"), look, 500)


def test_tier_3_s_spinner_stands_in_one_of_8_places_for_125_ms_each(driver):
    at = [h for h, _m in vregs(driver, *(vline("no-data", t=t) for t in (*range(0, 1000, 125), 124, 999, 1000, 8 * 10**9)))]
    assert len(set(at[:8])) == 8
    assert at[8] == at[0] and at[9] == at[7] and at[10] == at[11] == at[0]


def test_a_frame_that_fails_leaves_its_canvas_unseen_so_the_next_frame_is_whole(driver):
    assert run(driver, ["failkey"]) == ["first -1 second 1 rects 1 whole 1 same 1"]


@pytest.mark.parametrize("look", ["live-later", "autopilot"])
def test_a_canvas_larger_than_the_design_box_is_painted_whole_with_the_box_centred(driver, look):
    """2001 x 1203 with a padded stride: every pixel written, none of the padding, the design box (40, 61) the
    design-size render, the border the background; a dirty frame's rectangles are the layout's moved by the box's
    offset and its pixels equal a whole draw."""
    out = run(driver, [_words("big", look)])[0]
    m = re.fullmatch(r"unwritten 0 padding 1 box 0 border 0 rects (\d+) shifted 1 dirty-is-whole 1", out)
    assert m and int(m.group(1)) > 1, out


# ============================================================ the budget check on a fake clock

def _budget(driver, levels, frames, slow=-1, exact=-1, miss=-1, failclk=-1, failshow=-1, clkback=-1, nhash=0):
    return run(driver, [_words("budget", levels, frames, slow, exact, miss, failclk, failshow, clkback, nhash)])[0]


def test_the_budget_check_prints_one_verdict_line_a_level_and_nothing_else(driver):
    assert _budget(driver, "2", 100) == "CLB L2 PASS | ret 0"
    assert _budget(driver, "all", 30) == "CLB L2 PASS | CLB L1 PASS | CLB L0 PASS | ret 0"
    assert _budget(driver, "0", 30) == "CLB L0 PASS | ret 0"


def test_one_overrun_in_100_passes_and_two_fail(driver):
    assert _budget(driver, "1", 100, slow=50) == "CLB L1 PASS | ret 0"
    assert run(driver, [_words("budget2", "1", 100, 10, 60)])[0] == "CLB L1 FAIL | ret 0"
    assert run(driver, [_words("budget2", "1", 200, 10, 60)])[0] == "CLB L1 PASS | ret 0", "2 in 200"
    assert run(driver, [_words("budget2", "1", 199, 10, 60)])[0] == "CLB L1 FAIL | ret 0", "2 in 199"


def test_a_frame_of_exactly_the_period_is_no_overrun(driver):
    assert run(driver, [_words("budget2", "2", 100, 10, -1)])[0] == "CLB L2 PASS | ret 0"
    assert _budget(driver, "2", 100, slow=10, exact=20) == "CLB L2 PASS | ret 0"


def test_a_frame_without_the_safety_layer_fails_its_level_and_only_its_level(driver):
    assert _budget(driver, "2", 100, miss=99) == "CLB L2 FAIL | ret 0"
    assert _budget(driver, "all", 30, miss=40) == "CLB L2 PASS | CLB L1 FAIL | CLB L0 PASS | ret 0"


def test_a_clock_that_fails_is_an_error_and_prints_nothing_for_its_level(driver):
    assert _budget(driver, "2", 100, failclk=0) == "ret -1"
    assert _budget(driver, "all", 30, failclk=70) == "CLB L2 PASS | ret -1"


def test_a_post_that_fails_is_an_error_and_prints_nothing_for_its_level(driver):
    assert _budget(driver, "2", 100, failshow=0) == "ret -1"
    assert _budget(driver, "all", 30, failshow=35) == "CLB L2 PASS | ret -1", "post 35 is level 1's sixth"
    assert _budget(driver, "all", 30, failshow=89) == "CLB L2 PASS | CLB L1 PASS | ret -1", "the last post"


def test_a_clock_that_goes_back_is_an_error_not_an_overrun(driver):
    assert _budget(driver, "2", 100, clkback=50) == "ret -1", "one in 100 frames would pass as an overrun"
    assert _budget(driver, "all", 30, clkback=40) == "CLB L2 PASS | ret -1"


@pytest.mark.parametrize("level", [2, 1, 0])
def test_the_budget_check_draws_the_script_s_own_frames_in_order(driver, level):
    """Its canvas, hashed at each post, is the whole draw of the script's frame i: not one frame again, not a frame
    out of its order (frame 0 is drawn whole and frames 1 and 2 by dirty rectangles over it)."""
    want = run(driver, [_words("scripthash", level, 3)])[0].split()
    out = _budget(driver, str(level), 3, nhash=3)
    assert out.split(" | ")[-1].split() == ["ret", "0"] + want, out
    assert out.startswith("CLB L%d PASS" % level) and len(set(want)) == 3, (out, want)


def test_the_check_reads_the_clock_around_each_frame_and_nowhere_else(driver):
    """The fake fails a canvas or a post asked for outside its frame's two clock reads: the check's loop has the
    first read, the frame, the post and the second read in that order, for every level."""
    assert _budget(driver, "all", 30) == "CLB L2 PASS | CLB L1 PASS | CLB L0 PASS | ret 0"


def test_a_level_argument_other_than_0_1_2_or_all_is_refused(driver):
    for bad in ("3", "-1", "l2", "ALL", "2x"):
        assert _budget(driver, bad, 30) == "ret -2", bad


def test_the_script_covers_every_look_both_hazard_phases_and_an_autopilot_animation_over_the_window(driver):
    out = run(driver, ["script"])[0]
    m = re.fullmatch(r"window (\d+) frames (\d+) looks ([a-z0-9 -]+) lit (\d+) dark (\d+) anim (\d+)", out)
    assert m, out
    assert int(m.group(1)) == WINDOW_MS and int(m.group(2)) == WINDOW_MS // PERIOD_MS
    assert m.group(3).split() == list(LOOKS)
    assert int(m.group(4)) > 0 and int(m.group(5)) > 0 and int(m.group(6)) > 0


def test_the_budget_constants_are_the_design_values():
    h = (CLUSTER / "cl_budget.h").read_text(encoding="ascii")
    assert re.search(r"^#define CL_BUDGET_PERIOD_MS %d\b" % PERIOD_MS, h, re.M)
    assert re.search(r"^#define CL_BUDGET_WINDOW_MS %d\b" % WINDOW_MS, h, re.M)
    assert re.search(r"^#define CL_BUDGET_OVERRUNS_PER_100 1\b", h, re.M)
    assert re.search(r"^#define CL_APP_PERIOD_MS %d\b" % PERIOD_MS, (CLUSTER / "cl_app.h").read_text(encoding="ascii"),
                     re.M)


def test_no_frame_of_the_script_draws_the_static_layer_again_or_allocates(driver):
    """The static layer is drawn once per layout at cl_r2_create; a frame between the layouts is made from the two. What
    the renderer needs it has from cl_r2_create: no frame at any level asks for memory."""
    assert run(driver, ["statics"]) == ["static 0 created 2 allocations 0"]


def test_a_live_dump_is_the_dump_and_draws_no_static_layer_again(driver):
    """By a renderer that draws swapped too. A dump that drew the static layers again would hold the live loop, and so
    the heartbeat, for as long as a start takes; another size than the renderer's is refused."""
    assert run(driver, ["livedump"]) == ["0 1 0 -1 0 1 0 -1"]


@pytest.mark.parametrize("look", ["live-later", "hazard", "takeover-2", "no-data"])
def test_glows_are_drawn_from_sprites_and_the_sprites_change_no_pixel(driver, look):
    out = run(driver, [_words("sprites", look)])[0]
    m = re.fullmatch(r"sprites (\d+) same (\d)", out)
    assert m and int(m.group(1)) > 0 and m.group(2) == "1", out


# ============================================================ the settled look's states

def _rgb(px):
    v = int(px.split()[1], 16)
    return v >> 16 & 255, v >> 8 & 255, v & 255


def _probe(driver, look, t=0, x=8, y=560, level=2):
    return _rgb(run(driver, [_words("probe", look, t, -1, level, x, y)])[0])


def test_the_looks_own_layouts_and_drive_states(driver):
    got = run(driver, [_words("look", n) for n in ("live-later", "autopilot", "takeover-1", "takeover-2")])
    assert got == ["anim 0 drive 0", "anim 1000 drive 1", "anim 300 drive 2", "anim 0 drive 3"], got


def test_the_screen_edges_carry_the_states_that_own_them(driver):
    """Tier 3 and takeover 2 a steady red edge, takeover 1 amber, the hazard an amber pulse in step with its blink."""
    calm = _probe(driver, "live-later")
    for look, t in (("no-data", 0), ("no-data", 500), ("takeover-2", 0)):
        r, g, b = _probe(driver, look, t)
        assert r > 80 and g < 60 and b < 60 and r > 3 * g, (look, t, (r, g, b))
        assert all(_probe(driver, look, t, x, y)[0] > 80 for x, y in ((960, 8), (1911, 560), (960, 1071))), (look, t)
    for look, t in (("takeover-1", 0), ("hazard", 0)):
        r, g, b = _probe(driver, look, t)
        assert r > 100 and 30 < g < 110 and b < 30, (look, t, (r, g, b))
    assert _probe(driver, "hazard", 500) == calm, "dark with the blink"


SPEED_HANDOVER = 500                # cl_r2_layout.h's R2_SPEED_HANDOVER: the dial's digits below it, the strip's from
SPEED_CONTRAST_MIN = 150            # the least luminance difference (of 255) two speeds' digits have: a design value


def _speed_in_one_place(out):
    """Holds each frame of a speedscript or speedsweep line to the rule; returns the frames' (drive, anim_q)."""
    frames = []
    for word in out.split():
        drive, anim, *rest = map(int, word.split(":"))
        dial, strip = rest[:4], rest[4:]
        on, off = (dial, strip) if anim < SPEED_HANDOVER else (strip, dial)
        seen, digits, dash, _same = on
        assert seen >= SPEED_CONTRAST_MIN, "two speeds are told apart: " + word
        assert digits > 0 and dash > 0, "the digits' and the em dash's own colours, not a blend of them: " + word
        assert off[0] == 0 and off[3] == 1, "neither digits nor em dash in the other place: " + word
        frames.append((drive, anim))
    return frames


def test_the_speed_is_at_full_strength_in_one_place_in_every_frame_between_the_layouts(driver):
    """Every frame of the script's two animations, manual to autopilot and takeover 1's return."""
    frames = _speed_in_one_place(run(driver, ["speedscript"])[0])
    there = [a for d, a in frames if d == 1]
    back = [a for d, a in frames if d == 2]
    assert len(frames) == len(there) + len(back) == 48
    assert there == sorted(there) and back == sorted(back, reverse=True), "both directions"
    for way in (there, back):
        assert min(way) < SPEED_HANDOVER <= max(way)


@pytest.mark.parametrize("look, level", [("autopilot", 2), ("takeover-1", 1), ("live-later", 0)])
def test_the_speed_moves_from_the_dial_to_the_strip_at_the_hand_over_and_never_leaves_both(driver, look, level):
    """anim_q 0 to 1000 by 25, and 1, 499, 501 and 999: autopilot's way, takeover 1's, and manual's."""
    frames = _speed_in_one_place(run(driver, [_words("speedsweep", look, level)])[0])
    assert sorted(a for _d, a in frames) == sorted([*range(0, 1001, 25), 1, 499, 501, 999])
    layout = (CLUSTER / "cl_r2_layout.h").read_text(encoding="ascii")
    assert re.search(r"^#define R2_SPEED_HANDOVER %d\b" % SPEED_HANDOVER, layout, re.M)


def test_the_settled_texts_are_drawn_by_the_renderer():
    code = (CLUSTER / "cl_r2.c").read_text(encoding="ascii")
    for text in ("Vehicle data connection lost", "Reduce speed and stop safely", "Reconnecting...", "NO DATA",
                 "CL-E01 USING BACKUP", "CL-E05 SOURCES DISAGREE", "CL-E02 REJECTED, USING BACKUP",
                 "CL-E03 ASSISTANCE UNKNOWN", "CL-E03 VALUES MISSING", "BACKUP", "REVERSE", "Take over driving",
                 "Driver assistance ends - hands on the wheel", "TAKE OVER NOW", "Hands on the wheel", "DRIVER ASSIST", "ASSIST ENDING"):
        assert '"%s"' % text in code, text


def test_no_text_names_an_autopilot_or_promises_what_the_vehicle_does():
    """UN R171, introduction 16 (no misleading term), 5.5.4.1.2 (no confusion) and 5.5.4.1.5 (the driver's tasks): the texts say
    what the driver does. The cluster knows of no stop the vehicle makes."""
    files = [(CLUSTER / n).read_text(encoding="ascii") for n in ("cl_r2.c", "cl_r2_static.c", "cl_render.c")]
    code = re.sub(r"/\*.*?\*/", "", "".join(files), flags=re.S)
    texts = [t for t in re.findall(r'"((?:[^"\\]|\\.)*)"', code) if " " in t or t.isupper()]
    assert "TAKE OVER NOW" in texts
    for t in texts:
        assert not re.search(r"auto.?pilot|self.?driv|autonom|hands.?(off|free)|will (slow|stop|brake|steer)", t, re.I), t


def test_the_assistance_tag_shows_the_hands_on_the_wheel(driver, tmp_path):
    """UN R171, 5.5.4.1.5: the driver's hands belong on the wheel while the system assists, so no picture lifts them off."""
    px = _frame(driver, "autopilot", tmp_path / "f.ppm")
    cx, cy, rad = _define("TAG_X0", CLUSTER / "cl_r2.c") + 38, _define("TT_Y") + 5, 12
    auto = _colour("C_AUTO")

    def near(p):
        return all(abs(a - b) < 40 for a, b in zip(p, auto))
    for side in (-1, 1):
        assert near(px(cx + side * rad * 13 // 16, cy - rad * 15 // 32)), "a hand on the rim"
        assert not any(near(px(cx + side * 15 + dx, cy - 14 + dy)) for dx in (-1, 0, 1) for dy in (-2, 0, 2)), "none beside it"


def test_extreme_view_values_draw_with_no_undefined_behaviour(san_driver):
    """cl_view's numbers carry no range on the wire's side: each is clamped where it is drawn (cl_r2.h's ranges)."""
    assert run(san_driver, ["extreme"]) == ["ok %d" % (6 * 25 * 4)]


def test_dirty_frames_equal_whole_ones_at_the_drawn_ranges_edges(driver):
    """A whole frame draws every part once over the design box; a dirty one only inside the layout's rectangles: the
    two agree only when nothing per frame is drawn outside them (two-digit gears, the G-ball's corners, the ends)."""
    out = run(driver, ["seqx"])[0]
    assert re.fullmatch(r"frames %d differ 0 hash [0-9a-f]{16}" % (2 * 6 * 5 * 6 * 3), out), out


def test_dirty_frames_equal_whole_ones_where_the_g_ball_s_dot_and_its_glow_reach_the_rectangle_s_edge(driver):
    """ax of -600..600 and ay of -600, -550, -500, 0 ... 600 (the square-root scale puts the dot past the ring at
    ay -600 and -500 with ax 0 and -60): the dot's glow reaches x 1780 and 1781, which a rectangle ending at 1780
    cuts. Each is drawn as a dirty frame over the look's frame, and the look's frame back over it."""
    assert run(driver, ["edge"]) == ["frames %d differ 0" % (2 * 5 * 7 * 2)]


def test_the_headers_and_the_readme_state_what_the_verdict_and_the_frames_rest_on():
    def comment(name):
        return " ".join(re.sub(r"\n\s*\* ?", " ", (CLUSTER / name).read_text(encoding="ascii")).split())

    budget = comment("cl_budget.h")
    assert "the renderer's statement that it drew the safety layer, not a check of pixels" in budget
    assert "Every level draws the QM layer in every frame it draws one in" in budget
    assert "The levels differ in detail only" in budget and "half rate" in budget and "not built by decision" in budget
    assert "Each post is of the whole buffer" in budget and "it changes how the window is posted" in budget
    assert "can only make the check harder" in budget
    levels = comment("cl_r2.h")
    assert "The levels differ in detail only: none draws the QM layer at a lower rate" in levels
    app_h = comment("cl_app.h")
    assert "Not checked on the board" in app_h and "a posted buffer's pixels" in app_h
    words = _section((CLUSTER / "README.md").read_text(encoding="utf-8"), "The renderer v2")
    for need in ("a prototype of the settled look", "Not checked on the board", "a posted buffer's pixels",
                 "not a check of pixels", "cluster_sim.c takes no `--renderer`", "half rate",
                 "The levels differ in detail only", "it would change how the window is posted",
                 "can only make the check harder", "the NO DATA card's spinner (8 steps a second)",
                 "at full strength in exactly one place"):
        assert need in words, need


# ============================================================ the view's gates, the gear, the cards and the script

BOX = (0, 0, FULL[0], FULL[1])
GAUGE = (88, 358, 574, 884)         # cl_r2.c's rectangle for the gauge and its set readout (manual layout)


def _define(name, path=None):
    m = re.search(r"^#define %s (\d+)\b" % name, (path or CLUSTER / "cl_r2_layout.h").read_text(encoding="ascii"), re.M)
    assert m, name
    return int(m.group(1))


def vline(look, region=BOX, t=0, anim=-1, level=2, **kv):
    """One vreg line: the look's view with the keyword fields set (the driver's KEY=VALUE tokens), drawn whole."""
    return _words("vreg", *region, look, t, anim, level, *("%s=%s" % i for i in kv.items()))


def vregs(drv, *lines):
    """The (hash, drawn mask) of each vreg line."""
    return [(h, int(m)) for h, m in (ln.split() for ln in run(drv, list(lines)))]


def test_a_reverse_gear_is_drawn_at_r_in_the_manual_column_and_as_r_in_the_autopilot_strip(driver):
    """Gear -1 lights the R box (and no other) of the PRND column, as 0 lights N and 3 lights D; at anim_q 1000 the
    strip's letter for -1 is neither the one for 0 nor the one for 3, nor the em dash."""
    gx, gy0, step, strip_x = (_define(n) for n in ("GEAR_X", "GEAR_Y0", "GEAR_STEP", "STRIP_R_X"))
    lit = {-1: 1, 0: 2, 3: 3}                     # the PRND box each gear lights: P 0, R 1, N 2, D 3
    kv = {None: {"vclr": "GEAR"}, -1: {"gear": -1}, 0: {"gear": 0}, 3: {"gear": 3}}
    boxes = [(gx - 36, gy0 + step * s - 36, gx + 84, gy0 + step * s + 36) for s in range(4)]
    letter = (strip_x - 40, _define("SR_GEAR_Y") - 50, strip_x + 40, _define("SR_GEAR_Y") + 10)
    lines = [vline("live-later", region=b, **kv[g]) for g in kv for b in boxes] + \
            [vline("autopilot", region=letter, **kv[g]) for g in kv]
    got = [h for h, _m in vregs(driver, *lines)]
    col = {g: got[4 * i:4 * i + 4] for i, g in enumerate(kv)}
    for g, want in lit.items():
        assert [col[g][s] != col[None][s] for s in range(4)] == [s == want for s in range(4)], g
    strip = dict(zip(kv, got[16:]))
    assert len(set(strip.values())) == 4, "R, N, D and the em dash are four letters: %r" % strip


@pytest.mark.parametrize("source", [0, 1])
def test_no_value_chip_or_tag_is_drawn_while_the_source_is_not_live(driver, source):
    """Under BOOT (0) and NO DATA (1) the valid bits, the chips, the backup tags, the hazard and the drive state change
    nothing but the screen edges; under a live source the same fields do."""
    extra = {"speed_backup": 1, "gear_backup": 1, "chip": 5, "e03": "SPEED+AUTOPILOT", "hazard": 1, "reverse": 1,
             "source": source}
    whole, clock = vregs(driver, vline("live-later", **extra), vline("live-later", valid="CLOCK", **extra))
    assert whole == clock, "the values the valid bits name are not drawn"
    live = dict(extra, source=2)
    assert len(set(vregs(driver, vline("live-later", **live), vline("live-later", valid="CLOCK", **live)))) == 2
    tag = (_define("TAG_X0", CLUSTER / "cl_r2.c"), 32, _define("TAG_X1", CLUSTER / "cl_r2.c"), 80)
    look = "boot" if source == 0 else "no-data"
    calm, to1, to2 = vregs(driver, *(vline(look, region=tag, drive=d) for d in (0, 2, 3)))
    assert to1 == calm and to2 == calm, "no takeover tag while the source is not live"
    shown, hidden = vregs(driver, vline("takeover-2", region=tag), vline("takeover-2", region=tag, drive=0))
    assert shown != hidden, "the tag is drawn while the source is live"


def test_the_qm_scene_is_drawn_only_under_the_primary_source(driver):
    """The tier-2 look has no QM scene whatever its qm byte says; the primary's does, and the mask says so."""
    backup1, backup0, prim1, prim0 = vregs(driver, vline("backup-source", qm=1), vline("backup-source", qm=0),
                                           vline("live-later", qm=1), vline("live-later", qm=0))
    assert backup1 == backup0 and backup1[1] == 1
    assert prim1[0] != prim0[0] and prim1[1] == 3 and prim0[1] == 1


@pytest.mark.parametrize("look, level, kv, mask", [
    ("live-later", 2, {}, 3), ("live-later", 1, {}, 3), ("live-later", 0, {}, 1), ("live-later", 2, {"qm": 0}, 1),
    ("backup-source", 2, {"qm": 1}, 1), ("no-data", 2, {}, 1), ("boot", 2, {}, 1), ("autopilot", 2, {}, 3)])
def test_the_drawn_mask_holds_the_qm_bit_only_where_a_qm_scene_was_drawn(driver, look, level, kv, mask):
    assert vregs(driver, vline(look, level=level, **kv))[0][1] == mask


def test_the_takeover_card_is_drawn_only_while_the_source_is_live(driver):
    """Under NO DATA (and BOOT) a takeover state does not cover the CL-E01 card: the picture is
    the one without it, and the card's rectangle is empty while the centre card's is not."""
    for look in ("no-data", "boot"):
        plain, to1, to2 = (h for h, _m in vregs(driver, *(vline(look, drive=d) for d in (0, 2, 3))))
        assert to1 == plain and to2 == plain, look
    got = run(driver, [_words("vcards", "no-data", -1, "drive=3"), _words("vcards", "takeover-2", -1),
                       _words("vcards", "takeover-1", -1, "source=3"), _words("vcards", "takeover-1", -1, "source=1")])
    rects = [[tuple(map(int, r.split(","))) for r in ln.split()] for ln in got]
    empty = (0, 0, 0, 0)
    assert rects[0][0] != empty and rects[0][1] == empty and rects[0][2] == empty, rects[0]
    assert rects[1][1] != empty and rects[2][1] != empty and rects[3][1] == empty


def test_the_alert_s_dark_half_takes_the_red_edges_and_nothing_else(driver):
    edge, inside = (0, 200, 40, 900), (700, 390, 1240, 610)
    lit, dark = vregs(driver, vline("takeover-2", region=edge), vline("takeover-2", region=edge, dark=1))
    assert lit != dark
    lit, dark = vregs(driver, vline("takeover-2", region=inside), vline("takeover-2", region=inside, dark=1))
    assert lit == dark
    for look in ("takeover-1", "no-data", "live-later"):
        a, b = vregs(driver, vline(look), vline(look, dark=1))
        assert a == b, look


def _chip_rect():
    return tuple(_define("CHIP_%s" % n, CLUSTER / "cl_r2.c") for n in ("X0", "Y0", "X1", "Y1"))


def test_the_cards_and_the_chips_each_have_their_own_text(driver):
    none, e02, e04 = (h for h, _m in vregs(driver, *(vline("live-later", card=c) for c in (0, 2, 3))))
    assert len({none, e02, e04}) == 3
    chips = [h for h, _m in vregs(driver, *(vline("live-later", region=_chip_rect(), chip=c) for c in range(7)))]
    assert len(set(chips[:6])) == 6 and chips[6] == chips[0], "five chips, and none for a number that is none"


def test_each_missing_field_has_its_own_mark_and_only_where_its_em_dash_is(driver):
    """In either layout and for every field: without its value an em dash, with the field in e03 another picture (the
    mark), each field's at its own place; a field that is there is not marked."""
    fields = ("SPEED", "SET", "GEAR", "AX", "AY", "STEER", "HAZARD", "ODO", "TRIP", "RANGE", "TEMP", "CLOCK")
    for look in ("live-later", "autopilot"):
        lines = [vline(look)]
        for f in fields:
            lines += [vline(look, vclr=f), vline(look, vclr=f, e03=f), vline(look, e03=f)]
        got = [h for h, _m in vregs(driver, *lines)]
        marked = set()
        for i, f in enumerate(fields):
            dash, mark, there = got[1 + 3 * i:4 + 3 * i]
            assert there == got[0], (look, f)
            if (look, f) != ("autopilot", "AY"):        # the strip has no number of it
                assert len({got[0], dash, mark}) == 3, (look, f)
                marked.add(mark)
        assert len(marked) == len(fields) - (look == "autopilot")


def test_each_backup_tag_is_its_own_value_s_in_both_layouts(driver):
    for look in ("live-later", "autopilot"):
        got = [h for h, _m in vregs(driver, vline(look), vline(look, speed_backup=1), vline(look, gear_backup=1),
                                    vline(look, speed_backup=1, gear_backup=1))]
        assert len(set(got)) == 4, look
    left = (0, 108, 640, 1020)
    plain, gear = vregs(driver, vline("live-later", region=left), vline("live-later", region=left, gear_backup=1))
    assert plain == gear


def test_reverse_has_its_tag_where_no_drive_tag_is_and_no_path_or_nav_card(driver):
    tag = (_define("TAG_X0", CLUSTER / "cl_r2.c"), 32, _define("TAG_X1", CLUSTER / "cl_r2.c"), 80)
    none, rev, to1, both = (h for h, _m in vregs(
        driver, vline("live-later", region=tag), vline("live-later", region=tag, reverse=1),
        vline("takeover-1", region=tag), vline("takeover-1", region=tag, reverse=1)))
    assert rev != none and both == to1
    nav = (800, 130, 1120, 210)                         # inside the navigation card, over the scene
    (card, _m), (away, _m2) = vregs(driver, vline("live-later", region=nav), vline("live-later", region=nav, reverse=1))
    assert card != away
    scene = (700, 400, 1300, 612)                       # the road before the car, where the path is
    ahead, reverse = vregs(driver, vline("live-later", region=scene), vline("live-later", region=scene, reverse=1))
    assert ahead[0] != reverse[0]


def _frame(driver, look, path, t=0, kv=()):
    """The pixels of `look` at t: a function of (x, y)."""
    render(driver, str(path), look, t, kv=kv)
    data = path.read_bytes()
    head = b"P6\n%d %d\n255\n" % FULL
    assert data.startswith(head)
    return lambda x, y: tuple(data[len(head) + 3 * (y * FULL[0] + x):][:3])


TELLTALES = ("TT_LEFT_X", "TT_BEAM_X", "TT_FOG_X", "TT_WARN_X", "TT_FAULT_X", "TT_AMBER_X", "TT_RIGHT_X")


def _light(px, x):
    """The brightest channel in a telltale's place."""
    y = _define("TT_Y")
    return max(max(px(i, j)) for i in range(x - 40, x + 41, 2) for j in range(y - 24, y + 25, 2))


def test_a_telltale_that_is_off_gives_no_light(driver, tmp_path):
    """UN R121, 5.3.5: no light but for the telltale's condition or in the bulb check; so no outline of one that is off."""
    for look, t in (("live-later", 0), ("autopilot", 0), ("hazard", 500)):
        px = _frame(driver, look, tmp_path / "f.ppm", t)
        for name in TELLTALES:
            assert _light(px, _define(name)) < 32, (look, name)
    px = _frame(driver, "hazard", tmp_path / "f.ppm", 0)
    lit = {name for name in TELLTALES if _light(px, _define(name)) >= 128}
    assert lit == {"TT_LEFT_X", "TT_WARN_X", "TT_RIGHT_X"}, "the hazard lights three"


def _runs(px, x, near):
    """How many separate runs of rows in column x of the telltale row are near the colour."""
    y = _define("TT_Y")
    on = [all(abs(a - b) < 40 for a, b in zip(px(x, j), near)) for j in range(y - 26, y + 27)]
    return sum(b and not a for a, b in zip([False] + on, on))


def _colour(name):
    return tuple(int(x, 16) for x in re.search(r"#define %s CL_RGB\(0x(..), 0x(..), 0x(..)\)" % name,
                                               (CLUSTER / "cl_r2_layout.h").read_text(encoding="utf-8")).groups())


def test_each_symbol_has_the_colour_and_the_form_of_un_r121_s_table_1(driver, tmp_path):
    """Items 3 (high beam: blue, the lamp and four or five level lines), 5 (direction: green), 6 (hazard: red, a triangle in
    a triangle) and 7 (front fog: green, three lines and a wavy one)."""
    (br, bg, bb), (gr, gg, gb), (rr, rg, rb) = (_colour(c) for c in ("C_BEAM", "C_GREEN", "C_RED"))
    assert bb > 200 and br < 90 and bg < 130 and gg > 200 and gr < 100 and rr > 200 and rg < 80 and rb < 80
    px = _frame(driver, "boot", tmp_path / "f.ppm")
    y, beam, fog, warn = (_define(n) for n in ("TT_Y", "TT_BEAM_X", "TT_FOG_X", "TT_WARN_X"))
    assert _runs(px, beam - 27, (br, bg, bb)) == 5, "five level lines"
    assert _runs(px, beam + 8, (br, bg, bb)) == 2 and px(beam + 8, y)[2] < 60, "the lamp, an outline"
    assert _runs(px, fog - 32, (gr, gg, gb)) == 3 and _runs(px, fog + 8, (gr, gg, gb)) == 2
    assert _runs(px, warn, (rr, rg, rb)) == 4, "two triangles: two tops, two bases"
    for x in (_define("TT_LEFT_X"), _define("TT_RIGHT_X")):
        assert px(x, y) == (gr, gg, gb)


def test_a_hazard_that_is_not_known_is_not_the_dark_triangle(driver):
    x = _define("TT_WARN_X")
    place = (x - 30, 20, x + 30, 92)
    off, dark, unknown = (h for h, _m in vregs(
        driver, vline("hazard", region=place, hazard=0), vline("hazard", region=place, t=500),
        vline("hazard", region=place, vclr="HAZARD")))
    assert off == dark != unknown


def test_the_needle_the_lit_arc_and_the_strip_s_bar_follow_the_needle_and_the_digits_the_speed(driver):
    hub, bar = (250, 555, 410, 655), (20, 410, 50, 730)
    a, b, c = (h for h, _m in vregs(driver, vline("live-later", region=hub), vline("live-later", region=hub, needle=2400),
                                    vline("live-later", region=hub, speed=2400)))
    assert a == b != c
    for look, region in (("live-later", (96, 370, 250, 555)), ("autopilot", bar)):
        a, b = (h for h, _m in vregs(driver, vline(look, region=region, speed=900), vline(look, region=region, speed=900, needle=300)))
        assert a != b, look
    over, most = vregs(driver, vline("live-later", speed=40000), vline("live-later", speed=3000))
    assert over == most


def test_the_digits_the_needle_and_the_bar_are_never_drawn_below_the_speed(driver):
    """UN R39, 5.4: a tenth above a whole km/h shows the next whole one, on the dial and on the strip, and a needle a tenth
    above a place of the scale is not drawn at that place."""
    for look, digits in (("live-later", (250, 555, 410, 655)), ("autopilot", BOX)):
        at, up, top = (h for h, _m in vregs(driver, *(vline(look, region=digits, speed=s, needle=900) for s in (900, 901, 910))))
        assert at != up == top, look
    place, above = (h for h, _m in vregs(driver, *(vline("live-later", needle=n) for n in (900, 901))))
    assert place != above


def test_the_autopilot_strip_has_the_set_speed_s_white_tick_and_the_acceleration_s_dot_in_its_ring(driver):
    bar = (20, 410, 50, 730)
    ball = (1790, 550, 1870, 630)
    low, high, none = (h for h, _m in vregs(driver, vline("autopilot", region=bar, set=300), vline("autopilot", region=bar, set=900),
                                            vline("autopilot", region=bar, vclr="SET")))
    assert len({low, high, none}) == 3
    moved, still, gone = (h for h, _m in vregs(
        driver, vline("autopilot", region=ball, ax=300, ay=0), vline("autopilot", region=ball, ax=0, ay=0),
        vline("autopilot", region=ball, vclr="AX+AY")))
    assert len({moved, still, gone}) == 3


def test_the_trail_is_drawn_and_a_gear_s_digit_is_its_size(driver):
    ball = (1440, 320, 1780, 640)
    trail, none = vregs(driver, vline("live-later", region=ball, trail=6), vline("live-later", region=ball, trail=0))
    assert trail != none
    x, y, step = _define("GEAR_X"), _define("GEAR_Y0"), _define("GEAR_STEP")
    back = (x + 36, y + step - 36, x + 84, y + step + 36)
    two, three = vregs(driver, vline("live-later", region=back, gear=-2), vline("live-later", region=back, gear=-3))
    assert two != three


def test_takeover_2_is_the_manual_layout_in_the_script_and_in_its_accent_and_takeover_1_s_return_ends_manual(driver):
    """The script's segments: the animation in (frames 840..864, drive autopilot), autopilot to 989, the return
    animation (990..1014: takeover 1 all through, anim_q 960 down to 0 by 40), takeover 1's manual layout (1015..1109),
    takeover 2 (1110..1229: always the manual layout, never animated) and nothing else with those drive states. The
    return's last frame is takeover 1 in the manual layout (the gauge as manual's, the tag the takeover's), and
    takeover 2 keeps manual's accent at every anim_q while takeover 1 fades it."""
    frames = [tuple(map(int, w.split(":"))) for w in run(driver, ["scriptframes"])[0].split()]
    assert len(frames) == WINDOW_MS // PERIOD_MS
    assert frames[840:865] == [(1, 40 * (j + 1)) for j in range(25)]
    assert all(f == (1, 1000) for f in frames[865:990])
    assert frames[990:1015] == [(2, 1000 - 40 * (j + 1)) for j in range(25)]
    assert all(f == (2, 0) for f in frames[1015:1110])
    assert all(f == (3, 0) for f in frames[1110:1230])
    assert [i for i, f in enumerate(frames) if f[0] == 3] == list(range(1110, 1230))
    assert [i for i, f in enumerate(frames) if f[0] == 2] == list(range(990, 1110))
    tag = (_define("TAG_X0", CLUSTER / "cl_r2.c"), 32, _define("TAG_X1", CLUSTER / "cl_r2.c"), 80)
    last_gauge, manual_gauge, last_tag, manual_tag = vregs(
        driver, vline("takeover-1", region=GAUGE, anim=0), vline("takeover-1", region=GAUGE, anim=0, drive=0),
        vline("takeover-1", region=tag, anim=0), vline("takeover-1", region=tag, anim=0, drive=0))
    assert last_gauge == manual_gauge and last_tag != manual_tag
    for anim in (300, 500):
        to2, manual, to1, auto = (h for h, _m in vregs(driver, *(vline("takeover-2", region=GAUGE, anim=anim, drive=d)
                                                                 for d in (3, 0, 2, 1))))
        assert to2 == manual, "takeover 2 keeps manual's accent at anim_q %d" % anim
        assert to1 != manual and auto != manual, "takeover 1 and autopilot fade it"


# ============================================================ qnx-cluster's portable half

def app_run(app, args, w=1920, h=1080, frames_dir="-", max_frames=0, stop=0, env=None, timeout=600):
    e = dict(os.environ)
    e.update(env or {})
    return subprocess.run([app, "app", frames_dir, str(max_frames), str(stop), str(w), str(h), *args],
                          capture_output=True, text=True, timeout=timeout, env=e)


def test_the_one_shot_dump_is_v1_s_unless_v2_is_asked_for(app, tmp_path):
    """v2's own picture of a datagram is held in test_sdv_cluster_show.py."""
    f = tmp_path / "s.bin"
    f.write_bytes(datagram(v=13.5, a_x=0.85, steer=6.5, gear=3, hazard=1))
    got = []
    for args in ((), ("--renderer", "v1"), ("--renderer", "v2")):
        out = tmp_path / "o.ppm"
        r = app_run(app, [*args, "--render-state", str(f), "--dump", str(out)])
        assert r.returncode == 0, r.stderr
        got.append(out.read_bytes())
    assert got[0] == got[1] != got[2] and got[2].startswith(b"P6\n1920 1080\n255\n")


def _boot(driver, tmp_path):
    """The bulb check with no clock: what a program that has just begun draws."""
    return render(driver, str(tmp_path / "want.ppm"), "boot", kv=("vclr=CLOCK",))


def test_renderer_v2_s_first_live_frames_are_the_bulb_check_dirty_ones_as_a_whole_draw(app, driver, tmp_path):
    """The first frame onto the fresh buffer is whole and the next three are drawn by their dirty rectangles over it."""
    frames = tmp_path / "frames"
    frames.mkdir()
    r = app_run(app, ["--renderer", "v2"], frames_dir=str(frames), max_frames=4, stop=4)
    assert r.returncode == 0, r.stderr
    shown = sorted(frames.iterdir())
    want = _boot(driver, tmp_path)
    assert len(shown) == 4 and all(p.read_bytes() == want for p in shown)


def test_renderer_v2_with_swap_rb_draws_its_pixels_swapped_once(app, driver, tmp_path):
    frames = tmp_path / "frames"
    frames.mkdir()
    r = app_run(app, ["--renderer", "v2", "--swap-rb"], frames_dir=str(frames), max_frames=2, stop=2)
    assert r.returncode == 0, r.stderr
    head = b"P6\n1920 1080\n255\n"
    body = bytearray(_boot(driver, tmp_path)[len(head):])
    body[0::3], body[2::3] = body[2::3], body[0::3]
    shown = sorted(frames.iterdir())
    assert len(shown) == 2 and all(p.read_bytes() == head + bytes(body) for p in shown)


def test_renderer_v2_is_refused_where_the_back_end_has_not_built_it_in(app):
    for args in (["--renderer", "v2"], ["--budget-check", "0"]):
        r = app_run(app, args, env={"NO_R2": "1"})
        assert r.returncode == 2 and r.stdout == "" and "not built in" in r.stderr, r.stderr


@pytest.mark.parametrize("args, why", [
    (["--renderer", "v3"], "--renderer"),
    (["--renderer", "v2", "--renderer", "v2"], "twice"),
    (["--renderer"], "needs a value"),
    (["--budget-check", "3"], "--budget-check"),
    (["--budget-check", "all", "--renderer", "v1"], "--budget-check"),
    (["--budget-check", "2", "--pattern"], "--budget-check"),
    (["--budget-check", "2", "--dump", "x.ppm"], "--budget-check"),
    (["--budget-check", "2", "--source", "link"], "--budget-check"),
    (["--budget-check", "2", "--render-state", "x.bin"], "--budget-check"),
    (["--budget-check", "2", "--bind", "x"], "--budget-check"),
    (["--budget-check", "2", "--peer", "x"], "--budget-check"),
    (["--budget-check", "2", "--link", "udp"], "--budget-check"),
    (["--renderer", "v2", "--pattern"], "--renderer v2"),
    (["--renderer", "v2", "--size", "1280x720"], "--size"),
])
def test_the_new_options_refuse_what_they_do_not_take(app, args, why):
    r = app_run(app, args)
    assert r.returncode == 2 and r.stdout == "" and why in r.stderr, (r.returncode, r.stdout, r.stderr)


@pytest.mark.parametrize("w, h", [(1280, 720), (1920, 1000), (1900, 1080)])
def test_v2_on_a_display_below_the_design_size_exits_1(app, w, h):
    r = app_run(app, ["--renderer", "v2"], w=w, h=h)
    assert r.returncode == 1 and "1920" in r.stderr, r.stderr


@pytest.mark.parametrize("step, verdict", [(1, "PASS"), (PERIOD_MS * 1000 + 1, "FAIL")])
def test_the_budget_check_prints_its_verdict_line_and_nothing_else_on_the_platform_s_clock(app, step, verdict):
    """On the fake platform's clock (two reads a frame, step us apart: a frame takes step us), never on this PC's own:
    a frame of 1 us passes, one of more than the period fails."""
    r = app_run(app, ["--budget-check", "0", "--size", "1920x1080"], env={"FAKE_US": str(step)}, timeout=900)
    assert r.returncode == 0, r.stderr
    assert r.stdout == "CLB L0 %s\n" % verdict, r.stdout
    assert r.stderr == "fake: posts 1500 reads 3000\n", r.stderr


@pytest.mark.parametrize("args, posts", [(["--budget-check", "2"], 1500), (["--budget-check", "all"], 4500)])
def test_the_budget_check_plays_the_whole_window_at_each_level_it_names(app, args, posts):
    """Two clock reads and one post a frame, 1500 frames (60 s at 40 ms) a level."""
    r = app_run(app, [*args, "--size", "1920x1080"], env={"FAKE_US": "1", "SIGINFO": "1"}, timeout=1800)
    assert r.returncode == 0, r.stderr
    assert r.stderr == "fake: sigusr1 ignored\nfake: posts %d reads %d\n" % (posts, 2 * posts), r.stderr
    assert r.stdout == ("CLB L2 PASS\n" if args[1] == "2" else "CLB L2 PASS\nCLB L1 PASS\nCLB L0 PASS\n"), r.stdout


def test_sigterm_ends_the_budget_check_by_its_default_action(app):
    """A stop in the middle of a level: the process dies by the signal, with no verdict line."""
    r = app_run(app, ["--budget-check", "all", "--size", "1920x1080"], stop=5, env={"FAKE_US": "1"})
    assert r.returncode == -signal.SIGTERM and r.stdout == "", (r.returncode, r.stdout, r.stderr)


# ============================================================ the glyph atlases

def test_cl_font_inter_h_is_what_clfont_writes_now_and_check_refuses_a_stale_one(tmp_path):
    run_ = [sys.executable, "-B", str(CLUSTER / "clfont.py")]
    out = tmp_path / "cl_font_inter.h"
    r = subprocess.run(run_ + ["write", str(out)], capture_output=True, text=True, timeout=900)
    assert r.returncode == 0, r.stderr
    assert out.read_bytes() == (CLUSTER / "cl_font_inter.h").read_bytes(), \
        "stale: rewrite it with `python3 -B sdv/cluster/clfont.py write sdv/cluster/cl_font_inter.h`"
    assert subprocess.run(run_ + ["check", str(out)], capture_output=True, timeout=900).returncode == 0
    text = out.read_text(encoding="ascii")
    m = re.search(r"static const uint8_t cl_fi_rle\[\d+\] = \{\n\t(\d+),", text)
    assert m
    out.write_text(text.replace(m.group(0), m.group(0).replace(m.group(1), str((int(m.group(1)) + 1) % 256)), 1),
                   encoding="ascii")
    assert subprocess.run(run_ + ["check", str(out)], capture_output=True, timeout=900).returncode == 1
    assert subprocess.run(run_ + ["nonsense"], capture_output=True, timeout=60).returncode == 2


def test_cl_car_ego_h_s_stamp_holds_and_check_refuses_an_edited_or_a_stale_one(tmp_path):
    for name in ("clcar.py", "clcar_draw.py"):
        (tmp_path / name).write_bytes((CLUSTER / name).read_bytes())
    out, whole = tmp_path / "cl_car_ego.h", (CLUSTER / "cl_car_ego.h").read_bytes()

    def check():
        return subprocess.run([sys.executable, "-B", str(tmp_path / "clcar.py"), "check", str(out)],
                              capture_output=True, timeout=60).returncode

    assert check() == 1, "no header"
    out.write_bytes(whole)
    assert check() == 0, "stale: rewrite it with `python3 -B sdv/cluster/clcar.py write sdv/cluster/cl_car_ego.h`"
    for old, new in ((b"0xFF", b"0xFE"), (b" * STAMP ", b" * STAMP 0"), (b" * STAMP ", b" * ")):
        assert old in whole
        out.write_bytes(whole.replace(old, new, 1))
        assert check() == 1, new
    out.write_bytes(whole)
    for name in ("clcar.py", "clcar_draw.py"):
        was = (tmp_path / name).read_bytes()
        (tmp_path / name).write_bytes(was + b"# one line more\n")
        assert check() == 1, name
        (tmp_path / name).write_bytes(was)
    assert check() == 0
    assert subprocess.run([sys.executable, "-B", str(CLUSTER / "clcar.py"), "nonsense"], capture_output=True,
                          timeout=60).returncode == 2


def test_the_car_is_drawn_for_the_cameras_the_renderer_has():
    """clcar.py draws the pictures beforehand: its cameras and the car's rear are cl_r2_layout.h's."""
    sys.dont_write_bytecode = True
    import clcar  # noqa: E402
    sys.dont_write_bytecode = _saved
    for (name, f, h, d, st, ct), k in zip(clcar.CAMERAS, "MA"):
        got = [_define("CAM_%s_%s" % (k, n)) for n in ("F", "H", "D", "ST", "CT")]
        assert got == [f, round(h * 1000), round(d * 1000), st, ct], name
        assert abs(st * st + ct * ct - 16384 * 16384) < 16384, name + ": a sine and a cosine"
    assert round(-clcar.REAR_Z * 1000) == _define("EGO_REAR_MM")


def test_the_outlines_name_their_source_and_licence_and_the_ofl_text_is_inter_s():
    head = (FONTS / "inter-outlines.txt").read_text(encoding="ascii").split("\n")[:12]
    words = " ".join(" ".join(head).split())
    for need in ("Inter 4.1", "SIL Open Font License 1.1", "OFL-Inter.txt", "Inter-4.1.zip",
                 "9883fdd4a49d4fb66bd8177ba6625ef9a64aa45899767dde3d36aa425756b11e"):
        assert need in words, need
    ofl = (FONTS / "OFL-Inter.txt").read_text(encoding="ascii")
    assert ofl.startswith("Copyright (c) 2016 The Inter Project Authors")
    assert "SIL OPEN FONT LICENSE Version 1.1 - 26 February 2007" in ofl
    assert "Reserved Font Name" in ofl, "the licence's own definition of the term"
    first = ofl.split("-----------------------------------------------------------", 1)[0]
    assert "with Reserved Font Name" not in first, "Inter declares none"


def test_the_atlas_holds_every_character_the_renderer_writes():
    """Every string literal drawn by cl_r2.c and cl_r2_static.c through a font, character by character."""
    sys.dont_write_bytecode = True
    import clfont  # noqa: E402
    sys.dont_write_bytecode = _saved
    sets = clfont.charsets()
    code = (CLUSTER / "cl_r2.c").read_text(encoding="ascii") + (CLUSTER / "cl_r2_static.c").read_text(encoding="ascii")
    for font, lit in re.findall(r"\btext\w*\(\s*[^,]+,\s*(F_\w+),[^;]*?\"((?:\\.|[^\"\\])*)\"", code):
        s = bytes(lit, "ascii").decode("unicode_escape")
        missing = {ch for ch in s if ch not in sets[font]}
        assert not missing, (font, lit, missing)


# ============================================================ the package's own rules

def _code(name):
    text = (CLUSTER / name).read_text(encoding="ascii")
    text = re.sub(r"/\*.*?\*/", " ", text, flags=re.S)
    return re.sub(r'"(?:\\.|[^"\\])*"', '""', text)


def test_the_renderer_and_the_budget_check_are_integer_only_and_call_no_clock_socket_signal_or_screen():
    for name in ("cl_r2.h", "cl_r2.c", "cl_r2_static.c", "cl_r2_layout.h", "cl_font_inter.h", "cl_car_ego.h",
                 "cl_budget.h", "cl_budget.c"):
        code = _code(name)
        assert not re.search(r"\b(float|double|long double)\b|<math\.h>|\b\d+\.\d*f?\b|\b\d+e\d+\b", code), name
        assert not re.search(r"\b(clock_gettime|gettimeofday|time|clock|socket|bind|recv|recvfrom|poll|select|"
                             r"screen_\w+|signal|sigaction|raise|sleep|usleep|nanosleep)\s*\(|CLOCK_\w+|\bSCREEN_\w+",
                             code), name


def test_the_c_includes_c99_standard_headers_and_the_package_s_own_only():
    allowed = {"<stdint.h>", "<stddef.h>", "<stdio.h>", "<stdlib.h>", "<string.h>", '"cl_state.h"', '"cl_render.h"',
               '"cl_r2.h"', '"cl_r2_layout.h"', '"cl_font_inter.h"', '"cl_car_ego.h"', '"cl_budget.h"', '"cl_app.h"'}
    for name in ("cl_r2.h", "cl_r2.c", "cl_r2_static.c", "cl_r2_layout.h", "cl_font_inter.h", "cl_car_ego.h",
                 "cl_budget.h", "cl_budget.c"):
        incs = set(re.findall(r'^\s*#\s*include\s+(\S+)', (CLUSTER / name).read_text(encoding="ascii"), re.M))
        assert incs <= allowed, (name, incs - allowed)
    for name in ("cl_r2.c", "cl_r2_static.c", "cl_budget.c"):
        for data in ('"cl_font_inter.h"', '"cl_car_ego.h"'):
            assert data not in (CLUSTER / name).read_text(encoding="ascii") or name == "cl_r2_static.c", (name, data)


def test_v1_s_files_and_goldens_are_untouched_by_v2():
    for name in ("cl_render.c", "cl_render.h", "cl_glyphs.h", "cl_sine.h", "cluster_sim.c"):
        assert "cl_r2" not in (CLUSTER / name).read_text(encoding="ascii"), name


def test_cl_app_c_reaches_v2_only_through_the_platform_s_table():
    code = _code("cl_app.c")
    assert not re.search(r"\bcl_(?:r2|budget|show|mode|backup)_\w+\s*\(", code), "no v2 symbol: v1's builds still link"
    assert "cl_app_r2_ops" not in code
    assert re.search(r"\.r2\s*=\s*&cl_app_r2_ops\s*;", _code("qnx_cluster.c"))


def test_every_text_file_of_the_package_is_ascii_with_lf_only():
    files = [CLUSTER / n for n in R2_FILES] + [FONTS / n for n in FONT_FILES] + [Path(__file__), MANIFEST]
    for p in files + [CLUSTER / "README.md", REPO / "sdv" / "licences.md"]:
        data = p.read_bytes()
        assert b"\r" not in data, p.name
        if p.suffix != ".md":
            data.decode("ascii")
    assert sorted(p.name for p in FONTS.iterdir()) == sorted(FONT_FILES)


def _section(text, head):
    out, on = [], False
    for ln in text.split("\n"):
        if ln.startswith("## "):
            on = ln[3:] == head
        elif on:
            out.append(ln)
    return " ".join(" ".join(out).split())


def test_the_readme_s_v2_section_states_its_rules_and_what_it_does_not_show():
    text = (CLUSTER / "README.md").read_text(encoding="utf-8")
    heads = [ln[3:] for ln in text.split("\n") if ln.startswith("## ")]
    assert "The renderer v2" in heads
    assert heads.index("The renderer") < heads.index("The renderer v2") < heads.index("What is portable")
    words = _section(text, "The renderer v2")
    for rule in ("`--renderer v1|v2`", "v1 is the default", "`cl_r2_draw`", "`cl_r2_frame`", "1920 x 1080",
                 "static layer", "dirty rectangles", "levels 0, 1 and 2", "`--budget-check LEVEL`",
                 "`CLB L<n> PASS`", "`CLB L<n> FAIL`", "1 frame in 100", "40 ms", "60 s", "never written",
                 "SIL Open Font License 1.1", "no Reserved Font Name",
                 "`python3 -B sdv/cluster/clfont.py write sdv/cluster/cl_font_inter.h`",
                 "`python3 -B sdv/cluster/clcar.py write sdv/cluster/cl_car_ego.h`", "no frame allocates",
                 "`python3 -B tests/test_sdv_cluster_r2.py regold`", "whole buffer", "not run on a board"):
        assert rule in words, rule


def test_the_licences_list_inter_once_with_its_licence_and_its_files():
    rows = [ln for ln in (REPO / "sdv" / "licences.md").read_text(encoding="utf-8").split("\n")
            if ln.startswith("| Inter")]
    assert len(rows) == 1, rows
    for need in ("4.1", "SIL Open Font License 1.1", "cluster/fonts/OFL-Inter.txt", "cluster/fonts/inter-outlines.txt",
                 "cluster/cl_font_inter.h"):
        assert need in rows[0], need


# ============================================================ regold

def regold():
    gcc = shutil.which("gcc")
    if gcc is None:
        print("regold: needs gcc", file=sys.stderr)
        return 2
    RENDER2.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as d:
        drv = build_driver(gcc, Path(d), "-O2")
        lines = []
        for name, look, t, anim, level, kv in GOLDENS:
            data = render(drv, str(Path(d) / "g.ppm"), look, t, anim, level, kv=kv)
            lines.append("%s  %s%s\n" % (hashlib.sha256(data).hexdigest(), name, FULL_SUFFIX))
    MANIFEST.write_text("".join(lines), encoding="ascii", newline="\n")
    print("regold: wrote %d lines to %s" % (len(lines), MANIFEST.name))
    return 0


if __name__ == "__main__":
    if sys.argv[1:] != ["regold"]:
        print("usage: python3 -B tests/test_sdv_cluster_r2.py regold", file=sys.stderr)
        sys.exit(2)
    sys.exit(regold())
