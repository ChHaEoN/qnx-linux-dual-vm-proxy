"""sdv-car-state (sdv/cpp/carstate): the producer of the cluster feed v2's lateral acceleration, odometer, trip, range
and outside temperature, on the loopback databroker.

What is tested, and how:

- Everywhere: the package directory (targets.json, targets.cmake by sdvcpp_target), images.json's pins of the one
  new target for both arches against this tree's sources digest, the start script's refusals, the sources' hygiene (no shell
  route, no address) and the README's statements.
- In WSL, against the amd64 binaries of this tree's sources (~/.cache/sdvcpp/amd64/sdv-car-state/<sources_sha256>/, SDVCPP_CACHE
  moves it): `--sources`; the pure rules through the -test variant's virtual clock, one step at a time (the test owns the
  clock's control socket and parks the process between steps), against a fake databroker of the tests' own (Python grpc and
  kuksa-client 0.6.0: SDVCPP_GRPC_PYTHON, or WSL's probe venv) whose stamps the test sets; the store (every cut of a slot,
  flipped bits, wrong records, both bad, none, failed saves, a kill after each step of a save, a second process, `init` over a
  store, a restart); and the five paths against the pinned databroker image with this tree's generated sigsim catalogue, where
  `feed.py broker --feed v2` then sends the five slots present.

WHEN IT RUNS. A test that needs the binaries, a POSIX host, the gRPC Python or Docker skips with the reason; with
SDVCPP_REQUIRED=1 every such skip is a failure. A tree whose sources digest names no cache entry skips, so a stale binary is never
tested as the current code. SDV_CARSTATE_BIN_DIR names a directory holding `sdv-car-state` and `sdv-car-state-test` to test in place
of the cache's (a mutated build, in a scratch copy: the rules' own tests are shown to fail without their rule that way).

Every value here is a design value, a documentation value or a made-up reading; nothing is a result. A wait in a test only bounds
when an event may come.

What this does NOT show: the arm64 binary run (its pin is read, never run here); that a real databroker's stamps and the real
clock behave as the fake's and the virtual clock's do beyond the one real-databroker run; a power loss during a save (a kill
keeps the page cache, so the order write, fsync, rename, directory fsync is checked in the source, not by a crash); any timing.
"""
import hashlib
import importlib.util
import json
import math
import os
import re
import select
import shutil
import signal
import socket
import stat
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
CPP = REPO / "sdv" / "cpp"
PKG = CPP / "carstate"
IMAGES_FILE = REPO / "sdv" / "stack" / "images.json"
GEN = REPO / "sdv-out" / "gen"
REQUIRED = os.environ.get("SDVCPP_REQUIRED") == "1"
CACHE_ROOT = Path(os.environ.get("SDVCPP_CACHE", "~/.cache/sdvcpp")).expanduser()
GRPC_PY_ENV = "SDVCPP_GRPC_PYTHON"
PROBE_VENV_PY = Path.home() / "sdv-cache" / "probe-venv" / "bin" / "python"
TARGET = "sdv-car-state"
STEP = 50_000_000
MS = 1_000_000
WALL0 = 1_800_000_000 * 1_000_000_000
P_SPEED = "Vehicle.DualVm.Motion.LongitudinalVelocity"
P_YAW = "Vehicle.AngularVelocity.Yaw"
P_AY = "Vehicle.Acceleration.Lateral"
P_ODO = "Vehicle.TraveledDistance"
P_TRIP = "Vehicle.TripMeterReading"
P_RANGE = "Vehicle.Powertrain.Range"
P_TEMP = "Vehicle.Exterior.AirTemperature"
FIVE = (P_AY, P_ODO, P_TRIP, P_RANGE, P_TEMP)
ENV = {"PATH": "/usr/bin:/bin", "LANG": "C"}


def skip_or_fail(why):
    """Every skip in this module goes through here: under SDVCPP_REQUIRED=1 it is a failure."""
    if REQUIRED:
        pytest.fail("SDVCPP_REQUIRED=1, so this does not skip: " + why)
    pytest.skip(why)


def images():
    return json.loads(IMAGES_FILE.read_text(encoding="utf-8"))


def f32(x):
    return struct.unpack("<f", struct.pack("<f", x))[0]


def ay_of(v, yaw):
    """The lateral acceleration as the binary computes and publishes it: binary64 product, then binary32."""
    return f32(f32(v) * f32(yaw) * (math.pi / 180.0))


@pytest.fixture(scope="module")
def bi():
    p = CPP / "build_image.py"
    spec = importlib.util.spec_from_file_location("_sdv_cpp_build_image_carstate", str(p))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    saved = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.dont_write_bytecode = saved
    return mod


@pytest.fixture(scope="module")
def cpp(bi):
    """{"real": path, "test": path} of the amd64 binaries of this tree's sources (or of SDV_CARSTATE_BIN_DIR)."""
    if not sys.platform.startswith("linux"):
        skip_or_fail("the C++ binaries run in WSL Ubuntu-24.04 only")
    given = os.environ.get("SDV_CARSTATE_BIN_DIR")
    d = Path(given) if given else CACHE_ROOT / "amd64" / TARGET / bi.sources_sha256(TARGET)
    out = {"real": d / TARGET, "test": d / (TARGET + "-test")}
    for p in out.values():
        if not p.is_file():
            skip_or_fail("no %s: build it with `python3 sdv/cpp/build_image.py build --arch amd64 --image ID --targets %s --extract`"
                         % (p, TARGET))
    return out


@pytest.fixture(scope="module")
def grpc_python():
    given = os.environ.get(GRPC_PY_ENV)
    cands = [Path(given)] if given else [Path(sys.executable), PROBE_VENV_PY]
    probe = "import grpc, kuksa.val.v2.val_pb2_grpc, json\nfrom importlib.metadata import version\nprint(json.dumps(version('kuksa-client')))\n"
    for py in cands:
        if not py.exists():
            continue
        r = subprocess.run([str(py), "-I", "-c", probe], capture_output=True, text=True, timeout=120)
        if r.returncode == 0 and json.loads(r.stdout) == "0.6.0":
            return str(py)
        if given:
            pytest.fail("%s names a Python without grpcio and kuksa-client 0.6.0" % GRPC_PY_ENV, pytrace=False)
    skip_or_fail("needs a Python with grpcio and kuksa-client 0.6.0 (%s, or WSL's probe venv)" % GRPC_PY_ENV)


# ======================================================================================== the package, the pins, the script

def test_the_package_is_one_target_defined_by_sdvcpp_target_and_holds_the_files_of_the_spec():
    assert json.loads((PKG / "targets.json").read_text(encoding="utf-8")) == {"targets": [TARGET]}
    calls = [ln for ln in (PKG / "targets.cmake").read_text(encoding="utf-8").splitlines() if ln and not ln.startswith("#")]
    assert calls == ["sdvcpp_target(sdv-car-state SOURCES sdv_car_state.cpp carstate.cpp)"]
    assert sorted(p.name for p in PKG.iterdir()) == ["README.md", "car-state-start.sh", "carstate.cpp", "carstate.hpp",
                                                     "sdv_car_state.cpp", "targets.cmake", "targets.json"]
    assert not list(CPP.rglob("__pycache__")) and not list(CPP.rglob("*.pyc"))


def test_build_image_discovers_the_target_and_its_sources_digest_is_the_common_files_and_the_package(bi):
    assert bi.discover_targets()[TARGET] == "carstate"
    files = [CPP / "CMakeLists.txt"] + sorted((CPP / "proto").glob("*.proto"))
    files += [p for d in ("lib", "carstate") for p in (CPP / d).rglob("*") if p.is_file()]
    rels = sorted((p.relative_to(REPO).as_posix(), p) for p in files)
    lines = "".join("%s  %s\n" % (hashlib.sha256(p.read_bytes()).hexdigest(), r) for r, p in rels)
    assert bi.sources_sha256(TARGET) == hashlib.sha256(lines.encode("utf-8")).hexdigest()


def test_images_json_pins_the_one_new_binary_for_both_arches_at_this_trees_sources(bi):
    pins = images()["cppbuild"]["binaries"]
    for arch in ("amd64", "arm64"):
        assert sorted(pins[arch][TARGET]) == ["sha256", "sources_sha256"], pins[arch]
        assert pins[arch][TARGET]["sources_sha256"] == bi.sources_sha256(TARGET), (arch, "the pin is not this tree's sources")
        assert re.fullmatch(r"[0-9a-f]{64}", pins[arch][TARGET]["sha256"])
    assert [t for t in pins["amd64"] if t.startswith("sdv-car")] == [TARGET]
    assert pins["amd64"][TARGET]["sha256"] != pins["arm64"][TARGET]["sha256"]
    assert not [t for t in pins["amd64"] if t.endswith("-test")], "the -test variant is never pinned or deployed"


@pytest.mark.parametrize("arch", ["amd64", "arm64"])
def test_the_cached_binary_of_this_tree_hashes_to_its_pin(bi, arch):
    d = CACHE_ROOT / arch / TARGET / bi.sources_sha256(TARGET)
    if not (d / TARGET).is_file():
        skip_or_fail("no %s binary of this tree's sources in %s" % (arch, d))
    got = hashlib.sha256((d / TARGET).read_bytes()).hexdigest()
    assert got == images()["cppbuild"]["binaries"][arch][TARGET]["sha256"]


def test_the_binary_prints_this_trees_sources_digest_in_both_variants(bi, cpp):
    for which in ("real", "test"):
        p = subprocess.run([str(cpp[which]), "--sources"], capture_output=True, timeout=60, env=ENV)
        assert p.returncode == 0 and p.stdout.decode() == bi.sources_sha256(TARGET) + "\n", (which, p)


def test_the_binary_needs_glibc_only_and_the_deployed_one_holds_no_virtual_clock(cpp):
    for which in ("real", "test"):
        needed = subprocess.run(["readelf", "-d", str(cpp[which])], capture_output=True, text=True, timeout=60).stdout
        libs = re.findall(r"Shared library: \[(.*?)\]", needed)
        assert sorted(libs) == sorted(["libc.so.6", "libm.so.6", "ld-linux-x86-64.so.2"]), libs
    assert b"SDVCPP_CLOCK_FD" not in cpp["real"].read_bytes()
    assert b"SDVCPP_CLOCK_FD" in cpp["test"].read_bytes()
    assert b"SDV_CARSTATE_TEST_FAULT" in cpp["test"].read_bytes()


def test_the_sources_use_no_shell_no_address_and_the_fixed_paths_of_the_spec():
    src = "".join((PKG / n).read_text(encoding="utf-8") for n in ("carstate.cpp", "carstate.hpp", "sdv_car_state.cpp"))
    assert not re.search(r"\b(system|popen|execl|execv|execvp|posix_spawn)\s*\(", src)
    for ip in re.findall(r"\d+\.\d+\.\d+\.\d+", src + (PKG / "README.md").read_text(encoding="utf-8")
                         + (PKG / "car-state-start.sh").read_text(encoding="utf-8")):
        assert ip.startswith("127."), ip
    for path in FIVE + (P_SPEED, P_YAW):
        assert '"%s"' % path in src, path
    for text in ("README.md", "car-state-start.sh", "carstate.cpp", "carstate.hpp", "sdv_car_state.cpp", "targets.cmake", "targets.json"):
        raw = (PKG / text).read_bytes()
        assert b"\r" not in raw and raw.endswith(b"\n"), text


def test_the_readme_states_the_derivation_the_simulation_mark_the_store_and_the_limits():
    r = (PKG / "README.md").read_text(encoding="utf-8")
    for word in ("derived, not sensed", "permanent SIM sign", "carry no mark", "start record", '"simulated":["range","temp"]',
                 "never deleted", "never starts again from 0", "PublishValue", "What this does not show", "No sensed lateral",
                 "adds its distance"):
        assert word in r, word


START = PKG / "car-state-start.sh"


def run_start(env, *args, tmp):
    full = {"PATH": "/usr/bin:/bin"}
    full.update(env)
    return subprocess.run(["sh", str(START), *args], capture_output=True, text=True, timeout=60, env=full, cwd=str(tmp))


@pytest.fixture
def stub(tmp_path):
    """A stand-in for the binary: it prints its arguments, one a line, and exits 0."""
    p = tmp_path / "stub-bin"
    p.write_text('#!/bin/sh\nfor a in "$@"; do echo "$a"; done\n', encoding="utf-8")
    p.chmod(0o755)
    return p


def good_env(stub, tmp_path, **over):
    base = {"CARSTATE_BIN": str(stub), "CARSTATE_STATE_DIR": str(tmp_path / "state"), "SDV_CONTAINER_CPUSET": "3,5"}
    base.update(over)
    return {k: v for k, v in base.items() if v is not None}


def need_posix():
    if os.name != "posix" or not shutil.which("taskset") or not shutil.which("sh"):
        skip_or_fail("the start script's tests need a POSIX host with taskset")


def on_ram_fs(path):
    r = subprocess.run(["stat", "-f", "-c", "%T", str(path)], capture_output=True, text=True, timeout=30)
    return r.stdout.strip() in ("tmpfs", "ramfs")


def test_the_start_script_runs_the_binary_under_taskset_with_its_options(stub, tmp_path):
    need_posix()
    if on_ram_fs(tmp_path):
        skip_or_fail("the test's temporary directory is on a RAM-backed file system")
    r = run_start(good_env(stub, tmp_path, CARSTATE_SIMULATE="range,temp"), "--extra", "x", tmp=tmp_path)
    assert r.returncode == 0, r
    assert r.stdout.split() == ["run", "--state-dir", str(tmp_path / "state"), "--databroker", "127.0.0.1:55555", "--simulate",
                                "range,temp", "--extra", "x"], r.stdout
    r = run_start(good_env(stub, tmp_path, CARSTATE_DATABROKER="127.0.0.1:4711"), tmp=tmp_path)
    assert r.stdout.split() == ["run", "--state-dir", str(tmp_path / "state"), "--databroker", "127.0.0.1:4711"], r.stdout


@pytest.mark.parametrize("over, word", [
    ({"SDV_CONTAINER_CPUSET": None}, "SDV_CONTAINER_CPUSET is unset"),
    ({"SDV_CONTAINER_CPUSET": ""}, "set but empty"),
    ({"SDV_CONTAINER_CPUSET": "3,x"}, "not a CPU list"),
    ({"SDV_CONTAINER_CPUSET": "3,,5"}, "not a CPU list"),
    ({"SDV_CONTAINER_CPUSET": "3-5"}, "not a CPU list"),
    ({"SDV_CONTAINER_CPUSET": "03"}, "leading zero"),
    ({"SDV_CONTAINER_CPUSET": "3,3"}, "names a CPU twice"),
    ({"SDV_CONTAINER_CPUSET": "0"}, "holds CPU 0"),
    ({"SDV_CONTAINER_CPUSET": "3,1"}, "holds CPU 1"),
    ({"SDV_CONTAINER_CPUSET": "2"}, "holds CPU 2"),
    ({"SDV_CONTAINER_CPUSET": "4,5"}, "holds CPU 4"),
    ({"CARSTATE_STATE_DIR": None}, "CARSTATE_STATE_DIR is unset"),
    ({"CARSTATE_STATE_DIR": ""}, "CARSTATE_STATE_DIR is unset"),
    ({"CARSTATE_STATE_DIR": "relative/dir"}, "not an absolute path"),
    ({"CARSTATE_BIN": None}, "CARSTATE_BIN is unset"),
    ({"CARSTATE_BIN": "/nonexistent/bin"}, "not an executable file"),
    ({"CARSTATE_DATABROKER": "192.0.2.1:55555"}, "not a loopback"),
    ({"CARSTATE_DATABROKER": "localhost:55555"}, "not a loopback"),
])
def test_the_start_script_refuses_and_starts_nothing(stub, tmp_path, over, word):
    need_posix()
    r = run_start(good_env(stub, tmp_path, **over), tmp=tmp_path)
    assert r.returncode == 2 and word in r.stderr and r.stdout == "", (r.returncode, r.stdout, r.stderr)
    assert "192.0.2.1" not in r.stderr and str(tmp_path) not in r.stderr


def test_the_start_script_refuses_when_taskset_is_missing_or_the_file_system_cannot_be_read(stub, tmp_path):
    need_posix()
    tools = tmp_path / "tools"
    tools.mkdir()
    for name in ("sh", "dirname"):
        (tools / name).symlink_to(shutil.which(name))
    env = good_env(stub, tmp_path)
    full = {"PATH": str(tools)}
    full.update(env)
    r = subprocess.run([shutil.which("sh"), str(START)], capture_output=True, text=True, timeout=60, env=full, cwd=str(tmp_path))
    assert r.returncode == 2 and "taskset is missing" in r.stderr and r.stdout == "", (r.returncode, r.stderr)
    (tools / "taskset").symlink_to(shutil.which("taskset"))                    # taskset present, stat missing
    r = subprocess.run([shutil.which("sh"), str(START)], capture_output=True, text=True, timeout=60, env=full, cwd=str(tmp_path))
    assert r.returncode == 2 and "cannot be read" in r.stderr and r.stdout == "", (r.returncode, r.stderr)


def test_the_start_script_refuses_a_state_directory_on_a_ram_backed_file_system(stub, tmp_path):
    need_posix()
    shm = Path("/dev/shm")
    if not shm.is_dir() or not on_ram_fs(shm):
        skip_or_fail("this host has no RAM-backed /dev/shm")
    r = run_start(good_env(stub, tmp_path, CARSTATE_STATE_DIR=str(shm / "sdv-carstate-test-never-made")), tmp=tmp_path)
    assert r.returncode == 2 and "RAM-backed" in r.stderr and r.stdout == "", (r.returncode, r.stderr)


# ======================================================================================== the fake databroker and the clock

FAKE_BROKER = r'''
import json, sys, threading
from concurrent import futures
sys.dont_write_bytecode = True
import grpc
from google.protobuf.timestamp_pb2 import Timestamp
from kuksa.val.v2 import types_pb2, val_pb2, val_pb2_grpc

LOG, PORT = sys.argv[1], int(sys.argv[2])
lock = threading.Lock()
vals = {}
state = {"down": False, "refuse": []}


def log(rec):
    with lock, open(LOG, "a") as f:
        f.write(json.dumps(rec) + "\n")


class Fake(val_pb2_grpc.VALServicer):
    def GetValue(self, request, context):
        path = request.signal_id.path
        with lock:
            down, v = state["down"], vals.get(path)
        if down:
            context.abort(grpc.StatusCode.UNAVAILABLE, "down")
        if v is None:
            return val_pb2.GetValueResponse()
        kind, value, ts = v
        dp = types_pb2.Datapoint(timestamp=Timestamp(seconds=ts // 10**9, nanos=ts % 10**9),
                                 value=types_pb2.Value(**{kind: value}))
        return val_pb2.GetValueResponse(data_point=dp)

    def PublishValue(self, request, context):
        with lock:
            down = state["down"]
        if down:
            context.abort(grpc.StatusCode.UNAVAILABLE, "down")
        if request.signal_id.path in state["refuse"]:
            context.abort(grpc.StatusCode.NOT_FOUND, "refused")
        dp = request.data_point
        kind = dp.value.WhichOneof("typed_value")
        log({"path": request.signal_id.path, "kind": kind, "value": getattr(dp.value, kind) if kind else None,
             "has_ts": dp.HasField("timestamp"), "ts": dp.timestamp.seconds * 10**9 + dp.timestamp.nanos})
        return val_pb2.PublishValueResponse()


server = grpc.server(futures.ThreadPoolExecutor(max_workers=4))
val_pb2_grpc.add_VALServicer_to_server(Fake(), server)
port = server.add_insecure_port("127.0.0.1:%d" % PORT)
server.start()
print(port, flush=True)
for line in sys.stdin:
    cmd = json.loads(line)
    with lock:
        if "set" in cmd:
            vals[cmd["set"]] = (cmd["kind"], cmd["value"], cmd["ts"])
        if "unset" in cmd:
            vals.pop(cmd["unset"], None)
        if "down" in cmd:
            state["down"] = cmd["down"]
        if "refuse" in cmd:
            state["refuse"] = cmd["refuse"]
    print("ok", flush=True)
server.stop(0)
'''


class Broker:
    """The fake databroker in a subprocess: the test sets what GetValue serves and reads what PublishValue was given."""

    def __init__(self, py, tmp_path, port=0):
        self.script = tmp_path / "fake_broker.py"
        self.script.write_text(FAKE_BROKER, encoding="utf-8")
        self.log = tmp_path / "broker.jsonl"
        self.py = py
        self.proc = None
        self.port = port
        self.seen = 0
        self.start(port)

    def start(self, port=0):
        self.proc = subprocess.Popen([self.py, "-I", "-B", str(self.script), str(self.log), str(port)], stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        assert self.proc.stdout is not None
        self.port = int(self.proc.stdout.readline().strip())

    @property
    def target(self):
        return "127.0.0.1:%d" % self.port

    def cmd(self, **kw):
        assert self.proc is not None and self.proc.stdin is not None and self.proc.stdout is not None
        self.proc.stdin.write(json.dumps(kw) + "\n")
        self.proc.stdin.flush()
        assert self.proc.stdout.readline().strip() == "ok"

    def set(self, path, value, ts, kind="float"):
        self.cmd(set=path, kind=kind, value=value, ts=ts)

    def unset(self, path):
        self.cmd(unset=path)

    def down(self, flag):
        self.cmd(down=flag)

    def refuse(self, paths):
        """The paths PublishValue answers NOT_FOUND for."""
        self.cmd(refuse=list(paths))

    def stop(self):
        if self.proc is not None:
            if self.proc.stdin is not None:
                self.proc.stdin.close()
            self.proc.wait(timeout=60)
            self.proc.stdout.close()      # type: ignore[union-attr]
            self.proc = None

    def kill(self):
        assert self.proc is not None
        self.proc.kill()
        self.proc.wait(timeout=60)
        for f in (self.proc.stdin, self.proc.stdout):
            if f is not None:
                try:
                    f.close()
                except OSError:
                    pass
        self.proc = None

    def published(self):
        if not self.log.exists():
            return []
        return [json.loads(ln) for ln in self.log.read_text(encoding="utf-8").splitlines()]

    def new(self):
        """The publishes since the last call."""
        every = self.published()
        got, self.seen = every[self.seen:], len(every)
        return got


@pytest.fixture
def broker(grpc_python, tmp_path):
    b = Broker(grpc_python, tmp_path)
    try:
        yield b
    finally:
        b.stop()


def stamp_all(b, v, yaw, wall, v_age=0, yaw_age=0):
    b.set(P_SPEED, v, wall - v_age)
    b.set(P_YAW, yaw, wall - yaw_age)


class Sim:
    """One run of sdv-car-state-test on a virtual clock the test owns. The process is parked in its sleep between steps: every
    step it takes is released by `step`, so what it read, wrote and logged in a step is all there before the test looks."""

    def __init__(self, cpp, broker, state_dir, *args, binary="test", env=None, tmp_path=None):
        self.cpp, self.broker, self.state_dir = cpp, broker, state_dir
        self.args = list(args)
        self.binary, self.extra_env = binary, env or {}
        self.mono, self.wall = 5_000_000_000, WALL0
        self.started = False
        self.parked, self.go = threading.Event(), threading.Event()
        self.extra = 0
        self.events = []
        self.buf = b""
        self.proc = None
        self.err = tmp_path / ("sim-%d.err" % id(self)) if tmp_path is not None else Path(os.devnull)

    def next_wall(self, extra=0):
        """The wall clock the coming step will read."""
        return self.wall + (STEP + extra if self.started else 0)

    def start(self, wait=True):
        a, b = socket.socketpair()
        env = dict(ENV)
        env["SDVCPP_CLOCK_FD"] = str(b.fileno())
        env.update(self.extra_env)
        errf = open(self.err, "wb")
        self.proc = subprocess.Popen([str(self.cpp[self.binary]), "run", "--state-dir", str(self.state_dir), "--databroker",
                                      self.broker.target, *self.args], stdout=subprocess.PIPE, stderr=errf, env=env,
                                     pass_fds=(b.fileno(),), bufsize=0)
        errf.close()
        b.close()
        self.sock = a
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()
        if wait:
            self.wait_parked()
        self.started = True

    def serve(self):
        f = self.sock.makefile("rwb", buffering=0)
        try:
            for line in f:
                if line.startswith(b"now"):
                    f.write(b"%d %d\n" % (self.mono, self.wall))
                elif line.startswith(b"sleep "):
                    n = int(line.split()[1])
                    self.parked.set()
                    if not self.go.wait(120):
                        return
                    self.go.clear()
                    self.mono += n + self.extra
                    self.wall += n + self.extra
                    self.extra = 0
                    f.write(b"ok\n")
        except (OSError, ValueError):
            pass

    def drain(self):
        assert self.proc is not None and self.proc.stdout is not None
        fd = self.proc.stdout.fileno()
        while select.select([fd], [], [], 0)[0]:
            data = os.read(fd, 65536)
            if not data:
                break
            self.buf += data
        *lines, self.buf = self.buf.split(b"\n")
        new = [json.loads(ln) for ln in lines if ln]
        self.events += new
        return new

    def wait_parked(self, timeout=120):
        end = time.monotonic() + timeout
        while not self.parked.wait(0.05):
            if self.proc.poll() is not None or time.monotonic() > end:
                break
        self.drain()
        if self.proc.poll() is None:
            assert self.parked.is_set(), "the process did not reach its sleep"

    def step(self, extra=0):
        self.extra = extra
        self.parked.clear()
        self.go.set()
        self.wait_parked()
        return self.broker.new()

    def feed_step(self, v, yaw, extra=0, v_age=0, yaw_age=0):
        """Sets both inputs stamped at the coming step's wall clock (less the given ages), then takes the step."""
        stamp_all(self.broker, v, yaw, self.next_wall(extra), v_age, yaw_age)
        return self.step(extra)

    def stop(self, sig=signal.SIGTERM):
        """The signal, then the release of the sleep the process is parked in; returns the exit status."""
        assert self.proc is not None
        if self.proc.poll() is None:
            self.proc.send_signal(sig)
            self.go.set()
            try:
                self.proc.wait(timeout=120)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                raise
        self.drain()
        self.go.set()
        self.sock.close()
        self.proc.stdout.close()
        return self.proc.returncode

    def kill(self):
        if self.proc is not None and self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait(timeout=60)
        self.go.set()
        self.sock.close()
        self.proc.stdout.close()

    def named(self, name):
        return [e for e in self.events if e.get("event") == name]

    def stderr(self):
        return self.err.read_text(encoding="utf-8") if self.err != Path(os.devnull) else ""


@pytest.fixture
def sims():
    made = []
    yield made
    for s in made:
        if s.proc is not None and s.proc.poll() is None:
            s.kill()


def make_sim(cpp, broker, state_dir, tmp_path, sims, *args, **kw):
    s = Sim(cpp, broker, state_dir, *args, tmp_path=tmp_path, **kw)
    sims.append(s)
    return s


# ======================================================================================== the store's files, written by the test

def body_text(body):
    return json.dumps(body, sort_keys=True, separators=(",", ":"))


def slot_text(seq, odo_mm, trip_mm, fmt=1):
    body = {"format": fmt, "odo_mm": odo_mm, "seq": seq, "trip_mm": trip_mm}
    body["sha256"] = hashlib.sha256(body_text({k: v for k, v in body.items()}).encode()).hexdigest()
    return body_text(body) + "\n"


def write_slot(d, name, text):
    p = Path(d) / name
    p.write_text(text, encoding="utf-8")
    p.chmod(0o600)
    return p


def make_store(tmp_path, a=None, b=None, name="state"):
    d = tmp_path / name
    d.mkdir(mode=0o700)
    d.chmod(0o700)
    if a is not None:
        write_slot(d, "odo-a.json", slot_text(*a))
    if b is not None:
        write_slot(d, "odo-b.json", slot_text(*b))
    return d


def read_slot(d, which):
    """(seq, odo_mm, trip_mm) of a slot that is a valid record as the test reads it, None when absent, 'bad' otherwise."""
    p = Path(d) / ("odo-%s.json" % which)
    if not p.exists() and not p.is_symlink():
        return None
    try:
        text = p.read_text(encoding="utf-8")
        body = json.loads(text)
        rest = {k: v for k, v in body.items() if k != "sha256"}
        if body.get("sha256") != hashlib.sha256(body_text(rest).encode()).hexdigest() or text != body_text(body) + "\n":
            return "bad"
        return (body["seq"], body["odo_mm"], body["trip_mm"])
    except (ValueError, KeyError, OSError):
        return "bad"


def newest(d):
    got = [s for s in (read_slot(d, "a"), read_slot(d, "b")) if isinstance(s, tuple)]
    return max(got) if got else None


def cli(cpp, *args, which="real", env=None):
    e = dict(ENV)
    e.update(env or {})
    p = subprocess.run([str(cpp[which]), *args], capture_output=True, text=True, timeout=120, env=e)
    events = [json.loads(ln) for ln in p.stdout.splitlines() if ln.startswith("{")]
    return p.returncode, events, p.stderr


def init_store(cpp, d):
    rc, _ev, err = cli(cpp, "init", "--state-dir", str(d))
    assert rc == 0, err


def last_value(pubs, path):
    got = [p["value"] for p in pubs if p["path"] == path]
    return got[-1] if got else None


# ======================================================================================== group 1: the pure rules

@pytest.mark.parametrize("v, yaw", [(10.0, 30.0), (10.0, -30.0), (-10.0, 30.0), (0.0, 30.0), (25.0, 0.0), (3.5, 12.25), (30.0, 30.0)])
def test_lateral_acceleration_is_speed_times_yaw_in_degrees_per_second_left_positive(cpp, broker, tmp_path, sims, v, yaw):
    d = make_store(tmp_path, a=(1, 0, 0))
    stamp_all(broker, v, yaw, WALL0)
    s = make_sim(cpp, broker, d, tmp_path, sims)
    s.start()
    wrote = [p for p in broker.published() if p["path"] == P_AY]
    assert len(wrote) == 1 and wrote[0]["kind"] == "float" and wrote[0]["has_ts"] is False, wrote
    assert wrote[0]["value"] == ay_of(v, yaw)
    if v > 0 and yaw > 0:
        assert wrote[0]["value"] > 0                             # a left turn at a forward speed: positive
    assert s.stop() == 0


def at_wall(cpp, broker, d, tmp_path, sims, v_age, yaw_age, v=10.0, yaw=30.0):
    """One first step with the inputs stamped v_age and yaw_age before the clock; the lateral writes of that step."""
    stamp_all(broker, v, yaw, WALL0, v_age, yaw_age)
    s = make_sim(cpp, broker, d, tmp_path, sims)
    s.start()
    wrote = [p for p in broker.new() if p["path"] == P_AY]
    code = s.stop()
    assert code == 0
    return s, wrote


FRESH = [
    ("both at 200 ms", 200 * MS, 200 * MS, True),
    ("both over 200 ms by 1 ns", 200 * MS + 1, 200 * MS + 1, False),
    ("speed over 200 ms", 200 * MS + 1, 150 * MS, False),
    ("yaw over 200 ms", 150 * MS, 200 * MS + 1, False),
    ("both under", 0, 0, True),
    ("speed ahead of the clock", -1, 0, False),
    ("yaw ahead of the clock", 0, -1, False),
    ("stamps 100 ms apart", 100 * MS, 0, True),
    ("stamps 100 ms apart, the other way", 0, 100 * MS, True),
    ("stamps over 100 ms apart", 100 * MS + 1, 0, False),
    ("stamps over 100 ms apart, the other way", 0, 100 * MS + 1, False),
    ("both old and together", 120 * MS, 130 * MS, True),
]


@pytest.mark.parametrize("name, v_age, yaw_age, written", FRESH, ids=[f[0] for f in FRESH])
def test_lateral_acceleration_needs_both_inputs_at_most_200_ms_old_and_their_stamps_within_100_ms(cpp, broker, tmp_path, sims, name,
                                                                                                    v_age, yaw_age, written):
    d = make_store(tmp_path, a=(1, 0, 0))
    _s, wrote = at_wall(cpp, broker, d, tmp_path, sims, v_age, yaw_age)
    assert bool(wrote) is written, (name, wrote)


def edge_yaws():
    """(the largest binary32 yaw whose lateral acceleration at 20 m/s is not over 20, the next one up)."""
    def bits(x):
        return struct.unpack("<i", struct.pack("<f", x))[0]

    def num(i):
        return struct.unpack("<f", struct.pack("<i", i))[0]
    y = f32(180.0 / math.pi)
    while 20.0 * y * (math.pi / 180.0) > 20.0:
        y = num(bits(y) - 1)
    up = num(bits(y) + 1)
    assert 20.0 * y * (math.pi / 180.0) <= 20.0 < 20.0 * up * (math.pi / 180.0)
    return y, up


def test_lateral_acceleration_is_written_up_to_20_in_size_and_not_over_and_the_refusal_is_counted(cpp, broker, tmp_path, sims):
    under, over = edge_yaws()
    for sign in (1, -1):
        d = make_store(tmp_path, a=(1, 0, 0), name="s%d" % sign)
        s, wrote = at_wall(cpp, broker, d, tmp_path, sims, 0, 0, v=20.0, yaw=sign * under)
        assert len(wrote) == 1 and abs(wrote[0]["value"]) <= 20.0000001 and s.named("counts")[-1]["ay_rejected"] == 0, wrote
        d = make_store(tmp_path, a=(1, 0, 0), name="t%d" % sign)
        s, wrote = at_wall(cpp, broker, d, tmp_path, sims, 0, 0, v=20.0, yaw=sign * over)
        assert wrote == [] and s.named("counts")[-1]["ay_rejected"] == 1, (wrote, s.named("counts"))


@pytest.mark.parametrize("v, yaw", [(float("nan"), 10.0), (10.0, float("nan")), (float("inf"), 10.0), (10.0, float("-inf")),
                                    (float("inf"), 0.0), (1e30, 1e30)])
def test_a_lateral_acceleration_that_is_not_finite_is_not_written_and_is_counted(cpp, broker, tmp_path, sims, v, yaw):
    d = make_store(tmp_path, a=(1, 0, 0))
    stamp_all(broker, v, yaw, WALL0)
    s = make_sim(cpp, broker, d, tmp_path, sims)
    s.start()
    assert [p for p in broker.published() if p["path"] == P_AY] == []
    s.stop()
    assert s.named("counts")[-1]["ay_rejected"] == 1, s.events


def test_a_held_input_never_becomes_a_fresh_output(cpp, broker, tmp_path, sims):
    """Written at steps 1, 3 and 5 only: a step with no new yaw stamp writes nothing, whatever the speed stamp does, and a new yaw
    stamp beside a speed stamp that went over 200 ms old writes nothing."""
    def wrote(pubs):
        return [p["value"] for p in pubs if p["path"] == P_AY]
    d = make_store(tmp_path, a=(1, 0, 0))
    stamp_all(broker, 10.0, 30.0, WALL0)                                         # step 1: both new
    s = make_sim(cpp, broker, d, tmp_path, sims)
    s.start()
    got = [wrote(broker.new()) == [ay_of(10.0, 30.0)]]
    got.append(wrote(s.step()) == [])                                            # step 2: nothing new
    broker.set(P_YAW, 31.0, s.next_wall())                                       # step 3: a new yaw stamp, the speed's is 100 ms old
    got.append(wrote(s.step()) == [ay_of(10.0, 31.0)])
    broker.set(P_SPEED, 12.0, s.next_wall())                                     # step 4: a new speed stamp, the yaw's is not new
    got.append(wrote(s.step()) == [])
    broker.set(P_YAW, 32.0, s.next_wall())                                       # step 5: a new yaw stamp, the speed's is 50 ms old
    got.append(wrote(s.step()) == [ay_of(12.0, 32.0)])
    for _ in range(4):                                                           # the speed stamp goes over 200 ms old
        got.append(wrote(s.step()) == [])
    broker.set(P_YAW, 33.0, s.next_wall())
    got.append(wrote(s.step()) == [])                                            # a new yaw stamp beside a 300 ms old speed stamp
    assert got == [True] * 10, got
    s.stop()


def test_the_lateral_acceleration_goes_on_after_the_wall_clock_is_set_back(cpp, broker, tmp_path, sims):
    """A held yaw is the same stamp, not an older one: after a step back of the wall clock the first new stamp is written again,
    the distance re-anchors (counted, nothing added) and the odometer stays where it was."""
    d = make_store(tmp_path, a=(1, 1_000_000, 0))
    s = make_sim(cpp, broker, d, tmp_path, sims)
    stamp_all(broker, 10.0, 30.0, WALL0)
    s.start()
    got = [p["value"] for p in broker.new() if p["path"] == P_AY]
    for _ in range(5):
        got += [p["value"] for p in s.feed_step(10.0, 30.0) if p["path"] == P_AY]
    assert got == [ay_of(10.0, 30.0)] * 6, got
    s.wall -= 10 * 10**9                                                         # the clock is set back 10 s
    after = []
    for _ in range(4):
        after += [p["value"] for p in s.feed_step(10.0, 30.0) if p["path"] == P_AY]
    assert after == [ay_of(10.0, 30.0)] * 4, after
    assert s.stop() == 0
    counts = s.named("counts")[-1]
    assert counts["backwards"] == 1 and newest(d)[1] == 1_000_000 + 8 * 500, (counts, newest(d))


def test_a_path_the_databroker_refuses_is_logged_once_and_the_others_are_not_blamed(cpp, broker, tmp_path, sims):
    d = make_store(tmp_path, a=(1, 1_000_000, 0))
    s = make_sim(cpp, broker, d, tmp_path, sims, "--simulate", "range,temp")
    stamp_all(broker, 10.0, 0.0, WALL0)
    broker.refuse([P_TEMP])
    s.start()
    for _ in range(45):                                                          # three 1 Hz ticks
        s.feed_step(10.0, 0.0)
    assert [e["path"] for e in s.named("publish-failed")] == [P_TEMP], s.events
    assert s.named("publish-ok") == []
    broker.refuse([])
    for _ in range(25):
        s.feed_step(10.0, 0.0)
    assert [e["path"] for e in s.named("publish-ok")] == [P_TEMP], s.events
    assert s.stop() == 0


def test_a_last_save_that_fails_is_told_and_ends_with_status_1(cpp, broker, tmp_path, sims):
    d = make_store(tmp_path, a=(1, 1_000_000, 0))
    s = make_sim(cpp, broker, d, tmp_path, sims, env={"SDV_CARSTATE_TEST_FAULT": "fail:1"})
    stamp_all(broker, 10.0, 0.0, WALL0)
    s.start()
    for _ in range(3):
        s.feed_step(10.0, 0.0)                                                   # distance changed, no save due yet
    assert s.stop() == 1
    assert s.named("final-save-failed") == [{"event": "final-save-failed"}] and newest(d) == (1, 1_000_000, 0), (s.events, newest(d))


def test_the_save_writes_then_fsyncs_the_file_renames_then_fsyncs_the_directory():
    """A kill keeps the page cache, so no crash test shows a lost fsync: the order is read in the source."""
    text = (PKG / "carstate.cpp").read_text(encoding="utf-8")
    body = text[text.index("write_all(fd, text.data(), text.size())"):]
    order = [body.index(x) for x in ("::fsync(fd)", "::rename(", "::fsync(dfd)")]
    assert order == sorted(order) and len(set(order)) == 3, order


def drive(cpp, broker, d, tmp_path, sims, samples, *args):
    """samples: (v, gap_ns_since_the_previous_sample[, explicit stamp offset from the step's wall]); the first anchors the integral.
    Returns (the saved record after SIGTERM, the sim)."""
    s = make_sim(cpp, broker, d, tmp_path, sims, *args)
    first = True
    for item in samples:
        v, gap = item[0], item[1]
        stamp = s.next_wall(0 if first else gap - STEP) + (item[2] if len(item) > 2 else 0)
        broker.set(P_SPEED, v, stamp)
        broker.set(P_YAW, 0.0, stamp)
        if first:
            s.start()
            first = False
        else:
            s.step(gap - STEP)
    assert s.stop() == 0
    return newest(d), s


def carry_total_mm(vs, dt_ns=STEP):
    """The integral as the binary's arithmetic keeps it, binary64 with the sub-millimetre remainder carried."""
    total, carry = 0, 0.0
    for a, b in zip(vs, vs[1:]):
        mm = 0.5 * (abs(a) + abs(b)) * (dt_ns / 1e9) * 1000.0 + carry
        whole = math.floor(mm)
        total += int(whole)
        carry = mm - whole
    return total


@pytest.mark.parametrize("name, samples, want", [
    ("steady speed", [(10.0, 0)] + [(10.0, STEP)] * 3, 1500),
    ("the trapezoid up", [(0.0, 0), (100.0, STEP)], 2500),
    ("the trapezoid down", [(100.0, 0), (0.0, STEP)], 2500),
    ("reverse driving adds distance", [(-10.0, 0)] + [(-10.0, STEP)] * 3, 1500),
    ("a sign change adds the sizes", [(10.0, 0), (-10.0, STEP)], 500),
    ("a step of exactly 500 ms adds", [(10.0, 0), (10.0, 500 * MS)], 5000),
    ("a step over 500 ms by 1 ns adds nothing", [(10.0, 0), (10.0, 500 * MS + 1)], 0),
    ("a long gap adds nothing and the next step does", [(10.0, 0), (10.0, 5000 * MS), (10.0, STEP)], 500),
    ("a backward stamp adds nothing and re-anchors", [(10.0, 0), (10.0, STEP), (10.0, STEP, -60 * MS), (10.0, STEP)], 500 + 1100),
    ("the unit is metres a second", [(1.0, 0), (1.0, STEP)], 50),
])
def test_distance_is_the_trapezoid_of_the_speed_over_the_stamps_and_a_gap_or_a_backward_step_adds_nothing(
        cpp, broker, tmp_path, sims, name, samples, want):
    d = make_store(tmp_path, a=(1, 0, 0))
    rec, s = drive(cpp, broker, d, tmp_path, sims, samples)
    assert rec is not None and rec[1] == want and rec[2] == want, (name, rec)
    counts = s.named("counts")[-1]
    gaps = 1 if "over 500 ms" in name or "long gap" in name else 0
    assert counts["gaps"] == gaps and counts["backwards"] == (1 if "backward" in name else 0), counts


def test_the_sub_millimetre_remainder_is_carried_not_dropped(cpp, broker, tmp_path, sims):
    d = make_store(tmp_path, a=(1, 0, 0))
    v = f32(0.01)
    rec, _s = drive(cpp, broker, d, tmp_path, sims, [(0.01, 0)] + [(0.01, STEP)] * 30)
    assert rec[1] == carry_total_mm([v] * 31) and rec[1] >= 14, rec


def test_a_speed_that_is_not_finite_or_over_1000_m_s_is_refused_and_counted_and_does_not_move_the_anchor(cpp, broker, tmp_path, sims):
    d = make_store(tmp_path, a=(1, 0, 0))
    rec, s = drive(cpp, broker, d, tmp_path, sims, [(10.0, 0), (10.0, STEP), (float("nan"), STEP), (2000.0, STEP), (10.0, STEP)])
    assert rec[1] == 500 + 1500 and s.named("counts")[-1]["speed_rejected"] == 2, (rec, s.named("counts"))


def test_a_held_speed_stamp_is_not_integrated_again(cpp, broker, tmp_path, sims):
    d = make_store(tmp_path, a=(1, 0, 0))
    s = make_sim(cpp, broker, d, tmp_path, sims)
    stamp_all(broker, 10.0, 0.0, WALL0)
    s.start()
    for _ in range(5):
        s.step()
    assert s.stop() == 0
    assert newest(d)[1] == 0 and s.named("counts")[-1]["gaps"] == 0


# ======================================================================================== group 2: the store

def test_init_makes_a_store_at_zero_in_a_private_directory_and_refuses_over_any_slot(cpp, tmp_path):
    d = tmp_path / "fresh"
    rc, events, err = cli(cpp, "init", "--state-dir", str(d))
    assert rc == 0 and events == [{"event": "init"}], (rc, err)
    assert read_slot(d, "a") == (1, 0, 0) and read_slot(d, "b") is None
    assert stat.S_IMODE(d.stat().st_mode) == 0o700
    for name in ("odo-a.json", "lock"):
        assert stat.S_IMODE((d / name).stat().st_mode) == 0o600, name
    assert sorted(p.name for p in d.iterdir()) == ["lock", "odo-a.json"]
    before = (d / "odo-a.json").read_bytes()
    rc, _ev, err = cli(cpp, "init", "--state-dir", str(d))
    assert rc == 1 and "a slot file exists" in err and (d / "odo-a.json").read_bytes() == before, (rc, err)
    (d / "odo-a.json").unlink()
    write_slot(d, "odo-b.json", "garbage\n")
    rc, _ev, err = cli(cpp, "init", "--state-dir", str(d))
    assert rc == 1 and "a slot file exists" in err and read_slot(d, "a") is None, (rc, err)
    (d / "odo-b.json").unlink()
    write_slot(d, "odo-a.json.bad-3", "kept\n")                                # a moved-aside file is no slot
    rc, _ev, err = cli(cpp, "init", "--state-dir", str(d))
    assert rc == 0 and read_slot(d, "a") == (1, 0, 0) and (d / "odo-a.json.bad-3").read_text() == "kept\n", err


def test_a_record_is_the_compact_sorted_json_with_its_sha256_over_the_rest(cpp, tmp_path):
    d = tmp_path / "fresh"
    init_store(cpp, d)
    text = (d / "odo-a.json").read_text()
    assert text == slot_text(1, 0, 0) and text.endswith("}\n")
    assert list(json.loads(text)) == ["format", "odo_mm", "seq", "sha256", "trip_mm"]


def test_the_directory_must_exist_be_private_and_the_callers_and_a_link_is_refused(cpp, tmp_path):
    rc, _ev, err = cli(cpp, "run", "--state-dir", str(tmp_path / "missing"))
    assert rc == 1 and "state directory" in err, (rc, err)
    loose = tmp_path / "loose"
    loose.mkdir()
    loose.chmod(0o755)
    for cmd in ("run", "reset-trip", "init"):
        rc, _ev, err = cli(cpp, cmd, "--state-dir", str(loose))
        assert rc == 1 and "mode 0700" in err, (cmd, rc, err)
    real = make_store(tmp_path, a=(1, 0, 0), name="real")
    (tmp_path / "link").symlink_to(real)
    rc, _ev, err = cli(cpp, "reset-trip", "--state-dir", str(tmp_path / "link"))
    assert rc == 1 and "not a directory" in err, (rc, err)
    assert str(tmp_path) not in err


@pytest.mark.skipif(sys.platform == "win32" or not hasattr(os, "geteuid") or os.geteuid() == 0, reason="needs a login that is not root")
@pytest.mark.parametrize("cmd", ["run", "reset-trip", "init"])
def test_a_directory_of_another_owner_is_refused(cpp, cmd):
    """The root directory is root's. Its owner is looked at before its mode, so the refusal is the owner's."""
    assert os.stat("/").st_uid != os.geteuid()
    rc, _ev, err = cli(cpp, cmd, "--state-dir", "/")
    assert rc == 1 and "not the caller's" in err, (rc, err)


@pytest.mark.parametrize("args", [(), ("run",), ("run", "--state-dir"), ("run", "--state-dir", "relative"), ("walk", "--state-dir", "/x"),
                                  ("run", "--state-dir", "/x", "--simulate", "fuel"), ("init", "--state-dir", "/x", "--simulate", "range"),
                                  ("run", "--state-dir", "/x", "--simulate", "range", "--simulate", "temp"),
                                  ("run", "--state-dir", "/x", "--state-dir", "/y"), ("reset-trip", "--state-dir", "/x", "extra")])
def test_a_command_line_not_of_the_forms_is_a_usage_error_with_nothing_started(cpp, args):
    rc, events, err = cli(cpp, *args)
    assert rc == 2 and events == [] and err.startswith("usage: sdv-car-state"), (rc, err)


@pytest.mark.parametrize("databroker", ["192.0.2.1:55555", "localhost:55555", "127.0.0.1", "127.0.0.1:0", "127.0.0.1:70000",
                                        "127.0.0.01:5", "[::1]:5", "dns:///127.0.0.1:5", "126" + ".0.0.1:5", "127.0.0.1:5x"])
def test_the_databroker_must_be_an_ipv4_loopback_host_and_port(cpp, tmp_path, databroker):
    d = make_store(tmp_path, a=(1, 0, 0))
    rc, events, err = cli(cpp, "run", "--state-dir", str(d), "--databroker", databroker)
    assert rc == 1 and events == [] and "loopback" in err, (rc, err)
    assert databroker not in err


A = (1, 1_000_000, 400_000)
B = (2, 2_000_000, 900_000)


def reset_trip_after(cpp, tmp_path, a_text=None, b_text=None, name="state"):
    """The store with both slot texts as given, then reset-trip: (rc, events, the directory)."""
    d = tmp_path / name
    d.mkdir(mode=0o700)
    d.chmod(0o700)
    for n, t in (("odo-a.json", a_text), ("odo-b.json", b_text)):
        if t is not None:
            write_slot(d, n, t)
    rc, events, _err = cli(cpp, "reset-trip", "--state-dir", str(d))
    return rc, events, d


def test_the_higher_sequence_wins_whichever_slot_holds_it_and_a_save_goes_to_the_older_slot(cpp, tmp_path):
    rc, _ev, d = reset_trip_after(cpp, tmp_path, slot_text(*A), slot_text(*B), "ab")
    assert rc == 0 and read_slot(d, "b") == B and read_slot(d, "a") == (3, 2_000_000, 0)            # b won; the save went to a
    rc, _ev, d = reset_trip_after(cpp, tmp_path, slot_text(5, 7_000_000, 70), slot_text(4, 6_000_000, 60), "ba")
    assert rc == 0 and read_slot(d, "a") == (5, 7_000_000, 70) and read_slot(d, "b") == (6, 7_000_000, 0)
    rc, _ev, d = reset_trip_after(cpp, tmp_path, slot_text(*A), None, "only-a")
    assert rc == 0 and read_slot(d, "a") == A and read_slot(d, "b") == (2, 1_000_000, 0)
    rc, _ev, d = reset_trip_after(cpp, tmp_path, None, slot_text(*B), "only-b")
    assert rc == 0 and read_slot(d, "b") == B and read_slot(d, "a") == (3, 2_000_000, 0)
    rc, _ev, _err = cli(cpp, "reset-trip", "--state-dir", str(d))                                   # alternates on and on
    assert rc == 0 and read_slot(d, "b") == (4, 2_000_000, 0) and read_slot(d, "a") == (3, 2_000_000, 0)


CUT = slot_text(*B)


@pytest.mark.parametrize("which", ["a", "b"])
def test_a_slot_cut_at_every_length_is_corrupt_moved_aside_never_deleted_and_the_other_is_used(cpp, tmp_path, which):
    good = (A, B)[1 if which == "a" else 0]
    cut_text = slot_text(*(A if which == "a" else B))
    n = len(cut_text)
    for length in range(n):
        blob = cut_text[:length]
        a_text, b_text = (blob, slot_text(*good)) if which == "a" else (slot_text(*good), blob)
        rc, events, d = reset_trip_after(cpp, tmp_path, a_text, b_text, "cut%s%d" % (which, length))
        assert rc == 0, (which, length, events)
        moved = [e for e in events if e.get("event") == "store-slot-corrupt"]
        assert moved == [{"event": "store-slot-corrupt", "slot": which, "moved": True, "kept_sequence": good[0]}], (length, events)
        bad = d / ("odo-%s.json.bad-%d" % (which, good[0]))
        assert bad.read_text() == blob, (which, length)                       # byte for byte, never deleted
        assert read_slot(d, "b" if which == "a" else "a") == good
        assert read_slot(d, which) == (good[0] + 1, good[1], 0), (which, length)        # the save went to the freed slot


def test_the_whole_record_without_its_newline_is_corrupt_too(cpp, tmp_path):
    rc, events, d = reset_trip_after(cpp, tmp_path, slot_text(*A), slot_text(*B)[:-1], "nonl")
    assert rc == 0 and events[0]["event"] == "store-slot-corrupt" and (d / "odo-b.json.bad-1").exists()


@pytest.mark.parametrize("which", ["a", "b"])
def test_every_flipped_bit_makes_a_slot_corrupt(cpp, tmp_path, which):
    rec = A if which == "a" else B
    good = B if which == "a" else A
    raw = slot_text(*rec).encode()
    for i in range(0, len(raw), 2):
        flipped = bytearray(raw)
        flipped[i] ^= 1 << (i % 7)
        text = flipped.decode("latin-1")
        a_text, b_text = (text, slot_text(*good)) if which == "a" else (slot_text(*good), text)
        d = tmp_path / ("flip%s%d" % (which, i))
        d.mkdir(mode=0o700)
        d.chmod(0o700)
        (d / "odo-a.json").write_bytes(a_text.encode("latin-1"))
        (d / "odo-b.json").write_bytes(b_text.encode("latin-1"))
        rc, events, _err = cli(cpp, "reset-trip", "--state-dir", str(d))
        assert rc == 0 and [e["slot"] for e in events if e.get("event") == "store-slot-corrupt"] == [which], (which, i, events)


def raw_record(body, with_sha=True):
    text = body_text(body)
    out = dict(body)
    if with_sha:
        out["sha256"] = hashlib.sha256(text.encode()).hexdigest()
    return body_text(out) + "\n"


GOOD_BODY = {"format": 1, "odo_mm": 5, "seq": 1, "trip_mm": 3}
WRONG_RECORDS = [
    ("a wrong format number", raw_record(dict(GOOD_BODY, format=2))),
    ("format 0", raw_record(dict(GOOD_BODY, format=0))),
    ("a sequence of 0", raw_record(dict(GOOD_BODY, seq=0))),
    ("the largest sequence, which no save can follow", raw_record(dict(GOOD_BODY, seq=2**63 - 1))),
    ("a negative odometer", raw_record(dict(GOOD_BODY, odo_mm=-1))),
    ("a negative trip", raw_record(dict(GOOD_BODY, trip_mm=-1))),
    ("an odometer past uint32 metres", raw_record(dict(GOOD_BODY, odo_mm=4294967295 * 1000 + 1))),
    ("a float odometer", raw_record(dict(GOOD_BODY, odo_mm=5.0))),
    ("a string odometer", raw_record(dict(GOOD_BODY, odo_mm="5"))),
    ("a missing key", raw_record({"format": 1, "odo_mm": 5, "seq": 1})),
    ("an extra key", raw_record(dict(GOOD_BODY, extra=1))),
    ("no sha256", raw_record(GOOD_BODY, with_sha=False)),
    ("a wrong sha256", body_text(dict(GOOD_BODY, sha256="0" * 64)) + "\n"),
    ("a sha256 that is no string", body_text(dict(GOOD_BODY, sha256=7)) + "\n"),
    ("a list", "[1,2]\n"),
    ("not JSON", "odo\n"),
    ("a record in other key order", json.dumps(dict(GOOD_BODY, sha256=hashlib.sha256(body_text(GOOD_BODY).encode()).hexdigest())) + "\n"),
]


@pytest.mark.parametrize("name, text", WRONG_RECORDS, ids=[w[0] for w in WRONG_RECORDS])
def test_a_record_off_the_format_is_corrupt_even_with_a_matching_sha256(cpp, tmp_path, name, text):
    rc, events, d = reset_trip_after(cpp, tmp_path, slot_text(*A), text)
    assert rc == 0 and [e["slot"] for e in events if e.get("event") == "store-slot-corrupt"] == ["b"], (name, events)


def test_a_slot_that_is_a_link_a_directory_or_too_large_is_corrupt(cpp, tmp_path):
    d = make_store(tmp_path, a=A, name="link")
    (d / "odo-b.json").symlink_to(d / "odo-a.json")
    rc, events, _err = cli(cpp, "reset-trip", "--state-dir", str(d))
    assert rc == 0 and [e["slot"] for e in events if e.get("event") == "store-slot-corrupt"] == ["b"] and read_slot(d, "a") == A
    d = make_store(tmp_path, a=A, name="dir")
    (d / "odo-b.json").mkdir()
    rc, events, _err = cli(cpp, "reset-trip", "--state-dir", str(d))
    assert rc == 0 and (d / "odo-b.json.bad-1").is_dir()
    d = make_store(tmp_path, a=A, name="big")
    write_slot(d, "odo-b.json", slot_text(*B) + " " * 5000)
    rc, events, _err = cli(cpp, "reset-trip", "--state-dir", str(d))
    assert rc == 0 and [e["slot"] for e in events if e.get("event") == "store-slot-corrupt"] == ["b"]


def test_a_second_corrupt_slot_does_not_overwrite_an_earlier_moved_aside_file(cpp, tmp_path):
    d = make_store(tmp_path, a=A, name="twice")
    write_slot(d, "odo-b.json", "first\n")
    write_slot(d, "odo-b.json.bad-1", "older\n")
    rc, _events, _err = cli(cpp, "reset-trip", "--state-dir", str(d))
    assert rc == 0 and (d / "odo-b.json.bad-1").read_text() == "older\n" and (d / "odo-b.json.bad-1.1").read_text() == "first\n"


def test_both_slots_corrupt_or_no_store_means_no_value_and_never_a_start_from_zero(cpp, tmp_path):
    d = make_store(tmp_path, a=None, name="bothbad")
    write_slot(d, "odo-a.json", "x\n")
    write_slot(d, "odo-b.json", slot_text(2, 5, 5)[:-3])
    before = {n: (d / n).read_bytes() for n in ("odo-a.json", "odo-b.json")}
    rc, _ev, err = cli(cpp, "reset-trip", "--state-dir", str(d))
    assert rc == 1 and "no valid store" in err
    assert {n: (d / n).read_bytes() for n in before} == before and sorted(p.name for p in d.iterdir()) == ["lock", "odo-a.json", "odo-b.json"]
    rc, _ev, err = cli(cpp, "init", "--state-dir", str(d))
    assert rc == 1 and "a slot file exists" in err
    d = make_store(tmp_path, name="none")
    rc, _ev, err = cli(cpp, "reset-trip", "--state-dir", str(d))
    assert rc == 1 and "no valid store" in err and not (d / "odo-a.json").exists() and not (d / "odo-b.json").exists()


def test_a_stale_temporary_file_is_ignored_and_the_next_save_replaces_it(cpp, tmp_path):
    d = make_store(tmp_path, a=A, name="tmp")
    write_slot(d, "odo-b.json.tmp", slot_text(9, 9, 9))
    rc, events, _err = cli(cpp, "reset-trip", "--state-dir", str(d))
    assert rc == 0 and events == [{"event": "trip-reset"}] and read_slot(d, "b") == (2, 1_000_000, 0)
    assert not (d / "odo-b.json.tmp").exists()


def test_reset_trip_zeroes_the_trip_and_keeps_the_odometer(cpp, tmp_path):
    d = make_store(tmp_path, a=(7, 123_456_789, 45_000), name="rt")
    rc, events, _err = cli(cpp, "reset-trip", "--state-dir", str(d))
    assert rc == 0 and events == [{"event": "trip-reset"}] and read_slot(d, "b") == (8, 123_456_789, 0)


def test_a_second_process_is_refused_by_the_lock_in_every_command(cpp, broker, tmp_path, sims):
    d = make_store(tmp_path, a=A)
    first = make_sim(cpp, broker, d, tmp_path, sims)
    first.start()
    for cmd in (("run", "--databroker", broker.target), ("reset-trip",), ("init",)):
        rc, events, err = cli(cpp, cmd[0], "--state-dir", str(d), *cmd[1:])
        assert rc == 1 and events == [] and "holds the state directory" in err, (cmd, rc, err)
    assert read_slot(d, "a") == A and read_slot(d, "b") is None
    assert first.stop() == 0
    rc, _ev, err = cli(cpp, "reset-trip", "--state-dir", str(d))                  # the lock goes with the process
    assert rc == 0, err


def test_the_lock_file_is_a_link_refused(cpp, tmp_path):
    d = make_store(tmp_path, a=A)
    (d / "lock").symlink_to(d / "odo-a.json")
    rc, _ev, err = cli(cpp, "reset-trip", "--state-dir", str(d))
    assert rc == 1 and "lock" in err and read_slot(d, "a") == A


# ======================================================================================== group 2b: the store in a run

def odo_pubs(pubs):
    return [p["value"] for p in pubs if p["path"] == P_ODO]


def test_the_start_record_names_what_is_simulated_and_the_store(cpp, broker, tmp_path, sims):
    for i, (args, sim) in enumerate([((), []), (("--simulate", "range"), ["range"]), (("--simulate", "temp"), ["temp"]),
                                     (("--simulate", "temp,range"), ["range", "temp"])]):
        d = make_store(tmp_path, a=A, name="s%d" % i)
        s = make_sim(cpp, broker, d, tmp_path, sims, *args)
        s.start()
        assert s.events[0] == {"event": "start", "program": "sdv-car-state", "simulated": sim, "store": "ok"}, s.events
        assert s.stop() == 0


def test_only_a_saved_value_is_published_and_a_save_comes_every_50_m_and_never_runs_the_display_backwards(cpp, broker, tmp_path, sims):
    """130 m/s is 6.5 m a step: a save at 8 intervals (52 m), then every 8, none of them on a step of the 1 Hz tick (the 20th and
    40th interval), so a published odometer that is the live one and not the saved one is ahead of the file at its tick."""
    d = make_store(tmp_path, a=(1, 1_000_000, 0))
    s = make_sim(cpp, broker, d, tmp_path, sims)
    stamp_all(broker, 130.0, 0.0, WALL0)
    s.start()
    seen = []
    saves = []
    for k in range(1, 60):
        pubs = s.feed_step(130.0, 0.0)
        seen += odo_pubs(pubs)
        rec = newest(d)
        saves.append(rec[0])
        for value in odo_pubs(pubs):
            assert value <= rec[1] // 1000, (k, value, rec)               # never ahead of what the file holds
        if k == 7:
            assert rec[0] == 1, rec                                       # 45.5 m: not yet
        if k == 8:
            assert rec[0] == 2 and rec[1] == 1_052_000, rec               # 52 m: saved
    assert seen == sorted(seen) and len(seen) >= 3 and seen[0] == 1000 and seen[-1] > 1000, seen
    assert saves[-1] == 8 and all(b - a in (0, 1) for a, b in zip(saves, saves[1:])), saves
    assert s.stop() == 0


def test_a_save_comes_every_10_s_while_the_distance_changed_and_at_sigterm(cpp, broker, tmp_path, sims):
    d = make_store(tmp_path, a=(1, 0, 0))
    s = make_sim(cpp, broker, d, tmp_path, sims)
    stamp_all(broker, 10.0, 0.0, WALL0)
    s.start()
    s.feed_step(10.0, 0.0)                                                # 0.5 m
    assert newest(d)[0] == 1
    s.feed_step(10.0, 0.0, extra=9_000 * MS)                              # 9 s later: a gap, no distance, no save yet
    assert newest(d) == (1, 0, 0)
    s.feed_step(10.0, 0.0, extra=0)                                       # 0.5 m more, still under 10 s since the start
    s.step(extra=1_100 * MS)                                              # now over 10 s since the start and the distance changed
    assert newest(d)[0] == 2 and newest(d)[1] == 1000, newest(d)
    s.feed_step(10.0, 0.0)
    s.feed_step(10.0, 0.0)
    assert newest(d)[0] == 2
    assert s.stop() == 0                                                  # SIGTERM saves what is dirty
    assert newest(d)[0] == 3 and newest(d)[1] == 1500, newest(d)


def test_a_run_that_stops_with_nothing_to_save_writes_nothing(cpp, broker, tmp_path, sims):
    d = make_store(tmp_path, a=A)
    s = make_sim(cpp, broker, d, tmp_path, sims)
    s.start()
    s.step()
    assert s.stop() == 0 and read_slot(d, "a") == A and read_slot(d, "b") is None


def test_a_restart_goes_on_from_the_saved_odometer_and_trip(cpp, broker, tmp_path, sims):
    d = make_store(tmp_path, a=(1, 5_000_000, 3_000_000))
    rec, _s = drive(cpp, broker, d, tmp_path, sims, [(20.0, 0)] + [(20.0, STEP)] * 10)
    assert rec == (2, 5_010_000, 3_010_000), rec
    s2 = make_sim(cpp, broker, d, tmp_path, sims, "--simulate", "range")
    s2.start()
    pubs = broker.new()
    assert odo_pubs(pubs) == [5010] and last_value(pubs, P_TRIP) == 3010 and last_value(pubs, P_RANGE) == 400_000 - 3010
    assert s2.stop() == 0


def test_the_slow_paths_are_written_once_a_second(cpp, broker, tmp_path, sims):
    d = make_store(tmp_path, a=A)
    s = make_sim(cpp, broker, d, tmp_path, sims, "--simulate", "range,temp")
    s.start()
    count = {p: 0 for p in (P_ODO, P_TRIP, P_RANGE, P_TEMP)}
    for _ in range(60):                                                  # 3 s of steps
        for p in s.step():
            if p["path"] in count:
                count[p["path"]] += 1
    assert all(3 <= n <= 4 for n in count.values()), count
    assert s.stop() == 0


def test_the_paths_are_written_with_the_databrokers_own_types_and_no_stamp_of_ours(cpp, broker, tmp_path, sims):
    d = make_store(tmp_path, a=(1, 2_500_000, 1_500_000))
    stamp_all(broker, 10.0, 5.0, WALL0)
    s = make_sim(cpp, broker, d, tmp_path, sims, "--simulate", "range,temp")
    s.start()
    got = {p["path"]: p for p in broker.published()}
    assert {p: (got[p]["kind"], got[p]["value"], got[p]["has_ts"]) for p in FIVE} == {
        P_AY: ("float", ay_of(10.0, 5.0), False), P_ODO: ("uint32", 2500, False), P_TRIP: ("uint32", 1500, False),
        P_RANGE: ("uint32", 398_500, False), P_TEMP: ("float", 15.0, False)}
    assert s.stop() == 0


@pytest.mark.parametrize("trip_mm, range_m", [(0, 400_000), (399_999_000, 1), (400_000_000, 0), (450_000_000, 0)])
def test_the_simulated_range_is_400_km_minus_the_trip_floored_at_zero_and_a_reset_is_a_full_tank(cpp, broker, tmp_path, sims, trip_mm,
                                                                                               range_m):
    d = make_store(tmp_path, a=(1, 900_000_000, trip_mm))
    s = make_sim(cpp, broker, d, tmp_path, sims, "--simulate", "range")
    s.start()
    assert last_value(broker.new(), P_RANGE) == range_m
    assert s.stop() == 0
    rc, _ev, _err = cli(cpp, "reset-trip", "--state-dir", str(d))
    assert rc == 0
    s = make_sim(cpp, broker, d, tmp_path, sims, "--simulate", "range")
    s.start()
    pubs = broker.new()
    assert last_value(pubs, P_RANGE) == 400_000 and last_value(pubs, P_TRIP) == 0
    assert s.stop() == 0


def test_range_and_temperature_are_not_written_without_their_option(cpp, broker, tmp_path, sims):
    for i, (args, extra) in enumerate([((), set()), (("--simulate", "range"), {P_RANGE}), (("--simulate", "temp"), {P_TEMP})]):
        d = make_store(tmp_path, a=A, name="o%d" % i)
        s = make_sim(cpp, broker, d, tmp_path, sims, *args)
        stamp_all(broker, 10.0, 5.0, WALL0)
        s.start()
        for _ in range(45):
            s.feed_step(10.0, 5.0)
        wrote = {p["path"] for p in broker.published()}
        assert wrote == {P_AY, P_ODO, P_TRIP} | extra, (args, wrote)
        assert s.stop() == 0
        broker.log.unlink()
        broker.seen = 0


@pytest.mark.parametrize("how", ["none", "bad"])
def test_without_a_valid_store_odometer_trip_and_range_stay_absent_and_lateral_and_temperature_go_on(cpp, broker, tmp_path, sims, how):
    d = make_store(tmp_path, name="st")
    if how == "bad":
        write_slot(d, "odo-a.json", "x\n")
        write_slot(d, "odo-b.json", slot_text(*A)[:-5])
    files = {n.name: n.read_bytes() for n in d.iterdir() if n.name != "lock"}
    stamp_all(broker, 10.0, 5.0, WALL0)
    s = make_sim(cpp, broker, d, tmp_path, sims, "--simulate", "range,temp")
    s.start()
    for _ in range(45):
        s.feed_step(10.0, 5.0)
    wrote = {p["path"] for p in broker.published()}
    assert wrote == {P_AY, P_TEMP}, wrote
    assert s.events[0]["store"] == how and s.named("distance-paths-off"), s.events
    assert s.stop() == 0
    assert {n.name: n.read_bytes() for n in d.iterdir() if n.name != "lock"} == files            # never started from 0 by itself


@pytest.mark.parametrize("step_no", [1, 2, 3, 4])
def test_a_kill_after_each_step_of_a_save_leaves_the_old_or_the_new_record_and_never_a_bad_one(cpp, broker, tmp_path, sims, step_no):
    d = make_store(tmp_path, a=(1, 1_000_000, 500_000))
    s = make_sim(cpp, broker, d, tmp_path, sims, env={"SDV_CARSTATE_TEST_FAULT": "stop:%d" % step_no})
    stamp_all(broker, 100.0, 0.0, WALL0)
    s.start()
    for _ in range(12):                                                  # the 10th interval is the 50 m save
        s.feed_step(100.0, 0.0)
        if s.proc.poll() is not None:
            break
    s.proc.wait(timeout=60)
    assert s.proc.returncode == 137, s.proc.returncode
    s.kill()
    a, b = read_slot(d, "a"), read_slot(d, "b")
    assert a == (1, 1_000_000, 500_000) and "bad" not in (a, b)
    if step_no <= 2:
        assert b is None and (d / "odo-b.json.tmp").exists()             # before the rename: the old record stands
    else:
        assert b == (2, 1_050_000, 550_000), b                           # after it: the new one
    broker.new()
    s2 = make_sim(cpp, broker, d, tmp_path, sims)
    s2.start()
    want = 1050 if step_no >= 3 else 1000
    assert odo_pubs(broker.new()) == [want]
    assert s2.stop() == 0


def drive_to_save(s, steps=11):
    pubs = []
    for _ in range(steps):
        pubs += s.feed_step(100.0, 0.0)
    return pubs


def test_a_save_that_fails_is_tried_again_at_the_next_step_three_in_a_row_stop_the_distance_paths_and_a_good_save_resumes_them(
        cpp, broker, tmp_path, sims):
    d = make_store(tmp_path, a=(1, 1_000_000, 0))
    s = make_sim(cpp, broker, d, tmp_path, sims, "--simulate", "range,temp", env={"SDV_CARSTATE_TEST_FAULT": "fail:4"})
    stamp_all(broker, 100.0, 0.0, WALL0)
    s.start()
    drive_to_save(s, 10)                                                 # the 10th interval: the first try fails
    assert read_slot(d, "a") == (1, 1_000_000, 0) and read_slot(d, "b") is None and (d / "odo-b.json.tmp").exists()
    assert not s.named("distance-paths-stopped")
    s.feed_step(100.0, 0.0)                                              # the second try, one step on, fails
    assert not s.named("distance-paths-stopped") and read_slot(d, "b") is None
    s.feed_step(100.0, 0.0)                                              # the third fails: the paths stop
    assert s.named("distance-paths-stopped") == [{"event": "distance-paths-stopped", "reason": "save-failed"}]
    pubs = s.feed_step(100.0, 0.0, extra=1_500 * MS)                     # the fourth fails; a slow tick: only the temperature
    assert not [p for p in pubs if p["path"] in (P_ODO, P_TRIP, P_RANGE)] and [p for p in pubs if p["path"] == P_TEMP], pubs
    assert newest(d) == (1, 1_000_000, 0), newest(d)
    assert not s.named("distance-paths-resumed")
    s.feed_step(100.0, 0.0)                                              # the fifth saves
    assert s.named("distance-paths-resumed") == [{"event": "distance-paths-resumed"}]
    rec = newest(d)
    assert rec[0] == 2 and rec[1] > 1_050_000, rec
    pubs = s.feed_step(100.0, 0.0, extra=1_500 * MS)
    assert odo_pubs(pubs) == [newest(d)[1] // 1000] and last_value(pubs, P_RANGE) is not None, (pubs, newest(d))
    s.stop()
    assert s.named("counts")[-1]["save_failed"] == 4


def test_one_failed_save_stops_nothing(cpp, broker, tmp_path, sims):
    d = make_store(tmp_path, a=(1, 1_000_000, 0))
    s = make_sim(cpp, broker, d, tmp_path, sims, env={"SDV_CARSTATE_TEST_FAULT": "fail:2"})
    stamp_all(broker, 100.0, 0.0, WALL0)
    s.start()
    drive_to_save(s, 12)
    assert not s.named("distance-paths-stopped") and newest(d)[0] == 2, (s.events, newest(d))
    assert s.stop() == 0


def test_a_read_only_directory_fails_the_saves_the_same_way_and_a_writable_one_recovers(cpp, broker, tmp_path, sims):
    if os.geteuid() == 0:
        skip_or_fail("a directory mode does not stop root")
    d = make_store(tmp_path, a=(1, 1_000_000, 0))
    s = make_sim(cpp, broker, d, tmp_path, sims)
    stamp_all(broker, 100.0, 0.0, WALL0)
    s.start()
    d.chmod(0o500)
    try:
        drive_to_save(s, 13)
        assert s.named("distance-paths-stopped") and newest(d) == (1, 1_000_000, 0), s.events
    finally:
        d.chmod(0o700)
    s.feed_step(100.0, 0.0)
    assert s.named("distance-paths-resumed") and newest(d)[0] == 2
    assert s.stop() == 0


# ======================================================================================== group 3: the fake databroker

def test_silence_stops_lateral_acceleration_and_not_the_odometer(cpp, broker, tmp_path, sims):
    d = make_store(tmp_path, a=(1, 7_000_000, 0))
    s = make_sim(cpp, broker, d, tmp_path, sims)
    stamp_all(broker, 20.0, 10.0, WALL0)
    s.start()
    broker.new()
    ay, odo = 0, 0
    for _ in range(60):                                                  # 3 s: the inputs' stamps never change
        for p in s.step():
            ay += p["path"] == P_AY
            odo += p["path"] == P_ODO
    assert ay == 0 and 2 <= odo <= 4, (ay, odo)
    assert newest(d) == (1, 7_000_000, 0)                                # the held speed adds no distance
    broker.unset(P_SPEED)
    broker.unset(P_YAW)
    ay = 0
    for _ in range(25):                                                  # no value at all
        pubs = s.step()
        ay += sum(p["path"] == P_AY for p in pubs)
    assert ay == 0
    stamp_all(broker, 20.0, 10.0, s.next_wall(), 0, 0)                   # the inputs return after a gap: written again, no distance
    assert [p["value"] for p in s.step() if p["path"] == P_AY] == [ay_of(20.0, 10.0)]
    assert s.stop() == 0
    assert newest(d)[1] == 7_000_000 and s.named("counts")[-1]["gaps"] == 1


def test_a_databroker_that_goes_and_comes_back_is_logged_once_each_way_and_written_to_again(cpp, broker, tmp_path, sims, grpc_python):
    d = make_store(tmp_path, a=(1, 3_000_000, 0))
    s = make_sim(cpp, broker, d, tmp_path, sims)
    stamp_all(broker, 20.0, 10.0, WALL0)
    s.start()
    broker.down(True)
    for _ in range(4):
        s.step()
    assert [e["state"] for e in s.named("databroker")] == ["lost"] and s.named("databroker")[0]["code"] == "UNAVAILABLE"
    broker.down(False)
    broker.set(P_SPEED, 20.0, s.next_wall())
    broker.set(P_YAW, 10.0, s.next_wall())
    pubs = s.step()
    assert [e["state"] for e in s.named("databroker")] == ["lost", "back"]
    assert [p["value"] for p in pubs if p["path"] == P_AY] == [ay_of(20.0, 10.0)]
    # a real restart: the process is gone and a new one listens on the same port
    port = broker.port
    broker.kill()
    for _ in range(3):
        s.step()
    broker.start(port)
    assert broker.port == port
    stamp_all(broker, 20.0, 12.0, s.next_wall())
    ay = []
    for _ in range(12):                                                  # a fresh channel is made at each failed step
        ay += [p["value"] for p in s.step() if p["path"] == P_AY]
        if ay:
            break
    assert ay == [ay_of(20.0, 12.0)], (ay, s.events)
    assert [e["state"] for e in s.named("databroker")] == ["lost", "back", "lost", "back"]
    assert s.stop() == 0


# ======================================================================================== group 4: the pinned databroker

def docker_ok():
    if not shutil.which("docker"):
        skip_or_fail("no docker")
    r = subprocess.run(["docker", "info"], capture_output=True, timeout=120)
    if r.returncode != 0:
        skip_or_fail("docker does not answer")


READ_SCRIPT = r'''
import json, sys
sys.dont_write_bytecode = True
import grpc
from kuksa.val.v2 import types_pb2, val_pb2, val_pb2_grpc
stub = val_pb2_grpc.VALStub(grpc.insecure_channel(sys.argv[1]))
out = {}
for path in sys.argv[2:]:
    dp = stub.GetValue(val_pb2.GetValueRequest(signal_id=types_pb2.SignalID(path=path)), timeout=10).data_point
    kind = dp.value.WhichOneof("typed_value")
    out[path] = [kind, getattr(dp.value, kind) if kind else None, dp.HasField("timestamp")]
print(json.dumps(out))
'''

PROVIDE_SCRIPT = r'''
import sys, time
sys.dont_write_bytecode = True
import grpc
from kuksa.val.v2 import types_pb2, val_pb2, val_pb2_grpc
stub = val_pb2_grpc.VALStub(grpc.insecure_channel(sys.argv[1]))
speed, yaw = float(sys.argv[2]), float(sys.argv[3])
paths = (("Vehicle.DualVm.Motion.LongitudinalVelocity", speed), ("Vehicle.AngularVelocity.Yaw", yaw))
print("ready", flush=True)
while True:
    for path, v in paths:
        stub.PublishValue(val_pb2.PublishValueRequest(signal_id=types_pb2.SignalID(path=path),
                          data_point=types_pb2.Datapoint(value=types_pb2.Value(float=v))), timeout=10)
    time.sleep(0.02)
'''


@pytest.fixture
def real_databroker(tmp_path):
    docker_ok()
    cat = GEN / "vss-databroker.json"
    if not cat.is_file():
        skip_or_fail("no generated sigsim catalogue at %s (python3 sdv/vss/generate.py)" % cat)
    u = images()["upstream"]["kuksa-databroker"]
    ref = "%s@%s" % (u["repo"], u["index_digest"])
    present = subprocess.run(["docker", "image", "inspect", "--format", "{{.Id}}", ref], capture_output=True, text=True, timeout=60)
    if present.returncode != 0:
        skip_or_fail("the pinned databroker image is not in the local store (nothing is pulled)")
    stage = tmp_path / "catalogue"
    stage.mkdir()
    shutil.copyfile(cat, stage / "catalogue.json")
    name = "sdv-carstate-test-%d" % os.getpid()
    run = subprocess.run(["docker", "run", "-d", "--rm", "--pull=never", "--name", name, "--read-only", "-v", "%s:/in:ro" % stage,
                          "-p", "127.0.0.1::55555", ref, "--vss", "/in/catalogue.json", "--address", "0.0.0.0", "--insecure"],
                         capture_output=True, text=True, timeout=300)
    assert run.returncode == 0, run.stderr[-1500:]
    try:
        port = None
        end = time.monotonic() + 60
        while time.monotonic() < end and port is None:
            out = subprocess.run(["docker", "port", name, "55555/tcp"], capture_output=True, text=True, timeout=30).stdout
            m = re.search(r"127\.0\.0\.1:(\d+)", out)
            if m:
                port = int(m.group(1))
            else:
                time.sleep(0.5)
        assert port is not None, "the databroker's port did not appear"
        while time.monotonic() < end:
            with socket.socket() as c:
                c.settimeout(1)
                if c.connect_ex(("127.0.0.1", port)) == 0:
                    break
            time.sleep(0.5)
        time.sleep(1.0)
        yield "127.0.0.1:%d" % port
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=120)


def test_the_five_paths_are_taken_by_the_pinned_databroker_with_the_right_typed_field_and_feed_v2_sends_the_five_slots(
        cpp, grpc_python, real_databroker, tmp_path):
    d = make_store(tmp_path, a=(1, 12_000_000, 3_000_000))
    py = [grpc_python, "-I", "-B"]
    provider = subprocess.Popen(py + ["-c", PROVIDE_SCRIPT, real_databroker, "40.0", "20.0"], stdout=subprocess.PIPE, text=True)
    car = None
    try:
        assert provider.stdout is not None and provider.stdout.readline().strip() == "ready"
        car = subprocess.Popen([str(cpp["real"]), "run", "--state-dir", str(d), "--databroker", real_databroker, "--simulate",
                                "range,temp"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=ENV)
        time.sleep(4.0)                                                  # 160 m at 40 m/s: saves at every 50 m
        assert car.poll() is None
        read = subprocess.run(py + ["-c", READ_SCRIPT, real_databroker, *FIVE], capture_output=True, text=True, timeout=120)
        assert read.returncode == 0, read.stderr[-1500:]
        got = json.loads(read.stdout)
        assert got[P_AY][0] == "float" and abs(got[P_AY][1] - 40.0 * 20.0 * math.pi / 180.0) < 1e-4 and got[P_AY][2]
        assert got[P_ODO][0] == "uint32" and got[P_ODO][1] >= 12_000 and got[P_TRIP][0] == "uint32"             # the actuator node too
        assert got[P_TRIP][1] >= 3_000 and got[P_RANGE][0] == "uint32" and abs(got[P_RANGE][1] - (400_000 - got[P_TRIP][1])) <= 100
        assert got[P_TEMP][0] == "float" and got[P_TEMP][1] == 15.0
        assert all(v[2] for v in got.values()), got                       # each stamped by the databroker
        udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        udp.bind(("127.0.0.1", 0))
        udp.settimeout(10)
        feeder = subprocess.Popen(py + [str(REPO / "sdv" / "cluster" / "feed.py"), "broker", "--bind", "127.0.0.1", "--to", "127.0.0.1",
                                        "--port", str(udp.getsockname()[1]), "--feed", "v2", "--databroker", real_databroker,
                                        "--seconds", "2"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        sys.path.insert(0, str(REPO / "sdv" / "cluster"))
        saved = sys.dont_write_bytecode
        sys.dont_write_bytecode = True
        try:
            import clfeed as cf
        finally:
            sys.dont_write_bytecode = saved
            sys.path.remove(str(REPO / "sdv" / "cluster"))
        last = None
        try:
            for _ in range(12):
                data, _addr = udp.recvfrom(4096)
                last = cf.decode2(data)
        except socket.timeout:
            pass
        feeder.wait(timeout=60)
        udp.close()
        assert last is not None, "the feeder sent no datagram"
        slots = {n: last.value(n) for n in ("a_y", "odo_m", "trip_m", "range_m", "temp")}
        assert all(v is not None for v in slots.values()), slots
        assert slots["odo_m"] >= 12_000 and abs(slots["range_m"] - (400_000 - slots["trip_m"])) <= 100 and slots["temp"] == 15.0, slots
        assert last.value("engage") is None and last.value("takeover") is None and last.value("takeover_left_ms") is None
    finally:
        provider.kill()
        provider.wait(timeout=30)
        if car is not None:
            car.send_signal(signal.SIGTERM)
            out, _err = car.communicate(timeout=60)
            assert car.returncode == 0
            events = [json.loads(ln) for ln in out.decode().splitlines()]
            assert events[0]["simulated"] == ["range", "temp"] and not [e for e in events if e["event"] == "publish-failed"], events
