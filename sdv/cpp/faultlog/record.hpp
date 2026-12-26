// record.hpp -- a board's record of its own faults: one form for every board, two files bounded in size (sdv/cpp/faultlog).
//
// POSIX and C++17 only, nothing of sdvcpp: the same two files build for Linux, for the QNX host and for a guest. README.md has the form.
#ifndef SDV_FAULTLOG_RECORD_HPP
#define SDV_FAULTLOG_RECORD_HPP

#include <cstddef>
#include <cstdint>
#include <map>
#include <optional>
#include <string>
#include <utility>
#include <vector>

namespace fault {

constexpr int VERSION = 1;
constexpr std::size_t FILE_MAX = 128 * 1024;                 // design: of each of a board's two files; some 1200 records at least in all
constexpr std::size_t LINE_MAX_BYTES = 256;
constexpr std::size_t WORD_MAX = 48;
constexpr std::int64_t HOLD_MS = 600 * 1000;                 // design: the same cause again within ten minutes is counted, not written
constexpr std::int64_t TIMES_MAX = 1000000000;
constexpr std::int64_t CLOCK_SET_MS = 1735689600000;         // 2025-01-01: a wall clock before it was never set

struct Record {
    std::int64_t seq = 0;
    std::int64_t t_ms = 0;                                   // wall clock, 0 when it was not set
    std::int64_t up_ms = 0;                                  // since the board started
    std::string boot;                                        // eight hex digits, another at each start of the board
    std::string board, part, code;
    std::string kind;                                        // "fault" or "security"
    std::int64_t times = 1;                                  // how often, this record's own time the last of them
};

// Lower-case letters, digits and '-', not at an end: no address, name or text of anybody fits a record.
bool word_ok(const std::string& s);

std::string line_of(const Record& r);                        // with its line end
std::optional<Record> parse(const std::string& line);        // nothing for a line that is torn, altered or of another form

struct Held {                                                // the same cause again, since the last record of it
    std::string part, code, boot;
    std::int64_t times = 0, up_ms = 0;
};

struct Contents {
    std::vector<Record> records;                             // the oldest first, this board's, then each other's
    std::vector<Held> held;
    std::size_t bad_lines = 0;
};

// The wall time of a record. One made before the clock was set has it from another record of the same start of the same board; else 0.
std::int64_t time_of(const Record& r, const std::vector<Record>& all);

struct Now {
    std::int64_t t_ms = 0, up_ms = 0;
    std::string boot;
};
Now now();                                                   // boot is empty when the board gives none

// The directory of one record. It must exist: whoever sets a board up makes it, and a program never does.
class Store {
public:
    explicit Store(const std::string& directory);
    ~Store();
    Store(const Store&) = delete;
    Store& operator=(const Store&) = delete;

    // Written, or counted into the next record of the same cause. False with `why` set when it is neither.
    bool add(const std::string& board, const std::string& part, const std::string& code, const std::string& kind, std::int64_t times, const Now& at,
             std::string& why);
    // Records of another board, as its `show --raw` gives them; one held already is passed over. How many were taken, or -1.
    int take(const std::string& board, const std::vector<Record>& records, std::string& why);
    Contents read(std::string& why) const;

private:
    int dir_ = -1;
    std::string problem_;
};

}  // namespace fault

#endif
