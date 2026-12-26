"""test_sdv_vehicle.py -- sdv/vehicle: the config's rules, whose things `down` may stop, and whole runs of `up`, `status` and
`down` over stand-ins of every program and of docker. The real programs are run by hand (sdv/vehicle/README.md)."""
import hashlib
import importlib.util
import json
import os
import re
import shutil
import signal
import socket
import ssl
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

import pytest

REPO = Path(__file__).resolve().parent.parent
pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="sdv/vehicle runs on Linux (/proc, flock)")
if sys.platform == "linux":
    _spec = importlib.util.spec_from_file_location("sdv_vehicle", REPO / "sdv" / "vehicle" / "vehicle.py")
    assert _spec is not None and _spec.loader is not None
    vm: Any = importlib.util.module_from_spec(_spec)
    sys.modules["sdv_vehicle"] = vm
    _spec.loader.exec_module(vm)
    SCAN = vm.vhal_launch.scan_processes

STUB = r'''
"""Every program of the vehicle in one: the first word says which, STUB_* the ports and what goes wrong."""
import http.server, json, os, signal, socket, sys, threading, time
from pathlib import Path

name, args = sys.argv[1], sys.argv[2:]
env, db = os.environ, Path(os.environ["STUB_DIR"])
signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
if env.get("STUB_FAIL") == name:
    sys.exit("%s: cannot reach 10.1.2.3 with /secret/dir/key" % name)
rows = db / "docker.json"
if (db / ("ends-" + name)).exists():          # from now on it ends at every start
    sys.exit("%s: it ends" % name)

def put(path, text):                    # in one step: a reader never meets an empty file
    new = path.with_name(path.name + ".%d" % os.getpid())
    new.write_text(text)
    os.replace(new, path)

def add(cid, cname, label="", state="running"):
    all_rows = json.loads(rows.read_text())
    all_rows.append({"id": cid, "name": cname, "state": state, "run": label, "tap": "tap" in cname})
    put(rows, json.dumps(all_rows))

if name == "stack":
    line = {"args": args, "env": {k: v for k, v in env.items() if k.startswith(("SDV_", "GRPC_"))}}
    if "SDV_VSS_AUTH" in env:              # the databroker's tokens as the stack finds them
        line["tokens"] = json.loads((Path(env["SDV_VSS_AUTH"]) / "deployment.json").read_text())
    (db / "stack-line.json").write_text(json.dumps(line))
    if env.get("STUB_CUT"):
        os.kill(int(env["STUB_CUT"]), signal.SIGTERM)
        time.sleep(60)
    run = "20260101-" + args[args.index("--name") + 1]
    up = Path(env["SDV_RUNS"]) / run / "up"
    up.mkdir(parents=True)
    (up / "vss-witness.jsonl").write_text("")
    said = Path(env["SDV_CONSENT_DIR"]) / "consent.json"
    if "--standing" not in args and said.exists():
        add("id-recorder", "sdv-stack-recorder", run + "/up")
    for c in ["databroker", "witness"] + (["connector"] if "--connector" in args else []):
        add("id-" + c, "sdv-stack-" + c, run + "/up", "created" if c == "connector" and (db / "connector-waits").exists() else "running")
    sys.exit(0)
if name in ("feed", "backup"):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.connect(("127.0.0.2", int(env["STUB_" + name.upper()])))
if name == "drive-state":
    print('{"event":"state","engagement":0,"level":0}', flush=True)
if name in ("car-state", "drive-state"):
    s = socket.create_connection(("127.0.0.1", int(env["STUB_BROKER"])))
if name == "bridge":
    add("id-tap", "sdv-aaos-tap")
if name == "agent":
    report = Path(args[args.index("--report-dir") + 1]) / "report.json"
if name == "display":
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200); self.end_headers()
        def log_message(self, *a): pass
    server = http.server.HTTPServer(("127.0.0.1", int(args[args.index("--port") + 1])), H)
    threading.Thread(target=server.serve_forever, daemon=True).start()
frames = Path(env["STUB_NET"]) / "vcan0" / "statistics" / "rx_packets"
while True:
    if name == "drive" and not int((frames.parents[1] / "flags").read_text(), 16) & 1:
        sys.exit("vcan0 is down")
    if name == "drive":
        put(frames, str(time.monotonic_ns()))
        for w in Path(args[-1]).parent.glob("runs/*/up/vss-witness.jsonl"):
            os.utime(w)
    if name == "agent":
        put(report, '{"cockpit_link": "up"}')
    if name == "push":
        print('{"event":"live-sent"}', flush=True)
    time.sleep(0.05)
'''

DOCKER = r'''
import json, os, sys
from pathlib import Path
rows, a = Path(os.environ["STUB_DIR"]) / "docker.json", sys.argv[1:]
if os.environ.get("STUB_DOCKER_DOWN"):
    sys.exit(1)
got = json.loads(rows.read_text())
if a[0] == "ps":
    for f in [a[i + 1] for i, w in enumerate(a) if w == "--filter"]:
        got = [r for r in got if {"label=sdv.stack.run": bool(r["run"]), "label=sdv.aaos.tap": r["tap"],
                                  "label=sdv.aaos.motion": bool(r.get("launcher")),
                                  "label=sdv.ota.app": bool(r.get("app")), "status=running": r["state"] == "running",
                                  "name=^sdv-aaos-adb$": r["name"] == "sdv-aaos-adb",
                                  "name=^sdv-backup-node$": r["name"] == "sdv-backup-node"}[f]]
    print("".join("\t".join([r["id"], r["name"], r["state"], r["run"], r.get("adb", ""), r.get("launcher", ""),
                              r.get("net", "x-net")]) + "\n" for r in got), end="")
elif a[:2] == ["network", "ls"]:
    print("n1 20260101-another/up\nn2 " + "".join(sorted({r["run"] for r in json.loads((rows.parent / "stack-was").read_text())} - {""})))
elif a[0] == "network":
    (rows.parent / "networks-gone").open("a").write(" ".join(a[1:]) + "\n")
elif a[0] == "rm":
    if any(r["run"] for r in got):
        (rows.parent / "stack-was").write_text(json.dumps(got))
    rows.write_text(json.dumps([r for r in got if r["id"] not in a]))
elif a[0] in ("start", "stop"):
    if os.environ.get("STUB_DOCKER_STUCK"):
        sys.exit(1)
    rows.write_text(json.dumps([dict(r, state={"start": "running", "stop": "exited"}[a[0]]) if r["id"] == a[-1] else r for r in got]))
elif a[0] == "exec":          # the witness's container: no launcher in it, and `--has` answers what the test says (0: a speed is there)
    (Path(os.environ["STUB_DIR"]) / "exec-calls").open("a").write(" ".join(a[1:]) + "\n")
    answer = Path(os.environ["STUB_DIR"]) / "has-speed"
    sys.exit((1 if not os.environ.get("STUB_LAUNCHER") else 0) if "test" in a else int(answer.read_text()) if answer.exists() else 0)
elif a[0] == "logs":
    print(os.environ.get("STUB_LOGS", '{"event":"batch"}'))
'''


# vehicle.py as the part `watch` runs it: the program itself, with the names that the fixture has moved
PATCHED = """
import json, sys
from pathlib import Path
sys.path.insert(0, %r)
import vehicle, vehicle_watch
for k, v in json.loads(Path(%r).read_text()).items():
    setattr(vehicle_watch if hasattr(vehicle_watch, k) else vehicle, k, Path(v) if isinstance(v, str) else v)
vehicle.SELF = Path(__file__)
vehicle.vhal_launch.scan_processes = lambda _root: []
sys.exit(vehicle.main())
"""


# systemd's side: what a unit's word is lies in files; every call is written down
SYSTEMCTL = """#!/bin/sh
echo "$*" >> "$STUB_DIR/calls"
case "$*" in
"--user enable "*) [ ! -e "$STUB_DIR/no-enable" ] || exit 1; mkdir -p "$STUB_DIR/units/default.target.wants"
    ln -sf "$STUB_DIR/units/$3" "$STUB_DIR/units/default.target.wants/$3" ;;
"--user is-active "*) cat "$STUB_DIR/unit-word" 2>/dev/null || echo inactive ;;
"is-active "*) cat "$STUB_DIR/$2" 2>/dev/null || echo inactive ;;
"show -p LoadState,ActiveState "*) cat "$STUB_DIR/reconcile-show" 2>/dev/null || echo LoadState=not-found ;;
"is-system-running") cat "$STUB_DIR/system" 2>/dev/null || echo running ;;
"show "*) cat "$STUB_DIR/gate" 2>/dev/null || echo not-found ;;
esac
"""
LOGINCTL = """#!/bin/sh
echo "loginctl $*" >> "$STUB_DIR/calls"
case "$*" in
show-user*) [ -e "$STUB_DIR/lingers" ] && echo yes || echo no ;;
*enable-linger*) [ -e "$STUB_DIR/no-linger" ] || touch "$STUB_DIR/lingers" ;;
*disable-linger*) rm "$STUB_DIR/lingers" ;;
esac
"""


def free_port(kind: int) -> int:
    with socket.socket(socket.AF_INET, kind) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def script(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)


class Host:
    def __init__(self, tmp: Path, conf: Path) -> None:
        self.tmp, self.conf, self.rows = tmp, conf, tmp / "docker.json"

    def containers(self) -> List[Dict[str, Any]]:
        got: List[Dict[str, Any]] = json.loads(self.rows.read_text())
        return got

    def up(self, *more: str) -> int:
        rc: int = vm.main(["up", "--config", str(self.conf), "--wait", "20", *more])
        return rc

    def config(self) -> Dict[str, Any]:
        doc: Dict[str, Any] = json.loads(self.conf.read_text())
        return doc

    def write(self, doc: Dict[str, Any]) -> None:
        self.conf.write_text(json.dumps(doc))
        self.conf.chmod(0o600)

    def line(self) -> Dict[str, Any]:
        got: Dict[str, Any] = json.loads((self.tmp / "stack-line.json").read_text())
        return got

    def nothing_left(self) -> bool:
        gone = not (vm.STATE / "run.json").exists() and not vm.RUN.exists() and not any(c["run"] or c["tap"] for c in self.containers())
        return gone and not self.stand_ins()

    def stand_ins(self) -> List[int]:
        """The processes of this test's stand-ins."""
        found = []
        for p in Path("/proc").glob("[0-9]*/environ"):
            try:
                if ("STUB_DIR=%s" % self.tmp).encode() in p.read_bytes().split(b"\0"):
                    found.append(int(p.parent.name))
            except OSError:
                pass
        return found


@pytest.fixture
def host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Host]:
    """A tree of stand-ins, a config for it, a databroker that answers, and the module pointed at all of it."""
    tree, py = tmp_path / "tree", sys.executable
    (tmp_path / "stub.py").write_text(STUB, encoding="utf-8")
    (tmp_path / "docker.py").write_text(DOCKER, encoding="utf-8")
    run = "#!/bin/sh\nexec %s -B %s " % (py, tmp_path / "stub.py")
    script(tmp_path / "path" / "docker", "#!/bin/sh\nexec %s -B %s \"$@\"\n" % (py, tmp_path / "docker.py"))
    script(tmp_path / "path" / "taskset", "#!/bin/sh\nshift 2\nexec \"$@\"\n")
    script(tmp_path / "path" / "ping", "#!/bin/sh\n[ ! -e %s ]\n" % (tmp_path / "no-ping"))
    script(tmp_path / "path" / "sudo", "#!/bin/sh\nexit 1\n")
    script(tmp_path / "path" / "systemctl", SYSTEMCTL)
    script(tmp_path / "path" / "loginctl", LOGINCTL)
    script(tmp_path / "path" / "timedatectl", "#!/bin/sh\necho no\n")
    (tmp_path / "docker.service").write_text("active")
    script(tmp_path / "path" / "python3", '#!/bin/sh\ncase "$*" in *vhal_launch.py*) %s bridge "$@" ;; *cockpit_agent.py*) %s agent "$@" ;; esac\n'
           % (run.split("\n")[1], run.split("\n")[1]))
    script(tmp_path / "venv" / "bin" / "python", '#!/bin/sh\ncase "$*" in *play.py*) %s drive "$@" ;; *) %s stack "$@" ;; esac\n'
           % (run.split("\n")[1], run.split("\n")[1]))
    script(tree / "sdv/cluster/feeder-start.sh", run + 'feed "$@"\n')
    (tree / "sdv/cpp/drivestate").mkdir(parents=True)
    shutil.copy(REPO / "sdv/cpp/drivestate/drive-state-start.sh", tree / "sdv/cpp/drivestate")
    script(tree / "sdv/cpp/carstate/car-state-start.sh", run + 'car-state "$@"\n')
    script(tree / "sdv/timesync/time-check.sh", "echo 'orin: own'; echo 'guest: synced'; echo 'pi5: near'\n")
    (tree / "sdv-out/gen").mkdir(parents=True)
    (tree / "sdv-out/gen/manifest.json").write_text("{}")
    (tree / "sdv/stack").mkdir(parents=True)
    (tree / "sdv/stack/images.json").write_text(json.dumps({"connector": {"amd64": {"id": "sha256:c"}, "arm64": {"id": "sha256:c"}}}))
    for name, part in (("sdv-cluster-backup", "backup"), ("sdv-display-egress", "display"), ("sdv-cockpit-push", "push"),
                       ("sdv-drive-state", "drive-state"), ("sdv-stack-keeper", "keeper"),
                       ("sdv-car-state", "x"), ("sdv-app-status", "x")):
        script(tmp_path / "bin" / name, run + part + ' "$@"\n')
    script(tmp_path / "adb", "#!/bin/sh\necho \"$*\" >> %s-calls\n[ ! -e %s-offline ] || { echo 'error: device offline' >&2; exit 1; }\n"
           % (tmp_path / "adb", tmp_path / "adb"))
    pi5 = socket.create_server(("127.0.0.1", 0))                 # it answers on its adb port
    (tmp_path / "serial").write_text("127.0.0.1:%d\n" % pi5.getsockname()[1])
    (tmp_path / "device").mkdir()
    (tmp_path / "recording").mkdir()
    (tmp_path / "recording" / "sigsim.log").write_text("(1.0) vcan0 100#00\n(2.0) vcan0 100#01\n")
    (tmp_path / "state.jsonl").write_text("".join('{"t":%d,"type":"heartbeat"}\n' % t for t in range(50, 1000, 100)))
    script(tmp_path / "state-node", "#!/bin/sh\nexec sleep 1000\n")
    (tmp_path / "docker.json").write_text("[]")
    stats = tmp_path / "net" / "vcan0" / "statistics"
    stats.mkdir(parents=True)
    (stats / "rx_packets").write_text("0")
    (stats.parent / "flags").write_text("0x1003\n")

    broker = socket.create_server(("127.0.0.1", 0))
    kept: List[socket.socket] = []

    def serve() -> None:
        while True:
            try:
                c, _ = broker.accept()
            except OSError:
                return
            kept.append(c)
            threading.Thread(target=answer, args=(c,), daemon=True).start()

    def answer(c: socket.socket) -> None:
        try:
            if c.recv(1, socket.MSG_PEEK) == b"\x16":          # a TLS hello: the databroker of the test's token deployment
                tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                tls.load_cert_chain(tmp_path / "tokens" / "broker" / "tls.pem", tmp_path / "tokens" / "broker" / "tls.key")
                tls.set_alpn_protocols(["h2"])
                c = tls.wrap_socket(c, server_side=True)
                kept.append(c)
            c.sendall(b"\0\0\0\x04\0\0\0\0\0")
        except OSError:
            pass
    server = threading.Thread(target=serve, daemon=True)
    server.start()
    ports = {"BROKER_PORT": broker.getsockname()[1], "FEED_PORT": free_port(socket.SOCK_DGRAM), "BACKUP_PORT": free_port(socket.SOCK_DGRAM),
             "DISPLAY_PORT": free_port(socket.SOCK_STREAM)}
    for k, v in ports.items():
        monkeypatch.setattr(vm, k, v)
    taken = vm.port_taken
    monkeypatch.setattr(vm, "port_taken", lambda p: p != ports["BROKER_PORT"] and taken(p))          # the stand-in databroker runs all along
    state = tmp_path / "state"
    for k, p in (("REPO", tree), ("SDV", tree / "sdv"), ("STATE", state), ("CONSENT", state / "consent"), ("RUN", state / "run"),
                 ("LAST_LOG", state / "last-log"),
                 ("CONNECTOR_STARTS", tmp_path / "twin"),
                 ("USER_UNITS", tmp_path / "units"), ("MEASURING_HERE", state / "measuring"), ("TIME_STATE", tmp_path / "time-state"),
                 ("MARKERS", (state / "measuring", tmp_path / "measurement")), ("NET", tmp_path / "net"), ("FEEDER_LOCK", tmp_path / "feeder.lock")):
        monkeypatch.setattr(vm, k, p)
    (tmp_path / "patched.py").write_text(PATCHED % (str(REPO / "sdv" / "vehicle"), str(tmp_path / "names.json")), encoding="utf-8")
    names = {k: getattr(vm, k) for k in (*ports, "CONNECTOR_STARTS", "REPO", "SDV", "STATE", "CONSENT", "RUN", "NET")}
    (tmp_path / "names.json").write_text(json.dumps({k: str(v) if isinstance(v, Path) else v for k, v in
                                                     {**names, "SETTLE_S": 0.3, "FRESH_S": 1.5, "SLOW_LOOK_S": 0.5}.items()}))
    monkeypatch.setattr(vm, "SELF", tmp_path / "patched.py")
    monkeypatch.setattr(vm.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(vm, "FRESH_S", 1.5)
    monkeypatch.setattr(vm, "SETTLE_S", 0.3)
    monkeypatch.setattr(vm, "BOOT_LOOK_S", 0.1)
    monkeypatch.setattr(vm, "boot_id", lambda: "boot-1")
    (tmp_path / "time-state").write_text("own")
    monkeypatch.setattr(vm.vhal_launch, "scan_processes", lambda _root: [])          # other tests of this host may run a guest
    monkeypatch.setenv("PATH", "%s:%s" % (tmp_path / "path", os.environ["PATH"]))
    for k, p in (("STUB_DIR", tmp_path), ("STUB_NET", tmp_path / "net"), ("STUB_BROKER", ports["BROKER_PORT"]), ("STUB_FEED", ports["FEED_PORT"]),
                 ("STUB_BACKUP", ports["BACKUP_PORT"])):
        monkeypatch.setenv(k, str(p))
    h = Host(tmp_path, tmp_path / "vehicle.json")
    h.write({"format": 1, "role": "pc", "cpus": "3,5", "bin": str(tmp_path / "bin"),
             "addresses": {"orin": "127.0.0.1", "pi4": "127.0.0.2", "pi4_guest": "127.0.0.3"},
             "stack": {"venv": str(tmp_path / "venv"), "recording": str(tmp_path / "recording"), "images": "build"},
             "drive_state": {"node": str(tmp_path / "state-node")},           # a whole run has no real vcan0 for the player's start
             "feed": {"kind": "python", "venv": str(tmp_path / "venv")}, "car_state": {"state_dir": str(tmp_path / "car")},
             "cockpit": {"serial_file": str(tmp_path / "serial"), "state_dir": str(tmp_path / "agent"), "adb": str(tmp_path / "adb")},
             "connector": {"device_dir": str(tmp_path / "device")}})
    old = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)}
    try:
        yield h
    finally:
        for s, handler in old.items():
            signal.signal(s, handler)
        monkeypatch.delenv("STUB_DOCKER_DOWN", raising=False)
        try:
            if (state / "run.json").exists():
                vm.main(["down"])
        finally:                                   # whatever a test made of the run, its stand-ins do not outlive it
            for _ in range(100):
                left = h.stand_ins()
                for pid in left:
                    vm.send({pid}, signal.SIGKILL)
                if not left:
                    break
                time.sleep(0.05)
        # close() alone does not wake accept(): the thread would live on and take the next test's connections by the reused
        # descriptor, and drop them. shutdown() wakes it.
        pi5.close()
        broker.shutdown(socket.SHUT_RDWR)
        server.join()
        broker.close()
        for c in kept:
            c.close()


# --- whole runs over stand-ins --------------------------------------------------------------------------------------------

def test_up_status_one_part_killed_and_down(host: Host, capsys: pytest.CaptureFixture[str]) -> None:
    assert host.up() == 0
    assert "vehicle: up\n" in capsys.readouterr().out
    assert host.up() == 1 and "a vehicle is up already" in capsys.readouterr().err

    assert vm.main(["status"]) == 0
    text = capsys.readouterr().out
    rows = {ln[:11].strip(): ln[12:19].strip() for ln in text.splitlines()}
    assert {p for p, w in rows.items() if w == "off"} == {"connector", "scene", "adb-server", "app", "at boot", "recorder", "consent"}
    assert "failed" not in rows.values()
    assert set(rows) == set(vm.PARTS) | {"recorder", "consent", "app", "at boot", "Orin", "Pi 4", "Pi 4 guest", "Pi 5"}
    assert "clock: own" in text and "clock: synced" in text and "clock: near" in text
    assert str(host.tmp) not in text and "127.0.0" not in text

    os.kill(int((vm.RUN / "log" / "watch.pid").read_text()), signal.SIGKILL)          # which would start the next one again
    os.kill(int((vm.RUN / "log" / "backup.pid").read_text()), signal.SIGKILL)
    host.rows.write_text(json.dumps([dict(c, state="exited") if c["name"] == "sdv-stack-witness" else c for c in host.containers()]))
    (host.tmp / "no-ping").write_text("")
    time.sleep(0.5)
    assert vm.main(["status"]) == 1
    text = capsys.readouterr().out
    failed = {ln[:11].strip(): ln[20:] for ln in text.splitlines() if ln[12:19].strip() == "failed"}
    assert set(failed) == {"backup", "watch", "stack", "Pi 4", "Pi 4 guest"}
    assert failed["backup"] == "it was ended by signal 9" and failed["stack"] == "not running: sdv-stack-witness"

    # another run's things, made meanwhile, are not this one's to stop
    other = {"id": "id-other", "name": "sdv-stack-other", "state": "running", "run": "20260101-replay/up", "tap": False}
    host.rows.write_text(json.dumps(host.containers() + [other]))
    stranger = subprocess.Popen(["sleep", "60"], env={vm.RUN_ENV: "0" * 12, vm.PART_ENV: "feed", "PATH": os.environ["PATH"]})
    try:
        assert vm.main(["down"]) == 0
        assert stranger.poll() is None and host.containers() == [other]
    finally:
        stranger.kill()
        stranger.wait()
    assert (host.tmp / "networks-gone").read_text() == "rm n2\n", "the network of this run's databroker and no other"
    host.rows.write_text("[]")
    assert host.nothing_left() and sorted(p.name for p in vm.STATE.iterdir()) == ["consent", "last-log", "lock"]
    capsys.readouterr()
    assert vm.main(["down"]) == 0 and "nothing of this program's is up" in capsys.readouterr().out


def mains(*parts: str) -> Dict[str, int]:
    return {p: int((vm.RUN / "log" / (p + ".pid")).read_text()) for p in parts}


def until(done: Any, what: str, limit: float = 60.0) -> None:
    end = time.monotonic() + limit
    while not done():
        assert time.monotonic() < end, what + "\n" + (vm.RUN / "log" / "watch.log").read_text()
        time.sleep(0.05)


def noted(part: str) -> Dict[str, Any]:
    got: Dict[str, Any] = vm.watch_notes().get(part, {"word": "", "tries": 0, "times": 0})
    return got


PROCESSES = ("keeper", "drive-state", "drive", "car-state", "feed", "backup", "display", "bridge", "agent", "push")


def test_each_part_that_is_killed_comes_back_alone_and_down_leaves_nothing(host: Host, capsys: pytest.CaptureFixture[str]) -> None:
    assert host.up() == 0
    for part in PROCESSES:
        before = mains(*PROCESSES)
        os.kill(before[part], signal.SIGKILL)
        until(lambda p=part: noted(p) == {"word": "", "tries": 1, "times": 1}, part)
        after = mains(*PROCESSES)
        assert {p for p in PROCESSES if before[p] != after[p]} == {part}, "no other part is touched"
        assert vm.Vehicle(vm.read_run()).runs(part)
    word = vm.read_run()["word"]
    wrappers = [p for p in vm.own_processes(word) if (Path("/proc") / str(p) / "cmdline").read_bytes().startswith(b"/bin/sh\0-c\0b=$1")]
    assert len(wrappers) == len(PROCESSES) + 1, "one of each, and the watch"
    assert sum(c["tap"] for c in host.containers()) == 1, "the tap of the bridge that was killed is gone"
    capsys.readouterr()
    until(lambda: vm.main(["status"]) == 0, "every part is live again")
    assert "feed started again 1 time" in rows_of(capsys.readouterr().out)["watch"]
    assert vm.main(["down"]) == 0 and host.nothing_left()


def test_a_part_that_ends_at_every_start_stays_down_and_is_named(host: Host, capsys: pytest.CaptureFixture[str]) -> None:
    names = json.loads((host.tmp / "names.json").read_text())
    (host.tmp / "names.json").write_text(json.dumps(dict(names, TRIES=3)))
    assert host.up() == 0
    others = [p for p in PROCESSES if p != "feed"]
    before = mains(*others)
    (host.tmp / "ends-feed").touch()
    os.kill(mains("feed")["feed"], signal.SIGKILL)
    until(lambda: noted("feed")["word"] == "spent", "the tries end")
    assert noted("feed")["times"] == 3 and mains(*others) == before
    capsys.readouterr()
    assert vm.main(["status"]) == 1
    rows = rows_of(capsys.readouterr().out)
    assert rows["feed"] == "failed  it ended with exit status 1: feed: it ends; the tries to start it again are spent, so it stays down"
    assert [p for p in vm.PARTS if rows[p].startswith("failed")] == ["feed"]
    assert vm.main(["down"]) == 0 and host.nothing_left()


def test_down_ends_the_watch_first_and_nothing_comes_back(host: Host, capsys: pytest.CaptureFixture[str]) -> None:
    """Every part is killed just before, so the watch is in the middle of its starts."""
    assert host.up() == 0
    for pid in mains(*PROCESSES).values():
        os.kill(pid, signal.SIGKILL)
    until(lambda: any(noted(p)["times"] for p in PROCESSES), "it has begun")
    assert vm.main(["down"]) == 0
    time.sleep(1.5)
    assert host.nothing_left()


def test_what_the_watch_started_is_not_taken_for_the_watch(host: Host, capsys: pytest.CaptureFixture[str]) -> None:
    assert host.up() == 0
    os.kill(mains("display")["display"], signal.SIGKILL)
    until(lambda: noted("display") == {"word": "", "tries": 1, "times": 1}, "display")
    pid = mains("display")["display"]
    os.kill(pid, signal.SIGSTOP)
    try:
        time.sleep(0.3)
        capsys.readouterr()
        assert vm.main(["status"]) == 1
        rows = rows_of(capsys.readouterr().out)
        assert "halted" in rows["display"] and rows["watch"].startswith("live")
        assert pid not in vm.own_processes(vm.read_run()["word"], "watch"), "`down` kills what it finds here"
    finally:
        os.kill(pid, signal.SIGCONT)
    assert vm.main(["down"]) == 0 and host.nothing_left()


def test_a_part_that_was_halted_is_one_line_of_the_watch_and_its_return_another(host: Host) -> None:
    names = json.loads((host.tmp / "names.json").read_text())
    (host.tmp / "names.json").write_text(json.dumps(dict(names, HANG_LOOK_S=0.5, HANG_HELD_S=1.0)))
    assert host.up() == 0

    def said() -> List[str]:
        return [ln.partition(": ")[2] for ln in (vm.RUN / "log" / "watch.log").read_text().splitlines() if " work" in ln]
    time.sleep(4)
    assert said() == [], "a vehicle that is well has nothing said of it"
    pid = mains("backup")["backup"]
    os.kill(pid, signal.SIGSTOP)
    try:
        until(lambda: len(said()) == 1, "it is said")
        time.sleep(3)
    finally:
        os.kill(pid, signal.SIGCONT)
    until(lambda: len(said()) == 2, "so is its return")
    assert said() == ["backup does not work: it is there, but it was halted (SIGSTOP)", "backup works again"]
    os.kill(mains("feed")["feed"], signal.SIGKILL)
    until(lambda: noted("feed") == {"word": "", "tries": 1, "times": 1}, "it still starts what ends")
    assert vm.main(["down"]) == 0 and host.nothing_left()


def test_which_rows_are_a_parts_own_fault(host: Host, monkeypatch: pytest.MonkeyPatch) -> None:
    v = orin(host)
    v.run["parts"] = ["stack", "keeper", "drive", "feed", "backup", "display", "drive-state", "bridge", "agent", "push", "watch"]
    v.cockpit = dict(v.cockpit, serial_file=str(host.tmp / "serial"))
    rows: Dict[str, str] = {}
    is_ = {"bus": True, "broker": True, "frames": True, "pi5": True}
    monkeypatch.setattr(v, "fault", lambda part: rows.get(part, ""))
    monkeypatch.setattr(v, "there", lambda part: part != "feed" or is_.get("feed", True))
    notes: Dict[str, Any] = {}
    monkeypatch.setattr(vm, "watch_notes", lambda: notes)
    monkeypatch.setattr(vm, "bus_is_up", lambda: is_["bus"])
    monkeypatch.setattr(vm, "broker_answers", lambda *_a: is_["broker"])
    monkeypatch.setattr(vm, "frames_come", lambda _w: is_["frames"])
    monkeypatch.setattr(vm, "port_answers", lambda *_a: is_["pi5"])
    judged = ["keeper", "drive", "feed", "backup", "display", "drive-state", "bridge", "agent", "push"]
    assert v.hangs() == dict.fromkeys(judged, "")
    rows.update(keeper="sdv-stack-keeper: x: the tries are spent, it stays as it is", feed="its reads of the databroker fail, so it sends nothing")
    rows["drive-state"] = "whether the automation has the car is not known: nothing takes this car for parked"
    assert v.hangs() == dict({p: "" for p in judged if p != "keeper"}, feed="does not work: " + rows["feed"],
                             **{"drive-state": "does not work: " + rows["drive-state"]})
    rows["push"] = "the clock was set back, so the age of its last send is not known"
    assert "push" not in v.hangs()
    del rows["push"]
    rows["keeper"] = "sdv-stack-keeper: the tokens could not be renewed: the key is not the deployment's"
    assert "keeper" not in v.hangs(), "that has a record of its own, not-renewed"
    rows["keeper"] = "it is there, but it was halted (SIGSTOP)"
    assert v.hangs()["keeper"] == "does not work: " + rows["keeper"]
    del rows["keeper"]
    is_["feed"] = False
    assert "feed" not in v.hangs(), "one that ended has its own line"
    is_["feed"] = True
    # one that stands still because another does is not the fault
    rows.clear()
    is_["frames"] = False
    rows.update(drive="it runs, but no frames appear on vcan0", feed=vm.NO_VALUES,
                backup=vm.NO_FRAMES, display=vm.NO_FRESH_PAGE, bridge=vm.NO_VALUES)
    assert {p: w for p, w in v.hangs().items() if w} == {"drive": "does not work: it runs, but no frames appear on vcan0"}
    v.run["parts"].remove("drive")
    assert {p: w for p, w in v.hangs().items() if w} == {}, "a source that never sent is no loss"
    is_["frames"] = True
    v.hangs()
    is_["frames"] = False
    assert {p: w for p, w in v.hangs().items() if w} == {"can": "is silent: no frames come on vcan0"}
    # the Pi 5 away is one loss, whatever of the cockpit's parts tells of it
    rows.clear()
    is_.update(frames=True, pi5=False)
    rows.update(bridge="it lost the Pi 5 and tries again", agent="the cockpit agent gets no answer from the Pi 5 over adb",
                push="its last send failed")
    assert {p: w for p, w in v.hangs().items() if w} == {"bridge": "is away: the Pi 5 does not answer"} and "push" not in v.hangs()
    is_["pi5"] = True
    assert {p: w for p, w in v.hangs().items() if w} == {"bridge": "is away: the bridge lost it"}, "adb refuses it"
    rows["bridge"] = ""
    assert v.hangs()["agent"].startswith("does not work: ")
    notes["bridge"] = {"word": "waits"}                       # the watch has said it
    assert not {"bridge", "agent", "push"} & set(v.hangs())
    notes.clear()
    notes["adb-server"] = {"word": "spent"}
    assert not {"bridge", "agent", "push"} & set(v.hangs()), "its end has a record"
    # what goes with the drive
    notes.clear()
    rows.clear()
    v.run["parts"] += ["drive", "scene", "connector"]
    rows["scene"], rows["drive-state"] = "it waits for the drive to begin, or holds no socket to the Pi 4", "whether it has the car is not known: x"
    assert v.hangs()["scene"] and v.hangs()["drive-state"]
    notes["drive"] = {"word": "spent"}
    assert not {"scene", "drive-state"} & set(v.hangs())
    rows["connector"] = vm.NO_TWIN[0]
    assert v.hangs()["connector"] == "is away: " + vm.NO_TWIN[0]
    for what in ("bus", "broker"):
        is_[what] = False
        assert v.hangs() == {}
        is_[what] = True


def test_a_loss_of_vcan0_between_two_looks_begins_the_silence_anew(host: Host, monkeypatch: pytest.MonkeyPatch) -> None:
    went = [False]

    class Bus:
        sock: Any = object()

        def went(self) -> bool:
            return went[0]

        def close(self) -> None:
            went[0] = False
    said: List[str] = []
    v = orin(host)
    vm.STATE.mkdir()
    vm.save_run(v.run)
    monkeypatch.setattr(vm, "BusWatch", Bus)
    monkeypatch.setattr(vm.Vehicle, "hangs", lambda _v: {"can": "is silent: x", "feed": "does not work: x"})
    looks = vm.HangLooks(vm.vehicle_watch.Hangs(said.append))
    for _ in range(4):
        looks.look()
    assert said == ["can is silent: x", "feed does not work: x"]
    went[0] = True
    for _ in range(4):
        looks.look()
    assert said[2:] == ["can is silent: x"]


def test_a_databroker_on_the_hosts_network_is_said_by_up_and_status(host: Host, capsys: pytest.CaptureFixture[str]) -> None:
    word = "its databroker has the host's network, so after an end its port is held for a minute"
    assert host.up() == 0 and word not in capsys.readouterr().out
    rows = json.loads(host.rows.read_text())
    host.rows.write_text(json.dumps([dict(r, net="host") for r in rows]))
    assert vm.main(["status"]) == 0
    assert rows_of(capsys.readouterr().out)["stack"].endswith("; " + word)
    assert vm.main(["down"]) == 0


def test_a_second_watch_ends_and_the_first_goes_on(host: Host) -> None:
    assert host.up() == 0
    before = mains("watch")
    second = subprocess.run([sys.executable, "-B", str(vm.SELF), "_watch"], capture_output=True, text=True, timeout=20)
    assert second.returncode == 1 and "watches this vehicle already" in second.stderr
    os.kill(mains("feed")["feed"], signal.SIGKILL)
    until(lambda: noted("feed") == {"word": "", "tries": 1, "times": 1}, "feed")
    assert mains("watch") == before


def test_while_an_up_or_a_down_is_at_work_nothing_is_started(host: Host) -> None:
    assert host.up() == 0
    with vm.lock():
        os.kill(mains("feed")["feed"], signal.SIGKILL)
        time.sleep(2)
        assert noted("feed")["times"] == 0
    until(lambda: noted("feed")["times"] == 1, "and once it is over it is")


def test_status_says_that_an_up_is_at_work_before_it_has_written_its_run(host: Host, capsys: pytest.CaptureFixture[str]) -> None:
    assert vm.main(["status"]) == 1 and "is at work" not in capsys.readouterr().out
    with vm.lock():
        assert vm.main(["status"]) == 1 and "an `up` or a `down` is at work" in capsys.readouterr().out


def test_status_says_when_nobody_starts_a_part_again(host: Host, capsys: pytest.CaptureFixture[str]) -> None:
    assert host.up() == 0
    vm.keep_notes({"feed": {"word": "again", "tries": 0, "times": 0}})
    os.kill(mains("watch")["watch"], signal.SIGKILL)
    os.kill(mains("feed")["feed"], signal.SIGKILL)
    time.sleep(1)
    capsys.readouterr()
    assert vm.main(["status"]) == 1
    rows = rows_of(capsys.readouterr().out)
    assert rows["watch"].startswith("failed") and rows["feed"].endswith("nothing starts it again, as `watch` does not run")
    assert vm.main(["down"]) == 0 and host.nothing_left()


def test_the_connectors_container_is_started_again(host: Host, monkeypatch: pytest.MonkeyPatch) -> None:
    assert host.up("--connector") == 0
    host.rows.write_text(json.dumps([dict(c, state="exited") if "connector" in c["name"] else c for c in host.containers()]))
    until(lambda: noted("connector") == {"word": "", "tries": 1, "times": 1}, "the connector")
    assert next(c["state"] for c in host.containers() if "connector" in c["name"]) == "running"
    monkeypatch.setenv("STUB_DOCKER_DOWN", "1")
    assert vm.Vehicle(vm.read_run()).there("connector") is None, "a Docker that does not answer says nothing of its container"


def test_a_connector_that_may_not_start_yet_holds_no_screen_up_and_is_started_when_it_may(host: Host, monkeypatch: pytest.MonkeyPatch,
                                                                                          capsys: pytest.CaptureFixture[str]) -> None:
    """`up` soon after the last one: everything else is up at once, `up` says that the connector is not, and `watch` starts it by the
    connector's own rule for two starts."""
    (host.tmp / "connector-waits").touch()
    stamp = vm.CONNECTOR_STARTS / "started.json"
    stamp.parent.mkdir()
    last = int((time.time() - vm.vehicle_watch.SPACED["connector"] + 12) * 1000)
    stamp.write_text(json.dumps({"started_ms": last}))
    begun = time.monotonic()
    assert host.up("--connector") == 3
    assert time.monotonic() - begun < 10, "nothing waits for the cloud"
    out = capsys.readouterr().out
    assert "the vehicle starts without it" in out
    rows = rows_of(out)
    assert {p for p, w in rows.items() if w.startswith("failed")} == {"connector"} and "last one" in rows["connector"], out

    def state() -> str:
        return next(str(c["state"]) for c in host.containers() if "connector" in c["name"])
    assert state() == "created" and json.loads(stamp.read_text())["started_ms"] == last
    until(lambda: state() == "running", "the connector", 20)
    assert json.loads(stamp.read_text())["started_ms"] >= last + 1000 * vm.vehicle_watch.SPACED["connector"], "and that start is on record"
    until(lambda: noted("connector")["word"] == "", "its start holds")
    said = (vm.RUN / "log" / "watch.log").read_text()
    assert "connector has ended" not in said and "connector: " not in said, "no loss for the fault record: " + said


def test_the_drive_takes_the_street_and_the_state_with_it_and_each_of_them_comes_back_alone(host: Host) -> None:
    """The three play one drive. A street or a state that is started again enters the play that goes on; after a new start of the player both
    begin with it."""
    scene_files(host, SCENE)
    host.write(dict(host.config(), drive_state={"recording": str(host.tmp / "state.jsonl")}))
    said = host.tmp / "lines"
    for name in ("sdv-scene-send", "sdv-drive-state"):
        script(host.tmp / "bin" / name, '#!/bin/sh\necho "$0 $*" >> %s\nexec sleep 1000\n' % said)

    def lines(name: str) -> List[str]:
        return [ln for ln in said.read_text().splitlines() if name in ln.split()[0]] if said.exists() else []
    assert host.up("--wait", "0", "--without", "cockpit") == 3
    until(lambda: len(lines("scene")) == 1 and len(lines("state")) == 1, "both begin with the player")
    began = (vm.RUN / "play.began").read_text()
    for part, name in (("scene", "scene"), ("drive-state", "state")):
        before = mains("scene", "drive-state", "drive")
        os.kill(before[part], signal.SIGKILL)
        until(lambda n=name: len(lines(n)) == 2, part)
        assert {p for p, pid in mains(*before).items() if pid != before[p]} == {part}
    assert lines("scene")[1].endswith("--began-ns " + began) and "drive-state.rest" in lines("state")[1]
    until(lambda: noted("drive-state")["word"] == "", "it is up")
    before = mains("scene", "drive-state", "drive")
    os.kill(before["drive"], signal.SIGKILL)
    until(lambda: len(lines("scene")) == 3 and len(lines("state")) == 3, "both begin with the new player")
    assert not set(mains(*before).values()) & set(before.values())
    assert int(lines("scene")[2].split()[-1]) > int(began) and "drive-state.jsonl" in lines("state")[2]
    assert vm.main(["down"]) == 0 and host.nothing_left()


def test_after_a_loss_of_the_bus_the_street_and_the_state_begin_anew_with_the_player(host: Host, capsys: pytest.CaptureFixture[str]) -> None:
    """The player begins its log again after it, so what goes with the old play tells of another moment. One of the two that was gone
    meanwhile begins with it too."""
    scene_files(host, SCENE)
    host.write(dict(host.config(), drive_state={"recording": str(host.tmp / "state.jsonl")}))
    said = host.tmp / "lines"
    for name in ("sdv-scene-send", "sdv-drive-state"):
        script(host.tmp / "bin" / name, '#!/bin/sh\necho "$0 $*" >> %s\nexec sleep 1000\n' % said)

    def lines(name: str) -> List[str]:
        return [ln for ln in said.read_text().splitlines() if name in ln.split()[0]] if said.exists() else []
    flags = vm.NET / "vcan0" / "flags"
    assert host.up("--wait", "0", "--without", "cockpit") == 3
    until(lambda: len(lines("scene")) == 1 and len(lines("state")) == 1, "both begin with the player")
    for n in (2, 3):
        began, before = (vm.RUN / "play.began").read_text(), mains("scene", "drive-state", "drive", "display")
        flags.write_text("0x1002\n")
        until(lambda: noted("drive")["word"] == "waits", "the drive waits for the bus")
        capsys.readouterr()
        vm.main(["status"])
        assert rows_of(capsys.readouterr().out)["drive"] == "failed  vcan0 is down: it is started when that is over"
        if n == 3:
            os.kill(mains("scene")["scene"], signal.SIGKILL)
            until(lambda: noted("scene") == {"word": "", "tries": 1, "times": 1}, "the scene waits again")
        assert len(lines("scene")) == len(lines("state")) == n - 1
        flags.write_text("0x1003\n")
        until(lambda n=n: len(lines("scene")) == n and len(lines("state")) == n, "both begin with the new play")  # type: ignore[misc]
        after = mains(*before)
        assert {p for p in before if after[p] == before[p]} == {"display"} and (vm.RUN / "play.began").read_text() != began
        assert abs(int(lines("scene")[-1].split()[-1]) - int((vm.RUN / "play.began").read_text())) < 10**9, "each of the two saw the first frame"
        assert "drive-state.jsonl" in lines("state")[-1]
        until(lambda: noted("drive")["word"] == "", "the drive is up")
    assert vm.main(["down"]) == 0 and host.nothing_left()


def test_a_bus_that_goes_again_and_again_costs_the_drive_no_try(host: Host) -> None:
    v = orin(host)
    (vm.RUN / "log").mkdir(parents=True)
    for rc, lost in ((None, False), (1, False), (vm.BUS_LOST, True)):
        if rc is not None:
            (vm.RUN / "log" / "drive.rc").write_text(str(rc))
        assert v.not_its_own("drive") == lost and not v.not_its_own("feed")


def test_a_frame_makes_a_start_and_an_interface_that_is_made_anew_does_not(host: Host) -> None:
    frames = vm.NET / "vcan0" / "statistics" / "rx_packets"
    frames.write_text("70\n")
    p = vm.Player()
    p.since -= 1.0
    frames.unlink()
    assert not p.begins()
    frames.write_text("0\n")
    assert not p.begins() and p.quiet()
    frames.write_text("1\n")
    assert p.begins()


def test_a_state_that_enters_a_play_knows_what_a_live_one_would_be_told() -> None:
    (limit,) = re.findall(r"HEARTBEAT_MAX_NS = (\d+) \*", (REPO / "sdv/cpp/drivestate/drive_core.hpp").read_text(encoding="utf-8"))
    assert vm.BEAT_MAX_MS == int(limit)

    def rest(recs: List[Any], at: int) -> List[Any]:
        text = "".join(json.dumps(dict({"t": t, "type": k}, **({"v": v} if v else {}))) + "\n" for t, k, v in recs)
        return [(r["t"], r["type"], r.get("v", 0)) for r in map(json.loads, vm.rest_of(text, at).splitlines())]
    beats = [(t, "heartbeat", 0) for t in range(0, 1100, 100)]
    recs = sorted([*beats, (10, "mode", 1), (20, "mrm", 1), (510, "mode", 2)])
    assert rest(recs, 650) == [(650, "mrm", 1), (650, "mode", 2), *[b for b in beats if b[0] > 650]]
    # a silence of the heartbeat ends what was said before it, whether it is over by then or not; the vehicle's own report stays
    gap = [(0, "heartbeat", 0), (10, "mode", 2), (20, "mrm", 1), (30, "control", 4), (900, "heartbeat", 0), (1000, "heartbeat", 0)]
    assert rest(gap, 950) == [(950, "control", 4), (1000, "heartbeat", 0)]
    assert rest(gap, 500) == [(500, "control", 4), (900, "heartbeat", 0), (1000, "heartbeat", 0)]
    assert rest([*gap, (850, "mode", 1)][:4] + [(850, "mode", 1), *gap[4:]], 950)[0:2] == [(950, "control", 4), (950, "mode", 1)]


def test_a_play_that_is_over_is_not_joined(host: Host, monkeypatch: pytest.MonkeyPatch) -> None:
    vm.RUN.mkdir(parents=True)
    assert vm.play_began("a" * 12) is None
    (vm.RUN / "play.began").write_text(str(time.monotonic_ns() - 10 * 10**9))
    for age, there in ((None, False), (5.0, False), (10.5, True)):          # no player; one that began since; the one it speaks of
        monkeypatch.setattr(vm, "player_age", lambda _word, a=age: a)
        assert (vm.play_began("a" * 12) is not None) == there


def pi5(host: Host, port: int) -> socket.socket:
    """The Pi 5's adb port opens."""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("127.0.0.1", port))
    s.listen()
    return s


def test_the_bridge_waits_for_an_adb_that_refuses_the_pi5_while_its_port_answers(host: Host, capsys: pytest.CaptureFixture[str]) -> None:
    names = json.loads((host.tmp / "names.json").read_text())
    (host.tmp / "names.json").write_text(json.dumps(dict(names, BRIDGE_S=1.0, TRIES=2, BOARD_LOOK_S=0.5)))
    assert host.up() == 0
    (host.tmp / "adb-offline").touch()
    (host.tmp / "ends-bridge").touch()
    os.kill(mains("bridge")["bridge"], signal.SIGKILL)
    until(lambda: noted("bridge")["word"] == "waits", "it waits")
    time.sleep(3)
    assert noted("bridge") == {"word": "waits", "tries": 0, "times": 0, "why": "adb does not reach the Pi 5"}, "no try is spent on it"
    capsys.readouterr()
    assert vm.main(["status"]) == 1
    assert rows_of(capsys.readouterr().out)["bridge"] == "failed  adb does not reach the Pi 5: it is started when that is over"
    with pytest.MonkeyPatch.context() as m:
        m.setattr(vm, "adb_refuses", lambda *_a: pytest.fail("`status` asks adb, and so sends a connect"))
        vm.main(["status"])
    (host.tmp / "adb-offline").unlink()                       # adb is whole, and the bridge ends for a reason of its own
    until(lambda: noted("bridge")["word"] == "spent", "its tries end")
    (host.tmp / "ends-bridge").unlink()
    time.sleep(2)
    assert noted("bridge")["word"] == "spent", "a board that is there excuses nothing"
    (host.tmp / "adb-offline").touch()
    until(lambda: noted("bridge")["word"] == "waits", "adb lost the Pi 5 once more")
    (host.tmp / "adb-offline").unlink()
    until(lambda: vm.main(["status"]) == 0, "the bridge is back")
    assert vm.main(["down"]) == 0 and host.nothing_left()


@pytest.mark.parametrize("how", ["by hand", "at boot"])
def test_boards_that_do_not_answer_keep_down_only_what_needs_them(host: Host, capsys: pytest.CaptureFixture[str], how: str) -> None:
    port = free_port(socket.SOCK_STREAM)
    (host.tmp / "serial").write_text("127.0.0.1:%d\n" % port)
    (host.tmp / "no-ping").touch()
    began = time.monotonic()
    assert host.up(*(["--boot"] if how == "at boot" else [])) == 3
    text = capsys.readouterr().out
    assert "the Pi 4 does not answer a ping" in text and "the Pi 5 does not answer" in text and time.monotonic() - began < 20
    assert vm.main(["status"]) == 1
    rows = rows_of(capsys.readouterr().out)
    assert rows["bridge"] == "failed  the Pi 5 does not answer: it is started when that is over"
    assert rows["Pi 4"].startswith("failed  it does not answer a ping")
    assert [p for p in vm.PARTS if rows[p].startswith("failed")] == ["bridge"], "the stand-in agent answers for the Pi 5"
    others = [p for p in PROCESSES if p != "bridge"]
    before = mains(*others)
    (host.tmp / "no-ping").unlink()
    s = pi5(host, port)
    try:
        until(lambda: noted("bridge") == {"word": "", "tries": 1, "times": 1}, "the bridge")
        assert mains(*others) == before
        until(lambda: vm.main(["status"]) == 0, "all of it is live")
    finally:
        s.close()
    assert vm.main(["down"]) == 0 and host.nothing_left()


def test_a_pi_4_alone_that_does_not_answer_keeps_nothing_down(host: Host, capsys: pytest.CaptureFixture[str]) -> None:
    (host.tmp / "no-ping").touch()
    assert host.up() == 3 and "the Pi 4 does not answer a ping" in capsys.readouterr().out
    assert vm.main(["status"]) == 1
    assert {p for p, r in rows_of(capsys.readouterr().out).items() if r.startswith("failed")} == {"Pi 4", "Pi 4 guest"}


def test_a_pi_5_that_opens_its_port_before_its_boot_is_complete_undoes_no_start_at_boot(host: Host, capsys: pytest.CaptureFixture[str]) -> None:
    (host.tmp / "ends-bridge").touch()
    assert host.up() == 1 and "bridge did not start" in capsys.readouterr().out and host.nothing_left()          # by hand somebody reads it
    assert host.up("--boot") == 3 and "it is tried again" in capsys.readouterr().out
    vm.main(["status"])
    assert "it is started again, try" in rows_of(capsys.readouterr().out)["bridge"]
    (host.tmp / "ends-bridge").unlink()
    until(lambda: noted("bridge")["word"] == "", "the bridge")
    assert vm.main(["down"]) == 0 and host.nothing_left()


def test_the_parts_before_the_last_start_say_nothing_of_the_new_one(host: Host) -> None:
    (vm.RUN / "log").mkdir(parents=True)
    (vm.RUN / "log" / "feed.log").write_text("cl-super: the starts of feed are spent\n")
    v = vm.Vehicle({"word": "a" * 12, "config": host.config(), "parts": ["feed"]})
    v.clear("feed")
    assert vm.log_lines("feed") == []


def test_down_removes_the_agents_reader_that_a_killed_agent_left_and_no_other(host: Host, monkeypatch: pytest.MonkeyPatch) -> None:
    assert host.up() == 0
    left, lives = [{"id": "id-" + w, "name": "sdv-aaos-motion", "state": "running", "run": "", "tap": False, "launcher": w}
                   for w in ("gone", "lives")]
    host.rows.write_text(json.dumps(host.containers() + [left, lives]))
    monkeypatch.setattr(vm.vhal_launch, "launcher_gone", lambda word, _proc: word == "gone")
    assert vm.main(["down"]) == 0 and host.containers() == [lives]


@pytest.mark.parametrize("part", ["stack", "display", "push"])
def test_a_failed_start_undoes_itself(host: Host, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], part: str) -> None:
    monkeypatch.setenv("STUB_FAIL", part)
    assert host.up() == 1
    text = capsys.readouterr().out
    assert "%s did not start" % part in text and "cannot reach <address> with <path>" in text and "10.1.2.3" not in text
    assert "nothing of this run is left" in text and host.nothing_left()


def test_the_drive_starts_right_after_the_stack(host: Host, monkeypatch: pytest.MonkeyPatch) -> None:
    """The updater's boot unit starts the app once the databroker answers, and fails one that gets no inputs."""
    started: List[str] = []
    real = vm.Vehicle.start

    def start(self: Any, part: str) -> Any:
        started.append(part)
        return real(self, part)
    monkeypatch.setattr(vm.Vehicle, "start", start)
    assert host.up("--connector") == 0
    assert started[:4] == ["stack", "connector", "keeper", "drive-state"] and len(started) > 7          # this config has no scene
    # the scene's sender may wait for a start of the player: one that began before it would be the wrong one for a long time
    assert started == [p for p in vm.PARTS if p in started] and vm.PARTS.index("scene") < vm.PARTS.index("drive")


def test_the_parts_start_in_the_written_order_and_stop_in_the_reverse_one(host: Host, monkeypatch: pytest.MonkeyPatch) -> None:
    """The list is written out here, so a change of the order is a change of this test."""
    order = ["stack", "connector", "keeper", "scene", "drive-state", "drive", "car-state", "feed", "backup", "display", "adb-server", "bridge",
             "agent", "push", "watch"]
    assert list(vm.PARTS) == order
    started: List[str] = []
    ended: List[str] = []
    real, real_end = vm.Vehicle.start, vm.Vehicle.stop_processes

    def start(self: Any, part: str) -> Any:
        started.append(part)
        return real(self, part)

    def stop_processes(self: Any, part: str, pids: Any) -> None:
        ended.append(part)
        real_end(self, part, pids)
    monkeypatch.setattr(vm.Vehicle, "start", start)
    monkeypatch.setattr(vm.Vehicle, "stop_processes", stop_processes)
    scene_files(host, SCENE)
    assert host.up("--connector", "--wait", "0") in (0, 3)          # 3: a part shows nothing yet, as this scene's stand-in
    assert started == [p for p in order if p != "adb-server"]          # that one is a part on the Orin only
    assert vm.main(["down"]) == 0
    assert ended == [p for p in reversed(order) if p in ended] and {"scene", "drive", "feed", "push"} <= set(ended)


def test_an_interrupted_start_undoes_itself(host: Host, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setenv("STUB_CUT", str(os.getpid()))
    assert host.up() == 1
    assert "interrupted; all of it is taken down again" in capsys.readouterr().out and host.nothing_left()


def test_without_a_drive_the_running_parts_are_not_called_live(host: Host, capsys: pytest.CaptureFixture[str]) -> None:
    assert host.up("--without", "drive", "--without", "cockpit", "--wait", "0") == 3
    time.sleep(vm.FRESH_S + 0.2)
    assert vm.main(["status"]) == 1
    rows = {ln[:11].strip(): ln[12:] for ln in capsys.readouterr().out.splitlines()}
    assert rows["feed"].startswith("failed") and "no fresh values" in rows["feed"]
    assert rows["backup"].startswith("failed") and rows["stack"].startswith("live") and rows["drive"].startswith("off")
    assert rows["Pi 5"].startswith("off")


@pytest.mark.parametrize("other, words", [
    ({"name": "sdv-stack-databroker", "run": "20260101-replay/up", "tap": False}, "another run's stack is there"),
    ({"name": "sdv-aaos-tap", "run": "", "tap": True}, "another run's vehicle bridge is there")])
def test_it_refuses_beside_another_run(host: Host, capsys: pytest.CaptureFixture[str], other: Dict[str, Any], words: str) -> None:
    there = [dict(other, id="id-o", state="exited")]
    host.rows.write_text(json.dumps(there))
    assert host.up() == 1
    assert "nothing started" in (err := capsys.readouterr().err) and words in err
    assert host.containers() == there and not (host.tmp / "stack-line.json").exists() and not (vm.STATE / "run.json").exists()


def test_it_refuses_beside_another_sender_feeder_or_a_silent_docker(host: Host, monkeypatch: pytest.MonkeyPatch,
                                                                    capsys: pytest.CaptureFixture[str]) -> None:
    v = vm.Vehicle({"word": "a" * 12, "config": host.config(), "parts": ["feed"]})
    with open(vm.FEEDER_LOCK, "w") as f:
        vm.fcntl.flock(f, vm.fcntl.LOCK_EX)
        assert vm.others_running(v, ["feed"]) == ["another feeder sends to the cluster"]
    assert vm.others_running(v, ["feed"]) == []
    host.rows.write_text(json.dumps([{"id": "id-n", "name": "sdv-backup-node", "state": "running", "run": "", "tap": False}]))
    assert vm.others_running(v, ["feed"]) == []
    assert vm.others_running(v, ["backup"]) == ["the backup's node (ros-node-start.sh backup) sends to the cluster"]
    host.rows.write_text("[]")
    monkeypatch.setattr(vm, "frames_seen", lambda wait: True)
    assert vm.others_running(v, []) == ["something else already sends on vcan0"]
    monkeypatch.setenv("STUB_DOCKER_DOWN", "1")
    assert host.up() == 1 and "Docker does not answer" in capsys.readouterr().err


def test_the_connector_starts_only_when_named(host: Host, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setenv("SDV_DEVICE_DIR", "/from/the/shell")
    small = ("--without", "cockpit", "--without", "display")
    assert host.up(*small) == 0
    line = host.line()
    assert "--connector" not in line["args"] and not {"SDV_DEVICE_DIR", "SDV_CONNECTOR_IMAGE"} & set(line["env"])
    assert vm.main(["down"]) == 0
    assert host.up("--connector", *small) == 0
    line = host.line()
    assert "--connector" in line["args"] and line["env"]["SDV_DEVICE_DIR"] == str(host.tmp / "device")
    assert vm.main(["status"]) == 0 and "connector   live" in capsys.readouterr().out
    assert vm.main(["down"]) == 0 and host.nothing_left()
    doc = host.config()
    del doc["connector"]
    host.write(doc)
    assert host.up("--connector") == 1 and "connector section" in capsys.readouterr().err


def test_down_touches_nothing_when_the_runs_file_is_not_readable(host: Host, capsys: pytest.CaptureFixture[str]) -> None:
    vm.STATE.mkdir()
    (vm.STATE / "run.json").write_text("{")
    assert vm.main(["down"]) == 1 and vm.main(["status"]) == 1 and host.up() == 1
    assert "nothing is touched" in capsys.readouterr().err
    (vm.STATE / "run.json").unlink()


@pytest.mark.parametrize("small", [(), ("--without", "cockpit")])
def test_it_refuses_beside_a_measuring_run(host: Host, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], small: Any) -> None:
    monkeypatch.setattr(vm.vhal_launch, "scan_processes", SCAN)
    guest = subprocess.Popen(["bash", "-c", "exec -a qemu-system-aarch64 sleep 60"])
    try:
        time.sleep(0.3)
        assert host.up(*small) == 1
        assert "nothing started: a run that must not be disturbed: a QEMU guest" in capsys.readouterr().err
        assert not (host.tmp / "stack-line.json").exists() and not (vm.STATE / "run.json").exists()
    finally:
        guest.kill()
        guest.wait()


@pytest.mark.parametrize("where", ["home", "xdg", "relative"])
def test_the_quiesce_scripts_own_marker_refuses_wherever_its_login_puts_it(host: Host, monkeypatch: pytest.MonkeyPatch,
                                                                            capsys: pytest.CaptureFixture[str], where: str) -> None:
    """The path is taken from platform-quiesce.sh itself: its function that names the marker is run."""
    text = (REPO / "orin-native" / "gpu-concurrency" / "platform-quiesce.sh").read_text(encoding="utf-8")
    at = text.rindex("() {", 0, text.index('MARKER="${base%/}/platform-quiesce.active"'))
    name = text[text.rindex("\n", 0, at) + 1:at]
    body = text[text.rindex("\n", 0, at) + 1:text.index("\n}\n", at) + 3]
    home, xdg = host.tmp / "home", host.tmp / "srv" / "state"
    env = {"PATH": os.environ["PATH"], "HOME": str(home), **({} if where == "home" else {"XDG_STATE_HOME": str(xdg) if where == "xdg" else "state"})}
    p = subprocess.run(["bash", "-c", body + name + ' && printf %s "$MARKER"'], env=env, capture_output=True, text=True, timeout=30)
    monkeypatch.setenv("HOME", str(home))
    got = vm.quiesce_markers(env.get("XDG_STATE_HOME"))
    assert got[0] == home / ".local" / "state" / "platform-quiesce.active" and len(got) == (2 if where == "xdg" else 1)
    if where == "relative":
        assert p.returncode != 0 and not p.stdout          # the script writes none there
        return
    marker = Path(p.stdout)
    assert p.returncode == 0 and marker in got, p.stderr
    marker.parent.mkdir(parents=True)
    marker.write_text("/x\n")
    monkeypatch.setattr(vm, "MARKERS", (vm.MEASURING_HERE, *got))
    assert host.up(*SMALL) == 1
    said = "platform-quiesce.active" + ("" if where == "home" else ", in XDG_STATE_HOME")          # the place in words: a path is redacted
    assert "a measuring session's marker (%s)" % said in capsys.readouterr().err and not (vm.STATE / "run.json").exists()


def test_the_markers_follow_the_logins_variable(tmp_path: Path) -> None:
    code = "import sys; sys.path.insert(0, %r); import vehicle; print(*vehicle.MARKERS, sep='\\n')" % str(REPO / "sdv" / "vehicle")
    env = {**os.environ, "HOME": str(tmp_path), "XDG_STATE_HOME": str(tmp_path / "state")}
    p = subprocess.run([sys.executable, "-B", "-c", code], env=env, capture_output=True, text=True, timeout=60)
    assert p.stdout.split()[-2:] == [str(tmp_path / d / "platform-quiesce.active") for d in (".local/state", "state")], p.stderr


@pytest.mark.parametrize("minutes, good", [(-720, True), (840, True), (0, True), (-721, False), (841, False), (-780, False), (True, False)])
def test_the_streets_offset_has_the_senders_range(host: Host, minutes: Any, good: bool) -> None:
    text = (REPO / "sdv" / "cpp" / "scene" / "sdv_scene_send.cpp").read_text(encoding="utf-8")
    assert "*minutes > (west ? 720 : 840)" in text
    doc = dict(host.config(), scene={"map_file": "/m", "pack": "/p", "recording": "/r", "utc_offset_min": minutes})
    if good:
        assert vm.check_config(doc)["scene"]["utc_offset_min"] == minutes
    else:
        with pytest.raises(vm.VehicleError, match="utc_offset_min"):
            vm.check_config(doc)


def test_the_orin_needs_the_word_that_it_is_free(host: Host, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    doc = host.config()
    doc["role"] = "orin"
    del doc["cockpit"]
    host.write(doc)
    monkeypatch.setattr(vm.platform, "machine", lambda: "aarch64")
    assert host.up() == 1 and "give --board-free" in capsys.readouterr().err
    asked: List[Any] = []

    def seen(orin: bool, names: Any) -> List[str]:
        asked.append(names)
        return ["a run is there"] if orin else []
    monkeypatch.setattr(vm, "measuring", seen)
    host.write(dict(doc, standing=["pathd/pathd"]))
    assert host.up("--board-free") == 1 and "nothing started: a run is there" in capsys.readouterr().err
    assert asked == [["pathd/pathd"]]
    monkeypatch.setattr(vm, "measuring", lambda _orin, _names: [])
    assert host.up("--board-free") == 0


def test_a_file_closed_while_the_list_is_read_hides_no_socket(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fds = tmp_path / "7" / "fd"
    fds.mkdir(parents=True)
    for n, to in (("3", "socket:[111]"), ("4", "/gone"), ("5", "socket:[222]"), ("6", "/dev/null")):
        (fds / n).symlink_to(to)
    real = os.readlink

    def readlink(p: Any, *a: Any, **k: Any) -> str:
        if str(p) == str(fds / "4"):
            raise FileNotFoundError(2, "No such file or directory")
        return str(real(p, *a, **k))
    monkeypatch.setattr(vm, "PROC", tmp_path)
    monkeypatch.setattr(vm.os, "readlink", readlink)
    assert vm.sockets_of({7, 8}) == {"111", "222"}


def test_a_feeder_connected_to_the_guest_alone_is_not_connected_to_the_pi_4() -> None:
    port = free_port(socket.SOCK_DGRAM)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.connect(("127.0.0.3", port))
        holder = subprocess.Popen(["sleep", "60"], pass_fds=[s.fileno()])
    try:
        pids = {holder.pid}
        assert vm.connected(pids, "udp", port) and vm.connected(pids, "udp", port, "127.0.0.3")
        assert not vm.connected(pids, "udp", port, "127.0.0.2")
    finally:
        holder.kill()
        holder.wait()


@pytest.fixture
def process(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """A /proc of made-up processes of two threads each."""
    def make(pid: int, argv: str, policy: int = 0, flags: int = 0, thread_policy: int = 0, thread: str = "worker") -> None:
        for tid, pol in ((pid, policy), (pid + 1, thread_policy)):
            fields = ["S", "1", "1", "1", "0", "-1", str(flags)] + ["0"] * 31 + [str(pol)] + ["0"] * 11
            for d in [tmp_path / str(pid) / "task" / str(tid)] + ([tmp_path / str(pid)] if tid == pid else []):
                d.mkdir(parents=True, exist_ok=True)
                (d / "comm").write_text((os.path.basename(argv.split(" ")[0])[:15] if tid == pid else thread) + "\n")
                (d / "stat").write_text("%d (a) b) %s\n" % (tid, " ".join(fields)))
        (tmp_path / str(pid) / "cmdline").write_bytes(argv.replace(" ", "\0").encode())
    monkeypatch.setattr(vm, "PROC", tmp_path)
    return make


def test_the_signs_of_a_measuring_run(process: Any) -> None:
    process(100, "", policy=1, flags=0x00200000)          # a kernel thread
    process(200, "/usr/libexec/rtkit-daemon", thread_policy=2, thread="rtkit-daemon")
    process(250, "/usr/bin/pipewire", thread_policy=2, thread="pw-data-loop")
    process(300, "vi notes-of-run-tail.sh.txt")
    assert vm.measuring(True) == []
    process(400, "/opt/bench/one", thread_policy=1)
    process(500, "bash /x/run-tail.sh")
    assert vm.measuring(False) == [] and [w.partition(": ")[2] for w in vm.measuring(True)] == [
        "a measuring program (run-tail.sh)", "a program with a real-time thread (one, thread worker, SCHED_FIFO)"]
    process(600, "/usr/bin/pipewire", thread_policy=2)          # a sound program's other thread is not on the list
    process(700, "/usr/sbin/pathd", policy=2)
    seen = vm.measuring(True)
    assert len(seen) == 4 and any("(pipewire, thread worker, SCHED_RR)" in w for w in seen) and any("(pathd, thread pathd," in w for w in seen)
    assert vm.measuring(True, ["pathd/pathd", "one/worker", "pipewire/worker"]) == [w for w in seen if "run-tail" in w]


@pytest.mark.parametrize("argv, main, thread", [
    ("/opt/bench/pw-data-loop", 1, "worker"), ("/opt/bench/pw-data-loop", 0, "pw-data-loop"), ("/opt/bench/rtkit-daemon", 1, "worker"),
    ("/opt/bench/one", 0, "pw-data-loop"), ("/usr/bin/pipewire", 1, "pw-data-loop")])
def test_a_standing_name_alone_is_no_pass(process: Any, argv: str, main: int, thread: str) -> None:
    process(100, argv, policy=main, thread_policy=0 if main else 1, thread=thread)
    assert len(vm.measuring(True)) == 1 and "real-time thread" in vm.measuring(True)[0]


def test_a_halted_part_is_not_live(host: Host, capsys: pytest.CaptureFixture[str]) -> None:
    assert host.up("--without", "cockpit") == 0
    pid = int((vm.RUN / "log" / "feed.pid").read_text())
    assert not vm.standing({pid})
    os.kill(pid, signal.SIGSTOP)
    try:
        time.sleep(0.3)
        assert vm.standing({pid})
        capsys.readouterr()
        assert vm.main(["status"]) == 1
        assert "feed        failed  it is there, but it was halted" in capsys.readouterr().out
    finally:
        os.kill(pid, signal.SIGCONT)
    with open(vm.RUN / "log" / "feed.log", "a", encoding="utf-8") as f:
        f.write("feed: read failed (UNAVAILABLE): nothing is sent until a read succeeds\n")
    assert vm.main(["status"]) == 1 and "its reads of the databroker fail" in capsys.readouterr().out


@pytest.mark.parametrize("how", ["ours", "someone else's", "someone else's before ours"])
def test_only_the_vcan0_this_run_made_is_deleted(host: Host, monkeypatch: pytest.MonkeyPatch, how: str) -> None:
    link = vm.NET / "vcan0"
    script(host.tmp / "path" / "sudo", """#!/bin/sh
case "$*" in
*"link add"*) [ ! -e %s/no-add ] || exit 2; mkdir -p %s/statistics; echo "$8" > %s/ifindex; echo 0 > %s/statistics/rx_packets
    echo 0x1003 > %s/flags ;;
*"link del"*) rm -r %s ;;
esac
""" % (host.tmp, link, link, link, link, link))
    vm.shutil.rmtree(link)
    if how == "someone else's before ours":          # `up` was killed between its note and its making
        (host.tmp / "no-add").write_text("")
        vm.STATE.mkdir()
        v = vm.Vehicle({"word": "a" * 12, "config": host.config(), "parts": []})
        with pytest.raises(vm.VehicleError):
            v.make_vcan()
        assert v.run["vcan"]
    else:
        assert host.up("--without", "cockpit") == 0
        assert (link / "ifindex").read_text().strip() == str(vm.read_run()["vcan"])
    if how != "ours":
        (link / "statistics").mkdir(parents=True, exist_ok=True)
        (link / "ifindex").write_text("7\n")
    assert vm.main(["down"]) == 0
    assert link.exists() == (how != "ours")


# --- at boot ----------------------------------------------------------------------------------------------------------------

SMALL = ("--without", "cockpit", "--without", "display")


def rows_of(text: str) -> Dict[str, str]:
    return {ln[:11].strip(): ln[12:] for ln in text.splitlines()}


def allow_tmp(host: Host, monkeypatch: pytest.MonkeyPatch) -> None:
    """The tests' files lie under /tmp, which a reboot empties."""
    monkeypatch.setattr(vm.vehicle_boot, "VOLATILE", ("/run", str(host.tmp / "volatile")))


def enable(host: Host, *more: str) -> int:
    rc: int = vm.main(["enable", "--config", str(host.conf), *more])
    return rc


def test_enable_prints_first_and_disable_leaves_nothing(host: Host, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    allow_tmp(host, monkeypatch)
    unit = host.tmp / "units" / "sdv-vehicle.service"
    assert enable(host, *SMALL) == 1
    out = capsys.readouterr().out
    assert "ExecStart=" in out and "enable-linger" in out and str(vm.MEASURING_HERE) in out and "nothing is written yet" in out
    assert not unit.exists() and not (host.tmp / "lingers").exists() and "127.0.0" not in out

    assert enable(host, "--yes", "--connector", *SMALL) == 0
    text = unit.read_text()
    prog = "%s -B %s" % (sys.executable, REPO / "sdv" / "vehicle" / "vehicle.py")
    assert "\nExecStart=%s up --boot --board-free --config %s --without cockpit --without display --connector\n" % (prog, host.conf) in text
    assert "\nExecStop=%s down\n" % prog in text and "\nType=oneshot\nRemainAfterExit=yes\n" in text
    settings = [ln for ln in text.splitlines() if not ln.startswith("#")]
    assert not [ln for ln in settings if ln.startswith(("Restart", "After", "User", "ExecStopPost"))] and "WantedBy=default.target" in settings
    assert (host.tmp / "lingers").exists() and not (vm.STATE / "run.json").exists()
    calls = (host.tmp / "calls").read_text().splitlines()
    assert calls.index("--user daemon-reload") < calls.index("--user enable sdv-vehicle.service") and not any(" start" in c for c in calls)
    capsys.readouterr()
    vm.main(["status"])
    assert rows_of(capsys.readouterr().out)["at boot"] == "off     enabled since this boot began: the next boot is the first"
    monkeypatch.setattr(vm, "boot_id", lambda: "boot-2")
    vm.main(["status"])
    assert rows_of(capsys.readouterr().out)["at boot"] == "failed  enabled, but it has not run in this boot"

    assert enable(host, "--yes", *SMALL) == 0 and vm.main(["disable"]) == 0          # enabled twice: still this program's lingering
    assert not unit.exists() and not list(unit.parent.glob("*/*")) and not (host.tmp / "lingers").exists()
    assert [p.name for p in vm.STATE.iterdir()] == ["lock"]
    assert vm.main(["disable"]) == 0 and "not enabled" in capsys.readouterr().out


def test_a_login_that_lingered_before_keeps_it(host: Host, monkeypatch: pytest.MonkeyPatch) -> None:
    allow_tmp(host, monkeypatch)
    (host.tmp / "lingers").write_text("")
    assert enable(host, "--yes") == 0 and vm.main(["disable"]) == 0 and (host.tmp / "lingers").exists()


@pytest.mark.parametrize("fault", ["no-enable", "no-linger"])
def test_an_enable_that_fails_leaves_nothing(host: Host, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], fault: str) -> None:
    allow_tmp(host, monkeypatch)
    (host.tmp / fault).write_text("")
    assert enable(host, "--yes") == 1 and "nothing is left of it" in capsys.readouterr().err
    assert not list((host.tmp / "units").glob("**/*.service")) and [p.name for p in vm.STATE.iterdir()] == ["lock"]


def test_enable_refuses_what_a_reboot_loses_and_a_strangers_unit(host: Host, monkeypatch: pytest.MonkeyPatch,
                                                                 capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(vm.vehicle_boot, "VOLATILE", (str(host.tmp / "bin"),))
    assert enable(host, "--yes") == 1 and "a path of the config lies where a reboot empties it" in capsys.readouterr().err
    monkeypatch.setattr(vm.vehicle_boot, "VOLATILE", (str(host.conf),))
    assert enable(host, "--yes") == 1 and "the config file lies where a reboot empties it" in capsys.readouterr().err
    allow_tmp(host, monkeypatch)
    (host.tmp / "units").mkdir()
    (host.tmp / "units" / "sdv-vehicle.service").write_text("[Service]\n")
    assert enable(host, "--yes") == 1 and "not this program's" in capsys.readouterr().err
    with pytest.raises(vm.vehicle_boot.BootError, match="split or expand"):
        vm.vehicle_boot.unit_text("/usr/bin/python3", "/home/a b/vehicle.py", "/home/c", [], False)


def test_the_unit_is_one_systemd_reads(tmp_path: Path) -> None:
    tool = vm.shutil.which("systemd-analyze")
    if tool is None:
        pytest.skip("no systemd-analyze")
    unit = tmp_path / "sdv-vehicle.service"
    unit.write_text(vm.vehicle_boot.UNIT_TEXT % ("/bin/true up", "/bin/true down"))
    p = subprocess.run([tool, "verify", "--user", "--man=no", str(unit)], capture_output=True, text=True, timeout=60, check=False)
    assert "sdv-vehicle.service" not in p.stderr, p.stderr


def test_a_boot_starts_the_vehicle_once(host: Host, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    allow_tmp(host, monkeypatch)
    assert enable(host, "--yes", *SMALL) == 0
    monkeypatch.setattr(vm, "boot_id", lambda: "boot-2")
    assert host.up("--boot", *SMALL) == 0
    capsys.readouterr()
    assert vm.main(["status"]) == 0
    assert rows_of(capsys.readouterr().out)["at boot"] == "live    it brought the vehicle up in this boot"
    (host.tmp / "unit-word").write_text("active")
    assert vm.main(["disable"]) == 1 and "run `down` first" in capsys.readouterr().err
    assert vm.main(["down"]) == 0
    assert host.up("--boot", *SMALL) == 1 and "had its one attempt" in capsys.readouterr().err and host.nothing_left()


def test_the_waits_order_and_its_bound(host: Host, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    v = vm.Vehicle({"word": "a" * 12, "config": host.config(), "parts": list(vm.PARTS)})
    asked: List[str] = []

    def look(name: str) -> Any:
        def ready(*_: Any) -> bool:          # not at once, then yes
            asked.append(name)
            return asked.count(name) > 1
        return ready
    for name in ("docker_ready", "address_here", "clock_ready"):
        monkeypatch.setattr(vm, name, look(name))
    for name in ("answers_ping", "port_answers"):          # no other board is waited for
        monkeypatch.setattr(vm, name, lambda *_: pytest.fail("a board was asked"))
    vm.wait_ready(v)
    assert asked == [n for n in ("docker_ready", "address_here", "clock_ready") for _ in range(2)]
    monkeypatch.setattr(vm, "BOOT_S", 0.3)
    monkeypatch.setattr(vm, "clock_ready", lambda: False)
    assert host.up("--boot") == 1 and "the clock is not set, and the wait for it is over" in capsys.readouterr().err
    assert not (host.tmp / "stack-line.json").exists()


def test_a_stopped_docker_is_not_woken_and_the_clock_is_the_gates(host: Host) -> None:
    assert vm.docker_ready() and vm.clock_ready()
    script(host.tmp / "path" / "docker", "#!/bin/sh\ntouch %s\n" % (host.tmp / "woken"))
    (host.tmp / "docker.service").write_text("inactive")
    assert not vm.docker_ready() and not (host.tmp / "woken").exists()
    vm.TIME_STATE.unlink()
    script(host.tmp / "path" / "timedatectl", "#!/bin/sh\necho yes\n")
    assert vm.clock_ready()                    # no gate on this host: the clock's own word
    (host.tmp / "gate").write_text("loaded")
    assert not vm.clock_ready()                # a gate that has not ended yet


@pytest.mark.parametrize("sign", ["marker", "program", "a program that comes during the wait"])
def test_a_measurement_keeps_the_boot_from_starting(host: Host, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
                                                    sign: str) -> None:
    allow_tmp(host, monkeypatch)
    assert enable(host, "--yes", *SMALL) == 0
    monkeypatch.setattr(vm, "boot_id", lambda: "boot-2")
    seen: List[Any] = [(1, "a QEMU guest")]
    if sign == "marker":
        vm.MEASURING_HERE.write_text("")
    elif sign == "program":
        monkeypatch.setattr(vm.vhal_launch, "scan_processes", lambda _root: seen)
    else:
        monkeypatch.setattr(vm, "wait_ready", lambda _v: monkeypatch.setattr(vm.vhal_launch, "scan_processes", lambda _root: seen))
    assert host.up("--boot", *SMALL) == 1
    assert "a run that must not be disturbed" in capsys.readouterr().err and not (host.tmp / "stack-line.json").exists()
    assert vm.main(["status"]) == 1
    row = rows_of(capsys.readouterr().out)["at boot"]
    assert row.startswith("failed  refused, nothing started: a run that must not") and ("marker (measuring)" in row) == (sign == "marker")
    assert host.up("--boot", *SMALL) == 1 and "had its one attempt" in capsys.readouterr().err
    if sign == "marker":
        assert host.up(*SMALL) == 1 and "marker" in capsys.readouterr().err          # by hand it refuses too
        vm.MEASURING_HERE.unlink()


def test_a_start_that_fails_at_boot_is_told_by_status(host: Host, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    allow_tmp(host, monkeypatch)
    assert enable(host, "--yes", *SMALL) == 0
    monkeypatch.setenv("STUB_FAIL", "feed")
    assert host.up("--boot", *SMALL) == 1 and host.nothing_left()
    capsys.readouterr()
    vm.main(["status"])
    row = rows_of(capsys.readouterr().out)["at boot"]
    assert row.startswith(("failed  feed did not start", "failed  feed has ended")) and "10.1.2.3" not in row


def test_a_power_cut_in_the_middle_of_a_start_is_cleared_by_the_next_boot(host: Host, monkeypatch: pytest.MonkeyPatch,
                                                                          capsys: pytest.CaptureFixture[str]) -> None:
    real = vm.Vehicle.start

    class Cut(BaseException):
        pass

    def start(self: Any, part: str) -> None:
        if part == "feed":
            raise Cut
        real(self, part)
    monkeypatch.setattr(vm.Vehicle, "start", start)
    down = vm.take_down
    monkeypatch.setattr(vm, "take_down", lambda _v: 1)          # nothing walks the way back when the power goes
    with pytest.raises(Cut):
        host.up("--boot", *SMALL)
    word = vm.read_run()["word"]
    vm.send(vm.own_processes(word), signal.SIGKILL)
    host.rows.write_text(json.dumps([dict(c, state="exited") for c in host.containers()]))
    (vm.STATE / "boot.json").write_text(json.dumps({"boot": "boot-1", "result": "started", "why": ""}))
    monkeypatch.setattr(vm, "take_down", down)
    monkeypatch.setattr(vm.Vehicle, "start", real)
    assert host.containers() and host.up(*SMALL) == 1          # in the same boot it is a run that is up

    monkeypatch.setattr(vm, "boot_id", lambda: "boot-2")
    capsys.readouterr()
    assert vm.main(["status"]) == 1 and "cut off with its boot" in capsys.readouterr().out
    assert host.up("--boot", *SMALL) == 0
    assert vm.read_run()["word"] != word and len({c["run"] for c in host.containers()}) == 1
    assert vm.main(["down"]) == 0 and host.nothing_left()


def witness_runs(host: Host) -> None:
    host.rows.write_text(json.dumps([{"id": "id-witness", "name": "sdv-stack-witness", "state": "running", "tap": False,
                                      "run": "20260101-vehicle-%s/up" % ("a" * 12)}]))


def test_down_waits_for_the_updaters_boot_unit(host: Host, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    unit, word = host.tmp / "ota-reconcile.service", "a" * 12
    witness_runs(host)
    unit.write_text("active")
    monkeypatch.setattr(vm, "broker_answers", lambda *_: unit.write_text("inactive") > 0)          # it ends after the first look
    vm.let_reconcile_end(word)
    assert "waiting for the updater's boot unit" in capsys.readouterr().out and unit.read_text() == "inactive"
    unit.write_text("active")
    monkeypatch.setattr(vm, "broker_answers", lambda *_: False)          # it has seen no databroker: nothing to wait for
    vm.let_reconcile_end(word)
    monkeypatch.setattr(vm, "broker_answers", lambda *_: unit.write_text("inactive") > 0)
    (host.tmp / "system").write_text("stopping")                     # nor at a shutdown
    vm.let_reconcile_end(word)
    assert unit.read_text() == "active"


def test_down_does_not_wait_for_a_unit_that_waits_for_a_speed(host: Host, monkeypatch: pytest.MonkeyPatch,
                                                              capsys: pytest.CaptureFixture[str]) -> None:
    """The unit has touched nothing before the first speed, and with no drive its wait ends only at its bound."""
    (host.tmp / "ota-reconcile.service").write_text("active")
    monkeypatch.setattr(vm, "broker_answers", lambda *_: True)
    real = time.sleep          # subprocess's own short waits use it too
    monkeypatch.setattr(vm.time, "sleep", lambda s: pytest.fail("it waits") if s >= 1 else real(s))
    witness_runs(host)
    (host.tmp / "has-speed").write_text("3")
    vm.let_reconcile_end("a" * 12)
    assert "waiting" not in capsys.readouterr().out


@pytest.mark.parametrize("state", ["never asked", "given", "withdrawn"])
def test_the_look_at_the_speed_hangs_on_no_consent_and_keeps_nothing(host: Host, monkeypatch: pytest.MonkeyPatch, state: str) -> None:
    if state != "never asked":
        vm.owner.change(vm.CONSENT, state, ["recorder"])
    witness_runs(host)
    assert vm.speed_came("a" * 12), "a speed is there, whatever may be kept"
    monkeypatch.setenv("STUB_LAUNCHER", "1")
    (host.tmp / "has-speed").write_text("3")
    assert not vm.speed_came("a" * 12)
    plain, auth = [ln for ln in (host.tmp / "exec-calls").read_text().splitlines() if "--has" in ln]
    assert plain == "id-witness python /witness.py --has 127.0.0.1:%d Vehicle.Speed" % vm.BROKER_PORT
    assert auth == plain.replace("python ", "python %s " % vm.VSS_LAUNCHER)
    assert not list(vm.RUN.rglob("*")), "nothing is written"
    (host.tmp / "has-speed").write_text("1")          # no answer: the unit's work is waited for
    assert vm.speed_came("a" * 12)
    host.rows.write_text("[]")
    assert vm.speed_came("a" * 12)


def test_the_looks_two_words_are_the_witnesss_and_the_token_checks() -> None:
    assert "\nNO_VALUE = %d " % vm.NO_VALUE in (REPO / "sdv/stack/witness.py").read_text(encoding="utf-8")
    assert '\nIN_LAUNCHER = "%s"\n' % vm.VSS_LAUNCHER in (REPO / "sdv/vssauth/vss_auth.py").read_text(encoding="utf-8")


def test_status_says_when_the_updaters_app_is_missing(host: Host) -> None:
    show = host.tmp / "reconcile-show"
    assert vm.app_state().word == "off" and "not installed" in vm.app_state().why
    show.write_text("LoadState=loaded\nActiveState=active\n")
    assert vm.app_state().word == "off" and "at work" in vm.app_state().why
    show.write_text("LoadState=loaded\nActiveState=failed\n")
    assert vm.app_state().word == "failed" and "sudo systemctl start ota-reconcile.service" in vm.app_state().why
    assert "first speed" in vm.app_state().why
    host.rows.write_text(json.dumps([{"id": "a", "name": "sdv-ota-app", "state": "running", "run": "", "tap": False, "app": True}]))
    assert vm.app_state().word == "live"


def test_an_application_with_a_place_of_its_own_has_its_row_and_its_unit_is_held_to_the_tokens(host: Host, monkeypatch: pytest.MonkeyPatch) -> None:
    over, d = "overspeed-warning", str(deployment(host))
    env = install_reconcile(host, "--vss-auth", d)
    monkeypatch.setattr(vm, "RECONCILE_ENV", env)
    assert vm.places() == [] and vm.reconcile_units() == ["ota-reconcile.service"] and [s.name for s in vm.app_states()] == ["app"]
    install_reconcile(host, "--place", over)
    assert vm.places() == [over] and vm.reconcile_units()[1:] == ["ota-reconcile-overspeed-warning.service"]
    box = {"id": "b", "name": "sdv-ota-app-" + over, "state": "running", "run": "", "tap": False, "app": True}
    host.rows.write_text(json.dumps([box]))
    assert [(s.name, s.word) for s in vm.app_states()] == [("app", "off"), ("app " + over, "live")]
    host.rows.write_text(json.dumps([dict(box, name="sdv-ota-app")]))
    assert [s.word for s in vm.app_states()] == ["live", "off"]
    env.with_name("ota-reconcile-%s.env" % over).unlink()                                    # started by hand, with no boot unit
    host.rows.write_text(json.dumps([box]))
    assert [(s.name, s.word) for s in vm.app_states()] == [("app", "off"), ("app " + over, "live")]
    install_reconcile(host, "--place", over)
    faults = [f for f in vm.token_faults({"vss_auth": d}) if "boot unit" in f]
    assert len(faults) == 1 and "of the place " + over in faults[0]


@pytest.mark.parametrize("word, refuses", [("network", False), ("own", True), ("own-step", True)])
def test_every_word_of_the_gate_lets_the_start_through_and_status_says_its_price(host: Host, word: str, refuses: bool) -> None:
    vm.TIME_STATE.write_text(word)
    script(vm.SDV / "timesync/time-check.sh", "echo 'orin: %s'\n" % word)
    assert vm.clock_ready()
    v = vm.Vehicle({"word": "a" * 12, "config": host.config(), "parts": []})
    assert v.boards()[0].why.count("clock: %s (" % word) == 1 and ("updater refuses" in v.boards()[0].why) == refuses


# --- the databroker's tokens (sdv/vssauth) --------------------------------------------------------------------------------------

MAKE = """import sys, time
real, ago = time.time, float(sys.argv[4]) * 86400
time.time = lambda: real() - ago
sys.path.insert(0, sys.argv[1])
import vss_auth
vss_auth.make(sys.argv[2], sys.argv[3], 24)
"""


def deployment(host: Host, feed: str = "vcan", days_ago: float = 0) -> Path:
    """Real tokens of 24 hours, made by sdv/vssauth so many days ago, and named by the config."""
    d = host.tmp / "tokens"
    subprocess.run([sys.executable, "-B", "-c", MAKE, str(REPO / "sdv" / "vssauth"), str(d), feed, str(days_ago)], check=True, timeout=120)
    if not (vm.SDV / "vssauth").exists():
        (vm.SDV / "vssauth").symlink_to(REPO / "sdv" / "vssauth")
    host.write(dict(host.config(), vss_auth=str(d)))
    return d


BROKER_TLS = """import socket, ssl, sys
s = socket.socket(); s.bind(("127.0.0.1", 0)); s.listen(); print(s.getsockname()[1], flush=True)
ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER) if len(sys.argv) > 1 else None
if ctx: ctx.load_cert_chain(sys.argv[1] + "/broker/tls.pem", sys.argv[1] + "/broker/tls.key"); ctx.set_alpn_protocols(["h2"])
while True:
    c = s.accept()[0]
    try:
        c = ctx.wrap_socket(c, server_side=True) if ctx else c
        c.recv(33); c.sendall(bytes([0, 0, 0, 4, 0, 0, 0, 0, 0])); c.recv(1)
    except OSError: pass
    c.close()
"""


def test_a_program_on_the_port_without_the_deployments_certificate_is_not_the_databroker(
        host: Host, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """As `status` sees it; without tokens there is nothing to tell them apart by, and any answer counts as before."""
    d = deployment(host)
    other = tmp_path / "other"
    subprocess.run([sys.executable, "-B", str(REPO / "sdv/vssauth/vss_auth.py"), "make", str(other), "--feed", "vcan"], check=True, timeout=60)
    for argv, with_tokens, without in (([str(d)], True, False), ([str(other)], False, False), ([], False, True)):
        p = subprocess.Popen([sys.executable, "-c", BROKER_TLS, *argv], stdout=subprocess.PIPE, text=True)
        try:
            assert p.stdout is not None
            monkeypatch.setattr(vm, "BROKER_PORT", int(p.stdout.readline()))
            assert vm.broker_answers(str(d)) is with_tokens and vm.broker_answers() is without, argv
        finally:
            p.kill()
            p.wait()
    assert vm.broker_answers(str(d)) is False          # nobody there


def install_reconcile(host: Host, *more: str) -> Path:
    """The updater's boot unit as its own installer writes it, under a root of this test's. Its file of arguments."""
    script(host.tmp / "any-python", "#!/bin/sh\nexit 0\n")
    until = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 3600))
    (host.tmp / "root").mkdir(exist_ok=True)
    subprocess.run(["bash", str(REPO / "sdv/ota/install-reconcile.sh"), "install", "--python", str(host.tmp / "any-python"), "--", "--manifest",
                    "/m/manifest.json", "--host-role", "pc", "--arch", "amd64", "--state", "/m/state", "--wait-databroker", "900",
                    "--valid-until", until, *more],
                   env=dict(os.environ, SDV_RECONCILE_ROOT=str(host.tmp / "root"), SDV_SYSTEMCTL="/bin/true"), check=True, timeout=60)
    return host.tmp / "root" / "etc" / "sdv-local" / "ota-reconcile.env"


def utc(t: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


def test_a_vehicle_started_at_every_boot_outlives_its_tokens(host: Host, monkeypatch: pytest.MonkeyPatch,
                                                             capsys: pytest.CaptureFixture[str]) -> None:
    """Tokens of a day, made eight days ago: they ended while the vehicle was off, and the boot's start finds new ones."""
    allow_tmp(host, monkeypatch)
    d = deployment(host, days_ago=8)
    old = json.loads((d / "deployment.json").read_text())
    assert old["ends"] < time.time()
    assert enable(host, "--yes", *SMALL) == 0
    monkeypatch.setattr(vm, "boot_id", lambda: "boot-2")
    assert host.up("--boot", *SMALL) == 0
    met = host.line()["tokens"]
    assert met["ends"] - met["issued"] == 86400 and met["ends"] > time.time() + 86400 - 600          # for as long as they were made for
    assert met["key_pin"] == old["key_pin"]                                                       # the databroker's key is the same one
    subprocess.run([sys.executable, "-B", str(REPO / "sdv/vssauth/vss_auth.py"), "check", str(d)], check=True, timeout=120)
    capsys.readouterr()
    assert vm.main(["status"]) == 0
    good = "live    its containers run and the databroker answers"
    assert rows_of(capsys.readouterr().out)["stack"] == good + "; its tokens end %s, and are renewed before" % utc(met["ends"])
    assert vm.main(["down"]) == 0

    host.write({k: v for k, v in host.config().items() if k != "vss_auth"})          # off: no token is looked at or spoken of
    before = (d / "deployment.json").read_bytes()
    assert host.up(*SMALL) == 0 and (d / "deployment.json").read_bytes() == before
    assert "tokens" not in host.line() and "SDV_VSS_AUTH" not in host.line()["env"]
    capsys.readouterr()
    assert vm.main(["status"]) == 0 and rows_of(capsys.readouterr().out)["stack"] == good


def test_a_run_goes_on_with_the_tokens_its_keeper_renewed(host: Host, capsys: pytest.CaptureFixture[str]) -> None:
    """As `status` sees it: the end is the deployment's, whatever the run began with, and the spare CAN provider is no fault."""
    d = deployment(host)
    assert host.up(*SMALL) == 0
    run = vm.read_run()
    argv = vm.Vehicle(run).line("keeper")[0]
    assert argv[argv.index("--auth"):][:4] == ["--auth", str(d), "--renew", str(vm.SDV / "vssauth" / "vss_auth.py")]
    run["tokens_end"] = 1_750_000_000
    vm.save_run(run)
    label = next(c["run"] for c in host.containers() if "witness" in c["name"])
    rows = [*host.containers(), {"id": "p1", "name": "sdv-stack-can-provider", "state": "exited", "run": label, "tap": False},
            {"id": "p2", "name": "sdv-stack-can-provider-next", "state": "running", "run": label, "tap": False}]
    host.rows.write_text(json.dumps(rows))
    capsys.readouterr()
    assert vm.main(["status"]) == 0
    doc = json.loads((d / "deployment.json").read_text())
    assert rows_of(capsys.readouterr().out)["stack"].endswith("; its tokens end %s, and are renewed before" % utc(doc["ends"]))
    host.rows.write_text(json.dumps([dict(c, state="exited") if c["id"] == "p2" else c for c in rows]))
    (d / "deployment.json").write_text(json.dumps(dict(doc, ends=1_750_000_000)))
    assert vm.main(["status"]) == 1
    assert "its tokens ended at 2025-06-15T15:06:40Z" in rows_of(capsys.readouterr().out)["stack"]
    (d / "deployment.json").write_text(json.dumps(doc))
    assert vm.main(["status"]) == 1
    assert "not running: sdv-stack-can-provider, sdv-stack-can-provider-next" in rows_of(capsys.readouterr().out)["stack"]


@pytest.mark.parametrize("default", [False, True])
def test_a_start_without_tokens_is_refused_when_the_checks_are_required(host: Host, monkeypatch: pytest.MonkeyPatch,
                                                                        capsys: pytest.CaptureFixture[str], default: bool) -> None:
    """With the default as it is and with the other one; what the config says holds over it."""
    assert vm.VSS_AUTH_REQUIRED is False                       # the chosen default: a change of it is meant to be seen here
    allow_tmp(host, monkeypatch)
    monkeypatch.setattr(vm, "VSS_AUTH_REQUIRED", default)
    plain = host.config()
    host.write(plain if default else dict(plain, vss_auth_required=True))
    capsys.readouterr()
    assert host.up(*SMALL) == 1 and enable(host, "--yes", *SMALL) == 1
    err = capsys.readouterr().err
    assert err.count("names no token deployment: make one") == 2 and not (host.tmp / "stack-line.json").exists()
    assert not list((host.tmp / "units").glob("**/*.service")) and not (vm.STATE / "run.json").exists()
    host.write(dict(plain, vss_auth_required=False) if default else plain)
    assert host.up(*SMALL) == 0 and "SDV_VSS_AUTH" not in host.line()["env"] and "SDV_VSS_AUTH_REQUIRED" not in host.line()["env"]
    assert vm.main(["down"]) == 0
    d = deployment(host)
    host.write(dict(plain, vss_auth=str(d), **({} if default else {"vss_auth_required": True})))
    assert host.up(*SMALL) == 0 and host.line()["env"]["SDV_VSS_AUTH_REQUIRED"] == "1"


def test_no_part_is_started_with_grpcs_own_trace(host: Host, monkeypatch: pytest.MonkeyPatch) -> None:
    """It prints each call's token, and a part's standard error is its log."""
    monkeypatch.setenv("GRPC_TRACE", "all")
    monkeypatch.setenv("GRPC_VERBOSITY", "DEBUG")
    assert host.up(*SMALL) == 0
    assert not [k for k in host.line()["env"] if k.startswith("GRPC_")]


def test_a_failed_renewal_is_the_keepers_fault_until_one_succeeds() -> None:
    said = ["sdv-stack-keeper: the tokens could not be renewed: vss_auth: refused: x"]
    assert vm.keeper_gave_up(said) == said[0]
    assert vm.keeper_gave_up([*said, "sdv-stack-keeper: the tokens were renewed, they end 2026-01-01T00:00:00Z"]) == ""


def test_tokens_that_cannot_be_renewed_stop_the_start(host: Host, capsys: pytest.CaptureFixture[str]) -> None:
    (deployment(host) / "issuer" / "key.pem").chmod(0o644)
    assert host.up(*SMALL) == 1
    out = capsys.readouterr().out
    assert "stack did not start, exit status 2: vss_auth: refused: the key is" in out and str(host.tmp) not in out
    assert not (host.tmp / "stack-line.json").exists() and host.nothing_left()


@pytest.mark.parametrize("fault, words", [("none", "names no token deployment for the vcan feed"),
                                          ("ros", "names no token deployment for the vcan feed"), ("openssl", "openssl is not on PATH")])
def test_a_wrong_deployment_is_refused_before_anything_starts(host: Host, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
                                                              fault: str, words: str) -> None:
    allow_tmp(host, monkeypatch)
    d = deployment(host, feed="ros" if fault == "ros" else "vcan")
    if fault == "none":
        (d / "deployment.json").unlink()
    elif fault == "openssl":
        which = vm.shutil.which
        monkeypatch.setattr(vm.shutil, "which", lambda t: None if t == "openssl" else which(t))
    for rc in (host.up(*SMALL), enable(host, "--yes", *SMALL)):
        assert rc == 1
    err = capsys.readouterr().err
    assert err.count("refused, nothing ") == 2 and err.count(words) == 2 and str(host.tmp) not in err
    assert not (host.tmp / "stack-line.json").exists() and not list((host.tmp / "units").glob("**/*.service"))


def test_the_updaters_boot_unit_needs_the_same_tokens(host: Host, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """Without them the databroker refuses that unit's app, which then never runs; and tokens that only the unit names are never renewed."""
    allow_tmp(host, monkeypatch)
    monkeypatch.setattr(vm, "RECONCILE_ENV", install_reconcile(host))
    assert host.up(*SMALL) == 0 and vm.main(["down"]) == 0          # the switch is off: nothing is asked of the unit
    install_reconcile(host, "--vss-auth", "/nowhere/tokens")
    capsys.readouterr()
    assert host.up(*SMALL) == 1 and enable(host, "--yes", *SMALL) == 1
    err = capsys.readouterr().err
    assert err.count("sudo bash sdv/ota/install-reconcile.sh remove") == 2 and "/nowhere" not in err
    d = deployment(host)
    for more in ((), ("--vss-auth", "%s-old" % d)):
        install_reconcile(host, *more)
        capsys.readouterr()
        assert host.up(*SMALL) == 1 and enable(host, "--yes", *SMALL) == 1
        err = capsys.readouterr().err
        assert err.count("the updater's boot unit") == 2 and err.count("--vss-auth") == 2 and str(host.tmp) not in err
    assert not list((host.tmp / "units").glob("**/*.service")) and not (vm.STATE / "run.json").exists()
    install_reconcile(host, "--vss-auth", str(d))
    assert enable(host, "--yes", *SMALL) == 0 and host.up(*SMALL) == 0


# --- the Orin's own lines ---------------------------------------------------------------------------------------------------

def orin(host: Host, **more: Any) -> Any:
    doc = host.config()
    doc.update(role="orin", **more)
    doc["cockpit"].pop("adb")
    doc["addresses"].update(orin="192.168.0.1", pi4="192.168.1.1", laptops=["192.168.1.10"])
    return vm.Vehicle({"word": "a" * 12, "config": vm.check_config(doc), "parts": list(vm.PARTS), "adb": None, "agent": None})


def test_the_orins_start_lines(host: Host) -> None:
    v = orin(host, feed={"kind": "score", "score_dir": "/set"})
    env = v.stack_env()
    assert (env["SDV_HOST_ROLE"], env["SDV_AFTER_START"], env["SDV_CONTAINER_CPUSET"]) == ("orin", "/bin/true", "3,5")
    argv, env = v.line("feed")
    assert argv == ["sh", "/set/score-start.sh"] and (env["FEED_BIND"], env["FEED_TO"]) == ("192.168.0.1", "192.168.1.1")
    assert env["FEED_TO2"] == "127.0.0.3", "pi4_guest: the guest's vehicle view"
    assert env["FEED_SUPER"] == "cl-super"
    assert orin(host, feed={"kind": "score", "score_dir": "/set", "supervisor": "lifecycle"}).line("feed")[1]["FEED_SUPER"] == "lifecycle"
    del v.at["pi4_guest"]
    assert "FEED_TO2" not in v.line("feed")[1]
    argv, _ = v.line("bridge")
    assert argv[2].endswith("sdv/aaos/vhal_orin.py") and argv[-2:] == ["--serial-file", str(host.tmp / "serial")]
    argv, _ = v.line("push")
    assert argv[argv.index("--adb") + 1].endswith("sdv/aaos/orin-adb") and "/run/sdv-local/cockpit/report/report.json" in argv
    argv, _ = v.line("display")
    assert argv[-4:] == ["--bind", "192.168.0.1", "--client", "192.168.1.10"] and "--drive-state" in argv
    assert argv[argv.index("--pi4-echo") + 1] == "192.168.1.1" and "--pi4" not in argv, "asked, with no port opened for it"
    assert argv[argv.index("--cockpit-report") + 1] == "/run/sdv-local/cockpit/report/report.json"
    v.run["parts"] = ["stack", "display"]
    assert "--cockpit-report" not in v.line("display")[0] and "--drive-state" in v.line("display")[0]


@pytest.mark.parametrize("parts, given", [(("connector", "agent"), True), (("connector",), False), (("agent",), False)])
def test_the_connector_gets_the_agents_report_directory_before_the_agent_starts(host: Host, monkeypatch: pytest.MonkeyPatch, parts: Any,
                                                                               given: bool) -> None:
    v = orin(host, connector={"device_dir": "/device"})
    v.run["parts"] = ["stack", *parts]
    did: List[Any] = []
    monkeypatch.setattr(vm, "others_stack", lambda: [])
    monkeypatch.setattr(vm, "measuring", lambda *_a: [])
    monkeypatch.setattr(v, "make_vcan", lambda: None)
    def quiet(argv: List[str], *_a: Any, **_k: Any) -> Any:
        did.append(list(argv))
        return 0, ""
    monkeypatch.setattr(vm, "quiet", quiet)
    monkeypatch.setattr(v, "step", lambda part, argv, env, _s: did.append((part, env.get("SDV_COCKPIT_REPORT_DIR"))))
    v.start("stack")
    where = "/run/sdv-local/cockpit/report"
    make: List[Any] = ["sudo", "-n", "install", "-d", "-m", "0700", "-o", str(os.getuid()), "-g", str(os.getgid())]
    want: List[Any] = [make + ["/run/sdv-local/cockpit"], make + [where], ("stack", where)]
    assert did == (want if given else [("stack", None)])
    text = (REPO / "sdv" / "cpp" / "cockpitorin" / "sdv_cockpit_orin.cpp").read_text(encoding="utf-8")
    assert 'RUN_DIR = "/run/sdv-local/cockpit", REPORT_DIR = RUN_DIR + "/report"' in text
    if given:
        monkeypatch.setattr(vm, "quiet", lambda *_a, **_k: (1, ""))
        with pytest.raises(vm.VehicleError, match="directories could not be made"):
            v.start("stack")


def test_a_wish_of_the_cloud_is_taken_only_where_the_config_says_so(host: Host, monkeypatch: pytest.MonkeyPatch) -> None:
    vm.STATE.mkdir()
    v = orin(host, connector={"device_dir": "/device"})
    v.run["parts"] = ["stack", "connector", "bridge", "agent"]
    did: List[Any] = []
    monkeypatch.setattr(v, "step", lambda _part, argv, _env, _s: did.append(argv))
    monkeypatch.setattr(vm, "invocation", lambda: "x")
    for wishes in (None, False, True):
        if wishes is not None:
            v.conf["cockpit"] = dict(v.cockpit, wishes=wishes)
            v = vm.Vehicle(dict(v.run, config=vm.check_config(v.conf)))
            monkeypatch.setattr(v, "step", lambda _part, argv, _env, _s: did.append(argv))
        v.start("agent")
        env = v.stack_env()
        assert ("--downlink" in did[-1]) is bool(wishes)
        assert (env.get("SDV_COCKPIT_DOWNLINK"), env.get("SDV_COCKPIT_DESIRED_DIR")) == (
            ("1", "/run/sdv-local/cockpit/desired") if wishes else (None, None))
    assert did[-1][did[-1].index("--downlink") + 1] == "apply"
    text = (REPO / "sdv" / "cpp" / "cockpitorin" / "sdv_cockpit_orin.cpp").read_text(encoding="utf-8")
    assert 'DESIRED_DIR = RUN_DIR + "/desired"' in text
    made: List[str] = []

    def make(argv: List[str], *_a: Any) -> Any:
        made.append(argv[-1])
        return 0, ""
    monkeypatch.setattr(vm, "quiet", make)
    v.make_report_dir()
    assert made == ["/run/sdv-local/cockpit", "/run/sdv-local/cockpit/report", "/run/sdv-local/cockpit/desired"]


def test_on_a_pc_the_agent_gets_the_wishes_directory_only_with_wishes_on(host: Host) -> None:
    conf = host.config()
    v = vm.Vehicle({"word": "a" * 12, "config": conf, "parts": ["bridge", "agent"]})
    assert "--downlink" not in v.line("agent")[0]
    v = vm.Vehicle({"word": "a" * 12, "config": vm.check_config(dict(conf, cockpit=dict(conf["cockpit"], wishes=True))), "parts": ["agent"]})
    v.make_report_dir()
    agent = v.line("agent")[0]
    assert agent[agent.index("--downlink") + 1] == "apply" and Path(agent[agent.index("--desired-dir") + 1]).is_dir()


def test_on_a_pc_the_stack_finds_the_report_directory_too(host: Host, monkeypatch: pytest.MonkeyPatch) -> None:
    v = vm.Vehicle({"word": "a" * 12, "config": dict(host.config(), connector={"device_dir": "/device"}), "parts": ["stack", "connector", "agent"]})
    v.make_report_dir()
    v.make_report_dir()
    assert v.stack_env()["SDV_COCKPIT_REPORT_DIR"] == str(v.report) and v.report.is_dir()


def test_the_agent_and_the_adb_server_of_someone_else_are_left_alone(host: Host, monkeypatch: pytest.MonkeyPatch) -> None:
    v = orin(host)
    calls: List[List[str]] = []

    def quiet(argv: List[Any], *_more: Any) -> Any:
        calls.append([str(x) for x in argv[-2:]])
        return 0, ""
    monkeypatch.setattr(vm, "quiet", quiet)
    monkeypatch.setattr(vm, "invocation", lambda: "theirs")
    monkeypatch.setattr(vm, "adb_server", lambda: {"id": "theirs", "state": "running", "adb": "w"})
    assert v.stop_agent() == [] and v.stop_adb() == [] and calls == []          # this run started neither
    v.run.update(agent="mine", adb="mine")
    assert v.stop_agent() == [] and v.stop_adb() == [] and calls == []          # its own are gone, and another's are there
    v.run.update(agent="theirs", adb="theirs")
    assert v.stop_agent() == [] and calls == [["agent", "stop"]]


@pytest.mark.parametrize("cid, label, kept", [("mine", "w1", False), ("mine", "w2", True), ("other", "w1", True)])
def test_down_after_a_reboot_removes_its_own_adb_server_only(host: Host, cid: str, label: str, kept: bool) -> None:
    """After a reboot sdv-cockpit-orin's word file is gone: its `server stop` ends with 0, and the exited container stays."""
    script(host.tmp / "bin" / "sdv-cockpit-orin", "#!/bin/sh\nexit 0\n")
    host.rows.write_text(json.dumps([{"id": cid, "name": "sdv-aaos-adb", "state": "exited", "run": "", "tap": False, "adb": label}]))
    v = orin(host)
    v.run.update(adb="mine", adb_label="w1")
    assert v.stop_adb() == [] and bool(host.containers()) == kept


def test_vehicle_names_this_tree_to_the_launcher_whose_program_may_be_installed_elsewhere(host: Host) -> None:
    v, tree = orin(host), ["--tree", str(vm.REPO)]
    assert v.cockpit_orin("server", "start", "--serial-file", "F")[1:] == ["server", "start", "--serial-file", "F", *tree]
    assert v.cockpit_orin("agent", "start")[-2:] == tree and v.cockpit_orin("server", "status")[-2:] == tree
    assert v.cockpit_orin("server", "stop")[1:] == ["server", "stop"] and v.cockpit_orin("agent", "stop")[1:] == ["agent", "stop"]


def test_the_adb_server_is_live_by_its_socket(host: Host, monkeypatch: pytest.MonkeyPatch) -> None:
    v, says = orin(host), ["sdv-aaos-adb is running from the pinned image, on a socket of its own"]
    monkeypatch.setattr(vm, "quiet", lambda *_: (0, says[0]))
    assert v.read("adb-server").word == "live"
    says[0] = "sdv-aaos-adb is running from the pinned image, with no socket of its own"
    assert v.read("adb-server").word == "failed"


def test_the_databrokers_tokens_have_one_place(host: Host) -> None:
    v = orin(host)
    assert not any("VSS" in k for p in ("stack", "feed", "display") for k in v.env(p))
    v = orin(host, vss_auth="/tokens")
    assert v.env("feed")["SDV_VSS_AUTH"] == "/tokens" and "SDV_VSS_TOKEN_FILE" not in v.env("feed")
    assert v.env("display")["SDV_VSS_TOKEN_FILE"] == "/tokens/display-egress/token"
    assert v.env("push")["SDV_VSS_TOKEN_FILE"] == "/tokens/cockpit-push/token"


def witness_log(v: Any, age: float, name: str = "vss-witness.jsonl") -> None:
    up = vm.RUN / "runs" / ("20260101-vehicle-" + v.word) / "up"
    up.mkdir(parents=True, exist_ok=True)
    (up / name).write_text("{}\n")
    os.utime(up / name, (time.time() - age, time.time() - age))


def test_the_vehicles_stack_is_a_standing_one(host: Host) -> None:
    argv = orin(host).stack_argv()
    assert argv[argv.index("--app"):][:3] == ["--app", "external", "--standing"]


@pytest.mark.parametrize("ages, why", [([1.0], ""), ([60.0], "no fresh"), ([0.5, 60.0], ""), ([None, 1.0], ""), ([-3600.0], "set back"),
                                       ([0.5, -3600.0], ""),
                                       ([], "no fresh")])
def test_the_values_are_fresh_by_the_witnesss_own_file_and_never_by_one_ahead_of_the_clock(host: Host, ages: List[Any], why: str) -> None:
    """The witness begins its log anew at a size, and the clock may be set back after a file was written."""
    v = orin(host)
    for name, age in zip(("vss-witness.jsonl", "vss-witness.jsonl.1"), ages):
        if age is not None:
            witness_log(v, age, name)
    said = vm.fresh(v.word)
    assert why in said and bool(why) == bool(said)


@pytest.mark.parametrize("part", ["drive", "backup"])
@pytest.mark.parametrize("looks, plays", [([False, False, True], True), ([False] * 20, False)])
def test_a_drive_that_begins_its_log_again_still_plays(host: Host, monkeypatch: pytest.MonkeyPatch, part: str, looks: List[bool],
                                                       plays: bool) -> None:
    """The player pauses between two rounds; one short look at the bus may fall in that pause."""
    v = orin(host)
    witness_log(v, 0.5)
    (vm.RUN / "log").mkdir(parents=True, exist_ok=True)
    (vm.RUN / "log" / (part + ".log")).write_text("")
    left = list(looks)
    monkeypatch.setattr(vm, "frames_seen", lambda wait=0.5: left.pop(0))
    monkeypatch.setattr(vm, "own_processes", lambda *_: {1})
    monkeypatch.setattr(vm, "main_pid", lambda *_: 1)
    monkeypatch.setattr(vm, "connected", lambda *_: True)
    monkeypatch.setattr(vm, "standing", lambda *_: False)
    said = v.fault(part)
    assert (said == "") is plays and ("frames" in said) is not plays


@pytest.mark.parametrize("age, parent, plays", [(5, 7, True), (500, 7, False), (5, 1, False), (None, 7, False)])
def test_a_player_that_was_just_started_is_not_taken_for_one_that_is_gone(host: Host, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                                                                         age: Optional[int], parent: int, plays: bool) -> None:
    """Its loop, process 7, starts a new player after many plays, which may need a while before its first frame."""
    v = orin(host)
    witness_log(v, 0.5)
    left, proc = [False] * 9 + [True], tmp_path / "proc"
    pids = {7} if age is None else {7, 8}
    for pid, old, ppid in ((7, 900, 1), (8, age or 0, parent)):
        (proc / str(pid)).mkdir(parents=True)
        start = int((1000 - old) * os.sysconf("SC_CLK_TCK"))
        (proc / str(pid) / "stat").write_text("%d (can player) S %d %s %d 0 0\n" % (pid, ppid, " ".join(["0"] * 17), start))
    (proc / "uptime").write_text("1000.00 1.00\n")
    monkeypatch.setattr(vm, "PROC", proc)
    monkeypatch.setattr(vm, "frames_seen", lambda wait=0.5: left.pop(0))
    monkeypatch.setattr(vm, "own_processes", lambda *_: pids)
    monkeypatch.setattr(vm, "main_pid", lambda *_: 7)
    assert (v.fault("drive") == "") is plays
    if plays:          # and not for ever: a player that is started over and over and sends nothing
        monkeypatch.setattr(vm, "PLAYER_S", 0.0)
        left[:] = [False] * 20
        assert "no frames appear" in v.fault("drive")


def test_a_push_log_ahead_of_the_clock_is_not_a_fresh_send(host: Host, monkeypatch: pytest.MonkeyPatch) -> None:
    v = orin(host)
    (vm.RUN / "log").mkdir(parents=True, exist_ok=True)
    log = vm.RUN / "log" / "push.log"
    log.write_text('{"event":"live-sent"}\n')
    monkeypatch.setattr(vm, "own_processes", lambda *_: {1})
    monkeypatch.setattr(vm, "main_pid", lambda *_: 1)
    assert v.fault("push") == ""
    os.utime(log, (time.time() + 3600, time.time() + 3600))
    assert "set back" in v.fault("push")


def test_a_keeper_that_gave_up_is_a_fault(host: Host, monkeypatch: pytest.MonkeyPatch) -> None:
    v = orin(host)
    monkeypatch.setattr(vm, "own_stack", lambda _word: [{"run": "r/up"}])
    argv, _ = v.line("keeper")
    at = argv.index("--run")
    assert argv[at:at + 6] == ["--run", "r/up", "--databroker", "127.0.0.1:%d" % vm.BROKER_PORT, "--can", vm.VCAN]
    (vm.RUN / "log").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(vm, "own_processes", lambda *_: {1})
    monkeypatch.setattr(vm, "main_pid", lambda *_: 1)
    said = "sdv-stack-keeper: watches 4 containers\n"
    for more, why in (("", ""), ("sdv-stack-keeper: the tries are spent: the databroker does not come back\n", "the tries are spent")):
        said += more
        (vm.RUN / "log" / "keeper.log").write_text(said)
        assert why in v.fault("keeper") and bool(why) == bool(v.fault("keeper"))


@pytest.mark.parametrize("after, fault", [
    ("", True), ("a started again, try 1 of 10", True), ("w started again, try 1 of 10", False), ("w works again", False),
    ("w could not be started, try 1 of 10: x", True),
    ("w started again, try 1 of 10\nsdv-stack-keeper: w: the tries are spent, it stays as it is", True)])
def test_a_container_that_was_given_up_and_came_back_is_no_fault(after: str, fault: bool) -> None:
    said = "sdv-stack-keeper: watches 4 containers\nsdv-stack-keeper: w: the tries are spent, it stays as it is\nsdv-stack-keeper: "
    assert ("spent" in vm.keeper_gave_up((said + after).splitlines())) == fault


@pytest.mark.parametrize("said, why", [("batch", ""), ("publish-failed", "last send failed"), ("connect-failed", "tries again")])
def test_the_connectors_row_tells_a_link_that_never_opened(host: Host, monkeypatch: pytest.MonkeyPatch, said: str, why: str) -> None:
    v = orin(host)
    monkeypatch.setattr(v, "stack_containers", lambda: [{"id": "c", "name": "sdv-stack-connector", "state": "running"}])
    monkeypatch.setattr(vm, "quiet", lambda *_: (0, '{"event":"start"}\n{"event":"%s"}\n' % said))
    vm.owner.change(vm.CONSENT, "given", ["drive"])
    assert why in v.fault("connector") and bool(why) == bool(v.fault("connector"))


@pytest.mark.parametrize("link, age, why", [('{"version":1,"up":false}', 0, "it has no connection to the twin"),
                                            ('{"version":1,"up":true}', 0, "its last send failed"),
                                            ('{"version":1,"up":false}', 60, "its last send failed"), ("[]", 0, "its last send failed"),
                                            (None, 0, "its last send failed")])
@pytest.mark.parametrize("named", [True, False])
def test_a_twin_that_went_away_is_told_from_a_send_that_failed_by_the_connectors_own_word(
        host: Host, monkeypatch: pytest.MonkeyPatch, link: Optional[str], age: float, why: str, named: bool) -> None:
    """The fault record has another word for the two: `away` and `not-working` (hangs, sdv/cpp/faultlog)."""
    v = orin(host)
    monkeypatch.setattr(v, "stack_containers", lambda: [{"id": "c", "name": "sdv-stack-connector", "state": "running"}])
    said = ['{"event":"batch"}\n{"event":"publish-failed"}\n']
    monkeypatch.setattr(vm, "quiet", lambda *_: (0, said[0]))
    vm.owner.change(vm.CONSENT, "given", ["drive"])
    spool = host.tmp / "spool" if named else vm.RUN / "runs" / ("20260101-vehicle-" + v.word) / "up" / "spool"          # the stack's own
    spool.mkdir(parents=True)
    v.conf["connector"].pop("spool_dir", None)
    if named:
        v.conf["connector"]["spool_dir"] = str(spool)
    if link is not None:
        (spool / "cloud-link.json").write_text(link)
        os.utime(spool / "cloud-link.json", (time.time() - age,) * 2)
    assert v.fault("connector") == why
    said[0] = '{"event":"batch"}'
    assert v.fault("connector") == "", "what goes out goes out"


def test_the_connectors_row_says_what_an_hours_cap_holds_back_and_no_more_once_it_ends(host: Host, monkeypatch: pytest.MonkeyPatch) -> None:
    v = orin(host)
    monkeypatch.setattr(v, "stack_containers", lambda: [{"id": "c", "name": "sdv-stack-connector", "state": "running"}])
    vm.owner.change(vm.CONSENT, "given", ["drive"])
    lines = ['{"event":"cap","what":"gets","held":true}', '{"event":"cap","what":"rejected","held":true}', '{"event":"batch"}']
    monkeypatch.setattr(vm, "quiet", lambda *_: (0, "\n".join(lines)))
    row = v.read("connector")
    assert row.word == "live" and "asks the twin for new orders less often" in row.why and "its reports to the twin wait" in row.why
    lines.insert(2, '{"event":"start"}')          # a process that began since holds nothing back until it says so
    assert v.read("connector").why == vm.GOOD["connector"]
    lines[2] = '{"event":"cap","what":"gets","held":false}'
    assert "less often" not in v.read("connector").why and "its reports to the twin wait" in v.read("connector").why
    lines.insert(3, '{"event":"cap","what":"rejected","held":false}')
    assert v.read("connector").why == vm.GOOD["connector"]


@pytest.mark.parametrize("said, why", [("config", ""), ("publish-failed", "no connection to the twin"),
                                       ("connect-failed", "no connection to the twin")])
def test_without_a_consent_a_link_that_never_opened_is_still_told_and_silence_is_none(host: Host, monkeypatch: pytest.MonkeyPatch,
                                                                                      said: str, why: str) -> None:
    v = orin(host)
    monkeypatch.setattr(v, "stack_containers", lambda: [{"id": "c", "name": "sdv-stack-connector", "state": "running"}])
    monkeypatch.setattr(vm, "quiet", lambda *_: (0, '{"event":"start"}\n{"event":"%s"}\n' % said))
    assert v.fault("connector") == ("it has " + why if why else "")


PLAYER_HELD = r'''
import json, os, signal, socket, struct, subprocess, sys, time
from pathlib import Path
line, log = json.loads(sys.argv[1]), Path(sys.argv[2])
log.write_text("".join("(%.3f) vcan0 100#%04X000000000000\n" % (1000 + k * 0.02, k) for k in range(3000)))
for a in (["link", "add", "vcan0", "type", "vcan"], ["link", "set", "vcan0", "up"]):
    subprocess.run(["ip", *a], check=True)
s = socket.socket(socket.AF_CAN, socket.SOCK_RAW, socket.CAN_RAW)
s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 20)
s.bind(("vcan0",))
s.settimeout(20)
def frame():
    raw = s.recv(16)
    return time.monotonic(), int(raw[8:10].hex(), 16)
p = subprocess.Popen(line, stdout=subprocess.DEVNULL)
begun, k = frame()
out = []
for hold in (1.0, 3.0):
    while time.monotonic() < begun + k * 0.02 + 1:
        t, k = frame()
        if t - begun > k * 0.02 + 0.5: out.append((hold, k, round(t - begun - k * 0.02, 2)))
        if t > begun + 2 * hold: break
    os.kill(p.pid, signal.SIGSTOP)
    time.sleep(hold)
    os.kill(p.pid, signal.SIGCONT)
end = time.monotonic() + 2
while time.monotonic() < end:
    t, k = frame()
    if t - begun > k * 0.02 + 0.5: out.append(("end", k, round(t - begun - k * 0.02, 2)))
subprocess.run(["ip", "link", "set", "vcan0", "down"], check=True)
print(json.dumps([len(out), out[:3], k > 200, p.wait(20) != 0]))
'''


def test_a_player_that_was_held_sends_none_of_what_it_missed(host: Host, tmp_path: Path) -> None:
    """The databroker stamps what comes as new, so an old value must not come. The run's own line, on a vcan0 of the test's own."""
    python = Path(os.environ.get("SDV_SIM_VENV", "~/sdv-sim-venv")).expanduser() / "bin" / "python"
    if not python.exists() or subprocess.run(["unshare", "-rn", "sh", "-c", "ip link add vcan0 type vcan"], capture_output=True).returncode != 0:
        pytest.skip("needs the stack's python with python-can, and a vcan interface in a namespace of the test's own")
    doc = host.config()
    doc["stack"]["venv"] = str(python.parents[1])
    line = vm.Vehicle({"word": "a" * 12, "config": doc, "parts": ["drive"]}).line("drive")[0]
    line = line[line.index(str(python)):]
    line = [a.replace(str(vm.SDV), str(REPO / "sdv")) for a in line[:-1]] + [str(tmp_path / "drive.log")]
    r = subprocess.run(["unshare", "-rn", sys.executable, "-c", PLAYER_HELD, json.dumps(line), line[-1]], capture_output=True, text=True, timeout=90)
    assert r.returncode == 0, r.stderr[-2000:]
    assert json.loads(r.stdout) == [0, [], True, True], r.stderr[-2000:]


@pytest.mark.skipif(shutil.which("cc") is None, reason="needs a C compiler for cl-super")
def test_s_cores_feed_is_failed_once_its_reader_is_down(host: Host, tmp_path: Path) -> None:
    """The real cl-super over two stand-ins: cl-gw, which holds the socket to the Pi 4 and turns, and cl-feed. While cl-feed is
    down cl-gw goes on as before, so the socket alone would read live."""
    src = REPO / "sdv" / "cluster"
    subprocess.run(["cc", "-std=c99", "-D_POSIX_C_SOURCE=200809L", "-o", str(tmp_path / "cl-super"), str(src / "cl_super.c"),
                    str(src / "cl_super_main.c")], check=True)
    sleeper = tmp_path / "turn.c"
    sleeper.write_text("""#define _POSIX_C_SOURCE 200809L
#include <arpa/inet.h>
#include <stdlib.h>
#include <sys/socket.h>
#include <time.h>
int main(int c, char **v) {
    struct sockaddr_in a = { .sin_family = AF_INET };
    struct timespec t = { 0, 50000000 };
    if (c > 1) {
        a.sin_port = htons((unsigned short)atoi(v[2]));
        inet_pton(AF_INET, v[1], &a.sin_addr);
        if (connect(socket(AF_INET, SOCK_DGRAM, 0), (struct sockaddr *)&a, sizeof a)) return 1;
    }
    for (;;) nanosleep(&t, 0);
}
""")
    for name in ("cl-gw", "cl-feed"):
        subprocess.run(["cc", "-o", str(tmp_path / name), str(sleeper)], check=True)
    script(tmp_path / "bad" / "cl-feed", "#!/bin/sh\nexit 1\n")
    v = orin(host, feed={"kind": "score", "score_dir": "/set"})
    v.word = os.urandom(6).hex()          # real processes are found by it: another run of this test may go on beside
    (vm.RUN / "log").mkdir(parents=True, exist_ok=True)
    witness_log(v, 0.0)
    for reader, waited, why in ((tmp_path / "cl-feed", lambda why: not why, ""),
                                (tmp_path / "bad" / "cl-feed", lambda why: "does not run" in why or "gave a program up" in why, "cl-feed")):
        argv = [str(tmp_path / "cl-super"), "--child", "gw", "--", str(tmp_path / "cl-gw"), v.at["pi4"], str(vm.FEED_PORT), ";",
                "--child", "feed", "--", str(reader), ";"]
        p = subprocess.Popen(["/bin/sh", "-c", vm.WRAP, "sdv-vehicle", str(vm.RUN / "log" / "feed"), *argv], stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
                             env=dict(os.environ, **{vm.RUN_ENV: v.word, vm.PART_ENV: "feed"}))
        try:
            end = time.monotonic() + 20
            while not waited(v.fault("feed")) and time.monotonic() < end:
                time.sleep(0.05)
            time.sleep(0.5)          # cl-gw is up by now in either case, and holds its socket
            witness_log(v, 0.0)
            said = v.fault("feed")
            assert why in said and bool(why) == bool(said)
        finally:
            vm.send(vm.own_processes(v.word, "feed"), signal.SIGKILL)          # one of them may have ended with its parent by now
            p.wait(10)


@pytest.mark.parametrize("value, refused", [("lifecycle", True), ("secretvalue", True), ("cl-super", False)])
def test_a_supervisor_named_in_the_environment_alone_is_refused_and_not_dropped(host: Host, monkeypatch: pytest.MonkeyPatch,
                                                                                capsys: pytest.CaptureFixture[str], value: str,
                                                                                refused: bool) -> None:
    monkeypatch.setenv("FEED_SUPER", value)
    monkeypatch.setattr(vm, "measuring", lambda *_: ["stopped here"])
    assert host.up() == 1
    err = capsys.readouterr().err
    assert ("feed.supervisor names it" in err) is refused and ("stopped here" in err) is not refused and "secretvalue" not in err


def test_what_a_parts_programs_start_with_an_environment_of_its_own_is_the_parts(host: Host) -> None:
    """As S-CORE's launch manager starts the feed's two."""
    word = os.urandom(6).hex()
    p = subprocess.Popen(["/bin/sh", "-c", "env -i /bin/sh -c 'sleep 61 & wait' & wait"], start_new_session=True,
                         env={**os.environ, vm.RUN_ENV: word, vm.PART_ENV: "feed"})
    try:
        end = time.monotonic() + 20
        while "sleep" not in {vm.comm_of(pid) for pid in vm.own_processes(word, "feed")}:
            assert time.monotonic() < end
            time.sleep(0.02)
        assert not vm.own_processes(word, "backup")
    finally:
        os.killpg(p.pid, signal.SIGKILL)
        p.wait(10)


@pytest.mark.parametrize("comes, late, why", [(True, 99, "CAN provider"), (True, 2, ""), (False, 99, "")])
def test_a_can_provider_that_hears_nothing_is_named(host: Host, monkeypatch: pytest.MonkeyPatch, comes: bool, late: int, why: str) -> None:
    """Its container runs. A bus that is still, and the first frames after a pause, are no fault of its."""
    v, looks = orin(host), [0]

    def fresh(_word: str) -> str:
        looks[0] += 1
        return "old" if looks[0] <= late else ""
    v._stack = [{"id": "1", "name": "sdv-stack-%s" % n, "state": "running", "run": "r", "adb": ""} for n in ("databroker", "can-provider", "witness")]
    monkeypatch.setattr(vm, "witness_of", lambda _c: "1")
    monkeypatch.setattr(vm, "broker_answers", lambda *_: True)
    monkeypatch.setattr(vm, "frames_seen", lambda: comes)
    monkeypatch.setattr(vm, "fresh", fresh)
    monkeypatch.setattr(vm, "PLAYER_S", 1.0)
    assert why in v.fault("stack") and bool(why) == bool(v.fault("stack"))


LOOP = "import sys; from pathlib import Path; sys.path.insert(0, %r); import vehicle as vm; vm.NET = Path(%r); sys.exit(vm.again(%r, plays=True))"


def test_a_player_ends_with_its_loop_and_the_loop_with_the_bus(tmp_path: Path) -> None:
    net, starts = tmp_path / "net", tmp_path / "starts"
    flags = net / vm.VCAN / "flags"
    flags.parent.mkdir(parents=True)
    flags.write_text("0x1003\n")
    player = ["/bin/sh", "-c", "echo $$ >> %s; while [ $((0x1 & $(cat %s))) = 1 ]; do sleep 0.02; done; exit 1" % (starts, flags)]

    def begin() -> "subprocess.Popen[bytes]":
        return subprocess.Popen([sys.executable, "-B", "-c", LOOP % (str(REPO / "sdv" / "vehicle"), str(net), player)], stdout=subprocess.DEVNULL)
    p = begin()

    def until(what: Any) -> None:
        end = time.monotonic() + 20
        while not what():
            assert time.monotonic() < end and p.poll() is None
            time.sleep(0.02)

    def pids() -> List[int]:
        return [int(n) for n in starts.read_text().split()] if starts.exists() else []
    try:
        until(lambda: len(pids()) == 1)
        flags.write_text("0x1002\n")
        assert p.wait(20) == vm.BUS_LOST and len(pids()) == 1
        flags.write_text("0x1003\n")
        p = begin()
        until(lambda: len(pids()) == 2)
        os.kill(p.pid, signal.SIGKILL)
        p.wait(10)
        end = time.monotonic() + 20
        while vm.stat_of(Path("/proc/%d/stat" % pids()[1]))[:1] not in ([], ["Z"]):
            assert time.monotonic() < end, "the player goes on without its loop"
            time.sleep(0.02)
    finally:
        p.kill()
        p.wait(10)


FLAPS = '''
import socket, subprocess, sys, time
from pathlib import Path
sys.path.insert(0, %r)
import vehicle as vm
def ip(*a): subprocess.run(["ip", "link", *a], check=True)
ip("add", vm.VCAN, "type", "vcan"); ip("set", vm.VCAN, "up")
player = """import socket, sys, time
s = socket.socket(socket.AF_CAN, socket.SOCK_RAW, socket.CAN_RAW)
s.bind((sys.argv[1],))
open("starts", "a").write("x")
while True:
    s.send(bytes(16))
    time.sleep(0.005)"""
again = "import sys; sys.path.insert(0, %r); import vehicle as vm; sys.exit(vm.again(sys.argv[1:], plays=True))"
def begin(n):
    p = subprocess.Popen([sys.executable, "-B", "-c", again, sys.executable, "-c", player, vm.VCAN])
    end = time.monotonic() + 20
    while not (Path("starts").exists() and len(Path("starts").read_text()) == n):
        assert p.poll() is None and time.monotonic() < end
        time.sleep(0.02)
    time.sleep(0.1)
    return p
for n, pause in enumerate((0.0, 0.05, 0.3), 1):
    loop = begin(n); ip("set", vm.VCAN, "down"); time.sleep(pause); ip("set", vm.VCAN, "up"); assert loop.wait(20) == vm.BUS_LOST
loop = begin(4)
index = str(socket.if_nametoindex(vm.VCAN))
subprocess.run(["sh", "-c", "ip link del $0; ip link add dev $0 index $1 type vcan; ip link set $0 up", vm.VCAN, index], check=True)
assert loop.wait(20) == vm.BUS_LOST
loop = begin(5)
loop.terminate(); assert loop.wait(10) == 0
'''


def test_a_loop_ends_with_an_interface_that_was_away_for_a_moment(tmp_path: Path) -> None:
    """On a bus of its own in a network namespace: down for no time, 0.05 s and 0.3 s, and removed and made again with the same index."""
    if shutil.which("unshare") is None or subprocess.run(["unshare", "-rn", "true"], capture_output=True, timeout=60).returncode != 0:
        pytest.skip("this kernel refuses an unprivileged user and network namespace")
    if not any(ln.startswith("vcan ") for ln in Path("/proc/modules").read_text(encoding="ascii").splitlines()):
        pytest.skip("the vcan module is not loaded")
    at = str(REPO / "sdv" / "vehicle")
    r = subprocess.run(["unshare", "-rn", sys.executable, "-B", "-c", FLAPS % (at, at)], cwd=tmp_path, capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr[-2000:]


def test_s_cores_feed_names_the_program_its_supervisor_gave_up(host: Host, monkeypatch: pytest.MonkeyPatch) -> None:
    v = orin(host, feed={"kind": "score", "score_dir": "/set"})
    monkeypatch.setattr(vm, "own_processes", lambda *_: {1})
    monkeypatch.setattr(vm, "main_pid", lambda *_: 1)
    monkeypatch.setattr(vm, "log_lines", lambda *_: ["cl-super: feed: exit status 1; down: 10 starts in 60000 ms are spent", "gw: still here"])
    assert v.fault("feed").startswith("its supervisor gave a program up: cl-super: feed")


def test_the_agents_report_is_old_at_one_age_for_all(host: Host, monkeypatch: pytest.MonkeyPatch) -> None:
    """What `status` calls an old report is what app_status.py leaves out of its send."""
    v, report = vm.Vehicle({"word": "a" * 12, "config": host.config(), "parts": ["agent"]}), vm.RUN / "report" / "report.json"
    report.parent.mkdir(parents=True)
    report.write_text('{"cockpit_link": "up"}')
    monkeypatch.setattr(vm.app_status, "REPORT_MAX_AGE_S", 200.0)
    for age, old in ((190, False), (210, True)):
        os.utime(report, (time.time() - age,) * 2)
        assert ("is old" in v.link()) == old and (vm.app_status.read_link(report) is None) == old


def test_the_user_is_told_of_an_update_only_where_the_config_says_so(host: Host) -> None:
    v = orin(host)
    c = dict(v.cockpit, status_file="/run/x/status.json")
    v.conf["cockpit"] = v.cockpit = c
    assert "--update" not in v.line("push")[0]
    c["answer_dir"] = "/run/y"
    assert v.line("push")[0][-4:] == ["--update", "/run/x/update.json", "--answer", "/run/y/update-answer.json"]


def test_status_tells_the_last_answer_to_an_update_with_its_time(host: Host, tmp_path: Path) -> None:
    conf = {"cockpit": {"status_file": str(tmp_path / "status.json"), "answer_dir": "/run/y"}}
    doc: Dict[str, Any] = {"app": "hard-brake-hazard", "app_version": "2.1.0", "state": "refused", "said": {"answer": "no", "time": 1767225600}}
    assert vm.update_answer({}) == vm.update_answer(conf) == ""
    (tmp_path / "update.json").write_text(json.dumps(doc))
    assert vm.update_answer(conf) == "the update hard-brake-hazard 2.1.0, now refused: the cockpit's answer was `no`, at 2026-01-01T00:00:00Z"
    for bad in (None, {"answer": "maybe", "time": 1}, {"answer": "no", "time": "1"}):
        (tmp_path / "update.json").write_text(json.dumps(dict(doc, said=bad)))
        assert vm.update_answer(conf) == ""


def test_status_says_that_the_app_is_too_old_for_its_answers(host: Host, monkeypatch: pytest.MonkeyPatch) -> None:
    v = orin(host)
    v.conf["cockpit"] = v.cockpit = dict(v.cockpit, status_file="/run/x/status.json", answer_dir="/run/y")
    log: List[str] = []
    monkeypatch.setattr(vm, "log_lines", lambda name: log if name == "push" else [])
    assert vm.app_note(v) == ""
    refused, live = '{"event":"answer-refused","t":1}', '{"event":"live-sent","t":2}'
    log += ['{"event":"update-sent","t":0}', refused, live]
    assert "the cockpit app is older" in vm.app_note(v) and "Renew the app" in vm.app_note(v)
    for after in ("answer-heard", "answer", "update-sent"):                 # renewed, answered, or another state of the update
        log[:] = [refused, live, '{"event":"%s","t":3}' % after, live]
        assert vm.app_note(v) == "", after


def test_up_and_status_say_that_the_cockpit_will_not_know_the_cloud_link(host: Host, capsys: pytest.CaptureFixture[str]) -> None:
    word = "the cockpit will not know whether the cloud is connected"
    assert host.up("--connector") == 0 and capsys.readouterr().out.count(word) == 1
    vm.status()
    assert capsys.readouterr().out.count(word) == 1
    v = orin(host)
    assert word in vm.cloud_note(v)
    v.conf["connector"]["spool_dir"] = "/run/y"
    assert vm.cloud_note(v) == ""
    del v.conf["connector"]["spool_dir"]
    v.run["parts"] = [p for p in v.run["parts"] if p != "connector"]
    assert vm.cloud_note(v) == ""


def test_the_cockpits_cloud_word_comes_from_the_connector_that_this_run_starts(host: Host) -> None:
    v = orin(host)
    assert "--cloud" not in v.line("push")[0]                         # a connector with a spool of the stack's own: its file is not found
    v.conf["connector"]["spool_dir"] = "/run/y"
    argv = v.line("push")[0]
    assert argv[argv.index("--cloud") + 1] == "/run/y/cloud-link.json"
    v.run["parts"] = [p for p in v.run["parts"] if p != "connector"]
    assert "--cloud" not in v.line("push")[0]


# --- the config file ----------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("section, key, value", [
    ("", "role", "secretvalue"), ("", "cpus", "3-5"), ("", "format", True), ("", "extra", "secretvalue"), ("", "standing", ["pathd"]),
    ("", "standing", "secretvalue"), ("", "vss_auth", "secretvalue"), ("", "vss_auth", "/a b"),
    ("addresses", "pi4", "203.0.113.5"),
    ("addresses", "orin", "secretvalue"), ("addresses", "laptops", []), ("stack", "venv", "secretvalue"), ("stack", "images", "pull"),
    ("feed", "kind", "score"), ("feed", "drive_state", 1), ("feed", "supervisor", "cl-super"),
    ("feed", "supervisor", "secretvalue"), ("car_state", "simulate", "speed"), ("cockpit", "state_dir", "/a:/b"),
    ("cockpit", "answer_dir", "/a"), ("cockpit", "wishes", "true"),
    ("connector", "spool_dir", "/a")])
def test_a_wrong_config_is_refused_by_key_and_never_by_value(host: Host, capsys: pytest.CaptureFixture[str], section: str, key: str,
                                                             value: Any) -> None:
    doc = host.config()
    (doc[section] if section else doc)[key] = value
    host.write(doc)
    assert host.up() == 1
    err = capsys.readouterr().err
    assert "the config is refused" in err and "secretvalue" not in err and "203.0.113.5" not in err
    assert key == "extra" or section in err


def test_the_guests_address_is_not_the_pi_4s(host: Host, capsys: pytest.CaptureFixture[str]) -> None:
    doc = host.config()
    doc["addresses"]["pi4_guest"] = doc["addresses"]["pi4"]
    host.write(doc)
    assert host.up() == 1
    err = capsys.readouterr().err
    assert "addresses.pi4_guest is addresses.pi4:" in err and doc["addresses"]["pi4"] not in err


def test_the_config_files_own_rules(host: Host, capsys: pytest.CaptureFixture[str]) -> None:
    good = host.conf.read_text()
    host.conf.chmod(0o644)
    assert host.up() == 1 and "mode 0600" in capsys.readouterr().err
    host.conf.chmod(0o600)
    host.conf.write_text(good[:-1] + ', "role": "pc"}')
    assert host.up() == 1 and "a key twice" in capsys.readouterr().err
    inside = vm.REPO / "vehicle.json"
    inside.write_text(good)
    inside.chmod(0o600)
    assert vm.main(["up", "--config", str(inside)]) == 1 and "inside the repo" in capsys.readouterr().err
    host.conf.unlink()
    host.conf.symlink_to(inside)
    assert host.up() == 1 and "cannot be opened" in capsys.readouterr().err


def test_the_example_has_the_form_and_no_address_that_works() -> None:
    doc = json.loads((REPO / "sdv" / "vehicle" / "vehicle.example.json").read_text(encoding="utf-8"))
    with pytest.raises(vm.VehicleError) as why:
        vm.check_config(doc)
    assert str(why.value).count(" is not ") == 4 and "missing" not in str(why.value) and "unknown" not in str(why.value)
    doc["addresses"] = {"orin": "10.0.0.1", "pi4": "10.0.0.2"}
    assert vm.check_config(doc)["role"] == "orin" and "vss_auth" not in doc


def test_the_example_loads_the_signals_its_push_reads() -> None:
    """The overspeed app's signals are in no generated catalogue: without them the push has nothing to send, for ever."""
    doc = json.loads((REPO / "sdv" / "vehicle" / "vehicle.example.json").read_text(encoding="utf-8"))
    parts = vm.asked_parts(doc, [], False)
    loaded = vm.Vehicle({"word": "a" * 12, "config": doc, "parts": parts}).stack_env().get("SDV_APP_SIGNALS", "")
    have: List[str] = []

    def leaves(nodes: Dict[str, Any], path: str) -> None:
        for name, node in nodes.items():
            have.append(path + name)
            leaves(node.get("children", {}), path + name + ".")
    for app in filter(None, loaded.split(",")):
        leaves(json.loads((REPO / "sdv" / "apps" / app / "appstate.vss.json").read_text(encoding="utf-8")), "")
    reads = re.findall(r'const P_[A-Z]+ = "([^"]+)"', (REPO / "sdv/cpp/cockpitpush/sdv_cockpit_push.cpp").read_text(encoding="utf-8"))
    assert "push" in parts and len(reads) == 3 and set(reads) <= set(have)


def test_redact() -> None:
    conf = {"a": {"x": "/one/two", "y": "10.0.0.5"}}
    assert vm.redact("at /one/two/three and 10.0.0.5:7190, 10.1.2.3, 127.0.0.1", conf) == "at <path> and <address>:7190, <address>, 127.0.0.1"
    assert vm.redact("open /home/someone/key: linux/arm64, sdv/stack/stack.py, 12:30:01") == "open <path>: linux/arm64, sdv/stack/stack.py, 12:30:01"
    assert vm.redact("lladdr 02:00:5e:00:53:01 fe80::1:2:3") == "lladdr <address> <address>"


@pytest.mark.parametrize("text, want", [
    ("open /home/somebody/my dir/key.pem failed", "open <path> failed"), ("open '/home/somebody/my dir' failed", "open '<path>' failed"),
    ("fe80::1%eth0 and fe80::1: refused, ::1", "<address> and <address>: refused, <address>"), ("at 12:30:01 std::string", "at 12:30:01 std::string"),
    ("ssh somebody@pi4-board.lan refused", "ssh <host> refused"), ("pi4-board.lan pi4-board other", "<host> <host> other"),
    ("~/secret/file", "<path>"), ("C:\\Users\\somebody\\x", "<path>")])
def test_redact_takes_the_harder_forms(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, text: str, want: str) -> None:
    (tmp_path / "hosts").write_text("127.0.0.1 localhost\n203.0.113.5 pi4-board  # the Pi\n")
    monkeypatch.setattr(vm, "HOSTS", tmp_path / "hosts")
    assert vm.redact(text) == want


def test_the_drive_is_played_without_a_pause() -> None:
    assert vm.looped("(5.0) vcan0 1#0\n(6.0) vcan0 1#1\n", 2).splitlines() == [
        "(0.000000) vcan0 1#0", "(1.000000) vcan0 1#1", "(1.100000) vcan0 1#0", "(2.100000) vcan0 1#1"]
    with pytest.raises(vm.VehicleError):
        vm.looped("", 2)


# --- the recorder's switch, the consent record and a new owner ------------------------------------------------------------

def row(text: str, name: str) -> str:
    return next(ln[12:] for ln in text.splitlines() if ln[:11].strip() == name)


def states(capsys: pytest.CaptureFixture[str]) -> Dict[str, str]:
    capsys.readouterr()
    vm.main(["status"])
    text = capsys.readouterr().out
    return {name: row(text, name) for name in ("recorder", "consent", "connector", "stack")}


def test_nobody_asked_is_a_state_of_its_own_and_no_fault(host: Host, capsys: pytest.CaptureFixture[str]) -> None:
    assert vm.main(["consent", "show"]) == 0 and not vm.CONSENT.exists()          # looking writes nothing
    assert capsys.readouterr().out.count("never asked") == len(vm.owner.consent.PURPOSES)
    assert host.up("--connector") == 0
    assert host.line()["env"]["SDV_CONSENT_DIR"] == str(vm.CONSENT) and "--recorder" not in host.line()["args"]
    got = states(capsys)
    assert got["recorder"].startswith("off") and "never asked" in got["recorder"]
    assert got["consent"].startswith("off") and "never asked" in got["consent"] and "consent give all" in got["consent"]
    assert got["connector"].startswith("live") and "for the update only" in got["connector"] and "never asked" in got["connector"]
    assert got["stack"].startswith("live"), "a recorder that waits for a consent is no broken stack"


def test_a_lost_link_is_still_a_fault_without_a_consent(host: Host, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    assert host.up("--connector") == 0
    monkeypatch.setenv("STUB_LOGS", '{"event":"config"}\n{"event":"connect-failed"}')
    assert states(capsys)["connector"].startswith("failed")


def kept_by(host: Host) -> Path:
    """What a drive of this run would have left, in every file there can be."""
    up, = (vm.RUN / "runs").glob("*/up")
    for name in KEPT:
        (up / name).write_text("a value")
    return up


KEPT = ("vss-recorder.csv", "vss-witness.jsonl", "vss-witness.jsonl.1")


def test_one_command_gives_every_consent_and_one_takes_it_back_with_what_was_kept(host: Host, capsys: pytest.CaptureFixture[str]) -> None:
    assert host.up("--connector") == 0
    assert not any("recorder" in c["name"] for c in host.containers()), "the stack stands: its witness keeps the values"
    assert vm.main(["consent", "give", "all"]) == 0
    assert vm.owner.consent.read(vm.CONSENT).allowed == set(vm.owner.consent.PURPOSES) | {"update"}
    got = states(capsys)
    assert got["recorder"].startswith("live") and got["connector"].startswith("live") and "update only" not in got["connector"]
    assert "drive given, cockpit given, remote given, recorder given" in got["consent"]
    kept = kept_by(host)
    assert vm.main(["consent", "withdraw", "all"]) == 0
    assert [p.name for p in kept.iterdir()] == ["vss-witness.jsonl"] and (kept / "vss-witness.jsonl").read_text() == ""
    got = states(capsys)
    assert got["recorder"].startswith("off") and "withdrawn" in got["recorder"] and "drive withdrawn" in got["consent"]
    assert vm.main(["down"]) == 0
    assert vm.main(["consent", "give", "all"]) == 0 and host.up() == 0          # given before the start
    assert states(capsys)["recorder"].startswith("live")


ROWS = {  # each purpose's text with its number: a row that says more gets a new number, and with it a new question
    "drive": (1, "speed, lights and the apps' state, sent to the twin"),
    "cockpit": (2, "the cockpit's settings (units and set temperatures), whether the cockpit answers, and what became of a setting the cloud "
                   "asked for, sent to the twin"),
    "remote": (1, "wishes from the cloud to the car: a cockpit setting, a scenario. It needs `cockpit`"),
    "recorder": (1, "the drive's values kept in the run's directory on this computer until `down`. Nothing of it is sent")}


def test_the_text_of_each_purpose_has_its_number() -> None:
    text = (REPO / "sdv" / "vehicle" / "README.md").read_text(encoding="utf-8").partition("This table is what the user says yes to.")[0]
    rows = {p: (n, re.findall(r"^\| `%s` \| ([^|]*) \|$" % p, text, re.M)) for p, n in vm.owner.TEXT.items()}
    assert rows == {p: (n, [t]) for p, (n, t) in ROWS.items()}


@pytest.mark.parametrize("texts", [None, "{", "[]", '{"cockpit": 1}', '{"cockpit": true}'])
def test_a_yes_to_an_older_text_counts_as_not_asked_from_the_next_start(host: Host, capsys: pytest.CaptureFixture[str], texts: Optional[str]) -> None:
    given = vm.owner.consent
    entries = {"drive": (given.GIVEN, 5), "cockpit": (given.GIVEN, 5), "remote": (given.GIVEN, 5), "recorder": (given.WITHDRAWN, 6)}
    vm.owner.make_dir(vm.CONSENT)
    (vm.CONSENT / "consent.json").write_bytes(given.encode(entries))
    if texts is not None:
        (vm.CONSENT / "texts.json").write_text(texts)
    assert host.up() == 0
    out = capsys.readouterr().out
    assert "they count as not asked: cockpit. To give them: sdv/vehicle/vehicle.py consent give cockpit" in out
    got = given.read(vm.CONSENT)
    assert got.allowed == {"drive", "update"} and dict(got.states)["cockpit"] == given.NEVER and got.withdrawn == {"recorder"}
    assert given.read_entries(vm.CONSENT)[0] == {p: e for p, e in entries.items() if p != "cockpit"}
    assert vm.main(["consent", "give", "cockpit"]) == 0 and vm.main(["down"]) == 0 and host.up() == 0
    assert "not asked:" not in capsys.readouterr().out
    assert given.read(vm.CONSENT).allowed == {"drive", "cockpit", "remote", "update"}


def test_a_number_goes_with_its_yes(host: Host) -> None:
    """A yes that a checkout from before the numbers writes after a withdrawal is not taken for one to today's text."""
    given, d = vm.owner.consent, vm.CONSENT
    vm.owner.change(d, given.GIVEN, ["drive", "cockpit"], 1)
    assert json.loads((d / "texts.json").read_text()) == {"drive": 1, "cockpit": 2}
    vm.owner.change(d, given.WITHDRAWN, ["cockpit"], 2)
    assert json.loads((d / "texts.json").read_text()) == {"drive": 1}
    entries, _why = given.read_entries(d)
    (d / "consent.json").write_bytes(given.encode({**entries, "cockpit": (given.GIVEN, 3)}))
    assert vm.owner.renew(d) == ["cockpit"] and vm.owner.state_of(d, "cockpit") == given.NEVER
    assert vm.owner.state_of(d, "drive") == given.GIVEN


def test_a_consent_command_judges_the_older_yes_too_and_a_refused_record_is_left(host: Host, capsys: pytest.CaptureFixture[str]) -> None:
    given = vm.owner.consent
    vm.owner.make_dir(vm.CONSENT)
    old = given.encode({"cockpit": (given.GIVEN, 5)})
    (vm.CONSENT / "consent.json").write_bytes(old)
    with pytest.raises(vm.owner.OwnerError, match="remote needs cockpit"):          # change() alone, before anybody renewed
        vm.owner.change(vm.CONSENT, given.GIVEN, ["remote"])
    assert (vm.CONSENT / "consent.json").read_bytes() == old
    vm.owner.change(vm.CONSENT, given.GIVEN, ["drive"])
    assert set(given.read_entries(vm.CONSENT)[0]) == {"drive"}
    (vm.CONSENT / "consent.json").write_bytes(old)
    assert vm.main(["consent", "show"]) == 0
    assert re.search(r"^cockpit +never asked", capsys.readouterr().out, re.M)
    (vm.CONSENT / "consent.json").write_text("{")
    assert vm.owner.renew(vm.CONSENT) == [] and (vm.CONSENT / "consent.json").read_text() == "{"


def test_a_withdrawal_deletes_what_was_kept_when_nothing_of_the_stack_runs_any_more(host: Host) -> None:
    assert vm.main(["consent", "give", "all"]) == 0 and host.up() == 0
    kept = kept_by(host)
    host.rows.write_text(json.dumps([c for c in host.containers() if not c["run"]]))
    assert vm.main(["consent", "withdraw", "recorder"]) == 0
    assert "a value" not in "".join(p.read_text() for p in kept.iterdir())


def test_without_the_witness_the_age_of_the_values_is_not_known_and_no_other_part_is_blamed(
        host: Host, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    assert host.up() == 0
    host.rows.write_text(json.dumps([dict(c, state="exited") if "witness" in c["name"] else c for c in host.containers()]))
    monkeypatch.setattr(vm, "value_age", lambda _w: 1000.0)
    capsys.readouterr()
    assert vm.main(["status"]) == 1
    text = capsys.readouterr().out
    assert row(text, "stack") == "failed  not running: sdv-stack-witness" and text.count("failed ") == 1
    for part in vm.AGED:
        assert row(text, part).startswith("live") and "is not known, since the stack's witness does not run" in row(text, part)
    monkeypatch.setattr(vm, "broker_answers", lambda *_: False)
    vm.main(["status"])
    assert row(capsys.readouterr().out, "drive") == "failed  the databroker does not answer"


def test_status_during_an_up_blames_no_part_that_is_not_started_yet(
        host: Host, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    start, seen = vm.Vehicle.start, []

    def look(self: Any, part: str) -> None:
        if part == "feed":
            capsys.readouterr()
            vm.main(["status"])
            seen.append(capsys.readouterr().out)
        start(self, part)
    monkeypatch.setattr(vm.Vehicle, "start", look)
    assert host.up() == 0
    parts = vm.read_run()["parts"]
    for part in parts:
        assert (row(seen[0], part) == "off     " + vm.NOT_YET) == (parts.index(part) >= parts.index("feed")), seen[0]
    assert "is at work" in seen[0] and row(seen[0], "Pi 5").startswith("off")
    capsys.readouterr()
    assert vm.main(["status"]) == 0 and "is at work" not in capsys.readouterr().out


def test_a_witness_that_ended_keeps_nothing_and_status_says_so(host: Host, capsys: pytest.CaptureFixture[str]) -> None:
    assert vm.main(["consent", "give", "all"]) == 0 and host.up() == 0
    host.rows.write_text(json.dumps([dict(c, state="exited") if "witness" in c["name"] else c for c in host.containers()]))
    assert states(capsys)["recorder"].startswith("failed")


def recorder_runs(host: Host) -> None:
    """One that outlived its start: a stack that was cut off there, or an earlier version's."""
    run = next(c["run"] for c in host.containers() if "witness" in c["name"])
    host.rows.write_text(json.dumps(host.containers() + [{"id": "id-recorder", "name": "sdv-stack-recorder", "state": "running",
                                                          "tap": False, "run": run}]))


@pytest.mark.parametrize("record, deleted", [("withdrawn", True), ("gone", False), ("{", False)])
def test_status_stops_a_recorder_that_no_consent_covers(host: Host, capsys: pytest.CaptureFixture[str], record: str, deleted: bool) -> None:
    """Only a withdrawal says that what was kept shall go; without a readable word it is left, and nothing is added."""
    assert vm.main(["consent", "give", "all"]) == 0 and host.up() == 0
    recorder_runs(host)
    kept = kept_by(host)
    if record == "withdrawn":
        vm.owner.change(vm.CONSENT, "withdrawn", ["recorder"])          # by hand, or by a command that was cut off
    elif record == "gone":
        (vm.CONSENT / "consent.json").unlink()
    else:
        (vm.CONSENT / "consent.json").write_text(record)
    assert states(capsys)["recorder"].startswith("off")
    assert [c["state"] for c in host.containers() if "recorder" in c["name"]] == ["exited"]
    assert ("a value" not in "".join(p.read_text() for p in kept.iterdir())) is deleted


def test_a_recorder_that_does_not_stop_is_said_and_the_record_stands(host: Host, capsys: pytest.CaptureFixture[str],
                                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    assert vm.main(["consent", "give", "all"]) == 0 and host.up() == 0
    recorder_runs(host)
    monkeypatch.setenv("STUB_DOCKER_STUCK", "1")
    capsys.readouterr()
    assert vm.main(["consent", "withdraw", "recorder"]) == 1 and "the recorder did not stop" in capsys.readouterr().err
    assert states(capsys)["recorder"].startswith("failed") and "recorder" not in vm.owner.consent.read(vm.CONSENT).allowed


def test_a_withdrawal_with_a_silent_docker_deletes_the_files_and_names_the_command_that_finishes_it(
        host: Host, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    assert vm.main(["consent", "give", "all"]) == 0 and host.up() == 0
    recorder_runs(host)
    kept = kept_by(host)
    monkeypatch.setenv("STUB_DOCKER_DOWN", "1")
    capsys.readouterr()
    assert vm.main(["consent", "withdraw", "recorder"]) == 1
    err = capsys.readouterr().err
    assert "Docker does not answer" in err and "may leave files" in err and "`vehicle.py consent withdraw recorder` finishes it" in err
    assert "a value" not in "".join(p.read_text() for p in kept.iterdir()), "what can be deleted is, Docker or not"
    (kept / KEPT[0]).write_text("a value")                                        # the recorder that nobody could stop
    assert "files of the drive are left" in states(capsys)["recorder"]
    monkeypatch.delenv("STUB_DOCKER_DOWN")
    capsys.readouterr()
    assert vm.main(["consent", "withdraw", "recorder"]) == 0 and not (kept / KEPT[0]).exists()
    assert states(capsys)["recorder"].startswith("off")


def test_the_witness_own_marks_are_no_values(tmp_path: Path) -> None:
    log = tmp_path / "vss-witness.jsonl"
    assert not vm.owner.drive_left([tmp_path])
    log.write_text('{"event": "start"}\n{"event": "subscribed"}\n')
    assert not vm.owner.drive_left([tmp_path])
    log.write_text('{"event": "start"}\n{"event": "value", "value": 1}\n')
    assert vm.owner.drive_left([tmp_path])
    log.write_text('{"event": "sta')
    assert vm.owner.drive_left([tmp_path])


def test_the_next_start_deletes_what_a_withdrawal_left_and_says_so(host: Host, capsys: pytest.CaptureFixture[str]) -> None:
    assert vm.main(["consent", "give", "all"]) == 0 and host.up() == 0
    kept = kept_by(host)
    assert host.up() == 1 and (kept / KEPT[0]).exists(), "given: a start touches nothing of it"
    vm.owner.change(vm.CONSENT, "withdrawn", ["recorder"])                        # by a command that was cut off
    assert "files of the drive are left" in states(capsys)["recorder"]
    assert host.up() == 1                                                         # refused, a vehicle is up: the files go all the same
    assert "they are deleted now" in capsys.readouterr().out and not (kept / KEPT[0]).exists()
    assert states(capsys)["recorder"].startswith("off")


def test_single_purposes_and_the_refusals(host: Host, capsys: pytest.CaptureFixture[str]) -> None:
    assert vm.main(["consent", "give", "remote"]) == 1 and "remote needs cockpit" in capsys.readouterr().err
    assert vm.main(["consent", "give", "remote", "cockpit"]) == 0
    assert vm.owner.consent.read(vm.CONSENT).allowed == {"cockpit", "remote", "update"}
    assert vm.main(["consent", "withdraw", "cockpit"]) == 0
    assert vm.owner.consent.read(vm.CONSENT).allowed == {"update"}
    for wrong in (["give"], ["give", "update"], ["show", "drive"]):
        assert vm.main(["consent", *wrong]) == 1


def test_a_record_that_cannot_be_read_gives_nothing_back_by_itself(host: Host, capsys: pytest.CaptureFixture[str]) -> None:
    vm.CONSENT.mkdir(parents=True)
    (vm.CONSENT / "consent.json").write_text("{")
    vm.main(["status"])
    assert row(capsys.readouterr().out, "consent").startswith("failed")
    assert vm.main(["consent", "give", "drive"]) == 0
    assert vm.owner.consent.read(vm.CONSENT).allowed == {"drive", "update"}


@pytest.fixture
def owned(host: Host, monkeypatch: pytest.MonkeyPatch) -> Host:
    """A host with something of a person's in each place the hand-over names."""
    run = host.tmp / "run-cockpit"
    for d, name in ((run / "report", "report.json"), (run / "desired", "desired.json"), (host.tmp / "agent", "ledger.json"),
                    (host.tmp / "agent", "downlink.json"), (host.tmp / "spool", "x"), (vm.LAST_LOG, "stack.log"), (host.tmp / "car", "store")):
        d.mkdir(parents=True, exist_ok=True)
        (d / name).write_text("{}")
    (host.tmp / "spool" / "desired.json").write_text('{"image_id":"sha256:%s","scenario":"rain"}' % ("a" * 64))
    monkeypatch.setattr(vm, "COCKPIT_REPORT", run / "report")
    script(host.tmp / "bin" / "sdv-car-state", '#!/bin/sh\necho "$*" >> "$STUB_DIR/trip"\n')
    script(host.tmp / "adb", '#!/bin/sh\necho "$*" >> "$STUB_DIR/adb-calls"\n[ -e "$STUB_DIR/adb-bad" ] || echo Success\n')
    doc = host.config()
    doc["connector"].update(spool_dir=str(host.tmp / "spool"), status_dir=str(host.tmp / "device"))
    host.write(doc)
    return host


def hand_over(h: Host, *more: str) -> int:
    rc: int = vm.main(["hand-over", "--config", str(h.conf), *more])
    return rc


def test_the_hand_over_says_first_and_changes_nothing_without_yes(owned: Host, capsys: pytest.CaptureFixture[str]) -> None:
    before = {p: p.read_bytes() for p in owned.tmp.rglob("*") if p.is_file() and p.name != "lock"}
    assert hand_over(owned, "--cockpit") == 1
    text = capsys.readouterr().out
    assert "nothing is changed yet" in text and "would delete the consent record" in text and "done: " not in text and str(owned.tmp) not in text
    assert {p: p.read_bytes() for p in owned.tmp.rglob("*") if p.is_file() and p.name != "lock"} == before


def test_the_hand_over_clears_what_it_names_and_keeps_the_rest(owned: Host, capsys: pytest.CaptureFixture[str]) -> None:
    assert vm.main(["consent", "give", "drive"]) == 0 and (vm.CONSENT / "texts.json").exists()
    assert hand_over(owned, "--yes", "--cockpit") == 0
    text = capsys.readouterr().out
    assert {state for _, state, _ in vm.owner.rows(vm.CONSENT)[:-1]} == {"never asked"}
    assert not list((owned.tmp / "run-cockpit").rglob("*.json")) and not list((owned.tmp / "agent").iterdir()) and not vm.LAST_LOG.exists()
    assert json.loads((owned.tmp / "spool" / "desired.json").read_text()) == {"image_id": "sha256:" + "a" * 64, "scenario": None}
    assert (owned.tmp / "spool" / "x").exists() and (owned.tmp / "car" / "store").exists()
    assert (owned.tmp / "trip").read_text() == "reset-trip --state-dir %s\n" % (owned.tmp / "car")
    assert (owned.tmp / "adb-calls").read_text() == "-s %s shell pm clear --user current sdv.cockpit\n" % (
        owned.tmp / "serial").read_text().strip()
    assert "erase-car" in text and "handed over" in text
    assert hand_over(owned, "--yes") == 0          # again: nothing is left to do, and that is no fault
    assert not (vm.CONSENT / "texts.json").exists() and not (vm.CONSENT / "consent.json").exists()


def test_a_step_that_fails_is_said_and_the_others_are_done(owned: Host, capsys: pytest.CaptureFixture[str]) -> None:
    (owned.tmp / "adb-bad").write_text("")
    (owned.tmp / "spool" / "desired.json").write_text('{"image_id":null,"scenario":"rain"}')
    assert hand_over(owned, "--yes", "--cockpit") == 1
    text = capsys.readouterr().out
    assert "NOT done, Android did not say Success" in text and "1 of" in text and "handed over" not in text
    assert not (owned.tmp / "spool" / "desired.json").exists() and vm.owner.consent.read(vm.CONSENT).allowed == {"update"}


def test_the_hand_over_refuses_beside_a_vehicle_and_a_measurement(owned: Host, capsys: pytest.CaptureFixture[str]) -> None:
    assert owned.up() == 0
    assert hand_over(owned, "--yes") == 1 and "run `down` first" in capsys.readouterr().err
    assert vm.main(["down"]) == 0
    vm.MEASURING_HERE.write_text("")
    assert hand_over(owned, "--yes") == 1 and "nothing changed" in capsys.readouterr().err
    assert not (vm.CONSENT / "consent.json").exists()
    assert (owned.tmp / "agent" / "ledger.json").exists()


def test_the_agents_and_the_spools_file_names_are_theirs() -> None:
    agent = (REPO / "sdv/aaos/cockpit_agent.py").read_text(encoding="utf-8")
    rule = (REPO / "sdv/aaos/cockpit_rule.py").read_text(encoding="utf-8")
    assert 'LEDGER_FILE = "%s"' % vm.owner.AGENT_FILES[0] in agent and 'DOWNLINK_FILE = "%s"' % vm.owner.AGENT_FILES[1] in rule
    assert 'FILE = "%s"' % vm.owner.SPOOL_FILE in (REPO / "sdv/connector/spool.py").read_text(encoding="utf-8")
    assert 'PACKAGE = "%s"' % vm.owner.APP_PACKAGE in (REPO / "sdv/cpp/appstatus/appstatus_core.cpp").read_text(encoding="utf-8")


def scene_files(host: Host, recording: List[Dict[str, Any]]) -> None:
    script(host.tmp / "bin" / "sdv-scene-send", "#!/bin/sh\nexec sleep 60\n")
    for name in ("map.osm", "pack.qcm"):
        (host.tmp / name).write_text("x")
    (host.tmp / "scene.jsonl").write_text("".join(json.dumps(r) + "\n" for r in recording))
    host.write(dict(host.config(), scene={"map_file": str(host.tmp / "map.osm"), "pack": str(host.tmp / "pack.qcm"),
                                          "recording": str(host.tmp / "scene.jsonl"), "utc_offset_min": 0}))


SCENE = [{"t": 0, "type": "route", "uuid": "f" * 32, "lanes": [1]}, {"t": 900, "type": "pose", "x": 1.0}, {"t": 950, "type": "end"}]


def test_the_street_is_laid_beside_the_drive_play_by_play(host: Host) -> None:
    """The CAN log lasts 1 s and its plays are 1.1 s apart: so are the street's, and it ends with the last play's last frame."""
    scene_files(host, SCENE)
    got = [json.loads(ln) for ln in vm.looped_scene(host.config(), 3).splitlines()]
    assert [(r["t"], r["type"]) for r in got] == [(0, "route"), (900, "pose"), (1100, "route"), (2000, "pose"), (2200, "route"),
                                                  (3100, "pose"), (3200, "end")]
    assert [r["uuid"] for r in got if r["type"] == "route"] == ["f" * 32, "0" * 32, "0" * 31 + "1"]


def test_a_street_that_names_its_drive_is_taken_with_that_drive_alone(host: Host, capsys: pytest.CaptureFixture[str]) -> None:
    """The name is the CAN log's SHA-256. One of another drive is no longer than the log, and only the name tells."""
    host.write(host.config())
    log = vm.can_log(host.config())
    named = {"t": 0, "type": "drive", "id": hashlib.sha256(log.read_bytes()).hexdigest()}
    scene_files(host, SCENE)
    plain = vm.looped_scene(host.config(), 3)
    assert vm.scene_drive(host.config()) == ""                 # one from before the name: by its length, as it was
    scene_files(host, [named, *SCENE])
    assert vm.scene_drive(host.config()) == named["id"] and vm.looped_scene(host.config(), 3) == plain
    scene_files(host, [dict(named, id="0" * 64), *SCENE])
    assert host.up() == 1 and "scene.recording is of another drive" in capsys.readouterr().err
    assert host.nothing_left() and not (host.tmp / "stack-line.json").exists()


@pytest.mark.parametrize("named", [False, True])
def test_a_street_without_the_name_of_its_drive_is_said(host: Host, capsys: pytest.CaptureFixture[str], named: bool) -> None:
    host.write(host.config())
    name = {"t": 0, "type": "drive", "id": hashlib.sha256(vm.can_log(host.config()).read_bytes()).hexdigest()}
    scene_files(host, [name, *SCENE] if named else SCENE)
    assert host.up("--wait", "0") in (0, 3)
    assert ("scene.recording names no drive" in capsys.readouterr().out) == (not named)


@pytest.mark.parametrize("recording, words", [
    ([*SCENE[:2], {"t": 1101, "type": "end"}], "the two are not of one drive"), ([{"type": "pose"}], "not a recording"), ([], "not a recording")])
def test_a_street_of_another_drive_is_refused_before_anything_starts(host: Host, capsys: pytest.CaptureFixture[str],
                                                                     recording: List[Dict[str, Any]], words: str) -> None:
    scene_files(host, recording)
    assert host.up() == 1 and words in capsys.readouterr().err
    assert host.nothing_left() and not (host.tmp / "stack-line.json").exists()


def test_a_street_too_long_for_its_sender_is_refused_before_anything_starts(host: Host, capsys: pytest.CaptureFixture[str],
                                                                            monkeypatch: pytest.MonkeyPatch) -> None:
    """The sender reads all the plays, so one play that fits is not enough."""
    source = (REPO / "sdv" / "cpp" / "scene" / "sdv_scene_send.cpp").read_text(encoding="utf-8")
    assert re.findall(r"FILE_MAX_BYTES = std::size_t\{(\d+)\} << (\d+);", source) == [("256", "20")] and vm.STREET_MAX_BYTES == 256 << 20
    scene_files(host, SCENE)
    whole = len(vm.looped_scene(host.config(), vm.PLAYS))
    monkeypatch.setattr(vm, "STREET_MAX_BYTES", whole)
    v = orin(host, scene=host.config()["scene"])
    assert not any("too long" in w for w in vm.missing_files(v, ["scene", "drive"]))
    monkeypatch.setattr(vm, "STREET_MAX_BYTES", whole - 1)
    assert host.up() == 1 and "scene.recording is too long" in capsys.readouterr().err
    assert host.nothing_left() and not (host.tmp / "stack-line.json").exists()


def test_the_pause_between_two_starts_of_the_player_is_the_one_silence_the_street_waits_for(tmp_path: Path) -> None:
    """By the constants, and by the loop itself: from the end of one player to the start of the next."""
    assert vm.GAP_S < vm.QUIET_S < vm.PAUSE_S and vm.PAUSE_S - vm.QUIET_S >= 0.1, "a look comes 0.02 s late, and later on a busy board"
    times = tmp_path / "times"
    p = subprocess.Popen([sys.executable, "-B", "-c", "import sys; sys.path.insert(0, %r); import vehicle as vm; sys.exit(vm.again("
                          "['/bin/sh', '-c', 'date +%%s%%N >> %s']))" % (str(REPO / "sdv" / "vehicle"), times)])
    try:
        end = time.monotonic() + 60
        while not times.exists() or len(times.read_text().splitlines()) < 4:
            assert time.monotonic() < end and p.poll() is None
            time.sleep(0.05)
    finally:
        p.terminate()
        p.wait(30)
    ran = [int(ln) for ln in times.read_text().split()]
    assert min(b - a for a, b in zip(ran, ran[1:])) >= vm.PAUSE_S * 1e9


def test_the_scenes_start_line_goes_with_the_drive_or_by_itself(host: Host) -> None:
    scene_files(host, SCENE)
    v = orin(host, scene=host.config()["scene"])
    v.run["parts"] = ["stack", "scene", "drive"]
    argv, _ = v.line("scene")
    assert argv[argv.index("_beside") + 1] == str(vm.RUN / "scene.waits") and argv[argv.index("--recording") + 1] == str(vm.RUN / "scene.jsonl")
    v.run["parts"] = ["stack", "scene"]
    argv, _ = v.line("scene")
    assert "_again" in argv and argv[argv.index("--recording") + 1] == str(host.tmp / "scene.jsonl")


def test_a_player_that_already_runs_gives_the_street_no_mark(host: Host) -> None:
    """Frames that came before the wrapper: neither the mark nor a start, until they have been silent."""
    frames, mark, begun = vm.NET / "vcan0" / "statistics" / "rx_packets", host.tmp / "waits", host.tmp / "begun"
    code = ("import sys; from pathlib import Path; sys.path.insert(0, %r); import vehicle as vm; vm.NET, vm.QUIET_S = Path(%r), 2.0; "
            "Path(%r).touch(); sys.exit(vm.again(['/bin/false'], Path(%r)))" % (str(REPO / "sdv" / "vehicle"), str(vm.NET), str(begun), str(mark)))
    p = subprocess.Popen([sys.executable, "-B", "-c", code])
    try:
        end, n = time.monotonic() + 60, 0
        while not begun.exists() or n < 150:
            assert time.monotonic() < end and p.poll() is None and not mark.exists()
            n += begun.exists()
            (host.tmp / "count").write_text(str(time.monotonic_ns()))
            (host.tmp / "count").replace(frames)
            time.sleep(0.02)
        while not mark.exists():
            assert time.monotonic() < end and p.poll() is None
            time.sleep(0.02)
    finally:
        p.terminate()
        assert p.wait(30) == 0


def test_the_drives_state_is_a_needed_part_and_its_end_is_seen(host: Host, capsys: pytest.CaptureFixture[str]) -> None:
    """Without it nobody knows whether the automation has the car, so nothing takes the car for parked."""
    with pytest.raises(SystemExit):
        host.up("--without", "drive-state")
    capsys.readouterr()
    assert host.up() == 0
    assert vm.main(["status"]) == 0 and "drive-state live" in capsys.readouterr().out
    os.kill(int((vm.RUN / "log" / "drive-state.pid").read_text()), signal.SIGKILL)
    time.sleep(0.5)
    assert vm.main(["status"]) == 1
    row_ = next(ln for ln in capsys.readouterr().out.splitlines() if ln.startswith("drive-state"))
    assert row_[12:19].strip() == "failed" and "signal 9" in row_


@pytest.mark.parametrize("said, why", [
    ('{"event":"no-value"}', "whether the automation has the car is not known"),
    ('{"event":"publish-failed","code":"UNAVAILABLE"}', "the databroker does not take what it says")])
def test_a_drives_state_that_says_nothing_is_not_live(host: Host, said: str, why: str) -> None:
    assert host.up() == 0
    with open(vm.RUN / "log" / "drive-state.log", "a", encoding="ascii") as f:
        f.write(said + "\n")
    v = vm.Vehicle(json.loads((vm.STATE / "run.json").read_text()))
    assert v.read("drive-state").word == "failed" and why in v.read("drive-state").why


def test_the_drives_state_goes_with_the_drive_play_by_play(host: Host) -> None:
    played = {"recording": str(host.tmp / "state.jsonl")}
    got = [json.loads(ln) for ln in vm.looped_state(dict(host.config(), drive_state=played), 3).splitlines()]
    assert [r["t"] for r in got[:2]] == [0, 100] and [r["t"] for r in got if r["t"] in (0, 1100, 2200)] == [0, 1100, 2200]
    assert len(got) == 30 and [r["t"] for r in got] == sorted(r["t"] for r in got)
    v = orin(host, drive_state=played)
    v.run["parts"] = ["stack", "drive-state", "drive"]
    argv, _ = v.line("drive-state")
    assert argv[argv.index("_beside") + 1:][:2] == ["--untimed", str(vm.RUN / "drive-state.waits")]
    assert argv[argv.index("--recording") + 1] == str(vm.RUN / "drive-state.jsonl")
    v.run["parts"] = ["stack", "drive-state"]
    assert "_again" in v.line("drive-state")[0]
    v = orin(host, drive_state={"node": "/opt/node.sh"})
    argv, env = v.line("drive-state")
    assert argv[-2:] == ["/opt/node.sh", str(vm.SDV / "cpp/drivestate/drive-state-start.sh")] and env["DRIVE_BIN"].endswith("/sdv-drive-state")


@pytest.mark.parametrize("section", [{}, {"recording": "/a", "node": "/b"}])
def test_the_drives_state_has_one_source(host: Host, section: Dict[str, str]) -> None:
    with pytest.raises(vm.VehicleError, match="drive_state names one source"):
        vm.check_config(dict(host.config(), drive_state=section))


def test_the_drive_starts_only_when_the_street_waits_for_it(host: Host, monkeypatch: pytest.MonkeyPatch) -> None:
    assert vm.PARTS.index("scene") < vm.PARTS.index("drive")
    v = vm.Vehicle({"word": "a" * 12, "config": host.config(), "parts": ["stack", "scene", "drive"]})
    spawned: List[str] = []
    monkeypatch.setattr(vm.Vehicle, "spawn", lambda _self, part: spawned.append(part))
    monkeypatch.setattr(vm, "READY_S", 0.3)
    (vm.RUN / "log").mkdir(parents=True)
    with pytest.raises(vm.VehicleError, match="does not say that it waits"):
        v.start("drive")
    (vm.RUN / "log" / "scene.rc").write_text("1")
    with pytest.raises(vm.VehicleError, match="is gone"):
        v.start("drive")
    assert spawned == []
    (vm.RUN / "scene.waits").touch()
    v.start("drive")
    v.run["parts"] = ["stack", "drive"]
    (vm.RUN / "scene.waits").unlink()
    v.start("drive")
    assert spawned == ["drive", "drive"], "with no scene it waits for nobody"


def test_the_street_starts_with_each_start_of_the_player(host: Host) -> None:
    """No frame, no street. Frames: it starts. It ends while the last frames of the old player still come: the next one waits for
    the silence between two players and starts with the first frame after it."""
    frames = vm.NET / "vcan0" / "statistics" / "rx_packets"
    starts, mark = host.tmp / "starts", host.tmp / "waits"
    code = ("import sys; from pathlib import Path; sys.path.insert(0, %r); import vehicle as vm; vm.NET, vm.QUIET_S = Path(%r), 1.0; "
            "sys.exit(vm.again(['/bin/sh', '-c', 'cat %s >> %s; echo \" $0 $1\" >> %s'], Path(%r)))"
            % (str(REPO / "sdv" / "vehicle"), str(vm.NET), frames, starts, starts, str(mark)))
    p = subprocess.Popen([sys.executable, "-B", "-c", code])

    def play(first: int, last: int) -> None:
        for n in range(first, last + 1):
            tmp = host.tmp / "count"
            tmp.write_text(str(n))
            tmp.replace(frames)
            time.sleep(0.02)

    def started() -> List[int]:
        return [int(ln.split()[0]) for ln in starts.read_text().splitlines()] if starts.exists() else []

    def wait_for(n: int) -> None:
        end = time.monotonic() + 30
        while len(started()) < n:
            assert time.monotonic() < end and p.poll() is None
            time.sleep(0.02)
    try:
        end = time.monotonic() + 60
        while not mark.exists():
            assert time.monotonic() < end and p.poll() is None
            time.sleep(0.02)
        assert started() == []
        play(1, 60)                                         # at once: from the mark on no start is missed
        wait_for(1)
        assert len(started()) == 1, "it was over at once, and frames still came"
        time.sleep(3)
        assert len(started()) == 1 and mark.exists()
        began = time.monotonic_ns()
        play(1000, 1060)
        wait_for(2)
        assert len(started()) == 2 and started()[1] >= 1000
        words = starts.read_text().splitlines()[1].split()
        assert words[1] == "--began-ns" and began - 10**8 <= int(words[2]) <= time.monotonic_ns()
    finally:
        p.terminate()
        assert p.wait(30) == 0 and not mark.exists(), "it ends at once while it waits"
