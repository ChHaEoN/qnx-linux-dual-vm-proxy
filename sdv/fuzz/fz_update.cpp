// fz_update.cpp -- an update's text on its way to the driver, in sdv-cockpit-push: ota-lite's record, the words for the Pi 5's
// shell, and the app's answer.
//
// The input's first byte says what the rest is:
//   0  a record as it stands in update.json. One that is taken goes out as whole lines of plain characters, each key in its place;
//   1  the `information` of a release statement. What the check of a signed statement takes, the driver can be shown;
//   2  what `am` prints for an offer. An answer counts for its own offer only, and ota-lite's file says what the app said.
#include <vector>

#include "cockpitpush.hpp"
#include "fz.hpp"
#include "otapi5.hpp"
#include "sdvcpp/json.hpp"

using namespace sdv;
using cockpitpush::Update;

namespace {

const std::string HEX(64, 'a'), NONCE(32, '0');

// The bytes of base64url without padding, or a stop for any other character.
std::string decoded(const std::string& text) {
    const std::string abc = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_";
    std::string out;
    std::uint32_t bits = 0;
    int n = 0;
    for (const char c : text) {
        const std::size_t at = abc.find(c);
        FZ_CHECK(at != std::string::npos);
        bits = (bits << 6 | static_cast<std::uint32_t>(at)) & 0xFFFFFF;
        n += 6;
        if (n >= 8) n -= 8, out += static_cast<char>(bits >> n & 0xFF);
    }
    FZ_CHECK(n < 6 && (bits & ((1u << n) - 1)) == 0);
    return out;
}

void sent(const Update& u) {
    const std::vector<std::string> words = cockpitpush::update_words(u, NONCE);
    FZ_CHECK(words.size() == 13 && words.back() == NONCE && decoded(words[9]) == u.lines && !u.lines.empty() && u.lines.back() == '\n' && u.ask >= 0);
    const std::vector<std::string> order = {"state", "step", "ask", "statement", "app", "version", "confirm", "kind", "purpose", "change",
                                            "minutes", "unavailable", "instruction", "manual", "function"};
    std::size_t place = 0;
    std::vector<int> seen(order.size());
    for (std::size_t from = 0; from < u.lines.size();) {
        const std::size_t end = u.lines.find('\n', from), eq = u.lines.find('=', from);
        FZ_CHECK(eq < end && eq + 1 < end && end - eq <= 201);
        while (place < order.size() && order[place] != u.lines.substr(from, eq - from)) ++place;
        FZ_CHECK(place < order.size());                  // an unknown key, or one out of its place
        ++seen[place];
        for (std::size_t i = eq; i < end; ++i) FZ_CHECK(u.lines[i] >= ' ' && u.lines[i] <= '~');
        from = end + 1;
    }
    for (std::size_t i = 0; i < order.size(); ++i) {
        const bool many = order[i] == "change" || order[i] == "unavailable" || order[i] == "instruction";
        const bool open = many || order[i] == "step" || order[i] == "manual" || order[i] == "function";
        FZ_CHECK(seen[i] <= (many ? 4 : 1) && (open || seen[i] == 1));
    }
}

// ota-lite's record of an offer (ota_lite.Updater._make_offer) with this information.
std::string record(const json::Value& information) {
    json::Value v = json::Value::object();
    v.set("version", json::Value::integer(1));
    v.set("state", json::Value::string("offered"));
    v.set("step", json::Value::null());
    v.set("ask", json::Value::integer(1700000000));
    v.set("statement", json::Value::string("sha256:" + HEX));
    v.set("image_id", json::Value::string("sha256:" + HEX));
    v.set("app", json::Value::string("hard-brake-hazard"));
    v.set("app_version", json::Value::string("2.0.0"));
    v.set("confirm", json::Value::boolean(true));
    v.set("information", information);
    return json::dump(v, true);
}

json::Value read(const std::string& text) {
    json::Value v;
    std::string err;
    FZ_CHECK(json::parse(text, v, err));
    return v;
}

void information(const std::string& text) {
    json::Value info;
    std::string err;
    if (!json::parse(text, info, err)) return;
    json::Value st = read(
        "{\"statement\":\"sdv-ota-release/1\",\"app\":\"hard-brake-hazard\",\"version\":\"2.0.0\",\"image_id\":\"sha256:" + HEX +
        "\",\"manifest_digest\":\"sha256:" + HEX + "\",\"arch\":\"arm64\",\"host_role\":\"orin\",\"compat\":{\"l4t\":\"R39.2.1\","
        "\"vss_generation_digest\":\"sha256:" + HEX + "\",\"ota_lite_min\":\"1.2.0\"},\"allowed_scenarios\":[\"20990101-sigsim-42\"],"
        "\"sequence\":7,\"cloud_gate\":{\"record\":\"20990101T-ota-s1-gate\",\"run_id\":\"ota-s1-r1\"},\"companions\":[],"
        "\"not_after\":\"2099-01-31T00:00:00Z\"}");
    static const bool whole = otapi5::statement_form_ok(st);
    FZ_CHECK(whole);
    st.set("information", info);
    if (!otapi5::statement_form_ok(st)) return;
    Update u;
    FZ_CHECK(cockpitpush::read_update(record(info), u));
    sent(u);
}

void answer(Bytes& in) {
    Update u;
    const unsigned how = in.num<std::uint8_t>();
    const std::int64_t other = in.num<std::int64_t>();
    static const char* const states[] = {"offered", "waiting", "running", "applied"};
    static const char* const said[] = {"shown", "yes", "no", "Yes"};
    u.state = states[how & 3];
    u.confirm = how & 4;
    u.ask = 1700000000;
    u.statement = "sha256:" + HEX;
    const std::string word = how & 8 ? in.part(8) : said[how >> 4 & 3];
    const std::string offer = std::to_string(how & 64 ? other : u.ask) + " " + (how & 128 ? "sha256:" + std::string(64, 'b') : u.statement);
    const std::string head = in.part(in.num<std::uint8_t>());
    const std::string out = head + "Broadcast completed: result=1, data=\"" + offer + " " + NONCE + " " + word + "\"\n" + in.rest();
    bool strange = false;
    const std::string got = cockpitpush::update_answer(u, NONCE, out, strange);
    FZ_CHECK(got.empty() || !strange);
    FZ_CHECK(cockpitpush::update_answer(u, std::string(32, '1'), out, strange).empty() || out.find(std::string(32, '1')) != std::string::npos);
    FZ_CHECK(got.empty() || got == "shown" || got == "yes" || got == "no");
    if (!got.empty()) FZ_CHECK(out.find("\"" + std::to_string(u.ask) + " " + u.statement + " " + NONCE + " " + got + "\"") != std::string::npos);
    if (head.empty() && ((how & 64 && other != u.ask) || how & 128)) FZ_CHECK(got.empty());
    if (cockpitpush::answer_open(u, got)) FZ_CHECK(u.state == "offered" && got != "yes" && got != "no");
    if (got.empty()) return;
    const json::Value v = read(cockpitpush::answer_text(u, got));
    FZ_CHECK(v.o.size() == 3 && v.get("statement")->s == u.statement && v.get("ask")->i == u.ask && v.get("answer")->s == got);
}

}  // namespace

extern "C" int LLVMFuzzerTestOneInput(const std::uint8_t* data, std::size_t size) {
    Bytes in(data, size);
    const unsigned how = in.num<std::uint8_t>() % 3;
    if (how == 0) {
        Update u;
        if (cockpitpush::read_update(in.rest(), u)) sent(u);
    } else if (how == 1) {
        information(in.rest());
    } else {
        answer(in);
    }
    return 0;
}
