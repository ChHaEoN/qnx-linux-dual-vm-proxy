// fz_scene.cpp -- the map pack's two readers and the QM feed's sender, against the cluster's own reader.
//
// The input is a u32 pack length, the pack and a recording. The pack is tried as it is and with its hash made right; the C++
// reader and the C one give one answer. Every datagram the sender makes of a recording is one the cluster accepts.
extern "C" {
#include "cl_map.h"
#include "cl_qm.h"
}
#include "fz.hpp"

#define SDVCPP_SOURCES "fuzz"
#define main sdv_scene_send_main
#include "sdv_scene_send.cpp"
#undef main

namespace {

int both(const std::string& pack, scene::Pack& p) {
    cl_map m;
    const int code = scene::open_pack(pack, p);
    FZ_CHECK(cl_map_open(reinterpret_cast<const unsigned char*>(pack.data()), pack.size(), &m) == code);
    if (code != CL_MAP_OK) return code;
    cl_map_line l;
    cl_map_building h;
    cl_map_lane a;
    std::int32_t x, y;
    for (std::uint32_t i = 0; i < m.n_lines; ++i) cl_map_line_at(&m, i, &l);
    for (std::uint32_t i = 0; i < m.n_buildings; ++i) cl_map_building_at(&m, i, &h);
    for (std::uint32_t i = 0; i < m.n_points; ++i) cl_map_point_at(&m, i, &x, &y);
    for (std::uint32_t i = 0; i < m.n_lanes; ++i) {
        cl_map_lane_at(&m, i, &a);
        const unsigned char* name = cl_map_name(&m, &a);
        for (std::uint32_t k = a.first_point; k < a.first_point + a.count; ++k) cl_map_point_at(&m, k, &x, &y);
        for (std::uint32_t k = a.first_succ; k < a.first_succ + a.succ_count; ++k) FZ_CHECK(cl_map_succ_at(&m, k) < m.n_lanes);
        FZ_CHECK(p.text.compare(p.lanes[i].name_off, a.name_len, reinterpret_cast<const char*>(name), a.name_len) == 0);
    }
    return code;
}

}  // namespace

extern "C" int LLVMFuzzerTestOneInput(const std::uint8_t* data, std::size_t size) {
    Bytes in(data, size);
    std::string pack = in.part(in.num<std::uint32_t>());
    const std::string text = in.rest();
    scene::Pack p;
    int code = both(pack, p);
    if (code == CL_MAP_REFUSE_HASH) {
        std::uint32_t h = 2166136261u;
        for (std::size_t i = 64; i < pack.size(); ++i) h = (h ^ static_cast<unsigned char>(pack[i])) * 16777619u;
        std::memcpy(&pack[16], &h, 4);                   // the file is little-endian, as the hosts are
        code = both(pack, p);
    }
    if (code != CL_MAP_OK) return 0;
    std::vector<Event> events;
    try {
        events = recording_of(text);
    } catch (const Refused&) {
        return 0;
    }
    const std::int64_t start = 1000 * NS_PER_MS;
    scene::Scene s(p, 60);
    std::int64_t now = start;
    int ticks = 0;
    for (const Event& e : events) {
        now = std::max(now, start + e.at);
        e.deliver(s, now);
        for (int k = 0; k < 2 && ticks < 400; ++k, ++ticks) {
            const std::string b = s.tick(now, 1700000000 * std::int64_t{1000000000} + now, k == 0);
            cl_qm q;
            FZ_CHECK(cl_qm_decode(reinterpret_cast<const unsigned char*>(b.data()), b.size(), &q) == CL_QM_OK);
            now += 40 * NS_PER_MS;
        }
    }
    return 0;
}
