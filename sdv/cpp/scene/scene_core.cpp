// scene_core.cpp -- the QM feed's sender without its input and output (sdv/cpp/scene). See scene_core.hpp and README.md.
#include "scene_core.hpp"

#include <algorithm>
#include <cmath>
#include <limits>

namespace sdv {
namespace scene {

namespace {

constexpr double PI = 3.14159265358979323846;
constexpr std::int64_t NS_PER_MS = 1000000, NS_PER_S = 1000000000;
constexpr std::int64_t POSE_MAX_AGE_NS = 500 * NS_PER_MS;            // P1
constexpr double XY_MAX_CM = 10000000.0;
constexpr double OFF_ROUTE_CM = 500.0;                               // N4
constexpr double AHEAD_CM = 5000.0;                                  // N3
constexpr double TOP_SPEED_CMS = 25000000.0 / 3600.0;                // N3: 250 km/h, the wire's highest limit
constexpr double ALONG_RAD = PI / 3.0;                               // N3
constexpr double PATH_STEP_CM = 200.0;                               // L1
constexpr double OBJECT_RANGE_CM = 15000.0;                          // L2
constexpr double EPS_CM = 1e-6;                                      // far below the wire's centimetre
const char* const MAP_FRAME = "map";

// --- bytes ---

std::uint32_t get(const std::string& b, std::size_t off, int n) {
    std::uint32_t v = 0;
    for (int i = n - 1; i >= 0; --i) v = v << 8 | static_cast<unsigned char>(b[off + static_cast<std::size_t>(i)]);
    return v;
}

void put(std::string& b, std::size_t off, std::uint64_t v, int n) {
    for (int i = 0; i < n; ++i) b[off + static_cast<std::size_t>(i)] = static_cast<char>(v >> (8 * i) & 0xFF);
}

void add(std::string& b, std::uint64_t v, int n) {
    b.append(static_cast<std::size_t>(n), '\0');
    put(b, b.size() - static_cast<std::size_t>(n), v, n);
}

std::uint32_t fnv1a(const std::string& b, std::size_t from = 0) {
    std::uint32_t h = 2166136261u;
    for (std::size_t i = from; i < b.size(); ++i) h = (h ^ static_cast<unsigned char>(b[i])) * 16777619u;
    return h;
}

bool any_set(const std::string& b, std::size_t from, std::size_t to) {
    for (std::size_t i = from; i < to; ++i)
        if (b[i] != '\0') return true;
    return false;
}

// --- numbers ---

// v rounded to the nearest integer when that lies in [lo, hi]; nullopt otherwise, for a NaN too.
std::optional<std::int64_t> whole(double v, double lo, double hi) {
    const double r = std::round(v);
    if (!(r >= lo && r <= hi)) return std::nullopt;
    return static_cast<std::int64_t>(r);
}

// A place [m] inside the wire's map range; false for a NaN.
bool in_range(double x, double y) { return std::fabs(x * 100.0) <= XY_MAX_CM && std::fabs(y * 100.0) <= XY_MAX_CM; }

std::optional<std::uint16_t> heading_of(double rad) {
    if (!std::isfinite(rad)) return std::nullopt;
    const std::int64_t h = std::llround(std::fmod(rad, 2.0 * PI) * 18000.0 / PI) % 36000;
    return static_cast<std::uint16_t>(h < 0 ? h + 36000 : h);
}

std::uint16_t age_ms(std::int64_t now, std::int64_t at) {
    return static_cast<std::uint16_t>(std::clamp<std::int64_t>((now - at) / NS_PER_MS, 0, 65535));
}

std::uint8_t size_dm(double m) { return static_cast<std::uint8_t>(std::clamp(std::round(m * 10.0), 1.0, 255.0)); }

// L3: the wire's class of an Autoware label: car, truck, bus, motorcycle, bicycle; every other one is "other".
std::uint8_t class_of(std::int64_t label) {
    switch (label) {
        case 1: return 1;
        case 2: return 2;
        case 3: return 3;
        case 5: return 4;
        case 6: return 5;
        default: return 0;
    }
}

// The point of the segment a..b nearest to (x, y), as its arc from a, held in [lo, hi]; and the distance to it.
struct Foot {
    double arc, dist;
};
Foot foot(double ax, double ay, double bx, double by, double len, double lo, double hi, double x, double y) {
    const double ux = (bx - ax) / len, uy = (by - ay) / len;
    const double arc = std::clamp((x - ax) * ux + (y - ay) * uy, lo, hi);
    return Foot{arc, std::hypot(x - ax - ux * arc, y - ay - uy * arc)};
}

// N6: a street name as the wire takes it, at most 40 bytes, cut at a character; or nullopt when it is not UTF-8 or holds
// a control character.
std::optional<std::string> street_of(const std::string& name) {
    std::size_t keep = 0, i = 0;
    while (i < name.size()) {
        const unsigned c = static_cast<unsigned char>(name[i]);
        const std::size_t n = c < 0x80 ? 1 : c >= 0xC2 && c <= 0xDF ? 2 : (c & 0xF0u) == 0xE0 ? 3 : c >= 0xF0 && c <= 0xF4 ? 4 : 0;
        if (n == 0 || n > name.size() - i || c < 0x20 || c == 0x7F) return std::nullopt;
        std::uint32_t cp = n == 1 ? c : c & (0x7Fu >> n);
        for (std::size_t k = 1; k < n; ++k) {
            const unsigned d = static_cast<unsigned char>(name[i + k]);
            if ((d & 0xC0u) != 0x80) return std::nullopt;
            cp = cp << 6 | (d & 0x3Fu);
        }
        if ((n == 3 && cp < 0x800) || (n == 4 && (cp < 0x10000 || cp > 0x10FFFF)) || (cp >= 0xD800 && cp <= 0xDFFF))
            return std::nullopt;
        i += n;
        if (i <= STREET_MAX) keep = i;
    }
    return name.substr(0, keep);
}

}  // namespace

// --- the map pack -----------------------------------------------------------------------------------------------------

int open_pack(const std::string& b, Pack& out) {
    if (b.size() < 64 || b.size() > PACK_MAX_BYTES) return 1;
    if (b.compare(0, 4, "QCM1") != 0) return 2;
    if (b[4] != 1) return 3;
    if (any_set(b, 5, 8) || any_set(b, 48, 64)) return 4;
    const auto u8 = [&b](std::size_t off) { return static_cast<std::uint8_t>(get(b, off, 1)); };
    const auto u16 = [&b](std::size_t off) { return static_cast<std::uint16_t>(get(b, off, 2)); };
    const auto u32 = [&b](std::size_t off) { return get(b, off, 4); };
    Pack p;
    p.map_id = u32(8);
    p.length = u32(12);
    if (p.map_id == 0) return 5;
    if (p.length != b.size()) return 6;
    const std::uint64_t n_lines = u32(20), n_points = u32(24), n_lanes = u32(28), n_succs = u32(32), n_buildings = u32(36),
                        n_text = u32(40);
    if (64 + 8 * n_lines + 8 * n_buildings + 32 * n_lanes + 4 * n_succs + 8 * n_points + n_text != b.size()) return 7;
    if (u32(16) != fnv1a(b, 64)) return 8;
    p.credit_len = u32(44);
    if (p.credit_len == 0 || p.credit_len > n_text) return 9;
    std::size_t at = 64;                                 // from here on every part lies inside the file
    for (std::uint64_t i = 0; i < n_lines; ++i, at += 8) {
        const Line l{u32(at), u16(at + 4), u8(at + 6)};
        if (l.count < 2 || std::uint64_t{l.first} + l.count > n_points || l.kind < 1 || l.kind > 5 || b[at + 7] != 0) return 10;
        p.lines.push_back(l);
    }
    for (std::uint64_t i = 0; i < n_buildings; ++i, at += 8) {
        const Building h{u32(at), u16(at + 4), u16(at + 6)};
        if (h.count < 3 || std::uint64_t{h.first} + h.count > n_points) return 11;
        p.buildings.push_back(h);
    }
    for (std::uint64_t i = 0; i < n_lanes; ++i, at += 32) {
        const Lane l{u32(at),      u32(at + 4),  u16(at + 8), u8(at + 10),  u8(at + 11),
                     u32(at + 12), u32(at + 16), u8(at + 20), u32(at + 24), u16(at + 28)};
        if ((i > 0 && l.id <= p.lanes.back().id) || l.count < 2 || std::uint64_t{l.first} + l.count > n_points || l.turn > 3 ||
            l.limit > 250 || std::uint64_t{l.name_off} + l.name_len > n_text || any_set(b, at + 21, at + 24) ||
            std::uint64_t{l.first_succ} + l.succ_count > n_succs || any_set(b, at + 30, at + 32))
            return 12;
        p.lanes.push_back(l);
    }
    for (std::uint64_t i = 0; i < n_succs; ++i, at += 4) {
        p.succs.push_back(u32(at));
        if (p.succs.back() >= n_lanes) return 13;
    }
    for (std::uint64_t i = 0; i < n_points; ++i, at += 8)
        p.points.emplace_back(static_cast<std::int32_t>(u32(at)), static_cast<std::int32_t>(u32(at + 4)));
    p.text = b.substr(at);
    out = std::move(p);
    return 0;
}

std::uint32_t map_id_of(const std::string& hex) {
    if (hex.size() != 64 || hex.find_first_not_of("0123456789abcdef") != std::string::npos) return 0;
    const std::uint32_t be = static_cast<std::uint32_t>(std::stoul(hex.substr(0, 8), nullptr, 16));
    const std::uint32_t id = be >> 24 | (be >> 8 & 0xFF00u) | (be << 8 & 0xFF0000u) | be << 24;
    return id == 0 ? 1 : id;
}

std::uint32_t route_id_of(const std::string& key, const std::vector<std::int64_t>& lanes) {
    std::string b = key;
    for (const std::int64_t id : lanes) add(b, static_cast<std::uint64_t>(id), 8);
    const std::uint32_t h = fnv1a(b);
    return h == 0 ? 1 : h;
}

// --- the datagram -----------------------------------------------------------------------------------------------------

void cut_to_fit(Frame& f, std::size_t max_bytes) {
    if (f.objects && f.objects->items.size() > OBJECTS_MAX) {
        f.objects->items.resize(OBJECTS_MAX);
        f.cut = true;
    }
    while (true) {
        std::size_t bytes = 128;
        for (const WireSection& s : f.extra) bytes += 8 + s.body.size();
        if (f.path) bytes += 8 + 4 * f.path->points.size();
        if (f.objects) bytes += 8 + 12 * f.objects->items.size();
        if (bytes <= max_bytes && f.extra.size() + (f.path ? 1 : 0) + (f.objects ? 1 : 0) <= SECTIONS_MAX) return;
        f.cut = true;
        if (!f.extra.empty()) {
            f.extra.pop_back();
        } else if (f.objects) {                          // a list cut to nothing goes whole: a count of 0 says "sees nothing"
            if (!f.objects->items.empty()) f.objects->items.pop_back();
            if (f.objects->items.empty()) f.objects.reset();
        } else if (f.path) {
            f.path->points.pop_back();
            if (f.path->points.size() < PATH_MIN) f.path.reset();
        } else {
            return;
        }
    }
}

std::string encode(const Frame& f) {
    std::string b(128, '\0');
    unsigned flags = 0;
    b.replace(0, 4, "QCQ1");
    b[4] = 1;
    put(b, 5, f.extra.size() + (f.path ? 1 : 0) + (f.objects ? 1 : 0), 1);
    put(b, 8, f.seq, 8);
    put(b, 16, f.mono_ns, 8);
    if (f.pose) {
        flags |= 0x001;
        put(b, 32, static_cast<std::uint32_t>(f.pose->x), 4);
        put(b, 36, static_cast<std::uint32_t>(f.pose->y), 4);
        put(b, 40, f.pose->heading, 2);
        put(b, 42, static_cast<std::uint16_t>(f.pose->speed), 2);
        put(b, 44, static_cast<std::uint16_t>(f.pose->yaw), 2);
        put(b, 46, f.pose->age, 2);
    }
    if (f.map_id) {
        flags |= 0x002;
        put(b, 24, *f.map_id, 4);
    }
    if (f.route_id) {
        flags |= 0x004;
        put(b, 28, *f.route_id, 4);
    }
    if (f.turn) {
        flags |= 0x008;
        put(b, 48, f.turn->dist_dm, 4);
        put(b, 64, f.turn->type, 1);
    }
    if (f.remaining) {
        flags |= 0x010;
        put(b, 52, f.remaining->dist_dm, 4);
        put(b, 56, f.remaining->time_s, 4);
        put(b, 62, f.remaining->age, 2);
    }
    if (f.arrival) {
        flags |= 0x020;
        put(b, 60, *f.arrival, 2);
    }
    if (f.street) {
        flags |= 0x040;
        put(b, 66, f.street->size(), 1);
        b.replace(68, f.street->size(), *f.street);
    }
    if (f.limit) {
        flags |= 0x080;
        put(b, 65, *f.limit, 1);
    }
    flags |= (f.simulated ? 0x100u : 0u) | (f.cut ? 0x200u : 0u);
    put(b, 6, flags, 2);
    const auto header = [&b](unsigned type, std::size_t count, std::size_t length, unsigned age) {
        add(b, type, 1);
        add(b, count, 1);
        add(b, length, 2);
        add(b, age, 2);
        add(b, 0, 2);
    };
    if (f.path) {
        header(1, f.path->points.size(), 4 * f.path->points.size(), f.path->age);
        for (const auto& p : f.path->points) {
            add(b, static_cast<std::uint16_t>(p.first), 2);
            add(b, static_cast<std::uint16_t>(p.second), 2);
        }
    }
    if (f.objects) {
        header(2, f.objects->items.size(), 12 * f.objects->items.size(), f.objects->age);
        for (const WireObject& o : f.objects->items) {
            add(b, o.cls, 2);                            // the class and a zero byte
            add(b, static_cast<std::uint16_t>(o.x), 2);
            add(b, static_cast<std::uint16_t>(o.y), 2);
            add(b, o.heading, 2);
            add(b, o.length, 1);
            add(b, o.width, 1);
            add(b, o.height, 2);                         // the height and a zero byte
        }
    }
    for (const WireSection& s : f.extra) {
        header(s.type, s.count, s.body.size(), s.age);
        b += s.body;
    }
    return b;
}

// --- the messages -----------------------------------------------------------------------------------------------------

void Scene::on_pose(std::int64_t at, const PoseMsg& m) {
    if (m.frame != MAP_FRAME) {
        ++counts_.wrong_frame;
        return;
    }
    const auto x = whole(m.x * 100.0, -XY_MAX_CM, XY_MAX_CM), y = whole(m.y * 100.0, -XY_MAX_CM, XY_MAX_CM);
    const auto heading = heading_of(m.yaw);
    const auto speed = whole(m.speed * 100.0, -32768, 32767), yaw = whole(m.yaw_rate * 1000.0, -32768, 32767);
    if (!x || !y || !heading || !speed || !yaw) {
        ++counts_.out_of_range;
        pose_.reset();
        return;
    }
    pose_ = Pose{at, m.x * 100.0, m.y * 100.0, m.yaw,
                 WirePose{static_cast<std::int32_t>(*x), static_cast<std::int32_t>(*y), *heading, static_cast<std::int16_t>(*speed),
                          static_cast<std::int16_t>(*yaw), 0}};
}

void Scene::on_route_state(std::int64_t at, int state) {
    state_at_ = at;
    state_ = state;
}

void Scene::on_route(std::int64_t at, const RouteMsg& m) {
    const std::uint32_t id = route_id_of(m.key, m.lanes);
    if (route_ && route_->id == id) return;              // the same route again: its place and arrival stand
    Route r;
    r.at = at;
    r.id = id;
    for (const std::int64_t want : m.lanes) {
        const auto it = std::lower_bound(pack_.lanes.begin(), pack_.lanes.end(), want,
                                         [](const Lane& l, std::int64_t v) { return std::int64_t{l.id} < v; });
        if (it == pack_.lanes.end() || std::int64_t{it->id} != want) {
            r.lanes.clear();                             // N4: no place and no turn on a route with a hole
            break;
        }
        r.lanes.push_back(static_cast<std::size_t>(it - pack_.lanes.begin()));
    }
    for (const std::size_t i : r.lanes) {
        r.start.push_back(r.length);
        const Lane& l = pack_.lanes[i];
        for (std::size_t k = l.first; k + 1 < std::size_t{l.first} + l.count; ++k)
            r.length += std::hypot(static_cast<double>(pack_.points[k + 1].first) - pack_.points[k].first,
                                   static_cast<double>(pack_.points[k + 1].second) - pack_.points[k].second);
    }
    if (m.frame != MAP_FRAME) {
        ++counts_.wrong_frame;
    } else if (!in_range(m.goal_x, m.goal_y)) {
        ++counts_.out_of_range;
    } else if (!r.lanes.empty()) {
        const auto g = nearest(r, r.lanes.size() - 1, r.start.back(), r.length, m.goal_x * 100.0, m.goal_y * 100.0, nullptr);
        if (g) r.goal = g->arc;
    }
    route_ = std::move(r);
}

void Scene::on_path(std::int64_t at, const PathMsg& m) {
    if (m.frame != MAP_FRAME) {
        ++counts_.wrong_frame;
        return;
    }
    path_at_ = at;
    path_.emplace();
    for (const auto& p : m.points) {
        if (!in_range(p.first, p.second)) {
            ++counts_.out_of_range;
            path_.reset();
            return;
        }
        path_->emplace_back(p.first * 100.0, p.second * 100.0);
    }
}

void Scene::on_objects(std::int64_t at, const ObjectsMsg& m) {
    if (m.frame != MAP_FRAME) {
        ++counts_.wrong_frame;
        return;
    }
    objects_at_ = at;
    objects_.emplace();
    for (const ObjectMsg& o : m.items)
        if (in_range(o.x, o.y) && std::isfinite(o.yaw) && std::isfinite(o.length) && std::isfinite(o.width) && std::isfinite(o.height))
            objects_->push_back(o);
    objects_lost_ = objects_->size() != m.items.size();
    if (objects_lost_) ++counts_.out_of_range;
}

void Scene::on_remaining(std::int64_t at, const RemainingMsg& m) {
    remaining_at_ = at;
    const auto dist = whole(m.distance * 10.0, 0, 4294967295.0), time = whole(m.time, 0, 4294967295.0);
    if (dist && time) {
        remaining_ = WireRemaining{static_cast<std::uint32_t>(*dist), static_cast<std::uint32_t>(*time), 0};
    } else {
        ++counts_.out_of_range;
        remaining_.reset();
    }
}

void Scene::on_clock(std::int64_t at, std::int64_t sim) {
    if (!clock_) {
        clock_ = Clock{at, sim, at};
        return;
    }
    Clock& c = *clock_;
    c.last_at = at;
    const std::int64_t ahead = (sim - c.from_sim) - (at - c.from_at);
    const bool off = ahead > CLOCK_OFF_NS || ahead < -CLOCK_OFF_NS;
    if (!off && at - c.from_at < CLOCK_WINDOW_NS) return;
    c.with_wall = !off;
    c.from_at = at;
    c.from_sim = sim;
}

// T1: whether a second of Autoware's is a second of the wall clock. Without a /clock it is.
bool Scene::with_wall(std::int64_t now) const { return !clock_ || (clock_->with_wall && now - clock_->last_at <= CLOCK_SILENT_NS); }

// --- the route --------------------------------------------------------------------------------------------------------

// The point of the route's centre lines nearest to (x, y), from from_arc on lane from_lane to to_arc, on segments within
// ALONG_RAD of *yaw when one is given. The earliest of equal ones; with first, that of the first segment within OFF_ROUTE_CM.
std::optional<Scene::Near> Scene::nearest(const Route& r, std::size_t from_lane, double from_arc, double to_arc, double x, double y,
                                          const double* yaw, bool first) const {
    std::optional<Near> best;
    for (std::size_t i = from_lane; i < r.lanes.size() && r.start[i] <= to_arc; ++i) {
        const Lane& l = pack_.lanes[r.lanes[i]];
        double arc = r.start[i];
        for (std::size_t k = l.first; k + 1 < std::size_t{l.first} + l.count; ++k) {
            const double ax = pack_.points[k].first, ay = pack_.points[k].second;
            const double bx = pack_.points[k + 1].first, by = pack_.points[k + 1].second;
            const double len = std::hypot(bx - ax, by - ay), begin = arc;
            arc += len;
            // a place at a piece's very end must stay on it: its arc, summed up, may lie a rounding past the piece's length
            const double hi = std::min(len, to_arc - begin);
            double lo = i == from_lane ? std::max(0.0, from_arc - begin) : 0.0;
            if (len == 0.0 || lo > hi + EPS_CM) continue;
            lo = std::min(lo, hi);
            if (yaw != nullptr && std::fabs(std::remainder(std::atan2(by - ay, bx - ax) - *yaw, 2.0 * PI)) > ALONG_RAD) continue;
            const Foot f = foot(ax, ay, bx, by, len, lo, hi, x, y);
            if (!best || f.dist < best->dist - EPS_CM) best = Near{i, begin + f.arc, f.dist};
            if (first && best->dist <= OFF_ROUTE_CM) return best;
        }
    }
    return best;
}

// N3 and N4: move the car's place on the route on, never back; false when it is not on the route.
bool Scene::follow(Route& r, const Pose& p) const {
    if (r.lanes.empty()) return false;
    std::optional<Near> n;
    double reach = r.length;                             // how far on the car can be
    if (r.on) {
        n = nearest(r, r.lane, r.arc, r.arc + AHEAD_CM, p.x, p.y, &p.yaw);
        reach = r.arc + AHEAD_CM + TOP_SPEED_CMS * static_cast<double>(p.at - r.seen) / static_cast<double>(NS_PER_S);
    }
    if (!n || n->dist > OFF_ROUTE_CM) {
        n = nearest(r, r.lane, r.arc, reach, p.x, p.y, &p.yaw, true);
        if (!n || n->dist > OFF_ROUTE_CM) return false;
        n = nearest(r, n->lane, n->arc, n->arc + AHEAD_CM, p.x, p.y, &p.yaw);
    }
    r.on = true;
    r.seen = p.at;
    r.lane = n->lane;
    r.arc = n->arc;
    return true;
}

void Scene::navigate(Frame& f, const Pose& p) {
    Route& r = *route_;
    if (!follow(r, p)) {
        ++counts_.off_route;
        return;
    }
    const std::uint8_t limit = pack_.lanes[r.lanes[r.lane]].limit;
    if (limit != 0) f.limit = limit;                     // M2
    std::size_t next = r.lane + 1;                       // N5
    while (next < r.lanes.size() && pack_.lanes[r.lanes[next]].turn == 0) ++next;
    const bool turns = next < r.lanes.size();
    if (!turns && !r.goal) return;
    const auto dist = whole(std::max(0.0, (turns ? r.start[next] : *r.goal) - r.arc) / 10.0, 0, 4294967295.0);
    if (!dist) {
        ++counts_.out_of_range;
        return;
    }
    if (!turns) {
        f.turn = WireTurn{4, static_cast<std::uint32_t>(*dist)};
        return;
    }
    const Lane& to = pack_.lanes[r.lanes[next]];
    f.turn = WireTurn{to.turn, static_cast<std::uint32_t>(*dist)};
    if (to.name_len == 0) return;
    f.street = street_of(pack_.text.substr(to.name_off, to.name_len));
    if (!f.street) ++counts_.out_of_range;
}

// --- the lists --------------------------------------------------------------------------------------------------------

namespace {

// The car frame of a datagram's own pose, so that a reader that turns a point back by that pose gets the map's.
struct CarFrame {
    double x, y, c, s;
    explicit CarFrame(const WirePose& p)
        : x(p.x), y(p.y), c(std::cos(p.heading * PI / 18000.0)), s(std::sin(p.heading * PI / 18000.0)) {}
    std::pair<double, double> of(double mx, double my) const {
        return {(mx - x) * c + (my - y) * s, (my - y) * c - (mx - x) * s};
    }
};

}  // namespace

// L1: the path from its point nearest the car on, a point every 2 m.
void Scene::add_path(Frame& f, std::int64_t now) {
    if (!path_) return;
    const auto& pts = *path_;
    const auto length = [&pts](std::size_t k) { return std::hypot(pts[k + 1].first - pts[k].first, pts[k + 1].second - pts[k].second); };
    std::size_t seg = 0;
    Foot at{0, std::numeric_limits<double>::infinity()};
    for (std::size_t k = 0; k + 1 < pts.size(); ++k) {
        const double len = length(k);
        if (len == 0.0) continue;
        const Foot g = foot(pts[k].first, pts[k].second, pts[k + 1].first, pts[k + 1].second, len, 0.0, len, f.pose->x, f.pose->y);
        if (g.dist < at.dist - EPS_CM) {
            at = g;
            seg = k;
        }
    }
    if (!std::isfinite(at.dist)) return;
    const CarFrame car(*f.pose);
    WirePath out{age_ms(now, path_at_), {}};
    double next = at.arc;                                // the next point's arc on segment k
    for (std::size_t k = seg; k + 1 < pts.size(); ++k) {
        const double len = length(k);
        for (; len > 0.0 && next <= len + EPS_CM && out.points.size() < PATH_MAX; next += PATH_STEP_CM) {
            const double t = next / len;
            const auto p = car.of(pts[k].first + (pts[k + 1].first - pts[k].first) * t,
                                  pts[k].second + (pts[k + 1].second - pts[k].second) * t);
            const auto x = whole(p.first, -32768, 32767), y = whole(p.second, -32768, 32767);
            if (!x || !y) {
                ++counts_.out_of_range;
                return;
            }
            out.points.emplace_back(static_cast<std::int16_t>(*x), static_cast<std::int16_t>(*y));
        }
        next -= len;
    }
    if (out.points.size() >= PATH_MIN) f.path = std::move(out);
}

// L2 and L3: the objects within 150 m, nearest first; the limit of 32 is cut_to_fit's.
void Scene::add_objects(Frame& f, std::int64_t now) {
    if (!objects_) return;
    const CarFrame car(*f.pose);
    std::vector<std::pair<double, WireObject>> near;
    for (const ObjectMsg& o : *objects_) {
        const auto p = car.of(o.x * 100.0, o.y * 100.0);
        const double dist = std::hypot(p.first, p.second);
        if (dist > OBJECT_RANGE_CM) continue;
        const int turned = *heading_of(o.yaw) - f.pose->heading;
        near.emplace_back(dist, WireObject{class_of(o.label), static_cast<std::int16_t>(std::lround(p.first)),
                                           static_cast<std::int16_t>(std::lround(p.second)),
                                           static_cast<std::uint16_t>(turned < 0 ? turned + 36000 : turned), size_dm(o.length),
                                           size_dm(o.width), size_dm(o.height)});
    }
    std::stable_sort(near.begin(), near.end(), [](const auto& a, const auto& b) { return a.first < b.first; });
    f.objects = WireObjects{age_ms(now, objects_at_), {}};
    for (const auto& n : near) f.objects->items.push_back(n.second);
    if (!objects_lost_) return;
    f.cut = true;                                        // S3: an object is missing, and the reader is told
    if (near.empty()) f.objects.reset();                 // a count of 0 would say "sees nothing"
}

// --- the tick ---------------------------------------------------------------------------------------------------------

std::string Scene::tick(std::int64_t now, std::int64_t wall, bool clock_synced) {
    Frame f;
    f.seq = ++seq_;
    f.mono_ns = static_cast<std::uint64_t>(now);
    f.simulated = true;                                  // S1: nothing clears it
    f.map_id = pack_.map_id;
    const bool paced = with_wall(now);
    if (pose_ && now - pose_->at <= POSE_MAX_AGE_NS) {   // P1
        f.pose = pose_->wire;
        f.pose->age = age_ms(now, pose_->at);
        if (!paced) {                                    // T1: the reader moves the car on by them, in wall seconds
            const auto v = static_cast<std::uint16_t>(f.pose->speed);
            f.extra.push_back({SEC_SPEED, 1, f.pose->age, {static_cast<char>(v & 0xFF), static_cast<char>(v >> 8), 0, 0}});
            f.pose->speed = f.pose->yaw = 0;
        }
        add_path(f, now);
        add_objects(f, now);
    }
    if (route_ && state_ == ROUTE_SET) {                 // N1
        f.route_id = route_->id;
        if (f.pose) navigate(f, *pose_);
        if (remaining_ && remaining_at_ >= route_->at) {                             // R1
            f.remaining = remaining_;
            f.remaining->age = age_ms(now, remaining_at_);
            if (clock_synced && paced && remaining_->time_s < 86400) {                        // R2, T1
                const std::int64_t then = (wall - (now - remaining_at_)) / NS_PER_S + remaining_->time_s;
                const std::int64_t minute = (then / 60 + utc_offset_min_) % 1440;
                f.arrival = static_cast<std::uint16_t>(minute < 0 ? minute + 1440 : minute);
            }
        }
    } else if (route_ && state_ == ROUTE_ARRIVED && state_at_ >= route_->at) {       // N2
        f.route_id = route_->id;
        f.turn = WireTurn{4, 0};
    }
    cut_to_fit(f);
    ++counts_.datagrams;
    if (f.cut) ++counts_.cut;
    return encode(f);
}

}  // namespace scene
}  // namespace sdv
