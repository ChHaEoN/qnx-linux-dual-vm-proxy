"""fake_carla10.py -- a stand-in for the `carla` 1.0 client module, for the 1.0 path's vehicle-side tests (sdv/carla10).

No CARLA runs in any test: sdv/carla10/client10.py is handed this module in place of `carla`, with a fake clock, and drives
it exactly as it drives the real client. It models only what the ticking client reads and calls, records every call in
order (`sim.calls`, each a tuple of the call's name and its arguments), and records and raises on every call the client
must never make (FORBIDDEN), so a test sees one even where the client catches the error.

THE SERVER (the shapes the switch's probes read on CARLA 1.0's native interface, as names; no reading is a figure here): it answers
get_server_version with "1.0" (after `answer_after` refused calls, as a server still starting refuses them; never with
`answer_after=None`), its world is Town10HD_Opt by the map's name `Carla/Maps/Town10HD_Opt`, asynchronous until a client
applies settings, and its transform publishing is on until set_publish_tf(False). A vehicle blueprint carries the
attributes role_name and ros2_autoware_control (but with `no_autoware_attr`); a vehicle spawned with role `ego` or `hero`
and ros2_autoware_control true is registered for Autoware control, and the server then sets its steering curve to the
flattening (FAKE_FLAT, or `curve`); any other vehicle keeps its own curve (FAKE_SHIPPED). util.actor.empty carries ros_name;
sensor.other.autoware_gnss carries sensor_tick, ros_name and ros_topic_name; sensor.other.vehicle_status carries ros_name.
`missing_attr` (a blueprint id, an attribute) takes that one attribute away from that blueprint. The failures in the real
client's own forms: `no_blueprint` (an id) makes find raise IndexError for it, as a server without that blueprint does;
`spawn_fails` (an id) makes spawn_actor raise RuntimeError for it, as a failed spawn does; `get_world_fails` makes
get_world raise RuntimeError, as an RPC time-out does; `publish_tf_on_spawn` turns transform publishing on again at the
first sensor spawned.

THE TICK (this file's own): the world moves only when the ticking client calls tick(): the frame number one more, the elapsed
time one step more (the fixed_delta_seconds applied, or FAKE_ASYNC_STEP_S while asynchronous), every vehicle moved along its
heading by its velocity over the step, and every actor spawned or moved since the last tick put at rest on the road (its z
the road's, FAKE_ROAD_Z, plus FAKE_REST_DZ), as a dropped car settles. `npcs` spawns another client's vehicles at a tick,
`ego_speed` sets the ego's forward velocity at a tick (as Autoware's acceleration would), `tick_fail_at` makes the tick of
that index raise RuntimeError once (a time-out the server recovers from), `tick_fail_from` every tick from that index on (a
server that stopped answering); `tick_error` is the class either raises instead of RuntimeError; `on_tick` is called at
every tick that does not fail (a test makes a tick take wall time on its fake clock with it).

THE MAP (the shape of CARLA's Map.get_waypoint; the geometry is this file's own): `road(x, y)` says whether a point lies on a
driving lane (everywhere by default). With project_to_road true the answer is the nearest driving lane's waypoint, never
None; this stand-in has no geometry and answers it at the point itself. With project_to_road false it is that waypoint when
the point lies on a driving lane, else None. A waypoint's z is FAKE_ROAD_Z, or `road_z(x, y)` where a test gives one;
`destroy_false` makes Actor.destroy answer False and leave the actor alive, as a server that did not destroy it does.

Every number here is this file's own design value for a test; none is a measurement.
"""
from __future__ import annotations

import fnmatch
import math
import types
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple, Type

FAKE_SERVER_VERSION = "1.0"
FAKE_MAP = "Carla/Maps/Town10HD_Opt"
FAKE_FLAT = ((0.0, 1.0), (120.0, 1.0))                                 # the server's flattening (the switch's probes' read, as names)
FAKE_SHIPPED = ((0.0, 1.0), (20.0, 0.9), (60.0, 0.8), (120.0, 0.7))    # a vehicle's own curve (this file's)
FAKE_ROAD_Z = 0.0
FAKE_REST_DZ = 0.35              # an actor origin's height over the road at rest (this file's)
FAKE_ASYNC_STEP_S = 0.1
FAKE_START_FRAME = 100
FAKE_START_ELAPSED = 3.25
FAKE_EXTENT = (2.4, 1.0, 0.8)    # a vehicle's bounding-box half sizes (this file's)
FAKE_BOX_OFFSET = (0.1, 0.0, 0.7)
# The calls the ticking client must never make: no control, no physics written, no Traffic Manager, no world load.
FORBIDDEN = ("apply_control", "apply_ackermann_control", "apply_physics_control", "set_autopilot", "get_trafficmanager",
             "load_world", "reload_world", "apply_batch", "apply_batch_sync", "enable_constant_velocity", "set_simulate_physics",
             "open_door", "set_light_state")


class Forbidden(RuntimeError):
    """A call the fake refuses (recorded in sim.calls first)."""


class Vector3D:
    def __init__(self, x: float = 0.0, y: float = 0.0, z: float = 0.0) -> None:
        self.x, self.y, self.z = float(x), float(y), float(z)


class Vector2D:
    def __init__(self, x: float = 0.0, y: float = 0.0) -> None:
        self.x, self.y = float(x), float(y)


class Location(Vector3D):
    pass


class Rotation:
    def __init__(self, pitch: float = 0.0, yaw: float = 0.0, roll: float = 0.0) -> None:
        self.pitch, self.yaw, self.roll = float(pitch), float(yaw), float(roll)


def rotate(rot: Rotation, v: Sequence[float]) -> Tuple[float, float, float]:
    """A local vector in the world frame under ROT (UE's left-handed axes, degrees), as LibCarla's Rotation rotates one."""
    cy, sy = math.cos(math.radians(rot.yaw)), math.sin(math.radians(rot.yaw))
    cr, sr = math.cos(math.radians(rot.roll)), math.sin(math.radians(rot.roll))
    cp, sp = math.cos(math.radians(rot.pitch)), math.sin(math.radians(rot.pitch))
    x, y, z = v
    return (x * (cp * cy) + y * (cy * sp * sr - sy * cr) + z * (-cy * sp * cr - sy * sr),
            x * (cp * sy) + y * (sy * sp * sr + cy * cr) + z * (-sy * sp * cr + cy * sr),
            x * sp + y * (-cp * sr) + z * (cp * cr))


class Transform:
    def __init__(self, location: Optional[Location] = None, rotation: Optional[Rotation] = None) -> None:
        self.location = location if location is not None else Location()
        self.rotation = rotation if rotation is not None else Rotation()

    def transform(self, point: Location) -> None:
        """A local point moved into the world frame in place, as the 1.0 client's Transform.transform does."""
        x, y, z = rotate(self.rotation, (point.x, point.y, point.z))
        point.x, point.y, point.z = x + self.location.x, y + self.location.y, z + self.location.z

    def get_forward_vector(self) -> Vector3D:
        return Vector3D(*rotate(self.rotation, (1.0, 0.0, 0.0)))


class LaneType:
    Driving = "Driving"
    Any = "Any"


class WorldSettings:
    KEYS = ("synchronous_mode", "fixed_delta_seconds", "substepping", "max_substep_delta_time", "max_substeps", "no_rendering_mode")

    def __init__(self) -> None:
        self.synchronous_mode = False
        self.fixed_delta_seconds: Optional[float] = None
        self.substepping = True
        self.max_substep_delta_time = 0.01
        self.max_substeps = 10
        self.no_rendering_mode = False

    def copy(self) -> "WorldSettings":
        out = WorldSettings()
        for k in self.KEYS:
            setattr(out, k, getattr(self, k))
        return out


class VehiclePhysicsControl:
    def __init__(self, steering_curve: Sequence[Sequence[float]]) -> None:
        self.steering_curve = [Vector2D(x, y) for x, y in steering_curve]


class BoundingBox:
    def __init__(self, location: Location, extent: Vector3D) -> None:
        self.location, self.extent = location, extent


class Timestamp:
    def __init__(self, frame: int, elapsed_seconds: float, delta_seconds: float) -> None:
        self.frame, self.elapsed_seconds, self.delta_seconds = frame, elapsed_seconds, delta_seconds


class ActorSnapshot:
    def __init__(self, ident: int, transform: Transform) -> None:
        self.id = ident
        self._transform = transform

    def get_transform(self) -> Transform:
        return Transform(Location(self._transform.location.x, self._transform.location.y, self._transform.location.z),
                         Rotation(self._transform.rotation.pitch, self._transform.rotation.yaw, self._transform.rotation.roll))


class WorldSnapshot(list):
    def __init__(self, frame: int, elapsed: float, delta: float, actors: Sequence[ActorSnapshot]) -> None:
        list.__init__(self, actors)
        self.frame = frame
        self.timestamp = Timestamp(frame, elapsed, delta)


class Blueprint:
    def __init__(self, ident: str, attributes: Dict[str, str]) -> None:
        self.id = ident
        self.attributes = dict(attributes)

    def has_attribute(self, name: str) -> bool:
        return name in self.attributes

    def set_attribute(self, name: str, value: str) -> None:
        if name not in self.attributes:
            raise IndexError("fake: blueprint %s has no attribute %s" % (self.id, name))
        self.attributes[name] = str(value)


class BlueprintLibrary:
    def __init__(self, sim: "Sim") -> None:
        self.sim = sim

    def find(self, ident: str) -> Blueprint:
        self.sim.call("find", ident)
        if ident == self.sim.no_blueprint:
            raise IndexError("fake: blueprint '%s' not found" % ident)
        if ident.startswith("vehicle."):
            attrs = {"role_name": "autopilot", "base_type": "car"}
            if not self.sim.no_autoware_attr:
                attrs["ros2_autoware_control"] = "false"
        elif ident == "util.actor.empty":
            attrs = {"role_name": "default", "ros_name": ident}
        elif ident.startswith("sensor."):
            attrs = {"role_name": "default", "sensor_tick": "0", "ros_name": ident, "ros_topic_name": ident}
        else:
            raise IndexError("fake: no blueprint %s" % ident)
        if self.sim.missing_attr is not None and self.sim.missing_attr[0] == ident:
            attrs.pop(self.sim.missing_attr[1], None)
        return Blueprint(ident, attrs)


class Actor:
    def __init__(self, sim: "Sim", ident: int, bp: Blueprint, transform: Transform, parent: Optional["Actor"]) -> None:
        self.sim, self.id, self.type_id = sim, ident, bp.id
        self.attributes = dict(bp.attributes)
        self.parent = parent
        self.local = transform                  # relative to the parent when attached
        self.alive = True
        self.velocity = Vector3D()
        self.angular_velocity = Vector3D()
        self.ros_enabled = False
        self.settle = parent is None
        self.bounding_box = BoundingBox(Location(*FAKE_BOX_OFFSET), Vector3D(*FAKE_EXTENT))

    def get_transform(self) -> Transform:
        if self.parent is None:
            return self.local
        p = self.parent.get_transform()
        loc = Location(self.local.location.x, self.local.location.y, self.local.location.z)
        p.transform(loc)
        return Transform(loc, Rotation(p.rotation.pitch + self.local.rotation.pitch, p.rotation.yaw + self.local.rotation.yaw,
                                       p.rotation.roll + self.local.rotation.roll))

    def get_location(self) -> Location:
        return self.get_transform().location

    def set_transform(self, transform: Transform) -> None:
        self.sim.call("set_transform", self.id, transform.location.x, transform.location.y, transform.location.z,
                      transform.rotation.pitch, transform.rotation.yaw, transform.rotation.roll)
        self.local = Transform(Location(transform.location.x, transform.location.y, transform.location.z),
                               Rotation(transform.rotation.pitch, transform.rotation.yaw, transform.rotation.roll))
        self.settle = True

    def set_target_velocity(self, v: Vector3D) -> None:
        self.sim.call("set_target_velocity", self.id, v.x, v.y, v.z)
        self.velocity = Vector3D(v.x, v.y, v.z)

    def set_target_angular_velocity(self, v: Vector3D) -> None:
        self.sim.call("set_target_angular_velocity", self.id, v.x, v.y, v.z)
        self.angular_velocity = Vector3D(v.x, v.y, v.z)

    def get_physics_control(self) -> VehiclePhysicsControl:
        self.sim.call("get_physics_control", self.id)
        registered = self.attributes.get("role_name") in ("ego", "hero") and self.attributes.get("ros2_autoware_control") == "true"
        return VehiclePhysicsControl(self.sim.curve if registered else FAKE_SHIPPED)

    def enable_for_ros(self) -> None:
        self.sim.call("enable_for_ros", self.id)
        self.ros_enabled = True

    def destroy(self) -> bool:
        self.sim.call("destroy", self.id)
        if self.sim.destroy_fails:
            raise RuntimeError("fake: destroy failed")
        if self.sim.destroy_false:
            return False
        self.alive = False
        return True

    def __getattr__(self, name: str) -> Any:
        if name in FORBIDDEN:
            def refused(*a: Any, **k: Any) -> Any:
                self.sim.call(name)
                raise Forbidden("fake: %s is a call the ticking client never makes" % name)
            return refused
        raise AttributeError(name)


class ActorList(list):
    def filter(self, pattern: str) -> "ActorList":
        return ActorList(a for a in self if fnmatch.fnmatch(a.type_id, pattern))


class Waypoint:
    def __init__(self, x: float, y: float, z: float = FAKE_ROAD_Z) -> None:
        self.transform = Transform(Location(x, y, z), Rotation())


class Map:
    def __init__(self, sim: "Sim") -> None:
        self.sim = sim
        self.name = sim.map_name

    def get_waypoint(self, location: Location, project_to_road: bool = True, lane_type: Any = LaneType.Driving) -> Optional[Waypoint]:
        self.sim.call("get_waypoint", round(location.x, 6), round(location.y, 6), project_to_road, lane_type)
        if project_to_road or self.sim.road(location.x, location.y):
            return Waypoint(location.x, location.y, self.sim.road_z(location.x, location.y))
        return None


class Sim:
    """The fake server's state. Each keyword is one fault or knob (the module docstring)."""

    def __init__(self, *, server_version: str = FAKE_SERVER_VERSION, client_version: str = FAKE_SERVER_VERSION,
                 answer_after: Optional[int] = 0, map_name: str = FAKE_MAP, vehicles: Sequence[Tuple[str, str]] = (),
                 settings_hold: bool = False, publish_tf_sticks: bool = False, curve: Sequence[Sequence[float]] = FAKE_FLAT,
                 spawn_blocked: bool = False, no_autoware_attr: bool = False, tick_fail_at: Optional[int] = None,
                 npcs: Optional[Dict[int, List[Tuple[str, str, Tuple[float, ...]]]]] = None,
                 ego_speed: Optional[Dict[int, float]] = None, road: Optional[Callable[[float, float], bool]] = None,
                 destroy_fails: bool = False, missing_attr: Optional[Tuple[str, str]] = None,
                 tick_fail_from: Optional[int] = None, tick_error: Type[Exception] = RuntimeError, no_blueprint: Optional[str] = None,
                 spawn_fails: Optional[str] = None, get_world_fails: bool = False, publish_tf_on_spawn: bool = False,
                 road_z: Optional[Callable[[float, float], float]] = None, destroy_false: bool = False,
                 on_tick: Optional[Callable[[], None]] = None) -> None:
        self.missing_attr = missing_attr
        self.road_z = road_z or (lambda x, y: FAKE_ROAD_Z)
        self.destroy_false, self.on_tick = destroy_false, on_tick
        self.tick_error = tick_error
        self.no_blueprint, self.spawn_fails, self.get_world_fails = no_blueprint, spawn_fails, get_world_fails
        self.publish_tf_on_spawn = publish_tf_on_spawn
        self.tick_fail_from = tick_fail_from
        self.tick_failed = False
        self.server_version, self.client_version, self.answer_after = server_version, client_version, answer_after
        self.map_name = map_name
        self.settings = WorldSettings()
        self.settings_hold, self.publish_tf_sticks = settings_hold, publish_tf_sticks
        self.publish_tf = True
        self.curve = tuple(tuple(p) for p in curve)
        self.spawn_blocked, self.no_autoware_attr = spawn_blocked, no_autoware_attr
        self.tick_fail_at = tick_fail_at
        self.npcs = npcs or {}
        self.ego_speed = ego_speed or {}
        self.road = road or (lambda x, y: True)
        self.destroy_fails = destroy_fails
        self.calls: List[Tuple[Any, ...]] = []
        self.actors: Dict[int, Actor] = {}
        self.next_id = 20
        self.frame = FAKE_START_FRAME
        self.elapsed = FAKE_START_ELAPSED
        self.ticks = 0
        self.version_calls = 0
        self.timeouts: List[float] = []
        for type_id, role in vehicles:
            self.add(Blueprint(type_id, {"role_name": role, "base_type": "car"}), Transform(Location(0.0, 0.0, 0.6)), None)

    def call(self, *what: Any) -> None:
        self.calls.append(tuple(what))

    def names(self) -> List[str]:
        return [c[0] for c in self.calls]

    def add(self, bp: Blueprint, transform: Transform, parent: Optional[Actor]) -> Actor:
        a = Actor(self, self.next_id, bp, transform, parent)
        self.actors[a.id] = a
        self.next_id += 1
        return a

    def alive(self) -> List[Actor]:
        return [a for a in self.actors.values() if a.alive]

    def step_s(self) -> float:
        fd = self.settings.fixed_delta_seconds
        return float(fd) if self.settings.synchronous_mode and fd else FAKE_ASYNC_STEP_S

    def ego(self) -> Optional[Actor]:
        egos = [a for a in self.alive() if a.attributes.get("role_name") == "ego" and a.type_id.startswith("vehicle.")]
        return egos[0] if egos else None

    def tick(self) -> int:
        k = self.ticks
        if (self.tick_fail_at is not None and k == self.tick_fail_at and not self.tick_failed) or \
                (self.tick_fail_from is not None and k >= self.tick_fail_from):
            self.tick_failed = True
            raise self.tick_error("fake: time-out of the tick")
        if self.on_tick is not None:
            self.on_tick()
        for type_id, base_type, pose in self.npcs.get(k, []):
            x, y, z, yaw = pose
            self.add(Blueprint(type_id, {"role_name": "npc", "base_type": base_type}), Transform(Location(x, y, z), Rotation(yaw=yaw)), None)
        ego = self.ego()
        if ego is not None and k in self.ego_speed:
            f = ego.get_transform().get_forward_vector()
            ego.velocity = Vector3D(f.x * self.ego_speed[k], f.y * self.ego_speed[k], 0.0)
        dt = self.step_s()
        for a in self.alive():
            if a.parent is not None:
                continue
            if a.settle:
                a.local.location.z = FAKE_ROAD_Z + FAKE_REST_DZ
                a.settle = False
            a.local.location.x += a.velocity.x * dt
            a.local.location.y += a.velocity.y * dt
        self.ticks += 1
        self.frame += 1
        self.elapsed += dt
        return self.frame


class World:
    def __init__(self, sim: Sim) -> None:
        self.sim = sim

    def get_map(self) -> Map:
        self.sim.call("get_map")
        return Map(self.sim)

    def get_settings(self) -> WorldSettings:
        self.sim.call("get_settings")
        return self.sim.settings.copy()

    def apply_settings(self, settings: WorldSettings) -> int:
        self.sim.call("apply_settings", settings.synchronous_mode, settings.fixed_delta_seconds)
        if not self.sim.settings_hold:
            self.sim.settings = settings.copy()
        return self.sim.frame

    def get_publish_tf(self) -> bool:
        self.sim.call("get_publish_tf")
        return self.sim.publish_tf

    def set_publish_tf(self, value: bool) -> None:
        self.sim.call("set_publish_tf", value)
        if not self.sim.publish_tf_sticks:
            self.sim.publish_tf = bool(value)

    def get_blueprint_library(self) -> BlueprintLibrary:
        return BlueprintLibrary(self.sim)

    def _spawn(self, name: str, bp: Blueprint, transform: Transform, attach_to: Optional[Actor]) -> Optional[Actor]:
        self.sim.call(name, bp.id, dict(bp.attributes), transform.location.x, transform.location.y, transform.location.z,
                      transform.rotation.pitch, transform.rotation.yaw, transform.rotation.roll,
                      attach_to.id if attach_to is not None else None)
        if bp.id.startswith("vehicle.") and self.sim.spawn_blocked:
            return None
        if bp.id.startswith("sensor.") and self.sim.publish_tf_on_spawn:
            self.sim.publish_tf = True
        return self.sim.add(bp, Transform(Location(transform.location.x, transform.location.y, transform.location.z),
                                          Rotation(transform.rotation.pitch, transform.rotation.yaw, transform.rotation.roll)), attach_to)

    def try_spawn_actor(self, bp: Blueprint, transform: Transform, attach_to: Optional[Actor] = None) -> Optional[Actor]:
        return self._spawn("try_spawn_actor", bp, transform, attach_to)

    def spawn_actor(self, bp: Blueprint, transform: Transform, attach_to: Optional[Actor] = None) -> Actor:
        if bp.id == self.sim.spawn_fails:
            self.sim.call("spawn_actor", bp.id, "failed")
            raise RuntimeError("fake: Spawn failed because of collision at spawn position")
        a = self._spawn("spawn_actor", bp, transform, attach_to)
        if a is None:
            raise RuntimeError("fake: spawn failed because of collision at spawn position")
        return a

    def tick(self, seconds: float = 10.0) -> int:
        self.sim.call("tick", seconds)
        self.sim.timeouts.append(seconds)
        return self.sim.tick()

    def get_snapshot(self) -> WorldSnapshot:
        self.sim.call("get_snapshot")
        return WorldSnapshot(self.sim.frame, self.sim.elapsed, self.sim.step_s(),
                             [ActorSnapshot(a.id, a.get_transform()) for a in self.sim.alive()])

    def get_actors(self, ids: Any = None) -> ActorList:
        self.sim.call("get_actors", None if ids is None else sorted(ids))
        alive = self.sim.alive()
        return ActorList(a for a in alive if ids is None or a.id in ids)

    def __getattr__(self, name: str) -> Any:
        if name in FORBIDDEN:
            def refused(*a: Any, **k: Any) -> Any:
                self.sim.call(name)
                raise Forbidden("fake: %s is a call the ticking client never makes" % name)
            return refused
        raise AttributeError(name)


_SIM: Dict[str, Sim] = {}


class Client:
    def __init__(self, host: str, port: int) -> None:
        self.sim = _SIM["sim"]
        self.sim.call("Client", host, port)

    def set_timeout(self, seconds: float) -> None:
        self.sim.call("set_timeout", seconds)

    def get_client_version(self) -> str:
        self.sim.call("get_client_version")
        return self.sim.client_version

    def get_server_version(self) -> str:
        self.sim.call("get_server_version")
        self.sim.version_calls += 1
        if self.sim.answer_after is None or self.sim.version_calls <= self.sim.answer_after:
            raise RuntimeError("fake: time-out of 20000ms while waiting for the simulator")
        return self.sim.server_version

    def get_world(self) -> World:
        self.sim.call("get_world")
        if self.sim.get_world_fails:
            raise RuntimeError("fake: time-out of 20000ms while waiting for the simulator")
        return World(self.sim)

    def __getattr__(self, name: str) -> Any:
        if name in FORBIDDEN:
            def refused(*a: Any, **k: Any) -> Any:
                self.sim.call(name)
                raise Forbidden("fake: %s is a call the ticking client never makes" % name)
            return refused
        raise AttributeError(name)


class Clock:
    """A fake monotonic clock in seconds: sleep(s) moves it exactly, and every sleep is kept in order (`sleeps`)."""

    def __init__(self, start: float = 500.0) -> None:
        self.now = start
        self.sleeps: List[float] = []
        self.per_call = 0.0          # time that passes at every monotonic() read (a slow host)

    def monotonic(self) -> float:
        self.now += self.per_call
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += max(0.0, seconds)


def make(**faults: Any) -> types.ModuleType:
    """A fresh fake `carla` module (its simulator in `.sim`)."""
    sim = Sim(**faults)
    _SIM["sim"] = sim
    mod = types.ModuleType("carla")
    for name in ("Client", "Location", "Rotation", "Transform", "Vector2D", "Vector3D", "LaneType", "WorldSettings"):
        setattr(mod, name, globals()[name])
    mod.sim = sim            # type: ignore[attr-defined]
    return mod
