/*
 * cl_step.h -- the cluster's feed step, portable: cl_feed_step and cl_tick (sdv/cluster; the project's local
 * design notes, not in this tree).
 *
 * The step turns the stream of datagrams into the cl_state the renderer draws. It reads no clock: now_ms is the
 * caller's, in ms on any clock that does not go backward (the back ends hand it CLOCK_MONOTONIC), so a test steps it.
 * Both calls first bring the state to now_ms, then cl_feed_step takes its datagram.
 *
 *   - The decode and the drop counters. Each datagram goes through cl_feed_decode; a drop is counted in
 *     drops[CL_DROP_*] under the first rule it breaks and changes nothing else. A dropped datagram is no datagram:
 *     it keeps no slot fresh and holds off no NO DATA.
 *   - The order rule, cl_order. One run of one feeder is followed at a time. In a run seq counts up by 1; mono_ns, the
 *     sending host's own clock, goes on from one run to the next. A datagram is dropped and counted in
 *     drops[CL_DROP_ORDER] when its mono_ns is below the last accepted one's (late, of an earlier run, or of a host that
 *     started later), when its mono_ns is more than CL_RESTART_MS further on than the time that passed here (a host that
 *     started earlier), and when its seq is further on than one run counts between the two mono_ns (an earlier run that
 *     still sends). A seq not above the last accepted one with a mono_ns above it is a feeder that started again, once
 *     CL_TAKEOVER_MS or more passed since the last accepted datagram: it is accepted and counted in restarts. Before that
 *     it is a second feeder beside the one that is followed, or a repeat, and dropped. Once CL_RESTART_MS or more passed
 *     since the last accepted datagram, with nothing accepted between, any run is taken, that of a host that started again
 *     and whose clock is back near zero too, and counted in restarts when its seq is not above the last accepted one's or
 *     its mono_ns is below it. So of two feeders that both send, on one host or on two, the one accepted first is followed
 *     for as long as it sends; which host may send is not this rule's (--feed-peer).
 *   - The live feed, cl_feed_step_live, holds more than cl_order can (cl_run_take). (1) A run is one sender's: within
 *     CL_TAKEOVER_MS a datagram of another one is dropped, whatever its seq, so two feeders whose seqs meet are not mixed.
 *     (2) A run that is taken with none before it, or after CL_RESTART_MS, is held back until it has lasted CL_PROVE_MS on
 *     this host's clock: CL_STEP_HELD, no datagram and no refusal. So a real start shows with its second datagram, one tick
 *     later. (3) A datagram whose sender's clock ran on by more than CL_AHEAD_MS beyond this host's, since the run's
 *     datagram that came soonest after its sending, waited somewhere: it is dropped, or while a run is held it starts the
 *     proof again. So old datagrams that come together into a silence are never shown. A recording played at its own pace
 *     is not told from a feeder.
 *   - An accepted datagram goes through cl_state_from_feed (the receiver's age backstop with it) and is counted in
 *     accepted. Each slot present in it is refreshed: its value is kept, and its refresh time is now_ms.
 *   - STALE_MS, per slot. A periodic slot (v, a_x, steer, gear, ctl_v) is fresh while less than CL_STALE_MS has
 *     passed since it was last refreshed, absent from the last datagram or not, and is drawn with its last value; once
 *     CL_STALE_MS has passed it is not fresh and its value is 0, so the renderer draws "--".
 *   - The hazard's own rule. The hazard follows the last accepted datagram with no age bound: present (and fresh)
 *     while that datagram carried it, with its byte, and absent (not known, never off) as soon as one comes without it.
 *     The feeder is what leaves it out once the lamp's provider has said nothing for too long (feed.py, THE HAZARD'S AGE).
 *   - NO DATA. With no datagram accepted for CL_STALE_MS, or none yet, the state is the zeroed cl_state: NO DATA,
 *     nothing present, the needle hidden. The next accepted datagram brings the mode back to live.
 *   - present[s] is the slot's presence in the last accepted datagram (after the backstop); fresh[s] as above.
 *   - The needle. It is never below speed_kmh10 (UN R39, 5.4): a higher speed puts it there at once. Down to a lower
 *     speed, while the speed is fresh and the mode live, needle_kmh10 eases over the elapsed ms: each ms it moves by
 *     the distance over CL_NEEDLE_EASE_MS, truncated, and by at least 1, so it never passes its target, settles from anywhere in the display range within 300 ms, and is the same however
 *     the ms are split between calls. When the speed becomes fresh (the first datagram with it, or after it was not
 *     fresh) the needle is put at the speed at once; while the speed is not fresh, or under NO DATA, it is hidden and
 *     needle_kmh10 is 0.
 *   - A call with an earlier now_ms than one before is taken at the latest now_ms seen.
 *   - The feed v2. A datagram of exactly CL_FEED2_BYTES that begins QCF2 goes through cl_feed2_decode and
 *     cl_state_from_feed2; any other goes v1's way above, so a QCF2 datagram of another length is v1's length or magic
 *     drop. One seq, one order rule and one restart rule hold for both versions, and an order drop of either is counted
 *     in drops[CL_DROP_ORDER]. A v2 drop is counted in drops2[CL_DROP2_*] under the first rule it breaks, never in
 *     drops, and is no datagram in the same way. An extension slot (cl_state.h's CL_XSLOT_*), fast or slow, keeps
 *     CL_STALE_MS as a periodic slot does, since every accepted datagram refreshes what it carries.
 *   - The age of the last accepted datagram and of the last rejected one, for the screen that says a connection is
 *     lost or its data refused: cl_step_since_accepted and cl_step_since_rejected. Every datagram not accepted is
 *     rejected, an order drop included.
 *
 * Plain C99, integers only. No socket, clock or Screen call here: those are the back ends' (cluster_sim.c,
 * qnx_cluster.c).
 */
#ifndef CL_STEP_H
#define CL_STEP_H

#include <stddef.h>
#include <stdint.h>

#include "cl_feed.h"
#include "cl_state.h"

/* Design values. */
#define CL_STALE_MS 500		/* a periodic slot unrefreshed this long is not fresh; no datagram: NO DATA */
#define CL_RESTART_MS 1000	/* a gap with nothing accepted after which any run is taken */
#define CL_SEND_MS 100		/* a feeder, and the backup sender, sends at most one datagram per this: their tick */
#define CL_TAKEOVER_MS 250	/* a gap after which another run of the same host is taken: two ticks lost, under CL_STALE_MS */
#define CL_PROVE_MS 50		/* a new run is shown once it lasted this long here: half a tick, as a tick may come early */
#define CL_AHEAD_MS 200		/* a sender's clock may run ahead of this host's by this in a run: two ticks */
#define CL_NEEDLE_EASE_MS 50	/* each ms the needle moves by its distance over this, at least 1 */

/* The order rule's counter, after cl_feed.h's drop rules; CL_STEP_DROPS sizes the step's counters. */
#define CL_DROP_ORDER CL_DROP_COUNT
#define CL_STEP_DROPS (CL_DROP_COUNT + 1)

/*
 * What cl_feed_step returns for every v2 drop, whichever rule: the CL_DROP_* number that says "of a version that is not
 * taken", so a caller that indexes a name table of CL_STEP_DROPS by a result stays inside it. drops2 has the rule; this
 * one's drops[] does not move.
 */
#define CL_STEP_DROP2 CL_DROP_VERSION

/* cl_order's results. */
#define CL_ORDER_NEXT 0		/* the run's next: accepted */
#define CL_ORDER_RESTART 1	/* another run's, taken in its place: accepted, counted in restarts */
#define CL_ORDER_DROP 2
#define CL_ORDER_HELD 3		/* cl_run_take's only: of a run that has not lasted yet */

/* cl_feed_step_live's result for a datagram held back: no drop's number, so it has no name in a table of CL_STEP_DROPS. */
#define CL_STEP_HELD CL_STEP_DROPS

/* cl_step_since_accepted and cl_step_since_rejected with no such datagram yet. */
#define CL_STEP_NEVER UINT64_MAX

/* One datagram of a run: when it came, its seq and its mono_ns. */
typedef struct cl_run_point {
	uint64_t ms;
	uint64_t seq;
	uint64_t mono_ns;
} cl_run_point;

/* The run that is followed and the one that is being proved; zeroed: neither. The caller writes none of it but
 * send_ms. */
typedef struct cl_run {
	uint8_t have;
	uint8_t have_next;
	uint32_t send_ms;		/* its senders' tick, which the caller may set before the first call; 0: CL_SEND_MS */
	uint64_t from;			/* its sender */
	cl_run_point first;		/* the datagram that came soonest after its sending */
	cl_run_point last;
	uint64_t next_from;
	cl_run_point next_first;
	cl_run_point next_last;
	uint8_t have_before;		/* another sender's run was taken from this one after CL_TAKEOVER_MS */
	uint64_t before_from;
	cl_run_point before_last;
	uint64_t taken_ns;		/* the mono_ns it was taken with */
} cl_run;

/*
 * The step's context, which the caller owns: cl_step_init sets it up, and a cl_step zeroed by memset is the same.
 * The caller reads state (what the renderer draws) and the counters, and writes none of it; the fields after them
 * are the step's own.
 */
typedef struct cl_step {
	cl_state state;
	uint64_t accepted;			/* datagrams accepted, restarts included */
	uint64_t restarts;			/* accepted as another run's */
	uint64_t drops[CL_STEP_DROPS];		/* by CL_DROP_* and CL_DROP_ORDER; drops[CL_FEED_OK] stays 0 */
	uint64_t drops2[CL_DROP2_COUNT];	/* v2's, by CL_DROP2_*; its length and magic stay 0 (v1's drops) */

	uint64_t now_ms;			/* the latest now_ms seen */
	uint64_t last_ms;			/* when the last datagram was accepted */
	uint64_t last_seq;			/* its seq and mono_ns */
	uint64_t last_mono_ns;
	uint64_t needle_ms;			/* the needle was eased up to here */
	uint64_t refresh_ms[CL_SLOT_COUNT];	/* when each slot was last present */
	uint8_t refreshed[CL_SLOT_COUNT];	/* the slot was present at least once */
	uint8_t last_present[CL_SLOT_COUNT];	/* the slot was present in the last accepted datagram */
	uint8_t have_last;			/* a datagram was accepted */
	cl_state held;				/* each slot's value as last present, in its cl_state field */
	uint64_t xrefresh_ms[CL_XSLOT_COUNT];	/* refresh_ms, refreshed and last_present of the extension slots */
	uint8_t xrefreshed[CL_XSLOT_COUNT];
	uint8_t xlast_present[CL_XSLOT_COUNT];
	uint8_t have_rejected;			/* a datagram was rejected */
	uint64_t rejected_ms;			/* when the last one was */
	cl_run run;				/* cl_feed_step_live's */
} cl_step;

/*
 * The order rule, for this step and cl_backup.h's receiver: what the datagram with seq and mono_ns is, waited_ms on this
 * host's clock after the last accepted one, which had last_seq and last_mono_ns. One of CL_ORDER_*.
 */
int cl_order(uint64_t last_seq, uint64_t last_mono_ns, uint64_t waited_ms, uint64_t seq, uint64_t mono_ns);

/*
 * The live order rule, for this step, cl_backup.h's receiver and cl_qm.h's step: takes the datagram with seq and mono_ns that came at
 * now_ms, never below an earlier call's, from the sender from (any number that tells two sockets apart; the same one always
 * when there can be one sender only). One of CL_ORDER_*. A run whose place another sender's took goes on, at once, with its
 * next datagram within CL_RESTART_MS: it had not ended. So a caller that was late to read, and finds two senders' datagrams
 * waiting, follows the one it followed before once it has taken them all: it draws after that and not between them.
 * After CL_RESTART_MS without a datagram of that run, as read here (a loss and a late read add up), its place is lost: the
 * other sender is followed for as long as it sends.
 */
int cl_run_take(cl_run *run, uint64_t now_ms, uint64_t from, uint64_t seq, uint64_t mono_ns);

/* Set ctx up: nothing accepted, every counter 0, the state NO DATA. */
void cl_step_init(cl_step *ctx);

/*
 * Bring the state to now_ms, then take the len bytes at buf (buf may be NULL when len is 0) as one datagram. Returns
 * CL_FEED_OK when it is accepted, or the drop counted: the first cl_feed_decode rule it breaks, CL_DROP_ORDER, or
 * CL_STEP_DROP2 for a v2 datagram that breaks a cl_feed2_decode rule. Every result is below CL_STEP_DROPS.
 */
int cl_feed_step(cl_step *ctx, uint64_t now_ms, const unsigned char *buf, size_t len);

/*
 * cl_feed_step for a feed that is running: a datagram of the sender from, by cl_run_take's rule. CL_STEP_HELD beside
 * cl_feed_step's results. A context takes the one call or the other, not both.
 */
int cl_feed_step_live(cl_step *ctx, uint64_t now_ms, uint64_t from, const unsigned char *buf, size_t len);

/* Bring the state to now_ms with no datagram: the needle eased, the stale and NO DATA rules applied. */
void cl_tick(cl_step *ctx, uint64_t now_ms);

/*
 * The ms from the last accepted datagram, or the last rejected one, to the latest now_ms the step has seen;
 * CL_STEP_NEVER when there was none.
 */
uint64_t cl_step_since_accepted(const cl_step *ctx);
uint64_t cl_step_since_rejected(const cl_step *ctx);

#endif /* CL_STEP_H */
