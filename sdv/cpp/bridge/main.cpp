// main.cpp -- sdv-claim-bridge, the C++ claim bridge (sdv/cpp/bridge).
//
//     sdv-claim-bridge run --port N (--header FILE | --mode broker --profile ID --profile-source S --vehicle NAME
//                          --wheelbase-mm MM [--demo-odd START_S,DURATION_S]) [--host H] [--broker HOST:PORT]
//                          [--writeback on|off] [--seconds S] [--script FILE] [--name NAME | --out DIR] [--lock PATH]
//                          [--gen DIR]
//     sdv-claim-bridge check [--gen DIR]
//     sdv-claim-bridge --sources
//
// bridge_sources.py's command line in broker mode, as RM drives it (CPP.O5 (a)): the same flags, the same order of
// checks, the same refusal texts on stderr with exit 2, the same run directory (bridge.jsonl, replies.jsonl,
// summary.json, source.json) and the same last stdout line. A run header or flags naming bridge mode can or replay
// are refused right after bind with a fixed text: those modes stay the Python bridge's (--bridge-impl py). A usage
// error is argparse's in substance (a usage line, then "bridge_sources: error: ...", exit 2), not in its words; four forms
// the reference takes are usage errors or refusals here: an option's prefix (--head for --header), --help, a --seconds
// with an underscore (0_0.3, which Python's float reads) and a script step whose at_ns is past int64. On
// absurd input a time is held inside its type where the reference's goes on: a databroker stamp to 2^62 ns either side of
// the epoch, --seconds to 0..1e9, a script step's due time to int64's end. An empty --header,
// --out or --name is absent, as in the reference. check
// prints the contract, the write-back paths, the implementation and the sources digest; it loads no DBC.
// A failed write of bridge.jsonl or replies.jsonl ends the run as the reference's does (fatal, exit 1); a run file not
// written whole at the end is one line on stderr and exit 1, as in the reference. A
// last stdout line that cannot be written is one line on stderr and exit 1 too, where the reference's exit is 120.
//
// What this does NOT show: anything about timing; that a run agrees with the Python's beyond the tests' cases.
#include <algorithm>
#include <cerrno>
#include <chrono>
#include <climits>
#include <csignal>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <ctime>
#include <dirent.h>
#include <fcntl.h>
#include <fstream>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <sstream>
#include <sys/select.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <unistd.h>

#include "bridge.hpp"
#include "sdvcpp/clock.hpp"
#include "sdvcpp/kuksa.hpp"

using namespace bridgecpp;

namespace {

const char* const USAGE =
    "usage: sdv-claim-bridge [-h] {run,check} ...\n";
const char* const APP_REPO = "/app";   // the image's tree: bridge_sources.py's REPO there (vss_claim_bridge.py, out_dir)

struct UsageError : std::runtime_error { using std::runtime_error::runtime_error; };

void put(Value& o, const std::string& k, Value v) {
    for (auto& m : o.o) if (m.first == k) { m.second = std::move(v); return; }
    o.o.push_back({k, std::move(v)});
}

// --- the command line ----------------------------------------------------------------------------------------------------

struct Args {
    std::string cmd;
    std::string host = "127.0.0.1";
    std::optional<std::int64_t> port, profile, wheelbase_mm;
    std::optional<std::string> header, mode, profile_source, vehicle, demo_odd, writeback, channel, log, dbc, script, name, out, lock, gen;
    std::string broker = DEFAULT_BROKER;
    std::optional<double> seconds;
};

bool py_int(const std::string& text, std::int64_t& out) {
    std::string t;
    for (char c : text) if (c != '_') t += c;
    std::size_t a = 0, b = t.size();
    while (a < b && std::isspace(static_cast<unsigned char>(t[a]))) ++a;
    while (b > a && std::isspace(static_cast<unsigned char>(t[b - 1]))) --b;
    t = t.substr(a, b - a);
    if (t.empty() || text.find("__") != std::string::npos) return false;
    std::size_t i = (t[0] == '+' || t[0] == '-') ? 1 : 0;
    if (i == t.size()) return false;
    for (std::size_t k = i; k < t.size(); ++k) if (!std::isdigit(static_cast<unsigned char>(t[k]))) return false;
    errno = 0;
    char* end = nullptr;
    long long v = std::strtoll(t.c_str(), &end, 10);
    if (errno == ERANGE) return false;
    out = v;
    return true;
}

Args parse_args(int argc, char** argv) {
    Args a;
    if (argc < 2) throw UsageError("the following arguments are required: cmd");
    a.cmd = argv[1];
    if (a.cmd != "run" && a.cmd != "check")
        throw UsageError("argument cmd: invalid choice: " + pystr_repr(a.cmd) + " (choose from 'run', 'check')");
    bool run = a.cmd == "run";
    for (int i = 2; i < argc; ++i) {
        std::string k = argv[i], v;
        std::size_t eq = k.find('=');
        bool inline_v = k.rfind("--", 0) == 0 && eq != std::string::npos;
        if (inline_v) { v = k.substr(eq + 1); k = k.substr(0, eq); }
        auto val = [&]() -> std::string {
            if (inline_v) return v;
            if (i + 1 >= argc) throw UsageError("argument " + k + ": expected one argument");
            return argv[++i];
        };
        auto choice = [&](const std::string& x, std::initializer_list<const char*> ok) {
            std::string list;
            for (const char* c : ok) { if (x == c) return x; list += (list.empty() ? "" : ", ") + pystr_repr(c); }
            throw UsageError("argument " + k + ": invalid choice: " + pystr_repr(x) + " (choose from " + list + ")");
        };
        auto integer = [&](const std::string& x) {
            std::int64_t n;
            if (!py_int(x, n)) throw UsageError("argument " + k + ": invalid int value: " + pystr_repr(x));
            return n;
        };
        if (k == "--gen") a.gen = val();
        else if (k == "--dbc") a.dbc = val();
        else if (!run) throw UsageError("unrecognized arguments: " + k);
        else if (k == "--host") a.host = val();
        else if (k == "--port") a.port = integer(val());
        else if (k == "--header") a.header = val();
        else if (k == "--mode") a.mode = choice(val(), {"broker", "can", "replay"});
        else if (k == "--profile") a.profile = integer(val());
        else if (k == "--profile-source") a.profile_source = choice(val(), {"scenario", "live-default"});
        else if (k == "--vehicle") a.vehicle = val();
        else if (k == "--wheelbase-mm") a.wheelbase_mm = integer(val());
        else if (k == "--demo-odd") a.demo_odd = val();
        else if (k == "--broker") a.broker = val();
        else if (k == "--writeback") a.writeback = choice(val(), {"on", "off"});
        else if (k == "--channel") a.channel = val();
        else if (k == "--log") a.log = val();
        else if (k == "--seconds") {
            std::string x = val();
            double s;
            if (!py_float(x, s)) throw UsageError("argument --seconds: invalid float value: " + pystr_repr(x));
            a.seconds = s;
        } else if (k == "--script") a.script = val();
        else if (k == "--name") {
            if (a.out) throw UsageError("argument --name: not allowed with argument --out");
            a.name = val();
        } else if (k == "--out") {
            if (a.name) throw UsageError("argument --out: not allowed with argument --name");
            a.out = val();
        } else if (k == "--lock") a.lock = val();
        else throw UsageError("unrecognized arguments: " + k);
    }
    if (run && !a.port) throw UsageError("the following arguments are required: --port");
    return a;
}

// --- paths ---------------------------------------------------------------------------------------------------------------

std::string home() {
    const char* h = std::getenv("HOME");
    return h ? h : "/";
}
std::string expanduser(const std::string& p) {
    if (p == "~" || p.rfind("~/", 0) == 0) return home() + p.substr(1);
    return p;
}
std::string normpath_str(const std::string& p) {          // str(Path(p)): no repeated or trailing slash, no "." part
    if (p.empty()) return ".";
    std::vector<std::string> parts;
    std::stringstream ss(p);
    std::string part;
    while (std::getline(ss, part, '/')) if (!part.empty() && part != ".") parts.push_back(part);
    std::string out = p[0] == '/' ? "/" : "";
    for (std::size_t i = 0; i < parts.size(); ++i) out += (i ? "/" : "") + parts[i];
    return out.empty() ? "." : out;
}
std::string resolve(const std::string& p) {               // Path.resolve() (not strict)
    std::string abs = p;
    if (abs.empty() || abs[0] != '/') {
        char buf[PATH_MAX];
        abs = std::string(::getcwd(buf, sizeof buf) ? buf : "/") + "/" + p;
    }
    std::vector<std::string> parts;
    std::stringstream ss(abs);
    std::string part;
    while (std::getline(ss, part, '/')) {
        if (part.empty() || part == ".") continue;
        if (part == "..") { if (!parts.empty()) parts.pop_back(); continue; }
        parts.push_back(part);
    }
    std::string done = "/";
    std::size_t i = 0;
    for (; i < parts.size(); ++i) {
        std::string next = (done == "/" ? "/" : done + "/") + parts[i];
        char buf[PATH_MAX];
        if (!::realpath(next.c_str(), buf)) break;
        done = buf;
    }
    for (; i < parts.size(); ++i) done = (done == "/" ? "/" : done + "/") + parts[i];
    return done;
}
bool inside(const std::string& path, const std::string& root) {
    std::string p = resolve(path), r = resolve(root);
    return p == r || (r == "/" ? true : p.rfind(r + "/", 0) == 0);
}

std::string out_dir(const std::optional<std::string>& name, const std::optional<std::string>& out) {
    std::string d;
    if (out && !out->empty()) d = normpath_str(expanduser(*out));          // an empty --out is absent (`if out`)
    else {
        const char* runs = std::getenv("SDV_RUNS");
        std::time_t t = std::time(nullptr);
        char day[16];
        std::strftime(day, sizeof day, "%Y%m%d", std::localtime(&t));
        d = normpath_str(expanduser(runs ? runs : "~/sdv-runs")) + "/" + day + "-" + (name && !name->empty() ? *name : "bridge");
    }
    const std::pair<std::string, std::string> roots[] = {{APP_REPO, "the repo"}, {expanduser("~/sdv-recordings"), "~/sdv-recordings"}};
    for (const auto& r : roots)
        if (inside(d, r.first)) throw BridgeError("refused: the run directory " + d + " is inside " + r.second);
    struct stat st;
    if (::stat(d.c_str(), &st) == 0) {
        DIR* dir = ::opendir(d.c_str());
        if (!dir) throw OSErr(errno, d);
        bool any = false;
        while (dirent* e = ::readdir(dir)) {
            std::string n = e->d_name;
            if (n != "." && n != "..") { any = true; break; }
        }
        ::closedir(dir);
        if (any) throw BridgeError("refused: " + d + " exists and is not empty: pick another --name");
    }
    return d;
}

bool read_text(const std::string& path, std::string& out, int& err) {
    int fd = ::open(path.c_str(), O_RDONLY | O_CLOEXEC);
    if (fd < 0) { err = errno; return false; }
    struct stat st;
    if (::fstat(fd, &st) == 0 && S_ISDIR(st.st_mode)) { ::close(fd); err = EISDIR; return false; }
    char buf[65536];
    for (;;) {
        ssize_t r = ::read(fd, buf, sizeof buf);
        if (r < 0) { err = errno; ::close(fd); return false; }
        if (r == 0) break;
        out.append(buf, static_cast<std::size_t>(r));
    }
    ::close(fd);
    return true;
}

Value read_json(const std::string& path) {                // open() and json.load(): OSErr, or a ValueError
    std::string text, err;
    int e = 0;
    if (!read_text(path, text, e)) throw OSErr(e, path);
    Value v;
    if (!sdv::json::parse(text, v, err)) throw PyError("ValueError", err);
    return v;
}

std::optional<std::vector<ScriptStep>> load_script_file(const std::optional<std::string>& path) {
    if (!path) return std::nullopt;
    Value doc;
    try {
        doc = read_json(*path);
    } catch (const PyError& e) {
        throw BridgeError("refused to start: the script " + *path + " cannot be read: " + e.what());
    }
    return parse_script(doc);
}

Config config_of(const Args& a, const Contract& c) {
    bool any = a.mode || a.profile || a.profile_source || a.vehicle || a.wheelbase_mm || a.demo_odd;
    if (a.header && !a.header->empty()) {                  // an empty --header is absent (`if a.header`)
        if (any)
            throw BridgeError("--header gives the run items: --mode, --profile, --profile-source, --vehicle, --wheelbase-mm "
                              "and --demo-odd are refused with it");
        return Config::from_header(read_json(*a.header), a.host, *a.port, a.lock);
    }
    if (!a.mode || !a.profile || !a.profile_source || !a.vehicle || !a.wheelbase_mm)
        throw BridgeError("without --header, give --mode, --profile, --profile-source, --vehicle and --wheelbase-mm");
    Config cfg;
    cfg.host = a.host;
    cfg.port = *a.port;
    cfg.mode = V(*a.mode);
    cfg.profile_id = V(*a.profile);
    cfg.profile_source = V(*a.profile_source);
    cfg.source_vehicle = O({{"name", V(*a.vehicle)}, {"wheelbase_mm", V(*a.wheelbase_mm)}});
    cfg.lock_path = a.lock;
    if (a.demo_odd) {
        std::vector<std::string> parts;
        std::stringstream ss(*a.demo_odd);
        std::string p;
        std::size_t start = 0;
        for (;;) {
            std::size_t comma = a.demo_odd->find(',', start);
            parts.push_back(a.demo_odd->substr(start, comma == std::string::npos ? std::string::npos : comma - start));
            if (comma == std::string::npos) break;
            start = comma + 1;
        }
        double v[2] = {0, 0};
        for (std::size_t i = 0; i < parts.size(); ++i) {
            double x;
            if (!py_float(parts[i], x)) throw PyError("ValueError", "could not convert string to float: " + pystr_repr(parts[i]));
            if (i >= 2) throw PyError("ValueError", "too many values to unpack (expected 2)");
            v[i] = x;
        }
        if (parts.size() < 2)
            throw PyError("ValueError", "not enough values to unpack (expected 2, got " + std::to_string(parts.size()) + ")");
        std::optional<std::int64_t> pid;
        for (const auto& r : c.profiles) if (r.get("run_window_max_ms") && !pid) pid = r.get("id")->i;
        if (!pid) throw PyError("IndexError", "list index out of range");
        cfg.has_demo = true;
        cfg.demo_odd_window = O({{"profile_id", V(*pid)}, {"start_s", Vf(v[0])}, {"duration_s", Vf(v[1])}});
    }
    return cfg;
}

void mode_options(Args& a, const std::string& mode) {
    std::vector<std::string> wrong;
    if (mode != "can" && a.channel) wrong.push_back("--channel is can mode's");
    if (mode != "replay" && a.log) wrong.push_back("--log is replay mode's");
    if (mode == "broker" && a.dbc) wrong.push_back("--dbc is can and replay modes'");
    if (mode == "replay" && !a.log) wrong.push_back("replay mode needs --log (the candump file)");
    if (!wrong.empty()) {
        std::string t;
        for (std::size_t i = 0; i < wrong.size(); ++i) t += (i ? "; " : "") + wrong[i];
        throw BridgeError(t);
    }
    if (!a.writeback) a.writeback = std::string(mode == "broker" ? "on" : "off");
}

std::string refuse_mode(const std::string& mode) {
    char buf[512];
    std::snprintf(buf, sizeof buf, REFUSE_MODE, pystr_repr(mode).c_str());
    return buf;
}

// --- the claim thread's socket --------------------------------------------------------------------------------------------

class RealSock : public Sock {
public:
    explicit RealSock(const unsigned char* addr) {
        std::memcpy(&addr_, addr, sizeof addr_);
        fd_ = ::socket(AF_INET, SOCK_STREAM | SOCK_NONBLOCK | SOCK_CLOEXEC, 0);
        if (fd_ < 0) throw OSErr(errno);
        int one = 1;
        ::setsockopt(fd_, IPPROTO_TCP, TCP_NODELAY, &one, sizeof one);
    }
    ~RealSock() override { close(); }
    int connect_ex() override {
        if (::connect(fd_, reinterpret_cast<const sockaddr*>(&addr_), sizeof addr_) == 0) return 0;
        return errno;
    }
    int so_error() override {
        int e = 0;
        socklen_t n = sizeof e;
        if (::getsockopt(fd_, SOL_SOCKET, SO_ERROR, &e, &n) != 0) return errno;
        return e;
    }
    long send(const std::uint8_t* p, std::size_t n, int& err) override {
        ssize_t r = ::send(fd_, p, n, MSG_NOSIGNAL);
        if (r < 0) err = errno;
        return static_cast<long>(r);
    }
    long recv(std::uint8_t* p, std::size_t n, bool peek, int& err) override {
        ssize_t r = ::recv(fd_, p, n, MSG_DONTWAIT | (peek ? MSG_PEEK : 0));
        if (r < 0) err = errno;
        return static_cast<long>(r);
    }
    void close() override { if (fd_ >= 0) { ::close(fd_); fd_ = -1; } }
    int fd() const override { return fd_; }
private:
    sockaddr_in addr_{};
    int fd_ = -1;
};

// --- the run's threads -----------------------------------------------------------------------------------------------------

struct Run {
    Run(Bridge& br, KuksaBroker& kb) : b(br), client(kb) {}
    Bridge& b;
    KuksaBroker& client;
    BrokerCounts counts;
    std::mutex counts_mu;
    int wake_r = -1, wake_w = -1;
    std::atomic<bool> stopping{false}, intake_stop{false}, script_stop{false};
    std::atomic<bool> claim_done{false}, intake_done{false}, script_done{true}, done{false};
    std::mutex done_mu;
    std::condition_variable done_cv;

    void wake() { char x = 'x'; ssize_t r = ::write(wake_w, &x, 1); (void)r; }
    void end() { { std::lock_guard<std::mutex> g(done_mu); done = true; } done_cv.notify_all(); }

    void wait(double timeout_s) {
        fd_set rl, wl;
        FD_ZERO(&rl);
        FD_ZERO(&wl);
        FD_SET(wake_r, &rl);
        int top = wake_r;
        int fd = b.sock ? b.sock->fd() : -1;
        if (fd >= 0 && b.state == State::Connected) { FD_SET(fd, &rl); top = std::max(top, fd); }
        else if (fd >= 0 && b.state == State::Connecting) { FD_SET(fd, &wl); top = std::max(top, fd); }
        timeval tv;
        std::int64_t us = static_cast<std::int64_t>(timeout_s * 1e6);
        tv.tv_sec = static_cast<time_t>(us / 1000000);
        tv.tv_usec = static_cast<suseconds_t>(us % 1000000);
        int n = ::select(top + 1, &rl, &wl, nullptr, &tv);
        if (n <= 0) return;
        if (FD_ISSET(wake_r, &rl)) { char buf[64]; while (::read(wake_r, buf, sizeof buf) > 0) {} }
        if (b.sock && b.state == State::Connecting && fd >= 0 && FD_ISSET(fd, &wl)) b.connect_done(sdv::clock::mono_ns());
        else if (b.sock && b.state == State::Connected && fd >= 0 && FD_ISSET(fd, &rl)) b.readable();
    }

    void check_logs() {                                     // a log that cannot be written ends the run, as the reference's write raises
        for (const EventLog* l : {&b.log, &b.replies}) if (l->error()) throw OSErr(l->error());
    }

    void loop() {
        std::int64_t next_tick = sdv::clock::mono_ns();
        while (!stopping) {
            std::int64_t now = sdv::clock::mono_ns();
            std::int64_t due = next_tick;
            if (b.out) due = std::min(due, b.reply_due);
            if (b.state == State::Connecting) due = std::min(due, b.connect_due);
            if (b.state == State::Disconnected && !b.out && b.core->queued) due = std::min(due, b.next_connect);
            wait(static_cast<double>(std::max<std::int64_t>(0, due - now)) / 1e9);
            check_logs();
            now = sdv::clock::mono_ns();
            b.check_timeouts(now);
            if (stopping) break;
            if (now >= next_tick) {
                b.do_tick(now);
                next_tick += TICK_NS;
                if (next_tick <= now) { b.core->n("tick_overruns") += 1; next_tick = now + TICK_NS; }
            }
            check_logs();                                   // no frame goes out after a write that failed in this pass
            b.try_send(sdv::clock::mono_ns());
            b.log.flush();
            check_logs();
        }
    }

    void drain() {
        b.draining = true;
        std::int64_t end_ns = sdv::clock::mono_ns() + DRAIN_NS;
        for (;;) {
            std::int64_t now = sdv::clock::mono_ns();
            b.check_timeouts(now);
            check_logs();
            if (now < end_ns) b.try_send(now);
            if (!b.out) return;
            wait(static_cast<double>(std::max<std::int64_t>(0, b.reply_due - now)) / 1e9);
        }
    }

    void claim_main() {
        try {
            loop();
            drain();
            check_logs();
        } catch (const PyError& e) {
            b.fatal = e.type + ": " + e.what();
        } catch (const std::exception& e) {
            b.fatal = std::string("RuntimeError: ") + e.what();
        }
        if (b.fatal) {
            b.log.write("fatal", {{"error", V(*b.fatal)}});
            std::fprintf(stderr, "vss_claim_bridge: fatal: %s\n", b.fatal->c_str());
            std::fflush(stderr);
        }
        try {
            b.finish(b.fatal.has_value());
        } catch (const std::exception& e) {
            if (!b.fatal) b.fatal = std::string("RuntimeError: ") + e.what();
        }
        b.log.set_writer(std::thread::id(), false);
        claim_done = true;
        end();
    }

    void intake_main() {
        try {
            client.subscribe(b.contract.slot_paths, SUBSCRIBE_BUFFER, [this](const Note& note) {
                std::vector<Update> batch;
                {
                    std::lock_guard<std::mutex> g(counts_mu);
                    batch = broker_batch(b.contract, note, counts, [this](const std::string& ev, Obj f) { b.log.write(ev, std::move(f)); });
                }
                if (batch.empty() || intake_stop) return;
                b.intake.offer(batch);
            });
        } catch (const PyError& e) {
            b.log.write("intake-failed", {{"error", V(e.type + ": " + e.what())}});
        } catch (const std::exception& e) {
            b.log.write("intake-failed", {{"error", V(std::string("RuntimeError: ") + e.what())}});
        }
        if (!intake_stop) b.log.write("intake-ended", {});
        intake_done = true;
    }

    void end_run() {
        put(b.script_state, "ended_run", Vb(true));
        end();
    }

    bool stop_wait(std::int64_t ns) {                       // the script's _script_stop.wait(timeout)
        std::int64_t until = sdv::clock::mono_ns() + ns;
        while (!script_stop) {
            std::int64_t left = until - sdv::clock::mono_ns();
            if (left <= 0) return false;
            std::this_thread::sleep_for(std::chrono::nanoseconds(std::min<std::int64_t>(left, 5 * MS)));
        }
        return true;
    }

    void script_main() {
        try {
            std::int64_t origin;
            {
                std::unique_lock<std::mutex> g(b.intake.mu);
                while (!b.intake.first_t_ns) {
                    b.intake.first_held.wait_for(g, std::chrono::nanoseconds(END_POLL_NS));
                    if (!b.intake.first_t_ns && script_stop) { script_done = true; return; }
                }
                origin = *b.intake.first_t_ns;
            }
            const char* how = "the age-source timestamp of the first update the intake held";
            put(b.script_state, "origin_ns", V(origin));
            put(b.script_state, "origin", V(how));
            b.log.write("script-origin", {{"origin_ns", V(origin)}, {"origin", V(how)}});
            std::int64_t n = 0;
            for (const auto& step : *b.script) {
                ++n;
                std::int64_t due = 0;
                if (__builtin_add_overflow(origin, step.at_ns, &due)) due = INT64_MAX;      // at_ns >= 0: a step past the clock's end
                while (!script_stop) {
                    std::int64_t left = due - sdv::clock::wall_ns();
                    if (left <= 0) break;
                    stop_wait(std::min(left, END_POLL_NS));
                }
                if (script_stop) { script_done = true; return; }
                std::int64_t done_ns = sdv::clock::wall_ns();
                if (step.call == "inject") b.inject(step.mode, step.frames);
                else if (step.call == "end") end_run();
                else if (step.call == "pause_tick") b.pause_tick();
                else if (step.call == "resume_tick") b.resume_tick();
                else if (step.call == "pause_intake") b.pause_intake();
                else if (step.call == "resume_intake") b.resume_intake();
                put(b.script_state, "done", V(n));
                Obj f{{"n", V(n)}, {"due_ns", V(due)}, {"done_ns", V(done_ns)}};
                for (auto& m : step.record().o) f.push_back(m);
                b.log.write("script-step", f);
            }
        } catch (const PyError& e) {
            std::string err = e.type + ": " + e.what();
            put(b.script_state, "error", V(err));
            b.log.write("script-failed", {{"error", V(err)}});
            end_run();
        }
        script_done = true;
    }
};

bool join_within(std::thread& t, const std::atomic<bool>& done, std::int64_t ns) {
    std::int64_t until = sdv::clock::mono_ns() + ns;
    while (!done && sdv::clock::mono_ns() < until) std::this_thread::sleep_for(std::chrono::milliseconds(5));
    if (!t.joinable()) return true;
    if (done) { t.join(); return true; }
    t.detach();
    return false;
}

volatile std::sig_atomic_t signalled = 0;
void on_signal(int s) { signalled = s; }

int check(const Args& a) {
    if (a.dbc) {
        std::fprintf(stderr, "bridge_sources: check: %s\n", refuse_mode("can").c_str());
        return 2;
    }
    try {
        Contract c = load_contract(a.gen ? *a.gen : default_gen());
        std::vector<Value> paths, wb;
        for (const auto& p : c.slot_paths) paths.push_back(V(p));
        for (const auto& kv : writeback_paths(c)) wb.push_back(V(kv.second));
        std::sort(wb.begin(), wb.end(), [](const Value& x, const Value& y) { return x.s < y.s; });
        char digest[16];
        std::snprintf(digest, sizeof digest, "0x%08X", c.catalog_digest);
        Value out = O({{"contract", O({{"digest", V(digest)}, {"sha256", V(c.sha256)}, {"slot_paths", A(paths)}})},
                       {"writeback_paths", A(wb)}, {"impl", V("cpp")}, {"sources_sha256", V(SDVCPP_SOURCES)}});
        std::printf("%s\n", dumps_sorted_default(out).c_str());
        return 0;
    } catch (const PyError& e) {
        std::fprintf(stderr, "bridge_sources: check: %s\n", e.what());
        return 1;
    } catch (const std::exception& e) {                      // anything else a malformed input throws: one line, never an abort
        std::fprintf(stderr, "bridge_sources: check: %s\n", e.what());
        return 1;
    }
}

bool write_file(const std::string& path, const std::string& text) {
    std::ofstream f(path, std::ios::binary | std::ios::trunc);
    f << text;
    f.close();
    return static_cast<bool>(f);
}

}  // namespace

int main(int argc, char** argv) {
    if (argc == 2 && std::string(argv[1]) == "--sources") {
        std::printf("%s\n", SDVCPP_SOURCES);
        return 0;
    }
    ::signal(SIGXFSZ, SIG_IGN);                             // as Python has it: a file at its size limit fails its write (EFBIG)
    sdv::clock::init();
    Args a;
    try {
        a = parse_args(argc, argv);
    } catch (const UsageError& e) {
        std::fprintf(stderr, "%sbridge_sources: error: %s\n", USAGE, e.what());
        return 2;
    }
    if (a.cmd == "check") return check(a);

    std::unique_ptr<KuksaBroker> client;
    std::unique_ptr<MonitorWriteBack> mwb;
    std::unique_ptr<Contract> contract;
    std::unique_ptr<Bridge> bridge;
    std::vector<Value> records;
    std::string run_dir;
    try {
        auto script = load_script_file(a.script);
        contract = std::make_unique<Contract>(load_contract(a.gen ? *a.gen : default_gen()));
        Config cfg = config_of(a, *contract);
        Bound bd = bind(cfg, *contract);
        if (!bd.problems.empty() || !bd.tables) {
            std::string t;
            for (std::size_t i = 0; i < bd.problems.size(); ++i) t += (i ? "; " : "") + bd.problems[i];
            throw BridgeError("refused to start: " + t);
        }
        if (cfg.mode.s != "broker") throw BridgeError("refused to start: " + refuse_mode(cfg.mode.s));
        mode_options(a, cfg.mode.s);
        std::int64_t l_mm = bd.tables->profiles.at(cfg.profile_id.i).l_mm;
        const std::string no_token = sdv::kuksa::token_problem(a.broker);
        if (!no_token.empty()) throw BridgeError("refused to start: " + no_token);
        client = std::make_unique<KuksaBroker>(a.broker);
        records.push_back(start_checks(*client, *contract, l_mm));
        Sink sink;
        if (*a.writeback != "off") {
            mwb = std::make_unique<MonitorWriteBack>(*client, *contract);
            MonitorWriteBack* m = mwb.get();
            sink = [m](const Obj& rec) { (*m)(rec); };
        }
        records.push_back(O({{"event", V("source")}, {"mode", V("broker")}, {"clock", V("CLOCK_REALTIME")}, {"bypasses_vss_api", Vb(false)},
                             {"writeback", Vb(static_cast<bool>(sink))}}));
        run_dir = out_dir(a.name, a.out);
        bridge = std::make_unique<Bridge>(cfg, *contract, sink, run_dir, std::move(script), LockEnv::from_environ(),
                                          [] { return sdv::clock::wall_ns(); });
    } catch (const PyError& e) {
        if (client) client->cancel();
        std::fprintf(stderr, "bridge_sources: %s\n", e.what());
        return 2;
    } catch (const std::exception& e) {                      // anything else a malformed input throws: a refusal, never an abort
        if (client) client->cancel();
        std::fprintf(stderr, "bridge_sources: %s\n", e.what());
        return 2;
    }
    Bridge& b = *bridge;
    unsigned char* addr = b.addr;
    b.net = [addr] { return std::unique_ptr<Sock>(new RealSock(addr)); };
    for (const auto& rec : records) {
        Obj f;
        for (const auto& m : rec.o) if (m.first != "event") f.push_back(m);
        b.log.write(rec.get("event")->s, f);
        const Value* note = rec.get("note");
        if (note && note->is_string() && note->s == WHEELBASE_NOTE) {
            std::fprintf(stderr, "bridge_sources: %s\n", WHEELBASE_NOTE);
            std::fflush(stderr);
        }
    }

    Run run(b, *client);
    int pipefd[2];
    if (::pipe2(pipefd, O_NONBLOCK | O_CLOEXEC) != 0) {
        std::fprintf(stderr, "bridge_sources: %s\n", OSErr(errno).what());
        return 2;
    }
    run.wake_r = pipefd[0];
    run.wake_w = pipefd[1];
    struct sigaction sa {}, old_term {}, old_int {};
    sa.sa_handler = on_signal;
    sigemptyset(&sa.sa_mask);
    ::sigaction(SIGTERM, &sa, &old_term);
    ::sigaction(SIGINT, &sa, &old_int);

    b.log.write("start", b.run_items().o);
    if (b.script) {
        std::vector<Value> steps;
        for (const auto& s : *b.script) steps.push_back(s.record());
        b.log.write("script", {{"steps", A(steps)}});
    }
    std::mutex gate_mu;
    std::condition_variable gate_cv;
    bool gate = false;
    std::thread claim([&] {
        { std::unique_lock<std::mutex> g(gate_mu); gate_cv.wait(g, [&] { return gate; }); }
        run.claim_main();
    });
    b.log.set_writer(claim.get_id(), true);
    b.writeback.start();
    std::thread intake([&] { run.intake_main(); });
    { std::lock_guard<std::mutex> g(gate_mu); gate = true; }
    gate_cv.notify_all();
    std::thread script;
    if (b.script) {
        run.script_done = false;
        script = std::thread([&] { run.script_main(); });
    }

    std::optional<std::int64_t> end_at;
    if (a.seconds) end_at = sdv::clock::mono_ns() + static_cast<std::int64_t>(std::max(0.0, std::min(1e9, *a.seconds)) * 1e9);   // a nan is 1e9
    while (!signalled) {
        std::int64_t left = END_POLL_NS;
        if (end_at) left = std::min(left, *end_at - sdv::clock::mono_ns());
        if (left <= 0) break;
        std::unique_lock<std::mutex> g(run.done_mu);
        if (run.done_cv.wait_for(g, std::chrono::nanoseconds(left), [&] { return run.done.load(); })) break;
    }
    if (signalled)
        b.log.write("signal", {{"signal", V(signalled == SIGTERM ? "SIGTERM" : "SIGINT")},
                               {"note", V("the run ends as at --seconds: drain, summary")}});

    run.script_stop = true;
    bool script_alive = script.joinable() ? !join_within(script, run.script_done, 1000 * MS) : false;
    run.stopping = true;
    run.wake();
    bool claim_alive = !join_within(claim, run.claim_done, DRAIN_NS + 2000 * MS);
    run.intake_stop = true;
    client->cancel();
    bool intake_alive = !join_within(intake, run.intake_done, 1000 * MS);
    bool wb_stopped = b.writeback.stop(500 * MS);
    Value s = b.summary();
    s.set("threads", O({{"claim_alive", Vb(claim_alive)}, {"intake_alive", Vb(intake_alive)}, {"writeback_stopped", Vb(wb_stopped)},
                        {"script_alive", Vb(script_alive)}}));
    b.log.write("stop", {{"identity_holds", *s.get("identity")->get("holds")}, {"ticks_identity_holds", *s.get("ticks_identity")->get("holds")},
                         {"fatal", b.fatal ? V(*b.fatal) : Vnull()}});
    bool wrote = write_file(run_dir + "/summary.json", dumps_indent1(s) + "\n");
    b.log.close();
    b.replies.close();
    ::sigaction(SIGTERM, &old_term, nullptr);
    ::sigaction(SIGINT, &old_int, nullptr);

    Value source;
    {
        std::lock_guard<std::mutex> g(run.counts_mu);
        source = source_stats(run.counts);
    }
    wrote = write_file(run_dir + "/source.json", dumps_indent1(source) + "\n") && wrote;
    wrote = wrote && !b.log.error() && !b.replies.error();
    if (!wrote) std::fprintf(stderr, "bridge_sources: a file of the run directory %s could not be written whole\n", run_dir.c_str());
    Value last = O({{"run_dir", V(run_dir)}, {"identity", *s.get("identity")}, {"ticks_identity", *s.get("ticks_identity")},
                    {"by_reason", *s.get("by_reason")}, {"fatal", *s.get("fatal")}, {"source", source}});
    if (std::printf("%s\n", dumps_sorted_default(last).c_str()) < 0 || std::fflush(stdout) != 0) {
        std::fprintf(stderr, "bridge_sources: the last line could not be written to stdout\n");
        wrote = false;
    }
    bool ok = wrote && !b.fatal && s.get("identity")->get("holds")->b && s.get("ticks_identity")->get("holds")->b &&
              s.get("seq_partition")->get("holds")->b;
    if (!claim_alive && !intake_alive && !script_alive && wb_stopped) {
        bridge.reset();
        mwb.reset();
        client.reset();
    } else {
        std::fflush(nullptr);
        std::_Exit(ok ? 0 : 1);                              // a thread still runs: leave without destroying what it uses
    }
    ::close(pipefd[0]);
    ::close(pipefd[1]);
    return ok ? 0 : 1;
}
