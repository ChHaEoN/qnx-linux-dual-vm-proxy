// cockpitpush.hpp -- the pure half of sdv-cockpit-push (sdv/cpp/cockpitpush): the live record, its broadcast, and when
// to send; the update's record and the user's answer. No clock and no process here; sdv_cockpit_push.cpp holds the I/O, README.md the contract.
//
// Every number here is a design value.
#ifndef SDV_COCKPITPUSH_HPP
#define SDV_COCKPITPUSH_HPP

#include <cstdint>
#include <string>
#include <vector>

namespace sdv {
namespace cockpitpush {

extern const char* const COMPONENT;                     // "sdv.cockpit/.LiveReceiver"
extern const char* const ACTION;                        // "sdv.cockpit.action.LIVE"
constexpr int TAKEN = 1, REFUSED = 2;                   // the receiver's result codes, StatusChannel's
constexpr int LIMIT_MIN_KMH = 5, LIMIT_MAX_KMH = 250;   // overspeed-warning's
constexpr std::int64_t STEP_NS = 500000000;
constexpr std::int64_t WARNING_AGE_NS = 3000000000;     // overspeed-warning publishes once a second
constexpr std::int64_t FUTURE_NS = 100000000;
constexpr std::int64_t LINK_MAX_AGE_NS = 30000000000;   // the connector writes its file every 5 s (connector.LINK_EVERY_S), and one
                                                        // connect that hangs holds it up for limits.CONNECT_WAIT_S
constexpr std::int64_t LINK_AHEAD_NS = 5000000000;      // a file from further ahead: the clock was set back, and it would stay young
constexpr std::size_t LINK_MAX_BYTES = 256;
constexpr std::int64_t REFRESH_NS = 10000000000;        // the app takes a record as gone after LiveModel.LINK_MAX_MS
constexpr std::int64_t REFRESH_WARNING_NS = 5000000000; // ... and a warning after LiveModel.WARNING_MAX_MS
constexpr std::int64_t RETRY_NS = 10000000000;          // after a second send in a row that failed
// How long one call may take, so that one that hangs leaves the app time for the next before it drops the warning
// (tests/test_sdv_cockpitpush.py holds the sum).
constexpr std::int64_t CALL_TIMEOUT_NS = 500000000;     // one databroker call
constexpr std::int64_t LIVE_TIMEOUT_NS = 4000000000;    // adb with a live record
constexpr std::int64_t STATUS_TIMEOUT_NS = 5000000000;  // sdv-app-status: its own adb bound (ADB_TIMEOUT_S, 4 s) and 1 s for
                                                        // its start and the two files, so that it ends its call itself
constexpr std::int64_t UPDATE_TIMEOUT_NS = 4000000000;  // adb with an update's record
constexpr std::int64_t UPDATE_POLL_NS = 2000000000;     // how often the app is asked while an offer has no answer
constexpr std::size_t UPDATE_MAX_BYTES = 8192;          // ota-lite's update.json (ota_update.UPDATE_MAX_BYTES)
constexpr std::int64_t STRANGE_AGAIN_NS = 600000000000; // an older app's answers are said again so often: vehicle.py reads a log's end
extern const char* const UPDATE_COMPONENT;              // "sdv.cockpit/.UpdateReceiver"
extern const char* const UPDATE_ACTION;                 // "sdv.cockpit.action.UPDATE"

enum class Tri { NoData, No, Yes };

struct Live {
    Tri overspeed = Tri::NoData;
    int limit_kmh = 0;                                  // with overspeed Yes or No only
    Tri cloud = Tri::NoData;
    bool operator==(const Live& o) const {
        return overspeed == o.overspeed && limit_kmh == o.limit_kmh && cloud == o.cloud;
    }
};

// What the databroker's values make of a Live's warning part: NoData unless overspeed-warning's State is `running` (a
// degraded one judges no speed, so its off says nothing), both values are there, the limit is of its range and the
// warning's stamp is at most WARNING_AGE_NS old.
void set_overspeed(Live& live, const std::string& state, bool have_warning, bool warning, std::int64_t stamp_ns, bool have_limit,
                   std::uint64_t limit, std::int64_t now_ns);

// The cloud word from the connector's cloud-link.json, written `age_ns` ago: NoData for one of another form, too old or from
// ahead of the clock.
Tri cloud_word(const std::string& text, std::int64_t age_ns);

// The words after `adb -s SERIAL shell`: fixed words and the closed values only.
std::vector<std::string> live_words(const Live& live);

// The result code of am's completion line, -1 when there is none.
int completion_code(const std::string& out);

// ota-lite's update.json as the app takes it: `lines` is "key=value\n" for each text, in a fixed order. The default is
// the word that there is no update.
struct Update {
    std::string state = "none", statement, lines = "state=none\n";
    std::int64_t ask = 0;
    bool confirm = false;
};

// False when the text is off ota-lite's form, or holds a text that is not printable ASCII. Nothing of it is then sent.
bool read_update(const std::string& text, Update& out);

// The words after `adb -s SERIAL shell`: the lines as base64url, so no text of a statement reaches a shell, and the call's
// nonce, which the app has to say again.
std::vector<std::string> update_words(const Update& u, const std::string& nonce);

// What the app says to this offer in this call, from the data of am's completion line "ASK STATEMENT NONCE WORD": "shown", "yes",
// "no", or "" for no answer, for an answer to another offer and for one without this call's nonce. `strange` is set when the
// line names the offer without the nonce: an older app, or a reply that was not made for this call.
std::string update_answer(const Update& u, const std::string& nonce, const std::string& out, bool& strange);

// Whether the app has to be asked again: an offer whose answer decides nothing yet.
bool answer_open(const Update& u, const std::string& answer);

// update-answer.json's bytes, as ota-lite reads them (ota_update.read_answer).
std::string answer_text(const Update& u, const std::string& answer);

// When to send a record: at once when it differs from the last one taken, again after its refresh time, the next
// pass after one failure (an adb call that hung once), and never within RETRY_NS of a second in a row.
class Pacer {
public:
    bool due(const Live& live, std::int64_t mono_ns) const;
    void taken(const Live& live, std::int64_t mono_ns);
    void failed(std::int64_t mono_ns);
    bool waiting(std::int64_t mono_ns) const { return failures_ > 1 && mono_ns - failed_ns_ < RETRY_NS; }
    bool last_failed() const { return failures_ > 0; }

private:
    bool have_ = false;
    int failures_ = 0;                                  // in a row, no more than 2 counted
    Live last_;
    std::int64_t sent_ns_ = 0, failed_ns_ = 0;
};

}  // namespace cockpitpush
}  // namespace sdv

#endif
