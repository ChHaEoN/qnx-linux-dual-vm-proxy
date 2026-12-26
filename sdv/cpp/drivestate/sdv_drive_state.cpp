// sdv_drive_state.cpp -- sdv-drive-state: the producer of the cluster feed v2's engagement and takeover level, on the
// loopback databroker (sdv/cpp/drivestate). README.md has the rules.
//
//     sdv-drive-state live [--databroker 127.0.0.1:PORT]                    sdv_drive_node's lines on stdin
//     sdv-drive-state replay --recording F [--databroker 127.0.0.1:PORT]    the same lines from a file, at their times
//     sdv-drive-state --sources                                             the digest of the sources it was built from
//
// Every 100 ms it hands the lines that are due to drive_core and publishes the two paths, or nothing when there is no
// value, but for this: an engagement of 1 that it wrote before is taken back, its path is given no value. LIVE takes a
// line's t as the arrival on this host's monotonic clock, so a line that lay in the pipe is as old as it is. REPLAY starts
// at the first line's t and ends at the first tick that has delivered the last one.
//
// THE ORDER of a tick's publishes is level, engagement, level. The feeder sends an engaged state without a level as level 2,
// and the cluster holds a red request until the driver has the car, so neither a reader between two publishes nor one at the
// end of the stamps' life may find an engagement whose level is older than it. Where the level falls, the first is left out:
// a request is never read without its level.
//
// stdout carries one compact JSON line per change of the state and one of counts at the end; stderr a refusal. Neither
// holds an address or a path. Exit status: 0 at the input's end or on SIGINT or SIGTERM; 1 a line or a file refused, and
// then nothing more is published; 2 a command line not of the forms above.
#include <arpa/inet.h>
#include <poll.h>
#include <unistd.h>

#include <algorithm>
#include <cerrno>
#include <csignal>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <deque>
#include <memory>
#include <optional>
#include <string>
#include <vector>

#include "drive_clear.hpp"
#include "drive_core.hpp"
#include "drive_lines.hpp"
#include "sdvcpp/clock.hpp"
#include "sdvcpp/fs.hpp"
#include "sdvcpp/json.hpp"
#include "sdvcpp/kuksa.hpp"

#ifndef SDVCPP_SOURCES
#error "SDVCPP_SOURCES names the sources digest (build_image.py passes it)"
#endif

namespace {

namespace drive = sdv::drive;
using sdv::json::Value;

const char* const USAGE =
    "usage: sdv-drive-state live [--databroker 127.0.0.1:PORT]\n"
    "       sdv-drive-state replay --recording F [--databroker 127.0.0.1:PORT]\n";
const char* const P_ENGAGEMENT = "Vehicle.DualVm.DriveState.Engagement";
const char* const P_LEVEL = "Vehicle.DualVm.DriveState.TakeoverLevel";
constexpr std::int64_t NS_PER_MS = 1000000, TICK_NS = 100 * NS_PER_MS;                // design: the feeder's tick
constexpr double CALL_TIMEOUT_S = 0.05;                                               // design: three fit no worse than two ticks
constexpr std::size_t RECORDING_MAX_BYTES = std::size_t{64} << 20;                    // design

volatile std::sig_atomic_t g_stop = 0;
void on_signal(int) { g_stop = 1; }

struct Refused {
    int status;
    std::string why;
};

void emit(const Value& v) {
    std::printf("%s\n", sdv::json::dump(v).c_str());
    std::fflush(stdout);
}

Value event(const char* name) {
    Value v = Value::object();
    v.set("event", Value::string(name));
    return v;
}

// --- the lines ------------------------------------------------------------------------------------------------------------

// The lines in the order they came, each checked for its form and its place in time.
class Lines {
public:
    void add(const std::string& text) {
        ++n_;
        const auto line = drive::line_of(text);
        if (!line) throw Refused{1, "line " + std::to_string(n_) + " is not of the README's form: do the node or the recording and this program come from one tree?"};
        if (line->t_ms < last_ms_) throw Refused{1, "line " + std::to_string(n_) + " is earlier than the line before it"};
        last_ms_ = line->t_ms;
        due_.push_back(*line);
    }
    bool empty() const { return due_.empty(); }
    std::int64_t first_ms() const { return due_.front().t_ms; }
    // Hands over every line up to `now`; offset is what turns a line's t into the monotonic clock's.
    void deliver(drive::Drive& d, std::int64_t offset, std::int64_t now) {
        for (; !due_.empty() && due_.front().t_ms * NS_PER_MS + offset <= now; due_.pop_front())
            drive::deliver(d, due_.front().t_ms * NS_PER_MS + offset, due_.front());
    }

private:
    std::deque<drive::Line> due_;
    std::int64_t last_ms_ = 0;
    std::uint64_t n_ = 0;
};

Lines recording_of(const std::string& path) {
    std::string text;
    const sdv::fs::ReadError e = sdv::fs::read_regular(path, RECORDING_MAX_BYTES, text);
    if (e != sdv::fs::ReadError::None) throw Refused{1, std::string("the recording: ") + sdv::fs::read_error_name(e)};
    Lines out;
    for (std::size_t from = 0; from < text.size();) {
        const std::size_t end = std::min(text.find('\n', from), text.size());
        out.add(text.substr(from, end - from));
        from = end + 1;
    }
    if (out.empty()) throw Refused{1, "the recording holds no line"};
    return out;
}

// What stdin holds now, never waited for. False once it has ended; a last line with no newline is not a line.
bool read_stdin(std::string& rest, Lines& lines) {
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
        for (std::size_t end; (end = rest.find('\n', from)) != std::string::npos; from = end + 1)
            lines.add(rest.substr(from, end - from));
        rest.erase(0, from);
        if (rest.size() > drive::LINE_MAX_BYTES) throw Refused{1, "a line is longer than the README's form"};
    }
}

// --- the databroker ---------------------------------------------------------------------------------------------------------

class Publisher {
public:
    explicit Publisher(const std::string& databroker) : databroker_(databroker), client_(new sdv::kuksa::Client(databroker)) {}

    void publish(const drive::DriveState& s) {
        const bool falls = s.level < level_;
        level_ = std::max(level_, s.level);              // a tick that fails may still have written it
        engaged_ = engaged_ || s.engagement == drive::ENGAGE_ENGAGED;
        if ((falls || put(P_LEVEL, s.level)) && put(P_ENGAGEMENT, s.engagement) && put(P_LEVEL, s.level)) {
            ++published;
            level_ = s.level;
            engaged_ = s.engagement == drive::ENGAGE_ENGAGED;
            if (bad_) emit(event("publish-ok"));
            bad_ = false;
            return;
        }
        ++failed;                                        // the rest of this tick is left out, and the channel is new at the next
        client_.reset(new sdv::kuksa::Client(databroker_));
    }
    // There is no value (D2, D3): an engaged state that a reader may still find is not left to age. At each tick until it is done.
    void take_back() {
        if (engaged_ && said(P_ENGAGEMENT, drive::clear_value(databroker_, P_ENGAGEMENT, CALL_TIMEOUT_S))) engaged_ = false;
    }
    std::int64_t published = 0, failed = 0;

private:
    bool put(const char* path, int value) {
        sdv::kuksa::Value v;
        v.kind = sdv::kuksa::Value::Kind::Uint32;        // how the API carries a uint8
        v.u = static_cast<std::uint64_t>(value);
        return said(path, client_->publish_value(path, v, nullptr, CALL_TIMEOUT_S));
    }
    bool said(const char* path, const sdv::kuksa::Status& s) {
        if (!s.ok() && !bad_) {
            bad_ = true;
            Value e = event("publish-failed");
            e.set("path", Value::string(path));
            e.set("code", Value::string(s.message));
            emit(e);
        }
        return s.ok();
    }
    const std::string databroker_;
    std::unique_ptr<sdv::kuksa::Client> client_;
    bool bad_ = false;
    int level_ = drive::TAKEOVER_NONE;                   // the highest one a reader may find
    bool engaged_ = false;                               // a reader may find an engagement of 1
};

// HOST:PORT with a loopback IPv4 literal.
bool loopback_target(const std::string& target) {
    in_addr addr{};
    return sdv::kuksa::target_ok(target) && ::inet_pton(AF_INET, target.substr(0, target.rfind(':')).c_str(), &addr) == 1 &&
           ntohl(addr.s_addr) >> 24 == 127;
}

// --- the run -----------------------------------------------------------------------------------------------------------------

void say_state(const std::optional<drive::DriveState>& s) {
    Value e = event(s ? "state" : "no-value");
    if (s) {
        e.set("engagement", Value::integer(s->engagement));
        e.set("level", Value::integer(s->level));
    }
    emit(e);
}

int run(const std::vector<std::string>& args) {
    if (args.empty() || (args[0] != "live" && args[0] != "replay")) throw Refused{2, "live or replay"};
    const bool live = args[0] == "live";
    std::string recording, databroker;
    for (std::size_t i = 1; i < args.size(); i += 2) {
        std::string* value = args[i] == "--databroker" ? &databroker : args[i] == "--recording" && !live ? &recording : nullptr;
        if (value == nullptr || i + 1 == args.size() || !value->empty() || args[i + 1].empty())
            throw Refused{2, "an unknown, repeated or unfinished option"};
        *value = args[i + 1];
    }
    if (!live && recording.empty()) throw Refused{2, "--recording is required"};
    if (databroker.empty()) databroker = "127.0.0.1:55555";
    if (!loopback_target(databroker)) throw Refused{2, "--databroker is not a loopback IPv4 literal and a port"};
    const std::string no_token = sdv::kuksa::token_problem(databroker);
    if (!no_token.empty()) throw Refused{2, no_token};

    sdv::clock::init();
    Lines lines = live ? Lines() : recording_of(recording);
    struct sigaction sa {};
    sa.sa_handler = on_signal;
    ::sigaction(SIGINT, &sa, nullptr);
    ::sigaction(SIGTERM, &sa, nullptr);

    Publisher out(databroker);
    drive::Drive d;
    std::optional<std::optional<drive::DriveState>> said;
    std::string rest;
    std::int64_t none = 0;
    bool open = live;
    const std::int64_t start = sdv::clock::mono_ns();
    const std::int64_t offset = live ? 0 : start - lines.first_ms() * NS_PER_MS;
    emit(event("start"));
    for (std::int64_t tick = 0; g_stop == 0;) {
        const std::int64_t due = start + tick * TICK_NS;
        std::int64_t now = sdv::clock::mono_ns();
        if (now < due) {
            sdv::clock::sleep_ns(due - now);
            continue;
        }
        tick = (now - start) / TICK_NS + 1;              // a tick that was missed is not made up for
        if (open) {
            open = read_stdin(rest, lines);
            now = sdv::clock::mono_ns();
        }
        lines.deliver(d, offset, now);
        if (live && !lines.empty()) throw Refused{1, "a line is later than this host's monotonic clock"};
        if (live && !open) break;                        // the node is gone: its last word is not repeated
        const auto state = d.at(now);
        if (!said || !(*said == state)) say_state(state);
        said = state;
        if (state) {
            out.publish(*state);
        } else {
            out.take_back();
            ++none;
        }
        if (!live && lines.empty()) break;
    }
    Value e = event("stop");
    e.set("published", Value::integer(out.published));
    e.set("failed", Value::integer(out.failed));
    e.set("no_value", Value::integer(none));
    emit(e);
    return 0;
}

}  // namespace

int main(int argc, char** argv) {
    const std::vector<std::string> args(argv + 1, argv + argc);
    if (args.size() == 1 && args[0] == "--sources") {
        std::printf("%s\n", SDVCPP_SOURCES);
        return 0;
    }
    try {
        return run(args);
    } catch (const Refused& e) {
        std::fprintf(stderr, "%ssdv-drive-state: %s\n", e.status == 2 ? USAGE : "", e.why.c_str());
        return e.status;
    }
}
