// scene_vectors.cpp -- the vector driver of scene_core's pack reader and encoder (sdv/cpp/scene; CL-Q2).
//
// One JSON object per line on stdin, one JSON reply per line on stdout, in order: tests/test_sdv_scene.py holds each reply
// to sdv/cluster's vector files and Python references. It is never deployed. Each case names an op:
//   pack {hex}                  -> {result}: the text clmap.py's result_line gives for these bytes
//   encode {the values below}   -> {hex}: the frame cut to fit max_bytes (the wire's when absent), then encoded
//   map-id {sha256}             -> {id}
//   route-id {key, lanes}       -> {id}         key in hex
// encode's values, each but seq and mono optional: seq, mono (hex), sim, cut, map, route, limit, arrival, street (hex),
// pose [x, y, heading, speed, yaw, age], turn [type, dm], remaining [dm, s, age], path [age, [[x, y], ...]],
// objects [age, [[class, x, y, heading, length, width, height], ...]], extra [[type, count, body in hex, age], ...].
// `--sources` prints the digest of the sources it was built from. Exit status 0 once stdin ends; 2 on any other line.
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <iostream>
#include <string>
#include <vector>

#include "scene_core.hpp"
#include "sdvcpp/json.hpp"

#ifndef SDVCPP_SOURCES
#error "SDVCPP_SOURCES names the sources digest (build_image.py passes it)"
#endif

namespace {

namespace scene = sdv::scene;
using sdv::json::Value;

std::string unhex(const std::string& h) {
    std::string out;
    for (std::size_t i = 0; i + 1 < h.size(); i += 2) out += static_cast<char>(std::stoi(h.substr(i, 2), nullptr, 16));
    return out;
}

std::string hex(const std::string& b) {
    static const char* const digits = "0123456789abcdef";
    std::string out;
    for (const char c : b) {
        out += digits[static_cast<unsigned char>(c) >> 4];
        out += digits[static_cast<unsigned char>(c) & 15];
    }
    return out;
}

// a list's items joined by commas, "-" for none
template <class T, class F>
std::string joined(const T& list, F text) {
    std::string out;
    for (const auto& x : list) out += (out.empty() ? "" : ",") + text(x);
    return out.empty() ? "-" : out;
}

template <class... N>
std::string colons(std::int64_t first, N... rest) {
    std::string out = std::to_string(first);
    ((out += ":" + std::to_string(static_cast<std::int64_t>(rest))), ...);
    return out;
}

std::string pack_line(const std::string& bytes) {
    scene::Pack p;
    const int refusal = scene::open_pack(bytes, p);
    if (refusal != 0) return "drop\t" + std::to_string(refusal);
    char id[16];
    std::snprintf(id, sizeof id, "%08x", static_cast<unsigned>(p.map_id));
    std::string out = std::string("ok\t") + id;
    for (const std::size_t n : {std::size_t{p.length}, p.lines.size(), p.points.size(), p.lanes.size(), p.succs.size(),
                                p.buildings.size(), p.text.size(), std::size_t{p.credit_len}})
        out += "\t" + std::to_string(n);
    out += "\t" + joined(p.lines, [](const scene::Line& l) { return colons(l.first, l.count, l.kind); });
    out += "\t" + joined(p.buildings, [](const scene::Building& h) { return colons(h.first, h.count, h.height_dm); });
    out += "\t" + joined(p.lanes, [](const scene::Lane& l) {
        return colons(l.id, l.first, l.count, l.turn, l.limit, l.length_cm, l.name_off, l.name_len, l.first_succ, l.succ_count);
    });
    out += "\t" + joined(p.succs, [](std::uint32_t s) { return std::to_string(s); });
    out += "\t" + joined(p.points, [](const auto& q) { return colons(q.first, q.second); });
    out += "\t" + hex(p.text.substr(0, p.credit_len));
    out += "\t" + joined(p.lanes, [&p](const scene::Lane& l) {
        return l.name_len == 0 ? std::string("-") : hex(p.text.substr(l.name_off, l.name_len));
    });
    return out;
}

template <class T>
T at(const Value& list, std::size_t i) {
    return static_cast<T>(list.a.at(i).i);
}

scene::Frame frame_of(const Value& c) {
    scene::Frame f;
    f.seq = std::stoull(c.get("seq")->s, nullptr, 16);
    f.mono_ns = std::stoull(c.get("mono")->s, nullptr, 16);
    if (const Value* v = c.get("sim")) f.simulated = v->b;
    if (const Value* v = c.get("cut")) f.cut = v->b;
    if (const Value* v = c.get("map")) f.map_id = static_cast<std::uint32_t>(v->i);
    if (const Value* v = c.get("route")) f.route_id = static_cast<std::uint32_t>(v->i);
    if (const Value* v = c.get("limit")) f.limit = static_cast<std::uint8_t>(v->i);
    if (const Value* v = c.get("arrival")) f.arrival = static_cast<std::uint16_t>(v->i);
    if (const Value* v = c.get("street")) f.street = unhex(v->s);
    if (const Value* v = c.get("pose"))
        f.pose = scene::WirePose{at<std::int32_t>(*v, 0), at<std::int32_t>(*v, 1), at<std::uint16_t>(*v, 2),
                                 at<std::int16_t>(*v, 3), at<std::int16_t>(*v, 4), at<std::uint16_t>(*v, 5)};
    if (const Value* v = c.get("turn")) f.turn = scene::WireTurn{at<std::uint8_t>(*v, 0), at<std::uint32_t>(*v, 1)};
    if (const Value* v = c.get("remaining"))
        f.remaining = scene::WireRemaining{at<std::uint32_t>(*v, 0), at<std::uint32_t>(*v, 1), at<std::uint16_t>(*v, 2)};
    if (const Value* v = c.get("path")) {
        f.path = scene::WirePath{at<std::uint16_t>(*v, 0), {}};
        for (const Value& p : v->a.at(1).a) f.path->points.emplace_back(at<std::int16_t>(p, 0), at<std::int16_t>(p, 1));
    }
    if (const Value* v = c.get("objects")) {
        f.objects = scene::WireObjects{at<std::uint16_t>(*v, 0), {}};
        for (const Value& o : v->a.at(1).a)
            f.objects->items.push_back(scene::WireObject{at<std::uint8_t>(o, 0), at<std::int16_t>(o, 1), at<std::int16_t>(o, 2),
                                                         at<std::uint16_t>(o, 3), at<std::uint8_t>(o, 4), at<std::uint8_t>(o, 5),
                                                         at<std::uint8_t>(o, 6)});
    }
    if (const Value* v = c.get("extra"))
        for (const Value& s : v->a)
            f.extra.push_back(scene::WireSection{at<std::uint8_t>(s, 0), at<std::uint8_t>(s, 1), at<std::uint16_t>(s, 3),
                                                 unhex(s.a.at(2).s)});
    return f;
}

bool one(const Value& c, Value& reply) {
    const Value* op = c.get("op");
    if (op == nullptr) return false;
    if (op->s == "pack") {
        reply.set("result", Value::string(pack_line(unhex(c.get("hex")->s))));
    } else if (op->s == "encode") {
        scene::Frame f = frame_of(c);
        const Value* most = c.get("max_bytes");
        scene::cut_to_fit(f, most != nullptr ? static_cast<std::size_t>(most->i) : scene::MAX_BYTES);
        reply.set("hex", Value::string(hex(scene::encode(f))));
    } else if (op->s == "map-id") {
        reply.set("id", Value::integer(scene::map_id_of(c.get("sha256")->s)));
    } else if (op->s == "route-id") {
        std::vector<std::int64_t> lanes;
        for (const Value& v : c.get("lanes")->a) lanes.push_back(v.i);
        reply.set("id", Value::integer(scene::route_id_of(unhex(c.get("key")->s), lanes)));
    } else {
        return false;
    }
    return true;
}

}  // namespace

int main(int argc, char** argv) {
    if (argc == 2 && std::strcmp(argv[1], "--sources") == 0) {
        std::printf("%s\n", SDVCPP_SOURCES);
        return 0;
    }
    if (argc != 1) {
        std::fprintf(stderr, "usage: scene_vectors [--sources] < cases.jsonl\n");
        return 2;
    }
    sdv::json::Limits limits;
    limits.max_bytes = std::size_t{4} << 20;
    std::string line;
    while (std::getline(std::cin, line)) {
        Value c, reply = Value::object();
        std::string err;
        if (!sdv::json::parse(line, c, err, limits) || !c.is_object() || !one(c, reply)) {
            std::fprintf(stderr, "scene_vectors: a line that is no case\n");
            return 2;
        }
        std::printf("%s\n", sdv::json::dump(reply).c_str());
    }
    return 0;
}
