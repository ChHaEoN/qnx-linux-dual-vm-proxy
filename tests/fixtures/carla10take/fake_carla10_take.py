"""fake_carla10_take.py -- a stand-in for the `carla` 1.0 client module, for the take side's tests (sdv/carla10's follow10.py,
npc10.py and sensors10.py; SDV Phase 9's CARLA 1.0 switch).

No CARLA runs in any test: each tool is handed this module in place of `carla`, with a fake clock, and uses it exactly as it
uses the real client. It models only what the three tools read and call, in the shapes CARLA 1.0's client gave the switch's
probes (a passive second client's reads; the project client's base_link actor and its two sensors; the project's local
design notes, not in this tree), records every call in order (`sim.calls`), and records and raises on every call none of the
three may make (FORBIDDEN), so a test sees one even where a tool catches the error. The name is this fixture's own, so that
no other package's fake of the 1.0 world shares its module name.

THE PROJECT CLIENT (this file's own, not client10.py): the world is synchronous at the project client's settings, applied
before any tool attaches (`settings`). The fake clock's sleep drives it: at every tick instant the clock passes (the first
TICK_WALL_NS after the clock's start, then one `tick_wall_ns(k)` apart) it ticks once -- the script's acceleration and steer
applied to the ego, the model integrated over the step, the frame number one more (two at `frame_jump_at`), the elapsed time
one step more, every actor's transform readable, `on_frame(sim, k)` called (a test moves or destroys an actor there) -- and
calls every on_tick callback with the world's snapshot, at that instant on the clock. It stops after `ticks` ticks, so a
tool then sees no tick; `ego_gone_at` destroys the ego before that tick's snapshot, `settings_at` changes the world's
settings at a tick before its snapshot and `settings_after` right after its callbacks (another client applying them), and
`late_callback_at` holds that tick's callbacks until the next tick's model step has run (a callback that runs after the
client's state moved on): they then get that tick's snapshot, then the next one's. `teardown_at` is the project client's end
as client10.py's teardown orders it: the ego and every actor riding on it destroyed before
that tick's snapshot, then, right after its callbacks, synchronous_mode False and fixed_delta_seconds None; the fake server
then runs free, each later tick ASYNC_DELTA_S long, until `ticks`.

THE FIRST SNAPSHOT (this file's own, not LibCarla's): a client's actor list is the last world snapshot it holds. By default
the client holds one when its world is made, so its actors are there at once, and a wait_for_tick that comes before any
actor read and any other wait on that world is answered with that snapshot at once (unless the server is gone): no tick
passes. With `snapshot_pending` the client holds none: get_actors reads an empty list until a tick after its world was made
delivers one. Any other wait waits on the fake clock for the next tick or, when none comes within its `seconds`, moves the
clock by them and raises RuntimeError, as CARLA's client does on its time-out. Every wait's `seconds` is recorded in order
(`sim.wait_timeouts`).

THE MODEL (a test's own, not CARLA's physics): a kinematic single-track car in CARLA's axes (left-handed, x forward, y
right, z up; yaw and steer positive turning right; degrees, deg/s, m/s), driven by an acceleration and a steer as the native
interface's acceleration control drives the ego. get_control reports what the probes read a passive 1.0 client receive under
that control: throttle 0, brake 0, gear 0, hand brake, reverse and manual gear false, and the applied steer; `control_at`
overrides fields at a tick (a test's fault: a control another client applied). Every tick's transform is kept in
`sim.truth` (x, y, z, roll, pitch, yaw) and its velocity, acceleration and angular velocity in `sim.truth_vectors`, so a
test holds a take's rows to them. A tick's snapshot holds each actor's state at that tick (its ActorSnapshot: the transform
and the three vectors), whatever the actor's own getters read later. The physics read back holds each wheel's
max_steer_angle and the steering curve read whole, as 1.0's read has no class-default prefix: by default the flat curve.

THE ACTORS: by default the ego (`vehicle.taxi.ford`, role `ego`, ros2_autoware_control true), its base_link
(`util.actor.empty`, ros_name `base_link`, its parent the ego), on that `sensor.other.vehicle_status` and
`sensor.other.autoware_gnss`, a spectator and a traffic light. `actors` replaces them: (type_id, attributes, the index of
its parent in that list or None). A vehicle's bounding box is EGO_BOX unless `boxes` names another for its index.

THE LEVEL: `spawn_points`; the blueprint library holds `blueprints`, each with the attributes of BP_ATTRIBUTES (a design value
of this file; ros2_autoware_control's default is false unless `autoware_default` says otherwise, and absent with
`no_autoware_attribute`). spawn_actor makes an actor of the blueprint's attributes as set (`spawn_overrides` replaces some:
a server that ignores a set) with the box `npc_box`; its transform reads all zero until the tick after its spawn (INFERRED,
as fake_npc_carla.py's). destroy removes it from the world.

Every number here is this file's own design value for a test; none is a measurement.
"""
from __future__ import annotations

import fnmatch
import math
import types
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

MS = 1_000_000
TICK_WALL_NS = 50 * MS          # the fake project client's tick on the fake clock: one step of simulation per step of wall time
FAKE_LAW_DEG = 60.0             # the model's wheel angle at full steer [deg] (this file's)
FAKE_WHEELBASE_M = 2.9          # the model's wheelbase [m] (this file's)
FAKE_FLAT = ((0.0, 1.0), (120.0, 1.0))                   # the flat curve, read whole
FAKE_PREFIX = ((0.0, 1.0), (10.0, 0.5))                  # the 0.10.0 client class's default points: a 1.0 read never has them
FAKE_SHIPPED = ((0.0, 1.0), (20.0, 0.9), (60.0, 0.8), (120.0, 0.7))   # a vehicle's own curve as shipped (this file's)
FAKE_MAX_STEER = (70.0, 70.0, 0.0, 0.0)
FAKE_START_FRAME = 4000
FAKE_START_ELAPSED = 12.5
FAKE_START_POSE = (100.0, -50.0, 0.2, 30.0)              # the ego's x, y, z, yaw at the start
ASYNC_DELTA_S = 0.0371          # a free-running tick's length once the teardown left no fixed step (this file's; not one step)
VERSION = "1.0"
MAP_NAME = "Carla/Maps/Town10HD_Opt"
EGO_BOX = ((0.1, 0.0, 0.7), (2.5, 1.0, 0.8))             # (location, half extents) of the fake taxi's box
NPC_BOX = ((-0.2, 0.0, 0.7), (2.4, 1.0, 0.7))            # of a spawned car's: its centre off the origin, so a gap read between
                                                         # origins differs from one read between boxes
BP_ATTRIBUTES = ("role_name", "ros_name", "ros2_autoware_control", "sticky_control")
# The calls none of the three tools makes: each is recorded and raises. spawn_actor, apply_control and destroy (npc10.py's)
# and on_tick (follow10.py's) are modelled; each test holds the calls to its tool's own FORBIDDEN.
FORBIDDEN = ("apply_settings", "tick", "load_world", "reload_world", "apply_physics_control", "set_target_velocity",
             "set_target_angular_velocity", "set_transform", "get_trafficmanager", "set_autopilot", "try_spawn_actor",
             "apply_batch", "apply_batch_sync", "enable_constant_velocity", "set_publish_tf", "enable_for_ros")


class Forbidden(RuntimeError):
    """A call the fake refuses (recorded in sim.calls first)."""


def default_script(k: int) -> Dict[str, float]:
    """The fake project client's command at its tick k: a stand, a launch, a weave, a stop (acceleration in m/s^2)."""
    if k < 10:
        return {"accel": 0.0}
    if k < 60:
        return {"accel": 1.5}
    if k < 170:
        return {"accel": 0.2, "steer": 0.3 * math.sin((k - 60) * 2.0 * math.pi / 110.0)}
    if k < 230:
        return {"accel": -2.0}
    return {"accel": 0.0}


DEFAULT_ACTORS: Tuple[Tuple[str, Dict[str, str], Optional[int]], ...] = (
    ("vehicle.taxi.ford", {"role_name": "ego", "ros2_autoware_control": "true", "ros_name": "vehicle.taxi.ford"}, None),
    ("util.actor.empty", {"role_name": "", "ros_name": "base_link"}, 0),
    ("sensor.other.vehicle_status", {"role_name": "", "ros_name": ""}, 1),
    ("sensor.other.autoware_gnss", {"role_name": "", "ros_name": "map"}, 1),
    ("spectator", {}, None),
    ("traffic.traffic_light", {"role_name": ""}, None),
)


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


class Transform:
    def __init__(self, location: Optional[Location] = None, rotation: Optional[Rotation] = None) -> None:
        self.location = location if location is not None else Location()
        self.rotation = rotation if rotation is not None else Rotation()

    def get_forward_vector(self) -> Vector3D:
        y = math.radians(self.rotation.yaw)
        return Vector3D(math.cos(y), math.sin(y), 0.0)


class VehicleControl:
    def __init__(self, throttle: float = 0.0, steer: float = 0.0, brake: float = 0.0, hand_brake: bool = False,
                 reverse: bool = False, manual_gear_shift: bool = False, gear: int = 0) -> None:
        self.throttle, self.steer, self.brake = float(throttle), float(steer), float(brake)
        self.hand_brake, self.reverse, self.manual_gear_shift, self.gear = hand_brake, reverse, manual_gear_shift, gear


class WorldSettings:
    def __init__(self, synchronous_mode: bool = True, fixed_delta_seconds: Optional[float] = 0.05,
                 no_rendering_mode: bool = False, substepping: bool = True, max_substep_delta_time: float = 0.01,
                 max_substeps: int = 10) -> None:
        self.synchronous_mode, self.fixed_delta_seconds, self.no_rendering_mode = synchronous_mode, fixed_delta_seconds, no_rendering_mode
        self.substepping, self.max_substep_delta_time, self.max_substeps = substepping, max_substep_delta_time, max_substeps

    def copy(self) -> "WorldSettings":
        return WorldSettings(self.synchronous_mode, self.fixed_delta_seconds, self.no_rendering_mode, self.substepping,
                             self.max_substep_delta_time, self.max_substeps)


class WheelPhysicsControl:
    def __init__(self, max_steer_angle: float) -> None:
        self.max_steer_angle = float(max_steer_angle)


class VehiclePhysicsControl:
    def __init__(self, wheels: List[WheelPhysicsControl], steering_curve: List[Vector2D]) -> None:
        self.wheels = wheels
        self.steering_curve = steering_curve


class Timestamp:
    def __init__(self, frame: int, elapsed_seconds: float, delta_seconds: float) -> None:
        self.frame, self.elapsed_seconds, self.delta_seconds = frame, elapsed_seconds, delta_seconds


State = Tuple[Transform, Vector3D, Vector3D, Vector3D]       # transform, velocity, acceleration, angular velocity


class ActorSnapshot:
    """One actor as a tick's snapshot holds it: its state at that tick, whatever the actor reads later."""

    def __init__(self, ident: int, state: State) -> None:
        self.id = ident
        self._state = state

    def get_transform(self) -> Transform:
        return self._state[0]

    def get_velocity(self) -> Vector3D:
        return self._state[1]

    def get_acceleration(self) -> Vector3D:
        return self._state[2]

    def get_angular_velocity(self) -> Vector3D:
        return self._state[3]


class WorldSnapshot:
    def __init__(self, frame: int, elapsed: float, delta: float, actors: Sequence["Actor"]) -> None:
        self.frame = frame
        self.timestamp = Timestamp(frame, elapsed, delta)
        self._actors = {a.id: ActorSnapshot(a.id, a.state()) for a in actors}

    def find(self, actor_id: int) -> Optional[ActorSnapshot]:
        return self._actors.get(actor_id)


def _box(spec: Tuple[Tuple[float, float, float], Tuple[float, float, float]]) -> Any:
    return types.SimpleNamespace(location=Location(*spec[0]), extent=Location(*spec[1]), rotation=Rotation())


class Actor:
    def __init__(self, sim: "Sim", ident: int, type_id: str, attributes: Dict[str, str], parent: Optional["Actor"],
                 transform: Optional[Transform] = None, box: Any = None, ticked: bool = True) -> None:
        self.sim, self.id, self.type_id = sim, ident, type_id
        self.attributes = dict(attributes)
        self.parent = parent
        self.transform = transform if transform is not None else Transform()
        self.bounding_box = box if box is not None else _box(EGO_BOX)
        self.ticked = ticked
        self.alive = True
        self.control = VehicleControl()

    @property
    def is_alive(self) -> bool:
        return self.alive

    def get_transform(self) -> Transform:
        self.sim.call("get_transform")
        return self.transform if self.ticked else Transform()

    def state(self) -> State:
        """The actor as a snapshot of this instant holds it (no call recorded): its transform, and no motion."""
        t = self.transform if self.ticked else Transform()
        rot = Rotation(pitch=t.rotation.pitch, yaw=t.rotation.yaw, roll=t.rotation.roll)
        return Transform(Location(t.location.x, t.location.y, t.location.z), rot), Vector3D(), Vector3D(), Vector3D()

    def apply_control(self, control: VehicleControl) -> None:
        self.sim.call("apply_control")
        self.sim.controls.append((self.id, control))
        self.control = control

    def get_control(self) -> VehicleControl:
        self.sim.call("get_control")
        return self.control

    def destroy(self) -> bool:
        self.sim.call("destroy")
        if self.sim.server_gone:
            raise RuntimeError("fake: time-out of the server")
        if not self.alive:
            return False
        self.alive = False
        self.sim.destroyed.append(self.id)
        return not self.sim.destroy_answers_false

    def __getattr__(self, name: str) -> Any:
        if name in FORBIDDEN:
            return self.sim.refused(name)
        raise AttributeError(name)


class Vehicle(Actor):
    """The ego: the model of the module docstring."""

    def __init__(self, sim: "Sim", ident: int, type_id: str, attributes: Dict[str, str], box: Any) -> None:
        super().__init__(sim, ident, type_id, attributes, None, None, box, True)
        self.x, self.y, self.z, self.yaw = FAKE_START_POSE
        self.v = self.a = self.yaw_rate = self.steer = 0.0

    def _fwd(self) -> Tuple[float, float]:
        y = math.radians(self.yaw)
        return math.cos(y), math.sin(y)

    def get_velocity(self) -> Vector3D:
        self.sim.call("get_velocity")
        f = self._fwd()
        return Vector3D(self.v * f[0], self.v * f[1], 0.0)

    def get_acceleration(self) -> Vector3D:
        self.sim.call("get_acceleration")
        f = self._fwd()
        return Vector3D(self.a * f[0], self.a * f[1], 0.0)

    def pose(self) -> List[float]:
        """The transform as x, y, z, roll, pitch, yaw (the truth a take is held to; no call recorded)."""
        return [self.x, self.y, self.z, -0.25, 0.5, self.yaw]

    def vectors(self) -> List[List[float]]:
        """The velocity, acceleration and angular velocity as [x, y, z] each (the truth a take is held to; no call recorded)."""
        f = self._fwd()
        return [[self.v * f[0], self.v * f[1], 0.0], [self.a * f[0], self.a * f[1], 0.0], [0.0, 0.0, self.yaw_rate]]

    def state(self) -> State:
        x, y, z, roll, pitch, yaw = self.pose()
        v, a, w = (Vector3D(*xyz) for xyz in self.vectors())
        return Transform(Location(x, y, z), Rotation(pitch=pitch, yaw=yaw, roll=roll)), v, a, w

    def get_transform(self) -> Transform:
        self.sim.call("get_transform")
        x, y, z, roll, pitch, yaw = self.pose()
        return Transform(Location(x, y, z), Rotation(pitch=pitch, yaw=yaw, roll=roll))

    def get_angular_velocity(self) -> Vector3D:
        self.sim.call("get_angular_velocity")
        return Vector3D(0.0, 0.0, self.yaw_rate)

    def get_control(self) -> VehicleControl:
        self.sim.call("get_control")
        c: Dict[str, Any] = {"throttle": 0.0, "steer": self.steer, "brake": 0.0, "hand_brake": False, "reverse": False,
                             "manual_gear_shift": False, "gear": 0}
        c.update(self.sim.control_at.get(self.sim.ticks - 1, {}))
        return VehicleControl(**c)

    def get_physics_control(self) -> VehiclePhysicsControl:
        self.sim.call("get_physics_control")
        if self.sim.physics_raises:
            raise RuntimeError("fake: the physics control could not be read")
        return VehiclePhysicsControl([WheelPhysicsControl(m) for m in self.sim.max_steer],
                                     [Vector2D(x, y) for x, y in self.sim.curve_read])

    def integrate(self, cmd: Dict[str, float], dt: float) -> None:
        accel, steer = float(cmd.get("accel", 0.0)), float(cmd.get("steer", 0.0))
        v_new = max(0.0, self.v + accel * dt)
        self.a = (v_new - self.v) / dt
        self.v, self.steer = v_new, steer
        angle = FAKE_LAW_DEG * steer
        self.yaw_rate = math.degrees(self.v * math.tan(math.radians(angle)) / FAKE_WHEELBASE_M)
        self.yaw = (self.yaw + self.yaw_rate * dt + 540.0) % 360.0 - 180.0
        f = self._fwd()
        self.x += self.v * f[0] * dt
        self.y += self.v * f[1] * dt


class ActorList(list):
    def filter(self, pattern: str) -> "ActorList":
        return ActorList(a for a in self if fnmatch.fnmatchcase(a.type_id, pattern))

    def find(self, ident: int) -> Optional[Actor]:
        return next((a for a in self if a.id == ident), None)


class Blueprint:
    def __init__(self, sim: "Sim", id_: str) -> None:
        self.sim, self.id = sim, id_
        self.attributes: Dict[str, str] = {k: "" for k in BP_ATTRIBUTES}
        self.attributes["ros2_autoware_control"] = sim.autoware_default
        self.attributes["sticky_control"] = "true"
        if sim.no_autoware_attribute:
            del self.attributes["ros2_autoware_control"]

    def has_attribute(self, key: str) -> bool:
        return key in self.attributes

    def set_attribute(self, key: str, value: str) -> None:
        self.sim.call("set_attribute:%s=%s" % (key, value))
        if key not in self.attributes:
            raise IndexError("fake: no attribute %s" % key)
        self.attributes[key] = value


class Library:
    def __init__(self, sim: "Sim") -> None:
        self.sim = sim

    def find(self, id_: str) -> Blueprint:
        self.sim.call("find:%s" % id_)
        if id_ not in self.sim.blueprints:
            raise IndexError("fake: no blueprint " + id_)
        return Blueprint(self.sim, id_)


class Map:
    def __init__(self, sim: "Sim") -> None:
        self.sim, self.name = sim, sim.map_name

    def get_spawn_points(self) -> List[Transform]:
        return list(self.sim.spawn_points)


class Sim:
    """The fake simulator's shared state (also the module's `sim` attribute)."""

    def __init__(self, clock: "Clock", *, client_version: str = VERSION, server_version: str = VERSION, map_name: str = MAP_NAME,
                 actors: Sequence[Tuple[str, Dict[str, str], Optional[int]]] = DEFAULT_ACTORS,
                 boxes: Optional[Dict[int, Any]] = None, settings: Optional[Dict[str, Any]] = None,
                 settings_at: Optional[Dict[int, Dict[str, Any]]] = None,
                 curve_read: Sequence[Tuple[float, float]] = FAKE_FLAT, max_steer: Sequence[float] = FAKE_MAX_STEER,
                 ticks: int = 240, tick_wall_ns: Optional[Callable[[int], int]] = None, frame_jump_at: Optional[int] = None,
                 ego_gone_at: Optional[int] = None, teardown_at: Optional[int] = None,
                 settings_after: Optional[Dict[int, Dict[str, Any]]] = None, late_callback_at: Optional[int] = None,
                 script: Callable[[int], Dict[str, float]] = default_script,
                 control_at: Optional[Dict[int, Dict[str, Any]]] = None, physics_raises: bool = False,
                 interrupt_at: Optional[int] = None, snapshot_pending: bool = False,
                 on_frame: Optional[Callable[["Sim", int], None]] = None, server_gone: bool = False,
                 blueprints: Sequence[str] = ("vehicle.lincoln.mkz", "vehicle.taxi.ford"), autoware_default: str = "false",
                 no_autoware_attribute: bool = False, spawn_overrides: Optional[Dict[str, str]] = None,
                 spawn_raises: bool = False, npc_box: Any = None, destroy_answers_false: bool = False) -> None:
        self.clock = clock
        self.client_version, self.server_version, self.map_name = client_version, server_version, map_name
        self.settings = WorldSettings(**(settings or {}))
        self.settings_at = dict(settings_at or {})
        self.curve_read = list(curve_read)
        self.max_steer = tuple(max_steer)
        self.ticks_planned = ticks
        self.tick_wall_ns = tick_wall_ns or (lambda k: TICK_WALL_NS)
        self.frame_jump_at, self.ego_gone_at = frame_jump_at, ego_gone_at
        self.teardown_at, self.late_callback_at = teardown_at, late_callback_at
        self.settings_after = dict(settings_after or {})
        self.free_delta_s: Optional[float] = None
        self.held_snapshot: Optional[WorldSnapshot] = None
        self.script = script
        self.control_at = dict(control_at or {})
        self.physics_raises = physics_raises
        self.interrupt_at = interrupt_at
        self.snapshot_pending = snapshot_pending
        self.on_frame = on_frame
        self.server_gone = server_gone
        self.blueprints = tuple(blueprints)
        self.autoware_default, self.no_autoware_attribute = autoware_default, no_autoware_attribute
        self.spawn_overrides = dict(spawn_overrides or {})
        self.spawn_raises = spawn_raises
        self.npc_box = npc_box
        self.destroy_answers_false = destroy_answers_false
        self.spawn_points = [Transform(Location(10.0 * k, 1.0 * k, 0.6), Rotation(yaw=0.32)) for k in range(60)]
        self.calls: List[str] = []
        self.wait_timeouts: List[float] = []
        self.controls: List[Tuple[int, VehicleControl]] = []
        self.spawned: List[Tuple[Blueprint, Transform, Any]] = []
        self.destroyed: List[int] = []
        self.truth: List[List[float]] = []
        self.truth_vectors: List[List[List[float]]] = []
        self.client_timeout: Optional[float] = None
        self.frame = FAKE_START_FRAME
        self.elapsed = FAKE_START_ELAPSED
        self.ticks = 0
        self.next_tick_ns = clock.now + TICK_WALL_NS
        self.callbacks: Dict[int, Callable[[Any], None]] = {}
        self.next_cb = 1
        self.actors = ActorList()
        made: List[Actor] = []
        for k, (type_id, attrs, parent) in enumerate(actors):
            box = (boxes or {}).get(k)
            if type_id.startswith("vehicle.") and attrs.get("role_name") == "ego":
                a: Actor = Vehicle(self, 100 + k, type_id, attrs, box if box is not None else _box(EGO_BOX))
            else:
                a = Actor(self, 100 + k, type_id, attrs, made[parent] if parent is not None else None,
                          Transform(Location(5.0 * k, 2.0 * k, 0.1), Rotation(yaw=90.0)),
                          box if box is not None else _box(EGO_BOX))
            made.append(a)
            self.actors.append(a)
        self.ego: Optional[Vehicle] = next((a for a in made if isinstance(a, Vehicle)), None)

    def call(self, name: str) -> None:
        self.calls.append(name)

    def refused(self, name: str) -> Callable[..., Any]:
        def call(*a: Any, **k: Any) -> Any:
            self.calls.append(name)
            raise Forbidden("fake: %s is a call no take-side tool makes" % name)
        return call

    def alive(self) -> List[Actor]:
        return [a for a in self.actors if a.alive]

    def step_s(self) -> float:
        fixed = self.settings.fixed_delta_seconds
        if fixed is None and self.free_delta_s is not None:
            return self.free_delta_s
        return float(fixed or 0.05)

    def project_actors(self) -> List[Actor]:
        """The ego and every actor riding on it (its base_link and the two sensors): what the project client spawned."""
        out = []
        for a in self.actors:
            p: Optional[Actor] = a
            while p is not None and p is not self.ego:
                p = p.parent
            if p is not None:
                out.append(a)
        return out

    def tick(self) -> None:
        """One tick of the fake project client (THE PROJECT CLIENT in the module docstring)."""
        k = self.ticks
        self.ticks += 1
        for key, value in self.settings_at.get(k, {}).items():
            setattr(self.settings, key, value)
        if self.ego_gone_at is not None and k == self.ego_gone_at and self.ego is not None:
            self.ego.alive = False
        if self.teardown_at is not None and k == self.teardown_at:
            for a in self.project_actors():
                a.alive = False
        dt = self.step_s()
        self.frame += 2 if self.frame_jump_at is not None and k == self.frame_jump_at else 1
        self.elapsed += dt
        if self.ego is not None and self.ego.alive:
            self.ego.integrate(self.script(k), dt)
            self.truth.append(self.ego.pose())
            self.truth_vectors.append(self.ego.vectors())
        for a in self.actors:
            a.ticked = True
        if self.on_frame is not None:
            self.on_frame(self, k)
        if self.interrupt_at is not None and k == self.interrupt_at:
            raise KeyboardInterrupt
        snap = WorldSnapshot(self.frame, self.elapsed, dt, self.alive())
        if self.late_callback_at is not None and k == self.late_callback_at:
            self.held_snapshot = snap
        else:
            held, self.held_snapshot = self.held_snapshot, None
            for s in ([held] if held is not None else []) + [snap]:
                for cb in list(self.callbacks.values()):
                    cb(s)
        for key, value in self.settings_after.get(k, {}).items():
            setattr(self.settings, key, value)
        if self.teardown_at is not None and k == self.teardown_at:
            self.settings.synchronous_mode, self.settings.fixed_delta_seconds = False, None
            self.free_delta_s = ASYNC_DELTA_S

    def advance_to(self, end_ns: int) -> None:
        """The fake clock moves to end_ns, ticking the world at every tick instant on the way."""
        while not self.server_gone and self.ticks < self.ticks_planned and self.next_tick_ns <= end_ns:
            self.clock.now = self.next_tick_ns
            self.tick()
            self.next_tick_ns += int(self.tick_wall_ns(self.ticks))
        self.clock.now = max(self.clock.now, end_ns)

    def actor_of_role(self, role: str) -> Actor:
        found = [a for a in self.alive() if a.attributes.get("role_name") == role]
        assert len(found) == 1, found
        return found[0]


class World:
    def __init__(self, sim: Sim) -> None:
        self.sim = sim
        self.born_frame = sim.frame       # a tick after this frame hands a client with snapshot_pending its first snapshot
        self.read = False                 # an actor read was made on this world
        self.waited = False               # a wait_for_tick was made on this world

    def _snap(self) -> WorldSnapshot:
        return WorldSnapshot(self.sim.frame, self.sim.elapsed, self.sim.step_s(), self.sim.alive())

    def get_settings(self) -> WorldSettings:
        self.sim.call("get_settings")
        return self.sim.settings.copy()

    def get_map(self) -> Map:
        self.sim.call("get_map")
        return Map(self.sim)

    def get_blueprint_library(self) -> Library:
        self.sim.call("get_blueprint_library")
        return Library(self.sim)

    def get_actors(self, ids: Any = None) -> ActorList:
        self.sim.call("get_actors")
        self.read = True
        if self.sim.snapshot_pending and self.sim.frame == self.born_frame:
            return ActorList()                                  # no snapshot yet: the client knows no actor
        return ActorList(self.sim.alive())

    def spawn_actor(self, bp: Blueprint, transform: Transform, attach_to: Any = None) -> Actor:
        sim = self.sim
        sim.call("spawn_actor:%s" % bp.id)
        sim.spawned.append((bp, transform, attach_to))
        if sim.spawn_raises:
            raise RuntimeError("fake: Spawn failed because of collision at spawn position")
        attrs = dict(bp.attributes, **sim.spawn_overrides)
        actor = Actor(sim, 1000 + len(sim.spawned), bp.id, attrs, attach_to, transform,
                      sim.npc_box if sim.npc_box is not None else _box(NPC_BOX), False)
        sim.actors.append(actor)
        return actor

    def wait_for_tick(self, seconds: float = 10.0) -> WorldSnapshot:
        """THE FIRST SNAPSHOT in the module docstring; the default `seconds` is the client's own."""
        sim = self.sim
        sim.call("wait_for_tick")
        sim.wait_timeouts.append(seconds)
        held = not sim.snapshot_pending and not self.read and not self.waited
        self.waited = True
        if held and not sim.server_gone:
            return self._snap()
        deadline = sim.clock.now + max(0, int(math.ceil(float(seconds) * 1e9)))
        if not sim.server_gone and sim.ticks < sim.ticks_planned and sim.next_tick_ns <= deadline:
            sim.advance_to(sim.next_tick_ns)
            return self._snap()
        sim.advance_to(deadline)
        raise RuntimeError("fake: time-out of %dms while waiting for the simulator" % int(round(float(seconds) * 1000)))

    def on_tick(self, callback: Callable[[Any], None]) -> int:
        self.sim.call("on_tick")
        ident = self.sim.next_cb
        self.sim.next_cb += 1
        self.sim.callbacks[ident] = callback
        return ident

    def remove_on_tick(self, ident: int) -> None:
        self.sim.call("remove_on_tick")
        self.sim.callbacks.pop(ident, None)

    def __getattr__(self, name: str) -> Any:
        if name in FORBIDDEN:
            return self.sim.refused(name)
        raise AttributeError(name)


class Client:
    def __init__(self, host: str, port: int) -> None:
        self.sim: Sim = _SIM["sim"]
        self.sim.call("connect:%s:%d" % (host, port))

    def set_timeout(self, seconds: float) -> None:
        self.sim.call("set_timeout")
        self.sim.client_timeout = float(seconds)

    def get_client_version(self) -> str:
        self.sim.call("get_client_version")
        return self.sim.client_version

    def get_server_version(self) -> str:
        self.sim.call("get_server_version")
        if self.sim.server_gone:
            raise RuntimeError("fake: time-out of the server")
        return self.sim.server_version

    def get_world(self) -> World:
        self.sim.call("get_world")
        return World(self.sim)

    def __getattr__(self, name: str) -> Any:
        if name in FORBIDDEN:
            return self.sim.refused(name)
        raise AttributeError(name)


_SIM: Dict[str, Sim] = {}


class Clock:
    """A fake monotonic clock in ns: sleep(s) moves it exactly, and the fake project client ticks at the instants it passes.
    seconds() is the same clock in seconds, for a tool that reads time.monotonic."""

    def __init__(self, start_ns: int = 7_000 * MS) -> None:
        self.now = start_ns
        self.sleeps: List[float] = []
        self.sim: Optional[Sim] = None

    def __call__(self) -> int:
        return self.now

    def seconds(self) -> float:
        return self.now / 1e9

    def sleep(self, seconds: float) -> None:
        assert seconds >= 0 and math.isfinite(seconds), seconds
        self.sleeps.append(seconds)
        end = self.now + max(0, int(math.ceil(seconds * 1e9)))
        if self.sim is not None:
            self.sim.advance_to(end)
        self.now = max(self.now, end)


def make(clock: Optional[Clock] = None, **faults: Any) -> types.ModuleType:
    """A fresh fake `carla` module (its simulator in `.sim`, its clock in `.clock`)."""
    clk = clock if clock is not None else Clock()
    sim = Sim(clk, **faults)
    clk.sim = sim
    _SIM["sim"] = sim
    mod = types.ModuleType("carla")
    for name in ("Client", "Location", "Rotation", "Transform", "VehicleControl", "WorldSettings", "Vector2D", "Vector3D"):
        setattr(mod, name, globals()[name])
    mod.sim = sim            # type: ignore[attr-defined]
    mod.clock = clk          # type: ignore[attr-defined]
    return mod
