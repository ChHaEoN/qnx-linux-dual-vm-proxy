// telemetry.cpp -- the record checks and each field's age (sdv/cpp/display). See telemetry.hpp.
#include "telemetry.hpp"

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstdlib>

#include "sdvcpp/text.hpp"

namespace sdv {
namespace display {

using json::Value;

namespace {

constexpr std::int64_t SEQ_MAX = (std::int64_t{1} << 53) - 1;
constexpr double TIME_MAX = 1e11;
const std::vector<std::string> BOARDS = {"orin", "pi5", "pi4", "cluster"};

// One row for each field, in the order they are read and served.
struct Rule {
    const char* name;
    double lo, hi;                                       // a number's range, both ends in it
    std::vector<std::string> words;                      // an enum's words; empty for a number
};
const std::vector<Rule> RULES = {
    {"speed_kmh", 0.0, 300.0, {}},           {"gear", 0, 0, {"P", "R", "N", "D"}},
    {"mode", 0, 0, {"manual", "autonomous", TAKEOVER}},
    {"estop", 0, 0, {"engaged", "released"}}, {"hazard", 0, 0, {"on", "off"}},
    {"battery_pct", 0.0, 100.0, {}},         {"steering_deg", -90.0, 90.0, {}},
    {"steering_target_deg", -90.0, 90.0, {}}, {"orin_c", -40.0, 150.0, {}},
};

bool has(const std::vector<std::string>& in, const std::string& s) { return std::find(in.begin(), in.end(), s) != in.end(); }

bool is_takeover(const Value& v) { return v.is_string() && v.s == TAKEOVER; }
bool is_number(const Value& v) { return v.is_int() || (v.is_float() && std::isfinite(v.f)); }
double number(const Value& v) { return v.is_int() ? static_cast<double>(v.i) : v.f; }
bool is_time(const Value& v) { return is_number(v) && number(v) >= 0 && number(v) <= TIME_MAX; }

bool allowed(const Rule& r, const Value& v) {
    if (!r.words.empty()) return v.is_string() && has(r.words, v.s);
    return is_number(v) && number(v) >= r.lo && number(v) <= r.hi;
}

// telemetry.py's SOURCE_RE and ORIGIN_RE: a letter or digit, then at most `more` of the alphabet.
bool is_label(const std::string& s, std::size_t more) {
    auto alnum = [](char c) { return (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9'); };
    return !s.empty() && s.size() <= more + 1 && alnum(s[0]) &&
           std::all_of(s.begin(), s.end(), [&](char c) { return alnum(c) || std::string(" ._:=/+-").find(c) != std::string::npos; });
}

// The deepest nesting of objects and arrays, brackets inside strings not counted.
int depth_of(const std::string& text) {
    int depth = 0, peak = 0;
    bool in_str = false, escaped = false;
    for (char c : text) {
        if (in_str) {
            if (escaped) escaped = false;
            else if (c == '\\') escaped = true;
            else if (c == '"') in_str = false;
        } else if (c == '"') {
            in_str = true;
        } else if (c == '[' || c == '{') {
            peak = std::max(peak, ++depth);
        } else if (c == ']' || c == '}') {
            --depth;
        }
    }
    return peak;
}

// Why the strict reader refused the text, in telemetry.py's words.
std::string reason(const std::string& text, const std::string& err) {
    const std::string at_word = " at offset ";
    const std::size_t cut = err.rfind(at_word);
    const std::string what = err.substr(0, cut);
    if (what == "a duplicate key") return "duplicate-key";
    if (what == "a float out of range") return "non-finite";
    if (cut != std::string::npos) {
        const std::size_t at = std::strtoul(err.c_str() + cut + at_word.size(), nullptr, 10);
        for (const char* word : {"NaN", "Infinity", "-Infinity"})
            if (at <= text.size() && text.compare(at, std::string(word).size(), word) == 0) return "non-finite";
    }
    return "not-json";
}

const Value EMPTY = Value::object();

}  // namespace

double Telemetry::Held::age(double mono, double now) const {
    // never less than the wall clock's age either: the monotonic clock may stop while the host is suspended
    return std::max(age0 + std::max(0.0, mono - mono0), now - sample_t);
}

void Telemetry::keep(Store& store, const std::string& name, const Value& value, const Value& t,
                     const std::optional<std::string>& origin, double now, double mono) {
    const double at = number(t);
    auto it = store.find(name);
    if (it != store.end()) {
        const Held& held = it->second;
        // the same sample again, or an older one, refreshes nothing; of two modes at one time a takeover holds
        if (at < held.sample_t || (at == held.sample_t && (!is_takeover(value) || is_takeover(held.value)))) return;
    }
    Held h;
    h.value = value;
    h.sample = t;
    h.sample_t = at;
    h.age0 = std::max(0.0, now - at);
    h.mono0 = mono;
    h.origin = origin;
    store[name] = std::move(h);
}

std::string Telemetry::ingest(const std::string& raw, double now, double mono) {
    if (raw.size() > MAX_BYTES) return "too-large";
    if (text::utf8(text::decode_utf8_replace(raw)) != raw) return "not-utf8";
    if (depth_of(raw) > MAX_DEPTH) return "too-deep";
    Value doc;
    std::string err;
    if (!json::parse(raw, doc, err)) return reason(raw, err);
    if (!doc.is_object()) return "not-object";
    const Value* version = doc.get("schema_version");
    if (version == nullptr || !version->is_int() || version->i != SCHEMA_VERSION) return "bad-schema-version";
    const Value* stamp = doc.get("timestamp");
    if (stamp == nullptr || !is_time(*stamp)) return "bad-timestamp";
    const double ts = number(*stamp);
    if (ts > now + FUTURE_TOLERANCE_S) return "future";
    const Value* seq = doc.get("seq");
    if (seq == nullptr || !seq->is_int() || seq->i < 1 || seq->i > SEQ_MAX) return "bad-seq";
    const Value* source = doc.get("source");
    if (source == nullptr || !source->is_string() || !is_label(source->s, 47)) return "bad-source";
    const struct {
        const char* key;
        const char* code;
    } parts[] = {{"sampled_at", "bad-sampled-at"}, {"origin", "bad-origin"}, {"heartbeat", "bad-heartbeat"}};
    const Value* part[3] = {&EMPTY, &EMPTY, &EMPTY};
    for (int k = 0; k < 3; ++k) {
        const Value* v = doc.get(parts[k].key);
        if (v == nullptr) continue;
        if (!v->is_object()) return parts[k].code;
        part[k] = v;
    }
    Value rest = Value::object();
    for (const auto& member : doc.o)
        if (member.first != "timestamp") rest.set(member.first, member.second);
    const std::string content = json::dump(rest, true);
    if (record_t_) {
        if (ts < *record_t_) return "out-of-order";
        if (ts == *record_t_) return "duplicate";
        // the last record sent again with only a new timestamp is no new sample
        if (content == content_) return "restamped";
    }
    record_t_ = ts;
    seq_ = seq->i;
    source_ = source->s;
    content_ = content;
    invalid_.clear();
    for (const Rule& rule : RULES) {
        const Value* value = doc.get(rule.name);
        if (value == nullptr) continue;
        const Value* t = part[0]->get(rule.name);
        if (t == nullptr) t = stamp;
        if (!allowed(rule, *value) || !is_time(*t) || number(*t) > ts) {
            invalid_.push_back(rule.name);
            continue;
        }
        const Value* label = part[1]->get(rule.name);
        std::optional<std::string> origin;
        if (label != nullptr && label->is_string() && is_label(label->s, 63)) origin = label->s;
        keep(fields_, rule.name, *value, *t, origin, now, mono);
    }
    for (const auto& beat : part[2]->o) {
        if (!has(BOARDS, beat.first)) {
            if (!has(invalid_, "heartbeat.?")) invalid_.push_back("heartbeat.?");
        } else if (!is_time(beat.second) || number(beat.second) > now + FUTURE_TOLERANCE_S) {
            invalid_.push_back("heartbeat." + beat.first);
        } else {
            keep(beats_, beat.first, Value::boolean(true), beat.second, std::nullopt, now, mono);
        }
    }
    return "accepted";
}

std::pair<int, Value> Telemetry::snapshot(double mono, double now) const {
    auto ms = [](double age) { return Value::integer(static_cast<std::int64_t>(std::ceil(age * 1000))); };
    Value values = Value::object(), ages = Value::object(), origins = Value::object(), stale = Value::array();
    const Held* newest = nullptr;
    for (const Rule& rule : RULES) {
        auto it = fields_.find(rule.name);
        if (it == fields_.end()) continue;
        const Held& held = it->second;
        const double age = held.age(mono, now);
        if (age >= MAX_AGE_S) {
            stale.push(Value::string(rule.name));
            if (!is_takeover(held.value)) continue;      // a takeover stands until a newer mode ends it
        }
        values.set(rule.name, held.value);
        ages.set(rule.name, ms(age));
        if (held.origin) origins.set(rule.name, Value::string(*held.origin));
        if (newest == nullptr || held.sample_t > newest->sample_t) newest = &held;
    }
    Value out = Value::object();
    out.set("schema_version", Value::integer(SCHEMA_VERSION));
    if (newest == nullptr) {
        out.set("error", Value::string("no-fresh-data"));
        out.set("stale", stale);
        return {503, out};
    }
    Value beats = Value::object(), beat_ages = Value::object();
    for (const std::string& board : BOARDS) {
        auto it = beats_.find(board);
        if (it == beats_.end()) continue;
        const double age = it->second.age(mono, now);
        const bool ok = age < HEARTBEAT_MAX_AGE_S;
        beats.set(board, Value::string(ok ? "ok" : "late"));
        if (ok) beat_ages.set(board, ms(age));
    }
    out.set("input_version", Value::integer(SCHEMA_VERSION));
    out.set("timestamp", newest->sample);
    out.set("seq", Value::integer(seq_));
    out.set("source", Value::string(source_));
    for (const auto& member : values.o) out.set(member.first, member.second);
    out.set("age_ms", ages);
    out.set("origin", origins);
    out.set("heartbeat", beats);
    out.set("heartbeat_age_ms", beat_ages);
    out.set("stale", stale);
    Value invalid = Value::array();
    for (const std::string& name : invalid_) invalid.push(Value::string(name));
    out.set("invalid", invalid);
    return {200, out};
}

}  // namespace display
}  // namespace sdv
