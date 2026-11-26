/*
 * cl_app.c -- qnx-cluster's portable half (sdv/cluster; cl_app.h says what it does).
 *
 * POSIX only (C99's libm comes in through cl_feed.c): the command line, the one-shot dump, the test pattern, and the
 * live loop with its socket, poll(), the one clock read (CLOCK_MONOTONIC), the signals and the dump's file write. No
 * Screen call: those are qnx_cluster.c's, behind cl_app_display. Integers only.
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
#include <time.h>
#include <unistd.h>

#include "cl_app.h"
#include "cl_feed.h"
#include "cl_render.h"
#include "cl_state.h"
#include "cl_step.h"

#define APP_RECV_BYTES 65536	/* more than any UDP payload, so a datagram's length is its own */

/* The counters' names, by CL_DROP_* and CL_DROP_ORDER, as cluster-sim prints them. */
static const char *const drop_name[CL_STEP_DROPS] = {
	"", "length", "magic", "version", "flags-reserved", "reserved-nonzero", "absent-nonzero",
	"age-without-periodic", "not-finite", "hazard-range", "seq-zero", "order"
};

static volatile sig_atomic_t stop_flag;	/* SIGTERM or SIGINT */
static volatile sig_atomic_t dump_flag;	/* SIGUSR1 */
static sigset_t held;			/* SIGUSR1 alone: held while the display is opened and a frame or a dump made */
static struct sigaction dfl;		/* SIG_DFL, put back for SIGTERM and SIGINT by the first of them */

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

/* The command line. */
typedef struct app_opts {
	const char *render_state, *dump, *size, *route;
	int pattern, swap_rb;
	int width, height;	/* --size; 0 when it is not given */
	int route_id;		/* CL_APP_ROUTE_* */
} app_opts;

static int usage(void)
{
	fprintf(stderr, "qnx-cluster: usage: qnx-cluster --render-state FILE --dump PATH [--size WxH]\n"
		"       qnx-cluster --pattern [--route window|pixmap] [--size WxH] [--swap-rb]\n"
		"       qnx-cluster [--route window|pixmap] [--size WxH] [--swap-rb] [--dump PATH]\n");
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

static int parse(int argc, char **argv, app_opts *o)
{
	static const char *const valued[] = { "--render-state", "--dump", "--size", "--route" };
	static const char *const flags[] = { "--pattern", "--swap-rb" };
	int i;

	memset(o, 0, sizeof *o);
	for (i = 1; i < argc; i++) {
		const char **slot[4];
		int *flag[2];
		int k;

		slot[0] = &o->render_state;
		slot[1] = &o->dump;
		slot[2] = &o->size;
		slot[3] = &o->route;
		flag[0] = &o->pattern;
		flag[1] = &o->swap_rb;
		for (k = 0; k < 2; k++)
			if (strcmp(argv[i], flags[k]) == 0)
				break;
		if (k < 2) {
			if (*flag[k]) {
				fprintf(stderr, "qnx-cluster: %s is given twice\n", flags[k]);
				return 2;
			}
			*flag[k] = 1;
			continue;
		}
		for (k = 0; k < 4; k++)
			if (strcmp(argv[i], valued[k]) == 0)
				break;
		if (k == 4)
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
	if (o->render_state) {
		if (o->pattern || o->route || o->swap_rb)
			return refuse("--render-state takes --dump and --size only");
		if (!o->dump)
			return refuse("--render-state needs --dump");
	}
	if (o->pattern && o->dump)
		return refuse("--pattern takes --route, --size and --swap-rb only");
	return 0;
}

/* CLOCK_MONOTONIC in ms: 0, or -1 when it cannot be read. */
static int mono_ms(uint64_t *ms)
{
	struct timespec ts;

	if (clock_gettime(CLOCK_MONOTONIC, &ts) != 0)
		return -1;
	*ms = (uint64_t)ts.tv_sec * 1000u + (uint64_t)ts.tv_nsec / 1000000u;
	return 0;
}

/* The dump of state at width x height to path. 0, or -1 when it cannot be written. */
static int write_dump(const char *path, const cl_state *state, int width, int height)
{
	FILE *f = fopen(path, "wb");
	int r;

	if (!f)
		return -1;
	r = cl_dump_ppm(f, state, width, height);
	if (fclose(f) != 0)
		r = -1;
	return r;
}

static int render_state(const char *file, const char *dump, int width, int height)
{
	unsigned char buf[CL_FEED_BYTES + 1];
	cl_step ctx;
	size_t n;
	int r;
	FILE *f = fopen(file, "rb");

	if (!f)
		return refuse("--render-state: the file cannot be read");
	n = fread(buf, 1, sizeof buf, f);
	r = ferror(f);
	fclose(f);
	if (r)
		return refuse("--render-state: the file cannot be read");
	if (n != CL_FEED_BYTES)
		return refuse("--render-state: the file is not one 48-byte datagram");
	cl_step_init(&ctx);
	r = cl_feed_step(&ctx, 0, buf, n);
	if (r != CL_FEED_OK) {
		fprintf(stderr, "qnx-cluster: --render-state: the datagram is dropped (%s)\n", drop_name[r]);
		return 2;
	}
	if (write_dump(dump, &ctx.state, width, height) != 0) {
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
	printf("\n");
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
 * UNVERIFIED); one that comes meanwhile is taken as the hold ends, and the loop reads its flag before it waits again.
 * SIGTERM and SIGINT are not held: a frame that a stop cuts short fails, and the loop takes the failure as the stop.
 */
static void hold_signals(int on)
{
	(void)sigprocmask(on ? SIG_BLOCK : SIG_UNBLOCK, &held, NULL);
}

/* One frame: the cluster's state at now (state not NULL) or the test pattern, swapped if asked, then posted. */
static int draw(const app_opts *o, cl_app_display *d, const cl_state *state, uint64_t now)
{
	cl_canvas c;
	int r = -1;

	hold_signals(1);
	if (d->frame(d->impl, &c) != 0 || (state ? cl_render(&c, state, now) : cl_app_pattern(&c)) != 0) {
		fprintf(stderr, "qnx-cluster: a frame cannot be drawn\n");
	} else {
		if (o->swap_rb)
			cl_canvas_swap_rb(&c);
		if (d->show(d->impl) != 0)
			fprintf(stderr, "qnx-cluster: a frame cannot be posted\n");
		else
			r = 0;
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
	r = write_dump(o->dump, state, d->width, d->height);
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

int cl_app_drain(int fd, cl_step *ctx, unsigned char *buf, size_t size, uint64_t start_ms,
		 const volatile sig_atomic_t *stop)
{
	int n = 0;

	while (n < CL_APP_DRAIN_MAX && !*stop) {
		uint64_t now;
		ssize_t r = recv(fd, buf, size, 0);

		if (r < 0)
			return errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR ? n : -1;
		if (mono_ms(&now) != 0)
			return -1;
		(void)cl_feed_step(ctx, now - start_ms, buf, (size_t)r);
		n++;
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

static int run_cluster(const cl_app_platform *p, const app_opts *o, cl_app_display *d)
{
	static unsigned char buf[APP_RECV_BYTES];
	struct sockaddr_in sa;
	struct pollfd pfd;
	cl_step ctx;
	uint64_t start, now, next_frame = 0;
	int fd, fl = -1, rc = 0;

	fd = socket(AF_INET, SOCK_DGRAM, 0);
	memset(&sa, 0, sizeof sa);
	sa.sin_family = AF_INET;
	sa.sin_port = htons(p->port);
	sa.sin_addr.s_addr = htonl(p->addr);
	if (fd >= 0)
		fl = fcntl(fd, F_GETFL);
	if (fd < 0 || fl < 0 || fcntl(fd, F_SETFL, fl | O_NONBLOCK) != 0 ||
	    bind(fd, (const struct sockaddr *)&sa, sizeof sa) != 0) {
		fprintf(stderr, "qnx-cluster: the socket cannot be opened\n");
		if (fd >= 0)
			close(fd);
		return 1;
	}
	if (mono_ms(&start) != 0) {
		fprintf(stderr, "qnx-cluster: the clock cannot be read\n");
		close(fd);
		return 1;
	}
	printf("qnx-cluster: ready\n");
	fflush(stdout);
	cl_step_init(&ctx);
	pfd.fd = fd;
	pfd.events = POLLIN;
	while (!stop_flag) {
		int n = cl_app_drain(fd, &ctx, buf, sizeof buf, start, &stop_flag);

		if (n < 0 || mono_ms(&now) != 0) {
			fprintf(stderr, "qnx-cluster: the socket or the clock failed\n");
			rc = 1;
			break;
		}
		now -= start;
		if (dump_flag) {
			dump_flag = 0;
			cl_tick(&ctx, now);
			dump_now(o, d, &ctx.state);
			continue;
		}
		if (now >= next_frame) {
			cl_tick(&ctx, now);
			if (draw(o, d, &ctx.state, now) != 0) {
				rc = stop_flag ? 0 : 1;	/* a frame a stop cut short: the stop's end */
				break;
			}
			next_frame = next_after(next_frame, now, p->period_ms);
			continue;
		}
		/* datagrams left by a full pass are read at once; otherwise a datagram, the next frame or a signal */
		if (poll(&pfd, 1, n == CL_APP_DRAIN_MAX ? 0 : wait_for(next_frame, now)) < 0 && errno != EINTR) {
			fprintf(stderr, "qnx-cluster: poll failed\n");
			rc = 1;
			break;
		}
	}
	close(fd);
	print_counts(&ctx);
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

int cl_app_main(int argc, char **argv, const cl_app_platform *platform)
{
	app_opts o;
	cl_app_display d;
	int r = parse(argc, argv, &o);

	if (r != 0)
		return r;
	if (o.render_state)
		return render_state(o.render_state, o.dump, o.width ? o.width : CL_APP_FULL_W,
				    o.width ? o.height : CL_APP_FULL_H);
	if (set_signals(o.pattern) != 0) {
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
	return o.pattern ? run_pattern(platform, &o, &d) : run_cluster(platform, &o, &d);
}
