// fz_http.cpp -- the Display's HTTP service on its sockets: a request that arrives in parts, and what follows it.
//
// The input is a byte for the size of the parts and the request's bytes. The service runs in a thread of its own behind a Unix
// socket. The peer reads the answer to the head alone, however the bytes were cut; 431 to a head too long; nothing to one
// that never ends.
#include <algorithm>
#include <cerrno>
#include <chrono>
#include <thread>

#include <sys/eventfd.h>
#include <sys/socket.h>
#include <sys/un.h>

#include "fz.hpp"
#include "http.hpp"

using namespace sdv;

namespace {

// The fuzzer's own timer signal ends a call that waits: it is made again.
template <class Call>
ssize_t again(Call call) {
    ssize_t r;
    do r = call();
    while (r < 0 && errno == EINTR);
    return r;
}

struct Service {
    display::Site site;
    sockaddr_un at{};
    socklen_t at_size = 0;
    Service() {
        site.assets["/"] = {std::string(20000, 'p'), "text/html; charset=utf-8"};
        site.hosts = {"127.0.0.1:8088"};
        site.telemetry = [] { return std::make_pair(200, std::string("{\"seq\":1}")); };
        const std::string name = "sdv-fz-http-" + std::to_string(::getpid());
        at.sun_family = AF_UNIX;
        std::memcpy(at.sun_path + 1, name.data(), name.size());                     // an abstract name: no file is left
        at_size = static_cast<socklen_t>(offsetof(sockaddr_un, sun_path) + 1 + name.size());
        display::Listener l;
        l.fd = ::socket(AF_UNIX, SOCK_STREAM | SOCK_NONBLOCK | SOCK_CLOEXEC, 0);
        FZ_CHECK(l.fd >= 0 && ::bind(l.fd, reinterpret_cast<const sockaddr*>(&at), at_size) == 0 && ::listen(l.fd, 16) == 0);
        const int stop = ::eventfd(0, EFD_CLOEXEC);      // never written: the service ends with the process
        FZ_CHECK(stop >= 0);
        std::thread([this, l, stop] { display::serve(site, {l}, stop); }).detach();
    }
};

}  // namespace

extern "C" int LLVMFuzzerTestOneInput(const std::uint8_t* data, std::size_t size) {
    static Service& service = *new Service;              // not destroyed under its own thread
    Bytes in(data, size);
    const std::size_t step = 1 + std::size_t{in.num<std::uint8_t>()} * 16;
    const std::string text = in.rest();
    const auto start = std::chrono::steady_clock::now();
    const int fd = ::socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0);
    const timeval wait{20, 0};                           // longer than the service holds any peer
    FZ_CHECK(fd >= 0 && ::setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &wait, sizeof wait) == 0);
    FZ_CHECK(again([&] { return ::connect(fd, reinterpret_cast<const sockaddr*>(&service.at), service.at_size); }) == 0);
    for (std::size_t k = 0; k < text.size(); k += step) {
        const std::size_t n = std::min(step, text.size() - k);
        if (again([&] { return ::send(fd, text.data() + k, n, MSG_NOSIGNAL); }) != static_cast<ssize_t>(n)) break;
        if (k / step < 8) std::this_thread::yield();     // the service may read the parts one by one
    }
    ::shutdown(fd, SHUT_WR);
    std::string got;
    char buf[4096];
    ssize_t n;
    while ((n = again([&] { return ::recv(fd, buf, sizeof buf, 0); })) > 0) got.append(buf, static_cast<std::size_t>(n));
    ::close(fd);
    FZ_CHECK(n == 0);
    if (std::chrono::steady_clock::now() - start > std::chrono::seconds(2)) return 0;                  // a host that stalls: the service may have given it up
    const std::size_t end = text.find("\r\n\r\n");
    if (end != std::string::npos && end + 4 <= display::MAX_HEAD)
        FZ_CHECK(got == display::answer(service.site, text.substr(0, end + 4)));
    else if (text.size() >= display::MAX_HEAD)
        FZ_CHECK(got.compare(0, 12, "HTTP/1.1 431") == 0);
    else
        FZ_CHECK(got.empty());
    return 0;
}
