#!/usr/bin/env python3
"""npc10.py -- one stopped NPC on CARLA 1.0, for the drive whose ego must stop behind it (sdv/carla10).

SDV Phase 9's CARLA 1.0 switch (the switch's specification, its 5.3; the project's local design notes, not in
this tree). npc010.py's rules, written anew for 1.0: sdv/carla's files stay as they are. It runs in a container of the client
image (images.json's carla10client, by ID) on WSL with --network host, as `python3` under build_image.py's LAUNCH_ENV, with
the export's tree mounted read-only and --out's folder bound, after the project client has spawned the ego and before the
first route; it reaches the 1.0 server on WSL's loopback, 127.0.0.1, only, and no Windows firewall check runs: no Windows
client exists on this path. Standard library and frameset only, and `carla` imported inside main, so the tests import this
module without it.

    usage: npc10.py place --spawn N --out FILE [--host H] [--hold-s S]
           npc10.py destroy [--host H]

REFUSED BEFORE CONNECTING (exit 2, nothing written), by either command: a host other than 127.0.0.1. By place: a spawn that
is no index from 0 up, a hold that is no positive time, a --out that exists, whose folder is not a directory or is not
writable by this user (in the container, user aw on a bound folder), or that lies inside a git work tree as the container sees
it, so that no NPC is placed only to be destroyed when its file cannot be made. Either command: a carla module that cannot be
imported.

PLACE. Client and server must both be 1.0 and the level Carla/Maps/Town10HD_Opt. Then, before its first actor read, it waits
for one tick, wait_for_tick(CLIENT_TIMEOUT_S), and uses that tick's snapshot for nothing but its arrival (npc010.py's reason).
Then exactly one actor must carry role_name EGO_ROLE_NAME `ego` (so the project client has spawned it), that actor must not be
BLUEPRINT (the NPC takes a blueprint other than the ego's), and none may carry role_name npc; else it is refused with exit
1 and nothing placed, as is no tick within CLIENT_TIMEOUT_S, a spawn index the level lacks, a blueprint it lacks, a spawn that
fails, a bounding box with no size, and an NPC that reads registered for Autoware control after its spawn (its
AUTOWARE_ATTRIBUTE not "false"): the native interface would then drive it as it drives the ego. It spawns one actor, BLUEPRINT
vehicle.lincoln.mkz (0.10.0's NPC, kept) with role_name npc (never ego, so follow10.py's one-ego rule holds) and
AUTOWARE_ATTRIBUTE set "false" where the blueprint has it, at the level's spawn point N as the level gives it; no sensor. It
applies brake 1.0 and hand brake once and never again: a car that later moves was pushed, and its transform says so. No tick,
no settings, no world loaded, no Traffic Manager, no autopilot, no teleport (FORBIDDEN).

THE HOLD, THE GAP AND THE END are npc010.py's. Each WRITE_PERIOD_S it waits for a tick through wait_for_tick (a read that never
advances the world) and writes one line to --out, flushed: lines of JSON, ASCII, kind placed (the spawn, both bounding boxes,
the ego's blueprint, the NPC's AUTOWARE_ATTRIBUTE as read, or null where the blueprint has none), kind sample (t_s since the
placing, the frame and elapsed_s of that tick, npc, control, ego, gap_m), kind end (reason, npc_destroyed_here). An ego that is
gone gives ego and gap_m null and the hold goes on. bumper_gap_m is the NPC's rearmost bounding-box corner less the ego's
foremost along the NPC's heading, on the plane, never between origins. destroy, from a second process, waits for one tick,
takes every actor of role_name npc and no other, and exits 0 when it destroyed one and the server said so, 1 otherwise (no tick
within CLIENT_TIMEOUT_S is exit 1 with nothing destroyed, its stderr saying it could not read the world). place sees the destroy
at its next sample and exits 0; it also ends on a hold past --hold-s (hold-limit), a tick that does not come within
TICK_TIMEOUT_S (no-tick), a failed read or write (error), a Ctrl-C (interrupted) and a SIGTERM, docker stop's signal
(terminated): it destroys its NPC, says on the last line whether it could, and exits 1, or 130 for the Ctrl-C and 143 for the
SIGTERM. main holds a SIGTERM handler for the command that raises Terminated, which the Ctrl-C path catches, and ignores a
second SIGTERM once the first has come; destroy, stopped by either, says so on stderr and exits the same way. The run's end
runs destroy whatever place said.

Design values, each with its reason, are beside their names below.

DOES NOT SHOW: that the 1.0 server spawns the blueprint at that point, that the hand brake holds it, that the MKZ's
bounding box is the car's size, or that the server keeps a vehicle whose AUTOWARE_ATTRIBUTE is "false" out of
Autoware's control; that the project client publishes the NPC as a detected object, or that Autoware stops behind it;
any timing. A SIGTERM is handled between the client's calls, so one that lands inside a blocking wait takes effect when
the wait returns; that a container's PID 1 gets docker stop's SIGTERM is not shown.
"""
from __future__ import annotations

import argparse
import importlib
import json
import math
import os
import signal
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, TextIO, Tuple

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
if str(REPO / "sdv" / "carla") not in sys.path:
    sys.path.insert(0, str(REPO / "sdv" / "carla"))
import frameset  # noqa: E402

HOST = "127.0.0.1"                     # WSL's loopback (follow10.py's)
PORT = 2000
VERSION = "1.0"                        # client and server (follow10.py's)
MAP = "Carla/Maps/Town10HD_Opt"        # the level a passive 1.0 client read (follow10.py's)
BLUEPRINT = "vehicle.lincoln.mkz"      # 0.10.0's NPC, kept: the ego is the taxi, so the NPC is not the ego's
ROLE_NAME = "npc"                      # never EGO_ROLE_NAME: follow10.py follows the one actor of that role
EGO_ROLE_NAME = "ego"                  # the project client's ego (follow10.py's ROLE_NAME)
AUTOWARE_ATTRIBUTE = "ros2_autoware_control"   # the blueprint attribute the project client sets true on the ego alone
# Design values, each with its reason (npc010.py's, kept).
CLIENT_TIMEOUT_S = 20.0     # follow10.py's client timeout; also the wait for the first tick
TICK_TIMEOUT_S = 60.0       # no tick for this long: the project client is gone or held up, far past one step under load
WRITE_PERIOD_S = 1.0        # npc010.py's "each second"
HOLD_S_DEFAULT = 1800.0     # well over a drive's four timeouts in sum (town10.py's); a run that dies leaves no client behind
CONTROL = {"throttle": 0.0, "steer": 0.0, "brake": 1.0, "hand_brake": True}
# The calls this client never makes: npc010.py's, then the world-changing calls of 1.0's project client.
# The tests hold the source to them.
FORBIDDEN = ("tick", "apply_settings", "load_world", "reload_world", "get_trafficmanager", "set_autopilot", "on_tick", "try_spawn_actor",
             "apply_physics_control", "set_target_velocity", "apply_batch", "apply_batch_sync", "enable_constant_velocity",
             "set_transform", "set_target_angular_velocity", "set_publish_tf", "enable_for_ros")
SIGNAL_EXIT = {"interrupted": 130, "terminated": 143}     # a Ctrl-C's and a SIGTERM's: 128 + the signal, the shell's form

Pose = Tuple[float, float, float]          # x, y, yaw [deg]
Box = Tuple[Tuple[float, float], Tuple[float, float]]    # the centre's x, y on the actor; half length, half width


class NpcRefused(RuntimeError):
    """A refusal: said on stderr, and nothing is left on the server."""


class NoTick(RuntimeError):
    """A tick that did not come within TICK_TIMEOUT_S, or a server gone."""


class Terminated(KeyboardInterrupt):
    """A SIGTERM, docker stop's signal, raised in the main thread by _on_sigterm and caught where a Ctrl-C is."""


def _on_sigterm(signum: int, frame: Any) -> None:
    """The SIGTERM handler main holds for the command: the next SIGTERM is ignored, so the NPC's end follows whatever comes."""
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    raise Terminated("SIGTERM")


def _stop(e: BaseException) -> str:
    """The end line's reason for a Ctrl-C or a SIGTERM (SIGNAL_EXIT's keys)."""
    return "terminated" if isinstance(e, Terminated) else "interrupted"


def _corners(pose: Pose, box: Box) -> List[Tuple[float, float]]:
    """A box's four corners on the plane, in CARLA's axes (x forward, y right, yaw positive turning right)."""
    (x, y, yaw), ((cx, cy), (hx, hy)) = pose, box
    c, s = math.cos(math.radians(yaw)), math.sin(math.radians(yaw))
    out = []
    for px, py in ((cx + hx, cy + hy), (cx + hx, cy - hy), (cx - hx, cy + hy), (cx - hx, cy - hy)):
        out.append((x + px * c - py * s, y + px * s + py * c))
    return out


def bumper_gap_m(ego: Pose, ego_box: Box, npc: Pose, npc_box: Box) -> float:
    """The NPC's rearmost corner less the ego's foremost, along the NPC's forward direction (npc010.py's THE GAP)."""
    ux, uy = math.cos(math.radians(npc[2])), math.sin(math.radians(npc[2]))
    return min(px * ux + py * uy for px, py in _corners(npc, npc_box)) - max(px * ux + py * uy for px, py in _corners(ego, ego_box))


def _box_of(actor: Any, what: str) -> Box:
    b = actor.bounding_box
    extent = (float(b.extent.x), float(b.extent.y))
    if not all(math.isfinite(v) and v > 0 for v in extent):
        raise NpcRefused("the %s's bounding box has no size (half extents %r): the gap would read between origins" % (what, extent))
    return ((float(b.location.x), float(b.location.y)), extent)


def _box_doc(box: Box) -> Dict[str, List[float]]:
    return {"location": list(box[0]), "extent": list(box[1])}


def _transform_doc(t: Any) -> Dict[str, float]:
    return {"x": t.location.x, "y": t.location.y, "z": t.location.z, "roll": t.rotation.roll, "pitch": t.rotation.pitch, "yaw": t.rotation.yaw}


def _pose(t: Any) -> Pose:
    return (t.location.x, t.location.y, t.rotation.yaw)


def _of_role(world: Any, role: str) -> List[Any]:
    return [a for a in world.get_actors() if dict(a.attributes).get("role_name") == role]


def _first_tick(world: Any) -> Optional[str]:
    """One tick's snapshot before the first actor read (the module's PLACE): None when it came, else why not."""
    try:
        world.wait_for_tick(CLIENT_TIMEOUT_S)
    except RuntimeError as e:          # CARLA's client time-out
        return "no tick came within CLIENT_TIMEOUT_S (%r s): the project client is not ticking (%s)" % (CLIENT_TIMEOUT_S, e)
    return None


def _connect(carla: Any, host: str) -> Any:
    client = carla.Client(host, PORT)
    client.set_timeout(CLIENT_TIMEOUT_S)
    return client


def preflight(host: str, out: Optional[Path]) -> None:
    """Every refusal before connecting (the module docstring)."""
    if host != HOST:
        raise NpcRefused("the client connects to WSL's loopback, %s, only, not %r" % (HOST, host))
    if out is not None:
        if out.exists():
            raise NpcRefused("--out %s exists: it is never rewritten" % out)
        if not out.absolute().parent.is_dir():
            raise NpcRefused("--out %s: its parent is not a directory" % out)
        if not os.access(str(out.absolute().parent), os.W_OK | os.X_OK):
            raise NpcRefused("--out %s: its folder is not writable by this user" % out)
        if frameset.inside_work_tree(out):
            raise NpcRefused("--out %s lies inside a git work tree" % out)


def _autoware_read(actor: Any) -> Optional[str]:
    attrs = dict(actor.attributes)
    return attrs.get(AUTOWARE_ATTRIBUTE)


def _spawn(carla: Any, world: Any, index: int) -> Tuple[Any, Box]:
    """The refusals that need the level, then the one actor and its one control. Nothing stays on a refusal."""
    points = world.get_map().get_spawn_points()
    if index >= len(points):
        raise NpcRefused("the level has %d spawn points, not an index %d" % (len(points), index))
    try:
        bp = world.get_blueprint_library().find(BLUEPRINT)
    except (IndexError, RuntimeError) as e:
        raise NpcRefused("the level has no blueprint %s: %s" % (BLUEPRINT, e)) from e
    bp.set_attribute("role_name", ROLE_NAME)
    if bp.has_attribute(AUTOWARE_ATTRIBUTE):
        bp.set_attribute(AUTOWARE_ATTRIBUTE, "false")
    try:
        npc = world.spawn_actor(bp, points[index])
    except RuntimeError as e:
        raise NpcRefused("the spawn at index %d failed: %s" % (index, e)) from e
    try:
        box = _box_of(npc, "NPC")
        read = _autoware_read(npc)
        if read is not None and read != "false":
            raise NpcRefused("the NPC reads %s %r after its spawn: it would be registered for Autoware control"
                             % (AUTOWARE_ATTRIBUTE, read))
        npc.apply_control(carla.VehicleControl(**CONTROL))
    except (NpcRefused, RuntimeError):
        npc.destroy()
        raise
    except KeyboardInterrupt as e:      # a Ctrl-C, or a SIGTERM as Terminated
        _finish(npc, _stop(e), None)
        raise
    return npc, box


def _line(f: TextIO, doc: Dict[str, Any]) -> None:
    f.write(json.dumps(doc) + "\n")
    f.flush()


def _sample(snapshot: Any, npc: Any, npc_box: Box, ego: Any, ego_box: Box, t_s: float) -> Dict[str, Any]:
    transform = npc.get_transform()
    control = npc.get_control()
    doc: Dict[str, Any] = {"kind": "sample", "t_s": t_s, "frame": snapshot.frame, "elapsed_s": snapshot.timestamp.elapsed_seconds,
                           "npc": _transform_doc(transform), "control": {"brake": control.brake, "hand_brake": control.hand_brake},
                           "ego": None, "gap_m": None}
    if ego.is_alive:
        et = ego.get_transform()
        doc["ego"] = _transform_doc(et)
        doc["gap_m"] = bumper_gap_m(_pose(et), ego_box, _pose(transform), npc_box)
    return doc


def _hold(world: Any, npc: Any, npc_box: Box, ego: Any, ego_box: Box, f: TextIO, hold_s: float, clock: Callable[[], float],
          sleep: Callable[[float], None]) -> str:
    """The samples until the hold ends: its reason."""
    t0 = clock()
    k = 0
    while True:
        try:
            snapshot = world.wait_for_tick(TICK_TIMEOUT_S)
        except RuntimeError as e:
            raise NoTick(str(e)) from e
        if not npc.is_alive:
            return "destroyed"
        _line(f, _sample(snapshot, npc, npc_box, ego, ego_box, clock() - t0))
        k += 1
        if clock() - t0 >= hold_s:
            return "hold-limit"
        sleep(max(0.0, t0 + k * WRITE_PERIOD_S - clock()))


def place(carla: Any, host: str, index: int, out: Path, hold_s: float, clock: Callable[[], float], sleep: Callable[[float], None]) -> int:
    """The refusals after connecting, the one actor, the hold and its end. A refusal raises NpcRefused with nothing placed."""
    client = _connect(carla, host)
    versions = (client.get_client_version(), client.get_server_version())
    if versions != (VERSION, VERSION):
        raise NpcRefused("client and server are %s and %s, not both %s" % (versions[0], versions[1], VERSION))
    world = client.get_world()
    level = world.get_map().name
    if level != MAP:
        raise NpcRefused("the level is %s, not %s" % (level, MAP))
    no_tick = _first_tick(world)
    if no_tick:
        raise NpcRefused(no_tick)
    egos = _of_role(world, EGO_ROLE_NAME)
    if len(egos) != 1:
        raise NpcRefused("%d actors carry role_name %r: place after the project client has spawned the ego, beside exactly one"
                         % (len(egos), EGO_ROLE_NAME))
    if egos[0].type_id == BLUEPRINT:
        raise NpcRefused("the ego is %s, the NPC's blueprint: the NPC takes a blueprint other than the ego's" % BLUEPRINT)
    if _of_role(world, ROLE_NAME):
        raise NpcRefused("an actor already carries role_name %r: never a second" % ROLE_NAME)
    ego, ego_box = egos[0], _box_of(egos[0], "ego")
    npc, npc_box = _spawn(carla, world, index)
    try:
        return _record(world, index, npc, npc_box, ego, ego_box, out, hold_s, clock, sleep)
    except KeyboardInterrupt as e:      # outside the hold's own handling: the end line, if any, is not there to say it
        end = _finish(npc, _stop(e), None)
        print("npc10.py: %s with no end line; NPC destroyed by this step: %s" % (end["reason"], end["npc_destroyed_here"]),
              file=sys.stderr)
        return SIGNAL_EXIT[end["reason"]]


def _record(world: Any, index: int, npc: Any, npc_box: Box, ego: Any, ego_box: Box, out: Path, hold_s: float,
            clock: Callable[[], float], sleep: Callable[[float], None]) -> int:
    """The file, its placed line, the hold and the end line."""
    reason, error, rc = "destroyed", None, 0
    try:
        f = open(out, "x", encoding="ascii", newline="\n")
    except OSError as e:
        npc.destroy()
        raise NpcRefused("--out %s cannot be made: %s" % (out, e)) from e
    with f:
        try:
            _line(f, {"kind": "placed", "spawn": index, "blueprint": BLUEPRINT, "role_name": ROLE_NAME, "spawn_transform":
                      _transform_doc(world.get_map().get_spawn_points()[index]), "npc_id": npc.id, "ego_id": ego.id,
                      "ego_blueprint": ego.type_id, AUTOWARE_ATTRIBUTE: _autoware_read(npc), "npc_box": _box_doc(npc_box),
                      "ego_box": _box_doc(ego_box), "control": CONTROL})
            reason = _hold(world, npc, npc_box, ego, ego_box, f, hold_s, clock, sleep)
            if reason != "destroyed":
                rc = 1
        except KeyboardInterrupt as e:  # a Ctrl-C, or a SIGTERM as Terminated
            reason = _stop(e)
            rc = SIGNAL_EXIT[reason]
        except NoTick as e:
            reason, error, rc = "no-tick", str(e), 1
        except (RuntimeError, OSError) as e:
            reason, error, rc = "error", str(e), 1
        end = _finish(npc, reason, error)
        _line(f, end)
    return SIGNAL_EXIT.get(end["reason"], rc)


def _finish(npc: Any, reason: str, error: Optional[str]) -> Dict[str, Any]:
    """The end line, the NPC destroyed here unless it is already gone."""
    doc: Dict[str, Any] = {"kind": "end", "reason": reason, "npc_destroyed_here": False}
    if error is not None:
        doc["error"] = error
    try:
        if npc.is_alive:
            doc["npc_destroyed_here"] = bool(npc.destroy())
    except RuntimeError as e:
        doc["destroy_error"] = str(e)
    except KeyboardInterrupt as e:      # a Ctrl-C, or a SIGTERM as Terminated
        doc["reason"] = _stop(e)
        doc["destroy_error"] = "a %s during the destroy" % ("SIGTERM" if doc["reason"] == "terminated" else "Ctrl-C")
    return doc


def destroy(carla: Any, host: str) -> int:
    client = _connect(carla, host)
    world = client.get_world()
    unseen = _first_tick(world)
    if unseen:                         # never "no actor": a world not read says nothing of its actors
        print("npc10.py: could not read the world: %s; nothing is destroyed" % unseen, file=sys.stderr)
        return 1
    found = _of_role(world, ROLE_NAME)
    if not found:
        print("npc10.py: no actor carries role_name %r" % ROLE_NAME, file=sys.stderr)
        return 1
    done = [bool(a.destroy()) for a in found]
    print("npc10.py: destroyed %d of %d actors of role_name %r" % (sum(done), len(found), ROLE_NAME))
    return 0 if all(done) else 1


def _index(text: str) -> int:
    v = int(text)
    if v < 0:
        raise ValueError(text)
    return v


def _positive(text: str) -> float:
    v = float(text)
    if not (math.isfinite(v) and v > 0):
        raise ValueError(text)
    return v


def main(argv: Optional[Sequence[str]] = None, *, carla: Any = None, clock: Optional[Callable[[], float]] = None,
         sleep: Optional[Callable[[float], None]] = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("place", help="spawn the stopped NPC, hold it and write its lines")
    p.add_argument("--spawn", required=True, type=_index, help="the level's spawn point index")
    p.add_argument("--out", required=True, type=Path, help="the lines' file, new, outside every work tree")
    p.add_argument("--host", default=HOST)
    p.add_argument("--hold-s", type=_positive, default=HOLD_S_DEFAULT, help="end the hold after this long")
    d = sub.add_parser("destroy", help="destroy the NPC")
    d.add_argument("--host", default=HOST)
    a = ap.parse_args(argv)
    try:
        preflight(a.host, a.out if a.cmd == "place" else None)
        if carla is None:
            try:
                carla = importlib.import_module("carla")
            except ImportError as e:
                raise NpcRefused("the carla 1.0 client is not importable here (run it in the client image under LAUNCH_ENV): %s"
                                 % e) from e
    except NpcRefused as e:
        print("npc10.py: refused: %s" % e, file=sys.stderr)
        return 2
    prev = signal.signal(signal.SIGTERM, _on_sigterm)      # held for the command only (THE HOLD, THE GAP AND THE END)
    try:
        if a.cmd == "destroy":
            return destroy(carla, a.host)
        return place(carla, a.host, a.spawn, a.out, a.hold_s, clock or time.monotonic, sleep or time.sleep)
    except NpcRefused as e:
        print("npc10.py: refused: %s" % e, file=sys.stderr)
    except RuntimeError as e:
        print("npc10.py: the client failed: %s" % e, file=sys.stderr)
    except KeyboardInterrupt as e:      # a Ctrl-C, or a SIGTERM as Terminated
        print("npc10.py: %s" % _stop(e), file=sys.stderr)
        return SIGNAL_EXIT[_stop(e)]
    finally:
        signal.signal(signal.SIGTERM, prev)
    return 1


if __name__ == "__main__":
    sys.exit(main())
