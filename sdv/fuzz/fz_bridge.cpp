// fz_bridge.cpp -- the claim bridge's core: a run header, the databroker's notes and the monitor's replies.
//
// The input is a u16 length and the header, then steps: a note of one slot (any value, any stamp), a tick, or a reply to
// the frame at the head of the queue, its own bytes changed by the input's.
#include <cmath>

#include "bridge.hpp"
#include "fz.hpp"
#include "sdvcpp/kuksa.hpp"

using namespace bridgecpp;

namespace {

// A contract of the generated one's shape: five slots, a nominal profile and one with a run window.
Contract contract() {
    Contract c;
    c.slot_paths = {"Vehicle.V", "Vehicle.A", "Vehicle.S", "Vehicle.Y", "Vehicle.G"};
    c.slot_datatypes = {"float", "float", "float", "float", "int8"};
    c.slot_uids = {1, 2, 3, 4, 5};
    c.catalog_digest = 0x4D68F2E8u;
    c.age_max_ms = 250;
    c.spread_exceeded_ms = 30;
    c.attribution_spread_ms = {{1, 31}, {2, 31}};
    c.deg_per_rad = 57.29577951308232;
    c.rad_per_deg = 0.017453292519943295;
    c.m_per_mm = 0.001;
    const char* const rows[] = {
        R"({"id":1,"l_mm":2700,"v_max":40.0,"a_max":10.0,"delta_max":40.0,"v26_lo":1.0,"v26_hi":20.0,"ay26_max":null,"tol26":3.0,"v_tol":1.0})",
        R"({"id":2,"l_mm":2700,"v_max":10.0,"a_max":10.0,"delta_max":40.0,"v26_lo":1.0,"v26_hi":20.0,"ay26_max":4.0,"tol26":3.0,"v_tol":1.0,"run_window_max_ms":30000})"};
    for (const char* r : rows) {
        Value v;
        std::string err;
        FZ_CHECK(sdv::json::parse(r, v, err));
        c.profiles.push_back(v);
    }
    c.compiled_ids = {1, 2};
    return c;
}

Value value_of(Bytes& in) {
    switch (in.num<std::uint8_t>() % 5) {
    case 0: return Vnull();
    case 1: return Vb(in.num<std::uint8_t>() & 1);
    case 2: return V(in.num<std::int64_t>());
    case 3: return Vf(in.num<double>());
    default: return V(in.part(8));
    }
}

}  // namespace

extern "C" int LLVMFuzzerTestOneInput(const std::uint8_t* data, std::size_t size) {
    static const Contract c = contract();
    Bytes in(data, size);
    Value header;
    std::string err;
    if (!sdv::json::parse(in.part(in.num<std::uint16_t>()), header, err)) return 0;
    try {
        const Config cfg = Config::from_header(header, "127.0.0.1", in.num<std::uint8_t>() & 1 ? STAMP_PORT : 7150, std::nullopt);
        const Bound b = bind(cfg, c);
        if (!b.problems.empty() || !b.tables) return 0;
        if (cfg.has_demo) FZ_CHECK(num(*cfg.demo_odd_window.get("duration_s")) <= 30.0);      // the generated run window
        EventLog log;
        ClaimCore core(cfg, c, *b.tables, log);
        Intake intake(log);
        BrokerCounts n;
        std::int64_t now = 1700000000000000000, mono = 1000000000;
        for (int steps = 0; in.left() != 0 && steps < 200; ++steps) {
            const unsigned kind = in.num<std::uint8_t>();
            if (kind % 3 == 0) {
                Note note;
                std::optional<std::int64_t> t;
                const std::int64_t s = in.num<std::int64_t>();
                if (!(kind & 16)) t = sdv::kuksa::stamp_ns(kind & 32 ? s : 1700000000 + s % 8, in.num<std::int32_t>());
                note.entries.push_back({c.slot_paths[kind / 64], {value_of(in), t}});
                note.entries.push_back({kind & 4 ? "Vehicle.G" : "Vehicle.X", {kind & 8 ? value_of(in) : V(std::int64_t{1}), t}});
                intake.offer(broker_batch(c, note, n, [&log](const std::string& ev, Obj f) { log.write(ev, std::move(f)); }));
            } else if (kind % 3 == 1) {
                now += in.num<std::uint32_t>();
                mono += in.num<std::uint32_t>();
                core.tick(intake.snapshot(), now, mono);
            } else if (PackedP p = core.take()) {
                std::vector<std::uint8_t> r(p->frame.b, p->frame.b + sizeof p->frame.b);
                r[FRAME_HEADER_BYTES + P_VERDICT] = kind >> 6 & 1;
                r[FRAME_HEADER_BYTES + P_REASON] = in.num<std::uint8_t>();
                if (kind & 8) {
                    const std::size_t at = in.num<std::uint8_t>() % r.size();
                    r[at] = in.num<std::uint8_t>();
                }
                if (kind & 16) r.resize(in.num<std::uint8_t>() % 80);
                core.reply(p, r);
            }
        }
        core.log_demo_window();
        FZ_CHECK(!sdv::json::dump(core.counters(), true).empty() && !sdv::json::dump(core.seq_partition(), true).empty());
    } catch (const PyError&) {
    }
    return 0;
}
