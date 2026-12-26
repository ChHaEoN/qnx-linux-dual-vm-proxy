// appstatus_vectors.cpp -- the vector driver of sdv-app-status's core (sdv/cpp/appstatus).
//
// One JSON object per line on stdin, one JSON reply per line on stdout, in order: tests/test_sdv_aaos_app_status.py runs
// AP3's cases of app_status.py's functions through it and holds each reply to the Python's (a value, or the Refused text).
// It is never deployed. Each case names an op:
//   constants                                  -> the constants of app_status.py the core holds
//   value-ok {key, value}                      -> {ok}
//   device-word {word}                         -> {word} | {refused}
//   read-status {path}                         -> {status: [[key, value], ...]} | {none: true} | {refused}
//   read-app {path}                            -> {app: [[key, value], ...]} | {refused}
//   read-wish {path}                           -> {wish: [[key, value], ...]} | {none: true}      path: the report's
//   read-link {path}                           -> {link} | {none: true} | {refused}
//   broadcast-argv {adb, serial, pairs}        -> {argv} | {refused}      pairs: [[key, value or null], ...]
//   completion-code {out_hex}                  -> {code}: the first completion line's code, null when none
// `--sources` prints the digest of the sources it was built from. Exit status 0 once stdin ends; 2 on a line that is not a
// JSON object or names no op this driver has.
#include <cstdio>
#include <cstring>
#include <iostream>
#include <optional>
#include <string>
#include <vector>

#include "appstatus_core.hpp"
#include "sdvcpp/json.hpp"

#ifndef SDVCPP_SOURCES
#error "SDVCPP_SOURCES names the sources digest (build_image.py passes it)"
#endif

namespace as = sdv::appstatus;
using sdv::json::Value;

namespace {

const std::string& str(const Value& c, const char* key) {
    static const std::string empty;
    const Value* v = c.get(key);
    return v != nullptr && v->is_string() ? v->s : empty;
}

Value strings(const std::vector<std::string>& xs) {
    Value a = Value::array();
    for (const auto& x : xs) a.push(Value::string(x));
    return a;
}

Value text(const as::Text& t) { return t ? Value::string(*t) : Value::null(); }

std::string unhex(const std::string& h) {
    auto nib = [](char c) { return c <= '9' ? c - '0' : (c | 0x20) - 'a' + 10; };
    std::string out;
    for (std::size_t k = 0; k + 1 < h.size(); k += 2) out += static_cast<char>(nib(h[k]) * 16 + nib(h[k + 1]));
    return out;
}

Value refused(const as::Refused& e) {
    Value r = Value::object();
    r.set("refused", Value::string(e.what()));
    return r;
}

Value constants() {
    Value r = Value::object();
    r.set("PACKAGE", Value::string(as::PACKAGE));
    r.set("COMPONENT", Value::string(as::COMPONENT));
    r.set("ACTION", Value::string(as::ACTION));
    r.set("OTA_KEYS", strings(as::OTA_KEYS));
    r.set("LINK_KEY", Value::string(as::LINK_KEY));
    r.set("KEYS", strings(as::KEYS));
    r.set("RESULTS", strings(as::RESULTS));
    r.set("LINKS", strings(as::LINKS));
    r.set("APP_KEYS", strings(as::APP_KEYS));
    r.set("APP_STATES", strings(as::APP_STATES));
    r.set("APP_NOT_KNOWN", Value::string(as::APP_NOT_KNOWN));
    r.set("WISH_KEYS", strings(as::WISH_KEYS));
    r.set("WISH_FILE", Value::string(as::WISH_FILE));
    r.set("WISH_SETTINGS", strings(as::WISH_SETTINGS));
    r.set("WISH_REASONS", strings(as::WISH_REASONS));
    r.set("WISH_MAX_BYTES", Value::integer(static_cast<std::int64_t>(as::WISH_MAX_BYTES)));
    r.set("WISH_MAX_AGE_S", Value::number(as::WISH_MAX_AGE_S));
    r.set("WISH_AHEAD_S", Value::number(as::WISH_AHEAD_S));
    r.set("APP_NAME_RE", Value::string(as::APP_NAME_PATTERN));
    r.set("APP_STATE_MAX_BYTES", Value::integer(static_cast<std::int64_t>(as::APP_STATE_MAX_BYTES)));
    r.set("APP_STATE_MAX_AGE_S", Value::number(as::APP_STATE_MAX_AGE_S));
    r.set("IMAGE_ID_RE", Value::string(as::IMAGE_ID_PATTERN));
    r.set("SCENARIO_RE", Value::string(as::SCENARIO_PATTERN));
    r.set("WORD_RE", Value::string(as::WORD_PATTERN));
    r.set("DONE_RE", Value::string(as::DONE_PATTERN));
    r.set("STATUS_PATH", Value::string(as::STATUS_PATH));
    r.set("STATUS_MAX_BYTES", Value::integer(static_cast<std::int64_t>(as::STATUS_MAX_BYTES)));
    r.set("REPORT_MAX_BYTES", Value::integer(static_cast<std::int64_t>(as::REPORT_MAX_BYTES)));
    r.set("REPORT_MAX_AGE_S", Value::number(as::REPORT_MAX_AGE_S));
    r.set("ADB_TIMEOUT_S", Value::number(as::ADB_TIMEOUT_S));
    r.set("TAKEN", Value::integer(as::TAKEN));
    r.set("REFUSED", Value::integer(as::REFUSED));
    return r;
}

std::optional<Value> one(const Value& c) {
    const std::string& op = str(c, "op");
    Value r = Value::object();
    try {
        if (op == "constants") return constants();
        if (op == "value-ok") {
            const Value* v = c.get("value");
            r.set("ok", Value::boolean(as::value_ok(str(c, "key"), v != nullptr ? *v : Value::null())));
            return r;
        }
        if (op == "device-word") {
            r.set("word", Value::string(as::device_word(str(c, "word"))));
            return r;
        }
        if (op == "read-status" || op == "read-app" || op == "read-wish") {
            const std::string& path = str(c, "path");
            std::optional<as::Pairs> got = op == "read-app"    ? std::optional<as::Pairs>(as::read_app(path))
                                           : op == "read-wish" ? as::read_wish(path)
                                                               : as::read_status(path);
            if (!got) {
                r.set("none", Value::boolean(true));
                return r;
            }
            Value pairs = Value::array();
            for (const auto& kv : *got) {
                Value p = Value::array();
                p.push(Value::string(kv.first));
                p.push(text(kv.second));
                pairs.push(p);
            }
            r.set(op.substr(5), pairs);
            return r;
        }
        if (op == "read-link") {
            std::optional<std::string> got = as::read_link(str(c, "path"));
            if (!got) r.set("none", Value::boolean(true));
            else r.set("link", Value::string(*got));
            return r;
        }
        if (op == "broadcast-argv") {
            as::Pairs pairs;
            const Value* ps = c.get("pairs");
            if (ps != nullptr && ps->is_array())
                for (const Value& p : ps->a)
                    if (p.is_array() && p.a.size() == 2 && p.a[0].is_string())
                        pairs.emplace_back(p.a[0].s, p.a[1].is_string() ? as::Text(p.a[1].s) : as::Text());
            r.set("argv", strings(as::broadcast_argv(str(c, "adb"), str(c, "serial"), pairs)));
            return r;
        }
        if (op == "completion-code") {
            std::optional<std::string> code = as::completion_code(unhex(str(c, "out_hex")));
            r.set("code", code ? Value::string(*code) : Value::null());
            return r;
        }
    } catch (const as::Refused& e) {
        return refused(e);
    }
    return std::nullopt;
}

}  // namespace

int main(int argc, char** argv) {
    if (argc == 2 && std::strcmp(argv[1], "--sources") == 0) {
        std::printf("%s\n", SDVCPP_SOURCES);
        return 0;
    }
    if (argc != 1) {
        std::fprintf(stderr, "usage: appstatus_vectors [--sources] < cases.jsonl\n");
        return 2;
    }
    std::string line;
    while (std::getline(std::cin, line)) {
        Value c;
        std::string err;
        if (!sdv::json::parse(line, c, err) || !c.is_object()) {
            std::fprintf(stderr, "appstatus_vectors: a case that is not a JSON object: %s\n", err.c_str());
            return 2;
        }
        std::optional<Value> reply = one(c);
        if (!reply) {
            std::fprintf(stderr, "appstatus_vectors: no op %s\n", str(c, "op").c_str());
            return 2;
        }
        std::string out = sdv::json::dump(*reply) + "\n";
        std::fwrite(out.data(), 1, out.size(), stdout);
        std::fflush(stdout);
    }
    return 0;
}
