// fz_render.cpp -- the renderer v1 (cl_render.h) on any state and any canvas size, by what its interface promises: every
// visible pixel is written, whole, and no padding; a value nobody sent, one outside its range and a byte that is no 0 or 1 are
// drawn as the state they stand for; what is refused is refused and writes nothing.
//
// The input is the width, the height and the padding, the time and the state's bytes.
extern "C" {
#include "cl_render.h"
}
#include <vector>

#include "fz.hpp"

namespace {

constexpr std::uint32_t FILL = 0x01020304u;

std::int32_t held(std::int32_t v, std::int32_t lo, std::int32_t hi) { return v < lo ? lo : v > hi ? hi : v; }

// The state in the form cl_state.h gives it that must look the same.
cl_state plain(const cl_state& s) {
    cl_state p;
    std::memset(&p, 0, sizeof p);
    if (s.mode != CL_MODE_LIVE) return p;
    p.mode = CL_MODE_LIVE;
    for (int i = 0; i < CL_SLOT_COUNT; ++i) {
        p.present[i] = s.present[i] != 0;
        p.fresh[i] = s.fresh[i] != 0;
    }
    if (p.present[CL_SLOT_HAZARD]) p.hazard = s.hazard != 0;
    if (p.fresh[CL_SLOT_V]) {
        p.speed_kmh10 = held(s.speed_kmh10, 0, CL_SPEED_KMH10_MAX);
        p.needle_kmh10 = held(s.needle_kmh10, 0, CL_SPEED_KMH10_MAX);
    }
    if (p.fresh[CL_SLOT_CTL_V]) p.ctl_kmh10 = held(s.ctl_kmh10, 0, CL_CTL_KMH10_MAX);
    if (p.fresh[CL_SLOT_AX]) p.ax_cms2 = held(s.ax_cms2, -CL_AX_CMS2_ABS_MAX, CL_AX_CMS2_ABS_MAX);
    if (p.fresh[CL_SLOT_STEER]) p.steer_d10 = held(s.steer_d10, -CL_STEER_D10_ABS_MAX, CL_STEER_D10_ABS_MAX);
    if (p.fresh[CL_SLOT_GEAR]) p.gear = static_cast<std::int8_t>((s.gear > 0) - (s.gear < 0));       // the letter alone is drawn
    return p;
}

}  // namespace

extern "C" int LLVMFuzzerTestOneInput(const std::uint8_t* data, std::size_t size) {
    Bytes in(data, size);
    const unsigned how = in.num<std::uint8_t>();
    const int w = CL_DESIGN_W + in.num<std::uint16_t>() % 500, h = CL_DESIGN_H + in.num<std::uint16_t>() % 300, stride = w + how % 9;
    const std::uint64_t t = in.num<std::uint64_t>();
    cl_state s;
    std::memset(&s, 0, sizeof s);
    const std::string raw = in.part(sizeof s);
    std::memcpy(static_cast<void*>(&s), raw.data(), raw.size());
    if (how & 128) s.mode = CL_MODE_LIVE;
    const std::size_t n = static_cast<std::size_t>(stride) * static_cast<std::size_t>(h);
    std::vector<std::uint32_t> a(n, FILL), b(n, ~FILL);
    cl_canvas c{a.data(), w, h, stride};
    if (how % 16 == 15) {
        const int by = in.num<std::uint8_t>() + 1;
        switch (how / 16) {
        case 0: c.width = CL_DESIGN_W - by; break;
        case 1: c.height = CL_DESIGN_H - by; break;
        case 2: c.stride = w - by; break;
        case 3: c.pixels = nullptr; break;
        case 4: c.width = c.stride = CL_CANVAS_MAX + by; break;
        case 5: c.height = CL_CANVAS_MAX + by; break;
        default: c.width = -c.width; break;
        }
        FZ_CHECK(cl_render(&c, &s, t) == -1 && cl_render(&c, nullptr, t) == -1 && a == std::vector<std::uint32_t>(n, FILL));
        return 0;
    }
    const cl_canvas d{b.data(), w, h, stride};
    const cl_state p = plain(s);
    FZ_CHECK(cl_render(&c, &s, t) == 0 && cl_render(&d, &p, t) == 0);
    for (std::size_t i = 0; i < n; ++i) {
        const bool seen = i % static_cast<std::size_t>(stride) < static_cast<std::size_t>(w);
        FZ_CHECK(seen ? a[i] >> 24 == 0xFF && a[i] == b[i] : a[i] == FILL && b[i] == ~FILL);
    }
    return 0;
}
