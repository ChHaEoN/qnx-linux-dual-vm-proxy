"""vhal_map.py -- the AAOS emulator bridge's map, conversions, command text and meta check (sdv/aaos).

The bridge moves the AAOS emulator's vehicle state from the SDV stack's KUKSA databroker: it reads five VSS paths and
writes six properties of the emulator's fake VHAL through the reference VHAL's debug `--set` (the bridge specification
is in the project's design notes). This module is the pure half: no process, no clock, no socket. vhal_core.py drives a
shell with it.

THE MAP. Each row has one VSS source; the gear's source feeds two rows.

    row  VSS source                                    VHAL property               id          conversion
    R1   Vehicle.DualVm.Motion.LongitudinalVelocity    PERF_VEHICLE_SPEED          0x11600207  as it is (m/s, signed)
    R2   Vehicle.Speed                                 PERF_VEHICLE_SPEED_DISPLAY  0x11600208  km/h / 3.6
    R3   Vehicle.Chassis.Axle.Row1.SteeringAngle       PERF_STEERING_ANGLE         0x11600209  negate (VSS positive left)
    R4   Vehicle.Powertrain.Transmission.CurrentGear   GEAR_SELECTION              0x11400400  0 NEUTRAL, >0 DRIVE, <0 REVERSE
    R5   the same                                      CURRENT_GEAR                0x11400401  0 NEUTRAL, <0 REVERSE, n GEAR_n
    R6   Vehicle.Body.Lights.Hazard.IsSignaling        HAZARD_LIGHTS_STATE         0x11400e03  false OFF, true ON

Ids, types, change modes, access and units follow Android's VehiclePropertyIds reference and VehicleProperty.aidl.
VehicleGear and VehicleLightState are interface enum values, checked against the metadata below. The bridge writes
no property in NOT_WRITTEN, including PARKING_BRAKE_ON; tests hold every row apart from that set.

THE CONVERSIONS. A float row takes an int or a float (never a bool or a string), refuses NaN, the infinities and a value
that overflows binary32, and gives the binary32 the VHAL will hold: R2 divides in binary64 and rounds once. The two
speeds, R1 and R2, are refused above SPEED_MAX_KMH. A gear is an
int of magnitude 9 or less; anything else, a float gear among them, is refused, never clamped. Gear 0 is
GEAR_NEUTRAL on both rows, at a standstill too: no row writes GEAR_PARK. R4 writes no numbered gear and R5 never
GEAR_DRIVE. R6 takes a bool only. A refusal is OutOfRange; the sink counts it and writes nothing.

THE COMMAND TEXT. One shell line per tick:

    echo; echo __vhb_p <id>; dumpsys android.hardware.automotive.vehicle.IVehicle/default --set <id> -f|-i <value>; ...;
    echo; echo __vhb_t <seq>

with ids in the `0x` form (numeric ids, never names), `-f` for a float and `-i` for an int. A float is written with
the fewest significant digits that read back as the same binary32, in positional notation (no exponent, so no `+`).
Every line is checked: no character outside [0-9a-zA-Z._ /;$-] reaches the shell, and the line's one LF ends it. The
design's tail marker is `echo __vhb_t <seq> $?`; `?` is outside that set, so the marker here carries no exit status (the
sink judges each command by its output, not by a status). The bare `echo` before each marker is this code's addition to
the shell line: it ends a command's output that lacks its last LF, so every marker stands on a line of its own and is
never swallowed by the text before it (the empty line it leaves is skipped, as every empty line is).

THE REPLIES. Between two markers is one command's output. A trailing CR is stripped and empty lines skipped. A
`--set` succeeded when a line starts `Set property: `; `failed to set property` and `No property` are the reference
VHAL's failure strings; anything else is unexpected. A `--get` answering `No property` marks its row unsupported.
`get_value_kind` reads the kind of the one value a `--get` printed, from the RawPropValues fields on the lines that
hold the value mark: INT32 when `int32Values` holds one value and `floatValues` none, FLOAT the other way round, and
None for anything else (no such line, a field missing or named twice, both or neither holding a value, two values, a
value not written as a number of the row's kind, `int64Values` or `byteValues` holding a value, or lines of two
kinds). The field names are the AIDL RawPropValues' (the board's `--get` replies print them), not a form's. It does not
read the line's `status` or its `prop` number.

THE META CHECK. `meta_check(FILE)` holds the table to the image's types-meta JSON: each row's id listed once, its
`data_enum` the one the row assumes (none for a float row), and each enum value the row writes defined with that value.
Properties are matched by id: the metadata's names are not always the constants'.

THE FORMS. The service, the verbs, the flags, the reply strings and the ids above are the emulator form's, and the
defaults of set_command, get_command, set_outcome, get_outcome and meta_check; vhal_form.py hands them a form's own
(the board's), so this module holds no board value.

Standard library only; nothing here imports another sdv package. Its numbers are facts of the sources above or the
specification's design; it holds no result.
"""
from __future__ import annotations

import decimal
import json
import math
import re
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Mapping, Optional, Sequence, Tuple, Union

SERVICE = "android.hardware.automotive.vehicle.IVehicle/default"   # reference VHAL service
DUMPSYS = "dumpsys"
PROP_MARK = "__vhb_p"
TICK_MARK = "__vhb_t"
SUCCESS_PREFIX = "Set property: "                                    # reference VHAL success prefix
NO_PROPERTY = "No property"                                          # protocol failure prefix
FAILURE_STRINGS = ("failed to set property", NO_PROPERTY)            # protocol failure strings
GET_VALUE_MARK = "VehiclePropValue{"                                 # what a --get answers with a value
SET_VERB, GET_VERB = "--set", "--get"                                # the reference VHAL's debug commands
FLOAT_FLAG, INT_FLAG = "-f", "-i"                                    # their value arguments
SHELL_ALLOWED = re.compile(r"[0-9a-zA-Z._ /;$-]*\Z")                # the design
VALUE_FIELDS: Dict[str, str] = {"INT32": "int32Values", "FLOAT": "floatValues"}   # RawPropValues' field per row kind
OTHER_VALUE_FIELDS: Tuple[str, ...] = ("int64Values", "byteValues")              # RawPropValues' fields no row fills
VALUE_TEXT: Dict[str, re.Pattern[str]] = {                          # one value, a number of the row's kind
    "INT32": re.compile(r"[-+]?\d+\Z"),
    "FLOAT": re.compile(r"[-+]?(\d+\.?\d*|\.\d+)([eE][-+]?\d+)?\Z|[-+]?(nan|inf)\Z", re.I),
}

# VehicleGear
VEHICLE_GEAR: Dict[str, int] = {
    "GEAR_UNKNOWN": 0x0, "GEAR_NEUTRAL": 0x1, "GEAR_REVERSE": 0x2, "GEAR_PARK": 0x4, "GEAR_DRIVE": 0x8,
    "GEAR_1": 0x10, "GEAR_2": 0x20, "GEAR_3": 0x40, "GEAR_4": 0x80, "GEAR_5": 0x100, "GEAR_6": 0x200,
    "GEAR_7": 0x400, "GEAR_8": 0x800, "GEAR_9": 0x1000,
}
# VehicleLightState interface enum
VEHICLE_LIGHT_STATE: Dict[str, int] = {"OFF": 0, "ON": 1, "DAYTIME_RUNNING": 2}
ENUMS: Dict[str, Dict[str, int]] = {"VehicleGear": VEHICLE_GEAR, "VehicleLightState": VEHICLE_LIGHT_STATE}

# The beat to the cockpit app: which rows are current (BridgeModel.kt's BridgeChannel; tests/test_sdv_aaos_beat.py holds
# the two equal). --async: am does not wait for the receiver, so a hung app cannot hold the shell.
BEAT_ACTION = "sdv.cockpit.action.BRIDGE"
BEAT_PACKAGE = "sdv.cockpit"
BEAT_KEY = "rows"
BEAT_UNTIL = "until"           # the Pi 5's time since its boot, in ms, up to which the named rows are current
UPTIME_COMMAND = "cat /proc/uptime"      # the same clock as Android's elapsedRealtime
BEAT_NONE = "none"
UPTIME_LINE = re.compile(r"([0-9]{1,9})\.([0-9]{2}) [0-9]+\.[0-9]{2}\Z")
BEAT_SENT = "Broadcasting: "       # am's line for a broadcast it handed over

# The guard: a loop on the device that takes the speed and the gear away once their limit is over (vhal_core.py, THE GUARD).
GUARDED = ("R1", "R2", "R4", "R5")       # the speeds first: Android's driving state is then unknown at once
GUARD_UNTIL = "debug.sdv.until"          # the sink's: each guarded row's limit, joined by dots
GUARD_ALIVE = "debug.sdv.guard"          # the guard's: its process id and when it last looked
GUARD_CLEARED = "debug.sdv.cleared"      # the guard's: when it last took a value away
GUARD_DEAD_CS = 300                      # design: a guard that has not looked for so long is replaced
GUARD_GROUP = "/sys/fs/cgroup/cgroup.procs"      # the control group of no service: init ends a service's whole group with it
GUARD_LINE = re.compile(r"[0-9]{1,10}\.([0-9]{1,10})\Z")
# Every time in it is the device's time since its boot in 1/100 s. {v} is the VHAL's service, {ids} the guarded rows' ids.
# `--set ID -a 0` gives the property no value at all: CarService then calls it not available. A limit of 0 is none.
# A shell's arithmetic runs a command that stands in a word, and others than the sink may set these properties: only digits
# get there. A limit that is no number is over; a guard's word of another form, or of a time ahead, is of no living guard.
# `enable-uxr true` makes CarService work its restrictions of use out anew from the driving state it has. One that has just
# started has none, and applies them at a change of that state only: unknown to unknown is no change.
GUARD_SCRIPT = (
    "echo $$ > {group}; while :; do read -r n x < /proc/uptime; n=${{n%.*}}${{n#*.}}; "
    "g=$(getprop " + GUARD_ALIVE + "); case $g in $$.*|*[!0-9.]*|*.*.*|*.) ;; *.*) g=$((n-${{g#*.}})); "
    "[ $g -gt {dead} ] || [ $g -lt -{dead} ] || exit 0;; esac; "
    "setprop " + GUARD_ALIVE + " $$.$n; IFS=.; set -- $(getprop " + GUARD_UNTIL + "); unset IFS; c=; "
    "o=; for p in {ids}; do u=${{1:-0}}; [ $# -eq 0 ] || shift; case $u in *[!0-9]*) u=1;; esac; "
    "[ $u -gt 0 ] && [ $n -gt $u ] || continue; o=1; "
    "case $(dumpsys {v} --get $p) in *[[][0-9-]*) dumpsys {v} --set $p -a 0; c=1;; esac; done; "
    "[ -z $c ] || setprop " + GUARD_CLEARED + " $n; [ -z $o ] || timeout 2 cmd car_service enable-uxr true; sleep 0.5; done")

GEAR_MAX = 9   # Design: a gear magnitude above 9 is out of range
SPEED_MAX_KMH = 300.0   # Design: more is no speed of this car; the Display and the cluster show none above it either

Value = Union[int, float]


@dataclass(frozen=True)
class Row:
    name: str
    source: str
    prop: str
    prop_id: int
    vhal_type: str
    change_mode: str
    access: str
    unit: str
    data_enum: Optional[str]
    conversion: str
    writes: Tuple[str, ...]


ROWS: Tuple[Row, ...] = (
    Row("R1", "Vehicle.DualVm.Motion.LongitudinalVelocity", "PERF_VEHICLE_SPEED", 0x11600207,
        "FLOAT", "CONTINUOUS", "READ", "m/s", None, "speed_ms", ()),
    Row("R2", "Vehicle.Speed", "PERF_VEHICLE_SPEED_DISPLAY", 0x11600208,
        "FLOAT", "CONTINUOUS", "READ", "m/s", None, "kmh_to_ms", ()),
    Row("R3", "Vehicle.Chassis.Axle.Row1.SteeringAngle", "PERF_STEERING_ANGLE", 0x11600209,
        "FLOAT", "CONTINUOUS", "READ", "degrees", None, "negate", ()),
    Row("R4", "Vehicle.Powertrain.Transmission.CurrentGear", "GEAR_SELECTION", 0x11400400,
        "INT32", "ON_CHANGE", "READ", "", "VehicleGear", "gear_selection",
        ("GEAR_NEUTRAL", "GEAR_REVERSE", "GEAR_DRIVE")),
    Row("R5", "Vehicle.Powertrain.Transmission.CurrentGear", "CURRENT_GEAR", 0x11400401,
        "INT32", "ON_CHANGE", "READ", "", "VehicleGear", "current_gear",
        ("GEAR_NEUTRAL", "GEAR_REVERSE", "GEAR_1", "GEAR_2", "GEAR_3", "GEAR_4", "GEAR_5", "GEAR_6", "GEAR_7",
         "GEAR_8", "GEAR_9")),
    Row("R6", "Vehicle.Body.Lights.Hazard.IsSignaling", "HAZARD_LIGHTS_STATE", 0x11400e03,
        "INT32", "ON_CHANGE", "READ", "", "VehicleLightState", "light_state", ("OFF", "ON")),
)
ROW_BY_NAME: Dict[str, Row] = {r.name: r for r in ROWS}
ORDER: Tuple[str, ...] = ("R4", "R5", "R1", "R2", "R3", "R6")      # Design: the gear first
SOURCES: Tuple[str, ...] = tuple(dict.fromkeys(r.source for r in ROWS))

# VHAL properties the bridge does not write.
NOT_WRITTEN: Dict[str, int] = {
    "TURN_SIGNAL_STATE": 0x11400408, "TURN_SIGNAL_LIGHT_STATE": 0x11400410, "TURN_SIGNAL_SWITCH": 0x11400411,
    "PARKING_BRAKE_ON": 0x11200402, "IGNITION_STATE": 0x11400409, "PERF_REAR_STEERING_ANGLE": 0x11600210,
}


class OutOfRange(ValueError):
    """A source value the bridge does not write: counted, never clamped."""


def row(name: str) -> Row:
    return ROW_BY_NAME[name]


# --- the conversions -------------------------------------------------------------------------------------------------

def _bits(x: float) -> int:
    return int(struct.unpack("<I", struct.pack("<f", x))[0])


def f32(x: float) -> float:
    """x rounded once to binary32; OutOfRange for NaN, an infinity or an overflow."""
    if not math.isfinite(x):
        raise OutOfRange("not finite: %r" % x)
    try:
        y = float(struct.unpack("<f", struct.pack("<f", x))[0])
    except OverflowError:
        raise OutOfRange("beyond binary32: %r" % x) from None
    return y


def _float_in(v: object) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise OutOfRange("not a number: %s" % type(v).__name__)
    try:
        x = float(v)
    except OverflowError:
        raise OutOfRange("beyond binary64") from None
    if not math.isfinite(x):
        raise OutOfRange("not finite: %r" % x)
    return x


def _gear_in(v: object) -> int:
    if type(v) is not int:
        raise OutOfRange("not an integer gear: %s" % type(v).__name__)
    if v < -GEAR_MAX or v > GEAR_MAX:
        raise OutOfRange("gear magnitude above %d: %d" % (GEAR_MAX, v))
    return v


def convert(r: Row, value: object) -> Value:
    """The value row r writes for a source value, or OutOfRange."""
    c = r.conversion
    if c in ("speed_ms", "kmh_to_ms"):
        x = _float_in(value)
        if abs(x) > (SPEED_MAX_KMH if c == "kmh_to_ms" else f32(SPEED_MAX_KMH / 3.6)):          # the databroker holds a binary32
            raise OutOfRange("above %g km/h" % SPEED_MAX_KMH)
        return f32(x / 3.6 if c == "kmh_to_ms" else x)
    if c == "negate":
        return f32(-_float_in(value))
    if c == "gear_selection":
        n = _gear_in(value)
        if n == 0:
            return VEHICLE_GEAR["GEAR_NEUTRAL"]
        return VEHICLE_GEAR["GEAR_DRIVE"] if n > 0 else VEHICLE_GEAR["GEAR_REVERSE"]
    if c == "current_gear":
        n = _gear_in(value)
        if n == 0:
            return VEHICLE_GEAR["GEAR_NEUTRAL"]
        if n < 0:
            return VEHICLE_GEAR["GEAR_REVERSE"]
        return VEHICLE_GEAR["GEAR_1"] << (n - 1)
    if c == "light_state":
        if type(value) is not bool:
            raise OutOfRange("not a bool: %s" % type(value).__name__)
        return VEHICLE_LIGHT_STATE["ON"] if value else VEHICLE_LIGHT_STATE["OFF"]
    raise AssertionError("no conversion %r" % c)


def same(a: Value, b: Value) -> bool:
    """Exact equality of two converted values: floats by their binary32 bits (so 0.0 and -0.0 differ)."""
    if isinstance(a, float) or isinstance(b, float):
        return isinstance(a, float) and isinstance(b, float) and _bits(a) == _bits(b)
    return a == b


# --- the command text ------------------------------------------------------------------------------------------------

def format_float(x: float) -> str:
    """The fewest significant digits that read back as the same binary32, in positional notation."""
    y = f32(x)
    want = _bits(y)
    text = "%.8e" % y
    for digits in range(1, 10):
        t = "%.*e" % (digits - 1, y)
        try:
            back = _bits(f32(float(t)))
        except OutOfRange:   # rounded up past binary32's largest finite value
            continue
        if back == want:
            text = t
            break
    return format(decimal.Decimal(text), "f")


def format_id(prop_id: int) -> str:
    return "0x%08x" % prop_id


def format_value(r: Row, value: Value, float_flag: str = FLOAT_FLAG, int_flag: str = INT_FLAG) -> str:
    if r.vhal_type == "FLOAT":
        return "%s %s" % (float_flag, format_float(float(value)))
    if type(value) is not int:
        raise ValueError("%s takes an int" % r.name)
    return "%s %d" % (int_flag, value)


def set_command(r: Row, value: Value, service: str = SERVICE, verb: str = SET_VERB, float_flag: str = FLOAT_FLAG,
                int_flag: str = INT_FLAG) -> str:
    """The --set of row r's value; the keywords are a form's own syntax (vhal_form.py), the reference VHAL's by default."""
    return "%s %s %s %s %s" % (DUMPSYS, service, verb, format_id(r.prop_id), format_value(r, value, float_flag, int_flag))


def get_command(prop_id: int, service: str = SERVICE, verb: str = GET_VERB) -> str:
    return "%s %s %s %s" % (DUMPSYS, service, verb, format_id(prop_id))


def beat_command(rows: Sequence[str], until_ms: int = 0) -> str:
    """The broadcast that names the current rows, in the map's order, and until when they are; `cmd activity` is what `am`
    itself runs. With no row to name it names no time."""
    named = ".".join(r.name for r in ROWS if r.name in rows) or BEAT_NONE
    line = "cmd activity broadcast --async -a %s -p %s --es %s %s" % (BEAT_ACTION, BEAT_PACKAGE, BEAT_KEY, named)
    return line if named == BEAT_NONE else line + " --el %s %d" % (BEAT_UNTIL, until_ms)


def uptime_ms(lines: Sequence[str]) -> Optional[int]:
    """The device's time since its boot out of UPTIME_COMMAND's reply, None when it is of another form."""
    got = [m for m in (UPTIME_LINE.match(s.strip()) for s in lines) if m]
    return int(got[0].group(1)) * 1000 + int(got[0].group(2)) * 10 if len(got) == 1 else None


def limits_command(limits: Mapping[str, int]) -> str:
    """The limit of each guarded row for the guard, in 1/100 s; 0 for a row that has none."""
    return "setprop %s %s" % (GUARD_UNTIL, ".".join("%d" % limits.get(n, 0) for n in GUARDED))


def guard_alive(lines: Sequence[str], there_ms: int) -> bool:
    """Whether the reply of `getprop GUARD_ALIVE` is of a guard that has looked within GUARD_DEAD_CS of there_ms."""
    got = [m for m in (GUARD_LINE.match(s.strip()) for s in lines) if m]
    return len(got) == 1 and abs(there_ms // 10 - int(got[0].group(1))) <= GUARD_DEAD_CS


def guard_line(seq: int, marker: int, service: str = SERVICE, ids: Optional[Sequence[int]] = None) -> str:
    """The line that starts the guard apart from the shell, so that it outlives the shell and the link; one that finds a living
    guard ends at once. Its text is fixed but for the form's service and ids, which are held to the shell's set."""
    props = ids if ids is not None else [ROW_BY_NAME[n].prop_id for n in GUARDED]
    script = GUARD_SCRIPT.format(v=check_shell_text(service), ids=" ".join(format_id(p) for p in props), dead=GUARD_DEAD_CS,
                                 group=check_shell_text(GUARD_GROUP))
    return "%s; setsid sh -c '%s' > /dev/null 2>&1 < /dev/null & %s\n" % (prop_marker(marker), script, tick_marker(seq))


def prop_mark_line(prop_id: int) -> str:
    return "%s %s" % (PROP_MARK, format_id(prop_id))


def tick_mark_line(seq: int) -> str:
    return "%s %d" % (TICK_MARK, seq)


def prop_marker(prop_id: int) -> str:
    """The shell text that prints prop_id's marker on a line of its own, whatever the command before it printed."""
    return "echo; echo " + prop_mark_line(prop_id)


def tick_marker(seq: int) -> str:
    """The shell text that prints tick seq's marker on a line of its own."""
    return "echo; echo " + tick_mark_line(seq)


def check_shell_text(text: str) -> str:
    """text, or ValueError when it holds a character outside the design's set."""
    if not SHELL_ALLOWED.match(text):
        bad = sorted({ch for ch in text if not SHELL_ALLOWED.match(ch)})
        raise ValueError("characters outside the shell's set: %r" % "".join(bad))
    return text


def shell_line(seq: int, commands: Sequence[Tuple[int, str]]) -> str:
    """One tick's line: each command preceded by its id's marker, then the tick's marker, then one LF."""
    parts: List[str] = []
    for prop_id, cmd in commands:
        parts.append(prop_marker(prop_id))
        parts.append(cmd)
    parts.append(tick_marker(seq))
    return check_shell_text("; ".join(parts)) + "\n"


# --- the replies -----------------------------------------------------------------------------------------------------

def _clean(lines: Sequence[str]) -> List[str]:
    out = []
    for line in lines:
        s = line.rstrip("\r")
        if s:
            out.append(s)
    return out


def set_outcome(lines: Sequence[str], success: str = SUCCESS_PREFIX,
                failures: Sequence[str] = FAILURE_STRINGS) -> Tuple[str, List[str]]:
    """('ok' | 'failed' | 'none', the unexpected lines) for one --set's output; a form's own strings, else these."""
    ok = False
    failed = False
    other = []
    for s in _clean(lines):
        if any(f in s for f in failures):
            failed = True
        elif s.startswith(success):
            ok = True
        else:
            other.append(s)
    if failed:
        return "failed", other
    return ("ok" if ok else "none"), other


def get_outcome(lines: Sequence[str], no_property: str = NO_PROPERTY,
                value_mark: str = GET_VALUE_MARK) -> Tuple[bool, List[str]]:
    """(the property is known to the image, the unexpected lines) for one --get's output."""
    known = True
    other = []
    for s in _clean(lines):
        if no_property in s:
            known = False
        elif value_mark not in s:
            other.append(s)
    return known, other


def _line_kind(line: str) -> Optional[str]:
    """The kind of the one value on one line, or None (a field missing or named twice, both or neither filled, more
    than one value, a value not a number of the field's kind, or a field no row fills holding a value)."""
    if any(x.strip() for other in OTHER_VALUE_FIELDS for x in re.findall(r"\b%s: \[([^\]]*)\]" % other, line)):
        return None
    kind = None
    for k, field in VALUE_FIELDS.items():
        found = re.findall(r"\b%s: \[([^\]]*)\]" % field, line)
        if len(found) != 1:
            return None
        items = found[0].strip()
        if not items:
            continue
        if kind is not None or not VALUE_TEXT[k].match(items):
            return None
        kind = k
    return kind


def get_value_kind(lines: Sequence[str], value_mark: str = GET_VALUE_MARK) -> Optional[str]:
    """'INT32' or 'FLOAT', the kind of the one value a --get printed on its value-mark lines; None else."""
    kinds = {_line_kind(s) for s in _clean(lines) if value_mark in s}
    if len(kinds) != 1:
        return None
    return kinds.pop()


# --- the meta check --------------------------------------------------------------------------------------------------

def _int(v: object) -> bool:
    return type(v) is int


def meta_problems(doc: object, rows: Sequence[Row] = ROWS) -> List[str]:
    """Every way the parsed types-meta JSON disagrees with the table; [] when it agrees."""
    if not isinstance(doc, list):
        return ["the metadata is not a list of enums"]
    lists: Dict[str, List[list]] = {}
    for e in doc:
        if isinstance(e, dict) and isinstance(e.get("name"), str) and isinstance(e.get("values"), list):
            lists.setdefault(e["name"], []).append(e["values"])
    props = lists.get("VehicleProperty", [])
    if len(props) != 1:
        return ["the metadata has %d VehicleProperty lists, not one" % len(props)]
    by_id: Dict[int, List[dict]] = {}
    for v in props[0]:
        if isinstance(v, dict) and _int(v.get("value")):
            by_id.setdefault(v["value"], []).append(v)
    problems = []
    for r in rows:
        head = "%s %s %s" % (r.name, r.prop, format_id(r.prop_id))
        hits = by_id.get(r.prop_id, [])
        if len(hits) != 1:
            problems.append("%s: listed %d times, not once" % (head, len(hits)))
            continue
        got = hits[0].get("data_enum")
        if got != r.data_enum:
            problems.append("%s: data_enum %r, the row assumes %r" % (head, got, r.data_enum))
            continue
        if r.data_enum is None:
            continue
        enum_lists = lists.get(r.data_enum, [])
        if len(enum_lists) != 1:
            problems.append("%s: %d %s lists, not one" % (head, len(enum_lists), r.data_enum))
            continue
        named: Dict[str, List[object]] = {}
        for v in enum_lists[0]:
            if isinstance(v, dict) and isinstance(v.get("name"), str):
                named.setdefault(v["name"], []).append(v.get("value"))
        table = ENUMS[r.data_enum]
        for w in r.writes:
            vals = named.get(w, [])
            if len(vals) != 1 or not _int(vals[0]) or vals[0] != table[w]:
                problems.append("%s: %s.%s is %r, the row writes %#x" % (head, r.data_enum, w, vals, table[w]))
    return problems


def meta_check(path: Union[str, Path], rows: Sequence[Row] = ROWS) -> List[str]:
    """meta_problems of the file at path for rows (a form's; the map's by default), read as UTF-8 bytes whatever the
    locale, or why it cannot be read."""
    try:
        doc = json.loads(Path(path).read_bytes())
    except (OSError, ValueError) as exc:
        return ["the metadata %s cannot be read: %s" % (path, exc.__class__.__name__)]
    return meta_problems(doc, rows)
