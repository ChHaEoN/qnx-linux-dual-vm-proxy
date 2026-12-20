// cl_score.cpp -- cl_score.h over S-CORE's mw::com with the LoLa binding (sdv/score; the project's local design notes, not
// in this tree). The only file here that includes S-CORE; it is built inside S-CORE's own tree (build_score.py).
//
// Every function of the interface catches what is thrown below it, so no exception crosses into C. mw::com returns its
// errors as values; what it cannot go on from (a configuration it cannot parse) ends the process inside it.
#include "cl_score.h"

#include <sys/stat.h>

#include <array>
#include <cstddef>
#include <cstdint>
#include <cstring>
#include <fstream>
#include <memory>
#include <optional>
#include <string>
#include <utility>

#include "cl_late.h"
#include "score/filesystem/path.h"
#include "score/mw/com/runtime.h"
#include "score/mw/com/runtime_configuration.h"
#include "score/mw/com/types.h"

namespace {

namespace com = score::mw::com;

// The event's type, in shared memory: its layout is the interface between the processes of one host.
struct Sample {
    std::uint64_t stamp_ns;
    std::uint32_t len;
    std::uint32_t zero;
    std::array<std::uint8_t, CL_SCORE_BYTES> data;
};
static_assert(sizeof(Sample) == 16U + CL_SCORE_BYTES, "the sample has no padding");

template <typename Trait>
class DatagramInterface : public Trait::Base {
  public:
    using Trait::Base::Base;
    typename Trait::template Event<Sample> datagram{*this, "Datagram"};
};
using Skeleton = com::AsSkeleton<DatagramInterface>;
using Proxy = com::AsProxy<DatagramInterface>;

// Of the 8 slots, two readers of 3 samples each leave the provider two, whatever the readers hold.
constexpr std::size_t kReaderSamples{3U};

bool started{false};

// The instance's name, or nothing when the configuration does not hold it.
std::optional<com::InstanceSpecifier> specifier_of(const char* instance) {
    if (!started || instance == nullptr) {
        return std::nullopt;
    }
    auto made = com::InstanceSpecifier::Create(std::string{instance});
    if (!made.has_value()) {
        return std::nullopt;
    }
    const auto known = com::runtime::ResolveInstanceIDs(made.value());
    if (!known.has_value() || known.value().empty()) {
        return std::nullopt;
    }
    return std::move(made).value();
}

}  // namespace

struct cl_score_tx {
    explicit cl_score_tx(Skeleton&& made) : skeleton{std::move(made)} {}
    Skeleton skeleton;
};

struct cl_score_rx {
    explicit cl_score_rx(com::InstanceSpecifier&& name) : specifier{std::move(name)} {}
    com::InstanceSpecifier specifier;
    std::optional<Proxy> proxy{};
    std::uint64_t next_find_ns{0U};
    std::uint64_t late{0U};
    std::uint64_t bad{0U};
    // The samples copied out of shared memory and not yet handed out, oldest first: waiting[next] to waiting[count - 1].
    std::array<Sample, kReaderSamples> waiting{};
    std::size_t next{0U};
    std::size_t count{0U};
};

namespace {

// One look for the provider, and the subscription. Once there is one, the proxy finds a provider that restarts itself.
void find(cl_score_rx& rx) {
    const auto found = Proxy::FindService(rx.specifier);
    if (!found.has_value() || found.value().empty()) {
        return;
    }
    auto made = Proxy::Create(found.value().front());
    if (!made.has_value()) {
        return;
    }
    rx.proxy.emplace(std::move(made).value());
    if (!rx.proxy->datagram.Subscribe(kReaderSamples).has_value()) {
        rx.proxy.reset();
    }
}

// The new samples, copied, so that no slot stays held between two calls.
bool fill(cl_score_rx& rx) {
    rx.next = 0U;
    rx.count = 0U;
    const auto got = rx.proxy->datagram.GetNewSamples(
        [&rx](auto&& sample) noexcept {
            if (rx.count < rx.waiting.size()) {
                rx.waiting[rx.count] = *sample;
                ++rx.count;
            }
        },
        kReaderSamples);
    return got.has_value();
}

int take(cl_score_rx& rx, std::uint64_t now_ns, unsigned char* buf, std::size_t size, std::size_t& len) {
    if (rx.next == rx.count) {
        if (!rx.proxy.has_value()) {
            if (now_ns < rx.next_find_ns) {
                return 0;
            }
            rx.next_find_ns = now_ns + CL_SCORE_FIND_NS;
            find(rx);
            if (!rx.proxy.has_value()) {
                return 0;
            }
        }
        if (!fill(rx)) {
            rx.proxy.reset();
            return -1;
        }
    }
    while (rx.next < rx.count) {
        const Sample& sample = rx.waiting[rx.next++];
        if (sample.len > CL_SCORE_BYTES) {
            ++rx.bad;
            continue;
        }
        if (cl_late(sample.stamp_ns, now_ns) != 0) {
            ++rx.late;
            continue;
        }
        if (sample.len > size) {
            return -1;
        }
        std::memcpy(buf, sample.data.data(), sample.len);
        len = sample.len;
        return 1;
    }
    return 0;
}

}  // namespace

extern "C" {

int cl_score_init(const char* config_path) {
    try {
        struct stat about {};
        // A directory opens as a good stream and S-CORE ends the process on it; a FIFO would hold the open up.
        if (started || config_path == nullptr || stat(config_path, &about) != 0 || !S_ISREG(about.st_mode) ||
            !std::ifstream{config_path}.good()) {
            return -1;
        }
        com::runtime::InitializeRuntime(com::runtime::RuntimeConfiguration{score::filesystem::Path{config_path}});
        started = true;
        return 0;
    } catch (...) {
        return -1;
    }
}

cl_score_tx* cl_score_tx_open(const char* instance) {
    try {
        const auto specifier = specifier_of(instance);
        if (!specifier.has_value()) {
            return nullptr;
        }
        auto made = Skeleton::Create(specifier.value());
        if (!made.has_value()) {
            return nullptr;
        }
        auto tx = std::make_unique<cl_score_tx>(std::move(made).value());
        return tx->skeleton.OfferService().has_value() ? tx.release() : nullptr;
    } catch (...) {
        return nullptr;
    }
}

int cl_score_send(cl_score_tx* tx, const unsigned char* buf, size_t len, uint64_t stamp_ns) {
    try {
        if (tx == nullptr || len > CL_SCORE_BYTES || (buf == nullptr && len > 0U)) {
            return -1;
        }
        auto slot = tx->skeleton.datagram.Allocate();
        if (!slot.has_value()) {
            return -1;
        }
        Sample& sample = *slot.value().Get();
        sample.stamp_ns = stamp_ns;
        sample.len = static_cast<std::uint32_t>(len);
        sample.zero = 0U;
        if (len > 0U) {
            std::memcpy(sample.data.data(), buf, len);
        }
        return tx->skeleton.datagram.Send(std::move(slot).value()).has_value() ? 0 : -1;
    } catch (...) {
        return -1;
    }
}

void cl_score_tx_close(cl_score_tx* tx) {
    try {
        const std::unique_ptr<cl_score_tx> owned{tx};
        if (owned) {
            owned->skeleton.StopOfferService();
        }
    } catch (...) {
    }
}

cl_score_rx* cl_score_rx_open(const char* instance) {
    try {
        auto specifier = specifier_of(instance);
        return specifier.has_value() ? new cl_score_rx{std::move(specifier).value()} : nullptr;
    } catch (...) {
        return nullptr;
    }
}

int cl_score_take(cl_score_rx* rx, uint64_t now_ns, unsigned char* buf, size_t size, size_t* len) {
    try {
        return rx != nullptr && buf != nullptr && len != nullptr ? take(*rx, now_ns, buf, size, *len) : -1;
    } catch (...) {
        return -1;
    }
}

void cl_score_rx_counts(const cl_score_rx* rx, uint64_t* late, uint64_t* bad) {
    if (late != nullptr) {
        *late = rx != nullptr ? rx->late : 0U;
    }
    if (bad != nullptr) {
        *bad = rx != nullptr ? rx->bad : 0U;
    }
}

void cl_score_rx_close(cl_score_rx* rx) {
    try {
        const std::unique_ptr<cl_score_rx> owned{rx};
        if (owned && owned->proxy.has_value()) {
            owned->proxy->datagram.Unsubscribe();
        }
    } catch (...) {
    }
}

}  // extern "C"
