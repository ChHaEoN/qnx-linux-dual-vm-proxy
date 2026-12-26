/*
 * cl_mode.c -- the cluster's mode logic (sdv/cluster; the rules are in cl_mode.h, the reference is clmode.py).
 *
 * Plain C99, integers only; no clock, socket, file or Screen call, and no state but the mode it is given.
 */
#include <string.h>

#include "cl_mode.h"

/* What the primary says of the autopilot. */
#define AP_NONE 0	/* no engagement that is fresh */
#define AP_MANUAL 1
#define AP_NO_LEVEL 2	/* engaged, with no takeover level that may be used */
#define AP_LEVEL0 3
#define AP_LEVEL1 4
#define AP_LEVEL2 5

void cl_mode_init(cl_mode *mode)
{
	memset(mode, 0, sizeof *mode);
}

/* The time ago ms before now, never before the clock's 0. */
static uint64_t before(uint64_t now, uint64_t ago)
{
	return ago < now ? now - ago : 0;
}

/* Follow a run to now. 1 when it has held for ms. */
static int held(cl_mode_run *run, int on, uint64_t now, uint64_t ms)
{
	if (!on) {
		run->on = 0;
		return 0;
	}
	if (!run->on) {
		run->on = 1;
		run->since_ms = now;
	}
	return now - run->since_ms >= ms;
}

/*
 * The primary's run has ended, CL_STALE_MS after the last datagram known. Where steps between would have met its hold
 * first, the source was PRIMARY until then: the step that missed it leaves PRIMARY too.
 */
static void end_primary(cl_mode *m)
{
	if (m->primary.on && m->accepted_ms + CL_STALE_MS - 1 >= m->primary.since_ms + CL_MODE_HOLD_MS)
		m->source = CL_MODE_SRC_PRIMARY;
	m->primary.on = 0;
}

/* Follow the primary's datagrams. 1 when it is fresh and was all the time since the last step. */
static int follow_primary(cl_mode *m, const cl_mode_in *in, uint64_t now)
{
	uint64_t at = before(now, in->since_accepted_ms);
	int unbroken;

	if (m->primary.on && at < m->accepted_ms)
		at = m->accepted_ms;
	/* A gap of 0 over a time this long is one the caller did not tell: a loss. */
	unbroken = m->primary.on && in->longest_gap_ms < CL_STALE_MS &&
		   (at - m->accepted_ms < CL_STALE_MS || in->longest_gap_ms != 0);
	if (unbroken)			/* the run went on up to there, also when the primary is silent by now */
		m->accepted_ms = at;
	if (in->primary.mode != CL_MODE_LIVE || in->since_accepted_ms >= CL_STALE_MS) {
		end_primary(m);
		return 0;
	}
	if (!unbroken) {
		end_primary(m);
		m->primary.on = 1;
		m->primary.since_ms = at > m->begun_ms ? at : m->begun_ms;
		m->accepted_ms = at;
	}
	return unbroken;
}

/* Datagrams have come and been refused for more than CL_STALE_MS, with none accepted between. */
static int follow_refusals(cl_mode *m, const cl_mode_in *in, uint64_t now)
{
	uint64_t at;

	if (in->since_rejected_ms >= CL_STALE_MS) {
		m->refusing.on = 0;
		return 0;
	}
	at = before(now, in->since_rejected_ms);
	if (!m->refusing.on || at - m->rejected_ms >= CL_STALE_MS ||
	    (in->since_accepted_ms != CL_STEP_NEVER && before(now, in->since_accepted_ms) >= m->refusing.since_ms)) {
		m->refusing.on = 1;
		m->refusing.since_ms = at;
	}
	m->rejected_ms = at;
	return now - m->refusing.since_ms > CL_STALE_MS;
}

static int autopilot(const cl_state *st)
{
	if (!st->xfresh[CL_XSLOT_ENGAGE] || st->engage > CL_ENGAGE_ENDING)
		return AP_NONE;
	if (st->engage == CL_ENGAGE_MANUAL)
		return AP_MANUAL;
	/* A level sent before stays fresh for a while: one that did not come with its engagement is not that one's. */
	if (!st->xfresh[CL_XSLOT_TAKEOVER] || (st->xpresent[CL_XSLOT_ENGAGE] && !st->xpresent[CL_XSLOT_TAKEOVER]))
		return AP_NO_LEVEL;
	if (st->takeover >= 2)
		return AP_LEVEL2;
	return st->takeover == 1 || st->engage == CL_ENGAGE_ENDING ? AP_LEVEL1 : AP_LEVEL0;
}

/* The source: the holds, the losses and the return. A takeover request waits for no hold. 1: the primary's is met. */
static int step_source(cl_mode *m, const cl_mode_in *in, int unbroken, uint64_t now)
{
	int backup = in->backup.speed_fresh;
	int backup_held = held(&m->backup, backup, now, CL_MODE_HOLD_MS);
	int ap = autopilot(&in->primary);
	int asks = ap == AP_LEVEL1 || ap == AP_LEVEL2;
	int proven = m->primary.on && now - m->primary.since_ms >= CL_MODE_HOLD_MS;
	int primary_held = proven || (m->primary.on && asks);

	switch (m->source) {
	case CL_MODE_SRC_PRIMARY:
		if (!unbroken)
			m->source = backup ? CL_MODE_SRC_BACKUP : CL_MODE_SRC_NO_DATA;
		break;
	case CL_MODE_SRC_BACKUP:
		if (primary_held)
			m->source = CL_MODE_SRC_PRIMARY;
		else if (!backup)
			m->source = CL_MODE_SRC_NO_DATA;
		break;
	default:
		if (primary_held)
			m->source = CL_MODE_SRC_PRIMARY;
		else if (backup_held && !m->primary.on)
			m->source = CL_MODE_SRC_BACKUP;
		break;
	}
	return proven;
}

/* The difference of two speeds is over the tolerance. */
static int speeds_differ(int32_t primary, int32_t backup)
{
	int64_t d = (int64_t)primary - backup;

	if (d < 0)
		d = -d;
	return d * 100 > (int64_t)CL_MODE_E05_TOL_KMH10 * 100 + (int64_t)CL_MODE_E05_TOL_PCT * primary;
}

/* The two sources disagree on the speed or the gear. */
static void step_disagreement(cl_mode *m, const cl_mode_in *in, int proven, uint64_t now)
{
	int on = m->source == CL_MODE_SRC_PRIMARY && proven && in->backup.speed_fresh;
	int speed = in->primary.fresh[CL_SLOT_V];
	int gear = in->primary.fresh[CL_SLOT_GEAR];
	int speeds = speed && speeds_differ(in->primary.speed_kmh10, in->backup.speed_kmh10);
	int gears = gear && in->backup.gear_fresh && in->primary.gear != in->backup.gear;
	int same = speed && !speeds && (!in->backup.gear_fresh || (gear && !gears));
	int differed = held(&m->differ, on && (speeds || gears), now, CL_MODE_E05_MS);
	int agreed = held(&m->agree, on && same, now, CL_MODE_HOLD_MS);

	if (!on)
		m->e05 = 0;
	else if (m->e05)
		m->e05 = !agreed;
	else
		m->e05 = (uint8_t)differed;
}

/* Where the speed or the gear is drawn from, each source's value being fresh or not. A request brought PRIMARY before
 * its hold: until that is met the primary's are not drawn, and the backup's are when its own hold is. */
static uint8_t drawn_from(const cl_mode *m, int proven, uint64_t now, int primary, int backup)
{
	int waits = m->source == CL_MODE_SRC_PRIMARY && !proven;
	int stands_in = waits && m->backup.on && now - m->backup.since_ms >= CL_MODE_HOLD_MS;

	if (backup && (m->source == CL_MODE_SRC_BACKUP || m->e05 || stands_in))
		return CL_MODE_FROM_BACKUP;
	return primary && !waits && m->source == CL_MODE_SRC_PRIMARY ? CL_MODE_FROM_PRIMARY : CL_MODE_FROM_NONE;
}

/* The time left came with the level that is shown: not while takeover 2 stands over a lower level, nor with level 0. */
static int counts_down(const cl_mode *m, const cl_state *st)
{
	int level = (m->drive == CL_MODE_DRIVE_TO1 && st->takeover == 1) ||
		    (m->drive == CL_MODE_DRIVE_TO2 && st->takeover >= 2);

	return level && st->xpresent[CL_XSLOT_TAKEOVER] && st->xpresent[CL_XSLOT_TAKEOVER_LEFT] &&
	       st->xfresh[CL_XSLOT_TAKEOVER_LEFT];
}

static void drive_to(cl_mode *m, uint8_t drive, int snap)
{
	m->drive = drive;
	if (snap)
		m->anim_q = 0;
}

/* The layout's way to now, toward the drive state that was. */
static void animate(cl_mode *m, uint64_t elapsed)
{
	int q = (int)((elapsed < CL_MODE_ANIM_MS ? elapsed : CL_MODE_ANIM_MS) * CL_MODE_ANIM_ONE / CL_MODE_ANIM_MS);

	q = m->drive == CL_MODE_DRIVE_AUTO ? m->anim_q + q : m->anim_q - q;
	m->anim_q = (uint16_t)(q < 0 ? 0 : q > CL_MODE_ANIM_ONE ? CL_MODE_ANIM_ONE : q);
}

/* The drive state, from the primary's autopilot. 1 while level 2 is received. */
static int step_drive(cl_mode *m, const cl_mode_in *in, uint64_t elapsed)
{
	int ap = autopilot(&in->primary);

	/* Engaged is drawn from the last datagram alone; a request stands as long as its slots are fresh. */
	if (ap == AP_LEVEL0 && !in->primary.xpresent[CL_XSLOT_ENGAGE] && m->drive != CL_MODE_DRIVE_TO2)
		ap = AP_NO_LEVEL;
	animate(m, elapsed);
	if (m->source != CL_MODE_SRC_PRIMARY) {			/* off PRIMARY: manual */
		drive_to(m, CL_MODE_DRIVE_MANUAL, 1);
		m->unknown = 0;
		return 0;
	}
	if (ap == AP_NONE && m->drive == CL_MODE_DRIVE_MANUAL)	/* nothing shown, nothing known: the feed v1 */
		return 0;
	m->unknown = ap == AP_NONE || ap == AP_NO_LEVEL;
	switch (ap) {
	case AP_MANUAL:						/* manual */
		drive_to(m, CL_MODE_DRIVE_MANUAL, m->drive == CL_MODE_DRIVE_TO1 || m->drive == CL_MODE_DRIVE_TO2);
		break;
	case AP_LEVEL0:						/* level 0: engaged */
		if (m->drive != CL_MODE_DRIVE_TO2)
			drive_to(m, CL_MODE_DRIVE_AUTO, 0);
		break;
	case AP_LEVEL1:						/* level 1: takeover 1 */
		if (m->drive != CL_MODE_DRIVE_TO2)
			drive_to(m, CL_MODE_DRIVE_TO1, m->drive == CL_MODE_DRIVE_MANUAL);
		break;
	case AP_LEVEL2:						/* level 2: takeover 2 */
		drive_to(m, CL_MODE_DRIVE_TO2, 1);
		break;
	default:						/* unknown: manual */
		drive_to(m, CL_MODE_DRIVE_MANUAL, 1);
		break;
	}
	return ap == AP_LEVEL2;
}

/* The alert of a request at takeover 2: 1 in its dark halves. */
static uint8_t step_alert(cl_mode *m, const cl_mode_in *in, int asks, uint64_t now)
{
	int over = held(&m->asked, asks, now, CL_MODE_ALERT_MS);

	return (in->policy & CL_MODE_ALERT_AFRESH) && asks && !over &&
	       (now - m->asked.since_ms) / CL_MODE_ALERT_HALF_MS % 2u;
}

/* The fields that are missing under PRIMARY. */
static void step_missing(cl_mode *m, const cl_state *st)
{
	static const uint8_t optional[] = { CL_XSLOT_AY, CL_XSLOT_ODO, CL_XSLOT_TRIP, CL_XSLOT_RANGE, CL_XSLOT_TEMP };
	unsigned int fresh = 0, gone = 0, i;

	m->missing = 0;
	if (m->source != CL_MODE_SRC_PRIMARY) {
		m->had = 0;
		return;
	}
	if (m->speed_src == CL_MODE_FROM_NONE)
		gone |= CL_MODE_MISS_SLOT(CL_SLOT_V);
	if (m->gear_src == CL_MODE_FROM_NONE)
		gone |= CL_MODE_MISS_SLOT(CL_SLOT_GEAR);
	if (!st->fresh[CL_SLOT_AX])
		gone |= CL_MODE_MISS_SLOT(CL_SLOT_AX);
	if (!st->fresh[CL_SLOT_STEER])
		gone |= CL_MODE_MISS_SLOT(CL_SLOT_STEER);
	if (!st->present[CL_SLOT_HAZARD])
		gone |= CL_MODE_MISS_SLOT(CL_SLOT_HAZARD);
	if (m->unknown)
		gone |= CL_MODE_MISS_AUTOPILOT;
	if (st->fresh[CL_SLOT_CTL_V])
		fresh |= CL_MODE_MISS_SLOT(CL_SLOT_CTL_V);
	for (i = 0; i < sizeof optional; i++)
		if (st->xfresh[optional[i]])
			fresh |= CL_MODE_MISS_XSLOT(optional[i]);
	m->had = (uint16_t)(m->had | fresh);
	m->missing = (uint16_t)(gone | (m->had & ~fresh));
}

/* The card and the chips. */
static void step_errors(cl_mode *m, const cl_mode_in *in, int refused)
{
	m->card = CL_MODE_CARD_NONE;
	m->chips = (uint8_t)((m->missing ? CL_MODE_CHIP_E03 : 0) | (m->e05 ? CL_MODE_CHIP_E05 : 0));
	if (in->link == CL_MODE_LINK_DOWN)
		m->card = CL_MODE_CARD_E04;
	else if (m->source == CL_MODE_SRC_NO_DATA)
		m->card = refused ? CL_MODE_CARD_E02 : CL_MODE_CARD_E01;
	else if (m->source == CL_MODE_SRC_BACKUP)
		m->chips |= refused ? CL_MODE_CHIP_E02 : CL_MODE_CHIP_E01;
}

cl_mode cl_mode_step(cl_mode mode, const cl_mode_in *in, uint64_t now_ms)
{
	const cl_state *st = &in->primary;
	uint64_t elapsed;
	int unbroken, refused, proven, shown, gear;

	if (!mode.begun) {						/* the bulb check */
		mode.begun = 1;
		mode.begun_ms = mode.now_ms = now_ms;
	}
	if (now_ms < mode.now_ms)
		now_ms = mode.now_ms;
	elapsed = now_ms - mode.now_ms;
	mode.now_ms = now_ms;
	if (mode.source == CL_MODE_SRC_BOOT) {
		if (now_ms - mode.begun_ms < CL_MODE_BULB_MS)
			return mode;
		mode.source = CL_MODE_SRC_NO_DATA;			/* every run begins here */
		mode.begun_ms += CL_MODE_BULB_MS;
	}
	unbroken = follow_primary(&mode, in, now_ms);
	refused = follow_refusals(&mode, in, now_ms);
	proven = step_source(&mode, in, unbroken, now_ms);
	step_disagreement(&mode, in, proven, now_ms);
	mode.speed_src = drawn_from(&mode, proven, now_ms, st->fresh[CL_SLOT_V], in->backup.speed_fresh);
	mode.gear_src = drawn_from(&mode, proven, now_ms, st->fresh[CL_SLOT_GEAR], in->backup.gear_fresh);
	mode.dark = step_alert(&mode, in, step_drive(&mode, in, elapsed), now_ms);

	shown = mode.source == CL_MODE_SRC_PRIMARY || mode.source == CL_MODE_SRC_BACKUP;
	mode.hazard = shown && mode.primary.on && st->present[CL_SLOT_HAZARD] && st->hazard == 1;	/* the hazard */
	gear = mode.gear_src == CL_MODE_FROM_BACKUP ? in->backup.gear : st->gear;
	mode.reverse = mode.gear_src != CL_MODE_FROM_NONE && gear < 0;	/* reverse */
	if (mode.reverse)
		mode.anim_q = 0;
	mode.qm = (uint8_t)held(&mode.qm_run, in->qm_fresh, now_ms, CL_MODE_HOLD_MS);	/* the QM feed */
	mode.countdown = (uint8_t)counts_down(&mode, st);
	step_missing(&mode, st);
	step_errors(&mode, in, refused);
	return mode;
}
