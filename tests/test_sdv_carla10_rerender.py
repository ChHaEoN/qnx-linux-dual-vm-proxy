"""The re-render of a CARLA 1.0 take (sdv/carla10/rerender10.py and README.md's section on it): SDV Phase 9's CARLA 1.0
switch (its specification is in the project's design notes).

What is tested, and how. No CARLA, Docker, GPU or network is used: rerender10.py runs in this process against a stand-in
for the `carla` 1.0 client module written here (FakeCarla), which models only what the re-render reads and calls: a fresh
rendering server's world, its settings, its blueprint library, a vehicle placed by set_transform with physics off, and RGB
cameras that deliver one BGRA image per tick, each tagged with the tick's frame. Every take is synthetic, written here in
follow10.py's four files (capture.json, script.jsonl, steps.jsonl, take.sha256); no take, frame or recording of a run is
read.

- The take's reading: the four files and their sums, a completed passive 1.0 take of the taxi under a 1.0 name, the step
  keys with the transform on every step, consecutive frames; each refusal exits 2 and writes nothing.
- The output folder: an existing, writable, empty folder outside every work tree, or refused before connecting.
- The server: client and server both 1.0, no vehicle or sensor before the spawn (a fresh server), read before any
  load_world (the stand-in's load_world drops the old world's vehicles and sensors, as CARLA's does) and after one, the
  take's map (loaded when the world holds another, refused when it still does), synchronous mode at the take's step with
  rendering on, each read back.
- The placing: the take's blueprint under the re-render's own role, spawned SPAWN_LIFT_M above the first step, physics off
  and the first step's transform set before the first tick, the take's transform set before each tick in the take's order,
  the front wheels turned visually from the recorded steer; two cameras, chase and front, on the vehicle.
- The frames: every EVERY-th step of each view as an RGB PNG of the camera's size, its pixels the camera's BGRA image of
  that tick, a band at the bottom carrying the SIMULATED label with the CARLA credit; frames.json and frames.sha256; the
  verdict line; no wall-clock value and no count anywhere in the output.
- The end: the cameras stopped and destroyed, the vehicle destroyed, the world's settings put back, also after a refusal, a
  failure, a Ctrl-C (130) or a SIGTERM (143); an interrupt inside the cleanup, or a server that stopped answering (the
  stand-in's calls raise libcarla's time-out), skips the server calls left and still writes the files and the verdict.
- FORBIDDEN, held against the source and against the stand-in's record of calls.
- README.md's section: its place, its row, its words, no figure the results guard would question.

What this does NOT show: that the re-render reaches a rendering 1.0 server, that a 1.0 server renders on the Linux boot,
that CARLA's cameras deliver their images as the stand-in does (one per tick, tagged with the tick's frame), that
set_wheel_steer_direction turns the wheels on 1.0, that the client image runs the file, or what the frames look like. No
timing is taken or claimed.
"""
import ast
import hashlib
import importlib.util
import json
import os
import re
import signal
import struct
import sys
import types
import zlib
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
CARLA10 = REPO / "sdv" / "carla10"
RERENDER = CARLA10 / "rerender10.py"
README = CARLA10 / "README.md"
NAME = "20261120-carla10-3"


def _load(name: str, path: Path) -> Any:
    """A file of the tree loaded by path under a name of this module's own, no bytecode written; None when it is missing."""
    if name in sys.modules:
        return sys.modules[name]
    if not path.is_file():
        return None
    spec = importlib.util.spec_from_file_location(name, str(path))
    assert spec is not None and spec.loader is not None, path
    mod = importlib.util.module_from_spec(spec)
    saved = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
    except BaseException:
        sys.modules.pop(name, None)
        raise
    finally:
        sys.dont_write_bytecode = saved
    return mod


rr = _load("carla10rr_rerender10", RERENDER)        # every case needs it: a missing file fails them, never skips them
follow = _load("carla10rr_follow10", CARLA10 / "follow10.py")
frameset = _load("carla10rr_frameset", REPO / "sdv" / "carla" / "frameset.py")

# Small frames keep the stand-in's runs short; one test renders at the module's own size.
W, H = 320, 180


# =================================================================================================================
# A synthetic take in follow10.py's form (this file's design values; none is a measurement)
# =================================================================================================================

def step_row(i: int, frame: int) -> Dict[str, Any]:
    x, y = 100.0 + 0.5 * i, -50.0 - 0.1 * i
    return {"i": i, "frame": frame, "elapsed_s": 12.5 + 0.05 * i, "t_vals_ns": 50_000_000 * i, "t_cur_ns": 50_000_000 * i,
            "seg": "passive", "gear": 0, "v": [10.0, 0.0, 0.0], "a": [0.0, 0.0, 0.0], "fwd": [1.0, 0.0, 0.0], "w": [0.0, 0.0, 0.0],
            "steer": round(0.01 * (i % 7) - 0.03, 4), "throttle": 0.0, "brake": 0.0, "reverse": False,
            "transform": [x, y, 0.2 + 0.001 * i, 0.1 * (i % 3), -0.2 * (i % 2), 30.0 + i]}


def write_take(root: Path, n: int = 7, name: str = NAME, capture: Optional[Dict[str, Any]] = None,
               rows: Optional[List[Dict[str, Any]]] = None, sums: bool = True) -> Path:
    """A completed passive 1.0 take of the taxi in follow10.py's four files, under root/take."""
    take = root / "take"
    take.mkdir(parents=True)
    if rows is None:
        rows = [step_row(i, 4000 + i) for i in range(n)]
    cap: Dict[str, Any] = {k: None for k in follow.CAPTURE_KEYS}
    cap.update({"format": follow.FORMAT, "mode": follow.MODE, "name": name, "client_version": "1.0", "server_version": "1.0",
                "map": "Carla/Maps/Town10HD_Opt", "blueprint": follow.BLUEPRINT, "role_name": follow.ROLE_NAME, "ego_id": 24,
                "world_settings": [{"at": "attach", "after_frame": None, "held": "tie",
                                    "settings": {"synchronous_mode": True, "fixed_delta_seconds": 0.05, "no_rendering_mode": False,
                                                 "substepping": True, "max_substep_delta_time": 0.002, "max_substeps": 25}}],
                "physics_read": {"max_steer_angle": [70.0, 70.0, 0.0, 0.0], "steering_curve": [[0.0, 1.0], [120.0, 1.0]]},
                "steps": len(rows), "end": "ego-gone", "completed": True, "refused": None, "errors": []})
    cap.update(capture or {})
    (take / "steps.jsonl").write_text("".join(json.dumps(r, separators=(",", ":")) + "\n" for r in rows), encoding="ascii")
    (take / "script.jsonl").write_bytes(b"")
    (take / "capture.json").write_text(json.dumps(cap, indent=1) + "\n", encoding="utf-8")
    if sums:
        lines = "".join("%s  %s\n" % (hashlib.sha256((take / f).read_bytes()).hexdigest(), f) for f in follow.TAKE_FILES)
        (take / "take.sha256").write_text(lines, encoding="ascii")
    return take


def resum(take: Path) -> None:
    lines = "".join("%s  %s\n" % (hashlib.sha256((take / f).read_bytes()).hexdigest(), f) for f in follow.TAKE_FILES)
    (take / "take.sha256").write_text(lines, encoding="ascii")


# =================================================================================================================
# The stand-in for the carla 1.0 client module (this file's own; not CARLA's)
# =================================================================================================================

class Obj(types.SimpleNamespace):
    pass


def bgra(frame: int, w: int, h: int) -> bytes:
    """A camera image of the stand-in: every pixel B = frame mod 256, G = 64, R = 200, A = 255."""
    return bytes((frame % 256, 64, 200, 255)) * (w * h)


class FakeSim:
    def __init__(self, server_version: str = "1.0", map_name: str = "Carla/Maps/Town10HD_Opt", loads: Optional[str] = None,
                 preexisting: tuple = (), skip_image_at: Optional[int] = None, no_rendering_sticks: bool = False,
                 interrupt_at: Optional[int] = None, interrupt: type = KeyboardInterrupt, wheel_steer: bool = True,
                 size: Optional[tuple] = None, appears_on_load: tuple = (), dead_at: Optional[int] = None,
                 interrupt_on: Optional[str] = None, sync_sticks: bool = True, later_image_at: Optional[int] = None,
                 fail_on: Optional[str] = None, interrupt_on_exc: Optional[type] = None, start_no_rendering: bool = False,
                 fd_reads: Optional[float] = None, wheel_override: bool = True) -> None:
        self.calls: List[tuple] = []
        self.server_version, self.map_name, self.loads = server_version, map_name, loads
        self.skip_image_at, self.no_rendering_sticks = skip_image_at, no_rendering_sticks
        self.interrupt_at, self.interrupt, self.wheel_steer, self.size = interrupt_at, interrupt, wheel_steer, size
        self.appears_on_load, self.dead_at, self.interrupt_on = appears_on_load, dead_at, interrupt_on
        self.sync_sticks, self.later_image_at, self.fail_on = sync_sticks, later_image_at, fail_on
        self.interrupt_on_exc = interrupt_on_exc      # the interrupt_on call's own exception, when not `interrupt`
        self.fd_reads = fd_reads                      # the fixed step the server reads back, when not the one applied
        self.wheel_override = wheel_override          # 1.0's form: set_wheel_animation_override exists and the steer needs it on
        self.bp_attrs: List[tuple] = []              # (blueprint, its attributes) of every spawn
        self.dead = False                            # past dead_at every server call times out, as a dead server's does
        self.frame = 9000
        self.ticks = 0
        self.settings = Obj(synchronous_mode=False, fixed_delta_seconds=None, no_rendering_mode=start_no_rendering, substepping=True,
                            max_substep_delta_time=0.01, max_substeps=10)
        self.actors: List[Any] = []
        self.next_id = 100
        for type_id in preexisting:
            self.actors.append(self.actor(type_id, {}, None))
        self.actors.append(self.actor("spectator", {}, None))
        self.actors.append(self.actor("traffic.traffic_light", {}, None))
        self.placed: List[List[float]] = []          # the vehicle's transform at each tick, as set before it
        self.spawned: List[tuple] = []               # (blueprint, transform) of every spawn
        self.steer_set: List[tuple] = []

    def actor(self, type_id: str, attributes: Dict[str, str], parent: Any) -> Any:
        self.next_id += 1
        return FakeActor(self, self.next_id, type_id, attributes, parent)

    def record(self, name: str, *args: Any) -> None:
        self.calls.append((name,) + args)
        if name in rr_forbidden():
            raise AssertionError("a FORBIDDEN call: %s" % name)
        if self.dead and name in SERVER_CALLS:
            raise RuntimeError(TIME_OUT)
        if self.interrupt_on == name:
            self.interrupt_on = None
            raise (self.interrupt_on_exc or self.interrupt)("interrupted")
        if self.fail_on == name:
            self.fail_on = None
            raise RuntimeError("the server refused %s" % name)

    def tick(self) -> int:
        self.ticks += 1
        if self.dead_at is not None and self.ticks == self.dead_at:
            self.dead = True
            raise RuntimeError(TIME_OUT)
        if self.interrupt_at is not None and self.ticks == self.interrupt_at:
            raise self.interrupt("interrupted")
        self.frame += 1
        veh = [a for a in self.actors if a.type_id.startswith("vehicle.")]
        if veh:
            self.placed.append(list(veh[0].tr))
        for a in list(self.actors):
            if a.type_id == "sensor.camera.rgb" and a.callback is not None:
                if self.skip_image_at is not None and self.ticks == self.skip_image_at:
                    continue
                w, h = self.size or (int(a.attributes["image_size_x"]), int(a.attributes["image_size_y"]))
                shown = self.frame + 1 if self.later_image_at is not None and self.ticks == self.later_image_at else self.frame
                a.callback(Obj(frame=shown, width=w, height=h, raw_data=bgra(self.frame, w, h)))
        return self.frame


# The calls that reach the server, and the client's error when it does not answer (libcarla's wording, as 0.9.x has it).
SERVER_CALLS = ("tick", "stop", "destroy", "apply_settings", "spawn_actor", "set_transform", "load_world", "listen",
                "set_simulate_physics", "set_wheel_steer_direction", "set_wheel_animation_override")
TIME_OUT = "time-out of 5000ms while waiting for the simulator, make sure the simulator is ready and connected to 127.0.0.1:2000"


def rr_forbidden() -> tuple:
    return tuple(rr.FORBIDDEN) if rr is not None else ()


class FakeActor:
    def __init__(self, sim: FakeSim, actor_id: int, type_id: str, attributes: Dict[str, str], parent: Any) -> None:
        self.sim, self.id, self.type_id, self.attributes, self.parent = sim, actor_id, type_id, dict(attributes), parent
        self.tr = [0.0] * 6
        self.physics = True
        self.callback: Any = None
        self.alive = True
        self.override = False
        if sim.wheel_steer and type_id.startswith("vehicle."):
            self.set_wheel_steer_direction = self._steer
            if sim.wheel_override:
                self.set_wheel_animation_override = self._override

    def _override(self, enabled: bool) -> None:
        self.sim.record("set_wheel_animation_override", enabled)
        self.override = enabled

    def set_simulate_physics(self, on: bool) -> None:
        self.sim.record("set_simulate_physics", self.type_id, on)
        self.physics = on

    def set_transform(self, t: Any) -> None:
        self.sim.record("set_transform", self.type_id)
        self.tr = [t.location.x, t.location.y, t.location.z, t.rotation.roll, t.rotation.pitch, t.rotation.yaw]

    def _steer(self, wheel: str, angle: float) -> None:
        self.sim.record("set_wheel_steer_direction", wheel, angle)
        if self.sim.wheel_override and not self.override:    # the 1.0 server's answer, as read from one
            raise RuntimeError("Responding error from function set_wheel_steer_direction: Wheel animation override is off, "
                               "enable it with set_wheel_animation_override first.")
        self.sim.steer_set.append((self.sim.ticks, wheel, angle))

    def listen(self, cb: Any) -> None:
        self.sim.record("listen", self.attributes.get("role_name"))
        self.callback = cb

    def stop(self) -> None:
        self.sim.record("stop", self.type_id)
        self.callback = None

    def destroy(self) -> bool:
        self.sim.record("destroy", self.type_id)
        self.alive = False
        if self in self.sim.actors:
            self.sim.actors.remove(self)
        return True


class FakeBP:
    def __init__(self, bp_id: str) -> None:
        self.id = bp_id
        self.attrs: Dict[str, str] = {"role_name": "", "image_size_x": "800", "image_size_y": "600", "ros2_autoware_control": "true"}

    def has_attribute(self, k: str) -> bool:
        return k in self.attrs

    def set_attribute(self, k: str, v: str) -> None:
        self.attrs[k] = v


class FakeWorld:
    def __init__(self, sim: FakeSim) -> None:
        self.sim = sim

    def get_map(self) -> Any:
        return Obj(name=self.sim.map_name)

    def get_actors(self) -> List[Any]:
        return list(self.sim.actors)

    def get_settings(self) -> Any:
        return Obj(**vars(self.sim.settings))

    def apply_settings(self, s: Any) -> int:
        self.sim.record("apply_settings", dict(vars(s)))
        self.sim.settings = Obj(**vars(s))
        if self.sim.no_rendering_sticks:
            self.sim.settings.no_rendering_mode = True
        if not self.sim.sync_sticks and s.synchronous_mode:
            self.sim.settings.synchronous_mode = False
        if self.sim.fd_reads is not None and s.synchronous_mode:
            self.sim.settings.fixed_delta_seconds = self.sim.fd_reads
        return self.sim.frame

    def get_blueprint_library(self) -> Any:
        return Obj(find=lambda bp_id: FakeBP(bp_id))

    def spawn_actor(self, bp: Any, transform: Any, attach_to: Any = None) -> Any:
        self.sim.record("spawn_actor", bp.id, attach_to.type_id if attach_to is not None else None)
        a = self.sim.actor(bp.id, bp.attrs, attach_to)
        a.tr = [transform.location.x, transform.location.y, transform.location.z, transform.rotation.roll,
                transform.rotation.pitch, transform.rotation.yaw]
        self.sim.spawned.append((bp.id, list(a.tr)))
        self.sim.bp_attrs.append((bp.id, dict(bp.attrs)))
        self.sim.actors.append(a)
        return a

    def tick(self, seconds: float = 10.0) -> int:
        self.sim.record("tick", seconds)
        return self.sim.tick()


class FakeClient:
    def __init__(self, sim: FakeSim, host: str, port: int) -> None:
        self.sim = sim
        sim.record("Client", host, port)

    def set_timeout(self, s: float) -> None:
        self.sim.record("set_timeout", s)

    def get_client_version(self) -> str:
        return "1.0"

    def get_server_version(self) -> str:
        return self.sim.server_version

    def get_world(self) -> Any:
        return FakeWorld(self.sim)

    def load_world(self, name: str) -> Any:
        """CARLA's form: the old world's vehicles and sensors go with it; appears_on_load stands for another client's."""
        self.sim.record("load_world", name)
        self.sim.map_name = self.sim.loads if self.sim.loads is not None else "Carla/Maps/" + name.split("/")[-1]
        self.sim.actors = [a for a in self.sim.actors if not a.type_id.startswith(("vehicle.", "sensor."))]
        for type_id in self.sim.appears_on_load:
            self.sim.actors.append(self.sim.actor(type_id, {}, None))
        return FakeWorld(self.sim)


def make_carla(**faults: Any) -> Any:
    sim = FakeSim(**faults)
    mod = types.SimpleNamespace(
        sim=sim,
        Client=lambda host, port: FakeClient(sim, host, port),
        Location=lambda x=0.0, y=0.0, z=0.0: Obj(x=x, y=y, z=z),
        Rotation=lambda pitch=0.0, yaw=0.0, roll=0.0: Obj(pitch=pitch, yaw=yaw, roll=roll),
        Transform=lambda location=None, rotation=None: Obj(location=location or Obj(x=0.0, y=0.0, z=0.0),
                                                           rotation=rotation or Obj(pitch=0.0, yaw=0.0, roll=0.0)),
        VehicleWheelLocation=Obj(FL_Wheel="FL", FR_Wheel="FR"),
    )
    return mod


def run_render(tmp_path: Path, take: Optional[Path] = None, out: Optional[Path] = None, extra: tuple = (), size: tuple = (W, H),
               monkeypatch: Any = None, **faults: Any):
    """`rerender10.py render` in this process against a fresh stand-in. Returns (exit code, carla, out)."""
    if take is None:
        take = write_take(tmp_path)
    if out is None:
        out = tmp_path / "frames"
        out.mkdir()
    if monkeypatch is not None:
        monkeypatch.setattr(rr, "WIDTH", size[0])
        monkeypatch.setattr(rr, "HEIGHT", size[1])
    carla = make_carla(**faults)
    rc = rr.main(["render", "--take", str(take), "--out", str(out)] + list(extra), carla=carla)
    return rc, carla, out


def png_rgb(data: bytes) -> tuple:
    """(width, height, the RGB bytes) of a PNG rerender10.py writes (8-bit RGB, filter 0 on every row)."""
    info = frameset.png_info(data)
    assert (info["bit_depth"], info["colour_type"], info["interlace"]) == (8, 2, 0), info
    assert info["chunks"][0] == "IHDR" and info["chunks"][-1] == "IEND" and set(info["chunks"][1:-1]) == {"IDAT"}
    w, h = info["width"], info["height"]
    raw = zlib.decompress(info["idat"])
    assert len(raw) == h * (3 * w + 1)
    rows = [raw[r * (3 * w + 1):(r + 1) * (3 * w + 1)] for r in range(h)]
    assert all(row[0] == 0 for row in rows)
    return w, h, b"".join(row[1:] for row in rows)


def last_json_line(text: str) -> Dict[str, Any]:
    lines = [ln for ln in text.splitlines() if ln.startswith("{")]
    assert lines, text
    return json.loads(lines[-1])


# =================================================================================================================
# The take and the output folder: refused before connecting (exit 2, nothing written)
# =================================================================================================================

def test_a_completed_1_0_take_reads_and_check_says_so(tmp_path, capsys):
    take = write_take(tmp_path)
    assert rr.main(["check", "--take", str(take)]) == 0
    v = last_json_line(capsys.readouterr().out)
    assert v["tool"] == "rerender10.py" and v["verdict"] == "readable" and v["take"] == NAME


def _refused_before(tmp_path: Path, capsys: Any, take: Path, words: str, out: Optional[Path] = None, extra: tuple = (),
                    take_ok: bool = False) -> None:
    if out is None:
        out = tmp_path / "frames"
        out.mkdir()
    carla = make_carla()
    rc = rr.main(["render", "--take", str(take), "--out", str(out)] + list(extra), carla=carla)
    err = capsys.readouterr()
    assert rc == 2, (rc, err)
    assert words in err.err, err.err
    v = last_json_line(err.out)
    assert v["verdict"] == "refused" and v["tool"] == "rerender10.py", err.out
    assert [c for c in carla.sim.calls if c[0] == "Client"] == []
    assert list(out.iterdir()) == []
    assert rr.main(["check", "--take", str(take)]) == (0 if take_ok else 2)


@pytest.mark.parametrize("case, words", [pytest.param(c, w, id=c) for c, w in [
    ("no-steps-file", "steps.jsonl"),
    ("no-sums", "take.sha256"),
    ("sum-differs", "take.sha256"),
    ("not-completed", "not a completed take"),
    ("refused", "not a completed take"),
    ("errors", "not a completed take"),
    ("server-0.10.0", "not both 1.0"),
    ("client-0.10.0", "not both 1.0"),
    ("other-blueprint", "vehicle.taxi.ford"),
    ("name-0.10.0", "<yyyymmdd>-carla10-<n>[suffix]"),
    ("name-phase7", "<yyyymmdd>-carla10-<n>[suffix]"),
    ("not-passive", "passive"),
    ("no-steps", "no step"),
    ("frame-skips", "not the previous plus one"),
    ("i-skips", "its i"),
    ("no-transform", "transform"),
    ("transform-short", "transform"),
    ("transform-nan", "transform"),
    ("steer-out", "steer"),
    ("count-differs", "capture.json's steps"),
    ("no-step-s", "fixed_delta_seconds"),
    ("no-max-steer", "max_steer_angle"),
    ("settings-not-object", "fixed_delta_seconds"),
    ("step-s-zero", "fixed_delta_seconds above zero"),
    ("max-steer-zero", "max_steer_angle"),
    ("no-map", "names no map"),
    ("map-empty", "names no map"),
    ("transform-long", "not six finite numbers"),
    ("elapsed-nan", "elapsed_s"),
    ("frame-bool", "not the previous plus one"),
]])
def test_each_take_refusal_exits_2_and_writes_nothing(tmp_path, capsys, case, words):
    cap: Dict[str, Any] = {}
    rows = [step_row(i, 4000 + i) for i in range(6)]
    edit = {
        "not-completed": lambda: cap.update(completed=False), "refused": lambda: cap.update(refused="a reason"),
        "errors": lambda: cap.update(errors=["RuntimeError: x"]), "server-0.10.0": lambda: cap.update(server_version="0.10.0"),
        "client-0.10.0": lambda: cap.update(client_version="0.10.0"), "other-blueprint": lambda: cap.update(blueprint="vehicle.lincoln.mkz"),
        "name-0.10.0": lambda: cap.update(name="20261120-carla010-3"), "name-phase7": lambda: cap.update(name="20261120-carla-3"),
        "not-passive": lambda: cap.update(mode="ticking"), "no-steps": lambda: rows.clear() or cap.update(steps=0),
        "frame-skips": lambda: rows[3].update(frame=rows[3]["frame"] + 1),
        "i-skips": lambda: rows[2].update(i=5),
        "no-transform": lambda: rows[1].pop("transform"), "transform-short": lambda: rows[1].update(transform=[1.0, 2.0, 3.0]),
        "transform-nan": lambda: rows[1].update(transform=[1.0, 2.0, 3.0, 0.0, 0.0, float("nan")]),
        "steer-out": lambda: rows[4].update(steer=1.5), "count-differs": lambda: cap.update(steps=99),
        "no-step-s": lambda: cap.update(world_settings=[]),
        "settings-not-object": lambda: cap.update(world_settings=[{"at": "attach", "settings": [1, 2]}]),
        "no-max-steer": lambda: cap.update(physics_read={"max_steer_angle": [], "steering_curve": []}),
        "step-s-zero": lambda: cap.update(world_settings=[{"at": "attach", "settings": {"synchronous_mode": True,
                                                                                         "fixed_delta_seconds": 0.0}}]),
        "max-steer-zero": lambda: cap.update(physics_read={"max_steer_angle": [0.0, 0.0, 0.0, 0.0], "steering_curve": []}),
        "no-map": lambda: cap.update(map=None), "map-empty": lambda: cap.update(map=""),
        "transform-long": lambda: rows[1].update(transform=[1.0, 2.0, 3.0, 0.0, 0.0, 30.0, 0.0]),
        "elapsed-nan": lambda: rows[2].update(elapsed_s=float("nan")),
        # True is an int to Python: a first frame of True with 2, 3, ... after it would chain if a bool were taken
        "frame-bool": lambda: [r.update(frame=True if k == 0 else k + 1) for k, r in enumerate(rows)],
    }
    if case in edit:
        edit[case]()
    take = write_take(tmp_path, capture=cap, rows=rows, sums=case != "no-sums")
    if case == "no-steps-file":
        (take / "steps.jsonl").unlink()
    if case == "sum-differs":
        (take / "script.jsonl").write_bytes(b"\n")
    _refused_before(tmp_path, capsys, take, words)


def test_a_take_with_an_extra_line_in_its_sums_is_refused(tmp_path, capsys):
    take = write_take(tmp_path)
    with open(take / "take.sha256", "a", encoding="ascii") as fh:
        fh.write("%s  extra.txt\n" % ("0" * 64))
    _refused_before(tmp_path, capsys, take, "take.sha256")


@pytest.mark.parametrize("case, words", [pytest.param(c, w, id=c) for c, w in [
    ("missing", "the output folder"), ("not-empty", "the output folder"), ("in-work-tree", "the output folder"),
    ("a-file", "the output folder"),
]])
def test_each_output_refusal_exits_2_and_connects_to_nothing(tmp_path, capsys, case, words):
    take = write_take(tmp_path)
    out = tmp_path / "out" / "frames"
    if case == "missing":
        carla = make_carla()
        rc = rr.main(["render", "--take", str(take), "--out", str(out)], carla=carla)
        assert rc == 2 and words in capsys.readouterr().err and not carla.sim.calls and not out.exists()
        return
    if case == "a-file":
        out.parent.mkdir(parents=True)
        out.write_text("x")
        carla = make_carla()
        assert rr.main(["render", "--take", str(take), "--out", str(out)], carla=carla) == 2
        assert words in capsys.readouterr().err and not carla.sim.calls
        return
    out.mkdir(parents=True)
    if case == "not-empty":
        (out / "frame-000000.png").write_bytes(b"old")
    if case == "in-work-tree":
        (tmp_path / "out" / ".git").write_text("gitdir: elsewhere\n")
    carla = make_carla()
    rc = rr.main(["render", "--take", str(take), "--out", str(out)], carla=carla)
    assert rc == 2 and words in capsys.readouterr().err and not carla.sim.calls
    assert sorted(p.name for p in out.iterdir()) == (["frame-000000.png"] if case == "not-empty" else [])


def test_another_host_than_the_loopback_is_refused(tmp_path, capsys):
    take = write_take(tmp_path)
    _refused_before(tmp_path, capsys, take, "127.0.0.1", extra=("--host", "203.0.113.5"), take_ok=True)


def test_every_must_be_a_positive_integer(tmp_path):
    take = write_take(tmp_path)
    out = tmp_path / "frames"
    out.mkdir()
    with pytest.raises(SystemExit):
        rr.main(["render", "--take", str(take), "--out", str(out), "--every", "0"], carla=make_carla())


@pytest.mark.parametrize("extra", [("--every", "0"), ("--every", "two"), ("--frobnicate",), ("--every",)],
                         ids=["every-0", "every-not-an-integer", "unknown-option", "every-without-a-value"])
def test_a_usage_error_exits_2_with_a_refused_verdict_as_its_one_stdout_line(tmp_path, capsys, extra):
    """argparse's usage error and --every's own: the usage on stderr, exit 2, and a refused verdict (no take named) as the
    one line on stdout, so the last stdout line is the verdict here too. Nothing is written and nothing connects."""
    take = write_take(tmp_path)
    out = tmp_path / "frames"
    out.mkdir()
    carla = make_carla()
    with pytest.raises(SystemExit) as ex:
        rr.main(["render", "--take", str(take), "--out", str(out), *extra], carla=carla)
    cap = capsys.readouterr()
    assert ex.value.code == 2 and "usage:" in cap.err, (ex.value.code, cap.err)
    lines = cap.out.splitlines()
    assert len(lines) == 1, lines
    v = json.loads(lines[0])
    assert list(v) == list(rr.VERDICT_KEYS) and v["verdict"] == "refused" and v["take"] is None and v["why"].startswith("usage: "), v
    assert list(out.iterdir()) == [] and not carla.sim.calls
    assert "a usage error's too, with argparse's usage on stderr" in " ".join((rr.__doc__ or "").split())
    assert v["why"] == "usage: " + cap.err.strip().rpartition("error: ")[2] != "usage: ", (v, cap.err)
    assert "2 when it was refused before connecting (a usage error included)" in " ".join(README.read_text(encoding="utf-8").split())


@pytest.mark.parametrize("argv", [["-h"], ["render", "-h"], ["check", "-h"]], ids=["top", "render", "check"])
def test_h_prints_argparses_help_and_exits_0_with_no_verdict_as_the_docstring_and_readme_say(capsys, argv):
    """The one exit whose last stdout line is not the verdict: -h, at the top or a command's, prints argparse's
    help and exits 0. The docstring and the README say so beside the verdict's rule."""
    carla = make_carla()
    with pytest.raises(SystemExit) as ex:
        rr.main(argv, carla=carla)
    cap = capsys.readouterr()
    assert ex.value.code == 0 and cap.out.startswith("usage:") and '"verdict"' not in cap.out, (ex.value.code, cap.out)
    assert not carla.sim.calls
    assert "-h prints argparse's help and exits 0, with no verdict." in " ".join((rr.__doc__ or "").split())
    assert rr.EVERY == 2 and "By default every second step of each view (`--every`)" in " ".join(README.read_text(encoding="utf-8").split())
    assert "`-h` prints argparse's help and exits 0, with no verdict." in " ".join(README.read_text(encoding="utf-8").split())


def test_a_carla_module_that_cannot_be_imported_is_refused(tmp_path, capsys, monkeypatch):
    take = write_take(tmp_path)
    out = tmp_path / "frames"
    out.mkdir()

    def no_carla(name: str, *a: Any, **k: Any) -> Any:
        raise ImportError("No module named %r" % name)
    monkeypatch.setattr(rr.importlib, "import_module", no_carla)
    assert rr.main(["render", "--take", str(take), "--out", str(out)]) == 2
    cap = capsys.readouterr()
    assert "carla 1.0 client is not importable" in cap.err and list(out.iterdir()) == []
    v = last_json_line(cap.out)
    assert v["verdict"] == "refused" and "not importable" in v["why"]


# =================================================================================================================
# The render on the stand-in
# =================================================================================================================

def test_the_render_places_the_take_and_writes_labelled_frames(tmp_path, capsys, monkeypatch):
    take = write_take(tmp_path, n=7)
    rows = [json.loads(ln) for ln in (take / "steps.jsonl").read_text(encoding="ascii").splitlines()]
    rc, carla, out = run_render(tmp_path, take=take, monkeypatch=monkeypatch)
    sim = carla.sim
    assert rc == 0, capsys.readouterr()
    # the vehicle at each tick stood at that step's transform, in the take's order; physics off before the first tick
    assert sim.placed == [r["transform"] for r in rows]
    names = [c[0] for c in sim.calls]
    assert ("set_simulate_physics", follow.BLUEPRINT, False) in sim.calls
    assert names.index("set_simulate_physics") < names.index("tick")
    # the front wheels turned from the recorded steer, before each tick
    want = [(k, wheel, r["steer"] * 70.0) for k, r in enumerate(rows) for wheel in ("FL", "FR")]
    assert sim.steer_set == want
    # two cameras on the vehicle, chase and front, at the camera size
    cams = [c for c in sim.calls if c[0] == "spawn_actor" and c[1] == "sensor.camera.rgb"]
    assert cams == [("spawn_actor", "sensor.camera.rgb", follow.BLUEPRINT)] * 2
    assert sorted(c[1] for c in sim.calls if c[0] == "listen") == ["chase", "front"]
    # the vehicle under the re-render's own role, not the drive's ego and not registered for Autoware control
    spawn = [c for c in sim.calls if c[0] == "spawn_actor" and c[1] == follow.BLUEPRINT]
    assert len(spawn) == 1
    # frames: every EVERY-th step of each view
    doc = json.loads((out / "frames.json").read_text(encoding="utf-8"))
    steps = [f["step"] for f in doc["frames"] if f["view"] == "chase"]
    assert steps == list(range(0, 7, rr.EVERY)) and rr.EVERY == 2
    assert sorted({f["view"] for f in doc["frames"]}) == ["chase", "front"]
    files = sorted(str(p.relative_to(out)).replace("\\", "/") for p in out.rglob("*") if p.is_file())
    pngs = sorted("%s/frame-%06d.png" % (v, s) for v in ("chase", "front") for s in steps)
    assert files == sorted(pngs + ["frames.json", "frames.sha256"])
    for f in doc["frames"]:
        assert f["take_frame"] == rows[f["step"]]["frame"] and f["elapsed_s"] == rows[f["step"]]["elapsed_s"]
    # each PNG holds its own tick's image (B = frame mod 256), RGB in order, above the label band
    first_tick = 9001
    for f in doc["frames"]:
        w, h, rgb = png_rgb((out / f["file"]).read_bytes())
        assert (w, h) == (W, H)
        assert rgb[:3] == bytes((200, 64, (first_tick + f["step"]) % 256)), f
    v = last_json_line(capsys.readouterr().out)
    assert v["verdict"] == "rendered" and v["take"] == NAME


def test_the_vehicle_spawns_lifted_and_the_first_tick_sees_the_take_s_first_pose(tmp_path, monkeypatch):
    take = write_take(tmp_path, n=3)
    rows = [json.loads(ln) for ln in (take / "steps.jsonl").read_text(encoding="ascii").splitlines()]
    rc, carla, out = run_render(tmp_path, take=take, monkeypatch=monkeypatch)
    sim = carla.sim
    assert rc == 0
    assert rr.SPAWN_LIFT_M == 0.5
    veh = [tr for bp, tr in sim.spawned if bp == follow.BLUEPRINT]
    assert len(veh) == 1
    want = list(rows[0]["transform"])
    want[2] += rr.SPAWN_LIFT_M
    assert veh[0] == pytest.approx(want) and veh[0][2] > rows[0]["transform"][2]
    # physics off, then the recorded pose, before the first tick: no tick sees the lifted spawn
    names = [c[0] for c in sim.calls]
    assert names.index("set_simulate_physics") < names.index("set_transform") < names.index("tick")
    assert sim.placed[0] == rows[0]["transform"]


def test_every_frame_carries_the_label_band(tmp_path, monkeypatch):
    rc, carla, out = run_render(tmp_path, monkeypatch=monkeypatch)
    assert rc == 0
    band = rr.band_height(W)
    glyph_px = sum(row.count("1") for ch in rr.LABEL for row in rr.FONT[ch])
    scale = rr.label_scale(W)
    for p in sorted(out.rglob("*.png")):
        w, h, rgb = png_rgb(p.read_bytes())
        top = rgb[:3 * w * (h - band)]
        assert set(top[0::3]) == {200} and set(top[1::3]) == {64}
        below = rgb[3 * w * (h - band):]
        px = [below[k:k + 3] for k in range(0, len(below), 3)]
        assert set(px) == {rr.BAND_RGB, rr.TEXT_RGB}
        assert px.count(rr.TEXT_RGB) == glyph_px * scale * scale


def test_the_label_says_simulated_and_credits_carla_and_every_glyph_exists():
    assert "SIMULATED" in rr.LABEL and "CARLA" in rr.LABEL and "CC-BY" in rr.LABEL
    for ch in rr.LABEL:
        g = rr.FONT[ch]
        assert len(g) == 7 and all(len(row) == 5 and set(row) <= {"0", "1"} for row in g), ch
    assert rr.label_scale(rr.WIDTH) * 6 * len(rr.LABEL) <= rr.WIDTH
    assert "SIMULATED" in rr.NOTE and "CC-BY" in rr.NOTE


def test_the_module_size_frame_is_the_design_size_and_holds_the_label(tmp_path, capsys):
    take = write_take(tmp_path, n=2)
    out = tmp_path / "frames"
    out.mkdir()
    carla = make_carla()
    assert rr.main(["render", "--take", str(take), "--out", str(out)], carla=carla) == 0
    assert (rr.WIDTH, rr.HEIGHT) == (1280, 720)
    w, h, rgb = png_rgb((out / "chase" / "frame-000000.png").read_bytes())
    assert (w, h) == (1280, 720)
    assert rgb[3 * w * (h - 1):3 * w * (h - 1) + 3] == rr.BAND_RGB
    cams = [a for a in carla.sim.calls if a[0] == "listen"]
    assert len(cams) == 2


def test_frames_json_and_the_sums(tmp_path, monkeypatch):
    take = write_take(tmp_path)
    rc, carla, out = run_render(tmp_path, take=take, monkeypatch=monkeypatch)
    assert rc == 0
    doc = json.loads((out / "frames.json").read_text(encoding="utf-8"))
    assert doc["format"] == 1 and doc["tool"] == "rerender10.py" and doc["take"] == NAME
    assert doc["take_sha256"] == hashlib.sha256((take / "take.sha256").read_bytes()).hexdigest()
    assert doc["completed"] is True and doc["refused"] is None and doc["errors"] == []
    assert doc["label"] == rr.LABEL and doc["note"] == rr.NOTE and doc["map"] == "Carla/Maps/Town10HD_Opt"
    assert doc["views"] == rr.VIEWS and doc["width"] == W and doc["height"] == H and doc["every"] == rr.EVERY
    assert doc["server_version"] == "1.0" and doc["client_version"] == "1.0" and doc["wheel_steer"] is True
    assert doc["rerender_sha256"] == hashlib.sha256(RERENDER.read_bytes()).hexdigest()
    sums = (out / "frames.sha256").read_text(encoding="ascii").splitlines()
    listed = [ln.split("  ", 1)[1] for ln in sums]
    assert listed == sorted(listed) and "frames.json" in listed and "frames.sha256" not in listed
    for ln in sums:
        digest, rel = ln.split("  ", 1)
        assert hashlib.sha256((out / rel).read_bytes()).hexdigest() == digest, rel
    files = sorted(str(p.relative_to(out)).replace("\\", "/") for p in out.rglob("*") if p.is_file() and p.name != "frames.sha256")
    assert listed == files


def test_the_output_holds_no_wall_clock_value_and_no_count(tmp_path, capsys, monkeypatch):
    rc, carla, out = run_render(tmp_path, monkeypatch=monkeypatch)
    assert rc == 0
    doc = json.loads((out / "frames.json").read_text(encoding="utf-8"))
    flat = json.dumps(doc)
    for key in ("wall", "_ns", "fps", "rate", "duration", "count", "utc", "time"):
        assert key not in flat, key
    v = last_json_line(capsys.readouterr().out)
    assert set(v) == {"tool", "verdict", "take", "why"}


def test_the_world_is_set_synchronous_at_the_take_s_step_with_rendering_on_and_put_back(tmp_path, monkeypatch):
    rc, carla, out = run_render(tmp_path, monkeypatch=monkeypatch)
    sim = carla.sim
    assert rc == 0
    applied = [c[1] for c in sim.calls if c[0] == "apply_settings"]
    assert applied[0]["synchronous_mode"] is True and applied[0]["fixed_delta_seconds"] == 0.05
    assert applied[0]["no_rendering_mode"] is False
    assert applied[-1]["synchronous_mode"] is False and applied[-1]["fixed_delta_seconds"] is None
    assert vars(sim.settings) == {"synchronous_mode": False, "fixed_delta_seconds": None, "no_rendering_mode": False,
                                  "substepping": True, "max_substep_delta_time": 0.01, "max_substeps": 10}
    ticks = [c[1] for c in sim.calls if c[0] == "tick"]
    assert ticks[-1] == rr.CLEANUP_TIMEOUT_S, ticks[-3:]        # the put-back's tick is bounded like the rest of the cleanup
    assert ticks[:-1] and all(sec == rr.CLIENT_TIMEOUT_S for sec in ticks[:-1]), ticks   # the loop's ticks have the client's


def test_the_end_stops_and_destroys_what_it_spawned(tmp_path, monkeypatch):
    rc, carla, out = run_render(tmp_path, monkeypatch=monkeypatch)
    sim = carla.sim
    assert rc == 0
    assert [a.type_id for a in sim.actors] == ["spectator", "traffic.traffic_light"]
    names = [c[0] for c in sim.calls]
    assert names.count("stop") == 2 and names.count("destroy") == 3
    last_destroy = len(names) - 1 - names[::-1].index("destroy")
    assert last_destroy < len(names) - 1 - names[::-1].index("apply_settings")


def test_the_wheels_are_left_when_the_client_cannot_turn_them(tmp_path, monkeypatch):
    rc, carla, out = run_render(tmp_path, monkeypatch=monkeypatch, wheel_steer=False)
    assert rc == 0 and carla.sim.steer_set == []
    assert json.loads((out / "frames.json").read_text(encoding="utf-8"))["wheel_steer"] is False


def test_the_wheel_override_is_turned_on_once_before_the_first_steer(tmp_path, monkeypatch):
    rc, carla, out = run_render(tmp_path, monkeypatch=monkeypatch)
    names = [c[0] for c in carla.sim.calls]
    assert rc == 0 and carla.sim.steer_set
    assert [c for c in carla.sim.calls if c[0] == "set_wheel_animation_override"] == [("set_wheel_animation_override", True)]
    assert names.index("set_wheel_animation_override") < names.index("set_wheel_steer_direction")
    assert names.index("set_wheel_animation_override") < names.index("tick")


def test_a_client_without_the_override_still_turns_the_wheels(tmp_path, monkeypatch):
    rc, carla, out = run_render(tmp_path, monkeypatch=monkeypatch, wheel_override=False)
    assert rc == 0 and carla.sim.steer_set
    assert "set_wheel_animation_override" not in [c[0] for c in carla.sim.calls]


def test_another_map_is_loaded_and_refused_when_it_stays_another(tmp_path, monkeypatch, capsys):
    rc, carla, out = run_render(tmp_path, monkeypatch=monkeypatch, map_name="Carla/Maps/Town01")
    assert rc == 0 and ("load_world", "Town10HD_Opt") in carla.sim.calls
    capsys.readouterr()
    rc, carla, out = run_render(tmp_path / "b", monkeypatch=monkeypatch, map_name="Carla/Maps/Town01", loads="Carla/Maps/Town02")
    assert rc == 1
    _refused_after(carla, out, "map", capsys)


def test_a_drive_left_on_another_map_is_refused_before_any_load_world(tmp_path, monkeypatch, capsys):
    rc, carla, out = run_render(tmp_path, monkeypatch=monkeypatch, map_name="Carla/Maps/Town01",
                                preexisting=("vehicle.taxi.ford", "sensor.other.collision"))
    assert rc == 1
    assert not [c for c in carla.sim.calls if c[0] == "load_world"]
    _refused_after(carla, out, "fresh", capsys)
    assert sorted(a.type_id for a in carla.sim.actors if a.type_id != "spectator") == [
        "sensor.other.collision", "traffic.traffic_light", "vehicle.taxi.ford"]


def test_a_sensor_that_appears_with_the_loaded_map_is_refused(tmp_path, monkeypatch, capsys):
    rc, carla, out = run_render(tmp_path, monkeypatch=monkeypatch, map_name="Carla/Maps/Town01",
                                appears_on_load=("sensor.camera.rgb",))
    assert rc == 1 and ("load_world", "Town10HD_Opt") in carla.sim.calls
    _refused_after(carla, out, "fresh", capsys)


def _refused_after(carla: Any, out: Path, words: str, capsys: Any) -> None:
    doc = json.loads((out / "frames.json").read_text(encoding="utf-8"))
    assert doc["completed"] is False and words in (doc["refused"] or ""), doc
    assert doc["frames"] == [] and not list(out.rglob("*.png"))
    assert not [c for c in carla.sim.calls if c[0] == "spawn_actor"]
    v = last_json_line(capsys.readouterr().out)
    assert v["verdict"] == "refused" and words in v["why"]


def test_a_server_that_is_not_1_0_is_refused_after_connecting(tmp_path, monkeypatch, capsys):
    rc, carla, out = run_render(tmp_path, monkeypatch=monkeypatch, server_version="0.10.0")
    assert rc == 1
    _refused_after(carla, out, "not both 1.0", capsys)
    assert not [c for c in carla.sim.calls if c[0] == "apply_settings"]


@pytest.mark.parametrize("kind", ["vehicle.lincoln.mkz", "sensor.camera.rgb", "sensor.other.collision"])
def test_a_world_that_already_holds_a_vehicle_or_a_sensor_is_refused(tmp_path, monkeypatch, capsys, kind):
    rc, carla, out = run_render(tmp_path, monkeypatch=monkeypatch, preexisting=(kind,))
    assert rc == 1
    _refused_after(carla, out, "fresh", capsys)


def test_settings_that_do_not_read_back_are_refused_and_put_back(tmp_path, monkeypatch, capsys):
    rc, carla, out = run_render(tmp_path, monkeypatch=monkeypatch, no_rendering_sticks=True)
    assert rc == 1
    _refused_after(carla, out, "no_rendering_mode", capsys)
    applied = [c[1] for c in carla.sim.calls if c[0] == "apply_settings"]
    assert applied[-1]["synchronous_mode"] is False


def test_a_camera_image_missing_for_a_tick_fails_the_render_and_still_cleans_up(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(rr, "IMAGE_TIMEOUT_S", 0.05)
    rc, carla, out = run_render(tmp_path, monkeypatch=monkeypatch, skip_image_at=4)
    assert rc == 1
    doc = json.loads((out / "frames.json").read_text(encoding="utf-8"))
    assert doc["completed"] is False and doc["errors"] and "frame" in doc["errors"][0]
    assert [a.type_id for a in carla.sim.actors] == ["spectator", "traffic.traffic_light"]
    assert last_json_line(capsys.readouterr().out)["verdict"] == "failed"
    assert (out / "frames.sha256").is_file()


def test_the_vehicle_is_spawned_as_rerender_and_not_for_autoware_control(tmp_path, monkeypatch):
    rc, carla, out = run_render(tmp_path, monkeypatch=monkeypatch)
    assert rc == 0
    veh = [attrs for bp, attrs in carla.sim.bp_attrs if bp == follow.BLUEPRINT]
    assert len(veh) == 1
    assert veh[0]["role_name"] == "rerender" and veh[0]["role_name"] != follow.ROLE_NAME
    assert veh[0]["ros2_autoware_control"] == "false"


def test_a_camera_image_of_a_later_frame_than_the_tick_fails_the_render(tmp_path, monkeypatch, capsys):
    rc, carla, out = run_render(tmp_path, monkeypatch=monkeypatch, later_image_at=3)
    assert rc == 1
    doc = json.loads((out / "frames.json").read_text(encoding="utf-8"))
    assert doc["completed"] is False and "skipped" in doc["errors"][0]
    assert all(f["step"] < 2 for f in doc["frames"])
    assert last_json_line(capsys.readouterr().out)["verdict"] == "failed"


def test_a_synchronous_mode_that_does_not_read_back_is_refused_and_put_back(tmp_path, monkeypatch, capsys):
    rc, carla, out = run_render(tmp_path, monkeypatch=monkeypatch, sync_sticks=False)
    assert rc == 1
    _refused_after(carla, out, "synchronous_mode", capsys)


def test_an_error_in_the_cleanup_fails_the_render_though_every_frame_was_written(tmp_path, monkeypatch, capsys):
    rc, carla, out = run_render(tmp_path, monkeypatch=monkeypatch, fail_on="destroy")
    assert rc == 1
    doc = json.loads((out / "frames.json").read_text(encoding="utf-8"))
    assert doc["completed"] is False and doc["frames"] and any("destroy" in e for e in doc["errors"])
    assert last_json_line(capsys.readouterr().out)["verdict"] == "failed"


def test_a_plain_error_in_the_cleanup_does_not_skip_the_calls_left(tmp_path, monkeypatch, capsys):
    rc, carla, out = run_render(tmp_path, monkeypatch=monkeypatch, fail_on="stop")      # RuntimeError with no time-out words
    sim = carla.sim
    assert rc == 1
    names = [c[0] for c in sim.calls]
    first_stop = names.index("stop")
    assert names.count("destroy") == 3, names                    # the cameras and the vehicle are still destroyed
    assert "apply_settings" in names[first_stop + 1:]            # and the settings are put back after the error
    assert sim.settings.synchronous_mode is False
    doc = json.loads((out / "frames.json").read_text(encoding="utf-8"))
    assert doc["completed"] is False and any("refused stop" in e for e in doc["errors"]), doc["errors"]
    assert not any("skipped" in e for e in doc["errors"]), doc["errors"]
    assert last_json_line(capsys.readouterr().out)["verdict"] == "failed"


def test_an_image_of_another_size_fails_the_render(tmp_path, monkeypatch):
    monkeypatch.setattr(rr, "WIDTH", W)
    monkeypatch.setattr(rr, "HEIGHT", H)
    carla = make_carla(size=(W + 2, H))
    take = write_take(tmp_path)
    out = tmp_path / "frames"
    out.mkdir()
    assert rr.main(["render", "--take", str(take), "--out", str(out)], carla=carla) == 1
    assert "size" in json.loads((out / "frames.json").read_text(encoding="utf-8"))["errors"][0]
    assert not list(out.rglob("*.png"))


@pytest.mark.parametrize("which, code", [("KeyboardInterrupt", 130), ("Terminated", 143)])
def test_a_ctrl_c_or_a_sigterm_ends_with_its_code_and_cleans_up(tmp_path, monkeypatch, which, code):
    exc = KeyboardInterrupt if which == "KeyboardInterrupt" else rr.follow10.Terminated
    before = signal.getsignal(signal.SIGTERM)
    rc, carla, out = run_render(tmp_path, monkeypatch=monkeypatch, interrupt_at=3, interrupt=exc)
    assert rc == code
    assert [a.type_id for a in carla.sim.actors] == ["spectator", "traffic.traffic_light"]
    doc = json.loads((out / "frames.json").read_text(encoding="utf-8"))
    assert doc["completed"] is False and doc["errors"]
    assert signal.getsignal(signal.SIGTERM) is before


@pytest.mark.parametrize("which, code", [("KeyboardInterrupt", 130), ("Terminated", 143)])
def test_an_interrupt_inside_the_cleanup_still_writes_the_record_and_the_verdict(tmp_path, monkeypatch, capsys, which, code):
    exc = KeyboardInterrupt if which == "KeyboardInterrupt" else rr.follow10.Terminated
    try:
        rc, carla, out = run_render(tmp_path, monkeypatch=monkeypatch, interrupt_on="stop", interrupt=exc)
    except KeyboardInterrupt as e:          # Terminated among them
        pytest.fail("the interrupt escaped the cleanup: %r" % e)
    assert rc == code
    doc = json.loads((out / "frames.json").read_text(encoding="utf-8"))
    assert doc["completed"] is False and any(which in e and "cleanup" in e for e in doc["errors"]), doc["errors"]
    assert (out / "frames.sha256").is_file()
    v = last_json_line(capsys.readouterr().out)
    assert v["verdict"] == "interrupted" and which in v["why"]
    # the owner asked to stop: no further server call after the interrupt (the run removes the server after)
    names = [c[0] for c in carla.sim.calls]
    first_stop = names.index("stop")
    assert not [n for n in names[first_stop + 1:] if n in SERVER_CALLS], names[first_stop:]


def test_a_dead_server_s_cleanup_makes_a_bounded_number_of_calls(tmp_path, monkeypatch, capsys):
    rc, carla, out = run_render(tmp_path, monkeypatch=monkeypatch, dead_at=3)
    assert rc == 1
    calls = carla.sim.calls
    died = [k for k, c in enumerate(calls) if c[0] == "tick"][2]          # the tick the server died in
    after = calls[died + 1:]
    assert ("set_timeout", rr.CLEANUP_TIMEOUT_S) in after and rr.CLEANUP_TIMEOUT_S < rr.CLIENT_TIMEOUT_S
    assert len([c for c in after if c[0] in SERVER_CALLS]) == 1, after
    doc = json.loads((out / "frames.json").read_text(encoding="utf-8"))
    assert doc["completed"] is False and any("skipped" in e for e in doc["errors"]), doc["errors"]
    assert (out / "frames.sha256").is_file()
    assert last_json_line(capsys.readouterr().out)["verdict"] == "failed"


def test_the_sigterm_handler_is_follow10_s_while_it_renders(tmp_path, monkeypatch):
    seen: List[Any] = []
    orig = FakeSim.tick

    def tick(self: FakeSim) -> int:
        seen.append(signal.getsignal(signal.SIGTERM))
        return orig(self)
    monkeypatch.setattr(FakeSim, "tick", tick)
    rc, carla, out = run_render(tmp_path, monkeypatch=monkeypatch)
    assert rc == 0 and seen and all(h is rr.follow10._on_sigterm for h in seen)


def test_a_second_interrupt_in_the_cleanup_keeps_the_first_ones_code(tmp_path, monkeypatch, capsys):
    """A Ctrl-C in the render (130), then a SIGTERM during the cleanup: the exit code and the verdict stay the first's."""
    rc, carla, out = run_render(tmp_path, monkeypatch=monkeypatch, interrupt_at=3, interrupt=KeyboardInterrupt,
                                interrupt_on="stop", interrupt_on_exc=rr.follow10.Terminated)
    assert rc == 130
    doc = json.loads((out / "frames.json").read_text(encoding="utf-8"))
    assert any("Terminated" in e and "cleanup" in e for e in doc["errors"]), doc["errors"]
    v = last_json_line(capsys.readouterr().out)
    assert v["verdict"] == "interrupted" and "KeyboardInterrupt" in v["why"] and "cleanup" not in v["why"], v


def test_the_render_sets_the_take_s_own_fixed_step_and_turns_rendering_on(tmp_path, monkeypatch):
    """A take at 0.1 s is rendered at 0.1 s, not at a step of the module's; a server found with rendering off has it turned on."""
    take = write_take(tmp_path, capture={"world_settings": [{"at": "attach", "settings": {"synchronous_mode": True,
                                                                                            "fixed_delta_seconds": 0.1}}]})
    rc, carla, out = run_render(tmp_path, take=take, monkeypatch=monkeypatch, start_no_rendering=True)
    assert rc == 0
    applied = [c[1] for c in carla.sim.calls if c[0] == "apply_settings"]
    assert applied[0]["fixed_delta_seconds"] == 0.1 and applied[0]["no_rendering_mode"] is False
    assert json.loads((out / "frames.json").read_text(encoding="utf-8"))["step_s"] == 0.1
    assert applied[-1]["no_rendering_mode"] is True, "put back as it was read at the start"


def test_a_fixed_step_that_reads_back_off_by_more_than_the_tolerance_is_refused(tmp_path, monkeypatch, capsys):
    rc, carla, out = run_render(tmp_path, monkeypatch=monkeypatch, fd_reads=0.06)
    assert rc == 1
    _refused_after(carla, out, "fixed_delta_seconds 0.06, not the take's 0.05", capsys)


def test_a_fixed_step_that_reads_back_within_the_tolerance_renders(tmp_path, monkeypatch):
    rc, carla, out = run_render(tmp_path, monkeypatch=monkeypatch, fd_reads=0.05 + rr.FLOAT_TOL / 2)
    assert rc == 0


def test_the_cameras_mount_at_the_design_views(tmp_path, monkeypatch):
    """The two mounts as VIEWS sets them, behind and above the car looking down, and at the windscreen looking ahead."""
    assert rr.VIEWS == {"chase": {"x": -7.0, "y": 0.0, "z": 3.0, "pitch": -12.0},
                        "front": {"x": 0.6, "y": 0.0, "z": 1.55, "pitch": -2.0}}
    rc, carla, out = run_render(tmp_path, monkeypatch=monkeypatch)
    assert rc == 0
    cams = [tr for bp, tr in carla.sim.spawned if bp == rr.CAMERA]
    assert cams == [[m["x"], m["y"], m["z"], 0.0, m["pitch"], 0.0] for m in rr.VIEWS.values()]


def test_the_label_band_is_eleven_rows_at_the_label_s_scale():
    """The band holds the glyphs' seven rows and two rows of margin above and below, each at the scale: 33 rows at WIDTH."""
    assert [rr.label_scale(w) for w in (320, 800, 1280)] == [1, 2, 3]
    assert [rr.band_height(w) for w in (320, 800, 1280)] == [11, 22, 33]


def test_the_cleanup_stops_and_destroys_the_cameras_in_reverse_then_the_vehicle_then_ticks_and_puts_the_settings_back(
        tmp_path, monkeypatch):
    seen: List[tuple] = []
    for call in ("stop", "destroy"):
        orig = getattr(FakeActor, call)

        def wrapped(self: FakeActor, _orig: Any = orig, _call: str = call) -> Any:
            seen.append((_call, self.attributes.get("role_name") or self.type_id))
            return _orig(self)
        monkeypatch.setattr(FakeActor, call, wrapped)
    rc, carla, out = run_render(tmp_path, monkeypatch=monkeypatch)
    assert rc == 0
    assert seen == [("stop", "front"), ("destroy", "front"), ("stop", "chase"), ("destroy", "chase"),
                    ("destroy", rr.ROLE_NAME)], seen
    names = [c[0] for c in carla.sim.calls]
    tail = names[len(names) - 1 - names[::-1].index("destroy") + 1:]
    assert tail == ["tick", "apply_settings"], tail


@pytest.mark.parametrize("mode", [0o555, 0o500])
def test_an_output_folder_this_user_cannot_write_is_refused_before_connecting(tmp_path, capsys, mode):
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        pytest.skip("root writes any folder")
    if sys.platform == "win32":
        pytest.skip("folder modes do not bind on Windows")
    take = write_take(tmp_path)
    out = tmp_path / "frames"
    out.mkdir()
    out.chmod(mode)
    try:
        carla = make_carla()
        assert rr.main(["render", "--take", str(take), "--out", str(out)], carla=carla) == 2
        assert "is not writable by this user" in capsys.readouterr().err and not carla.sim.calls
    finally:
        out.chmod(0o755)


def test_the_sigterm_handler_found_is_put_back_after_a_render(tmp_path, monkeypatch):
    def own(signum: int, frame: Any) -> None:
        pass
    before = signal.signal(signal.SIGTERM, own)
    try:
        rc, carla, out = run_render(tmp_path, monkeypatch=monkeypatch)
        assert rc == 0 and signal.getsignal(signal.SIGTERM) is own
    finally:
        signal.signal(signal.SIGTERM, before)


def test_a_refusal_after_connecting_names_the_take_and_one_before_names_none(tmp_path, monkeypatch, capsys):
    rc, carla, out = run_render(tmp_path, monkeypatch=monkeypatch, server_version="0.10.0")
    assert rc == 1 and last_json_line(capsys.readouterr().out)["take"] == NAME
    (tmp_path / "x").mkdir()
    rc, carla, out = run_render(tmp_path / "x", monkeypatch=monkeypatch, extra=("--host", "203.0.113.5"))
    assert rc == 2 and last_json_line(capsys.readouterr().out)["take"] is None


@pytest.mark.parametrize("case", ["capture-not-json", "steps-not-json"])
def test_a_take_file_that_is_not_json_is_refused_with_2(tmp_path, capsys, case):
    take = write_take(tmp_path)
    (take / ("capture.json" if case == "capture-not-json" else "steps.jsonl")).write_text("{not json\n", encoding="ascii")
    resum(take)
    out = tmp_path / "frames"
    out.mkdir()
    carla = make_carla()
    assert rr.main(["render", "--take", str(take), "--out", str(out)], carla=carla) == 2
    v = last_json_line(capsys.readouterr().out)
    assert v["verdict"] == "refused" and not carla.sim.calls and list(out.iterdir()) == []


def test_take_sums_in_another_order_or_with_a_short_digest_are_refused(tmp_path, capsys):
    take = write_take(tmp_path)
    lines = (take / "take.sha256").read_text(encoding="ascii").splitlines()
    (take / "take.sha256").write_text("\n".join(reversed(lines)) + "\n", encoding="ascii")
    _refused_before(tmp_path, capsys, take, "not follow10.py's")
    take = write_take(tmp_path / "short")
    lines = (take / "take.sha256").read_text(encoding="ascii").splitlines()
    (take / "take.sha256").write_text("\n".join([lines[0][1:]] + lines[1:]) + "\n", encoding="ascii")
    _refused_before(tmp_path / "short", capsys, take, "not in sha256sum form")


# =================================================================================================================
# The pure parts
# =================================================================================================================

def test_bgra_becomes_rgb_and_the_png_is_rgb_8_bit():
    raw = bytes((1, 2, 3, 255, 4, 5, 6, 255)) * 2
    assert bytes(rr.bgra_to_rgb(raw, 2, 2)) == bytes((3, 2, 1, 6, 5, 4)) * 2
    with pytest.raises(ValueError):
        rr.bgra_to_rgb(raw[:-1], 2, 2)
    data = rr.png_rgb(bytes(range(12)), 2, 2)
    assert png_rgb(data) == (2, 2, bytes(range(12)))
    assert data[:8] == b"\x89PNG\r\n\x1a\n" and struct.unpack(">II", data[16:24]) == (2, 2)


def test_the_transform_is_the_take_s_in_carla_s_order():
    carla = make_carla()
    t = rr.to_transform(carla, [1.0, 2.0, 3.0, 4.0, 5.0, 6.0])
    assert (t.location.x, t.location.y, t.location.z) == (1.0, 2.0, 3.0)
    assert (t.rotation.roll, t.rotation.pitch, t.rotation.yaw) == (4.0, 5.0, 6.0)


# =================================================================================================================
# FORBIDDEN, the source and the README
# =================================================================================================================

def _called(path: Path) -> set:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return {n.func.attr for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}


def test_forbidden_is_never_called():
    assert set(rr.FORBIDDEN) >= {"apply_control", "apply_physics_control", "set_autopilot", "get_trafficmanager",
                                 "set_target_velocity", "set_target_angular_velocity", "enable_for_ros"}
    assert not (_called(RERENDER) & set(rr.FORBIDDEN))


def test_the_tool_imports_only_the_standard_library_and_the_tree():
    tree = ast.parse(RERENDER.read_text(encoding="utf-8"))
    mods = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            mods |= {a.name.split(".")[0] for a in n.names}
        elif isinstance(n, ast.ImportFrom) and n.module:
            mods.add(n.module.split(".")[0])
    assert "carla" not in mods, "carla is imported inside main, through importlib"
    assert mods <= {"__future__", "argparse", "hashlib", "importlib", "json", "math", "os", "queue", "signal", "struct", "sys",
                    "zlib", "pathlib", "typing", "follow10", "frameset"}, mods
    assert rr.HOST == "127.0.0.1" and rr.VERSION == "1.0" == follow.VERSION


def _section(text: str, heading: str) -> str:
    start = text.index("\n## %s\n" % heading) + 1
    nxt = text.find("\n## ", start + 3)
    return text[start:nxt + 1 if nxt >= 0 else len(text)]


def test_the_readme_names_the_re_render_in_its_table_and_a_section_of_its_own():
    text = README.read_text(encoding="utf-8")
    table_end = text.index("\n## ")
    assert re.search(r"^\| `rerender10\.py` \| [^|]+ \|$", text[:table_end], re.M)
    heads = re.findall(r"^## (.+)$", text, re.M)
    assert heads[0] == "The re-render" and heads[1] == "The vehicle side", heads
    sec = " ".join(_section(text, "The re-render").split())
    for words in ("rerender10.py render --take DIR --out DIR", "rerender10.py check --take DIR", "the client image",
                  "Linux boot", "SIMULATED", "CC-BY", "physics off", "chase", "front", "127.0.0.1", "never compared",
                  "0.10.0", "frames.json", "frames.sha256", "does not show", "fresh", "never during a drive",
                  "follow10.py", "/sdv-take", "/sdv-frames", "set_wheel_steer_direction", "143"):
        assert words in sec, words


def test_the_readme_s_re_render_holds_no_figure_the_results_guard_would_question():
    guard = _load("carla10rr_results_guard", REPO / "scripts" / "ci" / "results_guard.py")
    sec = _section(README.read_text(encoding="utf-8"), "The re-render")
    assert [m.group(0) for m in guard.FIGURE.finditer(sec)] == []


@pytest.mark.parametrize("path", [RERENDER, README, Path(__file__)], ids=["rerender10.py", "README.md", "this file"])
def test_the_files_are_ascii_with_lf_line_ends(path):
    assert path.is_file(), path
    data = path.read_bytes()
    assert b"\r" not in data and all(c < 128 for c in data), path


def test_the_usage_lines_match_the_parser():
    doc = rr.__doc__ or ""
    assert "rerender10.py render --take DIR --out DIR [--host H] [--every N]" in doc
    assert "rerender10.py check --take DIR" in doc
