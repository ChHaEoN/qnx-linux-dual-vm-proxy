// fz_draw.cpp -- the renderers on what the receivers hand them: v1 on a state, v2 on any view (cl_r2.h: a producer may
// pass any int32), closed or open over another layer, and on the view cl_show makes of a run of feed and backup datagrams.
extern "C" {
#include "cl_render.h"
#include "cl_show.h"
}
#include <vector>

#include "fz_view.hpp"

namespace {

constexpr int W = CL_R2_W, H = CL_R2_H;

cl_canvas canvas() {
    static std::vector<std::uint32_t> px(static_cast<std::size_t>(W) * H);
    return cl_canvas{px.data(), W, H, W};
}

}  // namespace

extern "C" int LLVMFuzzerTestOneInput(const std::uint8_t* data, std::size_t size) {
    static cl_r2* r2 = cl_r2_create(W, H, 0);
    FZ_CHECK(r2 != nullptr && cl_r2_layered(r2) == 0);
    Bytes in(data, size);
    const cl_canvas c = canvas();
    const unsigned how = in.num<std::uint8_t>();
    const int level = static_cast<int>(how >> 2) % CL_R2_LEVELS;
    if (how % 4 == 0) {
        cl_state s;
        std::memset(&s, 0, sizeof s);
        const std::string raw = in.part(sizeof s);
        std::memcpy(static_cast<void*>(&s), raw.data(), raw.size());
        FZ_CHECK(cl_render(&c, &s, in.num<std::uint64_t>()) == 0);
    } else if (how % 4 == 1) {
        const std::uint64_t t = in.num<std::uint64_t>();
        const int anim = in.num<std::uint16_t>() % (CL_R2_ANIM_ONE + 1);
        const cl_view v = any_view(in);
        cl_r2_open(r2, static_cast<int>(how >> 7));
        FZ_CHECK(cl_r2_frame(r2, &c, &v, t, anim, level, nullptr) >= 0);
        cl_r2_open(r2, 0);
    } else {
        cl_step step;
        cl_show show;
        cl_view v;
        std::uint64_t now = 1000;
        cl_step_init(&step);
        cl_show_init(&show, r2, level);
        while (in.left() != 0) {
            const unsigned kind = in.num<std::uint8_t>();
            now += in.num<std::uint16_t>();
            const std::string b = in.part(kind & 1u ? CL_BACKUP_BYTES : kind & 2u ? CL_FEED_BYTES : CL_FEED2_BYTES);
            const unsigned char* p = reinterpret_cast<const unsigned char*>(b.data());
            if (kind & 1u) cl_backup_rx_step(&show.backup, now, p, b.size());
            else cl_feed_step(&step, now, p, b.size());
            cl_tick(&step, now);
            cl_show_step(&show, &step, 0, static_cast<int>(kind >> 2) * 24 - 1, now, &v);
        }
        FZ_CHECK(cl_show_frame(&show, &c, &v, now) == 0 || size < 2);
    }
    return 0;
}
