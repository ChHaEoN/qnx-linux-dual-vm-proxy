// json.hpp -- the strict JSON reader and the compact writer (sdv/cpp, sdvcpp; the cpp-rewrite plan's CPP-0).
//
// The reader takes RFC 8259 JSON and refuses more than Python's json.loads does: a duplicate key in an object (json.loads
// keeps the last), NaN and the infinities, an int outside int64, a float that overflows, a string that is not UTF-8 or
// holds a lone surrogate escape, a document over its byte bound and nesting deeper than 64. An int is kept apart from a
// float, as Python keeps them, and an object keeps its document order.
//
// The writer is json.dumps(value, separators=(",", ":")) with ensure_ascii, byte for byte: every code point outside
// ' '..'~' as \uXXXX (lowercase hex, a surrogate pair above the BMP), the short escapes Python uses, a float as
// float.__repr__ writes it, and sort_keys as Python sorts (by code point, which is UTF-8 byte order). That order is
// Python's for keys that are UTF-8 only: a key holding a byte that is not UTF-8 (which the writer puts out as Python's
// surrogateescape does) sorts by its bytes, where Python sorts its U+DC80..U+DCFF below U+E000; the reader builds no such
// key and no caller passes one. C++17, standard library only.
#ifndef SDVCPP_JSON_HPP
#define SDVCPP_JSON_HPP

#include <cstddef>
#include <cstdint>
#include <string>
#include <utility>
#include <vector>

namespace sdv {
namespace json {

struct Value {
    enum class Kind { Null, Bool, Int, Float, String, Array, Object };
    Kind kind = Kind::Null;
    bool b = false;
    std::int64_t i = 0;
    bool u64 = false;                                      // an Int whose i is the bits of a uint64: the writers alone read it
    double f = 0.0;
    std::string s;                                         // UTF-8
    std::vector<Value> a;
    std::vector<std::pair<std::string, Value>> o;          // in the document's (or the builder's) order

    static Value null() { return Value(); }
    static Value boolean(bool v) { Value x; x.kind = Kind::Bool; x.b = v; return x; }
    static Value integer(std::int64_t v) { Value x; x.kind = Kind::Int; x.i = v; return x; }
    static Value unsigned_integer(std::uint64_t v) { Value x = integer(static_cast<std::int64_t>(v)); x.u64 = true; return x; }
    static Value number(double v) { Value x; x.kind = Kind::Float; x.f = v; return x; }
    static Value string(const std::string& v) { Value x; x.kind = Kind::String; x.s = v; return x; }
    static Value array() { Value x; x.kind = Kind::Array; return x; }
    static Value object() { Value x; x.kind = Kind::Object; return x; }

    bool is_null() const { return kind == Kind::Null; }
    bool is_bool() const { return kind == Kind::Bool; }
    bool is_int() const { return kind == Kind::Int; }
    bool is_float() const { return kind == Kind::Float; }
    bool is_string() const { return kind == Kind::String; }
    bool is_array() const { return kind == Kind::Array; }
    bool is_object() const { return kind == Kind::Object; }
    const Value* get(const std::string& key) const;       // an object's member, or nullptr
    Value& set(const std::string& key, Value v);          // appends a member (the caller keeps keys unique)
    Value& push(Value v);                                  // appends an array item
};

struct Limits {
    std::size_t max_bytes = 1 << 20;                       // the document's size bound, in bytes
    int max_depth = 64;                                    // arrays and objects nested
};

// One document, whitespace around it allowed. False with a reason on anything the reader refuses.
bool parse(const std::string& text, Value& out, std::string& err, const Limits& limits = Limits());

// json.dumps(v, separators=(",", ":"), sort_keys=sort_keys) with ensure_ascii.
std::string dump(const Value& v, bool sort_keys = false);

// float.__repr__ (the shortest digits that round-trip; positional for a decimal exponent in [-4, 16)) and json.dumps
// of a str (ensure_ascii) from its UTF-8 bytes.
std::string repr(double x);
std::string quote(const std::string& utf8);

}  // namespace json
}  // namespace sdv

#endif
