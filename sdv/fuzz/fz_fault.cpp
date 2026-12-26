// fz_fault.cpp -- the fault record's readers (sdv/cpp/faultlog): a record's line, the lines of other programs that name a cause, and
// a record's directory as somebody may have left it. A line that is taken is the one this program writes; a word that is taken is of
// the plain form; what was read can be counted on.
#include "fz.hpp"
#include "lines.hpp"
#include "record.hpp"

namespace {

bool counted(std::int64_t n) { return n >= 1 && n <= fault::TIMES_MAX; }

void check(const fault::Record& r) { FZ_CHECK(counted(r.times) && fault::word_ok(r.part) && fault::word_ok(r.code)); }

void directory(Bytes& in) {
    static const std::string dir = folder("faults");
    const std::uint16_t before = in.num<std::uint16_t>();
    const std::uint16_t now = in.num<std::uint16_t>();
    const std::uint16_t held = in.num<std::uint16_t>();
    write_file(dir + "/faults.1.jsonl", in.part(before));
    write_file(dir + "/faults.jsonl", in.part(now));
    write_file(dir + "/held", in.part(held));
    write_file(dir + "/other-pi4.jsonl", in.rest());
    std::string why;
    const fault::Contents got = fault::Store(dir).read(why);
    for (const fault::Record& r : got.records) {
        const std::string line = fault::line_of(r);
        check(r);
        FZ_CHECK(fault::parse(line.substr(0, line.size() - 1)).has_value());
    }
    for (const fault::Held& h : got.held) FZ_CHECK(counted(h.times) && fault::word_ok(h.part) && fault::word_ok(h.code));
    const std::string notice = fault::notice_of(got);
    FZ_CHECK(!notice.empty() && notice.front() == '{' && notice.back() == '}');
    fault::Now at;
    at.t_ms = 1800000000000;
    at.up_ms = static_cast<std::int64_t>(before) * 1000;
    at.boot = "0123abcd";
    if (fault::Store(dir).add("orin", "part-a", "ended", "fault", 1 + now % 8, at, why)) {
        const fault::Contents after = fault::Store(dir).read(why);
        FZ_CHECK(!after.records.empty() || !after.held.empty());
    }
}

}  // namespace

extern "C" int LLVMFuzzerTestOneInput(const std::uint8_t* data, std::size_t size) {
    Bytes in(data, size);
    const unsigned how = in.num<std::uint8_t>() % 3;
    if (how == 2) {
        directory(in);
        return 0;
    }
    const std::string line = in.rest();
    if (how == 0) {
        if (const auto r = fault::parse(line)) {
            check(*r);
            FZ_CHECK(fault::line_of(*r) == line + "\n");
        }
    } else if (const auto c = fault::cause_of(line)) {
        FZ_CHECK(c->times >= 1 && (c->part.empty() || fault::word_ok(c->part)) && fault::word_ok(c->code));
        FZ_CHECK(c->kind == "fault" || c->kind == "security");
    }
    return 0;
}
