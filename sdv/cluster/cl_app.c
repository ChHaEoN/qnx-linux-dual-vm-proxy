/*
 * cl_app.c -- qnx-cluster's portable half (sdv/cluster; cl_app.h says what it does).
 *
 * POSIX only (C99's libm comes in through cl_feed.c): the command line, the one-shot dump, the test pattern, and the
 * live loops of the sources with their sockets, poll(), the one clock read every time rule is on (CLOCK_MONOTONIC),
 * the signals, the heartbeat and the dump's file write. The host's time of day is read for --clock's digits and for
 * nothing else. No Screen or hyp_shm call: those are qnx_cluster.c's, behind cl_app_display and link_region. Nothing of
 * the renderer v2, its mode or its backup source is named here: they are reached through cl_app_r2. S-CORE's reader is
 * reached through score_open alone. Integers only.
 */
#define _POSIX_C_SOURCE 200809L

#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <poll.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#include "cl_app.h"
#include "cl_feed.h"
#include "cl_layer.h"
#include "cl_link.h"
#include "cl_render.h"
#include "cl_sign.h"
#include "cl_state.h"
#include "cl_step.h"
#include "cl_super.h"
#include "../score/cl_ends.h"

#define APP_RECV_BYTES 65536	/* more than any UDP payload, so a datagram's length is its own */
#define APP_CLOCK_YEAR_MIN 2026	/* --clock: a date before it is a clock nobody set */

/* The counters' names, by CL_DROP_* and CL_DROP_ORDER, as cluster-sim prints them. */
static const char *const drop_name[CL_STEP_DROPS] = {
	"", "length", "magic", "version", "flags-reserved", "reserved-nonzero", "absent-nonzero",
	"age-without-periodic", "not-finite", "hazard-range", "seq-zero", "order"
};

/* The link's counters' names, by cl_link.h's codes (CL_LINK_BAD_* and the link's own), as cllink.py's CODES. */
static const char *const link_name[CL_LINK_CODES] = {
	"", "length", "magic", "version", "mode", "bits-reserved", "reserved-nonzero", "range", "needle", "hazard",
	"order", "busy", "torn", "same", "seq"
};

static volatile sig_atomic_t stop_flag;	/* SIGTERM or SIGINT */
static volatile sig_atomic_t dump_flag;	/* SIGUSR1 */
static sigset_t held;			/* SIGUSR1 alone: held while the display is opened and a frame or a dump made */
static struct sigaction dfl;		/* SIG_DFL, put back for SIGTERM and SIGINT by the first of them */
static const cl_app_r2 *r2ops;		/* --renderer v2: the back end's table, else NULL (v1) */
static void *r2ctx;			/* its renderer, once the display is open */
static int beat_fd = -1;		/* --heartbeat: the supervisor's pipe, or -1 */
static volatile uint32_t *pictures;	/* --heartbeat: the count cl-sign reads (cl_sign.h), or NULL */
static int pictures_fd = -1;		/* its object, kept open to ask whether it is still there */

/* --source feed: the step, and what v2's mode needs beside it. A frame and a dump of v2 are drawn from here. */
static struct app_feed {
	cl_step step;
	uint64_t longest_gap_ms;	/* between two accepted in a row, since v2's last mode step (cl_mode.h) */
	int (*clock_min)(void);		/* --clock: the minute of the day or -1; else NULL */
	uint64_t foreign;		/* --feed-peer: datagrams of other addresses, of the feed's and the */
	uint64_t foreign_backup;	/* backup source's socket */
} feed;

/* --source score: the reader, once it is open, and how many of its takes failed. */
static cl_load score;
static uint64_t score_errors;
static int score_starting;	/* from its opening to the end of the first pass: CL_APP_SCORE_START_S is running */

/* The stop. The next SIGTERM or SIGINT then ends the process at once, should a Screen call not return after it. */
static void on_stop(int sig)
{
	int e = errno;

	(void)sig;
	stop_flag = 1;
	(void)sigaction(SIGTERM, &dfl, NULL);
	(void)sigaction(SIGINT, &dfl, NULL);
	errno = e;
}

static void on_dump(int sig)
{
	(void)sig;
	dump_flag = 1;
}

/* SIGABRT while S-CORE starts, which is how it refuses a configuration: exit 1, with calls a handler may make. */
static void on_abort(int sig)
{
	static const char line[] = "qnx-cluster: --score-config: S-CORE cannot start on it\n";
	const ssize_t written = write(STDERR_FILENO, line, sizeof line - 1);

	(void)sig;
	(void)written;
	_exit(1);
}

/* SIGALRM: S-CORE hangs in its start. Exit 1, as on_abort; _exit waits for no thread of it. */
static void on_late_start(int sig)
{
	static const char line[] = "qnx-cluster: --source score: S-CORE does not start in time\n";
	const ssize_t written = write(STDERR_FILENO, line, sizeof line - 1);

	(void)sig;
	(void)written;
	_exit(1);
}

/* The command line. */
typedef struct app_opts {
	const char *render_state, *dump, *size, *route, *source, *link, *bind, *peer, *renderer, *budget,
		   *level, *score_lib, *score_config, *feed_bind, *feed_peer, *feed_ends;
	int pattern, swap_rb, heartbeat, clock;
	int r2;			/* --renderer v2, or --budget-check */
	int width, height;	/* --size; 0 when it is not given */
	int route_id;		/* CL_APP_ROUTE_* */
	int source_id;		/* CL_APP_SOURCE_* */
	int link_id;		/* CL_APP_LINK_* */
	int level_id;		/* --level */
	uint32_t bind_addr;	/* --bind and --peer, in host order */
	uint32_t peer_addr;
	uint32_t feed_bind_addr;	/* --feed-bind and --feed-peer, the same; 0 when not given */
	uint32_t feed_peer_addr;
	cl_ends ends;		/* --feed-ends: the file's two words, which then stand for those two options */
} app_opts;

static int usage(void)
{
	fprintf(stderr, "qnx-cluster: usage: qnx-cluster --render-state FILE --dump PATH [--size WxH]\n"
	    "       qnx-cluster --pattern [--route window|pixmap] [--size WxH] [--swap-rb]\n"
	    "       qnx-cluster [--route window|pixmap] [--size WxH] [--swap-rb] [--dump PATH]\n"
	    "       qnx-cluster --source link [--link shmem|udp] [--bind ADDR --peer ADDR] [--route window|pixmap]\n"
	    "                   [--size WxH] [--swap-rb] [--dump PATH]\n"
	    "       qnx-cluster --source score --score-lib FILE --score-config FILE [the third's options]\n"
	    "       qnx-cluster --budget-check 0|1|2|all [--renderer v2] [--route window|pixmap] [--size WxH]\n"
	    "                   [--swap-rb]\n"
	    "       and --renderer v1|v2 with the first and the third (the others are v1's); with v2 --level 0|1|2\n"
	    "       and --clock with the third; --heartbeat with the second to the fifth;\n"
	    "       --feed-bind ADDR and --feed-peer ADDR, or --feed-ends FILE, with the third and --source score\n");
	return 2;
}

static int refuse(const char *what)
{
	fprintf(stderr, "qnx-cluster: %s\n", what);
	return 2;
}

/* A decimal number of 1..9 digits, nothing else, within lo..hi; -1 when it is not. */
static long parse_num(const char *s, long lo, long hi)
{
	long v = 0;
	int n = 0;

	for (; *s; s++, n++) {
		if (*s < '0' || *s > '9' || n == 9)
			return -1;
		v = v * 10 + (*s - '0');
	}
	return n && v >= lo && v <= hi ? v : -1;
}

/* WxH, each a decimal number, within cl_render.h's bounds. */
static int parse_size(const char *s, int *w, int *h)
{
	char part[16];
	const char *x = strchr(s, 'x');
	size_t k;
	long a, b;

	if (!x || (size_t)(x - s) >= sizeof part)
		return -1;
	k = (size_t)(x - s);
	memcpy(part, s, k);
	part[k] = '\0';
	a = parse_num(part, CL_DESIGN_W, CL_CANVAS_MAX);
	b = parse_num(x + 1, CL_DESIGN_H, CL_CANVAS_MAX);
	if (a < 0 || b < 0)
		return -1;
	*w = (int)a;
	*h = (int)b;
	return 0;
}

/*
 * An IPv4 literal, four decimal parts of 0..255 with no leading zero, in loopback (127.0.0.0/8) or RFC 1918, as
 * feed.py takes it, into *addr in host order; -1 when it is not one.
 */
static int parse_host(const char *s, uint32_t *addr)
{
	uint32_t a = 0;
	int part;

	for (part = 0; part < 4; part++) {
		uint32_t v = 0;
		int n = 0;

		for (; *s >= '0' && *s <= '9'; s++, n++) {
			if (n == 3 || (n == 1 && v == 0))
				return -1;
			v = v * 10 + (uint32_t)(*s - '0');
		}
		if (n == 0 || v > 255 || *s != (part == 3 ? '\0' : '.'))
			return -1;
		if (part < 3)
			s++;
		a = a << 8 | v;
	}
	if (a >> 24 != 127 && a >> 24 != 10 && a >> 20 != 0xAC1 && a >> 16 != 0xC0A8)
		return -1;
	*addr = a;
	return 0;
}

/* --feed-bind and --feed-peer, or both from --feed-ends's file, once the source is known: 0, or a refusal's exit
 * status. */
static int parse_feed_ends(app_opts *o)
{
	if (!o->feed_bind && !o->feed_peer && !o->feed_ends)
		return 0;
	if (o->source_id == CL_APP_SOURCE_LINK || o->render_state || o->pattern)
		return refuse(o->feed_ends ? "--feed-ends is taken with --source feed or score only" :
			      "--feed-bind and --feed-peer are taken with --source feed or score only");
	if (o->feed_ends) {
		if (o->feed_bind || o->feed_peer)
			return refuse("--feed-ends takes the place of --feed-bind and --feed-peer");
		if (cl_ends_read(o->feed_ends, &o->ends) != 0 || parse_host(o->ends.host, &o->feed_bind_addr) != 0 ||
		    parse_host(o->ends.peer, &o->feed_peer_addr) != 0)
			return refuse("--feed-ends: " CL_ENDS_REFUSED);
		o->feed_bind = o->ends.host;
		o->feed_peer = o->ends.peer;
		return 0;
	}
	if (o->feed_bind && parse_host(o->feed_bind, &o->feed_bind_addr) != 0)
		return refuse("--feed-bind: not an IPv4 literal in loopback or RFC 1918");
	if (o->feed_peer && parse_host(o->feed_peer, &o->feed_peer_addr) != 0)
		return refuse("--feed-peer: not an IPv4 literal in loopback or RFC 1918");
	return 0;
}

/* --source, --link, --bind, --peer and the two --score options: 0, or a refusal's exit status. */
static int parse_source(app_opts *o)
{
	if (!o->source || strcmp(o->source, "feed") == 0)
		o->source_id = CL_APP_SOURCE_FEED;
	else if (strcmp(o->source, "link") == 0)
		o->source_id = CL_APP_SOURCE_LINK;
	else if (strcmp(o->source, "score") == 0)
		o->source_id = CL_APP_SOURCE_SCORE;
	else
		return refuse("--source: not feed, link or score");
	if (o->source_id != CL_APP_SOURCE_SCORE) {
		if (o->score_lib || o->score_config)
			return refuse("--score-lib and --score-config are taken with --source score only");
	} else {
		if (!o->score_lib || !o->score_config)
			return refuse("--source score needs --score-lib and --score-config");
		if (o->render_state || o->pattern)
			return refuse("--source score does not take --render-state or --pattern");
	}
	if (o->link && strcmp(o->link, "shmem") != 0 && strcmp(o->link, "udp") != 0)
		return refuse("--link: not shmem or udp");
	o->link_id = o->link && strcmp(o->link, "udp") == 0 ? CL_APP_LINK_UDP : CL_APP_LINK_SHMEM;
	if (o->source_id != CL_APP_SOURCE_LINK) {
		if (o->link || o->bind || o->peer)
			return refuse("--link, --bind and --peer are taken with --source link only");
		return 0;
	}
	if (o->r2)
		return refuse("--source link is drawn by --renderer v1 only");
	if (o->render_state)
		return refuse("--source link does not take --render-state");
	if (o->pattern)
		return refuse("--source link does not take --pattern");
	if (o->link_id != CL_APP_LINK_UDP) {
		if (o->bind || o->peer)
			return refuse("--bind and --peer are taken with --link udp only");
		return 0;
	}
	if (!o->bind || !o->peer)
		return refuse("--link udp needs --bind and --peer");
	if (parse_host(o->bind, &o->bind_addr) != 0)
		return refuse("--bind: not an IPv4 literal in loopback or RFC 1918");
	if (parse_host(o->peer, &o->peer_addr) != 0)
		return refuse("--peer: not an IPv4 literal in loopback or RFC 1918");
	return 0;
}

/* --renderer, --budget-check, --level, --clock and --heartbeat: 0, or a refusal's exit status. */
static int parse_renderer(app_opts *o)
{
	if (o->renderer && strcmp(o->renderer, "v1") != 0 && strcmp(o->renderer, "v2") != 0)
		return refuse("--renderer: not v1 or v2");
	o->r2 = o->renderer && strcmp(o->renderer, "v2") == 0;
	if (o->budget) {
		if (strcmp(o->budget, "0") != 0 && strcmp(o->budget, "1") != 0 && strcmp(o->budget, "2") != 0 &&
		    strcmp(o->budget, "all") != 0)
			return refuse("--budget-check: not 0, 1, 2 or all");
		if ((o->renderer && !o->r2) || o->pattern || o->dump || o->render_state || o->source || o->link ||
		    o->bind || o->peer || o->feed_bind || o->feed_peer || o->feed_ends || o->level || o->heartbeat ||
		    o->clock)
			return refuse("--budget-check takes --renderer v2, --route, --size and --swap-rb only");
		o->r2 = 1;
	}
	if (o->r2 && o->pattern)
		return refuse("--renderer v2 does not take --pattern");
	if (o->r2 && o->size && (o->width < CL_APP_FULL_W || o->height < CL_APP_FULL_H))
		return refuse("--renderer v2 needs --size of at least CL_APP_FULL_W x CL_APP_FULL_H");
	if (o->level && (o->level[0] < '0' || o->level[0] > '2' || o->level[1] != '\0'))
		return refuse("--level: not 0, 1 or 2");
	if ((o->level || o->clock) && !o->r2)
		return refuse("--level and --clock are taken with --renderer v2 only");
	o->level_id = o->level ? o->level[0] - '0' : CL_APP_LEVEL_DEFAULT;
	return 0;
}

static int parse(int argc, char **argv, app_opts *o)
{
	static const char *const valued[] = { "--render-state", "--dump", "--size", "--route", "--source", "--link",
					      "--bind", "--peer", "--renderer", "--budget-check", "--level",
					      "--score-lib", "--score-config", "--feed-bind", "--feed-peer",
					      "--feed-ends" };
	static const char *const flags[] = { "--pattern", "--swap-rb", "--heartbeat", "--clock" };
	enum { VALUED = sizeof valued / sizeof valued[0], FLAGS = sizeof flags / sizeof flags[0] };
	int i, r;

	memset(o, 0, sizeof *o);
	for (i = 1; i < argc; i++) {
		const char **slot[VALUED];
		int *flag[FLAGS];
		int k;

		slot[0] = &o->render_state;
		slot[1] = &o->dump;
		slot[2] = &o->size;
		slot[3] = &o->route;
		slot[4] = &o->source;
		slot[5] = &o->link;
		slot[6] = &o->bind;
		slot[7] = &o->peer;
		slot[8] = &o->renderer;
		slot[9] = &o->budget;
		slot[10] = &o->level;
		slot[11] = &o->score_lib;
		slot[12] = &o->score_config;
		slot[13] = &o->feed_bind;
		slot[14] = &o->feed_peer;
		slot[15] = &o->feed_ends;
		flag[0] = &o->pattern;
		flag[1] = &o->swap_rb;
		flag[2] = &o->heartbeat;
		flag[3] = &o->clock;
		for (k = 0; k < FLAGS; k++)
			if (strcmp(argv[i], flags[k]) == 0)
				break;
		if (k < FLAGS) {
			if (*flag[k]) {
				fprintf(stderr, "qnx-cluster: %s is given twice\n", flags[k]);
				return 2;
			}
			*flag[k] = 1;
			continue;
		}
		for (k = 0; k < VALUED; k++)
			if (strcmp(argv[i], valued[k]) == 0)
				break;
		if (k == VALUED)
			return usage();
		if (i + 1 >= argc) {
			fprintf(stderr, "qnx-cluster: %s needs a value\n", valued[k]);
			return 2;
		}
		if (*slot[k]) {
			fprintf(stderr, "qnx-cluster: %s is given twice\n", valued[k]);
			return 2;
		}
		*slot[k] = argv[++i];
	}
	if (o->size && parse_size(o->size, &o->width, &o->height) != 0)
		return refuse("--size: not WxH within the canvas bounds (CL_DESIGN_W..CL_CANVAS_MAX by "
			      "CL_DESIGN_H..CL_CANVAS_MAX)");
	if (o->route && strcmp(o->route, "window") != 0 && strcmp(o->route, "pixmap") != 0)
		return refuse("--route: not window or pixmap");
	o->route_id = o->route && strcmp(o->route, "pixmap") == 0 ? CL_APP_ROUTE_PIXMAP : CL_APP_ROUTE_WINDOW;
	r = parse_renderer(o);
	if (r != 0)
		return r;
	if (o->render_state) {
		if (o->pattern || o->route || o->swap_rb)
			return refuse("--render-state takes --dump and --size only");
		if (o->heartbeat || o->clock)
			return refuse("--render-state does not take --heartbeat or --clock");
		if (!o->dump)
			return refuse("--render-state needs --dump");
	}
	if (o->pattern && o->dump)
		return refuse("--pattern takes --route, --size and --swap-rb only");
	r = parse_source(o);
	return r != 0 ? r : parse_feed_ends(o);
}

/* CLOCK_MONOTONIC in us: 0, or -1 when it cannot be read. The one clock read. */
static int mono_us(uint64_t *us)
{
	struct timespec ts;

	if (clock_gettime(CLOCK_MONOTONIC, &ts) != 0)
		return -1;
	*us = (uint64_t)ts.tv_sec * 1000000u + (uint64_t)ts.tv_nsec / 1000u;
	return 0;
}

/* CLOCK_MONOTONIC in ms: 0, or -1 when it cannot be read. */
static int mono_ms(uint64_t *ms)
{
	uint64_t us;

	if (mono_us(&us) != 0)
		return -1;
	*ms = us / 1000u;
	return 0;
}

/* The host's local time of day in minutes; -1 when it cannot be read or its date is one nobody set. For --clock. */
static int local_min(void)
{
	struct timespec ts;
	struct tm tm;

	if (clock_gettime(CLOCK_REALTIME, &ts) != 0 || !localtime_r(&ts.tv_sec, &tm) ||
	    tm.tm_year + 1900 < APP_CLOCK_YEAR_MIN)
		return -1;
	return tm.tm_hour * 60 + tm.tm_min;
}

/* v2's dump: live, of the feed's step at the time it was brought to; with no display open, the one shot's. */
static int write_dump_v2(FILE *f, int width, int height, int level)
{
	int r;

	if (!r2ctx)
		return r2ops->shot(f, &feed.step, level, width, height);
	r = r2ops->dump(r2ctx, f, &feed.step, feed.longest_gap_ms, feed.clock_min ? feed.clock_min() : -1,
			feed.step.now_ms, width, height);
	feed.longest_gap_ms = 0;
	return r;
}

/* The dump of state at width x height to path (v2: of the feed, at the level for the one shot). 0, or -1 when it cannot
 * be written. */
static int write_dump(const char *path, const cl_state *state, int width, int height, int level)
{
	FILE *f = fopen(path, "wb");
	int r;

	if (!f)
		return -1;
	r = r2ops ? write_dump_v2(f, width, height, level) : cl_dump_ppm(f, state, width, height);
	if (fclose(f) != 0)
		r = -1;
	return r;
}

/* The name of the rule by which v2's feed step refused its one datagram. */
static const char *drop2_name(const cl_step *ctx)
{
	int i;

	for (i = 1; i < CL_DROP2_COUNT; i++)
		if (ctx->drops2[i])
			return r2ops->drop2_name[i];
	return NULL;
}

static int render_state(const char *file, const char *dump, int width, int height, int level)
{
	unsigned char buf[CL_FEED2_BYTES + 1];
	size_t n;
	int r;
	const char *name = NULL;
	FILE *f = fopen(file, "rb");

	if (!f)
		return refuse("--render-state: the file cannot be read");
	n = fread(buf, 1, sizeof buf, f);
	r = ferror(f);
	fclose(f);
	if (r)
		return refuse("--render-state: the file cannot be read");
	if (!r2ops && n != CL_FEED_BYTES)
		return refuse("--render-state: the file is not one 48-byte datagram");
	if (n != CL_FEED_BYTES && n != CL_FEED2_BYTES)
		return refuse("--render-state: the file is not one 48-byte or 96-byte datagram");
	cl_step_init(&feed.step);
	r = cl_feed_step(&feed.step, 0, buf, n);
	if (r != CL_FEED_OK) {
		if (r2ops && r == CL_STEP_DROP2)
			name = drop2_name(&feed.step);
		fprintf(stderr, "qnx-cluster: --render-state: the datagram is dropped (%s)\n",
			name ? name : drop_name[r]);
		return 2;
	}
	if (write_dump(dump, &feed.step.state, width, height, level) != 0) {
		fprintf(stderr, "qnx-cluster: --dump: the dump cannot be written\n");
		return 1;
	}
	return 0;
}

static void print_counts(const cl_step *ctx)
{
	int i;

	printf("qnx-cluster: accepted %llu restarts %llu dropped", (unsigned long long)ctx->accepted,
	       (unsigned long long)ctx->restarts);
	for (i = 1; i < CL_STEP_DROPS; i++)
		printf(" %s %llu", drop_name[i], (unsigned long long)ctx->drops[i]);
	if (score.rx) {
		uint64_t late = 0, bad = 0;

		score.rx_counts(score.rx, &late, &bad);
		printf(" late %llu bad %llu errors %llu", (unsigned long long)late, (unsigned long long)bad,
		       (unsigned long long)score_errors);
	}
	printf("\n");
	if (r2ops)
		r2ops->counts(r2ctx, ctx, stdout);
	fflush(stdout);
}

/*
 * SIGTERM and SIGINT stop, and are never held, so that a stop reaches a Screen call that waits; SIGUSR1 asks for the
 * dump, or is ignored by the pattern. No SA_RESTART: poll() wakes.
 */
static int set_signals(int pattern)
{
	struct sigaction stop, dump;

	memset(&stop, 0, sizeof stop);
	memset(&dfl, 0, sizeof dfl);
	stop.sa_handler = on_stop;
	dfl.sa_handler = SIG_DFL;
	if (sigemptyset(&stop.sa_mask) != 0 || sigemptyset(&dfl.sa_mask) != 0 || sigemptyset(&held) != 0 ||
	    sigaddset(&held, SIGUSR1) != 0)
		return -1;
	dump = stop;
	dump.sa_handler = pattern ? SIG_IGN : on_dump;
	if (sigaction(SIGTERM, &stop, NULL) != 0 || sigaction(SIGINT, &stop, NULL) != 0 ||
	    sigaction(SIGUSR1, &dump, NULL) != 0)
		return -1;
	return 0;
}

/*
 * SIGUSR1 is held off while the display is opened and while a frame or a dump is made, so that it never ends a blocking
 * call of the back end's or the dump's write half done (whether a Screen call that a signal reaches fails with EINTR is
 * not checked); one that comes meanwhile is taken as the hold ends, and the loop reads its flag before it waits again.
 * SIGTERM and SIGINT are not held: a frame that a stop cuts short fails, and the loop takes the failure as the stop.
 */
static void hold_signals(int on)
{
	(void)sigprocmask(on ? SIG_BLOCK : SIG_UNBLOCK, &held, NULL);
}

/*
 * --heartbeat's pipe, before anything else is opened: the supervisor's descriptor must be a pipe that can be written
 * (cl_super.h). It is kept from any program started here, never blocks, and its reader's end is no signal. 0, or -1.
 * With it goes the count of pictures; a host that gives no shared memory costs the Orin's sign and nothing else.
 */
static int open_heartbeat(void)
{
	struct sigaction ign;
	struct stat st;
	int fl = fcntl(CL_SUPER_HEARTBEAT_FD, F_GETFL);

	if (fl < 0 || (fl & O_ACCMODE) == O_RDONLY || fstat(CL_SUPER_HEARTBEAT_FD, &st) != 0 || !S_ISFIFO(st.st_mode))
		return -1;
	memset(&ign, 0, sizeof ign);
	ign.sa_handler = SIG_IGN;
	if (sigemptyset(&ign.sa_mask) != 0 || sigaction(SIGPIPE, &ign, NULL) != 0 ||
	    fcntl(CL_SUPER_HEARTBEAT_FD, F_SETFL, fl | O_NONBLOCK) != 0 ||
	    fcntl(CL_SUPER_HEARTBEAT_FD, F_SETFD, FD_CLOEXEC) != 0)
		return -1;
	beat_fd = CL_SUPER_HEARTBEAT_FD;
	pictures = cl_layer_make(CL_SIGN_NAME, &pictures_fd);
	if (!pictures)
		fprintf(stderr, "qnx-cluster: no count of pictures: the Orin is not told of them\n");
	return 0;
}

/* The heartbeat: one byte for a frame that was posted. A full pipe or a signal loses the byte; another error ends the
 * beats, not the frames. The count goes on without them. */
static void beat(void)
{
	const unsigned char byte = 1;

	if (pictures)
		pictures = cl_layer_held(CL_SIGN_NAME, pictures, &pictures_fd);
	if (pictures)
		cl_layer_store(pictures, cl_layer_load(pictures) + 1);
	if (beat_fd < 0 || write(beat_fd, &byte, 1) >= 0 || errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR)
		return;
	fprintf(stderr, "qnx-cluster: the heartbeat cannot be written: no more beats\n");
	beat_fd = -1;
}

/* v2's frame of the feed at now. */
static int draw_v2(const cl_canvas *c, uint64_t now)
{
	int r = r2ops->draw(r2ctx, c, &feed.step, feed.longest_gap_ms, feed.clock_min ? feed.clock_min() : -1, now);

	feed.longest_gap_ms = 0;
	return r;
}

/* One frame: the cluster's state at now (state not NULL; v2: the feed's) or the test pattern, swapped if asked, then
 * posted. */
static int draw(const app_opts *o, cl_app_display *d, const cl_state *state, uint64_t now)
{
	cl_canvas c;
	int r = -1;

	hold_signals(1);
	if (d->frame(d->impl, &c) != 0 ||
	    (!state ? cl_app_pattern(&c) : r2ops ? draw_v2(&c, now) : cl_render(&c, state, now)) != 0) {
		fprintf(stderr, "qnx-cluster: a frame cannot be drawn\n");
	} else {
		if (o->swap_rb && !r2ops)
			cl_canvas_swap_rb(&c);	/* v2 draws its pixels swapped itself */
		if (d->show(d->impl) != 0)
			fprintf(stderr, "qnx-cluster: a frame cannot be posted\n");
		else
			r = 0;
		if (r == 0)
			beat();
	}
	hold_signals(0);
	return r;
}

/* SIGUSR1's dump of state at the buffers' size to --dump's PATH, with SIGUSR1 held off while it is written. */
static void dump_now(const app_opts *o, const cl_app_display *d, const cl_state *state)
{
	int r;

	if (!o->dump) {
		fprintf(stderr, "qnx-cluster: SIGUSR1: no --dump was given\n");
		return;
	}
	hold_signals(1);
	r = write_dump(o->dump, state, d->width, d->height, o->level_id);
	hold_signals(0);
	if (r != 0) {
		fprintf(stderr, "qnx-cluster: --dump: the dump cannot be written\n");
		return;
	}
	printf("qnx-cluster: dump written\n");
	fflush(stdout);
}

/* The next frame's time after one drawn at now. */
static uint64_t next_after(uint64_t next_frame, uint64_t now, int period_ms)
{
	next_frame += (uint64_t)period_ms;
	return next_frame <= now ? now + (uint64_t)period_ms : next_frame;
}

/* How long poll() may wait at now for the next frame, in ms. */
static int wait_for(uint64_t next_frame, uint64_t now)
{
	return next_frame > now ? (int)(next_frame - now) : 0;
}

int cl_app_take(cl_step *ctx, uint64_t *longest_gap_ms, uint64_t now_ms, uint64_t from, const unsigned char *buf,
		size_t len)
{
	uint64_t gap;
	int r;

	cl_tick(ctx, now_ms);
	gap = cl_step_since_accepted(ctx);
	r = cl_feed_step_live(ctx, now_ms, from, buf, len);
	if (r == CL_FEED_OK && gap > *longest_gap_ms)
		*longest_gap_ms = gap;
	return r;
}

/* Is from, of len bytes, the IPv4 address peer (host order)? */
static int is_from(const struct sockaddr_in *from, socklen_t len, uint32_t peer)
{
	return len >= (socklen_t)sizeof *from && from->sin_family == AF_INET && from->sin_addr.s_addr == htonl(peer);
}

/* recvfrom(), with the sender's address and port as one number in *sender, and with a peer (not 0) whether the
 * datagram is another address's, in *foreign. */
static ssize_t recv_of(int fd, unsigned char *buf, size_t size, uint32_t peer, uint64_t *sender, int *foreign)
{
	struct sockaddr_in from;
	socklen_t len = sizeof from;
	ssize_t r;

	memset(&from, 0, sizeof from);
	r = recvfrom(fd, buf, size, 0, (struct sockaddr *)&from, &len);
	*sender = ((uint64_t)ntohl(from.sin_addr.s_addr) << 16) | ntohs(from.sin_port);
	*foreign = peer && r >= 0 && !is_from(&from, len, peer);
	return r;
}

int cl_app_drain(int fd, cl_step *ctx, uint64_t *longest_gap_ms, unsigned char *buf, size_t size, uint64_t start_ms,
		 const volatile sig_atomic_t *stop, uint32_t peer, uint64_t *foreign)
{
	int n = 0, other;

	while (n < CL_APP_DRAIN_MAX && !*stop) {
		uint64_t now, sender;
		ssize_t r = recv_of(fd, buf, size, peer, &sender, &other);

		if (r < 0)
			return errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR ? n : -1;
		if (mono_ms(&now) != 0)
			return -1;
		if (other) {
			(*foreign)++;	/* not the feeder's address: dropped before the step sees it */
			n++;
			continue;
		}
		(void)cl_app_take(ctx, longest_gap_ms, now - start_ms, sender, buf, (size_t)r);
		n++;
	}
	return n;
}

int cl_app_link_drain(int fd, cl_link_rx *rx, uint32_t peer, unsigned char *buf, size_t size, uint64_t start_ms,
		      const volatile sig_atomic_t *stop, uint64_t *foreign)
{
	int n = 0;

	while (n < CL_APP_DRAIN_MAX && !*stop) {
		struct sockaddr_in from;
		socklen_t len = sizeof from;
		uint64_t now;
		ssize_t r = recvfrom(fd, buf, size, 0, (struct sockaddr *)&from, &len);

		if (r < 0)
			return errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR ? n : -1;
		if (mono_ms(&now) != 0)
			return -1;
		n++;
		if (!is_from(&from, len, peer)) {
			(*foreign)++;	/* not the guest's address: dropped before the link sees it */
			continue;
		}
		(void)cl_link_rx_udp(rx, now - start_ms, buf, (size_t)r);
	}
	return n;
}

static int run_pattern(const cl_app_platform *p, const app_opts *o, cl_app_display *d)
{
	uint64_t start, now, next_frame = 0;

	if (mono_ms(&start) != 0) {
		fprintf(stderr, "qnx-cluster: the clock cannot be read\n");
		return 1;
	}
	printf("qnx-cluster: ready\n");
	fflush(stdout);
	while (!stop_flag) {
		if (mono_ms(&now) != 0) {
			fprintf(stderr, "qnx-cluster: the clock cannot be read\n");
			return 1;
		}
		now -= start;
		if (now >= next_frame) {
			if (draw(o, d, NULL, now) != 0)
				return stop_flag ? 0 : 1;	/* a frame a stop cut short: the stop's end */
			next_frame = next_after(next_frame, now, p->period_ms);
			continue;
		}
		if (poll(NULL, 0, wait_for(next_frame, now)) < 0 && errno != EINTR) {
			fprintf(stderr, "qnx-cluster: poll failed\n");
			return 1;
		}
	}
	return 0;
}

/* A UDP socket, non-blocking, bound to addr at port: the descriptor, or -1. */
static int bound_socket(uint32_t addr, uint16_t port)
{
	struct sockaddr_in sa;
	int fd = socket(AF_INET, SOCK_DGRAM, 0), fl = -1;

	memset(&sa, 0, sizeof sa);
	sa.sin_family = AF_INET;
	sa.sin_port = htons(port);
	sa.sin_addr.s_addr = htonl(addr);
	if (fd >= 0)
		fl = fcntl(fd, F_GETFL);
	if (fd < 0 || fl < 0 || fcntl(fd, F_SETFL, fl | O_NONBLOCK) != 0 ||
	    bind(fd, (const struct sockaddr *)&sa, sizeof sa) != 0) {
		if (fd >= 0)
			close(fd);
		return -1;
	}
	return fd;
}

/*
 * The second source's read, v2 only: as cl_app_drain, from its own socket and into the renderer's table. A receive that
 * fails closes the socket for good, after a line: the values go stale by their own rule, and the cluster runs on.
 * Returns how many were read, CL_APP_DRAIN_MAX when more may wait. peer as cl_app_drain's.
 */
static int drain_backup(int *fd, unsigned char *buf, size_t size, uint64_t start_ms, uint32_t peer)
{
	int n = 0, other;

	while (*fd >= 0 && n < CL_APP_DRAIN_MAX && !stop_flag) {
		uint64_t now, sender;
		ssize_t r = recv_of(*fd, buf, size, peer, &sender, &other);

		if (r < 0 && (errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR))
			break;
		if (r < 0 || mono_ms(&now) != 0) {
			fprintf(stderr, "qnx-cluster: the backup source's socket failed: it is closed\n");
			close(*fd);
			*fd = -1;
			break;
		}
		if (other)
			feed.foreign_backup++;
		else
			r2ops->backup(r2ctx, now - start_ms, sender, buf, (size_t)r);
		n++;
	}
	return n;
}

/* --source feed's way in: the socket of the vehicle feed. The descriptor, or -1 after a line on stderr. */
static int feed_open(const cl_app_platform *p, const app_opts *o)
{
	int fd = bound_socket(o->feed_bind ? o->feed_bind_addr : p->addr, p->port);

	if (fd < 0)
		fprintf(stderr, "qnx-cluster: the socket cannot be opened\n");
	return fd;
}

/* One pass of --source feed's read into the step. How many datagrams, CL_APP_DRAIN_MAX when more may wait ("full"), or
 * -1 when a receive or the clock failed. */
static int feed_take(int fd, unsigned char *buf, size_t size, uint64_t start_ms, uint32_t peer)
{
	return cl_app_drain(fd, &feed.step, &feed.longest_gap_ms, buf, size, start_ms, &stop_flag, peer, &feed.foreign);
}

/*
 * --source score's way in: the reader, through the back end's loader. 0, or -1 after a line on stderr. The bound on the
 * start and SIGABRT's line stay until the first pass is over (score_take), which looks for the provider and subscribes.
 */
static int score_open(const cl_app_platform *p, const app_opts *o)
{
	struct sigaction act;
	int r;

	memset(&act, 0, sizeof act);
	act.sa_handler = on_late_start;
	if (sigemptyset(&act.sa_mask) != 0 || sigaction(SIGALRM, &act, NULL) != 0) {
		fprintf(stderr, "qnx-cluster: the signal handlers cannot be set\n");
		return -1;
	}
	score_starting = 1;
	(void)alarm(CL_APP_SCORE_START_S);
	act.sa_handler = on_abort;
	(void)sigaction(SIGABRT, &act, NULL);
	r = p->score_open(&score, o->score_lib, o->score_config, CL_APP_SCORE_INSTANCE);
	if (r != 0)
		(void)sigaction(SIGABRT, &dfl, NULL);
	return r;
}

/*
 * One pass of --source score's read into the step, as feed_take. The clock is read before each take and is the
 * datagram's time, so a block between the two makes it old, not new. A take that fails is counted and ends the pass;
 * the first one is a line on stderr. The program goes on, and its backup source with it.
 */
static int score_take(unsigned char *buf, size_t size, uint64_t start_ms)
{
	int n = 0;

	while (n < CL_APP_DRAIN_MAX && !stop_flag) {
		uint64_t us;
		size_t len = 0;
		int r;

		if (mono_us(&us) != 0)
			return -1;
		r = score.take(score.rx, us * 1000u, buf, size, &len);
		if (r < 0 && score_errors++ == 0)
			fprintf(stderr, "qnx-cluster: --source score: a take failed: "
				"counted as an error, and tried again\n");
		if (r <= 0)
			break;
		(void)cl_app_take(&feed.step, &feed.longest_gap_ms, us / 1000u - start_ms, 0, buf, len);
		n++;
	}
	if (score_starting) {
		(void)alarm(0);
		(void)sigaction(SIGALRM, &dfl, NULL);
		(void)sigaction(SIGABRT, &dfl, NULL);
		score_starting = 0;
	}
	return n;
}

/* The second source's socket, v2 only: the descriptor, or -1 where there is none; one that cannot open ends nothing. */
static int backup_open(const cl_app_platform *p, const app_opts *o)
{
	int fd;

	if (!r2ops || !p->backup_port)
		return -1;
	fd = bound_socket(o->feed_bind ? o->feed_bind_addr : p->addr, p->backup_port);
	if (fd < 0)
		fprintf(stderr, "qnx-cluster: the backup source's socket cannot be opened: running without it\n");
	return fd;
}

/* The cluster's loop from start_ms on: its two reads, then the dump, the frame or the wait. A frame that is due
 * is drawn after one pass, also when more waits. Another sender's datagram taken first after a stall (cl_run_take) is
 * not drawn for it: the followed feeder's next one lies at most a tick behind it, in the same pass unless
 * CL_APP_DRAIN_MAX others come between, which takes a flood. fd is the feed's socket, or
 * -1 under --source score. The exit status. */
static int cluster_loop(const cl_app_platform *p, const app_opts *o, cl_app_display *d, int fd, int *backup_fd,
			uint64_t start)
{
	static unsigned char buf[APP_RECV_BYTES];
	struct pollfd pfd[2];
	uint64_t now, next_frame = 0;

	while (!stop_flag) {
		const uint32_t peer = o->feed_peer_addr;
		int n = score.rx ? score_take(buf, sizeof buf, start) : feed_take(fd, buf, sizeof buf, start, peer);
		int full = drain_backup(backup_fd, buf, sizeof buf, start, peer) == CL_APP_DRAIN_MAX ||
			   n == CL_APP_DRAIN_MAX;

		if (n < 0 || mono_ms(&now) != 0) {
			fprintf(stderr, "qnx-cluster: the socket or the clock failed\n");
			return 1;
		}
		now -= start;
		if (dump_flag) {
			dump_flag = 0;
			cl_tick(&feed.step, now);
			dump_now(o, d, &feed.step.state);
			continue;
		}
		if (now >= next_frame) {
			cl_tick(&feed.step, now);
			if (draw(o, d, &feed.step.state, now) != 0)
				return stop_flag ? 0 : 1;	/* a frame a stop cut short: the stop's end */
			next_frame = next_after(next_frame, now, p->period_ms);
			continue;
		}
		/* datagrams left by a full pass are read at once; otherwise a datagram, the next frame or a signal */
		pfd[0].fd = fd;			/* -1: poll() passes over it */
		pfd[0].events = POLLIN;
		pfd[1].fd = *backup_fd;		/* the same */
		pfd[1].events = POLLIN;
		if (poll(pfd, 2, full ? 0 : wait_for(next_frame, now)) < 0 && errno != EINTR) {
			fprintf(stderr, "qnx-cluster: poll failed\n");
			return 1;
		}
	}
	return 0;
}

/* --feed-peer's line of counts, after the others: the datagrams of other addresses, by socket. */
static void print_foreign(void)
{
	printf("qnx-cluster: foreign feed %llu backup %llu\n", (unsigned long long)feed.foreign,
	       (unsigned long long)feed.foreign_backup);
	fflush(stdout);
}

static int run_cluster(const cl_app_platform *p, const app_opts *o, cl_app_display *d)
{
	uint64_t start;
	int fd = -1, backup_fd, rc = 1;

	if (o->source_id == CL_APP_SOURCE_SCORE ? score_open(p, o) != 0 : (fd = feed_open(p, o)) < 0)
		return 1;
	backup_fd = backup_open(p, o);
	cl_step_init(&feed.step);
	if (mono_ms(&start) != 0) {
		fprintf(stderr, "qnx-cluster: the clock cannot be read\n");
	} else {
		printf("qnx-cluster: ready\n");
		fflush(stdout);
		rc = cluster_loop(p, o, d, fd, &backup_fd, start);
		print_counts(&feed.step);
		if (o->feed_peer)
			print_foreign();
	}
	if (fd >= 0)
		close(fd);
	if (score.rx)
		score.rx_close(score.rx);
	if (backup_fd >= 0)
		close(backup_fd);
	return rc;
}

static void print_link_counts(const cl_link_rx *rx, uint64_t foreign)
{
	int i;

	printf("qnx-cluster: link accepted %llu restarts %llu refused", (unsigned long long)rx->accepted,
	       (unsigned long long)rx->restarts);
	for (i = 1; i < CL_LINK_CODES; i++)
		printf(" %s %llu", link_name[i], (unsigned long long)rx->counts[i]);
	printf(" foreign %llu\n", (unsigned long long)foreign);
	fflush(stdout);
}

/*
 * The link's way in: on udp the socket (*fd), on shmem the back end's region (*region), with SIGUSR1 held while it is
 * attached. 0, or 1 after a line on stderr.
 */
static int open_link(const cl_app_platform *p, const app_opts *o, int *fd, const void **region)
{
	void *data = NULL;
	size_t bytes = 0;
	int r;

	if (o->link_id == CL_APP_LINK_UDP) {
		*fd = bound_socket(o->bind_addr, p->link_port);
		if (*fd < 0) {
			fprintf(stderr, "qnx-cluster: the link's socket cannot be opened\n");
			return 1;
		}
		return 0;
	}
	if (!p->link_region) {
		fprintf(stderr, "qnx-cluster: the link's region cannot be attached\n");
		return 1;
	}
	hold_signals(1);
	r = p->link_region(&data, &bytes);
	hold_signals(0);
	if (r != 0)
		return 1;
	if (!data || bytes < CL_LINK_SHM_BYTES || (uintptr_t)data % 8u != 0) {
		fprintf(stderr,
			"qnx-cluster: the link's region is smaller than CL_LINK_SHM_BYTES or not 8-byte aligned\n");
		return 1;
	}
	*region = data;
	return 0;
}

/*
 * --source link: the guest's QCS1 record, read each frame from the region (shmem) or drained from the socket (udp), and
 * drawn as cl_link_rx's state after its stale bound; nothing of the feed step here.
 */
static int run_link(const cl_app_platform *p, const app_opts *o, cl_app_display *d)
{
	static unsigned char buf[APP_RECV_BYTES];
	const void *region = NULL;
	struct pollfd pfd;
	cl_link_rx rx;
	uint64_t start, now, next_frame = 0, foreign = 0;
	int fd = -1, rc = 0;

	if (open_link(p, o, &fd, &region) != 0)
		return 1;
	if (mono_ms(&start) != 0) {
		fprintf(stderr, "qnx-cluster: the clock cannot be read\n");
		if (fd >= 0)
			close(fd);
		return 1;
	}
	printf("qnx-cluster: ready\n");
	fflush(stdout);
	cl_link_rx_init(&rx);
	pfd.fd = fd;
	pfd.events = POLLIN;
	while (!stop_flag) {
		int n = fd >= 0 ? cl_app_link_drain(fd, &rx, o->peer_addr, buf, sizeof buf, start, &stop_flag,
						    &foreign) : 0;

		if (n < 0 || mono_ms(&now) != 0) {
			fprintf(stderr, "qnx-cluster: the socket or the clock failed\n");
			rc = 1;
			break;
		}
		now -= start;
		if (dump_flag) {
			dump_flag = 0;
			cl_link_rx_tick(&rx, now);
			dump_now(o, d, &rx.state);
			continue;
		}
		if (now >= next_frame) {
			if (region)
				(void)cl_link_rx_shm(&rx, now, region);	/* once a frame period, no poke */
			cl_link_rx_tick(&rx, now);
			if (draw(o, d, &rx.state, now) != 0) {
				rc = stop_flag ? 0 : 1;	/* a frame a stop cut short: the stop's end */
				break;
			}
			next_frame = next_after(next_frame, now, p->period_ms);
			continue;
		}
		/*
		 * on udp, datagrams left by a full pass are read at once; otherwise a datagram, the next frame or a
		 * signal
		 */
		if (poll(fd >= 0 ? &pfd : NULL, fd >= 0 ? 1u : 0u,
			 n == CL_APP_DRAIN_MAX ? 0 : wait_for(next_frame, now)) < 0 && errno != EINTR) {
			fprintf(stderr, "qnx-cluster: poll failed\n");
			rc = 1;
			break;
		}
	}
	if (fd >= 0)
		close(fd);
	print_link_counts(&rx, foreign);
	return rc;
}

int cl_app_pattern(const cl_canvas *canvas)
{
	static const uint32_t bar[3] = { CL_RGB(255, 0, 0), CL_RGB(0, 255, 0), CL_RGB(0, 0, 255) };
	const uint32_t white = CL_RGB(255, 255, 255);
	int x, y, t, inner;

	if (!canvas || !canvas->pixels || canvas->width < CL_DESIGN_W || canvas->width > CL_CANVAS_MAX ||
	    canvas->height < CL_DESIGN_H || canvas->height > CL_CANVAS_MAX || canvas->stride < canvas->width)
		return -1;
	t = (canvas->width < canvas->height ? canvas->width : canvas->height) / CL_APP_PATTERN_EDGE;
	inner = canvas->width - 2 * t;
	for (y = 0; y < canvas->height; y++) {
		uint32_t *row = canvas->pixels + (size_t)y * (size_t)canvas->stride;

		for (x = 0; x < canvas->width; x++) {
			int edge = x < t || x >= canvas->width - t || y < t || y >= canvas->height - t;
			int mark = x < 4 * t && y < 4 * t;

			row[x] = edge || mark ? white : bar[(x - t) * 3 / inner];
		}
	}
	return 0;
}

/*
 * --budget-check: the budget script through v2 into the display's buffers, timed by the platform's now_us (NULL:
 * CLOCK_MONOTONIC), its verdict lines on stdout and nothing else. SIGTERM and SIGINT end it by their default action.
 */
static int run_budget(const cl_app_platform *p, const app_opts *o, cl_app_display *d)
{
	int r;

	(void)sigaction(SIGTERM, &dfl, NULL);
	(void)sigaction(SIGINT, &dfl, NULL);
	r = r2ops->budget(r2ctx, o->budget, d, p->now_us ? p->now_us : mono_us, stdout);
	fflush(stdout);
	if (r != 0) {
		fprintf(stderr, "qnx-cluster: --budget-check: a frame, a post or the clock failed\n");
		return 1;
	}
	return 0;
}

/* The display's run: the budget check, the pattern or the cluster, v2's renderer made first and freed after. */
static int run_display(const cl_app_platform *p, const app_opts *o, cl_app_display *d)
{
	int r;

	if (o->r2) {
		if (d->width < CL_APP_FULL_W || d->height < CL_APP_FULL_H) {
			fprintf(stderr, "qnx-cluster: --renderer v2 needs buffers of at least %dx%d\n", CL_APP_FULL_W,
				CL_APP_FULL_H);
			return 1;
		}
		r2ctx = r2ops->create(d->width, d->height, o->swap_rb, o->level_id);
		if (!r2ctx) {
			fprintf(stderr, "qnx-cluster: the renderer v2 cannot be made\n");
			return 1;
		}
	}
	if (o->budget)
		r = run_budget(p, o, d);
	else if (o->pattern)
		r = run_pattern(p, o, d);
	else
		r = o->source_id == CL_APP_SOURCE_LINK ? run_link(p, o, d) : run_cluster(p, o, d);
	if (r2ctx)
		r2ops->destroy(r2ctx);
	r2ctx = NULL;
	return r;
}

int cl_app_main(int argc, char **argv, const cl_app_platform *platform)
{
	app_opts o;
	cl_app_display d;
	int r = parse(argc, argv, &o);

	if (r != 0)
		return r;
	if (o.r2 && !platform->r2)
		return refuse("--renderer v2 and --budget-check: the renderer v2 is not built in to this back end");
	if (o.source_id == CL_APP_SOURCE_SCORE && !platform->score_open)
		return refuse("--source score is not built in to this back end");
	r2ops = o.r2 ? platform->r2 : NULL;
	if (o.clock)
		feed.clock_min = platform->clock_min ? platform->clock_min : local_min;
	if (o.render_state)
		return render_state(o.render_state, o.dump, o.width ? o.width : CL_APP_FULL_W,
				    o.width ? o.height : CL_APP_FULL_H, o.level_id);
	if (o.heartbeat && open_heartbeat() != 0)
		return refuse("--heartbeat: descriptor CL_SUPER_HEARTBEAT_FD is not a pipe open for writing");
	if (set_signals(o.pattern || o.budget) != 0) {
		fprintf(stderr, "qnx-cluster: the signal handlers cannot be set\n");
		return 1;
	}
	memset(&d, 0, sizeof d);
	hold_signals(1);
	r = platform->open(&d, o.route_id, o.width, o.height);
	hold_signals(0);
	if (r != 0)
		return 1;
	if (d.width < CL_DESIGN_W || d.width > CL_CANVAS_MAX || d.height < CL_DESIGN_H || d.height > CL_CANVAS_MAX) {
		fprintf(stderr, "qnx-cluster: the display's buffers are outside the canvas bounds: give --size\n");
		return 1;
	}
	return run_display(platform, &o, &d);
}
