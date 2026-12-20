// drive.cpp -- bridgecpp_drive, the C++ claim bridge's tier 2 event scripts (sdv/cpp/bridge; the cpp-rewrite plan's CPP-B).
//
//     bridgecpp_drive SCRIPT.json RUN_DIR
//
// Plays one event script through the C++ Bridge exactly as tests/test_sdv_bridgecpp.py's drive_py plays it through the
// Python Bridge: per event its instant, the source's clock, and one of updates, pass (what the claim thread's wait saw:
// the scripted monitor's connect result or reply, then the timeouts, the tick when due, a send), stop (the drain), the
// control calls, a lock held or freed elsewhere, the lock path replaced by a directory, and the write-back drained. The
// monitor is scripted (Peer: per connect attempt an outcome, per send a failure or not, per frame an answer, accept-close
// the reply with the connection closed behind it). It writes
// RUN_DIR/bridge.jsonl, replies.jsonl, summary.json and writeback.jsonl (each write-back call's items), which the test
// compares with the Python driver's byte for byte (t_mono masked). `--sources` prints the compiled-in sources digest.
// Exit 0 when the script was played (a fatal inside it is part of the record), 2 on a script it cannot read.
#include <cerrno>
#include <cstdio>
#include <fcntl.h>
#include <fstream>
#include <sstream>
#include <sys/file.h>
#include <sys/stat.h>
#include <unistd.h>

#include "bridge.hpp"

using namespace bridgecpp;

namespace {

struct Peer {
    std::deque<Value> connects, sends, answers;
    std::vector<std::uint8_t> buf;
    bool closed = false;
    std::string pending;
    static std::deque<Value> list(const Value& spec, const char* k) {
        const Value* v = spec.get(k);
        return v ? std::deque<Value>(v->a.begin(), v->a.end()) : std::deque<Value>();
    }
    std::string ready(State s) const {
        if (s == State::Connecting) return (pending == "pending:ok" || pending == "pending:refused") ? "connect" : "";
        if (s == State::Connected && (!buf.empty() || closed)) return "read";
        return "";
    }
};

Value pop(std::deque<Value>& q, const char* dflt) {
    if (q.empty()) return V(dflt);
    Value v = q.front();
    q.pop_front();
    return v;
}

class DriveSock : public Sock {
public:
    explicit DriveSock(Peer& p) : p_(p) {}
    int connect_ex() override {
        std::string o = pop(p_.connects, "ok").s;
        p_.buf.clear();
        p_.closed = false;
        p_.pending.clear();
        if (o == "ok") return 0;
        if (o == "refused") return ECONNREFUSED;
        p_.pending = o;
        return EINPROGRESS;
    }
    int so_error() override {
        std::string o = p_.pending;
        p_.pending.clear();
        return o == "pending:ok" ? 0 : ECONNREFUSED;
    }
    long send(const std::uint8_t* data, std::size_t n, int& err) override {
        std::string how = pop(p_.sends, "ok").s;
        if (how == "epipe") { err = EPIPE; return -1; }
        if (how == "short") return 10;
        Value a = pop(p_.answers, "accept");
        if (a.is_string() && a.s == "silent") return static_cast<long>(n);
        if (a.is_string() && a.s == "close") { p_.closed = true; return static_cast<long>(n); }
        std::vector<std::uint8_t> b(data, data + n);
        if (a.is_array() && a.a[0].s == "reject") { b[FRAME_HEADER_BYTES + P_VERDICT] = 1; b[FRAME_HEADER_BYTES + P_REASON] = static_cast<std::uint8_t>(a.a[1].i); }
        if (a.is_array() && a.a[0].s == "patch") b[static_cast<std::size_t>(a.a[1].i)] = static_cast<std::uint8_t>(a.a[2].i);
        int times = (a.is_string() && a.s == "twice") ? 2 : 1;
        for (int i = 0; i < times; ++i) p_.buf.insert(p_.buf.end(), b.begin(), b.end());
        if (a.is_string() && a.s == "accept-close") p_.closed = true;
        return static_cast<long>(n);
    }
    long recv(std::uint8_t* out, std::size_t n, bool peek, int& err) override {
        if (!p_.buf.empty()) {
            std::size_t k = peek ? 1 : std::min(n, p_.buf.size());
            std::copy(p_.buf.begin(), p_.buf.begin() + static_cast<long>(k), out);
            if (!peek) p_.buf.erase(p_.buf.begin(), p_.buf.begin() + static_cast<long>(k));
            return static_cast<long>(k);
        }
        if (p_.closed) return 0;
        err = EAGAIN;
        return -1;
    }
    void close() override {}
private:
    Peer& p_;
};

class DriveClient : public BrokerClient {
public:
    explicit DriveClient(const Value& types) : types_(types) {}
    std::map<std::string, std::string> value_types(const std::vector<std::string>& paths) override {
        std::map<std::string, std::string> out;
        for (const auto& p : paths) if (const Value* t = types_.get(p)) out[p] = t->s;
        return out;
    }
    std::pair<bool, Value> get_value(const std::string&) override { return {false, Vnull()}; }
    void publish(const std::vector<std::tuple<std::string, Value, std::string>>& items) override {
        std::vector<Value> one;
        for (const auto& i : items) one.push_back(A({V(std::get<0>(i)), std::get<1>(i), V(std::get<2>(i))}));
        published.push_back(A(one));
    }
    std::vector<Value> published;
private:
    Value types_;
};

bool write_text(const std::string& path, const std::string& text) {
    std::ofstream f(path, std::ios::binary | std::ios::trunc);
    f << text;
    return static_cast<bool>(f);
}

}  // namespace

int main(int argc, char** argv) {
    if (argc == 2 && std::string(argv[1]) == "--sources") {
        std::printf("%s\n", SDVCPP_SOURCES);
        return 0;
    }
    if (argc != 3) {
        std::fprintf(stderr, "usage: bridgecpp_drive SCRIPT.json RUN_DIR\n");
        return 2;
    }
    std::ifstream in(argv[1], std::ios::binary);
    std::stringstream ss;
    ss << in.rdbuf();
    Value sc;
    std::string err;
    sdv::json::Limits lim;
    lim.max_bytes = 64 << 20;
    if (!in || !sdv::json::parse(ss.str(), sc, err, lim)) {
        std::fprintf(stderr, "bridgecpp_drive: %s: %s\n", argv[1], err.c_str());
        return 2;
    }
    const std::string run = argv[2];
    const std::string lock_path = sc.get("lock")->s;
    try {
        Contract contract = load_contract(sc.get("gen")->s);
        std::int64_t src = 0;
        Config cfg = Config::from_header(*sc.get("header"), "127.0.0.1", sc.get("port")->i, lock_path);
        const Value* wbflag = sc.get("writeback");
        std::unique_ptr<DriveClient> client;
        std::unique_ptr<MonitorWriteBack> mwb;
        Sink sink;
        if (wbflag && wbflag->is_bool() && wbflag->b) {
            client = std::make_unique<DriveClient>(*sc.get("types"));
            mwb = std::make_unique<MonitorWriteBack>(*client, contract);
            MonitorWriteBack* m = mwb.get();
            sink = [m](const Obj& rec) { (*m)(rec); };
        }
        Peer peer;
        const Value* spec = sc.get("peer");
        Value empty = O({});
        peer.connects = Peer::list(spec ? *spec : empty, "connects");
        peer.sends = Peer::list(spec ? *spec : empty, "sends");
        peer.answers = Peer::list(spec ? *spec : empty, "answers");
        Bridge b(cfg, contract, sink, run, std::nullopt, LockEnv::from_environ(), [&src] { return src; });
        b.net = [&peer] { return std::unique_ptr<Sock>(new DriveSock(peer)); };
        b.log.write("start", b.run_items().o);
        std::optional<std::int64_t> nt, end;
        bool done = false;
        int holder = -1;
        for (const auto& ev : sc.get("events")->a) {
            if (done) break;
            std::int64_t now = ev.get("at")->i;
            std::string op = ev.get("op")->s;
            if (const Value* s = ev.get("src")) src = s->i;
            try {
                if (op == "updates") {
                    std::vector<Update> batch;
                    for (const auto& it : ev.get("items")->a) batch.push_back(Update{it.a[0], it.a[1], it.a[2]});
                    b.intake.offer(batch);
                } else if (op == "pass" || op == "stop") {
                    if (op == "pass") {
                        std::string r = (b.sock || b.state != State::Disconnected) ? peer.ready(b.state) : "";
                        if (r == "connect") b.connect_done(now);
                        else if (r == "read") b.readable();
                    } else {
                        b.draining = true;
                        end = now + DRAIN_NS;
                    }
                    if (!end) {
                        if (!nt) nt = now;
                        b.check_timeouts(now);
                        if (now >= *nt) {
                            b.do_tick(now);
                            *nt += TICK_NS;
                            if (*nt <= now) { b.core->n("tick_overruns") += 1; nt = now + TICK_NS; }
                        }
                        b.try_send(now);
                    } else {
                        b.check_timeouts(now);
                        if (now < *end) b.try_send(now);
                        if (!b.out) done = true;
                    }
                } else if (op == "inject") {
                    b.inject(ev.get("mode")->s, ev.get("frames")->i);
                } else if (op == "pause_tick") b.pause_tick();
                else if (op == "resume_tick") b.resume_tick();
                else if (op == "pause_intake") b.pause_intake();
                else if (op == "resume_intake") b.resume_intake();
                else if (op == "hold_lock") {
                    holder = ::open(lock_path.c_str(), O_RDWR | O_CLOEXEC);
                    ::flock(holder, LOCK_EX | LOCK_NB);
                } else if (op == "free_lock") {
                    ::close(holder);
                    holder = -1;
                } else if (op == "lock_dir") {
                    ::unlink(lock_path.c_str());
                    ::mkdir(lock_path.c_str(), 0777);
                } else if (op == "writeback") {
                    b.writeback.drain_inline();
                }
            } catch (const PyError& e) {
                bool control = op == "inject" || op == "pause_tick" || op == "pause_intake";
                bool bridge_err = dynamic_cast<const BridgeError*>(&e) != nullptr;
                if (control && bridge_err) continue;
                b.fatal = e.type + ": " + e.what();
                b.log.write("fatal", {{"error", V(*b.fatal)}});
                done = true;
            }
        }
        b.finish(b.fatal.has_value());
        if (b.writeback.has_sink()) b.writeback.drain_inline();
        Value s = b.summary();
        s.set("threads", O({{"claim_alive", Vb(false)}, {"intake_alive", Vb(false)}, {"writeback_stopped", Vb(true)}, {"script_alive", Vb(false)}}));
        b.log.write("stop", {{"identity_holds", *s.get("identity")->get("holds")}, {"ticks_identity_holds", *s.get("ticks_identity")->get("holds")},
                             {"fatal", b.fatal ? V(*b.fatal) : Vnull()}});
        write_text(run + "/summary.json", dumps_indent1(s) + "\n");
        b.log.close();
        b.replies.close();
        std::string wb;
        if (client) for (const auto& items : client->published) wb += sdv::json::dump(items) + "\n";
        write_text(run + "/writeback.jsonl", wb);
        if (holder >= 0) ::close(holder);
    } catch (const PyError& e) {
        std::fprintf(stderr, "bridgecpp_drive: %s: %s\n", e.type.c_str(), e.what());
        return 2;
    }
    return 0;
}
