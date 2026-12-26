// sdv_app_status.cpp -- the CLI sdv-app-status (sdv/cpp/appstatus; the cpp-rewrite plan's CPP-A): the deployed form of
// sdv/aaos/app_status.py's CLI, its options and exit codes.
//
//     sdv-app-status --serial SERIAL [--adb ADB] [--status FILE] [--report FILE] [--app-state FILE]
//     sdv-app-status --sources        the digest of the sources it was built from
//
// The options are parsed as Python 3.12's argparse parses app_status.py's parser, in its two passes: every argument is
// first classified as an option or a value (an ambiguous prefix stops here, naming the whole argument and the matches in
// the parser's order: -h, --help, --serial, --adb, --status, --report, --app-state), then the options are taken left to right
// (`--opt VALUE`, `--opt=VALUE`, a unique prefix of a long option, the last of a repeated option, -h's cluster -hX, a
// value the first pass called an option refused, help printed and exit 0 the moment it is taken). --serial is required,
// --adb `adb`, --status ota_lite's status file, no --report sending no link, no --app-state no word on the app. The last refused wish is read from beside the report. Exit 0, 1 and 2 are the Python's
// (app_status.py's docstring); a usage error exits 2 as argparse's does, its text after ": error: " the Python's bytes
// (an argument's undecodable byte as \udcXX, an ignored explicit argument as Python's repr), its usage line naming this
// program, not app_status.py. Held differences, on command lines no caller writes: a non-ASCII digit is no digit of
// argparse's negative-number rule here, and a non-ASCII character Python's repr escapes as unprintable is kept as it is,
// but for U+0080 to U+00A0 and U+00AD. A usage error echoes the arguments it did not take, as the reference does: a
// mistyped option beside a network serial puts that serial on stderr in both (fable#6, held for the owner's decision).
// --help's text and the usage line past `usage: sdv-app-status [-h] --serial SERIAL` are this program's own, a held
// difference: argparse wraps both at the terminal's width and sets its help column by it, and no caller parses either.
// Every line send() writes goes to stderr; stdout carries only --help and --sources.
#include <cstdio>
#include <cstring>
#include <map>
#include <optional>
#include <string>
#include <utility>
#include <vector>

#include "appstatus_core.hpp"
#include "sdvcpp/run.hpp"

#ifndef SDVCPP_SOURCES
#error "SDVCPP_SOURCES names the sources digest (build_image.py passes it)"
#endif

namespace {

const char* const PROG = "sdv-app-status";
const char* const USAGE = "usage: sdv-app-status [-h] --serial SERIAL [--adb ADB] [--status STATUS] [--report REPORT]\n"
                          "                      [--app-state APP_STATE]\n";

enum Act { NONE = -1, HELP = 0, SERIAL = 1, ADB = 2, STATUS = 3, REPORT = 4, APP_STATE = 5 };

// argparse's _option_string_actions in insertion order, and each action's name in its errors.
const std::vector<std::pair<std::string, Act>> OPTION_STRINGS = {
    {"-h", HELP}, {"--help", HELP}, {"--serial", SERIAL}, {"--adb", ADB}, {"--status", STATUS}, {"--report", REPORT},
    {"--app-state", APP_STATE}};
const char* const ACTION_NAME[] = {"-h/--help", "--serial", "--adb", "--status", "--report", "--app-state"};

struct Usage {
    std::string what;
};

// One argument the first pass calls an option: argparse's (action, option_string, sep, explicit_arg).
struct Optional {
    Act act = NONE;
    std::string option;
    std::optional<std::string> sep, explicit_arg;
};

// The next code point of s at i, advancing i: a valid UTF-8 sequence's, or 0xDC00 + the byte for one that is not (what
// the surrogateescape decoding of argv gives).
unsigned next_cp(const std::string& s, std::size_t& i) {
    auto at = [&s](std::size_t k) { return static_cast<unsigned>(static_cast<unsigned char>(s[k])); };
    auto cont = [&s, &at](std::size_t k) { return k < s.size() && (at(k) & 0xC0u) == 0x80u; };
    const unsigned b = at(i);
    if (b < 0x80) {
        ++i;
        return b;
    }
    if (b >= 0xC2 && b <= 0xDF && cont(i + 1)) {
        const unsigned cp = ((b & 0x1Fu) << 6) | (at(i + 1) & 0x3Fu);
        i += 2;
        return cp;
    }
    if (b >= 0xE0 && b <= 0xEF && cont(i + 1) && cont(i + 2)) {
        const unsigned cp = ((b & 0x0Fu) << 12) | ((at(i + 1) & 0x3Fu) << 6) | (at(i + 2) & 0x3Fu);
        if (cp >= 0x800 && (cp < 0xD800 || cp > 0xDFFF)) {
            i += 3;
            return cp;
        }
    }
    if (b >= 0xF0 && b <= 0xF4 && cont(i + 1) && cont(i + 2) && cont(i + 3)) {
        const unsigned cp = ((b & 0x07u) << 18) | ((at(i + 1) & 0x3Fu) << 12) | ((at(i + 2) & 0x3Fu) << 6) |
                            (at(i + 3) & 0x3Fu);
        if (cp >= 0x10000 && cp <= 0x10FFFF) {
            i += 4;
            return cp;
        }
    }
    ++i;
    return 0xDC00u + b;
}

std::string hex(unsigned v, int width) {
    char buf[16];
    std::snprintf(buf, sizeof buf, "%0*x", width, v);
    return buf;
}

// An argument as Python's stderr writes it (errors="backslashreplace"): an undecodable byte as \udcXX, the rest as given.
std::string py_text(const std::string& s) {
    std::string out;
    for (std::size_t i = 0; i < s.size();) {
        const std::size_t from = i;
        const unsigned cp = next_cp(s, i);
        if (cp >= 0xDC80 && cp <= 0xDCFF) out += "\\u" + hex(cp, 4);
        else out.append(s, from, i - from);
    }
    return out;
}

// Python's repr() of an argument: quoted with ' unless it holds ' and no ", the backslash, the quote, \t, \n and \r
// escaped, a control character and U+007F to U+00A0 and U+00AD as \xNN, an undecodable byte as \udcXX.
std::string py_repr(const std::string& s) {
    const char q = s.find('\'') != std::string::npos && s.find('"') == std::string::npos ? '"' : '\'';
    std::string out(1, q);
    for (std::size_t i = 0; i < s.size();) {
        const std::size_t from = i;
        const unsigned cp = next_cp(s, i);
        if (cp == '\\') out += "\\\\";
        else if (cp == static_cast<unsigned>(q)) out += std::string("\\") + q;
        else if (cp == '\t') out += "\\t";
        else if (cp == '\n') out += "\\n";
        else if (cp == '\r') out += "\\r";
        else if (cp < 0x20 || (cp >= 0x7F && cp <= 0xA0) || cp == 0xAD) out += "\\x" + hex(cp, 2);
        else if (cp >= 0xD800 && cp <= 0xDFFF) out += "\\u" + hex(cp, 4);
        else out.append(s, from, i - from);
    }
    return out + q;
}

int usage_error(const std::string& what) {
    std::string text = std::string(USAGE) + PROG + ": error: " + what + "\n";
    std::fwrite(text.data(), 1, text.size(), stderr);
    return 2;
}

void help() {
    std::string text = std::string(USAGE) +
                       "\nSend the Orin's OTA status and cockpit link state to the cockpit app as one explicit broadcast "
                       "over adb.\n\noptions:\n"
                       "  -h, --help         show this help message and exit\n"
                       "  --serial SERIAL    the device's adb serial (HOST:PORT for the Pi 5)\n"
                       "  --adb ADB          adb's path (on the Orin: sdv/aaos/orin-adb)\n"
                       "  --status STATUS    the OTA status file (default: " + sdv::appstatus::STATUS_PATH + ")\n"
                       "  --report REPORT    the cockpit agent's report file (none: no link is sent)\n"
                       "  --app-state APP_STATE  ota-lite's app-state file (not given: nothing is sent of it)\n";
    std::fwrite(text.data(), 1, text.size(), stdout);
}

Act find(const std::string& option) {
    for (const auto& o : OPTION_STRINGS)
        if (o.first == option) return o.second;
    return NONE;
}

bool starts_with(const std::string& s, const std::string& prefix) { return s.compare(0, prefix.size(), prefix) == 0; }

bool all_digits(const std::string& s, std::size_t from, std::size_t to) {
    if (from >= to) return false;
    for (std::size_t k = from; k < to; ++k)
        if (s[k] < '0' || s[k] > '9') return false;
    return true;
}

// argparse's _negative_number_matcher, '^-\d+$|^-\d*\.\d+$' by re.match, where '$' also matches before one final newline.
bool negative_number(const std::string& a) {
    std::size_t end = a.size();
    if (end > 0 && a[end - 1] == '\n') --end;
    if (end < 2 || a[0] != '-') return false;
    if (all_digits(a, 1, end)) return true;
    const std::size_t dot = a.find('.', 1);
    if (dot == std::string::npos || dot >= end) return false;
    return (dot == 1 || all_digits(a, 1, dot)) && all_digits(a, dot + 1, end);
}

// argparse's _get_option_tuples (allow_abbrev on): a long prefix split at its first '=', or -h with what follows it.
std::vector<Optional> option_tuples(const std::string& a) {
    std::vector<Optional> out;
    const bool long_form = a[1] == '-';
    const std::size_t eq = long_form ? a.find('=') : std::string::npos;
    const std::string prefix = a.substr(0, eq);
    for (const auto& o : OPTION_STRINGS) {
        Optional t;
        t.act = o.second;
        t.option = o.first;
        if (!long_form && o.first == a.substr(0, 2)) {
            t.sep = "";
            t.explicit_arg = a.substr(2);
        } else if (!starts_with(o.first, prefix)) {
            continue;
        } else if (eq != std::string::npos) {
            t.sep = "=";
            t.explicit_arg = a.substr(eq + 1);
        }
        out.push_back(t);
    }
    return out;
}

// argparse's _parse_optional: the option an argument is, nullopt for a value; Usage for an ambiguous prefix.
std::optional<Optional> parse_optional(const std::string& a) {
    if (a.empty() || a[0] != '-') return std::nullopt;
    Optional t;
    t.option = a;
    t.act = find(a);
    if (t.act != NONE) return t;
    if (a.size() == 1) return std::nullopt;
    const std::size_t eq = a.find('=');
    if (eq != std::string::npos && find(a.substr(0, eq)) != NONE) {
        t.option = a.substr(0, eq);
        t.act = find(t.option);
        t.sep = "=";
        t.explicit_arg = a.substr(eq + 1);
        return t;
    }
    const std::vector<Optional> tuples = option_tuples(a);
    if (tuples.size() > 1) {
        std::string could;
        for (std::size_t h = 0; h < tuples.size(); ++h) could += (h ? ", " : "") + tuples[h].option;
        throw Usage{"ambiguous option: " + py_text(a) + " could match " + could};
    }
    if (tuples.size() == 1) return tuples[0];
    if (negative_number(a)) return std::nullopt;
    if (a.find(' ') != std::string::npos) return std::nullopt;
    return t;                                            // an option of no action: an argument not recognised
}

struct Parsed {
    std::optional<std::string> serial, report, app_state;
    std::string adb = "adb", status = sdv::appstatus::STATUS_PATH;
};

using Taken = std::vector<std::pair<Act, std::optional<std::string>>>;

// argparse's consume_optional for the option at start: the actions it takes, the arguments it leaves to extras, the index
// after it; Usage on an error.
std::size_t consume(const std::vector<std::string>& args, const std::string& pattern, std::size_t start, Optional t,
                    Taken& taken, std::vector<std::string>& extras) {
    while (true) {
        if (t.act == NONE) {
            extras.push_back(args[start]);
            return start + 1;
        }
        const std::string name = ACTION_NAME[t.act];
        if (!t.explicit_arg) {
            if (t.act == HELP) {
                taken.emplace_back(t.act, std::nullopt);
                return start + 1;
            }
            if (start + 1 >= pattern.size() || pattern[start + 1] != 'A') throw Usage{"argument " + name + ": expected one argument"};
            taken.emplace_back(t.act, args[start + 1]);
            return start + 2;
        }
        const std::string x = *t.explicit_arg;
        if (t.act != HELP) {
            taken.emplace_back(t.act, x);
            return start + 1;
        }
        if (t.option[1] == '-' || x.empty() || (t.sep && !t.sep->empty()) || x[0] == '-')
            throw Usage{"argument " + name + ": ignored explicit argument " + py_repr(x)};
        taken.emplace_back(t.act, std::nullopt);          // -hX: help, then X as a short option of its own
        t.option = std::string("-") + x[0];
        t.act = find(t.option);
        if (t.act == NONE) {
            extras.push_back("-" + x);
            return start + 1;
        }
        const std::string rest = x.substr(1);
        t.sep = rest.empty() ? std::nullopt : std::optional<std::string>(rest[0] == '=' ? "=" : "");
        t.explicit_arg = rest.empty() ? std::nullopt : std::optional<std::string>(rest.substr(rest[0] == '=' ? 1 : 0));
    }
}

// argparse's _parse_known_args and parse_args for this parser: true when help was taken (and printed); Usage on an error.
bool parse(const std::vector<std::string>& args, Parsed& p) {
    std::map<std::size_t, Optional> options;
    std::string pattern;
    for (std::size_t i = 0; i < args.size(); ++i) {
        if (args[i] == "--") {                            // all after it are values; argparse keeps it among the extras
            pattern += '-';
            pattern.append(args.size() - i - 1, 'A');
            break;
        }
        const std::optional<Optional> t = parse_optional(args[i]);
        if (t) options[i] = *t;
        pattern += t ? 'O' : 'A';
    }
    std::vector<std::string> extras;
    std::size_t start = 0;
    while (!options.empty() && start <= options.rbegin()->first) {
        const std::size_t next = options.lower_bound(start)->first;
        extras.insert(extras.end(), args.begin() + static_cast<long>(start), args.begin() + static_cast<long>(next));
        Taken taken;
        start = consume(args, pattern, next, options[next], taken, extras);
        for (const auto& a : taken) {
            if (a.first == HELP) {
                help();
                return true;
            }
            if (a.first == SERIAL) p.serial = *a.second;
            else if (a.first == ADB) p.adb = *a.second;
            else if (a.first == STATUS) p.status = *a.second;
            else if (a.first == REPORT) p.report = *a.second;
            else p.app_state = *a.second;
        }
    }
    extras.insert(extras.end(), args.begin() + static_cast<long>(start), args.end());
    if (!p.serial) throw Usage{"the following arguments are required: --serial"};
    if (!extras.empty()) {
        std::string all;
        for (std::size_t h = 0; h < extras.size(); ++h) all += (h ? " " : "") + py_text(extras[h]);
        throw Usage{"unrecognized arguments: " + all};
    }
    return false;
}

}  // namespace

int main(int argc, char** argv) {
    const std::vector<std::string> args(argv + 1, argv + argc);
    if (args.size() == 1 && args[0] == "--sources") {
        std::printf("%s\n", SDVCPP_SOURCES);
        return 0;
    }
    sdv::run::keep_child_ends();
    Parsed p;
    try {
        if (parse(args, p)) return 0;
    } catch (const Usage& u) {
        return usage_error(u.what);
    }
    std::string err;
    const int rc = sdv::appstatus::send(p.adb, *p.serial, p.status, p.report, p.app_state, sdv::appstatus::run_adb, err);
    std::fwrite(err.data(), 1, err.size(), stderr);
    return rc;
}
