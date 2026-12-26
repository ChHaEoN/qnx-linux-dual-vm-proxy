/*
 * cl_r2.h -- the cluster's renderer v2: a prototype of the settled look, drawn from a cl_view (sdv/cluster).
 *
 * cl_r2_draw draws a cl_view into a canvas the caller owns (cl_render.h's cl_canvas and pixel, 0xFFRRGGBB, or
 * 0xFFBBGGRR for a renderer made with swap_rb): plain C99, integer arithmetic only, no clock, socket, signal or Screen
 * call. Its pixels are a pure function of (view, t_ms, anim_q, level) for a canvas of the renderer's size: t_ms selects
 * only the hazard's blink phase (1.5 Hz, lit for the first half of each cycle from t_ms 0, as v1's CL_HAZARD_BLINK_MHZ:
 * the arrows and the amber edge pulse) and the place of tier 3's spinner (CL_R2_SPIN_STEPS steps a turn, one a
 * CL_R2_SPIN_MS), anim_q the layout between manual (0) and autopilot (CL_R2_ANIM_ONE), and the accent with it (cyan to
 * turquoise while the drive state is autopilot or takeover 1; cyan in manual and takeover 2), and level the detail
 * level. What the renderer needs it has from cl_r2_create: no frame allocates.
 *
 * THE DESIGN. The look is drawn on a design box of CL_R2_W x CL_R2_H pixels, one pixel a design pixel, centred on the
 * canvas with the background around it; a canvas is at least the design box (smaller is refused: the glyph atlases are
 * fixed sizes) and at most CL_CANVAS_MAX on a side.
 *
 * THE LAYERS. What does not move is drawn once per renderer, for the manual (anim_q 0) and the autopilot
 * (CL_R2_ANIM_ONE) layout, into buffers of its own: the night and its vignette, the sky, the horizon's glow and fog,
 * the road of each layout's camera from edge to edge of the screen, the light under the ego car and the dials, and over
 * them the gauge face (unlit segments, ticks, numbers), the G-ball's rings, the steering arc's track, the telltales'
 * dark places, the SIM pill and the hairlines; in the autopilot layout the side strips' tracks instead of the dials. A
 * third static layer is the manual one dimmed: CL_V_SRC_NO_DATA and CL_V_SRC_BOOT have it and the manual layout,
 * whatever anim_q is. Each frame draws over it the safety layer (needle, lit segments, digits, set notch and readout,
 * gear, the G-ball's dot and the trail the view carries, the Long, Lat and steering values, the telltales' states, the
 * status bar's values, tags, chips, the NO DATA pill, cards, BACKUP tags and the edges: steady red in tier 3 and
 * takeover 2, amber in takeover 1, the hazard's amber pulse with its blink) and, from data only, the QM layer
 * (buildings, objects and their brackets, the traffic light, the path's ribbon, the nav card and the route line), then
 * the ego car over the scene (a picture of cl_car_ego.h, outlined amber while the hazard is on). The safety layer is
 * the same at every level and is drawn in every frame. Between the layouts the dials and the side strips fade into each
 * other, but the speed's digits (or their em dash) do not: they are drawn at full strength in exactly one place, the
 * dial's while anim_q is below 500 and the side strip's from 500, in both directions. The safety layer's glows are
 * drawn from sprites (each a falloff table of its size) built at cl_r2_create.
 *
 * THE LEVELS (the scene's detail drops first): 2 the full scene; 1 no buildings, objects as flat silhouettes; 0 no QM
 * scene: the QM-missing look by design, not a fault. The levels differ in detail only: none draws the QM layer at a
 * lower rate. A QM layer is drawn only while the view's source is
 * CL_V_SRC_PRIMARY, its qm byte is 1 and the level is above 0; otherwise the scene shows the QM-missing look (lanes
 * fading out ahead, a dark far field, the "ASSIST VIEW UNAVAILABLE" chip), and under CL_V_SRC_NO_DATA and CL_V_SRC_BOOT
 * the dimmed scene.
 *
 * THE DIRTY RECTANGLES. A whole frame (full 1) copies the static layer and draws every part once over the design box;
 * a dirty frame (full 0) restores from the static layer only the fixed rectangles of the layout (cl_r2.c) and draws
 * every part again clipped to each, and is drawn only onto a canvas that holds a frame this renderer drew with the same
 * cl_r2_key. The two give the same pixels only while nothing drawn per frame lies outside the rectangles, which the
 * tests hold: a dirty frame equals a whole draw of the same state. Between the two layouts (0 < anim_q <
 * CL_R2_ANIM_ONE) every frame is whole, over a cross-fade of the two static layers at anim_q (the static layer is
 * never drawn again after cl_r2_create; the frame's own parts move with anim_q). cl_r2_frame picks for the caller:
 * whole when the canvas's pixels are new to the renderer (it keeps the last key of up to CL_R2_BUFFERS of them) or
 * hold another key, dirty otherwise.
 *
 * THE VIEW. Only what it holds is drawn: a value is drawn while its CL_VF_* bit is set in valid, and as an em dash
 * otherwise, the clock's too; the cluster infers nothing. A hazard that is not known is an em dash in the triangle's
 * place, with no arrow, outline or pulse, and so is not the dark triangle of a hazard that is off. A field named in e03
 * has a small amber "!" beside its em dash; the autopilot's is in the drive tag's place. speed_backup and gear_backup
 * tag the one value they name, in either layout. In reverse the tag's place says REVERSE while no drive tag is there,
 * and no path and no nav card is drawn. The view is the renderer's input only: cl_show.c makes it from the cluster's
 * mode (cl_mode.h). The takeover card, like the takeover tag and edges, is drawn only while the source is
 * CL_V_SRC_PRIMARY or CL_V_SRC_BACKUP: under NO DATA it never covers the CL-E01 card. dark 1 leaves
 * the edges of a takeover 2 out of this frame; the card and the tag stay.
 */
#ifndef CL_R2_H_INCLUDED
#define CL_R2_H_INCLUDED

#include <stdint.h>
#include <stdio.h>

#include "cl_render.h"
#include "cl_state.h"

/* The design box. */
#define CL_R2_W 1920
#define CL_R2_H 1080
#define CL_R2_ANIM_ONE 1000	/* anim_q of the autopilot layout; 0 is the manual one */
#define CL_R2_LEVELS 3		/* detail levels 0..2 */
#define CL_R2_LEVEL_DEFAULT 2	/* design value until a budget check on the board names another */
#define CL_R2_RECTS_MAX 16
#define CL_R2_SPIN_STEPS 8	/* tier 3's spinner: places in a turn, */
#define CL_R2_SPIN_MS 125	/* and the ms it stands in each */
#define CL_R2_BUFFERS 4		/* canvases cl_r2_frame keeps the last key of */

/* What a frame drew, cl_r2_draw's and cl_r2_frame's return. CL_R2_DRAWN_SAFETY is the renderer's statement that it
 * drew the safety layer, which this renderer does in every frame it draws (not a check of pixels). */
#define CL_R2_DRAWN_SAFETY 1u
#define CL_R2_DRAWN_QM 2u

/* The view's source (tier) and drive state. */
#define CL_V_SRC_BOOT 0		/* the bulb check: every telltale lit, the clock, no value */
#define CL_V_SRC_NO_DATA 1	/* tier 3 */
#define CL_V_SRC_PRIMARY 2	/* tier 1 */
#define CL_V_SRC_BACKUP 3	/* tier 2 */
#define CL_V_DRIVE_MANUAL 0
#define CL_V_DRIVE_AUTO 1
#define CL_V_DRIVE_TO1 2	/* takeover request, level 1 */
#define CL_V_DRIVE_TO2 3	/* takeover request, level 2 */

/* The view's fields: a value is drawn only while its bit is set in valid. */
#define CL_VF_SPEED 0x0001u
#define CL_VF_SET 0x0002u
#define CL_VF_GEAR 0x0004u
#define CL_VF_AX 0x0008u
#define CL_VF_AY 0x0010u
#define CL_VF_STEER 0x0020u
#define CL_VF_HAZARD 0x0040u
#define CL_VF_ODO 0x0080u
#define CL_VF_TRIP 0x0100u
#define CL_VF_RANGE 0x0200u
#define CL_VF_TEMP 0x0400u
#define CL_VF_CLOCK 0x0800u
#define CL_VF_TAKEOVER 0x1000u
#define CL_VF_AUTOPILOT 0x2000u	/* in e03 only: the drive state is not known */

/* The full card (one at a time; tier 2's CL-E01, CL-E05 and CL-E03 are chips, not cards). */
#define CL_V_CARD_NONE 0
#define CL_V_CARD_E01 1		/* connection lost (tier 3) */
#define CL_V_CARD_E02 2		/* data rejected */
#define CL_V_CARD_E04 3		/* network link down */

/* The chip under a live source, one at a time: its text is cl_r2.c's. */
#define CL_V_CHIP_NONE 0
#define CL_V_CHIP_E01 1		/* the backup source is drawn: the primary is silent */
#define CL_V_CHIP_E05 2		/* the two sources disagree */
#define CL_V_CHIP_E02 3		/* the backup source is drawn: the primary's datagrams are refused */
#define CL_V_CHIP_E03_AUTOPILOT 4	/* the drive state is not known */
#define CL_V_CHIP_E03 5		/* values are missing */

/* QM objects, turns and traffic-light states. */
#define CL_V_OBJ_MAX 8
#define CL_V_OBJ_CAR 1
#define CL_V_OBJ_CYCLIST 2
#define CL_V_OBJ_MOTORBIKE 3
#define CL_V_TURN_STRAIGHT 0
#define CL_V_TURN_RIGHT 1
#define CL_V_TURN_LEFT 2
#define CL_V_LIGHT_RED 0
#define CL_V_LIGHT_AMBER 1
#define CL_V_LIGHT_GREEN 2

/*
 * The ranges a view's numbers are drawn in. A number outside its range is drawn at the range's edge (clamped where it
 * is drawn), never wrapped: the view's producer (cl_show.c, and a scene feed) may pass any int32.
 */
#define CL_V_X_CM_MAX 2000	/* a lateral place, +-20 m: about six lanes */
#define CL_V_Z_CM_MAX 20000	/* a distance ahead, 0..200 m: past the fog's far field */
#define CL_V_PATH_M_MAX 400	/* the planned path's length, 0..400 m */
#define CL_V_TRAIL_MAX 8	/* the G-ball's trail */
#define CL_V_TAKEOVER_FULL_S 10	/* the takeover countdown bar is full at 10 s (a design value) */

/* One QM object: its kind, its centre's lateral place (cm, positive right, +-CL_V_X_CM_MAX) and its rear's distance
 * ahead of the ego car's rear (cm, 0..CL_V_Z_CM_MAX). */
typedef struct cl_view_obj {
	uint8_t kind;
	int32_t x_cm;
	int32_t z_cm;
} cl_view_obj;

/* The QM scene, drawn from data only. */
typedef struct cl_view_qm {
	uint8_t n_obj;
	cl_view_obj obj[CL_V_OBJ_MAX];
	uint8_t path;		/* the planned path's ribbon, path_m ahead (0..CL_V_PATH_M_MAX) */
	int32_t path_m;
	uint8_t light;		/* a traffic light at (light_x_cm, light_z_cm), ranged as an object's, in light_state */
	int32_t light_x_cm;
	int32_t light_z_cm;
	uint8_t light_state;
	uint8_t nav;		/* the nav card: nav_turn in nav_dist_m into street */
	uint8_t nav_turn;
	int32_t nav_dist_m;
	char street[24];	/* ASCII, NUL-terminated */
	uint8_t route;		/* route left (route_hm, hundreds of metres) and arrival (arrive_min, of the day) */
	int32_t route_hm;
	int32_t arrive_min;
	uint8_t buildings;	/* the built-in massing beside the road (level 2 only) */
} cl_view_qm;

typedef struct cl_view {
	uint8_t source;		/* CL_V_SRC_* */
	uint8_t drive;		/* CL_V_DRIVE_* */
	uint16_t valid;		/* CL_VF_* */
	uint16_t e03;		/* the CL_VF_* fields that are missing: each has its amber mark */
	uint8_t card;		/* CL_V_CARD_* */
	uint8_t chip;		/* CL_V_CHIP_*, drawn while the source is primary or backup */
	uint8_t speed_backup;	/* 1: the speed is the backup source's, tagged */
	uint8_t gear_backup;	/* 1: the gear is the backup source's, tagged */
	uint8_t reverse;	/* 1: the car reverses: REVERSE in the tag's place, no path, no nav card */
	uint8_t hazard;		/* 0 or 1, drawn while CL_VF_HAZARD is set and the source is primary or backup */
	int32_t speed_kmh10;	/* tenths of km/h, 0..CL_SPEED_KMH10_MAX */
	int32_t needle_kmh10;	/* the needle's eased place, for the needle, the lit segments and the strip's bar */
	int32_t set_kmh10;	/* the set speed, tenths of km/h */
	int32_t ax_cms2;	/* longitudinal acceleration, cm/s^2, positive forward */
	int32_t ay_cms2;	/* lateral acceleration, cm/s^2, positive left */
	uint8_t n_trail;	/* the G-ball's trail: the last n_trail (ax, ay) before this frame's, oldest first */
	int16_t trail_ax[CL_V_TRAIL_MAX];
	int16_t trail_ay[CL_V_TRAIL_MAX];
	int32_t steer_d10;	/* tenths of a degree, positive left */
	int8_t gear;		/* 0 neutral, +n forward, -n reverse (no park value) */
	int32_t odo_km;
	int32_t trip_hm;	/* hundreds of metres */
	int32_t range_km;
	int32_t temp_c;		/* outside temperature, whole degrees C */
	int32_t clock_min;	/* minute of the day, 0..1439 */
	int32_t takeover_s;	/* takeover time left, whole seconds */
	int32_t card_age_s;	/* the card's "no data for N s"; negative: unknown */
	uint8_t dark;		/* 1: this frame is in a dark half of the red edges' alert */
	uint8_t qm;		/* 1: the QM scene below is fresh */
	cl_view_qm q;
} cl_view;

/* A rectangle of canvas pixels, [x0, x1) x [y0, y1), and the rectangles a frame wrote. */
typedef struct cl_r2_rect {
	int x0, y0, x1, y1;
} cl_r2_rect;

typedef struct cl_r2_rects {
	int n;
	cl_r2_rect r[CL_R2_RECTS_MAX];
} cl_r2_rects;

typedef struct cl_r2 cl_r2;

/*
 * A renderer for canvases of width x height, its static layers drawn: width CL_R2_W..CL_CANVAS_MAX, height
 * CL_R2_H..CL_CANVAS_MAX. swap_rb 1 draws 0xFFBBGGRR. NULL for a size outside those bounds or when memory runs out.
 */
cl_r2 *cl_r2_create(int width, int height, int swap_rb);
void cl_r2_destroy(cl_r2 *r);

/*
 * Draw view into canvas: whole (full 1) or by the layout's dirty rectangles (full 0, onto a canvas holding a frame of
 * the same cl_r2_key; whole all the same while 0 < anim_q < CL_R2_ANIM_ONE). The rectangles written, in canvas pixels,
 * go to dirty when it is not NULL (one, the whole canvas, for a whole frame). Returns the CL_R2_DRAWN_* mask, or -1 and
 * writes nothing when r, canvas, canvas->pixels or view is NULL, the canvas is not r's width x height or its stride is
 * below its width, level is outside 0..2 or anim_q outside 0..CL_R2_ANIM_ONE.
 */
int cl_r2_draw(cl_r2 *r, const cl_canvas *canvas, const cl_view *view, uint64_t t_ms, int anim_q, int level, int full,
	       cl_r2_rects *dirty);

/*
 * Open the picture over another layer (on 1) or not (0, the state at cl_r2_create): cl_layer.h's rule decides it.
 * Open, and while the source is live, the pixels of the QM area that nothing is drawn on are written 0, wholly
 * transparent, and every other pixel of the frame stays 0xFF in its top byte and is what the closed frame has there,
 * but for the road beside the QM area: it is drawn without its lines, which would not meet the layer below's.
 * The renderer's own QM scene and its "ASSIST VIEW UNAVAILABLE" chip are then not drawn: the layer below has both. The
 * ego car is. Under CL_V_SRC_NO_DATA and CL_V_SRC_BOOT the picture is closed whatever on is. The next cl_r2_frame
 * after a change is whole. on does nothing before cl_r2_layered.
 */
void cl_r2_open(cl_r2 *r, int on);

/* Make what the open picture needs, the two static layers without the road's lines: once, before the first frame, since a
 * frame allocates nothing. 0, or -1 when there is no memory (r is then only to be destroyed). */
int cl_r2_layered(cl_r2 *r);

/*
 * What a dirty frame needs of the canvas's last frame: the same layout, dimmed or not, and level. No more of the
 * view is in it: every part drawn per frame is drawn again in every dirty frame.
 */
uint32_t cl_r2_key(const cl_view *view, int anim_q, int level);

/* cl_r2_draw, whole or dirty as the canvas's pixels and their last key ask (THE DIRTY RECTANGLES). Returns as it. */
int cl_r2_frame(cl_r2 *r, const cl_canvas *canvas, const cl_view *view, uint64_t t_ms, int anim_q, int level,
		cl_r2_rects *dirty);

/*
 * The QM layer's area of the layout at anim_q, and the opaque inside of the cards view shows there (the centre card,
 * the takeover card, the tier-2 chip; an empty rectangle for one it does not show), in design pixels: tests hold the
 * safety layer the same at every level by them.
 */
void cl_r2_qm_area(int anim_q, cl_r2_rect *area);
void cl_r2_card_rects(const cl_view *view, int anim_q, cl_r2_rect card[3]);

/*
 * The dump: view drawn whole at (t_ms, anim_q, level) into a canvas of its own of width x height, by a renderer of its
 * own (never swapped), written to f as a PPM (cl_ppm_write). 0, or -1 when f or view is NULL, the size is one
 * cl_r2_create refuses, memory runs out or a write fails.
 */
int cl_r2_dump_ppm(FILE *f, const cl_view *view, uint64_t t_ms, int anim_q, int level, int width, int height);

/*
 * The same dump by the renderer r, refused (-1) at another size than its own, with the colours put back when r
 * draws swapped: no static layer is drawn again, so a live cluster's dump does not hold its frames, and with them its
 * heartbeat, for as long as a start takes.
 */
int cl_r2_dump_live(cl_r2 *r, FILE *f, const cl_view *view, uint64_t t_ms, int anim_q, int level, int width,
		    int height);

#endif /* CL_R2_H_INCLUDED */
