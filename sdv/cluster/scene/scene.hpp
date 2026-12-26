/*
 * scene.hpp -- the cluster's street scene: QCQ1's view, a map pack and the layout in, pixels out (sdv/cluster/scene).
 *
 * A drawing core with no window system in it: OpenGL ES 3.0 on the context that is current, into the framebuffer that is
 * bound, which needs a depth buffer (16 bits or more; 4 samples a pixel give the edges their smoothness). It reads a cl_qm_ctx
 * (cl_qm.h: every freshness rule is the step's) and a cl_map (cl_map.h) and nothing else: no clock, socket, file, thread or
 * environment. README.md has the look, the states and the counts.
 *
 *   Scene::create  compiles the shaders and builds the meshes, the glyph atlas and every buffer at its fixed size.
 *   set_map        builds the pack's road, lines and buildings, once. It allocates and takes its time: at start, not in a frame.
 *   draw           one frame. It allocates nothing (no new, no malloc) and writes within the buffers made at create.
 *
 * Every function is noexcept and no exception leaves it: the core compiles with -fno-exceptions. All calls are made on the
 * context's thread. The destructor deletes the GL objects, so the context is still current then.
 */
#ifndef SDV_SCENE_HPP
#define SDV_SCENE_HPP

#include <cstdint>
#include <memory>

extern "C" {
#include "../cl_map.h"
#include "../cl_qm.h"
}

namespace sdv::scene {

/* The design box: the scene is laid out in it and scaled to the target, centred, with black bars where the shape differs. */
constexpr int kDesignW = 1920;
constexpr int kDesignH = 1080;
constexpr int kTargetMax = 4096;

/* What the frame shows, from the QM data's state alone. */
enum class Look : uint8_t {
	Live,		/* the pose is fresh and every part is there */
	Partial,	/* the pose is fresh; the map, the objects or a route's path is not: notice says which */
	NoPose,		/* datagrams arrive and carry no usable pose */
	Stale,		/* datagrams came and stopped */
	Absent		/* none came yet */
};

/* Report::missing, the parts a Partial frame names. */
constexpr unsigned kMissingMap = 1u;
constexpr unsigned kMissingObjects = 2u;
constexpr unsigned kMissingPath = 4u;

/* The kinds a frame counts and Options::hide leaves out. */
enum Kind {
	kRoad,		/* the road's surface */
	kLanes,		/* the pack's lines */
	kPath,
	kCars,
	kTrucks,	/* trucks and buses */
	kTwoWheelers,
	kPeople,	/* riders and people on foot */
	kOthers,	/* class 0: a plain block of the sent size */
	kBuildings,
	kLights,
	kEgo,
	kBrackets,	/* the autopilot layout's corners round each object */
	kCard,		/* the navigation card or line */
	kLimit,		/* the speed-limit sign */
	kNotice,	/* the lost look's chip, or a partial frame's */
	kCredit,	/* the pack's credit, with the simulated and cut marks */
	kStubs,		/* the lost look's short lane marks: drawn by design, from no data */
	kKinds
};
const char *kind_name(int kind) noexcept;

struct Layout {
	int anim_q = 0;	/* 0 the manual layout, 1000 the autopilot one, between them the way from one to the other */
};

/*
 * Traffic lights and people on foot. QCQ1 carries neither today (QM-FEED.md), so a caller that draws the feed passes none.
 * The places are in the car frame at the datagram's pose, as the objects' are. Dropped with the pose, like everything else.
 */
constexpr int kLightsMax = 8;
constexpr int kPeopleMax = 16;
enum class Lamp : uint8_t { Dark, Red, RedAmber, Amber, Green };
struct LightIn {
	float x_m = 0, y_m = 0;
	float heading_deg = 0;	/* the way its lamps face; 180 faces the car */
	Lamp lamp = Lamp::Dark;
};
struct PersonIn {
	float x_m = 0, y_m = 0;
	float heading_deg = 0;
	float height_m = 1.75f;
};
struct Extras {
	int n_lights = 0, n_people = 0;
	LightIn light[kLightsMax];
	PersonIn person[kPeopleMax];
};

struct Options {
	uint32_t hide = 0;	/* bit i leaves kind i out: for the tests, which compare frames */
	bool measure = true;	/* fill the report's boxes of the pack's parts (a walk over the pack: not for every frame) */
};

/* Counts and the smallest box round everything of a kind that is inside the target, in design pixels; x1 <= x0: none. */
struct KindReport {
	int count = 0;
	float x0 = 0, y0 = 0, x1 = 0, y1 = 0;
};

struct Report {
	Look look = Look::Absent;
	unsigned missing = 0;
	KindReport kind[kKinds];
	int draw_calls = 0;
	int triangles = 0;	/* handed to GL, before clipping */
	int ui_dropped = 0;	/* shapes that did not fit the fixed buffers: 0 by the sizes chosen */
	int map_ranges = 0;
};

/* set_map's results. */
enum class MapResult : uint8_t { Ok, NoMemory, TooBig, GlError };

class Scene {
public:
	/* A scene on the current context, or null: no memory, or a shader or buffer GL refused (why, when given, gets the text). */
	static std::unique_ptr<Scene> create(char *why = nullptr, int why_len = 0) noexcept;
	~Scene();
	Scene(const Scene &) = delete;
	Scene &operator=(const Scene &) = delete;

	/*
	 * Build the pack's geometry; null takes the map away. The caller keeps the pack's bytes while it is set, and tells the step
	 * the same id (cl_qm_set_pack). Not Ok leaves the scene with no map. TooBig: the pack's lists ask for more than the fixed
	 * bounds of scene_geom.hpp, which only a pack whose lists share points can do.
	 */
	MapResult set_map(const cl_map *map) noexcept;

	/*
	 * One frame of qm's view into the bound framebuffer of width x height pixels, 16..kTargetMax each. The caller has brought qm
	 * to the frame's time (cl_qm_step, cl_qm_tick). Returns false, with nothing drawn, for a size outside the bounds.
	 */
	bool draw(const cl_qm_ctx &qm, const Layout &layout, const Extras *extras, int width, int height, const Options &opt,
		  Report *report) noexcept;

private:
	struct Impl;
	explicit Scene(std::unique_ptr<Impl> impl) noexcept;
	std::unique_ptr<Impl> impl_;
};

}  // namespace sdv::scene

#endif  // SDV_SCENE_HPP
