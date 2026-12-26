/*
 * scene_app.cpp -- qnx-cluster-scene without its window (scene_app.hpp).
 */
#include "scene_app.hpp"

#include <GLES3/gl3.h>

#include <arpa/inet.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>

#include <cerrno>
#include <csignal>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <initializer_list>
#include <memory>
#include <new>

#include "scene.hpp"

extern "C" {
#include "../../score/cl_ends.h"
#include "../cl_layer.h"
}

namespace sdv::scene {

namespace {

constexpr int kDrainMax = 64;	/* datagrams a frame */
constexpr uint64_t kTellMs = 60000;

volatile std::sig_atomic_t g_stop;

void on_signal(int) { g_stop = 1; }

int say(int status, const char *what, const char *more = "") noexcept
{
	std::fprintf(stderr, "qnx-cluster-scene: %s%s%s\n", what, more[0] != 0 ? ": " : "", more);
	return status;
}

struct Args {
	const char *pack = nullptr, *ends = nullptr;
	in_addr_t bind = 0, peer = 0;	/* network order; 0: not given */
	int width = 0, height = 0;
	bool software = false;
};

/* An IPv4 literal in loopback or RFC 1918, as feed.py takes them; 0 for anything else. */
in_addr_t address(const char *s) noexcept
{
	in_addr a = {};

	if (inet_pton(AF_INET, s, &a) != 1)
		return 0;
	const uint32_t h = ntohl(a.s_addr);
	return h >> 24 == 127 || h >> 24 == 10 || h >> 20 == 0xAC1 || h >> 16 == 0xC0A8 ? a.s_addr : 0;
}

constexpr char kUsage[] = "usage: qnx-cluster-scene --bind ADDR [--peer ADDR] | --ends FILE  [--pack FILE] [--size WxH] [--software]";

/* Nullptr and *a filled, or why not. */
const char *parse(int argc, char **argv, Args *a) noexcept
{
	for (int i = 1; i < argc; i++) {
		const char *name = argv[i];

		if (std::strcmp(name, "--software") == 0) {
			a->software = true;
			continue;
		}
		if (++i >= argc)
			return kUsage;
		if (std::strcmp(name, "--pack") == 0) {
			a->pack = argv[i];
		} else if (std::strcmp(name, "--ends") == 0) {
			a->ends = argv[i];
		} else if (std::strcmp(name, "--bind") == 0) {
			if ((a->bind = address(argv[i])) == 0)
				return kUsage;
		} else if (std::strcmp(name, "--peer") == 0) {
			if ((a->peer = address(argv[i])) == 0)
				return kUsage;
		} else if (std::strcmp(name, "--size") == 0) {
			char end = 0;

			if (std::sscanf(argv[i], "%4dx%4d%c", &a->width, &a->height, &end) != 2 || a->width < 320 || a->height < 180
			    || a->width > kTargetMax || a->height > kTargetMax)
				return kUsage;
		} else {
			return kUsage;
		}
	}
	if (a->ends != nullptr) {
		cl_ends ends;

		if (a->bind != 0 || a->peer != 0)
			return kUsage;
		if (cl_ends_read(a->ends, &ends) != 0 || (a->bind = address(ends.host)) == 0 || (a->peer = address(ends.peer)) == 0)
			return "--ends: " CL_ENDS_REFUSED;
	}
	return a->bind != 0 ? nullptr : kUsage;
}

int open_socket(in_addr_t bind_to) noexcept
{
	sockaddr_in at = {};
	const int fd = socket(AF_INET, SOCK_DGRAM, 0);

	at.sin_family = AF_INET;
	at.sin_addr.s_addr = bind_to;
	at.sin_port = htons(CL_QM_PORT);
	if (fd >= 0 && fcntl(fd, F_SETFL, O_NONBLOCK) == 0 && bind(fd, reinterpret_cast<sockaddr *>(&at), sizeof at) == 0)
		return fd;
	if (fd >= 0)
		close(fd);
	return -1;
}

/* The pack's bytes, whole and checked by cl_map_open, or null. */
std::unique_ptr<unsigned char[]> read_pack(const char *path, cl_map *map) noexcept
{
	std::unique_ptr<unsigned char[]> bytes(new (std::nothrow) unsigned char[CL_MAP_MAX_BYTES + 1]);
	FILE *f = bytes ? std::fopen(path, "rb") : nullptr;

	if (f == nullptr)
		return nullptr;
	const size_t n = std::fread(bytes.get(), 1, CL_MAP_MAX_BYTES + 1, f);
	std::fclose(f);
	if (cl_map_open(bytes.get(), n, map) != CL_MAP_OK)
		return nullptr;
	return bytes;
}

bool now_ms(uint64_t *ms) noexcept
{
	timespec t;

	if (clock_gettime(CLOCK_MONOTONIC, &t) != 0)
		return false;
	*ms = static_cast<uint64_t>(t.tv_sec) * 1000 + static_cast<uint64_t>(t.tv_nsec) / 1000000;
	return true;
}

/* Does this renderer draw with the CPU? By the names Mesa gives its own. */
bool software(const char *name) noexcept
{
	for (const char *s : {"llvmpipe", "softpipe", "swrast", "SWR", "Software"})
		if (std::strstr(name, s) != nullptr)
			return true;
	return false;
}

struct Feed {
	cl_qm_ctx qm;
	unsigned long long foreign = 0;
	int fd = -1;
	in_addr_t peer = 0;
	uint64_t told = 0, told_ms = 0;		/* the second sender's datagrams when it was last said, and when that was */

	/* A second sender beside the one that is followed, said when it is seen and at most once a minute: the line the fault record knows
	 * (sdv/cpp/faultlog/lines.cpp). */
	void tell(uint64_t now) noexcept
	{
		if (qm.others == told || (told != 0 && now - told_ms < kTellMs))
			return;
		told = qm.others, told_ms = now;
		std::printf("qnx-cluster-scene: a datagram of another sender is refused\n");
		std::fflush(stdout);
	}

	/* The datagrams that wait, at most kDrainMax. False when the socket failed. */
	bool take(uint64_t start) noexcept
	{
		unsigned char buf[CL_QM_MAX_BYTES + 1];		/* one byte more than any: a longer one is refused by its length */

		for (int i = 0; i < kDrainMax; i++) {
			sockaddr_in from = {};
			socklen_t len = sizeof from;
			uint64_t now;
			const ssize_t n = recvfrom(fd, buf, sizeof buf, 0, reinterpret_cast<sockaddr *>(&from), &len);

			if (n < 0)
				return errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR;
			if (peer != 0 && (len < sizeof from || from.sin_family != AF_INET || from.sin_addr.s_addr != peer)) {
				foreign++;
				continue;
			}
			if (!now_ms(&now))
				return false;
			const uint64_t sender = (static_cast<uint64_t>(ntohl(from.sin_addr.s_addr)) << 16) | ntohs(from.sin_port);
			(void)cl_qm_step_live(&qm, now - start, sender, buf, static_cast<size_t>(n));
		}
		return true;
	}
};

int run(Scene *scene, Feed *feed, Window *window, int width, int height) noexcept
{
	const char *why = "";
	int beat_fd = -1, speed_fd = -1, layout_fd = -1;
	volatile uint32_t *beat = cl_layer_make(CL_LAYER_BEAT_NAME, &beat_fd);
	volatile uint32_t *speed = cl_layer_make(CL_LAYER_SPEED_NAME, &speed_fd);
	const volatile uint32_t *layout = nullptr;
	Layout shown;
	Options opt;
	uint64_t start, now;
	int was = -1;

	if (beat == nullptr || speed == nullptr || !now_ms(&start))
		return say(1, "the shared words or the clock cannot be had");
	opt.hide = 1u << kEgo;
	opt.measure = false;
	for (bool first = true; g_stop == 0; first = false) {
		Report rep;

		if (!feed->take(start) || !now_ms(&now))
			return say(1, "the socket or the clock failed");
		cl_qm_tick(&feed->qm, now - start);
		feed->tell(now - start);
		if (layout == nullptr)
			layout = cl_layer_find(CL_LAYER_LAYOUT_NAME, &layout_fd);
		if (layout != nullptr && cl_layer_there(layout_fd))
			(void)cl_layer_anim(cl_layer_load(layout), &shown.anim_q);
		const bool drawn = scene->draw(feed->qm, shown, nullptr, width, height, opt, &rep);
		if (!drawn || glGetError() != GL_NO_ERROR)
			return say(first ? kExitNoGpu : 1, "a frame cannot be drawn");
		if (!window->post(&why))
			return g_stop != 0 ? 0 : say(first ? kExitNoGpu : 1, "a frame cannot be posted", why);
		speed = cl_layer_held(CL_LAYER_SPEED_NAME, speed, &speed_fd);	/* another process may have cut them */
		beat = cl_layer_held(CL_LAYER_BEAT_NAME, beat, &beat_fd);
		if (beat == nullptr || speed == nullptr)
			return say(1, "the shared words cannot be had");
		cl_layer_store(speed, feed->qm.qm_fresh != 0 ? cl_layer_speed(feed->qm.view.car_cms) : 0u);
		if (feed->qm.qm_fresh != 0)
			cl_layer_store(beat, cl_layer_load(beat) + 1);
		if (static_cast<int>(rep.look) != was) {
			static const char *const look[] = {"live", "partial", "no position", "stale", "absent"};

			was = static_cast<int>(rep.look);
			std::printf("qnx-cluster-scene: shows %s\n", look[was]);
			std::fflush(stdout);
		}
	}
	return 0;
}

}  // namespace

int scene_main(int argc, char **argv, Window *window) noexcept
{
	Args a;
	Feed feed;
	cl_map map;
	char text[640];
	const char *why = "";
	struct sigaction act = {};

	const char *refused = parse(argc, argv, &a);
	if (refused != nullptr)
		return say(2, refused);
	act.sa_handler = on_signal;	/* no SA_RESTART: a call that waits comes back */
	sigaction(SIGTERM, &act, nullptr);
	sigaction(SIGINT, &act, nullptr);
	if ((feed.fd = open_socket(a.bind)) < 0)
		return say(1, "the feed's socket cannot be opened");
	feed.peer = a.peer;
	cl_qm_init(&feed.qm);

	if (!window->open(&a.width, &a.height, &why))
		return say(kExitNoGpu, "no window with OpenGL ES 3.0", why);
	const char *name = reinterpret_cast<const char *>(glGetString(GL_RENDERER));
	std::printf("qnx-cluster-scene: renderer %s\n", name != nullptr ? name : "(no name)");
	std::fflush(stdout);
	if (!a.software && (name == nullptr || software(name)))
		return say(kExitNoGpu, "this renderer draws with the CPU");
	std::unique_ptr<Scene> scene = Scene::create(text, sizeof text);
	if (!scene)
		return say(kExitNoGpu, "the scene cannot be made", text);

	std::unique_ptr<unsigned char[]> pack = a.pack != nullptr ? read_pack(a.pack, &map) : nullptr;
	if (pack && scene->set_map(&map) == MapResult::Ok)
		cl_qm_set_pack(&feed.qm, map.map_id);
	else if (a.pack != nullptr)
		(void)say(0, "the map pack is refused: running without a map");

	const int rc = run(scene.get(), &feed, window, a.width, a.height);
	unsigned long long dropped = 0;
	for (const auto d : feed.qm.drops)
		dropped += d;
	std::printf("qnx-cluster-scene: accepted %llu dropped %llu another-sender %llu foreign %llu\n", static_cast<unsigned long long>(feed.qm.accepted),
		    dropped, static_cast<unsigned long long>(feed.qm.others), feed.foreign);
	std::fflush(stdout);
	close(feed.fd);
	return rc;
}

}  // namespace sdv::scene
