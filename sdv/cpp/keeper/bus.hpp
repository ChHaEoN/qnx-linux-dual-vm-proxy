// bus.hpp -- the keeper's own look at the CAN interface (sdv/cpp/keeper): whether it went away, and whether more frames came than
// the CAN provider may be trusted to pass on in time.
#ifndef KEEPER_BUS_HPP
#define KEEPER_BUS_HPP

#include <atomic>
#include <cstdint>
#include <mutex>
#include <string>
#include <thread>

namespace sdv {
namespace keeper {

constexpr int BUS_FRAMES = 70;                              // sdv/vss/slice.dbc: one frame each 20 ms and one each 50 ms
constexpr int FOLLOWS = 2 * BUS_FRAMES;                     // design: what the CAN provider follows, in frames a second: twice the DBC's own
// The vehicle's functions drop a speed at 0.5 s of age, counted from the databroker's stamp. The CAN provider passes everything on and stamps
// it as new, so what a source sent in one go may hold no more than it sends in that time: the first of more was older than that already.
constexpr int WAITING_MAX = BUS_FRAMES / 2;
constexpr double HELD_MAX = 2.0 * WAITING_MAX;              // a flood is over half a second after its last frame, however long it was

constexpr std::int64_t EVEN_NS = 10'000'000'000;            // design: long enough that a frame more or less at its ends does not count
constexpr int EVEN_SLACK = 10;                              // design: those frames

// It reads in a thread of its own: a question to Docker takes seconds, and the socket holds the frames of three.
class Bus {
    template <class F>
    auto held(F f) const {
        const std::lock_guard<std::mutex> l(mutex_);
        return f();
    }

public:
    explicit Bus(std::string can) : can_(std::move(can)) {}
    ~Bus();
    Bus(const Bus&) = delete;
    Bus& operator=(const Bus&) = delete;

    void begin();                                           // the first look, made when this returns, and the thread
    bool there() const { return held([this] { return fd_ >= 0; }); }                  // the interface is there and up
    std::int64_t opened_ns() const { return held([this] { return opened_; }); }      // since when; a program that began before has a socket that went with it
    bool too_many() const { return held([this] { return over_; }); }                 // since the last forget()
    // Few wait, so the flood has ended; or, with two senders whose sum the CAN provider just follows, EVEN_NS brought no more.
    bool calm() const { return held([this] { return fd_ >= 0 && (waiting_ <= WAITING_MAX || even_); }); }
    void measure() { held([this] { count_anew(); }); }                                 // from now: the frames before a flood say nothing about its end
    void forget() { held([this] { waiting_ = 0; over_ = false; }); }                // the reader that they waited in is gone

private:
    bool open();
    void shut();
    void look();                                            // everything that came, by the kernel's time of each
    void came(std::int64_t at);
    void pass(std::int64_t at);
    void count_anew();

    std::string can_;
    mutable std::mutex mutex_;
    std::thread thread_;
    std::atomic<bool> end_{false};
    int fd_ = -1;
    std::int64_t opened_ = 0, last_ = 0;
    std::uint32_t lost_ = 0;                                // the kernel's count of the frames that this socket had no room for
    double waiting_ = 0;                                    // at last_: the frames that wait in a reader that takes FOLLOWS a second
    bool over_ = false;                                     // that was more than WAITING_MAX
    std::int64_t since_ = 0;                                // the beginning of this stretch of EVEN_NS
    int seen_ = 0;                                          // the frames in it
    bool even_ = false;                                     // the last whole one brought no more than FOLLOWS a second
};

}  // namespace keeper
}  // namespace sdv

#endif
