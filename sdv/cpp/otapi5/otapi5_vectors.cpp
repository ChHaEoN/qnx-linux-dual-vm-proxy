// otapi5_vectors.cpp -- the vector driver of sdv-ota-pi5's checks (sdv/cpp/otapi5; the cpp-rewrite plan's CPP-C): one JSON
// case per line on stdin, one JSON reply per line on stdout; tests/test_sdv_ota_pi5.py holds each reply to the Python's
// (release.py, pi5_payload.py, ota_manifest.inside, the hand-over's rules). Bytes travel as lower-case hex.
//
//   {"op": "parse", "data"}                                    -> {"ok", "refused", "image_id"}   (release.parse, image_id_ok)
//   {"op": "verify", "data", "sig", "pub", "pin", "now_ns"}    -> {"ok", "refused", "image_id", "sequence", "companions"}
//   {"op": "payload", "dir"}                                   -> {"ok", "refused", "digest", "vhal", "files", "run",
//                                                                  "bodies": {name: sha256 hex}} or {"oserror": kind}
//   {"op": "handover", "frame"}                                -> {"ok", "refused", "statement", "signature"}
//   {"op": "resolve", "path"}                                  -> {"path"}
//   {"op": "inside", "path", "repo"}                           -> {"inside"}
// `--sources` prints the digest of the sources it was built from. Exit 0 once stdin ends; 2 on a line that is not a case.
#include <cstdio>
#include <cstring>
#include <iostream>
#include <string>

#include "otapi5.hpp"
#include "sdvcpp/clock.hpp"
#include "sdvcpp/json.hpp"
#include "sdvcpp/sha256.hpp"

namespace {

using sdv::json::Value;

std::string unhex(const std::string& h) {
    std::string out;
    auto nib = [](char c) { return c <= '9' ? c - '0' : c - 'a' + 10; };
    for (std::size_t i = 0; i + 1 < h.size(); i += 2) out.push_back(static_cast<char>(nib(h[i]) * 16 + nib(h[i + 1])));
    return out;
}

std::string hex(const std::string& b) {
    static const char* d = "0123456789abcdef";
    std::string out;
    for (unsigned char c : b) {
        out.push_back(d[c >> 4]);
        out.push_back(d[c & 15]);
    }
    return out;
}

std::string str(const Value& c, const char* k) {
    const Value* v = c.get(k);
    return v != nullptr && v->is_string() ? v->s : std::string();
}

Value reply(const Value& c) {
    std::string op = str(c, "op");
    Value r = Value::object();
    std::string refused;
    if (op == "parse") {
        Value st;
        bool ok = otapi5::release_parse(unhex(str(c, "data")), "statement", st, refused);
        r.set("ok", Value::boolean(ok));
        r.set("refused", Value::string(ok ? "" : refused));
        r.set("image_id", ok && otapi5::image_id_ok(st.get("image_id")) ? Value::string(st.get("image_id")->s) : Value::null());
    } else if (op == "verify") {
        Value st;
        const Value* now = c.get("now_ns");
        bool ok = otapi5::verify(unhex(str(c, "data")), unhex(str(c, "sig")), str(c, "pub"), "sha256:" + str(c, "pin"),
                                 now != nullptr && now->is_int() ? now->i : 0, st, refused);
        r.set("ok", Value::boolean(ok));
        r.set("refused", Value::string(ok ? "" : refused));
        r.set("image_id", ok ? *st.get("image_id") : Value::null());
        r.set("sequence", ok ? *st.get("sequence") : Value::null());
        r.set("companions", ok ? *st.get("companions") : Value::null());
    } else if (op == "payload") {
        otapi5::Payload p;
        bool ok = false;
        try {
            ok = otapi5::load_payload(str(c, "dir"), p, refused);
        } catch (const otapi5::OsError& e) {
            r.set("oserror", Value::string(e.kind));
            return r;
        }
        r.set("ok", Value::boolean(ok));
        r.set("refused", Value::string(ok ? "" : refused));
        if (ok) {
            r.set("digest", Value::string(p.digest));
            Value vh = Value::array(), files = Value::array(), bodies = Value::object();
            for (const auto& v : p.vhal) vh.push(Value::string(v));
            for (const auto& f : p.files) {
                Value pair = Value::array();
                pair.push(Value::string(f.first));
                pair.push(Value::string(f.second));
                files.push(pair);
            }
            for (const auto& b : p.bodies) bodies.set(b.first, Value::string(sdv::sha256_hex(b.second)));
            r.set("vhal", vh);
            r.set("files", files);
            r.set("run", Value::string(p.run));
            r.set("bodies", bodies);
        }
    } else if (op == "handover") {
        std::string s, g;
        bool ok = otapi5::parse_handover(unhex(str(c, "frame")), s, g, refused);
        r.set("ok", Value::boolean(ok));
        r.set("refused", Value::string(ok ? "" : refused));
        r.set("statement", Value::string(ok ? hex(s) : ""));
        r.set("signature", Value::string(ok ? hex(g) : ""));
    } else if (op == "resolve") {
        r.set("path", Value::string(otapi5::resolve(str(c, "path"))));
    } else if (op == "inside") {
        r.set("inside", Value::boolean(otapi5::inside_repo(str(c, "path"), str(c, "repo"))));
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
        std::fprintf(stderr, "usage: otapi5_vectors [--sources] < cases.jsonl\n");
        return 2;
    }
    sdv::clock::init();
    otapi5::init_crypto();
    std::string line;
    sdv::json::Limits lim;
    lim.max_bytes = 64u << 20;
    while (std::getline(std::cin, line)) {
        Value c;
        std::string err;
        if (!sdv::json::parse(line, c, err, lim) || !c.is_object()) {
            std::fprintf(stderr, "otapi5_vectors: a line is not a JSON object\n");
            return 2;
        }
        std::cout << sdv::json::dump(reply(c), true) << "\n" << std::flush;
    }
    return 0;
}
