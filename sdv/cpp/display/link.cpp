// link.cpp -- where the service may listen (sdv/cpp/display). See link.hpp.
#include "link.hpp"

#include <algorithm>
#include <cerrno>
#include <cstdint>
#include <cstring>

#include <arpa/inet.h>
#include <ifaddrs.h>
#include <sys/socket.h>
#include <unistd.h>

#include "sdvcpp/json.hpp"
#include "sdvcpp/vhal.hpp"

namespace sdv {
namespace display {

namespace {

constexpr int BACKLOG = 16;
constexpr const char* IP = "/usr/sbin/ip";             // sdvcpp's runner looks nothing up on a PATH

struct Net {
    std::uint32_t net;
    int bits;
};
// Loopback, the private ranges, link-local, the three documentation ranges and the benchmarking one.
const Net ALLOWED[] = {{0x7F000000, 8}, {0x0A000000, 8}, {0xAC100000, 12}, {0xC0A80000, 16}, {0xA9FE0000, 16},
                       {0xC0000200, 24}, {0xC6336400, 24}, {0xCB007100, 24}, {0xC6120000, 15}};

bool names(const json::Value& route, const std::string& dev) {
    const json::Value* d = route.get("dev");
    return d != nullptr && d->is_string() && d->s == dev;
}

}  // namespace

bool is_loopback(in_addr a) { return (ntohl(a.s_addr) >> 24) == 127U; }

std::string check_address(const std::string& text, in_addr* out) {
    if (inet_pton(AF_INET, text.c_str(), out) != 1) return "is not an IPv4 address";
    const std::uint32_t a = ntohl(out->s_addr);
    if ((a >> 24) == 0) return "would listen on every interface or none: name this host's IPv4";
    if (a >= 0xE0000000U) return "is a multicast, broadcast or reserved address";
    if (std::none_of(std::begin(ALLOWED), std::end(ALLOWED), [&](const Net& n) { return (a >> (32 - n.bits)) == (n.net >> (32 - n.bits)); }))
        return "is a public address: this service is for the boards' own network only";
    return "";
}

std::string find_interface(const std::string& bind, const std::vector<std::string>& clients, std::string* dev) {
    dev->clear();
    for (const std::string& client : clients) {
        std::string one, refused;
        if (!vhal::route_device(vhal::run_query, IP, client, "/sys/class/net", one, refused))
            return "a --client or the --pi4 is not on a wired link of this host's own (no route, a gateway, a wireless interface, or one that cannot be checked)";
        if (!dev->empty() && one != *dev) return "the --client and --pi4 addresses are not on one interface";
        *dev = one;
    }
    ifaddrs* all = nullptr;
    if (getifaddrs(&all) != 0) return "this host's addresses cannot be read";
    bool held = false;
    for (const ifaddrs* i = all; i != nullptr; i = i->ifa_next) {
        if (i->ifa_addr == nullptr || i->ifa_addr->sa_family != AF_INET || *dev != i->ifa_name) continue;
        char text[INET_ADDRSTRLEN] = "";
        inet_ntop(AF_INET, &reinterpret_cast<const sockaddr_in*>(i->ifa_addr)->sin_addr, text, sizeof text);
        held = held || bind == text;
    }
    freeifaddrs(all);
    if (!held) return "the --bind address is not on the interface that leads to --client";
    const vhal::Answer routes = vhal::run_query({IP, "-j", "route", "show", "table", "all", "default"}, vhal::QUERY_S);
    json::Value doc;
    std::string err;
    const bool empty = routes.text.find_first_not_of(" \r\n\t") == std::string::npos;
    if (!routes.exc.empty() || routes.rc != 0 || (!empty && (!json::parse(routes.text, doc, err) || !doc.is_array())))
        return "this host's default routes cannot be read";
    for (const json::Value& route : doc.a) {
        bool here = names(route, *dev);
        if (const json::Value* hops = route.get("nexthops"))
            here = here || std::any_of(hops->a.begin(), hops->a.end(), [&](const json::Value& h) { return names(h, *dev); });
        if (here) return "the interface that leads to --client has a default route: the boards' switch has no uplink";
    }
    return "";
}

int listen_on(in_addr addr, int port, const std::string& dev, std::string* why) {
    const int fd = ::socket(AF_INET, SOCK_STREAM | SOCK_NONBLOCK | SOCK_CLOEXEC, 0);
    const int on = 1;
    sockaddr_in at{};
    at.sin_family = AF_INET;
    at.sin_port = htons(static_cast<std::uint16_t>(port));
    at.sin_addr = addr;
    const bool tied = dev.empty() || (::setsockopt(fd, SOL_SOCKET, SO_BINDTODEVICE, dev.c_str(), static_cast<socklen_t>(dev.size())) == 0 &&
                                      ::setsockopt(fd, SOL_SOCKET, SO_DONTROUTE, &on, sizeof on) == 0 &&
                                      ::setsockopt(fd, IPPROTO_IP, IP_TTL, &on, sizeof on) == 0);
    if (fd >= 0 && tied && ::setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &on, sizeof on) == 0 &&
        ::bind(fd, reinterpret_cast<const sockaddr*>(&at), sizeof at) == 0 && ::listen(fd, BACKLOG) == 0)
        return fd;
    *why = std::string(tied ? "" : "the socket cannot be tied to the interface: ") + std::strerror(errno);
    if (fd >= 0) ::close(fd);
    return -1;
}

}  // namespace display
}  // namespace sdv
