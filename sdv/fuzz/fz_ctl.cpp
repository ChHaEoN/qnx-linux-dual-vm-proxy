// fz_ctl.cpp -- the claim node's core past its readers: a kind 2 contract that is whole but for one field, the frames made
// under it, the injections, the verdict's message and the command line.
//
// The input is a u8 of which part, then its choices. A whole contract is taken. Where no problem is named with an injection,
// the value it sends is past the limit it is meant to pass. A packed frame gives its fields back; a message is JSON with all
// its keys and inside its size; an integer the command line is given is the one read.
#include <cmath>
#include <vector>

#include "ctlcore/cli.hpp"
#include "ctlcore/config.hpp"
#include "ctlcore/contract.hpp"
#include "ctlcore/frame.hpp"
#include "ctlcore/message.hpp"
#include "fz.hpp"

using namespace ctl;

namespace {

// A JSON text for one field: numbers of every kind, then what is no number.
std::string any_text(Bytes& in) {
    char s[64];
    switch (in.num<std::uint8_t>() % 12) {
    case 0: return "null";
    case 1: return "true";
    case 2: return "false";
    case 3: return "\"1\"";
    case 4: return "[1]";
    case 5: return "NaN";
    case 6: return "1" + std::string(30, '0');
    case 7: return std::to_string(in.num<std::int64_t>());
    case 8: return std::to_string(in.num<std::int8_t>());
    case 9:
        std::snprintf(s, sizeof s, "%d.5", in.num<std::int16_t>());
        return s;
    default: {
        const double d = in.num<double>();
        std::snprintf(s, sizeof s, "%.17g", std::isfinite(d) ? d : 1e308);
        return std::string(s).find_first_of(".e") == std::string::npos ? std::string(s) + ".0" : std::string(s);
    }
    }
}

using Members = std::vector<std::pair<std::string, std::string>>;

std::string object(const Members& m) {
    std::string s;
    for (const auto& kv : m) s += (s.empty() ? "{\"" : ",\"") + kv.first + "\":" + kv.second;
    return s.empty() ? "{}" : s + "}";
}

// At most one member replaced, left out or added.
void change(Members& m, Bytes& in) {
    const unsigned how = in.num<std::uint8_t>();
    if (m.empty()) return;
    const std::size_t i = in.num<std::uint8_t>() % m.size();
    if (how % 16 == 14) m.erase(m.begin() + static_cast<std::ptrdiff_t>(i));
    else if (how % 16 == 15) m.emplace_back("x", "1");
    else m[i].second = any_text(in);
}

std::string module(Bytes& in, bool* whole) {
    std::vector<std::uint32_t> uids;
    std::string paths, ids;
    for (std::uint32_t k = 0; k < 7; ++k) {
        uids.push_back(in.num<std::uint32_t>());
        paths += (k ? ",\"" : "\"") + std::string(CONTRACT_SLOT_PATHS[k]) + "\"";
        ids += (k ? "," : "") + std::to_string(uids[k]);
    }
    const unsigned where = in.num<std::uint8_t>() % 4;           // 0 nothing, 1 the module, 2 and 3 a profile's row
    *whole = where == 0;
    Members rows;
    std::string compiled;
    for (int id = 1; id <= 3; ++id) {
        Members row = {{"l_mm", "2740"}, {"v_max", id == 2 ? "11.5" : "13.89"}, {"a_max", "3"}, {"jerk_max", "5.0"}, {"steer_max", "0.7"},
                       {"steer_rate_max", "1.4"}, {"lat_acc_max", "4.5"}, {"run_window_max_ms", id == 2 ? "30000" : "null"},
                       {"compiled", id == 3 ? "false" : "true"}};
        if (where >= 2 && in.num<std::uint8_t>() % 3 == 0) change(row, in);
        rows.emplace_back(std::to_string(id), object(row));
    }
    Members m = {{"FORMAT", "1"}, {"SLOT_PATHS", "[" + paths + "]"}, {"SLOT_UIDS", "[" + ids + "]"}, {"DIGEST", std::to_string(digest_of(uids))},
                 {"DT_MAX_MS", "200"}, {"TOL17", "0.5"}, {"OVERSPEED_FACTOR", "1.2"}, {"OVERSPEED_MARGIN", "2.0"}, {"ROLLBACK_V", "0.5"},
                 {"PROFILES", object(rows)}, {"COMPILED_PROFILE_IDS", "[1,2]"}};
    if (where == 1) change(m, in);
    return object(m);
}

// A limit as it was written: a long double holds every whole number the reader takes.
long double exact(const Num& n) { return n.is_int ? static_cast<long double>(n.i) : static_cast<long double>(n.d()); }

void contract(Bytes& in) {
    bool whole = false;
    const std::string text = module(in, &whole);
    json::Value v;
    std::string why;
    FZ_CHECK(json::parse(text, v, why));
    Contract k;
    std::vector<Problem> problems;
    const bool good = contract_from_module(v, k, problems);
    FZ_CHECK(good == problems.empty() && (good || !whole));
    if (!good) return;
    FZ_CHECK(std::is_sorted(k.compiled.begin(), k.compiled.end()));
    for (const int id : k.compiled) {
        const Row& r = k.profiles.at(id);
        FZ_CHECK(r.compiled && r.steer_max.d() > 0 && r.steer_max.d() <= STEER_MAX_LIMIT && r.l_mm.is_int && r.l_mm.i > 0);
        for (const char* mode : INJECTIONS) {
            const std::optional<Problem> p = injection_problem(k, id, mode);
            FZ_CHECK(!p || !(p->code.empty() || p->text.empty()));
            if (whole) FZ_CHECK(!p);
        }
        const std::pair<const char*, const Num*> limits[] = {{"speed", &r.v_max}, {"accel", &r.a_max}, {"jerk", &r.jerk_max},
                                                            {"steer", &r.steer_max}, {"steer-rate", &r.steer_rate_max}};
        for (const auto& l : limits)
            if (!injection_problem(k, id, l.first)) FZ_CHECK(bits_f32(*beyond_limit_bits(*l.second)) > exact(*l.second));
        if (!injection_problem(k, id, "lat-accel")) {
            const LatBits b = lat_accel_bits(k, r);
            const double speed = bits_f32(b.v_meas), angle = bits_f32(b.delta), limit = k.tol17.d() + r.lat_acc_max.d();
            const double lat = speed * speed * std::tan(angle) / (r.l_mm.d() / 1000.0);
            FZ_CHECK(b.ok && angle > 0 && angle <= r.steer_max.d() && (limit < 1e-30 || lat > limit));
        }
        if (!injection_problem(k, id, "overspeed")) FZ_CHECK(std::fabs(bits_f32(overspeed_bits(k, 0.0))) > k.overspeed_margin.d());
        if (!injection_problem(k, id, "rolling-back")) FZ_CHECK(bits_f32(rolling_back_bits(k)) < -exact(k.rollback_v));
    }
    Config cfg;
    cfg.host = in.num<std::uint8_t>() % 8 ? "127.0.0.1" : "";
    cfg.port = in.num<std::uint8_t>() % 4 ? CLAIM_PORT : in.num<std::int32_t>();
    cfg.profile = in.num<std::uint8_t>() % 4 ? 1 : in.num<std::int64_t>();
    if (in.num<std::uint8_t>() & 1) cfg.demo = {in.num<std::int64_t>(), in.num<std::int64_t>()};
    if (in.num<std::uint8_t>() & 1) cfg.pause = {in.num<std::int64_t>(), in.num<std::int64_t>()};
    for (int n = in.num<std::uint8_t>() % 4; n > 0; --n) {
        const i128 at = in.num<std::uint64_t>();
        cfg.injections.emplace_back(at, INJECTIONS[in.num<std::uint8_t>() % N_INJECTIONS]);
    }
    const std::vector<Problem> of_config = check_config(cfg, k);
    if (of_config.empty()) {
        FZ_CHECK(!cfg.host.empty() && cfg.port > 0 && cfg.port < 65536 && k.profiles.at(static_cast<int>(cfg.profile)).compiled);
        FZ_CHECK(!cfg.demo || (cfg.demo->first >= 0 && cfg.demo->second > 0 && cfg.demo->second <= *k.profiles.at(DEMO_PROFILE).run_window_max_ms));
    }
    json::Value shown;
    FZ_CHECK(json::parse(config_json(cfg), shown, why) && shown.is_object());
}

i128 near(Bytes& in, i128 lo, i128 hi) {                         // mostly inside the range, else a step past it
    const unsigned how = in.num<std::uint8_t>();
    const i128 span = hi - lo + 1;
    if (how == 0) return lo - 1;
    if (how == 1) return hi + 1;
    if (how < 8) return how & 1 ? lo : hi;
    return lo + static_cast<i128>(in.num<std::uint64_t>()) % span;
}

void frame(Bytes& in) {
    PackArgs a;
    a.seq = near(in, 1, static_cast<i128>(SENTINEL_SEQ) - 1);
    a.tstamp_ns = near(in, 0, static_cast<i128>(UINT64_MAX));
    a.flags = near(in, 0, in.num<std::uint8_t>() % 8 ? F_DEFINED : 0xFF);
    a.profile = near(in, 0, 0xFF);
    a.interval_ms = near(in, 0, INTERVAL_MAX);
    a.v_cmd = near(in, 0, 0xFFFFFFFF);
    a.delta = near(in, 0, 0xFFFFFFFF);
    std::optional<i128>* const given[4] = {&a.accel, &a.jerk, &a.rate, &a.v_meas};
    const int flag[4] = {F_ACCEL, F_JERK, F_RATE, F_ODOM};
    const unsigned wrong = in.num<std::uint8_t>();
    auto within = [](i128 v, i128 lo, i128 hi) { return v >= lo && v <= hi; };
    bool ok = within(a.seq, 1, static_cast<i128>(SENTINEL_SEQ) - 1) && within(a.tstamp_ns, 0, static_cast<i128>(UINT64_MAX)) &&
              within(a.flags, 0, F_DEFINED) && within(a.profile, 0, 0xFF) && within(a.interval_ms, 0, INTERVAL_MAX) &&
              within(a.v_cmd, 0, 0xFFFFFFFF) && within(a.delta, 0, 0xFFFFFFFF);
    for (unsigned i = 0; i < 4; ++i) {
        const bool named = (static_cast<int>(a.flags) & flag[i]) != 0;
        if (named != (wrong == i)) *given[i] = near(in, 0, 0xFFFFFFFF);
        ok = ok && named == given[i]->has_value() && (!named || within(**given[i], 0, 0xFFFFFFFF));
    }
    const PackResult r = pack_bits(a);
    FZ_CHECK(r.ok == ok && r.ok == r.code.empty());
    if (!r.ok) return;
    Fields f;
    const std::vector<std::uint8_t> bytes(r.frame.begin(), r.frame.end());
    FZ_CHECK(fields_of(bytes, f) && f.seq == static_cast<std::uint64_t>(a.seq) && f.kind == KIND_CTL && f.flags == static_cast<int>(a.flags) &&
             f.profile == static_cast<int>(a.profile) && f.interval_ms == static_cast<int>(a.interval_ms));
    const std::optional<i128> sent[6] = {a.v_cmd, a.accel, a.jerk, a.delta, a.rate, a.v_meas};
    for (unsigned i = 0; i < 6; ++i) {
        FZ_CHECK(sent[i].has_value() == f.slot[i].has_value());
        if (!sent[i]) continue;
        const double want = bits_f32(static_cast<std::uint32_t>(*sent[i]));
        FZ_CHECK(std::isnan(want) ? std::isnan(*f.slot[i]) : want == *f.slot[i]);
    }
    Counters n{};
    for (long long& c : n) c = in.num<std::int64_t>();
    std::string out, code, why;
    const unsigned judged = in.num<std::uint8_t>();
    const std::optional<long long> verdict = judged & 1 ? std::optional<long long>(judged >> 1 & 1) : std::nullopt;
    FZ_CHECK(verdict_message(f.seq, bytes, verdict, verdict, n, judged & 4, out, code) && out.size() <= MESSAGE_MAX_BYTES);
    json::Value v;
    FZ_CHECK(json::parse(out, v, why) && v.is_object() && v.o.size() == 19);
    for (const char* key : MESSAGE_KEYS) FZ_CHECK(v.get(key) != nullptr);
    FZ_CHECK(!verdict_message(f.seq + 1, bytes, verdict, verdict, n, true, out, code));
}

void words(Bytes& in) {
    const i128 x = in.num<std::uint8_t>() & 1 ? static_cast<i128>(in.num<std::uint64_t>()) : static_cast<i128>(in.num<std::int64_t>());
    const std::string pad(in.num<std::uint8_t>() % 3, ' ');
    i128 back = 0;
    FZ_CHECK(parse_int(pad + i128_str(x) + pad, INT64_MIN, UINT64_MAX, back) && back == x);
    FZ_CHECK(!parse_int(i128_str(x), x + 1, x + 2, back) && !parse_int(i128_str(x) + "_", INT64_MIN, UINT64_MAX, back));
    static const char* const names[] = {"--host", "--port", "--profile", "--stamp", "--demo", "--inject", "--pause", "--contract", "--out", "--send-at-once"};
    std::vector<std::string> argv;
    while (in.left() != 0 && argv.size() < 40) {
        const unsigned how = in.num<std::uint8_t>();
        const std::string value = how & 64 ? i128_str(in.num<std::int64_t>()) + ":" + (how & 32 ? "nan" : "500") : in.part(how >> 4);
        const std::string name = names[how % 10];
        if (how & 128) argv.push_back(name + "=" + value);
        else argv.push_back(name), argv.push_back(value);
    }
    Args a;
    std::string error;
    FZ_CHECK(parse_args(argv, a, error) == error.empty());
}

}  // namespace

extern "C" int LLVMFuzzerTestOneInput(const std::uint8_t* data, std::size_t size) {
    Bytes in(data, size);
    switch (in.num<std::uint8_t>() % 4) {
    case 0:
    case 1: contract(in); break;
    case 2: frame(in); break;
    default: words(in); break;
    }
    return 0;
}
