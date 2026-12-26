// sdv_cockpit_push.cpp -- sdv-cockpit-push: keeps the cockpit app's view of the Orin current (sdv/cpp/cockpitpush). One
// host process on the Orin, beside the AAOS bridge's adb server.
//
//     sdv-cockpit-push run --serial-file F --adb A --app-status B [--status F] [--report F] [--databroker 127.0.0.1:PORT]
//                          [--cloud F] [--update F --answer F]
//     sdv-cockpit-push --sources
//
// THE STATUS. When the OTA status file, the agent's report or ota-lite's app-state.json (beside the status file) changes, it
// runs B, the deployed sdv-app-status, which reads them by its own rules and sends them. A `running` or
// `missing-until-parked` in app-state.json that is too old, and an app-state.json that is not there, go as not known: so there
// is a send with no file at all too. A refusal (exit 2) is not tried again until a file changes; any other failure is tried
// again after RETRY_NS. The agent's last refused wish (refused.json beside the report) counts as a file too: it is sent when it
// comes, and again when it goes, grows too old or has a time ahead of the clock (the clock was set back and its agent is dead). While the app warns it runs only right after a live record was taken: a hung one then ends
// before the warning has to be sent again.
// THE LIVE RECORD. The speed warning (from overspeed-warning's values in the databroker) and the connector's own word on its
// link to the cloud (--cloud, its cloud-link.json; not known when that is old, missing or not named) go to the app as one explicit broadcast of closed words
// (cockpitpush.hpp), at each change and again within the app's own expiry. The app shows none of it once it is old.
// After a failed send that succeeds again the status is sent again too: the Pi 5 may have booted in between.
//
// THE UPDATE. With --update and --answer: ota-lite's update.json goes to the app when it changes, and every
// UPDATE_POLL_NS while an offer has no answer; the app's word comes back in am's completion line and is written to the
// answer file for ota-lite. Each call carries a nonce of its own that the answer has to repeat. An answer is taken only while its
// offer is still the one in update.json, not from the call that puts the question, and once a yes or a no is taken no other
// is. In one pass either the status or the update is sent, so their calls never add up.
//
// adb is run as given (on the Orin the wrapper sdv/aaos/orin-adb): this program opens no adb connection, runs neither
// `adb connect` nor `adb root`, and adds no listener. The serial is read once from its owner-only file; no output names it.
// stdout holds one JSON line per event. Exit status: 0 after a stop, 1 a refused start, 2 a wrong command line.
#include <fcntl.h>
#include <sys/random.h>
#include <sys/stat.h>
#include <unistd.h>

#include <csignal>
#include <cstdint>
#include <cstdio>
#include <memory>
#include <string>
#include <vector>

#include "cockpitpush.hpp"
#include "sdvcpp/clock.hpp"
#include "sdvcpp/fs.hpp"
#include "sdvcpp/json.hpp"
#include "sdvcpp/kuksa.hpp"
#include "sdvcpp/run.hpp"
#include "sdvcpp/vhal.hpp"

#ifndef SDVCPP_SOURCES
#error "SDVCPP_SOURCES names the sources digest (build_image.py passes it)"
#endif

namespace sdv {
namespace cockpitpush {
namespace {

const char* const PROG = "sdv-cockpit-push";
const char* const USAGE =
    "usage: sdv-cockpit-push run --serial-file F --adb A --app-status B [--status F] [--report F]\n"
    "                            [--databroker 127.0.0.1:PORT] [--cloud F] [--update F --answer F]\n";
const char* const P_WARNING = "Vehicle.DualVm.Overspeed.IsWarning";
const char* const P_LIMIT = "Vehicle.DualVm.Overspeed.LimitKmh";
const char* const P_STATE = "Vehicle.DualVm.AppState.OverspeedWarning.State";
constexpr double TEST_CALL_TIMEOUT_S = 60.0;            // the -test variant: the load of the host never ends a call
constexpr std::size_t FILE_MAX = 4096;                  // app_status's larger bound

constexpr const char* APP_STATE_FILE = "app-state.json";    // ota_lite's APP_STATE_FILE
constexpr const char* WISH_FILE = "refused.json";       // cockpit_agent's, beside its report
constexpr double FILE_MAX_AGE_S = 60.0;                 // app_status's APP_STATE_MAX_AGE_S and WISH_MAX_AGE_S
constexpr double WISH_AHEAD_S = 5.0;                    // app_status's
constexpr double ANY_AHEAD = 1e18;                      // app_status does not judge an app-state ahead of the clock

constexpr double seconds(std::int64_t ns) { return static_cast<double>(ns) / 1e9; }

volatile std::sig_atomic_t g_stop = 0;
void on_signal(int) { g_stop = 1; }

struct Args {
    std::string serial_file, adb, app_status, report, cloud, update, answer;
    std::string status = "/run/sdv-local/status/v1/status.json";    // app_status's STATUS_PATH
    std::string databroker = "127.0.0.1:55555";
};

bool parse_args(const std::vector<std::string>& a, Args& out) {
    if (a.empty() || a[0] != "run" || a.size() % 2 == 0) return false;
    std::vector<std::string> seen;
    for (std::size_t i = 1; i < a.size(); i += 2) {
        for (const std::string& s : seen)
            if (s == a[i]) return false;
        seen.push_back(a[i]);
        const std::string& v = a[i + 1];
        if (a[i] == "--databroker") {
            if (v.compare(0, 4, "127.") != 0 || !kuksa::target_ok(v) || v.find_first_not_of("0123456789.:") != std::string::npos) return false;
            out.databroker = v;
            continue;
        }
        if (v.empty() || v[0] != '/') return false;     // every path is absolute: nothing is looked up
        if (a[i] == "--serial-file") out.serial_file = v;
        else if (a[i] == "--adb") out.adb = v;
        else if (a[i] == "--app-status") out.app_status = v;
        else if (a[i] == "--status") out.status = v;
        else if (a[i] == "--report") out.report = v;
        else if (a[i] == "--cloud") out.cloud = v;
        else if (a[i] == "--update") out.update = v;
        else if (a[i] == "--answer") out.answer = v;
        else return false;
    }
    return !out.serial_file.empty() && !out.adb.empty() && !out.app_status.empty() &&
           out.update.empty() == out.answer.empty();
}

int refuse(const std::string& why) {
    std::fprintf(stderr, "%s: refusing to start: %s\n", PROG, why.c_str());
    return 1;
}

// "" when the serial was read: a regular file of this user's only, one line, a serial of an adb form.
std::string read_serial(const std::string& path, std::string& serial) {
    struct stat st {};
    if (fs::read_regular(path, 128, serial) != fs::ReadError::None || ::lstat(path.c_str(), &st) != 0)
        return "the serial file cannot be read";
    if (st.st_uid != ::getuid() || (st.st_mode & 077) != 0) return "the serial file is not its owner's only";
    if (!serial.empty() && serial.back() == '\n') serial.pop_back();
    vhal::SerialKind kind{};
    std::string why;
    if (!vhal::serial_kind(serial, kind, why)) return "the serial file holds no serial of an adb form";
    return "";
}

void emit(const char* name, const std::vector<std::pair<const char*, std::string>>& fields) {
    json::Value v = json::Value::object();
    v.set("event", json::Value::string(name));
    v.set("t", json::Value::integer(clock::mono_ns()));
    for (const auto& f : fields) v.set(f.first, json::Value::string(f.second));
    std::printf("%s\n", json::dump(v, true).c_str());
    std::fflush(stdout);
}

class Run {
public:
    Run(Args a, std::string serial) : args_(std::move(a)), serial_(std::move(serial)), client_(new kuksa::Client(args_.databroker)) {}

    void loop() {
        emit("start", {});
        while (!g_stop) {
            const Live live = read_live();
            const bool taken = pacer_.due(live, clock::mono_ns()) && send_live(live);
            if (!g_stop && (taken || live.overspeed != Tri::Yes) && !step_status()) step_update();
            clock::sleep_ns(STEP_NS);
        }
        emit("stop", {});
    }

private:
    const Args args_;
    const std::string serial_;
    std::unique_ptr<kuksa::Client> client_;
    Pacer pacer_;
    std::string status_done_;                            // the files as last sent or refused
    std::int64_t status_retry_ns_ = 0;
    std::string update_done_, answer_;                   // update.json as last taken or refused; the app's word to it
    std::string question_;                               // the offer the app took last, which `answer_` belongs to
    std::int64_t strange_ns_ = -1;                       // when `answer-refused` was last said of it, -1 for not
    std::int64_t update_retry_ns_ = 0, update_sent_ns_ = 0;
    bool update_taken_ = false;                          // the app took it: only then is it asked again

    bool get(const char* path, kuksa::Datapoint& dp) {
        const double timeout = std::string(clock::kind()) == "virtual" ? TEST_CALL_TIMEOUT_S : seconds(CALL_TIMEOUT_NS);
        const kuksa::Status s = client_->get_value(path, timeout, dp);
        if (s.ok()) return true;
        client_.reset(new kuksa::Client(args_.databroker));
        return false;
    }

    Live read_live() {
        Live live;
        kuksa::Datapoint warning, limit, state;
        const bool w = get(P_WARNING, warning) && warning.has_ts && warning.value.kind == kuksa::Value::Kind::Bool;
        const bool l = w && get(P_LIMIT, limit) && limit.value.kind == kuksa::Value::Kind::Uint32;
        const bool s = l && get(P_STATE, state) && state.value.kind == kuksa::Value::Kind::String;
        set_overspeed(live, s ? state.value.s : "", w, warning.value.b, warning.ts_ns, l, limit.value.u, clock::wall_ns());
        struct stat st {};
        std::string text;
        if (!args_.cloud.empty() && ::lstat(args_.cloud.c_str(), &st) == 0 &&         // the time first: a file renamed over it is younger
            fs::read_regular(args_.cloud, LINK_MAX_BYTES, text) == fs::ReadError::None)
            live.cloud = cloud_word(text, clock::wall_ns() - (static_cast<std::int64_t>(st.st_mtim.tv_sec) * 1000000000 + st.st_mtim.tv_nsec));
        return live;
    }

    // Whether the app took it.
    bool send_live(const Live& live) {
        run::Options o;
        o.argv = {args_.adb, "-s", serial_, "shell"};
        const std::vector<std::string> words = live_words(live);
        o.argv.insert(o.argv.end(), words.begin(), words.end());
        o.timeout_s = seconds(LIVE_TIMEOUT_NS);
        o.merge_stderr = true;
        const run::Result r = run::run(o);
        const int code = completion_code(r.out);
        const bool ok = r.how == run::Result::How::Exited && r.code == 0 && code == TAKEN;
        const bool back = ok && pacer_.last_failed();
        if (ok) {
            pacer_.taken(live, clock::mono_ns());
            emit("live-sent", {{"overspeed", word_after(words, "overspeed")}, {"cloud", word_after(words, "cloud")}});
        } else {
            if (!pacer_.last_failed())
                emit("live-failed", {{"why", r.how != run::Result::How::Exited || r.code != 0 ? "adb"
                                             : code == REFUSED                                 ? "refused by the app"
                                                                                               : "no receiver"}});
            pacer_.failed(clock::mono_ns());
        }
        if (back) {
            status_done_.clear();
            update_done_.clear();
        }
        return ok;
    }

    static std::string word_after(const std::vector<std::string>& words, const std::string& key) {
        for (std::size_t i = 0; i + 1 < words.size(); ++i)
            if (words[i] == key) return words[i + 1];
        return "";
    }

    static std::string file_state(const std::string& path, bool& there) {
        std::string text;
        if (path.empty()) return "-";
        const fs::ReadError e = fs::read_regular(path, FILE_MAX, text);
        if (e == fs::ReadError::Missing) return "-";
        there = true;                                    // a file off the rules is sdv-app-status's to refuse
        return e == fs::ReadError::None ? "=" + text : std::string("!") + fs::read_error_name(e);
    }

    // app-state.json or refused.json as sdv-app-status takes it: "-" for none, "~" and the text for one that is too old to say
    // anything, which an app-state of `missing` never is.
    static std::string aged_state(const std::string& path, double ahead_s) {
        bool there = false;
        const std::string text = file_state(path, there);
        struct stat st {};
        if (text.find("\"missing\"") != std::string::npos || ::stat(path.c_str(), &st) != 0) return text;
        const double age = seconds(clock::wall_ns()) - static_cast<double>(st.st_mtim.tv_sec) - static_cast<double>(st.st_mtim.tv_nsec) / 1e9;
        return (age > FILE_MAX_AGE_S || age < -ahead_s ? "~" : "") + text;
    }

    static std::string beside(const std::string& path, const char* name) { return path.substr(0, path.rfind('/') + 1) + name; }

    // Whether it made a call.
    bool step_status() {
        const std::int64_t now = clock::mono_ns();
        if (now < status_retry_ns_ || pacer_.last_failed()) return false;
        bool there = false;
        const std::string status = file_state(args_.status, there);
        const std::string app_path = beside(args_.status, APP_STATE_FILE);
        const std::string app = aged_state(app_path, ANY_AHEAD);
        const std::string wish = aged_state(args_.report.empty() ? "" : beside(args_.report, WISH_FILE), WISH_AHEAD_S);
        const std::string state = std::to_string(status.size()) + ":" + status + std::to_string(app.size()) + ":" + app +
                                  std::to_string(wish.size()) + ":" + wish + file_state(args_.report, there);
        if (state == status_done_) return false;             // no file at all has a word too: the app is not known
        run::Options o;
        o.argv = {args_.app_status, "--serial", serial_, "--adb", args_.adb, "--status", args_.status, "--app-state", app_path};
        if (!args_.report.empty()) o.argv.insert(o.argv.end(), {"--report", args_.report});
        o.timeout_s = seconds(STATUS_TIMEOUT_NS);
        o.merge_stderr = true;
        const run::Result r = run::run(o);
        const bool exited = r.how == run::Result::How::Exited;
        if (exited && (r.code == 0 || r.code == 2)) {
            status_done_ = state;
            emit(r.code == 0 ? "status-sent" : "status-refused", {});
        } else {
            status_retry_ns_ = clock::mono_ns() + RETRY_NS;
            emit("status-failed", {{"how", run::how_name(r.how)}});
        }
        return true;
    }

    void step_update() {
        const std::int64_t now = clock::mono_ns();
        if (args_.update.empty() || now < update_retry_ns_ || pacer_.last_failed()) return;
        std::string text;
        const fs::ReadError e = fs::read_regular(args_.update, UPDATE_MAX_BYTES, text);
        const bool gone = e == fs::ReadError::Missing;
        const std::string state = gone ? "-" : e == fs::ReadError::None ? "=" + text : std::string("!") + fs::read_error_name(e);
        Update u;
        const bool good = gone || (e == fs::ReadError::None && read_update(text, u));
        const bool news = state != update_done_;
        if (!good) {
            if (news) emit("update-refused", {{"by", "form"}});
            update_done_ = state;
            return;
        }
        const std::string question = u.state == "offered" ? std::to_string(u.ask) + " " + u.statement : question_;
        const bool first = question != question_;
        if (first) answer_.clear();
        if (!news && (!update_taken_ || !answer_open(u, answer_) || now - update_sent_ns_ < UPDATE_POLL_NS)) return;
        const std::string nonce = new_nonce();
        if (nonce.empty()) return;                       // no random bytes yet: the next pass tries again
        run::Options o;
        o.argv = {args_.adb, "-s", serial_, "shell"};
        const std::vector<std::string> words = update_words(u, nonce);
        o.argv.insert(o.argv.end(), words.begin(), words.end());
        o.timeout_s = seconds(UPDATE_TIMEOUT_NS);
        o.merge_stderr = true;
        const run::Result r = run::run(o);
        const int code = r.how == run::Result::How::Exited && r.code == 0 ? completion_code(r.out) : -1;
        update_sent_ns_ = clock::mono_ns();
        if (code != TAKEN && code != REFUSED) {
            update_retry_ns_ = update_sent_ns_ + RETRY_NS;
            emit("update-failed", {{"why", code < 0 ? "adb" : "no receiver"}});
            return;
        }
        if (news) emit(code == TAKEN ? "update-sent" : "update-refused", {{code == TAKEN ? "state" : "by", code == TAKEN ? u.state : "app"}});
        update_done_ = state;
        update_taken_ = code == TAKEN;
        if (code != TAKEN) return;
        question_ = question;
        if (news) strange_ns_ = -1;
        // Nobody can have answered a question in the call that puts it; one put before this program's start is asked again.
        if (first || !answer_open(u, answer_)) return;
        bool strange = false;
        const std::string answer = update_answer(u, nonce, r.out, strange);
        if (strange && (strange_ns_ < 0 || update_sent_ns_ - strange_ns_ >= STRANGE_AGAIN_NS)) {
            strange_ns_ = update_sent_ns_;
            emit("answer-refused", {{"why", "it does not repeat this call's nonce"}});
        } else if (strange_ns_ >= 0 && r.out.find(u.statement + " " + nonce + " ") != std::string::npos) {
            strange_ns_ = -1;
            emit("answer-heard", {});                    // the app was renewed meanwhile
        }
        if (answer.empty() || answer == answer_) return;
        std::string now_text;
        if (fs::read_regular(args_.update, UPDATE_MAX_BYTES, now_text) != fs::ReadError::None || now_text != text) return;
        if (!write_answer(answer_text(u, answer))) {
            emit("answer-failed", {});                   // asked again at the next poll
            return;
        }
        answer_ = answer;
        emit("answer", {{"answer", answer}, {"ask", std::to_string(u.ask)}, {"wall_s", std::to_string(clock::wall_ns() / 1000000000)}});
    }

    // 128 random bits as hexadecimal digits, "" when the kernel has none.
    static std::string new_nonce() {
        unsigned char b[16];
        if (::getrandom(b, sizeof b, GRND_NONBLOCK) != static_cast<ssize_t>(sizeof b)) return "";
        std::string out;
        for (const unsigned char c : b) {
            out += "0123456789abcdef"[c >> 4];
            out += "0123456789abcdef"[c & 15];
        }
        return out;
    }

    // Through a rename, so ota-lite never reads half of it.
    bool write_answer(const std::string& text) {
        const std::string tmp = args_.answer + ".tmp";
        ::unlink(tmp.c_str());
        const int fd = ::open(tmp.c_str(), O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC, 0644);
        if (fd < 0) return false;
        const bool ok = ::write(fd, text.data(), text.size()) == static_cast<ssize_t>(text.size());
        return (::close(fd) == 0) && ok && std::rename(tmp.c_str(), args_.answer.c_str()) == 0;
    }
};

int cmd_run(const Args& a) {
    const std::string no_token = kuksa::token_problem(a.databroker);
    if (!no_token.empty()) return refuse(no_token);
    std::string serial;
    const std::string why = read_serial(a.serial_file, serial);
    if (!why.empty()) return refuse(why);
    if (::access(a.adb.c_str(), X_OK) != 0) return refuse("--adb is no executable file");
    if (::access(a.app_status.c_str(), X_OK) != 0) return refuse("--app-status is no executable file");
    struct sigaction sa {};
    sa.sa_handler = on_signal;
    sigemptyset(&sa.sa_mask);
    sigaction(SIGTERM, &sa, nullptr);
    sigaction(SIGINT, &sa, nullptr);
    Run(a, serial).loop();
    return 0;
}

}  // namespace
}  // namespace cockpitpush
}  // namespace sdv

int main(int argc, char** argv) {
    const std::vector<std::string> args(argv + 1, argv + argc);
    if (args.size() == 1 && args[0] == "--sources") {
        std::printf("%s\n", SDVCPP_SOURCES);
        return 0;
    }
    sdv::run::keep_child_ends();
    sdv::clock::init();
    sdv::cockpitpush::Args a;
    if (!sdv::cockpitpush::parse_args(args, a)) {
        std::fputs(sdv::cockpitpush::USAGE, stderr);
        return 2;
    }
    return sdv::cockpitpush::cmd_run(a);
}
