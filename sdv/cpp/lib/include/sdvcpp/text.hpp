// text.hpp -- the few Python str operations the ports' messages are made of (sdv/cpp, sdvcpp; the cpp-rewrite plan's CPP-0).
//
// vhal_orin's checks read a tool's output as Python does (bytes.decode("utf-8", "replace"), or a file read as ASCII with
// errors="replace"), split it with str.split() and str.splitlines(), strip it with str.strip() and print a piece with
// vhal_launch._printable. A refusal text the C++ prints must be the Python's byte for byte, so these work on code points
// with Python's own rules: one U+FFFD per maximal invalid UTF-8 subpart, str.isspace()'s set, splitlines()'s boundaries.
#ifndef SDVCPP_TEXT_HPP
#define SDVCPP_TEXT_HPP

#include <cstddef>
#include <string>
#include <vector>

namespace sdv {
namespace text {

using Str = std::u32string;

Str decode_utf8_replace(const std::string& bytes);       // bytes.decode("utf-8", "replace")
Str decode_ascii_replace(const std::string& bytes);      // bytes.decode("ascii", "replace")
Str from_ascii(const std::string& ascii);                // an ASCII literal as code points
std::string utf8(const Str& s);                          // str.encode("utf-8")

bool is_space(char32_t c);                               // str.isspace() of one code point
std::vector<Str> split(const Str& s);                    // str.split()
std::vector<Str> splitlines(const Str& s);               // str.splitlines()
Str strip(const Str& s);                                 // str.strip()
Str join(const std::vector<Str>& parts, const Str& sep); // sep.join(parts)

// vhal_launch._printable: each code point outside ' '..'~' as '?', the first `limit` kept.
std::string printable(const Str& s, std::size_t limit = 200);

}  // namespace text
}  // namespace sdv

#endif
