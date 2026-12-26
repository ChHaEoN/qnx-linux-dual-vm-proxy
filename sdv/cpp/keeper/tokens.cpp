#include "tokens.hpp"

#include <sys/stat.h>
#include <unistd.h>

#include <algorithm>
#include <cstdio>
#include <ctime>
#include <vector>

#include "sdvcpp/fs.hpp"
#include "sdvcpp/json.hpp"
#include "sdvcpp/run.hpp"

namespace sdv {
namespace keeper {
namespace {

constexpr std::int64_t SEC = 1'000'000'000;
constexpr std::int64_t LOOK_NS = SEC;

std::string utc(std::int64_t s) {
    const std::time_t t = static_cast<std::time_t>(s);
    std::tm tm{};
    char out[32];
    gmtime_r(&t, &tm);
    std::strftime(out, sizeof out, "%Y-%m-%dT%H:%M:%SZ", &tm);
    return out;
}

std::string last_line(std::string s) {
    while (!s.empty() && s.back() == '\n') s.pop_back();
    return s.substr(s.rfind('\n') + 1).substr(0, 200);      // no '\n': npos + 1 is 0
}

}  // namespace

bool Tokens::read() {
    std::string text, err;
    json::Value v;
    if (fs::read_regular(dir_ + "/deployment.json", 1 << 16, text) != fs::ReadError::None || !json::parse(text, v, err)) return false;
    const json::Value *issued = v.get("issued"), *ends = v.get("ends");
    if (issued == nullptr || ends == nullptr || !issued->is_int() || !ends->is_int() || ends->i <= issued->i) return false;
    issued_ = issued->i;
    ends_ = ends->i;
    return true;
}

std::int64_t Tokens::stamp() const {
    struct stat st{};
    if (stat((dir_ + "/kuksa-can-provider/token").c_str(), &st) != 0) return 0;
    return static_cast<std::int64_t>(st.st_mtim.tv_sec) * SEC + st.st_mtim.tv_nsec;
}

std::int64_t Tokens::end() const {
    static const std::string digits = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_";
    std::string token, claims, err;
    if (fs::read_regular(dir_ + "/kuksa-can-provider/token", 1 << 13, token) != fs::ReadError::None) return 0;
    const std::size_t a = token.find('.'), b = a == std::string::npos ? a : token.find('.', a + 1);
    if (b == std::string::npos) return 0;
    unsigned held = 0, bits = 0;
    for (std::size_t i = a + 1; i < b; ++i) {
        const std::size_t d = digits.find(token[i]);
        if (d == std::string::npos) return 0;
        held = (held << 6 | static_cast<unsigned>(d)) & 0xffff;
        bits += 6;
        if (bits >= 8) claims += static_cast<char>(held >> (bits -= 8) & 0xff);
    }
    json::Value v;
    const json::Value* exp = json::parse(claims, v, err) ? v.get("exp") : nullptr;
    return exp != nullptr && exp->is_int() ? exp->i : 0;
}

std::string Tokens::poll(std::int64_t mono_ns, std::int64_t wall_ns) {
    if (mono_ns < next_) return "";
    next_ = mono_ns + LOOK_NS;
    const bool known = read();
    if (known && wall_ns / SEC < issued_ + (ends_ - issued_) / 2) {
        tries_ = 0;                                         // renewed by hand meanwhile, if there were any
        return "";
    }
    std::string why = "the deployment cannot be read";
    if (known) {
        char hours[32];
        std::snprintf(hours, sizeof hours, "%.9f", static_cast<double>(ends_ - issued_) / 3600);
        run::Options o;
        o.argv = {python_, "-B", tool_, "renew", dir_, "--hours", hours};
        o.timeout_s = RENEW_TIMEOUT_S;
        const run::Result r = run::run(o);
        if (r.how == run::Result::How::Exited && r.code == 0 && read()) {
            tries_ = 0;
            return "the tokens were renewed, they end " + utc(ends_);
        }
        why = r.how == run::Result::How::Exited ? last_line(r.err) : run::how_name(r.how);
    }
    next_ = mono_ns + std::min(RENEW_WAIT_MAX_NS, SEC << std::min(tries_++, 10));
    return "the tokens could not be renewed: " + why;
}

}  // namespace keeper
}  // namespace sdv
