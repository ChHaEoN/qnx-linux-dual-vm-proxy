// cl_sign.cpp -- cl-sign: says to the Orin that this board runs and whether its cluster posts pictures (cl_sign.h).
//
//     cl-sign --ends FILE [--port PORT]
//
// FILE is the two addresses sdv-host.sh writes (../score/cl_ends.h): this host's, which it sends from, and the Orin's, the only one
// it sends to. PORT is another one of the receiver's, for a test.
//
// IT ONLY SENDS. The socket is never read, no port of its own is agreed, and there is no command, file or signal from outside that
// it takes: nothing the Orin or another device sends is looked at. It writes nothing on the host.
//
// It is a process beside the cluster and not a part of it, so that a cluster that has stopped is told from a board that is gone.
// A datagram that cannot be sent is lost, and the next one is tried. It ends on a signal; 1 when FILE or the socket fails, 2 for a
// refused argument. Lines go to stderr and hold no address. POSIX, C++17, no exceptions needed.
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <ctime>

#include <arpa/inet.h>
#include <netinet/in.h>
#include <sys/socket.h>
#include <unistd.h>

#include "../score/cl_ends.h"
extern "C" {
#include "cl_layer.h"
}
#include "cl_sign.h"

namespace {

int say(int status, const char* line) {
    std::fprintf(stderr, "cl-sign: %s\n", line);
    return status;
}

// The cluster's own rule (cl_app.c): an IPv4 literal in loopback or RFC 1918.
bool address(const char* text, int port, sockaddr_in* out) {
    std::memset(out, 0, sizeof *out);
    out->sin_family = AF_INET;
    out->sin_port = htons(static_cast<std::uint16_t>(port));
    if (inet_pton(AF_INET, text, &out->sin_addr) != 1) return false;
    const std::uint32_t a = ntohl(out->sin_addr.s_addr);
    return (a >> 24) == 127 || (a >> 24) == 10 || (a >> 20) == 0xAC1 || (a >> 16) == 0xC0A8;
}

// Whether the cluster's count has moved since the call before. The first count read proves nothing: it may be an ended process's.
class Count {
public:
    bool moved() {
        if (word_ == nullptr) word_ = cl_layer_find(CL_SIGN_NAME, &fd_);
        const bool there = word_ != nullptr && cl_layer_there(fd_);
        const std::uint32_t now = there ? cl_layer_load(word_) : 0;
        const bool moved = there && seen_ && now != last_;
        seen_ = there;
        last_ = now;
        return moved;
    }

private:
    const volatile std::uint32_t* word_ = nullptr;
    int fd_ = -1;
    bool seen_ = false;
    std::uint32_t last_ = 0;
};

}  // namespace

int main(int argc, char** argv) {
    const char* file = nullptr;
    long port = CL_SIGN_PORT;
    for (int k = 1; k < argc; k += 2) {
        char* end = nullptr;
        if (k + 1 < argc && std::strcmp(argv[k], "--ends") == 0) {
            file = argv[k + 1];
        } else if (k + 1 < argc && std::strcmp(argv[k], "--port") == 0) {
            port = std::strtol(argv[k + 1], &end, 10);
            if (end == argv[k + 1] || *end != '\0' || port < 1 || port > 65535) return say(2, "--port must be 1..65535");
        } else {
            return say(2, "usage: cl-sign --ends FILE [--port PORT]");
        }
    }
    if (file == nullptr) return say(2, "usage: cl-sign --ends FILE [--port PORT]");
    cl_ends ends;
    sockaddr_in here, orin;
    if (cl_ends_read(file, &ends) != 0 || !address(ends.host, 0, &here) || !address(ends.peer, static_cast<int>(port), &orin))
        return say(1, CL_ENDS_REFUSED);
    const int fd = ::socket(AF_INET, SOCK_DGRAM, 0);
    if (fd < 0 || ::bind(fd, reinterpret_cast<const sockaddr*>(&here), sizeof here) != 0 ||
        ::connect(fd, reinterpret_cast<const sockaddr*>(&orin), sizeof orin) != 0)
        return say(1, "no socket from this host's address to the Orin's");
    say(0, "sends");
    Count count;
    for (;;) {
        unsigned char d[CL_SIGN_BYTES] = {0};
        std::memcpy(d, CL_SIGN_MAGIC, 4);
        d[4] = count.moved() ? 1 : 0;
        (void)::send(fd, d, sizeof d, 0);
        const timespec pause = {CL_SIGN_PERIOD_MS / 1000, (CL_SIGN_PERIOD_MS % 1000) * 1000000L};
        (void)nanosleep(&pause, nullptr);
    }
}
