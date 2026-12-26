"""The ROS feeder (sdv/rosvss) on the Orin's architecture: this tree's five modules in the arm64 member of their base image.

One run in a network namespace of its own: a databroker with the planning simulator's catalogue, and one container of the arm64 base with
the feeder and a peer that plays the recorded topics of tests/fixtures/ctl-py/export.jsonl into ROS and reads the databroker. The feeder's
Python packages are the arm64 wheels an application image of this project holds, whose lock has the feeder's versions; nothing is
downloaded and no image is built.

WHEN IT RUNS. In WSL, with Docker, the base and such an application image in the store, and ROSVSS_ARM64=1: under emulation it takes minutes.

What this does NOT show: the feeder's own arm64 image (sdv/rosvss/build_image.py --arch arm64 downloads its wheels), Autoware as the
publisher, the Orin, or any timing.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
IMAGES = json.loads((REPO / "sdv" / "stack" / "images.json").read_text(encoding="utf-8"))
ROS = json.loads((REPO / "sdv" / "aw" / "ros-env.json").read_text(encoding="utf-8"))
APP = "sdv-local/hard-brake-hazard:1.0.0-arm64"
LOCK = REPO / "sdv" / "apps" / "hard-brake-hazard" / "requirements.aarch64.lock"

PEER = r'''
import json, os, signal, subprocess, sys, time
import rclpy
from autoware_vehicle_msgs.msg import GearReport, SteeringReport, VelocityReport
from geometry_msgs.msg import AccelWithCovarianceStamped
from kuksa_client.grpc import VSSClient
feeder = subprocess.Popen([sys.executable, "/app/sdv/rosvss/feeder_node.py", "--run-type", "planning-sim", "--databroker", "127.0.0.1:55555"],
                          stdout=subprocess.PIPE, text=True)
rclpy.init(args=["peer"]); n = rclpy.create_node("peer")
S = "/vehicle/status/"
pub = {S + "velocity_status": n.create_publisher(VelocityReport, S + "velocity_status", 1),
       S + "steering_status": n.create_publisher(SteeringReport, S + "steering_status", 1),
       S + "gear_status": n.create_publisher(GearReport, S + "gear_status", 1),
       "/localization/acceleration": n.create_publisher(AccelWithCovarianceStamped, "/localization/acceleration", 1)}
last = {}
for line in open("/in/topics.jsonl"):
    r = json.loads(line)
    if r.get("topic") in pub: last[r["topic"]] = r["fields"]
def play():
    f = last[S + "velocity_status"]
    pub[S + "velocity_status"].publish(VelocityReport(longitudinal_velocity=f["longitudinal_velocity"], heading_rate=f["heading_rate"]))
    pub[S + "steering_status"].publish(SteeringReport(steering_tire_angle=last[S + "steering_status"]["steering_tire_angle"]))
    pub[S + "gear_status"].publish(GearReport(report=last[S + "gear_status"]["report"]))
    a = last.get("/localization/acceleration")
    if a: m = AccelWithCovarianceStamped(); m.accel.accel.linear.x = a["ax"]; pub["/localization/acceleration"].publish(m)
want = ["Vehicle.Speed", "Vehicle.DualVm.Motion.LongitudinalVelocity", "Vehicle.Powertrain.Transmission.CurrentGear"]
t0, got = time.monotonic(), {}
with VSSClient("127.0.0.1", 55555) as c:
    while time.monotonic() - t0 < 600 and feeder.poll() is None:
        play(); time.sleep(0.2)
        got = {p: (d.value if d is not None else None) for p, d in c.get_current_values(want).items()}
        if all(v is not None for v in got.values()): break
feeder.send_signal(signal.SIGTERM)
out = feeder.communicate(timeout=300)[0]
print("PEER " + json.dumps({"got": got, "last": last, "rc": feeder.returncode, "events": [json.loads(x) for x in out.splitlines()],
                            "machine": os.uname().machine}))
'''


def docker(*args, check=True, timeout=1800):
    p = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout)
    if check and p.returncode != 0:
        raise AssertionError("docker %s: %s" % (args[0], (p.stdout + p.stderr)[-3000:]))
    return p


def test_the_feeder_carries_the_recorded_topics_into_the_databroker_on_arm64(tmp_path):
    if os.environ.get("ROSVSS_ARM64") != "1":
        pytest.skip("the arm64 run is asked for with ROSVSS_ARM64=1")
    if not sys.platform.startswith("linux") or shutil.which("docker") is None:
        pytest.skip("in WSL, with Docker")
    base = "%s@%s" % (IMAGES["autoware"]["repo"], IMAGES["autoware"]["arm64"]["manifest_digest"])
    broker = IMAGES["upstream"]["kuksa-databroker"]
    catalogue = REPO / "sdv-out" / "gen" / "vss-databroker-planning-sim.json"
    for ref in (base, APP):
        if docker("image", "inspect", "--platform", "linux/arm64", ref, check=False).returncode != 0:
            pytest.skip("not in the image store for arm64: " + ref)
    if not catalogue.is_file():
        pytest.skip("no generated catalogue (sdv/vss/generate.py)")
    tmp_path.chmod(0o755)
    name = "sdv-rosvss-arm64-" + uuid.uuid4().hex[:12]
    made = []
    try:
        docker("create", "--name", name + "-pkgs", "--platform", "linux/arm64", APP)
        made.append(name + "-pkgs")
        env = json.loads(docker("inspect", "--format", "{{json .Config.Env}}", name + "-pkgs").stdout)
        assert any(re.match(r"PYTHON_VERSION=3\.12\.", e) for e in env), env
        docker("cp", name + "-pkgs:/usr/local/lib/python3.12/site-packages", str(tmp_path / "pkgs"))
        dists = [d.name[:-len(".dist-info")].rsplit("-", 1) for d in (tmp_path / "pkgs").glob("*.dist-info")]
        have = {re.sub(r"[-_.]+", "-", n).lower(): v for n, v in dists}
        pins = dict(re.findall(r"^([a-z0-9-]+)==(\S+) \\$", LOCK.read_text(encoding="ascii"), re.M))
        assert pins and {k: have.get(k) for k in pins} == pins, "the packages are the lock's"
        (tmp_path / "in").mkdir()
        shutil.copyfile(REPO / "tests" / "fixtures" / "ctl-py" / "export.jsonl", tmp_path / "in" / "topics.jsonl")
        shutil.copyfile(catalogue, tmp_path / "in" / "catalogue.json")
        shutil.copyfile(REPO / "sdv" / "vss" / "drive-state.json", tmp_path / "in" / "drive-state.json")
        (tmp_path / "in" / "dds.xml").write_text(ROS["cyclonedds_single_host"], encoding="utf-8")
        (tmp_path / "in" / "peer.py").write_text(PEER, encoding="utf-8")
        made.append(name)
        docker("run", "-d", "--name", name, "--pull=never", "--network", "none", "-v", "%s:/in:ro" % (tmp_path / "in"),
               "%s@%s" % (broker["repo"], broker["index_digest"]), "--vss", "/in/catalogue.json,/in/drive-state.json",
               "--address", "127.0.0.1", "--insecure")
        made.append(name + "-feeder")
        p = docker("run", "--rm", "--name", name + "-feeder", "--pull=never", "--platform", "linux/arm64", "--network", "container:" + name,
                   "--user", "aw", "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--tmpfs", "/tmp:uid=1000", "-e", "HOME=/tmp",
                   "-e", "ROS_LOG_DIR=/tmp", "-e", "ROS_DOMAIN_ID=%d" % ROS["ros_domain_id"], "-e", "RMW_IMPLEMENTATION=" + ROS["rmw"],
                   "-e", "CYCLONEDDS_URI=file:///in/dds.xml", "-e", "PYTHONPATH=/pkgs", "-e", "PYTHONDONTWRITEBYTECODE=1",
                   "-v", "%s:/in:ro" % (tmp_path / "in"), "-v", "%s:/pkgs:ro" % (tmp_path / "pkgs"),
                   "-v", "%s:/app/sdv/rosvss:ro" % (REPO / "sdv" / "rosvss"), "-v", "%s:/entry.sh:ro" % (REPO / "sdv/aw/aw-entrypoint.sh"),
                   "--entrypoint", "/bin/bash", base, "/entry.sh", "python3", "/in/peer.py", check=False)
        line = next((ln for ln in p.stdout.splitlines() if ln.startswith("PEER ")), None)
        assert p.returncode == 0 and line is not None, (p.returncode, p.stdout[-2000:], p.stderr[-2000:])
    finally:
        for m in made:
            docker("rm", "-f", "-v", m, check=False)
    r = json.loads(line[5:])
    v = r["last"]["/vehicle/status/velocity_status"]["longitudinal_velocity"]
    assert r["machine"] == "aarch64" and r["rc"] == 0, r
    assert r["got"]["Vehicle.Speed"] == pytest.approx(abs(v) * 3.6, rel=1e-6)
    assert r["got"]["Vehicle.DualVm.Motion.LongitudinalVelocity"] == pytest.approx(v, rel=1e-6)
    assert r["got"]["Vehicle.Powertrain.Transmission.CurrentGear"] == 1 and "DRIVE" in r["last"]["/vehicle/status/gear_status"]["report_name"]
    assert r["events"][0]["event"] == "start" and not [e for e in r["events"] if e["event"] in ("refused", "error", "write-failed")]
