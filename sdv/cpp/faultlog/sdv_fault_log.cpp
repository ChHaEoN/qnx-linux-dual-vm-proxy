// sdv_fault_log.cpp -- sdv-fault-log: a board's record of its own faults, written and read (sdv/cpp/faultlog). README.md has the form.
//
//     sdv-fault-log add    --dir D --board B --part P --code C [--kind fault|security] [--times N]
//     sdv-fault-log show   --dir D [--raw]
//     sdv-fault-log follow --dir D --board B --part P          stdin goes to stdout, and the lines that are faults are recorded
//     sdv-fault-log take   --dir D --board B                   stdin: what another board's `show --raw` printed
//     sdv-fault-log --sources
//
// Exit status: 0; 1 nothing could be written or read; 2 a command line not of these forms.
#include <poll.h>
#include <time.h>
#include <unistd.h>

#include <algorithm>
#include <cerrno>
#include <csignal>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <map>
#include <string>
#include <vector>

#include "lines.hpp"
#include "record.hpp"

#ifndef SDVCPP_SOURCES
#define SDVCPP_SOURCES "unknown"                             // a build that is not build_image.py's: the QNX host's
#endif

namespace {

using Args = std::map<std::string, std::string>;

constexpr const char* USAGE =
    "usage: sdv-fault-log add --dir D --board B --part P --code C [--kind fault|security] [--times N]\n"
    "       sdv-fault-log show --dir D [--raw]\n"
    "       sdv-fault-log follow --dir D --board B --part P\n"
    "       sdv-fault-log take --dir D --board B\n"
    "       sdv-fault-log --sources\n";

int fail(const std::string& why) {
    std::fprintf(stderr, "sdv-fault-log: %s\n", why.c_str());
    return 1;
}

int wrong() {
    std::fputs(USAGE, stderr);
    return 2;
}

std::string when(std::int64_t ms) {
    const time_t s = static_cast<time_t>(ms / 1000);
    tm t{};
    char out[32];
    if (::gmtime_r(&s, &t) == nullptr || ::strftime(out, sizeof out, "%Y-%m-%d %H:%M:%SZ", &t) == 0) return "?";
    return out;
}

std::string after_start(std::int64_t up_ms) { return std::to_string(up_ms / 1000) + " s after the start"; }

int show(const std::string& dir, bool raw) {
    std::string why;
    const fault::Contents c = fault::Store(dir).read(why);
    if (!why.empty()) return fail(why);
    if (raw) {
        for (const fault::Record& r : c.records) std::fputs(fault::line_of(r).c_str(), stdout);
        return 0;
    }
    const fault::Now at = fault::now();
    const std::string& boot = at.boot;
    for (const fault::Record& r : c.records) {
        const std::int64_t t = fault::time_of(r, c.records);
        std::printf("%-22s %-10s %-28s %-20s %-8s x%-6lld %s%s\n",
                    t <= 0 ? "time not known" : (r.t_ms > 0 ? when(t) : "about " + when(t)).c_str(), r.board.c_str(), r.part.c_str(), r.code.c_str(),
                    r.kind.c_str(), static_cast<long long>(r.times), after_start(r.up_ms).c_str(),
                    r.boot == boot ? "" : (", start " + r.boot).c_str());
    }
    for (const fault::Held& h : c.held)
        std::printf("%-22s %-10s %-28s %-20s %-8s x%-6lld since its last record, the last at the time given%s\n",
                    h.boot == boot ? when(at.t_ms - (at.up_ms - h.up_ms)).c_str() : "time not known", "", h.part.c_str(), h.code.c_str(), "",
                    static_cast<long long>(h.times), h.boot == boot ? "" : (", start " + h.boot).c_str());
    if (c.records.empty()) std::puts("no fault is recorded");
    if (c.bad_lines > 0) std::printf("%zu lines are torn or altered and were passed over\n", c.bad_lines);
    return 0;
}

// What is read goes on unchanged and at once, whether or not anything can be recorded.
int follow(const Args& a) {
    std::signal(SIGPIPE, SIG_IGN);
    fault::Recorder record(a.at("--dir"), a.at("--board"));
    std::string line;
    bool out = true, too_long = false;
    for (;;) {
        pollfd p{0, POLLIN, 0};
        const int got = ::poll(&p, 1, record.waits() ? 1000 : -1);
        record.pass_on(false);
        if (got == 0 || (got < 0 && errno == EINTR)) continue;
        char buf[4096];
        const ssize_t n = ::read(0, buf, sizeof buf);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) break;
        for (ssize_t at = 0; out && at < n;) {
            const ssize_t w = ::write(1, buf + at, static_cast<std::size_t>(n - at));
            if (w < 0 && errno == EINTR) continue;
            out = w > 0;
            at += w;
        }
        for (ssize_t i = 0; i < n; ++i) {
            if (buf[i] != '\n') {
                too_long = too_long || line.size() >= 4096;
                if (!too_long) line += buf[i];
                continue;
            }
            if (const auto c = fault::cause_of(line)) record.note(*c, a.at("--part"));
            line.clear();
            too_long = false;
        }
    }
    record.pass_on(true);
    return 0;
}

int take(const Args& a) {
    std::vector<fault::Record> records;
    std::size_t bad = 0;
    std::string all;
    char buf[4096];
    for (ssize_t n; (n = ::read(0, buf, sizeof buf)) != 0;) {
        if (n < 0 && errno == EINTR) continue;
        if (n < 0 || all.size() > 8 * fault::FILE_MAX) return fail("what came is no record");
        all.append(buf, static_cast<std::size_t>(n));
    }
    for (std::size_t at = 0; at < all.size();) {
        const std::size_t end = std::min(all.find('\n', at), all.size());
        const auto r = fault::parse(all.substr(at, end - at));
        if (r && r->board == a.at("--board")) records.push_back(*r);
        else ++bad;
        at = end + 1;
    }
    std::string why;
    const int taken = fault::Store(a.at("--dir")).take(a.at("--board"), records, why);
    if (taken < 0) return fail(why);
    std::printf("%d new records of %s, %zu lines passed over\n", taken, a.at("--board").c_str(), bad);
    return 0;
}

int add(const Args& a) {
    const std::string n = a.count("--times") != 0 ? a.at("--times") : "1";
    if (n.empty() || n.size() > 9 || n.find_first_not_of("0123456789") != std::string::npos) return wrong();
    std::string why;
    const std::string kind = a.count("--kind") != 0 ? a.at("--kind") : "fault";
    if (!fault::Store(a.at("--dir")).add(a.at("--board"), a.at("--part"), a.at("--code"), kind, std::atoll(n.c_str()), fault::now(), why))
        return fail(why);
    return 0;
}

bool options(const std::vector<std::string>& argv, const std::vector<std::string>& need, const std::vector<std::string>& may, Args& out) {
    for (std::size_t i = 2; i < argv.size(); i += 2) {
        const bool known = std::count(need.begin(), need.end(), argv[i]) + std::count(may.begin(), may.end(), argv[i]) > 0;
        if (!known || i + 1 >= argv.size() || argv[i + 1].empty() || !out.emplace(argv[i], argv[i + 1]).second) return false;
    }
    return std::all_of(need.begin(), need.end(), [&out](const std::string& k) { return out.count(k) != 0; }) &&
           (out.count("--board") == 0 || fault::word_ok(out["--board"])) && (out.count("--part") == 0 || fault::word_ok(out["--part"]));
}

}  // namespace

int main(int argc, char** argv) {
    std::vector<std::string> v(argv, argv + argc);
    if (argc == 2 && v[1] == "--sources") {
        std::puts(SDVCPP_SOURCES);
        return 0;
    }
    if (argc < 2) return wrong();
    Args a;
    if (v[1] == "show") {
        const bool raw = v.back() == "--raw";
        if (raw) v.pop_back();
        return options(v, {"--dir"}, {}, a) ? show(a["--dir"], raw) : wrong();
    }
    if (v[1] == "add") return options(v, {"--dir", "--board", "--part", "--code"}, {"--kind", "--times"}, a) ? add(a) : wrong();
    if (v[1] == "follow") return options(v, {"--dir", "--board", "--part"}, {}, a) ? follow(a) : wrong();
    if (v[1] == "take") return options(v, {"--dir", "--board"}, {}, a) ? take(a) : wrong();
    return wrong();
}
