"""The take side of CARLA 1.0's native Autoware path (sdv/carla10: follow10.py, npc10.py, sensors10.py and README.md's
section on them): SDV Phase 9's CARLA 1.0 switch (the switch's specification, its 5.3, 2.3 and the take-side
requirements; the project's design notes).

What is tested, and how. No CARLA, Docker, ROS or network is used: each tool runs in this process against
tests/fixtures/carla10take/fake_carla10_take.py, a stand-in for the `carla` 1.0 client module whose fake clock drives a fake
project client that ticks the world, in the shapes the switch's probes read from CARLA 1.0's client. The follower is given a
contract of this file's (the generated contract's names and values, held to the generation where one exists) and, but in
the tests of the /proc read itself, a stand-in for its listener read.

- follow10.py: the 1.0 constants (version, role `ego`, the taxi, the flat curve read whole, equal to carla010_iso.py's
  flattening); follow010.py's keys, files and refusals for 1.0; the ego's transform and vectors in every step, each from
  its tick's own snapshot; throttle, brake and gear zero on every frame or the take refused; the end: after an ego-gone end
  the end read holds as the tie or in the project client's teardown form (the fake models client10.py's order), an idle or
  max-frames end needs the tie; FORBIDDEN, held against the fake's record and the source; the listener read from /proc (a
  stand-in /proc tree, and once this process's own); the refusals before connecting (the name, the host, Linux, the take
  root, the take directory, the contract); the take name pattern against 0.10.0's and Phase 7's, both ways.
- npc10.py: npc010.py's place, hold, gap and destroy for 1.0 (role `npc`, the ego by role `ego`, `vehicle.lincoln.mkz`, never
  the ego's blueprint, its `ros2_autoware_control` set false and read back so), its refusals, its ends, its FORBIDDEN.
- sensors10.py: D21's rule (the two native sensors on the base_link actor whose parent is the one ego, nothing else), its
  judge on documents, its read on the fake world, its refusals, its FORBIDDEN.
- A SIGTERM, docker stop's signal, sent to a child process running follow10.py's take or npc10.py's place on the fake
  (tests/fixtures/carla10take/signal_run.py): each ends as a Ctrl-C ends it, with its record, exit 143 (130 for a Ctrl-C).
- README.md's section on them: its place, its table, what it does not show, no figure the results guard would question.

What this does NOT show: that any of the three reaches a 1.0 server, that the real client's shapes are the fake's beyond
what the probes read, that client10.py's real teardown reaches the follower in the order the fake models, that a
container's /proc under --network host lists the follower's sockets as this process's /proc does, that a container's PID 1
gets docker stop's SIGTERM as the child process here gets its own, that the zero control holds for a passive client while
Autoware drives (the probes read it with no Autoware running, and their ticking clients recorded it while Autoware drove),
or any timing.
"""
import ast
import hashlib
import importlib.util
import json
import os
import re
import signal
import socket
import subprocess
import sys
import types
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
CARLA10 = REPO / "sdv" / "carla10"
CARLA_DIR = REPO / "sdv" / "carla"
SIM_DIR = REPO / "sdv" / "sim"
FIX = HERE / "fixtures" / "carla10take"
README = CARLA10 / "README.md"
FOLLOW = CARLA10 / "follow10.py"
NPC = CARLA10 / "npc10.py"
SENSORS = CARLA10 / "sensors10.py"
SIGNAL_RUN = FIX / "signal_run.py"
NAME = "20261119-carla10-1"
TEARDOWN = {"synchronous_mode": False, "fixed_delta_seconds": None}     # client10.py's end settings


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


fake = _load("fake_carla10_take", FIX / "fake_carla10_take.py")
follow = _load("carla10take_follow10", FOLLOW)
npc = _load("carla10take_npc10", NPC)
sensors = _load("carla10take_sensors10", SENSORS)
iso010 = _load("carla10take_carla010_iso", SIM_DIR / "carla010_iso.py")
signal_run = _load("carla10take_signal_run", SIGNAL_RUN)

# The generated contract's names the follower reads, at the generation's values (sdv-out/gen/vss_contract.py; held to it
# below where a generation exists): the step, the pacing interval, the repeat cap and the two messages.
CONTRACT = types.SimpleNamespace(
    CARLA_STEP_MS=50, FEEDER_PACING_INTERVAL_MS=50, FEEDER_REPEAT_CAP_MS=70, RULE26_DBC_MESSAGE="SliceDynamics",
    SLOT_DBC_MESSAGES=("SliceDynamics", "SliceDynamics", "SliceDynamics", "SliceDynamics", "SliceGear"),
    DBC_PERIOD_MS={"SliceDynamics": 20, "SliceGear": 50})


def _sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _called(path: Path) -> set:
    """Every method name the file's code calls (obj.name(...))."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return {n.func.attr for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}


def _assigned_regex(path: Path, name: str) -> "re.Pattern[str]":
    """The pattern a module assigns to `name` as re.compile(<a string>), read from its source (nothing of it is run)."""
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in node.targets):
            call = node.value
            assert isinstance(call, ast.Call) and isinstance(call.args[0], ast.Constant), ast.dump(call)
            pattern = call.args[0].value
            assert isinstance(pattern, str), pattern
            return re.compile(pattern)
    raise AssertionError("%s assigns no %s" % (path, name))


def no_listener() -> List[Dict[str, Any]]:
    return []


# =================================================================================================================
# follow10.py: the passive take on 1.0 (passive capture and distinct names)
# =================================================================================================================

def run_follow(tmp_path: Path, name: str = NAME, host: Optional[str] = None, listeners: Any = no_listener, contract: Any = None,
               root: Optional[Path] = None, extra: tuple = (), clock: Any = None, linux: bool = True, **faults: Any):
    """Run `follow10.py take` in this process against a fresh fake simulator. Returns (exit code, fake module, take dir)."""
    carla = fake.make(clock, **faults)
    if root is None:
        root = tmp_path / "takes"
        root.mkdir(parents=True, exist_ok=True)
    argv = ["take", "--name", name] + (["--host", host] if host else []) + list(extra)
    rc = follow.main(argv, carla=carla, take_root=root, linux=linux, listeners=listeners, clock_ns=carla.clock,
                     sleep=carla.clock.sleep, contract=contract if contract is not None else CONTRACT)
    return rc, carla, root / name


def read_steps(take: Path) -> List[Dict[str, Any]]:
    return [json.loads(ln) for ln in (take / "steps.jsonl").read_text(encoding="ascii").splitlines()]


def read_capture(take: Path) -> Dict[str, Any]:
    return json.loads((take / "capture.json").read_text(encoding="utf-8"))


def test_the_1_0_constants_are_the_switchs_reads_and_the_flat_curve_is_carla010_isos_flattening():
    """Version 1.0 for client and server, the ego by role `ego` (the project client's, not the bridge's `ego_vehicle`), the
    taxi, the level a passive 1.0 client read, WSL's loopback, the take root the run binds in the container; the
    flat curve read whole is carla010_iso.py's flattening; the timeouts and the re-read follow010.py's."""
    assert (follow.VERSION, follow.ROLE_NAME, follow.BLUEPRINT, follow.MAP) == ("1.0", "ego", "vehicle.taxi.ford",
                                                                                "Carla/Maps/Town10HD_Opt")
    assert (follow.HOST, follow.PORT, follow.TAKE_ROOT) == ("127.0.0.1", 2000, Path("/sdv-takes"))
    assert follow.FLAT_CURVE == iso010.FLAT_CURVE == ((0.0, 1.0), (120.0, 1.0))
    old = _load("carla10take_follow010", CARLA_DIR / "follow010.py")
    for k in ("CLIENT_TIMEOUT_S", "IDLE_TIMEOUT_S", "POLL_S", "REREAD_FRAMES", "FORMAT", "MODE", "SEG", "ENDS", "TAKE_FILES"):
        assert getattr(follow, k) == getattr(old, k), k
    assert follow.ROLE_NAME != old.ROLE_NAME and follow.VERSION != old.VERSION


def test_the_takes_keys_are_follow010s_with_the_transform_and_without_the_firewall_line():
    """steps.jsonl: follow010.py's keys and the ego's transform (a re-render places the ego at it).
    capture.json: follow010.py's keys but fwcheck, since no Windows firewall check runs on WSL."""
    old = _load("carla10take_follow010", CARLA_DIR / "follow010.py")
    assert follow.STEP_KEYS == old.STEP_KEYS + ("transform",)
    assert follow.CAPTURE_KEYS == tuple(k for k in old.CAPTURE_KEYS if k != "fwcheck")


def test_the_generated_contract_holds_the_names_and_values_this_files_contract_gives_the_follower():
    vf = _load("carla10take_vssframe", REPO / "sdv" / "frame" / "vssframe.py")
    try:
        gen = vf.load_contract()
    except vf.ContractError as e:
        pytest.skip("no generated contract here: %s" % e)
    for k, v in vars(CONTRACT).items():
        got = getattr(gen, k)
        assert (tuple(got) if isinstance(v, tuple) else got) == v, k


def test_a_passive_take_writes_its_four_files_with_exactly_the_specified_keys(tmp_path):
    rc, carla, take = run_follow(tmp_path)
    cap = read_capture(take)
    assert rc == 0, (cap["refused"], cap["errors"])
    assert sorted(p.name for p in take.iterdir()) == ["capture.json", "script.jsonl", "steps.jsonl", "take.sha256"]
    assert (take / "script.jsonl").read_bytes() == b""
    steps = read_steps(take)
    assert len(steps) == carla.sim.ticks_planned and all(tuple(s) == follow.STEP_KEYS for s in steps)
    assert tuple(cap) == follow.CAPTURE_KEYS
    assert (cap["format"], cap["mode"], cap["name"]) == (1, "passive", NAME)
    assert (cap["client_version"], cap["server_version"]) == ("1.0", "1.0")
    assert (cap["map"], cap["blueprint"], cap["role_name"]) == ("Carla/Maps/Town10HD_Opt", "vehicle.taxi.ford", "ego")
    assert cap["tm"] is None and cap["camera"] is None and cap["refused"] is None and cap["errors"] == []
    assert cap["completed"] is True and cap["end"] == "idle" and cap["ego_id"] == carla.sim.ego.id
    assert cap["listeners"] == {"start": [], "end": []}
    assert cap["follow_sha256"] == _sha(FOLLOW)
    sums = "".join("%s  %s\n" % (_sha(take / n), n) for n in ("steps.jsonl", "script.jsonl", "capture.json"))
    assert (take / "take.sha256").read_text(encoding="ascii") == sums


def test_each_step_holds_the_egos_transform_its_raw_readings_and_a_zero_throttle_brake_and_gear(tmp_path):
    """One line per frame the project client ticked; the transform as x, y, z, roll, pitch, yaw in CARLA's frame, that tick's;
    steer the applied steer; throttle, brake and gear zero, reverse false (the native interface's acceleration control)."""
    rc, carla, take = run_follow(tmp_path)
    steps = read_steps(take)
    assert rc == 0 and len(steps) == len(carla.sim.truth)
    first = fake.FAKE_START_FRAME + 1
    assert [s["frame"] for s in steps] == list(range(first, first + len(steps)))
    assert [s["i"] for s in steps] == list(range(len(steps)))
    assert all(s["seg"] == "passive" for s in steps)
    for s, truth in zip(steps, carla.sim.truth):
        assert s["transform"] == pytest.approx(truth)
        assert (s["throttle"], s["brake"], s["gear"], s["reverse"]) == (0.0, 0.0, 0, False)
    for k in (5, 40, 100, 150):
        assert steps[k]["steer"] == pytest.approx(fake.default_script(k).get("steer", 0.0))
    moved = [s["transform"][0] for s in steps]
    assert max(moved) > min(moved)                                          # the ego moved: every step has its own pose


def test_the_follower_never_makes_a_forbidden_call_and_its_list_keeps_follow010s():
    old = _load("carla10take_follow010", CARLA_DIR / "follow010.py")
    assert follow.FORBIDDEN[:len(old.FORBIDDEN)] == old.FORBIDDEN
    assert {"set_transform", "set_target_angular_velocity", "set_publish_tf", "try_spawn_actor", "destroy",
            "enable_for_ros"} <= set(follow.FORBIDDEN)


def test_a_take_makes_no_forbidden_call_and_sets_its_client_timeout_first(tmp_path):
    rc, carla, take = run_follow(tmp_path)
    assert rc == 0
    calls = carla.sim.calls
    bad = set(calls) & (set(fake.FORBIDDEN) | set(follow.FORBIDDEN))
    assert not bad, sorted(bad)
    assert not [c for c in calls if c.startswith(("spawn_actor", "set_attribute", "apply_control"))]
    assert calls[0] == "connect:127.0.0.1:2000" and calls[1] == "set_timeout"
    assert carla.sim.client_timeout == follow.CLIENT_TIMEOUT_S
    assert calls.count("get_physics_control") == 1 and calls.count("on_tick") == 1 and calls.count("remove_on_tick") == 1
    assert calls.count("wait_for_tick") == 1 and calls.index("wait_for_tick") < calls.index("get_actors") < calls.index("on_tick")
    assert carla.sim.callbacks == {}


@pytest.mark.parametrize("name", sorted(set(fake.FORBIDDEN) | set(follow.FORBIDDEN) if follow else fake.FORBIDDEN))
def test_the_followers_source_calls_no_forbidden_method(name):
    assert name not in _called(FOLLOW)


ATTACH_REFUSALS = {
    "two-egos": ({"actors": (("vehicle.taxi.ford", {"role_name": "ego"}, None), ("vehicle.taxi.ford", {"role_name": "ego"}, None))},
                 "exactly one"),
    "the-bridges-role": ({"actors": (("vehicle.taxi.ford", {"role_name": "ego_vehicle"}, None),)}, "exactly one"),
    "no-actors": ({"actors": ()}, "exactly one"),
    "another-blueprint": ({"actors": (("vehicle.lincoln.mkz", {"role_name": "ego"}, None),)}, "vehicle.taxi.ford"),
    "asynchronous": ({"settings": {"synchronous_mode": False}}, "synchronous"),
    "another-step": ({"settings": {"fixed_delta_seconds": 0.1}}, "fixed_delta_seconds"),
    "near-step": ({"settings": {"fixed_delta_seconds": 0.0500001}}, "fixed_delta_seconds"),
    "no-step": ({"settings": {"fixed_delta_seconds": None}}, "fixed_delta_seconds"),
    "server-0-10-0": ({"server_version": "0.10.0"}, "1.0"),
    "client-0-10-0": ({"client_version": "0.10.0"}, "1.0"),
    "the-0-10-0-prefix": ({"curve_read": fake.FAKE_PREFIX + fake.FAKE_FLAT}, "flat curve"),
    "shipped-curve": ({"curve_read": fake.FAKE_SHIPPED}, "flat curve"),
    "a-point-more": ({"curve_read": ((0.0, 1.0), (60.0, 1.0), (120.0, 1.0))}, "flat curve"),
    "empty-curve": ({"curve_read": ()}, "flat curve"),
    "client-0-9-16": ({"client_version": "0.9.16"}, "1.0"),
    "server-0-9-16": ({"server_version": "0.9.16"}, "1.0"),
    "curve-reversed": ({"curve_read": ((120.0, 1.0), (0.0, 1.0))}, "flat curve"),
    "curve-half-steer": ({"curve_read": ((0.0, 0.5), (120.0, 0.5))}, "flat curve"),
    "a-taxi-of-role-hero": ({"actors": (("vehicle.taxi.ford", {"role_name": "hero"}, None),)}, "exactly one"),
}


@pytest.mark.parametrize("what", sorted(ATTACH_REFUSALS))
def test_a_take_refused_at_attach_records_why_and_follows_nothing(tmp_path, what):
    """follow010.py's refusals at attach, for 1.0: not exactly one actor of role `ego` (the bridge's `ego_vehicle` is not
    it), that actor not the taxi, the world not synchronous or not at CARLA_STEP_MS / 1000, client or server not 1.0, the
    curve read whole not the flat curve (a read with 0.10.0's class-default prefix is not 1.0's)."""
    faults, said = ATTACH_REFUSALS[what]
    rc, carla, take = run_follow(tmp_path, **faults)
    cap = read_capture(take)
    assert rc == 1 and cap["completed"] is False and cap["refused"] and said in cap["refused"], cap["refused"]
    assert read_steps(take) == [] and "on_tick" not in carla.sim.calls and cap["steps"] == 0
    assert not set(carla.sim.calls) & set(fake.FORBIDDEN)


def test_curve_problems_takes_the_curve_whole_with_no_prefix_dropped():
    assert follow.curve_problems([[0.0, 1.0], [120.0, 1.0]]) == ([], [[0.0, 1.0], [120.0, 1.0]])
    problems, pts = follow.curve_problems([[0.0, 1.0], [10.0, 0.5], [0.0, 1.0], [120.0, 1.0]])
    assert problems and pts == [[0.0, 1.0], [10.0, 0.5], [0.0, 1.0], [120.0, 1.0]]
    problems, pts = follow.curve_problems([["x", 1.0]])
    assert problems and pts is None


def test_the_physics_read_holds_each_wheels_max_steer_angle_and_the_curve_read_whole(tmp_path):
    rc, carla, take = run_follow(tmp_path)
    assert read_capture(take)["physics_read"] == {"max_steer_angle": list(fake.FAKE_MAX_STEER),
                                                  "steering_curve": [list(p) for p in fake.FAKE_FLAT]}


@pytest.mark.parametrize("field,value", [("throttle", 0.25), ("brake", 1.0), ("gear", 1), ("gear", -1)])
def test_a_frame_whose_throttle_brake_or_gear_is_not_zero_refuses_the_take_at_that_frame(tmp_path, field, value):
    """Under the native interface's acceleration control get_control() reads zero in each (the take's zero-control
    rule): a frame where one is not is a control another client applied, and the take is refused there,
    the frames before it kept."""
    rc, carla, take = run_follow(tmp_path, control_at={50: {field: value}})
    cap = read_capture(take)
    assert rc == 1 and cap["refused"] and field in cap["refused"] and str(fake.FAKE_START_FRAME + 51) in cap["refused"], cap["refused"]
    steps = read_steps(take)
    assert len(steps) == 50 and all((s["throttle"], s["brake"], s["gear"]) == (0.0, 0.0, 0) for s in steps)


def test_reverse_is_recorded_on_its_frame_and_never_judged(tmp_path):
    rc, carla, take = run_follow(tmp_path, control_at={50: {"reverse": True}})
    steps = read_steps(take)
    assert rc == 0 and [s["i"] for s in steps if s["reverse"]] == [50], read_capture(take)["refused"]


def test_control_problem_names_each_field_that_is_not_zero_and_passes_a_zero_control():
    assert follow.control_problem(9, 0.0, 0.0, 0) is None
    said = follow.control_problem(9, 0.5, 0.25, 2)
    assert said and "9" in said and all(w in said for w in ("throttle", "brake", "gear"))
    only_gear = follow.control_problem(9, 0.0, 0.0, 1)
    assert only_gear and "reads gear 1:" in only_gear and "throttle 0" not in only_gear and "brake 0" not in only_gear
    assert follow.ZERO_CONTROL == ("throttle", "brake", "gear")


def test_step_problem_refuses_a_frame_whose_elapsed_time_advances_two_steps_though_its_delta_is_one():
    step_ns = CONTRACT.CARLA_STEP_MS * 1_000_000
    step_s = CONTRACT.CARLA_STEP_MS / 1000
    assert follow.step_problem(7, step_s, 1.0 + step_s, 1.0, step_ns) is None
    said = follow.step_problem(7, step_s, 1.0 + 2 * step_s, 1.0, step_ns)
    assert said and "advances the simulation" in said, said


def test_the_attach_reads_versions_map_and_settings_then_waits_for_one_tick_then_reads_the_actors(tmp_path):
    rc, carla, take = run_follow(tmp_path)
    calls = carla.sim.calls
    assert rc == 0 and carla.sim.wait_timeouts == [follow.CLIENT_TIMEOUT_S]
    order = ["get_client_version", "get_server_version", "get_world", "get_map", "get_settings", "wait_for_tick", "get_actors",
             "get_physics_control", "on_tick"]
    at = [calls.index(c) for c in order]
    assert at == sorted(at), list(zip(order, at))


def test_a_client_with_no_snapshot_yet_attaches_after_its_one_wait(tmp_path):
    rc, carla, take = run_follow(tmp_path, snapshot_pending=True)
    cap = read_capture(take)
    assert rc == 0 and cap["completed"] is True and cap["ego_id"] == carla.sim.ego.id, (cap["refused"], cap["errors"])
    first = fake.FAKE_START_FRAME + 2                      # the wait's own tick is no step
    assert [s["frame"] for s in read_steps(take)] == list(range(first, first + carla.sim.ticks_planned - 1))


def test_no_tick_within_client_timeout_s_at_attach_is_a_refusal(tmp_path):
    rc, carla, take = run_follow(tmp_path, snapshot_pending=True, ticks=0)
    cap = read_capture(take)
    assert rc == 1 and cap["refused"] and "not ticking" in cap["refused"] and "get_actors" not in carla.sim.calls


def test_a_world_that_leaves_the_tie_before_a_re_read_refuses_the_take_there(tmp_path):
    rc, carla, take = run_follow(tmp_path, settings_at={150: {"synchronous_mode": False}})
    cap = read_capture(take)
    assert rc == 1 and "after frame %d" % (fake.FAKE_START_FRAME + follow.REREAD_FRAMES) in cap["refused"], cap["refused"]
    assert [w["at"] for w in cap["world_settings"]] == ["attach", "reread"]


def test_a_world_made_asynchronous_after_the_last_re_read_refuses_the_take_at_its_end_read(tmp_path):
    rc, carla, take = run_follow(tmp_path, settings_at={230: {"synchronous_mode": False}})
    cap = read_capture(take)
    assert rc == 1 and "at the end" in cap["refused"] and [w["at"] for w in cap["world_settings"]] == ["attach", "reread", "end"]


def test_the_world_settings_are_read_at_attach_every_reread_frames_and_at_the_end(tmp_path):
    rc, carla, take = run_follow(tmp_path)
    ws = read_capture(take)["world_settings"]
    assert [(w["at"], w["after_frame"]) for w in ws] == [("attach", None), ("reread", fake.FAKE_START_FRAME + 200),
                                                         ("end", fake.FAKE_START_FRAME + 240)]
    assert ws[0]["settings"]["max_substeps"] == 10 and ws[0]["settings"]["substepping"] is True


def test_a_frame_that_is_not_the_previous_plus_one_refuses_the_take(tmp_path):
    rc, carla, take = run_follow(tmp_path, frame_jump_at=30)
    cap = read_capture(take)
    assert rc == 1 and "not the previous plus one" in cap["refused"] and len(read_steps(take)) == 30


def test_a_frame_that_is_not_one_step_of_simulation_refuses_the_take_at_that_frame(tmp_path):
    rc, carla, take = run_follow(tmp_path, settings_at={20: {"fixed_delta_seconds": 0.1}})
    cap = read_capture(take)
    assert rc == 1 and "not one step" in cap["refused"] and len(read_steps(take)) == 20


@pytest.mark.parametrize("when", ["start", "end"])
def test_a_listening_socket_of_the_followers_at_the_start_or_the_end_refuses_the_take(tmp_path, when):
    reads: List[str] = []

    def heard():
        reads.append("x")
        return [{"address": "0.0.0.0", "port": 8000}] if len(reads) == (1 if when == "start" else 2) else []
    rc, carla, take = run_follow(tmp_path, listeners=heard)
    cap = read_capture(take)
    assert rc == 1 and cap["refused"] and "listens at the %s" % when in cap["refused"], cap["refused"]
    assert cap["listeners"][when] == ["0.0.0.0:8000"] and len(reads) == 2
    assert ("on_tick" in carla.sim.calls) == (when == "end")


def test_an_end_listener_on_a_take_already_refused_keeps_the_first_refusal(tmp_path):
    reads: List[str] = []

    def heard():
        reads.append("x")
        return [{"address": "0.0.0.0", "port": 8000}] if len(reads) == 2 else []
    rc, carla, take = run_follow(tmp_path, listeners=heard, control_at={50: {"throttle": 0.25}})
    cap = read_capture(take)
    assert rc == 1 and "throttle" in cap["refused"] and "listens at the end" not in cap["refused"], cap["refused"]
    assert cap["listeners"]["end"] == ["0.0.0.0:8000"]


def test_a_listener_read_that_fails_refuses_the_take_and_is_never_none(tmp_path):
    def broken():
        raise OSError("fake: /proc/self/net/tcp6 cannot be read")
    rc, carla, take = run_follow(tmp_path, listeners=broken)
    cap = read_capture(take)
    assert rc == 1 and "could not be read" in cap["refused"] and cap["listeners"]["start"].startswith("could not be read")


def _proc(tmp_path: Path, fds: Dict[str, str], tcp: Optional[str], tcp6: Optional[str]) -> Path:
    """A stand-in /proc: self/fd's links and self/net's two tables, as given (None: the table is absent)."""
    root = tmp_path / "proc"
    (root / "self" / "fd").mkdir(parents=True)
    (root / "self" / "net").mkdir(parents=True)
    for fd, target in fds.items():
        os.symlink(target, str(root / "self" / "fd" / fd))
    for name, text in (("tcp", tcp), ("tcp6", tcp6)):
        if text is not None:
            (root / "self" / "net" / name).write_text(text, encoding="ascii")
    return root


TCP_HEAD = "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"
TCP_ROWS = (TCP_HEAD
            + "   0: 0100007F:1F40 00000000:0000 0A 00000000:00000000 00:00000000 00000000  1000        0 111 1 0 100 0 0 10 0\n"
            + "   1: 00000000:07D0 00000000:0000 0A 00000000:00000000 00:00000000 00000000  1000        0 222 1 0 100 0 0 10 0\n"
            + "   2: 0100007F:9C40 0100007F:07D0 01 00000000:00000000 00:00000000 00000000  1000        0 333 1 0 20 4 30 10 -1\n")
TCP6_ROWS = (TCP_HEAD
             + "   0: 00000000000000000000000001000000:1F41 00000000000000000000000000000000:0000 0A 00000000:00000000 "
               "00:00000000 00000000  1000        0 444 1 0 100 0 0 10 0\n")


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="symlinks to socket names need a Linux file system")
def test_own_listeners_keeps_this_processs_listening_sockets_from_proc_and_no_other(tmp_path):
    """Its sockets are the inodes of /proc/self/fd's socket links; a listener is a row of /proc/self/net/tcp or tcp6 in
    state 0A with one of them: here 127.0.0.1:8000 and [::1]:8001 are this process's, 0.0.0.0:2000 another's, and the
    connected socket 333 is no listener."""
    proc = _proc(tmp_path, {"0": "/dev/null", "3": "socket:[111]", "4": "socket:[333]", "5": "socket:[444]", "6": "pipe:[555]"},
                 TCP_ROWS, TCP6_ROWS)
    assert follow.own_listeners(proc) == [{"address": "127.0.0.1", "port": 8000}, {"address": "::1", "port": 8001}]
    proc2 = _proc(tmp_path / "b", {"0": "/dev/null"}, TCP_ROWS, TCP6_ROWS)
    assert follow.own_listeners(proc2) == []


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="symlinks to socket names need a Linux file system")
@pytest.mark.parametrize("damage", ["no-tcp", "no-tcp6", "no-fd", "short-row", "bad-inode", "empty-tcp", "no-header"])
def test_a_proc_read_that_fails_raises_and_never_reads_as_none(tmp_path, damage):
    fds = {"3": "socket:[111]"}
    tcp, tcp6 = TCP_ROWS, TCP6_ROWS
    if damage == "no-tcp":
        tcp = None
    elif damage == "no-tcp6":
        tcp6 = None
    elif damage == "short-row":
        tcp = TCP_HEAD + "   0: 0100007F:1F40 00000000:0000 0A\n"
    elif damage == "bad-inode":
        tcp = TCP_HEAD + "   0: 0100007F:1F40 00000000:0000 0A 00000000:00000000 00:00000000 00000000  1000        0 x1 1 0\n"
    elif damage == "empty-tcp":
        tcp = ""
    elif damage == "no-header":
        tcp = TCP_ROWS.split("\n", 1)[1]
    proc = _proc(tmp_path, fds, tcp, tcp6)
    if damage == "no-fd":
        os.unlink(str(proc / "self" / "fd" / "3"))
        os.rmdir(str(proc / "self" / "fd"))
    with pytest.raises((OSError, ValueError)):
        follow.own_listeners(proc)


@pytest.mark.skipif(not sys.platform.startswith("linux") or not Path("/proc/self/net/tcp").is_file(),
                    reason="this process's own /proc is read")
def test_own_listeners_from_the_real_proc_finds_a_socket_this_process_listens_on_and_loses_it_once_closed():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", 0))
        s.listen(1)
        port = s.getsockname()[1]
        assert {"address": "127.0.0.1", "port": port} in follow.own_listeners()
    finally:
        s.close()
    assert all(x["port"] != port for x in follow.own_listeners())


def test_a_take_given_no_listener_reader_reads_its_listeners_with_own_listeners(tmp_path, monkeypatch):
    seen: List[str] = []

    def stub():
        seen.append("read")
        return [{"address": "127.0.0.1", "port": 8000}]
    monkeypatch.setattr(follow, "own_listeners", stub)
    carla = fake.make()
    (tmp_path / "takes").mkdir()
    rc = follow.main(["take", "--name", NAME], carla=carla, take_root=tmp_path / "takes", linux=True, clock_ns=carla.clock,
                     sleep=carla.clock.sleep, contract=CONTRACT)
    cap = read_capture(tmp_path / "takes" / NAME)
    assert rc == 1 and seen == ["read", "read"] and cap["listeners"]["start"] == ["127.0.0.1:8000"], cap["listeners"]


def test_the_follower_reads_its_listeners_from_proc_never_from_powershell():
    src = FOLLOW.read_text(encoding="utf-8")
    assert "powershell" not in src.lower() and "Get-NetTCPConnection" not in src
    assert follow.PROC == Path("/proc") and follow.LISTEN_STATE == "0A" and follow.TCP_TABLES == ("tcp", "tcp6")


def test_the_take_ends_when_the_ego_is_gone_and_keeps_every_frame_it_was_in(tmp_path):
    """One side of the race at the project client's end: the follower's end read lands before the settings are put back
    (this fixture's ego_gone_at leaves them), so it holds as the tie."""
    rc, carla, take = run_follow(tmp_path, ego_gone_at=100)
    cap = read_capture(take)
    assert rc == 0 and cap["end"] == "ego-gone" and len(read_steps(take)) == 100
    assert [(w["at"], w["held"]) for w in cap["world_settings"]] == [("attach", "tie"), ("end", "tie")]


def test_an_ego_gone_before_the_first_frame_is_an_error_not_a_completed_take(tmp_path):
    rc, carla, take = run_follow(tmp_path, ego_gone_at=0)
    cap = read_capture(take)
    assert rc == 1 and cap["completed"] is False and cap["steps"] == 0 and read_steps(take) == []
    assert cap["errors"] == ["RuntimeError: the ego was gone before the first frame"]


def test_the_project_clients_teardown_ends_a_completed_take_whose_end_read_holds_in_the_teardown_form(tmp_path):
    """The race's other side, as client10.py's teardown orders the project client's end: the ego and
    what rides on it destroyed, one tick, then synchronous_mode False and fixed_delta_seconds None before the follower's end
    read, and the server running free after (here five free ticks land before the follower's next look). The take completes,
    ends ego-gone with every frame the ego was in, keeps no free-running frame, and records the end read as held in the
    teardown form."""
    ms = fake.MS
    rc, carla, take = run_follow(tmp_path, teardown_at=100, tick_wall_ns=lambda k: 45 * ms if k == 100 else ms if k > 100 else 50 * ms)
    cap = read_capture(take)
    assert rc == 0 and cap["completed"] is True and cap["refused"] is None and cap["errors"] == [], (cap["refused"], cap["errors"])
    assert cap["end"] == "ego-gone" and len(read_steps(take)) == 100 and carla.sim.ticks == 106
    assert [(w["at"], w["held"]) for w in cap["world_settings"]] == [("attach", "tie"), ("end", "teardown")]
    assert {k: cap["world_settings"][-1]["settings"][k] for k in TEARDOWN} == TEARDOWN


def test_a_re_read_that_meets_the_teardown_holds_when_no_frame_follows_and_the_take_ends_ego_gone(tmp_path):
    """The project client's end follows a tick at once, so the teardown can land between the REREAD_FRAMES-th frame and its
    re-read (here the teardown's tick comes at the instant of that frame's): the re-read holds in the teardown form, since
    no frame follows it and the take ends ego-gone."""
    g = follow.REREAD_FRAMES
    rc, carla, take = run_follow(tmp_path, teardown_at=g, tick_wall_ns=lambda k: 0 if k == g else fake.TICK_WALL_NS)
    cap = read_capture(take)
    assert rc == 0 and cap["completed"] is True, (cap["refused"], cap["errors"])
    assert cap["end"] == "ego-gone" and len(read_steps(take)) == g
    assert [(w["at"], w["held"]) for w in cap["world_settings"]] == [("attach", "tie"), ("reread", "teardown"), ("end", "teardown")]


def test_a_frame_after_a_read_in_the_teardown_form_refuses_the_take(tmp_path):
    """A world put in the teardown form while the ego still drives (another client's settings, not the project client's
    end): the re-read holds in that form only until the next frame the ego is in, which refuses the take."""
    k = follow.REREAD_FRAMES - 1
    rc, carla, take = run_follow(tmp_path, settings_after={k: dict(TEARDOWN)})
    cap = read_capture(take)
    assert rc == 1 and cap["refused"] and "teardown form" in cap["refused"], cap["refused"]
    assert str(fake.FAKE_START_FRAME + follow.REREAD_FRAMES + 1) in cap["refused"] and len(read_steps(take)) == follow.REREAD_FRAMES
    assert [(w["at"], w["held"]) for w in cap["world_settings"]] == [("attach", "tie"), ("reread", "teardown")]


def test_a_re_read_in_the_teardown_form_refuses_a_take_that_ends_idle_though_its_end_read_is_the_tie(tmp_path):
    """The world in the teardown form at a re-read, no frame after it, then back at the tie by the end read of an idle end:
    the teardown form held only on the promise of an ego-gone end, so the take is refused at its end."""
    g = follow.REREAD_FRAMES
    last: Dict[str, int] = {}
    carla = fake.make(ticks=g, settings_after={g - 1: dict(TEARDOWN)},
                      on_frame=lambda sim, k: last.update(ns=sim.clock.now) if k == g - 1 else None)

    def sleep(s: float) -> None:
        carla.clock.sleep(s)
        if "ns" in last and carla.clock.now - last["ns"] > 1_000_000_000:
            carla.sim.settings.synchronous_mode, carla.sim.settings.fixed_delta_seconds = True, 0.05
    (tmp_path / "takes").mkdir()
    rc = follow.main(["take", "--name", NAME], carla=carla, take_root=tmp_path / "takes", linux=True, listeners=no_listener,
                     clock_ns=carla.clock, sleep=sleep, contract=CONTRACT)
    cap = read_capture(tmp_path / "takes" / NAME)
    assert rc == 1 and cap["end"] == "idle" and cap["refused"] and "ego-gone" in cap["refused"], cap["refused"]
    assert "after frame %d" % (fake.FAKE_START_FRAME + g) in cap["refused"]
    assert [(w["at"], w["held"]) for w in cap["world_settings"]] == [("attach", "tie"), ("reread", "teardown"), ("end", "tie")]


@pytest.mark.parametrize("end", ["idle", "max-frames"])
def test_the_teardown_form_at_an_idle_or_a_max_frames_end_refuses_the_take(tmp_path, end):
    """Only an ego-gone end follows the project client's teardown: an idle or max-frames end still needs the tie."""
    last, extra = (36, ("--max-frames", "37")) if end == "max-frames" else (239, ())
    rc, carla, take = run_follow(tmp_path, extra=extra, settings_after={last: dict(TEARDOWN)})
    cap = read_capture(take)
    assert rc == 1 and cap["end"] == end and cap["refused"] and "at the end" in cap["refused"], cap["refused"]
    assert "ego-gone" in cap["refused"] and cap["world_settings"][-1]["held"] is None


@pytest.mark.parametrize("what,settings", [("asynchronous-at-the-step", {"synchronous_mode": False}),
                                           ("synchronous-with-no-step", {"fixed_delta_seconds": None}),
                                           ("another-step", {"fixed_delta_seconds": 0.1})])
def test_an_ego_gone_end_read_that_is_neither_the_tie_nor_the_teardown_form_refuses_the_take(tmp_path, what, settings):
    rc, carla, take = run_follow(tmp_path, ego_gone_at=100, settings_after={100: settings})
    cap = read_capture(take)
    assert rc == 1 and cap["end"] == "ego-gone" and cap["refused"] and "at the end" in cap["refused"], cap["refused"]
    assert len(read_steps(take)) == 100 and cap["world_settings"][-1]["held"] is None


def test_teardown_form_is_exactly_the_project_clients_end_settings():
    base = {"synchronous_mode": False, "fixed_delta_seconds": None, "no_rendering_mode": False, "substepping": True,
            "max_substep_delta_time": 0.01, "max_substeps": 10}
    assert follow.TEARDOWN == TEARDOWN and follow.teardown_form(base)
    for k, v in (("synchronous_mode", True), ("fixed_delta_seconds", 0.05), ("fixed_delta_seconds", 0.0)):
        assert not follow.teardown_form(dict(base, **{k: v})), (k, v)
    assert not follow.teardown_form({"synchronous_mode": False})            # a fixed_delta_seconds not read is not None


def test_each_steps_transform_and_vectors_are_its_own_ticks_even_when_its_callback_runs_late(tmp_path):
    """The callback of one tick runs after the client's state has taken the next (this fixture's late_callback_at): that row
    still holds its own tick's transform, velocity, acceleration and angular velocity, read from its own snapshot."""
    k = 80
    rc, carla, take = run_follow(tmp_path, late_callback_at=k)
    steps, sim = read_steps(take), carla.sim
    assert rc == 0 and len(steps) == len(sim.truth), read_capture(take)["refused"]
    for i in (k, k + 1):
        assert steps[i]["transform"] == pytest.approx(sim.truth[i]), i
        for key, want in zip(("v", "a", "w"), sim.truth_vectors[i]):
            assert steps[i][key] == pytest.approx(want), (i, key)
    assert steps[k]["transform"] != pytest.approx(sim.truth[k + 1])


def test_each_steps_forward_vector_is_its_own_ticks_even_when_its_callback_runs_late(tmp_path):
    k = 80
    rc, carla, take = run_follow(tmp_path, late_callback_at=k)
    steps, sim = read_steps(take), carla.sim
    assert rc == 0, read_capture(take)["refused"]
    for i in (k, k + 1):
        t = sim.truth[i]
        fv = fake.Transform(fake.Location(t[0], t[1], t[2]), fake.Rotation(pitch=t[4], yaw=t[5], roll=t[3])).get_forward_vector()
        assert steps[i]["fwd"] == pytest.approx([fv.x, fv.y, fv.z]), i


def test_the_take_ends_after_max_frames(tmp_path):
    rc, carla, take = run_follow(tmp_path, extra=("--max-frames", "37"))
    cap = read_capture(take)
    assert rc == 0 and cap["end"] == "max-frames" and len(read_steps(take)) == 37 and cap["world_settings"][-1]["at"] == "end"


def test_a_wall_gap_shorter_than_idle_timeout_s_does_not_end_the_take(tmp_path):
    gap = int(follow.IDLE_TIMEOUT_S * 1e9 / 2)
    rc, carla, take = run_follow(tmp_path, tick_wall_ns=lambda k: gap if k == 100 else fake.TICK_WALL_NS)
    cap = read_capture(take)
    assert rc == 0 and cap["end"] == "idle" and len(read_steps(take)) == carla.sim.ticks_planned, (cap["end"], cap["refused"])


def test_max_frames_below_one_is_refused_before_connecting(tmp_path):
    with pytest.raises(SystemExit) as e:
        run_follow(tmp_path, extra=("--max-frames", "0"))
    assert e.value.code == 2


def test_no_tick_at_all_after_attaching_is_an_error_not_a_take(tmp_path):
    rc, carla, take = run_follow(tmp_path, ticks=0)
    cap = read_capture(take)
    assert rc == 1 and cap["completed"] is False and any("no tick arrived" in e for e in cap["errors"]), cap["errors"]


def test_a_ctrl_c_ends_the_take_with_130_and_writes_its_record(tmp_path):
    rc, carla, take = run_follow(tmp_path, interrupt_at=60)
    cap = read_capture(take)
    assert rc == 130 and cap["completed"] is False and (take / "take.sha256").is_file()
    assert carla.sim.callbacks == {}


def test_a_failure_inside_the_tick_callback_is_an_error_and_the_take_is_not_completed(tmp_path):
    rc, carla, take = run_follow(tmp_path, control_at={10: {"steer": "not a number"}})
    cap = read_capture(take)
    assert rc == 1 and cap["completed"] is False and any("tick callback" in e for e in cap["errors"]), cap["errors"]


def test_capture_jsons_summary_is_sendpolicys_over_the_steps(tmp_path):
    sendpolicy = _load("carla10take_sendpolicy", CARLA_DIR / "sendpolicy.py")
    rc, carla, take = run_follow(tmp_path)
    cap, steps = read_capture(take), read_steps(take)
    pol = sendpolicy.Policy.from_contract(CONTRACT)
    assert cap["steps"] == len(steps) and cap["segments"] == [["passive", 0, len(steps) - 1]]
    assert cap["gaps"] == sendpolicy.gaps([s["frame"] for s in steps], [s["t_cur_ns"] for s in steps], pol.cap_ns) == []
    assert cap["skipped_frames"] == [] and cap["rtf"] is not None
    assert steps[0]["t_cur_ns"] == 0 and all(b["t_cur_ns"] > a["t_cur_ns"] for a, b in zip(steps, steps[1:]))


@pytest.mark.parametrize("bad", ["20261119-carla-1", "20261119-carla010-1", "20261119-carla10-", "20261319-carla10-1",
                                 "20261119-carla10-01", "20261119-CARLA10-1", "20261119-carla10-1_", "20261119-carla10-1abcdefghi",
                                 "x"])
def test_a_take_name_that_is_not_date_carla10_n_suffix_is_refused(bad):
    assert follow.name_problem(bad)


@pytest.mark.parametrize("good", ["20261119-carla10-1", "20261119-carla10-12b", "20270101-carla10-0"])
def test_a_1_0_name_is_one_0_10_0s_and_phase_7s_patterns_never_match_and_none_of_theirs_is_a_1_0_name(good):
    """Both ways: follow010.py's (and encode010.py's) pattern and Phase 7's never match a 1.0 take's name, and the
    1.0 pattern never matches a 0.10.0 or a Phase 7 name, so no take is read as another release's."""
    old = _assigned_regex(CARLA_DIR / "follow010.py", "NAME_RE")
    p7 = _assigned_regex(CARLA_DIR / "carla_capture.py", "NAME_RE")
    assert follow.name_problem(good) is None
    assert old.fullmatch(good) is None and p7.fullmatch(good) is None
    for theirs in ("20261023-carla010-1", "20261023-carla010-12b", "20261017-carla-7"):
        assert old.fullmatch(theirs) or p7.fullmatch(theirs), theirs
        assert follow.NAME_RE.fullmatch(theirs) is None and follow.name_problem(theirs), theirs


def test_preflight_refusals_touch_nothing_before_connecting(tmp_path, monkeypatch, capsys):
    """A bad name, a host other than WSL's loopback, a host that is not Linux, a take root that is missing or not writable,
    a take directory that exists or lies inside a work tree, no generated contract: exit 2, nothing written, no call."""
    cases = [(dict(name="20261119-carla010-1"), "carla10"), (dict(host="192.0.2.10"), "loopback"), (dict(host="localhost"), "loopback"),
             (dict(linux=False), "Linux")]
    for k, (kw, said) in enumerate(cases):
        rc, carla, take = run_follow(tmp_path / str(k), **kw)
        assert rc == 2 and carla.sim.calls == [] and not take.exists(), kw
        assert said in capsys.readouterr().err, kw
    rc, carla, take = run_follow(tmp_path, root=tmp_path / "missing")
    assert rc == 2 and carla.sim.calls == [] and not (tmp_path / "missing").exists()
    assert "is not a directory" in capsys.readouterr().err
    (tmp_path / "e" / "takes" / NAME).mkdir(parents=True)
    rc, carla, _t = run_follow(tmp_path / "e")
    assert rc == 2 and carla.sim.calls == []
    tree = tmp_path / "tree"
    (tree / ".git").mkdir(parents=True)
    (tree / "takes").mkdir()
    rc, carla, _t = run_follow(tmp_path, root=tree / "takes")
    assert rc == 2 and carla.sim.calls == []

    def nope(gen_dir=None):
        raise follow.vssframe.ContractError("no generated contract at /nowhere")
    monkeypatch.setattr(follow, "load_contract", nope)
    carla = fake.make()
    (tmp_path / "nc").mkdir()
    rc = follow.main(["take", "--name", NAME], carla=carla, take_root=tmp_path / "nc", linux=True, listeners=no_listener,
                     clock_ns=carla.clock, sleep=carla.clock.sleep)
    assert rc == 2 and carla.sim.calls == [] and list((tmp_path / "nc").iterdir()) == []


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0, reason="root writes into any directory")
def test_a_take_root_that_is_not_writable_is_refused_before_connecting(tmp_path, capsys):
    root = tmp_path / "ro"
    root.mkdir()
    root.chmod(0o555)
    try:
        rc, carla, take = run_follow(tmp_path, root=root)
        assert rc == 2 and carla.sim.calls == [] and not take.exists()
        assert "not writable" in capsys.readouterr().err
    finally:
        root.chmod(0o755)


def test_a_carla_module_that_cannot_be_imported_is_refused_before_connecting(tmp_path, monkeypatch, capsys):
    (tmp_path / "takes").mkdir()

    def no_carla(name, *a, **k):
        raise ImportError("No module named %r" % name)
    monkeypatch.setattr(follow.importlib, "import_module", no_carla)
    rc = follow.main(["take", "--name", NAME], take_root=tmp_path / "takes", linux=True, listeners=no_listener, contract=CONTRACT)
    assert rc == 2 and "carla 1.0 client is not importable" in capsys.readouterr().err
    assert list((tmp_path / "takes").iterdir()) == []


def test_the_follower_imports_without_carla_and_uses_the_standard_library_and_the_trees_take_modules_only():
    src = FOLLOW.read_text(encoding="utf-8")
    assert not re.search(r"^(import carla|from carla)\b", src, re.M) and "carla" not in vars(follow)
    allowed = set(sys.stdlib_module_names) | {"__future__", "sendpolicy", "frameset", "worldtie", "vssframe"}
    mods = set()
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, ast.Import):
            mods |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            mods.add(node.module.split(".")[0])
    assert mods and mods <= allowed, mods - allowed
    assert "fwcheck" not in mods and "carla010_iso" not in mods


# =================================================================================================================
# npc10.py: the stopped NPC on 1.0 (a blueprint other than the ego)
# =================================================================================================================

def run_npc(tmp_path: Path, extra: tuple = (), spawn: int = 5, out: Optional[Path] = None, host: Optional[str] = None,
            **faults: Any):
    """Run `npc10.py place` in this process against a fresh fake simulator. Returns (exit code, fake module, out file)."""
    carla = fake.make(**faults)
    out = out if out is not None else tmp_path / "npc.jsonl"
    argv = ["place", "--spawn", str(spawn), "--out", str(out)] + (["--host", host] if host else []) + list(extra)
    rc = npc.main(argv, carla=carla, clock=carla.clock.seconds, sleep=carla.clock.sleep)
    return rc, carla, out


def npc_lines(out: Path) -> List[Dict[str, Any]]:
    return [json.loads(ln) for ln in out.read_text(encoding="ascii").splitlines()]


def destroy_npc_at(k0: int):
    """on_frame: the NPC gone at tick k0, as a destroy from a second process leaves it."""
    def on_frame(sim, k):
        if k == k0:
            for a in sim.alive():
                if a.attributes.get("role_name") == "npc":
                    a.alive = False
    return on_frame


def test_the_npcs_constants_are_npc010s_for_1_0_beside_the_followers_ego():
    old = _load("carla10take_npc010", CARLA_DIR / "npc010.py")
    assert (npc.VERSION, npc.MAP, npc.BLUEPRINT, npc.ROLE_NAME, npc.EGO_ROLE_NAME) == (
        "1.0", "Carla/Maps/Town10HD_Opt", "vehicle.lincoln.mkz", "npc", "ego")
    assert npc.EGO_ROLE_NAME == follow.ROLE_NAME and npc.ROLE_NAME != follow.ROLE_NAME
    assert npc.BLUEPRINT != follow.BLUEPRINT and npc.BLUEPRINT == old.BLUEPRINT
    assert (npc.HOST, npc.PORT, npc.AUTOWARE_ATTRIBUTE) == ("127.0.0.1", 2000, "ros2_autoware_control")
    for k in ("CLIENT_TIMEOUT_S", "TICK_TIMEOUT_S", "WRITE_PERIOD_S", "HOLD_S_DEFAULT", "CONTROL"):
        assert getattr(npc, k) == getattr(old, k), k


def test_the_npcs_forbidden_list_keeps_npc010s_and_its_source_calls_none_of_it():
    old = _load("carla10take_npc010", CARLA_DIR / "npc010.py")
    assert npc.FORBIDDEN[:len(old.FORBIDDEN)] == old.FORBIDDEN
    assert {"set_transform", "set_target_angular_velocity", "set_publish_tf", "enable_for_ros"} <= set(npc.FORBIDDEN)
    assert not _called(NPC) & (set(npc.FORBIDDEN) | set(fake.FORBIDDEN))


def test_place_spawns_one_mkz_with_role_npc_not_for_autoware_brakes_it_once_and_writes_its_lines_until_destroyed(tmp_path):
    rc, carla, out = run_npc(tmp_path, on_frame=destroy_npc_at(100))
    sim = carla.sim
    assert rc == 0
    (bp, transform, attach), = sim.spawned
    assert bp.id == "vehicle.lincoln.mkz" and attach is None
    assert bp.attributes["role_name"] == "npc" and bp.attributes["ros2_autoware_control"] == "false"
    assert (transform.location.x, transform.location.y) == (50.0, 5.0)
    assert len(sim.controls) == 1 and vars(sim.controls[0][1]) == vars(carla.VehicleControl(**npc.CONTROL))
    lines = npc_lines(out)
    assert lines[0]["kind"] == "placed" and lines[-1] == {"kind": "end", "reason": "destroyed", "npc_destroyed_here": False}
    placed = lines[0]
    assert (placed["spawn"], placed["blueprint"], placed["role_name"], placed["ego_id"]) == (5, "vehicle.lincoln.mkz", "npc", sim.ego.id)
    assert placed["ego_blueprint"] == "vehicle.taxi.ford" and placed["ros2_autoware_control"] == "false"
    assert "fwcheck" not in placed
    samples = lines[1:-1]
    assert samples and all(s["kind"] == "sample" and s["ego"] is not None and isinstance(s["gap_m"], float) for s in samples)
    assert not set(sim.calls) & (set(npc.FORBIDDEN) | set(fake.FORBIDDEN))
    assert "on_tick" not in sim.calls
    assert sim.client_timeout == npc.CLIENT_TIMEOUT_S and sim.wait_timeouts[0] == npc.CLIENT_TIMEOUT_S


def test_place_sets_the_npcs_autoware_attribute_false_where_the_blueprint_defaults_true(tmp_path):
    rc, carla, out = run_npc(tmp_path, on_frame=destroy_npc_at(40), autoware_default="true")
    (bp, _t, _a), = carla.sim.spawned
    assert rc == 0 and bp.attributes["ros2_autoware_control"] == "false" and npc_lines(out)[0]["ros2_autoware_control"] == "false"
    assert "set_attribute:ros2_autoware_control=false" in carla.sim.calls


def test_a_blueprint_with_no_autoware_attribute_is_spawned_and_recorded_as_without_it(tmp_path):
    rc, carla, out = run_npc(tmp_path, on_frame=destroy_npc_at(40), no_autoware_attribute=True)
    assert rc == 0 and npc_lines(out)[0]["ros2_autoware_control"] is None
    assert not [c for c in carla.sim.calls if c.startswith("set_attribute:ros2_autoware_control")]


def test_the_gap_is_npc010s_bumper_to_bumper_rule():
    old = _load("carla10take_npc010", CARLA_DIR / "npc010.py")
    box = ((0.1, 0.0), (2.5, 1.0))
    nbox = ((-0.2, 0.0), (2.4, 1.0))
    for ego, other in (((0.0, 0.0, 0.0), (20.0, 0.0, 0.0)), ((5.0, 3.0, 90.0), (5.0, 15.0, 90.0)), ((0.0, 0.0, 10.0), (3.0, 0.5, 0.0))):
        assert npc.bumper_gap_m(ego, box, other, nbox) == pytest.approx(old.bumper_gap_m(ego, box, other, nbox))
    assert npc.bumper_gap_m((0.0, 0.0, 0.0), box, (20.0, 0.0, 0.0), nbox) == pytest.approx(20.0 - 0.2 - 2.4 - 0.1 - 2.5)


def _read_only_dir(tmp_path: Path) -> Path:
    """A folder this user cannot write (skipped as root, who writes into any)."""
    if not hasattr(os, "geteuid") or os.geteuid() == 0:
        pytest.skip("root writes into any directory")
    ro = tmp_path / "ro"
    ro.mkdir()
    ro.chmod(0o555)
    return ro


@pytest.mark.parametrize("case", ["host", "out-exists", "out-parent-missing", "out-in-work-tree", "out-parent-not-writable"])
def test_place_refusals_before_connecting_write_nothing_and_call_nothing(tmp_path, case):
    kw: Dict[str, Any] = {}
    if case == "host":
        kw["host"] = "192.0.2.10"
    elif case == "out-exists":
        kw["out"] = tmp_path / "x.jsonl"
        kw["out"].write_text("", encoding="ascii")
    elif case == "out-parent-missing":
        kw["out"] = tmp_path / "nowhere" / "x.jsonl"
    elif case == "out-parent-not-writable":
        kw["out"] = _read_only_dir(tmp_path) / "x.jsonl"
    else:
        (tmp_path / "tree" / ".git").mkdir(parents=True)
        kw["out"] = tmp_path / "tree" / "x.jsonl"
    try:
        rc, carla, out = run_npc(tmp_path, **kw)
    finally:
        if (tmp_path / "ro").is_dir():
            (tmp_path / "ro").chmod(0o755)
    assert rc == 2 and carla.sim.calls == [] and carla.sim.spawned == []
    assert case == "out-exists" or not out.exists()


def test_destroy_refuses_another_host_before_connecting(tmp_path):
    carla = fake.make()
    assert npc.main(["destroy", "--host", "192.0.2.10"], carla=carla) == 2 and carla.sim.calls == []


EGO_ONLY = ("vehicle.taxi.ford", {"role_name": "ego"}, None)
NPC_REFUSALS = {
    "server-0-10-0": ({"server_version": "0.10.0"}, "1.0"),
    "client-0-10-0": ({"client_version": "0.10.0"}, "1.0"),
    "another-level": ({"map_name": "Carla/Maps/Town01"}, "Town10HD_Opt"),
    "no-tick": ({"snapshot_pending": True, "ticks": 0}, "not ticking"),
    "the-bridges-role": ({"actors": (("vehicle.taxi.ford", {"role_name": "ego_vehicle"}, None),)}, "exactly one"),
    "two-egos": ({"actors": (EGO_ONLY, EGO_ONLY)}, "exactly one"),
    "an-npc-there": ({"actors": (EGO_ONLY, ("vehicle.lincoln.mkz", {"role_name": "npc"}, None))}, "never a second"),
    "the-ego-is-the-npcs-blueprint": ({"actors": (("vehicle.lincoln.mkz", {"role_name": "ego"}, None),)}, "the ego's"),
    "no-blueprint": ({"blueprints": ("vehicle.taxi.ford",)}, "no blueprint"),
    "spawn-fails": ({"spawn_raises": True}, "spawn"),
    "box-without-size": ({"npc_box": fake._box(((0.0, 0.0, 0.0), (0.0, 1.0, 0.7)))}, "no size"),
    "registered-for-autoware": ({"spawn_overrides": {"ros2_autoware_control": "true"}}, "Autoware"),
    "an-npc-of-another-blueprint-there": ({"actors": (EGO_ONLY, ("vehicle.audi.tt", {"role_name": "npc"}, None))}, "never a second"),
    "registered-for-autoware-in-other-words": ({"spawn_overrides": {"ros2_autoware_control": "True"}}, "Autoware"),
    "town10hd-not-opt": ({"map_name": "Carla/Maps/Town10HD"}, "Town10HD_Opt"),
}


@pytest.mark.parametrize("what", sorted(NPC_REFUSALS))
def test_place_refusals_after_connecting_exit_1_say_why_and_leave_no_npc(tmp_path, what, capsys):
    """npc010.py's refusals for 1.0, and two of its own: the ego is the NPC's blueprint (a blueprint other than the
    ego's), and the NPC reads registered for Autoware control after its spawn (the native interface would drive it)."""
    faults, said = NPC_REFUSALS[what]
    rc, carla, out = run_npc(tmp_path, **faults)
    sim = carla.sim
    err = capsys.readouterr().err
    assert rc == 1 and not out.exists() and said in err, err
    assert not [a for a in sim.alive() if a.attributes.get("role_name") == "npc" and a.id >= 1000]
    assert not set(sim.calls) & set(fake.FORBIDDEN)


def test_a_spawn_index_the_level_lacks_is_refused_with_nothing_placed(tmp_path):
    rc, carla, out = run_npc(tmp_path, spawn=60)
    assert rc == 1 and carla.sim.spawned == [] and not out.exists()


def test_a_hold_past_hold_s_destroys_the_npc_and_exits_1(tmp_path):
    rc, carla, out = run_npc(tmp_path, extra=("--hold-s", "3"))
    end = npc_lines(out)[-1]
    assert rc == 1 and end["reason"] == "hold-limit" and end["npc_destroyed_here"] is True
    assert len(carla.sim.destroyed) == 1


def test_a_tick_that_never_comes_in_the_hold_ends_it_with_no_tick_and_the_npc_destroyed(tmp_path):
    rc, carla, out = run_npc(tmp_path, ticks=60)
    end = npc_lines(out)[-1]
    assert rc == 1 and end["reason"] == "no-tick" and end["npc_destroyed_here"] is True
    assert carla.sim.wait_timeouts[-1] == npc.TICK_TIMEOUT_S


def test_a_ctrl_c_in_the_hold_destroys_the_npc_and_exits_130(tmp_path):
    rc, carla, out = run_npc(tmp_path, interrupt_at=80)
    end = npc_lines(out)[-1]
    assert rc == 130 and end["reason"] == "interrupted" and end["npc_destroyed_here"] is True


def test_an_ego_gone_in_the_hold_gives_no_ego_and_no_gap_and_the_hold_goes_on(tmp_path):
    rc, carla, out = run_npc(tmp_path, ego_gone_at=30, on_frame=destroy_npc_at(120))
    samples = [ln for ln in npc_lines(out) if ln["kind"] == "sample"]
    assert rc == 0 and samples[0]["ego"] is not None and samples[-1]["ego"] is None and samples[-1]["gap_m"] is None


def test_destroy_takes_every_actor_of_role_npc_and_no_other(tmp_path, capsys):
    actors = (EGO_ONLY, ("vehicle.lincoln.mkz", {"role_name": "npc"}, None), ("vehicle.lincoln.mkz", {"role_name": "parked"}, None))
    carla = fake.make(actors=actors)
    assert npc.main(["destroy"], carla=carla) == 0
    assert carla.sim.destroyed == [101]
    carla = fake.make()
    assert npc.main(["destroy"], carla=carla) == 1 and carla.sim.destroyed == []
    carla = fake.make(actors=actors, snapshot_pending=True, ticks=0)
    assert npc.main(["destroy"], carla=carla) == 1 and carla.sim.destroyed == []
    assert "could not read the world" in capsys.readouterr().err
    assert not set(carla.sim.calls) & set(fake.FORBIDDEN)


def test_destroy_exits_1_when_the_server_answers_false(tmp_path):
    actors = (EGO_ONLY, ("vehicle.lincoln.mkz", {"role_name": "npc"}, None))
    carla = fake.make(actors=actors, destroy_answers_false=True)
    assert npc.main(["destroy"], carla=carla) == 1 and carla.sim.destroyed == [101]


@pytest.mark.parametrize("refused", [101, 102])
def test_destroy_exits_1_when_one_of_two_npcs_answers_false(monkeypatch, capsys, refused):
    """The fake's destroy_answers_false holds for every actor, so one actor's destroy is wrapped here instead."""
    npc_row = ("vehicle.lincoln.mkz", {"role_name": "npc"}, None)
    carla = fake.make(actors=(EGO_ONLY, npc_row, npc_row))
    one = carla.sim.actors.find(refused)
    real = one.destroy

    def answers_false() -> bool:
        real()
        return False

    monkeypatch.setattr(one, "destroy", answers_false)
    assert npc.main(["destroy"], carla=carla) == 1 and carla.sim.destroyed == [101, 102]
    assert "destroyed 1 of 2 actors" in capsys.readouterr().out


def test_the_end_line_says_not_destroyed_when_the_server_answers_false(tmp_path):
    rc, carla, out = run_npc(tmp_path, extra=("--hold-s", "3"), destroy_answers_false=True)
    end = npc_lines(out)[-1]
    assert rc == 1 and end["reason"] == "hold-limit" and end["npc_destroyed_here"] is False, end


def test_the_npc_imports_without_carla_and_uses_the_standard_library_and_frameset_only():
    src = NPC.read_text(encoding="utf-8")
    assert not re.search(r"^(import carla|from carla)\b", src, re.M) and "fwcheck" not in src
    mods = set()
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, ast.Import):
            mods |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            mods.add(node.module.split(".")[0])
    assert mods <= set(sys.stdlib_module_names) | {"__future__", "frameset"}, mods


# =================================================================================================================
# sensors10.py: D21's sensor read on 1.0
# =================================================================================================================

def run_sensors(tmp_path: Path, extra: tuple = (), out: Optional[Path] = None, **faults: Any):
    """Run sensors10.py in this process against a fresh fake simulator, its priority change a stand-in (the test process's
    own niceness is never changed). Returns (exit code, fake module, out file)."""
    carla = fake.make(**faults)
    out = out if out is not None else tmp_path / "sensors.json"
    rc = sensors.main(["--out", str(out)] + list(extra), carla=carla, renice=lambda inc: 0)
    return rc, carla, out


def test_the_sensor_reads_constants_are_the_switchs():
    assert sensors.ALLOWED == ("sensor.other.vehicle_status", "sensor.other.autoware_gnss")
    assert (sensors.BASE_LINK_TYPE, sensors.BASE_LINK_NAME, sensors.EGO_ROLE) == ("util.actor.empty", "base_link", "ego")
    assert (sensors.HOST, sensors.PORT, sensors.VERSION, sensors.CLIENT_TIMEOUT_S) == ("127.0.0.1", 2000, "1.0", 20.0)
    assert sensors.EGO_ROLE == follow.ROLE_NAME


def test_the_sensor_reads_forbidden_list_keeps_the_0_10_0_reads_and_its_source_calls_none_of_it():
    old010 = ("tick", "apply_settings", "load_world", "spawn_actor", "try_spawn_actor", "apply_control", "apply_physics_control",
              "set_target_velocity", "destroy", "get_trafficmanager", "on_tick")      # the 0.10.0 sensor read's list, as written
    assert sensors.FORBIDDEN[:len(old010)] == old010
    assert {"set_transform", "set_target_angular_velocity", "set_publish_tf", "enable_for_ros"} <= set(sensors.FORBIDDEN)
    assert not _called(SENSORS) & (set(sensors.FORBIDDEN) | set(fake.FORBIDDEN))


def S(type_id: str, ident: int, parent: Optional[int]) -> Dict[str, Any]:
    return {"type_id": type_id, "id": ident, "parent_id": parent}


VS, GNSS = "sensor.other.vehicle_status", "sensor.other.autoware_gnss"
JUDGE = {
    "ok": ([S(VS, 3, 2), S(GNSS, 4, 2)], [1], [{"id": 2, "parent_id": 1}], []),
    "no-sensor": ([], [1], [{"id": 2, "parent_id": 1}], []),
    "a-camera-on-base-link": ([S(VS, 3, 2), S("sensor.camera.rgb", 5, 2)], [1], [{"id": 2, "parent_id": 1}], ["sensor.camera.rgb"]),
    "a-lidar-on-the-ego": ([S("sensor.lidar.ray_cast", 5, 1)], [1], [{"id": 2, "parent_id": 1}], ["sensor.lidar.ray_cast"]),
    "an-allowed-sensor-on-the-ego": ([S(GNSS, 4, 1)], [1], [{"id": 2, "parent_id": 1}], ["rides on actor 1"]),
    "an-allowed-sensor-on-nothing": ([S(VS, 3, None)], [1], [{"id": 2, "parent_id": 1}], ["rides on actor None"]),
    "the-0-10-0-imu": ([S("sensor.other.imu", 6, 2)], [1], [{"id": 2, "parent_id": 1}], ["sensor.other.imu"]),
    "no-ego": ([S(VS, 3, 2)], [], [{"id": 2, "parent_id": 1}], ["0 actors carry role_name ego"]),
    "two-egos": ([S(VS, 3, 2)], [1, 7], [{"id": 2, "parent_id": 1}], ["2 actors carry role_name ego"]),
    "no-base-link": ([S(VS, 3, 2)], [1], [], ["0 base_link actors"]),
    "base-link-elsewhere": ([S(VS, 3, 2)], [1], [{"id": 2, "parent_id": 9}], ["0 base_link actors"]),
    "two-base-links": ([S(VS, 3, 2)], [1], [{"id": 2, "parent_id": 1}, {"id": 8, "parent_id": 1}], ["2 base_link actors"]),
    "a-radar-on-base-link": ([S("sensor.other.radar", 5, 2)], [1], [{"id": 2, "parent_id": 1}], ["sensor.other.radar"]),
    "a-collision-sensor-on-the-ego": ([S("sensor.other.collision", 5, 1)], [1], [{"id": 2, "parent_id": 1}],
                                      ["sensor.other.collision", "rides on actor 1"]),
    "a-depth-camera-on-base-link": ([S("sensor.camera.depth", 5, 2)], [1], [{"id": 2, "parent_id": 1}], ["sensor.camera.depth"]),
    "vs-on-a-base-link-elsewhere": ([S(VS, 3, 8)], [1], [{"id": 2, "parent_id": 1}, {"id": 8, "parent_id": 9}], ["rides on actor 8"]),
}


@pytest.mark.parametrize("what", sorted(JUDGE))
def test_the_judge_allows_the_two_native_sensors_on_the_base_link_of_the_one_ego_and_nothing_else(what):
    found, egos, links, said = JUDGE[what]
    problems = sensors.judge(found, egos, links)
    if not said:
        assert problems == []
    else:
        assert problems and all(any(w in p for p in problems) for w in said), problems


def test_the_read_of_the_default_world_passes_and_writes_its_record(tmp_path, capsys):
    rc, carla, out = run_sensors(tmp_path)
    rec = json.loads(out.read_text(encoding="ascii"))
    assert rc == 0 and rec["problems"] == [] and rec["error"] is None, rec
    assert (rec["client_version"], rec["server_version"]) == ("1.0", "1.0")
    assert sorted(s["type_id"] for s in rec["sensors"]) == sorted(sensors.ALLOWED)
    assert rec["base_link"] == [{"id": 101, "parent_id": 100, "type_id": "util.actor.empty"}]
    assert rec["vehicles"] == [{"type_id": "vehicle.taxi.ford", "id": 100, "role_name": "ego"}]
    assert "fwcheck" not in rec and rec["format"] == 1 and set(rec["times"]) >= {"start", "tick", "actors", "end"}
    calls = carla.sim.calls
    assert calls.count("wait_for_tick") == 1 and calls.count("get_actors") == 1 and calls.index("wait_for_tick") < calls.index("get_actors")
    assert not set(calls) & (set(sensors.FORBIDDEN) | set(fake.FORBIDDEN))
    assert "OK" in capsys.readouterr().out
    assert carla.sim.client_timeout == sensors.CLIENT_TIMEOUT_S and carla.sim.wait_timeouts == [sensors.CLIENT_TIMEOUT_S]


def test_a_base_link_named_by_role_name_is_the_base_link_as_one_named_by_ros_name(tmp_path):
    actors = (EGO_ONLY, ("util.actor.empty", {"role_name": "base_link"}, 0), (VS, {}, 1))
    rc, carla, out = run_sensors(tmp_path, actors=actors)
    assert rc == 0, json.loads(out.read_text(encoding="ascii"))["problems"]


def test_an_unnamed_empty_on_the_ego_is_no_base_link(tmp_path):
    actors = (EGO_ONLY, ("util.actor.empty", {"role_name": "", "ros_name": ""}, 0), (VS, {}, 1))
    rc, carla, out = run_sensors(tmp_path, actors=actors)
    problems = json.loads(out.read_text(encoding="ascii"))["problems"]
    assert rc == 1 and any("0 base_link actors" in p for p in problems), problems


WORLD_FAULTS = {
    "a-camera": (fake.DEFAULT_ACTORS + (("sensor.camera.rgb", {}, 0),), "sensor.camera.rgb"),
    "a-lidar-on-base-link": (fake.DEFAULT_ACTORS + (("sensor.lidar.ray_cast", {}, 1),), "sensor.lidar.ray_cast"),
    "gnss-on-the-ego": ((EGO_ONLY, ("util.actor.empty", {"ros_name": "base_link"}, 0), (GNSS, {}, 0)), "rides on actor 100"),
    "an-npcs-sensor": (fake.DEFAULT_ACTORS + (("vehicle.lincoln.mkz", {"role_name": "npc"}, None), (VS, {}, 6)), "rides on actor 106"),
    "no-base-link": ((EGO_ONLY, (VS, {}, 0)), "0 base_link actors"),
}


@pytest.mark.parametrize("what", sorted(WORLD_FAULTS))
def test_a_world_with_another_sensor_or_one_elsewhere_exits_1_and_says_why(tmp_path, what, capsys):
    actors, said = WORLD_FAULTS[what]
    rc, carla, out = run_sensors(tmp_path, actors=actors)
    rec = json.loads(out.read_text(encoding="ascii"))
    assert rc == 1 and any(said in p for p in rec["problems"]), rec["problems"]
    assert said in capsys.readouterr().err


def test_a_server_that_is_not_1_0_exits_1(tmp_path):
    rc, carla, out = run_sensors(tmp_path, server_version="0.10.0")
    assert rc == 1 and any("1.0" in p for p in json.loads(out.read_text(encoding="ascii"))["problems"])


def test_a_read_that_fails_after_connecting_is_exit_2_with_the_error_recorded(tmp_path):
    rc, carla, out = run_sensors(tmp_path, server_gone=True)
    rec = json.loads(out.read_text(encoding="ascii"))
    assert rc == 2 and rec["error"] and "RuntimeError" in rec["error"]


@pytest.mark.parametrize("case", ["host", "out-exists", "out-parent-missing", "out-in-work-tree", "out-parent-not-writable"])
def test_the_sensor_reads_refusals_before_connecting_write_nothing_and_call_nothing(tmp_path, case, capsys):
    """A host other than WSL's loopback; an --out that exists, whose folder is missing, that lies inside a git work tree (as
    npc10.py's and the follower's refusals) or whose folder this user cannot write: exit 2 before any call."""
    out = tmp_path / "s.json"
    extra: tuple = ()
    if case == "host":
        extra = ("--host", "192.0.2.10")
    elif case == "out-exists":
        out.write_text("{}", encoding="ascii")
    elif case == "out-in-work-tree":
        (tmp_path / "tree" / ".git").mkdir(parents=True)
        out = tmp_path / "tree" / "s.json"
    elif case == "out-parent-not-writable":
        out = _read_only_dir(tmp_path) / "s.json"
    else:
        out = tmp_path / "nowhere" / "s.json"
    try:
        rc, carla, out2 = run_sensors(tmp_path, extra=extra, out=out)
    finally:
        if (tmp_path / "ro").is_dir():
            (tmp_path / "ro").chmod(0o755)
    said = {"host": "loopback", "out-exists": "exists", "out-parent-missing": "is not a directory",
            "out-in-work-tree": "work tree", "out-parent-not-writable": "not writable"}[case]
    err = capsys.readouterr().err
    assert rc == 2 and carla.sim.calls == [] and "refused" in err and said in err, err
    assert out.read_text(encoding="ascii") == "{}" if case == "out-exists" else not out.exists()


def test_a_record_that_cannot_be_written_after_the_read_is_exit_2_and_said_on_stderr(tmp_path, capsys):
    """The folder passes the refusals, then cannot be written once the world is read (here it is made read-only between the
    two, by the priority stand-in): exit 2 and stderr says why, never a traceback."""
    folder = tmp_path / "ro"
    folder.mkdir()
    if not hasattr(os, "geteuid") or os.geteuid() == 0:
        pytest.skip("root writes into any directory")

    def renice_then_lock(inc):
        folder.chmod(0o555)
        return 0
    carla = fake.make()
    try:
        rc = sensors.main(["--out", str(folder / "s.json")], carla=carla, renice=renice_then_lock)
    finally:
        folder.chmod(0o755)
    err = capsys.readouterr().err
    assert rc == 2 and "could not be written" in err and not (folder / "s.json").exists(), err
    assert "get_actors" in carla.sim.calls


def test_the_sensor_read_lowers_its_own_priority_by_os_nice_and_records_it(tmp_path, monkeypatch):
    """As the 0.10.0 sensor read lowers its priority so that the read takes no CPU from the server's tick: on Linux by os.nice."""
    seen: List[int] = []
    monkeypatch.setattr(sensors.os, "nice", lambda inc: seen.append(inc) or 10)
    carla = fake.make()
    out = tmp_path / "sensors.json"
    rc = sensors.main(["--out", str(out)], carla=carla)
    assert rc == 0 and seen == [sensors.NICE_INCREMENT] and json.loads(out.read_text(encoding="ascii"))["priority"] == "nice 10"
    assert sensors.NICE_INCREMENT > 0

    def refused(inc):
        raise OSError("fake: not permitted")
    assert sensors.lower_priority(refused).startswith("not set: OSError")


def test_the_sensor_read_imports_without_carla_and_uses_the_standard_library_and_frameset_only():
    """frameset for its work tree rule, the one npc10.py and the follower use; nothing else of the tree."""
    src = SENSORS.read_text(encoding="utf-8")
    assert not re.search(r"^(import carla|from carla)\b", src, re.M) and "fwcheck" not in src and "ctypes" not in src
    mods = set()
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, ast.Import):
            mods |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            mods.add(node.module.split(".")[0])
    assert "frameset" in mods and mods <= set(sys.stdlib_module_names) | {"__future__", "frameset"}, mods


# =================================================================================================================
# The three together: where they run, and README.md's section
# =================================================================================================================

@pytest.mark.parametrize("path", [FOLLOW, NPC, SENSORS])
def test_each_tool_says_it_runs_in_the_client_image_on_wsls_loopback_with_no_windows_firewall_check(path):
    doc = ast.get_docstring(ast.parse(path.read_text(encoding="utf-8"))) or ""
    flat = " ".join(doc.split())
    for words in ("client image", "--network host", "LAUNCH_ENV", "127.0.0.1", "no Windows firewall check", "DOES NOT SHOW"):
        assert words in flat, (path.name, words)


def test_the_signal_drivers_contract_is_this_files():
    assert vars(signal_run.CONTRACT) == vars(CONTRACT)


@pytest.mark.skipif(os.name != "posix", reason="a signal a child process sends itself")
@pytest.mark.parametrize("tool,sig", [("follow", "TERM"), ("follow", "INT"), ("npc", "TERM"), ("npc", "INT")])
def test_a_sigterm_ends_each_tool_as_a_ctrl_c_does_with_its_record_and_exit_143(tmp_path, tool, sig):
    """docker stop's SIGTERM, sent from inside the fake project client's tick 60 to a child running the tool on the fake
    (tests/fixtures/carla10take/signal_run.py): the take keeps its four files, capture.json says Terminated and the take is
    not completed; the NPC is destroyed and its end line says terminated. Exit 143 (128 + SIGTERM); a Ctrl-C the same way
    with 130."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "SDV_", "VSS_"))}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    done = subprocess.run([sys.executable, "-B", str(SIGNAL_RUN), tool, sig, "60", str(tmp_path)], env=env,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
    term = sig == "TERM"
    assert done.returncode == (143 if term else 130), (done.returncode, done.stderr.decode("utf-8", "replace")[-1500:])
    if tool == "follow":
        take = tmp_path / signal_run.NAME
        assert sorted(p.name for p in take.iterdir()) == ["capture.json", "script.jsonl", "steps.jsonl", "take.sha256"]
        cap = read_capture(take)
        assert cap["completed"] is False and cap["refused"] is None and len(read_steps(take)) == 60
        assert cap["errors"] == ["Terminated: SIGTERM" if term else "KeyboardInterrupt: interrupted"], cap["errors"]
        sums = "".join("%s  %s\n" % (_sha(take / n), n) for n in ("steps.jsonl", "script.jsonl", "capture.json"))
        assert (take / "take.sha256").read_text(encoding="ascii") == sums
    else:
        end = npc_lines(tmp_path / "npc.jsonl")[-1]
        assert end == {"kind": "end", "reason": "terminated" if term else "interrupted", "npc_destroyed_here": True}, end


def test_each_tool_holds_its_sigterm_handler_for_the_run_only_and_raises_once(tmp_path):
    """The handler is the tool's own while it runs and the previous one after; on its first SIGTERM it ignores the next, so
    the record is written whatever follows, and raises Terminated, which the Ctrl-C path catches."""
    before = signal.getsignal(signal.SIGTERM)
    seen: List[Any] = []

    def probe() -> List[Dict[str, Any]]:
        seen.append(signal.getsignal(signal.SIGTERM))
        return []
    rc, carla, take = run_follow(tmp_path, listeners=probe)
    assert rc == 0 and seen == [follow._on_sigterm, follow._on_sigterm] and signal.getsignal(signal.SIGTERM) is before
    held: List[Any] = []
    rc, carla, out = run_npc(tmp_path, on_frame=lambda sim, k: held.append(signal.getsignal(signal.SIGTERM)) or destroy_npc_at(30)(sim, k))
    assert rc == 0 and held and all(h is npc._on_sigterm for h in held) and signal.getsignal(signal.SIGTERM) is before
    for mod in (follow, npc):
        assert issubclass(mod.Terminated, KeyboardInterrupt)
        try:
            with pytest.raises(mod.Terminated):
                mod._on_sigterm(signal.SIGTERM, None)
            assert signal.getsignal(signal.SIGTERM) == signal.SIG_IGN
        finally:
            signal.signal(signal.SIGTERM, before)


def test_the_zero_control_premise_names_both_reads_of_the_probes():
    """The zero throttle, brake and gear rest on a passive client's read with no Autoware running and on the ticking
    clients' records while Autoware drove; what no probe read is a passive client's control while Autoware drives."""
    readme = " ".join(_section(README.read_text(encoding="utf-8"), "The take side").split())
    doc = " ".join((ast.get_docstring(ast.parse(FOLLOW.read_text(encoding="utf-8"))) or "").split())
    mine = " ".join((__doc__ or "").split())
    for where, text in (("README.md", readme), ("follow10.py", doc), ("this file", mine)):
        for words in ("with no Autoware running", "while Autoware drove", "while Autoware drives"):
            assert words in text, (where, words)


def _section(text: str, heading: str) -> str:
    start = text.index("\n## %s\n" % heading) + 1
    nxt = text.find("\n## ", start + 3)
    return text[start:nxt + 1 if nxt >= 0 else len(text)]


def test_the_readme_has_the_take_side_between_the_client_image_and_what_this_does_not_show():
    text = README.read_text(encoding="utf-8")
    heads = re.findall(r"^## (.+)$", text, re.M)
    i = heads.index("The take side")
    assert heads[i - 1] == "The client image" and heads[i + 1] == "What this does not show", heads
    sec = _section(text, "The take side")
    rows = re.findall(r"^\| ([^|]+) \| ([^|]+) \|$", sec, re.M)
    assert "\n| file | what |\n|---|---|\n" in sec
    assert rows[0] == ("file", "what") and [r[0].strip() for r in rows[1:]] == ["`follow10.py`", "`npc10.py`", "`hold10.py`", "`sensors10.py`"]
    for words in ("does not show", "<yyyymmdd>-carla10-<n>[suffix]", "/proc", "--network host", "LAUNCH_ENV", "127.0.0.1",
                  "vehicle.lincoln.mkz", "sensor.other.vehicle_status", "sensor.other.autoware_gnss", "base_link", "/sdv-takes",
                  "never compared", "teardown form", "`ego-gone`", "`idle`", "`max-frames`", "SIGTERM", "143"):
        assert words in sec, words


def test_the_readme_keeps_the_npc_rows_read_back_and_the_teardown_forms_limit():
    sec = " ".join(_section(README.read_text(encoding="utf-8"), "The take side").split())
    for words in ("read back so after its spawn", "no longer shows that the world stayed synchronous"):
        assert words in sec, words


def test_the_readme_take_side_holds_no_figure_the_results_guard_would_question():
    guard = _load("carla10take_results_guard", REPO / "scripts" / "ci" / "results_guard.py")
    sec = _section(README.read_text(encoding="utf-8"), "The take side")
    assert [m.group(0) for m in guard.FIGURE.finditer(sec)] == []


def test_the_take_files_are_ascii_with_lf_line_ends():
    for f in (FOLLOW, NPC, SENSORS, README, FIX / "fake_carla10_take.py", SIGNAL_RUN, Path(__file__)):
        data = f.read_bytes()
        assert b"\r" not in data and all(c < 128 for c in data), f


def test_the_npc_and_the_sensor_read_refuse_a_carla_module_that_cannot_be_imported(tmp_path, monkeypatch, capsys):
    def no_carla(name, *a, **k):
        raise ImportError("No module named %r" % name)
    monkeypatch.setattr(npc.importlib, "import_module", no_carla)
    monkeypatch.setattr(sensors.importlib, "import_module", no_carla)
    assert npc.main(["place", "--spawn", "1", "--out", str(tmp_path / "n.jsonl")]) == 2
    assert npc.main(["destroy"]) == 2
    assert sensors.main(["--out", str(tmp_path / "s.json")], renice=lambda inc: 0) == 2
    assert capsys.readouterr().err.count("carla 1.0 client is not importable") == 3
    assert list(tmp_path.iterdir()) == []
