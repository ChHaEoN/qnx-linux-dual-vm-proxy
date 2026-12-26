/*
 * scene_geom.hpp -- a map pack's drawing data, with no GL in it: the road's surface as a distance field, the lines as ribbons,
 * the buildings as walls and roofs, each sorted into square tiles so that a frame draws the near ones only (sdv/cluster/scene).
 *
 * Built once for a pack cl_map_open accepted. Units are metres from the pack's own origin (ox, oy: its least x and y), as floats;
 * the origin and the car's pose stay integers in centimetres, so that no place loses its last centimetres far from 0.
 */
#ifndef SDV_SCENE_GEOM_HPP
#define SDV_SCENE_GEOM_HPP

#include <cstddef>
#include <cstdint>
#include <memory>

extern "C" {
#include "../cl_map.h"
}

namespace sdv::scene {

/* The fixed bounds. A list's points are counted once a list, so a pack whose lists share points can pass 65 528, the most a file holds. */
constexpr uint32_t kGeomPointsMax = 65536;	/* of all lines, of all buildings, and of all lanes */
constexpr uint32_t kRoofPointsMax = 256;	/* a footprint with more gets walls and no roof */
constexpr int kTilesMax = 32;			/* a side */
constexpr int kFieldMax = 2048;			/* the distance field, a side */
constexpr int kFieldMin = 4;
constexpr float kTileM = 64.0f;			/* a tile's side, larger for a pack over kTilesMax of them */
constexpr float kFieldTexelM = 0.35f;		/* a texel, larger for a pack over kFieldMax of them */
constexpr float kFieldRangeM = 8.0f;		/* the field's values run from -8 m (outside) to +8 m */
constexpr float kRoadHalfM = 1.9f;		/* a lane's half width: the pack gives none */
constexpr float kRoadCloseM = 3.0f;		/* gaps between lanes narrower than twice this are road too */
constexpr double kFieldWorkMax = 4.0e8;		/* texel visits of the field's build */

struct LineVertex {
	float x, y;
	float nx, ny;	/* across the line, longer at a bend's corner */
	float s;	/* metres along the line */
	float kind;	/* CL_MAP_KIND_*, negative on the right side */
};

struct BuildingVertex {
	float x, y, z;
	float nx, ny;	/* both 0 on a roof */
	float height;
	float from, to;	/* metres along the wall to the corners either side */
};

struct Tile {
	uint32_t first, count;	/* indices */
	float x0, y0, x1, y1;	/* round everything in it */
};

struct Layer {
	std::unique_ptr<uint32_t[]> index;
	uint32_t n_index = 0;
	std::unique_ptr<Tile[]> tile;
	int n_tile = 0;
};

struct Geometry {
	int32_t ox_cm = 0, oy_cm = 0;
	std::unique_ptr<LineVertex[]> line_v;
	uint32_t n_line_v = 0;
	Layer lines;
	std::unique_ptr<BuildingVertex[]> building_v;
	uint32_t n_building_v = 0;
	Layer buildings;
	std::unique_ptr<uint8_t[]> field;	/* 128 + 16 a metre, positive on the road, field_w x field_h */
	int field_w = 0, field_h = 0;
	float field_x = 0, field_y = 0;		/* its first texel's corner */
	float texel_m = kFieldTexelM;
};

enum class GeomResult : uint8_t { Ok, NoMemory, TooBig };
GeomResult build_geometry(const cl_map &map, Geometry *out) noexcept;

/* The height a building is drawn at: the pack's, or, where the pack has none, one from its footprint's size. */
float building_height(uint16_t height_dm, double area_m2) noexcept;
/* Twice the signed area is positive for a footprint that runs counter-clockwise. */
double footprint_area(const cl_map &map, const cl_map_building &b) noexcept;

}  // namespace sdv::scene

#endif  // SDV_SCENE_GEOM_HPP
