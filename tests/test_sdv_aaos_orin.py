"""AAOS bridge: the Orin form, the sink on the Orin beside the Orin's own stack (sdv/aaos; the project's design
notes for the board).

What is tested, and how:

- The launcher, vhal_orin.py, on a fake docker and a fake `ip` (one injected runner), a fake /proc (its processes and
  its net/tcp and net/tcp6), a fake /sys/class/net, an injected platform, user and clock, and fake child processes:
  the adb server's docker run line to the word (by the pin's ID, `--pull never`, the host's network namespace, the
  server on a socket of its own and no TCP port, a read-only root, adb's home on a tmpfs, the stack's flags, the launch's label); the tap's
  line equal to vhal_launch.tap_argv with the recorder's arm64 ID; the sink's line in the board form through the
  wrapper; each refusal before anything starts (no `docker run`, `stop`, `rm` or `exec`, no child process); the
  board form's unset value refused before any check; the route check on `ip -j route get` outputs; the order (the
  server, the sink, its ready byte, the tap), a sink that refuses starting no tap, a server that does not come up or
  listens on port 5037 starting no sink, a line listed by the server's name whose first word is no container ID
  never taken for the server; the end (the tap removed by its label, a server this launch started
  stopped by its label, one it found running left running); signals passed on; SDV_CONTAINER_CPUSET on both
  containers with the stack's validation.
- The wrapper, orin-adb, under `sh` with a stub `docker` on PATH (skipped on Windows): its arguments passed verbatim,
  docker's exit status returned, no shell in between; ANDROID_SERIAL passed into the container by name when it is set.
- The serial file: `--serial-file` of the launcher and the sink, each fault refused with no address in the text,
  the sink's line holding the path, and a sink run through orin-adb on a stub docker that answers as adb does: the
  address on no argv but `adb connect`'s, with the persistent shell and with --per-tick-shell.
- adb_image.py: the recipe held to the rendering of the pin file and images.json's base; the committed pin file with
  its image ID and config digest set to the build's, and every command that needs one unset refusing, naming the field,
  before docker is looked for; a malformed pin refused naming the field; save and verify --loaded on a stub docker
  whose save writes a small OCI layout made here.
- The README: the section, the table rows and the limits bullet where the design puts them.

Nothing here is a result: every value is the specification's, a design value of sdv/aaos or a hand case. The Pi 5's
address is a documentation address (RFC 5737). Nothing here runs Docker, adb or `ip`, builds or pulls an image, or
opens a socket.

What this does NOT show: that Docker accepts the server's line or the tmpfs options; that adb on the image's version
takes the server argv; that the pinned image is the one loaded on the Orin; anything on the Orin or the Pi 5; that the
route check sees every way a packet may leave (it reads the kernel's one answer for the address, once, at the start);
any timing.
"""
import hashlib
import ipaddress
import io
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
AAOS = REPO / "sdv" / "aaos"
STACK = REPO / "sdv" / "stack"
TOOLING = REPO / ".github" / "workflows" / "tooling.yml"
NEW_FILES = ("vhal_orin.py", "adb_image.py", "adb_image.json", "adb.Dockerfile", "orin-adb", "port_closed.py")

_saved = sys.dont_write_bytecode
sys.dont_write_bytecode = True
if str(AAOS) not in sys.path:
    sys.path.insert(0, str(AAOS))
import vhal_form as vf  # noqa: E402
import vhal_launch as vl  # noqa: E402
import adb_image as ai  # noqa: E402
import port_closed as pc  # noqa: E402
import vhal_orin as vo  # noqa: E402
import vhal_sink as vs  # noqa: E402

sys.dont_write_bytecode = _saved

SERIAL = "192.0.2.2:5555"                                     # the Pi 5: a documentation address (RFC 5737)
ADDR = "192.0.2.2"
NONCE = "0123456789abcdef"                                     # a made-up launch nonce
SERVER_CID = "5e" * 32                                         # a made-up container ID for the started server
FOUND_CID = "f0" * 32                                          # ... and for one found running
OTHER_CID = "0d" * 32                                          # ... and for another launch's server
TAP_CID = "7a" * 32
DOCKER = "/usr/bin/docker"
IP = "/usr/sbin/ip"
IMAGES = json.loads((STACK / "images.json").read_text(encoding="utf-8"))
REC_ARM64 = IMAGES["local"]["kuksa-csv-provider-recorder"]["arm64"]["id"]
REC_TAG = IMAGES["local"]["kuksa-csv-provider-recorder"]["tag"]
REC_AMD64 = "sha256:" + "9a" * 32                              # a made-up ID for the amd64 image under the tag
ADB_ID = "sha256:" + "ad" * 32                                 # a made-up pinned ID for the adb image
ADB_CFG = "sha256:" + "cf" * 32
UNIX = os.name == "posix"

TCP_HEAD = "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"
TCP_TAIL = " 00000000:00000000 00:00000000 00000000  1000        0 4242 1 0000000000000000 100 0 0 10 0\n"


def tcp_line(local, state="0A", rem="00000000:0000"):
    return "   0: %s %s %s%s" % (local, rem, state, TCP_TAIL)


LO4 = tcp_line("0100007F:13AD")                                 # 127.0.0.1:5037, LISTEN
ANY4 = tcp_line("00000000:13AD")                                # 0.0.0.0:5037
LAN4 = tcp_line("010200C0:13AD")                                # 192.0.2.1:5037 (c0 00 02 01, little-endian)
LO6 = tcp_line("00000000000000000000000001000000:13AD", rem="00000000000000000000000000000000:0000")   # [::1]:5037
MAPPED_LO6 = tcp_line("0000000000000000FFFF00000100007F:13AD", rem="00000000000000000000000000000000:0000")
ANY6 = tcp_line("00000000000000000000000000000000:13AD", rem="00000000000000000000000000000000:0000")
OTHER_PORT = tcp_line("0100007F:13AE")                          # 127.0.0.1:5038
ESTABLISHED = tcp_line("00000000:13AD", state="01")             # not a listener

WIRED = [{"dst": ADDR, "dev": "eth0", "prefsrc": "192.0.2.1", "flags": [], "uid": 1000, "cache": []}]
WIRED_ANSWER = (0, json.dumps(WIRED))


# --- the fakes -------------------------------------------------------------------------------------------------------

def fake_proc(tmp_path, procs=None, tcp=(), tcp6=()):
    root = tmp_path / "proc"
    (root / "net").mkdir(parents=True, exist_ok=True)
    (root / "self").mkdir(exist_ok=True)
    for pid, argv in (procs or {}).items():
        d = root / str(pid)
        d.mkdir(exist_ok=True)
        (d / "cmdline").write_bytes(b"\0".join(a.encode() for a in argv) + b"\0")
    set_listeners(root, tcp, tcp6)
    return root


def set_listeners(root, tcp=(), tcp6=()):
    (root / "net" / "tcp").write_text(TCP_HEAD + "".join(tcp), encoding="utf-8")
    (root / "net" / "tcp6").write_text(TCP_HEAD + "".join(tcp6), encoding="utf-8")


def fake_net(tmp_path, devs=None):
    """devs: name -> wireless? (default: eth0 wired, wlan0 wireless); "phy" makes a phy80211 node instead of wireless."""
    root = tmp_path / "sysnet"
    for name, wireless in (devs if devs is not None else {"eth0": False, "wlan0": True}).items():
        (root / name).mkdir(parents=True, exist_ok=True)
        if wireless == "phy":
            (root / name / "phy80211").mkdir(exist_ok=True)
        elif wireless:
            (root / name / "wireless").mkdir(exist_ok=True)
    return root


class Docker:
    """docker and ip in one runner, answering from a table; every call noted. `server` is a container named sdv-aaos-adb
    already there (cid, state, image), or None; a `docker run -d` of the server makes one, labelled from its line, and
    `listen` names what then listens on 5037 (a list of /proc/net/tcp lines), written into the fake /proc, and `socket`
    whether the server's socket is there once it runs."""

    def __init__(self, proc_root, route=WIRED_ANSWER, images=None, tap=(0, ""), net=(1, "Error: No such container\n"),
                 server=None, listen=(), run_rc=0, polls_before_up=0, logs="", socket=True):
        self.proc_root = proc_root
        self.route = route
        self.images = images if images is not None else {REC_ARM64: "linux/arm64", ADB_ID: "linux/arm64", REC_TAG: (REC_AMD64, "linux/amd64")}
        self.tap, self.net = tap, net
        self.server = dict(zip(("cid", "state", "image"), server)) if server else None
        self.server_label = None
        self.listen = list(listen)
        self.socket = socket and polls_before_up == 0
        self.run_rc = run_rc
        self.polls_before_up = polls_before_up
        self.logs = logs
        self.calls = []
        self.other_by_name = False

    def __call__(self, argv, timeout):
        self.calls.append(list(argv))
        if argv[0] == IP:
            assert argv[1:] == ["-j", "route", "get", ADDR], argv
            return self.route
        assert argv[0] == DOCKER, argv
        sub = argv[1:3]
        if sub == ["image", "inspect"]:
            ref = argv[-1]
            got = self.images.get(ref)
            if got is None:
                return 1, "Error: No such image: %s\n" % ref
            iid, plat = (ref, got) if isinstance(got, str) else got
            return 0, "%s %s\n" % (iid, plat)
        if sub == ["container", "inspect"]:
            if argv[-1] == "sdv-stack-databroker":
                return self.net
            if self.server and argv[-1] == self.server["cid"]:
                return 0, self.server["image"] + "\n"
            return 1, "Error: No such container\n"
        if argv[1] == "ps":
            return self.ps(argv)
        if argv[1] == "run" and "-d" in argv:
            if self.run_rc != 0:
                return self.run_rc, "docker: Error response from daemon: conflict\n"
            label = next(a for a in argv if a.startswith(vo.ADB_LABEL + "="))
            self.server = {"cid": SERVER_CID, "state": "running", "image": ADB_ID}
            self.server_label = label.split("=", 1)[1]
            if self.polls_before_up == 0:
                set_listeners(self.proc_root, [ln for ln in self.listen if len(ln.split()[1]) < 20],
                              [ln for ln in self.listen if len(ln.split()[1]) > 20])
            return 0, SERVER_CID + "\n"
        if argv[1] == "logs":
            return 0, self.logs
        if argv[1] == "exec":
            assert self.server and argv[2:] == [self.server["cid"], "test", "-S", "/home/adb/server.sock"], argv
            return (0 if self.socket else 1), ""
        if argv[1] in ("stop", "rm"):
            if self.server and argv[-1] == self.server["cid"]:
                self.server["state"] = "exited" if argv[1] == "stop" else "gone"
            return 0, ""
        raise AssertionError(argv)

    def ps(self, argv):
        filters = [argv[i + 1] for i, a in enumerate(argv) if a == "--filter"]
        if "name=" + vl.TAP_NAME in filters:
            return self.tap
        if "name=" + vo.ADB_NAME in filters:
            lines = []
            if self.other_by_name and self.server is not None and self.server["cid"] == SERVER_CID:
                lines.append("%s %s running" % (OTHER_CID, vo.ADB_NAME))         # listed first: a lookup by name finds it
            if self.server and self.server["state"] != "gone":
                lines.append("%s %s %s" % (self.server["cid"], vo.ADB_NAME, self.server["state"]))
            return 0, "".join(ln + "\n" for ln in lines)
        label = [f for f in filters if f.startswith("label=")]
        if label == ["label=%s=%s" % (vo.ADB_LABEL, NONCE)]:
            s = self.server
            ok = s and s["state"] != "gone" and self.server_label == NONCE
            if ok and "status=running" in filters and s["state"] != "running":
                ok = False
            return 0, (s["cid"] + "\n") if ok else ""
        if label == ["label=%s=%s" % (vl.TAP_LABEL, NONCE)]:
            return 0, ""
        raise AssertionError(argv)

    def starts(self):
        """The calls that start, stop or remove something, or run in a container, but for the look at the socket."""
        return [c for c in self.calls if c[0] == DOCKER and c[1] in ("run", "stop", "rm", "exec", "start", "kill")
                and c[3:5] != ["test", "-S"]]


class Proc:
    """A fake child process. A sink handed --ready-fd writes the ready byte on it when `ready`; on_wait runs in its
    wait(). The tap is the one whose argv runs docker."""

    def __init__(self, argv, kw, log, rc=0, ready=True, on_wait=None):
        self.argv, self.kw, self.rc, self.log = argv, kw, rc, log
        self.on_wait = on_wait
        self.done = False
        self.signals = []
        self.name = "sink" if any(str(a).endswith("vhal_sink.py") for a in argv) else "tap"
        log.append(("popen", self.name))
        if self.name == "sink" and kw.get("pass_fds"):
            if ready:
                os.write(kw["pass_fds"][0], b"1")

    def poll(self):
        return self.rc if self.done else None

    def wait(self, timeout=None):
        self.log.append(("wait", self.name))
        if self.on_wait is not None:
            self.on_wait(self)
        self.done = True
        return self.rc

    def terminate(self):
        self.log.append(("terminate", self.name))
        self.done = True

    def kill(self):
        self.done = True

    def send_signal(self, sig):
        self.log.append(("signal", self.name))
        self.signals.append(sig)


def popen_of(procs, log, **per_name):
    def popen(argv, **kw):
        name = "sink" if any(str(a).endswith("vhal_sink.py") for a in argv) else "tap"
        p = Proc(argv, kw, log, **per_name.get(name, {}))
        procs.append(p)
        return p
    return popen


def pin_file(tmp_path, image_id=ADB_ID, config_digest=ADB_CFG, **changes):
    doc = json.loads(ai.PINS.read_text(encoding="utf-8"))
    doc["image"]["id"], doc["image"]["config_digest"] = image_id, config_digest
    for dotted, value in changes.items():
        head, key = dotted.split("__")
        doc[head][key] = value
    p = tmp_path / "adb_image.json"
    p.write_text(json.dumps(doc, indent=1), encoding="utf-8")
    return p


def wrapper(tmp_path):
    w = tmp_path / "orin-adb"
    w.write_text("#!/bin/sh\n", encoding="utf-8")
    w.chmod(0o755)
    return w


class Clock:
    def __init__(self):
        self.t = 0.0
        self.sleeps = []

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.sleeps.append(s)
        self.t += s


def launch(tmp_path, argv=None, docker=None, procs=None, tcp=(), tcp6=(), devs=None, system="Linux", machine="aarch64", uid=1000,
           which=None, popen=None, install_signals=False, pins=None, wrap=None, clock=None, on_sleep=None, err=None, port=False):
    here = Path(tempfile.mkdtemp(dir=str(tmp_path)))           # each launch on its own /proc and /sys/class/net
    root = fake_proc(here, procs, tcp, tcp6)
    docker = docker if docker is not None else Docker(root)
    docker.proc_root = root
    net = fake_net(here, devs)
    err = err if err is not None else io.StringIO()
    tools = {"docker": DOCKER, "ip": IP}
    tools.update(which or {})
    clock = clock or Clock()

    def sleep(s):
        clock.sleep(s)
        if on_sleep is not None:
            on_sleep(docker, root, clock)
    started = []
    rc = vo.main(argv if argv is not None else ["--beside", "demo", "--serial", SERIAL], run=docker,
                 popen=popen if popen is not None else (lambda *a, **k: started.append(a) or pytest.fail("a child started")),
                 proc_root=root, sys_net=net, system=lambda: system, machine=lambda: machine, ids=lambda: (uid, uid),
                 which=lambda n: tools.get(n), err=err, install_signals=install_signals, nonce=lambda: NONCE,
                 sleep=sleep, clock=clock, pins=pins if pins is not None else pin_file(tmp_path),
                 wrapper=wrap if wrap is not None else wrapper(tmp_path), probe=lambda s: port)
    return rc, docker, err.getvalue()


def run_ok(tmp_path, **kw):
    log, procs = [], []
    rc, docker, err = launch(tmp_path, popen=popen_of(procs, log, **kw.pop("per_name", {})), **kw)
    return rc, docker, err, log, procs


# --- the lines -------------------------------------------------------------------------------------------------------

def test_the_adb_server_line_to_the_word():
    argv = vo.server_argv(DOCKER, ADB_ID, NONCE, 10001, 10001, "/home/adb")
    tmpfs = "/home/adb:rw,nosuid,nodev,noexec,size=16m,mode=0700,uid=10001,gid=10001"
    assert argv == ([DOCKER, "run", "-d", "--pull", "never", "--name", "sdv-aaos-adb", "--label", "sdv.aaos.adb=" + NONCE,
                     "--network", "host"] + vl.COMMON
                    + ["--read-only", "--user", "10001:10001", "--tmpfs", tmpfs, "--entrypoint", "adb", ADB_ID,
                       "-L", "tcp:localhost:5037", "nodaemon", "server"])
    assert vo.SERVER_ARGS == ["-L", "tcp:localhost:5037", "nodaemon", "server"]
    line = vo.private_argv(argv, "/home/adb")                    # the line that runs
    assert line == (argv[:argv.index("--entrypoint")]
                    + ["-e", "ADB_SERVER_SOCKET=localfilesystem:/home/adb/server.sock", "-e", "ADB_MDNS=0",
                       "--entrypoint", "adb", ADB_ID, "nodaemon", "server"])
    assert "tcp" not in " ".join(line) and "5037" not in " ".join(line)
    with pytest.raises(ValueError):
        vo.private_argv(line, "/home/adb")
    for bad in ("--rm", "-a", "-H", "-P", "--privileged", "-p", "--publish", "--cap-add", "/var/run/docker.sock", "-v", "--mount"):
        assert bad not in argv, bad
    for word in ("0123", "", NONCE.upper(), "x; rm"):
        with pytest.raises(ValueError):
            vo.server_argv(DOCKER, ADB_ID, word, 10001, 10001, "/home/adb")
    for ref in ("sdv-local/aaos-adb:0.1.0-arm64", "sha256:" + "ad" * 31, None, "UNVERIFIED"):
        with pytest.raises(ValueError):
            vo.server_argv(DOCKER, ref, NONCE, 10001, 10001, "/home/adb")
    with pytest.raises(ValueError):
        vo.server_argv(DOCKER, ADB_ID, NONCE, 0, 0, "/home/adb")


def test_the_docstring_states_the_socket_form_and_where_it_has_run(tmp_path):
    doc = " ".join((vo.__doc__ or "").split())
    assert "ADB_SERVER_SOCKET=localfilesystem:HOME/server.sock" in doc and "tcp:localhost:5037" not in doc
    assert "the pinned image's adb has taken it on the PC (under emulation)" in doc
    rc, docker, err, log, procs = run_ok(tmp_path)
    started = docker.starts()[0]
    assert started[1:3] == ["run", "-d"] and "ADB_MDNS=0" in started and not [a for a in started if "tcp:" in a]


def test_the_tap_line_is_vhal_launchs_with_the_recorders_arm64_id(tmp_path):
    rc, docker, err, log, procs = run_ok(tmp_path)
    assert rc == 0, err
    tap = next(p for p in procs if p.name == "tap")
    assert tap.argv == vl.tap_argv(DOCKER, REC_ARM64, 1000, 1000, 55555, str(AAOS / "vhal_tap.py"), NONCE)
    assert REC_AMD64 not in tap.argv and REC_TAG not in tap.argv
    assert vo.recorder_arm64_id() == REC_ARM64


def test_the_sink_line_is_the_board_form_through_the_wrapper(tmp_path):
    w = wrapper(tmp_path)
    rc, docker, err, log, procs = run_ok(tmp_path, wrap=w,
                                         argv=["--beside", "lab", "--serial", SERIAL, "--meta", "/m.json", "--per-tick-shell"])
    assert rc == 0, err
    sink = next(p for p in procs if p.name == "sink")
    want = vl.sink_argv(sys.executable, str(AAOS / "vhal_sink.py"), SERIAL, str(w), "/m.json", True, "board")
    assert sink.argv[:-2] == want and sink.argv[-2] == "--ready-fd"
    assert ["--form", "board"] == sink.argv[sink.argv.index("--form"):sink.argv.index("--form") + 2]
    assert vo.WRAPPER == AAOS / "orin-adb"


def test_a_fleet_instance_reads_its_own_port_and_databroker(tmp_path):
    rc, docker, err, log, procs = run_ok(tmp_path, argv=["--beside", "demo", "--serial", SERIAL, "--instance", "2"])
    assert rc == 0, err
    tap = next(p for p in procs if p.name == "tap")
    assert tap.argv[-1] == "127.0.0.1:55562"
    assert [DOCKER, "container", "inspect", "-f", "{{.HostConfig.NetworkMode}}", "sdv-stack-databroker-f2"] in docker.calls


# --- the usage and the form ------------------------------------------------------------------------------------------

@pytest.mark.parametrize("argv", [
    ["--beside", "demo"],
    ["--beside", "demo", "--serial", "emulator-5554"],
    ["--beside", "demo", "--serial", "localhost:5555"],
    ["--beside", "demo", "--serial", "192.0.2.2"],
    ["--beside", "demo", "--serial", "pi5.example:5555"],
    ["--serial", SERIAL],
    ["--beside", "demo", "--serial", SERIAL, "--instance", "-1"],
    ["--beside", "demo", "--serial", SERIAL, "--form", "emulator"],
    ["--beside", "demo", "--serial", SERIAL, "--adb", "/usr/bin/adb"],
])
def test_a_serial_the_board_form_does_not_take_or_a_missing_option_is_a_usage_error(tmp_path, argv):
    with pytest.raises(SystemExit) as e:
        launch(tmp_path, argv=argv)
    assert e.value.code == 2


def test_the_board_forms_unset_value_refuses_before_any_check(tmp_path, monkeypatch):
    monkeypatch.setitem(vf.BOARD, "service", None)
    rc, docker, err = launch(tmp_path)
    assert rc == 1 and "unset" in err and "service" in err, err
    assert docker.calls == []


# --- the refusals ----------------------------------------------------------------------------------------------------

REFUSALS = [
    ("not-linux", {"system": "Windows"}, "Linux on aarch64"),
    ("not-aarch64", {"machine": "x86_64"}, "Linux on aarch64"),
    ("beside", {"argv": ["--beside", "record", "--serial", SERIAL]}, "never runs beside"),
    ("root", {"uid": 0}, "never root"),
    ("no-docker", {"which": {"docker": None}}, "docker not found"),
    ("no-ip", {"which": {"ip": None}}, "ip not found"),
    ("step3", {"procs": {40: ["python3", "sdv/stack/step3.py"]}}, "step-3 run"),
    ("exit-test", {"procs": {41: ["python3", "sdv/stack/stack.py", "exit-test"]}}, "exit test"),
    ("record", {"procs": {42: ["python3", "sdv/drill/drill.py", "run", "--record", "/r"]}}, "record run"),
    ("qemu", {"procs": {43: ["/usr/bin/qemu-system-aarch64", "-M", "virt"]}}, "QEMU guest"),
    ("tap-there", {"docker": lambda r: Docker(r, tap=(0, "sdv-aaos-tap\n"))}, "sdv-aaos-tap"),
    ("dumpfile", {"docker": lambda r: Docker(r, net=(0, "container:abc\n"))}, "dumpfile"),
    ("no-recorder", {"docker": lambda r: Docker(r, images={ADB_ID: "linux/arm64"})}, "recorder"),
    ("recorder-amd64", {"docker": lambda r: Docker(r, images={REC_ARM64: "linux/amd64", ADB_ID: "linux/arm64"})}, "recorder"),
    ("no-adb-image", {"docker": lambda r: Docker(r, images={REC_ARM64: "linux/arm64"})}, "adb image"),
    ("adb-image-amd64", {"docker": lambda r: Docker(r, images={REC_ARM64: "linux/arm64", ADB_ID: "linux/amd64"})}, "adb image"),
    ("server-exited", {"docker": lambda r: Docker(r, server=(FOUND_CID, "exited", ADB_ID))}, "not running"),
    ("server-other-image", {"docker": lambda r: Docker(r, server=(FOUND_CID, "running", "sha256:" + "11" * 32))}, "not the pinned"),
    ("port-taken", {"tcp": (LO4,)}, "listens on port 5037 (loopback)"),
    ("server-of-the-earlier-form", {"docker": lambda r: Docker(r, server=(FOUND_CID, "running", ADB_ID)), "tcp": (LO4,)}, "5037"),
    ("server-without-its-socket", {"docker": lambda r: Docker(r, server=(FOUND_CID, "running", ADB_ID), socket=False)}, "no socket"),
    ("route-wireless", {"docker": lambda r: Docker(r, route=(0, json.dumps([dict(WIRED[0], dev="wlan0")])))}, "wireless"),
    ("route-gateway", {"docker": lambda r: Docker(r, route=(0, json.dumps([dict(WIRED[0], gateway="192.0.2.254")])))}, "gateway"),
    ("route-none", {"docker": lambda r: Docker(r, route=(2, "RTNETLINK answers: Network is unreachable\n"))}, "no route"),
    ("route-unparsable", {"docker": lambda r: Docker(r, route=(0, "192.0.2.2 dev eth0 src 192.0.2.1\n"))}, "not understood"),
]


@pytest.mark.parametrize("kw, why", [r[1:] for r in REFUSALS], ids=[r[0] for r in REFUSALS])
def test_each_refusal_comes_before_anything_starts(tmp_path, kw, why):
    kw = dict(kw)
    if "docker" in kw:
        kw["docker"] = kw["docker"](None)
    rc, docker, err = launch(tmp_path, **kw)
    assert rc == 1 and "vhal_orin: refused:" in err and why in err, (rc, err)
    assert docker.starts() == []


def test_a_wrapper_that_is_not_executable_refuses(tmp_path):
    rc, docker, err = launch(tmp_path, wrap=tmp_path / "no-such-orin-adb")
    assert rc == 1 and "orin-adb" in err and "not executable" in err, err
    assert docker.calls == []
    if UNIX:
        w = tmp_path / "orin-adb-0644"
        w.write_text("#!/bin/sh\n", encoding="utf-8")
        w.chmod(0o644)
        if not os.access(str(w), os.X_OK):          # a file system that keeps the mode
            rc, docker, err = launch(tmp_path, wrap=w)
            assert rc == 1 and "not executable" in err, err
            assert docker.calls == []


@pytest.mark.parametrize("argv", [
    ["python3", "sdv/stack/step3.py"],
    ["python3", "/x/sdv/stack/stack.py", "exit-test"],
    ["python3", "tool.py", "--record=/r"],
    ["qemu-system-aarch64", "-m", "1G"],
])
def test_a_process_of_a_run_the_rule_names_refuses(tmp_path, argv):
    rc, docker, err = launch(tmp_path, procs={11: ["bash"], 12: argv})
    assert rc == 1 and "pid 12" in err, err
    assert docker.starts() == [] and not any(c[0] == IP for c in docker.calls)


def test_an_unset_adb_pin_refuses_naming_the_field(tmp_path):
    for field, kw in (("image.id", {"image_id": None}), ("image.config_digest", {"config_digest": "UNVERIFIED"})):
        rc, docker, err = launch(tmp_path, pins=pin_file(tmp_path, **kw))
        assert rc == 1 and field in err and "unset" in err, err
        assert docker.starts() == []
    rc, docker, err = launch(tmp_path, pins=ai.PINS)                    # the file as committed passes the pin step
    assert rc == 1 and "the adb image is not here by its pinned ID" in err and "unset" not in err and "image.id" not in err, err
    assert docker.starts() == []


def test_a_malformed_adb_pin_refuses_naming_the_field(tmp_path):
    rc, docker, err = launch(tmp_path, pins=pin_file(tmp_path, image_id="sdv-local/aaos-adb:0.1.0-arm64"))
    assert rc == 1 and "image.id" in err and "sha256:" in err, err
    assert docker.starts() == []


# --- the route -------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("answer, devs, ok, why", [
    ((0, json.dumps(WIRED)), None, True, ""),
    ((0, json.dumps([{"dst": ADDR, "dev": "end0", "prefsrc": "192.0.2.1"}])), {"end0": False}, True, ""),
    ((0, json.dumps([dict(WIRED[0], dev="wlan0")])), None, False, "wireless"),
    ((0, json.dumps([dict(WIRED[0], dev="wlP1p1s0")])), {"wlP1p1s0": True, "eth0": False}, False, "wireless"),
    ((0, json.dumps([dict(WIRED[0], dev="enx0")])), {"enx0": True}, False, "wireless"),
    ((0, json.dumps([dict(WIRED[0], dev="eth1")])), None, False, "no such interface"),
    ((0, json.dumps([dict(WIRED[0], dev="../wlan0")])), None, False, "not understood"),
    ((0, json.dumps([dict(WIRED[0], gateway="192.0.2.254")])), None, False, "gateway"),
    ((0, json.dumps([dict(WIRED[0], via={"family": "inet6", "host": "fe80::1"})])), None, False, "gateway"),
    ((0, json.dumps([{"type": "local", "dst": ADDR, "dev": "lo"}])), {"lo": False}, False, "not a unicast route"),
    ((0, json.dumps([{"type": "unreachable", "dst": ADDR}])), None, False, "not a unicast route"),
    ((0, json.dumps([{"type": "blackhole", "dst": ADDR}])), None, False, "not a unicast route"),
    ((0, json.dumps([{"type": "prohibit", "dst": ADDR}])), None, False, "not a unicast route"),
    ((0, json.dumps([dict(WIRED[0], dev="eth0", type="unicast")])), None, True, ""),
    ((0, json.dumps([dict(WIRED[0], dev="a" * 16)])), None, False, "not understood"),
    ((0, json.dumps([dict(WIRED[0], dev="")])), None, False, "not understood"),
    ((0, json.dumps([dict(WIRED[0], dev="wl0")])), {"wl0": "phy"}, False, "wireless"),
    ((2, "RTNETLINK answers: Network is unreachable\n"), None, False, "no route"),
    ((0, ""), None, False, "not understood"),
    ((0, "[]"), None, False, "not understood"),
    ((0, json.dumps(WIRED + WIRED)), None, False, "not understood"),
    ((0, json.dumps([{"dst": ADDR}])), None, False, "not understood"),
    ((0, json.dumps({"dev": "eth0"})), None, False, "not understood"),
    ((0, "{not json"), None, False, "not understood"),
])
def test_the_route_check_on_ip_outputs(tmp_path, answer, devs, ok, why):
    net = fake_net(tmp_path, devs)
    run = Docker(None, route=answer)
    if ok:
        assert vo.route_device(run, IP, ADDR, net) == json.loads(answer[1])[0]["dev"]
    else:
        with pytest.raises(vl.LaunchRefused, match=why):
            vo.route_device(run, IP, ADDR, net)
    assert run.calls == [[IP, "-j", "route", "get", ADDR]]


def test_a_route_through_a_wireless_interface_refuses_the_launch(tmp_path):
    for dev, devs in (("wlan0", None), ("eth0", {"eth0": True})):
        rc, docker, err = launch(tmp_path, devs=devs,
                                 docker=Docker(None, route=(0, json.dumps([dict(WIRED[0], dev=dev)]))))
        assert rc == 1 and "wireless" in err and "Wi-Fi" in err, err
        assert docker.starts() == []
        assert ADDR not in err


def test_the_route_check_reads_the_dev_field(tmp_path):
    net = fake_net(tmp_path, {"eth0": False, "wlan0": True})
    tricky = [{"dst": ADDR, "dev": "wlan0", "prefsrc": "eth0", "oif": "eth0"}]
    with pytest.raises(vl.LaunchRefused, match="wireless"):
        vo.route_device(Docker(None, route=(0, json.dumps(tricky))), IP, ADDR, net)
    fine = [{"dst": ADDR, "dev": "eth0", "prefsrc": "wlan0"}]
    assert vo.route_device(Docker(None, route=(0, json.dumps(fine))), IP, ADDR, net) == "eth0"


def test_a_route_through_a_gateway_refuses_the_launch(tmp_path):
    rc, docker, err = launch(tmp_path, docker=Docker(None, route=(0, json.dumps([dict(WIRED[0], gateway="192.0.2.254")]))))
    assert rc == 1 and "gateway" in err and "on-link" in err, err
    assert docker.starts() == []


# --- the listeners ---------------------------------------------------------------------------------------------------

def test_the_listeners_on_5037_from_proc_net(tmp_path):
    root = fake_proc(tmp_path, tcp=(LO4, ANY4, LAN4, OTHER_PORT, ESTABLISHED), tcp6=(LO6, MAPPED_LO6, ANY6))
    got = [(ipaddress.ip_address(a), lo) for a, lo in vo.listeners(root, 5037)]
    want = [("127.0.0.1", True), ("0.0.0.0", False), ("192.0.2.1", False), ("::1", True), ("::ffff:127.0.0.1", True), ("::", False)]
    assert got == [(ipaddress.ip_address(a), lo) for a, lo in want]
    set_listeners(root)
    assert vo.listeners(root, 5037) == []
    (root / "net" / "tcp6").unlink()
    assert vo.listeners(root, 5037) == []


# --- the order and the end -------------------------------------------------------------------------------------------

def test_the_order_is_the_server_then_the_sink_then_its_ready_byte_then_the_tap(tmp_path):
    docker = Docker(None)
    log, procs, marks = [], [], []
    base = popen_of(procs, log)

    def popen(argv, **kw):
        marks.append(len(docker.calls))
        return base(argv, **kw)
    rc, d, err = launch(tmp_path, docker=docker, popen=popen)
    assert rc == 0, err
    run_at = next(i for i, c in enumerate(d.calls) if c[1:3] == ["run", "-d"])
    up = [DOCKER, "ps", "-q", "--no-trunc", "--filter", "label=sdv.aaos.adb=" + NONCE, "--filter", "status=running"]
    up_at = d.calls.index(up)
    assert d.calls[run_at] == vo.private_argv(vo.server_argv(DOCKER, ADB_ID, NONCE, 10001, 10001, "/home/adb"), "/home/adb")
    assert [e for e in log if e[0] == "popen"] == [("popen", "sink"), ("popen", "tap")]
    assert run_at < up_at < marks[0] <= marks[1], (run_at, up_at, marks)
    sink, tap = procs
    assert sink.argv[-2] == "--ready-fd" and tap.kw["stdout"] != sink.kw["stdin"]


def test_a_sink_that_refuses_starts_no_tap_and_the_server_is_stopped(tmp_path):
    rc, docker, err, log, procs = run_ok(tmp_path, per_name={"sink": {"rc": 1, "ready": False}})
    assert rc == 1
    assert [e for e in log if e[0] == "popen"] == [("popen", "sink")]
    assert docker.starts()[-2:] == [[DOCKER, "stop", "-t", "10", SERVER_CID], [DOCKER, "rm", "-f", SERVER_CID]]


def test_a_server_that_does_not_come_up_starts_no_sink(tmp_path):
    for docker in (Docker(None, socket=False), Docker(None, polls_before_up=10 ** 6)):
        clock = Clock()
        rc, d, err = launch(tmp_path, docker=docker, clock=clock)
        assert rc == 1 and "did not come up" in err, err
        assert sum(clock.sleeps) >= vo.SERVER_WAIT_S
        assert sum(clock.sleeps) <= vo.SERVER_WAIT_S + vo.POLL_S
        assert d.starts()[0][1:3] == ["run", "-d"]
        assert d.starts()[-2:] == [[DOCKER, "stop", "-t", "10", SERVER_CID], [DOCKER, "rm", "-f", SERVER_CID]]


class TermAtRunning(Docker):
    """A Docker whose first answer to the running-status ps sends this process SIGTERM, then answers as usual."""

    def ps(self, argv):
        if "status=running" in argv and not getattr(self, "fired", False):
            self.fired = True
            os.kill(os.getpid(), signal.SIGTERM)
        return super().ps(argv)


class TermOnReuse(io.StringIO):
    """An err stream whose first write of the reuse notice sends this process SIGTERM."""

    def write(self, text):
        if "reusing the adb server" in text and not getattr(self, "fired", False):
            self.fired = True
            os.kill(os.getpid(), signal.SIGTERM)
        return super().write(text)


@pytest.mark.skipif(not UNIX, reason="POSIX signals")
def test_a_stop_signal_after_the_server_is_up_starts_no_sink_and_stops_the_server(tmp_path):
    before = {s: signal.getsignal(s) for s in vl.FORWARDED}
    log, procs = [], []
    rc, docker, err = launch(tmp_path, docker=TermAtRunning(None), install_signals=True, popen=popen_of(procs, log))
    assert rc == 1 and "a stop signal" in err, err
    assert procs == [] and log == []
    assert docker.starts()[-2:] == [[DOCKER, "stop", "-t", "10", SERVER_CID], [DOCKER, "rm", "-f", SERVER_CID]]
    assert all(signal.getsignal(s) is before[s] for s in vl.FORWARDED)


@pytest.mark.skipif(not UNIX, reason="POSIX signals")
def test_a_stop_signal_on_the_reuse_path_starts_no_sink_and_leaves_the_server(tmp_path):
    before = {s: signal.getsignal(s) for s in vl.FORWARDED}
    log, procs = [], []
    docker = Docker(None, server=(FOUND_CID, "running", ADB_ID))
    rc, d, err = launch(tmp_path, docker=docker, install_signals=True, popen=popen_of(procs, log), err=TermOnReuse())
    assert rc == 1 and "a stop signal came before the sink started" in err, err
    assert procs == [] and log == []
    assert d.starts() == []
    assert all(signal.getsignal(s) is before[s] for s in vl.FORWARDED)


def test_a_container_with_the_server_name_inside_its_own_is_not_the_server(tmp_path):
    class Old(Docker):
        def ps(self, argv):
            filters = [argv[i + 1] for i, a in enumerate(argv) if a == "--filter"]
            if "name=" + vo.ADB_NAME in filters and self.server is None:
                return 0, "%s %s-old exited\n" % (OTHER_CID, vo.ADB_NAME)
            return super().ps(argv)
    log, procs = [], []
    rc, d, err = launch(tmp_path, docker=Old(None), popen=popen_of(procs, log))
    assert rc == 0, err
    assert "reusing" not in err
    assert d.starts()[0][1:3] == ["run", "-d"]


def test_a_container_listed_by_the_server_name_with_a_first_word_that_is_no_id_is_not_the_server(tmp_path):
    # mutant: find_server's check that the first word is a container ID dropped
    class NotAnId(Docker):
        def ps(self, argv):
            filters = [argv[i + 1] for i, a in enumerate(argv) if a == "--filter"]
            if "name=" + vo.ADB_NAME in filters and self.server is None:
                return 0, "not-an-id %s running\n" % vo.ADB_NAME
            return super().ps(argv)
    log, procs = [], []
    rc, d, err = launch(tmp_path, docker=NotAnId(None), popen=popen_of(procs, log))
    assert rc == 0, err
    assert "reusing" not in err
    assert not any(c[1:3] == ["container", "inspect"] and c[-1] == "not-an-id" for c in d.calls)
    assert d.starts()[0][1:3] == ["run", "-d"]


def test_a_server_that_comes_up_after_a_while_is_waited_for(tmp_path):
    def up(docker, root, clock):
        if len(clock.sleeps) == 3:
            docker.socket = True
    log, procs = [], []
    rc, docker, err = launch(tmp_path, docker=Docker(None, polls_before_up=3), on_sleep=up, popen=popen_of(procs, log))
    assert rc == 0, err
    assert [e for e in log if e[0] == "popen"] == [("popen", "sink"), ("popen", "tap")]


def test_a_docker_run_that_fails_starts_no_sink(tmp_path):
    rc, docker, err = launch(tmp_path, docker=Docker(None, run_rc=125))
    assert rc == 1 and "the adb server did not start" in err, err


@pytest.mark.parametrize("at", [LO4, LO6, ANY4, LAN4, ANY6])
def test_a_server_listening_on_the_port_at_any_address_starts_no_sink_and_is_stopped(tmp_path, at):
    rc, docker, err = launch(tmp_path, docker=Docker(None, listen=(at,)))
    assert rc == 1 and "listens on port 5037" in err, err
    assert "192.0.2.1" not in err, err
    assert docker.starts()[-2:] == [[DOCKER, "stop", "-t", "10", SERVER_CID], [DOCKER, "rm", "-f", SERVER_CID]]


def test_a_found_server_is_reused_and_left_running(tmp_path):
    log, procs = [], []
    docker = Docker(None, server=(FOUND_CID, "running", ADB_ID))
    rc, d, err = launch(tmp_path, docker=docker, popen=popen_of(procs, log))
    assert rc == 0, err
    assert d.starts() == []
    assert [e for e in log if e[0] == "popen"] == [("popen", "sink"), ("popen", "tap")]
    assert "reusing the adb server" in err and FOUND_CID[:12] in err


def test_a_found_server_listening_on_the_port_or_without_its_socket_refuses_and_is_left(tmp_path):
    for tcp, there in (((LO4, ANY4), True), ((LO4,), True), ((), False)):
        docker = Docker(None, server=(FOUND_CID, "running", ADB_ID), socket=there)
        rc, d, err = launch(tmp_path, docker=docker, tcp=tcp)
        assert rc == 1 and ("listens on port 5037" in err if there else "no socket" in err), err
        assert d.starts() == []


def test_the_server_is_stopped_by_its_label_never_by_its_name(tmp_path):
    docker = Docker(None)
    docker.other_by_name = True                     # another launch's server answers to the name
    log, procs = [], []
    rc, d, err = launch(tmp_path, docker=docker, popen=popen_of(procs, log))
    assert rc == 0, err
    assert [DOCKER, "ps", "-a", "-q", "--no-trunc", "--filter", "label=sdv.aaos.adb=" + NONCE] in d.calls
    assert OTHER_CID not in " ".join(" ".join(c) for c in d.starts())
    assert d.starts()[-2:] == [[DOCKER, "stop", "-t", "10", SERVER_CID], [DOCKER, "rm", "-f", SERVER_CID]]


def test_the_tap_is_removed_by_its_label(tmp_path):
    rc, docker, err, log, procs = run_ok(tmp_path)
    assert rc == 0, err
    assert [DOCKER, "ps", "-a", "-q", "--no-trunc", "--filter", "label=sdv.aaos.tap=" + NONCE] in docker.calls
    assert log.index(("wait", "sink")) < log.index(("terminate", "tap"))


def test_the_exit_status_is_the_sinks(tmp_path):
    rc, docker, err, log, procs = run_ok(tmp_path, per_name={"sink": {"rc": 3}})
    assert rc == 3


@pytest.mark.skipif(not UNIX, reason="POSIX signals")
def test_signals_are_passed_on_to_the_sink_and_the_tap_and_the_server_is_stopped(tmp_path):
    before = {s: signal.getsignal(s) for s in vl.FORWARDED}
    for sig in vl.FORWARDED:
        log, procs = [], []
        rc, docker, err = launch(tmp_path, install_signals=True,
                                 popen=popen_of(procs, log, sink={"on_wait": lambda p, s=sig: signal.raise_signal(s)}))
        sink, tap = procs
        assert sink.signals == [signal.SIGTERM] and tap.signals == [signal.SIGTERM], (sig, sink.signals, tap.signals)
        assert docker.starts()[-2:] == [[DOCKER, "stop", "-t", "10", SERVER_CID], [DOCKER, "rm", "-f", SERVER_CID]]
        assert signal.getsignal(sig) is before[sig]


@pytest.mark.skipif(not UNIX, reason="POSIX signals")
def test_a_signal_while_the_server_comes_up_starts_no_sink_and_stops_the_server(tmp_path):
    def stop(docker, root, clock):
        signal.raise_signal(signal.SIGTERM)
    rc, docker, err = launch(tmp_path, docker=Docker(None, polls_before_up=10 ** 6), install_signals=True, on_sleep=stop)
    assert rc == 1 and "a stop signal" in err, err
    assert docker.starts()[-2:] == [[DOCKER, "stop", "-t", "10", SERVER_CID], [DOCKER, "rm", "-f", SERVER_CID]]


@pytest.mark.skipif(not UNIX, reason="POSIX signals")
def test_a_stop_signal_just_before_run_pipe_takes_the_signals_starts_nothing(tmp_path, monkeypatch):
    before = {s: signal.getsignal(s) for s in vl.FORWARDED}
    real = vl.run_pipe

    def late(*a, **k):                              # the signal comes after the launcher's last look, before run_pipe's handlers
        signal.raise_signal(signal.SIGTERM)
        return real(*a, **k)
    monkeypatch.setattr(vl, "run_pipe", late)
    for server in (None, (FOUND_CID, "running", ADB_ID)):
        log, procs = [], []
        rc, docker, err = launch(tmp_path, docker=Docker(None, server=server), tcp=(),
                                 install_signals=True, popen=popen_of(procs, log))
        assert rc == 1 and "a stop signal came before the sink started" in err, err
        assert procs == []
        if server is None:
            assert docker.starts()[-2:] == [[DOCKER, "stop", "-t", "10", SERVER_CID], [DOCKER, "rm", "-f", SERVER_CID]]
        else:
            assert docker.starts() == []
        assert all(signal.getsignal(s) is before[s] for s in vl.FORWARDED)


def test_a_server_that_ends_at_once_leaves_its_log_before_it_is_removed(tmp_path):
    logs = "adb: usage: unknown option -L\n\x1b[31mline two\n"
    docker = Docker(None, socket=False, logs=logs)
    rc, d, err = launch(tmp_path, docker=docker)
    assert rc == 1 and "did not come up" in err, err
    at = d.calls.index([DOCKER, "logs", "--tail", "20", SERVER_CID])
    stop = d.calls.index([DOCKER, "stop", "-t", "10", SERVER_CID])
    assert at < stop
    assert "adb: usage: unknown option -L" in err and "?[31mline two" in err and "\x1b" not in err, err
    rc, docker, err, log, procs = run_ok(tmp_path)              # a server that comes up: its log is not read
    assert rc == 0 and not any(c[1] == "logs" for c in docker.calls), err


class SlowDocker(Docker):
    """A Docker fake whose calls that `slow` picks time out (or raise `exc`)."""

    def __init__(self, proc_root, slow, exc=None, **kw):
        super().__init__(proc_root, **kw)
        self.slow, self.exc = slow, exc

    def __call__(self, argv, timeout):
        if self.slow(argv):
            self.calls.append(list(argv))
            raise self.exc if self.exc is not None else subprocess.TimeoutExpired(argv, timeout)
        return super().__call__(argv, timeout)


@pytest.mark.parametrize("slow, exc, word", [
    (lambda a: a[1:3] == ["image", "inspect"], None, "TimeoutExpired"),
    (lambda a: a[1:3] == ["container", "inspect"], FileNotFoundError(2, "No such file"), "FileNotFoundError"),
    (lambda a: a[1] == "ps" and "name=" + vl.TAP_NAME in a, None, "TimeoutExpired"),
])
def test_a_docker_query_that_fails_during_the_checks_is_a_refusal(tmp_path, slow, exc, word):
    rc, docker, err = launch(tmp_path, docker=SlowDocker(None, slow, exc))
    assert rc == 1 and "vhal_orin: refused:" in err and word in err and "nothing started" in err, err
    assert docker.starts() == [] and "Traceback" not in err


def test_a_server_start_that_times_out_is_a_refusal_and_is_looked_for_by_its_label(tmp_path):
    docker = SlowDocker(None, lambda a: a[1:3] == ["run", "-d"])
    rc, d, err = launch(tmp_path, docker=docker)
    assert rc == 1 and "vhal_orin: refused:" in err and "TimeoutExpired" in err, err
    run_at = next(i for i, c in enumerate(d.calls) if c[1:3] == ["run", "-d"])
    assert [DOCKER, "ps", "-a", "-q", "--no-trunc", "--filter", "label=sdv.aaos.adb=" + NONCE] in d.calls[run_at:]


def test_a_launch_with_a_root_user_in_the_pin_file_refuses_naming_the_field(tmp_path):
    for field, value in (("user__uid", 0), ("user__gid", 0), ("user__home", "home/adb")):
        rc, docker, err = launch(tmp_path, pins=pin_file(tmp_path, **{field: value}))
        assert rc == 1 and field.replace("__", ".") in err, err
        assert docker.starts() == []


def test_the_recorder_arm64_id_must_be_an_image_id(tmp_path):
    for arm64 in ({"id": REC_TAG}, {"id": "sha256:" + "ab" * 31}, {"id": None}, {}):
        doc = json.loads(json.dumps(IMAGES))
        doc["local"]["kuksa-csv-provider-recorder"]["arm64"] = arm64
        p = tmp_path / "images.json"
        p.write_text(json.dumps(doc), encoding="utf-8")
        with pytest.raises(vl.LaunchRefused, match="arm64 pin"):
            vo.recorder_arm64_id(p)


def stacked_net(tmp_path, links):
    """/sys/class/net with stacked interfaces: links maps a name to (wireless?, [lower names], [bridge port names])."""
    root = tmp_path / "sysnet-stacked"
    for name, (wireless, lowers, ports) in links.items():
        node = root / name
        node.mkdir(parents=True, exist_ok=True)
        if wireless:
            (node / "wireless").mkdir(exist_ok=True)
        for low in lowers:
            (node / ("lower_" + low)).mkdir(exist_ok=True)
        for port in ports:
            (node / "brif" / port).mkdir(parents=True, exist_ok=True)
    return root


@pytest.mark.parametrize("dev, links, why", [
    ("wlan0.10", {"wlan0.10": (False, ["wlan0"], []), "wlan0": (True, [], [])}, "wireless"),               # a VLAN
    ("mv0", {"mv0": (False, ["bond0"], []), "bond0": (False, ["eth0", "wlan0"], []), "eth0": (False, [], []),
             "wlan0": (True, [], [])}, "wireless"),                                                          # two levels
    ("br0", {"br0": (False, [], ["eth0", "wlan0"]), "eth0": (False, [], []), "wlan0": (True, [], [])}, "wireless"),
    ("br0", {"br0": (False, [], ["eth9"])}, "does not know"),
    ("br0", {"br0": (False, [], ["eth0"]), "eth0": (False, [], [])}, None),
    ("eth0.10", {"eth0.10": (False, ["eth0"], []), "eth0": (False, [], [])}, None),
])
def test_a_route_through_an_interface_stacked_on_a_wireless_one_refuses(tmp_path, dev, links, why):
    net = stacked_net(tmp_path, links)
    run = Docker(None, route=(0, json.dumps([dict(WIRED[0], dev=dev)])))
    if why is None:
        assert vo.route_device(run, IP, ADDR, net) == dev
    else:
        with pytest.raises(vl.LaunchRefused, match=why) as e:
            vo.route_device(run, IP, ADDR, net)
        assert "wlan0 " not in str(e.value) and "eth9" not in str(e.value) and ADDR not in str(e.value)


def test_a_route_stacked_too_deep_refuses(tmp_path):
    n = 10
    links = {"v%d" % i: (False, ["v%d" % (i + 1)], []) for i in range(n)}
    links["v%d" % n] = (False, [], [])
    with pytest.raises(vl.LaunchRefused, match="cannot be checked"):
        vo.route_device(Docker(None, route=(0, json.dumps([dict(WIRED[0], dev="v0")]))), IP, ADDR, stacked_net(tmp_path, links))


# --- SDV_CONTAINER_CPUSET --------------------------------------------------------------------------------------------

def test_the_cpuset_is_applied_to_both_containers_after_the_common_flags(tmp_path, monkeypatch):
    monkeypatch.setenv("SDV_CONTAINER_CPUSET", "3,5")
    rc, docker, err, log, procs = run_ok(tmp_path)
    assert rc == 0, err
    server = next(c for c in docker.calls if c[1:3] == ["run", "-d"])
    tap = next(p for p in procs if p.name == "tap").argv
    for argv in (server, tap):
        i = argv.index("--cpuset-cpus")
        assert argv[i + 1] == "3,5" and argv[i - len(vl.COMMON):i] == vl.COMMON, argv
    plain = vl.tap_argv(DOCKER, REC_ARM64, 1000, 1000, 55555, str(AAOS / "vhal_tap.py"), NONCE)
    assert [a for a in tap if a not in ("--cpuset-cpus", "3,5")] == plain


@pytest.mark.parametrize("value", ["", "3,3", "3-5", " 3", "03", "0", "4,5", "1,3"])
def test_a_cpuset_the_stack_refuses_refuses_the_launch(tmp_path, monkeypatch, value):
    monkeypatch.setenv("SDV_CONTAINER_CPUSET", value)
    rc, docker, err = launch(tmp_path)
    assert rc == 1 and "SDV_CONTAINER_CPUSET" in err, err
    assert docker.starts() == []


def test_no_cpuset_adds_no_flag_and_the_name_is_the_stacks(tmp_path, monkeypatch):
    monkeypatch.delenv("SDV_CONTAINER_CPUSET", raising=False)
    rc, docker, err, log, procs = run_ok(tmp_path)
    assert rc == 0, err
    assert not any("--cpuset-cpus" in c for c in docker.calls)
    src = (STACK / "stack.py").read_text(encoding="utf-8")
    assert 'CPUSET_ENV = "SDV_CONTAINER_CPUSET"' in src and vo.CPUSET_ENV == "SDV_CONTAINER_CPUSET"


# --- the wrapper -----------------------------------------------------------------------------------------------------

def test_the_wrapper_text():
    raw = (AAOS / "orin-adb").read_bytes()
    assert b"\r" not in raw and raw.startswith(b"#!/bin/sh\n")
    code = [ln for ln in raw.decode("ascii").split("\n") if ln.strip() and not ln.lstrip().startswith("#")]
    assert code == ['if [ "${1:-}" = -s ] && [ $# -ge 2 ] && [ -n "$2" ]; then ANDROID_SERIAL=$2; export ANDROID_SERIAL; shift 2; fi',
                    'if [ -n "${ANDROID_SERIAL:-}" ]; then exec docker exec -i -e ANDROID_SERIAL sdv-aaos-adb adb "$@"; fi',
                    'exec docker exec -i sdv-aaos-adb adb "$@"'], code


@pytest.mark.skipif(not UNIX or shutil.which("sh") is None, reason="runs the wrapper under sh")
@pytest.mark.parametrize("status", [0, 1, 7])
def test_the_wrapper_passes_its_arguments_verbatim_and_returns_dockers_status(tmp_path, status):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    out = tmp_path / "argv.txt"
    stub = bindir / "docker"
    stub.write_text('#!/bin/sh\nfor a in "$@"; do printf "%%s\\0" "$a"; done > "%s"\nexit %d\n' % (out, status), encoding="utf-8")
    stub.chmod(0o755)
    args = ["shell", "-s", SERIAL, "a b", "$(touch %s)" % (tmp_path / "pwned"), ";", "*", "'q'", '"d"', "", "--", "\\x"]
    env = dict(os.environ, PATH="%s:%s" % (bindir, os.environ.get("PATH", "")))
    env.pop("ANDROID_SERIAL", None)
    p = subprocess.run(["sh", str(AAOS / "orin-adb")] + args, env=env, cwd=str(tmp_path), capture_output=True, timeout=30)
    assert p.returncode == status, p.stderr
    got = out.read_bytes().split(b"\0")[:-1]
    assert [g.decode() for g in got] == ["exec", "-i", "sdv-aaos-adb", "adb"] + args
    assert not (tmp_path / "pwned").exists()


@pytest.mark.skipif(not UNIX or shutil.which("sh") is None, reason="runs the wrapper under sh")
@pytest.mark.parametrize("args, before, argv, serial", [
    (["-s", SERIAL, "shell", "a b", "*", ""], None, ["shell", "a b", "*", ""], SERIAL),
    (["-s", SERIAL, "shell", "x"], "other:1", ["shell", "x"], SERIAL),          # -s wins, as with adb
    (["-s", SERIAL], None, [], SERIAL),
    (["-s", "", "shell"], None, ["-s", "", "shell"], None),          # no serial: adb is to refuse it, not to take the one device there is
    (["-s"], None, ["-s"], None), ([], None, [], None),
    (["shell", "-s", SERIAL], None, ["shell", "-s", SERIAL], None),
    (["shell", "x"], SERIAL, ["shell", "x"], SERIAL)])
def test_the_wrapper_takes_a_leading_serial_off_dockers_line(tmp_path, args, before, argv, serial):
    out = tmp_path / "said.json"
    stub = tmp_path / "bin" / "docker"
    stub.parent.mkdir()
    stub.write_text("#!%s\nimport json, os, sys\njson.dump([sys.argv[1:], os.environ.get('ANDROID_SERIAL')], open(%r, 'w'))\n"
                    % (sys.executable, str(out)), encoding="utf-8")
    stub.chmod(0o755)
    env = {k: v for k, v in os.environ.items() if k != "ANDROID_SERIAL"}
    env.update({"PATH": "%s:%s" % (stub.parent, os.environ.get("PATH", ""))}, **({"ANDROID_SERIAL": before} if before else {}))
    p = subprocess.run(["sh", str(AAOS / "orin-adb")] + args, env=env, capture_output=True, timeout=30)
    assert p.returncode == 0, p.stderr
    head = ["exec", "-i"] + (["-e", "ANDROID_SERIAL"] if serial else []) + ["sdv-aaos-adb", "adb"]
    assert json.loads(out.read_text()) == [head + argv, serial]


# --- the serial file -------------------------------------------------------------------------------------------------
# The Pi 5's address comes from a file of the login's: vhal_orin.py passes the path on, never the value, and the sink
# hands the serial to adb in ANDROID_SERIAL, so `adb connect` is the one command line that names it.

posix_only = pytest.mark.skipif(not UNIX, reason="the serial file's owner and mode are POSIX's")
SERIAL_FILE_FAULTS = {
    "missing": "the serial file is missing",
    "link": "the serial file is a link",
    "directory": "the serial file is not a regular file",
    "fifo": "the serial file is not a regular file",
    "group": "the serial file's mode is 0640: it must be its owner's only (0600)",
    "others": "the serial file's mode is 0604: it must be its owner's only (0600)",
    "owner": "the serial file is not the login's own",
    "empty": "the serial file is not one IPv4 HOST:PORT line",
    "two lines": "the serial file is not one IPv4 HOST:PORT line",
    "crlf": "the serial file is not one IPv4 HOST:PORT line",
    "no port": "the serial file is not one IPv4 HOST:PORT line",
    "a name": "the serial file is not one IPv4 HOST:PORT line",
    "localhost": "the serial file is not one IPv4 HOST:PORT line",
    "local": "the serial file is not one IPv4 HOST:PORT line",
    "not ascii": "the serial file is not one IPv4 HOST:PORT line",
    "too long": "the serial file is not one IPv4 HOST:PORT line",
}


def serial_file(d, fault=None, monkeypatch=None):
    """The login's serial file in d, whole or with one fault of SERIAL_FILE_FAULTS."""
    d.mkdir(parents=True, exist_ok=True)
    p = d / "pi5-serial"
    raw = {"empty": b"", "two lines": (SERIAL + "\n" + SERIAL + "\n").encode(), "crlf": (SERIAL + "\r\n").encode(),
           "no port": ADDR.encode() + b"\n", "a name": b"pi5.example.invalid:5555\n", "localhost": b"localhost:5555\n",
           "local": b"emulator-5554\n", "not ascii": SERIAL.encode() + b"\xff\n",
           "too long": SERIAL.encode() + b" " * 80 + b"\n"}.get(fault or "", (SERIAL + "\n").encode())
    if fault == "missing":
        return p
    if fault == "directory":
        p.mkdir()
        return p
    if fault == "fifo":
        os.mkfifo(p)
        return p
    if fault == "link":
        (d / "real").write_bytes(raw)
        (d / "real").chmod(0o600)
        p.symlink_to(d / "real")
        return p
    p.write_bytes(raw)
    p.chmod({"group": 0o640, "others": 0o604}.get(fault or "", 0o600))
    if fault == "owner":
        assert monkeypatch is not None
        uid = os.getuid()
        monkeypatch.setattr(os, "getuid", lambda: uid + 1)
    return p


@posix_only
def test_v1_the_sinks_line_holds_the_serial_files_path_and_never_its_value(tmp_path):
    f, w = serial_file(tmp_path / "run"), wrapper(tmp_path)
    rc, docker, err, log, procs = run_ok(tmp_path, wrap=w, argv=["--beside", "demo", "--serial-file", str(f), "--per-tick-shell"])
    assert rc == 0, err
    sink = next(p for p in procs if p.name == "sink")
    assert sink.argv[:-2] == [sys.executable, str(AAOS / "vhal_sink.py"), "--serial-file", str(f), "--adb", str(w),
                              "--per-tick-shell", "--form", "board"]
    assert [IP, "-j", "route", "get", ADDR] in docker.calls, "the route is checked for the file's address"
    for argv in [p.argv for p in procs] + [c for c in docker.calls if c[0] != IP]:
        assert not any(ADDR in str(a) for a in argv), argv
    assert ADDR not in err


@posix_only
@pytest.mark.parametrize("argv", [["--beside", "demo"], ["--beside", "demo", "--serial", SERIAL, "--serial-file", "FILE"]])
def test_v2_the_launcher_takes_exactly_one_of_the_serial_and_its_file(tmp_path, argv, capsys):
    f = serial_file(tmp_path / "run")
    with pytest.raises(SystemExit) as e:
        launch(tmp_path, argv=[str(f) if a == "FILE" else a for a in argv])
    assert e.value.code == 2 and ADDR not in capsys.readouterr().err


@posix_only
@pytest.mark.parametrize("fault", sorted(SERIAL_FILE_FAULTS))
def test_v2_each_fault_of_the_serial_file_refuses_the_launcher_and_the_sink_with_no_address(tmp_path, fault, monkeypatch):
    f = serial_file(tmp_path / "run", fault, monkeypatch)
    rc, docker, err = launch(tmp_path, argv=["--beside", "demo", "--serial-file", str(f)])
    assert rc == 1 and err == "vhal_orin: refused: %s\n" % SERIAL_FILE_FAULTS[fault], err
    assert docker.calls == [], "the file is read before anything is asked"
    out, sink_err = io.StringIO(), io.StringIO()
    rc = vs.main(["--serial-file", str(f), "--form", "board", "--adb", "/nowhere/adb"], device=object(), stdin=io.BytesIO(b""),
                 out=out, err=sink_err, install_signals=False)
    assert rc == 1 and sink_err.getvalue() == "vhal_sink: refused: %s\n" % SERIAL_FILE_FAULTS[fault]


@posix_only
@pytest.mark.parametrize("argv", [["--serial", SERIAL, "--form", "board"], [], ["--form", "emulator"]])
def test_v2_the_sink_takes_the_file_alone_and_in_the_board_form_only(tmp_path, argv, capsys):
    f = serial_file(tmp_path / "run")
    with pytest.raises(SystemExit) as e:
        vs.main(["--serial-file", str(f)] + argv, device=object(), stdin=io.BytesIO(b""), install_signals=False)
    assert e.value.code == 2 and ADDR not in capsys.readouterr().err


# The adb of these tests: orin-adb itself, and a docker stub on PATH that notes each argv and the environment's
# ANDROID_SERIAL, checks that the serial reached it one way, and answers as adb on the Pi 5 does.
DOCKER_STUB = r'''#!%(py)s -I
import json, os, sys
note, serial = %(note)r, %(serial)r
sys.path.insert(0, %(aaos)r)
sys.dont_write_bytecode = True
import vhal_map as vm
argv = sys.argv[1:]
def log(rec):
    fd = os.open(note, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    os.write(fd, (json.dumps(rec) + "\n").encode())
    os.close(fd)
log({"argv": argv, "env": os.environ.get("ANDROID_SERIAL")})
assert argv[:2] == ["exec", "-i"], argv
argv = argv[2:]
given = None
if argv[:2] == ["-e", "ANDROID_SERIAL"]:
    given, argv = os.environ["ANDROID_SERIAL"], argv[2:]
assert argv[:2] == ["sdv-aaos-adb", "adb"], argv
argv = argv[2:]
if argv[:1] == ["-s"]:
    given, argv = argv[1], argv[2:]
if argv[0] == "connect":
    print("already connected to " + argv[1])
    sys.exit(0)
if given != serial:
    print("error: device not found")
    sys.exit(1)
floats = {r.prop_id for r in vm.ROWS if r.vhal_type == "FLOAT"}
def answer(line):
    out = []
    for part in line.strip().split("; "):
        if part == "echo":
            out.append("")
        elif part.startswith("echo "):
            out.append(part[5:])
        elif " --get " in part:
            pid = int(part.split()[-1], 16)
            out.append("1-0: VehiclePropValue{timestamp: 1, areaId: 0, prop: %%d, status: AVAILABLE, value: RawPropValues{"
                       "int32Values: [%%s], floatValues: [%%s], int64Values: [], byteValues: [], stringValue: }}"
                       %% (pid, "" if pid in floats else "4", "0.000000" if pid in floats else ""))
        elif " --set " in part:
            out.append("Set property: " + part)
    return "".join(s + "\n" for s in out)
if argv == ["shell"]:
    for line in iter(sys.stdin.readline, ""):
        sys.stdout.write(answer(line))
        sys.stdout.flush()
elif argv[0] == "shell" and argv[1].startswith("echo"):
    sys.stdout.write(answer(" ".join(argv[1:])))
else:
    print({"get-state": "device", "shell id -u": "0", "shell getprop sys.boot_completed": "1",
           "shell dumpsys -l": "  android.hardware.automotive.vehicle.IVehicle/default"}.get(" ".join(argv), ""))
'''


def docker_stub(tmp_path, monkeypatch, serial=SERIAL):
    """The stub on PATH, ANDROID_SERIAL unset here; the notes of every docker call, read back by the returned function."""
    bindir, note = tmp_path / "stub-bin", tmp_path / "docker-calls.jsonl"
    bindir.mkdir()
    stub = bindir / "docker"
    stub.write_text(DOCKER_STUB % {"py": sys.executable, "note": str(note), "serial": serial, "aaos": str(AAOS)}, encoding="utf-8")
    stub.chmod(0o755)
    monkeypatch.setenv("PATH", "%s:%s" % (bindir, os.environ.get("PATH", "")))
    monkeypatch.delenv("ANDROID_SERIAL", raising=False)
    return lambda: [json.loads(ln) for ln in note.read_text(encoding="utf-8").splitlines()]


def run_sink(who, per_tick):
    """One sink run through orin-adb to the end of its input: a speed value offered, then the tap gone."""
    value = {"event": "value", "initial": False, "path": "Vehicle.Speed", "ts": time.time(), "value": 3.6}
    err = io.StringIO()
    rc = vs.main(who + ["--form", "board", "--adb", str(AAOS / "orin-adb")] + (["--per-tick-shell"] if per_tick else []),
                 stdin=io.BytesIO(json.dumps(value).encode() + b"\n"), out=io.StringIO(), err=err, install_signals=False)
    return rc, err.getvalue()


@posix_only
@pytest.mark.parametrize("per_tick", [False, True])
def test_v4_v5_under_the_serial_file_the_sinks_line_names_the_file_and_only_connect_names_the_address(tmp_path, monkeypatch, per_tick):
    calls = docker_stub(tmp_path, monkeypatch)
    f = serial_file(tmp_path / "run")
    rc, err = run_sink(["--serial-file", str(f)], per_tick)
    assert rc == 0, err
    assert err.splitlines()[0] == "vhal_sink: form board on the serial file"
    assert ADDR not in err, "a start that passes names no address at all"
    got = calls()
    assert {"root", "wait-for-device", "get-state", "shell"} <= {c["argv"][6] for c in got if len(c["argv"]) > 6}, got
    if per_tick:
        assert len([c for c in got if c["argv"][6] == "shell" and len(c["argv"]) == 8]) >= 2, "a --get line and a --set line"
    else:
        assert len([c for c in got if c["argv"][6:] == ["shell"]]) == 1, "one persistent shell"
    for c in got:
        assert c["env"] == SERIAL and c["argv"][:4] == ["exec", "-i", "-e", "ANDROID_SERIAL"], c
        named = [a for a in c["argv"] if ADDR in a]
        assert named == ([SERIAL] if c["argv"][6] == "connect" else []), c
        assert "-s" not in c["argv"], c
    assert "ANDROID_SERIAL" not in os.environ, "the sink's own environment is left as it was"


@posix_only
def test_v4_under_the_serial_file_a_refused_start_names_no_address(tmp_path, monkeypatch):
    """The sink core's own refusal names the serial it was given: the sink's log says the serial file's device instead."""
    docker_stub(tmp_path, monkeypatch, serial="192.0.2.99:5555")
    rc, err = run_sink(["--serial-file", str(serial_file(tmp_path / "run"))], False)
    assert rc == 1 and "refused: " in err, err
    assert ADDR not in err and "the serial file's device" in err, err


@posix_only
@pytest.mark.parametrize("text", [SERIAL, ADDR])
def test_v4_under_the_serial_file_a_device_text_cut_inside_the_address_shows_no_part_of_it(tmp_path, monkeypatch, text):
    """The device prints the address across the log's cut, at each place the cut can fall in it: the line shows nothing of it."""
    limit = vs.vc.LOG_TEXT_MAX
    lines = ["x" * (limit - n) + text + " y" for n in range(len(text) + 1)]
    monkeypatch.setattr(vs.vc, "FAIL_LOG_S", 0.0)               # every line is logged
    monkeypatch.setitem(globals(), "DOCKER_STUB", DOCKER_STUB.replace(
        "            out.append(\"Set property: \" + part)\n",
        "            out += LINES + [\"Set property: \" + part]\n").replace(
        "floats = {", "LINES = " + repr(lines).replace("%", "%%") + "\nfloats = {"))
    docker_stub(tmp_path, monkeypatch)
    rc, err = run_sink(["--serial-file", str(serial_file(tmp_path / "run"))], False)
    shown = [re.sub(r" \[[0-9T:-]+Z\]$", "", ln.rsplit("x", 1)[1]) for ln in err.splitlines() if "unexpected output: xxx" in ln]
    assert len(shown) == len(lines), err
    assert [s for s in shown if s and not "the serial file's device y".startswith(s)] == [], shown


@posix_only
@pytest.mark.parametrize("per_tick", [False, True])
def test_v3_with_the_serial_only_connect_names_it_on_dockers_line(tmp_path, monkeypatch, per_tick):
    calls = docker_stub(tmp_path, monkeypatch)
    rc, err = run_sink(["--serial", SERIAL], per_tick)
    assert rc == 0, err
    assert err.splitlines()[0] == "vhal_sink: form board on %s" % SERIAL
    for c in calls():
        if "connect" in c["argv"]:
            assert c["env"] is None and c["argv"] == ["exec", "-i", "sdv-aaos-adb", "adb", "connect", SERIAL], c
        else:          # the sink's `-s SERIAL`, which the wrapper turned into the environment
            assert c["env"] == SERIAL and c["argv"][:5] == ["exec", "-i", "-e", "ANDROID_SERIAL", "sdv-aaos-adb"], c
            assert SERIAL not in c["argv"] and "-s" not in c["argv"][:7], c


@pytest.mark.parametrize("by_env", [False, True])
def test_v3_the_device_calls_are_the_stand_ins_own_signature_in_both_forms(by_env):
    """AdbDevice on injected stand-ins: run(argv, timeout) in both forms; popen gets env= in the file's form only."""
    runs, opens = [], []

    class P:
        stdout = io.BytesIO(b"")

    def popen(argv, **kw):
        opens.append((argv, kw))
        return P()
    kw = {"serial_by_env": True} if by_env else {}
    dev = vs.AdbDevice("adb", SERIAL, run=lambda a, t: runs.append(list(a)) or (0, "device\n"), popen=popen, **kw)
    dev.get_state()
    dev.connect()
    dev.open_shell()
    pre = ["adb"] if by_env else ["adb", "-s", SERIAL]
    assert runs == [pre + ["get-state"], ["adb", "connect", SERIAL]] and opens[0][0] == pre + ["shell"]
    assert set(opens[0][1]) == {"stdin", "stdout", "stderr", "bufsize"} | ({"env"} if by_env else set())
    if by_env:
        assert opens[0][1]["env"] == dict(os.environ, ANDROID_SERIAL=SERIAL)


@pytest.mark.skipif(not UNIX or shutil.which("sh") is None, reason="runs the wrapper under sh")
@pytest.mark.parametrize("value", [None, "", SERIAL])
def test_v5_the_wrapper_passes_android_serial_by_name_only_when_it_is_set(tmp_path, monkeypatch, value):
    calls = docker_stub(tmp_path, monkeypatch)
    if value is not None:
        monkeypatch.setenv("ANDROID_SERIAL", value)
    p = subprocess.run(["sh", str(AAOS / "orin-adb"), "connect", "a b"], capture_output=True, timeout=30)
    assert p.returncode == 0, p.stderr
    (call,) = calls()
    assert call["argv"] == ["exec", "-i"] + (["-e", "ANDROID_SERIAL"] if value else []) + ["sdv-aaos-adb", "adb", "connect", "a b"]
    assert call["env"] == value


def test_the_readme_and_the_wrappers_header_say_how_the_serial_reaches_adb():
    lines = readme().split("\n")
    orin = " ".join(" ".join(lines[lines.index("### The Orin form"):lines.index("## The CLI")]).split())
    assert "--serial HOST:PORT [--meta FILE]" in orin and "--serial-file F" in orin
    assert "`-e ANDROID_SERIAL`" in orin
    head = " ".join(ln.lstrip("# ") for ln in (AAOS / "orin-adb").read_text(encoding="ascii").split("\n") if ln.startswith("#"))
    assert "ANDROID_SERIAL, when set, is passed into the container by name only" in head


# --- adb_image.py ----------------------------------------------------------------------------------------------------

def test_the_recipe_is_the_rendering_of_the_pin_file_and_the_stacks_base():
    assert ai.RECIPE.read_text(encoding="utf-8") == ai.render()
    assert ai.check() == []
    out, err = io.StringIO(), io.StringIO()
    assert ai.main(["check"], out=out, err=err) == 0, err.getvalue()
    assert ai.main(["render"], out=out, err=err) == 0 and out.getvalue().endswith(ai.render())


def test_the_recipe_takes_the_stacks_base_by_its_arm64_digest_and_one_package():
    text = ai.render()
    base = IMAGES["base"]["python"]
    froms = [ln for ln in text.split("\n") if ln.startswith("FROM ")]
    assert froms == ["FROM %s:%s@%s" % (base["repo"], base["tag"], base["arm64_manifest"])]
    doc = json.loads(ai.PINS.read_text(encoding="utf-8"))
    deb = doc["debian"]
    assert "https://snapshot.debian.org/archive/debian/%s/ %s main" % (deb["snapshot"], deb["suite"]) in text
    assert base["version"].endswith("-" + deb["suite"])
    installs = re.findall(r"apt-get install ([^\n\\]*)", text)
    assert installs == ["-y --no-install-recommends adb=%s " % deb["version"]], installs
    assert "USER %d:%d" % (doc["user"]["uid"], doc["user"]["gid"]) in text and doc["user"]["uid"] != 0
    assert "ENV HOME=%s" % doc["user"]["home"] in text
    assert "\r" not in text and "pip install" not in text


def test_the_committed_pins_hold_the_builds_image_id_and_config_digest():
    # The two values of the PC build, written here by hand as in the pin file: a flipped character or the two
    # swapped fails here, not at verify --loaded on the Orin. That the image loaded there is this one stays verify's.
    doc = json.loads(ai.PINS.read_text(encoding="utf-8"))
    got = (doc["image"]["id"], doc["image"]["config_digest"])
    assert got == ("sha256:50fad8aa15b7e9c6d0fbe79b993e3c68b21d32d69ae4c5b5e07a2fefaedb7992",
                   "sha256:3ee5a1b71e7f3fbdc747994a7bc843c972f981918c8a65ccb81ed9891cdd42cb"), got
    assert all(isinstance(v, str) and ai.DIGEST_RE.match(v) for v in got) and got[0] != got[1], got
    assert doc["image"]["tag"] == "sdv-local/aaos-adb:0.1.0-arm64"
    assert ai.image_pin() == {"tag": doc["image"]["tag"], "id": got[0], "config_digest": got[1]}
    assert ai.check() == []
    assert "images.json" not in json.dumps(doc["image"]) and ai.TAR == "sdv-aaos-adb-arm64.tar"
    about = " ".join(doc["about"].split())
    assert "image.id and image.config_digest are that build's, written by hand" in about and "unset (null)" in about
    flat = " ".join(readme().split())                                   # the texts that state the pins
    assert "| `adb_image.json` | The adb tool image's pins: the Debian snapshot, adb's version, the user, and the image's ID " \
        "and config digest (pinned from the image built on the PC). |" in flat
    assert "pinned from the image built on the PC; a value unset refuses every command that needs it, " \
        "naming the field." in flat
    rows = (REPO / "sdv" / "licences.md").read_text(encoding="utf-8").split("\n")
    at = next(i for i, ln in enumerate(rows) if ln.startswith("| Android SDK Platform-Tools (`adb`) |"))
    assert rows[at + 1].startswith("| Debian's `adb` package and its dependencies, in the adb tool image | %s from the Debian "
                                   "snapshot %s, pinned in" % (doc["debian"]["version"], doc["debian"]["snapshot"])), rows[at + 1]


def stub_docker_for(tar_bytes, info):
    calls = []

    def run(argv, timeout):
        calls.append(list(argv))
        if argv[1:3] == ["image", "inspect"]:
            return (0, json.dumps([info])) if info is not None else (1, "Error: No such image\n")
        if argv[1] == "save":
            Path(argv[argv.index("-o") + 1]).write_bytes(tar_bytes)
            return 0, ""
        raise AssertionError(argv)
    return run, calls


def oci_tar(arch="arm64", config_digest_lie=False):
    """A small OCI layout as `docker save` of one image by ID writes it: (bytes, manifest digest, config digest)."""
    def d(b):
        return "sha256:" + hashlib.sha256(b).hexdigest()
    layer = b"made-up layer bytes"
    cfg = json.dumps({"os": "linux", "architecture": arch}).encode()
    man = json.dumps({"schemaVersion": 2, "config": {"digest": d(cfg)}, "layers": [{"digest": d(layer)}]}).encode()
    index = json.dumps({"manifests": [{"digest": d(man)}]}).encode()
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for name in ("blobs", "blobs/sha256"):
            ti = tarfile.TarInfo(name)
            ti.type = tarfile.DIRTYPE
            tf.addfile(ti)
        for name, data in (("index.json", index), ("oci-layout", b'{"imageLayoutVersion": "1.0.0"}'),
                           ("blobs/sha256/" + d(man)[7:], man), ("blobs/sha256/" + d(cfg)[7:], cfg),
                           ("blobs/sha256/" + d(layer)[7:], layer)):
            ti = tarfile.TarInfo(name)
            ti.size = len(data)
            tf.addfile(ti, io.BytesIO(data))
    return buf.getvalue(), d(man), ("sha256:" + "00" * 32) if config_digest_lie else d(cfg)


def image_info(iid, arch="arm64"):
    return {"Id": iid, "Os": "linux", "Architecture": arch, "Config": {"Labels": None}}


def test_save_writes_the_tar_and_its_sha256(tmp_path):
    data, iid, cfg = oci_tar()
    pins = pin_file(tmp_path, image_id=iid, config_digest=cfg)
    run, calls = stub_docker_for(data, image_info(iid))
    out_dir, err = tmp_path / "out", io.StringIO()
    rc = ai.main(["save", "--out", str(out_dir)], run=run, which=lambda n: DOCKER, out=io.StringIO(), err=err, pins=pins)
    assert rc == 0, err.getvalue()
    tar = out_dir / "sdv-aaos-adb-arm64.tar"
    assert tar.read_bytes() == data
    assert (out_dir / "sdv-aaos-adb-arm64.tar.sha256").read_text(encoding="utf-8") == (
        "%s  sdv-aaos-adb-arm64.tar\n" % hashlib.sha256(data).hexdigest())
    assert [DOCKER, "save", "-o", str(tar), iid] in calls
    assert ai.main(["save", "--out", str(out_dir)], run=run, which=lambda n: DOCKER, out=io.StringIO(), err=err, pins=pins) == 1
    assert "already there" in err.getvalue()


def test_save_refuses_when_only_the_sha256_file_is_there(tmp_path):
    data, iid, cfg = oci_tar()
    run, calls = stub_docker_for(data, image_info(iid))
    out_dir, err = tmp_path / "out", io.StringIO()
    out_dir.mkdir()
    (out_dir / "sdv-aaos-adb-arm64.tar.sha256").write_text("x\n", encoding="utf-8")
    rc = ai.main(["save", "--out", str(out_dir)], run=run, which=lambda n: DOCKER, out=io.StringIO(), err=err,
                 pins=pin_file(tmp_path, image_id=iid, config_digest=cfg))
    assert rc == 1 and "already there" in err.getvalue(), err.getvalue()
    assert calls == [] and not (out_dir / "sdv-aaos-adb-arm64.tar").exists()


@pytest.mark.parametrize("case", ["config-digest", "amd64-config", "not-present", "amd64-inspect"])
def test_save_refuses_an_image_that_is_not_the_pin_and_keeps_no_tar(tmp_path, case):
    data, iid, cfg = oci_tar(arch="amd64" if case == "amd64-config" else "arm64", config_digest_lie=case == "config-digest")
    if case == "config-digest":
        cfg = "sha256:" + "ee" * 32
    info = None if case == "not-present" else image_info(iid, "amd64" if case == "amd64-inspect" else "arm64")
    pins = pin_file(tmp_path, image_id=iid, config_digest=cfg)
    run, calls = stub_docker_for(data, info)
    out_dir, err = tmp_path / "out", io.StringIO()
    rc = ai.main(["save", "--out", str(out_dir)], run=run, which=lambda n: DOCKER, out=io.StringIO(), err=err, pins=pins)
    assert rc == 1, err.getvalue()
    assert not (out_dir / "sdv-aaos-adb-arm64.tar").exists() and not (out_dir / "sdv-aaos-adb-arm64.tar.sha256").exists()


def test_save_refuses_a_directory_inside_the_repo(tmp_path):
    data, iid, cfg = oci_tar()
    run, calls = stub_docker_for(data, image_info(iid))
    err = io.StringIO()
    rc = ai.main(["save", "--out", str(REPO / "sdv-out" / "adb")], run=run, which=lambda n: DOCKER, out=io.StringIO(), err=err,
                 pins=pin_file(tmp_path, image_id=iid, config_digest=cfg))
    assert rc == 1 and "inside the repo" in err.getvalue() and calls == []


def test_verify_loaded_passes_on_the_pinned_image(tmp_path):
    data, iid, cfg = oci_tar()
    run, calls = stub_docker_for(data, image_info(iid))
    out, err = io.StringIO(), io.StringIO()
    rc = ai.main(["verify", "--loaded"], run=run, which=lambda n: DOCKER, out=out, err=err,
                 pins=pin_file(tmp_path, image_id=iid, config_digest=cfg))
    assert rc == 0, err.getvalue()
    assert "passed" in out.getvalue()
    assert calls[0][1:3] == ["image", "inspect"] and calls[1][1] == "save" and calls[1][-1] == iid
    assert not Path(calls[1][calls[1].index("-o") + 1]).exists()


@pytest.mark.parametrize("case", ["config-digest", "amd64-config", "not-present", "amd64-inspect", "other-id"])
def test_verify_loaded_refuses_an_image_that_is_not_the_pin(tmp_path, case):
    data, iid, cfg = oci_tar(arch="amd64" if case == "amd64-config" else "arm64")
    if case == "config-digest":
        cfg = "sha256:" + "ee" * 32
    info = {"not-present": None, "amd64-inspect": image_info(iid, "amd64"),
            "other-id": image_info("sha256:" + "12" * 32)}.get(case, image_info(iid))
    run, calls = stub_docker_for(data, info)
    err = io.StringIO()
    rc = ai.main(["verify", "--loaded"], run=run, which=lambda n: DOCKER, out=io.StringIO(), err=err,
                 pins=pin_file(tmp_path, image_id=iid, config_digest=cfg))
    assert rc == 1, err.getvalue()


def test_every_command_needing_an_unset_pin_refuses_naming_the_field(tmp_path):
    for argv in (["save", "--out", str(tmp_path / "o")], ["verify", "--loaded"]):
        for kw, field in (({"image_id": None}, "image.id"), ({"config_digest": "UNVERIFIED"}, "image.config_digest")):
            calls = []
            err = io.StringIO()
            rc = ai.main(argv, run=lambda a, t, c=calls: c.append(a) or (0, ""), which=lambda n: DOCKER, out=io.StringIO(), err=err,
                         pins=pin_file(tmp_path, **kw))
            assert rc == 1 and field in err.getvalue() and "unset" in err.getvalue(), (argv, err.getvalue())
            assert calls == []


def test_an_unset_pin_refuses_before_docker_is_looked_for(tmp_path):
    calls = []
    err = io.StringIO()
    rc = ai.main(["verify", "--loaded"], out=io.StringIO(), err=err, which=lambda n: calls.append(n) or None,
                 pins=pin_file(tmp_path, image_id=None))
    assert rc == 1 and "image.id" in err.getvalue() and "docker not found" not in err.getvalue(), err.getvalue()
    assert calls == [], calls                                           # the pin refusal came before any docker lookup
    calls = []
    err = io.StringIO()                                                 # the committed pins pass to the docker lookup
    rc = ai.main(["verify", "--loaded"], out=io.StringIO(), err=err, which=lambda n: calls.append(n) or None)
    assert rc == 1 and "docker not found" in err.getvalue() and "unset" not in err.getvalue(), err.getvalue()
    assert calls == ["docker"], calls


def test_check_refuses_an_unknown_top_level_key(tmp_path):
    doc = json.loads(ai.PINS.read_text(encoding="utf-8"))
    doc["extra"] = 1
    p = tmp_path / "pins.json"
    p.write_text(json.dumps(doc), encoding="utf-8")
    assert any("unknown key extra" in x for x in ai.check(pins=p)), ai.check(pins=p)


def test_verify_needs_loaded(tmp_path):
    with pytest.raises(SystemExit) as e:
        ai.main(["verify"], out=io.StringIO(), err=io.StringIO())
    assert e.value.code == 2


@pytest.mark.parametrize("field, value", [
    ("debian__snapshot", "2026-12-01"), ("debian__snapshot", None), ("debian__suite", "Trixie"), ("debian__suite", "bookworm"),
    ("debian__version", "34.0.5 && curl x"), ("debian__version", None), ("user__uid", 0), ("user__uid", "10001"),
    ("user__gid", 0), ("user__home", "/home/adb; rm"), ("user__home", "home/adb"), ("user__name", "root"),
    ("image__tag", "aaos-adb"), ("image__id", "sha256:xyz"), ("image__config_digest", "sha256:" + "AB" * 32),
    ("debian__snapshot", "20261201T000000"), ("debian__version", ""), ("user__uid", 999), ("user__uid", 65534),
    ("user__gid", True), ("user__home", "/home/../etc"), ("user__name", "Adb"), ("image__tag", "sdv-local/aaos-adb"),
])
def test_a_malformed_pin_is_refused_naming_the_field(tmp_path, field, value):
    pins = pin_file(tmp_path, **{field: value})
    name = field.replace("__", ".")
    problems = ai.check(pins=pins)
    assert any(name in p for p in problems), problems
    with pytest.raises(ai.PinError, match=re.escape(name)):
        ai.render(pins=pins) if not field.startswith("image__") else ai.image_pin(pins)


def test_check_refuses_a_recipe_that_differs_from_its_rendering(tmp_path):
    recipe = tmp_path / "adb.Dockerfile"
    recipe.write_text(ai.render().replace("--no-install-recommends ", ""), encoding="utf-8")
    problems = ai.check(recipe=recipe)
    assert problems and "rendering" in problems[0], problems
    err = io.StringIO()
    assert ai.main(["check"], out=io.StringIO(), err=err, recipe=recipe) == 1 and "rendering" in err.getvalue()


def test_check_refuses_an_unknown_key_and_a_missing_one(tmp_path):
    doc = json.loads(ai.PINS.read_text(encoding="utf-8"))
    doc["debian"]["mirror"] = "x"
    del doc["user"]["home"]
    p = tmp_path / "pins.json"
    p.write_text(json.dumps(doc), encoding="utf-8")
    problems = " ".join(ai.check(pins=p))
    assert "debian.mirror" in problems and "user.home" in problems, problems


# --- the Pi 5's adb port at the end -----------------------------------------------------------------------------------

@pytest.fixture
def listener():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen(1)
    yield s
    s.close()


def test_the_port_is_open_when_a_connection_is_taken_and_closed_only_when_it_is_refused(listener, monkeypatch):
    serial = "127.0.0.1:%d" % listener.getsockname()[1]
    assert vo.port_open(serial) is True
    listener.close()
    assert vo.port_open(serial) is False
    for exc in (socket.timeout("timed out"), OSError(113, "No route to host")):
        def no(*_a, exc=exc, **_k):
            raise exc
        monkeypatch.setattr(vo.socket, "create_connection", no)
        assert vo.port_open(serial) is None


@pytest.mark.parametrize("port, words", [(True, "still open: close it"), (False, "is closed"), (None, "not known to be closed")])
def test_the_launchers_last_line_says_whether_the_port_still_answers(tmp_path, port, words):
    rc, docker, err, log, procs = run_ok(tmp_path, port=port)
    assert rc == 0 and words in err and ADDR not in err, err


@pytest.mark.skipif(not UNIX, reason="the serial file's owner and mode")
@pytest.mark.parametrize("port, route, rc, words", [
    (False, WIRED_ANSWER, 0, "PASS: the Pi 5's adb port is closed"),
    (True, WIRED_ANSWER, 1, "NOT: the Pi 5's adb port still takes a connection"),
    (None, WIRED_ANSWER, 1, "NOT: nothing answered"),
    (False, (0, json.dumps([dict(WIRED[0], dev="wlan0")])), 1, "wireless"),
    (False, (2, "RTNETLINK answers: Network is unreachable\n"), 1, "no route"),
])
def test_the_days_end_passes_only_on_a_refused_connection_over_the_switch(tmp_path, port, route, rc, words):
    f = tmp_path / "serial"
    f.write_text(SERIAL + "\n", encoding="utf-8")
    f.chmod(0o600)
    out, asked = io.StringIO(), []

    def probe(serial):
        asked.append(serial)
        return port
    got = pc.main(["--serial-file", str(f)], run=lambda argv, timeout: route, sys_net=fake_net(tmp_path),
                  which=lambda n: IP, probe=probe, out=out)
    assert got == rc and words in out.getvalue() and ADDR not in out.getvalue(), out.getvalue()
    assert asked == ([SERIAL] if route is WIRED_ANSWER else [])
    f.chmod(0o644)
    assert pc.main(["--serial-file", str(f)], run=lambda argv, timeout: route, probe=probe, which=lambda n: IP, out=out) == 1


# --- the README and the package --------------------------------------------------------------------------------------

def readme():
    return (AAOS / "README.md").read_text(encoding="utf-8")


def test_the_readme_holds_the_orin_form_between_the_launcher_and_the_cli():
    lines = readme().split("\n")
    heads = [ln for ln in lines if ln.startswith("#")]
    i = heads.index("### The Orin form")
    assert heads[i - 1] == "## The launcher" and heads[i + 1] == "## The CLI", heads
    start, end = lines.index("### The Orin form"), lines.index("## The CLI")
    flat = " ".join(" ".join(lines[start:end]).split())
    for words in ("python3 sdv/aaos/vhal_orin.py --beside demo|lab --serial HOST:PORT", "sdv-aaos-adb", "`sdv.aaos.adb`",
                  "`ADB_SERVER_SOCKET=localfilesystem:`", "No run on the Orin is shown here", "--pull never", "a tmpfs", "a read-only root",
                  "left running", "the recorder's arm64 pin", "`orin-adb`", "`docker exec -i sdv-aaos-adb adb \"$@\"`",
                  "`ip -j route get`", "wireless", "a gateway", "never over the Wi-Fi",
                  "The CARLA check does not apply", "SDV_CONTAINER_CPUSET",
                  "`adb_image.py save --out DIR`", "`adb_image.py verify --loaded`", "unset", "`sdv-aaos-adb-arm64.tar`", "test_sdv_aaos_orin.py",
                  "any listener on port 5037", "The Orin form has run there, functionally"):
        assert words in flat, words


def test_the_readme_table_rows_for_the_new_files_follow_the_launcher_row():
    lines = readme().split("\n")
    at = next(i for i, ln in enumerate(lines) if ln.startswith("| `vhal_launch.py` |"))
    rows = [ln.split("|")[1].strip() for ln in lines[at + 1:at + 6]]
    assert rows == ["`vhal_orin.py`", "`adb_image.py`", "`adb_image.json`", "`adb.Dockerfile`", "`orin-adb`"], rows


def test_the_readme_limits_bullet_names_the_orin_form():
    flat = " ".join(readme().split())
    part = flat[flat.index("- **Any partition between AAOS and QNX"):]
    part = part[:part.index(" - **", 3)]
    for words in ("on the Orin and the Pi 5 in the Orin form", "no isolation between the sink, adb and the ADAS stack on the Orin",
                  "Root adb from the Orin", "trust statement for the demo"):
        assert words in part, words


def test_the_labels_are_read_as_the_code_holds_them():
    doc = " ".join((vo.__doc__ or "").split())
    lines = readme().split("\n")
    orin = " ".join(" ".join(lines[lines.index("### The Orin form"):lines.index("## The CLI")]).split()).replace("`", "")
    for text in (doc, orin):
        assert "can tell the bridge's sink running" not in text
        for words in ("sdv.aaos.tap=", "has passed its start checks", "sdv.aaos.adb=", "may outlive its sink",
                      "absent when this launch reused a server", "between its start and its ready byte",
                      "a vhal_sink.py process"):
            assert words in text, (words, text[:80])


def test_the_board_days_unverified_reads_are_named():
    doc = " ".join((vo.__doc__ or "").split())
    lines = readme().split("\n")
    orin = " ".join(" ".join(lines[lines.index("### The Orin form"):lines.index("## The CLI")]).split()).replace("`", "")
    for text in (doc, orin):
        for words in ("mDNS", "docker exec", "inside sdv-aaos-adb", "docker logs --tail 20", "lower_*", "brif/*"):
            assert words in text, (words, text[:80])
    assert orin.count("ot checked") >= 2


def test_the_new_files_are_lf_only_and_hold_no_address_of_a_real_network():
    for name in NEW_FILES + ("README.md",):
        raw = (AAOS / name).read_bytes()
        assert b"\r" not in raw, name
        for ip in re.findall(rb"\b(\d{1,3}(?:\.\d{1,3}){3})\b", raw):
            assert ip.startswith((b"192.0.2.", b"127.0.0.", b"0.0.0.0")) or name == "README.md", (name, ip)
    assert b"\r" not in Path(__file__).read_bytes()


def test_no_new_module_shares_a_name_with_cis_mypy_paths():
    lines = TOOLING.read_text(encoding="utf-8").split("\n")
    start = next(i for i, ln in enumerate(lines) if ln.strip().startswith("mypy --no-incremental"))
    words = []
    for ln in lines[start:]:
        words += ln.strip().rstrip("\\").split()
        if not ln.rstrip().endswith("\\"):
            break
    others = set()
    for rel in [w for w in words if w.startswith(("scripts/", "sdv/")) and w != "sdv/aaos"]:
        p = REPO / rel
        others |= {p.stem} if p.suffix == ".py" else {q.stem for q in p.rglob("*.py")}
    assert not {"vhal_orin", "adb_image"} & others and "sdv/aaos" in words
    assert not (AAOS / "build_image.py").exists()


def test_vhal_orin_reuses_the_pc_launchers_checks_by_import():
    src = (AAOS / "vhal_orin.py").read_text(encoding="utf-8")
    for name in ("vl.check_beside", "vl.check_processes", "vl.clear_left_tap", "vl.check_broker_namespace", "vl.tap_argv",
                 "vl.sink_argv", "vl.run_pipe", "vf.form_named", "vf.check_serial"):
        assert name in src, name
    for own in ("def tap_argv", "def run_pipe", "def scan_processes", "COMMON = "):
        assert own not in src, own
