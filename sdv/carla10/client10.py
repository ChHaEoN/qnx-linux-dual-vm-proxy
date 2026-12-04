#!/usr/bin/env python3
"""client10.py -- the project client of CARLA 1.0's native Autoware path: it spawns the ego and the two sensors whose output
becomes the kinematic state, ticks the world, publishes the detected objects and teleports the ego (sdv/carla10; SDV Phase
9's CARLA 1.0 switch). One process holds the carla 1.0 client and rclpy; it runs in a container of the client image
(sdv-carla10client, images.json's carla10client, under build_image.py's LAUNCH_ENV), mounted read-only from the export.

The switch's specification, its 3.1, 3.4-3.8 and section 6 (the project's local design notes; not in this tree).

    client10.py --scenario {t1,t3,t4,t5} [--host 127.0.0.1] [--port 2000] [--answer-s 420] [--max-ticks 0]

IN ORDER, every refusal before any effect it names:
  1. rclpy starts and the node NODE_NAME is made: the objects publisher and the two /initialpose subscriptions (below).
  2. It waits (--answer-s, a design value) until the server answers its
     version, polling every ANSWER_POLL_S: an open port proves nothing. A server or a client module that is not VERSION is
     refused, as is a world whose map is not MAP_NAME (the scenarios' level; no world is loaded) and a world that already
     holds a vehicle (a server is fresh per drive). A signal during the wait, or before the setup, ends the run with nothing
     applied.
  3. Synchronous mode at STEP_S, the generated contract's CARLA_STEP_MS / 1000 (a test holds the two equal and equal to the
     bridge launch's fixed_delta_seconds), read back. Then world.set_publish_tf(False), read back false: with it on, the
     server publishes a transform per sensor whose child would be the GNSS sensor's ROS name `map`.
  4. The ego: BLUEPRINT (the taxi, D18; no shim) with role_name ROLE_NAME and ros2_autoware_control true (the native
     interface registers only role ego or hero for Autoware control) at the scenario's start, sdv/carla/town10.py's
     SPAWNS[route(scenario)[0]] (town10.py is loaded read only, by its file; nothing of it is copied). A taken spawn is
     refused, never retried elsewhere. On it a util.actor.empty with ros_name base_link, BASE_LINK_OFFSET_M (town10.py's)
     behind the actor origin, attached; on that, at identity, sensor.other.vehicle_status as the server's defaults leave
     it and sensor.other.autoware_gnss with GNSS_ATTRS, enabled for ROS. Nothing else: no camera, no LiDAR, no Traffic
     Manager (D21). The four blueprints and every attribute set on them are checked before the first spawn (a blueprint
     without one is refused). set_publish_tf is read again after the spawn.
  5. One tick, then the steering curve the server sets on a vehicle registered for Autoware control is read back from
     get_physics_control().steering_curve and must be FLAT_CURVE read whole (1.0's read has no 0.10.0 prefix; the points are
     sdv/sim/carla010_iso.py's FLAT_CURVE, a test holds the two equal). It is read, never written: this read replaces the
     bridge's flat-curve line. The line CURVE_LINE is printed, then READY_PREFIX and the ready record (versions, map,
     settings read back, publish_tf before, after and after the spawn, the ego, base_link, the sensors, the curve).
  6. The drive: the only client that ticks. Each turn of the loop it spins the node (SPINS_PER_TICK times, no wait), applies
     the newest /initialpose taken since the last turn, waits so that each tick starts at least STEP_S of wall time after the
     last one began, as the bridge's max_real_delta_seconds paced it (a slow host is never caught up), ticks
     (TICK_TIMEOUT_S), and publishes the detected objects of the tick's snapshot. It ends at SIGTERM or SIGINT, or after
     --max-ticks ticks (0: no bound).
  7. The teardown, whatever ended the run after the settings were applied: every actor it spawned destroyed, newest first,
     one tick, and the world put back to asynchronous mode (fixed_delta_seconds None). rclpy is shut down.

THE TELEPORT. Two subscriptions on /initialpose, as the bridge held them: RELIABLE VOLATILE depth 1 (RViz's form) and
RELIABLE TRANSIENT_LOCAL depth 1 (a latched publisher's). The node carries the bridge's node name,
autoware_carla_interface, for compatibility with initial-pose publishers that wait for a subscriber of that name;
the node is this project's, not upstream's interface. The pose (frame map, base_link's, finite, a rotation of unit length
within POSE_QUAT_TOL) is turned into CARLA's frame by town10.py's rule (map x = carla x, map y = -carla y, heading = -yaw)
with the actor origin BASE_LINK_OFFSET_M ahead of base_link along the heading, roll and pitch 0. The target must lie on a
driving lane: its lane is read by get_waypoint with project_to_road false, which answers none off every driving lane (with
it true CARLA answers the nearest lane, however far), and none is refused. Its height: the bridge's z + 2 drop was never
run under native control (the switch's probes); the client puts the origin at the height of the lane the target lies on, plus the ego's
height over the nearest driving lane under it now (projected: an ego that left the lanes is still put back), plus
TELEPORT_LIFT_M, the form the switch's probes' resets and teleports ran. The ego is moved by set_transform and its target velocity and
angular velocity are then set to zero, before the next tick: without them the native control keeps the speed across the
jump (the switch's probes). A refused request is printed (`teleport refused`) and moves nothing.

THE OBJECTS. Every tick, DetectedObjects on OBJECTS_TOPIC, frame map, stamped with the tick's elapsed time (the
server's /clock), RELIABLE VOLATILE depth 1: one object per vehicle of the snapshot but the ego, and an empty list when there
is none. Written for this project from the pinned bridge's function as read (its ground-truth objects; nothing of it is
copied): an actor's class and box are learned once, when its id first appears in a snapshot (a vehicle's base_type through
LABELS, CAR for anything else; the box's extent doubled; the box's centre offset in the actor's frame), and forgotten when
it leaves; anything that is not a vehicle is never published. Each object: existence and classification probability 1, the
box's centre (the actor transform applied to the offset) in the map frame, the orientation from the actor's rotation as the
bridge turns it (roll, -pitch, -yaw), orientation available, no covariance, no twist (left to the tracker), a bounding box.

No gear is held and no control of any kind is applied: gear_cmd is the server's to discard. Nothing here bears
on the MRM stops. Exit 0 when the run ended by a signal (before the setup too: nothing is then applied) or by --max-ticks,
and the teardown held; 1 when anything in the drive (a tick, a teleport, the objects) or the teardown failed; 2 for a
refusal (an argument, rclpy, the server, the world, the settings, the spawn, the curve), and for any other error before the
drive (a time-out of the server's, a failed spawn, a blueprint the server lacks: the line names its type), after what was
spawned is destroyed and the settings are put back. The end line's rc is the exit code. Its tick count is every tick the
client made, the setup's and the teardown's included; the drive failure's is every tick before the failure, the setup's
included: neither is the drive's alone.

DOES NOT SHOW: that the 1.0 server takes these calls as the tests' stand-in does, that a teleport at the lane's height
settles without a jolt, that an empty object list changes nothing on a drive, that the pose of an object matches what the
bridge published on 0.10.0 (never compared), or any timing (the pace is a wall-clock bound, not a measurement).
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import math
import signal
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

HERE = Path(__file__).resolve().parent
TOWN10_FILE = HERE.parent / "carla" / "town10.py"
# the tree is mounted read-only in the container; a run from a writable tree must leave no __pycache__
sys.dont_write_bytecode = True

VERSION = "1.0"
MAP_NAME = "Town10HD_Opt"
BLUEPRINT = "vehicle.taxi.ford"
ROLE_NAME = "ego"
BASE_LINK_BLUEPRINT = "util.actor.empty"
BASE_LINK_ROS_NAME = "base_link"
STATUS_SENSOR = "sensor.other.vehicle_status"
GNSS_SENSOR = "sensor.other.autoware_gnss"
GNSS_ATTRS = (("sensor_tick", "0.0"), ("ros_name", "map"), ("ros_topic_name", "/sensing/gnss"))
STEP_S = 0.05              # CARLA_STEP_MS / 1000 (a test holds it equal to the generated contract's and the bridge launch's)
STEP_TOL = 1e-9            # sdv/carla/worldtie.py's FLOAT_TOL: a double read back across the RPC
FLAT_CURVE: Tuple[Tuple[float, float], ...] = ((0.0, 1.0), (120.0, 1.0))
CURVE_TOL = 1e-9
NODE_NAME = "autoware_carla_interface"       # the bridge's node name, retained for initial-pose publishers
OBJECTS_TOPIC = "/perception/object_recognition/detection/objects"
INITIALPOSE = "/initialpose"
MAP_FRAME = "map"
POSE_QUAT_TOL = 1e-3
# Design values: the wait for the version answer and its poll, the RPC and tick time-outs (the switch's probes' clients' forms), the
# lift over the lane at a teleport (the switch's probes'), the spins per turn (two /initialpose readers of depth 1, with room).
ANSWER_S = 420.0
ANSWER_POLL_S = 5.0
RPC_TIMEOUT_S = 20.0
TICK_TIMEOUT_S = 20.0
TELEPORT_LIFT_M = 0.02
SPINS_PER_TICK = 4
# The bridge's base_type table, lower-cased (its CARLA "Bus" spelling included); anything else is a CAR
LABELS = {"car": "CAR", "truck": "TRUCK", "van": "TRUCK", "bus": "BUS", "motorcycle": "MOTORCYCLE", "bicycle": "BICYCLE"}
DEFAULT_LABEL = "CAR"
CURVE_LINE = "client10: the ego's steering curve reads back as the flattening %s" % json.dumps([list(p) for p in FLAT_CURVE])
CURVE_REFUSED = "the ego's steering curve is not the flattening"
READY_PREFIX = "client10: ready "


class Refused(RuntimeError):
    """The run cannot start (exit 2)."""


def _by_file(key: str, path: Path) -> Any:
    if key in sys.modules:
        return sys.modules[key]
    spec = importlib.util.spec_from_file_location(key, str(path))
    if spec is None or spec.loader is None:
        raise ImportError("cannot load %s" % path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[key] = mod
    spec.loader.exec_module(mod)
    return mod


def town10() -> Any:
    return _by_file("_sdv_town10_for_client10", TOWN10_FILE)


def _finite(x: Any) -> bool:
    return not isinstance(x, bool) and isinstance(x, (int, float)) and math.isfinite(float(x))


def curve_problem(read: Any) -> Optional[str]:
    """None when READ, the steering curve as get_physics_control() gives it ([x, y] points), is FLAT_CURVE whole."""
    try:
        pts = [(float(p[0]), float(p[1])) for p in read] if isinstance(read, (list, tuple)) else None
        if pts is not None and any(len(p) != 2 for p in read):
            pts = None
    except (TypeError, ValueError, IndexError):
        pts = None
    if pts is None or len(pts) != len(FLAT_CURVE) or not all(math.isfinite(v) for p in pts for v in p):
        return "%s: read %r, not %r" % (CURVE_REFUSED, read, [list(p) for p in FLAT_CURVE])
    if any(abs(a[0] - b[0]) > CURVE_TOL or abs(a[1] - b[1]) > CURVE_TOL for a, b in zip(pts, FLAT_CURVE)):
        return "%s: read %r, not %r" % (CURVE_REFUSED, read, [list(p) for p in FLAT_CURVE])
    return None


def settings_problems(settings: Dict[str, Any]) -> List[str]:
    """Why the settings read back are not synchronous at STEP_S."""
    out: List[str] = []
    if settings.get("synchronous_mode") is not True:
        out.append("synchronous_mode %r, not True" % (settings.get("synchronous_mode"),))
    fd: Any = settings.get("fixed_delta_seconds")
    if not _finite(fd) or abs(float(fd) - STEP_S) > STEP_TOL:
        out.append("fixed_delta_seconds %r, not %r (CARLA_STEP_MS / 1000)" % (fd, STEP_S))
    return out


def pace_s(now: float, prev: Optional[float], step: float = STEP_S) -> float:
    """The wait before a tick so that it starts at least STEP after the last one began (prev; None before the first)."""
    if prev is None:
        return 0.0
    return max(0.0, step - (now - prev))


def spawn_of(sid: str) -> Tuple[float, float, float, float, float, float]:
    """The scenario's start as town10.py gives it: x, y, z, roll, pitch, yaw (the CARLA frame, metres and degrees)."""
    t = town10()
    return tuple(t.SPAWNS[t.route(sid)[0]])  # type: ignore[return-value]


def yaw_of(q: Sequence[float]) -> float:
    """The heading [rad] of a quaternion (x, y, z, w)."""
    x, y, z, w = (float(v) for v in q)
    return math.atan2(2.0 * (w * z + x * y), 1.0 - 2.0 * (y * y + z * z))


def pose_problem(frame_id: Any, values: Sequence[Any]) -> Optional[str]:
    """Why a pose (x, y, qx, qy, qz, qw) in FRAME_ID cannot be a teleport target, or None."""
    if frame_id != MAP_FRAME:
        return "frame %r, not %r" % (frame_id, MAP_FRAME)
    if not all(_finite(v) for v in values):
        return "a value that is not a finite number: %r" % (list(values),)
    norm = math.sqrt(sum(float(v) ** 2 for v in values[2:6]))
    if abs(norm - 1.0) > POSE_QUAT_TOL:
        return "a rotation of length %r, not a unit quaternion" % norm
    return None


def teleport_target(x: float, y: float, q: Sequence[float], offset: float) -> Tuple[float, float, float]:
    """A base_link pose in the map frame as the actor origin in CARLA's frame: (x, y, yaw [deg]). The origin is OFFSET ahead
    of base_link along the heading; map x = carla x, map y = -carla y, heading = -yaw (town10.py's rule)."""
    h = yaw_of(q)
    ox, oy = x + offset * math.cos(h), y + offset * math.sin(h)
    return ox, -oy, -math.degrees(h)


def teleport_z(target_road_z: float, ego_z: float, ego_road_z: float) -> float:
    """The origin's height at a teleport: the lane's under the target, the ego's height over its own lane now, a lift."""
    return float(target_road_z) + (float(ego_z) - float(ego_road_z)) + TELEPORT_LIFT_M


def label_name(base_type: Any) -> str:
    """The Autoware label's name for a CARLA vehicle's base_type (the bridge's table, lower-cased; CAR for the rest)."""
    return LABELS.get(str(base_type or "").lower(), DEFAULT_LABEL)


def quaternion(roll: float, pitch: float, yaw: float) -> Tuple[float, float, float, float]:
    """(x, y, z, w) of the static-axes x-y-z rotation by ROLL, PITCH, YAW [rad] (the bridge's euler2quat)."""
    cr, sr = math.cos(roll / 2), math.sin(roll / 2)
    cp, sp = math.cos(pitch / 2), math.sin(pitch / 2)
    cy, sy = math.cos(yaw / 2), math.sin(yaw / 2)
    return (sr * cp * cy - cr * sp * sy, cr * sp * cy + sr * cp * sy, cr * cp * sy - sr * sp * cy, cr * cp * cy + sr * sp * sy)


def detection(center: Sequence[float], rotation: Sequence[float], label: str, dims: Tuple[float, float, float]) -> Dict[str, Any]:
    """One detected object as plain data: CENTER the box's centre in CARLA's frame, ROTATION the actor's (roll, pitch, yaw)
    [deg]; the position in the map frame (x, -y, z), the orientation as the bridge turns it (roll, -pitch, -yaw)."""
    roll, pitch, yaw = (float(v) for v in rotation)
    return {"label": label, "dimensions": dims, "position": (float(center[0]), -float(center[1]), float(center[2])),
            "orientation": quaternion(math.radians(roll), -math.radians(pitch), -math.radians(yaw))}


def stamp(elapsed: float) -> Tuple[int, int]:
    """A tick's elapsed seconds as (sec, nanosec)."""
    ns = int(round(float(elapsed) * 1e9))
    return ns // 1_000_000_000, ns % 1_000_000_000


class ObjectSource:
    """The objects of a snapshot: each actor's class and box learned once, when its id first appears; forgotten when it
    leaves. `static` maps an id to (label, dimensions, centre offset), or None for anything that is not a vehicle."""

    def __init__(self, world: Any, carla: Any) -> None:
        self.world, self.carla = world, carla
        self.static: Dict[int, Optional[Tuple[str, Tuple[float, float, float], Tuple[float, float, float]]]] = {}

    def _learn(self, ids: List[int]) -> None:
        for actor in self.world.get_actors(ids):
            if not str(actor.type_id).startswith("vehicle."):
                self.static[actor.id] = None
                continue
            box = actor.bounding_box
            e = box.extent
            self.static[actor.id] = (label_name(actor.attributes.get("base_type")),
                                     (float(e.x * 2.0), float(e.y * 2.0), float(e.z * 2.0)),
                                     (float(box.location.x), float(box.location.y), float(box.location.z)))
        for i in ids:
            self.static.setdefault(i, None)

    def detections(self, snapshot: Any, ego_id: int) -> List[Dict[str, Any]]:
        present = [a.id for a in snapshot]
        unknown = [i for i in present if i not in self.static]
        if unknown:
            self._learn(unknown)
        for gone in set(self.static) - set(present):
            del self.static[gone]
        out: List[Dict[str, Any]] = []
        for a in snapshot:
            known = self.static.get(a.id)
            if known is None or a.id == ego_id:
                continue
            label, dims, offset = known
            tf = a.get_transform()
            centre = self.carla.Location(*offset)
            moved = tf.transform(centre)
            if moved is not None:            # a client whose transform returns the point instead of moving it
                centre = moved
            out.append(detection((centre.x, centre.y, centre.z), (tf.rotation.roll, tf.rotation.pitch, tf.rotation.yaw),
                                 label, dims))
        return out


def objects_message(ros: Any, dets: List[Dict[str, Any]], elapsed: float) -> Any:
    """DetectedObjects of DETS, frame map, stamped ELAPSED."""
    msg = ros.DetectedObjects()
    msg.header.frame_id = MAP_FRAME
    msg.header.stamp.sec, msg.header.stamp.nanosec = stamp(elapsed)
    for d in dets:
        obj = ros.DetectedObject()
        obj.existence_probability = 1.0
        cls = ros.ObjectClassification()
        cls.label = getattr(ros.ObjectClassification, d["label"])
        cls.probability = 1.0
        obj.classification.append(cls)
        pose = obj.kinematics.pose_with_covariance.pose
        pose.position.x, pose.position.y, pose.position.z = d["position"]
        pose.orientation.x, pose.orientation.y, pose.orientation.z, pose.orientation.w = d["orientation"]
        obj.kinematics.orientation_availability = ros.DetectedObjectKinematics.AVAILABLE
        obj.kinematics.has_position_covariance = False
        obj.kinematics.has_twist = False
        obj.kinematics.has_twist_covariance = False
        obj.shape.type = ros.Shape.BOUNDING_BOX
        obj.shape.dimensions.x, obj.shape.dimensions.y, obj.shape.dimensions.z = d["dimensions"]
        msg.objects.append(obj)
    return msg


class _Clock:
    def monotonic(self) -> float:
        return time.monotonic()

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)


def _say(*parts: Any) -> None:
    print(" ".join(str(p) for p in parts), flush=True)


def _err(*parts: Any) -> None:
    print(" ".join(str(p) for p in parts), file=sys.stderr, flush=True)


def load_ros() -> Any:
    """rclpy and the message classes client10 uses, as one namespace (imported here, so the pure parts load without ROS)."""
    import types

    import rclpy
    from autoware_perception_msgs.msg import DetectedObject, DetectedObjectKinematics, DetectedObjects, ObjectClassification, Shape
    from geometry_msgs.msg import PoseWithCovarianceStamped
    from rclpy.node import Node
    from rclpy.qos import DurabilityPolicy, HistoryPolicy, QoSProfile, ReliabilityPolicy
    try:
        from rclpy.signals import SignalHandlerOptions
        no_handlers: Any = SignalHandlerOptions.NO
    except ImportError:
        no_handlers = None
    return types.SimpleNamespace(rclpy=rclpy, Node=Node, QoSProfile=QoSProfile, DurabilityPolicy=DurabilityPolicy,
                                 HistoryPolicy=HistoryPolicy, ReliabilityPolicy=ReliabilityPolicy,
                                 PoseWithCovarianceStamped=PoseWithCovarianceStamped, DetectedObjects=DetectedObjects,
                                 DetectedObject=DetectedObject, DetectedObjectKinematics=DetectedObjectKinematics,
                                 ObjectClassification=ObjectClassification, Shape=Shape, no_handlers=no_handlers)


def _with(bp: Any, attrs: Sequence[Tuple[str, str]]) -> Any:
    """BP with ATTRS set, refused (before any spawn) when it lacks one of them."""
    missing = [k for k, _v in attrs if not bp.has_attribute(k)]
    if missing:
        raise Refused("the blueprint %s has no attribute %s" % (bp.id, ", ".join(missing)))
    for k, v in attrs:
        bp.set_attribute(k, v)
    return bp


def _qos(ros: Any, durability: str) -> Any:
    return ros.QoSProfile(depth=1, history=ros.HistoryPolicy.KEEP_LAST, reliability=ros.ReliabilityPolicy.RELIABLE,
                          durability=getattr(ros.DurabilityPolicy, durability))


class Run:
    """One run's state: what was spawned (in order), whether the settings were applied, the newest teleport request."""

    def __init__(self, carla: Any, ros: Any, clock: Any) -> None:
        self.carla, self.ros, self.clock = carla, ros, clock
        self.world: Any = None
        self.map: Any = None
        self.spawned: List[Any] = []
        self.settings_applied = False
        self.pending: Any = None
        self.teleports = 0
        self.ticks = 0

    def on_pose(self, msg: Any) -> None:
        self.pending = msg

    def connect(self, host: str, port: int, answer_s: float, stop: Callable[[], bool]) -> Any:
        """(client, server version, client version) once the server answers; None when STOP turns true first."""
        c = self.carla.Client(host, port)
        c.set_timeout(RPC_TIMEOUT_S)
        deadline = self.clock.monotonic() + answer_s
        while True:
            if stop():
                return None
            try:
                server = c.get_server_version()
                break
            except RuntimeError as err:
                if self.clock.monotonic() >= deadline:
                    raise Refused("no version answer from %s:%d within %s s: %s" % (host, port, answer_s, err)) from err
                self.clock.sleep(ANSWER_POLL_S)
        own = c.get_client_version()
        if server != VERSION or own != VERSION:
            raise Refused("the server is %r and the client module %r: not %s" % (server, own, VERSION))
        return c, server, own

    def tick(self) -> int:
        frame = self.world.tick(TICK_TIMEOUT_S)
        self.ticks += 1
        return frame

    def setup(self, c: Any, sid: str) -> Dict[str, Any]:
        """Steps 2-5 after the answer; returns the ready record."""
        rec: Dict[str, Any] = {}
        self.world = c.get_world()
        self.map = self.world.get_map()
        rec["map"] = str(self.map.name)
        if rec["map"].rsplit("/", 1)[-1] != MAP_NAME:
            raise Refused("the world's map is %r, not %s" % (rec["map"], MAP_NAME))
        vehicles = self.world.get_actors().filter("vehicle.*")
        if len(vehicles):
            raise Refused("the world already holds %d vehicle(s): %s" % (len(vehicles), sorted(str(v.type_id) for v in vehicles)))
        s = self.world.get_settings()
        s.synchronous_mode = True
        s.fixed_delta_seconds = STEP_S
        self.settings_applied = True
        self.world.apply_settings(s)
        got = self.world.get_settings()
        rec["settings"] = {k: getattr(got, k, None) for k in ("synchronous_mode", "fixed_delta_seconds", "substepping",
                                                              "max_substep_delta_time", "max_substeps", "no_rendering_mode")}
        bad = settings_problems(rec["settings"])
        if bad:
            raise Refused("the world's settings read back: %s" % "; ".join(bad))
        rec["publish_tf"] = {"before": self.world.get_publish_tf()}
        self.world.set_publish_tf(False)
        rec["publish_tf"]["after"] = self.world.get_publish_tf()
        if rec["publish_tf"]["after"] is not False:
            raise Refused("get_publish_tf reads %r after set_publish_tf(False)" % (rec["publish_tf"]["after"],))
        carla, t = self.carla, town10()
        lib = self.world.get_blueprint_library()
        bp = _with(lib.find(BLUEPRINT), (("role_name", ROLE_NAME), ("ros2_autoware_control", "true")))
        ebp = _with(lib.find(BASE_LINK_BLUEPRINT), (("ros_name", BASE_LINK_ROS_NAME),))
        sbp = lib.find(STATUS_SENSOR)
        gbp = _with(lib.find(GNSS_SENSOR), GNSS_ATTRS)
        x, y, z, roll, pitch, yaw = spawn_of(sid)
        ego = self.world.try_spawn_actor(bp, carla.Transform(carla.Location(x=x, y=y, z=z), carla.Rotation(pitch=pitch, yaw=yaw, roll=roll)))
        if ego is None:
            raise Refused("the ego cannot be spawned at %s's start %r: the spot is taken" % (sid, (x, y, z, roll, pitch, yaw)))
        self.spawned.append(ego)
        base = self.world.spawn_actor(ebp, carla.Transform(carla.Location(x=-float(t.BASE_LINK_OFFSET_M))), attach_to=ego)
        self.spawned.append(base)
        status = self.world.spawn_actor(sbp, carla.Transform(), attach_to=base)
        self.spawned.append(status)
        gnss = self.world.spawn_actor(gbp, carla.Transform(), attach_to=base)
        self.spawned.append(gnss)
        gnss.enable_for_ros()
        rec["publish_tf"]["after_spawn"] = self.world.get_publish_tf()
        if rec["publish_tf"]["after_spawn"] is not False:
            raise Refused("get_publish_tf reads %r after the spawn" % (rec["publish_tf"]["after_spawn"],))
        self.tick()
        curve = [[float(p.x), float(p.y)] for p in ego.get_physics_control().steering_curve]
        problem = curve_problem(curve)
        if problem is not None:
            raise Refused(problem)
        rec.update({"curve": curve, "scenario": sid, "spawn": list(spawn_of(sid)), "base_link_offset_m": float(t.BASE_LINK_OFFSET_M),
                    "ego": {"id": ego.id, "type_id": ego.type_id, "role_name": ego.attributes.get("role_name"),
                            "ros2_autoware_control": ego.attributes.get("ros2_autoware_control")},
                    "base_link": [base.id, base.type_id], "sensors": [[status.id, status.type_id], [gnss.id, gnss.type_id]]})
        return rec

    def teleport(self, msg: Any) -> None:
        carla, ego = self.carla, self.spawned[0]
        p = msg.pose.pose
        values = (p.position.x, p.position.y, p.orientation.x, p.orientation.y, p.orientation.z, p.orientation.w)
        problem = pose_problem(msg.header.frame_id, values)
        if problem is None:
            x, y, yaw = teleport_target(p.position.x, p.position.y, values[2:], float(town10().BASE_LINK_OFFSET_M))
            now = ego.get_transform()
            lane = carla.LaneType.Driving
            here = self.map.get_waypoint(now.location, project_to_road=True, lane_type=lane)       # the nearest driving lane
            there = self.map.get_waypoint(carla.Location(x=x, y=y, z=now.location.z), project_to_road=False, lane_type=lane)
            if here is None or there is None:
                problem = ("the target (%r, %r) lies on no driving lane" % (x, y) if there is None
                           else "no driving lane to read the ego's height over")
        if problem is not None:
            _err("client10: teleport refused:", problem)
            return
        z = teleport_z(there.transform.location.z, now.location.z, here.transform.location.z)
        ego.set_transform(carla.Transform(carla.Location(x=x, y=y, z=z), carla.Rotation(pitch=0.0, yaw=yaw, roll=0.0)))
        ego.set_target_velocity(carla.Vector3D(0.0, 0.0, 0.0))
        ego.set_target_angular_velocity(carla.Vector3D(0.0, 0.0, 0.0))
        self.teleports += 1
        _say("client10: teleport: the ego to (%.3f, %.3f, %.3f) yaw %.3f, its target velocities zero" % (x, y, z, yaw))

    def drive(self, node: Any, pub: Any, stop: Callable[[], bool], max_ticks: int) -> None:
        ros, ego_id = self.ros, self.spawned[0].id
        source = ObjectSource(self.world, self.carla)
        prev: Optional[float] = None
        n = 0
        while not stop() and (max_ticks <= 0 or n < max_ticks):
            for _ in range(SPINS_PER_TICK):
                ros.rclpy.spin_once(node, timeout_sec=0.0)
            if self.pending is not None:
                msg, self.pending = self.pending, None
                self.teleport(msg)
            wait = pace_s(self.clock.monotonic(), prev)
            if wait > 0:
                self.clock.sleep(wait)
            prev = self.clock.monotonic()
            self.tick()
            snap = self.world.get_snapshot()
            pub.publish(objects_message(ros, source.detections(snap, ego_id), snap.timestamp.elapsed_seconds))
            n += 1

    def teardown(self) -> List[str]:
        """Every spawned actor destroyed, newest first, a tick, the settings put back; the failures, if any."""
        failed: List[str] = []
        for a in reversed(self.spawned):
            try:
                if a.destroy() is False:
                    failed.append("destroy %s: the server answered False" % getattr(a, "id", "?"))
            except Exception as err:  # noqa: BLE001 - every actor is tried, the failure is reported
                failed.append("destroy %s: %s" % (getattr(a, "id", "?"), err))
        if self.world is not None and self.settings_applied:
            if self.spawned:
                try:
                    self.tick()
                except Exception as err:  # noqa: BLE001 - the settings are put back all the same
                    failed.append("the tick after the destroys: %s" % err)
            try:
                s = self.world.get_settings()
                s.synchronous_mode = False
                s.fixed_delta_seconds = None
                self.world.apply_settings(s)
            except Exception as err:  # noqa: BLE001
                failed.append("restoring asynchronous mode: %s" % err)
        self.spawned = []
        return failed


def main(argv: Optional[Sequence[str]] = None, *, carla: Any = None, clock: Any = None,
         stop: Optional[Callable[[], bool]] = None) -> int:
    ap = argparse.ArgumentParser(prog="client10.py", description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("--scenario", required=True, choices=town10().SCENARIO_IDS, help="the scenario whose start the ego is spawned at")
    ap.add_argument("--host", default="127.0.0.1", help="the CARLA server's address (WSL's loopback)")
    ap.add_argument("--port", type=int, default=2000)
    ap.add_argument("--answer-s", type=float, default=ANSWER_S, help="how long to wait for the server's version answer")
    ap.add_argument("--max-ticks", type=int, default=0, help="end after this many ticks of the drive (0: at a signal only)")
    a = ap.parse_args(argv)
    clk = clock if clock is not None else _Clock()
    flag = {"stop": False}
    if stop is None:
        def _on_signal(signum: int, frame: Any) -> None:
            flag["stop"] = True
        signal.signal(signal.SIGTERM, _on_signal)
        signal.signal(signal.SIGINT, _on_signal)
        stop = lambda: flag["stop"]  # noqa: E731
    try:
        ros = load_ros()
    except ImportError as err:
        _err("client10: refused: rclpy or the message packages cannot be imported:", err)
        return 2
    try:
        if ros.no_handlers is not None:
            ros.rclpy.init(args=sys.argv[:1], signal_handler_options=ros.no_handlers)
        else:
            ros.rclpy.init(args=sys.argv[:1])
    except Exception as err:  # noqa: BLE001 - nothing has started: a refusal
        _err("client10: refused: rclpy cannot start: %s: %s" % (type(err).__name__, err))
        return 2
    rc = 0
    node: Any = None
    run: Optional[Run] = None
    try:
        node = ros.Node(NODE_NAME, start_parameter_services=False, use_global_arguments=False)
        pub = node.create_publisher(ros.DetectedObjects, OBJECTS_TOPIC, _qos(ros, "VOLATILE"))
        if carla is None:
            import carla as carla_mod
            carla = carla_mod
        run = Run(carla, ros, clk)
        node.create_subscription(ros.PoseWithCovarianceStamped, INITIALPOSE, run.on_pose, _qos(ros, "VOLATILE"))
        node.create_subscription(ros.PoseWithCovarianceStamped, INITIALPOSE, run.on_pose, _qos(ros, "TRANSIENT_LOCAL"))
        _say("client10: waiting for the server's version answer at %s:%d" % (a.host, a.port))
        got = run.connect(a.host, a.port, a.answer_s, stop)
        if got is None or stop():
            _say("client10: stopped by a signal before the setup: nothing was applied")
        else:
            c, server, own = got
            rec = run.setup(c, a.scenario)
            rec.update({"server_version": server, "client_version": own})
            _say(CURVE_LINE)
            _say(READY_PREFIX + json.dumps(rec, sort_keys=True))
            try:
                run.drive(node, pub, stop, a.max_ticks)
            except Exception as err:  # noqa: BLE001 - any failure of the drive is a 1, after the teardown
                _err("client10: the drive failed after %d ticks: %s: %s" % (run.ticks, type(err).__name__, err))
                rc = 1
    except Refused as err:
        _err("client10: refused:", err)
        rc = 2
    except ImportError as err:
        _err("client10: refused: carla cannot be imported:", err)
        rc = 2
    except Exception as err:  # noqa: BLE001 - before the drive: the server, the world or a spawn failed, a refusal
        _err("client10: refused: %s: %s" % (type(err).__name__, err))
        rc = 2
    finally:
        if run is not None:
            failed = run.teardown()
            for f in failed:
                _err("client10: teardown:", f)
            if failed and rc == 0:
                rc = 1
            _say("client10: end: %d ticks, %d teleports, rc %d" % (run.ticks, run.teleports, rc))
        if node is not None:
            node.destroy_node()
        ros.rclpy.try_shutdown()
    return rc


if __name__ == "__main__":
    sys.exit(main())
