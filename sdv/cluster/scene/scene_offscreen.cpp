/*
 * scene_offscreen.cpp -- the scene's test driver on a PC: a QCQ1 recording and a map pack in, pictures (PPM) and a text dump out, with
 * EGL and no window (sdv/cluster/scene). It is a test tool and not the cluster's program.
 *
 *   scene-offscreen --rec FILE [--pack FILE] [--extras FILE] [--size WxH] [--samples N] [--hide KIND[,KIND]] [--quick]
 *                   --shot MS ANIM NAME [--shot ...]
 *
 * The recording is text: a line `MS HEX` a datagram, times not falling, blank lines and lines from '#' left out. Each shot, in the
 * order given (times not falling), takes the datagrams up to its time through cl_qm_step, ticks to the time and draws the layout ANIM
 * (0 manual, 1000 autopilot). NAME.ppm gets the picture; a NAME of - writes none. The dump goes to stdout, `key value` lines a shot.
 * The extras file has lines `light X Y HEADING dark|red|redamber|amber|green` and `person X Y HEADING HEIGHT`, metres and degrees in
 * the car's frame: what QCQ1 does not carry. --quick leaves the pack's counts out, as a product would.
 * Exit 0; 1 for a file or GL that refuses; 2 for a wrong command line.
 */
#include <EGL/egl.h>
#include <EGL/eglext.h>
#include <GLES3/gl3.h>

#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <new>
#include <string>
#include <vector>

#include "scene.hpp"

using namespace sdv::scene;

/* Allocations made by this program's own objects (the linker's --wrap), counted to show that a frame makes none. */
static long g_allocs;
extern "C" {
void *__real_malloc(size_t n);
void *__wrap_malloc(size_t n);
void *__wrap_malloc(size_t n) { g_allocs++; return __real_malloc(n); }
void *__real__Znwm(size_t n);
void *__wrap__Znwm(size_t n);
void *__wrap__Znwm(size_t n) { g_allocs++; return __real__Znwm(n); }
void *__real__Znam(size_t n);
void *__wrap__Znam(size_t n);
void *__wrap__Znam(size_t n) { g_allocs++; return __real__Znam(n); }
void *__real__ZnwmRKSt9nothrow_t(size_t n, const std::nothrow_t &t);
void *__wrap__ZnwmRKSt9nothrow_t(size_t n, const std::nothrow_t &t);
void *__wrap__ZnwmRKSt9nothrow_t(size_t n, const std::nothrow_t &t) { g_allocs++; return __real__ZnwmRKSt9nothrow_t(n, t); }
void *__real__ZnamRKSt9nothrow_t(size_t n, const std::nothrow_t &t);
void *__wrap__ZnamRKSt9nothrow_t(size_t n, const std::nothrow_t &t);
void *__wrap__ZnamRKSt9nothrow_t(size_t n, const std::nothrow_t &t) { g_allocs++; return __real__ZnamRKSt9nothrow_t(n, t); }
}

struct Datagram {
	uint64_t ms = 0;
	std::vector<unsigned char> bytes;
};
struct Shot {
	uint64_t ms;
	int anim;
	std::string name;
};

static bool read_file(const char *path, std::vector<unsigned char> *out)
{
	static unsigned char buf[65536];
	FILE *f = std::fopen(path, "rb");
	size_t n;

	if (f == nullptr)
		return false;
	while ((n = std::fread(buf, 1, sizeof buf, f)) > 0)
		out->insert(out->end(), buf, buf + n);
	std::fclose(f);
	out->shrink_to_fit();	/* a heap block of its exact length, for the sanitizers */
	return true;
}

static std::vector<std::string> lines_of(const std::vector<unsigned char> &text)
{
	std::vector<std::string> out(1);

	for (unsigned char c : text) {
		if (c == '\n')
			out.emplace_back();
		else if (c != '\r')
			out.back().push_back(static_cast<char>(c));
	}
	return out;
}

static int hex(char c)
{
	return c >= '0' && c <= '9' ? c - '0' : c >= 'a' && c <= 'f' ? c - 'a' + 10 : -1;
}

static bool read_recording(const char *path, std::vector<Datagram> *out)
{
	std::vector<unsigned char> text;

	if (!read_file(path, &text))
		return false;
	for (const std::string &l : lines_of(text)) {
		char *end = nullptr;
		Datagram d;

		if (l.empty() || l[0] == '#')
			continue;
		d.ms = std::strtoull(l.c_str(), &end, 10);
		if (end == l.c_str() || (*end != ' ' && *end != 0) || (!out->empty() && d.ms < out->back().ms))
			return false;
		while (*end == ' ')
			end++;
		for (; end[0] != 0; end += 2) {
			if (hex(end[0]) < 0 || hex(end[1]) < 0)
				return false;
			d.bytes.push_back(static_cast<unsigned char>(hex(end[0]) << 4 | hex(end[1])));
		}
		d.bytes.shrink_to_fit();
		out->push_back(std::move(d));
	}
	return true;
}

static bool read_extras(const char *path, Extras *out)
{
	static const char *const lamp[5] = {"dark", "red", "redamber", "amber", "green"};
	std::vector<unsigned char> text;

	if (!read_file(path, &text))
		return false;
	for (const std::string &l : lines_of(text)) {
		char what[16], state[16];
		float x, y, h, t;

		if (l.empty() || l[0] == '#')
			continue;
		if (std::sscanf(l.c_str(), "%15s %f %f %f %15s", what, &x, &y, &h, state) != 5)
			return false;
		if (std::strcmp(what, "light") == 0 && out->n_lights < kLightsMax) {
			int k = 0;

			while (k < 5 && std::strcmp(lamp[k], state) != 0)
				k++;
			if (k == 5)
				return false;
			out->light[out->n_lights++] = {x, y, h, static_cast<Lamp>(k)};
		} else if (std::strcmp(what, "person") == 0 && out->n_people < kPeopleMax && std::sscanf(state, "%f", &t) == 1) {
			out->person[out->n_people++] = {x, y, h, t};
		} else {
			return false;
		}
	}
	return true;
}

static bool write_ppm(const std::string &name, const std::vector<unsigned char> &pixels, size_t w, size_t h)
{
	FILE *f = std::fopen((name + ".ppm").c_str(), "wb");
	std::vector<unsigned char> row(w * 3);
	bool ok = f != nullptr;

	if (!ok)
		return false;
	std::fprintf(f, "P6\n%zu %zu\n255\n", w, h);
	for (size_t y = h; y-- > 0;) {
		for (size_t x = 0; x < w; x++)
			std::memcpy(&row[x * 3], &pixels[(y * w + x) * 4], 3);
		ok = std::fwrite(row.data(), 1, row.size(), f) == row.size() && ok;
	}
	return std::fclose(f) == 0 && ok;
}

static bool start_egl()
{
	static const EGLint want[] = {EGL_RENDERABLE_TYPE, EGL_OPENGL_ES3_BIT, EGL_SURFACE_TYPE, EGL_PBUFFER_BIT, EGL_RED_SIZE, 8,
				      EGL_GREEN_SIZE, 8, EGL_BLUE_SIZE, 8, EGL_NONE};
	static const EGLint version[] = {EGL_CONTEXT_MAJOR_VERSION, 3, EGL_CONTEXT_MINOR_VERSION, 0, EGL_NONE};
	static const EGLint small[] = {EGL_WIDTH, 16, EGL_HEIGHT, 16, EGL_NONE};
	EGLDisplay d = eglGetPlatformDisplay(EGL_PLATFORM_SURFACELESS_MESA, nullptr, nullptr);
	EGLConfig config;
	EGLint n = 0;

	if (d == EGL_NO_DISPLAY || !eglInitialize(d, nullptr, nullptr))
		return false;
	if (!eglBindAPI(EGL_OPENGL_ES_API) || !eglChooseConfig(d, want, &config, 1, &n) || n < 1)
		return false;
	EGLContext c = eglCreateContext(d, config, EGL_NO_CONTEXT, version);
	EGLSurface s = eglCreatePbufferSurface(d, config, small);
	return c != EGL_NO_CONTEXT && s != EGL_NO_SURFACE && eglMakeCurrent(d, s, s, c);
}

static void dump(const Shot &s, const Report &r, const cl_qm_ctx &qm, long allocs, unsigned gl_error)
{
	static const char *const looks[] = {"live", "partial", "no-pose", "stale", "absent"};

	std::printf("shot %s ms %llu anim %d\n", s.name.c_str(), static_cast<unsigned long long>(s.ms), s.anim);
	std::printf("look %s\nmissing%s%s%s%s\n", looks[static_cast<int>(r.look)], r.missing == 0 ? " none" : "",
		    r.missing & kMissingMap ? " map" : "", r.missing & kMissingObjects ? " objects" : "", r.missing & kMissingPath ? " path" : "");
	for (int i = 0; i < kKinds; i++) {
		const KindReport &k = r.kind[i];

		if (k.count > 0)
			std::printf("kind %s %d %d %d %d %d\n", kind_name(i), k.count, static_cast<int>(k.x0), static_cast<int>(k.y0),
				    static_cast<int>(k.x1 + 0.999f), static_cast<int>(k.y1 + 0.999f));
	}
	std::printf("draw-calls %d\ntriangles %d\ndropped %d\nmap-ranges %d\naccepted %llu\nallocations %ld\ngl-error %u\nend\n", r.draw_calls,
		    r.triangles, r.ui_dropped, r.map_ranges, static_cast<unsigned long long>(qm.accepted), allocs, gl_error);
}

static int usage()
{
	std::fprintf(stderr, "usage: scene-offscreen --rec FILE [--pack FILE] [--extras FILE] [--size WxH] [--samples N] [--hide KIND[,KIND]]\n"
			     "                       [--quick] --shot MS ANIM NAME [--shot ...]\n");
	return 2;
}

/* The target: a multisampled one to draw into and a plain one to read. */
static bool make_target(GLuint (&fb)[2], int samples, int width, int height)
{
	GLuint rb[3];
	bool whole;

	glGenFramebuffers(2, fb);
	glGenRenderbuffers(3, rb);
	glBindRenderbuffer(GL_RENDERBUFFER, rb[0]);
	glRenderbufferStorageMultisample(GL_RENDERBUFFER, samples, GL_RGBA8, width, height);
	glBindRenderbuffer(GL_RENDERBUFFER, rb[1]);
	glRenderbufferStorageMultisample(GL_RENDERBUFFER, samples, GL_DEPTH_COMPONENT24, width, height);
	glBindRenderbuffer(GL_RENDERBUFFER, rb[2]);
	glRenderbufferStorage(GL_RENDERBUFFER, GL_RGBA8, width, height);
	glBindFramebuffer(GL_FRAMEBUFFER, fb[0]);
	glFramebufferRenderbuffer(GL_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_RENDERBUFFER, rb[0]);
	glFramebufferRenderbuffer(GL_FRAMEBUFFER, GL_DEPTH_ATTACHMENT, GL_RENDERBUFFER, rb[1]);
	whole = glCheckFramebufferStatus(GL_FRAMEBUFFER) == GL_FRAMEBUFFER_COMPLETE;
	glBindFramebuffer(GL_FRAMEBUFFER, fb[1]);
	glFramebufferRenderbuffer(GL_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_RENDERBUFFER, rb[2]);
	return whole && glCheckFramebufferStatus(GL_FRAMEBUFFER) == GL_FRAMEBUFFER_COMPLETE;
}

static int run(const std::vector<Shot> &shots, const std::vector<Datagram> &grams, const cl_map *map, const Extras *extras, const Options &opt,
	       int width, int height, int samples)
{
	char why[700];
	GLuint fb[2];
	int rc = 0;
	size_t next = 0;
	std::vector<unsigned char> pixels(static_cast<size_t>(width) * static_cast<size_t>(height) * 4);
	cl_qm_ctx qm;

	if (!make_target(fb, samples, width, height)) {
		std::fprintf(stderr, "scene-offscreen: GL refuses the target\n");
		return 1;
	}
	std::unique_ptr<Scene> scene = Scene::create(why, sizeof why);
	if (!scene) {
		std::fprintf(stderr, "scene-offscreen: %s\n", why);
		return 1;
	}
	std::printf("renderer %s\n", reinterpret_cast<const char *>(glGetString(GL_RENDERER)));
	if (map != nullptr) {
		MapResult r = scene->set_map(map);

		std::printf("map-result %d\n", static_cast<int>(r));
		map = r == MapResult::Ok ? map : nullptr;
	}
	cl_qm_init(&qm);
	cl_qm_set_pack(&qm, map != nullptr ? map->map_id : 0);
	for (const Shot &s : shots) {
		Report rep;

		for (; next < grams.size() && grams[next].ms <= s.ms; next++)
			cl_qm_step(&qm, grams[next].ms, grams[next].bytes.data(), grams[next].bytes.size());
		cl_qm_tick(&qm, s.ms);
		glBindFramebuffer(GL_FRAMEBUFFER, fb[0]);
		const long before = g_allocs;
		const bool ok = scene->draw(qm, {s.anim}, extras, width, height, opt, &rep);
		const long allocs = g_allocs - before;
		const unsigned e = glGetError();

		if (!ok || e != 0)
			rc = 1;
		if (s.name != "-") {
			glBindFramebuffer(GL_READ_FRAMEBUFFER, fb[0]);
			glBindFramebuffer(GL_DRAW_FRAMEBUFFER, fb[1]);
			glBlitFramebuffer(0, 0, width, height, 0, 0, width, height, GL_COLOR_BUFFER_BIT, GL_NEAREST);
			glBindFramebuffer(GL_READ_FRAMEBUFFER, fb[1]);
			glReadPixels(0, 0, width, height, GL_RGBA, GL_UNSIGNED_BYTE, pixels.data());
			if (!write_ppm(s.name, pixels, static_cast<size_t>(width), static_cast<size_t>(height))) {
				std::fprintf(stderr, "scene-offscreen: cannot write %s.ppm\n", s.name.c_str());
				rc = 1;
			}
		}
		dump(s, rep, qm, allocs, e);
	}
	return rc;
}

int main(int argc, char **argv)
{
	const char *rec = nullptr, *pack = nullptr, *extras_path = nullptr;
	int width = kDesignW, height = kDesignH, samples = 4;
	std::vector<Shot> shots;
	std::vector<Datagram> grams;
	std::vector<unsigned char> pack_bytes;
	Extras extras;
	Options opt;
	cl_map map;

	for (int i = 1; i < argc; i++) {
		const std::string a = argv[i];
		const int left = argc - i - 1;

		if (a == "--rec" && left > 0) {
			rec = argv[++i];
		} else if (a == "--pack" && left > 0) {
			pack = argv[++i];
		} else if (a == "--extras" && left > 0) {
			extras_path = argv[++i];
		} else if (a == "--quick") {
			opt.measure = false;
		} else if (a == "--samples" && left > 0) {
			samples = std::atoi(argv[++i]);
		} else if (a == "--size" && left > 0) {
			if (std::sscanf(argv[++i], "%dx%d", &width, &height) != 2)
				return usage();
		} else if (a == "--hide" && left > 0) {
			const std::string all = std::string(argv[++i]) + ",";

			for (size_t p = 0, q; (q = all.find(',', p)) != std::string::npos; p = q + 1) {
				int k = 0;

				while (k < kKinds && all.compare(p, q - p, kind_name(k)) != 0)
					k++;
				if (k == kKinds)
					return usage();
				opt.hide |= 1u << k;
			}
		} else if (a == "--shot" && left > 2) {
			const Shot s = {std::strtoull(argv[i + 1], nullptr, 10), std::atoi(argv[i + 2]), argv[i + 3]};

			if (!shots.empty() && s.ms < shots.back().ms)
				return usage();
			shots.push_back(s);
			i += 3;
		} else {
			return usage();
		}
	}
	if (rec == nullptr || shots.empty() || width < 16 || height < 16 || width > kTargetMax || height > kTargetMax || samples < 0 || samples > 16)
		return usage();
	if (!read_recording(rec, &grams) || (extras_path != nullptr && !read_extras(extras_path, &extras))) {
		std::fprintf(stderr, "scene-offscreen: the recording or the extras cannot be read\n");
		return 1;
	}
	if (pack != nullptr) {
		const int r = read_file(pack, &pack_bytes) ? cl_map_open(pack_bytes.data(), pack_bytes.size(), &map) : -1;

		if (r != CL_MAP_OK) {
			std::fprintf(stderr, "scene-offscreen: the pack is refused: %d\n", r);
			return 1;
		}
	}
	if (!start_egl()) {
		std::fprintf(stderr, "scene-offscreen: no EGL context of OpenGL ES 3.0 without a window\n");
		return 1;
	}
	return run(shots, grams, pack != nullptr ? &map : nullptr, extras_path != nullptr ? &extras : nullptr, opt, width, height, samples);
}
