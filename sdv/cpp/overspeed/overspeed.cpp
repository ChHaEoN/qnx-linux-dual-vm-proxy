// overspeed.cpp -- see overspeed.hpp.
#include "overspeed.hpp"

#include <cmath>

#include "sdvcpp/json.hpp"

namespace sdv {
namespace overspeed {

const char* const APP_NAME = "overspeed-warning";

namespace {

bool digit(char c) { return c >= '0' && c <= '9'; }

// MAJOR.MINOR.PATCH, each 0..999 with no leading zero (the AppState schema's app_version).
bool version_ok(const std::string& v) {
    int parts = 0;
    std::size_t i = 0;
    for (;;) {
        const std::size_t from = i;
        while (i < v.size() && digit(v[i])) ++i;
        const std::size_t n = i - from;
        if (n == 0 || n > 3 || (n > 1 && v[from] == '0')) return false;
        if (++parts == 3) return i == v.size();
        if (i >= v.size() || v[i++] != '.') return false;
    }
}

bool int_in(const json::Value* v, int lo, int hi, int& out) {
    if (v == nullptr || !v->is_int() || v->i < lo || v->i > hi) return false;
    out = static_cast<int>(v->i);
    return true;
}

}  // namespace

bool parse_config(const std::string& text, Config& out, std::string& why) {
    json::Value doc;
    json::Limits limits;
    limits.max_bytes = 4096;
    if (!json::parse(text, doc, why, limits)) {
        why = "not one JSON document";
        return false;
    }
    if (!doc.is_object() || doc.o.size() != 4) {
        why = "not an object of its four fields";
        return false;
    }
    const json::Value* app = doc.get("app");
    if (app == nullptr || !app->is_string() || app->s != APP_NAME) {
        why = "app is not this app";
        return false;
    }
    const json::Value* version = doc.get("app_version");
    if (version == nullptr || !version->is_string() || !version_ok(version->s)) {
        why = "app_version is not MAJOR.MINOR.PATCH";
        return false;
    }
    Config c;
    c.app_version = version->s;
    if (!int_in(doc.get("limit_kmh"), LIMIT_MIN_KMH, LIMIT_MAX_KMH, c.limit_kmh)) {
        why = "limit_kmh is not a whole number of its range";
        return false;
    }
    if (!int_in(doc.get("margin_kmh"), 0, MARGIN_MAX_KMH, c.margin_kmh)) {
        why = "margin_kmh is not a whole number of its range";
        return false;
    }
    out = c;
    return true;
}

bool image_id_ok(const std::string& v) {
    if (v.size() != 71 || v.compare(0, 7, "sha256:") != 0) return false;
    return v.find_first_not_of("0123456789abcdef", 7) == std::string::npos;
}

bool loopback_target(const std::string& target) {
    std::size_t i = 0;
    for (int part = 0; part < 4; ++part) {
        const std::size_t from = i;
        int n = 0;
        while (i < target.size() && digit(target[i]) && i - from < 3) n = n * 10 + (target[i++] - '0');
        if (i == from || n > 255 || (part == 0 && n != 127)) return false;
        if (i >= target.size() || target[i++] != (part == 3 ? ':' : '.')) return false;
    }
    const std::size_t from = i;
    long port = 0;
    while (i < target.size() && digit(target[i]) && i - from < 5) port = port * 10 + (target[i++] - '0');
    return i == target.size() && i != from && target[from] != '0' && port >= 1 && port <= 65535;
}

std::optional<double> fresh_speed(bool have, double kmh, std::int64_t stamp_ns, std::int64_t now_ns) {
    if (!have || !std::isfinite(kmh) || kmh < 0.0 || kmh > SPEED_MAX_KMH) return std::nullopt;
    const std::int64_t age = now_ns - stamp_ns;
    if (age > INPUT_DEADLINE_NS || age < -FUTURE_NS) return std::nullopt;
    return kmh;
}

bool Decision::step(std::optional<double> kmh, std::int64_t mono_ns) {
    if (!kmh || *kmh <= limit_) {
        on_ = above_ = false;
        return on_;
    }
    if (*kmh > on_above_) {
        if (!above_) since_ns_ = mono_ns;
        above_ = true;
        if (mono_ns - since_ns_ >= ON_HOLD_NS) on_ = true;
    } else {
        above_ = false;
    }
    return on_;
}

const char* state_name(bool answered, bool fresh, bool stopping) {
    if (stopping) return "stopping";
    if (fresh) return "running";
    return answered ? "degraded" : "starting";
}

}  // namespace overspeed
}  // namespace sdv
