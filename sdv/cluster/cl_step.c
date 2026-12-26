/*
 * cl_step.c -- the cluster's feed step, portable (sdv/cluster; the project's local design notes, not in this
 * tree; the rules are in cl_step.h).
 *
 * Plain C99, integers only. The decode and the display units are cl_feed.c's; this file keeps the stream's state:
 * the order rule, each slot's last value and refresh time, the mode and the needle. It reads no clock.
 */
#include <string.h>

#include "cl_step.h"

/* cl_order for senders of one datagram per send_ms. */
static int order(uint64_t send_ms, uint64_t last_seq, uint64_t last_mono_ns, uint64_t waited_ms, uint64_t seq, uint64_t mono_ns)
{
	uint64_t on_ms;

	if (waited_ms >= CL_RESTART_MS)
		return seq <= last_seq || mono_ns < last_mono_ns ? CL_ORDER_RESTART : CL_ORDER_NEXT;
	if (mono_ns < last_mono_ns)
		return CL_ORDER_DROP;
	on_ms = (mono_ns - last_mono_ns) / 1000000;
	if (on_ms > waited_ms + CL_RESTART_MS)
		return CL_ORDER_DROP;
	if (seq <= last_seq)
		return mono_ns > last_mono_ns && waited_ms >= CL_TAKEOVER_MS ? CL_ORDER_RESTART : CL_ORDER_DROP;
	/* A run sends one datagram per send_ms; the last one may have been late in its tick, and one more is slack. */
	return seq - last_seq > on_ms / send_ms + 2 ? CL_ORDER_DROP : CL_ORDER_NEXT;
}

int cl_order(uint64_t last_seq, uint64_t last_mono_ns, uint64_t waited_ms, uint64_t seq, uint64_t mono_ns)
{
	return order(CL_SEND_MS, last_seq, last_mono_ns, waited_ms, seq, mono_ns);
}

void cl_step_init(cl_step *ctx)
{
	memset(ctx, 0, sizeof *ctx);
}

/* ms from then to now, now never before then (the step's clock does not go backward). */
static uint64_t since(uint64_t now, uint64_t then)
{
	return now - then;
}

static int needle_shown(const cl_state *st)
{
	return st->mode == CL_MODE_LIVE && st->fresh[CL_SLOT_V];
}

/* The needle's rule, one ms at a time: down by the distance over CL_NEEDLE_EASE_MS, truncated, at least 1. The loop ends
 * at the target, which it reaches within 300 ms from anywhere in the display range. It never starts below the target:
 * view() puts the needle at a higher speed at once, since it must not show less than the speed (UN R39, 5.4). */
static int32_t ease(int32_t pos, int32_t target, uint64_t ms)
{
	while (ms > 0 && pos > target) {
		int32_t s = (pos - target) / CL_NEEDLE_EASE_MS;

		pos -= s > 0 ? s : 1;
		ms--;
	}
	return pos;
}

/* The state at now from what the step holds: NO DATA, or each slot fresh or not with its value, and the needle. */
static void view(cl_step *ctx, uint64_t now)
{
	cl_state *st = &ctx->state;
	int was_shown = needle_shown(st);
	int s;

	if (!ctx->have_last || since(now, ctx->last_ms) >= CL_STALE_MS) {
		memset(st, 0, sizeof *st);
		return;
	}
	st->mode = CL_MODE_LIVE;
	for (s = 0; s < CL_SLOT_COUNT; s++) {
		st->present[s] = ctx->last_present[s];
		if (s == CL_SLOT_HAZARD)
			st->fresh[s] = ctx->last_present[s];
		else
			st->fresh[s] = (uint8_t)(ctx->refreshed[s] && since(now, ctx->refresh_ms[s]) < CL_STALE_MS);
	}
	st->speed_kmh10 = st->fresh[CL_SLOT_V] ? ctx->held.speed_kmh10 : 0;
	st->ax_cms2 = st->fresh[CL_SLOT_AX] ? ctx->held.ax_cms2 : 0;
	st->steer_d10 = st->fresh[CL_SLOT_STEER] ? ctx->held.steer_d10 : 0;
	st->gear = st->fresh[CL_SLOT_GEAR] ? ctx->held.gear : 0;
	st->ctl_kmh10 = st->fresh[CL_SLOT_CTL_V] ? ctx->held.ctl_kmh10 : 0;
	st->hazard = st->present[CL_SLOT_HAZARD] ? ctx->held.hazard : 0;
	for (s = 0; s < CL_XSLOT_COUNT; s++) {
		st->xpresent[s] = ctx->xlast_present[s];
		st->xfresh[s] = (uint8_t)(ctx->xrefreshed[s] && since(now, ctx->xrefresh_ms[s]) < CL_STALE_MS);
	}
	st->ay_cms2 = st->xfresh[CL_XSLOT_AY] ? ctx->held.ay_cms2 : 0;
	st->odo_km = st->xfresh[CL_XSLOT_ODO] ? ctx->held.odo_km : 0;
	st->trip_hm = st->xfresh[CL_XSLOT_TRIP] ? ctx->held.trip_hm : 0;
	st->range_km = st->xfresh[CL_XSLOT_RANGE] ? ctx->held.range_km : 0;
	st->temp_c = st->xfresh[CL_XSLOT_TEMP] ? ctx->held.temp_c : 0;
	st->engage = st->xfresh[CL_XSLOT_ENGAGE] ? ctx->held.engage : 0;
	st->takeover = st->xfresh[CL_XSLOT_TAKEOVER] ? ctx->held.takeover : 0;
	st->takeover_s = st->xfresh[CL_XSLOT_TAKEOVER_LEFT] ? ctx->held.takeover_s : 0;
	if (!st->fresh[CL_SLOT_V])
		st->needle_kmh10 = 0;
	else if (!was_shown || st->needle_kmh10 < st->speed_kmh10)
		st->needle_kmh10 = st->speed_kmh10;
}

/* Bring the state to now: the needle eased over the ms since it last was, then the view at now. */
static uint64_t advance(cl_step *ctx, uint64_t now_ms)
{
	cl_state *st = &ctx->state;

	if (now_ms < ctx->now_ms)
		now_ms = ctx->now_ms;
	ctx->now_ms = now_ms;
	if (now_ms > ctx->needle_ms) {
		if (needle_shown(st))
			st->needle_kmh10 = ease(st->needle_kmh10, st->speed_kmh10, since(now_ms, ctx->needle_ms));
		ctx->needle_ms = now_ms;
	}
	view(ctx, now_ms);
	return now_ms;
}

/* A datagram not accepted at now: result is what the caller gets. */
static int reject(cl_step *ctx, uint64_t now, int result)
{
	ctx->have_rejected = 1;
	ctx->rejected_ms = now;
	return result;
}

/* Keep the extension slots present in vals, accepted at now: each one's value and refresh time. */
static void keep_extension(cl_step *ctx, uint64_t now, const cl_state *vals)
{
	int s;

	for (s = 0; s < CL_XSLOT_COUNT; s++) {
		ctx->xlast_present[s] = vals->xpresent[s];
		if (vals->xpresent[s]) {
			ctx->xrefreshed[s] = 1;
			ctx->xrefresh_ms[s] = now;
		}
	}
	if (vals->xpresent[CL_XSLOT_AY])
		ctx->held.ay_cms2 = vals->ay_cms2;
	if (vals->xpresent[CL_XSLOT_ODO])
		ctx->held.odo_km = vals->odo_km;
	if (vals->xpresent[CL_XSLOT_TRIP])
		ctx->held.trip_hm = vals->trip_hm;
	if (vals->xpresent[CL_XSLOT_RANGE])
		ctx->held.range_km = vals->range_km;
	if (vals->xpresent[CL_XSLOT_TEMP])
		ctx->held.temp_c = vals->temp_c;
	if (vals->xpresent[CL_XSLOT_ENGAGE])
		ctx->held.engage = vals->engage;
	if (vals->xpresent[CL_XSLOT_TAKEOVER])
		ctx->held.takeover = vals->takeover;
	if (vals->xpresent[CL_XSLOT_TAKEOVER_LEFT])
		ctx->held.takeover_s = vals->takeover_s;
}

/* How far mono_ns lies after at's, in ms; 0 when it lies before it. */
static uint64_t sent_after(const cl_run_point *at, uint64_t mono_ns)
{
	return mono_ns < at->mono_ns ? 0 : (mono_ns - at->mono_ns) / 1000000;
}

/* Does the sender's clock run ahead of this host's by more than CL_AHEAD_MS since at, the run's earliest datagram? A
 * datagram cannot come before it was sent, so one that does was waiting somewhere when at's came. */
static int ahead(const cl_run_point *at, uint64_t now_ms, uint64_t mono_ns)
{
	uint64_t on_ms = sent_after(at, mono_ns);

	return on_ms > CL_AHEAD_MS && on_ms - CL_AHEAD_MS > now_ms - at->ms;
}

/* The order rule against at, a datagram of the run. */
static int order_after(const cl_run *run, const cl_run_point *at, uint64_t now_ms, uint64_t seq, uint64_t mono_ns)
{
	return order(run->send_ms ? run->send_ms : CL_SEND_MS, at->seq, at->mono_ns, now_ms - at->ms, seq, mono_ns);
}

static cl_run_point point(uint64_t now_ms, uint64_t seq, uint64_t mono_ns)
{
	cl_run_point p;

	p.ms = now_ms;
	p.seq = seq;
	p.mono_ns = mono_ns;
	return p;
}

/* A datagram that is not the run's, CL_RESTART_MS or more after the run's last one: is it a new run's, and has that one
 * lasted? */
static int prove(cl_run *run, uint64_t now_ms, uint64_t from, uint64_t seq, uint64_t mono_ns)
{
	uint64_t waited = now_ms - run->next_last.ms;
	int goes_on = run->have_next && from == run->next_from && waited < CL_RESTART_MS &&
		      order_after(run, &run->next_last, now_ms, seq, mono_ns) == CL_ORDER_NEXT &&
		      !ahead(&run->next_first, now_ms, mono_ns);
	int r;

	if (!goes_on) {
		/* another sender, but for the one followed last, or an older datagram of this one, does not end what is being
		 * proved while that goes on */
		if (run->have_next && waited < CL_TAKEOVER_MS &&
		    (from != run->next_from ? !run->have || from != run->from : mono_ns <= run->next_last.mono_ns))
			return CL_ORDER_HELD;
		run->have_next = 1;
		run->next_from = from;
		run->next_first = run->next_last = point(now_ms, seq, mono_ns);
		return CL_ORDER_HELD;
	}
	run->next_last = point(now_ms, seq, mono_ns);
	if (now_ms - run->next_first.ms < CL_PROVE_MS)
		return CL_ORDER_HELD;
	r = run->have && (from != run->from || seq <= run->last.seq || mono_ns < run->last.mono_ns) ? CL_ORDER_RESTART :
	    CL_ORDER_NEXT;
	run->have = 1;
	run->have_next = run->have_before = 0;
	run->from = from;
	run->first = run->next_first;
	run->last = run->next_last;
	return r;
}

/* Is the datagram the next one of the run that another sender's was taken from, sent after that? Then it had not ended. */
static int goes_on_before(const cl_run *run, uint64_t now_ms, uint64_t from, uint64_t seq, uint64_t mono_ns)
{
	const cl_run_point *at = &run->before_last;
	uint64_t waited = now_ms - at->ms;

	return run->have_before && from == run->before_from && mono_ns > run->taken_ns && waited < CL_RESTART_MS &&
	       order_after(run, at, now_ms, seq, mono_ns) == CL_ORDER_NEXT;
}

int cl_run_take(cl_run *run, uint64_t now_ms, uint64_t from, uint64_t seq, uint64_t mono_ns)
{
	uint64_t waited = now_ms - run->last.ms;
	int r;

	if (!run->have || waited >= CL_RESTART_MS)
		return prove(run, now_ms, from, seq, mono_ns);
	r = order_after(run, &run->last, now_ms, seq, mono_ns);
	if (goes_on_before(run, now_ms, from, seq, mono_ns) && !ahead(&run->first, now_ms, mono_ns)) {
		run->have_before = 0;
		r = CL_ORDER_RESTART;
	} else if (r == CL_ORDER_DROP || (from != run->from && waited < CL_TAKEOVER_MS) ||
		   ahead(&run->first, now_ms, mono_ns)) {
		return CL_ORDER_DROP;
	} else if (from != run->from) {
		run->have_before = 1;
		run->before_from = run->from;
		run->before_last = run->last;
		run->taken_ns = mono_ns;
		r = CL_ORDER_RESTART;
	}
	run->have_next = 0;
	run->from = from;
	run->last = point(now_ms, seq, mono_ns);
	if (sent_after(&run->first, mono_ns) > now_ms - run->first.ms)
		run->first = run->last;		/* it came sooner after its sending than any before */
	return r;
}

/* cl_feed_step, or with live cl_feed_step_live. */
static int take(cl_step *ctx, uint64_t now_ms, const uint64_t *live, const unsigned char *buf, size_t len)
{
	cl_state vals;
	uint64_t seq, mono_ns;
	int r, s;

	now_ms = advance(ctx, now_ms);
	if (len == CL_FEED2_BYTES && memcmp(buf, CL_FEED2_MAGIC, 4) == 0) {
		cl_feed2 feed2;

		r = cl_feed2_decode(buf, len, &feed2);
		if (r != CL_FEED_OK) {
			ctx->drops2[r]++;
			return reject(ctx, now_ms, CL_STEP_DROP2);
		}
		seq = feed2.v1.seq;
		mono_ns = feed2.v1.mono_ns;
		cl_state_from_feed2(&feed2, &vals);
	} else {
		cl_feed feed;

		r = cl_feed_decode(buf, len, &feed);
		if (r != CL_FEED_OK) {
			ctx->drops[r]++;
			return reject(ctx, now_ms, r);
		}
		seq = feed.seq;
		mono_ns = feed.mono_ns;
		cl_state_from_feed(&feed, &vals);
	}
	r = CL_ORDER_NEXT;
	if (live)
		r = cl_run_take(&ctx->run, now_ms, *live, seq, mono_ns);
	else if (ctx->have_last)
		r = cl_order(ctx->last_seq, ctx->last_mono_ns, since(now_ms, ctx->last_ms), seq, mono_ns);
	if (r == CL_ORDER_HELD)
		return CL_STEP_HELD;
	if (r == CL_ORDER_DROP) {
		ctx->drops[CL_DROP_ORDER]++;
		return reject(ctx, now_ms, CL_DROP_ORDER);
	}
	if (r == CL_ORDER_RESTART)
		ctx->restarts++;
	for (s = 0; s < CL_SLOT_COUNT; s++) {
		ctx->last_present[s] = vals.present[s];
		if (vals.present[s]) {
			ctx->refreshed[s] = 1;
			ctx->refresh_ms[s] = now_ms;
		}
	}
	if (vals.present[CL_SLOT_V])
		ctx->held.speed_kmh10 = vals.speed_kmh10;
	if (vals.present[CL_SLOT_AX])
		ctx->held.ax_cms2 = vals.ax_cms2;
	if (vals.present[CL_SLOT_STEER])
		ctx->held.steer_d10 = vals.steer_d10;
	if (vals.present[CL_SLOT_GEAR])
		ctx->held.gear = vals.gear;
	if (vals.present[CL_SLOT_HAZARD])
		ctx->held.hazard = vals.hazard;
	if (vals.present[CL_SLOT_CTL_V])
		ctx->held.ctl_kmh10 = vals.ctl_kmh10;
	keep_extension(ctx, now_ms, &vals);
	ctx->have_last = 1;
	ctx->last_ms = now_ms;
	ctx->last_seq = seq;
	ctx->last_mono_ns = mono_ns;
	ctx->accepted++;
	view(ctx, now_ms);
	return CL_FEED_OK;
}

int cl_feed_step(cl_step *ctx, uint64_t now_ms, const unsigned char *buf, size_t len)
{
	return take(ctx, now_ms, NULL, buf, len);
}

int cl_feed_step_live(cl_step *ctx, uint64_t now_ms, uint64_t from, const unsigned char *buf, size_t len)
{
	return take(ctx, now_ms, &from, buf, len);
}

void cl_tick(cl_step *ctx, uint64_t now_ms)
{
	(void)advance(ctx, now_ms);
}

uint64_t cl_step_since_accepted(const cl_step *ctx)
{
	return ctx->have_last ? since(ctx->now_ms, ctx->last_ms) : CL_STEP_NEVER;
}

uint64_t cl_step_since_rejected(const cl_step *ctx)
{
	return ctx->have_rejected ? since(ctx->now_ms, ctx->rejected_ms) : CL_STEP_NEVER;
}
