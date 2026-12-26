#!/usr/bin/env python3
"""twin_view.py -- the twin view: one static HTML page of what the twin holds of one car, for the PC.

WHAT THE PAGE IS
  One self-contained file, opened by file:// on this PC: the car's simulated vehicle values and the hazard app's own
  state from the `vss` shadow, its `config` shadow's app image, scenario, update result, cockpit settings and cockpit link
  (desired and reported), the release repository's statement tags with their digests, and a fixed list of the parts of
  the vehicle the twin holds nothing of. Nothing listens, nothing is uploaded, nothing is served:
  the page has no script, no form, no external URL and inline CSS only, and a Content-Security-Policy that
  allows nothing but that CSS. The car is named as twinctl numbers its cars and nothing else: car A (the twin's own
  thing), car B (2) and car C (3); which board or machine runs as that car, the page does not say.

TWO HALVES
  render --in DIR --out FILE --state-dir STATE [--series FILE]
      Pure and offline: the standard library and the tree's own modules (redact.py and the scanner it wraps, status.py
      and spool.py, cockpit_table.py, each loaded by file); twinctl and cockpit_agent.py are never loaded (the agent
      imports subprocess through vhal_launch; its three link names are held equal here by a test). It reads
      DIR/vss.json, DIR/config.json and DIR/releases.json (the two shadow documents and `ecr list-images` on
      sdv-twin/releases, as collect writes them) and DIR/car.json when it is there ({"car": K}: which car collect read;
      without it the two shadows are car A's) and DIR/local-run.json when it is there (local_twin.py's mark: the
      documents are a local run's fold, and the page then says LOCAL RUN, NOT THE ACCOUNT in its kicker, title and
      lead; a collect into DIR removes the mark), and, in this order:
        1. redacts each document whole (redact.redact_json, with the literals of STATE: redact.load_literals);
        2. parses it, and keeps only the allowlisted fields below, each value held to its own rule;
        3. builds the page, every value HTML-escaped;
        4. holds the whole page to redact's scanner with the same literals: anything it still finds refuses the page;
        5. only then writes FILE (a temporary name beside it, then a rename).
      A refusal writes nothing, and an earlier page at FILE stays as it was. FILE is required, has no default, and is
      refused inside a work tree (redact.in_a_work_tree). Encoded text in an input (a base64 block) refuses the render
      whole: redact.py refuses such text and never masks it.
      --series FILE adds one section: speed, gear and hazard lights over the last drive, as an inline SVG chart and in
      words, from a stored series (its form stands at SERIES below; local_twin.py's fold writes one as series.json,
      twin_series.py one from a query's result). It
      goes through the same steps, and one whose source (local or not) or car is not that of DIR is refused. The section
      says when its last sample is from, how old that was when the page was made, and that the values are samples.
      Without --series the page has no such section. collect does not fetch a series.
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
  vss reported   the seven simulated vehicle values and the wheelbase of VSS_FIELDS, each on channel S of
                 sdv/connector/twin_allowlist.json: a number only when finite, the gear and the wheelbase only an int,
                 the hazard only a bool; a number, the gear and the wheelbase only inside the leaf's design range
                 (VSS_RANGE; the gear's is int8, the catalogue's datatype, the wheelbase's under ten metres). The numeric
                 cells are the one channel redaction never masks (redact_json masks strings), so the range is what
                 keeps a timestamp, a count or an account-shaped run out of them.
  app            six leaves of the hazard app's AppState sub-branch in the same reported state (APP_FIELDS): the app's
                 name only as APP_NAME, its version only as three numbers of at most three digits, the running image
                 only as sha256: and 64 lower-case hex, the state and the last actuation only as a word of the
                 record's own enums (appstate.schema.json; a test holds the two equal), the requested hazard only a
                 bool. Never the heartbeat counter (a count) or the schema's version.
  absent         no input at all: ABSENT, the fixed rows of what the twin holds nothing of.
  config         reported image_id (sha256: and 64 lower-case hex, spool.image_id_ok), scenario (spool.scenario_ok),
                 result (one of status.RESULTS); reported pi5_image_id and pi5_result (the Pi 5's update outcome:
                 the same image form, one of status.PI5_RESULTS); desired image_id; the twelve cockpit keys of cockpit_table, desired and
                 reported, each value through cockpit_table.allowed_value; a temperature that reads back as a whole JSON
                 number (22 for 22.0: the service may give a whole float back so) is taken as that float and shown as one;
                 cockpit_link (cockpit_agent's LINK_KEY), up or down. A row is shown when either side is present and
                 holds a value its rule takes. Never rate_hz, paths, cockpit_last or any other key.
  security       reported security.release, .token and .sender: `at`, a time shown to the minute, and `times`, a count, both by
                 status.parse_security. The words of a row are this page's own.
  orders         once the car's `wish-shadow` step is made (twinctl), the desired column is the `wish` shadow's, the heading
                 says so, and collect adds to config.json what it read of it (ORDERS_FIELD): whether `wish` was there,
                 whether the car reports that it reads `wish`, and of each cockpit wish whether it is open or decided, with the
                 reason the car gave (one of twinctl's six). A wish is decided when the car reports the wish's own stamp.
                 The page writes that word beside the wish; a missing `wish` and a car not changed over are said in a line.
  releases       each tag rel-NNNN or test-NNNN (four or more digits) with its digest (sha256: and 64 lower-case hex).
  series         speed, gear and hazard lights, each cell by the same leaf's rule and range as in vss reported. A source that
                 knows no gear writes 0 (a CARLA 1.0 recording: the simulator reads 0 on every frame while the car drives), so
                 a drive whose every sampled gear is 0 is shown as one whose gear is not known, never as neutral.
  the age        above the vss, app and config tables, when a reported value is shown: the time of the newest, and of the
                 oldest when it is another minute, from the reply's metadata, and how old each was at the reply's own
                 time. A shadow keeps a car's last values for ever, so a car switched off long ago looks like one that runs.
                 A value without a stamp, or a local run's fold, which has none, is said to be of no known time.
  No other timestamp, no shadow version, count, rate, size or push time anywhere on the page (system figures), but for the
  history section's two times: its last sample's and the page's own, without which its age could not be said. Every time
  is to the minute.

EXIT  0 the page or the replies are written; 2 refused (a line on stderr that holds no value read and no path: a
      command line that is not one of the forms gets one fixed line, never argparse's echo of what was typed, and once
      the literals are loaded the line is held to the redactor with them; when it refuses, only that a refusal came is
      printed).

Does not demonstrate: anything of the account (nothing here ran against AWS; collect ran on the stand-in, whose replies
are the cloud tests' reading of the documentation); more than one car on a page; that a series
read from the account has this form (nothing here queries the stored telemetry; twin_series.py makes the form from a query's
result); that the page's values are current (it is a snapshot of one collect, and says only how old they are).
"""
from __future__ import annotations

import argparse
import bisect
import hashlib
import html
import importlib.util
import json
import math
import os
import re
import sys
import time
import types
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, NoReturn, Optional, Sequence, Tuple

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
INPUTS = ("vss.json", "config.json", "releases.json")
CAR_FILE = "car.json"                           # which fleet car the shadows are of; absent for car A
LOCAL_FILE = "local-run.json"                   # local_twin.py's mark: the documents beside it are a local run's fold,
LOCAL_MARK = {"local": True}                    # not the account's replies; absent for a collect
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


VSS_RULES: Dict[str, Callable[[Any], bool]] = {"number": number_ok, "gear": gear_ok, "bool": bool_ok, "whole": gear_ok}
# (path, label, unit, kind): the seven simulated vehicle values and the wheelbase, in the frozen allowlist's order; the
# unit is the allowlist file's, and stands in the label
VSS_FIELDS: Tuple[Tuple[str, str, str, str], ...] = (
    ("Vehicle.DualVm.Motion.LongitudinalVelocity", "Longitudinal velocity (m/s)", "m/s", "number"),
    ("Vehicle.Speed", "Speed (km/h)", "km/h", "number"),
    ("Vehicle.Acceleration.Longitudinal", "Longitudinal acceleration (m/s^2)", "m/s^2", "number"),
    ("Vehicle.Chassis.Axle.Row1.SteeringAngle", "Steering angle (degrees)", "degrees", "number"),
    ("Vehicle.AngularVelocity.Yaw", "Yaw rate (degrees/s)", "degrees/s", "number"),
    ("Vehicle.Powertrain.Transmission.CurrentGear", "Current gear, 0 for neutral or not known", "", "gear"),
    ("Vehicle.Body.Lights.Hazard.IsSignaling", "Hazard lights signalling", "", "bool"),
    ("Vehicle.Chassis.Wheelbase", "Wheelbase (mm)", "mm", "whole"),
)
# (low, high) of each number leaf and of the gear: a design value of what a simulated value of the leaf can hold, not a
# reading. The gear's is int8, the datatype twin_allowlist.json gives it; the wheelbase's is a length in mm under ten
# metres. The hazard, a bool, has none.
VSS_RANGE: Dict[str, Tuple[float, float]] = {
    "Vehicle.DualVm.Motion.LongitudinalVelocity": (-100.0, 100.0),
    "Vehicle.Speed": (-400.0, 400.0),
    "Vehicle.Acceleration.Longitudinal": (-100.0, 100.0),
    "Vehicle.Chassis.Axle.Row1.SteeringAngle": (-1080.0, 1080.0),
    "Vehicle.AngularVelocity.Yaw": (-1000.0, 1000.0),
    "Vehicle.Powertrain.Transmission.CurrentGear": (-128, 127),
    "Vehicle.Chassis.Wheelbase": (1, 9999),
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
CONFIG_REPORTED: Tuple[str, ...] = (("image_id", "scenario", "result") + tuple(STATUS.PI5_KEYS) + COCKPIT_KEYS
                                    + (COCKPIT.LINK_KEY,))
CONFIG_DESIRED: Tuple[str, ...] = ("image_id",) + COCKPIT_KEYS + (COCKPIT.LINK_KEY,)
CONFIG_LABELS: Dict[str, str] = dict({"image_id": "App image", "scenario": "Scenario", "result": "Last update",
                                      "pi5_image_id": "Pi 5 update for image", "pi5_result": "Pi 5 update",
                                      COCKPIT.LINK_KEY: "Cockpit link"}, **{e.key: e.label for e in CT.ENTRIES})
SECURITY_NOTE = ('<p class="note">The car\'s own record has every event (sdv-fault-log show). Refused tokens and unknown senders are '
                 "sent only with the user's consent, so none here does not mean that there was none.</p>\n")
CONSENT_STATES = ("given", "withdrawn", "never asked", "not readable")          # sdv/connector/consent.py's STATES, held by a test
CONSENT_LABELS = {"drive": "Consent: drive data", "cockpit": "Consent: cockpit settings", "remote": "Consent: wishes from the cloud"}
SECURITY_LABELS = {"release": "A release statement was refused", "token": "An access token was refused",
                   "sender": "A message of an unknown sender was refused"}          # sdv/connector/status.py's SECURITY_CAUSES, held by a test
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
    if key == "pi5_image_id":
        return bool(STATUS.spool.image_id_ok(value))
    if key == "pi5_result":
        return isinstance(value, str) and value in STATUS.PI5_RESULTS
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


# The hazard app's own state: six leaves of its AppState sub-branch in the vss shadow's reported state, as (leaf, label,
# kind). The words of the two enums are appstate.schema.json's (held equal by a test: render reads no schema file).
APP_BRANCH = "Vehicle.DualVm.AppState.HardBrakeHazard."
APP_NAME = "hard-brake-hazard"
APP_VERSION = re.compile(r"(0|[1-9][0-9]{0,2})[.](0|[1-9][0-9]{0,2})[.](0|[1-9][0-9]{0,2})")
APP_STATES: Tuple[str, ...] = ("starting", "running", "degraded", "stopping")
APP_ACTUATE: Tuple[str, ...] = ("none", "ok", "unavailable", "error")
APP_FIELDS: Tuple[Tuple[str, str, str], ...] = (
    ("App", "App", "name"),
    ("AppVersion", "App release", "version"),
    ("ImageId", "Running image", "image"),
    ("State", "App state", "state"),
    ("IsHazardRequested", "Hazard requested by the app", "bool"),
    ("ActuateResult", "Last actuation", "actuate"),
)
APP_RULES: Dict[str, Callable[[Any], bool]] = {
    "name": lambda v: type(v) is str and v == APP_NAME,
    "version": lambda v: type(v) is str and APP_VERSION.fullmatch(v) is not None,
    "image": lambda v: bool(STATUS.spool.image_id_ok(v)),
    "state": lambda v: type(v) is str and v in APP_STATES,
    "bool": bool_ok,
    "actuate": lambda v: type(v) is str and v in APP_ACTUATE,
}
APP_KIND = {APP_BRANCH + leaf: kind for leaf, _label, kind in APP_FIELDS}
APP_LABELS = {APP_BRANCH + leaf: label for leaf, label, _kind in APP_FIELDS}
# What the twin holds nothing of, as (label, key, why): fixed rows, read from no input. The allowlist's sixteen leaves are
# all that is sent up, so none of these has a leaf there (a test holds that).
ABSENT: Tuple[Tuple[str, str, str], ...] = (
    ("Instrument cluster and the host that draws it", "cluster", "nothing is sent"),
    ("Linux guest beside the cluster", "guest", "nothing is sent"),
    ("Verdicts and counts of a monitor", "monitor", "never sent, by rule"),
    ("Control commands", "control", "never sent, by rule"),
)


def app_rows(doc: Any) -> List[Tuple[str, str, str]]:
    """(label, leaf, value) for each of the app's six leaves the reported state holds with a value its rule takes; as in
    vss_rows, what keep() returns is all that is shown."""
    got = keep(_obj(doc, "state", "reported"), list(APP_KIND), lambda path, value: APP_RULES[APP_KIND[path]](value))
    return [(APP_LABELS[path], path, shown(value)) for path, value in got.items()]


def _cell(key: str, value: Any) -> str:
    if key in COCKPIT_KEYS and CT.BY_KEY[key].kind == "enum":
        return "0x%02x" % value
    if key in COCKPIT_KEYS and CT.BY_KEY[key].kind == "temp":
        return shown(whole_temp(CT.BY_KEY[key], value))
    return shown(value)


ORDERS_FIELD = "orders"                 # collect's own, beside `state` in config.json, only when the orders stand in `wish`
OPEN, DECIDED = "open", "decided"
WISH_WORDS = (OPEN, DECIDED) + tuple("%s: %s" % (DECIDED, why) for why in
                                     ("superseded_local", "not_allowed", "out_of_range", "expired", "apply_failed", "busy_scenario",
                                      "not_standing"))
CONFIG_HEADS = {False: "CONFIGURATION: THE CONFIG SHADOW", True: "CONFIGURATION: DESIRED IN THE WISH SHADOW, REPORTED IN THE CONFIG SHADOW"}
ORDERS_NOTES = (
    ("read", "The wish shadow is not there or could not be read: the desired column is empty for that reason."),
    ("changed_over", "This car does not report that it takes its orders from the wish shadow: it is not changed over. Until it is, it "
                     "obeys what stands in the config shadow, which this page does not show."),
)


def decided_mark(key: str, stamp: Any, value: Any) -> Optional[str]:
    """What the car reports of this wish once it is decided: sdv/connector/cockpit.py's decided_mark, held equal by a test."""
    if type(stamp) is not int:
        return None
    if CT.BY_KEY[key].kind == "temp" and type(value) is int:
        value = float(value)
    text = type(value).__name__ if isinstance(value, (list, dict)) else json.dumps(value)
    return "%d-%s" % (stamp, hashlib.sha256(text.encode("ascii")).hexdigest()[:16])


def orders_of(config: Mapping[str, Any], wish: Any, changed_over: bool) -> Dict[str, Any]:
    """What collect leaves in config.json of the orders in `wish`: no stamp, no value."""
    reported, meta = _obj(config, "state", "reported"), _obj(wish, "metadata", "desired")
    decided, last = _obj(reported, "cockpit_decided"), _obj(reported, "cockpit_last")
    words = {}
    for key, value in _obj(wish, "state", "desired").items():
        if key not in COCKPIT_KEYS:
            continue
        mark = decided_mark(key, _obj(meta, key).get("timestamp"), value)
        done = mark is not None and decided.get(key) == mark
        why = "%s: %s" % (DECIDED, last.get(key))
        words[key] = (why if why in WISH_WORDS else DECIDED) if done else OPEN
    return {"read": bool(wish), "changed_over": changed_over, "wishes": words}


def orders_notes(doc: Any) -> Optional[List[str]]:
    """None while the orders stand in `config`; else the lines the page says of them."""
    if not isinstance(doc, dict) or ORDERS_FIELD not in doc:
        return None
    return [text for field, text in ORDERS_NOTES if _obj(doc, ORDERS_FIELD).get(field) is not True]


def config_rows(doc: Any) -> List[Tuple[str, str, str, str]]:
    """(label, key, desired, reported) for each allowlisted config key one side holds with a value its rule takes, the
    reported side's keys first; as in vss_rows, what keep() returns is all that is shown. A wish of the `wish` shadow has its
    word (WISH_WORDS) beside it."""
    words = _obj(doc, ORDERS_FIELD, "wishes")
    desired = keep(_obj(doc, "state", "desired"), CONFIG_DESIRED, config_ok)
    reported = keep(_obj(doc, "state", "reported"), CONFIG_REPORTED, config_ok)
    rows = []
    for key in list(reported) + [k for k in desired if k not in reported]:
        word = ", " + words[key] if words.get(key) in WISH_WORDS else ""
        rows.append((CONFIG_LABELS.get(key, key), key, _cell(key, desired[key]) + word if key in desired else "-",
                     _cell(key, reported[key]) if key in reported else "-"))
    return rows


def consent_rows(doc: Any) -> List[Tuple[str, str, str, str]]:
    """What the car's user said of each purpose, as the car reports it: one row a purpose, a word of the connector's own only."""
    said = _obj(doc, "state", "reported").get("consent")
    said = said if isinstance(said, dict) else {}
    return [(label, "consent." + p, "-", said[p]) for p, label in CONSENT_LABELS.items()
            if isinstance(said.get(p), str) and said[p] in CONSENT_STATES]


def security_rows(doc: Any) -> List[Tuple[str, str, str, str]]:
    """(label, key, when, how often) of the last security event of each cause the car reports: the page's own words, a time to the
    minute and a count."""
    said = _obj(doc, "state", "reported", "security")
    rows = []
    for cause, label in SECURITY_LABELS.items():
        event = _obj(said, cause)
        if STATUS.parse_security(json.dumps({cause: event}).encode("ascii")).record is None or not T_RANGE[0] <= event["at"] <= T_RANGE[1]:
            continue
        when = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(event["at"] // 1000))
        rows.append((label, "security." + cause, when, str(event["times"])))
    return rows


def consent_note(doc: Any) -> str:
    """The line above the vehicle's values when they are not sent for want of a consent, and the one when the car could not
    clear what it had sent before; "" otherwise."""
    word = {key: value for _, key, _, value in consent_rows(doc)}.get("consent.drive", "given")
    note = "" if word == "given" else ('<p class="note">No drive data is sent: the user\'s consent is <b>%s</b>. This is not a fault of the '
                                       "connection.</p>\n" % esc(word))
    said = _obj(doc, "state", "reported").get("consent")
    if isinstance(said, dict) and said.get("uncleared"):          # the connector's UNCLEARED: a word of the car's, never shown
        note += ('<p class="note">A consent was withdrawn and the car could not clear what the twin still shows. '
                 "<b>twinctl erase-car</b> removes it.</p>\n")
    return note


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
<meta name="viewport" content="width=device-width, initial-scale=1">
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
  td.v { overflow-wrap: anywhere; }
  .foot { font-size: 13px; color: #8a86a0; }
  .note { margin: 0 0 10px; font-size: 14px; color: #a8a4bc; max-width: 900px; }
  .chart { overflow-x: auto; margin: 18px 0 10px; }
  svg { display: block; width: 100%; min-width: 720px; max-width: 1200px; font-family: system-ui, sans-serif; }
  svg .name { font-size: 14px; fill: #c9c5da; }
  svg .tick { font-size: 12px; fill: #8a86a0; }
  svg .grid { stroke: #2a2640; stroke-width: 1; fill: none; }
  svg .speed, svg .gear { stroke: #9085e9; stroke-width: 2; stroke-linejoin: round; fill: none; }
  svg .dot { fill: #9085e9; }
  svg .on { fill: #c98500; }
  svg .off { stroke: #8a86a0; stroke-width: 1.5; fill: none; }
  svg .hover { fill: #ffffff; fill-opacity: 0; }
  svg .hover:hover { fill-opacity: 0.08; }
  @media (max-width: 760px) {
    body { padding: 20px 12px; }
    h1 { font-size: 25px; }
    section { padding: 16px 14px; }
    table, tbody, tr, td { display: block; }
    tr:first-child { display: none; }
    tr { padding: 8px 0; border-top: 1px solid #2a2640; }
    td { padding: 2px 0; border-top: 0; overflow-wrap: anywhere; }
    td.v { font-size: 15px; }
    #config td:nth-child(3):before { content: "desired "; color: #8a86a0; }
    #config td:nth-child(4):before { content: "reported "; color: #8a86a0; }
  }
</style>
</head>
<body>
<div class="kicker">@KICKER@</div>
<h1>@TITLE@ @CAR@</h1>
<p class="lead">@LEAD@</p>
"""
KICKER = {False: "THE TWIN, READ BACK ON THIS PC", True: "LOCAL RUN, NOT THE ACCOUNT"}
TITLE = {False: "The twin's", True: "A local run's"}
LEAD = {
    False: "What the twin holds of @CAR@ (@THING@): its vss and config shadows, and the release repository's statement\n"
           "tags, as one collect read them, and what it holds nothing of. Simulated vehicle values and functional state "
           "only. It is a\nlocal file; nothing listens and nothing is served.",
    True: "LOCAL RUN, NOT THE ACCOUNT. What a connector on this PC sent to a local test broker for @CAR@ (@THING@), folded\n"
          "into the two documents a shadow would hold. No service received it and nothing here was read from the account. "
          "Simulated\nvehicle values and functional state only. It is a local file; nothing listens and nothing is served.",
}
TAIL = """<p class="foot">A snapshot of one collect, not a live view. Fields outside the view's allowlist are not shown.</p>
</body>
</html>
"""


def _section(sid: str, title: str, heads: Sequence[str], rows: Sequence[Sequence[str]], before: str = "") -> str:
    """`before`: HTML already built and escaped, between the title and the table."""
    out = ['<section id="%s">' % sid, "<h2>%s</h2>" % esc(title), before + "<table>",
           "<tr>" + "".join("<th>%s</th>" % esc(h) for h in heads) + "</tr>"]
    for row in rows:
        out.append('<tr><td class="l">%s</td><td class="k">%s</td>%s</tr>'
                   % (esc(row[0]), esc(row[1]), "".join('<td class="v">%s</td>' % esc(v) for v in row[2:])))
    out += ["</table>", "</section>"]
    return "\n".join(out) + "\n"


def age_note(doc: Any, rows: Sequence[Sequence[str]]) -> str:
    """How old the reported values of `rows` (the key second, the reported value last) were when the service answered,
    from the reply's own metadata and time: HTML, empty when no reported value is shown."""
    keys = [row[1] for row in rows if row[-1] != "-"]
    if not keys:
        return ""

    def ms(value: Any) -> Optional[int]:
        return value * 1000 if type(value) is int and T_RANGE[0] <= value * 1000 <= T_RANGE[1] else None

    read = ms(doc.get("timestamp")) if isinstance(doc, dict) else None
    stamps = [ms(_obj(doc, "metadata", "reported", key).get("timestamp")) for key in keys]
    known = sorted({t for t in stamps if t is not None and (read is None or t <= read + CLOCK_MS)}, reverse=True)
    said = []
    for t, which in zip((known[0], known[-1]) if known and utc(known[0]) != utc(known[-1]) else known[:1], ("newest", "oldest")):
        said.append("The %s of these reported values is of %s, by the service's clock. %s." % (which, utc(t), (
            age_text(t, read) + " when it was read") if read is not None else "How old it was when it was read is not known"))
    if len([t for t in stamps if t in known]) < len(stamps):
        said.append("For at least one of them the time is not known." if known else "When the car reported these values is not known.")
    said.append("A car sends them only when something changes, and the twin keeps the last ones of a car that is switched off.")
    return '<p class="note">%s</p>\n' % esc(" ".join(said))


def build_page(vss: Sequence[Sequence[str]], config: Sequence[Sequence[str]], releases: Sequence[Sequence[str]], car: int = 0,
               app: Sequence[Sequence[str]] = (), local: bool = False, history: str = "",
               ages: Tuple[str, str, str] = ("", "", ""), orders: Optional[Sequence[str]] = None, note: str = "",
               security: Sequence[Sequence[str]] = ()) -> str:
    """The page of car `car` from the rows the allowlist kept; every label, key and value is escaped here. `local`: the
    documents are a local run's fold, and the page says so in its kicker, its title and its lead. `history`: history_section's HTML.
    `ages`: age_note's of vss, app and config. `orders`: orders_notes()'s lines, None while the orders stand in `config`.
    `note`: consent_note's. `security`: security_rows'."""
    name, thing = CARS[car]
    head = HEAD.replace("@KICKER@", KICKER[bool(local)]).replace("@TITLE@", TITLE[bool(local)]).replace("@LEAD@", LEAD[bool(local)])
    return (head.replace("@CAR@", esc(name)).replace("@THING@", esc(thing))
            + _section("vss", "VEHICLE: THE VSS SHADOW, REPORTED", ("signal", "leaf", "value"), vss, note + ages[0])
            + history
            + _section("app", "APPLICATION: THE HAZARD APP'S OWN STATE, REPORTED", ("field", "leaf", "value"), app, ages[1])
            + _section("config", CONFIG_HEADS[orders is not None], ("setting", "key", "desired", "reported"), config,
                       "".join('<p class="note">%s</p>\n' % esc(line) for line in orders or ()) + ages[2])
            + _section("security", "SECURITY: THE LAST EVENT OF EACH KIND", ("event", "key", "when", "times"), security, SECURITY_NOTE)
            + _section("releases", "RELEASES: SDV-TWIN/RELEASES", ("statement", "tag", "digest"), releases)
            + _section("absent", "NOT IN THE TWIN", ("part of the vehicle", "name", "what the twin holds"), ABSENT)
            + TAIL)


# ------------------------------------------------------------------------------------------- the last drive, from --series

# The stored form: {"v": 1, "local": bool, "car": K, "paths": [the three below], "rows": [[t_ms, speed, gear, hazard], ...]},
# t_ms the sender's clock in Unix milliseconds, a cell null where no value was stored, the hazard 0 or 1 as a batch writes it.
SERIES = "--series"                             # its name in a refusal, and its key beside the inputs: never the path given
SERIES_VERSION = 1
SERIES_MAX_BYTES = 8 << 20                      # a design value, as every number of this section: hours of samples
SPEED, GEAR, HAZARD = "Vehicle.Speed", "Vehicle.Powertrain.Transmission.CurrentGear", "Vehicle.Body.Lights.Hazard.IsSignaling"
SERIES_PATHS: Tuple[str, ...] = (SPEED, GEAR, HAZARD)
SERIES_KEYS = {"v", "local", "car", "paths", "rows"}
T_RANGE = (1577836800000, 4102444800000)        # 2020 to 2100: a time of another unit is no time
MOVING_KMH = 1.0                                # the car moves above this
PARTED_MS = 300 * 1000                          # a drive ends after this long without a sample that moves
LEAD_MS = 60 * 1000                             # what is shown of the time before the first move and after the last
BREAK_MS = 5 * 1000                             # two samples further apart than this are not joined
CLOCK_MS = 60 * 1000                            # how far ahead of this PC's clock a sample may be and still be called fresh
SPANS_SHOWN = 6                                 # hazard intervals in the table; the chart has them all
Sample = Tuple[int, Optional[float], Optional[int], Optional[bool]]
Span = Tuple[Any, int, int]


def now_ms() -> int:
    return int(time.time() * 1000)


def series_samples(doc: Mapping[str, Any], local: bool, car: int) -> List[Sample]:
    """The samples in the order of their times. A file of another form, or of another source or car than the shadows it
    is shown beside, is refused whole; a cell off its leaf's rule or range is no value, as in the vss table."""
    if set(doc) != SERIES_KEYS or type(doc["v"]) is not int or doc["v"] != SERIES_VERSION or doc["paths"] != list(SERIES_PATHS) \
            or type(doc["local"]) is not bool or type(doc["car"]) is not int or not isinstance(doc["rows"], list):
        raise ViewError("%s is not a stored series of this view's form" % SERIES)
    if doc["local"] is not local or doc["car"] != car:
        raise ViewError("%s is of another source or another car than the documents in --in: one page shows one car, from one source" % SERIES)
    at: Dict[int, Sample] = {}
    for row in doc["rows"]:
        if not isinstance(row, list) or len(row) != 1 + len(SERIES_PATHS) or type(row[0]) is not int or not T_RANGE[0] <= row[0] <= T_RANGE[1]:
            raise ViewError("%s holds a row that is not a time and three cells" % SERIES)
        t, speed, gear, lamp = row
        hazard = bool(lamp) if type(lamp) is int and lamp in (0, 1) else None
        at[t] = (t, float(speed) if vss_ok(SPEED, speed) else None, gear if vss_ok(GEAR, gear) else None, hazard)
    return [at[t] for t in sorted(at)]


def last_drive(samples: Sequence[Sample]) -> List[Sample]:
    """The samples of the last drive: back from the last one that moves to the first with no pause of PARTED_MS between
    two that do, and LEAD_MS on either side. Empty when none moves."""
    moving = [s[0] for s in samples if s[1] is not None and abs(s[1]) > MOVING_KMH]
    if not moving:
        return []
    first = last = moving[-1]
    for t in reversed(moving):
        if first - t > PARTED_MS:
            break
        first = t
    return [s for s in samples if first - LEAD_MS <= s[0] <= last + LEAD_MS]


def gear_unknown(drive: Sequence[Sample]) -> bool:
    """Whether the drive's gear is 0 in every sample that has one: a car that drives is not in neutral all the way."""
    return {s[2] for s in drive if s[2] is not None} == {0}


def spans(samples: Sequence[Sample], cell: int) -> List[Span]:
    """(value, from, to) of a held value: a sample's value holds until the next sample when that is within BREAK_MS, and
    equal neighbours are one span. No span where no value was stored."""
    out: List[Span] = []
    for k, s in enumerate(samples):
        if s[cell] is None:
            continue
        joined = k + 1 < len(samples) and samples[k + 1][0] - s[0] <= BREAK_MS
        end = samples[k + 1][0] if joined else s[0]
        if out and out[-1][2] == s[0] and out[-1][0] == s[cell]:
            out[-1] = (s[cell], out[-1][1], end)
        else:
            out.append((s[cell], s[0], end))
    return out


def clock(ms: float) -> str:
    """A time from the start of the part shown, as m:ss or h:mm:ss."""
    s = int(round(ms / 1000.0))
    return "%d:%02d:%02d" % (s // 3600, s // 60 % 60, s % 60) if s >= 3600 else "%d:%02d" % (s // 60, s % 60)


def utc(ms: int) -> str:
    return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(ms // 1000))


def age_text(sample_ms: int, made_ms: int) -> str:
    """How old the last sample shown was when the page was made, in words, rounded down."""
    age = made_ms - sample_ms
    if age < -CLOCK_MS:
        return "That is later than this PC's clock, so how old it is cannot be said"
    minutes = max(age, 0) // 60000
    for size, word in ((2880, "days"), (120, "hours"), (2, "minutes")):
        if minutes >= size:
            return "It was about %d %s old" % (minutes // {"days": 1440, "hours": 60, "minutes": 1}[word], word)
    return "It was less than two minutes old"


def nice_step(size: float, steps: int, sizes: Sequence[float]) -> float:
    return next((s for s in sizes if size / s <= steps), sizes[-1])


# The chart: three panels one above the other on one time axis, in the units of its viewBox.
X0, X1 = 96.0, 984.0
SPEED_Y, GEAR_Y, HAZARD_Y, AXIS_Y = (34.0, 194.0), (250.0, 330.0), (386.0, 410.0), 430.0
HOVERS = 120                                    # columns that name the sample under the pointer
TIME_STEPS = (5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200, 14400, 28800, 86400)
SPEED_STEPS = (5, 10, 20, 50, 100, 200)


def _thin(points: Sequence[Tuple[float, float]]) -> List[Tuple[float, float]]:
    """Of the points in one unit of width the first, lowest, highest and last: a long drive stays a small page and keeps
    its peaks."""
    columns: Dict[int, List[Tuple[int, float, float]]] = {}
    for k, (x, y) in enumerate(points):
        columns.setdefault(int(x), []).append((k, x, y))
    return [(x, y) for col in columns.values()
            for _k, x, y in sorted({col[0], min(col, key=lambda c: c[2]), max(col, key=lambda c: c[2]), col[-1]})]


def _speed_marks(runs: Sequence[Sequence[Tuple[float, float]]]) -> List[str]:
    """The runs of the speed line, never joined to each other. One that lies in one unit of width is drawn as dots, and
    thinned with its neighbours there: many short runs stay a small page too."""
    out: List[str] = []
    dots: List[Tuple[float, float]] = []
    for run in runs:
        if int(run[0][0]) == int(run[-1][0]):
            dots.extend(run)
        else:
            out.append('<polyline class="speed" points="%s"/>' % " ".join("%.1f,%.1f" % p for p in _thin(run)))
    return out + ['<circle class="dot" cx="%.1f" cy="%.1f" r="2"/>' % p for p in _thin(dots)]


def _drawn(held: Sequence[Span], x: Callable[[int], float]) -> List[int]:
    """The places of the spans to draw: of those of one value that begin and end in one unit of width, the first."""
    out, seen = [], set()
    for k, (value, a, b) in enumerate(held):
        key = (value, int(x(a)))
        if int(x(b)) == key[1]:
            if key in seen:
                continue
            seen.add(key)
        out.append(k)
    return out


def chart(drive: Sequence[Sample]) -> str:
    t0, size = drive[0][0], max(drive[-1][0] - drive[0][0], 1000)

    def x(t: int) -> float:
        return X0 + (X1 - X0) * (t - t0) / size

    def text(px: float, py: float, words: str, cls: str = "tick", anchor: str = "end") -> str:
        return '<text class="%s" x="%.1f" y="%.1f" text-anchor="%s">%s</text>' % (cls, px, py, anchor, esc(words))

    out = ['<svg viewBox="0 0 1000 480" role="img" aria-label="Speed, gear and hazard lights over the last drive">']
    # the time axis, its lines through all three panels
    step = nice_step(size / 1000.0, 8, TIME_STEPS)
    for k in range(int(size / 1000.0 / step) + 1):
        px = x(t0 + int(k * step * 1000))
        out.append('<path class="grid" d="M%.1f %.1fV%.1f"/>' % (px, SPEED_Y[0], AXIS_Y))
        out.append(text(px, AXIS_Y + 18, clock(k * step * 1000), anchor="middle"))
    out.append(text((X0 + X1) / 2, AXIS_Y + 40, "time from the start of the part shown", anchor="middle"))
    # speed
    speeds = [s[1] for s in drive if s[1] is not None]
    high, low = max(speeds + [0.0]), min(speeds + [0.0])
    unit = nice_step(high - low, 4, SPEED_STEPS)
    top, bottom = unit * math.ceil(high / unit), unit * math.floor(low / unit)

    def y(v: float) -> float:
        return SPEED_Y[1] - (SPEED_Y[1] - SPEED_Y[0]) * (v - bottom) / (top - bottom)

    out.append(text(X0, SPEED_Y[0] - 14, "Speed (km/h)", "name", "start"))
    for k in range(int(round((top - bottom) / unit)) + 1):
        v = bottom + k * unit
        out.append('<path class="grid" d="M%.1f %.1fH%.1f"/>' % (X0, y(v), X1))
        out.append(text(X0 - 10, y(v) + 4, "%d" % v))
    runs: List[List[Tuple[float, float]]] = [[]]
    before = 0
    for s in drive:
        if runs[-1] and (s[1] is None or s[0] - before > BREAK_MS):
            runs.append([])
        if s[1] is not None:
            runs[-1].append((x(s[0]), y(s[1])))
            before = s[0]
    out += _speed_marks([run for run in runs if run])
    # gear: one level for each gear sampled, in their order
    unknown = gear_unknown(drive)
    out.append(text(X0, GEAR_Y[0] - 14, "Gear: not known (the source wrote 0 all the way)" if unknown else "Gear (0 neutral, below 0 reverse)",
                    "name", "start"))
    gears = [] if unknown else spans(drive, 2)
    levels = sorted({g[0] for g in gears})
    where = {g: (GEAR_Y[0] + GEAR_Y[1]) / 2 if len(levels) == 1 else GEAR_Y[1] - (GEAR_Y[1] - GEAR_Y[0]) * k / (len(levels) - 1)
             for k, g in enumerate(levels)}
    for g in levels if len(levels) <= 6 else (levels[0], levels[-1]):
        out.append('<path class="grid" d="M%.1f %.1fH%.1f"/>' % (X0, where[g], X1))
        out.append(text(X0 - 10, where[g] + 4, "%d" % g))
    for k in _drawn(gears, x):
        g, a, b = gears[k]
        rise = "V%.1f" % where[gears[k + 1][0]] if k + 1 < len(gears) and gears[k + 1][1] == b else ""
        out.append('<path class="gear" d="M%.1f %.1fH%.1f%s"/>' % (x(a), where[g], max(x(b), x(a) + 2), rise))
    # hazard: a bar where it was sampled on, a thin line where it was sampled off, nothing where no value was stored
    out.append(text(X0, HAZARD_Y[0] - 14, "Hazard lights (bar: on, thin line: off)", "name", "start"))
    lamps = spans(drive, 3)
    for k in _drawn(lamps, x):
        on, a, b = lamps[k]
        if on:
            out.append('<rect class="on" x="%.1f" y="%.1f" width="%.1f" height="%.1f" rx="2"/>'
                       % (x(a), HAZARD_Y[0], max(x(b) - x(a), 3), HAZARD_Y[1] - HAZARD_Y[0]))
        else:
            out.append('<path class="off" d="M%.1f %.1fH%.1f"/>' % (x(a), HAZARD_Y[1], max(x(b), x(a) + 2)))
    # what a pointer reads: the sample next to the middle of each column, in the browser's own tooltip; inside a break only
    # a sample of that very column
    times = [s[0] for s in drive]
    wide = (X1 - X0) / HOVERS
    for k in range(HOVERS):
        middle = t0 + int(size * (k + 0.5) / HOVERS)
        at = bisect.bisect_left(times, middle)
        beside = drive[max(at - 1, 0):at + 1]
        s = min(beside, key=lambda c: abs(c[0] - middle))
        if beside[-1][0] - beside[0][0] > BREAK_MS and abs(s[0] - middle) > size / HOVERS / 2:
            continue
        said = "%s: %s, gear %s, hazard lights %s" % (
            clock(s[0] - t0), "no speed" if s[1] is None else "%.1f km/h" % (round(s[1], 1) + 0.0), "not stored" if s[2] is None
            else "not known" if unknown else s[2],
            "not stored" if s[3] is None else "on" if s[3] else "off")
        out.append('<rect class="hover" x="%.1f" y="%.1f" width="%.1f" height="%.1f"><title>%s</title></rect>'
                   % (X0 + k * wide, SPEED_Y[0], wide, AXIS_Y - SPEED_Y[0], esc(said)))
    out.append("</svg>")
    return '<div class="chart">%s</div>\n' % "\n".join(out)


def drive_rows(drive: Sequence[Sample]) -> List[Tuple[str, str, str]]:
    """The chart in words, for a reader who cannot see it."""
    t0 = drive[0][0]
    fastest = max((s[1] for s in drive if s[1] is not None), key=abs)
    gears = sorted({s[2] for s in drive if s[2] is not None})
    held = [(clock(a - t0), clock(b - t0)) for v, a, b in spans(drive, 3) if v]
    on = list(dict.fromkeys("%s to %s" % (a, b) if a != b else "at %s" % a for a, b in held))
    lamp = "; ".join(on[:SPANS_SHOWN]) + ("; and later, see the chart" if len(on) > SPANS_SHOWN else "")
    return [("Length of the part shown", "length", clock(drive[-1][0] - t0)),
            ("Highest sampled speed (km/h)", "top-speed", "%.1f" % fastest),
            ("Gears sampled", "gears", "not known: 0 in every sample, though the car moves" if gear_unknown(drive)
             else ", ".join(str(g) for g in gears) or "no value stored"),
            ("Hazard lights sampled on", "hazard-on", lamp or ("in no sample" if any(s[3] is False for s in drive) else "no value stored"))]


HISTORY_TITLE = {False: "HISTORY: THE LAST DRIVE IN THE STORED TELEMETRY", True: "HISTORY: THE LAST DRIVE OF THE LOCAL RUN"}


def history_section(samples: Sequence[Sample], local: bool, made_ms: int) -> str:
    drive = last_drive(samples)
    notes = []
    if samples:
        with_speed = [s for s in drive or samples if s[1] is not None]          # a car without its feed still sends its hazard light
        last = (with_speed or samples)[-1][0]
        notes.append("The last sample %s%s is of %s by the sender's clock. %s when this page was made, at %s; the page does not change "
                     "after that." % ("shown" if drive else "stored", " with a speed" if with_speed else "", utc(last), age_text(last, made_ms),
                                      utc(made_ms)))
    if not drive:
        notes.append("No drive to show: " + ("in no stored sample does the car move." if samples else "the series holds no sample."))
    notes.append("The values are samples of a simulated drive, not a record of events: what begins and ends between two samples, such as a "
                 "short hazard, can be missing. Where a line breaks, no value was stored. A drive ends when the car has not moved, or "
                 "nothing was stored, for five minutes.")
    before = "".join('<p class="note">%s</p>\n' % esc(n) for n in notes) + (chart(drive) if drive else "")
    return _section("history", HISTORY_TITLE[local], ("the drive in words", "name", "value"), drive_rows(drive) if drive else (), before)


# ------------------------------------------------------------------------------------------- render

def _no_repeats(pairs: List[Tuple[str, Any]]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("a key twice")
        out[key] = value
    return out


def _parse(name: str, data: bytes, literals: Any) -> Any:
    if len(data) > (SERIES_MAX_BYTES if name == SERIES else INPUT_MAX_BYTES):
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


def local_of(texts: Mapping[str, bytes], literals: Any) -> bool:
    """Whether the inputs are a local run's fold, by the mark local_twin.py leaves: that form and nothing else, or a
    refusal. A fold is car A's only: a mark beside a fleet car's file is two things in one directory."""
    if LOCAL_FILE not in texts:
        return False
    doc = _parse(LOCAL_FILE, texts[LOCAL_FILE], literals)
    if doc != LOCAL_MARK or doc.get("local") is not True or CAR_FILE in texts:
        raise ViewError("%s is not the mark of one local run: the files beside it may be of two sources; fold or collect "
                        "again into a directory of its own" % LOCAL_FILE)
    return True


def page_of(texts: Mapping[str, bytes], literals: Any) -> str:
    """The page from the inputs' bytes: each redacted, parsed and held to the allowlist."""
    docs = {name: _parse(name, texts[name], literals) for name in INPUTS}
    local = local_of(texts, literals)
    car = car_of(texts, literals)
    history = history_section(series_samples(_parse(SERIES, texts[SERIES], literals), local, car), local, now_ms()) if SERIES in texts else ""
    vss, app, config = vss_rows(docs["vss.json"]), app_rows(docs["vss.json"]), config_rows(docs["config.json"])
    ages = (age_note(docs["vss.json"], vss), age_note(docs["vss.json"], app), age_note(docs["config.json"], config))
    return build_page(vss, config + consent_rows(docs["config.json"]), release_rows(docs["releases.json"]), car, app, local, history, ages,
                      orders_notes(docs["config.json"]), consent_note(docs["config.json"]), security_rows(docs["config.json"]))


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


def render(in_dir: Any, out_value: Any, state_dir: Any, series: Any = None) -> None:
    out = Path(os.path.abspath(str(out_value)))
    why = REDACT.in_a_work_tree(out)
    if why:
        raise ViewError("--out would lie %s: the page is written outside every work tree (nothing was written)" % why)
    if not out.parent.is_dir() or out.is_dir():
        raise ViewError("--out is not a file in a directory that exists (nothing was written)")
    literals = REDACT.load_literals(state_dir)
    _LITERALS[:] = [literals]
    texts: Dict[str, bytes] = {}
    for name in INPUTS + (CAR_FILE, LOCAL_FILE):
        path = Path(str(in_dir)) / name
        try:
            texts[name] = path.read_bytes()
        except OSError as e:
            if name in (CAR_FILE, LOCAL_FILE) and isinstance(e, FileNotFoundError) and not os.path.lexists(str(path)):
                continue                        # no file is car A, or a collect; a link that leads nowhere is not no file
            raise ViewError("%s cannot be read from --in (%s)" % (name, e.strerror or type(e).__name__)) from None
    if series is not None:
        try:
            texts[SERIES] = Path(str(series)).read_bytes()
        except OSError as e:
            raise ViewError("%s cannot be read (%s)" % (SERIES, e.strerror or type(e).__name__)) from None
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
        if name == "config.json" and TW.orders_shadow(t, car or None) == TW.WISH_SHADOW:
            # the orders stand in `wish`: the page's desired column is that shadow's, never what `config` desired holds
            doc = json.loads(outfile.read_bytes().decode("utf-8")) if outfile is not None else {}
            wish = TW.shadow_doc(t, TW.WISH_SHADOW, car)
            doc[ORDERS_FIELD] = orders_of(doc, wish, TW.changed_over(_obj(doc, "state", "reported")))
            doc["state"] = {"reported": _obj(doc, "state", "reported"), "desired": _obj(wish, "state", "desired")}
            data[name] = (json.dumps(doc, indent=1, sort_keys=True) + "\n").encode("utf-8")
            continue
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
        if os.path.lexists(str(out / LOCAL_FILE)):
            (out / LOCAL_FILE).unlink()         # an earlier fold's mark: these are the account's replies now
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
    r.add_argument("--series", metavar="FILE", help="a stored series of the same car and source: adds the last drive's speed, gear and hazard")
    c = sub.add_parser("collect", help="the three reads, under the operator role, into a directory inside the state directory")
    c.add_argument("--out", required=True, metavar="DIR", help="a directory inside the state directory")
    c.add_argument("--state-dir", metavar="STATE", help="the state directory (TWIN_STATE when not given)")
    c.add_argument("--car", type=int, choices=[k for k in CARS if k], default=0, help="the fleet car whose shadows are read, as twinctl's "
                   "--car (the twin's own thing, car A, when not given)")
    args = ap.parse_args(argv)
    try:
        if args.command == "render":
            render(args.in_dir, args.out, args.state_dir, args.series)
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
