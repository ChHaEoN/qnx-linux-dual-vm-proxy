/*
 * cl_feed.h -- the cluster feed v1, portable: cl_feed_decode and cl_state_from_feed (sdv/cluster; the
 * project's local design notes, not in this tree).
 *
 * The 48-byte UDP datagram from the feeder on the Orin, little-endian, every f32 IEEE binary32:
 *
 *   bytes    field
 *   0..3     magic, ASCII QCF1
 *   4        version, 1
 *   5        flags, each "a value is present": b0 v, b1 a_x, b2 steer, b3 gear, b4 hazard, b5 ctl_v; b6, b7 zero
 *   6..7     u16 age [ms] of the oldest present periodic value (v, a_x, steer, gear, ctl_v), saturated at 0xFFFF;
 *            0 when none is present; the hazard never enters it
 *   8..15    u64 seq, from 1 at each feeder start
 *   16..23   u64 the feeder's CLOCK_MONOTONIC [ns], for logs; never compared with this host's clock
 *   24..27   f32 v [m/s], signed
 *   28..31   f32 a_x [m/s^2]
 *   32..35   f32 steering angle [degrees], positive left
 *   36..39   f32 ctl_v [m/s], Autoware's set speed
 *   40       i8 gear
 *   41       u8 hazard, 0 or 1
 *   42..47   zero
 *
 * An absent slot is all zero bytes (0.0, never -0.0). The Python reference is clfeed.py; the two are held to each
 * other by tests/test_sdv_cluster_feed.py, through tests/fixtures/cluster/feed-v1-vectors.txt.
 *
 * Plain C99 with libm (lrintf, fabsf); build with -ffp-contract=off. No socket, clock or Screen call here: those
 * are the back ends' (cluster_sim.c, qnx_cluster.c).
 */
#ifndef CL_FEED_H
#define CL_FEED_H

#include <stddef.h>
#include <stdint.h>

#include "cl_state.h"

#define CL_FEED_MAGIC "QCF1"
#define CL_FEED_VERSION 1
#define CL_FEED_BYTES 48
#define CL_FEED_PORT 7190
#define CL_FEED_AGE_SATURATED 0xFFFF
/* Design value: the feeder's age bound, and the receiver's backstop above it. */
#define CL_FEED_AGE_MAX_MS 500
/* Design value: each f32 input is clamped to [-CL_IN_ABS_MAX, CL_IN_ABS_MAX] before its product. */
#define CL_IN_ABS_MAX 1000.0f

/* The flags: bit i is slot i (cl_state.h's CL_SLOT_*). */
#define CL_F_V 0x01
#define CL_F_AX 0x02
#define CL_F_STEER 0x04
#define CL_F_GEAR 0x08
#define CL_F_HAZARD 0x10
#define CL_F_CTL_V 0x20
#define CL_F_PERIODIC (CL_F_V | CL_F_AX | CL_F_STEER | CL_F_GEAR | CL_F_CTL_V)
#define CL_F_RESERVED 0xC0

/*
 * cl_feed_decode's results: CL_FEED_OK, or the first drop rule the datagram breaks, in the order they are checked.
 * CL_DROP_COUNT sizes a counter array indexed by them.
 */
#define CL_FEED_OK 0
#define CL_DROP_LENGTH 1	/* a length other than CL_FEED_BYTES */
#define CL_DROP_MAGIC 2		/* not QCF1 */
#define CL_DROP_VERSION 3	/* not CL_FEED_VERSION */
#define CL_DROP_FLAGS 4		/* b6 or b7 set */
#define CL_DROP_RESERVED 5	/* a non-zero byte in 42..47 */
#define CL_DROP_ABSENT 6	/* a non-zero byte in an absent slot */
#define CL_DROP_AGE 7		/* a non-zero age with no periodic slot present */
#define CL_DROP_NONFINITE 8	/* a present f32 that is not finite */
#define CL_DROP_HAZARD 9	/* a present hazard byte other than 0 or 1 */
#define CL_DROP_SEQ_ZERO 10	/* seq 0 */
#define CL_DROP_COUNT 11

/* One accepted datagram as sent: an absent slot's field holds its zero bytes. The backstop is not applied here. */
typedef struct cl_feed {
	uint8_t flags;
	uint16_t age_ms;
	uint64_t seq;
	uint64_t mono_ns;
	float v;
	float a_x;
	float steer;
	float ctl_v;
	int8_t gear;
	uint8_t hazard;
} cl_feed;

/*
 * Decode len bytes at buf. Returns CL_FEED_OK and fills *feed, or returns the first drop rule broken and leaves
 * *feed as it was. buf may be NULL when len is 0.
 */
int cl_feed_decode(const unsigned char *buf, size_t len, cl_feed *feed);

/*
 * The accepted datagram in display units, as just accepted: the receiver's backstop first (an age above
 * CL_FEED_AGE_MAX_MS takes every periodic slot as absent and keeps the hazard); then each present f32 input clamped
 * to +-CL_IN_ABS_MAX, multiplied once in binary32 and rounded once by lrintf in the default rounding mode, and the
 * result clamped to its display range (cl_state.h). Each present slot is fresh, the needle settled at the speed,
 * the mode CL_MODE_LIVE; an absent slot's value is 0. Writes every field of *vals. feed must be one cl_feed_decode
 * filled (its f32 fields finite); for any other the result is unspecified.
 */
void cl_state_from_feed(const cl_feed *feed, cl_state *vals);

#endif /* CL_FEED_H */
