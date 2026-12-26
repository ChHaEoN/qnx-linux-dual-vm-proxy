// sdv_cockpit_orin.cpp -- sdv-cockpit-orin: the day's adb server and the cockpit agent's unit on the Orin
// (sdv/cpp/cockpitorin). In the deploy set's bin/; run by the login, never as root.
//
//     <deploy>/bin/sdv-cockpit-orin server start --serial-file F [--tree T] | server stop | server status [--tree T]
//     <deploy>/bin/sdv-cockpit-orin agent start --serial-file F --state-dir D [--downlink off|dry|apply] --cpus LIST [--tree T]
//     <deploy>/bin/sdv-cockpit-orin agent stop | agent status
//
// THE TREE. The adb image's pin, the agent and its adb wrapper are read from <deploy>/sdv/aaos, where <deploy> is the directory
// above the binary's own bin/. --tree T names another directory for all three, for a binary installed apart from sdv/; what is
// read there is checked the same way.
//
// SERVER START. vhal_orin.py's server line and checks, through sdvcpp's ports: the adb image present by its pinned ID, a
// running sdv-aaos-adb from that image with its socket, or none; nothing on port 5037; and the route to the serial
// file's address over the boards' switch; SDV_CONTAINER_CPUSET, when set, by the stack's rule. A server found running is
// reused: nothing is started and no word file written, and the line printed says whether server stop stops it (it is this
// launcher's own, by the word file) or leaves it. Else the word of the new server's label is written to
// /run/sdv-local/cockpit/adb-server.word (0600) before docker run, and the server is waited for, SERVER_WAIT_NS at most;
// one that does not come up is stopped and removed, and its word file with it. A launcher killed while it waits leaves
// both, for server stop. From the word file on, a start holds /run/sdv-local/cockpit/adb-server.lock, as a stop does: a
// second one at once is refused, and a start looks for a server again once it holds the lock.
// SERVER STOP. Stops and removes the containers whose label holds the word file's word, by ID, never by name, and
// deletes the file once they are gone. With no word file there is nothing of this launcher's to stop: exit 0.
//
// AGENT START. Every check, then the directories, then the unit: `sudo -n install -d` for /run/sdv-local/cockpit and its
// report and desired directories, the login's alone (0700); `sudo -n systemd-run` of cockpit_agent.py as the transient unit
// sdv-cockpit-agent, as the login, with NoNewPrivileges, --cpus as AllowedCPUs and a fixed description, so neither the
// unit's line nor the journal holds the serial: the line names the serial file. --downlink is passed on as given, with the
// desired directory; what `apply` needs is the agent's own check. The agent then starts a container of its own that reads the car's
// speed and gear (car_motion.py), so SDV_CONTAINER_CPUSET and SDV_VSS_AUTH, when set, go into the unit's environment: a list of
// CPUs and the path of the token deployment, never a token.
// The unit is then read `active` for SETTLE_NS: systemd-run returns once python3 runs, before the agent's own start checks
// (its ledger, what `apply` needs), and --collect takes away a unit that failed; its journal says why. A systemd-run that
// gives no answer in SUDO_S may have handed its start job over already: the unit is stopped and its state read and told.
// AGENT STOP. `sudo -n systemctl stop` (unless the unit is inactive already), read back inactive.
//
// Exit status: 0; 1 a refusal or a failed step, on stderr; 2 a command line not of the forms above, none of it echoed. No
// line printed holds the serial, an address, a digest or a path. A tool's own text is never printed but for the words of
// `ip` and docker that a check names (an interface; a route's type and a container's state when plain_word takes them): a
// step that failed is named with its exit status.
//
// THE TEST SEAMS. SDV_COCKPIT_TEST_ROOT, SDV_COCKPIT_TEST_MACHINE and SDV_COCKPIT_TEST_UID are read by the -test variant
// only (the one linked with the virtual clock): a directory every path is taken under, uname's machine, the user's ID.
#include <algorithm>
#include <cctype>
#include <cerrno>
#include <climits>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <fcntl.h>
#include <grp.h>
#include <map>
#include <optional>
#include <pwd.h>
#include <set>
#include <sys/random.h>
#include <sys/stat.h>
#include <sys/utsname.h>
#include <unistd.h>
#include <vector>

#include "cockpitorin.hpp"
#include "sdvcpp/clock.hpp"
#include "sdvcpp/fs.hpp"
#include "sdvcpp/run.hpp"
#include "sdvcpp/text.hpp"
#include "sdvcpp/vhal.hpp"

namespace sdv {
namespace cockpitorin {
namespace {

const std::string PROG = "sdv-cockpit-orin", UNIT = "sdv-cockpit-agent", ADB = "sdv-aaos-adb";
const std::string RUN_DIR = "/run/sdv-local/cockpit", REPORT_DIR = RUN_DIR + "/report", DESIRED_DIR = RUN_DIR + "/desired";
const std::string WORD_FILE = RUN_DIR + "/adb-server.word", LOCK_FILE = RUN_DIR + "/adb-server.lock";
const std::string CPUSET_ENV = "SDV_CONTAINER_CPUSET", AUTH_ENV = "SDV_VSS_AUTH";
const std::string SERVER_SOCKET = "server.sock";          // vhal_orin.SERVER_SOCKET
constexpr long long ADB_PORT = 5037;
constexpr std::int64_t SERVER_WAIT_NS = 10000000000;     // vhal_orin.SERVER_WAIT_S
constexpr std::int64_t POLL_NS = 250000000;              // vhal_orin.POLL_S
constexpr std::int64_t SETTLE_NS = 5000000000;           // design: how long a new unit must stay active to count as started
constexpr double SUDO_S = 30.0;                          // design: one privileged step
constexpr double UNIT_STOP_S = 120.0;                    // design: above systemd's own stop timeout, 90 s by default
constexpr int DOCKER_STOP_S = 10;                        // vhal_launch.DOCKER_STOP_S

const char* const USAGE =
    "usage: <deploy>/bin/sdv-cockpit-orin server start --serial-file F [--tree T] | server stop | server status [--tree T]\n"
    "       <deploy>/bin/sdv-cockpit-orin agent start --serial-file F --state-dir D [--downlink off|dry|apply] --cpus LIST [--tree T]\n"
    "       <deploy>/bin/sdv-cockpit-orin agent stop | agent status\n";

struct Usage {
    std::string text;
};

std::string serial;                                      // the serial file's value, once read: say() hides it

void say(FILE* to, const std::string& text) { std::fprintf(to, "%s: %s\n", PROG.c_str(), no_address(text, serial).c_str()); }

const char* seam(const char* name) {                     // nullptr in the deployed binary, whatever the environment holds
    return std::string(clock::kind()) == "virtual" ? std::getenv(name) : nullptr;
}

Host this_host(const std::string& tree = "") {
    Host h;
    char real[PATH_MAX];
    if (const char* root = seam("SDV_COCKPIT_TEST_ROOT")) h.root = ::realpath(root, real) != nullptr ? real : "/nonexistent";
    utsname u{};
    if (::uname(&u) == 0) {
        h.system = u.sysname;
        h.machine = u.machine;
    }
    if (const char* machine = seam("SDV_COCKPIT_TEST_MACHINE")) h.machine = machine;
    h.uid = ::geteuid() == 0 ? 0 : static_cast<long long>(::getuid());
    h.gid = static_cast<long long>(::getgid());
    if (const char* uid = seam("SDV_COCKPIT_TEST_UID")) h.uid = std::atoll(uid);
    if (h.system != "Linux" || h.machine != "aarch64") refuse("run it on the Orin: Linux on aarch64");
    if (h.uid == 0) refuse("run it as the login, never as root: it takes each privileged step through sudo");
    const ssize_t n = ::readlink("/proc/self/exe", real, sizeof real - 1);
    const std::string self(real, n > 0 ? static_cast<std::size_t>(n) : 0);
    const std::size_t cut = self.rfind("/bin/");
    if (cut != std::string::npos && cut > h.root.size() && self.compare(0, h.root.size(), h.root) == 0)
        h.deploy = self.substr(h.root.size(), cut - h.root.size());
    if (!plain_path(h.deploy)) refuse("it runs from the deploy tree's bin/, at a plain absolute path");
    h.installed = h.deploy;
    if (!tree.empty()) {
        // resolved, so that the state directory's check knows the tree by its one name
        if (!plain_path(tree) || ::realpath(h.at(tree).c_str(), real) == nullptr || std::string(real).compare(0, h.root.size(), h.root) != 0)
            refuse("--tree is not a directory's plain absolute path");
        h.deploy = std::string(real).substr(h.root.size());
        if (!plain_path(h.deploy)) refuse("--tree is not a directory's plain absolute path");
    }
    return h;
}

// --- the tools ------------------------------------------------------------------------------------------------------------

std::string tool(const Host& h, const std::string& name) {
    for (const char* dir : {"/usr/sbin/", "/usr/bin/", "/sbin/", "/bin/"}) {
        struct stat st {};
        const std::string path = dir + name;
        if (::stat(h.at(path).c_str(), &st) == 0 && S_ISREG(st.st_mode) && ::access(h.at(path).c_str(), X_OK) == 0) return path;
    }
    refuse(name + " not found in the system's bin directories");
}

vhal::Runner runner(const Host& h) {
    return [root = h.root](const std::vector<std::string>& argv, double timeout_s) {
        std::vector<std::string> placed = argv;
        placed[0] = root + placed[0];
        return vhal::run_query(placed, timeout_s);
    };
}

bool done(const vhal::Answer& a) { return a.exc.empty() && a.rc == 0; }
std::string ended(const vhal::Answer& a) { return a.exc.empty() ? "exit " + std::to_string(a.rc) : a.exc; }
std::string stripped(const vhal::Answer& a) { return text::utf8(text::strip(text::decode_utf8_replace(a.text))); }

struct Login {
    std::string user, group;
};

Login login(const Host& h) {
    const passwd* p = ::getpwuid(static_cast<uid_t>(h.uid));
    const std::string user = p != nullptr ? p->pw_name : "";
    const ::group* g = ::getgrgid(static_cast<gid_t>(h.gid));
    const std::string group = g != nullptr ? g->gr_name : "";
    if (!plain_path("/" + user) || !plain_path("/" + group)) refuse("the login's user or group has no plain name on this host");
    return Login{user, group};
}

void make_dir(const vhal::Runner& run, const std::string& sudo, const Login& who, const std::string& dir) {
    const vhal::Answer a = run({sudo, "-n", "install", "-d", "-m", "0700", "-o", who.user, "-g", who.group, dir}, SUDO_S);
    if (!done(a)) fail("a directory of the hand-off could not be made through sudo (" + ended(a) + ")");
}

// The unit's state as systemctl says it, or "in a state not understood".
std::string unit_state(const vhal::Runner& run, const std::string& systemctl) {
    const vhal::Answer a = run({systemctl, "is-active", UNIT}, vhal::QUERY_S);
    const std::string word = stripped(a);
    for (const char* known : {"active", "inactive", "failed", "activating", "deactivating", "reloading", "refreshing", "maintenance"})
        if (a.exc.empty() && word == known) return word;
    return "in a state not understood";
}

// --- the adb server -------------------------------------------------------------------------------------------------------

std::optional<vhal::Server> find_server(const vhal::Runner& run, const std::string& docker) {
    std::optional<vhal::Server> found;
    std::string why;
    if (vhal::find_server(run, docker, found, why) != vhal::Query::Ok) refuse("docker ps failed: the adb server cannot be looked for");
    return found;
}

// Any listener on adb's usual port refuses: every process of the host's network namespace could use that server
// (vhal_orin.check_no_listener).
void check_no_listener(const Host& h) {
    std::set<std::string> found;
    for (const auto& [address, loopback] : vhal::listeners(h.at("/proc"), ADB_PORT))
        found.insert(loopback ? "loopback" : address == "0.0.0.0" || address == "::" ? address : "an address of this host");
    if (found.empty()) return;
    std::string names;
    for (const auto& w : found) names += (names.empty() ? "" : ", ") + w;
    refuse("something listens on port " + std::to_string(ADB_PORT) + " (" + names +
           "): the adb server listens on no TCP port, stop that one first");
}

// Whether the container's adb server has its socket (vhal_orin.socket_there).
bool socket_there(const vhal::Runner& run, const std::string& docker, const std::string& id, const AdbPin& pin) {
    return done(run({docker, "exec", id, "test", "-S", pin.home + "/" + SERVER_SOCKET}, vhal::QUERY_S));
}

// vhal_orin.private_argv: the library's line with the server on a socket in adb's home, on no TCP port, and mDNS off. It is
// made here, not in sdvcpp's library, because a change there moves the pins of every target.
void make_private(std::vector<std::string>& line, const AdbPin& pin) {
    const std::vector<std::string> tail = {"-L", "tcp:localhost:5037", "nodaemon", "server"};
    const auto at = std::find(line.begin(), line.end(), "--entrypoint");
    if (at == line.end() || line.size() < tail.size() || !std::equal(tail.begin(), tail.end(), line.end() - 4))
        refuse("the adb server's line is not the library's: nothing started");
    line.erase(line.end() - 4, line.end() - 2);
    line.insert(std::find(line.begin(), line.end(), "--entrypoint"),
                {"-e", "ADB_SERVER_SOCKET=localfilesystem:" + pin.home + "/" + SERVER_SOCKET, "-e", "ADB_MDNS=0"});
}

std::string state_word(const vhal::Server& s) { return plain_word(s.state) ? s.state : "a state not understood"; }

// vhal_orin's rule for a server found: running, from the pinned image, with its socket.
void check_server(const vhal::Runner& run, const std::string& docker, const vhal::Server& s, const AdbPin& pin) {
    if (s.state != "running") refuse("a container named " + ADB + " is there but not running (" + state_word(s) + "): remove it first");
    if (s.image != pin.id) refuse("the adb server found running is not the pinned adb image");
    if (!socket_there(run, docker, s.id, pin)) refuse("the adb server found running has no socket of its own: remove it first");
}

void check_route(const Host& h, const vhal::Runner& run, const std::string& ip) {
    std::string dev, why;
    if (vhal::route_device(run, ip, serial.substr(0, serial.rfind(':')), h.at("/sys/class/net"), dev, why)) return;
    const std::string head = "the route to the Pi 5's address is not a unicast route (";     // sdvcpp's text, then `ip`'s word
    if (why.compare(0, head.size(), head) == 0 && !plain_word(why.substr(head.size(), why.size() - head.size() - 1)))
        why = head + "a type not understood)";
    refuse(why);
}

std::vector<std::string> labelled(const vhal::Runner& run, const std::string& docker, const std::string& word, bool running) {
    std::vector<std::string> argv = {docker, "ps"};
    if (!running) argv.push_back("-a");
    argv.insert(argv.end(), {"-q", "--no-trunc", "--filter", "label=sdv.aaos.adb=" + word});
    if (running) argv.insert(argv.end(), {"--filter", "status=running"});
    const vhal::Answer a = run(argv, vhal::QUERY_S);
    if (!done(a)) refuse("docker ps failed (" + ended(a) + ")");
    std::vector<std::string> ids;
    for (const auto& w : text::split(text::decode_utf8_replace(a.text))) {
        const std::string id = text::utf8(w);
        if (id.size() >= 12 && id.size() <= 64 && id.find_first_not_of("0123456789abcdef") == std::string::npos) ids.push_back(id);
    }
    return ids;
}

// Stops and removes the containers of `word`, by ID; whether there was one. A Stop when one is still there after.
bool remove_server(const vhal::Runner& run, const std::string& docker, const std::string& word) {
    const std::vector<std::string> ids = labelled(run, docker, word, false);
    for (const auto& id : ids) {
        run({docker, "stop", "-t", std::to_string(DOCKER_STOP_S), id}, vhal::QUERY_S + DOCKER_STOP_S);
        run({docker, "rm", "-f", id}, vhal::QUERY_S);
    }
    if (!ids.empty() && !labelled(run, docker, word, false).empty()) fail("the adb server is still there: its word file is kept");
    return !ids.empty();
}

// The word file's word: "" when there is no file (missing), or it is not this launcher's.
std::string read_word(const Host& h, bool& missing) {
    std::string word;
    const std::string why = read_own(h.at(WORD_FILE), h.uid, 17, word, missing);
    return why.empty() && word.size() == 16 && word.find_first_not_of("0123456789abcdef") == std::string::npos ? word : "";
}

void drop_word_file(const Host& h, const std::string& word) {     // only the file that still holds `word`
    bool missing = false;
    if (read_word(h, missing) != word) return;
    if (::unlink(h.at(WORD_FILE).c_str()) != 0 && errno != ENOENT) fail("the server's word file cannot be deleted");
}

void take_lock(const Host& h, fs::Lock& lock) {
    const fs::Lock::Got got = lock.take(h.at(LOCK_FILE));
    if (got == fs::Lock::Got::Held) refuse("another server start or server stop is running");
    if (got != fs::Lock::Got::Taken) refuse("the adb server's lock file cannot be taken");
}

std::string new_word() {
    unsigned char raw[8];
    if (::getrandom(raw, sizeof raw, 0) != static_cast<ssize_t>(sizeof raw)) refuse("no random word for the server's label");
    char out[17];
    for (int k = 0; k < 8; ++k) std::snprintf(out + 2 * k, 3, "%02x", raw[k]);
    return out;
}

void write_word_file(const Host& h, const std::string& word) {
    const std::string path = h.at(WORD_FILE), tmp = path + ".tmp", line = word + "\n";
    ::unlink(tmp.c_str());
    const int fd = ::open(tmp.c_str(), O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC, 0600);
    bool ok = fd >= 0 && ::write(fd, line.data(), line.size()) == static_cast<ssize_t>(line.size());
    if (fd >= 0) ok = ::close(fd) == 0 && ok;
    if (ok && ::rename(tmp.c_str(), path.c_str()) == 0) return;
    ::unlink(tmp.c_str());
    refuse("the server's word file cannot be written: no server started");
}

void wait_server(const Host& h, const vhal::Runner& run, const std::string& docker, const std::string& word, const AdbPin& pin) {
    const std::int64_t until = clock::mono_ns() + SERVER_WAIT_NS;
    while (true) {
        const std::vector<std::string> up = labelled(run, docker, word, true);
        check_no_listener(h);
        if (!up.empty() && socket_there(run, docker, up.front(), pin)) return;
        if (clock::mono_ns() >= until)
            refuse("the adb server did not come up within 10 s (its container running, its socket there)");
        clock::sleep_ns(POLL_NS);
    }
}

int server_start(const Host& h, const std::string& serial_file) {
    serial = read_serial(h, serial_file);
    std::string cpuset;
    if (const char* given = std::getenv(CPUSET_ENV.c_str())) {
        cpuset = given;
        const std::string why = cpu_list_fault(cpuset);
        if (!why.empty()) refuse(CPUSET_ENV + " " + why);
    }
    const AdbPin pin = read_adb_pin(h);
    const std::string docker = tool(h, "docker"), ip = tool(h, "ip"), sudo = tool(h, "sudo");
    const Login who = login(h);
    const vhal::Runner run = runner(h);
    const vhal::Answer image = run({docker, "image", "inspect", "-f", "{{.Id}} {{.Os}}/{{.Architecture}}", pin.id}, vhal::QUERY_S);
    if (!done(image) || stripped(image) != pin.id + " linux/arm64")
        refuse("the adb image is not here by its pinned ID as linux/arm64: it is loaded from the deploy set, never pulled or built here");
    const std::optional<vhal::Server> found = find_server(run, docker);
    check_no_listener(h);
    if (found) check_server(run, docker, *found, pin);
    check_route(h, run, ip);
    if (found) {
        bool missing = false;
        const std::string mine = read_word(h, missing);
        const std::vector<std::string> ids = mine.empty() ? std::vector<std::string>{} : labelled(run, docker, mine, true);
        const bool own = std::find(ids.begin(), ids.end(), found->id) != ids.end();
        say(stdout, std::string(own ? "this launcher's" : "the") + " adb server " + ADB + " already runs from the pinned image: reused, and " +
                        (own ? "server stop stops it" : "left running by server stop"));
        return 0;
    }
    const std::string word = new_word();
    std::vector<std::string> line;
    std::string why;
    if (!vhal::server_argv(docker, pin.id, word, pin.uid, pin.gid, pin.home, cpuset, line, why)) refuse(why);
    make_private(line, pin);
    make_dir(run, sudo, who, RUN_DIR);
    fs::Lock lock;
    take_lock(h, lock);
    if (find_server(run, docker) || !vhal::listeners(h.at("/proc"), ADB_PORT).empty())
        refuse("an adb server came up meanwhile: nothing started; run server start again to reuse it");
    write_word_file(h, word);
    bool answered = false;
    try {
        const vhal::Answer a = run(line, vhal::QUERY_S);
        answered = a.exc.empty();
        if (!done(a))
            refuse("the adb server did not start: docker run " + (a.exc.empty() ? "exited " + std::to_string(a.rc) : "failed (" + a.exc + ")"));
        wait_server(h, run, docker, word, pin);
    } catch (const Stop& first) {
        try {
            const bool was = remove_server(run, docker, word);
            if (!answered && !was) fail("docker may still make the container: its word file is kept");
            drop_word_file(h, word);
        } catch (const Stop& second) {
            refuse(first.text + "; then " + second.text + ", and server stop tries again");
        }
        throw;
    }
    say(stdout, "the adb server " + ADB + " runs, on a socket of its own");
    return 0;
}

int server_stop(const Host& h) {
    bool missing = false;
    std::string word = read_word(h, missing);
    fs::Lock lock;
    if (!word.empty()) {                                 // read again under the lock: a start or a stop may just have ended
        take_lock(h, lock);
        word = read_word(h, missing);
    }
    if (missing) {
        say(stdout, "no word file: no server of this launcher's to stop");
        return 0;
    }
    if (word.empty()) refuse("the server's word file is not this launcher's: nothing stopped");
    const bool was = remove_server(runner(h), tool(h, "docker"), word);
    drop_word_file(h, word);
    say(stdout, was ? "the adb server is stopped and removed" : "the adb server was gone already");
    return 0;
}

int server_status(const Host& h) {
    const AdbPin pin = read_adb_pin(h);
    const std::string docker = tool(h, "docker");
    const vhal::Runner run = runner(h);
    check_no_listener(h);
    const std::optional<vhal::Server> found = find_server(run, docker);
    std::string state = "not there";
    if (found && found->state != "running") state = plain_word(found->state) ? found->state : "in " + state_word(*found);
    else if (found && found->image != pin.id) state = "running, not from the pinned image";
    else if (found) state = std::string("running from the pinned image, ") + (socket_there(run, docker, found->id, pin) ? "on a socket of its own" : "with no socket of its own");
    say(stdout, ADB + " is " + state);
    return 0;
}

// --- the agent ------------------------------------------------------------------------------------------------------------

// systemd-run gave no answer: its start job may be with systemd already, and killing the client does not cancel it.
[[noreturn]] void stop_unanswered(const vhal::Runner& run, const std::string& sudo, const std::string& systemctl, const std::string& how) {
    const vhal::Answer a = run({sudo, "-n", "systemctl", "stop", UNIT}, UNIT_STOP_S);
    const std::string now = unit_state(run, systemctl);
    const bool stopped = a.exc.empty() && (a.rc == 0 || a.rc == 5) && now == "inactive";     // 5: systemd knows no such unit
    fail("systemd-run gave no answer (" + how + "); " +
         (stopped ? "the unit " + UNIT + " was stopped and is inactive"
                  : "stopping the unit " + UNIT + " is not confirmed (" + ended(a) + "), it is " + now +
                        " and may still start: read agent status, then agent stop"));
}

int agent_start(const Host& h, const std::string& serial_file, const std::string& state_dir, const std::string& downlink, const std::string& cpus) {
    serial = read_serial(h, serial_file);
    check_state_dir(h, state_dir);
    const std::string agent = h.deploy + "/sdv/aaos/cockpit_agent.py", wrapper = h.deploy + "/sdv/aaos/orin-adb";
    if (::access(h.at(agent).c_str(), R_OK) != 0) refuse("the deploy tree holds no sdv/aaos/cockpit_agent.py");
    if (::access(h.at(wrapper).c_str(), X_OK) != 0) refuse("the deploy tree's sdv/aaos/orin-adb is not executable");
    std::vector<std::string> given;          // what the agent's own container needs of this environment
    if (const char* cpuset = std::getenv(CPUSET_ENV.c_str())) {
        const std::string why = cpu_list_fault(cpuset);
        if (!why.empty()) refuse(CPUSET_ENV + " " + why);
        given.push_back("--setenv=" + CPUSET_ENV + "=" + cpuset);
    }
    if (const char* auth = std::getenv(AUTH_ENV.c_str())) {
        const std::string path = auth;
        if (path.size() < 2 || path[0] != '/' || !std::all_of(path.begin(), path.end(), [](unsigned char c) {
                return (c < 0x80 && std::isalnum(c) != 0) || std::string("/_.@-").find(static_cast<char>(c)) != std::string::npos; }))
            refuse(AUTH_ENV + " is not a plain absolute path");
        given.push_back("--setenv=" + AUTH_ENV + "=" + path);
    }
    const AdbPin pin = read_adb_pin(h);
    const std::string docker = tool(h, "docker"), ip = tool(h, "ip"), sudo = tool(h, "sudo"), systemctl = tool(h, "systemctl"),
                      python = tool(h, "python3");
    const Login who = login(h);
    const vhal::Runner run = runner(h);
    const std::optional<vhal::Server> found = find_server(run, docker);
    if (!found) refuse("no " + ADB + " runs: start the day's server first (server start)");
    check_no_listener(h);
    check_server(run, docker, *found, pin);
    check_route(h, run, ip);
    const std::string before = unit_state(run, systemctl);
    if (before != "inactive") refuse("the unit " + UNIT + " is " + before + ": stop it first (agent stop)");
    for (const auto& dir : {RUN_DIR, REPORT_DIR, DESIRED_DIR}) make_dir(run, sudo, who, dir);
    std::vector<std::string> line = {
        sudo, "-n", "systemd-run", "--unit=" + UNIT, "--uid=" + who.user, "--gid=" + who.group, "--property=Type=exec",
        "--property=NoNewPrivileges=yes", "--property=AllowedCPUs=" + cpus, "--collect", "--description=" + UNIT};
    if (!downlink.empty() && downlink != "off") line.insert(line.end(), given.begin(), given.end());
    line.insert(line.end(), {
        python, "-B", agent, "--serial-file", serial_file, "--state-dir", state_dir, "--report-dir", REPORT_DIR, "--adb", wrapper});
    if (!downlink.empty()) line.insert(line.end(), {"--downlink", downlink, "--desired-dir", DESIRED_DIR, "--docker", "docker"});
    const vhal::Answer a = run(line, SUDO_S);
    if (!a.exc.empty()) stop_unanswered(run, sudo, systemctl, a.exc);
    if (!done(a)) fail("systemd-run failed (" + ended(a) + "): no unit started");
    const std::int64_t until = clock::mono_ns() + SETTLE_NS;
    std::string now = unit_state(run, systemctl);
    while (now == "active" && clock::mono_ns() < until) {
        clock::sleep_ns(POLL_NS);
        now = unit_state(run, systemctl);
    }
    if (now != "active") fail("unit " + UNIT + " is " + now + " after its start: its journal says why");
    say(stdout, "unit " + UNIT + " is active");
    return 0;
}

int agent_stop(const Host& h) {
    const vhal::Runner run = runner(h);
    const std::string systemctl = tool(h, "systemctl");
    std::string state = unit_state(run, systemctl);
    if (state != "inactive") {
        const vhal::Answer a = run({tool(h, "sudo"), "-n", "systemctl", "stop", UNIT}, UNIT_STOP_S);
        if (!done(a)) fail("systemctl stop failed (" + ended(a) + ")");
        state = unit_state(run, systemctl);
    }
    say(state == "inactive" ? stdout : stderr, "unit " + UNIT + " is " + state);
    return state == "inactive" ? 0 : 1;
}

int agent_status(const Host& h) {
    const std::string state = unit_state(runner(h), tool(h, "systemctl"));
    const bool known = state.find(' ') == std::string::npos;
    if (known) std::printf("%s\n", state.c_str());
    else say(stderr, "unit " + UNIT + " is " + state);
    return known ? 0 : 1;
}

// --- the command line -----------------------------------------------------------------------------------------------------

int command(const std::vector<std::string>& args) {
    const std::string name = args.size() >= 2 ? args[0] + " " + args[1] : "";
    std::set<std::string> takes, needs;
    if (name == "server start") {
        needs = {"--serial-file"};
        takes = {"--serial-file", "--tree"};
    }
    if (name == "server status") takes = {"--tree"};
    if (name == "agent start") {
        needs = {"--serial-file", "--state-dir", "--cpus"};
        takes = {"--serial-file", "--state-dir", "--cpus", "--downlink", "--tree"};
    }
    std::map<std::string, std::string> opt;
    for (std::size_t k = 2; k < args.size(); k += 2) {
        if (takes.count(args[k]) == 0) throw Usage{"an argument this command does not take"};
        if (k + 1 == args.size()) throw Usage{args[k] + " needs a value"};
        if (!opt.emplace(args[k], args[k + 1]).second) throw Usage{args[k] + " is given twice"};
    }
    for (const auto& key : needs)
        if (opt.count(key) == 0) throw Usage{key + " is required"};
    if (opt.count("--tree") != 0 && opt["--tree"].empty()) throw Usage{"--tree is empty"};
    if (name == "agent start") {
        const std::string why = cpu_list_fault(opt["--cpus"]);
        if (!why.empty()) throw Usage{"--cpus " + why};
        if (opt.count("--downlink") != 0 && opt["--downlink"] != "off" && opt["--downlink"] != "dry" && opt["--downlink"] != "apply")
            throw Usage{"--downlink is off, dry or apply"};
        return agent_start(this_host(opt["--tree"]), opt["--serial-file"], opt["--state-dir"], opt["--downlink"], opt["--cpus"]);
    }
    if (name == "server start") return server_start(this_host(opt["--tree"]), opt["--serial-file"]);
    if (name == "server stop") return server_stop(this_host());
    if (name == "server status") return server_status(this_host(opt["--tree"]));
    if (name == "agent stop") return agent_stop(this_host());
    if (name == "agent status") return agent_status(this_host());
    throw Usage{"no such command"};
}

// main's body: the namespace's own names need no prefix here.
int run_main(const std::vector<std::string>& args) {
    clock::init();
    try {
        return command(args);
    } catch (const Usage& u) {
        std::fprintf(stderr, "%s%s: error: %s\n", USAGE, PROG.c_str(), u.text.c_str());
        return 2;
    } catch (const Stop& s) {
        say(stderr, (s.refused ? "refused: " : "") + s.text);
        return 1;
    }
}

}  // namespace
}  // namespace cockpitorin
}  // namespace sdv

int main(int argc, char** argv) {
    const std::vector<std::string> args(argv + 1, argv + argc);
    if (args.size() == 1 && args[0] == "--sources") {
        std::printf("%s\n", SDVCPP_SOURCES);
        return 0;
    }
    sdv::run::keep_child_ends();
    return sdv::cockpitorin::run_main(args);
}
