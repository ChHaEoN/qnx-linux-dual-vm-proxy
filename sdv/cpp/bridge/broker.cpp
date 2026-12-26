// broker.cpp -- the C++ claim bridge's databroker client (sdv/cpp/bridge): bridge.hpp's
// KuksaBroker, bridge_sources.py's KuksaBroker in C++.
#include <algorithm>
#include <cctype>
#include <chrono>
#include <grpcpp/grpcpp.h>

#include "bridge.hpp"
#include "kuksa/val/v2/types.pb.h"
#include "kuksa/val/v2/val.grpc.pb.h"
#include "sdvcpp/channel.hpp"
#include "sdvcpp/kuksa.hpp"

namespace bridgecpp {

namespace pb = ::kuksa::val::v2;

namespace {
constexpr double BROKER_TIMEOUT_S = 10.0;
constexpr double WRITEBACK_RPC_TIMEOUT_S = 2.0;

void authorize(grpc::ClientContext& ctx, const std::string& target) {      // kuksa.hpp's THE TOKEN
    const std::string b = sdv::kuksa::bearer(target);
    if (!b.empty()) ctx.AddMetadata("authorization", b);
}
void deadline(grpc::ClientContext& ctx, const std::string& target, double s) {
    authorize(ctx, target);
    ctx.set_deadline(std::chrono::system_clock::now() + std::chrono::microseconds(static_cast<std::int64_t>(s * 1e6)));
}
std::string code(const grpc::Status& s) { return sdv::kuksa::code_name(static_cast<int>(s.error_code())); }

Value from_pb(const pb::Value& v) {
    switch (v.typed_value_case()) {
        case pb::Value::kString: return V(v.string());
        case pb::Value::kBool: return Vb(v.bool_());
        case pb::Value::kInt32: return V(static_cast<std::int64_t>(v.int32()));
        case pb::Value::kInt64: return V(v.int64());
        case pb::Value::kUint32: return V(static_cast<std::int64_t>(v.uint32()));
        case pb::Value::kUint64: return V(static_cast<std::int64_t>(v.uint64()));
        case pb::Value::kFloat: return Vf(static_cast<double>(v.float_()));
        case pb::Value::kDouble: return Vf(v.double_());
        default: return Vnull();
    }
}

// kuksa-client 0.6.0's Datapoint.v2_to_message for a scalar datatype: the field each VSS datatype is written to
void to_pb(const Value& v, const std::string& dtype, pb::Value& out) {
    auto as_int = [&]() -> std::int64_t { return v.is_bool() ? (v.b ? 1 : 0) : v.is_int() ? v.i : static_cast<std::int64_t>(v.f); };
    if (dtype == "int8" || dtype == "int16" || dtype == "int32") out.set_int32(static_cast<std::int32_t>(as_int()));
    else if (dtype == "uint8" || dtype == "uint16" || dtype == "uint32") out.set_uint32(static_cast<std::uint32_t>(as_int()));
    else if (dtype == "uint64") out.set_uint64(static_cast<std::uint64_t>(as_int()));
    else if (dtype == "int64") out.set_int64(as_int());
    else if (dtype == "float") out.set_float_(static_cast<float>(num(v)));
    else if (dtype == "double") out.set_double_(num(v));
    else if (dtype == "boolean") out.set_bool_(v.is_bool() ? v.b : v.is_int() ? v.i != 0 : v.is_float() ? v.f != 0.0 : !v.s.empty());
    else if (dtype == "string") out.set_string(v.is_string() ? v.s : pyrepr(v));
    else throw BrokerError("the write-back datatype " + dtype + " is not a scalar this bridge writes");
}

std::string lower_type(int dt) {
    std::string n = pb::DataType_Name(static_cast<pb::DataType>(dt));
    if (n.rfind("DATA_TYPE_", 0) == 0) n = n.substr(10);
    std::transform(n.begin(), n.end(), n.begin(), [](unsigned char c) { return static_cast<char>(std::tolower(c)); });
    return n;
}
}  // namespace

struct KuksaBroker::Impl {
    std::string target;
    std::shared_ptr<grpc::Channel> channel;
    std::unique_ptr<pb::VAL::Stub> stub;
    std::mutex mu;
    grpc::ClientContext* call = nullptr;
    bool cancelled = false;
};

KuksaBroker::KuksaBroker(const std::string& target) : impl_(new Impl) {
    std::size_t colon = target.rfind(':');
    std::string host = colon == std::string::npos ? "" : target.substr(0, colon);
    std::string port = colon == std::string::npos ? target : target.substr(colon + 1);
    bool digits = !port.empty() && std::all_of(port.begin(), port.end(), [](char c) { return c >= '0' && c <= '9'; });
    if (host.empty() || !digits || !sdv::kuksa::target_ok(target))
        throw BridgeError("the databroker address " + pystr_repr(target) + " is not HOST:PORT");
    grpc::ChannelArguments args;
    args.SetInt(GRPC_ARG_ENABLE_HTTP_PROXY, 0);
    args.SetInt(GRPC_ARG_MAX_RECONNECT_BACKOFF_MS, sdv::kuksa::RECONNECT_MAX_MS);
    impl_->target = target;
    impl_->channel = grpc::CreateCustomChannel(sdv::kuksa::channel_target(target), sdv::kuksa::channel_credentials(), args);
    impl_->stub = pb::VAL::NewStub(impl_->channel);
}

KuksaBroker::~KuksaBroker() { cancel(); }

std::map<std::string, std::string> KuksaBroker::value_types(const std::vector<std::string>& paths) {
    std::map<std::string, std::string> out;
    for (const auto& p : paths) {
        grpc::ClientContext ctx;
        deadline(ctx, impl_->target, BROKER_TIMEOUT_S);
        ctx.set_wait_for_ready(true);
        pb::ListMetadataRequest req;
        req.set_root(p);
        pb::ListMetadataResponse rsp;
        grpc::Status s = impl_->stub->ListMetadata(&ctx, req, &rsp);
        if (!s.ok()) {
            std::string all;
            for (std::size_t i = 0; i < paths.size(); ++i) all += (i ? ", " : "") + paths[i];
            throw BrokerError("the datatypes of " + all + ": " + code(s));
        }
        for (const auto& m : rsp.metadata())
            if (m.path() == p) out[p] = lower_type(m.data_type());
    }
    return out;
}

std::pair<bool, Value> KuksaBroker::get_value(const std::string& path) {
    grpc::ClientContext ctx;
    deadline(ctx, impl_->target, BROKER_TIMEOUT_S);
    ctx.set_wait_for_ready(true);
    pb::GetValueRequest req;
    req.mutable_signal_id()->set_path(path);
    pb::GetValueResponse rsp;
    grpc::Status s = impl_->stub->GetValue(&ctx, req, &rsp);
    if (s.error_code() == grpc::StatusCode::NOT_FOUND) return {false, Vnull()};
    if (!s.ok()) throw BrokerError("GetValue " + path + ": " + code(s));
    Value v = from_pb(rsp.data_point().value());
    if (v.is_null()) return {false, Vnull()};
    return {true, v};
}

void KuksaBroker::publish(const std::vector<std::tuple<std::string, Value, std::string>>& items) {
    for (const auto& it : items) {
        pb::PublishValueRequest req;
        req.mutable_signal_id()->set_path(std::get<0>(it));
        to_pb(std::get<1>(it), std::get<2>(it), *req.mutable_data_point()->mutable_value());
        grpc::ClientContext ctx;
        deadline(ctx, impl_->target, WRITEBACK_RPC_TIMEOUT_S);
        pb::PublishValueResponse rsp;
        grpc::Status s = impl_->stub->PublishValue(&ctx, req, &rsp);
        if (!s.ok()) throw BrokerError("PublishValue " + std::get<0>(it) + ": " + code(s));
    }
}

void KuksaBroker::subscribe(const std::vector<std::string>& paths, std::int64_t buffer_size, const std::function<void(const Note&)>& on_note) {
    grpc::ClientContext ctx;
    authorize(ctx, impl_->target);
    ctx.set_wait_for_ready(true);
    pb::SubscribeRequest req;
    for (const auto& p : paths) req.add_signal_paths(p);
    req.set_buffer_size(static_cast<std::uint32_t>(buffer_size));
    {
        std::lock_guard<std::mutex> g(impl_->mu);
        if (impl_->cancelled) return;
        impl_->call = &ctx;
    }
    std::unique_ptr<grpc::ClientReader<pb::SubscribeResponse>> reader(impl_->stub->Subscribe(&ctx, req));
    pb::SubscribeResponse rsp;
    while (reader->Read(&rsp)) {
        Note note;
        for (const auto& kv : rsp.entries()) {
            std::optional<std::int64_t> t;
            if (kv.second.has_timestamp()) t = sdv::kuksa::stamp_ns(kv.second.timestamp().seconds(), kv.second.timestamp().nanos());
            note.entries.push_back({kv.first, {kv.second.has_value() ? from_pb(kv.second.value()) : Vnull(), t}});
        }
        on_note(note);
    }
    grpc::Status s = reader->Finish();
    bool cancelled;
    {
        std::lock_guard<std::mutex> g(impl_->mu);
        impl_->call = nullptr;
        cancelled = impl_->cancelled;
    }
    if (s.ok() || (cancelled && s.error_code() == grpc::StatusCode::CANCELLED)) return;
    throw BrokerError("the subscription: " + code(s));
}

void KuksaBroker::cancel() {
    std::lock_guard<std::mutex> g(impl_->mu);
    impl_->cancelled = true;
    if (impl_->call) impl_->call->TryCancel();
}

}  // namespace bridgecpp
