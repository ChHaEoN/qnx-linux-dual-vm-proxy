/*
 * cl_qm.h -- the QM scene and navigation feed QCQ1, portable: cl_qm_decode, and the reader's step cl_qm_step_live,
 * cl_qm_step and cl_qm_tick (sdv/cluster; the layout is also in QM-FEED.md).
 *
 * THE DATAGRAM. UDP over IPv4, little-endian, integers only. A fixed head of 128 bytes, then sections: at least
 * CL_QM_HEAD_BYTES and at most CL_QM_MAX_BYTES, one per 50 ms. Map frame: x east, y north, centimetres, heading
 * counter-clockwise from +x. Car frame: base_link at this datagram's pose (x ahead, y left, centimetres).
 *
 *   bytes      field                                                              present bit
 *   0..3, 4    magic QCQ1, u8 version 1
 *   5          u8 number of sections, 0..8
 *   6..7       u16 flags: b0 pose, b1 map, b2 route, b3 turn, b4 remaining, b5 arrival, b6 street, b7 limit,
 *              b8 simulated, b9 a list was cut; b10..b15 zero
 *   8..15      u64 seq, from 1 at each sender start
 *   16..23     u64 the sender's monotonic clock [ns], for the order rule of a socket's reader
 *   24..27     u32 map id, not 0                                                  b1
 *   28..31     u32 route id, not 0                                                b2
 *   32..35,36..39  i32 x, i32 y in the map frame [cm], within +-10,000,000        b0
 *   40..41     u16 heading [0.01 degree], 0..35999                                b0
 *   42..43     i16 speed along the car [cm/s], to move the scene between datagrams b0
 *   44..45     i16 yaw rate [mrad/s], left positive, same use                     b0
 *   46..47     u16 age of the pose [ms]                                           b0
 *   48..51     u32 distance to the turn [dm]                                      b3
 *   52..55,56..59  u32 route remaining [dm], u32 time remaining [s]               b4
 *   60..61     u16 arrival, minute of the local day, 0..1439                      b5
 *   62..63     u16 age of the remaining message [ms]                              b4
 *   64         u8 turn: 1 left, 2 right, 3 U-turn, 4 arrive                       b3
 *   65         u8 speed limit of the car's lane [km/h], 1..250                    b7
 *   66         u8 street name length in bytes, 1..40                              b6
 *   68..107    street entered by the turn, UTF-8, cut at a character, rest zero  b6
 *   67, 108..127   zero
 *
 * An absent field is all zero bytes. Rules between fields: b3 and b4 need b2; b2 needs b1; b5 needs b4; b6 needs b3;
 * b7 needs b1 and b0; sections need b0. SECTIONS follow the head with no gap. Each begins: u8 type, u8 count, u16 body
 * length in bytes (a multiple of 4), u16 age [ms], u16 zero. Types rise, each at most once:
 *   1 path     per point i16 x, i16 y in the car frame [cm], nearest first; 2..60 points
 *   2 objects  per object 12 bytes: u8 class (0 other, 1 car, 2 truck, 3 bus, 4 motorbike, 5 bicycle), u8 zero, i16 x,
 *              i16 y (box centre, car frame, cm), u16 heading relative to the car [0.01 degree, 0..35999], u8 length,
 *              u8 width, u8 height [dm, 1..255], u8 zero; 0..32 objects, nearest first
 *   3 speed    the car's speed where the head's is 0 because the sender's time does not run with the wall clock: i16
 *              [cm/s], u16 zero; count 1. For the comparison with the vehicle feed alone, never to move the scene.
 *              With another count, length or a non-zero u16 it is skipped as an unknown type is
 *   4..255     skipped by their length
 * A present objects section with count 0 means "the source is alive and sees nothing"; no section means "no source". A
 * class above 5 is taken as 0.
 *
 * Plain C99, integers only: no float, allocation, clock or socket. Every read is after its bound check, byte by byte.
 * The Python reference is clqm.py, held to this by tests/test_sdv_cluster_qm.py through
 * tests/fixtures/cluster/qcq1-vectors.txt.
 */
#ifndef CL_QM_H
#define CL_QM_H

#include <stddef.h>
#include <stdint.h>

#include "cl_step.h"

#define CL_QM_MAGIC "QCQ1"
#define CL_QM_VERSION 1
#define CL_QM_PORT 7194
#define CL_QM_HEAD_BYTES 128
#define CL_QM_MAX_BYTES 1200
#define CL_QM_MAX_SECTIONS 8
#define CL_QM_PATH_MIN 2
#define CL_QM_PATH_MAX 60
#define CL_QM_OBJ_MAX 32
#define CL_QM_OBJ_BYTES 12
#define CL_QM_STREET_MAX 40
#define CL_QM_XY_ABS_MAX 10000000
#define CL_QM_HEADING_MAX 35999
#define CL_QM_ARRIVAL_MAX 1439
#define CL_QM_LIMIT_MAX 250

/* The flags: bit i is the head's present bit i. */
#define CL_QM_F_POSE 0x0001
#define CL_QM_F_MAP 0x0002
#define CL_QM_F_ROUTE 0x0004
#define CL_QM_F_TURN 0x0008
#define CL_QM_F_REMAIN 0x0010
#define CL_QM_F_ARRIVAL 0x0020
#define CL_QM_F_STREET 0x0040
#define CL_QM_F_LIMIT 0x0080
#define CL_QM_F_SIM 0x0100
#define CL_QM_F_CUT 0x0200
#define CL_QM_F_RESERVED 0xFC00

#define CL_QM_SEC_PATH 1
#define CL_QM_SEC_OBJECTS 2
#define CL_QM_SEC_SPEED 3

#define CL_QM_TURN_LEFT 1
#define CL_QM_TURN_RIGHT 2
#define CL_QM_TURN_UTURN 3
#define CL_QM_TURN_ARRIVE 4

#define CL_QM_CLASS_OTHER 0
#define CL_QM_CLASS_CAR 1
#define CL_QM_CLASS_TRUCK 2
#define CL_QM_CLASS_BUS 3
#define CL_QM_CLASS_MOTORBIKE 4
#define CL_QM_CLASS_BICYCLE 5

/*
 * cl_qm_decode's results: CL_QM_OK, or the first drop rule the datagram breaks, each rule a pass over the whole
 * datagram, in this order. CL_QM_DROP_COUNT sizes a counter array indexed by them.
 */
#define CL_QM_OK 0
#define CL_QM_DROP_LENGTH 1	/* a length outside 128..1200 */
#define CL_QM_DROP_MAGIC 2	/* not QCQ1 */
#define CL_QM_DROP_VERSION 3	/* not 1 */
#define CL_QM_DROP_FLAGS 4	/* b10..b15 set */
#define CL_QM_DROP_RESERVED 5	/* a non-zero reserved head byte (67, 108..127) */
#define CL_QM_DROP_ABSENT 6	/* a non-zero byte in an absent field */
#define CL_QM_DROP_DEPEND 7	/* a rule between fields broken */
#define CL_QM_DROP_RANGE 8	/* a head value out of range */
#define CL_QM_DROP_STREET 9	/* the street name: length, UTF-8, control byte, bytes after its end */
#define CL_QM_DROP_SEQ_ZERO 10	/* seq 0 */
#define CL_QM_DROP_SECTIONS 11	/* more than 8 sections */
#define CL_QM_DROP_BOUNDS 12	/* a section header or body past the end, or a body length not a multiple of 4 */
#define CL_QM_DROP_ORDER_TYPES 13	/* section types not rising */
#define CL_QM_DROP_SEC_RESERVED 14	/* the reserved u16 of a section not zero */
#define CL_QM_DROP_SEC_COUNT 15	/* type 1 or 2 with a count out of range or a length that does not match it */
#define CL_QM_DROP_OBJECT 16	/* an object with a non-zero reserved byte, a heading out of range or a size of 0 */
#define CL_QM_DROP_TRAILING 17	/* bytes left after the last section */
#define CL_QM_DROP_COUNT 18

/* One object, as sent. cls is 0..5 (a larger class was taken as 0). Units: cm, 0.01 degree, dm. */
typedef struct cl_qm_obj {
	uint8_t cls;
	int16_t x_cm;
	int16_t y_cm;
	uint16_t heading_cdeg;
	uint8_t length_dm;
	uint8_t width_dm;
	uint8_t height_dm;
} cl_qm_obj;

/*
 * One accepted datagram, as sent; an absent field is 0. flags is the datagram's, so a field is present when its bit is.
 * has_path and has_objects say that section is present (an objects section with obj_count 0 is "sees nothing").
 * street holds street_len bytes of UTF-8 and a zero after them.
 */
typedef struct cl_qm {
	uint16_t flags;
	uint8_t nsections;		/* the datagram's, unknown sections included */
	uint64_t seq;
	uint64_t mono_ns;		/* the sender's clock, for logs only */
	uint32_t map_id;
	uint32_t route_id;
	int32_t x_cm;			/* map frame, within +-CL_QM_XY_ABS_MAX */
	int32_t y_cm;
	uint16_t heading_cdeg;		/* 0..35999 */
	int16_t speed_cms;
	int16_t car_cms;		/* the car's own speed: section 3's, else speed_cms */
	int16_t yaw_mrads;
	uint16_t pose_age_ms;
	uint32_t turn_dist_dm;
	uint32_t remain_dm;
	uint32_t remain_s;
	uint16_t arrival_min;		/* 0..1439 */
	uint16_t remain_age_ms;
	uint8_t turn;			/* CL_QM_TURN_*, 0 absent */
	uint8_t limit_kmh;		/* 1..250, 0 absent */
	uint8_t street_len;		/* 1..40, 0 absent */
	uint8_t street[CL_QM_STREET_MAX + 1];
	uint8_t has_path;
	uint16_t path_age_ms;
	uint8_t path_count;		/* 2..60 when has_path */
	int16_t path_x_cm[CL_QM_PATH_MAX];	/* car frame */
	int16_t path_y_cm[CL_QM_PATH_MAX];
	uint8_t has_objects;
	uint16_t obj_age_ms;
	uint8_t obj_count;		/* 0..32 when has_objects */
	cl_qm_obj obj[CL_QM_OBJ_MAX];
} cl_qm;

/*
 * Decode len bytes at buf. Returns CL_QM_OK and fills *out, or returns the first drop rule broken and leaves *out as it
 * was. buf may be NULL when len is 0.
 */
int cl_qm_decode(const unsigned char *buf, size_t len, cl_qm *out);

/*
 * THE STEP. The caller's clock is now_ms, in ms on any clock that does not go backward; a call with an earlier one than
 * before is taken at the latest seen. Both calls first bring the view to now_ms.
 *   - A drop is counted in drops[rule] and changes nothing else. A seq not above the last accepted one is dropped and
 *     counted in drops[CL_QM_DROP_SEQ_ORDER], unless CL_QM_RESTART_MS or more passed since the last accepted datagram:
 *     that is taken as a sender restart, accepted and counted in restarts. There is no run id: a datagram
 *     of an earlier run that arrives after a restart is taken as new. So whoever counts higher is followed: cl_qm_step is
 *     for datagrams that are one sender's (a file, a test), never for a socket.
 *   - A SOCKET'S DATAGRAMS go through cl_qm_step_live, by the vehicle feed's rule (cl_step.h, cl_run_take) at this feed's
 *     tick. One sender is followed for as long as it sends, whatever the seq of another: that one is dropped, counted in
 *     drops[CL_QM_DROP_SEQ_ORDER], and in others once the one followed is heard again. A sender that started again on the
 *     same host is taken CL_TAKEOVER_MS after its last datagram; one whose clock began anew (the host started again)
 *     CL_QM_RESTART_MS after it, once it lasted CL_PROVE_MS, as the first one of all is (CL_QM_STEP_HELD until then: no
 *     datagram and no drop). It does not tell who is the right one: that is the filter's of the address, before it.
 *   - The view is the last accepted datagram, part by part. qm_fresh: it has a pose, arrived less than CL_QM_FRESH_MS
 *     ago, and its pose age plus the time since it arrived is at most CL_QM_FRESH_MS. The rest of the head (map, route,
 *     turn, distance, street, limit) lives with the pose: absent once the pose is not fresh. The remaining values
 *     (remaining, time, arrival) are absent once their age plus the time since arrival is above CL_QM_REMAIN_MS; the
 *     path and the objects once theirs is above CL_QM_LIST_MS. The simulated and cut flags follow the last accepted
 *     datagram. Nothing is held over from an older datagram.
 *   - map_ok: the pose is fresh, the datagram has a map id, a pack is set and the ids are equal. Without it the reader
 *     draws no lanes and no buildings, and still draws the path and the objects. Never another map.
 */
#define CL_QM_FRESH_MS 500
#define CL_QM_LIST_MS 1000
#define CL_QM_REMAIN_MS 3000
#define CL_QM_RESTART_MS 1000	/* cl_step.h's CL_RESTART_MS */
#define CL_QM_SEND_MS 50	/* the senders' tick */
#define CL_QM_DROP_SEQ_ORDER CL_QM_DROP_COUNT
#define CL_QM_STEP_DROPS (CL_QM_DROP_COUNT + 1)
#define CL_QM_STEP_HELD CL_QM_STEP_DROPS	/* cl_qm_step_live's: of a run that has not lasted yet; no drop's number */
#define CL_QM_NEVER UINT64_MAX

typedef struct cl_qm_ctx {
	cl_qm view;			/* what is drawn now: the caller reads it and writes none of it */
	uint8_t qm_fresh;		/* the bit cl_mode takes */
	uint8_t map_ok;
	uint64_t accepted;		/* datagrams accepted, restarts included */
	uint64_t restarts;
	uint64_t drops[CL_QM_STEP_DROPS];	/* by rule; [0] stays 0 */
	uint64_t others;		/* dropped as another sender's while the one followed went on; in drops too */

	uint32_t pack_id;		/* the loaded pack's map id, 0 for none */
	uint64_t now_ms;
	uint64_t last_ms;		/* when the last datagram was accepted */
	uint64_t last_seq;
	uint8_t have_last;
	cl_qm last;			/* the last accepted datagram */
	uint8_t have_rejected;
	uint64_t rejected_ms;
	cl_run run;			/* cl_qm_step_live's */
	uint64_t others_since;		/* another sender's since the last accepted one: a restart, or a second one */
} cl_qm_ctx;

/* Set ctx up: nothing accepted, no pack, every counter 0, the view empty. */
void cl_qm_init(cl_qm_ctx *ctx);

/* Tell the step which map the loaded pack is (its map id), 0 for no pack. */
void cl_qm_set_pack(cl_qm_ctx *ctx, uint32_t map_id);

/*
 * Bring the view to now_ms, then take the len bytes at buf as one datagram. Returns CL_QM_OK when it is accepted, or the
 * drop counted: a cl_qm_decode rule, or CL_QM_DROP_SEQ_ORDER. buf may be NULL when len is 0.
 */
int cl_qm_step(cl_qm_ctx *ctx, uint64_t now_ms, const unsigned char *buf, size_t len);

/*
 * cl_qm_step for a socket: a datagram of the sender from, any number that tells two sockets apart (its address and port).
 * CL_QM_STEP_HELD beside cl_qm_step's results. A context takes the one call or the other, not both.
 */
int cl_qm_step_live(cl_qm_ctx *ctx, uint64_t now_ms, uint64_t from, const unsigned char *buf, size_t len);

/* Bring the view to now_ms with no datagram. */
void cl_qm_tick(cl_qm_ctx *ctx, uint64_t now_ms);

/* The ms from the last accepted (rejected) datagram to the latest now_ms seen; CL_QM_NEVER when there was none. */
uint64_t cl_qm_since_accepted(const cl_qm_ctx *ctx);
uint64_t cl_qm_since_rejected(const cl_qm_ctx *ctx);

#endif /* CL_QM_H */
