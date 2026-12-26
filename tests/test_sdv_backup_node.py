"""The cluster's backup source where the platform is fed from the driving stack's topics (sdv/scenenode's sdv_backup_node),
and the three nodes compiled for the Orin's architecture.

The nodes are compiled from this tree in a container of the Autoware base (build_image.py compile) and kept by their sources digest, so
no image is built or needed here. A run is one container with no network but its own loopback: the node, and a peer that publishes made-up
reports and takes the datagrams. Nothing of the first path is in it: no databroker, no feeder, no CAN bus. The datagrams then go through
the cluster's receiver and its mode logic (clbackup.py, clmode.py, which the C code is held to), with the feed absent.

WHEN IT RUNS. In WSL, when Docker answers and the base is in the store. The arm64 runs, under emulation, only with SCENENODE_ARM64=1: they
take minutes. SCENENODE_REQUIRED=1 turns a skip into a failure.

What this does NOT show: Autoware as the publisher, the cluster drawing it, the Orin, or any timing.
"""
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
PKG = REPO / "sdv" / "scenenode"
NODES = ("sdv_backup_node", "sdv_drive_node", "sdv_scene_node")
IMAGES = json.loads((REPO / "sdv" / "stack" / "images.json").read_text(encoding="utf-8"))
ROS = json.loads((REPO / "sdv" / "aw" / "ros-env.json").read_text(encoding="utf-8"))
CACHE = Path(os.environ.get("SDVCPP_CACHE", "~/.cache/sdvcpp")).expanduser() / "scenenode"
sys.path.insert(0, str(REPO / "sdv" / "cluster"))
import clbackup  # noqa: E402
import clmode  # noqa: E402

PEER = r'''
import json, os, signal, socket, subprocess, sys, time
import rclpy
from autoware_vehicle_msgs.msg import GearReport, VelocityReport
NODE, TO = "/nodes/sdv_backup_node", "127.0.0.2"
rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); rx.bind((TO, 7193)); rx.settimeout(0.02)
rclpy.init(args=["peer"]); n = rclpy.create_node("peer")
v, g = n.create_publisher(VelocityReport, "/vehicle/status/velocity_status", 1), n.create_publisher(GearReport, "/vehicle/status/gear_status", 1)
node = subprocess.Popen([NODE, "--bind", "127.0.0.1", "--to", TO], stdout=subprocess.PIPE, text=True)
got = []
def pump(speed, gear, until, bound=120.0):
    """Publish both each 50 ms (None: not) until a datagram meets until; every datagram of the phase."""
    out, t0, last = [], time.monotonic(), 0.0
    while time.monotonic() - t0 < bound:
        if time.monotonic() - last >= 0.05:
            last = time.monotonic()
            if speed is not None: v.publish(VelocityReport(longitudinal_velocity=speed))
            if gear is not None: g.publish(GearReport(report=gear))
        try: d = rx.recv(64)
        except socket.timeout: continue
        out.append([time.monotonic_ns() // 1000000, d.hex()])
        if until(d): return out
    raise SystemExit("no such datagram: " + json.dumps(out[-3:]))
def both(speed, gear):
    return lambda d: d[5] == 3 and int.from_bytes(d[24:28], "little", signed=True) == speed and d[28] == gear % 256
P = {}
P["start"] = pump(None, None, lambda d: d[5] == 0)
P["forward"] = pump(12.345, GearReport.DRIVE_3, both(12350, 1)) + pump(12.345, GearReport.DRIVE_3, lambda d: len(got) > 0 or got.append(1))
t, k = time.monotonic(), P["forward"]
while time.monotonic() - t < 1.5: k += pump(12.345, GearReport.DRIVE_3, lambda d: True)
P["back"] = pump(-1.5, GearReport.REVERSE, both(-1500, -1))
for name in ("PARK", "NEUTRAL", "LOW_2", "NONE"): P[name] = pump(0.0, getattr(GearReport, name), both(0, 1 if name == "LOW_2" else 0))
P["silence"] = pump(None, None, lambda d: d[5] == 0)
P["not a gear"] = pump(3.0, 99, lambda d: d[5] == 1)
P["silence 2"] = pump(None, None, lambda d: d[5] == 0)
P["not a speed"] = pump(float("nan"), GearReport.DRIVE, lambda d: d[5] == 2) + pump(400.0, GearReport.DRIVE, lambda d: d[5] == 2)
P["silence 3"] = pump(None, None, lambda d: d[5] == 0)
v2 = n.create_publisher(VelocityReport, "/vehicle/status/velocity_status", 1)
def other(d):
    v2.publish(VelocityReport(longitudinal_velocity=7.0))
    return d[5] & 1 and int.from_bytes(d[24:28], "little", signed=True) == 7000
P["two speeds"] = pump(None, None, other)
P["silence 4"] = pump(None, None, lambda d: d[5] == 0)
node.send_signal(signal.SIGSTOP); time.sleep(0.3)
v.publish(VelocityReport(longitudinal_velocity=20.0)); g.publish(GearReport(report=GearReport.DRIVE)); time.sleep(1.0)
rx.setblocking(False)
try:
    while True: rx.recv(64)
except BlockingIOError: pass
rx.settimeout(0.02)
node.send_signal(signal.SIGCONT)
P["waited"] = [pump(None, None, lambda d: True)[0] for _ in range(5)]
node.send_signal(signal.SIGTERM)
said = node.communicate(timeout=120)[0]
print("PEER " + json.dumps({"phases": P, "said": said, "rc": node.returncode, "machine": os.uname().machine}))
'''


def _load(rel, name):
    spec = importlib.util.spec_from_file_location(name, str(REPO / rel))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def bi():
    return _load("sdv/scenenode/build_image.py", "_sdv_scenenode_build_for_backup")


def skip(why):
    if os.environ.get("SCENENODE_REQUIRED") == "1":
        pytest.fail(why)
    pytest.skip(why)


@pytest.fixture(scope="module", params=["amd64", "arm64"])
def nodes(request, bi):
    """(arch, the directory with the three nodes, the base's reference)."""
    arch = request.param
    if not sys.platform.startswith("linux") or shutil.which("docker") is None:
        skip("the nodes' runs are in WSL, with Docker")
    if arch == "arm64" and os.environ.get("SCENENODE_ARM64") != "1":
        pytest.skip("the arm64 runs are asked for with SCENENODE_ARM64=1")
    base = bi._base()
    try:
        ref = base.check_base(base.load_images(), arch)
    except (base.BuildError, OSError, subprocess.TimeoutExpired) as exc:
        skip(str(exc))
    out = CACHE / arch / bi.sources_sha256()
    if not (out / "lib").is_dir():
        bi.compile_only(arch, out)
    return arch, out / "lib", ref


def in_base(nodes, tmp_path, *cmd, timeout=1800):
    arch, lib, ref = nodes
    (tmp_path / "dds.xml").write_text(ROS["cyclonedds_single_host"], encoding="utf-8")
    return subprocess.run(
        ["docker", "run", "--rm", "--pull=never", "--network=none", "--platform", "linux/" + arch, "--user", "aw", "--cap-drop", "ALL",
         "--security-opt", "no-new-privileges", "--read-only", "--tmpfs", "/tmp:uid=1000", "-e", "HOME=/tmp", "-e", "ROS_LOG_DIR=/tmp",
         "-e", "ROS_DOMAIN_ID=%d" % ROS["ros_domain_id"], "-e", "RMW_IMPLEMENTATION=" + ROS["rmw"], "-e", "CYCLONEDDS_URI=file:///in/dds.xml",
         "-v", "%s:/in:ro" % tmp_path, "-v", "%s:/nodes:ro" % lib, "-v", "%s:/entry.sh:ro" % (REPO / "sdv/aw/aw-entrypoint.sh"),
         "--entrypoint", "/bin/bash", ref, "/entry.sh", *cmd], capture_output=True, text=True, timeout=timeout)


@pytest.fixture(scope="module")
def ran(nodes, tmp_path_factory):
    d = tmp_path_factory.mktemp("peer")
    d.chmod(0o755)
    (d / "peer.py").write_text(PEER, encoding="utf-8")
    p = in_base(nodes, d, "python3", "/in/peer.py")
    line = next((ln for ln in p.stdout.splitlines() if ln.startswith("PEER ")), None)
    assert p.returncode == 0 and line is not None, (p.returncode, p.stdout[-1500:], p.stderr[-1500:])
    return json.loads(line[5:])


def grams(ran, phase):
    return [clbackup.decode(bytes.fromhex(h)) for _at, h in ran["phases"][phase]]


def test_the_three_nodes_run_on_their_architecture_and_name_this_trees_sources(nodes, bi, tmp_path):
    tmp_path.chmod(0o755)
    for n in NODES:
        p = in_base(nodes, tmp_path, "/nodes/" + n, "--sources")
        assert (p.returncode, p.stdout.strip()) == (0, bi.sources_sha256()), p.stderr
    p = in_base(nodes, tmp_path, "uname", "-m")
    assert p.stdout.strip() == {"amd64": "x86_64", "arm64": "aarch64"}[nodes[0]]


def test_the_reports_come_out_as_the_backups_datagram(ran):
    assert ran["rc"] == 0 and re.fullmatch(r"sdv_backup_node: sent \d+, failed 0, speed \d+, gear \d+, malformed \d+, unstamped 0"
                                           r", publishers at once: speed 2, gear 1\n", ran["said"])
    every = [d for p in ran["phases"] for d in grams(ran, p)]           # decode refuses a datagram that breaks a rule
    assert all(a.seq < b.seq for a, b in zip(every, every[1:]))
    assert (grams(ran, "forward")[-1].v_mms, grams(ran, "forward")[-1].gear) == (12350, 1)
    assert grams(ran, "silence")[-1].flags == 0 == grams(ran, "start")[-1].flags


def test_a_report_with_no_form_is_no_value_and_takes_nothing_else_away(ran):
    assert [d.gear for d in grams(ran, "not a gear") if d.flags & 2] == []
    assert {d.v_mms for d in grams(ran, "not a gear") if d.flags & 1} == {3000}
    assert [d.v_mms for d in grams(ran, "not a speed") if d.flags & 1] == []


def test_a_report_that_waited_is_as_old_as_it_is(ran):
    """The node was held for a second while one report of each waited: no value of them is sent as if it were new."""
    assert [d.flags for d in grams(ran, "waited")] == [0] * 5


def test_when_the_feed_ends_the_cluster_shows_speed_and_gear_as_the_backups(ran):
    """The cluster drew the feed; the feed ends (its broker did), and the node's datagrams go on: the source is the backup, for both values."""
    script = clmode.Script()
    script.go(*range(0, 5000, 50))
    mode, out, last = clmode.Mode(), None, script.steps[-1][1]
    for now, x in script.steps:
        out = mode.step(now, x)
    assert out is not None and out.source == clmode.PRIMARY and (out.speed_src, out.gear_src) == (1, 1)
    rx, seen, first = clbackup.Rx(), [], ran["phases"]["forward"][0][0]
    for at, h in ran["phases"]["forward"]:
        now = 4950 + at - first
        assert rx.step(now, bytes.fromhex(h)) == 0
        live = now - 4950 < clmode.STALE_MS
        x = last._replace(mode=int(live), acc=now - 4950, gap=0, b_speed_fresh=rx.speed_fresh, b_speed=rx.speed_kmh10, b_gear_fresh=rx.gear_fresh,
                          b_gear=rx.gear, **({} if live else {k: "0" * len(getattr(last, k)) for k in ("present", "fresh", "xpresent", "xfresh")}))
        out = mode.step(now, x)
        seen.append(out.source)
    assert seen[-1] == clmode.BACKUP and clmode.NO_DATA not in seen
    assert (out.speed_src, out.gear_src) == (2, 2), "CL_MODE_FROM_BACKUP, which the screen marks"
    assert (rx.speed_kmh10, rx.gear) == (clbackup.speed_kmh10(12350), 1)


BOTH = ("--bind", "127.0.0.1", "--to", "127.0.0.2")


@pytest.mark.parametrize("words", [(), BOTH[:2], (*BOTH[:3], "192.0.2.1"), ("--to", "127.0.0.1", "--to", "127.0.0.1"), (*BOTH, "--port", "0"),
                                   (*BOTH, "--x", "1")])
def test_a_wrong_command_line_is_refused_and_names_no_value(nodes, tmp_path, words):
    if nodes[0] == "arm64":
        pytest.skip("once, on amd64")
    tmp_path.chmod(0o755)
    p = in_base(nodes, tmp_path, "/nodes/sdv_backup_node", *words)
    assert p.returncode == 2 and "192.0.2" not in p.stderr and p.stderr.startswith("sdv_backup_node: ")


# ============================================================ everywhere: the files

def test_the_gear_is_the_feeders(bi):
    """The node and the first path give one gear for one report: every name of the message, by mapping.py."""
    mapping = _load("sdv/rosvss/mapping.py", "_sdv_rosvss_mapping_for_backup")
    text = (PKG / "src" / "sdv_backup_node.cpp").read_text(encoding="utf-8")
    block = text[text.index("backup::Frame frame_of(const GearReport"):]
    block = block[:block.index("\n}")]
    one, back, none = (part for part in re.split(r"gear = -?1;", block))
    for name in set(re.findall(r"GearReport::(\w+)", block)):
        want = 1 if name in one else -1 if "GearReport::%s)" % name in back or "GearReport::%s |" % name in back else 0
        assert mapping.gear_value(name) == want, name
    assert "NONE" in none


def test_the_backup_shares_no_program_with_the_first_path():
    text = (PKG / "src" / "sdv_backup_node.cpp").read_text(encoding="utf-8")
    assert not re.search(r"#include .*(kuksa|grpc|cl_feed|clfeed|drive_core|scene_core)", text)


def test_the_arm64_context_differs_in_the_bases_digest_alone(bi, tmp_path):
    for arch in bi.ARCHES:
        bi.stage(tmp_path / arch, arch)
    files = {a: {p.relative_to(tmp_path / a).as_posix(): p.read_bytes() for p in (tmp_path / a).rglob("*") if p.is_file()} for a in bi.ARCHES}
    assert [k for k in files["amd64"] if files["amd64"][k] != files["arm64"][k]] == ["Dockerfile"] and set(files["amd64"]) == set(files["arm64"])
    was, now = (IMAGES["autoware2"][a]["manifest_digest"].encode() for a in bi.ARCHES)
    assert files["amd64"]["Dockerfile"].count(b"FROM ") >= 1 and files["amd64"]["Dockerfile"].replace(was, now) == files["arm64"]["Dockerfile"]
    assert now in files["arm64"]["Dockerfile"]
