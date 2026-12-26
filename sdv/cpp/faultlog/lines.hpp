// lines.hpp -- which line of a program's output is a fault or a security event, and what record it makes (sdv/cpp/faultlog).
//
// Of a line only the name of a part that fits a record's word, and a count, go into the record; nothing else of it is kept.
#ifndef SDV_FAULTLOG_LINES_HPP
#define SDV_FAULTLOG_LINES_HPP

#include <cstdint>
#include <map>
#include <optional>
#include <set>
#include <string>

#include "record.hpp"

namespace fault {

constexpr const char* TOKEN = "token-refused";
constexpr const char* SENDER = "sender-refused";
constexpr const char* RELEASE = "release-refused";
constexpr const char* ENDED = "ended";
constexpr const char* STAYS_DOWN = "stays-down";
constexpr const char* NOT_RENEWED = "not-renewed";
constexpr const char* STANDS_STILL = "stands-still";
constexpr const char* NOT_WORKING = "not-working";
constexpr const char* AWAY = "away";
constexpr const char* SILENT = "silent";
constexpr const char* BACK = "back";                         // the end of a part's loss, whatever that was

struct Cause {
    std::string part, code, kind;                            // part: empty when the line names none
    std::int64_t times = 1;
};

std::optional<Cause> cause_of(const std::string& line);

// Writes causes to a store. The first of a cause goes at once, more of it at most every PASS_ON_MS: a flood of lines is no flood of
// writes. What the store refuses is said once on stderr, and tried again with the next.
class Recorder {
public:
    Recorder(std::string directory, std::string board) : directory_(std::move(directory)), board_(std::move(board)) {}
    // `part`: when the line named none. A BACK is written only for a part with a loss on record that has no end yet.
    void note(const Cause& c, const std::string& part);
    void pass_on(bool all);                                  // what waits and is due; with `all`, everything
    bool waits() const;
    std::int64_t passed() const { return passed_; }           // how often something went to the store

private:
    struct Waiting {
        std::int64_t times = 0, passed_ms = -1;
        std::string kind;
    };
    bool put(const std::string& part, const std::string& code, Waiting& w, std::int64_t now_ms);

    std::string directory_, board_;
    std::map<std::pair<std::string, std::string>, Waiting> causes_;
    std::set<std::string> lost_;                             // the parts with such a loss, the record's own at first
    std::int64_t passed_ = 0;
    bool said_ = false, read_ = false;
};

// The three security causes as the twin connector reads them, {"release": {"at": MS, "times": N}, ...}: the last record of each, its
// time to the minute, whichever board it is of. A cause that never came is not there.
std::string notice_of(const Contents& c);
bool write_notice(const std::string& directory, const std::string& text, std::string& why);          // DIR/security.json, by a rename

}  // namespace fault

#endif
