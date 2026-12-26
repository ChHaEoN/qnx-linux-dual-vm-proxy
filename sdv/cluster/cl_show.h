/*
 * cl_show.h -- what qnx-cluster's renderer v2 needs at run time, in one place: the mode, the backup source's
 * receiver, the G-ball's trail and the view (sdv/cluster).
 *
 * cl_app.c owns the sockets, the clock and the loop and reaches this through cl_app.h's table alone (cl_app_r2_ops):
 *
 *   cl_app.c -> cl_step (the primary) -> cl_show (cl_mode_in, cl_mode_step, the view) -> cl_r2_frame
 *
 * ONE FRAME. The caller has drained its sockets, read its clock and brought the step to now_ms by cl_tick.
 * cl_show_step then brings the backup's receiver to the same now_ms, fills the mode's inputs, makes one cl_mode_step
 * and maps it to the view; cl_show_frame draws that view and, once it is drawn, adds the frame's point to the trail.
 * A dump makes the step and the view the same way and draws whole at t_ms 0, unswapped; it adds no point.
 * A datagram's time is its read, so one that waited while a frame, a post or a dump blocked looks new. After a step of
 * CL_STALE_MS or more neither source is therefore taken over it: the primary by longest_gap_ms, the backup by being
 * given as lost for that one step. NO DATA then stands for a hold, though a feed may never have stopped.
 *
 * THE MAPPING, cl_show_view: a pure function and the only one there is. cl_mode has decided the source, the drive
 * state, the overlays and the errors; nothing is decided again here. Each value is in the view only under its own
 * condition, its CL_VF_* bit clear and its number 0 otherwise:
 *   speed, gear       by the mode's speed_src and gear_src, one by one: the primary's, or the backup's with that
 *                     value's own tag (speed_backup, gear_backup), or none. The needle is the step's eased one for
 *                     the primary and the speed itself for the backup.
 *   set speed, ax, ay, steering, odometer, trip, range, temperature
 *                     under the primary source and while the slot is fresh: an old value is not drawn as a live one.
 *                     While the primary comes back under the backup source (its hold) they stay away.
 *   takeover time     while the mode's countdown says that it came with the level shown.
 *   hazard            known while the source is live and the hazard slot is present; not known is not "off".
 * The card is set under NO DATA alone, so that none can cover a live value. There is one chip, by the order CL-E01,
 * CL-E05, CL-E02, CL-E03. The clock and the trail are not the mode's: cl_show_step adds them.
 *
 * THE LINK. cl_app_r2_ops's draw reads the network link of the interface --feed-link names (cl_net.h) before the step;
 * under NO DATA a link that is down is the card CL-E04, and one that is up or not known is CL-E01 or CL-E02 as before.
 *
 * NOT HERE. qm_fresh is 0: no scene feed comes to this program.
 *
 * A cl_show begins at cl_show_init with nothing: a process started again has no mode, no value and no trail of the one
 * before. Integer C99; no clock, socket, signal or Screen call, and no file name.
 */
#ifndef CL_SHOW_H
#define CL_SHOW_H

#include <stdint.h>
#include <stdio.h>

#include "cl_backup.h"
#include "cl_layer.h"
#include "cl_mode.h"
#include "cl_net.h"
#include "cl_r2.h"
#include "cl_step.h"

#define CL_SHOW_CLOCK_UNKNOWN (-1)	/* clock_min when nobody vouches for the time of day */
#define CL_SHOW_AGE_S_MAX 3600		/* from this age on a card says "No data" with no number */
#define CL_SHOW_SHOT_STEP_MS 100	/* cl_show_shot's step */

typedef struct cl_show {
	cl_r2 *r2;			/* the renderer, the caller's */
	int level;
	cl_mode mode;
	cl_backup_rx backup;		/* the second source, zeroed while no socket feeds it */
	uint8_t policy;			/* cl_mode_in's */
	cl_net net;			/* the network link; no name in a show that reads none */
	uint8_t qm_fresh;		/* the scene feed's; 0 in every program today */
	uint8_t n_trail;
	int16_t trail_ax[CL_V_TRAIL_MAX];	/* the last frames' points, oldest first */
	int16_t trail_ay[CL_V_TRAIL_MAX];
	int scene;			/* cl_show_scene's CL_SCENE_* */
	cl_layer layer;			/* CL_SCENE_GPU: the scene below, by its count, */
	const volatile uint32_t *beat;	/* read here, NULL while there is none, */
	volatile uint32_t *layout;	/* the layout it reads, */
	const volatile uint32_t *speed;	/* and its speed, as beat; */
	int beat_fd, layout_fd, speed_fd;	/* their objects, open while the pointers are not NULL */
	cl_match match;			/* whether it is of the speed that is shown; */
	int open;			/* the picture is open over it */
	uint8_t said;			/* a "shows" line was printed, for this source and card */
	uint8_t said_source;
	uint8_t said_card;
} cl_show;

void cl_show_init(cl_show *s, cl_r2 *r2, int level);

/* Which scene the shows made by cl_app_r2_ops from now on have (cl_layer.h): CL_SCENE_CPU until it is called. A back
 * end calls it before cl_app_main. */
void cl_show_scene(int scene);

/*
 * Take two options out of the arguments, before cl_app_main sees them, for the shows made by cl_app_r2_ops from now on:
 * --takeover-alert steady|afresh (cl_mode.h, THE POLICY), where afresh is the default with --renderer v2 and is taken
 * with that only, and --feed-link NAME (cl_net.h), with --renderer v2 only; NAME stays argv's. 0, or -1 after a line on
 * stderr. The one shot has neither.
 */
int cl_show_args(int *argc, char **argv);

/* The view of the mode m, made from in: the one mapping (THE MAPPING). The clock and the trail are left out of it. */
void cl_show_view(const cl_mode *m, const cl_mode_in *in, cl_view *v);

/*
 * One step of the mode at now_ms, the time step was brought to, and its view. longest_gap_ms is cl_mode_in's, over the
 * datagrams accepted since the last call; clock_min the minute of the day, or CL_SHOW_CLOCK_UNKNOWN.
 */
void cl_show_step(cl_show *s, const cl_step *step, uint64_t longest_gap_ms, int clock_min, uint64_t now_ms, cl_view *v);

/* v, cl_show_step's of now_ms, drawn into canvas by cl_r2_frame, then its point added to the trail. 0, or -1. */
int cl_show_frame(cl_show *s, const cl_canvas *canvas, const cl_view *v, uint64_t now_ms);

/*
 * The one shot's view of step, its last datagram taken as just accepted: the mode stepped every CL_SHOW_SHOT_STEP_MS
 * with that state until the bulb check, the hold and the layout's animation are over. Returns the layout, anim_q.
 */
int cl_show_shot(const cl_step *step, cl_view *v);

/* The end's counts under v2, after v1's line: the feed v2's drops and the backup's counters, a line each. */
void cl_show_counts(const cl_show *s, const cl_step *step, FILE *out);

#endif /* CL_SHOW_H */
