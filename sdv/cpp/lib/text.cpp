// text.cpp -- Python's str operations on code points (sdv/cpp, sdvcpp). See text.hpp.
#include "sdvcpp/text.hpp"

namespace sdv {
namespace text {

Str decode_utf8_replace(const std::string& bytes) {
    Str out;
    std::size_t k = 0, n = bytes.size();
    auto at = [&](std::size_t j) { return static_cast<unsigned char>(bytes[j]); };
    while (k < n) {
        unsigned char c = at(k);
        if (c < 0x80) { out += static_cast<char32_t>(c); ++k; continue; }
        std::size_t need = 0;
        char32_t cp = 0;
        unsigned char lo = 0x80, hi = 0xBF;
        if (c >= 0xC2 && c <= 0xDF) { need = 1; cp = c & 0x1F; }
        else if (c >= 0xE0 && c <= 0xEF) {
            need = 2; cp = c & 0x0F;
            if (c == 0xE0) lo = 0xA0;
            if (c == 0xED) hi = 0x9F;
        } else if (c >= 0xF0 && c <= 0xF4) {
            need = 3; cp = c & 0x07;
            if (c == 0xF0) lo = 0x90;
            if (c == 0xF4) hi = 0x8F;
        } else {
            out += U'\uFFFD';          // an invalid start byte: one replacement for it alone
            ++k;
            continue;
        }
        std::size_t j = 1;
        for (; j <= need; ++j) {
            if (k + j >= n) break;
            unsigned char d = at(k + j);
            unsigned char l = j == 1 ? lo : 0x80, h = j == 1 ? hi : 0xBF;
            if (d < l || d > h) break;
            cp = (cp << 6) | (d & 0x3F);
        }
        if (j > need) {
            out += cp;
            k += need + 1;
        } else {
            out += U'\uFFFD';          // the maximal valid prefix of a sequence, replaced by one code point
            k += j;
        }
    }
    return out;
}

Str decode_ascii_replace(const std::string& bytes) {
    Str out;
    for (char c : bytes) out += static_cast<unsigned char>(c) < 0x80 ? static_cast<char32_t>(c) : U'\uFFFD';
    return out;
}

Str from_ascii(const std::string& ascii) {
    Str out;
    for (char c : ascii) out += static_cast<char32_t>(static_cast<unsigned char>(c));
    return out;
}

std::string utf8(const Str& s) {
    std::string out;
    for (char32_t cp : s) {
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
    return out;
}

bool is_space(char32_t c) {
    return (c >= 0x09 && c <= 0x0D) || (c >= 0x1C && c <= 0x20) || c == 0x85 || c == 0xA0 || c == 0x1680 ||
           (c >= 0x2000 && c <= 0x200A) || c == 0x2028 || c == 0x2029 || c == 0x202F || c == 0x205F || c == 0x3000;
}

std::vector<Str> split(const Str& s) {
    std::vector<Str> out;
    std::size_t k = 0;
    while (k < s.size()) {
        while (k < s.size() && is_space(s[k])) ++k;
        if (k >= s.size()) break;
        std::size_t b = k;
        while (k < s.size() && !is_space(s[k])) ++k;
        out.push_back(s.substr(b, k - b));
    }
    return out;
}

namespace {

bool line_break(char32_t c) {
    return c == 0x0A || c == 0x0D || c == 0x0B || c == 0x0C || c == 0x1C || c == 0x1D || c == 0x1E || c == 0x85 ||
           c == 0x2028 || c == 0x2029;
}

}  // namespace

std::vector<Str> splitlines(const Str& s) {
    std::vector<Str> out;
    std::size_t k = 0, b = 0;
    while (k < s.size()) {
        if (!line_break(s[k])) { ++k; continue; }
        out.push_back(s.substr(b, k - b));
        if (s[k] == 0x0D && k + 1 < s.size() && s[k + 1] == 0x0A) ++k;
        b = ++k;
    }
    if (b < s.size()) out.push_back(s.substr(b));
    return out;
}

Str strip(const Str& s) {
    std::size_t b = 0, e = s.size();
    while (b < e && is_space(s[b])) ++b;
    while (e > b && is_space(s[e - 1])) --e;
    return s.substr(b, e - b);
}

Str join(const std::vector<Str>& parts, const Str& sep) {
    Str out;
    for (std::size_t k = 0; k < parts.size(); ++k) {
        if (k) out += sep;
        out += parts[k];
    }
    return out;
}

std::string printable(const Str& s, std::size_t limit) {
    std::string out;
    for (char32_t c : s) {
        if (out.size() >= limit) break;
        out += (c >= U' ' && c <= U'~') ? static_cast<char>(c) : '?';
    }
    return out;
}

}  // namespace text
}  // namespace sdv
