/*
 * cl_link.h -- the cluster link, portable: the QCS1 state record and the link rules (sdv/cluster).
 *
 * qnx-cluster-guest, a program for a QNX guest (cl_guest.h), runs the feed step (cl_step.h) and publishes its cl_state
 * (cl_state.h, unchanged) once per frame period; the QNX host reads it and draws it. This file is the record and the
 * rules both sides keep; the guest's loop and the host's drawing are not here. Its reference is cllink.py, held to
 * this file by vectors.
 *
 * The record QCS1, CL_LINK_BYTES (72) little-endian bytes, at the CL_LINK_O_* offsets: the magic "QCS1", the version
 * CL_LINK_VERSION, the mode (CL_MODE_*), the present and the fresh bits (b0..b5 = CL_SLOT_*, b6 and b7 zero), the u64
 * seq, the u64 guest's CLOCK_MONOTONIC in ms at publish (for logs, never compared with the host's clock), the i32
 * speed_kmh10, ctl_kmh10, ax_cms2, steer_d10 and needle_kmh10, the i8 gear, the hazard byte, and bytes 46..71 zero.
 * cl_link_encode writes the state it is given as it is; the check refuses.
 *
 *   - The refusal rules, in this order (CL_LINK_BAD_*): a length other than CL_LINK_BYTES; a wrong magic; a wrong
 *     version; a mode other than 0 or 1; b6 or b7 set in the present or the fresh byte; a non-zero byte in 46..71; a
 *     value outside its cl_state.h display range (speed_kmh10 0..CL_SPEED_KMH10_MAX, ctl_kmh10 0..CL_CTL_KMH10_MAX,
 *     ax_cms2 within +-CL_AX_CMS2_ABS_MAX, steer_d10 within +-CL_STEER_D10_ABS_MAX); a needle outside
 *     0..CL_SPEED_KMH10_MAX; a hazard byte other than 0 or 1. The gear has no display range: every int8 is accepted. A
 *     refused record is counted under the first rule it breaks and changes nothing else.
 *   - The stale rule. The host draws the last accepted record's state while less than CL_LINK_STALE_MS has passed since
 *     it was accepted, and the zeroed cl_state (NO DATA, nothing present) from then on and before any: a dead guest
 *     process, a stopped guest or a broken link shows NO DATA, never the last values. Only an accepted record refreshes
 *     it. It is the link hop's own rule, beside the feed step's CL_STALE_MS in the guest.
 *   - The UDP form (to the host's CL_LINK_PORT). A record whose seq is not above the last accepted one's is refused
 *     (CL_LINK_ORDER), unless CL_LINK_RESTART_MS or more passed since the last accepted record, with nothing accepted
 *     between: that is a guest restart, accepted and counted in restarts.
 *   - The shmem form. The region (CL_LINK_SHM_BYTES, 8-byte aligned) holds a uint64_t lock counter at offset 0, in
 *     native byte order (little-endian on the Pi 4 and the PC), and the record at CL_LINK_SHM_RECORD. The guest, its
 *     sole writer, makes the counter odd, writes the record (seq = the even value to come), then makes it even with
 *     release ordering. The host reads the counter (acquire), copies the record, reads the counter again, and takes
 *     the copy only if the two are equal (else CL_LINK_TORN), even (else CL_LINK_BUSY) and different from the last
 *     taken (else CL_LINK_SAME). The first such counter a receiver just set up meets is marked taken and not drawn
 *     (CL_LINK_SAME): only a publish made while the host watches is drawn, so a record left by a guest that died before
 *     the host started is never drawn, at the cost of one publish period at the host's start. A copy taken is then
 *     checked, so a refused record is judged once, and refused (CL_LINK_SEQ) when its seq is not the counter it was
 *     read under: a counter reset or zeroed with the old record left in place. A writer that starts on an odd counter
 *     (one that died mid-write) continues from the next even value; a writer restart that resets the counter is
 *     accepted from its first publish whose counter differs from the last taken (when that is the very value last
 *     taken, from the next publish).
 *
 * Every call takes the caller's now_ms, in ms on any clock that does not go backward (the back ends hand it
 * CLOCK_MONOTONIC), and the caller's region pointer; a call with an earlier now_ms than one before is taken at the
 * latest seen. No socket, shared-memory, clock, signal or Screen call here: those are the back ends'. Plain C99 with
 * the compiler's __atomic builtins (gcc and qcc) for the counter, integers only.
 */
#ifndef CL_LINK_H
#define CL_LINK_H

#include <stddef.h>
#include <stdint.h>

#include "cl_state.h"

/* Design values. */
#define CL_LINK_BYTES 72		/* the record: not the feed's 48, not a monitor frame's 64 */
#define CL_LINK_MAGIC "QCS1"
#define CL_LINK_VERSION 1
#define CL_LINK_PORT 7192		/* the UDP form: the host's port */
#define CL_LINK_STALE_MS 500		/* no new valid record this long: the host draws the zeroed cl_state */
#define CL_LINK_RESTART_MS 1000		/* the UDP form: a gap with nothing accepted after which a lower seq is a restart */
#define CL_LINK_SHM_RECORD 8		/* the shmem form: the record's offset, after the u64 lock counter */
#define CL_LINK_SHM_BYTES (CL_LINK_SHM_RECORD + CL_LINK_BYTES)

/* The record's offsets. */
#define CL_LINK_O_MAGIC 0
#define CL_LINK_O_VERSION 4
#define CL_LINK_O_MODE 5
#define CL_LINK_O_PRESENT 6
#define CL_LINK_O_FRESH 7
#define CL_LINK_O_SEQ 8
#define CL_LINK_O_MONO 16
#define CL_LINK_O_SPEED 24
#define CL_LINK_O_CTL 28
#define CL_LINK_O_AX 32
#define CL_LINK_O_STEER 36
#define CL_LINK_O_NEEDLE 40
#define CL_LINK_O_GEAR 44
#define CL_LINK_O_HAZARD 45
#define CL_LINK_O_RESERVED 46

/* The outcomes: CL_LINK_OK, the refusal rules in the order they are checked, then the link's own. */
#define CL_LINK_OK 0
#define CL_LINK_BAD_LENGTH 1
#define CL_LINK_BAD_MAGIC 2
#define CL_LINK_BAD_VERSION 3
#define CL_LINK_BAD_MODE 4
#define CL_LINK_BAD_BITS 5
#define CL_LINK_BAD_RESERVED 6
#define CL_LINK_BAD_RANGE 7
#define CL_LINK_BAD_NEEDLE 8
#define CL_LINK_BAD_HAZARD 9
#define CL_LINK_ORDER 10		/* the UDP form: a seq not above the last, within CL_LINK_RESTART_MS */
#define CL_LINK_BUSY 11			/* the shmem form: the counter odd, a write in progress */
#define CL_LINK_TORN 12			/* the shmem form: the counter moved during the copy */
#define CL_LINK_SAME 13			/* the shmem form: the counter is the last taken (or the first seen), nothing new */
#define CL_LINK_SEQ 14			/* the shmem form: the record's seq is not the counter it was read under */
#define CL_LINK_CODES 15

/* One record: the state, the seq and the guest's ms. */
typedef struct cl_link_rec {
	cl_state state;
	uint64_t seq;
	uint64_t mono_ms;
} cl_link_rec;

/*
 * The host's side of the link, which the caller owns: cl_link_rx_init sets it up, and one zeroed by memset is the same.
 * The caller reads state (what the renderer draws) and the counters, and writes none of it; the fields after them are
 * the link's own.
 */
typedef struct cl_link_rx {
	cl_state state;
	uint64_t accepted;			/* records accepted, restarts included */
	uint64_t restarts;			/* the UDP form: accepted by the RESTART_MS exception */
	uint64_t counts[CL_LINK_CODES];		/* by outcome; counts[CL_LINK_OK] stays 0 */

	uint64_t now_ms;			/* the latest now_ms seen */
	uint64_t last_ms;			/* when the last record was accepted */
	uint64_t last_counter;			/* the shmem form: the last counter taken */
	uint8_t have_last;			/* a record was accepted */
	uint8_t have_counter;			/* the shmem form: a counter was taken (the first one seen included) */
	cl_link_rec held;			/* the last accepted record */
} cl_link_rx;

/* Write rec as the CL_LINK_BYTES record at out: each present or fresh flag that is not 0 as its bit, each value as it is. */
void cl_link_encode(unsigned char out[CL_LINK_BYTES], const cl_link_rec *rec);

/*
 * Check the len bytes at buf (buf may be NULL when len is 0) and, when no rule refuses them, write the record to rec.
 * Returns CL_LINK_OK, or the first refusal rule they break, leaving rec as it was.
 */
int cl_link_decode(const unsigned char *buf, size_t len, cl_link_rec *rec);

/* The shmem form's writer: publish st, with mono_ms, into the region at region (CL_LINK_SHM_BYTES). */
void cl_link_shm_publish(void *region, const cl_state *st, uint64_t mono_ms);

/* Set rx up: nothing accepted, every counter 0, the state NO DATA. */
void cl_link_rx_init(cl_link_rx *rx);

/* The UDP form: take the len bytes at buf as one datagram. Returns CL_LINK_OK, or the outcome counted. */
int cl_link_rx_udp(cl_link_rx *rx, uint64_t now_ms, const unsigned char *buf, size_t len);

/* The shmem form: read the region at region once. Returns CL_LINK_OK, or the outcome counted. */
int cl_link_rx_shm(cl_link_rx *rx, uint64_t now_ms, const void *region);

/* Bring the state to now_ms with no record: the stale rule applied. */
void cl_link_rx_tick(cl_link_rx *rx, uint64_t now_ms);

#endif /* CL_LINK_H */
