// drive_clear.cpp -- see drive_clear.hpp.
#include "drive_clear.hpp"

#include <chrono>
#include <cstdint>

#include <grpcpp/grpcpp.h>

#include "kuksa/val/v2/val.grpc.pb.h"
#include "sdvcpp/channel.hpp"

namespace sdv {
namespace drive {

kuksa::Status clear_value(const std::string& target, const std::string& path, double timeout_s) {
    const std::string to = kuksa::channel_target(target);
    if (to.empty()) return kuksa::Status{3, "the target is not HOST:PORT"};
    grpc::ChannelArguments args;
    args.SetInt(GRPC_ARG_ENABLE_HTTP_PROXY, 0);
    const auto stub = ::kuksa::val::v2::VAL::NewStub(grpc::CreateCustomChannel(to, kuksa::channel_credentials(), args));
    ::kuksa::val::v2::PublishValueRequest req;
    req.mutable_signal_id()->set_path(path);
    req.mutable_data_point();                            // there, and with no value in it
    grpc::ClientContext ctx;
    ctx.set_deadline(std::chrono::system_clock::now() + std::chrono::microseconds(static_cast<std::int64_t>(timeout_s * 1e6)));
    const std::string bearer = kuksa::bearer(target);
    if (!bearer.empty()) ctx.AddMetadata("authorization", bearer);
    ::kuksa::val::v2::PublishValueResponse rsp;
    const int code = static_cast<int>(stub->PublishValue(&ctx, req, &rsp).error_code());
    return kuksa::Status{code, code == 0 ? "" : kuksa::code_name(code)};
}

}  // namespace drive
}  // namespace sdv
