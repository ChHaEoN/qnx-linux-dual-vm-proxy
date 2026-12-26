// fz_look.cpp -- the renderer v2 (cl_r2.h) by what its interface promises, whatever the look is: no colour and no picture is
// written down here.
//
// The input is a u8 of which promise, the time, the layout and the level, then a view and what changes it:
//   0  a run of frames on one canvas is, frame by frame, what a whole draw of the same view gives;
//   1  a value whose bit is clear in `valid` changes no pixel;
//   2  the scene's data and the level change nothing outside the scene's area, nor on the cards over it;
//   3  opened over another layer, the picture outside that area is the closed one over a road without lines, and inside it each
//      pixel is whole or 0; closed when dark. That road differs from the other in the lines' own places and nowhere else;
//   4  a larger renderer with the colours swapped gives the same picture, and writes no padding;
//   5  what is refused is refused and writes nothing.
#include <cmath>
#include <utility>
#include <vector>

#include "fz_view.hpp"

extern "C" {
#include "cl_r2_layout.h"
}

namespace {

constexpr int W = CL_R2_W, H = CL_R2_H;
using Pixels = std::vector<std::uint32_t>;

Pixels& plane(int i) {
    static Pixels p[3];
    if (p[i].empty()) p[i].resize(static_cast<std::size_t>(W) * H);
    return p[i];
}

cl_canvas canvas(int i) { return cl_canvas{plane(i).data(), W, H, W}; }

bool dark(const cl_view& v) { return v.source == CL_V_SRC_NO_DATA || v.source == CL_V_SRC_BOOT; }

bool inside(const cl_r2_rect& r, int x, int y) { return x >= r.x0 && x < r.x1 && y >= r.y0 && y < r.y1; }

// Every number of the view whose bit is clear, from the input.
void change_unknown(cl_view& v, Bytes& in) {
    std::int32_t* const at[] = {&v.speed_kmh10, &v.set_kmh10, nullptr, &v.ax_cms2, &v.ay_cms2, &v.steer_d10, nullptr,
                                &v.odo_km, &v.trip_hm, &v.range_km, &v.temp_c, &v.clock_min, &v.takeover_s};
    for (unsigned i = 0; i < sizeof at / sizeof at[0]; ++i)
        if (at[i] != nullptr && !(v.valid >> i & 1u)) *at[i] = in.num<std::int32_t>();
    if (!(v.valid & CL_VF_SPEED)) v.needle_kmh10 = in.num<std::int32_t>();
    if (!(v.valid & CL_VF_GEAR)) v.gear = in.num<std::int8_t>();
    if (!(v.valid & CL_VF_HAZARD)) v.hazard = in.num<std::uint8_t>() & 1;
}

// The road's lines, by the camera and the road's measures alone: the pixels the open picture's static layers may change.
bool on_a_line(const r2_cam& c, int x, int y) {
    constexpr double ROUNDED = W * 2 / 256.0 / 2 + 1;       // mm: the renderer's position is in 1/256 mm a half pixel, cut off
    const double n2 = 2.0 * (y - c.hor) + 1, q = 16384.0;
    if (y < c.hor || 2.0 * c.h * c.f * q / (n2 * c.ct) * q / c.ct - c.d - static_cast<double>(c.h) * c.st / c.ct > LANE_CUT1_MM + 1)
        return false;
    const double pixel = 2.0 * c.h * q / (n2 * c.ct), at = std::fabs(pixel * (x + 0.5 - c.cx));
    return std::fabs(at - (ROAD_HALF_MM - 250)) < 110 + ROUNDED || std::fabs(at - LANE_MM / 2.0) < 100 + ROUNDED;
}

// Opened, only the lines are gone from the road: each other pixel of the two static layers is the closed picture's.
void only_the_lines_go(const cl_r2* r2) {
    for (const int a : {R2_STAT_MANUAL, R2_STAT_AUTO}) {
        const r2_cam c = r2_cam_at(a == R2_STAT_AUTO ? CL_R2_ANIM_ONE : 0);
        std::size_t gone = 0;
        for (int y = 0; y < H; ++y)
            for (int x = 0; x < W; ++x) {
                const std::size_t i = static_cast<std::size_t>(y) * W + static_cast<std::size_t>(x);
                if (r2->stat[a][i] == r2->stat[R2_STAT_OPEN + a][i]) continue;
                FZ_CHECK(on_a_line(c, x, y));
                ++gone;
            }
        FZ_CHECK(gone > 1000);
    }
}

// The closed picture over the open one's road, until the next call.
void swap_roads(cl_r2* r2) {
    for (const int a : {R2_STAT_MANUAL, R2_STAT_AUTO}) std::swap(r2->stat[a], r2->stat[R2_STAT_OPEN + a]);
}

struct Shot {
    std::uint64_t t;
    int anim, level;
};

void whole(cl_r2* r2, int i, const cl_view& v, const Shot& s) {
    const cl_canvas c = canvas(i);
    FZ_CHECK(cl_r2_draw(r2, &c, &v, s.t, s.anim, s.level, 1, nullptr) >= 0);
    for (const std::uint32_t p : plane(i)) FZ_CHECK(p >> 24 == 0xFF);
}

void refusals(cl_r2* r2, Bytes& in, const cl_view& v, const Shot& s) {
    Pixels& px = plane(1);
    std::fill(px.begin(), px.end(), 0x01020304u);
    cl_canvas c = canvas(1);
    const cl_view* view = &v;
    int anim = s.anim, level = s.level;
    const int by = in.num<std::uint16_t>() + 1;
    switch (in.num<std::uint8_t>() % 7) {
    case 0: c.width -= by; break;
    case 1: c.height -= by; break;
    case 2: c.stride = W - by; break;
    case 3: c.pixels = nullptr; break;
    case 4: view = nullptr; break;
    case 5: level = by & 1 ? -by : CL_R2_LEVELS - 1 + by; break;
    default: anim = by & 1 ? -by : CL_R2_ANIM_ONE + by; break;
    }
    FZ_CHECK(cl_r2_draw(r2, &c, view, s.t, anim, level, by & 1, nullptr) == -1);
    FZ_CHECK(std::all_of(px.begin(), px.end(), [](std::uint32_t p) { return p == 0x01020304u; }));
}

void larger(cl_r2* r2, const cl_view& v, const Shot& s) {
    constexpr int DX = 24, DY = 10, PAD = 7, BW = W + DX, BH = H + DY, STRIDE = BW + PAD;
    static cl_r2* const big = cl_r2_create(BW, BH, 1);
    static Pixels px(static_cast<std::size_t>(STRIDE) * BH);
    FZ_CHECK(big != nullptr);
    std::fill(px.begin(), px.end(), 0x01020304u);
    const cl_canvas c{px.data(), BW, BH, STRIDE};
    whole(r2, 1, v, s);
    FZ_CHECK(cl_r2_draw(big, &c, &v, s.t, s.anim, s.level, 1, nullptr) >= 0);
    for (int y = 0; y < BH; ++y)
        for (int x = 0; x < STRIDE; ++x) {
            const std::uint32_t p = px[static_cast<std::size_t>(y) * STRIDE + static_cast<std::size_t>(x)];
            if (x >= BW) {
                FZ_CHECK(p == 0x01020304u);
                continue;
            }
            FZ_CHECK(p >> 24 == 0xFF);
            const int dx = x - DX / 2, dy = y - DY / 2;
            if (dx < 0 || dy < 0 || dx >= W || dy >= H) continue;
            const std::uint32_t q = plane(1)[static_cast<std::size_t>(dy) * W + static_cast<std::size_t>(dx)];
            FZ_CHECK(p == ((q & 0xFF00FF00u) | (q >> 16 & 255u) | (q & 255u) << 16));
        }
}

}  // namespace

extern "C" int LLVMFuzzerTestOneInput(const std::uint8_t* data, std::size_t size) {
    static cl_r2* const r2 = cl_r2_create(W, H, 0);
    static const bool once = [] {
        FZ_CHECK(r2 != nullptr && cl_r2_layered(r2) == 0);
        only_the_lines_go(r2);
        return true;
    }();
    (void)once;
    Bytes in(data, size);
    const unsigned how = in.num<std::uint8_t>();
    const unsigned a = in.num<std::uint16_t>();
    Shot s{in.num<std::uint64_t>(), a % 4 == 0 ? 0 : a % 4 == 1 ? CL_R2_ANIM_ONE : static_cast<int>(a % (CL_R2_ANIM_ONE + 1)),
           static_cast<int>(how >> 4) % CL_R2_LEVELS};
    const cl_view v = any_view(in);
    cl_view w = v;
    switch (how % 8) {
    case 0:
    case 6:
    case 7: {
        const cl_canvas run = canvas(0);                    // no other part writes on it: the renderer keeps what it holds
        for (int i = 0; i < 3; ++i) {
            const bool open = in.num<std::uint8_t>() & 1;
            cl_r2_rects dirty;
            cl_r2_open(r2, open);
            FZ_CHECK(cl_r2_frame(r2, &run, &w, s.t, s.anim, s.level, &dirty) >= 0 && dirty.n >= 1 && dirty.n <= CL_R2_RECTS_MAX);
            const cl_canvas c = canvas(1);
            FZ_CHECK(cl_r2_draw(r2, &c, &w, s.t, s.anim, s.level, 1, nullptr) >= 0);
            FZ_CHECK(plane(0) == plane(1));
            cl_r2_open(r2, 0);
            if (in.left() == 0) break;
            const unsigned kept = in.num<std::uint8_t>();
            s.t += in.num<std::uint16_t>();
            const std::uint8_t source = w.source;
            w = any_view(in);
            if (kept & 1) w.source = source;
        }
        break;
    }
    case 1:
        change_unknown(w, in);
        whole(r2, 1, v, s);
        whole(r2, 2, w, s);
        FZ_CHECK(plane(1) == plane(2));
        break;
    case 2: {
        Shot other = s;
        other.level = in.num<std::uint8_t>() % CL_R2_LEVELS;
        w.qm = in.num<std::uint8_t>() & 1;
        w.q = any_view(in).q;
        cl_r2_rect area, card[3];
        cl_r2_qm_area(s.anim, &area);
        cl_r2_card_rects(&v, s.anim, card);
        whole(r2, 1, v, s);
        whole(r2, 2, w, other);
        for (int y = 0; y < H; ++y)
            for (int x = 0; x < W; ++x)
                if (dark(v) || !inside(area, x, y) || inside(card[0], x, y) || inside(card[1], x, y) || inside(card[2], x, y))
                    FZ_CHECK(plane(1)[static_cast<std::size_t>(y) * W + static_cast<std::size_t>(x)] ==
                             plane(2)[static_cast<std::size_t>(y) * W + static_cast<std::size_t>(x)]);
        break;
    }
    case 3: {
        cl_r2_rect area;
        cl_r2_qm_area(s.anim, &area);
        swap_roads(r2);
        whole(r2, 1, v, s);
        swap_roads(r2);
        cl_r2_open(r2, 1);
        const cl_canvas c = canvas(2);
        FZ_CHECK(cl_r2_draw(r2, &c, &v, s.t, s.anim, s.level, 1, nullptr) >= 0);
        cl_r2_open(r2, 0);
        for (int y = 0; y < H; ++y)
            for (int x = 0; x < W; ++x) {
                const std::size_t i = static_cast<std::size_t>(y) * W + static_cast<std::size_t>(x);
                const std::uint32_t p = plane(2)[i];
                if (dark(v) || !inside(area, x, y)) FZ_CHECK(p == plane(1)[i]);
                else FZ_CHECK(p == 0 || p >> 24 == 0xFF);
            }
        break;
    }
    case 4: larger(r2, v, s); break;
    default: refusals(r2, in, v, s); break;
    }
    return 0;
}
