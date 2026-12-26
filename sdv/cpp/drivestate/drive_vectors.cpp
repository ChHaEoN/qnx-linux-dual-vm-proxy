// drive_vectors.cpp -- the vector driver of drive_core's rules and of the line reader (sdv/cpp/drivestate).
//
// A case per line on stdin, a reply per line on stdout, in order. A case is a JSON array of steps, each a string: a line of
// the recording's form, handed to a new Drive at its own time, or "?N", which asks for the state at N ms. The reply is an
// array with an item per "?N": [engagement, level], or null for no value. A line the reader refuses gives "refused" in
// its place. It is never deployed. `--sources` prints the digest of the sources it was built from. Exit status 0 once
// stdin ends; 2 on any other line.
#include <cstdio>
#include <cstring>
#include <iostream>
#include <string>

#include "drive_core.hpp"
#include "drive_lines.hpp"
#include "sdvcpp/json.hpp"

#ifndef SDVCPP_SOURCES
#error "SDVCPP_SOURCES names the sources digest (build_image.py passes it)"
#endif

int main(int argc, char** argv) {
    using sdv::json::Value;
    if (argc == 2 && std::strcmp(argv[1], "--sources") == 0) {
        std::printf("%s\n", SDVCPP_SOURCES);
        return 0;
    }
    for (std::string text; std::getline(std::cin, text);) {
        Value steps;
        std::string err;
        if (!sdv::json::parse(text, steps, err) || !steps.is_array()) return 2;
        sdv::drive::Drive d;
        Value out = Value::array();
        for (const Value& step : steps.a) {
            if (!step.is_string()) return 2;
            if (step.s.compare(0, 1, "?") == 0) {
                const auto s = d.at(std::stoll(step.s.substr(1)) * 1000000);
                Value v = Value::array();
                if (s) {
                    v.push(Value::integer(s->engagement));
                    v.push(Value::integer(s->level));
                }
                out.push(s ? v : Value::null());
            } else if (const auto line = sdv::drive::line_of(step.s)) {
                sdv::drive::deliver(d, line->t_ms * 1000000, *line);
            } else {
                out.push(Value::string("refused"));
            }
        }
        std::printf("%s\n", sdv::json::dump(out).c_str());
    }
    return 0;
}
