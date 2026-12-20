#!/usr/bin/env python3
"""rerender10.py -- the re-render of a CARLA 1.0 take: the ego placed at the take's transforms on a rendering 1.0 server (sdv/carla10).

SDV Phase 9's CARLA 1.0 switch (its specification is in the project's local design notes, not in this tree). A drive
renders nothing: the server runs -nullrhi, and no camera rides on any actor. A 1.0 take (follow10.py's) records the
ego's transform every step, so its frames are made afterwards, by placing a vehicle of the take's blueprint at each
recorded transform on one fresh rendering 1.0 server, with two cameras on it, chase and front. It runs in a container of
the client image (images.json's carla10client, by ID) on the Linux boot, as `python3` under build_image.py's LAUNCH_ENV
(the venv's carla 1.0 first), with the export's tree mounted read-only, the take bound read-only at TAKE_DIR and an
empty output folder bound at OUT_DIR; it reaches the server on 127.0.0.1 only, where the server's ports are published.
Standard library and the tree's follow10.py and frameset.py only, and `carla` imported inside main, so the tests import
this module without it.

    usage: rerender10.py check --take DIR
           rerender10.py render --take DIR --out DIR [--host H] [--every N]

`check` reads the take alone and connects to nothing (exit 0 when it can be re-rendered, 2 when not); `render` re-renders
it.

REFUSED BEFORE CONNECTING (exit 2, nothing written): a take folder without follow10.py's four files (capture.json,
script.jsonl, steps.jsonl, take.sha256), or whose take.sha256 is not the three others' sums in sha256sum form, in
follow10.TAKE_FILES' order, and nothing else; a capture.json that is not follow10.py's passive form (FORMAT, MODE); a take
name that is not <yyyymmdd>-carla10-<n>[suffix] (follow10.name_problem: a 0.10.0 or Phase 7 take is never re-rendered on
1.0, nor a 1.0 take in another release's world); client and server not both 1.0 in the take; a vehicle other than
follow10.BLUEPRINT; a take that is not completed, or was refused, or holds errors; no world settings with a fixed step; no
front wheel's max_steer_angle; no map; no step; a step without follow10.STEP_KEYS, whose i is not its place, whose frame
is not the previous one's plus one, whose transform is not six finite numbers or whose steer is not a finite number in
[-1, 1]; capture.json's steps not the steps' number; a host other than 127.0.0.1; an output folder that does not exist, is
not writable, is not empty or lies inside a git work tree; a carla module that cannot be imported.

REFUSED AFTER CONNECTING (exit 1; frames.json and frames.sha256 are written, with the reason and no frame): client and
server not both 1.0; a world that already holds a vehicle or a sensor (the re-render needs a fresh server: nothing of a
drive, and no other client's camera), read on the world as found, before any load_world (a load would destroy what it
holds and hide it), and again after a load; the server's map not the take's, after one load_world of the take's map; the
settings, once applied, not reading back as synchronous at the take's fixed step with rendering on.

THE RENDER. The world is set synchronous at the take's fixed_delta_seconds with no_rendering_mode False, each read back.
The vehicle (the take's blueprint, role ROLE_NAME, never the drive's `ego`, and not registered for Autoware control) is
spawned SPAWN_LIFT_M above the first step's transform, physics is turned off, and two RGB cameras of WIDTH x HEIGHT ride
on it (VIEWS); no tick runs before the first step's transform is set, so no frame sees the lifted spawn. Then,
for every step in the take's order: the vehicle is set at that step's transform (x, y, z, roll, pitch, yaw: CARLA's frame,
as follow10.py recorded it), its front wheels are turned visually by set_wheel_steer_direction to the recorded steer times
the front wheel's max_steer_angle where the client has that call (no physics, so nothing drives; where the client also has
set_wheel_animation_override, it is turned on once first, as 1.0's server refuses the steer call without it), the world is ticked once,
and each camera's image of that tick's frame is awaited. Every EVERY-th step (from the first) each view's image is written
as an 8-bit RGB PNG, <view>/frame-<step>.png, with a band at the bottom carrying LABEL: SIMULATED and the CARLA credit, so
that every frame says what it is wherever it goes. No value is drawn on a frame but that label; frames.json gives per frame
the step, the take's frame and its simulated elapsed time, never a wall-clock value. A camera's image that does not come
within IMAGE_TIMEOUT_S, comes for a later frame, or is not WIDTH x HEIGHT fails the render. There is no pacing: in
synchronous mode the frames do not depend on wall time.

THE END. Whatever ended the render, the client's timeout is lowered to CLEANUP_TIMEOUT_S, the cameras are stopped and
destroyed, the vehicle is destroyed, the world is ticked once and its settings are put back as they were read at the start.
A cleanup call that times out, or a Ctrl-C or SIGTERM that comes during the cleanup, skips the server calls left (each is
named in errors as skipped; the run removes the server after); frames.json (FRAMES_KEYS) and frames.sha256 (every
file written, in sha256sum form, sorted by path) are written last. The last line on stdout is the verdict, one JSON object
(VERDICT_KEYS): "rendered" (exit 0), "refused" (1, or 2 before connecting, a usage error's too, with argparse's usage on
stderr), "failed" (1), "interrupted" (130 for a Ctrl-C, 143 for a SIGTERM, docker stop's signal: follow10.py's handler is
held for the render). -h prints argparse's help and exits 0, with no verdict. A server that runs out of memory ends the
render as a failure; it is a finding, never a cue for a lower quality.

DOES NOT SHOW: that a rendering 1.0 server answers, renders on the Linux boot or delivers its cameras' images as the tests'
stand-in does; that the wheels turn on 1.0; that 1.0 accepts the lifted spawn, or words a client time-out as libcarla
0.9.x does (when it does not, the cleanup makes each call, each bounded by CLEANUP_TIMEOUT_S); the drive itself: the
vehicle is placed, not driven, so no physics, Autoware, monitor or wheel and suspension state the take did not record is
in a frame; anything timed. A 1.0 frame is never set beside a 0.10.0 take or frame.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import math
import os
import queue
import signal
import struct
import sys
import zlib
from pathlib import Path
from typing import Any, Dict, List, NoReturn, Optional, Sequence, Tuple

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import follow10  # noqa: E402  (it puts sdv/carla and sdv/frame on the path)
import frameset  # noqa: E402

TAKE_DIR = Path("/sdv-take")           # inside the container: the run binds the take here, read-only
OUT_DIR = Path("/sdv-frames")          # inside the container: the run binds an empty folder here
HOST = "127.0.0.1"                     # the rendering server's ports are published on the loopback only
PORT = 2000
VERSION = follow10.VERSION             # "1.0": client and server
FORMAT = 1
TOOL = "rerender10.py"
ROLE_NAME = "rerender"                 # never the drive's `ego`: nothing on the server may read it as the drive's vehicle
CAMERA = "sensor.camera.rgb"
# Design values, each with its reason.
CLIENT_TIMEOUT_S = 120.0    # a fresh rendering server's load_world of Town10HD_Opt; every other call is far shorter
CLEANUP_TIMEOUT_S = 5.0     # a destroy, a tick or an apply_settings of a live server is far shorter; a dead one is not
                            # waited on for minutes while the owner's Ctrl-C or docker stop's grace runs out
SPAWN_LIFT_M = 0.5          # a spawn touching the road can be refused as a collision
IMAGE_TIMEOUT_S = 60.0      # one rendered image of each camera per tick, awaited after the tick
WIDTH, HEIGHT = 1280, 720   # the frames' size, a design value set on both cameras
EVERY = 2                   # one frame per this many steps of each view, from the first: every second step
PNG_LEVEL = 6               # zlib's default
FLOAT_TOL = 1e-9            # a double read back across the RPC
VIEWS: Dict[str, Dict[str, float]] = {          # the cameras' mounts on the vehicle (two views, chase and front)
    "chase": {"x": -7.0, "y": 0.0, "z": 3.0, "pitch": -12.0},     # behind and above the car
    "front": {"x": 0.6, "y": 0.0, "z": 1.55, "pitch": -2.0},      # at the windscreen, looking ahead
}
LABEL = "SIMULATED - CARLA 1.0 RE-RENDER - CARLA ASSETS CC-BY"
NOTE = "SIMULATED CARLA 1.0 frames (CARLA assets CC-BY), re-rendered from a 1.0 take's recorded transforms after the drive"
BAND_RGB = bytes((0, 0, 0))
TEXT_RGB = bytes((255, 255, 255))
# A 5 x 7 bitmap of every character LABEL uses (this file's own drawing), row by row from the top.
FONT: Dict[str, Tuple[str, ...]] = {
    "A": ("01110", "10001", "10001", "11111", "10001", "10001", "10001"),
    "B": ("11110", "10001", "10001", "11110", "10001", "10001", "11110"),
    "C": ("01110", "10001", "10000", "10000", "10000", "10001", "01110"),
    "D": ("11110", "10001", "10001", "10001", "10001", "10001", "11110"),
    "E": ("11111", "10000", "10000", "11110", "10000", "10000", "11111"),
    "I": ("01110", "00100", "00100", "00100", "00100", "00100", "01110"),
    "L": ("10000", "10000", "10000", "10000", "10000", "10000", "11111"),
    "M": ("10001", "11011", "10101", "10101", "10001", "10001", "10001"),
    "N": ("10001", "11001", "10101", "10011", "10001", "10001", "10001"),
    "R": ("11110", "10001", "10001", "11110", "10100", "10010", "10001"),
    "S": ("01111", "10000", "10000", "01110", "00001", "00001", "11110"),
    "T": ("11111", "00100", "00100", "00100", "00100", "00100", "00100"),
    "U": ("10001", "10001", "10001", "10001", "10001", "10001", "01110"),
    "Y": ("10001", "10001", "01010", "00100", "00100", "00100", "00100"),
    "0": ("01110", "10001", "10011", "10101", "11001", "10001", "01110"),
    "1": ("00100", "01100", "00100", "00100", "00100", "00100", "01110"),
    ".": ("00000", "00000", "00000", "00000", "00000", "01100", "01100"),
    "-": ("00000", "00000", "00000", "11111", "00000", "00000", "00000"),
    " ": ("00000", "00000", "00000", "00000", "00000", "00000", "00000"),
}
# The calls the re-render never makes: nothing is driven, controlled, registered for ROS or handed to a Traffic Manager.
FORBIDDEN = ("apply_control", "apply_physics_control", "set_autopilot", "get_trafficmanager", "set_target_velocity",
             "set_target_angular_velocity", "enable_for_ros", "add_impulse", "add_force", "set_publish_tf")
FRAMES_JSON = "frames.json"
FRAMES_SUMS = "frames.sha256"
FRAMES_KEYS = ("format", "tool", "note", "label", "take", "take_sha256", "map", "blueprint", "client_version", "server_version",
               "step_s", "width", "height", "every", "views", "wheel_steer", "frames", "completed", "refused", "errors",
               "rerender_sha256")
VERDICT_KEYS = ("tool", "verdict", "take", "why")
SIGNAL_VERDICT = "interrupted"
TIME_OUT_WORDS = "time-out"            # libcarla's client error when the server does not answer (0.9.x's wording)


class RenderRefused(RuntimeError):
    """The take, the output or the server cannot be re-rendered (the record says why)."""


def _sha256_file(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _finite(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(float(x))


def _verdict(verdict: str, take: Optional[str], why: Optional[str]) -> None:
    print(json.dumps(dict(zip(VERDICT_KEYS, (TOOL, verdict, take, why)))), flush=True)


class _Parser(argparse.ArgumentParser):
    """argparse's parser, but a usage error prints the refused verdict first (its subparsers are of this class too)."""

    def error(self, message: str) -> NoReturn:
        _verdict("refused", None, "usage: " + message)
        super().error(message)


class Take:
    """A take as read: its capture.json, its steps, the sha256 of its take.sha256 file, its fixed step and front wheel."""

    def __init__(self, capture: Dict[str, Any], steps: List[Dict[str, Any]], sums_sha256: str, step_s: float, max_steer: float):
        self.capture, self.steps, self.sums_sha256, self.step_s, self.max_steer = capture, steps, sums_sha256, step_s, max_steer
        self.name: str = capture["name"]


def _read_sums(take: Path) -> None:
    lines = (take / "take.sha256").read_text(encoding="ascii").splitlines()
    names = []
    for ln in lines:
        digest, sep, name = ln.partition("  ")
        if not sep or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
            raise RenderRefused("take.sha256's line %r is not in sha256sum form" % ln)
        names.append(name)
        if name in follow10.TAKE_FILES and _sha256_file(take / name) != digest:
            raise RenderRefused("take.sha256's sum of %s does not hold" % name)
    if tuple(names) != tuple(follow10.TAKE_FILES):
        raise RenderRefused("take.sha256 names %r, not follow10.py's %r" % (names, list(follow10.TAKE_FILES)))


def _step_problem(k: int, row: Any, prev_frame: Optional[int]) -> Optional[str]:
    if not isinstance(row, dict):
        return "step %d is not an object" % k
    missing = [key for key in follow10.STEP_KEYS if key not in row]
    if missing:
        return "step %d has no %s (follow10.py's step keys, the transform among them)" % (k, ", ".join(missing))
    if row["i"] != k:
        return "step %d: its i is %r" % (k, row["i"])
    frame = row["frame"]
    if not isinstance(frame, int) or isinstance(frame, bool) or (prev_frame is not None and frame != prev_frame + 1):
        return "step %d's frame %r is not the previous plus one" % (k, frame)
    tr = row["transform"]
    if not isinstance(tr, list) or len(tr) != 6 or not all(_finite(v) for v in tr):
        return "step %d's transform %r is not six finite numbers (x, y, z, roll, pitch, yaw)" % (k, tr)
    if not _finite(row["steer"]) or abs(float(row["steer"])) > 1.0:
        return "step %d's steer %r is not a finite number in [-1, 1]" % (k, row["steer"])
    if not _finite(row["elapsed_s"]):
        return "step %d's elapsed_s %r is not a finite number" % (k, row["elapsed_s"])
    return None


def read_take(take: Path) -> Take:
    """The take as read, or RenderRefused with every reason it cannot be re-rendered (the module docstring)."""
    for name in tuple(follow10.TAKE_FILES) + ("take.sha256",):
        if not (take / name).is_file():
            raise RenderRefused("the take %s has no %s (follow10.py's four files)" % (take, name))
    _read_sums(take)
    cap = json.loads((take / "capture.json").read_text(encoding="utf-8"))
    if not isinstance(cap, dict) or cap.get("format") != follow10.FORMAT or cap.get("mode") != follow10.MODE:
        raise RenderRefused("capture.json is not a passive take of follow10.py's form (format %r, mode %r)"
                            % (cap.get("format") if isinstance(cap, dict) else None, cap.get("mode") if isinstance(cap, dict) else None))
    tname = cap.get("name")
    problem: Optional[str] = (follow10.name_problem(tname) if isinstance(tname, str)
                              else "the take's name %r is not <yyyymmdd>-carla10-<n>[suffix]" % (tname,))
    if problem:
        raise RenderRefused("%s: only a 1.0 take is re-rendered on 1.0" % problem)
    if cap.get("client_version") != VERSION or cap.get("server_version") != VERSION:
        raise RenderRefused("the take's client %r and server %r are not both %s" % (cap.get("client_version"), cap.get("server_version"), VERSION))
    if cap.get("blueprint") != follow10.BLUEPRINT:
        raise RenderRefused("the take's vehicle is %r, not %s" % (cap.get("blueprint"), follow10.BLUEPRINT))
    if cap.get("completed") is not True or cap.get("refused") or cap.get("errors"):
        raise RenderRefused("the take is not a completed take (completed %r, refused %r, errors %r): only a completed take is"
                            " re-rendered" % (cap.get("completed"), cap.get("refused"), cap.get("errors")))
    ws = cap.get("world_settings")
    st: Any = ws[0].get("settings") if isinstance(ws, list) and ws and isinstance(ws[0], dict) else None
    fd: Any = st.get("fixed_delta_seconds") if isinstance(st, dict) else None
    if not _finite(fd) or float(fd) <= 0:
        raise RenderRefused("capture.json holds no world settings read with a fixed_delta_seconds above zero")
    pr = cap.get("physics_read")
    mx: Any = pr.get("max_steer_angle") if isinstance(pr, dict) else None
    if not isinstance(mx, list) or not mx or not _finite(mx[0]) or float(mx[0]) <= 0:
        raise RenderRefused("capture.json's physics_read holds no front wheel's max_steer_angle")
    if not isinstance(cap.get("map"), str) or not cap["map"]:
        raise RenderRefused("capture.json names no map")
    steps: List[Dict[str, Any]] = []
    prev: Optional[int] = None
    for k, line in enumerate((take / "steps.jsonl").read_text(encoding="ascii").splitlines()):
        row = json.loads(line)
        problem = _step_problem(k, row, prev)
        if problem:
            raise RenderRefused(problem)
        steps.append(row)
        prev = row["frame"]
    if not steps:
        raise RenderRefused("the take holds no step")
    if cap.get("steps") != len(steps):
        raise RenderRefused("capture.json's steps %r is not the %d lines of steps.jsonl" % (cap.get("steps"), len(steps)))
    return Take(cap, steps, _sha256_file(take / "take.sha256"), float(fd), float(mx[0]))


def out_problem(out: Path) -> Optional[str]:
    """Why `out` cannot take the frames, or None: an existing, writable, empty folder outside every git work tree."""
    if not out.is_dir():
        return "the output folder %s is not an existing folder: the run binds an empty one" % out
    if not os.access(str(out), os.W_OK | os.X_OK):
        return "the output folder %s is not writable by this user" % out
    if any(out.iterdir()):
        return "the output folder %s is not empty: frames are never written over" % out
    if frameset.inside_work_tree(out):
        return "the output folder %s lies inside a git work tree" % out
    return None


def label_scale(width: int) -> int:
    """The label's pixel scale for an image `width` wide: 3 at WIDTH."""
    return max(1, width // 400)


def band_height(width: int) -> int:
    """The label band's height in rows: the glyphs' seven rows with two rows of margin above and below, at the scale."""
    return 11 * label_scale(width)


def bgra_to_rgb(raw: bytes, width: int, height: int) -> bytearray:
    """A camera's BGRA buffer as RGB bytes, row by row."""
    if len(raw) != width * height * 4:
        raise ValueError("a %dx%d BGRA buffer is %d bytes, not %d" % (width, height, width * height * 4, len(raw)))
    rgb = bytearray(width * height * 3)
    rgb[0::3] = raw[2::4]
    rgb[1::3] = raw[1::4]
    rgb[2::3] = raw[0::4]
    return rgb


def draw_label(rgb: bytearray, width: int, height: int) -> None:
    """LABEL in TEXT_RGB on a BAND_RGB band across the bottom of the RGB image, in place (glyphs past the right edge clipped)."""
    s = label_scale(width)
    band = band_height(width)
    top = height - band
    rgb[3 * width * top:3 * width * height] = BAND_RGB * (width * band)
    x0, y0 = 2 * s, top + 2 * s
    for n, ch in enumerate(LABEL):
        for gy, bits in enumerate(FONT[ch]):
            for gx, bit in enumerate(bits):
                if bit != "1":
                    continue
                x = x0 + (6 * n + gx) * s
                if x + s > width:
                    continue
                for dy in range(s):
                    o = 3 * ((y0 + gy * s + dy) * width + x)
                    rgb[o:o + 3 * s] = TEXT_RGB * s


def _chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)


def png_rgb(rgb: bytes, width: int, height: int) -> bytes:
    """RGB bytes as a PNG: 8-bit RGB (colour type 2), not interlaced, IHDR, one IDAT, IEND, filter 0 on every row."""
    stride = 3 * width
    rows = b"".join(b"\x00" + bytes(rgb[r * stride:(r + 1) * stride]) for r in range(height))
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return frameset.PNG_SIGNATURE + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", zlib.compress(rows, PNG_LEVEL)) + _chunk(b"IEND", b"")


def frame_png(raw: bytes, width: int, height: int) -> bytes:
    """A camera's BGRA image as the labelled RGB PNG this file writes."""
    rgb = bgra_to_rgb(raw, width, height)
    draw_label(rgb, width, height)
    return png_rgb(rgb, width, height)


def to_transform(carla: Any, tr: Sequence[float]) -> Any:
    """follow10.py's transform (x, y, z, roll, pitch, yaw) as a carla.Transform."""
    x, y, z, roll, pitch, yaw = (float(v) for v in tr)
    return carla.Transform(carla.Location(x=x, y=y, z=z), carla.Rotation(pitch=pitch, yaw=yaw, roll=roll))


def wait_image(q: "queue.Queue[Any]", frame: int, view: str) -> Any:
    """The camera's image of `frame` (an earlier one is passed over; a later one, or none in time, fails the render)."""
    while True:
        try:
            im = q.get(timeout=IMAGE_TIMEOUT_S)
        except queue.Empty:
            raise RuntimeError("no image of frame %d from the %s camera within IMAGE_TIMEOUT_S" % (frame, view)) from None
        if int(im.frame) == frame:
            return im
        if int(im.frame) > frame:
            raise RuntimeError("the %s camera skipped frame %d (its next image is frame %d)" % (view, frame, im.frame))


def _settings_problems(s: Any, step_s: float) -> List[str]:
    out = []
    if s.synchronous_mode is not True:
        out.append("synchronous_mode %r" % (s.synchronous_mode,))
    fd = s.fixed_delta_seconds
    if not _finite(fd) or abs(float(fd) - step_s) > FLOAT_TOL:
        out.append("fixed_delta_seconds %r, not the take's %r" % (fd, step_s))
    if s.no_rendering_mode is not False:
        out.append("no_rendering_mode %r" % (s.no_rendering_mode,))
    return out


def _refuse_held(world: Any) -> None:
    held = sorted({a.type_id for a in world.get_actors() if a.type_id.startswith(("vehicle.", "sensor."))})
    if held:
        raise RenderRefused("the world already holds %s: the re-render needs a fresh server" % ", ".join(held))


def _timed_out(e: BaseException) -> bool:
    return isinstance(e, RuntimeError) and TIME_OUT_WORDS in str(e)


def _write_sums(out: Path) -> None:
    files = sorted(str(p.relative_to(out)).replace(os.sep, "/") for p in out.rglob("*") if p.is_file() and p.name != FRAMES_SUMS)
    (out / FRAMES_SUMS).write_text("".join("%s  %s\n" % (_sha256_file(out / f), f) for f in files), encoding="ascii", newline="\n")


def render(t: Take, out: Path, *, carla: Any, host: str, every: int) -> int:
    """One re-render (the module docstring). Returns 0 when it rendered, 1 when it was refused or failed, 130 on a Ctrl-C,
    143 on a SIGTERM (follow10.Terminated)."""
    rec: Dict[str, Any] = {k: None for k in FRAMES_KEYS}
    rec.update({"format": FORMAT, "tool": TOOL, "note": NOTE, "label": LABEL, "take": t.name, "take_sha256": t.sums_sha256,
                "map": t.capture["map"], "blueprint": t.capture["blueprint"], "step_s": t.step_s, "width": WIDTH, "height": HEIGHT,
                "every": every, "views": VIEWS, "frames": [], "completed": False, "errors": [],
                "rerender_sha256": _sha256_file(Path(__file__))})
    client: Any = None
    world: Any = None
    original: Any = None
    vehicle: Any = None
    cameras: List[Any] = []
    stopped: Optional[int] = None
    stop_line = ""
    try:
        client = carla.Client(host, PORT)
        client.set_timeout(CLIENT_TIMEOUT_S)
        rec["client_version"] = client.get_client_version()
        rec["server_version"] = client.get_server_version()
        if rec["client_version"] != VERSION or rec["server_version"] != VERSION:
            raise RenderRefused("client %r and server %r are not both %s" % (rec["client_version"], rec["server_version"], VERSION))
        world = client.get_world()
        _refuse_held(world)                 # on the world as found: a load_world would destroy a drive's actors and hide them
        if world.get_map().name != t.capture["map"]:
            world = client.load_world(t.capture["map"].split("/")[-1])
            if world.get_map().name != t.capture["map"]:
                raise RenderRefused("the server's map %r is not the take's %r after load_world" % (world.get_map().name, t.capture["map"]))
            _refuse_held(world)
        original = world.get_settings()
        s = world.get_settings()
        s.synchronous_mode, s.fixed_delta_seconds, s.no_rendering_mode = True, t.step_s, False
        world.apply_settings(s)
        problems = _settings_problems(world.get_settings(), t.step_s)
        if problems:
            raise RenderRefused("the world settings read back %s (synchronous_mode, fixed_delta_seconds, no_rendering_mode)"
                                % "; ".join(problems))
        lib = world.get_blueprint_library()
        bp = lib.find(t.capture["blueprint"])
        for k, v in (("role_name", ROLE_NAME), ("ros2_autoware_control", "false")):
            if bp.has_attribute(k):
                bp.set_attribute(k, v)
        first = list(t.steps[0]["transform"])
        first[2] = float(first[2]) + SPAWN_LIFT_M
        vehicle = world.spawn_actor(bp, to_transform(carla, first))
        vehicle.set_simulate_physics(False)
        queues: Dict[str, "queue.Queue[Any]"] = {}
        for view, m in VIEWS.items():
            cbp = lib.find(CAMERA)
            for k, v in (("image_size_x", str(WIDTH)), ("image_size_y", str(HEIGHT)), ("role_name", view)):
                cbp.set_attribute(k, v)
            cam = world.spawn_actor(cbp, carla.Transform(carla.Location(x=m["x"], y=m["y"], z=m["z"]), carla.Rotation(pitch=m["pitch"])),
                                    attach_to=vehicle)
            cameras.append(cam)
            q: "queue.Queue[Any]" = queue.Queue()
            cam.listen(q.put)
            queues[view] = q
        wheels: Any = getattr(carla, "VehicleWheelLocation", None)
        rec["wheel_steer"] = wheels is not None and hasattr(vehicle, "set_wheel_steer_direction")
        if rec["wheel_steer"] and hasattr(vehicle, "set_wheel_animation_override"):
            vehicle.set_wheel_animation_override(True)    # 1.0: the steer call is refused while the override is off
        for i, row in enumerate(t.steps):
            vehicle.set_transform(to_transform(carla, row["transform"]))
            if rec["wheel_steer"]:
                angle = float(row["steer"]) * t.max_steer
                vehicle.set_wheel_steer_direction(wheels.FL_Wheel, angle)
                vehicle.set_wheel_steer_direction(wheels.FR_Wheel, angle)
            frame = int(world.tick(CLIENT_TIMEOUT_S))
            for view in VIEWS:
                im = wait_image(queues[view], frame, view)
                if (int(im.width), int(im.height)) != (WIDTH, HEIGHT):
                    raise RuntimeError("the %s camera's image of frame %d is %dx%d, not the size set, %dx%d"
                                       % (view, frame, im.width, im.height, WIDTH, HEIGHT))
                if i % every == 0:
                    rel = "%s/frame-%06d.png" % (view, i)
                    (out / view).mkdir(exist_ok=True)
                    (out / rel).write_bytes(frame_png(bytes(im.raw_data), WIDTH, HEIGHT))
                    rec["frames"].append({"step": i, "take_frame": row["frame"], "elapsed_s": row["elapsed_s"], "view": view,
                                          "file": rel})
        rec["completed"] = True
    except RenderRefused as e:
        rec["refused"] = str(e)
    except KeyboardInterrupt as e:          # a Ctrl-C, or a SIGTERM as follow10.Terminated
        stopped, stop_line = follow10._stopped(e)
        rec["errors"].append(stop_line)
    except Exception as e:  # noqa: BLE001 - recorded in frames.json; the cleanup and the files follow
        rec["errors"].append("%s: %s" % (type(e).__name__, e))
    finally:
        cleanup: List[Tuple[str, Any]] = [("camera %s" % call, getattr(cam, call)) for cam in reversed(cameras)
                                          for call in ("stop", "destroy")]
        if vehicle is not None:
            cleanup.append(("vehicle destroy", vehicle.destroy))
        if original is not None:
            cleanup.append(("settings put back", lambda: (world.tick(CLEANUP_TIMEOUT_S), world.apply_settings(original))))
        if client is not None:
            cleanup.insert(0, ("client timeout", lambda: client.set_timeout(CLEANUP_TIMEOUT_S)))
        skip: Optional[str] = None          # set by a time-out or an interrupt: the server calls left are not made
        for what, call in cleanup:
            if skip is not None:
                rec["errors"].append("%s: skipped (%s)" % (what, skip))
                continue
            try:
                call()
            except KeyboardInterrupt as e:  # a Ctrl-C, or a SIGTERM as follow10.Terminated, during the cleanup
                code, line = follow10._stopped(e)
                if stopped is None:
                    stopped, stop_line = code, "%s, during the cleanup (%s)" % (line, what)
                rec["errors"].append("%s, during the cleanup (%s)" % (line, what))
                skip = "interrupted during the cleanup"
            except Exception as e:  # noqa: BLE001 - the cleanup's error is the record's
                rec["errors"].append("%s: %s: %s" % (what, type(e).__name__, e))
                if _timed_out(e):
                    skip = "the server did not answer within CLEANUP_TIMEOUT_S"
        if rec["refused"] or rec["errors"]:
            rec["completed"] = False
        (out / FRAMES_JSON).write_text(json.dumps(rec, indent=1) + "\n", encoding="utf-8", newline="\n")
        _write_sums(out)
    if stopped is not None:
        _verdict(SIGNAL_VERDICT, t.name, stop_line)
        return stopped
    if rec["refused"]:
        print("%s: refused: %s" % (TOOL, rec["refused"]), file=sys.stderr)
        _verdict("refused", t.name, rec["refused"])
        return 1
    if not rec["completed"]:
        _verdict("failed", t.name, "; ".join(rec["errors"]))
        return 1
    _verdict("rendered", t.name, None)
    return 0


def main(argv: Optional[Sequence[str]] = None, *, carla: Any = None) -> int:
    ap = _Parser(description=(__doc__ or "").split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check", help="read the take alone (connects to nothing)")
    c.add_argument("--take", type=Path, default=TAKE_DIR)
    r = sub.add_parser("render", help="re-render the take on the rendering 1.0 server")
    r.add_argument("--take", type=Path, default=TAKE_DIR)
    r.add_argument("--out", type=Path, default=OUT_DIR)
    r.add_argument("--host", default=HOST)
    r.add_argument("--every", type=int, default=EVERY, help="write one frame of each view per this many steps")
    a = ap.parse_args(argv)
    if a.cmd == "render" and a.every < 1:
        ap.error("--every must be a positive integer")
    try:
        t = read_take(a.take)
        if a.cmd == "check":
            _verdict("readable", t.name, None)
            return 0
        if a.host != HOST:
            raise RenderRefused("the client connects to the published ports on %s only, not %r" % (HOST, a.host))
        problem = out_problem(a.out)
        if problem:
            raise RenderRefused(problem)
    except (RenderRefused, OSError, ValueError) as e:
        print("%s: refused: %s" % (TOOL, e), file=sys.stderr)
        _verdict("refused", None, str(e))
        return 2
    if carla is None:
        try:
            carla = importlib.import_module("carla")
        except ImportError as e:
            why = "the carla 1.0 client is not importable here (run it in the client image under LAUNCH_ENV): %s" % e
            print("%s: refused: %s" % (TOOL, why), file=sys.stderr)
            _verdict("refused", None, why)
            return 2
    prev = signal.signal(signal.SIGTERM, follow10._on_sigterm)      # held for the render only (THE END)
    try:
        return render(t, a.out, carla=carla, host=a.host, every=a.every)
    finally:
        signal.signal(signal.SIGTERM, prev)


if __name__ == "__main__":
    sys.exit(main())
