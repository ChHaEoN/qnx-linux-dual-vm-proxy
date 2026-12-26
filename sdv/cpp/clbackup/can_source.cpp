// can_source.cpp -- the backup sender's CAN socket (sdv/cpp/clbackup). See can_source.hpp.
#include "can_source.hpp"

#include <cerrno>
#include <cstring>
#include <ctime>

#include <linux/can.h>
#include <linux/can/raw.h>
#include <net/if.h>
#include <sys/socket.h>
#include <sys/uio.h>
#include <unistd.h>

namespace sdv {
namespace clbackup {

namespace {

// The kernel's flag bits stand in the id, so the core sees an extended or a remote frame as what it is.
constexpr canid_t EXACT = CAN_SFF_MASK | CAN_EFF_FLAG | CAN_RTR_FLAG;

std::string reason(int err) {
    if (err == ENODEV || err == ENXIO || err == ENETDOWN) return "the CAN interface is missing, down or no CAN interface";
    return std::string("the CAN socket failed: ") + std::strerror(err);
}

}  // namespace

void CanSource::shut() {
    if (fd_ >= 0) close(fd_);
    fd_ = -1;
}

bool CanSource::open(const std::string& ifname, std::string& why) {
    const unsigned index = if_nametoindex(ifname.c_str());
    if (index == 0) {                                     // index 0 would bind to every CAN interface
        why = reason(errno);
        return false;
    }
    const can_filter filters[] = {{SPEED_ID, EXACT}, {GEAR_ID, EXACT}};
    const int on = 1;
    sockaddr_can addr{};
    addr.can_family = AF_CAN;
    addr.can_ifindex = static_cast<int>(index);
    fd_ = socket(AF_CAN, SOCK_RAW | SOCK_CLOEXEC | SOCK_NONBLOCK, CAN_RAW);
    // the filter and the stamps before bind: no frame is queued without them
    if (fd_ < 0 || setsockopt(fd_, SOL_CAN_RAW, CAN_RAW_FILTER, filters, sizeof filters) != 0 ||
        setsockopt(fd_, SOL_SOCKET, SO_TIMESTAMPNS, &on, sizeof on) != 0 ||
        bind(fd_, reinterpret_cast<const sockaddr*>(&addr), sizeof addr) != 0) {
        why = reason(errno);
        shut();
        return false;
    }
    return true;
}

CanSource::Read CanSource::read(Frame& out, std::string& why) {
    can_frame f{};
    iovec iov{&f, sizeof f};
    alignas(cmsghdr) char control[CMSG_SPACE(sizeof(timespec))];
    msghdr msg{};
    msg.msg_iov = &iov;
    msg.msg_iovlen = 1;
    msg.msg_control = control;
    msg.msg_controllen = sizeof control;
    const ssize_t n = recvmsg(fd_, &msg, 0);
    if (n < 0) {
        if (errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR) return Read::Empty;
        why = reason(errno);
        return Read::Failed;
    }
    out = Frame();
    if (static_cast<std::size_t>(n) == sizeof f && f.len <= CAN_LENGTH) {
        out.id = f.can_id;
        out.len = f.len;
        std::memcpy(out.data, f.data, sizeof out.data);
    }
    for (cmsghdr* c = CMSG_FIRSTHDR(&msg); c != nullptr; c = CMSG_NXTHDR(&msg, c)) {
        if (c->cmsg_level != SOL_SOCKET || c->cmsg_type != SCM_TIMESTAMPNS || c->cmsg_len != CMSG_LEN(sizeof(timespec))) continue;
        timespec ts{};
        std::memcpy(&ts, CMSG_DATA(c), sizeof ts);
        out.stamp_wall_ns = static_cast<std::int64_t>(ts.tv_sec) * 1000000000 + ts.tv_nsec;
    }
    return Read::Got;
}

}  // namespace clbackup
}  // namespace sdv
