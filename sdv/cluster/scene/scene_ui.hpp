/*
 * scene_ui.hpp -- the scene's flat parts, with no GL in them: text, round boxes, strokes and triangles written as vertices into a
 * buffer of a fixed size, and the glyph atlas they read (sdv/cluster/scene). A shape that does not fit is dropped whole and counted.
 */
#ifndef SDV_SCENE_UI_HPP
#define SDV_SCENE_UI_HPP

#include <cstdint>

namespace sdv::scene {

constexpr int kAtlasW = 1024, kAtlasH = 256;
constexpr int kFlatMax = 6 * 900;	/* vertices: 900 quads, over three times what a frame with every part asks for */

struct FlatVertex {
	float x, y, u, v;
	float half_w, half_h, corner, kind;
	uint32_t rgba;
};

constexpr uint32_t rgba(uint32_t rgb, float a) noexcept
{
	return (rgb >> 16 & 0xFF) | (rgb & 0xFF00) | (rgb & 0xFF) << 16 | static_cast<uint32_t>(a * 255.0f + 0.5f) << 24;
}

enum class Align { Left, Centre, Right };

struct Glyphs;	/* where each glyph is in the atlas */

/* Decode the glyphs into the atlas, kAtlasW x kAtlasH bytes; false when they do not fit. */
bool build_atlas(uint8_t *atlas, Glyphs *out) noexcept;

constexpr int kGlyphsMax = 512;
struct Glyphs {
	struct Cell {
		int16_t u, v;
	};
	Cell cell[kGlyphsMax];
};

class Flat {
public:
	void start(const Glyphs *glyphs) noexcept;
	const FlatVertex *vertices() const noexcept { return v_; }
	int count() const noexcept { return n_; }
	int dropped() const noexcept { return dropped_; }

	/* UTF-8 text of n bytes (bytes that are no UTF-8, and characters the font lacks, are drawn as '?'); returns its width. */
	float text(int font, float x, float y, const char *s, int n, uint32_t colour, Align align = Align::Left, float scale = 1,
		   float spacing = 0) noexcept;
	static float width(int font, const char *s, int n, float scale = 1, float spacing = 0) noexcept;
	/* The bytes of s that fit in max pixels; all of them when it fits whole. */
	static int fit(int font, const char *s, int n, float max) noexcept;

	void box(float x0, float y0, float x1, float y1, float corner, uint32_t colour) noexcept;
	void outline(float x0, float y0, float x1, float y1, float corner, uint32_t colour) noexcept;
	void triangle(float ax, float ay, float bx, float by, float cx, float cy, uint32_t colour) noexcept;
	void quad(float ax, float ay, float bx, float by, float cx, float cy, float dx, float dy, uint32_t colour) noexcept;
	/* A line of width w through n points (2..24), its corners filled. */
	void stroke(const float (*p)[2], int n, float w, uint32_t colour) noexcept;

private:
	bool room(int n) noexcept;
	void shape(float x0, float y0, float x1, float y1, float corner, float kind, uint32_t colour) noexcept;
	FlatVertex v_[kFlatMax];
	int n_ = 0, dropped_ = 0;
	const Glyphs *glyphs_ = nullptr;
};

}  // namespace sdv::scene

#endif  // SDV_SCENE_UI_HPP
