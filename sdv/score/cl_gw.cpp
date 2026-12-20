/*
 * cl_gw.cpp -- cl-gw, the gateway between the boards' UDP feed and the LoLa feed inside a board (sdv/score; the
 * project's local design notes, not in this tree).
 *
 *   cl-gw in  --config FILE --instance SPEC --bind ADDR [--port 7190]
 *   cl-gw out --config FILE --instance SPEC --bind ADDR --to ADDR [--port 7190]
 *
 * `in` receives the feed's datagrams on ADDR and publishes each as it came; `out` takes what a provider on this host
 * publishes and sends each as it came. Neither judges, repeats, invents or renumbers one.
 *
 * ADDR is an IPv4 literal in loopback (127.0.0.0/8) or RFC 1918, as feed.py takes it; `in` also binds 0.0.0.0. No name
 * is resolved. `out` binds, then connects: a send the receiver refuses is counted and it goes on. In `out`, --port is the
 * receiver's. No line of cl-gw's own ("cl-gw: ...") holds an argument's value; S-CORE's log lines, on the same two
 * streams, name the configuration file when it cannot be parsed.
 *
 * THE LATE RULE (cl_late.h). `in` stamps each datagram at its receipt; `out` takes with the clock read at each take, and
 * cl_score_take drops what is late by then.
 * THE GAP RULE (cl_late.h). The socket keeps datagrams while the process is paused, and they would get a fresh stamp. So
 * `in` reads its clock at every turn, and after every receive before it stamps, and when the last reading is over the
 * bound ago, it empties the socket and publishes none of what it held, the datagram just received included.
 * What remains: a process paused between its last clock read and its send can still send that one datagram on resume.
 *
 * It prints "cl-gw: ready" once it runs, and at its end one line of counts:
 *   cl-gw: in received N published N flushed N oversize N failed N
 *   cl-gw: out taken N sent N refused N failed N late N bad N
 * Exit 0 on SIGTERM or SIGINT, 2 for a refused argument, 1 when the socket or S-CORE cannot start or poll fails. S-CORE
 * raises SIGABRT on a configuration it cannot use: during its start, and only then, that is exit 1 as well.
 *
 * POSIX sockets and cl_score.h only; nothing of S-CORE is included here.
 */
#include <arpa/inet.h>
#include <netinet/in.h>
#include <poll.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>

#include <cerrno>
#include <csignal>
#include <cstdint>
#include <cstdio>
#include <cstring>

#include "cl_late.h"
#include "cl_score.h"

/* Design values. */
#define GW_PORT 7190		/* the feed's port (cl_feed.h's CL_FEED_PORT) */
#define GW_IN_WAIT_MS 50	/* `in` waits at most this long for a datagram, half the gap bound */
#define GW_OUT_WAIT_MS 10	/* `out` looks for new samples this often */
#define GW_RECV_BYTES 65536	/* more than any UDP payload, so a datagram's length is its own */

namespace
{
#define GW_NO_START "--config: S-CORE cannot start on it"

volatile std::sig_atomic_t stop_flag = 0;

void on_stop(int)
{
	stop_flag = 1;
}

/* SIGABRT while S-CORE starts: cannot(GW_NO_START), with calls a signal handler may make. */
void on_abort(int)
{
	static const char line[] = "cl-gw: " GW_NO_START "\n";
	const ssize_t written = write(STDERR_FILENO, line, sizeof line - 1);

	(void)written;
	_exit(1);
}

int refuse(const char *what)
{
	std::fprintf(stderr, "cl-gw: %s\n", what);
	return 2;
}

int cannot(const char *what)
{
	std::fprintf(stderr, "cl-gw: %s\n", what);
	return 1;
}

int usage()
{
	return refuse("usage: cl-gw in --config FILE --instance SPEC --bind ADDR [--port PORT]\n"
		      "       cl-gw out --config FILE --instance SPEC --bind ADDR --to ADDR [--port PORT]");
}

std::uint64_t mono_ns()
{
	struct timespec ts;

	if (clock_gettime(CLOCK_MONOTONIC, &ts) != 0)
		return 0;
	return static_cast<std::uint64_t>(ts.tv_sec) * 1000000000u + static_cast<std::uint64_t>(ts.tv_nsec);
}

/* A decimal port, digits only, in 1..65535; 0 when it is not. */
std::uint16_t parse_port(const char *s)
{
	unsigned v = 0;
	int n = 0;

	for (; *s; s++, n++) {
		if (*s < '0' || *s > '9' || n == 5)
			return 0;
		v = v * 10u + static_cast<unsigned>(*s - '0');
	}
	return v <= 65535u ? static_cast<std::uint16_t>(v) : static_cast<std::uint16_t>(0);
}

/* feed.py's host rule: an IPv4 literal in loopback or RFC 1918; any is 0.0.0.0 taken as well. */
bool parse_host(const char *s, bool any, struct in_addr *addr)
{
	std::uint32_t a;

	if (inet_pton(AF_INET, s, addr) != 1)
		return false;
	a = ntohl(addr->s_addr);
	return (a >> 24) == 127u || (a >> 24) == 10u || (a >> 20) == 0xAC1u || (a >> 16) == 0xC0A8u || (any && a == 0u);
}

struct options {
	bool in;
	const char *config, *instance;
	struct in_addr bind_addr, to_addr;
	std::uint16_t port;
};

/* 0 and *o filled, or 2 with the refusal printed. */
int parse(int argc, char **argv, struct options *o)
{
	static const char *const names[] = { "--config", "--instance", "--bind", "--port", "--to" };
	const char *value[5] = { nullptr, nullptr, nullptr, nullptr, nullptr };
	int i;

	if (argc < 2)
		return usage();
	o->in = std::strcmp(argv[1], "in") == 0;
	if (!o->in && std::strcmp(argv[1], "out") != 0)
		return usage();
	for (i = 2; i < argc; i += 2) {
		int k = 0;

		while (k < 5 && std::strcmp(argv[i], names[k]) != 0)
			k++;
		if (k == 5 || (o->in && k == 4))
			return usage();
		if (i + 1 >= argc || value[k]) {
			std::fprintf(stderr, "cl-gw: %s %s\n", names[k], value[k] ? "is given twice" : "needs a value");
			return 2;
		}
		value[k] = argv[i + 1];
	}
	if (!value[0] || !value[1] || !value[2] || (!o->in && !value[4]))
		return usage();
	o->config = value[0];
	o->instance = value[1];
	if (!parse_host(value[2], o->in, &o->bind_addr))
		return refuse(o->in ? "--bind: not an IPv4 literal in loopback or RFC 1918, or the any address"
				    : "--bind: not an IPv4 literal in loopback or RFC 1918");
	if (!o->in && !parse_host(value[4], false, &o->to_addr))
		return refuse("--to: not an IPv4 literal in loopback or RFC 1918");
	o->port = value[3] ? parse_port(value[3]) : static_cast<std::uint16_t>(GW_PORT);
	if (o->port == 0)
		return refuse("--port: not a port in 1..65535");
	return 0;
}

struct sockaddr_in address(const struct in_addr &host, std::uint16_t port)
{
	struct sockaddr_in sa;

	std::memset(&sa, 0, sizeof sa);
	sa.sin_family = AF_INET;
	sa.sin_port = htons(port);
	sa.sin_addr = host;
	return sa;
}

/* The mode's socket: `in` bound to its port, `out` bound to any and connected. -1 when it cannot be had. */
int open_socket(const struct options &o)
{
	const struct sockaddr_in here = address(o.bind_addr, o.in ? o.port : static_cast<std::uint16_t>(0));
	const struct sockaddr_in there = address(o.to_addr, o.port);
	int fd = socket(AF_INET, SOCK_DGRAM, 0);

	if (fd < 0)
		return -1;
	if (bind(fd, reinterpret_cast<const struct sockaddr *>(&here), sizeof here) != 0 ||
	    (!o.in && connect(fd, reinterpret_cast<const struct sockaddr *>(&there), sizeof there) != 0)) {
		close(fd);
		return -1;
	}
	return fd;
}

void ready()
{
	std::printf("cl-gw: ready\n");
	std::fflush(stdout);
}

struct in_counts {
	unsigned long long received, published, flushed, oversize, failed;
};

/* One datagram waiting on fd: its length, or -1 when there is none. */
ssize_t receive(int fd, unsigned char *buf)
{
	return recv(fd, buf, GW_RECV_BYTES, MSG_DONTWAIT);
}

/* The gap rule's emptying: every datagram waiting is counted and dropped. */
void flush(int fd, unsigned char *buf, struct in_counts *n)
{
	while (!stop_flag && receive(fd, buf) >= 0) {
		n->received++;
		n->flushed++;
	}
}

/*
 * One turn: what waits on fd is published, unless the process was paused since *last, the clock's last reading. The
 * reading that finds a gap becomes the last one before the socket is emptied, so a pause during the emptying is found
 * on the next turn.
 */
void turn_in(int fd, cl_score_tx *tx, unsigned char *buf, std::uint64_t *last, struct in_counts *n)
{
	std::uint64_t now = mono_ns();
	ssize_t len;

	if (cl_gap(*last, now)) {
		*last = now;
		flush(fd, buf, n);
		return;
	}
	*last = now;
	while (!stop_flag && (len = receive(fd, buf)) >= 0) {
		n->received++;
		now = mono_ns();
		if (cl_gap(*last, now)) {
			*last = now;
			n->flushed++;
			flush(fd, buf, n);
			return;
		}
		*last = now;
		if (len > CL_SCORE_BYTES)
			n->oversize++;
		else if (cl_score_send(tx, buf, static_cast<std::size_t>(len), now) != 0)
			n->failed++;
		else
			n->published++;
	}
}

int run_in(int fd, cl_score_tx *tx, std::uint64_t last)
{
	static unsigned char buf[GW_RECV_BYTES];
	struct in_counts n = { 0, 0, 0, 0, 0 };
	struct pollfd pfd;
	int rc = 0;

	pfd.fd = fd;
	pfd.events = POLLIN;
	while (!stop_flag) {
		if (poll(&pfd, 1, GW_IN_WAIT_MS) < 0 && errno != EINTR) {
			rc = cannot("poll failed");
			break;
		}
		turn_in(fd, tx, buf, &last, &n);
	}
	std::printf("cl-gw: in received %llu published %llu flushed %llu oversize %llu failed %llu\n", n.received,
		    n.published, n.flushed, n.oversize, n.failed);
	std::fflush(stdout);
	return rc;
}

int run_out(int fd, cl_score_rx *rx)
{
	unsigned char buf[CL_SCORE_BYTES];
	unsigned long long taken = 0, sent = 0, refused = 0, failed = 0;
	std::uint64_t late = 0, bad = 0;
	std::size_t len = 0;

	while (!stop_flag) {
		while (!stop_flag && cl_score_take(rx, mono_ns(), buf, sizeof buf, &len) == 1) {
			taken++;
			if (send(fd, buf, len, MSG_DONTWAIT) >= 0)
				sent++;
			else if (errno == ECONNREFUSED)
				refused++;
			else
				failed++;
		}
		(void)poll(nullptr, 0, GW_OUT_WAIT_MS);
	}
	cl_score_rx_counts(rx, &late, &bad);
	std::printf("cl-gw: out taken %llu sent %llu refused %llu failed %llu late %llu bad %llu\n", taken, sent, refused,
		    failed, static_cast<unsigned long long>(late), static_cast<unsigned long long>(bad));
	std::fflush(stdout);
	return 0;
}
}  // namespace

int main(int argc, char **argv)
{
	struct options o = {};
	struct sigaction act;
	cl_score_tx *tx = nullptr;
	cl_score_rx *rx = nullptr;
	std::uint64_t start;
	int fd, rc;

	rc = parse(argc, argv, &o);
	if (rc != 0)
		return rc;
	std::memset(&act, 0, sizeof act);
	act.sa_handler = on_stop;
	sigemptyset(&act.sa_mask);
	if (sigaction(SIGTERM, &act, nullptr) != 0 || sigaction(SIGINT, &act, nullptr) != 0)
		return cannot("the signal handlers cannot be set");
	start = mono_ns();	/* before the bind: what queues while S-CORE starts is judged by the gap rule */
	fd = open_socket(o);
	if (fd < 0)
		return cannot("the socket cannot be opened");
	act.sa_handler = on_abort;
	if (sigaction(SIGABRT, &act, nullptr) != 0 || cl_score_init(o.config) != 0) {
		close(fd);
		return cannot(GW_NO_START);
	}
	act.sa_handler = SIG_DFL;
	(void)sigaction(SIGABRT, &act, nullptr);
	if (o.in)
		tx = cl_score_tx_open(o.instance);
	else
		rx = cl_score_rx_open(o.instance);
	if (!tx && !rx) {
		close(fd);
		return cannot("--instance: not in the configuration, or already offered");
	}
	ready();
	rc = o.in ? run_in(fd, tx, start) : run_out(fd, rx);
	cl_score_tx_close(tx);
	cl_score_rx_close(rx);
	close(fd);
	return rc;
}
