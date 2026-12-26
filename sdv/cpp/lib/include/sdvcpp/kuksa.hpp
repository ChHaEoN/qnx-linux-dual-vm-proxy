// kuksa.hpp -- the kuksa.val.v2 client (sdv/cpp, sdvcpp).
//
// gRPC C++ over the API of sdv/cpp/proto (the kuksa-client 0.6.0 wheel's val.proto and types.proto), three calls: GetValue
// of one path, Subscribe to paths (each response's entries in path order) and PublishValue of one path with the datapoint
// timestamp the caller gives or none. A timestamp read is the datapoint's, from the databroker, never the time a response
// arrived. The channel goes to the target as given (the databroker is on the Orin's loopback or the stack's network), without
// TLS unless a token is asked for (THE DATABROKER ITSELF); gRPC's proxy settings are switched off, so no environment variable can send it elsewhere. Every call has a
// deadline. Only scalar values are carried (the arrays of the API are refused as "unsupported").
//
// The target is HOST:PORT only (a name of letters, digits, '.' and '-', an IPv4 address, or an IPv6 address in brackets;
// a port 1..65535): a gRPC URI (unix:, dns:///, ipv4:) is refused, and so is a host that names one of gRPC's resolver
// schemes (unix, unix-abstract, dns, ipv4, ipv6, vsock, xds, google-c2p; in any case), which gRPC would read as a URI
// (`unix:47123` is a socket of that name in the working directory); every call of such a client returns INVALID_ARGUMENT
// without a channel. The channel is made for `dns:///` and the target (channel_target), so gRPC never takes a scheme from
// the caller's text. A Status carries the gRPC code and that code's fixed name (UNAVAILABLE,
// DEADLINE_EXCEEDED, NOT_FOUND ...) or this library's own fixed text, never gRPC's or the server's message: gRPC's text
// names the target's address ("ipv4:HOST:PORT: Failed to connect"), and a caller prints its Status.
//
// THE TOKEN (sdv/vssauth). When SDV_VSS_TOKEN_FILE is set, every call carries the token that file holds, as gRPC metadata
// `authorization: Bearer <token>`; the file is read at each call, so a renewed token is taken with no restart. Unset, no
// call carries anything and nothing is read. A token goes to a databroker on loopback only (token_target_ok, the rule of
// sdv/vssauth/token_run.py): a deployment's databroker is on this host. A program asks token_problem(target)
// once before it starts and refuses to run on another target, on a file that is missing or holds no token, or with no
// certificate beside it. A file that goes bad later makes bearer(target) empty: the call goes out without a
// token and a databroker that asks for one refuses it (UNAUTHENTICATED). The problem's text names no path and no token.
//
// THE DATABROKER ITSELF. With SDV_VSS_TOKEN_FILE set the channel is TLS and takes one certificate, the file broker.pem beside
// the token: the deployment's databroker's own (sdv/vssauth/vss_auth.py). Another program on the port has not its key, so the
// handshake fails, no token is sent, no value is taken, and gRPC tries again until the databroker is there. There is no way
// back to a channel without it (channel.hpp, which a program with a channel of its own uses too).
//
// For the packages that build on it: subscribe has no cancel handle beyond on_update's false and the deadline. A
// datapoint's timestamp is held to STAMP_MAX_NS either side of the epoch (stamp_ns), so a stamp no clock gives is far
// past or far ahead, as it was sent, and the difference of two stamps, or of one and the wall clock, is always an int64.
#ifndef SDVCPP_KUKSA_HPP
#define SDVCPP_KUKSA_HPP

#include <cstdint>
#include <functional>
#include <memory>
#include <string>
#include <vector>

namespace sdv {
namespace kuksa {

struct Value {
    enum class Kind { None, String, Bool, Int32, Int64, Uint32, Uint64, Float, Double, Unsupported };
    Kind kind = Kind::None;
    std::string s;
    bool b = false;
    std::int64_t i = 0;                                  // int32 and int64
    std::uint64_t u = 0;                                 // uint32 and uint64
    double d = 0.0;                                      // float (widened exactly) and double
};
const char* kind_name(Value::Kind k);                    // the API's oneof names: "string", "bool", "int32", ... "none"

struct Datapoint {
    Value value;
    bool has_ts = false;
    std::int64_t ts_ns = 0;                              // the datapoint's timestamp, ns since the epoch
};

constexpr std::int64_t STAMP_MAX_NS = (std::int64_t{1} << 62) - 1;      // 146 years
inline std::int64_t stamp_ns(std::int64_t seconds, std::int32_t nanos) { // a protobuf Timestamp, held to the range
    const __int128 t = static_cast<__int128>(seconds) * 1000000000 + nanos;
    return static_cast<std::int64_t>(t > STAMP_MAX_NS ? STAMP_MAX_NS : t < -STAMP_MAX_NS ? -STAMP_MAX_NS : t);
}

struct Status {
    int code = 0;                                        // grpc::StatusCode (0 OK)
    std::string message;                                 // the code's name, or a fixed text of this library: no address
    bool ok() const { return code == 0; }
};
constexpr int RECONNECT_MAX_MS = 2000;                   // design: the longest wait between two tries of a channel; gRPC's own is two minutes
const char* code_name(int code);                         // "OK", "CANCELLED", ... "UNAUTHENTICATED"; "UNKNOWN" else
bool target_ok(const std::string& target);               // HOST:PORT as above
std::string channel_target(const std::string& target);   // "dns:///" + target; "" when target_ok refuses it
bool token_target_ok(const std::string& target);         // HOST:PORT with HOST 127.a.b.c, localhost or [::1]
std::string token_problem(const std::string& target);    // "" when no token is asked for, or one can go to HOST:PORT
std::string bearer(const std::string& target);           // "Bearer <token>", read now; "" when unset, unusable or not for target

struct Entry {
    std::string path;
    Datapoint dp;
};

class Client {
public:
    explicit Client(const std::string& target);          // HOST:PORT; anything else: no channel, every call refused
    ~Client();
    Client(const Client&) = delete;
    Client& operator=(const Client&) = delete;

    Status get_value(const std::string& path, double timeout_s, Datapoint& out);
    // Calls on_update for each response (its entries sorted by path) until it returns false, the stream ends or the
    // deadline passes; the call is then cancelled.
    Status subscribe(const std::vector<std::string>& paths, double timeout_s,
                     const std::function<bool(const std::vector<Entry>&)>& on_update);
    Status publish_value(const std::string& path, const Value& value, const std::int64_t* ts_ns, double timeout_s);

private:
    struct Impl;
    std::unique_ptr<Impl> impl_;
};

}  // namespace kuksa
}  // namespace sdv

#endif
