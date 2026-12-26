/*
 * cl_guest.h -- qnx-cluster-guest's portable half: the QNX guest's loop of the cluster link (sdv/cluster).
 *
 * In a QNX guest, beside the safety monitor and without touching it, this program owns the cluster's logic: it takes
 * the feed (cl_feed.h), runs the feed step (cl_step.h: the drop rules, the order rule, each slot's freshness, NO DATA
 * and the needle) and publishes the resulting cl_state as a QCS1 record (cl_link.h) once per frame period. The QNX
 * host reads the record and draws it; the guest draws nothing. qnx_cl_guest.c holds the one part that is QNX's alone,
 * the shared memory factory, and main; this half is C99 and POSIX, so the same code runs on Linux in the tests behind
 * a region of their own. The feed step and the link's record are cl_step.c, cl_feed.c and cl_link.c, taken unchanged.
 *
 *   qnx-cluster-guest [--link shmem|udp] [--to ADDR] [--selftest] [--feed-bind ADDR] [--feed-peer ADDR]
 *
 * THE COMMAND LINE. --link picks the link, shmem by default. --to is the host's address on the UDP form: required with
 * --link udp and refused with shmem; an IPv4 literal in dotted decimal, each of its four parts 0..255 with no leading
 * zero, in loopback (127.0.0.0/8) or RFC 1918 (10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16); no name is resolved. An
 * option given twice or without its value, an unknown option and any other word are refused. A refused command line
 * exits 2, opens nothing and prints no argument's value.
 *
 * THE LINK. shmem: the platform opens the region named CL_GUEST_REGION (CL_GUEST_REGION_PAGES pages on the Pi) and
 * hands back its data, which holds cl_link.h's layout (CL_LINK_SHM_BYTES) at offset 0; each publish is
 * cl_link_shm_publish's, as it is. A region smaller than CL_LINK_SHM_BYTES exits 1. udp: one UDP socket,
 * non-blocking, not bound; each publish is one CL_LINK_BYTES datagram (cl_link_encode) sent to --to at the platform's
 * link port (the host's CL_LINK_PORT on the Pi), its seq from 1 at each start and up by 1 at each publish, sent or not;
 * a send that fails, or would block, is not counted as published and the guest goes on (the host may not be up yet).
 * On both forms the record's mono_ms is CLOCK_MONOTONIC in ms at the publish.
 *
 * THE FEED. One UDP socket, non-blocking, bound to the platform's address and port (on the Pi, every address and port
 * 7190). poll() waits for a datagram or the next publish, at most one period. Each pass reads at most
 * CL_GUEST_DRAIN_MAX datagrams, none once SIGTERM or SIGINT has come, and passes each, with its own length, to
 * cl_feed_step on CLOCK_MONOTONIC in ms less the start, read at its own receive; so a flood starves neither the
 * publishes nor the stop. Each period calls cl_tick and publishes the state at that time, whether a datagram came or
 * not: a feed that falls silent is published as its stale slots and then as NO DATA (CL_STALE_MS), never as its last
 * values.
 *
 * --feed-bind ADDR binds the feed socket to ADDR instead. With --feed-peer ADDR a datagram whose source address is not
 * ADDR is dropped before the step sees it, but counts for the pass's bound, and one line more at the end says how many
 * there were, "qnx-cluster-guest: foreign feed N". It is a filter, not authentication. Without it a datagram from any
 * sender is taken. Both are as --to's address and are refused with --selftest.
 *
 * --selftest (the link's first check on a board): no feed socket is opened. The state published each period is the
 * moving-d golden's (tests/fixtures/cluster/render/manifest-1920x1080.sha256): the state cl_feed_step makes at time 0
 * on a new step from that golden's datagram, its needle at its speed. It is never brought on by cl_tick, so it stays
 * live, and only the seq and mono_ms change from one record to the next.
 *
 * THE LINES. "qnx-cluster-guest: ready" is printed once the link is open and, but under --selftest, the feed socket
 * bound. SIGTERM or SIGINT ends it with exit 0 after one line of counts, the drop names as cluster-sim prints them:
 *   qnx-cluster-guest: published N accepted N restarts N dropped length N magic N ... seq-zero N order N
 * A region that cannot be opened or is too small, a socket that cannot be opened and a clock that cannot be read at
 * the start exit 1 before ready; a clock, a receive or poll() that fails in the loop exits 1 after the counts line. A
 * platform's frame period outside 1..60000 ms exits 1 before anything opens. It prints no value it publishes and no
 * address. Every value is simulated.
 */
#ifndef CL_GUEST_H
#define CL_GUEST_H

#include <signal.h>
#include <stddef.h>
#include <stdint.h>

#include "cl_step.h"

/* Design values. */
#define CL_GUEST_PERIOD_MS 40		/* the frame period: a publish each, and poll()'s longest wait */
#define CL_GUEST_DRAIN_MAX 64		/* datagrams read in one pass at most */
#define CL_GUEST_REGION "cl-qcs1"	/* the shmem form's region, by name */
#define CL_GUEST_REGION_PAGES 1		/* its size on the Pi, in the factory's pages */

/* What the back end hands cl_guest_main. */
typedef struct cl_guest_platform {
	/*
	 * Open the region named name and set *data to its data and *bytes to their size. 0, or -1 after one line on
	 * stderr. Called on the shmem form only, after the command line is taken.
	 */
	int (*open_region)(const char *name, void **data, size_t *bytes);
	uint32_t feed_addr;	/* the feed socket's IPv4 address, in host order */
	uint16_t feed_port;	/* the feed socket's port */
	uint16_t link_port;	/* the UDP form: the port of --to the records are sent to */
	int period_ms;		/* the frame period, 1..60000 (any other exits 1) */
} cl_guest_platform;

/* qnx-cluster-guest's main: the command line, then the loop. Returns the exit status. */
int cl_guest_main(int argc, char **argv, const cl_guest_platform *platform);

/*
 * One pass of the feed's read: up to CL_GUEST_DRAIN_MAX datagrams waiting on fd, which is non-blocking, each passed
 * with its own length to cl_feed_step on CLOCK_MONOTONIC in ms less start_ms, read at its own receive; none once
 * *stop is set. Returns how many were read, or -1 when a receive or the clock fails. buf holds size bytes, more than
 * any datagram. With a peer (an IPv4 address in host order, not 0) one from another source is dropped and counted in
 * *foreign, but read; with 0 no source is looked at.
 */
int cl_guest_drain(int fd, cl_step *ctx, unsigned char *buf, size_t size, uint64_t start_ms,
		   const volatile sig_atomic_t *stop, uint32_t peer, uint64_t *foreign);

#endif /* CL_GUEST_H */
