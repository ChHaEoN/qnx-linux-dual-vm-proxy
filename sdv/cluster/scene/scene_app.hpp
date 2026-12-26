/*
 * scene_app.hpp -- qnx-cluster-scene without its window: the arguments, the QCQ1 socket, the map pack, the loop, and what it says to
 * qnx-cluster (sdv/cluster/scene; ../cl_layer.h). A back end gives the window: scene_screen.cpp on QNX, scene_pc.cpp in memory.
 *
 *   qnx-cluster-scene --bind ADDR [--peer ADDR] [--pack FILE] [--size WxH] [--software]
 *   qnx-cluster-scene --ends FILE [--pack FILE] [--size WxH] [--software]
 *
 * --bind is the address the feed comes to (UDP port CL_QM_PORT), --peer the only sender whose datagrams are taken: IPv4 literals in
 * loopback or RFC 1918. It is a filter and not authentication. --ends takes both from the file the host wrote (../../score/cl_ends.h).
 * With no --pack, or one that is refused, the map counts as missing.
 * The size is the display's without --size.
 *
 * THE GPU OR NOTHING. When the window, OpenGL ES 3.0, a shader or the first frame fails, or the renderer is one that draws with the CPU
 * and --software was not given, it says why in one line and ends with 3. It never tries another way to draw: qnx-cluster then shows its
 * own road, since the count it watches does not move. A call that fails later ends it with 1, with the same effect.
 *
 * Each frame: the datagrams that wait (at most kDrainMax) through cl_qm's step, the layout qnx-cluster last wrote, the draw, the post.
 * After a post that succeeded the count goes up by one, but only while the scene data is fresh: a scene that shows a lost look leaves
 * the picture to qnx-cluster too. The car itself is not drawn here, because qnx-cluster draws it above.
 *
 * SIGTERM and SIGINT end it with 0, after one line of counts. 2 is a refused argument. No line holds an address or a time.
 */
#ifndef SDV_SCENE_APP_HPP
#define SDV_SCENE_APP_HPP

namespace sdv::scene {

constexpr int kExitNoGpu = 3;

/* The window: open makes it, of the display's size where width is 0, with a context of OpenGL ES 3.0 current and its framebuffer bound,
 * and gives the size; post shows the frame and waits for the display's pace. Both say why they failed in *why. */
class Window {
public:
	virtual ~Window() = default;
	virtual bool open(int *width, int *height, const char **why) noexcept = 0;
	virtual bool post(const char **why) noexcept = 0;
};

int scene_main(int argc, char **argv, Window *window) noexcept;

}  // namespace sdv::scene

#endif  // SDV_SCENE_APP_HPP
