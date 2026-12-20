#!/usr/bin/env python3
"""follow10.py -- the passive take on CARLA 1.0: follow the ego while the project client ticks (sdv/carla10).

SDV Phase 9's CARLA 1.0 switch (the switch's specification, its 5.3 and 2.3; the project's local design notes,
not in this tree). follow010.py's take, written anew for 1.0: sdv/carla's files stay as they are. It runs in a container of
the client image (images.json's carla10client, by ID) on WSL with --network host, as `python3` under build_image.py's
LAUNCH_ENV (the venv's carla 1.0 first), with the export's tree mounted read-only and the take root bound at TAKE_ROOT; it
reaches the 1.0 server on WSL's loopback, 127.0.0.1, only, and no Windows firewall check runs: no Windows client exists on
this path. Standard library and the tree's take modules only (sendpolicy, worldtie, frameset, vssframe), and `carla` imported
inside main, so the tests import this module without it.

    usage: follow10.py take --name N [--host H] [--max-frames N]

PASSIVE: the follower changes nothing in the world. It never makes a call of FORBIDDEN: follow010.py's eight, then the calls
1.0's project client makes to change the world, which a follower never makes either. The project client owns the world's
settings, its ticking, the map, the ego, its sensors, its teleport and its control. It reads get_physics_control() once, at
attach. At attach, after the settings and before its first actor read, it waits for one tick, world.wait_for_tick(
CLIENT_TIMEOUT_S), a read that never advances the world, and uses that tick's snapshot for nothing but its arrival: a client's
actor list is the last world snapshot it has received, and a client new to a synchronous world may hold none yet (INFERRED,
as follow010.py says). It follows every frame through world.on_tick(), registered after that wait (a passive 1.0 client saw
every frame the ticking client ticked so, in the switch's probes); the client's timeout is set explicitly (CLIENT_TIMEOUT_S),
and the one call with a timeout of its own, that wait, is given the same.

REFUSED BEFORE CONNECTING (exit 2, nothing written): a name that is not <yyyymmdd>-carla10-<n>[suffix] (n a decimal with no
leading zero; the suffix and the whole name as follow010.py's rule; a calendar date), a pattern follow010.py's and Phase 7's
NAME_RE cannot match, nor this one theirs, so a take is never read as another release's; a host other than 127.0.0.1; a host
that is not Linux (the listener read is /proc's); a take root that is not an existing, writable directory (a root the run did
not bind would hold the take in the container's own file system, lost at its removal); a take directory under it that exists
or lies inside a git work tree as the container sees it; no generated contract; a carla module that cannot be imported.
REFUSED AFTER CONNECTING (the take is written, marked refused with its reason, and nothing is made from it; exit 1): client
and server not both 1.0; no tick within CLIENT_TIMEOUT_S of the wait at attach (the project client is not ticking); not
exactly one actor whose role_name is ROLE_NAME; that actor not BLUEPRINT; the world not synchronous, or fixed_delta_seconds
not CARLA_STEP_MS / 1000, at attach, at any re-read (every REREAD_FRAMES frames) or at the end (once more after the last
frame; the settings are read, never applied), but for the project client's TEARDOWN after its last tick (THE END); the
vehicle's steering curve, read whole, not FLAT_CURVE (1.0's read has no class-default prefix: a passive 1.0 client read the
flat curve whole in the switch's probes); a frame whose number is not the previous one's plus one, or that is not one step of
simulation (step_problem, follow010.py's rule); a frame after a read in TEARDOWN (THE END); a frame whose control
reads a throttle, a brake or a gear that is not zero (ZERO_CONTROL: under the native interface's acceleration control a
passive 1.0 client reads each as zero, and only steer carries anything, so a non-zero one is a control another client
applied); a listening socket of this process at the start or the end, or a read of them that fails (own_listeners, from the
container's own /proc: every socket inode of /proc/self/fd matched against the rows of /proc/self/net/tcp and tcp6 in state
LISTEN_STATE; each table must read and every row must parse, so a failed read is never "none"). The substep is recorded,
never refused. The map is recorded.

THE TAKE (TAKE_ROOT/<name>/, a new directory: follow010.py's shape): steps.jsonl, one compact object per frame the project
client ticked, with STEP_KEYS -- follow010.py's, and the ego's transform: i, frame, elapsed_s, t_vals_ns and t_cur_ns (as
follow010.py's: the follower's clock at the read, and when the step becomes current by the send policy), seg "passive";
transform, v, a, fwd and w from the ego's ActorSnapshot in that tick's own snapshot, so that each is that frame's whenever the
callback runs: transform as x, y, z, roll, pitch, yaw (metres and degrees, CARLA's frame), so that a re-render places the ego
where it was, fwd its forward vector, v, a, w raw (CARLA's axes and units); gear and the control (steer,
throttle, brake, reverse) from the ego's get_control() in the callback, since a snapshot holds no control; script.jsonl,
empty; capture.json (CAPTURE_KEYS), written at the end, also after a refusal or a failure; take.sha256, the three files in
sha256sum form, written last. capture.json holds follow010.py's record but its firewall line: the versions, the map, the
blueprint, the role name and the ego's id, world_settings (worldtie.READ_BACK as read, at attach, at each re-read and at the
end, each with the frame it followed and the form it held in, held: "tie", "teardown", or null on the read that refused the
take), physics_read (each wheel's max_steer_angle and the steering curve as read), tm and camera null, the listener reads, the
clock, sendpolicy's summary, how the take ended (end), this file's sha256, completed, refused, errors.

THE END (ENDS): the ego gone from a tick's snapshot, no frame for IDLE_TIMEOUT_S, or --max-frames frames: each ends a
completed take once the world settings read at the end hold. The project client's end destroys the ego and what rides on it,
ticks once and puts the world back to asynchronous mode with no fixed step (TEARDOWN: synchronous_mode False and
fixed_delta_seconds None; client10.py's teardown), so a read made after its last tick may land before or
after that change. A re-read or the end read therefore holds as the tie or in TEARDOWN, and one in TEARDOWN holds only when no
frame the ego is in follows it and the take ends ego-gone: a frame after it refuses the take, and so does an idle or a
max-frames end whose end read is TEARDOWN. A completed 1.0 take thus ends ego-gone with its end read the tie or TEARDOWN, or
idle or max-frames with its end read the tie. A Ctrl-C ends it with 130, and a SIGTERM, docker stop's signal, with 143: main
holds a handler for the run that raises Terminated, which the Ctrl-C path catches, and ignores a second SIGTERM once the
first has come, and any SIGTERM once the end listener read is done or skipped (a take that never read the versions), so none
cuts the record's writes short. Neither take is completed, and the record and its sums are still written. No frame through
on_tick() within IDLE_TIMEOUT_S of attaching is an error, and no tick at all is refused at the wait. The cleanup removes the
tick callback, and that is all.

DOES NOT SHOW: vehicle dynamics, that Autoware drives the taxi, or any timing: the clock stamps the frames as the follower saw
them and the send policy schedules them, nothing more. Nor that the control stays zero for a passive client while Autoware
drives: the rule rests on the probes, a passive client's read with no Autoware running and the ticking clients' records while
Autoware drove. The control is the ego's read in the callback, so a callback that runs after the client's state moved on
records a later control under its frame. Nor that a world which leaves the tie and comes back between two reads is seen. Nor
what the server does with its settings after the project client's end beyond TEARDOWN: the stand-in models client10.py's order
as its source reads. After an ego-gone end, a read in TEARDOWN no longer shows that the world stayed
synchronous after the last read that held as the tie: the frames since are held to one step each (step_problem) and to the zero
control only, so a world made asynchronous at the same step in that span is not seen. A SIGTERM is handled between the client's
calls, so one that lands inside a blocking call takes effect when the call returns; that a container's PID 1 gets docker
stop's SIGTERM is not shown. A SIGTERM that lands in the cleanup's calls ahead of the end listener read is not caught, and
that take has no record. The work tree check sees the container's mounts only: the run binds a take root outside every work
tree. The listener read was run on stand-ins of /proc and on a test process's own /proc. No take is encoded here.
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import importlib
import ipaddress
import json
import os
import re
import signal
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
for _d in (str(REPO / "sdv" / "carla"), str(REPO / "sdv" / "frame")):
    if _d not in sys.path:
        sys.path.insert(0, _d)
import frameset  # noqa: E402
import sendpolicy  # noqa: E402
import vssframe  # noqa: E402
import worldtie  # noqa: E402

TAKE_ROOT = Path("/sdv-takes")         # inside the container: the run binds a WSL directory outside every work tree here
HOST = "127.0.0.1"                     # WSL's loopback: the server and every client share WSL's network (--network host)
PORT = 2000
VERSION = "1.0"                        # client and server (the client image's wheel; the server image's release)
MAP = "Carla/Maps/Town10HD_Opt"        # the level a passive 1.0 client read on the switch's probes (recorded, not refused)
BLUEPRINT = "vehicle.taxi.ford"        # the ego (D18: the taxi with no shim)
ROLE_NAME = "ego"                      # the project client's ego, not the bridge's ego_vehicle
MODE = "passive"
SEG = "passive"
FORMAT = 1
# Design values, each with its reason (follow010.py's, kept).
CLIENT_TIMEOUT_S = 20.0     # follow010.py's and the probes' passive client's; the follower calls no load_world
IDLE_TIMEOUT_S = 10.0       # no frame for this long ends the take: far past one step under load
POLL_S = 0.01               # how often the main thread drains what the tick callback read: a fifth of the step
REREAD_FRAMES = 200         # the world settings are read again after every this many frames: ten seconds of simulation
NAME_RE = re.compile(r"(\d{8})-carla10-(0|[1-9]\d*)([a-z][a-z0-9]{0,7})?")
NAME_PATTERN = re.compile(r"[a-z0-9][a-z0-9-]{0,47}")
STEP_KEYS = ("i", "frame", "elapsed_s", "t_vals_ns", "t_cur_ns", "seg", "gear", "v", "a", "fwd", "w", "steer", "throttle",
             "brake", "reverse", "transform")
TAKE_FILES = ("steps.jsonl", "script.jsonl", "capture.json")
CAPTURE_KEYS = ("format", "mode", "name", "client_version", "server_version", "map", "blueprint", "role_name", "ego_id",
                "world_settings", "physics_read", "tm", "camera", "listeners", "clock", "steps", "sim_s", "rtf", "gaps",
                "skipped_frames", "segments", "end", "follow_sha256", "completed", "refused", "errors")
# READ (the switch's probes: a passive 1.0 client's own physics read): the steering curve the server sets on a vehicle
# registered for Autoware control, read whole; the points of carla010_iso.FLAT_CURVE.
FLAT_CURVE: Tuple[Tuple[float, float], ...] = ((0.0, 1.0), (120.0, 1.0))
# The calls a passive follower never makes: follow010.py's eight, then the world-changing calls of 1.0's project client.
# The tests hold this list and the code to it.
FORBIDDEN = ("apply_settings", "tick", "load_world", "apply_physics_control", "apply_control", "set_target_velocity",
             "spawn_actor", "get_trafficmanager",
             "try_spawn_actor", "destroy", "set_transform", "set_target_angular_velocity", "set_publish_tf", "enable_for_ros")
# get_control()'s fields that read zero under the native interface's acceleration control (the project's local design
# notes, not in this tree): a frame where one does not refuses the take.
ZERO_CONTROL = ("throttle", "brake", "gear")
ENDS = ("ego-gone", "idle", "max-frames")    # how a completed take ends (capture.json's end)
# The two settings the project client's end applies after its last tick (client10.py's teardown): a read in
# this form holds only for a take that ends ego-gone with no frame after it (THE END).
TEARDOWN = {"synchronous_mode": False, "fixed_delta_seconds": None}
SIGNAL_EXIT = {"KeyboardInterrupt": 130, "Terminated": 143}    # a Ctrl-C's and a SIGTERM's: 128 + the signal, the shell's form
# The listener read: this process's sockets in /proc/self/fd, its network namespace's TCP tables in /proc/self/net.
PROC = Path("/proc")
TCP_TABLES = ("tcp", "tcp6")
LISTEN_STATE = "0A"                    # TCP_LISTEN in the kernel's tables

Listeners = Callable[[], List[Dict[str, Any]]]


class FollowRefused(RuntimeError):
    """The take cannot go on (the record says why)."""


class Terminated(KeyboardInterrupt):
    """A SIGTERM, docker stop's signal, raised in the main thread by _on_sigterm and caught where a Ctrl-C is (THE END)."""


def _on_sigterm(signum: int, frame: Any) -> None:
    """The SIGTERM handler main holds for the run: the next SIGTERM is ignored, so the record is written whatever follows."""
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    raise Terminated("SIGTERM")


def _stopped(e: BaseException) -> Tuple[int, str]:
    """A Ctrl-C's or a SIGTERM's exit code, and its line in the record's errors."""
    if isinstance(e, Terminated):
        return SIGNAL_EXIT["Terminated"], "Terminated: SIGTERM"
    return SIGNAL_EXIT["KeyboardInterrupt"], "KeyboardInterrupt: interrupted"


def load_contract() -> Any:
    return vssframe.load_contract()


def _real_date(text: str) -> bool:
    if len(text) != 8 or not (text.isascii() and text.isdigit()):
        return False
    try:
        datetime.datetime.strptime(text, "%Y%m%d")
    except ValueError:
        return False
    return True


def name_problem(name: str) -> Optional[str]:
    """Why `name` is not a 1.0 take's name (<yyyymmdd>-carla10-<n>[suffix]), or None."""
    m = NAME_RE.fullmatch(name)
    if m is None or not NAME_PATTERN.fullmatch(name) or not _real_date(m.group(1)):
        return ("%r is not <yyyymmdd>-carla10-<n>[suffix] (a calendar date; n with no leading zero; suffix [a-z][a-z0-9]{0,7};"
                " the whole [a-z0-9][a-z0-9-]{0,47})" % name)
    return None


def _sha256_file(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def world_problems(settings: Dict[str, Any], step_s: float) -> List[str]:
    """Why world settings as read (worldtie.READ_BACK) are not the project client's tie the take needs: synchronous, at
    fixed_delta_seconds = step_s (within worldtie.FLOAT_TOL). The substep is not judged."""
    out = []
    if settings.get("synchronous_mode") is not True:
        out.append("the world is not synchronous (synchronous_mode %r)" % (settings.get("synchronous_mode"),))
    fd = settings.get("fixed_delta_seconds")
    if isinstance(fd, bool) or not isinstance(fd, (int, float)) or abs(float(fd) - step_s) > worldtie.FLOAT_TOL:
        out.append("fixed_delta_seconds %r, not %r (CARLA_STEP_MS / 1000)" % (fd, step_s))
    return out


def teardown_form(settings: Dict[str, Any]) -> bool:
    """Whether world settings as read (worldtie.READ_BACK) are TEARDOWN: not synchronous, and fixed_delta_seconds read and
    None. The rest is not judged, as it is not in the tie."""
    return settings.get("synchronous_mode") is False and "fixed_delta_seconds" in settings and settings["fixed_delta_seconds"] is None


def step_problem(frame: int, delta_s: float, elapsed_s: float, prev_elapsed_s: Optional[float], step_ns: int) -> Optional[str]:
    """Why a frame is not one step of simulation, or None (follow010.py's rule): its own delta_seconds, and its elapsed time
    since the previous frame's, each counted in steps by sendpolicy.step_advance_ns and each one step of step_ns."""
    if sendpolicy.step_advance_ns(0.0, delta_s, step_ns) != step_ns:
        return "frame %d's delta_seconds %r is not one step (%r s)" % (frame, delta_s, step_ns / sendpolicy.NS_PER_S)
    if prev_elapsed_s is not None and sendpolicy.step_advance_ns(prev_elapsed_s, elapsed_s, step_ns) != step_ns:
        return "frame %d advances the simulation %d ns after the previous frame, not one step (%d ns)" % (
            frame, sendpolicy.sim_advance_ns(prev_elapsed_s, elapsed_s), step_ns)
    return None


def curve_problems(curve_read: Sequence[Sequence[float]]) -> Tuple[List[str], Optional[List[List[float]]]]:
    """(why the steering curve, read whole, is not FLAT_CURVE; the curve as read, or None when it cannot be read)."""
    try:
        pts = tuple((float(p[0]), float(p[1])) for p in curve_read)
    except (TypeError, ValueError, IndexError) as e:
        return ["the steering curve as read %r cannot be read: %s" % (curve_read, e)], None
    got = [list(p) for p in pts]
    if pts != FLAT_CURVE:
        return ["the steering curve as read %r is not the flat curve %r the server sets on a vehicle registered for Autoware"
                " control (read whole: 1.0's read has no class-default prefix)" % (got, [list(p) for p in FLAT_CURVE])], got
    return [], got


def control_problem(frame: int, throttle: float, brake: float, gear: int) -> Optional[str]:
    """Why a frame's control is not the acceleration control's zero throttle, brake and gear (ZERO_CONTROL), or None."""
    got = {"throttle": throttle, "brake": brake, "gear": gear}
    off = ["%s %r" % (k, got[k]) for k in ZERO_CONTROL if got[k] != 0]
    if off:
        return ("frame %d's control reads %s: under the native interface's acceleration control each of %s reads zero, so"
                " another client applied a control" % (frame, ", ".join(off), ", ".join(ZERO_CONTROL)))
    return None


def _hex_address(text: str) -> str:
    """A /proc/net/tcp{,6} address (the kernel's 32-bit words, each in host order) as dotted IPv4 or compressed IPv6."""
    raw = bytes.fromhex(text)
    if len(raw) not in (4, 16):
        raise ValueError("an address of %d bytes: %r" % (len(raw), text))
    words = b"".join(raw[i:i + 4][::-1] for i in range(0, len(raw), 4))
    if len(words) == 4:
        return ".".join(str(b) for b in words)
    return str(ipaddress.IPv6Address(words))


def own_listeners(proc: Path = PROC) -> List[Dict[str, Any]]:
    """This process's listening TCP sockets, read from /proc: [{"address", "port"}, ...], tcp's rows before tcp6's.

    Its sockets are the inodes of /proc/self/fd's links named socket:[<inode>] (an fd closed between the listing and its
    read is no socket of this process); a listener is a row of /proc/self/net/<table> in state LISTEN_STATE whose inode is
    one of them. Each table must be read and every row must parse: anything else raises, so a failed read is never none."""
    fd_dir = proc / "self" / "fd"
    inodes = set()
    for fd in os.listdir(str(fd_dir)):
        try:
            target = os.readlink(str(fd_dir / fd))
        except FileNotFoundError:
            continue
        if target.startswith("socket:[") and target.endswith("]"):
            inodes.add(int(target[len("socket:["):-1]))
    found: List[Dict[str, Any]] = []
    for table in TCP_TABLES:
        lines = (proc / "self" / "net" / table).read_text(encoding="ascii").splitlines()
        if not lines or not lines[0].split()[:2] == ["sl", "local_address"]:
            raise ValueError("/proc/self/net/%s has no header line" % table)
        for row in lines[1:]:
            fields = row.split()
            if len(fields) < 10:
                raise ValueError("/proc/self/net/%s: a row of %d fields: %r" % (table, len(fields), row))
            address, _, port = fields[1].partition(":")
            inode = int(fields[9])
            entry = {"address": _hex_address(address), "port": int(port, 16)}
            if fields[3] == LISTEN_STATE and inode in inodes:
                found.append(entry)
    return found


def _vec(v: Any) -> List[float]:
    return [float(v.x), float(v.y), float(v.z)]


def _transform(t: Any) -> List[float]:
    return [float(t.location.x), float(t.location.y), float(t.location.z), float(t.rotation.roll), float(t.rotation.pitch),
            float(t.rotation.yaw)]


def _write_json(path: Path, doc: Dict[str, Any]) -> None:
    path.write_text(json.dumps(doc, indent=1) + "\n", encoding="utf-8")


@dataclass(frozen=True)
class Item:
    """What the tick callback read of one frame."""
    frame: int
    elapsed_s: float
    delta_s: float
    t_vals_ns: int
    gear: int
    v: List[float]
    a: List[float]
    fwd: List[float]
    w: List[float]
    steer: float
    throttle: float
    brake: float
    reverse: bool
    transform: List[float]


class Feed:
    """The frames the tick callback read, for the main thread (the callback runs on the client's stream thread)."""

    def __init__(self, ego: Any, clock_ns: Callable[[], int]) -> None:
        self.ego, self.clock_ns = ego, clock_ns
        self.lock = threading.Lock()
        self.items: List[Item] = []
        self.gone = False
        self.closed = False
        self.error: Optional[str] = None

    def on_tick(self, snapshot: Any) -> None:
        t_vals = self.clock_ns()
        with self.lock:
            if self.closed or self.gone or self.error:
                return
        try:
            own = snapshot.find(self.ego.id)
            if own is None:
                with self.lock:
                    self.gone = True
                return
            # The tick's own ActorSnapshot, that frame's whenever this runs; a snapshot holds no control, so it is read now.
            tr, v, a, w = own.get_transform(), own.get_velocity(), own.get_acceleration(), own.get_angular_velocity()
            ctl = self.ego.get_control()
            item = Item(frame=int(snapshot.frame), elapsed_s=float(snapshot.timestamp.elapsed_seconds),
                        delta_s=float(snapshot.timestamp.delta_seconds), t_vals_ns=t_vals,
                        gear=int(ctl.gear), v=_vec(v), a=_vec(a), fwd=_vec(tr.get_forward_vector()), w=_vec(w),
                        steer=float(ctl.steer), throttle=float(ctl.throttle), brake=float(ctl.brake), reverse=bool(ctl.reverse),
                        transform=_transform(tr))
        except Exception as e:  # noqa: BLE001 - handed to the main thread, which records it
            with self.lock:
                self.error = "%s: %s" % (type(e).__name__, e)
            return
        with self.lock:
            if not self.closed:
                self.items.append(item)

    def take(self) -> Tuple[List[Item], bool, Optional[str]]:
        with self.lock:
            items, self.items = self.items, []
            return items, self.gone, self.error

    def close(self) -> None:
        with self.lock:
            self.closed = True


def _summarise(rec: Dict[str, Any], rows: List[Dict[str, Any]], pol: Any) -> None:
    """capture.json's summary of the steps by the send policy: steps, sim_s, rtf, gaps, skipped frames, segments."""
    rec["steps"] = len(rows)
    frames = [r["frame"] for r in rows]
    elapsed = [r["elapsed_s"] for r in rows]
    t_cur = [r["t_cur_ns"] for r in rows]
    rec["sim_s"] = sum(sendpolicy.advances_ns(elapsed, pol.step_ns)) / sendpolicy.NS_PER_S
    rec["rtf"] = sendpolicy.rtf_summary(elapsed, t_cur, pol.step_ns) if len(rows) > 1 else None
    rec["gaps"] = sendpolicy.gaps(frames, t_cur, pol.cap_ns)
    rec["skipped_frames"] = sendpolicy.skipped_frames(frames)
    rec["segments"] = [[SEG, 0, len(rows) - 1]] if rows else []


def _listener_record(found: List[Dict[str, Any]]) -> List[str]:
    return ["%s:%s" % (x.get("address"), x.get("port")) for x in found]


def take(name: str, *, carla: Any, take_root: Path, host: str, contract: Any, clock_ns: Callable[[], int],
         sleep: Callable[[float], None], listeners: Listeners, max_frames: Optional[int] = None) -> int:
    """One passive take (the module docstring). Returns 0 when it completed, 1 when it was refused or failed, 130 on a
    Ctrl-C, 143 on a SIGTERM (Terminated). listeners: the reader of this process's listening sockets (own_listeners)."""
    pol = sendpolicy.Policy.from_contract(contract)
    tdir = take_root / name
    tdir.mkdir(exist_ok=False)
    info = time.get_clock_info("perf_counter")
    rec: Dict[str, Any] = {k: None for k in CAPTURE_KEYS}
    rec.update({
        "format": FORMAT, "mode": MODE, "name": name, "blueprint": BLUEPRINT, "role_name": ROLE_NAME, "world_settings": [],
        "listeners": {"start": None, "end": None},
        "clock": {"function": "time.perf_counter_ns" if clock_ns is time.perf_counter_ns else "a stand-in for time.perf_counter_ns",
                  "info": {k: getattr(info, k) for k in ("implementation", "monotonic", "adjustable", "resolution")}},
        "steps": 0, "sim_s": 0.0, "gaps": [], "skipped_frames": [], "segments": [],
        "follow_sha256": _sha256_file(Path(__file__)), "completed": False, "errors": []})
    steps_f = open(tdir / "steps.jsonl", "w", encoding="ascii", newline="\n")
    (tdir / "script.jsonl").write_bytes(b"")
    rows: List[Dict[str, Any]] = []
    world: Any = None
    cb_id: Any = None
    feed: Optional[Feed] = None
    stopped: Optional[int] = None          # a Ctrl-C's or a SIGTERM's exit code (SIGNAL_EXIT)
    torn: Optional[str] = None             # where a read held in TEARDOWN: no frame may follow, and the take must end ego-gone

    def read_settings(at: str, after_frame: Optional[int], teardown_holds: bool) -> None:
        """The world settings read, recorded with the form they held in, and judged: the tie, or TEARDOWN where it may hold."""
        nonlocal torn
        got = worldtie.read_back(world.get_settings())
        entry: Dict[str, Any] = {"at": at, "after_frame": after_frame, "settings": got, "held": None}
        rec["world_settings"].append(entry)
        where = {"attach": "at attach", "end": "at the end, after frame %s" % after_frame}.get(at, "after frame %s" % after_frame)
        problems = world_problems(got, pol.step_s)
        if not problems:
            entry["held"] = "tie"
        elif teardown_holds and teardown_form(got):
            entry["held"] = "teardown"
            torn = torn or where
        else:
            why = "; ".join(problems)
            if at != "attach" and teardown_form(got):
                why += ": the project client's teardown form, which holds only for a take that ends ego-gone (this one: %s)" % rec["end"]
            raise FollowRefused("the world settings read %s: %s" % (where, why))

    def check_listeners(when: str) -> None:
        try:
            found = listeners()
        except Exception as e:  # noqa: BLE001 - a read that fails is never a pass
            rec["listeners"][when] = "could not be read: %s: %s" % (type(e).__name__, e)
            raise FollowRefused("this client's listening sockets could not be read at the %s: %s" % (when, e)) from e
        rec["listeners"][when] = _listener_record(found)
        if found:
            raise FollowRefused("this client listens at the %s on %s (no Traffic Manager may run)" % (when, ", ".join(rec["listeners"][when])))

    try:
        client = carla.Client(host, PORT)
        client.set_timeout(CLIENT_TIMEOUT_S)
        rec["client_version"] = client.get_client_version()
        rec["server_version"] = client.get_server_version()
        if rec["client_version"] != VERSION or rec["server_version"] != VERSION:
            raise FollowRefused("client %r and server %r are not both %s" % (rec["client_version"], rec["server_version"], VERSION))
        world = client.get_world()
        rec["map"] = world.get_map().name
        read_settings("attach", None, False)
        try:
            world.wait_for_tick(CLIENT_TIMEOUT_S)     # one tick's snapshot before the first actor read (PASSIVE)
        except RuntimeError as e:                     # CARLA's client time-out
            raise FollowRefused("no tick came within CLIENT_TIMEOUT_S (%r s) of attaching: the project client is not ticking (%s)"
                                % (CLIENT_TIMEOUT_S, e)) from e
        egos = [x for x in world.get_actors() if dict(x.attributes).get("role_name") == ROLE_NAME]
        if len(egos) != 1:
            raise FollowRefused("%d actors carry role_name %r: exactly one is followed" % (len(egos), ROLE_NAME))
        ego = egos[0]
        rec["ego_id"] = int(ego.id)
        if ego.type_id != BLUEPRINT:
            raise FollowRefused("the actor with role_name %r is %s, not %s" % (ROLE_NAME, ego.type_id, BLUEPRINT))
        pc = ego.get_physics_control()
        curve = [[float(p.x), float(p.y)] for p in pc.steering_curve]
        problems, _read = curve_problems(curve)
        rec["physics_read"] = {"max_steer_angle": [float(w.max_steer_angle) for w in pc.wheels], "steering_curve": curve}
        if problems:
            raise FollowRefused("; ".join(problems))
        check_listeners("start")
        feed = Feed(ego, clock_ns)
        cb_id = world.on_tick(feed.on_tick)
        last_ns = clock_ns()
        prev_frame: Optional[int] = None
        prev_t_cur: Optional[int] = None
        prev_elapsed: Optional[float] = None
        t0 = 0
        end: Optional[str] = None
        while end is None:
            sleep(POLL_S)
            items, gone, error = feed.take()
            if error:
                raise RuntimeError("the tick callback failed: %s" % error)
            for it in items:
                if torn is not None:
                    raise FollowRefused("frame %d came after the world settings read %s in the project client's teardown form"
                                        " (synchronous_mode False, fixed_delta_seconds None): the world left the tie while the ego"
                                        " was in it" % (it.frame, torn))
                if prev_frame is not None and it.frame != prev_frame + 1:
                    raise FollowRefused("frame %d after frame %d: not the previous plus one" % (it.frame, prev_frame))
                off_step = step_problem(it.frame, it.delta_s, it.elapsed_s, prev_elapsed, pol.step_ns)
                if off_step:
                    raise FollowRefused("%s: the world's step is not CARLA_STEP_MS / 1000" % off_step)
                off_control = control_problem(it.frame, it.throttle, it.brake, it.gear)
                if off_control:
                    raise FollowRefused(off_control)
                t_cur = sendpolicy.became_current(it.t_vals_ns, prev_t_cur, pol.interval_ns)
                if prev_t_cur is None:
                    t0 = t_cur
                row = {"i": len(rows), "frame": it.frame, "elapsed_s": it.elapsed_s, "t_vals_ns": it.t_vals_ns - t0,
                       "t_cur_ns": t_cur - t0, "seg": SEG, "gear": it.gear, "v": it.v, "a": it.a, "fwd": it.fwd, "w": it.w,
                       "steer": it.steer, "throttle": it.throttle, "brake": it.brake, "reverse": it.reverse,
                       "transform": it.transform}
                steps_f.write(json.dumps(row, separators=(",", ":")) + "\n")
                rows.append(row)
                prev_frame, prev_t_cur, prev_elapsed, last_ns = it.frame, t_cur, it.elapsed_s, it.t_vals_ns
                if max_frames is not None and len(rows) >= max_frames:
                    end = "max-frames"
                    break
                if len(rows) % REREAD_FRAMES == 0:
                    read_settings("reread", it.frame, True)
            if end is None and gone:
                end = "ego-gone"
            elif end is None and clock_ns() - last_ns > IDLE_TIMEOUT_S * 1e9:
                if not rows:
                    raise RuntimeError("no tick arrived within %r s of attaching" % IDLE_TIMEOUT_S)
                end = "idle"
        rec["end"] = end
        # The frames after the last re-read are read too; TEARDOWN holds at the end only after the ego is gone (THE END).
        read_settings("end", rows[-1]["frame"] if rows else None, end == "ego-gone")
        if end != "ego-gone" and torn is not None:
            raise FollowRefused("the world settings read %s were in the project client's teardown form, which holds only for a"
                                " take that ends ego-gone; this one ended %s" % (torn, end))
        rec["completed"] = True
    except FollowRefused as e:
        rec["refused"] = str(e)
    except KeyboardInterrupt as e:          # a Ctrl-C, or a SIGTERM as Terminated
        stopped, line = _stopped(e)
        rec["errors"].append(line)
    except Exception as e:  # noqa: BLE001 - recorded in capture.json; the cleanup and the files follow
        rec["errors"].append("%s: %s" % (type(e).__name__, e))
    finally:
        if feed is not None:
            feed.close()
        if cb_id is not None:
            try:
                world.remove_on_tick(cb_id)
            except Exception as e:  # noqa: BLE001 - the cleanup's error is the record's
                rec["errors"].append("remove_on_tick: %s: %s" % (type(e).__name__, e))
        steps_f.close()
        if rec["client_version"] is not None:
            try:
                check_listeners("end")
            except FollowRefused as e:
                rec["refused"] = rec["refused"] or str(e)
            except KeyboardInterrupt as e:  # a Ctrl-C, or a SIGTERM as Terminated
                code, line = _stopped(e)
                stopped = stopped or code
                rec["listeners"]["end"] = "not read: interrupted"
                rec["errors"].append("%s: during the end listener read" % line.split(":")[0])
        if signal.getsignal(signal.SIGTERM) is _on_sigterm:     # main's handler: from here no SIGTERM cuts the record short
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
        if rec["refused"] or rec["errors"]:
            rec["completed"] = False
        _summarise(rec, rows, pol)
        _write_json(tdir / "capture.json", rec)
        sums = "".join("%s  %s\n" % (_sha256_file(tdir / n), n) for n in TAKE_FILES)
        (tdir / "take.sha256").write_text(sums, encoding="ascii", newline="\n")
    if rec["refused"]:
        print("follow10.py: refused: %s" % rec["refused"], file=sys.stderr)
    if stopped is not None:
        return stopped
    return 0 if rec["completed"] else 1


def preflight(name: str, host: str, take_root: Path, linux: bool, contract: Any) -> Any:
    """Every refusal before connecting (the module docstring); returns the contract."""
    problem = name_problem(name)
    if problem:
        raise FollowRefused(problem)
    if host != HOST:
        raise FollowRefused("the client connects to WSL's loopback, %s, only, not %r" % (HOST, host))
    if not linux:
        raise FollowRefused("follow10.py runs in a Linux container of the client image: its listener read is /proc's")
    if not take_root.is_dir():
        raise FollowRefused("the take root %s is not a directory: the run binds one outside every work tree" % take_root)
    if not os.access(str(take_root), os.W_OK | os.X_OK):
        raise FollowRefused("the take root %s is not writable by this user" % take_root)
    d = take_root / name
    if d.exists():
        raise FollowRefused("the take directory %s exists: it is never rewritten" % d)
    if frameset.inside_work_tree(d):
        raise FollowRefused("the take directory %s lies inside a git work tree" % d)
    if contract is None:
        try:
            contract = load_contract()
        except vssframe.ContractError as e:
            raise FollowRefused(str(e)) from e
    return contract


def main(argv: Optional[Sequence[str]] = None, *, carla: Any = None, take_root: Optional[Path] = None, linux: Optional[bool] = None,
         listeners: Optional[Listeners] = None, clock_ns: Optional[Callable[[], int]] = None,
         sleep: Optional[Callable[[float], None]] = None, contract: Any = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("take", help="follow the ego while the project client ticks and write a passive take")
    t.add_argument("--name", required=True)
    t.add_argument("--host", default=HOST)
    t.add_argument("--max-frames", type=int, default=None, help="end the take after this many frames")
    a = ap.parse_args(argv)
    if a.max_frames is not None and a.max_frames < 1:
        ap.error("--max-frames must be a positive integer")
    on_linux = sys.platform.startswith("linux") if linux is None else linux
    root = take_root if take_root is not None else TAKE_ROOT
    try:
        con = preflight(a.name, a.host, root, on_linux, contract)
    except FollowRefused as e:
        print("follow10.py: refused: %s" % e, file=sys.stderr)
        return 2
    if carla is None:
        try:
            carla = importlib.import_module("carla")
        except ImportError as e:
            print("follow10.py: refused: the carla 1.0 client is not importable here (run it in the client image under"
                  " LAUNCH_ENV): %s" % e, file=sys.stderr)
            return 2
    prev = signal.signal(signal.SIGTERM, _on_sigterm)      # held for the run only (THE END)
    try:
        return take(a.name, carla=carla, take_root=root, host=a.host, contract=con, clock_ns=clock_ns or time.perf_counter_ns,
                    sleep=sleep or time.sleep, listeners=listeners if listeners is not None else own_listeners, max_frames=a.max_frames)
    finally:
        signal.signal(signal.SIGTERM, prev)


if __name__ == "__main__":
    sys.exit(main())
