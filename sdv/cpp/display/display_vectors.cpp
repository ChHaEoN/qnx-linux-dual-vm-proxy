// display_vectors.cpp -- the tests' driver of telemetry.cpp, record.cpp, cockpit.cpp and pi4.cpp (sdv/cpp/display). Not deployed.
//
// One JSON object a line in, one out:
//   {"op":"new"}                                              {}
//   {"op":"ingest","hex":BYTES,"now":S,"mono":S}               {"r":CODE}
//   {"op":"snapshot","now":S,"mono":S}                         {"status":N,"body":TEXT}
//   {"op":"record","seq":N,"read_ns":N,"alive":[WHO,...],"points":[P,...]}   {"record":TEXT}
//   {"op":"mode","now_ns":N,"engagement":P,"level":P}          {"mode":[WORD,TS_NS] or null}
//   {"op":"pi5","report":PATH,"now_ns":N}                      {"alive":B}
//   {"op":"sign","hex":BYTES}                                  {"sign":0 none, 1 no picture, 2 a picture}
// where P is null (no value) or [KIND,VALUE,TS_NS or null], KIND "float", "double", "int32", "uint32", "bool" or "nan".
// WHO is "pi5", "pi4", "cluster", "no-picture" or "no-pi4". The points are record.hpp's, in its order, and one left out has no value.
#include <cmath>
#include <cstdio>
#include <cstring>
#include <iostream>
#include <string>

#include "cockpit.hpp"
#include "pi4.hpp"
#include "record.hpp"
#include "telemetry.hpp"

using namespace sdv;
using json::Value;

namespace {

double num(const Value& v) { return v.is_int() ? static_cast<double>(v.i) : v.f; }

std::string unhex(const std::string& h) {
    std::string out;
    for (std::size_t k = 0; k + 1 < h.size(); k += 2) out += static_cast<char>(std::stoi(h.substr(k, 2), nullptr, 16));
    return out;
}

kuksa::Datapoint point_of(const Value& p) {
    kuksa::Datapoint dp;
    if (p.is_null()) return dp;
    const std::string& kind = p.a.at(0).s;
    if (kind == "int32") {
        dp.value.kind = kuksa::Value::Kind::Int32;
        dp.value.i = p.a.at(1).i;
    } else if (kind == "uint32") {
        dp.value.kind = kuksa::Value::Kind::Uint32;
        dp.value.u = static_cast<std::uint64_t>(p.a.at(1).i);
    } else if (kind == "bool") {
        dp.value.kind = kuksa::Value::Kind::Bool;
        dp.value.b = p.a.at(1).b;
    } else {
        dp.value.kind = kind == "double" ? kuksa::Value::Kind::Double : kuksa::Value::Kind::Float;
        dp.value.d = kind == "nan" ? std::nan("") : num(p.a.at(1));
    }
    dp.has_ts = !p.a.at(2).is_null();
    if (dp.has_ts) dp.ts_ns = p.a.at(2).i;
    return dp;
}

display::Points points_of(const Value& in) {
    display::Points out;
    for (std::size_t k = 0; k < in.a.size(); ++k) out.at(k) = point_of(in.a[k]);
    return out;
}

}  // namespace

int main(int argc, char** argv) {
    if (argc == 2 && std::strcmp(argv[1], "--sources") == 0) {
        std::printf("%s\n", SDVCPP_SOURCES);
        return 0;
    }
    display::Telemetry telemetry;
    std::string line;
    while (std::getline(std::cin, line)) {
        Value in, out = Value::object();
        std::string err;
        if (!json::parse(line, in, err)) {
            std::fprintf(stderr, "display_vectors: %s\n", err.c_str());
            return 2;
        }
        const std::string op = in.get("op")->s;
        if (op == "new") {
            telemetry = display::Telemetry();
        } else if (op == "ingest") {
            out.set("r", Value::string(telemetry.ingest(unhex(in.get("hex")->s), num(*in.get("now")), num(*in.get("mono")))));
        } else if (op == "snapshot") {
            const auto got = telemetry.snapshot(num(*in.get("mono")), num(*in.get("now")));
            out.set("status", Value::integer(got.first));
            out.set("body", Value::string(json::dump(got.second)));
        } else if (op == "record") {
            display::Alive alive;
            for (const Value& who : in.get("alive")->a) (who.s == "pi5" ? alive.pi5 : who.s == "pi4" ? alive.pi4 : who.s == "cluster" ? alive.cluster : who.s == "no-pi4" ? alive.no_pi4 : alive.no_picture) = true;
            out.set("record", Value::string(display::make_record(points_of(*in.get("points")), alive, in.get("seq")->i, in.get("read_ns")->i)));
        } else if (op == "mode") {
            const auto mode = display::mode_of(point_of(*in.get("engagement")), point_of(*in.get("level")), in.get("now_ns")->i);
            Value got;
            if (mode) {
                got = Value::array();
                got.push(Value::string(mode->first));
                got.push(Value::integer(mode->second));
            }
            out.set("mode", got);
        } else if (op == "sign") {
            const std::string d = unhex(in.get("hex")->s);
            out.set("sign", Value::integer(static_cast<int>(display::sign_of(reinterpret_cast<const unsigned char*>(d.data()), d.size()))));
        } else if (op == "pi5") {
            out.set("alive", Value::boolean(display::pi5_alive(in.get("report")->s, in.get("now_ns")->i)));
        }
        std::printf("%s\n", json::dump(out).c_str());
        std::fflush(stdout);
    }
    return 0;
}
