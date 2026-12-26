/*
 * cl_qm.c -- the QM scene and navigation feed QCQ1, portable: the decode with its drop rules, and the reader's step
 * (sdv/cluster; the layout and the rules are in cl_qm.h).
 *
 * Plain C99, integers only. The bytes are read one by one and only after the bound that covers them, so the host's byte
 * order and alignment do not matter. The Python reference is clqm.py.
 */
#include <string.h>

#include "cl_qm.h"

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

static int16_t rdi16(const unsigned char *p)
{
	unsigned v = rd16(p);

	return (int16_t)(v >= 0x8000u ? -(int)(0xFFFFu - v) - 1 : (int)v);
}

static int32_t rdi32(const unsigned char *p)
{
	uint32_t v = rd32(p);

	return v >= 0x80000000u ? -(int32_t)(0xFFFFFFFFu - v) - 1 : (int32_t)v;
}

static int all_zero(const unsigned char *p, size_t n)
{
	size_t i;

	for (i = 0; i < n; i++)
		if (p[i] != 0)
			return 0;
	return 1;
}

/* The head's fields that exist only with their present bit: where they sit, and which bit. */
static const struct {
	unsigned char off;
	unsigned char len;
	unsigned bit;
} absent_span[] = {
	{ 24, 4, CL_QM_F_MAP },
	{ 28, 4, CL_QM_F_ROUTE },
	{ 32, 16, CL_QM_F_POSE },
	{ 48, 4, CL_QM_F_TURN },
	{ 52, 8, CL_QM_F_REMAIN },
	{ 60, 2, CL_QM_F_ARRIVAL },
	{ 62, 2, CL_QM_F_REMAIN },
	{ 64, 1, CL_QM_F_TURN },
	{ 65, 1, CL_QM_F_LIMIT },
	{ 66, 1, CL_QM_F_STREET },
	{ 68, CL_QM_STREET_MAX, CL_QM_F_STREET },
};

/* The rules between fields: a present bit and the bits it needs. */
static const struct {
	unsigned bit;
	unsigned needs;
} depends[] = {
	{ CL_QM_F_ROUTE, CL_QM_F_MAP },
	{ CL_QM_F_TURN, CL_QM_F_ROUTE },
	{ CL_QM_F_REMAIN, CL_QM_F_ROUTE },
	{ CL_QM_F_ARRIVAL, CL_QM_F_REMAIN },
	{ CL_QM_F_STREET, CL_QM_F_TURN },
	{ CL_QM_F_LIMIT, CL_QM_F_MAP | CL_QM_F_POSE },
};

/* Strict UTF-8 over n bytes: no overlong form, no surrogate, nothing above U+10FFFF, no cut character. */
static int utf8_ok(const unsigned char *p, size_t n)
{
	size_t i = 0;

	while (i < n) {
		unsigned c = p[i];
		size_t extra;
		unsigned lo = 0x80, hi = 0xBF;

		if (c < 0x80) {
			i++;
			continue;
		}
		if (c >= 0xC2 && c <= 0xDF) {
			extra = 1;
		} else if (c >= 0xE0 && c <= 0xEF) {
			extra = 2;
			if (c == 0xE0)
				lo = 0xA0;
			if (c == 0xED)
				hi = 0x9F;
		} else if (c >= 0xF0 && c <= 0xF4) {
			extra = 3;
			if (c == 0xF0)
				lo = 0x90;
			if (c == 0xF4)
				hi = 0x8F;
		} else {
			return 0;
		}
		if (n - i <= extra)
			return 0;
		if (p[i + 1] < lo || p[i + 1] > hi)
			return 0;
		if (extra >= 2 && (p[i + 2] < 0x80 || p[i + 2] > 0xBF))
			return 0;
		if (extra == 3 && (p[i + 3] < 0x80 || p[i + 3] > 0xBF))
			return 0;
		i += extra + 1;
	}
	return 1;
}

/* Rule 9 for a present street name. */
static int street_ok(const unsigned char *buf)
{
	size_t n = buf[66];
	size_t i;

	if (n < 1 || n > CL_QM_STREET_MAX)
		return 0;
	for (i = 0; i < n; i++)
		if (buf[68 + i] < 0x20 || buf[68 + i] == 0x7F)
			return 0;
	if (!utf8_ok(buf + 68, n))
		return 0;
	return all_zero(buf + 68 + n, CL_QM_STREET_MAX - n);
}

/* Rule 8 for the head values that have a range. */
static int head_in_range(const unsigned char *buf, unsigned flags)
{
	if ((flags & CL_QM_F_MAP) && rd32(buf + 24) == 0)
		return 0;
	if ((flags & CL_QM_F_ROUTE) && rd32(buf + 28) == 0)
		return 0;
	if (flags & CL_QM_F_POSE) {
		int32_t x = rdi32(buf + 32);
		int32_t y = rdi32(buf + 36);

		if (x < -CL_QM_XY_ABS_MAX || x > CL_QM_XY_ABS_MAX || y < -CL_QM_XY_ABS_MAX || y > CL_QM_XY_ABS_MAX)
			return 0;
		if (rd16(buf + 40) > CL_QM_HEADING_MAX)
			return 0;
	}
	if ((flags & CL_QM_F_ARRIVAL) && rd16(buf + 60) > CL_QM_ARRIVAL_MAX)
		return 0;
	if ((flags & CL_QM_F_TURN) && (buf[64] < CL_QM_TURN_LEFT || buf[64] > CL_QM_TURN_ARRIVE))
		return 0;
	if ((flags & CL_QM_F_LIMIT) && (buf[65] < 1 || buf[65] > CL_QM_LIMIT_MAX))
		return 0;
	return 1;
}

/* One section as found by the bounds pass: where its body is. */
typedef struct sec {
	unsigned char type;
	unsigned char count;
	uint16_t blen;
	uint16_t age;
	uint16_t zero;
	size_t body;
} sec;

static int obj_ok(const unsigned char *p)
{
	if (p[1] != 0 || p[11] != 0)
		return 0;
	if (rd16(p + 6) > CL_QM_HEADING_MAX)
		return 0;
	return p[8] != 0 && p[9] != 0 && p[10] != 0;
}

static void take_path(cl_qm *q, const sec *s, const unsigned char *buf)
{
	unsigned i;

	q->has_path = 1;
	q->path_age_ms = s->age;
	q->path_count = s->count;
	for (i = 0; i < s->count; i++) {
		q->path_x_cm[i] = rdi16(buf + s->body + 4 * (size_t)i);
		q->path_y_cm[i] = rdi16(buf + s->body + 4 * (size_t)i + 2);
	}
}

static void take_objects(cl_qm *q, const sec *s, const unsigned char *buf)
{
	unsigned i;

	q->has_objects = 1;
	q->obj_age_ms = s->age;
	q->obj_count = s->count;
	for (i = 0; i < s->count; i++) {
		const unsigned char *p = buf + s->body + (size_t)CL_QM_OBJ_BYTES * i;

		q->obj[i].cls = p[0] > CL_QM_CLASS_BICYCLE ? CL_QM_CLASS_OTHER : p[0];
		q->obj[i].x_cm = rdi16(p + 2);
		q->obj[i].y_cm = rdi16(p + 4);
		q->obj[i].heading_cdeg = rd16(p + 6);
		q->obj[i].length_dm = p[8];
		q->obj[i].width_dm = p[9];
		q->obj[i].height_dm = p[10];
	}
}

int cl_qm_decode(const unsigned char *buf, size_t len, cl_qm *out)
{
	static const cl_qm zero_q;
	cl_qm q;
	sec secs[CL_QM_MAX_SECTIONS];
	unsigned flags, nsec, i;
	size_t pos, k;

	if (len < CL_QM_HEAD_BYTES || len > CL_QM_MAX_BYTES)
		return CL_QM_DROP_LENGTH;
	if (memcmp(buf, CL_QM_MAGIC, 4) != 0)
		return CL_QM_DROP_MAGIC;
	if (buf[4] != CL_QM_VERSION)
		return CL_QM_DROP_VERSION;
	flags = rd16(buf + 6);
	if (flags & CL_QM_F_RESERVED)
		return CL_QM_DROP_FLAGS;
	if (buf[67] != 0 || !all_zero(buf + 108, 20))
		return CL_QM_DROP_RESERVED;
	for (k = 0; k < sizeof absent_span / sizeof absent_span[0]; k++)
		if (!(flags & absent_span[k].bit) && !all_zero(buf + absent_span[k].off, absent_span[k].len))
			return CL_QM_DROP_ABSENT;
	nsec = buf[5];
	for (k = 0; k < sizeof depends / sizeof depends[0]; k++)
		if ((flags & depends[k].bit) && (flags & depends[k].needs) != depends[k].needs)
			return CL_QM_DROP_DEPEND;
	if (nsec > 0 && !(flags & CL_QM_F_POSE))
		return CL_QM_DROP_DEPEND;
	if (!head_in_range(buf, flags))
		return CL_QM_DROP_RANGE;
	if ((flags & CL_QM_F_STREET) && !street_ok(buf))
		return CL_QM_DROP_STREET;
	if (rd64(buf + 8) == 0)
		return CL_QM_DROP_SEQ_ZERO;
	if (nsec > CL_QM_MAX_SECTIONS)
		return CL_QM_DROP_SECTIONS;

	/* Rule 12: every section's header and body inside the datagram, each body a multiple of 4. */
	pos = CL_QM_HEAD_BYTES;
	for (i = 0; i < nsec; i++) {
		if (len - pos < 8)
			return CL_QM_DROP_BOUNDS;
		secs[i].type = buf[pos];
		secs[i].count = buf[pos + 1];
		secs[i].blen = rd16(buf + pos + 2);
		secs[i].age = rd16(buf + pos + 4);
		secs[i].zero = rd16(buf + pos + 6);
		pos += 8;
		if ((secs[i].blen & 3u) != 0 || secs[i].blen > len - pos)
			return CL_QM_DROP_BOUNDS;
		secs[i].body = pos;
		pos += secs[i].blen;
	}
	for (i = 0; i < nsec; i++)
		if (secs[i].type <= (i ? secs[i - 1].type : 0))
			return CL_QM_DROP_ORDER_TYPES;
	for (i = 0; i < nsec; i++)
		if (secs[i].zero != 0)
			return CL_QM_DROP_SEC_RESERVED;
	for (i = 0; i < nsec; i++) {
		if (secs[i].type == CL_QM_SEC_PATH &&
		    (secs[i].count < CL_QM_PATH_MIN || secs[i].count > CL_QM_PATH_MAX || secs[i].blen != 4u * secs[i].count))
			return CL_QM_DROP_SEC_COUNT;
		if (secs[i].type == CL_QM_SEC_OBJECTS &&
		    (secs[i].count > CL_QM_OBJ_MAX || secs[i].blen != (unsigned)CL_QM_OBJ_BYTES * secs[i].count))
			return CL_QM_DROP_SEC_COUNT;
	}
	for (i = 0; i < nsec; i++) {
		if (secs[i].type != CL_QM_SEC_OBJECTS)
			continue;
		for (k = 0; k < secs[i].count; k++)
			if (!obj_ok(buf + secs[i].body + CL_QM_OBJ_BYTES * k))
				return CL_QM_DROP_OBJECT;
	}
	if (pos != len)
		return CL_QM_DROP_TRAILING;

	q = zero_q;
	q.flags = (uint16_t)flags;
	q.nsections = (uint8_t)nsec;
	q.seq = rd64(buf + 8);
	q.mono_ns = rd64(buf + 16);
	q.map_id = rd32(buf + 24);
	q.route_id = rd32(buf + 28);
	q.x_cm = rdi32(buf + 32);
	q.y_cm = rdi32(buf + 36);
	q.heading_cdeg = rd16(buf + 40);
	q.speed_cms = rdi16(buf + 42);
	q.car_cms = q.speed_cms;
	q.yaw_mrads = rdi16(buf + 44);
	q.pose_age_ms = rd16(buf + 46);
	q.turn_dist_dm = rd32(buf + 48);
	q.remain_dm = rd32(buf + 52);
	q.remain_s = rd32(buf + 56);
	q.arrival_min = rd16(buf + 60);
	q.remain_age_ms = rd16(buf + 62);
	q.turn = buf[64];
	q.limit_kmh = buf[65];
	q.street_len = buf[66];
	memcpy(q.street, buf + 68, q.street_len);
	for (i = 0; i < nsec; i++) {
		if (secs[i].type == CL_QM_SEC_PATH)
			take_path(&q, &secs[i], buf);
		else if (secs[i].type == CL_QM_SEC_OBJECTS)
			take_objects(&q, &secs[i], buf);
		else if (secs[i].type == CL_QM_SEC_SPEED && secs[i].count == 1 && secs[i].blen == 4 &&
			 rd16(buf + secs[i].body + 2) == 0)
			q.car_cms = rdi16(buf + secs[i].body);
	}
	*out = q;
	return CL_QM_OK;
}

/* ---- the step ----------------------------------------------------------------------------------------------------- */

void cl_qm_init(cl_qm_ctx *ctx)
{
	memset(ctx, 0, sizeof *ctx);
	ctx->run.send_ms = CL_QM_SEND_MS;
}

/* The pose group of the head: everything with the pose's own freshness. */
static void clear_pose_group(cl_qm *v)
{
	v->flags = (uint16_t)(v->flags & ~(CL_QM_F_POSE | CL_QM_F_MAP | CL_QM_F_ROUTE | CL_QM_F_TURN | CL_QM_F_STREET |
					   CL_QM_F_LIMIT));
	v->map_id = 0;
	v->route_id = 0;
	v->x_cm = 0;
	v->y_cm = 0;
	v->heading_cdeg = 0;
	v->speed_cms = 0;
	v->car_cms = 0;
	v->yaw_mrads = 0;
	v->pose_age_ms = 0;
	v->turn_dist_dm = 0;
	v->turn = 0;
	v->limit_kmh = 0;
	v->street_len = 0;
	memset(v->street, 0, sizeof v->street);
}

static void clear_remaining(cl_qm *v)
{
	v->flags = (uint16_t)(v->flags & ~(CL_QM_F_REMAIN | CL_QM_F_ARRIVAL));
	v->remain_dm = 0;
	v->remain_s = 0;
	v->arrival_min = 0;
	v->remain_age_ms = 0;
}

/* The view at now from the last accepted datagram. */
static void view(cl_qm_ctx *ctx, uint64_t now)
{
	cl_qm *v = &ctx->view;
	uint64_t since;
	int fresh;

	ctx->qm_fresh = 0;
	ctx->map_ok = 0;
	if (!ctx->have_last) {
		memset(v, 0, sizeof *v);
		return;
	}
	*v = ctx->last;
	since = now - ctx->last_ms;
	fresh = (v->flags & CL_QM_F_POSE) != 0 && since < CL_QM_FRESH_MS && (uint64_t)v->pose_age_ms + since <= CL_QM_FRESH_MS;
	if (fresh) {
		ctx->qm_fresh = 1;
		ctx->map_ok = (uint8_t)((v->flags & CL_QM_F_MAP) != 0 && ctx->pack_id != 0 && v->map_id == ctx->pack_id);
	} else {
		clear_pose_group(v);
	}
	if ((v->flags & CL_QM_F_REMAIN) && (uint64_t)v->remain_age_ms + since > CL_QM_REMAIN_MS)
		clear_remaining(v);
	if (v->has_path && (uint64_t)v->path_age_ms + since > CL_QM_LIST_MS) {
		v->has_path = 0;
		v->path_age_ms = 0;
		v->path_count = 0;
		memset(v->path_x_cm, 0, sizeof v->path_x_cm);
		memset(v->path_y_cm, 0, sizeof v->path_y_cm);
	}
	if (v->has_objects && (uint64_t)v->obj_age_ms + since > CL_QM_LIST_MS) {
		v->has_objects = 0;
		v->obj_age_ms = 0;
		v->obj_count = 0;
		memset(v->obj, 0, sizeof v->obj);
	}
}

static uint64_t advance(cl_qm_ctx *ctx, uint64_t now_ms)
{
	if (now_ms < ctx->now_ms)
		now_ms = ctx->now_ms;
	ctx->now_ms = now_ms;
	view(ctx, now_ms);
	return now_ms;
}

void cl_qm_set_pack(cl_qm_ctx *ctx, uint32_t map_id)
{
	ctx->pack_id = map_id;
	view(ctx, ctx->now_ms);
}

static int reject(cl_qm_ctx *ctx, uint64_t now, int result)
{
	ctx->drops[result]++;
	ctx->have_rejected = 1;
	ctx->rejected_ms = now;
	return result;
}

/* Take q, accepted at now. */
static int accept(cl_qm_ctx *ctx, uint64_t now, const cl_qm *q)
{
	ctx->last = *q;
	ctx->have_last = 1;
	ctx->last_ms = now;
	ctx->last_seq = q->seq;
	ctx->accepted++;
	view(ctx, now);
	return CL_QM_OK;
}

int cl_qm_step(cl_qm_ctx *ctx, uint64_t now_ms, const unsigned char *buf, size_t len)
{
	cl_qm q;
	int r;

	now_ms = advance(ctx, now_ms);
	r = cl_qm_decode(buf, len, &q);
	if (r != CL_QM_OK)
		return reject(ctx, now_ms, r);
	if (ctx->have_last && q.seq <= ctx->last_seq) {
		if (now_ms - ctx->last_ms < CL_QM_RESTART_MS)
			return reject(ctx, now_ms, CL_QM_DROP_SEQ_ORDER);
		ctx->restarts++;
	}
	return accept(ctx, now_ms, &q);
}

int cl_qm_step_live(cl_qm_ctx *ctx, uint64_t now_ms, uint64_t from, const unsigned char *buf, size_t len)
{
	const uint64_t followed = ctx->run.from;
	cl_qm q;
	int r;

	now_ms = advance(ctx, now_ms);
	r = cl_qm_decode(buf, len, &q);
	if (r != CL_QM_OK)
		return reject(ctx, now_ms, r);
	r = cl_run_take(&ctx->run, now_ms, from, q.seq, q.mono_ns);
	if (r == CL_ORDER_HELD)
		return CL_QM_STEP_HELD;
	if (r == CL_ORDER_DROP) {
		if (from != followed)
			ctx->others_since++;
		return reject(ctx, now_ms, CL_QM_DROP_SEQ_ORDER);
	}
	if (r == CL_ORDER_RESTART)
		ctx->restarts++;
	if (from == followed)
		ctx->others += ctx->others_since;	/* the one followed had not ended: those were a second one's */
	ctx->others_since = 0;
	return accept(ctx, now_ms, &q);
}

void cl_qm_tick(cl_qm_ctx *ctx, uint64_t now_ms)
{
	(void)advance(ctx, now_ms);
}

uint64_t cl_qm_since_accepted(const cl_qm_ctx *ctx)
{
	return ctx->have_last ? ctx->now_ms - ctx->last_ms : CL_QM_NEVER;
}

uint64_t cl_qm_since_rejected(const cl_qm_ctx *ctx)
{
	return ctx->have_rejected ? ctx->now_ms - ctx->rejected_ms : CL_QM_NEVER;
}
