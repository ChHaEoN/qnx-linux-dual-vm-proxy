// fz.hpp -- what the fuzz targets share (sdv/fuzz): a reader of the input's bytes, a check that ends the
// program and the input as a file.
#ifndef SDV_FUZZ_FZ_HPP
#define SDV_FUZZ_FZ_HPP

#include <algorithm>
#include <cstddef>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>

#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>

extern "C" int LLVMFuzzerTestOneInput(const std::uint8_t* data, std::size_t size);

// A rule that must hold for every input: abort() is what libFuzzer and the replay driver both report.
#define FZ_CHECK(x)                                                                     \
    do {                                                                                \
        if (!(x)) {                                                                     \
            std::fprintf(stderr, "FZ_CHECK failed: %s:%d: %s\n", __FILE__, __LINE__, #x); \
            std::abort();                                                               \
        }                                                                               \
    } while (0)

// The input as numbers and parts; past its end every byte is 0 and every part is empty.
class Bytes {
public:
    Bytes(const std::uint8_t* p, std::size_t n) : p_(p), n_(n) {}
    std::size_t left() const { return n_; }
    template <typename T>
    T num() {
        T v{};
        const std::size_t k = std::min(sizeof v, n_);
        if (k != 0) std::memcpy(&v, p_, k);
        skip(k);
        return v;
    }
    std::string part(std::size_t most) {
        const std::size_t k = std::min(most, n_);
        std::string s(reinterpret_cast<const char*>(p_), k);
        skip(k);
        return s;
    }
    std::string rest() { return part(n_); }

private:
    void skip(std::size_t k) { p_ += k; n_ -= k; }
    const std::uint8_t* p_;
    std::size_t n_;
};

// One of the program's own streams to nowhere while this lives: 1 for what the code under test says, 2 for its refusals.
class Quiet {
public:
    explicit Quiet(int fd) : fd_(fd), held_(::dup(fd)) {
        std::fflush(nullptr);
        const int none = ::open("/dev/null", O_WRONLY | O_CLOEXEC);
        FZ_CHECK(held_ >= 0 && none >= 0 && ::dup2(none, fd_) == fd_);
        ::close(none);
    }
    ~Quiet() {
        std::fflush(nullptr);
        ::dup2(held_, fd_);
        ::close(held_);
    }
    Quiet(const Quiet&) = delete;
    Quiet& operator=(const Quiet&) = delete;

private:
    const int fd_, held_;
};

// A folder of this process's own in memory, made: the one for all, or `name` in it.
inline std::string folder(const std::string& name = "") {
    const std::string all = "/dev/shm/sdv-fuzz-" + std::to_string(::getpid()), d = name.empty() ? all : all + "/" + name;
    ::mkdir(all.c_str(), 0700);
    ::mkdir(d.c_str(), 0700);
    return d;
}

inline void write_file(const std::string& path, const std::string& text) {
    const int fd = ::open(path.c_str(), O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC, 0600);
    FZ_CHECK(fd >= 0 && ::write(fd, text.data(), text.size()) == static_cast<ssize_t>(text.size()));
    ::close(fd);
}

// The input as a file of this process's own, for the readers that open files by name: the directory; the file is net/tcp.
inline const std::string& file_of(const std::string& text) {
    static const std::string net = folder("net"), dir = folder();
    write_file(net + "/tcp", text);
    return dir;
}

#endif
