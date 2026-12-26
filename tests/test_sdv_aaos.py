"""AAOS emulator bridge library: the map, the conversions, the meta check, the command text and the sink's tick and failure
logic (sdv/aaos; the bridge specification is in the project's design notes).

What is tested, and how:

- The map: every row's VSS source, VHAL property, id, type, change mode, access, unit and data_enum against
  a table written out here from its sources, each line naming them; each id's group, area and type bits; the enum
  values each row writes; that a row's conversion yields only the values it declares; the fixed order R4, R5, R1, R2,
  R3, R6; that no row writes an excluded property (PARKING_BRAKE_ON among them).
- The conversions: R1 as it is with -3.2, 0.0 and 12.5; R2 km/h / 3.6; R3 the sign flip with +10 and -7.5;
  R4 and R5 for 0, +1, +3, +9, +10 (no write), -1, -2, -10 (no write) and a float gear (no write); R6 for false and
  true; NaN, the infinities, a float32 overflow, a bool and a string refused. Gear 0 is GEAR_NEUTRAL on both rows,
  and no gear ever becomes GEAR_PARK.
- The command text: the design's two example commands to the byte, `-f` and `-i`, the `0x` id form, the
  marker lines and the line a tick sends; a float written with the fewest digits that read back as the same binary32,
  in positional form; no character outside the design's set (with the line's one LF) in any line, over the edge values
  and a seeded corpus, and the check that refuses one.
- The meta check: the stand-in tests/fixtures/aaos/types-meta-standin.json (written for this test) passes; each
  tampered copy (an id changed or gone, a wrong enum value, a name gone, a data_enum changed or added, no enum list, a
  file that is not the metadata) is refused; the sink refuses its start on one before any adb call. The image's own
  metadata is checked only when AAOS_META names it, and skips cleanly otherwise.
- The sink on a fake adb: FakeDevice answers the start and reconnect checks, and FakeShell, one persistent
  shell, makes each reply from the line the sink sent, per property: the markers, a synthetic success line after the
  protocol prefix (with an empty line after it), the same with a trailing CR, `failed to set property`, `No
  property`, either failure string with no LF at its end, silence, other text, an EOF and a silent hang, all on a fake
  clock; its output is one stream cut at each LF. Every line it is sent must pass the character set. Each row of
  the failure table has a test: the refusals at start in their order, each before the next effect, and an adb call that raises
  there refusing it by name; an unsupported row named once and never written; a failure counted, logged at most once
  per row per FAIL_LOG_S (saying how many it held back) and set again every SET_RETRY_S; the ack timeout
  killing the shell; the EOF and a broken pipe; the reconnect path every RECONNECT_S, in its order, an adb call that
  raises on it logged and tried again, and the full resend after it; an out-of-range value never written and never
  clamped; the source lost: the last values held, and the report with the time since the last value; close,
  and a close that fails. Also: start once and never after close; a refused start tried again; a start reply missing a
  row's marker; the idle drain's bound and its log; device and file text logged in printable ASCII, cut.
- The tick: coalescing on the fake clock and its count, change detection on the converted value (floats exactly,
  by their bits), the fixed order, one line per tick.
- The package's own rules: sdv/aaos holds the library files and no __init__.py; its modules import the standard library and
  each other only; CI's mypy command checks sdv/aaos and no other module there shares their names; every library file is LF
  only; the README states the rule of where the bridge runs and that no AAOS image material is included.

Nothing here is a result: every value is the specification's, a design value of sdv/aaos or a hand case. Nothing here
runs adb, starts the Android emulator, opens a socket or reads the image, unless AAOS_META names its metadata file.

What this does NOT show: the tap and the file mode, the launcher, the CLI and the real adb shell; anything on the
emulator (the numeric `--set`, a negative value after `-f`, the shell through WSL interop, its line ends,
the image's own support for each row); the driving state the writes produce; any timing.
"""
import ast
import json
import math
import os
import random
import re
import struct
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
AAOS = REPO / "sdv" / "aaos"
STANDIN = HERE / "fixtures" / "aaos" / "types-meta-standin.json"
TOOLING = REPO / ".github" / "workflows" / "tooling.yml"
LIBRARY_FILES = ("README.md", "vhal_map.py", "vhal_core.py")

_saved = sys.dont_write_bytecode
sys.dont_write_bytecode = True
if str(AAOS) not in sys.path:
    sys.path.insert(0, str(AAOS))
import vhal_map as vm  # noqa: E402
import vhal_core as vc  # noqa: E402

sys.dont_write_bytecode = _saved

# --- the map, written out here from its sources -----------------------------------------------------------

SPEED = "Vehicle.DualVm.Motion.LongitudinalVelocity"
SPEED_KMH = "Vehicle.Speed"
STEER = "Vehicle.Chassis.Axle.Row1.SteeringAngle"
GEARP = "Vehicle.Powertrain.Transmission.CurrentGear"
HAZARD = "Vehicle.Body.Lights.Hazard.IsSignaling"

# row, VSS source, VHAL property, id, VHAL type, change mode, access, unit, data_enum
MAP = [
    # Map row R1; the source overlay.vspec:162-172
    ("R1", SPEED, "PERF_VEHICLE_SPEED", 0x11600207, "FLOAT", "CONTINUOUS", "READ", "m/s", None),
    # Map row R2; the source overlay.vspec:514-526
    ("R2", SPEED_KMH, "PERF_VEHICLE_SPEED_DISPLAY", 0x11600208, "FLOAT", "CONTINUOUS", "READ", "m/s", None),
    # Map row R3; the source overlay.vspec:474-482
    ("R3", STEER, "PERF_STEERING_ANGLE", 0x11600209, "FLOAT", "CONTINUOUS", "READ", "degrees", None),
    # Map row R4; the source overlay.vspec:496-510
    ("R4", GEARP, "GEAR_SELECTION", 0x11400400, "INT32", "ON_CHANGE", "READ", "", "VehicleGear"),
    # Map row R5
    ("R5", GEARP, "CURRENT_GEAR", 0x11400401, "INT32", "ON_CHANGE", "READ", "", "VehicleGear"),
    # Map row R6; VehicleLightState metadata; the source overlay.vspec:528-530
    ("R6", HAZARD, "HAZARD_LIGHTS_STATE", 0x11400e03, "INT32", "ON_CHANGE", "READ", "", "VehicleLightState"),
]
ROW_ID = {m[0]: m[3] for m in MAP}
# VehicleGear interface enum
GEAR = {"GEAR_UNKNOWN": 0x0, "GEAR_NEUTRAL": 0x1, "GEAR_REVERSE": 0x2, "GEAR_PARK": 0x4, "GEAR_DRIVE": 0x8,
        "GEAR_1": 0x10, "GEAR_2": 0x20, "GEAR_3": 0x40, "GEAR_4": 0x80, "GEAR_5": 0x100, "GEAR_6": 0x200,
        "GEAR_7": 0x400, "GEAR_8": 0x800, "GEAR_9": 0x1000}
# VehicleLightState interface enum
LIGHT = {"OFF": 0, "ON": 1}
# what each row writes (the design: R4 never a numbered gear, R5 never GEAR_DRIVE, neither GEAR_PARK)
WRITES = {"R1": (), "R2": (), "R3": (),
          "R4": ("GEAR_NEUTRAL", "GEAR_REVERSE", "GEAR_DRIVE"),
          "R5": ("GEAR_NEUTRAL", "GEAR_REVERSE") + tuple("GEAR_%d" % n for n in range(1, 10)),
          "R6": ("OFF", "ON")}
# the design: the properties the bridge does not write
NOT_WRITTEN = {"TURN_SIGNAL_STATE": 0x11400408, "TURN_SIGNAL_LIGHT_STATE": 0x11400410, "TURN_SIGNAL_SWITCH": 0x11400411,
               "PARKING_BRAKE_ON": 0x11200402, "IGNITION_STATE": 0x11400409, "PERF_REAR_STEERING_ANGLE": 0x11600210}
ORDER = ("R4", "R5", "R1", "R2", "R3", "R6")                      # the design
SERVICE = "android.hardware.automotive.vehicle.IVehicle/default"  # reference VHAL service
ALLOWED = re.compile(r"[0-9a-zA-Z._ /;$-]*\n\Z")                   # the design, and the line's one LF
# the VHAL id's fields: group SYSTEM, area GLOBAL, and the value type
GROUP_SYSTEM, AREA_GLOBAL = 0x10000000, 0x01000000
TYPE_BITS = {"FLOAT": 0x00600000, "INT32": 0x00400000, "BOOLEAN": 0x00200000}

FLT_MAX = struct.unpack("<f", struct.pack("<I", 0x7F7FFFFF))[0]
TINY = struct.unpack("<f", struct.pack("<I", 0x00000001))[0]


def f32(x):
    return struct.unpack("<f", struct.pack("<f", x))[0]


def bits(x):
    return struct.unpack("<I", struct.pack("<f", x))[0]


# --- the fakes -------------------------------------------------------------------------------------------------------

class FakeClock:
    def __init__(self, t=1000.0):
        self.t = t
        self.slept = []

    def monotonic(self):
        return self.t

    def sleep(self, s):
        self.slept.append(s)
        self.t += s

    def advance(self, s):
        self.t += s


BEAT = "cmd activity broadcast --async -a sdv.cockpit.action.BRIDGE -p sdv.cockpit --es rows "
PID_ASK = "dumpsys --pid %s" % SERVICE      # asked through the shell every VHAL_CHECK_S; no part of dev.lines
CMD = re.compile(r"dumpsys (\S+) --(set|get) 0x([0-9a-f]{8})(?: (-[if]) (\S+))?\Z")


def success_line(pid, flag, text):
    """A synthetic reply retaining only the protocol success prefix; no captured image text."""
    vals = ("synthetic-int=%s" % text) if flag == "-i" else ("synthetic-float=%f" % float(text))
    return "Set property: synthetic reply prop=%d %s" % (pid, vals)


def reply(verb, pid, flag, text, how):
    """One command's output as text, with its line ends; the `_nolf` kinds leave the last line without its LF."""
    if how == "fail_nolf":
        return "failed to set property: synthetic refusal prop=%d" % pid
    if how == "noprop_nolf":
        return "No property %d" % pid
    if how in ("ok", "ok_cr"):
        if verb == "set":
            out = [success_line(pid, flag, text), ""]
        else:
            out = ["VehiclePropValue{synthetic-get prop=%d}" % pid, ""]
        if how == "ok_cr":
            out = [x + "\r" for x in out]
    elif how == "fail":
        out = ["failed to set property: synthetic refusal prop=%d" % pid, ""]
    elif how == "noprop":
        out = ["No property %d" % pid]
    elif how == "garbage":
        out = ["something this sink never asked for"]
    else:
        assert how in ("silent", "hang", "eof"), how
        out = []
    return "".join(x + "\n" for x in out)


def raising(exc, calls=None, name=None):
    """A stand-in for a method that raises exc (and notes its call in calls, as FakeDevice's methods do)."""
    def method(*_args):
        if calls is not None:
            calls.append(name)
        raise exc
    return method


class FakeShell:
    """One persistent shell. Each reply is made from the line the sink sent: an echo prints its words and
    an LF (a bare echo an empty line), and a dumpsys command answers as the device's script says for its verb and id (a
    list is used up one call at a time, its last entry then standing). The output is one stream cut into lines at each
    LF, so a reply with no LF at its end runs into the next line. A hang stops all output; an EOF ends the shell once
    its output is read."""

    def __init__(self, dev):
        self.dev = dev
        self.sent = []
        self.out = []
        self.hung = False
        self.ended = False
        self.closed = False

    def send(self, line):
        if self.closed or self.ended:
            raise vc.ShellEnded("the fake shell has ended")
        if "; setsid sh -c '" in line:         # the guard's start, the one line with a script in it; no part of dev.lines
            self.dev.guards.append(line)
            self.out += ["", line.split("; ")[1][5:], "", line[:-1].rsplit("; echo ", 1)[1]]
            return
        assert ALLOWED.match(line), repr(line)
        if PID_ASK in line:
            self.dev.pid_asks += 1
            mark, end = [p[5:] for p in line[:-1].split("; ") if p.startswith("echo ")]
            how = self.dev.vhal_pid
            self.out += ["", mark, "Can't find service: x" if how is None else str(how), "", end]
            return
        if "; cat /proc/uptime; " in line or BEAT in line or "; setprop " in line:   # kept apart, as the pid's question is
            for part in line[:-1].split("; "):
                self.out += self.aside(part)
            return
        self.sent.append(line)
        self.dev.lines.append(line)
        text = "".join(x + "\n" for x in self.dev.prefix)
        for part in line[:-1].split("; "):
            if self.hung or self.ended:
                break
            if part == "echo" or part.startswith("echo "):
                text += part[5:] + "\n"
                continue
            m = CMD.match(part)
            assert m and m.group(1) == SERVICE, part
            verb, pid = m.group(2), int(m.group(3), 16)
            how = self.dev.how(verb, pid)
            text += reply(verb, pid, m.group(4), m.group(5), how)
            self.hung = how == "hang"
            self.ended = how == "eof"
        if self.dev.crlf:
            text = text.replace("\n", "\r\n")
        *lines, rest = text.split("\n")
        if rest and self.ended:
            lines.append(rest)   # at an EOF a last line with no LF is still read; after a hang it never comes
        self.out.extend(lines)

    def aside(self, part):
        """One command of the time's question, the limits or the beat; no part of dev.lines."""
        dev = self.dev
        if part == "echo" or part.startswith("echo "):
            return [part[5:]]
        if part == "cat /proc/uptime":         # the device's own clock, read between the question's way and the answer's
            dev.clock.t += dev.uptime_way[0]
            up = "%.3f" % (dev.clock.t + dev.booted)
            dev.clock.t += dev.uptime_way[1]
            return [up[:-1] + " 1.00" if dev.uptime_reply is None else dev.uptime_reply]
        if part == "getprop debug.sdv.guard":
            return ["77.%d" % (100 * (dev.clock.t + dev.booted - 0.2)) if dev.guard_looks else ""]
        if part == "getprop debug.sdv.cleared":
            return [dev.cleared]
        if part.startswith("setprop debug.sdv.until "):
            dev.limits.append((len(dev.lines), [int(x) for x in part.split(" ")[2].split(".")]))
            return []
        assert part.startswith(BEAT), part
        rows, _, until = part.split(BEAT)[1].partition(" --el until ")
        dev.beats.append((dev.clock.t, rows))
        dev.untils.append(int(until) if until else None)
        return [dev.beat_reply]

    def readline(self, timeout):
        assert timeout >= 0
        if self.out:
            return self.out.pop(0)
        if self.ended:
            raise vc.ShellEnded("EOF")
        self.dev.clock.t += timeout
        return None

    def close(self):
        self.closed = True


class FakeDevice:
    def __init__(self, clock):
        self.clock = clock
        self.serial = "emulator-5554"
        self.adb_path = "C:/fake-sdk/platform-tools/adb.exe"
        self.tool = True
        self.state = "device"
        self.root_ok = True
        self.boot_after = 0
        self.services_list = ["  SurfaceFlinger", "  " + SERVICE, "  activity"]
        self.script = {}
        self.vhal_pid = 409
        self.pid_asks = 0
        self.beats = []
        self.untils = []                       # each beat's end, on the device's clock in ms; None: it names no row
        self.booted = 5000.0                   # the device's clock less the sink's
        self.uptime_way = (0.0, 0.0)
        self.uptime_reply = None
        self.guards = []                       # the lines that started the guard
        self.guard_looks = True
        self.cleared = ""
        self.limits = []                       # (how many lines were written before it, the limits)
        self.beat_reply = "Broadcasting: Intent { act=x }"
        self.prefix = []
        self.crlf = False
        self.calls = []
        self.shells = []
        self.lines = []

    def how(self, verb, pid):
        h = self.script.get((verb, pid), "ok")
        if isinstance(h, list):
            return h.pop(0) if len(h) > 1 else h[0]
        return h

    def tool_present(self):
        self.calls.append("tool_present")
        return self.tool

    def get_state(self):
        self.calls.append("get_state")
        return self.state

    def root(self):
        self.calls.append("root")
        return self.root_ok

    def boot_completed(self):
        self.calls.append("boot_completed")
        if self.boot_after > 0:
            self.boot_after -= 1
            return False
        return True

    def services(self):
        self.calls.append("services")
        return list(self.services_list)

    def connect(self):
        self.calls.append("connect")
        return True

    def open_shell(self):
        self.calls.append("open_shell")
        sh = FakeShell(self)
        self.shells.append(sh)
        return sh


DRIVE = {SPEED: 12.5, SPEED_KMH: 45.0, STEER: 10.0, GEARP: 1, HAZARD: False}


def make(meta=None, **kw):
    clock = FakeClock()
    dev = FakeDevice(clock)
    for k, v in kw.items():
        setattr(dev, k, v)
    logs = []
    sink = vc.Sink(dev, clock, logs.append, meta=meta)
    return sink, dev, clock, logs


def started(**kw):
    sink, dev, clock, logs = make(**kw)
    sink.start()
    return sink, dev, clock, logs


def offer(sink, values=None, **more):
    vals = dict(DRIVE if values is None else values)
    for p, v in vals.items():
        sink.offer(p, v)


SET = re.compile(r"--set 0x([0-9a-f]{8}) (-[if]) ([^;\n]+)")


def sets(line):
    """(id, flag, value text) of each --set in one sent line, in order."""
    return [(int(m.group(1), 16), m.group(2), m.group(3)) for m in SET.finditer(line)]


def last_sets(dev):
    return sets(dev.lines[-1])


def lost_shell(dev):
    """End the current shell, as a closed emulator or `adb kill-server` would."""
    dev.shells[-1].ended = True


# --- the map ---------------------------------------------------------------------------------------------------------

def test_the_map_has_the_six_rows_of_the_table_written_here():
    assert [r.name for r in vm.ROWS] == [m[0] for m in MAP]
    for name, source, prop, pid, typ, mode, access, unit, enum in MAP:
        r = vm.row(name)
        assert (r.source, r.prop, r.prop_id, r.vhal_type, r.change_mode, r.access, r.unit, r.data_enum) == \
            (source, prop, pid, typ, mode, access, unit, enum), name
        assert r.writes == WRITES[name], name


def test_each_id_is_a_global_system_property_of_its_rows_type():
    for name, _s, _p, pid, typ, *_rest in MAP:
        assert pid & 0xF0000000 == GROUP_SYSTEM, name
        assert pid & 0x0F000000 == AREA_GLOBAL, name
        assert pid & 0x00FF0000 == TYPE_BITS[typ], name
    assert NOT_WRITTEN["PARKING_BRAKE_ON"] & 0x00FF0000 == TYPE_BITS["BOOLEAN"]


def test_the_enum_values_each_row_writes():
    for name, writes in WRITES.items():
        table = vm.ENUMS.get(vm.row(name).data_enum or "", {})
        for w in writes:
            assert table[w] == (GEAR[w] if w.startswith("GEAR_") else LIGHT[w]), (name, w)


def test_the_sources_and_the_fixed_order():
    assert vm.ORDER == ORDER
    assert vm.SOURCES == (SPEED, SPEED_KMH, STEER, GEARP, HAZARD)
    assert vm.SERVICE == SERVICE


def test_no_row_writes_an_excluded_property():
    ids = {r.prop_id for r in vm.ROWS}
    assert not ids & set(NOT_WRITTEN.values())
    assert set(vm.NOT_WRITTEN.values()) == set(NOT_WRITTEN.values())
    assert vm.NOT_WRITTEN == NOT_WRITTEN


# --- the conversions -------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("x", [-3.2, 0.0, 12.5])
def test_r1_is_the_value_itself(x):
    assert bits(vm.convert(vm.row("R1"), x)) == bits(f32(x))


@pytest.mark.parametrize("kmh, ms", [(0.0, 0.0), (36.0, 10.0), (72.0, 20.0), (12.5, f32(12.5 / 3.6)), (100.0, f32(100.0 / 3.6))])
def test_r2_is_kmh_over_3_6(kmh, ms):
    assert bits(vm.convert(vm.row("R2"), kmh)) == bits(ms)


@pytest.mark.parametrize("deg, out", [(10.0, -10.0), (-7.5, 7.5)])
def test_r3_flips_the_sign(deg, out):
    assert vm.convert(vm.row("R3"), deg) == out


@pytest.mark.parametrize("gear, r4, r5", [
    (0, 0x1, 0x1), (1, 0x8, 0x10), (3, 0x8, 0x40), (9, 0x8, 0x1000), (-1, 0x2, 0x2), (-2, 0x2, 0x2)])
def test_r4_and_r5_map_the_gear(gear, r4, r5):
    assert vm.convert(vm.row("R4"), gear) == r4
    assert vm.convert(vm.row("R5"), gear) == r5


@pytest.mark.parametrize("n", list(range(-9, 10)))
def test_r4_and_r5_over_every_gear_from_minus_9_to_9(n):
    r4, r5 = vm.convert(vm.row("R4"), n), vm.convert(vm.row("R5"), n)
    if n == 0:
        assert (r4, r5) == (GEAR["GEAR_NEUTRAL"], GEAR["GEAR_NEUTRAL"])
    elif n > 0:
        assert (r4, r5) == (GEAR["GEAR_DRIVE"], GEAR["GEAR_%d" % n])
    else:
        assert (r4, r5) == (GEAR["GEAR_REVERSE"], GEAR["GEAR_REVERSE"])


@pytest.mark.parametrize("gear", [10, -10, 127, -128, 2.0, 2.5, True, "1", None])
def test_a_gear_out_of_range_or_not_an_integer_is_refused_not_clamped(gear):
    for name in ("R4", "R5"):
        with pytest.raises(vm.OutOfRange):
            vm.convert(vm.row(name), gear)


@pytest.mark.parametrize("light, out", [(False, 0), (True, 1)])
def test_r6_maps_the_light(light, out):
    assert vm.convert(vm.row("R6"), light) == out


@pytest.mark.parametrize("light", [0, 1, "true", None, 1.0])
def test_r6_refuses_what_is_not_a_bool(light):
    with pytest.raises(vm.OutOfRange):
        vm.convert(vm.row("R6"), light)


@pytest.mark.parametrize("x", [math.nan, math.inf, -math.inf, 1e40, -1e40, True, "12.5", None, 10 ** 400])
def test_a_float_row_refuses_nan_infinity_overflow_and_non_numbers(x):
    for name in ("R1", "R2", "R3"):
        with pytest.raises(vm.OutOfRange):
            vm.convert(vm.row(name), x)


def test_a_speed_that_no_car_has_is_not_written():
    """The lowest raw value of the DBC's signal comes out of the databroker as 1179.6 km/h."""
    for x in (300.1, 1179.6, -300.1):
        with pytest.raises(vm.OutOfRange):
            vm.convert(vm.row("R2"), x)
    assert vm.convert(vm.row("R2"), 300) == vm.f32(300 / 3.6)
    for x in (83.4, 300.0001, 327.67, -327.68, -83.4):          # the same car's speed in m/s
        with pytest.raises(vm.OutOfRange):
            vm.convert(vm.row("R1"), x)
    assert [vm.convert(vm.row("R1"), s * vm.f32(300 / 3.6)) for s in (1, -1)] == [vm.f32(300 / 3.6), -vm.f32(300 / 3.6)]


def test_an_integer_value_on_a_float_row_is_taken_as_a_float():
    assert vm.convert(vm.row("R1"), 20) == 20.0
    assert isinstance(vm.convert(vm.row("R1"), 20), float)


def test_gear_0_is_neutral_on_both_rows_and_no_gear_becomes_park():
    """GEAR_NEUTRAL for gear 0, at a standstill too; the bridge never invents a park state."""
    for name in ("R4", "R5"):
        assert vm.convert(vm.row(name), 0) == GEAR["GEAR_NEUTRAL"]
        seen = set()
        for n in range(-128, 128):
            try:
                seen.add(vm.convert(vm.row(name), n))
            except vm.OutOfRange:
                pass
        assert GEAR["GEAR_PARK"] not in seen
        assert seen == {GEAR[w] for w in WRITES[name]}, name


def test_r6_writes_only_its_two_values():
    assert {vm.convert(vm.row("R6"), b) for b in (False, True)} == {LIGHT[w] for w in WRITES["R6"]}


def test_same_compares_floats_by_their_bits():
    assert vm.same(12.5, 12.5)
    assert not vm.same(0.0, -0.0)
    assert not vm.same(f32(12.5), struct.unpack("<f", struct.pack("<I", bits(12.5) + 1))[0])
    assert vm.same(8, 8) and not vm.same(8, 16)


# --- the command text ------------------------------------------------------------------------------------------------

def test_the_spec_example_commands_to_the_byte():
    assert vm.set_command(vm.row("R1"), 12.5) == \
        "dumpsys android.hardware.automotive.vehicle.IVehicle/default --set 0x11600207 -f 12.5"
    assert vm.set_command(vm.row("R4"), 8) == \
        "dumpsys android.hardware.automotive.vehicle.IVehicle/default --set 0x11400400 -i 8"
    assert vm.get_command(0x11400e03) == \
        "dumpsys android.hardware.automotive.vehicle.IVehicle/default --get 0x11400e03"


def test_the_marker_lines_and_the_line_of_a_tick():
    """Each marker after a bare `echo`, which ends a command's output that lacks its last LF; the tick's marker
    carries no `$?`, since `?` is outside the shell character set."""
    assert vm.prop_marker(0x11400400) == "echo; echo __vhb_p 0x11400400"
    assert vm.tick_marker(17) == "echo; echo __vhb_t 17"
    assert vm.prop_mark_line(0x11400400) == "__vhb_p 0x11400400"
    assert vm.tick_mark_line(17) == "__vhb_t 17"
    a = vm.set_command(vm.row("R4"), 8)
    b = vm.set_command(vm.row("R1"), -3.2)
    assert vm.shell_line(17, [(0x11400400, a), (0x11600207, b)]) == \
        "echo; echo __vhb_p 0x11400400; " + a + "; echo; echo __vhb_p 0x11600207; " + b + "; echo; echo __vhb_t 17\n"


@pytest.mark.parametrize("x, text", [
    (12.5, "12.5"), (-3.2, "-3.2"), (0.0, "0"), (-0.0, "-0"), (20.0, "20"), (1e-5, "0.00001"), (1e20, "100000000000000000000"),
    (0.1, "0.1")])
def test_a_float_is_written_with_the_fewest_digits_that_read_back_in_positional_form(x, text):
    assert vm.format_float(f32(x)) == text


def float_corpus():
    rng = random.Random(20261119)
    xs = [FLT_MAX, -FLT_MAX, TINY, -TINY, 0.0, -0.0, 1.0, -1.0, 0.1, 1e-5, 3.4e38, 1.17549435e-38, 33.333333]
    while len(xs) < 3000:
        b = rng.getrandbits(32)
        if (b >> 23) & 0xFF != 0xFF:
            xs.append(struct.unpack("<f", struct.pack("<I", b))[0])
    return xs


def test_every_float_text_reads_back_as_the_same_binary32():
    for x in float_corpus():
        s = vm.format_float(x)
        assert re.fullmatch(r"-?[0-9]+(\.[0-9]+)?", s), s
        assert bits(f32(float(s))) == bits(x), (x, s)


def test_no_character_outside_the_set_reaches_the_shell():
    rng = random.Random(7)
    floats = float_corpus()
    for seq in (1, 9, 10 ** 12 + 7, 2 ** 63):
        cmds = []
        for r in vm.ROWS:
            if r.vhal_type == "FLOAT":
                bound = {"R1": vm.SPEED_MAX_KMH / 3.6, "R2": vm.SPEED_MAX_KMH}.get(r.name, math.inf)
                v = vm.convert(r, rng.choice([x for x in floats if abs(x) <= bound]))
            else:
                v = vm.convert(r, rng.choice([0, 1, 5, 9, -1, -9]) if r.name != "R6" else rng.choice([False, True]))
            cmds.append((r.prop_id, vm.set_command(r, v)))
            cmds.append((r.prop_id, vm.get_command(r.prop_id)))
        assert ALLOWED.match(vm.shell_line(seq, cmds))


@pytest.mark.parametrize("bad", ["a&b", "a|b", "a>b", "a<b", "a`b", "a'b", 'a"b', "a?b", "a(b", "a+b", "a\nb", "a\rb",
                                 "a\tb", "a*b", "a\\b", "a#b", "a=b", "a,b", "a\u00e9b"])
def test_the_line_check_refuses_any_other_character(bad):
    with pytest.raises(ValueError):
        vm.check_shell_text(bad)
    with pytest.raises(ValueError):
        vm.shell_line(1, [(0x11600207, "dumpsys " + bad)])


def test_a_string_from_the_source_never_becomes_command_text():
    for r in vm.ROWS:
        with pytest.raises(vm.OutOfRange):
            vm.convert(r, "1; reboot")


# --- the replies -----------------------------------------------------------------------------------------------------

def test_a_set_reply_is_a_success_a_failure_or_no_report():
    ok = success_line(0x11400400, "-i", "8")
    assert vm.set_outcome([ok, ""]) == ("ok", [])
    assert vm.set_outcome([ok + "\r", "\r"]) == ("ok", [])
    assert vm.set_outcome(["failed to set property: x", ""]) == ("failed", [])
    assert vm.set_outcome(["No property 289408000"]) == ("failed", [])
    assert vm.set_outcome([]) == ("none", [])
    assert vm.set_outcome(["", "\r"]) == ("none", [])
    assert vm.set_outcome(["hello"]) == ("none", ["hello"])
    assert vm.set_outcome([ok, "hello\r"]) == ("ok", ["hello"])


def test_a_get_reply_marks_a_row_unsupported_only_on_no_property():
    assert vm.get_outcome(["VehiclePropValue{synthetic-get}", ""]) == (True, [])
    assert vm.get_outcome(["No property 289410563"]) == (False, [])
    assert vm.get_outcome(["No property 289410563\r"]) == (False, [])
    assert vm.get_outcome([]) == (True, [])
    assert vm.get_outcome(["odd"]) == (True, ["odd"])


# --- the meta check --------------------------------------------------------------------------------------------------

def standin():
    return json.loads(STANDIN.read_bytes())


def entry(doc, name):
    return next(e for e in doc if e["name"] == name)


def prop_entry(doc, pid):
    return next(v for v in entry(doc, "VehicleProperty")["values"] if v["value"] == pid)


def test_the_stand_in_passes():
    assert vm.meta_check(STANDIN) == []
    assert "\u2014" in STANDIN.read_text(encoding="utf-8")


def _drop_id(doc):
    vals = entry(doc, "VehicleProperty")["values"]
    vals.remove(prop_entry(doc, 0x11400e03))


def _wrong_id(doc):
    prop_entry(doc, 0x11400400)["value"] = 0x11400402 + 0x7


def _twice(doc):
    entry(doc, "VehicleProperty")["values"].append(dict(prop_entry(doc, 0x11600207)))


def _wrong_enum_value(doc):
    next(v for v in entry(doc, "VehicleGear")["values"] if v["name"] == "GEAR_DRIVE")["value"] = 0x10


def _wrong_light_value(doc):
    next(v for v in entry(doc, "VehicleLightState")["values"] if v["name"] == "ON")["value"] = 2


def _name_gone(doc):
    vals = entry(doc, "VehicleGear")["values"]
    vals.remove(next(v for v in vals if v["name"] == "GEAR_9"))


def _enum_changed(doc):
    prop_entry(doc, 0x11400e03)["data_enum"] = "VehicleTurnSignal"


def _enum_added(doc):
    prop_entry(doc, 0x11600209)["data_enum"] = "VehicleGear"


def _enum_gone(doc):
    doc.remove(entry(doc, "VehicleLightState"))


def _bool_value(doc):
    next(v for v in entry(doc, "VehicleLightState")["values"] if v["name"] == "ON")["value"] = True


@pytest.mark.parametrize("tamper, row", [
    (_drop_id, "R6"), (_wrong_id, "R4"), (_twice, "R1"), (_wrong_enum_value, "R4"), (_wrong_light_value, "R6"),
    (_name_gone, "R5"), (_enum_changed, "R6"), (_enum_added, "R3"), (_enum_gone, "R6"), (_bool_value, "R6")])
def test_a_tampered_copy_is_refused(tmp_path, tamper, row):
    doc = standin()
    tamper(doc)
    path = tmp_path / "meta.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    problems = vm.meta_check(path)
    assert problems and any(p.startswith(row + " ") for p in problems), problems


@pytest.mark.parametrize("name", ["R1", "R2", "R3", "R4", "R5", "R6"])
def test_dropping_any_rows_id_is_refused_naming_that_row(tmp_path, name):
    doc = standin()
    entry(doc, "VehicleProperty")["values"].remove(prop_entry(doc, ROW_ID[name]))
    path = tmp_path / "meta.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    problems = vm.meta_check(path)
    assert [p.split(" ", 1)[0] for p in problems] == [name], problems


@pytest.mark.parametrize("text", ["{}", "[]", "[1, 2]", '[{"name": "VehicleProperty"}]', "not json", ""])
def test_a_file_that_is_not_the_metadata_is_refused(tmp_path, text):
    path = tmp_path / "meta.json"
    path.write_text(text, encoding="utf-8")
    assert vm.meta_check(path)


def test_a_missing_file_is_refused(tmp_path):
    assert vm.meta_check(tmp_path / "absent.json")


def test_the_sink_refuses_its_start_on_a_tampered_copy_before_any_adb_call(tmp_path):
    doc = standin()
    _wrong_enum_value(doc)
    path = tmp_path / "meta.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    sink, dev, clock, logs = make(meta=path)
    with pytest.raises(vc.Refused, match="meta"):
        sink.start()
    assert dev.calls == []
    sink, dev, clock, logs = make(meta=STANDIN)
    sink.start()
    assert sink.connected


@pytest.mark.skipif(not os.environ.get("AAOS_META"), reason="AAOS_META names no types-meta JSON of the image")
def test_the_image_metadata_passes_when_aaos_meta_names_it():
    assert vm.meta_check(os.environ["AAOS_META"]) == []


# --- the sink: the start (the start refusals) --------------------------------------------------------------------

def test_the_start_checks_in_order_and_asks_each_rows_property_through_the_shell():
    sink, dev, clock, logs = make()
    assert not sink.connected
    sink.start()
    assert dev.calls == ["tool_present", "get_state", "root", "boot_completed", "services", "open_shell"]
    expect = "; ".join("echo; echo __vhb_p 0x%08x; dumpsys %s --get 0x%08x" % (ROW_ID[n], SERVICE, ROW_ID[n]) for n in ORDER)
    assert dev.shells[0].sent == [expect + "; echo; echo __vhb_t 1\n"]
    assert sink.connected and sink.unsupported == set()


def test_no_adb_refuses_naming_the_path():
    sink, dev, clock, logs = make(tool=False)
    with pytest.raises(vc.Refused, match=re.escape(dev.adb_path)):
        sink.start()
    assert dev.calls == ["tool_present"]


def test_no_device_refuses_naming_the_serial():
    sink, dev, clock, logs = make(state="offline")
    with pytest.raises(vc.Refused, match="emulator-5554"):
        sink.start()
    assert dev.calls == ["tool_present", "get_state"]


def test_root_refused_refuses_the_start():
    sink, dev, clock, logs = make(root_ok=False)
    with pytest.raises(vc.Refused, match="debug writes"):
        sink.start()
    assert dev.calls == ["tool_present", "get_state", "root"]
    assert dev.shells == []


def test_the_boot_is_waited_for_then_the_start_goes_on():
    sink, dev, clock, logs = make(boot_after=3)
    sink.start()
    assert dev.calls.count("boot_completed") == 4
    assert clock.slept == [vc.BOOT_POLL_S] * 3
    assert sink.connected


def test_a_boot_that_never_completes_refuses_after_boot_wait_s():
    sink, dev, clock, logs = make(boot_after=10 ** 9)
    t0 = clock.t
    with pytest.raises(vc.Refused, match="boot"):
        sink.start()
    assert vc.BOOT_WAIT_S <= clock.t - t0 <= vc.BOOT_WAIT_S + vc.BOOT_POLL_S
    assert "services" not in dev.calls and dev.shells == []


def test_no_vhal_service_refuses():
    sink, dev, clock, logs = make(services_list=["  SurfaceFlinger", "  android.hardware.automotive.vehicle.IVehicle/other"])
    with pytest.raises(vc.Refused, match="IVehicle/default"):
        sink.start()
    assert dev.shells == []


def test_an_unsupported_row_is_named_once_and_never_written():
    sink, dev, clock, logs = started(script={("get", ROW_ID["R6"]): "noprop"})
    assert sink.unsupported == {"R6"}
    named = [x for x in logs if "R6" in x]
    assert len(named) == 1 and "HAZARD_LIGHTS_STATE" in named[0] and "unsupported" in named[0]
    offer(sink)
    sink.tick()
    assert [i for i, _f, _v in last_sets(dev)] == [ROW_ID[n] for n in ORDER if n != "R6"]
    for flag in (True, False, True):
        sink.offer(HAZARD, flag)
        sink.tick()
    lost_shell(dev)
    sink.tick()
    clock.advance(vc.RECONNECT_S)
    sink.offer(HAZARD, True)
    sink.tick()
    assert len(dev.shells) == 2
    assert not any("0x11400e03 -i" in line for line in dev.lines)
    assert len([x for x in logs if "R6" in x]) == 1


def test_every_row_unsupported_refuses_the_start():
    sink, dev, clock, logs = make(script={("get", pid): "noprop" for pid in ROW_ID.values()})
    with pytest.raises(vc.Refused, match="no row"):
        sink.start()
    assert dev.shells[0].closed


@pytest.mark.parametrize("how, match", [("hang", "no marker"), ("eof", "ended")])
def test_a_shell_that_fails_the_start_check_refuses_the_start(how, match):
    sink, dev, clock, logs = make(script={("get", ROW_ID["R1"]): how})
    with pytest.raises(vc.Refused, match=match):
        sink.start()
    assert dev.shells[0].closed and not sink.connected


def test_a_tick_before_the_start_is_refused():
    sink, dev, clock, logs = make()
    with pytest.raises(RuntimeError):
        sink.tick()


# --- the sink: the tick ----------------------------------------------------------------------------------

def test_the_first_tick_writes_every_row_once_in_the_fixed_order():
    sink, dev, clock, logs = started()
    offer(sink)
    sink.tick()
    sh = dev.shells[0]
    assert len(sh.sent) == 2
    assert sets(sh.sent[1]) == [(0x11400400, "-i", "8"), (0x11400401, "-i", "16"), (0x11600207, "-f", "12.5"),
                                (0x11600208, "-f", "12.5"), (0x11600209, "-f", "-10"), (0x11400e03, "-i", "0")]
    cmds = [(ROW_ID[n], vm.set_command(vm.row(n), vm.convert(vm.row(n), DRIVE[vm.row(n).source]))) for n in ORDER]
    assert sh.sent[1] == vm.shell_line(5, cmds)          # after the guard, the process id and the limits
    for n in ORDER:
        assert (sink.counts[n].written, sink.counts[n].failed) == (1, 0), n
    assert not [x for x in logs if "unexpected" in x]


def test_an_unchanged_value_is_not_written_again():
    sink, dev, clock, logs = started()
    offer(sink)
    sink.tick()
    offer(sink)
    sink.tick()
    sink.tick()
    assert len(dev.lines) == 2
    sink.offer(SPEED, 12.500000001)   # the same binary32
    sink.tick()
    assert len(dev.lines) == 2


def test_a_change_of_one_binary32_step_is_written_and_only_that_row():
    sink, dev, clock, logs = started()
    offer(sink)
    sink.tick()
    up = struct.unpack("<f", struct.pack("<I", bits(12.5) + 1))[0]
    clock.advance(vc.SPACING_S)
    sink.offer(SPEED, up)
    sink.tick()
    assert last_sets(dev) == [(ROW_ID["R1"], "-f", vm.format_float(up))]
    sink.offer(STEER, -0.0)
    sink.tick()
    assert last_sets(dev) == [(ROW_ID["R3"], "-f", "0")]
    clock.advance(vc.SPACING_S)
    sink.offer(STEER, 0.0)
    sink.tick()
    assert last_sets(dev) == [(ROW_ID["R3"], "-f", "-0")]


def test_values_between_two_ticks_are_coalesced_and_counted_on_a_fake_clock():
    sink, dev, clock, logs = started()
    offer(sink)
    assert sink.maybe_tick()
    clock.advance(vc.SPACING_S)
    sink.maybe_tick()
    for v in (1.0, 2.0, 3.0, 4.0, 5.0):
        sink.offer(SPEED, v)
        clock.advance(vc.TICK_S / 8)
        assert not sink.maybe_tick()
    sink.offer(GEARP, 2)
    sink.offer(GEARP, -1)
    clock.advance(vc.TICK_S)
    assert sink.maybe_tick()
    assert last_sets(dev) == [(ROW_ID["R4"], "-i", "2"), (ROW_ID["R5"], "-i", "2"), (ROW_ID["R1"], "-f", "5")]
    assert sink.counts["R1"].coalesced == 4
    assert (sink.counts["R4"].coalesced, sink.counts["R5"].coalesced) == (1, 1)
    assert sink.counts["R2"].coalesced == 0
    assert len(dev.lines) == 3


class CarServiceReader:
    """What a reader at 5 Hz has of a row, by CarService's rule (AOSP's ContCarPropertyEventTracker, with a variable update
    rate): the VHAL makes an event of a changed value only and never repeats it; an event is dropped when it is stamped less than
    95 % of the period after the last one that was let through."""

    def __init__(self, dev, clock, rng, name):
        self.vhal = self.has = None
        self.next = 0.0
        want = re.compile(r"--set 0x%08x -f ([^;\n ]+)" % ROW_ID[name])
        opened = dev.open_shell

        def open_shell():
            shell = opened()
            send = shell.send

            def slow(line):                         # the way there, the set, and the way back
                clock.t += rng.uniform(0.0, 0.06)
                for text in want.findall(line):
                    self.event(clock.t, float(text))
                send(line)
                clock.t += rng.uniform(0.0, 0.06)
            shell.send = slow
            return shell
        dev.open_shell = open_shell

    def event(self, at, value):
        if value != self.vhal:
            self.vhal = value
            if at >= self.next:
                self.next, self.has = at + 0.19, value


@pytest.mark.parametrize("name", ["R1", "R2"])
def test_a_reader_at_5_hz_gets_the_last_speed_of_every_stop(name):
    """Android's driving state and the app are such readers. A stop's 0 is said once, or a tenth of a second apart and equal."""
    rng = random.Random(name)
    sink, dev, clock, logs = make()
    reader = CarServiceReader(dev, clock, rng, name)
    sink.start()
    wrong = 0
    for _stop in range(200):
        for v in [3.0 - 0.17 * i for i in range(rng.randrange(1, 17))] + [0.0] * 10:
            offer(sink, {**DRIVE, SPEED: v, SPEED_KMH: v * 3.6})
            clock.advance(vc.TICK_S / 2)
            sink.maybe_tick()
        assert reader.vhal == 0.0
        wrong += reader.has != 0.0
    assert wrong == 0, "%d of 200 stops" % wrong


def test_a_value_that_waits_is_the_latest_and_counts_as_unwritten_until_it_is_in():
    sink, dev, clock, logs = started()
    offer(sink)
    sink.tick()
    for v in (9.0, 8.0):
        offer(sink, {**DRIVE, SPEED: v, GEARP: 2})
        sink.tick()
        assert not sink.settled and ROW_ID["R1"] not in [i for i, _f, _v in last_sets(dev)]     # the gear does not wait
        clock.advance(vc.SPACING_S / 2 + 1e-6)
    sink.tick()
    assert last_sets(dev) == [(ROW_ID["R1"], "-f", "8")] and sink.settled


def test_the_end_of_a_beat_and_of_a_limit_is_that_of_the_value_in_the_vhal_not_of_the_one_that_waits():
    sink, dev, clock, logs = started()
    offer(sink)
    sink.tick()
    said, sink._next_beat = clock.t, 0.0
    clock.advance(0.15)
    offer(sink, {**DRIVE, SPEED: 3.0})
    sink.tick()
    booted = dev.booted
    assert dev.untils[-1] <= (said + booted + vc.VALUE_MAX_S) * 1000 + 1
    r1, r2 = dev.limits[-1][1][:2]
    assert r1 <= (said + booted + vc.VALUE_MAX_S) * 100 + 1 < r2


def test_maybe_tick_keeps_the_tick_s_period():
    sink, dev, clock, logs = started()
    assert sink.maybe_tick()
    clock.advance(vc.TICK_S * 0.5)
    assert not sink.maybe_tick()
    clock.advance(vc.TICK_S * 0.5 + 1e-6)
    assert sink.maybe_tick()
    clock.advance(vc.TICK_S * 5)
    assert sink.maybe_tick()
    assert not sink.maybe_tick()


def test_the_order_within_a_tick_is_fixed_whatever_the_order_of_arrival():
    sink, dev, clock, logs = started()
    offer(sink)
    sink.tick()
    clock.advance(vc.SPACING_S)
    sink.offer(HAZARD, True)
    sink.offer(STEER, 1.0)
    sink.offer(SPEED, -2.0)
    sink.offer(GEARP, -1)
    sink.tick()
    assert [i for i, _f, _v in last_sets(dev)] == [ROW_ID[n] for n in ("R4", "R5", "R1", "R3", "R6")]


def test_a_tick_with_nothing_to_write_sends_nothing():
    sink, dev, clock, logs = started()
    sink.tick()
    assert len(dev.lines) == 1


# --- the sink: the failure cases ------------------------------------------------------------------------------

def test_a_failed_set_is_counted_logged_at_most_once_per_fail_log_s():
    sink, dev, clock, logs = started(script={("set", ROW_ID["R1"]): "fail"})
    offer(sink)
    sink.tick()
    assert sink.counts["R1"].failed == 1 and sink.counts["R1"].written == 0
    assert sink.counts["R2"].written == 1
    assert len([x for x in logs if "R1" in x and "failed" in x]) == 1
    offer(sink)
    sink.tick()
    assert len(dev.lines) == 2
    sink.offer(SPEED, 13.0)
    sink.tick()
    assert sink.counts["R1"].failed == 2
    assert len([x for x in logs if "R1" in x and "failed" in x]) == 1
    clock.advance(vc.FAIL_LOG_S)
    sink.offer(SPEED, 14.0)
    sink.tick()
    assert sink.counts["R1"].failed == 3
    assert len([x for x in logs if "R1" in x and "failed" in x]) == 2


def test_a_failed_set_is_set_again_until_it_is_in_or_replaced():
    """The failed row alone, not before SET_RETRY_S, and not once more after it is in."""
    sink, dev, clock, logs = started(script={("set", ROW_ID["R1"]): "fail"})
    offer(sink)
    sink.tick()

    def after(seconds, speaks=True):
        n = len(dev.lines)
        clock.advance(seconds)
        if speaks:                          # the same value again
            offer(sink)
        sink.tick()
        return [ln for ln in dev.lines[n:] if "--set" in ln]
    assert after(vc.SET_RETRY_S - 0.1) == []
    again = after(0.1)
    assert len(again) == 1 and again[0].count("--set") == 1 and "%#x" % ROW_ID["R1"] in again[0]
    assert sink.counts["R1"].failed == 2 and after(vc.SET_RETRY_S - 0.1) == []
    dev.script.clear()
    assert len(after(0.1)) == 1 and (sink.counts["R1"].written, sink.counts["R1"].failed) == (1, 2)
    assert after(vc.SET_RETRY_S) == [] and sink.settled
    # replaced: the new value goes at once, and the old one never again
    dev.script[("set", ROW_ID["R1"])] = "fail"
    sink.offer(SPEED, 13.0)
    assert "13" in after(0.1, False)[0]
    dev.script.clear()
    sink.offer(SPEED, 14.0)
    assert "14" in after(0.1, False)[0] and after(0.5, False) == []


@pytest.mark.parametrize("name", list(ORDER))
@pytest.mark.parametrize("how", ["fail", "noprop", "silent", "garbage"])
def test_a_failed_set_on_one_row_leaves_the_others_written(name, how):
    sink, dev, clock, logs = started(script={("set", ROW_ID[name]): how})
    offer(sink)
    sink.tick()
    assert (sink.counts[name].written, sink.counts[name].failed) == (0, 1)
    assert all((sink.counts[n].written, sink.counts[n].failed) == (1, 0) for n in ORDER if n != name)
    assert sink.connected
    assert len([x for x in logs if x.startswith(name + " ") and "--set" in x]) == 1


def test_a_success_line_with_a_trailing_cr_is_a_success():
    sink, dev, clock, logs = started(script={("set", pid): "ok_cr" for pid in ROW_ID.values()})
    offer(sink)
    sink.tick()
    assert all(sink.counts[n].written == 1 and sink.counts[n].failed == 0 for n in ORDER)
    assert not [x for x in logs if "unexpected" in x]


def test_silence_or_other_text_is_not_a_success():
    sink, dev, clock, logs = started(script={("set", ROW_ID["R1"]): "silent", ("set", ROW_ID["R2"]): "garbage"})
    offer(sink)
    sink.tick()
    assert (sink.counts["R1"].written, sink.counts["R1"].failed) == (0, 1)
    assert (sink.counts["R2"].written, sink.counts["R2"].failed) == (0, 1)
    assert [x for x in logs if "R2" in x and "unexpected" in x and "never asked" in x]
    assert sink.counts["R3"].written == 1


def test_a_shell_that_ends_every_line_with_cr_lf_works_alike():
    """Line ends through WSL interop are unverified; the sink strips a trailing CR before it matches."""
    sink, dev, clock, logs = started(crlf=True, script={("get", ROW_ID["R6"]): "noprop", ("set", ROW_ID["R2"]): "fail"})
    assert sink.connected and sink.unsupported == {"R6"}
    offer(sink)
    sink.tick()
    assert sink.connected
    assert [sink.counts[n].written for n in ORDER] == [1, 1, 1, 0, 1, 0]
    assert sink.counts["R2"].failed == 1
    assert not [x for x in logs if "unexpected" in x or "no marker" in x]


def test_an_earlier_ticks_marker_does_not_end_the_tick():
    sink, dev, clock, logs = started()
    dev.prefix = ["__vhb_t 1"]
    offer(sink)
    sink.tick()
    assert all(sink.counts[n].written == 1 for n in ORDER)
    assert [x for x in logs if "unexpected" in x and "__vhb_t 1" in x]


def test_other_text_before_the_first_marker_is_logged_and_the_tick_goes_on():
    sink, dev, clock, logs = started()
    dev.prefix = ["a stray line\r"]
    offer(sink)
    sink.tick()
    assert all(sink.counts[n].written == 1 for n in ORDER)
    assert [x for x in logs if "unexpected" in x and "a stray line" in x]


def test_no_marker_within_ack_timeout_s_kills_the_shell_then_the_reconnect_resends_every_row():
    sink, dev, clock, logs = started(script={("set", ROW_ID["R5"]): ["hang", "ok"]})
    offer(sink)
    t0 = clock.t
    sink.tick()
    assert clock.t - t0 == pytest.approx(vc.ACK_TIMEOUT_S)
    assert dev.shells[0].closed and not sink.connected
    assert [x for x in logs if "no marker" in x]
    assert sink.counts["R4"].written == 1
    assert all(sink.counts[n].failed == 1 for n in ("R5", "R1", "R2", "R3", "R6"))
    n_calls = len(dev.calls)
    clock.advance(vc.RECONNECT_S - 0.5)
    sink.tick()
    assert len(dev.calls) == n_calls and len(dev.shells) == 1
    clock.advance(0.5)
    offer(sink)                             # the source speaks on
    sink.tick()
    assert dev.calls[n_calls:] == ["get_state", "root", "boot_completed", "services", "open_shell"]
    assert sink.connected
    assert [i for i, _f, _v in sets(dev.shells[1].sent[0])] == [ROW_ID[n] for n in ORDER]
    assert sink.counts["R4"].written == 2


def test_an_eof_reconnects_and_resends_every_row():
    sink, dev, clock, logs = started(script={("set", ROW_ID["R1"]): ["eof", "ok"]})
    offer(sink)
    sink.tick()
    assert not sink.connected and [x for x in logs if "ended" in x]
    assert (sink.counts["R4"].written, sink.counts["R5"].written) == (1, 1)
    assert sink.counts["R1"].failed == 1
    clock.advance(vc.RECONNECT_S)
    offer(sink)                             # the source speaks on
    sink.tick()
    assert sink.connected and len(dev.shells) == 2
    assert len(dev.shells[1].sent) == 1
    assert sets(dev.shells[1].sent[0]) == sets(dev.shells[0].sent[1])
    assert [i for i, _f, _v in sets(dev.shells[1].sent[0])] == [ROW_ID[n] for n in ORDER]
    assert (sink.counts["R4"].written, sink.counts["R1"].written) == (2, 1)


def test_a_shell_that_ended_between_ticks_is_found_at_the_next_send():
    sink, dev, clock, logs = started()
    offer(sink)
    sink.tick()
    lost_shell(dev)
    sink.offer(SPEED, 3.0)
    sink.tick()
    assert not sink.connected
    clock.advance(vc.RECONNECT_S)
    offer(sink, {**DRIVE, SPEED: 3.0})                       # the source speaks on
    sink.tick()
    assert sink.connected
    assert [i for i, _f, _v in last_sets(dev)] == [ROW_ID[n] for n in ORDER]
    assert (ROW_ID["R1"], "-f", "3") in last_sets(dev)


def test_a_shell_that_ends_while_nothing_changes_is_found_at_the_next_tick():
    sink, dev, clock, logs = started()
    offer(sink)
    sink.tick()
    sink.tick()
    assert sink.connected
    lost_shell(dev)
    sink.tick()
    assert not sink.connected and len(dev.lines) == 2
    clock.advance(vc.RECONNECT_S)
    offer(sink)                             # the source speaks on
    sink.tick()
    assert sink.connected and len(dev.lines) == 3
    assert sets(dev.shells[1].sent[0]) == sets(dev.lines[1])


def test_the_reconnect_path_tries_every_reconnect_s_until_the_device_is_back():
    sink, dev, clock, logs = started()
    offer(sink)
    sink.tick()
    lost_shell(dev)
    dev.state = "offline"
    sink.tick()
    assert not sink.connected
    base = len(dev.calls)
    for step in range(3):
        clock.advance(vc.RECONNECT_S)
        sink.offer(SPEED, float(step))
        sink.tick()
        assert dev.calls[base:] == ["get_state"] * (step + 1)
        clock.advance(vc.RECONNECT_S / 2)
        sink.offer(SPEED, float(step) + 0.5)
        sink.tick()
        assert dev.calls[base:] == ["get_state"] * (step + 1)
    assert sink.counts["R1"].coalesced >= 5
    dev.state = "device"
    clock.advance(vc.RECONNECT_S)
    offer(sink, {**DRIVE, SPEED: 2.5})
    sink.tick()
    assert sink.connected
    assert (ROW_ID["R1"], "-f", "2.5") in last_sets(dev)
    assert len(last_sets(dev)) == 6


@pytest.mark.parametrize("attr, value, calls", [
    ("root_ok", False, ["get_state", "root"]),
    ("boot_after", 1, ["get_state", "root", "boot_completed"]),
    ("services_list", ["  activity"], ["get_state", "root", "boot_completed", "services"])])
def test_the_reconnect_path_checks_root_the_boot_and_the_vhal_each_time(attr, value, calls):
    sink, dev, clock, logs = started()
    offer(sink)
    sink.tick()
    lost_shell(dev)
    sink.tick()
    setattr(dev, attr, value)
    base = len(dev.calls)
    clock.advance(vc.RECONNECT_S)
    sink.tick()
    assert dev.calls[base:] == calls and not sink.connected and len(dev.shells) == 1
    setattr(dev, attr, {"root_ok": True, "boot_after": 0, "services_list": ["  " + SERVICE]}[attr])
    clock.advance(vc.RECONNECT_S)
    offer(sink)                             # the source speaks on
    sink.tick()
    assert sink.connected and len(dev.shells) == 2 and len(dev.lines) == 3
    assert sets(dev.shells[1].sent[0]) == sets(dev.lines[1])


def test_an_out_of_range_value_is_never_written_and_counted_once_per_value():
    sink, dev, clock, logs = started()
    offer(sink)
    sink.tick()
    sink.offer(GEARP, 10)
    sink.tick()
    sink.tick()
    assert len(dev.lines) == 2
    assert (sink.counts["R4"].out_of_range, sink.counts["R5"].out_of_range) == (1, 1)
    sink.offer(GEARP, 10)
    sink.offer(SPEED, math.nan)
    sink.tick()
    assert len(dev.lines) == 2
    assert (sink.counts["R4"].out_of_range, sink.counts["R1"].out_of_range) == (2, 1)
    sink.offer(GEARP, 2)
    sink.tick()
    assert last_sets(dev) == [(ROW_ID["R4"], "-i", "8"), (ROW_ID["R5"], "-i", "32")]


def test_a_guarded_row_whose_latest_value_is_out_of_range_ends_and_is_not_set_again():
    sink, dev, clock, logs = started()
    offer(sink)
    sink.tick()
    limits = dev.limits[-1][1]
    sink.offer(GEARP, 10)
    sink.offer(SPEED, math.inf)
    sink.tick()
    clock.advance(vc.BEAT_S)
    offer(sink, {SPEED_KMH: 45.0, GEARP: 10, SPEED: math.inf})
    sink.tick()
    assert len(dev.lines) == 2
    now = dev.limits[-1][1]
    assert (now[0], now[2], now[3]) == (limits[0], limits[2], limits[3]) and now[1] > limits[1]   # R1, R4 and R5 run out
    lost_shell(dev)
    sink.tick()
    clock.advance(vc.RECONNECT_S)
    offer(sink, {**DRIVE, GEARP: 10, SPEED: math.inf})
    sink.tick()
    assert [i for i, _f, _v in sets(dev.lines[2])] == [ROW_ID["R2"], ROW_ID["R3"], ROW_ID["R6"]]


def test_a_row_with_only_out_of_range_values_is_never_written():
    sink, dev, clock, logs = started()
    sink.offer(GEARP, 12)
    sink.offer(SPEED, 1.0)
    sink.tick()
    assert last_sets(dev) == [(ROW_ID["R1"], "-f", "1")]
    lost_shell(dev)
    sink.tick()
    clock.advance(vc.RECONNECT_S)
    sink.offer(SPEED, 1.0)
    sink.tick()
    assert len(dev.lines) == 3 and dev.shells[1].sent == [dev.lines[2]]
    assert sets(dev.lines[2]) == [(ROW_ID["R1"], "-f", "1")]


def test_a_lost_source_writes_nothing_and_reports_the_time_since_the_last_value():
    """Never invent a park state or a speed of 0, and never write the old speed or gear again."""
    sink, dev, clock, logs = started()
    assert "source lost" in sink.source_lost()
    offer(sink)
    sink.tick()
    clock.advance(3.5)
    msg = sink.source_lost()
    assert msg in logs and msg.startswith("source lost: 3.5 s since the last value; the speed and the gear end on the device")
    sink.tick()
    clock.advance(vc.TICK_S)
    sink.tick()
    assert len(dev.lines) == 2
    lost_shell(dev)
    sink.tick()
    clock.advance(vc.RECONNECT_S)
    sink.tick()
    assert len(dev.lines) == 3 and dev.shells[1].sent == [dev.lines[2]]
    assert [i for i, _f, _v in sets(dev.lines[2])] == [ROW_ID["R3"], ROW_ID["R6"]]
    assert not any(f == "-i" and v == "4" for line in dev.lines for _i, f, v in sets(line))


def test_parking_brake_and_every_excluded_property_are_never_sent():
    """PARKING_BRAKE_ON is never written."""
    sink, dev, clock, logs = started(script={("set", ROW_ID["R2"]): ["ok", "hang", "ok"]})
    rng = random.Random(3)
    for _ in range(60):
        sink.offer(SPEED, rng.uniform(-5, 30))
        sink.offer(SPEED_KMH, rng.uniform(0, 100))
        sink.offer(STEER, rng.uniform(-30, 30))
        sink.offer(GEARP, rng.choice([-1, 0, 0, 1, 2, 3]))
        sink.offer(HAZARD, rng.choice([False, True]))
        clock.advance(vc.TICK_S)
        sink.maybe_tick()
    assert len(dev.shells) == 2
    for pid in NOT_WRITTEN.values():
        assert not any(("0x%08x" % pid) in line for line in dev.lines), hex(pid)


def test_a_drive_of_any_values_sends_only_the_allowed_characters():
    sink, dev, clock, logs = started(script={("set", ROW_ID["R3"]): ["ok", "ok", "eof", "ok", "fail", "ok"]})
    rng = random.Random(11)
    floats = float_corpus()
    junk = [math.nan, math.inf, "1; reboot", None, True, 10 ** 40]
    for _ in range(200):
        for p in (SPEED, SPEED_KMH, STEER):
            sink.offer(p, rng.choice(floats) if rng.random() < 0.9 else rng.choice(junk))
        sink.offer(GEARP, rng.choice([-10, -2, -1, 0, 1, 5, 9, 10, 2.0, "2"]))
        sink.offer(HAZARD, rng.choice([False, True, 1, "on"]))
        clock.advance(vc.TICK_S)
        sink.maybe_tick()
    assert len(dev.lines) > 50
    assert all(ALLOWED.match(line) for line in dev.lines)


def test_an_unknown_source_path_is_ignored_and_named_once():
    sink, dev, clock, logs = started()
    sink.offer("Vehicle.DualVm.Monitor.Something", 1)
    sink.offer("Vehicle.DualVm.Monitor.Something", 2)
    sink.tick()
    assert len(dev.lines) == 1
    assert len([x for x in logs if "Vehicle.DualVm.Monitor.Something" in x]) == 1


def test_close_closes_the_shell_and_gives_every_rows_counters():
    sink, dev, clock, logs = started(script={("get", ROW_ID["R6"]): "noprop"})
    offer(sink)
    sink.tick()
    text = sink.close()
    assert dev.shells[0].closed and not sink.connected
    lines = text.splitlines()
    assert len(lines) == 6
    for name, line in zip([m[0] for m in MAP], lines):
        assert line.startswith(name + " ")
        for word in ("written", "coalesced", "failed", "out of range"):
            assert word in line
    assert "unsupported" in lines[5]
    assert sink.close() == text
    sink.offer(SPEED, 1.0)
    clock.advance(vc.RECONNECT_S)
    sink.tick()
    assert len(dev.lines) == 2 and len(dev.shells) == 1


def test_the_design_values():
    assert (vc.TICK_S, vc.ACK_TIMEOUT_S, vc.RECONNECT_S, vc.BOOT_WAIT_S, vc.FAIL_LOG_S) == (0.1, 5.0, 2.0, 300.0, 10.0)
    assert 0 < vc.BOOT_POLL_S <= vc.RECONNECT_S
    assert (vc.LOG_TEXT_MAX, vc.DRAIN_MAX) == (200, 100)
    assert (vc.VHAL_CHECK_S, vc.FINISH_S) == (5.0, 15.0) and vc.FINISH_S > vc.ACK_TIMEOUT_S + vc.RECONNECT_S


# --- the sink: output with no LF at its end --------------------------------------------------------------------

@pytest.mark.parametrize("crlf", [False, True])
def test_a_set_failure_with_no_lf_does_not_swallow_the_next_rows_marker(crlf):
    sink, dev, clock, logs = started(crlf=crlf, script={("set", ROW_ID["R4"]): "fail_nolf"})
    offer(sink)
    sink.tick()
    assert (sink.counts["R4"].written, sink.counts["R4"].failed) == (0, 1)
    assert [(sink.counts[n].written, sink.counts[n].failed) for n in ORDER[1:]] == [(1, 0)] * 5
    assert sink.connected and not [x for x in logs if "unexpected" in x], logs


def test_a_set_failure_with_no_lf_on_the_last_row_does_not_swallow_the_tick_marker():
    sink, dev, clock, logs = started(script={("set", ROW_ID["R6"]): "fail_nolf"})
    offer(sink)
    t0 = clock.t
    sink.tick()
    assert clock.t == t0 and sink.connected and len(dev.shells) == 1
    assert (sink.counts["R6"].written, sink.counts["R6"].failed) == (0, 1)
    assert [sink.counts[n].written for n in ORDER[:5]] == [1] * 5
    assert not [x for x in logs if "no marker" in x or "unexpected" in x], logs


@pytest.mark.parametrize("name", list(ORDER))
def test_a_get_answer_with_no_lf_at_the_start_marks_only_its_row(name):
    sink, dev, clock, logs = started(script={("get", ROW_ID[name]): "noprop_nolf"})
    assert sink.connected and sink.unsupported == {name}
    assert not [x for x in logs if "unexpected" in x], logs


# --- the sink: an adb that raises (the design) ------------------------------------------------------------------------

ADB_ERRORS = [pytest.param(OSError("adb gone"), id="OSError"),
              pytest.param(subprocess.TimeoutExpired("adb", 5), id="TimeoutExpired")]
START_CALLS = ["tool_present", "get_state", "root", "boot_completed", "services", "open_shell"]


@pytest.mark.parametrize("exc", ADB_ERRORS)
@pytest.mark.parametrize("call", START_CALLS)
def test_an_adb_call_that_raises_at_the_start_refuses_it_naming_the_call(call, exc):
    sink, dev, clock, logs = make()
    setattr(dev, call, raising(exc, dev.calls, call))
    with pytest.raises(vc.Refused, match=re.escape("adb failed: %s in %s on emulator-5554" % (type(exc).__name__, call))):
        sink.start()
    assert dev.calls == START_CALLS[:START_CALLS.index(call) + 1]
    assert dev.shells == [] and not sink.connected


@pytest.mark.parametrize("exc", [vc.ShellEnded("gone"), BrokenPipeError("pipe")], ids=["ShellEnded", "BrokenPipeError"])
@pytest.mark.parametrize("where", ["send", "readline"])
def test_a_shell_that_ends_or_breaks_at_the_start_check_refuses_the_start(where, exc):
    sink, dev, clock, logs = make()
    real_open = dev.open_shell

    def open_shell():
        sh = real_open()
        setattr(sh, where, raising(exc))
        return sh
    dev.open_shell = open_shell
    with pytest.raises(vc.Refused, match="the shell ended"):
        sink.start()
    assert len(dev.shells) == 1 and dev.shells[0].closed and not sink.connected


def test_an_interrupt_during_the_start_check_closes_the_shell():
    """SIGINT while the start check waits (KeyboardInterrupt in readline): it goes on up, and no shell is left open."""
    sink, dev, clock, logs = make()
    real_open = dev.open_shell

    def open_shell():
        sh = real_open()
        sh.readline = raising(KeyboardInterrupt())
        return sh
    dev.open_shell = open_shell
    with pytest.raises(KeyboardInterrupt):
        sink.start()
    assert len(dev.shells) == 1 and dev.shells[0].closed and not sink.connected


@pytest.mark.parametrize("exc", [BrokenPipeError, ConnectionResetError])
@pytest.mark.parametrize("where", ["send", "readline"])
def test_a_broken_shell_in_a_tick_is_its_end_and_the_reconnect_resends(where, exc):
    sink, dev, clock, logs = started()
    offer(sink)
    sink.tick()
    sh = dev.shells[0]
    setattr(sh, where, raising(exc("adb pipe")))
    clock.advance(vc.SPACING_S)
    sink.offer(SPEED, 3.0)
    sink.tick()
    assert not sink.connected and sh.closed
    assert [x for x in logs if x.startswith("shell lost: the shell ended")], logs
    clock.advance(vc.RECONNECT_S)
    offer(sink, {**DRIVE, SPEED: 3.0})                       # the source speaks on
    sink.tick()
    assert sink.connected and len(dev.shells) == 2
    assert [i for i, _f, _v in last_sets(dev)] == [ROW_ID[n] for n in ORDER]
    assert (ROW_ID["R1"], "-f", "3") in last_sets(dev)


def test_a_broken_shell_found_by_an_idle_tick_is_its_end():
    sink, dev, clock, logs = started()
    offer(sink)
    sink.tick()
    sh = dev.shells[0]
    sh.readline = raising(BrokenPipeError("pipe"))
    sink.tick()
    assert not sink.connected and sh.closed and len(dev.lines) == 2
    clock.advance(vc.RECONNECT_S)
    offer(sink)                             # the source speaks on
    sink.tick()
    assert sink.connected and sets(dev.shells[1].sent[0]) == sets(dev.lines[1])


def test_a_shell_whose_close_fails_is_dropped_all_the_same():
    sink, dev, clock, logs = started()
    offer(sink)
    sink.tick()
    lost_shell(dev)
    dev.shells[0].close = raising(OSError("kill failed"))
    sink.tick()
    assert not sink.connected
    clock.advance(vc.RECONNECT_S)
    sink.tick()
    assert sink.connected and len(dev.shells) == 2
    dev.shells[1].close = raising(OSError("kill failed"))
    assert len(sink.close().splitlines()) == 6 and not sink.connected


@pytest.mark.parametrize("exc", ADB_ERRORS)
@pytest.mark.parametrize("call", ["get_state", "root", "boot_completed", "services", "open_shell"])
def test_an_adb_call_that_raises_on_the_reconnect_path_is_logged_and_tried_again(call, exc):
    sink, dev, clock, logs = started()
    offer(sink)
    sink.tick()
    lost_shell(dev)
    sink.tick()
    setattr(dev, call, raising(exc, dev.calls, call))
    for _ in range(2):
        base = len(dev.calls)
        clock.advance(vc.RECONNECT_S)
        sink.tick()
        assert dev.calls[-1] == call and dev.calls[base:].count(call) == 1
        assert not sink.connected and len(dev.shells) == 1
    want = "reconnect: adb failed: %s in %s;" % (type(exc).__name__, call)
    assert len([x for x in logs if x.startswith(want)]) == 1, logs
    delattr(dev, call)
    clock.advance(vc.RECONNECT_S)
    offer(sink)                             # the source speaks on
    sink.tick()
    assert sink.connected and len(dev.shells) == 2
    assert [i for i, _f, _v in last_sets(dev)] == [ROW_ID[n] for n in ORDER]


# --- the sink: start once, the start's own refusals ------------------------------------------------------------------

def test_a_second_start_raises_and_keeps_the_first_shell():
    sink, dev, clock, logs = started()
    n = len(dev.calls)
    with pytest.raises(RuntimeError, match="once"):
        sink.start()
    assert len(dev.calls) == n and len(dev.shells) == 1 and not dev.shells[0].closed and sink.connected
    offer(sink)
    sink.tick()
    assert dev.shells[0].sent[-1] == dev.lines[-1] and len(dev.lines) == 2


def test_a_start_after_close_raises_and_opens_no_shell():
    sink, dev, clock, logs = started()
    sink.close()
    with pytest.raises(RuntimeError, match="once"):
        sink.start()
    assert len(dev.shells) == 1 and not sink.connected
    sink, dev, clock, logs = make()
    sink.close()
    with pytest.raises(RuntimeError, match="once"):
        sink.start()
    assert dev.calls == [] and dev.shells == []


def drop_marker(dev, pid, shells=1):
    """The next `shells` shells lose the marker line of pid from their output."""
    real_open = dev.open_shell
    left = [shells]

    def open_shell():
        sh = real_open()
        if left[0] > 0:
            left[0] -= 1
            real_send = sh.send

            def send(line):
                real_send(line)
                sh.out = [x for x in sh.out if x != "__vhb_p 0x%08x" % pid]
            sh.send = send
        return sh
    dev.open_shell = open_shell


@pytest.mark.parametrize("name", list(ORDER))
def test_a_start_reply_without_a_rows_marker_refuses_naming_the_row(name):
    sink, dev, clock, logs = make()
    drop_marker(dev, ROW_ID[name])
    with pytest.raises(vc.Refused, match="no marker for %s" % name):
        sink.start()
    assert dev.shells[0].closed and not sink.connected


def test_a_refused_start_tried_again_asks_every_row_afresh():
    sink, dev, clock, logs = make(script={("get", ROW_ID["R4"]): ["noprop", "ok"]})
    drop_marker(dev, ROW_ID["R5"])
    with pytest.raises(vc.Refused, match="no marker for R5"):
        sink.start()
    sink.start()
    assert sink.connected and sink.unsupported == set() and len(dev.shells) == 2 and dev.shells[0].closed
    offer(sink)
    sink.tick()
    assert [i for i, _f, _v in last_sets(dev)] == [ROW_ID[n] for n in ORDER]


# --- the sink: the log --------------------------------------------------------------------------------------

def test_the_capped_log_says_how_many_it_held_back_when_it_opens_again():
    sink, dev, clock, logs = started(script={("set", ROW_ID["R1"]): "fail"})
    offer(sink)
    sink.tick()
    clock.advance(vc.FAIL_LOG_S / 2)
    sink.offer(SPEED, 13.0)
    sink.tick()
    clock.advance(vc.FAIL_LOG_S / 2)
    sink.offer(SPEED, 14.0)
    sink.tick()
    r1 = [x for x in logs if x.startswith("R1 ") and "--set" in x]
    assert len(r1) == 2 and r1[0].endswith("until it is in") and r1[1].endswith("is in (1 like it held back)"), r1


def test_stray_output_on_an_idle_tick_is_logged_once_within_fail_log_s():
    sink, dev, clock, logs = started()
    offer(sink)
    sink.tick()
    dev.shells[0].out.extend(["late one", "", "late two\r"])
    sink.tick()
    assert [x for x in logs if x.startswith("idle: ")] == ["idle: unexpected output: late one"], logs
    assert sink.connected and len(dev.lines) == 2


def test_an_idle_tick_reads_at_most_drain_max_lines():
    sink, dev, clock, logs = started()
    offer(sink)
    sink.tick()
    sh = dev.shells[0]
    reads = []

    def flood(timeout):
        assert timeout == 0.0
        reads.append(timeout)
        assert len(reads) <= 10000, "the idle drain read 10000 lines in one tick"
        return "noise"
    sh.readline = flood
    sink.tick()
    assert len(reads) == vc.DRAIN_MAX and sink.connected and not sh.closed
    sink.tick()
    assert len(reads) == 2 * vc.DRAIN_MAX
    assert [x for x in logs if x.startswith("idle: ")] == ["idle: unexpected output: noise"], logs


def printable(text):
    return all(" " <= c <= "~" for c in text)


def test_device_text_is_logged_in_printable_ascii_and_cut_to_log_text_max():
    sink, dev, clock, logs = started()
    dev.prefix = ["\x1b]0;title\x07\x1b[2J odd é"]
    offer(sink)
    sink.tick()
    dev.prefix = ["\x1b" + "y" * (vc.LOG_TEXT_MAX + 50)]
    clock.advance(vc.FAIL_LOG_S)
    sink.offer(SPEED, 3.0)
    sink.tick()
    hits = [x for x in logs if "unexpected" in x]
    assert hits == ["tick: unexpected output: ?]0;title??[2J odd ?",
                    "tick: unexpected output: ?" + "y" * (vc.LOG_TEXT_MAX - 1)], hits
    assert all(printable(x) for x in logs)


def test_a_device_state_is_named_in_printable_ascii_and_cut():
    sink, dev, clock, logs = make(state="\x1b[2J" + "z" * 500)
    with pytest.raises(vc.Refused) as info:
        sink.start()
    assert printable(str(info.value)) and len(str(info.value)) < 2 * vc.LOG_TEXT_MAX, str(info.value)


def test_the_meta_refusal_is_printable_ascii_and_each_problem_cut(tmp_path):
    doc = standin()
    prop_entry(doc, 0x11400e03)["data_enum"] = "é\x1b" + "A" * 1000
    path = tmp_path / "meta.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    sink, dev, clock, logs = make(meta=path)
    with pytest.raises(vc.Refused) as info:
        sink.start()
    head = "the meta check refuses %s: " % path
    text = str(info.value)
    assert text.startswith(head) and dev.calls == []
    problems = text[len(head):].split("; ")
    assert problems[0].startswith("R6 "), problems
    assert all(len(p) <= vc.LOG_TEXT_MAX and printable(p) for p in problems), problems


# --- the package's own rules -----------------------------------------------------------------------------------------

def test_sdv_aaos_holds_the_library_files_and_no_init():
    names = {p.name for p in AAOS.iterdir() if p.name != "__pycache__"}
    assert set(LIBRARY_FILES) <= names
    assert "__init__.py" not in names


def test_the_modules_import_the_standard_library_and_each_other_only():
    own = {"vhal_map", "vhal_core", "vhal_form"}
    for name in ("vhal_map.py", "vhal_core.py"):
        tree = ast.parse((AAOS / name).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                mods = [a.name.split(".")[0] for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                mods = [(node.module or "").split(".")[0]]
            else:
                continue
            for m in mods:
                assert m in sys.stdlib_module_names or m in own, (name, m)


def ci_mypy_paths():
    """The paths tooling.yml's one mypy command checks (the command and its continued lines), in its order."""
    lines = TOOLING.read_text(encoding="utf-8").split("\n")
    start = next(i for i, ln in enumerate(lines) if ln.strip().startswith("mypy --no-incremental"))
    words = []
    for ln in lines[start:]:
        words += ln.strip().rstrip("\\").split()
        if not ln.rstrip().endswith("\\"):
            break
    return [w for w in words if w == "tests" or w.startswith(("scripts/", "sdv/"))]


def test_ci_mypy_checks_sdv_aaos_and_no_other_module_shares_its_names():
    """CI's one mypy command checks sdv/aaos beside tests and the other sdv directories; mypy stops on two top-level
    modules of one name, so vhal_map and vhal_core are named nowhere else among its paths."""
    assert re.search(r"sdv/lane sdv/aaos \\\n", TOOLING.read_text(encoding="utf-8"))
    paths = ci_mypy_paths()
    assert "sdv/aaos" in paths and "tests" in paths, paths
    others = set()
    for rel in paths:
        if rel != "sdv/aaos":
            p = REPO / rel
            others |= {p.stem} if p.suffix == ".py" else {q.stem for q in p.rglob("*.py")}
    assert not {"vhal_map", "vhal_core"} & others


def test_every_library_file_is_lf_only():
    paths = [AAOS / n for n in LIBRARY_FILES] + [STANDIN, Path(__file__)]
    for p in paths:
        assert b"\r" not in p.read_bytes(), p


def test_the_readme_states_where_the_bridge_never_runs_and_that_no_image_material_is_included():
    text = " ".join((AAOS / "README.md").read_text(encoding="utf-8").split())
    for words in ("never runs beside an exit test, a step-3 run or a record run",
                  "never while a CARLA 0.10.0 server runs on Windows",
                  "The launcher enforces",
                  "No AAOS image material is included"):
        assert words in text, words


def trickle(sh, limit):
    """The shell keeps printing a line a second and never the tick's marker; reading past limit is a failure."""
    def readline(timeout):
        assert timeout >= 0
        if sh.out:
            return sh.out.pop(0)
        if sh.dev.clock.t > limit:
            raise AssertionError("still reading past ACK_TIMEOUT_S")
        sh.dev.clock.t += min(1.0, timeout)
        return "busy"
    sh.readline = readline


# the design, no marker within ACK_TIMEOUT_S of the send, whatever else the shell prints
def test_a_shell_that_keeps_printing_without_the_marker_is_killed_after_ack_timeout_s():
    sink, dev, clock, logs = started(script={("set", ROW_ID["R1"]): "hang"})
    sh = dev.shells[0]
    trickle(sh, clock.t + 3 * vc.ACK_TIMEOUT_S)
    offer(sink)
    t0 = clock.t
    sink.tick()
    assert clock.t - t0 <= vc.ACK_TIMEOUT_S + 1.0
    assert sh.closed and not sink.connected
    assert [x for x in logs if "no marker" in x]


# the design, at most once per row: one row's log never hides another's
def test_two_rows_failing_in_one_tick_are_logged_once_each():
    sink, dev, clock, logs = started(script={("set", ROW_ID["R1"]): "fail", ("set", ROW_ID["R2"]): "fail"})
    offer(sink)
    sink.tick()
    for name in ("R1", "R2"):
        assert len([x for x in logs if x.startswith(name + " ") and "--set" in x]) == 1, logs


# the design, at most once per row per FAIL_LOG_S: a second failure just inside it is not logged
def test_a_second_failure_inside_fail_log_s_is_not_logged():
    sink, dev, clock, logs = started(script={("set", ROW_ID["R1"]): "fail"})
    offer(sink)
    sink.tick()
    clock.advance(vc.FAIL_LOG_S - 0.5)
    sink.offer(SPEED, 13.0)
    sink.tick()
    assert sink.counts["R1"].failed == 2
    assert len([x for x in logs if x.startswith("R1 ") and "--set" in x]) == 1


# a failure string beside a success line is a failure
def test_a_failure_string_beside_a_success_line_is_a_failure():
    ok = success_line(ROW_ID["R4"], "-i", "8")
    assert vm.set_outcome([ok, "failed to set property: x", ""]) == ("failed", [])


# output that arrives while nothing is written is logged as unexpected
def test_output_found_by_an_idle_tick_is_logged():
    sink, dev, clock, logs = started()
    offer(sink)
    sink.tick()
    dev.shells[0].out.append("late text\r")
    sink.tick()
    assert [x for x in logs if x == "idle: unexpected output: late text"], logs
    assert sink.connected


# unexpected --get output at the start is logged, and the row stays supported
def test_unexpected_get_output_at_the_start_is_logged():
    sink, dev, clock, logs = started(script={("get", ROW_ID["R1"]): "garbage"})
    assert "R1" not in sink.unsupported
    assert [x for x in logs if x.startswith("R1: unexpected output: ") and "never asked" in x], logs


# text before the first marker at the start is logged
def test_text_before_the_first_marker_at_the_start_is_logged():
    sink, dev, clock, logs = started(prefix=["a stray line"])
    assert [x for x in logs if x == "start: unexpected output: a stray line"], logs


# an adb call that raises on the reconnect path is logged and tried again, never raised
def test_an_adb_call_that_raises_on_the_reconnect_path_is_tried_again():
    sink, dev, clock, logs = started()
    offer(sink)
    sink.tick()
    lost_shell(dev)
    sink.tick()

    def boom():
        raise OSError("adb gone")
    real = dev.get_state
    dev.get_state = boom
    clock.advance(vc.RECONNECT_S)
    sink.tick()
    assert not sink.connected and [x for x in logs if "adb failed: OSError" in x]
    dev.get_state = real
    clock.advance(vc.RECONNECT_S)
    sink.tick()
    assert sink.connected


# the capped log says how many lines it held back
def test_the_capped_log_says_how_many_it_held_back():
    sink, dev, clock, logs = started(script={("set", ROW_ID["R1"]): "fail"})
    for v in (1.0, 2.0, 3.0):
        sink.offer(SPEED, v)
        sink.tick()
    clock.advance(vc.FAIL_LOG_S)
    sink.offer(SPEED, 4.0)
    sink.tick()
    r1 = [x for x in logs if x.startswith("R1 ") and "--set" in x]
    assert len(r1) == 2 and r1[1].endswith("(2 like it held back)"), r1


# an unexpected line is logged cut to LOG_TEXT_MAX
def test_an_unexpected_line_is_logged_cut_to_log_text_max():
    sink, dev, clock, logs = started()
    dev.prefix = ["x" * (vc.LOG_TEXT_MAX + 50)]
    offer(sink)
    sink.tick()
    hit = [x for x in logs if "unexpected output: x" in x]
    assert hit and hit[0].endswith("x" * vc.LOG_TEXT_MAX) and "x" * (vc.LOG_TEXT_MAX + 1) not in hit[0]


# the VHAL check matches the service name exactly
def test_a_longer_service_name_is_not_the_vhal():
    sink, dev, clock, logs = make(services_list=["  " + SERVICE + "x", "  activity"])
    with pytest.raises(vc.Refused, match="IVehicle/default"):
        sink.start()
    assert dev.shells == []


# a start-check reply that lacks a row's marker refuses the start
def test_a_start_check_reply_without_a_rows_marker_refuses():
    sink, dev, clock, logs = make()
    real_open = dev.open_shell

    def open_shell():
        sh = real_open()
        real_send = sh.send

        def send(line):
            real_send(line)
            sh.out = [x for x in sh.out if x != "__vhb_p 0x%08x" % ROW_ID["R3"]]
        sh.send = send
        return sh
    dev.open_shell = open_shell
    with pytest.raises(vc.Refused, match="no marker for R3"):
        sink.start()
    assert dev.shells[0].closed


# a metadata file with a second VehicleProperty list, or a second list of an enum, is refused
@pytest.mark.parametrize("name, rows", [("VehicleProperty", None), ("VehicleGear", {"R4", "R5"})])
def test_a_second_list_of_one_name_is_refused(tmp_path, name, rows):
    doc = standin()
    doc.append(json.loads(json.dumps(entry(doc, name))))
    path = tmp_path / "meta.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    problems = vm.meta_check(path)
    assert problems, problems
    if rows:
        assert {p.split(" ", 1)[0] for p in problems} == rows, problems


# an unchanged gear above GEAR_5 is not written again
def test_an_unchanged_high_gear_is_not_written_again():
    sink, dev, clock, logs = started()
    sink.offer(GEARP, 9)
    sink.tick()
    sink.offer(GEARP, 9)
    sink.tick()
    assert len(dev.lines) == 2


# --- the sink: the source-lost time, the counters, the marker line, the caps and DEL ----------------------------------
# the source lost counts the time since the LAST value, not the first
def test_source_lost_counts_from_the_last_value_not_the_first():
    sink, dev, clock, logs = started()
    sink.offer(SPEED, 1.0)
    clock.advance(2.0)
    sink.offer(SPEED, 2.0)
    clock.advance(3.5)
    assert sink.source_lost().startswith("source lost: 3.5 s since the last value")


# the counters printed at exit give each row's own numbers
def test_the_counters_text_gives_each_rows_numbers():
    sink, dev, clock, logs = started(script={("set", ROW_ID["R2"]): "fail"})
    for v in (1.0, 2.0, 3.0):
        sink.offer(SPEED, v)
    sink.offer(SPEED_KMH, 45.0)
    sink.offer(GEARP, 10)
    sink.tick()
    lines = sink.close().splitlines()
    assert lines[0].endswith("written 1, coalesced 2, failed 0, out of range 0"), lines[0]
    assert lines[1].endswith("written 0, coalesced 0, failed 1, out of range 0"), lines[1]
    assert lines[3].endswith("written 0, coalesced 0, failed 0, out of range 1"), lines[3]


# a tty that echoes the sent line (it ends in the tick's marker) does not end the tick early
def echoing(dev):
    real_open = dev.open_shell

    def open_shell():
        sh = real_open()
        real_send = sh.send

        def send(line):
            n = len(sh.out)
            real_send(line)
            sh.out.insert(n, line[:-1])
        sh.send = send
        return sh
    dev.open_shell = open_shell


def test_a_shell_that_echoes_each_line_still_waits_for_the_marker_on_its_own_line():
    sink, dev, clock, logs = make()
    echoing(dev)
    sink.start()
    assert sink.connected and sink.unsupported == set()
    offer(sink)
    sink.tick()
    assert all((sink.counts[n].written, sink.counts[n].failed) == (1, 0) for n in ORDER)
    assert sink.connected and len(dev.shells) == 1


# rows whose send never reached the shell are counted failed, not written
def test_rows_whose_send_failed_are_counted_failed():
    sink, dev, clock, logs = started()
    offer(sink)
    sink.tick()
    dev.shells[0].send = raising(BrokenPipeError("pipe"))
    clock.advance(vc.SPACING_S)
    sink.offer(SPEED, 3.0)
    sink.offer(GEARP, 2)
    sink.tick()
    assert [(sink.counts[n].written, sink.counts[n].failed) for n in ("R5", "R1")] == [(1, 1), (1, 1)]
    assert all((sink.counts[n].written, sink.counts[n].failed) == (1, 0) for n in ("R4", "R2", "R3", "R6"))


# the held-back count starts again after each line it is said in
def test_the_held_back_count_starts_again_after_each_line():
    sink, dev, clock, logs = started(script={("set", ROW_ID["R1"]): "fail"})
    v = 1.0
    for _round in range(2):
        for _ in range(3):
            sink.offer(SPEED, v)
            v += 1.0
            sink.tick()
        clock.advance(vc.FAIL_LOG_S)
    sink.offer(SPEED, v)
    sink.tick()
    r1 = [x for x in logs if x.startswith("R1 ") and "--set" in x]
    assert [x.endswith("(2 like it held back)") for x in r1] == [False, True, True], r1


# a new reconnect step is logged at once, not hidden by the last one
def test_a_new_reconnect_step_is_logged_at_once():
    sink, dev, clock, logs = started()
    offer(sink)
    sink.tick()
    lost_shell(dev)
    sink.tick()
    dev.state = "offline"
    clock.advance(vc.RECONNECT_S)
    sink.tick()
    dev.state = "device"
    dev.root_ok = False
    clock.advance(vc.RECONNECT_S)
    sink.tick()
    steps = [x for x in logs if x.startswith("reconnect: ")]
    assert len(steps) == 2 and "no device" in steps[0] and "root refused" in steps[1], steps


# unexpected output in two places is logged in each
def test_unexpected_output_in_two_places_is_logged_in_each():
    sink, dev, clock, logs = started(script={("set", ROW_ID["R2"]): "garbage"})
    dev.prefix = ["a stray line"]
    offer(sink)
    sink.tick()
    assert [x for x in logs if x.startswith("tick: unexpected")], logs
    assert [x for x in logs if x.startswith("R2: unexpected")], logs


# DEL is not printable
def test_del_is_logged_as_a_question_mark():
    sink, dev, clock, logs = started()
    dev.prefix = ["a\x7fb"]
    offer(sink)
    sink.tick()
    assert "tick: unexpected output: a?b" in logs, logs


# --- the sink: a VHAL that restarts while the shell lives, and the end of the input -------------------------------------

def run_for(sink, clock, seconds, values=None):
    """Tick for `seconds`, `values` offered at each tick."""
    end = clock.t + seconds
    while clock.t < end:
        offer(sink, values or {})
        sink.maybe_tick()
        clock.advance(vc.TICK_S)


@pytest.mark.parametrize("gone_first", [False, True])
def test_a_restarted_vhal_behind_a_living_shell_gets_every_row_again(gone_first):
    sink, dev, clock, logs = started()
    offer(sink)
    sink.maybe_tick()
    assert dev.pid_asks == 1 and len(last_sets(dev)) == 6
    n = len(dev.lines)
    dev.vhal_pid = None if gone_first else 977          # its rows are at the defaults; no value changes from here on
    if gone_first:
        dev.services_list = ["  activity"]
        run_for(sink, clock, vc.VHAL_CHECK_S + 1.0, DRIVE)
        assert not sink.connected and len(dev.lines) == n
        dev.vhal_pid, dev.services_list = 977, ["  " + SERVICE]
    run_for(sink, clock, vc.VHAL_CHECK_S + 2 * vc.RECONNECT_S, DRIVE)
    got = [len(sets(x)) for x in dev.lines[n:]]
    assert got[0] == 6 and set(got[1:]) <= {1}, logs   # and again for AGAIN_S, one row a tick
    assert any(("gone" if gone_first else "has restarted") in x for x in logs), logs


def test_an_unchanged_process_id_is_asked_at_its_rate_and_changes_nothing():
    sink, dev, clock, logs = started()
    offer(sink)
    run_for(sink, clock, 4 * vc.VHAL_CHECK_S)
    assert 4 <= dev.pid_asks <= 5 and len(dev.shells) == 1 and len([x for x in dev.lines if "--set" in x]) == 1


def test_an_image_that_gives_no_process_id_is_named_and_the_sink_goes_on():
    sink, dev, clock, logs = started(vhal_pid=None)
    offer(sink)
    run_for(sink, clock, 3 * vc.VHAL_CHECK_S)
    assert len(dev.shells) == 1 and len(last_sets(dev)) == 6
    assert any("process id was not given" in x for x in logs), logs


def test_the_finish_waits_for_the_reconnect_and_writes_the_last_values():
    sink, dev, clock, logs = started()
    offer(sink)
    assert sink.finish() and sink.settled
    lost_shell(dev)
    sink.offer(STEER, 5.0)
    assert sink.finish(), logs
    assert len(dev.shells) == 2 and sink.settled
    assert (ROW_ID["R3"], "-f", "-5") in last_sets(dev) and len(last_sets(dev)) == 2   # its speed and gear are over


def test_the_finish_sees_a_vhal_that_restarted_just_before_the_end():
    sink, dev, clock, _logs = started()
    offer(sink)
    sink.maybe_tick()
    dev.vhal_pid = 977
    assert sink.finish() and len(dev.shells) == 2 and len(last_sets(dev)) == 2


def test_the_finish_gives_up_after_finish_s_and_says_so():
    sink, dev, clock, logs = started()
    offer(sink)
    sink.maybe_tick()
    lost_shell(dev)
    dev.state = "offline"
    sink.offer(SPEED, 0.0)
    t0 = clock.t
    assert not sink.finish()
    assert vc.FINISH_S <= clock.t - t0 <= vc.FINISH_S + 1.0
    assert any("the last values are not all written: no link" in x for x in logs), logs
    assert "not all written" in sink.source_lost()


def test_the_finish_names_a_row_the_vhal_does_not_take_and_does_not_wait():
    sink, dev, clock, logs = started(script={("set", ROW_ID["R6"]): "fail"})
    offer(sink)
    t0 = clock.t
    assert not sink.finish() and clock.t - t0 < 1.0
    assert any(x.endswith("the last values are not all written: R6") for x in logs), logs


@pytest.mark.parametrize("gap", [0.0, 0.05, 0.1, 0.15, 0.19, 0.25])
@pytest.mark.parametrize("name, path, last", [("R1", SPEED, 3.0), ("R3", STEER, -7.0)])
def test_the_finish_writes_a_last_value_that_waits_for_its_spacing(name, path, last, gap):
    sink, dev, clock, logs = started()
    offer(sink)
    sink.tick()
    clock.advance(gap)
    sink.offer(path, last)
    t0 = clock.t
    assert sink.finish() and sink.settled, logs
    want = vm.format_float(vm.convert(vm.ROW_BY_NAME[name], last))
    assert last_sets(dev) == [(ROW_ID[name], "-f", want)] and clock.t - t0 <= vc.SPACING_S + 2 * vc.TICK_S


@pytest.mark.parametrize("how", ["the adb is dead", "the wait never ends"])
def test_the_finish_never_waits_for_ever_for_a_value_that_waits(how):
    sink, dev, clock, logs = started()
    offer(sink)
    sink.tick()
    sink.offer(STEER, 1.0)
    if how == "the adb is dead":
        dev.shells[0].ended, dev.state = True, "offline"
    else:
        sink._next_set["R3"] = math.inf
    t0 = clock.t
    assert not sink.finish() and clock.t - t0 <= vc.FINISH_S + 2 * vc.ACK_TIMEOUT_S
    assert logs[-1] == "the last values are not all written: " + ("no link to the VHAL" if how == "the adb is dead" else "R3")


def test_a_stop_ends_the_finish():
    sink, dev, clock, _logs = started()
    offer(sink)
    sink.maybe_tick()
    lost_shell(dev)
    dev.state = "offline"
    t0 = clock.t
    assert not sink.finish(lambda: True) and clock.t - t0 < 1.0
