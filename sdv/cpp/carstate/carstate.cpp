// carstate.cpp -- the rules and the store of sdv-car-state (sdv/cpp/carstate; CL-P1). See carstate.hpp.
#include "carstate.hpp"

#include <cerrno>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>

#include "sdvcpp/fs.hpp"
#include "sdvcpp/sha256.hpp"

namespace sdv {
namespace carstate {

namespace {

constexpr double PI = 3.14159265358979323846;
constexpr std::size_t SLOT_MAX_BYTES = 4096;

std::int64_t abs64(std::int64_t x) { return x < 0 ? -x : x; }

}  // namespace

// ---- the rules ----

bool Lateral::step(const Input& speed, const Input& yaw, std::int64_t now_wall_ns, double& out, Counts& counts) {
    if (!speed.have || !yaw.have) return false;
    if (used_ && yaw.ts_ns == last_yaw_ts_) return false;              // a held yaw never becomes a fresh output; a clock set back is no hold
    const std::int64_t age_v = now_wall_ns - speed.ts_ns, age_y = now_wall_ns - yaw.ts_ns;
    if (age_v < 0 || age_v > INPUT_AGE_MAX_NS || age_y < 0 || age_y > INPUT_AGE_MAX_NS) return false;
    if (abs64(speed.ts_ns - yaw.ts_ns) > STAMP_SKEW_MAX_NS) return false;
    const double a = speed.value * yaw.value * (PI / 180.0);
    used_ = true;                                                        // this yaw stamp is judged, written or counted
    last_yaw_ts_ = yaw.ts_ns;
    if (!std::isfinite(a) || std::fabs(a) > AY_ABS_MAX) {
        ++counts.ay_rejected;
        return false;
    }
    out = a;
    return true;
}

std::int64_t Distance::sample(const Input& speed, Counts& counts) {
    if (!speed.have) return 0;
    if (have_ && speed.ts_ns == ts_ns_) return 0;                       // the same stamp: nothing new
    if (!std::isfinite(speed.value) || std::fabs(speed.value) > SPEED_ABS_MAX) {
        if (!rejected_ || rejected_ts_ != speed.ts_ns) ++counts.speed_rejected;
        rejected_ = true;
        rejected_ts_ = speed.ts_ns;
        return 0;
    }
    const double av = std::fabs(speed.value);
    std::int64_t added = 0;
    if (have_) {
        const std::int64_t dt = speed.ts_ns - ts_ns_;
        if (dt < 0) {
            ++counts.backwards;
        } else if (dt > GAP_MAX_NS) {
            ++counts.gaps;
        } else {
            const double mm = 0.5 * (abs_v_ + av) * (static_cast<double>(dt) / 1e9) * 1000.0 + carry_mm_;
            const double whole = std::floor(mm);
            added = static_cast<std::int64_t>(whole);
            carry_mm_ = mm - whole;
        }
    }
    have_ = true;
    ts_ns_ = speed.ts_ns;
    abs_v_ = av;
    return added;
}

// ---- the record ----

namespace {

json::Value body_of(const Record& r) {
    json::Value o = json::Value::object();
    o.set("format", json::Value::integer(FORMAT));
    o.set("odo_mm", json::Value::integer(r.odo_mm));
    o.set("seq", json::Value::integer(r.seq));
    o.set("trip_mm", json::Value::integer(r.trip_mm));
    return o;
}

}  // namespace

std::string record_text(const Record& r) {
    json::Value body = body_of(r);
    const std::string sum = sha256_hex(json::dump(body, true));
    body.set("sha256", json::Value::string(sum));
    return json::dump(body, true) + "\n";
}

bool record_parse(const std::string& text, Record& out) {
    json::Value v;
    std::string err;
    if (!json::parse(text, v, err) || !v.is_object() || v.o.size() != 5) return false;
    Record r;
    const char* const keys[] = {"format", "odo_mm", "seq", "trip_mm"};
    std::int64_t got[4] = {0, 0, 0, 0};
    for (int i = 0; i < 4; ++i) {
        const json::Value* x = v.get(keys[i]);
        if (x == nullptr || !x->is_int()) return false;
        got[i] = x->i;
    }
    const json::Value* sum = v.get("sha256");
    if (sum == nullptr || !sum->is_string()) return false;
    if (got[0] != FORMAT || got[1] < 0 || got[1] > DIST_MAX_MM || got[2] < 1 || got[2] == INT64_MAX || got[3] < 0 || got[3] > DIST_MAX_MM) return false;
    r.odo_mm = got[1];
    r.seq = got[2];
    r.trip_mm = got[3];
    if (sum->s != sha256_hex(json::dump(body_of(r), true))) return false;
    if (text != record_text(r)) return false;                          // the file is exactly what a save writes, newline included
    out = r;
    return true;
}

// ---- the store ----

namespace {

std::string slot_name(char slot) { return std::string("odo-") + slot + ".json"; }

bool exists(const std::string& path) {
    struct stat st {};
    return ::lstat(path.c_str(), &st) == 0;
}

bool write_all(int fd, const char* p, std::size_t n) {
    while (n > 0) {
        const ssize_t w = ::write(fd, p, n);
        if (w < 0 && errno == EINTR) continue;
        if (w <= 0) return false;
        p += w;
        n -= static_cast<std::size_t>(w);
    }
    return true;
}

}  // namespace

Store::State Store::load(std::vector<json::Value>& events) {
    Record rec[2];
    int kind[2] = {0, 0};                                                // 0 absent, 1 valid, 2 corrupt
    for (int i = 0; i < 2; ++i) {
        std::string text;
        const fs::ReadError e = fs::read_regular(dir_ + "/" + slot_name(static_cast<char>('a' + i)), SLOT_MAX_BYTES, text);
        if (e == fs::ReadError::Missing) kind[i] = 0;
        else if (e != fs::ReadError::None) kind[i] = 2;
        else kind[i] = record_parse(text, rec[i]) ? 1 : 2;
    }
    have_ = false;
    if (kind[0] == 0 && kind[1] == 0) return State::NoStore;
    if (kind[0] != 1 && kind[1] != 1) return State::Bad;
    int win = kind[0] == 1 ? 0 : 1;
    if (kind[0] == 1 && kind[1] == 1 && rec[1].seq > rec[0].seq) win = 1;
    const int other = 1 - win;
    if (kind[other] == 2) {
        const std::string from = dir_ + "/" + slot_name(static_cast<char>('a' + other));
        const std::string base = from + ".bad-" + std::to_string(rec[win].seq);
        std::string to = base;
        for (int n = 1; exists(to) && n < 100; ++n) to = base + "." + std::to_string(n);
        json::Value ev = json::Value::object();
        ev.set("event", json::Value::string("store-slot-corrupt"));
        ev.set("slot", json::Value::string(std::string(1, static_cast<char>('a' + other))));
        if (exists(to) || ::rename(from.c_str(), to.c_str()) != 0) {
            ev.set("moved", json::Value::boolean(false));
            events.push_back(ev);
            return State::Bad;
        }
        ev.set("moved", json::Value::boolean(true));
        ev.set("kept_sequence", json::Value::integer(rec[win].seq));
        events.push_back(ev);
    }
    cur_ = rec[win];
    slot_ = static_cast<char>('a' + win);
    have_ = true;
    return State::Ok;
}

bool Store::write_file(const std::string& name, const Record& r, std::string& why) {
    const std::string path = dir_ + "/" + name, tmp = path + ".tmp";
    const std::string text = record_text(r);
    const int fd = ::open(tmp.c_str(), O_WRONLY | O_CREAT | O_TRUNC | O_NOFOLLOW | O_CLOEXEC, 0600);
    if (fd < 0) {
        why = std::string("open: ") + std::strerror(errno);
        return false;
    }
    if (faults_.fail_saves > 0) {
        --faults_.fail_saves;
        write_all(fd, text.data(), text.size() / 2);                    // a full disk: part of the file, then the error
        ::close(fd);
        why = "write: No space left on device";
        return false;
    }
    if (!write_all(fd, text.data(), text.size())) {
        why = std::string("write: ") + std::strerror(errno);
        ::close(fd);
        return false;
    }
    if (faults_.stop_after_step == 1) ::_exit(137);
    if (::fsync(fd) != 0) {
        why = std::string("fsync: ") + std::strerror(errno);
        ::close(fd);
        return false;
    }
    ::close(fd);
    if (faults_.stop_after_step == 2) ::_exit(137);
    if (::rename(tmp.c_str(), path.c_str()) != 0) {
        why = std::string("rename: ") + std::strerror(errno);
        return false;
    }
    if (faults_.stop_after_step == 3) ::_exit(137);
    const int dfd = ::open(dir_.c_str(), O_RDONLY | O_DIRECTORY | O_CLOEXEC);
    if (dfd < 0) {
        why = std::string("open directory: ") + std::strerror(errno);
        return false;
    }
    const bool synced = ::fsync(dfd) == 0;
    if (!synced) why = std::string("fsync directory: ") + std::strerror(errno);
    ::close(dfd);
    if (synced && faults_.stop_after_step == 4) ::_exit(137);
    return synced;
}

bool Store::save(std::int64_t odo_mm, std::int64_t trip_mm, std::string& why) {
    Record r;
    r.seq = have_ ? cur_.seq + 1 : 1;
    r.odo_mm = odo_mm;
    r.trip_mm = trip_mm;
    const char target = have_ ? (slot_ == 'a' ? 'b' : 'a') : 'a';
    if (!write_file(slot_name(target), r, why)) return false;
    cur_ = r;
    slot_ = target;
    have_ = true;
    return true;
}

bool Store::init(std::string& why) {
    for (char s : {'a', 'b'}) {
        if (exists(dir_ + "/" + slot_name(s))) {
            why = "a slot file exists: move the directory aside first";
            return false;
        }
    }
    have_ = false;
    return save(0, 0, why);
}

bool check_dir(const std::string& dir, bool create, std::string& why) {
    struct stat st {};
    if (::lstat(dir.c_str(), &st) != 0) {
        if (errno != ENOENT || !create || ::mkdir(dir.c_str(), 0700) != 0 || ::lstat(dir.c_str(), &st) != 0) {
            why = "the state directory is missing or cannot be made";
            return false;
        }
    }
    if (!S_ISDIR(st.st_mode)) {
        why = "the state directory is not a directory (a link is refused)";
        return false;
    }
    if (st.st_uid != ::geteuid()) {
        why = "the state directory is not the caller's";
        return false;
    }
    if ((st.st_mode & 077) != 0) {
        why = "the state directory is not mode 0700";
        return false;
    }
    return true;
}

bool loopback_target(const std::string& target) {
    const std::size_t colon = target.rfind(':');
    if (colon == std::string::npos) return false;
    const std::string host = target.substr(0, colon), port = target.substr(colon + 1);
    if (port.empty() || port.size() > 5 || port[0] == '0') return false;
    long p = 0;
    for (char c : port) {
        if (c < '0' || c > '9') return false;
        p = p * 10 + (c - '0');
    }
    if (p < 1 || p > 65535) return false;
    int octets = 0;
    std::size_t i = 0;
    while (octets < 4) {
        std::size_t j = i;
        long v = 0;
        while (j < host.size() && host[j] >= '0' && host[j] <= '9' && j - i < 4) v = v * 10 + (host[j++] - '0');
        if (j == i || (j - i > 1 && host[i] == '0') || v > 255) return false;
        if (octets == 0 && v != 127) return false;
        ++octets;
        i = j;
        if (octets < 4) {
            if (i >= host.size() || host[i] != '.') return false;
            ++i;
        }
    }
    return i == host.size();
}

}  // namespace carstate
}  // namespace sdv
