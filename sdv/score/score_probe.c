/*
 * score_probe.c -- score-probe, the tests' two ends of the LoLa feed (sdv/score; the project's local design notes, not in
 * this tree). Never deployed.
 *
 *   score-probe send LIB CONFIG INSTANCE [OFFSET_MS]
 *   score-probe read LIB CONFIG INSTANCE
 *   score-probe step
 *
 * LIB is libcl_score.so, loaded with dlopen as a program that links nothing of S-CORE loads it.
 *
 * send publishes each line of hex on its standard input as one datagram (an empty line is an empty one), stamped with
 * CLOCK_MONOTONIC plus OFFSET_MS, and prints "probe: sent R", R cl_score_send's result.
 *
 * read takes what there is every READ_MS and hands each datagram to cl_feed_step, printing
 *   probe: took NOW_MS RESULT HEX
 * NOW_MS the step's clock. On its standard input it takes two commands:
 *   state             cl_tick, then "probe: state now N mode N present N... late N bad N", names and values in turn
 *   dump PATH W H     cl_tick, then cl_dump_ppm of the state to PATH, and "probe: dump R"
 *
 * step is read with no S-CORE and no clock: each line "NOW_MS HEX" is one datagram taken at NOW_MS, and "state NOW_MS"
 * prints the state at it, so that a reader's lines can be replayed and compared.
 *
 * send and read print "probe: ready" once they run. All three end at the end of their standard input with exit 0; 1 when
 * the library, the configuration or the instance is refused, 2 for a wrong command line or input line.
 */
#define _POSIX_C_SOURCE 200809L

#include <dlfcn.h>
#include <errno.h>
#include <poll.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#include "cl_feed.h"
#include "cl_render.h"
#include "cl_score.h"
#include "cl_state.h"
#include "cl_step.h"

#define READ_MS 10		/* design value: as cl-gw out */
#define LINE_BYTES 4096		/* a datagram in hex and one more byte fit */

static struct {
	int (*init)(const char *);
	cl_score_tx *(*tx_open)(const char *);
	int (*send)(cl_score_tx *, const unsigned char *, size_t, uint64_t);
	void (*tx_close)(cl_score_tx *);
	cl_score_rx *(*rx_open)(const char *);
	int (*take)(cl_score_rx *, uint64_t, unsigned char *, size_t, size_t *);
	void (*rx_counts)(const cl_score_rx *, uint64_t *, uint64_t *);
	void (*rx_close)(cl_score_rx *);
} api;

static int fail(int rc, const char *what)
{
	fprintf(stderr, "probe: %s\n", what);
	return rc;
}

/* A function of the library into the pointer at fn (C has no cast from dlsym's void * to a function). */
static int symbol(void *lib, const char *name, void *fn)
{
	void *found = dlsym(lib, name);

	memcpy(fn, &found, sizeof found);
	return found ? 0 : -1;
}

static int load(const char *path, const char *config)
{
	void *lib = dlopen(path, RTLD_NOW | RTLD_LOCAL);

	if (!lib)
		return fail(1, dlerror());
	if (symbol(lib, "cl_score_init", &api.init) || symbol(lib, "cl_score_tx_open", &api.tx_open) ||
	    symbol(lib, "cl_score_send", &api.send) || symbol(lib, "cl_score_tx_close", &api.tx_close) ||
	    symbol(lib, "cl_score_rx_open", &api.rx_open) || symbol(lib, "cl_score_take", &api.take) ||
	    symbol(lib, "cl_score_rx_counts", &api.rx_counts) || symbol(lib, "cl_score_rx_close", &api.rx_close))
		return fail(1, "a function of cl_score.h is missing");
	return api.init(config) == 0 ? 0 : fail(1, "cl_score_init refused the configuration");
}

static uint64_t mono_ns(void)
{
	struct timespec ts;

	if (clock_gettime(CLOCK_MONOTONIC, &ts) != 0)
		return 0;
	return (uint64_t)ts.tv_sec * 1000000000u + (uint64_t)ts.tv_nsec;
}

static int hexval(int c)
{
	if (c >= '0' && c <= '9')
		return c - '0';
	return c >= 'a' && c <= 'f' ? c - 'a' + 10 : -1;
}

/* The bytes of a hex text; -1 when it is none, or longer than size. */
static int from_hex(const char *s, unsigned char *buf, size_t size, size_t *len)
{
	size_t k = strlen(s), i;

	if (k % 2 || k / 2 > size)
		return -1;
	for (i = 0; i < k / 2; i++) {
		int hi = hexval(s[2 * i]), lo = hexval(s[2 * i + 1]);

		if (hi < 0 || lo < 0)
			return -1;
		buf[i] = (unsigned char)(hi * 16 + lo);
	}
	*len = k / 2;
	return 0;
}

/* One datagram into the step, and its line. */
static void take_one(cl_step *ctx, uint64_t now_ms, const unsigned char *buf, size_t len)
{
	size_t i;

	printf("probe: took %llu %d ", (unsigned long long)now_ms, cl_feed_step(ctx, now_ms, buf, len));
	for (i = 0; i < len; i++)
		printf("%02x", buf[i]);
	printf("\n");
}

static void flags(const char *name, const uint8_t *f, int n)
{
	int i;

	printf(" %s ", name);
	for (i = 0; i < n; i++)
		printf("%d", f[i]);
}

static void counters(const char *name, const uint64_t *c, int n)
{
	int i;

	printf(" %s ", name);
	for (i = 0; i < n; i++)
		printf("%s%llu", i ? "," : "", (unsigned long long)c[i]);
}

static void print_state(cl_step *ctx, uint64_t now_ms, uint64_t late, uint64_t bad)
{
	const cl_state *s = &ctx->state;

	cl_tick(ctx, now_ms);
	printf("probe: state now %llu mode %d", (unsigned long long)now_ms, s->mode);
	flags("present", s->present, CL_SLOT_COUNT);
	flags("fresh", s->fresh, CL_SLOT_COUNT);
	flags("xpresent", s->xpresent, CL_XSLOT_COUNT);
	flags("xfresh", s->xfresh, CL_XSLOT_COUNT);
	printf(" speed %ld ctl %ld ax %ld steer %ld gear %d hazard %d needle %ld", (long)s->speed_kmh10, (long)s->ctl_kmh10,
	       (long)s->ax_cms2, (long)s->steer_d10, s->gear, s->hazard, (long)s->needle_kmh10);
	printf(" ay %ld odo %ld trip %ld range %ld temp %ld engage %d takeover %d left %ld", (long)s->ay_cms2, (long)s->odo_km,
	       (long)s->trip_hm, (long)s->range_km, (long)s->temp_c, s->engage, s->takeover, (long)s->takeover_s);
	printf(" accepted %llu restarts %llu", (unsigned long long)ctx->accepted, (unsigned long long)ctx->restarts);
	counters("drops", ctx->drops, CL_STEP_DROPS);
	counters("drops2", ctx->drops2, CL_DROP2_COUNT);
	printf(" late %llu bad %llu\n", (unsigned long long)late, (unsigned long long)bad);
}

static int dump(const char *path, const cl_state *state, int w, int h)
{
	FILE *f = fopen(path, "wb");
	int r;

	if (!f)
		return -1;
	r = cl_dump_ppm(f, state, w, h);
	return fclose(f) == 0 ? r : -1;
}

/* A line of standard input without its end: 1, 0 at its end, -1 when it is too long. */
static int next_line(char *line)
{
	size_t k;

	if (!fgets(line, LINE_BYTES, stdin))
		return 0;
	k = strlen(line);
	if (!k || line[k - 1] != '\n')
		return -1;
	line[k - 1] = '\0';
	return 1;
}

static int run_send(const char *instance, long long offset_ms)
{
	static char line[LINE_BYTES];
	unsigned char buf[LINE_BYTES / 2];
	cl_score_tx *tx = api.tx_open(instance);
	size_t len;
	int r;

	if (!tx)
		return fail(1, "the instance is refused");
	printf("probe: ready\n");
	while ((r = next_line(line)) == 1) {
		if (from_hex(line, buf, sizeof buf, &len) != 0) {
			r = -1;
			break;
		}
		printf("probe: sent %d\n", api.send(tx, buf, len, mono_ns() + (uint64_t)(offset_ms * 1000000)));
	}
	api.tx_close(tx);
	return r == 0 ? 0 : fail(2, "not a line of hex");
}

/* One command of read's; -1 when it is none. */
static int command(char *line, cl_step *ctx, const cl_score_rx *rx)
{
	uint64_t now = mono_ns() / 1000000u, late = 0, bad = 0;
	char path[1024];
	int w, h;

	if (!strcmp(line, "state")) {
		api.rx_counts(rx, &late, &bad);
		print_state(ctx, now, late, bad);
		return 0;
	}
	if (sscanf(line, "dump %1023s %d %d", path, &w, &h) == 3) {
		cl_tick(ctx, now);
		printf("probe: dump %d\n", dump(path, &ctx->state, w, h));
		return 0;
	}
	return -1;
}

static int run_read(const char *instance)
{
	static char line[LINE_BYTES];
	unsigned char buf[CL_SCORE_BYTES];
	cl_score_rx *rx = api.rx_open(instance);
	struct pollfd pfd = { 0, POLLIN, 0 };
	cl_step ctx;
	size_t len = 0;
	int r = 1, n;

	if (!rx)
		return fail(1, "the instance is refused");
	if (setvbuf(stdin, NULL, _IONBF, 0) != 0)	/* poll sees every line that waits */
		return fail(1, "standard input");
	cl_step_init(&ctx);
	printf("probe: ready\n");
	while (r == 1) {
		uint64_t now = mono_ns();

		while (api.take(rx, now, buf, sizeof buf, &len) == 1) {
			take_one(&ctx, now / 1000000u, buf, len);
			now = mono_ns();
		}
		n = poll(&pfd, 1, READ_MS);
		if (n < 0 && errno != EINTR)
			break;
		if (n > 0) {
			r = next_line(line);
			if (r == 1 && command(line, &ctx, rx) != 0)
				r = -1;
		}
	}
	api.rx_close(rx);
	return r == 0 ? 0 : fail(2, "not a command");
}

static int run_step(void)
{
	static char line[LINE_BYTES];
	unsigned char buf[CL_SCORE_BYTES];
	cl_step ctx;
	size_t len;
	int r;

	cl_step_init(&ctx);
	while ((r = next_line(line)) == 1) {
		const int state = !strncmp(line, "state ", 6);
		char *end;
		uint64_t now = strtoull(state ? line + 6 : line, &end, 10);

		if (state) {
			print_state(&ctx, now, 0, 0);
		} else if (*end == ' ' && from_hex(end + 1, buf, sizeof buf, &len) == 0) {
			take_one(&ctx, now, buf, len);
		} else {
			r = -1;
			break;
		}
	}
	return r == 0 ? 0 : fail(2, "not a line of step");
}

int main(int argc, char **argv)
{
	int rc;

	setvbuf(stdout, NULL, _IOLBF, BUFSIZ);
	if (argc == 2 && !strcmp(argv[1], "step"))
		return run_step();
	if ((argc == 5 || argc == 6) && !strcmp(argv[1], "send")) {
		rc = load(argv[2], argv[3]);
		return rc ? rc : run_send(argv[4], argc == 6 ? atoll(argv[5]) : 0);
	}
	if (argc == 5 && !strcmp(argv[1], "read")) {
		rc = load(argv[2], argv[3]);
		return rc ? rc : run_read(argv[4]);
	}
	return fail(2, "usage: score-probe send LIB CONFIG INSTANCE [OFFSET_MS] | read LIB CONFIG INSTANCE | step");
}
