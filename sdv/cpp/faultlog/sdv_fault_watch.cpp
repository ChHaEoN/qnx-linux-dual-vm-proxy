// sdv_fault_watch.cpp -- sdv-fault-watch: sees the faults of a board that runs the stack and writes them into its record
// (sdv/cpp/faultlog). README.md has what it sees and what it does not.
//
//     sdv-fault-watch --dir D --board B [--run LABEL|any] [--logs DIR] [--status DIR] [--notice DIR]
//     sdv-fault-watch --sources
//
//   --run     the containers whose label sdv.stack.run is LABEL, or that have one: an end nobody asked for, and the calls the databroker refused
//   --logs    the vehicle's log directory: a new line of any DIR/*.log that is a fault or a security event
//   --status  the updater's status directory: DIR/fault.json, which it writes when it refuses a release or takes one back, and
//             DIR/app-state.json, when it says that the installed application is missing
//   --notice  where DIR/security.json goes for the twin connector
//
// Exit status: 0 on a signal; 1 no record directory or no docker; 2 a command line not of the form above.
#include <dirent.h>
#include <fcntl.h>
#include <poll.h>
#include <sys/prctl.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>

#include <algorithm>
#include <cerrno>
#include <csignal>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <map>
#include <set>
#include <sstream>
#include <string>
#include <vector>

#include "lines.hpp"
#include "record.hpp"
#include "sdvcpp/clock.hpp"

#ifndef SDVCPP_SOURCES
#error "SDVCPP_SOURCES names the sources digest (build_image.py passes it)"
#endif

namespace {

constexpr std::int64_t SEC = 1000000000;
constexpr int LOOK_MS = 1000;                                // design: how often the files are looked at
constexpr std::int64_t AGAIN_NS = 5 * SEC;                   // design: from the end of one `docker` to its next start
constexpr std::int64_t ASKED_NS = 15 * SEC;                  // design: an end so soon after a kill or a stop was asked for (docker stop waits 10 s)
constexpr std::int64_t NOTICE_NS = 30 * SEC;                 // design: the records of other boards come in without this program
constexpr std::size_t LINE_BYTES = 4096;
constexpr std::size_t FILES_MAX = 64;

volatile std::sig_atomic_t g_stop = 0;
void on_signal(int) { g_stop = 1; }

int usage() {
    std::fputs("usage: sdv-fault-watch --dir D --board B [--run LABEL|any] [--logs DIR] [--status DIR] [--notice DIR]\n       sdv-fault-watch --sources\n",
               stderr);
    return 2;
}

void say(const std::string& s) { std::fprintf(stderr, "sdv-fault-watch: %s\n", s.c_str()); }

std::string on_path(const std::string& name) {
    const char* path = std::getenv("PATH");
    std::istringstream dirs(path != nullptr ? path : "");
    for (std::string d; std::getline(dirs, d, ':');)
        if (!d.empty() && d[0] == '/' && ::access((d + "/" + name).c_str(), X_OK) == 0) return d + "/" + name;
    return "";
}

// The lines of what comes in pieces; one that is too long is passed over whole.
class Lines {
public:
    template <typename F>
    void feed(const char* data, std::size_t n, F each) {
        for (std::size_t i = 0; i < n; ++i) {
            if (data[i] == '\n') {
                if (!skip_) each(line_);
                line_.clear();
                skip_ = false;
            } else if (line_.size() < LINE_BYTES) {
                line_ += data[i];
            } else {
                skip_ = true;
            }
        }
    }

private:
    std::string line_;
    bool skip_ = false;
};

// One program whose output is read as it comes; started again some time after it ended.
class Stream {
public:
    ~Stream() { end(); }
    int fd() const { return fd_; }
    bool due(std::int64_t now) const { return fd_ < 0 && now >= next_; }

    void start(const std::vector<std::string>& argv, std::int64_t now) {
        next_ = now + AGAIN_NS;
        lines_ = Lines();
        int p[2];
        if (::pipe2(p, O_CLOEXEC) != 0) return;
        std::vector<char*> a;
        for (const std::string& s : argv) a.push_back(const_cast<char*>(s.c_str()));
        a.push_back(nullptr);
        const pid_t parent = ::getpid();
        pid_ = ::fork();
        if (pid_ == 0) {
            ::prctl(PR_SET_PDEATHSIG, SIGKILL);
            if (::getppid() != parent) ::_exit(127);
            const int none = ::open("/dev/null", O_RDONLY);
            if (none >= 0) ::dup2(none, 0);
            ::dup2(p[1], 1);
            ::dup2(p[1], 2);                                 // docker logs gives a container's stderr on its own
            ::execv(a[0], a.data());
            ::_exit(127);
        }
        ::close(p[1]);
        if (pid_ < 0) {
            ::close(p[0]);
            return;
        }
        fd_ = p[0];
        ::fcntl(fd_, F_SETFL, O_NONBLOCK);
    }

    template <typename F>
    void read(std::int64_t now, F each) {
        char buf[8192];
        for (int i = 0; i < 16 && fd_ >= 0; ++i) {
            const ssize_t n = ::read(fd_, buf, sizeof buf);
            if (n > 0) {
                lines_.feed(buf, static_cast<std::size_t>(n), each);
                continue;
            }
            if (n < 0 && (errno == EAGAIN || errno == EINTR)) return;
            end();
            next_ = now + AGAIN_NS;
        }
    }

private:
    void end() {
        if (fd_ >= 0) ::close(fd_);
        fd_ = -1;
        if (pid_ > 0) {
            ::kill(pid_, SIGKILL);
            ::waitpid(pid_, nullptr, 0);
        }
        pid_ = -1;
    }

    int fd_ = -1;
    pid_t pid_ = -1;
    std::int64_t next_ = 0;
    Lines lines_;
};

// Every DIR/*.log from where it ended when this program began; one that is new, or was cut or replaced, from its start.
class Files {
public:
    explicit Files(std::string dir) : dir_(std::move(dir)) {}

    template <typename F>
    void look(F each) {
        std::set<std::string> there;
        if (DIR* d = ::opendir(dir_.c_str())) {
            while (const dirent* e = ::readdir(d)) {
                const std::string n = e->d_name;
                if (n.size() > 4 && n.compare(n.size() - 4, 4, ".log") == 0 && fault::word_ok(n.substr(0, n.size() - 4)) && there.size() < FILES_MAX)
                    there.insert(n);
            }
            ::closedir(d);
        }
        for (auto it = at_.begin(); it != at_.end();) it = there.count(it->first) != 0 ? std::next(it) : at_.erase(it);
        for (const std::string& n : there) {
            const int fd = ::open((dir_ + "/" + n).c_str(), O_RDONLY | O_CLOEXEC | O_NOFOLLOW | O_NONBLOCK);
            struct stat st {};
            if (fd >= 0 && ::fstat(fd, &st) == 0 && S_ISREG(st.st_mode)) one(n, fd, st, each);
            if (fd >= 0) ::close(fd);
        }
        first_ = false;
    }

private:
    struct At {
        ino_t inode = 0;
        off_t offset = 0;
        Lines lines;
    };

    template <typename F>
    void one(const std::string& n, int fd, const struct stat& st, F each) {
        const bool known = at_.count(n) != 0;
        At& a = at_[n];
        if (!known || a.inode != st.st_ino || st.st_size < a.offset) {
            a = At();
            a.inode = st.st_ino;
            a.offset = first_ ? st.st_size : 0;
        }
        char buf[8192];
        for (ssize_t got; (got = ::pread(fd, buf, sizeof buf, a.offset)) > 0;) {
            a.offset += got;
            a.lines.feed(buf, static_cast<std::size_t>(got), [&](const std::string& line) { each(n.substr(0, n.size() - 4), line); });
        }
    }

    std::string dir_;
    std::map<std::string, At> at_;
    bool first_ = true;
};

std::string small_file(const std::string& path) {
    const int fd = ::open(path.c_str(), O_RDONLY | O_CLOEXEC | O_NOFOLLOW | O_NONBLOCK);
    char buf[256];
    struct stat st {};
    const ssize_t n = fd >= 0 && ::fstat(fd, &st) == 0 && S_ISREG(st.st_mode) ? ::read(fd, buf, sizeof buf) : -1;
    if (fd >= 0) ::close(fd);
    return n > 0 && n < static_cast<ssize_t>(sizeof buf) ? std::string(buf, static_cast<std::size_t>(n)) : "";
}

// {"at":MS,"code":"WORD"}, as ota-lite writes it.
bool updaters(const std::string& s, std::int64_t& at, std::string& code) {
    const std::string a = "{\"at\":", c = ",\"code\":\"";
    const std::size_t mid = s.find(c);
    if (s.compare(0, a.size(), a) != 0 || mid == std::string::npos || mid - a.size() > 15 || s.size() < mid + c.size() + 3) return false;
    const std::string ms = s.substr(a.size(), mid - a.size());
    code = s.substr(mid + c.size(), s.size() - mid - c.size() - 2);
    if (ms.empty() || ms.find_first_not_of("0123456789") != std::string::npos || s.compare(s.size() - 2, 2, "\"}") != 0 || !fault::word_ok(code)) return false;
    at = std::atoll(ms.c_str());
    return true;
}

class Watch {
public:
    Watch(std::map<std::string, std::string> a, std::string docker)
        : a_(std::move(a)), docker_(std::move(docker)), record_(a_["--dir"], a_["--board"]), files_(a_["--logs"]) {}

    int loop() {
        say("watches");
        std::int64_t look = 0;
        while (g_stop == 0) {
            std::int64_t now = sdv::clock::mono_ns();
            if (!docker_.empty()) streams(now);
            pollfd p[2] = {{events_.fd(), POLLIN, 0}, {broker_.fd(), POLLIN, 0}};
            ::poll(p, 2, static_cast<int>(std::clamp<std::int64_t>((look - now) / 1000000, 0, LOOK_MS)));
            now = sdv::clock::mono_ns();
            events_.read(now, [&](const std::string& l) { event(l, now); });
            const bool following = broker_.fd() >= 0;
            broker_.read(now, [&](const std::string& l) {
                if (const auto c = fault::cause_of(l)) record_.note(*c, "databroker");
            });
            if (following && broker_.fd() < 0) broker_name_.clear();         // its container has ended: the next one may have another name
            if (now < look) continue;
            look = now + LOOK_MS * (SEC / 1000);
            if (!a_["--logs"].empty())
                files_.look([&](const std::string& part, const std::string& l) {
                    if (const auto c = fault::cause_of(l)) record_.note(*c, part);
                });
            if (!a_["--status"].empty()) updater(), app();
            record_.pass_on(false);
            if (!a_["--notice"].empty() && (record_.passed() != seen_ || now >= notice_at_)) notice(now);
        }
        record_.pass_on(true);
        if (!a_["--notice"].empty()) notice(sdv::clock::mono_ns());
        return 0;
    }

private:
    void streams(std::int64_t now) {
        const std::string label = "label=sdv.stack.run" + (a_["--run"] == "any" ? "" : "=" + a_["--run"]);
        if (events_.due(now))
            events_.start({docker_, "events", "--filter", "type=container", "--filter", "event=die", "--filter", "event=kill", "--filter", label, "--format",
                           "{{.Action}} {{index .Actor.Attributes \"name\"}}"},
                          now);
        if (!broker_name_.empty() && broker_.due(now)) broker_.start({docker_, "logs", "-f", "--tail", "0", broker_name_}, now);
        if (broker_name_.empty()) {
            if (names_.due(now)) names_.start({docker_, "ps", "--filter", label, "--format", "{{.Names}}"}, now);
            names_.read(now, [&](const std::string& l) {
                if (l.find("-databroker") != std::string::npos && fault::word_ok(l)) broker_name_ = l;
            });
        }
    }

    // "die NAME" or "kill NAME". Docker tells of a kill before the end it brings; an end without one is a fault.
    void event(const std::string& line, std::int64_t now) {
        const std::size_t gap = line.find(' ');
        const std::string what = line.substr(0, gap), name = gap == std::string::npos ? "" : line.substr(gap + 1);
        if (!fault::word_ok(name)) return;
        if (what == "kill") {
            asked_[name] = now;
        } else if (what == "die") {
            const auto k = asked_.find(name);
            if (k == asked_.end() || now - k->second > ASKED_NS) record_.note({name, fault::ENDED, "fault"}, name);
            if (k != asked_.end()) asked_.erase(k);
        }
    }

    // The updater's last word stays in its file: one that the record has is not written again after a start of this program.
    void updater() {
        const std::string s = small_file(a_["--status"] + "/fault.json");
        std::int64_t at = 0;
        std::string code;
        if (s == updater_ || !updaters(s, at, code)) return;
        const bool first = updater_.empty();
        updater_ = s;
        if (first) {
            std::string why;
            for (const fault::Record& r : fault::Store(a_["--dir"]).read(why).records)
                if (r.code == code && r.part == "ota-lite" && r.board == a_["--board"] && r.t_ms >= at) return;
        }
        record_.note({"ota-lite", code, code == fault::RELEASE ? "security" : "fault"}, "ota-lite");
    }

    void app() {
        const std::string s = small_file(a_["--status"] + "/app-state.json");
        const auto says = [&s](const std::string& end) { return s.size() > end.size() && s.compare(s.size() - end.size(), end.size(), end) == 0; };
        const bool gone = says("\"state\":\"missing\"}"), runs = says("\"state\":\"running\"}");
        if (gone && !app_gone_) record_.note({"ota-app", fault::ENDED, "fault"}, "ota-app");
        if (runs && !app_runs_) record_.note({"ota-app", fault::BACK, "fault"}, "ota-app");          // written only for a loss on record
        app_gone_ = gone;
        app_runs_ = runs;
    }

    void notice(std::int64_t now) {
        seen_ = record_.passed();
        notice_at_ = now + NOTICE_NS;
        std::string why;
        const std::string text = fault::notice_of(fault::Store(a_["--dir"]).read(why));
        if (!why.empty() || (text == notice_ && ::access((a_["--notice"] + "/security.json").c_str(), F_OK) == 0)) return;
        if (fault::write_notice(a_["--notice"], text, why)) {
            notice_ = text;
        } else if (!said_) {
            say("the notice cannot be written: " + why);
        }
        said_ = !why.empty();
    }

    std::map<std::string, std::string> a_;
    std::string docker_;
    fault::Recorder record_;
    Files files_;
    Stream events_, broker_, names_;
    std::string broker_name_, updater_, notice_;
    std::map<std::string, std::int64_t> asked_;
    std::int64_t seen_ = -1, notice_at_ = 0;
    bool said_ = false, app_gone_ = false, app_runs_ = false;
};

}  // namespace

int main(int argc, char** argv) {
    if (argc == 2 && std::string(argv[1]) == "--sources") {
        std::puts(SDVCPP_SOURCES);
        return 0;
    }
    std::map<std::string, std::string> a;
    const std::set<std::string> known = {"--dir", "--board", "--run", "--logs", "--status", "--notice"};
    for (int i = 1; i < argc; i += 2)
        if (known.count(argv[i]) == 0 || i + 1 >= argc || argv[i + 1][0] == '\0' || !a.emplace(argv[i], argv[i + 1]).second) return usage();
    if (a.count("--dir") == 0 || a.count("--board") == 0 || !fault::word_ok(a["--board"])) return usage();
    std::string why;
    fault::Store(a["--dir"]).read(why);
    if (!why.empty()) return say(why), 1;
    const std::string docker = a.count("--run") != 0 ? on_path("docker") : "";
    if (a.count("--run") != 0 && docker.empty()) return say("no docker on the PATH"), 1;
    struct sigaction s {};
    s.sa_handler = on_signal;
    ::sigaction(SIGTERM, &s, nullptr);
    ::sigaction(SIGINT, &s, nullptr);
    std::signal(SIGCHLD, SIG_DFL);
    return Watch(std::move(a), docker).loop();
}
