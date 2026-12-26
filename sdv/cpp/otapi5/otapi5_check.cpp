// otapi5_check.cpp -- the statement, the payload, the hand-over and the path rules of sdv-ota-pi5 (sdv/cpp/otapi5;
// the cpp-rewrite plan's CPP-C). See otapi5.hpp. Ports of release.py, pi5_payload.py and ota_manifest.inside, with the
// Python's refusal texts.
#include "otapi5.hpp"

#include <algorithm>
#include <cerrno>
#include <climits>
#include <cstring>
#include <ctime>
#include <dirent.h>
#include <fcntl.h>
#include <set>
#include <sys/stat.h>
#include <unistd.h>

#include <openssl/crypto.h>
#include <openssl/err.h>
#include <openssl/evp.h>
#include <openssl/pem.h>
#include <openssl/x509.h>

#include "sdvcpp/sha256.hpp"

namespace otapi5 {

using sdv::json::Value;

const char* const FORM_REFUSED = "the statement is outside the format";
const char* const LIST_NAME = "payload.lst";
const char* const HANDOVER_FORMAT = "sdv-ota-pi5-handover/1";

namespace {

const char* const STATEMENT_ID = "sdv-ota-release/1";
const unsigned char ED25519_SPKI_PREFIX[12] = {0x30, 0x2a, 0x30, 0x05, 0x06, 0x03, 0x2b, 0x65, 0x70, 0x03, 0x21, 0x00};

bool is_lower_hex(const std::string& s, std::size_t from, std::size_t n) {
    if (s.size() < from + n) return false;
    for (std::size_t i = from; i < from + n; ++i) {
        char c = s[i];
        if (!((c >= '0' && c <= '9') || (c >= 'a' && c <= 'f'))) return false;
    }
    return true;
}

bool is_digit(char c) { return c >= '0' && c <= '9'; }
bool is_lower(char c) { return c >= 'a' && c <= 'z'; }

// ^(0|[1-9][0-9]{0,2})$ at s[p..]; advances p
bool small_number(const std::string& s, std::size_t& p) {
    if (p >= s.size() || !is_digit(s[p])) return false;
    if (s[p] == '0') { ++p; return true; }
    std::size_t n = 0;
    while (p < s.size() && is_digit(s[p]) && n < 3) { ++p; ++n; }
    return true;
}

bool sha256_form(const std::string& s) { return s.size() == 71 && s.compare(0, 7, "sha256:") == 0 && is_lower_hex(s, 7, 64); }

bool name_form(const std::string& s) {                 // ^[a-z][a-z0-9]*(-[a-z][a-z0-9]*)*$, at most 32
    if (s.empty() || s.size() > 32 || !is_lower(s[0])) return false;
    for (std::size_t i = 1; i < s.size(); ++i) {
        char c = s[i];
        if (c == '-') {
            if (i + 1 >= s.size() || !is_lower(s[i + 1])) return false;
        } else if (!is_lower(c) && !is_digit(c)) {
            return false;
        }
    }
    return true;
}

bool version_form(const std::string& s) {
    std::size_t p = 0;
    for (int k = 0; k < 3; ++k) {
        if (k > 0) {
            if (p >= s.size() || s[p] != '.') return false;
            ++p;
        }
        if (!small_number(s, p)) return false;
    }
    return p == s.size();
}

bool l4t_form(const std::string& s) {                  // ^R[1-9][0-9]{0,2}[.](0|...)[.](0|...)$
    if (s.size() < 2 || s[0] != 'R' || s[1] < '1' || s[1] > '9') return false;
    std::size_t p = 1;
    if (!small_number(s, p)) return false;
    for (int k = 0; k < 2; ++k) {
        if (p >= s.size() || s[p] != '.') return false;
        ++p;
        if (!small_number(s, p)) return false;
    }
    return p == s.size();
}

bool scenario_form(const std::string& s) {             // ^[a-z0-9][a-z0-9-]{0,47}$
    if (s.empty() || s.size() > 48 || !(is_lower(s[0]) || is_digit(s[0]))) return false;
    for (char c : s)
        if (!(is_lower(c) || is_digit(c) || c == '-')) return false;
    return true;
}

bool record_name_form(const std::string& s) {          // ^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$
    auto alnum = [](char c) { return is_digit(c) || is_lower(c) || (c >= 'A' && c <= 'Z'); };
    if (s.empty() || s.size() > 64 || !alnum(s[0])) return false;
    for (char c : s)
        if (!(alnum(c) || c == '.' || c == '_' || c == '-')) return false;
    return true;
}

bool string_is(const Value* v, bool (*form)(const std::string&)) { return v != nullptr && v->is_string() && form(v->s); }

bool unique_strings(const Value& a) {
    std::set<std::string> seen;
    for (const auto& x : a.a)
        if (!seen.insert(sdv::json::dump(x, true)).second) return false;
    return true;
}

bool has_float(const Value& v) {
    if (v.is_float()) return true;
    for (const auto& x : v.a)
        if (has_float(x)) return true;
    for (const auto& kv : v.o)
        if (has_float(kv.second)) return true;
    return false;
}

// Python's str.decode("utf-8") strict: no overlong form, no surrogate, nothing above U+10FFFF
bool utf8_strict(const std::string& s) {
    std::size_t i = 0, n = s.size();
    while (i < n) {
        unsigned char c = static_cast<unsigned char>(s[i]);
        if (c < 0x80) { ++i; continue; }
        int len;
        unsigned int cp;
        if (c >= 0xC2 && c <= 0xDF) { len = 2; cp = c & 0x1F; }
        else if (c >= 0xE0 && c <= 0xEF) { len = 3; cp = c & 0x0F; }
        else if (c >= 0xF0 && c <= 0xF4) { len = 4; cp = c & 0x07; }
        else return false;
        if (i + static_cast<std::size_t>(len) > n) return false;
        for (int k = 1; k < len; ++k) {
            unsigned char d = static_cast<unsigned char>(s[i + static_cast<std::size_t>(k)]);
            if ((d & 0xC0) != 0x80) return false;
            cp = (cp << 6) | (d & 0x3F);
        }
        if ((len == 3 && (cp < 0x800 || (cp >= 0xD800 && cp < 0xE000))) || (len == 4 && (cp < 0x10000 || cp > 0x10FFFF)))
            return false;
        i += static_cast<std::size_t>(len);
    }
    return true;
}

}  // namespace

// An exact read of a regular file opened without following a link and without blocking; the Python's text
// "<what> cannot be opened as a regular file (<strerror>)", "<what> is not a regular file", "<what> is over N bytes".
bool read_bounded(const std::string& path, std::size_t limit, const std::string& what, std::string& out, std::string& refused) {
    out.clear();
    int fd = ::open(path.c_str(), O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC);
    if (fd < 0) {
        refused = what + " cannot be opened as a regular file (" + strerror_text(errno) + ")";
        return false;
    }
    struct stat st {};
    if (::fstat(fd, &st) != 0 || !S_ISREG(st.st_mode)) {
        ::close(fd);
        refused = what + " is not a regular file";
        return false;
    }
    char buf[65536];
    while (out.size() <= limit) {
        std::size_t want = std::min(sizeof buf, limit + 1 - out.size());
        ssize_t r = ::read(fd, buf, want);
        if (r < 0 && errno == EINTR) continue;
        if (r < 0) {
            int e = errno;
            ::close(fd);
            throw OsError{errno_kind(e)};
        }
        if (r == 0) break;
        out.append(buf, static_cast<std::size_t>(r));
    }
    ::close(fd);
    if (out.size() > limit) {
        refused = what + " is over " + std::to_string(limit) + " bytes";
        return false;
    }
    return true;
}

// --- errors ------------------------------------------------------------------------------------------------------------

std::string errno_kind(int e) {
    switch (e) {
        case EAGAIN: case EALREADY: case EINPROGRESS: return "BlockingIOError";
        case ECHILD: return "ChildProcessError";
        case EPIPE: case ESHUTDOWN: return "BrokenPipeError";
        case ECONNABORTED: return "ConnectionAbortedError";
        case ECONNREFUSED: return "ConnectionRefusedError";
        case ECONNRESET: return "ConnectionResetError";
        case EEXIST: return "FileExistsError";
        case ENOENT: return "FileNotFoundError";
        case EINTR: return "InterruptedError";
        case EISDIR: return "IsADirectoryError";
        case ENOTDIR: return "NotADirectoryError";
        case EACCES: case EPERM: return "PermissionError";
        case ESRCH: return "ProcessLookupError";
        case ETIMEDOUT: return "TimeoutError";
        default: return "OSError";
    }
}

std::string strerror_text(int e) {
    char buf[256];
    return std::string(strerror_r(e, buf, sizeof buf));     // glibc's: os.strerror's text
}

// --- release.py --------------------------------------------------------------------------------------------------------

bool release_parse(const std::string& data, const std::string& what, Value& out, std::string& refused) {
    if (data.size() > STATEMENT_MAX) {
        refused = "the " + what + " is over " + std::to_string(STATEMENT_MAX) + " bytes";
        return false;
    }
    if (!utf8_strict(data)) {
        refused = "the " + what + " is not UTF-8";
        return false;
    }
    std::string err;
    sdv::json::Limits lim;
    lim.max_bytes = STATEMENT_MAX;
    if (!sdv::json::parse(data, out, err, lim)) {
        refused = err.compare(0, 15, "a duplicate key") == 0 ? "the " + what + " holds a duplicate key" : "the " + what + " is not JSON";
        return false;
    }
    if (!out.is_object()) {
        refused = "the " + what + " is not one JSON object";
        return false;
    }
    return true;
}

bool canonical(const Value& v, std::string& out, std::string& refused) {
    if (has_float(v)) {
        refused = "a float has no canonical encoding";
        return false;
    }
    out = sdv::json::dump(v, true);
    return true;
}

bool parse_time(const std::string& t, std::int64_t& epoch_s) {
    // the schema's pattern ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$, then strptime's rules
    if (t.size() != 20 || t[4] != '-' || t[7] != '-' || t[10] != 'T' || t[13] != ':' || t[16] != ':' || t[19] != 'Z')
        return false;
    for (std::size_t i : {0u, 1u, 2u, 3u, 5u, 6u, 8u, 9u, 11u, 12u, 14u, 15u, 17u, 18u})
        if (!is_digit(t[i])) return false;
    auto num = [&](std::size_t at, std::size_t n) {
        int v = 0;
        for (std::size_t i = at; i < at + n; ++i) v = v * 10 + (t[i] - '0');
        return v;
    };
    int y = num(0, 4), mo = num(5, 2), d = num(8, 2), h = num(11, 2), mi = num(14, 2), s = num(17, 2);
    static const int days[12] = {31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31};
    bool leap = (y % 4 == 0 && y % 100 != 0) || y % 400 == 0;
    if (y < 1 || mo < 1 || mo > 12 || d < 1 || d > days[mo - 1] + ((mo == 2 && leap) ? 1 : 0) || h > 23 || mi > 59 || s > 61)
        return false;
    if (s > 59) return false;                           // strptime takes 60 and 61; datetime() refuses them
    // days from the civil date (H. Hinnant's algorithm), proleptic Gregorian as datetime is
    int yy = y - (mo <= 2 ? 1 : 0);
    long long era = (yy >= 0 ? yy : yy - 399) / 400;
    long long yoe = yy - era * 400;
    long long doy = (153 * (mo + (mo > 2 ? -3 : 9)) + 2) / 5 + d - 1;
    long long doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    long long z = era * 146097 + doe - 719468;
    epoch_s = z * 86400 + h * 3600 + mi * 60 + s;
    return true;
}

// release.schema.json's $defs/text: 1 to 200 printable ASCII characters, no space at either end
static bool text_form(const std::string& s) {
    return !s.empty() && s.size() <= 200 && s.front() != ' ' && s.back() != ' ' &&
           std::all_of(s.begin(), s.end(), [](char c) { return c >= ' ' && c <= '~'; });
}

static bool texts_ok(const Value* v, std::size_t min) {
    return v != nullptr && v->is_array() && v->a.size() >= min && v->a.size() <= 4 && unique_strings(*v) &&
           std::all_of(v->a.begin(), v->a.end(), [](const Value& x) { return x.is_string() && text_form(x.s); });
}

// $defs/information: the payload's push shows it to nobody; it holds the form, as the signer does
static bool information_ok(const Value& i) {
    if (!i.is_object()) return false;
    const Value* manual = i.get("manual");
    const Value* function = i.get("function");
    if (i.o.size() != 6u + (manual != nullptr ? 1u : 0u) + (function != nullptr ? 1u : 0u)) return false;
    if (function != nullptr && !(string_is(function, text_form) && function->s.size() <= 40)) return false;
    const Value* kind = i.get("kind");
    const Value* min = i.get("duration_min");
    return string_is(i.get("purpose"), text_form) && (manual == nullptr || string_is(manual, text_form)) &&
           kind != nullptr && kind->is_string() &&
           (kind->s == "recall" || kind->s == "safety" || kind->s == "security" || kind->s == "function") &&
           min != nullptr && min->is_int() && min->i >= 1 && min->i <= 600 && texts_ok(i.get("changes"), 1) &&
           texts_ok(i.get("unavailable"), 0) && texts_ok(i.get("instructions"), 1);
}

// `rxswin`: a regulation (R and its number) and its code, empty while none is assigned
static bool rxswin_ok(const Value& r) {
    if (!r.is_array() || r.a.empty() || r.a.size() > 8) return false;
    for (std::size_t n = 0; n < r.a.size(); ++n) {
        const Value& x = r.a[n];
        if (!x.is_object() || x.o.size() != 2) return false;
        const Value* reg = x.get("regulation");
        const Value* code = x.get("code");
        if (reg == nullptr || !reg->is_string() || code == nullptr || !code->is_string()) return false;
        const std::string& g = reg->s;
        if (g.size() < 2 || g.size() > 4 || g[0] != 'R' || g[1] == '0' || !std::all_of(g.begin() + 1, g.end(), is_digit))
            return false;
        if (code->s.size() > 40 || !std::all_of(code->s.begin(), code->s.end(), [](char c) {
                return is_digit(c) || (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || c == '.' || c == '_' || c == '/' ||
                       c == ' ' || c == '-';
            }))
            return false;
        for (std::size_t m = 0; m < n; ++m)
            if (r.a[m].get("regulation")->s == g && r.a[m].get("code")->s == code->s) return false;
    }
    return true;
}

// release.FIELDS_MIN, 1.2.0: the first ota-lite that reads `information` and `rxswin`
static bool at_least(const std::string& v, int major, int minor) {
    const std::size_t dot = v.find('.');
    const int have = std::stoi(v.substr(0, dot));
    return have > major || (have == major && std::stoi(v.substr(dot + 1)) >= minor);
}

// `companion_gates`: one gate for each companion of a release and none beside; release.COMPANION_GATES_MIN is 1.3.0
static bool companion_gates_ok(const Value* gates, const Value& comp, bool test, const std::string& min) {
    if (gates == nullptr) return test || comp.a.empty();
    if (test || !gates->is_array() || gates->a.empty() || gates->a.size() != comp.a.size() || !at_least(min, 1, 3)) return false;
    std::vector<std::string> named, want;
    for (const Value& g : gates->a) {
        if (!g.is_object() || g.o.size() != 3 || !string_is(g.get("companion"), sha256_form) ||
            !string_is(g.get("record"), record_name_form) || !string_is(g.get("run_id"), record_name_form))
            return false;
        named.push_back(g.get("companion")->s);
    }
    for (const Value& c : comp.a) want.push_back(c.s);
    std::sort(named.begin(), named.end());
    std::sort(want.begin(), want.end());
    return named == want;
}

bool statement_form_ok(const Value& st) {
    static const char* const required[] = {"statement", "app", "version", "image_id", "manifest_digest", "arch", "host_role",
                                           "compat", "allowed_scenarios", "sequence", "companions", "not_after"};
    static const char* const known[] = {"statement", "test", "app", "version", "image_id", "manifest_digest", "arch",
                                        "host_role", "compat", "allowed_scenarios", "sequence", "cloud_gate", "companions",
                                        "not_after", "information", "rxswin", "companion_gates"};
    if (!st.is_object()) return false;
    for (const char* k : required)
        if (st.get(k) == nullptr) return false;
    for (const auto& kv : st.o)
        if (std::find_if(std::begin(known), std::end(known), [&](const char* k) { return kv.first == k; }) == std::end(known))
            return false;
    const Value* v = st.get("statement");
    if (!v->is_string() || v->s != STATEMENT_ID) return false;
    const Value* test = st.get("test");
    if (test != nullptr && !(test->is_bool() && test->b)) return false;
    if (!string_is(st.get("app"), name_form) || !string_is(st.get("version"), version_form)) return false;
    if (!string_is(st.get("image_id"), sha256_form) || !string_is(st.get("manifest_digest"), sha256_form)) return false;
    v = st.get("arch");
    if (!v->is_string() || v->s != "arm64") return false;
    v = st.get("host_role");
    if (!v->is_string() || v->s != "orin") return false;
    const Value* c = st.get("compat");
    if (!c->is_object() || c->o.size() != 3 || !string_is(c->get("l4t"), l4t_form) ||
        !string_is(c->get("vss_generation_digest"), sha256_form) || !string_is(c->get("ota_lite_min"), version_form))
        return false;
    const Value* sc = st.get("allowed_scenarios");
    if (!sc->is_array() || sc->a.empty() || sc->a.size() > 64 || !unique_strings(*sc)) return false;
    for (const auto& x : sc->a)
        if (!x.is_string() || !scenario_form(x.s)) return false;
    v = st.get("sequence");
    if (!v->is_int() || v->i < 1 || v->i > 9007199254740991LL) return false;
    const Value* gate = st.get("cloud_gate");
    if (gate != nullptr && (!gate->is_object() || gate->o.size() != 2 || !string_is(gate->get("record"), record_name_form) ||
                            !string_is(gate->get("run_id"), record_name_form)))
        return false;
    const Value* comp = st.get("companions");
    if (!comp->is_array() || comp->a.size() > 8 || !unique_strings(*comp)) return false;
    for (const auto& x : comp->a)
        if (!x.is_string() || !sha256_form(x.s)) return false;
    std::int64_t when = 0;
    v = st.get("not_after");
    if (!v->is_string() || !parse_time(v->s, when)) return false;
    const Value* info = st.get("information");
    const Value* rx = st.get("rxswin");
    if ((info != nullptr && !information_ok(*info)) || (rx != nullptr && !rxswin_ok(*rx))) return false;
    if ((info != nullptr || rx != nullptr) && !at_least(c->get("ota_lite_min")->s, 1, 2)) return false;
    if (test != nullptr) {
        if (gate != nullptr) return false;              // then: not required cloud_gate
    } else if (gate == nullptr) {                       // else: cloud_gate required
        return false;
    }
    return companion_gates_ok(st.get("companion_gates"), *comp, test != nullptr, c->get("ota_lite_min")->s);
}

bool image_id_ok(const Value* v) { return v != nullptr && v->is_string() && sha256_form(v->s); }

bool verify(const std::string& data, const std::string& sig, const std::string& pub_path, const std::string& pin,
            std::int64_t now_ns, Value& st, std::string& refused) {
    if (data.size() > STATEMENT_MAX) {
        refused = "the statement is over " + std::to_string(STATEMENT_MAX) + " bytes";
        return false;
    }
    if (sig.size() != SIG_BYTES) {
        refused = "the signature is not " + std::to_string(SIG_BYTES) + " bytes";
        return false;
    }
    // the public key: openssl pkey -pubin -in KEY -pubout -outform DER, as release.public_key_der reads it
    std::string pem;
    {
        int fd = ::open(pub_path.c_str(), O_RDONLY | O_CLOEXEC | O_NONBLOCK);
        struct stat sb {};
        bool ok = fd >= 0 && ::fstat(fd, &sb) == 0 && S_ISREG(sb.st_mode);
        char buf[4096];
        while (ok && pem.size() <= KEY_FILE_MAX) {
            ssize_t r = ::read(fd, buf, sizeof buf);
            if (r < 0 && errno == EINTR) continue;
            if (r < 0) { ok = false; break; }
            if (r == 0) break;
            pem.append(buf, static_cast<std::size_t>(r));
        }
        if (fd >= 0) ::close(fd);
        if (!ok || pem.size() > KEY_FILE_MAX) {
            refused = "openssl cannot read the key";
            return false;
        }
    }
    // openssl pkey -pubin reads PEM or DER: PEM first, then the same bytes as a DER SubjectPublicKeyInfo
    BIO* bio = BIO_new_mem_buf(pem.data(), static_cast<int>(pem.size()));
    EVP_PKEY* key = bio != nullptr ? PEM_read_bio_PUBKEY(bio, nullptr, nullptr, nullptr) : nullptr;
    if (bio != nullptr) BIO_free(bio);
    if (key == nullptr) {
        const unsigned char* p = reinterpret_cast<const unsigned char*>(pem.data());
        key = d2i_PUBKEY(nullptr, &p, static_cast<long>(pem.size()));   // bytes after it are ignored, as openssl pkey does
    }
    ERR_clear_error();
    if (key == nullptr) {
        refused = "openssl cannot read the key";
        return false;
    }
    unsigned char* der = nullptr;
    int der_len = i2d_PUBKEY(key, &der);
    std::string spki = der_len > 0 ? std::string(reinterpret_cast<const char*>(der), static_cast<std::size_t>(der_len)) : "";
    if (der != nullptr) OPENSSL_free(der);
    if (spki.size() != sizeof ED25519_SPKI_PREFIX + 32 ||
        std::memcmp(spki.data(), ED25519_SPKI_PREFIX, sizeof ED25519_SPKI_PREFIX) != 0) {
        EVP_PKEY_free(key);
        refused = "the key is not an Ed25519 key";
        return false;
    }
    if ("sha256:" + sdv::sha256_hex(spki) != pin) {             // the pin in key_pin's form, as the manifest holds it
        EVP_PKEY_free(key);
        refused = "the public key is not the pinned key";
        return false;
    }
    EVP_MD_CTX* ctx = EVP_MD_CTX_new();
    bool good = ctx != nullptr && EVP_DigestVerifyInit(ctx, nullptr, nullptr, nullptr, key) == 1 &&
                EVP_DigestVerify(ctx, reinterpret_cast<const unsigned char*>(sig.data()), sig.size(),
                                 reinterpret_cast<const unsigned char*>(data.data()), data.size()) == 1;
    if (ctx != nullptr) EVP_MD_CTX_free(ctx);
    EVP_PKEY_free(key);
    if (!good) {
        refused = "the signature does not verify under the public key";
        return false;
    }
    if (!release_parse(data, "statement", st, refused)) return false;
    std::string canon;
    if (!canonical(st, canon, refused)) return false;
    if (canon != data) {
        refused = "the signed bytes are not the statement's canonical encoding";
        return false;
    }
    if (!statement_form_ok(st)) {
        refused = FORM_REFUSED;
        return false;
    }
    std::int64_t not_after = 0;
    parse_time(st.get("not_after")->s, not_after);
    if (now_ns / 1000000000 >= not_after) {
        refused = "the statement's not_after has passed";
        return false;
    }
    return true;
}

// --- pi5_payload.py ----------------------------------------------------------------------------------------------------

namespace {

bool name_ok(const std::string& n) {                    // [A-Za-z0-9_-][A-Za-z0-9._-]{0,63}, not a reserved name
    auto ch = [](char c) { return is_digit(c) || is_lower(c) || (c >= 'A' && c <= 'Z') || c == '_' || c == '-'; };
    if (n.empty() || n.size() > 64 || !ch(n[0])) return false;
    for (char c : n)
        if (!(ch(c) || c == '.')) return false;
    return n != LIST_NAME && n != "statement.json" && n != "statement.sig";
}

bool vhal_form(const std::string& r) { return r.size() == 10 && r.compare(0, 2, "0x") == 0 && is_lower_hex(r, 2, 8); }

bool prefix_form(const std::string& p) {                // [!-~]{1,128}
    if (p.empty() || p.size() > 128) return false;
    for (char c : p)
        if (c < '!' || c > '~') return false;
    return true;
}

bool starts(const std::string& s, const char* p) { return s.compare(0, std::strlen(p), p) == 0; }

}  // namespace

bool parse_list(const std::string& data, Payload& p, std::string& refused) {
    if (data.size() > PAYLOAD_MAX_LIST_BYTES) {
        refused = "the list is over " + std::to_string(PAYLOAD_MAX_LIST_BYTES) + " bytes";
        return false;
    }
    for (char c : data)
        if (static_cast<unsigned char>(c) >= 0x80) {
            refused = "the list is not ASCII";
            return false;
        }
    if (data.find('\r') != std::string::npos) {
        refused = "the list holds a carriage return";
        return false;
    }
    if (data.empty() || data.back() != '\n') {
        refused = "the list's last line has no LF";
        return false;
    }
    std::vector<std::string> lines;
    std::string body = data.substr(0, data.size() - 1);
    std::size_t from = 0;
    while (true) {
        std::size_t nl = body.find('\n', from);
        lines.push_back(body.substr(from, nl == std::string::npos ? std::string::npos : nl - from));
        if (nl == std::string::npos) break;
        from = nl + 1;
    }
    if (lines[0] != "sdv-pi5-payload/1") {
        refused = "the list's first line is not sdv-pi5-payload/1";
        return false;
    }
    if (lines.size() < 2 || !starts(lines[1], "fingerprint ") || !prefix_form(lines[1].substr(12))) {
        refused = "the list's second line is not `fingerprint <prefix>`";
        return false;
    }
    p = Payload();
    p.fingerprint = lines[1].substr(12);
    std::size_t i = 2;
    while (i < lines.size() && starts(lines[i], "vhal ")) {
        std::string row = lines[i].substr(5);
        if (!vhal_form(row)) {
            refused = "a vhal line is not `vhal 0x<8 lower-case hex>`";
            return false;
        }
        if (!p.vhal.empty() && std::stoul(row.substr(2), nullptr, 16) <= std::stoul(p.vhal.back().substr(2), nullptr, 16)) {
            refused = "the vhal rows are not ascending without a repeat";
            return false;
        }
        p.vhal.push_back(row);
        if (p.vhal.size() > PAYLOAD_MAX_ROWS) {
            refused = "the list names more than " + std::to_string(PAYLOAD_MAX_ROWS) + " vhal rows";
            return false;
        }
        ++i;
    }
    while (i < lines.size() && starts(lines[i], "file ")) {
        const std::string& ln = lines[i];
        bool form = ln.size() >= 71 && is_lower_hex(ln, 5, 64) && ln[69] == ' ';
        std::string name = form ? ln.substr(70) : "";
        if (!form || !name_ok(name)) {
            refused = "a file line is not `file <64 lower-case hex> <name>` with a name of [A-Za-z0-9._-], no leading dot, "
                      "not one of the slot's own files";
            return false;
        }
        if (!p.files.empty() && name <= p.files.back().second) {
            refused = "the file names are not ascending without a repeat";
            return false;
        }
        p.files.emplace_back(ln.substr(5, 64), name);
        if (p.files.size() > PAYLOAD_MAX_FILES) {
            refused = "the list names more than " + std::to_string(PAYLOAD_MAX_FILES) + " files";
            return false;
        }
        ++i;
    }
    if (p.files.empty()) {
        refused = "the list names no file";
        return false;
    }
    if (i != lines.size() - 1 || !starts(lines[i], "run ")) {
        refused = "the list does not end with one `run <name>` line after its file lines";
        return false;
    }
    p.run = lines[i].substr(4);
    if (std::none_of(p.files.begin(), p.files.end(), [&](const std::pair<std::string, std::string>& f) { return f.second == p.run; })) {
        refused = "the run line names no listed file";
        return false;
    }
    return true;
}

bool load_payload(const std::string& dir, Payload& p, std::string& refused) {
    struct stat st {};
    if (::lstat(dir.c_str(), &st) != 0 || !S_ISDIR(st.st_mode)) {
        refused = "the payload is not a directory";
        return false;
    }
    std::string lst;
    if (!read_bounded(dir + "/" + LIST_NAME, PAYLOAD_MAX_LIST_BYTES, LIST_NAME, lst, refused)) return false;
    if (!parse_list(lst, p, refused)) return false;
    DIR* d = ::opendir(dir.c_str());
    if (d == nullptr) throw OsError{errno_kind(errno)};
    std::vector<std::string> names;
    errno = 0;
    while (struct dirent* e = ::readdir(d)) {
        std::string n = e->d_name;
        if (n != "." && n != "..") names.push_back(n);
    }
    int e = errno;
    ::closedir(d);
    if (e != 0) throw OsError{errno_kind(e)};
    std::sort(names.begin(), names.end());
    for (const auto& n : names) {
        bool listed = n == LIST_NAME;
        for (const auto& f : p.files) listed = listed || f.second == n;
        if (!listed) {
            refused = "the payload directory holds a file the list does not name: it is not listed";
            return false;
        }
    }
    p.bodies[LIST_NAME] = lst;
    for (const auto& f : p.files) {
        std::string body;
        if (!read_bounded(dir + "/" + f.second, PAYLOAD_MAX_FILE_BYTES, "a listed file", body, refused)) return false;
        if (sdv::sha256_hex(body) != f.first) {
            refused = "a listed file's sha256 is not the list's";
            return false;
        }
        p.bodies[f.second] = body;
    }
    p.digest = "sha256:" + sdv::sha256_hex(lst);
    return true;
}

// --- the hand-over -----------------------------------------------------------------------------------------------------

namespace {

bool decimal(const std::string& s, std::size_t& v) {     // 0, or [1-9][0-9]{0,8}
    if (s.empty() || s.size() > 9 || (s.size() > 1 && s[0] == '0')) return false;
    v = 0;
    for (char c : s) {
        if (!is_digit(c)) return false;
        v = v * 10 + static_cast<std::size_t>(c - '0');
    }
    return true;
}

}  // namespace

bool parse_handover(const std::string& frame, std::string& statement, std::string& signature, std::string& refused) {
    std::size_t nl = frame.find('\n');
    if (nl == std::string::npos || nl + 1 > HANDOVER_HEAD_MAX) {
        refused = "the hand-over's header does not parse";
        return false;
    }
    std::string head = frame.substr(0, nl);
    std::vector<std::string> w;
    std::size_t from = 0;
    while (true) {
        std::size_t sp = head.find(' ', from);
        w.push_back(head.substr(from, sp == std::string::npos ? std::string::npos : sp - from));
        if (sp == std::string::npos) break;
        from = sp + 1;
    }
    std::size_t len_s = 0, len_g = 0;
    if (w.size() != 4 || w[0] != HANDOVER_FORMAT || !decimal(w[1], len_s) || !decimal(w[2], len_g) || w[3].size() != 64 ||
        !is_lower_hex(w[3], 0, 64)) {
        refused = "the hand-over's header does not parse";
        return false;
    }
    if (len_s > HANDOVER_S_MAX) {
        refused = "the hand-over's statement is over " + std::to_string(HANDOVER_S_MAX) + " bytes";
        return false;
    }
    if (len_g != SIG_BYTES) {
        refused = "the hand-over's signature is not " + std::to_string(SIG_BYTES) + " bytes";
        return false;
    }
    std::size_t rest = frame.size() - nl - 1;
    if (rest < len_s + len_g) {
        refused = "the hand-over ended before the bytes its header names";
        return false;
    }
    if (rest > len_s + len_g) {
        refused = "the hand-over holds bytes after the ones its header names";
        return false;
    }
    statement = frame.substr(nl + 1, len_s);
    signature = frame.substr(nl + 1 + len_s, len_g);
    if (sdv::sha256_hex(statement) != w[3]) {
        refused = "the hand-over's statement is not of its header's sha256";
        return false;
    }
    return true;
}

bool read_handover(int fd, std::string& statement, std::string& signature, std::string& refused) {
    // at most the header's bound, the largest statement, the signature and one byte more: a longer frame is refused
    // without reading it all
    const std::size_t cap = HANDOVER_HEAD_MAX + HANDOVER_S_MAX + SIG_BYTES + 1;
    std::string frame;
    char buf[65536];
    while (frame.size() < cap) {
        ssize_t r = ::read(fd, buf, std::min(sizeof buf, cap - frame.size()));
        if (r < 0 && errno == EINTR) continue;
        if (r < 0) {
            refused = "the hand-over cannot be read";
            return false;
        }
        if (r == 0) break;
        frame.append(buf, static_cast<std::size_t>(r));
    }
    return parse_handover(frame, statement, signature, refused);
}

// --- paths -------------------------------------------------------------------------------------------------------------

namespace {

std::string pjoin(const std::string& a, const std::string& b) {   // posixpath.join of two parts, b relative
    if (a.empty()) return b;
    return a.back() == '/' ? a + b : a + "/" + b;
}

std::pair<std::string, std::string> psplit(const std::string& p) {   // posixpath.split
    std::size_t i = p.rfind('/') + 1;
    std::string head = p.substr(0, i), tail = p.substr(i);
    if (!head.empty() && head.find_first_not_of('/') != std::string::npos)
        while (head.size() > 1 && head.back() == '/') head.pop_back();
    return {head, tail};
}

std::string normpath(const std::string& path) {          // posixpath.normpath, for an absolute path
    std::vector<std::string> parts;
    std::size_t from = 0;
    while (from <= path.size()) {
        std::size_t sl = path.find('/', from);
        std::string part = path.substr(from, sl == std::string::npos ? std::string::npos : sl - from);
        if (part == "..") {
            if (!parts.empty()) parts.pop_back();
        } else if (!part.empty() && part != ".") {
            parts.push_back(part);
        }
        if (sl == std::string::npos) break;
        from = sl + 1;
    }
    std::string out = "/";
    for (std::size_t i = 0; i < parts.size(); ++i) out += (i ? "/" : "") + parts[i];
    return out;
}

// posixpath._joinrealpath(path, rest, strict=False, seen): each `..` applied to the prefix already resolved
bool join_real(std::string& path, std::string rest, std::map<std::string, std::pair<bool, std::string>>& seen) {
    if (!rest.empty() && rest[0] == '/') {
        rest = rest.substr(1);
        path = "/";
    }
    while (!rest.empty()) {
        std::size_t sl = rest.find('/');
        std::string name = rest.substr(0, sl);
        rest = sl == std::string::npos ? "" : rest.substr(sl + 1);
        if (name.empty() || name == ".") continue;
        if (name == "..") {
            if (!path.empty()) {
                auto ht = psplit(path);
                path = ht.first;
                if (ht.second == "..") path = pjoin(pjoin(path, ".."), "..");
            } else {
                path = "..";
            }
            continue;
        }
        std::string np = pjoin(path, name);
        struct stat st {};
        bool is_link = ::lstat(np.c_str(), &st) == 0 && S_ISLNK(st.st_mode);
        if (!is_link) {
            path = np;
            continue;
        }
        auto it = seen.find(np);
        if (it != seen.end()) {
            if (it->second.first) {
                path = it->second.second;
                continue;
            }
            path = pjoin(np, rest);                       // a loop: the rest as written
            return false;
        }
        seen[np] = {false, ""};
        char buf[PATH_MAX];
        ssize_t n = ::readlink(np.c_str(), buf, sizeof buf);
        std::string target = n > 0 ? std::string(buf, static_cast<std::size_t>(n)) : "";
        if (!join_real(path, target, seen)) {
            path = pjoin(path, rest);
            return false;
        }
        seen[np] = {true, path};
    }
    return true;
}

}  // namespace

std::string resolve(const std::string& path) {
    std::map<std::string, std::pair<bool, std::string>> seen;
    std::string out;
    join_real(out, path, seen);
    if (out.empty() || out[0] != '/') {
        char cwd[PATH_MAX];
        out = pjoin(::getcwd(cwd, sizeof cwd) != nullptr ? cwd : "/", out);
    }
    return normpath(out);
}

bool inside_repo(const std::string& path, const std::string& repo) {
    std::string r = resolve(path), top = resolve(repo);
    struct stat st {};
    if (::stat(r.c_str(), &st) != 0 && errno == ELOOP) return true;    // a loop of links has no real path: refused as inside
    return r == top || (r.size() > top.size() && r.compare(0, top.size(), top) == 0 &&
                        (top.back() == '/' || r[top.size()] == '/'));
}

void init_crypto() {
    // no configuration file is read (OPENSSL_CONF, the system's openssl.cnf): it could name a provider module to load,
    // and then what verifies is more than the bytes ota-lite hashed; libcrypto's built-in providers do Ed25519
    OPENSSL_init_crypto(OPENSSL_INIT_NO_LOAD_CONFIG, nullptr);
}

std::string expand(const std::string& path, const std::string& home) {
    if (path == "~") return home;
    if (path.compare(0, 2, "~/") == 0) return home.empty() || home.back() == '/' ? home + path.substr(2) : home + "/" + path.substr(2);
    return path;
}

}  // namespace otapi5
