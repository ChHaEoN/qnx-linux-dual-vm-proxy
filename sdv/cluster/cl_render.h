/*
 * cl_render.h -- the cluster's portable renderer: cl_render, the dump and the PPM writer (sdv/cluster; the
 * project's local design notes, not in this tree).
 *
 * cl_render draws a cl_state (cl_state.h) into a canvas the caller owns: plain C99, integer arithmetic only, no clock,
 * socket or Screen call. It is a pure function of (state, t_ms) for a canvas of a given size: every visible pixel is
 * written, the stride's padding never, and t_ms selects only the hazard telltale's blink phase.
 *
 * The canvas is 32 bits a pixel, each pixel a uint32_t 0xFFRRGGBB (red in bits 16..23, blue in bits 0..7, the top byte
 * 0xFF). On a little-endian host its bytes in memory are B, G, R, 0xFF. The channel order of the display's buffer is
 * the back end's to set: cl_canvas_swap_rb turns every pixel into 0xFFBBGGRR (bytes R, G, B, 0xFF there). The PPM
 * writer and the dump read 0xFFRRGGBB.
 *
 * The layout is drawn in proportion on a design canvas of 320 x 120 units: one scale for both axes, the smaller of
 * width / 320 and height / 120, and the design box centred, with the background around it. At 320 x 120 a unit is a
 * pixel; at 1920 x 1080, the first display size, a unit is 6 pixels and the box has 180 rows of background above and
 * below. No resolution is compiled in, but a canvas is at least the design canvas: below it a unit is less than a pixel,
 * the letters (SIM among them) and the small digits are no longer drawn whole, and two values can share their digits'
 * pixels, so cl_render refuses it.
 *
 * What is drawn, by the display rules of cl_state.h:
 *   - the speed, (speed_kmh10 + 9) / 10 in whole km/h, so never below it, in seven-segment digits drawn as filled polygons, with km/h;
 *   - the needle on a dial of 0..300 km/h over 240 degrees, a tick every 10 km/h and a figure every 30, at needle_kmh10, only while fresh[CL_SLOT_V] is 1 and the
 *     mode is CL_MODE_LIVE, and hidden otherwise;
 *   - the gear as P R N D with one lit: N for 0, D for a forward gear, R for a reverse gear (P is never lit: the gear
 *     has no park value);
 *   - the steering bar (positive left fills to the left) and the acceleration bar (positive forward fills upward), each
 *     from its zero mark;
 *   - the set speed (Autoware's command) as a marker on the dial at ctl_kmh10 and a small readout beside its icon,
 *     (ctl_kmh10 + 5) / 10 in whole km/h: a set value, not the speed, so to the nearest;
 *   - the hazard telltale, red, while present[CL_SLOT_HAZARD] is 1, the mode is live and hazard is 1, for the first half of
 *     each cycle of CL_HAZARD_BLINK_MHZ, from t_ms 0; in the other half and while hazard is 0 it is not drawn at all
 *     (UN R121, 5.3.5), and while its state is not known "--" stands in its place;
 *   - NO DATA while the mode is CL_MODE_NO_DATA;
 *   - SIM, always: every value the cluster shows is simulated.
 * A periodic value (the speed, the gear, the steering, the acceleration, the set speed) is drawn only while its slot is
 * fresh and the mode is live; otherwise its place shows "--" in grey, and the needle and the set-speed marker are
 * hidden. So the cluster never draws a value, or a zero, that it did not receive. A value outside its display range in
 * cl_state.h is drawn at the range's edge. A present, fresh or hazard byte, which cl_state.h holds at 0 or 1, is read
 * as 1 when it is not 0, and any mode but CL_MODE_LIVE is NO DATA, so a mode byte that is neither never draws a value.
 */
#ifndef CL_RENDER_H
#define CL_RENDER_H

#include <stdint.h>
#include <stdio.h>

#include "cl_state.h"

/* The design canvas, in units (the test canvas is drawn at one pixel a unit), and the smallest canvas drawn on. */
#define CL_DESIGN_W 320
#define CL_DESIGN_H 120
/* A canvas is at most CL_CANVAS_MAX pixels wide and high. */
#define CL_CANVAS_MAX 16384
/* Design value: the hazard telltale blinks at 1.5 Hz on the receiver's clock, lit from t_ms 0. */
#define CL_HAZARD_BLINK_MHZ 1500

/* A pixel from its channels. */
#define CL_RGB(r, g, b) (0xFF000000u | ((uint32_t)(r) << 16) | ((uint32_t)(g) << 8) | (uint32_t)(b))

/* A canvas the caller owns: pixel (x, y) is pixels[y * stride + x], for 0 <= x < width and 0 <= y < height. */
typedef struct cl_canvas {
	uint32_t *pixels;
	int width;		/* pixels */
	int height;		/* pixels */
	int stride;		/* pixels from one row to the next, at least width */
} cl_canvas;

/*
 * Draw state into canvas, the blink at phase t_ms (any clock in ms; only the phase is read). Returns 0, or -1 and
 * writes nothing when canvas or state is NULL, canvas->pixels is NULL, the width is outside CL_DESIGN_W..CL_CANVAS_MAX
 * or the height outside CL_DESIGN_H..CL_CANVAS_MAX, or the stride is below the width.
 */
int cl_render(const cl_canvas *canvas, const cl_state *state, uint64_t t_ms);

/*
 * The dump's render: state with the needle settled at its target (needle_kmh10 taken as speed_kmh10) and the
 * blink at its lit phase (t_ms 0). Returns as cl_render.
 */
int cl_render_dump(const cl_canvas *canvas, const cl_state *state);

/*
 * The dump: cl_render_dump into a canvas of its own of width x height, written to f as a PPM (cl_ppm_write, which
 * flushes f). Returns 0, or -1 when f or state is NULL, the size is one cl_render refuses, the canvas cannot be
 * allocated, or a write fails, the flush's included. The back end opens f, and closes it: it checks fclose's return
 * too, since the close can still fail.
 */
int cl_dump_ppm(FILE *f, const cl_state *state, int width, int height);

/*
 * Write canvas to f as a binary PPM: "P6\n<width> <height>\n255\n", then R, G, B for each visible pixel, row by row
 * from the top; the stride's padding is not written. Then f is flushed. Any canvas of 1..CL_CANVAS_MAX on a side is
 * written. Returns 0, or -1 for a canvas that is no canvas (canvas or its pixels NULL, a side outside 1..CL_CANVAS_MAX,
 * a stride below the width) or a write that fails: the header's (a failed header write stops it, with no pixel
 * written), a pixel's (seen by the stream's error flag at the end) or the flush's. The caller still checks fclose.
 */
int cl_ppm_write(FILE *f, const cl_canvas *canvas);

/* Exchange the red and the blue channel of every visible pixel of a canvas cl_ppm_write takes; the padding is not
 * touched. */
void cl_canvas_swap_rb(const cl_canvas *canvas);

#endif /* CL_RENDER_H */
