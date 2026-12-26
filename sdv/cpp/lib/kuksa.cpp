// kuksa.cpp -- the kuksa.val.v2 client (sdv/cpp, sdvcpp). See kuksa.hpp.
#include "sdvcpp/kuksa.hpp"
#include "sdvcpp/channel.hpp"

#include <algorithm>
#include <cctype>
#include <chrono>
#include <cstdlib>
#include <fstream>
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
    if (out.has_ts) out.ts_ns = stamp_ns(d.timestamp().seconds(), d.timestamp().nanos());
    return out;
}

void authorize(grpc::ClientContext& ctx, const std::string& target);

void deadline(grpc::ClientContext& ctx, const std::string& target, double timeout_s) {    // and the token: every call of the client goes through here
    ctx.set_deadline(std::chrono::system_clock::now() +
                     std::chrono::microseconds(static_cast<std::int64_t>(timeout_s * 1e6)));
    authorize(ctx, target);
}

Status status(const grpc::Status& s) {
    int code = static_cast<int>(s.error_code());
    return Status{code, code == 0 ? std::string() : std::string(code_name(code))};
}

constexpr std::size_t TOKEN_MAX_BYTES = 8192;            // design bound: under the databroker's header limit

// The token of SDV_VSS_TOKEN_FILE: false with why when the file is asked for and unusable. asked: the variable is set.
bool read_token(std::string& token, std::string& why, bool& asked) {
    token.clear();
    why.clear();
    const char* path = std::getenv("SDV_VSS_TOKEN_FILE");
    asked = path != nullptr;
    if (!asked) return true;
    std::ifstream f(path, std::ios::binary);
    std::string text(TOKEN_MAX_BYTES + 1, '\0');
    if (*path == '\0' || !f.is_open()) {
        why = "SDV_VSS_TOKEN_FILE names no file that can be read";
        return false;
    }
    f.read(&text[0], static_cast<std::streamsize>(text.size()));
    text.resize(static_cast<std::size_t>(f.gcount()));
    if (!text.empty() && text.back() == '\n') text.pop_back();
    const bool letters = std::all_of(text.begin(), text.end(), [](unsigned char c) {
        return (c < 128 && std::isalnum(c)) || c == '-' || c == '_' || c == '.';
    });
    if (text.size() > TOKEN_MAX_BYTES || !letters || std::count(text.begin(), text.end(), '.') != 2 || text.front() == '.' ||
        text.back() == '.' || text.find("..") != std::string::npos) {
        why = "the file SDV_VSS_TOKEN_FILE names holds no token";
        return false;
    }
    token = text;
    return true;
}

// The one certificate beside the token (token_run.py's broker_cert); "" with why when there is none.
std::string read_certificate(const std::string& token_file, std::string& why) {
    static const std::string begin = "-----BEGIN CERTIFICATE-----\n", end = "\n-----END CERTIFICATE-----\n";
    const std::size_t slash = token_file.rfind('/');
    std::ifstream f((slash == std::string::npos ? std::string() : token_file.substr(0, slash + 1)) + "broker.pem", std::ios::binary);
    std::string text(TOKEN_MAX_BYTES + 1, '\0');
    f.read(&text[0], static_cast<std::streamsize>(text.size()));
    text.resize(static_cast<std::size_t>(f.gcount()));
    if (text.size() <= TOKEN_MAX_BYTES && text.size() > begin.size() + end.size() && text.compare(0, begin.size(), begin) == 0 &&
        text.compare(text.size() - end.size(), end.size(), end) == 0 && text.find("-----BEGIN", 1) == std::string::npos)
        return text;
    why = "the databroker's certificate (broker.pem, beside the token) is missing or is not one certificate: make the deployment again";
    return std::string();
}

void authorize(grpc::ClientContext& ctx, const std::string& target) {
    const std::string b = bearer(target);
    if (!b.empty()) ctx.AddMetadata("authorization", b);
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

bool token_target_ok(const std::string& target) {
    if (!target_ok(target)) return false;
    const std::string host = target.substr(0, target.rfind(':'));
    if (host == "localhost" || host == "[::1]") return true;
    if (host.compare(0, 4, "127.") != 0) return false;
    int parts = 1;
    std::size_t from = 4;
    for (;; ++parts) {
        const std::size_t dot = host.find('.', from);
        const std::string part = host.substr(from, dot == std::string::npos ? std::string::npos : dot - from);
        if (!digits(part) || part.size() > 3) return false;
        if (dot == std::string::npos) break;
        from = dot + 1;
    }
    return parts == 3;
}

std::string token_problem(const std::string& target) {
    std::string token, why;
    bool asked = false;
    read_token(token, why, asked);
    if (asked && !token_target_ok(target)) return "SDV_VSS_TOKEN_FILE is set and the databroker is not on loopback: a deployment's databroker is on this host";
    if (asked && why.empty()) read_certificate(std::getenv("SDV_VSS_TOKEN_FILE"), why);
    return why;
}

std::string bearer(const std::string& target) {
    std::string token, why;
    bool asked = false;
    return token_target_ok(target) && read_token(token, why, asked) && asked ? "Bearer " + token : std::string();
}

std::shared_ptr<grpc::ChannelCredentials> channel_credentials() {
    const char* const token_file = std::getenv("SDV_VSS_TOKEN_FILE");
    if (token_file == nullptr) return grpc::InsecureChannelCredentials();
    for (const char* const talks : {"GRPC_TRACE", "GRPC_VERBOSITY"})
        if (std::getenv(talks) != nullptr) unsetenv(talks);
    std::string why;
    grpc::SslCredentialsOptions options;
    options.pem_root_certs = read_certificate(token_file, why);
    return options.pem_root_certs.empty() ? nullptr : grpc::SslCredentials(options);      // empty would mean the system's roots
}

struct Client::Impl {
    std::string target;
    std::shared_ptr<grpc::Channel> channel;
    std::unique_ptr<pb::VAL::Stub> stub;
};

Client::Client(const std::string& target) : impl_(new Impl) {
    if (!target_ok(target)) return;                      // no channel: every call returns BAD_TARGET
    impl_->target = target;
    grpc::ChannelArguments args;
    args.SetInt(GRPC_ARG_ENABLE_HTTP_PROXY, 0);
    args.SetInt(GRPC_ARG_MAX_RECONNECT_BACKOFF_MS, RECONNECT_MAX_MS);
    impl_->channel = grpc::CreateCustomChannel(channel_target(target), channel_credentials(), args);
    impl_->stub = pb::VAL::NewStub(impl_->channel);
}

Client::~Client() = default;

Status Client::get_value(const std::string& path, double timeout_s, Datapoint& out) {
    if (!impl_->stub) return BAD_TARGET;
    grpc::ClientContext ctx;
    deadline(ctx, impl_->target, timeout_s);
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
    deadline(ctx, impl_->target, timeout_s);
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
    deadline(ctx, impl_->target, timeout_s);
    pb::PublishValueResponse rsp;
    return status(impl_->stub->PublishValue(&ctx, req, &rsp));
}

}  // namespace kuksa
}  // namespace sdv
