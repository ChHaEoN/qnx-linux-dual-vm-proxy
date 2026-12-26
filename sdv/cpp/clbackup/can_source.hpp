// can_source.hpp -- the backup sender's CAN socket (sdv/cpp/clbackup): one raw SocketCAN socket on one interface, read only.
//
// The kernel hands over the two data frames of clbackup_core.hpp and no other (CAN_RAW_FILTER), each with its receive time
// (SO_TIMESTAMPNS). Nothing is ever sent on the socket. No name is printed here.
#ifndef CLBACKUP_CAN_SOURCE_HPP
#define CLBACKUP_CAN_SOURCE_HPP

#include <string>

#include "clbackup_core.hpp"

namespace sdv {
namespace clbackup {

class CanSource {
public:
    enum class Read { Got, Empty, Failed };

    CanSource() = default;
    ~CanSource() { shut(); }
    CanSource(const CanSource&) = delete;
    CanSource& operator=(const CanSource&) = delete;

    // Open the socket on ifname. False with the reason when there is no such CAN interface or no socket.
    bool open(const std::string& ifname, std::string& why);

    // The next frame waiting, without waiting. Failed, with the reason, once the interface is down or away.
    Read read(Frame& out, std::string& why);

    // Close it: a socket whose interface went away hears nothing more, also when one of that name is back.
    void shut();
    bool is_open() const { return fd_ >= 0; }

    int fd() const { return fd_; }

private:
    int fd_ = -1;
};

}  // namespace clbackup
}  // namespace sdv

#endif
