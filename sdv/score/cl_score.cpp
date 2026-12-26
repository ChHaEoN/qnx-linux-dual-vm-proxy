// cl_score.cpp -- cl_score.h over S-CORE's mw::com with the LoLa binding (sdv/score; the project's local design notes, not
// in this tree). The only file here that includes S-CORE; it is built inside S-CORE's own tree (build_score.py).
//
// Every function of the interface catches what is thrown below it, so no exception crosses into C. mw::com returns its
// errors as values; what it cannot go on from (a configuration it cannot parse) ends the process inside it.
#include "cl_score.h"

#include <dirent.h>
#include <fcntl.h>
#include <signal.h>
#include <sys/stat.h>
#include <sys/statvfs.h>
#include <time.h>
#include <unistd.h>

#include <array>
#include <cerrno>
#include <cstddef>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <fstream>
#include <map>
#include <memory>
#include <optional>
#include <string>
#include <tuple>
#include <utility>

#include "cl_late.h"
#include "score/filesystem/path.h"
#include "score/json/json_parser.h"
#include "score/mw/com/runtime.h"
#include "score/mw/com/runtime_configuration.h"
#include "score/mw/com/types.h"

namespace {

namespace com = score::mw::com;

// The event's type, in shared memory: its layout is the interface between the processes of one host.
struct Sample {
    std::uint64_t stamp_ns;
    std::uint32_t len;
    std::uint32_t layout;
    std::array<std::uint8_t, CL_SCORE_BYTES> data;
};
static_assert(sizeof(Sample) == 16U + CL_SCORE_BYTES, "the sample has no padding");

// Written into each sample and asked of each: S-CORE compares no layout, and two programs of a host may hold two builds.
// Another number for every change of Sample. Builds before this one wrote 0.
constexpr std::uint32_t kLayout{0x434C5331U};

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

// The numbers of the service, which the two configurations share. S-CORE does not compare them between two processes: an event
// with another number ends the reader's process, and too few slots leave it with nothing.
constexpr std::array<std::pair<const char*, std::int64_t>, 4U> kNumbers{
    {{"serviceId", 7190}, {"eventId", 1}, {"numberOfSampleSlots", 8}, {"maxSubscribers", 2}}};

// False when one of kNumbers stands somewhere in the configuration with another value. One that is absent is S-CORE's to judge.
bool fits(const score::json::Any& any) {
    if (const auto list = any.As<score::json::List>(); list.has_value()) {
        for (const auto& item : list.value().get()) {
            if (!fits(item)) {
                return false;
            }
        }
    }
    const auto object = any.As<score::json::Object>();
    if (!object.has_value()) {
        return true;
    }
    const score::json::Object& members = object.value().get();
    for (const auto& number : kNumbers) {
        const auto at = members.find(std::string_view{number.first});
        if (at != members.end()) {
            const auto value = at->second.As<std::int64_t>();
            if (value.has_value() && value.value() != number.second) {
                std::fprintf(stderr, "libcl_score: the configuration's %s is %lld: %lld is asked for\n", number.first,
                             static_cast<long long>(value.value()), static_cast<long long>(number.second));
                return false;
            }
        }
    }
    for (const auto& member : members) {
        if (!fits(member.second)) {
            return false;
        }
    }
    return true;
}

// Where LoLa keeps its files. A name of this service holds kService: service 7190, then the instance's five digits.
#if defined(__QNX__)
constexpr const char* kGuardDir{"/dev/shmem"};
constexpr const char* kShmDir{"/dev/shmem"};
constexpr const char* kMarkerDir{"/tmp_discovery/mw_com_lola/partial_restart"};
#else
constexpr const char* kGuardDir{"/tmp"};
constexpr const char* kShmDir{"/dev/shm"};
constexpr const char* kMarkerDir{"/tmp/mw_com_lola/partial_restart"};
#endif
constexpr const char* kService{"-0000000000007190-"};

// Calls each(path, name, what lstat says) for every entry of dir whose name holds kService.
template <typename Each>
void entries(const char* dir, Each each) {
    const std::unique_ptr<DIR, int (*)(DIR*)> open{opendir(dir), closedir};
    if (!open) {
        return;
    }
    while (const dirent* const entry = readdir(open.get())) {
        const std::string name{entry->d_name};
        const std::string path{std::string{dir} + "/" + name};
        struct stat about {};
        if (name.find(kService) != std::string::npos && lstat(path.c_str(), &about) == 0) {
            each(path, name, about);
        }
    }
}

// THE GUARD FILES. Each open of LoLa's shared memory makes a file <name>_lock, holds it open, and removes it (baselibs' LockFile).
// A process that is killed in between leaves it, and then every later open waits 500 ms and ends its own process. So nothing here
// opens shared memory while an entry of such a name stands, whatever it is, and one that was left is removed: a regular file
// of our own user that stood unchanged for kGuardNs, and that no process holds.
constexpr std::uint64_t kGuardNs{1000000000U};  // design value: twice upstream's own wait

using GuardKey = std::tuple<std::string, std::uint64_t, std::int64_t, std::int64_t>;  // name, inode, its change time
using Guards = std::map<GuardKey, std::uint64_t>;                                    // and when it was first seen
enum class Way { kClear, kWait, kBlocked };                                          // kBlocked: for kGuardNs or longer

// Removes the guard file at path unless a process has it open. kClear: it is gone, by us or by another process of ours that
// was at it too. kWait: another one has it in hand now, or the name holds a new file already.
Way remove_left(const std::string& path, const struct stat& about) {
#if defined(__linux__)
    // The kernel grants a write lease only on a file that nobody else has open, so a process that is stopped or slow inside its
    // open keeps its guard. While the lease is ours, another process of this kind cannot look (O_NONBLOCK) nor remove.
    // SIGURG, which does nothing, is what such a look sends us: the default, SIGIO, would end the process.
    const int fd = open(path.c_str(), O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC);
    if (fd < 0) {
        return errno == ENOENT ? Way::kClear : errno == EWOULDBLOCK ? Way::kWait : Way::kBlocked;
    }
    struct stat held {};
    Way way = Way::kBlocked;
    if (fstat(fd, &held) == 0 && (held.st_dev != about.st_dev || held.st_ino != about.st_ino)) {
        way = Way::kWait;
    } else if (fcntl(fd, F_SETSIG, SIGURG) == 0 && fcntl(fd, F_SETLEASE, F_WRLCK) == 0 &&
               (unlink(path.c_str()) == 0 || errno == ENOENT)) {
        way = Way::kClear;
    }
    (void)close(fd);
    return way;
#else
    // QNX has no such question. See the README for what a stopped owner means there.
    (void)about;
    return unlink(path.c_str()) == 0 || errno == ENOENT ? Way::kClear : Way::kBlocked;
#endif
}

// One look at the guard files at now_ns, with what the looks before it saw.
Way look(Guards& seen, std::uint64_t now_ns) {
    Guards next;
    bool blocked = false;
    entries(kGuardDir, [&](const std::string& path, const std::string& name, const struct stat& about) {
        if (name.compare(0U, 5U, "lola-") != 0 || name.compare(name.size() - 5U, 5U, "_lock") != 0) {
            return;
        }
        const GuardKey key{name, static_cast<std::uint64_t>(about.st_ino), static_cast<std::int64_t>(about.st_ctim.tv_sec),
                           static_cast<std::int64_t>(about.st_ctim.tv_nsec)};
        const auto known = seen.find(key);
        const std::uint64_t first = known != seen.end() ? known->second : now_ns;
        const bool old = now_ns > first && now_ns - first >= kGuardNs;
        Way way = old ? Way::kBlocked : Way::kWait;
        if (old && S_ISREG(about.st_mode) && about.st_uid == geteuid()) {
            way = remove_left(path, about);
        }
        if (way == Way::kClear) {
            return;
        }
        blocked = blocked || way == Way::kBlocked;
        next.emplace(key, first);
    });
    seen = std::move(next);
    return seen.empty() ? Way::kClear : blocked ? Way::kBlocked : Way::kWait;
}

// 0 when the way is clear, else the errno of a refusal. Looks again each kLookNs while a guard file stands, for half as long
// again as kGuardNs: two processes that try to remove one file in the same instant may both fail, and the next look settles it.
int clear_way() {
    constexpr std::uint64_t kLookNs{100000000U};
    const struct timespec pause {
        0, static_cast<long>(kLookNs)
    };
    Guards guards;
    for (std::uint64_t waited = 0U; look(guards, waited) != Way::kClear; waited += kLookNs) {
        if (waited >= kGuardNs + kGuardNs / 2U) {
            return EAGAIN;
        }
        if (nanosleep(&pause, nullptr) != 0) {
            return EINTR;  // not the whole wait, so nothing is judged by it
        }
    }
    return 0;
}

// False when shared memory has no room for the instance: the first write to such a page would end the process (SIGBUS). What
// this service has there already is used again. On QNX the size is taken when the object is made, and refused there.
bool has_room() {
#if defined(__linux__)
    const std::uint64_t needed = 4U * static_cast<std::uint64_t>(sysconf(_SC_PAGESIZE));  // the instance's two files, 8 slots
    struct statvfs fs {};
    if (statvfs(kShmDir, &fs) != 0 || fs.f_blocks == 0U) {  // no blocks: a file system without a bound
        return true;
    }
    std::uint64_t room = static_cast<std::uint64_t>(fs.f_bavail) * fs.f_frsize;
    entries(kShmDir, [&room](const std::string&, const std::string&, const struct stat& about) {
        room += static_cast<std::uint64_t>(about.st_blocks) * 512U;
    });
    return room >= needed;
#else
    return true;
#endif
}

// True when a file of this service belongs to another user, which is one reason for S-CORE to refuse an offer.
bool others_files() {
    bool found = false;
    for (const char* const dir : {kMarkerDir, kShmDir, kGuardDir}) {
        entries(dir, [&found](const std::string&, const std::string&, const struct stat& about) {
            found = found || about.st_uid != geteuid();
        });
    }
    return found;
}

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
    Guards guards{};
    std::uint64_t late{0U};
    std::uint64_t bad{0U};
    bool told{false};  // of a sample of another layout
    // The samples copied out of shared memory and not yet handed out, oldest first: waiting[next] to waiting[count - 1].
    std::array<Sample, kReaderSamples> waiting{};
    std::size_t next{0U};
    std::size_t count{0U};
};

namespace {

// One look for the provider, and the subscription. Once there is one, the proxy finds a provider that restarts itself.
// False when there is a provider and it cannot be read: S-CORE refuses, or a guard file stands that is not ours to remove.
bool find(cl_score_rx& rx, std::uint64_t now_ns) {
    const auto found = Proxy::FindService(rx.specifier);
    if (!found.has_value() || found.value().empty()) {
        return true;
    }
    const Way way = look(rx.guards, now_ns);
    if (way != Way::kClear) {
        return way == Way::kWait;  // the next look judges it
    }
    auto made = Proxy::Create(found.value().front());
    if (!made.has_value()) {
        return false;
    }
    rx.proxy.emplace(std::move(made).value());
    if (!rx.proxy->datagram.Subscribe(kReaderSamples).has_value()) {
        rx.proxy.reset();
        return false;
    }
    return true;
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
            const bool good = find(rx, now_ns);
            if (!rx.proxy.has_value()) {
                return good ? 0 : -1;
            }
        }
        if (!fill(rx)) {
            rx.proxy.reset();
            return -1;
        }
    }
    while (rx.next < rx.count) {
        const Sample& sample = rx.waiting[rx.next++];
        if (sample.layout != kLayout && !rx.told) {
            rx.told = true;
            std::fprintf(stderr, "libcl_score: a sample of layout %08lx, and this build reads %08lx: it and all like it are bad\n",
                         static_cast<unsigned long>(sample.layout), static_cast<unsigned long>(kLayout));
        }
        if (sample.layout != kLayout || sample.len > CL_SCORE_BYTES) {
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

// The offer, or nothing with the reason in why.
std::unique_ptr<cl_score_tx> offer(const char* instance, int& why) {
    const auto specifier = specifier_of(instance);
    why = !specifier.has_value() ? ENOENT : has_room() ? clear_way() : ENOSPC;
    if (why != 0) {
        return nullptr;
    }
    auto made = Skeleton::Create(specifier.value());
    if (made.has_value()) {
        auto tx = std::make_unique<cl_score_tx>(std::move(made).value());
        if (tx->skeleton.OfferService().has_value()) {
            return tx;
        }
    }
    why = others_files() ? EACCES : EBUSY;
    return nullptr;
}

}  // namespace

extern "C" {

int cl_score_init(const char* config_path) {
    try {
        errno = 0;
        struct stat about {};
        // A directory opens as a good stream and S-CORE ends the process on it; a FIFO would hold the open up.
        if (started || config_path == nullptr || stat(config_path, &about) != 0 || !S_ISREG(about.st_mode) ||
            !std::ifstream{config_path}.good()) {
            return -1;
        }
        // A file that is no JSON goes on to S-CORE, which refuses it in its own way.
        const auto parsed = score::json::JsonParser{}.FromFile(config_path);
        if (parsed.has_value() && !fits(parsed.value())) {
            errno = EDOM;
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
    int why = EBUSY;
    cl_score_tx* tx = nullptr;
    try {
        tx = offer(instance, why).release();
    } catch (...) {
    }
    if (tx == nullptr) {
        errno = why;
    }
    return tx;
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
        sample.layout = kLayout;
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
