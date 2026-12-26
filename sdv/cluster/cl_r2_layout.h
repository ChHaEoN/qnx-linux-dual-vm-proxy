/*
 * cl_r2_layout.h -- the renderer v2's layout, palette and drawing primitives, shared by cl_r2.c (the frame) and
 * cl_r2_static.c (the primitives, the glyph atlases and the static layer), and by the tests' driver (sdv/cluster).
 *
 * Alpha is 0..256 (256 opaque) in every primitive; r2_mix and the parts' progress k are 0..1000. Every coordinate is a
 * design pixel of the CL_R2_W x CL_R2_H box (cl_r2.h), x right and y down; a fixed-point value (suffix 16) is in 1/16
 * pixel. The values are design values, taken from the settled look's reference images and the mock renderer's
 * geometry; nothing here is measured. The manual layout is anim_q 0 and the autopilot layout CL_R2_ANIM_ONE (cl_r2.h);
 * between them every position is interpolated.
 */
#ifndef CL_R2_LAYOUT_H
#define CL_R2_LAYOUT_H

#include <stddef.h>
#include <stdint.h>

#include "cl_r2.h"

/* ------------------------------------------------------------------ the palette (night) */
#define C_BG_TOP CL_RGB(0x02, 0x0A, 0x0E)
#define C_BG_BOT CL_RGB(0x01, 0x04, 0x06)
#define C_POOL CL_RGB(0x06, 0x25, 0x30)
#define C_SKY_TOP CL_RGB(0x01, 0x05, 0x07)
#define C_HAZE CL_RGB(0x05, 0x1A, 0x22)
#define C_HORIZON CL_RGB(0x0C, 0x4A, 0x5A)
#define C_GROUND CL_RGB(0x05, 0x0C, 0x10)
#define C_ROAD CL_RGB(0x0E, 0x1B, 0x22)
#define C_LANE CL_RGB(0x9F, 0xEF, 0xFF)
#define C_ACCENT CL_RGB(0x38, 0xE1, 0xFF)	/* manual cyan */
#define C_AUTO CL_RGB(0x2B, 0xF5, 0xC4)	/* autopilot turquoise (SAE J3134) */
#define C_SET CL_RGB(0x8B, 0xEF, 0xFF)
#define C_LIT_FROM CL_RGB(0x05, 0x30, 0x3A)
#define C_LIT_MID CL_RGB(0x14, 0x97, 0xB8)
#define C_AUTO_MID CL_RGB(0x0F, 0xA8, 0x89)	/* the gauge's middle colour under the turquoise accent */
#define C_TEXT1 CL_RGB(0xE8, 0xFB, 0xFF)
#define C_TEXT2 CL_RGB(0x7F, 0xA6, 0xB0)
#define C_TEXT3 CL_RGB(0x3A, 0x58, 0x62)
#define C_LABEL CL_RGB(0x4E, 0x74, 0x80)
#define C_TRACK CL_RGB(0x0F, 0x22, 0x29)
#define C_NEEDLE CL_RGB(0xE8, 0xFF, 0xFF)
#define C_LAMP_OFF CL_RGB(0x12, 0x20, 0x26)	/* a traffic light's lamp in the scene, not lit */
#define C_GREEN CL_RGB(0x4A, 0xE8, 0xA6)
#define C_BEAM CL_RGB(0x2F, 0x6B, 0xFF)	/* the high beam: blue (UN R121, Table 1, item 3) */
#define C_RED CL_RGB(0xFF, 0x3B, 0x30)	/* ISO 2575: act now; the hazard triangle (UN R121, Table 1, item 6) */
#define C_AMBER CL_RGB(0xFF, 0x8A, 0x00)	/* ISO 2575: caution */
#define C_EDGE_AMBER CL_RGB(0xF5, 0xA5, 0x24)	/* the hazard's edge pulse and the ego car's outline */
#define C_CARD_RED CL_RGB(0x19, 0x0E, 0x13)
#define C_CARD_AMBER CL_RGB(0x1C, 0x14, 0x0A)
#define C_PILL_RED CL_RGB(0x2E, 0x08, 0x0A)
#define C_INK CL_RGB(0x14, 0x04, 0x04)
#define C_SHADE CL_RGB(0x05, 0x07, 0x0A)	/* the dials' calm ground over the scene */
#define C_HORIZON_A CL_RGB(0x0A, 0x4A, 0x3E)	/* the autopilot layout's horizon */
#define C_GLASS CL_RGB(0x0A, 0x1C, 0x22)
#define C_CAR CL_RGB(0x2C, 0x5A, 0x66)
#define C_CAR_DARK CL_RGB(0x12, 0x26, 0x2C)
#define C_GLASS_CAR CL_RGB(0x02, 0x10, 0x14)
#define C_TAIL CL_RGB(0xFF, 0x3A, 0x5C)
#define C_RIDER CL_RGB(0x6E, 0x8E, 0x96)
#define C_BUILDING CL_RGB(0x08, 0x1E, 0x26)

/* ------------------------------------------------------------------ the scene's two cameras */
/* A camera stands H mm over the road and looks down by its pitch (sine and cosine in 1/16384): the point (x, y, z) mm,
 * x right and y up from the road, z ahead of the camera's foot, is zc = z ct - (y - H) st deep and is seen at
 * cx + F x / zc, cy - F ((y - H) ct + z st) / zc, with the horizon HOR at cy - F st / ct. clcar.py draws the ego car's
 * pictures for the same two cameras; D is the ego car's middle, EGO_REAR_MM before it its rear. */
#define CAM_M_CX 1015
#define CAM_M_HOR 340
#define CAM_M_F 880
#define CAM_M_H 5500
#define CAM_M_D 11000
#define CAM_M_ST 3266		/* 11.5 degrees */
#define CAM_M_CT 16055
#define CAM_A_CX 960
#define CAM_A_HOR 330
#define CAM_A_F 1150
#define CAM_A_H 6600
#define CAM_A_D 13000
#define CAM_A_ST 3686		/* 13 degrees */
#define CAM_A_CT 15964
#define EGO_REAR_MM 2380
#define EGO_LEN_MM 4800
#define LANE_MM 3600		/* three lanes, the ego lane centred */
#define ROAD_HALF_MM 5400
#define LANE_CUT0_MM 10000	/* with no assist scene the lanes fade out from here ahead of the ego car's middle */
#define LANE_CUT1_MM 18000	/* to here */
#define FOG_MM 60000		/* the fog's reach */

/* ------------------------------------------------------------------ the manual layout */
#define TT_Y 56			/* the telltale row's centre line */
#define TT_HAIR 110
#define TT_LEFT_X 96
#define TT_RIGHT_X 1824
#define TT_BEAM_X 220
#define TT_FOG_X 320
#define TT_WARN_X 700		/* the hazard triangle */
#define TT_FAULT_X 790		/* the cluster-fault telltale */
#define TT_AMBER_X 1500		/* the amber faults' place */
#define SIM_X0 1648
#define SIM_X1 1744
#define STATUS_HAIR 1016
#define STATUS_Y 1052		/* the status bar's baseline */
#define STATUS_ODO_X 96		/* the status bar's ends */
#define STATUS_RANGE_X 1824
#define G_CX 330		/* the gauge */
#define G_CY 600
#define G_R 212			/* the segments' outer radius */
#define G_SEG_H 22
#define G_SEGS 60
#define G_VMAX 240
#define G_NUM_R 154
#define G_A0 2400		/* the scale's ends, 0.1 degree anticlockwise from 3 o'clock: 0 km/h at 240, */
#define G_A1 -600		/* 240 km/h at -60 */
#define G_BOX 232		/* half the box of the gauge's field table (r2_field) */
#define GB_CX 1600		/* the G-ball */
#define GB_CY 480
#define GB_R 150
#define GB_VALUE_DX 93		/* Long and Lat stand this far left and right of the ball's middle */
#define GB_LABEL_Y 658
#define GB_VALUE_Y 707
#define ST_CX 1600		/* the steering arc */
#define ST_CY 906
#define ST_R 110
#define ST_LABEL_Y 748
#define ST_VALUE_Y 852
#define GEAR_X 1838
#define GEAR_Y0 372
#define GEAR_STEP 84
#define SCENE_M_X0 560		/* the QM layer's area */
#define SCENE_M_X1 1420
#define SCENE_A_X0 230
#define SCENE_A_X1 1690
#define SCENE_Y0 112
#define SCENE_Y1 1016
#define STRIP_L_X 112		/* the autopilot's side strips: their centre lines */
#define STRIP_R_X 1830
#define SL_BAR_X 34		/* the speed's bar, 0 at Y1 and G_VMAX at Y0 */
#define SL_BAR_Y0 420
#define SL_BAR_Y1 720
#define SL_SPEED_Y 560
#define SR_GEAR_Y 470
#define SR_BALL_Y 590
#define SR_BALL_R 30
#define SR_AX_Y 654
#define SR_LABEL_Y 720
#define SR_STEER_Y 752
#define ASSIST_M_Y 940		/* the "ASSIST VIEW UNAVAILABLE" chip's centre line: under the manual layout's car, */
#define ASSIST_A_Y 168		/* and over the autopilot's, whose car stands lower */
#define EDGE_W 48		/* the edges' glow */
#define R2_SPEED_HANDOVER 500	/* the speed's digits: the dial's below this anim_q, the side strip's from it */

/* ------------------------------------------------------------------ the primitives (cl_r2_static.c) */
/* The fonts, numbered as cl_font_inter.h numbers them (cl_r2_static.c checks it): Inter's weight and size in pixels. */
#define F_D132 0		/* Light 132: the speed's digits */
#define F_D76 1			/* Light 76: the strips' digits, the gear engaged */
#define F_G54 2			/* Regular 54: the strip's gear */
#define F_V42 3			/* Light 42: values */
#define F_H40 4			/* Semibold 40: the cards' headlines */
#define F_G30 5			/* Medium 30: the gears not engaged */
#define F_B24 6			/* Semibold 24: the set speed, a card's instruction */
#define F_T22 7			/* Medium 22: text, the gauge's numbers */
#define F_L22 8			/* Semibold 22, tracked: the pills' capitals */
#define F_L18 9			/* Semibold 18, tracked: labels, capitals */
#define F_T17 10		/* Medium 17: small text, the status bar's values */
#define F_L16 11		/* Semibold 16, tracked: small labels */
#define F_L14 12		/* Semibold 14, tracked: the smallest labels */
#define R2_FONTS 13

typedef struct r2_cam {
	int32_t cx, hor, f, h, d, st, ct;
} r2_cam;

/* A drawing target: px is the design box's origin on the canvas; nothing is written outside the clip. */
typedef struct r2_dc {
	uint32_t *px;
	int stride;
	int x0, y0, x1, y1;	/* the clip, design pixels */
	int swap;		/* 1: colours are written 0xFFBBGGRR */
	const cl_r2 *r;		/* the glyph atlases and the glow sprites */
	uint32_t acc;		/* the frame's accent (cl_r2.c); unused by the static layer */
	int fade0, fade1;	/* when fade1 is above fade0, r2_poly fades out over R2_FADE pixels to these columns */
} r2_dc;

#define R2_FADE 160		/* the assist scene's sides: it has no box, so what is drawn in it thins out */

/* The static layers: the manual layout, the autopilot's, and the manual one dimmed (NO DATA and the bulb check). */
#define R2_STAT_MANUAL 0
#define R2_STAT_AUTO 1
#define R2_STAT_DIM 2
#define R2_STATS_CLOSED 3	/* those above: made at cl_r2_create */
#define R2_STAT_OPEN 3		/* + R2_STAT_MANUAL or R2_STAT_AUTO: the open picture's, made by cl_r2_layered */
#define R2_STATS 5

/* The gauge's field table: what the speed lights at each pixel of its box. ang is the pixel's place on the scale, 0 at
 * 0 km/h to 3000 at G_VMAX (tenths of a degree); soft how much, 0..255: in the band the segment's coverage and the glow
 * round it, inside it the sweep behind the needle by its distance from the middle. */
#define R2_FIELD_NONE 0
#define R2_FIELD_BAND 1
#define R2_FIELD_SWEEP 2
typedef struct r2_field {
	uint16_t ang;
	uint8_t kind, soft;
} r2_field;

/* The ego car's picture for one camera, decoded: the left half, w x h from y0 below the horizon, its right edge at the
 * camera's centre column. px is 0xAARRGGBB, or 0xAABBGGRR for a renderer made with swap_rb. rim is the hazard's outline
 * round it, 0..255, on the picture's box grown by R2_RIM to the left, above and below. */
#define R2_RIM 14
typedef struct r2_car {
	int w, h, y0;
	uint32_t *px;
	uint8_t *rim;
} r2_car;

/* A glow sprite: the falloff of a glow of radii (rx, ry), 0..1024 a pixel over its (2 rx + 1) x (2 ry + 1) box. A glow
 * of the safety layer has one (cl_r2_static.c's list); the QM layer's are computed as they are drawn. */
#define R2_GLOW_SPRITES 6
typedef struct r2_sprite {
	int rx, ry;
	uint16_t *w;
} r2_sprite;

struct cl_r2 {
	int width, height, ox, oy, swap;
	uint32_t *stat[R2_STATS];	/* the static layers; CL_R2_W x CL_R2_H each, or NULL */
	r2_field *field;	/* the gauge's, (2 G_BOX) x (2 G_BOX) */
	r2_car car[2];		/* the ego car: the manual camera's, the autopilot's */
	uint8_t *atlas;		/* the decoded glyphs, 0..255 coverage */
	uint32_t *goff;		/* each glyph's offset in atlas */
	int16_t gidx[R2_FONTS][128];	/* a font's glyph by its one-byte code, -1: none */
	int32_t sinq[901];	/* sin of 0.0..90.0 degrees in tenths, x 16384 */
	struct {
		const uint32_t *px;
		uint32_t key;
	} bufs[CL_R2_BUFFERS];
	unsigned next_buf;
	unsigned static_draws;	/* r2_static_draw's calls: two at cl_r2_create, two at cl_r2_layered, none per frame (tests read it) */
	r2_sprite glow[R2_GLOW_SPRITES];	/* built at cl_r2_create; they change no pixel */
	int n_glow;
	int glow_off;		/* 1: no sprite is used (tests compare the two) */
	int open;		/* cl_r2_open's */
};

/* Text flags. */
#define TX_LEFT 0
#define TX_CENTRE 1
#define TX_RIGHT 2
#define TX_TABULAR 4		/* digits in cells as wide as the widest digit */

int r2_init_fonts(cl_r2 *r);
int r2_init_field(cl_r2 *r);	/* the gauge's field table; after r2_init_sine */
int r2_init_cars(cl_r2 *r);	/* the ego car's pictures and their outlines */
void r2_free_cars(cl_r2 *r);
void r2_init_sine(cl_r2 *r);
int32_t r2_sin(const cl_r2 *r, int32_t d10);	/* sin of d10 tenths of a degree, x 16384 */
int32_t r2_cos(const cl_r2 *r, int32_t d10);
int64_t r2_isqrt(int64_t v);
uint32_t r2_mix(uint32_t a, uint32_t b, int k);	/* a to b by k/1000 */
uint32_t r2_dim(uint32_t c, int k);		/* c x k/1000 */
r2_cam r2_cam_at(int anim_q);

void r2_fill(const r2_dc *dc, int x0, int y0, int x1, int y1, uint32_t col);
void r2_blend(const r2_dc *dc, int x0, int y0, int x1, int y1, uint32_t col, int a);
void r2_pixel(const r2_dc *dc, int x, int y, uint32_t col, int a);
void r2_disc(const r2_dc *dc, int32_t cx16, int32_t cy16, int32_t r16, uint32_t col, int a);
void r2_ring(const r2_dc *dc, int32_t cx16, int32_t cy16, int32_t rin16, int32_t rout16, uint32_t col, int a);
void r2_glow(const r2_dc *dc, int cx, int cy, int rx, int ry, uint32_t col, int a);	/* by a sprite */
int r2_init_sprites(cl_r2 *r);
void r2_free_sprites(cl_r2 *r);
void r2_poly(const r2_dc *dc, const int32_t *xy16, int n, uint32_t col, int a);
void r2_line(const r2_dc *dc, int32_t x0, int32_t y0, int32_t x1, int32_t y1, int32_t w16, uint32_t col, int a);
void r2_rrect(const r2_dc *dc, int x0, int y0, int x1, int y1, int rad, uint32_t col, int a);
void r2_rrect_line(const r2_dc *dc, int x0, int y0, int x1, int y1, int rad, int w, uint32_t col, int a);
void r2_stroke(const r2_dc *dc, const int32_t *xy16, int n, int closed, int32_t w16, uint32_t col, int a);
void r2_taper(const r2_dc *dc, int32_t x0, int32_t y0, int32_t x1, int32_t y1, int32_t w0, int32_t w1, uint32_t col,
	      int a);
void r2_arc(const r2_dc *dc, int cx, int cy, int r16, int w16, int32_t a0_d10, int32_t a1_d10, uint32_t col, int a);
int text_draw(const r2_dc *dc, int font, int x, int y, const char *s, uint32_t col, int a, int flags);
int text_width(const cl_r2 *r, int font, const char *s, int flags);

void r2_field_draw(const r2_dc *dc, int32_t place, int a);	/* the gauge's lit part, the needle at place 0..3000 */

/* The static layer of the autopilot layout (a 1), drawn into dc (whole), or of the manual one (a 0) into dc and dimmed
 * into dim: one pass, since the two differ in the road alone. */
void r2_static_draw(const r2_dc *dc, const r2_dc *dim, int a, int lines);

/* The ego car's picture at anim_q over what is there, its colours x dim/1000; outline above 0 draws the hazard's amber
 * outline round it at that alpha. r2_car_place is the picture chosen at anim_q and where it is drawn. */
int r2_car_place(const cl_r2 *r, int anim_q, int *cx, int *y0);
void r2_car_draw(const r2_dc *dc, int anim_q, int dim, int outline);

/* Interpolation of the layout (cl_r2.c): each part's progress, 0..1000, at anim_q. */
int r2_gauge_k(int anim_q);	/* the gauge: 1000 in the manual layout */
int r2_right_k(int anim_q);	/* the right column */
int r2_strip_k(int anim_q);	/* the autopilot's side strips: 1000 in the autopilot layout */

/* The shapes the static layer draws dark and the frame lit. */
void r2_arrow(const r2_dc *dc, int side, int k, int filled, uint32_t col, int a);	/* side -1 left, 1 right */
void r2_triangle(const r2_dc *dc, uint32_t col, int a);
void r2_fault(const r2_dc *dc, uint32_t col);
void r2_info(const r2_dc *dc, uint32_t col);
void r2_lamps(const r2_dc *dc, uint32_t beam, uint32_t fog);

#endif /* CL_R2_LAYOUT_H */
