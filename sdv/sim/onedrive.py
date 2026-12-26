#!/usr/bin/env python3
"""onedrive.py -- one made-up drive for every screen, from one sigsim CAN recording (sdv/sim).

    onedrive.py make --log sigsim.log --out DIR        the road, its pack and the two recordings, all on the log's time line
    onedrive.py wait-can [--can vcan0] [--seconds S]   ends when the first frame is on the bus: the senders' common start

The CAN log is the only input. It gives the needle its values; make works out from the same frames where the car is and writes
what the other two senders replay, so that the needle, the street and the takeover belong to one drive:

    map.osm          a road laid under the car's own track: two lanes, one junction, the yard the car backs into (Lanelet2 text)
    <map id>.qcm     its pack, by sdv/mappack/lanelet_pack.py
    scene.jsonl      sdv-scene-send's recording (sdv/cpp/scene/README.md): pose, route, path, other cars, remaining, arrival; its
                     first line names the drive, by the log's sha256, and sdv/vehicle plays it beside no other log
    drive.jsonl      sdv-drive-state's recording (sdv/cpp/drivestate/README.md): manual, engaged, the takeover, manual
    drive.json       what it is made of (sha256 of each file), and its moments in ms from the log's first frame

EVERYTHING BUT THE CAN LOG IS MADE UP: the road, the names on it, the other cars, the route and Autoware's states. drive.json, the
map's generator, the pack's credit and the street's name say so, and sdv-scene-send sets the simulated mark on every datagram.

THE PLACE is the integral of the log's own signals, speed and yaw rate, frame by frame (each taken as linear between two frames),
from x 0, y 0, heading 0. One pose is written for each dynamics frame, with that frame's speed and yaw rate as they are. Distances
and times are therefore the CAN file's within PLACE_BOUND_M; they are not the simulator's own place, since the signals are rounded.

THE MOMENTS come from the log alone. "Hard brake" is the strongest deceleration in it, at least HARD_MPS2, which must end at a
standstill. Autoware is engaged when the car first cruises, asks the driver to take over in the frame the hard brake begins in, and
the driver has the car when the gear leaves D after it; the route's goal is where the car stands then. The car in front stops there
before it, and is the brake's reason.

It is made for sigsim's trip: one turn on the way to the hard brake, straight before and after it. Another log is refused
(DriveError), as is a DIR that exists or lies in the repository. The same log gives the same files, byte for byte, on one platform.
Python 3.11 or later, standard library only; wait-can needs Linux and none of the repository's other files.

Does not demonstrate: a drive of Autoware's, a perception, a real road, or any timing. The senders start together only as well as
the shell starts them; none of them follows the others' clock.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import socket
import sys
import time
from bisect import bisect_right
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

HERE = Path(__file__).resolve().parent
SDV = HERE.parent
DBC = SDV / "vss" / "slice.dbc"
DYNAMICS, GEAR = ("LongVel", "LongAccel", "SteerAngleRow1", "YawRate"), "CurrentGear"

# Design values. None of them is a measurement.
PLACE_BOUND_M = 0.02           # a pose against the integral of the log's speed and yaw rate; its distance against the speed's
HARD_MPS2 = 3.0                # the least deceleration that counts as the hard brake; sigsim's approach to its turn is gentler
GAP_MAX_MS = 100               # two dynamics frames further apart are no drive to integrate
STREAM_MS = 100                # the path, the other cars, the remaining values and the heartbeat
TRANSITION_MS = 500            # Autoware's change to AUTONOMOUS
LANE_M = 3.5
BEHIND_M, AHEAD_M, CROSSING_M, YARD_M = 60.0, 120.0, 20.0, 6.0      # road behind the start, past the goal, across the junction, in the yard
PATH_MAX_M, PATH_STEP_M = 130.0, 2.0
CAR, TRUCK = 1, 2              # Autoware's labels
CAR_SIZE, TRUCK_SIZE = (4.5, 1.8, 1.5), (8.5, 2.5, 3.3)
LEAD_GAP_M = 10.0              # from the car's rear axle to the middle of the car in front, both standing
LEAD_MPS, LEAD_ACCEL, LEAD_BRAKE, LEAD_STANDS_MS = 12.0, 2.5, 4.0, 1000      # its top speed; it stands so long after the hard brake began
ONCOMING_MPS, TRUCK_MPS = 13.0, 8.0
SET, ARRIVED = 2, 3                                    # /api/routing/state
STOP, AUTONOMOUS = 1, 2                                # /api/operation_mode/state
NORMAL, OPERATING, SUCCEEDED = 1, 2, 3                 # /api/fail_safe/mrm_state
BY_AUTOWARE, BY_HAND = 1, 4                            # /vehicle/status/control_mode: AUTONOMOUS, MANUAL
ROAD, STREET, CREDIT = "Made-up Road", "Made-up Street", "Made-up map (sdv/sim/onedrive.py)"
ABOUT = "A made-up drive over a made-up road, from one simulated CAN log. No vehicle, no map of a place, no perception."

Point = Tuple[float, float]
_FRAME = re.compile(r"\((\d+)\.(\d{6})\) \S+ ([0-9A-F]{3})#([0-9A-F]{16})")


class DriveError(Exception):
    """The log is not one this can make a drive of; the message says why."""


# --- the CAN log -----------------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Frame:
    t: int                     # ms from the log's first frame
    v: float                   # m/s
    a: float                   # m/s^2
    steer: float               # degrees
    yaw: float                 # degrees/s


def _signals() -> Dict[str, Tuple[int, int, int, float, float]]:
    """slice.dbc's signals: (CAN id, first bit, length, factor, offset), by generate.py's reader of that file."""
    sys.path.insert(0, str(DBC.parent))
    import generate
    dbc = generate.parse_dbc(DBC.read_text(encoding="utf-8"))
    out = {}
    for name in (*DYNAMICS, GEAR):
        m = dbc["messages"][dbc["signal_message"][name]]
        s = m["signals"][name]
        if not s["little_endian"] or not s["signed"]:
            raise DriveError("slice.dbc: %s is not a little-endian signed signal" % name)
        out[name] = (m["id"], s["start"], s["length"], s["factor"], s["offset"])
    return out


def _value(data: bytes, sig: Tuple[int, int, int, float, float]) -> float:
    _id, start, length, factor, offset = sig
    raw = int.from_bytes(data, "little") >> start & (1 << length) - 1
    return (raw - (1 << length) if raw >> (length - 1) else raw) * factor + offset


def read_log(text: str) -> Tuple[List[Frame], List[Tuple[int, int]]]:
    """A candump log: its dynamics frames and its gear changes [(ms, gear)], the first gear among them."""
    sig = _signals()
    dyn_id, gear_id = sig[DYNAMICS[0]][0], sig[GEAR][0]
    frames: List[Frame] = []
    gears: List[Tuple[int, int]] = []
    first: Optional[int] = None
    last = 0
    for n, line in enumerate(text.splitlines(), 1):
        m = _FRAME.fullmatch(line)
        if m is None or int(m.group(3), 16) not in (dyn_id, gear_id):
            raise DriveError("line %d is not a frame of slice.dbc in a candump log" % n)
        us = int(m.group(1)) * 1000000 + int(m.group(2))
        first = us if first is None else first
        t, data = (us - first) // 1000, bytes.fromhex(m.group(4))
        if t < last:
            raise DriveError("line %d is earlier than the line before it" % n)
        last = t
        if int(m.group(3), 16) == gear_id:
            g = round(_value(data, sig[GEAR]))
            if not gears or gears[-1][1] != g:
                gears.append((t, g))
            continue
        if frames and not 0 < t - frames[-1].t <= GAP_MAX_MS:
            raise DriveError("line %d: the dynamics frames are not a steady stream" % n)
        frames.append(Frame(t, *(_value(data, sig[k]) for k in DYNAMICS)))
    if len(frames) < 2 or not gears:
        raise DriveError("the log holds no drive")
    return frames, gears


# --- the track and its moments -----------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Pose:
    x: float
    y: float
    yaw: float                 # rad
    s: float                   # m driven so far, forward and backward alike


def track(frames: Sequence[Frame]) -> List[Pose]:
    """The place at each frame, the integral of the frames' speed and yaw rate."""
    out = [Pose(0.0, 0.0, 0.0, 0.0)]
    for a, b in zip(frames, frames[1:]):
        dt, p = (b.t - a.t) / 1000.0, out[-1]
        step, turned = (a.v + b.v) / 2 * dt, math.radians((a.yaw + b.yaw) / 2 * dt)
        mid = p.yaw + turned / 2
        out.append(Pose(p.x + step * math.cos(mid), p.y + step * math.sin(mid), p.yaw + turned, p.s + abs(step)))
    return out


@dataclass(frozen=True)
class Moments:
    """Indices of frames."""
    cruise: int                # the car first stops accelerating: Autoware is engaged
    slows: int                 # ... and slows down for the turn
    turn_in: int
    turn_out: int
    brake: int                 # the hard brake's first frame: the takeover
    stand: int                 # the standstill at its end
    taken: int                 # the gear has left D: the driver has the car, and it has arrived
    back: Tuple[int, int]      # the first and last frame of the way backward; (0, 0) without one


def moments(frames: Sequence[Frame], gears: Sequence[Tuple[int, int]]) -> Moments:
    n = len(frames)

    def first(start: int, what: str, test: Any) -> int:
        for i in range(start, n):
            if test(frames[i]):
                return i
        raise DriveError("the log is not a trip of sigsim's: no " + what)

    hardest = min(range(n), key=lambda i: frames[i].a if frames[i].v > 0 else 0.0)
    if frames[hardest].a > -HARD_MPS2:
        raise DriveError("the log has no brake of %g m/s^2 or more" % HARD_MPS2)
    brake = hardest
    while brake > 0 and frames[brake - 1].a <= -HARD_MPS2:
        brake -= 1
    stand = first(hardest, "standstill after the hard brake", lambda f: f.v <= 0)
    if any(f.a >= 0 for f in frames[brake:stand]):
        raise DriveError("the hard brake does not end at a standstill")
    left = [t for t, g in gears if g <= 0 and t >= frames[stand].t]
    if not left:
        raise DriveError("the gear does not leave D after the hard brake")
    taken = first(stand, "frame after the gear left D", lambda f: f.t >= left[0])
    launch = first(0, "launch", lambda f: f.v > 0)
    cruise = first(launch, "cruise", lambda f: f.a <= 0)
    steered = [i for i in range(brake) if frames[i].steer != 0]
    if not steered or steered[-1] - steered[0] + 1 != len(steered) or any(f.steer or f.v < 0 for f in frames[steered[-1] + 1:stand]):
        raise DriveError("the way to the hard brake is not one turn between two straights")
    turn_in, turn_out = steered[0] - 1, steered[-1] + 1
    slows = first(cruise, "approach to the turn", lambda f: f.a < 0)
    if not launch < cruise < slows < turn_in < turn_out < brake < stand <= taken:
        raise DriveError("the trip's parts are not in sigsim's order")
    backward = [i for i, f in enumerate(frames) if f.v < 0]
    if backward and backward[0] < taken:
        raise DriveError("the car goes backward before the driver has taken it")
    return Moments(cruise, slows, turn_in, turn_out, brake, stand, taken, (backward[0] - 1, min(backward[-1] + 1, n - 1)) if backward else (0, 0))


# --- lines and the road ------------------------------------------------------------------------------------------------------

@dataclass
class Line:
    """A polyline by its arc [m]."""
    points: List[Point]
    arc: List[float] = field(default_factory=lambda: [0.0])

    def __post_init__(self) -> None:
        for a, b in zip(self.points, self.points[1:]):
            self.arc.append(self.arc[-1] + math.dist(a, b))

    @property
    def length(self) -> float:
        return self.arc[-1]

    def at(self, s: float) -> Tuple[float, float, float]:
        """x, y and heading at s, which is held on the line."""
        s = min(max(s, 0.0), self.length)
        i = min(bisect_right(self.arc, s), len(self.points) - 1) - 1
        (x0, y0), (x1, y1) = self.points[i], self.points[i + 1]
        k = (s - self.arc[i]) / (self.arc[i + 1] - self.arc[i])
        return x0 + k * (x1 - x0), y0 + k * (y1 - y0), math.atan2(y1 - y0, x1 - x0)


def _along(p: Pose, ahead: float) -> Pose:
    return Pose(p.x + ahead * math.cos(p.yaw), p.y + ahead * math.sin(p.yaw), p.yaw, p.s)


def _beside(ref: Sequence[Pose], left: float) -> List[Point]:
    return [(p.x - left * math.sin(p.yaw), p.y + left * math.cos(p.yaw)) for p in ref]


def _thinned(ref: Sequence[Pose], every: float) -> List[Pose]:
    out = [ref[0]]
    for p in ref[1:-1]:
        if math.dist((p.x, p.y), (out[-1].x, out[-1].y)) >= every and math.dist((p.x, p.y), (ref[-1].x, ref[-1].y)) >= every:
            out.append(p)
    return [*out, ref[-1]]


@dataclass
class Road:
    """The parts as reference lines, each the middle of the car's lane: the road to the junction, the turn, across it, and the two beyond."""
    to: List[Pose]
    turn: List[Pose]
    across: List[Pose]
    on: List[Pose]
    straight: List[Pose]
    yard: List[Pose]

    def way(self, parts: Sequence[Sequence[Pose]], left: float = 0.0) -> Line:
        ref = [p for i, part in enumerate(parts) for p in (part if i == 0 else part[1:])]
        return Line(_beside(ref, left))


ROUTE_LANES = (101, 103, 107)        # the lanes the route takes: the road, the turn, the street


def road_of(poses: Sequence[Pose], m: Moments) -> Road:
    here, there = poses[m.turn_in], poses[m.turn_out]
    crossed = _along(here, CROSSING_M)
    back = list(poses[m.back[0]:m.back[1] + 1])[::-1]                  # from the yard to the street, as a car leaves it
    return Road(to=[_along(poses[0], -BEHIND_M), here], turn=_thinned(poses[m.turn_in:m.turn_out + 1], 0.5), across=[here, crossed],
                on=[there, _along(there, poses[m.stand].s - there.s + AHEAD_M)], straight=[crossed, _along(crossed, AHEAD_M)],
                yard=[_along(back[0], -YARD_M), *_thinned(back, 0.5)] if len(back) > 1 else [])


def osm_of(road: Road, limit_kmh: int) -> str:
    """The road as a Lanelet2 file: local_x and local_y in metres. The car's lane has odd ids, the opposite one the next even id."""
    nodes: Dict[Tuple[str, str], int] = {}
    ways: List[str] = []
    lanes: List[str] = []

    def way(points: Sequence[Point], kind: str, subtype: str) -> int:
        refs: List[int] = []
        for x, y in points:
            i = nodes.setdefault(("%.2f" % (x + 0.0), "%.2f" % (y + 0.0)), len(nodes) + 1)
            if not refs or refs[-1] != i:
                refs.append(i)
        wid = 1001 + len(ways)
        tags = "<tag k='type' v='%s'/>" % kind + ("<tag k='subtype' v='%s'/>" % subtype if subtype else "")
        ways.append("<way id='%d'>%s%s</way>\n" % (wid, "".join("<nd ref='%d'/>" % r for r in refs), tags))
        return wid

    def lane(lid: int, left: int, right: int, name: str) -> None:
        tags = {"type": "lanelet", "subtype": "road", "speed_limit": str(limit_kmh), "location": "urban", "one_way": "yes", "name": name}
        lanes.append("<relation id='%d'><member type='way' role='left' ref='%d'/><member type='way' role='right' ref='%d'/>%s</relation>\n"
                     % (lid, left, right, "".join("<tag k='%s' v='%s'/>" % kv for kv in tags.items())))

    for lid, ref, painted, name in ((101, road.to, True, ROAD), (103, road.turn, False, STREET), (105, road.across, False, ROAD),
                                    (107, road.on, True, STREET), (109, road.straight, True, ROAD)):
        right, middle, left = (way(_beside(ref, at), "line_thin" if painted else "virtual", sub if painted else "")
                               for at, sub in ((-LANE_M / 2, "solid"), (LANE_M / 2, "dashed"), (LANE_M * 3 / 2, "solid")))
        lane(lid, middle, right, name)
        lane(lid + 1, middle, left, name)
    if road.yard:
        lane(111, way(_beside(road.yard, LANE_M / 2), "virtual", ""), way(_beside(road.yard, -LANE_M / 2), "virtual", ""), "")
    rows = ["<node id='%d' lat='0' lon='0'><tag k='local_x' v='%s'/><tag k='local_y' v='%s'/></node>\n" % (i, x, y) for (x, y), i in nodes.items()]
    return "<?xml version='1.0' encoding='UTF-8'?>\n<osm version='0.6' generator='onedrive.py, a made-up road'>\n%s</osm>\n" % "".join(
        rows + ways + lanes)


# --- the other cars ------------------------------------------------------------------------------------------------------------

@dataclass
class Other:
    """A vehicle that follows a line: its label, its size, and its arc at a time [ms], which may lie off the line: then it is not there."""
    label: int
    size: Tuple[float, float, float]
    line: Line
    arc: Any


def others_of(road: Road, frames: Sequence[Frame], poses: Sequence[Pose], m: Moments) -> List[Other]:
    own = road.way((road.to, road.turn, road.on))
    stops_at = own.length - AHEAD_M + LEAD_GAP_M
    stands, starts = frames[m.brake].t + LEAD_STANDS_MS, frames[m.turn_out].t
    whole = (stands - starts) / 1000.0
    top = min(LEAD_MPS, whole / (1 / LEAD_ACCEL + 1 / LEAD_BRAKE))      # a short way leaves no time for the full speed
    up, down = top / LEAD_ACCEL, top / LEAD_BRAKE
    waits_at = stops_at - top * (whole - (up + down) / 2)
    if waits_at < own.length - Line(_beside(road.on, 0.0)).length + LEAD_GAP_M:
        raise DriveError("the car in front would stand in the turn")

    def lead(t: float) -> float:
        since, left = max(0.0, (t - starts) / 1000.0), max(0.0, (stands - t) / 1000.0)
        if since < up:
            return waits_at + LEAD_ACCEL * since * since / 2
        if left < down:
            return stops_at - LEAD_BRAKE * left * left / 2
        return waits_at + top * (since - up / 2)

    def meets(line: Line, at: Pose, t0: float, v: float) -> Any:
        """The arc of one that passes the place `at` at t0."""
        s0 = min((k * 0.25 for k in range(int(line.length * 4))), key=lambda s: math.dist(line.at(s)[:2], (at.x, at.y)))
        return lambda t: s0 + v * (t - t0) / 1000.0

    first, second = (m.cruise + m.slows) // 2, (m.turn_out + m.brake) // 2
    ahead = Line(road.way((road.to, road.across, road.straight), LANE_M).points[::-1])
    round_it = Line(road.way((road.to, road.turn, road.on), LANE_M).points[::-1])
    return [Other(CAR, CAR_SIZE, own, lead), Other(CAR, CAR_SIZE, ahead, meets(ahead, poses[first], frames[first].t, ONCOMING_MPS)),
            Other(TRUCK, TRUCK_SIZE, round_it, meets(round_it, poses[second], frames[second].t, TRUCK_MPS))]


# --- the two recordings ----------------------------------------------------------------------------------------------------------

def _r(v: float) -> float:
    return round(v, 3) + 0.0                              # no -0.0


def _text(lines: List[Dict[str, Any]]) -> str:
    return "".join(json.dumps(x, separators=(",", ":")) + "\n" for x in sorted(lines, key=lambda x: x["t"]))


def scene_lines(frames: Sequence[Frame], poses: Sequence[Pose], m: Moments, road: Road, digest: str) -> List[Dict[str, Any]]:
    """sdv-scene-send's recording. Up to the driver's taking over there are a path and remaining values, both to the goal."""
    goal, end, taken = poses[m.stand], frames[-1].t, frames[m.taken].t
    out: List[Dict[str, Any]] = [
        {"t": 0, "type": "drive", "id": digest},
        {"t": 0, "type": "route", "frame": "map", "uuid": digest[:32], "lanes": list(ROUTE_LANES), "goal": [_r(goal.x), _r(goal.y)]},
        {"t": 0, "type": "route_state", "state": SET}]
    out += [{"t": f.t, "type": "pose", "frame": "map", "x": _r(p.x), "y": _r(p.y), "yaw": round(p.yaw, 6) + 0.0, "speed": _r(f.v),
             "yaw_rate": round(math.radians(f.yaw), 6) + 0.0} for f, p in zip(frames, poses)]
    others = others_of(road, frames, poses, m)
    stamps = [f.t for f in frames]
    way = Line([(p.x, p.y) for p in _thinned(poses[:m.stand + 1], 0.25)])
    scale = way.length / goal.s                           # the thinned line is shorter than the way driven by next to nothing
    for t in range(0, end + 1, STREAM_MS):
        rows = []
        for o in others:
            s = o.arc(t)
            if 0 <= s <= o.line.length:
                x, y, yaw = o.line.at(s)
                rows.append([o.label, _r(x), _r(y), round(yaw, 4) + 0.0, *o.size])
        out.append({"t": t, "type": "objects", "frame": "map", "objects": rows})
        if t >= taken:
            continue
        s = poses[bisect_right(stamps, t) - 1].s
        out.append({"t": t, "type": "remaining", "distance": _r(max(0.0, goal.s - s)), "time": _r(max(0, frames[m.stand].t - t) / 1000.0)})
        at = min(s * scale, way.length)
        n = int(min(PATH_MAX_M, way.length - at) / PATH_STEP_M)
        points = [way.at(at + k * PATH_STEP_M)[:2] for k in range(n + 1)] + ([way.points[-1]] if way.length - at < PATH_MAX_M else [])
        out.append({"t": t, "type": "path", "frame": "map", "points": [[_r(x), _r(y)] for x, y in points]})
    out += [{"t": taken, "type": "route_state", "state": ARRIVED}, {"t": end, "type": "end"}]
    return out


def drive_lines(frames: Sequence[Frame], m: Moments) -> List[Dict[str, Any]]:
    """sdv-drive-state's recording. At the standstill Autoware's own stop is done and its mode is STOP, its control still on: the request
    stands until the driver takes the car (that program's rule D4). The vehicle says so, with its report MANUAL, and Autoware's
    control goes off with it: control off without the report would end nothing. The mode stays, and so does the MRM state, since the
    fault that began it is still there."""
    def mode(t: int, value: int, control: bool, transition: bool = False) -> Dict[str, Any]:
        return {"t": t, "type": "mode", "mode": value, "control": control, "transition": transition}

    def mrm(t: int, state: int) -> Dict[str, Any]:
        return {"t": t, "type": "mrm", "state": state}

    def control(t: int, report: int) -> Dict[str, Any]:
        return {"t": t, "type": "control", "report": report}

    cruise, brake, stand, taken, end = (frames[i].t for i in (m.cruise, m.brake, m.stand, m.taken, -1))
    if cruise + TRANSITION_MS >= brake:
        raise DriveError("the cruise is too short to engage in")
    return [{"t": 0, "type": "heartbeat"}, control(0, BY_HAND), mode(0, STOP, False), mrm(0, NORMAL),
            control(cruise, BY_AUTOWARE), mode(cruise, AUTONOMOUS, True, True), mode(cruise + TRANSITION_MS, AUTONOMOUS, True),
            mrm(brake, OPERATING), mode(stand, STOP, True), mrm(stand, SUCCEEDED),
            control(taken, BY_HAND), mode(taken, STOP, False)] + [{"t": t, "type": "heartbeat"} for t in range(STREAM_MS, end + 1, STREAM_MS)] + [
            {"t": end, "type": "end"}]


# --- the files -------------------------------------------------------------------------------------------------------------------

def make(log: Path, out: Path) -> Dict[str, Any]:
    """Write DIR; the content of its drive.json."""
    raw = log.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    try:
        frames, gears = read_log(raw.decode("ascii"))
    except UnicodeDecodeError:
        raise DriveError("the log is not a candump log") from None
    poses, m = track(frames), moments(frames, gears)
    road = road_of(poses, m)
    top = max(f.v for f in frames) * 3.6
    scene, drive = _text(scene_lines(frames, poses, m, road, digest)), _text(drive_lines(frames, m))
    osm = osm_of(road, math.ceil(top / 10) * 10)
    sys.path.insert(0, str(SDV / "mappack"))
    import lanelet_pack
    out.mkdir(parents=True)
    files = {"map.osm": osm.encode("utf-8"), "scene.jsonl": scene.encode("ascii"), "drive.jsonl": drive.encode("ascii")}
    for name, data in files.items():
        (out / name).write_bytes(data)
    pack = lanelet_pack.convert(str(out / "map.osm"), sha256=hashlib.sha256(files["map.osm"]).hexdigest(), credit=CREDIT)
    files[pack.file_name] = pack.pack
    (out / pack.file_name).write_bytes(pack.pack)

    def middle(a: int, b: int) -> int:
        return (frames[a].t + frames[b].t) // 2

    about = {"about": ABOUT, "made_up": True, "log_sha256": digest, "pack": pack.file_name,
             "files": {name: hashlib.sha256(data).hexdigest() for name, data in sorted(files.items())},
             "place_bound_m": PLACE_BOUND_M,
             "moments_ms": {"engaged": frames[m.cruise].t + TRANSITION_MS, "turn_in": frames[m.turn_in].t, "turn_out": frames[m.turn_out].t,
                            "takeover": frames[m.brake].t, "standstill": frames[m.stand].t, "arrived": frames[m.taken].t, "end": frames[-1].t},
             "look_ms": {"driving": middle(m.cruise, m.slows), "car_ahead": middle(m.turn_out, m.brake), "takeover": middle(m.brake, m.stand),
                         "arrival": middle(m.taken, m.back[0]) if m.back[0] else (frames[m.taken].t + frames[-1].t) // 2}}
    (out / "drive.json").write_bytes((json.dumps(about, indent=1) + "\n").encode("ascii"))
    return about


def wait_can(name: str, seconds: float) -> bool:
    """True at the first frame on the interface, which need not be there yet; False when none has come in `seconds`."""
    if not sys.platform.startswith("linux"):
        raise DriveError("wait-can needs Linux")
    end = time.monotonic() + seconds
    with socket.socket(socket.AF_CAN, socket.SOCK_RAW, socket.CAN_RAW) as s:
        while True:
            try:
                s.bind((name,))
                break
            except OSError:
                if time.monotonic() >= end:
                    return False
                time.sleep(0.05)
        while time.monotonic() < end:
            s.settimeout(max(0.01, end - time.monotonic()))
            try:
                s.recv(16)
                return True
            except socket.timeout:
                return False
            except OSError:                               # the interface went down and may come back
                time.sleep(0.05)
    return False


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="One made-up drive for every screen, from one sigsim CAN recording.", allow_abbrev=False)
    sub = ap.add_subparsers(dest="cmd", required=True)
    mk = sub.add_parser("make", allow_abbrev=False)
    mk.add_argument("--log", type=Path, required=True, help="a sigsim recording's sigsim.log")
    mk.add_argument("--out", type=Path, required=True, help="a directory that does not exist yet, outside the repository")
    wt = sub.add_parser("wait-can", allow_abbrev=False)
    wt.add_argument("--can", default="vcan0")
    wt.add_argument("--seconds", type=float, default=300.0)
    a = ap.parse_args(argv)
    try:
        if a.cmd == "wait-can":
            if wait_can(a.can, a.seconds):
                return 0
            print("onedrive.py: no frame came", file=sys.stderr)
            return 1
        sys.path.insert(0, str(HERE))
        import sigsim
        if sigsim.inside_repo(a.out):
            raise DriveError("--out lies in the repository: a recording belongs outside it")
        if a.out.exists():
            raise DriveError("--out is there already: a drive is never rewritten")
        about = make(a.log, a.out)
    except (DriveError, OSError) as e:
        print("onedrive.py: %s" % (e if isinstance(e, DriveError) else e.strerror), file=sys.stderr)
        return 1
    print(json.dumps({"made_up": True, "pack": about["pack"], "moments_ms": about["moments_ms"]}))
    return 0


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    sys.exit(main())
