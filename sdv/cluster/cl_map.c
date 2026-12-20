/*
 * cl_map.c -- the QM feed's static map pack QCM1, portable: the check of a whole file and the typed reads (sdv/cluster;
 * the layout and the refusals are in cl_map.h).
 *
 * Plain C99, integers only. The bytes are read one by one and only after the bound that covers them. Sizes are summed in
 * uint64_t, so no count can overflow. The Python reference is clmap.py.
 */
#include <string.h>

#include "cl_map.h"

static uint16_t rd16(const unsigned char *p)
{
	return (uint16_t)(p[0] | ((unsigned)p[1] << 8));
}

static uint32_t rd32(const unsigned char *p)
{
	return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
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

static uint32_t fnv1a(const unsigned char *p, size_t n)
{
	uint32_t h = 2166136261u;
	size_t i;

	for (i = 0; i < n; i++) {
		h ^= p[i];
		h *= 16777619u;
	}
	return h;
}

/* first + count <= total, with no overflow. */
static int span_ok(uint64_t first, uint64_t count, uint64_t total)
{
	return first <= total && count <= total - first;
}

static int lines_ok(const cl_map *m)
{
	uint32_t i;

	for (i = 0; i < m->n_lines; i++) {
		const unsigned char *p = m->bytes + m->off_lines + (size_t)CL_MAP_LINE_BYTES * i;

		if (rd16(p + 4) < 2 || !span_ok(rd32(p), rd16(p + 4), m->n_points))
			return 0;
		if (p[6] < CL_MAP_KIND_EDGE || p[6] > CL_MAP_KIND_JUNCTION || p[7] != 0)
			return 0;
	}
	return 1;
}

static int buildings_ok(const cl_map *m)
{
	uint32_t i;

	for (i = 0; i < m->n_buildings; i++) {
		const unsigned char *p = m->bytes + m->off_buildings + (size_t)CL_MAP_BUILDING_BYTES * i;

		if (rd16(p + 4) < 3 || !span_ok(rd32(p), rd16(p + 4), m->n_points))
			return 0;
	}
	return 1;
}

static int lanes_ok(const cl_map *m)
{
	uint32_t i;
	uint32_t prev = 0;

	for (i = 0; i < m->n_lanes; i++) {
		const unsigned char *p = m->bytes + m->off_lanes + (size_t)CL_MAP_LANE_BYTES * i;
		uint32_t id = rd32(p);

		if (i > 0 && id <= prev)
			return 0;
		prev = id;
		if (rd16(p + 8) < 2 || !span_ok(rd32(p + 4), rd16(p + 8), m->n_points))
			return 0;
		if (p[10] > 3 || p[11] > CL_MAP_LIMIT_MAX)
			return 0;
		if (!span_ok(rd32(p + 16), p[20], m->text_bytes) || !all_zero(p + 21, 3))
			return 0;
		if (!span_ok(rd32(p + 24), rd16(p + 28), m->n_succ) || rd16(p + 30) != 0)
			return 0;
	}
	return 1;
}

static int succ_ok(const cl_map *m)
{
	uint32_t i;

	for (i = 0; i < m->n_succ; i++)
		if (rd32(m->bytes + m->off_succ + (size_t)CL_MAP_SUCC_BYTES * i) >= m->n_lanes)
			return 0;
	return 1;
}

int cl_map_open(const unsigned char *bytes, size_t len, cl_map *out)
{
	cl_map m;
	uint64_t pos;
	uint64_t size;

	if (len < CL_MAP_HEAD_BYTES || len > CL_MAP_MAX_BYTES)
		return CL_MAP_REFUSE_SIZE;
	if (memcmp(bytes, CL_MAP_MAGIC, 4) != 0)
		return CL_MAP_REFUSE_MAGIC;
	if (bytes[4] != CL_MAP_VERSION)
		return CL_MAP_REFUSE_VERSION;
	if (!all_zero(bytes + 5, 3) || !all_zero(bytes + 48, 16))
		return CL_MAP_REFUSE_RESERVED;
	m.map_id = rd32(bytes + 8);
	if (m.map_id == 0)
		return CL_MAP_REFUSE_MAP_ID;
	if (rd32(bytes + 12) != len)
		return CL_MAP_REFUSE_LENGTH;
	m.bytes = bytes;
	m.len = len;
	m.n_lines = rd32(bytes + 20);
	m.n_points = rd32(bytes + 24);
	m.n_lanes = rd32(bytes + 28);
	m.n_succ = rd32(bytes + 32);
	m.n_buildings = rd32(bytes + 36);
	m.text_bytes = rd32(bytes + 40);
	m.credit_len = rd32(bytes + 44);

	pos = CL_MAP_HEAD_BYTES;
	m.off_lines = (size_t)pos;
	size = (uint64_t)m.n_lines * CL_MAP_LINE_BYTES;
	if (size > len - pos)
		return CL_MAP_REFUSE_PARTS;
	pos += size;
	m.off_buildings = (size_t)pos;
	size = (uint64_t)m.n_buildings * CL_MAP_BUILDING_BYTES;
	if (size > len - pos)
		return CL_MAP_REFUSE_PARTS;
	pos += size;
	m.off_lanes = (size_t)pos;
	size = (uint64_t)m.n_lanes * CL_MAP_LANE_BYTES;
	if (size > len - pos)
		return CL_MAP_REFUSE_PARTS;
	pos += size;
	m.off_succ = (size_t)pos;
	size = (uint64_t)m.n_succ * CL_MAP_SUCC_BYTES;
	if (size > len - pos)
		return CL_MAP_REFUSE_PARTS;
	pos += size;
	m.off_points = (size_t)pos;
	size = (uint64_t)m.n_points * CL_MAP_POINT_BYTES;
	if (size > len - pos)
		return CL_MAP_REFUSE_PARTS;
	pos += size;
	m.off_text = (size_t)pos;
	if (m.text_bytes != len - pos)
		return CL_MAP_REFUSE_PARTS;

	if (rd32(bytes + 16) != fnv1a(bytes + CL_MAP_HEAD_BYTES, len - CL_MAP_HEAD_BYTES))
		return CL_MAP_REFUSE_HASH;
	if (m.credit_len < 1 || m.credit_len > m.text_bytes)
		return CL_MAP_REFUSE_CREDIT;
	if (!lines_ok(&m))
		return CL_MAP_REFUSE_LINE;
	if (!buildings_ok(&m))
		return CL_MAP_REFUSE_BUILDING;
	if (!lanes_ok(&m))
		return CL_MAP_REFUSE_LANE;
	if (!succ_ok(&m))
		return CL_MAP_REFUSE_SUCC;
	*out = m;
	return CL_MAP_OK;
}

void cl_map_line_at(const cl_map *m, uint32_t i, cl_map_line *out)
{
	const unsigned char *p = m->bytes + m->off_lines + (size_t)CL_MAP_LINE_BYTES * i;

	out->first_point = rd32(p);
	out->count = rd16(p + 4);
	out->kind = p[6];
}

void cl_map_building_at(const cl_map *m, uint32_t i, cl_map_building *out)
{
	const unsigned char *p = m->bytes + m->off_buildings + (size_t)CL_MAP_BUILDING_BYTES * i;

	out->first_point = rd32(p);
	out->count = rd16(p + 4);
	out->height_dm = rd16(p + 6);
}

void cl_map_lane_at(const cl_map *m, uint32_t i, cl_map_lane *out)
{
	const unsigned char *p = m->bytes + m->off_lanes + (size_t)CL_MAP_LANE_BYTES * i;

	out->id = rd32(p);
	out->first_point = rd32(p + 4);
	out->count = rd16(p + 8);
	out->turn = p[10];
	out->limit_kmh = p[11];
	out->length_cm = rd32(p + 12);
	out->name_off = rd32(p + 16);
	out->name_len = p[20];
	out->first_succ = rd32(p + 24);
	out->succ_count = rd16(p + 28);
}

uint32_t cl_map_succ_at(const cl_map *m, uint32_t i)
{
	return rd32(m->bytes + m->off_succ + (size_t)CL_MAP_SUCC_BYTES * i);
}

void cl_map_point_at(const cl_map *m, uint32_t i, int32_t *x_cm, int32_t *y_cm)
{
	const unsigned char *p = m->bytes + m->off_points + (size_t)CL_MAP_POINT_BYTES * i;

	*x_cm = rdi32(p);
	*y_cm = rdi32(p + 4);
}

const unsigned char *cl_map_credit(const cl_map *m, uint32_t *len)
{
	*len = m->credit_len;
	return m->bytes + m->off_text;
}

const unsigned char *cl_map_name(const cl_map *m, const cl_map_lane *lane)
{
	return m->bytes + m->off_text + lane->name_off;
}
