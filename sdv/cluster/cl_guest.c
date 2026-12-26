/*
 * cl_guest.c -- qnx-cluster-guest's portable half (sdv/cluster; cl_guest.h says what it does).
 *
 * POSIX only: the command line, the two sockets, poll(), the one clock read (CLOCK_MONOTONIC), the signals and the
 * publish. No shared-memory call: the region is the platform's (qnx_cl_guest.c on the Pi), and no Screen call: the
 * guest draws nothing. Integers only.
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
#include <string.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>

#include "cl_feed.h"
#include "cl_guest.h"
#include "cl_link.h"
#include "cl_state.h"
#include "cl_step.h"

#define GUEST_RECV_BYTES 65536	/* more than any UDP payload, so a datagram's length is its own */
#define GUEST_PERIOD_LIMIT_MS 60000	/* the platform's period_ms is 1..this */

/* The counters' names, by CL_DROP_* and CL_DROP_ORDER, as cluster-sim prints them. */
static const char *const drop_name[CL_STEP_DROPS] = {
	"", "length", "magic", "version", "flags-reserved", "reserved-nonzero", "absent-nonzero",
	"age-without-periodic", "not-finite", "hazard-range", "seq-zero", "order"
};

static volatile sig_atomic_t stop_flag;	/* SIGTERM or SIGINT */

static void on_stop(int sig)
{
	(void)sig;
	stop_flag = 1;
}

/* The command line. */
typedef struct guest_opts {
	const char *link, *to, *feed_bind, *feed_peer;
	int selftest;
	int udp;		/* --link udp */
	uint32_t to_addr;	/* --to, in host order */
	uint32_t feed_bind_addr;	/* --feed-bind and --feed-peer, the same; 0 when not given */
	uint32_t feed_peer_addr;
} guest_opts;

/* The link: the region's data on the shmem form, the socket and the last seq on the UDP form. */
typedef struct guest_link {
	int udp;
	void *region;
	int fd;
	struct sockaddr_in to;
	uint64_t seq;
	uint64_t published;
} guest_link;

static int usage(void)
{
	fprintf(stderr, "qnx-cluster-guest: usage: qnx-cluster-guest [--link shmem|udp] [--to ADDR] [--selftest]\n"
	    "                                                [--feed-bind ADDR] [--feed-peer ADDR]\n");
	return 2;
}

static int refuse(const char *what)
{
	fprintf(stderr, "qnx-cluster-guest: %s\n", what);
	return 2;
}

/* A dotted-decimal IPv4 literal: four parts of one to three digits, each 0..255 with no leading zero. 0, or -1. */
static int parse_ipv4(const char *s, uint32_t *addr)
{
	uint32_t a = 0;
	int part;

	for (part = 0; part < 4; part++) {
		uint32_t v = 0;
		int n = 0;

		if (part > 0 && *s++ != '.')
			return -1;
		for (; *s >= '0' && *s <= '9'; s++, n++) {
			if (n == 3 || (n == 1 && v == 0))
				return -1;
			v = v * 10u + (uint32_t)(*s - '0');
		}
		if (n == 0 || v > 255u)
			return -1;
		a = a << 8 | v;
	}
	if (*s)
		return -1;
	*addr = a;
	return 0;
}

/* Loopback (127.0.0.0/8) or RFC 1918 (10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16). */
static int private_or_loopback(uint32_t a)
{
	return (a >> 24) == 127u || (a >> 24) == 10u || (a >> 20) == 0xAC1u || (a >> 16) == 0xC0A8u;
}

/* Where option name's value goes, or NULL when there is no such option. */
static const char **value_of(guest_opts *o, const char *name)
{
	return strcmp(name, "--link") == 0 ? &o->link : strcmp(name, "--to") == 0 ? &o->to :
	       strcmp(name, "--feed-bind") == 0 ? &o->feed_bind :
	       strcmp(name, "--feed-peer") == 0 ? &o->feed_peer : NULL;
}

static int parse(int argc, char **argv, guest_opts *o)
{
	const char **slot;
	int i;

	memset(o, 0, sizeof *o);
	for (i = 1; i < argc; i++) {
		if (strcmp(argv[i], "--selftest") == 0) {
			if (o->selftest)
				return refuse("--selftest is given twice");
			o->selftest = 1;
		} else if ((slot = value_of(o, argv[i])) != NULL) {
			if (i + 1 >= argc) {
				fprintf(stderr, "qnx-cluster-guest: %s needs a value\n", argv[i]);
				return 2;
			}
			if (*slot) {
				fprintf(stderr, "qnx-cluster-guest: %s is given twice\n", argv[i]);
				return 2;
			}
			*slot = argv[++i];
		} else {
			return usage();
		}
	}
	if (o->link && strcmp(o->link, "shmem") != 0 && strcmp(o->link, "udp") != 0)
		return refuse("--link: not shmem or udp");
	o->udp = o->link && strcmp(o->link, "udp") == 0;
	if (o->udp && !o->to)
		return refuse("--link udp needs --to");
	if (!o->udp && o->to)
		return refuse("--to is taken with --link udp only");
	if (o->to && (parse_ipv4(o->to, &o->to_addr) != 0 || !private_or_loopback(o->to_addr)))
		return refuse("--to: not an IPv4 literal in loopback or RFC 1918");
	if (o->selftest && (o->feed_bind || o->feed_peer))
		return refuse("--selftest does not take --feed-bind or --feed-peer");
	if (o->feed_bind && (parse_ipv4(o->feed_bind, &o->feed_bind_addr) != 0 ||
			     !private_or_loopback(o->feed_bind_addr)))
		return refuse("--feed-bind: not an IPv4 literal in loopback or RFC 1918");
	if (o->feed_peer && (parse_ipv4(o->feed_peer, &o->feed_peer_addr) != 0 ||
			     !private_or_loopback(o->feed_peer_addr)))
		return refuse("--feed-peer: not an IPv4 literal in loopback or RFC 1918");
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

static void put_u32(unsigned char *p, uint32_t v)
{
	p[0] = (unsigned char)(v & 0xFFu);
	p[1] = (unsigned char)(v >> 8 & 0xFFu);
	p[2] = (unsigned char)(v >> 16 & 0xFFu);
	p[3] = (unsigned char)(v >> 24 & 0xFFu);
}

/*
 * --selftest's state: cl_feed_step at time 0 on a new step of the moving-d golden's datagram (the v, a_x and steer of
 * tests/test_sdv_cluster_qnx.py's DUMP_GOLDENS as binary32 bits, forward gear 3, the hazard present and off, no set
 * speed), its needle at its speed.
 */
static void selftest_state(cl_state *st)
{
	unsigned char d[CL_FEED_BYTES];
	cl_step ctx;

	memset(d, 0, sizeof d);
	memcpy(d, CL_FEED_MAGIC, 4);
	d[4] = CL_FEED_VERSION;
	d[5] = CL_F_V | CL_F_AX | CL_F_STEER | CL_F_GEAR | CL_F_HAZARD;
	d[8] = 1;			/* seq 1 */
	put_u32(d + 24, 0x41580000u);	/* v */
	put_u32(d + 28, 0x3F59999Au);	/* a_x */
	put_u32(d + 32, 0x40D00000u);	/* steer */
	d[40] = 3;			/* gear */
	cl_step_init(&ctx);
	(void)cl_feed_step(&ctx, 0, d, sizeof d);
	*st = ctx.state;
	st->needle_kmh10 = st->speed_kmh10;
}

/* SIGTERM and SIGINT stop; no SA_RESTART, so poll() wakes. */
static int set_signals(void)
{
	struct sigaction stop;

	memset(&stop, 0, sizeof stop);
	stop.sa_handler = on_stop;
	if (sigemptyset(&stop.sa_mask) != 0 || sigaction(SIGTERM, &stop, NULL) != 0 ||
	    sigaction(SIGINT, &stop, NULL) != 0)
		return -1;
	return 0;
}

/* The link of o: the region (shmem) or the socket (udp). 0, or -1 after one line on stderr. */
static int open_link(const cl_guest_platform *p, const guest_opts *o, guest_link *l)
{
	int fl = -1;

	memset(l, 0, sizeof *l);
	l->fd = -1;
	l->udp = o->udp;
	if (!o->udp) {
		size_t bytes = 0;

		if (p->open_region(CL_GUEST_REGION, &l->region, &bytes) != 0)
			return -1;
		if (!l->region || bytes < CL_LINK_SHM_BYTES) {
			fprintf(stderr, "qnx-cluster-guest: the region is smaller than the link's layout\n");
			return -1;
		}
		return 0;
	}
	l->to.sin_family = AF_INET;
	l->to.sin_port = htons(p->link_port);
	l->to.sin_addr.s_addr = htonl(o->to_addr);
	l->fd = socket(AF_INET, SOCK_DGRAM, 0);
	if (l->fd >= 0)
		fl = fcntl(l->fd, F_GETFL);
	/* non-blocking, as the feed's: a send that would block is a failed send, and the loop goes on */
	if (l->fd < 0 || fl < 0 || fcntl(l->fd, F_SETFL, fl | O_NONBLOCK) != 0) {
		fprintf(stderr, "qnx-cluster-guest: the link socket cannot be opened\n");
		if (l->fd >= 0)
			close(l->fd);
		l->fd = -1;
		return -1;
	}
	return 0;
}

/* The feed socket, non-blocking and bound: its descriptor, or -1 after one line on stderr. */
static int open_feed(const cl_guest_platform *p, const guest_opts *o)
{
	struct sockaddr_in sa;
	int fd, fl = -1;

	fd = socket(AF_INET, SOCK_DGRAM, 0);
	memset(&sa, 0, sizeof sa);
	sa.sin_family = AF_INET;
	sa.sin_port = htons(p->feed_port);
	sa.sin_addr.s_addr = htonl(o->feed_bind ? o->feed_bind_addr : p->feed_addr);
	if (fd >= 0)
		fl = fcntl(fd, F_GETFL);
	if (fd < 0 || fl < 0 || fcntl(fd, F_SETFL, fl | O_NONBLOCK) != 0 ||
	    bind(fd, (const struct sockaddr *)&sa, sizeof sa) != 0) {
		fprintf(stderr, "qnx-cluster-guest: the feed socket cannot be opened\n");
		if (fd >= 0)
			close(fd);
		return -1;
	}
	return fd;
}

/* One publish of st with mono_ms, on the link's form. */
static void publish(guest_link *l, const cl_state *st, uint64_t ms)
{
	unsigned char buf[CL_LINK_BYTES];
	cl_link_rec rec;

	if (!l->udp) {
		cl_link_shm_publish(l->region, st, ms);
		l->published++;
		return;
	}
	rec.state = *st;
	rec.seq = ++l->seq;
	rec.mono_ms = ms;
	cl_link_encode(buf, &rec);
	if (sendto(l->fd, buf, CL_LINK_BYTES, 0, (const struct sockaddr *)&l->to, sizeof l->to) ==
	    (ssize_t)CL_LINK_BYTES)
		l->published++;
}

static void print_counts(const guest_link *l, const cl_step *ctx)
{
	int i;

	printf("qnx-cluster-guest: published %llu accepted %llu restarts %llu dropped",
	       (unsigned long long)l->published, (unsigned long long)ctx->accepted, (unsigned long long)ctx->restarts);
	for (i = 1; i < CL_STEP_DROPS; i++)
		printf(" %s %llu", drop_name[i], (unsigned long long)ctx->drops[i]);
	printf("\n");
	fflush(stdout);
}

/* The next publish's time after one made at now. */
static uint64_t next_after(uint64_t next, uint64_t now, int period_ms)
{
	next += (uint64_t)period_ms;
	return next <= now ? now + (uint64_t)period_ms : next;
}

/* How long poll() may wait at now for the next publish, in ms. */
static int wait_for(uint64_t next, uint64_t now)
{
	return next > now ? (int)(next - now) : 0;
}

int cl_guest_drain(int fd, cl_step *ctx, unsigned char *buf, size_t size, uint64_t start_ms,
		   const volatile sig_atomic_t *stop, uint32_t peer, uint64_t *foreign)
{
	int n = 0;

	while (n < CL_GUEST_DRAIN_MAX && !*stop) {
		struct sockaddr_in from;
		socklen_t len = sizeof from;
		uint64_t now;
		ssize_t r = peer ? recvfrom(fd, buf, size, 0, (struct sockaddr *)&from, &len) : recv(fd, buf, size, 0);

		if (r < 0)
			return errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR ? n : -1;
		if (mono_ms(&now) != 0)
			return -1;
		n++;
		if (peer && (len < (socklen_t)sizeof from || from.sin_family != AF_INET ||
			     from.sin_addr.s_addr != htonl(peer))) {
			(*foreign)++;	/* not the feeder's address: dropped before the step sees it */
			continue;
		}
		(void)cl_feed_step(ctx, now - start_ms, buf, (size_t)r);
	}
	return n;
}

static int run(const cl_guest_platform *p, const guest_opts *o)
{
	static unsigned char buf[GUEST_RECV_BYTES];
	guest_link link;
	struct pollfd pfd;
	cl_step ctx;
	cl_state self;
	uint64_t start, now, next = 0, foreign = 0;
	int fd = -1, rc = 0;

	if (open_link(p, o, &link) != 0)
		return 1;
	if (!o->selftest && (fd = open_feed(p, o)) < 0) {
		if (link.fd >= 0)
			close(link.fd);
		return 1;
	}
	if (mono_ms(&start) != 0) {
		fprintf(stderr, "qnx-cluster-guest: the clock cannot be read\n");
		if (fd >= 0)
			close(fd);
		if (link.fd >= 0)
			close(link.fd);
		return 1;
	}
	cl_step_init(&ctx);
	memset(&self, 0, sizeof self);
	if (o->selftest)
		selftest_state(&self);
	printf("qnx-cluster-guest: ready\n");
	fflush(stdout);
	pfd.fd = fd;
	pfd.events = POLLIN;
	while (!stop_flag) {
		int n = fd >= 0 ? cl_guest_drain(fd, &ctx, buf, sizeof buf, start, &stop_flag, o->feed_peer_addr,
						 &foreign) : 0;

		if (n < 0 || mono_ms(&now) != 0) {
			fprintf(stderr, "qnx-cluster-guest: the socket or the clock failed\n");
			rc = 1;
			break;
		}
		now -= start;
		if (now >= next) {
			if (!o->selftest)
				cl_tick(&ctx, now);
			publish(&link, o->selftest ? &self : &ctx.state, now + start);
			next = next_after(next, now, p->period_ms);
			continue;
		}
		/* datagrams left by a full pass are read at once; otherwise a datagram, the next publish or a signal */
		if (poll(fd >= 0 ? &pfd : NULL, fd >= 0 ? 1u : 0u,
			 n == CL_GUEST_DRAIN_MAX ? 0 : wait_for(next, now)) < 0 && errno != EINTR) {
			fprintf(stderr, "qnx-cluster-guest: poll failed\n");
			rc = 1;
			break;
		}
	}
	if (fd >= 0)
		close(fd);
	if (link.fd >= 0)
		close(link.fd);
	print_counts(&link, &ctx);
	if (o->feed_peer) {
		printf("qnx-cluster-guest: foreign feed %llu\n", (unsigned long long)foreign);
		fflush(stdout);
	}
	return rc;
}

int cl_guest_main(int argc, char **argv, const cl_guest_platform *platform)
{
	guest_opts o;
	int r = parse(argc, argv, &o);

	if (r != 0)
		return r;
	if (platform->period_ms < 1 || platform->period_ms > GUEST_PERIOD_LIMIT_MS) {
		fprintf(stderr, "qnx-cluster-guest: the frame period is not 1..60000 ms\n");
		return 1;
	}
	if (set_signals() != 0) {
		fprintf(stderr, "qnx-cluster-guest: the signal handlers cannot be set\n");
		return 1;
	}
	return run(platform, &o);
}
