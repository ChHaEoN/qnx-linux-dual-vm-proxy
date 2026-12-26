// fz_hold.cpp -- the hold's readers (sdv/cpp/hold): the link's datagrams, raw and with a right code so that the text behind it is
// reached, the lines of the car and of its controls, and the request's file. Nothing opens without the code; an answer is in its ranges
// and never younger than its question; a drive is never held back for a car that is not parked.
#include "fz.hpp"
#include "hold_core.hpp"
#include "hold_link.hpp"

using namespace sdv;

namespace {

bool hex32(const std::string& s) { return s.size() == 32 && s.find_first_not_of("0123456789abcdef") == std::string::npos; }

void sealed(const std::string& key, const std::string& text) {
    const std::string d = hold::hmac_sha256_hex(key, text) + " " + text;
    if (const auto a = hold::open_ask(key, d)) FZ_CHECK(hex32(a->ask) && hex32(a->seen));
    if (const auto r = hold::open_reply(key, d)) {
        FZ_CHECK(hex32(r->ask) && hex32(r->next) && r->n >= 0 && r->age_ms >= 0 && r->age_ms <= 3600000);
        hold::Guest g;
        g.sent(r->ask, 5000000000);
        if (const auto t = g.counts(*r)) FZ_CHECK(*t <= 5000000000);
    }
}

// Steps: a byte of what comes beside the lines, then two good lines from a time and a byte of values, or one line of any bytes.
void lines(Bytes& in) {
    hold::Hold h;
    std::int64_t now = 0;
    const auto line = [&h, &now](const std::string& text) {
        if (const auto c = hold::car_of(text)) {
            h.car(*c);
            now = std::max(now, c->t);
        } else if (const auto x = hold::controls_of(text)) {
            h.controls(*x);
            now = std::max(now, x->t);
        } else {
            return false;
        }
        return true;
    };
    const auto word = [](unsigned on) { return on != 0 ? "true" : "false"; };
    for (int k = 0; k < 256 && in.left() > 0; ++k) {
        const std::uint8_t op = in.num<std::uint8_t>();
        const std::uint8_t n = in.num<std::uint8_t>();
        if (op & 128) {
            const unsigned v = in.num<std::uint8_t>();
            const std::string t = "{\"t\":" + std::to_string(now / 1000000 + 8 * n);
            const std::string speed = v & 1 ? "3.5" : "0", park = word(~v & 2), brake = word(~v & 4), held = word(v & 8);
            FZ_CHECK(line(t + ",\"speed\":" + speed + ",\"park\":" + park + ",\"brake\":" + brake + ",\"held\":" + held + "}"));
            FZ_CHECK(line(t + ",\"release\":" + word(v & 16) + ",\"pedal\":" + word(v & 32) + "}"));
        } else {
            (void)line(in.part(n));
        }
        if (op & 1) h.request((op & 2) != 0, now);
        if (op & 4) h.engagement((op & 8) ? std::optional<std::int64_t>(op >> 4 & 7) : std::nullopt, now);
        const hold::Word w = h.at(now);
        FZ_CHECK(w.release_in_s >= -1 && w.release_in_s <= 3600 && hold::state_name(w.state) != nullptr);
        if (w.inhibited) FZ_CHECK(w.parked);
    }
}

}  // namespace

extern "C" int LLVMFuzzerTestOneInput(const std::uint8_t* data, std::size_t size) {
    static const std::string key(32, 'k');
    Bytes in(data, size);
    switch (in.num<std::uint8_t>() % 4) {
    case 0: {
        const std::string d = in.rest();
        const bool ask = hold::open_ask(key, d).has_value(), reply = hold::open_reply(key, d).has_value();
        FZ_CHECK(!(ask && reply) && (d.size() <= hold::DATAGRAM_MAX || !(ask || reply)));
        break;
    }
    case 1: sealed(key, in.part(hold::DATAGRAM_MAX - 65)); break;
    case 2: lines(in); break;
    default: {
        const std::int64_t wall = in.num<std::int64_t>();
        (void)hold::drive_requested(file_of(in.rest()) + "/net/tcp", wall);
    }
    }
    return 0;
}
