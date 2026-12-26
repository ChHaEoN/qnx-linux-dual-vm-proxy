/*
 * cl_app.h -- qnx-cluster's portable half: its command line, the one-shot dump, the test pattern and the live loop
 * (sdv/cluster).
 *
 * qnx-cluster, the cluster's QNX back end, is two files of its own: qnx_cluster.c holds the Screen calls and the link
 * region's attach (hyp_shm.h) and nothing else, and cl_app.c holds the rest of the program in POSIX (C99's libm
 * included, through cl_feed.c), so the same code runs on Linux in the tests behind a display and a region of their own.
 * The decode, the step, the renderer and the link are cl_feed.c, cl_step.c, cl_render.c and cl_link.c, taken
 * unchanged.
 *
 *   qnx-cluster --render-state FILE --dump PATH [--size WxH]
 *   qnx-cluster --pattern [--route window|pixmap] [--size WxH] [--swap-rb]
 *   qnx-cluster [--route window|pixmap] [--size WxH] [--swap-rb] [--dump PATH]
 *   qnx-cluster --source link [--link shmem|udp] [--bind ADDR --peer ADDR] [--route window|pixmap] [--size WxH]
 *               [--swap-rb] [--dump PATH]
 *   qnx-cluster --source score --score-lib FILE --score-config FILE [the third's options]
 *   qnx-cluster --budget-check 0|1|2|all [--renderer v2] [--route window|pixmap] [--size WxH] [--swap-rb]
 *   and --renderer v1|v2 with the first and the third; with v2 also --level 0|1|2, and --clock with the third;
 *   and --heartbeat with the second to the fifth; and --feed-bind ADDR and --feed-peer ADDR, or --feed-ends FILE,
 *   with the third and --source score
 *
 * THE RENDERER. --renderer v1, the default, draws by cl_render as below, and every frame and dump of v1 is unchanged.
 * --renderer v2 draws by the back end's cl_app_r2 table (cl_show.h, which holds the cluster's mode, its backup source
 * and the view, over the renderer cl_r2.h): whole or by the layout's dirty rectangles (the first frame into each
 * buffer whole), at --level (CL_APP_LEVEL_DEFAULT). v2 needs buffers of at least CL_APP_FULL_W x CL_APP_FULL_H: a
 * smaller --size is refused, and a display whose buffers are smaller exits 1. With --swap-rb v2 draws its pixels
 * swapped itself; its dump is never swapped. A back end whose platform carries no table (r2 NULL) refuses --renderer
 * v2 and --budget-check: not built in. cl_app.c names no v2, mode or backup function, so a build without the v2
 * sources still links. Under v2 the first frame, and each one that shows another source or card than the one before,
 * prints one line, "qnx-cluster: shows BOOT|NO-DATA|PRIMARY|BACKUP card none|E01|E02"; and at the end, after v1's
 * line of counts, two: the feed v2's drops by name and the backup source's counters (cl_show_counts).
 *
 * THE TIME OF DAY. v2's clock is an em dash unless --clock is given, and then it is the host's local time: only who
 * set that clock can say that it is right, and a date before 2026 stays an em dash. Nothing else reads it: every time
 * rule is on CLOCK_MONOTONIC.
 *
 * THE SECOND SOURCE. Under v2, and where the platform names a backup_port, a second UDP socket is bound to the same
 * address at that port and read beside the feed's, each pass at most CL_APP_DRAIN_MAX datagrams of its own with the
 * clock read at each, into the table's backup. It never ends the program: if it cannot be opened, or a receive on it
 * fails, one line says so, it is closed, and the cluster runs on without it.
 *
 * THE HEARTBEAT. With --heartbeat one byte goes to descriptor CL_SUPER_HEARTBEAT_FD (cl_super.h) after each frame
 * that was posted, under both renderers and in every live form: it says "a frame reached the display", not that the
 * feeds are well, and comes from no thread or timer. Before anything is opened the descriptor must be a pipe open for
 * writing, or the program exits 2; it is then made close-on-exec and non-blocking, and SIGPIPE is ignored. A byte a
 * full pipe does not take is dropped; another error is one line and the end of the beats, not of the frames.
 * Not checked on the board: a dirty frame draws only the layout's rectangles over the buffer's last frame, so v2 (and
 * the budget check) rest on Screen keeping a posted buffer's pixels as the renderer drew them until that buffer is the
 * render buffer again. If it does not hold, the screen shows stale pixels outside the rectangles while the budget
 * verdict is still printed. A dump of the shown buffer has to be compared with v2's whole draw before v2's verdict is
 * taken.
 *
 * THE BUDGET CHECK. --budget-check opens the display as the cluster does (no socket, no signal handler: SIGTERM and
 * SIGINT end it by their default action), plays the budget script (cl_budget.h) through v2 into the display's buffers
 * at the level given, or L2, L1 and L0 for all, timing each frame on the platform's now_us (CLOCK_MONOTONIC when it is
 * NULL), and prints only its verdict, one line a level: "CLB L<n> PASS" or "CLB L<n> FAIL". It exits 0 after its lines,
 * 1 when the display, the renderer, a frame, a post or the clock fails. It takes --renderer v2, --route, --size and
 * --swap-rb only, and implies v2. Each post is of the whole buffer (the display's show takes no rectangles).
 *
 * THE ONE SHOT. --render-state reads FILE, which must be exactly one 48-byte datagram, takes it as just accepted
 * (cl_feed_step at time 0 on a new step, so a datagram the decode drops is refused) and writes its dump (cl_dump_ppm:
 * the needle settled, the blink at its lit phase) to PATH as a PPM, as cluster-sim's --render-state does. Under v2
 * FILE may also be one 96-byte datagram, a drop of which is named by its own rule, and the dump is the look the
 * cluster settles in under that state held: after the bulb check, the hold and the layout's animation, at t_ms 0
 * (cl_show_shot). No display, socket, signal or clock is touched. The size defaults to 1920 x 1080.
 *
 * THE DISPLAY. The other two modes open the display on --route, window by default: the window route draws into the
 * window's own buffer, the pixmap route into a pixmap's buffer that is blitted into the window's (qnx_cluster.c). The
 * buffers are --size, or without it the size the new window's buffers have, taken as the display's (the buffer-size
 * assumption is not checked). One frame each frame period is drawn into the buffer, every pixel of it, and posted. The
 * pixel is cl_render.h's 0xFFRRGGBB; --swap-rb exchanges red and blue in every pixel of the frame before the post, for
 * a buffer that wants them the other way round. "qnx-cluster: ready" is printed once the display is open and, for the
 * cluster, the socket bound. The back end sets no window size, position or z-order. On the Raspberry Pi 4 the test
 * pattern has filled the display.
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
 * datagrams, none once SIGTERM or SIGINT has come, and passes each to cl_feed_step with CLOCK_MONOTONIC in ms since
 * the start, read at its own receive; so a flood starves neither the frames nor the stop. Each frame calls cl_tick
 * and draws cl_render of the state at that time (the blink on this clock), or v2's frame of the step. SIGUSR1 only
 * sets a flag; the loop then calls cl_tick and writes the dump of the state as it then is (a stale slot or NO DATA
 * drawn as such, never old values redrawn as fresh) at the buffers' size to --dump's PATH, and prints "qnx-cluster:
 * dump written". Without --dump, or when the dump cannot be written, it says so on stderr and draws on. The dump is
 * the renderer's own canvas, so --swap-rb never changes it. At the end it prints one line of counts, as cluster-sim
 * does:
 *   qnx-cluster: accepted N restarts N dropped length N magic N ... seq-zero N order N
 *
 * THE SOURCE. --source feed, the default, is the cluster above. --source link is the QNX host's thin client of the
 * guest program (qnx-cluster-guest), which runs the feed step and publishes its cl_state as the QCS1 record
 * (cl_link.h); this reads it and draws it with the unchanged renderer, and owns no feed logic. --link picks the
 * record's way, shmem by default: the back end's link_region attaches the region (on the Pi the vdev-shmem region by
 * its name, in qnx_cluster.c), and each frame reads it once by cl_link_rx_shm, with no socket opened at all. With
 * --link udp one UDP socket is bound to --bind at the back end's link_port (on the Pi CL_LINK_PORT, 7192), and each
 * pass reads at most CL_APP_DRAIN_MAX datagrams by cl_app_link_drain, none once SIGTERM or SIGINT has come; a datagram
 * whose source address is not --peer is dropped and counted as foreign before the link sees it (a filter, not
 * authentication). Each frame then calls cl_link_rx_tick (the link's stale bound, CL_LINK_STALE_MS) and draws
 * cl_render of rx.state, the blink on this clock; SIGUSR1's dump is of rx.state after its own cl_link_rx_tick. A
 * refused record is counted and never drawn, and no record for CL_LINK_STALE_MS draws NO DATA, never the last values.
 * The region must hold CL_LINK_SHM_BYTES and be 8-byte aligned, or it exits 1. "qnx-cluster: ready" is printed once
 * the display is open and the region attached or the socket bound, and at the end one line of counts, the names of
 * cl_link.h's codes 1..14 in order, then the foreign datagrams:
 *   qnx-cluster: link accepted N restarts N refused length N magic N ... seq N foreign N
 *
 * --source score is --source feed with another way in: the feed's datagrams come over S-CORE inside this host, from
 * cl-gw in (sdv/score), and the feed's port is not opened. The back end's score_open opens the library --score-lib with
 * the configuration --score-config and a reader of CL_APP_SCORE_INSTANCE; without one the program ends with exit 1 and
 * a line, also when S-CORE raises SIGABRT on the configuration, and when the start, the first pass included, takes
 * CL_APP_SCORE_START_S: a program that hung there would be ended by cl-super so late that its budget is never spent, and
 * no other choice would start. The reader has no descriptor to wait on, so each pass
 * looks: it takes until there is none, at most CL_APP_DRAIN_MAX and none once SIGTERM or SIGINT has come, with the
 * clock read before each take. That reading is the datagram's time: one taken over a block of the program is late for
 * the reader or stale for the step, never new. A take that fails is counted and the next pass tries again. Everything
 * after the take is the feed's; the line of counts goes on with the reader's:
 *   qnx-cluster: accepted N ... order N late N bad N errors N
 * Both --score options are needed with --source score and refused without it, and --source score is taken with neither
 * --render-state nor --pattern. A back end whose platform has no score_open (NULL) refuses it: not built in.
 *
 * THE FEED'S ENDS. By default the feed's socket and the backup source's are bound to the back end's address and take a
 * datagram from any sender. --feed-bind ADDR binds both to ADDR instead. With --feed-peer ADDR a datagram whose source
 * address is not ADDR is dropped before the step or the backup source sees it, so it moves no value, no order rule and
 * no count of theirs; it counts for the pass's bound, and one line more at the end says how many there were:
 *   qnx-cluster: foreign feed N backup N
 * One address for both, because both senders are the Orin's. It is a filter, not authentication: a sender on the same
 * network can write another's address. Each option is taken alone or with the other, with --source feed, and with
 * --source score, where only the backup source has a socket; ADDR is as --bind's.
 * --feed-ends FILE is the two in one, from the file the host writes at its start (../score/cl_ends.h), so that a start
 * line holds no address: HOST_ADDR for --feed-bind and PEER_ADDR for --feed-peer. A FILE that does not give both is
 * refused, never passed over: the feed is not taken without the filter the start line asks for.
 *
 * --bind and --peer are IPv4 literals in loopback (127.0.0.0/8) or RFC 1918, as feed.py takes them, and are given
 * with --link udp only; --link, --bind and --peer only with --source link, and --source link with neither
 * --render-state nor --pattern. Even so the host carries one application process, this client.
 *
 * --size is WxH in decimal, from 320 x 120 to 16384 x 16384 (cl_render.h's bounds); outside them it is refused and
 * nothing is drawn. A refused command line, FILE or option exits 2, opens nothing and writes nothing; no argument's
 * value is printed. A display that cannot be opened or whose buffers are outside those bounds, a region that cannot
 * be attached or is too small, a reader that cannot be opened, a socket, clock or poll() that fails, a frame that
 * cannot be drawn or posted while no stop has come, and a one-shot dump that cannot be written exit 1. Every value it
 * draws is simulated, and it draws no counter: the counts go to stdout only.
 */
#ifndef CL_APP_H
#define CL_APP_H

#include <signal.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>

#include "cl_link.h"
#include "cl_render.h"
#include "cl_step.h"
#include "../score/cl_load.h"

/* Design values. */
#define CL_APP_PERIOD_MS 40	/* the frame period: a frame each, and poll()'s longest wait */
#define CL_APP_DRAIN_MAX 64	/* datagrams read in one pass at most */
#define CL_APP_PATTERN_EDGE 40	/* the test pattern's border is the smaller side over this */
#define CL_APP_FULL_W 1920	/* the one shot's default size, the first display size */
#define CL_APP_FULL_H 1080
#define CL_APP_LEVEL_DEFAULT 2	/* --level: cl_r2.h's CL_R2_LEVEL_DEFAULT */

/* --route */
#define CL_APP_ROUTE_WINDOW 0	/* the window's own buffer (the default) */
#define CL_APP_ROUTE_PIXMAP 1	/* a pixmap's buffer, blitted into the window's (the alternative) */

/* The feed's service instance on this host (pi4.json) */
#define CL_APP_SCORE_INSTANCE "sdv/cluster/pi4"
/* Design value: S-CORE's start, in s. cl_super_design's starts of this length and its back-offs fit in its window_ms,
 * with room for the display's opening, so a start that hangs each time spends the budget. */
#define CL_APP_SCORE_START_S 2

/* --source and --link */
#define CL_APP_SOURCE_FEED 0	/* the feed on the back end's port (the default) */
#define CL_APP_SOURCE_LINK 1	/* the guest's QCS1 record */
#define CL_APP_SOURCE_SCORE 2	/* the feed over S-CORE */
#define CL_APP_LINK_SHMEM 0	/* the back end's region (the default) */
#define CL_APP_LINK_UDP 1	/* datagrams to --bind at the back end's link_port */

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

/*
 * The renderer v2 as qnx-cluster reaches it (cl_app_r2_ops, in cl_show.c): an opaque renderer, with the mode and the
 * backup source it draws by, and what it does. A step is one brought to now_ms by cl_tick; longest_gap_ms is
 * cl_app_take's since the last draw or dump, each of which takes one step of the mode; clock_min is the minute of the
 * day, or -1 when it is not known.
 */
typedef struct cl_app_r2 {
	/* A renderer for buffers of width x height (at least CL_APP_FULL_W x CL_APP_FULL_H) at level 0..2, drawing
	 * swapped when swap_rb is 1, nothing received: the renderer, or NULL. */
	void *(*create)(int width, int height, int swap_rb, int level);
	void (*destroy)(void *r2);
	/* A datagram of the backup source, received at now_ms from the sender from. */
	void (*backup)(void *r2, uint64_t now_ms, uint64_t from, const unsigned char *buf, size_t len);
	/* The frame at now_ms into canvas, whole or by its dirty rectangles. 0, or -1. */
	int (*draw)(void *r2, const cl_canvas *canvas, const cl_step *step, uint64_t longest_gap_ms, int clock_min,
		    uint64_t now_ms);
	/* The dump at now_ms (t_ms 0, never swapped) at width x height to f as a PPM. 0, or -1. */
	int (*dump)(void *r2, FILE *f, const cl_step *step, uint64_t longest_gap_ms, int clock_min, uint64_t now_ms,
		    int width, int height);
	/* The one shot's dump of step, with no renderer made before. 0, or -1. */
	int (*shot)(FILE *f, const cl_step *step, int level, int width, int height);
	/* The budget check at levels ("0", "1", "2" or "all") into d's buffers, timed by now_us, its lines to out.
	 * 0, -1 when it fails, -2 for an argument it refuses. */
	int (*budget)(void *r2, const char *levels, const cl_app_display *d, int (*now_us)(uint64_t *us), FILE *out);
	/* The end's lines of counts, after v1's. */
	void (*counts)(void *r2, const cl_step *step, FILE *out);
	const char *const *drop2_name;	/* the feed v2's drop rules by CL_DROP2_* */
} cl_app_r2;

/* The table, defined with v2's run time (cl_show.c); the back end hands it in its platform. */
extern const cl_app_r2 cl_app_r2_ops;

/* What the back end hands cl_app_main. */
typedef struct cl_app_platform {
	/*
	 * Open the display on route (CL_APP_ROUTE_*) with buffers of width x height, or of the new window's own size
	 * when width is 0, and fill d. 0, or -1 after one line on stderr.
	 */
	int (*open)(cl_app_display *d, int route, int width, int height);
	uint32_t addr;		/* the socket's IPv4 address, in host order */
	uint16_t port;		/* the socket's port */
	uint16_t backup_port;	/* the backup source's port on addr, read under v2; 0: there is none */
	int period_ms;		/* the frame period, 1..60000 */
	/*
	 * --source link with --link shmem only: attach the link's region and give its data's address and size in bytes.
	 * 0, or -1 after one line on stderr. Called once, after the display is open, with SIGUSR1 held.
	 */
	int (*link_region)(void **data, size_t *bytes);
	uint16_t link_port;	/* --source link with --link udp: the socket's port on --bind */
	/* --source score's way in, cl_load_open (cl_load.h), or NULL when it is not built in */
	int (*score_open)(cl_load *l, const char *lib, const char *config, const char *instance);
	const struct cl_app_r2 *r2;	/* the renderer v2, or NULL when it is not built in */
	/* The budget check's clock in us (0, or -1), or NULL for CLOCK_MONOTONIC: a test hands a fake one. */
	int (*now_us)(uint64_t *us);
	/* --clock's minute of the local day, or -1; NULL for the host's clock: a test hands a fake one. */
	int (*clock_min)(void);
} cl_app_platform;

/* qnx-cluster's main: the command line, then the one shot, the pattern or the cluster. Returns the exit status. */
int cl_app_main(int argc, char **argv, const cl_app_platform *platform);

/*
 * One datagram of the feed at now_ms, from whatever brought it: cl_feed_step_live, with *longest_gap_ms raised to the time
 * since the datagram accepted before it, when this one is accepted (cl_mode.h's longest_gap_ms). from tells its sender;
 * 0 for S-CORE's way in, where an instance has one. Returns cl_feed_step_live's result.
 */
int cl_app_take(cl_step *ctx, uint64_t *longest_gap_ms, uint64_t now_ms, uint64_t from, const unsigned char *buf,
		size_t len);

/*
 * One pass of the cluster's read: up to CL_APP_DRAIN_MAX datagrams waiting on fd, which is non-blocking, each passed
 * to cl_app_take on CLOCK_MONOTONIC in ms less start_ms, read at its own receive; none once *stop is set. Returns how
 * many were read, or -1 when a receive or the clock fails. buf holds size bytes, more than any datagram. With a peer
 * (an IPv4 address in host order, not 0) one from another source is dropped and counted in *foreign, but read. The
 * source's address and port tell cl_app_take one sender from another.
 */
int cl_app_drain(int fd, cl_step *ctx, uint64_t *longest_gap_ms, unsigned char *buf, size_t size, uint64_t start_ms,
		 const volatile sig_atomic_t *stop, uint32_t peer, uint64_t *foreign);

/*
 * One pass of the link's read: up to CL_APP_DRAIN_MAX datagrams waiting on fd, which is non-blocking; none once *stop
 * is set. One whose source is not the IPv4 address peer (host order) is dropped and counted in *foreign; each other
 * goes to cl_link_rx_udp on CLOCK_MONOTONIC in ms less start_ms, read at its own receive. Returns how many were read,
 * or -1 when a receive or the clock fails. buf holds size bytes, more than any datagram.
 */
int cl_app_link_drain(int fd, cl_link_rx *rx, uint32_t peer, unsigned char *buf, size_t size, uint64_t start_ms,
		      const volatile sig_atomic_t *stop, uint64_t *foreign);

/*
 * The test pattern into canvas: with t the smaller side over CL_APP_PATTERN_EDGE, a white border t pixels wide at the
 * four edges, a white square from the border to 4t at the top left, and red, green and blue bars from left to right
 * between the borders, each a third of the width between them. Every channel is 0 or 255. Returns 0, or -1 and writes
 * nothing for a canvas cl_render refuses.
 */
int cl_app_pattern(const cl_canvas *canvas);

#endif /* CL_APP_H */
