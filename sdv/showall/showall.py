#!/usr/bin/env python3
"""showall.py -- the whole vehicle software on this PC from a recorded drive, on one page (sdv/showall).

Standard library only; Linux only (WSL Ubuntu-24.04), run as the login that may use Docker:

    python3 sdv/showall/showall.py up --consent [--recording DIR] [--port P] [--no-update]
                                                           without --consent nobody was asked: no drive data reaches the twin
    python3 sdv/showall/showall.py consent give|withdraw   the user's word, while it runs
    python3 sdv/showall/showall.py check [--wait S]        every tile, live or missing with the reason; exit 1 when one is missing
    python3 sdv/showall/showall.py ask 1.0.0|1.1.0|2.0.0   the twin asks the vehicle for that version of the hazard app
    python3 sdv/showall/showall.py ask-setting NAME VALUE [--cockpit-then VALUE] [--driving]     the twin asks for a cockpit setting
    python3 sdv/showall/showall.py cockpit NAME VALUE      somebody in the car changes that setting (in the stand-in)
                                                           NAME VALUE: distance km|miles, temperature 17.5 to 32.5 in steps of 0.5
    python3 sdv/showall/showall.py down                    stop and remove everything `up` made, then say what is left

UP. One recorded drive is played in a loop on vcan0, and the parts run as they are, each by its own command:

    vcan0 -> sdv/stack (databroker, CAN provider, mock provider, recorder, witness, twin connector)
          -> sdv/cluster/feed.py -> cluster-pc (the cluster program, a display in memory)
          -> sdv/aaos (the vehicle bridge, the cockpit agent, the app's status) -> standin_adb.py
          -> sdv/cluster/feed.py -> vehicle-view's core -> sdv/display's service
          -> the connector -> a local MQTT broker -> twin_local.py -> sdv/cloud/twin_view.py
    twin_local.py's desired version -> the connector -> sdv/ota/ota_lite.py -> the hazard app's container
    sdv/sim/onedrive.py's made-up drive state of the same recording -> sdv-drive-state -> the databroker
    sdv/sim/onedrive.py's made-up street and cars -> sdv-scene-send -> cluster-scene-pc, whose picture the page puts under cluster-pc's
    twin_local.py's wish for a setting -> the connector -> the cockpit agent (--downlink apply) -> standin_adb.py,
          and the agent's decision -> the connector -> the wish cleared in the twin

After the drive has played once the twin asks for version 2.0.0 in place of 1.0.0 (--no-update: it does not).

ASK-SETTING. The agent takes a setting only while the car stands, by the databroker's fresh speed and gear. So the
command parks the car: it stops the replay, plays the recording's still end over and over, waits until the databroker says
that the car stands, lets the twin ask, waits for the agent's decision, starts the replay from its beginning however it
ended, and waits until the twin's wish is cleared. The bridge runs all the time, and the rule itself is as it is on the
vehicle. With --driving the car is not parked, and the wish is refused if it drives at that moment.
--cockpit-then VALUE changes the same setting in the car right after the
twin wrote its wish: the agent must then leave the car's value. Exit 0 when it ended as it must.

Everything `up` makes lies in WORK (~/.cache/sdv-showall) and /dev/shm/sdv-showall, in containers and one internal
network that `down` knows by one label, which each of them gets as it is made, and in processes it wrote down with
their start times. Refused before anything starts: a stack, an updater's app, a tap or a showall that is there already
(another run's), a port in use, a missing tool, venv, recording, recorder source, image or generated file. `up` itself
downloads nothing, and a `docker pull` of the stack's is answered from the local store or fails. One thing may be
fetched: the stack builds its two local images, and where Docker's build cache does not hold them, those builds get
their locked Python packages (pinned by hash) from the package index. Every listener is on 127.0.0.1; the broker has
no published port. No unit is installed and no root is asked for, but for vcan0 when it is not there (the stack's own
step).

Does not demonstrate: any board, QNX, Android, AWS, a network between machines, a signed release, or any timing.
"""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import json
import os
import shutil
import signal
import socket
import stat
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence

HERE = Path(__file__).resolve().parent
SDV = HERE.parent
REPO = SDV.parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
if str(HERE.parent / "vehicle") not in sys.path:
    sys.path.append(str(HERE.parent / "vehicle"))

import page_server as ps  # noqa: E402
import owner  # noqa: E402
import ports  # noqa: E402
import standin_adb  # noqa: E402
import twin_local as tl  # noqa: E402

WORK = Path("~/.cache/sdv-showall").expanduser()
SHM = Path("/dev/shm/sdv-showall")
SIM_PY = Path("~/sdv-sim-venv/bin/python").expanduser()
CACHE = Path(os.environ.get("SDV_CACHE", "~/sdv-cache")).expanduser()          # as stack.py's
WHEELS = CACHE / "app-wheels"
CPP_CACHE = Path(os.environ.get("SDVCPP_CACHE", "~/.cache/sdvcpp")).expanduser() / "amd64"          # as sdv/cpp/build_image.py's
RECORDING = Path("~/sdv-recordings/20261211-sigsim-1-ota5stop").expanduser()
RECORDER_SRC = CACHE / "csv-recorder-0.4.6" / "recorder.py"
GEN = REPO / "sdv-out" / "gen" / "manifest.json"
IMAGES = SDV / "stack" / "images.json"
LABEL = "sdv.showall"
NET, BROKER = "sdv-showall-net", "sdv-showall-broker"
SUBNET, ADDRESS = "203.0.113.0/29", "203.0.113.2"          # documentation addresses (RFC 5737), on the internal network only
PAGE_PORT = 8090
FEED_PORT, BACKUP_PORT, SCENE_PORT, VIEW_FEED_PORT = 7190, 7193, 7194, 7290
LAYER = tuple(Path("/dev/shm") / n for n in ("cl-scene-layout", "cl-scene-beat", "cl-scene-speed"))       # sdv/cluster/cl_layer.h's words
STACK_PORTS = (55555, 50053)
SERIAL_BRIDGE, SERIAL_AGENT = "emulator-5554", "127.0.0.1:6520"          # the stand-in's names: nothing listens there
FIRST, SECOND = "1.0.0", "2.0.0"
SPEED_WAIT_S = 60.0        # design: from the drive's start to its first speed, the CAN provider's own start among it
APP_TAGS = {"1.0.0": "sdv-local/hard-brake-hazard:1.0.0", "1.1.0": "sdv-drill/hard-brake-hazard:1.1.0",
            "1.2.0": "sdv-drill/hard-brake-hazard:1.2.0", "2.0.0": "sdv-drill/hard-brake-hazard:2.0.0"}
BRIDGE_TAG = "sdv-local/vss-claim-bridge:0.1.0"
COMMON = ["--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--log-opt", "max-size=10m", "--memory", "256m", "--memory-swap", "256m"]
FRAME_EVERY = 3            # design: one of so many of the cluster's posted frames is written
STREET_SIZE = "1280x720"   # design: the CPU draws the street, so it is smaller than the cluster's frame; the page scales it up
STREET_THREADS = "4"       # design: what Mesa's software renderer may use
GAP_S = 0.1                # design: between two plays, a frame's spacing
PLAYS = 40                 # design: the plays of one start of the player
STOP_S = 45.0              # design: what a part gets to end after SIGTERM
STAND_S = 60.0             # design: how long the bridge may take to say that the parked car stands
SPEED_ID = "100#"          # slice.dbc: SliceDynamics; its first two bytes are the speed
PARK_PLAYS = 1000          # design: over DECIDE_S by far
DECIDE_S = 300.0           # design: from the twin's wish to the agent's decision; the connector's window for shadow messages is as long
CLEAR_S = 420.0            # design: from the decision to the wish cleared: that window and the connector's minute between two reports
DOCKER_SHIM = """#!/bin/bash
# showall's docker: a pull is answered from the local store only, and every container and network it makes carries showall's label
if [ "${1:-}" = pull ]; then
	ref="${@: -1}"
	"%(docker)s" image inspect "$ref" > /dev/null 2>&1 && exit 0
	echo "showall: $ref is not in the local store, and nothing is pulled" >&2
	exit 1
fi
if [ "${1:-}" = run ]; then
	shift
	set -- run --label %(label)s=1 "$@"
elif [ "${1:-} ${2:-}" = "network create" ]; then
	shift 2
	set -- network create --label %(label)s=1 "$@"
fi
exec "%(docker)s" "$@"
"""


class ShowError(Exception):
    """up cannot go on: the message says why."""


def say(text: str) -> None:
    print("showall: " + text, flush=True)


def docker(*args: str, check: bool = True, timeout: float = 300) -> str:
    p = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout, check=False)
    if check and p.returncode != 0:
        raise ShowError("docker %s: %s" % (args[0], (p.stderr or p.stdout).strip()[-400:]))
    return p.stdout.strip() if p.returncode == 0 else ""


def step(name: str, argv: Sequence[Any], env: Optional[Dict[str, str]] = None, timeout: float = 1200) -> None:
    """Run argv to its end, its output in WORK/log/NAME.log; ShowError with the log's end when it fails."""
    say(name)
    log = WORK / "log" / (name.partition(" ")[0].strip(":") + ".log")
    with open(log, "ab") as f:
        p = subprocess.run([str(a) for a in argv], stdin=subprocess.DEVNULL, stdout=f, stderr=subprocess.STDOUT, env=env, cwd=str(REPO),
                           timeout=timeout, check=False)
    if p.returncode != 0:
        raise ShowError("%s: exit %d\n%s" % (name, p.returncode, log.read_text(encoding="utf-8", errors="replace")[-1500:]))


def connector_runs() -> None:
    """ShowError with the stack's own word when it came up without its connector: a standing stack does, and nobody starts one later here."""
    if docker("ps", "-q", "--filter", "name=^/sdv-stack-connector$"):
        return
    log = (WORK / "log" / "stack.log").read_text(encoding="utf-8", errors="replace").splitlines()
    raise ShowError("stack: " + next((w for w in reversed(log) if "without the connector" in w), "the connector does not run"))


@contextlib.contextmanager
def locked(name: str, wait: bool = True) -> Iterator[None]:
    """WORK/NAME held by this process alone; ShowError when another holds it and `wait` is False, or when WORK is gone."""
    try:
        f = open(WORK / name, "a", encoding="ascii")
    except FileNotFoundError:
        raise ShowError("no showall runs") from None
    with f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except BlockingIOError:
            raise ShowError("another ask-setting is under way") from None
        yield


def going_down() -> bool:
    return not WORK.exists() or (WORK / "down").exists()


def start(name: str, argv: Sequence[Any], env: Optional[Dict[str, str]] = None) -> None:
    """Start argv in a session of its own and write down its pid and start time, so that down stops this one only; nothing is
    started once `down` has begun."""
    with locked("procs.lock"):
        if going_down():
            raise ShowError("showall is being taken down: %s is not started" % name)
        with open(WORK / "log" / (name + ".log"), "ab") as f:
            p = subprocess.Popen([str(a) for a in argv], stdin=subprocess.DEVNULL, stdout=f, stderr=subprocess.STDOUT,
                                 env=dict(env or os.environ, PYTHONDONTWRITEBYTECODE="1"), cwd=str(REPO), start_new_session=True)
        procs = ps.read_json(WORK / "procs.json", {})
        procs[name] = {"pid": p.pid, "start": ps.start_time(p.pid)}
        tl.write_json(WORK / "procs.json", procs)


# --- before anything starts --------------------------------------------------------------------------------------------

def port_free(port: int, kind: int) -> bool:
    if kind == socket.SOCK_STREAM:
        return ports.free(port, say)
    with socket.socket(socket.AF_INET, kind) as s:
        try:
            s.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def ports_of(page: int) -> Dict[str, int]:
    return {"page": page, "display": page + 1}


def span_s(log: Path) -> float:
    """The seconds a candump log spans, from its first and last stamps."""
    lines = [ln for ln in log.read_text(encoding="ascii").splitlines() if ln.startswith("(")]
    return float(lines[-1][1:].partition(")")[0]) - float(lines[0][1:].partition(")")[0])


def others_there() -> List[str]:
    """Another run's stack, updater's app or tap. `stack.py up` removes every stack container it finds, whose ever it is, so this is
    asked twice: before anything starts, and right before that step."""
    return ["%s is there already: it is not this run's to stop" % what for flt, what in (("label=sdv.stack.run", "a stack"),
            ("label=sdv.ota.app", "an updater's app"), ("name=^sdv-aaos-tap$", "a vehicle bridge's tap"),
            ("name=^sdv-aaos-motion$", "a cockpit agent's subscriber")) if docker("ps", "-aq", "--filter", flt)]


def layer_users(word: Path) -> Optional[List[str]]:
    """The processes that hold one of the cluster's two words, by name and number; None when that cannot be told: another login's
    file, or one that others may open. A file of mode 0600 is opened by this login and by root alone. A holder that /proc does not show to this
    login (root's, or a process of this login that may not be dumped) is not seen and counts as none; no program of this repository runs so."""
    s = word.lstat()
    if s.st_uid != os.getuid() or not stat.S_ISREG(s.st_mode) or s.st_mode & 0o077:
        return None
    at, out = "%02x:%02x %d" % (os.major(s.st_dev), os.minor(s.st_dev), s.st_ino), []
    for p in Path("/proc").glob("[0-9]*"):
        try:
            held = any(ln.split(None, 5)[3:5] == at.split() for ln in (p / "maps").read_text(errors="replace").splitlines())
            for f in () if held else (p / "fd").iterdir():
                with contextlib.suppress(OSError):          # one closed since the list was read
                    held = held or os.path.samestat(f.stat(), s)
            if held:
                out.append("%s (%s)" % ((p / "comm").read_text(errors="replace").strip(), p.name))
        except OSError:                                     # it has ended, or is another login's
            continue
    return out


def layer_refusals() -> List[str]:
    """What keeps this run from the two words. One that nobody holds was left by a cluster that has ended: up removes it."""
    out = []
    for word in LAYER:
        try:
            users = layer_users(word)
        except FileNotFoundError:
            continue
        if users is None:
            out.append("%s is there already, and whose it is cannot be told from here: a cluster and its street share it, and this run's would "
                       "join them. Its owner can remove it once no cluster runs" % word)
        elif users:
            out.append("%s is there already, held by %s: a cluster and its street share it, and this run's would join them. End these first"
                       % (word, ", ".join(users)))
    return out


def refusals(recording: Path, page: int) -> List[str]:
    """Why up cannot start, all of it at once; [] when it can."""
    out = []
    if sys.platform != "linux" or os.geteuid() == 0:
        return ["it runs on Linux as an ordinary login"]
    if WORK.exists() or SHM.exists():
        out.append("a showall is there already: `showall.py down` first")
    out += ["%s is not on PATH" % t for t in ("docker", "openssl", "gcc", "make") if shutil.which(t) is None]
    for path, what in ((SIM_PY, "the sim venv"), (WHEELS, "the kuksa client's wheels"), (GEN, "sdv-out (sdv/vss/generate.py)"),
                       (recording / "sigsim.log", "the recording's sigsim.log"),
                       (RECORDER_SRC, "the recorder's source in the stack's cache (sdv/stack/stack.py prepare)")):
        if not path.exists():
            out.append("%s is missing" % what)
    out += layer_refusals()
    if shutil.which("docker") is None:
        return out
    out += others_there()
    if docker("ps", "-aq", "--filter", "label=" + LABEL):
        out.append("a showall's container is there already: it is not this run's to stop")
    pins = json.loads(IMAGES.read_text(encoding="utf-8"))
    for ref in [*APP_TAGS.values(), BRIDGE_TAG, pins["connector"]["amd64"]["id"], broker_ref(pins)]:
        if not docker("image", "inspect", "-f", "{{.Id}}", ref, check=False):
            out.append("the image %s is not in the local store" % ref.rpartition("/")[2])
    tcp = [*STACK_PORTS, *ports_of(page).values()]
    out += ["TCP port %d is in use" % p for p in tcp if not port_free(p, socket.SOCK_STREAM)]
    out += ["UDP port %d is in use" % p for p in (FEED_PORT, BACKUP_PORT, SCENE_PORT, VIEW_FEED_PORT) if not port_free(p, socket.SOCK_DGRAM)]
    return out


def broker_ref(pins: Dict[str, Any]) -> str:
    pin = pins["test_only"]["eclipse-mosquitto"]
    return "%s@%s" % (pin["repo"], pin["index_digest"])


# --- the twin's side ---------------------------------------------------------------------------------------------------

def make_pki(d: Path) -> None:
    """A throwaway CA and the broker's, the vehicle's and the cloud side's certificates: two days, this run's only."""
    def leaf(name: str, cn: str, ext: str) -> None:
        (d / (name + ".ext")).write_text(ext + "\n", encoding="ascii")
        step("certificates", ["openssl", "req", "-new", "-newkey", "rsa:2048", "-nodes", "-keyout", d / (name + ".key"), "-subj", "/CN=" + cn,
                              "-out", d / (name + ".csr")])
        step("certificates", ["openssl", "x509", "-req", "-in", d / (name + ".csr"), "-CA", d / "ca.crt", "-CAkey", d / "ca.key", "-CAcreateserial",
                              "-out", d / (name + ".crt"), "-days", "2", "-extfile", d / (name + ".ext")])
    step("certificates", ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", d / "ca.key", "-out", d / "ca.crt", "-subj",
                          "/CN=sdv-showall-ca", "-days", "2", "-addext", "basicConstraints=critical,CA:TRUE", "-addext",
                          "keyUsage=critical,keyCertSign,cRLSign"])
    leaf("server", "broker.test", "subjectAltName=DNS:broker.test,DNS:localhost,IP:%s\nextendedKeyUsage=serverAuth" % ADDRESS)
    leaf("device", tl.THING, "extendedKeyUsage=clientAuth")
    leaf("observer", "observer", "extendedKeyUsage=clientAuth")


def broker_files() -> Dict[str, str]:
    """mosquitto's configuration and its ACL: the vehicle may use its own topics (sdv/connector/topics.py) and no other."""
    shadow = tl.SHADOW
    write = [tl.TELEMETRY, shadow + "vss/update", shadow + "config/update", shadow + "config/get"]
    read = [shadow + t for t in ("config/get/accepted", "config/get/rejected", "config/update/delta", "config/update/rejected",
        "vss/update/rejected")]
    return {"mosquitto.conf": "\n".join([
        "persistence false", "log_dest stdout", "listener 8883", "cafile /certs/ca.crt", "certfile /certs/server.crt", "keyfile /certs/server.key",
        "require_certificate true", "use_identity_as_username true", "allow_anonymous false", "acl_file /conf/acl", "max_packet_size 131072"]) + "\n",
        "acl": "\n".join(["user observer", "topic readwrite $aws/#", "", "user " + tl.THING] + ["topic write " + t for t in write]
                         + ["topic read " + t for t in read]) + "\n"}


def start_broker(pins: Dict[str, Any]) -> None:
    certs, conf, device = WORK / "certs", WORK / "broker", WORK / "device"
    make_pki(certs)
    for name, text in broker_files().items():
        (conf / name).write_text(text, encoding="ascii")
        (conf / name).chmod(0o600)
    for src, dst in (("device.key", "device.key"), ("device.crt", "device.crt"), ("ca.crt", "ca.pem")):
        shutil.copyfile(certs / src, device / dst)
    (device / "device.key").chmod(0o600)
    (WORK / "ca.json").write_text(json.dumps({"sha256": hashlib.sha256((device / "ca.pem").read_bytes()).hexdigest()}) + "\n", encoding="ascii")
    (device / "connector.env").write_text("SDV_TWIN_ENDPOINT=%s\nSDV_TWIN_THING=%s\nSDV_TWIN_RULE=%s\n" % (ADDRESS, tl.THING, tl.RULE),
        encoding="ascii")
    say("the local MQTT broker")
    docker("network", "create", "--internal", "--subnet", SUBNET, "--label", LABEL + "=1", NET)
    docker("run", "-d", "--pull", "never", "--name", BROKER, "--label", LABEL + "=1", *COMMON, "--read-only", "--user", "%d:%d" % (os.getuid(),
           os.getgid()), "--network", NET, "--ip", ADDRESS, "-v", "%s:/certs:ro" % certs, "-v", "%s:/conf:ro" % conf, broker_ref(pins),
           "/usr/sbin/mosquitto", "-c", "/conf/mosquitto.conf")


def desired(config_digest: str) -> Dict[str, Any]:
    return {"rate_hz": 10, "image_id": config_digest}


# --- the vehicle's side ------------------------------------------------------------------------------------------------

def store_ids(out: Path) -> Dict[str, str]:
    """The updater's images as sdv/drill/build_drill.py's store IDs file, from the local tags; {config digest: version}."""
    code = ("import json, sys; sys.path.insert(0, %r); import stack; "
            "print(json.dumps([stack.saved_config_digest(i) for i in sys.argv[1:]]))" % str(SDV / "stack"))
    names = [*APP_TAGS, "bridge"]
    ids = [docker("image", "inspect", "-f", "{{.Id}}", t) for t in [*APP_TAGS.values(), BRIDGE_TAG]]
    p = subprocess.run([str(SIM_PY), "-B", "-c", code, *ids], capture_output=True, text=True, timeout=900, check=False)
    if p.returncode != 0:
        raise ShowError("the images' config digests: %s" % p.stderr.strip()[-400:])
    pairs = {n: {"store_id": i, "config_digest": d} for n, i, d in zip(names, ids, json.loads(p.stdout.splitlines()[-1]))}
    bridge = pairs.pop("bridge")
    tl.write_json(out, {"format": 1, "about": "showall.py, from the local tags", "arch": "amd64", "images": pairs, "bridge": bridge})
    return {v["config_digest"]: k for k, v in pairs.items()}


def cpp_binary(name: str) -> Optional[Path]:
    """The built program of images.json's pin, when the C++ cache holds it."""
    pin = json.loads(IMAGES.read_text(encoding="utf-8")).get("cppbuild", {}).get("binaries", {})
    entry = pin.get("amd64", pin).get(name)
    path = CPP_CACHE / name / entry["sources_sha256"] / name if entry else None
    return path if path is not None and path.is_file() else None


def cockpit_state() -> Dict[str, Any]:
    """The stand-in's first state: every property the bridge and the agent know, each at a value their tables allow."""
    sys.path.insert(0, str(SDV / "aaos"))
    import cockpit_table as ct
    import vhal_map as vm
    settings: Dict[str, Any] = {}
    for e in ct.ENTRIES:
        temp = e.kind == "temp"
        prop = settings.setdefault("0x%08x" % e.prop_id, {"type": "FLOAT" if temp else "INT32", "areas": {}})
        prop["areas"][str(e.area)] = 21.5 if temp else (e.allowed[0] if e.allowed else 1)
    rows = {}
    for r in vm.ROWS:
        first = 0.0 if r.vhal_type == "FLOAT" else 4 if "GEAR" in r.name else 0          # 4: GEAR_PARK
        rows["0x%08x" % r.prop_id] = {"type": r.vhal_type, "areas": {"0": first}}
    return standin_adb.initial_state(settings, rows, str(uuid.uuid4()))


def make_drive(log: Path) -> bool:
    """onedrive.py's files of the recording in WORK/drive; False, said, when it makes none."""
    try:
        step("drive: a made-up drive state and street from the same recording", [sys.executable, SDV / "sim" / "onedrive.py", "make", "--log",
             log, "--out", WORK / "drive"])
    except ShowError as exc:
        say("the screens show no driving mode and no street: %s" % exc)
        return False
    if cpp_binary("sdv-drive-state") is None:
        say("the screens show no driving mode: sdv-drive-state is not built")
    return True


def drive_pack() -> Path:
    return WORK / "drive" / str(json.loads((WORK / "drive" / "drive.json").read_text(encoding="utf-8"))["pack"])


def make_street() -> bool:
    """The street's program built; False, said, when the street cannot be shown. The headers and libraries of EGL and OpenGL ES
    are where the scene's tests look for them (tests/test_sdv_cluster_scene.py)."""
    try:
        if cpp_binary("sdv-scene-send") is None:
            raise ShowError("sdv-scene-send is not built")
        step("street-build", ["make", "-s", "-f", SDV / "cluster" / "scene" / "Makefile", "cluster-scene-pc", "OUT=%s" % (WORK / "cluster"),
             "GL_CFLAGS=" + os.environ.get("SDV_SCENE_GL_CFLAGS", ""), "GL_LIBS=" + os.environ.get("SDV_SCENE_GL_LIBS", "-lEGL -lGLESv2")])
    except ShowError as exc:
        say("the cluster shows no street: %s" % exc)
        return False
    return True


def own_env() -> Dict[str, str]:
    """The environment of the parts that use Docker: none of the caller's SDV_ settings, and DOCKER_SHIM first on PATH."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("SDV_")}
    return dict(env, PATH="%s:%s" % (WORK / "bin", env.get("PATH", "")), PYTHONDONTWRITEBYTECODE="1")


def start_bridge() -> None:
    start("bridge", [sys.executable, HERE / "showall.py", "_again", sys.executable, SDV / "aaos" / "vhal_launch.py", "--beside", "demo",
                     "--serial", SERIAL_BRIDGE, "--adb", WORK / "bin" / "adb"], own_env())


def start_player() -> None:
    start("player", [sys.executable, HERE / "showall.py", "_play"])


def consent(words: str) -> None:
    """The user's word for every purpose, for this demonstration: sdv/vehicle/owner.py writes the record, the connector and the
    witness follow it at once. After a withdrawal the recorder is stopped here and what the run kept is deleted; a recorder
    starts with `up` alone."""
    owner.change(WORK / "consent", owner.consent.GIVEN if words == "give" else owner.consent.WITHDRAWN, owner.consent.PURPOSES)
    stack_run = ps.read_json(WORK / "run.json", {}).get("stack_run")
    if words == "give" or not stack_run:
        return
    for found in docker("ps", "-a", "--filter", "name=^sdv-stack-recorder$", "--format", "{{.ID}}").split():
        docker("stop", "-t", "3", found)
    why = owner.forget_drive([Path(stack_run) / "up"])
    if why:
        raise ShowError(why)


def up(recording: Path, page: int, update: bool, given: bool = False) -> None:
    why = refusals(recording, page)
    if why:
        raise ShowError("refused, nothing started:\n  " + "\n  ".join(why))
    for word in LAYER:
        if word.exists():
            say("%s was left by a cluster that has ended, and no process holds it: it is removed" % word)
            word.unlink(missing_ok=True)
    pins = json.loads(IMAGES.read_text(encoding="utf-8"))
    WORK.mkdir(parents=True, mode=0o700)
    SHM.mkdir(mode=0o700)
    for d in ("log", "bin", "certs", "broker", "device", "runs", "state", "display", "cluster", "carstate", "cockpit/state", "cockpit/report",
              "cockpit/desired",
              "twin/in", "twin/state", "ota/state", "ota/spool", "ota/status", "ota/runtime", "ota/docker"):
        (WORK / d).mkdir(parents=True, mode=0o700)
    run: Dict[str, Any] = {"broker": BROKER, "ports": ports_of(page), "frames": str(SHM), "cockpit_report": "report.json", "update": update,
                           "stack_run": "", "versions": {}, "street": False,
                           "vcan_made": not Path("/sys/class/net/vcan0").exists()}
    tl.write_json(WORK / "run.json", run)

    owner.make_dir(WORK / "consent")
    if given:
        consent("give")
    else:
        say("nobody was asked for a consent: no drive data goes to the twin and none is recorded (`showall.py consent give` gives it)")
    py = WORK / "venv" / "bin" / "python"
    step("venv", [sys.executable, "-m", "venv", WORK / "venv"])
    step("venv: the kuksa client, from the local wheels", [py, "-m", "pip", "install", "--no-index", "--find-links", WHEELS, "--require-hashes",
         "--no-deps", "--only-binary=:all:", "-r", SDV / "apps" / "hard-brake-hazard" / "requirements.lock"])
    step("cluster-build", ["make", "-s", "-C", SDV / "cluster", "cluster-pc", "OUT=%s" % (WORK / "cluster")])
    start_broker(pins)

    guard = WORK / "bin" / "docker"
    guard.write_text(DOCKER_SHIM % {"docker": shutil.which("docker"), "label": LABEL}, encoding="ascii")
    guard.chmod(0o755)
    env = own_env()
    env.update(SDV_HOST_ROLE="pc", SDV_RECORDING=str(recording), SDV_CONSENT_DIR=str(WORK / "consent"),
               SDV_RUNS=str(WORK / "runs"), SDV_STATE=str(WORK / "state"), SDV_CONNECTOR_IMAGE=pins["connector"]["amd64"]["id"],
               SDV_DEVICE_DIR=str(WORK / "device"), SDV_SPOOL_DIR=str(WORK / "ota" / "spool"), SDV_STATUS_DIR=str(WORK / "ota" / "status"),
               SDV_COCKPIT_REPORT_DIR=str(WORK / "cockpit" / "report"), SDV_COCKPIT_DESIRED_DIR=str(WORK / "cockpit" / "desired"),
               SDV_COCKPIT_DOWNLINK="1", SDV_CA_PIN=str(WORK / "ca.json"))
    there = others_there()
    if there:
        raise ShowError("another run came up meanwhile, so the stack is not started:\n  " + "\n  ".join(there))
    # the twin first, as a cloud is there before a car: a connector whose first gets nobody answers hands on no setting
    tl.write_json(WORK / "twin" / "state" / "literals.json", {"v": 1, "literals": {"thing": [tl.THING]}})
    start("twin", [sys.executable, HERE / "twin_local.py", WORK])
    step("stack", [SIM_PY, SDV / "stack" / "stack.py", "up", "--feed", "vcan", "--app", "external", "--standing", "--connector", "--name",
                   "showall"], env)
    connector_runs()
    (stack_run,) = (WORK / "runs").glob("*-showall")
    run["stack_run"] = str(stack_run)
    keeper = cpp_binary("sdv-stack-keeper")
    if keeper is None:
        say("a databroker that ends stays away: sdv-stack-keeper is not built")
    else:
        start("keeper", [keeper, "--run", stack_run.name + "/up", "--databroker", "127.0.0.1:%d" % STACK_PORTS[0], "--can", "vcan0"])
    run["versions"] = store_ids(WORK / "ota" / "store-ids.json")
    tl.write_json(WORK / "run.json", run)
    step("ota-manifest", [py, SDV / "drill" / "drill.py", "manifest", "--host-role", "pc", "--arch", "amd64", "--transport", "local-build",
        "--stack-run",
         stack_run, "--store-ids", WORK / "ota" / "store-ids.json", "--out", WORK / "ota" / "manifest.json", "--recording", recording], env)

    say("the parts")
    digest_of = {v: k for k, v in run["versions"].items()}
    tl.write_json(WORK / "cockpit" / "vhal.json", cockpit_state())
    adb = WORK / "bin" / "adb"
    adb.write_text("#!/bin/sh\n%s=%s exec %s -B %s \"$@\"\n" % (standin_adb.STATE_ENV, WORK / "cockpit" / "vhal.json", sys.executable,
                   HERE / "standin_adb.py"), encoding="utf-8")
    adb.chmod(0o755)
    broker_feed = [py, SDV / "cluster" / "feed.py", "broker", "--feed", "v2", "--bind", "127.0.0.1", "--to", "127.0.0.1", "--port"]
    start("updater", [py, SDV / "ota" / "ota_lite.py", "run", "--manifest", WORK / "ota" / "manifest.json", "--host-role", "pc", "--arch", "amd64",
                      "--state", WORK / "ota" / "state", "--spool-dir", WORK / "ota" / "spool", "--status-dir", WORK / "ota" / "status",
                      "--runtime-dir",
                      WORK / "ota" / "runtime", "--docker-config", WORK / "ota" / "docker", "--lock", WORK / "ota" / "scenario.lock"], env)
    run["street"] = make_drive(stack_run / "in" / "sigsim.log") and make_street()
    tl.write_json(WORK / "run.json", run)
    start("cluster", [WORK / "cluster" / "cluster-pc", SHM, FRAME_EVERY, 999999999, "--renderer", "v2", "--clock",
                      *(["--scene", "gpu"] if run["street"] else [])])
    if run["street"]:
        start("street", [WORK / "cluster" / "cluster-scene-pc", "--bind", "127.0.0.1", "--pack", drive_pack(), "--size", STREET_SIZE, "--software"],
              dict(os.environ, SCENE_PC_SHOT=str(SHM / ps.STREET_FILE), LP_NUM_THREADS=STREET_THREADS))
    start("feed-cluster", [*broker_feed, FEED_PORT, "--drive-state"])
    start("view-feed", [sys.executable, HERE / "view_feed.py", VIEW_FEED_PORT, WORK / "display"])
    start("feed-view", [*broker_feed, VIEW_FEED_PORT, "--drive-state"])
    start("display", [sys.executable, SDV / "display" / "server.py", "--bind", "127.0.0.1", "--port", run["ports"]["display"], "--file",
                      WORK / "display" / "telemetry.json", "--frame-origin", "http://127.0.0.1:%d" % page, "--frame-origin",
                      "http://localhost:%d" % page])
    car = cpp_binary("sdv-car-state")
    if car is not None:
        step("car-state", [car, "init", "--state-dir", WORK / "carstate"])
        start("car-state", [car, "run", "--state-dir", WORK / "carstate", "--simulate", "range,temp"])
    else:
        say("sdv-car-state is not built: the cluster shows no odometer, range or temperature")
    start_bridge()
    start("agent", [sys.executable, SDV / "aaos" / "cockpit_agent.py", "--serial", SERIAL_AGENT, "--state-dir", WORK / "cockpit" / "state",
                    "--report-dir", WORK / "cockpit" / "report", "--adb", adb, "--downlink", "apply", "--desired-dir",
                    WORK / "cockpit" / "desired"], own_env())
    start("tell", [sys.executable, HERE / "showall.py", "_tell"])
    start_player()
    start("page", [sys.executable, HERE / "page_server.py", WORK])
    first_request(digest_of[FIRST])
    say("open http://127.0.0.1:%d/ (`showall.py check --wait 300` says when every tile is live)" % page)


# --- the small loops up starts --------------------------------------------------------------------------------------

def looped(log: str, plays: int) -> str:
    """A candump log as `plays` copies of itself one after the other, GAP_S apart, so that a loop has no pause of a start."""
    frames = [(float(ln[1:].partition(")")[0]), ln.partition(")")[2]) for ln in log.splitlines() if ln.startswith("(")]
    first, period = frames[0][0], frames[-1][0] - frames[0][0] + GAP_S
    return "".join("(%.6f)%s\n" % (t - first + n * period, rest) for n in range(plays) for t, rest in frames)


def looped_drive(lines: str, plays: int, period_ms: int) -> str:
    """A recording of onedrive.py's as `plays` copies, each `period_ms` after the one before, with one end line. A route gets an
    id of its own in each copy: along the same route the scene's sender never looks for the car behind the place it had."""
    recs = [json.loads(ln) for ln in lines.splitlines()]
    out = [dict(r, t=r["t"] + n * period_ms, **({"uuid": "%032x" % ((int(r["uuid"], 16) + n) % (1 << 128))} if "uuid" in r else {}))
           for n in range(plays) for r in recs if r["type"] != "end"]
    return "".join(json.dumps(r, separators=(",", ":")) + "\n" for r in [*out, {"t": plays * period_ms, "type": "end"}])


def after_first_frame(argv: Sequence[str]) -> int:
    """argv in this process's place once the first frame is on vcan0, so that the drive state and the street start with the replay."""
    sys.path.insert(0, str(SDV / "sim"))
    import onedrive
    if not onedrive.wait_can("vcan0", 60.0):
        raise ShowError("no frame on vcan0: %s is not started" % Path(argv[0]).name)
    os.execv(argv[0], list(argv))


def play_loop() -> int:
    """The staged recording on vcan0, over and over, with its drive state and street beside it when `up` made one; once it has played whole
    the twin asks for SECOND."""
    run = json.loads((WORK / "run.json").read_text(encoding="utf-8"))
    log = Path(run["stack_run"]) / "in" / "sigsim.log"
    period, asked = span_s(log) + GAP_S, not run["update"]
    long_log = WORK / "loop.log"
    long_log.write_text(looped(log.read_text(encoding="ascii"), PLAYS), encoding="ascii")
    parts = [[str(SIM_PY), "-m", "can.player", "-i", "socketcan", "-c", "vcan0", str(long_log)]]
    drive, sender = WORK / "drive", cpp_binary("sdv-drive-state")

    def beside(program: Optional[Path], name: str, *args: Any) -> None:
        long = WORK / ("loop-" + name)
        long.write_text(looped_drive((drive / name).read_text(encoding="ascii"), PLAYS, round(period * 1000)), encoding="ascii")
        parts.insert(0, [sys.executable, str(HERE / "showall.py"), "_after", str(program), *map(str, args), "--recording", str(long)])
    if (drive / "drive.jsonl").is_file() and sender is not None:
        beside(sender, "drive.jsonl", "replay")
    if run["street"]:
        beside(cpp_binary("sdv-scene-send"), "scene.jsonl", "--map-file", drive / "map.osm", "--pack", drive_pack(), "--bind", "127.0.0.1", "--to",
               "127.0.0.1", "--utc-offset-min", time.localtime().tm_gmtoff // 60)
    signal.signal(signal.SIGTERM, lambda *_a: sys.exit(0))
    while True:
        children: List["subprocess.Popen[bytes]"] = []
        try:
            for argv in parts:
                children.append(subprocess.Popen(argv))
            started = time.time()
            tl.write_json(WORK / "play.json", {"at": started, "span": period})
            while children[-1].poll() is None:
                if not asked and time.time() - started > period + 5.0:
                    ask(SECOND)
                    asked = True
                time.sleep(0.5)
        finally:
            for c in children:
                c.terminate()
            for c in children:
                c.wait()
        time.sleep(1.0)


def parked_log(log: str) -> str:
    """The still end of a recorded drive: what comes after the last frame that differs from the last one of its id, with a speed of 0."""
    lines = log.splitlines(keepends=True)
    frames = [ln.split()[2] for ln in lines]
    last = {f.partition("#")[0]: f for f in frames}
    still = 1 + max((i for i, f in enumerate(frames) if f != last[f.partition("#")[0]]), default=-1)
    speeds = [f for f in frames[still:] if f.startswith(SPEED_ID)]
    if not speeds or not speeds[0].startswith(SPEED_ID + "0000"):
        raise ShowError("the recording does not end with a car that stands still")
    return "".join(lines[still:])


def park_loop() -> int:
    """The parked car on vcan0 until it is stopped."""
    run = json.loads((WORK / "run.json").read_text(encoding="utf-8"))
    long_log = WORK / "parked.log"
    long_log.write_text(looped(parked_log((Path(run["stack_run"]) / "in" / "sigsim.log").read_text(encoding="ascii")), PARK_PLAYS), encoding="ascii")
    os.execv(str(SIM_PY), [str(SIM_PY), "-m", "can.player", "-i", "socketcan", "-c", "vcan0", str(long_log)])


def tell_loop() -> int:
    """The updater's status and the agent's link to the cockpit app by app_status.py, each time either changes."""
    status, report = WORK / "ota" / "status" / "status.json", WORK / "cockpit" / "report" / "report.json"
    told: Optional[List[Any]] = None
    while True:
        now = [ps.read_json(status), ps.read_json(report)]
        if None not in now and now != told:
            p = subprocess.run([sys.executable, str(SDV / "aaos" / "app_status.py"), "--serial", SERIAL_AGENT, "--adb",
                                str(WORK / "bin" / "adb"), "--status", str(status), "--report", str(report)], check=False)
            told = now if p.returncode == 0 else None
        time.sleep(1.0)


def again_loop(argv: Sequence[str]) -> int:
    """argv, started again when it ends: the vehicle bridge refuses a start when its one look at Windows' processes is slow.
    SIGTERM only raises; the child is ended after that, outside the handler, where no lock of its Popen can be held."""
    signal.signal(signal.SIGTERM, lambda *_a: sys.exit(0))
    while True:
        child = None
        try:
            child = subprocess.Popen(list(argv))
            child.wait()
            time.sleep(3.0)
        finally:
            if child is not None:
                child.terminate()
                child.wait()


def first_request(digest: str) -> None:
    """The twin asks for the first version once the drive gives a speed: the updater refuses a request before that and does not
    take the same one again."""
    end = time.monotonic() + SPEED_WAIT_S
    while "speed_kmh" not in ps.read_json(WORK / "display" / "telemetry.json", {}):
        if going_down():
            return
        if time.monotonic() >= end:
            say("no speed came within %.0f s: the twin asks for version %s all the same, and the updater may refuse it" % (SPEED_WAIT_S, FIRST))
            break
        time.sleep(0.5)
    if not (WORK / "twin" / "desired.json").exists():          # somebody asked for another version meanwhile
        tl.write_json(WORK / "twin" / "desired.json", desired(digest))


def ask(version: str) -> None:
    run = ps.read_json(WORK / "run.json", {})
    digests = [d for d, v in run.get("versions", {}).items() if v == version]
    if not digests:
        raise ShowError("no showall runs, or it has no version %s" % version)
    tl.write_json(WORK / "twin" / "desired.json", desired(digests[0]))
    say("the twin asks for version %s" % version)


# --- a cockpit setting --------------------------------------------------------------------------------------------------

def setting_value(name: str, text: str) -> Any:
    """`text` as the value the cockpit's table lets the setting hold, or ShowError."""
    sys.path.insert(0, str(SDV / "aaos"))
    import cockpit_table as ct
    s = ps.SETTINGS[name]
    try:
        value: Any = s.words.get(text) if s.words else float(text)
    except ValueError:
        value = None
    if value is None or not ct.allowed_value(ct.BY_KEY[s.key], value):
        raise ShowError("%s takes %s" % (name, " or ".join(s.words) or "17.5 to 32.5 in steps of 0.5"))
    return value


def change_in_cockpit(key: str, value: Any) -> None:
    """The stand-in's value of `key` as somebody in the car would change it: no part of the vehicle writes it."""
    prop, _sep, area = key.partition(":")

    def change(state: Dict[str, Any]) -> List[str]:
        if not standin_adb.set_area(state, prop, str(int(area or "0", 16)), str(value)):
            raise ShowError("the stand-in does not hold %s" % key)
        return []
    if going_down():
        raise ShowError("no showall runs")
    standin_adb.with_state(WORK / "cockpit" / "vhal.json", change)


def setting_now() -> Dict[str, Any]:
    """The page's own reading of the last wish."""
    return ps.setting_state(ps.read_json(WORK / "twin" / "setting.json"), ps.read_json(WORK / "cockpit" / "desired" / "desired.json"),
                            ps.read_json(WORK / "cockpit" / "report" / "outcome.json"), ps.read_json(WORK / "twin" / "in" / "config.json"),
                            ps.read_json(WORK / "cockpit" / "vhal.json"), False)[0]


def wait_for(done: Callable[[], bool], limit: float, what: str) -> None:
    end = time.monotonic() + limit
    while not done():
        if going_down():
            raise ShowError("showall was taken down meanwhile")
        if time.monotonic() >= end:
            raise ShowError("%s: not within %d s" % (what, limit))
        time.sleep(0.5)


STANDS_PY = """import sys
sys.path[:0] = sys.argv[1:3]
import car_motion as cm
import ota_kuksa
got = ota_kuksa.KuksaSource(sys.argv[3]).read([cm.SPEED, cm.GEAR])
sys.exit(0 if type(got[cm.SPEED]) in (int, float) and got[cm.SPEED] == 0 and cm.known_gear(got[cm.GEAR]) else 3)
"""


def stands() -> bool:
    """The databroker says that the car stands, by the updater's rule for a fresh value (ota_kuksa) and the cockpit agent's gears."""
    argv = [str(WORK / "venv" / "bin" / "python"), "-c", STANDS_PY, str(SDV / "aaos"), str(SDV / "ota"), "127.0.0.1:%d" % STACK_PORTS[0]]
    try:
        return subprocess.run(argv, capture_output=True, env=own_env(), timeout=30, check=False).returncode == 0
    except subprocess.TimeoutExpired:
        return False


@contextlib.contextmanager
def car_parked() -> Iterator[None]:
    """The replay stopped and the car standing at its goal; at the end, however it ends, the drive begins again."""
    tl.write_json(WORK / "parked.json", {"pid": os.getpid(), "start": ps.start_time(os.getpid())})
    say("the car parks: no setting is taken while it drives")
    try:
        stop_processes(["player"])
        start("player", [sys.executable, HERE / "showall.py", "_park"])
        wait_for(stands, STAND_S, "the car is parked, but the databroker does not say that it stands")
        yield
    finally:
        if not going_down():
            stop_processes(["player"])
            start_player()
            (WORK / "parked.json").unlink(missing_ok=True)
            say("the car drives again")


def ask_setting(name: str, text: str, then: Optional[str], driving: bool = False) -> int:
    value, later = setting_value(name, text), None if then is None else setting_value(name, then)
    key = ps.SETTINGS[name].key
    if later == value:
        raise ShowError("--cockpit-then takes another value than the twin's")
    with locked("setting.lock", wait=False):
        if going_down():
            raise ShowError("no showall runs")
        told = ((ps.read_json(WORK / "twin" / "in" / "config.json", {}).get("state") or {}).get("reported") or {}).get(key)
        if told is None:
            raise ShowError("the twin holds no value of it yet: the vehicle's first report is on its way")
        if value in (told, ps.cockpit_value(ps.read_json(WORK / "cockpit" / "vhal.json"), key)):
            raise ShowError("the twin or the cockpit has that value already: nothing would come down")
        with contextlib.nullcontext() if driving else car_parked():
            wish = {"id": str(uuid.uuid4()), "key": key, "value": value}
            tl.write_json(WORK / "twin" / "ask-setting.json", wish)
            wait_for(lambda: ps.read_json(WORK / "twin" / "setting.json", {}).get("id") == wish["id"], 30.0, "the twin's stand-in took no wish")
            say("the twin asks for %s" % setting_now()["asked"])
            if later is not None:
                change_in_cockpit(key, later)
                say("right after it somebody in the car chooses %s" % ps.said(key, later))
            wait_for(lambda: setting_now()["outcome"] is not None, DECIDE_S, "the agent's decision")
            got = setting_now()
            say("the car's answer: %s; the cockpit shows %s" % (got["answer"], got["now"]))
        wait_for(lambda: setting_now()["cleared"] and setting_now()["reported"] == setting_now()["now"], CLEAR_S,
                 "the wish cleared and the cockpit's value in the twin")
        got = setting_now()
        say("the twin's wish is cleared, and it reports %s" % got["reported"])
    return 0 if got["outcome"] == ("not_standing" if driving else "applied" if later is None else "superseded_local") else 1


# --- check and down ----------------------------------------------------------------------------------------------------

def report_of(tiles: Sequence[Dict[str, Any]]) -> List[str]:
    """One line a tile, every tile of page_server.TILES named whether or not the page gave it."""
    got = {t["id"]: t for t in tiles}
    out = []
    for t in ps.TILES:
        r = got.get(t.id, {"live": False, "why": "the page does not name it"})
        live = "live     %s%s" % (t.title, ", " + r["waiting"] if r.get("waiting") else "")
        out.append(live if r["live"] else "missing  %s: %s" % (t.title, r["why"]))
    return out


def check(wait: float) -> int:
    end = time.monotonic() + wait
    page = ps.read_json(WORK / "run.json", {}).get("ports", {}).get("page", PAGE_PORT)
    while True:
        try:
            with urllib.request.urlopen("http://127.0.0.1:%d/status.json" % page, timeout=15) as r:
                lines = report_of(json.loads(r.read())["tiles"])
        except (OSError, ValueError, KeyError, urllib.error.URLError):
            lines = report_of([{"id": t.id, "live": False, "why": "the page's server does not answer"} for t in ps.TILES])
        good = all(ln.startswith("live") for ln in lines)
        if good or time.monotonic() >= end:
            print("\n".join(lines))
            return 0 if good else 1
        time.sleep(2.0)


def stop_processes(names: Optional[Sequence[str]] = None) -> None:
    """SIGTERM to each part this run started (or to `names` of them), the last first, then SIGKILL to the session of one that stays."""
    procs = {n: p for n, p in ps.read_json(WORK / "procs.json", {}).items() if ps.alive(p) and (names is None or n in names)}
    for name in reversed(list(procs)):
        os.kill(procs[name]["pid"], signal.SIGTERM)
    end = time.monotonic() + STOP_S
    while time.monotonic() < end and any(ps.alive(p) for p in procs.values()):
        time.sleep(0.2)
    for name, p in procs.items():
        if ps.alive(p):
            say("%s did not end after SIGTERM: killed" % name)
        try:
            os.killpg(p["pid"], signal.SIGKILL)          # its session: the leader if it stayed, and any child it left
        except ProcessLookupError:
            pass


def own_containers() -> List[str]:
    """The containers showall made, the parts' own among them: DOCKER_SHIM labels each one as it is made."""
    return docker("ps", "-aq", "--filter", "label=" + LABEL).split()


def remove_containers() -> None:
    """Remove them until two looks in a row find none: a start the updater had asked for may still be on its way."""
    clean = 0
    while clean < 2:
        ids = own_containers()
        clean = 0 if ids else clean + 1
        if ids:
            docker("rm", "-f", "-v", *ids, check=False)
        time.sleep(1.0)


def down() -> int:
    if not WORK.exists() and not SHM.exists():
        say("nothing is there")
        return 0
    run = ps.read_json(WORK / "run.json", {})
    if WORK.exists():
        with locked("procs.lock"):
            (WORK / "down").touch()          # an ask-setting under way starts nothing after this
    stop_processes()
    remove_containers()
    nets = docker("network", "ls", "-q", "--filter", "label=" + LABEL).split()
    if nets:
        docker("network", "rm", *nets, check=False)
    if run.get("vcan_made") and Path("/sys/class/net/vcan0").exists():
        subprocess.run(["sudo", "-n", "ip", "link", "del", "vcan0"], check=False)
    for word in LAYER if run.get("street") else ():          # up refuses to start beside another's
        word.unlink(missing_ok=True)
    left = ["container %s" % c for c in own_containers()] + ["process %s" % n for n, p in ps.read_json(WORK / "procs.json",
        {}).items() if ps.alive(p)]
    if docker("network", "ls", "-q", "--filter", "label=" + LABEL):
        left.append("a network with the label " + LABEL)
    if not left:
        for d in (WORK, SHM):
            shutil.rmtree(d, ignore_errors=True)
        left = [str(d) for d in (WORK, SHM) if d.exists()]
    say("left behind: " + ", ".join(left) if left else "stopped, and nothing is left")
    return 1 if left else 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="showall.py", description="The whole vehicle software on this PC from a recorded drive, on one page.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    u = sub.add_parser("up", help="start everything")
    u.add_argument("--recording", type=Path, default=RECORDING, help="a sigsim recording's directory (default: %s)" % RECORDING.name)
    u.add_argument("--port", type=int, default=PAGE_PORT, help="the page's port; the next one is used too (default %d)" % PAGE_PORT)
    u.add_argument("--no-update", action="store_true", help="the twin does not ask for version %s after the first play" % SECOND)
    u.add_argument("--consent", action="store_true", help="the user's consent to the drive data, the settings and the recorder is given")
    g = sub.add_parser("consent", help="give or withdraw the user's consent while the demonstration runs")
    g.add_argument("words", choices=("give", "withdraw"))
    c = sub.add_parser("check", help="name every tile, live or missing")
    c.add_argument("--wait", type=float, default=0.0, metavar="S", help="wait up to S seconds for every tile to be live")
    a = sub.add_parser("ask", help="the twin asks for a version of the hazard app")
    a.add_argument("version", choices=(FIRST, "1.1.0", SECOND))
    s = sub.add_parser("ask-setting", help="the twin asks for a cockpit setting; the vehicle bridge pauses for it")
    k = sub.add_parser("cockpit", help="somebody in the car changes a setting (in the stand-in)")
    for one in (s, k):
        one.add_argument("name", choices=sorted(ps.SETTINGS))
        one.add_argument("value", help="distance: km or miles; temperature: 17.5 to 32.5 in steps of 0.5")
    s.add_argument("--driving", action="store_true", help="do not park the car: a wish that meets it driving is refused")
    s.add_argument("--cockpit-then", metavar="VALUE", help="right after the twin's wish the setting is changed in the car to VALUE")
    for name in ("down", "_play", "_park", "_tell"):
        sub.add_parser(name)
    for name in ("_again", "_after"):
        sub.add_parser(name).add_argument("argv", nargs=argparse.REMAINDER)
    args = ap.parse_args(argv)
    try:
        if args.cmd == "up":
            made = not WORK.exists() and not SHM.exists()
            try:
                up(args.recording.expanduser().resolve(), args.port, not args.no_update, args.consent)
            except BaseException:
                if made and WORK.exists():
                    say("up failed: taken down again")
                    down()
                raise
        elif args.cmd == "consent":
            if not (WORK / "consent").is_dir():
                raise ShowError("nothing is up")
            consent(args.words)
        elif args.cmd == "ask":
            ask(args.version)
        elif args.cmd == "ask-setting":
            for sig in (signal.SIGTERM, signal.SIGHUP):          # so that the car drives again, a closed terminal included
                signal.signal(sig, lambda *_a: sys.exit(1))
            return ask_setting(args.name, args.value, args.cockpit_then, args.driving)
        elif args.cmd == "cockpit":
            change_in_cockpit(ps.SETTINGS[args.name].key, setting_value(args.name, args.value))
            say("somebody in the car changes the %s to %s" % (args.name, args.value))
        else:
            return {"check": lambda: check(args.wait), "down": down, "_play": play_loop, "_park": park_loop, "_tell": tell_loop,
                    "_again": lambda: again_loop(args.argv), "_after": lambda: after_first_frame(args.argv)}[args.cmd]()
    except ShowError as exc:
        print("showall: %s" % exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
