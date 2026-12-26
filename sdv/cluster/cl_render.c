/*
 * cl_render.c -- the cluster's portable renderer (sdv/cluster; the project's local design notes, not in this
 * tree; what is drawn, and when, is in cl_render.h).
 *
 * Integer arithmetic only. The layout is written in design sub-units, DS to a unit of the 320 x 120 design canvas; a
 * point maps to the canvas in pixel fixed point, FP to a pixel, with one scale for both axes. A shape covers the pixels
 * whose centres lie inside it: rectangles and polygons by half-open spans along each row (even-odd across the contours
 * of one polygon), discs and rings by the squared distance of each centre. Nothing is anti-aliased, so every pixel is
 * one of the palette's words. Every division of a value that can be negative goes through floordiv, so an edge rounds
 * the same way on both sides of zero (C99's / truncates toward zero). The needle, the ticks and the set-speed marker
 * turn by the quarter-wave table in cl_sine.h (written by clsine.py); the letters come from cl_glyphs.h, drawn for
 * this project.
 */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

#include "cl_glyphs.h"
#include "cl_render.h"
#include "cl_sine.h"

#define DS 16				/* design sub-units to a unit */
#define FP 256				/* pixel fixed point: FP to a pixel */
#define U(n) ((int32_t)(n) * DS)	/* n whole units, in sub-units */

/*
 * The palette. Each channel avoids printable ASCII (32..126) and UTF-8's lead bytes (194..244), so no run of a PPM's
 * pixel bytes reads as a token to the tree's identifier scan, which reads every file under tests/ as UTF-8; the
 * background's red is 0, a NUL byte in every PPM, so git takes one as binary.
 */
#define C_BG CL_RGB(0x00, 0x08, 0x14)
#define C_DIM CL_RGB(0x7F, 0x85, 0x8D)		/* ticks, the hub, the bars' tracks and zero marks, unlit letters, km/h */
#define C_GREY CL_RGB(0xA0, 0xA0, 0xA0)		/* "--" */
#define C_WHITE CL_RGB(0xFA, 0xFA, 0xFA)	/* values, the lit gear, the major ticks, SIM */
#define C_NEEDLE CL_RGB(0xFF, 0x8C, 0x00)
#define C_CYAN CL_RGB(0x00, 0xB4, 0xFA)		/* the set speed */
#define C_HAZ_LIT CL_RGB(0xFF, 0x18, 0x18)
#define C_AMBER CL_RGB(0xFF, 0xB0, 0x00)	/* NO DATA */

typedef struct pt {
	int64_t x, y;			/* pixel fixed point */
} pt;

typedef struct ctx {
	const cl_canvas *c;
	int64_t num, den;		/* pixels a unit: num / den */
	int64_t ox, oy;			/* the design box's corner, pixel fixed point */
} ctx;

/* a / b rounded toward minus infinity, for b > 0. */
static int64_t floordiv(int64_t a, int64_t b)
{
	int64_t q = a / b;

	return (a % b != 0 && a < 0) ? q - 1 : q;
}

static int32_t clampi(int32_t v, int32_t lo, int32_t hi)
{
	return v < lo ? lo : v > hi ? hi : v;
}

/* sin of a tenths of a degree, in units of CL_SINE_ONE: the quadrant folded onto cl_sine_q14, then the two entries
 * around it interpolated, rounded half up. */
static int32_t sin_d10(int32_t a)
{
	int32_t q, r, i, f, v;

	a %= 3600;
	if (a < 0)
		a += 3600;
	q = a / 900;
	r = a % 900;
	if (q == 1 || q == 3)
		r = 900 - r;
	i = r / 10;
	f = r % 10;
	v = i == 90 ? cl_sine_q14[90] : cl_sine_q14[i] + ((cl_sine_q14[i + 1] - cl_sine_q14[i]) * f + 5) / 10;
	return q >= 2 ? -v : v;
}

static int32_t cos_d10(int32_t a)
{
	return sin_d10(a + 900);
}

/* --- the canvas -------------------------------------------------------------------------------------------------- */

static int valid(const cl_canvas *c)
{
	return c && c->pixels && c->width >= 1 && c->width <= CL_CANVAS_MAX && c->height >= 1 &&
	       c->height <= CL_CANVAS_MAX && c->stride >= c->width;
}

/* A canvas cl_render draws on: at least the design canvas, so a unit is at least a pixel and no glyph cell or digit
 * segment falls between pixel centres. */
static int drawable(const cl_canvas *c)
{
	return valid(c) && c->width >= CL_DESIGN_W && c->height >= CL_DESIGN_H;
}

/* One scale for both axes, the smaller of width / 320 and height / 120, and the design box centred. */
static void setup(ctx *k, const cl_canvas *c)
{
	int64_t bw, bh;

	k->c = c;
	if ((int64_t)c->width * CL_DESIGN_H <= (int64_t)c->height * CL_DESIGN_W) {
		k->num = c->width;
		k->den = CL_DESIGN_W;
	} else {
		k->num = c->height;
		k->den = CL_DESIGN_H;
	}
	bw = CL_DESIGN_W * k->num / k->den;
	bh = CL_DESIGN_H * k->num / k->den;
	k->ox = (c->width - bw) / 2 * FP;
	k->oy = (c->height - bh) / 2 * FP;
}

static pt map(const ctx *k, int64_t x, int64_t y)
{
	pt p;

	p.x = k->ox + floordiv(x * k->num * FP, k->den * DS);
	p.y = k->oy + floordiv(y * k->num * FP, k->den * DS);
	return p;
}

static int64_t maplen(const ctx *k, int64_t d)
{
	return floordiv(d * k->num * FP, k->den * DS);
}

/* The first pixel whose centre lies at or after v (pixel fixed point). */
static int64_t first_px(int64_t v)
{
	return floordiv(v - FP / 2 + FP - 1, FP);
}

/* Pixels xa..xb-1 of row y, clipped to the canvas. */
static void span(const ctx *k, int64_t y, int64_t xa, int64_t xb, uint32_t col)
{
	uint32_t *row;
	int64_t x;

	if (y < 0 || y >= k->c->height)
		return;
	if (xa < 0)
		xa = 0;
	if (xb > k->c->width)
		xb = k->c->width;
	row = k->c->pixels + (size_t)y * (size_t)k->c->stride;
	for (x = xa; x < xb; x++)
		row[x] = col;
}

/* The rectangle [x0, x1) x [y0, y1), in sub-units. */
static void rect(const ctx *k, int32_t x0, int32_t y0, int32_t x1, int32_t y1, uint32_t col)
{
	pt a = map(k, x0, y0), b = map(k, x1, y1);
	int64_t y, yb = first_px(b.y);

	for (y = first_px(a.y); y < yb; y++)
		span(k, y, first_px(a.x), first_px(b.x), col);
}

#define MAX_CROSS 16

/* A polygon of ncont contours, cnt[i] points each (pixel fixed point), filled even-odd. */
static void poly(const ctx *k, const pt *p, const int *cnt, int ncont, uint32_t col)
{
	int64_t ymin = p[0].y, ymax = p[0].y, y, ya, yb, xs[MAX_CROSS];
	int total = 0, i, j, base, n;

	for (j = 0; j < ncont; j++)
		total += cnt[j];
	for (i = 1; i < total; i++) {
		ymin = p[i].y < ymin ? p[i].y : ymin;
		ymax = p[i].y > ymax ? p[i].y : ymax;
	}
	ya = first_px(ymin);
	yb = first_px(ymax);
	if (ya < 0)
		ya = 0;
	if (yb > k->c->height)
		yb = k->c->height;
	for (y = ya; y < yb; y++) {
		int64_t yc = y * FP + FP / 2;

		n = 0;
		for (j = 0, base = 0; j < ncont; base += cnt[j], j++)
			for (i = 0; i < cnt[j]; i++) {
				pt e0 = p[base + i], e1 = p[base + (i + 1) % cnt[j]], tmp;

				if (e0.y > e1.y) {
					tmp = e0;
					e0 = e1;
					e1 = tmp;
				}
				if (yc < e0.y || yc >= e1.y || n == MAX_CROSS)
					continue;
				xs[n++] = e0.x + floordiv((yc - e0.y) * (e1.x - e0.x), e1.y - e0.y);
			}
		for (i = 1; i < n; i++)
			for (j = i; j > 0 && xs[j - 1] > xs[j]; j--) {
				int64_t t = xs[j];

				xs[j] = xs[j - 1];
				xs[j - 1] = t;
			}
		for (i = 0; i + 1 < n; i += 2)
			span(k, y, first_px(xs[i]), first_px(xs[i + 1]), col);
	}
}

/* The ring of centres at a distance in [r_in, r_out) from (x, y), in sub-units; r_in 0 is a disc. */
static void ring(const ctx *k, int32_t x, int32_t y, int32_t r_out, int32_t r_in, uint32_t col)
{
	pt c = map(k, x, y);
	int64_t ro = maplen(k, r_out), ri = maplen(k, r_in), px, py;
	int64_t xa = first_px(c.x - ro), xb = first_px(c.x + ro + 1), yb = first_px(c.y + ro + 1);

	for (py = first_px(c.y - ro); py < yb; py++) {
		int64_t dy = py * FP + FP / 2 - c.y;

		if (py < 0 || py >= k->c->height)
			continue;
		for (px = xa < 0 ? 0 : xa; px < xb && px < k->c->width; px++) {
			int64_t dx = px * FP + FP / 2 - c.x, d2 = dx * dx + dy * dy;

			if (d2 < ro * ro && d2 >= ri * ri)
				k->c->pixels[(size_t)py * (size_t)k->c->stride + (size_t)px] = col;
		}
	}
}

/* The point at radius r along the ray at angle a (tenths of a degree, counter-clockwise from the right, y down) from
 * (x, y), offset w to the ray's left; all in sub-units. */
static pt polar(const ctx *k, int32_t x, int32_t y, int32_t a, int32_t r, int32_t w)
{
	int64_t s = sin_d10(a), c = cos_d10(a);
	pt o = map(k, x, y);

	o.x += floordiv(((int64_t)r * c + (int64_t)w * s) * k->num * FP, (int64_t)CL_SINE_ONE * k->den * DS);
	o.y += floordiv(((int64_t)w * c - (int64_t)r * s) * k->num * FP, (int64_t)CL_SINE_ONE * k->den * DS);
	return o;
}

/* A quadrilateral along a ray: from radius r0 at half-width w0 to radius r1 at half-width w1. */
static void ray(const ctx *k, int32_t a, int32_t r0, int32_t w0, int32_t r1, int32_t w1, uint32_t col)
{
	pt p[4];
	int n = 4;

	p[0] = polar(k, U(58), U(64), a, r0, w0);
	p[1] = polar(k, U(58), U(64), a, r1, w1);
	p[2] = polar(k, U(58), U(64), a, r1, -w1);
	p[3] = polar(k, U(58), U(64), a, r0, -w0);
	poly(k, p, &n, 1, col);
}

/* --- digits and letters ---------------------------------------------------------------------------------------- */

/* A horizontal (or vertical) bar from tip x1 to tip x2 on the line yc, t thick, with pointed ends: a hexagon. */
static void hbar(const ctx *k, int32_t x1, int32_t x2, int32_t yc, int32_t t, uint32_t col)
{
	pt p[6];
	int n = 6;

	p[0] = map(k, x1, yc);
	p[1] = map(k, x1 + t / 2, yc - t / 2);
	p[2] = map(k, x2 - t / 2, yc - t / 2);
	p[3] = map(k, x2, yc);
	p[4] = map(k, x2 - t / 2, yc + t / 2);
	p[5] = map(k, x1 + t / 2, yc + t / 2);
	poly(k, p, &n, 1, col);
}

static void vbar(const ctx *k, int32_t y1, int32_t y2, int32_t xc, int32_t t, uint32_t col)
{
	pt p[6];
	int n = 6;

	p[0] = map(k, xc, y1);
	p[1] = map(k, xc + t / 2, y1 + t / 2);
	p[2] = map(k, xc + t / 2, y2 - t / 2);
	p[3] = map(k, xc, y2);
	p[4] = map(k, xc - t / 2, y2 - t / 2);
	p[5] = map(k, xc - t / 2, y1 + t / 2);
	poly(k, p, &n, 1, col);
}

/* Seven segments, bit 0 a (top) to bit 6 g (middle): b and c on the right, d at the bottom, e and f on the left. */
static const unsigned char seg_digit[10] = { 0x3F, 0x06, 0x5B, 0x4F, 0x66, 0x6D, 0x7D, 0x07, 0x7F, 0x6F };
#define SEG_DASH 0x40

/* A seven-segment digit in the box at (x, y), w x h, segments t thick with a gap g at each end; all in sub-units. */
typedef struct digits {
	int32_t x, y, w, h, t, g, pitch;
} digits;

static void digit(const ctx *k, const digits *d, int32_t x, unsigned segs, uint32_t col)
{
	int32_t xl = x + d->t / 2, xr = x + d->w - d->t / 2, g = d->g, t = d->t;
	int32_t yt = d->y + t / 2, ym = d->y + d->h / 2, yb = d->y + d->h - t / 2;

	if (segs & 0x01)
		hbar(k, xl + g, xr - g, yt, t, col);
	if (segs & 0x02)
		vbar(k, yt + g, ym - g, xr, t, col);
	if (segs & 0x04)
		vbar(k, ym + g, yb - g, xr, t, col);
	if (segs & 0x08)
		hbar(k, xl + g, xr - g, yb, t, col);
	if (segs & 0x10)
		vbar(k, ym + g, yb - g, xl, t, col);
	if (segs & 0x20)
		vbar(k, yt + g, ym - g, xl, t, col);
	if (segs & 0x40)
		hbar(k, xl + g, xr - g, ym, t, col);
}

/* v (0..999) in three places, right-aligned, no leading zeros. */
static void number(const ctx *k, const digits *d, int32_t v, uint32_t col)
{
	int pos = 2;

	do {
		digit(k, d, d->x + pos * d->pitch, seg_digit[v % 10], col);
		v /= 10;
		pos--;
	} while (v > 0 && pos >= 0);
}

/* "--" in the last two places. */
static void dashes(const ctx *k, const digits *d)
{
	digit(k, d, d->x + d->pitch, SEG_DASH, C_GREY);
	digit(k, d, d->x + 2 * d->pitch, SEG_DASH, C_GREY);
}

static const struct cl_glyph *glyph(char ch)
{
	size_t i;

	for (i = 0; i < sizeof cl_glyphs / sizeof cl_glyphs[0]; i++)
		if (cl_glyphs[i].ch == ch)
			return &cl_glyphs[i];
	return NULL;
}

/* s from (x, y), each glyph cell a square of cell sub-units, 6 cells a letter. */
static void text(const ctx *k, int32_t x, int32_t y, int32_t cell, const char *s, uint32_t col)
{
	int r, q;

	for (; *s; s++, x += 6 * cell) {
		const struct cl_glyph *g = glyph(*s);

		if (!g)
			continue;
		for (r = 0; r < CL_GLYPH_H; r++)
			for (q = 0; q < CL_GLYPH_W; q++)
				if (g->rows[r][q] == '#')
					rect(k, x + q * cell, y + r * cell, x + (q + 1) * cell, y + (r + 1) * cell, col);
	}
}

/* An outline one unit wide, inside [x0, x1) x [y0, y1) (whole units). */
static void frame(const ctx *k, int x0, int y0, int x1, int y1, uint32_t col)
{
	rect(k, U(x0), U(y0), U(x1), U(y0 + 1), col);
	rect(k, U(x0), U(y1 - 1), U(x1), U(y1), col);
	rect(k, U(x0), U(y0), U(x0 + 1), U(y1), col);
	rect(k, U(x1 - 1), U(y0), U(x1), U(y1), col);
}

/* --- the cluster ------------------------------------------------------------------------------------------------ */

/* The dial's angle for a speed: 0 km/h at 210 degrees, the display range's top (300 km/h) at -30. */
static int32_t dial_angle(int32_t kmh10)
{
	return 2100 - clampi(kmh10, 0, CL_SPEED_KMH10_MAX) * 2400 / CL_SPEED_KMH10_MAX;
}

/* The needle's: rounded towards the higher speed, since it must not show less than the speed (UN R39, 5.4). */
static int32_t needle_angle(int32_t kmh10)
{
	return 2100 - (clampi(kmh10, 0, CL_SPEED_KMH10_MAX) * 2400 + CL_SPEED_KMH10_MAX - 1) / CL_SPEED_KMH10_MAX;
}

static int fresh(const cl_state *s, int live, int slot)
{
	return live && s->fresh[slot];
}

/* The blink: lit for the first half of each cycle of CL_HAZARD_BLINK_MHZ, from t_ms 0. */
static int blink_lit(uint64_t t_ms)
{
	return (t_ms % 1000000u) * CL_HAZARD_BLINK_MHZ % 1000000u < 500000u;
}

/* The hazard telltale: two nested triangle outlines at the top centre, as four contours filled even-odd, red and only
 * while it is lit (UN R121, 5.3.5 and Table 1, item 6); "--" in its place while its state is not known. */
static const int32_t haz_tri[4][6] = {
	{ 2560, 48, 2384, 353, 2736, 353 },
	{ 2560, 112, 2439, 321, 2681, 321 },
	{ 2560, 152, 2474, 301, 2646, 301 },
	{ 2560, 200, 2516, 277, 2604, 277 },
};

static void draw_hazard(const ctx *k, const cl_state *s, int live, uint64_t t_ms)
{
	static const digits unknown = { U(141), U(8), U(7), U(12), U(2), 8, U(9) };
	static const int cnt[4] = { 3, 3, 3, 3 };
	pt p[12];
	int i;

	if (!live || !s->present[CL_SLOT_HAZARD]) {
		dashes(k, &unknown);
		return;
	}
	if (!s->hazard || !blink_lit(t_ms))
		return;
	for (i = 0; i < 12; i++)
		p[i] = map(k, haz_tri[i / 3][(i % 3) * 2], haz_tri[i / 3][(i % 3) * 2 + 1]);
	poly(k, p, cnt, 4, C_HAZ_LIT);
}

static void draw_sim(const ctx *k)
{
	frame(k, 286, 3, 313, 16, C_DIM);
	text(k, U(291), U(6), U(1), "SIM", C_WHITE);
}

#define DIAL_FIGURE_R U(33)

/* A figure of the dial, v km/h, its middle at the middle of its stretch of the dial's ray. */
static void dial_figure(const ctx *k, int32_t v)
{
	digits d = { 0, 0, U(3), U(5), U(1), 0, U(4) };
	int32_t a = dial_angle(v * 10), n = v > 99 ? 3 : v > 9 ? 2 : 1;

	d.x = U(58) + DIAL_FIGURE_R * cos_d10(a) / CL_SINE_ONE - (n * d.pitch - U(1)) / 2 - (3 - n) * d.pitch;
	d.y = U(64) - DIAL_FIGURE_R * sin_d10(a) / CL_SINE_ONE - d.h / 2;
	number(k, &d, v, C_WHITE);
}

/* The dial at (58, 64): ticks every 10 km/h, longer, white and with their figure every 30 (UN R39, 5.2.1), the set-speed
 * marker, the needle, the hub. */
static void draw_dial(const ctx *k, const cl_state *s, int live)
{
	int32_t v;

	for (v = 0; v <= CL_SPEED_KMH10_MAX; v += 100) {
		if (v % 300 == 0) {
			ray(k, dial_angle(v), U(41), 20, U(48), 20, C_WHITE);
			dial_figure(k, v / 10);
		} else {
			ray(k, dial_angle(v), U(44), 12, U(48), 12, C_DIM);
		}
	}
	if (fresh(s, live, CL_SLOT_CTL_V))
		ray(k, dial_angle(s->ctl_kmh10), U(49) + 8, 0, U(55) + 8, U(3), C_CYAN);
	if (fresh(s, live, CL_SLOT_V))
		ray(k, needle_angle(s->needle_kmh10), U(-7), U(2), U(45), 8, C_NEEDLE);
	ring(k, U(58), U(64), U(4), 0, C_DIM);
}

static void draw_speed(const ctx *k, const cl_state *s, int live)
{
	static const digits big = { U(121), U(24), U(22), U(42), U(5), 12, U(28) };

	if (fresh(s, live, CL_SLOT_V))
		number(k, &big, (clampi(s->speed_kmh10, 0, CL_SPEED_KMH10_MAX) + 9) / 10, C_WHITE);
	else
		dashes(k, &big);
	text(k, U(149), U(70), U(1), "km/h", C_DIM);
}

/* The set speed's readout under km/h: a marker icon and three small digits. */
static void draw_set_speed(const ctx *k, const cl_state *s, int live)
{
	static const digits small = { U(153), U(83), U(7), U(12), U(2), 8, U(9) };
	static const int n = 3;
	int on = fresh(s, live, CL_SLOT_CTL_V);
	pt p[3];

	p[0] = map(k, U(142), U(85));
	p[1] = map(k, U(150), U(85));
	p[2] = map(k, U(146), U(92));
	poly(k, p, &n, 1, on ? C_CYAN : C_GREY);
	if (on)
		number(k, &small, (clampi(s->ctl_kmh10, 0, CL_CTL_KMH10_MAX) + 5) / 10, C_CYAN);
	else
		dashes(k, &small);
}

/* P R N D, one lit and underlined: N for 0, D for a forward gear, R for a reverse gear; P never (no park value). */
static void draw_gear(const ctx *k, const cl_state *s, int live)
{
	static const char *const letters[4] = { "P", "R", "N", "D" };
	int i, lit;

	if (!fresh(s, live, CL_SLOT_GEAR)) {
		hbar(k, U(243), U(253), U(31), U(3), C_GREY);
		hbar(k, U(263), U(273), U(31), U(3), C_GREY);
		return;
	}
	lit = s->gear == 0 ? 2 : s->gear > 0 ? 3 : 1;
	for (i = 0; i < 4; i++)
		text(k, U(229 + 16 * i), U(24), U(2), letters[i], i == lit ? C_WHITE : C_DIM);
	rect(k, U(229 + 16 * lit), U(41), U(239 + 16 * lit), U(43), C_WHITE);
}

/* The steering bar: a wheel icon, a track from x 232 to 288, its zero at x 260; positive (left) fills to the left. */
static void draw_steer(const ctx *k, const cl_state *s, int live)
{
	int32_t len;

	ring(k, U(222), U(70), U(6), U(4) + 8, C_DIM);
	rect(k, U(217), U(69) + 4, U(227), U(70) + 12, C_DIM);
	rect(k, U(221) + 4, U(70), U(222) + 12, U(75), C_DIM);
	ring(k, U(222), U(70), 28, 0, C_DIM);
	frame(k, 232, 67, 288, 73, C_DIM);
	if (!fresh(s, live, CL_SLOT_STEER)) {
		hbar(k, U(253) + 8, U(258) + 8, U(70), U(2), C_GREY);
		hbar(k, U(261) + 8, U(266) + 8, U(70), U(2), C_GREY);
		return;
	}
	rect(k, U(259) + 8, U(64), U(260) + 8, U(76), C_DIM);
	len = (int32_t)floordiv((int64_t)clampi(s->steer_d10, -CL_STEER_D10_ABS_MAX, CL_STEER_D10_ABS_MAX) * U(27),
				CL_STEER_D10_ABS_MAX);
	if (len > 0)
		rect(k, U(260) - len, U(69), U(260), U(71), C_WHITE);
	else if (len < 0)
		rect(k, U(260), U(69), U(260) - len, U(71), C_WHITE);
}

/* The acceleration bar: a track from y 31 to 105 at x 300, its zero at y 68; positive (forward) fills upward. */
static void draw_accel(const ctx *k, const cl_state *s, int live)
{
	int32_t len;

	frame(k, 300, 31, 306, 105, C_DIM);
	if (!fresh(s, live, CL_SLOT_AX)) {
		hbar(k, U(296) + 8, U(301) + 8, U(68), U(2), C_GREY);
		hbar(k, U(304) + 8, U(309) + 8, U(68), U(2), C_GREY);
		return;
	}
	rect(k, U(297), U(67) + 8, U(309), U(68) + 8, C_DIM);
	len = (int32_t)floordiv((int64_t)clampi(s->ax_cms2, -CL_AX_CMS2_ABS_MAX, CL_AX_CMS2_ABS_MAX) * U(35),
				CL_AX_CMS2_ABS_MAX);
	if (len > 0)
		rect(k, U(302), U(68) - len, U(304), U(68), C_WHITE);
	else if (len < 0)
		rect(k, U(302), U(68), U(304), U(68) - len, C_WHITE);
}

int cl_render(const cl_canvas *canvas, const cl_state *state, uint64_t t_ms)
{
	ctx k;
	int live, y;

	if (!drawable(canvas) || !state)
		return -1;
	setup(&k, canvas);
	for (y = 0; y < canvas->height; y++)
		span(&k, y, 0, canvas->width, C_BG);
	live = state->mode == CL_MODE_LIVE;
	draw_hazard(&k, state, live, t_ms);
	draw_sim(&k);
	draw_dial(&k, state, live);
	draw_speed(&k, state, live);
	draw_set_speed(&k, state, live);
	draw_gear(&k, state, live);
	draw_steer(&k, state, live);
	draw_accel(&k, state, live);
	if (!live)
		text(&k, U(119), U(101), U(2), "NO DATA", C_AMBER);
	return 0;
}

int cl_render_dump(const cl_canvas *canvas, const cl_state *state)
{
	cl_state s;

	if (!state)
		return -1;
	s = *state;
	s.needle_kmh10 = s.speed_kmh10;
	return cl_render(canvas, &s, 0);
}

int cl_dump_ppm(FILE *f, const cl_state *state, int width, int height)
{
	cl_canvas c;
	int rc;

	if (!f || !state || width < CL_DESIGN_W || width > CL_CANVAS_MAX || height < CL_DESIGN_H ||
	    height > CL_CANVAS_MAX)
		return -1;
	c.pixels = malloc((size_t)width * (size_t)height * sizeof *c.pixels);
	if (!c.pixels)
		return -1;
	c.width = width;
	c.height = height;
	c.stride = width;
	rc = cl_render_dump(&c, state);
	if (rc == 0)
		rc = cl_ppm_write(f, &c);
	free(c.pixels);
	return rc;
}

int cl_ppm_write(FILE *f, const cl_canvas *canvas)
{
	int x, y;

	if (!f || !valid(canvas))
		return -1;
	if (fprintf(f, "P6\n%d %d\n255\n", canvas->width, canvas->height) < 0)
		return -1;
	for (y = 0; y < canvas->height; y++) {
		const uint32_t *row = canvas->pixels + (size_t)y * (size_t)canvas->stride;

		for (x = 0; x < canvas->width; x++) {
			putc((int)(row[x] >> 16 & 0xFFu), f);
			putc((int)(row[x] >> 8 & 0xFFu), f);
			putc((int)(row[x] & 0xFFu), f);
		}
	}
	return fflush(f) != 0 || ferror(f) ? -1 : 0;
}

void cl_canvas_swap_rb(const cl_canvas *canvas)
{
	int x, y;

	if (!valid(canvas))
		return;
	for (y = 0; y < canvas->height; y++) {
		uint32_t *row = canvas->pixels + (size_t)y * (size_t)canvas->stride;

		for (x = 0; x < canvas->width; x++)
			row[x] = (row[x] & 0xFF00FF00u) | (row[x] >> 16 & 0xFFu) | (row[x] & 0xFFu) << 16;
	}
}
