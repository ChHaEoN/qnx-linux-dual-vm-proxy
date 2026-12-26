// sdv_stack_keeper.cpp -- sdv-stack-keeper: starts the databroker of a running stack again when it has ended, and takes the values
// that waited meanwhile out of the way (sdv/cpp/keeper). README.md has the rules.
//
//     sdv-stack-keeper --run LABEL --databroker 127.0.0.1:PORT --can IFACE [--auth DIR [--renew TOOL]]
//                      [--after-start PROGRAM [ARG...]]
//     sdv-stack-keeper --sources
//
// It takes the containers whose label sdv.stack.run is LABEL, by their IDs, and no other. --after-start is stack.py's SDV_AFTER_START:
// run with a container's name after each start. --auth is the token deployment the stack runs with (sdv/vssauth): the databroker is then
// asked over TLS, held to that deployment's certificate. --renew is sdv/vssauth/vss_auth.py: the deployment's tokens are renewed with it at
// half of their life, and the CAN provider, which reads its token once, gives way to the stack's spare one. The lamp's stand-in and the
// witness, whose streams end with their token, are then started again. stderr carries every change, one line each.
//
// Exit status: 0 on a signal, or when the containers were removed; 1 the databroker does not come back, or Docker gives no answer at
// the start; 2 a command line not of the forms above.
#include <dirent.h>
#include <unistd.h>

#include <algorithm>
#include <cctype>
#include <csignal>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <fstream>
#include <map>
#include <memory>
#include <set>
#include <sstream>
#include <stdexcept>
#include <string>
#include <vector>

#include "bus.hpp"
#include "link.hpp"
#include "sdvcpp/clock.hpp"
#include "sdvcpp/run.hpp"
#include "tokens.hpp"

#ifndef SDVCPP_SOURCES
#error "SDVCPP_SOURCES names the sources digest (build_image.py passes it)"
#endif

namespace {

constexpr std::int64_t SEC = 1000000000;
constexpr std::int64_t TICK_NS = SEC / 10;
constexpr std::int64_t OWN_PAUSE_NS = SEC / 2;              // design: longer between two ticks and this program was held itself
constexpr std::int64_t STANDS_NS = SEC;                     // design: twice the age at which the vehicle's functions drop a speed (0.5 s)
constexpr std::int64_t REPLACE_NS = 30 * SEC;               // design: a databroker's own start takes a few seconds, on the Orin too
constexpr std::int64_t SETTLED_NS = 60 * SEC;               // design: it ran for so long: the next end begins the waits anew
constexpr std::int64_t WAIT_MAX_NS = 16 * SEC;
constexpr int TRIES = 10;                                   // of one outage. design: 1 + 2 + 4 + 8 + 6 * 16 s of waits
// design: the databroker cannot take its port for 60 s after its end, which its closed connections keep (TCP_TIMEWAIT_LEN); two seconds
// for the kernel's timer
constexpr std::int64_t CLOSING_NS = 62 * SEC;
constexpr int RETURNS = 5;                                  // design: a databroker that came back so often and never held for SETTLED_NS is given up
constexpr std::int64_t TOGETHER_NS = 2 * SEC;               // design: both CAN providers write for so long before the first is ended
constexpr std::int64_t READY_NS = 60 * SEC;                 // design: a new one that passes on nothing by then is ended again
constexpr std::int64_t HANDOVER_WAIT_MAX_NS = 1024 * SEC;   // design: a handover that failed is tried again after 1, 2, 4 ... at most 1024 s
constexpr std::int64_t LOOK_NS = 250000000;                 // design: how often the CAN provider's own work is looked at

volatile std::sig_atomic_t g_stop = 0;
void on_signal(int) { g_stop = 1; }

void say(const std::string& line) { std::fprintf(stderr, "sdv-stack-keeper: %s\n", line.c_str()); }

struct Removed {};                                          // the stack was taken down

std::string text_of(const std::string& path) {
    std::ifstream f(path);
    std::stringstream s;
    s << f.rdbuf();
    return s.str();
}

// A process's line in /proc/PID/stat after its name: state, parent, ... ; empty when it is gone.
std::vector<std::string> stat_of(int pid) {
    const std::string s = text_of("/proc/" + std::to_string(pid) + "/stat");
    const std::size_t end = s.rfind(')');
    std::vector<std::string> out;
    if (end == std::string::npos) return out;
    std::istringstream rest(s.substr(end + 1));
    for (std::string w; rest >> w;) out.push_back(w);
    return out;
}

std::string start_of(int pid) {
    const std::vector<std::string> s = stat_of(pid);
    return s.size() > 19 && s[0] != "Z" ? s[19] : "";
}

// When a process began, in ns since the epoch and to a second or so; 0 when it is gone.
std::int64_t began_ns(int pid) {
    const std::string start = start_of(pid), all = text_of("/proc/stat");
    const std::size_t at = all.find("\nbtime ");
    if (start.empty() || at == std::string::npos) return 0;
    return std::atoll(all.c_str() + at + 7) * SEC + std::atoll(start.c_str()) * (SEC / sysconf(_SC_CLK_TCK));
}

std::vector<std::string> own_env() {
    std::vector<std::string> out;
    for (char** e = environ; *e != nullptr; ++e) out.push_back(*e);
    return out;
}

class Docker {
public:
    explicit Docker(std::string program) : program_(std::move(program)) {}
    sdv::run::Result ask(std::vector<std::string> args, double timeout_s = 30.0) const {
        sdv::run::Options o;
        o.argv = {program_};
        o.argv.insert(o.argv.end(), args.begin(), args.end());
        o.env = own_env();
        o.timeout_s = timeout_s;
        return sdv::run::run(o);
    }
    static bool good(const sdv::run::Result& r) { return r.how == sdv::run::Result::How::Exited && r.code == 0; }

private:
    std::string program_;
};

std::string first_line(const std::string& s) { return s.substr(0, s.find('\n')).substr(0, 200); }

// One container of the stack, and the waits of its starts.
class Kept {
public:
    Kept(const Docker& docker, std::string id, std::string name) : docker_(&docker), id_(std::move(id)), name_(std::move(name)) { look(); }

    const std::string& name() const { return name_; }
    int pid() const { return pid_; }
    bool alive() const { return !born_.empty() && start_of(pid_) == born_; }
    std::int64_t since() const { return since_; }
    bool spent() const { return tries_ >= TRIES; }
    bool tried() const { return tries_ > 0; }

    // Whether this process began before `other`'s: the starts are the kernel's ticks since the boot.
    bool older_than(const Kept& other) const { return std::atoll(born_.c_str()) < std::atoll(other.born_.c_str()); }

    void look() {
        const auto r = docker_->ask({"inspect", "-f", "{{.State.Pid}}", id_});
        std::string err = r.err;                            // Docker says "no such object", some versions "No such container"
        std::transform(err.begin(), err.end(), err.begin(), [](unsigned char c) { return static_cast<char>(std::tolower(c)); });
        if (err.find("no such") != std::string::npos) throw Removed{};
        pid_ = Docker::good(r) ? std::atoi(r.out.c_str()) : 0;
        born_ = pid_ > 0 ? start_of(pid_) : "";
    }

    void kill() {
        if (!Docker::good(docker_->ask({"kill", id_}))) {    // Docker kills no container that `docker pause` holds
            docker_->ask({"unpause", id_});
            docker_->ask({"kill", id_});
        }
        look();
        killed_ = true;
        say(name_ + " killed");
    }

    // What its log has since `wall_ns`.
    std::string log(std::int64_t wall_ns) const {
        char since[32];
        std::snprintf(since, sizeof since, "%lld.%09lld", static_cast<long long>(wall_ns / SEC), static_cast<long long>(wall_ns % SEC));
        const auto r = docker_->ask({"logs", "--since", since, id_});
        return r.out + r.err;
    }

    // Which token it began with, by Tokens::stamp, and when that one ends, by Tokens::end; 0 for one nobody knows.
    std::int64_t token() const { return token_; }
    std::int64_t token_ends() const { return ends_; }
    void token(std::int64_t stamp, std::int64_t ends) { token_ = stamp, ends_ = ends; }

    // One start, if one is due. True when it was made.
    bool start(std::int64_t now, const std::vector<std::string>& after) {
        if (now < next_ || spent()) return false;
        ++tries_;
        if (!killed_) fell_ = true;
        killed_ = false;
        next_ = now + std::min<std::int64_t>(WAIT_MAX_NS, SEC << std::min(tries_ - 1, 10));
        const auto r = docker_->ask({"start", id_}, 60.0);
        look();
        since_ = sdv::clock::mono_ns();
        say(name_ + (Docker::good(r) ? " started again, try " : " could not be started, try ") + std::to_string(tries_) + " of " +
            std::to_string(TRIES) + (Docker::good(r) ? "" : ": " + first_line(r.err)));
        if (Docker::good(r) && !after.empty()) {
            sdv::run::Options o;
            o.argv = after;
            o.argv.push_back(name_);
            o.env = own_env();
            const auto h = sdv::run::run(o);
            if (!Docker::good(h)) say("the program after the start of " + name_ + " failed: " + sdv::run::how_name(h.how) + " " + std::to_string(h.code));
        }
        return true;
    }

    // It has held for a minute: the next end is another outage.
    void settle(std::int64_t now) {
        if ((tries_ == 0 && !fell_) || now - since_ <= SETTLED_NS || !alive()) return;
        if (told_ || fell_) say(name_ + " works again");
        tries_ = 0;
        told_ = fell_ = false;
    }

    // Its end has a cause outside it that is over, or that this program ends it for: no try of its own is spent on that.
    void anew() {
        tries_ = 0;
        told_ = false;
        next_ = std::min(next_, since_ + SEC);
    }

    // It is alive and does not work: that is no minute that held.
    void idle(std::int64_t now) { since_ = now; }

    void give_up() {
        if (!told_) say(name_ + ": the tries are spent, it stays as it is");
        told_ = true;
    }


private:
    const Docker* docker_;
    std::string id_, name_, born_;
    int pid_ = 0, tries_ = 0;
    bool told_ = false, killed_ = false, fell_ = false;     // fell_: it ended without this program, and has not held for a minute since
    std::int64_t next_ = 0, since_ = 0, token_ = 0, ends_ = 0;
};

// Whether a writer takes the frames that come: its processes are scheduled while the interface counts frames.
class Work {
public:
    explicit Work(const std::string& can) : counter_("/sys/class/net/" + can + "/statistics/rx_packets") {}

    void anew(std::int64_t now) {
        pids_.clear();
        frames_ = switches_ = -1;
        moved_ = now;
        looked_ = now;
    }

    bool stands(int root, std::int64_t now) {
        if (now - looked_ < LOOK_NS) return false;
        looked_ = now;
        const long long frames = std::atoll(text_of(counter_).c_str());
        const long long switches = switches_of(root);
        const bool came = frames != frames_;
        frames_ = frames;
        if (switches != switches_ || !came) {               // no frames: nothing to do for it, and nothing waits
            switches_ = switches;
            moved_ = now;
        }
        return now - moved_ > STANDS_NS;
    }

private:
    // The context switches of every thread of `root` and what it started: the provider's image runs its program as a child.
    long long switches_of(int root) {
        const bool whole = std::none_of(pids_.begin(), pids_.end(), [](int pid) { return stat_of(pid).empty(); });
        if (pids_.empty() || !whole) family(root);
        long long sum = 0;
        for (const int pid : pids_) {
            const std::string at = "/proc/" + std::to_string(pid) + "/task";
            for (const std::string& tid : names(at)) {
                std::istringstream s(text_of(at + "/" + tid + "/status"));
                for (std::string line; std::getline(s, line);) {
                    const std::size_t c = line.find("ctxt_switches:");
                    if (c != std::string::npos) sum += std::atoll(line.c_str() + c + 14);
                }
            }
        }
        return sum;
    }

    void family(int root) {
        std::multimap<int, int> children;
        for (const std::string& n : names("/proc")) {
            const std::vector<std::string> s = stat_of(std::atoi(n.c_str()));
            if (s.size() > 1) children.emplace(std::atoi(s[1].c_str()), std::atoi(n.c_str()));
        }
        pids_ = {root};
        for (std::size_t i = 0; i < pids_.size(); ++i) {
            const auto of = children.equal_range(pids_[i]);
            std::vector<int> found;
            for (auto c = of.first; c != of.second; ++c) found.push_back(c->second);
            pids_.insert(pids_.end(), found.begin(), found.end());
        }
    }

    static std::vector<std::string> names(const std::string& dir) {
        std::vector<std::string> out;
        DIR* d = opendir(dir.c_str());
        if (d == nullptr) return out;
        while (const dirent* e = readdir(d))
            if (e->d_name[0] >= '1' && e->d_name[0] <= '9') out.push_back(e->d_name);
        closedir(d);
        return out;
    }

    std::string counter_;
    std::vector<int> pids_;
    long long frames_ = -1, switches_ = -1;
    std::int64_t moved_ = 0, looked_ = 0;
};

struct Args {
    std::string run, can, auth, renew;
    int port = 0;
    std::vector<std::string> after;
};

bool parse(const std::vector<std::string>& a, Args& out) {
    const std::string loopback = "127.0.0.1:";
    for (std::size_t i = 0; i < a.size(); i += 2) {
        if (i + 1 >= a.size() || a[i + 1].empty()) return false;
        const std::string& v = a[i + 1];
        if (a[i] == "--after-start") {
            out.after.assign(a.begin() + static_cast<std::ptrdiff_t>(i) + 1, a.end());
            break;
        }
        if (a[i] == "--run" && out.run.empty()) out.run = v;
        else if (a[i] == "--can" && out.can.empty() && v.find('/') == std::string::npos) out.can = v;
        else if (a[i] == "--auth" && out.auth.empty() && v[0] == '/') out.auth = v;
        else if (a[i] == "--renew" && out.renew.empty() && v[0] == '/') out.renew = v;
        else if (a[i] == "--databroker" && out.port == 0 && v.compare(0, loopback.size(), loopback) == 0) {
            const std::string p = v.substr(loopback.size());
            if (p.empty() || p.size() > 5 || p.find_first_not_of("0123456789") != std::string::npos) return false;
            out.port = std::atoi(p.c_str());
            if (out.port < 1 || out.port > 65535) return false;
        } else return false;
    }
    return !out.run.empty() && !out.can.empty() && out.port != 0 && (out.renew.empty() || !out.auth.empty());
}

std::string on_path(const std::string& name) {
    const char* path = std::getenv("PATH");
    std::istringstream dirs(path != nullptr ? path : "");
    for (std::string d; std::getline(dirs, d, ':');)
        if (!d.empty() && d[0] == '/' && access((d + "/" + name).c_str(), X_OK) == 0) return d + "/" + name;
    return "";
}

constexpr char SPARE[] = "-can-provider-next";              // stack.py's name for the second CAN provider

class Keeper {
public:
    Keeper(const Args& a, const Docker& docker) : a_(a), docker_(docker), link_(a.port, a.auth.empty() ? "" : a.auth + "/broker/tls.pem"), work_(a.can), bus_(a.can),
          frames_("/sys/class/net/" + a.can + "/statistics/rx_packets") {
        if (!a.renew.empty()) tokens_ = std::make_unique<sdv::keeper::Tokens>(a.auth, on_path("python3"), a.renew);
    }

    int loop() {
        const auto r = docker_.ask({"ps", "-a", "--no-trunc", "--filter", "label=sdv.stack.run=" + a_.run, "--format", "{{.ID}} {{.Names}}"});
        if (!Docker::good(r)) return say("Docker gives no answer"), 1;
        // The databroker first. The lamp's stand-in before the values, so that an app that asks for the light is heard.
        for (const char* part : {"-databroker", "-mock-provider", "-can-provider", "-witness"}) {
            std::istringstream lines(r.out);
            for (std::string id, name; lines >> id >> name;)
                if (name.find(part) != std::string::npos) parts_.emplace_back(docker_, id, name);
        }
        if (parts_.empty() || parts_[0].name().find("-databroker") == std::string::npos) return say("this run has no databroker"), 1;
        std::int64_t last = answered_ = sdv::clock::mono_ns();
        work_.anew(last);
        bus_.begin();
        bus_up_ = bus_.there();
        if (bus_up_) bus_was_ = bus_.opened_ns();
        if (!bus_up_) say("the CAN interface is missing or down");
        say("watches " + std::to_string(parts_.size()) + " containers");
        for (std::size_t i = 1; i < parts_.size(); ++i)
            if (parts_[i].name().find("-can-provider") != std::string::npos) (ends_with(parts_[i].name(), SPARE) ? spare_ : writer_) = i;
        if (writer_ == 0) std::swap(writer_, spare_);       // the second one alone is left
        if (tokens_ != nullptr) who_writes();
        // An outage this program did not see, before it began: a CAN provider that is older than the databroker kept values over it.
        Kept* w = writer();
        if (w != nullptr && w->alive() && broker().alive() && w->older_than(broker())) {
            say("the CAN provider is older than the databroker");
            end(*w);
        }
        while (g_stop == 0) {
            const std::int64_t now = sdv::clock::mono_ns();
            if (now - last > OWN_PAUSE_NS) {                // held itself, or busy with Docker: what it missed is no silence of others
                answered_ = std::max(answered_, now);
                work_.anew(now);
            }
            last = now;
            link_.poll(now);
            if (link_.answered_ns() > 0) answered_ = std::max(answered_, link_.answered_ns());
            if (up_ ? !watch(now) : !bring_back(now)) return 1;
            if (tokens_ != nullptr) {
                const std::string said = tokens_->poll(now, sdv::clock::wall_ns());
                if (!said.empty()) say(said);
            }
            sdv::clock::sleep_ns(TICK_NS);
        }
        return 0;
    }

private:
    Kept& broker() { return parts_[0]; }

    Kept* writer() { return writer_ != 0 ? &parts_[writer_] : nullptr; }
    Kept* spare() { return spare_ != 0 ? &parts_[spare_] : nullptr; }

    // What Docker is asked about the spare one. A container that does not run may be removed by anyone who tidies up (`docker container
    // prune`): that is a stack without a spare, not a stack that was taken down.
    template <class Ask>
    void with_spare(Ask ask) {
        try {
            ask(*spare());
        } catch (const Removed&) {
            say(spare()->name() + " was removed: the CAN provider is started again for each new token");
            gone_ = spare_;
            spare_ = 0;
            began_ = 0;
        }
    }

    static bool ends_with(const std::string& s, const std::string& end) {
        return s.size() >= end.size() && s.compare(s.size() - end.size(), end.size(), end) == 0;
    }

    // At this program's start: which of the two CAN providers writes, and which token each container has. One that began less than a
    // second after its token was made counts as older: it is started again, or another takes its place, once for nothing.
    void who_writes() {
        const std::int64_t ends = tokens_->end(), stamp = tokens_->stamp();
        for (Kept& k : parts_)
            if (k.alive() && began_ns(k.pid()) > stamp + SEC) k.token(stamp, ends);
        if (writer() == nullptr || spare() == nullptr || !spare()->alive()) return;
        if (!writer()->alive() || spare()->token() == stamp) std::swap(writer_, spare_);
        if (spare()->alive()) with_spare([](Kept& s) { s.kill(); });          // this program ended between the two
    }

    // The CAN provider reads its token once. When that is no longer the one in its file, the spare one is started beside it, and the
    // first is ended when the second has passed values on for TOGETHER_NS: nobody is without values meanwhile. The databroker gets each
    // value twice then, and may get the older one last once more.
    // With no spare one, or none that came to work before the first one's token ends, the first is ended and watch() starts it again with
    // the new token: a gap of one start. A CAN provider whose token has ended runs on, and the databroker takes nothing from it.
    void hand_over(std::int64_t now) {
        Kept *w = writer(), *s = spare();
        if (w == nullptr) return;
        if (began_ == 0) {
            const std::int64_t ends = tokens_->end(), stamp = tokens_->stamp();
            if (stamp == 0 || w->token() == stamp || !w->alive() || !may_write()) return;
            const std::int64_t left = w->token_ends() * SEC - sdv::clock::wall_ns();
            const bool failed = handover_wait_ > SEC;
            if (s == nullptr || (w->token_ends() != 0 && left <= 0) || (failed && left < READY_NS)) {
                say("the CAN provider holds an older token" + std::string(s == nullptr ? " and there is no second one" : ", which ends") +
                    ": it is started again with the new one");
                end(*w);
                next_handover_ = 0;
                handover_wait_ = SEC;
                return;
            }
            if (now < next_handover_) return;
            say("the CAN provider holds an older token: " + s->name() + " takes its place");
            s->anew();
            s->token(stamp, ends);
            began_ = now;
            passes_ = 0;
            log_from_ = sdv::clock::wall_ns();
            with_spare([&](Kept& k) { k.start(now, a_.after); });
            return;
        }
        if (!w->alive()) return take_over("the CAN provider has ended meanwhile");
        if (!s->alive() || now - began_ > READY_NS || !may_write()) return drop_spare(now, "the CAN provider stays with its older token");
        if (now - looked_ < LOOK_NS) return;
        looked_ = now;
        if (passes_ == 0) {
            const std::string log = s->log(log_from_);
            const long long frames = std::atoll(text_of(frames_).c_str());
            if (log.find("Starting to process CAN signals") == std::string::npos) {
                quiet_from_ = frames;
                return;
            }
            // it counts its writes at 1, 2, 4, 8 ...; on a bus without frames there is nothing to pass on, and no gap to make
            if (log.find("sent to kuksa.val so far: 8,") != std::string::npos || (frames == quiet_from_ && now - began_ > READY_NS / 2)) passes_ = now;
            return;
        }
        if (now - passes_ > TOGETHER_NS) take_over(s->name() + " passes the values on");
    }

    // The lamp's stand-in and the witness each hold a stream, which the databroker ends with the token it was opened with, and they end
    // with it. Each is ended here before that, once the CAN provider has the new token, and watch() starts it again.
    void renew_streams() {
        const std::int64_t stamp = tokens_->stamp();
        const Kept* w = writer();
        if (stamp == 0 || began_ != 0 || (w != nullptr && w->alive() && w->token() != stamp)) return;
        for (std::size_t i = 1; i < parts_.size(); ++i) {
            Kept& k = parts_[i];
            if (i == writer_ || i == spare_ || i == gone_ || !k.alive() || k.token() == stamp) continue;
            say(k.name() + " holds a stream of an older token: it is started again");
            end(k);
        }
    }

    void take_over(const std::string& why) {
        say(why);
        std::swap(writer_, spare_);
        if (spare()->alive()) with_spare([](Kept& s) { s.kill(); });
        work_.anew(sdv::clock::mono_ns());
        began_ = 0;
        handover_wait_ = SEC;
    }

    void drop_spare(std::int64_t now, const std::string& why) {
        if (began_ == 0) return;
        say(why);
        if (spare()->alive()) with_spare([](Kept& s) { s.kill(); });
        began_ = 0;
        next_handover_ = now + handover_wait_;
        handover_wait_ = std::min(HANDOVER_WAIT_MAX_NS, 2 * handover_wait_);
    }

    // The CAN provider may run: the interface has not gone away, and carries no more than it can pass on.
    bool may_write() const { return (bus_.there() || bus_was_ == 0) && !flood_; }

    // A CAN provider whose socket went with the interface hears nothing more, and one that got more frames than it can pass on gives old
    // ones for minutes: both are killed, and started again when the interface is back, or calm.
    void look_at_bus(Kept* w) {
        const bool was = w != nullptr && w->alive();
        judge_bus(w);
        // the other one heard the same bus, by a socket that is gone or behind as well
        if (was && !w->alive()) drop_spare(sdv::clock::mono_ns(), "the spare CAN provider goes with it");
    }

    void judge_bus(Kept* w) {
        const bool there = bus_.there(), anew = there && bus_.opened_ns() != bus_was_;
        if (!there && bus_up_) say("the CAN interface is missing or down");
        if (anew) say("the CAN interface is up again");
        bus_up_ = there;
        if (there) bus_was_ = bus_.opened_ns();
        if (flood_ && bus_.calm()) {
            flood_ = false;
            bus_.forget();
            say("the CAN interface is calm again");
        } else if (!flood_ && bus_.too_many()) {
            flood_ = true;
            bus_.measure();
            say("more frames come than the CAN provider can pass on");
            if (w != nullptr && w->alive()) end(*w);
        }
        if (anew && w != nullptr) end(*w);
    }

    // For a cause that is not its own, so it may be started again whatever it has behind it.
    static void end(Kept& k) {
        if (k.alive()) k.kill();
        k.anew();
    }

    // While the databroker answers: the others, each started again when it has ended.
    bool watch(std::int64_t now) {
        if (!broker().alive() || now - answered_ > STANDS_NS) {
            say(broker().alive() ? "the databroker stands still" : "the databroker has ended");
            up_ = false;
            away_ = lived_ = now;
            held_ = false;
            Kept* w = writer();
            if (w != nullptr && w->alive()) end(*w);        // it keeps every value for the databroker's return
            drop_spare(now, "the spare CAN provider goes with it");
            return true;
        }
        if (now - back_ > SETTLED_NS) returns_ = 0;
        look_at_bus(writer());
        for (std::size_t i = 1; i < parts_.size(); ++i) {
            Kept& k = parts_[i];
            if (i == spare_ || i == gone_ || (i == writer_ && began_ != 0)) continue;          // hand_over's
            k.settle(now);
            if (k.alive() || (&k == writer() && !may_write())) continue;
            if (k.spent()) {
                k.give_up();
            } else {
                const std::int64_t ends = tokens_ != nullptr ? tokens_->end() : 0, stamp = tokens_ != nullptr ? tokens_->stamp() : 0;
                if (!k.start(now, a_.after)) continue;
                k.token(stamp, ends);
                if (&k == writer()) work_.anew(sdv::clock::mono_ns());
                return true;                                // the databroker is looked at between two starts
            }
        }
        Kept* w = writer();
        if (w != nullptr && w->alive() && work_.stands(w->pid(), now)) {
            w->idle(now);
            if (w->spent()) return w->give_up(), true;      // killed, it could not be started again
            say("the CAN provider stands still while frames come");
            w->kill();
            work_.anew(sdv::clock::mono_ns());
        }
        if (tokens_ != nullptr) {
            hand_over(now);
            renew_streams();
        }
        return true;
    }

    // While it does not. False when the tries are spent.
    bool bring_back(std::int64_t now) {
        if (link_.answered_ns() > away_ && broker().alive()) {
            say("the databroker answers");
            up_ = true;
            back_ = now;
            // that outage is over; how often this may be so within a minute of the last return is bounded by RETURNS
            if (broker().tried()) ++returns_;
            for (Kept& k : parts_) k.anew();
            return true;
        }
        const bool late = now - std::max(away_, broker().since()) > REPLACE_NS;
        if (broker().alive() && broker().since() < away_) lived_ = now;          // a start of this outage holds no port by its end
        if (broker().alive() && !late) return true;
        if (returns_ >= RETURNS) return say("the tries are spent: the databroker ended within a minute of each of its last " + std::to_string(RETURNS) + " returns"), false;
        if (broker().spent() && (late || now >= broker().since() + WAIT_MAX_NS)) return say("the tries are spent: the databroker does not come back"), false;
        if (broker().alive()) return broker().kill(), true;
        if (now - lived_ < CLOSING_NS && !sdv::keeper::port_free(a_.port)) {          // a start would fail for that alone: no try is spent on it
            if (!held_) say("the databroker's port is still held: it is started when it is free, or after a minute");
            held_ = true;
            return true;
        }
        broker().start(now, a_.after);
        return true;
    }

    Args a_;
    const Docker& docker_;
    std::vector<Kept> parts_;
    sdv::keeper::Link link_;
    Work work_;
    sdv::keeper::Bus bus_;
    std::string frames_;                                    // the interface's count of frames
    std::unique_ptr<sdv::keeper::Tokens> tokens_;
    std::size_t writer_ = 0, spare_ = 0;                    // the CAN provider that writes and the one that waits, in parts_; 0 for none
    std::size_t gone_ = 0;                                  // the spare one that was removed
    // The handover from the one to the other: when it began (0: none is on), since when the new one passes values on, ...
    std::int64_t began_ = 0, passes_ = 0, looked_ = 0, log_from_ = 0, next_handover_ = 0, handover_wait_ = SEC;
    long long quiet_from_ = 0;
    bool up_ = true, bus_up_ = false, flood_ = false, held_ = false;      // held_: said that the port is, in this outage
    int returns_ = 0;                                       // of the databroker, since it last held for a minute
    std::int64_t answered_ = 0, away_ = 0, lived_ = 0, back_ = 0, bus_was_ = 0;          // lived_: when the databroker of before the outage last ran
};

}  // namespace

int main(int argc, char** argv) {
    const std::vector<std::string> args(argv + 1, argv + argc);
    if (args.size() == 1 && args[0] == "--sources") {
        std::printf("%s\n", SDVCPP_SOURCES);
        return 0;
    }
    sdv::run::keep_child_ends();
    sdv::clock::init();
    Args a;
    if (!parse(args, a) || (!a.after.empty() && a.after[0][0] != '/')) {
        std::fprintf(stderr, "usage: sdv-stack-keeper --run LABEL --databroker 127.0.0.1:PORT --can IFACE [--auth /DIR [--renew /TOOL]] [--after-start /PROGRAM [ARG...]]\n");
        return 2;
    }
    struct sigaction sa{};
    sa.sa_handler = on_signal;
    sigaction(SIGTERM, &sa, nullptr);
    sigaction(SIGINT, &sa, nullptr);
    const std::string docker = on_path("docker");
    if (docker.empty()) return say("docker is not on PATH"), 1;
    try {
        const Docker d(docker);
        return Keeper(a, d).loop();
    } catch (const Removed&) {
        say("the stack's containers were removed");
        return 0;
    } catch (const std::runtime_error& e) {
        return say(e.what()), 1;
    }
}
