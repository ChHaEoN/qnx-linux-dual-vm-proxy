// http.cpp -- the read-only HTTP service (sdv/cpp/display). See http.hpp.
#include "http.hpp"

#include <algorithm>
#include <cerrno>
#include <cstdint>
#include <list>

#include <poll.h>
#include <sys/socket.h>
#include <unistd.h>

#include "sdvcpp/clock.hpp"
#include "sdvcpp/fs.hpp"

namespace sdv {
namespace display {

namespace {

constexpr std::size_t MAX_ASSET = 1 << 20;
constexpr const char* PLAIN = "text/plain; charset=utf-8";

// server.py's ASSETS.
constexpr const char* HTML = "text/html; charset=utf-8";
constexpr const char* SCRIPT = "text/javascript; charset=utf-8";
constexpr const char* STYLE = "text/css; charset=utf-8";
const struct {
    const char *path, *file, *mime;
} FILES[] = {
    {"/", "static/index.html", HTML},
    {"/index.html", "static/index.html", HTML},
    {"/cluster", "static/cluster.html", HTML},
    {"/display.js", "static/display.js", SCRIPT},
    {"/laptop.js", "static/laptop.js", SCRIPT},
    {"/cluster.js", "static/cluster.js", SCRIPT},
    {"/laptop.css", "static/laptop.css", STYLE},
    {"/cluster.css", "static/cluster.css", STYLE},
    {"/telemetry-v2.schema.json", "schema/telemetry-v2.schema.json", "application/schema+json"},
};

const char* phrase(int status) {
    switch (status) {
        case 200: return "OK";
        case 400: return "Bad Request";
        case 403: return "Forbidden";
        case 404: return "Not Found";
        case 405: return "Method Not Allowed";
        case 431: return "Request Header Fields Too Large";
        default: return "Service Unavailable";
    }
}

std::string reply(const Site& site, int status, const std::string& mime, const std::string& body, bool with_body) {
    std::string out = "HTTP/1.1 " + std::to_string(status) + " " + phrase(status) + "\r\n";
    out += "Content-Type: " + mime + "\r\nContent-Length: " + std::to_string(body.size()) + "\r\n";
    out += "Connection: close\r\nCache-Control: no-store\r\nX-Content-Type-Options: nosniff\r\n"
           "Content-Security-Policy: default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
           "media-src 'self' blob:; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors " + site.frame_ancestors + "\r\n"
           "Referrer-Policy: no-referrer\r\n";
    if (status == 405) out += "Allow: GET, HEAD\r\n";
    out += "\r\n";
    return with_body ? out + body : out;
}

std::string lower(std::string s) {
    std::transform(s.begin(), s.end(), s.begin(), [](char c) { return c >= 'A' && c <= 'Z' ? static_cast<char>(c + 32) : c; });
    return s;
}

std::string trim(const std::string& s) {
    const std::size_t a = s.find_first_not_of(" \t"), b = s.find_last_not_of(" \t");
    return a == std::string::npos ? std::string() : s.substr(a, b - a + 1);
}

}  // namespace

bool load_assets(const std::string& root, std::map<std::string, Asset>& out, std::string& missing) {
    for (const auto& f : FILES) {
        Asset asset;
        asset.mime = f.mime;
        if (fs::read_regular(root + "/" + f.file, MAX_ASSET, asset.body) != fs::ReadError::None) {
            missing = f.file;
            return false;
        }
        out[f.path] = std::move(asset);
    }
    return true;
}

bool check_frame_origin(const std::string& origin) {
    for (const std::string front : {"http://127.0.0.1:", "http://localhost:"}) {
        if (origin.compare(0, front.size(), front) != 0) continue;
        const std::string port = origin.substr(front.size());
        return !port.empty() && port.size() <= 5 && port[0] != '0' && port.find_first_not_of("0123456789") == std::string::npos && std::stoi(port) <= 65535;
    }
    return false;
}

std::string answer(const Site& site, const std::string& head) {
    const std::string bad = reply(site, 400, PLAIN, "400\n", true);
    std::vector<std::string> lines;
    for (std::size_t p = 0; p < head.size();) {
        const std::size_t e = head.find("\r\n", p);
        if (e == std::string::npos) return bad;
        if (e == p) break;
        lines.push_back(head.substr(p, e - p));
        p = e + 2;
    }
    if (lines.empty()) return bad;
    const std::size_t s1 = lines[0].find(' '), s2 = lines[0].rfind(' ');
    if (s1 == std::string::npos || s1 == 0 || s2 <= s1 + 1) return bad;
    const std::string method = lines[0].substr(0, s1), target = lines[0].substr(s1 + 1, s2 - s1 - 1), version = lines[0].substr(s2 + 1);
    if (version != "HTTP/1.1" && version != "HTTP/1.0") return bad;
    if (method != "GET" && method != "HEAD") return reply(site, 405, PLAIN, "read only\n", true);
    const bool with_body = method == "GET";
    std::string host;
    bool named = false;
    for (std::size_t k = 1; k < lines.size(); ++k) {
        const std::size_t colon = lines[k].find(':');
        if (colon == std::string::npos || colon == 0 || lines[k][0] == ' ' || lines[k][0] == '\t') return reply(site, 400, PLAIN, "400\n", with_body);
        if (lower(lines[k].substr(0, colon)) != "host") continue;
        if (named) return reply(site, 400, PLAIN, "400\n", with_body);
        named = true;
        host = lower(trim(lines[k].substr(colon + 1)));
    }
    // only a Host the service was bound under: a page of another site whose name is re-pointed here is refused
    if (site.hosts.count(host) == 0) return reply(site, 403, PLAIN, "host not served\n", with_body);
    if (target[0] != '/') return reply(site, 400, PLAIN, "400\n", with_body);
    const std::string path = target.substr(0, target.find_first_of("?#"));
    if (path == "/telemetry") {
        const auto got = site.telemetry();
        return reply(site, got.first, "application/json", got.second, with_body);
    }
    const auto asset = site.assets.find(path);
    if (asset == site.assets.end()) return reply(site, 404, PLAIN, "not found\n", with_body);
    return reply(site, 200, asset->second.mime, asset->second.body, with_body);
}

namespace {

struct Conn {
    int fd;
    std::int64_t deadline_ns;
    std::string in, out;
    std::size_t sent = 0;
    bool drained = false;                                // the answer is sent; reading to the peer's end, so no reset cuts it
};

// One step of a connection that poll says is ready. false when it is over.
bool step(const Site& site, Conn& c) {
    if (c.out.empty() || c.drained) {
        char buf[4096];
        const ssize_t n = ::recv(c.fd, buf, sizeof buf, 0);
        if (n < 0) return errno == EAGAIN || errno == EINTR;
        if (n == 0) return false;
        if (c.drained) return true;
        c.in.append(buf, static_cast<std::size_t>(n));
        const std::size_t end = c.in.find("\r\n\r\n");
        if (end != std::string::npos && end + 4 <= MAX_HEAD) c.out = answer(site, c.in.substr(0, end + 4));
        else if (c.in.size() >= MAX_HEAD) c.out = reply(site, 431, PLAIN, "431\n", true);
        else return true;
    }
    const ssize_t n = ::send(c.fd, c.out.data() + c.sent, c.out.size() - c.sent, MSG_NOSIGNAL);
    if (n < 0) return errno == EAGAIN || errno == EINTR;
    c.sent += static_cast<std::size_t>(n);
    if (c.sent == c.out.size()) {
        ::shutdown(c.fd, SHUT_WR);
        c.drained = true;
    }
    return true;
}

}  // namespace

void serve(const Site& site, const std::vector<Listener>& listeners, int stop_fd) {
    std::list<Conn> conns;
    while (true) {
        std::vector<pollfd> fds = {{stop_fd, POLLIN, 0}};
        // a full table leaves new peers in the backlog until a connection ends
        for (const Listener& l : listeners) fds.push_back({conns.size() < MAX_CONNS ? l.fd : -1, POLLIN, 0});
        std::int64_t now = clock::mono_ns();
        std::int64_t wait_ns = -1;
        for (const Conn& c : conns) {
            fds.push_back({c.fd, static_cast<short>(c.out.empty() || c.drained ? POLLIN : POLLOUT), 0});
            const std::int64_t left = std::max<std::int64_t>(0, c.deadline_ns - now);
            wait_ns = wait_ns < 0 ? left : std::min(wait_ns, left);
        }
        if (::poll(fds.data(), fds.size(), wait_ns < 0 ? -1 : static_cast<int>(wait_ns / 1000000 + 1)) < 0) {
            if (errno == EINTR) continue;
            break;
        }
        if (fds[0].revents != 0) break;
        now = clock::mono_ns();
        std::size_t k = 1 + listeners.size();
        for (auto it = conns.begin(); it != conns.end(); ++k) {
            const bool keep = now < it->deadline_ns && (fds[k].revents == 0 || step(site, *it));
            if (!keep) ::close(it->fd);
            it = keep ? std::next(it) : conns.erase(it);
        }
        for (std::size_t j = 0; j < listeners.size(); ++j) {
            if ((fds[1 + j].revents & POLLIN) == 0) continue;
            sockaddr_in peer{};
            socklen_t size = sizeof peer;
            const int fd = ::accept4(listeners[j].fd, reinterpret_cast<sockaddr*>(&peer), &size, SOCK_NONBLOCK | SOCK_CLOEXEC);
            if (fd < 0) {
                if (errno == EMFILE || errno == ENFILE || errno == ENOMEM || errno == ENOBUFS) clock::sleep_ns(100000000);
                continue;
            }
            if (!listeners[j].clients.empty() && listeners[j].clients.count(peer.sin_addr.s_addr) == 0) {
                ::close(fd);
                continue;
            }
            conns.push_back(Conn{fd, now + std::int64_t{DEADLINE_MS} * 1000000, {}, {}, 0, false});
        }
    }
    for (const Conn& c : conns) ::close(c.fd);
}

}  // namespace display
}  // namespace sdv
