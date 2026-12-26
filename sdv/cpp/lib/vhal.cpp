// vhal.cpp -- vhal_form's serial_kind and vhal_orin's four checks (sdv/cpp, sdvcpp). See vhal.hpp.
#include "sdvcpp/vhal.hpp"

#include <algorithm>
#include <cerrno>
#include <cstdint>
#include <cstdio>
#include <dirent.h>
#include <set>
#include <sys/stat.h>

#include "sdvcpp/fs.hpp"
#include "sdvcpp/json.hpp"
#include "sdvcpp/run.hpp"
#include "sdvcpp/text.hpp"

namespace sdv {
namespace vhal {

const char* const ADB_NAME = "sdv-aaos-adb";

namespace {

bool digit(char c) { return c >= '0' && c <= '9'; }
bool alnum(char c) { return digit(c) || (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z'); }

// A decimal of 1 to `most` digits with no leading zero but "0" itself (when zero_ok): vhal_form's OCTET and port forms.
bool number_at(const std::string& s, std::size_t& p, std::size_t most, bool zero_ok, long& value) {
    std::size_t b = p;
    if (p >= s.size() || !digit(s[p])) return false;
    if (s[p] == '0') {
        if (!zero_ok) return false;
        ++p;
        value = 0;
        return true;
    }
    while (p < s.size() && digit(s[p]) && p - b < most) ++p;
    value = std::stol(s.substr(b, p - b));
    return true;
}

// vhal_form.NETWORK_SERIAL_RE's match: four octets and a port, the groups' values, or false.
bool network_form(const std::string& s, long octets[4], long& port) {
    std::size_t p = 0;
    for (int k = 0; k < 4; ++k) {
        if (!number_at(s, p, 3, true, octets[k])) return false;
        if (k < 3) {
            if (p >= s.size() || s[p] != '.') return false;
            ++p;
        }
    }
    if (p >= s.size() || s[p] != ':') return false;
    ++p;
    if (!number_at(s, p, 5, false, port)) return false;
    return p == s.size();
}

bool localhost_form(const std::string& s, long& port) {
    const std::string head = "localhost:";
    if (s.compare(0, head.size(), head) != 0) return false;
    std::size_t p = head.size();
    if (!number_at(s, p, 5, false, port)) return false;
    return p == s.size();
}

bool local_form(const std::string& s) {
    if (s.empty() || !alnum(s[0])) return false;
    return std::all_of(s.begin() + 1, s.end(), [](char c) { return alnum(c) || c == '.' || c == '_' || c == '-'; });
}

// vhal_orin.DEV_RE: a letter or digit, then up to 14 of letters, digits, '.', '_', '@', ':' and '-'.
bool dev_name(const std::string& s) {
    if (s.empty() || s.size() > 15 || !alnum(s[0])) return false;
    return std::all_of(s.begin() + 1, s.end(), [](char c) {
        return alnum(c) || c == '.' || c == '_' || c == '@' || c == ':' || c == '-';
    });
}

// Path.exists() and Path.is_dir(): stat, links followed. pathlib answers False on ENOENT, ENOTDIR, EBADF and ELOOP and
// raises on any other error (EACCES on a node this user may not search): that is Seen::Unreadable here, a refusal.
enum class Seen { Yes, No, Unreadable };

Seen seen_errno(int e) { return e == ENOENT || e == ENOTDIR || e == EBADF || e == ELOOP ? Seen::No : Seen::Unreadable; }

Seen exists(const std::string& path) {
    struct stat st {};
    return ::stat(path.c_str(), &st) == 0 ? Seen::Yes : seen_errno(errno);
}

Seen is_dir(const std::string& path) {
    struct stat st {};
    if (::stat(path.c_str(), &st) != 0) return seen_errno(errno);
    return S_ISDIR(st.st_mode) ? Seen::Yes : Seen::No;
}

// The names in dir; a directory that is missing gives none, one that cannot be read sets unreadable.
std::vector<std::string> entries(const std::string& dir, bool& unreadable) {
    std::vector<std::string> out;
    DIR* d = ::opendir(dir.c_str());
    if (d == nullptr) {
        if (seen_errno(errno) == Seen::Unreadable) unreadable = true;
        return out;
    }
    while (dirent* e = ::readdir(d)) {
        std::string n = e->d_name;
        if (n != "." && n != "..") out.push_back(n);
    }
    ::closedir(d);
    return out;
}

// vhal_orin.below_of: the lower_* links and the bridge ports (brif/*), sorted, each once. unreadable is set when the node
// or its brif cannot be read (pathlib's iterdir raises there; its glob passes over a node it cannot list, which is
// refused here too).
std::vector<std::string> below_of(const std::string& node, bool& unreadable) {
    std::set<std::string> names;
    for (const auto& n : entries(node, unreadable))
        if (n.compare(0, 6, "lower_") == 0) names.insert(n.substr(6));
    Seen brif = is_dir(node + "/brif");
    if (brif == Seen::Unreadable) unreadable = true;
    if (brif == Seen::Yes)
        for (const auto& n : entries(node + "/brif", unreadable)) names.insert(n);
    return std::vector<std::string>(names.begin(), names.end());
}

std::string py_repr_str(const std::string& utf8) {
    text::Str s = text::decode_utf8_replace(utf8);
    bool has_single = s.find(U'\'') != text::Str::npos, has_double = s.find(U'"') != text::Str::npos;
    char32_t q = has_single && !has_double ? U'"' : U'\'';
    text::Str out(1, q);
    char buf[16];
    for (char32_t c : s) {
        if (c == q || c == U'\\') { out += U'\\'; out += c; }
        else if (c == U'\n') out += text::from_ascii("\\n");
        else if (c == U'\r') out += text::from_ascii("\\r");
        else if (c == U'\t') out += text::from_ascii("\\t");
        else if (c < 0x20 || c == 0x7F || (c >= 0x80 && c <= 0xA0) || c == 0xAD) {
            std::snprintf(buf, sizeof buf, "\\x%02x", static_cast<unsigned>(c));
            out += text::from_ascii(buf);
        } else {
            out += c;
        }
    }
    out += q;
    return text::utf8(out);
}

// str(value) of what json.loads gave: None, True, an int, float.__repr__, a str itself, a list's or a dict's repr.
std::string py_str(const json::Value& v, bool top = true) {
    switch (v.kind) {
        case json::Value::Kind::Null: return "None";
        case json::Value::Kind::Bool: return v.b ? "True" : "False";
        case json::Value::Kind::Int: return std::to_string(v.i);
        case json::Value::Kind::Float: return json::repr(v.f);
        case json::Value::Kind::String: return top ? v.s : py_repr_str(v.s);
        case json::Value::Kind::Array: {
            std::string out = "[";
            for (std::size_t k = 0; k < v.a.size(); ++k) out += (k ? ", " : "") + py_str(v.a[k], false);
            return out + "]";
        }
        case json::Value::Kind::Object: {
            std::string out = "{";
            for (std::size_t k = 0; k < v.o.size(); ++k)
                out += (k ? ", " : "") + py_repr_str(v.o[k].first) + ": " + py_str(v.o[k].second, false);
            return out + "}";
        }
    }
    return "";
}

std::string printable_utf8(const std::string& utf8) { return text::printable(text::decode_utf8_replace(utf8)); }

std::string exc_of_errno(int e) {
    if (e == ENOENT) return "FileNotFoundError";
    if (e == EACCES || e == EPERM) return "PermissionError";
    if (e == ENOTDIR) return "NotADirectoryError";
    if (e == ECHILD) return "ChildProcessError";
    return "OSError";
}

// int(s, 16) as Python reads it: a sign, a 0x prefix, hex digits with single underscores between them.
bool py_int16(const text::Str& s, long long& value) {
    std::size_t p = 0;
    bool neg = false;
    if (p < s.size() && (s[p] == U'+' || s[p] == U'-')) neg = s[p++] == U'-';
    if (p + 1 < s.size() && s[p] == U'0' && (s[p + 1] == U'x' || s[p + 1] == U'X')) {
        p += 2;
        if (p < s.size() && s[p] == U'_') ++p;
    }
    if (p >= s.size()) return false;
    long long acc = 0;
    bool last_digit = false;
    for (; p < s.size(); ++p) {
        char32_t c = s[p];
        int d;
        if (c >= U'0' && c <= U'9') d = static_cast<int>(c - U'0');
        else if (c >= U'a' && c <= U'f') d = static_cast<int>(c - U'a') + 10;
        else if (c >= U'A' && c <= U'F') d = static_cast<int>(c - U'A') + 10;
        else if (c == U'_' && last_digit && p + 1 < s.size()) { last_digit = false; continue; }
        else return false;
        if (acc > (static_cast<long long>(1) << 58)) acc = static_cast<long long>(1) << 59;    // past any port: kept large
        else acc = acc * 16 + d;
        last_digit = true;
    }
    if (!last_digit) return false;
    value = neg ? -acc : acc;
    return true;
}

bool fromhex(const text::Str& s, std::vector<unsigned char>& out) {
    if (s.size() % 2) return false;
    auto nib = [](char32_t c, int& d) {
        if (c >= U'0' && c <= U'9') d = static_cast<int>(c - U'0');
        else if (c >= U'a' && c <= U'f') d = static_cast<int>(c - U'a') + 10;
        else if (c >= U'A' && c <= U'F') d = static_cast<int>(c - U'A') + 10;
        else return false;
        return true;
    };
    for (std::size_t k = 0; k < s.size(); k += 2) {
        int hi = 0, lo = 0;
        if (!nib(s[k], hi) || !nib(s[k + 1], lo)) return false;
        out.push_back(static_cast<unsigned char>(hi * 16 + lo));
    }
    return true;
}

// str(IPv6Address) as Python 3.12 prints it: lowercase hextets, the first longest run of two or more zeros as "::".
std::string ipv6_str(const unsigned char b[16]) {
    std::vector<std::string> h;
    char buf[8];
    for (int k = 0; k < 8; ++k) {
        std::snprintf(buf, sizeof buf, "%x", (b[2 * k] << 8) | b[2 * k + 1]);
        h.push_back(buf);
    }
    int best = -1, best_len = 0, cur = -1, cur_len = 0;
    for (int k = 0; k < 8; ++k) {
        if (h[k] == "0") {
            ++cur_len;
            if (cur < 0) cur = k;
            if (cur_len > best_len) { best_len = cur_len; best = cur; }
        } else {
            cur = -1;
            cur_len = 0;
        }
    }
    if (best_len > 1) {
        std::vector<std::string> c(h.begin(), h.begin() + best);
        c.push_back("");
        c.insert(c.end(), h.begin() + best + best_len, h.end());
        if (best + best_len == 8) c.push_back("");
        if (best == 0) c.insert(c.begin(), "");
        h = c;
    }
    std::string out;
    for (std::size_t k = 0; k < h.size(); ++k) out += (k ? ":" : "") + h[k];
    return out;
}

}  // namespace

const char* serial_kind_name(SerialKind k) { return k == SerialKind::Network ? "network" : "local"; }

bool serial_kind(const std::string& serial, SerialKind& kind, std::string& refused) {
    long octets[4] = {0, 0, 0, 0};
    long port = 0;
    if (network_form(serial, octets, port)) {
        if (std::all_of(octets, octets + 4, [](long o) { return o <= 255; }) && port <= 65535) {
            kind = SerialKind::Network;
            return true;
        }
    } else if (localhost_form(serial, port)) {
        if (port <= 65535) {
            kind = SerialKind::Network;
            return true;
        }
    } else if (local_form(serial)) {
        kind = SerialKind::Local;
        return true;
    }
    refused = "the serial is neither an emulator's or a device's serial nor HOST:PORT (an IPv4 address or localhost, and a "
              "port) in adb connect form";
    return false;
}

Answer run_query(const std::vector<std::string>& argv, double timeout_s) {
    run::Options o;
    o.argv = argv;
    o.timeout_s = timeout_s;
    o.merge_stderr = true;
    run::Result r = run::run(o);
    Answer a;
    switch (r.how) {
        case run::Result::How::Exited: a.rc = r.code; break;
        case run::Result::How::Signalled: a.rc = -r.code; break;
        case run::Result::How::TimedOut: a.exc = "TimeoutExpired"; return a;
        case run::Result::How::SpawnFailed: a.exc = exc_of_errno(r.spawn_errno); return a;
    }
    a.text = text::utf8(text::decode_utf8_replace(r.out));
    return a;
}

bool route_device(const Runner& run, const std::string& ip, const std::string& addr, const std::string& sys_net,
                  std::string& dev, std::string& refused) {
    Answer a = run({ip, "-j", "route", "get", addr}, QUERY_S);
    if (!a.exc.empty()) {
        refused = "ip route get failed (" + a.exc + "): the route to the Pi 5 cannot be checked";
        return false;
    }
    if (a.rc != 0) {
        refused = "no route to the Pi 5's address (ip exited " + std::to_string(a.rc) + "): it is reached over the boards' "
                  "switch only";
        return false;
    }
    json::Value doc;
    std::string err;
    json::Limits lim;
    lim.max_bytes = 1 << 20;
    bool parsed = json::parse(a.text, doc, err, lim);
    if (!(parsed && doc.is_array() && doc.a.size() == 1 && doc.a[0].is_object())) {
        refused = "ip route get's answer for the Pi 5's address is not understood: the route cannot be checked";
        return false;
    }
    const json::Value& entry = doc.a[0];
    const json::Value* type = entry.get("type");
    if (type != nullptr && !(type->is_string() && type->s == "unicast")) {
        refused = "the route to the Pi 5's address is not a unicast route (" + printable_utf8(py_str(*type)) + ")";
        return false;
    }
    if (entry.get("gateway") != nullptr || entry.get("via") != nullptr) {
        refused = "the route to the Pi 5's address goes through a gateway: the Pi 5 must be on-link, on the boards' switch, "
                  "which has no uplink";
        return false;
    }
    const json::Value* d = entry.get("dev");
    if (d == nullptr || !d->is_string() || !dev_name(d->s)) {
        refused = "ip route get's answer for the Pi 5's address names an interface that is not understood";
        return false;
    }
    const std::string name0 = d->s;
    const std::string unreadable = "the route to the Pi 5 leaves through " + name0 + ", and /sys/class/net cannot be read "
                                   "there: the route cannot be checked";
    Seen top = exists(sys_net + "/" + name0);
    if (top != Seen::Yes) {
        refused = top == Seen::Unreadable ? unreadable
                                          : "the route to the Pi 5 leaves through " + name0 + ", but /sys/class/net has no "
                                            "such interface";
        return false;
    }
    std::vector<std::pair<std::string, int>> todo = {{name0, 0}};
    std::set<std::string> seen;
    while (!todo.empty()) {
        auto [name, depth] = todo.back();
        todo.pop_back();
        if (seen.count(name)) continue;
        seen.insert(name);
        std::string node = sys_net + "/" + name;
        Seen here = dev_name(name) ? exists(node) : Seen::No;
        if (here == Seen::Unreadable) { refused = unreadable; return false; }
        if (here == Seen::No) {
            refused = "the route to the Pi 5 leaves through " + name0 + ", which stands on an interface that /sys/class/net "
                      "does not know";
            return false;
        }
        Seen wl = exists(node + "/wireless"), phy = wl == Seen::Yes ? Seen::No : exists(node + "/phy80211");
        if (wl == Seen::Unreadable || phy == Seen::Unreadable) { refused = unreadable; return false; }
        if (wl == Seen::Yes || phy == Seen::Yes) {
            refused = "the route to the Pi 5 leaves through " + name0 + ", " +
                      (name == name0 ? "a wireless interface" : "which stands on a wireless interface") +
                      ": the Pi 5's root adb never goes over the Wi-Fi, only over the boards' switch";
            return false;
        }
        bool cannot = false;
        std::vector<std::string> below = below_of(node, cannot);
        if (cannot) { refused = unreadable; return false; }
        if (!below.empty() && depth >= STACK_DEPTH) {
            refused = "the route to the Pi 5 leaves through " + name0 + ", stacked more than " + std::to_string(STACK_DEPTH) +
                      " levels deep: it cannot be checked";
            return false;
        }
        for (const auto& b : below) todo.emplace_back(b, depth + 1);
    }
    dev = name0;
    return true;
}

namespace {

bool container_id(const text::Str& s) {                    // vhal_launch.CONTAINER_ID_RE: 12 to 64 lowercase hex digits
    if (s.size() < 12 || s.size() > 64) return false;
    return std::all_of(s.begin(), s.end(), [](char32_t c) { return (c >= U'0' && c <= U'9') || (c >= U'a' && c <= U'f'); });
}

}  // namespace

Query find_server(const Runner& run, const std::string& docker, std::optional<Server>& found, std::string& text_out) {
    found.reset();
    Answer a = run({docker, "ps", "-a", "--no-trunc", "--filter", std::string("name=") + ADB_NAME, "--format",
                    "{{.ID}} {{.Names}} {{.State}}"}, QUERY_S);
    if (!a.exc.empty()) { text_out = a.exc; return Query::Failed; }
    text::Str t = text::decode_utf8_replace(a.text);
    if (a.rc != 0) {
        text_out = "docker ps failed (" + text::printable(text::join(text::split(t), text::from_ascii(" "))) + ")";
        return Query::Refused;
    }
    for (const auto& line : text::splitlines(t)) {
        std::vector<text::Str> parts = text::split(line);
        if (parts.size() == 3 && parts[1] == text::from_ascii(ADB_NAME) && container_id(parts[0])) {
            std::string cid = text::utf8(parts[0]);
            Answer b = run({docker, "container", "inspect", "-f", "{{.Image}}", cid}, QUERY_S);
            if (!b.exc.empty()) { text_out = b.exc; return Query::Failed; }
            found = Server{cid, text::utf8(parts[2]), b.rc == 0 ? text::utf8(text::strip(text::decode_utf8_replace(b.text))) : ""};
            return Query::Ok;
        }
    }
    return Query::Ok;
}

std::vector<std::pair<std::string, bool>> listeners(const std::string& proc_root, long long port) {
    std::vector<std::pair<std::string, bool>> found;
    for (const char* name : {"tcp", "tcp6"}) {
        std::string raw;
        if (fs::read_regular(proc_root + "/net/" + name, 64u << 20, raw, fs::Link::Follow) != fs::ReadError::None) continue;
        std::vector<text::Str> lines = text::splitlines(text::decode_ascii_replace(raw));
        for (std::size_t k = 1; k < lines.size(); ++k) {
            std::vector<text::Str> fields = text::split(lines[k]);
            if (fields.size() < 4 || fields[3] != text::from_ascii("0A")) continue;
            const text::Str& local = fields[1];
            std::size_t colon = local.rfind(U':');
            if (colon == text::Str::npos) continue;
            long long p = 0;
            if (!py_int16(local.substr(colon + 1), p) || p != port) continue;
            std::vector<unsigned char> b;
            if (!fromhex(local.substr(0, colon), b)) continue;
            if (b.size() == 4) {
                char buf[24];
                std::snprintf(buf, sizeof buf, "%u.%u.%u.%u", b[3], b[2], b[1], b[0]);
                found.emplace_back(buf, b[3] == 127);
            } else if (b.size() == 16) {
                unsigned char v6[16];
                for (int g = 0; g < 4; ++g)
                    for (int j = 0; j < 4; ++j) v6[4 * g + j] = b[4 * g + 3 - j];
                bool lo = std::all_of(v6, v6 + 15, [](unsigned char c) { return c == 0; }) && v6[15] == 1;
                bool mapped = std::all_of(v6, v6 + 10, [](unsigned char c) { return c == 0; }) && v6[10] == 0xFF &&
                              v6[11] == 0xFF;
                found.emplace_back(ipv6_str(v6), lo || (mapped && v6[12] == 127));
            }
        }
    }
    return found;
}

namespace {

bool hex_word(const std::string& s, std::size_t n) {
    return s.size() == n && std::all_of(s.begin(), s.end(), [](char c) { return digit(c) || (c >= 'a' && c <= 'f'); });
}

}  // namespace

bool server_argv(const std::string& docker, const std::string& image_id, const std::string& nonce, long long uid,
                 long long gid, const std::string& home, const std::string& cpuset, std::vector<std::string>& argv,
                 std::string& error) {
    if (!hex_word(nonce, 16)) {
        error = "a nonce is 16 hexadecimal digits";
        return false;
    }
    if (!(image_id.compare(0, 7, "sha256:") == 0 && hex_word(image_id.substr(7), 64))) {
        error = "the adb image runs by its pinned ID, sha256:<64 hex>, never by a tag";
        return false;
    }
    if (uid <= 0 || gid <= 0) {
        error = "the adb server never runs as root";
        return false;
    }
    std::string tmpfs = home + ":rw,nosuid,nodev,noexec,size=16m,mode=0700,uid=" + std::to_string(uid) + ",gid=" +
                        std::to_string(gid);
    argv = {docker, "run", "-d", "--pull", "never", "--name", ADB_NAME, "--label", std::string("sdv.aaos.adb=") + nonce,
            "--network", "host", "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--log-opt", "max-size=10m",
            "--memory", "512m", "--memory-swap", "512m", "--pids-limit", "512"};
    if (!cpuset.empty()) argv.insert(argv.end(), {"--cpuset-cpus", cpuset});
    argv.insert(argv.end(), {"--read-only", "--user", std::to_string(uid) + ":" + std::to_string(gid), "--tmpfs", tmpfs,
                             "--entrypoint", "adb", image_id, "-L", "tcp:localhost:5037", "nodaemon", "server"});
    return true;
}

}  // namespace vhal
}  // namespace sdv
