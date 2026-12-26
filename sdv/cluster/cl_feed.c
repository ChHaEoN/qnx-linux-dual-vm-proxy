/*
 * cl_feed.c -- the cluster feed v1 and v2, portable: each decode and its drop rules, and the display units
 * (sdv/cluster; the project's local design notes, not in this tree; the layouts and the rules are in cl_feed.h).
 *
 * Plain C99 with libm. The bytes are read one by one, so the host's byte order and alignment do not matter, and an
 * f32 is assembled as bits and copied into a float. The only float work is each conversion's one product, which
 * lrintf rounds at once, so nothing follows it that a fused multiply-add could change; the build still takes
 * -ffp-contract=off, as the monitor's does. The Python reference is clfeed.py.
 */
#include <math.h>
#include <string.h>

#include "cl_feed.h"

/* Each slot's bytes in the datagram, by slot index (CL_SLOT_*). */
static const unsigned char slot_off[CL_SLOT_COUNT] = { 24, 28, 32, 40, 41, 36 };
static const unsigned char slot_len[CL_SLOT_COUNT] = { 4, 4, 4, 1, 1, 4 };

/* The four f32 slots, in byte order: v, a_x, steer, ctl_v. */
static const unsigned char f32_off[4] = { 24, 28, 32, 36 };
static const unsigned char f32_flag[4] = { CL_F_V, CL_F_AX, CL_F_STEER, CL_F_CTL_V };

/* v2: each slot's bytes by flag bit, v1's six slots and then the extension family (CL_XSLOT_*). */
#define SLOTS2 (CL_SLOT_COUNT + CL_XSLOT_COUNT)
static const unsigned char slot2_off[SLOTS2] = { 24, 28, 32, 64, 65, 36, 40, 48, 52, 56, 44, 66, 67, 62 };
static const unsigned char slot2_len[SLOTS2] = { 4, 4, 4, 1, 1, 4, 4, 4, 4, 4, 4, 1, 1, 2 };

/* v2's six f32 slots, in byte order: v, a_x, steer, ctl_v, a_y, the temperature. */
static const unsigned char f32_2_off[6] = { 24, 28, 32, 36, 40, 44 };
static const uint16_t f32_2_flag[6] = { CL_F_V, CL_F_AX, CL_F_STEER, CL_F_CTL_V, CL_F2_AY, CL_F2_TEMP };

static uint16_t rd16(const unsigned char *p)
{
	return (uint16_t)(p[0] | ((unsigned)p[1] << 8));
}

static uint32_t rd32(const unsigned char *p)
{
	return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

static uint64_t rd64(const unsigned char *p)
{
	return (uint64_t)rd32(p) | ((uint64_t)rd32(p + 4) << 32);
}

static float rdf32(const unsigned char *p)
{
	uint32_t b = rd32(p);
	float f;

	memcpy(&f, &b, sizeof f);
	return f;
}

static int8_t rdi8(const unsigned char *p)
{
	return (int8_t)(p[0] < 128 ? (int)p[0] : (int)p[0] - 256);
}

static int all_zero(const unsigned char *p, size_t n)
{
	size_t i;

	for (i = 0; i < n; i++)
		if (p[i] != 0)
			return 0;
	return 1;
}

int cl_feed_decode(const unsigned char *buf, size_t len, cl_feed *feed)
{
	cl_feed f;
	unsigned flags;
	int s;

	if (len != CL_FEED_BYTES)
		return CL_DROP_LENGTH;
	if (memcmp(buf, CL_FEED_MAGIC, 4) != 0)
		return CL_DROP_MAGIC;
	if (buf[4] != CL_FEED_VERSION)
		return CL_DROP_VERSION;
	flags = buf[5];
	if (flags & CL_F_RESERVED)
		return CL_DROP_FLAGS;
	if (!all_zero(buf + 42, 6))
		return CL_DROP_RESERVED;
	for (s = 0; s < CL_SLOT_COUNT; s++)
		if (!(flags & (1u << s)) && !all_zero(buf + slot_off[s], slot_len[s]))
			return CL_DROP_ABSENT;
	if (!(flags & CL_F_PERIODIC) && rd16(buf + 6) != 0)
		return CL_DROP_AGE;
	for (s = 0; s < 4; s++)
		if ((flags & f32_flag[s]) && (rd32(buf + f32_off[s]) & 0x7F800000u) == 0x7F800000u)
			return CL_DROP_NONFINITE;
	if ((flags & CL_F_HAZARD) && buf[41] > 1)
		return CL_DROP_HAZARD;
	if (rd64(buf + 8) == 0)
		return CL_DROP_SEQ_ZERO;

	f.flags = (uint8_t)flags;
	f.age_ms = rd16(buf + 6);
	f.seq = rd64(buf + 8);
	f.mono_ns = rd64(buf + 16);
	f.v = rdf32(buf + 24);
	f.a_x = rdf32(buf + 28);
	f.steer = rdf32(buf + 32);
	f.ctl_v = rdf32(buf + 36);
	f.gear = rdi8(buf + 40);
	f.hazard = buf[41];
	*feed = f;
	return CL_FEED_OK;
}

int cl_feed2_decode(const unsigned char *buf, size_t len, cl_feed2 *feed)
{
	cl_feed2 f;
	unsigned flags;
	int s;

	if (len != CL_FEED2_BYTES)
		return CL_DROP2_LENGTH;
	if (memcmp(buf, CL_FEED2_MAGIC, 4) != 0)
		return CL_DROP2_MAGIC;
	if (buf[4] != CL_FEED2_VERSION)
		return CL_DROP2_VERSION;
	flags = rd16(buf + 6);
	if (flags & CL_F2_RESERVED)
		return CL_DROP2_FLAGS;
	if (buf[5] != 0 || !all_zero(buf + 68, 28))
		return CL_DROP2_RESERVED;
	for (s = 0; s < SLOTS2; s++)
		if (!(flags & (1u << s)) && !all_zero(buf + slot2_off[s], slot2_len[s]))
			return CL_DROP2_ABSENT;
	if (!(flags & CL_F2_FAST) && rd16(buf + 60) != 0)
		return CL_DROP2_AGE;
	for (s = 0; s < 6; s++)
		if ((flags & f32_2_flag[s]) && (rd32(buf + f32_2_off[s]) & 0x7F800000u) == 0x7F800000u)
			return CL_DROP2_NONFINITE;
	if (buf[65] > 1)
		return CL_DROP2_HAZARD;
	if (rd64(buf + 8) == 0)
		return CL_DROP2_SEQ_ZERO;
	if (buf[66] > CL_ENGAGE_ENDING)
		return CL_DROP2_ENGAGE;
	if (buf[67] > CL_TAKEOVER_LEVEL_MAX)
		return CL_DROP2_TAKEOVER;
	if ((flags & CL_F2_TAKEOVER_LEFT) && !(flags & CL_F2_TAKEOVER))
		return CL_DROP2_LEFT;

	f.flags = (uint16_t)flags;
	f.v1.flags = (uint8_t)(flags & 0x3Fu);
	f.v1.age_ms = rd16(buf + 60);
	f.v1.seq = rd64(buf + 8);
	f.v1.mono_ns = rd64(buf + 16);
	f.v1.v = rdf32(buf + 24);
	f.v1.a_x = rdf32(buf + 28);
	f.v1.steer = rdf32(buf + 32);
	f.v1.ctl_v = rdf32(buf + 36);
	f.v1.gear = rdi8(buf + 64);
	f.v1.hazard = buf[65];
	f.a_y = rdf32(buf + 40);
	f.temp = rdf32(buf + 44);
	f.odo_m = rd32(buf + 48);
	f.trip_m = rd32(buf + 52);
	f.range_m = rd32(buf + 56);
	f.takeover_left_ms = rd16(buf + 62);
	f.engage = buf[66];
	f.takeover = buf[67];
	*feed = f;
	return CL_FEED_OK;
}

/* The input clamp: x within [-CL_IN_ABS_MAX, CL_IN_ABS_MAX], in its own unit, before the product. */
static float clamp_in(float x)
{
	if (x > CL_IN_ABS_MAX)
		return CL_IN_ABS_MAX;
	if (x < -CL_IN_ABS_MAX)
		return -CL_IN_ABS_MAX;
	return x;
}

/* The display clamp. */
static int32_t clamp_out(long r, long lo, long hi)
{
	if (r < lo)
		return (int32_t)lo;
	if (r > hi)
		return (int32_t)hi;
	return (int32_t)r;
}

/* The speed in tenths of km/h, rounded up, so that no display shows less than was received (UN R39, 5.4). A binary32
 * stands for every number that rounds to it, so the one next below it, toward zero, is the one rounded up: 50 km/h
 * comes as 13.888889f, a hair above, and is 500. The product is exact in binary64. */
static int32_t speed_up(float v)
{
	return clamp_out((long)ceil((double)nextafterf(fabsf(clamp_in(v)), 0.0f) * 36.0), 0, CL_SPEED_KMH10_MAX);
}

void cl_state_from_feed(const cl_feed *feed, cl_state *vals)
{
	int periodic_ok = feed->age_ms <= CL_FEED_AGE_MAX_MS;
	int s;

	memset(vals, 0, sizeof *vals);
	for (s = 0; s < CL_SLOT_COUNT; s++)
		vals->present[s] = (uint8_t)(((feed->flags >> s) & 1u) && (s == CL_SLOT_HAZARD || periodic_ok));
	if (vals->present[CL_SLOT_V])
		vals->speed_kmh10 = speed_up(feed->v);
	if (vals->present[CL_SLOT_CTL_V])
		vals->ctl_kmh10 = clamp_out(lrintf(fabsf(clamp_in(feed->ctl_v)) * 36.0f), 0, CL_CTL_KMH10_MAX);
	if (vals->present[CL_SLOT_AX])
		vals->ax_cms2 = clamp_out(lrintf(clamp_in(feed->a_x) * 100.0f), -CL_AX_CMS2_ABS_MAX, CL_AX_CMS2_ABS_MAX);
	if (vals->present[CL_SLOT_STEER])
		vals->steer_d10 = clamp_out(lrintf(clamp_in(feed->steer) * 10.0f), -CL_STEER_D10_ABS_MAX, CL_STEER_D10_ABS_MAX);
	if (vals->present[CL_SLOT_GEAR])
		vals->gear = feed->gear;
	if (vals->present[CL_SLOT_HAZARD])
		vals->hazard = feed->hazard;
	for (s = 0; s < CL_SLOT_COUNT; s++)
		vals->fresh[s] = vals->present[s];
	vals->needle_kmh10 = vals->speed_kmh10;
	vals->mode = CL_MODE_LIVE;
}

/* A u32 over a display unit, truncated, and clamped to its display range's end. */
static int32_t whole(uint32_t x, uint32_t unit, uint32_t hi)
{
	x /= unit;
	return (int32_t)(x > hi ? hi : x);
}

void cl_state_from_feed2(const cl_feed2 *feed, cl_state *vals)
{
	unsigned flags = feed->flags;
	int s;

	cl_state_from_feed(&feed->v1, vals);
	if (feed->v1.age_ms > CL_FEED_AGE_MAX_MS)
		flags &= ~(unsigned)CL_F2_FAST;
	for (s = 0; s < CL_XSLOT_COUNT; s++)
		vals->xpresent[s] = vals->xfresh[s] = (uint8_t)((flags >> (CL_SLOT_COUNT + s)) & 1u);
	if (flags & CL_F2_AY)
		vals->ay_cms2 = clamp_out(lrintf(clamp_in(feed->a_y) * 100.0f), -CL_AY_CMS2_ABS_MAX,
					  CL_AY_CMS2_ABS_MAX);
	if (flags & CL_F2_TEMP)
		vals->temp_c = clamp_out(lrintf(clamp_in(feed->temp)), -CL_TEMP_C_ABS_MAX, CL_TEMP_C_ABS_MAX);
	/* An absent integer slot's field is 0, so only the backstop's slots need their flag here. */
	vals->odo_km = whole(feed->odo_m, 1000, CL_ODO_KM_MAX);
	vals->trip_hm = whole(feed->trip_m, 100, CL_TRIP_HM_MAX);
	vals->range_km = whole(feed->range_m, 1000, CL_RANGE_KM_MAX);
	if (flags & CL_F2_ENGAGE)
		vals->engage = feed->engage;
	if (flags & CL_F2_TAKEOVER)
		vals->takeover = feed->takeover;
	if (flags & CL_F2_TAKEOVER_LEFT)
		vals->takeover_s = whole(feed->takeover_left_ms, 1000, CL_TAKEOVER_S_MAX);
}
