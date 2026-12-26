// fz_display.cpp -- the Display's service on the Orin: a request head from the network, telemetry records, databroker points
// through the record writer, and the cockpit agent's report.
//
// The record made of any points is one the reader accepts; an answer's body is as long as its header says.
#include <chrono>
#include <vector>

#include "cockpit.hpp"
#include "fz.hpp"
#include "http.hpp"
#include "record.hpp"
#include "sdvcpp/json.hpp"
#include "telemetry.hpp"

using namespace sdv;

namespace {

constexpr std::int64_t WALL_NS = 1700000000000000000;
constexpr int RECORDS = 16;                              // of one input: more reach nothing new and take longer

void check_snapshot(const display::Telemetry& t, double mono, double now) {
    const auto got = t.snapshot(mono, now);
    json::Value again;
    std::string err;
    FZ_CHECK(got.first == 200 || got.first == 503);
    FZ_CHECK(json::parse(json::dump(got.second), again, err));
}

void request(const std::string& text) {
    static const display::Site site = [] {
        display::Site s;
        s.assets["/"] = {"page", "text/html; charset=utf-8"};
        s.hosts = {"127.0.0.1:8088"};
        s.telemetry = [] { return std::make_pair(503, std::string("{}")); };
        return s;
    }();
    // the service hands over a head only when its empty line is there
    const std::size_t end = text.find("\r\n\r\n");
    const std::string head = (end == std::string::npos ? text : text.substr(0, end)) + "\r\n\r\n";
    const std::string out = display::answer(site, head);
    const std::size_t cut = out.find("\r\n\r\n");
    FZ_CHECK(out.compare(0, 9, "HTTP/1.1 ") == 0 && cut != std::string::npos);
    const std::string length = "\r\nContent-Length: " + std::to_string(out.size() - cut - 4) + "\r\n";
    FZ_CHECK(head.compare(0, 5, "HEAD ") == 0 || out.find(length) < cut);
    if (out.compare(9, 3, "200") == 0) FZ_CHECK(head.find("127.0.0.1:8088") != std::string::npos);
}

kuksa::Datapoint point(Bytes& in) {
    kuksa::Datapoint p;
    p.value.kind = static_cast<kuksa::Value::Kind>(in.num<std::uint8_t>() % 10);
    const std::uint64_t raw = in.num<std::uint64_t>();
    p.value.b = raw & 1;
    p.value.i = p.value.kind == kuksa::Value::Kind::Int32 ? static_cast<std::int32_t>(raw) : static_cast<std::int64_t>(raw);
    p.value.u = p.value.kind == kuksa::Value::Kind::Uint32 ? static_cast<std::uint32_t>(raw) : raw;
    std::memcpy(&p.value.d, &raw, sizeof raw);
    p.has_ts = in.num<std::uint8_t>() & 1;
    const std::int64_t seconds = in.num<std::int64_t>();
    p.ts_ns = kuksa::stamp_ns(seconds, in.num<std::int32_t>());
    return p;
}

}  // namespace

extern "C" int LLVMFuzzerTestOneInput(const std::uint8_t* data, std::size_t size) {
    Bytes in(data, size);
    const unsigned how = in.num<std::uint8_t>() % 4;
    if (how == 0) {
        request(in.rest());
    } else if (how == 1) {
        display::Telemetry t;
        double now = 1700000000.0, mono = 1000.0;
        for (int k = 0; in.left() != 0 && k < RECORDS; ++k) {
            now += in.num<std::uint16_t>() / 1000.0;
            mono += in.num<std::uint16_t>() / 1000.0;
            t.ingest(in.part(in.num<std::uint16_t>()), now, mono);
            check_snapshot(t, mono, now);
        }
    } else if (how == 2) {
        display::Telemetry t;
        std::int64_t read_ns = WALL_NS, seq = 0;
        for (int k = 0; in.left() != 0 && k < RECORDS; ++k) {
            display::Points points;
            for (kuksa::Datapoint& p : points) p = point(in);
            read_ns += 1000000 + std::int64_t{in.num<std::uint16_t>()} * 1000000;
            const double now = static_cast<double>(read_ns) / 1e9;
            FZ_CHECK(t.ingest(display::make_record(points, display::Alive{(seq & 1) != 0, (seq & 2) != 0, (seq & 4) != 0}, seq + 1, read_ns), now, now) == "accepted");
            ++seq;
            check_snapshot(t, now, now);
        }
    } else {
        const std::string text = in.rest();
        const std::string report = file_of(text) + "/net/tcp";
        const std::int64_t now = std::chrono::duration_cast<std::chrono::nanoseconds>(std::chrono::system_clock::now().time_since_epoch()).count();
        if (display::pi5_alive(report, now)) FZ_CHECK(text.size() <= display::REPORT_MAX_BYTES && text.find('{') != std::string::npos);
    }
    return 0;
}
