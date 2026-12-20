// kuksa.cpp -- the kuksa.val.v2 client (sdv/cpp, sdvcpp). See kuksa.hpp.
#include "sdvcpp/kuksa.hpp"

#include <algorithm>
#include <cctype>
#include <chrono>
#include <iterator>

#include <grpcpp/grpcpp.h>

#include "kuksa/val/v2/types.pb.h"
#include "kuksa/val/v2/val.grpc.pb.h"

namespace sdv {
namespace kuksa {

namespace pb = ::kuksa::val::v2;

const char* kind_name(Value::Kind k) {
    switch (k) {
        case Value::Kind::None: return "none";
        case Value::Kind::String: return "string";
        case Value::Kind::Bool: return "bool";
        case Value::Kind::Int32: return "int32";
        case Value::Kind::Int64: return "int64";
        case Value::Kind::Uint32: return "uint32";
        case Value::Kind::Uint64: return "uint64";
        case Value::Kind::Float: return "float";
        case Value::Kind::Double: return "double";
        case Value::Kind::Unsupported: return "unsupported";
    }
    return "unsupported";
}

namespace {

Value from_pb(const pb::Value& v) {
    Value out;
    switch (v.typed_value_case()) {
        case pb::Value::kString: out.kind = Value::Kind::String; out.s = v.string(); break;
        case pb::Value::kBool: out.kind = Value::Kind::Bool; out.b = v.bool_(); break;
        case pb::Value::kInt32: out.kind = Value::Kind::Int32; out.i = v.int32(); break;
        case pb::Value::kInt64: out.kind = Value::Kind::Int64; out.i = v.int64(); break;
        case pb::Value::kUint32: out.kind = Value::Kind::Uint32; out.u = v.uint32(); break;
        case pb::Value::kUint64: out.kind = Value::Kind::Uint64; out.u = v.uint64(); break;
        case pb::Value::kFloat: out.kind = Value::Kind::Float; out.d = static_cast<double>(v.float_()); break;
        case pb::Value::kDouble: out.kind = Value::Kind::Double; out.d = v.double_(); break;
        case pb::Value::TYPED_VALUE_NOT_SET: out.kind = Value::Kind::None; break;
        default: out.kind = Value::Kind::Unsupported; break;
    }
    return out;
}

bool to_pb(const Value& v, pb::Value& out) {
    switch (v.kind) {
        case Value::Kind::String: out.set_string(v.s); return true;
        case Value::Kind::Bool: out.set_bool_(v.b); return true;
        case Value::Kind::Int32: out.set_int32(static_cast<std::int32_t>(v.i)); return v.i >= INT32_MIN && v.i <= INT32_MAX;
        case Value::Kind::Int64: out.set_int64(v.i); return true;
        case Value::Kind::Uint32: out.set_uint32(static_cast<std::uint32_t>(v.u)); return v.u <= UINT32_MAX;
        case Value::Kind::Uint64: out.set_uint64(v.u); return true;
        case Value::Kind::Float: out.set_float_(static_cast<float>(v.d)); return true;
        case Value::Kind::Double: out.set_double_(v.d); return true;
        default: return false;
    }
}

Datapoint from_pb(const pb::Datapoint& d) {
    Datapoint out;
    if (d.has_value()) out.value = from_pb(d.value());
    out.has_ts = d.has_timestamp();
    if (out.has_ts) out.ts_ns = static_cast<std::int64_t>(d.timestamp().seconds()) * 1000000000 + d.timestamp().nanos();
    return out;
}

void deadline(grpc::ClientContext& ctx, double timeout_s) {
    ctx.set_deadline(std::chrono::system_clock::now() +
                     std::chrono::microseconds(static_cast<std::int64_t>(timeout_s * 1e6)));
}

Status status(const grpc::Status& s) {
    int code = static_cast<int>(s.error_code());
    return Status{code, code == 0 ? std::string() : std::string(code_name(code))};
}

const Status BAD_TARGET{3, "the target is not HOST:PORT"};

bool digits(const std::string& s) {
    return !s.empty() && std::all_of(s.begin(), s.end(), [](char c) { return c >= '0' && c <= '9'; });
}

// gRPC's resolver schemes: "unix:47123" passes HOST:PORT's grammar, and gRPC alone would read it as a URI.
bool names_a_scheme(const std::string& host) {
    static const char* const schemes[] = {"unix", "unix-abstract", "dns", "ipv4", "ipv6", "vsock", "xds", "google-c2p",
                                          "google-c2p-experimental"};
    std::string low(host);
    std::transform(low.begin(), low.end(), low.begin(), [](unsigned char c) { return static_cast<char>(std::tolower(c)); });
    return std::any_of(std::begin(schemes), std::end(schemes), [&](const char* s) { return low == s; });
}

}  // namespace

const char* code_name(int code) {
    static const char* const names[] = {"OK", "CANCELLED", "UNKNOWN", "INVALID_ARGUMENT", "DEADLINE_EXCEEDED", "NOT_FOUND",
                                        "ALREADY_EXISTS", "PERMISSION_DENIED", "RESOURCE_EXHAUSTED", "FAILED_PRECONDITION",
                                        "ABORTED", "OUT_OF_RANGE", "UNIMPLEMENTED", "INTERNAL", "UNAVAILABLE", "DATA_LOSS",
                                        "UNAUTHENTICATED"};
    return code >= 0 && code <= 16 ? names[code] : "UNKNOWN";
}

bool target_ok(const std::string& target) {
    std::size_t colon = target.rfind(':');
    if (colon == std::string::npos || colon == 0) return false;
    std::string host = target.substr(0, colon), port = target.substr(colon + 1);
    if (!digits(port) || port.size() > 5 || std::stol(port) < 1 || std::stol(port) > 65535) return false;
    if (host.front() == '[')
        return host.size() > 2 && host.back() == ']' &&
               std::all_of(host.begin() + 1, host.end() - 1, [](char c) { return std::isxdigit(static_cast<unsigned char>(c)) || c == ':' || c == '.'; });
    if (names_a_scheme(host)) return false;
    return std::all_of(host.begin(), host.end(), [](char c) { return std::isalnum(static_cast<unsigned char>(c)) || c == '.' || c == '-'; });
}

std::string channel_target(const std::string& target) {
    return target_ok(target) ? "dns:///" + target : std::string();
}

struct Client::Impl {
    std::shared_ptr<grpc::Channel> channel;
    std::unique_ptr<pb::VAL::Stub> stub;
};

Client::Client(const std::string& target) : impl_(new Impl) {
    if (!target_ok(target)) return;                      // no channel: every call returns BAD_TARGET
    grpc::ChannelArguments args;
    args.SetInt(GRPC_ARG_ENABLE_HTTP_PROXY, 0);
    impl_->channel = grpc::CreateCustomChannel(channel_target(target), grpc::InsecureChannelCredentials(), args);
    impl_->stub = pb::VAL::NewStub(impl_->channel);
}

Client::~Client() = default;

Status Client::get_value(const std::string& path, double timeout_s, Datapoint& out) {
    if (!impl_->stub) return BAD_TARGET;
    grpc::ClientContext ctx;
    deadline(ctx, timeout_s);
    pb::GetValueRequest req;
    req.mutable_signal_id()->set_path(path);
    pb::GetValueResponse rsp;
    grpc::Status s = impl_->stub->GetValue(&ctx, req, &rsp);
    if (s.ok()) out = from_pb(rsp.data_point());
    return status(s);
}

Status Client::subscribe(const std::vector<std::string>& paths, double timeout_s,
                         const std::function<bool(const std::vector<Entry>&)>& on_update) {
    if (!impl_->stub) return BAD_TARGET;
    grpc::ClientContext ctx;
    deadline(ctx, timeout_s);
    pb::SubscribeRequest req;
    for (const auto& p : paths) req.add_signal_paths(p);
    std::unique_ptr<grpc::ClientReader<pb::SubscribeResponse>> reader(impl_->stub->Subscribe(&ctx, req));
    pb::SubscribeResponse rsp;
    bool stopped = false;
    while (reader->Read(&rsp)) {
        std::vector<Entry> entries;
        for (const auto& kv : rsp.entries()) entries.push_back(Entry{kv.first, from_pb(kv.second)});
        std::sort(entries.begin(), entries.end(), [](const Entry& a, const Entry& b) { return a.path < b.path; });
        if (!on_update(entries)) {
            stopped = true;
            ctx.TryCancel();
            break;
        }
    }
    grpc::Status s = reader->Finish();
    if (stopped) return Status{};
    return status(s);
}

Status Client::publish_value(const std::string& path, const Value& value, const std::int64_t* ts_ns, double timeout_s) {
    if (!impl_->stub) return BAD_TARGET;
    pb::PublishValueRequest req;
    req.mutable_signal_id()->set_path(path);
    pb::Datapoint* dp = req.mutable_data_point();
    if (!to_pb(value, *dp->mutable_value())) return Status{3, "a value of kind " + std::string(kind_name(value.kind)) + " out of its range or unsupported"};
    if (ts_ns != nullptr) {
        std::int64_t sec = *ts_ns / 1000000000, ns = *ts_ns % 1000000000;
        if (ns < 0) { ns += 1000000000; --sec; }
        dp->mutable_timestamp()->set_seconds(sec);
        dp->mutable_timestamp()->set_nanos(static_cast<std::int32_t>(ns));
    }
    grpc::ClientContext ctx;
    deadline(ctx, timeout_s);
    pb::PublishValueResponse rsp;
    return status(impl_->stub->PublishValue(&ctx, req, &rsp));
}

}  // namespace kuksa
}  // namespace sdv
