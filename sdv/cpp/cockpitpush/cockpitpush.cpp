// cockpitpush.cpp -- see cockpitpush.hpp.
#include "cockpitpush.hpp"

#include <sstream>

#include "sdvcpp/json.hpp"

namespace sdv {
namespace cockpitpush {

const char* const COMPONENT = "sdv.cockpit/.LiveReceiver";
const char* const ACTION = "sdv.cockpit.action.LIVE";
const char* const UPDATE_COMPONENT = "sdv.cockpit/.UpdateReceiver";
const char* const UPDATE_ACTION = "sdv.cockpit.action.UPDATE";

void set_overspeed(Live& live, const std::string& state, bool have_warning, bool warning, std::int64_t stamp_ns, bool have_limit,
                   std::uint64_t limit, std::int64_t now_ns) {
    const std::int64_t age = now_ns - stamp_ns;
    const bool ok = state == "running" && have_warning && have_limit &&
                    limit >= static_cast<std::uint64_t>(LIMIT_MIN_KMH) &&
                    limit <= static_cast<std::uint64_t>(LIMIT_MAX_KMH) && age <= WARNING_AGE_NS && age >= -FUTURE_NS;
    live.overspeed = !ok ? Tri::NoData : warning ? Tri::Yes : Tri::No;
    live.limit_kmh = ok ? static_cast<int>(limit) : 0;
}

Tri cloud_word(const std::string& text, std::int64_t age_ns) {
    json::Value v;
    std::string err;
    json::Limits limits;
    limits.max_bytes = LINK_MAX_BYTES;
    if (age_ns > LINK_MAX_AGE_NS || age_ns < -LINK_AHEAD_NS || !json::parse(text, v, err, limits) || !v.is_object() || v.o.size() != 2)
        return Tri::NoData;
    const json::Value *version = v.get("version"), *up = v.get("up");
    if (version == nullptr || !version->is_int() || version->i != 1 || up == nullptr || !up->is_bool()) return Tri::NoData;
    return up->b ? Tri::Yes : Tri::No;
}

std::vector<std::string> live_words(const Live& live) {
    const auto word = [](Tri t, const char* yes, const char* no) {
        return std::string(t == Tri::NoData ? "no-data" : t == Tri::Yes ? yes : no);
    };
    std::vector<std::string> w = {"am", "broadcast", "-a", ACTION, "-n", COMPONENT, "--include-stopped-packages",
                                  "--es", "overspeed", word(live.overspeed, "on", "off")};
    if (live.overspeed != Tri::NoData) w.insert(w.end(), {"--es", "limit_kmh", std::to_string(live.limit_kmh)});
    w.insert(w.end(), {"--es", "cloud", word(live.cloud, "up", "down")});
    return w;
}

int completion_code(const std::string& out) {
    const std::string prefix = "Broadcast completed: result=";
    std::istringstream lines(out);
    std::string line;
    while (std::getline(lines, line)) {
        if (line.compare(0, prefix.size(), prefix) != 0) continue;
        std::size_t i = prefix.size();
        int code = 0;
        while (i < line.size() && line[i] >= '0' && line[i] <= '9' && i - prefix.size() < 6) code = code * 10 + (line[i++] - '0');
        return i == prefix.size() ? -1 : code;
    }
    return -1;
}

namespace {

std::string base64url(const std::string& in) {
    const char* const abc = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_";
    std::string out;
    unsigned bits = 0, n = 0;
    for (const char c : in) {
        bits = (bits << 8 | static_cast<unsigned char>(c)) & 0xffff;
        for (n += 8; n >= 6; n -= 6) out += abc[bits >> (n - 6) & 63];
    }
    if (n > 0) out += abc[bits << (6 - n) & 63];
    return out;
}

// Appends "key=text\n". False for a text that is missing, empty, too long or not printable ASCII.
bool put(std::string& lines, const char* key, const json::Value* v) {
    if (v == nullptr || !v->is_string() || v->s.empty() || v->s.size() > 200) return false;
    for (const char c : v->s)
        if (c < ' ' || c > '~') return false;
    lines += std::string(key) + "=" + v->s + "\n";
    return true;
}

bool put_all(std::string& lines, const char* key, const json::Value* v) {
    if (v == nullptr || !v->is_array() || v->a.size() > 4) return false;
    for (const json::Value& t : v->a)
        if (!put(lines, key, &t)) return false;
    return true;
}

bool put_int(std::string& lines, const char* key, const json::Value* v) {
    if (v == nullptr || !v->is_int() || v->i < 0) return false;
    lines += std::string(key) + "=" + std::to_string(v->i) + "\n";
    return true;
}

}  // namespace

bool read_update(const std::string& text, Update& out) {
    json::Value v;
    std::string err;
    json::Limits limits;
    limits.max_bytes = UPDATE_MAX_BYTES;
    if (!json::parse(text, v, err, limits) || !v.is_object()) return false;
    const json::Value *version = v.get("version"), *state = v.get("state"), *step = v.get("step"), *confirm = v.get("confirm"),
                      *info = v.get("information"), *function = info != nullptr ? info->get("function") : nullptr;
    if (version == nullptr || !version->is_int() || version->i != 1 || confirm == nullptr || !confirm->is_bool() ||
        info == nullptr || !info->is_object() || step == nullptr)
        return false;
    std::string lines;
    bool ok = put(lines, "state", state) && (step->is_null() || put(lines, "step", step)) && put_int(lines, "ask", v.get("ask")) &&
              put(lines, "statement", v.get("statement")) && put(lines, "app", v.get("app")) && put(lines, "version", v.get("app_version"));
    lines += std::string("confirm=") + (confirm->b ? "yes" : "no") + "\n";
    ok = ok && put(lines, "kind", info->get("kind")) && put(lines, "purpose", info->get("purpose")) &&
         put_all(lines, "change", info->get("changes")) && put_int(lines, "minutes", info->get("duration_min")) &&
         put_all(lines, "unavailable", info->get("unavailable")) && put_all(lines, "instruction", info->get("instructions")) &&
         (info->get("manual") == nullptr || put(lines, "manual", info->get("manual"))) &&
         (function == nullptr || (put(lines, "function", function) && function->s.size() <= 40));
    if (!ok) return false;
    out.state = state->s;
    out.statement = v.get("statement")->s;
    out.ask = v.get("ask")->i;
    out.confirm = confirm->b;
    out.lines = lines;
    return true;
}

std::vector<std::string> update_words(const Update& u, const std::string& nonce) {
    return {"am", "broadcast", "-a", UPDATE_ACTION, "-n", UPDATE_COMPONENT, "--include-stopped-packages",
            "--es", "update", base64url(u.lines), "--es", "nonce", nonce};
}

std::string update_answer(const Update& u, const std::string& nonce, const std::string& out, bool& strange) {
    strange = false;
    std::istringstream lines(out);
    std::string line;
    while (std::getline(lines, line)) {
        if (line.compare(0, 20, "Broadcast completed:") != 0) continue;
        const std::string offer = "data=\"" + std::to_string(u.ask) + " " + u.statement + " ", head = offer + nonce + " ";
        const std::size_t at = line.find(head);
        if (at == std::string::npos) {
            strange = line.find(offer) != std::string::npos;
            return "";
        }
        const std::size_t from = at + head.size(), to = line.find('"', from);
        const std::string word = to == std::string::npos ? "" : line.substr(from, to - from);
        return word == "shown" || word == "yes" || word == "no" ? word : "";
    }
    return "";
}

bool answer_open(const Update& u, const std::string& answer) {
    return u.state == "offered" && (answer.empty() || (answer == "shown" && u.confirm));
}

std::string answer_text(const Update& u, const std::string& answer) {
    json::Value v = json::Value::object();
    v.set("statement", json::Value::string(u.statement));
    v.set("ask", json::Value::integer(u.ask));
    v.set("answer", json::Value::string(answer));
    return json::dump(v, true);
}

bool Pacer::due(const Live& live, std::int64_t mono_ns) const {
    if (waiting(mono_ns)) return false;
    if (!have_ || failures_ > 0 || !(live == last_)) return true;
    return mono_ns - sent_ns_ >= (live.overspeed == Tri::Yes ? REFRESH_WARNING_NS : REFRESH_NS);
}

void Pacer::taken(const Live& live, std::int64_t mono_ns) {
    have_ = true;
    failures_ = 0;
    last_ = live;
    sent_ns_ = mono_ns;
}

void Pacer::failed(std::int64_t mono_ns) {
    if (failures_ < 2) ++failures_;
    failed_ns_ = mono_ns;
}

}  // namespace cockpitpush
}  // namespace sdv
