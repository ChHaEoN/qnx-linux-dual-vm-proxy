/*
 * scene_screen.cpp -- qnx-cluster-scene's window on QNX: Screen and EGL (scene_app.hpp). The only file of the scene that is not
 * portable, built by q++ alone; the binary is QNX-derived and never enters the tree.
 *
 * One opaque full-screen window under qnx-cluster's (its z-order is BACK_Z_OVER), with a depth buffer and 4 samples a pixel where a
 * configuration has them. Its z-order is below 0, which application windows are ordered against (screen.h,
 * SCREEN_PROPERTY_ZORDER): qnx-cluster sets one only with --scene gpu, and a scene that runs beside another --scene must not lie
 * over its picture either. The size is the window's own when none is given. eglSwapInterval 1 sets the pace.
 */
#include <EGL/egl.h>
#include <screen/screen.h>

#include "scene_app.hpp"

namespace {

constexpr int kZUnder = -10;
constexpr int kBuffers = 2;
constexpr int kConfigs = 128;

class ScreenWindow final : public sdv::scene::Window {
public:
	~ScreenWindow() override
	{
		if (display_ != EGL_NO_DISPLAY) {
			eglMakeCurrent(display_, EGL_NO_SURFACE, EGL_NO_SURFACE, EGL_NO_CONTEXT);
			eglTerminate(display_);
		}
		if (window_ != nullptr)
			screen_destroy_window(window_);
		if (context_ != nullptr)
			screen_destroy_context(context_);
	}

	bool open(int *width, int *height, const char **why) noexcept override
	{
		static const EGLint version[] = {EGL_CONTEXT_CLIENT_VERSION, 3, EGL_NONE};
		int format = SCREEN_FORMAT_RGBX8888, usage = SCREEN_USAGE_OPENGL_ES3, z = kZUnder, none = SCREEN_TRANSPARENCY_NONE;
		int size[2] = {*width, *height};
		EGLConfig config = nullptr;

		*why = "the Screen window";
		if (screen_create_context(&context_, SCREEN_APPLICATION_CONTEXT) != 0 || screen_create_window(&window_, context_) != 0)
			return false;
		if (size[0] == 0 && screen_get_window_property_iv(window_, SCREEN_PROPERTY_BUFFER_SIZE, size) != 0)
			return false;
		if (screen_set_window_property_iv(window_, SCREEN_PROPERTY_FORMAT, &format) != 0
		    || screen_set_window_property_iv(window_, SCREEN_PROPERTY_USAGE, &usage) != 0
		    || screen_set_window_property_iv(window_, SCREEN_PROPERTY_TRANSPARENCY, &none) != 0
		    || screen_set_window_property_iv(window_, SCREEN_PROPERTY_ZORDER, &z) != 0
		    || screen_set_window_property_iv(window_, SCREEN_PROPERTY_BUFFER_SIZE, size) != 0
		    || screen_create_window_buffers(window_, kBuffers) != 0)
			return false;
		*why = "EGL";
		display_ = eglGetDisplay(EGL_DEFAULT_DISPLAY);
		if (display_ == EGL_NO_DISPLAY || !eglInitialize(display_, nullptr, nullptr) || !eglBindAPI(EGL_OPENGL_ES_API))
			return false;
		*why = "an EGL configuration";
		if (!choose(4, &config) && !choose(0, &config))
			return false;
		*why = "the OpenGL ES 3.0 context";
		const EGLContext gl = eglCreateContext(display_, config, EGL_NO_CONTEXT, version);
		if (gl == EGL_NO_CONTEXT)
			return false;
		*why = "the window's surface";
		surface_ = eglCreateWindowSurface(display_, config, window_, nullptr);
		if (surface_ == EGL_NO_SURFACE || !eglMakeCurrent(display_, surface_, surface_, gl) || !eglSwapInterval(display_, 1))
			return false;
		*width = size[0];
		*height = size[1];
		*why = "";
		return true;
	}

	bool post(const char **why) noexcept override
	{
		*why = "eglSwapBuffers";
		return eglSwapBuffers(display_, surface_) == EGL_TRUE;
	}

private:
	/* 8 bits a colour exactly, which eglChooseConfig takes as a lower bound only. */
	bool choose(EGLint samples, EGLConfig *out) const noexcept
	{
		const EGLint want[] = {EGL_SURFACE_TYPE, EGL_WINDOW_BIT, EGL_RENDERABLE_TYPE, EGL_OPENGL_ES3_BIT, EGL_RED_SIZE, 8, EGL_GREEN_SIZE, 8,
				       EGL_BLUE_SIZE, 8, EGL_DEPTH_SIZE, 16, EGL_SAMPLES, samples, EGL_NONE};
		EGLConfig all[kConfigs];
		EGLint n = 0, r = 0, g = 0, b = 0;

		if (!eglChooseConfig(display_, want, all, kConfigs, &n))
			return false;
		for (EGLint i = 0; i < n; i++)
			if (eglGetConfigAttrib(display_, all[i], EGL_RED_SIZE, &r) && eglGetConfigAttrib(display_, all[i], EGL_GREEN_SIZE, &g)
			    && eglGetConfigAttrib(display_, all[i], EGL_BLUE_SIZE, &b) && r == 8 && g == 8 && b == 8) {
				*out = all[i];
				return true;
			}
		return false;
	}

	screen_context_t context_ = nullptr;
	screen_window_t window_ = nullptr;
	EGLDisplay display_ = EGL_NO_DISPLAY;
	EGLSurface surface_ = EGL_NO_SURFACE;
};

}  // namespace

int main(int argc, char **argv)
{
	ScreenWindow window;

	return sdv::scene::scene_main(argc, argv, &window);
}
