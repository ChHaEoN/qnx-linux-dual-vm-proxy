/*
 * cl_backup.c -- the cluster's backup source, portable: the QCB1 decode and the receiver (sdv/cluster; the layout
 * and the rules are in cl_backup.h).
 *
 * Plain C99, integers only. The bytes are read one by one, so the host's byte order and alignment do not matter.
 */
#include <string.h>

#include "cl_backup.h"

static uint32_t rd32(const unsigned char *p)
{
	return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

static uint64_t rd64(const unsigned char *p)
{
	return (uint64_t)rd32(p) | ((uint64_t)rd32(p + 4) << 32);
}

static int32_t rdi32(const unsigned char *p)
{
	uint32_t u = rd32(p);

	return u <= INT32_MAX ? (int32_t)u : -(int32_t)(UINT32_MAX - u) - 1;
}

static int8_t rdi8(const unsigned char *p)
{
	return (int8_t)(p[0] < 128 ? (int)p[0] : (int)p[0] - 256);
}

/* Tenths of km/h from mm/s: |v| x 36 / 1000, rounded up as the feed's speed is (cl_feed.c), in 64 bits
 * so that INT32_MIN has an absolute value. */
static int32_t kmh10(int32_t v_mms)
{
	int64_t a = v_mms;

	if (a < 0)
		a = -a;
	a = (a * 36 + 999) / 1000;
	return a > CL_SPEED_KMH10_MAX ? CL_SPEED_KMH10_MAX : (int32_t)a;
}

int cl_backup_decode(const unsigned char *buf, size_t len, cl_backup *out)
{
	unsigned flags, age;

	if (len != CL_BACKUP_BYTES)
		return CL_BACKUP_DROP_LENGTH;
	if (memcmp(buf, CL_BACKUP_MAGIC, 4) != 0)
		return CL_BACKUP_DROP_MAGIC;
	if (buf[4] != CL_BACKUP_VERSION)
		return CL_BACKUP_DROP_VERSION;
	flags = buf[5];
	if (flags & CL_BACKUP_F_RESERVED)
		return CL_BACKUP_DROP_FLAGS;
	if (buf[29] != 0 || buf[30] != 0 || buf[31] != 0)
		return CL_BACKUP_DROP_RESERVED;
	if (!(flags & CL_BACKUP_F_SPEED) && rd32(buf + 24) != 0)
		return CL_BACKUP_DROP_ABSENT;
	if (!(flags & CL_BACKUP_F_GEAR) && buf[28] != 0)
		return CL_BACKUP_DROP_ABSENT;
	age = buf[6] | ((unsigned)buf[7] << 8);
	if (flags == 0 && age != 0)
		return CL_BACKUP_DROP_AGE;
	if (rd64(buf + 8) == 0)
		return CL_BACKUP_DROP_SEQ_ZERO;

	out->flags = (uint8_t)flags;
	out->age_ms = (uint16_t)age;
	out->seq = rd64(buf + 8);
	out->mono_ns = rd64(buf + 16);
	out->v_mms = rdi32(buf + 24);
	out->gear = rdi8(buf + 28);
	out->speed_kmh10 = kmh10(out->v_mms);
	return CL_BACKUP_OK;
}

void cl_backup_rx_init(cl_backup_rx *rx)
{
	memset(rx, 0, sizeof *rx);
}

/* The four values at rx->now_ms from the last accepted datagram. The sum of its age and the wait is not formed: the wait
 * may be any 64-bit value. */
static void view(cl_backup_rx *rx)
{
	uint64_t waited = rx->now_ms - rx->last_ms;
	int live = rx->have_last && waited < CL_STALE_MS && rx->last.age_ms < CL_STALE_MS - waited;

	rx->speed_fresh = live && (rx->last.flags & CL_BACKUP_F_SPEED);
	rx->gear_fresh = live && (rx->last.flags & CL_BACKUP_F_GEAR);
	rx->speed_kmh10 = rx->speed_fresh ? rx->last.speed_kmh10 : 0;
	rx->gear = (int8_t)(rx->gear_fresh ? rx->last.gear : 0);
}

/* cl_backup_rx_step, or with live cl_backup_rx_live. */
static int take(cl_backup_rx *rx, uint64_t now_ms, const uint64_t *live, const unsigned char *buf, size_t len)
{
	cl_backup b;
	int r, order = CL_ORDER_NEXT;

	cl_backup_rx_tick(rx, now_ms);
	r = cl_backup_decode(buf, len, &b);
	if (r == CL_BACKUP_OK && live)
		order = cl_run_take(&rx->run, rx->now_ms, *live, b.seq, b.mono_ns);
	else if (r == CL_BACKUP_OK && rx->have_last)
		order = cl_order(rx->last.seq, rx->last.mono_ns, rx->now_ms - rx->last_ms, b.seq, b.mono_ns);
	if (order == CL_ORDER_HELD)
		return CL_BACKUP_HELD;
	if (order == CL_ORDER_DROP)
		r = CL_BACKUP_DROP_ORDER;
	else if (order == CL_ORDER_RESTART)
		rx->restarts++;
	if (r != CL_BACKUP_OK) {
		rx->drops[r]++;
		return r;
	}
	rx->accepted++;
	rx->have_last = 1;
	rx->last_ms = rx->now_ms;
	rx->last = b;
	view(rx);
	return CL_BACKUP_OK;
}

int cl_backup_rx_step(cl_backup_rx *rx, uint64_t now_ms, const unsigned char *buf, size_t len)
{
	return take(rx, now_ms, NULL, buf, len);
}

int cl_backup_rx_live(cl_backup_rx *rx, uint64_t now_ms, uint64_t from, const unsigned char *buf, size_t len)
{
	return take(rx, now_ms, &from, buf, len);
}

void cl_backup_rx_tick(cl_backup_rx *rx, uint64_t now_ms)
{
	if (now_ms > rx->now_ms)
		rx->now_ms = now_ms;
	view(rx);
}
