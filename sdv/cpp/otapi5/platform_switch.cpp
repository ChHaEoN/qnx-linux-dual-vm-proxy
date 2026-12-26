// platform_switch.cpp -- sdv-platform-switch: the Orin's own programs changed as one signed set, and changed back (sdv/ota/PLATFORM.md).
//
//     sdv-platform-switch apply   --config FILE --set DIR
//     sdv-platform-switch adopt   --config FILE --set DIR      the first set: nothing is stopped or started
//     sdv-platform-switch recover --config FILE                what a cut left; safe to run at any time
//     sdv-platform-switch status  --config FILE
//
// Exit: 0 done, 1 refused with nothing stopped, 2 a command line or a configuration that is none, 3 the version before runs again,
// 4 no version runs or the state cannot be told: `recover` tries again. The commands that stop, start and check the programs come from the
// configuration, a file that nothing here writes: without it the program does nothing.
#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>

#include <algorithm>
#include <cctype>
#include <cerrno>
#include <chrono>
#include <condition_variable>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <ctime>
#include <filesystem>
#include <iostream>
#include <map>
#include <mutex>
#include <optional>
#include <set>
#include <string>
#include <thread>
#include <vector>

#include "otapi5.hpp"
#include "sdvcpp/clock.hpp"
#include "sdvcpp/fs.hpp"
#include "sdvcpp/json.hpp"
#include "sdvcpp/run.hpp"
#include "sdvcpp/sha256.hpp"

namespace {

namespace json = sdv::json;
namespace stdfs = std::filesystem;
using json::Value;

const std::string LIST = "platform.lst";
const std::string LIST_HEAD = "sdv-platform-set/1";
const std::string STATEMENT = "statement.json", SIGNATURE = "statement.sig";
const std::string APP = "platform", ROLE = "orin";
const std::string JOURNAL = "journal.json", ACCEPTED = "accepted.json", LOG = "platform.jsonl", LOCK = "platform.lock";
const std::string REQUEST = "drive-request.json", REQUEST_TMP = ".drive-request.json.platform-tmp";    // ota_update.DRIVE_REQUEST_FILE
const std::string UPDATER_LOCK = "reconcile.lock", UPDATER_JOURNAL = "journal.json";                    // ota_lite.RECONCILE_LOCK, JOURNAL_FILE
const std::string STAND_IN = "stand-in";                   // ota_update.STAND_IN
constexpr int READS_MAJOR = 1, READS_MINOR = 3, READS_PATCH = 1;   // ota_lite.OTA_LITE_VERSION: what compat.ota_lite_min is held to
constexpr std::size_t LIST_MAX = 1u << 20, FILE_MAX = 256u << 20, FILES_MAX = 4096, IMAGES_MAX = 32;
constexpr std::size_t SMALL_MAX = 512, STATE_MAX = 4096, CONFIG_MAX = 65536;
constexpr double WORD_MAX_AGE_S = 1.5;                     // ota_update.WORD_MAX_AGE_S
constexpr double VEHICLE_WAIT_S = 10.0;                    // ota_update.VEHICLE_WAIT_S
constexpr int REQUEST_EVERY_S = 2;                         // ota_update.DRIVE_REQUEST_EVERY_S
constexpr int BACK_TRIES = 3;                              // design: how often the version before is started before this gives up

struct Refused {
    std::string step, why;
};
struct Usage {
    std::string why;
};

// --- small files -------------------------------------------------------------------------------------------------------

std::string sys_text(int e) { return otapi5::strerror_text(e); }

void sync_dir(const std::string& dir) {
    const int fd = ::open(dir.c_str(), O_RDONLY | O_DIRECTORY | O_CLOEXEC);
    if (fd < 0) return;
    ::fsync(fd);
    ::close(fd);
}

// written beside the file, synced and renamed onto it: after a cut it is the old one or the new one
void write_whole(const std::string& dir, const std::string& name, const std::string& data, const std::string& tmp_name = "") {
    const std::string tmp = dir + "/" + (tmp_name.empty() ? "." + name + ".tmp" : tmp_name);
    ::unlink(tmp.c_str());
    const int fd = ::open(tmp.c_str(), O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC, 0644);
    if (fd < 0) throw Refused{"state", name + " cannot be written (" + sys_text(errno) + ")"};
    const bool whole = ::write(fd, data.data(), data.size()) == static_cast<ssize_t>(data.size()) && ::fsync(fd) == 0;
    const int e = errno;
    if (::close(fd) != 0 || !whole || ::rename(tmp.c_str(), (dir + "/" + name).c_str()) != 0) {
        ::unlink(tmp.c_str());
        throw Refused{"state", name + " cannot be written (" + sys_text(whole ? errno : e) + ")"};
    }
    sync_dir(dir);
}

std::string read_file(const std::string& path, std::size_t max, const std::string& step, const std::string& what) {
    std::string out;
    const auto e = sdv::fs::read_regular(path, max, out);
    if (e != sdv::fs::ReadError::None) throw Refused{step, what + " cannot be read (" + sdv::fs::read_error_name(e) + ")"};
    return out;
}

bool there(const std::string& path) {
    struct stat st {};
    return ::lstat(path.c_str(), &st) == 0;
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

// --- the configuration -------------------------------------------------------------------------------------------------

struct Config {
    std::string root, key_pub, key_pin, kind, l4t_file, time_state, vehicle_file, request_dir, armed, measurement, updater_state, vss_generation;
    bool bench = false;
    std::vector<std::string> docker, start, stop, check;
    int start_s = 0, stop_s = 0, check_s = 0, check_within_s = 0, check_rounds = 0, check_every_s = 0;
};

bool relative_ok(const std::string& p) {                   // a listed path: plain names, no `.` or `..`, not absolute
    if (p.empty() || p.size() > 240 || p.front() == '/' || p.back() == '/') return false;
    std::size_t at = 0;
    while (at <= p.size()) {
        const std::size_t end = std::min(p.find('/', at), p.size());
        const std::string part = p.substr(at, end - at);
        if (part.empty() || part == "." || part == "..") return false;
        for (char c : part)
            if (!(std::isalnum(static_cast<unsigned char>(c)) || std::strchr("._+-@", c) != nullptr)) return false;
        at = end + 1;
    }
    return true;
}

Config read_config(const std::string& path) {
    struct stat st {};
    if (::lstat(path.c_str(), &st) != 0) throw Usage{"the configuration cannot be read (" + sys_text(errno) + "): this program is not set up"};
    if (!S_ISREG(st.st_mode) || (st.st_mode & 022) != 0 || (st.st_uid != 0 && st.st_uid != ::geteuid()))
        throw Usage{"the configuration must be a regular file of root or of this account that nobody else can write"};
    std::string text, err;
    Value v;
    if (sdv::fs::read_regular(path, CONFIG_MAX, text) != sdv::fs::ReadError::None || !json::parse(text, v, err) || !v.is_object())
        throw Usage{"the configuration is not a JSON object"};
    std::set<std::string> left;
    for (const auto& kv : v.o) left.insert(kv.first);
    const auto take = [&](const char* k) {
        const Value* x = v.get(k);
        if (x == nullptr) throw Usage{std::string("the configuration names no ") + k};
        left.erase(k);
        return x;
    };
    const auto text_of = [&](const char* k) {
        const Value* x = take(k);
        if (!x->is_string() || x->s.empty()) throw Usage{std::string(k) + " is not a text"};
        return x->s;
    };
    const auto path_of = [&](const char* k) {
        const std::string s = text_of(k);
        if (s.front() != '/') throw Usage{std::string(k) + " is not an absolute path"};
        return s;
    };
    const auto number = [&](const char* k, int lo, int hi) {
        const Value* x = take(k);
        if (!x->is_int() || x->i < lo || x->i > hi)
            throw Usage{std::string(k) + " is not a whole number from " + std::to_string(lo) + " to " + std::to_string(hi)};
        return static_cast<int>(x->i);
    };
    const auto words = [&](const char* k) {
        const Value* x = take(k);
        std::vector<std::string> out;
        if (x->is_array())
            for (const auto& w : x->a) out.push_back(w.is_string() ? w.s : "");
        if (out.empty() || std::count(out.begin(), out.end(), "") != 0 || (out[0].front() != '/' && out[0].rfind("{set}/", 0) != 0))
            throw Usage{std::string(k) + " is not a command: a list of texts that begins with an absolute path or {set}/"};
        return out;
    };
    Config c;
    c.root = path_of("root");
    c.kind = text_of("kind");
    c.key_pub = path_of("key_pub");
    c.key_pin = text_of("key_pin");
    c.l4t_file = path_of("l4t_file");
    c.time_state = path_of("time_state");
    c.vehicle_file = path_of("vehicle_file");
    c.request_dir = path_of("request_dir");
    c.armed = path_of("armed_marker");
    c.measurement = path_of("measurement_marker");
    c.updater_state = path_of("updater_state");
    c.vss_generation = text_of("vss_generation");
    c.docker = words("docker");
    c.start = words("start");
    c.stop = words("stop");
    c.check = words("check");
    c.start_s = number("start_timeout_s", 1, 3600);
    c.stop_s = number("stop_timeout_s", 1, 3600);
    c.check_s = number("check_timeout_s", 1, 600);
    c.check_rounds = number("check_rounds", 1, 100);
    c.check_every_s = number("check_every_s", 1, 60);
    c.check_within_s = number("check_within_s", 1, 3600);
    if (const Value* b = v.get("bench")) {
        if (!b->is_bool()) throw Usage{"bench is not true or false"};
        c.bench = b->b;
        left.erase("bench");
    }
    if (!left.empty()) throw Usage{"the configuration has an unknown member: " + *left.begin()};
    if (c.kind != "release" && c.kind != "test") throw Usage{"kind is neither release nor test"};
    if (c.kind == "release" && c.bench)
        throw Usage{"bench beside a release key, and a stand-in's word is for a bench with test statements only"};
    if (c.kind == "test" && !c.bench) throw Usage{"test statements count on a bench only, and the configuration does not say bench"};
    if (!otapi5::image_id_ok(v.get("key_pin"))) throw Usage{"key_pin is no pin: sha256: and 64 hex digits"};
    if (!relative_ok(c.vss_generation)) throw Usage{"vss_generation is not a path inside a set"};
    return c;
}

// --- the set -----------------------------------------------------------------------------------------------------------

struct Listed {
    std::string sha, path;
    bool program = false;
};
struct Set {
    std::string digest;                                    // sha256: and the hex of the list's bytes
    std::vector<std::string> images;
    std::vector<Listed> files;
};

bool hex64(const std::string& s) {
    return s.size() == 64 && std::all_of(s.begin(), s.end(), [](char c) { return (c >= '0' && c <= '9') || (c >= 'a' && c <= 'f'); });
}

// sdv-platform-set/1, then `image sha256:<64 hex>` lines, then `file <64 hex> 644|755 <path>` lines, each kind sorted and no line twice
Set parse_list(const std::string& data) {
    const auto bad = [](std::size_t n) { return Refused{"set", LIST + " line " + std::to_string(n) + " is not of the format"}; };
    Set s;
    s.digest = "sha256:" + sdv::sha256_hex(data);
    std::size_t at = 0, n = 0;
    std::string last_image, last_path;
    while (at < data.size()) {
        const std::size_t end = data.find('\n', at);
        ++n;
        if (end == std::string::npos) throw bad(n);
        const std::string line = data.substr(at, end - at);
        at = end + 1;
        if (n == 1) {
            if (line != LIST_HEAD) throw bad(n);
        } else if (line.rfind("image sha256:", 0) == 0) {
            const std::string id = line.substr(6);
            if (!hex64(id.substr(7)) || !s.files.empty() || id <= last_image || s.images.size() >= IMAGES_MAX) throw bad(n);
            s.images.push_back(last_image = id);
        } else if (line.rfind("file ", 0) == 0 && line.size() > 74) {
            Listed f;
            f.sha = line.substr(5, 64);
            const std::string mode = line.substr(69, 5);
            f.path = line.substr(74);
            f.program = mode == " 755 ";
            if (!hex64(f.sha) || (mode != " 644 " && !f.program) || !relative_ok(f.path) || f.path <= last_path ||
                f.path == LIST || f.path == STATEMENT || f.path == SIGNATURE || s.files.size() >= FILES_MAX)
                throw bad(n);
            last_path = f.path;
            s.files.push_back(f);
        } else {
            throw bad(n);
        }
    }
    if (s.files.empty()) throw Refused{"set", LIST + " names no file"};
    return s;
}

Set read_set(const std::string& dir, bool files) {
    const Set s = parse_list(read_file(dir + "/" + LIST, LIST_MAX, "set", LIST));
    for (const Listed& f : s.files) {
        if (!files) break;
        if (sdv::sha256_hex(read_file(dir + "/" + f.path, FILE_MAX, "set", f.path)) != f.sha) throw Refused{"set", f.path + " is not the listed file"};
    }
    return s;
}

// --- one act -----------------------------------------------------------------------------------------------------------

struct Statement {
    std::string data, sig, sha;
    std::string kind, image_id, version;
    std::int64_t sequence = 0;
};

// drive-request.json, written now and every two seconds until it ends: ota_update.Renewed's part for this program
class Request {
public:
    explicit Request(const std::string& dir) : dir_(dir) {
        write();
        thread_ = std::thread([this] {
            std::unique_lock<std::mutex> l(m_);
            while (!cv_.wait_for(l, std::chrono::seconds(REQUEST_EVERY_S), [this] { return end_; })) {
                try {
                    write();
                } catch (const Refused&) {                 // the vehicle lets a request go that is not renewed, and takes its word back
                }
            }
        });
    }
    Request(const Request&) = delete;
    Request& operator=(const Request&) = delete;
    ~Request() {
        {
            std::lock_guard<std::mutex> l(m_);
            end_ = true;
        }
        cv_.notify_all();
        thread_.join();
        ::unlink((dir_ + "/" + REQUEST).c_str());
    }

private:
    void write() const {
        Value v = Value::object();
        v.set("prevent_driving", Value::boolean(true));
        v.set("time", Value::integer(static_cast<std::int64_t>(std::time(nullptr))));
        write_whole(dir_, REQUEST, json::dump(v, true), REQUEST_TMP);
    }
    std::string dir_;
    std::mutex m_;
    std::condition_variable cv_;
    bool end_ = false;
    std::thread thread_;
};

class Switch {
public:
    explicit Switch(Config c) : c_(std::move(c)), state_(c_.root + "/state") {}

    int apply(const std::string& dir) {
        take_lock();
        if (there(state_ + "/" + JOURNAL)) throw Refused{"journal", "a switch was cut and not repaired: run recover first"};
        const std::string from = current();
        if (from.empty()) throw Refused{"current", "no version is here to go back to: the first set is adopted"};
        const std::string to = from == "a" ? "b" : "a";
        const Statement st = checked_statement(dir);
        lay(dir, to, st);
        const Set next = read_set(slot(to), true), before = read_set(slot(from), true);
        if (next.digest == before.digest) throw Refused{"set", "this set is the one that runs"};
        images(next, "the new version's");
        images(before, "the version's before: there would be no way back");
        gate_markers();
        const std::int64_t asked = sdv::clock::mono_ns();
        std::optional<Request> request;
        request.emplace(c_.request_dir);
        wait_held(asked);
        sdv::fs::Lock updater;
        updater_idle(updater);
        journal("stopping", from, to, st);
        try {
            held(asked);                                   // the last look: from here to the stop nothing waits
        } catch (const Refused&) {
            drop_journal();
            throw;
        }
        log("stop", from, st);
        std::string running = from;                        // what has to be stopped on the way back
        std::string why;
        try {                                              // from here every failure ends in the version before
            if (!command(c_.stop, from, c_.stop_s)) throw Refused{"stop", "the version before did not stop"};
            updater.release();                             // the updater is of the set: the next one takes its lock itself
            gate_markers();
            held(asked);                                   // a new version starts in a held car only, the version before in any
            journal("starting", from, to, st);
            running = to;
            log("start", to, st);
            if (!command(c_.start, to, c_.start_s)) throw Refused{"start", "the new version did not start"};
            if (!works(to)) throw Refused{"check", "the new version failed its check"};
            accept(st);
            make_current(to);
        } catch (const Refused& r) {
            why = r.why;
        } catch (const std::exception&) {
            why = "an error of the switch itself";
        }
        if (!why.empty()) {
            updater.release();
            return back(running, from, st, why);
        }
        drop_journal();
        log("applied", to, st);
        return 0;
    }

    int adopt(const std::string& dir) {
        take_lock();
        if (!current().empty()) throw Refused{"current", "a version is here already: a set is applied, not adopted"};
        const Statement st = checked_statement(dir);
        lay(dir, "a", st);
        images(read_set(slot("a"), true), "the set's");
        gate_markers();
        const std::int64_t asked = sdv::clock::mono_ns();
        Request request(c_.request_dir);
        wait_held(asked);
        accept(st);
        make_current("a");
        log("adopted", "a", st);
        return 0;
    }

    int recover() {
        take_lock();
        const std::string path = state_ + "/" + JOURNAL;
        if (!there(path)) {
            say("nothing to repair");
            return 0;
        }
        std::string text, err;
        Value v;
        const auto is_slot = [](const Value* x) { return x != nullptr && x->is_string() && (x->s == "a" || x->s == "b"); };
        if (sdv::fs::read_regular(path, STATE_MAX, text) != sdv::fs::ReadError::None || !json::parse(text, v, err) || !is_slot(v.get("from")) ||
            !is_slot(v.get("to")) || v.get("boot") == nullptr || v.get("phase") == nullptr || !v.get("boot")->is_string() || !v.get("phase")->is_string()) {
            say("the journal cannot be read: a person has to look");
            return 4;
        }
        Statement st;
        if (const Value* s = v.get("statement")) st.sha = s->s;
        if (const Value* s = v.get("sequence")) st.sequence = s->i;
        const std::string from = v.get("from")->s, to = v.get("to")->s, now = current();
        if (now == to) {                                   // cut after the confirmation: the new version is the one that runs
            drop_journal();
            log("confirmed", to, st);
            return 0;
        }
        if (now != from) {
            say("neither version of the journal is the current one: a person has to look");
            return 4;
        }
        if (v.get("boot")->s != boot_id()) {               // the board started since: its start took the version before
            drop_journal();
            log("rolled-back", from, st, "the board started again in the middle of the switch");
            return 0;
        }
        const int rc = back(v.get("phase")->s == "stopping" ? from : to, from, st, "the switch was cut");
        return rc == 3 ? 0 : rc;
    }

    int status() {
        const std::string now = current();
        std::cout << "current " << (now.empty() ? "none" : now + " " + read_set(slot(now), false).digest) << "\n"
                  << "switch " << (there(state_ + "/" + JOURNAL) ? "open" : "none") << std::endl;
        return 0;
    }

private:
    std::string slot(const std::string& s) const { return c_.root + "/" + s; }

    static void say(const std::string& s) { std::cerr << "sdv-platform-switch: " << s << std::endl; }

    void log(const std::string& event, const std::string& where, const Statement& st, const std::string& why = "") {
        Value v = Value::object();
        v.set("event", Value::string(event));
        v.set("slot", Value::string(where));
        v.set("sequence", Value::integer(st.sequence));
        v.set("statement", Value::string(st.sha));
        v.set("time", Value::integer(sdv::clock::wall_ns() / 1000000000));
        if (!why.empty()) v.set("reason", Value::string(why));
        std::string err;
        sdv::fs::append_jsonl(state_ + "/" + LOG, v, err);  // a log that cannot be written stops no way back
        say(event + (why.empty() ? "" : ": " + why));
    }

    void take_lock() {
        struct stat st {};
        if (::stat(c_.root.c_str(), &st) != 0 || !S_ISDIR(st.st_mode) || (st.st_mode & 022) != 0 || st.st_uid != ::geteuid())
            throw Refused{"root", "the root of the versions must be a directory of this account that nobody else can write"};
        if (::mkdir(state_.c_str(), 0700) != 0 && errno != EEXIST) throw Refused{"root", "the state directory cannot be made (" + sys_text(errno) + ")"};
        if (lock_.take(state_ + "/" + LOCK) != sdv::fs::Lock::Got::Taken) throw Refused{"lock", "another switch is at work, or its lock cannot be taken"};
    }

    // the link `current`: "a", "b", or empty when there is none
    std::string current() const {
        char buf[8];
        const ssize_t n = ::readlink((c_.root + "/current").c_str(), buf, sizeof buf);
        if (n < 0 && errno == ENOENT) return "";
        const std::string s = n > 0 ? std::string(buf, static_cast<std::size_t>(n)) : "";
        if (s != "a" && s != "b") throw Refused{"current", "the link `current` names no slot"};
        return s;
    }

    // the confirmation: one rename
    void make_current(const std::string& s) {
        const std::string tmp = c_.root + "/.current.tmp";
        ::unlink(tmp.c_str());
        if (::symlink(s.c_str(), tmp.c_str()) != 0 || ::rename(tmp.c_str(), (c_.root + "/current").c_str()) != 0)
            throw Refused{"current", "the link `current` cannot be written (" + sys_text(errno) + ")"};
        sync_dir(c_.root);
    }

    Statement checked_statement(const std::string& dir) {
        Statement st;
        st.data = read_file(dir + "/" + STATEMENT, otapi5::STATEMENT_MAX, "statement", STATEMENT);
        st.sig = read_file(dir + "/" + SIGNATURE, otapi5::SIG_BYTES, "statement", SIGNATURE);
        st.sha = sdv::sha256_hex(st.data);
        gate_clock();
        Value v;
        std::string why;
        if (!otapi5::verify(st.data, st.sig, c_.key_pub, c_.key_pin, sdv::clock::wall_ns(), v, why)) throw Refused{"statement", why};
        const Value* test = v.get("test");
        st.kind = test != nullptr && test->is_bool() && test->b ? "test" : "release";
        if (st.kind != c_.kind) throw Refused{"statement", "a " + st.kind + " statement, and the configuration's key is for a " + c_.kind};
        st.image_id = v.get("image_id")->s;
        st.version = v.get("version")->s;
        st.sequence = v.get("sequence")->i;
        if (v.get("app")->s != APP) throw Refused{"statement", "the statement is not for the platform"};
        if (v.get("host_role")->s != ROLE) throw Refused{"statement", "the statement is for another host"};
        if (!v.get("companions")->a.empty()) throw Refused{"statement", "a platform statement carries no payload for another board"};
        order(st);
        const Value* compat = v.get("compat");
        int a = 0, b = 0, p = 0;
        if (std::sscanf(compat->get("ota_lite_min")->s.c_str(), "%d.%d.%d", &a, &b, &p) != 3 ||
            std::vector<int>{a, b, p} > std::vector<int>{READS_MAJOR, READS_MINOR, READS_PATCH})
            throw Refused{"compat", "the statement asks for a later updater"};
        if (compat->get("l4t") == nullptr || compat->get("l4t")->s != l4t()) throw Refused{"compat", "the statement is for another L4T release"};
        const std::string list = read_file(dir + "/" + LIST, LIST_MAX, "set", LIST);
        const Set s = parse_list(list);
        if (s.digest != st.image_id) throw Refused{"set", LIST + " is not the one the statement names"};
        const auto g = std::find_if(s.files.begin(), s.files.end(), [&](const Listed& f) { return f.path == c_.vss_generation; });
        if (g == s.files.end() || "sha256:" + g->sha != compat->get("vss_generation_digest")->s)
            throw Refused{"compat", "the set's signal generation is not the statement's"};
        return st;
    }

    std::string l4t() const {
        std::string text = read_file(c_.l4t_file, 4096, "compat", "the L4T release file");
        int release = 0, major = 0, minor = 0;
        if (std::sscanf(text.c_str(), "# R%d (release), REVISION: %d.%d", &release, &major, &minor) != 3)
            throw Refused{"compat", "the L4T release file is not of its form"};
        return "R" + std::to_string(release) + "." + std::to_string(major) + "." + std::to_string(minor);
    }

    // the highest sequence that was confirmed, one of each kind: a lower one is refused, and the same one for another statement
    void order(const Statement& st) const {
        const Value v = accepted();
        const Value* k = v.get(st.kind);
        if (k == nullptr) return;
        const Value *n = k->get("sequence"), *sha = k->get("statement");
        if (n == nullptr || !n->is_int() || sha == nullptr || !sha->is_string()) throw Refused{"anti-rollback", ACCEPTED + " is not of its form"};
        if (st.sequence < n->i || (st.sequence == n->i && st.sha != sha->s))
            throw Refused{"anti-rollback", "the statement's sequence is not above the one that was accepted"};
    }

    Value accepted() const {
        const std::string path = state_ + "/" + ACCEPTED;
        if (!there(path)) return Value::object();
        std::string text, err;
        Value v;
        if (sdv::fs::read_regular(path, STATE_MAX, text) != sdv::fs::ReadError::None || !json::parse(text, v, err) || !v.is_object())
            throw Refused{"anti-rollback", ACCEPTED + " cannot be read"};
        return v;
    }

    // before the confirmation: a cut between the two leaves the version before and a statement that may be applied again
    void accept(const Statement& st) {
        Value old = accepted(), v = Value::object(), one = Value::object();
        one.set("sequence", Value::integer(st.sequence));
        one.set("statement", Value::string(st.sha));
        for (const auto& kv : old.o)
            if (kv.first != st.kind) v.set(kv.first, kv.second);
        v.set(st.kind, one);
        write_whole(state_, ACCEPTED, json::dump(v, true));
    }

    // the set copied into the slot that is not current, each file held to the list as it is copied
    void lay(const std::string& dir, const std::string& to, const Statement& st) {
        const std::string root = slot(to), list = read_file(dir + "/" + LIST, LIST_MAX, "set", LIST);
        const Set s = parse_list(list);
        if (s.digest != st.image_id) throw Refused{"set", LIST + " changed"};
        std::error_code ec;
        stdfs::remove_all(root, ec);
        if (ec) throw Refused{"set", "the free slot cannot be emptied (" + ec.message() + ")"};
        const auto put = [&](const std::string& path, const std::string& data, mode_t mode) {
            stdfs::create_directories(stdfs::path(root + "/" + path).parent_path(), ec);
            const int fd = ec ? -1 : ::open((root + "/" + path).c_str(), O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC, mode);
            bool ok = fd >= 0 && ::fchmod(fd, mode) == 0;
            for (std::size_t at = 0; ok && at < data.size();) {
                const ssize_t w = ::write(fd, data.data() + at, data.size() - at);
                if (w < 0 && errno == EINTR) continue;
                ok = w > 0;
                at += ok ? static_cast<std::size_t>(w) : 0;
            }
            ok = ok && ::fsync(fd) == 0;
            if (fd >= 0) ::close(fd);
            if (!ok) throw Refused{"set", path + " cannot be copied into the slot"};
        };
        for (const Listed& f : s.files) {
            const std::string data = read_file(dir + "/" + f.path, FILE_MAX, "set", f.path);
            if (sdv::sha256_hex(data) != f.sha) throw Refused{"set", f.path + " is not the listed file"};
            put(f.path, data, f.program ? 0755 : 0644);
        }
        put(LIST, list, 0644);
        put(STATEMENT, st.data, 0644);
        put(SIGNATURE, st.sig, 0644);
        const int fd = ::open(root.c_str(), O_RDONLY | O_DIRECTORY | O_CLOEXEC);
        const bool ok = fd >= 0 && ::syncfs(fd) == 0;
        if (fd >= 0) ::close(fd);
        if (!ok) throw Refused{"set", "the slot cannot be synced"};
    }

    void images(const Set& s, const std::string& whose) {
        for (const std::string& id : s.images) {
            sdv::run::Options o;
            o.argv = c_.docker;
            for (const char* w : {"image", "inspect", "--format", "{{.Id}}"}) o.argv.push_back(w);
            o.argv.push_back(id);
            const auto r = sdv::run::run(o);
            if (r.how != sdv::run::Result::How::Exited || r.code != 0 || r.out != id + "\n")
                throw Refused{"images", "an image is not in the store (" + whose + ")"};
        }
    }

    // --- the car ---

    void gate_clock() const {
        std::string word;
        if (sdv::fs::read_regular(c_.time_state, 64, word) != sdv::fs::ReadError::None) throw Refused{"may-run", "the clock is not checked: its state cannot be read"};
        while (!word.empty() && std::isspace(static_cast<unsigned char>(word.back()))) word.pop_back();
        if (word != "network") throw Refused{"may-run", "the clock is not checked: its state is not network"};
    }

    void gate_markers() const {
        struct stat st {};
        if (::stat(c_.armed.c_str(), &st) != 0) throw Refused{"may-run", "the ota-armed marker is not set"};
        if (there(c_.measurement)) throw Refused{"may-run", "a measurement session is marked"};
    }

    // ota_update.vehicle_problem for both words at once, and of a time after this program's own request
    void held(std::int64_t asked) const {
        const auto no = [](const std::string& why) { return Refused{"may-run", why}; };
        std::string text, err;
        Value v;
        if (sdv::fs::read_regular(c_.vehicle_file, SMALL_MAX, text) != sdv::fs::ReadError::None || !json::parse(text, v, err) || !v.is_object())
            throw no("the vehicle's state cannot be read");
        const Value* source = v.get("source");
        if (source == nullptr || !source->is_string() || source->s.empty() || source->s.size() > 32) throw no("the vehicle's state names no source");
        if (source->s == STAND_IN && !c_.bench) throw no("the vehicle's state is a stand-in's, and the configuration names no bench");
        const auto time_of = [&](const char* k) {
            const Value* x = v.get(k);
            return x != nullptr && x->is_int() ? static_cast<double>(x->i) : x != nullptr && x->is_float() ? x->f : -1.0;
        };
        const double wall = static_cast<double>(sdv::clock::wall_ns()) / 1e9, mono = static_cast<double>(sdv::clock::mono_ns()) / 1e9;
        const double old = wall - time_of("time"), mold = mono - time_of("mono");
        const std::string boot = boot_id();
        const Value* b = v.get("boot");
        if (time_of("time") < 0 || !(old >= 0 && old <= WORD_MAX_AGE_S) || time_of("mono") < 0 || !(mold >= 0 && mold <= WORD_MAX_AGE_S) || boot.empty() ||
            b == nullptr || !b->is_string() || b->s != boot || time_of("mono") < static_cast<double>(asked) / 1e9)
            throw no("the vehicle's word is old, from the future or from an earlier start");
        for (const char* k : {"parked", "drive_inhibited"}) {
            const Value* x = v.get(k);
            if (x == nullptr || !x->is_bool() || !x->b)
                throw no(std::string("the vehicle does not say that it ") + (std::strcmp(k, "parked") == 0 ? "is parked" : "cannot be driven"));
        }
    }

    void wait_held(std::int64_t asked) const {
        const std::int64_t end = asked + static_cast<std::int64_t>(VEHICLE_WAIT_S * 1e9);
        for (;;) {
            try {
                held(asked);
                return;
            } catch (const Refused&) {
                if (sdv::clock::mono_ns() >= end) throw;
            }
            sdv::clock::sleep_ns(100000000);
        }
    }

    void updater_idle(sdv::fs::Lock& l) const {
        if (l.take(c_.updater_state + "/" + UPDATER_LOCK) != sdv::fs::Lock::Got::Taken) throw Refused{"updater", "the updater is at work on an application"};
        const std::string path = c_.updater_state + "/" + UPDATER_JOURNAL;
        if (!there(path)) return;
        std::string text, err;                             // ota-lite keeps the file: `settled` with nothing due is an updater at rest
        Value j;
        const Value* state = nullptr;
        if (sdv::fs::read_regular(path, CONFIG_MAX, text) == sdv::fs::ReadError::None && json::parse(text, j, err)) state = j.get("state");
        if (state == nullptr || !state->is_string()) throw Refused{"updater", "the updater's journal cannot be read"};
        if (state->s != "settled" || j.get("status_pending") != nullptr || j.get("waiting") != nullptr)
            throw Refused{"updater", "the updater has a switch of an application open"};
    }

    // --- the programs ---

    bool command(const std::vector<std::string>& words, const std::string& of, int within_s) const {
        sdv::run::Options o;
        for (std::string w : words) {
            for (std::size_t at = w.find("{set}"); at != std::string::npos; at = w.find("{set}", at + slot(of).size())) w.replace(at, 5, slot(of));
            o.argv.push_back(w);
        }
        for (const char* k : {"HOME", "USER", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS"})
            if (const char* v = std::getenv(k)) o.env.push_back(std::string(k) + "=" + v);
        o.env.push_back("PYTHONDONTWRITEBYTECODE=1");
        o.timeout_s = within_s;
        o.max_output = 65536;
        const auto r = sdv::run::run(o);
        return r.how == sdv::run::Result::How::Exited && r.code == 0;
    }

    // `check_rounds` checks that pass one after the other, within `check_within_s`: one that fails begins the count again
    bool works(const std::string& of) const {
        const std::int64_t end = sdv::clock::mono_ns() + static_cast<std::int64_t>(c_.check_within_s) * 1000000000;
        for (int good = 0;;) {
            good = command(c_.check, of, c_.check_s) ? good + 1 : 0;
            if (sdv::clock::mono_ns() > end) return false;
            if (good >= c_.check_rounds) return true;
            sdv::clock::sleep_ns(static_cast<std::int64_t>(c_.check_every_s) * 1000000000);
        }
    }

    // A stop on the way back: what a killed switch had begun may still be at work, and the programs refuse a second one beside it.
    // So a stop that fails is asked again, a second apart, for `stop_timeout_s`.
    void stop_again(const std::string& of) const {
        const std::int64_t end = sdv::clock::mono_ns() + static_cast<std::int64_t>(c_.stop_s) * 1000000000;
        while (!command(c_.stop, of, c_.stop_s) && sdv::clock::mono_ns() < end) sdv::clock::sleep_ns(1000000000);
    }

    // `running` is stopped by its own command, the version before is started: in any car, since it ran before
    int back(const std::string& running, const std::string& from, const Statement& st, const std::string& why) {
        log("back", from, st, why);
        for (int left = BACK_TRIES; left > 0; --left) {
            stop_again(running);
            if (command(c_.start, from, c_.start_s) && works(from)) {
                drop_journal();
                log("rolled-back", from, st, why);
                return 3;
            }
            if (left > 1 && running != from) command(c_.stop, from, c_.stop_s);    // after the last try it is left as it stands
        }
        log("failed", from, st, "the version before does not pass its check either");
        return 4;                                          // the journal stays: recover tries again
    }

    // --- the journal ---

    void journal(const std::string& phase, const std::string& from, const std::string& to, const Statement& st) {
        Value v = Value::object();
        v.set("version", Value::integer(1));
        v.set("phase", Value::string(phase));
        v.set("from", Value::string(from));
        v.set("to", Value::string(to));
        v.set("boot", Value::string(boot_id()));
        v.set("sequence", Value::integer(st.sequence));
        v.set("statement", Value::string(st.sha));
        write_whole(state_, JOURNAL, json::dump(v, true));
    }
    void drop_journal() {
        ::unlink((state_ + "/" + JOURNAL).c_str());
        sync_dir(state_);
    }

    Config c_;
    std::string state_;
    sdv::fs::Lock lock_;
};

}  // namespace

int main(int argc, char** argv) {
    if (argc == 2 && std::strcmp(argv[1], "--sources") == 0) {
        std::cout << SDVCPP_SOURCES << std::endl;
        return 0;
    }
    ::umask(022);                                          // a slot's directories, whatever the caller's mask is
    try {
        sdv::clock::init();
        sdv::run::keep_child_ends();
        otapi5::init_crypto();
        const std::string word = argc > 1 ? argv[1] : "";
        const bool takes_set = word == "apply" || word == "adopt";
        if (!takes_set && word != "recover" && word != "status") throw Usage{"apply, adopt, recover or status"};
        std::map<std::string, std::string> opt;
        for (int i = 2; i + 1 < argc; i += 2) opt[argv[i]] = argv[i + 1];
        if (argc % 2 != 0 || static_cast<int>(opt.size()) != (argc - 2) / 2 || opt.count("--config") != 1 || opt.count("--set") != (takes_set ? 1u : 0u) ||
            opt.size() != (takes_set ? 2u : 1u))
            throw Usage{takes_set ? "--config FILE and --set DIR" : "--config FILE"};
        Switch s(read_config(opt["--config"]));
        return word == "apply" ? s.apply(opt["--set"]) : word == "adopt" ? s.adopt(opt["--set"]) : word == "recover" ? s.recover() : s.status();
    } catch (const Usage& u) {
        std::cerr << "sdv-platform-switch: " << u.why << std::endl;
        return 2;
    } catch (const Refused& r) {
        std::cerr << "sdv-platform-switch: refused at " << r.step << ": " << r.why << std::endl;
        return 1;
    } catch (const otapi5::OsError& e) {
        std::cerr << "sdv-platform-switch: " << e.kind << std::endl;
        return 1;
    } catch (const std::exception&) {
        std::cerr << "sdv-platform-switch: an error of its own" << std::endl;
        return 1;
    }
}
