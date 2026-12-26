/*
 * cl_r2_static.c -- the renderer v2's drawing primitives, its glyph atlases, its sine table, its static layers, the
 * gauge's field table and the ego car's pictures (sdv/cluster; cl_r2.h says what the renderer draws, cl_r2_layout.h
 * where).
 *
 * Integer C99 only. Every primitive writes a pixel from that pixel's own place and the primitive's own values, never
 * from the clip it is drawn under, so a part of the design drawn under one clip is the same part drawn under another:
 * cl_r2.c's dirty frames rest on that. Coverage is taken at 1/16 pixel: a polygon over four sample rows a pixel row
 * with exact spans along each, a disc, a ring and a rounded rectangle by the distance of the pixel's centre, a glow by
 * an elliptic falloff. Alpha is 0..256, 256 opaque.
 */
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "cl_car_ego.h"
#include "cl_font_inter.h"
#include "cl_r2.h"
#include "cl_r2_layout.h"

#define POLY_MAX 640		/* a polygon's points at most */

/* cl_r2_layout.h's font numbers are the atlases'. */
typedef char r2_fonts_match[(F_D132 == CL_FI_F_D132 && F_D76 == CL_FI_F_D76 && F_V42 == CL_FI_F_V42 &&
			     F_G54 == CL_FI_F_G54 && F_H40 == CL_FI_F_H40 && F_G30 == CL_FI_F_G30 &&
			     F_B24 == CL_FI_F_B24 && F_T22 == CL_FI_F_T22 && F_L22 == CL_FI_F_L22 &&
			     F_L18 == CL_FI_F_L18 && F_T17 == CL_FI_F_T17 && F_L16 == CL_FI_F_L16 &&
			     F_L14 == CL_FI_F_L14 && R2_FONTS == CL_FI_FONTS) ? 1 : -1];
#define SIN_C30 1073740189	/* cos 0.1 degree, x 2^30 */
#define SIN_S30 1874032		/* sin 0.1 degree, x 2^30 */

/* ------------------------------------------------------------------ the glyph atlases */

int r2_init_fonts(cl_r2 *r)
{
	size_t total = 0, at = 0;
	int f, g, c;

	for (g = 0; g < CL_FI_GLYPHS; g++)
		total += (size_t)cl_fi_glyphs[g].w * (size_t)cl_fi_glyphs[g].h;
	r->atlas = malloc(total ? total : 1);
	r->goff = malloc(sizeof *r->goff * CL_FI_GLYPHS);
	if (!r->atlas || !r->goff)
		return -1;
	for (g = 0; g < CL_FI_GLYPHS; g++) {
		const cl_fi_glyph *gl = &cl_fi_glyphs[g];
		size_t n = (size_t)gl->w * (size_t)gl->h, k = 0;
		uint32_t p = gl->rle;

		r->goff[g] = (uint32_t)at;
		while (k < n) {
			unsigned run, v;

			if (p >= sizeof cl_fi_rle)
				return -1;
			run = (unsigned)(cl_fi_rle[p] >> 4) + 1u;
			v = cl_fi_rle[p] & 15u;
			p++;
			if (k + run > n)
				return -1;
			memset(r->atlas + at + k, (int)v, run);
			k += run;
		}
		at += n;
	}
	for (f = 0; f < R2_FONTS; f++) {
		for (c = 0; c < 128; c++)
			r->gidx[f][c] = -1;
		for (g = cl_fi_fonts[f].first; g < cl_fi_fonts[f].first + cl_fi_fonts[f].count; g++)
			r->gidx[f][cl_fi_glyphs[g].code & 127] = (int16_t)g;
	}
	return 0;
}

/* ------------------------------------------------------------------ arithmetic */

void r2_init_sine(cl_r2 *r)
{
	int64_t x = (int64_t)1 << 30, y = 0;
	int n;

	r->sinq[0] = 0;
	for (n = 1; n <= 900; n++) {
		int64_t nx = (x * SIN_C30 - y * SIN_S30 + ((int64_t)1 << 29)) >> 30;
		int64_t ny = (x * SIN_S30 + y * SIN_C30 + ((int64_t)1 << 29)) >> 30;

		x = nx;
		y = ny;
		r->sinq[n] = (int32_t)((y + (1 << 15)) >> 16);
	}
}

int32_t r2_sin(const cl_r2 *r, int32_t d10)
{
	d10 %= 3600;
	if (d10 < 0)
		d10 += 3600;
	if (d10 <= 900)
		return r->sinq[d10];
	if (d10 <= 1800)
		return r->sinq[1800 - d10];
	if (d10 <= 2700)
		return -r->sinq[d10 - 1800];
	return -r->sinq[3600 - d10];
}

int32_t r2_cos(const cl_r2 *r, int32_t d10)
{
	return r2_sin(r, d10 + 900);
}

int64_t r2_isqrt(int64_t v)
{
	int64_t res = 0, bit = (int64_t)1 << 62;

	if (v <= 0)
		return 0;
	while (bit > v)
		bit >>= 2;
	while (bit) {
		if (v >= res + bit) {
			v -= res + bit;
			res = (res >> 1) + bit;
		} else {
			res >>= 1;
		}
		bit >>= 2;
	}
	return res;
}

uint32_t r2_mix(uint32_t a, uint32_t b, int k)
{
	uint32_t out = 0xFF000000u;
	int s;

	if (k < 0)
		k = 0;
	if (k > 1000)
		k = 1000;
	for (s = 0; s < 24; s += 8) {
		int ca = (int)(a >> s & 255u), cb = (int)(b >> s & 255u);

		out |= (uint32_t)((ca * (1000 - k) + cb * k + 500) / 1000) << s;
	}
	return out;
}

uint32_t r2_dim(uint32_t c, int k)
{
	return r2_mix(0xFF000000u, c, k);
}

static uint32_t swap_rb(uint32_t c)
{
	return (c & 0xFF00FF00u) | (c >> 16 & 255u) | (c & 255u) << 16;
}

static uint32_t over(uint32_t dst, uint32_t col, int a)
{
	uint32_t rb, g;

	if (a >= 256)
		return col;
	if (a <= 0)
		return dst;
	rb = ((col & 0xFF00FFu) * (uint32_t)a + (dst & 0xFF00FFu) * (uint32_t)(256 - a)) >> 8 & 0xFF00FFu;
	g = ((col & 0xFF00u) * (uint32_t)a + (dst & 0xFF00u) * (uint32_t)(256 - a)) >> 8 & 0xFF00u;
	return 0xFF000000u | rb | g;
}

static uint32_t out_col(const r2_dc *dc, uint32_t col)
{
	return dc->swap ? swap_rb(col) : col;
}

/* The rectangle [x0, x1) x [y0, y1) clipped; 0 when nothing is left. */
static int clip(const r2_dc *dc, int *x0, int *y0, int *x1, int *y1)
{
	if (*x0 < dc->x0)
		*x0 = dc->x0;
	if (*y0 < dc->y0)
		*y0 = dc->y0;
	if (*x1 > dc->x1)
		*x1 = dc->x1;
	if (*y1 > dc->y1)
		*y1 = dc->y1;
	return *x0 < *x1 && *y0 < *y1;
}

static int floor16(int32_t v)
{
	return v >= 0 ? v / 16 : -((-v + 15) / 16);
}

static int ceil16(int32_t v)
{
	return v >= 0 ? (v + 15) / 16 : -(-v / 16);
}

static uint32_t *at(const r2_dc *dc, int x, int y)
{
	return dc->px + (ptrdiff_t)y * dc->stride + x;
}

/* ------------------------------------------------------------------ the primitives */

void r2_pixel(const r2_dc *dc, int x, int y, uint32_t col, int a)
{
	if (x < dc->x0 || x >= dc->x1 || y < dc->y0 || y >= dc->y1)
		return;
	*at(dc, x, y) = over(*at(dc, x, y), out_col(dc, col), a);
}

void r2_fill(const r2_dc *dc, int x0, int y0, int x1, int y1, uint32_t col)
{
	int x, y;

	col = out_col(dc, col);
	if (!clip(dc, &x0, &y0, &x1, &y1))
		return;
	for (y = y0; y < y1; y++) {
		uint32_t *p = at(dc, 0, y);

		for (x = x0; x < x1; x++)
			p[x] = col;
	}
}

void r2_blend(const r2_dc *dc, int x0, int y0, int x1, int y1, uint32_t col, int a)
{
	int x, y;

	col = out_col(dc, col);
	if (a <= 0 || !clip(dc, &x0, &y0, &x1, &y1))
		return;
	for (y = y0; y < y1; y++) {
		uint32_t *p = at(dc, 0, y);

		for (x = x0; x < x1; x++)
			p[x] = over(p[x], col, a);
	}
}

/* Coverage 0..16 of pixel (x, y) by a disc or ring, from the distance of its centre (1/16 pixel). */
static int ring_cov(int x, int y, int32_t cx16, int32_t cy16, int32_t rin16, int32_t rout16)
{
	int64_t dx = (int64_t)x * 16 + 8 - cx16, dy = (int64_t)y * 16 + 8 - cy16;
	int32_t d = (int32_t)r2_isqrt(dx * dx + dy * dy);
	int32_t co = rout16 - d + 8, ci = rin16 > 0 ? d - rin16 + 8 : 16;
	int32_t c = co < ci ? co : ci;

	return c < 0 ? 0 : c > 16 ? 16 : (int)c;
}

void r2_ring(const r2_dc *dc, int32_t cx16, int32_t cy16, int32_t rin16, int32_t rout16, uint32_t col, int a)
{
	int x0 = floor16(cx16 - rout16) - 1, x1 = ceil16(cx16 + rout16) + 1;
	int y0 = floor16(cy16 - rout16) - 1, y1 = ceil16(cy16 + rout16) + 1, x, y;

	col = out_col(dc, col);
	if (a <= 0 || !clip(dc, &x0, &y0, &x1, &y1))
		return;
	for (y = y0; y < y1; y++)
		for (x = x0; x < x1; x++) {
			int c = ring_cov(x, y, cx16, cy16, rin16, rout16);

			if (c)
				*at(dc, x, y) = over(*at(dc, x, y), col, a * c / 16);
		}
}

void r2_disc(const r2_dc *dc, int32_t cx16, int32_t cy16, int32_t r16, uint32_t col, int a)
{
	r2_ring(dc, cx16, cy16, 0, r16, col, a);
}

/* A glow's falloff: 0..1024 for the sum of glow_axis along x and along y, each the distance from its centre over its
 * radius, squared, x 65536. */
static int32_t glow_axis(int d, int rad)
{
	return (int32_t)((int64_t)d * d * 65536 / ((int64_t)rad * rad));
}

static int glow_w(int32_t sum)
{
	int32_t q = sum >> 6;

	return q < 1024 ? (1024 - q) * (1024 - q) >> 10 : 0;
}

/* The sprites of the glows cl_r2.c draws in the safety layer: built at cl_r2_create, so that no frame allocates. */
int r2_init_sprites(cl_r2 *r)
{
	static const uint8_t sizes[R2_GLOW_SPRITES][2] = {	/* the arrows', the triangle's, the dots', the gear's */
		{ 66, 50 }, { 52, 46 }, { 38, 38 }, { 13, 13 }, { 36, 36 }, { 16, 16 }	/* and the needle's foot's */
	};
	int i, x, y;

	for (i = 0; i < R2_GLOW_SPRITES; i++) {
		const int rx = sizes[i][0], ry = sizes[i][1];
		uint16_t *w = malloc(sizeof *w * (size_t)(2 * rx + 1) * (size_t)(2 * ry + 1));

		if (!w)
			return -1;
		r->glow[i].rx = rx;
		r->glow[i].ry = ry;
		r->glow[i].w = w;
		r->n_glow = i + 1;
		for (y = -ry; y <= ry; y++)
			for (x = -rx; x <= rx; x++)
				*w++ = (uint16_t)glow_w(glow_axis(x, rx) + glow_axis(y, ry));
	}
	return 0;
}

/* The sprite of radii (rx, ry), or NULL: the glow is then computed as it is drawn. */
static const uint16_t *glow_sprite(const cl_r2 *r, int rx, int ry)
{
	int i;

	for (i = 0; !r->glow_off && i < r->n_glow; i++)
		if (r->glow[i].rx == rx && r->glow[i].ry == ry)
			return r->glow[i].w;
	return NULL;
}

void r2_glow(const r2_dc *dc, int cx, int cy, int rx, int ry, uint32_t col, int a)
{
	int x0 = cx - rx, x1 = cx + rx + 1, y0 = cy - ry, y1 = cy + ry + 1, x, y;
	int32_t along[CL_R2_W];
	const uint16_t *s;

	col = out_col(dc, col);
	if (a <= 0 || rx <= 0 || ry <= 0 || !clip(dc, &x0, &y0, &x1, &y1))
		return;
	s = glow_sprite(dc->r, rx, ry);
	for (x = x0; !s && x < x1; x++)
		along[x - x0] = glow_axis(x - cx, rx);
	for (y = y0; y < y1; y++) {
		const uint16_t *row = s ? s + (size_t)(y - cy + ry) * (size_t)(2 * rx + 1) + (size_t)(x0 - cx + rx) :
					  NULL;
		const int32_t down = row ? 0 : glow_axis(y - cy, ry);

		for (x = x0; x < x1; x++) {
			int w = row ? row[x - x0] : glow_w(along[x - x0] + down);

			if (w > 0)
				*at(dc, x, y) = over(*at(dc, x, y), col, a * w >> 10);
		}
	}
}

void r2_free_sprites(cl_r2 *r)
{
	int i;

	for (i = 0; i < r->n_glow; i++)
		free(r->glow[i].w);
	r->n_glow = 0;
}

/* Add the span [a, b) (1/16 pixel) to the coverage of the pixels x0..x1 - 1. */
static void span(int32_t *acc, int32_t a, int32_t b, int x0, int x1)
{
	int i, last;

	if (a < x0 * 16)
		a = x0 * 16;
	if (b > x1 * 16)
		b = x1 * 16;
	if (a >= b)
		return;
	i = a / 16 - x0;
	last = b / 16 - x0;
	if (i == last) {
		acc[i] += b - a;
		return;
	}
	acc[i] += 16 - a % 16;
	for (i++; i < last; i++)
		acc[i] += 16;
	if (b % 16)
		acc[last] += b % 16;
}

/* a at column x of a target whose sides fade out (r2_dc's fade0, fade1). */
static int side_fade(const r2_dc *dc, int x, int a)
{
	int d = x - dc->fade0 < dc->fade1 - 1 - x ? x - dc->fade0 : dc->fade1 - 1 - x;

	if (dc->fade1 <= dc->fade0 || d >= R2_FADE)
		return a;
	return d <= 0 ? 0 : a * d / R2_FADE;
}

void r2_poly(const r2_dc *dc, const int32_t *xy, int n, uint32_t col, int a)
{
	int32_t acc[CL_R2_W], xs[POLY_MAX];
	int dir[POLY_MAX];
	int32_t minx, maxx, miny, maxy;
	int x0, x1, y0, y1, x, y, i, k;

	if (n < 3 || n > POLY_MAX || a <= 0)
		return;
	col = out_col(dc, col);
	minx = maxx = xy[0];
	miny = maxy = xy[1];
	for (i = 1; i < n; i++) {
		minx = xy[2 * i] < minx ? xy[2 * i] : minx;
		maxx = xy[2 * i] > maxx ? xy[2 * i] : maxx;
		miny = xy[2 * i + 1] < miny ? xy[2 * i + 1] : miny;
		maxy = xy[2 * i + 1] > maxy ? xy[2 * i + 1] : maxy;
	}
	x0 = floor16(minx);
	x1 = ceil16(maxx);
	y0 = floor16(miny);
	y1 = ceil16(maxy);
	if (!clip(dc, &x0, &y0, &x1, &y1))
		return;
	for (y = y0; y < y1; y++) {
		memset(acc, 0, sizeof acc[0] * (size_t)(x1 - x0));
		for (k = 0; k < 4; k++) {
			int32_t sy = y * 16 + 2 + 4 * k;
			int m = 0, j, wind = 0;
			int32_t start = 0;

			for (i = 0; i < n; i++) {
				int32_t ax = xy[2 * i], ay = xy[2 * i + 1];
				int32_t bx = xy[2 * ((i + 1) % n)], by = xy[2 * ((i + 1) % n) + 1];
				int32_t cx;
				int d;

				if (ay <= sy && sy < by)
					d = 1;
				else if (by <= sy && sy < ay)
					d = -1;
				else
					continue;
				cx = ax + (int32_t)((int64_t)(sy - ay) * (bx - ax) / (by - ay));
				for (j = m; j > 0 && xs[j - 1] > cx; j--) {
					xs[j] = xs[j - 1];
					dir[j] = dir[j - 1];
				}
				xs[j] = cx;
				dir[j] = d;
				m++;
			}
			for (j = 0; j < m; j++) {
				int before = wind;

				wind += dir[j];
				if (before == 0 && wind != 0)
					start = xs[j];
				else if (before != 0 && wind == 0)
					span(acc, start, xs[j], x0, x1);
			}
		}
		for (x = x0; x < x1; x++)
			if (acc[x - x0])
				*at(dc, x, y) = over(*at(dc, x, y), col, side_fade(dc, x, a) * acc[x - x0] / 64);
	}
}

/* A line from (x0, y0), w0 wide, to (x1, y1), w1 wide. */
void r2_taper(const r2_dc *dc, int32_t x0, int32_t y0, int32_t x1, int32_t y1, int32_t w0, int32_t w1, uint32_t col,
	      int a)
{
	int64_t dx = x1 - x0, dy = y1 - y0, len = r2_isqrt(dx * dx + dy * dy);
	int32_t p[8];

	if (len == 0)
		return;
	p[0] = x0 + (int32_t)(-dy * w0 / (2 * len));
	p[1] = y0 + (int32_t)(dx * w0 / (2 * len));
	p[2] = x1 + (int32_t)(-dy * w1 / (2 * len));
	p[3] = y1 + (int32_t)(dx * w1 / (2 * len));
	p[4] = x1 - (int32_t)(-dy * w1 / (2 * len));
	p[5] = y1 - (int32_t)(dx * w1 / (2 * len));
	p[6] = x0 - (int32_t)(-dy * w0 / (2 * len));
	p[7] = y0 - (int32_t)(dx * w0 / (2 * len));
	r2_poly(dc, p, 4, col, a);
}

void r2_line(const r2_dc *dc, int32_t x0, int32_t y0, int32_t x1, int32_t y1, int32_t w16, uint32_t col, int a)
{
	r2_taper(dc, x0, y0, x1, y1, w16, w16, col, a);
}

/* A line of w16 through n points, round at each, closed or not; for an opaque a (its pieces overlap). */
void r2_stroke(const r2_dc *dc, const int32_t *xy, int n, int closed, int32_t w16, uint32_t col, int a)
{
	int i;

	for (i = 0; i < n; i++) {
		int j = (i + 1) % n;

		r2_disc(dc, xy[2 * i], xy[2 * i + 1], w16 / 2, col, a);
		if (j || closed)
			r2_line(dc, xy[2 * i], xy[2 * i + 1], xy[2 * j], xy[2 * j + 1], w16, col, a);
	}
}

void r2_arc(const r2_dc *dc, int cx, int cy, int r16, int w16, int32_t a0_d10, int32_t a1_d10, uint32_t col, int a)
{
	int32_t p[2 * POLY_MAX];
	int32_t lo = a0_d10 < a1_d10 ? a0_d10 : a1_d10, hi = a0_d10 < a1_d10 ? a1_d10 : a0_d10;
	int steps = (int)((hi - lo + 19) / 20), i, n = 0;
	int32_t ro = r16 + w16 / 2, ri = r16 - w16 / 2;

	if (steps < 1)
		steps = 1;
	if (steps > POLY_MAX / 2 - 1)
		return;
	for (i = 0; i <= steps; i++) {
		int32_t t = lo + (hi - lo) * i / steps;

		p[2 * n] = cx * 16 + (int32_t)((int64_t)ro * r2_cos(dc->r, t) / 16384);
		p[2 * n + 1] = cy * 16 - (int32_t)((int64_t)ro * r2_sin(dc->r, t) / 16384);
		n++;
	}
	for (i = steps; i >= 0; i--) {
		int32_t t = lo + (hi - lo) * i / steps;

		p[2 * n] = cx * 16 + (int32_t)((int64_t)ri * r2_cos(dc->r, t) / 16384);
		p[2 * n + 1] = cy * 16 - (int32_t)((int64_t)ri * r2_sin(dc->r, t) / 16384);
		n++;
	}
	r2_poly(dc, p, n, col, a);
}

/* Coverage 0..16 of pixel (x, y) by the rounded rectangle [x0, x1) x [y0, y1) of corner radius rad (pixels). */
static int rr_cov(int x, int y, int x0, int y0, int x1, int y1, int rad)
{
	int32_t px = x * 16 + 8, py = y * 16 + 8, r16 = rad * 16;
	int32_t cx = px < x0 * 16 + r16 ? x0 * 16 + r16 : px > x1 * 16 - r16 ? x1 * 16 - r16 : px;
	int32_t cy = py < y0 * 16 + r16 ? y0 * 16 + r16 : py > y1 * 16 - r16 ? y1 * 16 - r16 : py;
	int64_t dx = px - cx, dy = py - cy;
	int32_t c;

	if (x < x0 || x >= x1 || y < y0 || y >= y1)
		return 0;
	if (dx == 0 && dy == 0)
		return 16;
	c = r16 - (int32_t)r2_isqrt(dx * dx + dy * dy) + 8;
	return c < 0 ? 0 : c > 16 ? 16 : (int)c;
}

void r2_rrect(const r2_dc *dc, int x0, int y0, int x1, int y1, int rad, uint32_t col, int a)
{
	int cx0 = x0, cy0 = y0, cx1 = x1, cy1 = y1, x, y;

	col = out_col(dc, col);
	if (a <= 0 || !clip(dc, &cx0, &cy0, &cx1, &cy1))
		return;
	for (y = cy0; y < cy1; y++)
		for (x = cx0; x < cx1; x++) {
			int c = (y >= y0 + rad && y < y1 - rad) || (x >= x0 + rad && x < x1 - rad) ?
				16 : rr_cov(x, y, x0, y0, x1, y1, rad);

			if (c)
				*at(dc, x, y) = over(*at(dc, x, y), col, a * c / 16);
		}
}

void r2_rrect_line(const r2_dc *dc, int x0, int y0, int x1, int y1, int rad, int w, uint32_t col, int a)
{
	int cx0 = x0, cy0 = y0, cx1 = x1, cy1 = y1, x, y, ri = rad > w ? rad - w : 0;

	col = out_col(dc, col);
	if (a <= 0 || !clip(dc, &cx0, &cy0, &cx1, &cy1))
		return;
	for (y = cy0; y < cy1; y++)
		for (x = cx0; x < cx1; x++) {
			int c;

			/* nothing is drawn inside the line: on to its right side, or to the next corner */
			if (y >= y0 + rad && y < y1 - rad && x >= x0 + w && x < x1 - w)
				x = x1 - w;
			else if (y >= y0 + w && y < y1 - w && x >= x0 + rad && x < x1 - rad)
				x = x1 - rad;
			if (x >= cx1)
				break;
			c = rr_cov(x, y, x0, y0, x1, y1, rad) - rr_cov(x, y, x0 + w, y0 + w, x1 - w, y1 - w, ri);
			if (c > 0)
				*at(dc, x, y) = over(*at(dc, x, y), col, a * c / 16);
		}
}

/* ------------------------------------------------------------------ text */

static int digit_cell(const cl_r2 *r, int font)
{
	int c, w = 0;

	for (c = '0'; c <= '9'; c++) {
		int g = r->gidx[font][c];

		if (g >= 0 && cl_fi_glyphs[g].adv64 > w)
			w = cl_fi_glyphs[g].adv64;
	}
	return w;
}

/* The advance of one character in 1/64 pixel, its cell's for a tabular digit. */
static int advance(const cl_r2 *r, int font, int ch, int flags)
{
	int g = ch >= 0 && ch < 128 ? r->gidx[font][ch] : -1;

	if (g < 0)
		return 0;
	if ((flags & TX_TABULAR) && ch >= '0' && ch <= '9')
		return digit_cell(r, font);
	return cl_fi_glyphs[g].adv64;
}

int text_width(const cl_r2 *r, int font, const char *s, int flags)
{
	int w = 0;

	for (; *s; s++)
		w += advance(r, font, (unsigned char)*s, flags);
	return (w + 32) / 64;
}

/* s at (x, y), y the baseline, x its left edge, centre or right edge by flags. Returns the width drawn. */
int text_draw(const r2_dc *dc, int font, int x, int y, const char *s, uint32_t col, int a, int flags)
{
	const cl_r2 *r = dc->r;
	int w = text_width(r, font, s, flags), pen;

	col = out_col(dc, col);
	if ((flags & 3) == TX_CENTRE)
		x -= w / 2;
	else if ((flags & 3) == TX_RIGHT)
		x -= w;
	pen = x * 64;
	for (; *s; s++) {
		int ch = (unsigned char)*s, g = ch < 128 ? r->gidx[font][ch] : -1, adv = advance(r, font, ch, flags);
		const cl_fi_glyph *gl;
		int gx, gy, cx0, cy0, cx1, cy1, i, j;

		if (g < 0)
			continue;
		gl = &cl_fi_glyphs[g];
		gx = (pen + (adv - gl->adv64) / 2 + 32) / 64 + gl->x0;
		gy = y + gl->y0;
		pen += adv;
		cx0 = gx;
		cy0 = gy;
		cx1 = gx + gl->w;
		cy1 = gy + gl->h;
		if (a <= 0 || !clip(dc, &cx0, &cy0, &cx1, &cy1))
			continue;
		for (j = cy0; j < cy1; j++) {
			const uint8_t *src = r->atlas + r->goff[g] + (size_t)(j - gy) * gl->w;

			for (i = cx0; i < cx1; i++) {
				int v = src[i - gx];

				if (v)
					*at(dc, i, j) = over(*at(dc, i, j), col, v == 15 ? a : a * v * 17 / 256);
			}
		}
	}
	return w;
}

/* ------------------------------------------------------------------ the static layer */

static int lerp(int a, int b, int k)
{
	return a + (b - a) * k / CL_R2_ANIM_ONE;
}

r2_cam r2_cam_at(int anim_q)
{
	r2_cam c;

	c.cx = lerp(CAM_M_CX, CAM_A_CX, anim_q);
	c.hor = lerp(CAM_M_HOR, CAM_A_HOR, anim_q);
	c.f = lerp(CAM_M_F, CAM_A_F, anim_q);
	c.h = lerp(CAM_M_H, CAM_A_H, anim_q);
	c.d = lerp(CAM_M_D, CAM_A_D, anim_q);
	c.st = lerp(CAM_M_ST, CAM_A_ST, anim_q);
	c.ct = lerp(CAM_M_CT, CAM_A_CT, anim_q);
	return c;
}

/* The falloffs the background is made of, Q12 (4096 is one), and its colours, three channels of 1/256 level. */
#define Q12 4096
#define EXP_N 1024
#define EXP_STEP 1065385899	/* exp(-1/128), x 2^30 */
#define VIG_N 1024

typedef struct bake {
	int32_t e[EXP_N + 1];		/* exp(-n/128) */
	int32_t vig[VIG_N + 1];		/* the vignette by the square of the distance from the middle, 1/512 */
	int32_t side[CL_R2_W];		/* the scene's weight by column */
	int32_t shade[CL_R2_W];		/* the dials' calm ground */
	int32_t band[CL_R2_W];		/* the horizon's glow */
	int32_t pool[CL_R2_W];		/* the light over the road */
	int32_t gauge[CL_R2_W], ball[CL_R2_W];	/* the soft light under the dials */
} bake;

typedef struct rgb8 {
	int32_t c[3];
} rgb8;

/* exp(-u), u in 1/32768: a table of 1/128 steps with a straight line between. */
static inline int32_t bell(const bake *b, int64_t u)
{
	int64_t i = u >> 8;

	if (u < 0)
		return Q12;
	if (i >= EXP_N)
		return 0;
	return b->e[i] + (int32_t)((b->e[i + 1] - b->e[i]) * (u & 255) / 256);
}

/* exp(-(d / r)^2). */
static inline int32_t bell2(const bake *b, int64_t d, int64_t r)
{
	return bell(b, d * d * 32768 / (r * r));
}

/* 0 up to a, one from b, a smooth step between (Q12). */
static inline int32_t step(int64_t a, int64_t b, int64_t v)
{
	int64_t t = v <= a ? 0 : v >= b ? Q12 : (v - a) * Q12 / (b - a);

	return (int32_t)(t * t / Q12 * (3 * Q12 - 2 * t) / Q12);
}

static inline rgb8 wide(uint32_t col)
{
	rgb8 o;

	o.c[0] = (int32_t)(col >> 16 & 255u) * 256;
	o.c[1] = (int32_t)(col >> 8 & 255u) * 256;
	o.c[2] = (int32_t)(col & 255u) * 256;
	return o;
}

static inline void towards(rgb8 *a, const rgb8 *b, int32_t k)
{
	int i;

	for (i = 0; i < 3; i++)
		a->c[i] += (b->c[i] - a->c[i]) * k / Q12;
}

static inline void add(rgb8 *a, const rgb8 *b, int32_t k)
{
	int i;

	for (i = 0; i < 3; i++)
		a->c[i] += b->c[i] * k / Q12;
}

static inline void scale(rgb8 *a, int32_t k)
{
	int i;

	for (i = 0; i < 3; i++)
		a->c[i] = a->c[i] * k / Q12;
}

static uint32_t hash2(uint32_t x, uint32_t y)
{
	uint32_t h = x * 0x9E3779B1u ^ y * 0x85EBCA77u;

	h ^= h >> 15;
	h *= 0xC2B2AE3Du;
	h ^= h >> 13;
	return h;
}

/* One layout's background: its camera and the few values the two layouts differ in. */
typedef struct look {
	r2_cam cam;
	int sl, sr, side;		/* the scene's full width between these columns, and its weight outside, Q12 */
	int glow_x, shade;		/* the horizon glow's half width; the dials' ground's strength, Q12 */
	int pool_x, pool_y, pool_rx, pool_ry;
	uint32_t horizon, glow;
	int dials;			/* 1: the soft light under the gauge and the G-ball */
	int lines;			/* 1: the road's lines; 0: the road without them, beside the scene's */
} look;

static void bake_init(bake *b, const look *l)
{
	int64_t v = (int64_t)1 << 30;
	int n, x;

	for (n = 0; n <= EXP_N; n++) {
		b->e[n] = (int32_t)((v + (1 << 17)) >> 18);
		v = (v * EXP_STEP + ((int64_t)1 << 29)) >> 30;
	}
	for (n = 0; n <= VIG_N; n++)	/* half a level of the smooth step from 0.55 to 1.25 */
		b->vig[n] = Q12 - step(550, 1250, r2_isqrt((int64_t)n * 1000000 / 512)) / 2;
	for (x = 0; x < CL_R2_W; x++) {
		int32_t in = (int32_t)((int64_t)step(l->sl - 260, l->sl + 140, x) *
				       (Q12 - step(l->sr - 140, l->sr + 260, x)) / Q12);

		b->side[x] = l->side + (Q12 - l->side) * in / Q12;
		b->shade[x] = (Q12 - step(l->sl - 260, l->sl + 40, x) + step(l->sr - 40, l->sr + 260, x)) *
			      l->shade / Q12;
		b->band[x] = bell2(b, x - l->cam.cx, l->glow_x);
		b->pool[x] = bell2(b, x - l->pool_x, l->pool_rx) * 8 / 10;
		b->gauge[x] = l->dials ? bell2(b, x - G_CX, 265) : 0;
		b->ball[x] = l->dials ? bell2(b, x - GB_CX, 180) * 9 / 10 : 0;
	}
}

/* A row of the road plane: what is the same along it. */
typedef struct ground_row {
	int64_t kx;		/* mm across a half pixel, x 256 */
	int32_t z, zp;		/* mm ahead of the ego car's middle, and that or 0 */
	int32_t lamp, flat;	/* the road's light: the pool ahead of the car, and the rest */
	int32_t lane, dash;	/* the lanes' strength, and the broken lines' */
	int32_t cut, fog;	/* the dark far field, the fog */
	int32_t grain;		/* the asphalt's, Q12 */
} ground_row;

static void ground_at(const bake *b, const look *l, int y, ground_row *g)
{
	const r2_cam *c = &l->cam;
	int64_t n2 = 2 * (int64_t)(y - c->hor) + 1, z, zp;

	g->kx = (int64_t)c->h * 16384 * 256 / (n2 * c->ct);
	z = 2 * (int64_t)c->h * c->f * 16384 / (n2 * c->ct) * 16384 / c->ct - c->d - (int64_t)c->h * c->st / c->ct;
	zp = z > 0 ? z : 0;
	g->z = (int32_t)(z < 4000000 ? z : 4000000);
	g->zp = (int32_t)(zp < 4000000 ? zp : 4000000);
	g->lamp = bell2(b, z - 8000, 26000) / 2;
	g->flat = Q12 * 55 / 100 + bell(b, zp * 32768 / 45000) * 45 / 100;
	g->lane = !l->lines ? 0 :
		  (int32_t)((int64_t)bell(b, zp * 32768 / 60000) * (Q12 - step(LANE_CUT0_MM, LANE_CUT1_MM, z)) / Q12 *
			    85 / 100);
	g->dash = ((z % 9000) + 9000) % 9000 < 3000 ? g->lane * 3 / 4 : 0;
	g->cut = step(LANE_CUT0_MM - 4000, LANE_CUT1_MM + 6000, z);
	g->fog = Q12 - bell(b, zp * 32768 / FOG_MM);
	g->grain = bell(b, zp * 32768 / 12000);
}

/* One pixel of it, and in dim the same with no light under the car and the rest of it dimmed. */
static rgb8 ground_px(const bake *b, const look *l, const ground_row *g, int x, uint32_t hash, rgb8 *dim)
{
	int64_t mm = g->kx * (2 * (int64_t)x + 1 - 2 * l->cam.cx) / 256, ax = mm < 0 ? -mm : mm;
	int64_t dx = ax > 620 ? ax - 620 : 0, dz = g->z < 0 ? -(int64_t)g->z : g->z;
	const rgb8 road = wide(C_ROAD), haze = wide(C_HAZE), lane = wide(C_LANE);
	rgb8 o = wide(C_GROUND), glow = { { 0, 0, 0 } };
	int64_t d;
	int32_t k;
	int i;

	towards(&o, &road, Q12 - step(ROAD_HALF_MM + 200, ROAD_HALF_MM + 800, ax));
	scale(&o, g->flat + (int32_t)((int64_t)g->lamp * bell2(b, ax, 9000) / Q12));
	k = ((int32_t)(hash >> 8 & 2047u) - 1024) * g->grain / Q12;	/* four levels of grain, less far ahead */
	o.c[0] += k;
	o.c[1] += k;
	o.c[2] += k;
	d = ax - (ROAD_HALF_MM - 250);
	k = (int32_t)((int64_t)g->lane * (Q12 - step(60, 110, d < 0 ? -d : d)) / Q12);
	d = ax - LANE_MM / 2;
	k += (int32_t)((int64_t)g->dash * (Q12 - step(50, 100, d < 0 ? -d : d)) / Q12);
	if (k)
		towards(&o, &lane, k);
	dz = dz > 1850 ? dz - 1850 : 0;
	d = dx * dx + dz * dz;
	if (d < 4200 * 4200) {	/* the car's shadow on the road, and its light round it: nothing farther out */
		d = r2_isqrt(d);
		k = (bell2(b, d, 220) * 55 + bell2(b, d, 1200) * 28) / 100;
		scale(&o, Q12 - k * 6 / 10);
		glow = wide(l->glow);
		k = (int32_t)((int64_t)bell2(b, d, 1400) * step(0, 900, d) / Q12);
		scale(&glow, k * 53 / 100);
	}
	*dim = o;
	add(&o, &glow, Q12);
	for (i = 0; i < 2; i++) {
		rgb8 *p = i ? dim : &o;

		if (g->cut) {	/* a dark far field: 0.45 of the grey, and 0.012 of full */
			rgb8 dark;

			dark.c[0] = dark.c[1] = dark.c[2] = (p->c[0] + p->c[1] + p->c[2]) / 3 * 45 / 100 + 783;
			towards(p, &dark, g->cut);
		}
		towards(p, &haze, g->fog);
	}
	scale(dim, Q12 * 45 / 100);
	return o;
}

/* The background: the night, the sky, the horizon's glow, the road plane running out to both sides under the dials,
 * the dials' calm ground and soft light, and the vignette. Drawn a pixel at a time with a grain of one level, so that
 * its slow falloffs show no bands. */
static void background(const r2_dc *dc, const r2_dc *dim, const bake *b, const look *l)
{
	const rgb8 top = wide(C_BG_TOP), bot = wide(C_BG_BOT), pool = wide(CL_RGB(0x06, 0x25, 0x30));
	const rgb8 sky_top = wide(C_SKY_TOP), haze = wide(C_HAZE), hor = wide(l->horizon), shade = wide(C_SHADE);
	const rgb8 dial = wide(CL_RGB(0x06, 0x20, 0x2A));
	const int hy = l->cam.hor;
	int x, y, i, n;

	for (y = dc->y0; y < dc->y1; y++) {
		uint32_t *row[2];
		int32_t pool_y = bell2(b, y - l->pool_y, l->pool_ry);
		int32_t band_y = bell2(b, y - hy, 30), wy = step(60, hy - 60, y) * 3 / 4 + Q12 / 4;
		int32_t vy = (int32_t)((int64_t)(y * 2 - 1123) * (y * 2 - 1123) * 512 / (1512 * 1512));
		int32_t gauge_y = bell2(b, y - G_CY, 265), ball_y = bell2(b, y - GB_CY, 180);
		rgb8 night = top, sky = haze;
		ground_row g = { 0 };

		row[0] = at(dc, 0, y);
		row[1] = dim ? at(dim, 0, y) : NULL;
		towards(&night, &bot, y * Q12 / CL_R2_H);
		if (y < hy) {
			int64_t t = y < 72 ? 1000000 : (int64_t)(hy - y) * 1000000 / (hy - 72);

			towards(&sky, &sky_top, (int32_t)((r2_isqrt(t) * 8 * 1000 + 2 * t) * Q12 / 10000000));
		} else {
			ground_at(b, l, y, &g);
		}
		for (x = dc->x0; x < dc->x1; x++) {
			const uint32_t h = hash2((uint32_t)x, (uint32_t)y);
			const int64_t vx = 2 * x - 1919;
			const int32_t vig = (int32_t)(vx * vx * 512 / (2380 * 2380)) + vy;
			const int32_t lamp = gauge_y * b->gauge[x] / Q12 + ball_y * b->ball[x] / Q12;
			const int32_t side = b->side[x] * wy / Q12, band = band_y * b->band[x] / Q12;
			rgb8 base = night, s[2];

			add(&base, &pool, pool_y * b->pool[x] / Q12);
			if (y < hy)
				s[0] = s[1] = sky;
			else
				s[0] = ground_px(b, l, &g, x, h, &s[1]);
			for (n = 0; n < 2 && row[n]; n++) {
				uint32_t out = 0xFF000000u;
				rgb8 o = base;

				add(&s[n], &hor, band);
				towards(&o, &s[n], side);
				towards(&o, &shade, b->shade[x]);
				add(&o, &dial, lamp);
				scale(&o, b->vig[vig < VIG_N ? vig : VIG_N]);
				for (i = 0; i < 3; i++) {
					int32_t c = (o.c[i] + (int32_t)(h & 255u)) >> 8;

					out |= (uint32_t)(c < 0 ? 0 : c > 255 ? 255 : c) << (16 - 8 * i);
				}
				row[n][x] = out_col(dc, out);
			}
		}
	}
}

static void hairline(const r2_dc *dc, int y, int k)
{
	int x;

	for (x = 48; x < CL_R2_W - 48; x++) {
		int d = (x < CL_R2_W / 2 ? x : CL_R2_W - 1 - x) - 48;

		r2_pixel(dc, x, y, C_TEXT3, k * d / (CL_R2_W / 2 - 48));
	}
}

/* A point of the dials' circles: r16 round (cx, cy) at t tenths of a degree anticlockwise from 3 o'clock. */
static void on_circle(const cl_r2 *r, int cx, int cy, int32_t r16, int32_t t, int32_t *p)
{
	p[0] = cx * 16 + (int32_t)((int64_t)r16 * r2_cos(r, t) / 16384);
	p[1] = cy * 16 - (int32_t)((int64_t)r16 * r2_sin(r, t) / 16384);
}

static void gauge_face(const r2_dc *dc)
{
	int32_t p[4];
	char buf[16];
	int i, v;

	for (i = 0; i < G_SEGS; i++)
		r2_arc(dc, G_CX, G_CY, (G_R - G_SEG_H / 2) * 16, G_SEG_H * 16, G_A0 - 50 * i - 8, G_A0 - 50 * i - 42,
		       C_TRACK, 256);
	for (v = 0; v <= G_VMAX; v += 10) {
		int32_t t = G_A0 - v * 25 / 2, len = v % 20 ? 90 : 168;

		on_circle(dc->r, G_CX, G_CY, (G_R - G_SEG_H - 8) * 16, t, p);
		on_circle(dc->r, G_CX, G_CY, (G_R - G_SEG_H - 8) * 16 - len, t, p + 2);
		r2_line(dc, p[0], p[1], p[2], p[3], v % 20 ? 26 : 42, v % 20 ? C_TEXT3 : C_TEXT2, 256);
		if (v % 20)
			continue;
		on_circle(dc->r, G_CX, G_CY, G_NUM_R * 16, t, p);
		snprintf(buf, sizeof buf, "%d", v);
		text_draw(dc, F_T22, (p[0] + 8) / 16, (p[1] + 8) / 16 + 8, buf, C_TEXT2, 256, TX_CENTRE | TX_TABULAR);
	}
	text_draw(dc, F_T22, G_CX, G_CY + 84, "km/h", C_TEXT2, 256, TX_CENTRE);
}

static void right_face(const r2_dc *dc)
{
	/* the rings at 1 and 2.5 m/s^2 on the square-root scale, GB_R x sqrt(a / 5); the outer ring stands at 5 */
	static const int ring[2] = { GB_R * 447 / 1000, GB_R * 707 / 1000 };
	int i;

	r2_disc(dc, GB_CX * 16, GB_CY * 16, GB_R * 16, C_GLASS, 90);
	for (i = 0; i < 2; i++)
		r2_ring(dc, GB_CX * 16, GB_CY * 16, ring[i] * 16 - 12, ring[i] * 16 + 12, C_TEXT3, 130);
	r2_line(dc, (GB_CX - GB_R + 14) * 16, GB_CY * 16, (GB_CX + GB_R - 14) * 16, GB_CY * 16, 24, C_TEXT3, 154);
	r2_line(dc, GB_CX * 16, (GB_CY - GB_R + 14) * 16, GB_CX * 16, (GB_CY + GB_R - 14) * 16, 24, C_TEXT3, 154);
	for (i = 0; i < 72; i++)
		r2_arc(dc, GB_CX, GB_CY, (GB_R + 11) * 16, 12 * 16, 50 * i + 12, 50 * i + 38, C_TRACK, 256);
	text_draw(dc, F_T17, GB_CX + ring[0] * 71 / 100 + 4, GB_CY - ring[0] * 71 / 100 - 4, "1", C_TEXT3, 256,
		  TX_LEFT);
	text_draw(dc, F_T17, GB_CX + ring[1] * 71 / 100 + 4, GB_CY - ring[1] * 71 / 100 - 4, "2.5", C_TEXT3, 256,
		  TX_LEFT);
	text_draw(dc, F_T17, GB_CX + GB_R * 71 / 100 + 6, GB_CY - GB_R * 71 / 100 - 6, "5", C_TEXT3, 256, TX_LEFT);
	text_draw(dc, F_L18, GB_CX, GB_CY - GB_R - 42, "ACCELERATION", C_LABEL, 256, TX_CENTRE);
	text_draw(dc, F_L16, GB_CX - GB_VALUE_DX, GB_LABEL_Y, "LONG", C_LABEL, 256, TX_CENTRE);
	text_draw(dc, F_L16, GB_CX + GB_VALUE_DX, GB_LABEL_Y, "LAT", C_LABEL, 256, TX_CENTRE);
	text_draw(dc, F_T17, GB_CX, GB_VALUE_Y, "m/s\x05", C_TEXT2, 256, TX_CENTRE);
	text_draw(dc, F_L16, ST_CX, ST_LABEL_Y, "STEER", C_LABEL, 256, TX_CENTRE);
	r2_arc(dc, ST_CX, ST_CY, ST_R * 16, 5 * 16, 300, 1500, C_TRACK, 256);
	r2_line(dc, ST_CX * 16, (ST_CY - ST_R - 8) * 16, ST_CX * 16, (ST_CY - ST_R + 10) * 16, 32, C_TEXT2, 256);
	for (i = 0; i < 4; i++)
		text_draw(dc, F_G30, GEAR_X, GEAR_Y0 + GEAR_STEP * i + 11,
			  i == 0 ? "P" : i == 1 ? "R" : i == 2 ? "N" : "D", C_TEXT3, 256, TX_CENTRE);
}

static void strip_face(const r2_dc *dc)
{
	r2_rrect(dc, SL_BAR_X - 2, SL_BAR_Y0, SL_BAR_X + 2, SL_BAR_Y1, 2, C_TRACK, 256);
	text_draw(dc, F_T17, STRIP_L_X, SL_SPEED_Y + 36, "km/h", C_TEXT2, 256, TX_CENTRE);
	r2_disc(dc, STRIP_R_X * 16, SR_BALL_Y * 16, SR_BALL_R * 16, C_GLASS, 90);
	r2_ring(dc, STRIP_R_X * 16, SR_BALL_Y * 16, SR_BALL_R * 16 - 13, SR_BALL_R * 16 + 13, C_TEXT3, 256);
	text_draw(dc, F_L14, STRIP_R_X, SR_LABEL_Y, "STEER", C_LABEL, 256, TX_CENTRE);
}

/* ------------------------------------------------------------------ the telltales' shapes */

void r2_arrow(const r2_dc *dc, int side, int k, int filled, uint32_t col, int a)
{
	/* a stem and a head of 54 pixels, in 1/100 of them; k scales it, in percent */
	static const int8_t shape[14] = { 50, 0, -15, 50, -15, 22, -50, 22, -50, -22, -15, -22, -15, -50 };
	int32_t p[14];
	int i, cx = side < 0 ? TT_LEFT_X : TT_RIGHT_X;

	for (i = 0; i < 7; i++) {
		p[2 * i] = cx * 16 + side * shape[2 * i] * 54 * 16 * k / 10000;
		p[2 * i + 1] = TT_Y * 16 + shape[2 * i + 1] * 54 * 16 * k / 10000;
	}
	if (filled)
		r2_poly(dc, p, 7, col, a);
	else
		r2_stroke(dc, p, 7, 1, 35, col, a);
}

void r2_triangle(const r2_dc *dc, uint32_t col, int a)
{
	const int32_t out[6] = { TT_WARN_X * 16, (TT_Y - 31) * 16, (TT_WARN_X + 31) * 16, (TT_Y + 22) * 16,
				 (TT_WARN_X - 31) * 16, (TT_Y + 22) * 16 };
	const int32_t in[6] = { TT_WARN_X * 16, (TT_Y - 14) * 16, (TT_WARN_X + 14) * 16, (TT_Y + 10) * 16,
				(TT_WARN_X - 14) * 16, (TT_Y + 10) * 16 };

	r2_stroke(dc, out, 3, 1, 6 * 16, col, a);
	r2_stroke(dc, in, 3, 1, 4 * 16, col, a);
}

/* The cluster-fault telltale: a display with an exclamation mark. */
void r2_fault(const r2_dc *dc, uint32_t col)
{
	r2_rrect(dc, TT_FAULT_X - 28, TT_Y - 20, TT_FAULT_X + 28, TT_Y + 20, 6, col, 256);
	r2_rrect(dc, TT_FAULT_X - 18, TT_Y + 20, TT_FAULT_X + 18, TT_Y + 25, 2, col, 256);
	r2_line(dc, TT_FAULT_X * 16, (TT_Y - 13) * 16, TT_FAULT_X * 16, (TT_Y + 5) * 16, 74, C_INK, 256);
	r2_disc(dc, TT_FAULT_X * 16, (TT_Y + 11) * 16, 45, C_INK, 256);
}

/* The amber faults' telltale: an i in a square. */
void r2_info(const r2_dc *dc, uint32_t col)
{
	r2_rrect_line(dc, TT_AMBER_X - 20, TT_Y - 20, TT_AMBER_X + 20, TT_Y + 20, 6, 3, col, 256);
	text_draw(dc, F_B24, TT_AMBER_X, TT_Y + 9, "i", col, 256, TX_CENTRE);
}

/* A shape's n points, in pixels from (cx, TT_Y), as one line of w16. */
static void shape(const r2_dc *dc, int cx, const int8_t (*xy)[2], int n, int closed, int32_t w16, uint32_t col)
{
	int32_t p[2 * 12];
	int i;

	for (i = 0; i < n; i++) {
		p[2 * i] = (cx + xy[i][0]) * 16;
		p[2 * i + 1] = (TT_Y + xy[i][1]) * 16;
	}
	r2_stroke(dc, p, n, closed, w16, col, 256);
}

/* The high beam (UN R121, Table 1, item 3): the lamp and five level lines. The front fog lamps (item 7): the lamp and
 * three lines falling to the left, a wavy line across them. */
void r2_lamps(const r2_dc *dc, uint32_t beam, uint32_t fog)
{
	static const int8_t lamp[12][2] = { { -4, -18 }, { 6, -18 }, { 16, -15 }, { 23, -9 }, { 26, 0 }, { 23, 9 }, { 16, 15 },
					    { 6, 18 }, { -4, 18 }, { -7, 9 }, { -8, 0 }, { -7, -9 } };
	static const int8_t wave[9][2] = { { -23, -20 }, { -21, -15 }, { -23, -10 }, { -26, -5 }, { -26, 0 }, { -23, 5 },
					   { -22, 10 }, { -24, 15 }, { -26, 20 } };
	int i;

	shape(dc, TT_BEAM_X, lamp, 12, 1, 60, beam);
	for (i = -2; i <= 2; i++)
		r2_line(dc, (TT_BEAM_X - 38) * 16, (TT_Y + 8 * i) * 16, (TT_BEAM_X - 14) * 16, (TT_Y + 8 * i) * 16, 48,
			beam, 256);
	shape(dc, TT_FOG_X, lamp, 12, 1, 60, fog);
	for (i = -1; i <= 1; i++)
		r2_line(dc, (TT_FOG_X - 36) * 16, (TT_Y + 11 * i + 5) * 16, (TT_FOG_X - 13) * 16, (TT_Y + 11 * i - 5) * 16,
			48, fog, 256);
	shape(dc, TT_FOG_X, wave, 9, 0, 48, fog);
}

/* The SIM pill. A telltale that is off has no place drawn: it gives no light (UN R121, 5.3.5). */
static void sim_pill(const r2_dc *dc)
{
	r2_rrect_line(dc, SIM_X0, TT_Y - 22, SIM_X1, TT_Y + 22, 22, 2, C_ACCENT, 190);
	text_draw(dc, F_L18, (SIM_X0 + SIM_X1) / 2, TT_Y + 7, "SIM", C_ACCENT, 190, TX_CENTRE);
}

/* ------------------------------------------------------------------ the layout's progress */

static int ramp(int v, int lo, int hi)
{
	return v <= lo ? 0 : v >= hi ? 1000 : (v - lo) * 1000 / (hi - lo);
}

int r2_gauge_k(int anim_q)
{
	return 1000 - ramp(anim_q, 0, 700);
}

int r2_right_k(int anim_q)
{
	return 1000 - ramp(anim_q, 200, 1000);
}

int r2_strip_k(int anim_q)
{
	return ramp(anim_q, 667, 1000);
}

static void static_parts(const r2_dc *dc, int a)
{
	hairline(dc, TT_HAIR, 150);
	hairline(dc, STATUS_HAIR, 110);
	sim_pill(dc);
	if (a) {
		strip_face(dc);
	} else {
		gauge_face(dc);
		right_face(dc);
	}
}

void r2_static_draw(const r2_dc *dc, const r2_dc *dim, int a, int lines)
{
	look l;
	bake b;

	/* the renderer is never a const object: only its draws take it const */
	((cl_r2 *)dc->r)->static_draws++;
	l.cam = r2_cam_at(a ? CL_R2_ANIM_ONE : 0);
	l.sl = a ? 260 : 700;
	l.sr = a ? 1660 : 1330;
	l.side = a ? Q12 * 55 / 100 : Q12 * 30 / 100;
	l.glow_x = a ? 700 : 330;
	l.shade = a ? Q12 * 45 / 100 : Q12 * 60 / 100;
	l.pool_x = a ? 960 : 1000;
	l.pool_y = a ? 360 : 340;
	l.pool_rx = a ? 1300 : 760;
	l.pool_ry = a ? 300 : 220;
	l.horizon = a ? C_HORIZON_A : C_HORIZON;
	l.glow = a ? C_AUTO : C_ACCENT;
	l.dials = !a;
	l.lines = lines;
	bake_init(&b, &l);
	background(dc, dim, &b, &l);
	static_parts(dc, a);
	if (dim)
		static_parts(dim, a);
}

/* ------------------------------------------------------------------ the gauge's field table */

int r2_init_field(cl_r2 *r)
{
	const int n = 2 * G_BOX;
	int x, y;

	r->field = malloc(sizeof *r->field * (size_t)n * (size_t)n);
	if (!r->field)
		return -1;
	for (y = 0; y < n; y++)
		for (x = 0; x < n; x++) {
			r2_field *f = &r->field[(size_t)y * (size_t)n + (size_t)x];
			int32_t dx = 2 * (x - G_BOX) + 1, dy = 2 * (G_BOX - y) - 1;	/* half pixels, y up */
			int32_t d16 = (int32_t)r2_isqrt(((int64_t)dx * dx + (int64_t)dy * dy) * 64);
			int32_t ax = dx < 0 ? -dx : dx, ay = dy < 0 ? -dy : dy, in16 = (G_R - G_SEG_H) * 16, e;
			int32_t t, lo = 0, hi = 900;

			f->ang = 0;
			f->kind = R2_FIELD_NONE;
			f->soft = 0;
			if (d16 > (G_R + 18) * 16 || d16 < G_R * 8)
				continue;
			while (lo < hi) {	/* the first quadrant's angle: the largest with a tangent <= ay / ax */
				t = (lo + hi + 1) / 2;
				if ((int64_t)r->sinq[t] * ax <= (int64_t)r->sinq[900 - t] * ay)
					lo = t;
				else
					hi = t - 1;
			}
			t = dx >= 0 ? (dy >= 0 ? lo : 3600 - lo) : (dy >= 0 ? 1800 - lo : 1800 + lo);
			t = (G_A0 - t + 3600) % 3600;	/* clockwise from 0 km/h */
			if (t >= 3000)
				continue;
			f->ang = (uint16_t)t;
			if (d16 < in16) {	/* the sweep, from half the radius out to the segments */
				e = (d16 - G_R * 8) * 1000 / (in16 - 4 * 16 - G_R * 8);
				e = e > 1000 ? 1000 : e;
				f->kind = R2_FIELD_SWEEP;
				f->soft = (uint8_t)(e * e / 1000 * (3000 - 2 * e) / 1000 * 255 / 1000);
				continue;
			}
			f->kind = R2_FIELD_BAND;
			e = 18 * 16 - (d16 > G_R * 16 ? d16 - G_R * 16 : 0);	/* the glow, less farther out */
			f->soft = (uint8_t)(e * e / (18 * 16) * 70 / (18 * 16));
			/* the segment's coverage: across the band, and along it, 5 degrees each, 0.8 off each end */
			e = G_R * 16 - d16 + 8 < d16 - in16 + 8 ? G_R * 16 - d16 + 8 : d16 - in16 + 8;
			t = t % 50;
			t = (t < 25 ? t - 8 : 42 - t) * 6 + 8;	/* a tenth of a degree is 6/16 pixel at G_R */
			e = e < 0 ? 0 : e > 16 ? 16 : e;
			t = t < 0 ? 0 : t > 16 ? 16 : t;
			if (e * t * 255 / 256 > f->soft)
				f->soft = (uint8_t)(e * t * 255 / 256);
		}
	return 0;
}

/* The gauge's lit part: every segment the needle has passed, brighter towards it, their glow, and the sweep behind the
 * needle. One pass over the table's box; nothing is computed of a pixel but its blend. place is the needle's. */
void r2_field_draw(const r2_dc *dc, int32_t place, int a)
{
	const int n = 2 * G_BOX, lit = (int)(place / 50);	/* whole segments behind the needle */
	const uint32_t acc = out_col(dc, dc->acc), mid = r2_mix(C_LIT_MID, C_AUTO_MID, dc->acc == C_ACCENT ? 0 : 1000);
	const uint32_t hot = r2_mix(dc->acc, C_NEEDLE, 120);
	uint32_t grad[G_SEGS];
	uint8_t sweep[950];
	int i, x, y, x0 = G_CX - G_BOX, y0 = G_CY - G_BOX, x1 = G_CX + G_BOX, y1 = G_CY + G_BOX;

	if (place <= 0 || !clip(dc, &x0, &y0, &x1, &y1))
		return;
	for (i = 0; i < lit && i < G_SEGS; i++) {
		int t = (2 * i + 1) * 500 / lit;

		grad[i] = out_col(dc, t < 500 ? r2_mix(C_LIT_FROM, mid, 2 * t) :
				      r2_mix(mid, hot, t > 800 ? 1000 : (t - 500) * 10 / 3));
	}
	for (i = 0; i < 950; i++)	/* the sweep by the angle behind the needle: it ends at 95 degrees */
		sweep[i] = (uint8_t)((950 - i) * (950 - i) / 950 * 240 / 950);
	for (y = y0; y < y1; y++) {
		const r2_field *f = dc->r->field + (size_t)(y - G_CY + G_BOX) * (size_t)n;
		uint32_t *p = at(dc, 0, y);

		for (x = x0; x < x1; x++) {
			const r2_field q = f[x - G_CX + G_BOX];
			const int behind = (int)place - q.ang;

			if (behind <= 0 || q.kind == R2_FIELD_NONE)
				continue;
			if (q.kind == R2_FIELD_SWEEP) {
				if (behind < 950)
					p[x] = over(p[x], acc, a * q.soft * sweep[behind] >> 16);
				continue;
			}
			if (q.ang / 50 >= lit)
				continue;
			p[x] = over(p[x], grad[q.ang / 50], a * q.soft >> 8);
		}
	}
}

/* ------------------------------------------------------------------ the ego car */

/* One plane of a picture: n bytes out of the run-length code in [at, end); 0 when it is exactly n. */
static int unpack(uint8_t *out, size_t n, uint32_t at_, uint32_t end)
{
	size_t k = 0;

	while (at_ < end) {
		unsigned c = cl_car_data[at_++];
		size_t run = c < 128 ? c + 1u : c - 125u;

		if (k + run > n || at_ + (c < 128 ? run : 1u) > end)
			return -1;
		if (c < 128) {
			memcpy(out + k, cl_car_data + at_, run);
			at_ += (uint32_t)run;
		} else {
			memset(out + k, cl_car_data[at_++], run);
		}
		k += run;
	}
	return k == n ? 0 : -1;
}

/* The outline round a car: bright for two pixels from its body, then falling off to nothing at R2_RIM. */
static int car_rim(r2_car *c)
{
	const int w = c->w + R2_RIM, h = c->h + 2 * R2_RIM, far = 5 * (R2_RIM + 2);
	int *d = malloc(sizeof *d * (size_t)w * (size_t)h), x, y, pass;

	c->rim = malloc((size_t)w * (size_t)h);
	if (!d || !c->rim) {
		free(d);
		return -1;
	}
	for (y = 0; y < h; y++)
		for (x = 0; x < w; x++) {
			int px = x - R2_RIM, py = y - R2_RIM;

			d[y * w + x] = px >= 0 && py >= 0 && py < c->h && c->px[py * c->w + px] >> 24 >= 128u ? 0 : far;
		}
	for (pass = 0; pass < 2; pass++)	/* the distance to the body, 5 a pixel and 7 a diagonal */
		for (y = 0; y < h; y++)
			for (x = 0; x < w; x++) {
				int q = pass ? h - 1 - y : y, p = pass ? w - 1 - x : x, s = pass ? 1 : -1, i;
				int *o = &d[q * w + p], v;

				if (p + s >= 0 && p + s < w && (v = o[s] + 5) < *o)
					*o = v;
				for (i = -1; i <= 1; i++)
					if (q + s >= 0 && q + s < h && p + i >= 0 && p + i < w &&
					    (v = o[s * w + i] + (i ? 7 : 5)) < *o)
						*o = v;
			}
	for (y = 0; y < h; y++)
		for (x = 0; x < w; x++) {
			int v = d[y * w + x], e = far - 10 - v;

			c->rim[y * w + x] = (uint8_t)(v == 0 ? 0 : v <= 12 ? 255 :
						     e > 0 ? 110 * e * e / ((far - 22) * (far - 22)) : 0);
		}
	free(d);
	return 0;
}

int r2_init_cars(cl_r2 *r)
{
	int k;

	for (k = 0; k < CL_CAR_PICTURES; k++) {
		const cl_car_picture *p = &cl_car_pictures[k];
		size_t n = (size_t)p->w * (size_t)p->h, i;
		uint8_t *planes = malloc(2 * n);
		r2_car *c = &r->car[k];

		c->w = p->w;
		c->h = p->h;
		c->y0 = p->y0;
		c->px = malloc(sizeof *c->px * n);
		if (!planes || !c->px || unpack(planes, n, p->colour, p->alpha) != 0 ||
		    unpack(planes + n, n, p->alpha, p->end) != 0) {
			free(planes);
			return -1;
		}
		for (i = 0; i < n; i++) {
			uint32_t col = cl_car_pal[planes[i]];

			col = r->swap ? swap_rb(col) : col;
			c->px[i] = (col & 0xFFFFFFu) | (uint32_t)planes[n + i] << 24;
		}
		free(planes);
		if (car_rim(c) != 0)
			return -1;
	}
	return 0;
}

void r2_free_cars(cl_r2 *r)
{
	int k;

	for (k = 0; k < CL_CAR_PICTURES; k++) {
		free(r->car[k].px);
		free(r->car[k].rim);
	}
}

int r2_car_place(const cl_r2 *r, int anim_q, int *cx, int *y0)
{
	const int k = anim_q < CL_R2_ANIM_ONE / 2 ? 0 : 1;

	/* the car's foot moves between the layouts; the picture changes half way */
	*cx = lerp(CAM_M_CX, CAM_A_CX, anim_q);
	*y0 = lerp(CAM_M_HOR + r->car[0].y0 + r->car[0].h, CAM_A_HOR + r->car[1].y0 + r->car[1].h, anim_q) -
	      r->car[k].h;
	return k;
}

void r2_car_draw(const r2_dc *dc, int anim_q, int dim, int outline)
{
	int cx, top, x, y, x0, x1, y0, y1;
	const r2_car *c = &dc->r->car[r2_car_place(dc->r, anim_q, &cx, &top)];
	const uint32_t amber = out_col(dc, C_EDGE_AMBER);

	if (outline > 0) {
		const int w = c->w + R2_RIM;

		x0 = cx - w;
		x1 = cx + w;
		y0 = top - R2_RIM;
		y1 = top + c->h + R2_RIM;
		if (clip(dc, &x0, &y0, &x1, &y1))
			for (y = y0; y < y1; y++) {
				const uint8_t *src = c->rim + (size_t)(y - top + R2_RIM) * (size_t)w;
				uint32_t *p = at(dc, 0, y);

				for (x = x0; x < x1; x++) {
					int v = src[x < cx ? x - cx + w : cx + w - 1 - x];

					if (v)
						p[x] = over(p[x], amber, outline * v / 255);
				}
			}
	}
	x0 = cx - c->w;
	x1 = cx + c->w;
	y0 = top;
	y1 = top + c->h;
	if (!clip(dc, &x0, &y0, &x1, &y1))
		return;
	for (y = y0; y < y1; y++) {
		const uint32_t *src = c->px + (size_t)(y - top) * (size_t)c->w;
		uint32_t *p = at(dc, 0, y);

		for (x = x0; x < x1; x++) {
			uint32_t v = src[x < cx ? x - cx + c->w : cx + c->w - 1 - x], a = v >> 24;

			if (!a)
				continue;
			v |= 0xFF000000u;
			if (dim < 1000)
				v = r2_dim(v, dim);
			p[x] = over(p[x], v, (int)(a + (a >> 7)));
		}
	}
}
