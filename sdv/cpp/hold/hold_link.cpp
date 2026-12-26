// hold_link.cpp -- see hold_link.hpp.
#include "hold_link.hpp"

#include <fcntl.h>
#include <sys/random.h>
#include <sys/stat.h>
#include <unistd.h>

#include <cmath>
#include <cstdio>

#include "sdvcpp/fs.hpp"
#include "sdvcpp/json.hpp"
#include "sdvcpp/sha256.hpp"

namespace sdv {
namespace hold {

namespace {

using json::Value;

bool hex(const std::string& s, std::size_t n) {
    return s.size() == n && s.find_first_not_of("0123456789abcdef") == std::string::npos;
}

std::string from_hex(const std::string& s) {
    std::string out;
    const auto digit = [](char c) { return c <= '9' ? c - '0' : c - 'a' + 10; };
    for (std::size_t i = 0; i + 1 < s.size(); i += 2) out.push_back(static_cast<char>(digit(s[i]) * 16 + digit(s[i + 1])));
    return out;
}

std::string sealed(const std::string& key, const Value& v) {
    const std::string text = json::dump(v);
    return hmac_sha256_hex(key, text) + " " + text;
}

// The object of a datagram whose code is right and which has exactly `members` members.
std::optional<Value> opened(const std::string& key, const std::string& d, const char* to, std::size_t members) {
    if (d.size() > DATAGRAM_MAX || d.size() < 66 || d[64] != ' ') return std::nullopt;
    const std::string text = d.substr(65), want = hmac_sha256_hex(key, text);
    unsigned char differs = 0;
    for (std::size_t i = 0; i < 64; ++i) differs = static_cast<unsigned char>(differs | (d[i] ^ want[i]));
    Value v;
    std::string err;
    if (differs != 0 || !json::parse(text, v, err) || !v.is_object() || v.o.size() != members) return std::nullopt;
    const Value* x = v.get("to");
    if (x == nullptr || !x->is_string() || x->s != to) return std::nullopt;
    return v;
}

bool number_of(const Value& v, const char* key, std::string& out) {
    const Value* x = v.get(key);
    if (x == nullptr || !x->is_string() || !hex(x->s, 32)) return false;
    out = x->s;
    return true;
}

bool bool_of(const Value& v, const char* key, bool& out) {
    const Value* x = v.get(key);
    if (x == nullptr || !x->is_bool()) return false;
    out = x->b;
    return true;
}

bool count_of(const Value& v, const char* key, std::int64_t& out) {
    const Value* x = v.get(key);
    if (x == nullptr || !x->is_int() || x->i < 0) return false;
    out = x->i;
    return true;
}

}  // namespace

std::string hmac_sha256_hex(const std::string& key, const std::string& bytes) {        // RFC 2104
    std::string k = key.size() > 64 ? from_hex(sha256_hex(key)) : key;
    k.resize(64, '\0');
    std::string inner = k, outer = k;
    for (char& c : inner) c = static_cast<char>(c ^ 0x36);
    for (char& c : outer) c = static_cast<char>(c ^ 0x5c);
    return sha256_hex(outer + from_hex(sha256_hex(inner + bytes)));
}

std::string random_hex() {
    unsigned char b[16];
    if (::getrandom(b, sizeof b, 0) != static_cast<ssize_t>(sizeof b)) return "";
    std::string out;
    char two[3];
    for (const unsigned char c : b) {
        std::snprintf(two, sizeof two, "%02x", c);
        out += two;
    }
    return out;
}

std::string seal(const std::string& key, const Ask& a) {
    Value v = Value::object();
    v.set("to", Value::string("vehicle"));
    v.set("ask", Value::string(a.ask));
    v.set("seen", Value::string(a.seen.empty() ? std::string(32, '0') : a.seen));
    v.set("prevent", Value::boolean(a.prevent));
    return sealed(key, v);
}

std::string seal(const std::string& key, const Reply& r) {
    Value v = Value::object();
    v.set("to", Value::string("guest"));
    v.set("ask", Value::string(r.ask));
    v.set("n", Value::integer(r.n));
    v.set("next", Value::string(r.next));
    v.set("parked", Value::boolean(r.parked));
    v.set("inhibited", Value::boolean(r.inhibited));
    v.set("age_ms", Value::integer(r.age_ms));
    return sealed(key, v);
}

std::optional<Ask> open_ask(const std::string& key, const std::string& datagram) {
    const auto v = opened(key, datagram, "vehicle", 4);
    Ask a;
    if (!v || !number_of(*v, "ask", a.ask) || !number_of(*v, "seen", a.seen) || !bool_of(*v, "prevent", a.prevent)) return std::nullopt;
    return a;
}

std::optional<Reply> open_reply(const std::string& key, const std::string& datagram) {
    const auto v = opened(key, datagram, "guest", 7);
    Reply r;
    if (!v || !number_of(*v, "ask", r.ask) || !number_of(*v, "next", r.next) || !count_of(*v, "n", r.n) || !bool_of(*v, "parked", r.parked) ||
        !bool_of(*v, "inhibited", r.inhibited) || !count_of(*v, "age_ms", r.age_ms) || r.age_ms > 3600000)
        return std::nullopt;
    return r;
}

bool Vehicle::counts(const Ask& a, const std::string& next, std::int64_t now) {
    if (next.empty()) return false;
    const bool lives = now - since_ <= NUMBER_LIFE_NS, right = lives && a.seen == current_;
    if (right || !lives) {
        current_ = next;
        since_ = now;
    }
    return right;
}

std::optional<std::int64_t> Guest::counts(const Reply& r) {
    if (ask_.empty() || r.ask != ask_ || r.n <= n_) return std::nullopt;
    n_ = r.n;
    seen_ = r.next;
    return sent_ - r.age_ms * 1000000;
}

std::string key_of(const std::string& path, std::string& why) {
    std::string text;
    struct stat st {};
    const fs::ReadError e = fs::read_regular(path, 128, text);
    if (e != fs::ReadError::None) why = std::string("the key: ") + fs::read_error_name(e);
    else if (::lstat(path.c_str(), &st) != 0 || (st.st_mode & 077) != 0) why = "the key can be read by other accounts";
    else if (text.size() != 65 || text[64] != '\n' || !hex(text.substr(0, 64), 64)) why = "the key is not 64 hex digits and a newline";
    else return from_hex(text.substr(0, 64));
    return "";
}

bool drive_requested(const std::string& path, std::int64_t wall_ns) {
    std::string text, err;
    Value v;
    if (fs::read_regular(path, 4096, text) != fs::ReadError::None || !json::parse(text, v, err) || !v.is_object()) return false;
    const Value *p = v.get("prevent_driving"), *t = v.get("time");
    if (p == nullptr || !p->is_bool() || !p->b || t == nullptr || !(t->is_int() || t->is_float())) return false;
    const double age = static_cast<double>(wall_ns) / 1e9 - (t->is_int() ? static_cast<double>(t->i) : t->f);
    return age >= 0.0 && age <= 15.0;
}

std::string boot_id() {
    char buf[64] = {0};
    std::FILE* f = std::fopen("/proc/sys/kernel/random/boot_id", "re");
    if (f == nullptr) return "";
    const bool ok = std::fgets(buf, sizeof buf, f) != nullptr;
    std::fclose(f);
    const std::string s = ok ? buf : "";
    return s.size() == 37 && s[36] == '\n' ? s.substr(0, 36) : "";
}

bool write_word(const std::string& path, std::int64_t wall_ns, std::int64_t mono_ns, const std::string& boot, bool parked, bool inhibited) {
    const auto seconds = [](std::int64_t ns) { return Value::number(std::floor(static_cast<double>(ns) / 1e6) / 1e3); };
    Value v = Value::object();
    v.set("time", seconds(wall_ns));
    v.set("mono", seconds(mono_ns));
    v.set("boot", Value::string(boot));
    v.set("parked", Value::boolean(parked));
    v.set("drive_inhibited", Value::boolean(inhibited));
    v.set("source", Value::string("stand-in"));                // always: no program here is a vehicle's own interlock
    const std::string text = json::dump(v), tmp = path + ".hold-tmp";
    ::unlink(tmp.c_str());
    const int fd = ::open(tmp.c_str(), O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC, 0644);
    if (fd < 0) return false;
    const bool whole = ::fchmod(fd, 0644) == 0 && ::write(fd, text.data(), text.size()) == static_cast<ssize_t>(text.size());
    if (::close(fd) == 0 && whole && std::rename(tmp.c_str(), path.c_str()) == 0) return true;
    ::unlink(tmp.c_str());
    return false;
}

}  // namespace hold
}  // namespace sdv
