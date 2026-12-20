// appstatus_core.cpp -- the Orin-to-app status's sender in C++ (sdv/cpp/appstatus). See appstatus_core.hpp.
#include "appstatus_core.hpp"

#include <algorithm>
#include <cerrno>
#include <climits>
#include <cstdlib>
#include <cstring>
#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>

#include "sdvcpp/run.hpp"
#include "sdvcpp/text.hpp"
#include "sdvcpp/vhal.hpp"

namespace sdv {
namespace appstatus {

const char* const PACKAGE = "sdv.cockpit";
const char* const COMPONENT = "sdv.cockpit/.StatusReceiver";
const char* const ACTION = "sdv.cockpit.action.STATUS";
const char* const LINK_KEY = "cockpit_link";
const std::vector<std::string> OTA_KEYS = {"image_id", "scenario", "result"};
const std::vector<std::string> KEYS = {"image_id", "scenario", "result", "cockpit_link"};
const std::vector<std::string> RESULTS = {"applied", "rolled-back", "refused"};
const std::vector<std::string> LINKS = {"up", "down"};
const char* const IMAGE_ID_PATTERN = "sha256:[0-9a-f]{64}";
const char* const SCENARIO_PATTERN = "[a-z0-9][a-z0-9-]{0,47}";
const char* const WORD_PATTERN = "[A-Za-z0-9._:/-]+\\Z";
const char* const DONE_PATTERN = "Broadcast completed: result=(-?[0-9]+)";
const char* const STATUS_PATH = "/run/sdv-local/status/v1/status.json";

namespace {

bool among(const std::string& v, const std::vector<std::string>& set) {
    return std::find(set.begin(), set.end(), v) != set.end();
}

bool lower_hex(char c) { return (c >= '0' && c <= '9') || (c >= 'a' && c <= 'f'); }
bool lower_alnum(char c) { return (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9'); }

std::string cannot(const std::string& what, int e) {
    return "the " + what + " file cannot be read (" + std::strerror(e) + ")";
}

// The file's one JSON object, nullopt when the file does not exist; Refused for anything else. The path is stat-ed and
// refused when it is not a regular file before it is opened (a FIFO is never opened, so a writer waiting on it is not let
// through); it is then opened without blocking or a controlling terminal, and the descriptor is checked again.
std::optional<json::Value> load(const std::string& given, const std::string& what, std::size_t limit) {
    const std::string path = py_path(given);
    struct stat st {};
    if (::stat(path.c_str(), &st) != 0) {
        const int e = errno;
        if (e == ENOENT) return std::nullopt;
        throw Refused(cannot(what, e));
    }
    if (!S_ISREG(st.st_mode)) throw Refused("the " + what + " file is not a regular file");
    const int fd = ::open(path.c_str(), O_RDONLY | O_NONBLOCK | O_NOCTTY | O_CLOEXEC);
    if (fd < 0) {
        const int e = errno;
        if (e == ENOENT) return std::nullopt;
        throw Refused(cannot(what, e));
    }
    struct stat fst {};
    const bool regular = ::fstat(fd, &fst) == 0 && S_ISREG(fst.st_mode);
    if (!regular) {
        ::close(fd);
        throw Refused("the " + what + " file is not a regular file");
    }
    std::string data;
    char buf[4096];
    while (data.size() < limit + 1) {
        const std::size_t want = std::min(sizeof buf, limit + 1 - data.size());
        const ssize_t n = ::read(fd, buf, want);
        if (n < 0) {
            if (errno == EINTR) continue;
            const int e = errno;
            ::close(fd);
            throw Refused(cannot(what, e));
        }
        if (n == 0) break;
        data.append(buf, static_cast<std::size_t>(n));
    }
    ::close(fd);
    if (data.size() > limit) throw Refused("the " + what + " file is over " + std::to_string(limit) + " bytes");
    const std::string not_json = "the " + what + " file is not one JSON object in ASCII with each key once";
    for (unsigned char c : data)
        if (c >= 0x80) throw Refused(not_json);
    json::Value doc;
    std::string why;
    json::Limits lim;
    lim.max_bytes = limit;
    if (!json::parse(data, doc, why, lim)) throw Refused(not_json);
    if (!doc.is_object()) throw Refused("the " + what + " file is not a JSON object");
    return doc;
}

std::string join(const std::vector<std::string>& parts, const std::string& sep) {
    std::string out;
    for (std::size_t k = 0; k < parts.size(); ++k) out += (k ? sep : "") + parts[k];
    return out;
}

// subprocess's lookup of argv[0], made absolute: a path with a slash against the working directory, a bare name on the
// caller's PATH (os.defpath when it has none); "" when nothing executable is found.
std::string resolve(const std::string& name) {
    if (name.empty()) return "";
    char cwd[PATH_MAX];
    auto absolute = [&cwd](const std::string& p) -> std::string {
        if (p[0] == '/') return p;
        if (::getcwd(cwd, sizeof cwd) == nullptr) return "";
        return std::string(cwd) + "/" + p;
    };
    if (name.find('/') != std::string::npos) return absolute(name);
    const char* env = std::getenv("PATH");
    const std::string path = env != nullptr ? env : "/bin:/usr/bin";
    std::size_t start = 0;
    while (true) {
        const std::size_t end = path.find(':', start);
        std::string dir = path.substr(start, end == std::string::npos ? std::string::npos : end - start);
        const std::string cand = absolute((dir.empty() ? std::string(".") : dir) + "/" + name);
        struct stat st {};
        if (!cand.empty() && ::access(cand.c_str(), X_OK) == 0 && ::stat(cand.c_str(), &st) == 0 && S_ISREG(st.st_mode))
            return cand;
        if (end == std::string::npos) return "";
        start = end + 1;
    }
}

}  // namespace

bool image_id_ok(const std::string& v) {
    if (v.size() != 7 + 64 || v.compare(0, 7, "sha256:") != 0) return false;
    return std::all_of(v.begin() + 7, v.end(), lower_hex);
}

bool scenario_ok(const std::string& v) {
    if (v.empty() || v.size() > 48 || !lower_alnum(v[0])) return false;
    return std::all_of(v.begin() + 1, v.end(), [](char c) { return lower_alnum(c) || c == '-'; });
}

bool word_ok(const std::string& w) {
    if (w.empty()) return false;
    return std::all_of(w.begin(), w.end(), [](char c) {
        return (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == '.' || c == '_' ||
               c == ':' || c == '/' || c == '-';
    });
}

bool value_ok(const std::string& key, const Text& value) {
    if (key == "image_id") return !value || image_id_ok(*value);
    if (key == "scenario") return !value || scenario_ok(*value);
    if (key == "result") return value && among(*value, RESULTS);
    if (key == LINK_KEY) return value && among(*value, LINKS);
    return false;                                        // the allowlist: no key outside KEYS
}

bool value_ok(const std::string& key, const json::Value& value) {
    if (value.is_null()) return value_ok(key, Text());
    if (!value.is_string()) return false;
    return value_ok(key, Text(value.s));
}

std::string py_path(const std::string& p) {
    std::string root;
    if (!p.empty() && p[0] == '/') root = (p.size() >= 2 && p[1] == '/' && (p.size() == 2 || p[2] != '/')) ? "//" : "/";
    std::vector<std::string> parts;
    std::size_t start = 0;
    while (start <= p.size()) {
        std::size_t end = p.find('/', start);
        if (end == std::string::npos) end = p.size();
        const std::string part = p.substr(start, end - start);
        if (!part.empty() && part != ".") parts.push_back(part);
        start = end + 1;
    }
    if (root.empty() && parts.empty()) return ".";
    return root + join(parts, "/");
}

std::optional<Pairs> read_status(const std::string& path) {
    std::optional<json::Value> doc = load(path, "status", STATUS_MAX_BYTES);
    if (!doc) return std::nullopt;
    bool exact = doc->o.size() == OTA_KEYS.size();
    for (const auto& k : OTA_KEYS) exact = exact && doc->get(k) != nullptr;
    if (!exact) throw Refused("the status file does not hold exactly " + join(OTA_KEYS, ", "));
    Pairs out;
    for (const auto& k : OTA_KEYS) {
        const json::Value& v = *doc->get(k);
        if (!value_ok(k, v)) throw Refused("the status file's " + k + " is off its rule");
        out.emplace_back(k, v.is_null() ? Text() : Text(v.s));
    }
    return out;
}

std::optional<std::string> read_link(const std::string& path) {
    std::optional<json::Value> doc = load(path, "report", REPORT_MAX_BYTES);
    if (!doc) return std::nullopt;
    const json::Value* v = doc->get(LINK_KEY);
    if (v == nullptr || !value_ok(LINK_KEY, *v))
        throw Refused(std::string("the report file's ") + LINK_KEY + " is missing or not one of " + join(LINKS, ", "));
    return v->s;
}

const std::string& device_word(const std::string& word) {
    if (!word_ok(word)) throw Refused("a word for the device's shell holds a character outside its set");
    return word;
}

std::vector<std::string> broadcast_argv(const std::string& adb, const std::string& serial, const Pairs& pairs) {
    vhal::SerialKind kind{};
    std::string why;
    if (!vhal::serial_kind(serial, kind, why))
        throw Refused("the serial is of no adb form (an emulator's or a device's serial, or HOST:PORT)");
    if (pairs.empty()) throw Refused("nothing to send");
    std::vector<std::string> seen;
    std::vector<std::string> words = {"am", "broadcast", "-a", ACTION, "-n", COMPONENT, "--include-stopped-packages"};
    for (const auto& kv : pairs) {
        if (among(kv.first, seen)) throw Refused("a key given twice");
        seen.push_back(kv.first);
        if (!value_ok(kv.first, kv.second)) throw Refused("a key off the allowlist, or its value off its rule");
        if (!kv.second) {
            words.insert(words.end(), {"--esn", kv.first});
        } else {
            words.insert(words.end(), {"--es", kv.first, *kv.second});
        }
    }
    bool any = false, all = true;
    for (const auto& k : OTA_KEYS) {
        any = any || among(k, seen);
        all = all && among(k, seen);
    }
    if (any && !all) throw Refused("the OTA part is not whole (" + join(OTA_KEYS, ", ") + ", each once)");
    std::vector<std::string> argv = {adb, "-s", device_word(serial), "shell"};
    for (const auto& w : words) argv.push_back(device_word(w));
    return argv;
}

Pairs pairs_of(const std::optional<Pairs>& status, const std::optional<std::string>& link) {
    Pairs out;
    if (status) out = *status;
    if (link) out.emplace_back(LINK_KEY, *link);
    return out;
}

std::optional<std::string> completion_code(const std::string& out) {
    const text::Str prefix = text::from_ascii("Broadcast completed: result=");
    std::optional<std::string> first;
    for (const text::Str& line : text::splitlines(text::decode_utf8_replace(out))) {
        if (line.compare(0, prefix.size(), prefix) != 0) continue;
        std::size_t i = prefix.size();
        const bool negative = i < line.size() && line[i] == U'-';
        if (negative) ++i;
        std::size_t j = i;
        while (j < line.size() && line[j] >= U'0' && line[j] <= U'9') ++j;
        if (j == i) continue;
        if (j - i > INT_MAX_STR_DIGITS) return std::nullopt;     // the Python's int() raises on any such line: exit 1
        if (first) continue;
        std::string digits;
        for (std::size_t k = i; k < j; ++k) digits += static_cast<char>(line[k]);
        const std::size_t z = digits.find_first_not_of('0');
        digits = z == std::string::npos ? "0" : digits.substr(z);
        first = negative && digits != "0" ? "-" + digits : digits;
    }
    if (first) return first;
    return std::nullopt;
}

AdbResult run_adb(const std::vector<std::string>& argv, double timeout_s) {
    AdbResult r;
    const std::string prog = argv.empty() ? "" : resolve(argv[0]);
    if (prog.empty()) return r;                          // not found: as subprocess's OSError, -1 and no output
    run::Options o;
    o.argv = argv;
    o.argv[0] = prog;
    o.timeout_s = timeout_s;
    o.merge_stderr = true;
    const run::Result x = run::run(o);
    if (x.how == run::Result::How::Exited) {
        r.rc = x.code;
        r.out = x.out;
    } else if (x.how == run::Result::How::Signalled) {
        r.rc = -x.code;
        r.out = x.out;
    }
    return r;                                            // timed out or not started: -1, no output
}

int send(const std::string& adb, const std::string& serial, const std::string& status_path,
         const std::optional<std::string>& report_path, const Runner& runner, std::string& err) {
    std::vector<std::string> argv;
    try {
        const std::optional<Pairs> status = read_status(status_path);
        const std::optional<std::string> link = report_path ? read_link(*report_path) : std::nullopt;
        argv = broadcast_argv(adb, serial, pairs_of(status, link));
    } catch (const Refused& e) {
        err += std::string("app_status: refused, nothing sent: ") + e.what() + "\n";
        return 2;
    }
    const AdbResult res = runner(argv, ADB_TIMEOUT_S);
    std::vector<std::string> keys;
    for (std::size_t i = 0; i + 1 < argv.size(); ++i)
        if (argv[i] == "--es" || argv[i] == "--esn") keys.push_back(argv[i + 1]);
    const std::string sent = join(keys, ", ");
    const std::optional<std::string> code = completion_code(res.out);
    if (res.rc != 0 || !code) {
        err += "app_status: adb failed or printed no completion line (exit " + std::to_string(res.rc) + "); keys " + sent + "\n";
        return 1;
    }
    if (*code == std::to_string(REFUSED)) {
        err += "app_status: the app refused the status; keys " + sent + "\n";
        return 1;
    }
    if (*code != std::to_string(TAKEN)) {
        err += "app_status: no receiver took the status (result code " + *code + "); keys " + sent + "\n";
        return 1;
    }
    err += "app_status: sent and taken by the app: " + sent + "\n";
    return 0;
}

}  // namespace appstatus
}  // namespace sdv
