// fz_json.cpp -- the two JSON readers (sdv/cpp's strict one, ctlcore's), the contract reader and a claim frame's fields.
//
// What the strict reader takes it writes back as a text it reads as the same document, and ctlcore's reader, which refuses less, takes it too.
// Where sdv/ctlcpp is not in the tree (build.sh leaves FZ_CTLCORE unset), the strict reader's round trip is all it holds.
#include <vector>

#ifdef FZ_CTLCORE
#include "ctlcore/contract.hpp"
#include "ctlcore/frame.hpp"
#include "ctlcore/json.hpp"
#endif
#include "fz.hpp"
#include "sdvcpp/json.hpp"

extern "C" int LLVMFuzzerTestOneInput(const std::uint8_t* data, std::size_t size) {
    const std::string text(reinterpret_cast<const char*>(data), size);
    sdv::json::Value v, again;
    std::string err;
    const bool strict = sdv::json::parse(text, v, err);
    if (strict) {
        const std::string out = sdv::json::dump(v, true);
        FZ_CHECK(sdv::json::parse(out, again, err));
        FZ_CHECK(sdv::json::dump(again, true) == out);
    }
#ifdef FZ_CTLCORE
    ctl::json::Value c;
    std::string why;
    const bool loose = ctl::json::parse(text, c, why);
    FZ_CHECK(!strict || loose || why.compare(0, 16, "nesting too deep") == 0);      // it counts a value at the bottom as a level
    if (loose) {
        ctl::Contract k;
        std::vector<ctl::Problem> problems;
        const bool good = ctl::contract_from_module(c, k, problems);
        FZ_CHECK(good == problems.empty());
    }
    ctl::Fields f;
    ctl::fields_of(std::vector<std::uint8_t>(data, data + size), f);
#endif
    return 0;
}
