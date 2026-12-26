// hold_vectors.cpp -- the rules of hold_core and hold_link on scripted input, for tests/test_sdv_hold.py (sdv/cpp/hold).
//
// stdin, one command a line, times in ms: `car <json>` a line of the car or of its driver's controls; `eng <t> <n or ->` the engagement; `ask <t> <0|1>` the
// request; `at <t>` prints "<state> <parked> <inhibited> <hold> <release_in_s> <t of the word>"; `mac <key hex or -> <text>` prints the
// code; `open <key hex> <datagram>` prints "ask", "reply" or "none"; `asks <t> <key hex> <datagram>` prints whether it counts for a
// vehicle whose numbers are 32 times 1, 2, 3 ..., the first of them from 0 on; `sent <ask> <t>` an ask of the guest's; `word <key hex> <datagram>` prints the
// time of a reply's word, or "old".
#include <iostream>
#include <sstream>
#include <string>

#include "hold_core.hpp"
#include "hold_link.hpp"

#ifndef SDVCPP_SOURCES
#error "SDVCPP_SOURCES names the sources digest (build_image.py passes it)"
#endif

using namespace sdv::hold;

namespace {
std::string bytes(const std::string& hex) {
    std::string out;
    for (std::size_t i = 0; hex != "-" && i + 1 < hex.size(); i += 2) out.push_back(static_cast<char>(std::stoi(hex.substr(i, 2), nullptr, 16)));
    return out;
}
std::string rest_of(std::istringstream& in) {
    std::string s;
    std::getline(in >> std::ws, s);
    return s;
}
}  // namespace

int main(int argc, char** argv) {
    if (argc == 2 && std::string(argv[1]) == "--sources") {
        std::cout << SDVCPP_SOURCES << "\n";
        return 0;
    }
    Hold h;
    Vehicle v(std::string(32, '1'), 0);
    Guest g;
    char next = '2';
    std::string line;
    while (std::getline(std::cin, line)) {
        std::istringstream in(line);
        std::string what, key, a;
        in >> what;
        std::int64_t t = 0;
        if (what == "car") {
            const std::string text = rest_of(in);
            const auto c = car_of(text);
            const auto d = controls_of(text);
            if (c) h.car(*c);
            if (d) h.controls(*d);
            std::cout << (c || d ? "ok" : "bad") << "\n";
        } else if (what == "eng") {
            in >> t >> a;
            h.engagement(a == "-" ? std::nullopt : std::optional<std::int64_t>(std::stoll(a)), t * 1000000);
        } else if (what == "ask") {
            in >> t >> a;
            h.request(a == "1", t * 1000000);
        } else if (what == "at") {
            in >> t;
            const Word w = h.at(t * 1000000);
            std::cout << state_name(w.state) << " " << w.parked << " " << w.inhibited << " " << w.hold << " " << w.release_in_s << " "
                      << w.t / 1000000 << "\n";
        } else if (what == "mac") {
            in >> key;
            std::cout << hmac_sha256_hex(bytes(key), rest_of(in)) << "\n";
        } else if (what == "open") {
            in >> key;
            const std::string d = rest_of(in);
            std::cout << (open_ask(bytes(key), d) ? "ask" : open_reply(bytes(key), d) ? "reply" : "none") << "\n";
        } else if (what == "asks") {
            in >> t >> key;
            const auto x = open_ask(bytes(key), rest_of(in));
            const bool counts = x && v.counts(*x, std::string(32, next), t * 1000000);
            if (v.current()[0] == next) ++next;
            std::cout << (counts ? "counts" : "no") << "\n";
        } else if (what == "sent") {
            in >> a >> t;
            g.sent(a, t * 1000000);
        } else if (what == "word") {
            in >> key;
            const auto r = open_reply(bytes(key), rest_of(in));
            const auto at = r ? g.counts(*r) : std::nullopt;
            if (at) std::cout << *at / 1000000 << "\n";
            else std::cout << "old\n";
        } else {
            return 2;
        }
    }
    return 0;
}
