// bridge.hpp -- the C++ claim bridge's core (sdv/cpp/bridge).
//
// A port of sdv/bridge/vss_claim_bridge.py's core and of bridge_sources.py's broker adapter and write-back, as RM drives
// them (broker mode only, CPP.O5 (a)). The Python stays the reference: every name here is the Python's, every log record,
// reply record, summary and refusal text the Python's byte for byte, and tests/test_sdv_bridgecpp.py holds the two
// together (tier 1 vectors, tier 2 event scripts, tier 3 a fake databroker). The core takes every instant as an argument
// (ClaimCore, and Bridge's pass methods), so bridgecpp_drive can play one event script through it as the test's Python
// driver plays it through the Python Bridge; the claim thread's select loop, the threads and the signals are main.cpp's.
//
// Values travel as sdv::json::Value, which keeps an int apart from a float as Python does. Every text that shows a value
// with %r goes through pyrepr (Python's repr of None, bools, ints, floats, strs, lists and dicts).
//
// What this does NOT show: that the C++ and the Python agree beyond the tests' cases; anything about timing.
#ifndef SDV_BRIDGECPP_BRIDGE_HPP
#define SDV_BRIDGECPP_BRIDGE_HPP

#include <atomic>
#include <condition_variable>
#include <cstdint>
#include <cstdio>
#include <deque>
#include <functional>
#include <map>
#include <memory>
#include <mutex>
#include <optional>
#include <stdexcept>
#include <string>
#include <thread>
#include <tuple>
#include <utility>
#include <vector>

#include "sdvcpp/json.hpp"

namespace bridgecpp {

using sdv::json::Value;
using Obj = std::vector<std::pair<std::string, Value>>;

constexpr std::int64_t MS = 1000000;
constexpr std::int64_t TICK_NS = 100 * MS;
constexpr std::int64_t REPLY_TIMEOUT_NS = 500 * MS;
constexpr std::int64_t BACKOFF_FIRST_NS = TICK_NS;
constexpr std::int64_t BACKOFF_CAP_NS = 2000 * MS;
constexpr std::int64_t STAMP_PORT = 7161;
constexpr std::int64_t CONNECT_TIMEOUT_NS = REPLY_TIMEOUT_NS;
constexpr std::size_t WRITEBACK_QUEUE_MAX = 10;
constexpr std::int64_t DRAIN_NS = 2 * REPLY_TIMEOUT_NS;
constexpr std::int64_t END_POLL_NS = 50 * MS;
constexpr int N_SLOTS = 5;
constexpr int GEAR_SLOT = 4;
constexpr std::size_t FRAME_HEADER_BYTES = 16;
constexpr std::size_t FRAME_TOTAL_BYTES = 64;
constexpr std::uint32_t QUIET_NAN_BITS = 0x7FC00000u;
constexpr std::uint8_t RESERVED_FLAG = 0x20;
constexpr int P_FLAGS = 0, P_VERDICT = 6, P_REASON = 7, P_T_IN = 8, P_T_OUT = 16;
constexpr int STAMP_LO = 8, STAMP_HI = 24;
constexpr int RSN_OK = 0, RSN_VSS_CATALOG = 21, RSN_VSS_YAW = 26;
constexpr std::int64_t SUBSCRIBE_BUFFER = 1000;

extern const char* const DEFAULT_LOCK_PATH;              // /run/lock/sdv-scenario.lock
extern const char* const LOCK_MUST_EXIST_ENV;
extern const char* const MOUNTINFO_PATH;
extern const char* const WHEELBASE_PATH;
extern const char* const WHEELBASE_NOTE;
extern const char* const DEFAULT_BROKER;
extern const char* const REFUSE_MODE;                     // CPP.O5 (a): "%s" is the mode

// --- errors (the Python's exception classes, by name) ---------------------------------------------------------------------
struct PyError : std::runtime_error {
    std::string type;
    PyError(const std::string& t, const std::string& m) : std::runtime_error(m), type(t) {}
};
struct BridgeError : PyError { explicit BridgeError(const std::string& m, const std::string& t = "BridgeError") : PyError(t, m) {} };
struct BrokerError : BridgeError { explicit BrokerError(const std::string& m) : BridgeError(m, "BrokerError") {} };
struct FrameError : PyError { explicit FrameError(const std::string& m) : PyError("FrameError", m) {} };
struct ContractError : PyError { explicit ContractError(const std::string& m) : PyError("ContractError", m) {} };
struct OSErr : PyError {                                   // an OSError: its str() is "[Errno N] strerror[: 'filename']"
    int err;
    OSErr(int e, const std::string& filename = std::string());
};

// --- Python's text forms --------------------------------------------------------------------------------------------------
std::string pyrepr(const Value& v);                       // repr() of the value Python's json.loads would give
std::string pystr_repr(const std::string& s);              // repr() of a str
std::string pyfloat(double x);                             // repr() of a float
std::string dumps_sorted_compact(const Value& v);          // json.dumps(v, sort_keys=True, separators=(",", ":"))
std::string dumps_sorted_default(const Value& v);          // json.dumps(v, sort_keys=True)
std::string dumps_indent1(const Value& v);                 // json.dumps(v, indent=1, sort_keys=True)
const char* errno_name(int e);                             // errno.errorcode.get(e), or nullptr
std::string errno_text(int e);                             // errno.errorcode.get(e, str(e))
bool py_float(const std::string& text, double& out);       // float(text) (no underscores); false: ValueError

Value V(std::int64_t i);
Value V(const std::string& s);
Value V(const char* s);
Value Vb(bool b);
Value Vf(double f);
Value Vnull();
Value O(Obj members);
Value A(std::vector<Value> items);
inline bool is_int(const Value& v) { return v.is_int(); }
inline bool is_num(const Value& v) { return v.is_int() || v.is_float(); }
double num(const Value& v);

// --- the frame ------------------------------------------------------------------------------------------------------------
std::uint32_t f32_bits(double x);                          // FrameError when a finite x overflows binary32
double bits_f32(std::uint32_t b);
inline bool f32_finite_bits(std::uint32_t b) { return ((b >> 23) & 0xFF) != 0xFF; }
std::int64_t raw_of(int slot, const Value& value);         // vss_claim_bridge.raw_of
struct Frame { std::uint8_t b[64]; };
Frame pack_bits(std::uint64_t seq, std::uint64_t tstamp, std::int64_t profile, std::int64_t digest,
                const std::optional<std::uint32_t> bits[4], const std::optional<std::int64_t>& gear, std::int64_t age);
std::pair<std::int64_t, bool> age_field(std::int64_t now_ns, const std::vector<std::int64_t>& samples);
std::uint32_t fnv1_32(const std::string& data);
std::string hex(const std::uint8_t* p, std::size_t n);

// --- the contract ---------------------------------------------------------------------------------------------------------
struct Profile {
    std::int64_t id = 0, l_mm = 0;
    double v_max = 0, a_max = 0, delta_max = 0, v26_lo = 0, v26_hi = 0, ay26_max = 0, tol26 = 0, v_tol = 0;
    static Profile from_row(const Value& row);             // ValueError ("PyError" of type ValueError) on a bad row
};
struct Contract {
    std::string path;                                       // the vss_contract.py, resolved
    std::string sha256;                                     // of its bytes (source_sha256)
    std::string project_branch;
    std::vector<std::string> slot_paths, slot_datatypes;
    std::vector<std::int64_t> slot_uids;
    std::uint32_t catalog_digest = 0;
    std::int64_t age_max_ms = 0, spread_exceeded_ms = 0;
    std::map<std::int64_t, std::int64_t> attribution_spread_ms;
    double deg_per_rad = 0, rad_per_deg = 0, m_per_mm = 0;
    std::vector<Value> profiles;                            // the rows as the JSON has them
    std::vector<std::int64_t> compiled_ids;
    const Value* row(std::int64_t id) const;
};
std::string default_gen();                                  // SDV_GEN, else /app/sdv-out/gen
Contract load_contract(const std::string& gen_dir);         // ContractError
struct Tables {
    std::map<std::int64_t, Profile> profiles;
    double deg_per_rad = 0, rad_per_deg = 0, m_per_mm = 0;
    static Tables from_contract(const Contract& c);
};
double vss_tan(double x);
inline double dabs(double x) { return x < 0.0 ? -x : x; }
std::pair<double, double> kinematics(double av, double ad, std::int64_t l_mm, const Tables& t);
std::vector<std::string> writeback_leaves();
std::map<std::string, std::string> writeback_paths(const Contract& c);     // leaf -> path

// --- the run-level items --------------------------------------------------------------------------------------------------
struct Config {
    std::string host;
    std::int64_t port = 0;
    Value mode, profile_id, profile_source, source_vehicle, demo_odd_window, header_age_max_ms;
    bool has_demo = false, has_header_age = false;
    std::optional<std::string> lock_path;
    static Config from_header(const Value& header, const std::string& host, std::int64_t port,
                              const std::optional<std::string>& lock);
    bool is_stamp() const { return port == STAMP_PORT; }
};
struct Bound { std::optional<Tables> tables; std::vector<std::string> problems; };
Bound bind(const Config& cfg, const Contract& c);

struct ScriptStep {
    std::int64_t at_ns = 0;
    std::string call, mode;
    std::int64_t frames = 0;
    Value record() const;
};
std::vector<ScriptStep> parse_script(const Value& doc);    // BridgeError

// --- logs -----------------------------------------------------------------------------------------------------------------
class EventLog {
public:
    explicit EventLog(const std::string& path = std::string());
    ~EventLog();
    void open(const std::string& path);                     // append to the file from here on
    void set_writer(std::thread::id id, bool on);
    Value write(const std::string& event, Obj fields);
    void flush();
    void close();
    std::vector<Value> records() const;
    bool has_file() const { return f_ != nullptr; }
    int error() const { return err_; }                      // the errno of the first write that failed, or 0: nothing is written after it
private:
    mutable std::mutex lock_, flock_;
    std::vector<Value> records_, pending_;
    bool writer_set_ = false;
    std::thread::id writer_;
    std::FILE* f_ = nullptr;
    std::atomic<int> err_{0};
};

// --- packing and accounting -----------------------------------------------------------------------------------------------
struct Held { std::int64_t raw; std::int64_t t_ns; };
using Snapshot = std::vector<std::optional<Held>>;

struct Packed {
    std::int64_t seq = 0;
    Frame frame{};
    std::int64_t profile = 0;
    std::string inject;                                     // "" = none
    bool demo = false;
    std::int64_t age_ms = 0, age_slot = 0;
    std::optional<std::int64_t> spread_ns;
    std::optional<double> a_y_kin;
    std::int64_t src_now_ns = 0, tstamp_ns = 0;
    std::optional<std::int64_t> sent_mono;
};
using PackedP = std::shared_ptr<Packed>;

extern const char* const COUNTERS[];
extern const int N_COUNTERS;

class ClaimCore {
public:
    ClaimCore(const Config& cfg, const Contract& c, const Tables& t, EventLog& log);
    void set_injection(const std::string& mode, std::optional<std::int64_t> frames);
    PackedP tick(const Snapshot& snap, std::int64_t src_now, std::int64_t mono);
    void log_demo_window();
    PackedP take();
    void enqueue(PackedP p);
    void drop(const PackedP& p, const std::string& why);
    void lost(const PackedP& p, const std::string& why);
    std::pair<bool, Value> reply(const PackedP& p, const std::vector<std::uint8_t>& data);
    Value seq_partition() const;
    Value counters() const;
    Value by_reason() const;
    Value rejected_by_origin() const;
    Value demo_record(bool with_logged) const;
    std::int64_t& n(const std::string& k);
    std::int64_t get(const std::string& k) const;

    PackedP queued;
    std::vector<std::int64_t> replied_seqs, dropped_seqs, lost_seqs;
    std::optional<std::tuple<std::int64_t, std::int64_t, std::int64_t>> last;
    struct Demo { std::optional<std::int64_t> first_seq, last_seq; std::int64_t frames = 0; bool logged = false; } demo;

private:
    PackedP pack(const Snapshot& snap, std::int64_t src_now, std::int64_t mono);
    std::pair<std::optional<std::int64_t>, std::optional<double>> intake_counters(std::int64_t seq, const Snapshot& snap,
                                                                                  std::int64_t pid);
    std::string take_injection();
    std::pair<std::int64_t, bool> profile_at(std::int64_t mono);
    std::optional<std::string> reply_problem(const Packed& p, const std::vector<std::uint8_t>& data) const;

    const Config& cfg_;
    const Contract& c_;
    const Tables& t_;
    EventLog& log_;
    bool stamp_;
    std::map<std::string, std::int64_t> n_;
    std::map<std::int64_t, std::int64_t> by_reason_;
    std::map<std::string, std::int64_t> by_origin_;
    std::uint64_t next_seq_ = 1;
    std::optional<std::int64_t> first_mono_;
    bool r21_logged_ = false;
    std::optional<std::tuple<std::int64_t, std::int64_t, std::int64_t>> window_;
    std::mutex inject_lock_;
    std::string inject_;
    std::optional<std::int64_t> inject_left_;
};

// --- the scenario lock ----------------------------------------------------------------------------------------------------
class ScenarioLock {
public:
    ScenarioLock(const std::string& path, bool create) : path(path), create(create) {}
    ~ScenarioLock() { release(); }
    void probe();                                           // OSErr or BridgeError("LockFileError")
    bool acquire();
    void release();
    bool held() const { return fd_ >= 0; }
    std::string path;
    bool create;
private:
    int open_checked();
    int fd_ = -1;
};
struct LockEnv {
    std::string must_exist = "0";                            // the env value, "0" when unset
    std::optional<std::string> env_lock;                     // SDV_SCENARIO_LOCK
    std::string default_lock = DEFAULT_LOCK_PATH;
    std::string mountinfo = MOUNTINFO_PATH;
    static LockEnv from_environ();
};
std::unique_ptr<ScenarioLock> scenario_lock(const Config& cfg, const LockEnv& env);   // BridgeError
std::vector<std::string> mount_points(const std::string& path);                       // OSErr

// --- the intake and the write-back ----------------------------------------------------------------------------------------
struct Update { Value slot, value, t_ns; };

class Intake {
public:
    Intake(EventLog& log) : log_(log), held_(N_SLOTS) {}
    void offer(const std::vector<Update>& batch);
    Snapshot snapshot();
    bool paused = false;
    std::int64_t accepted = 0, discarded = 0, refused = 0;
    std::optional<std::int64_t> first_t_ns;
    std::mutex mu;
    std::condition_variable first_held;
    Value record();
private:
    EventLog& log_;
    Snapshot held_;
};

using Sink = std::function<void(const Obj& rec)>;           // throws on a failed write
class WriteBack {
public:
    WriteBack(Sink sink, std::size_t maxsize = WRITEBACK_QUEUE_MAX) : sink_(std::move(sink)), max_(maxsize) {}
    ~WriteBack();
    bool has_sink() const { return static_cast<bool>(sink_); }
    void start();
    void offer(Obj rec);
    bool stop(std::int64_t timeout_ns);                      // the newest queued record is still written, the older ones dropped
    void drain_inline();                                     // the drive's write-back: every queued record, here
    Value record();
    std::int64_t offered = 0, written = 0, dropped = 0, failed = 0;
private:
    void run();
    Sink sink_;
    std::size_t max_;
    std::deque<Obj> q_;
    std::mutex mu_;
    std::condition_variable cv_;
    bool stop_ = false, done_ = false;
    std::thread th_;
};

// --- the net the claim thread uses (a real socket in main.cpp, a scripted peer in drive.cpp) ------------------------------
class Sock {
public:
    virtual ~Sock() = default;
    virtual int connect_ex() = 0;                            // 0, or an errno (EINPROGRESS: pending)
    virtual int so_error() = 0;
    virtual long send(const std::uint8_t* p, std::size_t n, int& err) = 0;      // -1 with err on a failure
    virtual long recv(std::uint8_t* p, std::size_t n, bool peek, int& err) = 0; // -1 with err (EAGAIN: none yet)
    virtual void close() = 0;
    virtual int fd() const { return -1; }
};
using SockFactory = std::function<std::unique_ptr<Sock>()>;

// --- the bridge -----------------------------------------------------------------------------------------------------------
enum class State { Disconnected, Connecting, Connected };

class Bridge {
public:
    Bridge(const Config& cfg, const Contract& c, Sink sink, const std::string& run_dir, std::optional<std::vector<ScriptStep>> script,
           const LockEnv& lock_env, std::function<std::int64_t()> src_clock);       // BridgeError, OSErr
    ~Bridge();
    Value run_items() const;
    void inject(const std::string& mode, std::optional<std::int64_t> frames);
    void pause_tick();
    void resume_tick();
    void pause_intake();
    void resume_intake();
    Value summary();

    // the claim thread's pass, every instant passed in (vss_claim_bridge.Bridge's methods of the same names)
    void check_timeouts(std::int64_t now);
    void do_tick(std::int64_t now);
    void try_send(std::int64_t now);
    void connect_done(std::int64_t now);
    void readable();
    void close_conn(const std::string& why);
    void finish(bool fatal);                                 // _claim_main's finally, but on_end

    Config cfg;
    const Contract& contract;
    Tables tables;
    EventLog log, replies;
    std::unique_ptr<ClaimCore> core;
    Intake intake;
    WriteBack writeback;
    std::unique_ptr<ScenarioLock> lock;
    std::optional<std::vector<ScriptStep>> script;
    Value script_state;                                      // null without a script
    std::optional<std::string> fatal;
    std::string run_dir;
    State state = State::Disconnected;
    std::unique_ptr<Sock> sock;
    PackedP out;
    std::vector<std::uint8_t> rbuf;
    std::int64_t reply_due = 0, connect_due = 0, next_connect = 0;
    std::optional<std::int64_t> connect_started;
    bool draining = false;
    std::atomic<bool> tick_paused{false};
    std::int64_t backoff_next = BACKOFF_FIRST_NS;
    std::function<std::int64_t()> src_clock;
    std::function<void(const std::string&)> stderr_line;     // "vss_claim_bridge: ..." lines
    SockFactory net;                                         // a new socket toward addr (main.cpp's, or the drive's peer)
    unsigned char addr[16] = {0};                            // the resolved sockaddr_in

private:
    void refuse_on_stamp(const std::string& what);
    void connect(std::int64_t now);
    void connected(std::unique_ptr<Sock> s, std::int64_t now);
    void abandon_connect(std::int64_t now, int err);
    void connect_failed(std::int64_t now, int err);
    std::int64_t backoff(std::int64_t now);
    bool peer_closed();
    void do_writeback();
};

// --- the broker adapter ---------------------------------------------------------------------------------------------------
struct Note { std::vector<std::pair<std::string, std::pair<Value, std::optional<std::int64_t>>>> entries; };   // path order
class BrokerClient {
public:
    virtual ~BrokerClient() = default;
    virtual std::map<std::string, std::string> value_types(const std::vector<std::string>& paths) = 0;  // BrokerError
    virtual std::pair<bool, Value> get_value(const std::string& path) = 0;                              // BrokerError
    virtual void publish(const std::vector<std::tuple<std::string, Value, std::string>>& items) = 0;    // throws
};
struct BrokerCounts { std::int64_t notifications = 0, values = 0, valueless = 0, untimed = 0, unknown_paths = 0; };
std::vector<Update> broker_batch(const Contract& c, const Note& note, BrokerCounts& n,
                                 const std::function<void(const std::string&, Obj)>& log);
Value start_checks(BrokerClient& client, const Contract& c, std::int64_t l_mm);     // BridgeError
Value source_stats(const BrokerCounts& n);
// The BrokerClient over gRPC C++ and the kuksa.val.v2 stubs (broker.cpp): ListMetadata for the datatypes (the Python asks
// kuksa.val.v1 Get for them through kuksa-client; this tree has only the v2 protos), GetValue, one Subscribe with the
// buffer size and no deadline that cancel() ends, and one PublishValue per leaf as kuksa-client's set(try_v2=True) sends
// them. An RPC error is shown by its code's name only: gRPC's own texts can carry an address.
class KuksaBroker : public BrokerClient {
public:
    explicit KuksaBroker(const std::string& target);                               // BridgeError
    ~KuksaBroker() override;
    std::map<std::string, std::string> value_types(const std::vector<std::string>& paths) override;
    std::pair<bool, Value> get_value(const std::string& path) override;
    void publish(const std::vector<std::tuple<std::string, Value, std::string>>& items) override;
    void subscribe(const std::vector<std::string>& paths, std::int64_t buffer_size, const std::function<void(const Note&)>& on_note);
    void cancel();
private:
    struct Impl;
    std::unique_ptr<Impl> impl_;
};

class MonitorWriteBack {
public:
    MonitorWriteBack(BrokerClient& client, const Contract& c);                      // BridgeError
    void operator()(const Obj& rec);                                                // PyError("KeyError") on an unknown leaf
private:
    BrokerClient& client_;
    std::map<std::string, std::string> paths_, types_;
};

}  // namespace bridgecpp

#endif
