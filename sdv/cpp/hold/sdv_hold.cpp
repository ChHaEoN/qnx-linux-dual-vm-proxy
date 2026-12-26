// sdv_hold.cpp -- sdv-hold: a stand-in for the vehicle's drive interlock, and the way its word takes to a guest (sdv/cpp/hold).
// README.md has the rules.
//
//     sdv-hold vehicle [--databroker 127.0.0.1:PORT] [--file F --requests DIR] [--listen IPV4:PORT --peer IPV4 --key F]
//     sdv-hold guest --vehicle IPV4:PORT --key F --file F --requests DIR
//     sdv-hold --sources
//
// VEHICLE is started by the car's adapter: the car's lines come on stdin, and a line for the car goes to stdout at every tick:
// {"hold":<bool>,"state":<name>,"release_in_s":<int or null>}. The car keeps a hold for HOLD_KEPT_NS after the last of these lines. It reads the engagement
// from the databroker and publishes the park lock and the parking brake there, once for each of the car's lines, and before them that
// both are simulated: a databroker that does not take that word gets neither value. A value that is not known is not published, so it grows
// old. With --file it writes the word for an ota-lite on this host, whose requests are in DIR;
// with --listen it answers a guest at --peer. GUEST carries the ota-lite's request out and the word in.
//
// stderr carries the changes and refusals, with no address and no path. Exit status: 0 at stdin's end or on a signal, 1 a part
// that cannot be opened, 2 a command line not of the forms above.
#include <arpa/inet.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <poll.h>
#include <sys/socket.h>
#include <unistd.h>

#include <cerrno>
#include <csignal>
#include <cstdint>
#include <cstdio>
#include <map>
#include <memory>
#include <optional>
#include <string>
#include <vector>

#include "hold_core.hpp"
#include "hold_link.hpp"
#include "sdvcpp/clock.hpp"
#include "sdvcpp/json.hpp"
#include "sdvcpp/kuksa.hpp"

#ifndef SDVCPP_SOURCES
#error "SDVCPP_SOURCES names the sources digest (build_image.py passes it)"
#endif

namespace {

namespace hold = sdv::hold;
using sdv::json::Value;

const char* const USAGE =
    "usage: sdv-hold vehicle [--databroker 127.0.0.1:PORT] [--file F --requests DIR] [--listen IPV4:PORT --peer IPV4 --key F]\n"
    "       sdv-hold guest --vehicle IPV4:PORT --key F --file F --requests DIR\n";
const char* const P_PARK = "Vehicle.Powertrain.Transmission.IsParkLockEngaged";
const char* const P_BRAKE = "Vehicle.Chassis.ParkingBrake.IsEngaged";
const char* const P_ENGAGEMENT = "Vehicle.DualVm.DriveState.Engagement";
const char* const P_SOURCE = "Vehicle.DualVm.ParkState.Source"; // sdv/vss/drive-state.json
const char* const SOURCE = "simulated";                        // every car of this program is one
constexpr double CALL_TIMEOUT_S = 0.05;
constexpr int ASK_EVERY_TICKS = 5, END_TOLD_TICKS = 5;
constexpr int DATAGRAMS_A_PASS = 16;                           // design: right ones and wrong ones, so that a flood delays no tick
constexpr std::int64_t SILENCE_NS = hold::SEC;                 // design: the guest's side takes its word back after this without an answer
constexpr std::int64_t FOREIGN_SAID_NS = 60 * hold::SEC;           // design: a datagram of another sender is said this often at most

volatile std::sig_atomic_t g_stop = 0;
void on_signal(int) { g_stop = 1; }

struct Refused {
    int status;
    std::string why;
};

void say(const std::string& line) { std::fprintf(stderr, "sdv-hold: %s\n", line.c_str()); }

using Options = std::map<std::string, std::string>;

Options options_of(const std::vector<std::string>& args, const std::vector<std::string>& known) {
    Options out;
    for (std::size_t i = 1; i < args.size(); i += 2) {
        bool ok = i + 1 < args.size() && !args[i + 1].empty() && out.count(args[i]) == 0, named = false;
        for (const std::string& k : known) named = named || k == args[i];
        if (!ok || !named) throw Refused{2, "an unknown, repeated or unfinished option"};
        out[args[i]] = args[i + 1];
    }
    return out;
}

sockaddr_in address_of(const std::string& text, bool with_port, const char* option) {
    sockaddr_in a{};
    a.sin_family = AF_INET;
    const std::size_t colon = with_port ? text.rfind(':') : text.size();
    const std::string port = colon == std::string::npos || !with_port ? "" : text.substr(colon + 1);
    const bool port_ok = !with_port || (!port.empty() && port.size() <= 5 && port[0] != '0' &&
                                        port.find_first_not_of("0123456789") == std::string::npos && std::stoi(port) <= 65535);
    if (colon == std::string::npos || !port_ok || ::inet_pton(AF_INET, text.substr(0, colon).c_str(), &a.sin_addr) != 1 ||
        a.sin_addr.s_addr == htonl(INADDR_ANY))
        throw Refused{2, std::string(option) + " is not an IPv4 literal" + (with_port ? " and a port" : "")};
    if (with_port) a.sin_port = htons(static_cast<std::uint16_t>(std::stoi(port)));
    return a;
}

class Socket {
public:
    Socket() : fd_(::socket(AF_INET, SOCK_DGRAM | SOCK_CLOEXEC | SOCK_NONBLOCK, 0)) {
        if (fd_ < 0) throw Refused{1, "no socket"};
    }
    ~Socket() { ::close(fd_); }
    Socket(const Socket&) = delete;
    Socket& operator=(const Socket&) = delete;
    int fd() const { return fd_; }
    bool receive(std::string& out, sockaddr_in& from) const {
        char buf[hold::DATAGRAM_MAX + 1];
        socklen_t n = sizeof from;
        for (;;) {
            const ssize_t got = ::recvfrom(fd_, buf, sizeof buf, 0, reinterpret_cast<sockaddr*>(&from), &n);
            if (got < 0 && errno == EINTR) continue;
            if (got < 0 && errno == ECONNREFUSED) {                                    // the other side is not there yet: as an empty one
                out.clear();
                from = sockaddr_in{};
                return true;
            }
            if (got < 0) return false;
            out.assign(buf, static_cast<std::size_t>(got));
            return true;
        }
    }
    void send(const std::string& d, const sockaddr_in& to) const {                      // one that is lost is sent again at the next
        (void)::sendto(fd_, d.data(), d.size(), 0, reinterpret_cast<const sockaddr*>(&to), sizeof to);
    }

private:
    int fd_;
};

std::string key_from(const Options& o) {
    std::string why;
    const std::string key = hold::key_of(o.at("--key"), why);
    if (key.empty()) throw Refused{1, why};
    return key;
}

// The word's file: one that an earlier start left is taken away at the start, and its own at the end. A killed one's grows old by
// both clocks.
class WordFile {
public:
    explicit WordFile(const std::string& path) : path_(path), boot_(hold::boot_id()) {
        if (boot_.empty()) throw Refused{1, "the kernel's start has no id"};
        if (::unlink(path_.c_str()) != 0 && errno != ENOENT) throw Refused{1, "an earlier word's file cannot be taken away"};
    }
    ~WordFile() {
        if (wrote_) ::unlink(path_.c_str());
    }
    WordFile(const WordFile&) = delete;
    WordFile& operator=(const WordFile&) = delete;
    void write(std::int64_t t, bool parked, bool inhibited) {                          // `t` by the monotonic clock
        const std::int64_t old = sdv::clock::mono_ns() - t;
        const bool ok = hold::write_word(path_, sdv::clock::wall_ns() - old, t, boot_, parked, inhibited);
        if (!ok && !bad_) say("the word's file cannot be written");
        bad_ = !ok;
        wrote_ = wrote_ || ok;
    }

private:
    const std::string path_, boot_;
    bool wrote_ = false, bad_ = false;
};

// The next tick, or the first datagram or line before it.
void wait_until(std::int64_t due, std::vector<pollfd> fds) {
    const std::int64_t now = sdv::clock::mono_ns();
    if (now < due) (void)::poll(fds.data(), fds.size(), static_cast<int>((due - now + 999999) / 1000000));
}

// --- the vehicle's side ----------------------------------------------------------------------------------------------------

class Databroker {
public:
    explicit Databroker(const std::string& target) : target_(target), client_(new sdv::kuksa::Client(target)) {}

    void engagement(hold::Hold& h) {
        sdv::kuksa::Datapoint dp;
        if (!done(client_->get_value(P_ENGAGEMENT, CALL_TIMEOUT_S, dp))) return;
        const std::int64_t mono = sdv::clock::mono_ns(), wall = sdv::clock::wall_ns();        // after the call: the value may be younger than it
        using K = sdv::kuksa::Value::Kind;
        const bool number = dp.value.kind == K::Uint32 || dp.value.kind == K::Uint64;
        const std::int64_t age = wall - dp.ts_ns;
        if (number && dp.has_ts && age >= 0 && age <= hold::VALUE_MAX_AGE_NS) h.engagement(static_cast<std::int64_t>(dp.value.u), mono - age);
        else h.engagement(std::nullopt, mono);
    }
    // The two values, never without the word that they are simulated. The databroker gives each write the time it arrived, so a line of
    // the car is written once: written again it would look new.
    void park(const hold::Car& car) {
        if (car.t == written_ || (!car.park && !car.brake)) return;
        written_ = car.t;
        sdv::kuksa::Value source;
        source.kind = sdv::kuksa::Value::Kind::String;
        source.s = SOURCE;
        const bool marked = client_->publish_value(P_SOURCE, source, nullptr, CALL_TIMEOUT_S).ok();
        if (marked != marked_) say(marked ? "the car's park values are written, marked as simulated"
                                          : "the databroker does not take the word that the park values are simulated: they are not written");
        marked_ = marked;
        if (!marked) return;
        publish(P_PARK, car.park);
        publish(P_BRAKE, car.brake);
    }

private:
    void publish(const char* path, std::optional<bool> v) {
        if (!v) return;
        sdv::kuksa::Value x;
        x.kind = sdv::kuksa::Value::Kind::Bool;
        x.b = *v;
        done(client_->publish_value(path, x, nullptr, CALL_TIMEOUT_S));
    }
    bool done(const sdv::kuksa::Status& s) {
        if (s.ok() == bad_) say(s.ok() ? "the databroker answers" : "the databroker: " + s.message);
        bad_ = !s.ok();
        if (bad_) client_.reset(new sdv::kuksa::Client(target_));
        return s.ok();
    }
    const std::string target_;
    std::unique_ptr<sdv::kuksa::Client> client_;
    bool bad_ = false;
    std::optional<bool> marked_;
    std::optional<std::int64_t> written_;       // the time of the line last written
};

// What stdin holds now. False once it has ended. A line that is not of the form is lost, as one that never came.
bool read_car(std::string& rest, hold::Hold& h, std::optional<hold::Car>& last, bool& bad) {
    for (;;) {
        pollfd p{STDIN_FILENO, POLLIN, 0};
        const int ready = ::poll(&p, 1, 0);
        if (ready == 0 || (ready < 0 && errno == EINTR)) return true;
        char buf[4096];
        const ssize_t n = ready < 0 ? -1 : ::read(STDIN_FILENO, buf, sizeof buf);
        if (n < 0 && (errno == EINTR || errno == EAGAIN)) return true;
        if (n <= 0) return false;
        rest.append(buf, static_cast<std::size_t>(n));
        std::size_t from = 0;
        for (std::size_t end; (end = rest.find('\n', from)) != std::string::npos; from = end + 1) {
            const std::string line = rest.substr(from, end - from);
            const auto car = hold::car_of(line);
            const auto controls = car ? std::nullopt : hold::controls_of(line);
            const std::int64_t now = sdv::clock::mono_ns();
            if (car && car->t <= now) {
                h.car(*car);
                last = car;
            } else if (controls && controls->t <= now) {
                h.controls(*controls);
            } else if (!bad) {
                bad = true;
                say("a line of the car is not of the form, or from the future: left out");
            }
        }
        rest.erase(0, from);
        if (rest.size() > hold::LINE_MAX_BYTES) rest.clear();
    }
}

void command(bool on, const char* state, int release_in_s) {
    Value v = Value::object();
    v.set("hold", Value::boolean(on));
    v.set("state", Value::string(state));
    v.set("release_in_s", release_in_s < 0 ? Value::null() : Value::integer(release_in_s));
    std::printf("%s\n", sdv::json::dump(v).c_str());
    std::fflush(stdout);
}

int vehicle(const std::vector<std::string>& args) {
    const Options o = options_of(args, {"--databroker", "--file", "--requests", "--listen", "--peer", "--key"});
    const std::string target = o.count("--databroker") != 0 ? o.at("--databroker") : "127.0.0.1:55555";
    if (!sdv::kuksa::token_target_ok(target)) throw Refused{2, "--databroker is not on loopback"};
    const std::string no_token = sdv::kuksa::token_problem(target);
    if (!no_token.empty()) throw Refused{2, no_token};
    if (o.count("--file") != o.count("--requests")) throw Refused{2, "--file and --requests go together"};
    if (o.count("--listen") != o.count("--peer") || o.count("--listen") != o.count("--key"))
        throw Refused{2, "--listen, --peer and --key go together"};
    if (o.count("--file") + o.count("--listen") == 0) throw Refused{2, "no reader of the word: --file, --listen or both"};

    std::unique_ptr<Socket> socket;
    std::unique_ptr<WordFile> file;
    std::string key;
    sockaddr_in peer{};
    if (o.count("--listen") != 0) {
        const sockaddr_in here = address_of(o.at("--listen"), true, "--listen");
        peer = address_of(o.at("--peer"), false, "--peer");
        key = key_from(o);
        socket.reset(new Socket());
        if (::bind(socket->fd(), reinterpret_cast<const sockaddr*>(&here), sizeof here) != 0) throw Refused{1, "--listen cannot be bound"};
    }
    if (o.count("--file") != 0) file.reset(new WordFile(o.at("--file")));

    sdv::clock::init();
    hold::Hold h;
    hold::Vehicle link(hold::random_hex(), sdv::clock::mono_ns());
    if (link.current().empty()) throw Refused{1, "no random number"};
    Databroker databroker(target);
    std::optional<hold::Car> car;
    std::optional<sockaddr_in> guest;                          // where its last ask that counted came from
    std::string rest, ask;
    std::int64_t n = 0;
    bool bad = false, local = false, open = true;
    int end_told = END_TOLD_TICKS;
    std::int64_t foreign_said = 0;
    hold::Word w, told;
    w.t = sdv::clock::mono_ns();
    const auto reply = [&](const std::string& to_ask, const sockaddr_in& to, const hold::Word& word, std::int64_t now) {
        hold::Reply r;
        r.ask = to_ask;
        r.n = ++n;
        r.next = link.current();
        r.parked = word.parked;
        r.inhibited = word.inhibited;
        r.age_ms = (now - word.t + 999999) / 1000000;
        socket->send(hold::seal(key, r), to);
    };
    say("start: a stand-in for the vehicle's interlock");
    for (std::int64_t tick = sdv::clock::mono_ns(); g_stop == 0 && open;) {
        std::vector<pollfd> fds{{STDIN_FILENO, POLLIN, 0}};
        if (socket) fds.push_back({socket->fd(), POLLIN, 0});
        wait_until(tick, fds);
        open = read_car(rest, h, car, bad);
        std::int64_t now = sdv::clock::mono_ns();
        const bool due = now >= tick;
        if (due) {
            tick = now + hold::TICK_NS;
            databroker.engagement(h);
            if (car && now - car->t <= hold::VALUE_MAX_AGE_NS) databroker.park(*car);
            if (file) {
                const bool asks = hold::drive_requested(o.at("--requests") + "/drive-request.json", sdv::clock::wall_ns());
                if (asks || local) h.request(asks, now);
                local = asks;
            }
            now = sdv::clock::mono_ns();
        }
        if (!open || g_stop != 0) break;
        std::string d;
        sockaddr_in from{};
        std::vector<std::pair<std::string, sockaddr_in>> asks;
        for (int i = 0; socket && i < DATAGRAMS_A_PASS && socket->receive(d, from); ++i) {
            if (from.sin_addr.s_addr != peer.sin_addr.s_addr && from.sin_port != 0 && now >= foreign_said) {
                say("a datagram of another sender is refused");    // sdv-fault-watch reads this line; no address goes into it
                foreign_said = now + FOREIGN_SAID_NS;
            }
            const auto a = from.sin_addr.s_addr == peer.sin_addr.s_addr ? hold::open_ask(key, d) : std::nullopt;
            if (!a) continue;
            if (link.counts(*a, hold::random_hex(), now)) {
                if (!local) h.request(a->prevent, now);        // an ota-lite on this host that asks is not ended by the guest's
                guest = from;
                ask = a->ask;
            }
            asks.emplace_back(a->ask, from);
        }
        w = h.at(now);
        const bool changed = w.state != told.state || w.hold != told.hold;
        if (changed) say(std::string("state: ") + hold::state_name(w.state) + (w.hold ? ", hold" : ""));
        if (due || changed) command(w.hold, hold::state_name(w.state), w.release_in_s);
        if (file && (due || changed)) file->write(w.t, w.parked, w.inhibited);
        for (const auto& a : asks) reply(a.first, a.second, w, now);
        if ((told.inhibited && !w.inhibited) || (told.parked && !w.parked)) end_told = 0;      // the end of a word goes to the guest at once, and a few times over
        if (guest && end_told < END_TOLD_TICKS && (due || changed)) {
            ++end_told;
            reply(ask, *guest, w, now);
        }
        told = w;
    }
    hold::Word none;                                           // the end: nothing is held and nothing is known
    none.t = sdv::clock::mono_ns();
    if (!w.hold) command(false, "ended", -1);                  // a car that is held keeps that for HOLD_KEPT_NS: no word outlives it
    if (guest) reply(ask, *guest, none, none.t);
    say("end");
    return 0;
}

// --- the guest's side ------------------------------------------------------------------------------------------------------

int guest(const std::vector<std::string>& args) {
    const Options o = options_of(args, {"--vehicle", "--key", "--file", "--requests"});
    if (o.size() != 4) throw Refused{2, "--vehicle, --key, --file and --requests are required"};
    const sockaddr_in to = address_of(o.at("--vehicle"), true, "--vehicle");
    const std::string key = key_from(o);
    Socket socket;
    if (::connect(socket.fd(), reinterpret_cast<const sockaddr*>(&to), sizeof to) != 0) throw Refused{1, "--vehicle cannot be reached"};
    sdv::clock::init();
    WordFile file(o.at("--file"));
    hold::Guest link;
    bool parked = false, inhibited = false, asked = false;
    std::int64_t heard = sdv::clock::mono_ns();
    say("start: the word of the vehicle's side");
    for (std::int64_t tick = sdv::clock::mono_ns(), i = 0; g_stop == 0;) {
        wait_until(tick, {{socket.fd(), POLLIN, 0}});
        std::string d;
        sockaddr_in from{};
        for (int n = 0; n < DATAGRAMS_A_PASS && socket.receive(d, from); ++n) {
            const auto r = hold::open_reply(key, d);
            const auto t = r ? link.counts(*r) : std::nullopt;
            if (!t) continue;
            heard = sdv::clock::mono_ns();
            file.write(*t, r->parked, r->inhibited);
            if (r->parked != parked || r->inhibited != inhibited)
                say(std::string("word: ") + (r->parked ? "parked" : "not parked") + (r->inhibited ? ", cannot be driven" : ", can be driven"));
            parked = r->parked;
            inhibited = r->inhibited;
        }
        const std::int64_t now = sdv::clock::mono_ns();
        if ((parked || inhibited) && now - heard > SILENCE_NS) {
            parked = inhibited = false;
            file.write(now, false, false);
            say("word: taken back, the vehicle's side does not answer");
        }
        if (now < tick) continue;
        tick = now + hold::TICK_NS;
        const bool asks = hold::drive_requested(o.at("--requests") + "/drive-request.json", sdv::clock::wall_ns());
        if (i++ % ASK_EVERY_TICKS != 0 && asks == asked) continue;
        asked = asks;
        hold::Ask a;
        a.ask = hold::random_hex();
        a.seen = link.seen();
        a.prevent = asks;
        if (a.ask.empty()) continue;
        link.sent(a.ask, sdv::clock::mono_ns());
        socket.send(hold::seal(key, a), to);
    }
    say("end");
    return 0;
}

}  // namespace

int main(int argc, char** argv) {
    const std::vector<std::string> args(argv + 1, argv + argc);
    if (args.size() == 1 && args[0] == "--sources") {
        std::printf("%s\n", SDVCPP_SOURCES);
        return 0;
    }
    struct sigaction sa {};
    sa.sa_handler = on_signal;
    ::sigaction(SIGINT, &sa, nullptr);
    ::sigaction(SIGTERM, &sa, nullptr);
    ::signal(SIGPIPE, SIG_IGN);
    try {
        if (!args.empty() && args[0] == "vehicle") return vehicle(args);
        if (!args.empty() && args[0] == "guest") return guest(args);
        throw Refused{2, "vehicle or guest"};
    } catch (const Refused& e) {
        std::fprintf(stderr, "%ssdv-hold: %s\n", e.status == 2 ? USAGE : "", e.why.c_str());
        return e.status;
    }
}
