/*
 * scene_mesh.cpp -- the scene's solid shapes (scene_mesh.hpp).
 */
#include "scene_mesh.hpp"

#include <cmath>
#include <new>

namespace sdv::scene {

namespace {

constexpr float kPi = 3.14159265f;

struct V3 {
	float x, y, z;
};
V3 operator+(V3 a, V3 b) noexcept { return {a.x + b.x, a.y + b.y, a.z + b.z}; }
V3 operator-(V3 a, V3 b) noexcept { return {a.x - b.x, a.y - b.y, a.z - b.z}; }
V3 operator*(V3 a, float k) noexcept { return {a.x * k, a.y * k, a.z * k}; }
float dot(V3 a, V3 b) noexcept { return a.x * b.x + a.y * b.y + a.z * b.z; }
V3 cross(V3 a, V3 b) noexcept { return {a.y * b.z - a.z * b.y, a.z * b.x - a.x * b.z, a.x * b.y - a.y * b.x}; }
V3 norm(V3 a) noexcept
{
	float n = std::sqrt(dot(a, a));

	return n > 1e-7f ? a * (1 / n) : V3{0, 0, 1};
}

struct Mat {
	uint32_t rgb;
	uint8_t paint, gloss, emit, lamp;
};
constexpr Mat kBody = {0x9FC9D4, 255, 170, 0, 0};
constexpr Mat kTrim = {0x10222A, 0, 60, 0, 0};
constexpr Mat kGlass = {0x04121A, 0, 255, 0, 0};
constexpr Mat kTyre = {0x060C10, 0, 20, 0, 0};
constexpr Mat kRim = {0x4A6670, 0, 120, 0, 0};
constexpr Mat kTail = {0xFF3A5C, 0, 0, 255, 0};
constexpr Mat kTailDark = {0x5A1626, 0, 120, 60, 0};
constexpr Mat kHead = {0xE6FBFF, 0, 0, 235, 0};
constexpr Mat kPlate = {0x7F9AA4, 0, 30, 0, 0};
constexpr Mat kCloth = {0x9ABFCA, 0, 10, 0, 0};
constexpr Mat kLegs = {0x56798A, 0, 10, 0, 0};
constexpr Mat kSkin = {0xA9BFC4, 0, 20, 0, 0};
constexpr Mat kHelmet = {0xC4E4EC, 0, 200, 0, 0};
constexpr Mat kFrame = {0x5F8794, 0, 160, 0, 0};

/* The shapes are put together here; a full buffer sets full and drops what does not fit. */
struct Build {
	MeshSet *m;
	uint32_t vert(V3 p, V3 n, const Mat &mat) noexcept
	{
		if (m->n_v >= kMeshVertsMax) {
			m->full = true;
			return 0;
		}
		n = norm(n);
		m->v[m->n_v] = {p.x, p.y, p.z, static_cast<int8_t>(n.x * 127), static_cast<int8_t>(n.y * 127), static_cast<int8_t>(n.z * 127),
				0, static_cast<uint8_t>(mat.rgb >> 16), static_cast<uint8_t>(mat.rgb >> 8), static_cast<uint8_t>(mat.rgb), 255,
				mat.paint, mat.gloss, mat.emit, mat.lamp};
		return m->n_v++;
	}
	void tri(uint32_t a, uint32_t b, uint32_t c) noexcept
	{
		if (m->n_index + 3 > kMeshIndexMax) {
			m->full = true;
			return;
		}
		m->index[m->n_index++] = static_cast<uint16_t>(a);
		m->index[m->n_index++] = static_cast<uint16_t>(b);
		m->index[m->n_index++] = static_cast<uint16_t>(c);
	}
	/* A flat quad, its normal turned away from in. */
	void quad(V3 a, V3 b, V3 c, V3 d, V3 in, const Mat &mat) noexcept
	{
		V3 n = cross(b - a, c - a);

		if (dot(n, n) < 1e-12f)
			n = cross(c - a, d - a);
		if (dot(n, (a + c) * 0.5f - in) < 0)
			n = n * -1;
		uint32_t i = vert(a, n, mat), j = vert(b, n, mat), k = vert(c, n, mat), l = vert(d, n, mat);
		tri(i, j, k);
		tri(i, k, l);
	}

	/* A surface over ns x np points, smooth: p[s * np + i]. in[s] is a point inside at each row, which says where outside is. */
	void sheet(const V3 *p, int ns, int np, const V3 *in, const Mat &mat) noexcept
	{
		uint32_t base = m->n_v;

		for (int s = 0; s < ns; s++) {
			for (int i = 0; i < np; i++) {
				V3 c = p[s * np + i], n = {0, 0, 0};

				/* The sum of the faces round the point, each the cross product of two edges. */
				for (int k = 0; k < 4; k++) {
					int ds = k == 0 || k == 3 ? 1 : -1, di = k < 2 ? 1 : -1;

					if (s + ds < 0 || s + ds >= ns || i + di < 0 || i + di >= np)
						continue;
					V3 f = cross(p[(s + ds) * np + i] - c, p[s * np + i + di] - c) * static_cast<float>(ds * di);
					float l = std::sqrt(dot(f, f));

					if (l > 1e-9f)
						n = n + f * (1 / std::sqrt(l));
				}
				if (dot(n, c - in[s]) < 0)
					n = n * -1;
				vert(c, n, mat);
			}
		}
		for (int s = 0; s + 1 < ns && !m->full; s++) {
			for (int i = 0; i + 1 < np; i++) {
				uint32_t a = base + static_cast<uint32_t>(s * np + i), b = a + static_cast<uint32_t>(np);

				tri(a, b, a + 1);
				tri(a + 1, b, b + 1);
			}
		}
	}

	/* A limb: a cone from a to b with round ends. */
	void limb(V3 a, V3 b, float ra, float rb, const Mat &mat, int sides = 7) noexcept
	{
		constexpr int kRows = 6;
		V3 p[kRows * 13], in[kRows];
		V3 d = norm(b - a), u = norm(std::fabs(d.z) < 0.9f ? cross(d, {0, 0, 1}) : cross(d, {1, 0, 0})), w = cross(d, u);
		static const float along[kRows] = {-0.98f, -0.65f, 0, 0, 0.65f, 0.98f}, wide[kRows] = {0.2f, 0.76f, 1, 1, 0.76f, 0.2f};

		sides = sides > 12 ? 12 : sides;
		for (int s = 0; s < kRows; s++) {
			float r = s < 3 ? ra : rb;
			V3 c = (s < 3 ? a : b) + d * (along[s] * r);

			in[s] = (a + b) * 0.5f;
			for (int i = 0; i <= sides; i++) {
				float t = 2 * kPi * static_cast<float>(i) / static_cast<float>(sides);

				p[s * (sides + 1) + i] = c + u * (std::cos(t) * r * wide[s]) + w * (std::sin(t) * r * wide[s]);
			}
		}
		sheet(p, kRows, sides + 1, in, mat);
	}

	/* A box with its edges cut off by e. */
	void box(V3 lo, V3 hi, float e, const Mat &mat) noexcept
	{
		V3 c = (lo + hi) * 0.5f, h = (hi - lo) * 0.5f;
		float hx[3] = {h.x, h.y, h.z};

		auto at = [&](int ax, float a, float b, float d) {
			float q[3];

			q[ax] = a;
			q[(ax + 1) % 3] = b;
			q[(ax + 2) % 3] = d;
			return c + V3{q[0], q[1], q[2]};
		};
		for (int ax = 0; ax < 3; ax++) {
			float u = hx[(ax + 1) % 3], w = hx[(ax + 2) % 3];

			for (int sg = -1; sg <= 1; sg += 2) {
				float a = static_cast<float>(sg) * hx[ax];

				quad(at(ax, a, -u + e, -w + e), at(ax, a, u - e, -w + e), at(ax, a, u - e, w - e), at(ax, a, -u + e, w - e), c, mat);
				if (e <= 0)
					continue;
				for (int s2 = -1; s2 <= 1; s2 += 2) {	/* the edges between this side and the next axis's */
					float b = static_cast<float>(s2) * u, a1 = a - static_cast<float>(sg) * e, b1 = b - static_cast<float>(s2) * e;

					quad(at(ax, a, b1, -w + e), at(ax, a, b1, w - e), at(ax, a1, b, w - e), at(ax, a1, b, -w + e), c, mat);
				}
			}
		}
	}

	/* A wheel: its middle at c, its axle along y, as a road wheel seen from outside. */
	void wheel(V3 c, float r, float w, int sides) noexcept
	{
		for (int i = 0; i < sides; i++) {
			float t0 = 2 * kPi * static_cast<float>(i) / static_cast<float>(sides);
			float t1 = 2 * kPi * static_cast<float>(i + 1) / static_cast<float>(sides);
			V3 a = {std::cos(t0) * r, 0, std::sin(t0) * r}, b = {std::cos(t1) * r, 0, std::sin(t1) * r}, hw = {0, w / 2, 0};

			quad(c + a - hw, c + b - hw, c + b + hw, c + a + hw, c, kTyre);
			for (int sg = -1; sg <= 1; sg += 2) {
				V3 f = c + hw * static_cast<float>(sg), rim = f + V3{0, 0.004f * static_cast<float>(sg), 0};

				quad(f + a * 0.66f, f + b * 0.66f, f + b, f + a, c, kTyre);
				quad(rim, rim, rim + a * 0.66f, rim + b * 0.66f, c, i % 2 ? kRim : kTrim);
			}
		}
	}

	/* A thin wheel: a ring of tube r2 round c, its axle along y. */
	void ring(V3 c, float r, float r2, int sides, const Mat &mat) noexcept
	{
		constexpr int kTube = 5;
		V3 p[25 * (kTube + 1)], in[25];

		sides = sides > 24 ? 24 : sides;
		for (int s = 0; s <= sides; s++) {
			float t = 2 * kPi * static_cast<float>(s) / static_cast<float>(sides);
			V3 out = {std::cos(t), 0, std::sin(t)};

			in[s] = c + out * r;
			for (int i = 0; i <= kTube; i++) {
				float a = 2 * kPi * static_cast<float>(i) / kTube;

				p[s * (kTube + 1) + i] = in[s] + out * (std::cos(a) * r2) + V3{0, std::sin(a) * r2, 0};
			}
		}
		sheet(p, sides + 1, kTube + 1, in, mat);
	}
};

/* A curve through keys (x rising), by Catmull and Rom's rule with the keys' own spacing. */
float curve(const float (*k)[2], int n, float x) noexcept
{
	int i = 0;

	if (x <= k[0][0])
		return k[0][1];
	if (x >= k[n - 1][0])
		return k[n - 1][1];
	while (i + 2 < n && x >= k[i + 1][0])
		i++;
	float h = k[i + 1][0] - k[i][0], t = (x - k[i][0]) / h;
	auto slope = [&](int j) {
		if (j == 0 || j == n - 1)
			return j == 0 ? (k[1][1] - k[0][1]) / (k[1][0] - k[0][0]) : (k[n - 1][1] - k[n - 2][1]) / (k[n - 1][0] - k[n - 2][0]);
		return (k[j + 1][1] - k[j - 1][1]) / (k[j + 1][0] - k[j - 1][0]);
	};
	float t2 = t * t, t3 = t2 * t;

	return (2 * t3 - 3 * t2 + 1) * k[i][1] + (t3 - 2 * t2 + t) * h * slope(i) + (3 * t2 - 2 * t3) * k[i + 1][1] + (t3 - t2) * h * slope(i + 1);
}
#define CURVE(keys, x) curve(keys, static_cast<int>(sizeof(keys) / sizeof((keys)[0])), x)

/* The passenger car's lines: 4.70 m long, 1.87 m wide, 1.46 m high, the rear at x -2.35. */
constexpr float kCarL = 4.70f, kCarW = 1.87f, kCarH = 1.46f;
const float kWide[][2] = {{-2.35f, .800f}, {-2.28f, .865f}, {-2.0f, .910f}, {-1.4f, .932f}, {0, .918f}, {1.35f, .932f}, {1.85f, .895f}, {2.18f, .800f}, {2.35f, .600f}};
const float kSill[][2] = {{-2.35f, .42f}, {-2.2f, .31f}, {-1.7f, .22f}, {0, .18f}, {1.7f, .20f}, {2.2f, .25f}, {2.35f, .33f}};
const float kBelt[][2] = {{-2.35f, .88f}, {-2.27f, .945f}, {-2.0f, .965f}, {-1.0f, .955f}, {0, .925f}, {1.0f, .885f}, {1.6f, .815f}, {2.1f, .705f}, {2.35f, .575f}};
const float kRoof[][2] = {{-2.08f, .985f}, {-1.75f, 1.13f}, {-1.2f, 1.335f}, {-.6f, 1.445f}, {-.1f, 1.460f}, {.35f, 1.405f}, {.8f, 1.20f}, {1.28f, .905f}};
const float kCabinLow[][2] = {{-2.08f, .66f}, {-1.6f, .775f}, {-.8f, .835f}, {.2f, .835f}, {.9f, .800f}, {1.28f, .70f}};
const float kCabinTop[][2] = {{-2.08f, .60f}, {-1.6f, .60f}, {-.8f, .605f}, {.1f, .615f}, {.8f, .635f}, {1.28f, .62f}};

void body(Build *b, int ns) noexcept
{
	constexpr int kP = 15;
	V3 p[32 * kP], in[32];

	ns = ns > 32 ? 32 : ns;
	for (int s = 0; s < ns; s++) {
		/* Stations closer together at both ends, where the car turns in. */
		float t = -1 + 2 * static_cast<float>(s) / static_cast<float>(ns - 1), x = kCarL / 2 * (std::sin(t * 1.25f) / std::sin(1.25f));
		float w = CURVE(kWide, x), lo = CURVE(kSill, x), hi = CURVE(kBelt, x), dh = hi - lo;
		const V3 half[8] = {{x, w * .86f, lo}, {x, w * .965f, lo + dh * .10f}, {x, w, lo + dh * .42f}, {x, w * .985f, lo + dh * .74f},
				    {x, w * .95f, hi - dh * .045f}, {x, w * .87f, hi + .012f}, {x, w * .5f, hi + .032f}, {x, 0, hi + .040f}};

		in[s] = {x * .9f, 0, (lo + hi) / 2};
		for (int i = 0; i < 8; i++) {
			p[s * kP + i] = half[i];
			p[s * kP + 14 - i] = {half[i].x, -half[i].y, half[i].z};
		}
	}
	b->sheet(p, ns, kP, in, kBody);
	for (int end = 0; end < 2; end++) {	/* the tail and the nose, closed flat */
		const V3 *r = p + (end ? (ns - 1) * kP : 0);

		for (int i = 0; i < 7; i++)
			b->quad(r[i], r[i + 1], r[13 - i], r[14 - i], {0, 0, .6f}, kBody);
	}
}

void cabin(Build *b, int ns) noexcept
{
	constexpr int kP = 11;
	V3 p[24 * kP], in[24], roof[12 * 5], rin[12];

	ns = ns > 24 ? 24 : ns;
	for (int s = 0; s < ns; s++) {
		float x = -2.08f + 3.36f * static_cast<float>(s) / static_cast<float>(ns - 1);
		float lo = CURVE(kBelt, x) - .02f, hi = CURVE(kRoof, x), wl = CURVE(kCabinLow, x), wt = CURVE(kCabinTop, x), dh = hi - lo;

		wt = wt < wl ? wt : wl;
		const V3 half[6] = {{x, wl, lo}, {x, wl + (wt - wl) * .38f, lo + dh * .42f}, {x, wl + (wt - wl) * .86f, lo + dh * .84f},
				    {x, wt * .93f, lo + dh * .955f}, {x, wt * .55f, hi - .006f}, {x, 0, hi}};

		in[s] = {x * .6f, 0, .75f};
		for (int i = 0; i < 6; i++) {
			p[s * kP + i] = half[i];
			p[s * kP + 10 - i] = {half[i].x, -half[i].y, half[i].z};
		}
	}
	b->sheet(p, ns, kP, in, kGlass);
	/* The painted roof between the two windows: the cabin's own cross-sections there, lifted by a paint's thickness, so that the two
	 * never cross. */
	int n = 0;
	for (int s = 0; s < ns && n < 12; s++) {
		const V3 *c = p + s * kP;

		if (c[0].x < -1.02f || c[0].x > .34f)
			continue;
		const V3 edge = {c[4].x, c[4].y + (c[3].y - c[4].y) * .45f, c[4].z + (c[3].z - c[4].z) * .45f};
		const V3 row[5] = {edge, c[4], c[5], c[6], {edge.x, -edge.y, edge.z}};

		rin[n] = {-.3f, 0, .7f};
		for (int i = 0; i < 5; i++)
			roof[n * 5 + i] = {row[i].x, row[i].y, row[i].z + .012f};
		n++;
	}
	b->sheet(roof, n, 5, rin, kBody);
}

/* A strip laid on the car's end: through pts (x, half width y), from z0 to z1, both sides and across. */
void band(Build *b, const float (*pts)[2], int n, float z0, float z1, float out, const Mat &mat) noexcept
{
	for (int sg = -1; sg <= 1; sg += 2) {
		for (int i = 0; i + 1 < n; i++) {
			float s = static_cast<float>(sg), x0 = pts[i][0], y0 = pts[i][1] * s, x1 = pts[i + 1][0], y1 = pts[i + 1][1] * s;
			float o = x0 < 0 ? -out : out;

			b->quad({x0 + o, y0, z0}, {x1 + o, y1, z0}, {x1 + o, y1, z1}, {x0 + o, y0, z1}, {0, 0, z0}, mat);
		}
	}
}

void car(Build *b) noexcept
{
	static const float tail[][2] = {{-2.10f, .925f}, {-2.24f, .895f}, {-2.31f, .845f}, {-2.352f, .78f}, {-2.356f, .40f}, {-2.356f, 0}};
	static const float lamp[][2] = {{-2.10f, .925f}, {-2.24f, .895f}, {-2.31f, .845f}, {-2.352f, .78f}, {-2.356f, .56f}};
	static const float low[][2] = {{-2.26f, .80f}, {-2.353f, .66f}, {-2.356f, 0}};
	static const float plate[][2] = {{-2.36f, .26f}, {-2.36f, 0}};
	static const float eye[][2] = {{1.98f, .875f}, {2.14f, .83f}, {2.26f, .72f}, {2.325f, .60f}};
	static const float grille[][2] = {{2.345f, .56f}, {2.352f, 0}};

	body(b, 13);
	cabin(b, 10);
	for (int sx = -1; sx <= 1; sx += 2) {
		for (int sy = -1; sy <= 1; sy += 2) {
			b->wheel({static_cast<float>(sx) * 1.42f, static_cast<float>(sy) * .835f, .335f}, .335f, .215f, 10);
		}
	}
	band(b, tail, 6, .735f, .775f, .008f, kTail);
	band(b, lamp, 5, .700f, .815f, .004f, kTailDark);
	band(b, lamp, 5, .745f, .795f, .012f, kTail);
	band(b, low, 3, .43f, .545f, .006f, kTrim);
	band(b, plate, 2, .575f, .675f, .006f, kPlate);
	band(b, eye, 4, .60f, .655f, .012f, kHead);
	band(b, grille, 2, .34f, .46f, .006f, kTrim);
	for (int sg = -1; sg <= 1; sg += 2) {	/* the mirrors */
		float y = static_cast<float>(sg) * .99f;

		b->box({.72f, y - .085f, .93f}, {.88f, y + .085f, 1.05f}, .035f, kBody);
	}
}

void wheels(Build *b, const float *x, int n, float y, float r, float w) noexcept
{
	for (int i = 0; i < n; i++) {
		b->wheel({x[i], y, r}, r, w, 12);
		b->wheel({x[i], -y, r}, r, w, 12);
	}
}

void rear_lamps(Build *b, float x, float y, float z, float w, float h) noexcept
{
	for (int sg = -1; sg <= 1; sg += 2) {
		float c = static_cast<float>(sg) * y;

		b->quad({x, c - w, z}, {x, c + w, z}, {x, c + w, z + h}, {x, c - w, z + h}, {0, 0, z}, kTail);
	}
}

void head_lamps(Build *b, float x, float y, float z, float w, float h) noexcept
{
	for (int sg = -1; sg <= 1; sg += 2) {
		float c = static_cast<float>(sg) * y;

		b->quad({x, c - w, z}, {x, c + w, z}, {x, c + w, z + h}, {x, c - w, z + h}, {0, 0, z}, kHead);
	}
}

void truck(Build *b) noexcept
{
	static const float ax[3] = {-2.75f, -1.6f, 2.85f};

	b->box({-3.95f, -.45f, .55f}, {3.6f, .45f, .95f}, .03f, kTrim);
	b->box({-4.0f, -1.25f, .98f}, {1.95f, 1.25f, 3.4f}, .06f, kBody);
	b->box({2.1f, -1.22f, .45f}, {4.0f, 1.22f, 2.95f}, .16f, kBody);
	b->quad({4.006f, -1.02f, 1.75f}, {4.006f, 1.02f, 1.75f}, {4.006f, .98f, 2.6f}, {4.006f, -.98f, 2.6f}, {0, 0, 2}, kGlass);
	for (int sg = -1; sg <= 1; sg += 2) {
		float y = static_cast<float>(sg) * 1.226f;

		b->quad({2.75f, y, 1.75f}, {3.75f, y, 1.75f}, {3.75f, y, 2.5f}, {2.75f, y, 2.5f}, {3, 0, 2}, kGlass);
	}
	b->quad({-4.006f, -.015f, 1.1f}, {-4.006f, .015f, 1.1f}, {-4.006f, .015f, 3.3f}, {-4.006f, -.015f, 3.3f}, {0, 0, 2}, kTrim);
	b->box({-4.0f, -1.2f, .62f}, {-3.9f, 1.2f, .80f}, .02f, kTrim);
	rear_lamps(b, -4.006f, .98f, .64f, .17f, .14f);
	head_lamps(b, 4.006f, .92f, .72f, .16f, .14f);
	wheels(b, ax, 3, 1.05f, .5f, .34f);
}

void bus(Build *b) noexcept
{
	static const float ax[3] = {-3.3f, 3.35f, 3.35f};

	b->box({-6.0f, -1.275f, .32f}, {6.0f, 1.275f, 3.1f}, .14f, kBody);
	for (int sg = -1; sg <= 1; sg += 2) {
		float y = static_cast<float>(sg) * 1.281f;

		b->quad({-5.75f, y, 1.35f}, {5.8f, y, 1.35f}, {5.8f, y, 2.55f}, {-5.75f, y, 2.55f}, {0, 0, 2}, kGlass);
		for (int i = 0; i < 7; i++) {
			float x = -4.2f + 1.45f * static_cast<float>(i), y2 = static_cast<float>(sg) * 1.286f;

			b->quad({x, y2, 1.35f}, {x + .07f, y2, 1.35f}, {x + .07f, y2, 2.55f}, {x, y2, 2.55f}, {0, 0, 2}, kBody);
		}
	}
	b->quad({-6.006f, -1.02f, 1.55f}, {-6.006f, 1.02f, 1.55f}, {-6.006f, 1.02f, 2.5f}, {-6.006f, -1.02f, 2.5f}, {0, 0, 2}, kGlass);
	b->quad({6.006f, -1.1f, 1.1f}, {6.006f, 1.1f, 1.1f}, {6.006f, 1.1f, 2.65f}, {6.006f, -1.1f, 2.65f}, {0, 0, 2}, kGlass);
	b->quad({-6.006f, -.95f, .5f}, {-6.006f, .95f, .5f}, {-6.006f, .95f, .64f}, {-6.006f, -.95f, .64f}, {0, 0, 2}, kTrim);
	rear_lamps(b, -6.008f, 1.02f, .78f, .09f, .42f);
	head_lamps(b, 6.008f, .95f, .62f, .17f, .13f);
	wheels(b, ax, 2, 1.10f, .48f, .32f);
}

/* A person from the hips up: leaning forward from the hip by lean (metres at the shoulder), the hands at hand. */
void upper_body(Build *b, V3 hip, V3 chest, V3 head, V3 hand, float elbow_out, bool helmet) noexcept
{
	b->limb(hip, hip + (chest - hip) * .55f, .155f, .165f, kCloth, 9);
	b->limb(hip + (chest - hip) * .5f, chest, .165f, .185f, kCloth, 9);
	b->limb(chest + V3{0, .13f, 0}, chest + V3{0, -.13f, 0}, .105f, .105f, kCloth, 8);
	b->limb(chest + V3{.02f, 0, .1f}, head + V3{-.02f, 0, -.1f}, .055f, .055f, kSkin, 6);
	b->limb(head + V3{0, 0, -.025f}, head + V3{0, 0, .03f}, helmet ? .135f : .105f, helmet ? .135f : .110f, helmet ? kHelmet : kSkin, 10);
	for (int sg = -1; sg <= 1; sg += 2) {
		float s = static_cast<float>(sg);
		V3 sh = chest + V3{0, .20f * s, .01f}, ha = {hand.x, hand.y * s, hand.z}, el = (sh + ha) * .5f + V3{-.04f, elbow_out * s, -.07f};

		b->limb(sh, el, .058f, .046f, kCloth, 6);
		b->limb(el, ha, .046f, .036f, kCloth, 6);
		b->limb(ha, ha + V3{.03f, 0, 0}, .042f, .038f, kSkin, 6);
	}
}

void leg(Build *b, V3 hip, V3 knee, V3 foot) noexcept
{
	b->limb(hip, knee, .085f, .062f, kLegs, 7);
	b->limb(knee, foot, .060f, .042f, kLegs, 7);
	b->limb(foot + V3{-.05f, 0, -.02f}, foot + V3{.13f, 0, -.035f}, .045f, .036f, kTyre, 6);
}

void bicycle(Build *b) noexcept
{
	const V3 rear = {-.52f, 0, .34f}, front = {.53f, 0, .34f}, bb = {-.08f, 0, .30f}, seat = {-.27f, 0, .93f}, steer = {.36f, 0, .86f};

	b->ring(rear, .325f, .020f, 20, kTyre);
	b->ring(front, .325f, .020f, 20, kTyre);
	b->ring(rear, .302f, .010f, 20, kRim);
	b->ring(front, .302f, .010f, 20, kRim);
	b->limb(bb, seat, .019f, .019f, kFrame, 5);
	b->limb(bb, steer, .021f, .021f, kFrame, 5);
	b->limb({-.23f, 0, .80f}, steer, .019f, .019f, kFrame, 5);
	b->limb(rear, bb, .014f, .014f, kFrame, 5);
	b->limb(rear, {-.23f, 0, .80f}, .012f, .012f, kFrame, 5);
	b->limb(front, {.33f, 0, 1.00f}, .016f, .018f, kFrame, 5);
	b->limb({.35f, .28f, 1.02f}, {.35f, -.28f, 1.02f}, .015f, .015f, kTrim, 5);
	b->box({-.42f, -.075f, .93f}, {-.16f, .075f, .985f}, .02f, kTrim);
	leg(b, {-.25f, .09f, .98f}, {.12f, .12f, .74f}, {.02f, .12f, .22f});
	leg(b, {-.25f, -.09f, .98f}, {.16f, -.12f, .92f}, {-.14f, -.12f, .46f});
	upper_body(b, {-.27f, 0, 1.04f}, {-.02f, 0, 1.43f}, {.10f, 0, 1.655f}, {.34f, .25f, 1.05f}, .05f, true);
	b->quad({-.865f, -.035f, .60f}, {-.865f, .035f, .60f}, {-.865f, .035f, .67f}, {-.865f, -.035f, .67f}, {0, 0, .6f}, kTail);
	b->limb({-.86f, 0, .46f}, {-.86f, 0, .74f}, .022f, .022f, kTrim, 5);
}

void motorbike(Build *b) noexcept
{
	const V3 rear = {-.70f, 0, .31f}, front = {.72f, 0, .31f};

	b->ring(rear, .235f, .082f, 18, kTyre);
	b->ring(front, .250f, .066f, 18, kTyre);
	b->ring(rear, .155f, .020f, 14, kRim);
	b->ring(front, .170f, .020f, 14, kRim);
	b->box({-.36f, -.17f, .24f}, {.34f, .17f, .62f}, .08f, kTrim);
	b->limb({-.20f, 0, .74f}, {.30f, 0, .84f}, .155f, .175f, kBody, 9);
	b->limb({-.86f, 0, .86f}, {-.15f, 0, .77f}, .085f, .135f, kTrim, 8);
	b->limb({.40f, 0, .96f}, {.56f, 0, .80f}, .135f, .125f, kBody, 9);
	b->limb(front, {.46f, 0, .95f}, .045f, .050f, kTrim, 6);
	b->limb(rear, {-.15f, 0, .42f}, .045f, .060f, kTrim, 6);
	b->limb({.40f, .36f, .99f}, {.40f, -.36f, .99f}, .022f, .022f, kTrim, 5);
	for (int sg = -1; sg <= 1; sg += 2) {
		float s = static_cast<float>(sg);

		leg(b, {-.22f, .12f * s, .86f}, {.20f, .24f * s, .74f}, {-.12f, .23f * s, .36f});
		b->limb({.46f, .27f * s, 1.10f}, {.45f, .37f * s, 1.12f}, .030f, .030f, kTrim, 5);
	}
	b->limb({-.60f, .19f, .38f}, {-.15f, .19f, .34f}, .055f, .045f, kRim, 7);
	upper_body(b, {-.26f, 0, .92f}, {-.02f, 0, 1.28f}, {.09f, 0, 1.47f}, {.38f, .33f, 1.01f}, .09f, true);
	b->quad({-.955f, -.10f, .835f}, {-.955f, .10f, .835f}, {-.955f, .10f, .90f}, {-.955f, -.10f, .90f}, {0, 0, .8f}, kTail);
	b->quad({.70f, -.08f, .82f}, {.70f, .08f, .82f}, {.70f, .08f, .91f}, {.70f, -.08f, .91f}, {0, 0, .8f}, kHead);
	b->quad({-.97f, -.09f, .55f}, {-.97f, .09f, .55f}, {-.96f, .09f, .68f}, {-.96f, -.09f, .68f}, {0, 0, .6f}, kPlate);
}

void person(Build *b) noexcept
{
	leg(b, {.0f, .095f, .90f}, {.14f, .10f, .50f}, {.10f, .10f, .085f});
	leg(b, {.0f, -.095f, .90f}, {.02f, -.10f, .49f}, {-.24f, -.10f, .13f});
	b->limb({0, .07f, .93f}, {0, -.07f, .93f}, .115f, .115f, kLegs, 8);
	b->limb({0, 0, .98f}, {.01f, 0, 1.18f}, .145f, .160f, kCloth, 9);
	b->limb({.01f, 0, 1.16f}, {.02f, 0, 1.34f}, .160f, .165f, kCloth, 9);
	b->limb({.02f, .13f, 1.40f}, {.02f, -.13f, 1.40f}, .078f, .078f, kCloth, 8);
	b->limb({.02f, 0, 1.43f}, {.035f, 0, 1.55f}, .052f, .052f, kSkin, 6);
	b->limb({.04f, 0, 1.60f}, {.04f, 0, 1.645f}, .098f, .105f, kSkin, 10);
	b->limb({.02f, .205f, 1.39f}, {-.07f, .245f, 1.13f}, .052f, .043f, kCloth, 6);
	b->limb({-.07f, .245f, 1.13f}, {.03f, .235f, .89f}, .042f, .034f, kCloth, 6);
	b->limb({.02f, -.205f, 1.39f}, {.06f, -.245f, 1.12f}, .052f, .043f, kCloth, 6);
	b->limb({.06f, -.245f, 1.12f}, {.22f, -.235f, .93f}, .042f, .034f, kCloth, 6);
}

/* A traffic light on its pole, its lamps facing +x: 3.5 m to the top of the lamp box, as beside a German road. */
void light(Build *b) noexcept
{
	constexpr Mat kPole = {0x35505A, 0, 60, 0, 0}, kCase = {0x081318, 0, 90, 0, 0};

	b->limb({0, 0, .05f}, {0, 0, 2.45f}, .055f, .050f, kPole, 8);
	b->limb({0, 0, 0}, {0, 0, .22f}, .095f, .085f, kPole, 8);
	b->box({-.10f, -.17f, 2.45f}, {.10f, .17f, 3.42f}, .035f, kCase);
	for (int i = 0; i < 3; i++) {
		const float z = 3.24f - .30f * static_cast<float>(i), r = .105f;
		const Mat m = {0x2A3C42, 0, 60, 0, static_cast<uint8_t>(i + 1)};

		for (int k = 0; k < 14; k++) {
			float t0 = 2 * kPi * static_cast<float>(k) / 14, t1 = 2 * kPi * static_cast<float>(k + 1) / 14;
			V3 c = {.125f, 0, z};

			b->quad(c, c, c + V3{-.02f, std::cos(t0) * r, std::sin(t0) * r}, c + V3{-.02f, std::cos(t1) * r, std::sin(t1) * r}, {0, 0, z}, m);
		}
		for (int k = 0; k < 6; k++) {	/* the hood over it */
			float t0 = kPi * static_cast<float>(k) / 6, t1 = kPi * static_cast<float>(k + 1) / 6, r2 = .125f;
			V3 a = {.10f, std::cos(t0) * r2, z + std::sin(t0) * r2}, c = {.10f, std::cos(t1) * r2, z + std::sin(t1) * r2};

			b->quad(a, c, c + V3{.14f, 0, 0}, a + V3{.14f, 0, 0}, {.1f, 0, z}, kCase);
		}
	}
}

}  // namespace

bool build_meshes(MeshSet *out) noexcept
{
	Build b = {out};

	out->v = std::unique_ptr<MeshVertex[]>(new (std::nothrow) MeshVertex[kMeshVertsMax]);
	out->index = std::unique_ptr<uint16_t[]>(new (std::nothrow) uint16_t[kMeshIndexMax]);
	if (!out->v || !out->index)
		return false;
	for (int i = 0; i < kMeshes; i++) {
		MeshPart *p = &out->part[i];

		p->first = out->n_index;
		switch (i) {
		case kMeshCar:
			car(&b);
			p->length = kCarL, p->width = kCarW, p->height = kCarH;
			break;
		case kMeshTruck:
			truck(&b);
			p->length = 8.0f, p->width = 2.5f, p->height = 3.4f;
			break;
		case kMeshBus:
			bus(&b);
			p->length = 12.0f, p->width = 2.55f, p->height = 3.1f;
			break;
		case kMeshMotorbike:
			motorbike(&b);
			p->length = 2.1f, p->width = .8f, p->height = 1.63f;
			break;
		case kMeshBicycle:
			bicycle(&b);
			p->length = 1.76f, p->width = .62f, p->height = 1.82f;
			break;
		case kMeshPerson:
			person(&b);
			p->length = .55f, p->width = .55f, p->height = 1.75f;
			break;
		case kMeshBlock:
			b.box({-.5f, -.5f, 0}, {.5f, .5f, 1}, .05f, kBody);
			break;
		default:
			light(&b);
			p->length = .3f, p->width = .36f, p->height = 3.42f;
			break;
		}
		p->count = out->n_index - p->first;
	}
	return !out->full;
}

}  // namespace sdv::scene
