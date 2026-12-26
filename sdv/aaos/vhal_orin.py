"""vhal_orin.py -- the AAOS bridge's launcher on the Orin: the sink beside the Orin's own stack, writing the Pi 5's VHAL (sdv/aaos).

Standard library only; run on the Orin's L4T with its own python3, as the host user (the project's design notes for
the board):

    python3 sdv/aaos/vhal_orin.py --beside demo|lab --serial HOST:PORT [--meta FILE] [--instance K] [--per-tick-shell]
    python3 sdv/aaos/vhal_orin.py --beside demo|lab --serial-file F [...]

--serial-file F, in place of --serial, names a file of the host user's only that holds the HOST:PORT line
(vhal_sink.read_serial_file; a fault of the file refuses, exit 1, before any check, naming no value): the sink is given
the file's path, never the value, so the address is on no command line of this launcher's but the route check's.

The sink and the tap are vhal_launch.py's, unchanged; only where they run and how adb is reached differ. Three pieces:

  1. The adb server: one container of the adb tool image (adb_image.py, adb_image.json) by its pinned ID, the server on
     a socket in the container's own tmpfs and on no TCP port, so that only `docker exec` reaches it:

        docker run -d --pull never --name sdv-aaos-adb --label sdv.aaos.adb=NONCE --network host <the stack's COMMON
            flags> [--cpuset-cpus C] --read-only --user UID:GID --tmpfs HOME:rw,nosuid,nodev,noexec,size=16m,mode=0700,
            uid=UID,gid=GID -e ADB_SERVER_SOCKET=localfilesystem:HOME/server.sock -e ADB_MDNS=0
            --entrypoint adb <adb image ID> nodaemon server

     The line is held by a test, and the pinned image's adb has taken it on the PC (under emulation): the socket is
     there, `docker exec` reaches the server through it, and nothing listens on 5037. `docker exec` hands every client the
     container's environment, so the wrapper names no socket. adb's home is a tmpfs: a fresh key each session, nothing
     kept. If a container named sdv-aaos-adb already runs from the pinned image (another reader of the Pi 5), it is
     reused and left running at the end; the launcher stops only a server it started, found by its own label. The
     server runs without --rm, so that one which ends at once leaves its log: when it does not come up, the last lines
     of `docker logs --tail 20` are printed before
     it is stopped and removed by its ID. ADB_MDNS=0 asks adb for no mDNS; no mDNS socket was seen with it or without.
  2. The tap: vhal_launch.tap_argv's container in the stack's recorder image by its arm64 pin's ID
     (images.json local.kuksa-csv-provider-recorder.arm64.id), on the stack's databroker at 127.0.0.1:55555 (or
     55560 + K with --instance K).
  3. The sink: vhal_sink.py as a host process, the board form, --serial HOST:PORT, --adb the wrapper sdv/aaos/orin-adb
     (`docker exec -i sdv-aaos-adb adb "$@"`). It writes its ready byte on --ready-fd once its start checks have passed;
     only then is the tap started, its stdout an OS pipe into the sink's stdin (vhal_launch.run_pipe). Not checked: when
     the sink kills an adb call it has timed out, it kills the docker exec client; the adb client that one started keeps
     running inside sdv-aaos-adb (with a server this launch started it goes with the container; in a reused one such
     clients add up).

NONCE is a random hexadecimal word drawn for each launch (vhal_launch.new_nonce). How another reader (ota-lite) may read
the labels: sdv.aaos.tap=NONCE on the tap's container means a sink of this launcher has passed its start checks and is
being fed; sdv.aaos.adb=NONCE marks an adb server some launch started, which may outlive its sink (a launcher killed
hard leaves it running, and a later launch reuses it), and is absent when this launch reused a server. Neither label
shows a sink between its start and its ready byte when the server was reused, so no labelled container does not mean the
sink is idle: a reader that needs it idle must also look for a vhal_sink.py process.

THE CHECKS, each before anything starts (no container, no process), in this order: the board form complete
(vhal_form.form_named; a value unset refuses, exit 1) and the serial one it takes (an IPv4 HOST:PORT; else a usage error,
exit 2); Linux on aarch64; --beside demo or lab; not root; docker and ip on PATH; the wrapper executable;
SDV_CONTAINER_CPUSET, when set, by the stack's own rule (stack.container_cpuset); the adb image's pin set and in its form
(adb_image.image_pin, naming each field unset); a process of a run the rule names (vhal_launch.check_processes: step3.py,
stack.py exit-test, an argument --record, qemu-system-*); a container already named sdv-aaos-tap, but for one whose own
launcher has provably ended, which is removed (vhal_launch.clear_left_tap); the databroker outside
the host's namespace; the recorder's arm64 pin and the adb image, each present by its ID as linux/arm64; a container
named sdv-aaos-adb that is not running, not from the pinned image or without its socket; anything listening on port
5037, at any address (another adb server, or one of the earlier form); and the route: `ip -j route get` for the
serial's address must answer one unicast route, on-link (no gateway and no via), through an interface that
/sys/class/net knows, that is not wireless (no `wireless` or `phy80211` there) and that stands on no wireless
interface (its lower_* and brif/* entries followed down, at most STACK_DEPTH levels), so the Pi 5's root adb never
goes over the Wi-Fi. A docker query that fails or times out during the checks refuses.
The CARLA check (a CARLA server on Windows) does not apply on the Orin and is not made.
The checks are made once, at the start; a run started later is not seen.

THE START. The server (unless one was found), then a wait of at most SERVER_WAIT_S for it: its container running by its
label and its socket there (`docker exec ID test -S`). A listener on port 5037 in /proc/net/tcp or tcp6, at any address,
refuses (a server it started is stopped). Then the sink and, after its ready byte, the tap, as vhal_launch.py runs them. A server
that does not come up, or a stop signal before the sink starts, starts no sink: the launcher looks at its stop signals
once more at the sink's start, so one that comes before vhal_launch.run_pipe takes the signals is not lost.

THE END. SIGTERM, SIGINT and SIGHUP are passed on to the sink and the tap as on the PC (vhal_launch.run_pipe: the tap
stopped and its container removed by its label). Then the server, only if this launch started it: stopped and removed by
its ID, found by its label, never by its name. Exit status: the sink's (or run_pipe's); 1 on a refusal; 2 on a usage
error. The Pi 5's adb network port is the runbook's to close. Once the sink has ended the launcher opens one connection
to that port and says which it is: closed (the connection was refused), still open, or not known (no answer in PORT_S).
The exit status does not depend on it, as the port stays open between two runs of a day; the day's end is checked by
port_closed.py, which fails unless the connection is refused.

The tests do not demonstrate: anything on the Orin or the Pi 5 (they run on a stub docker and stub ip, a fake /proc and
/sys/class/net, and fake processes); that Docker accepts the server's line; that the image's adb takes the server's
argv; that the route check sees every way a packet may leave (it reads the kernel's one answer, once); any timing.
"""
from __future__ import annotations

import argparse
import ipaddress
import json
import os
import platform
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, IO, List, Optional, Sequence, Tuple

sys.dont_write_bytecode = True     # no __pycache__ beside the modules it imports
import vhal_form as vf  # noqa: E402
import vhal_launch as vl  # noqa: E402
import vhal_sink as vs  # noqa: E402
import adb_image as ai  # noqa: E402

HERE = Path(__file__).resolve().parent
WRAPPER = HERE / "orin-adb"
ADB_NAME = "sdv-aaos-adb"
ADB_LABEL = "sdv.aaos.adb"
ADB_PORT = 5037
SERVER_ARGS = ["-L", "tcp:localhost:5037", "nodaemon", "server"]   # server_argv's; private_argv takes the port away
SERVER_SOCKET = "server.sock"       # in adb's home, the container's own tmpfs
TMPFS_SIZE = "16m"                  # design: adb's home, its key and its state only
PLATFORM = "linux/arm64"
ARCHES = ("aarch64", "arm64")
INSPECT_FMT = "{{.Id}} {{.Os}}/{{.Architecture}}"
CPUSET_ENV = "SDV_CONTAINER_CPUSET"   # the stack's (stack.py CPUSET_ENV)
SERVER_WAIT_S = 10.0                # design: the adb server's start, before the launch gives up on it
POLL_S = 0.25                       # design: the wait's poll
STACK_DEPTH = 8                     # design: how far down stacked interfaces (lower_*, brif/*) are followed
PORT_S = 3.0                        # design: the connection that reads whether the Pi 5's adb port still answers
LOG_TAIL = 20                       # design: the lines of a server's log printed when it does not come up
DEV_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._@:-]{0,14}\Z")
LISTEN = "0A"                       # /proc/net/tcp's state for LISTEN

LaunchRefused = vl.LaunchRefused


# --- the lines -------------------------------------------------------------------------------------------------------

def server_argv(docker: str, image_id: str, nonce: str, uid: int, gid: int, home: str, cpuset: Optional[str] = None) -> List[str]:
    """The adb server's docker run line but for its socket: private_argv makes the line that runs. The two are apart so that
    this one stays equal to sdvcpp's library port (vhal::server_argv), whose change would move every C++ target's pins."""
    if not vl.NONCE_RE.match(nonce):
        raise ValueError("a nonce is 16 hexadecimal digits")
    if not isinstance(image_id, str) or not vl.IMAGE_ID_RE.match(image_id):
        raise ValueError("the adb image runs by its pinned ID, sha256:<64 hex>, never by a tag")
    if uid <= 0 or gid <= 0:
        raise ValueError("the adb server never runs as root")
    tmpfs = "%s:rw,nosuid,nodev,noexec,size=%s,mode=0700,uid=%d,gid=%d" % (home, TMPFS_SIZE, uid, gid)
    return ([docker, "run", "-d", "--pull", "never", "--name", ADB_NAME, "--label", "%s=%s" % (ADB_LABEL, nonce),
             "--network", "host"]
            + vl.COMMON + (["--cpuset-cpus", cpuset] if cpuset else [])
            + ["--read-only", "--user", "%d:%d" % (uid, gid), "--tmpfs", tmpfs, "--entrypoint", "adb", image_id]
            + SERVER_ARGS)


def private_argv(line: List[str], home: str) -> List[str]:
    """server_argv's line with the server on a socket in adb's home, on no TCP port, and mDNS off: the line that runs."""
    if line[-len(SERVER_ARGS):] != SERVER_ARGS:
        raise ValueError("the line is not server_argv's")
    at = line.index("--entrypoint")
    return (line[:at] + ["-e", "ADB_SERVER_SOCKET=localfilesystem:%s/%s" % (home, SERVER_SOCKET), "-e", "ADB_MDNS=0"]
            + line[at:-len(SERVER_ARGS)] + ["nodaemon", "server"])


def with_cpuset(argv: List[str], cpuset: Optional[str]) -> List[str]:
    """argv with --cpuset-cpus C right after the stack's common flags, as the stack puts it; argv itself without one."""
    if not cpuset:
        return list(argv)
    n = len(vl.COMMON)
    for i in range(len(argv) - n + 1):
        if argv[i:i + n] == vl.COMMON:
            return argv[:i + n] + ["--cpuset-cpus", cpuset] + argv[i + n:]
    raise ValueError("the line holds no common flags")


def recorder_arm64_id(images: Path = vl.IMAGES) -> str:
    """images.json local.kuksa-csv-provider-recorder.arm64.id: the tap's image on the Orin."""
    try:
        iid = json.loads(Path(images).read_bytes())["local"][vl.RECORDER]["arm64"]["id"]
    except (OSError, ValueError, KeyError, TypeError):
        iid = None
    if not isinstance(iid, str) or not vl.IMAGE_ID_RE.match(iid):
        raise LaunchRefused("images.json names no arm64 pin, sha256:<64 hex>, for the recorder image %s" % vl.RECORDER)
    return iid


# --- the checks ------------------------------------------------------------------------------------------------------

def container_cpuset() -> Optional[str]:
    """SDV_CONTAINER_CPUSET by the stack's own rule (stack.container_cpuset), or None when it is not set."""
    if os.environ.get(CPUSET_ENV) is None:
        return None
    stack_dir = str(vl.REPO / "sdv" / "stack")
    if stack_dir not in sys.path:
        sys.path.insert(0, stack_dir)
    import stack
    try:
        return stack.container_cpuset("orin")
    except stack.StackError as exc:
        raise LaunchRefused(str(exc)) from None


def check_image(run: vl.Runner, docker: str, image_id: str, what: str) -> None:
    """The image present by that ID as linux/arm64; LaunchRefused naming what it is else. Nothing is pulled or built."""
    rc, text = run([docker, "image", "inspect", "-f", INSPECT_FMT, image_id], vl.QUERY_S)
    words = text.split()
    if rc != 0 or words != [image_id, PLATFORM]:
        raise LaunchRefused("%s is not here by its pinned ID %s as %s (%s): it is loaded from the deploy set; the launcher "
                            "pulls and builds nothing" % (what, image_id[:19], PLATFORM, vl._printable(" ".join(words))))


def find_server(run: vl.Runner, docker: str) -> Optional[Tuple[str, str, str]]:
    """(ID, state, image ID) of a container named sdv-aaos-adb, or None."""
    rc, text = run([docker, "ps", "-a", "--no-trunc", "--filter", "name=" + ADB_NAME, "--format", "{{.ID}} {{.Names}} {{.State}}"],
                   vl.QUERY_S)
    if rc != 0:
        raise LaunchRefused("docker ps failed (%s)" % vl._printable(" ".join(text.split())))
    for line in text.splitlines():
        parts = line.split()
        if len(parts) == 3 and parts[1] == ADB_NAME and vl.CONTAINER_ID_RE.match(parts[0]):
            rc, image = run([docker, "container", "inspect", "-f", "{{.Image}}", parts[0]], vl.QUERY_S)
            return parts[0], parts[2], image.strip() if rc == 0 else ""
    return None


def labelled(run: vl.Runner, docker: str, nonce: str, running: bool = False) -> List[str]:
    """The IDs of the containers carrying this launch's adb label (running ones only with running)."""
    argv = [docker, "ps"] + ([] if running else ["-a"]) + ["-q", "--no-trunc", "--filter", "label=%s=%s" % (ADB_LABEL, nonce)]
    if running:
        argv += ["--filter", "status=running"]
    rc, text = run(argv, vl.QUERY_S)
    if rc != 0:
        raise LaunchRefused("docker ps failed (%s)" % vl._printable(" ".join(text.split())))
    return [w for w in text.split() if vl.CONTAINER_ID_RE.match(w)]


def _address(hexaddr: str) -> Any:
    raw = bytes.fromhex(hexaddr)
    if len(raw) == 4:
        return ipaddress.IPv4Address(raw[::-1])
    if len(raw) == 16:
        return ipaddress.IPv6Address(b"".join(raw[i:i + 4][::-1] for i in range(0, 16, 4)))
    raise ValueError(hexaddr)


def _loopback(a: Any) -> bool:
    mapped = getattr(a, "ipv4_mapped", None)
    return bool(a.is_loopback or (mapped is not None and mapped.is_loopback))


def listeners(proc_root: Any, port: int) -> List[Tuple[str, bool]]:
    """(address, loopback?) of each TCP listener on port in proc_root's net/tcp and net/tcp6, in file order; a file
    that cannot be read, or a line that does not parse, gives nothing."""
    found = []
    for name in ("tcp", "tcp6"):
        try:
            text = (Path(proc_root) / "net" / name).read_text(encoding="ascii", errors="replace")
        except OSError:
            continue
        for line in text.splitlines()[1:]:
            fields = line.split()
            if len(fields) < 4 or fields[3] != LISTEN:
                continue
            try:
                host, p = fields[1].rsplit(":", 1)
                if int(p, 16) != port:
                    continue
                a = _address(host)
            except ValueError:
                continue
            found.append((str(a), _loopback(a)))
    return found


def route_device(run: vl.Runner, ip: str, addr: str, sys_net: Any) -> str:
    """The interface `ip -j route get ADDR` names for the Pi 5's address: one unicast route, on-link, through an
    interface /sys/class/net knows and that is not wireless; LaunchRefused naming why else. The address is never echoed."""
    try:
        rc, text = run([ip, "-j", "route", "get", addr], vl.QUERY_S)
    except (OSError, subprocess.SubprocessError) as exc:
        raise LaunchRefused("ip route get failed (%s): the route to the Pi 5 cannot be checked" % exc.__class__.__name__) from None
    if rc != 0:
        raise LaunchRefused("no route to the Pi 5's address (ip exited %d): it is reached over the boards' switch only" % rc)
    try:
        doc = json.loads(text)
    except ValueError:
        doc = None
    if not (isinstance(doc, list) and len(doc) == 1 and isinstance(doc[0], dict)):
        raise LaunchRefused("ip route get's answer for the Pi 5's address is not understood: the route cannot be checked")
    entry: Dict[str, Any] = doc[0]
    if entry.get("type", "unicast") != "unicast":
        raise LaunchRefused("the route to the Pi 5's address is not a unicast route (%s)" % vl._printable(str(entry.get("type"))))
    if "gateway" in entry or "via" in entry:
        raise LaunchRefused("the route to the Pi 5's address goes through a gateway: the Pi 5 must be on-link, on the boards' "
                            "switch, which has no uplink")
    dev = entry.get("dev")
    if not isinstance(dev, str) or not DEV_RE.match(dev):
        raise LaunchRefused("ip route get's answer for the Pi 5's address names an interface that is not understood")
    if not (Path(sys_net) / dev).exists():
        raise LaunchRefused("the route to the Pi 5 leaves through %s, but /sys/class/net has no such interface" % dev)
    todo, seen = [(dev, 0)], set()
    while todo:
        name, depth = todo.pop()
        if name in seen:
            continue
        seen.add(name)
        node = Path(sys_net) / name
        if not (DEV_RE.match(name) and node.exists()):
            raise LaunchRefused("the route to the Pi 5 leaves through %s, which stands on an interface that /sys/class/net "
                                "does not know" % dev)
        if (node / "wireless").exists() or (node / "phy80211").exists():
            raise LaunchRefused("the route to the Pi 5 leaves through %s, %s: the Pi 5's root adb never goes over the Wi-Fi, "
                                "only over the boards' switch"
                                % (dev, "a wireless interface" if name == dev else "which stands on a wireless interface"))
        below = below_of(node)
        if below and depth >= STACK_DEPTH:
            raise LaunchRefused("the route to the Pi 5 leaves through %s, stacked more than %d levels deep: it cannot be checked"
                                % (dev, STACK_DEPTH))
        todo += [(b, depth + 1) for b in below]
    return dev


def below_of(node: Path) -> List[str]:
    """The interfaces node stands on: its lower_* links (VLAN, macvlan, bond) and its bridge ports (brif/*)."""
    names = [p.name[len("lower_"):] for p in node.glob("lower_*")]
    if (node / "brif").is_dir():
        names += [p.name for p in (node / "brif").iterdir()]
    return sorted(set(names))


# --- the Pi 5's adb port ---------------------------------------------------------------------------------------------

def port_open(serial: str) -> Optional[bool]:
    """Whether the serial's TCP port takes a connection: True when it does, False only when it is refused, None when
    neither was read (no answer in PORT_S, no route). The connection is closed at once and nothing is sent on it."""
    host, port = serial.rsplit(":", 1)
    try:
        socket.create_connection((host, int(port)), timeout=PORT_S).close()
    except ConnectionRefusedError:
        return False
    except OSError:
        return None
    return True


PORT_WORDS = {True: "still open: close it before the day ends, then run port_closed.py",
              False: "closed (a connection to it was refused)",
              None: "not known to be closed (no answer): run port_closed.py at the day's end"}


# --- the server ------------------------------------------------------------------------------------------------------

def check_no_listener(proc_root: Any) -> None:
    """LaunchRefused when anything listens on 5037: every process of the host's network namespace could use that server."""
    found = listeners(proc_root, ADB_PORT)
    if found:
        raise LaunchRefused("something listens on port %d (%s): the adb server listens on no TCP port, stop that one first"
                            % (ADB_PORT, ", ".join(sorted({"loopback" if lo else a if a in ("0.0.0.0", "::") else
                                                           "an address of this host" for a, lo in found}))))


def socket_there(run: vl.Runner, docker: str, cid: str, home: str) -> bool:
    """Whether the container's adb server has its socket. adb itself is not asked: it would start a second server."""
    return run([docker, "exec", cid, "test", "-S", "%s/%s" % (home, SERVER_SOCKET)], vl.QUERY_S)[0] == 0


def wait_server(run: vl.Runner, docker: str, nonce: str, home: str, proc_root: Any, stopping: List[int],
                sleep: Callable[[float], None], clock: Callable[[], float]) -> None:
    """Until the server this launch started is running by its label with its socket there, and nothing listens on 5037."""
    deadline = clock() + SERVER_WAIT_S
    while True:
        up = labelled(run, docker, nonce, running=True)
        check_no_listener(proc_root)
        if up and socket_there(run, docker, up[0], home):
            return
        if stopping:
            raise LaunchRefused("a stop signal came while the adb server came up: no sink started")
        if clock() >= deadline:
            raise LaunchRefused("the adb server did not come up within %g s (its container running, its "
                                "socket there)" % SERVER_WAIT_S)
        sleep(POLL_S)


def server_log(run: vl.Runner, docker: str, nonce: str, err: IO[str]) -> None:
    """Print the last lines of the log of the server this launch started, before it is removed: why it ended, if it did."""
    try:
        for cid in labelled(run, docker, nonce)[:1]:
            _rc, text = run([docker, "logs", "--tail", str(LOG_TAIL), cid], vl.QUERY_S)
            lines = text.splitlines()[-LOG_TAIL:]
            print("vhal_orin: the adb server's log (%s, its last %d lines):" % (cid[:12], len(lines)), file=err, flush=True)
            for ln in lines:
                print("  " + vl._printable(ln), file=err, flush=True)
    except (LaunchRefused, OSError, subprocess.SubprocessError) as exc:
        print("vhal_orin: could not read the adb server's log (%s)" % exc.__class__.__name__, file=err, flush=True)


def stop_server(run: vl.Runner, docker: str, nonce: str, err: IO[str]) -> None:
    """Stop and remove the server this launch started: by its ID, found by its label, never by its name."""
    try:
        for cid in labelled(run, docker, nonce):
            print("vhal_orin: stopping the adb server this launch started (%s)" % cid[:12], file=err, flush=True)
            run([docker, "stop", "-t", str(vl.DOCKER_STOP_S), cid], vl.QUERY_S + vl.DOCKER_STOP_S)
            run([docker, "rm", "-f", cid], vl.QUERY_S)
    except (LaunchRefused, OSError, subprocess.SubprocessError) as exc:
        print("vhal_orin: could not check for the adb server this launch started: %s" % exc, file=err, flush=True)


# --- the run ---------------------------------------------------------------------------------------------------------

def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="vhal_orin.py", description="The AAOS bridge's launcher on the Orin (sdv/aaos).")
    ap.add_argument("--beside", required=True, help="what the bridge runs beside: demo or lab (%s)" % vl.RULE)
    who = ap.add_mutually_exclusive_group(required=True)
    who.add_argument("--serial", help="the Pi 5's adb address, HOST:PORT at an IPv4 address (the board form)")
    who.add_argument("--serial-file", metavar="F", help="a file of this user's only holding that address, one line")
    ap.add_argument("--meta", default=None, help="the board build's types-meta JSON, handed to the sink")
    ap.add_argument("--instance", type=int, default=None, help="a fleet instance's databroker (port %d + K)" % vl.FLEET_BROKER_PORT_BASE)
    ap.add_argument("--per-tick-shell", action="store_true", help="the sink's per-tick adb shell")
    return ap


def main(argv: Optional[Sequence[str]] = None, run: Optional[vl.Runner] = None, popen: Optional[Callable[..., Any]] = None,
         proc_root: Any = "/proc", sys_net: Any = "/sys/class/net", system: Callable[[], str] = platform.system,
         machine: Callable[[], str] = platform.machine, ids: Optional[Callable[[], Tuple[int, int]]] = None,
         which: Callable[[str], Optional[str]] = shutil.which, err: Optional[IO[str]] = None, install_signals: bool = True,
         nonce: Callable[[], str] = vl.new_nonce, sleep: Callable[[float], None] = time.sleep,
         clock: Callable[[], float] = time.monotonic, pins: Path = ai.PINS, wrapper: Path = WRAPPER,
         probe: Callable[[str], Optional[bool]] = port_open) -> int:
    ap = parser()
    args = ap.parse_args(argv)
    if args.instance is not None and args.instance < 0:
        ap.error("--instance K: a fleet instance is 0 or more")
    serial = ""
    if args.serial_file is None:
        try:
            _form, serial = vf.resolve("board", args.serial, "")
        except vf.FormRefused as exc:
            ap.error(str(exc))
    err = err if err is not None else sys.stderr
    run = run or vl._run
    spawn: Callable[..., Any] = popen or subprocess.Popen
    try:
        form = vf.form_named("board")
        if args.serial_file is not None:
            serial = vs.read_serial_file(args.serial_file)
        vf.check_serial(form, serial)
    except vf.FormRefused as exc:
        print("vhal_orin: refused: %s" % exc, file=err, flush=True)
        return 1
    try:
        if system() != "Linux" or machine() not in ARCHES:
            raise LaunchRefused("run it on the Orin: Linux on aarch64 (here %s on %s)" % (vl._printable(system()), vl._printable(machine())))
        vl.check_beside(args.beside)
        uid, gid = ids() if ids is not None else (os.getuid(), os.getgid())
        if uid == 0:
            raise LaunchRefused("run it as the host user, never root: the tap runs as the host user")
        docker = which("docker")
        if docker is None:
            raise LaunchRefused("docker not found on PATH")
        ip = which("ip")
        if ip is None:
            raise LaunchRefused("ip not found on PATH: the route to the Pi 5 cannot be checked")
        if not (Path(wrapper).is_file() and os.access(str(wrapper), os.X_OK)):
            raise LaunchRefused("the adb wrapper %s is not executable (its mode in the tree is 100755)" % Path(wrapper).name)
        cpuset = container_cpuset()
        try:
            adb_pin = ai.image_pin(pins)
            adb_uid, adb_gid, adb_home = ai.user(pins)
        except ai.PinError as exc:
            raise LaunchRefused("the adb image: %s" % exc) from None
        rec_id = recorder_arm64_id()
        vl.check_processes(proc_root)
        vl.clear_left_tap(run, docker, proc_root, err)
        vl.check_broker_namespace(run, docker, args.instance)
        check_image(run, docker, rec_id, "the recorder image (its arm64 pin)")
        check_image(run, docker, adb_pin["id"], "the adb image")
        found = find_server(run, docker)
        check_no_listener(proc_root)
        if found is not None:
            cid, state, image = found
            if state != "running":
                raise LaunchRefused("a container named %s is there but not running (%s): remove it first"
                                    % (ADB_NAME, vl._printable(state)))
            if image != adb_pin["id"]:
                raise LaunchRefused("the adb server %s found running is not the pinned adb image (%s)"
                                    % (cid[:12], vl._printable(image[:19])))
            if not socket_there(run, docker, cid, adb_home):
                raise LaunchRefused("the adb server %s found running has no socket of its own: remove it first" % cid[:12])
        route_device(run, ip, serial.rsplit(":", 1)[0], sys_net)
        auth = vl.vss_auth_dir()
    except LaunchRefused as exc:
        print("vhal_orin: refused: %s" % exc, file=err, flush=True)
        return 1
    except (OSError, subprocess.SubprocessError) as exc:
        print("vhal_orin: refused: a query failed (%s): nothing started" % exc.__class__.__name__, file=err, flush=True)
        return 1
    word = nonce()
    server = private_argv(server_argv(docker, adb_pin["id"], word, adb_uid, adb_gid, adb_home, cpuset), adb_home)
    tap = with_cpuset(vl.tap_argv(docker, rec_id, uid, gid, vl.broker_port(args.instance), str(vl.TAP_FILE), word,
                                   auth, vl.launcher_word(proc_root)), cpuset)
    sink = vl.sink_argv(sys.executable, str(vl.SINK_FILE), args.serial_file if args.serial_file is not None else serial,
                        str(wrapper), args.meta, args.per_tick_shell, "board")
    if args.serial_file is not None:
        sink[sink.index("--serial")] = "--serial-file"     # vhal_launch's line, the path in the value's place
    stopping: List[int] = []
    old: Dict[int, Any] = {}
    if install_signals:
        for s in vl.FORWARDED:
            old[s] = signal.signal(s, lambda n, _f: stopping.append(n))
    started_server = found is None

    def guarded(a: List[str], **kw: Any) -> Any:
        """popen, but nothing starts once a stop signal has come to this launcher's own handlers."""
        if stopping:
            raise LaunchRefused("a stop signal came before the sink started")
        return spawn(a, **kw)
    try:
        try:
            if started_server:
                rc, text = run(server, vl.QUERY_S)
                if rc != 0:
                    raise LaunchRefused("the adb server did not start: docker run exited %d (%s)"
                                        % (rc, vl._printable(" ".join(text.split()))))
                try:
                    wait_server(run, docker, word, adb_home, proc_root, stopping, sleep, clock)
                except LaunchRefused:
                    if not stopping:
                        server_log(run, docker, word, err)
                    raise
            else:
                assert found is not None
                print("vhal_orin: reusing the adb server %s found running; it is left running at the end" % found[0][:12],
                      file=err, flush=True)
        except LaunchRefused as exc:
            print("vhal_orin: refused: %s" % exc, file=err, flush=True)
            return 1
        except (OSError, subprocess.SubprocessError) as exc:
            print("vhal_orin: refused: the adb server's start failed (%s)" % exc.__class__.__name__, file=err, flush=True)
            return 1
        try:
            rc = vl.run_pipe(tap, sink, guarded, run, docker, word, install_signals, err)
            print("vhal_orin: the Pi 5's adb port is %s" % PORT_WORDS[probe(serial)], file=err, flush=True)
            return rc
        except LaunchRefused as exc:
            print("vhal_orin: refused: %s" % exc, file=err, flush=True)
            return 1
    finally:
        if started_server:
            stop_server(run, docker, word, err)
        for s, h in old.items():
            signal.signal(s, h)


if __name__ == "__main__":
    sys.exit(main())
