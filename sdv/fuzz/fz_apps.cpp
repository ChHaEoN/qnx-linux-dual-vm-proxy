// fz_apps.cpp -- the small services on the Orin: overspeed-warning's configuration and decision, the live record's inputs in
// sdv-cockpit-push (what `am` answers on the Pi 5, /proc/net/tcp, the databroker's values), and the drive state's lines.
#include <vector>

#include "cockpitpush.hpp"
#include "drive_lines.hpp"
#include "fz.hpp"
#include "overspeed.hpp"
#include "sdvcpp/kuksa.hpp"

using namespace sdv;

namespace {

constexpr std::int64_t WALL_NS = 1700000000000000000;

std::int64_t stamp(Bytes& in) {                          // any stamp the client gives, often one near the clock
    const std::int64_t s = in.num<std::int64_t>();
    const std::int32_t ns = in.num<std::int32_t>();
    return kuksa::stamp_ns(s & 1 ? s : 1700000000 + s % 4, ns);
}

void overspeed_app(Bytes& in) {
    overspeed::Config c;
    std::string why;
    if (!overspeed::parse_config(in.part(in.num<std::uint8_t>()), c, why)) {
        FZ_CHECK(!why.empty());
        c.limit_kmh = 50;
    }
    FZ_CHECK(c.limit_kmh >= overspeed::LIMIT_MIN_KMH && c.limit_kmh <= overspeed::LIMIT_MAX_KMH && c.margin_kmh >= 0 &&
             c.margin_kmh <= overspeed::MARGIN_MAX_KMH);
    overspeed::Decision d(c);
    std::int64_t mono = 0;
    while (in.left() != 0) {
        mono += in.num<std::uint32_t>();
        const double kmh = static_cast<double>(in.num<float>());
        const bool have = in.num<std::uint8_t>() & 1;
        const auto speed = overspeed::fresh_speed(have, kmh, stamp(in), WALL_NS);
        const bool on = d.step(speed, mono);
        FZ_CHECK(!on || (speed && *speed > c.limit_kmh));
    }
}

void cockpit_push(Bytes& in) {
    const std::string text = in.part(in.num<std::uint16_t>());
    const int code = cockpitpush::completion_code(text);
    FZ_CHECK(code >= -1 && code <= 999999);
    if (cockpitpush::cloud_word(text, 0) != cockpitpush::Tri::NoData) FZ_CHECK(text.find("\"up\"") != std::string::npos || text.find('\\') != std::string::npos);
    FZ_CHECK(cockpitpush::cloud_word(text, cockpitpush::LINK_MAX_AGE_NS + 1) == cockpitpush::Tri::NoData);
    cockpitpush::Live live;
    const std::string state = in.num<std::uint8_t>() & 1 ? "running" : in.part(8);
    const unsigned have = in.num<std::uint8_t>();
    const std::uint64_t limit = have & 8 ? in.num<std::uint64_t>() : in.num<std::uint8_t>();
    cockpitpush::set_overspeed(live, state, have & 1, have & 2, stamp(in), have & 4, limit, WALL_NS);
    live.cloud = static_cast<cockpitpush::Tri>(have >> 4 & 1);
    if (live.overspeed != cockpitpush::Tri::NoData)
        FZ_CHECK(state == "running" && (have & 5) == 5 && live.limit_kmh > 0 && static_cast<std::uint64_t>(live.limit_kmh) == limit);
    for (const std::string& word : cockpitpush::live_words(live)) FZ_CHECK(!word.empty());
}

void drive_lines(const std::string& text) {
    for (std::size_t from = 0; from < text.size();) {
        const std::size_t end = std::min(text.find('\n', from), text.size());
        const auto line = drive::line_of(text.substr(from, end - from));
        from = end + 1;
        if (line) FZ_CHECK(line->t_ms >= 0 && line->t_ms <= drive::T_MAX_MS && line->mode.mode >= 0 && line->mode.mode <= 255 && line->mrm >= 0 &&
                           line->report >= 0 && line->report <= 255);
    }
}

}  // namespace

extern "C" int LLVMFuzzerTestOneInput(const std::uint8_t* data, std::size_t size) {
    Bytes in(data, size);
    const unsigned how = in.num<std::uint8_t>() % 3;
    if (how == 0) overspeed_app(in);
    else if (how == 1) cockpit_push(in);
    else drive_lines(in.rest());
    return 0;
}
