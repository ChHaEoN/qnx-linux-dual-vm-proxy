/*
 * cl_feed.c -- the cluster feed v1, portable: the decode and its drop rules, and the display units (sdv/cluster;
 * the project's local design notes, not in this tree; the layout and the rules are in cl_feed.h).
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
	f.gear = (int8_t)(buf[40] < 128 ? (int)buf[40] : (int)buf[40] - 256);
	f.hazard = buf[41];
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

void cl_state_from_feed(const cl_feed *feed, cl_state *vals)
{
	int periodic_ok = feed->age_ms <= CL_FEED_AGE_MAX_MS;
	int s;

	memset(vals, 0, sizeof *vals);
	for (s = 0; s < CL_SLOT_COUNT; s++)
		vals->present[s] = (uint8_t)(((feed->flags >> s) & 1u) && (s == CL_SLOT_HAZARD || periodic_ok));
	if (vals->present[CL_SLOT_V])
		vals->speed_kmh10 = clamp_out(lrintf(fabsf(clamp_in(feed->v)) * 36.0f), 0, CL_SPEED_KMH10_MAX);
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
