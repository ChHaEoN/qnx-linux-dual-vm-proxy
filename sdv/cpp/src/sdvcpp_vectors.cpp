// sdvcpp_vectors.cpp -- the vector driver of the C++ base (sdv/cpp).
//
// One JSON object per line on stdin, one JSON reply per line on stdout, in order: tests/test_sdv_cpp_base.py drives the
// library through it and holds each reply to the Python the library ports (json, hashlib, vhal_form, vhal_orin) or to its
// own rule. Each case names an op:
//   json {text | text_hex, max_bytes, sort_keys}      -> {ok, out} | {ok: false, error}
//   sha256 {hex}                                      -> {sha256}
//   serial-kind {serial}                              -> {kind} | {refused}
//   read {path, max}                                  -> {ok, sha256, size} | {ok: false, error}
//   flock {path}                                      -> {taken} | {error}
//   log {path, records}                               -> {ok} | {ok: false, error}
//   json-string {hex}                                 -> {out}: json::dump of a string holding those bytes
//   run {argv, env?, stdin_hex?, timeout_s, merge_stderr?, max_output?, cwd?} -> {status, code, stdout_hex, stderr_hex,
//                                                                                truncated, errno?}
//   route-device {ip, addr, sys_net}                  -> {dev} | {refused}
//   find-server {docker}                              -> {found} | {refused} | {error}
//   listeners {proc_root, port}                       -> {listeners}
//   server-argv {docker, image_id, nonce, uid, gid, home, cpuset} -> {argv} | {error}
//   kuksa-get {target, path, timeout_s}               -> {ok, value, has_ts, ts_ns} | {ok: false, code, message}
//   kuksa-subscribe {target, paths, count, timeout_s} -> {ok, updates} | {ok: false, code, message}
//   kuksa-publish {target, path, value, ts_ns?, timeout_s} -> {ok} | {ok: false, code, message}
//   kuksa-channel {target}                            -> {channel}: the channel's gRPC target, null when refused
//   kuksa-token {target}                              -> {problem, sent}: token_problem, and whether a call carries one
//   clock {sleep_ns}                                  -> {kind, mono0, wall0, mono1, wall1}
// `--sources` prints the digest of the sources it was built from. Exit status 0 once stdin ends; 2 on a line that is not a
// JSON object (the -test variant also stops with 2 when its clock has no control socket).
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <iostream>
#include <optional>
#include <string>
#include <vector>

#include "sdvcpp/clock.hpp"
#include "sdvcpp/fs.hpp"
#include "sdvcpp/json.hpp"
#include "sdvcpp/kuksa.hpp"
#include "sdvcpp/run.hpp"
#include "sdvcpp/sha256.hpp"
#include "sdvcpp/vhal.hpp"

#ifndef SDVCPP_SOURCES
#error "SDVCPP_SOURCES names the sources digest (build_image.py passes it)"
#endif

using sdv::json::Value;

namespace {

std::string hex(const std::string& b) {
    static const char H[] = "0123456789abcdef";
    std::string out;
    for (unsigned char c : b) {
        out += H[c >> 4];
        out += H[c & 0xF];
    }
    return out;
}

std::string unhex(const std::string& h) {
    auto nib = [](char c) { return c <= '9' ? c - '0' : (c | 0x20) - 'a' + 10; };
    std::string out;
    for (std::size_t k = 0; k + 1 < h.size(); k += 2) out += static_cast<char>(nib(h[k]) * 16 + nib(h[k + 1]));
    return out;
}

const std::string& str(const Value& c, const char* key) {
    static const std::string empty;
    const Value* v = c.get(key);
    return v != nullptr && v->is_string() ? v->s : empty;
}

double num(const Value& c, const char* key, double dflt) {
    const Value* v = c.get(key);
    if (v == nullptr) return dflt;
    return v->is_int() ? static_cast<double>(v->i) : v->is_float() ? v->f : dflt;
}

std::int64_t integer(const Value& c, const char* key, std::int64_t dflt) {
    const Value* v = c.get(key);
    return v != nullptr && v->is_int() ? v->i : dflt;
}

bool flag(const Value& c, const char* key) {
    const Value* v = c.get(key);
    return v != nullptr && v->is_bool() && v->b;
}

std::vector<std::string> strings(const Value& c, const char* key) {
    std::vector<std::string> out;
    const Value* v = c.get(key);
    if (v != nullptr && v->is_array())
        for (const auto& x : v->a)
            if (x.is_string()) out.push_back(x.s);
    return out;
}

Value value_json(const sdv::kuksa::Value& v) {
    using K = sdv::kuksa::Value::Kind;
    if (v.kind == K::None) return Value::null();
    Value o = Value::object();
    switch (v.kind) {
        case K::String: o.set("string", Value::string(v.s)); break;
        case K::Bool: o.set("bool", Value::boolean(v.b)); break;
        case K::Int32: case K::Int64: o.set(sdv::kuksa::kind_name(v.kind), Value::integer(v.i)); break;
        case K::Uint32: case K::Uint64:
            o.set(sdv::kuksa::kind_name(v.kind), v.u <= static_cast<std::uint64_t>(INT64_MAX)
                                                    ? Value::integer(static_cast<std::int64_t>(v.u))
                                                    : Value::string(std::to_string(v.u)));
            break;
        case K::Float: case K::Double: o.set(sdv::kuksa::kind_name(v.kind), Value::number(v.d)); break;
        default: o.set("unsupported", Value::null()); break;
    }
    return o;
}

bool value_from_json(const Value* j, sdv::kuksa::Value& v) {
    using K = sdv::kuksa::Value::Kind;
    if (j == nullptr || !j->is_object() || j->o.size() != 1) return false;
    const std::string& k = j->o[0].first;
    const Value& x = j->o[0].second;
    if (k == "string" && x.is_string()) { v.kind = K::String; v.s = x.s; return true; }
    if (k == "bool" && x.is_bool()) { v.kind = K::Bool; v.b = x.b; return true; }
    if ((k == "int32" || k == "int64") && x.is_int()) { v.kind = k == "int32" ? K::Int32 : K::Int64; v.i = x.i; return true; }
    if ((k == "uint32" || k == "uint64") && x.is_int() && x.i >= 0) {
        v.kind = k == "uint32" ? K::Uint32 : K::Uint64;
        v.u = static_cast<std::uint64_t>(x.i);
        return true;
    }
    if ((k == "float" || k == "double") && (x.is_float() || x.is_int())) {
        v.kind = k == "float" ? K::Float : K::Double;
        v.d = x.is_float() ? x.f : static_cast<double>(x.i);
        return true;
    }
    return false;
}

Value failed(const sdv::kuksa::Status& s) {
    Value r = Value::object();
    r.set("ok", Value::boolean(false));
    r.set("code", Value::integer(s.code));
    r.set("message", Value::string(s.message));
    return r;
}

Value one(const Value& c) {
    Value r = Value::object();
    const std::string& op = str(c, "op");
    if (op == "json") {
        std::string text = c.get("text_hex") != nullptr ? unhex(str(c, "text_hex")) : str(c, "text");
        sdv::json::Limits lim;
        lim.max_bytes = static_cast<std::size_t>(integer(c, "max_bytes", 1 << 20));
        Value doc;
        std::string err;
        if (sdv::json::parse(text, doc, err, lim)) {
            r.set("ok", Value::boolean(true));
            r.set("out", Value::string(sdv::json::dump(doc, flag(c, "sort_keys"))));
        } else {
            r.set("ok", Value::boolean(false));
            r.set("error", Value::string(err));
        }
    } else if (op == "json-string") {
        r.set("out", Value::string(sdv::json::dump(Value::string(unhex(str(c, "hex"))))));
    } else if (op == "sha256") {
        r.set("sha256", Value::string(sdv::sha256_hex(unhex(str(c, "hex")))));
    } else if (op == "serial-kind") {
        sdv::vhal::SerialKind k;
        std::string refused;
        if (sdv::vhal::serial_kind(str(c, "serial"), k, refused)) r.set("kind", Value::string(sdv::vhal::serial_kind_name(k)));
        else r.set("refused", Value::string(refused));
    } else if (op == "read") {
        std::string data;
        auto e = sdv::fs::read_regular(str(c, "path"), static_cast<std::size_t>(integer(c, "max", 0)), data);
        r.set("ok", Value::boolean(e == sdv::fs::ReadError::None));
        if (e == sdv::fs::ReadError::None) {
            r.set("sha256", Value::string(sdv::sha256_hex(data)));
            r.set("size", Value::integer(static_cast<std::int64_t>(data.size())));
        } else {
            r.set("error", Value::string(sdv::fs::read_error_name(e)));
        }
    } else if (op == "flock") {
        sdv::fs::Lock lock;
        switch (lock.take(str(c, "path"))) {
            case sdv::fs::Lock::Got::Taken: r.set("taken", Value::boolean(true)); break;
            case sdv::fs::Lock::Got::Held: r.set("taken", Value::boolean(false)); break;
            case sdv::fs::Lock::Got::Link: r.set("error", Value::string("link")); break;
            case sdv::fs::Lock::Got::Error: r.set("error", Value::string("io")); break;
        }
    } else if (op == "log") {
        const Value* recs = c.get("records");
        std::string err;
        bool ok = recs != nullptr && recs->is_array();
        if (ok)
            for (const auto& rec : recs->a)
                if (!(ok = sdv::fs::append_jsonl(str(c, "path"), rec, err))) break;
        r.set("ok", Value::boolean(ok));
        if (!ok) r.set("error", Value::string(err.empty() ? "records" : err));
    } else if (op == "run") {
        sdv::run::Options o;
        o.argv = strings(c, "argv");
        if (c.get("env") != nullptr) o.env = strings(c, "env");
        o.stdin_bytes = unhex(str(c, "stdin_hex"));
        o.timeout_s = num(c, "timeout_s", 30.0);
        o.merge_stderr = flag(c, "merge_stderr");
        if (c.get("max_output") != nullptr) o.max_output = static_cast<std::size_t>(integer(c, "max_output", 0));
        if (c.get("cwd") != nullptr) o.cwd = str(c, "cwd");
        sdv::run::Result res = sdv::run::run(o);
        r.set("status", Value::string(sdv::run::how_name(res.how)));
        r.set("code", Value::integer(res.code));
        r.set("stdout_hex", Value::string(hex(res.out)));
        r.set("stderr_hex", Value::string(hex(res.err)));
        r.set("truncated", Value::boolean(res.truncated));
        if (res.how == sdv::run::Result::How::SpawnFailed) r.set("errno", Value::string(sdv::run::errno_name(res.spawn_errno)));
    } else if (op == "route-device") {
        std::string dev, refused;
        if (sdv::vhal::route_device(sdv::vhal::run_query, str(c, "ip"), str(c, "addr"), str(c, "sys_net"), dev, refused))
            r.set("dev", Value::string(dev));
        else
            r.set("refused", Value::string(refused));
    } else if (op == "find-server") {
        std::optional<sdv::vhal::Server> found;
        std::string text;
        switch (sdv::vhal::find_server(sdv::vhal::run_query, str(c, "docker"), found, text)) {
            case sdv::vhal::Query::Ok:
                if (found) {
                    Value a = Value::array();
                    a.push(Value::string(found->id));
                    a.push(Value::string(found->state));
                    a.push(Value::string(found->image));
                    r.set("found", a);
                } else {
                    r.set("found", Value::null());
                }
                break;
            case sdv::vhal::Query::Refused: r.set("refused", Value::string(text)); break;
            case sdv::vhal::Query::Failed: r.set("error", Value::string(text)); break;
        }
    } else if (op == "listeners") {
        Value a = Value::array();
        for (const auto& l : sdv::vhal::listeners(str(c, "proc_root"), integer(c, "port", -1))) {
            Value x = Value::array();
            x.push(Value::string(l.first));
            x.push(Value::boolean(l.second));
            a.push(x);
        }
        r.set("listeners", a);
    } else if (op == "server-argv") {
        std::vector<std::string> argv;
        std::string err;
        if (sdv::vhal::server_argv(str(c, "docker"), str(c, "image_id"), str(c, "nonce"), integer(c, "uid", 0), integer(c, "gid", 0),
                                   str(c, "home"), str(c, "cpuset"), argv, err)) {
            Value a = Value::array();
            for (const auto& w : argv) a.push(Value::string(w));
            r.set("argv", a);
        } else {
            r.set("error", Value::string(err));
        }
    } else if (op == "kuksa-get") {
        sdv::kuksa::Client client(str(c, "target"));
        sdv::kuksa::Datapoint dp;
        sdv::kuksa::Status s = client.get_value(str(c, "path"), num(c, "timeout_s", 10.0), dp);
        if (!s.ok()) return failed(s);
        r.set("ok", Value::boolean(true));
        r.set("value", value_json(dp.value));
        r.set("has_ts", Value::boolean(dp.has_ts));
        r.set("ts_ns", Value::integer(dp.ts_ns));
    } else if (op == "kuksa-subscribe") {
        sdv::kuksa::Client client(str(c, "target"));
        std::int64_t want = integer(c, "count", 1);
        Value updates = Value::array();
        sdv::kuksa::Status s = client.subscribe(strings(c, "paths"), num(c, "timeout_s", 10.0),
                                                [&](const std::vector<sdv::kuksa::Entry>& entries) {
            Value u = Value::array();
            for (const auto& e : entries) {
                Value x = Value::array();
                x.push(Value::string(e.path));
                x.push(value_json(e.dp.value));
                x.push(Value::integer(e.dp.ts_ns));
                u.push(x);
            }
            updates.push(u);
            return static_cast<std::int64_t>(updates.a.size()) < want;
        });
        if (!s.ok()) return failed(s);
        r.set("ok", Value::boolean(true));
        r.set("updates", updates);
    } else if (op == "kuksa-publish") {
        sdv::kuksa::Client client(str(c, "target"));
        sdv::kuksa::Value v;
        if (!value_from_json(c.get("value"), v)) return failed(sdv::kuksa::Status{3, "the value is not {kind: value}"});
        std::int64_t ts = integer(c, "ts_ns", 0);
        sdv::kuksa::Status s = client.publish_value(str(c, "path"), v, c.get("ts_ns") != nullptr ? &ts : nullptr,
                                                    num(c, "timeout_s", 10.0));
        if (!s.ok()) return failed(s);
        r.set("ok", Value::boolean(true));
    } else if (op == "kuksa-channel") {
        std::string ch = sdv::kuksa::channel_target(str(c, "target"));
        r.set("channel", ch.empty() ? Value::null() : Value::string(ch));
    } else if (op == "kuksa-token") {
        r.set("problem", Value::string(sdv::kuksa::token_problem(str(c, "target"))));
        r.set("sent", Value::boolean(!sdv::kuksa::bearer(str(c, "target")).empty()));
    } else if (op == "clock") {
        std::int64_t mono0 = sdv::clock::mono_ns();
        std::int64_t wall0 = sdv::clock::wall_ns();
        sdv::clock::sleep_ns(integer(c, "sleep_ns", 0));
        std::int64_t mono1 = sdv::clock::mono_ns();
        std::int64_t wall1 = sdv::clock::wall_ns();
        r.set("kind", Value::string(sdv::clock::kind()));
        r.set("mono0", Value::integer(mono0));
        r.set("wall0", Value::integer(wall0));
        r.set("mono1", Value::integer(mono1));
        r.set("wall1", Value::integer(wall1));
    } else {
        r.set("error", Value::string("unknown op"));
    }
    return r;
}

}  // namespace

int main(int argc, char** argv) {
    if (argc == 2 && std::strcmp(argv[1], "--sources") == 0) {
        std::printf("%s\n", SDVCPP_SOURCES);
        return 0;
    }
    if (argc != 1) {
        std::fprintf(stderr, "usage: sdvcpp_vectors [--sources] < cases.jsonl\n");
        return 2;
    }
    sdv::clock::init();
    std::string line;
    sdv::json::Limits lim;
    lim.max_bytes = 64u << 20;
    while (std::getline(std::cin, line)) {
        Value c;
        std::string err;
        if (!sdv::json::parse(line, c, err, lim) || !c.is_object()) {
            std::fprintf(stderr, "sdvcpp_vectors: a case that is not a JSON object: %s\n", err.c_str());
            return 2;
        }
        std::string out = sdv::json::dump(one(c)) + "\n";
        std::fwrite(out.data(), 1, out.size(), stdout);
        std::fflush(stdout);
    }
    return 0;
}
