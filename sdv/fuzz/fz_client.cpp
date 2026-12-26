// fz_client.cpp -- the claim node's client (ctlcore): the monitor's bytes on the link, whole, in parts, changed, stray or
// cut off, between Controls and steps of the clock.
//
// The link is a socket pair in place of the TCP one, so no port is opened. At every step each counted Control is in one place:
// replied, dropped, lost, queued or outstanding; a reply counts only when it is the request's own bytes with a verdict.
#include <cerrno>
#include <memory>
#include <vector>

#include <sys/socket.h>

#include "ctlcore/client.hpp"
#include "ctlcore/json.hpp"
#include "fz.hpp"

namespace {

constexpr std::size_t N = ctl::FRAME_TOTAL_BYTES;

ctl::Contract contract() {                               // the constants of the fixture's shape, profile 1 compiled
    using ctl::Num;
    ctl::Contract k;
    k.digest = 0x682F2F02u;
    k.dt_max_ms = Num::of_int(200);
    k.tol17 = Num::of_float(0.5);
    k.overspeed_factor = Num::of_float(1.2);
    k.overspeed_margin = Num::of_float(2.0);
    k.rollback_v = Num::of_float(0.5);
    ctl::Row r;
    r.l_mm = Num::of_int(2790);
    r.v_max = Num::of_float(25.0);
    r.a_max = Num::of_float(5.0);
    r.jerk_max = Num::of_float(80.0);
    r.steer_max = r.steer_rate_max = Num::of_float(1.0);
    r.lat_acc_max = Num::of_float(5.0);
    r.compiled = true;
    k.profiles[1] = r;
    k.compiled = {1};
    k.source_sha256 = std::string(64, '0');
    return k;
}

class Link : public ctl::Client {
public:
    using Client::Client;
    ~Link() override { hang_up(); }
    int answer = 0;                                      // of the next connect: 0, or an errno
    void say(const std::uint8_t* p, std::size_t n) {
        const ssize_t w = peer_ >= 0 ? ::send(peer_, p, n, MSG_NOSIGNAL | MSG_DONTWAIT) : 0;
        said_ += w > 0 ? w : 0;
    }
    void take() {                                        // the requests that wait, the last one kept
        std::uint8_t b[N];
        while (peer_ >= 0 && ::recv(peer_, b, N, MSG_DONTWAIT) == static_cast<ssize_t>(N)) last.assign(b, b + N);
    }
    void hang_up() {
        if (peer_ >= 0) ::close(peer_);
        peer_ = -1;
    }
    bool even() { return said_ == static_cast<long long>(N) * (replied() - replied_before_); }    // no byte said here waits for its reply's rest
    long long replied() { return view().counters[static_cast<std::size_t>(ctl::counter_index("replied"))]; }
    std::vector<std::uint8_t> last = std::vector<std::uint8_t>(N);

protected:
    int io_connect(int fd, const std::string&, int) override {
        if (answer != 0 && answer != EINPROGRESS) return answer;
        hang_up();
        int two[2];
        FZ_CHECK(::socketpair(AF_UNIX, SOCK_STREAM | SOCK_NONBLOCK | SOCK_CLOEXEC, 0, two) == 0);
        FZ_CHECK(::dup2(two[0], fd) == fd);
        ::close(two[0]);
        peer_ = two[1];
        said_ = 0;
        replied_before_ = replied();
        return answer;
    }

private:
    int peer_ = -1;
    long long said_ = 0, replied_before_ = 0;            // on this connection; before it
};

// Is r a whole answer to the request q: its bytes, but the verdict, the reason that goes with it and, on the stamp port, the times?
bool valid(const ctl::Frame& q, const std::vector<std::uint8_t>& r, bool stamp) {
    const std::size_t h = ctl::FRAME_HEADER_BYTES, verdict = h + ctl::P_VERDICT, reason = h + ctl::P_REASON;
    for (std::size_t i = 0; i < N; ++i)
        if (r[i] != q[i] && i != verdict && i != reason && !(stamp && i >= h + 8 && i < h + 24)) return false;
    return r[verdict] <= 1 && (r[verdict] == 0) == (r[reason] == 0);
}

double real(Bytes& in) { return static_cast<double>(in.num<float>()); }

}  // namespace

extern "C" int LLVMFuzzerTestOneInput(const std::uint8_t* data, std::size_t size) {
    static const ctl::Contract k = contract();
    Bytes in(data, size);
    const unsigned how = in.num<std::uint8_t>();
    ctl::Config cfg;
    cfg.host = "127.0.0.1";
    cfg.send_at_once = how & 1;
    cfg.stamp = how & 2;
    std::int64_t now = 1000000000000;
    const auto message = [](const std::string& text) {
        ctl::json::Value v;
        std::string err;
        FZ_CHECK(ctl::json::parse(text, v, err));
    };
    Link c(cfg, k, [&now] { return now; }, message);
    const auto n = [](const ctl::Counters& all, const char* name) { return all[static_cast<std::size_t>(ctl::counter_index(name))]; };
    for (int steps = 0; in.left() != 0 && steps < 200; ++steps) {
        const unsigned op = in.num<std::uint8_t>();
        const long long before = n(c.view().counters, "replied");
        if (op % 6 == 0) {
            ctl::Control u;
            u.stamp_ns = op & 64 ? in.num<std::int64_t>() : now;
            u.recv_ns = now;
            u.velocity = real(in);
            u.steering_tire_angle = real(in);
            u.is_defined_acceleration = op & 128;
            u.acceleration = u.is_defined_acceleration ? real(in) : 0.0;
            c.offer(u, op & 64 ? std::optional<ctl::Odometry>({real(in), now - in.num<std::uint32_t>()}) : std::nullopt);
        } else if (op % 6 == 1) {
            now += in.num<std::uint32_t>();
        } else if (op % 6 == 2) {                        // an answer to the last request, a byte of it changed or a part held back
            c.take();
            const auto asked = c.view().outstanding;
            const bool alone = asked && c.even() && std::equal(c.last.begin(), c.last.end(), asked->frame.begin());
            std::vector<std::uint8_t> r = c.last;
            r[ctl::FRAME_HEADER_BYTES + ctl::P_VERDICT] = op >> 6 & 1;
            r[ctl::FRAME_HEADER_BYTES + ctl::P_REASON] = op & 64 ? in.num<std::uint8_t>() : 0;
            if (op & 128) {
                const std::size_t at = in.num<std::uint8_t>() % N;
                r[at] = in.num<std::uint8_t>();
            }
            const std::size_t cut = op & 32 ? in.num<std::uint8_t>() % (N + 1) : N;
            c.say(r.data(), cut);
            c.wait(0.0);
            if (!(op & 16)) c.say(r.data() + cut, N - cut);
            c.wait(0.0);
            if (alone) FZ_CHECK(n(c.view().counters, "replied") == before + (cut + (op & 16 ? 0 : N - cut) == N && valid(asked->frame, r, cfg.stamp) ? 1 : 0));
        } else if (op % 6 == 3) {
            const std::string part = in.part(in.num<std::uint8_t>());
            c.say(reinterpret_cast<const std::uint8_t*>(part.data()), part.size());
        } else if (op % 6 == 4) {
            c.hang_up();
        } else {
            c.answer = op & 64 ? ECONNREFUSED : op & 128 ? EINPROGRESS : 0;
        }
        c.wait(0.0);
        const ctl::Client::View v = c.view();
        FZ_CHECK(n(v.counters, "controls") == n(v.counters, "packed"));
        FZ_CHECK(n(v.counters, "packed") == n(v.counters, "replied") + n(v.counters, "drop") + n(v.counters, "lost_on_reconnect") +
                                                (v.queued ? 1 : 0) + (v.outstanding ? 1 : 0));
        FZ_CHECK(n(v.counters, "replied") == n(v.counters, "accepted") + n(v.counters, "rejected"));
        FZ_CHECK(n(v.counters, "replied") <= before + 1 && n(v.counters, "replied") <= n(v.counters, "sends"));
        FZ_CHECK(n(v.counters, "sink_errors") == 0);
    }
    const ctl::Summary s = c.stop(false);
    FZ_CHECK(s.holds && !s.fatal);
    message(s.json);
    return 0;
}
