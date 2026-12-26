/*
 * cl_mode.h -- the cluster's mode logic, portable: which source is shown and which drive state (sdv/cluster).
 *
 * cl_mode_step takes the mode, one step's inputs and the caller's clock, and gives the next mode. It is a pure
 * function: it keeps nothing of its own, draws nothing and reads no clock, socket or file. A step is made once per
 * frame, on the clock cl_tick was given (ms, not going backward; an earlier now_ms is taken at the latest seen). Its
 * reference is clmode.py, held to this file by vectors.
 *
 * THE SOURCE, CL_MODE_SRC_*. The primary is the vehicle feed: fresh while its state is live and its last datagram was
 * accepted less than CL_STALE_MS ago. The backup is the second source: fresh while its speed is.
 * A takeover request ends a hold: with level 1 or 2, or "ending", known from a fresh primary, that primary has been
 * fresh long enough at its first datagram. A driver who has to take over is told at once. The primary's speed and gear
 * still wait for CL_MODE_HOLD_MS, so a few old datagrams with a request in them bring no old speed: until then the
 * backup's are drawn, if it was fresh as long, and else none, and missing names them. CL-E05 waits as they do.
 *   BOOT     from the first step for CL_MODE_BULB_MS, the bulb check: no value, card or chip. The first step at its end
 *            or later gives NO DATA, or PRIMARY where a request stands then. No hold begins in it: nothing fresh
 *            before its end counts; a datagram accepted after it does, though the step came later.
 *   NO DATA  neither source. Left for PRIMARY once the primary was fresh for CL_MODE_HOLD_MS, from the datagram that
 *            began it; for BACKUP once the backup was, while the primary is not fresh. Both held: PRIMARY.
 *   PRIMARY  left at once when the primary is not fresh: for BACKUP if the backup is, for NO DATA if not.
 *   BACKUP   left for PRIMARY once the primary was fresh for CL_MODE_HOLD_MS; for NO DATA at once when the backup is
 *            not fresh before that.
 * A step may come late. What lies between two steps is then judged by the datagrams' own times: CL_STALE_MS or more
 * between two accepted in a row is a loss, though the primary may be fresh at both steps, and longest_gap_ms is how the
 * caller says whether there was one. So a long step over a silence never stays in PRIMARY, one over a feed that never
 * stopped does not leave it, and either ends in the source many small steps end in: a hold the primary met before the
 * silence counts, so that the source is then left as PRIMARY is. Where the inputs do not tell, a long step takes the
 * later time, which is the safe side: a longest_gap_ms of 0 over CL_STALE_MS or more is a loss, and a hold that begins
 * inside a step (the feed starts or comes back in it, or BOOT ends in it) begins at that step's last datagram. The
 * backup, QM and link inputs are taken to stand between two steps.
 *
 * THE DRIVE STATE, CL_MODE_DRIVE_*, under PRIMARY only, from the engagement and the takeover level; MANUAL under every
 * other source. Both must be fresh, and "engaged, level 0" must be in the last datagram accepted: an autopilot that has
 * ended is not drawn on for CL_STALE_MS. A request is, since to drop it sooner would be the unsafe side. "Ending" is
 * taken as a takeover request of level 1 at least.
 *   engaged, level 0      AUTO, from MANUAL and TO1.
 *   level 1               TO1, from MANUAL and AUTO.
 *   level 2               TO2, from any.
 *   manual                MANUAL.
 *   TO2 is left for MANUAL alone: a red request stands until the driver has the car, whatever level follows it.
 *   unknown               MANUAL, at once, with the autopilot's bit in missing until the state is known again: the
 *                         last datagram had no engagement while AUTO was shown, the engagement or the level went
 *                         stale while TO1 or TO2 was, or the engagement came
 *                         with no takeover level (the producer's rule broken): the level is never guessed. A feed that
 *                         never carried an engagement (the feed v1) stays MANUAL and says nothing.
 *
 * THE POLICY, a bit of the inputs; 0 is the rule above alone. qnx-cluster sets it unless it is told not to
 * (cl_show_args).
 *   CL_MODE_ALERT_AFRESH
 *              Each new request at TO2 is alerted for CL_MODE_ALERT_MS from the step it came: dark is 1 in every
 *              second CL_MODE_ALERT_HALF_MS, and the red edges are not drawn then. New is a level 2 that was not there
 *              the step before, also while TO2 still stands from an earlier one. The card and the tag never flash.
 *
 * THE LAYOUT, anim_q: 0 the manual layout, CL_MODE_ANIM_ONE the autopilot's. It moves by the time between the steps,
 * over CL_MODE_ANIM_MS, toward the autopilot's in AUTO and back in every other state, from where it is. It is 0 at once
 * at TO2, at an unknown state, when PRIMARY is left, when TO1 begins in MANUAL, when MANUAL follows TO1 or TO2, and in
 * reverse. It delays nothing: the states, cards and values are the step's own, whatever anim_q is.
 *
 * THE OVERLAYS, each on its own.
 *   hazard     the primary's hazard slot, present and 1, under PRIMARY or BACKUP. The backup carries none: under BACKUP
 *              the hazard is the primary's while that is fresh (in its hold), and otherwise not known, which is 0 here
 *              and not in missing. A view must not draw that 0 as "off". A backup that carries a hazard needs a field
 *              in cl_mode_backup.
 *   reverse    the gear that is drawn is below 0 (the drive state stays; its layout is the manual one).
 *   qm         the QM feed, present after CL_MODE_HOLD_MS fresh, missing at once when it is not.
 *   missing    under PRIMARY, the fields to name in the CL-E03 chip (CL_MODE_MISS_*): the speed, gear, acceleration or
 *              steering not fresh (the speed and gear only when the backup's is not drawn), the hazard not present, and
 *              the set speed, lateral acceleration, odometer, trip, range and temperature when they are not fresh but
 *              were since PRIMARY began: a feed that never carried one of these is not missing it.
 *   CL-E05     under PRIMARY with the backup fresh: the speeds differ by more than CL_MODE_E05_TOL_KMH10 plus
 *              CL_MODE_E05_TOL_PCT percent of the primary's, or the gears differ, for CL_MODE_E05_MS. The speed and
 *              gear are then the backup's. It ends once each value the backup has agreed with a fresh one of the
 *              primary's for CL_MODE_HOLD_MS, and at once when the backup is lost.
 *
 * THE ERROR SHOWN. One card at a time: CL-E04 (the link is down) under any source but BOOT; else, under NO DATA,
 * CL-E02 (datagrams came and were refused for more than CL_STALE_MS, with none accepted) or CL-E01 (nothing comes).
 * Under BACKUP CL-E01 and CL-E02 are chips, since values are shown. CL-E03 and CL-E05 are never a card.
 *
 * Plain C99, integers only.
 */
#ifndef CL_MODE_H
#define CL_MODE_H

#include <stdint.h>

#include "cl_state.h"
#include "cl_step.h"

/* Design values; the primary's freshness is cl_step.h's CL_STALE_MS. */
#define CL_MODE_BULB_MS 1500
#define CL_MODE_HOLD_MS 1000
#define CL_MODE_E05_MS 500
#define CL_MODE_E05_TOL_KMH10 50	/* 5 km/h */
#define CL_MODE_E05_TOL_PCT 5
#define CL_MODE_ANIM_MS 1000
#define CL_MODE_ANIM_ONE 1000
#define CL_MODE_ALERT_MS 3000
#define CL_MODE_ALERT_HALF_MS 250	/* two flashes a second */

/* The policy's bit (THE POLICY). */
#define CL_MODE_ALERT_AFRESH 1u

/* The source. cl_state.h has a CL_MODE_NO_DATA of its own, the feed step's: these are another set. */
#define CL_MODE_SRC_BOOT 0
#define CL_MODE_SRC_NO_DATA 1
#define CL_MODE_SRC_PRIMARY 2
#define CL_MODE_SRC_BACKUP 3

#define CL_MODE_DRIVE_MANUAL 0
#define CL_MODE_DRIVE_AUTO 1
#define CL_MODE_DRIVE_TO1 2		/* takeover request, level 1 */
#define CL_MODE_DRIVE_TO2 3		/* takeover request, level 2 */

/* The card, one at a time, and the chips, a mask. */
#define CL_MODE_CARD_NONE 0
#define CL_MODE_CARD_E01 1
#define CL_MODE_CARD_E02 2
#define CL_MODE_CARD_E04 3
#define CL_MODE_CHIP_E01 1
#define CL_MODE_CHIP_E02 2
#define CL_MODE_CHIP_E03 4
#define CL_MODE_CHIP_E05 8

/* Where a value that is drawn comes from; NONE is an em dash (or no value at all, under BOOT and NO DATA). */
#define CL_MODE_FROM_NONE 0
#define CL_MODE_FROM_PRIMARY 1
#define CL_MODE_FROM_BACKUP 2

/* The network link's state. */
#define CL_MODE_LINK_NOT_EXPOSED 0
#define CL_MODE_LINK_UP 1
#define CL_MODE_LINK_DOWN 2

/* The bits of missing: the feed v2's flag bits (cl_feed.h), the autopilot's state under the engagement's. */
#define CL_MODE_MISS_SLOT(s) (1u << (s))
#define CL_MODE_MISS_XSLOT(x) (1u << (CL_SLOT_COUNT + (x)))
#define CL_MODE_MISS_AUTOPILOT CL_MODE_MISS_XSLOT(CL_XSLOT_ENGAGE)

/* The backup source; all zero while there is none. */
typedef struct cl_mode_backup {
	uint8_t speed_fresh;
	uint8_t gear_fresh;
	int32_t speed_kmh10;		/* as cl_state's speed_kmh10 */
	int8_t gear;			/* as cl_state's gear */
} cl_mode_backup;

/* One step's inputs, the feed step's brought to the same now_ms by cl_tick or cl_feed_step. */
typedef struct cl_mode_in {
	cl_state primary;		/* the feed step's state */
	uint64_t since_accepted_ms;	/* cl_step_since_accepted */
	uint64_t since_rejected_ms;	/* cl_step_since_rejected */
	/*
	 * The longest time between two datagrams accepted in a row, over those accepted since the last cl_mode_step,
	 * the first of them counted from the one before it; 0 when none was. The caller keeps it: at each datagram
	 * cl_tick(), then cl_step_since_accepted() before cl_feed_step() is the time, if it is accepted.
	 */
	uint64_t longest_gap_ms;
	cl_mode_backup backup;
	uint8_t qm_fresh;		/* 1: the QM feed is fresh, by its own rule */
	uint8_t link;			/* CL_MODE_LINK_* */
	uint8_t policy;			/* THE POLICY's bit, the same at every step */
} cl_mode_in;

/* Since when a thing has held without a break. */
typedef struct cl_mode_run {
	uint8_t on;
	uint64_t since_ms;
} cl_mode_run;

/*
 * The mode. The caller reads the fields down to dark and writes none; the rest is cl_mode_step's own. One set up
 * by cl_mode_init or by memset to 0 is BOOT, not begun: a process that starts again has nothing of the one before.
 */
typedef struct cl_mode {
	uint8_t source;			/* CL_MODE_SRC_* */
	uint8_t drive;			/* CL_MODE_DRIVE_* */
	uint16_t anim_q;		/* 0..CL_MODE_ANIM_ONE */
	uint8_t hazard;
	uint8_t reverse;
	uint8_t qm;			/* 1: the QM scene may be drawn */
	uint8_t card;			/* CL_MODE_CARD_* */
	uint8_t chips;			/* CL_MODE_CHIP_* */
	uint16_t missing;		/* CL_MODE_MISS_* */
	uint8_t speed_src;		/* CL_MODE_FROM_* */
	uint8_t gear_src;
	uint8_t countdown;		/* 1: the takeover time left may be drawn: it came with the level shown */
	uint8_t dark;			/* 1: the red edges are in a dark half of an alert */

	uint8_t begun;			/* a step was made */
	uint64_t now_ms;		/* the latest now_ms seen */
	uint64_t begun_ms;		/* when BOOT began, then when it ended */
	cl_mode_run primary;		/* the primary fresh, from the datagram that began it */
	uint64_t accepted_ms;		/* the last datagram known, while primary.on */
	cl_mode_run refusing;		/* datagrams refused and none accepted, from the first one */
	uint64_t rejected_ms;		/* the last refused one known, while refusing.on */
	cl_mode_run backup;
	cl_mode_run qm_run;
	cl_mode_run differ;		/* the two sources differ */
	cl_mode_run agree;		/* the two sources agree */
	uint8_t e05;
	uint8_t unknown;		/* the autopilot's state was shown, or sent, and is not known */
	uint16_t had;			/* the fields received since PRIMARY began that a feed need not carry */
	cl_mode_run asked;		/* level 2 is received: the alert runs from its beginning */
} cl_mode;

void cl_mode_init(cl_mode *mode);

/* The mode after one step at now_ms with these inputs. */
cl_mode cl_mode_step(cl_mode mode, const cl_mode_in *in, uint64_t now_ms);

#endif /* CL_MODE_H */
