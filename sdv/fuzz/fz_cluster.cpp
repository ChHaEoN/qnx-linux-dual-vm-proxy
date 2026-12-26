// fz_cluster.cpp -- every datagram the cluster takes from another board, and the guest's shared record: a run of them,
// each with its own arrival, through the decoders and their receivers.
//
// The input is records of a kind byte, a u16 of milliseconds since the one before (its top bit: a clock step back), a u16
// length and the bytes. A decoded link record encodes to the bytes it came from; an accepted scene is inside its limits.
extern "C" {
#include "cl_backup.h"
#include "cl_feed.h"
#include "cl_link.h"
#include "cl_qm.h"
#include "cl_step.h"
}
#include <memory>

#include "fz.hpp"

namespace {

void link(const unsigned char* b, std::size_t n) {
    cl_link_rec r;
    if (cl_link_decode(b, n, &r) != CL_LINK_OK) return;
    unsigned char out[CL_LINK_BYTES];
    cl_link_encode(out, &r);
    FZ_CHECK(std::memcmp(out, b, sizeof out) == 0);
}

void scene(const cl_qm& q) {
    FZ_CHECK(q.street_len <= CL_QM_STREET_MAX && q.path_count <= CL_QM_PATH_MAX && q.obj_count <= CL_QM_OBJ_MAX);
    FZ_CHECK(q.heading_cdeg <= CL_QM_HEADING_MAX && q.arrival_min <= CL_QM_ARRIVAL_MAX);
}

}  // namespace

extern "C" int LLVMFuzzerTestOneInput(const std::uint8_t* data, std::size_t size) {
    Bytes in(data, size);
    cl_step step, live;
    cl_backup_rx backup, live_backup;
    cl_link_rx udp, shm;
    auto qm = std::make_unique<cl_qm_ctx>(), live_qm = std::make_unique<cl_qm_ctx>();
    alignas(8) unsigned char region[CL_LINK_SHM_BYTES] = {0};
    std::uint64_t now = 1000;
    cl_step_init(&step);
    cl_step_init(&live);
    cl_backup_rx_init(&backup);
    cl_backup_rx_init(&live_backup);
    cl_link_rx_init(&udp);
    cl_link_rx_init(&shm);
    cl_qm_init(qm.get());
    cl_qm_init(live_qm.get());
    while (in.left() != 0) {
        const unsigned kind = in.num<std::uint8_t>();
        const unsigned dt = in.num<std::uint16_t>();
        const std::string part = in.part(in.num<std::uint16_t>());
        const auto b = std::make_unique<unsigned char[]>(part.size());                // its own block: one byte past it is seen
        const std::size_t n = part.size();
        if (n != 0) std::memcpy(b.get(), part.data(), n);
        now = dt & 0x8000u ? now - std::min<std::uint64_t>(now, dt & 0x7FFFu) : now + dt;
        switch (kind % 6) {
        case 0:
            cl_feed_step(&step, now, b.get(), n);
            cl_feed_step_live(&live, now, dt & 1u, b.get(), n);
            break;
        case 1:
            cl_backup_rx_step(&backup, now, b.get(), n);
            cl_backup_rx_live(&live_backup, now, dt & 1u, b.get(), n);
            break;
        case 2:
            link(b.get(), n);
            cl_link_rx_udp(&udp, now, b.get(), n);
            break;
        case 3:
            std::memcpy(region, b.get(), std::min(n, sizeof region));
            cl_link_rx_shm(&shm, now, region);
            break;
        case 4:
            cl_qm_step(qm.get(), now, b.get(), n);
            scene(qm->view);
            {
                const cl_run was = live_qm->run;
                const std::uint64_t others = live_qm->others, last_ms = live_qm->last_ms;
                const int r = cl_qm_step_live(live_qm.get(), now, 1 + (dt & 1u), b.get(), n);
                FZ_CHECK(r >= CL_QM_OK && r <= CL_QM_STEP_HELD);
                // one sender's for as long as it sends
                if (r == CL_QM_OK && was.have && was.from != live_qm->run.from) FZ_CHECK(live_qm->now_ms - last_ms >= CL_TAKEOVER_MS || was.have_before);
                FZ_CHECK(live_qm->others == others || (r == CL_QM_OK && was.from == live_qm->run.from));
                FZ_CHECK(live_qm->others + live_qm->others_since <= live_qm->drops[CL_QM_DROP_SEQ_ORDER]);
            }
            scene(live_qm->view);
            break;
        default: cl_qm_set_pack(qm.get(), n >= 4 ? static_cast<std::uint32_t>(b[0]) << 8 | b[1] : 0); break;
        }
        cl_tick(&step, now);
        cl_backup_rx_tick(&backup, now);
        cl_link_rx_tick(&udp, now);
        cl_link_rx_tick(&shm, now);
        cl_qm_tick(qm.get(), now);
        scene(qm->view);
    }
    return 0;
}
