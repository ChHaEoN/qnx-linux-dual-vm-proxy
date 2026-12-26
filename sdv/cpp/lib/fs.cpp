// fs.cpp -- the guarded read, the non-blocking lock and the JSONL log (sdv/cpp, sdvcpp). See fs.hpp.
#include "sdvcpp/fs.hpp"

#include <cerrno>
#include <fcntl.h>
#include <sys/file.h>
#include <sys/stat.h>
#include <unistd.h>

namespace sdv {
namespace fs {

const char* read_error_name(ReadError e) {
    switch (e) {
        case ReadError::None: return "none";
        case ReadError::Missing: return "missing";
        case ReadError::Link: return "link";
        case ReadError::NotRegular: return "not-regular";
        case ReadError::TooLarge: return "too-large";
        case ReadError::Io: return "io";
    }
    return "io";
}

ReadError read_regular(const std::string& path, std::size_t max_bytes, std::string& out, Link link) {
    out.clear();
    int flags = O_RDONLY | O_NONBLOCK | O_CLOEXEC;
    if (link == Link::Refuse) flags |= O_NOFOLLOW;
    int fd = ::open(path.c_str(), flags);
    if (fd < 0) {
        if (errno == ELOOP) return ReadError::Link;
        if (errno == ENOENT || errno == ENOTDIR) return ReadError::Missing;
        return ReadError::Io;
    }
    struct stat st {};
    if (fstat(fd, &st) != 0) { ::close(fd); return ReadError::Io; }
    if (!S_ISREG(st.st_mode)) { ::close(fd); return ReadError::NotRegular; }
    if (static_cast<unsigned long long>(st.st_size) > max_bytes) { ::close(fd); return ReadError::TooLarge; }
    char buf[65536];
    while (true) {
        ssize_t n = ::read(fd, buf, sizeof buf);
        if (n < 0) {
            if (errno == EINTR) continue;
            ::close(fd);
            out.clear();
            return ReadError::Io;
        }
        if (n == 0) break;
        out.append(buf, static_cast<std::size_t>(n));
        if (out.size() > max_bytes) { ::close(fd); out.clear(); return ReadError::TooLarge; }    // it grew while read
    }
    ::close(fd);
    return ReadError::None;
}

Lock::~Lock() { release(); }

void Lock::release() {
    if (fd_ >= 0) ::close(fd_);                           // closing the descriptor drops the flock
    fd_ = -1;
}

Lock::Got Lock::take(const std::string& path) {
    release();
    int fd = ::open(path.c_str(), O_RDWR | O_CREAT | O_NOFOLLOW | O_CLOEXEC, 0600);
    if (fd < 0) return errno == ELOOP ? Got::Link : Got::Error;
    while (flock(fd, LOCK_EX | LOCK_NB) != 0) {
        if (errno == EINTR) continue;
        int e = errno;
        ::close(fd);
        return e == EWOULDBLOCK ? Got::Held : Got::Error;
    }
    fd_ = fd;
    return Got::Taken;
}

bool append_jsonl(const std::string& path, const json::Value& record, std::string& err) {
    std::string line = json::dump(record, true) + "\n";
    int fd = ::open(path.c_str(), O_WRONLY | O_APPEND | O_CREAT | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC, 0600);
    if (fd < 0) {
        err = errno == ELOOP ? "link" : "io";
        return false;
    }
    struct stat st {};
    if (::fstat(fd, &st) != 0 || !S_ISREG(st.st_mode)) {
        ::close(fd);
        err = "io";
        return false;
    }
    ssize_t w;
    do {
        w = ::write(fd, line.data(), line.size());
    } while (w < 0 && errno == EINTR);
    ::close(fd);
    if (w != static_cast<ssize_t>(line.size())) {
        err = "io";
        return false;
    }
    return true;
}

}  // namespace fs
}  // namespace sdv
