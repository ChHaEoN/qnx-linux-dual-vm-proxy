/*
 * scene.cpp -- the street scene's frame (scene.hpp): what the view says, laid out, written into fixed buffers and drawn with
 * OpenGL ES 3.0. The order is the painter's: the ground, the pack's lines, shadows and the path; then, with depth, the objects, the
 * buildings over them and the car; then the lamps' glow and the flat parts.
 */
#include "scene.hpp"

#include <GLES3/gl3.h>

#include <cmath>
#include <cstddef>
#include <cstdio>
#include <cstring>
#include <new>
#include <utility>

#include "scene_car.hpp"
#include "scene_font.hpp"
#include "scene_geom.hpp"
#include "scene_mesh.hpp"
#include "scene_shaders.hpp"
#include "scene_ui.hpp"

namespace sdv::scene {

namespace {

/* ------------------------------------------------------------------ the layout's numbers: the CPU renderer's (cl_r2_layout.h) */
struct Camera {
	float cx, horizon, focal, height, depth;	/* design px, design px, design px, m, the car's rear in m */
	float down, along;				/* the pitch's sine and cosine */
};
constexpr float kMiddleM = 2.38f;		/* the car's middle is this far ahead of its rear */
constexpr Camera kManual = {1015, 340, 880, 5.5f, 11.0f - kMiddleM, 3266 / 16384.0f, 16055 / 16384.0f};
constexpr Camera kAuto = {960, 330, 1150, 6.6f, 13.0f - kMiddleM, 3686 / 16384.0f, 15964 / 16384.0f};
constexpr int kBackW = kDesignW / 2, kBackH = kDesignH / 2;	/* the baked background: it has no fine detail */
constexpr float kRearM = 1.0f;			/* base_link, the rear axle, is this far ahead of the car's rear */
constexpr float kFar = 260.0f;			/* nothing of the pack is drawn farther away, in metres of depth */
constexpr float kClipNear = 1.0f, kClipFar = 600.0f;
constexpr float kPathHalfM = 0.95f;
constexpr float kPi = 3.14159265f;
constexpr uint32_t kCyan = 0x38E1FF, kTurquoise = 0x2BF5C4;
constexpr uint32_t kText1 = 0xE8FBFF, kText2 = 0x9CC0CA, kText3 = 0x6E939E, kGlassColour = 0x0A1C22, kHair = 0x3A5862;
constexpr uint32_t kCarPaint = 0x4F8B9A, kRiderPaint = 0x5F9FAE;

/* ------------------------------------------------------------------ the buffers' fixed sizes */
constexpr int kInstanceMax = CL_QM_OBJ_MAX + kPeopleMax + kLightsMax;
constexpr int kPathSub = 4;			/* pieces each of the path's steps is cut into */
constexpr int kDecalMax = 6 * ((CL_QM_PATH_MAX - 1) * kPathSub + kInstanceMax + 32);
constexpr int kGlowMax = 6 * (2 * CL_QM_OBJ_MAX + kLightsMax + 2);
constexpr int kRangesMax = 48;			/* draws of one layer: neighbouring tiles are joined, and past this the gaps are drawn too */
constexpr int kRing = 3;			/* sets of the frame's buffers, so that a frame waits for none the GPU still reads */

struct FrameBlock {
	float cam[4], depth[4], view[4], pose[4], accent[4], mask[4], field[4], near[4], tilt[4];
};

struct Instance {
	float ahead, left, cos, sin;
	float sx, sy, sz, lamps;
	float r, g, b, lit;
};

struct DecalVertex {
	float ahead, left, u, v;
	float par[4];
	uint32_t rgba;
};

struct GlowVertex {
	float ahead, left, up, size, u, v;
	uint32_t rgba;
};

constexpr size_t kInstanceBytes = sizeof(Instance) * kInstanceMax;
constexpr size_t kDecalAt = kInstanceBytes, kDecalBytes = sizeof(DecalVertex) * kDecalMax;
constexpr size_t kGlowAt = kDecalAt + kDecalBytes, kGlowBytes = sizeof(GlowVertex) * kGlowMax;
constexpr size_t kFlatAt = kGlowAt + kGlowBytes, kFlatBytes = sizeof(FlatVertex) * kFlatMax;
constexpr size_t kFrameBytes = kFlatAt + kFlatBytes;

float lerp(float a, float b, float k) noexcept { return a + (b - a) * k; }
float clamp(float v, float lo, float hi) noexcept { return v < lo ? lo : v > hi ? hi : v; }
float red(uint32_t c) noexcept { return static_cast<float>(c >> 16 & 0xFF) / 255; }
float green(uint32_t c) noexcept { return static_cast<float>(c >> 8 & 0xFF) / 255; }
float blue(uint32_t c) noexcept { return static_cast<float>(c & 0xFF) / 255; }
uint32_t mix(uint32_t a, uint32_t b, float k) noexcept
{
	uint32_t r = 0;

	for (int s = 0; s < 24; s += 8)
		r |= static_cast<uint32_t>(lerp(static_cast<float>(a >> s & 0xFF), static_cast<float>(b >> s & 0xFF), k) + 0.5f) << s;
	return r;
}

const void *at(size_t offset) noexcept { return reinterpret_cast<const void *>(offset); }

void attribute(GLuint i, GLint n, GLenum type, bool normal, size_t stride, size_t offset, GLuint divisor = 0) noexcept
{
	glEnableVertexAttribArray(i);
	glVertexAttribPointer(i, n, type, normal ? GL_TRUE : GL_FALSE, static_cast<GLsizei>(stride), at(offset));
	glVertexAttribDivisor(i, divisor);
}

GLuint texture(int w, int h, const uint8_t *bytes, bool levels) noexcept
{
	GLuint t = 0;

	glGenTextures(1, &t);
	glBindTexture(GL_TEXTURE_2D, t);
	glPixelStorei(GL_UNPACK_ALIGNMENT, 1);
	glTexImage2D(GL_TEXTURE_2D, 0, GL_R8, w, h, 0, GL_RED, GL_UNSIGNED_BYTE, bytes);
	if (levels)
		glGenerateMipmap(GL_TEXTURE_2D);
	glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, levels ? GL_LINEAR_MIPMAP_LINEAR : GL_LINEAR);
	glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_LINEAR);
	glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, GL_CLAMP_TO_EDGE);
	glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE);
	return t;
}

GLuint buffer(GLenum target, size_t bytes, const void *data, GLenum use) noexcept
{
	GLuint b = 0;

	glGenBuffers(1, &b);
	glBindBuffer(target, b);
	glBufferData(target, static_cast<GLsizeiptr>(bytes), data, use);
	return b;
}

void say(char *why, int why_len, const char *text) noexcept
{
	if (why != nullptr && why_len > 0)
		std::snprintf(why, static_cast<size_t>(why_len), "%s", text);
}

int length(const char *s) noexcept { return static_cast<int>(std::strlen(s)); }

/* A distance in words: to 5 m below 100 m, to 10 m below 1 km, then kilometres with one decimal up to 100. Returns the number's
 * length; the unit goes to unit. */
int distance(uint32_t dm, char *out, size_t size, const char **unit) noexcept
{
	uint32_t m = dm / 10, step = m < 100 ? 5 : 10, hm = (m + 50) / 100;

	m = (m + step / 2) / step * step;
	if (m < 1000) {
		*unit = "m";
		return std::snprintf(out, size, "%u", static_cast<unsigned>(m));
	}
	*unit = "km";
	if (hm < 1000)
		return std::snprintf(out, size, "%u.%u", static_cast<unsigned>(hm / 10), static_cast<unsigned>(hm % 10));
	return std::snprintf(out, size, "%u", static_cast<unsigned>((hm + 5) / 10));
}

/* The part of the ground line a..b (ahead, left) between two places ahead; false when none is. */
bool cut(float (&a)[2], float (&b)[2], float lo, float hi) noexcept
{
	for (int end = 0; end < 2; end++) {
		float *p = end ? b : a, *q = end ? a : b;

		if (p[0] < lo || p[0] > hi) {
			float to = p[0] < lo ? lo : hi, d = q[0] - p[0];

			if ((p[0] < lo && q[0] < lo) || (p[0] > hi && q[0] > hi) || d == 0)
				return false;
			p[1] += (q[1] - p[1]) * (to - p[0]) / d;
			p[0] = to;
		}
	}
	return true;
}

}  // namespace

const char *kind_name(int kind) noexcept
{
	static const char *const name[kKinds] = {"road", "lanes", "path", "cars", "trucks", "two-wheelers", "people", "others", "buildings",
						 "lights", "ego", "brackets", "card", "limit", "notice", "credit", "stubs"};

	return kind >= 0 && kind < kKinds ? name[kind] : "";
}

struct Scene::Impl {
	GLuint ground = 0, line = 0, building = 0, mesh = 0, decal = 0, glow = 0, flat = 0, sprite = 0;	/* programs */
	GLuint frame_ubo[kRing] = {}, frame_vbo[kRing] = {};
	GLuint mesh_vbo = 0, mesh_ibo = 0, line_vbo = 0, line_ibo = 0, building_vbo = 0, building_ibo = 0;
	GLuint vao_none = 0, vao_line = 0, vao_building = 0;
	GLuint vao_mesh[kRing] = {}, vao_decal[kRing] = {}, vao_glow[kRing] = {}, vao_flat[kRing] = {};
	GLuint atlas = 0, field = 0, back = 0, car_tex[kCarPictures] = {};
	int car_size[kCarPictures][3] = {};	/* width, height, the top under the horizon */
	GLint car_box = -1;
	MeshPart part[kMeshes];
	Glyphs glyphs;
	Geometry geom;		/* the tiles and sizes; its vertices are GL's once loaded */
	const cl_map *map = nullptr;
	int ring = 0;

	/* The frame being put together. */
	Camera cam = kManual;
	float base = 0, anim = 0;
	float mask_x0 = 0, mask_x1 = 0, mask_soft = 1;		/* the scene's soft edges, in design pixels */
	uint32_t accent = kCyan;
	uint32_t hide = 0;
	bool pack = false;
	float move_x = 0, move_y = 0, move_c = 1, move_s = 0;	/* the car's way since the datagram, in its frame */
	double pose_x = 0, pose_y = 0;				/* the car in the pack's metres */
	float pose_c = 1, pose_s = 0;
	Instance instance[kInstanceMax];
	Instance sorted[kInstanceMax];
	int mesh_first[kMeshes + 1] = {};
	uint8_t mesh_of[kInstanceMax] = {};
	int n_instance = 0;
	float frame[kInstanceMax][5];	/* the objects' screen boxes and depths, for the corners round them */
	int n_frame = 0;
	DecalVertex decals[kDecalMax];
	int n_decal = 0;
	GlowVertex glows[kGlowMax];
	int n_glow = 0;
	float ego_box[4] = {};		/* the car's picture, design pixels */
	int ego_picture = -1;		/* -1: left out */
	int dropped = 0;
	Flat ui;
	Report rep;

	~Impl();
	bool setup(char *why, int why_len) noexcept;
	GLuint program(const char *name, const char *vs1, const char *vs2, const char *fs1, const char *fs2, char *why, int why_len) noexcept;
	bool bake(char *why, int why_len) noexcept;
	void free_map() noexcept;
	MapResult load_map(const cl_map *m) noexcept;

	bool shown(int kind) const noexcept { return (hide >> kind & 1u) == 0; }
	void to_car(float ahead, float left, float *a, float *l) const noexcept;
	bool screen(float ahead, float left, float up, float *x, float *y) const noexcept;
	void count(int kind, float x0, float y0, float x1, float y1) noexcept;
	void place(const cl_qm_ctx &qm, bool fresh) noexcept;
	void add_decal(const DecalVertex &a, const DecalVertex &b, const DecalVertex &c) noexcept;
	void add_shadow(float ahead, float left, float c, float s, float l, float w, float out, float a) noexcept;
	void add_glow(float ahead, float left, float up, float size, uint32_t colour, float a) noexcept;
	bool add_instance(int mesh_id, const Instance &i) noexcept;
	void body_box(const Instance &i, float l, float w, float h, float roof, float *box) const noexcept;
	void turned(Instance *i, float ahead, float left, float heading) const noexcept;
	void objects(const cl_qm &v) noexcept;
	void extras(const Extras &e) noexcept;
	void sort_instances() noexcept;
	void path(const cl_qm &v) noexcept;
	void path_arrow(const float (*p)[2], const float *run, int n, uint8_t turn) noexcept;
	void stubs() noexcept;
	bool load_car() noexcept;
	void ego(int anim_q) noexcept;
	void framed(const float *box, float z) noexcept;
	void brackets() noexcept;
	void bracket(const float *box, float z) noexcept;
	void card(const cl_qm &v) noexcept;
	void turn_icon(uint8_t turn, float x, float y, uint32_t colour) noexcept;
	void limit(const cl_qm &v) noexcept;
	void chip(const char *title, const char *sub, int icon) noexcept;
	void notice(const cl_qm_ctx &qm) noexcept;
	void credit(const cl_qm &v) noexcept;
	void measure_pack() noexcept;
	int ranges(const Layer &layer, float near_depth, uint32_t (*out)[2]) const noexcept;
	void draw_ranges(const uint32_t (*r)[2], int n) noexcept;
	void draw_meshes(int r) noexcept;
	void drawn(uint32_t vertices, uint32_t instances = 1) noexcept;
};

/* ------------------------------------------------------------------ start and end */

Scene::Scene(std::unique_ptr<Impl> impl) noexcept : impl_(std::move(impl)) {}
Scene::~Scene() = default;

Scene::Impl::~Impl()
{
	const GLuint programs[] = {ground, line, building, mesh, decal, glow, flat, sprite};
	const GLuint buffers[] = {mesh_vbo, mesh_ibo, line_vbo, line_ibo, building_vbo, building_ibo};
	const GLuint arrays[] = {vao_none, vao_line, vao_building};
	const GLuint textures[] = {atlas, field, back};

	for (GLuint p : programs)
		glDeleteProgram(p);
	glDeleteBuffers(6, buffers);
	glDeleteBuffers(kRing, frame_ubo);
	glDeleteBuffers(kRing, frame_vbo);
	glDeleteVertexArrays(3, arrays);
	glDeleteVertexArrays(kRing, vao_mesh);
	glDeleteVertexArrays(kRing, vao_decal);
	glDeleteVertexArrays(kRing, vao_glow);
	glDeleteVertexArrays(kRing, vao_flat);
	glDeleteTextures(3, textures);
	glDeleteTextures(kCarPictures, car_tex);
}

GLuint Scene::Impl::program(const char *name, const char *vs1, const char *vs2, const char *fs1, const char *fs2, char *why,
			    int why_len) noexcept
{
	const GLenum types[2] = {GL_VERTEX_SHADER, GL_FRAGMENT_SHADER};
	const char *const text[2][3] = {{kCommon, vs1, vs2}, {kCommon, fs1, fs2}};
	char log[512] = "", all[600];
	GLuint p = glCreateProgram(), s[2];
	GLint ok = 0;

	for (int i = 0; i < 2; i++) {
		s[i] = glCreateShader(types[i]);
		glShaderSource(s[i], 3, text[i], nullptr);
		glCompileShader(s[i]);
		glGetShaderiv(s[i], GL_COMPILE_STATUS, &ok);
		if (!ok && log[0] == 0)
			glGetShaderInfoLog(s[i], sizeof log, nullptr, log);
		glAttachShader(p, s[i]);
	}
	glLinkProgram(p);
	glGetProgramiv(p, GL_LINK_STATUS, &ok);
	if (!ok && log[0] == 0)
		glGetProgramInfoLog(p, sizeof log, nullptr, log);
	glDeleteShader(s[0]);
	glDeleteShader(s[1]);
	if (!ok) {
		std::snprintf(all, sizeof all, "%s: %s", name, log);
		say(why, why_len, all);
		glDeleteProgram(p);
		return 0;
	}
	const GLuint block = glGetUniformBlockIndex(p, "Frame");
	if (block != GL_INVALID_INDEX)
		glUniformBlockBinding(p, block, 0);
	const GLint sampler = glGetUniformLocation(p, "u_back");
	if (sampler >= 0) {
		glUseProgram(p);
		glUniform1i(sampler, 1);
		glUseProgram(0);
	}
	return p;
}

/* The background of both layouts, without and with the settled road (kBakeF), into four layers. The caller's framebuffer and viewport
 * are put back. */
bool Scene::Impl::bake(char *why, int why_len) noexcept
{
	struct Side {
		const Camera &cam;
		float a[4], b[4], e[4], horizon[4], glow[3];
	};
	static const Side side[2] = {
		{kManual, {700, 1330, .30f, 330}, {.60f, 1000, 340, 760}, {220, 1, 0, 0}, {12, 74, 90, 0}, {56, 225, 255}},
		{kAuto, {260, 1660, .55f, 700}, {.45f, 960, 360, 1300}, {300, 0, 0, 0}, {10, 74, 62, 0}, {43, 245, 196}}};
	const GLuint p = program("background", kGroundV, "", kBakeF, "", why, why_len);
	GLint bound = 0, view[4];
	GLuint fb = 0;
	bool whole = true;

	if (p == 0)
		return false;
	glGetIntegerv(GL_FRAMEBUFFER_BINDING, &bound);
	glGetIntegerv(GL_VIEWPORT, view);
	glGenTextures(1, &back);
	glBindTexture(GL_TEXTURE_2D_ARRAY, back);
	glTexStorage3D(GL_TEXTURE_2D_ARRAY, 1, GL_RGB10_A2, kBackW, kBackH, 4);
	glTexParameteri(GL_TEXTURE_2D_ARRAY, GL_TEXTURE_MIN_FILTER, GL_LINEAR);
	glTexParameteri(GL_TEXTURE_2D_ARRAY, GL_TEXTURE_MAG_FILTER, GL_LINEAR);
	glTexParameteri(GL_TEXTURE_2D_ARRAY, GL_TEXTURE_WRAP_S, GL_CLAMP_TO_EDGE);
	glTexParameteri(GL_TEXTURE_2D_ARRAY, GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE);
	glGenFramebuffers(1, &fb);
	glBindFramebuffer(GL_FRAMEBUFFER, fb);
	glViewport(0, 0, kBackW, kBackH);
	glDisable(GL_SCISSOR_TEST);
	glDisable(GL_DEPTH_TEST);
	glDisable(GL_CULL_FACE);
	glDisable(GL_BLEND);
	glUseProgram(p);
	glBindVertexArray(vao_none);
	for (int i = 0; i < 4; i++) {
		const Side &l = side[i / 2];
		const Camera &c = l.cam;
		float look[24] = {c.cx, c.horizon, c.focal, c.height, c.down, c.along, c.depth + kMiddleM, static_cast<float>(i % 2)};

		std::memcpy(look + 8, l.a, sizeof l.a);
		std::memcpy(look + 12, l.b, sizeof l.b);
		std::memcpy(look + 16, l.e, sizeof l.e);
		std::memcpy(look + 20, l.horizon, sizeof l.horizon);
		glUniform4fv(glGetUniformLocation(p, "u_look"), 6, look);
		glUniform3fv(glGetUniformLocation(p, "u_glow"), 1, l.glow);
		glFramebufferTextureLayer(GL_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, back, 0, i);
		whole = whole && glCheckFramebufferStatus(GL_FRAMEBUFFER) == GL_FRAMEBUFFER_COMPLETE;
		if (whole)
			glDrawArrays(GL_TRIANGLES, 0, 3);
	}
	glBindVertexArray(0);
	glUseProgram(0);
	glBindFramebuffer(GL_FRAMEBUFFER, static_cast<GLuint>(bound));
	glViewport(view[0], view[1], view[2], view[3]);
	glDeleteFramebuffers(1, &fb);
	glDeleteProgram(p);
	if (!whole)
		say(why, why_len, "the background: GL cannot draw into its texture");
	return whole;
}

bool Scene::Impl::setup(char *why, int why_len) noexcept
{
	MeshSet set;
	std::unique_ptr<uint8_t[]> pixels(new (std::nothrow) uint8_t[static_cast<size_t>(kAtlasW) * kAtlasH]);
	const uint8_t nothing[1] = {0};

	while (glGetError() != GL_NO_ERROR) {
	}
	if (!pixels || !build_meshes(&set) || !build_atlas(pixels.get(), &glyphs)) {
		say(why, why_len, "the meshes or the atlas: no memory, or a fixed size is too small");
		return false;
	}
	if ((ground = program("ground", kGroundV, "", kLight, kGroundF, why, why_len)) == 0
	    || (line = program("line", kProject, kLineV, kLight, kLineF, why, why_len)) == 0
	    || (building = program("building", kProject, kBuildingV, kLight, kBuildingF, why, why_len)) == 0
	    || (mesh = program("mesh", kProject, kMeshV, kLight, kMeshF, why, why_len)) == 0
	    || (decal = program("decal", kProject, kDecalV, kLight, kDecalF, why, why_len)) == 0
	    || (glow = program("glow", kProject, kGlowV, kLight, kGlowF, why, why_len)) == 0
	    || (flat = program("flat", kFlatV, "", kFlatF, "", why, why_len)) == 0
	    || (sprite = program("car", kCarV, "", kCarF, "", why, why_len)) == 0)
		return false;
	if (!load_car()) {
		say(why, why_len, "the car's pictures: no memory, or their data is damaged");
		return false;
	}
	for (int i = 0; i < kMeshes; i++)
		part[i] = set.part[i];
	atlas = texture(kAtlasW, kAtlasH, pixels.get(), false);
	field = texture(1, 1, nothing, false);
	glGenVertexArrays(1, &vao_none);
	glGenVertexArrays(kRing, vao_mesh);
	glGenVertexArrays(kRing, vao_decal);
	glGenVertexArrays(kRing, vao_glow);
	glGenVertexArrays(kRing, vao_flat);
	glBindVertexArray(0);
	mesh_vbo = buffer(GL_ARRAY_BUFFER, sizeof(MeshVertex) * set.n_v, set.v.get(), GL_STATIC_DRAW);
	mesh_ibo = buffer(GL_ELEMENT_ARRAY_BUFFER, sizeof(uint16_t) * set.n_index, set.index.get(), GL_STATIC_DRAW);
	for (int i = 0; i < kRing; i++) {
		frame_ubo[i] = buffer(GL_UNIFORM_BUFFER, sizeof(FrameBlock), nullptr, GL_DYNAMIC_DRAW);
		frame_vbo[i] = buffer(GL_ARRAY_BUFFER, kFrameBytes, nullptr, GL_DYNAMIC_DRAW);
		glBindVertexArray(vao_decal[i]);
		attribute(0, 2, GL_FLOAT, false, sizeof(DecalVertex), kDecalAt + offsetof(DecalVertex, ahead));
		attribute(1, 2, GL_FLOAT, false, sizeof(DecalVertex), kDecalAt + offsetof(DecalVertex, u));
		attribute(2, 4, GL_FLOAT, false, sizeof(DecalVertex), kDecalAt + offsetof(DecalVertex, par));
		attribute(3, 4, GL_UNSIGNED_BYTE, true, sizeof(DecalVertex), kDecalAt + offsetof(DecalVertex, rgba));
		glBindVertexArray(vao_glow[i]);
		attribute(0, 4, GL_FLOAT, false, sizeof(GlowVertex), kGlowAt + offsetof(GlowVertex, ahead));
		attribute(1, 2, GL_FLOAT, false, sizeof(GlowVertex), kGlowAt + offsetof(GlowVertex, u));
		attribute(2, 4, GL_UNSIGNED_BYTE, true, sizeof(GlowVertex), kGlowAt + offsetof(GlowVertex, rgba));
		glBindVertexArray(vao_flat[i]);
		attribute(0, 2, GL_FLOAT, false, sizeof(FlatVertex), kFlatAt + offsetof(FlatVertex, x));
		attribute(1, 2, GL_FLOAT, false, sizeof(FlatVertex), kFlatAt + offsetof(FlatVertex, u));
		attribute(2, 4, GL_FLOAT, false, sizeof(FlatVertex), kFlatAt + offsetof(FlatVertex, half_w));
		attribute(3, 4, GL_UNSIGNED_BYTE, true, sizeof(FlatVertex), kFlatAt + offsetof(FlatVertex, rgba));
		glBindVertexArray(vao_mesh[i]);
		attribute(4, 4, GL_FLOAT, false, sizeof(Instance), offsetof(Instance, ahead), 1);
		attribute(5, 4, GL_FLOAT, false, sizeof(Instance), offsetof(Instance, sx), 1);
		attribute(6, 4, GL_FLOAT, false, sizeof(Instance), offsetof(Instance, r), 1);
		glBindBuffer(GL_ARRAY_BUFFER, mesh_vbo);
		attribute(0, 3, GL_FLOAT, false, sizeof(MeshVertex), offsetof(MeshVertex, x));
		attribute(1, 3, GL_BYTE, true, sizeof(MeshVertex), offsetof(MeshVertex, nx));
		attribute(2, 4, GL_UNSIGNED_BYTE, true, sizeof(MeshVertex), offsetof(MeshVertex, r));
		attribute(3, 4, GL_UNSIGNED_BYTE, true, sizeof(MeshVertex), offsetof(MeshVertex, paint));
		glBindBuffer(GL_ELEMENT_ARRAY_BUFFER, mesh_ibo);
		glBindVertexArray(0);
	}
	if (!bake(why, why_len))
		return false;
	if (glGetError() != GL_NO_ERROR) {
		say(why, why_len, "GL refused a buffer or a texture");
		return false;
	}
	return true;
}

std::unique_ptr<Scene> Scene::create(char *why, int why_len) noexcept
{
	say(why, why_len, "");
	std::unique_ptr<Impl> impl(new (std::nothrow) Impl);
	if (!impl) {
		say(why, why_len, "no memory");
		return nullptr;
	}
	if (!impl->setup(why, why_len))
		return nullptr;
	return std::unique_ptr<Scene>(new (std::nothrow) Scene(std::move(impl)));
}

/* ------------------------------------------------------------------ the pack */

void Scene::Impl::free_map() noexcept
{
	const GLuint b[4] = {line_vbo, line_ibo, building_vbo, building_ibo}, a[2] = {vao_line, vao_building};

	glDeleteBuffers(4, b);
	glDeleteVertexArrays(2, a);
	line_vbo = line_ibo = building_vbo = building_ibo = vao_line = vao_building = 0;
	geom = Geometry();
	map = nullptr;
}

MapResult Scene::Impl::load_map(const cl_map *m) noexcept
{
	free_map();
	if (m == nullptr)
		return MapResult::Ok;
	GeomResult r = build_geometry(*m, &geom);
	if (r != GeomResult::Ok) {
		free_map();
		return r == GeomResult::TooBig ? MapResult::TooBig : MapResult::NoMemory;
	}
	while (glGetError() != GL_NO_ERROR) {
	}
	glGenVertexArrays(1, &vao_line);
	glBindVertexArray(vao_line);
	line_vbo = buffer(GL_ARRAY_BUFFER, sizeof(LineVertex) * geom.n_line_v, geom.line_v.get(), GL_STATIC_DRAW);
	line_ibo = buffer(GL_ELEMENT_ARRAY_BUFFER, sizeof(uint32_t) * geom.lines.n_index, geom.lines.index.get(), GL_STATIC_DRAW);
	attribute(0, 2, GL_FLOAT, false, sizeof(LineVertex), offsetof(LineVertex, x));
	attribute(1, 2, GL_FLOAT, false, sizeof(LineVertex), offsetof(LineVertex, nx));
	attribute(2, 2, GL_FLOAT, false, sizeof(LineVertex), offsetof(LineVertex, s));
	glGenVertexArrays(1, &vao_building);
	glBindVertexArray(vao_building);
	building_vbo = buffer(GL_ARRAY_BUFFER, sizeof(BuildingVertex) * geom.n_building_v, geom.building_v.get(), GL_STATIC_DRAW);
	building_ibo = buffer(GL_ELEMENT_ARRAY_BUFFER, sizeof(uint32_t) * geom.buildings.n_index, geom.buildings.index.get(), GL_STATIC_DRAW);
	attribute(0, 3, GL_FLOAT, false, sizeof(BuildingVertex), offsetof(BuildingVertex, x));
	attribute(1, 3, GL_FLOAT, false, sizeof(BuildingVertex), offsetof(BuildingVertex, nx));
	attribute(2, 2, GL_FLOAT, false, sizeof(BuildingVertex), offsetof(BuildingVertex, from));
	glBindVertexArray(0);
	glDeleteTextures(1, &field);
	field = texture(geom.field_w, geom.field_h, geom.field.get(), true);
	if (glGetError() != GL_NO_ERROR) {
		free_map();
		return MapResult::GlError;
	}
	geom.line_v.reset();		/* GL has them now; the tiles stay */
	geom.building_v.reset();
	geom.lines.index.reset();
	geom.buildings.index.reset();
	geom.field.reset();
	map = m;
	return MapResult::Ok;
}

MapResult Scene::set_map(const cl_map *map) noexcept
{
	return impl_->load_map(map);
}

/* ------------------------------------------------------------------ places */

/* A place in the datagram's car frame (metres) to the car's frame now. */
void Scene::Impl::to_car(float ahead, float left, float *a, float *l) const noexcept
{
	float x = ahead - move_x, y = left - move_y;

	*a = move_c * x + move_s * y;
	*l = move_c * y - move_s * x;
}

bool Scene::Impl::screen(float ahead, float left, float up, float *x, float *y) const noexcept
{
	const float z = ahead + base, over = up - cam.height, w = z * cam.along - over * cam.down;

	if (z < kClipNear || w < kClipNear)
		return false;
	*x = cam.cx - cam.focal * left / w;
	*y = cam.horizon + cam.focal * (cam.down / cam.along - (over * cam.along + z * cam.down) / w);
	return true;
}

/* One more of a kind, with its box; a box outside the picture counts nothing. */
void Scene::Impl::count(int kind, float x0, float y0, float x1, float y1) noexcept
{
	KindReport *k = &rep.kind[kind];

	x0 = clamp(x0, 0, kDesignW);
	x1 = clamp(x1, 0, kDesignW);
	y0 = clamp(y0, 0, kDesignH);
	y1 = clamp(y1, 0, kDesignH);
	if (x1 <= x0 || y1 <= y0)
		return;
	if (k->count++ == 0) {
		k->x0 = x0, k->y0 = y0, k->x1 = x1, k->y1 = y1;
		return;
	}
	k->x0 = x0 < k->x0 ? x0 : k->x0;
	k->y0 = y0 < k->y0 ? y0 : k->y0;
	k->x1 = x1 > k->x1 ? x1 : k->x1;
	k->y1 = y1 > k->y1 ? y1 : k->y1;
}

/* Where the car is now: the datagram's pose moved on by its own speed and yaw rate for its age and the time since it came. The
 * step lets that sum reach CL_QM_FRESH_MS and no more. */
void Scene::Impl::place(const cl_qm_ctx &qm, bool fresh) noexcept
{
	const cl_qm &v = qm.view;

	move_x = move_y = move_s = 0;
	move_c = 1;
	if (!fresh)
		return;
	const float t = clamp(static_cast<float>(cl_qm_since_accepted(&qm)) + v.pose_age_ms, 0, CL_QM_FRESH_MS) * 0.001f;
	const float way = static_cast<float>(v.speed_cms) * 0.01f * t, turn = static_cast<float>(v.yaw_mrads) * 0.001f * t;
	const double h = static_cast<double>(v.heading_cdeg) * (3.14159265358979 / 18000.0), c = std::cos(h), s = std::sin(h);

	move_x = way * std::cos(turn / 2);
	move_y = way * std::sin(turn / 2);
	move_c = std::cos(turn);
	move_s = std::sin(turn);
	pose_x = static_cast<double>(static_cast<int64_t>(v.x_cm) - geom.ox_cm) * 0.01 + c * static_cast<double>(move_x) - s * static_cast<double>(move_y);
	pose_y = static_cast<double>(static_cast<int64_t>(v.y_cm) - geom.oy_cm) * 0.01 + s * static_cast<double>(move_x) + c * static_cast<double>(move_y);
	pose_c = static_cast<float>(std::cos(h + static_cast<double>(turn)));
	pose_s = static_cast<float>(std::sin(h + static_cast<double>(turn)));
}

/* An instance's place and heading (radians), from the datagram's car frame. */
void Scene::Impl::turned(Instance *i, float ahead, float left, float heading) const noexcept
{
	const float c = std::cos(heading), s = std::sin(heading);

	to_car(ahead, left, &i->ahead, &i->left);
	i->cos = c * move_c + s * move_s;
	i->sin = s * move_c - c * move_s;
}

/* ------------------------------------------------------------------ what is written into the frame's buffers */

void Scene::Impl::add_decal(const DecalVertex &a, const DecalVertex &b, const DecalVertex &c) noexcept
{
	if (n_decal + 3 > kDecalMax) {
		dropped++;
		return;
	}
	decals[n_decal++] = a;
	decals[n_decal++] = b;
	decals[n_decal++] = c;
}

void Scene::Impl::add_shadow(float ahead, float left, float c, float s, float l, float w, float out, float a) noexcept
{
	static const float corner[4][2] = {{-1, -1}, {1, -1}, {1, 1}, {-1, 1}};
	DecalVertex v[4];

	for (int i = 0; i < 4; i++) {
		float x = corner[i][0] * (l / 2 + out), y = corner[i][1] * (w / 2 + out);

		v[i] = {ahead + c * x - s * y, left + s * x + c * y, x, y, {l / 2 - .12f, w / 2 - .12f, out, 0}, rgba(0x000000, a)};
	}
	add_decal(v[0], v[1], v[2]);
	add_decal(v[0], v[2], v[3]);
}

void Scene::Impl::add_glow(float ahead, float left, float up, float size, uint32_t colour, float a) noexcept
{
	static const float corner[6][2] = {{-1, -1}, {1, -1}, {1, 1}, {-1, -1}, {1, 1}, {-1, 1}};

	if (ahead + base < kClipNear + 1)
		return;
	if (n_glow + 6 > kGlowMax) {
		dropped++;
		return;
	}
	for (const auto &c : corner)
		glows[n_glow++] = {ahead, left, up, size, c[0], c[1], rgba(colour, a)};
}

bool Scene::Impl::add_instance(int mesh_id, const Instance &i) noexcept
{
	if (n_instance >= kInstanceMax) {
		dropped++;
		return false;
	}
	mesh_of[n_instance] = static_cast<uint8_t>(mesh_id);
	instance[n_instance++] = i;
	return true;
}

/* The screen box round a block of l x w x h standing at the instance's place: x0 y0 x1 y1, x1 < x0 when it is not in view. A car is
 * lower at its ends and narrower at its roof, which the box is told by roof: the share of length and width its full height has. */
void Scene::Impl::body_box(const Instance &i, float l, float w, float h, float roof, float *box) const noexcept
{
	box[0] = box[1] = 1e9f;
	box[2] = box[3] = -1e9f;
	for (int k = 0; k < 12; k++) {
		const float share = k < 8 ? 1 : roof, up = k < 4 ? 0 : k < 8 ? (roof < 1 ? .62f : 1.0f) * h : h;
		const float x = (k & 1 ? l : -l) / 2 * share, y = (k & 2 ? w : -w) / 2 * share;
		float sx, sy;

		if (!screen(i.ahead + i.cos * x - i.sin * y, i.left + i.sin * x + i.cos * y, up, &sx, &sy)) {
			box[0] = 1;
			box[2] = 0;
			return;
		}
		box[0] = sx < box[0] ? sx : box[0];
		box[1] = sy < box[1] ? sy : box[1];
		box[2] = sx > box[2] ? sx : box[2];
		box[3] = sy > box[3] ? sy : box[3];
	}
}

/* The autopilot layout's corners round what it has in its lists; only round the nearer ones, where each can be told apart. */
void Scene::Impl::bracket(const float *b, float z) noexcept
{
	if (anim <= 0 || !shown(kBrackets) || b[2] - b[0] > 900)
		return;
	const float x0 = std::floor(b[0] - 5), y0 = std::floor(b[1] - 5), x1 = std::ceil(b[2] + 5), y1 = std::ceil(b[3] + 3), w = 2.5f;
	const float lx = clamp((x1 - x0) * 0.26f, 7, 40), ly = clamp((y1 - y0) * 0.26f, 7, 40);
	/* As faint as what they frame, at the scene's edges. */
	const float mid = (b[0] + b[2]) / 2, in = clamp((mid - mask_x0) / mask_soft, 0, 1) * clamp((mask_x1 - mid) / mask_soft, 0, 1)
			 * clamp((58 - z) / 20, 0, 1);
	const uint32_t c = rgba(accent, 0.95f * anim * in);

	if (in <= 0)
		return;
	ui.box(x0, y0, x0 + lx, y0 + w, 0, c);
	ui.box(x0, y0, x0 + w, y0 + ly, 0, c);
	ui.box(x1 - lx, y0, x1, y0 + w, 0, c);
	ui.box(x1 - w, y0, x1, y0 + ly, 0, c);
	ui.box(x0, y1 - w, x0 + lx, y1, 0, c);
	ui.box(x0, y1 - ly, x0 + w, y1, 0, c);
	ui.box(x1 - lx, y1 - w, x1, y1, 0, c);
	ui.box(x1 - w, y1 - ly, x1, y1, 0, c);
	count(kBrackets, x0, y0, x1, y1);
}

void Scene::Impl::framed(const float *b, float z) noexcept
{
	if (n_frame >= kInstanceMax)
		return;
	float *f = frame[n_frame++];

	std::memcpy(f, b, 4 * sizeof f[0]);
	f[4] = z;
}

/* Corners round each object, but not round one that stands mostly behind a nearer one: they would point at nothing. */
void Scene::Impl::brackets() noexcept
{
	for (int i = 0; i < n_frame; i++) {
		const float *a = frame[i];
		bool hidden = false;

		for (int k = 0; k < n_frame && !hidden; k++) {
			const float *b = frame[k];
			const float w = (a[2] < b[2] ? a[2] : b[2]) - (a[0] > b[0] ? a[0] : b[0]);
			const float h = (a[3] < b[3] ? a[3] : b[3]) - (a[1] > b[1] ? a[1] : b[1]);

			hidden = k != i && b[4] < a[4] && w > 0 && h > 0 && w * h > .6f * (a[2] - a[0]) * (a[3] - a[1]);
		}
		if (!hidden)
			bracket(a, a[4]);
	}
}

void Scene::Impl::objects(const cl_qm &v) noexcept
{
	struct Shape {
		int mesh, kind;
		float low, high;	/* how far a side may be stretched from the shape's own; 0 0: one factor for all three */
		uint32_t paint;
	};
	static const Shape shape[CL_QM_CLASS_BICYCLE + 1] = {
		{kMeshBlock, kOthers, 0, 1000, 0x476C78},	    {kMeshCar, kCars, .70f, 1.45f, kCarPaint},
		{kMeshTruck, kTrucks, .45f, 1.9f, kCarPaint},	    {kMeshBus, kTrucks, .50f, 1.6f, kCarPaint},
		{kMeshMotorbike, kTwoWheelers, 0, 0, kRiderPaint}, {kMeshBicycle, kTwoWheelers, 0, 0, kRiderPaint}};

	for (int i = v.has_objects != 0 ? v.obj_count : 0; i-- > 0;) {	/* the farthest first, so that near brackets lie on top */
		const cl_qm_obj &o = v.obj[i];
		const Shape &s = shape[o.cls <= CL_QM_CLASS_BICYCLE ? o.cls : 0];
		const MeshPart &m = part[s.mesh];
		const bool rider = s.kind == kTwoWheelers;
		Instance in = {};
		float box[4];

		if (!shown(s.kind))
			continue;
		turned(&in, o.x_cm * .01f, o.y_cm * .01f, static_cast<float>(o.heading_cdeg) * (kPi / 18000.0f));
		if (rider) {	/* a rider keeps a person's shape, whatever box the sender has for the two */
			in.sx = in.sy = in.sz = clamp(o.length_dm * .1f / m.length, .85f, 1.2f);
		} else {
			in.sx = clamp(o.length_dm * .1f / m.length, s.low, s.high);
			in.sy = clamp(o.width_dm * .1f / m.width, s.low, s.high);
			in.sz = clamp(o.height_dm * .1f / m.height, s.low, s.high);
		}
		in.r = red(s.paint), in.g = green(s.paint), in.b = blue(s.paint), in.lit = 1;
		const float l = in.sx * m.length, w = in.sy * m.width, h = in.sz * m.height, z = in.ahead + base;
		body_box(in, l, w, h, s.mesh == kMeshCar ? .5f : 1.0f, box);
		if (box[2] < box[0] || z > kFar || box[2] < 0 || box[0] > kDesignW || !add_instance(s.mesh, in))
			continue;
		count(s.kind, box[0], box[1], box[2], box[3]);
		if (rider)
			count(kPeople, box[0], box[1], box[2], box[3]);
		add_shadow(in.ahead, in.left, in.cos, in.sin, l, w, rider ? .35f : .6f, .78f);
		framed(box, z);
		/* The tail lamps' glow, where the tail faces the camera. */
		const float away = (in.cos * z + in.sin * in.left) / std::hypot(z, in.left), strong = clamp(away * 1.5f - .3f, 0, 1);

		if (o.cls == CL_QM_CLASS_OTHER || strong <= 0)
			continue;
		for (int sg = rider ? 0 : -1; sg <= (rider ? 0 : 1); sg += 2) {
			const float y = static_cast<float>(sg) * w * .41f, x = -l / 2;

			add_glow(in.ahead + in.cos * x - in.sin * y, in.left + in.sin * x + in.cos * y, s.mesh == kMeshCar ? .77f * in.sz : .75f,
				 rider ? .34f : .62f, 0xFF2E55, .38f * strong);
		}
	}
}

void Scene::Impl::extras(const Extras &e) noexcept
{
	static const uint32_t glow_of[5] = {0, 0xFF3B30, 0xFF6A20, 0xFF9A1E, 0x3BE38A};
	static const float lamps_of[5] = {0, 1, 3, 2, 4}, glow_up[5] = {0, 3.24f, 3.24f, 2.94f, 2.64f};

	for (int i = 0; i < e.n_people && i < kPeopleMax && shown(kPeople); i++) {
		const PersonIn &p = e.person[i];
		const MeshPart &m = part[kMeshPerson];
		const float k = clamp(p.height_m / m.height, .5f, 1.25f);
		Instance in = {};
		float box[4];

		turned(&in, p.x_m, p.y_m, p.heading_deg * (kPi / 180));
		in.sx = in.sy = in.sz = k;
		in.lit = 1;
		body_box(in, m.length * k, m.width * k, m.height * k, 1, box);
		if (box[2] < box[0] || in.ahead + base > kFar || box[2] < 0 || box[0] > kDesignW || !add_instance(kMeshPerson, in))
			continue;
		count(kPeople, box[0], box[1], box[2], box[3]);
		add_shadow(in.ahead, in.left, in.cos, in.sin, .5f * k, .5f * k, .3f, .7f);
		framed(box, in.ahead + base);
	}
	for (int i = 0; i < e.n_lights && i < kLightsMax && shown(kLights); i++) {
		const LightIn &l = e.light[i];
		const MeshPart &m = part[kMeshLight];
		const int lamp = static_cast<int>(l.lamp) <= 4 ? static_cast<int>(l.lamp) : 0;
		Instance in = {};
		float box[4];

		turned(&in, l.x_m, l.y_m, l.heading_deg * (kPi / 180));
		in.sx = in.sy = in.sz = 1;
		in.lamps = lamps_of[lamp];
		in.lit = 1;
		body_box(in, m.length, m.width, m.height, 1, box);
		if (box[2] < box[0] || in.ahead + base > kFar || box[2] < 0 || box[0] > kDesignW || !add_instance(kMeshLight, in))
			continue;
		count(kLights, box[0], box[1], box[2], box[3]);
		add_shadow(in.ahead, in.left, 1, 0, .2f, .2f, .3f, .6f);
		if (lamp > 0 && in.cos * (in.ahead + base) + in.sin * in.left < 0)
			add_glow(in.ahead + in.cos * .15f, in.left + in.sin * .15f, glow_up[lamp], .85f, glow_of[lamp], .75f);
	}
}

/* The instances in the order of their shapes, so that each shape is one draw. */
void Scene::Impl::sort_instances() noexcept
{
	int n = 0;

	for (int m = 0; m < kMeshes; m++) {
		mesh_first[m] = n;
		for (int i = 0; i < n_instance; i++) {
			if (mesh_of[i] == m)
				sorted[n++] = instance[i];
		}
	}
	mesh_first[kMeshes] = n;
}

/* The planned path as one ribbon through its points, rounded between them by Catmull and Rom's rule. */
void Scene::Impl::path(const cl_qm &v) noexcept
{
	constexpr int kMax = (CL_QM_PATH_MAX - 1) * kPathSub + 1;
	float p[CL_QM_PATH_MAX][2], q[kMax][2], run[kMax], box[4] = {1e9f, 1e9f, -1e9f, -1e9f};
	int np = 0, n = 0;

	for (int i = 0; i < v.path_count; i++) {
		float a, b;

		to_car(v.path_x_cm[i] * .01f, v.path_y_cm[i] * .01f, &a, &b);
		if (np > 0 && std::hypot(a - p[np - 1][0], b - p[np - 1][1]) < .05f)
			continue;	/* a point on the one before it has no direction */
		p[np][0] = a;
		p[np++][1] = b;
	}
	if (np < 2)
		return;
	for (int i = 0; i + 1 < np; i++) {
		const float *a = p[i > 0 ? i - 1 : 0], *b = p[i], *c = p[i + 1], *d = p[i + 2 < np ? i + 2 : np - 1];

		for (int k = 0; k < kPathSub + (i + 2 == np ? 1 : 0); k++) {
			float t = static_cast<float>(k) / kPathSub, t2 = t * t, t3 = t2 * t;

			for (int j = 0; j < 2; j++)
				q[n][j] = .5f * (2 * b[j] + (c[j] - a[j]) * t + (2 * a[j] - 5 * b[j] + 4 * c[j] - d[j]) * t2
						 + (3 * b[j] - a[j] - 3 * c[j] + d[j]) * t3);
			run[n] = n > 0 ? run[n - 1] + std::hypot(q[n][0] - q[n - 1][0], q[n][1] - q[n - 1][1]) : 0;
			n++;
		}
	}
	const float reach = 1.6f;	/* in half widths: the glow beside the ribbon */
	DecalVertex l[2] = {}, r[2] = {};
	for (int i = 0; i < n; i++) {
		const float *a = q[i > 0 ? i - 1 : 0], *c = q[i + 1 < n ? i + 1 : n - 1];
		const float begin = clamp((q[i][0] - 1.0f) / 3.0f, 0, 1);	/* it comes out from under the car */
		float dx = c[0] - a[0], dy = c[1] - a[1], len = std::hypot(dx, dy), x, y;

		len = len > 1e-4f ? len : 1;
		dx /= len;
		dy /= len;
		for (int side = 0; side < 2; side++) {
			const float k = side ? -kPathHalfM : kPathHalfM, u = side ? -reach : reach;

			const DecalVertex e = {q[i][0] - dy * k * reach, q[i][1] + dx * k * reach, u, run[i], {run[n - 1], 0, 0, 1}, rgba(accent, begin)};
			(side ? r : l)[1] = e;
			if (begin > 0 && run[i] < run[n - 1] * .9f && screen(q[i][0] - dy * k, q[i][1] + dx * k, 0, &x, &y)) {
				box[0] = x < box[0] ? x : box[0];
				box[1] = y < box[1] ? y : box[1];
				box[2] = x > box[2] ? x : box[2];
				box[3] = y > box[3] ? y : box[3];
			}
		}
		if (i > 0) {
			add_decal(l[0], r[0], l[1]);
			add_decal(l[1], r[0], r[1]);
		}
		l[0] = l[1];
		r[0] = r[1];
	}
	count(kPath, box[0], box[1], box[2], box[3]);
	if (v.turn >= CL_QM_TURN_LEFT && v.turn <= CL_QM_TURN_RIGHT && v.turn_dist_dm >= 280 && v.turn_dist_dm <= 2000)
		path_arrow(q, run, n, v.turn);
}

/* The next turn's arrow, painted on the path some way ahead of the car. */
void Scene::Impl::path_arrow(const float (*p)[2], const float *run, int n, uint8_t turn) noexcept
{
	/* Triangles in metres along the path and to the turn's side: a stem, its bend and the head. */
	static const float t[7][3][2] = {{{0, -.16f}, {0, .16f}, {3.0f, -.16f}}, {{3.0f, -.16f}, {0, .16f}, {2.4f, .16f}},
					 {{3.0f, -.16f}, {2.4f, .16f}, {3.65f, .10f}}, {{3.65f, .10f}, {2.4f, .16f}, {2.75f, .30f}},
					 {{3.65f, .10f}, {2.75f, .30f}, {3.65f, .42f}}, {{3.65f, .42f}, {2.75f, .30f}, {2.75f, .42f}},
					 {{4.3f, .40f}, {2.1f, .40f}, {3.2f, .86f}}};
	const float from = 15.0f, sign = turn == CL_QM_TURN_LEFT ? 1.0f : -1.0f;
	int i = 0;

	while (i + 1 < n && run[i] < from)
		i++;
	if (i + 4 >= n || i == 0)
		return;
	float dx = p[i + 3][0] - p[i - 1][0], dy = p[i + 3][1] - p[i - 1][1], len = std::hypot(dx, dy);
	if (len < .5f)
		return;
	dx /= len;
	dy /= len;
	for (const auto &k : t) {
		DecalVertex v[3];

		for (int j = 0; j < 3; j++) {
			float a = k[j][0], b = k[j][1] * sign;

			v[j] = {p[i][0] + dx * a - dy * b, p[i][1] + dy * a + dx * b, 0, 0, {1, 2, 0, 2}, rgba(mix(accent, 0xFFFFFF, .55f), .92f)};
		}
		add_decal(v[0], v[1], v[2]);
	}
}

/* The lost look's lane marks: the settled ones, by design, thinning out from 10 m to 18 m ahead of the car's middle. They are no lane
 * of any map. */
void Scene::Impl::stubs() noexcept
{
	constexpr float mid = kMiddleM - kRearM;

	for (int i = 0; i < 4; i++) {
		const bool edge = i % 2 != 0;
		const float y = (i < 2 ? 1.0f : -1.0f) * (edge ? 5.15f : 1.80f), w = edge ? .085f : .075f, strength = edge ? .85f : .64f;
		const uint32_t c = rgba(0x9FEFFF, strength);

		for (int k = 0; k < (edge ? 1 : 3); k++) {
			const float x0 = edge ? kClipNear - base + .5f : mid + 9.0f * static_cast<float>(k - 1), x1 = edge ? mid + 18 : x0 + 3;
			const DecalVertex a = {x0, y - w, 0, x0, {mid + 10, mid + 18, 1, 2}, c}, b = {x1, y - w, 0, x1, {mid + 10, mid + 18, 1, 2}, c};
			const DecalVertex d = {x1, y + w, 0, x1, {mid + 10, mid + 18, 1, 2}, c}, e = {x0, y + w, 0, x0, {mid + 10, mid + 18, 1, 2}, c};
			float sx0, sy0, sx1, sy1;

			if (x0 + base < kClipNear || !screen(x0, y + w, 0, &sx0, &sy0) || !screen(x1, y - w, 0, &sx1, &sy1))
				continue;
			add_decal(a, b, d);
			add_decal(a, d, e);
			count(kStubs, sx0 < sx1 ? sx0 : sx1, sy1, sx0 > sx1 ? sx0 : sx1, sy0);
		}
	}
}

bool Scene::Impl::load_car() noexcept
{
	glGenTextures(kCarPictures, car_tex);
	for (int i = 0; i < kCarPictures; i++) {
		CarPicture p;

		if (!car_picture(i, &p))
			return false;
		car_size[i][0] = p.w, car_size[i][1] = p.h, car_size[i][2] = p.y0;
		glBindTexture(GL_TEXTURE_2D, car_tex[i]);
		glTexStorage2D(GL_TEXTURE_2D, 1, GL_RGBA8, p.w, p.h);
		glTexSubImage2D(GL_TEXTURE_2D, 0, 0, 0, p.w, p.h, GL_RGBA, GL_UNSIGNED_BYTE, p.rgba.get());
		glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_LINEAR);
		glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_LINEAR);
		glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, GL_CLAMP_TO_EDGE);
		glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE);
	}
	car_box = glGetUniformLocation(sprite, "u_box");
	return car_box >= 0;
}

/* Where the car's picture stands: whole pixels, by the rule of the CPU renderer's r2_car_place (cl_r2_static.c). Its foot moves
 * between the layouts and the picture changes half way. */
void Scene::Impl::ego(int anim_q) noexcept
{
	const int q = anim_q < 0 ? 0 : anim_q > 1000 ? 1000 : anim_q, i = q < 500 ? 0 : 1;
	const int cx0 = static_cast<int>(kManual.cx), cx1 = static_cast<int>(kAuto.cx), cx = cx0 + (cx1 - cx0) * q / 1000;
	const int foot0 = static_cast<int>(kManual.horizon) + car_size[0][2] + car_size[0][1];
	const int foot1 = static_cast<int>(kAuto.horizon) + car_size[1][2] + car_size[1][1], foot = foot0 + (foot1 - foot0) * q / 1000;

	if (!shown(kEgo))
		return;
	ego_picture = i;
	ego_box[0] = static_cast<float>(cx - car_size[i][0] / 2);
	ego_box[1] = static_cast<float>(foot - car_size[i][1]);
	ego_box[2] = static_cast<float>(cx + car_size[i][0] / 2);
	ego_box[3] = static_cast<float>(foot);
	count(kEgo, ego_box[0], ego_box[1], ego_box[2], ego_box[3]);
}

/* ------------------------------------------------------------------ the flat parts */

void Scene::Impl::turn_icon(uint8_t turn, float x, float y, uint32_t colour) noexcept
{
	const float s = turn == CL_QM_TURN_LEFT ? -1.0f : 1.0f;

	if (turn == CL_QM_TURN_LEFT || turn == CL_QM_TURN_RIGHT) {
		float p[9][2] = {{-15, 27}, {-15, -2}, {-14.2f, -7}, {-12, -11}, {-8.5f, -14}, {-4, -15.6f}, {1, -16}, {6, -16}, {10, -16}};

		for (auto &q : p)
			q[0] = x + s * q[0], q[1] = y + q[1];
		ui.stroke(p, 9, 7, colour);
		ui.triangle(x + s * 9, y - 28, x + s * 25, y - 16, x + s * 9, y - 4, colour);
	} else if (turn == CL_QM_TURN_UTURN) {
		float p[9][2] = {{14, 27}, {14, -8}, {12.6f, -15}, {8, -20.5f}, {1, -23}, {-6, -20.5f}, {-10.6f, -15}, {-12, -8}, {-12, 4}};

		for (auto &q : p)
			q[0] += x, q[1] += y;
		ui.stroke(p, 9, 7, colour);
		ui.triangle(x - 24, y + 3, x, y + 3, x - 12, y + 19, colour);
	} else {	/* arrive: a place marker */
		ui.box(x - 17, y - 27, x + 17, y + 7, 17, colour);
		ui.triangle(x - 14.6f, y - 1.5f, x + 14.6f, y - 1.5f, x, y + 26, colour);
		ui.box(x - 6.5f, y - 16.5f, x + 6.5f, y - 3.5f, 6.5f, rgba(kGlassColour, 1));
	}
}

/* The navigation card: the next turn, its distance and street, and under them the arrival and the way left. With no turn it is one
 * line. Each part is there only while the feed has it. */
void Scene::Impl::card(const cl_qm &v) noexcept
{
	char left[64] = "", num[16];
	const char *unit = "";
	const float x = std::floor(cam.cx + .5f);
	const bool turn = (v.flags & CL_QM_F_TURN) != 0, remain = (v.flags & CL_QM_F_REMAIN) != 0, arrival = (v.flags & CL_QM_F_ARRIVAL) != 0;

	if (!turn && !remain)
		return;
	if (remain) {
		distance(v.remain_dm, num, sizeof num, &unit);
		if (arrival)
			std::snprintf(left, sizeof left, "Arrive %02d:%02d  \xC2\xB7  %s %s left", v.arrival_min / 60, v.arrival_min % 60, num, unit);
		else
			std::snprintf(left, sizeof left, "%s %s left", num, unit);
	}
	if (!turn) {
		const float w = std::floor(Flat::width(kFontText, left, length(left), .86f) / 2 + 28);

		ui.box(x - w, 126, x + w, 170, 22, rgba(kGlassColour, .86f));
		ui.outline(x - w, 126, x + w, 170, 22, rgba(kHair, .8f));
		ui.text(kFontText, x, 155, left, length(left), rgba(kText2, 1), Align::Centre, .86f);
		count(kCard, x - w, 126, x + w, 170);
		return;
	}
	const float half = 225, y0 = 122, y1 = remain ? 254 : 218, tx = x - half + 112, room = x + half - 22 - tx;
	ui.box(x - half - 5, y0 - 2, x + half + 5, y1 + 9, 24, rgba(0x000000, .28f));
	ui.box(x - half, y0, x + half, y1, 20, rgba(kGlassColour, .90f));
	ui.outline(x - half, y0, x + half, y1, 20, rgba(kHair, .75f));
	const char *street = v.turn == CL_QM_TURN_ARRIVE ? "Destination" : "";
	int street_n = length(street);
	if ((v.flags & CL_QM_F_STREET) != 0) {
		street = reinterpret_cast<const char *>(v.street);
		street_n = v.street_len;
	}
	turn_icon(v.turn, x - half + 56, y0 + 46, rgba(accent, 1));
	const int n = distance(v.turn_dist_dm, num, sizeof num, &unit);
	const float foot = y0 + (street_n > 0 ? 48 : 62), end = tx + ui.text(kFontDist, tx, foot, num, n, rgba(kText1, 1));
	ui.text(kFontText, end + 9, foot, unit, length(unit), rgba(kText2, 1));
	if (Flat::width(kFontText, street, street_n) > room) {
		const char dots[] = "\xE2\x80\xA6";
		const int fits = Flat::fit(kFontText, street, street_n, room - Flat::width(kFontText, dots, 3));
		const float to = tx + ui.text(kFontText, tx, y0 + 79, street, fits, rgba(kText2, 1));

		ui.text(kFontText, to, y0 + 79, dots, 3, rgba(kText2, 1));
	} else {
		ui.text(kFontText, tx, y0 + 79, street, street_n, rgba(kText2, 1));
	}
	if (remain) {
		ui.box(x - half + 22, y0 + 92, x + half - 22, y0 + 93, 0, rgba(kHair, .8f));
		ui.text(kFontText, x, y0 + 120, left, length(left), rgba(kText2, .9f), Align::Centre, .86f);
	}
	count(kCard, x - half, y0, x + half, y1);
}

/* The speed limit as the road sign shows it, beside the speed of each layout. */
void Scene::Impl::limit(const cl_qm &v) noexcept
{
	char num[8];
	const float x = lerp(612, 272, anim), y = lerp(470, 694, anim), r = 37;
	const int n = std::snprintf(num, sizeof num, "%d", v.limit_kmh);
	const float k = n > 2 ? .62f : .84f;

	ui.box(x - r - 5, y - r - 5, x + r + 5, y + r + 5, r + 5, rgba(0x02080B, .55f));
	ui.box(x - r, y - r, x + r, y + r, r, rgba(0xC22B33, 1));
	ui.box(x - r + 8, y - r + 8, x + r - 8, y + r - 8, r - 8, rgba(0xDCE6E8, 1));
	ui.text(kFontDist, x, y + 16 * k, num, n, rgba(0x0B1216, 1), Align::Centre, k, n > 2 ? -1.0f : 0);
	count(kLimit, x - r, y - r, x + r, y + r);
}

/* A glass chip low in the picture: an icon, a title in capitals and a line under it. */
void Scene::Impl::chip(const char *title, const char *sub, int icon) noexcept
{
	const float x = std::floor(cam.cx + .5f), spacing = 1.6f;
	/* Under the manual layout's car; over the autopilot's, whose car stands lower, and there below the card. */
	const KindReport &on_top = rep.kind[kCard];
	const float y0 = anim < .5f ? 902 : on_top.count > 0 ? on_top.y1 + 16 : 130, y1 = y0 + 76;
	const float wt = Flat::width(kFontLabel, title, length(title), 1, spacing), ws = Flat::width(kFontSmall, sub, length(sub));
	const float w = std::ceil((wt > ws ? wt : ws) + 112), x0 = std::floor(x - w / 2), ix = x0 + 44, iy = (y0 + y1) / 2;
	const int dots = icon == 0 ? 12 : 9;	/* a whole ring struck through, or one with a quarter missing: some of it is there */
	const uint32_t c = rgba(kText2, 1);

	ui.box(x0 - 4, y0 - 2, x0 + w + 4, y1 + 8, 40, rgba(0x000000, .30f));
	ui.box(x0, y0, x0 + w, y1, 38, rgba(0x0C2128, .94f));
	ui.outline(x0, y0, x0 + w, y1, 38, rgba(0x55757F, .9f));
	for (int i = 0; i < dots; i++) {
		const float t = kPi * static_cast<float>(i) / 6, px = ix + 15 * std::cos(t), py = iy + 15 * std::sin(t);

		ui.box(px - 2.2f, py - 2.2f, px + 2.2f, py + 2.2f, 2.2f, c);
	}
	if (icon == 0) {
		const float p[2][2] = {{ix - 9, iy + 9}, {ix + 9, iy - 9}};

		ui.stroke(p, 2, 3, c);
	} else {
		ui.box(ix - 2, iy - 8, ix + 2, iy + 2, 1.5f, c);
		ui.box(ix - 2, iy + 5, ix + 2, iy + 9, 2, c);
	}
	ui.text(kFontLabel, x0 + 78, y0 + 33, title, length(title), rgba(0xC6DEE4, 1), Align::Left, 1, spacing);
	ui.text(kFontSmall, x0 + 78, y0 + 57, sub, length(sub), rgba(0x8FB0BA, 1));
	count(kNotice, x0, y0, x0 + w, y1);
}

void Scene::Impl::notice(const cl_qm_ctx &qm) noexcept
{
	static const char *const part_text[3] = {"No map of this place", "Other traffic not shown", "No planned path"};
	char sub[128] = "";
	int n = 0;

	switch (rep.look) {
	case Look::Live:
		return;
	case Look::Absent:
		chip("ASSIST VIEW UNAVAILABLE", "No scene data yet", 0);
		return;
	case Look::NoPose:
		chip("ASSIST VIEW UNAVAILABLE", "The car's position is not known", 0);
		return;
	case Look::Stale: {
		const uint64_t s = cl_qm_since_accepted(&qm) / 1000;

		if (s == 0)
			std::snprintf(sub, sizeof sub, "The scene data has stopped");
		else
			std::snprintf(sub, sizeof sub, "The scene data has stopped  \xC2\xB7  %u s", s > 9999 ? 9999u : static_cast<unsigned>(s));
		chip("ASSIST VIEW UNAVAILABLE", sub, 0);
		return;
	}
	case Look::Partial:
		break;
	}
	for (int i = 0; i < 3; i++) {	/* the bits' order, kMissingMap first */
		if ((rep.missing >> i & 1u) != 0)
			n += std::snprintf(sub + n, sizeof sub - static_cast<size_t>(n), "%s%s", n > 0 ? "  \xC2\xB7  " : "", part_text[i]);
	}
	chip("ASSIST VIEW LIMITED", sub, 1);
}

/* The pack's credit, where the pack is drawn, and the last datagram's marks: simulated, and a list that was cut. */
void Scene::Impl::credit(const cl_qm &v) noexcept
{
	const char dot[] = "  \xC2\xB7  ";
	const bool sim = (v.flags & CL_QM_F_SIM) != 0, short_list = (v.flags & CL_QM_F_CUT) != 0 && (v.has_objects != 0 || v.has_path != 0);
	const float x = std::floor(cam.cx + .5f), y = 1004;
	const char *c = nullptr;
	uint32_t c_len = 0;
	char mark[64];
	int n = std::snprintf(mark, sizeof mark, "%s%s%s", sim ? "Simulated" : "", sim && short_list ? dot : "", short_list ? "Not everything shown" : "");
	int m = 0;

	if (pack) {
		c = reinterpret_cast<const char *>(cl_map_credit(map, &c_len));
		m = Flat::fit(kFontSmall, c, static_cast<int>(c_len < 400 ? c_len : 400), 620);
	}
	const float wn = Flat::width(kFontSmall, mark, n), wd = n > 0 && m > 0 ? Flat::width(kFontSmall, dot, length(dot)) : 0;
	const float wm = m > 0 ? Flat::width(kFontSmall, c, m) : 0, w = wn + wd + wm, x0 = std::floor(x - w / 2);
	if (w <= 0)
		return;
	ui.box(x0 - 12, y - 18, x0 + w + 12, y + 8, 13, rgba(0x03090C, .62f));
	if (n > 0)
		ui.text(kFontSmall, x0, y, mark, n, rgba(kText2, .95f));
	if (wd > 0)
		ui.text(kFontSmall, x0 + wn, y, dot, length(dot), rgba(kText3, .9f));
	if (m > 0)
		ui.text(kFontSmall, x0 + wn + wd, y, c, m, rgba(kText2, .85f));
	count(kCredit, x0, y - 14, x0 + w, y + 4);
}

/* ------------------------------------------------------------------ the pack's part of the report */

/* Count the pack's lanes, lines and buildings in the picture, from the pack itself by the frame's own camera and limits. */
void Scene::Impl::measure_pack() noexcept
{
	auto car = [&](uint32_t i, float (&p)[2]) {
		int32_t x, y;

		cl_map_point_at(map, i, &x, &y);
		const double dx = static_cast<double>(static_cast<int64_t>(x) - geom.ox_cm) * .01 - pose_x;
		const double dy = static_cast<double>(static_cast<int64_t>(y) - geom.oy_cm) * .01 - pose_y;
		p[0] = static_cast<float>(static_cast<double>(pose_c) * dx + static_cast<double>(pose_s) * dy);
		p[1] = static_cast<float>(static_cast<double>(pose_c) * dy - static_cast<double>(pose_s) * dx);
	};
	/* The box of points first..first + n, open or closed, from near_depth to the far limit, h metres high. */
	auto add = [&](int kind, uint32_t first, uint32_t n, bool closed, float near_depth, float h) {
		float b[4] = {1e9f, 1e9f, -1e9f, -1e9f};

		for (uint32_t i = 0; i < n - (closed ? 0u : 1u); i++) {
			float p[2], q[2];

			car(first + i, p);
			car(first + (i + 1) % n, q);
			if (!cut(p, q, near_depth - base, kFar - base))
				continue;
			for (int k = 0; k < (h > 0 ? 4 : 2); k++) {
				float x, y;

				if (!screen(k & 1 ? p[0] : q[0], k & 1 ? p[1] : q[1], k & 2 ? h : 0, &x, &y))
					continue;
				b[0] = x < b[0] ? x : b[0];
				b[1] = y < b[1] ? y : b[1];
				b[2] = x > b[2] ? x : b[2];
				b[3] = y > b[3] ? y : b[3];
			}
		}
		count(kind, b[0] - 1, b[1] - 1, b[2] + 1, b[3] + 1);
	};

	for (uint32_t i = 0; shown(kRoad) && i < map->n_lanes; i++) {
		cl_map_lane l;

		cl_map_lane_at(map, i, &l);
		add(kRoad, l.first_point, l.count, false, kClipNear + .5f, 0);
	}
	for (uint32_t i = 0; shown(kLanes) && i < map->n_lines; i++) {
		cl_map_line l;

		cl_map_line_at(map, i, &l);
		if (l.kind != CL_MAP_KIND_JUNCTION)
			add(kLanes, l.first_point, l.count, false, kClipNear + .5f, 0);
	}
	for (uint32_t i = 0; shown(kBuildings) && i < map->n_buildings; i++) {
		cl_map_building b;

		cl_map_building_at(map, i, &b);
		add(kBuildings, b.first_point, b.count, true, base + 2.5f, building_height(b.height_dm, std::fabs(footprint_area(*map, b))));
	}
}

/* ------------------------------------------------------------------ drawing */

/* The index ranges of the layer's tiles that can be in the picture, neighbours joined; at most kRangesMax. */
int Scene::Impl::ranges(const Layer &layer, float near_depth, uint32_t (*out)[2]) const noexcept
{
	/* The picture's left and right edge as slopes: left metres a metre from the camera, which the ground is the farthest from. */
	const float to_left = cam.cx / cam.focal, to_right = (cam.cx - kDesignW) / cam.focal;
	int n = 0;

	for (int i = 0; i < layer.n_tile; i++) {
		const Tile &t = layer.tile[i];
		bool deep = false, shallow = false, left = false, right = false;

		if (t.count == 0)
			continue;
		for (int k = 0; k < 4; k++) {
			const float dx = static_cast<float>(static_cast<double>(k & 1 ? t.x1 : t.x0) - pose_x);
			const float dy = static_cast<float>(static_cast<double>(k & 2 ? t.y1 : t.y0) - pose_y);
			const float z = pose_c * dx + pose_s * dy + base, l = pose_c * dy - pose_s * dx;

			deep |= z > near_depth;
			shallow |= z < kFar;
			const float w = z * cam.along + cam.height * cam.down;
			left |= l < to_left * w + 2;
			right |= l > to_right * w - 2;
		}
		if (!deep || !shallow || !left || !right)
			continue;
		if (n > 0 && (out[n - 1][0] + out[n - 1][1] == t.first || n == kRangesMax)) {
			out[n - 1][1] = t.first + t.count - out[n - 1][0];
		} else {
			out[n][0] = t.first;
			out[n++][1] = t.count;
		}
	}
	return n;
}

void Scene::Impl::drawn(uint32_t vertices, uint32_t instances) noexcept
{
	rep.draw_calls++;
	rep.triangles += static_cast<int>(vertices / 3 * instances);
}

void Scene::Impl::draw_ranges(const uint32_t (*r)[2], int n) noexcept
{
	for (int i = 0; i < n; i++) {
		glDrawElements(GL_TRIANGLES, static_cast<GLsizei>(r[i][1]), GL_UNSIGNED_INT, at(sizeof(uint32_t) * static_cast<size_t>(r[i][0])));
		drawn(r[i][1]);
	}
}

void Scene::Impl::draw_meshes(int r) noexcept
{
	glUseProgram(mesh);
	glBindVertexArray(vao_mesh[r]);
	glBindBuffer(GL_ARRAY_BUFFER, frame_vbo[r]);
	for (int m = 0; m < kMeshes; m++) {
		const int n = mesh_first[m + 1] - mesh_first[m];
		const size_t first = sizeof(Instance) * static_cast<size_t>(mesh_first[m]);

		if (n == 0)
			continue;
		/* ES 3.0 draws from instance 0 only: the attributes are moved to the shape's first. */
		attribute(4, 4, GL_FLOAT, false, sizeof(Instance), first + offsetof(Instance, ahead), 1);
		attribute(5, 4, GL_FLOAT, false, sizeof(Instance), first + offsetof(Instance, sx), 1);
		attribute(6, 4, GL_FLOAT, false, sizeof(Instance), first + offsetof(Instance, r), 1);
		glDrawElementsInstanced(GL_TRIANGLES, static_cast<GLsizei>(part[m].count), GL_UNSIGNED_SHORT,
					at(sizeof(uint16_t) * static_cast<size_t>(part[m].first)), n);
		drawn(part[m].count, static_cast<uint32_t>(n));
	}
}

bool Scene::draw(const cl_qm_ctx &qm, const Layout &layout, const Extras *extras, int width, int height, const Options &opt,
		 Report *report) noexcept
{
	Impl &s = *impl_;
	const cl_qm &v = qm.view;

	if (width < 16 || height < 16 || width > kTargetMax || height > kTargetMax)
		return false;

	/* ---- the layout */
	const float k = clamp(static_cast<float>(layout.anim_q) / 1000, 0, 1);
	s.anim = k;
	s.cam = {lerp(kManual.cx, kAuto.cx, k), lerp(kManual.horizon, kAuto.horizon, k), lerp(kManual.focal, kAuto.focal, k),
		 lerp(kManual.height, kAuto.height, k), lerp(kManual.depth, kAuto.depth, k),
		 lerp(kManual.down, kAuto.down, k), lerp(kManual.along, kAuto.along, k)};
	s.base = s.cam.depth + kRearM;
	s.mask_x0 = lerp(560, 230, k);
	s.mask_x1 = lerp(1420, 1690, k);
	s.mask_soft = 160;
	s.accent = mix(kCyan, kTurquoise, k);
	s.hide = opt.hide;
	s.rep = Report();
	s.n_instance = s.n_frame = s.n_decal = s.n_glow = s.dropped = 0;
	s.ego_picture = -1;
	s.ui.start(&s.glyphs);

	/* ---- what there is to draw: the step's word alone */
	const bool fresh = qm.qm_fresh != 0;
	const bool pack = fresh && qm.map_ok != 0 && s.map != nullptr && s.map->map_id == v.map_id;
	s.pack = pack;
	if (fresh) {
		const bool arrived = v.turn == CL_QM_TURN_ARRIVE && v.turn_dist_dm < 100;	/* no path is left there: no gap */
		const bool wants_path = (v.flags & CL_QM_F_ROUTE) != 0 || k > 0;

		s.rep.missing = (pack ? 0 : kMissingMap) | (v.has_objects ? 0 : kMissingObjects) | (!v.has_path && wants_path && !arrived ? kMissingPath : 0);
		s.rep.look = s.rep.missing ? Look::Partial : Look::Live;
	} else if (!qm.have_last) {
		s.rep.look = Look::Absent;
	} else {
		s.rep.look = cl_qm_since_accepted(&qm) < CL_QM_FRESH_MS ? Look::NoPose : Look::Stale;
	}
	s.place(qm, fresh);

	/* ---- the frame's lists */
	s.ego(layout.anim_q);
	if (fresh) {
		if (opt.measure && pack)
			s.measure_pack();
		if (v.has_path && s.shown(kPath))
			s.path(v);
		s.objects(v);
		if (extras != nullptr)
			s.extras(*extras);
		s.brackets();
		if ((v.flags & CL_QM_F_LIMIT) != 0 && s.shown(kLimit))
			s.limit(v);
		if (s.shown(kCard))
			s.card(v);
		if (s.shown(kCredit))
			s.credit(v);
	} else if (s.shown(kStubs)) {
		s.stubs();
	}
	if (s.shown(kNotice))
		s.notice(qm);
	s.sort_instances();

	/* ---- the target: the design box in its middle */
	const float fit_w = static_cast<float>(width) / kDesignW, fit_h = static_cast<float>(height) / kDesignH, scale = fit_w < fit_h ? fit_w : fit_h;
	const int vw = static_cast<int>(kDesignW * scale + .5f), vh = static_cast<int>(kDesignH * scale + .5f);
	const int vx = (width - vw) / 2, vy = (height - vh) / 2;
	const bool road = pack && s.shown(kRoad);
	const float near_building = s.base + 2.5f;
	const float fa = (kClipFar + kClipNear) / (kClipFar - kClipNear), fb = -2 * kClipFar * kClipNear / (kClipFar - kClipNear);
	const float ba = (kClipFar + near_building) / (kClipFar - near_building), bb = -2 * kClipFar * near_building / (kClipFar - near_building);
	const FrameBlock f = {
		{s.cam.cx, s.cam.horizon, s.cam.focal, s.cam.height},
		{s.base, 60, fa, fb},
		{static_cast<float>(vx), static_cast<float>(vy), scale, 0},
		{s.pose_c, s.pose_s, static_cast<float>(s.pose_x), static_cast<float>(s.pose_y)},
		{red(s.accent), green(s.accent), blue(s.accent), k},
		{s.mask_x0, s.mask_x1, s.mask_soft, 0},
		{s.geom.field_x, s.geom.field_y, road ? 1 / (static_cast<float>(s.geom.field_w) * s.geom.texel_m) : 0,
		 road ? 1 / (static_cast<float>(s.geom.field_h) * s.geom.texel_m) : 0},
		{near_building, 16.0f, ba, bb},
		{s.cam.down, s.cam.along, s.cam.horizon + s.cam.focal * s.cam.down / s.cam.along, 0}};

	s.ring = (s.ring + 1) % kRing;
	const int r = s.ring;
	glBindBuffer(GL_UNIFORM_BUFFER, s.frame_ubo[r]);
	glBufferSubData(GL_UNIFORM_BUFFER, 0, sizeof f, &f);
	glBindBufferBase(GL_UNIFORM_BUFFER, 0, s.frame_ubo[r]);
	glBindBuffer(GL_ARRAY_BUFFER, s.frame_vbo[r]);
	if (s.n_instance > 0)
		glBufferSubData(GL_ARRAY_BUFFER, 0, static_cast<GLsizeiptr>(sizeof(Instance)) * s.n_instance, s.sorted);
	if (s.n_decal > 0)
		glBufferSubData(GL_ARRAY_BUFFER, kDecalAt, static_cast<GLsizeiptr>(sizeof(DecalVertex)) * s.n_decal, s.decals);
	if (s.n_glow > 0)
		glBufferSubData(GL_ARRAY_BUFFER, kGlowAt, static_cast<GLsizeiptr>(sizeof(GlowVertex)) * s.n_glow, s.glows);
	if (s.ui.count() > 0)
		glBufferSubData(GL_ARRAY_BUFFER, kFlatAt, static_cast<GLsizeiptr>(sizeof(FlatVertex)) * s.ui.count(), s.ui.vertices());

	glDisable(GL_SCISSOR_TEST);
	glDisable(GL_STENCIL_TEST);
	glDisable(GL_CULL_FACE);
	glDisable(GL_DEPTH_TEST);
	glDisable(GL_BLEND);
	glColorMask(GL_TRUE, GL_TRUE, GL_TRUE, GL_TRUE);
	glDepthMask(GL_TRUE);
	glClearColor(0, 0, 0, 1);
	glClearDepthf(1);
	glClear(GL_COLOR_BUFFER_BIT | GL_DEPTH_BUFFER_BIT);
	glViewport(vx, vy, vw, vh);
	glActiveTexture(GL_TEXTURE1);
	glBindTexture(GL_TEXTURE_2D_ARRAY, s.back);
	glActiveTexture(GL_TEXTURE0);

	/* ---- the ground and what lies on it */
	uint32_t span[kRangesMax][2];
	glDepthMask(GL_FALSE);
	glBindTexture(GL_TEXTURE_2D, s.field);
	glUseProgram(s.ground);
	glBindVertexArray(s.vao_none);
	glDrawArrays(GL_TRIANGLES, 0, 3);
	s.drawn(3);
	glEnable(GL_BLEND);
	glBlendFunc(GL_ONE, GL_ONE_MINUS_SRC_ALPHA);
	if (pack && s.shown(kLanes)) {
		const int n = s.ranges(s.geom.lines, kClipNear, span);

		glUseProgram(s.line);
		glBindVertexArray(s.vao_line);
		s.draw_ranges(span, n);
		s.rep.map_ranges += n;
	}
	if (s.n_decal > 0) {
		glUseProgram(s.decal);
		glBindVertexArray(s.vao_decal[r]);
		glDrawArrays(GL_TRIANGLES, 0, s.n_decal);
		s.drawn(static_cast<uint32_t>(s.n_decal));
	}

	/* ---- what stands on it */
	glEnable(GL_DEPTH_TEST);
	glDepthFunc(GL_LEQUAL);
	glDepthMask(GL_TRUE);
	glDisable(GL_BLEND);
	s.draw_meshes(r);
	if (pack && s.shown(kBuildings) && s.geom.buildings.n_index > 0) {
		const int n = s.ranges(s.geom.buildings, near_building, span);

		/* Twice: their nearest surfaces' depth first, then that surface alone in colour, so that a building lets the street
		 * behind it show faintly and never its own back walls or the next house. */
		glEnable(GL_CULL_FACE);
		glUseProgram(s.building);
		glBindVertexArray(s.vao_building);
		glColorMask(GL_FALSE, GL_FALSE, GL_FALSE, GL_FALSE);
		s.draw_ranges(span, n);
		glColorMask(GL_TRUE, GL_TRUE, GL_TRUE, GL_TRUE);
		glDepthMask(GL_FALSE);
		glEnable(GL_BLEND);
		s.draw_ranges(span, n);
		glDisable(GL_CULL_FACE);
		s.rep.map_ranges += n;
	}
	glDepthMask(GL_FALSE);
	glEnable(GL_BLEND);
	if (s.n_glow > 0) {
		glUseProgram(s.glow);
		glBindVertexArray(s.vao_glow[r]);
		glDrawArrays(GL_TRIANGLES, 0, s.n_glow);
		s.drawn(static_cast<uint32_t>(s.n_glow));
	}

	/* ---- the car itself, over the scene as the CPU renderer has it */
	glDisable(GL_DEPTH_TEST);
	if (s.ego_picture >= 0) {
		glBindTexture(GL_TEXTURE_2D, s.car_tex[s.ego_picture]);
		glUseProgram(s.sprite);
		glUniform4fv(s.car_box, 1, s.ego_box);
		glBindVertexArray(s.vao_none);
		glDrawArrays(GL_TRIANGLE_STRIP, 0, 4);
		s.drawn(6);
	}

	/* ---- the flat parts */
	if (s.ui.count() > 0) {
		glBindTexture(GL_TEXTURE_2D, s.atlas);
		glUseProgram(s.flat);
		glBindVertexArray(s.vao_flat[r]);
		glDrawArrays(GL_TRIANGLES, 0, s.ui.count());
		s.drawn(static_cast<uint32_t>(s.ui.count()));
	}
	glDisable(GL_BLEND);
	glDepthMask(GL_TRUE);
	glBindVertexArray(0);
	glUseProgram(0);
	s.rep.ui_dropped = s.ui.dropped() + s.dropped;
	if (report != nullptr)
		*report = s.rep;
	return true;
}

}  // namespace sdv::scene
