// checks.cpp -- sdv-cockpit-orin's checks of files and values (sdv/cpp/cockpitorin). See cockpitorin.hpp.
#include "cockpitorin.hpp"

#include <algorithm>
#include <cerrno>
#include <climits>
#include <cstdio>
#include <cstdlib>
#include <fcntl.h>
#include <set>
#include <sys/stat.h>
#include <unistd.h>
#include <vector>

#include "sdvcpp/fs.hpp"
#include "sdvcpp/json.hpp"
#include "sdvcpp/vhal.hpp"

namespace sdv {
namespace cockpitorin {

namespace {

constexpr std::size_t SERIAL_FILE_MAX = 64;              // vhal_sink.SERIAL_FILE_MAX
constexpr long long ID_MIN = 1000, ID_MAX = 65533;       // adb_image.py's

bool digit(char c) { return c >= '0' && c <= '9'; }
bool name_char(char c) { return digit(c) || (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || c == '.' || c == '_' || c == '-'; }

bool digest(const json::Value* v) {
    return v != nullptr && v->is_string() && v->s.size() == 71 && v->s.compare(0, 7, "sha256:") == 0 &&
           std::all_of(v->s.begin() + 7, v->s.end(), [](char c) { return digit(c) || (c >= 'a' && c <= 'f'); });
}

}  // namespace

void refuse(const std::string& text) { throw Stop{text, true}; }
void fail(const std::string& text) { throw Stop{text, false}; }

bool plain_path(const std::string& path) {
    if (path.empty() || path[0] != '/' || path.size() >= PATH_MAX) return false;
    std::size_t b = 1;
    while (true) {
        const std::size_t e = std::min(path.find('/', b), path.size());
        const std::string name = path.substr(b, e - b);
        if (name.empty() || name == "." || name == ".." || !std::all_of(name.begin(), name.end(), name_char)) return false;
        if (e == path.size()) return true;
        b = e + 1;
    }
}

bool plain_word(const std::string& word) {
    return !word.empty() && word.size() <= 24 && std::all_of(word.begin(), word.end(), [](char c) { return (c >= 'a' && c <= 'z') || c == '-'; });
}

bool under(const std::string& path, const std::string& dir) { return path == dir || path.compare(0, dir.size() + 1, dir + "/") == 0; }

std::string read_own(const std::string& path, long long uid, std::size_t most, std::string& line, bool& missing) {
    missing = false;
    const int fd = ::open(path.c_str(), O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC);
    if (fd < 0) {
        missing = errno == ENOENT;
        return missing ? "is missing" : errno == ELOOP ? "is a link" : "cannot be opened";
    }
    struct stat st {};
    std::string why;
    char buf[256];
    ssize_t n = 0;
    if (::fstat(fd, &st) != 0) {
        why = "cannot be read";
    } else if (!S_ISREG(st.st_mode)) {
        why = "is not a regular file";
    } else if (static_cast<long long>(st.st_uid) != uid) {
        why = "is not the login's own";
    } else if ((st.st_mode & 077) != 0) {
        char mode[96];
        std::snprintf(mode, sizeof mode, "'s mode is %04o: it must be its owner's only (0600)", static_cast<unsigned>(st.st_mode & 07777));
        why = mode;
    } else {
        n = ::read(fd, buf, std::min(most + 1, sizeof buf));
        if (n < 0) why = "cannot be read";
    }
    ::close(fd);
    if (!why.empty()) return why;
    if (static_cast<std::size_t>(n) > most) return "is too long";
    line.assign(buf, static_cast<std::size_t>(n));
    if (!line.empty() && line.back() == '\n') line.pop_back();
    return "";
}

std::string read_serial(const Host& h, const std::string& path) {
    if (!plain_path(path)) refuse("the serial file's path is not a plain absolute path");
    std::string serial, rule;
    bool missing = false;
    const std::string why = read_own(h.at(path), h.uid, SERIAL_FILE_MAX, serial, missing);
    vhal::SerialKind kind{};
    const bool address = vhal::serial_kind(serial, kind, rule) && kind == vhal::SerialKind::Network && digit(serial[0]);
    if (why == "is too long" || (why.empty() && !address)) refuse("the serial file is not one IPv4 HOST:PORT line");
    if (why == "is not a regular file") refuse("the serial file is not a regular file");
    if (!why.empty()) refuse("the serial file" + std::string(why[0] == '\'' ? "" : " ") + why);
    return serial;
}

void check_state_dir(const Host& h, const std::string& path) {
    const std::string what = "the state directory ";
    if (!plain_path(path)) refuse(what + "is not a plain absolute path (letters, digits, '.', '_' and '-' in each name)");
    auto place = [&](const std::string& p) {
        for (const char* dir : {"/run", "/tmp", "/var/lib"})
            if (under(p, dir)) refuse(what + "is under " + dir + ": it is kept on disk across boots and days");
        if (under(p, h.deploy) || under(p, h.installed)) refuse(what + "is in the deploy tree");
    };
    place(path);
    struct stat st {};
    if (::stat(h.at(path).c_str(), &st) != 0) refuse(what + (errno == ENOENT ? "is missing: make it once, and keep it" : "cannot be read"));
    if (!S_ISDIR(st.st_mode)) refuse(what + "is not a directory");
    char real[PATH_MAX];
    if (::realpath(h.at(path).c_str(), real) == nullptr) refuse(what + "cannot be read");
    place(std::string(real).substr(h.root.size()));
}

std::string cpu_list_fault(const std::string& value) {
    if (value.empty()) return "is empty: give a CPU list N[,N...]";
    std::vector<std::string> cpus;
    for (std::size_t b = 0; b <= value.size();) {
        const std::size_t e = std::min(value.find(',', b), value.size());
        const std::string cpu = value.substr(b, e - b);
        if (cpu.empty() || cpu.size() > 4 || !std::all_of(cpu.begin(), cpu.end(), digit) || (cpu.size() > 1 && cpu[0] == '0'))
            return "is not a CPU list N[,N...] of decimal integers (no space, range or leading zero)";
        cpus.push_back(cpu);
        b = e + 1;
    }
    if (std::set<std::string>(cpus.begin(), cpus.end()).size() != cpus.size()) return "names a CPU twice";
    for (const char* bad : {"0", "1", "2", "4"})         // stack.CPUSET_FORBIDDEN
        if (std::find(cpus.begin(), cpus.end(), bad) != cpus.end())
            return std::string("holds CPU ") + bad + ": the stack's rule keeps cores 0-2 and 4 free of it";
    return "";
}

AdbPin read_adb_pin(const Host& h) {
    std::string raw, err;
    json::Value doc;
    if (fs::read_regular(h.at(h.deploy + "/sdv/aaos/adb_image.json"), 1u << 20, raw) != fs::ReadError::None || !json::parse(raw, doc, err) ||
        !doc.is_object())
        refuse("adb_image.json cannot be read as a JSON object in the deploy tree");
    auto bad = [](const char* field) { refuse(std::string("adb_image.json is refused: ") + field + " is unset or not in its form"); };
    auto member = [&](const char* head, const char* key) -> const json::Value* {
        const json::Value* part = doc.get(head);
        return part != nullptr && part->is_object() ? part->get(key) : nullptr;
    };
    const json::Value* format = doc.get("format");
    if (format == nullptr || !format->is_int() || format->i != 1) bad("format");
    const json::Value *id = member("image", "id"), *config = member("image", "config_digest"), *tag = member("image", "tag");
    if (!digest(id)) bad("image.id");
    if (!digest(config)) bad("image.config_digest");
    if (tag == nullptr || !tag->is_string() || tag->s.empty()) bad("image.tag");
    const json::Value *uid = member("user", "uid"), *gid = member("user", "gid"), *home = member("user", "home");
    if (uid == nullptr || !uid->is_int() || uid->i < ID_MIN || uid->i > ID_MAX) bad("user.uid");
    if (gid == nullptr || !gid->is_int() || gid->i < ID_MIN || gid->i > ID_MAX) bad("user.gid");
    if (home == nullptr || !home->is_string() || !plain_path(home->s)) bad("user.home");
    return AdbPin{id->s, home->s, uid->i, gid->i};
}

std::string no_address(std::string text, const std::string& serial) {
    const std::string hidden = "an address";
    for (std::size_t p = serial.empty() ? std::string::npos : text.find(serial); p != std::string::npos; p = text.find(serial, p + hidden.size()))
        text.replace(p, serial.size(), hidden);
    std::string out;
    for (std::size_t p = 0; p < text.size();) {
        if (!digit(text[p])) {
            out += text[p++];
            continue;
        }
        std::size_t e = p;
        int dots = 0;
        while (e < text.size() && (digit(text[e]) || (text[e] == '.' && e + 1 < text.size() && digit(text[e + 1])))) dots += text[e++] == '.' ? 1 : 0;
        const std::string word = text.substr(p, e - p);
        out += dots == 3 && word != "127.0.0.1" && word != "0.0.0.0" ? hidden : word;
        p = e;
    }
    return out;
}

}  // namespace cockpitorin
}  // namespace sdv
