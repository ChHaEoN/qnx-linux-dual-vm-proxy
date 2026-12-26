/*
 * scene_mesh.hpp -- the scene's solid shapes, with no GL in them: the car, truck, bus, the two-wheelers with their riders, a person,
 * the plain block and the traffic light, each built once from numbers here (sdv/cluster/scene). Nothing is loaded from a file.
 *
 * Metres: x ahead, y left, z up; the origin on the ground under the middle of the box, as QCQ1's objects are placed. Each shape is
 * built at its nominal size and scaled to the object's (scene.cpp).
 */
#ifndef SDV_SCENE_MESH_HPP
#define SDV_SCENE_MESH_HPP

#include <cstdint>
#include <memory>

namespace sdv::scene {

struct MeshVertex {
	float x, y, z;
	int8_t nx, ny, nz, pad;
	uint8_t r, g, b, a;
	uint8_t paint;	/* 255: the instance's colour in place of (r, g, b) */
	uint8_t gloss;
	uint8_t emit;	/* light of its own, not shaded */
	uint8_t lamp;	/* a traffic light's lamp: 1 red, 2 amber, 3 green; 0 anything else */
};

enum MeshId { kMeshCar, kMeshTruck, kMeshBus, kMeshMotorbike, kMeshBicycle, kMeshPerson, kMeshBlock, kMeshLight, kMeshes };

struct MeshPart {
	uint32_t first = 0, count = 0;	/* indices */
	float length = 1, width = 1, height = 1;	/* the nominal size */
};

constexpr uint32_t kMeshVertsMax = 24000;
constexpr uint32_t kMeshIndexMax = 90000;

struct MeshSet {
	std::unique_ptr<MeshVertex[]> v;
	std::unique_ptr<uint16_t[]> index;
	uint32_t n_v = 0, n_index = 0;
	bool full = false;	/* a shape did not fit: a mistake in the numbers, which create refuses */
	MeshPart part[kMeshes];
};

bool build_meshes(MeshSet *out) noexcept;

}  // namespace sdv::scene

#endif  // SDV_SCENE_MESH_HPP
