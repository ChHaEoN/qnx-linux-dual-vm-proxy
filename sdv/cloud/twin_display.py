#!/usr/bin/env python3
"""twin_display.py -- the twin's collected vss shadow as the Display's telemetry record (sdv/cloud).

WHY
  `twin_view.py collect` leaves the twin's shadows on this PC as vss.json (local_twin.py's fold writes the same
  form from a local run). The Display (sdv/display) is the dashboard a person reads: its service serves the pages
  and reads one file, telemetry.json. This tool turns the collected document into that record, so the dashboard
  shows what the twin held. The Display's own service runs unchanged beside it; nothing of sdv/display is imported.

    python3 sdv/cloud/twin_display.py --in DIR --file telemetry.json [--hold SECONDS]
    python3 sdv/display/server.py --file telemetry.json          (the Display's own service, as its README has it)

  DIR      the directory of one collect (or one fold): vss.json is read once, at the start. Beside it only two
           small files are read: local-run.json (local_twin.py's mark, held to its one form) and car.json (which
           fleet car `collect --car` read, held to twin_view.py's cars). One of another form is a refusal, and so
           are the two together: the directory is then not one collect's or one fold's.
  FILE     the record, written whole through a temporary file and a rename, outside every work tree. A file that
           is there already is written over only when it is a record of this tool's own (its `source` starts with
           one of the two below); anything else there, another writer's record included, is a refusal.
  --hold   how long to keep the record fresh, in seconds (default: until interrupted; 0 writes one record and ends).

A SNAPSHOT, AND IT SAYS SO
  The values are the ones one collect read, not a live feed. The Display clears a value whose sample time is older
  than its limit, so a record that told the snapshot's true age would show an empty page. This tool therefore
  writes the same values again every WRITE_S with the writing time as their time, and says what they are in the one
  place the record has for it, `source`:

      replay:twin-snapshot=<YYYYMMDD>T<HHMM>Z      the account's twin, reported by the car at that UTC minute
      replay:local-run=<YYYYMMDD>T<HHMM>Z          a local run's fold (local-run.json lies in DIR), folded then
      replay:twin-snapshot=<...>Z/car=<K>          fleet car K's shadow (car.json lies in DIR); without it, car A's

  The Display's pages label any `replay:` source as replayed data that is not the vehicle, and the cluster page's
  diagnosis row prints the source whole. The times in the record are this tool's writing times and nothing else;
  the snapshot's time is the one in `source`. For the account's twin it is the time the car reported the oldest of the values
  shown, by the reply's metadata: a shadow keeps its last values for ever, so the time of the read would show a car that has
  been off for days as one of now. A reply without that time for each value shown is refused. A local run's fold holds no such
  time, so there it is the document's own `timestamp` when it has one, else vss.json's modification time.

THE FIELDS (sdv/display/mapping.yaml's confirmed and on-change rows that the twin's allowlist holds; a test holds the two equal)
  speed_kmh     Vehicle.Speed, as it is, 0 to 300
  gear          Vehicle.Powertrain.Transmission.CurrentGear: above 0 is D, below 0 is R, 0 is left out
  steering_deg  Vehicle.Chassis.Axle.Row1.SteeringAngle, as it is, -90 to 90
  hazard        Vehicle.Body.Lights.Hazard.IsSignaling: true is on, false is off, anything else is left out
  A leaf that is missing, null, no number (a bool is no number), not finite or outside its range is left out, never
  written as 0. Each field's `origin` is twin:<leaf>. No heartbeat is written: a snapshot proves no board alive.
  Mode, e-stop, battery and the Orin's temperature have no source in the twin and are left out.

EXIT  0 the record was written and the hold ended; 2 refused (one line on stderr that holds no value read), nothing
      written. A document with none of these fields is refused: an empty dashboard would say nothing.

Standard library only; redact.py is loaded by file for its work-tree check alone.

Does not demonstrate: a live view of anything (the values do not change while it runs); that the Display's pages
render the record (sdv/display's own tests hold its reader; a test here feeds this record to that reader); that
the collected document equals what the vehicle sent; anything of the account, which this tool never reaches.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import math
import os
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, NoReturn, Optional, Sequence, Tuple

HERE = Path(__file__).resolve().parent
VSS_FILE = "vss.json"
LOCAL_FILE = "local-run.json"          # local_twin.py's mark: the documents beside it are a local run's fold
LOCAL_MARK = {"local": True}           # its one form (local_twin.MARK_BYTES; a test holds the two equal)
CAR_FILE = "car.json"                  # twin_view.py's: which fleet car a collect read; absent for car A
FLEET_CARS = (2, 3)                    # twin_view.CARS without car A (a test holds the two equal)
SMALL_MAX_BYTES = 256
INPUT_MAX_BYTES = 65536
WRITE_S = 0.5                          # design: well under the Display's limit on a value's age
WRITE_WAIT_S = 0.25                    # how long one record may wait for Windows to allow its rename
TIME_MIN, TIME_MAX = 946684800, 4102444800          # 2000 to 2100, Unix seconds: any other time is no collect's

SPEED = "Vehicle.Speed"
GEAR = "Vehicle.Powertrain.Transmission.CurrentGear"
STEERING = "Vehicle.Chassis.Axle.Row1.SteeringAngle"
HAZARD = "Vehicle.Body.Lights.Hazard.IsSignaling"
LEAVES: Dict[str, str] = {"speed_kmh": SPEED, "gear": GEAR, "hazard": HAZARD, "steering_deg": STEERING}
RANGES: Dict[str, Tuple[float, float]] = {"speed_kmh": (0.0, 300.0), "steering_deg": (-90.0, 90.0)}
SOURCES = {False: "replay:twin-snapshot=", True: "replay:local-run="}


class DisplayError(Exception):
    pass


def _number(value: Any) -> bool:
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:                            # an integer no float holds
        return False


def fields_of(doc: Any) -> Dict[str, Any]:
    """The Display's fields the document's reported state holds, each by its own rule; anything else is left out."""
    state = doc.get("state") if isinstance(doc, dict) else None
    reported = state.get("reported") if isinstance(state, dict) else None
    if not isinstance(reported, dict):
        return {}
    out: Dict[str, Any] = {}
    for name in ("speed_kmh", "steering_deg"):
        value: Any = reported.get(LEAVES[name])
        if _number(value) and RANGES[name][0] <= value <= RANGES[name][1]:
            out[name] = value
    gear = reported.get(GEAR)
    if type(gear) is int and gear != 0 and -128 <= gear <= 127:
        out["gear"] = "D" if gear > 0 else "R"
    if type(reported.get(HAZARD)) is bool:
        out["hazard"] = "on" if reported[HAZARD] else "off"
    return {name: out[name] for name in LEAVES if name in out}


def collected_at(doc: Any, mtime: float) -> int:
    """When the snapshot was taken, Unix seconds: the reply's own timestamp, else the file's time; or a refusal."""
    stamp = doc.get("timestamp") if isinstance(doc, dict) else None
    t = stamp if type(stamp) is int else mtime
    if not _number(t) or not TIME_MIN <= t < TIME_MAX:
        raise DisplayError("the snapshot's time is not a time a collect could have (nothing was written)")
    return int(t)


def reported_at(doc: Any, fields: Dict[str, Any]) -> int:
    """When the car reported the oldest of `fields`, Unix seconds, by the reply's metadata; or a refusal."""
    stamps = []
    for name in fields:
        t: Any = doc
        for key in ("metadata", "reported", LEAVES[name], "timestamp"):
            t = t.get(key) if isinstance(t, dict) else None
        if type(t) is not int or not TIME_MIN <= t < TIME_MAX:
            raise DisplayError("%s does not say when the car reported a value: how old it is cannot be shown (nothing was "
                               "written)" % VSS_FILE)
        stamps.append(t)
    return min(stamps)


def source_of(t: int, local: bool, car: int = 0) -> str:
    """The record's source: what the values are, the UTC minute they are of, and the fleet car when it is
    not car A."""
    return SOURCES[bool(local)] + time.strftime("%Y%m%dT%H%MZ", time.gmtime(t)) + ("/car=%d" % car if car else "")


def ours(source: Any) -> bool:
    """Whether `source` is one this tool writes."""
    return isinstance(source, str) and source.startswith(tuple(SOURCES.values()))


def record(fields: Dict[str, Any], source: str, seq: int, now: float) -> Dict[str, Any]:
    """One v2 record of the snapshot's fields, written at `now`: no heartbeat, each origin its leaf."""
    rec: Dict[str, Any] = {"schema_version": 2, "seq": seq, "source": source, "timestamp": now}
    rec.update(fields)
    rec["sampled_at"] = {name: now for name in fields}
    rec["origin"] = {name: "twin:" + LEAVES[name] for name in fields}
    return rec


def _no_repeats(pairs: Any) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("a key twice")
        out[key] = value
    return out


def _constant(_name: str) -> Any:
    raise ValueError("not finite")


def _small(top: Path, name: str) -> Any:
    """The JSON value of the small file `name` in `top`; None when no such file is there; a refusal when it is there
    and cannot be read as one small JSON document."""
    path = top / name
    if not os.path.lexists(str(path)):
        return None
    try:
        with open(str(path), "rb") as f:
            data = f.read(SMALL_MAX_BYTES + 1)
        if len(data) > SMALL_MAX_BYTES:
            raise ValueError("too large")
        return json.loads(data.decode("utf-8"), object_pairs_hook=_no_repeats, parse_constant=_constant)
    except (OSError, ValueError, RecursionError):
        raise DisplayError("%s in --in is not the small file it should be: the directory may not be one collect's or one "
                           "fold's (nothing was written)" % name) from None


def marks(top: Path) -> Tuple[bool, int]:
    """(a local run's fold?, the fleet car or 0) by the two small files, each held to its one form."""
    local, car = _small(top, LOCAL_FILE), _small(top, CAR_FILE)
    if local is not None and (local != LOCAL_MARK or local.get("local") is not True):
        raise DisplayError("%s is not the mark of a local run (nothing was written)" % LOCAL_FILE)
    k: Any = car.get("car") if isinstance(car, dict) else None
    if car is not None and (set(car) != {"car"} or type(k) is not int or k not in FLEET_CARS):
        raise DisplayError("%s names no fleet car: the files beside it may not be one collect's (nothing was written)" % CAR_FILE)
    if local is not None and car is not None:
        raise DisplayError("%s and %s lie together: a fold is never a fleet car's (nothing was written)" % (LOCAL_FILE, CAR_FILE))
    return local is not None, int(k) if car is not None else 0


def load(in_dir: Any) -> Tuple[Dict[str, Any], str]:
    """(the fields, the source) of the collect in `in_dir`, or a refusal that names no value."""
    top = Path(str(in_dir))
    path = top / VSS_FILE
    try:
        if path.stat().st_size > INPUT_MAX_BYTES:
            raise DisplayError("%s is larger than a shadow document is (nothing was written)" % VSS_FILE)
        data, mtime = path.read_bytes(), path.stat().st_mtime
    except OSError as e:
        raise DisplayError("%s cannot be read from --in (%s)" % (VSS_FILE, e.strerror or type(e).__name__)) from None
    try:
        doc = json.loads(data.decode("utf-8"), object_pairs_hook=_no_repeats, parse_constant=_constant)
    except (ValueError, RecursionError):
        raise DisplayError("%s is not one JSON document without a repeated key (nothing was written)" % VSS_FILE) from None
    if not isinstance(doc, dict):
        raise DisplayError("%s is not a JSON object (nothing was written)" % VSS_FILE)
    fields = fields_of(doc)
    if not fields:
        raise DisplayError("%s holds none of the Display's fields with a value its rule takes (nothing was written)" % VSS_FILE)
    local, car = marks(top)
    return fields, source_of(collected_at(doc, mtime) if local else reported_at(doc, fields), local, car)


def may_write_over(out: Path) -> None:
    """A refusal when `out` is there and is not a record of this tool's own: another writer's record (the vehicle's
    egress, the Display's replay) is never written over, and neither is any other file."""
    if not os.path.lexists(str(out)):
        return
    try:
        with open(str(out), "rb") as f:
            data = f.read(INPUT_MAX_BYTES + 1)
        got = json.loads(data.decode("utf-8")) if len(data) <= INPUT_MAX_BYTES else None
    except (OSError, ValueError, RecursionError):
        got = None
    if not isinstance(got, dict) or not ours(got.get("source")):
        raise DisplayError("--file is there and is not a record this tool wrote: another writer's record is never written "
                           "over; name another file or remove it yourself (nothing was written)")


def write_atomic(path: Path, data: bytes, sleep: Callable[[float], None] = time.sleep) -> bool:
    """`data` over `path` whole (a temporary file of this process's own, a rename). False when Windows refused the
    rename for all of WRITE_WAIT_S (a reader held the file): that one record is skipped."""
    tmp = path.with_name("%s.%d.tmp" % (path.name, os.getpid()))
    tmp.write_bytes(data)
    deadline = time.monotonic() + WRITE_WAIT_S
    while True:
        try:
            os.replace(str(tmp), str(path))
            return True
        except PermissionError:
            if time.monotonic() >= deadline:
                try:
                    tmp.unlink()
                except OSError:
                    pass
                return False
            sleep(0.005)


def _work_tree_check() -> Callable[[Path], Optional[str]]:
    spec = importlib.util.spec_from_file_location("_sdv_cloud_redact_for_twin_display", str(HERE / "redact.py"))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    saved = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        sys.modules[spec.name] = mod
        spec.loader.exec_module(mod)
    finally:
        sys.dont_write_bytecode = saved
    check: Callable[[Path], Optional[str]] = mod.in_a_work_tree
    return check


def run(in_dir: Any, file_value: Any, hold: Optional[float], wall: Callable[[], float] = time.time,
        mono: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep) -> Tuple[str, int]:
    """Write the record now and again every WRITE_S until `hold` seconds have passed (None: until interrupted).
    Returns (the source, how many records were written)."""
    if hold is not None and (not _number(hold) or hold < 0 or hold > 86400):
        raise DisplayError("--hold is not a number of seconds from 0 to 86400 (nothing was written)")
    out = Path(os.path.abspath(str(file_value)))
    why = _work_tree_check()(out)
    if why:
        raise DisplayError("--file would lie %s: the record is written outside every work tree (nothing was written)" % why)
    if not out.parent.is_dir() or out.is_dir():
        raise DisplayError("--file is not a file in a directory that exists (nothing was written)")
    fields, source = load(in_dir)
    may_write_over(out)
    start, seq, written, last = mono(), 0, 0, 0.0
    while True:
        seq += 1
        now = max(wall(), last + 0.001)          # the Display refuses a record older than its last: never step back
        last = now
        data = (json.dumps(record(fields, source, seq, now), separators=(",", ":"), allow_nan=False) + "\n").encode("ascii")
        try:
            written += 1 if write_atomic(out, data, sleep) else 0
        except OSError as e:
            raise DisplayError("the record cannot be written (%s)" % (e.strerror or type(e).__name__)) from None
        if hold is not None and mono() - start >= hold:
            return source, written
        sleep(WRITE_S)


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:          # never argparse's echo of what was typed
        raise DisplayError("usage: twin_display.py --in DIR --file telemetry.json [--hold SECONDS]")


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = _Parser(add_help=False)
    ap.add_argument("--in", dest="in_dir", required=True)
    ap.add_argument("--file", required=True)
    ap.add_argument("--hold", type=float, default=None)
    try:
        a = ap.parse_args(list(sys.argv[1:] if argv is None else argv))
        print("twin_display: a snapshot, not a live view; writing until %s" % ("interrupted" if a.hold is None else "the hold ends"),
              flush=True)
        try:
            source, written = run(a.in_dir, a.file, a.hold)
        except KeyboardInterrupt:
            print("twin_display: stopped")
            return 0
    except DisplayError as e:
        print("twin_display: refused: %s" % e, file=sys.stderr)
        return 2
    print("twin_display: %s: %d records written" % (source, written))
    return 0


if __name__ == "__main__":
    sys.exit(main())
