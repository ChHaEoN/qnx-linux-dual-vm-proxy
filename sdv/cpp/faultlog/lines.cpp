// lines.cpp -- see lines.hpp.
#include "lines.hpp"

#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>

#include <algorithm>
#include <cerrno>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <iterator>

namespace fault {
namespace {

constexpr std::int64_t PASS_ON_MS = 60 * 1000;               // design
constexpr std::size_t CAUSES_MAX = 64;                       // design
constexpr std::int64_t MINUTE_MS = 60 * 1000;
constexpr std::int64_t FORGET_MS = 10 * MINUTE_MS;           // design

bool has(const std::string& s, const char* what) { return s.find(what) != std::string::npos; }

// The number behind `key`, or -1.
std::int64_t number_after(const std::string& s, const std::string& key) {
    const std::size_t at = s.rfind(key);
    if (at == std::string::npos) return -1;
    std::size_t end = at + key.size();
    while (end < s.size() && s[end] >= '0' && s[end] <= '9') ++end;
    const std::size_t n = end - at - key.size();
    return n == 0 || n > 9 ? -1 : std::atoll(s.substr(at + key.size(), n).c_str());
}

// The word that ends at `end`, when it can name a part.
std::string word_before(const std::string& s, std::size_t end) {
    const std::size_t from = s.find_last_of(" \t", end == 0 ? 0 : end - 1);
    const std::string w = s.substr(from == std::string::npos ? 0 : from + 1, end - (from == std::string::npos ? 0 : from + 1));
    return word_ok(w) ? w : "";
}

bool starts(const std::string& s, const char* with) { return s.compare(0, std::strlen(with), with) == 0; }
bool ends(const std::string& s, const std::string& with) { return s.size() > with.size() && s.compare(s.size() - with.size(), with.size(), with) == 0; }

// The keeper's lines (sdv/cpp/keeper) are of the whole line, and those of the watch over the vehicle's parts (sdv/vehicle) begin with the part.
constexpr const char* BROKER = "sdv-stack-databroker";       // as Docker names it in the record of its end
constexpr const char* CONNECTOR = "sdv-stack-connector";     // the same: `watch` calls it connector

std::optional<Cause> keepers(const std::string& s) {
    if (starts(s, "the tries are spent")) return Cause{BROKER, STAYS_DOWN, "fault"};
    if (starts(s, "the tokens could not be renewed: ")) return Cause{"tokens", NOT_RENEWED, "fault"};
    if (starts(s, "the tokens were renewed")) return Cause{"tokens", BACK, "fault"};
    if (s == "the databroker stands still") return Cause{BROKER, STANDS_STILL, "fault"};
    if (s == "the databroker answers") return Cause{BROKER, BACK, "fault"};
    if (s == "the CAN interface is missing or down") return Cause{"can", AWAY, "fault"};
    if (s == "the CAN interface is up again") return Cause{"can", BACK, "fault"};
    if (const std::size_t at = s.find(": the tries are spent"); at != std::string::npos && word_ok(s.substr(0, at)))
        return Cause{s.substr(0, at), STAYS_DOWN, "fault"};
    const std::string name = s.substr(0, s.find(' '));       // one that was only started again is not back
    if (word_ok(name) && s == name + " works again") return Cause{name, BACK, "fault"};
    return std::nullopt;
}

std::optional<Cause> watchs(const std::string& s) {
    const std::string name = s.substr(0, s.find_first_of(" :"));
    if (!word_ok(name)) return std::nullopt;
    const std::string rest = s.substr(name.size());
    if (starts(rest, " does not work: ")) return Cause{name, NOT_WORKING, "fault"};
    if (starts(rest, " is away: ")) return Cause{name, AWAY, "fault"};
    if (starts(rest, " is silent: ")) return Cause{name, SILENT, "fault"};
    // the drive waits for vcan0, which the keeper tells of
    if (starts(rest, ": ") && ends(rest, ", it is started when that is over") && name != "drive") return Cause{name, AWAY, "fault"};
    if (rest == " runs again" || rest == " works again") return Cause{name, BACK, "fault"};
    return std::nullopt;
}

// The parts whose last word on record is a loss. What was only counted has the time of its last, and is of this start of the board.
std::set<std::string> open_losses(const std::string& board, const Store& store) {
    std::string why;
    const Contents c = store.read(why);
    const std::string boot = now().boot;
    std::set<std::string> out;
    std::map<std::string, std::pair<std::int64_t, std::int64_t>> last;          // in this start, the last loss and the last end
    const auto seen = [&last](const std::string& part, const std::string& code, std::int64_t up) {
        auto& [loss, back] = last.emplace(part, std::make_pair(-1, -1)).first->second;
        (code == BACK ? back : loss) = std::max(code == BACK ? back : loss, up);
    };
    for (const Record& r : c.records) {
        if (r.board != board || r.kind != "fault") continue;
        r.code == BACK ? (void)out.erase(r.part) : (void)out.insert(r.part);
        if (r.boot == boot) seen(r.part, r.code, r.up_ms);
    }
    for (const Held& h : c.held)
        if (h.boot == boot && h.code != TOKEN && h.code != SENDER && h.code != RELEASE) seen(h.part, h.code, h.up_ms);
    for (const auto& [part, at] : last) at.first >= at.second ? (void)out.insert(part) : (void)out.erase(part);
    return out;
}

std::optional<Cause> read_line(const std::string& s) {
    // the databroker's own line for a call with no token, and what a client of ours prints when its token was not taken
    if (has(s, "No auth token provided") || has(s, "UNAUTHENTICATED")) return Cause{"", TOKEN, "security"};
    if (has(s, "\"event\":\"feed-refused\"") || has(s, "a datagram of another sender is refused")) return Cause{"", SENDER, "security"};
    const std::int64_t feed = number_after(s, "foreign feed "), backup = number_after(s, " backup ");
    const std::int64_t foreign = has(s, "foreign feed ") ? std::max<std::int64_t>(feed, 0) + std::max<std::int64_t>(backup, 0) : number_after(s, " foreign ");
    if (foreign > 0) return Cause{"", SENDER, "security", foreign};
    if (starts(s, "cl-super: ")) {                           // cl-super: NAME: signal 11; start 2 in 500 ms      or      ...; down: ...
        const std::size_t end = s.find(':', 10);
        const std::string name = end == std::string::npos ? "" : s.substr(10, end - 10);
        if (!word_ok(name)) return std::nullopt;
        if (has(s, "; down: ")) return Cause{name, STAYS_DOWN, "fault"};
        if (has(s, "; start ")) return Cause{name, ENDED, "fault"};
        return std::nullopt;
    }
    if (starts(s, "sdv-stack-keeper: ")) return keepers(s.substr(18));
    // the watch over the vehicle's parts (sdv/vehicle/vehicle.py)
    if (starts(s, "vehicle: "))
        if (const auto c = watchs(s.substr(9))) return c;
    if (const std::size_t at = s.find(" has ended: "); at != std::string::npos) {
        const std::string part = word_before(s, at);
        if (part == "connector" && has(s, " has ended: its container ended")) return std::nullopt;      // a container of the stack: Docker tells of it
        if (!part.empty()) return Cause{part, ENDED, "fault"};
    }
    if (const std::string tail = ", it stays down"; s.size() > tail.size() && s.compare(s.size() - tail.size(), tail.size(), tail) == 0) {
        const std::size_t name = s.find(": ", starts(s, "vehicle: ") ? 9 : 0);
        const std::string part = name == std::string::npos ? "" : word_before(s, name);
        if (!part.empty()) return Cause{part, STAYS_DOWN, "fault"};
    }
    return std::nullopt;
}

}  // namespace

std::optional<Cause> cause_of(const std::string& s) {
    std::optional<Cause> c = read_line(s);
    if (c && c->part == "connector" && starts(s, "vehicle: ")) c->part = CONNECTOR;          // one name on record for one part
    return c;
}

void Recorder::note(const Cause& c, const std::string& part) {
    const std::pair<std::string, std::string> key(c.part.empty() ? part : c.part, c.code);
    if (!read_) {
        read_ = true;
        lost_ = open_losses(board_, Store(directory_));
    }
    if (c.code == BACK) {
        if (lost_.erase(key.first) == 0) return;
    } else if (c.kind == "fault" && lost_.size() < CAUSES_MAX) {
        lost_.insert(key.first);
    }
    if (c.kind != "security" && causes_.size() >= CAUSES_MAX && causes_.count(key) == 0) {
        const std::int64_t at = now().up_ms;                 // not sooner, or a flood of names would turn the whole record over
        for (auto it = causes_.begin(); it != causes_.end();)
            it = it->second.times == 0 && at - it->second.passed_ms >= FORGET_MS ? causes_.erase(it) : std::next(it);
        if (causes_.size() >= CAUSES_MAX) return;            // security has only the parts whose output is read, so it is bounded without this
    }
    Waiting& w = causes_[key];
    w.kind = c.kind;
    w.times = std::min(TIMES_MAX, w.times + c.times);
    pass_on(false);
}

void Recorder::pass_on(bool all) {
    const std::int64_t at = now().up_ms;
    for (auto& [key, w] : causes_)
        if (w.times > 0 && (all || w.passed_ms < 0 || at - w.passed_ms >= PASS_ON_MS)) put(key.first, key.second, w, at);
}

bool Recorder::waits() const {
    return std::any_of(causes_.begin(), causes_.end(), [](const auto& c) { return c.second.times > 0; });
}

bool Recorder::put(const std::string& part, const std::string& code, Waiting& w, std::int64_t now_ms) {
    std::string why;
    w.passed_ms = now_ms;
    Store store(directory_);
    if (!store.add(board_, part, code, w.kind, w.times, now(), why)) {
        if (!said_) std::fprintf(stderr, "sdv-fault: not recorded: %s\n", why.c_str());
        said_ = true;
        return false;
    }
    said_ = false;
    ++passed_;
    w.times = 0;
    return true;
}

std::string notice_of(const Contents& c) {
    std::string out = "{";
    const std::int64_t ahead = now().t_ms + MINUTE_MS;       // a clock that was ahead is not to hide what comes after it
    for (const auto& [name, code] : {std::pair<const char*, const char*>{"release", RELEASE}, {"token", TOKEN}, {"sender", SENDER}}) {
        const Record* last = nullptr;
        std::int64_t at = 0;
        for (const Record& r : c.records) {
            const std::int64_t t = r.kind == "security" && r.code == code ? time_of(r, c.records) : 0;
            if (t > 0 && t <= ahead && t >= at) last = &r, at = t;
        }
        if (last == nullptr) continue;
        out += std::string(out.size() > 1 ? "," : "") + "\"" + name + "\":{\"at\":" + std::to_string(at / MINUTE_MS * MINUTE_MS) +
               ",\"times\":" + std::to_string(last->times) + "}";
    }
    return out + "}";
}

bool write_notice(const std::string& directory, const std::string& text, std::string& why) {
    const std::string path = directory + "/security.json", tmp = directory + "/.security.json.new";
    const int fd = ::open(tmp.c_str(), O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC | O_NOFOLLOW, 0644);
    const bool wrote = fd >= 0 && ::write(fd, text.data(), text.size()) == static_cast<ssize_t>(text.size());
    if (fd >= 0) ::close(fd);
    if (wrote && ::rename(tmp.c_str(), path.c_str()) == 0) return true;
    why = std::strerror(errno);
    return false;
}

}  // namespace fault
