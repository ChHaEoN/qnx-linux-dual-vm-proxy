// main.cpp -- cl-feed: the instrument cluster's feeder on the Orin, from the databroker to S-CORE (sdv/cpp/clfeed; the
// project's local design notes, not in this tree).
//
//     cl-feed --config FILE --instance SPEC [--databroker 127.0.0.1:PORT]
//     cl-feed --sources
//
// The broker mode of sdv/cluster/feed.py with the feed v2, and only that: each 100 ms one GetValues of the eleven paths
// (feed.hpp), then one datagram published through libcl_score.so (sdv/score). cl-gw out sends it on. It opens no UDP
// socket, sends no feed v1 and plays no file. feed.py's docstring has the rules, kept here: the read rule (a tick whose
// read fails sends nothing and leaves seq alone), the reconnect rule (a failed read gives its channel up, and the next
// tick opens a new one with a subchannel pool of its own), the age bounds, and the grid (a late tick skips to the next
// point, and the points skipped are `late`). The stamp of a sample is the datagram's own mono_ns.
//
// THE LIBRARY is libcl_score.so in this program's own directory, and no option names another. Every call to it is made
// from the main thread. S-CORE ends the process (SIGABRT) on a configuration it can open and not use.
//
// SIGNALS. SIGTERM and SIGINT stay blocked from before the first thread to the end, so every thread of gRPC and S-CORE
// inherits that; the loop asks at each tick whether one is pending. A stop thus waits for a running read's deadline and
// the rest of its tick at most.
//
// Exit status: 0 on SIGTERM or SIGINT, after one line of counts; 1 when the library, the configuration or the offer
// fails; 2 for a refused argument. Everything is printed on stderr as "cl-feed: ...", and no line of it holds an
// argument's value. S-CORE's own log lines go to stdout and stderr.
#include <arpa/inet.h>
#include <chrono>
#include <csignal>
#include <cstdio>
#include <cstring>
#include <dlfcn.h>
#include <memory>
#include <set>
#include <string>

#include <grpcpp/grpcpp.h>

#include "feed.hpp"
#include "kuksa/val/v2/types.pb.h"
#include "kuksa/val/v2/val.grpc.pb.h"
#include "score_api.hpp"
#include "sdvcpp/clock.hpp"
#include "sdvcpp/kuksa.hpp"

namespace sdv {
namespace clfeed {
namespace {

namespace pb = ::kuksa::val::v2;

constexpr std::int64_t TICK_NS = 100 * 1000000LL;        // design value: one datagram per tick
constexpr int READ_DEADLINE_MS = 50;                     // design value: the read's deadline, shorter than the tick

void say(const std::string& line) { std::fprintf(stderr, "cl-feed: %s\n", line.c_str()); }

int refuse(const std::string& line) {
    say(line);
    return 2;
}

int cannot(const std::string& line) {
    say(line);
    return 1;
}

// --- the arguments -------------------------------------------------------------------------------------------------------

struct Options {
    std::string config, instance, databroker = "127.0.0.1:55555";
};

// HOST:PORT with a loopback IPv4 literal.
bool loopback_target(const std::string& target) {
    struct in_addr addr {};
    return kuksa::target_ok(target) && inet_pton(AF_INET, target.substr(0, target.rfind(':')).c_str(), &addr) == 1 &&
           (ntohl(addr.s_addr) >> 24) == 127U;
}

// 0 and *o filled, or 2 with the refusal printed.
int parse(int argc, char** argv, Options* o) {
    const struct {
        const char* name;
        std::string* value;
    } options[] = {{"--config", &o->config}, {"--instance", &o->instance}, {"--databroker", &o->databroker}};
    std::set<std::string> given;
    for (int k = 1; k < argc; k += 2) {
        std::string* value = nullptr;
        for (const auto& option : options)
            if (std::strcmp(argv[k], option.name) == 0) value = option.value;
        if (value == nullptr) return refuse("usage: cl-feed --config FILE --instance SPEC [--databroker 127.0.0.1:PORT]");
        if (k + 1 == argc) return refuse(std::string(argv[k]) + " needs a value");
        if (!given.insert(argv[k]).second) return refuse(std::string(argv[k]) + " is given twice");
        *value = argv[k + 1];
    }
    if (o->config.empty() || o->instance.empty()) return refuse("--config and --instance are required");
    if (!loopback_target(o->databroker)) return refuse("--databroker is not a loopback IPv4 literal and a port");
    return 0;
}

// --- the library ---------------------------------------------------------------------------------------------------------

struct Score {
    cl_score_init_fn init = nullptr;
    cl_score_tx_open_fn tx_open = nullptr;
    cl_score_send_fn send = nullptr;
    cl_score_tx_close_fn tx_close = nullptr;
};

template <typename F>
bool look_up(void* library, const char* name, F* out) {
    *out = reinterpret_cast<F>(dlsym(library, name));
    return *out != nullptr;
}

// Never closed: S-CORE's threads run until the process ends.
bool load(Score* s) {
    void* library = dlopen("$ORIGIN/libcl_score.so", RTLD_NOW | RTLD_LOCAL);
    return library != nullptr && look_up(library, "cl_score_init", &s->init) &&
           look_up(library, "cl_score_tx_open", &s->tx_open) && look_up(library, "cl_score_send", &s->send) &&
           look_up(library, "cl_score_tx_close", &s->tx_close);
}

// --- the read ------------------------------------------------------------------------------------------------------------

Point point_of(const pb::Datapoint& dp) {
    Point p;
    p.has_stamp = dp.has_timestamp();
    if (p.has_stamp) p.stamp_ns = static_cast<wide>(dp.timestamp().seconds()) * 1000000000 + dp.timestamp().nanos();
    const pb::Value& v = dp.value();                     // the default one, with no typed field, when dp has none
    switch (v.typed_value_case()) {
        case pb::Value::TYPED_VALUE_NOT_SET: break;
        case pb::Value::kFloat: p.kind = Kind::Float; p.f = v.float_(); break;
        case pb::Value::kInt32: p.kind = Kind::Int32; p.i = v.int32(); break;
        case pb::Value::kUint32: p.kind = Kind::Uint32; p.i = v.uint32(); break;
        case pb::Value::kBool: p.kind = Kind::Bool; p.i = v.bool_() ? 1 : 0; break;
        default: p.kind = Kind::Other; break;
    }
    return p;
}

class Reader {
public:
    explicit Reader(const std::string& databroker) : target_(kuksa::channel_target(databroker)) {
        for (const Slot& slot : TABLE) request_.add_signal_ids()->set_path(slot.path);
    }

    // One GetValues of the eleven paths: "" and *out filled, or why it failed, a status code's name or "count".
    std::string read(Points* out) {
        if (!stub_) {
            grpc::ChannelArguments args;
            args.SetInt(GRPC_ARG_ENABLE_HTTP_PROXY, 0);
            args.SetInt(GRPC_ARG_USE_LOCAL_SUBCHANNEL_POOL, 1);
            stub_ = pb::VAL::NewStub(grpc::CreateCustomChannel(target_, grpc::InsecureChannelCredentials(), args));
        }
        grpc::ClientContext context;
        pb::GetValuesResponse reply;
        context.set_deadline(std::chrono::system_clock::now() + std::chrono::milliseconds(READ_DEADLINE_MS));
        const grpc::Status status = stub_->GetValues(&context, request_, &reply);
        std::string why;
        if (!status.ok())
            why = kuksa::code_name(static_cast<int>(status.error_code()));
        else if (reply.data_points_size() != static_cast<int>(SLOTS))
            why = "count";
        if (!why.empty()) {
            stub_.reset();                               // the stub holds the channel's last reference
            return why;
        }
        for (std::size_t k = 0; k < SLOTS; ++k) (*out)[k] = point_of(reply.data_points(static_cast<int>(k)));
        return why;
    }

private:
    const std::string target_;
    pb::GetValuesRequest request_;
    std::unique_ptr<pb::VAL::Stub> stub_;
};

// --- the ticks -----------------------------------------------------------------------------------------------------------

class Feeder {
public:
    Feeder(const std::string& databroker, const Score& score, cl_score_tx* tx) : reader_(databroker), score_(score), tx_(tx) {}

    void tick() {
        ++n.ticks;
        Points points;
        const std::string why = reader_.read(&points);
        if (!why.empty()) {
            ++n.read_failed;
            if (failing_.insert(why).second) say("read failed (" + why + "): nothing is sent until a read succeeds");
            return;
        }
        if (!failing_.empty()) {
            say("read ok again");
            failing_.clear();
        }
        const std::int64_t now_ns = clock::wall_ns();
        const auto mono_ns = static_cast<std::uint64_t>(clock::mono_ns());
        const auto datagram = pack(points, ++seq_, now_ns, mono_ns, n);
        ++(score_.send(tx_, datagram.data(), datagram.size(), mono_ns) == 0 ? n.sent : n.send_failed);
    }

    Counts n;

private:
    Reader reader_;
    const Score& score_;
    cl_score_tx* const tx_;
    std::uint64_t seq_ = 0;
    std::set<std::string> failing_;                      // the kinds of failure logged since the last read that succeeded
};

bool stop_asked() {
    sigset_t pending;
    sigemptyset(&pending);
    sigpending(&pending);
    return sigismember(&pending, SIGTERM) == 1 || sigismember(&pending, SIGINT) == 1;
}

// feed.py's run_loop.
void run(Feeder* feeder) {
    const std::int64_t start = clock::mono_ns();
    std::int64_t k = 0;
    while (!stop_asked()) {
        feeder->tick();
        ++k;
        const std::int64_t now = clock::mono_ns();
        if (now > start + k * TICK_NS) {
            const std::int64_t next = (now - start) / TICK_NS + 1;
            feeder->n.late += static_cast<unsigned long long>(next - k);
            k = next;
        }
        clock::sleep_ns(start + k * TICK_NS - now);
    }
}

int feed_main(int argc, char** argv) {
    Options o;
    const int refused = parse(argc, argv, &o);
    if (refused != 0) return refused;
    sigset_t stops;
    sigemptyset(&stops);
    sigaddset(&stops, SIGTERM);
    sigaddset(&stops, SIGINT);
    if (sigprocmask(SIG_BLOCK, &stops, nullptr) != 0) return cannot("the stop signals cannot be blocked");
    clock::init();
    Score score;
    if (!load(&score)) {
        const char* why = dlerror();
        return cannot(std::string("libcl_score.so cannot be used: ") + (why != nullptr ? why : "no reason given"));
    }
    if (score.init(o.config.c_str()) != 0) return cannot("--config: S-CORE cannot start on it");
    cl_score_tx* tx = score.tx_open(o.instance.c_str());
    if (tx == nullptr) return cannot("--instance: not in the configuration, or already offered");
    Feeder feeder(o.databroker, score, tx);
    say("ready");
    run(&feeder);
    score.tx_close(tx);
    say(summary(feeder.n));
    return 0;
}

}  // namespace
}  // namespace clfeed
}  // namespace sdv

int main(int argc, char** argv) {
    if (argc == 2 && std::strcmp(argv[1], "--sources") == 0) {
        std::printf("%s\n", SDVCPP_SOURCES);
        return 0;
    }
    return sdv::clfeed::feed_main(argc, argv);
}
