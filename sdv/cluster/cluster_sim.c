/*
 * cluster_sim.c -- cluster-sim, the cluster's Linux back end (sdv/cluster; the project's local design notes,
 * not in this tree).
 *
 *   cluster-sim --render-state FILE --dump PATH [--size WxH]
 *   cluster-sim --listen ADDR [--port PORT] [--size WxH] [--period-ms MS] [--frames DIR [--max-frames N]]
 *               [--seconds S] [--dump PATH]
 *
 * THE ONE-SHOT DUMP. --render-state reads FILE, which must be exactly one 48-byte datagram, takes it as just accepted
 * (cl_feed_step at time 0 on a new step, so a datagram the decode drops is refused), and writes the dump of that state
 * (cl_dump_ppm: the needle settled, the blink at its lit phase) to PATH as a PPM. No socket is opened and no clock is
 * read. The size defaults to 1920 x 1080.
 *
 * THE LIVE CHECK ON THE PC. --listen binds one UDP socket to ADDR and PORT (default 7190), ADDR an IPv4 literal in
 * loopback (127.0.0.0/8) only, prints "cluster-sim: ready" once bound, and passes every datagram it receives to
 * cl_feed_step with this host's CLOCK_MONOTONIC in ms since its start, at its own receive. poll() waits for a datagram
 * or the next frame, one each --period-ms (default 100); before each frame every datagram waiting is read and stepped,
 * so none waits behind a slow frame. Each frame calls cl_tick and, with --frames, writes cl_render of the state at
 * that time (the blink on this clock) to DIR/frame-NNNNNN.ppm, from 000000, up to --max-frames (default 600) frames;
 * DIR must exist. It runs until SIGTERM or SIGINT, or for --seconds S; then it brings the state to its clock, writes
 * the dump of the state as it then is to --dump's PATH if given, and prints one line of counts:
 *   cluster-sim: accepted N restarts N dropped length N magic N ... seq-zero N order N
 *
 * --size is WxH in decimal, from 320 x 120 to 16384 x 16384 (cl_render.h's bounds); outside them it is refused and
 * nothing is drawn. A refused command line, FILE or option exits 2 and writes nothing; no argument's value is printed.
 * A dump or frame that cannot be written, or a socket that cannot be opened, exits 1. Every value it draws is
 * simulated, and it draws no counter: the counts go to stdout only.
 *
 * POSIX (C99's libm included) only; the step, the decode and the renderer are cl_step.c, cl_feed.c and cl_render.c.
 */
#define _POSIX_C_SOURCE 200809L

#include <arpa/inet.h>
#include <errno.h>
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

#include "cl_feed.h"
#include "cl_render.h"
#include "cl_state.h"
#include "cl_step.h"

/* Design values. */
#define SIM_PERIOD_MS 100	/* the frame period's default: the feeder's tick */
#define SIM_MAX_FRAMES 600	/* --frames writes at most this many by default */
#define SIM_FULL_W 1920		/* the default size, the first display size */
#define SIM_FULL_H 1080
#define SIM_RECV_BYTES 65536	/* more than any UDP payload, so a datagram's length is its own */

/* The counters' names, by CL_DROP_* and CL_DROP_ORDER (clfeed.DROP_CODES's names, then the order rule). */
static const char *const drop_name[CL_STEP_DROPS] = {
	"", "length", "magic", "version", "flags-reserved", "reserved-nonzero", "absent-nonzero",
	"age-without-periodic", "not-finite", "hazard-range", "seq-zero", "order"
};

static volatile sig_atomic_t stop_flag;

static void on_stop(int sig)
{
	(void)sig;
	stop_flag = 1;
}

static int usage(void)
{
	fprintf(stderr, "cluster-sim: usage: cluster-sim --render-state FILE --dump PATH [--size WxH]\n"
		"       cluster-sim --listen ADDR [--port PORT] [--size WxH] [--period-ms MS] [--frames DIR"
		" [--max-frames N]] [--seconds S] [--dump PATH]\n");
	return 2;
}

static int refuse(const char *what)
{
	fprintf(stderr, "cluster-sim: %s\n", what);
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

static uint64_t mono_ms(void)
{
	struct timespec ts;

	if (clock_gettime(CLOCK_MONOTONIC, &ts) != 0)
		return 0;
	return (uint64_t)ts.tv_sec * 1000u + (uint64_t)ts.tv_nsec / 1000000u;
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

static int write_frame(const char *dir, unsigned n, const cl_canvas *c)
{
	char path[4096];
	FILE *f;
	int r;

	if (snprintf(path, sizeof path, "%s/frame-%06u.ppm", dir, n) >= (int)sizeof path)
		return -1;
	f = fopen(path, "wb");
	if (!f)
		return -1;
	r = cl_ppm_write(f, c);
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
		fprintf(stderr, "cluster-sim: --render-state: the datagram is dropped (%s)\n", drop_name[r]);
		return 2;
	}
	if (write_dump(dump, &ctx.state, width, height) != 0) {
		fprintf(stderr, "cluster-sim: --dump: the dump cannot be written\n");
		return 1;
	}
	return 0;
}

static void print_counts(const cl_step *ctx)
{
	int i;

	printf("cluster-sim: accepted %llu restarts %llu dropped", (unsigned long long)ctx->accepted,
	       (unsigned long long)ctx->restarts);
	for (i = 1; i < CL_STEP_DROPS; i++)
		printf(" %s %llu", drop_name[i], (unsigned long long)ctx->drops[i]);
	printf("\n");
	fflush(stdout);
}

struct live_opts {
	struct in_addr addr;
	int port, width, height, period_ms;
	long seconds;
	long max_frames;
	const char *frames, *dump;
};

/*
 * Every datagram waiting on fd, each passed to cl_feed_step on the clock at its own receive, until none is left: so no
 * datagram waits behind a slow frame to be stepped late as new. 0, or -1 when a receive fails.
 */
static int drain(int fd, cl_step *ctx, unsigned char *buf, size_t size, uint64_t start)
{
	for (;;) {
		ssize_t n = recv(fd, buf, size, MSG_DONTWAIT);

		if (n < 0)
			return errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR ? 0 : -1;
		(void)cl_feed_step(ctx, mono_ms() - start, buf, (size_t)n);
	}
}

static int listen_live(const struct live_opts *o)
{
	static unsigned char buf[SIM_RECV_BYTES];
	struct sockaddr_in sa;
	struct sigaction act;
	struct pollfd pfd;
	cl_canvas c;
	cl_step ctx;
	uint64_t start, now, next_frame, end;
	unsigned frames = 0;
	int fd, rc = 0;

	memset(&act, 0, sizeof act);
	act.sa_handler = on_stop;
	sigemptyset(&act.sa_mask);
	if (sigaction(SIGTERM, &act, NULL) != 0 || sigaction(SIGINT, &act, NULL) != 0) {
		fprintf(stderr, "cluster-sim: the signal handlers cannot be set\n");
		return 1;
	}
	c.pixels = NULL;
	c.width = o->width;
	c.height = o->height;
	c.stride = o->width;
	if (o->frames) {
		c.pixels = malloc((size_t)o->width * (size_t)o->height * sizeof *c.pixels);
		if (!c.pixels) {
			fprintf(stderr, "cluster-sim: the canvas cannot be allocated\n");
			return 1;
		}
	}
	fd = socket(AF_INET, SOCK_DGRAM, 0);
	memset(&sa, 0, sizeof sa);
	sa.sin_family = AF_INET;
	sa.sin_port = htons((uint16_t)o->port);
	sa.sin_addr = o->addr;
	if (fd < 0 || bind(fd, (const struct sockaddr *)&sa, sizeof sa) != 0) {
		fprintf(stderr, "cluster-sim: --listen: the socket cannot be opened\n");
		if (fd >= 0)
			close(fd);
		free(c.pixels);
		return 1;
	}
	printf("cluster-sim: ready\n");
	fflush(stdout);

	cl_step_init(&ctx);
	start = mono_ms();
	next_frame = 0;
	end = o->seconds > 0 ? (uint64_t)o->seconds * 1000u : UINT64_MAX;
	pfd.fd = fd;
	pfd.events = POLLIN;
	while (!stop_flag) {
		uint64_t wake;

		if (drain(fd, &ctx, buf, sizeof buf, start) != 0) {
			fprintf(stderr, "cluster-sim: recv failed\n");
			rc = 1;
			break;
		}
		now = mono_ms() - start;
		if (now >= end)
			break;
		if (now >= next_frame) {
			cl_tick(&ctx, now);
			if (o->frames && frames < (unsigned long)o->max_frames) {
				if (cl_render(&c, &ctx.state, now) != 0 || write_frame(o->frames, frames, &c) != 0) {
					fprintf(stderr, "cluster-sim: --frames: a frame cannot be written\n");
					rc = 1;
					break;
				}
				frames++;
			}
			next_frame += (uint64_t)o->period_ms;
			if (next_frame <= now)
				next_frame = now + (uint64_t)o->period_ms;
		}
		wake = next_frame < end ? next_frame : end;
		/* a datagram, the next frame or a signal; what arrived is read at the top of the next pass */
		if (poll(&pfd, 1, (int)(wake - now)) < 0 && errno != EINTR) {
			fprintf(stderr, "cluster-sim: poll failed\n");
			rc = 1;
			break;
		}
	}
	close(fd);
	free(c.pixels);
	cl_tick(&ctx, mono_ms() - start);
	if (rc == 0 && o->dump && write_dump(o->dump, &ctx.state, o->width, o->height) != 0) {
		fprintf(stderr, "cluster-sim: --dump: the dump cannot be written\n");
		rc = 1;
	}
	print_counts(&ctx);
	return rc;
}

int main(int argc, char **argv)
{
	const char *state_file = NULL, *dump = NULL, *size = NULL, *listen_addr = NULL, *port = NULL;
	const char *period = NULL, *frames = NULL, *max_frames = NULL, *seconds = NULL;
	struct live_opts o;
	struct stat sb;
	int i, width = SIM_FULL_W, height = SIM_FULL_H;

	for (i = 1; i < argc; i += 2) {
		static const char *const names[] = { "--render-state", "--dump", "--size", "--listen", "--port",
						     "--period-ms", "--frames", "--max-frames", "--seconds" };
		const char **slot[9];
		int k;

		slot[0] = &state_file;
		slot[1] = &dump;
		slot[2] = &size;
		slot[3] = &listen_addr;
		slot[4] = &port;
		slot[5] = &period;
		slot[6] = &frames;
		slot[7] = &max_frames;
		slot[8] = &seconds;
		for (k = 0; k < 9; k++)
			if (strcmp(argv[i], names[k]) == 0)
				break;
		if (k == 9)
			return usage();
		if (i + 1 >= argc) {
			fprintf(stderr, "cluster-sim: %s needs a value\n", names[k]);
			return 2;
		}
		if (*slot[k]) {
			fprintf(stderr, "cluster-sim: %s is given twice\n", names[k]);
			return 2;
		}
		*slot[k] = argv[i + 1];
	}
	if (size && parse_size(size, &width, &height) != 0)
		return refuse("--size: not WxH within the canvas bounds (CL_DESIGN_W..CL_CANVAS_MAX by "
			      "CL_DESIGN_H..CL_CANVAS_MAX)");
	if (state_file) {
		if (listen_addr || port || period || frames || max_frames || seconds)
			return refuse("--render-state takes --dump and --size only");
		if (!dump)
			return refuse("--render-state needs --dump");
		return render_state(state_file, dump, width, height);
	}
	if (!listen_addr)
		return usage();
	memset(&o, 0, sizeof o);
	if (inet_pton(AF_INET, listen_addr, &o.addr) != 1 || (ntohl(o.addr.s_addr) >> 24) != 127)
		return refuse("--listen: not an IPv4 literal in loopback (127.0.0.0/8)");
	o.port = port ? (int)parse_num(port, 1, 65535) : CL_FEED_PORT;
	o.period_ms = period ? (int)parse_num(period, 1, 60000) : SIM_PERIOD_MS;
	o.seconds = seconds ? parse_num(seconds, 1, 86400) : 0;
	o.max_frames = max_frames ? parse_num(max_frames, 1, 1000000) : SIM_MAX_FRAMES;
	if (o.port < 0)
		return refuse("--port: not a port in 1..65535");
	if (o.period_ms < 0)
		return refuse("--period-ms: not a number of ms in 1..60000");
	if (o.seconds < 0)
		return refuse("--seconds: not a number of seconds in 1..86400");
	if (o.max_frames < 0)
		return refuse("--max-frames: not a number in 1..1000000");
	if (max_frames && !frames)
		return refuse("--max-frames needs --frames");
	if (frames && (stat(frames, &sb) != 0 || !S_ISDIR(sb.st_mode)))
		return refuse("--frames: not a directory");
	o.width = width;
	o.height = height;
	o.frames = frames;
	o.dump = dump;
	return listen_live(&o);
}
