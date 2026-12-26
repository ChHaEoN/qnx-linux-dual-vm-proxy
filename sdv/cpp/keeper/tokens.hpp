// tokens.hpp -- the keeper's care for a token deployment (sdv/cpp/keeper, sdv/vssauth): its tokens are renewed when half of their life has
// passed, by the deployment's own tool, and `stamp` says which of them a program began with.
#ifndef KEEPER_TOKENS_HPP
#define KEEPER_TOKENS_HPP

#include <cstdint>
#include <string>

namespace sdv {
namespace keeper {

constexpr double RENEW_TIMEOUT_S = 30.0;                    // design: some twenty calls of openssl
constexpr std::int64_t RENEW_WAIT_MAX_NS = 256'000'000'000; // design: a renewal that failed is tried again after 1, 2, 4 ... at most 256 s

class Tokens {
public:
    // dir: the deployment. python, tool: how vss_auth.py is run.
    Tokens(std::string dir, std::string python, std::string tool) : dir_(std::move(dir)), python_(std::move(python)), tool_(std::move(tool)) {}

    // Renews when it is time to. What there is to say about it, or "".
    std::string poll(std::int64_t mono_ns, std::int64_t wall_ns);
    // The CAN provider's token by the time of its file, in ns since the epoch; 0 when there is none.
    std::int64_t stamp() const;
    // When that token ends, in s since the epoch, by its own claims; 0 when they cannot be read.
    std::int64_t end() const;

private:
    bool read();

    std::string dir_, python_, tool_;
    std::int64_t issued_ = 0, ends_ = 0;                    // s since the epoch
    std::int64_t next_ = 0;
    int tries_ = 0;
};

}  // namespace keeper
}  // namespace sdv

#endif
