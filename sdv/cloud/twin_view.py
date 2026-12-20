#!/usr/bin/env python3
"""twin_view.py -- the twin view: one static HTML page of what the twin holds of one car, for the PC.

WHAT THE PAGE IS
  One self-contained file, opened by file:// on this PC: the car's simulated vehicle values from the `vss` shadow, its
  `config` shadow's app image, scenario, update result, cockpit settings and cockpit link (desired and reported), and the
  release repository's statement tags with their digests. Nothing listens, nothing is uploaded, nothing is served:
  the page has no script, no form, no external URL and inline CSS only, and a Content-Security-Policy that
  allows nothing but that CSS. The car is named as twinctl numbers its cars and nothing else: car A (the twin's own
  thing), car B (2) and car C (3); which board or machine runs as that car, the page does not say.

TWO HALVES
  render --in DIR --out FILE --state-dir STATE
      Pure and offline: the standard library and the tree's own modules (redact.py and the scanner it wraps, status.py
      and spool.py, cockpit_table.py, each loaded by file); twinctl and cockpit_agent.py are never loaded (the agent
      imports subprocess through vhal_launch; its three link names are held equal here by a test). It reads
      DIR/vss.json, DIR/config.json and DIR/releases.json (the two shadow documents and `ecr list-images` on
      sdv-twin/releases, as collect writes them) and DIR/car.json when it is there ({"car": K}: which car collect read;
      without it the two shadows are car A's), and, in this order:
        1. redacts each document whole (redact.redact_json, with the literals of STATE: redact.load_literals);
        2. parses it, and keeps only the allowlisted fields below, each value held to its own rule;
        3. builds the page, every value HTML-escaped;
        4. holds the whole page to redact's scanner with the same literals: anything it still finds refuses the page;
        5. only then writes FILE (a temporary name beside it, then a rename).
      A refusal writes nothing, and an earlier page at FILE stays as it was. FILE is required, has no default, and is
      refused inside a work tree (redact.in_a_work_tree). Encoded text in an input (a base64 block) refuses the render
      whole: redact.py refuses such text and never masks it.
  collect --out DIR [--state-dir STATE] [--car K]
      The live read, for an MFA session already planned: twinctl.py loaded by file, read only. The twin's
      state is built as twinctl builds it (its Twin, the names held by hold_names, the literals loaded), require_operator
      is called first, the runner is disarmed again at once, and then three reads go out and nothing else:
      get-thing-shadow for `vss` and `config` of one thing and ecr list-images on sdv-twin/releases. The thing is the
      twin's own (car A), or with --car K fleet car K's, 2 or 3 as twinctl's --car; a car the names file gives no
      thing is refused before any call. With --car, DIR/car.json says which car was read; without it none is left
      there, so that render labels what was read and nobody types it. DIR must be a directory inside STATE (TWIN_STATE
      when --state-dir is not given), by its path as given and by its path with every link resolved: the raw replies
      stay there, unredacted, outside every work tree, and render reads them from there. A read that finds nothing
      refuses the collect, and nothing is written to DIR. The files are each written to a temporary name first and
      only then renamed into place; when that fails the temporary files are removed and the refusal says that DIR may
      hold files of two collects. While the renames go on, DIR/car.json names no car, so render refuses what a failed
      or stopped collect leaves. One collect at a time into a DIR: no lock holds off a second. In this tree collect
      runs only on the cloud tests' stand-in (tests/twin_stub_aws.py).

THE ALLOWLIST (owned here; anything else is dropped and mentioned nowhere, on the page or in a line printed)
  vss reported   the seven simulated vehicle values of VSS_FIELDS, each on channel S of
                 sdv/connector/twin_allowlist.json: a number only when finite, the gear only an int, the hazard only a
                 bool; a number and the gear only inside the leaf's design range (VSS_RANGE; the gear's is int8, the
                 catalogue's datatype). The numeric cells are the one channel redaction never masks (redact_json masks
                 strings), so the range is what keeps a timestamp, a count or an account-shaped run out of them.
  config         reported image_id (sha256: and 64 lower-case hex, spool.image_id_ok), scenario (spool.scenario_ok),
                 result (one of status.RESULTS); desired image_id; the twelve cockpit keys of cockpit_table, desired and
                 reported, each value through cockpit_table.allowed_value; a temperature that reads back as a whole JSON
                 number (22 for 22.0: the service may give a whole float back so) is taken as that float and shown as one;
                 cockpit_link (cockpit_agent's LINK_KEY), up or down. A row is shown when either side is present and
                 holds a value its rule takes. Never rate_hz, paths, cockpit_last or any other key.
  releases       each tag rel-NNNN or test-NNNN (four or more digits) with its digest (sha256: and 64 lower-case hex).
  No timestamp, shadow version, count, rate, size or push time anywhere on the page (system figures).

EXIT  0 the page or the replies are written; 2 refused (a line on stderr that holds no value read and no path: a
      command line that is not one of the forms gets one fixed line, never argparse's echo of what was typed, and once
      the literals are loaded the line is held to the redactor with them; when it refuses, only that a refusal came is
      printed).

Does not demonstrate: anything of the account (nothing here ran against AWS; collect ran on the stand-in, whose replies
are the cloud tests' reading of the documentation); more than one car on a page; the last uploaded drive (Athena is
not read); that the page's values are current (it is a snapshot of one collect).
"""
from __future__ import annotations

import argparse
import html
import importlib.util
import json
import math
import os
import re
import sys
import types
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, NoReturn, Optional, Sequence, Tuple

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
INPUTS = ("vss.json", "config.json", "releases.json")
CAR_FILE = "car.json"                           # which fleet car the shadows are of; absent for car A
UNFINISHED = b"{}\n"                            # what car.json holds while a collect writes: it names no car, and render refuses it
# How a page names the car read, by twinctl's numbers: 0 its own thing, then twinctl's FLEET_CARS (held equal by a test:
# render and the command line load no twinctl).
CARS: Dict[int, Tuple[str, str]] = {0: ("car A", "the twin's own thing"), 2: ("car B", "fleet car 2"), 3: ("car C", "fleet car 3")}
INPUT_MAX_BYTES = 1 << 20                       # a design value: a shadow document is at most 8 KB, a listing a few KB


def _by_file(name: str, path: Path) -> Any:
    """A module of this tree by its file, its own directory on the path while it loads (its plain imports are its
    neighbours), and no bytecode written beside it."""
    spec = importlib.util.spec_from_file_location(name, str(path))
    if spec is None or spec.loader is None:
        raise ImportError("no module at %s" % path.name)
    mod = importlib.util.module_from_spec(spec)
    saved_path, saved_bytecode = list(sys.path), sys.dont_write_bytecode
    sys.path.insert(0, str(path.parent))
    sys.dont_write_bytecode = True
    try:
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
    finally:
        sys.path[:] = saved_path
        sys.dont_write_bytecode = saved_bytecode
    return mod


REDACT = _by_file("_sdv_twin_view_redact", HERE / "redact.py")
STATUS = _by_file("_sdv_twin_view_status", REPO / "sdv" / "connector" / "status.py")
# cockpit_agent.py is not loaded: it imports subprocess (through vhal_launch), which render must not. Its link
# names are copied here and held equal to the agent's by tests/test_sdv_cloud_twin_view.py.
COCKPIT = types.SimpleNamespace(ct=_by_file("_sdv_twin_view_cockpit_table", REPO / "sdv" / "aaos" / "cockpit_table.py"),
                                LINK_UP="up", LINK_DOWN="down", LINK_KEY="cockpit_link")
_TWINCTL: List[Any] = []
_LITERALS: List[Any] = []                       # the literals once render or collect loaded them: main's refusal lines use them


def twinctl() -> Any:
    """twinctl.py, by its file, the first time collect needs it: render never loads it."""
    if not _TWINCTL:
        _TWINCTL.append(_by_file("_sdv_twin_view_twinctl", HERE / "twinctl.py"))
    return _TWINCTL[0]


class ViewError(Exception):
    """A refusal of this file's own. Its text holds no value read and no path."""


# ------------------------------------------------------------------------------------------- the allowlist and its rules

def number_ok(value: Any) -> bool:
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


def gear_ok(value: Any) -> bool:
    return type(value) is int


def bool_ok(value: Any) -> bool:
    return type(value) is bool


VSS_RULES: Dict[str, Callable[[Any], bool]] = {"number": number_ok, "gear": gear_ok, "bool": bool_ok}
# (path, label, unit, kind): the seven simulated vehicle values, in the frozen allowlist's order; the unit is the
# allowlist file's, and stands in the label
VSS_FIELDS: Tuple[Tuple[str, str, str, str], ...] = (
    ("Vehicle.DualVm.Motion.LongitudinalVelocity", "Longitudinal velocity (m/s)", "m/s", "number"),
    ("Vehicle.Speed", "Speed (km/h)", "km/h", "number"),
    ("Vehicle.Acceleration.Longitudinal", "Longitudinal acceleration (m/s^2)", "m/s^2", "number"),
    ("Vehicle.Chassis.Axle.Row1.SteeringAngle", "Steering angle (degrees)", "degrees", "number"),
    ("Vehicle.AngularVelocity.Yaw", "Yaw rate (degrees/s)", "degrees/s", "number"),
    ("Vehicle.Powertrain.Transmission.CurrentGear", "Current gear", "", "gear"),
    ("Vehicle.Body.Lights.Hazard.IsSignaling", "Hazard lights signalling", "", "bool"),
)
# (low, high) of each number leaf and of the gear: a design value of what a simulated value of the leaf can hold, not a
# reading. The gear's is int8, the datatype twin_allowlist.json gives it. The hazard, a bool, has none.
VSS_RANGE: Dict[str, Tuple[float, float]] = {
    "Vehicle.DualVm.Motion.LongitudinalVelocity": (-100.0, 100.0),
    "Vehicle.Speed": (-400.0, 400.0),
    "Vehicle.Acceleration.Longitudinal": (-100.0, 100.0),
    "Vehicle.Chassis.Axle.Row1.SteeringAngle": (-1080.0, 1080.0),
    "Vehicle.AngularVelocity.Yaw": (-1000.0, 1000.0),
    "Vehicle.Powertrain.Transmission.CurrentGear": (-128, 127),
}


def in_range(path: str, value: Any) -> bool:
    """Whether a value that passed its leaf's rule lies inside the leaf's design range; a leaf with none (the hazard)
    takes any value its rule took."""
    if path not in VSS_RANGE:
        return VSS_KIND.get(path) == "bool"
    low, high = VSS_RANGE[path]
    return bool(low <= value <= high)


CT = COCKPIT.ct
LINK = (COCKPIT.LINK_UP, COCKPIT.LINK_DOWN)
COCKPIT_KEYS: Tuple[str, ...] = tuple(e.key for e in CT.ENTRIES)
CONFIG_REPORTED: Tuple[str, ...] = ("image_id", "scenario", "result") + COCKPIT_KEYS + (COCKPIT.LINK_KEY,)
CONFIG_DESIRED: Tuple[str, ...] = ("image_id",) + COCKPIT_KEYS + (COCKPIT.LINK_KEY,)
CONFIG_LABELS: Dict[str, str] = dict({"image_id": "App image", "scenario": "Scenario", "result": "Last update",
                                      COCKPIT.LINK_KEY: "Cockpit link"}, **{e.key: e.label for e in CT.ENTRIES})
RELEASE_TAG = re.compile(r"(rel|test)-[0-9]{4,}")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
RELEASE_LABELS = {"rel": "release", "test": "test"}


def config_ok(key: str, value: Any) -> bool:
    """Whether `value` is one the config key may show: each key by its own rule."""
    if key == "image_id":
        return bool(STATUS.spool.image_id_ok(value))
    if key == "scenario":
        return bool(STATUS.spool.scenario_ok(value))
    if key == "result":
        return isinstance(value, str) and value in STATUS.RESULTS
    if key == COCKPIT.LINK_KEY:
        return isinstance(value, str) and value in LINK
    entry = CT.BY_KEY.get(key)
    value = whole_temp(entry, value)
    return entry is not None and bool(CT.allowed_value(entry, value))


def whole_temp(entry: Any, value: Any) -> Any:
    """A temperature given back as a whole JSON number (22) as the float it stands for (22.0), which the grid then
    judges; any other value as it came."""
    if entry is not None and entry.kind == "temp" and type(value) is int:
        try:
            return float(value)
        except OverflowError:
            return None
    return value


def shown(value: Any) -> str:
    """A value that passed its rule, as the page writes it: a bool as true or false, a cockpit code as hex."""
    if type(value) is bool:
        return "true" if value else "false"
    if type(value) is float:
        return repr(value)
    return str(value)


def _obj(doc: Any, *path: str) -> Dict[str, Any]:
    for key in path:
        doc = doc.get(key) if isinstance(doc, dict) else None
    return doc if isinstance(doc, dict) else {}


def keep(fields: Mapping[str, Any], allow: Sequence[str], ok: Callable[[str, Any], bool]) -> Dict[str, Any]:
    """The allowlisted keys of `fields` whose value passes its rule, in the allowlist's order; nothing else."""
    return {k: fields[k] for k in allow if k in fields and ok(k, fields[k])}


VSS_KIND = {path: kind for path, _label, _unit, kind in VSS_FIELDS}
VSS_LABELS = {path: label for path, label, _unit, _kind in VSS_FIELDS}


def vss_ok(path: str, value: Any) -> bool:
    """The leaf's rule first (so that the range compares numbers only), then its design range."""
    return VSS_RULES[VSS_KIND[path]](value) and in_range(path, value)


def vss_rows(doc: Any) -> List[Tuple[str, str, str]]:
    """(label, path, value) for each allowlisted vss leaf the reported state holds with a value its rule takes. What
    keep() returns is all that is shown: the allowlist is held in that one place."""
    got = keep(_obj(doc, "state", "reported"), [p for p, _l, _u, _k in VSS_FIELDS], vss_ok)
    return [(VSS_LABELS.get(path, path), path, shown(value)) for path, value in got.items()]


def _cell(key: str, value: Any) -> str:
    if key in COCKPIT_KEYS and CT.BY_KEY[key].kind == "enum":
        return "0x%02x" % value
    if key in COCKPIT_KEYS and CT.BY_KEY[key].kind == "temp":
        return shown(whole_temp(CT.BY_KEY[key], value))
    return shown(value)


def config_rows(doc: Any) -> List[Tuple[str, str, str, str]]:
    """(label, key, desired, reported) for each allowlisted config key one side holds with a value its rule takes, the
    reported side's keys first; as in vss_rows, what keep() returns is all that is shown."""
    desired = keep(_obj(doc, "state", "desired"), CONFIG_DESIRED, config_ok)
    reported = keep(_obj(doc, "state", "reported"), CONFIG_REPORTED, config_ok)
    rows = []
    for key in list(reported) + [k for k in desired if k not in reported]:
        rows.append((CONFIG_LABELS.get(key, key), key, _cell(key, desired[key]) if key in desired else "-",
                     _cell(key, reported[key]) if key in reported else "-"))
    return rows


def release_rows(doc: Any) -> List[Tuple[str, str, str]]:
    """(label, tag, digest) for each listed image whose tag is rel-NNNN or test-NNNN and whose digest is a sha256."""
    items = doc.get("imageIds") if isinstance(doc, dict) else None
    rows = []
    for item in items if isinstance(items, list) else []:
        tag = item.get("imageTag") if isinstance(item, dict) else None
        digest = item.get("imageDigest") if isinstance(item, dict) else None
        if isinstance(tag, str) and isinstance(digest, str) and RELEASE_TAG.fullmatch(tag) and DIGEST.fullmatch(digest):
            rows.append((RELEASE_LABELS[tag.split("-", 1)[0]], tag, digest))
    return sorted(set(rows), key=lambda r: r[1])


# ------------------------------------------------------------------------------------------- the page

def esc(text: str) -> str:
    return html.escape(text, quote=True)


HEAD = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>The twin view: @CAR@</title>
<style>
  body { margin: 0; padding: 40px 56px; background: #0d0c16; color: #e8e6f2; font-family: system-ui, sans-serif; }
  .kicker { font-family: ui-monospace, monospace; font-size: 13px; letter-spacing: 0.16em; color: #b9a2ff; }
  h1 { margin: 6px 0 4px; font-size: 32px; font-weight: 600; }
  .lead { margin: 0 0 28px; font-size: 15px; color: #a8a4bc; max-width: 900px; }
  section { margin: 0 0 30px; padding: 20px 26px; border: 1px solid #4a3f78; border-radius: 14px; background: #100f18; }
  h2 { margin: 0 0 12px; font-family: ui-monospace, monospace; font-size: 15px; letter-spacing: 0.14em; color: #b9a2ff; }
  table { border-collapse: collapse; width: 100%; }
  th { text-align: left; font-weight: 400; font-size: 12px; letter-spacing: 0.12em; color: #8a86a0; padding: 6px 8px; }
  td { padding: 8px; border-top: 1px solid #2a2640; vertical-align: baseline; }
  td.l { font-size: 15px; color: #c9c5da; }
  td.k { font-family: ui-monospace, monospace; font-size: 13px; color: #8a86a0; }
  td.v { font-family: ui-monospace, monospace; font-size: 17px; color: #f5f2ff; }
  .foot { font-size: 13px; color: #8a86a0; }
</style>
</head>
<body>
<div class="kicker">THE TWIN, READ BACK ON THIS PC</div>
<h1>The twin's @CAR@</h1>
<p class="lead">What the twin holds of @CAR@ (@THING@): its vss and config shadows, and the release repository's statement
tags, as one collect read them. Simulated vehicle values and functional state only. It is a local file; nothing listens and
nothing is served.</p>
"""
TAIL = """<p class="foot">A snapshot of one collect, not a live view. Fields outside the view's allowlist are not shown.</p>
</body>
</html>
"""


def _section(sid: str, title: str, heads: Sequence[str], rows: Sequence[Sequence[str]]) -> str:
    out = ['<section id="%s">' % sid, "<h2>%s</h2>" % esc(title), "<table>",
           "<tr>" + "".join("<th>%s</th>" % esc(h) for h in heads) + "</tr>"]
    for row in rows:
        out.append('<tr><td class="l">%s</td><td class="k">%s</td>%s</tr>'
                   % (esc(row[0]), esc(row[1]), "".join('<td class="v">%s</td>' % esc(v) for v in row[2:])))
    out += ["</table>", "</section>"]
    return "\n".join(out) + "\n"


def build_page(vss: Sequence[Sequence[str]], config: Sequence[Sequence[str]], releases: Sequence[Sequence[str]], car: int = 0) -> str:
    """The page of car `car` from the rows the allowlist kept; every label, key and value is escaped here."""
    name, thing = CARS[car]
    return (HEAD.replace("@CAR@", esc(name)).replace("@THING@", esc(thing))
            + _section("vss", "VEHICLE: THE VSS SHADOW, REPORTED", ("signal", "leaf", "value"), vss)
            + _section("config", "CONFIGURATION: THE CONFIG SHADOW", ("setting", "key", "desired", "reported"), config)
            + _section("releases", "RELEASES: SDV-TWIN/RELEASES", ("statement", "tag", "digest"), releases)
            + TAIL)


# ------------------------------------------------------------------------------------------- render

def _no_repeats(pairs: List[Tuple[str, Any]]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("a key twice")
        out[key] = value
    return out


def _parse(name: str, data: bytes, literals: Any) -> Any:
    if len(data) > INPUT_MAX_BYTES:
        raise ViewError("%s is larger than an input of the view is" % name)
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise ViewError("%s is not UTF-8" % name) from None
    try:
        clean = REDACT.redact_json(text, literals)
    except REDACT.RedactError as e:
        raise ViewError("%s: %s" % (name, e)) from None
    try:
        doc = json.loads(clean, object_pairs_hook=_no_repeats)
    except ValueError:
        raise ViewError("%s holds a key twice in one object" % name) from None
    if not isinstance(doc, dict):
        raise ViewError("%s is not a JSON object" % name)
    return doc


def car_of(texts: Mapping[str, bytes], literals: Any) -> int:
    """The car the inputs are of, by the file collect leaves for a fleet car: that form and nothing else, or a refusal."""
    if CAR_FILE not in texts:
        return 0
    doc = _parse(CAR_FILE, texts[CAR_FILE], literals)
    car = doc.get("car")
    if set(doc) != {"car"} or type(car) is not int or car not in CARS or car == 0:
        raise ViewError("%s names no fleet car: the files beside it may not be one collect's; collect again" % CAR_FILE)
    return car


def page_of(texts: Mapping[str, bytes], literals: Any) -> str:
    """The page from the inputs' bytes: each redacted, parsed and held to the allowlist."""
    docs = {name: _parse(name, texts[name], literals) for name in INPUTS}
    return build_page(vss_rows(docs["vss.json"]), config_rows(docs["config.json"]), release_rows(docs["releases.json"]),
                      car_of(texts, literals))


def page_findings(page: str, literals: Any) -> List[str]:
    """What redact's scanner still finds in the page, by the shape's name only."""
    return sorted({label for label, _tok in REDACT.SCANNER.findings(page, False, literals.values)})


def write_page(out: Path, page: str) -> None:
    tmp = out.with_name("." + out.name + ".tmp")
    try:
        tmp.write_bytes(page.encode("ascii"))
        os.replace(str(tmp), str(out))
    except OSError as e:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise ViewError("the page cannot be written (%s)" % (e.strerror or type(e).__name__)) from None


def render(in_dir: Any, out_value: Any, state_dir: Any) -> None:
    out = Path(os.path.abspath(str(out_value)))
    why = REDACT.in_a_work_tree(out)
    if why:
        raise ViewError("--out would lie %s: the page is written outside every work tree (nothing was written)" % why)
    if not out.parent.is_dir() or out.is_dir():
        raise ViewError("--out is not a file in a directory that exists (nothing was written)")
    literals = REDACT.load_literals(state_dir)
    _LITERALS[:] = [literals]
    texts: Dict[str, bytes] = {}
    for name in INPUTS + (CAR_FILE,):
        path = Path(str(in_dir)) / name
        try:
            texts[name] = path.read_bytes()
        except OSError as e:
            if name == CAR_FILE and isinstance(e, FileNotFoundError) and not os.path.lexists(str(path)):
                continue                        # no file is car A; a link that leads nowhere is not no file
            raise ViewError("%s cannot be read from --in (%s)" % (name, e.strerror or type(e).__name__)) from None
    page = page_of(texts, literals)
    left = page_findings(page, literals)
    if left:
        raise ViewError("the page still holds what the scanner refuses (%s): nothing was written" % ", ".join(left))
    write_page(out, page)


# ------------------------------------------------------------------------------------------- collect

def _under(path: str, top: str) -> bool:
    p, t = os.path.normcase(path), os.path.normcase(top).rstrip(os.sep)
    return p.startswith(t + os.sep) and p != t


def _inside(path: Path, top: Path) -> bool:
    """`path` below `top` by the text as given, and again with every link of both resolved: a link inside the state
    directory that leads out of it does not take the raw replies out with it."""
    return _under(str(path), str(top)) and _under(os.path.realpath(str(path)), os.path.realpath(str(top)))


def collect_calls(TW: Any, t: Any, car: int = 0) -> List[Tuple[str, Any]]:
    """The three reads, by the file each reply goes to: twinctl's own calls, never one of its writes. The shadows are the
    twin's own thing's, or fleet car `car`'s."""
    return [("vss.json", TW.c_shadow_read(t, "vss", car)), ("config.json", TW.c_shadow_read(t, "config", car)),
            ("releases.json", TW.c_images(TW.RELEASES_REPOSITORY))]


def collect(out_value: Any, state_value: Any, car: int = 0) -> None:
    TW = twinctl()
    if not state_value:
        raise ViewError("no state directory: --state-dir or TWIN_STATE, a directory outside every work tree")
    state_dir = TW.outside(state_value, "state directory")
    out = Path(os.path.abspath(os.path.expanduser(str(out_value))))
    if not _inside(out, state_dir):
        raise ViewError("--out is not a directory inside the state directory: the raw replies stay there (nothing was read)")
    why = REDACT.in_a_work_tree(out / "x")
    if why:
        raise ViewError("--out would lie %s (nothing was read)" % why)
    t = TW.Twin(state_dir, None, False)
    TW.hold_names(t, "collect", False)
    if car and car not in t.n.fleet:
        raise ViewError("the names file gives no thing for that car (TWIN_FLEET_THING_%d): nothing was read" % car)
    t.load_literals()
    _LITERALS[:] = [REDACT.load_literals(state_dir)]
    TW.require_operator(t)
    t.aws.armed = False                         # require_operator arms the runner for writes: collect sends none
    data: Dict[str, bytes] = {}
    for name, call in collect_calls(TW, t, car) if car else collect_calls(TW, t):
        if call.write:
            raise ViewError("a call that changes the account was reached: nothing more was sent")
        outfile = Path(call.args[-1]) if call.op == "get-thing-shadow" else None
        if outfile is not None and outfile.exists():
            outfile.unlink()
        got = t.aws.read(call)
        if got is None:
            raise ViewError("%s: the read found nothing there (nothing was written)" % name[:-5])
        data[name] = outfile.read_bytes() if outfile is not None else (json.dumps(got, indent=1, sort_keys=True) + "\n").encode("utf-8")
    if car:
        data[CAR_FILE] = (json.dumps({"car": car}) + "\n").encode("ascii")
    try:
        out.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise ViewError("--out cannot be made a directory (%s): the reads went out, and nothing was written to it"
                        % type(e).__name__) from None
    write_replies(out, data)


def write_replies(out: Path, data: Mapping[str, bytes]) -> None:
    """The replies, and the car's file for a fleet car, each to a temporary name first, and only when all stand renamed
    into place. Before the first rename a car's file that render refuses (UNFINISHED) takes the place of any earlier one;
    the car's own replaces it last, or for car A it is taken away last. So a write that failed or was stopped on the way
    leaves files that render refuses, never one car's values under another's name. When a step fails every temporary
    file is removed and the refusal says that DIR may hold files of two collects. One collect at a time into a DIR:
    nothing here holds off a second one, and the two could mix."""
    names = INPUTS + ((CAR_FILE,) if CAR_FILE in data else ())
    mark = out / ("." + CAR_FILE + ".mark.tmp")
    tmps = [(mark, out / CAR_FILE)] + [(out / ("." + name + ".tmp"), out / name) for name in names]
    try:
        for (tmp, _dst), content in zip(tmps, [UNFINISHED] + [data[name] for name in names]):
            tmp.write_bytes(content)
        for tmp, dst in tmps:
            os.replace(str(tmp), str(dst))
        if CAR_FILE not in data:
            (out / CAR_FILE).unlink()
    except OSError as e:
        for tmp, _dst in tmps:
            try:
                tmp.unlink()
            except OSError:
                pass
        raise ViewError("the replies could not be written whole (%s): --out may hold files of two collects; collect again "
                        "before a render" % type(e).__name__) from None


# ------------------------------------------------------------------------------------------- the command line

class Parser(argparse.ArgumentParser):
    """argparse's own error line echoes what was typed (a stray path among it): this one prints a fixed line."""

    def error(self, message: str) -> NoReturn:
        self.exit(2, "twin_view: refused: the command line is not one of the forms (twin_view.py -h shows them)\n")


def refused(text: str, name: str = "") -> None:
    """A refusal's line on stderr, held to the redactor with the literals once they are loaded; when the redactor
    refuses the line, only that a refusal came (and its name, when it has one) is printed."""
    line = "twin_view: refused: %s" % text
    if _LITERALS:
        try:
            line = REDACT.redact_text(line, _LITERALS[0])
        except REDACT.RedactError:
            line = "twin_view: refused%s (its text holds what the redaction refuses, and is not printed)" % (": " + name if name else "")
    print(line, file=sys.stderr)


def main(argv: Optional[Sequence[str]] = None) -> int:
    _LITERALS[:] = []
    ap = Parser(prog="twin_view.py", description="The twin view: one static page of what the twin holds of one car.")
    sub = ap.add_subparsers(dest="command", required=True)
    r = sub.add_parser("render", help="the page from three JSON files, offline")
    r.add_argument("--in", dest="in_dir", required=True, metavar="DIR", help="vss.json, config.json and releases.json (and car.json)")
    r.add_argument("--out", required=True, metavar="FILE", help="the page, outside every work tree")
    r.add_argument("--state-dir", required=True, metavar="STATE", help="the state directory whose literals.json the redaction uses")
    c = sub.add_parser("collect", help="the three reads, under the operator role, into a directory inside the state directory")
    c.add_argument("--out", required=True, metavar="DIR", help="a directory inside the state directory")
    c.add_argument("--state-dir", metavar="STATE", help="the state directory (TWIN_STATE when not given)")
    c.add_argument("--car", type=int, choices=[k for k in CARS if k], default=0, help="the fleet car whose shadows are read, as twinctl's "
                   "--car (the twin's own thing, car A, when not given)")
    args = ap.parse_args(argv)
    try:
        if args.command == "render":
            render(args.in_dir, args.out, args.state_dir)
            print("twin_view: render: the page is written")
        else:
            collect(args.out, args.state_dir or os.environ.get("TWIN_STATE", ""), args.car)
            print("twin_view: collect: the three replies%s are written under the state directory"
                  % (" of %s (%s)" % CARS[args.car] if args.car else ""))
        return 0
    except ViewError as e:
        refused(str(e))
    except REDACT.RedactError as e:
        refused("redaction: %s" % e, "redaction")
    except Exception as e:                                           # noqa: BLE001 - twinctl's refusals, and the last net
        tw = _TWINCTL[0] if _TWINCTL else None
        if tw is not None and isinstance(e, tw.TwinError):
            refused("%s: %s" % (e.name, e.detail), e.name)
        elif tw is not None and isinstance(e, tw.REDACT.RedactError):
            refused("redaction: %s" % e, "redaction")
        else:                                                        # its own message may quote what was read or name a path
            print("twin_view: refused: stopped on an error no check names (%s): %s" % (type(e).__name__, LAST_NET[args.command]), file=sys.stderr)
    return 2


# what the last net can say truly of each command: render writes only by write_page, which leaves an earlier page as it
# was; collect may have sent its reads, and DIR may hold an earlier collect's files
LAST_NET = {"render": "nothing was written",
            "collect": "the reads may have gone out; what --out holds may not be one collect's: collect again before a render"}


if __name__ == "__main__":
    sys.exit(main())
