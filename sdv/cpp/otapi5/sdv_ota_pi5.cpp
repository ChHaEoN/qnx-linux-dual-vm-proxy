// sdv_ota_pi5.cpp -- sdv-ota-pi5, the Orin's push of the Pi 5's payload over adb (sdv/cpp/otapi5; the cpp-rewrite plan's
// CPP-C). The port of sdv/ota/ota_pi5.py's push, step for step and text for text (THE LOCK, THE ORDER and WHAT IT
// WRITES there hold here); ota_pi5.py stays the reference and is never deployed.
//
//   sdv-ota-pi5 --sources
//   sdv-ota-pi5 push --statement FILE --payload DIR (--serial HOST:PORT | --serial-file F) --adb PATH --state DIR
//               KEYS --repo DIR [--adb-image ID] [--armed FILE] [--measurement FILE]
//               [--kuksa HOST:PORT] [--docker PATH] [--docker-word W]... [--proc DIR] [--ip PATH] [--sys-net DIR] [--home D]
//               [--time-state FILE] [--parked RULE] [--bench] [--after-reset]
//   sdv-ota-pi5 push-verified --payload DIR --serial-file F --adb PATH --state DIR KEYS
//               --repo DIR [--adb-image ID] --armed FILE --measurement FILE --kuksa HOST:PORT --docker PATH
//               [--docker-word W]... --proc DIR --ip PATH --sys-net DIR --home D [--parked RULE] [--bench]     < the hand-over frame
//
//   KEYS: --test-key FILE --test-key-pin HEX, or --release-key FILE --release-key-pin HEX, or both. A statement is held to the key of
//   its own kind, and each kind has its own record of the highest accepted sequence (pi5-accepted, pi5-accepted-release).
//
// push is the push by hand (ota_pi5.py's push, its --manifest replaced by the keys and their pins: D-C2); push-verified is
// what ota-lite's hook spawns (plan 6.3): the statement and its signature come only in the stdin frame (otapi5.hpp), are
// verified again here (the key's pin, the companion), and no path of them is read. The adb image's pinned ID comes on
// --adb-image (ota-lite reads adb_image.json: D-C1; absent, the push refuses at `device` as the Python does when the pin is
// unset). adb, docker and ip are absolute paths (sdvcpp's runner looks nothing up on a PATH: D-C5); docker's further words
// come one per --docker-word. Every tool runs with sdvcpp's fixed environment (PATH, LANG=C), no shell, in a process
// group of its own, killed at its bound.
//
// The lock and the earlier status (OTA4b D6 steps 1-2) are this binary's on both paths: ota-pi5.lock taken without
// waiting, the earlier pi5-status.json removed, then the push. push-verified reads its frame before the lock: a frame
// refused, or a command line that does not parse, is exit 2 with one line on stderr and nothing written. Every end before
// the earlier pi5-status.json is removed is exit 3 there, so the hook never reads the earlier push's result as this one's:
// a lock held writes nothing; a lock that cannot be used, or a status that cannot be removed, leaves its line in the log.
//
// Exit: 0 applied; 1 any other result (pi5-status.json written; or the status could not be written: then none is left);
// 2 usage or the hand-over refused; 3 (push-verified only) refused before the earlier status was removed. stdout carries
// one line, "sdv-ota-pi5: <result>" (the Python's "ota_pi5: <result>" with this binary's name; none at exit 3), stderr the
// usage and status-write texts with the same prefix. No serial, address or fingerprint is ever printed, logged or written.
//
// Where it differs from ota_pi5.py, the README says so: no openssl CLI (release.openssl_problem has no counterpart; the
// signature is libcrypto's), the strict JSON reader's refusals (otapi5.hpp), a speed that cannot be read logged with the
// gRPC code's name where the Python logs the exception's class, and the tools' fixed environment.
#include <algorithm>
#include <cerrno>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <ctime>
#include <dirent.h>
#include <fcntl.h>
#include <map>
#include <optional>
#include <pwd.h>
#include <string>
#include <sys/file.h>
#include <sys/stat.h>
#include <unistd.h>
#include <vector>

#include "otapi5.hpp"
#include "sdvcpp/clock.hpp"
#include "sdvcpp/json.hpp"
#include "sdvcpp/kuksa.hpp"
#include "sdvcpp/run.hpp"
#include "sdvcpp/sha256.hpp"
#include "sdvcpp/text.hpp"
#include "sdvcpp/vhal.hpp"

namespace {

using sdv::json::Value;

const char* const NAME = "sdv-ota-pi5";
const std::string DEVICE_ROOT = "/data/vendor/sdv-ota";
const std::string VERIFIER = "/vendor/bin/sdv-ota-verify";
const std::string SERVICE = "vendor.sdv_ota_launch";
const std::string MARKER = "vendor.sdv.units_restored";
const std::string FINGERPRINT = "\"$(getprop ro.build.fingerprint)\"";
const std::string TAP_LABEL = "sdv.aaos.tap";
const std::string SINK_NAME = "vhal_sink.py";
const std::string STATUS_FILE = "pi5-status.json";
const std::string STATUS_TMP = ".pi5-status.json.tmp";
const std::string LOG_FILE = "ota-pi5.jsonl";
const std::string LOCK_FILE = "ota-pi5.lock";
const std::string RECORD_FILE = "pi5-accepted";                     // of the test statements
const std::string RECORD_FILE_RELEASE = "pi5-accepted-release";     // of the releases, which count their own sequences
const std::string OLD_VERIFIER = ": its verifier is probably an older one that keeps no record; install the new vendor image first";
const std::size_t RECORD_MAX = 256;
const std::string SLOT_PROP = "vendor.sdv.ota_slot";
const std::string SPEED_LEAF = "Vehicle.Speed";
const std::string GEAR_LEAF = "Vehicle.Powertrain.Transmission.CurrentGear";
const std::string ENGAGEMENT_LEAF = "Vehicle.DualVm.DriveState.Engagement";
const std::string PARK_LEAF = "Vehicle.Powertrain.Transmission.IsParkLockEngaged";
const std::string BRAKE_LEAF = "Vehicle.Chassis.ParkingBrake.IsEngaged";
const int STANDSTILL_S = 10;                        // ota_lite.STANDSTILL_S
const std::string MARK_LEAF = "Vehicle.DualVm.ParkState.Source";     // ota_lite.MARK_LEAF, and SIMULATED
const std::string SIMULATED = "simulated";
const int NOT_FOUND = 5;                            // gRPC's code: this databroker does not serve the leaf
const std::int64_t VALUE_MAX_AGE_NS = 1000000000LL; // ota_kuksa.MAX_AGE_S
const std::int64_t MARK_MAX_AGE_NS = 3000000000LL;  // ota_kuksa.MARK_MAX_AGE_S
const std::int64_t CONFIRM_NS = 60000000000LL;      // design values (D7), as ota_pi5.py's
const std::int64_t CONFIRM_POLL_NS = 2000000000LL;
const double CONFIRM_S = 60.0;
const double ADB_CALL_S = 60.0;
const double ADB_PUSH_S = 120.0;
const double ROOT_WAIT_S = 60.0;
const int ROOT_CONNECT_TRIES = 5;
const std::int64_t ROOT_CONNECT_GAP_NS = 2000000000LL;
const double QUERY_S = 30.0;
const double RPC_TIMEOUT_S = 1.0;                   // ota_kuksa.RPC_TIMEOUT_S
const std::size_t REASON_MAX = 200;
const std::size_t SERIAL_FILE_MAX = 64;
const char* const DOCKER_MARK = "\x01docker";      // stands for the docker prefix in vhal's argv, as the Python's _DOCKER

std::string pending_query() { return "if [ -e " + DEVICE_ROOT + "/pending ]; then echo pending; else echo none; fi"; }
std::string trial_query() { return "[ -e " + DEVICE_ROOT + "/trial ] && getprop " + MARKER + " && getprop " + SLOT_PROP; }

// --- text as Python treats it --------------------------------------------------------------------------------------------

using sdv::text::Str;

std::string strip(const std::string& s) { return sdv::text::utf8(sdv::text::strip(sdv::text::decode_utf8_replace(s))); }

std::vector<std::string> words(const std::string& s) {
    std::vector<std::string> out;
    for (const Str& w : sdv::text::split(sdv::text::decode_utf8_replace(s))) out.push_back(sdv::text::utf8(w));
    return out;
}

std::vector<std::string> lines(const std::string& s) {
    std::vector<std::string> out;
    for (const Str& w : sdv::text::splitlines(sdv::text::decode_utf8_replace(s))) out.push_back(sdv::text::utf8(w));
    return out;
}

std::string replace_all(std::string s, const std::string& from, const std::string& to) {
    if (from.empty()) return s;
    for (std::size_t at = s.find(from); at != std::string::npos; at = s.find(from, at + to.size())) s.replace(at, from.size(), to);
    return s;
}

std::string fmt_d(long long n) { return std::to_string(n); }

bool all_digits(const std::string& s) {
    return !s.empty() && std::all_of(s.begin(), s.end(), [](char c) { return c >= '0' && c <= '9'; });
}

// ota_pi5.serial_ok: an IPv4 HOST:PORT
bool serial_ok(const std::string& serial) {
    std::size_t c = serial.rfind(':');
    if (c == std::string::npos) return false;
    std::string host = serial.substr(0, c), port = serial.substr(c + 1);
    if (!all_digits(port) || port.size() > 5) return false;
    long p = std::strtol(port.c_str(), nullptr, 10);
    if (p < 1 || p > 65535 || port != std::to_string(p)) return false;
    // ipaddress.IPv4Address: four decimal octets, no leading zero, each <= 255
    int parts = 0;
    std::size_t from = 0;
    while (true) {
        std::size_t dot = host.find('.', from);
        std::string o = host.substr(from, dot == std::string::npos ? std::string::npos : dot - from);
        if (!all_digits(o) || o.size() > 3 || (o.size() > 1 && o[0] == '0') || std::stoi(o) > 255) return false;
        ++parts;
        if (dot == std::string::npos) break;
        from = dot + 1;
    }
    return parts == 4;
}

// --- the runner --------------------------------------------------------------------------------------------------------

struct Ran {
    int rc;
    std::string out, err;
};

// argv with no shell, `data` on stdin (empty: none), the fixed environment; 124 on the bound, 127 when it cannot start,
// -N for signal N (as subprocess gives it)
Ran run_cmd(const std::vector<std::string>& argv, double timeout, const std::string& data) {
    sdv::run::Options o;
    o.argv = argv;
    o.stdin_bytes = data;
    o.timeout_s = timeout;
    sdv::run::Result r = sdv::run::run(o);
    switch (r.how) {
        case sdv::run::Result::How::Exited: return {r.code, r.out, r.err};
        case sdv::run::Result::How::Signalled: return {-r.code, r.out, r.err};
        case sdv::run::Result::How::TimedOut: return {124, "", ""};
        default: return {127, "", ""};
    }
}

// --- the stop of a push at a step --------------------------------------------------------------------------------------

struct Stop {
    std::string step, reason, result;
};

Stop stop(const std::string& step, const std::string& reason, const std::string& result = "refused") {
    return Stop{step, reason, result};
}

// --- the log, the status -----------------------------------------------------------------------------------------------

std::string json_line(const Value& rec) { return sdv::json::dump(rec, true) + "\n"; }

double round3(double x) { return std::nearbyint(x * 1000.0) / 1000.0; }

class Log {
public:
    explicit Log(const std::string& state) : path_(state + "/" + LOG_FILE) {}

    // one JSON line (sorted keys, compact, ASCII), appended without following a link; OsError when it cannot be
    void operator()(const std::string& event, Value fields) const {
        Value rec = Value::object();
        rec.set("t_wall", Value::number(round3(static_cast<double>(sdv::clock::wall_ns()) / 1e9)));
        rec.set("event", Value::string(event));
        for (auto& kv : fields.o) rec.set(kv.first, kv.second);
        std::string data = json_line(rec);
        int fd = ::open(path_.c_str(), O_WRONLY | O_APPEND | O_CREAT | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC, 0600);
        if (fd < 0) throw otapi5::OsError{otapi5::errno_kind(errno)};
        struct stat st {};
        if (::fstat(fd, &st) != 0 || !S_ISREG(st.st_mode)) {
            ::close(fd);
            throw otapi5::OsError{"OSError"};
        }
        ssize_t w = ::write(fd, data.data(), data.size());
        int e = errno;
        ::close(fd);
        if (w < 0) throw otapi5::OsError{otapi5::errno_kind(e)};
    }

    void quiet(const std::string& event, Value fields) const {
        try {
            (*this)(event, std::move(fields));
        } catch (const otapi5::OsError&) {
        }
    }

private:
    std::string path_;
};

// keyword fields as the Python passes them
struct F {
    Value v = Value::object();
    F& s(const char* k, const std::string& x) { v.set(k, Value::string(x)); return *this; }
    F& n(const char* k, long long x) { v.set(k, Value::integer(x)); return *this; }
    F& b(const char* k, bool x) { v.set(k, Value::boolean(x)); return *this; }
    F& o(const char* k, const std::optional<std::string>& x) { v.set(k, x ? Value::string(*x) : Value::null()); return *this; }
    operator Value() const { return v; }
};

void write_status(const std::string& state, const std::optional<std::string>& image_id, const std::optional<std::string>& payload,
                  const std::string& result) {
    Value v = Value::object();
    v.set("image_id", image_id ? Value::string(*image_id) : Value::null());
    v.set("payload", payload ? Value::string(*payload) : Value::null());
    v.set("result", Value::string(result));
    std::string data = sdv::json::dump(v, false);
    std::string tmp = state + "/" + STATUS_TMP;
    int fd = ::open(tmp.c_str(), O_WRONLY | O_CREAT | O_TRUNC | O_NOFOLLOW | O_CLOEXEC, 0644);
    if (fd < 0) throw otapi5::OsError{otapi5::errno_kind(errno)};
    std::size_t off = 0;
    while (off < data.size()) {
        ssize_t w = ::write(fd, data.data() + off, data.size() - off);
        if (w < 0 && errno == EINTR) continue;
        if (w < 0) {
            int e = errno;
            ::close(fd);
            throw otapi5::OsError{otapi5::errno_kind(e)};
        }
        off += static_cast<std::size_t>(w);
    }
    if (::fsync(fd) != 0) {
        int e = errno;
        ::close(fd);
        throw otapi5::OsError{otapi5::errno_kind(e)};
    }
    ::close(fd);
    if (::rename(tmp.c_str(), (state + "/" + STATUS_FILE).c_str()) != 0) throw otapi5::OsError{otapi5::errno_kind(errno)};
}

// --- the lock ----------------------------------------------------------------------------------------------------------

enum class LockGot { Taken, Held, Refused };

// ota_pi5.take_lock: the descriptor, or a refusal at `lock`
LockGot take_lock(const std::string& state, int& fd, Stop& why) {
    std::string path = state + "/" + LOCK_FILE;
    fd = ::open(path.c_str(), O_RDWR | O_CREAT | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC, 0600);
    if (fd < 0) {
        why = stop("lock", "the lock " + LOCK_FILE + " cannot be opened as a regular file (" + otapi5::strerror_text(errno) + ")");
        return LockGot::Refused;
    }
    struct stat st {};
    if (::fstat(fd, &st) != 0 || !S_ISREG(st.st_mode)) {
        ::close(fd);
        fd = -1;
        why = stop("lock", "the lock " + LOCK_FILE + " is not a regular file");
        return LockGot::Refused;
    }
    if (::flock(fd, LOCK_EX | LOCK_NB) != 0) {
        ::close(fd);
        fd = -1;
        why = stop("lock", "another push holds the lock " + LOCK_FILE);
        return LockGot::Held;
    }
    return LockGot::Taken;
}

// --- the highest accepted statement (ota_pi5's parse_record, read_record, write_record, check_order) --------------------

struct Claim {
    long long sequence = 0;
    std::string sha;
    bool operator==(const Claim& o) const { return sequence == o.sequence && sha == o.sha; }
};
using Record = std::map<std::string, Claim>;

bool parse_record(const std::string& text, const char* first, const char* second, Record& out) {
    out.clear();
    std::size_t at = 0;
    for (const char* name : {first, second}) {
        const std::string head = std::string(name) + " ";
        if (text.compare(at, head.size(), head) != 0) continue;
        std::size_t p = at + head.size(), digits = p;
        while (p < text.size() && text[p] >= '0' && text[p] <= '9') ++p;
        if (p == digits || p - digits > 16 || text[digits] == '0' || text.size() - p < 66 || text[p] != ' ' || text[p + 65] != '\n')
            return false;
        std::string sha = text.substr(p + 1, 64);
        if (!std::all_of(sha.begin(), sha.end(), [](char c) { return (c >= '0' && c <= '9') || (c >= 'a' && c <= 'f'); })) return false;
        out[name] = Claim{std::stoll(text.substr(digits, p - digits)), sha};
        at = p + 66;
    }
    return at == text.size();
}

Record read_record(const std::string& state, const std::string& name) {
    int fd = ::open((state + "/" + name).c_str(), O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC);
    if (fd < 0 && errno == ENOENT) return {};
    if (fd < 0)
        throw stop("anti-rollback", name + " cannot be opened as a regular file (" + otapi5::strerror_text(errno) + ")");
    struct stat st {};
    char buf[RECORD_MAX + 1];
    ssize_t n = 0;
    int e = 0;
    if (::fstat(fd, &st) == 0 && S_ISREG(st.st_mode)) {
        do {
            n = ::read(fd, buf, sizeof buf);
        } while (n < 0 && errno == EINTR);
        e = errno;
    }
    ::close(fd);
    if (n < 0) throw otapi5::OsError{otapi5::errno_kind(e)};
    Record out;
    if (n == 0 || static_cast<std::size_t>(n) > RECORD_MAX ||
        !parse_record(std::string(buf, static_cast<std::size_t>(n)), "accepted", "trying", out))
        throw stop("anti-rollback", name + " is not in its form");
    return out;
}

void write_record(const std::string& state, const std::string& name, const Record& rec) {
    std::string data;
    for (const char* line : {"accepted", "trying"}) {
        auto it = rec.find(line);
        if (it != rec.end()) data += std::string(line) + " " + fmt_d(it->second.sequence) + " " + it->second.sha + "\n";
    }
    const std::string tmp = state + "/." + name + ".tmp";
    int fd = ::open(tmp.c_str(), O_WRONLY | O_CREAT | O_TRUNC | O_NOFOLLOW | O_CLOEXEC, 0600);
    if (fd < 0) throw otapi5::OsError{otapi5::errno_kind(errno)};
    bool ok = ::write(fd, data.data(), data.size()) == static_cast<ssize_t>(data.size()) && ::fsync(fd) == 0;
    int e = errno;
    ::close(fd);
    if (!ok) throw otapi5::OsError{otapi5::errno_kind(e)};
    if (::rename(tmp.c_str(), (state + "/" + name).c_str()) != 0) throw otapi5::OsError{otapi5::errno_kind(errno)};
    fd = ::open(state.c_str(), O_RDONLY | O_CLOEXEC);
    if (fd < 0) throw otapi5::OsError{otapi5::errno_kind(errno)};
    ok = ::fsync(fd) == 0;
    e = errno;
    ::close(fd);
    if (!ok) throw otapi5::OsError{otapi5::errno_kind(e)};
}

std::optional<Claim> claim_of(const Record& rec, const char* name) {
    auto it = rec.find(name);
    return it == rec.end() ? std::nullopt : std::optional<Claim>(it->second);
}

void check_order(const Claim& c, const std::optional<Claim>& have, const std::string& whose) {
    if (have && c.sequence < have->sequence)
        throw stop("anti-rollback", "the statement's sequence " + fmt_d(c.sequence) + " is below " + fmt_d(have->sequence) +
                                        ", the highest accepted one in " + whose + " record");
    if (have && c.sequence == have->sequence && c.sha != have->sha)
        throw stop("anti-rollback", "the statement's sequence " + fmt_d(have->sequence) + " was accepted for another statement, by " +
                                        whose + " record");
}

// the Orin's clock as the verifier's activate takes it
std::string now_text() {
    std::time_t t = static_cast<std::time_t>(sdv::clock::wall_ns() / 1000000000LL);
    struct tm tm {};
    ::gmtime_r(&t, &tm);
    char buf[32];
    std::strftime(buf, sizeof buf, "%Y-%m-%dT%H:%M:%SZ", &tm);
    return buf;
}

// --- the inputs --------------------------------------------------------------------------------------------------------

struct Args {
    bool verified = false;                           // push-verified
    std::string statement, payload, serial, serial_file, adb, state, test_key, test_key_pin, release_key, release_key_pin, repo, adb_image;
    bool has_serial = false, has_adb_image = false;
    bool after_reset = false;                        // push only
    std::string time_state = "/run/sdv-time/state";  // push only: push-verified's statement passed ota-lite's gate
    std::string armed = "/run/sdv-local/ota-armed", measurement = "/run/sdv-local/measurement";
    std::string kuksa = "127.0.0.1:55555", proc = "/proc", ip = "/usr/sbin/ip", sys_net = "/sys/class/net", home;
    std::vector<std::string> docker = {"/usr/bin/docker"};
    bool bench = false;                              // the manifest says that this board stands on a bench (ota_manifest.is_bench)
    std::string parked = "speed";                    // the manifest's ota.parked: ota_lite.PARKED's rules
};

// --- the push ----------------------------------------------------------------------------------------------------------

class Push {
public:
    Push(const Args& a, const std::string& data, const std::string& sig)
        : a_(a), log_(a.state), data_(data), sig_(sig), serial_(a.has_serial ? a.serial : "") {}

    std::string run_locked();

private:
    const Args& a_;
    Log log_;
    std::string data_, sig_;
    std::string serial_;
    std::optional<std::string> image_id_, payload_;
    otapi5::Payload parts_;
    std::string step_ = "statement";
    bool activated_ = false;
    std::string slot_;                                   // the slot activated
    Claim claim_;                                        // the statement's sequence and sha256
    bool test_ = true;                                   // the statement's kind, by which the key and the records are chosen
    const std::string& record_file() const { return test_ ? RECORD_FILE : RECORD_FILE_RELEASE; }
    Record record_;                                      // this Orin's record of that kind
    bool source_made_ = false;
    std::optional<sdv::kuksa::Client> source_;

    std::string host() const { return serial_.substr(0, serial_.rfind(':')); }

    std::string hide(std::string text) const {
        if (!serial_.empty()) {
            text = replace_all(text, serial_, "<serial>");
            text = replace_all(text, host(), "<serial>");
        }
        return text;
    }

    // the device verifier's refusal line as logged (ota_pi5.Push.scrub)
    std::string scrub(const std::string& err) const {
        std::vector<std::string> ls = lines(strip(err));
        std::string line = hide(ls.empty() ? std::string() : ls[0]);
        const std::string head = "sdv-ota-verify: ";
        bool ok = line.size() > head.size() && line.size() <= head.size() + REASON_MAX && line.compare(0, head.size(), head) == 0;
        for (std::size_t i = head.size(); ok && i < line.size(); ++i) {
            char c = line[i];
            ok = (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || (c != '\0' && std::strchr(" ,'()._-", c) != nullptr);
        }
        return ok ? line : "(the device's message is not shown)";
    }

    Ran adb(const std::vector<std::string>& args, double timeout = ADB_CALL_S, const std::string& data = "") {
        std::vector<std::string> argv = {a_.adb, "-s", serial_};
        argv.insert(argv.end(), args.begin(), args.end());
        return run_cmd(argv, timeout, data);
    }

    Ran shell(const std::string& cmd, double timeout = ADB_CALL_S) { return adb({"shell", cmd}, timeout); }

    bool connect() {
        Ran r = run_cmd({a_.adb, "connect", serial_}, ADB_CALL_S, "");
        if (r.rc != 0) return false;
        for (const std::string& ln : lines(r.out)) {
            std::string s = strip(ln);
            if (s == "connected to " + serial_ || s == "already connected to " + serial_) return true;
        }
        return false;
    }

    // vhal_launch's Runner over this push's: the docker mark expands to the docker prefix, and a docker call that fails
    // answers its exit status only
    sdv::vhal::Answer vrun(const std::vector<std::string>& argv, double timeout) {
        std::vector<std::string> w = argv;
        bool docker = !w.empty() && w[0] == DOCKER_MARK;
        if (docker) {
            w.erase(w.begin());
            w.insert(w.begin(), a_.docker.begin(), a_.docker.end());
        }
        Ran r = run_cmd(w, timeout, "");
        sdv::vhal::Answer ans;
        ans.rc = r.rc;
        ans.text = docker && r.rc != 0 ? "exit " + fmt_d(r.rc)
                                       : sdv::text::utf8(sdv::text::decode_utf8_replace(r.out)) +
                                             sdv::text::utf8(sdv::text::decode_utf8_replace(r.err));
        return ans;
    }

    [[noreturn]] void failed(const std::string& step, const std::string& reason) {
        Ran r = adb({"get-state"});
        throw stop(step, reason, r.rc == 0 && strip(r.out) == "device" ? "refused" : "unreachable");
    }

    void read_serial_file();
    void gate_clock();
    void own_checks();
    bool gate_parked();
    bool reads_parked(const std::string& leaf);
    bool simulated(const std::string& leaf);
    void may_run();
    void server_and_route();
    std::string device();
    void device_order();
    std::string accepted();
    void clear_pending();
    void wait_exec(const std::string& why);
    std::string inactive_slot();
    void push_slot(const std::string& slot);
    void verify_slot(const std::string& slot);
    bool answers(const std::string& row);
    bool restart(bool reset, bool quiet);
    bool confirmed(const std::string& slot);
    enum class Trial { Pending, Confirmed, Gone, Unknown };
    Trial trial_state();
    std::string rollback(bool quiet);
    std::string rollback_after_error();
    void note(bool quiet, const std::string& event, Value fields) const {
        if (quiet) log_.quiet(event, std::move(fields));
        else log_(event, std::move(fields));
    }
};

void Push::read_serial_file() {
    const std::string& path = a_.serial_file;
    if (otapi5::inside_repo(otapi5::expand(path, a_.home), a_.repo))
        throw stop("serial", "the serial file is inside the repo: it never enters the repo");
    int fd = ::open(path.c_str(), O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC);
    if (fd < 0)
        throw stop("serial", "the serial file cannot be opened as a regular file (" + otapi5::strerror_text(errno) + ")");
    struct stat st {};
    if (::fstat(fd, &st) != 0 || !S_ISREG(st.st_mode)) {
        ::close(fd);
        throw stop("serial", "the serial file is not a regular file");
    }
    if (st.st_mode & 077) {
        ::close(fd);
        char mode[8];
        std::snprintf(mode, sizeof mode, "%04o", static_cast<unsigned>(st.st_mode & 07777));
        throw stop("serial", std::string("the serial file's mode is ") + mode + ": it must be its owner's only (0600)");
    }
    char buf[SERIAL_FILE_MAX + 1];
    ssize_t n;
    do {
        n = ::read(fd, buf, sizeof buf);
    } while (n < 0 && errno == EINTR);
    int e = errno;
    ::close(fd);
    if (n < 0) throw otapi5::OsError{otapi5::errno_kind(e)};
    std::string data(buf, static_cast<std::size_t>(n));
    std::string text = !data.empty() && data.back() == '\n' ? data.substr(0, data.size() - 1) : data;
    bool ascii = std::all_of(text.begin(), text.end(), [](char c) { return static_cast<unsigned char>(c) < 0x80; });
    std::string serial = ascii ? text : "";
    if (data.size() > SERIAL_FILE_MAX || serial.find('\n') != std::string::npos || !serial_ok(serial))
        throw stop("serial", "the serial file is not one IPv4 HOST:PORT line");
    serial_ = serial;
}

// ota_lite.gate_clock: the time gate's file must read `network`, else no statement's not_after is judged
void Push::gate_clock() {
    const std::string why = "the clock is not checked: the time state ";
    int fd = ::open(a_.time_state.c_str(), O_RDONLY | O_CLOEXEC);
    char buf[64];
    ssize_t n = -1;
    if (fd >= 0) {
        do {
            n = ::read(fd, buf, sizeof buf);
        } while (n < 0 && errno == EINTR);
    }
    int e = errno;
    if (fd >= 0) ::close(fd);
    if (n < 0) throw stop("may-run", why + "cannot be read (" + otapi5::strerror_text(e) + ")");
    std::string word(buf, static_cast<std::size_t>(n));
    const char* blanks = " \t\n\r\v\f";                // bytes.strip()'s
    std::size_t first = word.find_first_not_of(blanks);
    word = first == std::string::npos ? "" : word.substr(first, word.find_last_not_of(blanks) - first + 1);
    if (word != "network") throw stop("may-run", why + "is not network");
}

void Push::own_checks() {
    step_ = "statement";
    std::string data = data_, sig = sig_;
    std::string refused;
    if (!a_.verified) {                                  // the push by hand reads its files; the hook's bytes are given (H13)
        if (!otapi5::read_bounded(a_.statement, otapi5::STATEMENT_MAX, "the statement file", data, refused))
            throw stop("statement", refused);
        std::string sigpath = a_.statement.substr(0, a_.statement.size() - 5) + ".sig";
        if (!otapi5::read_bounded(sigpath, otapi5::SIG_BYTES, "the signature file", sig, refused))
            throw stop("statement", refused);
    }
    Value claimed;
    if (!otapi5::release_parse(data, "statement", claimed, refused)) throw stop("statement", refused);
    if (otapi5::image_id_ok(claimed.get("image_id"))) image_id_ = claimed.get("image_id")->s;
    const Value* test = claimed.get("test");
    test_ = test != nullptr && test->is_bool() && test->b;
    const std::string kind = test_ ? "test" : "release";
    const std::string& key = test_ ? a_.test_key : a_.release_key;
    if (key.empty()) throw stop("statement", "a " + kind + " statement, and no " + kind + " key is pinned");
    if (!a_.verified) gate_clock();
    Value st;
    if (!otapi5::verify(data, sig, otapi5::expand(key, a_.home), test_ ? a_.test_key_pin : a_.release_key_pin, sdv::clock::wall_ns(), st,
                        refused))
        throw stop("statement", refused);
    log_("statement", F().b("ok", true).s("image_id", st.get("image_id")->s).n("sequence", st.get("sequence")->i));
    step_ = "payload";
    if (!otapi5::load_payload(a_.payload, parts_, refused)) throw stop("payload", refused);
    payload_ = parts_.digest;
    bool companion = false;
    for (const Value& c : st.get("companions")->a) companion = companion || c.s == parts_.digest;
    if (!companion) throw stop("payload", "the payload's digest is none of the statement's companions");
    parts_.bodies["statement.json"] = data;
    parts_.bodies["statement.sig"] = sig;
    log_("payload", F().b("ok", true).s("payload", parts_.digest).n("files", static_cast<long long>(parts_.files.size()))
                        .n("rows", static_cast<long long>(parts_.vhal.size())));
    step_ = "anti-rollback";
    claim_ = Claim{st.get("sequence")->i, sdv::sha256_hex(data)};
    record_ = read_record(a_.state, record_file());
    check_order(claim_, claim_of(record_, "accepted"), "this Orin's");
}

// A number that reads 0, or for a switch a true, and was written at most VALUE_MAX_AGE_NS ago (ota_kuksa._value's rule). The databroker keeps a signal's
// last value when its provider ends, so one that is older, carries no timestamp or is ahead of this clock proves nothing.
bool parked_now(const sdv::kuksa::Datapoint& dp, bool is_switch) {
    const std::int64_t age = sdv::clock::wall_ns() - dp.ts_ns;
    if (!dp.has_ts || age < 0 || age > VALUE_MAX_AGE_NS) return false;
    using K = sdv::kuksa::Value::Kind;
    const sdv::kuksa::Value& v = dp.value;
    if (is_switch) return v.kind == K::Bool && v.b;
    switch (v.kind) {
        case K::Int32: case K::Int64: return v.i == 0;
        case K::Uint32: case K::Uint64: return v.u == 0;
        case K::Float: case K::Double: return v.d == 0.0;
        default: return false;
    }
}

// Whether MARK_LEAF says that the switch `leaf`, just read, is a simulated car's. The mark counts until it is known to be older than
// MARK_MAX_AGE_NS: its time is when the databroker took it, which is before the values written after it, so the two are not compared.
// A databroker that does not serve the mark has none; one that cannot be read counts as one that says so.
bool Push::simulated(const std::string& leaf) {
    sdv::kuksa::Datapoint mark;
    const sdv::kuksa::Status s = source_->get_value(MARK_LEAF, RPC_TIMEOUT_S, mark);
    if (s.code == NOT_FOUND) return false;
    if (!s.ok()) {
        log_("speed-error", F().s("error", sdv::kuksa::code_name(s.code)));
        return true;
    }
    if (mark.value.kind != sdv::kuksa::Value::Kind::String || mark.value.s != SIMULATED ||
        (mark.has_ts && mark.ts_ns < sdv::clock::wall_ns() - MARK_MAX_AGE_NS))
        return false;
    log_("parked-simulated", F().s("leaf", leaf));
    return true;
}

// ota_lite.reads_parked(leaf)
bool Push::reads_parked(const std::string& leaf) {
    sdv::kuksa::Datapoint dp;
    const sdv::kuksa::Status s = source_->get_value(leaf, RPC_TIMEOUT_S, dp);
    if (s.ok()) {
        const bool is_switch = leaf == PARK_LEAF || leaf == BRAKE_LEAF;
        return parked_now(dp, is_switch) && (!is_switch || a_.bench || !simulated(leaf));
    }
    log_("speed-error", F().s("error", sdv::kuksa::code_name(s.code)));     // the gRPC code's name, where the Python logs its class
    return false;
}

// ota_lite.gate_armed_and_parked on the databroker's leaves
bool Push::gate_parked() {
    struct stat st {};
    if (::stat(a_.armed.c_str(), &st) != 0) throw stop("may-run", "the ota-armed marker is not set");
    if (!source_made_) {                                 // ota_pi5.source_once: the client made at the first read
        source_.emplace(a_.kuksa);
        source_made_ = true;
    }
    if (a_.parked == "speed") {
        const bool parked = reads_parked(SPEED_LEAF);
        log_("parked", F().b("parked", parked));
        return parked;
    }
    std::vector<std::string> leaves = {SPEED_LEAF, GEAR_LEAF};                  // ota_lite.PARKED
    if (a_.parked == "secured") leaves.push_back(ENGAGEMENT_LEAF);
    if (a_.parked == "held") leaves = {SPEED_LEAF, PARK_LEAF, BRAKE_LEAF, ENGAGEMENT_LEAF};
    for (int i = 0; i <= STANDSTILL_S; ++i) {
        if (i > 0) sdv::clock::sleep_ns(1000000000LL);
        for (const std::string& leaf : leaves)
            if (!reads_parked(leaf)) {
                log_("parked", F().b("parked", false).s("rule", a_.parked).s("leaf", leaf));
                return false;
            }
    }
    log_("parked", F().b("parked", true).s("rule", a_.parked));
    return true;
}

std::optional<long long> sink_process(const std::string& proc) {
    DIR* d = ::opendir(proc.c_str());
    if (d == nullptr) throw stop("may-run", "the process table cannot be read: whether the bridge's sink runs is not known");
    std::vector<std::string> names;
    while (struct dirent* e = ::readdir(d)) {
        std::string n = e->d_name;
        if (n != "." && n != "..") names.push_back(n);
    }
    ::closedir(d);
    std::sort(names.begin(), names.end());
    for (const std::string& n : names) {
        if (!all_digits(n) || n.size() > 18 || std::stoll(n) == static_cast<long long>(::getpid())) continue;
        std::string raw;
        int fd = ::open((proc + "/" + n + "/cmdline").c_str(), O_RDONLY | O_CLOEXEC);
        if (fd < 0) continue;
        char buf[65536];
        ssize_t r;
        bool bad = false;
        while ((r = ::read(fd, buf, sizeof buf)) != 0) {
            if (r < 0 && errno == EINTR) continue;
            if (r < 0) { bad = true; break; }
            raw.append(buf, static_cast<std::size_t>(r));
        }
        ::close(fd);
        if (bad) continue;
        std::size_t from = 0;
        while (from <= raw.size()) {
            std::size_t z = raw.find('\0', from);
            std::string w = raw.substr(from, z == std::string::npos ? std::string::npos : z - from);
            if (!w.empty() && w.substr(w.rfind('/') == std::string::npos ? 0 : w.rfind('/') + 1) == SINK_NAME)
                return std::stoll(n);
            if (z == std::string::npos) break;
            from = z + 1;
        }
    }
    return std::nullopt;
}

void Push::may_run() {
    step_ = "may-run";
    if (!gate_parked()) throw stop("may-run", "the vehicle is not parked");
    struct stat st {};
    if (::lstat(a_.measurement.c_str(), &st) == 0) throw stop("may-run", "a measurement session is marked");
    std::vector<std::string> argv = a_.docker;
    for (const char* w : {"ps", "-q", "--no-trunc", "--filter"}) argv.push_back(w);
    argv.push_back("label=" + TAP_LABEL);
    Ran r = run_cmd(argv, QUERY_S, "");
    if (r.rc != 0) throw stop("may-run", "docker ps failed (exit " + fmt_d(r.rc) + "): whether the bridge's sink runs cannot be read");
    if (!words(r.out).empty()) throw stop("may-run", "the bridge's sink is not idle: a running container labelled " + TAP_LABEL);
    std::optional<long long> pid = sink_process(a_.proc);
    if (pid) throw stop("may-run", "the bridge's sink is not idle: a " + SINK_NAME + " process (pid " + fmt_d(*pid) + ")");
    log_("may-run", F().b("ok", true));
}

void Push::server_and_route() {
    auto runner = [this](const std::vector<std::string>& argv, double timeout) { return vrun(argv, timeout); };
    std::optional<sdv::vhal::Server> found;
    std::string text;
    sdv::vhal::Query q = sdv::vhal::find_server(runner, DOCKER_MARK, found, text);
    if (q != sdv::vhal::Query::Ok) throw stop("device", hide(text));
    std::string adb_name = sdv::vhal::ADB_NAME;
    if (!found || found->state != "running")
        throw stop("device", "no adb server container is running (" + adb_name + "): it is started apart from the push", "unreachable");
    if (!a_.has_adb_image)
        throw stop("device", "the adb image's pin is unset or out of its form (adb_image.json): the server found cannot be checked");
    if (found->image != a_.adb_image)
        throw stop("device", "the adb server found running is not the pinned adb image (" + adb_name + ")");
    std::string dev, refused;
    if (!sdv::vhal::route_device(runner, a_.ip, host(), a_.sys_net, dev, refused)) throw stop("device", hide(refused));
    std::vector<std::string> wide;
    for (const auto& l : sdv::vhal::listeners(a_.proc, 5037)) {
        std::string w = l.second ? "loopback" : l.first == "0.0.0.0" || l.first == "::" ? l.first : "an address of this host";
        if (std::find(wide.begin(), wide.end(), w) == wide.end()) wide.push_back(w);
    }
    if (!wide.empty()) {
        std::sort(wide.begin(), wide.end());
        std::string joined;
        for (std::size_t i = 0; i < wide.size(); ++i) joined += (i ? ", " : "") + wide[i];
        throw stop("device", hide("something listens on port 5037 (" + joined +
                                  "): the adb server listens on no TCP port, stop that one first"));
    }
    log_("server", F().b("ok", true));
}

std::string Push::device() {
    step_ = "device";
    server_and_route();
    if (!connect()) throw stop("device", "adb connect did not answer the serial connected", "unreachable");
    Ran r = adb({"get-state"});
    if (r.rc != 0 || strip(r.out) != "device")
        throw stop("device", "adb get-state did not answer device (exit " + fmt_d(r.rc) + ")", "unreachable");
    adb({"root"});
    for (int i = 0; i < ROOT_CONNECT_TRIES; ++i) {
        if (i) sdv::clock::sleep_ns(ROOT_CONNECT_GAP_NS);
        if (connect()) break;
    }
    adb({"wait-for-device"}, ROOT_WAIT_S);
    r = shell("id -u");
    if (r.rc != 0) throw stop("device", "adb shell did not answer (exit " + fmt_d(r.rc) + ")", "unreachable");
    if (strip(r.out) != "0") throw stop("device", "the device's adb shell is not root");
    log_("device", F().b("ok", true));
    step_ = "anti-rollback";
    device_order();
    step_ = "slot";
    wait_exec("the launcher named no slot it ran within 60 s: its start since the boot or its last restart has not reached "
              "its exec");
    clear_pending();
    std::string slot = inactive_slot();
    step_ = "push";
    push_slot(slot);
    step_ = "verify";
    verify_slot(slot);
    step_ = "activate";
    r = shell(VERIFIER + " activate " + slot + " " + FINGERPRINT + " " + now_text());
    if (r.rc != 0) {
        std::string why = "the device's verifier refused to activate, or did not run (exit " + fmt_d(r.rc) + "): " + scrub(r.err);
        Ran rb = shell(VERIFIER + " rollback");
        log_("rollback", F().b("ok", rb.rc == 0).s("after", "activate"));
        failed("activate", why);
    }
    activated_ = true;
    slot_ = slot;
    log_("activate", F().s("slot", slot));
    step_ = "confirm";
    if (restart(true, false) && confirmed(slot)) {
        Record trying = record_;
        trying["trying"] = claim_;
        write_record(a_.state, record_file(), trying);
        r = shell(VERIFIER + " confirm");
        if (r.rc == 0) {
            log_.quiet("confirm", F().b("ok", true));    // confirmed: no failed log write may undo it
            return accepted();
        }
        log_("confirm", F().b("ok", false).s("reason", "sdv-ota-verify confirm failed (exit " + fmt_d(r.rc) + ")"));
    }
    return rollback(false);
}

// ota_pi5.Push.device_order: the Pi 5's own record against this Orin's, then the statement against both
void Push::device_order() {
    Ran r = shell(VERIFIER + " accepted");
    if (r.rc != 0)
        failed("anti-rollback", "the Pi 5's record of the highest accepted statement could not be read (exit " + fmt_d(r.rc) + ")" +
                                    (r.rc == 2 ? OLD_VERIFIER : ""));
    Record found;
    if (!parse_record(r.out, "release", "test", found))
        throw stop("anti-rollback", "the Pi 5's record of the highest accepted statement is not in its form");
    std::optional<Claim> theirs = claim_of(found, test_ ? "test" : "release"), trying = claim_of(record_, "trying");
    if (trying && theirs && *theirs == *trying) {        // a confirm whose answer was lost
        record_ = Record{{"accepted", *trying}};
        write_record(a_.state, record_file(), record_);
    }
    std::optional<Claim> ours = claim_of(record_, "accepted");
    bool lost = ours && (!theirs || theirs->sequence < ours->sequence || (theirs->sequence == ours->sequence && !(*theirs == *ours)));
    auto seq = [](const std::optional<Claim>& c) { return c ? Value::integer(c->sequence) : Value::null(); };
    Value line = F().b("lost", lost);
    line.set("orin", seq(ours));
    line.set("device", seq(theirs));
    log_("accepted", line);
    if (lost && !a_.after_reset)
        throw stop("anti-rollback", "the Pi 5's record of the highest accepted statement is missing or not this Orin's: its data was "
                                    "wiped or the record was changed; after a reset, push by hand with --after-reset");
    check_order(claim_, ours, "this Orin's");
    check_order(claim_, theirs, "the Pi 5's");
}

// ota_pi5.Push.accepted: this Orin's record raised; a write that fails leaves `trying` for the next push to settle
std::string Push::accepted() {
    try {
        write_record(a_.state, record_file(), Record{{"accepted", claim_}});
    } catch (const otapi5::OsError& e) {
        log_.quiet("accepted", F().b("ok", false).s("reason", record_file() + " could not be written (" + e.kind + ")"));
    }
    return "applied";
}

void Push::clear_pending() {
    Ran r = shell(pending_query());
    if (r.rc != 0) failed("slot", "whether a trial is pending could not be read (exit " + fmt_d(r.rc) + ")");
    std::string s = strip(r.out);
    if (s == "none") return;
    if (s != "pending") throw stop("slot", "the device's answer on a pending trial is neither pending nor none");
    r = shell(VERIFIER + " rollback");
    if (r.rc != 0) failed("slot", "an earlier trial is pending and could not be rolled back (exit " + fmt_d(r.rc) + ")");
    r = shell("setprop " + SLOT_PROP + " none");
    if (r.rc != 0) failed("slot", "the ran-slot property could not be reset (exit " + fmt_d(r.rc) + ")");
    if (!restart(false, false)) failed("slot", "the launcher could not be restarted after an earlier trial was rolled back");
    wait_exec("the launcher named no slot it ran within 60 s of its restart");
    log_("slot", F().s("pending", "rolled-back"));
}

void Push::wait_exec(const std::string& why) {
    std::int64_t start = sdv::clock::mono_ns();
    while (true) {
        Ran r = shell("getprop " + SLOT_PROP);
        std::string s = strip(r.out);
        if (r.rc == 0 && (s == "a" || s == "b" || s == "vendor")) return;
        if (sdv::clock::mono_ns() - start >= CONFIRM_NS) failed("slot", why);
        sdv::clock::sleep_ns(CONFIRM_POLL_NS);
    }
}

std::string Push::inactive_slot() {
    Ran r = shell("readlink " + DEVICE_ROOT + "/current || echo none");
    if (r.rc != 0) throw stop("slot", "the current link could not be read (exit " + fmt_d(r.rc) + ")", "unreachable");
    std::string cur = strip(r.out), slot;
    if (cur == "none") slot = "a";
    else if (cur == "a" || cur == "b") slot = cur == "a" ? "b" : "a";
    else throw stop("slot", "the device's current link names no slot");
    log_("slot", F().o("current", cur == "none" ? std::nullopt : std::optional<std::string>(cur)).s("slot", slot));
    return slot;
}

void Push::push_slot(const std::string& slot) {
    std::string d = DEVICE_ROOT + "/" + slot;
    Ran r = shell("readlink " + DEVICE_ROOT + "/previous || echo none");
    if (r.rc != 0) failed("push", "the previous link could not be read (exit " + fmt_d(r.rc) + ")");
    if (strip(r.out) == slot) {                          // D10: never a previous naming a refilled, unconfirmed slot
        r = shell("rm -f " + DEVICE_ROOT + "/previous && sync");
        if (r.rc != 0) failed("push", "the previous link naming the slot could not be removed (exit " + fmt_d(r.rc) + ")");
        log_("previous", F().s("dropped", slot));
    }
    r = shell("rm -rf " + d + " && mkdir -p " + d);
    if (r.rc != 0) failed("push", "the slot could not be emptied (exit " + fmt_d(r.rc) + ")");
    std::vector<std::string> names = {"statement.json", "statement.sig", otapi5::LIST_NAME};
    for (const auto& f : parts_.files) names.push_back(f.second);
    for (const std::string& name : names) {
        r = adb({"shell", "-T", "cat > " + d + "/" + name}, ADB_PUSH_S, parts_.bodies.at(name));
        if (r.rc != 0) failed("push", "the write of " + name + " failed (exit " + fmt_d(r.rc) + ")");
    }
    r = shell("sync", ADB_PUSH_S);                       // on the flash before activate makes the slot current
    if (r.rc != 0) failed("push", "the slot's files could not be synced (exit " + fmt_d(r.rc) + ")");
    log_("pushed", F().s("slot", slot).n("files", static_cast<long long>(names.size())));
}

void Push::verify_slot(const std::string& slot) {
    Ran r = shell(VERIFIER + " verify " + slot + " " + FINGERPRINT);
    if (r.rc != 0) throw stop("verify", "the device's verifier refused or did not run (exit " + fmt_d(r.rc) + "): " + scrub(r.err));
    std::vector<std::string> rows = words(r.out);
    bool same = rows == parts_.vhal;
    for (const std::string& row : rows) {
        bool form = row.size() == 10 && row.compare(0, 2, "0x") == 0 &&
                    std::all_of(row.begin() + 2, row.end(), [](char c) { return (c >= '0' && c <= '9') || (c >= 'a' && c <= 'f'); });
        same = same && form;
    }
    if (!same) throw stop("verify", "the device's verifier printed other rows than the payload lists");
    for (const std::string& row : rows)
        if (!answers(row)) throw stop("vhal", "row " + row + " does not answer a get");
    log_("verify", F().b("ok", true).s("slot", slot).n("rows", static_cast<long long>(rows.size())));
}

bool Push::answers(const std::string& row) {
    Ran r = shell("cmd car_service get-property-value " + row);
    return r.rc == 0 && sdv::text::utf8(sdv::text::decode_utf8_replace(r.out)).find("Value: ") != std::string::npos;
}

bool Push::restart(bool reset, bool quiet) {
    if (reset) {
        Ran r = shell("setprop " + MARKER + " 0");
        if (r.rc != 0) {
            note(quiet, "restart", F().b("ok", false).s("reason", "the marker could not be reset (exit " + fmt_d(r.rc) + ")"));
            return false;
        }
    }
    Ran r = shell("setprop ctl.restart " + SERVICE);
    note(quiet, "restart", F().b("ok", r.rc == 0));
    return r.rc == 0;
}

bool Push::confirmed(const std::string& slot) {
    std::int64_t start = sdv::clock::mono_ns();
    while (true) {
        Ran r = shell(trial_query());
        if (r.rc == 0 && words(r.out) == std::vector<std::string>{"1", slot} && (parts_.vhal.empty() || answers(parts_.vhal[0])))
            return true;
        if (sdv::clock::mono_ns() - start >= CONFIRM_NS) {
            log_("confirm", F().b("ok", false).s("reason", "no confirmation within 60 s"));
            return false;
        }
        sdv::clock::sleep_ns(CONFIRM_POLL_NS);
    }
}

// ota_pi5.Push.trial_state: what became of the pushed slot's trial, read on the device
Push::Trial Push::trial_state() {
    Ran r = shell("id -u");                              // another user than root cannot see into the slot root
    if (r.rc != 0 || strip(r.out) != "0") return Trial::Unknown;
    r = shell(pending_query());
    std::string s = strip(r.out);
    if (r.rc == 0 && s == "pending") return Trial::Pending;
    if (r.rc != 0 || s != "none") return Trial::Unknown;
    r = shell("readlink " + DEVICE_ROOT + "/current || echo none");
    s = strip(r.out);
    if (r.rc != 0 || (s != "a" && s != "b" && s != "none")) return Trial::Unknown;
    return s == slot_ ? Trial::Confirmed : Trial::Gone;
}

std::string Push::rollback(bool quiet) {
    Trial state = trial_state();
    Ran r;
    r.rc = 0;
    if (state != Trial::Confirmed) {
        r = shell(VERIFIER + " rollback");
        state = trial_state();                           // its exit 0 says nothing: a confirm may have ended just before it
    }
    if (state == Trial::Confirmed) {
        log_.quiet("confirm", F().b("ok", true).s("read", "nothing pending and the pushed slot current"));
        return accepted();
    }
    if (r.rc != 0 && state != Trial::Pending && state != Trial::Gone)
        throw stop("rollback", "the rollback failed (exit " + fmt_d(r.rc) + ") and the device's state could not be read: whether the "
                               "pushed slot is confirmed is not known; the launcher rolls an unconfirmed trial back at its next "
                               "start", "unreachable");
    if (r.rc != 0 && state == Trial::Pending)
        throw stop("rollback", "the rollback could not be made (exit " + fmt_d(r.rc) + "): the launcher rolls the unconfirmed "
                               "trial back at its next start", "unreachable");
    note(quiet, "rollback", F().b("ok", true));
    r = shell("setprop " + SLOT_PROP + " none");
    if (r.rc != 0)
        note(quiet, "slot", F().b("ok", false).s("reason", "the ran-slot property could not be reset before the restart (exit " +
                                                         fmt_d(r.rc) + ")"));
    if (!restart(false, quiet))
        throw stop("rollback", "the launcher could not be restarted after the rollback: it runs the rolled-back slot at its next "
                               "start", "unreachable");
    if (state != Trial::Gone)
        throw stop("rollback", "the device did not say after the rollback that it was made: whether the pushed slot is confirmed "
                               "is not known", "unreachable");
    return "rolled-back";
}

std::string Push::rollback_after_error() {
    try {
        return rollback(true);
    } catch (const Stop& s) {
        return s.result;
    } catch (const otapi5::OsError&) {
        return "unreachable";
    }
}

std::string Push::run_locked() {
    std::string result;
    try {
        log_("push", F().s("statement", a_.verified ? "(handed over)" : a_.statement.substr(a_.statement.rfind('/') + 1)));
        if (!a_.has_serial) {
            step_ = "serial";
            read_serial_file();
        }
        own_checks();
        may_run();
        result = device();
    } catch (const Stop& s) {
        log_.quiet(s.result == "refused" ? "refused" : "unreachable", F().s("step", s.step).s("reason", s.reason));
        result = s.result;
    } catch (const otapi5::OsError& e) {
        std::string reason = "an error on the Orin (" + e.kind + ")";
        if (activated_) {
            result = rollback_after_error();
            log_.quiet("error", F().s("step", step_).s("reason", reason).s("result", result));
        } else {
            result = "refused";
            log_.quiet("refused", F().s("step", step_).s("reason", reason));
        }
    }
    write_status(a_.state, image_id_, payload_, result);
    log_.quiet("status", F().o("image_id", image_id_).o("payload", payload_).s("result", result));
    return result;
}

// --- the command line --------------------------------------------------------------------------------------------------

struct Usage {
    std::string text;                                    // empty: print nothing
};

const char* const NO_PARSE = "the command line does not parse: see --help";

bool hex64(const std::string& s) {
    return s.size() == 64 && std::all_of(s.begin(), s.end(), [](char c) { return (c >= '0' && c <= '9') || (c >= 'a' && c <= 'f'); });
}

std::string login_home() {
    const char* h = std::getenv("HOME");
    if (h != nullptr && *h != '\0') return h;
    struct passwd* pw = ::getpwuid(::getuid());
    return pw != nullptr && pw->pw_dir != nullptr ? pw->pw_dir : "/";
}

// ota_lite.state_dir_problems
std::vector<std::string> state_dir_problems(const std::string& path, const std::string& repo) {
    if (otapi5::inside_repo(path, repo)) return {"the state directory is inside the repo"};
    std::string r = otapi5::resolve(path);
    if (r == "/var/lib" || r.compare(0, 9, "/var/lib/") == 0) return {"the state directory is under /var/lib: Phase 6 leaves nothing there"};
    struct stat st {};
    if (::stat(path.c_str(), &st) != 0 || !S_ISDIR(st.st_mode)) return {"the state directory does not exist or is not a directory"};
    return {};
}

Args parse_args(int argc, char** argv) {
    Args a;
    if (argc < 2) throw Usage{NO_PARSE};
    std::string cmd = argv[1];
    if (cmd == "--help" || cmd == "-h") {
        std::printf("usage: %s push ... | push-verified ... (see the header of sdv/cpp/otapi5/sdv_ota_pi5.cpp)\n", NAME);
        throw Usage{""};
    }
    if (cmd != "push" && cmd != "push-verified") throw Usage{NO_PARSE};
    a.verified = cmd == "push-verified";
    std::vector<std::string> seen;
    bool docker_given = false;
    for (int i = 2; i < argc; ++i) {
        std::string k = argv[i];
        if (k == "--help" || k == "-h") {
            std::printf("usage: %s %s ... (see the header of sdv/cpp/otapi5/sdv_ota_pi5.cpp)\n", NAME, cmd.c_str());
            throw Usage{""};
        }
        if (k == "--bench") {
            a.bench = true;
            continue;
        }
        if (k == "--after-reset" && !a.verified) {     // with --bench the options that have no value
            a.after_reset = true;
            continue;
        }
        if (i + 1 >= argc) throw Usage{NO_PARSE};
        std::string v = argv[++i];
        seen.push_back(k);                             // a repeated option: the last one holds, as argparse's
        if (k == "--statement" && !a.verified) a.statement = v;
        else if (k == "--payload") a.payload = v;
        else if (k == "--serial" && !a.verified) { a.serial = v; a.has_serial = true; }
        else if (k == "--serial-file") a.serial_file = v;
        else if (k == "--adb") a.adb = v;
        else if (k == "--state") a.state = v;
        else if (k == "--test-key") a.test_key = v;
        else if (k == "--test-key-pin") a.test_key_pin = v;
        else if (k == "--release-key") a.release_key = v;
        else if (k == "--release-key-pin") a.release_key_pin = v;
        else if (k == "--repo") a.repo = v;
        else if (k == "--adb-image") { a.adb_image = v; a.has_adb_image = true; }
        else if (k == "--time-state" && !a.verified) a.time_state = v;
        else if (k == "--armed") a.armed = v;
        else if (k == "--measurement") a.measurement = v;
        else if (k == "--kuksa") a.kuksa = v;
        else if (k == "--docker") { a.docker = {v}; docker_given = true; }
        else if (k == "--docker-word") {
            if (!docker_given) throw Usage{NO_PARSE};
            a.docker.push_back(v);
        }
        else if (k == "--parked") a.parked = v;
        else if (k == "--proc") a.proc = v;
        else if (k == "--ip") a.ip = v;
        else if (k == "--sys-net") a.sys_net = v;
        else if (k == "--home") a.home = v;
        else throw Usage{NO_PARSE};
    }
    auto has = [&](const char* k) { return std::find(seen.begin(), seen.end(), k) != seen.end(); };
    std::vector<const char*> need = {"--payload", "--adb", "--state", "--repo"};
    if (a.verified) {
        for (const char* k : {"--serial-file", "--armed", "--measurement", "--kuksa", "--docker", "--proc", "--ip", "--sys-net", "--home"})
            need.push_back(k);
    } else {
        need.push_back("--statement");
        if (has("--serial") == has("--serial-file")) throw Usage{NO_PARSE};
    }
    for (const char* k : need)
        if (!has(k)) throw Usage{NO_PARSE};
    if (has("--test-key") != has("--test-key-pin") || has("--release-key") != has("--release-key-pin") || a.test_key.empty() != !has("--test-key") ||
        a.release_key.empty() != !has("--release-key") || (a.test_key.empty() && a.release_key.empty()))
        throw Usage{NO_PARSE};
    if (a.has_serial && !serial_ok(a.serial)) throw Usage{"--serial is not an IPv4 HOST:PORT"};
    for (const std::string* p : {&a.adb, &a.ip, &a.docker[0]})
        if (p->empty() || (*p)[0] != '/') throw Usage{"--adb, --ip and --docker name absolute paths"};
    if (!a.verified && (a.statement.size() < 5 || a.statement.compare(a.statement.size() - 5, 5, ".json") != 0))
        throw Usage{"--statement names no <name>.json"};
    if (!a.test_key.empty() && !hex64(a.test_key_pin)) throw Usage{"--test-key-pin is not 64 lower-case hex"};
    if (!a.release_key.empty() && !hex64(a.release_key_pin)) throw Usage{"--release-key-pin is not 64 lower-case hex"};
    if (a.test_key_pin == a.release_key_pin) throw Usage{"--test-key-pin and --release-key-pin are one key"};
    if (a.has_adb_image && !(a.adb_image.size() == 71 && a.adb_image.compare(0, 7, "sha256:") == 0 && hex64(a.adb_image.substr(7))))
        throw Usage{"--adb-image is not sha256:<64 hex>"};
    if (a.parked != "speed" && a.parked != "standstill" && a.parked != "secured" && a.parked != "held")
        throw Usage{"--parked is speed, standstill, secured or held"};
    if (!sdv::kuksa::target_ok(a.kuksa)) throw Usage{"--kuksa is not HOST:PORT"};
    const std::string no_token = sdv::kuksa::token_problem(a.kuksa);
    if (!no_token.empty()) throw Usage{no_token};
    if (!a.verified) {
        std::vector<std::string> problems = state_dir_problems(a.state, a.repo);
        if (!problems.empty()) {
            std::string joined;
            for (std::size_t i = 0; i < problems.size(); ++i) joined += (i ? "; " : "") + problems[i];
            throw Usage{"--state: " + joined};
        }
    }
    if (a.home.empty()) a.home = login_home();
    a.test_key_pin = "sha256:" + a.test_key_pin;
    a.release_key_pin = "sha256:" + a.release_key_pin;
    return a;
}

}  // namespace

int main(int argc, char** argv) {
    if (argc == 2 && std::strcmp(argv[1], "--sources") == 0) {
        std::printf("%s\n", SDVCPP_SOURCES);
        return 0;
    }
    sdv::run::keep_child_ends();
    sdv::clock::init();
    otapi5::init_crypto();
    Args a;
    try {
        a = parse_args(argc, argv);
    } catch (const Usage& u) {
        if (!u.text.empty()) std::fprintf(stderr, "%s: usage: %s\n", NAME, u.text.c_str());
        return 2;
    }
    std::string data, sig;
    if (a.verified) {
        std::string refused;
        if (!otapi5::read_handover(0, data, sig, refused)) {
            std::fprintf(stderr, "%s: handover: %s\n", NAME, refused.c_str());
            return 2;
        }
    }
    int lock_fd = -1;
    Stop why;
    LockGot got = take_lock(a.state, lock_fd, why);
    if (got != LockGot::Taken) {
        if (a.verified && got == LockGot::Held) return 3;
        Log(a.state).quiet("refused", F().s("step", why.step).s("reason", why.reason));
        if (a.verified) return 3;
        std::printf("%s: refused\n", NAME);
        return 1;
    }
    if (::unlink((a.state + "/" + STATUS_FILE).c_str()) != 0 && errno != ENOENT) {
        std::string kind = otapi5::errno_kind(errno);
        if (a.verified) {                                // the earlier status stands: never exit 1, which says "read it"
            Log(a.state).quiet("refused", F().s("step", "lock").s("reason", "the earlier " + STATUS_FILE + " cannot be removed (" +
                                                                            kind + ")"));
            return 3;
        }
        // the push by hand: the Python's OSError, as its main reports it; nothing is pushed
        std::fprintf(stderr, "%s: the status could not be written (%s): no result is recorded\n", NAME, kind.c_str());
        return 1;
    }
    std::string result;
    try {
        Push p(a, data, sig);
        result = p.run_locked();
    } catch (const otapi5::OsError& e) {
        std::fprintf(stderr, "%s: the status could not be written (%s): no result is recorded\n", NAME, e.kind.c_str());
        return 1;
    }
    std::printf("%s: %s\n", NAME, result.c_str());
    return result == "applied" ? 0 : 1;
}
