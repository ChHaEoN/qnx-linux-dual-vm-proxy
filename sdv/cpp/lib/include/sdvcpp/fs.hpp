// fs.hpp -- the guarded read, the non-blocking lock and the JSONL log (sdv/cpp, sdvcpp; the cpp-rewrite plan's CPP-0).
//
// read_regular opens with O_NOFOLLOW (a link at the path is refused, never followed) and O_NONBLOCK (a FIFO cannot hold
// the open), takes the file only when fstat says S_ISREG on that descriptor, and bounds what it reads. Link::Follow drops
// only O_NOFOLLOW, for a read whose Python reference follows a link (vhal's listeners under /proc): the target must still
// be a regular file within the bound. Lock::take is flock(LOCK_EX | LOCK_NB) on a file opened O_RDWR | O_CREAT |
// O_NOFOLLOW, mode 0600: it creates a missing lock file and needs write access to it (ota_lite's scenario lock is opened
// O_RDONLY and never created: a package that takes that lock needs a read-only, no-create mode added here first); a lock
// another holder has is "held" at once, never waited for. append_jsonl writes one compact JSON line (json.dumps(rec,
// sort_keys=True, separators=(",", ":")) + "\n") with one write(2) to a file opened O_APPEND | O_NOFOLLOW, created 0600;
// its open has no O_NONBLOCK and no S_ISREG check, so a FIFO at the log path holds the caller in open(2) until a reader
// opens it, as Python's open(path, "a") does: a log path is the component's own, never one another user can place.
// Every descriptor is close-on-exec.
#ifndef SDVCPP_FS_HPP
#define SDVCPP_FS_HPP

#include <cstddef>
#include <string>

#include "sdvcpp/json.hpp"

namespace sdv {
namespace fs {

enum class ReadError { None, Missing, Link, NotRegular, TooLarge, Io };
const char* read_error_name(ReadError e);                // "missing", "link", "not-regular", "too-large", "io"

enum class Link { Refuse, Follow };
ReadError read_regular(const std::string& path, std::size_t max_bytes, std::string& out, Link link = Link::Refuse);

class Lock {
public:
    enum class Got { Taken, Held, Link, Error };
    Lock() = default;
    Lock(const Lock&) = delete;
    Lock& operator=(const Lock&) = delete;
    ~Lock();
    Got take(const std::string& path);                   // non-blocking; Taken keeps the lock until release() or the end
    void release();
    bool held() const { return fd_ >= 0; }

private:
    int fd_ = -1;
};

// false with a reason ("link", "io") when the line was not written whole
bool append_jsonl(const std::string& path, const json::Value& record, std::string& err);

}  // namespace fs
}  // namespace sdv

#endif
