// link.cpp -- see link.hpp.
#include "link.hpp"

#include <arpa/inet.h>
#include <netinet/in.h>
#include <sys/socket.h>
#include <unistd.h>

#include <cerrno>
#include <cstdio>
#include <stdexcept>

#include <openssl/err.h>
#include <openssl/pem.h>
#include <openssl/x509v3.h>

namespace sdv {
namespace keeper {

namespace {

constexpr std::int64_t PING_NS = 200000000;                 // design: five looks in the second after which it counts as standing
constexpr std::size_t FRAME_MAX = 16384;                    // HTTP/2's own bound, which this side does not raise (RFC 9113, 4.2)
constexpr unsigned char SETTINGS = 4, PING = 6, GOAWAY = 7, ACK = 1;

std::string frame(unsigned char type, unsigned char flags, const std::string& payload) {
    std::string f(9, '\0');
    f[2] = static_cast<char>(payload.size());
    f[3] = static_cast<char>(type);
    f[4] = static_cast<char>(flags);
    return f + payload;
}

}  // namespace

Link::Link(int port, const std::string& cert_file) : port_(port) {
    if (cert_file.empty()) return;
    std::unique_ptr<std::FILE, int (*)(std::FILE*)> f(std::fopen(cert_file.c_str(), "re"), std::fclose);
    std::unique_ptr<X509, void (*)(X509*)> cert(f ? PEM_read_X509(f.get(), nullptr, nullptr, nullptr) : nullptr, X509_free);
    context_.reset(SSL_CTX_new(TLS_client_method()));
    if (!cert || !context_ || SSL_CTX_set_min_proto_version(context_.get(), TLS1_2_VERSION) != 1 ||
        X509_STORE_add_cert(SSL_CTX_get_cert_store(context_.get()), cert.get()) != 1 ||
        X509_STORE_set_flags(SSL_CTX_get_cert_store(context_.get()), X509_V_FLAG_PARTIAL_CHAIN) != 1)
        throw std::runtime_error("the databroker's certificate cannot be used");
    SSL_CTX_set_verify(context_.get(), SSL_VERIFY_PEER, nullptr);
}

void Link::close() {
    if (fd_ >= 0) ::close(fd_);
    fd_ = -1;
    tls_.reset();
    in_.clear();
    waits_.clear();
    answered_ = asked_ = 0;
}

void Link::connect() {
    fd_ = ::socket(AF_INET, SOCK_STREAM | SOCK_CLOEXEC | SOCK_NONBLOCK, 0);
    if (fd_ < 0) return;
    sockaddr_in to{};
    to.sin_family = AF_INET;
    to.sin_port = htons(static_cast<std::uint16_t>(port_));
    to.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    if (::connect(fd_, reinterpret_cast<sockaddr*>(&to), sizeof to) != 0 && errno != EINPROGRESS) return close();
    if (context_) {
        static const unsigned char h2[] = {2, 'h', '2'};
        tls_.reset(SSL_new(context_.get()));
        BIO *in = BIO_new(BIO_s_mem()), *out = BIO_new(BIO_s_mem());
        if (!tls_ || in == nullptr || out == nullptr || SSL_set_alpn_protos(tls_.get(), h2, sizeof h2) != 0 ||
            X509_VERIFY_PARAM_set1_ip_asc(SSL_get0_param(tls_.get()), "127.0.0.1") != 1) {
            BIO_free(in);
            BIO_free(out);
            return close();
        }
        SSL_set_bio(tls_.get(), in, out);                   // both are its own from here
        SSL_set_connect_state(tls_.get());
        turn();
    }
    send("PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n" + frame(SETTINGS, 0, ""));
}

void Link::send(const std::string& bytes) {
    if (!tls_) return write(bytes);
    waits_ += bytes;
    if (waits_.size() > FRAME_MAX) return close();          // PINGs for a handshake that does not end
    turn();
}

void Link::turn() {
    ERR_clear_error();
    int done = SSL_is_init_finished(tls_.get()) ? 1 : SSL_do_handshake(tls_.get());
    if (done == 1 && !waits_.empty()) {
        done = SSL_write(tls_.get(), waits_.data(), static_cast<int>(waits_.size()));
        waits_.clear();
    }
    char buf[4096];
    while (done > 0) {
        done = SSL_read(tls_.get(), buf, sizeof buf);
        if (done > 0) in_.append(buf, static_cast<std::size_t>(done));
    }
    const bool good = SSL_get_error(tls_.get(), done) == SSL_ERROR_WANT_READ;      // all there is is read
    std::string out;
    for (int n; (n = BIO_read(SSL_get_wbio(tls_.get()), buf, sizeof buf)) > 0;) out.append(buf, static_cast<std::size_t>(n));
    if (!out.empty()) write(out);
    if (!good) close();                                     // another certificate, or the end of the connection
}

void Link::write(const std::string& bytes) {
    // a part-written frame cannot be mended: a socket whose buffer is full of PINGs belongs to a program that stands still
    if (fd_ >= 0 && ::send(fd_, bytes.data(), bytes.size(), MSG_NOSIGNAL) != static_cast<ssize_t>(bytes.size())) close();
}

void Link::poll(std::int64_t now_ns) {
    if (fd_ < 0) connect();
    if (fd_ >= 0 && now_ns - asked_ >= PING_NS) {
        send(frame(PING, 0, "sdv-keep"));
        asked_ = now_ns;
    }
    char buf[4096];
    while (fd_ >= 0) {
        const ssize_t n = ::recv(fd_, buf, sizeof buf, 0);
        if (n < 0 && errno == EINTR) continue;
        if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) break;
        if (n <= 0) return close();
        if (tls_) {
            BIO_write(SSL_get_rbio(tls_.get()), buf, static_cast<int>(n));
            turn();
        } else {
            in_.append(buf, static_cast<std::size_t>(n));
        }
        frames(now_ns);
    }
}

void Link::frames(std::int64_t now_ns) {
    while (fd_ >= 0 && in_.size() >= 9) {
        const auto at = [this](std::size_t i) { return static_cast<unsigned char>(in_[i]); };
        const std::size_t size = (static_cast<std::size_t>(at(0)) << 16) | (static_cast<std::size_t>(at(1)) << 8) | at(2);
        const unsigned char type = at(3), flags = at(4);
        if (size > FRAME_MAX || type == GOAWAY) return close();
        if (in_.size() < 9 + size) return;
        const std::string payload = in_.substr(9, size);
        in_.erase(0, 9 + size);
        if (type == SETTINGS && (flags & ACK) == 0) send(frame(SETTINGS, ACK, ""));
        if (type == PING && (flags & ACK) != 0) answered_ = now_ns;
        if (type == PING && (flags & ACK) == 0 && size == 8) send(frame(PING, ACK, payload));
    }
}

bool port_free(int port) {
    const int fd = socket(AF_INET, SOCK_STREAM | SOCK_CLOEXEC, 0);
    if (fd < 0) return true;                                // not known: the start itself tells
    const int on = 1;
    setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &on, sizeof on);
    sockaddr_in at{};
    at.sin_family = AF_INET;
    at.sin_port = htons(static_cast<std::uint16_t>(port));
    at.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    const bool held = bind(fd, reinterpret_cast<const sockaddr*>(&at), sizeof at) != 0 && errno == EADDRINUSE;
    close(fd);
    return !held;
}

}  // namespace keeper
}  // namespace sdv
