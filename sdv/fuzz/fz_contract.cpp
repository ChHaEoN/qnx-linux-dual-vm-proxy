// fz_contract.cpp -- the claim bridge's start: the generated contract's file with one field changed, the profiles made of it,
// the run header against it, and the text forms the logs are written in.
//
// The input is a u8 of which part, then its choices. Nothing but the bridge's own errors leaves the start, and a contract
// that is whole is taken; what a log line's writer makes is JSON of the same value, and a float's text reads back as it.
#include <cmath>
#include <fstream>
#include <vector>

#include "bridge.hpp"
#include "fz.hpp"
#include "sdvcpp/sha256.hpp"

using namespace bridgecpp;

namespace {

Value value_of(Bytes& in, int depth = 0) {
    switch (in.num<std::uint8_t>() % (depth < 3 ? 9 : 7)) {
    case 0: return Vnull();
    case 1: return Vb(in.num<std::uint8_t>() & 1);
    case 2: return V(in.num<std::int64_t>());
    case 3: return V(std::int64_t{in.num<std::int8_t>()});
    case 4: return Vf(in.num<double>());
    case 5: return Vf(in.num<std::int16_t>() / 8.0);
    case 6: return V(in.part(in.num<std::uint8_t>() % 12));
    case 7: {
        std::vector<Value> items;
        for (int n = in.num<std::uint8_t>() % 4; n > 0; --n) items.push_back(value_of(in, depth + 1));
        return A(items);
    }
    default: {
        Value v = O({});
        for (int n = in.num<std::uint8_t>() % 4; n > 0; --n) {
            const std::string key = in.part(in.num<std::uint8_t>() % 6);
            v.set(key, value_of(in, depth + 1));
        }
        return v;
    }
    }
}

Value row(int id) {
    Obj r = {{"id", V(std::int64_t{id})}, {"l_mm", V(std::int64_t{2740})}, {"v_max", Vf(id == 2 ? 11.5 : 40.0)}, {"a_max", Vf(10.0)},
             {"delta_max", Vf(40.0)}, {"v26_lo", Vf(1.0)}, {"v26_hi", Vf(20.0)}, {"ay26_max", id == 2 ? Vf(4.0) : Vnull()}, {"tol26", Vf(3.0)},
             {"v_tol", Vf(1.0)}};
    if (id == 2) r.push_back({"run_window_max_ms", V(std::int64_t{30000})});
    return O(r);
}

void change(Value& v, Bytes& in) {
    if (v.o.empty()) return;
    auto& kv = v.o[in.num<std::uint8_t>() % v.o.size()];
    if (in.num<std::uint8_t>() % 8 == 0) kv.first += "_";
    else kv.second = value_of(in);
}

void write_file(const std::string& path, const std::string& text) {
    std::ofstream f(path, std::ios::binary | std::ios::trunc);
    f << text;
    f.close();
    FZ_CHECK(f.good());
}

void start(Bytes& in) {
    const unsigned how = in.num<std::uint8_t>();
    std::string le4;
    std::vector<Value> uids, rows;
    for (int i = 0; i < 5; ++i) {
        const std::uint32_t u = in.num<std::uint32_t>();
        uids.push_back(V(std::int64_t{u}));
        for (int k = 0; k < 4; ++k) le4 += static_cast<char>(u >> 8 * k & 0xFF);
    }
    for (int id = 1; id <= 3; ++id) rows.push_back(row(id));
    if (how % 4 == 1) change(rows[how >> 2 & 1], in);
    Value module = O({{"PROJECT_BRANCH", V("Vehicle.DualVm")},
                      {"SLOT_PATHS", A({V("Vehicle.V"), V("Vehicle.A"), V("Vehicle.S"), V("Vehicle.Y"), V("Vehicle.G")})},
                      {"SLOT_DATATYPES", A({V("float"), V("float"), V("float"), V("float"), V("int8")})},
                      {"SLOT_UIDS", A(uids)},
                      {"CATALOG_DIGEST", V(std::int64_t{fnv1_32(le4)})},
                      {"AGE_MAX_MS", V(std::int64_t{250})},
                      {"SPREAD_EXCEEDED_MS", V(std::int64_t{30})},
                      {"ATTRIBUTION_SPREAD_MS", O({{"1", V(std::int64_t{31})}, {"2", V(std::int64_t{31})}})},
                      {"DEG_PER_RAD", Vf(57.29577951308232)},
                      {"RAD_PER_DEG", Vf(0.017453292519943295)},
                      {"M_PER_MM", Vf(0.001)},
                      {"PROFILES", A(rows)},
                      {"COMPILED_PROFILE_IDS", A({V(std::int64_t{1}), V(std::int64_t{2})})}});
    if (how % 4 == 2) change(module, in);
    const std::string py = "x = 1\n";
    Value doc = O({{"format", V("bridgecpp-contract")}, {"version", V(std::int64_t{1})}, {"source_sha256", V(sdv::sha256_hex(py))}, {"module", module}});
    if (how % 4 == 3) change(doc, in);
    std::string text = dumps_sorted_default(doc);
    if (how >= 250) text.resize(in.num<std::uint16_t>() % text.size());
    const std::string dir = file_of(py);                         // the directory; the pair of files goes into it
    write_file(dir + "/vss_contract.py", py);
    write_file(dir + "/vss_contract.json", text);
    const bool whole = how % 4 == 0 && how < 250;
    try {
        const Contract c = load_contract(dir);
        FZ_CHECK(c.slot_uids.size() == 5 && c.sha256 == sdv::sha256_hex(py) && !writeback_paths(c).empty());
        const Tables t = Tables::from_contract(c);
        for (const auto& kv : t.profiles) {
            const Profile& p = kv.second;
            FZ_CHECK(p.l_mm >= 1000 && p.l_mm <= 6000 && p.v_max > 0 && p.a_max > 0 && p.delta_max > 0 && p.delta_max <= 57.0 && p.v26_lo < p.v26_hi);
            if (whole) {
                const auto k = kinematics(p.v_max, p.delta_max, p.l_mm, t);
                FZ_CHECK(std::isfinite(k.first) && std::isfinite(k.second) && k.first > 0);
            }
        }
        Value header = O({{"bridge_mode", V("broker")}, {"profile_id", V(std::int64_t{1})}, {"profile_source", V("scenario")}, {"age_max_ms", V(std::int64_t{250})},
                          {"source_vehicle", O({{"name", V("car")}, {"wheelbase_mm", V(std::int64_t{2740})}})},
                          {"demo_odd_window", O({{"profile_id", V(std::int64_t{2})}, {"start_s", V(std::int64_t{0})}, {"duration_s", V(std::int64_t{10})}})}});
        const Bound b0 = bind(Config::from_header(header, "127.0.0.1", 7150, std::nullopt), c);
        if (whole) FZ_CHECK(b0.problems.empty() && b0.tables);
        if (in.num<std::uint8_t>() & 1) change(header, in);
        else change(header.o.back().second, in);
        const Config cfg = Config::from_header(header, "127.0.0.1", in.num<std::uint8_t>() % 8 ? 7150 : in.num<std::int32_t>(), std::nullopt);
        const Bound b = bind(cfg, c);
        if (whole && b.problems.empty() && cfg.has_demo) {
            const double most = num(*cfg.demo_odd_window.get("duration_s"));
            FZ_CHECK(most > 0 && most <= 30.0 && num(*cfg.demo_odd_window.get("start_s")) >= 0);
        }
    } catch (const PyError& e) {
        FZ_CHECK(!whole || e.type == "BridgeError");             // the changed header alone may be refused then
    }
}

void forms(Bytes& in) {
    const Value v = value_of(in);
    FZ_CHECK(!pyrepr(v).empty());
    Value a, b, c;
    std::string err;
    if (sdv::json::parse(dumps_sorted_compact(v), a, err)) {     // refused: NaN and infinities, which json.dumps writes too, and a key twice
        FZ_CHECK(sdv::json::parse(dumps_sorted_default(v), b, err) && sdv::json::parse(dumps_indent1(v), c, err));
        FZ_CHECK(dumps_sorted_compact(a) == dumps_sorted_compact(b) && dumps_sorted_compact(b) == dumps_sorted_compact(c));
        FZ_CHECK(dumps_sorted_compact(a) == dumps_sorted_compact(v));
    }
    const double d = in.num<double>();
    double back = 0;
    FZ_CHECK(py_float(pyfloat(d), back) && (std::isnan(d) ? std::isnan(back) : back == d && std::signbit(back) == std::signbit(d)));
    double ignored = 0;
    (void)py_float(in.part(40), ignored);
}

void frame(Bytes& in) {
    try {
        const double d = in.num<double>();
        const std::uint32_t f = f32_bits(d);
        FZ_CHECK(std::isnan(d) ? std::isnan(bits_f32(f)) : bits_f32(f) == static_cast<double>(static_cast<float>(d)));
    } catch (const FrameError&) {
    }
    std::optional<std::uint32_t> bits[4];
    for (auto& b : bits)
        if (in.num<std::uint8_t>() & 1) b = in.num<std::uint32_t>();
    std::optional<std::int64_t> gear;
    if (in.num<std::uint8_t>() & 1) gear = in.num<std::int8_t>();
    std::vector<std::int64_t> samples;
    const std::int64_t now = 1700000000000000000 + in.num<std::int32_t>();
    for (int n = in.num<std::uint8_t>() % 5; n > 0; --n) samples.push_back(now - in.num<std::int64_t>() / 8);
    const auto age = age_field(now, samples);
    FZ_CHECK(age.first >= 0 && age.first <= 0xFFFF && !(age.second && age.first != 0));
    const bool any = gear || bits[0] || bits[1] || bits[2] || bits[3];
    const std::uint64_t seq = in.num<std::uint64_t>();
    std::int64_t profile = in.num<std::uint8_t>();
    if (in.num<std::uint8_t>() == 0) profile += 256;
    bool made = false;
    try {
        const Frame f = pack_bits(seq, 5, profile, 0x4D68F2E8, bits, gear, age.first);
        made = true;
        std::uint64_t s = 0;
        std::memcpy(&s, f.b, 8);
        FZ_CHECK(s == seq && f.b[17] == profile && f.b[40] == 4 && ((f.b[16] & 0x10) != 0) == gear.has_value());
        for (unsigned i = 0; i < 4; ++i) {
            std::uint32_t u = 0;
            std::memcpy(&u, f.b + 41 + 4 * i, 4);
            FZ_CHECK(u == bits[i].value_or(0) && ((f.b[16] >> i & 1) != 0) == bits[i].has_value());
        }
    } catch (const FrameError&) {
    }
    FZ_CHECK(made == (seq != 0 && seq != UINT64_MAX && profile <= 255 && (any || age.first == 0)));
    for (int slot = 0; slot < 5; ++slot) {
        try {
            (void)raw_of(slot, value_of(in, 3));
        } catch (const PyError&) {
        }
    }
}

}  // namespace

extern "C" int LLVMFuzzerTestOneInput(const std::uint8_t* data, std::size_t size) {
    Bytes in(data, size);
    switch (in.num<std::uint8_t>() % 4) {
    case 0:
    case 1: start(in); break;
    case 2: forms(in); break;
    default: frame(in); break;
    }
    return 0;
}
