/*
 * cl_gw.cpp -- cl-gw, the gateway between the boards' UDP feed and the LoLa feed inside a board (sdv/score; the
 * project's local design notes, not in this tree).
 *
 *   cl-gw in  --config FILE --instance SPEC --bind ADDR [--port 7190] [--peer ADDR]
 *   cl-gw in  --config FILE --instance SPEC --ends FILE [--port 7190]
 *   cl-gw out --config FILE --instance SPEC --bind ADDR --to ADDR [--to ADDR]... [--port 7190]
 *
 * `in` receives the feed's datagrams on ADDR and publishes each as it came; `out` takes what a provider on this host
 * publishes and sends each as it came. Neither judges, repeats, invents or renumbers one.
 *
 * ADDR is an IPv4 literal in loopback (127.0.0.0/8) or RFC 1918, as feed.py takes it; `in` also binds 0.0.0.0. No name
 * is resolved. `out` binds, then connects: a send the receiver refuses is counted and it goes on. In `out`, --port is the
 * receiver's. --peer names the one sender `in` takes: a datagram from another address is counted as foreign and dropped,
 * and --bind is then one address, not the any address. Without --peer it takes every sender's. The address is the
 * datagram's own word: a host that forges it passes. --ends takes both, --bind's and --peer's, from a file the host wrote
 * (cl_ends.h); one that does not give the two is a refused argument. No line of cl-gw's own ("cl-gw: ...") holds an argument's
 * value; S-CORE's log lines, on the same two streams, name the configuration file when it cannot be parsed.
 *
 * MORE THAN ONE RECEIVER. `out` takes --to up to GW_PEERS times, each address once, and sends each datagram to all of them,
 * to each from a socket of its own and without waiting: one that is absent, refuses or cannot be reached delays and stops no
 * other. With several, a socket that cannot be opened is tried again at a datagram, each GW_BIND_WAIT_MS at most, and only a
 * start that opens none ends the gateway; with one, that start ends it.
 *
 * AN ADDRESS THAT IS NOT THERE YET (EADDRNOTAVAIL: a link that comes up late) ends neither mode; it is one line. `in` waits for
 * --bind, tries each GW_BIND_WAIT_MS, and ends at once on a stop. `out` runs on, so that its supervisor sees it ready, and opens
 * its sockets as above. What comes from its provider meanwhile is counted as failed.
 *
 * THE LATE RULE (cl_late.h). `in` stamps each datagram at its receipt; `out` takes with the clock read at each take, and
 * cl_score_take drops what is late by then.
 * THE GAP RULE (cl_late.h). The socket keeps datagrams while the process is paused, and they would get a fresh stamp. So
 * `in` reads its clock at every turn, and after every receive before it stamps, and when the last reading is over the
 * bound ago, it publishes none of what the socket held, the datagram just received included: it drops until the socket is empty,
 * or as many as the socket can have held (`waiting`). So a sender that never pauses does not keep it from publishing again.
 * What remains: a process paused between its last clock read and its send can still send that one datagram on resume.
 *
 * It prints "cl-gw: ready" once it runs, and at its end one line of counts:
 *   cl-gw: in received N published N flushed N oversize N failed N        and, with a peer: foreign N
 *   cl-gw: out taken N sent N refused N failed N late N bad N errors N        and, per further --to: to2 sent N refused N failed N
 * The first three after `taken` are the first --to's. `errors` are the takes that failed (cl_score.h); the first is a line too.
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

#include "cl_ends.h"
#include "cl_late.h"
#include "cl_score.h"

/* Design values. */
#define GW_PORT 7190		/* the feed's port (cl_feed.h's CL_FEED_PORT) */
#define GW_IN_WAIT_MS 50	/* `in` waits at most this long for a datagram, half the gap bound */
#define GW_OUT_WAIT_MS 10	/* `out` looks for new samples this often */
#define GW_PEERS 4		/* the most receivers of `out`, feed.py's PEERS_MAX */
#define GW_BIND_WAIT_MS 500	/* a socket that cannot be opened is tried again this often */
#define GW_RECV_BYTES 65536	/* more than any UDP payload, so a datagram's length is its own */

namespace
{
#define GW_NO_START "--config: S-CORE cannot start on it"
#define GW_NOT_YET "cl-gw: --bind: the address is not there yet: waiting for it\n"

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
	return refuse("usage: cl-gw in --config FILE --instance SPEC --bind ADDR [--port PORT] [--peer ADDR]\n"
		      "       cl-gw in --config FILE --instance SPEC --ends FILE [--port PORT]\n"
		      "       cl-gw out --config FILE --instance SPEC --bind ADDR --to ADDR [--to ADDR]... [--port PORT]");
}

/* Why the offer or the reader was refused, by cl_score.h's errno. */
const char *why_refused(int err)
{
	switch (err) {
	case ENOENT:
		return "--instance: not in the configuration";
	case EACCES:
		return "--instance: refused: files of another user are there (README)";
	case ENOSPC:
		return "--instance: shared memory has no room for it";
	case EAGAIN:
		return "--instance: a guard file of S-CORE stands in the way (README)";
	case EINTR:
		return "--instance: a signal interrupted the start";
	default:
		return "--instance: S-CORE refuses the offer: already offered?";
	}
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
	struct in_addr bind_addr, peer;		/* peer: 0.0.0.0 when none is named */
	struct in_addr to[GW_PEERS];
	int to_n;
	std::uint16_t port;
};

/* 0 and *o filled, or 2 with the refusal printed. */
int parse(int argc, char **argv, struct options *o)
{
	static const char *const names[] = { "--config", "--instance", "--bind", "--port", "--to", "--peer", "--ends" };
	const char *value[7] = { nullptr, nullptr, nullptr, nullptr, nullptr, nullptr, nullptr };
	const char *to[GW_PEERS];
	struct cl_ends ends;
	int i, j;

	if (argc < 2)
		return usage();
	o->in = std::strcmp(argv[1], "in") == 0;
	if (!o->in && std::strcmp(argv[1], "out") != 0)
		return usage();
	for (i = 2; i < argc; i += 2) {
		int k = 0;

		while (k < 7 && std::strcmp(argv[i], names[k]) != 0)
			k++;
		if (k == 7 || (o->in ? k == 4 : k >= 5))
			return usage();
		if (i + 1 >= argc || (value[k] && k != 4)) {
			std::fprintf(stderr, "cl-gw: %s %s\n", names[k], i + 1 < argc ? "is given twice" : "needs a value");
			return 2;
		}
		value[k] = argv[i + 1];
		if (k == 4) {
			if (o->to_n == GW_PEERS)
				return refuse("--to is given too often");
			to[o->to_n++] = value[k];
		}
	}
	if (value[6]) {
		if (value[2] || value[5])
			return refuse("--ends takes the place of --bind and --peer");
		if (cl_ends_read(value[6], &ends) != 0 || !parse_host(ends.host, false, &o->bind_addr) ||
		    !parse_host(ends.peer, false, &o->peer))
			return refuse("--ends: " CL_ENDS_REFUSED);
		value[2] = ends.host;
		value[5] = ends.peer;
	}
	if (!value[0] || !value[1] || !value[2] || (!o->in && !value[4]))
		return usage();
	o->config = value[0];
	o->instance = value[1];
	if (!parse_host(value[2], o->in, &o->bind_addr))
		return refuse(o->in ? "--bind: not an IPv4 literal in loopback or RFC 1918, or the any address"
				    : "--bind: not an IPv4 literal in loopback or RFC 1918");
	for (i = 0; i < o->to_n; i++) {
		if (!parse_host(to[i], false, &o->to[i]))
			return refuse("--to: not an IPv4 literal in loopback or RFC 1918");
		for (j = 0; j < i; j++)
			if (o->to[j].s_addr == o->to[i].s_addr)
				return refuse("--to names one address twice");
	}
	o->peer.s_addr = 0;
	if (value[5] && !parse_host(value[5], false, &o->peer))
		return refuse("--peer: not an IPv4 literal in loopback or RFC 1918");
	if (value[5] && o->bind_addr.s_addr == 0)
		return refuse("--bind: the any address, and --peer is given");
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

/* A socket of the mode's: `in` bound to its port, `out` bound to any and connected to `to`. -1 and errno when it cannot be had. */
int open_socket(const struct options &o, const struct in_addr &to)
{
	const struct sockaddr_in here = address(o.bind_addr, o.in ? o.port : static_cast<std::uint16_t>(0));
	const struct sockaddr_in there = address(to, o.port);
	int fd = socket(AF_INET, SOCK_DGRAM, 0);

	if (fd < 0)
		return -1;
	if (bind(fd, reinterpret_cast<const struct sockaddr *>(&here), sizeof here) != 0 ||
	    (!o.in && connect(fd, reinterpret_cast<const struct sockaddr *>(&there), sizeof there) != 0)) {
		const int why = errno;

		close(fd);
		errno = why;
		return -1;
	}
	return fd;
}

/*
 * The socket of `in`, waited for while its address is not there: -1 when it cannot be had, or on a stop (stop_flag). *start is
 * the clock before the bind that succeeds: what queues while S-CORE starts is judged by the gap rule. The stop signals are
 * held but for the wait itself, so that none falls between a look at stop_flag and the wait. One that came before they were
 * held is in stop_flag.
 */
int bind_in(const struct options &o, std::uint64_t *start)
{
	const struct timespec pause = { GW_BIND_WAIT_MS / 1000, GW_BIND_WAIT_MS % 1000 * 1000000L };
	sigset_t stops, before;
	bool said = false;
	int fd = -1;

	sigemptyset(&stops);
	sigaddset(&stops, SIGTERM);
	sigaddset(&stops, SIGINT);
	if (sigprocmask(SIG_BLOCK, &stops, &before) != 0)
		return -1;
	while (!stop_flag) {
		*start = mono_ns();
		fd = open_socket(o, o.bind_addr);
		if (fd >= 0 || errno != EADDRNOTAVAIL)
			break;
		if (!said)
			std::fprintf(stderr, GW_NOT_YET);
		said = true;
		if (sigtimedwait(&stops, nullptr, &pause) > 0)
			stop_flag = 1;
	}
	(void)sigprocmask(SIG_SETMASK, &before, nullptr);
	return fd;
}

void ready()
{
	std::printf("cl-gw: ready\n");
	std::fflush(stdout);
}

struct in_counts {
	unsigned long long received, published, flushed, oversize, failed, foreign;
};

/* One datagram waiting on fd: its length and its sender's address, or -1 when there is none. */
ssize_t receive(int fd, unsigned char *buf, struct in_addr *from)
{
	struct sockaddr_in sa = {};
	socklen_t sa_len = sizeof sa;
	const ssize_t len = recvfrom(fd, buf, GW_RECV_BYTES, MSG_DONTWAIT, reinterpret_cast<struct sockaddr *>(&sa), &sa_len);

	*from = sa.sin_addr;
	return len;
}

/* No more datagrams than this wait on fd. A system counts each against the receive buffer with its sender's address at the least,
 * also one of no bytes (Linux with several hundred bytes). A buffer nobody can tell is one without a bound. */
unsigned long waiting(int fd)
{
	int bytes = 0;
	socklen_t len = sizeof bytes;

	if (getsockopt(fd, SOL_SOCKET, SO_RCVBUF, &bytes, &len) != 0 || bytes <= 0)
		return ~0ul;
	return static_cast<unsigned long>(bytes) / sizeof(struct sockaddr_in) + 1;
}

/*
 * One turn: what waits on fd is published, unless the process was paused since *last, the clock's last reading. After a
 * reading that finds a gap, `old` datagrams more may have waited through it, the one just received among them: they are counted
 * and dropped. The socket hands them out in their order, so what follows them came after the pause. A pause during the dropping
 * begins it anew.
 */
void turn_in(int fd, const struct in_addr &peer, cl_score_tx *tx, unsigned char *buf, std::uint64_t *last, struct in_counts *n)
{
	struct in_addr from;
	std::uint64_t now = mono_ns();
	unsigned long old = cl_gap(*last, now) ? waiting(fd) : 0;
	ssize_t len;

	*last = now;
	while (!stop_flag && (len = receive(fd, buf, &from)) >= 0) {
		n->received++;
		now = mono_ns();
		if (cl_gap(*last, now))
			old = waiting(fd) + 1;
		*last = now;
		if (old != 0) {
			old--;
			n->flushed++;
		} else if (peer.s_addr != 0 && from.s_addr != peer.s_addr)
			n->foreign++;
		else if (len > CL_SCORE_BYTES)
			n->oversize++;
		else if (cl_score_send(tx, buf, static_cast<std::size_t>(len), now) != 0)
			n->failed++;
		else
			n->published++;
	}
}

int run_in(int fd, const struct in_addr &peer, cl_score_tx *tx, std::uint64_t last)
{
	static unsigned char buf[GW_RECV_BYTES];
	struct in_counts n = { 0, 0, 0, 0, 0, 0 };
	struct pollfd pfd;
	int rc = 0;

	pfd.fd = fd;
	pfd.events = POLLIN;
	while (!stop_flag) {
		if (poll(&pfd, 1, GW_IN_WAIT_MS) < 0 && errno != EINTR) {
			rc = cannot("poll failed");
			break;
		}
		turn_in(fd, peer, tx, buf, &last, &n);
	}
	std::printf("cl-gw: in received %llu published %llu flushed %llu oversize %llu failed %llu", n.received,
		    n.published, n.flushed, n.oversize, n.failed);
	if (peer.s_addr != 0)
		std::printf(" foreign %llu", n.foreign);
	std::printf("\n");
	std::fflush(stdout);
	return rc;
}

/* One receiver of `out`: its own socket, -1 while it cannot be opened, when it was tried last, and its own counts. */
struct receiver {
	int fd;
	std::uint64_t tried_ns;
	unsigned long long sent, refused, failed;
};

/* One datagram to one receiver. Nothing here waits, and nothing of it reaches another receiver. */
void deliver(const struct options &o, int k, struct receiver *r, const unsigned char *buf, std::size_t len)
{
	if (r->fd < 0) {
		const std::uint64_t now = mono_ns();

		if (now - r->tried_ns >= GW_BIND_WAIT_MS * 1000000ull) {
			r->tried_ns = now;
			r->fd = open_socket(o, o.to[k]);
		}
	}
	if (r->fd < 0)
		r->failed++;
	else if (send(r->fd, buf, len, MSG_DONTWAIT) >= 0)
		r->sent++;
	else if (errno == ECONNREFUSED)
		r->refused++;
	else
		r->failed++;
}

int run_out(const struct options &o, struct receiver *to, cl_score_rx *rx)
{
	unsigned char buf[CL_SCORE_BYTES];
	unsigned long long taken = 0, errors = 0;
	std::uint64_t late = 0, bad = 0;
	std::size_t len = 0;
	int k, r = 0;

	while (!stop_flag) {
		while (!stop_flag && (r = cl_score_take(rx, mono_ns(), buf, sizeof buf, &len)) == 1) {
			taken++;
			for (k = 0; k < o.to_n; k++)
				deliver(o, k, &to[k], buf, len);
		}
		if (r < 0 && errors++ == 0)
			std::fprintf(stderr, "cl-gw: a take failed: counted as an error, and tried again\n");
		r = 0;
		(void)poll(nullptr, 0, GW_OUT_WAIT_MS);
	}
	cl_score_rx_counts(rx, &late, &bad);
	std::printf("cl-gw: out taken %llu sent %llu refused %llu failed %llu late %llu bad %llu errors %llu", taken, to[0].sent,
		    to[0].refused, to[0].failed, static_cast<unsigned long long>(late), static_cast<unsigned long long>(bad), errors);
	for (k = 1; k < o.to_n; k++)
		std::printf(" to%d sent %llu refused %llu failed %llu", k + 1, to[k].sent, to[k].refused, to[k].failed);
	std::printf("\n");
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
	struct receiver to[GW_PEERS] = {};
	std::uint64_t start = 0;
	bool later = false;
	int fd = -1, k, rc;

	rc = parse(argc, argv, &o);
	if (rc != 0)
		return rc;
	std::memset(&act, 0, sizeof act);
	act.sa_handler = on_stop;
	sigemptyset(&act.sa_mask);
	if (sigaction(SIGTERM, &act, nullptr) != 0 || sigaction(SIGINT, &act, nullptr) != 0)
		return cannot("the signal handlers cannot be set");
	if (o.in)
		fd = bind_in(o, &start);
	for (k = 0; k < o.to_n; k++) {
		to[k].tried_ns = mono_ns();
		to[k].fd = open_socket(o, o.to[k]);
		if (to[k].fd >= 0)
			fd = to[k].fd;
		else if (errno == EADDRNOTAVAIL)
			later = true;
	}
	if (stop_flag)
		return 0;
	if (fd < 0 && later)
		std::fprintf(stderr, GW_NOT_YET);
	else if (fd < 0)
		return cannot("the socket cannot be opened");
	act.sa_handler = on_abort;
	if (sigaction(SIGABRT, &act, nullptr) != 0 || cl_score_init(o.config) != 0)
		return cannot(errno == EDOM ? "--config: its numbers of the service are not this program's (README)" : GW_NO_START);
	act.sa_handler = SIG_DFL;
	(void)sigaction(SIGABRT, &act, nullptr);
	if (o.in)
		tx = cl_score_tx_open(o.instance);
	else
		rx = cl_score_rx_open(o.instance);
	if (!tx && !rx) {
		const int why = errno;

		return stop_flag ? 0 : cannot(why_refused(o.in ? why : ENOENT));
	}
	ready();
	rc = o.in ? run_in(fd, o.peer, tx, start) : run_out(o, to, rx);
	cl_score_tx_close(tx);
	cl_score_rx_close(rx);
	return rc;
}
