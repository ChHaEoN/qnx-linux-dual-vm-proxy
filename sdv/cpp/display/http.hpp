// http.hpp -- the read-only HTTP service (sdv/cpp/display): sdv/display/server.py's surface on the Orin.
//
// GET and HEAD of a fixed list of paths and nothing else; a request changes nothing. One thread and one poll loop, at most
// MAX_CONNS connections, a request head of at most MAX_HEAD bytes, DEADLINE_MS for a whole exchange, one answer a
// connection. Every answer carries server.py's headers, the refusals too. Held differences from server.py: HTTP/1.1 in the
// status line, 400 for a target that is not a path, for a folded header line and for two Host headers, 431 for a long head.
#ifndef DISPLAY_HTTP_HPP
#define DISPLAY_HTTP_HPP

#include <cstddef>
#include <functional>
#include <map>
#include <set>
#include <string>
#include <utility>
#include <vector>

#include <netinet/in.h>

namespace sdv {
namespace display {

constexpr std::size_t MAX_CONNS = 32;
constexpr std::size_t MAX_HEAD = 8192;
constexpr int DEADLINE_MS = 5000;

struct Asset {
    std::string body, mime;
};

struct Site {
    std::map<std::string, Asset> assets;                 // by path
    std::string frame_ancestors = "'none'";              // who may show the pages in a frame: check_frame_origin's, by a space
    std::set<std::string> hosts;                         // the Host values served, in lower case
    std::function<std::pair<int, std::string>()> telemetry;   // the status and JSON body of GET /telemetry
};

// The pages, the scripts and the schema under root (a copy of sdv/display), read once. false with the file that is missing.
bool load_assets(const std::string& root, std::map<std::string, Asset>& out, std::string& missing);

// Is this http://127.0.0.1:PORT or http://localhost:PORT, a page the browser's own host serves? server.py's rule.
bool check_frame_origin(const std::string& origin);

// The whole answer to one request head (up to and with the empty line).
std::string answer(const Site& site, const std::string& head);

struct Listener {
    int fd = -1;
    std::set<in_addr_t> clients;                         // the only peers answered; empty: any (loopback)
};

// Serves until stop_fd is readable. A peer that is not named is closed with nothing read and nothing sent.
void serve(const Site& site, const std::vector<Listener>& listeners, int stop_fd);

}  // namespace display
}  // namespace sdv

#endif
