/*
 * cl_r2.c -- the renderer v2's frame: the view drawn over the static layer, whole or by the layout's dirty rectangles
 * (sdv/cluster; cl_r2.h says what is drawn and why a dirty frame equals a whole one).
 *
 * Integer C99 only; no clock, socket, signal or Screen call, and no allocation after cl_r2_create. A whole frame is the
 * static layer (cl_r2_static.c, drawn at cl_r2_create) copied, and every part of the frame drawn once over it, clipped
 * to the design box; between the two layouts the copy is a cross-fade of the two static layers at anim_q. A dirty frame
 * restores each rectangle of the layout in turn from the static layer and draws every part again clipped to it. The two
 * agree only while nothing drawn per frame lies outside the layout's rectangles: the rectangles below are drawn to hold
 * every part at every value the parts clamp to, and the tests hold dirty frames to whole ones over the script and the
 * values' edges.
 */
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "cl_r2.h"
#include "cl_r2_layout.h"

/* The layouts' rectangles (design pixels): the telltale row, the status bar, the two edges, then the layout's own. */
static const cl_r2_rect rects_m[] = {
	{ 0, 0, CL_R2_W, 108 }, { 0, 1020, CL_R2_W, CL_R2_H }, { 0, 108, EDGE_W, 1020 },
	{ CL_R2_W - EDGE_W, 108, CL_R2_W, 1020 },
	{ 88, 358, 574, 884 },		/* the gauge, its notch and its BACKUP tag */
	{ SCENE_M_X0, SCENE_Y0, SCENE_M_X1, SCENE_Y1 },	/* the scene */
	{ 1408, 288, 1792, 924 },	/* the G-ball's ring, dot and glow, Long, Lat, steering */
	{ 1784, 310, 1894, 720 }	/* PRND, its em dash, the number and its BACKUP tag; the edge strip goes on */
};
static const cl_r2_rect rects_a[] = {
	{ 0, 0, CL_R2_W, 108 }, { 0, 1020, CL_R2_W, CL_R2_H }, { 0, 108, EDGE_W, 1020 },
	{ CL_R2_W - EDGE_W, 108, CL_R2_W, 1020 },
	{ 18, 400, 220, 740 },		/* the speed strip */
	{ SCENE_A_X0, SCENE_Y0, SCENE_A_X1, SCENE_Y1 },	/* the scene */
	{ 1740, 390, CL_R2_W, 780 }	/* the gear and values strip */
};
#define N_RECTS_M ((int)(sizeof rects_m / sizeof rects_m[0]))
#define N_RECTS_A ((int)(sizeof rects_a / sizeof rects_a[0]))

/* The built-in massing beside the road: left edge (mm from the lane's centre), distance (mm from the camera), width,
 * depth and height (mm); far ones first. */
static const int32_t buildings[][5] = {
	{ -18000, 110000, 8000, 20000, 30000 }, { 12000, 100000, 9000, 22000, 34000 },
	{ -20000, 80000, 10000, 20000, 18000 }, { 10000, 74000, 12000, 16000, 16000 },
	{ -19000, 52000, 8000, 16000, 22000 }, { 11000, 46000, 8000, 18000, 26000 },
	{ -21000, 30000, 9000, 14000, 14000 }, { 10000, 26000, 10000, 12000, 12000 }
};

typedef struct car_shape {
	int32_t w, len, h1, h2, cab0, cab1;
	uint32_t rear, top, glass;
} car_shape;

static const car_shape car_s = { 1850, 4500, 850, 1400, 1200, 3100, C_CAR_DARK, C_CAR, C_GLASS_CAR };
static const car_shape bike_s = { 700, 1900, 1000, 1650, 500, 1400, C_CAR_DARK, C_RIDER, C_RIDER };

/* ------------------------------------------------------------------ helpers */

static int lerp(int a, int b, int k)
{
	return a + (b - a) * k / CL_R2_ANIM_ONE;
}

static int clampi(int v, int lo, int hi)
{
	return v < lo ? lo : v > hi ? hi : v;
}

/* The accent: turquoise in the autopilot layout, cyan in the manual one, faded between them while the drive state is
 * autopilot or takeover 1 (the return animation); cyan in manual and takeover 2 at every anim_q. */
static uint32_t accent_at(const cl_view *v, int anim)
{
	return v->drive == CL_V_DRIVE_AUTO || v->drive == CL_V_DRIVE_TO1 ? r2_mix(C_ACCENT, C_AUTO, anim) : C_ACCENT;
}

static int live(const cl_view *v)
{
	return v->source == CL_V_SRC_PRIMARY || v->source == CL_V_SRC_BACKUP;
}

static int has(const cl_view *v, unsigned f)
{
	return live(v) && (v->valid & f) != 0;
}

/* The layout the view is drawn in: NO DATA and the bulb check have the manual one, dimmed, whatever anim_q says. */
static int anim_of(const cl_view *v, int anim_q)
{
	return live(v) ? anim_q : 0;
}

/* The hazard's blink: lit for the first half of each cycle of CL_HAZARD_BLINK_MHZ, from t_ms 0. */
static int blink_lit(uint64_t t_ms)
{
	return (uint64_t)CL_HAZARD_BLINK_MHZ * (t_ms % 2000u) % 1000000u < 500000u;
}

static int qm_drawn(const cl_view *v, int level)
{
	return v->source == CL_V_SRC_PRIMARY && v->qm == 1 && level > 0;
}

/* The chip's text, or NULL. */
static const char *chip_text(const cl_view *v)
{
	if (!live(v))
		return NULL;
	switch (v->chip) {
	case CL_V_CHIP_E01:
		return "CL-E01 USING BACKUP";
	case CL_V_CHIP_E05:
		return "CL-E05 SOURCES DISAGREE";
	case CL_V_CHIP_E02:
		return "CL-E02 REJECTED, USING BACKUP";
	case CL_V_CHIP_E03_AUTOPILOT:
		return "CL-E03 ASSISTANCE UNKNOWN";
	case CL_V_CHIP_E03:
		return "CL-E03 VALUES MISSING";
	default:
		return NULL;
	}
}

/* The em dash of a value that is not there, at (x, y) as text_draw takes them, and beside it a small amber mark when
 * e03 names the field: at its right, or at its left where the dash ends at the right. */
static void draw_dash(const r2_dc *dc, const cl_view *v, unsigned field, int font, int x, int y, int a, int flags)
{
	int up = font == F_D76 ? 18 : font == F_V42 ? 8 : 0;	/* the mark's baseline over the dash's */
	int w = text_draw(dc, font, x, y, "\x03", C_TEXT2, a, flags);

	if (!live(v) || !(v->e03 & field))
		return;
	if (flags == TX_RIGHT)
		text_draw(dc, F_L18, x - w - 5, y - up, "!", C_AMBER, a, TX_RIGHT);
	else
		text_draw(dc, F_L18, x + (flags == TX_CENTRE ? w / 2 : w) + 5, y - up, "!", C_AMBER, a, TX_LEFT);
}

/* The point for (ax, ay) cm/s^2 in a ball of radius r round (cx, cy), on the square-root scale: r at 5 m/s^2 and past
 * it. */
static void ball_xy(int cx, int cy, int r, int32_t ax, int32_t ay, int *x, int *y)
{
	int64_t m = r2_isqrt((int64_t)ax * ax + (int64_t)ay * ay), rp;

	if (m == 0) {
		*x = cx;
		*y = cy;
		return;
	}
	rp = (int64_t)r * r2_isqrt((m > 500 ? 500 : m) * 1000000 / 500) / 1000;
	*x = cx - (int)(ay * rp / m);
	*y = cy - (int)(ax * rp / m);
}

static void gball_xy(int32_t ax, int32_t ay, int *x, int *y)
{
	ball_xy(GB_CX, GB_CY, GB_R, ax, ay, x, y);
}

/* How deep the point (y, z) lies before the camera (cl_r2_layout.h), at least 1 mm. */
static int64_t depth(const r2_cam *c, int32_t y, int32_t z)
{
	int64_t d = ((int64_t)z * c->ct - (int64_t)(y - c->h) * c->st) / 16384;

	return d < 1 ? 1 : d;
}

static void proj(const r2_cam *c, int32_t x, int32_t y, int32_t z, int32_t *p)
{
	int64_t d = depth(c, y, z), up = ((int64_t)(y - c->h) * c->ct + (int64_t)z * c->st) / 16384;

	p[0] = c->cx * 16 + (int32_t)((int64_t)c->f * x * 16 / d);
	p[1] = c->hor * 16 + (int32_t)((int64_t)c->f * 16 * c->st / c->ct - (int64_t)c->f * up * 16 / d);
}

/* A quad of four points (x, y, z) in mm. */
static void quad(const r2_dc *dc, const r2_cam *c, const int32_t *q, uint32_t col, int a)
{
	int32_t p[8];
	int i;

	for (i = 0; i < 4; i++) {
		if (depth(c, q[3 * i + 1], q[3 * i + 2]) < 1000)
			return;
		proj(c, q[3 * i], q[3 * i + 1], q[3 * i + 2], p + 2 * i);
	}
	r2_poly(dc, p, 4, col, a);
}

static void fmt_tenths(char *buf, size_t n, int32_t v, const char *unit)
{
	int32_t t = (v < 0 ? -v : v);

	snprintf(buf, n, "%s%ld.%ld%s", v > 0 ? "+" : v < 0 ? "\x04" : "", (long)(t / 10), (long)(t % 10), unit);
}

/* ------------------------------------------------------------------ the QM layer */

static void draw_car(const r2_dc *dc, const r2_cam *c, const car_shape *s, int32_t x, int32_t z0, int flat,
		     int brackets)
{
	int32_t q[12], p[2];
	int32_t hw = s->w / 2, tw = s->w * 46 / 100, gw = s->w * 42 / 100, rw = s->w * 34 / 100, zm = z0 + s->len / 2;
	uint32_t top = flat ? s->rear : s->top;
	int rx;

	if (z0 < 2000)
		return;
	proj(c, x, 0, zm, p);
	rx = (int)((int64_t)c->f * s->w * 7 / 10 / zm);
	r2_glow(dc, p[0] / 16, p[1] / 16, rx, rx / 4 + 1, 0xFF000000u, 160);
	q[0] = x - hw, q[1] = 150, q[2] = z0;
	q[3] = x + hw, q[4] = 150, q[5] = z0;
	q[6] = x + hw, q[7] = s->h1, q[8] = z0;
	q[9] = x - hw, q[10] = s->h1, q[11] = z0;
	quad(dc, c, q, s->rear, 256);
	q[0] = x - hw, q[1] = s->h1, q[2] = z0;
	q[3] = x + hw, q[4] = s->h1, q[5] = z0;
	q[6] = x + tw, q[7] = s->h1, q[8] = z0 + s->len;
	q[9] = x - tw, q[10] = s->h1, q[11] = z0 + s->len;
	quad(dc, c, q, top, 256);
	q[0] = x - gw, q[1] = s->h1, q[2] = z0 + s->cab0;
	q[3] = x + gw, q[4] = s->h1, q[5] = z0 + s->cab0;
	q[6] = x + rw, q[7] = s->h2, q[8] = z0 + s->cab0 + 500;
	q[9] = x - rw, q[10] = s->h2, q[11] = z0 + s->cab0 + 500;
	quad(dc, c, q, flat ? s->rear : s->glass, 256);
	q[0] = x - rw, q[1] = s->h2, q[2] = z0 + s->cab0 + 500;
	q[3] = x + rw, q[4] = s->h2, q[5] = z0 + s->cab0 + 500;
	q[6] = x + rw, q[7] = s->h2, q[8] = z0 + s->cab1;
	q[9] = x - rw, q[10] = s->h2, q[11] = z0 + s->cab1;
	quad(dc, c, q, top, 256);
	if (flat)
		return;
	if (s->w > 1000) {
		int side;

		for (side = -1; side <= 1; side += 2) {
			int32_t a0 = x + side * (hw - 80), a1 = x + side * (hw - 420);

			q[0] = a0, q[1] = 640, q[2] = z0;
			q[3] = a1, q[4] = 640, q[5] = z0;
			q[6] = a1, q[7] = 780, q[8] = z0;
			q[9] = a0, q[10] = 780, q[11] = z0;
			quad(dc, c, q, C_TAIL, 230);
		}
	}
	if (brackets) {
		int32_t a[2], b[2], t[2];
		int x0, x1, y0, y1, l;

		proj(c, x - hw, 0, z0, a);
		proj(c, x + hw, 0, z0, b);
		proj(c, x, s->h2, z0 + s->cab0 + 500, t);
		x0 = a[0] / 16 - 6;
		x1 = b[0] / 16 + 6;
		y0 = t[1] / 16 - 6;
		y1 = a[1] / 16 + 4;
		l = (x1 - x0) / 4 + 2;
		r2_fill(dc, x0, y0, x0 + l, y0 + 2, dc->acc);
		r2_fill(dc, x0, y0, x0 + 2, y0 + l, dc->acc);
		r2_fill(dc, x1 - l, y0, x1, y0 + 2, dc->acc);
		r2_fill(dc, x1 - 2, y0, x1, y0 + l, dc->acc);
		r2_fill(dc, x0, y1 - 2, x0 + l, y1, dc->acc);
		r2_fill(dc, x0, y1 - l, x0 + 2, y1, dc->acc);
		r2_fill(dc, x1 - l, y1 - 2, x1, y1, dc->acc);
		r2_fill(dc, x1 - 2, y1 - l, x1, y1, dc->acc);
	}
}

static uint32_t fogged(uint32_t col, int32_t z)
{
	return r2_mix(col, C_HAZE, (int)((int64_t)800 * z / (z + FOG_MM)));
}

static void draw_buildings(const r2_dc *dc, const r2_cam *c)
{
	int i;

	for (i = 0; i < (int)(sizeof buildings / sizeof buildings[0]); i++) {
		int32_t x = buildings[i][0], z = buildings[i][1], w = buildings[i][2], d = buildings[i][3];
		int32_t h = buildings[i][4], in = x < 0 ? x + w : x, q[12];

		q[0] = in, q[1] = 0, q[2] = z;
		q[3] = in, q[4] = 0, q[5] = z + d;
		q[6] = in, q[7] = h, q[8] = z + d;
		q[9] = in, q[10] = h, q[11] = z;
		quad(dc, c, q, fogged(r2_mix(C_BUILDING, C_HORIZON, 250), z), 256);
		q[0] = x, q[1] = 0, q[2] = z;
		q[3] = x + w, q[4] = 0, q[5] = z;
		q[6] = x + w, q[7] = h, q[8] = z;
		q[9] = x, q[10] = h, q[11] = z;
		quad(dc, c, q, fogged(C_BUILDING, z), 256);
		q[0] = x, q[1] = h, q[2] = z;
		q[3] = x + w, q[4] = h, q[5] = z;
		q[6] = x + w, q[7] = h, q[8] = z + d;
		q[9] = x, q[10] = h, q[11] = z + d;
		quad(dc, c, q, fogged(r2_mix(C_BUILDING, C_ACCENT, 120), z), 256);
	}
}

static void draw_path(const r2_dc *dc, const r2_cam *c, const cl_view *v)
{
	int32_t z0 = c->d + EGO_LEN_MM / 2 + 600, z1 = c->d + clampi(v->q.path_m, 0, CL_V_PATH_M_MAX) * 1000, q[12];
	int i;

	if (z1 <= z0)
		return;
	for (i = 0; i < 6; i++) {
		int32_t a = z0 + (z1 - z0) * i / 6, b = z0 + (z1 - z0) * (i + 1) / 6;

		q[0] = -800, q[1] = 0, q[2] = a;
		q[3] = 800, q[4] = 0, q[5] = a;
		q[6] = 800, q[7] = 0, q[8] = b;
		q[9] = -800, q[10] = 0, q[11] = b;
		quad(dc, c, q, dc->acc, 110 - 15 * i);
	}
}

static void draw_light(const r2_dc *dc, const r2_cam *c, const cl_view *v)
{
	static const uint32_t lamp[3] = { C_RED, C_AMBER, C_GREEN };
	int32_t x = clampi(v->q.light_x_cm, -CL_V_X_CM_MAX, CL_V_X_CM_MAX) * 10, p0[2], p1[2], hd[2];
	int32_t z = c->d + clampi(v->q.light_z_cm, 0, CL_V_Z_CM_MAX) * 10;
	int i, r;

	if (z < 4000)
		return;
	proj(c, x, 0, z, p0);
	proj(c, x, 5200, z, p1);
	r2_line(dc, p0[0], p0[1], p1[0], p1[1], (int32_t)((int64_t)c->f * 160 * 16 / z) + 8, C_CAR_DARK, 256);
	r = (int)((int64_t)c->f * 260 / z) + 1;
	proj(c, x, 5000, z, hd);
	r2_rrect(dc, hd[0] / 16 - r - 3, hd[1] / 16 - 3, hd[0] / 16 + r + 3, hd[1] / 16 + 6 * r + 3, r, C_GLASS_CAR,
		 256);
	for (i = 0; i < 3; i++) {
		int on = v->q.light_state == i, cy = hd[1] / 16 + r + 2 * r * i;

		if (on)
			r2_glow(dc, hd[0] / 16, cy, 4 * r, 4 * r, lamp[i], 120);
		r2_disc(dc, hd[0], cy * 16, (r - 1) * 16, on ? lamp[i] : C_LAMP_OFF, 256);
	}
}

static void draw_nav(const r2_dc *dc, const cl_view *v, int cx)
{
	char buf[64];
	int32_t p[14];
	static const int32_t right[14] = { -14, 22, -14, -2, 8, -2, 8, -14, 24, 2, 8, 18, 8, 6 };
	int i, x0 = cx - 210, w;

	if (!v->q.nav || v->reverse)
		return;
	r2_rrect(dc, x0, 126, cx + 210, 214, 16, C_GLASS, 220);
	r2_rrect_line(dc, x0, 126, cx + 210, 214, 16, 1, C_TEXT3, 200);
	for (i = 0; i < 7; i++) {
		int32_t dx = v->q.nav_turn == CL_V_TURN_LEFT ? -right[2 * i] : right[2 * i];

		p[2 * i] = (x0 + 46 + dx) * 16;
		p[2 * i + 1] = (164 + right[2 * i + 1]) * 16;
		if (v->q.nav_turn == CL_V_TURN_STRAIGHT) {
			p[2 * i] = (x0 + 46 + right[2 * i + 1]) * 16;
			p[2 * i + 1] = (164 - right[2 * i]) * 16;
		}
	}
	r2_poly(dc, p, 7, C_TEXT1, 256);
	snprintf(buf, sizeof buf, "%ld", (long)v->q.nav_dist_m);
	w = text_draw(dc, F_V42, x0 + 92, 178, buf, C_TEXT1, 256, TX_LEFT);
	text_draw(dc, F_T22, x0 + 98 + w, 178, "m", C_TEXT2, 256, TX_LEFT);
	if (v->q.route)
		snprintf(buf, sizeof buf, "%.20s \x02 %ld.%ld km \x02 %02d:%02d", v->q.street,
			 (long)(v->q.route_hm / 10), (long)(v->q.route_hm % 10), clampi(v->q.arrive_min, 0, 1439) / 60,
			 clampi(v->q.arrive_min, 0, 1439) % 60);
	else
		snprintf(buf, sizeof buf, "%.20s", v->q.street);
	text_draw(dc, F_T22, x0 + 92, 204, buf, C_TEXT2, 256, TX_LEFT);
}

/* The objects, far ones first. */
static void draw_objects(const r2_dc *dc, const r2_cam *c, const cl_view *v, int level)
{
	int order[CL_V_OBJ_MAX], n = v->q.n_obj > CL_V_OBJ_MAX ? CL_V_OBJ_MAX : v->q.n_obj, i, j;

	for (i = 0; i < n; i++) {
		for (j = i; j > 0 && v->q.obj[order[j - 1]].z_cm < v->q.obj[i].z_cm; j--)
			order[j] = order[j - 1];
		order[j] = i;
	}
	for (i = 0; i < n; i++) {
		const cl_view_obj *o = &v->q.obj[order[i]];

		draw_car(dc, c, o->kind == CL_V_OBJ_CAR ? &car_s : &bike_s,
			 clampi(o->x_cm, -CL_V_X_CM_MAX, CL_V_X_CM_MAX) * 10,
			 c->d - EGO_REAR_MM + clampi(o->z_cm, 0, CL_V_Z_CM_MAX) * 10, level < 2, level >= 2);
	}
}

/* The lanes past the static layer's cut: they are drawn only while the assist scene is. */
static void draw_lanes(const r2_dc *dc, const r2_cam *c)
{
	int32_t q[12], z;
	int k;

	for (z = LANE_CUT0_MM - 1000; z < 90000; z += 9000)	/* a broken line's period */
		for (k = 0; k < 4; k++) {
			int edge = k < 2;
			int32_t x = (k & 1 ? 1 : -1) * (edge ? ROAD_HALF_MM - 250 : LANE_MM / 2), w = edge ? 85 : 75;
			int32_t z0 = c->d + z, z1 = z0 + (edge ? 9000 : 3000);

			q[0] = x - w, q[1] = 0, q[2] = z0;
			q[3] = x + w, q[4] = 0, q[5] = z0;
			q[6] = x + w, q[7] = 0, q[8] = z1;
			q[9] = x - w, q[10] = 0, q[11] = z1;
			quad(dc, c, q, C_LANE, (edge ? 150 : 110) * (95 - z / 1000) / 95 * (95 - z / 1000) / 95);
		}
}

static void assist_chip(const r2_dc *dc, int cx, int cy)
{
	static const char text[] = "ASSIST VIEW UNAVAILABLE";
	int w = text_width(dc->r, F_L18, text, 0) + 110, x0 = cx - w / 2, i;

	r2_rrect(dc, x0, cy - 30, x0 + w, cy + 30, 30, C_GLASS, 200);
	r2_rrect_line(dc, x0, cy - 30, x0 + w, cy + 30, 30, 1, C_TEXT3, 90);
	for (i = 0; i < 12; i++)	/* a dotted ring with a slash */
		r2_disc(dc, (x0 + 40) * 16 + 13 * 16 * r2_cos(dc->r, 300 * i) / 16384,
			cy * 16 - 13 * 16 * r2_sin(dc->r, 300 * i) / 16384, 26, C_TEXT2, 256);
	r2_line(dc, (x0 + 31) * 16, (cy + 9) * 16, (x0 + 49) * 16, (cy - 9) * 16, 32, C_TEXT2, 256);
	text_draw(dc, F_L18, x0 + 70, cy + 7, text, C_TEXT2, 256, TX_LEFT);
}

static void scene_frame(const r2_dc *dc0, const cl_view *v, int anim, int level)
{
	const int open = dc0->r->open && live(v);
	r2_cam c = r2_cam_at(anim);
	r2_dc s = *dc0;
	const r2_dc *dc = &s;
	cl_r2_rect qa;
	int qm = !open && qm_drawn(v, level);

	cl_r2_qm_area(anim, &qa);
	if (qm) {
		s.fade0 = qa.x0;
		s.fade1 = qa.x1;
		draw_lanes(dc, &c);
		if (level >= 2 && v->q.buildings)
			draw_buildings(dc, &c);
		if (v->q.path && !v->reverse)
			draw_path(dc, &c, v);
		if (v->q.light)
			draw_light(dc, &c, v);
		draw_objects(dc, &c, v, level);
		s.fade0 = s.fade1 = 0;
	}
	r2_car_draw(dc, anim, live(v) ? 1000 : 420, has(v, CL_VF_HAZARD) && v->hazard ? 256 : 0);
	if (qm)
		draw_nav(dc, v, (qa.x0 + qa.x1) / 2);
	else if (live(v) && !open)
		assist_chip(dc, c.cx, anim < R2_SPEED_HANDOVER ? ASSIST_M_Y : ASSIST_A_Y);
}

/* ------------------------------------------------------------------ the cards */

/* The full card: tier 3's CL-E01 card is taller (its instruction and the reconnecting line). */
static void centre_card_rect(const cl_view *v, int anim, cl_r2_rect *r)
{
	int cx = r2_cam_at(anim).cx, h = v->card == CL_V_CARD_E01 ? 120 : 84;

	r->x0 = cx - 395;
	r->x1 = cx + 395;
	r->y0 = 560 - h;
	r->y1 = 560 + h;
}

static void takeover_rect(int anim, cl_r2_rect *r)
{
	int cx = r2_cam_at(anim).cx;

	r->x0 = cx - 350;
	r->x1 = cx + 350;
	r->y0 = 396;
	r->y1 = 604;
}

#define CHIP_X0 1104
#define CHIP_X1 1464
#define CHIP_Y0 34
#define CHIP_Y1 78
#define TAG_X0 834
#define TAG_X1 1086
#define CARD_RAD 26

/* A steering wheel of radius rad centred at (cx, cy), with the hands in the colour hands on it at 10 and 2: where they
 * belong in every drive state, since the system assists and the driver drives (UN R171, 5.5.4.1.5). */
static void draw_wheel(const r2_dc *dc, int cx, int cy, int rad, uint32_t col, uint32_t hands)
{
	int s;

	r2_ring(dc, cx * 16, cy * 16, rad * 13, rad * 16, col, 256);
	r2_disc(dc, cx * 16, cy * 16, rad * 4, col, 256);
	r2_line(dc, cx * 16 - rad * 13, cy * 16, cx * 16 + rad * 13, cy * 16, rad * 5 / 2, col, 256);
	r2_line(dc, cx * 16, cy * 16, cx * 16, cy * 16 + rad * 13, rad * 5 / 2, col, 256);
	for (s = -1; s <= 1; s += 2) {
		int32_t hx = cx * 16 + s * rad * 13, hy = cy * 16 - rad * 15 / 2;
		int32_t half = rad * 2, w = rad * 6;

		r2_line(dc, hx, hy - half, hx, hy + half, w, hands, 256);
		r2_disc(dc, hx, hy - half, w / 2, hands, 256);
		r2_disc(dc, hx, hy + half, w / 2, hands, 256);
	}
}

/* A chain's two links pulled apart, with the four marks of the break, round (cx, cy). */
static void draw_broken_link(const r2_dc *dc, int cx, int cy, uint32_t col)
{
	static const int8_t mark[4][4] = { { -8, -19, -3, -32 }, { 8, 19, 3, 32 }, { -19, -8, -32, -3 },
					  { 19, 8, 32, 3 } };
	int s, i;

	for (s = -1; s <= 1; s += 2) {	/* a link: two half circles of 12 pixels, along the rising diagonal */
		int32_t p[2 * 18], mx = (cx + s * 20) * 16, my = (cy - s * 20) * 16;

		for (i = 0; i < 18; i++) {
			int end = i < 9 ? 1 : -1;
			int32_t t = (i < 9 ? -450 : 1350) + i % 9 * 225;

			p[2 * i] = mx + end * 170 + 12 * 16 * r2_cos(dc->r, t) / 16384;
			p[2 * i + 1] = my - end * 170 - 12 * 16 * r2_sin(dc->r, t) / 16384;
		}
		r2_stroke(dc, p, 18, 1, 86, col, 256);
	}
	for (i = 0; i < 4; i++)
		r2_line(dc, (cx + mark[i][0]) * 16, (cy + mark[i][1]) * 16, (cx + mark[i][2]) * 16,
			(cy + mark[i][3]) * 16, 56, col, 256);
}

/* A warning triangle, round (cx, cy). */
static void draw_warning(const r2_dc *dc, int cx, int cy, uint32_t col)
{
	const int32_t p[6] = { cx * 16, (cy - 34) * 16, (cx + 38) * 16, (cy + 30) * 16, (cx - 38) * 16,
			       (cy + 30) * 16 };

	r2_stroke(dc, p, 3, 1, 88, col, 256);
	r2_line(dc, cx * 16, (cy - 12) * 16, cx * 16, (cy + 7) * 16, 84, col, 256);
	r2_disc(dc, cx * 16, (cy + 17) * 16, 52, col, 256);
}

/* A card's ground: its body and its rim. */
static void card_ground(const r2_dc *dc, const cl_r2_rect *r, uint32_t body, uint32_t col, int rim)
{
	r2_rrect(dc, r->x0, r->y0, r->x1, r->y1, CARD_RAD, body, 256);
	r2_rrect_line(dc, r->x0, r->y0, r->x1, r->y1, CARD_RAD, 2, col, rim);
}

static void draw_centre_card(const r2_dc *dc, const cl_view *v, uint64_t t_ms, int anim)
{
	const char *code = v->card == CL_V_CARD_E01 ? "CL-E01" : v->card == CL_V_CARD_E02 ? "CL-E02" : "CL-E04";
	cl_r2_rect r;
	char buf[80];
	int tx, cy, spin;

	centre_card_rect(v, anim, &r);
	tx = r.x0 + 160;
	cy = (r.y0 + r.y1) / 2;
	card_ground(dc, &r, C_CARD_RED, C_RED, 150);
	r2_rrect(dc, r.x0 - 3, r.y0 + 18, r.x0 + 12, r.y1 - 18, 7, C_RED, 50);	/* the bar at its left, and its glow */
	r2_rrect(dc, r.x0 + 1, r.y0 + 22, r.x0 + 8, r.y1 - 22, 3, C_RED, 256);
	text_draw(dc, F_L14, r.x1 - 22, r.y0 + 34, code, C_LABEL, 256, TX_RIGHT);
	if (v->card != CL_V_CARD_E01) {
		draw_warning(dc, r.x0 + 84, cy, C_RED);
		text_draw(dc, F_H40, tx, cy - 2, v->card == CL_V_CARD_E02 ? "Data rejected" : "Network link down",
			  C_TEXT1, 256, TX_LEFT);
		text_draw(dc, F_T22, tx, cy + 38, "Values not shown", C_TEXT2, 256, TX_LEFT);
		return;
	}
	draw_broken_link(dc, r.x0 + 84, cy - 40, C_RED);
	text_draw(dc, F_H40, tx, cy - 54, "Vehicle data connection lost", C_TEXT1, 256, TX_LEFT);
	if (v->card_age_s >= 0)
		snprintf(buf, sizeof buf, "Vehicle feed (Orin) and backup link \x04 no data for %ld s",
			 (long)v->card_age_s);
	else
		snprintf(buf, sizeof buf, "Vehicle feed (Orin) and backup link \x04 no data");
	text_draw(dc, F_T22, tx, cy - 12, buf, C_TEXT2, 256, TX_LEFT);
	text_draw(dc, F_B24, tx, cy + 34, "Reduce speed and stop safely", C_RED, 256, TX_LEFT);
	/* the spinner, clockwise: a screen that stands still is seen to stand still */
	spin = (CL_R2_SPIN_STEPS - (int)(t_ms / CL_R2_SPIN_MS % CL_R2_SPIN_STEPS)) % CL_R2_SPIN_STEPS *
	       (3600 / CL_R2_SPIN_STEPS);
	r2_ring(dc, (tx + 10) * 16, (cy + 80) * 16, 118, 162, C_TRACK, 256);
	r2_arc(dc, tx + 10, cy + 80, 140, 44, spin, spin + 1200, C_ACCENT, 256);
	text_draw(dc, F_T17, tx + 32, cy + 86, "Reconnecting...", C_TEXT2, 256, TX_LEFT);
}

/* What the driver is to do, in both levels. It says nothing of what the vehicle will do: the cluster does not know that it
 * can (UN R171, 5.5.4.1.2 and 5.5.4.2.3.3.1). */
static void draw_takeover_card(const r2_dc *dc, const cl_view *v, int anim)
{
	int to2 = v->drive == CL_V_DRIVE_TO2, bx0, bx1, fill = 0;
	uint32_t col = to2 ? C_RED : C_AMBER;
	cl_r2_rect r;
	char buf[16];

	takeover_rect(anim, &r);
	bx0 = r.x0 + 180;
	bx1 = r.x1 - 40;
	card_ground(dc, &r, to2 ? C_CARD_RED : C_CARD_AMBER, col, 256);
	draw_wheel(dc, r.x0 + 92, (r.y0 + r.y1) / 2, 46, col, C_TEXT1);
	text_draw(dc, F_H40, bx0, r.y0 + 72, to2 ? "TAKE OVER NOW" : "Take over driving", to2 ? col : C_TEXT1, 256,
		  TX_LEFT);
	text_draw(dc, F_T22, bx0, r.y0 + 112, to2 ? "Hands on the wheel" :
		  "Driver assistance ends - hands on the wheel", to2 ? C_TEXT1 : C_TEXT2, 256, TX_LEFT);
	if (has(v, CL_VF_TAKEOVER)) {
		int32_t s = clampi(v->takeover_s, 0, 99);

		snprintf(buf, sizeof buf, "%ld", (long)s);
		text_draw(dc, F_V42, bx1 - 18, r.y0 + 72, buf, col, 256, TX_RIGHT | TX_TABULAR);
		text_draw(dc, F_T22, bx1 - 14, r.y0 + 72, "s", col, 256, TX_LEFT);
		fill = (bx1 - bx0) * (s < CL_V_TAKEOVER_FULL_S ? s : CL_V_TAKEOVER_FULL_S) / CL_V_TAKEOVER_FULL_S;
	} else {
		draw_dash(dc, v, CL_VF_TAKEOVER, F_V42, bx1, r.y0 + 72, 256, TX_RIGHT);
	}
	r2_rrect(dc, bx0, r.y0 + 150, bx1, r.y0 + 160, 5, C_TRACK, 256);
	if (fill > 10)
		r2_rrect(dc, bx0, r.y0 + 150, bx0 + fill, r.y0 + 160, 5, col, 256);
}

static void draw_cards(const r2_dc *dc, const cl_view *v, uint64_t t_ms, int anim)
{
	if (v->card != CL_V_CARD_NONE)
		draw_centre_card(dc, v, t_ms, anim);
	if (live(v) && (v->drive == CL_V_DRIVE_TO1 || v->drive == CL_V_DRIVE_TO2))
		draw_takeover_card(dc, v, anim);
}

/* ------------------------------------------------------------------ the safety layer */

/* The speed's digits, rounded up (UN R39, 5.4: never below the speed), or its em dash: at full strength in one place at every anim_q, the dial's below
 * R2_SPEED_HANDOVER and the side strip's from it, in both directions. Only what stands around them fades. */
static void draw_speed(const r2_dc *dc, const cl_view *v, int anim)
{
	int dial = anim < R2_SPEED_HANDOVER, x = dial ? G_CX : STRIP_L_X;
	char buf[16];

	if (v->source == CL_V_SRC_BOOT)
		return;
	if (has(v, CL_VF_SPEED)) {
		snprintf(buf, sizeof buf, "%d", (clampi(v->speed_kmh10, 0, CL_SPEED_KMH10_MAX) + 9) / 10);
		text_draw(dc, dial ? F_D132 : F_D76, x, dial ? G_CY + 48 : SL_SPEED_Y, buf, C_TEXT1, 256,
			  TX_CENTRE | TX_TABULAR);
	} else {
		draw_dash(dc, v, CL_VF_SPEED, F_D76, x, dial ? G_CY + 30 : SL_SPEED_Y, 256, TX_CENTRE);
	}
}

/* A small tag in capitals, outlined, centred at (cx, cy). */
static void draw_backup_tag(const r2_dc *dc, int cx, int cy, int a)
{
	r2_rrect_line(dc, cx - 43, cy - 13, cx + 43, cy + 13, 13, 2, C_AMBER, a);
	text_draw(dc, F_L14, cx + 1, cy + 5, "BACKUP", C_AMBER, a, TX_CENTRE);
}

/* A point of the gauge, r16 from its middle at place (0..3000 on the scale), in 1/16 pixel. */
static void gauge_xy(const cl_r2 *r, int32_t r16, int32_t place, int32_t *p)
{
	p[0] = G_CX * 16 + (int32_t)((int64_t)r16 * r2_cos(r, G_A0 - place) / 16384);
	p[1] = G_CY * 16 - (int32_t)((int64_t)r16 * r2_sin(r, G_A0 - place) / 16384);
}

static void draw_needle(const r2_dc *dc, int32_t place, int a)
{
	int32_t p[4];

	gauge_xy(dc->r, 131 * 16, place, p);
	gauge_xy(dc->r, 202 * 16, place, p + 2);
	r2_glow(dc, p[0] / 16, p[1] / 16, 16, 16, dc->acc, 130 * a / 256);
	r2_taper(dc, p[0], p[1], p[2], p[3], 23 * 16, 10 * 16, dc->acc, 40 * a / 256);
	r2_taper(dc, p[0], p[1], p[2], p[3], 14 * 16, 6 * 16, dc->acc, 70 * a / 256);
	r2_disc(dc, p[0], p[1], 48, C_NEEDLE, a);
	r2_taper(dc, p[0], p[1], p[2], p[3], 6 * 16, 40, C_NEEDLE, a);
}

static void draw_gauge(const r2_dc *dc, const cl_view *v, int k)
{
	int a = 256 * k / 1000, i, set = has(v, CL_VF_SET);
	uint32_t set_col = set ? C_SET : C_TEXT2;
	int32_t p[6];
	char buf[16];

	if (a <= 0 || v->source == CL_V_SRC_BOOT)
		return;
	if (has(v, CL_VF_SPEED)) {
		int32_t s = clampi(v->needle_kmh10, 0, G_VMAX * 10), place = (s * 5 + 3) / 4;	/* rounded up */

		r2_field_draw(dc, place, a);
		for (i = 0; i <= s / 200; i++) {	/* the numbers the needle has passed, bright */
			gauge_xy(dc->r, G_NUM_R * 16, 250 * i, p);
			snprintf(buf, sizeof buf, "%d", 20 * i);
			text_draw(dc, F_T22, (p[0] + 8) / 16, (p[1] + 8) / 16 + 8, buf, C_TEXT1, a,
				  TX_CENTRE | TX_TABULAR);
		}
		draw_needle(dc, place, a);
	}
	if (live(v) && v->speed_backup)
		draw_backup_tag(dc, G_CX, G_CY + G_R + 52, a);
	r2_ring(dc, (G_CX - 24) * 16, (G_CY + 104) * 16, 126, 164, set_col, a);
	r2_line(dc, (G_CX - 24) * 16, (G_CY + 99) * 16, (G_CX - 24) * 16, (G_CY + 109) * 16, 42, set_col, a);
	if (set) {
		int32_t place = clampi(v->set_kmh10, 0, G_VMAX * 10) * 5 / 4;

		gauge_xy(dc->r, (G_R + 6) * 16, place, p);	/* the notch: its tip on the scale */
		gauge_xy(dc->r, (G_R + 24) * 16, place - 36, p + 2);
		gauge_xy(dc->r, (G_R + 24) * 16, place + 36, p + 4);
		r2_poly(dc, p, 3, C_SET, a);
		snprintf(buf, sizeof buf, "%d", (clampi(v->set_kmh10, 0, CL_CTL_KMH10_MAX) + 5) / 10);
		text_draw(dc, F_B24, G_CX - 4, G_CY + 113, buf, C_SET, a, TX_LEFT);
	} else {
		draw_dash(dc, v, CL_VF_SET, F_B24, G_CX - 2, G_CY + 113, a, TX_LEFT);
	}
}

/* Long with its sign, Lat as a magnitude with L or R (positive left), the steering as whole degrees with L or R. */
static void fmt_long(char *buf, size_t n, int32_t ax)
{
	fmt_tenths(buf, n, (clampi(ax, -CL_AX_CMS2_ABS_MAX, CL_AX_CMS2_ABS_MAX) * 10 + (ax < 0 ? -50 : 50)) / 100, "");
}

static void fmt_lat(char *buf, size_t n, int32_t ay)
{
	int32_t m = clampi(ay, -CL_AX_CMS2_ABS_MAX, CL_AX_CMS2_ABS_MAX);

	m = ((m < 0 ? -m : m) + 5) / 10;
	snprintf(buf, n, "%ld.%ld%s", (long)(m / 10), (long)(m % 10), !m ? "" : ay > 0 ? " L" : " R");
}

static void draw_steer(const r2_dc *dc, int font, int small, int x, int y, int32_t steer, uint32_t col, int a)
{
	int32_t s = clampi(steer, -CL_STEER_D10_ABS_MAX, CL_STEER_D10_ABS_MAX), m = ((s < 0 ? -s : s) + 5) / 10;
	char buf[16];
	int w;

	snprintf(buf, sizeof buf, "%ld\x01", (long)m);
	w = text_draw(dc, font, x, y, buf, col, a, TX_CENTRE | TX_TABULAR);
	if (m)
		text_draw(dc, small, x + w / 2 + 8, y, s > 0 ? "L" : "R", C_TEXT2, a, TX_LEFT);
}

/* The G-ball: its ring lit towards the acceleration, the trail and the dot. */
static void draw_gball(const r2_dc *dc, const cl_view *v, int a)
{
	int32_t ax = clampi(v->ax_cms2, -600, 600), ay = clampi(v->ay_cms2, -600, 600), m, full, edge;
	int x, y, i, n = v->n_trail > CL_V_TRAIL_MAX ? CL_V_TRAIL_MAX : v->n_trail;

	m = (int32_t)r2_isqrt((int64_t)ax * ax + (int64_t)ay * ay);
	full = m < 500 ? m : 500;
	edge = r2_cos(dc->r, 250 + 350 * full / 500);	/* lit this far each side of it: 25 to 60 degrees */
	for (i = 0; m > 5 && i < 72; i++) {
		int32_t t = 50 * i + 25, c, w;

		c = (int32_t)(((int64_t)ax * r2_sin(dc->r, t) - (int64_t)ay * r2_cos(dc->r, t)) / m);
		w = (c - edge) * 1000 / (16384 - edge);
		if (w > 0)
			r2_arc(dc, GB_CX, GB_CY, (GB_R + 11) * 16, 12 * 16, 50 * i + 12, 50 * i + 38, dc->acc,
			       a * (w < 1000 ? w : 1000) / 1000 * (350 + 650 * full / 500) / 1000);
	}
	for (i = 0; i < n; i++) {	/* the trail, oldest first and faintest */
		gball_xy(clampi(v->trail_ax[i], -600, 600), clampi(v->trail_ay[i], -600, 600), &x, &y);
		r2_disc(dc, x * 16, y * 16, (3 + i) * 16, dc->acc, a * (i + 1) / (3 * (n + 1)));
	}
	gball_xy(ax, ay, &x, &y);
	r2_glow(dc, x, y, 38, 38, dc->acc, 150 * a / 256);
	r2_disc(dc, x * 16, y * 16, 27 * 16, dc->acc, 70 * a / 256);
	r2_disc(dc, x * 16, y * 16, 12 * 16, dc->acc, a);
	r2_disc(dc, x * 16, y * 16, 90, C_NEEDLE, a);
}

static void draw_right(const r2_dc *dc, const cl_view *v, int k)
{
	static const char *const prnd[4] = { "P", "R", "N", "D" };
	int a = 256 * k / 1000;
	char buf[24];

	if (a <= 0 || v->source == CL_V_SRC_BOOT)
		return;
	if (has(v, CL_VF_AX) && has(v, CL_VF_AY))	/* a dot at the middle would say 0 for one not known */
		draw_gball(dc, v, a);
	if (has(v, CL_VF_AX)) {
		fmt_long(buf, sizeof buf, v->ax_cms2);
		text_draw(dc, F_V42, GB_CX - GB_VALUE_DX, GB_VALUE_Y, buf, C_TEXT1, a, TX_CENTRE | TX_TABULAR);
	} else {
		draw_dash(dc, v, CL_VF_AX, F_V42, GB_CX - GB_VALUE_DX, GB_VALUE_Y, a, TX_CENTRE);
	}
	if (has(v, CL_VF_AY)) {
		fmt_lat(buf, sizeof buf, v->ay_cms2);
		text_draw(dc, F_V42, GB_CX + GB_VALUE_DX, GB_VALUE_Y, buf, C_TEXT1, a, TX_CENTRE | TX_TABULAR);
	} else {
		draw_dash(dc, v, CL_VF_AY, F_V42, GB_CX + GB_VALUE_DX, GB_VALUE_Y, a, TX_CENTRE);
	}
	if (has(v, CL_VF_STEER)) {
		int32_t s = clampi(v->steer_d10, -CL_STEER_D10_ABS_MAX, CL_STEER_D10_ABS_MAX), t;

		t = 900 + clampi(s * 8 / 3, -600, 600);	/* four times the scale's degrees: the arc is full at 22.5 */
		r2_arc(dc, ST_CX, ST_CY, ST_R * 16, 7 * 16, t < 900 ? t : 900, t < 900 ? 900 : t + 1, dc->acc, a);
		r2_disc(dc, ST_CX * 16 + (int32_t)((int64_t)ST_R * 16 * r2_cos(dc->r, t) / 16384),
			ST_CY * 16 - (int32_t)((int64_t)ST_R * 16 * r2_sin(dc->r, t) / 16384), 8 * 16, C_TEXT1, a);
		draw_steer(dc, F_V42, F_T22, ST_CX, ST_VALUE_Y, s, C_TEXT1, a);
	} else {
		draw_dash(dc, v, CL_VF_STEER, F_V42, ST_CX, ST_VALUE_Y, a, TX_CENTRE);
	}
	if (has(v, CL_VF_GEAR)) {
		int sel = v->gear == 0 ? 2 : v->gear > 0 ? 3 : 1, y = GEAR_Y0 + GEAR_STEP * sel;

		/* the small letter of the static layer goes under a soft dark spot, the large one over it */
		r2_glow(dc, GEAR_X, y, 36, 36, C_BG_BOT, a);
		r2_glow(dc, GEAR_X, y, 36, 36, C_BG_BOT, a);
		text_draw(dc, F_D76, GEAR_X, y + 28, prnd[sel], C_TEXT1, a, TX_CENTRE);
		if (sel != 2) {
			snprintf(buf, sizeof buf, "%d", v->gear < 0 ? -v->gear : v->gear);
			text_draw(dc, F_T17, GEAR_X + 30, y + 30, buf, C_TEXT2, a, TX_LEFT);
		}
	} else {
		draw_dash(dc, v, CL_VF_GEAR, F_T22, GEAR_X, GEAR_Y0 - 32, a, TX_CENTRE);	/* over the column */
	}
	if (live(v) && v->gear_backup)
		draw_backup_tag(dc, GEAR_X, GEAR_Y0 + GEAR_STEP * 3 + 66, a);
}

static void draw_strips(const r2_dc *dc, const cl_view *v, int k)
{
	const int span = SL_BAR_Y1 - SL_BAR_Y0;
	int a = 256 * k / 1000, x, y;
	char buf[24], lat[24], both[52];

	if (a <= 0 || v->source == CL_V_SRC_BOOT)
		return;
	if (has(v, CL_VF_SPEED)) {
		y = SL_BAR_Y1 - (span * clampi(v->needle_kmh10, 0, G_VMAX * 10) + G_VMAX * 10 - 1) / (G_VMAX * 10);
		r2_rrect(dc, SL_BAR_X - 5, y - 3, SL_BAR_X + 5, SL_BAR_Y1 + 3, 5, dc->acc, a * 40 / 256);
		r2_rrect(dc, SL_BAR_X - 2, y, SL_BAR_X + 2, SL_BAR_Y1, 2, dc->acc, a);
	}
	if (has(v, CL_VF_SET)) {
		y = SL_BAR_Y1 - span * clampi(v->set_kmh10, 0, G_VMAX * 10) / (G_VMAX * 10);
		r2_rrect(dc, SL_BAR_X - 9, y - 1, SL_BAR_X + 9, y + 1, 1, C_TEXT1, a);	/* the set speed */
		snprintf(buf, sizeof buf, "SET %d", (clampi(v->set_kmh10, 0, CL_CTL_KMH10_MAX) + 5) / 10);
		text_draw(dc, F_L18, STRIP_L_X, SL_SPEED_Y + 70, buf, dc->acc, a, TX_CENTRE);
	} else {
		draw_dash(dc, v, CL_VF_SET, F_B24, STRIP_L_X, SL_SPEED_Y + 72, a, TX_CENTRE);
	}
	if (live(v) && v->speed_backup)
		draw_backup_tag(dc, STRIP_L_X, SL_SPEED_Y - 84, a);
	if (has(v, CL_VF_GEAR))
		text_draw(dc, F_G54, STRIP_R_X, SR_GEAR_Y, v->gear == 0 ? "N" : v->gear > 0 ? "D" : "R", C_TEXT1, a,
			  TX_CENTRE);
	else
		draw_dash(dc, v, CL_VF_GEAR, F_G54, STRIP_R_X, SR_GEAR_Y, a, TX_CENTRE);
	if (live(v) && v->gear_backup)
		draw_backup_tag(dc, STRIP_R_X, SR_GEAR_Y - 60, a);
	if (has(v, CL_VF_AX) && has(v, CL_VF_AY)) {
		ball_xy(STRIP_R_X, SR_BALL_Y, SR_BALL_R, clampi(v->ax_cms2, -600, 600),
			clampi(v->ay_cms2, -600, 600), &x, &y);
		r2_glow(dc, x, y, 13, 13, dc->acc, 120 * a / 256);
		r2_disc(dc, x * 16, y * 16, 5 * 16, dc->acc, a);
		fmt_long(buf, sizeof buf, v->ax_cms2);
		fmt_lat(lat, sizeof lat, v->ay_cms2);
		snprintf(both, sizeof both, "%s / %s", buf, lat);
		text_draw(dc, F_T17, STRIP_R_X, SR_AX_Y, both, C_TEXT2, a, TX_CENTRE | TX_TABULAR);
	} else {
		draw_dash(dc, v, has(v, CL_VF_AX) ? CL_VF_AY : CL_VF_AX, F_T17, STRIP_R_X, SR_AX_Y, a, TX_CENTRE);
	}
	if (has(v, CL_VF_STEER))
		draw_steer(dc, F_T22, F_T17, STRIP_R_X, SR_STEER_Y, v->steer_d10, C_TEXT2, a);
	else
		draw_dash(dc, v, CL_VF_STEER, F_T22, STRIP_R_X, SR_STEER_Y, a, TX_CENTRE);
}

/* A pill of the telltale row over [x0, x1): its ground at strength, its rim and its text in the middle. */
static void draw_pill(const r2_dc *dc, int x0, int x1, int font, const char *s, uint32_t ground, int strength,
		      uint32_t rim, uint32_t col)
{
	r2_rrect(dc, x0, CHIP_Y0, x1, CHIP_Y1, 22, ground, strength);
	r2_rrect_line(dc, x0, CHIP_Y0, x1, CHIP_Y1, 22, 2, rim, 256);
	text_draw(dc, font, (x0 + x1) / 2 + 1, TT_Y + (font == F_L22 ? 8 : 7), s, col, 256, TX_CENTRE);
}

/* Each telltale is drawn while its condition holds, or in the bulb check, and not at all otherwise (UN R121, 5.3.5). */
static void draw_telltales(const r2_dc *dc, const cl_view *v, uint64_t t_ms)
{
	int boot = v->source == CL_V_SRC_BOOT, hz = has(v, CL_VF_HAZARD), lit = boot || (hz && v->hazard &&
										       blink_lit(t_ms));
	int amber = boot || v->card == CL_V_CARD_E02 || v->card == CL_V_CARD_E04, s;
	const char *chip = chip_text(v);
	uint32_t fault = boot || v->source == CL_V_SRC_NO_DATA ? C_RED :
			 v->source == CL_V_SRC_BACKUP || chip ? C_AMBER : 0;

	if (lit) {
		for (s = -1; s <= 1; s += 2) {
			r2_glow(dc, s < 0 ? TT_LEFT_X : TT_RIGHT_X, TT_Y, 66, 50, C_GREEN, 90);
			r2_arrow(dc, s, 130, 1, C_GREEN, 256);
		}
		r2_glow(dc, TT_WARN_X, TT_Y, 52, 46, C_RED, 70);
		r2_triangle(dc, C_RED, 256);
	} else if (!boot && !hz) {
		draw_dash(dc, v, CL_VF_HAZARD, F_V42, TT_WARN_X, TT_Y + 15, 256, TX_CENTRE);	/* not "off" */
	}
	if (fault) {
		r2_rrect(dc, TT_FAULT_X - 38, TT_Y - 30, TT_FAULT_X + 38, TT_Y + 31, 12, fault, 60);
		r2_fault(dc, fault);
	}
	if (amber)
		r2_info(dc, C_AMBER);
	if (boot)
		r2_lamps(dc, C_BEAM, C_GREEN);
	if (chip)
		draw_pill(dc, CHIP_X0, CHIP_X1, F_T17, chip, C_CARD_AMBER, 256, C_AMBER, C_AMBER);
	else if (v->source == CL_V_SRC_NO_DATA)	/* tier 3's pill in the tag's place */
		draw_pill(dc, TAG_X0 + 34, TAG_X1 - 34, F_L22, "NO DATA", C_PILL_RED, 256, C_RED, C_RED);
	if (live(v) && v->drive == CL_V_DRIVE_AUTO) {
		draw_pill(dc, TAG_X0, TAG_X1, F_L22, "", C_AUTO, 36, C_AUTO, C_AUTO);
		draw_wheel(dc, TAG_X0 + 38, TT_Y + 5, 12, C_AUTO, C_AUTO);
		text_draw(dc, F_L18, TAG_X0 + 64, TT_Y + 7, "DRIVER ASSIST", C_AUTO, 256, TX_LEFT);
	} else if (live(v) && v->drive == CL_V_DRIVE_TO1) {
		draw_pill(dc, TAG_X0, TAG_X1, F_L18, "ASSIST ENDING", C_AMBER, 36, C_AMBER, C_AMBER);
	} else if (live(v) && v->drive == CL_V_DRIVE_TO2) {
		draw_pill(dc, TAG_X0, TAG_X1, F_L18, "TAKE OVER NOW", C_PILL_RED, 256, C_RED, C_RED);
	} else if (live(v) && (v->e03 & CL_VF_AUTOPILOT)) {
		draw_pill(dc, TAG_X0, TAG_X1, F_L18, "", C_GLASS, 120, C_TEXT3, C_TEXT3);
		text_draw(dc, F_L18, TAG_X0 + 30, TT_Y + 7, "ASSIST", C_TEXT2, 256, TX_LEFT);
		draw_dash(dc, v, CL_VF_AUTOPILOT, F_T22, TAG_X1 - 48, TT_Y + 8, 256, TX_CENTRE);
	} else if (live(v) && v->reverse) {
		draw_pill(dc, TAG_X0, TAG_X1, F_L22, "REVERSE", C_GLASS, 120, C_TEXT2, C_TEXT1);
	}
}

/* A value of the status bar, or its em dash, from x by flags; the width drawn. */
static int draw_value(const r2_dc *dc, const cl_view *v, unsigned field, int x, const char *buf, uint32_t col,
		      int flags)
{
	if (v->valid & field)
		return text_draw(dc, F_T17, x, STATUS_Y, buf, col, 256, flags);
	draw_dash(dc, v, field, F_T17, x, STATUS_Y, 256, flags);
	return text_width(dc->r, F_T17, "\x03", 0) + (live(v) && (v->e03 & field) ? 12 : 0);
}

static void draw_status(const r2_dc *dc, const cl_view *view)
{
	cl_view v = *view;
	int m = clampi(v.clock_min, 0, 1439), x = STATUS_ODO_X;
	char buf[32];

	if (!live(view))
		v.valid &= CL_VF_CLOCK;
	snprintf(buf, sizeof buf, "%02d:%02d", m / 60, m % 60);
	draw_value(dc, &v, CL_VF_CLOCK, CL_R2_W / 2 - 8, buf, C_TEXT1, TX_RIGHT);
	if (v.source == CL_V_SRC_BOOT)
		return;
	x += text_draw(dc, F_L14, x, STATUS_Y, "ODO", C_LABEL, 256, TX_LEFT) + 4;
	if (v.odo_km >= 1000)
		snprintf(buf, sizeof buf, "%ld %03ld km", (long)(v.odo_km / 1000), (long)(v.odo_km % 1000));
	else
		snprintf(buf, sizeof buf, "%ld km", (long)v.odo_km);
	x += draw_value(dc, &v, CL_VF_ODO, x, buf, C_TEXT2, TX_LEFT) + 9;
	x += text_draw(dc, F_T17, x, STATUS_Y, "\x02", C_TEXT2, 256, TX_LEFT) + 9;
	x += text_draw(dc, F_L14, x, STATUS_Y, "TRIP", C_LABEL, 256, TX_LEFT) + 4;
	snprintf(buf, sizeof buf, "%ld.%ld km", (long)(v.trip_hm / 10), (long)(v.trip_hm % 10));
	draw_value(dc, &v, CL_VF_TRIP, x, buf, C_TEXT2, TX_LEFT);
	text_draw(dc, F_T17, CL_R2_W / 2 + 4, STATUS_Y, "\x02", C_TEXT2, 256, TX_CENTRE);
	snprintf(buf, sizeof buf, "%ld \x01" "C", (long)v.temp_c);
	draw_value(dc, &v, CL_VF_TEMP, CL_R2_W / 2 + 16, buf, C_TEXT2, TX_LEFT);
	snprintf(buf, sizeof buf, "%ld km", (long)v.range_km);
	x = STATUS_RANGE_X - draw_value(dc, &v, CL_VF_RANGE, STATUS_RANGE_X, buf, C_TEXT2, TX_RIGHT) - 4;
	text_draw(dc, F_L14, x, STATUS_Y, "RANGE", C_LABEL, 256, TX_RIGHT);
}

/* The screen's four edges: steady red in tier 3 and takeover 2, amber in takeover 1, the hazard's amber pulse lit with
 * its blink; none otherwise, and none in a dark half of a takeover 2's alert. The glow falls off over EDGE_W pixels
 * from the nearest edge. */
static void draw_edges(const r2_dc *dc, const cl_view *v, uint64_t t_ms)
{
	uint32_t col;
	int d, top;	/* the strength at the edge itself */

	if (v->dark && live(v) && v->drive == CL_V_DRIVE_TO2)
		return;
	if (v->source == CL_V_SRC_NO_DATA || (live(v) && v->drive == CL_V_DRIVE_TO2))
		col = C_RED;
	else if (live(v) && v->drive == CL_V_DRIVE_TO1)
		col = C_AMBER;
	else if (has(v, CL_VF_HAZARD) && v->hazard && blink_lit(t_ms))
		col = C_EDGE_AMBER;
	else
		return;
	top = col == C_RED ? 136 : 164;
	for (d = 0; d < EDGE_W; d++) {	/* a frame one pixel wide, d from the edge */
		const int x1 = CL_R2_W - d, y1 = CL_R2_H - d, e = EDGE_W - d;
		const int a = top * e * e / (EDGE_W * EDGE_W);

		r2_blend(dc, d, d, x1, d + 1, col, a);
		r2_blend(dc, d, y1 - 1, x1, y1, col, a);
		r2_blend(dc, d, d + 1, d + 1, y1 - 1, col, a);
		r2_blend(dc, x1 - 1, d + 1, x1, y1 - 1, col, a);
	}
}

/* Every part of the frame over the static layer, clipped to dc's clip; the QM area's parts also to the QM area. */
static void frame_parts(const r2_dc *dc0, const cl_view *v, uint64_t t_ms, int anim, int level)
{
	r2_dc d = *dc0, s;
	const r2_dc *dc = &d;
	cl_r2_rect qa;

	anim = anim_of(v, anim);
	d.acc = accent_at(v, anim);
	s = d;
	cl_r2_qm_area(anim, &qa);
	s.x0 = s.x0 > qa.x0 ? s.x0 : qa.x0;
	s.y0 = s.y0 > qa.y0 ? s.y0 : qa.y0;
	s.x1 = s.x1 < qa.x1 ? s.x1 : qa.x1;
	s.y1 = s.y1 < qa.y1 ? s.y1 : qa.y1;
	if (s.x0 < s.x1 && s.y0 < s.y1)
		scene_frame(&s, v, anim, level);
	draw_cards(dc, v, t_ms, anim);
	draw_gauge(dc, v, r2_gauge_k(anim));
	draw_right(dc, v, r2_right_k(anim));
	draw_strips(dc, v, r2_strip_k(anim));
	draw_speed(dc, v, anim);	/* over every fading part */
	draw_telltales(dc, v, t_ms);
	draw_status(dc, v);
	draw_edges(dc, v, t_ms);
}

/* ------------------------------------------------------------------ the API */

void cl_r2_qm_area(int anim_q, cl_r2_rect *area)
{
	area->x0 = lerp(SCENE_M_X0, SCENE_A_X0, anim_q);
	area->x1 = lerp(SCENE_M_X1, SCENE_A_X1, anim_q);
	area->y0 = SCENE_Y0;
	area->y1 = SCENE_Y1;
}

void cl_r2_card_rects(const cl_view *view, int anim_q, cl_r2_rect card[3])
{
	int i;

	memset(card, 0, sizeof *card * 3);
	if (!view)
		return;
	anim_q = anim_of(view, anim_q);
	if (view->card != CL_V_CARD_NONE)
		centre_card_rect(view, anim_q, &card[0]);
	if (live(view) && (view->drive == CL_V_DRIVE_TO1 || view->drive == CL_V_DRIVE_TO2))
		takeover_rect(anim_q, &card[1]);
	if (chip_text(view)) {
		card[2].x0 = CHIP_X0;
		card[2].y0 = CHIP_Y0;
		card[2].x1 = CHIP_X1;
		card[2].y1 = CHIP_Y1;
	}
	for (i = 0; i < 3; i++)
		if (card[i].x1 > card[i].x0) {
			int in = i == 2 ? 4 : CARD_RAD;	/* past the rim, and a card's bar */

			card[i].x0 += CARD_RAD;
			card[i].x1 -= CARD_RAD;
			card[i].y0 += in;
			card[i].y1 -= in;
		}
}

/* The static layers [from, to), and in dc what each is drawn by. 0, or -1 when there is no memory. */
static int make_stats(cl_r2 *r, int from, int to, r2_dc *dc)
{
	int k;

	for (k = from; k < to; k++, dc++) {
		r->stat[k] = malloc(sizeof(uint32_t) * CL_R2_W * CL_R2_H);
		if (!r->stat[k])
			return -1;
		dc->px = r->stat[k];
		dc->stride = CL_R2_W;
		dc->x0 = 0;
		dc->y0 = 0;
		dc->x1 = CL_R2_W;
		dc->y1 = CL_R2_H;
		dc->swap = r->swap;
		dc->r = r;
		dc->acc = C_ACCENT;
		dc->fade0 = dc->fade1 = 0;
	}
	return 0;
}

cl_r2 *cl_r2_create(int width, int height, int swap_rb)
{
	r2_dc dc[R2_STATS_CLOSED];
	cl_r2 *r;

	if (width < CL_R2_W || width > CL_CANVAS_MAX || height < CL_R2_H || height > CL_CANVAS_MAX)
		return NULL;
	r = calloc(1, sizeof *r);
	if (!r)
		return NULL;
	r->width = width;
	r->height = height;
	r->ox = (width - CL_R2_W) / 2;
	r->oy = (height - CL_R2_H) / 2;
	r->swap = swap_rb ? 1 : 0;
	r2_init_sine(r);
	if (r2_init_fonts(r) != 0 || r2_init_field(r) != 0 || r2_init_cars(r) != 0 ||
	    r2_init_sprites(r) != 0 || make_stats(r, 0, R2_STATS_CLOSED, dc) != 0) {
		cl_r2_destroy(r);
		return NULL;
	}
	r2_static_draw(&dc[R2_STAT_MANUAL], &dc[R2_STAT_DIM], 0, 1);
	r2_static_draw(&dc[R2_STAT_AUTO], NULL, 1, 1);
	return r;
}

int cl_r2_layered(cl_r2 *r)
{
	r2_dc dc[R2_STATS - R2_STAT_OPEN];

	if (r->stat[R2_STAT_OPEN + R2_STAT_AUTO])
		return 0;
	if (make_stats(r, R2_STAT_OPEN, R2_STATS, dc) != 0)
		return -1;
	r2_static_draw(&dc[R2_STAT_MANUAL], NULL, 0, 0);
	r2_static_draw(&dc[R2_STAT_AUTO], NULL, 1, 0);
	return 0;
}

void cl_r2_destroy(cl_r2 *r)
{
	int k;

	if (!r)
		return;
	r2_free_sprites(r);
	r2_free_cars(r);
	free(r->field);
	for (k = 0; k < R2_STATS; k++)
		free(r->stat[k]);
	free(r->atlas);
	free(r->goff);
	free(r);
}

uint32_t cl_r2_key(const cl_view *view, int anim_q, int level)
{
	int dim = view && !live(view);

	return (uint32_t)(dim ? 0 : anim_q) | (uint32_t)level << 16 | (dim ? 0x40000000u : 0u) | 0x80000000u;
}

void cl_r2_open(cl_r2 *r, int on)
{
	r->open = on && r->stat[R2_STAT_OPEN + R2_STAT_AUTO];
}

/* The open picture, in two steps around the frame's parts. With punch 0 every pixel of the QM area inside dc's
 * clip loses its top byte, and what is drawn on one puts it back. With punch 1 those that nothing was drawn on are
 * cleared. */
static void open_area(const r2_dc *dc, int anim_q, int punch)
{
	cl_r2_rect q;
	int x, y;

	cl_r2_qm_area(anim_q, &q);
	q.x0 = q.x0 > dc->x0 ? q.x0 : dc->x0;
	q.x1 = q.x1 < dc->x1 ? q.x1 : dc->x1;
	q.y0 = q.y0 > dc->y0 ? q.y0 : dc->y0;
	q.y1 = q.y1 < dc->y1 ? q.y1 : dc->y1;
	for (y = q.y0; y < q.y1; y++) {
		uint32_t *p = dc->px + (ptrdiff_t)y * dc->stride;

		for (x = q.x0; x < q.x1; x++)
			if (!punch)
				p[x] &= 0xFFFFFFu;
			else if (p[x] >> 24 == 0u)
				p[x] = 0u;
	}
}

static void open_parts(const r2_dc *dc, const cl_view *v, uint64_t t_ms, int anim_q, int level)
{
	const int open = dc->r->open && live(v);

	if (open)
		open_area(dc, anim_q, 0);
	frame_parts(dc, v, t_ms, anim_q, level);
	if (open)
		open_area(dc, anim_q, 1);
}

static void restore(const r2_dc *dc, const uint32_t *stat, const cl_r2_rect *q)
{
	int y;

	for (y = q->y0; y < q->y1; y++)
		memcpy(dc->px + (ptrdiff_t)y * dc->stride + q->x0, stat + (size_t)y * CL_R2_W + (size_t)q->x0,
		       sizeof(uint32_t) * (size_t)(q->x1 - q->x0));
}

/* The static layer between the layouts: the two layers mixed by anim_q, channel by channel (0: the manual one). */
static void cross_fade(const r2_dc *dc, const uint32_t *s0, const uint32_t *s1, int anim_q)
{
	uint32_t k = (uint32_t)(anim_q * 256 / CL_R2_ANIM_ONE), j = 256u - k;
	int x, y;

	for (y = 0; y < CL_R2_H; y++) {
		const uint32_t *a = s0 + (size_t)y * CL_R2_W, *b = s1 + (size_t)y * CL_R2_W;
		uint32_t *o = dc->px + (ptrdiff_t)y * dc->stride;

		for (x = 0; x < CL_R2_W; x++) {
			uint32_t rb = ((a[x] & 0xFF00FFu) * j + (b[x] & 0xFF00FFu) * k) >> 8 & 0xFF00FFu;
			uint32_t g = ((a[x] & 0xFF00u) * j + (b[x] & 0xFF00u) * k) >> 8 & 0xFF00u;

			o[x] = 0xFF000000u | rb | g;
		}
	}
}

int cl_r2_draw(cl_r2 *r, const cl_canvas *canvas, const cl_view *view, uint64_t t_ms, int anim_q, int level, int full,
	       cl_r2_rects *dirty)
{
	const cl_r2_rect *rects = NULL;
	const uint32_t *stat;
	uint32_t *const *lit;	/* the two layouts' static layers of a live picture */
	int n = 0, layout, i;
	r2_dc dc;

	if (!r || !canvas || !canvas->pixels || !view || canvas->width != r->width || canvas->height != r->height ||
	    canvas->stride < canvas->width || level < 0 || level >= CL_R2_LEVELS || anim_q < 0 ||
	    anim_q > CL_R2_ANIM_ONE)
		return -1;
	anim_q = anim_of(view, anim_q);
	layout = anim_q == 0 ? 0 : anim_q == CL_R2_ANIM_ONE ? 1 : -1;
	lit = r->stat + (r->open ? R2_STAT_OPEN : 0);
	stat = !live(view) ? r->stat[R2_STAT_DIM] : lit[layout == 1 ? R2_STAT_AUTO : R2_STAT_MANUAL];
	if (layout >= 0) {
		rects = layout ? rects_a : rects_m;
		n = layout ? N_RECTS_A : N_RECTS_M;
	}
	dc.px = canvas->pixels + (ptrdiff_t)r->oy * canvas->stride + r->ox;
	dc.stride = canvas->stride;
	dc.x0 = 0;
	dc.y0 = 0;
	dc.x1 = CL_R2_W;
	dc.y1 = CL_R2_H;
	dc.swap = r->swap;
	dc.r = r;
	dc.acc = C_ACCENT;
	dc.fade0 = dc.fade1 = 0;
	if (full || layout < 0) {
		uint32_t bg = r->swap ? ((C_BG_BOT & 0xFF00FF00u) | (C_BG_BOT >> 16 & 255u) | (C_BG_BOT & 255u) << 16) :
			      C_BG_BOT;
		int x, y;

		for (y = 0; y < canvas->height; y++) {
			uint32_t *row = canvas->pixels + (size_t)y * (size_t)canvas->stride;
			int in = y >= r->oy && y < r->oy + CL_R2_H;

			for (x = 0; x < canvas->width; x++)
				if (!in || x < r->ox || x >= r->ox + CL_R2_W)
					row[x] = bg;
		}
		if (layout >= 0) {
			cl_r2_rect all = { 0, 0, CL_R2_W, CL_R2_H };

			restore(&dc, stat, &all);
		} else {
			cross_fade(&dc, lit[R2_STAT_MANUAL], lit[R2_STAT_AUTO], anim_q);
		}
		open_parts(&dc, view, t_ms, anim_q, level);
		n = 0;	/* every part drawn once over the design box: no rectangle */
	}
	for (i = 0; i < n; i++) {
		r2_dc q = dc;

		restore(&dc, stat, &rects[i]);
		q.x0 = rects[i].x0;
		q.y0 = rects[i].y0;
		q.x1 = rects[i].x1;
		q.y1 = rects[i].y1;
		open_parts(&q, view, t_ms, anim_q, level);
	}
	if (dirty) {
		if (full || layout < 0) {
			dirty->n = 1;
			dirty->r[0].x0 = 0;
			dirty->r[0].y0 = 0;
			dirty->r[0].x1 = canvas->width;
			dirty->r[0].y1 = canvas->height;
		} else {
			dirty->n = n;
			for (i = 0; i < n; i++) {
				dirty->r[i].x0 = rects[i].x0 + r->ox;
				dirty->r[i].y0 = rects[i].y0 + r->oy;
				dirty->r[i].x1 = rects[i].x1 + r->ox;
				dirty->r[i].y1 = rects[i].y1 + r->oy;
			}
		}
	}
	return (int)(CL_R2_DRAWN_SAFETY | (qm_drawn(view, level) && !r->open ? CL_R2_DRAWN_QM : 0u));
}

int cl_r2_frame(cl_r2 *r, const cl_canvas *canvas, const cl_view *view, uint64_t t_ms, int anim_q, int level,
		cl_r2_rects *dirty)
{
	uint32_t key = view ? cl_r2_key(view, anim_q, level) : 0u;
	int i, found = -1, ret;

	if (!r || !canvas)
		return -1;
	if (r->open)
		key |= 0x20000000u;
	for (i = 0; i < CL_R2_BUFFERS; i++)
		if (r->bufs[i].px == canvas->pixels)
			found = i;
	ret = cl_r2_draw(r, canvas, view, t_ms, anim_q, level, found < 0 || r->bufs[found].key != key, dirty);
	if (found < 0) {
		found = (int)(r->next_buf % CL_R2_BUFFERS);
		r->next_buf++;
	}
	r->bufs[found].px = canvas->pixels;
	r->bufs[found].key = ret < 0 ? 0u : key;
	return ret;
}

int cl_r2_dump_live(cl_r2 *r, FILE *f, const cl_view *view, uint64_t t_ms, int anim_q, int level, int width,
		    int height)
{
	cl_canvas c;
	int ret = -1;

	if (!r || !f || !view || width != r->width || height != r->height)
		return -1;
	c.pixels = malloc(sizeof(uint32_t) * (size_t)width * (size_t)height);
	c.width = width;
	c.height = height;
	c.stride = width;
	if (c.pixels && cl_r2_draw(r, &c, view, t_ms, anim_q, level, 1, NULL) > 0) {
		if (r->swap)
			cl_canvas_swap_rb(&c);
		ret = cl_ppm_write(f, &c);
	}
	free(c.pixels);
	return ret;
}

int cl_r2_dump_ppm(FILE *f, const cl_view *view, uint64_t t_ms, int anim_q, int level, int width, int height)
{
	cl_r2 *r;
	int ret;

	if (!f || !view)
		return -1;
	r = cl_r2_create(width, height, 0);
	ret = cl_r2_dump_live(r, f, view, t_ms, anim_q, level, width, height);
	cl_r2_destroy(r);
	return ret;
}
