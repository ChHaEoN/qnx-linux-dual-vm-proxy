// fz_kuksa.cpp -- a databroker's answer as it is on the wire, through the client's own conversion. It needs gRPC's headers,
// so build.sh makes it only where they are installed.
#include "fz.hpp"
#include "kuksa.cpp"

extern "C" int LLVMFuzzerTestOneInput(const std::uint8_t* data, std::size_t size) {
    ::kuksa::val::v2::SubscribeResponse r;
    if (!r.ParseFromArray(data, static_cast<int>(size))) return 0;
    for (const auto& kv : r.entries()) {
        const sdv::kuksa::Datapoint d = sdv::kuksa::from_pb(kv.second);
        FZ_CHECK(d.has_ts || d.ts_ns == 0);
    }
    return 0;
}
