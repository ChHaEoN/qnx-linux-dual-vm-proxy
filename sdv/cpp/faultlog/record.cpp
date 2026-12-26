// record.cpp -- see record.hpp.
#include "record.hpp"

#include <dirent.h>
#include <fcntl.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#include <algorithm>
#include <cerrno>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <set>

namespace fault {
namespace {

constexpr const char* LOCK = "lock";
constexpr const char* HELD = "held";
constexpr const char* OWN = "faults";                        // OWN.jsonl and, before it, OWN.1.jsonl
constexpr const char* OTHER = "other-";                      // other-BOARD.jsonl, the same two
constexpr std::size_t HELD_MAX = 64;                         // design: causes counted at once
constexpr int LOCK_TRIES = 200;                              // design: of 10 ms

std::uint32_t crc32(const std::string& s) {
    std::uint32_t c = 0xffffffffu;
    for (const unsigned char b : s) {
        c ^= b;
        for (int i = 0; i < 8; ++i) c = (c >> 1) ^ (0xedb88320u & (0u - (c & 1u)));
    }
    return ~c;
}

std::string hex8(std::uint32_t v) {
    char out[9];
    std::snprintf(out, sizeof out, "%08lx", static_cast<unsigned long>(v));
    return out;
}

bool hex8_ok(const std::string& s) { return s.size() == 8 && s.find_first_not_of("0123456789abcdef") == std::string::npos; }

class Fd {
public:
    explicit Fd(int fd) : fd_(fd) {}
    ~Fd() {
        if (fd_ >= 0) ::close(fd_);
    }
    Fd(const Fd&) = delete;
    Fd& operator=(const Fd&) = delete;
    int get() const { return fd_; }

private:
    int fd_;
};

std::string because(const char* what) { return std::string(what) + ": " + std::strerror(errno); }

// A file that root makes in another's directory belongs to that one, so that the other programs of the board can go on with it.
void hand_to_owner(int dir, int fd) {
    struct stat d {}, f {};
    if (::geteuid() != 0 || ::fstat(dir, &d) != 0 || ::fstat(fd, &f) != 0 || f.st_uid == d.st_uid) return;
    if (::fchown(fd, d.st_uid, d.st_gid) != 0) return;       // its records are read all the same
}

int open_file(int dir, const std::string& name, int flags) {
    const int fd = ::openat(dir, name.c_str(), flags | O_CLOEXEC | O_NOFOLLOW | O_NONBLOCK, 0644);
    if (fd < 0) return -1;
    struct stat st {};
    if (::fstat(fd, &st) != 0 || !S_ISREG(st.st_mode)) {
        ::close(fd);
        errno = EINVAL;
        return -1;
    }
    if ((flags & O_CREAT) != 0) hand_to_owner(dir, fd);
    return fd;
}

// The whole file, a bound above what this program ever writes; empty when it is not there.
std::string content(int dir, const std::string& name) {
    const Fd f(open_file(dir, name, O_RDONLY));
    std::string out;
    if (f.get() < 0) return out;
    char buf[16384];
    while (out.size() < 2 * FILE_MAX) {
        const ssize_t n = ::read(f.get(), buf, sizeof buf);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) break;
        out.append(buf, static_cast<std::size_t>(n));
    }
    return out;
}

bool write_all(int fd, const std::string& s) {
    std::size_t at = 0;
    while (at < s.size()) {
        const ssize_t n = ::write(fd, s.data() + at, s.size() - at);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) return false;
        at += static_cast<std::size_t>(n);
    }
    return true;
}

void records_of(const std::string& text, std::vector<Record>& out, std::size_t& bad) {
    for (std::size_t at = 0; at < text.size();) {
        const std::size_t end = std::min(text.find('\n', at), text.size());
        if (end > at) {
            const auto r = parse(text.substr(at, end - at));
            if (r) out.push_back(*r);
            else ++bad;
        }
        at = end + 1;
    }
}

// Appended and on the disk when true. The line goes out in one write behind whatever is there: a loss of power can tear the last line
// and no other, and the next record begins a line of its own after a torn one.
bool append(int dir, const std::string& stem, const std::string& lines, std::string& why) {
    const std::string name = stem + ".jsonl", before = stem + ".1.jsonl";
    struct stat st {};
    bool made = ::fstatat(dir, name.c_str(), &st, AT_SYMLINK_NOFOLLOW) != 0;
    if (!made && static_cast<std::size_t>(st.st_size) + lines.size() > FILE_MAX) {
        if (::renameat(dir, name.c_str(), dir, before.c_str()) != 0) return why = because("rename"), false;
        made = true;
    }
    const Fd f(open_file(dir, name, O_RDWR | O_CREAT | O_APPEND));
    if (f.get() < 0 || ::fstat(f.get(), &st) != 0) return why = because("open"), false;
    char last = '\n';
    if (st.st_size > 0 && ::pread(f.get(), &last, 1, st.st_size - 1) != 1) return why = because("read"), false;
    if (!write_all(f.get(), (last == '\n' ? "" : "\n") + lines)) return why = because("write"), false;
    if (::fsync(f.get()) != 0) return why = because("sync"), false;
    if (made) ::fsync(dir);                                  // the new name; a file system that cannot do it for a directory loses nothing else
    return true;
}

bool lock(int dir, Fd& f) {
    if (f.get() < 0) return false;
    struct flock l {};
    l.l_type = F_WRLCK;
    l.l_whence = SEEK_SET;
    for (int i = 0; i < LOCK_TRIES; ++i) {
        if (::fcntl(f.get(), F_SETLK, &l) == 0) return true;
        if (errno != EACCES && errno != EAGAIN && errno != EINTR) return false;
        const timespec wait{0, 10000000};
        ::nanosleep(&wait, nullptr);
    }
    (void)dir;
    return false;
}

std::vector<Held> held_of(const std::string& text) {
    std::vector<Held> out;
    for (std::size_t at = 0; at < text.size() && out.size() < HELD_MAX;) {
        const std::size_t end = std::min(text.find('\n', at), text.size());
        char part[64], code[64], boot[16];
        long long times = 0, up = 0;
        if (std::sscanf(text.substr(at, end - at).c_str(), "%48s %48s %8s %lld %lld", part, code, boot, &times, &up) == 5 && word_ok(part) &&
            word_ok(code) && hex8_ok(boot) && times > 0 && times <= TIMES_MAX && up >= 0)
            out.push_back({part, code, boot, times, up});
        at = end + 1;
    }
    return out;
}

// Not synced: a loss of power costs the count since the last record, and never a record.
bool put_held(int dir, const std::vector<Held>& held) {
    std::string text;
    for (const Held& h : held)
        text += h.part + " " + h.code + " " + h.boot + " " + std::to_string(h.times) + " " + std::to_string(h.up_ms) + "\n";
    const std::string tmp = std::string(HELD) + ".new";
    {
        const Fd f(open_file(dir, tmp, O_WRONLY | O_CREAT | O_TRUNC));
        if (f.get() < 0 || !write_all(f.get(), text)) return false;
    }
    return ::renameat(dir, tmp.c_str(), dir, HELD) == 0;
}

// The value of "KEY": at the place in the line where the form has it; `at` moves behind it.
bool number(const std::string& s, std::size_t& at, const char* key, std::int64_t& out) {
    const std::string k = std::string("\"") + key + "\":";
    if (s.compare(at, k.size(), k) != 0) return false;
    at += k.size();
    const std::size_t from = at;
    while (at < s.size() && s[at] >= '0' && s[at] <= '9') ++at;
    if (at == from || at - from > 16 || (s[from] == '0' && at - from > 1)) return false;
    out = std::strtoll(s.substr(from, at - from).c_str(), nullptr, 10);
    return true;
}

bool text(const std::string& s, std::size_t& at, const char* key, std::string& out) {
    const std::string k = std::string("\"") + key + "\":\"";
    if (s.compare(at, k.size(), k) != 0) return false;
    at += k.size();
    const std::size_t end = s.find('"', at);
    if (end == std::string::npos) return false;
    out = s.substr(at, end - at);
    at = end + 1;
    return true;
}

bool comma(const std::string& s, std::size_t& at) { return at < s.size() && s[at++] == ','; }

std::string body_of(const Record& r) {
    return "{\"v\":" + std::to_string(VERSION) + ",\"seq\":" + std::to_string(r.seq) + ",\"t\":" + std::to_string(r.t_ms) + ",\"up\":" +
           std::to_string(r.up_ms) + ",\"boot\":\"" + r.boot + "\",\"board\":\"" + r.board + "\",\"part\":\"" + r.part + "\",\"code\":\"" + r.code +
           "\",\"kind\":\"" + r.kind + "\",\"n\":" + std::to_string(r.times);
}

bool kind_ok(const std::string& k) { return k == "fault" || k == "security"; }

std::int64_t ms_of(clockid_t c) {
    timespec t{};
    return ::clock_gettime(c, &t) == 0 ? static_cast<std::int64_t>(t.tv_sec) * 1000 + t.tv_nsec / 1000000 : 0;
}

std::string boot_word() {
#ifdef __linux__
    const Fd f(::open("/proc/sys/kernel/random/boot_id", O_RDONLY | O_CLOEXEC));
    char buf[8];
    const std::string got = f.get() >= 0 && ::read(f.get(), buf, sizeof buf) == 8 ? std::string(buf, 8) : "";
    return hex8_ok(got) ? got : "";
#else
    // /tmp is empty after each start: the first program that asks leaves the word there
    static const char* const at = "/tmp/sdv-fault-boot";
    for (int i = 0; i < 20; ++i) {
        const Fd made(::open(at, O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC, 0644));
        if (made.get() >= 0) {
            std::uint32_t v = 0;
            const Fd r(::open("/dev/urandom", O_RDONLY | O_CLOEXEC));
            if (r.get() < 0 || ::read(r.get(), &v, sizeof v) != static_cast<ssize_t>(sizeof v))
                v = static_cast<std::uint32_t>(ms_of(CLOCK_REALTIME)) ^ static_cast<std::uint32_t>(::getpid());
            const std::string s = hex8(v);
            return write_all(made.get(), s) ? s : "";
        }
        const Fd f(::open(at, O_RDONLY | O_CLOEXEC | O_NOFOLLOW));
        char buf[8];
        const std::string got = f.get() >= 0 && ::read(f.get(), buf, sizeof buf) == 8 ? std::string(buf, 8) : "";
        if (hex8_ok(got)) return got;
        const timespec wait{0, 10000000};                    // another program is at it
        ::nanosleep(&wait, nullptr);
    }
    return "";
#endif
}

}  // namespace

bool word_ok(const std::string& s) {
    return !s.empty() && s.size() <= WORD_MAX && s.find_first_not_of("abcdefghijklmnopqrstuvwxyz0123456789-") == std::string::npos &&
           s.front() != '-' && s.back() != '-';
}

std::string line_of(const Record& r) {
    const std::string body = body_of(r);
    return body + ",\"crc\":\"" + hex8(crc32(body)) + "\"}\n";
}

std::optional<Record> parse(const std::string& s) {
    Record r;
    std::int64_t v = 0;
    std::string crc;
    std::size_t at = 1;
    if (s.size() > LINE_MAX_BYTES || s.empty() || s[0] != '{' || !number(s, at, "v", v) || v != VERSION || !comma(s, at) || !number(s, at, "seq", r.seq) ||
        !comma(s, at) || !number(s, at, "t", r.t_ms) || !comma(s, at) || !number(s, at, "up", r.up_ms) || !comma(s, at) || !text(s, at, "boot", r.boot) ||
        !comma(s, at) || !text(s, at, "board", r.board) || !comma(s, at) || !text(s, at, "part", r.part) || !comma(s, at) ||
        !text(s, at, "code", r.code) || !comma(s, at) || !text(s, at, "kind", r.kind) || !comma(s, at) || !number(s, at, "n", r.times))
        return std::nullopt;
    const std::string body = s.substr(0, at);
    if (!comma(s, at) || !text(s, at, "crc", crc) || s.compare(at, std::string::npos, "}") != 0 || crc != hex8(crc32(body)) || !hex8_ok(r.boot) ||
        !word_ok(r.board) || !word_ok(r.part) || !word_ok(r.code) || !kind_ok(r.kind) || r.times < 1 || r.times > TIMES_MAX)
        return std::nullopt;
    return r;
}

std::int64_t time_of(const Record& r, const std::vector<Record>& all) {
    if (r.t_ms > 0) return r.t_ms;
    for (const Record& x : all)
        if (x.t_ms > 0 && x.boot == r.boot && x.board == r.board) return x.t_ms - (x.up_ms - r.up_ms);
    return 0;
}

Now now() {
    static const std::string boot = boot_word();
    Now n;
    const std::int64_t wall = ms_of(CLOCK_REALTIME);
    n.t_ms = wall < CLOCK_SET_MS ? 0 : wall;
#ifdef CLOCK_BOOTTIME
    n.up_ms = ms_of(CLOCK_BOOTTIME);
#else
    n.up_ms = ms_of(CLOCK_MONOTONIC);
#endif
    n.boot = boot;
    return n;
}

Store::Store(const std::string& directory) : dir_(::open(directory.c_str(), O_RDONLY | O_DIRECTORY | O_CLOEXEC)) {
    if (dir_ < 0) problem_ = because("the record's directory");
}

Store::~Store() {
    if (dir_ >= 0) ::close(dir_);
}

bool Store::add(const std::string& board, const std::string& part, const std::string& code, const std::string& kind, std::int64_t times, const Now& at,
                std::string& why) {
    if (dir_ < 0) return why = problem_, false;
    if (!word_ok(board) || !word_ok(part) || !word_ok(code) || !kind_ok(kind) || times < 1 || times > TIMES_MAX)
        return why = "not the words of a record", false;
    if (!hex8_ok(at.boot)) return why = "this start of the board has no name", false;
    Fd guard(open_file(dir_, LOCK, O_RDWR | O_CREAT));
    if (!lock(dir_, guard)) return why = "the record is locked", false;
    std::vector<Record> all;
    std::size_t bad = 0;
    records_of(content(dir_, std::string(OWN) + ".1.jsonl"), all, bad);
    records_of(content(dir_, std::string(OWN) + ".jsonl"), all, bad);
    std::vector<Held> held = held_of(content(dir_, HELD));
    held.erase(std::remove_if(held.begin(), held.end(), [&at](const Held& h) { return h.boot != at.boot; }), held.end());
    const auto same = [&](const auto& x) { return x.part == part && x.code == code && x.boot == at.boot; };
    const auto last = std::find_if(all.rbegin(), all.rend(), same);
    auto h = std::find_if(held.begin(), held.end(), same);
    const std::int64_t count = std::min(TIMES_MAX, times + (h == held.end() ? 0 : h->times));
    if (last != all.rend() && at.up_ms >= last->up_ms && at.up_ms - last->up_ms < HOLD_MS && (h != held.end() || held.size() < HELD_MAX)) {
        if (h == held.end()) h = held.insert(held.end(), {part, code, at.boot, 0, 0});
        h->times = count;
        h->up_ms = at.up_ms;
        if (!put_held(dir_, held)) return why = because("the count"), false;
        return true;
    }
    Record r;
    for (const Record& x : all) r.seq = std::max(r.seq, x.seq);
    ++r.seq;
    r.t_ms = at.t_ms;
    r.up_ms = at.up_ms;
    r.boot = at.boot;
    r.board = board;
    r.part = part;
    r.code = code;
    r.kind = kind;
    r.times = count;
    if (!append(dir_, OWN, line_of(r), why)) return false;
    if (h != held.end()) {
        held.erase(h);
        put_held(dir_, held);
    }
    return true;
}

int Store::take(const std::string& board, const std::vector<Record>& records, std::string& why) {
    if (dir_ < 0) return why = problem_, -1;
    if (!word_ok(board)) return why = "not a board's name", -1;
    Fd guard(open_file(dir_, LOCK, O_RDWR | O_CREAT));
    if (!lock(dir_, guard)) return why = "the record is locked", -1;
    const std::string stem = OTHER + board;
    std::vector<Record> all;
    std::size_t bad = 0;
    records_of(content(dir_, stem + ".1.jsonl"), all, bad);
    records_of(content(dir_, stem + ".jsonl"), all, bad);
    std::set<std::pair<std::string, std::int64_t>> have;
    for (const Record& r : all) have.emplace(r.boot, r.seq);
    int taken = 0;
    for (const Record& r : records) {
        if (r.board != board || !have.emplace(r.boot, r.seq).second) continue;
        if (!append(dir_, stem, line_of(r), why)) return -1;
        ++taken;
    }
    return taken;
}

Contents Store::read(std::string& why) const {
    Contents out;
    if (dir_ < 0) return why = problem_, out;
    Fd guard(open_file(dir_, LOCK, O_RDWR));                 // never made here: a reader of another user would own it
    lock(dir_, guard);                                       // so no file changes its place in between; a reader that may not lock reads all the same
    records_of(content(dir_, std::string(OWN) + ".1.jsonl"), out.records, out.bad_lines);
    records_of(content(dir_, std::string(OWN) + ".jsonl"), out.records, out.bad_lines);
    out.held = held_of(content(dir_, HELD));
    std::set<std::string> others;
    const int again = ::openat(dir_, ".", O_RDONLY | O_DIRECTORY | O_CLOEXEC);
    if (DIR* d = again < 0 ? nullptr : ::fdopendir(again)) {
        const std::string head = OTHER, tail = ".jsonl";
        while (const dirent* e = ::readdir(d)) {
            const std::string n = e->d_name;
            if (n.size() <= head.size() + tail.size() || n.compare(0, head.size(), head) != 0 || n.compare(n.size() - tail.size(), tail.size(), tail) != 0)
                continue;
            std::string board = n.substr(head.size(), n.size() - head.size() - tail.size());
            if (board.size() > 2 && board.compare(board.size() - 2, 2, ".1") == 0) board.resize(board.size() - 2);
            if (word_ok(board)) others.insert(board);
        }
        ::closedir(d);
    }
    for (const std::string& b : others) {
        records_of(content(dir_, OTHER + b + ".1.jsonl"), out.records, out.bad_lines);
        records_of(content(dir_, OTHER + b + ".jsonl"), out.records, out.bad_lines);
    }
    return out;
}

}  // namespace fault
