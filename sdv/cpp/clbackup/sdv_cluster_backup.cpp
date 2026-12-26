// sdv_cluster_backup.cpp -- sdv-cluster-backup, the cluster's backup sender on the Orin (sdv/cpp/clbackup; the cluster's
// local design notes, not in this tree).
//
//   sdv-cluster-backup --can IFNAME --bind ADDR --to ADDR [--port 7193] [--seconds S]
//   sdv-cluster-backup --sources
//
// Reads the speed and the gear off the CAN interface and sends them to the cluster as QCB1 datagrams, one each 100 ms
// (sdv/cluster/cl_backup.h), beside the feeder and without it: it opens nothing of the databroker's or the stack's. A
// datagram goes out on every tick, with flags 0 while there is no value, so the cluster can tell a silent bus from a dead
// sender. Late ticks are not made up. When the interface goes down or is removed the datagrams go on, empty, and it is opened again
// as soon as it is back.
//
// --bind and --to take an IPv4 literal in loopback or RFC 1918, as feed.py does. No argument's value is printed.
// Exit status: 0 on SIGTERM, SIGINT or after --seconds, with one line of counts; 1 when the interface is missing at
// the start, or a socket cannot be opened; 2 on a refused argument.
#include <algorithm>
#include <cerrno>
#include <cinttypes>
#include <csignal>
#include <cstdio>
#include <cstring>
#include <map>
#include <optional>
#include <string>
#include <vector>

#include <arpa/inet.h>
#include <netinet/in.h>
#include <poll.h>
#include <sys/socket.h>
#include <unistd.h>

#include "can_source.hpp"
#include "clbackup_core.hpp"
#include "sdvcpp/clock.hpp"

#ifndef SDVCPP_SOURCES
#error "SDVCPP_SOURCES names the sources digest (build_image.py passes it)"
#endif

namespace sdv {
namespace clbackup {
namespace {

constexpr int DRAIN_MAX = 512;                            // frames read before the tick is looked at again
constexpr long SECONDS_MAX = 999999999;
constexpr std::size_t IFNAME_MAX = 15;                    // IFNAMSIZ less its NUL

volatile std::sig_atomic_t stop_asked = 0;

void on_signal(int) { stop_asked = 1; }

int fail(int status, const std::string& text) {
    std::fprintf(stderr, "sdv-cluster-backup: %s\n", text.c_str());
    return status;
}

struct Args {
    std::string can;
    in_addr bind{};
    in_addr to{};
    long port = PORT;
    std::optional<long> seconds;
};

// What Linux takes as an interface's name, less one that begins as an option does.
bool ifname_ok(const std::string& s) {
    return !s.empty() && s.size() <= IFNAME_MAX && s != "." && s != ".." && s[0] != '-' &&
           std::all_of(s.begin(), s.end(), [](char c) { return c > ' ' && c < 0x7F && c != '/' && c != ':'; });
}

// A decimal number in 1..max, digits only, no leading zero.
bool number(const std::string& s, long max, long& out) {
    if (s.empty() || s.size() > 9 || s[0] == '0' || !std::all_of(s.begin(), s.end(), [](char c) { return c >= '0' && c <= '9'; }))
        return false;
    out = std::stol(s);
    return out <= max;
}

// An IPv4 literal in loopback or RFC 1918: feed.py's host_problem.
bool address(const std::string& s, in_addr& out) {
    if (inet_pton(AF_INET, s.c_str(), &out) != 1) return false;
    const std::uint32_t a = ntohl(out.s_addr);
    return a >> 24 == 127 || a >> 24 == 10 || a >> 20 == (172 << 4 | 1) || a >> 16 == (192 << 8 | 168);
}

// The arguments, or why not: an option's name only, never a value.
bool parse(const std::vector<std::string>& argv, Args& out, std::string& why) {
    std::map<std::string, std::string> got;
    for (std::size_t k = 0; k < argv.size(); k += 2) {
        const std::string& name = argv[k];
        if (name != "--can" && name != "--bind" && name != "--to" && name != "--port" && name != "--seconds") {
            why = "an argument that is no option of this program";
            return false;
        }
        if (k + 1 == argv.size()) {
            why = name + " needs a value";
            return false;
        }
        if (!got.emplace(name, argv[k + 1]).second) {
            why = name + " is given twice";
            return false;
        }
    }
    for (const char* name : {"--can", "--bind", "--to"}) {
        if (got.count(name) == 0) {
            why = std::string(name) + " is needed";
            return false;
        }
    }
    out.can = got["--can"];
    if (!ifname_ok(out.can)) {
        why = "--can is not an interface's name";
        return false;
    }
    if (!address(got["--bind"], out.bind)) {
        why = "--bind is not an IPv4 literal in loopback or RFC 1918";
        return false;
    }
    if (!address(got["--to"], out.to)) {
        why = "--to is not an IPv4 literal in loopback or RFC 1918";
        return false;
    }
    if (got.count("--port") != 0 && !number(got["--port"], 65535, out.port)) {
        why = "--port is not a port";
        return false;
    }
    if (got.count("--seconds") != 0) {
        long s = 0;
        if (!number(got["--seconds"], SECONDS_MAX, s)) {
            why = "--seconds is not a whole number of seconds from 1";
            return false;
        }
        out.seconds = s;
    }
    return true;
}

// One UDP socket, bound then connected; -1 with errno set when it cannot be.
int open_udp(const Args& a) {
    sockaddr_in here{}, there{};
    here.sin_family = there.sin_family = AF_INET;
    here.sin_addr = a.bind;
    there.sin_addr = a.to;
    there.sin_port = htons(static_cast<std::uint16_t>(a.port));
    const int fd = socket(AF_INET, SOCK_DGRAM | SOCK_CLOEXEC | SOCK_NONBLOCK, 0);
    if (fd < 0) return -1;
    if (bind(fd, reinterpret_cast<const sockaddr*>(&here), sizeof here) != 0 ||
        connect(fd, reinterpret_cast<const sockaddr*>(&there), sizeof there) != 0) {
        const int err = errno;
        close(fd);
        errno = err;
        return -1;
    }
    return fd;
}

int run(const Args& a) {
    struct sigaction sa {};
    sa.sa_handler = on_signal;                            // no SA_RESTART: poll returns
    sigaction(SIGTERM, &sa, nullptr);
    sigaction(SIGINT, &sa, nullptr);

    std::string why;
    const std::int64_t open_mono = clock::mono_ns();
    Core core(clock::wall_ns(), open_mono);
    CanSource can;
    if (!can.open(a.can, why)) return fail(1, why);
    const int udp = open_udp(a);
    if (udp < 0) return fail(1, std::string("the UDP socket cannot be opened: ") + std::strerror(errno));

    std::uint64_t sent = 0, failed = 0;
    bool away = false;                                    // the interface went, and was not read since
    const std::int64_t tick = TICK_MS * NS_PER_MS;
    const std::int64_t start = clock::mono_ns();
    const std::int64_t end = a.seconds ? start + *a.seconds * 1000 * NS_PER_MS : INT64_MAX;
    std::int64_t next = start;
    while (stop_asked == 0) {
        if (!can.is_open()) {
            core.empty(clock::wall_ns(), clock::mono_ns());         // before the open: a frame of the new socket came after it
            std::string again;
            can.open(a.can, again);
        }
        for (int k = 0; can.is_open() && k < DRAIN_MAX; k++) {
            Frame f;
            const std::int64_t before_mono = clock::mono_ns(), before_wall = clock::wall_ns();
            const CanSource::Read r = can.read(f, why);
            if (r == CanSource::Read::Failed) {
                can.shut();
                if (!away) std::fprintf(stderr, "sdv-cluster-backup: %s: it is opened again when it is back\n", why.c_str());
                away = true;
                break;
            }
            if (away) std::fprintf(stderr, "sdv-cluster-backup: the CAN interface is read again\n");
            away = false;
            if (r == CanSource::Read::Empty) {
                core.empty(before_wall, before_mono);
                break;
            }
            const std::int64_t mono = clock::mono_ns();  // before the wall clock: clbackup_core.hpp, Core::frame
            core.frame(f, clock::wall_ns(), mono);
        }
        const std::int64_t now = clock::mono_ns();
        if (now >= end) break;
        if (now >= next) {
            const Datagram d = core.datagram(now);
            if (send(udp, d.data(), d.size(), 0) == static_cast<ssize_t>(d.size())) sent++;
            else failed++;
            next += tick;
            if (next <= now) next = now + tick;
        }
        pollfd p{can.fd(), POLLIN, 0};
        const std::int64_t left = std::min(next, end) - clock::mono_ns();
        if (left > 0) poll(&p, 1, static_cast<int>((left + NS_PER_MS - 1) / NS_PER_MS));
    }
    close(udp);
    const Counts& c = core.counts();
    std::printf("sdv-cluster-backup: sent %" PRIu64 ", failed %" PRIu64 ", speed %" PRIu64 ", gear %" PRIu64 ", malformed %" PRIu64
                ", unstamped %" PRIu64 "\n",
                sent, failed, c.speed, c.gear, c.malformed, c.unstamped);
    return 0;
}

}  // namespace
}  // namespace clbackup
}  // namespace sdv

int main(int argc, char** argv) {
    const std::vector<std::string> args(argv + 1, argv + argc);
    if (args.size() == 1 && args[0] == "--sources") {
        std::printf("%s\n", SDVCPP_SOURCES);
        return 0;
    }
    sdv::clbackup::Args a;
    std::string why;
    if (!sdv::clbackup::parse(args, a, why)) return sdv::clbackup::fail(2, why);
    sdv::clock::init();
    return sdv::clbackup::run(a);
}
