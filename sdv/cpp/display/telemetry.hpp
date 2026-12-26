// telemetry.hpp -- the record checks and each field's age (sdv/cpp/display): sdv/display/telemetry.py's port.
//
// telemetry.py is the reference; tests/test_sdv_display_egress.py holds the two together on its samples and on seeded
// records. It reads form v2 only, the one the egress writes itself. Held differences, each a whole record refused where
// the Python keeps some of it or names another reason:
//   - a v1 record is "bad-schema-version";
//   - an int outside int64 or a string with a lone surrogate is "not-json", a float that overflows is "non-finite";
//   - a record with a repeated key and a second fault after it is "duplicate-key".
// Times are Unix seconds and monotonic seconds, as in the Python; no clock is read here.
#ifndef DISPLAY_TELEMETRY_HPP
#define DISPLAY_TELEMETRY_HPP

#include <cstddef>
#include <map>
#include <optional>
#include <string>
#include <utility>
#include <vector>

#include "sdvcpp/json.hpp"

namespace sdv {
namespace display {

constexpr int SCHEMA_VERSION = 2;
constexpr std::size_t MAX_BYTES = 8192;
constexpr int MAX_DEPTH = 4;
constexpr double MAX_AGE_S = 1.5;
constexpr double HEARTBEAT_MAX_AGE_S = 3.0;
constexpr double FUTURE_TOLERANCE_S = 0.2;
constexpr const char* TAKEOVER = "takeover";              // the one value that outlives its age: sdv/display/README.md, The driving mode

class Telemetry {
public:
    // Checks one record read at wall time `now` and monotonic time `mono` and keeps what passes: "accepted", "duplicate"
    // or the reason the whole record is refused.
    std::string ingest(const std::string& raw, double now, double mono);
    // 200 and the fresh fields, or 503 and why nothing may be shown.
    std::pair<int, json::Value> snapshot(double mono, double now) const;

private:
    struct Held {
        json::Value value, sample;                       // the sample time as it was written
        double sample_t = 0.0, age0 = 0.0, mono0 = 0.0;
        std::optional<std::string> origin;
        double age(double mono, double now) const;
    };
    using Store = std::map<std::string, Held>;
    static void keep(Store& store, const std::string& name, const json::Value& value, const json::Value& t,
                     const std::optional<std::string>& origin, double now, double mono);

    Store fields_, beats_;
    std::optional<double> record_t_;
    std::int64_t seq_ = 0;
    std::string source_, content_;
    std::vector<std::string> invalid_;
};

}  // namespace display
}  // namespace sdv

#endif
