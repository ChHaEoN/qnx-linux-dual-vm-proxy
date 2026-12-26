/*
 * scene_ui.cpp -- the scene's flat parts (scene_ui.hpp).
 */
#include "scene_ui.hpp"

#include <cmath>
#include <cstring>

#include "scene_font.hpp"

namespace sdv::scene {

namespace {

static_assert(kFontGlyphs <= kGlyphsMax, "the font has more glyphs than the atlas's table");

/* The next character of s[*i, n) as its code point; '?' for a byte that starts none. */
uint32_t next_code(const char *s, int n, int *i) noexcept
{
	auto at = [&](int k) { return static_cast<uint32_t>(static_cast<unsigned char>(s[k])); };
	uint32_t c = at((*i)++), low = 0x80;
	int more = c < 0x80 ? 0 : c >= 0xC2 && c < 0xE0 ? 1 : c >= 0xE0 && c < 0xF0 ? 2 : c >= 0xF0 && c < 0xF5 ? 3 : -1;

	if (more == 0)
		return c;
	if (more < 0 || *i + more > n)
		return '?';
	low = more == 1 ? 0x80 : more == 2 ? 0x800 : 0x10000;
	c &= 0x3Fu >> more;
	for (int k = 0; k < more; k++) {
		if ((at(*i + k) & 0xC0) != 0x80)
			return '?';
		c = c << 6 | (at(*i + k) & 0x3F);
	}
	*i += more;
	return c < low ? '?' : c;
}

int find(int font, uint32_t code) noexcept
{
	int lo = kFontInfo[font].first, hi = lo + kFontInfo[font].count;

	while (lo < hi) {
		int mid = (lo + hi) / 2;

		if (kFontGlyph[mid].code < code)
			lo = mid + 1;
		else
			hi = mid;
	}
	return lo < kFontInfo[font].first + kFontInfo[font].count && kFontGlyph[lo].code == code ? lo : -1;
}

int glyph_of(int font, uint32_t code) noexcept
{
	int g = find(font, code);

	if (g < 0 && code == 0xA0)
		g = find(font, ' ');
	return g >= 0 ? g : find(font, '?');
}

}  // namespace

bool build_atlas(uint8_t *atlas, Glyphs *out) noexcept
{
	int x = 1, y = 1, row = 0;

	std::memset(atlas, 0, static_cast<size_t>(kAtlasW) * kAtlasH);
	for (int f = 0; f < kFonts; f++) {
		for (int g = kFontInfo[f].first; g < kFontInfo[f].first + kFontInfo[f].count; g++) {
			const FontGlyph &d = kFontGlyph[g];
			int n = d.w * d.h, k = 0;
			uint32_t r = d.rle;

			if (x + d.w + 1 > kAtlasW) {
				x = 1;
				y += row + 1;
				row = 0;
			}
			if (y + d.h + 1 > kAtlasH)
				return false;
			out->cell[g] = {static_cast<int16_t>(x), static_cast<int16_t>(y)};
			while (k < n && r < kFontRleBytes) {
				int len = (kFontRle[r] >> 4) + 1, v = (kFontRle[r] & 15) * 17;

				r++;
				for (; len > 0 && k < n; len--, k++)
					atlas[(y + k / d.w) * kAtlasW + x + k % d.w] = static_cast<uint8_t>(v);
			}
			x += d.w + 1;
			row = d.h > row ? d.h : row;
		}
	}
	return true;
}

void Flat::start(const Glyphs *glyphs) noexcept
{
	n_ = 0;
	dropped_ = 0;
	glyphs_ = glyphs;
}

bool Flat::room(int n) noexcept
{
	if (n_ + n <= kFlatMax)
		return true;
	dropped_++;
	return false;
}

float Flat::width(int font, const char *s, int n, float scale, float spacing) noexcept
{
	float w = 0;

	for (int i = 0; i < n;) {
		int g = glyph_of(font, next_code(s, n, &i));

		if (g >= 0)
			w += static_cast<float>(kFontGlyph[g].adv64) / 64 * scale + spacing;
	}
	return w > 0 ? w - spacing : 0;
}

int Flat::fit(int font, const char *s, int n, float max) noexcept
{
	float w = 0;

	for (int i = 0; i < n;) {
		int from = i, g = glyph_of(font, next_code(s, n, &i));

		if (g >= 0)
			w += static_cast<float>(kFontGlyph[g].adv64) / 64;
		if (w > max)
			return from;
	}
	return n;
}

float Flat::text(int font, float x, float y, const char *s, int n, uint32_t colour, Align align, float scale, float spacing) noexcept
{
	const float w = width(font, s, n, scale, spacing);

	x -= align == Align::Left ? 0 : align == Align::Centre ? w / 2 : w;
	if (scale == 1) {	/* a glyph's pixels on the design's pixels: sharp where the target is the design's size */
		x = std::floor(x + 0.5f);
		y = std::floor(y + 0.5f);
	}
	for (int i = 0; i < n;) {
		int g = glyph_of(font, next_code(s, n, &i));

		if (g < 0)
			continue;
		const FontGlyph &d = kFontGlyph[g];
		if (d.w > 0 && room(6)) {
			float px = scale == 1 ? std::floor(x + 0.5f) : x;
			float x0 = px + d.x0 * scale, y0 = y + d.y0 * scale, x1 = x0 + d.w * scale, y1 = y0 + d.h * scale;
			float u0 = static_cast<float>(glyphs_->cell[g].u) / kAtlasW, v0 = static_cast<float>(glyphs_->cell[g].v) / kAtlasH;
			float u1 = u0 + static_cast<float>(d.w) / kAtlasW, v1 = v0 + static_cast<float>(d.h) / kAtlasH;
			const FlatVertex q[6] = {{x0, y0, u0, v0, 0, 0, 0, 0, colour}, {x1, y0, u1, v0, 0, 0, 0, 0, colour},
						 {x1, y1, u1, v1, 0, 0, 0, 0, colour}, {x0, y0, u0, v0, 0, 0, 0, 0, colour},
						 {x1, y1, u1, v1, 0, 0, 0, 0, colour}, {x0, y1, u0, v1, 0, 0, 0, 0, colour}};

			std::memcpy(v_ + n_, q, sizeof q);
			n_ += 6;
		}
		x += static_cast<float>(d.adv64) / 64 * scale + spacing;
	}
	return w;
}

void Flat::shape(float x0, float y0, float x1, float y1, float corner, float kind, uint32_t colour) noexcept
{
	if (!room(6))
		return;
	const float w = (x1 - x0) / 2, h = (y1 - y0) / 2, o = 1.5f;	/* o: room for the edge's soft pixel */
	const FlatVertex a = {x0 - o, y0 - o, -w - o, -h - o, w, h, corner, kind, colour};
	const FlatVertex b = {x1 + o, y0 - o, w + o, -h - o, w, h, corner, kind, colour};
	const FlatVertex c = {x1 + o, y1 + o, w + o, h + o, w, h, corner, kind, colour};
	const FlatVertex d = {x0 - o, y1 + o, -w - o, h + o, w, h, corner, kind, colour};
	const FlatVertex q[6] = {a, b, c, a, c, d};

	std::memcpy(v_ + n_, q, sizeof q);
	n_ += 6;
}

void Flat::box(float x0, float y0, float x1, float y1, float corner, uint32_t colour) noexcept
{
	shape(x0, y0, x1, y1, corner, 1, colour);
}

void Flat::outline(float x0, float y0, float x1, float y1, float corner, uint32_t colour) noexcept
{
	shape(x0, y0, x1, y1, corner, 2, colour);
}

void Flat::triangle(float ax, float ay, float bx, float by, float cx, float cy, uint32_t colour) noexcept
{
	if (!room(3))
		return;
	v_[n_++] = {ax, ay, 0, 0, 0, 0, 0, 3, colour};
	v_[n_++] = {bx, by, 0, 0, 0, 0, 0, 3, colour};
	v_[n_++] = {cx, cy, 0, 0, 0, 0, 0, 3, colour};
}

void Flat::quad(float ax, float ay, float bx, float by, float cx, float cy, float dx, float dy, uint32_t colour) noexcept
{
	triangle(ax, ay, bx, by, cx, cy, colour);
	triangle(ax, ay, cx, cy, dx, dy, colour);
}

void Flat::stroke(const float (*p)[2], int n, float w, uint32_t colour) noexcept
{
	float nx[24], ny[24];

	if (n < 2 || n > 24)
		return;
	for (int i = 0; i < n; i++) {
		float ax = p[i > 0 ? i : 1][0] - p[i > 0 ? i - 1 : 0][0], ay = p[i > 0 ? i : 1][1] - p[i > 0 ? i - 1 : 0][1];
		float bx = p[i + 1 < n ? i + 1 : i][0] - p[i + 1 < n ? i : i - 1][0], by = p[i + 1 < n ? i + 1 : i][1] - p[i + 1 < n ? i : i - 1][1];
		float la = std::hypot(ax, ay), lb = std::hypot(bx, by);

		ax /= la, ay /= la, bx /= lb, by /= lb;
		float mx = -(ay + by), my = ax + bx, l = std::hypot(mx, my), c = l / 2;
		c = c < 0.5f ? 0.5f : c;
		nx[i] = mx / l * w / 2 / c;
		ny[i] = my / l * w / 2 / c;
	}
	for (int i = 0; i + 1 < n; i++)
		quad(p[i][0] + nx[i], p[i][1] + ny[i], p[i + 1][0] + nx[i + 1], p[i + 1][1] + ny[i + 1], p[i + 1][0] - nx[i + 1],
		     p[i + 1][1] - ny[i + 1], p[i][0] - nx[i], p[i][1] - ny[i], colour);
}

}  // namespace sdv::scene
