// fz_senders.cpp -- the Orin's two senders on any databroker point and any CAN frame, against the cluster's readers; and
// sdv-car-state's rules and its store's record.
extern "C" {
#include "cl_backup.h"
#include "cl_feed.h"
}
#include "carstate.hpp"
#include "clbackup_core.hpp"
#include "feed.hpp"
#include "fz.hpp"
#include "sdvcpp/kuksa.hpp"

using namespace sdv;

static std::int64_t stamp(Bytes& in) {
    const std::int64_t seconds = in.num<std::int64_t>();
    return kuksa::stamp_ns(seconds, in.num<std::int32_t>());
}

extern "C" int LLVMFuzzerTestOneInput(const std::uint8_t* data, std::size_t size) {
    Bytes in(data, size);
    const unsigned how = in.num<std::uint8_t>() % 4;
    if (how == 0) {
        clfeed::Points pts;
        for (clfeed::Point& p : pts) {
            p.kind = static_cast<clfeed::Kind>(in.num<std::uint8_t>() % 6);
            p.f = in.num<float>();
            p.i = p.kind == clfeed::Kind::Bool ? in.num<std::uint8_t>() & 1 : p.kind == clfeed::Kind::Uint32 ? std::int64_t{in.num<std::uint32_t>()} : in.num<std::int32_t>();
            p.has_stamp = in.num<std::uint8_t>() & 1;
            const clfeed::wide stamp = in.num<std::int64_t>();
            p.stamp_ns = stamp * (in.num<std::uint8_t>() & 1 ? 1000000000 : 1);
        }
        clfeed::Counts n;
        clfeed::Ages ages;
        for (int tick = 0; tick < 3; ++tick) {
            const std::uint64_t seq = std::uint64_t{1} + in.num<std::uint32_t>();
            const std::int64_t wall = in.num<std::int64_t>();
            const auto b = clfeed::pack(pts, clfeed::SLOTS_DRIVE, seq, wall, in.num<std::uint64_t>(), ages, n);
            cl_feed2 f;
            FZ_CHECK(cl_feed2_decode(b.data(), b.size(), &f) == CL_FEED_OK);
        }
    } else if (how == 1) {
        std::int64_t mono = 1000000000;
        clbackup::Core core(1700000000000000000, mono);
        while (in.left() != 0) {
            clbackup::Frame f;
            const unsigned kind = in.num<std::uint8_t>();
            f.id = kind & 1 ? clbackup::SPEED_ID : kind & 2 ? clbackup::GEAR_ID : in.num<std::uint32_t>();
            f.len = kind & 4 ? clbackup::CAN_LENGTH : kind >> 4 & 7;
            const std::string d = in.part(clbackup::CAN_LENGTH);
            std::memcpy(f.data, d.data(), d.size());
            const std::int64_t wall = 1700000000000000000 + in.num<std::int32_t>();
            if (kind & 8) f.stamp_wall_ns = wall + in.num<std::int32_t>();
            core.frame(f, wall, mono);
            if (kind & 0x80) core.empty(wall, mono);
            mono += in.num<std::uint32_t>();
            const auto b = core.datagram(mono);
            cl_backup out;
            FZ_CHECK(cl_backup_decode(b.data(), b.size(), &out) == CL_BACKUP_OK);
        }
    } else if (how == 2) {
        carstate::Lateral lateral;
        carstate::Distance distance;
        carstate::Counts n;
        while (in.left() != 0) {
            carstate::Input v, yaw;
            v.have = yaw.have = true;
            v.value = in.num<double>();
            v.ts_ns = stamp(in);
            yaw.value = in.num<double>();
            yaw.ts_ns = stamp(in);
            double a = 0;
            if (lateral.step(v, yaw, 1700000000000000000, a, n)) FZ_CHECK(a >= -carstate::AY_ABS_MAX && a <= carstate::AY_ABS_MAX);
            const std::int64_t mm = distance.sample(v, n);
            FZ_CHECK(mm >= 0 && mm <= 500001);           // 1000 m/s for GAP_MAX_NS and the carried part
        }
    } else {
        const std::string text = in.rest();
        carstate::Record r;
        if (carstate::record_parse(text, r)) FZ_CHECK(carstate::record_text(r) == text);
    }
    return 0;
}
