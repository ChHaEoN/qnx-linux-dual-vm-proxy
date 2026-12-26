/*
 * cl_backup.h -- the cluster's backup source, portable: the QCB1 datagram, cl_backup_decode and the receiver
 * (sdv/cluster).
 *
 * THE DATAGRAM. 32 bytes over UDP to CL_BACKUP_PORT, from sdv-cluster-backup on the Orin (sdv/cpp/clbackup), which reads
 * the speed and the gear from the CAN bus and nothing from the databroker or the feeder. Little-endian, integers only:
 *
 *   bytes    field
 *   0..3     magic, ASCII QCB1
 *   4        version, 1
 *   5        flags, each "a value is present": b0 speed, b1 gear; b2..b7 zero
 *   6..7     u16 age [ms] of the oldest present value, saturated at 0xFFFF; 0 when none is present
 *   8..15    u64 seq, from 1 at each sender start
 *   16..23   u64 the sender's CLOCK_MONOTONIC [ns], by which the receiver tells one run of the sender from another
 *   24..27   i32 longitudinal velocity [mm/s], signed
 *   28       i8 gear: 0 neutral, +n forward, -n reverse
 *   29..31   zero
 *
 * An absent slot is all zero bytes. There is no hazard field: the hazard is not on the bus, so this source has none.
 * The checks are input validation, not integrity protection or authentication.
 *
 * THE RECEIVER, cl_backup_rx, on the caller's clock: now_ms in ms on any clock that does not go backward; an earlier one
 * is taken at the latest seen. cl_backup_rx_step takes one datagram, cl_backup_rx_tick none, and both bring the values to
 * now_ms:
 *   - A slot is fresh while the last accepted datagram carried it and that datagram's age plus the ms since it was accepted
 *     is below CL_STALE_MS. So a value known to be CL_STALE_MS old is never fresh, and a datagram whose age is already that
 *     is accepted and fresh for no one.
 *   - A slot the last accepted datagram did not carry is not fresh at once: the sender lost it. A value not fresh is 0.
 *   - The order rule is the feed's (cl_step.h, cl_order): one that is late, of an earlier run or of another host is dropped,
 *     CL_BACKUP_DROP_ORDER; a sender that started again is taken CL_TAKEOVER_MS after the last accepted datagram
 *     and counted in restarts, one whose host started again CL_RESTART_MS after it. cl_backup_rx_live is the running
 *     cluster's call and holds cl_run_take's rule: a new run is held back until it has lasted.
 *   - A dropped datagram changes its counter and nothing else.
 *
 * The Python reference is clbackup.py; the two are held to each other by tests/test_sdv_cluster_backup.py, through
 * tests/fixtures/cluster/qcb1-vectors.txt. Plain C99, integers only: no socket, clock or file.
 */
#ifndef CL_BACKUP_H
#define CL_BACKUP_H

#include <stddef.h>
#include <stdint.h>

#include "cl_state.h"		/* CL_SPEED_KMH10_MAX */
#include "cl_step.h"		/* CL_STALE_MS, cl_order */

#define CL_BACKUP_MAGIC "QCB1"
#define CL_BACKUP_VERSION 1
#define CL_BACKUP_BYTES 32
#define CL_BACKUP_PORT 7193

#define CL_BACKUP_F_SPEED 0x01
#define CL_BACKUP_F_GEAR 0x02
#define CL_BACKUP_F_RESERVED 0xFC

/* The results: CL_BACKUP_OK, or the first rule broken, in the order they are checked; CL_BACKUP_DROPS sizes the counters. */
#define CL_BACKUP_OK 0
#define CL_BACKUP_DROP_LENGTH 1		/* a length other than CL_BACKUP_BYTES */
#define CL_BACKUP_DROP_MAGIC 2		/* not QCB1 */
#define CL_BACKUP_DROP_VERSION 3	/* not CL_BACKUP_VERSION */
#define CL_BACKUP_DROP_FLAGS 4		/* one of b2..b7 set */
#define CL_BACKUP_DROP_RESERVED 5	/* a non-zero byte in 29..31 */
#define CL_BACKUP_DROP_ABSENT 6		/* a non-zero byte in an absent slot */
#define CL_BACKUP_DROP_AGE 7		/* a non-zero age with no slot present */
#define CL_BACKUP_DROP_SEQ_ZERO 8	/* seq 0 */
#define CL_BACKUP_DROP_ORDER 9		/* the receiver's: not the run's next and no later run's (cl_order) */
#define CL_BACKUP_DROPS 10

/* One accepted datagram: the fields as sent, and the speed in display units. An absent slot's values are 0. */
typedef struct cl_backup {
	uint8_t flags;
	uint16_t age_ms;
	uint64_t seq;
	uint64_t mono_ns;
	int32_t v_mms;
	int8_t gear;
	int32_t speed_kmh10;		/* |v| in tenths of km/h, rounded up, at most CL_SPEED_KMH10_MAX: cl_state's unit */
} cl_backup;

/*
 * Decode len bytes at buf. Returns CL_BACKUP_OK and fills *out, or returns the first rule broken and leaves *out as it
 * was. buf may be NULL when len is 0.
 */
int cl_backup_decode(const unsigned char *buf, size_t len, cl_backup *out);

/*
 * The receiver. The caller reads the fields down to drops and writes none; the rest is the receiver's own. One zeroed by
 * memset is the same as one set up by cl_backup_rx_init: nothing received.
 */
typedef struct cl_backup_rx {
	uint8_t speed_fresh;
	uint8_t gear_fresh;
	int32_t speed_kmh10;			/* as cl_state's speed_kmh10; 0 while not fresh */
	int8_t gear;				/* as cl_state's gear; 0 while not fresh */
	uint64_t accepted;			/* datagrams accepted, restarts included */
	uint64_t restarts;			/* accepted as another run's */
	uint64_t drops[CL_BACKUP_DROPS];	/* by CL_BACKUP_DROP_*; drops[CL_BACKUP_OK] stays 0 */

	uint8_t have_last;			/* a datagram was accepted */
	uint64_t now_ms;			/* the latest now_ms seen */
	uint64_t last_ms;			/* when the last datagram was accepted */
	cl_backup last;				/* that datagram */
	cl_run run;				/* cl_backup_rx_live's */
} cl_backup_rx;

void cl_backup_rx_init(cl_backup_rx *rx);

/* Take the len bytes at buf as one datagram at now_ms. Returns CL_BACKUP_OK, or the drop counted. */
int cl_backup_rx_step(cl_backup_rx *rx, uint64_t now_ms, const unsigned char *buf, size_t len);

/* The same for a datagram of the sender from, by cl_run_take's rule; CL_BACKUP_HELD beside it. A receiver takes the one call
 * or the other, not both. */
#define CL_BACKUP_HELD CL_BACKUP_DROPS
int cl_backup_rx_live(cl_backup_rx *rx, uint64_t now_ms, uint64_t from, const unsigned char *buf, size_t len);

/* Bring the values to now_ms with no datagram. */
void cl_backup_rx_tick(cl_backup_rx *rx, uint64_t now_ms);

#endif /* CL_BACKUP_H */
