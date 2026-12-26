// channel.hpp -- the credentials of a channel to the databroker (sdv/cpp, sdvcpp). kuksa.hpp's THE DATABROKER ITSELF.
//
// Every program that makes a gRPC channel of its own to the databroker takes them from here, so none can hand its token to
// whatever else holds the port. Apart from kuksa.hpp, whose users need no gRPC header.
#ifndef SDVCPP_CHANNEL_HPP
#define SDVCPP_CHANNEL_HPP

#include <chrono>
#include <memory>

#include <grpcpp/security/credentials.h>

namespace sdv {
namespace kuksa {

// SDV_VSS_TOKEN_FILE unset: no TLS, as the databroker then runs. Set: TLS that takes the certificate beside the token and no
// other; with no such certificate a null pointer, of which gRPC makes a channel whose every call fails and nothing is sent.
// gRPC's own log may print a token, so the environment's GRPC_TRACE and GRPC_VERBOSITY are taken away before gRPC reads them.
std::shared_ptr<grpc::ChannelCredentials> channel_credentials();

constexpr std::chrono::seconds OPENING{1};                 // design: a channel with no answer yet is given up at this age

// For a program whose reads are shorter than a connection may take to open (TCP, TLS, HTTP/2). A read that fails gives its channel up, but
// one that ran into its deadline on a channel that has never answered and is younger than OPENING does not: the next read finds the
// connection further on, where a new channel would begin again, for ever. The read has failed all the same: nothing is shown for it.
// Its time is the real one, as gRPC's deadlines are, and not a clock that a test steps.
class Opening {
public:
    void opened() { since_ = Clock::now(), answered_ = false; }
    void answered() { answered_ = true; }
    bool keep(bool deadline) const { return deadline && !answered_ && Clock::now() - since_ < OPENING; }

private:
    using Clock = std::chrono::steady_clock;
    Clock::time_point since_;
    bool answered_ = false;
};

}  // namespace kuksa
}  // namespace sdv

#endif
