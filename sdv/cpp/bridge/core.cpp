// core.cpp -- the C++ claim bridge's core (sdv/cpp/bridge): bridge.hpp's header comment.
#include "bridge.hpp"

#include <algorithm>
#include <cerrno>
#include <cinttypes>
#include <cstdarg>
#include <climits>
#include <cmath>
#include <cstdlib>
#include <cstring>
#include <fcntl.h>
#include <fstream>
#include <netdb.h>
#include <netinet/in.h>
#include <set>
#include <sstream>
#include <sys/file.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <unistd.h>

#include "sdvcpp/clock.hpp"
#include "sdvcpp/sha256.hpp"

namespace bridgecpp {

const char* const DEFAULT_LOCK_PATH = "/run/lock/sdv-scenario.lock";
const char* const LOCK_MUST_EXIST_ENV = "SDV_SCENARIO_LOCK_MUST_EXIST";
const char* const MOUNTINFO_PATH = "/proc/self/mountinfo";
const char* const WHEELBASE_PATH = "Vehicle.Chassis.Wheelbase";
const char* const WHEELBASE_NOTE = "wheelbase: not served by the databroker, checked against the declared source vehicle only";
const char* const DEFAULT_BROKER = "127.0.0.1:55555";
const char* const REFUSE_MODE = "the C++ bridge runs broker mode only (CPP.O5 (a)): bridge mode %s is the Python bridge's (--bridge-impl py)";

namespace {
const char* const MODES[] = {"broker", "can", "replay"};
const char* const PROFILE_SOURCES[] = {"scenario", "live-default"};
const char* const INJECTIONS[] = {"nan", "reserved", "digest", "profile0"};
const char* const SCRIPT_CALLS[] = {"inject", "pause_tick", "resume_tick", "pause_intake", "resume_intake", "end"};
const int RULE26_SLOTS[] = {0, 2, 3};
const char* const LEAVES[] = {"Verdict", "Reason", "LastSeq", "Packed", "Replied", "Accepted", "Rejected", "Dropped",
                              "LostOnReconnect", "IsConnected", "Reconnects"};
constexpr std::uint64_t SENTINEL_SEQ = UINT64_MAX;

template <std::size_t N>
bool one_of(const Value& v, const char* const (&names)[N]) {
    if (!v.is_string()) return false;
    for (const char* n : names) if (v.s == n) return true;
    return false;
}
template <std::size_t N>
std::string joined(const char* const (&names)[N]) {
    std::string out;
    for (std::size_t i = 0; i < N; ++i) out += (i ? ", " : "") + std::string(names[i]);
    return out;
}
std::string fmt(const char* f, ...) __attribute__((format(printf, 1, 2)));
std::string fmt(const char* f, ...) {
    va_list ap;
    va_start(ap, f);
    char buf[4096];
    int n = std::vsnprintf(buf, sizeof buf, f, ap);
    va_end(ap);
    if (n < 0) return std::string();
    if (static_cast<std::size_t>(n) < sizeof buf) return std::string(buf, static_cast<std::size_t>(n));
    std::string big(static_cast<std::size_t>(n) + 1, '\0');
    va_start(ap, f);
    std::vsnprintf(&big[0], big.size(), f, ap);
    va_end(ap);
    big.resize(static_cast<std::size_t>(n));
    return big;
}
std::string d(std::int64_t x) { return std::to_string(x); }
const Value* get(const Value& o, const char* k) { return o.is_object() ? o.get(k) : nullptr; }
bool has(const Value& o, const char* k) { return get(o, k) != nullptr; }
std::string join(const std::vector<std::string>& v, const std::string& sep) {
    std::string out;
    for (std::size_t i = 0; i < v.size(); ++i) out += (i ? sep : "") + v[i];
    return out;
}
std::string list_repr(const std::vector<std::string>& v) {
    std::vector<std::string> r;
    for (const auto& s : v) r.push_back(pystr_repr(s));
    return "[" + join(r, ", ") + "]";
}
std::vector<std::string> sorted_keys(const Value& o) {
    std::vector<std::string> k;
    for (const auto& m : o.o) k.push_back(m.first);
    std::sort(k.begin(), k.end());
    return k;
}
// == for a Python number and an int (Python's 250.0 == 250, True == 1)
bool num_eq(const Value& v, std::int64_t x) {
    if (v.is_int()) return v.i == x;
    if (v.is_float()) return v.f == static_cast<double>(x);
    if (v.is_bool()) return static_cast<std::int64_t>(v.b) == x;
    return false;
}
}  // namespace

// --- values and Python's text forms ---------------------------------------------------------------------------------------

Value V(std::int64_t i) { return Value::integer(i); }
Value V(const std::string& s) { return Value::string(s); }
Value V(const char* s) { return Value::string(s); }
Value Vb(bool b) { return Value::boolean(b); }
Value Vf(double f) { return Value::number(f); }
Value Vnull() { return Value(); }
Value O(Obj members) { Value v = Value::object(); v.o = std::move(members); return v; }
Value A(std::vector<Value> items) { Value v = Value::array(); v.a = std::move(items); return v; }
double num(const Value& v) { return v.is_int() ? static_cast<double>(v.i) : v.is_bool() ? (v.b ? 1.0 : 0.0) : v.f; }

std::string pyfloat(double x) {
    if (std::isnan(x)) return "nan";
    if (std::isinf(x)) return x < 0 ? "-inf" : "inf";
    return sdv::json::repr(x);
}

namespace {
bool decode1(const std::string& s, std::size_t& i, char32_t& c) {
    unsigned char b = static_cast<unsigned char>(s[i]);
    int n = b < 0x80 ? 0 : (b >> 5) == 6 ? 1 : (b >> 4) == 14 ? 2 : (b >> 3) == 30 ? 3 : -1;
    if (n < 0 || i + static_cast<std::size_t>(n) >= s.size() + (n == 0 ? 1 : 0)) {
        c = 0xDC00 + b;                                    // surrogateescape, as Python reads a stray byte
        ++i;
        return false;
    }
    c = n == 0 ? b : n == 1 ? (b & 0x1F) : n == 2 ? (b & 0x0F) : (b & 0x07);
    for (int k = 1; k <= n; ++k) c = (c << 6) | (static_cast<unsigned char>(s[i + static_cast<std::size_t>(k)]) & 0x3F);
    i += static_cast<std::size_t>(n) + 1;
    return true;
}
void put_utf8(std::string& out, char32_t c) {
    if (c < 0x80) out += static_cast<char>(c);
    else if (c < 0x800) { out += static_cast<char>(0xC0 | (c >> 6)); out += static_cast<char>(0x80 | (c & 0x3F)); }
    else if (c < 0x10000) {
        out += static_cast<char>(0xE0 | (c >> 12)); out += static_cast<char>(0x80 | ((c >> 6) & 0x3F));
        out += static_cast<char>(0x80 | (c & 0x3F));
    } else {
        out += static_cast<char>(0xF0 | (c >> 18)); out += static_cast<char>(0x80 | ((c >> 12) & 0x3F));
        out += static_cast<char>(0x80 | ((c >> 6) & 0x3F)); out += static_cast<char>(0x80 | (c & 0x3F));
    }
}
// str.isprintable() of one code point beyond ASCII: an approximation of Unicode's categories (bridge.hpp: the tests' cases)
bool printable(char32_t c) {
    if (c < 0xA1 || c == 0xAD) return false;
    if (c >= 0xD800 && c <= 0xDFFF) return false;
    if ((c >= 0x2000 && c <= 0x200F) || (c >= 0x2028 && c <= 0x202F) || (c >= 0x2060 && c <= 0x206F)) return false;
    if (c == 0x3000 || c == 0xFEFF || (c >= 0xE000 && c <= 0xF8FF) || (c >= 0xFFF9 && c <= 0xFFFB) || c >= 0xF0000) return false;
    return true;
}
}  // namespace

std::string pystr_repr(const std::string& s) {
    bool sq = s.find('\'') != std::string::npos, dq = s.find('"') != std::string::npos;
    char q = (sq && !dq) ? '"' : '\'';
    std::string out(1, q);
    for (std::size_t i = 0; i < s.size();) {
        char32_t c;
        decode1(s, i, c);
        if (c == static_cast<char32_t>(q) || c == '\\') { out += '\\'; out += static_cast<char>(c); }
        else if (c == '\t') out += "\\t";
        else if (c == '\n') out += "\\n";
        else if (c == '\r') out += "\\r";
        else if (c < 0x20 || c == 0x7F) out += fmt("\\x%02x", static_cast<unsigned>(c));
        else if (c < 0x7F) out += static_cast<char>(c);
        else if (printable(c)) put_utf8(out, c);
        else if (c <= 0xFF) out += fmt("\\x%02x", static_cast<unsigned>(c));
        else if (c <= 0xFFFF) out += fmt("\\u%04x", static_cast<unsigned>(c));
        else out += fmt("\\U%08x", static_cast<unsigned>(c));
    }
    return out + q;
}

std::string pyrepr(const Value& v) {
    switch (v.kind) {
        case Value::Kind::Null: return "None";
        case Value::Kind::Bool: return v.b ? "True" : "False";
        case Value::Kind::Int: return d(v.i);
        case Value::Kind::Float: return pyfloat(v.f);
        case Value::Kind::String: return pystr_repr(v.s);
        case Value::Kind::Array: {
            std::vector<std::string> r;
            for (const auto& x : v.a) r.push_back(pyrepr(x));
            return "[" + join(r, ", ") + "]";
        }
        case Value::Kind::Object: {
            std::vector<std::string> r;
            for (const auto& m : v.o) r.push_back(pystr_repr(m.first) + ": " + pyrepr(m.second));
            return "{" + join(r, ", ") + "}";
        }
    }
    return "None";
}

namespace {
void emit(const Value& v, std::string& out, const char* item_sep, const char* key_sep, int indent, int level) {
    auto nl = [&](int lv) { if (indent >= 0) { out += '\n'; out.append(static_cast<std::size_t>(indent * lv), ' '); } };
    switch (v.kind) {
        case Value::Kind::Array:
            if (v.a.empty()) { out += "[]"; return; }
            out += '[';
            for (std::size_t i = 0; i < v.a.size(); ++i) {
                if (i) out += item_sep;
                nl(level + 1);
                emit(v.a[i], out, item_sep, key_sep, indent, level + 1);
            }
            nl(level);
            out += ']';
            return;
        case Value::Kind::Object: {
            if (v.o.empty()) { out += "{}"; return; }
            std::vector<const std::pair<std::string, Value>*> m;
            for (const auto& x : v.o) m.push_back(&x);
            std::stable_sort(m.begin(), m.end(), [](auto a, auto b) { return a->first < b->first; });
            out += '{';
            for (std::size_t i = 0; i < m.size(); ++i) {
                if (i) out += item_sep;
                nl(level + 1);
                out += sdv::json::quote(m[i]->first);
                out += key_sep;
                emit(m[i]->second, out, item_sep, key_sep, indent, level + 1);
            }
            nl(level);
            out += '}';
            return;
        }
        case Value::Kind::Float:
            out += std::isnan(v.f) ? "NaN" : std::isinf(v.f) ? (v.f < 0 ? "-Infinity" : "Infinity") : sdv::json::repr(v.f);
            return;
        default:
            out += sdv::json::dump(v);
    }
}
}  // namespace

std::string dumps_sorted_compact(const Value& v) { std::string o; emit(v, o, ",", ":", -1, 0); return o; }
std::string dumps_sorted_default(const Value& v) { std::string o; emit(v, o, ", ", ": ", -1, 0); return o; }
std::string dumps_indent1(const Value& v) { std::string o; emit(v, o, ",", ": ", 1, 0); return o; }

namespace {
struct ErrnoName { int e; const char* n; };
const ErrnoName ERRNO_NAMES[] = {
    {1, "EPERM"}, {2, "ENOENT"}, {3, "ESRCH"}, {4, "EINTR"}, {5, "EIO"}, {6, "ENXIO"}, {7, "E2BIG"}, {8, "ENOEXEC"},
    {9, "EBADF"}, {10, "ECHILD"}, {11, "EAGAIN"}, {12, "ENOMEM"}, {13, "EACCES"}, {14, "EFAULT"}, {15, "ENOTBLK"},
    {16, "EBUSY"}, {17, "EEXIST"}, {18, "EXDEV"}, {19, "ENODEV"}, {20, "ENOTDIR"}, {21, "EISDIR"}, {22, "EINVAL"},
    {23, "ENFILE"}, {24, "EMFILE"}, {25, "ENOTTY"}, {26, "ETXTBSY"}, {27, "EFBIG"}, {28, "ENOSPC"}, {29, "ESPIPE"},
    {30, "EROFS"}, {31, "EMLINK"}, {32, "EPIPE"}, {33, "EDOM"}, {34, "ERANGE"}, {35, "EDEADLOCK"}, {36, "ENAMETOOLONG"},
    {37, "ENOLCK"}, {38, "ENOSYS"}, {39, "ENOTEMPTY"}, {40, "ELOOP"}, {88, "ENOTSOCK"}, {89, "EDESTADDRREQ"},
    {90, "EMSGSIZE"}, {91, "EPROTOTYPE"}, {92, "ENOPROTOOPT"}, {93, "EPROTONOSUPPORT"}, {94, "ESOCKTNOSUPPORT"},
    {95, "ENOTSUP"}, {96, "EPFNOSUPPORT"}, {97, "EAFNOSUPPORT"}, {98, "EADDRINUSE"}, {99, "EADDRNOTAVAIL"},
    {100, "ENETDOWN"}, {101, "ENETUNREACH"}, {102, "ENETRESET"}, {103, "ECONNABORTED"}, {104, "ECONNRESET"},
    {105, "ENOBUFS"}, {106, "EISCONN"}, {107, "ENOTCONN"}, {108, "ESHUTDOWN"}, {109, "ETOOMANYREFS"},
    {110, "ETIMEDOUT"}, {111, "ECONNREFUSED"}, {112, "EHOSTDOWN"}, {113, "EHOSTUNREACH"}, {114, "EALREADY"},
    {115, "EINPROGRESS"}, {116, "ESTALE"}, {121, "EREMOTEIO"}, {122, "EDQUOT"}, {125, "ECANCELED"}};

const char* oserror_type(int e) {
    switch (e) {
        case ENOENT: return "FileNotFoundError";
        case EEXIST: return "FileExistsError";
        case EISDIR: return "IsADirectoryError";
        case ENOTDIR: return "NotADirectoryError";
        case EACCES: case EPERM: return "PermissionError";
        case EINTR: return "InterruptedError";
        case EAGAIN: case EALREADY: case EINPROGRESS: return "BlockingIOError";
        case ECHILD: return "ChildProcessError";
        case ESRCH: return "ProcessLookupError";
        case ETIMEDOUT: return "TimeoutError";
        case EPIPE: case ESHUTDOWN: return "BrokenPipeError";
        case ECONNABORTED: return "ConnectionAbortedError";
        case ECONNREFUSED: return "ConnectionRefusedError";
        case ECONNRESET: return "ConnectionResetError";
        default: return "OSError";
    }
}
}  // namespace

const char* errno_name(int e) {
    for (const auto& x : ERRNO_NAMES) if (x.e == e) return x.n;
    return nullptr;
}
std::string errno_text(int e) { const char* n = errno_name(e); return n ? n : d(e); }

OSErr::OSErr(int e, const std::string& filename)
    : PyError(oserror_type(e), "[Errno " + d(e) + "] " + std::strerror(e) + (filename.empty() ? "" : ": " + pystr_repr(filename))),
      err(e) {}

bool py_float(const std::string& text, double& out) {
    std::size_t a = 0, b = text.size();
    while (a < b && std::isspace(static_cast<unsigned char>(text[a]))) ++a;
    while (b > a && std::isspace(static_cast<unsigned char>(text[b - 1]))) --b;
    std::string t = text.substr(a, b - a);
    if (t.empty()) return false;
    std::string low(t);
    std::transform(low.begin(), low.end(), low.begin(), [](unsigned char c) { return static_cast<char>(std::tolower(c)); });
    std::string body = (low[0] == '+' || low[0] == '-') ? low.substr(1) : low;
    double sign = low[0] == '-' ? -1.0 : 1.0;
    if (body == "inf" || body == "infinity") { out = sign * HUGE_VAL; return true; }
    if (body == "nan") { out = std::nan(""); return true; }
    for (char c : body) if (!(std::isdigit(static_cast<unsigned char>(c)) || c == '.' || c == 'e' || c == '+' || c == '-')) return false;
    char* end = nullptr;
    errno = 0;
    out = std::strtod(t.c_str(), &end);
    return end == t.c_str() + t.size() && end != t.c_str();
}

// --- the frame ------------------------------------------------------------------------------------------------------------

std::uint32_t f32_bits(double x) {
    float y = static_cast<float>(x);
    if (std::isinf(y) && !std::isinf(x)) throw FrameError(pyfloat(x) + " does not fit a binary32");
    std::uint32_t b;
    std::memcpy(&b, &y, 4);
    return b;
}
double bits_f32(std::uint32_t b) { float y; std::memcpy(&y, &b, 4); return static_cast<double>(y); }

std::int64_t raw_of(int slot, const Value& value) {
    if (!(value.is_int() || value.is_float())) throw FrameError("slot " + d(slot) + ": " + pyrepr(value) + " is not a number");
    if (slot == GEAR_SLOT) {
        if (!value.is_int() || value.i < -128 || value.i > 127) throw FrameError("gear " + pyrepr(value) + " is not an int8");
        return value.i;
    }
    return f32_bits(num(value));
}

namespace {
std::uint64_t check_u(const char* name, std::int64_t x, std::uint64_t lo, std::uint64_t hi) {
    if (x < 0 || static_cast<std::uint64_t>(x) < lo || static_cast<std::uint64_t>(x) > hi)
        throw FrameError(fmt("%s %" PRId64 " outside %" PRIu64 "..%" PRIu64, name, x, lo, hi));
    return static_cast<std::uint64_t>(x);
}
void le(std::uint8_t* p, std::uint64_t x, int n) { for (int i = 0; i < n; ++i) p[i] = static_cast<std::uint8_t>(x >> (8 * i)); }
}  // namespace

Frame pack_bits(std::uint64_t seq, std::uint64_t tstamp, std::int64_t profile, std::int64_t digest,
                const std::optional<std::uint32_t> bits[4], const std::optional<std::int64_t>& gear, std::int64_t age) {
    if (seq < 1 || seq > SENTINEL_SEQ - 1) throw FrameError(fmt("seq %" PRIu64 " outside 1..%" PRIu64, seq, SENTINEL_SEQ - 1));
    check_u("profile", profile, 0, 0xFF);
    check_u("digest", digest, 0, 0xFFFFFFFFu);
    check_u("age_ms", age, 0, 0xFFFF);
    Frame f{};
    std::uint8_t flags = 0;
    std::uint32_t raw[4] = {0, 0, 0, 0};
    for (int i = 0; i < 4; ++i)
        if (bits[i]) { raw[i] = *bits[i]; flags = static_cast<std::uint8_t>(flags | (1u << i)); }
    std::int64_t g = 0;
    if (gear) {
        if (*gear < -128 || *gear > 127) throw FrameError(fmt("gear %" PRId64 " outside -128..127", *gear));
        g = *gear;
        flags |= 0x10;
    }
    if (flags == 0 && age != 0) throw FrameError("age " + d(age) + " ms with no value present (the age of no value must be 0)");
    le(f.b, seq, 8);
    le(f.b + 8, tstamp, 8);
    f.b[16] = flags;
    f.b[17] = static_cast<std::uint8_t>(profile);
    le(f.b + 18, static_cast<std::uint64_t>(digest), 4);
    f.b[40] = 4;
    for (int i = 0; i < 4; ++i) le(f.b + 41 + 4 * i, raw[i], 4);
    le(f.b + 57, static_cast<std::uint64_t>(age), 2);
    f.b[59] = static_cast<std::uint8_t>(static_cast<std::int8_t>(g));
    return f;
}

std::pair<std::int64_t, bool> age_field(std::int64_t now_ns, const std::vector<std::int64_t>& samples) {
    if (samples.empty()) return {0, false};
    std::int64_t diff = now_ns - *std::min_element(samples.begin(), samples.end());
    if (diff < 0) return {0, true};
    return {std::min<std::int64_t>(diff / MS, 0xFFFF), false};
}

std::uint32_t fnv1_32(const std::string& data) {
    std::uint32_t h = 0x811C9DC5u;
    for (unsigned char b : data) { h = h * 0x01000193u; h ^= b; }
    return h;
}

std::string hex(const std::uint8_t* p, std::size_t n) {
    static const char* const x = "0123456789abcdef";
    std::string out;
    for (std::size_t i = 0; i < n; ++i) { out += x[p[i] >> 4]; out += x[p[i] & 15]; }
    return out;
}

// --- the contract ---------------------------------------------------------------------------------------------------------

namespace {
struct ValueError : PyError { explicit ValueError(const std::string& m) : PyError("ValueError", m) {} };

bool f32_exact(double x) {
    float y = static_cast<float>(x);
    if (std::isinf(y) && !std::isinf(x)) return false;
    return static_cast<double>(y) == x;
}
std::string abspath(const std::string& p) {
    char buf[PATH_MAX];
    if (::realpath(p.c_str(), buf)) return buf;
    if (!p.empty() && p[0] == '/') return p;
    if (::getcwd(buf, sizeof buf)) return std::string(buf) + "/" + p;
    return p;
}
bool read_file(const std::string& path, std::string& out) {
    std::ifstream f(path, std::ios::binary);
    if (!f) return false;
    std::ostringstream ss;
    ss << f.rdbuf();
    out = ss.str();
    return true;
}
bool int_text(const std::string& t, std::int64_t& out) {          // str(int(x)) of a 64-bit int: an optional '-', digits
    std::size_t i = !t.empty() && t[0] == '-' ? 1 : 0;
    if (i == t.size() || t.size() > 19 + i) return false;
    for (std::size_t k = i; k < t.size(); ++k) if (t[k] < '0' || t[k] > '9') return false;
    errno = 0;
    long long v = std::strtoll(t.c_str(), nullptr, 10);
    if (errno == ERANGE) return false;
    out = v;
    return true;
}
}  // namespace

const Value* Contract::row(std::int64_t id) const {
    for (const auto& r : profiles) {
        const Value* i = get(r, "id");
        if (i && i->is_int() && i->i == id) return &r;
    }
    return nullptr;
}

Profile Profile::from_row(const Value& row) {
    static const char* const numeric[] = {"v_max", "a_max", "delta_max", "v26_lo", "v26_hi", "ay26_max", "tol26", "v_tol"};
    for (const char* k : {"id", "l_mm", "v_max", "a_max", "delta_max", "v26_lo", "v26_hi", "ay26_max", "tol26", "v_tol"})
        if (!has(row, k)) throw PyError("KeyError", pystr_repr(k));
    Value vals[8];
    for (int i = 0; i < 8; ++i) vals[i] = *get(row, numeric[i]);
    if (vals[5].is_null()) vals[5] = Vf(0.0);
    const Value& id = *get(row, "id");
    const Value& l = *get(row, "l_mm");
    std::vector<std::string> bad;
    if (!id.is_int()) bad.push_back("id " + pyrepr(id) + " not an int");
    if (!l.is_int() || l.i < 1000 || l.i > 6000) bad.push_back("l_mm " + pyrepr(l) + " not an integer in 1000..6000");
    std::vector<std::string> nonnum;
    for (int i = 0; i < 8; ++i) if (!is_num(vals[i])) nonnum.push_back(numeric[i]);
    if (!nonnum.empty()) {
        bad.push_back(join(nonnum, ", ") + " must be numbers (not bool)");
        throw ValueError("profile " + pyrepr(id) + ": " + join(bad, "; "));
    }
    Profile p;
    p.id = id.is_int() ? id.i : 0;
    p.l_mm = l.is_int() ? l.i : 0;
    double* f[8] = {&p.v_max, &p.a_max, &p.delta_max, &p.v26_lo, &p.v26_hi, &p.ay26_max, &p.tol26, &p.v_tol};
    for (int i = 0; i < 8; ++i) *f[i] = num(vals[i]);
    const int pos[] = {0, 1, 6, 7};                       // v_max, a_max, tol26, v_tol
    for (int i : pos) if (!(*f[i] > 0)) bad.push_back(std::string(numeric[i]) + " " + pyrepr(vals[i]) + " not > 0");
    if (!(0 < p.delta_max && p.delta_max <= 57.0)) bad.push_back("delta_max " + pyrepr(vals[2]) + " not in (0, 57.0] (the tan domain)");
    if (!(0 < p.v26_lo && p.v26_lo < p.v26_hi)) bad.push_back("need 0 < v26_lo < v26_hi, got " + pyrepr(vals[3]) + ", " + pyrepr(vals[4]));
    const double tol_min = 1.0e-5 * 1.0e5;
    if (p.tol26 < tol_min) bad.push_back("tol26 " + pyrepr(vals[6]) + " below " + pyfloat(tol_min) + " (the rule-26 error bound 1e-05 x 100000.0)");
    const int f32l[] = {0, 1, 2, 3, 4, 7};
    for (int i : f32l)
        if (!f32_exact(*f[i])) bad.push_back(std::string(numeric[i]) + " " + pyrepr(vals[i]) + " is not exactly representable in binary32");
    if (!(p.ay26_max == 0.0 || p.ay26_max > 0)) bad.push_back("ay26_max " + pyrepr(vals[5]) + " not 0.0 (no bound) or > 0");
    if (!bad.empty()) throw ValueError("profile " + pyrepr(id) + ": " + join(bad, "; "));
    return p;
}

std::string default_gen() {
    const char* g = std::getenv("SDV_GEN");
    return (g && *g) ? g : "/app/sdv-out/gen";
}

Contract load_contract(const std::string& gen_dir) {
    Contract c;
    c.path = abspath(gen_dir + "/vss_contract.py");
    std::string py, js;
    struct stat st;
    if (::stat(c.path.c_str(), &st) != 0 || !S_ISREG(st.st_mode) || !read_file(c.path, py))
        throw ContractError("no generated contract at " + c.path + ": run sdv/vss/generate.py (sdv/vss/README.md)");
    std::string jpath = c.path.substr(0, c.path.size() - 3) + ".json";
    Value doc;
    std::string err;
    if (!read_file(jpath, js) || !sdv::json::parse(js, doc, err))
        throw ContractError("no readable vss_contract.json beside " + c.path + ": write it with sdv/cpp/bridge/contract_json.py");
    c.sha256 = sdv::sha256_hex(py);
    const Value* fmt_ = get(doc, "format");
    const Value* src = get(doc, "source_sha256");
    const Value* m = get(doc, "module");
    if (!fmt_ || !fmt_->is_string() || fmt_->s != "bridgecpp-contract" || !m || !m->is_object())
        throw ContractError(jpath + ": not a bridgecpp-contract document");
    if (!src || !src->is_string() || src->s != c.sha256)
        throw ContractError(jpath + " is not the JSON of the vss_contract.py beside it (a stale JSON): run sdv/cpp/bridge/contract_json.py");
    auto need = [&](const char* k) -> const Value& {
        const Value* v = get(*m, k);
        if (!v) throw ContractError(jpath + ": the module has no " + k);
        return *v;
    };
    auto strs = [&](const char* k) {
        std::vector<std::string> out;
        for (const auto& x : need(k).a) out.push_back(x.s);
        return out;
    };
    c.project_branch = need("PROJECT_BRANCH").s;
    c.slot_paths = strs("SLOT_PATHS");
    c.slot_datatypes = strs("SLOT_DATATYPES");
    for (const auto& x : need("SLOT_UIDS").a) c.slot_uids.push_back(x.i);
    c.catalog_digest = static_cast<std::uint32_t>(need("CATALOG_DIGEST").i);
    c.age_max_ms = need("AGE_MAX_MS").i;
    c.spread_exceeded_ms = need("SPREAD_EXCEEDED_MS").i;
    for (const auto& kv : need("ATTRIBUTION_SPREAD_MS").o) {          // contract_json.py writes each key as str(int)
        std::int64_t key = 0;
        if (!int_text(kv.first, key) || !kv.second.is_int())
            throw ContractError(jpath + ": ATTRIBUTION_SPREAD_MS has a key that is not an integer: " + pystr_repr(kv.first));
        c.attribution_spread_ms[key] = kv.second.i;
    }
    c.deg_per_rad = num(need("DEG_PER_RAD"));
    c.rad_per_deg = num(need("RAD_PER_DEG"));
    c.m_per_mm = num(need("M_PER_MM"));
    c.profiles = need("PROFILES").a;
    for (const auto& x : need("COMPILED_PROFILE_IDS").a) c.compiled_ids.push_back(x.i);
    if (c.slot_uids.size() != N_SLOTS)
        throw ContractError(c.path + ": SLOT_UIDS has " + d(static_cast<std::int64_t>(c.slot_uids.size())) + " entries, not 5 (one per kind 4 slot)");
    std::string le4;
    for (auto u : c.slot_uids) for (int i = 0; i < 4; ++i) le4 += static_cast<char>((static_cast<std::uint64_t>(u) >> (8 * i)) & 0xFF);
    if (fnv1_32(le4) != static_cast<std::uint32_t>(need("CATALOG_DIGEST").i) || need("CATALOG_DIGEST").i > 0xFFFFFFFFll)
        throw ContractError(c.path + ": CATALOG_DIGEST is not FNV-1 32 of its SLOT_UIDS (a hand-edited contract?)");
    return c;
}

Tables Tables::from_contract(const Contract& c) {
    Tables t;
    for (auto pid : c.compiled_ids) {
        const Value* r = c.row(pid);
        if (!r) throw PyError("KeyError", pystr_repr("profile " + d(pid) + " is not in the generated table"));
        t.profiles[pid] = Profile::from_row(*r);
    }
    if (t.profiles.count(0)) throw ValueError("profile id 0 is reserved and never bound");
    t.deg_per_rad = c.deg_per_rad;
    t.rad_per_deg = c.rad_per_deg;
    t.m_per_mm = c.m_per_mm;
    return t;
}

double vss_tan(double x) {
    if (!(x >= 0.0 && x <= 1.0)) throw ValueError("vss_tan: " + pyfloat(x) + " outside [0, 1.0] rad (a profile invariant is broken)");
    double sc[7], cc[8], fact = 1.0;
    for (int k = 0; k <= 14; ++k) {
        if (k > 0) fact *= k;
        if (k % 2 == 0) cc[k / 2] = ((k / 2) % 2 ? -1.0 : 1.0) / fact;
        else sc[k / 2] = ((k / 2) % 2 ? -1.0 : 1.0) / fact;
    }
    double x2 = x * x;
    double s = sc[6];
    for (int i = 5; i >= 0; --i) s = sc[i] + x2 * s;
    s = x * s;
    double co = cc[7];
    for (int i = 6; i >= 0; --i) co = cc[i] + x2 * co;
    return s / co;
}

std::pair<double, double> kinematics(double av, double ad, std::int64_t l_mm, const Tables& t) {
    double l_m = static_cast<double>(l_mm) * t.m_per_mm;
    double kin = t.deg_per_rad * av * vss_tan(ad * t.rad_per_deg) / l_m;
    double ay = av * kin * t.rad_per_deg;
    return {kin, ay};
}

std::vector<std::string> writeback_leaves() { return std::vector<std::string>(std::begin(LEAVES), std::end(LEAVES)); }

std::map<std::string, std::string> writeback_paths(const Contract& c) {
    std::map<std::string, std::string> out;
    for (const char* l : LEAVES) out[l] = c.project_branch + ".Monitor.VssClaim." + l;
    return out;
}

// --- the run-level items --------------------------------------------------------------------------------------------------

Config Config::from_header(const Value& header, const std::string& host, std::int64_t port, const std::optional<std::string>& lock) {
    std::vector<std::string> missing;
    for (const char* k : {"bridge_mode", "profile_id", "profile_source", "source_vehicle", "age_max_ms"})
        if (!has(header, k)) missing.push_back(k);
    if (!missing.empty()) throw BridgeError("run header lacks " + join(missing, ", "));
    Config c;
    c.host = host;
    c.port = port;
    c.mode = *get(header, "bridge_mode");
    c.profile_id = *get(header, "profile_id");
    c.profile_source = *get(header, "profile_source");
    c.source_vehicle = *get(header, "source_vehicle");
    const Value* w = get(header, "demo_odd_window");
    c.has_demo = w && !w->is_null();
    if (c.has_demo) c.demo_odd_window = *w;
    c.header_age_max_ms = *get(header, "age_max_ms");
    c.has_header_age = !c.header_age_max_ms.is_null();
    c.lock_path = lock;
    return c;
}

Bound bind(const Config& cfg, const Contract& c) {
    Bound out;
    auto& problems = out.problems;
    if (!one_of(cfg.mode, MODES)) problems.push_back("bridge mode " + pyrepr(cfg.mode) + " is not one of " + joined(MODES));
    if (!one_of(cfg.profile_source, PROFILE_SOURCES))
        problems.push_back("profile source " + pyrepr(cfg.profile_source) + " is not one of " + joined(PROFILE_SOURCES));
    if (!(0 < cfg.port && cfg.port < 65536)) problems.push_back("port " + d(cfg.port));
    try {
        out.tables = Tables::from_contract(c);
    } catch (const PyError& e) {
        if (e.type != "KeyError" && e.type != "ValueError") throw;
        problems.push_back(std::string("extra profile ids (): ") + e.what());
        out.tables.reset();
        return out;
    }
    const Tables& tables = *out.tables;
    auto bound = [&](const Value& pid, const std::string& what) -> const Profile* {
        if (!pid.is_int() || pid.i < 0 || pid.i > 0xFF) problems.push_back(what + " " + pyrepr(pid) + " is not a profile id (0..255)");
        else if (pid.i == 0) problems.push_back(what + " 0 is reserved and never bound (spec 5.1)");
        else if (!c.row(pid.i)) problems.push_back(what + " " + d(pid.i) + " is not in the generated profile table");
        else if (!tables.profiles.count(pid.i)) {
            std::vector<std::string> ids;
            for (auto i : c.compiled_ids) ids.push_back(d(i));
            problems.push_back(what + " " + d(pid.i) + " is generated but not compiled into the guest (compiled: " + join(ids, ", ") +
                               "); the guest would answer 8");
        } else return &tables.profiles.at(pid.i);
        return nullptr;
    };
    const Profile* pr = bound(cfg.profile_id, "profile");
    const Value* name = get(cfg.source_vehicle, "name");
    const Value* wb = get(cfg.source_vehicle, "wheelbase_mm");
    bool sv = name && name->is_string() && wb && wb->is_int();
    if (!sv) problems.push_back("the declared source vehicle must give its name and its wheelbase_mm (spec 5.6)");
    if (pr && sv && wb->i != pr->l_mm)
        problems.push_back("the declared source vehicle " + pyrepr(*name) + " has wheelbase " + d(wb->i) + " mm, not profile " + d(pr->id) +
                           "'s L " + d(pr->l_mm) + " mm (spec 5.6, 14.4)");
    if (cfg.has_header_age && !num_eq(cfg.header_age_max_ms, c.age_max_ms))
        problems.push_back("the run header's age_max_ms " + pyrepr(cfg.header_age_max_ms) + " is not the generated AGE_MAX_MS " + d(c.age_max_ms));
    if (cfg.has_demo) {
        const Value& w = cfg.demo_odd_window;
        std::vector<std::string> keys = w.is_object() ? sorted_keys(w) : std::vector<std::string>();
        if (!w.is_object() || keys != std::vector<std::string>{"duration_s", "profile_id", "start_s"}) {
            problems.push_back("demo_odd_window must be {profile_id, start_s, duration_s}, not " + pyrepr(w));
        } else {
            const Profile* dp = bound(*w.get("profile_id"), "demo_odd_window profile");
            const Value* row = dp ? c.row(dp->id) : nullptr;
            const Value* limit = row ? get(*row, "run_window_max_ms") : nullptr;
            if (dp && !limit) problems.push_back("profile " + d(dp->id) + " has no generated run window (run_window_max_ms): it is not a demo-ODD profile");
            const Value& st = *w.get("start_s");
            const Value& du = *w.get("duration_s");
            if (!(is_num(st) && num(st) >= 0)) problems.push_back("demo_odd_window start_s " + pyrepr(st) + " must be >= 0");
            else if (!(num(st) < 9223372036.854775808)) problems.push_back("demo_odd_window start_s " + pyrepr(st) + " must be finite, and under 2^63 ns");
            if (!(is_num(du) && num(du) > 0)) problems.push_back("demo_odd_window duration_s " + pyrepr(du) + " must be > 0");
            else if (limit && (du.is_int() ? du.i > limit->i / 1000 : du.f * 1000 > static_cast<double>(limit->i)))
                problems.push_back("demo_odd_window of " + pyrepr(du) + " s exceeds profile " + d(dp ? dp->id : 0) +
                                   "'s generated run window of " + d(limit->i) + " ms (spec 5.7)");
            if (dp && sv && wb->i != dp->l_mm)
                problems.push_back("the demo profile " + d(dp->id) + "'s L " + d(dp->l_mm) + " mm is not the declared source vehicle's wheelbase");
        }
    }
    return out;
}

Value ScriptStep::record() const {
    Obj o{{"at_ns", V(at_ns)}, {"call", V(call)}};
    if (call == "inject") { o.push_back({"mode", V(mode)}); o.push_back({"frames", V(frames)}); }
    return O(o);
}

std::vector<ScriptStep> parse_script(const Value& doc) {
    bool fmt_ok = false;
    if (doc.is_object()) {
        const Value* f = doc.get("format");
        fmt_ok = f && num_eq(*f, 1);
    }
    if (!doc.is_object() || sorted_keys(doc) != std::vector<std::string>{"format", "steps"} || !fmt_ok) {
        std::string shown = doc.is_object() ? list_repr(sorted_keys(doc)) : pyrepr(doc);
        throw BridgeError("a script is {\"format\": 1, \"steps\": [...]}, not " + shown);
    }
    const Value& steps = *doc.get("steps");
    if (!steps.is_array()) throw BridgeError("a script's steps are a list");
    std::vector<ScriptStep> out;
    std::int64_t n = 0;
    for (const auto& s : steps.a) {
        ++n;
        if (!s.is_object()) throw BridgeError("script step " + d(n) + " is not an object: " + pyrepr(s));
        const Value* call = s.get("call");
        if (!call || !one_of(*call, SCRIPT_CALLS))
            throw BridgeError("script step " + d(n) + ": call " + (call ? pyrepr(*call) : "None") + " is not one of " + joined(SCRIPT_CALLS));
        std::vector<std::string> keys = call->s == "inject" ? std::vector<std::string>{"at_ns", "call", "frames", "mode"}
                                                            : std::vector<std::string>{"at_ns", "call"};
        if (sorted_keys(s) != keys)
            throw BridgeError("script step " + d(n) + " (" + call->s + ") has keys " + list_repr(sorted_keys(s)) + ", not " + list_repr(keys));
        const Value& at = *s.get("at_ns");
        if (!at.is_int() || at.i < 0)
            throw BridgeError("script step " + d(n) + ": at_ns " + pyrepr(at) + " is not an int >= 0 (ns after the script's origin)");
        if (!out.empty() && at.i < out.back().at_ns)
            throw BridgeError("script step " + d(n) + " at " + d(at.i) + " ns comes before step " + d(n - 1) + " at " + d(out.back().at_ns) +
                              " ns: steps run in order");
        if (!out.empty() && out.back().call == "end") throw BridgeError("script step " + d(n) + " follows the end step: end is the last");
        ScriptStep st;
        st.at_ns = at.i;
        st.call = call->s;
        if (st.call == "inject") {
            const Value& mode = *s.get("mode");
            const Value& frames = *s.get("frames");
            if (!one_of(mode, INJECTIONS))
                throw BridgeError("script step " + d(n) + ": injection " + pyrepr(mode) + " is not one of " + joined(INJECTIONS));
            if (!frames.is_int() || frames.i < 1) throw BridgeError("script step " + d(n) + ": frames " + pyrepr(frames) + " is not an int >= 1");
            st.mode = mode.s;
            st.frames = frames.i;
        }
        out.push_back(st);
    }
    return out;
}

// --- logs -----------------------------------------------------------------------------------------------------------------

EventLog::EventLog(const std::string& path) { if (!path.empty()) open(path); }

void EventLog::open(const std::string& path) {
    std::lock_guard<std::mutex> fg(flock_);
    if (f_) std::fclose(f_);
    f_ = std::fopen(path.c_str(), "a");
    if (!f_) throw OSErr(errno, path);
}
EventLog::~EventLog() { close(); }

void EventLog::set_writer(std::thread::id id, bool on) {
    {
        std::lock_guard<std::mutex> g(lock_);
        writer_ = id;
        writer_set_ = on;
    }
    if (!on) flush();
}

Value EventLog::write(const std::string& event, Obj fields) {
    Obj o{{"event", V(event)}, {"t_mono", V(sdv::clock::mono_ns())}};
    for (auto& f : fields) o.push_back(std::move(f));
    Value rec = O(std::move(o));
    bool mine;
    {
        std::lock_guard<std::mutex> g(lock_);
        records_.push_back(rec);
        if (f_) pending_.push_back(rec);
        mine = !writer_set_ || writer_ == std::this_thread::get_id();
    }
    if (mine) flush();
    return rec;
}

void EventLog::flush() {
    std::lock_guard<std::mutex> fg(flock_);
    std::vector<Value> pending;
    {
        std::lock_guard<std::mutex> g(lock_);
        pending.swap(pending_);
    }
    if (!f_ || err_) return;
    for (const auto& r : pending) {
        std::string line = dumps_sorted_compact(r) + "\n";
        if (std::fwrite(line.data(), 1, line.size(), f_) != line.size() || std::fflush(f_) != 0) { err_ = errno ? errno : EIO; return; }
    }
}

void EventLog::close() {
    {
        std::lock_guard<std::mutex> g(lock_);
        writer_set_ = false;
    }
    flush();
    std::lock_guard<std::mutex> fg(flock_);
    if (f_) { if (std::fclose(f_) != 0 && !err_) err_ = errno ? errno : EIO; f_ = nullptr; }
}

std::vector<Value> EventLog::records() const { std::lock_guard<std::mutex> g(lock_); return records_; }

// --- packing and accounting -----------------------------------------------------------------------------------------------

const char* const COUNTERS[] = {"ticks", "ticks_empty", "ticks_paused", "tick_overruns", "packed", "replied", "accepted", "rejected",
                                "drop", "lost_on_reconnect", "age_negative", "age_over_max", "spread_exceeded", "r26_skip_window",
                                "r26_skip_ay", "r21", "r21_injected", "injected", "demo_odd_frames", "sends", "peer_checks", "connects",
                                "reconnects", "connect_failures", "lock_busy", "reply_timeouts", "reply_invalid", "stray_bytes"};
const int N_COUNTERS = static_cast<int>(sizeof COUNTERS / sizeof COUNTERS[0]);

ClaimCore::ClaimCore(const Config& cfg, const Contract& c, const Tables& t, EventLog& log)
    : cfg_(cfg), c_(c), t_(t), log_(log), stamp_(cfg.is_stamp()) {
    for (int i = 0; i < N_COUNTERS; ++i) n_[COUNTERS[i]] = 0;
    if (cfg.has_demo) {
        const Value& w = cfg.demo_odd_window;
        window_ = std::make_tuple(w.get("profile_id")->i, static_cast<std::int64_t>(std::nearbyint(num(*w.get("start_s")) * 1e9)),
                                  static_cast<std::int64_t>(std::nearbyint(num(*w.get("duration_s")) * 1e9)));
    }
}

std::int64_t& ClaimCore::n(const std::string& k) { return n_.at(k); }
std::int64_t ClaimCore::get(const std::string& k) const { return n_.at(k); }

void ClaimCore::set_injection(const std::string& mode, std::optional<std::int64_t> frames) {
    std::lock_guard<std::mutex> g(inject_lock_);
    inject_ = mode;
    inject_left_ = mode.empty() ? std::nullopt : frames;
}

std::string ClaimCore::take_injection() {
    std::lock_guard<std::mutex> g(inject_lock_);
    std::string mode = inject_;
    if (!mode.empty() && inject_left_) {
        *inject_left_ -= 1;
        if (*inject_left_ <= 0) { inject_.clear(); inject_left_.reset(); }
    }
    return mode;
}

std::pair<std::int64_t, bool> ClaimCore::profile_at(std::int64_t mono) {
    if (!window_ || !first_mono_) return {cfg_.profile_id.i, false};
    std::int64_t pid = std::get<0>(*window_), start = std::get<1>(*window_), dur = std::get<2>(*window_);
    std::int64_t el = mono - *first_mono_;
    if (start <= el && el - start < dur) return {pid, true};
    return {cfg_.profile_id.i, false};
}

PackedP ClaimCore::tick(const Snapshot& snap, std::int64_t src_now, std::int64_t mono) {
    if (std::all_of(snap.begin(), snap.end(), [](const std::optional<Held>& s) { return !s; })) {
        n_["ticks"] += 1;
        n_["ticks_empty"] += 1;
        return nullptr;
    }
    PackedP p = pack(snap, src_now, mono);
    enqueue(p);
    return p;
}

PackedP ClaimCore::pack(const Snapshot& snap, std::int64_t src_now, std::int64_t mono) {
    if (next_seq_ >= SENTINEL_SEQ) throw BridgeError("seq would reach the sentinel 0xffffffffffffffff: a new run starts from 1");
    std::int64_t seq = static_cast<std::int64_t>(next_seq_);
    if (!first_mono_) first_mono_ = mono;
    std::vector<std::int64_t> times;
    for (const auto& s : snap) if (s) times.push_back(s->t_ns);
    auto age = age_field(src_now, times);
    std::int64_t oldest = *std::min_element(times.begin(), times.end());
    std::int64_t age_slot = 0;
    for (int i = 0; i < N_SLOTS; ++i) if (snap[static_cast<std::size_t>(i)] && snap[static_cast<std::size_t>(i)]->t_ns == oldest) { age_slot = i; break; }
    std::optional<std::uint32_t> bits[4];
    for (int i = 0; i < 4; ++i) if (snap[static_cast<std::size_t>(i)]) bits[i] = static_cast<std::uint32_t>(snap[static_cast<std::size_t>(i)]->raw);
    std::optional<std::int64_t> gear;
    if (snap[GEAR_SLOT]) gear = snap[GEAR_SLOT]->raw;
    auto pa = profile_at(mono);
    std::int64_t profile = pa.first;
    bool demo = pa.second;
    std::int64_t digest = c_.catalog_digest;
    std::string inject = take_injection();
    std::int64_t honest = profile;
    if (inject == "nan") bits[0] = QUIET_NAN_BITS;
    else if (inject == "digest") digest ^= 1;
    else if (inject == "profile0") { profile = 0; demo = false; }
    Frame f = pack_bits(static_cast<std::uint64_t>(seq), static_cast<std::uint64_t>(mono), profile, digest, bits, gear, age.first);
    if (inject == "reserved") f.b[FRAME_HEADER_BYTES + P_FLAGS] |= RESERVED_FLAG;
    next_seq_ += 1;
    n_["packed"] += 1;
    n_["ticks"] += 1;
    auto ic = intake_counters(seq, snap, honest);
    if (age.second) { n_["age_negative"] += 1; log_.write("age-negative", {{"seq", V(seq)}}); }
    if (age.first > c_.age_max_ms) {
        n_["age_over_max"] += 1;
        log_.write("age-over-max", {{"seq", V(seq)}, {"age_ms", V(age.first)}, {"slot", V(age_slot)}});
    }
    if (!inject.empty()) n_["injected"] += 1;
    if (demo) {
        n_["demo_odd_frames"] += 1;
        this->demo.frames += 1;
        if (!this->demo.first_seq) this->demo.first_seq = seq;
        this->demo.last_seq = seq;
    } else if (this->demo.first_seq && !this->demo.logged && inject.empty()) {
        log_demo_window();
    }
    auto p = std::make_shared<Packed>();
    p->seq = seq;
    p->frame = f;
    p->profile = profile;
    p->inject = inject;
    p->demo = demo;
    p->age_ms = age.first;
    p->age_slot = age_slot;
    p->spread_ns = ic.first;
    p->a_y_kin = ic.second;
    p->src_now_ns = src_now;
    p->tstamp_ns = mono;
    return p;
}

void ClaimCore::log_demo_window() {
    if (!demo.first_seq || demo.logged) return;
    demo.logged = true;
    log_.write("demo-odd-window", {{"profile_id", V(std::get<0>(*window_))}, {"first_seq", V(*demo.first_seq)},
                                   {"last_seq", V(*demo.last_seq)}, {"frames", V(demo.frames)}});
}

std::pair<std::optional<std::int64_t>, std::optional<double>> ClaimCore::intake_counters(std::int64_t seq, const Snapshot& snap,
                                                                                         std::int64_t pid) {
    for (int i : RULE26_SLOTS) if (!snap[static_cast<std::size_t>(i)]) return {std::nullopt, std::nullopt};
    std::int64_t lo = INT64_MAX, hi = INT64_MIN;
    for (int i : RULE26_SLOTS) { lo = std::min(lo, snap[static_cast<std::size_t>(i)]->t_ns); hi = std::max(hi, snap[static_cast<std::size_t>(i)]->t_ns); }
    std::int64_t spread = hi - lo;
    if (spread > c_.spread_exceeded_ms * MS) {
        n_["spread_exceeded"] += 1;
        log_.write("spread-exceeded", {{"seq", V(seq)}, {"spread_ns", V(spread)}});
    }
    auto it = t_.profiles.find(pid);
    std::uint32_t b0 = static_cast<std::uint32_t>(snap[0]->raw), b2 = static_cast<std::uint32_t>(snap[2]->raw),
                  b3 = static_cast<std::uint32_t>(snap[3]->raw);
    if (it == t_.profiles.end() || !f32_finite_bits(b0) || !f32_finite_bits(b2) || !f32_finite_bits(b3)) return {spread, std::nullopt};
    const Profile& pr = it->second;
    double av = dabs(bits_f32(b0)), ad = dabs(bits_f32(b2));
    if (!(pr.v26_lo <= av && av <= pr.v26_hi)) { n_["r26_skip_window"] += 1; return {spread, std::nullopt}; }
    if (ad > pr.delta_max) return {spread, std::nullopt};
    double ay = kinematics(av, ad, pr.l_mm, t_).second;
    if (pr.ay26_max != 0.0 && ay > pr.ay26_max) n_["r26_skip_ay"] += 1;
    return {spread, ay};
}

void ClaimCore::enqueue(PackedP p) {
    if (queued) drop(queued, "replaced");
    queued = std::move(p);
}
PackedP ClaimCore::take() { PackedP p = queued; queued.reset(); return p; }

void ClaimCore::drop(const PackedP& p, const std::string& why) {
    n_["drop"] += 1;
    dropped_seqs.push_back(p->seq);
    log_.write("dropped", {{"seq", V(p->seq)}, {"why", V(why)}});
}

void ClaimCore::lost(const PackedP& p, const std::string& why) {
    n_["lost_on_reconnect"] += 1;
    lost_seqs.push_back(p->seq);
    log_.write("lost", {{"seq", V(p->seq)}, {"why", V(why)}, {"sent_mono", p->sent_mono ? V(*p->sent_mono) : Vnull()}});
}

std::optional<std::string> ClaimCore::reply_problem(const Packed& p, const std::vector<std::uint8_t>& data) const {
    const std::size_t h = FRAME_HEADER_BYTES;
    if (data.size() != FRAME_TOTAL_BYTES) return "a reply of " + d(static_cast<std::int64_t>(data.size())) + " bytes";
    std::vector<std::string> diff;
    for (std::size_t i = 0; i < data.size() && diff.size() < 8; ++i) {
        bool free_ = i == h + P_VERDICT || i == h + P_REASON || (stamp_ && i >= h + STAMP_LO && i < h + STAMP_HI);
        if (!free_ && data[i] != p.frame.b[i]) diff.push_back(d(static_cast<std::int64_t>(i)));
    }
    if (!diff.empty()) return "bytes [" + join(diff, ", ") + "] differ from the request (seq " + d(p.seq) + ")";
    int verdict = data[h + P_VERDICT], reason = data[h + P_REASON];
    if ((verdict != 0 && verdict != 1) || ((verdict == 0) != (reason == RSN_OK)))
        return "verdict " + d(verdict) + " with reason " + d(reason);
    return std::nullopt;
}

std::pair<bool, Value> ClaimCore::reply(const PackedP& p, const std::vector<std::uint8_t>& data) {
    auto problem = reply_problem(*p, data);
    if (problem) {
        n_["reply_invalid"] += 1;
        log_.write("reply-invalid", {{"seq", V(p->seq)}, {"why", V(*problem)}});
        lost(p, "invalid reply");
        return {false, O({{"why", V(*problem)}})};
    }
    const std::size_t h = FRAME_HEADER_BYTES;
    std::int64_t verdict = data[h + P_VERDICT], reason = data[h + P_REASON];
    n_["replied"] += 1;
    replied_seqs.push_back(p->seq);
    by_reason_[reason] += 1;
    last = std::make_tuple(verdict, reason, p->seq);
    Obj rec{{"seq", V(p->seq)}, {"verdict", V(verdict)}, {"reason", V(reason)}, {"profile", V(p->profile)},
            {"inject", p->inject.empty() ? Vnull() : V(p->inject)}, {"demo", Vb(p->demo)}, {"age_ms", V(p->age_ms)},
            {"src_now_ns", V(p->src_now_ns)}, {"tstamp_ns", V(p->tstamp_ns)}, {"frame", V(hex(p->frame.b, 64))}};
    if (verdict == 0) n_["accepted"] += 1;
    else {
        n_["rejected"] += 1;
        by_origin_[!p->inject.empty() ? "injected" : p->demo ? "demo_odd" : "other"] += 1;
    }
    if (reason == RSN_VSS_CATALOG) {
        n_["r21"] += 1;
        if (!p->inject.empty()) n_["r21_injected"] += 1;
        if (!r21_logged_) {
            r21_logged_ = true;
            std::string msg = "reason 21 vss-catalog-mismatch at seq " + d(p->seq) + ": the guest's catalogue digest is not this bridge's " +
                              fmt("0x%08X", c_.catalog_digest) + "; sending goes on (every frame is still judged); the run fails its exit condition" +
                              (p->inject.empty() ? "" : " (this frame was injected)");
            log_.write("catalog-mismatch", {{"seq", V(p->seq)}, {"injected", Vb(!p->inject.empty())}, {"note", V(msg)},
                                            {"counted", V("every 21 is counted (r21); this line is written once")}});
            std::fprintf(stderr, "vss_claim_bridge: %s\n", msg.c_str());
            std::fflush(stderr);
        }
    }
    if (reason == RSN_VSS_YAW) {
        auto it = c_.attribution_spread_ms.find(p->profile);
        rec.push_back({"spread_ns", p->spread_ns ? V(*p->spread_ns) : Vnull()});
        rec.push_back({"attribution_spread_ms", it != c_.attribution_spread_ms.end() ? V(it->second) : Vnull()});
        rec.push_back({"attributed", Vb(it != c_.attribution_spread_ms.end() && p->spread_ns && *p->spread_ns > it->second * MS)});
    }
    if (stamp_) {
        std::uint64_t tin = 0, tout = 0;
        for (int i = 7; i >= 0; --i) {
            tin = (tin << 8) | data[h + P_T_IN + static_cast<std::size_t>(i)];
            tout = (tout << 8) | data[h + P_T_OUT + static_cast<std::size_t>(i)];
        }
        rec.push_back({"t_in_ns", Value::unsigned_integer(tin)});
        rec.push_back({"t_out_ns", Value::unsigned_integer(tout)});
    }
    return {true, O(rec)};
}

Value ClaimCore::seq_partition() const {
    std::set<std::int64_t> r(replied_seqs.begin(), replied_seqs.end()), dd(dropped_seqs.begin(), dropped_seqs.end()),
        lo(lost_seqs.begin(), lost_seqs.end()), all;
    all.insert(r.begin(), r.end());
    all.insert(dd.begin(), dd.end());
    all.insert(lo.begin(), lo.end());
    bool disjoint = r.size() + dd.size() + lo.size() == all.size() &&
                    all.size() == replied_seqs.size() + dropped_seqs.size() + lost_seqs.size();
    std::int64_t packed = n_.at("packed");
    bool whole = static_cast<std::int64_t>(all.size()) == packed && (all.empty() || (*all.begin() == 1 && *all.rbegin() == packed));
    return O({{"holds", Vb(disjoint && whole)}, {"disjoint", Vb(disjoint)}, {"covers_1_to_packed", Vb(whole)},
              {"gaps_in_replied", V(packed - static_cast<std::int64_t>(r.size()))}});
}

Value ClaimCore::counters() const {
    Obj o;
    for (int i = 0; i < N_COUNTERS; ++i) o.push_back({COUNTERS[i], V(n_.at(COUNTERS[i]))});
    return O(o);
}
Value ClaimCore::by_reason() const {
    Obj o;
    for (const auto& kv : by_reason_) o.push_back({d(kv.first), V(kv.second)});
    return O(o);
}
Value ClaimCore::rejected_by_origin() const {
    Obj o;
    for (const auto& kv : by_origin_) o.push_back({kv.first, V(kv.second)});
    return O(o);
}
Value ClaimCore::demo_record(bool with_logged) const {
    Obj o{{"first_seq", demo.first_seq ? V(*demo.first_seq) : Vnull()}, {"last_seq", demo.last_seq ? V(*demo.last_seq) : Vnull()},
          {"frames", V(demo.frames)}};
    if (with_logged) o.push_back({"logged", Vb(demo.logged)});
    return O(o);
}

// --- the scenario lock ----------------------------------------------------------------------------------------------------

namespace {
std::string file_kind(mode_t m) {
    if (S_ISCHR(m)) return "a character device";
    if (S_ISBLK(m)) return "a block device";
    if (S_ISFIFO(m)) return "a FIFO";
    if (S_ISSOCK(m)) return "a socket";
    if (S_ISDIR(m)) return "a directory";
    return fmt("of file type %#o", static_cast<unsigned>(m & S_IFMT));
}
std::string lock_hint(int e, bool must) {
    if (!must) return "";
    std::string env = LOCK_MUST_EXIST_ENV;
    if (e == ENOENT)
        return " (" + env + "=1: the bridge never creates it; it must be the host's lock file, bind-mounted there with --mount "
               "type=bind,src=<the host's file>,dst=" + DEFAULT_LOCK_PATH + ")";
    if (e == EACCES || e == EPERM)
        return " (" + env + "=1: the file is there, but this user cannot open it read-write: run the container as the host file's "
               "owner, --user UID:GID)";
    if (e == EROFS) return " (" + env + "=1: the file is mounted read-only; mount it read-write)";
    if (e == EISDIR)
        return " (" + env + "=1: a directory, which `docker run -v` leaves for a missing host file; create the host's file first and "
               "mount it with --mount type=bind, which refuses a missing source)";
    return "";
}
}  // namespace

int ScenarioLock::open_checked() {
    int fd = ::open(path.c_str(), O_RDWR | O_CLOEXEC | (create ? O_CREAT : 0), 0644);
    if (fd < 0) throw OSErr(errno, path);
    struct stat st;
    if (::fstat(fd, &st) != 0) { int e = errno; ::close(fd); throw OSErr(e); }
    if (!S_ISREG(st.st_mode)) {
        ::close(fd);
        throw BridgeError("the scenario lock " + path + " is " + file_kind(st.st_mode) + ", not a regular file: an flock there is no scenario lock",
                          "LockFileError");
    }
    return fd;
}
void ScenarioLock::probe() { ::close(open_checked()); }
bool ScenarioLock::acquire() {
    if (fd_ >= 0) return true;
    int fd = open_checked();
    if (::flock(fd, LOCK_EX | LOCK_NB) != 0) {
        int e = errno;
        ::close(fd);
        if (e == EWOULDBLOCK) return false;
        throw OSErr(e);
    }
    fd_ = fd;
    return true;
}
void ScenarioLock::release() {
    if (fd_ < 0) return;
    int fd = fd_;
    fd_ = -1;
    ::flock(fd, LOCK_UN);
    ::close(fd);
}

LockEnv LockEnv::from_environ() {
    LockEnv e;
    const char* m = std::getenv(LOCK_MUST_EXIST_ENV);
    e.must_exist = m ? m : "0";
    const char* l = std::getenv("SDV_SCENARIO_LOCK");
    if (l) e.env_lock = std::string(l);
    return e;
}

std::vector<std::string> mount_points(const std::string& path) {
    std::string text;
    int fd = ::open(path.c_str(), O_RDONLY | O_CLOEXEC);
    if (fd < 0) throw OSErr(errno, path);
    char buf[65536];
    for (;;) {
        ssize_t r = ::read(fd, buf, sizeof buf);
        if (r < 0) { int e = errno; ::close(fd); throw OSErr(e); }
        if (r == 0) break;
        text.append(buf, static_cast<std::size_t>(r));
    }
    ::close(fd);
    std::vector<std::string> out;
    std::istringstream ss(text);
    std::string line;
    while (std::getline(ss, line)) {
        if (!ss.eof() || !line.empty()) line += "\n";
        std::vector<std::string> f;
        std::size_t a = 0;
        for (;;) {
            std::size_t b = line.find(' ', a);
            f.push_back(line.substr(a, b == std::string::npos ? std::string::npos : b - a));
            if (b == std::string::npos) break;
            a = b + 1;
        }
        if (f.size() <= 4) continue;
        std::string x = f[4], u;
        for (std::size_t i = 0; i < x.size(); ++i) {
            if (x[i] == '\\' && i + 3 < x.size() && x[i + 1] >= '0' && x[i + 1] <= '7' && x[i + 2] >= '0' && x[i + 2] <= '7' && x[i + 3] >= '0' && x[i + 3] <= '7') {
                put_utf8(u, static_cast<char32_t>((x[i + 1] - '0') * 64 + (x[i + 2] - '0') * 8 + (x[i + 3] - '0')));
                i += 3;
            } else u += x[i];
        }
        out.push_back(u);
    }
    return out;
}

std::unique_ptr<ScenarioLock> scenario_lock(const Config& cfg, const LockEnv& env) {
    if (env.must_exist != "0" && env.must_exist != "1")
        throw BridgeError(std::string("refused to start: ") + LOCK_MUST_EXIST_ENV + "=" + pystr_repr(env.must_exist) + " is not 0 or 1");
    bool must = env.must_exist == "1";
    std::string path = (cfg.lock_path && !cfg.lock_path->empty()) ? *cfg.lock_path
                       : (env.env_lock && !env.env_lock->empty()) ? *env.env_lock : env.default_lock;
    if (must && path != env.default_lock) {
        std::string named = (cfg.lock_path && !cfg.lock_path->empty()) ? "--lock" : "SDV_SCENARIO_LOCK";
        throw BridgeError("refused to start: " + named + " names the scenario lock " + path + ", but with " + LOCK_MUST_EXIST_ENV +
                          "=1 the bridge takes only " + env.default_lock + ", the host's lock file bind-mounted there: another file would be "
                          "a private lock the host's updater never sees");
    }
    auto lock = std::make_unique<ScenarioLock>(path, !must);
    try {
        lock->probe();
    } catch (const OSErr& e) {
        throw BridgeError("refused to start: the scenario lock " + path + " cannot be opened: " + e.what() + lock_hint(e.err, must));
    } catch (const BridgeError& e) {
        throw BridgeError(std::string("refused to start: ") + e.what());
    }
    if (must) {
        std::vector<std::string> mounts;
        try {
            mounts = mount_points(env.mountinfo);
        } catch (const OSErr& e) {
            throw BridgeError(std::string("refused to start: ") + LOCK_MUST_EXIST_ENV + "=1 and " + env.mountinfo +
                              " cannot be read to check that the scenario lock " + path + " is mounted: " + e.what());
        }
        if (std::find(mounts.begin(), mounts.end(), path) == mounts.end())
            throw BridgeError("refused to start: the scenario lock " + path + " is not a mount point: with " + LOCK_MUST_EXIST_ENV +
                              "=1 it must be the host's lock file, bind-mounted there (--mount type=bind,src=<the host's file>,dst=" + path +
                              "); a file made inside the container is a private lock the host's updater never sees");
    }
    return lock;
}

// --- the intake and the write-back ----------------------------------------------------------------------------------------

void Intake::offer(const std::vector<Update>& batch) {
    std::vector<std::tuple<int, std::int64_t, std::int64_t>> items;
    for (const auto& u : batch) {
        try {
            if (!u.slot.is_int() || u.slot.i < 0 || u.slot.i >= N_SLOTS) throw FrameError("slot " + pyrepr(u.slot));
            if (!u.t_ns.is_int()) throw FrameError("timestamp " + pyrepr(u.t_ns) + " is not an int (ns)");
            items.emplace_back(static_cast<int>(u.slot.i), raw_of(static_cast<int>(u.slot.i), u.value), u.t_ns.i);
        } catch (const PyError& e) {
            std::lock_guard<std::mutex> g(mu);
            refused += 1;
            if (refused == 1)
                log_.write("update-refused", {{"error", V(e.type == "FrameError" ? std::string(e.what()) : e.type + ": " + e.what())},
                                              {"note", V("logged once; every one is counted")}});
        }
    }
    std::lock_guard<std::mutex> g(mu);
    if (paused) { discarded += static_cast<std::int64_t>(items.size()); return; }
    if (items.empty()) return;
    for (const auto& it : items) held_[static_cast<std::size_t>(std::get<0>(it))] = Held{std::get<1>(it), std::get<2>(it)};
    accepted += static_cast<std::int64_t>(items.size());
    if (!first_t_ns) {
        std::int64_t m = std::get<2>(items[0]);
        for (const auto& it : items) m = std::min(m, std::get<2>(it));
        first_t_ns = m;
        first_held.notify_all();
    }
}

Snapshot Intake::snapshot() { std::lock_guard<std::mutex> g(mu); return held_; }
Value Intake::record() {
    std::lock_guard<std::mutex> g(mu);
    return O({{"accepted", V(accepted)}, {"discarded", V(discarded)}, {"refused", V(refused)}});
}

WriteBack::~WriteBack() { stop(500 * MS); if (th_.joinable()) th_.detach(); }

void WriteBack::start() { if (sink_) th_ = std::thread([this] { run(); }); }

void WriteBack::offer(Obj rec) {
    if (!sink_) return;
    std::lock_guard<std::mutex> g(mu_);
    offered += 1;
    if (q_.size() >= max_) { dropped += 1; return; }
    q_.push_back(std::move(rec));
    cv_.notify_all();
}

void WriteBack::run() {
    std::unique_lock<std::mutex> g(mu_);
    for (;;) {
        if (q_.empty()) {
            if (stop_) break;
            cv_.wait_for(g, std::chrono::milliseconds(50));
            continue;
        }
        if (stop_) {                                         // the newest only: each record holds the totals, so it says it all
            dropped += static_cast<std::int64_t>(q_.size()) - 1;
            q_.erase(q_.begin(), q_.end() - 1);
        }
        Obj rec = std::move(q_.front());
        q_.pop_front();
        g.unlock();
        bool ok = true;
        try { sink_(rec); } catch (...) { ok = false; }
        g.lock();
        if (ok) written += 1; else failed += 1;
    }
    done_ = true;
    cv_.notify_all();
}

bool WriteBack::stop(std::int64_t timeout_ns) {
    std::unique_lock<std::mutex> g(mu_);
    stop_ = true;
    cv_.notify_all();
    if (!th_.joinable()) return true;
    bool ok = cv_.wait_for(g, std::chrono::nanoseconds(timeout_ns), [this] { return done_; });
    if (!ok) {                                               // the sink still holds a record: what is queued is not written
        dropped += static_cast<std::int64_t>(q_.size());
        q_.clear();
    }
    g.unlock();
    if (ok) th_.join();
    return ok;
}

void WriteBack::drain_inline() {
    for (;;) {
        Obj rec;
        {
            std::lock_guard<std::mutex> g(mu_);
            if (q_.empty()) return;
            rec = std::move(q_.front());
            q_.pop_front();
        }
        bool ok = true;
        try { sink_(rec); } catch (...) { ok = false; }
        std::lock_guard<std::mutex> g(mu_);
        if (ok) written += 1; else failed += 1;
    }
}

Value WriteBack::record() {
    std::lock_guard<std::mutex> g(mu_);
    return O({{"offered", V(offered)}, {"written", V(written)}, {"dropped", V(dropped)}, {"failed", V(failed)}});
}

// --- the bridge -----------------------------------------------------------------------------------------------------------

Bridge::Bridge(const Config& cfg_, const Contract& c, Sink sink, const std::string& run_dir_, std::optional<std::vector<ScriptStep>> script_,
               const LockEnv& lock_env, std::function<std::int64_t()> clock)
    : cfg(cfg_), contract(c), intake(log), writeback(std::move(sink)), script(std::move(script_)), run_dir(run_dir_), src_clock(std::move(clock)) {
    Bound b = bind(cfg, contract);
    if (script) {
        std::set<std::string> controls;
        for (const auto& s : *script) if (s.call != "end") controls.insert(s.call);
        if (!controls.empty() && cfg.is_stamp())
            b.problems.push_back("a script with " + join(std::vector<std::string>(controls.begin(), controls.end()), ", ") +
                                 " on the stamp port :" + d(cfg.port) + " (or a port marked stamp): no injection or pause enters a timing run (spec 14.4)");
    }
    if (!b.problems.empty() || !b.tables) throw BridgeError("refused to start: " + join(b.problems, "; "));
    tables = *b.tables;
    struct addrinfo hints {}, *res = nullptr;
    hints.ai_family = AF_INET;
    hints.ai_socktype = SOCK_STREAM;
    int rc = ::getaddrinfo(cfg.host.c_str(), d(cfg.port).c_str(), &hints, &res);
    if (rc != 0 || !res)
        throw BridgeError("refused to start: cannot resolve " + pystr_repr(cfg.host) + ": [Errno " + d(rc) + "] " + ::gai_strerror(rc));
    std::memcpy(addr, res->ai_addr, std::min<std::size_t>(sizeof addr, res->ai_addrlen));
    ::freeaddrinfo(res);
    lock = scenario_lock(cfg, lock_env);
    if (!run_dir.empty()) {
        std::string acc;
        std::size_t a = 0;
        while (a != std::string::npos) {
            std::size_t s = run_dir.find('/', a + 1);
            acc = run_dir.substr(0, s);
            if (!acc.empty() && ::mkdir(acc.c_str(), 0777) != 0 && errno != EEXIST) throw OSErr(errno, acc);
            a = s;
        }
        log.open(run_dir + "/bridge.jsonl");
        replies.open(run_dir + "/replies.jsonl");
    }
    core = std::make_unique<ClaimCore>(cfg, contract, tables, log);
    if (script) {
        Value st = O({{"steps", V(static_cast<std::int64_t>(script->size()))}, {"done", V(std::int64_t{0})}, {"origin_ns", Vnull()}, {"origin", Vnull()},
                      {"ended_run", Vb(false)}, {"error", Vnull()}});
        script_state = st;
    }
    stderr_line = [](const std::string& s) { std::fprintf(stderr, "vss_claim_bridge: %s\n", s.c_str()); std::fflush(stderr); };
}

Bridge::~Bridge() { if (sock) sock->close(); }

Value Bridge::run_items() const {
    return O({{"digest", V(fmt("0x%08X", contract.catalog_digest))}, {"profile_id", cfg.profile_id}, {"profile_source", cfg.profile_source},
              {"source_vehicle", cfg.source_vehicle}, {"mode", cfg.mode}, {"age_max_ms", V(contract.age_max_ms)},
              {"contract_sha256", V(contract.sha256)},
              {"demo_odd_window", cfg.has_demo && !cfg.demo_odd_window.o.empty() ? cfg.demo_odd_window : Vnull()},
              {"target", O({{"host", V(cfg.host)}, {"port", V(cfg.port)}, {"stamp", Vb(cfg.is_stamp())}})}});
}

void Bridge::refuse_on_stamp(const std::string& what) {
    if (cfg.is_stamp()) {
        log.write("injection-refused", {{"what", V(what)}, {"port", V(cfg.port)}});
        throw BridgeError(what + " refused: the target is the stamp port :" + d(cfg.port) + ", and an injection never enters a timing run (spec 14.4)");
    }
}

void Bridge::inject(const std::string& mode, std::optional<std::int64_t> frames) {
    refuse_on_stamp("injection " + (mode.empty() ? std::string("None") : mode));
    if (!mode.empty() && !one_of(V(mode), INJECTIONS)) throw BridgeError("injection " + pystr_repr(mode) + " is not one of " + joined(INJECTIONS));
    core->set_injection(mode, frames);
    log.write("inject", {{"mode", mode.empty() ? Vnull() : V(mode)}, {"frames", frames ? V(*frames) : Vnull()}});
}
void Bridge::pause_tick() { refuse_on_stamp("pause tick"); log.write("pause", {{"what", V("tick")}}); tick_paused = true; }
void Bridge::resume_tick() { tick_paused = false; log.write("resume", {{"what", V("tick")}}); }
void Bridge::pause_intake() {
    refuse_on_stamp("pause intake");
    { std::lock_guard<std::mutex> g(intake.mu); intake.paused = true; }
    log.write("pause", {{"what", V("intake")}});
}
void Bridge::resume_intake() {
    { std::lock_guard<std::mutex> g(intake.mu); intake.paused = false; }
    log.write("resume", {{"what", V("intake")}});
}

Value Bridge::summary() {
    Value n = core->counters();
    auto g = [&](const char* k) { return core->get(k); };
    Value s = O({{"run_items", run_items()}, {"counters", n},
                 {"identity", O({{"packed", V(g("packed"))}, {"replied", V(g("replied"))}, {"drop", V(g("drop"))},
                                 {"lost_on_reconnect", V(g("lost_on_reconnect"))},
                                 {"holds", Vb(g("packed") == g("replied") + g("drop") + g("lost_on_reconnect"))}})},
                 {"ticks_identity", O({{"ticks", V(g("ticks"))}, {"packed", V(g("packed"))}, {"ticks_empty", V(g("ticks_empty"))},
                                       {"holds", Vb(g("ticks") == g("packed") + g("ticks_empty"))}})},
                 {"seq_partition", core->seq_partition()},
                 {"in_flight", O({{"outstanding", out ? V(out->seq) : Vnull()}, {"queued", core->queued ? V(core->queued->seq) : Vnull()}})},
                 {"by_reason", core->by_reason()}, {"rejected_by_origin", core->rejected_by_origin()},
                 {"r21_uninjected", V(g("r21") - g("r21_injected"))},
                 {"demo_odd", cfg.has_demo ? core->demo_record(false) : Vnull()}, {"intake", intake.record()},
                 {"writeback", writeback.has_sink() ? writeback.record() : Vnull()}, {"script", script ? script_state : Vnull()},
                 {"fatal", fatal ? V(*fatal) : Vnull()}});
    return s;
}

void Bridge::do_writeback() {
    Obj rec{{"Verdict", core->last ? V(std::get<0>(*core->last)) : Vnull()}, {"Reason", core->last ? V(std::get<1>(*core->last)) : Vnull()},
            {"LastSeq", core->last ? V(std::get<2>(*core->last)) : Vnull()}, {"Packed", V(core->get("packed"))},
            {"Replied", V(core->get("replied"))}, {"Accepted", V(core->get("accepted"))}, {"Rejected", V(core->get("rejected"))},
            {"Dropped", V(core->get("drop"))}, {"LostOnReconnect", V(core->get("lost_on_reconnect"))},
            {"IsConnected", Vb(state == State::Connected)}, {"Reconnects", V(core->get("reconnects"))}};
    writeback.offer(std::move(rec));
}

void Bridge::check_timeouts(std::int64_t now) {
    if (out && now >= reply_due) {
        core->n("reply_timeouts") += 1;
        std::int64_t waited = now - (out->sent_mono ? *out->sent_mono : now);
        std::int64_t q = waited / MS - ((waited % MS != 0 && waited < 0) ? 1 : 0);
        log.write("reply-timeout", {{"seq", V(out->seq)}, {"waited_ms", V(q)}});
        close_conn("reply-timeout");
    }
    if (state == State::Connecting && now >= connect_due) abandon_connect(now, ETIMEDOUT);
}

void Bridge::do_tick(std::int64_t now) {
    if (tick_paused) { core->n("ticks_paused") += 1; return; }
    Snapshot snap = intake.snapshot();
    core->tick(snap, src_clock(), now);
}

void Bridge::try_send(std::int64_t now) {
    if (core->queued && tick_paused) { core->drop(core->take(), "paused"); return; }
    if (out || !core->queued || state == State::Connecting) return;
    bool sendable = false;
    for (int attempt = 0; attempt < 2; ++attempt) {
        if (state == State::Disconnected) {
            if (draining || now < next_connect) return;
            connect(now);
        }
        if (state != State::Connected) return;
        core->n("peer_checks") += 1;
        if (!peer_closed()) { sendable = true; break; }
        close_conn("peer-closed (seen before a send)");
    }
    if (!sendable) return;
    PackedP p = core->take();
    int err = 0;
    long sent = sock->send(p->frame.b, FRAME_TOTAL_BYTES, err);
    std::string why = sent < 0 ? "send failed: " + errno_text(err) : "short send of " + d(sent) + " bytes";
    p->sent_mono = now;
    if (sent != static_cast<long>(FRAME_TOTAL_BYTES)) {
        close_conn(why);
        core->lost(p, why);
        return;
    }
    core->n("sends") += 1;
    out = p;
    reply_due = now + REPLY_TIMEOUT_NS;
    rbuf.clear();
}

bool Bridge::peer_closed() {
    std::uint8_t b;
    int err = 0;
    long r = sock->recv(&b, 1, true, err);
    if (r < 0) return !(err == EAGAIN || err == EWOULDBLOCK || err == EINTR);
    return r == 0;
}

void Bridge::connect(std::int64_t now) {
    std::unique_ptr<Sock> s = net();
    connect_started = now;
    int err = s->connect_ex();
    if (err == 0) connected(std::move(s), now);
    else if (err == EINPROGRESS || err == EWOULDBLOCK || err == EALREADY || err == EAGAIN) {
        sock = std::move(s);
        state = State::Connecting;
        connect_due = now + CONNECT_TIMEOUT_NS;
    } else {
        s->close();
        connect_failed(now, err);
    }
}

void Bridge::connect_done(std::int64_t now) {
    int err = sock->so_error();
    if (err == 0) {
        std::unique_ptr<Sock> s = std::move(sock);
        connected(std::move(s), now);
    } else abandon_connect(now, err);
}

void Bridge::abandon_connect(std::int64_t now, int err) {
    std::unique_ptr<Sock> s = std::move(sock);
    state = State::Disconnected;
    if (s) s->close();
    connect_failed(now, err);
}

std::int64_t Bridge::backoff(std::int64_t now) {
    std::int64_t dd = backoff_next;
    backoff_next = std::min(2 * dd, BACKOFF_CAP_NS);
    next_connect = now + dd;
    return dd;
}

void Bridge::connect_failed(std::int64_t now, int err) {
    core->n("connect_failures") += 1;
    std::int64_t dd = backoff(now);
    Value waited = connect_started ? V((now - *connect_started) / MS) : Vnull();
    log.write("connect-failed", {{"error", V(errno_text(err))}, {"waited_ms", waited}, {"backoff_ms", V(dd / MS)}});
}

void Bridge::connected(std::unique_ptr<Sock> s, std::int64_t now) {
    bool got;
    try {
        got = lock->acquire();
    } catch (...) {
        s->close();
        throw;
    }
    if (!got) {
        s->close();
        sock.reset();
        state = State::Disconnected;
        core->n("lock_busy") += 1;
        std::int64_t dd = backoff(now);
        log.write("lock-busy", {{"path", V(lock->path)}, {"backoff_ms", V(dd / MS)},
                                {"note", V("the connection was closed unused: nothing is sent without the lock")}});
        return;
    }
    sock = std::move(s);
    state = State::Connected;
    rbuf.clear();
    core->n("connects") += 1;
    if (core->get("connects") > 1) core->n("reconnects") += 1;
    backoff_next = BACKOFF_FIRST_NS;
    Obj f{{"lock", Vb(lock->held())}, {"connects", V(core->get("connects"))}};
    Value items = run_items();
    for (auto& m : items.o) f.push_back(m);
    log.write("connect", f);
    do_writeback();
}

void Bridge::close_conn(const std::string& why) {
    State was = state;
    if (sock) { sock->close(); sock.reset(); }
    state = State::Disconnected;
    PackedP o = out;
    out.reset();
    rbuf.clear();
    lock->release();
    if (o) core->lost(o, why);
    if (was == State::Connected) {
        log.write("closed", {{"why", V(why)}, {"outstanding", o ? V(o->seq) : Vnull()}});
        do_writeback();
    }
}

void Bridge::readable() {
    std::uint8_t buf[FRAME_TOTAL_BYTES];
    int err = 0;
    long r = sock->recv(buf, FRAME_TOTAL_BYTES - rbuf.size(), false, err);
    if (r < 0) {
        if (err == EAGAIN || err == EWOULDBLOCK || err == EINTR) return;
        close_conn("recv failed: " + errno_text(err));
        return;
    }
    if (r == 0) { close_conn("peer closed"); return; }
    if (!out) {
        core->n("stray_bytes") += r;
        log.write("stray-bytes", {{"n", V(static_cast<std::int64_t>(r))}});
        close_conn("stray bytes with nothing outstanding");
        return;
    }
    rbuf.insert(rbuf.end(), buf, buf + r);
    if (rbuf.size() < FRAME_TOTAL_BYTES) return;
    PackedP p = out;
    out.reset();
    std::vector<std::uint8_t> data;
    data.swap(rbuf);
    auto res = core->reply(p, data);
    if (res.first) {
        replies.write("reply", res.second.o);
        do_writeback();
    } else close_conn("invalid reply");
}

void Bridge::finish(bool is_fatal) {
    close_conn(is_fatal ? "fatal" : "stop");
    if (core->queued) core->drop(core->take(), "stop");
    core->log_demo_window();
}

// --- the broker adapter ---------------------------------------------------------------------------------------------------

std::vector<Update> broker_batch(const Contract& c, const Note& note, BrokerCounts& n,
                                 const std::function<void(const std::string&, Obj)>& log) {
    n.notifications += 1;
    std::vector<Update> batch;
    auto entries = note.entries;
    std::stable_sort(entries.begin(), entries.end(), [](const auto& a, const auto& b) { return a.first < b.first; });
    for (const auto& e : entries) {
        auto it = std::find(c.slot_paths.begin(), c.slot_paths.end(), e.first);
        if (it == c.slot_paths.end()) { n.unknown_paths += 1; continue; }
        if (e.second.first.is_null()) { n.valueless += 1; continue; }
        if (!e.second.second) {
            n.untimed += 1;
            if (n.untimed == 1)
                log("source-untimed", {{"path", V(e.first)}, {"note", V("a value with no datapoint timestamp has no age source and is never held; "
                                                                        "logged once, every one is counted")}});
            continue;
        }
        batch.push_back(Update{V(static_cast<std::int64_t>(it - c.slot_paths.begin())), e.second.first, V(*e.second.second)});
    }
    n.values += static_cast<std::int64_t>(batch.size());
    return batch;
}

Value start_checks(BrokerClient& client, const Contract& c, std::int64_t l_mm) {
    std::map<std::string, std::string> types;
    try {
        types = client.value_types(c.slot_paths);
    } catch (const BridgeError&) {
        throw;
    } catch (const std::exception& e) {
        throw BrokerError(std::string("the databroker did not give the slot paths' datatypes: ") + e.what());
    }
    std::vector<std::string> wrong;
    for (std::size_t i = 0; i < c.slot_paths.size(); ++i) {
        auto it = types.find(c.slot_paths[i]);
        if (it == types.end() || it->second != c.slot_datatypes[i])
            wrong.push_back(c.slot_paths[i] + " served as " + (it == types.end() ? std::string("None") : it->second) + ", the contract's is " +
                            c.slot_datatypes[i]);
    }
    if (!wrong.empty()) throw BrokerError("the databroker's catalogue is not the contract's: " + join(wrong, "; "));
    std::pair<bool, Value> got;
    try {
        got = client.get_value(WHEELBASE_PATH);
    } catch (const BridgeError&) {
        throw;
    } catch (const std::exception& e) {
        throw BrokerError(std::string("the databroker did not answer for ") + WHEELBASE_PATH + ": " + e.what());
    }
    if (!got.first)
        return O({{"event", V("wheelbase")}, {"path", V(WHEELBASE_PATH)}, {"served", Vb(false)}, {"l_mm", V(l_mm)}, {"note", V(WHEELBASE_NOTE)}});
    if (!got.second.is_int() || got.second.i != l_mm)
        throw BridgeError(std::string("the databroker serves ") + WHEELBASE_PATH + " = " + pyrepr(got.second) + ", not the profile's L " + d(l_mm) +
                          " mm: the catalogue and the profile describe different vehicles (spec 5.6)");
    return O({{"event", V("wheelbase")}, {"path", V(WHEELBASE_PATH)}, {"served", Vb(true)}, {"value_mm", got.second}, {"l_mm", V(l_mm)}});
}

Value source_stats(const BrokerCounts& n) {
    return O({{"mode", V("broker")}, {"clock", V("CLOCK_REALTIME")}, {"bypasses_vss_api", Vb(false)}, {"buffer_size", V(SUBSCRIBE_BUFFER)},
              {"notifications", V(n.notifications)}, {"values", V(n.values)}, {"valueless", V(n.valueless)}, {"untimed", V(n.untimed)},
              {"unknown_paths", V(n.unknown_paths)}});
}

MonitorWriteBack::MonitorWriteBack(BrokerClient& client, const Contract& c) : client_(client), paths_(writeback_paths(c)) {
    std::vector<std::string> ordered;
    for (const char* l : LEAVES) ordered.push_back(paths_[l]);
    try {
        types_ = client_.value_types(ordered);
    } catch (const BridgeError&) {
        throw;
    } catch (const std::exception& e) {
        throw BrokerError(std::string("the databroker did not give the Monitor leaves' datatypes (no Monitor branch?): ") + e.what());
    }
    std::vector<std::string> missing;
    for (const auto& p : ordered) { auto it = types_.find(p); if (it == types_.end() || it->second.empty()) missing.push_back(p); }
    if (!missing.empty()) throw BrokerError("the databroker serves no " + join(missing, ", "));
}

void MonitorWriteBack::operator()(const Obj& rec) {
    std::vector<std::tuple<std::string, Value, std::string>> items;
    for (const auto& kv : rec) {
        auto it = paths_.find(kv.first);
        if (it == paths_.end()) throw PyError("KeyError", pystr_repr(kv.first));
        if (!kv.second.is_null()) items.emplace_back(it->second, kv.second, types_[it->second]);
    }
    if (!items.empty()) client_.publish(items);
}

}  // namespace bridgecpp
