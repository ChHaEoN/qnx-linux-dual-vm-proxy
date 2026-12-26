// fz_gw.cpp -- the gateway between the UDP feed and the LoLa feed, on loopback sockets: `in` with a clock that is paused now
// and then, `out` to one to four receivers of which some are absent, and the arguments.
//
// S-CORE's side and the clock are this file's own. What is published are bytes that came, in their order, from the named
// sender; nothing is published once a turn has found a gap; every datagram is in one count; and each receiver that is there
// gets all that was taken, whatever the others do.
#include <poll.h>
#include <time.h>

#include "fz.hpp"

static int fz_clock(clockid_t, struct timespec* ts);
static int fz_poll(struct pollfd* p, nfds_t n, int ms);
#define clock_gettime fz_clock
#define poll fz_poll
#define main gateway_main
#include "cl_gw.cpp"
#undef main
#undef poll
#undef clock_gettime

#include <vector>

namespace {

struct World {
    Bytes* in = nullptr;
    std::uint64_t now = 0;
    bool gap = false;                                    // a reading of this turn came more than the bound after the last
    bool failed = false;
    std::vector<std::string> published, taken;
    std::size_t next = 0;
    unsigned long long failures = 0;
};
World g;

}  // namespace

static int fz_clock(clockid_t, struct timespec* ts) {
    const unsigned how = g.in->num<std::uint8_t>();
    const std::uint64_t step = how < 200 ? how * 1000u : how < 240 ? 100000000u : 100000001u + (how - 240u) * 50000000u;
    g.gap = g.gap || step > 100000000u;
    g.now += step;
    ts->tv_sec = static_cast<time_t>(g.now / 1000000000u);
    ts->tv_nsec = static_cast<long>(g.now % 1000000000u);
    return 0;
}
static int fz_poll(struct pollfd*, nfds_t, int) { return 0; }

extern "C" {
int cl_score_init(const char*) { return 0; }
cl_score_tx* cl_score_tx_open(const char*) { return nullptr; }
void cl_score_tx_close(cl_score_tx*) {}
cl_score_rx* cl_score_rx_open(const char*) { return nullptr; }
void cl_score_rx_close(cl_score_rx*) {}
int cl_score_send(cl_score_tx*, const unsigned char* buf, size_t len, uint64_t stamp) {
    FZ_CHECK(!g.gap && stamp == g.now && len <= CL_SCORE_BYTES);
    if (g.failed && g.in->num<std::uint8_t>() % 4 == 0) {
        ++g.failures;
        return -1;
    }
    g.published.emplace_back(reinterpret_cast<const char*>(buf), len);
    return 0;
}
int cl_score_take(cl_score_rx*, uint64_t now, unsigned char* buf, size_t size, size_t* len) {
    FZ_CHECK(now == g.now && size == CL_SCORE_BYTES);
    if (g.next == g.taken.size()) {
        stop_flag = 1;
        return 0;
    }
    const std::string& d = g.taken[g.next++];
    if (!d.empty()) std::memcpy(buf, d.data(), d.size());
    *len = d.size();
    return 1;
}
void cl_score_rx_counts(const cl_score_rx*, uint64_t* late, uint64_t* bad) { *late = *bad = 0; }
}

namespace {

sockaddr_in at(const char* host, std::uint16_t port) {
    in_addr a;
    FZ_CHECK(inet_pton(AF_INET, host, &a) == 1);
    return address(a, port);
}
int udp(const char* host, std::uint16_t* port) {
    sockaddr_in sa = at(host, *port);
    socklen_t n = sizeof sa;
    const int fd = socket(AF_INET, SOCK_DGRAM | SOCK_CLOEXEC, 0);
    FZ_CHECK(fd >= 0);
    if (bind(fd, reinterpret_cast<sockaddr*>(&sa), sizeof sa) != 0) {
        close(fd);
        return -1;
    }
    FZ_CHECK(getsockname(fd, reinterpret_cast<sockaddr*>(&sa), &n) == 0);
    *port = ntohs(sa.sin_port);
    return fd;
}

std::string bytes(Bytes& in, unsigned k) {               // of any length to a little past the most, each its own
    static const std::size_t lengths[] = {0, 1, 64, 1399, 1400, 1401, 2000};
    const unsigned how = in.num<std::uint8_t>();
    std::string d(how < 200 ? lengths[how % 7] : in.num<std::uint16_t>() % 1500, static_cast<char>(how));
    for (std::size_t i = 0; i < d.size() && i < 4; ++i) d[i] = static_cast<char>(k >> 8 * i);
    return d;
}

void into(Bytes& in) {
    static std::uint16_t port = 0, p2 = 0, p3 = 0;
    static const int fd = udp("127.0.0.1", &port), good = udp("127.0.0.2", &p2), other = udp("127.0.0.3", &p3);
    static unsigned char buf[GW_RECV_BYTES];
    const sockaddr_in to = at("127.0.0.1", port);
    in_addr peer = {};
    if (in.num<std::uint8_t>() % 4 != 0) peer = at("127.0.0.2", 0).sin_addr;
    in_counts n = {};
    g.now = 1000000000u;
    std::uint64_t last = g.now;
    unsigned long long sent = 0, foreign = 0, oversize = 0;
    std::vector<std::string> ours;                       // what may be published, in its order
    for (int turns = 1 + in.num<std::uint8_t>() % 6; turns > 0; --turns) {
        std::vector<std::string> now;
        for (int k = in.num<std::uint8_t>() % 12; k > 0; --k) {
            const bool stray = in.num<std::uint8_t>() % 4 == 0;
            const std::string d = bytes(in, static_cast<unsigned>(sent));
            FZ_CHECK(sendto(stray ? other : good, d.data(), d.size(), 0, reinterpret_cast<const sockaddr*>(&to), sizeof to) == static_cast<ssize_t>(d.size()));
            ++sent;
            if (stray && peer.s_addr != 0) ++foreign;
            else if (d.size() > CL_SCORE_BYTES) ++oversize;
            else now.push_back(d);
        }
        const std::size_t before = g.published.size();
        const unsigned long long failures = g.failures;
        g.gap = false;
        turn_in(fd, peer, nullptr, buf, &last, &n);
        FZ_CHECK(n.received == sent && last == g.now);   // nothing is left waiting
        FZ_CHECK(g.gap || g.published.size() - before + (g.failures - failures) == now.size());
        ours.insert(ours.end(), now.begin(), now.end());
    }
    FZ_CHECK(n.published == g.published.size() && n.failed == g.failures && n.foreign <= foreign && n.oversize <= oversize);
    FZ_CHECK(n.received == n.published + n.flushed + n.oversize + n.failed + n.foreign);
    if (n.flushed == 0) FZ_CHECK(n.foreign == foreign && n.oversize == oversize);
    std::size_t i = 0;
    for (const std::string& d : g.published) {
        while (i < ours.size() && ours[i] != d) ++i;
        FZ_CHECK(i < ours.size());
        ++i;
    }
}

void out(Bytes& in) {
    static std::uint16_t port = 0;
    static const char* const hosts[GW_PEERS] = {"127.0.0.4", "127.0.0.5", "127.0.0.6", "127.0.0.7"};
    static int fds[GW_PEERS] = {-1, -1, -1, -1};         // the last is never there
    if (port == 0) fds[0] = udp(hosts[0], &port);
    for (int k = 1; k < GW_PEERS - 1; ++k)
        if (fds[k] < 0) fds[k] = udp(hosts[k], &port);
    options o = {};
    o.port = port;
    o.bind_addr = at("127.0.0.1", 0).sin_addr;
    receiver to[GW_PEERS] = {};
    g.now = 1000000000u;                                 // past GW_BIND_WAIT_MS, so that a missing socket is tried at once
    int which[GW_PEERS];
    o.to_n = 1 + in.num<std::uint8_t>() % GW_PEERS;
    const int first = in.num<std::uint8_t>() % GW_PEERS;
    for (int k = 0; k < o.to_n; ++k) {
        which[k] = (first + k) % GW_PEERS;
        o.to[k] = at(hosts[which[k]], 0).sin_addr;
        to[k].fd = in.num<std::uint8_t>() & 1 ? open_socket(o, o.to[k]) : -1;    // a socket that could not be had is tried again
    }
    for (int n = in.num<std::uint8_t>() % 24; n > 0; --n) g.taken.push_back(bytes(in, static_cast<unsigned>(n)).substr(0, CL_SCORE_BYTES));
    FZ_CHECK(run_out(o, to, nullptr) == 0 && g.next == g.taken.size());
    for (int k = 0; k < o.to_n; ++k) {
        FZ_CHECK(to[k].sent + to[k].refused + to[k].failed == g.taken.size());
        if (fds[which[k]] >= 0) {
            FZ_CHECK(to[k].sent == g.taken.size());
            for (const std::string& d : g.taken) {
                char got[2 * CL_SCORE_BYTES];
                const ssize_t len = recv(fds[which[k]], got, sizeof got, MSG_DONTWAIT);
                FZ_CHECK(len == static_cast<ssize_t>(d.size()) && std::memcmp(got, d.data(), d.size()) == 0);
            }
        }
        if (to[k].fd >= 0) close(to[k].fd);
    }
}

void arguments(Bytes& in) {
    static const char* const words[] = {"--config", "--instance", "--bind", "--port", "--to", "--peer", "127.0.0.1", "10.0.0.5", "0.0.0.0",
                                        "203.0.113.5", "172.16.0.1", "7190", "0", "65535", "65536", "f"};
    std::vector<std::string> args = {"cl-gw", in.num<std::uint8_t>() & 1 ? "in" : "out"};
    if (in.num<std::uint8_t>() & 1) args.insert(args.end(), {"--config", "f", "--instance", "s"});
    while (in.left() != 0 && args.size() < 30) {
        const unsigned w = in.num<std::uint8_t>();
        args.push_back(w < 224 ? words[w % 16] : in.part(w % 32).c_str());
    }
    std::vector<char*> argv;
    for (std::string& a : args) argv.push_back(&a[0]);
    argv.push_back(nullptr);
    options o = {};
    int rc = 0;
    {
        const Quiet refusals(2);
        rc = parse(static_cast<int>(args.size()), argv.data(), &o);
    }
    if (rc != 0) return;
    auto held = [](const in_addr& a) {
        const std::uint32_t h = ntohl(a.s_addr);
        return h >> 24 == 127 || h >> 24 == 10 || h >> 20 == 0xAC1 || h >> 16 == 0xC0A8;
    };
    FZ_CHECK(o.port != 0 && o.config != nullptr && o.instance != nullptr && (held(o.bind_addr) || (o.in && o.bind_addr.s_addr == 0 && o.peer.s_addr == 0)));
    FZ_CHECK(o.in ? o.to_n == 0 : o.to_n >= 1 && o.to_n <= GW_PEERS && o.peer.s_addr == 0);
    FZ_CHECK(o.peer.s_addr == 0 || held(o.peer));
    for (int i = 0; i < o.to_n; ++i) {
        FZ_CHECK(held(o.to[i]));
        for (int k = 0; k < i; ++k) FZ_CHECK(o.to[k].s_addr != o.to[i].s_addr);
    }
}

}  // namespace

extern "C" int LLVMFuzzerTestOneInput(const std::uint8_t* data, std::size_t size) {
    const Quiet said(1);
    Bytes in(data, size);
    g = World();
    g.in = &in;
    stop_flag = 0;
    const unsigned how = in.num<std::uint8_t>();
    g.failed = how & 4;
    switch (how % 4) {
    case 0:
    case 1: into(in); break;
    case 2: out(in); break;
    default: arguments(in); break;
    }
    return 0;
}
