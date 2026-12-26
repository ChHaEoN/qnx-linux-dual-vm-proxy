/*
 * cl_feed.h -- the cluster feed, portable: v1's cl_feed_decode and cl_state_from_feed, and v2's cl_feed2_decode and
 * cl_state_from_feed2 (sdv/cluster; the project's local design notes, not in this tree).
 *
 * THE FEED V1. The 48-byte UDP datagram from the feeder on the Orin, little-endian, every f32 IEEE binary32:
 *
 *   bytes    field
 *   0..3     magic, ASCII QCF1
 *   4        version, 1
 *   5        flags, each "a value is present": b0 v, b1 a_x, b2 steer, b3 gear, b4 hazard, b5 ctl_v; b6, b7 zero
 *   6..7     u16 age [ms] of the oldest present periodic value (v, a_x, steer, gear, ctl_v), saturated at 0xFFFF;
 *            0 when none is present; the hazard never enters it
 *   8..15    u64 seq, from 1 at each feeder start
 *   16..23   u64 the feeder's CLOCK_MONOTONIC [ns], by which a receiver tells one run of the feeder from another
 *            (cl_step.h, the order rule)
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
 * THE FEED V2. A 96-byte datagram beside it, on the same port, little-endian too. Where a field says "as v1", v1's
 * wording above holds:
 *
 *   bytes    field
 *   0..3     magic, ASCII QCF2
 *   4        version, 2
 *   5        zero
 *   6..7     u16 flags: b0..b5 as v1; b6 a_y, b7 odometer, b8 trip, b9 range, b10 outside temperature,
 *            b11 engagement, b12 takeover level, b13 takeover time left; b14, b15 zero
 *   8..15    u64 seq, as v1; one seq runs through both versions
 *   16..23   u64 the feeder's CLOCK_MONOTONIC [ns], as v1
 *   24..39   f32 v, a_x, steering angle, ctl_v, as v1
 *   40..43   f32 a_y [m/s^2], positive left (ISO 8855)
 *   44..47   f32 outside temperature [degrees C]
 *   48..51   u32 odometer [m]
 *   52..55   u32 trip [m]
 *   56..59   u32 range [m]
 *   60..61   u16 age [ms] of the oldest present fast value, saturated at 0xFFFF; 0 when none is present
 *   62..63   u16 takeover time left [ms]
 *   64       i8 gear
 *   65       u8 hazard, 0 or 1
 *   66       u8 engagement, CL_ENGAGE_*
 *   67       u8 takeover level, 0..CL_TAKEOVER_LEVEL_MAX
 *   68..95   zero
 *
 * THE FAST SLOTS are v1's periodic ones, a_y, the engagement, the takeover level and its time left: they make the age,
 * and the receiver's backstop takes them all as absent when it is above CL_FEED_AGE_MAX_MS. THE SLOW SLOTS (odometer,
 * trip, range, temperature) may be written far less often than the feed is sent: they never enter the age and the
 * backstop leaves them, so an old odometer value blanks no speed; the feeder bounds their age itself. The hazard is
 * neither, as in v1: the feeder bounds its age as a slow slot's and leaves it out when it is too old. The Python reference is clfeed.py again, held to this by tests/test_sdv_cluster_feed2.py through
 * tests/fixtures/cluster/qcf2-vectors.txt.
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

/* The feed v2. */
#define CL_FEED2_MAGIC "QCF2"
#define CL_FEED2_VERSION 2
#define CL_FEED2_BYTES 96

/* v2's flags: b0..b5 are CL_F_V to CL_F_CTL_V, and bit 6 + i is extension slot i (cl_state.h's CL_XSLOT_*). */
#define CL_F2_AY 0x0040
#define CL_F2_ODO 0x0080
#define CL_F2_TRIP 0x0100
#define CL_F2_RANGE 0x0200
#define CL_F2_TEMP 0x0400
#define CL_F2_ENGAGE 0x0800
#define CL_F2_TAKEOVER 0x1000
#define CL_F2_TAKEOVER_LEFT 0x2000
#define CL_F2_FAST (CL_F_PERIODIC | CL_F2_AY | CL_F2_ENGAGE | CL_F2_TAKEOVER | CL_F2_TAKEOVER_LEFT)
#define CL_F2_RESERVED 0xC000

/*
 * cl_feed2_decode's results: CL_FEED_OK, or the first drop rule the datagram breaks, in the order they are checked.
 * 1 to 10 are v1's rules, each for this layout, under v1's numbers. CL_DROP2_COUNT sizes a counter array.
 */
#define CL_DROP2_LENGTH 1	/* a length other than CL_FEED2_BYTES */
#define CL_DROP2_MAGIC 2	/* not QCF2 */
#define CL_DROP2_VERSION 3	/* not CL_FEED2_VERSION */
#define CL_DROP2_FLAGS 4	/* b14 or b15 set */
#define CL_DROP2_RESERVED 5	/* a non-zero byte 5, or one in 68..95 */
#define CL_DROP2_ABSENT 6	/* a non-zero byte in an absent slot */
#define CL_DROP2_AGE 7		/* a non-zero age with no fast slot present */
#define CL_DROP2_NONFINITE 8	/* a present f32 that is not finite */
#define CL_DROP2_HAZARD 9	/* a present hazard byte other than 0 or 1 */
#define CL_DROP2_SEQ_ZERO 10	/* seq 0 */
#define CL_DROP2_ENGAGE 11	/* a present engagement above CL_ENGAGE_ENDING */
#define CL_DROP2_TAKEOVER 12	/* a present takeover level above CL_TAKEOVER_LEVEL_MAX */
#define CL_DROP2_LEFT 13	/* a takeover time left present without a takeover level */
#define CL_DROP2_COUNT 14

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
 * result clamped to its display range (cl_state.h). The speed alone is rounded up instead: the binary32 next below |v|
 * times 36, exactly, to the next whole tenth, so the speed shown is never below the one received (UN R39, 5.4). Each present slot is fresh, the needle settled at the speed,
 * the mode CL_MODE_LIVE; an absent slot's value is 0. Writes every field of *vals. feed must be one cl_feed_decode
 * filled (its f32 fields finite); for any other the result is unspecified.
 */
void cl_state_from_feed(const cl_feed *feed, cl_state *vals);

/*
 * One accepted v2 datagram as sent: v1 holds the fields v1 has too (its flags b0..b5 alone), flags all of v2's, and an
 * absent slot's field its zero bytes. The backstop is not applied here.
 */
typedef struct cl_feed2 {
	cl_feed v1;
	uint16_t flags;
	uint16_t takeover_left_ms;
	float a_y;
	float temp;
	uint32_t odo_m;
	uint32_t trip_m;
	uint32_t range_m;
	uint8_t engage;
	uint8_t takeover;
} cl_feed2;

/* As cl_feed_decode, for v2: CL_FEED_OK with *feed filled, or the first CL_DROP2_* rule broken with *feed as it was. */
int cl_feed2_decode(const unsigned char *buf, size_t len, cl_feed2 *feed);

/*
 * As cl_state_from_feed, for v2 (the same precondition): the fields v1 has are converted as v1's, and each present
 * extension slot is fresh in its display units. The backstop takes the fast slots as absent and keeps the slow ones.
 * a_y and the temperature are converted as v1's f32 inputs are; the integers are divided, truncated, and clamped to
 * their display ranges.
 */
void cl_state_from_feed2(const cl_feed2 *feed, cl_state *vals);

#endif /* CL_FEED_H */
