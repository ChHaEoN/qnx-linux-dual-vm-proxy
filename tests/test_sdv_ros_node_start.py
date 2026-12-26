"""sdv/scenenode/ros-node-start.sh: the start line of each program that reads the driving stack's topics, on the Orin.

The script runs with a docker that writes its arguments down; they are held to what stack.py gives its own containers.

What this does NOT show: a container, the Orin, or the driving stack beside it.
"""
import importlib.util
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
PKG = REPO / "sdv" / "scenenode"
ROS = json.loads((REPO / "sdv" / "aw" / "ros-env.json").read_text(encoding="utf-8"))


def _load(rel, name):
    spec = importlib.util.spec_from_file_location(name, str(REPO / rel))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


IMAGE = "sha256:" + "5a" * 32


def start(tmp_path, word, *args, look=1, **env):
    """(status, docker's arguments or None, stderr) of ros-node-start.sh with a docker that writes its arguments down, and a pgrep that
    ends with look (None: the real one)."""
    if os.name != "posix":
        pytest.skip("a POSIX shell script")
    d = tmp_path / "bin"
    d.mkdir(exist_ok=True)
    (d / "docker").write_text('#!/bin/sh\nfor a in "$@"; do printf "%s\\0" "$a"; done > "$SAID"\n', encoding="utf-8")
    (d / "docker").chmod(0o755)
    (d / "pgrep").unlink(missing_ok=True)
    if look is not None:
        (d / "pgrep").write_text("#!/bin/sh\nexit %d\n" % look, encoding="utf-8")
        (d / "pgrep").chmod(0o755)
    said = tmp_path / "said"
    if said.exists():
        said.unlink()
    env = dict({"PATH": "%s:%s" % (d, os.environ["PATH"]), "SAID": str(said), "ROS_IMAGE": IMAGE, "SDV_CONTAINER_CPUSET": "3,5"}, **env)
    p = subprocess.run(["sh", str(PKG / "ros-node-start.sh"), word, *args], env={k: v for k, v in env.items() if v is not None},
                       capture_output=True, text=True, timeout=60)
    return p.returncode, said.read_text(encoding="utf-8").split("\0")[:-1] if said.exists() else None, p.stderr


ENDS = {"FEED_BIND": "192.0.2.1", "FEED_TO": "192.0.2.4"}


def test_each_program_is_started_as_the_stacks_containers_are(tmp_path):
    stack = _load("sdv/stack/stack.py", "_sdv_stack_for_ros_node_start")
    node = "/opt/sdv-scenenode/install/sdv_scenenode/lib/sdv_scenenode/"
    for f in ("map", "pack"):
        (tmp_path / f).write_text("x", encoding="utf-8")
    files = {"SCENE_MAP": str(tmp_path / "map"), "SCENE_PACK": str(tmp_path / "pack")}
    sends = ["--bind", ENDS["FEED_BIND"], "--to", ENDS["FEED_TO"]]
    feeder = [stack.FEEDER_PROGRAM, "--run-type", stack.ROS_RUN_TYPE, "--databroker", stack.BROKER]
    for word, args, env, name, want in (
            ("backup", [], ENDS, "sdv-backup-node", [node + "sdv_backup_node", *sends]),
            ("scene", ["--utc-offset-min", "60"], dict(ENDS, **files), "sdv-scene-node",
             [node + "sdv_scene_node", "--map-file", "/sdv-in/map", "--pack", "/sdv-in/pack", *sends, "--utc-offset-min", "60"]),
            ("drive", [], {}, "sdv-drive-node", [node + "sdv_drive_node"]),
            ("feeder", [], {}, stack.FEEDER_CONTAINER, [stack.FEEDER_PYTHON, *feeder])):
        rc, said, err = start(tmp_path, word, *args, **env)
        assert (rc, err) == (0, "") and said is not None, err
        i = said.index(IMAGE)
        head = said[:i]
        assert said[i + 1:] == want and head[:4] == ["run", "--rm", "--name", name]
        flags = " ".join(head)
        assert " ".join(stack.COMMON) in flags and "--cpuset-cpus 3,5" in flags and "--network host" in flags and "--pull never" in flags
        assert head[head.index("--cpus") + 1] == ("1" if word == "feeder" else "0.25")
        assert "--user aw" in flags and "--privileged" not in flags and "-d" not in head
        assert "ROS_DOMAIN_ID=%d" % ROS["ros_domain_id"] in head and "RMW_IMPLEMENTATION=" + ROS["rmw"] in head
        assert "CYCLONEDDS_URI=" + ROS["cyclonedds_single_host"].rstrip("\n") in head


def test_the_backup_does_not_start_beside_the_buss_sender(tmp_path):
    """The cluster follows the one that started first: the real process, by the name the kernel keeps of it."""
    if os.name != "posix":
        pytest.skip("a POSIX shell script")
    other = tmp_path / "sdv-cluster-backup"
    shutil.copy(str(shutil.which("sleep")), str(other))
    p = subprocess.Popen([str(other), "60"])
    try:
        rc, said, err = start(tmp_path, "backup", look=None, **ENDS)
        assert (rc, said) == (2, None) and "sdv-cluster-backup runs" in err
        assert start(tmp_path, "drive", look=None)[0] == 0
    finally:
        p.kill()
        p.wait()
    rc, said, err = start(tmp_path, "backup", look=3, **ENDS)
    assert (rc, said) == (2, None) and "cannot be looked at" in err


def test_the_feeders_token_is_mounted_as_the_stack_mounts_it(tmp_path):
    va = _load("sdv/vssauth/vss_auth.py", "_sdv_vss_auth_for_ros_node_start")
    for f in (tmp_path / "ros-vss-feeder" / "token", tmp_path / "bin" / "token_run.py"):
        f.parent.mkdir(exist_ok=True)
        f.write_text("x", encoding="utf-8")
    rc, said, err = start(tmp_path, "feeder", SDV_VSS_AUTH=str(tmp_path))
    assert rc == 0 and said is not None, err
    want = va.client_args([IMAGE, "PY", "PROG"], IMAGE, "ros-vss-feeder", tmp_path, python="PY")
    i, k = said.index(IMAGE), want.index(IMAGE)
    assert said[i + 2] == want[k + 2] == va.IN_LAUNCHER
    assert set(want[:k]) <= set(said[:i])
    (tmp_path / "ros-vss-feeder" / "token").write_text("", encoding="utf-8")
    rc, said, err = start(tmp_path, "feeder", SDV_VSS_AUTH=str(tmp_path))
    assert (rc, said) == (2, None) and str(tmp_path) not in err


@pytest.mark.parametrize("word, env, names", [
    ("other", {}, "backup, scene, drive or feeder"), ("backup", dict(ENDS, ROS_IMAGE=None), "ROS_IMAGE"),
    ("backup", dict(ENDS, ROS_IMAGE="sdv-scenenode:local"), "ROS_IMAGE"), ("backup", dict(ENDS, ROS_IMAGE="sha256:5a"), "ROS_IMAGE"),
    ("backup", {"FEED_BIND": "192.0.2.1"}, "FEED_TO"), ("scene", ENDS, "SCENE_MAP"),
    ("drive", {"SDV_CONTAINER_CPUSET": None}, "SDV_CONTAINER_CPUSET"),
    ("drive", {"SDV_CONTAINER_CPUSET": "3,4"}, "CPU 4"), ("drive", {"SDV_CONTAINER_CPUSET": "3-5"}, "SDV_CONTAINER_CPUSET"),
    ("drive", {"SDV_CONTAINER_CPUSET": "3,3"}, "twice"), ("drive", {"SDV_CONTAINER_CPUSET": ""}, "empty")])
def test_a_start_that_misses_something_names_it_and_starts_nothing(tmp_path, word, env, names):
    rc, said, err = start(tmp_path, word, **env)
    assert (rc, said) == (2, None) and names in err and "192.0.2" not in err
