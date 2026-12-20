"""vhal_conformance.py -- VTS-style checks of our own VHAL rows: the bridge's six (R1-R6) and the cockpit table's twelve
entries, judged from car_service's and the VHAL debug command's replies over adb (sdv/aaos; the application-layer plan
is in the project's design notes).

THE ROWS. R1-R6 are the form's rows (vhal_map.ROWS in the emulator form) and the cockpit entries are
cockpit_table.ENTRIES, both read at each run, never copied: an entry added to the table adds its checks. The
expectations are the rows' own fields. A cockpit entry is enum INT32, bool BOOLEAN or temp FLOAT, READ_WRITE and
ON_CHANGE; its areas are the table's areas of its property id.

THE CHECKS. One `cmd car_service get-carpropertyconfig <id>` per property id, then per row:
  C1 listed: the reply holds exactly one `Property:` line, and its id is the row's (the whole id, never a prefix);
  C2 valueType, C3 access (the property's and every area's), C4 changeMode: each the expected name;
  C5 areas: the set of areaIds equals the expected set (a global property: area 0 only);
  C6 range, cockpit entries only: an enum's or a bool's configArray, as a set, equals the entry's allowed codes (order
     not checked; a bool's is empty). A temperature's configArray gives the vehicle's grid (vehicle_grid): 3 or 6
     ints, each triple lo, hi, step in tenths of a degree with step > 0, lo < hi and hi - lo a multiple of step; the
     first triple is Celsius, the Fahrenheit one is judged for form only; any other array of ints is FAIL. Its area's
     f min and f max, unless both are 0.0 (no limits: not judged), equal lo / 10 and hi / 10 as binary32. TEMP_GRID is
     not asked: it is the cloud's offer, not a claim about the car. R4-R6's range is C7 over every value the row writes;
  C7 round trip: R1-R6 read with `cmd car_service get-property-value <id>`, then set by the bridge's own command text
     (the form's set_command, judged by its set_outcome) to each value of DESIGN_VALUES (R1-R3) or of Row.writes
     (R4-R6), each read back and compared (floats as binary32, vhal_map.same), then the first value set again and read
     back. A settable cockpit entry: read, set to another allowed value with `cmd car_service set-property-value <id>
     <area> <value>` (global area `0`, the units service script's form), read back, the first value set again and read
     back (an enum entry with no other allowed code: C7 UNRUN, nothing set). A temperature takes its area's grid from
     the config reply C1-C6 read (area_grid, no new call; none when C1 failed, the configArray gives none or the area's
     limits disagree: C7 UNRUN, nothing read or set; an area not listed takes the configArray's triple); its first value
     must be on that grid (grid_tenths: t / 10 as binary32 for a grid point t, never rounded), and its trial value is
     one step up, or one step down at the top. A set whose exit is not 0, or a bridge set whose reply is neither its
     success nor its failure, is UNRUN, and the read-back after it is not judged (the set may never have reached the
     VHAL); a set whose reply holds one of SET_FAILURE_WORDS fails, and its reply's first line is the printed field. The
     first value is set again whenever a set was sent, also when the runner raises (Ctrl-C at the default runner) before
     the set back ran. A report-only entry is read and never set; its value is held to the vehicle's grid (a
     temperature) or checked with allowed_value (the others).

THE VERDICTS. Each check of each row is PASS, FAIL or UNRUN. UNRUN is a reply that cannot be judged: empty, a non-zero
exit, `No property`, or text not of the reply's form (and every later check that rests on it). A check of several
steps is FAIL on any FAIL, else UNRUN on any UNRUN, else PASS (`combine`). The run is PASS only when every check is
PASS, FAIL on any FAIL, and INCOMPLETE otherwise; the CLI exits 0, 1 or 2 (2 also for a refused start, when nothing
was asked). The report holds row, check and verdict, and on a FAIL the expected and the printed field, cut to
LOG_TEXT_MAX; on an UNRUN a fixed reason. The parser never takes a timestamp, an ElapsedRealtimeNanos or a sample rate
into a result, and the report holds no timing of any kind. A value's unit word (`17.0 CELSIUS`) is skipped, not judged.
A value line is read in two shapes, and only these: API 35's `Status: NAME(0x..), ` and Android 17's `SystemStatus:
NAME(0x..), VendorStatus: N, ` in its place; the status judged is Status's or SystemStatus's name, and a VendorStatus
(the vendor's meaning) is never judged.

ADB. Every call goes through an injected runner that takes an argv list and returns (exit, output): `adb -s SERIAL
shell ARG...`, each ARG held to vhal_map's character set, never a shell string. The serial is checked by
vhal_form.check_serial for the form; a network serial is connected first (`adb connect`), as vhal_form's rule asks,
and the connect holds only when it exits 0 and answers a line of CONNECTED naming that serial (vhal_sink's reading;
adb may exit 0 on a connect that failed); else every check is UNRUN. The CLI takes a serial at an IPv4 address only
with `--form` named (vhal_form.resolve). `--out` is refused inside a git work tree, and when it cannot be made, both
before any adb call: a run's report stays outside every repository.

Standard library only, and sdv/aaos's vhal_map, vhal_form and cockpit_table. Every number here is a design value or
comes from those modules, except a temperature's grid, which comes from the device's reply; nothing here is a result.

A run on the AVD needs `adb root` beforehand and nothing else writing to the VHAL meanwhile, and on Windows `--adb`
names adb.exe when adb is not on PATH.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, FrozenSet, List, Optional, Sequence, Tuple, Union

sys.dont_write_bytecode = True     # no __pycache__ beside the modules it imports
import cockpit_table as ct  # noqa: E402
import vhal_form as vf  # noqa: E402
import vhal_map as vm  # noqa: E402

PASS, FAIL, UNRUN, INCOMPLETE = "PASS", "FAIL", "UNRUN", "INCOMPLETE"
EXIT_CODES: Dict[str, int] = {PASS: 0, FAIL: 1, INCOMPLETE: 2}
CHECKS: Tuple[str, ...] = ("C1", "C2", "C3", "C4", "C5", "C6", "C7")
R_CHECKS: Tuple[str, ...] = ("C1", "C2", "C3", "C4", "C5", "C7")
CONFIG_CHECKS: Tuple[str, ...] = ("C1", "C2", "C3", "C4", "C5", "C6")
LOG_TEXT_MAX = 200     # vhal_core's (a test holds them equal; vhal_core is not imported here)
RUN_TIMEOUT_S = 30.0   # design: one adb call's bound in the default runner
REPORT_FILE = "conformance.json"
DEFAULT_ADB = "adb"
CAR_SERVICE: Tuple[str, ...] = ("cmd", "car_service")
CONFIG_VERB, GET_VALUE_VERB, SET_VALUE_VERB = "get-carpropertyconfig", "get-property-value", "set-property-value"
COCKPIT_TYPE: Dict[str, str] = {"enum": "INT32", "bool": "BOOLEAN", "temp": "FLOAT"}
COCKPIT_ACCESS, COCKPIT_CHANGE_MODE = "READ_WRITE", "ON_CHANGE"
GLOBAL_AREAS: FrozenSet[int] = frozenset({0})
# Design: R1-R3's sampled values: 0.0, one positive and, for the signed R1 and R3, one negative; each exact in binary32.
DESIGN_VALUES: Dict[str, Tuple[float, ...]] = {"R1": (0.0, 12.5, -2.5), "R2": (0.0, 25.0), "R3": (0.0, 10.5, -10.5)}
# Design: a set-property-value reply holding one of these (case folded) failed; car_service's success reply is unread.
SET_FAILURE_WORDS: Tuple[str, ...] = ("fail", "exception", "error", "invalid", "no property", "unknown", "denied",
                                      "usage")
CONNECTED: Tuple[str, ...] = ("connected to ", "already connected to ")   # vhal_sink's; it is not imported here

Runner = Callable[[List[str]], Tuple[int, str]]
Value = Union[int, float, bool]
Grid = Tuple[int, int, int]     # lo, hi, step of a temperature, tenths of a degree Celsius

HEX = r"(0x[0-9a-fA-F]{1,8})"
NAME = r"[A-Za-z0-9_]*"
PROPERTY_RE = re.compile(r"Property:%s\((0x[0-9a-fA-F]+)\)," % NAME)
FIELD_RE: Dict[str, re.Pattern[str]] = {
    f: re.compile(r"(?:^|[ ,])%s:([A-Za-z0-9_]+)\(0x[0-9a-fA-F]+\)" % f) for f in ("valueType", "access", "changeMode")}
CONFIG_ARRAY_RE = re.compile(r"\bconfigArray:\[([^\]]*)\]")
AREA_RE = re.compile(r"areaId:%s\(%s\), access:([A-Za-z0-9_]+)\(0x[0-9a-fA-F]+\), f min:(-?\d{1,20}\.\d{1,20}), "
                     r"f max:(-?\d{1,20}\.\d{1,20}),.*\Z" % (NAME, HEX))
VALUE_LINE_RE = re.compile(
    r"HalPropValue\{Property ID: %s\(%s\), Area ID: %s\(%s\), ElapsedRealtimeNanos: -?\d{1,20}, Status: ([A-Z_]+)"
    r"\(0x[0-9a-fA-F]+\), Value: ([^{}]*)\}\Z" % (NAME, HEX, NAME, HEX))
# Android 17's value line (Google's build 16968706): `SystemStatus: NAME(0x..), VendorStatus: N, `
# where API 35 prints `Status: NAME(0x..), `. The same four groups: id, area, the status judged, the value.
VALUE_LINE_17_RE = re.compile(
    r"HalPropValue\{Property ID: %s\(%s\), Area ID: %s\(%s\), ElapsedRealtimeNanos: -?\d{1,20}, SystemStatus: "
    r"([A-Z_]+)\(0x[0-9a-fA-F]+\), VendorStatus: -?\d{1,10}, Value: ([^{}]*)\}\Z" % (NAME, HEX, NAME, HEX))
INT_VALUE_RE = re.compile(r"[A-Za-z][A-Za-z0-9_]*\((0x[0-9a-fA-F]{1,8})\)\Z|(-?\d{1,10})\Z")   # NAME(0x31) or 144
FLOAT_VALUE_RE = re.compile(r"(-?\d{1,20}(?:\.\d{1,20})?(?:[eE][-+]?\d{1,3})?)(?: [A-Z][A-Z_]*)?\Z")
BOOL_VALUES: Dict[str, bool] = {"TRUE": True, "FALSE": False}


@dataclass(frozen=True)
class Result:
    row: str
    check: str
    verdict: str
    expected: str = ""
    printed: str = ""
    why: str = ""


@dataclass(frozen=True)
class Subject:
    """One checked row: a bridge row (row set) or a cockpit entry (entry set)."""
    name: str
    prop_id: int
    area: int
    value_type: str
    access: str
    change_mode: str
    areas: FrozenSet[int]
    checks: Tuple[str, ...]
    row: Optional[vm.Row] = None
    entry: Optional[ct.Entry] = None


def subjects(form: vf.Form = vf.EMULATOR) -> List[Subject]:
    """The form's rows, then the cockpit table's entries, as they stand now."""
    out = [Subject(r.name, r.prop_id, 0, r.vhal_type, r.access, r.change_mode, GLOBAL_AREAS, R_CHECKS, row=r)
           for r in form.rows]
    entries = ct.ENTRIES
    for e in entries:
        areas = frozenset(x.area for x in entries if x.prop_id == e.prop_id)
        out.append(Subject(e.key, e.prop_id, e.area, COCKPIT_TYPE[e.kind], COCKPIT_ACCESS, COCKPIT_CHANGE_MODE, areas,
                           CHECKS, entry=e))
    return out


def combine(verdicts: Sequence[str]) -> str:
    """FAIL on any FAIL, else UNRUN on any UNRUN (or none at all), else PASS."""
    if FAIL in verdicts:
        return FAIL
    if not verdicts or UNRUN in verdicts:
        return UNRUN
    return PASS


def run_verdict(results: Sequence[Result]) -> str:
    """PASS only when every check is PASS; FAIL on any FAIL; INCOMPLETE otherwise."""
    vs = [r.verdict for r in results]
    if FAIL in vs:
        return FAIL
    if vs and all(v == PASS for v in vs):
        return PASS
    return INCOMPLETE


def _cut(text: str) -> str:
    return "".join(c if " " <= c <= "~" else "?" for c in text)[:LOG_TEXT_MAX]


# --- adb ------------------------------------------------------------------------------------------------------------

def shell_argv(adb: str, serial: str, args: Sequence[str]) -> List[str]:
    """`adb -s SERIAL shell ARG...`, each ARG non-empty and held to vhal_map's character set; ValueError else."""
    if not args:
        raise ValueError("no shell arguments")
    for a in args:
        if not a:
            raise ValueError("an empty shell argument")
        vm.check_shell_text(a)
    return [adb, "-s", serial, "shell"] + list(args)


def default_runner(argv: List[str]) -> Tuple[int, str]:
    """Runs argv with no shell; (exit, stdout and stderr). An adb that cannot start or hangs is exit -1."""
    if not isinstance(argv, list) or not all(isinstance(a, str) for a in argv):
        raise TypeError("the runner takes an argv list of strings, never a shell string")
    try:
        p = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=RUN_TIMEOUT_S, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return -1, ""
    return p.returncode, p.stdout.decode("utf-8", "replace")


def _lines(text: str) -> List[str]:
    return [s for s in (ln.rstrip("\r") for ln in text.split("\n")) if s.strip()]


class _Reply:
    """One shell reply: its exit and its non-empty lines; `unrun` names why it cannot be judged, or is ''."""

    def __init__(self, rc: int, text: str, no_property: str) -> None:
        self.lines = _lines(text)
        self.unrun = ""
        if rc != 0:
            self.unrun = "exit not 0"
        elif not self.lines:
            self.unrun = "empty reply"
        elif any(no_property in s for s in self.lines):
            self.unrun = "No property"


# --- the parsers ----------------------------------------------------------------------------------------------------

@dataclass
class Config:
    ids: List[int]
    fields: Dict[str, Optional[str]]
    config_array: Optional[List[int]]
    areas: Optional[Dict[int, Tuple[str, float, float]]]


def parse_config(lines: Sequence[str]) -> Optional[Config]:
    """The `Property:` ids of a get-carpropertyconfig reply and, for its first block, the fields; None when the reply
    holds no `Property:` line."""
    starts = [i for i, s in enumerate(lines) if s.lstrip().startswith("Property:")]
    if not starts:
        return None
    ids = []
    for i in starts:
        m = PROPERTY_RE.match(lines[i].lstrip())
        ids.append(int(m.group(1), 16) if m else -1)
    end = starts[1] if len(starts) > 1 else len(lines)
    block = [s.strip() for s in lines[starts[0]:end]]
    head = " ".join(s for s in block if not s.startswith("areaId:"))
    fields: Dict[str, Optional[str]] = {}
    for f, rx in FIELD_RE.items():
        found = rx.findall(head)
        fields[f] = found[0] if len(found) == 1 else None
    cfg_array: Optional[List[int]] = None
    found_arr = CONFIG_ARRAY_RE.findall(head)
    if len(found_arr) == 1:
        items = [x.strip() for x in found_arr[0].split(",")] if found_arr[0].strip() else []
        if all(re.fullmatch(r"-?\d{1,10}", x) for x in items):
            cfg_array = [int(x) for x in items]
    areas: Optional[Dict[int, Tuple[str, float, float]]] = {}
    for s in block:
        if s.startswith("areaId:"):
            m = AREA_RE.match(s)
            if not m or areas is None:
                areas = None
                continue
            areas[int(m.group(1), 16)] = (m.group(2), float(m.group(3)), float(m.group(4)))
    return Config(ids, fields, cfg_array, areas)


def parse_value(lines: Sequence[str], prop_id: int, area: int, value_type: str) -> Tuple[Optional[Value], str]:
    """(the value, its printed text) of a get-property-value reply of one line for that id and area, in API 35's shape
    or Android 17's; (None, why). A VendorStatus is not judged."""
    if len(lines) != 1:
        return None, "not one value line"
    line = lines[0].strip()
    m = VALUE_LINE_RE.match(line) or VALUE_LINE_17_RE.match(line)
    if not m or int(m.group(1), 16) != prop_id or int(m.group(2), 16) != area:
        return None, "not a value line of the asked id and area"
    if m.group(3) != "AVAILABLE":
        return None, "status not AVAILABLE"
    text = m.group(4)
    if value_type == "BOOLEAN":
        b = BOOL_VALUES.get(text)
        return (b, text) if b is not None else (None, "not a boolean value")
    if value_type == "INT32":
        mi = INT_VALUE_RE.match(text)
        if not mi:
            return None, "not an int value"
        return (int(mi.group(1), 16) if mi.group(1) else int(mi.group(2))), text
    mf = FLOAT_VALUE_RE.match(text)
    if not mf:
        return None, "not a float value"
    try:
        return vm.f32(float(mf.group(1))), text
    except vm.OutOfRange:
        return None, "not a binary32 value"


# --- the vehicle's grid ---------------------------------------------------------------------------------------------

def _triple_ok(lo: int, hi: int, step: int) -> bool:
    return step > 0 and lo < hi and (hi - lo) % step == 0


def vehicle_grid(config_array: Optional[Sequence[int]]) -> Optional[Grid]:
    """A temperature configArray's Celsius lo, hi, step: 3 or 6 ints, each triple well formed; None else."""
    if config_array is None or len(config_array) not in (3, 6):
        return None
    if not all(_triple_ok(*config_array[i:i + 3]) for i in range(0, len(config_array), 3)):
        return None
    lo, hi, step = config_array[:3]
    return lo, hi, step


def _same32(a: float, b: float) -> bool:
    """a and b are one binary32 (vhal_map.same after one rounding each); False for one beyond binary32."""
    try:
        return vm.same(vm.f32(a), vm.f32(b))
    except vm.OutOfRange:
        return False


def grid_tenths(grid: Grid, value: object) -> Optional[int]:
    """The grid point t (lo <= t <= hi, t - lo a multiple of step) whose t / 10 is value as binary32; None when
    value is not a finite float or is on no grid point. Never rounded to the grid."""
    if type(value) is not float or not math.isfinite(value):
        return None
    lo, hi, step = grid
    try:
        near = math.floor(value * 10)
    except OverflowError:       # a finite double whose tenths are past every float: beyond binary32 anyway
        return None
    for t in (near - 1, near, near + 1, near + 2):
        if lo <= t <= hi and (t - lo) % step == 0 and _same32(t / 10, value):
            return t
    return None


def limits_agree(grid: Grid, fmin: float, fmax: float) -> bool:
    """An area's f min and f max agree with the grid's ends as binary32, or are both 0.0: no limits."""
    if fmin == 0.0 and fmax == 0.0:
        return True     # no limits: the area takes the configArray's triple
    lo, hi, _step = grid
    if not (_same32(fmin, lo / 10) and _same32(fmax, hi / 10)):
        return False
    return True


def area_grid(cfg: Config, area: int) -> Optional[Grid]:
    """One area's grid: the configArray's triple, None when it gives none or the area's limits disagree. An
    area not listed has no limits to disagree and takes the triple."""
    grid = vehicle_grid(cfg.config_array)
    if grid is None or cfg.areas is None or area not in cfg.areas:
        return grid
    _acc, fmin, fmax = cfg.areas[area]
    return grid if limits_agree(grid, fmin, fmax) else None


def same_value(a: Value, b: Value) -> bool:
    """One type, one value; floats by their binary32 bits (vhal_map.same)."""
    if isinstance(a, float) or isinstance(b, float):
        return vm.same(a, b)
    return type(a) is type(b) and a == b


# --- the checker ----------------------------------------------------------------------------------------------------

class Checker:
    def __init__(self, serial: str, runner: Runner, form: vf.Form = vf.EMULATOR, adb: str = DEFAULT_ADB) -> None:
        self.kind = vf.check_serial(form, serial)
        self.serial = serial
        self.runner = runner
        self.form = form
        self.adb = adb
        self.configs: Dict[int, _Reply] = {}

    def shell(self, args: Sequence[str]) -> _Reply:
        rc, text = self.runner(shell_argv(self.adb, self.serial, args))
        return _Reply(rc, text, self.form.no_property)

    def run(self) -> List[Result]:
        subs = subjects(self.form)
        if self.kind == "network":
            rc, text = self.runner([self.adb, "connect", self.serial])
            held = [prefix + self.serial for prefix in CONNECTED]     # a line naming this serial, never another's
            if rc != 0 or not any(ln.strip() in held for ln in text.splitlines()):
                return [Result(s.name, c, UNRUN, why="adb connect failed") for s in subs for c in s.checks]
        results: List[Result] = []
        for s in subs:
            if s.row is not None and s.name in self.form.unsupported:
                results += [Result(s.name, c, UNRUN, why="the form names the row unsupported") for c in s.checks]
                continue
            results += self.config_checks(s)
            results.append(self.round_trip(s))
        return results

    # C1-C6
    def config_checks(self, s: Subject) -> List[Result]:
        if s.prop_id not in self.configs:
            self.configs[s.prop_id] = self.shell(list(CAR_SERVICE) + [CONFIG_VERB, "0x%08x" % s.prop_id])
        reply = self.configs[s.prop_id]
        wanted = [c for c in CONFIG_CHECKS if c in s.checks]
        cfg = None if reply.unrun else parse_config(reply.lines)
        if cfg is None:
            why = reply.unrun or "no Property line"
            return [Result(s.name, c, UNRUN, why=why) for c in wanted]
        out: List[Result] = []
        if len(cfg.ids) != 1 or cfg.ids[0] != s.prop_id:
            out.append(Result(s.name, "C1", FAIL, "one Property line of 0x%08x" % s.prop_id,
                              _cut(", ".join("%#x" % i if i >= 0 else "?" for i in cfg.ids))))
            return out + [Result(s.name, c, UNRUN, why="C1 failed") for c in wanted[1:]]
        out.append(Result(s.name, "C1", PASS))
        for check, field, want in (("C2", "valueType", s.value_type), ("C3", "access", s.access),
                                   ("C4", "changeMode", s.change_mode)):
            got = cfg.fields[field]
            if check == "C3" and got is not None:
                got = _access(got, cfg.areas)
            if got is None:
                out.append(Result(s.name, check, UNRUN, why="no single %s field of the form" % field))
            elif got != want:
                out.append(Result(s.name, check, FAIL, want, _cut(got)))
            else:
                out.append(Result(s.name, check, PASS))
        out.append(self.c5(s, cfg))
        if "C6" in s.checks:
            out.append(self.c6(s, cfg))
        return out

    def c5(self, s: Subject, cfg: Config) -> Result:
        if cfg.areas is None:
            return Result(s.name, "C5", UNRUN, why="an areaId line not of the form")
        got = frozenset(cfg.areas)
        if got != s.areas:
            return Result(s.name, "C5", FAIL, _cut(_areas(s.areas)), _cut(_areas(got)))
        return Result(s.name, "C5", PASS)

    def c6(self, s: Subject, cfg: Config) -> Result:
        e = s.entry
        assert e is not None
        if cfg.config_array is None:
            return Result(s.name, "C6", UNRUN, why="no configArray of the form")
        if e.kind != "temp":
            if set(cfg.config_array) != set(e.allowed):
                return Result(s.name, "C6", FAIL, _cut(_ints(sorted(e.allowed))), _cut(_ints(cfg.config_array)))
            return Result(s.name, "C6", PASS)
        grid = vehicle_grid(cfg.config_array)
        if grid is None:
            return Result(s.name, "C6", FAIL, "a well-formed configArray", _cut(_ints(cfg.config_array)))
        if cfg.areas is None or s.area not in cfg.areas:
            return Result(s.name, "C6", UNRUN, why="the entry's area is not listed")
        _acc, fmin, fmax = cfg.areas[s.area]
        if not limits_agree(grid, fmin, fmax):
            return Result(s.name, "C6", FAIL, "f min %.1f f max %.1f" % (grid[0] / 10, grid[1] / 10),
                          _cut("f min %r f max %r" % (fmin, fmax)))
        return Result(s.name, "C6", PASS)

    # C7
    def read(self, s: Subject) -> Tuple[Optional[Value], str, str]:
        """(the value, its printed text, why it is UNRUN or '')."""
        args = list(CAR_SERVICE) + [GET_VALUE_VERB, "0x%08x" % s.prop_id]
        if s.area:
            args.append("0x%x" % s.area)
        reply = self.shell(args)
        if reply.unrun:
            return None, "", reply.unrun
        value, text = parse_value(reply.lines, s.prop_id, s.area, s.value_type)
        if value is None:
            return None, "", text
        return value, text, ""

    def grid(self, prop_id: int, area: int) -> Optional[Grid]:
        """The area's grid from the config reply C1-C6 read (no new call); None when it gave C1 no single Property
        line of that id, or area_grid none."""
        reply = self.configs.get(prop_id)
        cfg = None if reply is None or reply.unrun else parse_config(reply.lines)
        if cfg is None or cfg.ids != [prop_id]:
            return None
        return area_grid(cfg, area)

    def round_trip(self, s: Subject) -> Result:
        e = s.entry
        grid: Optional[Grid] = None
        if e is not None and e.kind == "temp":
            grid = self.grid(s.prop_id, s.area)
            if grid is None:
                return Result(s.name, "C7", UNRUN, why="no grid in the config")
        first, first_text, why = self.read(s)
        if first is None:
            return Result(s.name, "C7", UNRUN, why=why)
        if grid is not None and grid_tenths(grid, first) is None:
            return Result(s.name, "C7", FAIL, "a value on the vehicle's grid", _cut(first_text))
        if e is not None and grid is None and not ct.allowed_value(e, first):
            return Result(s.name, "C7", FAIL, "a value the table allows", _cut(first_text))
        if e is not None and not e.settable:
            return Result(s.name, "C7", PASS)
        values = list(self.trial_values(s, first, grid))
        if not values:
            return Result(s.name, "C7", UNRUN, why="no other allowed value to set")
        steps: List[str] = []
        fail: Optional[Result] = None
        sent = setting_back = False
        before_back = len(values)       # the sets before the set back
        try:
            for v in values + [first]:
                setting_back = before_back == 0
                before_back -= 1
                sent = True
                set_verdict, set_text = self.set(s, v)
                steps.append(set_verdict)
                if set_verdict == FAIL and fail is None:
                    fail = Result(s.name, "C7", FAIL, "the set of %s accepted" % _shown(v), _cut(set_text))
                got, got_text, why = self.read(s)
                if set_verdict == UNRUN:
                    steps.append(UNRUN)     # the set may never have reached the VHAL: its read-back is not judged
                elif got is None:
                    steps.append(UNRUN)
                elif not same_value(v, got):
                    steps.append(FAIL)
                    if fail is None:
                        fail = Result(s.name, "C7", FAIL, _cut(_shown(v)), _cut(got_text))
                else:
                    steps.append(PASS)
        finally:
            if sent and not setting_back:
                self.set_back(s, first)
        verdict = combine(steps)
        if verdict == FAIL and fail is not None:
            return fail
        if verdict == UNRUN:
            return Result(s.name, "C7", UNRUN, why="a set or a read back could not be judged")
        return Result(s.name, "C7", verdict)

    def trial_values(self, s: Subject, first: Value, grid: Optional[Grid]) -> Sequence[Value]:
        """The values set before the first value is set again; none for an enum entry with no other allowed code. A
        temperature's is one step of the area's grid up from the first value, or one down at the grid's top; none with
        no grid or a first value off it."""
        r, e = s.row, s.entry
        if r is not None:
            if r.vhal_type == "FLOAT":
                return [vm.f32(x) for x in DESIGN_VALUES[r.name]]
            return [vm.ENUMS[r.data_enum or ""][w] for w in r.writes]
        assert e is not None
        if e.kind == "bool":
            return [not first]
        if e.kind == "enum":
            return [c for c in e.allowed if c != first][:1]
        t = None if grid is None else grid_tenths(grid, first)
        if grid is None or t is None:
            return []
        _lo, hi, step = grid
        return [vm.f32((t + step if t + step <= hi else t - step) / 10)]

    def set(self, s: Subject, v: Value) -> Tuple[str, str]:
        """(PASS, FAIL or UNRUN, the reply's first non-empty line) for one set of v."""
        if s.row is not None:
            args = self.form.set_command(s.row, v).split(" ")
            rc, text = self.runner(shell_argv(self.adb, self.serial, args))
            first_line = next(iter(_lines(text)), "")
            if rc != 0:
                return UNRUN, first_line
            outcome, _other = self.form.set_outcome(_lines(text))
            return {"ok": PASS, "failed": FAIL}.get(outcome, UNRUN), first_line
        args = list(CAR_SERVICE) + [SET_VALUE_VERB, "0x%08x" % s.prop_id, "0x%x" % s.area if s.area else "0",
                                    _set_text(v)]
        rc, text = self.runner(shell_argv(self.adb, self.serial, args))
        first_line = next(iter(_lines(text)), "")
        if rc != 0:
            return UNRUN, first_line
        folded = text.lower()
        if any(w in folded for w in SET_FAILURE_WORDS):
            return FAIL, first_line
        return PASS, first_line

    def set_back(self, s: Subject, first: Value) -> None:
        """One set of the first value after the round trip broke off; its outcome is not judged."""
        try:
            self.set(s, first)
        except Exception:     # the error that broke the round trip off is the one raised
            pass


def _set_text(v: Value) -> str:
    """A cockpit value as set-property-value takes it: a code in decimal, true or false, a temperature as NN.N."""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return "%d" % v
    return "%.1f" % v


def _shown(v: Value) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return "%#x" % v
    return vm.format_float(v)


def _access(prop: str, areas: Optional[Dict[int, Tuple[str, float, float]]]) -> Optional[str]:
    """The property's access when every area's is the same; the property's and the areas' else; None with no areas."""
    if areas is None:
        return None
    if all(a[0] == prop for a in areas.values()):
        return prop
    return "%s; areas %s" % (prop, ", ".join("%#x %s" % (k, v[0]) for k, v in sorted(areas.items())))


def _areas(areas: FrozenSet[int]) -> str:
    return ", ".join("%#x" % a for a in sorted(areas))


def _ints(xs: Sequence[int]) -> str:
    return "[%s]" % ", ".join("%d" % x for x in xs)


def check_device(serial: str, runner: Runner, form: vf.Form = vf.EMULATOR, adb: str = DEFAULT_ADB) -> List[Result]:
    """Every check of every row; vhal_form.FormRefused, before any call, for a serial the form does not take."""
    return Checker(serial, runner, form, adb).run()


# --- the report -----------------------------------------------------------------------------------------------------

def report(results: Sequence[Result], form_name: str) -> Dict[str, object]:
    checks: List[Dict[str, str]] = []
    for r in results:
        item = {"row": r.row, "check": r.check, "verdict": r.verdict}
        if r.verdict == FAIL:
            item["expected"] = _cut(r.expected)
            item["printed"] = _cut(r.printed)
        elif r.verdict == UNRUN:
            item["why"] = _cut(r.why)
        checks.append(item)
    return {"run": run_verdict(results), "form": form_name, "checks": checks}


def format_lines(results: Sequence[Result]) -> List[str]:
    out = []
    for r in results:
        tail = ""
        if r.verdict == FAIL:
            tail = " expected %s printed %s" % (_cut(r.expected), _cut(r.printed))
        elif r.verdict == UNRUN:
            tail = " (%s)" % _cut(r.why)
        out.append("%s %s %s%s\n" % (r.row, r.check, r.verdict, tail))
    out.append("run %s\n" % run_verdict(results))
    return out


def in_a_work_tree(path: Path) -> bool:
    """path or a parent of it holds a `.git` (a repository or a worktree's file)."""
    p = path.resolve()
    return any((q / ".git").exists() for q in [p] + list(p.parents))


def main(argv: Optional[Sequence[str]] = None, runner: Optional[Runner] = None) -> int:
    ap = argparse.ArgumentParser(description="VTS-style checks of the bridge's rows and the cockpit entries over adb.")
    ap.add_argument("--serial", required=True, help="adb serial (emulator-5554, or HOST:PORT with --form)")
    ap.add_argument("--form", choices=vf.FORMS, default=None, help="the form (default: by the serial, emulator)")
    ap.add_argument("--out", required=True, help="directory for %s, outside every git work tree" % REPORT_FILE)
    ap.add_argument("--adb", default=DEFAULT_ADB, help="the adb program")
    args = ap.parse_args(argv)
    out = Path(args.out)
    try:
        name, serial = vf.resolve(args.form, args.serial, args.serial)
        form = vf.form_named(name)
        vf.check_serial(form, serial)
    except vf.FormRefused as exc:
        print("vhal_conformance: refused: %s" % exc, file=sys.stderr)
        return EXIT_CODES[INCOMPLETE]
    if in_a_work_tree(out):
        print("vhal_conformance: refused: --out is inside a git work tree; a run's report stays outside it",
              file=sys.stderr)
        return EXIT_CODES[INCOMPLETE]
    try:
        out.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        print("vhal_conformance: refused: --out cannot be made (%s)" % exc.__class__.__name__, file=sys.stderr)
        return EXIT_CODES[INCOMPLETE]
    results = check_device(serial, runner if runner is not None else default_runner, form, args.adb)
    (out / REPORT_FILE).write_text(json.dumps(report(results, name), indent=1) + "\n", encoding="utf-8")
    sys.stdout.write("".join(format_lines(results)))
    return EXIT_CODES[run_verdict(results)]


if __name__ == "__main__":
    sys.exit(main())
