/*
 * cl_step.c -- the cluster's feed step, portable (sdv/cluster; the project's local design notes, not in this
 * tree; the rules are in cl_step.h).
 *
 * Plain C99, integers only. The decode and the display units are cl_feed.c's; this file keeps the stream's state:
 * the order rule, each slot's last value and refresh time, the mode and the needle. It reads no clock.
 */
#include <string.h>

#include "cl_step.h"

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

/* The needle's rule, one ms at a time: the distance over CL_NEEDLE_EASE_MS, truncated toward zero, at least 1. The loop
 * ends at the target, which it reaches within 300 ms from anywhere in the display range. */
static int32_t ease(int32_t pos, int32_t target, uint64_t ms)
{
	while (ms > 0 && pos != target) {
		int32_t d = target - pos;
		int32_t s = d / CL_NEEDLE_EASE_MS;

		if (s == 0)
			s = d > 0 ? 1 : -1;
		pos += s;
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
	else if (!was_shown)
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

int cl_feed_step(cl_step *ctx, uint64_t now_ms, const unsigned char *buf, size_t len)
{
	cl_state vals;
	uint64_t seq;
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
		cl_state_from_feed2(&feed2, &vals);
	} else {
		cl_feed feed;

		r = cl_feed_decode(buf, len, &feed);
		if (r != CL_FEED_OK) {
			ctx->drops[r]++;
			return reject(ctx, now_ms, r);
		}
		seq = feed.seq;
		cl_state_from_feed(&feed, &vals);
	}
	if (ctx->have_last && seq <= ctx->last_seq) {
		if (since(now_ms, ctx->last_ms) < CL_RESTART_MS) {
			ctx->drops[CL_DROP_ORDER]++;
			return reject(ctx, now_ms, CL_DROP_ORDER);
		}
		ctx->restarts++;
	}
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
	ctx->accepted++;
	view(ctx, now_ms);
	return CL_FEED_OK;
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
