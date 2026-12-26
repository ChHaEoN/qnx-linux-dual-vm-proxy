// vectors.cpp -- bridgecpp_vectors, the C++ claim bridge's tier 1 vectors (sdv/cpp/bridge).
//
// One JSON case per line on stdin, one JSON answer per line on stdout, in order: tests/test_sdv_bridgecpp.py computes the
// same cases on the Python reference and compares. A case is {"op": ..., ...}; the ops are repr, pack, age, raw_of, tan,
// kin, core (ClaimCore driven step by step), bind, from_header, script, broker_batches, start_checks, writeback,
// writeback_stop and scenario_lock. `--sources` prints the compiled-in sources digest. Exit 0 when every line was answered, 2 on a line
// that is not a case (its reason on stderr). It opens no socket and reads no clock but EventLog's t_mono, which the test
// drops, and writeback_stop's waits.
#include <chrono>
#include <condition_variable>
#include <cstdio>
#include <iostream>
#include <map>
#include <mutex>
#include <string>
#include <thread>

#include "bridge.hpp"

using namespace bridgecpp;

namespace {

std::map<std::string, Contract> contracts;

const Contract& contract_of(const Value& c) {
    const std::string gen = c.get("gen")->s;
    auto it = contracts.find(gen);
    if (it == contracts.end()) it = contracts.emplace(gen, load_contract(gen)).first;
    return it->second;
}

Value err_of(const PyError& e) { return O({{"error", V(e.what())}}); }

// n records offered while the sink holds the first one; then a stop. With `held` the sink holds it until the stop has given
// up, else it lets go 200 ms after the stop has begun.
Value op_writeback_stop(const Value& c) {
    std::mutex mu;
    std::condition_variable cv;
    bool entered = false, open = false;
    std::vector<Value> got;
    WriteBack wb([&](const Obj& rec) {
        std::unique_lock<std::mutex> g(mu);
        entered = true;
        cv.notify_all();
        cv.wait(g, [&] { return open; });
        got.push_back(rec[0].second);
    }, static_cast<std::size_t>(c.get("max")->i));
    auto let_go = [&] { std::lock_guard<std::mutex> g(mu); open = true; cv.notify_all(); };
    wb.start();
    wb.offer({{"n", V(std::int64_t{1})}});
    { std::unique_lock<std::mutex> g(mu); cv.wait(g, [&] { return entered; }); }
    for (std::int64_t i = 2; i <= c.get("n")->i; ++i) wb.offer({{"n", V(i)}});
    const bool held = c.get("held")->b;
    std::thread later;
    if (!held) later = std::thread([&] { std::this_thread::sleep_for(std::chrono::milliseconds(200)); let_go(); });
    const bool ok = wb.stop(held ? 100000000 : 5000000000);
    Value counts = wb.record();
    let_go();
    if (later.joinable()) later.join();
    wb.stop(5000000000);
    std::lock_guard<std::mutex> g(mu);
    return O({{"ok", Vb(ok)}, {"counts", counts}, {"written", A(got)}});
}

Value op_pack(const Value& c) {
    std::optional<std::uint32_t> bits[4];
    for (int i = 0; i < 4; ++i) {
        const Value& b = c.get("bits")->a[static_cast<std::size_t>(i)];
        if (!b.is_null()) bits[i] = static_cast<std::uint32_t>(b.i);
    }
    std::optional<std::int64_t> gear;
    if (!c.get("gear")->is_null()) gear = c.get("gear")->i;
    try {
        Frame f = pack_bits(static_cast<std::uint64_t>(c.get("seq")->i), static_cast<std::uint64_t>(c.get("tstamp")->i), c.get("profile")->i,
                            c.get("digest")->i, bits, gear, c.get("age")->i);
        return O({{"hex", V(hex(f.b, 64))}});
    } catch (const PyError& e) {
        return err_of(e);
    }
}

Value op_core(const Value& c) {
    const Contract& con = contract_of(c);
    const Value* host = c.get("host");
    Config cfg = Config::from_header(*c.get("header"), host ? host->s : "127.0.0.1", c.get("port")->i, std::nullopt);
    Bound b = bind(cfg, con);
    if (!b.problems.empty()) return O({{"bind", A({})}});
    EventLog log;
    ClaimCore core(cfg, con, *b.tables, log);
    std::vector<Value> out;
    PackedP sent;
    for (const auto& st : c.get("steps")->a) {
        const std::string k = st.get("do")->s;
        try {
            if (k == "tick") {
                Snapshot snap;
                for (const auto& s : st.get("snap")->a)
                    snap.push_back(s.is_null() ? std::optional<Held>() : Held{s.a[0].i, s.a[1].i});
                PackedP p = core.tick(snap, st.get("src")->i, st.get("mono")->i);
                if (!p) { out.push_back(Vnull()); continue; }
                out.push_back(O({{"seq", V(p->seq)}, {"hex", V(hex(p->frame.b, 64))}, {"profile", V(p->profile)},
                                 {"inject", p->inject.empty() ? Vnull() : V(p->inject)}, {"demo", Vb(p->demo)}, {"age_ms", V(p->age_ms)},
                                 {"age_slot", V(p->age_slot)}, {"spread_ns", p->spread_ns ? V(*p->spread_ns) : Vnull()},
                                 {"a_y_kin", p->a_y_kin ? V(pyfloat(*p->a_y_kin)) : Vnull()}}));
            } else if (k == "send") {
                sent = core.take();
                if (sent) sent->sent_mono = st.get("mono")->i;
                out.push_back(sent ? V(sent->seq) : Vnull());
            } else if (k == "reply") {
                std::vector<std::uint8_t> data(sent->frame.b, sent->frame.b + 64);
                if (const Value* patch = st.get("patch"))
                    for (const auto& kv : patch->o) data[static_cast<std::size_t>(std::stoi(kv.first))] = static_cast<std::uint8_t>(kv.second.i);
                data[FRAME_HEADER_BYTES + P_VERDICT] = static_cast<std::uint8_t>(st.get("verdict")->i);
                data[FRAME_HEADER_BYTES + P_REASON] = static_cast<std::uint8_t>(st.get("reason")->i);
                if (const Value* len = st.get("len")) data.resize(static_cast<std::size_t>(len->i));
                auto r = core.reply(sent, data);
                out.push_back(A({Vb(r.first), r.second}));
                sent.reset();
            } else if (k == "lost") {
                core.lost(sent, st.get("why")->s);
                sent.reset();
                out.push_back(Vnull());
            } else if (k == "drop") {
                PackedP q = core.take();
                if (q) core.drop(q, st.get("why")->s);
                out.push_back(Vnull());
            } else if (k == "inject") {
                core.set_injection(st.get("mode")->s, st.get("frames")->i);
                out.push_back(Vnull());
            }
        } catch (const BridgeError& e) {
            out.push_back(err_of(e));
        }
    }
    core.log_demo_window();
    auto seqs = [](const std::vector<std::int64_t>& v) {
        std::vector<Value> a;
        for (auto x : v) a.push_back(V(x));
        return A(a);
    };
    std::vector<Value> log_out;
    for (auto r : log.records()) {
        Obj o;
        for (auto& m : r.o) if (m.first != "t_mono") o.push_back(m);
        log_out.push_back(O(o));
    }
    return O({{"steps", A(out)}, {"counters", core.counters()}, {"by_reason", core.by_reason()},
              {"rejected_by_origin", core.rejected_by_origin()}, {"partition", core.seq_partition()},
              {"seqs", A({seqs(core.replied_seqs), seqs(core.dropped_seqs), seqs(core.lost_seqs)})}, {"demo", core.demo_record(true)},
              {"log", A(log_out)}});
}

class FakeClient : public BrokerClient {
public:
    FakeClient(const Value& types, std::pair<bool, Value> served) : types_(types), served_(std::move(served)) {}
    std::map<std::string, std::string> value_types(const std::vector<std::string>& paths) override {
        std::map<std::string, std::string> out;
        for (const auto& p : paths) if (const Value* t = types_.get(p)) out[p] = t->s;
        return out;
    }
    std::pair<bool, Value> get_value(const std::string&) override { return served_; }
    void publish(const std::vector<std::tuple<std::string, Value, std::string>>& items) override {
        std::vector<Value> one;
        for (const auto& i : items) one.push_back(A({V(std::get<0>(i)), std::get<1>(i), V(std::get<2>(i))}));
        published.push_back(A(one));
    }
    std::vector<Value> published;
private:
    Value types_;
    std::pair<bool, Value> served_;
};

Value op(const Value& c) {
    const std::string k = c.get("op")->s;
    if (k == "repr") return O({{"repr", V(pyrepr(*c.get("value")))}});
    if (k == "pack") return op_pack(c);
    if (k == "age") {
        std::vector<std::int64_t> s;
        for (const auto& x : c.get("samples")->a) s.push_back(x.i);
        auto a = age_field(c.get("now")->i, s);
        return O({{"age", V(a.first)}, {"negative", Vb(a.second)}});
    }
    if (k == "raw_of") {
        try {
            return O({{"raw", V(raw_of(static_cast<int>(c.get("slot")->i), *c.get("value")))}});
        } catch (const PyError& e) {
            return err_of(e);
        }
    }
    if (k == "tan") return O({{"repr", V(pyfloat(vss_tan(num(*c.get("x")))))}});
    if (k == "kin") {
        Tables t = Tables::from_contract(contract_of(c));
        auto r = kinematics(num(*c.get("av")), num(*c.get("ad")), c.get("l_mm")->i, t);
        return O({{"kin", V(pyfloat(r.first))}, {"ay", V(pyfloat(r.second))}});
    }
    if (k == "core") return op_core(c);
    if (k == "bind") {
        Config cfg = Config::from_header(*c.get("header"), "127.0.0.1", c.get("port")->i, std::nullopt);
        std::vector<Value> p;
        for (const auto& s : bind(cfg, contract_of(c)).problems) p.push_back(V(s));
        return O({{"problems", A(p)}});
    }
    if (k == "from_header") {
        try {
            Config::from_header(*c.get("header"), "127.0.0.1", 7160, std::nullopt);
            return O({});
        } catch (const BridgeError& e) {
            return err_of(e);
        }
    }
    if (k == "script") {
        try {
            std::vector<Value> steps;
            for (const auto& s : parse_script(*c.get("doc"))) steps.push_back(s.record());
            return O({{"steps", A(steps)}});
        } catch (const BridgeError& e) {
            return err_of(e);
        }
    }
    if (k == "broker_batches") {
        const Contract& con = contract_of(c);
        BrokerCounts n;
        std::vector<Value> logs, batches;
        auto log = [&](const std::string& event, Obj f) { f.push_back({"event", V(event)}); logs.push_back(O(f)); };
        for (const auto& note : c.get("notes")->a) {
            Note nt;
            for (const auto& kv : note.o) {
                std::optional<std::int64_t> t;
                if (!kv.second.a[1].is_null()) t = kv.second.a[1].i;
                nt.entries.push_back({kv.first, {kv.second.a[0], t}});
            }
            auto b = broker_batch(con, nt, n, log);
            if (b.empty()) continue;
            std::vector<Value> one;
            for (const auto& u : b) one.push_back(A({u.slot, u.value, u.t_ns}));
            batches.push_back(A(one));
        }
        return O({{"batches", A(batches)}, {"n", O({{"notifications", V(n.notifications)}, {"values", V(n.values)}, {"valueless", V(n.valueless)},
                                                    {"untimed", V(n.untimed)}, {"unknown_paths", V(n.unknown_paths)}})},
                  {"log", A(logs)}});
    }
    if (k == "start_checks") {
        const Value& s = *c.get("served");
        FakeClient fc(*c.get("types"), {s.a[0].b, s.a[1]});
        try {
            return O({{"record", start_checks(fc, contract_of(c), c.get("l_mm")->i)}});
        } catch (const PyError& e) {
            return O({{"error", V(e.what())}, {"type", V(e.type)}});
        }
    }
    if (k == "writeback") {
        FakeClient fc(*c.get("types"), {false, Vnull()});
        try {
            MonitorWriteBack wb(fc, contract_of(c));
            std::vector<Value> outcomes;
            for (const auto& r : c.get("records")->a) {
                try {
                    wb(r.o);
                    outcomes.push_back(V("written"));
                } catch (const PyError&) {
                    outcomes.push_back(V("failed"));
                }
            }
            return O({{"publishes", A(fc.published)}, {"outcomes", A(outcomes)}});
        } catch (const PyError& e) {
            return O({{"error", V(e.what())}, {"type", V(e.type)}});
        }
    }
    if (k == "writeback_stop") return op_writeback_stop(c);
    if (k == "scenario_lock") {
        LockEnv env;
        env.must_exist = c.get("must_exist")->s;
        if (!c.get("env_lock")->is_null()) env.env_lock = c.get("env_lock")->s;
        env.default_lock = c.get("default_lock")->s;
        env.mountinfo = c.get("mountinfo")->s;
        Config cfg;
        cfg.port = 7160;
        if (!c.get("lock")->is_null()) cfg.lock_path = c.get("lock")->s;
        try {
            auto lock = scenario_lock(cfg, env);
            return O({{"path", V(lock->path)}, {"create", Vb(lock->create)}});
        } catch (const BridgeError& e) {
            return err_of(e);
        }
    }
    throw std::runtime_error("no op " + k);
}

}  // namespace

int main(int argc, char** argv) {
    if (argc == 2 && std::string(argv[1]) == "--sources") {
        std::printf("%s\n", SDVCPP_SOURCES);
        return 0;
    }
    std::string line;
    while (std::getline(std::cin, line)) {
        Value c;
        std::string err;
        if (!sdv::json::parse(line, c, err)) {
            std::fprintf(stderr, "bridgecpp_vectors: not a case: %s\n", err.c_str());
            return 2;
        }
        try {
            std::string outl = sdv::json::dump(op(c)) + "\n";
            std::fwrite(outl.data(), 1, outl.size(), stdout);
        } catch (const std::exception& e) {
            std::fprintf(stderr, "bridgecpp_vectors: %s\n", e.what());
            return 2;
        }
    }
    return 0;
}
