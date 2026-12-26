// link.hpp -- whether the databroker lives (sdv/cpp/keeper): one TCP connection to its gRPC port that is kept open, and HTTP/2's own
// PING on it. The end of the program closes the connection at once; one that stands still answers no PING. No call is made on it, so
// it needs no token.
//
// With a certificate file, the databroker's own (sdv/vssauth), the connection is TLS and takes that certificate only: another program
// that has the port answers no PING, and the keeper then treats the databroker as one that is away.
#ifndef SDV_KEEPER_LINK_HPP
#define SDV_KEEPER_LINK_HPP

#include <cstdint>
#include <memory>
#include <string>

#include <openssl/ssl.h>

namespace sdv {
namespace keeper {

class Link {
public:
    explicit Link(int port, const std::string& cert_file = "");      // std::runtime_error when the file holds no certificate
    ~Link() { close(); }
    Link(const Link&) = delete;
    Link& operator=(const Link&) = delete;

    void poll(std::int64_t now_ns);                         // sends what is due and reads what came, without waiting
    void close();
    bool open() const { return fd_ >= 0; }                  // false as well when the other side closed it
    std::int64_t answered_ns() const { return answered_; }  // the last answer to a PING on this connection; 0 before the first

private:
    void connect();
    void send(const std::string& bytes);
    void write(const std::string& bytes);                   // to the socket, as they are
    void turn();                                            // TLS: goes on with the handshake, sends what waited for its end, reads
    void frames(std::int64_t now_ns);

    int port_, fd_ = -1;
    std::string in_, waits_;
    struct Free {
        void operator()(SSL_CTX* c) const { SSL_CTX_free(c); }
        void operator()(SSL* s) const { SSL_free(s); }
    };
    std::unique_ptr<SSL_CTX, Free> context_;                // none: no TLS
    std::unique_ptr<SSL, Free> tls_;
    std::int64_t answered_ = 0, asked_ = 0;
};

// Whether a program can listen on the port now, by a socket that says SO_REUSEADDR: connections of a listener that did not say so, as
// the databroker, keep it from that one too (sdv/vehicle/ports.py).
bool port_free(int port);

}  // namespace keeper
}  // namespace sdv

#endif
