#!/usr/bin/env python3
"""sensors10.py -- which sensors the CARLA 1.0 world holds, read once: D21's rule on the native path (sdv/carla10).

SDV Phase 9's CARLA 1.0 switch (the switch's specification, its 5.3; the project's local design notes, not in
this tree). A sensor check written for 1.0. D21: no camera or LiDAR on any actor. On the 1.0
path the project client spawns, on the ego, a BASE_LINK_TYPE actor named base_link (its ros_name, or its role_name), and on
that sensor.other.vehicle_status and sensor.other.autoware_gnss; those two (ALLOWED), on the base_link actor
whose parent is the one actor of role_name EGO_ROLE, are the only sensors allowed. It runs in a container of the client image
(images.json's carla10client, by ID) on WSL with --network host, as `python3` under build_image.py's LAUNCH_ENV, with the
export's tree mounted read-only and --out's folder bound; it reaches the 1.0 server on WSL's loopback, 127.0.0.1, only, and no
Windows firewall check runs: no Windows client exists on this path. Standard library and frameset (the work tree rule npc10.py
and follow10.py use) only, and `carla` imported inside main.

    sensors10.py --out FILE [--host 127.0.0.1]

PASSIVE, as follow10.py is: it never makes a call of FORBIDDEN (the 0.10.0 read's, then the world-changing calls of 1.0's
project client); it waits for one tick (wait_for_tick, a read that never advances the world: a client's actor list is its last
snapshot, empty until one arrives) and reads the world's actors once. It lowers its own priority first (os.nice by
NICE_INCREMENT, recorded, never fatal), as the 0.10.0 read lowers its own, so that the read takes no CPU from the server's tick.
Refused before connecting (exit 2, nothing written): a host other than 127.0.0.1, an --out that exists, whose folder is not a
directory or is not writable by this user, or that lies inside a git work tree as the container sees it, a carla module that
cannot be imported. After connecting it writes FILE (JSON: versions, the sensors with their type, id and parent, the
base_link actors with their parent, the vehicles with their type and role name, the problems) and exits 0 when the client and
server are both 1.0, exactly one actor carries role_name EGO_ROLE, exactly one base_link actor rides on it, and every sensor
is one of ALLOWED and rides on that base_link actor; 1 otherwise (a camera, a LiDAR, a radar, 0.10.0's IMU or any other
sensor; a sensor on the ego itself, on another actor or on none; not exactly one ego or one base_link on it); 2 on an error
(the record says which), or when FILE cannot be written after the read (stderr says why, with the problems found).

DOES NOT SHOW: a sensor spawned after the read, or one the server does not list as an actor; that the two allowed sensors are
there (pubcheck10.py reads their topics); anything about rendering (a headless server renders nothing); any timing.
"""
from __future__ import annotations

import argparse
import datetime
import importlib
import json
import os
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
if str(REPO / "sdv" / "carla") not in sys.path:
    sys.path.insert(0, str(REPO / "sdv" / "carla"))
import frameset  # noqa: E402

HOST = "127.0.0.1"                        # WSL's loopback (follow10.py's)
PORT = 2000
VERSION = "1.0"
CLIENT_TIMEOUT_S = 20.0                    # follow10.py's
EGO_ROLE = "ego"                           # follow10.py's ROLE_NAME
BASE_LINK_TYPE = "util.actor.empty"        # the project client's base_link actor
BASE_LINK_NAME = "base_link"               # its ros_name, as the probes' clients named it (or its role_name)
ALLOWED = ("sensor.other.vehicle_status", "sensor.other.autoware_gnss")   # the two native sensors the project client spawns
NICE_INCREMENT = 10                        # a design value: well below a default-priority server, never fatal
# The calls this read-only client never makes, including the world-changing calls of 1.0's project client.
# The tests hold the source to this list.
FORBIDDEN = ("tick", "apply_settings", "load_world", "spawn_actor", "try_spawn_actor", "apply_control", "apply_physics_control",
             "set_target_velocity", "destroy", "get_trafficmanager", "on_tick",
             "set_transform", "set_target_angular_velocity", "set_publish_tf", "enable_for_ros")


def judge(sensors: List[Dict[str, Any]], egos: List[int], base_links: List[Dict[str, Any]]) -> List[str]:
    """Every problem with the world as read (pure). sensors: [{type_id, id, parent_id}]; egos: the ids of the actors of
    role_name EGO_ROLE; base_links: [{id, parent_id}] of the actors of BASE_LINK_TYPE named BASE_LINK_NAME."""
    out: List[str] = []
    base: Optional[int] = None
    if len(egos) != 1:
        out.append("%d actors carry role_name %s, not one" % (len(egos), EGO_ROLE))
    else:
        on_ego = [b["id"] for b in base_links if b.get("parent_id") == egos[0]]
        if len(on_ego) != 1:
            out.append("%d base_link actors (%s named %s) ride on the ego %s, not one" % (len(on_ego), BASE_LINK_TYPE, BASE_LINK_NAME, egos[0]))
        else:
            base = on_ego[0]
    for s in sensors:
        if s["type_id"] not in ALLOWED:
            out.append("a sensor of type %s (id %s) is not one of %s" % (s["type_id"], s["id"], ", ".join(ALLOWED)))
        if base is not None and s.get("parent_id") != base:
            out.append("the sensor %s (id %s) rides on actor %s, not the base_link actor %s on the ego"
                       % (s["type_id"], s["id"], s.get("parent_id"), base))
    return out


def utc_ms() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def lower_priority(renice: Callable[[int], int]) -> str:
    """This process's niceness raised by NICE_INCREMENT (recorded; a failure is recorded, never fatal)."""
    try:
        return "nice %d" % renice(NICE_INCREMENT)
    except Exception as e:  # noqa: BLE001 - recorded, never fatal
        return "not set: %s: %s" % (type(e).__name__, e)


def _named(attrs: Dict[str, Any], name: str) -> bool:
    return attrs.get("ros_name") == name or attrs.get("role_name") == name


def read_world(carla: Any, host: str, rec: Dict[str, Any]) -> None:
    """The one read after connecting, into rec (its versions, sensors, base_link actors, vehicles and problems)."""
    times = rec["times"]
    client = carla.Client(host, PORT)
    client.set_timeout(CLIENT_TIMEOUT_S)
    rec["client_version"] = client.get_client_version()
    rec["server_version"] = client.get_server_version()
    times["versions"] = utc_ms()
    world = client.get_world()
    times["world"] = utc_ms()
    world.wait_for_tick(CLIENT_TIMEOUT_S)        # one tick's snapshot first: an actor read at once may see no actor at all
    times["tick"] = utc_ms()
    actors = list(world.get_actors())
    times["actors"] = utc_ms()
    egos: List[int] = []
    for x in actors:
        t = str(x.type_id)
        attrs = dict(x.attributes)
        parent = x.parent
        parent_id = None if parent is None else int(parent.id)
        if t.startswith("sensor."):
            rec["sensors"].append({"type_id": t, "id": int(x.id), "parent_id": parent_id})
        elif t.startswith("vehicle."):
            rec["vehicles"].append({"type_id": t, "id": int(x.id), "role_name": attrs.get("role_name")})
            if attrs.get("role_name") == EGO_ROLE:
                egos.append(int(x.id))
        elif t == BASE_LINK_TYPE and _named(attrs, BASE_LINK_NAME):
            rec["base_link"].append({"type_id": t, "id": int(x.id), "parent_id": parent_id})
    rec["problems"] = judge(rec["sensors"], egos, rec["base_link"])
    if rec["client_version"] != VERSION or rec["server_version"] != VERSION:
        rec["problems"].append("client %r and server %r are not both %s" % (rec["client_version"], rec["server_version"], VERSION))


def main(argv: Optional[Sequence[str]] = None, *, carla: Any = None, renice: Optional[Callable[[int], int]] = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--host", default=HOST)
    a = ap.parse_args(argv)
    times: Dict[str, str] = {"start": utc_ms()}
    if a.host != HOST:
        print("sensors10.py: refused: the client connects to WSL's loopback, %s, only, not %r" % (HOST, a.host), file=sys.stderr)
        return 2
    if a.out.exists():
        print("sensors10.py: refused: %s exists" % a.out, file=sys.stderr)
        return 2
    if not a.out.absolute().parent.is_dir():
        print("sensors10.py: refused: %s: its folder is not a directory" % a.out, file=sys.stderr)
        return 2
    if not os.access(str(a.out.absolute().parent), os.W_OK | os.X_OK):
        print("sensors10.py: refused: %s: its folder is not writable by this user" % a.out, file=sys.stderr)
        return 2
    if frameset.inside_work_tree(a.out):
        print("sensors10.py: refused: %s lies inside a git work tree" % a.out, file=sys.stderr)
        return 2
    if carla is None:
        try:
            carla = importlib.import_module("carla")
        except ImportError as e:
            print("sensors10.py: refused: the carla 1.0 client is not importable here (run it in the client image under"
                  " LAUNCH_ENV): %s" % e, file=sys.stderr)
            return 2
    prio = lower_priority(renice if renice is not None else os.nice)
    rec: Dict[str, Any] = {"format": 1, "client_version": None, "server_version": None, "sensors": [], "base_link": [],
                           "vehicles": [], "problems": [], "error": None, "priority": prio, "times": times}
    try:
        read_world(carla, a.host, rec)
        rc = 0 if not rec["problems"] else 1
    except Exception as e:  # noqa: BLE001 - recorded; exit 2
        rec["error"] = "%s: %s" % (type(e).__name__, e)
        rc = 2
    times["end"] = utc_ms()
    try:
        a.out.write_text(json.dumps(rec, indent=1) + "\n", encoding="ascii")
    except OSError as e:
        print("sensors10.py: the record could not be written to %s: %s: %s" % (a.out, type(e).__name__, e), file=sys.stderr)
        rc = 2
    for p in rec["problems"]:
        print("sensors10.py: %s" % p, file=sys.stderr)
    print("sensors10.py: %s" % ("OK: no sensor but %s on the ego's base_link" % ", ".join(ALLOWED) if rc == 0 else "NOT OK (exit %d)" % rc))
    return rc


if __name__ == "__main__":
    sys.exit(main())
