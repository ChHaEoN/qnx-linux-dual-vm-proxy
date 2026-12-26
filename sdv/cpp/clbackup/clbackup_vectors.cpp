// clbackup_vectors.cpp -- the vector driver of sdv-cluster-backup's core (sdv/cpp/clbackup). Never deployed.
//
// One JSON object per line on stdin, one JSON reply per line on stdout, in order (tests/test_sdv_clbackup_cpp.py):
//   {"op": "constants"}                                        -> the core's constants
//   {"op": "encode", seq, mono_ns, age_ms, v_mms, gear}        -> {"hex"}: v_mms and gear null for an absent slot
//   {"op": "sender", "events": [...]}                          -> {"out": [...], "counts": [speed, gear, malformed, unstamped]}
//       ["empty", wall, mono]                                 -> no reply: the socket held no frame then; the first event
//       ["frame", id, data hex, stamp or null, wall, mono]     -> "speed" | "gear" | "malformed" | "unstamped"
//       ["send", mono]                                         -> the datagram in hex
// `--sources` prints the digest of the sources it was built from. Exit status 0 once stdin ends; 2 on a line that is not
// one of these.
#include <algorithm>
#include <cstdio>
#include <cstring>
#include <iostream>
#include <optional>
#include <string>

#include "clbackup_core.hpp"
#include "sdvcpp/json.hpp"

#ifndef SDVCPP_SOURCES
#error "SDVCPP_SOURCES names the sources digest (build_image.py passes it)"
#endif

namespace cb = sdv::clbackup;
using sdv::json::Value;

namespace {

struct Bad {};

std::int64_t num(const Value* v) {
    if (v == nullptr || !v->is_int()) throw Bad();
    return v->i;
}

std::optional<std::int64_t> slot(const Value* v) {
    if (v != nullptr && v->is_null()) return std::nullopt;
    return num(v);
}

std::string hex(const cb::Datagram& d) {
    static const char digits[] = "0123456789abcdef";
    std::string out;
    for (std::uint8_t b : d) {
        out += digits[b >> 4];
        out += digits[b & 15];
    }
    return out;
}

cb::Frame frame(const Value& e) {
    auto nib = [](char c) { return c <= '9' ? c - '0' : c - 'a' + 10; };
    if (e.a.size() != 6 || !e.a[2].is_string() || e.a[2].s.size() % 2 != 0) throw Bad();
    const std::string& h = e.a[2].s;
    cb::Frame f;
    f.id = static_cast<std::uint32_t>(num(&e.a[1]));
    f.len = h.size() / 2;
    for (std::size_t k = 0; k < std::min(f.len, cb::CAN_LENGTH); k++)
        f.data[k] = static_cast<std::uint8_t>(nib(h[2 * k]) * 16 + nib(h[2 * k + 1]));
    f.stamp_wall_ns = slot(&e.a[3]);
    return f;
}

const char* word(cb::Taken t) {
    switch (t) {
    case cb::Taken::Speed: return "speed";
    case cb::Taken::Gear: return "gear";
    case cb::Taken::Malformed: return "malformed";
    case cb::Taken::Unstamped: return "unstamped";
    }
    throw Bad();
}

bool clocks(const Value& e) { return e.is_array() && e.a.size() == 3 && e.a[0].s == "empty"; }

Value sender(const Value& c) {
    const Value* events = c.get("events");
    if (events == nullptr || !events->is_array()) throw Bad();
    if (events->a.empty() || !clocks(events->a[0])) throw Bad();
    cb::Core core(num(&events->a[0].a[1]), num(&events->a[0].a[2]));
    Value out = Value::array(), counts = Value::array(), r = Value::object();
    for (const Value& e : events->a) {
        if (!e.is_array() || e.a.empty()) throw Bad();
        if (e.a[0].s == "frame") out.push(Value::string(word(core.frame(frame(e), num(&e.a[4]), num(&e.a[5])))));
        else if (e.a[0].s == "send" && e.a.size() == 2) out.push(Value::string(hex(core.datagram(num(&e.a[1])))));
        else if (clocks(e)) core.empty(num(&e.a[1]), num(&e.a[2]));
        else throw Bad();
    }
    const cb::Counts& n = core.counts();
    for (std::uint64_t x : {n.speed, n.gear, n.malformed, n.unstamped}) counts.push(Value::integer(static_cast<std::int64_t>(x)));
    r.set("out", out);
    r.set("counts", counts);
    return r;
}

Value reply(const Value& c) {
    const Value* op = c.get("op");
    Value r = Value::object();
    if (op == nullptr) throw Bad();
    if (op->s == "sender") return sender(c);
    if (op->s == "encode") {
        const std::optional<std::int64_t> v = slot(c.get("v_mms")), g = slot(c.get("gear"));
        std::optional<std::int32_t> v_mms;
        std::optional<std::int8_t> gear;
        if (v) v_mms = static_cast<std::int32_t>(*v);
        if (g) gear = static_cast<std::int8_t>(*g);
        const cb::Datagram d = cb::encode(static_cast<std::uint64_t>(num(c.get("seq"))), static_cast<std::uint64_t>(num(c.get("mono_ns"))),
                                          num(c.get("age_ms")), v_mms, gear);
        r.set("hex", Value::string(hex(d)));
        return r;
    }
    if (op->s != "constants") throw Bad();
    r.set("speed_id", Value::integer(cb::SPEED_ID));
    r.set("gear_id", Value::integer(cb::GEAR_ID));
    r.set("can_length", Value::integer(cb::CAN_LENGTH));
    r.set("speed_offset", Value::integer(cb::SPEED_OFFSET));
    r.set("gear_offset", Value::integer(cb::GEAR_OFFSET));
    r.set("mms_per_raw", Value::integer(cb::MMS_PER_RAW));
    r.set("age_max_ms", Value::integer(cb::AGE_MAX_MS));
    r.set("tick_ms", Value::integer(cb::TICK_MS));
    r.set("port", Value::integer(cb::PORT));
    r.set("bytes", Value::integer(cb::BYTES));
    return r;
}

}  // namespace

int main(int argc, char** argv) {
    if (argc == 2 && std::strcmp(argv[1], "--sources") == 0) {
        std::printf("%s\n", SDVCPP_SOURCES);
        return 0;
    }
    if (argc != 1) {
        std::fprintf(stderr, "usage: clbackup_vectors [--sources] < cases.jsonl\n");
        return 2;
    }
    std::string line;
    while (std::getline(std::cin, line)) {
        Value c;
        std::string err;
        if (!sdv::json::parse(line, c, err) || !c.is_object()) {
            std::fprintf(stderr, "clbackup_vectors: a case that is not a JSON object: %s\n", err.c_str());
            return 2;
        }
        try {
            std::printf("%s\n", sdv::json::dump(reply(c)).c_str());
        } catch (const Bad&) {
            std::fprintf(stderr, "clbackup_vectors: a case this driver does not take\n");
            return 2;
        }
    }
    return 0;
}
