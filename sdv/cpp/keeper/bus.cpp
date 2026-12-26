// bus.cpp -- see bus.hpp.
#include "bus.hpp"

#include <algorithm>
#include <cerrno>
#include <csignal>
#include <cstring>
#include <ctime>

#include <linux/can.h>
#include <linux/can/raw.h>
#include <net/if.h>
#include <poll.h>
#include <sys/socket.h>
#include <sys/uio.h>
#include <unistd.h>

#include "sdvcpp/clock.hpp"

namespace sdv {
namespace keeper {

namespace {
constexpr int READ_MAX = 4096;                              // frames of one look; more of them count at the next
constexpr int LOOK_MS = 100;                                // the longest wait for a frame, and between two tries to open the interface
}  // namespace

Bus::~Bus() {
    end_ = true;
    if (thread_.joinable()) thread_.join();
    shut();
}

void Bus::begin() {
    look();
    sigset_t all, before;                                   // the signals are the main thread's
    sigfillset(&all);
    pthread_sigmask(SIG_SETMASK, &all, &before);
    thread_ = std::thread([this] {
        while (!end_) {
            pollfd p{held([this] { return fd_; }), POLLIN, 0};          // this thread alone opens and closes it; poll waits with none
            ::poll(&p, 1, LOOK_MS);
            const std::lock_guard<std::mutex> l(mutex_);
            look();
        }
    });
    pthread_sigmask(SIG_SETMASK, &before, nullptr);
}

bool Bus::open() {
    const unsigned index = if_nametoindex(can_.c_str());
    if (index == 0) return false;                           // index 0 would bind to every CAN interface
    // every form of the DBC's two frames, since the CAN provider takes every form too
    const can_filter filters[] = {{0x100, CAN_SFF_MASK}, {0x101, CAN_SFF_MASK}};
    const int on = 1;
    sockaddr_can addr{};
    addr.can_family = AF_CAN;
    addr.can_ifindex = static_cast<int>(index);
    fd_ = socket(AF_CAN, SOCK_RAW | SOCK_CLOEXEC | SOCK_NONBLOCK, CAN_RAW);
    if (fd_ >= 0 && setsockopt(fd_, SOL_CAN_RAW, CAN_RAW_FILTER, filters, sizeof filters) == 0 &&
        setsockopt(fd_, SOL_SOCKET, SO_TIMESTAMPNS, &on, sizeof on) == 0 && setsockopt(fd_, SOL_SOCKET, SO_RXQ_OVFL, &on, sizeof on) == 0 &&
        bind(fd_, reinterpret_cast<const sockaddr*>(&addr), sizeof addr) == 0)
        return true;
    shut();
    return false;
}

void Bus::shut() {
    if (fd_ >= 0) close(fd_);
    fd_ = -1;
}

void Bus::count_anew() {
    even_ = false;
    seen_ = 0;
    since_ = last_;
}

void Bus::pass(std::int64_t at) {
    waiting_ = std::max(0.0, waiting_ - static_cast<double>(at - last_) * FOLLOWS / 1e9);
    last_ = at;
}

void Bus::came(std::int64_t at) {
    pass(at);
    waiting_ = std::min(HELD_MAX, waiting_ + 1);
    over_ = over_ || waiting_ > WAITING_MAX;
    seen_ = std::min(seen_ + 1, 1 << 30);
}

void Bus::look() {
    if (fd_ < 0) {
        if (!open()) return;
        opened_ = last_ = clock::mono_ns();
        waiting_ = 0;
        lost_ = 0;
        count_anew();
    }
    for (int k = 0; k < READ_MAX; ++k) {
        can_frame f{};
        iovec iov{&f, sizeof f};
        alignas(cmsghdr) char control[CMSG_SPACE(sizeof(timespec)) + CMSG_SPACE(sizeof(std::uint32_t))];
        msghdr msg{};
        msg.msg_iov = &iov;
        msg.msg_iovlen = 1;
        msg.msg_control = control;
        msg.msg_controllen = sizeof control;
        if (recvmsg(fd_, &msg, 0) < 0) {
            if (errno == EINTR) continue;
            if (errno != EAGAIN && errno != EWOULDBLOCK) shut();      // the kernel says once that the interface went down or was removed
            break;
        }
        const std::int64_t now = clock::mono_ns(), wall = clock::wall_ns();
        std::int64_t at = now;
        std::uint32_t lost = lost_;
        for (cmsghdr* c = CMSG_FIRSTHDR(&msg); c != nullptr; c = CMSG_NXTHDR(&msg, c)) {
            if (c->cmsg_level != SOL_SOCKET) continue;
            timespec t{};
            if (c->cmsg_type == SCM_TIMESTAMPNS && c->cmsg_len == CMSG_LEN(sizeof t)) {
                std::memcpy(&t, CMSG_DATA(c), sizeof t);
                at = now - (wall - (static_cast<std::int64_t>(t.tv_sec) * 1'000'000'000 + t.tv_nsec));
            } else if (c->cmsg_type == SO_RXQ_OVFL && c->cmsg_len == CMSG_LEN(sizeof lost)) {
                std::memcpy(&lost, CMSG_DATA(c), sizeof lost);
            }
        }
        came(std::clamp(at, last_, std::max(last_, now)));          // whatever the wall clock was set to
        if (lost != lost_) {                                // when they came is not known: a part of them may have come at once
            lost_ = lost;
            waiting_ = HELD_MAX;
            over_ = true;
        }
    }
    const std::int64_t now = std::max(last_, clock::mono_ns());
    pass(now);
    if (now - since_ >= EVEN_NS) {
        const bool even = seen_ <= static_cast<double>(now - since_) * FOLLOWS / 1e9 + EVEN_SLACK;
        count_anew();
        even_ = even;
    }
}

}  // namespace keeper
}  // namespace sdv
