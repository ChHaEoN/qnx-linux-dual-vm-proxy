// sdv_scene_send.cpp -- sdv-scene-send: the QM feed's sender in replay form (sdv/cpp/scene; CL-Q2, sdv/cluster/QM-FEED.md).
//
//     sdv-scene-send --map-file F --pack P --recording R --bind A --to A [--to2 A] --utc-offset-min N
//     sdv-scene-send --sources        the digest of the sources it was built from
//
// It reads a recording (README.md, "The recording"), hands each message to scene_core at its time and sends one QCQ1
// datagram every 50 ms, from the start until the first tick at or after the last message's time. A tick the process
// missed is not made up for: it is counted and the next one is sent at its own time.
//
// --map-file is the lanelet2_map.osm Autoware runs on: the pack's map id must be the one this file gives, or nothing is
// sent. --bind and --to are IPv4 literals in loopback or RFC 1918, never a name; the port is 7194. Each destination has a
// socket of its own, connected, so it takes no datagram from anyone else. A send that fails is counted and never holds
// back the other destination; a socket that could not be opened is tried again at each tick.
//
// Exit status: 0 at the recording's end or on SIGINT or SIGTERM, after one line of counts on stdout; 1 a refusal, on
// stderr, before anything is sent; 2 a command line not of the form above. No line holds an address, a path or a value.
//
// THE TEST SEAM. SDV_SCENE_TEST_CLOCK (`synced` or `unsynced`) stands in for the kernel's word on the wall clock in the
// -test variant only (the one linked with the virtual clock).
#include <algorithm>
#include <arpa/inet.h>
#include <cerrno>
#include <csignal>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <functional>
#include <limits>
#include <map>
#include <netinet/in.h>
#include <optional>
#include <string>
#include <sys/socket.h>
#include <sys/timex.h>
#include <unistd.h>
#include <vector>

#include "scene_core.hpp"
#include "sdvcpp/clock.hpp"
#include "sdvcpp/fs.hpp"
#include "sdvcpp/json.hpp"
#include "sdvcpp/sha256.hpp"

#ifndef SDVCPP_SOURCES
#error "SDVCPP_SOURCES names the sources digest (build_image.py passes it)"
#endif

namespace {

namespace scene = sdv::scene;
using sdv::json::Value;

constexpr std::int64_t NS_PER_MS = 1000000, TICK_NS = 50 * NS_PER_MS;
constexpr std::int64_t RECORDING_MAX_MS = 86400000;                  // design: a day
constexpr std::int64_t SIM_MAX_MS = std::int64_t{1} << 42;            // design: safe in ns; a simulator's clock may be a date
constexpr std::size_t FILE_MAX_BYTES = std::size_t{256} << 20;       // design: the map file and the recording
constexpr std::size_t LINE_MAX_BYTES = std::size_t{4} << 20;         // design: one message
constexpr std::uint16_t PORT = 7194;
const char* const USAGE =
    "usage: sdv-scene-send --map-file F --pack P --recording R --bind A --to A [--to2 A] --utc-offset-min N [--began-ns T]\n";

volatile std::sig_atomic_t stop = 0;
void on_signal(int) { stop = 1; }

struct Refused {
    int status;
    std::string why;
};

// --- the recording ------------------------------------------------------------------------------------------------------

struct Event {
    std::int64_t at;                                     // ns from the start
    std::function<void(scene::Scene&, std::int64_t)> deliver;
};

struct Malformed {};

const Value& member(const Value& v, const char* key) {
    const Value* m = v.get(key);
    if (m == nullptr) throw Malformed{};
    return *m;
}
std::string str(const Value& v) {
    if (!v.is_string()) throw Malformed{};
    return v.s;
}
std::int64_t integer(const Value& v) {
    if (!v.is_int()) throw Malformed{};
    return v.i;
}
double num(const Value& v) {                             // JSON has no NaN and no infinity: they are written as words
    if (v.is_int()) return static_cast<double>(v.i);
    if (v.is_float()) return v.f;
    const std::string s = str(v);
    if (s == "nan") return std::numeric_limits<double>::quiet_NaN();
    if (s == "inf") return std::numeric_limits<double>::infinity();
    if (s == "-inf") return -std::numeric_limits<double>::infinity();
    throw Malformed{};
}
const std::vector<Value>& items(const Value& v) {
    if (!v.is_array()) throw Malformed{};
    return v.a;
}
std::vector<double> nums(const Value& v, std::size_t n) {
    std::vector<double> out;
    for (const Value& x : items(v)) out.push_back(num(x));
    if (out.size() != n) throw Malformed{};
    return out;
}
std::string unhex(const std::string& h) {
    if (h.empty() || h.size() % 2 != 0 || h.find_first_not_of("0123456789abcdef") != std::string::npos) throw Malformed{};
    std::string out;
    for (std::size_t i = 0; i < h.size(); i += 2) out += static_cast<char>(std::stoi(h.substr(i, 2), nullptr, 16));
    return out;
}

Event event_of(const Value& v) {
    if (!v.is_object()) throw Malformed{};
    const std::string type = str(member(v, "type"));
    const std::int64_t t = integer(member(v, "t"));
    if (t < 0 || t > RECORDING_MAX_MS) throw Malformed{};
    Event e{t * NS_PER_MS, nullptr};
    std::size_t keys = 2;                                // t and type; each kind adds its own, and nothing else may be there
    if (type == "pose") {
        scene::PoseMsg m{str(member(v, "frame")), num(member(v, "x")), num(member(v, "y")), num(member(v, "yaw")),
                         num(member(v, "speed")), num(member(v, "yaw_rate"))};
        keys += 6;
        e.deliver = [m](scene::Scene& s, std::int64_t at) { s.on_pose(at, m); };
    } else if (type == "route") {
        scene::RouteMsg m;
        m.frame = str(member(v, "frame"));
        m.key = unhex(str(member(v, "uuid")));
        for (const Value& x : items(member(v, "lanes"))) m.lanes.push_back(integer(x));
        if (m.lanes.size() > 4096) throw Malformed{};
        const std::vector<double> goal = nums(member(v, "goal"), 2);
        m.goal_x = goal[0];
        m.goal_y = goal[1];
        keys += 4;
        e.deliver = [m](scene::Scene& s, std::int64_t at) { s.on_route(at, m); };
    } else if (type == "route_state") {
        const std::int64_t state = integer(member(v, "state"));
        if (state < 0 || state > 255) throw Malformed{};
        keys += 1;
        e.deliver = [state](scene::Scene& s, std::int64_t at) { s.on_route_state(at, static_cast<int>(state)); };
    } else if (type == "path") {
        scene::PathMsg m;
        m.frame = str(member(v, "frame"));
        for (const Value& x : items(member(v, "points"))) {
            const std::vector<double> p = nums(x, 2);
            m.points.emplace_back(p[0], p[1]);
        }
        keys += 2;
        e.deliver = [m](scene::Scene& s, std::int64_t at) { s.on_path(at, m); };
    } else if (type == "objects") {
        scene::ObjectsMsg m;
        m.frame = str(member(v, "frame"));
        for (const Value& x : items(member(v, "objects"))) {
            const std::vector<double> o = nums(x, 7);
            m.items.push_back(scene::ObjectMsg{integer(x.a[0]), o[1], o[2], o[3], o[4], o[5], o[6]});
        }
        keys += 2;
        e.deliver = [m](scene::Scene& s, std::int64_t at) { s.on_objects(at, m); };
    } else if (type == "remaining") {
        const scene::RemainingMsg m{num(member(v, "distance")), num(member(v, "time"))};
        keys += 2;
        e.deliver = [m](scene::Scene& s, std::int64_t at) { s.on_remaining(at, m); };
    } else if (type == "clock") {
        const std::int64_t sim = integer(member(v, "sim"));
        if (sim < 0 || sim > SIM_MAX_MS) throw Malformed{};
        keys += 1;
        e.deliver = [sim](scene::Scene& s, std::int64_t at) { s.on_clock(at, sim * NS_PER_MS); };
    } else if (type == "drive") {                        // whose recording it is: sdv/vehicle compares it, nobody here
        if (unhex(str(member(v, "id"))).size() != 32) throw Malformed{};
        keys += 1;
        e.deliver = [](scene::Scene&, std::int64_t) {};
    } else if (type == "end") {
        e.deliver = [](scene::Scene&, std::int64_t) {};
    } else {
        throw Malformed{};
    }
    if (v.o.size() != keys) throw Malformed{};
    return e;
}

std::vector<Event> recording_of(const std::string& text) {
    sdv::json::Limits limits;
    limits.max_bytes = LINE_MAX_BYTES;
    std::vector<Event> out;
    for (std::size_t from = 0, n = 1; from < text.size(); ++n) {
        const std::size_t end = std::min(text.find('\n', from), text.size());
        Value v;
        std::string err;
        bool good = sdv::json::parse(text.substr(from, end - from), v, err, limits);
        if (good) {
            try {
                out.push_back(event_of(v));
            } catch (const Malformed&) {
                good = false;
            }
        }
        if (!good) throw Refused{1, "the recording: line " + std::to_string(n) + " is not a message of the README's form"};
        if (out.size() > 1 && out.back().at < out[out.size() - 2].at)
            throw Refused{1, "the recording: line " + std::to_string(n) + " is earlier than the line before it"};
        from = end + 1;
    }
    if (out.empty()) throw Refused{1, "the recording holds no message"};
    return out;
}

// --- the command line -----------------------------------------------------------------------------------------------------

std::string read_file(const std::string& path, const char* what, std::size_t max_bytes) {
    std::string out;
    const sdv::fs::ReadError e = sdv::fs::read_regular(path, max_bytes, out);
    if (e != sdv::fs::ReadError::None) throw Refused{1, std::string(what) + ": " + sdv::fs::read_error_name(e)};
    return out;
}

// A decimal of one to five digits with no leading zero, or nullopt.
std::optional<int> small_decimal(const std::string& s) {
    if (s.empty() || s.size() > 5 || s.find_first_not_of("0123456789") != std::string::npos || (s.size() > 1 && s[0] == '0'))
        return std::nullopt;
    return std::stoi(s);
}

// An IPv4 literal in loopback or RFC 1918, in host order.
std::uint32_t address_of(const std::string& option, const std::string& s) {
    std::uint32_t ip = 0;
    std::size_t from = 0;
    for (int part = 0; part < 4; ++part) {
        const std::size_t dot = part < 3 ? s.find('.', from) : s.size();
        const auto v = dot == std::string::npos ? std::nullopt : small_decimal(s.substr(from, dot - from));
        if (!v || *v > 255) throw Refused{2, option + ": not an IPv4 literal in loopback or RFC 1918"};
        ip = ip << 8 | static_cast<std::uint32_t>(*v);
        from = dot + 1;
    }
    if (ip >> 24 != 127 && ip >> 24 != 10 && ip >> 20 != 0xAC1 && ip >> 16 != 0xC0A8)
        throw Refused{2, option + ": not an IPv4 literal in loopback or RFC 1918"};
    return ip;
}

std::map<std::string, std::string> options_of(int argc, char** argv) {
    std::map<std::string, std::string> out;
    const std::vector<std::string> known = {"--map-file", "--pack", "--recording", "--bind", "--to", "--utc-offset-min",
                                            "--to2",      "--began-ns"};
    for (int i = 1; i < argc; i += 2) {
        bool taken = false;
        for (const std::string& k : known) taken = taken || k == argv[i];
        if (!taken || i + 1 >= argc || !out.emplace(argv[i], argv[i + 1]).second) throw Refused{2, "an unknown, repeated or unfinished option"};
    }
    for (std::size_t i = 0; i + 2 < known.size(); ++i)
        if (out.count(known[i]) == 0) throw Refused{2, known[i] + " is required"};
    return out;
}

// --- the destinations ---------------------------------------------------------------------------------------------------

struct Destination {
    const char* option;
    sockaddr_in from{}, to{};
    int fd = -1;
    std::uint64_t sent = 0, failed = 0;

    Destination(const char* name, std::uint32_t bind_ip, std::uint32_t to_ip) : option(name) {
        from.sin_family = to.sin_family = AF_INET;
        from.sin_addr.s_addr = htonl(bind_ip);
        to.sin_addr.s_addr = htonl(to_ip);
        to.sin_port = htons(PORT);
    }
    bool open() {
        if (fd >= 0) return true;
        const int s = ::socket(AF_INET, SOCK_DGRAM | SOCK_CLOEXEC | SOCK_NONBLOCK, 0);
        if (s < 0) return false;
        if (::bind(s, reinterpret_cast<const sockaddr*>(&from), sizeof from) != 0 ||
            ::connect(s, reinterpret_cast<const sockaddr*>(&to), sizeof to) != 0) {
            ::close(s);
            return false;
        }
        fd = s;
        return true;
    }
    void send(const std::string& b) {
        bool good = open();
        if (good) {
            ssize_t n = ::send(fd, b.data(), b.size(), 0);
            // a refusal here is an earlier datagram's, reported now: this one was not sent yet
            if (n < 0 && errno == ECONNREFUSED) {
                ++failed;
                --sent;
                n = ::send(fd, b.data(), b.size(), 0);
            }
            good = n == static_cast<ssize_t>(b.size());
        }
        ++(good ? sent : failed);
    }
};

// The kernel's word on the wall clock: synchronised unless it says otherwise.
bool clock_synced() {
    if (std::string(sdv::clock::kind()) == "virtual") {
        const char* v = std::getenv("SDV_SCENE_TEST_CLOCK");
        return v != nullptr && std::strcmp(v, "synced") == 0;
    }
    timex t{};
    const int rc = ::adjtimex(&t);
    return rc >= 0 && rc != TIME_ERROR && (t.status & STA_UNSYNC) == 0;
}

int run(int argc, char** argv) {
    const std::map<std::string, std::string> opt = options_of(argc, argv);
    const std::uint32_t bind_ip = address_of("--bind", opt.at("--bind"));
    std::vector<Destination> to;
    to.emplace_back("--to", bind_ip, address_of("--to", opt.at("--to")));
    if (opt.count("--to2") != 0) {
        to.emplace_back("--to2", bind_ip, address_of("--to2", opt.at("--to2")));
        if (to[0].to.sin_addr.s_addr == to[1].to.sin_addr.s_addr) throw Refused{2, "--to2 is --to"};
    }
    const std::string& offset = opt.at("--utc-offset-min");
    const bool west = offset[0] == '-';
    const auto minutes = small_decimal(offset.substr(west ? 1 : 0));
    if (!minutes || *minutes > (west ? 720 : 840)) throw Refused{2, "--utc-offset-min: not whole minutes in -720..840"};

    std::int64_t began = 0;
    if (opt.count("--began-ns") != 0) {
        const std::string& b = opt.at("--began-ns");
        if (b.empty() || b.size() > 18 || b.find_first_not_of("0123456789") != std::string::npos)
            throw Refused{2, "--began-ns: not a time in ns"};
        began = std::stoll(b);
    }

    scene::Pack pack;
    const int refusal = scene::open_pack(read_file(opt.at("--pack"), "the pack", scene::PACK_MAX_BYTES), pack);
    if (refusal != 0) throw Refused{1, "the pack: refused by rule " + std::to_string(refusal)};
    if (scene::map_id_of(sdv::sha256_hex(read_file(opt.at("--map-file"), "the map file", FILE_MAX_BYTES))) != pack.map_id)
        throw Refused{1, "the pack was not made from this map file"};
    const std::vector<Event> events = recording_of(read_file(opt.at("--recording"), "the recording", FILE_MAX_BYTES));

    sdv::clock::init();
    bool any = false;
    for (Destination& d : to) any = d.open() || any;
    if (!any) throw Refused{1, "no destination's socket could be opened from --bind"};
    struct sigaction sa {};
    sa.sa_handler = on_signal;
    ::sigaction(SIGINT, &sa, nullptr);
    ::sigaction(SIGTERM, &sa, nullptr);

    scene::Scene s(std::move(pack), west ? -*minutes : *minutes);
    const std::int64_t opened = sdv::clock::mono_ns();
    if (began > opened) throw Refused{1, "--began-ns is later than now"};
    const std::int64_t start = opt.count("--began-ns") != 0 ? began : opened;
    std::size_t next = 0;
    std::uint64_t missed = 0;
    for (std::int64_t tick = (opened - start) / TICK_NS; stop == 0;) {
        const std::int64_t due = start + tick * TICK_NS;
        const std::int64_t now = sdv::clock::mono_ns();
        if (now < due) {
            sdv::clock::sleep_ns(due - now);
            continue;
        }
        for (; next < events.size() && start + events[next].at <= now; ++next) events[next].deliver(s, start + events[next].at);
        const std::string datagram = s.tick(now, sdv::clock::wall_ns(), clock_synced());
        for (Destination& d : to) d.send(datagram);
        if (next == events.size()) break;
        const std::int64_t following = (now - start) / TICK_NS + 1;
        missed += static_cast<std::uint64_t>(following - tick - 1);
        tick = following;
    }
    const scene::Counts& c = s.counts();
    std::string line = "sdv-scene-send: datagrams " + std::to_string(c.datagrams);
    for (const Destination& d : to)
        line += std::string(", ") + d.option + " sent " + std::to_string(d.sent) + " failed " + std::to_string(d.failed);
    line += ", ticks missed " + std::to_string(missed) + ", wrong frame " + std::to_string(c.wrong_frame) + ", out of range " +
            std::to_string(c.out_of_range) + ", off the route " + std::to_string(c.off_route) + ", cut " + std::to_string(c.cut) + "\n";
    std::fwrite(line.data(), 1, line.size(), stdout);
    return 0;
}

}  // namespace

int main(int argc, char** argv) {
    if (argc == 2 && std::strcmp(argv[1], "--sources") == 0) {
        std::printf("%s\n", SDVCPP_SOURCES);
        return 0;
    }
    try {
        return run(argc, argv);
    } catch (const Refused& e) {
        std::fprintf(stderr, "%ssdv-scene-send: %s\n", e.status == 2 ? USAGE : "", e.why.c_str());
        return e.status;
    }
}
