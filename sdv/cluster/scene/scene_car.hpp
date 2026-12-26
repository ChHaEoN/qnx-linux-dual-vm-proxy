/*
 * scene_car.hpp -- the car itself, as the CPU renderer draws it: its two pictures in ../cl_car_ego.h, whole and ready for a
 * texture (sdv/cluster/scene). No GL in it, and no picture of its own.
 */
#ifndef SDV_SCENE_CAR_HPP
#define SDV_SCENE_CAR_HPP

#include <cstdint>
#include <memory>

namespace sdv::scene {

constexpr int kCarPictures = 2;		/* 0 the manual layout's camera, 1 the autopilot's */

struct CarPicture {
	int w = 0, h = 0, y0 = 0;	/* pixels, both halves; its top below the camera's horizon */
	std::unique_ptr<uint8_t[]> rgba;	/* w * h, the colour multiplied by the opacity, the top row first */
};

/* Picture k; false without memory or when its data does not unpack to its size. */
bool car_picture(int k, CarPicture *out) noexcept;

}  // namespace sdv::scene

#endif  // SDV_SCENE_CAR_HPP
