/* scene_car.cpp -- see scene_car.hpp. */
#include "scene_car.hpp"

#include <cstring>
#include <new>

#include "../cl_car_ego.h"

namespace sdv::scene {

static_assert(kCarPictures == CL_CAR_PICTURES, "one picture a layout");

namespace {

/* n bytes out of the header's run-length code in [i, end); false when it is not exactly n. */
bool unpack(uint8_t *out, size_t n, uint32_t i, uint32_t end) noexcept
{
	size_t k = 0;

	while (i < end) {
		const unsigned c = cl_car_data[i++];
		const size_t run = c < 128 ? c + 1u : c - 125u, take = c < 128 ? run : 1u;

		if (k + run > n || i + take > end)
			return false;
		if (c < 128)
			std::memcpy(out + k, cl_car_data + i, run);
		else
			std::memset(out + k, cl_car_data[i], run);
		i += static_cast<uint32_t>(take);
		k += run;
	}
	return k == n;
}

}  // namespace

bool car_picture(int k, CarPicture *out) noexcept
{
	const cl_car_picture &p = cl_car_pictures[k];
	const size_t half = static_cast<size_t>(p.w), rows = static_cast<size_t>(p.h), n = half * rows;
	const std::unique_ptr<uint8_t[]> plane(new (std::nothrow) uint8_t[2 * n]);

	out->w = 2 * p.w, out->h = p.h, out->y0 = p.y0;
	out->rgba = std::unique_ptr<uint8_t[]>(new (std::nothrow) uint8_t[8 * n]);
	if (!plane || !out->rgba || !unpack(plane.get(), n, p.colour, p.alpha) || !unpack(plane.get() + n, n, p.alpha, p.end))
		return false;
	for (size_t i = 0; i < n; i++) {
		const uint32_t c = cl_car_pal[plane[i]], a = plane[n + i];
		const size_t row = i / half * 2 * half, x = i % half;
		uint8_t *left = &out->rgba[4 * (row + x)], *right = &out->rgba[4 * (row + 2 * half - 1 - x)];

		for (int s = 0; s < 3; s++)
			left[s] = static_cast<uint8_t>(((c >> (16 - 8 * s) & 0xFF) * a + 127) / 255);
		left[3] = static_cast<uint8_t>(a);
		std::memcpy(right, left, 4);
	}
	return true;
}

}  // namespace sdv::scene
