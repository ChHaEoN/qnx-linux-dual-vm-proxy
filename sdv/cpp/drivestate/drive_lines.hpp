// drive_lines.hpp -- the lines sdv_drive_node writes and sdv-drive-state reads, live or from a recording: one JSON object
// a line (README.md, "The lines"). Header only.
#ifndef SDV_DRIVE_LINES_HPP
#define SDV_DRIVE_LINES_HPP

#include <cstdint>
#include <optional>
#include <string>

#include "drive_core.hpp"
#include "sdvcpp/json.hpp"

namespace sdv {
namespace drive {

constexpr std::size_t LINE_MAX_BYTES = 256;              // design: no line of the form is near it
constexpr std::int64_t T_MAX_MS = std::int64_t{1} << 42; // design: over a century of uptime, and safe in ns

struct Line {
    enum class Kind { Heartbeat, Mode, Mrm, Control, End };
    std::int64_t t_ms = 0;
    Kind kind = Kind::End;
    Mode mode;
    int mrm = 0;
    int report = 0;
};

// One line without its newline; nullopt unless it has exactly the keys of its kind.
inline std::optional<Line> line_of(const std::string& text) {
    json::Limits limits;
    limits.max_bytes = LINE_MAX_BYTES;
    json::Value v;
    std::string err;
    if (!json::parse(text, v, err, limits) || !v.is_object()) return std::nullopt;
    const json::Value *t = v.get("t"), *type = v.get("type");
    if (t == nullptr || !t->is_int() || t->i < 0 || t->i > T_MAX_MS || type == nullptr || !type->is_string()) return std::nullopt;
    Line out;
    out.t_ms = t->i;
    if (type->s == "heartbeat" || type->s == "end") {
        out.kind = type->s == "end" ? Line::Kind::End : Line::Kind::Heartbeat;
        return v.o.size() == 2 ? std::optional<Line>(out) : std::nullopt;
    }
    if (type->s == "mode") {
        const json::Value *mode = v.get("mode"), *control = v.get("control"), *transition = v.get("transition");
        if (v.o.size() != 5 || mode == nullptr || !mode->is_int() || mode->i < 0 || mode->i > 255 || control == nullptr ||
            !control->is_bool() || transition == nullptr || !transition->is_bool())
            return std::nullopt;
        out.kind = Line::Kind::Mode;
        out.mode = Mode{static_cast<int>(mode->i), control->b, transition->b};
        return out;
    }
    if (type->s == "mrm") {
        const json::Value* state = v.get("state");
        if (v.o.size() != 3 || state == nullptr || !state->is_int() || state->i < 0 || state->i > 65535) return std::nullopt;
        out.kind = Line::Kind::Mrm;
        out.mrm = static_cast<int>(state->i);
        return out;
    }
    if (type->s == "control") {
        const json::Value* report = v.get("report");
        if (v.o.size() != 3 || report == nullptr || !report->is_int() || report->i < 0 || report->i > 255) return std::nullopt;
        out.kind = Line::Kind::Control;
        out.report = static_cast<int>(report->i);
        return out;
    }
    return std::nullopt;
}

inline void deliver(Drive& d, std::int64_t at, const Line& l) {
    if (l.kind == Line::Kind::Heartbeat) d.on_heartbeat(at);
    if (l.kind == Line::Kind::Mode) d.on_mode(at, l.mode);
    if (l.kind == Line::Kind::Mrm) d.on_mrm(at, l.mrm);
    if (l.kind == Line::Kind::Control) d.on_control(at, l.report);
}

}  // namespace drive
}  // namespace sdv

#endif
