/*
 * scene_shaders.hpp -- the scene's GLSL ES 3.00 (sdv/cluster/scene). Every fragment shader begins with kCommon, which states its
 * precisions; none asks for an extension. Colours are display values, as the settled palette gives them.
 *
 * Places: "right, up, depth" metres from the camera's foot, depth along the ground; the camera looks down by its pitch, as the CPU
 * renderer's does (cl_r2_layout.h). "ahead, left" are metres in the car's frame.
 */
#ifndef SDV_SCENE_SHADERS_HPP
#define SDV_SCENE_SHADERS_HPP

namespace sdv::scene {

/* The frame's numbers, the same block in every program (scene.cpp's FrameBlock). */
constexpr char kCommon[] = R"(#version 300 es
precision highp float;
precision highp int;
precision mediump sampler2D;
precision mediump sampler2DArray;
layout(std140) uniform Frame {
	vec4 cam;	/* the centre's x, the horizon's y, the focal length (design px), the camera's height */
	vec4 depth;	/* the car's depth, the fog's length, the far plane's a and b */
	vec4 view;	/* the design box's left and bottom in the target, pixels a design pixel, 0 */
	vec4 pose;	/* cos and sin of the car's heading, its x and y in the pack's metres */
	vec4 accent;	/* rgb, 1 in the autopilot layout */
	vec4 mask;	/* the scene's left and right edge, their softness, 0 */
	vec4 field;	/* the distance field's x and y, 1 / its width and height; 0 0 for none */
	vec4 near;	/* where the buildings begin, over how many metres, their plane's a and b */
	vec4 tilt;	/* the camera's pitch: sine, cosine; the picture's y straight ahead of it, 0 */
};
)";

/* For vertex shaders: the projection. */
constexpr char kProject[] = R"(
vec4 project(vec3 p) {	/* right, up, depth */
	float up = p.y - cam.w, w = p.z * tilt.y - up * tilt.x, v = up * tilt.y + p.z * tilt.x;
	return vec4((cam.x / 960.0 - 1.0) * w + cam.z / 960.0 * p.x, (1.0 - tilt.z / 540.0) * w + cam.z / 540.0 * v, depth.z * w + depth.w, w);
}
vec2 to_car(vec2 m) {	/* the pack's metres to ahead, left */
	vec2 d = m - pose.zw;
	return vec2(pose.x * d.x + pose.y * d.y, pose.x * d.y - pose.y * d.x);
}
)";

/* For fragment shaders: the sky, the field behind everything, the fog into it and the scene's soft edges. */
constexpr char kLight[] = R"(
uniform sampler2DArray u_back;
vec2 design() {
	return vec2((gl_FragCoord.x - view.x) / view.z, 1080.0 - (gl_FragCoord.y - view.y) / view.z);
}
vec3 back(vec2 d, float road) {	/* the baked background (kBakeF): with no road (0) to the settled straight one (1) */
	vec2 t = vec2(d.x / 1920.0, 1.0 - d.y / 1080.0);
	vec3 c = vec3(0.0);
	if (accent.w < 1.0)
		c = mix(texture(u_back, vec3(t, 0.0)).rgb, texture(u_back, vec3(t, 1.0)).rgb, road) * (1.0 - accent.w);
	if (accent.w > 0.0)
		c += mix(texture(u_back, vec3(t, 2.0)).rgb, texture(u_back, vec3(t, 3.0)).rgb, road) * accent.w;
	return c;
}
float fog(float z) {
	return 1.0 - exp(-max(0.0, z - depth.x - 1.38) / depth.y);
}
float inside(vec2 d) {	/* the QM layer's area of the layout: what is drawn in it thins out at its sides */
	return smoothstep(mask.x, mask.x + mask.z, d.x) * (1.0 - smoothstep(mask.y - mask.z, mask.y, d.x))
	       * smoothstep(112.0, 200.0, d.y) * (1.0 - smoothstep(976.0, 1016.0, d.y));
}
float grain() {	/* under one step of an 8-bit colour: it keeps the dark gradients from showing steps */
	return (fract(52.9829189 * fract(dot(gl_FragCoord.xy, vec2(0.06711056, 0.00583715)))) - 0.5) / 255.0;
}
)";

/* ------------------------------------------------------------------ the sky and the ground, one triangle over the picture */
constexpr char kGroundV[] = R"(
void main() {
	gl_Position = vec4(gl_VertexID == 1 ? 3.0 : -1.0, gl_VertexID == 2 ? 3.0 : -1.0, 0.0, 1.0);
}
)";
constexpr char kGroundF[] = R"(
uniform sampler2D u_field;
out vec4 o;
void main() {
	vec2 d = design();
	/* The road plane under this pixel: metres ahead of the car and to its right. */
	float drop = max(d.y - cam.y, 0.5), z = cam.z * cam.w / (drop * tilt.y * tilt.y) - cam.w * tilt.x / tilt.y;
	float right = (d.x - cam.x) * cam.w / (drop * tilt.y), ahead = z - depth.x, road = 1.0;
	vec2 m = pose.zw + vec2(pose.x * ahead + pose.y * right, pose.y * ahead - pose.x * right);
	float dist = (texture(u_field, (m - field.xy) * field.zw).r * 255.0 - 128.0) / 16.0;
	if (d.y > cam.y && field.z > 0.0) {	/* the pack's roads in the scene, the settled one outside it */
		float soft = clamp(fwidth(dist), 0.30, 1.5);
		road = mix(1.0, smoothstep(-soft, soft, dist) + 0.35 * (1.0 - smoothstep(-soft, soft, dist)) * smoothstep(-5.5, -0.2, dist), inside(d));
	}
	o = vec4(back(d, road) + grain(), 1.0);
}
)";

/*
 * The background, drawn four times when the scene is made and sampled after: the night, the sky, the horizon's glow, the ground with
 * its fog and its dark far field, the light round the car, the dials' calm ground and light, and the vignette. It is cl_r2_static.c's
 * background with the same numbers, so that the picture goes on unbroken where the CPU renderer's own begins.
 */
constexpr char kBakeF[] = R"(
uniform vec4 u_look[6];	/* camera cx, horizon, F, H | st, ct, the car's middle, the road | sl, sr, side, glow_x | shade, pool x, y, rx |
			 * pool ry, dials, 0, 0 | the horizon's colour */
uniform vec3 u_glow;
out vec4 o;
float bell(float x, float r) { x /= r; return exp(-x * x); }
void main() {
	vec4 c = u_look[0], t = u_look[1], a = u_look[2], b = u_look[3], e = u_look[4];
	float x = gl_FragCoord.x * 2.0, y = 1080.0 - gl_FragCoord.y * 2.0, hy = c.y;
	vec3 base = mix(vec3(2.0, 10.0, 14.0), vec3(1.0, 4.0, 6.0), y / 1080.0) + vec3(6.0, 37.0, 48.0) * (bell(y - b.z, e.x) * bell(x - b.y, b.w) * 0.8), s;
	if (y < hy) {
		float k = y < 72.0 ? 1.0 : (hy - y) / (hy - 72.0);
		s = mix(vec3(5.0, 26.0, 34.0), vec3(1.0, 5.0, 7.0), sqrt(k) * 0.8 + k * 0.2);
	} else {
		float n = max(y - hy, 0.5), z = c.z * c.w / (n * t.y * t.y) - t.z - c.w * t.x / t.y, zp = max(z, 0.0), ax = abs(x - c.x) * c.w / (n * t.y);
		s = mix(vec3(5.0, 12.0, 16.0), vec3(14.0, 27.0, 34.0), t.w * (1.0 - smoothstep(5.6, 6.2, ax)));
		s *= 0.55 + 0.45 * exp(-zp / 45.0) + 0.5 * bell(z - 8.0, 26.0) * bell(ax, 9.0);
		float d = length(vec2(max(ax - 0.62, 0.0), max(abs(z) - 1.85, 0.0)));
		s *= 1.0 - 0.6 * (0.55 * bell(d, 0.22) + 0.28 * bell(d, 1.2));
		s += u_glow * (bell(d, 1.4) * smoothstep(0.0, 0.9, d) * 0.53);
		s = mix(s, vec3((s.r + s.g + s.b) * 0.15 + 3.06), smoothstep(6.0, 24.0, z));
		s = mix(s, vec3(5.0, 26.0, 34.0), 1.0 - exp(-zp / 60.0));
	}
	s += u_look[5].rgb * (bell(y - hy, 30.0) * bell(x - c.x, a.w));
	float in_x = smoothstep(a.x - 260.0, a.x + 140.0, x) * (1.0 - smoothstep(a.y - 140.0, a.y + 260.0, x));
	s = mix(base, s, mix(a.z, 1.0, in_x) * (0.25 + 0.75 * smoothstep(60.0, hy - 60.0, y)));
	s = mix(s, vec3(5.0, 7.0, 10.0), (1.0 - smoothstep(a.x - 260.0, a.x + 40.0, x) + smoothstep(a.y - 40.0, a.y + 260.0, x)) * b.x);
	s += vec3(6.0, 32.0, 42.0) * (e.y * (bell(y - 600.0, 265.0) * bell(x - 330.0, 265.0) + 0.9 * bell(y - 480.0, 180.0) * bell(x - 1600.0, 180.0)));
	s *= 1.0 - 0.5 * smoothstep(0.55, 1.25, length(vec2((2.0 * x - 1920.0) / 2380.0, (2.0 * y - 1124.0) / 1512.0)));
	o = vec4(s / 255.0, 1.0);
}
)";

/* ------------------------------------------------------------------ the pack's lines */
constexpr char kLineV[] = R"(
layout(location = 0) in vec2 a_place;
layout(location = 1) in vec2 a_across;
layout(location = 2) in vec2 a_run;	/* metres along, the kind (negative on the right side) */
out vec3 v_run;	/* metres along, strength, depth */
flat out int v_kind;
void main() {
	int kind = int(abs(a_run.y) + 0.5);
	float width = kind == 1 ? 0.085 : kind == 2 ? 0.055 : 0.075;
	float z = max(to_car(a_place).x + depth.x, 1.0), least = 0.75 * z / (cam.z * view.z);
	float drawn = max(width, least);
	vec2 p = to_car(a_place + a_across * drawn);
	v_run = vec3(a_run.x, (kind == 4 ? 0.43 : kind == 2 ? 0.30 : 0.59) * width / drawn, p.x + depth.x);
	v_kind = kind;
	gl_Position = project(vec3(-p.y, 0.0, p.x + depth.x));
}
)";
constexpr char kLineF[] = R"(
in vec3 v_run;
flat in int v_kind;
out vec4 o;
void main() {
	float far = clamp((96.4 + depth.x - v_run.z) / 95.0, 0.0, 1.0), a = v_run.y * far * far;
	if (v_kind == 4) {	/* 3 m of line, 6 m of gap; their mean where a pixel holds more than a gap */
		float step = fwidth(v_run.x), on = 1.5 - abs(fract(v_run.x / 9.0) * 9.0 - 4.5);
		a *= mix(clamp(on / max(step, 0.01) + 0.5, 0.0, 1.0), 0.333, clamp(step / 5.0 - 0.4, 0.0, 1.0));
	}
	vec2 d = design();
	a *= inside(d);
	o = vec4(vec3(0.624, 0.937, 1.0) * a, a);
}
)";

/* ------------------------------------------------------------------ the buildings */
constexpr char kBuildingV[] = R"(
layout(location = 0) in vec3 a_place;
layout(location = 1) in vec3 a_side;	/* the wall's normal (0 0 on a roof), the building's height */
layout(location = 2) in vec2 a_corner;	/* metres along the wall to the corners either side */
out vec4 v_wall;	/* metres to the corners, height here, height of the whole */
out vec2 v_shade;	/* the light on this side (-1 on a roof), depth */
invariant gl_Position;
void main() {
	vec2 p = to_car(a_place.xy);
	float z = p.x + depth.x;
	v_wall = vec4(a_corner, a_place.z, a_side.z);
	v_shade = vec2(dot(a_side.xy, a_side.xy) < 0.1 ? -1.0 : 0.5 + 0.5 * dot(a_side.xy, vec2(0.76, 0.65)), z);
	gl_Position = project(vec3(-p.y, a_place.z, z));
	gl_Position.z = near.z * gl_Position.w + near.w;	/* a plane of their own: what would stand between the camera and the car is cut */
}
)";
constexpr char kBuildingF[] = R"(
in vec4 v_wall;
in vec2 v_shade;
out vec4 o;
void main() {
	vec2 d = design();
	float z = v_shade.y, seen = smoothstep(near.x, near.x + near.y, z), up = v_wall.z / v_wall.w;
	vec3 c;
	if (v_shade.x < 0.0) {
		c = vec3(0.062, 0.170, 0.205);
	} else {
		c = mix(vec3(0.034, 0.104, 0.130), vec3(0.078, 0.205, 0.245), v_shade.x) * mix(1.16, 0.84, up);
		/* Windows, 2.7 m by a floor of 3.1 m, gone before they are finer than the pixels. */
		vec2 g = vec2(v_wall.x / 2.7, (v_wall.z - 0.5) / 3.1), w = fwidth(g);
		vec2 in_g = abs(fract(g) - 0.5);
		vec2 pane = clamp((vec2(0.27, 0.25) - in_g) / max(w, 0.001) + 0.5, 0.0, 1.0);
		float show = (1.0 - smoothstep(0.22, 0.55, max(w.x, w.y))) * step(0.5, v_wall.z) * step(v_wall.z, v_wall.w - 0.7)
			     * step(0.35, v_wall.x) * step(0.35, v_wall.y);
		c = mix(c, c * 0.58 + vec3(0.004, 0.012, 0.016), pane.x * pane.y * show);
		/* A thin light along the roof's edge and the corners: it gives the block its form. */
		float wide = max(0.07, 0.9 * z / (cam.z * view.z)), e = min(min(v_wall.x, v_wall.y), v_wall.w - v_wall.z);
		c *= mix(0.45, 1.0, smoothstep(0.0, 4.5, v_wall.z));	/* darker at its foot: it stands on the ground */
		c += vec3(0.075, 0.215, 0.250) * (1.0 - smoothstep(wide * 0.6, wide * 1.6, e)) * min(1.0, 0.07 / wide + 0.35);
	}
	c = mix(c, back(d, 1.0), fog(z) * 0.80);
	float a = 0.88 * seen * inside(d);
	o = vec4((c + grain()) * a, a);
}
)";

/* ------------------------------------------------------------------ cars, riders, people, traffic lights */
constexpr char kMeshV[] = R"(
layout(location = 0) in vec3 a_place;
layout(location = 1) in vec3 a_normal;
layout(location = 2) in vec4 a_colour;
layout(location = 3) in vec4 a_mat;	/* paint, gloss, light of its own, which lamp */
layout(location = 4) in vec4 i_place;	/* ahead, left, cos and sin of the heading */
layout(location = 5) in vec4 i_size;	/* length, width, height as a factor; the lamps lit, as a sum of 1, 2, 4 */
layout(location = 6) in vec4 i_paint;	/* rgb, how bright its own lights are */
out vec3 v_place;	/* right, up, depth */
out vec3 v_normal;
flat out vec3 v_gloss;	/* gloss, light of its own, the colour's share of paint */
out vec3 v_colour;
void main() {
	vec3 p = a_place * i_size.xyz, n = a_normal / i_size.xyz;
	vec2 a = vec2(i_place.z * p.x - i_place.w * p.y, i_place.w * p.x + i_place.z * p.y) + i_place.xy;
	vec2 b = vec2(i_place.z * n.x - i_place.w * n.y, i_place.w * n.x + i_place.z * n.y);
	float lit = a_mat.z * i_paint.a;
	vec3 colour = mix(a_colour.rgb, i_paint.rgb, a_mat.x);
	int lamp = int(a_mat.w * 255.0 + 0.5);
	if (lamp > 0 && ((int(i_size.w + 0.5) >> (lamp - 1)) & 1) == 1) {
		colour = lamp == 1 ? vec3(1.0, 0.27, 0.22) : lamp == 2 ? vec3(1.0, 0.66, 0.16) : vec3(0.36, 1.0, 0.62);
		lit = 1.0;
	}
	v_place = vec3(-a.y, p.z, a.x + depth.x);
	v_normal = vec3(-b.y, n.z, b.x);
	v_gloss = vec3(a_mat.y, lit, a_mat.x);
	v_colour = colour;
	gl_Position = project(v_place);
}
)";
constexpr char kMeshF[] = R"(
in vec3 v_place;
in vec3 v_normal;
flat in vec3 v_gloss;
in vec3 v_colour;
out vec4 o;
void main() {
	vec2 d = design();
	vec3 eye = normalize(vec3(0.0, cam.w, 0.0) - v_place), n = normalize(v_normal);
	n = dot(n, eye) < 0.0 ? -n : n;
	vec3 away = reflect(-eye, n);
	float sky = 0.5 + 0.5 * n.y, key = max(0.0, dot(n, vec3(-0.28, 0.78, -0.56))), rim = 1.0 - max(0.0, dot(n, eye));
	/* What the paint mirrors: dark above, the horizon's band of light, the road below. */
	float band = max(0.0, 1.0 - abs(away.y - 0.10) * 3.2), high = smoothstep(0.35, 0.95, away.y);
	vec3 mirror = accent.rgb * vec3(0.45, 0.62, 0.66) * (band * band) + vec3(0.16, 0.26, 0.30) * high;
	vec3 c = v_colour * (0.16 + 0.34 * sky + 0.62 * key);
	c += mirror * (v_gloss.x * (0.18 + 0.82 * rim * rim * rim)) + accent.rgb * (0.10 * rim * rim * (1.0 - n.y));
	c = mix(c, v_colour, v_gloss.y);
	vec3 far = back(d, 1.0);
	c = mix(c, far, fog(v_place.z) * (1.0 - 0.45 * v_gloss.y));
	o = vec4(mix(far, c, inside(d)) + grain(), 1.0);
}
)";

/* ------------------------------------------------------------------ what lies on the ground: shadows, the path, marks */
constexpr char kDecalV[] = R"(
layout(location = 0) in vec2 a_place;	/* ahead, left */
layout(location = 1) in vec2 a_uv;
layout(location = 2) in vec4 a_par;	/* by kind; the last is the kind */
layout(location = 3) in vec4 a_colour;
out vec3 v_uv;
flat out vec4 v_par;
out vec4 v_colour;
void main() {
	float z = a_place.x + depth.x;
	v_uv = vec3(a_uv, z);
	v_par = a_par;
	v_colour = a_colour;
	gl_Position = project(vec3(-a_place.y, 0.0, z));
}
)";
constexpr char kDecalF[] = R"(
in vec3 v_uv;
flat in vec4 v_par;
in vec4 v_colour;
out vec4 o;
void main() {
	vec3 c = v_colour.rgb;
	float a = v_colour.a, add = 0.0, clear = 1.0 - fog(v_uv.z);
	if (v_par.w < 0.5) {	/* a soft shadow: half its length and width, how far it runs out */
		float r = max(0.0, 1.0 - length(max(abs(v_uv.xy) - v_par.xy, 0.0)) / v_par.z);
		a *= r * r * (3.0 - 2.0 * r);
	} else if (v_par.w < 1.5) {	/* the path: across in half widths, metres along; its length */
		float u = abs(v_uv.x), t = v_uv.y / v_par.x, pix = fwidth(v_uv.x);
		float end = 1.0 - smoothstep(0.62, 1.0, t), half_w = max(0.050, pix * 0.8);
		float line = (1.0 - smoothstep(half_w * 0.5, half_w * 1.5, abs(u - 0.95))) * min(1.0, 0.050 / half_w + 0.25);
		float fill = (1.0 - smoothstep(0.93 - pix, 0.95 + pix, u)) * mix(0.40, 0.14, t);
		float out_glow = max(0.0, 1.0 - abs(u - 0.95) / 0.62);
		clear = 0.35 + 0.65 * clear;
		c = mix(c * 0.72, mix(c, vec3(1.0), 0.28), line);
		a *= end * max(line, fill);
		add = v_colour.a * end * clear * out_glow * out_glow * 0.26;
	} else {		/* a mark: gone between two distances ahead */
		a *= 1.0 - smoothstep(v_par.x, v_par.y, v_uv.y);
	}
	float in_d = inside(design());
	if (v_par.z > 0.5 && v_par.w > 1.5)	/* the lost look's marks run on under the dials, dimmed as the ground there */
		in_d = 0.40 + 0.60 * in_d;
	a *= clear * in_d;
	o = vec4(c * a + v_colour.rgb * (add * in_d), a);
}
)";

/* ------------------------------------------------------------------ the glow round a lamp: light added, nothing covered */
constexpr char kGlowV[] = R"(
layout(location = 0) in vec4 a_place;	/* ahead, left, up, half its size in metres */
layout(location = 1) in vec2 a_corner;
layout(location = 2) in vec4 a_colour;
out vec3 v_uv;
out vec4 v_colour;
void main() {
	float z = a_place.x + depth.x;
	v_uv = vec3(a_corner, z);
	v_colour = a_colour;
	gl_Position = project(vec3(-a_place.y + a_corner.x * a_place.w, a_place.z + a_corner.y * a_place.w, z));
	float w = gl_Position.w;
	gl_Position.z = (depth.z * (w - 0.6) + depth.w) * w / max(w - 0.6, 0.1);
}
)";
constexpr char kGlowF[] = R"(
in vec3 v_uv;
in vec4 v_colour;
out vec4 o;
void main() {
	float r = max(0.0, 1.0 - dot(v_uv.xy, v_uv.xy));
	o = vec4(v_colour.rgb * (v_colour.a * r * r * r * (1.0 - 0.8 * fog(v_uv.z)) * inside(design())), 0.0);
}
)";

/* ------------------------------------------------------------------ the flat parts: cards, text, brackets, the sign */
constexpr char kFlatV[] = R"(
layout(location = 0) in vec2 a_place;	/* design pixels */
layout(location = 1) in vec2 a_uv;
layout(location = 2) in vec4 a_par;	/* half width, half height, corner, kind */
layout(location = 3) in vec4 a_colour;
out vec2 v_uv;
flat out vec4 v_par;
out vec4 v_colour;
void main() {
	v_uv = a_uv;
	v_par = a_par;
	v_colour = a_colour;
	gl_Position = vec4(a_place.x / 960.0 - 1.0, 1.0 - a_place.y / 540.0, 0.0, 1.0);
}
)";
constexpr char kFlatF[] = R"(
uniform sampler2D u_atlas;
in vec2 v_uv;
flat in vec4 v_par;
in vec4 v_colour;
out vec4 o;
void main() {
	float glyph = textureLod(u_atlas, v_uv, 0.0).r, a = 1.0;
	if (v_par.w < 0.5) {
		a = glyph;
	} else if (v_par.w < 2.5) {	/* 1 a filled round box, 2 its outline */
		vec2 q = abs(v_uv) - v_par.xy + v_par.z;
		float e = length(max(q, 0.0)) + min(max(q.x, q.y), 0.0) - v_par.z, s = view.z;
		a = v_par.w < 1.5 ? clamp(0.5 - e * s, 0.0, 1.0) : clamp(1.1 - abs(e + 0.75) * s, 0.0, 1.0);
	}
	a *= v_colour.a;
	o = vec4(v_colour.rgb * a, a);
}
)";

/* ------------------------------------------------------------------ the car itself */
constexpr char kCarV[] = R"(
uniform vec4 u_box;	/* the picture's left, top, right and bottom in design pixels */
out vec2 v_uv;
void main() {
	v_uv = vec2(float(gl_VertexID & 1), float(gl_VertexID >> 1));
	vec2 p = mix(u_box.xy, u_box.zw, v_uv);
	gl_Position = vec4(p.x / 960.0 - 1.0, 1.0 - p.y / 540.0, 0.0, 1.0);
}
)";
constexpr char kCarF[] = R"(
uniform sampler2D u_car;
in vec2 v_uv;
out vec4 o;
void main() { o = texture(u_car, v_uv); }
)";

}  // namespace sdv::scene

#endif  // SDV_SCENE_SHADERS_HPP
