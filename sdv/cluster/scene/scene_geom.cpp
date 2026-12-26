/*
 * scene_geom.cpp -- the pack's drawing data (scene_geom.hpp).
 */
#include "scene_geom.hpp"

#include <cmath>
#include <cstring>
#include <new>

namespace sdv::scene {

namespace {

template <typename T> std::unique_ptr<T[]> make(size_t n) noexcept
{
	return std::unique_ptr<T[]>(new (std::nothrow) T[n > 0 ? n : 1]);
}

struct Pt {
	float x, y;
};

Pt point(const cl_map &m, const Geometry &g, uint32_t i) noexcept
{
	int32_t x, y;

	cl_map_point_at(&m, i, &x, &y);
	return {static_cast<float>(static_cast<double>(static_cast<int64_t>(x) - g.ox_cm) * 0.01),
		static_cast<float>(static_cast<double>(static_cast<int64_t>(y) - g.oy_cm) * 0.01)};
}

struct Box {
	float x0 = 1e30f, y0 = 1e30f, x1 = -1e30f, y1 = -1e30f;
	void add(float x, float y) noexcept
	{
		x0 = x < x0 ? x : x0;
		y0 = y < y0 ? y : y0;
		x1 = x > x1 ? x : x1;
		y1 = y > y1 ? y : y1;
	}
};

/* The tiles of one layer: the items (a line's piece, a building) are counted into tiles, then written in tile order. */
struct Grid {
	float side = kTileM;
	int nx = 1, ny = 1;
	int at(float x, float y) const noexcept
	{
		int ix = static_cast<int>(x / side), iy = static_cast<int>(y / side);

		ix = ix < 0 ? 0 : ix >= nx ? nx - 1 : ix;
		iy = iy < 0 ? 0 : iy >= ny ? ny - 1 : iy;
		return iy * nx + ix;
	}
};

Grid grid_of(const Box &all) noexcept
{
	Grid g;
	float w = all.x1 > 0 ? all.x1 : 0, h = all.y1 > 0 ? all.y1 : 0, big = w > h ? w : h;

	if (big / kTilesMax > g.side)
		g.side = big / kTilesMax;
	g.nx = static_cast<int>(w / g.side) + 1;
	g.ny = static_cast<int>(h / g.side) + 1;
	g.nx = g.nx > kTilesMax ? kTilesMax : g.nx;
	g.ny = g.ny > kTilesMax ? kTilesMax : g.ny;
	return g;
}

bool start_layer(const Grid &grid, uint32_t n_index, Layer *l) noexcept
{
	l->n_tile = grid.nx * grid.ny;
	l->tile = make<Tile>(static_cast<size_t>(l->n_tile));
	l->index = make<uint32_t>(n_index);
	l->n_index = n_index;
	if (!l->tile || !l->index)
		return false;
	for (int i = 0; i < l->n_tile; i++)
		l->tile[i] = {0, 0, 1e30f, 1e30f, -1e30f, -1e30f};
	return true;
}

/* Counts into firsts; the counts start again from 0 and grow as the items are written. */
void lay_out(Layer *l) noexcept
{
	uint32_t first = 0;

	for (int i = 0; i < l->n_tile; i++) {
		uint32_t n = l->tile[i].count;

		l->tile[i].first = first;
		l->tile[i].count = 0;
		first += n;
	}
}

void widen(Tile *t, float x, float y) noexcept
{
	t->x0 = x < t->x0 ? x : t->x0;
	t->y0 = y < t->y0 ? y : t->y0;
	t->x1 = x > t->x1 ? x : t->x1;
	t->y1 = y > t->y1 ? y : t->y1;
}

Pt unit(Pt a, Pt b) noexcept
{
	float dx = b.x - a.x, dy = b.y - a.y, n = std::sqrt(dx * dx + dy * dy);

	return n > 1e-4f ? Pt{dx / n, dy / n} : Pt{0, 0};
}

/* ------------------------------------------------------------------ lines */

bool drawn(const cl_map_line &l) noexcept
{
	return l.kind != CL_MAP_KIND_JUNCTION;
}

bool build_lines(const cl_map &m, const Grid &grid, Geometry *g) noexcept
{
	uint32_t points = 0, pieces = 0;
	cl_map_line l;

	for (uint32_t i = 0; i < m.n_lines; i++) {
		cl_map_line_at(&m, i, &l);
		if (drawn(l)) {
			points += l.count;
			pieces += l.count - 1u;
		}
	}
	g->n_line_v = 2 * points;
	g->line_v = make<LineVertex>(g->n_line_v);
	if (!g->line_v || !start_layer(grid, 6 * pieces, &g->lines))
		return false;
	for (int pass = 0; pass < 2; pass++) {
		uint32_t v = 0;

		for (uint32_t i = 0; i < m.n_lines; i++) {
			float s = 0;
			Pt before = {0, 0};

			cl_map_line_at(&m, i, &l);
			if (!drawn(l))
				continue;
			for (uint32_t k = 0; k < l.count; k++, v += 2) {
				Pt p = point(m, *g, l.first_point + k);
				Pt next = k + 1 < l.count ? point(m, *g, l.first_point + k + 1) : p;
				Pt dir = unit(p, next);

				if (pass == 0) {
					Pt a = before.x == 0 && before.y == 0 ? dir : before;
					Pt b = dir.x == 0 && dir.y == 0 ? a : dir;
					float nx = -(a.y + b.y), ny = a.x + b.x, n = std::sqrt(nx * nx + ny * ny);
					/* The corner's normal, longer by 1 / cos of half the bend, at most twice. */
					float c = n > 1e-4f ? (nx * -b.y + ny * b.x) / n : 1, k2 = c > 0.5f ? 1 / c : 2;

					nx = n > 1e-4f ? nx / n * k2 : 0;
					ny = n > 1e-4f ? ny / n * k2 : 0;
					g->line_v[v] = {p.x, p.y, nx, ny, s, static_cast<float>(l.kind)};
					g->line_v[v + 1] = {p.x, p.y, -nx, -ny, s, -static_cast<float>(l.kind)};
				}
				s += std::sqrt((next.x - p.x) * (next.x - p.x) + (next.y - p.y) * (next.y - p.y));
				if (dir.x != 0 || dir.y != 0)
					before = dir;
				if (k + 1 == l.count)
					continue;
				Tile *t = &g->lines.tile[grid.at((p.x + next.x) / 2, (p.y + next.y) / 2)];
				if (pass == 1) {
					uint32_t *q = &g->lines.index[t->first + t->count];

					q[0] = v, q[1] = v + 1, q[2] = v + 2, q[3] = v + 2, q[4] = v + 1, q[5] = v + 3;
					widen(t, p.x, p.y);
					widen(t, next.x, next.y);
				}
				t->count += 6;
			}
		}
		if (pass == 0)
			lay_out(&g->lines);
	}
	return true;
}

/* ------------------------------------------------------------------ buildings */

float cross(Pt a, Pt b, Pt c) noexcept
{
	return (b.x - a.x) * (c.y - a.y) - (b.y - a.y) * (c.x - a.x);
}

/* Ear clipping of a counter-clockwise footprint p[0..n): the triangles' corners into out, at most 3 (n - 2). Returns how many. A
 * footprint that crosses itself ends early, with the roof it has. */
int triangulate(const Pt *p, int n, uint16_t *out) noexcept
{
	uint16_t left[kRoofPointsMax];
	int used = 0, m = n, i = 0, missed = 0;

	for (int k = 0; k < n; k++)
		left[k] = static_cast<uint16_t>(k);
	while (m >= 3 && missed < m) {
		int a = left[(i + m - 1) % m], b = left[i % m], c = left[(i + 1) % m];
		bool ear = cross(p[a], p[b], p[c]) > 1e-6f;

		for (int k = 0; ear && k < m; k++) {
			int q = left[k];

			if (q != a && q != b && q != c && cross(p[a], p[b], p[q]) >= 0 && cross(p[b], p[c], p[q]) >= 0
			    && cross(p[c], p[a], p[q]) >= 0)
				ear = false;
		}
		/* A point on a straight wall has no area: it goes with no triangle. */
		if (ear || std::fabs(cross(p[a], p[b], p[c])) <= 1e-6f) {
			if (ear) {
				out[used++] = static_cast<uint16_t>(a);
				out[used++] = static_cast<uint16_t>(b);
				out[used++] = static_cast<uint16_t>(c);
			}
			for (int k = i % m; k + 1 < m; k++)
				left[k] = left[k + 1];
			m--;
			missed = 0;
			i = m > 0 ? i % m : 0;
		} else {
			i = (i + 1) % m;
			missed++;
		}
	}
	return used;
}

bool build_buildings(const cl_map &m, const Grid &grid, Geometry *g) noexcept
{
	uint32_t points = 0, roof_points = 0, roof_tris = 0;
	cl_map_building b;
	auto p = make<Pt>(65536);
	auto along = make<float>(2 * 65536);
	uint16_t tri[3 * kRoofPointsMax];

	for (uint32_t i = 0; i < m.n_buildings; i++) {
		cl_map_building_at(&m, i, &b);
		points += b.count;
		if (b.count <= kRoofPointsMax) {
			roof_points += b.count;
			roof_tris += b.count - 2u;
		}
	}
	g->building_v = make<BuildingVertex>(4 * static_cast<size_t>(points) + roof_points);
	if (!p || !along || !g->building_v || !start_layer(grid, 6 * points + 3 * roof_tris, &g->buildings))
		return false;
	for (int pass = 0; pass < 2; pass++) {
		uint32_t v = 0;

		for (uint32_t i = 0; i < m.n_buildings; i++) {
			double area;
			float h, cx = 0, cy = 0;
			int n, corner = -1;

			cl_map_building_at(&m, i, &b);
			area = footprint_area(m, b);
			n = b.count;
			for (int k = 0; k < n; k++) {	/* counter-clockwise, whichever way the pack has it */
				p[k] = point(m, *g, b.first_point + static_cast<uint32_t>(area >= 0 ? k : n - 1 - k));
				cx += p[k].x / static_cast<float>(n);
				cy += p[k].y / static_cast<float>(n);
			}
			h = building_height(b.height_dm, std::fabs(area));
			Tile *t = &g->buildings.tile[grid.at(cx, cy)];
			uint32_t *q = pass == 1 ? &g->buildings.index[t->first + t->count] : nullptr;
			uint32_t used = 0;

			if (pass == 1) {
				/* Where the true corners are: a point on a straight wall is not one, so no edge is lit there. */
				for (int k = 0; k < n; k++) {
					Pt a = unit(p[(k + n - 1) % n], p[k]), c = unit(p[k], p[(k + 1) % n]);
					bool is = a.x * c.x + a.y * c.y < 0.94f;

					along[2 * k] = is ? 1.0f : 0.0f;
					if (is && corner < 0)
						corner = k;
				}
				float run = corner < 0 ? 1e3f : 0;
				for (int k = 0; k < n; k++) {	/* from the corner before, at each wall's start */
					int a = (corner < 0 ? k : corner + k) % n, c = (a + 1) % n;

					if (corner >= 0 && along[2 * a] > 0)
						run = 0;
					along[2 * a + 1] = run;
					run += std::hypot(p[c].x - p[a].x, p[c].y - p[a].y);
				}
			}
			float to = 1e3f;
			for (int k = n - 1; k >= 0; k--) {
				int a = (corner < 0 ? k : corner + k) % n, c = (a + 1) % n;
				Pt d = unit(p[a], p[c]);
				float len = std::hypot(p[c].x - p[a].x, p[c].y - p[a].y);

				if (pass == 0)
					continue;
				if (corner >= 0 && along[2 * c] > 0)
					to = 0;
				float f0 = along[2 * a + 1];
				g->building_v[v] = {p[a].x, p[a].y, 0, d.y, -d.x, h, f0, to + len};
				g->building_v[v + 1] = {p[c].x, p[c].y, 0, d.y, -d.x, h, f0 + len, to};
				g->building_v[v + 2] = {p[c].x, p[c].y, h, d.y, -d.x, h, f0 + len, to};
				g->building_v[v + 3] = {p[a].x, p[a].y, h, d.y, -d.x, h, f0, to + len};
				q[used++] = v, q[used++] = v + 1, q[used++] = v + 2;
				q[used++] = v, q[used++] = v + 2, q[used++] = v + 3;
				to += len;
				v += 4;
				widen(t, p[a].x, p[a].y);
			}
			if (pass == 0) {
				used = 6 * static_cast<uint32_t>(n) + (b.count <= kRoofPointsMax ? 3 * (b.count - 2u) : 0);
			} else if (b.count <= kRoofPointsMax) {
				int nt = triangulate(p.get(), n, tri);
				uint32_t room = 3 * (b.count - 2u);

				for (int k = 0; k < n; k++)
					g->building_v[v + static_cast<uint32_t>(k)] = {p[k].x, p[k].y, h, 0, 0, h, 1e3f, 1e3f};
				/* The room was counted before the roof was known: what it does not fill is written as empty triangles. */
				for (uint32_t k = 0; k < room; k++)
					q[used++] = k < static_cast<uint32_t>(nt) ? v + tri[k] : v;
				v += static_cast<uint32_t>(n);
			}
			t->count += used;
		}
		g->n_building_v = v;
		if (pass == 0)
			lay_out(&g->buildings);
	}
	return true;
}

/* ------------------------------------------------------------------ the road's distance field */

/* Felzenszwalb and Huttenlocher's exact distance of one row or column: f in, squared distances out; v and z are its scratch. */
void distance_1d(const float *f, int n, float *d, int *v, float *z) noexcept
{
	int k = 0;

	v[0] = 0;
	z[0] = -1e20f;
	z[1] = 1e20f;
	for (int q = 1; q < n; q++) {
		float s;

		for (;;) {
			float r = static_cast<float>(v[k]), fq = static_cast<float>(q);

			s = ((f[q] + fq * fq) - (f[v[k]] + r * r)) / (2 * fq - 2 * r);
			if (s > z[k] || k == 0)
				break;
			k--;
		}
		if (s <= z[k])
			v[k] = q;
		else
			v[++k] = q;
		z[k] = k > 0 ? s : -1e20f;
		z[k + 1] = 1e20f;
	}
	k = 0;
	for (int q = 0; q < n; q++) {
		while (z[k + 1] < static_cast<float>(q))
			k++;
		float dq = static_cast<float>(q - v[k]);
		d[q] = dq * dq + f[v[k]];
	}
}

/* Each value of a line of n, step apart, becomes the mean of itself and two on either side; twice. row holds n. */
void smooth_line(float *v, int n, int step, float *row) noexcept
{
	for (int pass = 0; pass < 2; pass++) {
		for (int i = 0; i < n; i++) {
			float sum = 0;

			for (int k = -2; k <= 2; k++)
				sum += v[static_cast<size_t>(i + k < 0 ? 0 : i + k >= n ? n - 1 : i + k) * static_cast<size_t>(step)];
			row[i] = sum / 5;
		}
		for (int i = 0; i < n; i++)
			v[static_cast<size_t>(i) * static_cast<size_t>(step)] = row[i];
	}
}

GeomResult build_field(const cl_map &m, Geometry *g) noexcept
{
	Box box;
	cl_map_lane lane;
	double work = 0;
	const float reach = kRoadHalfM + kFieldRangeM;

	for (uint32_t i = 0; i < m.n_lanes; i++) {
		cl_map_lane_at(&m, i, &lane);
		for (uint32_t k = 0; k < lane.count; k++) {
			Pt p = point(m, *g, lane.first_point + k);

			box.add(p.x, p.y);
		}
	}
	if (m.n_lanes == 0)
		box.add(0, 0);
	g->field_x = box.x0 - reach - 2;
	g->field_y = box.y0 - reach - 2;
	float w = box.x1 + reach + 2 - g->field_x, h = box.y1 + reach + 2 - g->field_y, big = w > h ? w : h;
	g->texel_m = big / (kFieldMax - 4) > kFieldTexelM ? big / (kFieldMax - 4) : kFieldTexelM;
	g->field_w = static_cast<int>(w / g->texel_m) + 1;
	g->field_h = static_cast<int>(h / g->texel_m) + 1;
	g->field_w = g->field_w > kFieldMax ? kFieldMax : g->field_w < kFieldMin ? kFieldMin : g->field_w;
	g->field_h = g->field_h > kFieldMax ? kFieldMax : g->field_h < kFieldMin ? kFieldMin : g->field_h;

	size_t n = static_cast<size_t>(g->field_w) * static_cast<size_t>(g->field_h);
	auto d = make<float>(n), e = make<float>(n), row = make<float>(2 * kFieldMax), z = make<float>(kFieldMax + 2);
	auto v = make<int>(kFieldMax + 1);
	const float t = g->texel_m;

	g->field = make<uint8_t>(n);
	if (!d || !e || !row || !z || !v || !g->field)
		return GeomResult::NoMemory;
	for (size_t i = 0; i < n; i++)
		d[i] = kFieldRangeM;	/* metres outside the nearest lane's strip, negative within it */
	for (uint32_t i = 0; i < m.n_lanes; i++) {
		cl_map_lane_at(&m, i, &lane);
		for (uint32_t k = 0; k + 1 < lane.count; k++) {
			Pt a = point(m, *g, lane.first_point + k), b = point(m, *g, lane.first_point + k + 1);
			float ax = a.x - g->field_x, ay = a.y - g->field_y, bx = b.x - a.x, by = b.y - a.y, len2 = bx * bx + by * by;
			float lx = bx < 0 ? ax + bx : ax, hx = bx < 0 ? ax : ax + bx;
			float ly = by < 0 ? ay + by : ay, hy = by < 0 ? ay : ay + by;
			int x0 = static_cast<int>((lx - reach) / t), x1 = static_cast<int>((hx + reach) / t);
			int y0 = static_cast<int>((ly - reach) / t), y1 = static_cast<int>((hy + reach) / t);

			x0 = x0 < 0 ? 0 : x0;
			y0 = y0 < 0 ? 0 : y0;
			x1 = x1 >= g->field_w ? g->field_w - 1 : x1;
			y1 = y1 >= g->field_h ? g->field_h - 1 : y1;
			if (x1 < x0 || y1 < y0)
				continue;
			work += static_cast<double>(x1 - x0 + 1) * static_cast<double>(y1 - y0 + 1);
			if (work > kFieldWorkMax)
				return GeomResult::TooBig;
			for (int y = y0; y <= y1; y++) {
				float py = (static_cast<float>(y) + 0.5f) * t - ay;
				float *to = &d[static_cast<size_t>(y) * static_cast<size_t>(g->field_w)];

				for (int x = x0; x <= x1; x++) {
					float px = (static_cast<float>(x) + 0.5f) * t - ax;
					float u = len2 > 0 ? (px * bx + py * by) / len2 : 0;

					u = u < 0 ? 0 : u > 1 ? 1 : u;
					float qx = px - u * bx, qy = py - u * by;
					float dist = std::sqrt(qx * qx + qy * qy) - kRoadHalfM;

					if (dist < to[x])
						to[x] = dist;
				}
			}
		}
	}
	/* Close the gaps: the distance to the nearest texel farther than kRoadCloseM from every strip, less kRoadCloseM. */
	for (size_t i = 0; i < n; i++)
		e[i] = d[i] > kRoadCloseM ? 0.0f : 1e8f;
	for (int x = 0; x < g->field_w; x++) {
		for (int y = 0; y < g->field_h; y++)
			row[y] = e[static_cast<size_t>(y) * static_cast<size_t>(g->field_w) + static_cast<size_t>(x)];
		distance_1d(row.get(), g->field_h, row.get() + kFieldMax, v.get(), z.get());
		for (int y = 0; y < g->field_h; y++)
			e[static_cast<size_t>(y) * static_cast<size_t>(g->field_w) + static_cast<size_t>(x)] = row[kFieldMax + y];
	}
	for (int y = 0; y < g->field_h; y++) {
		float *r = &e[static_cast<size_t>(y) * static_cast<size_t>(g->field_w)];

		distance_1d(r, g->field_w, row.get(), v.get(), z.get());
		std::memcpy(r, row.get(), static_cast<size_t>(g->field_w) * sizeof(float));
	}
	for (size_t i = 0; i < n; i++) {
		float in = -d[i], closed = std::sqrt(e[i]) * t - kRoadCloseM;

		if (e[i] > 0 && closed > in)
			in = closed;
		d[i] = in < -7.9f ? -7.9f : in > 7.9f ? 7.9f : in;
	}
	/* The closing goes by whole texels: smooth its steps away. A straight edge stays where it is. */
	for (int x = 0; x < g->field_w; x++)
		smooth_line(&d[static_cast<size_t>(x)], g->field_h, g->field_w, row.get());
	for (int y = 0; y < g->field_h; y++)
		smooth_line(&d[static_cast<size_t>(y) * static_cast<size_t>(g->field_w)], g->field_w, 1, row.get());
	for (size_t i = 0; i < n; i++)
		g->field[i] = static_cast<uint8_t>(128.5f + 16.0f * d[i]);
	return GeomResult::Ok;
}

}  // namespace

float building_height(uint16_t height_dm, double area_m2) noexcept
{
	if (height_dm > 0)
		return static_cast<float>(height_dm) * 0.1f;
	return area_m2 < 40 ? 3.0f : area_m2 < 120 ? 6.5f : area_m2 < 1500 ? 10.0f : 8.0f;
}

double footprint_area(const cl_map &map, const cl_map_building &b) noexcept
{
	double a = 0;
	int32_t x0, y0, xa, ya, xb, yb;

	cl_map_point_at(&map, b.first_point, &x0, &y0);
	xa = x0;
	ya = y0;
	for (uint32_t i = 1; i < b.count; i++) {
		cl_map_point_at(&map, b.first_point + i, &xb, &yb);
		a += (static_cast<double>(xa) - x0) * (static_cast<double>(yb) - y0)
		     - (static_cast<double>(xb) - x0) * (static_cast<double>(ya) - y0);
		xa = xb;
		ya = yb;
	}
	return a * 0.5 * 1e-4;
}

GeomResult build_geometry(const cl_map &map, Geometry *out) noexcept
{
	uint64_t lines = 0, lanes = 0, buildings = 0;
	int32_t x, y, x0 = INT32_MAX, y0 = INT32_MAX, x1 = INT32_MIN, y1 = INT32_MIN;
	cl_map_line l;
	cl_map_lane a;
	cl_map_building b;
	Box all;

	for (uint32_t i = 0; i < map.n_lines; i++) {
		cl_map_line_at(&map, i, &l);
		lines += l.count;
	}
	for (uint32_t i = 0; i < map.n_lanes; i++) {
		cl_map_lane_at(&map, i, &a);
		lanes += a.count;
	}
	for (uint32_t i = 0; i < map.n_buildings; i++) {
		cl_map_building_at(&map, i, &b);
		buildings += b.count;
	}
	if (lines > kGeomPointsMax || lanes > kGeomPointsMax || buildings > kGeomPointsMax)
		return GeomResult::TooBig;
	for (uint32_t i = 0; i < map.n_points; i++) {
		cl_map_point_at(&map, i, &x, &y);
		x0 = x < x0 ? x : x0;
		y0 = y < y0 ? y : y0;
		x1 = x > x1 ? x : x1;
		y1 = y > y1 ? y : y1;
	}
	if (map.n_points == 0)
		x0 = y0 = x1 = y1 = 0;
	out->ox_cm = x0;
	out->oy_cm = y0;
	all.add(0, 0);
	all.add(static_cast<float>((static_cast<int64_t>(x1) - x0) * 0.01), static_cast<float>((static_cast<int64_t>(y1) - y0) * 0.01));

	Grid grid = grid_of(all);
	if (!build_lines(map, grid, out) || !build_buildings(map, grid, out))
		return GeomResult::NoMemory;
	return build_field(map, out);
}

}  // namespace sdv::scene
