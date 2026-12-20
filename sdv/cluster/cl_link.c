/*
 * cl_link.c -- the cluster link, portable (sdv/cluster; the rules are in cl_link.h).
 *
 * Plain C99, integers only, with the compiler's __atomic builtins for the shmem form's counter, all behind the LINK_*
 * macros below. Every byte of the record is read and written by shifts, so the code holds on any byte order; the
 * counter alone is a native uint64_t. It reads no clock and opens nothing.
 *
 * Two test hooks, empty unless a build defines them (only the tests' driver does): CL_LINK_READ_HOOK(region) between the
 * reader's copy of the record and its second read of the counter, and CL_LINK_WRITE_HOOK(region) in the middle of the
 * writer's record, so that a test can make the counter move under a read, or read under a write.
 */
#include <string.h>

#include "cl_link.h"

#ifndef CL_LINK_READ_HOOK
#define CL_LINK_READ_HOOK(region) ((void)0)
#endif
#ifndef CL_LINK_WRITE_HOOK
#define CL_LINK_WRITE_HOOK(region) ((void)0)
#endif

/* The counter's ordering: the sequence lock's acquire and release, and nothing else of the memory model. */
#define LINK_LOAD_ACQUIRE(p) __atomic_load_n((p), __ATOMIC_ACQUIRE)
#define LINK_LOAD_RELAXED(p) __atomic_load_n((p), __ATOMIC_RELAXED)
#define LINK_STORE_RELAXED(p, v) __atomic_store_n((p), (v), __ATOMIC_RELAXED)
#define LINK_STORE_RELEASE(p, v) __atomic_store_n((p), (v), __ATOMIC_RELEASE)
#define LINK_FENCE_ACQUIRE() __atomic_thread_fence(__ATOMIC_ACQUIRE)
#define LINK_FENCE_RELEASE() __atomic_thread_fence(__ATOMIC_RELEASE)

#define LINK_HALF 36			/* the writer's test hook comes after this many bytes of the record */

static uint32_t rd_u32(const unsigned char *p)
{
	return (uint32_t)p[0] | (uint32_t)p[1] << 8 | (uint32_t)p[2] << 16 | (uint32_t)p[3] << 24;
}

/* Two's complement from the bits, with no implementation-defined conversion. */
static int32_t rd_i32(const unsigned char *p)
{
	uint32_t u = rd_u32(p);

	if (u < 0x80000000u)
		return (int32_t)u;
	return -(int32_t)(~u) - 1;
}

static uint64_t rd_u64(const unsigned char *p)
{
	return (uint64_t)rd_u32(p) | (uint64_t)rd_u32(p + 4) << 32;
}

static void wr_u32(unsigned char *p, uint32_t v)
{
	int i;

	for (i = 0; i < 4; i++)
		p[i] = (unsigned char)(v >> (8 * i));
}

static void wr_u64(unsigned char *p, uint64_t v)
{
	int i;

	for (i = 0; i < 8; i++)
		p[i] = (unsigned char)((v >> (8u * i)) & 0xffu);
}

static int within(int32_t v, int32_t lo, int32_t hi)
{
	return v >= lo && v <= hi;
}

void cl_link_encode(unsigned char out[CL_LINK_BYTES], const cl_link_rec *rec)
{
	const cl_state *st = &rec->state;
	unsigned present = 0, fresh = 0;
	int s;

	memset(out, 0, CL_LINK_BYTES);
	memcpy(out + CL_LINK_O_MAGIC, CL_LINK_MAGIC, 4);
	out[CL_LINK_O_VERSION] = CL_LINK_VERSION;
	out[CL_LINK_O_MODE] = st->mode;
	for (s = 0; s < CL_SLOT_COUNT; s++) {
		if (st->present[s])
			present |= 1u << s;
		if (st->fresh[s])
			fresh |= 1u << s;
	}
	out[CL_LINK_O_PRESENT] = (unsigned char)present;
	out[CL_LINK_O_FRESH] = (unsigned char)fresh;
	wr_u64(out + CL_LINK_O_SEQ, rec->seq);
	wr_u64(out + CL_LINK_O_MONO, rec->mono_ms);
	wr_u32(out + CL_LINK_O_SPEED, (uint32_t)st->speed_kmh10);
	wr_u32(out + CL_LINK_O_CTL, (uint32_t)st->ctl_kmh10);
	wr_u32(out + CL_LINK_O_AX, (uint32_t)st->ax_cms2);
	wr_u32(out + CL_LINK_O_STEER, (uint32_t)st->steer_d10);
	wr_u32(out + CL_LINK_O_NEEDLE, (uint32_t)st->needle_kmh10);
	out[CL_LINK_O_GEAR] = (unsigned char)st->gear;
	out[CL_LINK_O_HAZARD] = st->hazard;
}

/* The refusal rules, in cl_link.h's order: the first one the bytes break, or CL_LINK_OK. */
static int check(const unsigned char *b, size_t len)
{
	size_t i;

	if (len != CL_LINK_BYTES)
		return CL_LINK_BAD_LENGTH;
	if (memcmp(b + CL_LINK_O_MAGIC, CL_LINK_MAGIC, 4) != 0)
		return CL_LINK_BAD_MAGIC;
	if (b[CL_LINK_O_VERSION] != CL_LINK_VERSION)
		return CL_LINK_BAD_VERSION;
	if (b[CL_LINK_O_MODE] > CL_MODE_LIVE)
		return CL_LINK_BAD_MODE;
	if ((b[CL_LINK_O_PRESENT] & 0xC0u) || (b[CL_LINK_O_FRESH] & 0xC0u))
		return CL_LINK_BAD_BITS;
	for (i = CL_LINK_O_RESERVED; i < CL_LINK_BYTES; i++)
		if (b[i] != 0)
			return CL_LINK_BAD_RESERVED;
	if (!within(rd_i32(b + CL_LINK_O_SPEED), 0, CL_SPEED_KMH10_MAX))
		return CL_LINK_BAD_RANGE;
	if (!within(rd_i32(b + CL_LINK_O_CTL), 0, CL_CTL_KMH10_MAX))
		return CL_LINK_BAD_RANGE;
	if (!within(rd_i32(b + CL_LINK_O_AX), -CL_AX_CMS2_ABS_MAX, CL_AX_CMS2_ABS_MAX))
		return CL_LINK_BAD_RANGE;
	if (!within(rd_i32(b + CL_LINK_O_STEER), -CL_STEER_D10_ABS_MAX, CL_STEER_D10_ABS_MAX))
		return CL_LINK_BAD_RANGE;
	if (!within(rd_i32(b + CL_LINK_O_NEEDLE), 0, CL_SPEED_KMH10_MAX))
		return CL_LINK_BAD_NEEDLE;
	if (b[CL_LINK_O_HAZARD] > 1u)
		return CL_LINK_BAD_HAZARD;
	return CL_LINK_OK;
}

int cl_link_decode(const unsigned char *buf, size_t len, cl_link_rec *rec)
{
	cl_state *st = &rec->state;
	unsigned gear;
	int code, s;

	code = check(buf, len);
	if (code != CL_LINK_OK)
		return code;
	memset(rec, 0, sizeof *rec);
	for (s = 0; s < CL_SLOT_COUNT; s++) {
		st->present[s] = (uint8_t)((buf[CL_LINK_O_PRESENT] >> s) & 1u);
		st->fresh[s] = (uint8_t)((buf[CL_LINK_O_FRESH] >> s) & 1u);
	}
	st->mode = buf[CL_LINK_O_MODE];
	st->speed_kmh10 = rd_i32(buf + CL_LINK_O_SPEED);
	st->ctl_kmh10 = rd_i32(buf + CL_LINK_O_CTL);
	st->ax_cms2 = rd_i32(buf + CL_LINK_O_AX);
	st->steer_d10 = rd_i32(buf + CL_LINK_O_STEER);
	st->needle_kmh10 = rd_i32(buf + CL_LINK_O_NEEDLE);
	gear = buf[CL_LINK_O_GEAR];
	st->gear = (int8_t)(gear < 128u ? (int)gear : (int)gear - 256);
	st->hazard = buf[CL_LINK_O_HAZARD];
	rec->seq = rd_u64(buf + CL_LINK_O_SEQ);
	rec->mono_ms = rd_u64(buf + CL_LINK_O_MONO);
	return CL_LINK_OK;
}

void cl_link_shm_publish(void *region, const cl_state *st, uint64_t mono_ms)
{
	volatile uint64_t *ctr = (volatile uint64_t *)region;
	volatile unsigned char *rec = (volatile unsigned char *)region + CL_LINK_SHM_RECORD;
	unsigned char buf[CL_LINK_BYTES];
	cl_link_rec r;
	uint64_t even;
	size_t i;

	even = (LINK_LOAD_RELAXED(ctr) | 1u) + 1u;	/* the next even value, from an odd counter too */
	r.state = *st;
	r.seq = even;
	r.mono_ms = mono_ms;
	cl_link_encode(buf, &r);
	LINK_STORE_RELAXED(ctr, even - 1u);
	LINK_FENCE_RELEASE();
	for (i = 0; i < LINK_HALF; i++)
		rec[i] = buf[i];
	CL_LINK_WRITE_HOOK(region);
	for (i = LINK_HALF; i < CL_LINK_BYTES; i++)
		rec[i] = buf[i];
	LINK_STORE_RELEASE(ctr, even);
}

void cl_link_rx_init(cl_link_rx *rx)
{
	memset(rx, 0, sizeof *rx);
}

/* Bring the link to now_ms: an earlier one is taken at the latest seen. */
static void advance(cl_link_rx *rx, uint64_t now_ms)
{
	if (now_ms > rx->now_ms)
		rx->now_ms = now_ms;
}

/* The stale rule: the last accepted state while it is younger than CL_LINK_STALE_MS, else the zeroed cl_state. */
static void view(cl_link_rx *rx)
{
	if (rx->have_last && rx->now_ms - rx->last_ms < CL_LINK_STALE_MS)
		rx->state = rx->held.state;
	else
		memset(&rx->state, 0, sizeof rx->state);
}

/* An outcome other than an acceptance: counted, and nothing else changes. */
static int count(cl_link_rx *rx, int code)
{
	rx->counts[code]++;
	view(rx);
	return code;
}

static int accept(cl_link_rx *rx, const cl_link_rec *r)
{
	rx->held = *r;
	rx->have_last = 1;
	rx->last_ms = rx->now_ms;
	rx->accepted++;
	view(rx);
	return CL_LINK_OK;
}

int cl_link_rx_udp(cl_link_rx *rx, uint64_t now_ms, const unsigned char *buf, size_t len)
{
	cl_link_rec r;
	int code;

	advance(rx, now_ms);
	code = cl_link_decode(buf, len, &r);
	if (code != CL_LINK_OK)
		return count(rx, code);
	if (rx->have_last && r.seq <= rx->held.seq) {
		if (rx->now_ms - rx->last_ms < CL_LINK_RESTART_MS)
			return count(rx, CL_LINK_ORDER);
		rx->restarts++;
	}
	return accept(rx, &r);
}

int cl_link_rx_shm(cl_link_rx *rx, uint64_t now_ms, const void *region)
{
	const volatile uint64_t *ctr = (const volatile uint64_t *)region;
	const volatile unsigned char *src = (const volatile unsigned char *)region + CL_LINK_SHM_RECORD;
	unsigned char copy[CL_LINK_BYTES];
	cl_link_rec r;
	uint64_t c1, c2;
	size_t i;
	int code;

	advance(rx, now_ms);
	c1 = LINK_LOAD_ACQUIRE(ctr);
	if (c1 & 1u)
		return count(rx, CL_LINK_BUSY);
	for (i = 0; i < CL_LINK_BYTES; i++)
		copy[i] = src[i];
	CL_LINK_READ_HOOK(region);
	LINK_FENCE_ACQUIRE();
	c2 = LINK_LOAD_RELAXED(ctr);
	if (c1 != c2)
		return count(rx, CL_LINK_TORN);
	if (!rx->have_counter) {		/* a receiver just set up: the counter it finds is seen, not drawn */
		rx->have_counter = 1;
		rx->last_counter = c1;
		return count(rx, CL_LINK_SAME);
	}
	if (c1 == rx->last_counter)
		return count(rx, CL_LINK_SAME);
	rx->last_counter = c1;
	code = cl_link_decode(copy, sizeof copy, &r);
	if (code != CL_LINK_OK)
		return count(rx, code);
	if (r.seq != c1)
		return count(rx, CL_LINK_SEQ);
	return accept(rx, &r);
}

void cl_link_rx_tick(cl_link_rx *rx, uint64_t now_ms)
{
	advance(rx, now_ms);
	view(rx);
}
