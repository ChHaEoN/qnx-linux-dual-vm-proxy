/*
 * cl_budget.h -- the renderer v2's looks, its budget script and its verdict-only budget check (sdv/cluster).
 *
 * THE LOOKS. cl_budget.c holds the settled looks as views (cl_r2.h), in a table: live-later, live-now, hazard,
 * qm-missing, values-missing, backup-source, no-data, autopilot, takeover-1, takeover-2 and the bulb check (boot).
 * Every value in them is a simulated display value. A look's own anim_q is CL_R2_ANIM_ONE for autopilot, 300 for
 * takeover 1 (a frame about 70 % into the return animation, the design's reference image) and 0 for the others:
 * takeover 2 is the manual layout.
 *
 * THE SCRIPT. cl_budget_script gives frame i of the design window, CL_BUDGET_WINDOW_MS at CL_BUDGET_PERIOD_MS: each
 * look in the table's order, its values moving a little from frame to frame (the G-ball's trail holding the frames
 * before), the hazard over both phases of its blink, the animation from manual to autopilot, and takeover 1 as the
 * return animation and then the manual layout with its card; t_ms is i x CL_BUDGET_PERIOD_MS. i past the window wraps.
 * The two animations are its only frames between the layouts (48 in the window): each is a whole frame over a
 * cross-fade of the static layers (cl_r2.h), never a new static draw.
 *
 * THE CHECK. cl_budget_check draws the script's frames 0..frames - 1 back to back at each level asked (L2, then L1,
 * then L0 for "all"), each by cl_r2_frame into the canvas io's frame gives and posted by io's show, and reads io's
 * clock before the canvas is taken and after the post. A frame whose time is more than CL_BUDGET_PERIOD_MS is an
 * overrun (one of exactly the period is not). A level passes when its overruns are at most CL_BUDGET_OVERRUNS_PER_100
 * in 100 frames (overruns x 100 <= frames x CL_BUDGET_OVERRUNS_PER_100) and every frame drew the safety layer (its
 * drawn mask, after io's mask when there is one, holds CL_R2_DRAWN_SAFETY). For each level it prints one line to out
 * and nothing else:
 *   CLB L<n> PASS
 *   CLB L<n> FAIL
 * No frame time, count or figure is printed, returned or kept. The verdict is meant to be taken on the board; on
 * any other host it times that host, not the board.
 *
 * WHAT THE VERDICT RESTS ON. The safety term reads CL_R2_DRAWN_SAFETY, the renderer's statement that it drew the
 * safety layer, not a check of pixels: cl_r2_draw sets it in every frame it draws, so in qnx-cluster (no io mask) the
 * term fails only with a renderer that stops drawing the layer in some frame (a later one that skips layers); the
 * tests prove the term through io's mask. The levels differ in detail only: none draws the QM layer at half rate,
 * since that layer is to move to the GPU and this renderer stays as the fallback. Every level draws the QM layer in
 * every frame it draws one in. Each post is of the whole buffer (the display's show takes no rectangles): the post of
 * the dirty rectangles is not built by decision, since it changes how the window is posted, and the whole post can
 * only make the check harder than that form.
 */
#ifndef CL_BUDGET_H
#define CL_BUDGET_H

#include <stdint.h>
#include <stdio.h>

#include "cl_r2.h"
#include "cl_render.h"

/* Design values. */
#define CL_BUDGET_PERIOD_MS 40		/* the frame period, cl_app.h's CL_APP_PERIOD_MS */
#define CL_BUDGET_WINDOW_MS 60000	/* the window the script spans */
#define CL_BUDGET_OVERRUNS_PER_100 1	/* overruns a level may have in 100 frames */

/* What the check draws into and times by. */
typedef struct cl_budget_io {
	int (*now_us)(void *ctx, uint64_t *us);	/* a monotonic clock in us: 0, or -1 */
	int (*frame)(void *ctx, cl_canvas *canvas);	/* the next frame's canvas: 0, or -1 */
	int (*show)(void *ctx);				/* post it: 0, or -1 */
	unsigned (*mask)(void *ctx, unsigned drawn);	/* NULL, or what the check takes as the frame's drawn mask */
	void *ctx;
} cl_budget_io;

/* The looks: how many, look i's name (NULL outside 0..looks - 1), and look i as a view and its own anim_q (0, or -1
 * outside 0..looks - 1). */
int cl_budget_looks(void);
const char *cl_budget_look_name(int i);
int cl_budget_look(int i, cl_view *view, int *anim_q);

/* The script: frames in the window, and frame i as a view, its t_ms and its anim_q. Returns the look it shows. */
unsigned cl_budget_frames(void);
int cl_budget_script(unsigned i, cl_view *view, uint64_t *t_ms, int *anim_q);

/*
 * The check at levels "0", "1", "2" or "all", frames frames each, by r into io's canvases, its lines to out. Returns 0
 * after each level's line (PASS or FAIL alike), -1 when io's clock, frame or show or the renderer fails (the levels
 * done by then printed, nothing for the one it failed in), or -2 and prints nothing for a levels string other than
 * those four, frames 0, or a NULL argument.
 */
int cl_budget_check(cl_r2 *r, const char *levels, unsigned frames, const cl_budget_io *io, FILE *out);

#endif /* CL_BUDGET_H */
