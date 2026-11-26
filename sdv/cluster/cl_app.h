/*
 * cl_app.h -- qnx-cluster's portable half: its command line, the one-shot dump, the test pattern and the live loop
 * (sdv/cluster; the project's local design notes, not in this tree).
 *
 * qnx-cluster, the cluster's QNX back end, is two files of its own: qnx_cluster.c holds the Screen calls and nothing
 * else, and cl_app.c holds the rest of the program in POSIX (C99's libm included, through cl_feed.c), so the same code
 * runs on Linux in the tests behind a display of their own. The decode, the step and the renderer are cl_feed.c,
 * cl_step.c and cl_render.c, taken unchanged.
 *
 *   qnx-cluster --render-state FILE --dump PATH [--size WxH]
 *   qnx-cluster --pattern [--route window|pixmap] [--size WxH] [--swap-rb]
 *   qnx-cluster [--route window|pixmap] [--size WxH] [--swap-rb] [--dump PATH]
 *
 * THE ONE SHOT. --render-state reads FILE, which must be exactly one 48-byte datagram, takes it as just accepted
 * (cl_feed_step at time 0 on a new step, so a datagram the decode drops is refused) and writes its dump (cl_dump_ppm:
 * the needle settled, the blink at its lit phase) to PATH as a PPM, as cluster-sim's --render-state does. No display,
 * socket, signal or clock is touched. The size defaults to 1920 x 1080.
 *
 * THE DISPLAY. The other two modes open the display on --route, window by default: the window route draws into the
 * window's own buffer, the pixmap route into a pixmap's buffer that is blitted into the window's (qnx_cluster.c). The
 * buffers are --size, or without it the size the new window's buffers have, taken as the display's (the buffer-size
 * assumption is unverified). One frame each frame period is drawn into the buffer, every pixel of it, and posted. The
 * pixel is cl_render.h's 0xFFRRGGBB; --swap-rb exchanges red and blue in every pixel of the frame before the post,
 * for a buffer that wants them the other way round. "qnx-cluster: ready" is printed once the display is open and, for
 * the cluster, the socket bound. The back end sets no window size, position or z-order: where the window sits beside
 * the launcher, and whether it fills the display, remains unverified.
 *
 * THE SIGNALS. SIGUSR1 is held off while the display is opened and while a frame or a dump is made, so it never ends a
 * blocking call of the back end's or the dump's write half done; one that comes meanwhile is taken as soon as the hold
 * ends. SIGTERM and SIGINT are never held, so a stop reaches a Screen call that waits: SIGTERM or SIGINT ends either
 * mode with exit 0, also when it cuts a frame's Screen call or the dump's write short and that fails (its lines are
 * then on stderr); one that cuts the open short may make the open fail, exit 1. The first of them puts back both
 * signals' default action, so should a Screen call not return even then, a second SIGTERM or SIGINT ends the process
 * at once, by that signal's default action and with no counts line.
 *
 * --pattern draws the test pattern (cl_app_pattern) each frame, opens no socket and ignores SIGUSR1.
 *
 * THE CLUSTER. One UDP socket is bound to the back end's address and port (on the Pi, every address and port 7190).
 * poll() waits for a datagram or the next frame, at most one frame period. Each pass reads at most CL_APP_DRAIN_MAX
 * datagrams, none once SIGTERM or SIGINT has come, and passes each to cl_feed_step with CLOCK_MONOTONIC in ms since the
 * start, read at its own receive; so a flood starves neither the frames nor the stop. Each frame calls cl_tick and
 * draws cl_render of the state at that time (the blink on this clock). SIGUSR1 only sets a flag; the loop then calls
 * cl_tick and writes the dump of the state as it then is (a stale slot or NO DATA drawn as such, never old values
 * redrawn as fresh) at the buffers' size to --dump's PATH, and prints "qnx-cluster: dump written". Without --dump, or
 * when the dump cannot be written, it says so on stderr and draws on. The dump is the renderer's own canvas, so
 * --swap-rb never changes it. At the end it prints one line of counts, as cluster-sim does:
 *   qnx-cluster: accepted N restarts N dropped length N magic N ... seq-zero N order N
 *
 * --size is WxH in decimal, from 320 x 120 to 16384 x 16384 (cl_render.h's bounds); outside them it is refused and
 * nothing is drawn. A refused command line, FILE or option exits 2, opens nothing and writes nothing; no argument's
 * value is printed. A display that cannot be opened or whose buffers are outside those bounds, a socket, clock or
 * poll() that fails, a frame that cannot be drawn or posted while no stop has come, and a one-shot dump that cannot be
 * written exit 1. Every value it draws is simulated, and it draws no counter: the counts go to stdout only.
 */
#ifndef CL_APP_H
#define CL_APP_H

#include <signal.h>
#include <stddef.h>
#include <stdint.h>

#include "cl_render.h"
#include "cl_step.h"

/* Design values. */
#define CL_APP_PERIOD_MS 40	/* the frame period: a frame each, and poll()'s longest wait */
#define CL_APP_DRAIN_MAX 64	/* datagrams read in one pass at most */
#define CL_APP_PATTERN_EDGE 40	/* the test pattern's border is the smaller side over this */
#define CL_APP_FULL_W 1920	/* the one shot's default size, the first display size */
#define CL_APP_FULL_H 1080

/* --route */
#define CL_APP_ROUTE_WINDOW 0	/* the window's own buffer (the default) */
#define CL_APP_ROUTE_PIXMAP 1	/* a pixmap's buffer, blitted into the window's (the alternative) */

/* The display, as the back end's open fills it. */
typedef struct cl_app_display {
	int width;		/* the buffers' size in pixels: every frame's, and the dump's */
	int height;
	/* The canvas of the next frame, width x height, in the buffer it is posted from. 0, or -1. */
	int (*frame)(void *impl, cl_canvas *canvas);
	/* Post the frame drawn into frame's canvas. 0, or -1. */
	int (*show)(void *impl);
	void *impl;
} cl_app_display;

/* What the back end hands cl_app_main. */
typedef struct cl_app_platform {
	/*
	 * Open the display on route (CL_APP_ROUTE_*) with buffers of width x height, or of the new window's own size when
	 * width is 0, and fill d. 0, or -1 after one line on stderr.
	 */
	int (*open)(cl_app_display *d, int route, int width, int height);
	uint32_t addr;		/* the socket's IPv4 address, in host order */
	uint16_t port;		/* the socket's port */
	int period_ms;		/* the frame period, 1..60000 */
} cl_app_platform;

/* qnx-cluster's main: the command line, then the one shot, the pattern or the cluster. Returns the exit status. */
int cl_app_main(int argc, char **argv, const cl_app_platform *platform);

/*
 * One pass of the cluster's read: up to CL_APP_DRAIN_MAX datagrams waiting on fd, which is non-blocking, each passed
 * to cl_feed_step on CLOCK_MONOTONIC in ms less start_ms, read at its own receive; none once *stop is set. Returns how
 * many were read, or -1 when a receive or the clock fails. buf holds size bytes, more than any datagram.
 */
int cl_app_drain(int fd, cl_step *ctx, unsigned char *buf, size_t size, uint64_t start_ms,
		 const volatile sig_atomic_t *stop);

/*
 * The test pattern into canvas: with t the smaller side over CL_APP_PATTERN_EDGE, a white border t pixels wide at the
 * four edges, a white square from the border to 4t at the top left, and red, green and blue bars from left to right
 * between the borders, each a third of the width between them. Every channel is 0 or 255. Returns 0, or -1 and writes
 * nothing for a canvas cl_render refuses.
 */
int cl_app_pattern(const cl_canvas *canvas);

#endif /* CL_APP_H */
