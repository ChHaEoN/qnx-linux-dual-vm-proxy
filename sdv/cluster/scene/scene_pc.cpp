/*
 * scene_pc.cpp -- qnx-cluster-scene on a PC: scene_app.cpp behind a window in memory, for the tests and to look at it with qnx-cluster's
 * own PC form (../cluster_pc.c). Not the board's program.
 *
 * Mesa's EGL without a window. SCENE_PC_SHOT names a file that is written anew (by rename) with every frame posted, as a PPM; unset,
 * none is. SCENE_PC_STOP_AFTER=N stands still after N frames as a hung driver would: post does not come back.
 */
#include <EGL/egl.h>
#include <EGL/eglext.h>
#include <GLES3/gl3.h>
#include <time.h>
#include <unistd.h>

#include <cstdio>
#include <cstdlib>
#include <string>
#include <vector>

#include "scene_app.hpp"

namespace {

class MemoryWindow final : public sdv::scene::Window {
public:
	bool open(int *width, int *height, const char **why) noexcept override
	{
		static const EGLint want[] = {EGL_RENDERABLE_TYPE, EGL_OPENGL_ES3_BIT, EGL_SURFACE_TYPE, EGL_PBUFFER_BIT, EGL_NONE};
		static const EGLint version[] = {EGL_CONTEXT_MAJOR_VERSION, 3, EGL_NONE};
		const EGLDisplay d = eglGetPlatformDisplay(EGL_PLATFORM_SURFACELESS_MESA, nullptr, nullptr);
		EGLConfig config;
		EGLint n = 0;
		GLuint rb[2], fb;

		if (*width == 0)
			*width = 1920, *height = 1080;
		w_ = *width, h_ = *height;
		*why = "EGL";
		if (d == EGL_NO_DISPLAY || !eglInitialize(d, nullptr, nullptr) || !eglBindAPI(EGL_OPENGL_ES_API)
		    || !eglChooseConfig(d, want, &config, 1, &n) || n < 1)
			return false;
		const EGLContext c = eglCreateContext(d, config, EGL_NO_CONTEXT, version);
		if (c == EGL_NO_CONTEXT || !eglMakeCurrent(d, EGL_NO_SURFACE, EGL_NO_SURFACE, c))
			return false;
		glGenFramebuffers(1, &fb);
		glGenRenderbuffers(2, rb);
		glBindFramebuffer(GL_FRAMEBUFFER, fb);
		glBindRenderbuffer(GL_RENDERBUFFER, rb[0]);
		glRenderbufferStorage(GL_RENDERBUFFER, GL_RGBA8, w_, h_);
		glFramebufferRenderbuffer(GL_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_RENDERBUFFER, rb[0]);
		glBindRenderbuffer(GL_RENDERBUFFER, rb[1]);
		glRenderbufferStorage(GL_RENDERBUFFER, GL_DEPTH_COMPONENT24, w_, h_);
		glFramebufferRenderbuffer(GL_FRAMEBUFFER, GL_DEPTH_ATTACHMENT, GL_RENDERBUFFER, rb[1]);
		*why = "the framebuffer";
		return glCheckFramebufferStatus(GL_FRAMEBUFFER) == GL_FRAMEBUFFER_COMPLETE;
	}

	bool post(const char **why) noexcept override
	{
		const char *shot = std::getenv("SCENE_PC_SHOT"), *stop = std::getenv("SCENE_PC_STOP_AFTER");
		const timespec pace = {0, 33000000};

		*why = "the picture's file";
		if (shot != nullptr && !write(shot))
			return false;
		while (stop != nullptr && posted_ + 1 >= std::atol(stop))
			pause();
		posted_++;
		nanosleep(&pace, nullptr);
		return true;
	}

private:
	bool write(const std::string &name) const
	{
		const size_t w = static_cast<size_t>(w_), h = static_cast<size_t>(h_);
		std::vector<unsigned char> px(w * h * 4), row(w * 3);
		FILE *f = std::fopen((name + ".new").c_str(), "wb");
		bool ok = f != nullptr;

		if (!ok)
			return false;
		glReadPixels(0, 0, w_, h_, GL_RGBA, GL_UNSIGNED_BYTE, px.data());
		std::fprintf(f, "P6\n%d %d\n255\n", w_, h_);
		for (size_t y = h; y-- > 0;) {
			for (size_t x = 0; x < w * 3; x++)
				row[x] = px[(y * w + x / 3) * 4 + x % 3];
			ok = std::fwrite(row.data(), 1, row.size(), f) == row.size() && ok;
		}
		return std::fclose(f) == 0 && ok && std::rename((name + ".new").c_str(), name.c_str()) == 0;
	}

	int w_ = 0, h_ = 0;
	long posted_ = 0;
};

}  // namespace

int main(int argc, char **argv)
{
	MemoryWindow window;

	return sdv::scene::scene_main(argc, argv, &window);
}
