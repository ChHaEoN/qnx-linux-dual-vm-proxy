// json.cpp -- the strict JSON reader and the compact writer (sdv/cpp, sdvcpp). See json.hpp.
#include "sdvcpp/json.hpp"

#include <algorithm>
#include <cerrno>
#include <charconv>
#include <cmath>
#include <cstdlib>
#include <cstring>
#include <limits>
#include <unordered_set>

namespace sdv {
namespace json {

const Value* Value::get(const std::string& key) const {
    if (kind != Kind::Object) return nullptr;
    for (const auto& kv : o)
        if (kv.first == key) return &kv.second;
    return nullptr;
}

Value& Value::set(const std::string& key, Value v) {
    o.emplace_back(key, std::move(v));
    return o.back().second;
}

Value& Value::push(Value v) {
    a.push_back(std::move(v));
    return a.back();
}

namespace {

void put_utf8(std::string& out, std::uint32_t cp) {
    if (cp < 0x80) {
        out += static_cast<char>(cp);
    } else if (cp < 0x800) {
        out += static_cast<char>(0xC0 | (cp >> 6));
        out += static_cast<char>(0x80 | (cp & 0x3F));
    } else if (cp < 0x10000) {
        out += static_cast<char>(0xE0 | (cp >> 12));
        out += static_cast<char>(0x80 | ((cp >> 6) & 0x3F));
        out += static_cast<char>(0x80 | (cp & 0x3F));
    } else {
        out += static_cast<char>(0xF0 | (cp >> 18));
        out += static_cast<char>(0x80 | ((cp >> 12) & 0x3F));
        out += static_cast<char>(0x80 | ((cp >> 6) & 0x3F));
        out += static_cast<char>(0x80 | (cp & 0x3F));
    }
}

// The code point of a well-formed UTF-8 sequence at bytes[k] (its length in n), or false: overlong forms, surrogates and
// anything above U+10FFFF are refused, as Python's strict decoder refuses them.
bool utf8_at(const std::string& bytes, std::size_t k, std::uint32_t& cp, std::size_t& n) {
    auto at = [&](std::size_t j) { return static_cast<unsigned char>(bytes[j]); };
    unsigned char c = at(k);
    unsigned char lo = 0x80, hi = 0xBF;
    if (c < 0x80) { n = 1; cp = c; return true; }
    if (c >= 0xC2 && c <= 0xDF) { n = 2; cp = c & 0x1F; }
    else if (c >= 0xE0 && c <= 0xEF) {
        n = 3; cp = c & 0x0F;
        if (c == 0xE0) lo = 0xA0;
        if (c == 0xED) hi = 0x9F;
    } else if (c >= 0xF0 && c <= 0xF4) {
        n = 4; cp = c & 0x07;
        if (c == 0xF0) lo = 0x90;
        if (c == 0xF4) hi = 0x8F;
    } else {
        return false;
    }
    if (k + n > bytes.size()) return false;
    for (std::size_t j = 1; j < n; ++j) {
        unsigned char d = at(k + j);
        unsigned char l = j == 1 ? lo : 0x80, h = j == 1 ? hi : 0xBF;
        if (d < l || d > h) return false;
        cp = (cp << 6) | (d & 0x3F);
    }
    return true;
}

struct Reader {
    const std::string& t;
    int max_depth;
    std::size_t p = 0;
    int depth = 0;
    std::string err;

    Reader(const std::string& text, int depth_bound) : t(text), max_depth(depth_bound) {}

    bool fail(const char* why) {
        if (err.empty()) err = std::string(why) + " at offset " + std::to_string(p);
        return false;
    }
    void ws() {
        while (p < t.size() && (t[p] == ' ' || t[p] == '\t' || t[p] == '\n' || t[p] == '\r')) ++p;
    }
    bool lit(const char* w) {
        std::size_t n = std::strlen(w);
        if (t.compare(p, n, w) != 0) return false;
        p += n;
        return true;
    }
    bool hex4(std::uint32_t& v) {
        if (p + 4 > t.size()) return fail("a short \\u escape");
        v = 0;
        for (int k = 0; k < 4; ++k) {
            char c = t[p++];
            v <<= 4;
            if (c >= '0' && c <= '9') v |= static_cast<std::uint32_t>(c - '0');
            else if (c >= 'a' && c <= 'f') v |= static_cast<std::uint32_t>(c - 'a' + 10);
            else if (c >= 'A' && c <= 'F') v |= static_cast<std::uint32_t>(c - 'A' + 10);
            else return fail("a bad \\u escape");
        }
        return true;
    }
    bool string(std::string& out) {
        ++p;  // the opening quote
        while (true) {
            if (p >= t.size()) return fail("an unterminated string");
            unsigned char c = static_cast<unsigned char>(t[p]);
            if (c == '"') { ++p; return true; }
            if (c < 0x20) return fail("a control character in a string");
            if (c >= 0x80) {
                std::uint32_t cp = 0;
                std::size_t n = 0;
                if (!utf8_at(t, p, cp, n)) return fail("a string that is not UTF-8");
                out.append(t, p, n);
                p += n;
                continue;
            }
            if (c != '\\') { out += static_cast<char>(c); ++p; continue; }
            if (++p >= t.size()) return fail("an unterminated escape");
            char e = t[p++];
            switch (e) {
                case '"': out += '"'; break;
                case '\\': out += '\\'; break;
                case '/': out += '/'; break;
                case 'b': out += '\b'; break;
                case 'f': out += '\f'; break;
                case 'n': out += '\n'; break;
                case 'r': out += '\r'; break;
                case 't': out += '\t'; break;
                case 'u': {
                    std::uint32_t v = 0;
                    if (!hex4(v)) return false;
                    if (v >= 0xDC00 && v < 0xE000) return fail("a lone surrogate escape");
                    if (v >= 0xD800 && v < 0xDC00) {
                        std::uint32_t lo = 0;
                        if (t.compare(p, 2, "\\u") != 0) return fail("a lone surrogate escape");
                        p += 2;
                        if (!hex4(lo)) return false;
                        if (!(lo >= 0xDC00 && lo < 0xE000)) return fail("a lone surrogate escape");
                        v = 0x10000 + ((v - 0xD800) << 10) + (lo - 0xDC00);
                    }
                    put_utf8(out, v);
                    break;
                }
                default: return fail("a bad escape");
            }
        }
    }
    bool number(Value& v) {
        std::size_t s = p;
        if (t[p] == '-') ++p;
        if (p >= t.size() || !(t[p] >= '0' && t[p] <= '9')) return fail("an unexpected character");
        if (t[p] == '0') ++p;
        else while (p < t.size() && t[p] >= '0' && t[p] <= '9') ++p;
        bool is_float = false;
        if (p < t.size() && t[p] == '.' && p + 1 < t.size() && t[p + 1] >= '0' && t[p + 1] <= '9') {
            is_float = true;
            ++p;
            while (p < t.size() && t[p] >= '0' && t[p] <= '9') ++p;
        }
        if (p < t.size() && (t[p] == 'e' || t[p] == 'E')) {
            std::size_t q = p + 1;
            if (q < t.size() && (t[q] == '+' || t[q] == '-')) ++q;
            if (q < t.size() && t[q] >= '0' && t[q] <= '9') {
                is_float = true;
                p = q;
                while (p < t.size() && t[p] >= '0' && t[p] <= '9') ++p;
            }
        }
        std::string tok = t.substr(s, p - s);
        if (is_float) {
            v.kind = Value::Kind::Float;
            errno = 0;
            v.f = std::strtod(tok.c_str(), nullptr);       // correctly rounded
            if (std::isinf(v.f)) return fail("a float out of range");
            return true;
        }
        v.kind = Value::Kind::Int;
        auto r = std::from_chars(tok.data(), tok.data() + tok.size(), v.i);
        if (r.ec != std::errc() || r.ptr != tok.data() + tok.size()) return fail("an int out of range");
        return true;
    }
    bool value(Value& v) {
        ws();
        if (p >= t.size()) return fail("a value expected");
        char c = t[p];
        const bool container = c == '{' || c == '[';           // only arrays and objects count toward the depth
        if (container && ++depth > max_depth) return fail("nesting too deep");
        bool ok = true;
        if (c == '{') {
            v.kind = Value::Kind::Object;
            ++p;
            ws();
            if (p < t.size() && t[p] == '}') { ++p; --depth; return true; }
            std::unordered_set<std::string> keys;              // the keys seen: the duplicate check costs one lookup a key
            while (true) {
                ws();
                if (p >= t.size() || t[p] != '"') return fail("a key expected");
                std::string key;
                if (!string(key)) return false;
                if (!keys.insert(key).second) return fail("a duplicate key");
                ws();
                if (p >= t.size() || t[p] != ':') return fail("':' expected");
                ++p;
                Value item;
                if (!value(item)) return false;
                v.o.emplace_back(std::move(key), std::move(item));
                ws();
                if (p < t.size() && t[p] == ',') { ++p; continue; }
                if (p < t.size() && t[p] == '}') { ++p; break; }
                return fail("',' or '}' expected");
            }
        } else if (c == '[') {
            v.kind = Value::Kind::Array;
            ++p;
            ws();
            if (p < t.size() && t[p] == ']') { ++p; --depth; return true; }
            while (true) {
                Value item;
                if (!value(item)) return false;
                v.a.push_back(std::move(item));
                ws();
                if (p < t.size() && t[p] == ',') { ++p; continue; }
                if (p < t.size() && t[p] == ']') { ++p; break; }
                return fail("',' or ']' expected");
            }
        } else if (c == '"') {
            v.kind = Value::Kind::String;
            ok = string(v.s);
        } else if (lit("true")) {
            v.kind = Value::Kind::Bool;
            v.b = true;
        } else if (lit("false")) {
            v.kind = Value::Kind::Bool;
        } else if (lit("null")) {
            v.kind = Value::Kind::Null;
        } else if (c == '-' || (c >= '0' && c <= '9')) {
            ok = number(v);
        } else {
            return fail("an unexpected character");
        }
        if (container) --depth;
        return ok;
    }
};

const char HEX[] = "0123456789abcdef";

void escape_unit(std::string& out, std::uint32_t u) {
    out += "\\u";
    out += HEX[(u >> 12) & 0xF];
    out += HEX[(u >> 8) & 0xF];
    out += HEX[(u >> 4) & 0xF];
    out += HEX[u & 0xF];
}

void write(std::string& out, const Value& v, bool sort_keys) {
    switch (v.kind) {
        case Value::Kind::Null: out += "null"; return;
        case Value::Kind::Bool: out += v.b ? "true" : "false"; return;
        case Value::Kind::Int: out += v.u64 ? std::to_string(static_cast<std::uint64_t>(v.i)) : std::to_string(v.i); return;
        case Value::Kind::Float:
            if (std::isnan(v.f)) out += "NaN";
            else if (std::isinf(v.f)) out += v.f < 0 ? "-Infinity" : "Infinity";
            else out += repr(v.f);
            return;
        case Value::Kind::String: out += quote(v.s); return;
        case Value::Kind::Array:
            out += '[';
            for (std::size_t k = 0; k < v.a.size(); ++k) {
                if (k) out += ',';
                write(out, v.a[k], sort_keys);
            }
            out += ']';
            return;
        case Value::Kind::Object: {
            std::vector<const std::pair<std::string, Value>*> items;
            for (const auto& kv : v.o) items.push_back(&kv);
            if (sort_keys)
                std::stable_sort(items.begin(), items.end(), [](const auto* x, const auto* y) { return x->first < y->first; });
            out += '{';
            for (std::size_t k = 0; k < items.size(); ++k) {
                if (k) out += ',';
                out += quote(items[k]->first);
                out += ':';
                write(out, items[k]->second, sort_keys);
            }
            out += '}';
            return;
        }
    }
}

}  // namespace

bool parse(const std::string& text, Value& out, std::string& err, const Limits& limits) {
    out = Value();
    if (text.size() > limits.max_bytes) {
        err = "a document too large (" + std::to_string(text.size()) + " bytes, the bound " + std::to_string(limits.max_bytes) + ")";
        return false;
    }
    Reader r(text, limits.max_depth);
    if (!r.value(out)) { err = r.err; out = Value(); return false; }
    r.ws();
    if (r.p != text.size()) { err = "extra data at offset " + std::to_string(r.p); out = Value(); return false; }
    return true;
}

std::string dump(const Value& v, bool sort_keys) {
    std::string out;
    write(out, v, sort_keys);
    return out;
}

std::string repr(double x) {
    if (std::isnan(x)) return "nan";
    if (std::isinf(x)) return x < 0 ? "-inf" : "inf";
    char buf[64];
    auto r = std::to_chars(buf, buf + sizeof buf, x, std::chars_format::scientific);    // the shortest round-trip digits
    std::string s(buf, r.ptr);
    bool neg = s[0] == '-';
    if (neg) s.erase(0, 1);
    std::size_t e = s.find('e');
    std::string digits;
    for (std::size_t k = 0; k < e; ++k)
        if (s[k] != '.') digits += s[k];
    int decpt = std::atoi(s.c_str() + e + 1) + 1;    // the value is 0.DIGITS x 10^decpt
    std::string out;
    if (decpt > -4 && decpt <= 16) {
        if (decpt <= 0) {
            out = "0." + std::string(static_cast<std::size_t>(-decpt), '0') + digits;
        } else if (static_cast<std::size_t>(decpt) >= digits.size()) {
            out = digits + std::string(static_cast<std::size_t>(decpt) - digits.size(), '0') + ".0";
        } else {
            out = digits.substr(0, static_cast<std::size_t>(decpt)) + "." + digits.substr(static_cast<std::size_t>(decpt));
        }
    } else {
        out = digits.substr(0, 1);
        if (digits.size() > 1) out += "." + digits.substr(1);
        int ex = decpt - 1;
        out += ex < 0 ? "e-" : "e+";
        std::string ed = std::to_string(ex < 0 ? -ex : ex);
        if (ed.size() < 2) ed = "0" + ed;
        out += ed;
    }
    return neg ? "-" + out : out;
}

std::string quote(const std::string& utf8) {
    std::string out = "\"";
    std::size_t k = 0;
    while (k < utf8.size()) {
        std::uint32_t cp = 0;
        std::size_t n = 1;
        if (!utf8_at(utf8, k, cp, n)) {
            escape_unit(out, 0xDC00 + static_cast<unsigned char>(utf8[k]));    // surrogateescape: one per byte not UTF-8
            ++k;
            continue;
        }
        k += n;
        switch (cp) {
            case '"': out += "\\\""; continue;
            case '\\': out += "\\\\"; continue;
            case '\n': out += "\\n"; continue;
            case '\r': out += "\\r"; continue;
            case '\t': out += "\\t"; continue;
            case '\b': out += "\\b"; continue;
            case '\f': out += "\\f"; continue;
            default: break;
        }
        if (cp >= 0x20 && cp <= 0x7E) {
            out += static_cast<char>(cp);
        } else if (cp < 0x10000) {
            escape_unit(out, cp);
        } else {
            std::uint32_t v = cp - 0x10000;
            escape_unit(out, 0xD800 + (v >> 10));
            escape_unit(out, 0xDC00 + (v & 0x3FF));
        }
    }
    return out + "\"";
}

}  // namespace json
}  // namespace sdv
