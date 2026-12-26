// fz_drive.cpp -- the drive state's program from its lines to the databroker: a recording or a pipe, its ticks and its writes.
//
// The clock and the databroker are this file's own: time passes where the program sleeps, and a write may fail, with or
// without having arrived. The input is a u8 of which run, then lines with the time between them. However the bytes are cut,
// the lines are the same; what is written is what the last lines say; and no reader finds a request without its level.
#include <csignal>

#define main drive_state_main
#define SDVCPP_SOURCES ""
#include "sdv_drive_state.cpp"
#undef main

#include "fz.hpp"

namespace {

struct World {
    Bytes* in = nullptr;
    std::int64_t now = 0;
    bool live = false, failing = false;
    int pipe = -1;
    std::int64_t offset = 0;                             // the clock's value at a line's t 0
    std::vector<std::pair<std::int64_t, std::string>> lines;     // of the README's form: t, text
    std::size_t given = 0, cut = 0;                      // live: the lines written so far, and the bytes of the next one
    int engagement = -1, level = -1;                     // what a reader of the databroker finds
};
World g;

std::string line(Bytes& in, std::int64_t t) {
    const unsigned how = in.num<std::uint8_t>(), more = in.num<std::uint8_t>();
    const std::string head = "{\"t\":" + std::to_string(t) + ",\"type\":";
    const char* const flag[] = {"false", "true"};
    const int odd = more >> 3 == 31 ? 200 : 0;
    switch (how % 8) {
    case 0: case 1: case 2: return head + "\"heartbeat\"}";
    case 3:
        return head + "\"control\",\"report\":" + std::to_string(odd ? odd : more & 1 ? drive::REPORT_MANUAL : more % 8) + "}";
    case 4: case 5:
        return head + "\"mode\",\"mode\":" + std::to_string(more % 5 + odd) + ",\"control\":" + flag[more >> 5 & 1 || more < 16] + ",\"transition\":" + flag[more >> 6 & 1] + "}";
    default: return head + "\"mrm\",\"state\":" + std::to_string(more % 5 + odd) + "}";
    }
}

// What the lines up to `now` say, read back from the last ones alone.
struct Said {
    int mode = -1, mrm = -1;
    bool engaged = false, beat = false, request = false;
    bool manual = false, driver = false;                 // the last report is MANUAL and no control on came after it; who has the car
};
Said said(std::int64_t now) {
    Said s;
    std::int64_t beat = 0;
    for (std::size_t i = 0; i < (g.live ? g.given : g.lines.size()); ++i) {        // live: those that are whole in the pipe
        const auto& l = g.lines[i];
        const std::int64_t at = l.first * NS_PER_MS + g.offset;
        if (at > now) break;
        const auto v = drive::line_of(l.second);
        FZ_CHECK(v.has_value());
        if (v->kind == drive::Line::Kind::Heartbeat) s.beat = true, beat = at;
        if (v->kind == drive::Line::Kind::Mode) s.mode = v->mode.mode, s.engaged = v->mode.mode == 2 && v->mode.control && !v->mode.transition;
        if (v->kind == drive::Line::Kind::Mrm) s.mrm = v->mrm;
        if (v->kind == drive::Line::Kind::Control) s.manual = v->report == drive::REPORT_MANUAL;
        if (v->kind == drive::Line::Kind::Mode && v->mode.mode >= 1 && v->mode.mode <= 4 && v->mode.control) s.manual = false;
        s.driver = s.manual || s.mode == 3 || s.mode == 4;
        if (s.mrm == 1 || s.driver) s.request = false;
        else if (s.mrm >= 2 && s.mrm <= 4) s.request = true;         // at the most: whether a mode allowed it is not asked
    }
    s.beat = s.beat && now - beat <= drive::HEARTBEAT_MAX_NS;
    return s;
}

// Live: some bytes of what the node writes until now, cut anywhere.
void write_some() {
    if (g.pipe < 0) return;
    for (;;) {
        if (g.given == g.lines.size()) {
            ::close(g.pipe);
            g.pipe = -1;
            return;
        }
        const auto& l = g.lines[g.given];
        if (l.first * NS_PER_MS > g.now) return;
        const std::string text = l.second + "\n";
        const unsigned how = g.in->num<std::uint8_t>();
        const std::size_t left = text.size() - g.cut, n = how < 200 ? left : 1 + how % left;
        FZ_CHECK(::write(g.pipe, text.data() + g.cut, n) == static_cast<ssize_t>(n));
        g.cut += n;
        if (n < left) return;
        g.cut = 0;
        ++g.given;
    }
}

}  // namespace

namespace sdv {
namespace clock {
void init() {}
const char* kind() { return "virtual"; }
std::int64_t mono_ns() { return g.now; }
std::int64_t wall_ns() { return g.now; }
void sleep_ns(std::int64_t ns) {
    FZ_CHECK(ns > 0 && ns <= TICK_NS);
    if (!g.failing && g.engagement == 1) {               // after a tick, engaged is found only while it is known
        const Said s = said(g.now);
        FZ_CHECK(s.beat && s.engaged && !s.driver && s.mrm == 1);
    }
    const unsigned late = g.in->num<std::uint8_t>();     // now and then the program is paused
    g.now += ns + (late > 240 ? (late - 240) * 40 * NS_PER_MS : 0);
    write_some();
}
}  // namespace clock
namespace kuksa {
struct Client::Impl {};
Client::Client(const std::string&) {}
Client::~Client() = default;
bool target_ok(const std::string& t) { return t.rfind(':') != std::string::npos; }
std::string token_problem(const std::string&) { return ""; }
Status Client::publish_value(const std::string& path, const Value& v, const std::int64_t*, double) {
    const unsigned how = g.failing ? g.in->num<std::uint8_t>() % 8 : 8;
    FZ_CHECK(v.kind == Value::Kind::Uint32 && (path == P_LEVEL || path == P_ENGAGEMENT));
    if (how != 0) {
        const int x = static_cast<int>(v.u);
        (path == P_LEVEL ? g.level : g.engagement) = x;
        FZ_CHECK(g.engagement != 2 || g.level == 2);     // a request is never found without its level
        const Said s = said(g.now);
        const bool request = path == P_LEVEL ? x == 2 : x == 2;
        FZ_CHECK(x >= 0 && x <= 2 && !(path == P_LEVEL && x == 1));
        if (request) FZ_CHECK(s.request);
        else FZ_CHECK(s.beat && s.mode >= 1 && s.mode <= 4 && s.mrm >= 1 && s.mrm <= 4 && (s.mrm == 1 || s.driver));
        if (path == P_ENGAGEMENT && !request) FZ_CHECK((x == 1) == (s.engaged && !s.driver));
    }
    Status s;
    if (how <= 1) s.code = 14, s.message = "UNAVAILABLE";
    return s;
}
}  // namespace kuksa
namespace drive {
kuksa::Status clear_value(const std::string&, const std::string& path, double) {
    const unsigned how = g.failing ? g.in->num<std::uint8_t>() % 8 : 8;
    FZ_CHECK(path == P_ENGAGEMENT && (g.failing || g.engagement == 1));      // only an engaged state is taken back, and once
    if (how != 0) g.engagement = -1;
    kuksa::Status s;
    if (how <= 1) s.code = 14, s.message = "UNAVAILABLE";
    return s;
}
}  // namespace drive
}  // namespace sdv

namespace {

void made(Bytes& in, std::int64_t t) {
    for (int n = 1 + in.num<std::uint8_t>() % 60; n > 0; --n) {
        const unsigned dt = in.num<std::uint8_t>();
        t += dt < 200 ? dt : (dt - 199) * 10;
        g.lines.emplace_back(t, line(in, t));
    }
}

int play(const std::vector<std::string>& args) {
    try {
        return run(args);
    } catch (const Refused&) {
        return -1;
    }
}

void replay(Bytes& in) {
    const std::int64_t first = in.num<std::uint32_t>();
    made(in, first);
    std::string text;
    for (const auto& l : g.lines) text += l.second + "\n";
    if (in.num<std::uint8_t>() & 1) text.pop_back();     // in a file the last line needs no newline
    g.now = std::int64_t{in.num<std::uint32_t>()} * 1000;
    g.offset = g.now - g.lines.front().first * NS_PER_MS;
    FZ_CHECK(play({"replay", "--recording", file_of(text) + "/net/tcp"}) == 0);
    FZ_CHECK(g.now >= g.lines.back().first * NS_PER_MS + g.offset);
}

void live(Bytes& in) {
    int ends[2];
    FZ_CHECK(::pipe(ends) == 0 && ::dup2(ends[0], STDIN_FILENO) == STDIN_FILENO);
    ::close(ends[0]);
    g.pipe = ends[1];
    g.live = true;
    g.now = (std::int64_t{1} << 40) + in.num<std::uint32_t>();
    made(in, g.now / NS_PER_MS);
    const std::int64_t last = g.lines.back().first * NS_PER_MS;
    FZ_CHECK(play({"live"}) == 0);
    FZ_CHECK(g.pipe < 0 && g.now >= last);               // it ends when the node has, not before
}

// Any bytes, or whole lines with bytes changed, once as a file and once through a pipe in parts.
void any(Bytes& in) {
    std::string text;
    if (in.num<std::uint8_t>() & 1) {
        made(in, in.num<std::uint8_t>());
        for (const auto& l : g.lines) text += l.second + "\n";
        for (int n = in.num<std::uint8_t>() % 3; n > 0; --n) {
            const std::size_t at = in.num<std::uint16_t>() % text.size();
            text[at] = static_cast<char>(in.num<std::uint8_t>());
        }
    } else {
        text = in.part(2000) + "\n";
    }
    bool good = true, same = true;
    drive::Drive a, b;
    try {
        Lines l = recording_of(file_of(text) + "/net/tcp");
        l.deliver(a, 0, INT64_MAX);
        FZ_CHECK(l.empty());
    } catch (const Refused&) {
        good = false;
    }
    int ends[2];
    FZ_CHECK(::pipe(ends) == 0 && ::dup2(ends[0], STDIN_FILENO) == STDIN_FILENO);
    ::close(ends[0]);
    Lines l;
    std::string rest;
    const bool whole = text.back() == '\n';
    try {
        for (std::size_t from = 0; from < text.size();) {
            const std::size_t n = std::min<std::size_t>(1 + in.num<std::uint8_t>(), text.size() - from);
            FZ_CHECK(::write(ends[1], text.data() + from, n) == static_cast<ssize_t>(n));
            from += n;
            FZ_CHECK(read_stdin(rest, l) && rest.size() <= drive::LINE_MAX_BYTES);
        }
        ::close(ends[1]);
        ends[1] = -1;
        FZ_CHECK(!read_stdin(rest, l) && (!whole || rest.empty()));
        l.deliver(b, 0, INT64_MAX);
    } catch (const Refused&) {
        same = false;
    }
    if (ends[1] >= 0) ::close(ends[1]);
    if (whole) FZ_CHECK(good == same);
    for (std::int64_t t = 0; good && same && whole && t < 40; ++t) FZ_CHECK(a.at(t * TICK_NS) == b.at(t * TICK_NS));
}

}  // namespace

extern "C" int LLVMFuzzerTestOneInput(const std::uint8_t* data, std::size_t size) {
    const Quiet out(1);
    Bytes in(data, size);
    g = World();
    g.in = &in;
    const unsigned how = in.num<std::uint8_t>();
    g.failing = how & 4;
    switch (how % 4) {
    case 0: replay(in); break;
    case 1:
    case 2: live(in); break;
    default: any(in); break;
    }
    return 0;
}
