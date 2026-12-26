// scene_core.hpp -- the QM feed's sender without its input and output (sdv/cpp/scene; CL-Q2, sdv/cluster/QM-FEED.md).
//
// The map pack's reader (QCM1), the datagram's encoder (QCQ1) with its cut rule, and Scene: the last message of each
// kind with its arrival, turned into one datagram per tick. The rules are the README's table; the code names them by
// their letter. C++17 and its standard library only: no ROS header, file, socket or clock. Every time is an argument, so
// the replay sender and a live node use it unchanged.
//
// Inputs are SI units (m, rad, s) in the frame the message names; only frame "map" is taken. Outputs are the wire's.
#ifndef SDV_SCENE_CORE_HPP
#define SDV_SCENE_CORE_HPP

#include <cstddef>
#include <cstdint>
#include <optional>
#include <string>
#include <utility>
#include <vector>

namespace sdv {
namespace scene {

// --- the map pack, QCM1 -----------------------------------------------------------------------------------------------

constexpr std::size_t PACK_MAX_BYTES = 524288;

struct Line {
    std::uint32_t first;
    std::uint16_t count;
    std::uint8_t kind;
};
struct Building {
    std::uint32_t first;
    std::uint16_t count, height_dm;
};
struct Lane {
    std::uint32_t id, first;
    std::uint16_t count;
    std::uint8_t turn, limit;                            // turn: 0 none, 1 left, 2 right, 3 U-turn; limit km/h, 0 none
    std::uint32_t length_cm, name_off;
    std::uint8_t name_len;
    std::uint32_t first_succ;
    std::uint16_t succ_count;
};
struct Pack {
    std::uint32_t map_id = 0, length = 0, credit_len = 0;
    std::vector<Line> lines;
    std::vector<Building> buildings;
    std::vector<Lane> lanes;                             // rising id
    std::vector<std::uint32_t> succs;
    std::vector<std::pair<std::int32_t, std::int32_t>> points;       // cm, map frame
    std::string text;
};

// 0 and *out, or the first refusal by cl_map.h's CL_MAP_REFUSE_* number, *out left as it was.
int open_pack(const std::string& bytes, Pack& out);

// The map id of a lanelet2_map.osm: its sha256's first four bytes, little-endian, 0 taken as 1. 0 for no sha256.
std::uint32_t map_id_of(const std::string& sha256_hex);

// FNV-1a 32 over the route's key bytes (its uuid; its header stamp where there is none), then each preferred lane id as
// u64 little-endian; 0 taken as 1.
std::uint32_t route_id_of(const std::string& key, const std::vector<std::int64_t>& lanes);

// --- the datagram, QCQ1 -----------------------------------------------------------------------------------------------

constexpr std::size_t MAX_BYTES = 1200;
constexpr std::uint8_t SEC_SPEED = 3;                    // the car's speed when the pose's is 0 by T1
constexpr std::size_t PATH_MIN = 2, PATH_MAX = 60, OBJECTS_MAX = 32, SECTIONS_MAX = 8, STREET_MAX = 40;

struct WirePose {
    std::int32_t x, y;
    std::uint16_t heading;
    std::int16_t speed, yaw;
    std::uint16_t age;
};
struct WireTurn {
    std::uint8_t type;                                   // 1 left, 2 right, 3 U-turn, 4 arrive
    std::uint32_t dist_dm;
};
struct WireRemaining {
    std::uint32_t dist_dm, time_s;
    std::uint16_t age;
};
struct WirePath {
    std::uint16_t age;
    std::vector<std::pair<std::int16_t, std::int16_t>> points;       // nearest first, at most PATH_MAX
};
struct WireObject {
    std::uint8_t cls;
    std::int16_t x, y;
    std::uint16_t heading;
    std::uint8_t length, width, height;
};
struct WireObjects {
    std::uint16_t age;
    std::vector<WireObject> items;                       // nearest first
};
struct WireSection {                                     // a type above 2, in rising order
    std::uint8_t type, count;
    std::uint16_t age;
    std::string body;                                    // a multiple of 4 bytes
};
// One datagram's values, each in the wire's range and present only beside what it needs (the caller's part).
struct Frame {
    std::uint64_t seq = 0, mono_ns = 0;
    bool simulated = false, cut = false;
    std::optional<std::uint32_t> map_id, route_id;
    std::optional<WirePose> pose;
    std::optional<WireTurn> turn;
    std::optional<WireRemaining> remaining;
    std::optional<std::uint16_t> arrival;
    std::optional<std::string> street;                   // 1..40 bytes
    std::optional<std::uint8_t> limit;
    std::optional<WirePath> path;
    std::optional<WireObjects> objects;
    std::vector<WireSection> extra;
};

// Rule C1: cuts f's lists until they fit, setting f.cut when anything went. max_bytes is the wire's but in a test.
void cut_to_fit(Frame& f, std::size_t max_bytes = MAX_BYTES);
std::string encode(const Frame& f);                      // a frame that fits

// --- the scene --------------------------------------------------------------------------------------------------------

struct PoseMsg {                                         // /localization/kinematic_state
    std::string frame;
    double x = 0, y = 0, yaw = 0, speed = 0, yaw_rate = 0;
};
struct RouteMsg {                                        // /planning/mission_planning/route
    std::string frame, key;                              // key: the uuid's bytes
    std::vector<std::int64_t> lanes;                     // each segment's preferred lanelet
    double goal_x = 0, goal_y = 0;
};
struct PathMsg {                                         // /planning/trajectory
    std::string frame;
    std::vector<std::pair<double, double>> points;
};
struct ObjectMsg {
    std::int64_t label = 0;                              // Autoware's ObjectClassification number
    double x = 0, y = 0, yaw = 0, length = 0, width = 0, height = 0;             // the box's centre and size
};
struct ObjectsMsg {                                      // /perception/object_recognition/detection/objects
    std::string frame;
    std::vector<ObjectMsg> items;
};
struct RemainingMsg {                                    // /planning/mission_remaining_distance_time
    double distance = 0, time = 0;
};
// T1: a /clock runs with the wall when it kept within CLOCK_OFF of the monotonic clock for a whole CLOCK_WINDOW, and its last
// message is at most CLOCK_SILENT old. Design values.
constexpr std::int64_t CLOCK_WINDOW_NS = 2000000000, CLOCK_OFF_NS = 40000000, CLOCK_SILENT_NS = 200000000;
constexpr int ROUTE_SET = 2, ROUTE_ARRIVED = 3;          // /api/routing/state

struct Counts {
    std::uint64_t datagrams = 0;
    std::uint64_t wrong_frame = 0;                       // messages not in frame "map"
    std::uint64_t out_of_range = 0;                      // values the wire cannot hold: once a message, or once a datagram
    std::uint64_t off_route = 0;                         // datagrams of a fresh pose with no place on the route that is set
    std::uint64_t cut = 0;                               // datagrams with b9
};

class Scene {
public:
    Scene(Pack pack, int utc_offset_min) : pack_(std::move(pack)), utc_offset_min_(utc_offset_min) {}

    // One message and the monotonic time it arrived [ns].
    void on_pose(std::int64_t at, const PoseMsg& m);
    void on_route(std::int64_t at, const RouteMsg& m);
    void on_route_state(std::int64_t at, int state);
    void on_path(std::int64_t at, const PathMsg& m);
    void on_objects(std::int64_t at, const ObjectsMsg& m);
    void on_remaining(std::int64_t at, const RemainingMsg& m);
    void on_clock(std::int64_t at, std::int64_t sim);    // /clock [ns]; never called where nothing publishes one

    // The next datagram, at monotonic time now and wall time wall [ns]; clock_synced is the kernel's word on the wall clock.
    std::string tick(std::int64_t now, std::int64_t wall, bool clock_synced);
    const Counts& counts() const { return counts_; }

private:
    struct Pose {
        std::int64_t at;
        double x, y, yaw;                                // cm, rad
        WirePose wire;
    };
    struct Route {
        std::int64_t at = 0;                             // when this id first arrived
        std::uint32_t id = 0;
        std::vector<std::size_t> lanes;                  // pack indices; empty when a lane is not in the pack
        std::vector<double> start;                       // the arc at each lane's start [cm]
        double length = 0;
        std::optional<double> goal;                      // the goal's arc
        bool on = false;                                 // a place was found once; then the next two hold it
        std::size_t lane = 0;                            // an index into lanes
        double arc = 0;
        std::int64_t seen = 0;                           // the arrival of the pose that gave the place
    };
    struct Near {
        std::size_t lane = 0;
        double arc = 0, dist = 0;
    };

    struct Clock {
        std::int64_t from_at, from_sim;                  // where the window began
        std::int64_t last_at;
        bool with_wall = false;
    };

    bool with_wall(std::int64_t now) const;
    std::optional<Near> nearest(const Route& r, std::size_t from_lane, double from_arc, double to_arc, double x, double y,
                                const double* yaw, bool first = false) const;
    bool follow(Route& r, const Pose& p) const;
    void navigate(Frame& f, const Pose& p);
    void add_path(Frame& f, std::int64_t now);
    void add_objects(Frame& f, std::int64_t now);

    Pack pack_;
    int utc_offset_min_;
    std::uint64_t seq_ = 0;
    Counts counts_;
    std::optional<Pose> pose_;
    std::optional<Route> route_;
    std::int64_t state_at_ = 0;
    int state_ = 0;
    std::int64_t path_at_ = 0, objects_at_ = 0, remaining_at_ = 0;
    std::optional<std::vector<std::pair<double, double>>> path_;     // cm
    std::optional<std::vector<ObjectMsg>> objects_;
    bool objects_lost_ = false;                          // the message held an object the wire cannot
    std::optional<WireRemaining> remaining_;
    std::optional<Clock> clock_;
};

}  // namespace scene
}  // namespace sdv

#endif
