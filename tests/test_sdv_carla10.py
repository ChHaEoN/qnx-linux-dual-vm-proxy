"""CARLA 1.0's vehicle side (sdv/carla10: client10.py, odom1_10.py, launch/sdv_state10.launch.py, pubcheck10.py): SDV Phase
9's CARLA 1.0 switch (the switch's specification, its 3.1-3.8 under O5 (c), O6 arm A, O8, O9 and O12 (a), 5.1,
5.7 and the vehicle-side requirements; the project's local design notes, not in this tree).

What is tested, and how. CARLA, ROS, rclpy, ROS's launch and the network are stand-ins in every test: nothing here starts a
server, a container or a node. The client runs against tests/fixtures/carla10/fake_carla10.py, a stand-in for the 1.0 client
module in the shapes the probes read (names only), with a fake clock; rclpy, the message packages and launch are
tests/fixtures/carla10/fake_ros10.py's stand-ins; the graph the publisher checks judge is tests/fixtures/carla10/graph-a.json.

- client10.py: the version answer waited for and anything not 1.0 refused before any effect; the map; no vehicle there
  before it; synchronous mode at CARLA_STEP_MS / 1000 read back; set_publish_tf(False) before the spawn, read back; the taxi
  with role ego and ros2_autoware_control true at the scenario's spawn (town10.py's); base_link at BASE_LINK_OFFSET_M behind
  the origin, attached; the two sensors on it and nothing else; the flattened curve read back, never written; the only
  ticker, paced as the bridge's max_real_delta_seconds paced it; the /initialpose teleport with zero target velocities, a
  target off the driving lanes refused (read without projection); DetectedObjects every tick from the bridge's function as
  read; no control, gear or physics call; the teardown; any error before the drive a refusal (2) and any in it a 1, the end
  line's rc the exit code; the client's own SIGTERM and SIGINT handlers (recorded, not raised), rclpy's not installed, and a
  signal before the setup ending the run with nothing applied.
- odom1_10.py (arm A): one kinematic state per stamp, by value; a fall-back of the stamps said once; its node's topics and
  QoS; no transform.
- launch/sdv_state10.launch.py: the glue's two nodes with the names, parameters and remaps of CARLA 1.0's e2e launch,
  carla_state_publisher's odometry on the private topic, arm A's node; nothing else; no sdv_carla.launch.xml on the path,
  sdv_autoware.launch.xml with its existing launch behaviour (one optional argument, sdv_graph_path, whose default
  is upstream's graph, so a run that passes none behaves as before; the graph the 1.0 runs are to take is
  sdv/carlaif/config/autoware-main-sdv.yaml).
- pubcheck10.py: items 1-7 on stand-in graphs (a good graph passes, each item fails alone; item 7 on /tf and /tf_static),
  item 5's take in the shape follow010.py's capture has, the exit codes as pubcheck.py's.
- The names the files share held equal; CI's mypy command; the README's rows, section and the record's sentences.

What this does NOT show: that the 1.0 server, the glue or Autoware behave as the stand-ins do, that a teleport at the road's
height settles under native control, that an empty object list changes nothing on a drive, that the publisher checks see
every endpoint (only those discovery has shown), or any timing.
"""
import ast
import hashlib
import importlib.util
import json
import math
import re
import signal
import sys
from pathlib import Path
from typing import Any, Dict, List

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
CARLA10 = REPO / "sdv" / "carla10"
CLIENT = CARLA10 / "client10.py"
ODOM1 = CARLA10 / "odom1_10.py"
PUBCHECK = CARLA10 / "pubcheck10.py"
LAUNCH = CARLA10 / "launch" / "sdv_state10.launch.py"
README = CARLA10 / "README.md"
TOOLING = REPO / ".github" / "workflows" / "tooling.yml"
FIX = HERE / "fixtures" / "carla10"
CONTRACT = REPO / "sdv-out" / "gen" / "vss_contract.py"
AW_LAUNCH = REPO / "sdv" / "carlaif" / "launch" / "sdv_autoware.launch.xml"
AW_LAUNCH_SHA256 = "f69b44554be7fe352641e2d2ef4d562f7327a32852a2a565d0187093164efddf"     # sdv_graph_path, default unchanged
BARE = "_CREATED_BY_BARE_DDS_APP_"

_MODS: Dict[str, Any] = {}


def _load(name: str, path: Path) -> Any:
    if name not in _MODS:
        spec = importlib.util.spec_from_file_location(name, str(path))
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _MODS[name] = mod
    return _MODS[name]


def client() -> Any:
    return _load("carla10_tests_client10", CLIENT)


def odom1() -> Any:
    return _load("carla10_tests_odom1_10", ODOM1)


def pc() -> Any:
    return _load("carla10_tests_pubcheck10", PUBCHECK)


def town10() -> Any:
    return _load("carla10_tests_town10", REPO / "sdv" / "carla" / "town10.py")


FAKE = _load("carla10_tests_fake_carla10", FIX / "fake_carla10.py")
ROSF = _load("carla10_tests_fake_ros10", FIX / "fake_ros10.py")


def _step_s() -> float:
    if not CONTRACT.is_file():
        import os
        if os.environ.get("SDV_REQUIRE_GEN") == "1":
            pytest.fail("no generated contract at %s" % CONTRACT)
        pytest.skip("needs the generated contract (sdv-out/gen)")
    m = re.search(r"^CARLA_STEP_MS = (\d+)$", CONTRACT.read_text(encoding="utf-8"), re.M)
    assert m is not None
    return int(m.group(1)) / 1000


# =================================================================================================================
# client10.py: pure parts
# =================================================================================================================

def test_the_step_is_the_generated_contracts_and_the_bridges_launch_and_paces_at_it():
    c = client()
    launch = (REPO / "sdv" / "carlaif" / "launch" / "sdv_carla.launch.xml").read_text(encoding="utf-8")
    fd = re.search(r'name="fixed_delta_seconds" value="([^"]+)"', launch)
    real = re.search(r'name="max_real_delta_seconds" value="([^"]+)"', launch)
    assert fd is not None and real is not None
    assert c.STEP_S == _step_s() == float(fd.group(1)) == float(real.group(1))


def test_the_flattening_is_the_points_carla010_iso_holds_and_is_read_whole():
    c = client()
    iso = _load("carla10_tests_carla010_iso", REPO / "sdv" / "sim" / "carla010_iso.py")
    assert c.FLAT_CURVE == iso.FLAT_CURVE
    assert c.curve_problem([[0.0, 1.0], [120.0, 1.0]]) is None
    assert c.curve_problem([(0.0, 1.0), (120.0, 1.0)]) is None


@pytest.mark.parametrize("read", [
    [[0.0, 1.0], [10.0, 0.5], [0.0, 1.0], [120.0, 1.0]],           # 0.10.0's read, the class default's prefix first
    [[0.0, 1.0], [20.0, 0.9], [60.0, 0.8], [120.0, 0.7]],           # a shipped curve
    [[0.0, 1.0]], [], [[0.0, 1.0], [120.0, 0.999]], [[0.0, 1.0], [120.0, 1.0], [130.0, 1.0]],
    "x", None, [[0.0, 1.0], [120.0, float("nan")]], [[0.0], [120.0, 1.0]],
])
def test_any_other_curve_read_is_a_problem(read):
    assert client().curve_problem(read) is not None


def test_the_world_settings_are_judged_synchronous_at_the_step():
    c = client()
    assert c.settings_problems({"synchronous_mode": True, "fixed_delta_seconds": c.STEP_S}) == []
    for bad in ({"synchronous_mode": False, "fixed_delta_seconds": c.STEP_S}, {"synchronous_mode": True, "fixed_delta_seconds": None},
                {"synchronous_mode": True, "fixed_delta_seconds": c.STEP_S * 2}, {"synchronous_mode": True, "fixed_delta_seconds": True},
                {"synchronous_mode": 1, "fixed_delta_seconds": c.STEP_S}, {},
                {"synchronous_mode": True, "fixed_delta_seconds": c.STEP_S + 1e-6}):
        assert c.settings_problems(bad), bad


def test_the_pace_waits_out_the_step_as_max_real_delta_seconds_did_and_never_catches_up():
    c = client()
    assert c.pace_s(10.0, None) == 0.0
    assert c.pace_s(10.0, 10.0) == pytest.approx(c.STEP_S)
    assert c.pace_s(10.02, 10.0) == pytest.approx(c.STEP_S - 0.02)
    assert c.pace_s(10.0 + c.STEP_S, 10.0) == pytest.approx(0.0)
    assert c.pace_s(11.0, 10.0) == 0.0


@pytest.mark.parametrize("sid", ["t1", "t3", "t4", "t5"])
def test_the_spawn_is_town10s_start_of_the_scenario(sid):
    t = town10()
    assert client().spawn_of(sid) == t.SPAWNS[t.route(sid)[0]]


@pytest.mark.parametrize("sid", ["t1", "t3", "t4", "t5"])
def test_a_teleport_to_a_scenarios_initial_pose_puts_the_origin_at_its_spawn(sid):
    """The scenario's initial_pose is the start spawn's base_link (town10.py); the teleport puts the actor origin
    BASE_LINK_OFFSET_M ahead of it along the heading, in CARLA's frame (map x = carla x, map y = -carla y, heading = -yaw)."""
    t = town10()
    pose = t.scenario(sid)["initial_pose"]
    yaw = pose["yaw"]
    x, y, yaw_deg = client().teleport_target(pose["x"], pose["y"], (0.0, 0.0, math.sin(yaw / 2), math.cos(yaw / 2)), t.BASE_LINK_OFFSET_M)
    sx, sy, _sz, _r, _p, syaw = t.SPAWNS[t.route(sid)[0]]
    assert abs(x - sx) < 2e-3 and abs(y - sy) < 2e-3
    assert abs(((yaw_deg - syaw) + 180.0) % 360.0 - 180.0) < 1e-3


def test_the_teleports_height_is_the_targets_road_plus_the_egos_height_over_its_own_road_and_a_lift():
    c = client()
    assert c.teleport_z(0.5, 1.2, 0.8) == pytest.approx(0.5 + 0.4 + c.TELEPORT_LIFT_M)
    assert c.TELEPORT_LIFT_M < 0.1


@pytest.mark.parametrize("frame, values", [
    ("odom", (1.0, 2.0, 0.0, 0.0, 0.0, 1.0)), ("", (1.0, 2.0, 0.0, 0.0, 0.0, 1.0)),
    ("map", (float("nan"), 2.0, 0.0, 0.0, 0.0, 1.0)), ("map", (1.0, float("inf"), 0.0, 0.0, 0.0, 1.0)),
    ("map", (1.0, 2.0, 0.0, 0.0, 0.0, 0.0)), ("map", (1.0, 2.0, 0.0, 0.0, 0.0, 0.5)), ("map", (1.0, 2.0, 0.0, 0.0, 0.0, 1.01)),
])
def test_a_pose_not_in_the_map_frame_or_not_finite_or_with_no_rotation_is_refused(frame, values):
    assert client().pose_problem(frame, values) is not None


def test_a_map_frame_pose_with_a_unit_rotation_is_taken():
    assert client().pose_problem("map", (1.0, 2.0, 0.0, 0.0, 0.0, 1.0)) is None


@pytest.mark.parametrize("base_type, label", [("car", "CAR"), ("Car", "CAR"), ("truck", "TRUCK"), ("van", "TRUCK"), ("Bus", "BUS"),
                                              ("bus", "BUS"), ("motorcycle", "MOTORCYCLE"), ("bicycle", "BICYCLE"), ("", "CAR"),
                                              ("tram", "CAR"), (None, "CAR")])
def test_the_label_follows_the_bridges_base_type_table_and_falls_back_to_car(base_type, label):
    assert client().label_name(base_type) == label


def test_a_detection_is_the_box_centre_in_the_map_frame_with_the_rotation_turned_as_the_bridge_turned_it():
    c = client()
    d = c.detection((10.0, 20.0, 1.0), (0.0, 0.0, 30.0), "CAR", (4.8, 2.0, 1.6))
    assert d["position"] == pytest.approx((10.0, -20.0, 1.0))
    qx, qy, qz, qw = d["orientation"]
    assert (qx, qy) == pytest.approx((0.0, 0.0)) and qz == pytest.approx(math.sin(math.radians(-15.0)))
    assert qw == pytest.approx(math.cos(math.radians(-15.0)))
    assert d["label"] == "CAR" and d["dimensions"] == (4.8, 2.0, 1.6)
    # roll and pitch as the bridge turns them: roll as it is, pitch and yaw negated (the left-handed frame mirrored)
    d2 = c.detection((0.0, 0.0, 0.0), (10.0, 20.0, 0.0), "CAR", (1.0, 1.0, 1.0))
    r, p = math.radians(10.0) / 2, -math.radians(20.0) / 2
    assert d2["orientation"] == pytest.approx((math.sin(r) * math.cos(p), math.cos(r) * math.sin(p), -math.sin(r) * math.sin(p),
                                               math.cos(r) * math.cos(p)))


def test_the_stamp_is_the_snapshots_elapsed_time_split_into_seconds_and_nanoseconds():
    c = client()
    assert c.stamp(3.35) == (3, 350000000)
    assert c.stamp(0.0) == (0, 0)
    assert c.stamp(7.9999999999) == (8, 0)


# =================================================================================================================
# client10.py: main on the stand-ins
# =================================================================================================================

def run_client(monkeypatch, args=("--scenario", "t1", "--max-ticks", "5"), deliveries=(), stop=None, clock=None, init_fails=None,
               **faults):
    carla = FAKE.make(**faults)
    ros = ROSF.install(monkeypatch, now=lambda: carla.sim.ticks)
    ros.init_fails = init_fails
    for at, topic, msg in deliveries:
        ros.deliver(topic, msg, at)
    clk = clock if clock is not None else FAKE.Clock()
    rc = client().main(list(args), carla=carla, clock=clk, stop=stop if stop is not None else (lambda: False))
    return rc, carla.sim, ros, clk


def _spawns(sim) -> List[Any]:
    return [c for c in sim.calls if c[0] in ("try_spawn_actor", "spawn_actor")]


def _first(sim, name) -> int:
    return sim.names().index(name)


def test_a_run_waits_for_the_answer_sets_the_world_spawns_the_ego_and_ticks(monkeypatch, capsys):
    rc, sim, ros, _clk = run_client(monkeypatch)
    assert rc == 0
    names = sim.names()
    assert not [n for n in names if n in FAKE.FORBIDDEN], "no control, gear, physics write, Traffic Manager or world load"
    # the answer and both versions before any effect
    assert _first(sim, "get_server_version") < _first(sim, "get_client_version") < _first(sim, "apply_settings")
    # synchronous at the step, read back, before set_publish_tf(False), read back, before the spawn
    assert ("apply_settings", True, client().STEP_S) in sim.calls
    assert _first(sim, "apply_settings") < _first(sim, "set_publish_tf") < _first(sim, "try_spawn_actor")
    assert ("set_publish_tf", False) in sim.calls and ("set_publish_tf", True) not in sim.calls
    gets = [i for i, n in enumerate(names) if n == "get_publish_tf"]
    assert len(gets) >= 2 and gets[1] > _first(sim, "set_publish_tf")
    out = capsys.readouterr().out
    assert client().CURVE_LINE in out.splitlines()
    ready = [ln for ln in out.splitlines() if ln.startswith(client().READY_PREFIX)]
    assert len(ready) == 1
    rec = json.loads(ready[0][len(client().READY_PREFIX):])
    assert rec["server_version"] == rec["client_version"] == "1.0" and rec["publish_tf"]["after"] is False
    assert rec["publish_tf"]["after_spawn"] is False and rec["curve"] == [[0.0, 1.0], [120.0, 1.0]]


def test_the_ego_is_the_taxi_with_role_ego_and_autoware_control_at_the_scenarios_spawn(monkeypatch):
    rc, sim, _ros, _clk = run_client(monkeypatch, args=("--scenario", "t5", "--max-ticks", "1"))
    assert rc == 0
    (ego,) = [c for c in _spawns(sim) if c[1].startswith("vehicle.")]
    assert ego[0] == "try_spawn_actor" and ego[1] == "vehicle.taxi.ford"
    assert ego[2]["role_name"] == "ego" and ego[2]["ros2_autoware_control"] == "true"
    t = town10()
    x, y, z, roll, pitch, yaw = t.SPAWNS[t.route("t5")[0]]
    assert ego[3:9] == (x, y, z, pitch, yaw, roll) and ego[9] is None


def test_base_link_sits_behind_the_origin_by_town10s_offset_and_carries_the_two_sensors_and_nothing_else(monkeypatch):
    rc, sim, _ros, _clk = run_client(monkeypatch, args=("--scenario", "t1", "--max-ticks", "1"))
    assert rc == 0
    spawns = _spawns(sim)
    assert [c[1] for c in spawns] == ["vehicle.taxi.ford", "util.actor.empty", "sensor.other.vehicle_status", "sensor.other.autoware_gnss"]
    ego_id = sim.actors[min(sim.actors)].id
    base = spawns[1]
    assert base[2]["ros_name"] == "base_link" and base[9] == ego_id
    assert base[3:9] == (-town10().BASE_LINK_OFFSET_M, 0.0, 0.0, 0.0, 0.0, 0.0)
    base_id = [a.id for a in sim.actors.values() if a.type_id == "util.actor.empty"][0]
    vs, gnss = spawns[2], spawns[3]
    assert vs[9] == base_id == gnss[9] and vs[3:9] == gnss[3:9] == (0.0,) * 6
    assert vs[2] == {"role_name": "default", "sensor_tick": "0", "ros_name": "sensor.other.vehicle_status",
                     "ros_topic_name": "sensor.other.vehicle_status"}, "the status sensor as the probes left it"
    assert gnss[2]["sensor_tick"] == "0.0" and gnss[2]["ros_name"] == "map" and gnss[2]["ros_topic_name"] == "/sensing/gnss"
    gnss_id = [a.id for a in sim.actors.values() if a.type_id == "sensor.other.autoware_gnss"][0]
    assert [c for c in sim.calls if c[0] == "enable_for_ros"] == [("enable_for_ros", gnss_id)]


def test_the_curve_is_read_back_after_a_tick_and_never_written(monkeypatch):
    rc, sim, _ros, _clk = run_client(monkeypatch, args=("--scenario", "t1", "--max-ticks", "1"))
    assert rc == 0
    names = sim.names()
    assert names.index("get_physics_control") > names.index("tick") > names.index("enable_for_ros")
    assert "apply_physics_control" not in names


def test_objects_are_published_every_tick_empty_when_no_other_vehicle_exists(monkeypatch):
    rc, sim, ros, _clk = run_client(monkeypatch, args=("--scenario", "t1", "--max-ticks", "6"))
    assert rc == 0
    node = ros.node(client().NODE_NAME)
    pub = node.publisher(client().OBJECTS_TOPIC)
    assert len(pub.published) == 6
    assert all(m.objects == [] and m.header.frame_id == "map" for m in pub.published)
    stamps = [(m.header.stamp.sec, m.header.stamp.nanosec) for m in pub.published]
    assert stamps == sorted(stamps) and len(set(stamps)) == 6
    assert pub.qos.depth == 1 and pub.qos.reliability.name == "RELIABLE" and pub.qos.durability.name == "VOLATILE"


def test_the_objects_stamp_is_the_ticks_elapsed_time_the_servers_clock(monkeypatch):
    rc, sim, ros, _clk = run_client(monkeypatch, args=("--scenario", "t1", "--max-ticks", "2"))
    assert rc == 0
    last = ros.node(client().NODE_NAME).publisher(client().OBJECTS_TOPIC).published[-1]
    # the setup tick and the two ticks of the drive, each one step of the stand-in world
    assert (last.header.stamp.sec, last.header.stamp.nanosec) == client().stamp(FAKE.FAKE_START_ELAPSED + 3 * client().STEP_S)


def test_another_vehicle_is_one_detected_object_at_its_box_centre_and_the_ego_and_sensors_are_not(monkeypatch):
    npc = ("vehicle.lincoln.mkz", "car", (10.0, 20.0, 0.6, 30.0))
    rc, sim, ros, _clk = run_client(monkeypatch, args=("--scenario", "t1", "--max-ticks", "4"), npcs={2: [npc]})
    assert rc == 0
    pubs = ros.node(client().NODE_NAME).publisher(client().OBJECTS_TOPIC).published
    assert [len(m.objects) for m in pubs] == [0, 1, 1, 1]
    o = pubs[-1].objects[0]
    yaw = math.radians(30.0)
    cx = 10.0 + FAKE.FAKE_BOX_OFFSET[0] * math.cos(yaw)
    cy = 20.0 + FAKE.FAKE_BOX_OFFSET[0] * math.sin(yaw)
    cz = FAKE.FAKE_ROAD_Z + FAKE.FAKE_REST_DZ + FAKE.FAKE_BOX_OFFSET[2]
    p = o.kinematics.pose_with_covariance.pose
    assert (p.position.x, p.position.y, p.position.z) == pytest.approx((cx, -cy, cz))
    assert (p.orientation.z, p.orientation.w) == pytest.approx((math.sin(-yaw / 2), math.cos(-yaw / 2)))
    assert o.existence_probability == 1.0 and len(o.classification) == 1
    assert o.classification[0].label == ROSF.ObjectClassification.CAR and o.classification[0].probability == 1.0
    assert o.kinematics.orientation_availability == ROSF.DetectedObjectKinematics.AVAILABLE
    assert (o.kinematics.has_position_covariance, o.kinematics.has_twist, o.kinematics.has_twist_covariance) == (False, False, False)
    assert o.shape.type == ROSF.Shape.BOUNDING_BOX
    assert (o.shape.dimensions.x, o.shape.dimensions.y, o.shape.dimensions.z) == pytest.approx(tuple(2 * e for e in FAKE.FAKE_EXTENT))


@pytest.mark.parametrize("base_type, label", [("truck", "TRUCK"), ("van", "TRUCK"), ("Bus", "BUS"), ("motorcycle", "MOTORCYCLE"),
                                              ("bicycle", "BICYCLE"), ("scooter", "CAR")])
def test_the_label_of_every_base_type_of_the_bridges_table_comes_through_main(monkeypatch, base_type, label):
    rc, sim, ros, _clk = run_client(monkeypatch, args=("--scenario", "t1", "--max-ticks", "3"),
                                    npcs={1: [("vehicle.other", base_type, (10.0, 20.0, 0.6, 0.0))]})
    assert rc == 0
    last = ros.node(client().NODE_NAME).publisher(client().OBJECTS_TOPIC).published[-1]
    assert len(last.objects) == 1 and last.objects[0].classification[0].label == getattr(ROSF.ObjectClassification, label)


def test_an_actor_that_leaves_the_world_is_forgotten_and_no_longer_published(monkeypatch):
    c = client()
    carla = FAKE.make(npcs={0: [("vehicle.lincoln.mkz", "truck", (5.0, 5.0, 0.6, 0.0))]})
    world = carla.Client("127.0.0.1", 2000).get_world()
    carla.sim.tick()
    src = c.ObjectSource(world, carla)
    snap = world.get_snapshot()
    (npc,) = [a for a in carla.sim.alive()]
    dets = src.detections(snap, ego_id=-1)
    assert [d["label"] for d in dets] == ["TRUCK"]
    npc.alive = False
    assert src.detections(world.get_snapshot(), ego_id=-1) == [] and npc.id not in src.static


def test_a_server_that_is_not_1_0_is_refused_before_any_effect(monkeypatch, capsys):
    rc, sim, ros, _clk = run_client(monkeypatch, server_version="0.10.0")
    assert rc == 2
    assert not {"apply_settings", "set_publish_tf", "try_spawn_actor", "spawn_actor", "tick"} & set(sim.names())
    assert "not 1.0" in capsys.readouterr().err


def test_a_client_module_that_is_not_1_0_is_refused_before_any_effect(monkeypatch):
    rc, sim, _ros, _clk = run_client(monkeypatch, client_version="0.9.16")
    assert rc == 2 and not {"apply_settings", "set_publish_tf", "try_spawn_actor", "tick"} & set(sim.names())


def test_the_client_waits_for_the_version_answer_and_goes_on_once_it_comes(monkeypatch):
    rc, sim, _ros, clk = run_client(monkeypatch, answer_after=3)
    assert rc == 0 and sim.version_calls == 4
    assert clk.sleeps[:3] == [client().ANSWER_POLL_S] * 3


def test_no_answer_within_the_wait_is_a_refusal_with_nothing_applied(monkeypatch):
    rc, sim, _ros, clk = run_client(monkeypatch, args=("--scenario", "t1", "--answer-s", "20"), answer_after=None)
    assert rc == 2 and not {"apply_settings", "try_spawn_actor", "tick"} & set(sim.names())
    assert 20.0 <= sum(clk.sleeps) <= 20.0 + client().ANSWER_POLL_S


def test_a_world_that_is_not_town10hd_opt_is_refused_with_nothing_applied(monkeypatch):
    rc, sim, _ros, _clk = run_client(monkeypatch, map_name="Carla/Maps/Town04")
    assert rc == 2 and not {"apply_settings", "set_publish_tf", "try_spawn_actor", "tick"} & set(sim.names())


def test_a_world_that_already_holds_a_vehicle_is_refused_with_nothing_applied(monkeypatch):
    rc, sim, _ros, _clk = run_client(monkeypatch, vehicles=[("vehicle.taxi.ford", "ego")])
    assert rc == 2 and not {"apply_settings", "set_publish_tf", "try_spawn_actor", "tick"} & set(sim.names())


def test_settings_that_do_not_read_back_are_refused_before_the_spawn_and_put_back(monkeypatch):
    rc, sim, _ros, _clk = run_client(monkeypatch, settings_hold=True)
    assert rc == 2 and not _spawns(sim)
    assert sim.calls[-1] == ("apply_settings", False, None)


def test_transform_publishing_that_stays_on_is_refused_before_the_spawn_and_the_settings_put_back(monkeypatch):
    rc, sim, _ros, _clk = run_client(monkeypatch, publish_tf_sticks=True)
    assert rc == 2 and not _spawns(sim)
    assert ("apply_settings", True, client().STEP_S) in sim.calls and sim.calls[-1] == ("apply_settings", False, None)


def test_a_taken_spawn_is_refused_and_nothing_else_is_spawned(monkeypatch):
    rc, sim, _ros, _clk = run_client(monkeypatch, spawn_blocked=True)
    assert rc == 2 and [c[1] for c in _spawns(sim)] == ["vehicle.taxi.ford"]
    assert sim.calls[-1] == ("apply_settings", False, None)


def test_a_blueprint_without_ros2_autoware_control_is_refused_before_any_spawn(monkeypatch):
    rc, sim, _ros, _clk = run_client(monkeypatch, no_autoware_attr=True)
    assert rc == 2 and not _spawns(sim)


@pytest.mark.parametrize("faults", [{"server_version": "0.10.0"}, {"client_version": "0.9.16"}, {"map_name": "Carla/Maps/Town04"},
                                    {"vehicles": [("vehicle.taxi.ford", "ego")]}, {"settings_hold": True}, {"publish_tf_sticks": True},
                                    {"spawn_blocked": True}, {"curve": FAKE.FAKE_SHIPPED}])
def test_every_client_refusal_prints_one_refused_line_and_no_ready_line(monkeypatch, capsys, faults):
    rc, _sim, _ros, _clk = run_client(monkeypatch, **faults)
    out = capsys.readouterr()
    assert rc == 2
    assert len([ln for ln in out.err.splitlines() if ln.startswith("client10: refused:")]) == 1
    assert client().READY_PREFIX not in out.out
    assert "client10: end:" in out.out


@pytest.mark.parametrize("missing", [("vehicle.taxi.ford", "role_name"), ("util.actor.empty", "ros_name"),
                                     ("sensor.other.autoware_gnss", "sensor_tick"), ("sensor.other.autoware_gnss", "ros_name"),
                                     ("sensor.other.autoware_gnss", "ros_topic_name")])
def test_any_blueprint_attribute_the_client_sets_that_is_missing_is_refused_before_any_spawn(monkeypatch, capsys, missing):
    rc, sim, _ros, _clk = run_client(monkeypatch, missing_attr=missing)
    assert rc == 2 and not _spawns(sim)
    # the client's own check, before any set_attribute (whose IndexError would also end as a refusal, in other words)
    assert "client10: refused: the blueprint %s has no attribute %s" % missing in capsys.readouterr().err
    assert sim.calls[-1] == ("apply_settings", False, None)


@pytest.mark.parametrize("curve", [FAKE.FAKE_SHIPPED, ((0.0, 1.0), (10.0, 0.5), (0.0, 1.0), (120.0, 1.0))])
def test_a_curve_that_is_not_the_flattening_is_refused_and_everything_spawned_goes(monkeypatch, capsys, curve):
    rc, sim, ros, _clk = run_client(monkeypatch, curve=curve)
    assert rc == 2
    assert all(not a.alive for a in sim.actors.values()), "every actor spawned is destroyed"
    assert sim.calls[-1] == ("apply_settings", False, None)
    out = capsys.readouterr()
    assert client().CURVE_LINE not in out.out and client().CURVE_REFUSED in out.err
    assert ros.node(client().NODE_NAME).publisher(client().OBJECTS_TOPIC).published == []


def test_the_teardown_destroys_what_was_spawned_in_reverse_ticks_once_and_puts_the_world_back_asynchronous(monkeypatch):
    rc, sim, ros, _clk = run_client(monkeypatch, args=("--scenario", "t1", "--max-ticks", "3"))
    assert rc == 0
    spawned = [a.id for a in sorted(sim.actors.values(), key=lambda a: a.id)]
    destroys = [c[1] for c in sim.calls if c[0] == "destroy"]
    assert destroys == list(reversed(spawned)) and all(not a.alive for a in sim.actors.values())
    tail = sim.names()[sim.names().index("destroy"):]
    assert tail[-3:] == ["tick", "get_settings", "apply_settings"] and sim.calls[-1] == ("apply_settings", False, None)
    assert ros.node(client().NODE_NAME).destroyed and ros.shutdowns >= 1


def test_a_tick_that_fails_ends_the_run_with_1_after_the_teardown(monkeypatch, capsys):
    rc, sim, _ros, _clk = run_client(monkeypatch, args=("--scenario", "t1", "--max-ticks", "10"), tick_fail_at=3)
    assert rc == 1, "the drive's failure, though the teardown held"
    assert all(not a.alive for a in sim.actors.values()) and sim.calls[-1] == ("apply_settings", False, None)
    out = capsys.readouterr()
    assert "client10: the drive failed after 3 ticks" in out.err and "teardown" not in out.err
    assert "client10: end: 4 ticks" in out.out, "the teardown's tick counted too"


def test_a_server_that_stops_answering_still_gets_its_actors_destroyed_and_its_settings_put_back(monkeypatch, capsys):
    rc, sim, _ros, _clk = run_client(monkeypatch, args=("--scenario", "t1", "--max-ticks", "10"), tick_fail_from=3)
    assert rc == 1
    assert all(not a.alive for a in sim.actors.values()) and sim.calls[-1] == ("apply_settings", False, None)
    assert "client10: teardown: the tick after the destroys" in capsys.readouterr().err


def test_a_teardown_that_fails_ends_a_clean_run_with_1(monkeypatch):
    rc, _sim, _ros, _clk = run_client(monkeypatch, args=("--scenario", "t1", "--max-ticks", "2"), destroy_fails=True)
    assert rc == 1


def test_rclpy_that_cannot_start_is_refused_before_the_server_is_asked(monkeypatch):
    rc, sim, _ros, _clk = run_client(monkeypatch, init_fails=RuntimeError("no context"))
    assert rc == 2 and sim.calls == []


def test_the_stop_ends_the_loop_and_the_teardown_runs(monkeypatch):
    def stop():
        return FAKE._SIM["sim"].ticks > 3                 # the setup tick and three of the drive
    rc, sim, ros, _clk = run_client(monkeypatch, args=("--scenario", "t1"), stop=stop)
    assert rc == 0 and len(ros.node(client().NODE_NAME).publisher(client().OBJECTS_TOPIC).published) == 3
    assert sim.calls[-1] == ("apply_settings", False, None)


@pytest.mark.parametrize("signame", ["SIGTERM", "SIGINT"])
def test_without_a_stop_given_the_clients_own_handlers_end_the_drive_and_rclpy_installs_none(monkeypatch, capsys, signame):
    """The real end of a drive: docker stop's SIGTERM (or a SIGINT) reaches the client's own handler, the loop ends at its
    next turn, the teardown runs; rclpy is started without its handlers, so none of its own shuts the context down under the
    loop. signal.signal is a recorder here: no handler of the test process changes."""
    handlers: Dict[int, Any] = {}
    monkeypatch.setattr(signal, "signal", lambda signum, handler: handlers.__setitem__(signum, handler))
    carla = FAKE.make()
    ros = ROSF.install(monkeypatch, now=lambda: carla.sim.ticks)

    class SignalAtThirdSleep(FAKE.Clock):
        def sleep(self, seconds: float) -> None:
            FAKE.Clock.sleep(self, seconds)
            if len(self.sleeps) == 3:
                signum = getattr(signal, signame)
                handlers[signum](signum, None)
    rc = client().main(["--scenario", "t1", "--max-ticks", "50"], carla=carla, clock=SignalAtThirdSleep())
    assert set(handlers) == {signal.SIGTERM, signal.SIGINT}
    assert ros.init_calls[0].get("signal_handler_options") is ROSF.SignalHandlerOptions.NO
    assert rc == 0
    assert len(ros.node(client().NODE_NAME).publisher(client().OBJECTS_TOPIC).published) == 4, "the turn under way ends its tick"
    assert all(not a.alive for a in carla.sim.actors.values()) and carla.sim.calls[-1] == ("apply_settings", False, None)
    assert capsys.readouterr().out.splitlines()[-1] == "client10: end: 6 ticks, 0 teleports, rc 0", "setup, four, teardown"


def test_a_real_sigterm_sent_to_the_process_ends_the_drive_through_the_clients_handler(monkeypatch):
    """The same end with the signal itself: os.kill sends docker stop's SIGTERM from inside the drive, the process's handlers
    are put back afterwards whatever happens."""
    import os
    old = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGINT)}
    signal.signal(signal.SIGTERM, lambda signum, frame: None)         # a client that installs none leaves this one: no death
    carla = FAKE.make()
    ros = ROSF.install(monkeypatch, now=lambda: carla.sim.ticks)

    class KillAtThirdSleep(FAKE.Clock):
        def sleep(self, seconds: float) -> None:
            FAKE.Clock.sleep(self, seconds)
            if len(self.sleeps) == 3:
                os.kill(os.getpid(), signal.SIGTERM)
    try:
        rc = client().main(["--scenario", "t1", "--max-ticks", "50"], carla=carla, clock=KillAtThirdSleep())
    finally:
        for s, h in old.items():
            signal.signal(s, h)
    assert rc == 0
    assert len(ros.node(client().NODE_NAME).publisher(client().OBJECTS_TOPIC).published) < 50
    assert carla.sim.calls[-1] == ("apply_settings", False, None)
    assert ros.init_calls[0].get("signal_handler_options") is ROSF.SignalHandlerOptions.NO


@pytest.mark.parametrize("when, answer_after, calls, sleeps", [("during the wait", 60, 3, 3), ("after the answer", 0, 1, 0)])
def test_a_signal_before_the_setup_ends_the_run_with_nothing_applied(monkeypatch, capsys, when, answer_after, calls, sleeps):
    def stop():
        return FAKE._SIM["sim"].version_calls >= calls
    rc, sim, _ros, clk = run_client(monkeypatch, stop=stop, answer_after=answer_after)
    out = capsys.readouterr()
    assert rc == 0, when
    assert not {"get_world", "apply_settings", "set_publish_tf", "try_spawn_actor", "spawn_actor", "tick"} & set(sim.names())
    assert sim.version_calls == calls and len(clk.sleeps) == sleeps
    assert "client10: stopped by a signal before the setup: nothing was applied" in out.out.splitlines()
    assert out.out.splitlines()[-1] == "client10: end: 0 ticks, 0 teleports, rc 0" and out.err == ""


@pytest.mark.parametrize("faults, what", [
    ({"get_world_fails": True}, "RuntimeError"),                              # an RPC time-out after the answer
    ({"no_blueprint": "sensor.other.autoware_gnss"}, "IndexError"),           # a server without the Autoware sensors
    ({"spawn_fails": "util.actor.empty"}, "RuntimeError"),                    # a failed spawn, in the real client's form
    ({"spawn_fails": "sensor.other.vehicle_status"}, "RuntimeError"),
    ({"spawn_fails": "sensor.other.autoware_gnss"}, "RuntimeError"),
    ({"tick_fail_at": 0}, "RuntimeError"),                                    # the setup tick times out
])
def test_an_error_of_the_server_before_the_drive_is_a_refusal_and_the_end_line_says_2(monkeypatch, capsys, faults, what):
    rc, sim, ros, _clk = run_client(monkeypatch, **faults)
    out = capsys.readouterr()
    assert rc == 2
    refused = [ln for ln in out.err.splitlines() if ln.startswith("client10: refused:")]
    assert len(refused) == 1 and what in refused[0], out.err
    assert client().READY_PREFIX not in out.out and client().CURVE_LINE not in out.out
    assert out.out.splitlines()[-1].startswith("client10: end: ") and out.out.splitlines()[-1].endswith(", rc 2")
    assert all(not a.alive for a in sim.actors.values()), "everything spawned is destroyed"
    assert ("apply_settings" in sim.names()) == ("get_world_fails" not in faults)
    if "get_world_fails" not in faults:
        assert sim.calls[-1] == ("apply_settings", False, None), "the settings are put back"
    assert ros.node(client().NODE_NAME).publisher(client().OBJECTS_TOPIC).published == []


def test_any_error_in_the_drive_ends_the_run_with_1_after_the_teardown_and_the_end_line_says_1(monkeypatch, capsys):
    rc, sim, _ros, _clk = run_client(monkeypatch, args=("--scenario", "t1", "--max-ticks", "10"), tick_fail_at=3, tick_error=OSError)
    out = capsys.readouterr()
    assert rc == 1
    assert all(not a.alive for a in sim.actors.values()) and sim.calls[-1] == ("apply_settings", False, None)
    failed = [ln for ln in out.err.splitlines() if ln.startswith("client10: the drive failed")]
    assert len(failed) == 1 and "OSError" in failed[0], out.err
    assert out.out.splitlines()[-1].endswith(", rc 1")


def test_transform_publishing_that_comes_back_at_the_spawn_is_refused_and_everything_spawned_goes(monkeypatch, capsys):
    rc, sim, _ros, _clk = run_client(monkeypatch, publish_tf_on_spawn=True)
    out = capsys.readouterr()
    assert rc == 2 and "get_publish_tf reads True after the spawn" in out.err
    assert len(_spawns(sim)) == 4 and all(not a.alive for a in sim.actors.values())
    assert sim.calls[-1] == ("apply_settings", False, None)
    assert "get_physics_control" not in sim.names() and client().READY_PREFIX not in out.out


def test_the_client_is_the_only_ticker_and_paces_each_tick_after_the_first_by_the_step(monkeypatch):
    rc, sim, _ros, clk = run_client(monkeypatch, args=("--scenario", "t1", "--max-ticks", "5"))
    assert rc == 0
    assert clk.sleeps == [pytest.approx(client().STEP_S)] * 4
    assert [t for t in sim.timeouts] == [client().TICK_TIMEOUT_S] * 7, "the setup tick, five ticks, the teardown's"


def test_a_slow_host_is_never_caught_up(monkeypatch):
    clk = FAKE.Clock()
    clk.per_call = 0.2
    rc, _sim, _ros, clk = run_client(monkeypatch, args=("--scenario", "t1", "--max-ticks", "5"), clock=clk)
    assert rc == 0 and [s for s in clk.sleeps if s > 0] == []


def test_each_tick_starts_at_least_a_step_after_the_last_one_began_whatever_the_tick_took(monkeypatch):
    """The bridge's max_real_delta_seconds form: the wait is the step less what the tick itself took (start to start), so
    a tick that takes wall time is waited for only the rest of the step, never a whole step after it ended."""
    clk = FAKE.Clock()
    cost = 0.03

    def take_wall_time() -> None:
        clk.now += cost
    rc, _sim, _ros, clk = run_client(monkeypatch, args=("--scenario", "t1", "--max-ticks", "5"), clock=clk, on_tick=take_wall_time)
    assert rc == 0
    assert clk.sleeps == [pytest.approx(client().STEP_S - cost)] * 4


def test_the_client_connects_to_the_given_host_and_port_with_the_rpc_timeout_and_the_node_starts_no_services(monkeypatch):
    rc, sim, ros, _clk = run_client(monkeypatch, args=("--scenario", "t1", "--max-ticks", "1"))
    assert rc == 0
    assert ("Client", "127.0.0.1", 2000) in sim.calls and ("set_timeout", client().RPC_TIMEOUT_S) in sim.calls
    assert sim.calls.index(("set_timeout", client().RPC_TIMEOUT_S)) == sim.calls.index(("Client", "127.0.0.1", 2000)) + 1
    assert ros.node(client().NODE_NAME).kw == {"start_parameter_services": False, "use_global_arguments": False}


def test_rclpy_is_started_with_the_program_name_alone_never_the_clients_arguments(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["client10.py", "--scenario", "t1", "--max-ticks", "1"])
    rc, _sim, ros, _clk = run_client(monkeypatch, args=("--scenario", "t1", "--max-ticks", "1"))
    assert rc == 0 and ros.init_calls[0]["args"] == ["client10.py"], ros.init_calls


def test_the_docstring_says_the_end_lines_tick_count_holds_the_setups_and_the_teardowns_ticks():
    doc = " ".join((client().__doc__ or "").split())
    assert ("Its tick count is every tick the client made, the setup's and the teardown's included; the drive failure's is every"
            " tick before the failure, the setup's included: neither is the drive's alone") in doc


def test_a_world_that_holds_a_vehicle_of_any_role_is_refused_with_nothing_applied(monkeypatch):
    rc, sim, _ros, _clk = run_client(monkeypatch, vehicles=[("vehicle.lincoln.mkz", "npc")])
    assert rc == 2 and not {"apply_settings", "set_publish_tf", "try_spawn_actor", "tick"} & set(sim.names())


def test_a_destroy_the_server_answers_false_to_is_a_teardown_failure(monkeypatch, capsys):
    rc, sim, _ros, _clk = run_client(monkeypatch, args=("--scenario", "t1", "--max-ticks", "2"), destroy_false=True)
    err = capsys.readouterr().err
    assert rc == 1 and err.count("the server answered False") == 4, err
    assert "client10: teardown:" in err and sim.calls[-1] == ("apply_settings", False, None), "the settings are put back all the same"


def _pose(x, y, yaw, frame="map"):
    m = ROSF.PoseWithCovarianceStamped()
    m.header.frame_id = frame
    m.pose.pose.position.x, m.pose.pose.position.y = x, y
    m.pose.pose.orientation.z, m.pose.pose.orientation.w = math.sin(yaw / 2), math.cos(yaw / 2)
    return m


def test_the_initialpose_teleport_moves_the_ego_and_zeroes_its_target_velocities_before_the_next_tick(monkeypatch):
    t = town10()
    pose = t.scenario("t1")["initial_pose"]
    msg = _pose(pose["x"], pose["y"], pose["yaw"])
    rc, sim, _ros, _clk = run_client(monkeypatch, args=("--scenario", "t1", "--max-ticks", "6"), deliveries=[(3, "/initialpose", msg)],
                                     ego_speed={1: 4.0})
    assert rc == 0
    names = sim.names()
    i = names.index("set_transform")
    assert names[i + 1:i + 3] == ["set_target_velocity", "set_target_angular_velocity"]
    assert names.index("tick", i) > i + 2
    ticks_before = names[:i].count("tick")
    assert ticks_before == 3, "applied at the loop's turn after the tick the pose arrived by"
    st = sim.calls[i]
    sx, sy, _sz, _r, _p, syaw = t.SPAWNS[136]
    assert abs(st[2] - sx) < 2e-3 and abs(st[3] - sy) < 2e-3
    assert st[4] == pytest.approx(FAKE.FAKE_ROAD_Z + FAKE.FAKE_REST_DZ + client().TELEPORT_LIFT_M)
    assert st[5] == 0.0 and st[7] == 0.0 and abs(((st[6] - syaw) + 180.0) % 360.0 - 180.0) < 1e-3
    assert sim.calls[i + 1][2:] == (0.0, 0.0, 0.0) and sim.calls[i + 2][2:] == (0.0, 0.0, 0.0)
    (ego,) = [a for a in sim.actors.values() if a.type_id == "vehicle.taxi.ford"]
    assert sim.calls[i][1] == sim.calls[i + 1][1] == sim.calls[i + 2][1] == ego.id
    assert ego.velocity.x == 0.0 and ego.velocity.y == 0.0


def test_the_initialpose_subscriptions_are_the_bridges_two_and_the_node_carries_the_bridge_name(monkeypatch):
    rc, _sim, ros, _clk = run_client(monkeypatch, args=("--scenario", "t1", "--max-ticks", "1"))
    assert rc == 0
    node = ros.node("autoware_carla_interface")
    subs = [s for s in node.subscriptions if s.topic == "/initialpose"]
    assert sorted(s.qos.durability.name for s in subs) == ["TRANSIENT_LOCAL", "VOLATILE"]
    assert all(s.qos.reliability.name == "RELIABLE" and s.qos.depth == 1 for s in subs)
    assert [s.topic for s in node.subscriptions] == ["/initialpose", "/initialpose"]
    assert [p.topic for p in node.publishers] == [client().OBJECTS_TOPIC]


@pytest.mark.parametrize("msg, road", [
    (_pose(87.247, -66.36, 3.140319, frame="odom"), None),
    (_pose(float("nan"), -66.36, 3.140319), None),
    (_pose(87.247, -66.36, 3.140319), lambda x, y: x < 50.0),          # no driving lane under the target
])
def test_a_teleport_request_that_is_refused_moves_nothing(monkeypatch, capsys, msg, road):
    faults: Dict[str, Any] = {} if road is None else {"road": road}
    rc, sim, _ros, _clk = run_client(monkeypatch, args=("--scenario", "t1", "--max-ticks", "4"), deliveries=[(2, "/initialpose", msg)],
                                     **faults)
    assert rc == 0
    assert not {"set_transform", "set_target_velocity", "set_target_angular_velocity"} & set(sim.names())
    assert "teleport refused" in capsys.readouterr().err


def _origin(sid):
    """The scenario's initial pose, its message and the actor origin a teleport to it targets (CARLA's x, y)."""
    t = town10()
    pose = t.scenario(sid)["initial_pose"]
    yaw = pose["yaw"]
    x, y, _yaw = client().teleport_target(pose["x"], pose["y"], (0.0, 0.0, math.sin(yaw / 2), math.cos(yaw / 2)), t.BASE_LINK_OFFSET_M)
    return _pose(pose["x"], pose["y"], yaw), x, y


def test_a_target_on_no_driving_lane_is_refused_by_a_lane_read_that_does_not_project(monkeypatch, capsys):
    """CARLA's get_waypoint answers the nearest driving lane when it projects (never None on a map with lanes), so the
    target's lane is read with project_to_road false, as the switch's probes' lane checks read it; None is the refusal."""
    msg, x, y = _origin("t3")                                         # far from the ego, at t1's start
    rc, sim, _ros, _clk = run_client(monkeypatch, args=("--scenario", "t1", "--max-ticks", "4"), deliveries=[(2, "/initialpose", msg)],
                                     road=lambda px, py: px > 0.0)
    assert rc == 0
    assert not {"set_transform", "set_target_velocity", "set_target_angular_velocity"} & set(sim.names())
    assert "teleport refused" in capsys.readouterr().err
    at_target = [c for c in sim.calls if c[0] == "get_waypoint" and abs(c[1] - x) < 1e-3 and abs(c[2] - y) < 1e-3]
    assert at_target and all(c[3] is False and c[4] == FAKE.LaneType.Driving for c in at_target), at_target


def test_an_ego_on_no_driving_lane_is_still_teleported_its_height_read_over_the_nearest_lane(monkeypatch):
    """The teleport is how an ego that left the lanes is put back: only the target's lane is a condition; the ego's height
    over the road is read over the nearest driving lane, projected."""
    msg, x, y = _origin("t3")
    rc, sim, _ros, _clk = run_client(monkeypatch, args=("--scenario", "t1", "--max-ticks", "4"), deliveries=[(2, "/initialpose", msg)],
                                     road=lambda px, py: abs(px - x) < 1.0 and abs(py - y) < 1.0)
    assert rc == 0
    (move,) = [c for c in sim.calls if c[0] == "set_transform"]
    assert abs(move[2] - x) < 1e-6 and abs(move[3] - y) < 1e-6
    assert move[4] == pytest.approx(FAKE.FAKE_ROAD_Z + FAKE.FAKE_REST_DZ + client().TELEPORT_LIFT_M)
    at_ego = [c for c in sim.calls[:sim.calls.index(move)] if c[0] == "get_waypoint" and abs(c[1] - x) > 1.0]
    assert at_ego and all(c[3] is True and c[4] == FAKE.LaneType.Driving for c in at_ego), at_ego


def test_the_teleports_height_follows_the_road_under_the_target_and_under_the_ego_not_one_height_for_both(monkeypatch):
    """With a road whose height depends on where it is: the target's road height from the target's lane, the ego's
    height over its road from the ego's own lane."""
    msg, x, y = _origin("t3")
    t = town10()

    def road_z(px: float, py: float) -> float:
        return 0.002 * px
    rc, sim, _ros, _clk = run_client(monkeypatch, args=("--scenario", "t1", "--max-ticks", "4"), deliveries=[(2, "/initialpose", msg)],
                                     road_z=road_z)
    assert rc == 0
    (move,) = [c for c in sim.calls if c[0] == "set_transform"]
    sx, sy = t.SPAWNS[136][0], t.SPAWNS[136][1]
    assert abs(road_z(x, y) - road_z(sx, sy)) > 0.05, "the two roads differ, or the test holds nothing"
    assert move[4] == pytest.approx(road_z(x, y) + (FAKE.FAKE_ROAD_Z + FAKE.FAKE_REST_DZ - road_z(sx, sy)) + client().TELEPORT_LIFT_M)


def test_of_two_poses_before_a_tick_the_later_is_taken(monkeypatch):
    t = town10()
    first, later = t.scenario("t3")["initial_pose"], t.scenario("t1")["initial_pose"]
    rc, sim, _ros, _clk = run_client(monkeypatch, args=("--scenario", "t1", "--max-ticks", "4"),
                                     deliveries=[(2, "/initialpose", _pose(first["x"], first["y"], first["yaw"])),
                                                 (2, "/initialpose", _pose(later["x"], later["y"], later["yaw"]))])
    assert rc == 0
    moves = [c for c in sim.calls if c[0] == "set_transform"]
    assert len(moves) == 1 and abs(moves[0][2] - t.SPAWNS[136][0]) < 2e-3


def test_a_scenario_town10_does_not_name_is_refused_by_the_arguments(monkeypatch):
    with pytest.raises(SystemExit) as e:
        run_client(monkeypatch, args=("--scenario", "t2"))
    assert e.value.code == 2


# =================================================================================================================
# odom1_10.py (arm A)
# =================================================================================================================

def _feed():
    out: List[Any] = []
    m = odom1().OnePerStamp(lambda msg: out.append(msg))
    return m, out


TW = {k: (float(k), 0.0, 0.0, 0.0, 0.0, 0.01 * k) for k in range(1, 400)}


def test_a_stamps_message_whose_twist_is_the_converters_is_published_once_whichever_comes_first():
    m, out = _feed()
    m.odometry(5, TW[4], "pose5-twist4")          # the stamp's first message, the previous twist
    m.twist(5, TW[5])
    m.odometry(5, TW[5], "pose5-twist5")
    m.odometry(5, TW[6], "pose5-twist6")          # the later one, one tick late, the next stamp's twist
    assert out == ["pose5-twist5"]
    m2, out2 = _feed()
    m2.twist(5, TW[5])
    m2.odometry(5, TW[5], "first")
    m2.odometry(5, TW[5], "second")
    assert out2 == ["first"] and m2.late == 1


def test_the_rule_is_by_value_not_by_order_the_first_message_may_carry_its_own_twist():
    m, out = _feed()
    m.odometry(7, TW[7], "own")
    m.odometry(7, TW[8], "next")
    m.twist(7, TW[7])
    assert out == ["own"]


def test_a_stamp_that_never_completes_is_skipped_by_a_newer_one_and_its_late_messages_dropped():
    m, out = _feed()
    m.odometry(1, TW[0 + 1], "a1")                # twist of 1 never comes
    m.twist(2, TW[2])
    m.odometry(2, TW[2], "a2")
    m.odometry(1, TW[1], "a1-late")
    m.twist(1, TW[1])
    assert out == ["a2"] and m.skipped == 1 and m.late == 1


def test_stamps_are_published_in_rising_order_only():
    m, out = _feed()
    for k in (3, 4):
        m.twist(k, TW[k])
        m.odometry(k, TW[k], "s%d" % k)
    m.twist(2, TW[2])
    m.odometry(2, TW[2], "s2")
    assert out == ["s3", "s4"]


def test_equal_twists_at_rest_publish_once_per_stamp():
    rest = (0.0,) * 6
    m, out = _feed()
    for k in range(10, 14):
        m.odometry(k, rest, "p%d-a" % k)
        m.twist(k, rest)
        m.odometry(k, rest, "p%d-b" % k)
    assert out == ["p10-a", "p11-a", "p12-a", "p13-a"]


def test_stamps_that_fall_back_far_are_said_once_and_still_dropped(capsys):
    """A server started again under a state launch kept up restarts its clock: every odometry is then late. The node says so
    once and goes on dropping them (the state launch is started fresh with each server); a late message near the last
    published stamp says nothing."""
    s = 1_000_000_000
    m, out = _feed()
    for k in range(1000, 1010):
        m.twist(k * s, TW[1])
        m.odometry(k * s, TW[1], "a%d" % k)
    m.odometry(1009 * s, TW[2], "a1009-later")                         # the stamp's doubled message: late, not a fall-back
    m.odometry(1008 * s, TW[1], "a1008-later")
    assert capsys.readouterr().err == ""
    for k in range(1, 30):
        m.twist(k * s, TW[1])
        m.odometry(k * s, TW[1], "b%d" % k)
    assert out == ["a%d" % k for k in range(1000, 1010)]
    assert capsys.readouterr().err.count("odom1_10: the stamps fell back") == 1
    assert m.summary()["fell_back"] == 29 and m.late == 31


def test_what_is_held_stays_bounded():
    m, out = _feed()
    for k in range(1, 380):
        m.odometry(k, TW[k], "x")                  # no twist ever comes
    assert out == [] and len(m.held) <= odom1().KEEP and len(m.twists) <= odom1().KEEP


def test_the_stamp_key_and_the_twist_value_read_the_whole_message():
    o = odom1()
    t = ROSF.Time()
    t.sec, t.nanosec = 12, 345
    assert o.stamp_ns(t) == 12_000_000_345
    tw = ROSF.Twist()
    tw.linear.x, tw.linear.y, tw.linear.z, tw.angular.x, tw.angular.y, tw.angular.z = 1.0, 2.0, 3.0, 4.0, 5.0, 6.0
    assert o.twist_value(tw) == (1.0, 2.0, 3.0, 4.0, 5.0, 6.0)


def _odom(sec, vx, wz=0.0):
    msg = ROSF.Odometry()
    msg.header.stamp.sec = sec
    msg.twist.twist.linear.x, msg.twist.twist.angular.z = vx, wz
    return msg


def _twist(sec, vx, wz=0.0):
    msg = ROSF.TwistWithCovarianceStamped()
    msg.header.stamp.sec = sec
    msg.twist.twist.linear.x, msg.twist.twist.angular.z = vx, wz
    return msg


def test_the_node_republishes_the_chosen_message_unchanged_on_the_kinematic_state_and_publishes_nothing_else(monkeypatch, capsys):
    ros = ROSF.install(monkeypatch)
    o = odom1()
    a1, a2, b2 = _odom(1, 1.0), _odom(2, 1.0), _odom(2, 2.0)
    for topic, msg in ((o.PRIVATE, a1), (o.TWIST, _twist(1, 1.0)), (o.PRIVATE, a2), (o.TWIST, _twist(2, 2.0)), (o.PRIVATE, b2)):
        ros.deliver(topic, msg)
    assert o.main([]) == 0
    node = ros.node(o.NODE_NAME)
    assert [(p.topic, p.msg_type.__name__) for p in node.publishers] == [(o.OUT, "Odometry")]
    pub = node.publishers[0]
    assert pub.published == [a1, b2] and pub.published[1] is b2
    assert pub.qos.depth == o.OUT_DEPTH and pub.qos.reliability.name == "RELIABLE" and pub.qos.durability.name == "VOLATILE"
    subs = {s.topic: s for s in node.subscriptions}
    assert set(subs) == {o.PRIVATE, o.TWIST}
    assert subs[o.PRIVATE].msg_type.__name__ == "Odometry" and subs[o.TWIST].msg_type.__name__ == "TwistWithCovarianceStamped"
    assert all(s.qos.depth == o.IN_DEPTH and s.qos.reliability.name == "RELIABLE" and s.qos.durability.name == "VOLATILE"
               for s in node.subscriptions)
    assert node.destroyed and ros.shutdowns >= 1
    assert '"published": 2' in capsys.readouterr().out


def test_the_nodes_design_values_are_the_documented_ones():
    o = odom1()
    assert (o.IN_DEPTH, o.OUT_DEPTH, o.KEEP, o.FALLBACK_NS) == (50, 10, 200, 10_000_000_000)


def test_the_nodes_topics_are_the_kinematic_state_the_converters_twist_and_a_private_one():
    o = odom1()
    assert o.OUT == "/localization/kinematic_state"
    assert o.TWIST == "/sensing/vehicle_velocity_converter/twist_with_covariance"
    assert o.PRIVATE.startswith("/sdv/carla10/") and o.PRIVATE not in (o.OUT, o.TWIST)


def test_the_node_without_rclpy_is_a_refusal(monkeypatch):
    monkeypatch.setitem(sys.modules, "rclpy", None)
    assert odom1().main([]) == 2


# =================================================================================================================
# launch/sdv_state10.launch.py
# =================================================================================================================

def _launch(monkeypatch):
    rec = ROSF.install_launch(monkeypatch)
    spec = importlib.util.spec_from_file_location("carla10_tests_state10_launch", str(LAUNCH))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.generate_launch_description()
    return rec


def test_the_state_launch_runs_the_glues_two_nodes_and_arm_as_node_and_nothing_else(monkeypatch):
    rec = _launch(monkeypatch)
    assert [k for k, _kw in rec.actions] == ["Node", "Node", "ExecuteProcess"]
    o = odom1()
    csp, conv, arm = (kw for _k, kw in rec.actions)
    assert (csp["package"], csp["executable"], csp["name"], csp["output"]) == (
        "autoware_carla_interface", "carla_state_publisher", "carla_state_publisher", "screen")
    assert csp["remappings"] == [("~/input/pose_with_covariance", "/sensing/gnss/pose_with_covariance"),
                                 ("~/input/twist_with_covariance", o.TWIST), ("~/output/odometry", o.PRIVATE)]
    assert "parameters" not in csp, "publish_tf, frame ids and max_time_diff_sec at the package's defaults"
    assert (conv["package"], conv["executable"], conv["name"], conv["output"]) == (
        "autoware_vehicle_velocity_converter", "autoware_vehicle_velocity_converter_node", "autoware_vehicle_velocity_converter", "screen")
    assert conv["parameters"] == [{"speed_scale_factor": 1.0, "frame_id": "base_link", "velocity_stddev_xx": 0.2,
                                   "angular_velocity_stddev_zz": 0.1}]
    assert conv["remappings"] == [("velocity_status", "/vehicle/status/velocity_status"), ("twist_with_covariance", o.TWIST)]
    assert arm["cmd"][0] == sys.executable and Path(arm["cmd"][1]).resolve() == ODOM1.resolve() and len(arm["cmd"]) == 2
    assert arm["name"] == o.NODE_NAME and arm["output"] == "screen"
    text = LAUNCH.read_text(encoding="utf-8")
    assert "use_sim_time" not in text and "twist2accel" not in text.split('"""', 2)[2]


def test_the_1_0_path_has_no_bridge_launch_no_second_autoware_launch_and_ours_is_unchanged():
    assert sorted(p.name for p in (CARLA10 / "launch").iterdir()) == ["sdv_state10.launch.py"]
    assert hashlib.sha256(AW_LAUNCH.read_bytes()).hexdigest() == AW_LAUNCH_SHA256


# =================================================================================================================
# pubcheck10.py
# =================================================================================================================

def good_graph() -> Dict[str, Any]:
    g = json.loads((FIX / "graph-a.json").read_text(encoding="utf-8"))
    g.pop("_comment")
    return g


def good_log() -> str:
    return "client10: waiting for the server\n%s\n%s{}\n" % (client().CURVE_LINE, client().READY_PREFIX)


def ep(node, ns="/", typ="x/msg/Y"):
    return {"node": node, "namespace": ns, "type": typ}


def bare(typ="x/msg/Y"):
    return ep(BARE, BARE, typ)


def test_a_good_graph_and_log_pass():
    assert pc().judge(good_graph(), good_log()) == []


def _set(g, kind, topic, eps):
    g[kind][topic] = eps


MUTATIONS = [
    ("1", lambda g: g["publishers"]["/localization/kinematic_state"].append(ep("carla_state_publisher"))),
    ("1", lambda g: _set(g, "publishers", "/localization/kinematic_state", [ep("carla_state_publisher")])),
    ("1", lambda g: g["publishers"].pop("/sdv/carla10/carla_state_publisher/odometry")),
    ("1", lambda g: g["publishers"]["/sdv/carla10/carla_state_publisher/odometry"].append(ep("other"))),
    ("1", lambda g: g["publishers"].pop("/localization/acceleration")),
    ("1", lambda g: g["publishers"]["/sensing/vehicle_velocity_converter/twist_with_covariance"].append(ep("other"))),
    ("1", lambda g: _set(g, "publishers", "/clock", [ep("sdv_clock")])),
    ("1", lambda g: g["publishers"]["/clock"].append(bare())),
    ("1", lambda g: g["publishers"].pop("/sensing/gnss/pose_with_covariance")),
    ("1", lambda g: _set(g, "publishers", "/perception/obstacle_segmentation/pointcloud", [ep("other_cloud")])),
    ("1", lambda g: g["publishers"].pop("/perception/occupancy_grid_map/map")),
    ("2", lambda g: _set(g, "publishers", "/control/command/actuation_cmd", [ep("autoware_raw_vehicle_cmd_converter")])),
    ("2", lambda g: _set(g, "subscriptions", "/control/command/actuation_cmd", [ep("something")])),
    ("2", lambda g: _set(g, "subscriptions", "/sdv/steershim/actuation_cmd", [ep("autoware_carla_interface")])),
    ("2", lambda g: _set(g, "publishers", "/sdv/steershim/steering_status_raw", [bare()])),
    ("3", lambda g: _set(g, "subscriptions", "/control/command/control_cmd", [ep("ctl_claim_node")])),
    ("3", lambda g: _set(g, "subscriptions", "/control/command/control_cmd", [bare()])),
    ("3", lambda g: g["subscriptions"]["/control/command/control_cmd"].append(bare())),
    ("3", lambda g: g["subscriptions"]["/control/command/control_cmd"].append(ep("ctl_claim_node"))),
    ("4", lambda g: _set(g, "publishers", "/sensing/lidar/top/pointcloud", [ep("lidar")])),
    ("4", lambda g: _set(g, "publishers", "/sensing/camera/front/image", [bare()])),
    ("4", lambda g: g["nodes"].append(["rviz2", "/"])),
    ("4", lambda g: g["nodes"].append(["rviz_abc", "/"])),
    ("3", lambda g: _set(g, "subscriptions", "/control/command/control_cmd", [bare(), ep("ctl_claim_node", "/x")])),
    ("6", lambda g: _set(g, "publishers", "/perception/object_recognition/detection/objects", [ep("autoware_carla_interface", "/x")])),
    ("6", lambda g: g["publishers"].pop("/perception/object_recognition/detection/objects")),
    ("6", lambda g: g["publishers"]["/perception/object_recognition/detection/objects"].append(ep("dummy_perception_publisher"))),
    ("6", lambda g: _set(g, "publishers", "/perception/object_recognition/detection/objects", [ep("dummy_perception_publisher")])),
    ("7", lambda g: _set(g, "publishers", "/tf", [ep("robot_state_publisher")])),
    ("7", lambda g: g["publishers"]["/tf"].append(bare())),
    ("7", lambda g: g["publishers"]["/tf"].append(ep("sdv_odom1"))),
    ("7", lambda g: g["publishers"]["/tf"].append(ep("autoware_carla_interface"))),
    ("7", lambda g: g["publishers"]["/tf"].append(ep("carla_state_publisher"))),
    ("7", lambda g: g["publishers"]["/tf_static"].append(bare())),
    ("7", lambda g: g["publishers"]["/tf_static"].append(ep("sdv_odom1"))),
    ("7", lambda g: g["publishers"]["/tf_static"].append(ep("autoware_carla_interface"))),
]


@pytest.mark.parametrize("item, change", MUTATIONS)
def test_each_item_fails_alone(item, change):
    g = good_graph()
    change(g)
    problems = pc().judge(g, good_log())
    assert problems and all(p.startswith("item %s: " % item) for p in problems), problems


# item 2: no publisher on the actuation command; its one allowed reader is the AD API's node,
# by its fully qualified name; no endpoint at all under /sdv/steershim
ACTUATION = "/control/command/actuation_cmd"
ACTUATION_TYPE = "tier4_vehicle_msgs/msg/ActuationCommandStamped"


def adapi():
    return ep("vehicle_command", "/adapi/node", ACTUATION_TYPE)


def _item_2(g):
    problems = pc().judge(g, good_log())
    assert all(p.startswith("item 2: ") for p in problems), problems
    return problems


def test_item_2_takes_the_ad_api_reader_alone_on_the_actuation_command():
    g = good_graph()
    _set(g, "subscriptions", ACTUATION, [adapi()])
    assert pc().judge(g, good_log()) == []


def test_item_2_does_not_count_the_ad_api_nodes_readers_on_the_actuation_command():
    g = good_graph()
    _set(g, "subscriptions", ACTUATION, [adapi(), adapi()])
    assert pc().judge(g, good_log()) == []


def test_item_2_takes_the_ad_api_reader_in_a_namespace_given_with_a_trailing_slash():
    g = good_graph()
    _set(g, "subscriptions", ACTUATION, [ep("vehicle_command", "/adapi/node/", ACTUATION_TYPE)])
    assert pc().judge(g, good_log()) == []


@pytest.mark.parametrize("reader", [
    ep("vehicle_command", "/", ACTUATION_TYPE), ep("vehicle_command", "/adapi", ACTUATION_TYPE),
    ep("vehicle_command", "/x/adapi/node", ACTUATION_TYPE), ep("node", "/adapi", ACTUATION_TYPE),
    ep("vehicle_command_x", "/adapi/node", ACTUATION_TYPE), bare(ACTUATION_TYPE),
    ep("vehicle_command", "/ADAPI/node", ACTUATION_TYPE), ep("Vehicle_Command", "/adapi/node", ACTUATION_TYPE),
])
def test_a_reader_on_the_actuation_command_that_is_not_the_ad_api_node_by_its_full_name_fails_item_2(reader):
    g = good_graph()
    _set(g, "subscriptions", ACTUATION, [reader])
    problems = _item_2(g)
    assert len(problems) == 1 and "(%s)" % pc().name_of(reader) in problems[0], problems


@pytest.mark.parametrize("reader", [
    ep("node/vehicle_command", "/adapi", ACTUATION_TYPE), ep("adapi/node/vehicle_command", "/", ACTUATION_TYPE),
])
def test_item_2_judges_the_ad_api_nodes_namespace_and_name_each_not_only_their_join(reader):
    g = good_graph()
    _set(g, "subscriptions", ACTUATION, [reader])
    problems = _item_2(g)
    assert len(problems) == 1 and "1 other readers" in problems[0], problems


@pytest.mark.parametrize("readers", [[], [adapi()]])
def test_the_ad_api_node_as_a_publisher_on_the_actuation_command_fails_item_2(readers):
    g = good_graph()
    _set(g, "publishers", ACTUATION, [adapi()])
    _set(g, "subscriptions", ACTUATION, readers)
    problems = _item_2(g)
    assert len(problems) == 1 and "publisher" in problems[0] and "(/adapi/node/vehicle_command)" in problems[0], problems


def test_the_ad_api_reader_beside_another_reader_fails_item_2_on_the_other_alone():
    g = good_graph()
    _set(g, "subscriptions", ACTUATION, [adapi(), ep("autoware_carla_interface", "/", ACTUATION_TYPE)])
    problems = _item_2(g)
    assert len(problems) == 1 and "1 other readers" in problems[0] and "(/autoware_carla_interface)" in problems[0], problems


def test_a_publisher_and_another_reader_on_the_actuation_command_are_two_item_2_problems():
    g = good_graph()
    _set(g, "publishers", ACTUATION, [ep("autoware_raw_vehicle_cmd_converter", "/", ACTUATION_TYPE)])
    _set(g, "subscriptions", ACTUATION, [adapi(), ep("sdv_steershim", "/", ACTUATION_TYPE)])
    problems = _item_2(g)
    assert len(problems) == 2, problems
    assert "(/autoware_raw_vehicle_cmd_converter)" in problems[0] and "(/sdv_steershim)" in problems[1], problems


def test_item_2s_problems_name_the_endpoints_and_the_rule():
    g = good_graph()
    _set(g, "publishers", ACTUATION, [ep("autoware_raw_vehicle_cmd_converter", "/", ACTUATION_TYPE), bare(ACTUATION_TYPE)])
    _set(g, "subscriptions", ACTUATION, [ep("a", "/x", ACTUATION_TYPE), ep("b", "/", ACTUATION_TYPE)])
    pub, sub = _item_2(g)
    assert pub == ("item 2: 2 publishers on %s (/autoware_raw_vehicle_cmd_converter, %s): no publisher there; no converter and no"
                   " shim on the 1.0 path" % (ACTUATION, BARE))
    assert sub == ("item 2: 2 other readers on %s (/x/a, /b): the one reader allowed there is /adapi/node/vehicle_command; no"
                   " converter and no shim on the 1.0 path" % ACTUATION)


@pytest.mark.parametrize("kind", ["publishers", "subscriptions"])
@pytest.mark.parametrize("topic", ["/sdv/steershim", "/sdv/steershim/actuation_cmd", "/sdv/steershim/a/b"])
@pytest.mark.parametrize("who", [adapi(), ep("sdv_steershim"), bare()])
def test_any_endpoint_under_steershim_still_fails_item_2_the_ad_api_nodes_too(kind, topic, who):
    g = good_graph()
    _set(g, kind, topic, [who])
    problems = _item_2(g)
    assert len(problems) == 1 and topic in problems[0] and "(%s)" % pc().name_of(who) in problems[0], problems
    assert problems[0] == "item 2: 1 endpoints on %s (%s): no converter and no shim on the 1.0 path" % (topic, pc().name_of(who))


@pytest.mark.parametrize("topic", ["/sdv/steershim", "/sdv/steershim/actuation_cmd"])
def test_a_topic_under_steershim_with_no_endpoint_is_no_item_2_problem(topic):
    g = good_graph()
    _set(g, "publishers", topic, [])
    _set(g, "subscriptions", topic, [])
    assert pc().judge(g, good_log()) == []


def test_a_topic_that_only_begins_with_steershims_name_is_not_under_it():
    g = good_graph()
    _set(g, "publishers", "/sdv/steershimx", [ep("other")])
    assert pc().judge(g, good_log()) == []


@pytest.mark.parametrize("topic", ["/control/command/actuation_cmd_x", "/control/command/actuation"])
def test_item_2s_actuation_rule_is_that_topic_alone(topic):
    g = good_graph()
    _set(g, "publishers", topic, [ep("other")])
    _set(g, "subscriptions", topic, [ep("other")])
    assert pc().judge(g, good_log()) == []


@pytest.mark.parametrize("topic", ["/vehicle/status/velocity_status", "/vehicle/status/steering_status", "/vehicle/status/gear_status",
                                   "/vehicle/status/control_mode", "/vehicle/status/turn_indicators_status",
                                   "/vehicle/status/hazard_lights_status"])
def test_each_of_the_six_status_reports_needs_exactly_one_server_endpoint(topic):
    g = good_graph()
    g["publishers"].pop(topic)
    assert [p for p in pc().judge(g, good_log()) if p.startswith("item 1: ") and topic in p]
    g = good_graph()
    g["publishers"][topic] = [ep("an_imposter")]
    assert [p for p in pc().judge(g, good_log()) if p.startswith("item 1: ") and topic in p]


ITEM_1_TOPICS = ["/localization/kinematic_state", "/sdv/carla10/carla_state_publisher/odometry", "/localization/acceleration",
                 "/sensing/vehicle_velocity_converter/twist_with_covariance", "/clock", "/sensing/gnss/pose_with_covariance",
                 "/vehicle/status/velocity_status", "/vehicle/status/steering_status", "/vehicle/status/gear_status",
                 "/vehicle/status/control_mode", "/vehicle/status/turn_indicators_status", "/vehicle/status/hazard_lights_status",
                 "/perception/obstacle_segmentation/pointcloud", "/perception/occupancy_grid_map/map"]


def test_item_1_names_the_fourteen_topics():
    assert {t for t, _w in pc().ONE_PUBLISHER} == set(ITEM_1_TOPICS) and len(ITEM_1_TOPICS) == 14


@pytest.mark.parametrize("topic", ITEM_1_TOPICS)
def test_a_second_publisher_on_any_item_1_topic_is_an_item_1_problem(topic):
    g = good_graph()
    g["publishers"][topic].append(ep("an_extra"))
    problems = pc().judge(g, good_log())
    assert problems and all(p.startswith("item 1: ") for p in problems) and any(topic in p for p in problems)


def test_a_subscriber_under_the_sensor_prefixes_is_no_sensor():
    g = good_graph()
    assert "/sensing/lidar/concatenated/pointcloud" in g["subscriptions"]
    assert pc().judge(g, good_log()) == []


@pytest.mark.parametrize("log", ["", "client10: ready {}\n", "x %s\nclient10: refused: %s\n"])
def test_item_5_needs_the_clients_curve_line_and_no_refusal_of_the_curve(log):
    text = log % (client().CURVE_LINE, client().CURVE_REFUSED) if "%s" in log else log
    problems = pc().judge(good_graph(), text)
    assert problems and all(p.startswith("item 5: ") for p in problems), problems


def test_item_5_takes_a_docker_timestamped_curve_line():
    assert pc().judge(good_graph(), "2026-11-19T10:00:00.000000000Z %s\n" % client().CURVE_LINE) == []


def good_take() -> Dict[str, Any]:
    return {"refused": None, "world_settings": [{"at": "attach", "after_frame": 1, "settings": {"synchronous_mode": True,
                                                                                                "fixed_delta_seconds": client().STEP_S}}],
            "physics_read": {"steering_curve": [[0.0, 1.0], [120.0, 1.0]]}}


TAKE_CHANGES = [
    lambda t: t.update(refused="the take was refused"),
    lambda t: t.update(world_settings=[]),
    lambda t: t["world_settings"][0].update(at="end"),
    lambda t: t["world_settings"][0]["settings"].update(synchronous_mode=False),
    lambda t: t["world_settings"][0]["settings"].update(fixed_delta_seconds=0.1),
    lambda t: t["world_settings"][0]["settings"].update(fixed_delta_seconds=True),
    lambda t: t["physics_read"].update(steering_curve=[[0.0, 1.0], [10.0, 0.5], [0.0, 1.0], [120.0, 1.0]]),
    lambda t: t["physics_read"].update(steering_curve=[[0.0, 1.0], [20.0, 0.9], [120.0, 0.7]]),
    lambda t: t["physics_read"].pop("steering_curve"),
    lambda t: t.pop("physics_read"),
    lambda t: t["world_settings"][0]["settings"].update(fixed_delta_seconds=float("nan")),
    lambda t: t["world_settings"][0]["settings"].pop("fixed_delta_seconds"),
    lambda t: t["world_settings"][0]["settings"].update(synchronous_mode=1),
    lambda t: t.update(world_settings="x"),
    lambda t: t.update(physics_read=[]),
    lambda t: t["physics_read"].update(steering_curve=[[0.0, 1.0]]),
]


def test_a_good_take_passes():
    assert pc().take_problems(good_take()) == []
    assert pc().judge(good_graph(), good_log(), good_take()) == []


@pytest.mark.parametrize("change", TAKE_CHANGES)
def test_a_take_that_is_refused_not_synchronous_at_the_step_or_not_flat_read_whole_is_an_item_5_problem(change):
    t = good_take()
    change(t)
    assert pc().take_problems(t)
    problems = pc().judge(good_graph(), good_log(), t)
    assert problems and all(p.startswith("item 5: ") for p in problems), problems


class _Info:
    def __init__(self, node, ns, typ):
        self.node_name, self.node_namespace, self.topic_type = node, ns, typ


class _GraphNode:
    def __init__(self, g):
        self.g = g

    def get_topic_names_and_types(self):
        topics = sorted(set(self.g["publishers"]) | set(self.g["subscriptions"]) | {"/empty"})
        return [(t, ["x/msg/Y"]) for t in topics]

    def get_publishers_info_by_topic(self, t):
        return [_Info(e["node"], e["namespace"], e["type"]) for e in self.g["publishers"].get(t, [])]

    def get_subscriptions_info_by_topic(self, t):
        return [_Info(e["node"], e["namespace"], e["type"]) for e in self.g["subscriptions"].get(t, [])]

    def get_node_names_and_namespaces(self):
        return [tuple(n) for n in self.g["nodes"]]


def test_read_graph_gathers_every_topics_endpoints_and_the_nodes():
    g = good_graph()
    got = pc().read_graph(_GraphNode(g))
    assert got["publishers"] == g["publishers"] and got["subscriptions"] == g["subscriptions"] and got["nodes"] == g["nodes"]


def _install_graph(monkeypatch, graph):
    ros = ROSF.install(monkeypatch)

    class GraphNode(ROSF.NodeStandIn, _GraphNode):
        def __init__(self, name, **kw):
            ROSF.NodeStandIn.__init__(self, ros, name, **kw)
            _GraphNode.__init__(self, json.loads(json.dumps(graph)))

    sys.modules["rclpy.node"].Node = GraphNode       # type: ignore[attr-defined]
    return ros


def test_pubcheck_main_judges_the_graph_and_writes_its_record(monkeypatch, tmp_path):
    log = tmp_path / "client.log"
    log.write_text(good_log(), encoding="utf-8")
    take = tmp_path / "capture.json"
    take.write_text(json.dumps(good_take()), encoding="utf-8")
    ros = _install_graph(monkeypatch, good_graph())
    out = tmp_path / "r.json"
    assert pc().main(["--log", str(log), "--capture", str(take), "--settle-s", "0", "--out", str(out)]) == 0
    rec = json.loads(out.read_text(encoding="utf-8"))
    assert rec["ok"] is True and rec["problems"] == [] and rec["arm"] == "A" and rec["capture_judged"] is True
    assert rec["one_publisher"]["/localization/kinematic_state"] == ["/sdv_odom1"]
    assert rec["one_publisher"]["/clock"] == [BARE]
    assert rec["tf_publishers"] == ["/carla_state_publisher", "/robot_state_publisher"]
    assert rec["tf_static_publishers"] == ["/robot_state_publisher"]
    (node,) = ros.nodes
    assert node.name == "sdv_pubcheck10" and node.destroyed and node.publishers == [] and node.subscriptions == []
    assert node.kw == {"start_parameter_services": False, "use_global_arguments": False}


def test_pubcheck_main_spins_the_node_until_the_settle_has_passed_and_then_reads_the_graph(monkeypatch, tmp_path):
    log = tmp_path / "client.log"
    log.write_text(good_log(), encoding="utf-8")
    ros = _install_graph(monkeypatch, good_graph())
    reads: List[float] = []

    def monotonic() -> float:
        reads.append(0.1 * len(reads))
        return reads[-1]
    monkeypatch.setattr(pc(), "time", type("T", (), {"monotonic": staticmethod(monotonic)}))
    assert pc().main(["--log", str(log), "--settle-s", "0.35"]) == 0
    assert ros.spins == 3 and len(reads) == 5, (ros.spins, reads)


def test_pubcheck_main_returns_1_for_a_problem(monkeypatch, tmp_path, capsys):
    log = tmp_path / "client.log"
    log.write_text(good_log(), encoding="utf-8")
    g = good_graph()
    g["publishers"]["/tf"].append(bare())
    _install_graph(monkeypatch, g)
    assert pc().main(["--log", str(log), "--settle-s", "0"]) == 1
    assert "item 7: " in capsys.readouterr().out


def test_pubcheck_main_refuses_with_2(monkeypatch, tmp_path):
    log = tmp_path / "client.log"
    log.write_text(good_log(), encoding="utf-8")
    _install_graph(monkeypatch, good_graph())
    assert pc().main(["--settle-s", "0"]) == 2, "no --log"
    assert pc().main(["--log", str(tmp_path / "absent.log"), "--settle-s", "0"]) == 2
    bad = tmp_path / "list.json"
    bad.write_text("[1, 2]", encoding="utf-8")
    assert pc().main(["--log", str(log), "--capture", str(bad), "--settle-s", "0"]) == 2
    null = tmp_path / "null.json"
    null.write_text("null", encoding="utf-8")
    assert pc().main(["--log", str(log), "--capture", str(null), "--settle-s", "0"]) == 2, "null is no take, never no capture"
    assert pc().main(["--log", str(log), "--settle-s", "0", "--out", str(tmp_path / "no" / "such" / "r.json")]) == 2
    ros = _install_graph(monkeypatch, good_graph())
    ros.init_fails = RuntimeError("no context")
    assert pc().main(["--log", str(log), "--settle-s", "0"]) == 2
    monkeypatch.setitem(sys.modules, "rclpy", None)
    assert pc().main(["--log", str(log), "--settle-s", "0"]) == 2


# =================================================================================================================
# The names the files share; the imports; CI; the README
# =================================================================================================================

def test_the_names_the_publisher_checks_key_on_are_the_files_own():
    p, c, o = pc(), client(), odom1()
    claim = (REPO / "sdv" / "ctl" / "ctl_claim_node.py").read_text(encoding="utf-8")       # read, not imported (it sets sys.path)
    cloud = _load("carla10_tests_empty_cloud", REPO / "sdv" / "carlaif" / "empty_cloud.py")
    assert p.CLIENT_NODE == c.NODE_NAME and p.OBJECTS_TOPIC == c.OBJECTS_TOPIC
    assert p.ODOM1_NODE == o.NODE_NAME and p.PRIVATE == o.PRIVATE and p.TWIST == o.TWIST and p.KINEMATIC_STATE == o.OUT
    assert re.search(r'^NODE_NAME = "%s"$' % re.escape(p.CLAIM_NODE), claim, re.M)
    assert re.search(r'^CONTROL_TOPIC = "%s"$' % re.escape(p.CONTROL_TOPIC), claim, re.M) and p.CLOUD_NODE == cloud.NODE_NAME
    launch = LAUNCH.read_text(encoding="utf-8")
    assert '"%s"' % p.CSP_NODE in launch and '"%s"' % p.CONVERTER_NODE in launch
    assert '"%s"' % o.PRIVATE in launch and '"%s"' % o.TWIST in launch and '"%s"' % o.NODE_NAME in launch


def test_every_message_module_the_three_nodes_import_is_one_the_client_images_proof_reads():
    build = _load("carla10_tests_build_image", CARLA10 / "build_image.py")
    seen = set()
    for f in (CLIENT, ODOM1, PUBCHECK):
        for n in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            if isinstance(n, ast.ImportFrom) and n.module and n.module.endswith(".msg"):
                seen.add(n.module)
            if isinstance(n, ast.Import):
                seen.update(a.name for a in n.names if a.name.endswith(".msg"))
    assert seen and seen <= set(build.MSG_MODULES), seen


def test_ci_checks_sdv_carla10_in_the_one_mypy_command_with_its_build_image_excluded():
    text = TOOLING.read_text(encoding="utf-8")
    lines = text.split("\n")
    start = next(i for i, ln in enumerate(lines) if ln.strip().startswith("mypy --no-incremental"))
    words: List[str] = []
    for ln in lines[start:]:
        words += ln.strip().rstrip("\\").split()
        if not ln.rstrip().endswith("\\"):
            break
    assert "sdv/carla10" in words
    excluded = re.search(r"--exclude '([^']+)'", text)
    assert excluded is not None
    rx = re.compile(excluded.group(1))
    assert rx.search("sdv/carla10/build_image.py") and rx.search("sdv/carlaif/build_image.py")
    for rel in ("sdv/carla10/client10.py", "sdv/carla10/odom1_10.py", "sdv/carla10/pubcheck10.py", "sdv/carla10/launch/sdv_state10.launch.py"):
        assert not rx.search(rel), rel
    assert re.search(r'for f in [^;\n]*sdv/carla10/build_image\.py; do\n\s+mypy --no-incremental "\$f"\n', text), "the loop stays"


def test_the_readme_names_the_vehicle_files_and_its_section_stands_before_the_server_image():
    text = README.read_text(encoding="utf-8")
    table_end = text.index("\n## ")
    for f in ("client10.py", "odom1_10.py", "launch/sdv_state10.launch.py", "pubcheck10.py"):
        assert re.search(r"^\| [^|]*`%s`[^|]* \|" % re.escape(f), text[:table_end], re.M), f
    rows = re.findall(r"^\| ([^|]+) \|", text[:table_end], re.M)
    assert [i for i, r in enumerate(rows) if "wheel.lock" in r] == [2], "The vehicle-side rows come after the wheel.lock row"
    vehicle = text.index("\n## The vehicle side\n")
    assert vehicle < text.index("\n## The server image\n") < text.index("\n## The client image\n") < text.index("\n## What this does not show\n")
    assert text.index("\n## ", vehicle + 1) == text.index("\n## The server image\n")


@pytest.mark.parametrize("words", [
    "no actuation command", "MKZ", "tighter than Autoware's model", "spawns the two sensors", "publishes the objects",
    "teleports the ego", "one kinematic state per stamp", "empty cloud", "never PARK", "no GPU device", "BASE_LINK_OFFSET_M",
    "Town10HD-aw-n28", "not compared with any 0.10.0 run", "MRM", "autoware_carla_interface", "p3_teleport.py",
    "get_control()`'s gear reads 0", "the later with the next",
])
def test_the_readme_states_the_records_sentences_and_the_clients_names(words):
    assert words in README.read_text(encoding="utf-8"), words


def test_the_vehicle_files_are_ascii_with_lf_line_ends():
    for f in (CLIENT, ODOM1, PUBCHECK, LAUNCH, README, TOOLING, Path(__file__), FIX / "fake_carla10.py", FIX / "fake_ros10.py",
              FIX / "graph-a.json"):
        data = f.read_bytes()
        assert b"\r" not in data and all(ch < 128 for ch in data), f
