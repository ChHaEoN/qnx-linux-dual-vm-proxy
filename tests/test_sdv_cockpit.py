"""The cockpit agent's read side, its ledger and its report file (sdv/aaos/cockpit_table.py, cockpit_agent.py; the
specification is in the project's design notes).

What is tested, and how:

- The table: each property's id and allowed codes equal to the AVD's configArrays, copied below (AVD_CONFIG, read with
  `cmd car_service get-carpropertyconfig` on the AAOS emulator image); the table's keys and sets equal to the units
  service script's (sdv/aaos/device/car_units_persist.sh, its KEYS and its `canon` case, read from the repo file); the
  direction of each row (speed display units and the rear-row temperatures report only); no bridge row and no other
  property in it; the temperature grid, 17.5 to 32.5 in 0.5 steps (the Pi 5's), never rounded.
- The --get parse: the AVD's float reply verbatim (AVD_TEMP_LINES, the VHAL debug `--get 0x15600503`, one line per
  area); int and boolean replies built in the same shape (each labelled constructed); the area picked by the line's
  `areaId:` field whatever the line order; a reply for another property, a status other than AVAILABLE, a value of the
  wrong kind, two lines of one area, or a code outside the allowed set never taken.
- The agent on a fake adb (FakeDevice, FakeShell answering each command of the line it is sent from a fake VHAL) and a
  fake clock, with a temp directory for the ledger and the report: rule 1 (a value that differs from the ledger's last
  reported value is a local change and gets that property's next local sequence number; one that does not, none);
  the gate (nothing taken before `vendor.sdv.units_restored` is 1, or with no boot_id, or after a new boot_id until the
  marker is 1 in that boot); a restart (a new agent on the same ledger: the differences from the ledger's last reported
  values are local changes, numbered on from the ledger; a first run logged); a lost link (adb or the shell gone, or no
  `--get` giving a value line: the ledger unchanged, the report's `cockpit_link` down, the values kept; on return the
  VHAL read first); the ledger and the report written temp-then-rename (fsync before each rename, a link at the temp
  name not followed), the report only when its bytes differ from the file's; a failed ledger rename repeating the change
  with the same number; a corrupt or unreadable ledger refusing the start; a clean stop writing the link down; the CLI's
  loop and `--once` (its exit code, a failed write logged); the serial and the value mark by the board form.
- Read only: no line the agent sends, and no adb call it makes, holds a set verb.
- The serial file: `--serial-file` read once, the run equal to `--serial`'s but for the words that stand for the
  address; both or neither, and each fault of the file, refused with no address in the text; through orin-adb on a stub
  docker, no logged line holds the address and only `adb connect` has it on its argv.
- The package: the modules import the standard library and sdv/aaos only; the files are LF only; the README's section
  stands after the units service's and before the last heading and says once what it does not show.

Nothing here is a result: every value is the AVD's read, a design value of sdv/aaos or a hand case. Nothing runs adb,
starts an emulator or opens a socket.

What this does NOT show: anything on the board or the AVD (the seven unit properties' `--get` replies were not read on
the AVD; the int and boolean lines are constructed), the shadow, the connector, any apply or downlink, any timing.
"""
from __future__ import annotations

import ast
import dataclasses
import io
import json
import os
import re
import stat
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
AAOS = REPO / "sdv" / "aaos"
VP_SCRIPT = AAOS / "device" / "car_units_persist.sh"

_saved = sys.dont_write_bytecode
sys.dont_write_bytecode = True
if str(AAOS) not in sys.path:
    sys.path.insert(0, str(AAOS))
import cockpit_table as ct  # noqa: E402
import cockpit_agent as ca  # noqa: E402
import vhal_core as vc  # noqa: E402
import vhal_form as vf  # noqa: E402
import vhal_sink as vs  # noqa: E402

sys.dont_write_bytecode = _saved

TEMP = 0x15600503
SERIAL = "192.0.2.10:5555"     # RFC 5737 documentation address
BOOT_A = "0f0e0d0c-0b0a-4908-8706-050403020100"     # made-up boot ids
BOOT_B = "11111111-2222-4333-8444-555555555555"

# The AVD's configArrays, copied from a read (`cmd car_service get-carpropertyconfig <id>` on the AAOS emulator image,
# Android 15 userdebug), for the enum properties. The boolean property's configArray is empty. The temperature's entry
# is the Pi 5's, not the emulator's: PI5_TEMP_CONFIG below.
AVD_CONFIG: Dict[int, List[int]] = {
    0x1140050e: [49, 48],
    0x11400600: [35, 36],
    0x11400601: [65, 66],
    0x11400602: [112, 113, 114],
    0x11400603: [96, 100, 101],
    0x11200604: [],
    0x11400605: [1, 144, 145],
    0x15600503: [175, 325, 5, 600, 900, 10],
}
# The Pi 5's HVAC_TEMPERATURE_SET configArray (the product's VHAL, impl/current's DefaultProperties.json as built; not
# read on the board): [min, max, step] in tenths of a degree Celsius, then the same in Fahrenheit. Held here as its own
# constant, so the table's test does not follow the table. The boot value is 18.5. The Android 15 emulator's is [160,
# 280, 5, 608, 824, 9] (16.0 to 28.0, boot value 17.0), which the table does not take.
PI5_TEMP_CONFIG: List[int] = [175, 325, 5, 600, 900, 10]
PI5_BOOT_TEMP = 18.5
EMULATOR_TEMP_CONFIG: List[int] = [160, 280, 5, 608, 824, 9]
AVD_TEMP_AREAS = (0x1, 0x4, 0x10, 0x40, 0x20)
BOOL_ID = 0x11200604
SPEED_ID = 0x11400605

# The AVD's reply to the VHAL debug `--get 0x15600503`, verbatim: one line per area, areaId decimal.
AVD_TEMP_LINES = [
    "1-0: VehiclePropValue{timestamp: 4724089900, areaId: 1, prop: 358614275, status: AVAILABLE, value: RawPropValues{int32Values: [], floatValues: [17.000000], int64Values: [], byteValues: [], stringValue: }}",  # noqa: E501
    "1-1: VehiclePropValue{timestamp: 4724254400, areaId: 4, prop: 358614275, status: AVAILABLE, value: RawPropValues{int32Values: [], floatValues: [17.000000], int64Values: [], byteValues: [], stringValue: }}",  # noqa: E501
    "1-2: VehiclePropValue{timestamp: 4724268900, areaId: 16, prop: 358614275, status: AVAILABLE, value: RawPropValues{int32Values: [], floatValues: [17.000000], int64Values: [], byteValues: [], stringValue: }}",  # noqa: E501
    "1-3: VehiclePropValue{timestamp: 4724277500, areaId: 64, prop: 358614275, status: AVAILABLE, value: RawPropValues{int32Values: [], floatValues: [17.000000], int64Values: [], byteValues: [], stringValue: }}",  # noqa: E501
    "1-4: VehiclePropValue{timestamp: 4724285000, areaId: 32, prop: 358614275, status: AVAILABLE, value: RawPropValues{int32Values: [], floatValues: [17.000000], int64Values: [], byteValues: [], stringValue: }}",  # noqa: E501
]

# The AVD's values at the read (its defaults, not a design choice); the temperatures are the Pi 5's boot value.
AVD_VALUES: Dict[str, object] = {
    "0x1140050e": 49, "0x11400600": 36, "0x11400601": 66, "0x11400602": 113, "0x11400603": 101,
    "0x11200604": True, "0x11400605": 144,
    "0x15600503:0x1": 18.5, "0x15600503:0x4": 18.5, "0x15600503:0x10": 18.5, "0x15600503:0x20": 18.5,
    "0x15600503:0x40": 18.5,
}


def int_line(prop_id: int, value: int, area: int = 0, n: int = 0, status: str = "AVAILABLE") -> str:
    """CONSTRUCTED: an INT32 (or BOOLEAN) --get line in the AVD's float line's shape; not read on the AVD."""
    return ("1-%d: VehiclePropValue{timestamp: 4724089900, areaId: %d, prop: %d, status: %s, value: RawPropValues{"
            "int32Values: [%d], floatValues: [], int64Values: [], byteValues: [], stringValue: }}"
            % (n, area, prop_id, status, value))


def float_line(prop_id: int, value: float, area: int, n: int = 0, status: str = "AVAILABLE") -> str:
    """CONSTRUCTED: a FLOAT --get line in the AVD's shape, for a value the AVD was not read holding."""
    return ("1-%d: VehiclePropValue{timestamp: 4724089900, areaId: %d, prop: %d, status: %s, value: RawPropValues{"
            "int32Values: [], floatValues: [%.6f], int64Values: [], byteValues: [], stringValue: }}"
            % (n, area, prop_id, status, value))


# CONSTRUCTED: the Pi 5's reply, the boot value in each area (the emulator's lines above hold 17.0, off the table).
PI5_TEMP_LINES = [float_line(TEMP, PI5_BOOT_TEMP, a, n) for n, a in enumerate(AVD_TEMP_AREAS)]


# --- the fakes -------------------------------------------------------------------------------------------------------

class FakeVhal:
    """The Pi 5 as the agent sees it: the VHAL's values by key, the boot id and the restored marker."""

    def __init__(self) -> None:
        self.values: Dict[str, object] = dict(AVD_VALUES)
        self.boot_id: Optional[str] = BOOT_A
        self.marker: str = "1"
        self.raw: Dict[int, List[str]] = {}      # a prop's reply lines in place of the built ones
        self.area_order = list(AVD_TEMP_AREAS)

    def get_lines(self, prop_id: int) -> List[str]:
        if prop_id in self.raw:
            return list(self.raw[prop_id])
        if prop_id == TEMP:
            temps = [self.values["0x15600503:0x%x" % a] for a in self.area_order]
            return [float_line(TEMP, float(t), a, n) for n, (a, t) in enumerate(zip(self.area_order, temps))]  # type: ignore[arg-type]
        v = self.values["0x%08x" % prop_id]
        return [int_line(prop_id, int(v))]   # type: ignore[call-overload]


BOOTED = 5000.0       # the fake device's time since its boot, ahead of the fake clock


def ran(line: str, now: float) -> List[str]:
    """The commands of one line that a shell runs at `now`: the agent's guard around its set taken as the shell takes it."""
    out: List[str] = []
    runs = True
    for part in line[:-1].split("; "):
        test = re.fullmatch(r"if \[ \$\{t%\.\*\}\$\{t#\*\.\} -lt ([0-9]+) \]", part)
        if test:
            assert out.pop() == "read -r t x < /proc/uptime"
            runs = int((now + BOOTED) * 100) < int(test.group(1))
        elif part == "fi":
            runs = True
        elif part.startswith(("then ", "else ")):
            if runs is part.startswith("then "):
                out.append(part[5:])
        else:
            out.append(part)
    return out


class FakeShell:
    def __init__(self, vhal: FakeVhal, dev: "FakeDevice") -> None:
        self.vhal = vhal
        self.dev = dev
        self.out: List[str] = []
        self.closed = False
        self.hang = False          # answer nothing
        self.end_after: Optional[int] = None   # raise ShellEnded after this many lines read
        self.silent_after: Optional[int] = None   # answer nothing more after this many lines read

    def send(self, line: str) -> None:
        if self.closed:
            raise vc.ShellEnded()
        self.dev.sent.append(line)
        assert line.endswith("\n") and line.count("\n") == 1
        if self.hang:
            return
        for part in line[:-1].split("; "):
            if part == "echo":
                self.out.append("")
            elif part.startswith("echo "):
                self.out.append(part[5:])
            elif part == "cat /proc/sys/kernel/random/boot_id":
                if self.vhal.boot_id is not None:
                    self.out.append(self.vhal.boot_id)
                else:
                    self.out.append("cat: /proc/sys/kernel/random/boot_id: No such file or directory")
            elif part == "cat /proc/uptime":
                if not self.dev.no_uptime:
                    self.out.append("%.2f 1.00" % (self.dev.clock.t + BOOTED))
            elif part == "getprop vendor.sdv.units_restored":
                self.out.extend(self.vhal.marker.split("\n"))
            elif part.startswith("dumpsys android.hardware.automotive.vehicle.IVehicle/default --get "):
                self.out.extend(self.vhal.get_lines(int(part.split()[-1], 16)))
            else:
                self.out.append("unknown command: " + part)

    def readline(self, timeout: float) -> Optional[str]:
        if self.closed:
            raise vc.ShellEnded()
        if self.end_after is not None:
            if self.end_after <= 0:
                raise vc.ShellEnded()
            self.end_after -= 1
        if self.silent_after is not None:
            if self.silent_after <= 0:
                self.dev.clock.t += timeout
                return None
            self.silent_after -= 1
        if not self.out:
            self.dev.clock.t += timeout
            return None
        return self.out.pop(0)

    def close(self) -> None:
        self.closed = True


class FakeClock:
    def __init__(self) -> None:
        self.t = 1000.0

    def monotonic(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.t += seconds


class FakeDevice:
    def __init__(self, vhal: Optional[FakeVhal] = None, clock: Optional[FakeClock] = None, serial: str = SERIAL) -> None:
        self.serial = serial
        self.adb_path = "adb"
        self.vhal = vhal or FakeVhal()
        self.clock = clock or FakeClock()
        self.calls: List[str] = []
        self.sent: List[str] = []
        self.no_uptime = False
        self.fail: set = set()
        self.raise_in: set = set()
        self.shells: List[FakeShell] = []

    def _c(self, name: str) -> None:
        self.calls.append(name)
        if name in self.raise_in:
            raise OSError("adb gone")

    def tool_present(self) -> bool:
        self._c("tool_present")
        return "tool_present" not in self.fail

    def connect(self) -> bool:
        self._c("connect")
        return "connect" not in self.fail

    def get_state(self) -> str:
        self._c("get_state")
        return "offline" if "get_state" in self.fail else "device"

    def root(self) -> bool:
        self._c("root")
        return "root" not in self.fail

    def boot_completed(self) -> bool:
        self._c("boot_completed")
        return "boot_completed" not in self.fail

    def services(self) -> List[str]:
        self._c("services")
        return [] if "services" in self.fail else ["  android.hardware.automotive.vehicle.IVehicle/default"]

    def open_shell(self) -> FakeShell:
        self._c("open_shell")
        sh = FakeShell(self.vhal, self)
        self.shells.append(sh)
        return sh


def make(tmp_path: Path, dev: Optional[FakeDevice] = None) -> Tuple["ca.Agent", FakeDevice, List[str]]:
    dev = dev or FakeDevice()
    logs: List[str] = []
    state = tmp_path / "state"
    report = tmp_path / "report"
    state.mkdir(exist_ok=True)
    report.mkdir(exist_ok=True)
    agent = ca.Agent(dev, dev.clock, logs.append, state_dir=state, report_dir=report)
    return agent, dev, logs


def report_of(tmp_path: Path) -> Dict[str, object]:
    return json.loads((tmp_path / "report" / ca.REPORT_FILE).read_text(encoding="ascii"))


def ledger_of(tmp_path: Path) -> Dict[str, object]:
    return json.loads((tmp_path / "state" / ca.LEDGER_FILE).read_text(encoding="ascii"))


def seqs(tmp_path: Path) -> Dict[str, int]:
    props = ledger_of(tmp_path)["props"]
    assert isinstance(props, dict)
    return {k: e["seq"] for k, e in props.items()}


# --- the table -------------------------------------------------------------------------------------------------------

def test_the_table_holds_each_property_once_with_the_avds_codes() -> None:
    ids = []
    for e in ct.ENTRIES:
        if e.prop_id not in ids:
            ids.append(e.prop_id)
    assert sorted(ids) == sorted(AVD_CONFIG)
    assert sorted(ct.PROP_IDS) == sorted(AVD_CONFIG) and len(ct.PROP_IDS) == len(set(ct.PROP_IDS))
    for e in ct.ENTRIES:
        if e.prop_id == TEMP:
            assert e.kind == "temp" and e.allowed == ()
        elif e.prop_id == BOOL_ID:
            assert e.kind == "bool" and e.allowed == () and AVD_CONFIG[BOOL_ID] == []
        else:
            assert e.kind == "enum" and e.area == 0
            assert set(e.allowed) == set(AVD_CONFIG[e.prop_id]) and len(e.allowed) == len(AVD_CONFIG[e.prop_id])


def test_the_temperature_grid_is_the_pi5s_config_array() -> None:
    assert PI5_TEMP_CONFIG[:3] == [175, 325, 5] and ct.TEMP_GRID == tuple(PI5_TEMP_CONFIG[:3])
    assert ct.TEMP_GRID != tuple(EMULATOR_TEMP_CONFIG[:3]) and AVD_CONFIG[TEMP] == PI5_TEMP_CONFIG
    temps = [e for e in ct.ENTRIES if e.prop_id == TEMP]
    assert sorted(e.area for e in temps) == sorted(AVD_TEMP_AREAS)


def test_the_keys_and_the_directions() -> None:
    assert [e.key for e in ct.ENTRIES] == list(ct.BY_KEY)
    assert set(ct.BY_KEY) == set(AVD_VALUES)
    settable = {e.key for e in ct.ENTRIES if e.settable}
    assert settable == {"0x1140050e", "0x11400600", "0x11400601", "0x11400602", "0x11400603", "0x11200604",
                        "0x15600503:0x1", "0x15600503:0x4"}
    report_only = {e.key for e in ct.ENTRIES if not e.settable}
    assert report_only == {"0x11400605", "0x15600503:0x10", "0x15600503:0x20", "0x15600503:0x40"}
    assert ct.key_of(TEMP, 0x10) == "0x15600503:0x10" and ct.key_of(SPEED_ID, 0) == "0x11400605"


def test_no_bridge_row_and_no_excluded_property_is_in_the_table() -> None:
    import vhal_map as vm
    ids = {e.prop_id for e in ct.ENTRIES}
    assert not ids & {r.prop_id for r in vm.ROWS}
    assert not ids & set(vm.NOT_WRITTEN.values())
    # HVAC_ELECTRIC_DEFROSTER_ON (visibility) is excluded by rule
    assert 0x13200507 not in ids


def _vp_sets() -> Tuple[List[str], Dict[str, List[str]], List[str]]:
    text = VP_SCRIPT.read_text(encoding="utf-8")
    keys = re.search(r"^KEYS='([^']*)'$", text, re.M)
    assert keys
    body = text[text.index("canon() {"):]
    body = body[:body.index("\n}\n")]
    enums = {m.group(1): m.group(2).split() for m in re.finditer(r'^\s*(0x[0-9a-f]+)\) one_of "\$2" ([^;]+?) ;;$', body,
                                                               re.M)}
    grid = re.search(r'^\s*([0-9a-fx:|]+)\) grid "\$2" ;;$', body, re.M)
    assert grid
    return keys.group(1).split(), enums, grid.group(1).split("|")


def test_the_table_equals_vp_scripts_sets() -> None:
    keys, enums, grid = _vp_sets()
    rear = {"0x15600503:0x10", "0x15600503:0x20", "0x15600503:0x40"}
    assert set(keys) == set(ct.BY_KEY) - rear
    for e in ct.ENTRIES:
        if e.kind == "enum":
            assert sorted(int(x) for x in enums[e.key]) == sorted(e.allowed), e.key
        elif e.kind == "bool":
            assert sorted(enums[e.key]) == ["false", "true"]
    assert set(enums) == {e.key for e in ct.ENTRIES if e.kind in ("enum", "bool")}
    assert set(grid) == {e.key for e in ct.ENTRIES if e.kind == "temp" and e.settable}


@pytest.mark.parametrize("value,ok", [
    (17.5, True), (18.0, True), (18.5, True), (21.5, True), (28.5, True), (32.0, True), (32.5, True),
    (17.0, False), (16.0, False), (16.5, False), (33.0, False), (32.75, False), (33.5, False),
    (17.25, False), (17.4, False), (0.0, False), (float("nan"), False), (float("inf"), False), (-17.5, False),
])
def test_the_temperature_grid_never_rounds(value: float, ok: bool) -> None:
    assert ct.temp_on_grid(value) is ok


def test_the_allowlist_check_by_kind() -> None:
    fuel = ct.BY_KEY["0x11400601"]
    assert ct.allowed_value(fuel, 65) and ct.allowed_value(fuel, 66)
    assert not ct.allowed_value(fuel, 67)       # no 0x43 on the AVD
    assert not ct.allowed_value(fuel, True)     # a bool is not a code
    assert not ct.allowed_value(fuel, 65.0)
    speed = ct.BY_KEY["0x11400605"]
    assert not ct.allowed_value(speed, 3)       # no 0x03 on the AVD
    tire = ct.BY_KEY["0x11400602"]
    assert not ct.allowed_value(tire, 115)      # no 0x73 on the AVD
    b = ct.BY_KEY["0x11200604"]
    assert ct.allowed_value(b, True) and ct.allowed_value(b, False) and not ct.allowed_value(b, 1)
    t = ct.BY_KEY["0x15600503:0x1"]
    assert ct.allowed_value(t, 21.5) and not ct.allowed_value(t, 21) and not ct.allowed_value(t, 21.4)


@pytest.mark.parametrize("prop_id,code", [(p, c) for p, codes in AVD_CONFIG.items() if p not in (TEMP, BOOL_ID)
                                          for c in codes])
def test_every_avd_code_is_taken(prop_id: int, code: int) -> None:
    got, problems = ca.parse_get([int_line(prop_id, code)], prop_id)
    assert got == {"0x%08x" % prop_id: code} and problems == []


@pytest.mark.parametrize("prop_id,code", [(0x1140050e, 50), (0x11400600, 34), (0x11400601, 67), (0x11400602, 115),
                                          (0x11400603, 101 + 1), (0x11400605, 3), (0x11400605, 0), (0x11400600, -1)])
def test_a_code_outside_the_avds_set_is_never_taken(prop_id: int, code: int) -> None:
    got, problems = ca.parse_get([int_line(prop_id, code)], prop_id)
    assert got == {} and len(problems) == 1


# --- the --get parse -------------------------------------------------------------------------------------------------

def test_the_pi5s_temperature_reply_gives_every_area() -> None:
    lines = [float_line(TEMP, PI5_BOOT_TEMP, a, n) for n, a in enumerate(AVD_TEMP_AREAS)]   # constructed, not read
    got, problems = ca.parse_get(lines, TEMP)
    assert problems == []
    assert got == {"0x15600503:0x%x" % a: 18.5 for a in AVD_TEMP_AREAS}
    assert all(type(v) is float for v in got.values())


def test_the_emulators_boot_temperature_is_off_the_table_and_is_not_taken() -> None:
    """The accepted loss: the Android 15 emulator's 17.0 is below the Pi 5's 17.5, so its reply, read verbatim, gives
    no value and one problem per area."""
    got, problems = ca.parse_get(AVD_TEMP_LINES, TEMP)
    assert got == {} and len(problems) == len(AVD_TEMP_AREAS)
    assert all(p.endswith("17.0 is outside its allowed set") for p in problems)
    lines = [s.replace("[17.000000]", "[18.500000]") for s in AVD_TEMP_LINES]   # the read shape, a value on the table
    assert ca.parse_get(lines, TEMP) == ({"0x15600503:0x%x" % a: 18.5 for a in AVD_TEMP_AREAS}, [])


def test_the_area_is_picked_by_its_areaid_field_not_the_line_order() -> None:
    vals = {0x40: 20.5, 0x4: 22.0, 0x20: 19.0, 0x1: 21.5, 0x10: 17.5}
    lines = [float_line(TEMP, v, a, n) for n, (a, v) in enumerate(vals.items())]
    got, problems = ca.parse_get(lines, TEMP)
    assert problems == []
    assert got == {"0x15600503:0x%x" % a: v for a, v in vals.items()}


def test_an_area_outside_the_table_is_ignored_and_a_doubled_area_is_not_taken() -> None:
    lines = PI5_TEMP_LINES + [float_line(TEMP, 20.0, 2, 5)]
    got, _ = ca.parse_get(lines, TEMP)
    assert set(got) == {"0x15600503:0x%x" % a for a in AVD_TEMP_AREAS}
    lines = PI5_TEMP_LINES + [float_line(TEMP, 20.0, 4, 5)]
    got, problems = ca.parse_get(lines, TEMP)
    assert "0x15600503:0x4" not in got and "0x15600503:0x1" in got and problems


def test_a_temperature_off_the_grid_is_not_taken() -> None:
    lines = [float_line(TEMP, 21.25, 1, 0), float_line(TEMP, 33.0, 4, 1)]
    got, problems = ca.parse_get(lines, TEMP)
    assert got == {} and len(problems) == 2


def test_the_boolean_reply() -> None:
    assert ca.parse_get([int_line(BOOL_ID, 1)], BOOL_ID)[0] == {"0x11200604": True}
    assert ca.parse_get([int_line(BOOL_ID, 0)], BOOL_ID)[0] == {"0x11200604": False}
    got, problems = ca.parse_get([int_line(BOOL_ID, 2)], BOOL_ID)
    assert got == {} and problems


@pytest.mark.parametrize("lines", [
    [int_line(0x11400601, 65).replace("prop: %d" % 0x11400601, "prop: %d" % 0x11400600)],    # another property
    [int_line(0x11400601, 65, status="UNAVAILABLE")],
    [int_line(0x11400601, 65, area=1)],                                                       # a global at area 1
    [int_line(0x11400601, 65).replace("floatValues: []", "floatValues: [65.000000]")],       # two kinds
    [int_line(0x11400601, 65).replace("int32Values: [65]", "int32Values: [65, 66]")],        # two values
    [int_line(0x11400601, 65).replace("int64Values: []", "int64Values: [1]")],
    [int_line(0x11400601, 65), int_line(0x11400601, 66, n=1)],                               # two lines, one area
    [int_line(0x11400601, 65)[:-1]],                                                         # no closing brace
    [int_line(0x11400601, 65) + " extra"],                                                    # text after the braces
    ["No property 289408513"],
    [],
])
def test_a_reply_not_of_the_avds_shape_is_not_taken(lines: List[str]) -> None:
    got, _ = ca.parse_get(lines, 0x11400601)
    assert got == {}


def test_a_temperature_line_with_ints_or_trailing_text_is_not_taken() -> None:
    base = float_line(TEMP, 18.5, 1)
    assert ca.parse_get([base.replace("int32Values: []", "int32Values: [1]")], TEMP)[0] == {}
    assert ca.parse_get([base + " extra"], TEMP)[0] == {}
    assert ca.parse_get([base], TEMP)[0] == {"0x15600503:0x1": 18.5}


def test_a_float_on_a_unit_property_or_an_int_on_the_temperature_is_not_taken() -> None:
    assert ca.parse_get([float_line(0x11400601, 65.0, 0)], 0x11400601)[0] == {}
    assert ca.parse_get([int_line(TEMP, 17, 1)], TEMP)[0] == {}


BIG = "1" * 5000      # more digits than Python converts to an int by default


@pytest.mark.parametrize("old,new", [
    ("int32Values: [65]", "int32Values: [%s]" % BIG),
    ("areaId: 0", "areaId: %s" % BIG),
    ("prop: %d" % 0x11400601, "prop: %s" % BIG),
    ("timestamp: 4724089900", "timestamp: %s" % BIG),
], ids=["int32Values", "areaId", "prop", "timestamp"])
def test_a_field_of_too_many_digits_is_not_of_the_shape(old: str, new: str) -> None:
    got, problems = ca.parse_get([int_line(0x11400601, 65).replace(old, new)], 0x11400601)
    assert got == {} and len(problems) == 1


def test_the_parser_reads_the_board_forms_value_mark_and_refuses_another(tmp_path: Path) -> None:
    board = vf.form_named("board")
    assert ca.VALUE_MARK == board.get_value_mark
    assert ca.GET_LINE_RE.pattern.startswith(re.escape(board.get_value_mark))
    other = dataclasses.replace(board, get_value_mark="Value{")
    dev = FakeDevice()
    with pytest.raises(ca.Refused):
        ca.Agent(dev, dev.clock, print, state_dir=tmp_path, report_dir=tmp_path, form=other)
    assert dev.calls == []


def test_same_holds_the_type() -> None:
    assert ca.same(17.0, 17.0) and ca.same(True, True) and ca.same(49, 49)
    assert not ca.same(True, 1) and not ca.same(0, False) and not ca.same(17, 17.0)


# --- the agent: rule 1, the ledger and the report ------------------------------------------------------------------

def test_the_first_poll_reports_every_value_as_a_local_change(tmp_path: Path) -> None:
    agent, dev, _ = make(tmp_path)
    agent.poll()
    rep = report_of(tmp_path)
    assert rep == dict(AVD_VALUES, cockpit_link="up")
    assert seqs(tmp_path) == {k: 1 for k in AVD_VALUES}
    led = ledger_of(tmp_path)
    assert led["boot_id"] == BOOT_A
    props = led["props"]
    assert isinstance(props, dict)
    assert {k: e["reported"] for k, e in props.items()} == AVD_VALUES


def test_the_report_holds_only_the_tables_ids_and_cockpit_link(tmp_path: Path) -> None:
    agent, dev, _ = make(tmp_path)
    agent.poll()
    assert set(report_of(tmp_path)) == set(ct.BY_KEY) | {"cockpit_link"}
    assert sorted(os.listdir(tmp_path / "report")) == [ca.REPORT_FILE]
    assert sorted(os.listdir(tmp_path / "state")) == [ca.LEDGER_FILE]


def test_an_unchanged_poll_takes_nothing_and_writes_nothing(tmp_path: Path) -> None:
    agent, dev, _ = make(tmp_path)
    agent.poll()
    n_rep, n_led = agent.reports_written, agent.ledgers_written
    dev.clock.t += ca.POLL_S
    agent.poll()
    assert (agent.reports_written, agent.ledgers_written) == (n_rep, n_led)
    assert seqs(tmp_path) == {k: 1 for k in AVD_VALUES}


def test_a_local_change_gets_the_next_sequence_number_and_is_reported(tmp_path: Path) -> None:
    agent, dev, _ = make(tmp_path)
    agent.poll()
    dev.vhal.values["0x11400600"] = 35
    dev.vhal.values["0x15600503:0x4"] = 21.5
    agent.poll()
    s = seqs(tmp_path)
    assert s["0x11400600"] == 2 and s["0x15600503:0x4"] == 2
    assert all(v == 1 for k, v in s.items() if k not in ("0x11400600", "0x15600503:0x4"))
    rep = report_of(tmp_path)
    assert rep["0x11400600"] == 35 and rep["0x15600503:0x4"] == 21.5 and rep["0x15600503:0x1"] == 18.5
    dev.vhal.values["0x11400600"] = 36
    agent.poll()
    assert seqs(tmp_path)["0x11400600"] == 3


def test_a_value_back_to_the_last_reported_is_no_change(tmp_path: Path) -> None:
    agent, dev, _ = make(tmp_path)
    agent.poll()
    dev.vhal.values["0x11200604"] = False
    agent.poll()
    assert seqs(tmp_path)["0x11200604"] == 2
    dev.vhal.values["0x11200604"] = False
    agent.poll()
    assert seqs(tmp_path)["0x11200604"] == 2
    assert report_of(tmp_path)["0x11200604"] is False


def test_a_code_outside_the_set_leaves_the_ledger_and_the_report(tmp_path: Path) -> None:
    agent, dev, logs = make(tmp_path)
    agent.poll()
    dev.vhal.values["0x11400601"] = 67          # 0x43: not in the AVD's set
    dev.vhal.values["0x11400605"] = 3           # 0x03: not in the AVD's set
    agent.poll()
    assert seqs(tmp_path) == {k: 1 for k in AVD_VALUES}
    assert report_of(tmp_path)["0x11400601"] == 66 and report_of(tmp_path)["0x11400605"] == 144
    assert any("0x11400601" in m for m in logs)


def test_an_unread_property_on_the_first_poll_is_left_out(tmp_path: Path) -> None:
    dev = FakeDevice()
    dev.vhal.raw[0x11400603] = ["No property 289408515"]
    agent, dev, _ = make(tmp_path, dev)
    agent.poll()
    assert "0x11400603" not in report_of(tmp_path)
    assert "0x11400603" not in seqs(tmp_path)


def test_the_rear_areas_are_reported_too(tmp_path: Path) -> None:
    agent, dev, _ = make(tmp_path)
    agent.poll()
    dev.vhal.values["0x15600503:0x20"] = 26.0
    agent.poll()
    assert report_of(tmp_path)["0x15600503:0x20"] == 26.0
    assert seqs(tmp_path)["0x15600503:0x20"] == 2


# --- the gate: the boot and the restored marker ----------------------------------------------------------------------

@pytest.mark.parametrize("marker", ["", "0", "true", " 1x", " 1", "1 ", "error\n1", "1\n1"])
def test_nothing_is_taken_before_the_marker_is_1(tmp_path: Path, marker: str) -> None:
    dev = FakeDevice()
    dev.vhal.marker = marker
    agent, dev, _ = make(tmp_path, dev)
    agent.poll()
    assert not (tmp_path / "state" / ca.LEDGER_FILE).exists()
    assert report_of(tmp_path) == {"cockpit_link": "up"}
    dev.vhal.marker = "1"
    agent.poll()
    assert report_of(tmp_path) == dict(AVD_VALUES, cockpit_link="up")


def test_nothing_is_taken_without_a_boot_id(tmp_path: Path) -> None:
    dev = FakeDevice()
    dev.vhal.boot_id = None
    agent, dev, _ = make(tmp_path, dev)
    agent.poll()
    assert not (tmp_path / "state" / ca.LEDGER_FILE).exists()
    for bad in ("not-a-boot-id", BOOT_A + "x", BOOT_A + " extra"):
        dev.vhal.boot_id = bad
        agent.poll()
        assert not (tmp_path / "state" / ca.LEDGER_FILE).exists()


def test_a_new_boot_id_takes_nothing_until_its_marker(tmp_path: Path) -> None:
    agent, dev, _ = make(tmp_path)
    agent.poll()
    # the Pi 5 reboots: the defaults show before the units service's restore, and the marker is absent
    dev.vhal.boot_id = BOOT_B
    dev.vhal.marker = ""
    dev.vhal.values["0x1140050e"] = 48
    dev.vhal.values["0x11400600"] = 35
    for _ in range(3):
        agent.poll()
    assert seqs(tmp_path) == {k: 1 for k in AVD_VALUES}
    assert ledger_of(tmp_path)["boot_id"] == BOOT_A
    # the units service's restore: one value back, one not (a power cut before its save), then the marker
    dev.vhal.values["0x1140050e"] = 49
    dev.vhal.marker = "1"
    agent.poll()
    s = seqs(tmp_path)
    assert s["0x1140050e"] == 1 and s["0x11400600"] == 2
    assert ledger_of(tmp_path)["boot_id"] == BOOT_B
    assert report_of(tmp_path)["0x11400600"] == 35


def test_the_marker_is_read_on_every_poll(tmp_path: Path) -> None:
    agent, dev, _ = make(tmp_path)
    agent.poll()
    agent.poll()
    assert all("getprop vendor.sdv.units_restored" in ln and "cat /proc/sys/kernel/random/boot_id" in ln
               for ln in dev.sent)
    assert len(dev.sent) == 2


def test_a_new_boot_on_the_same_shell_is_gated_too(tmp_path: Path) -> None:
    """A boot_id change seen with the marker absent is gated even when the shell stayed (adb reconnected unseen)."""
    agent, dev, _ = make(tmp_path)
    agent.poll()
    dev.vhal.boot_id = BOOT_B
    dev.vhal.marker = "0"
    dev.vhal.values["0x11400602"] = 112
    agent.poll()
    assert seqs(tmp_path)["0x11400602"] == 1


def test_a_new_boot_with_no_value_changed_is_saved_in_the_ledger(tmp_path: Path) -> None:
    agent, dev, _ = make(tmp_path)
    agent.poll()
    dev.vhal.boot_id = BOOT_B
    agent.poll()
    assert ledger_of(tmp_path)["boot_id"] == BOOT_B
    assert seqs(tmp_path) == {k: 1 for k in AVD_VALUES}


def test_a_repeated_problem_is_logged_once(tmp_path: Path) -> None:
    dev = FakeDevice()
    dev.vhal.raw[0x11400601] = [int_line(0x11400601, 65, status="UNAVAILABLE")]
    agent, dev, logs = make(tmp_path, dev)
    for _ in range(3):
        agent.poll()
    assert len([m for m in logs if m.startswith("not taken: 0x11400601")]) == 1


def test_one_bad_area_does_not_stop_the_other_areas_of_its_id(tmp_path: Path) -> None:
    dev = FakeDevice()
    dev.vhal.values["0x15600503:0x4"] = 17.3          # off the 0.5 grid
    agent, dev, _ = make(tmp_path, dev)
    agent.poll()
    rep = report_of(tmp_path)
    assert "0x15600503:0x4" not in rep
    assert all(rep["0x15600503:0x%x" % a] == 18.5 for a in (0x1, 0x10, 0x20, 0x40))
    assert "0x15600503:0x4" not in seqs(tmp_path) and seqs(tmp_path)["0x15600503:0x1"] == 1


# --- the Orin's reboot -------------------------------------------------------------------------------------

def test_a_new_agent_reloads_the_ledger_and_numbers_on(tmp_path: Path) -> None:
    agent, dev, _ = make(tmp_path)
    agent.poll()
    dev.vhal.values["0x11400602"] = 112
    agent.poll()
    agent.close()
    # the Orin is down; the user changes two values in the car
    dev.vhal.values["0x11400602"] = 114
    dev.vhal.values["0x15600503:0x1"] = 22.5
    agent2, dev2, _ = make(tmp_path, FakeDevice(dev.vhal, dev.clock))
    assert agent2.ledger.props["0x11400602"] == (112, 2)
    agent2.poll()
    s = seqs(tmp_path)
    assert s["0x11400602"] == 3 and s["0x15600503:0x1"] == 2
    assert all(v == 1 for k, v in s.items() if k not in ("0x11400602", "0x15600503:0x1"))
    assert report_of(tmp_path)["0x11400602"] == 114


def test_a_new_agent_with_nothing_changed_takes_nothing(tmp_path: Path) -> None:
    agent, dev, _ = make(tmp_path)
    agent.poll()
    ino = os.stat(tmp_path / "report" / ca.REPORT_FILE).st_ino
    agent2, dev2, _ = make(tmp_path, FakeDevice(dev.vhal, dev.clock))
    agent2.poll()
    assert seqs(tmp_path) == {k: 1 for k in AVD_VALUES}
    assert agent2.ledgers_written == 0
    # the report's bytes equal the file's, read at the start: no rename
    assert agent2.reports_written == 0
    assert os.stat(tmp_path / "report" / ca.REPORT_FILE).st_ino == ino


def test_a_first_run_is_logged_and_a_lost_ledger_beside_a_report_is_named(tmp_path: Path) -> None:
    agent, dev, logs = make(tmp_path)
    assert [m for m in logs if "no ledger" in m and "a first run" in m]
    assert not [m for m in logs if "already holds values" in m]
    agent.poll()
    (tmp_path / "state" / ca.LEDGER_FILE).unlink()
    _agent2, _dev2, logs2 = make(tmp_path, FakeDevice(dev.vhal, dev.clock))
    assert [m for m in logs2 if "no ledger" in m and "already holds values" in m]


def test_each_poll_sets_the_reports_time_and_writes_again_one_that_was_taken_away(tmp_path: Path) -> None:
    agent, dev, _logs = make(tmp_path)
    agent.poll()
    report = agent.report_dir / ca.REPORT_FILE
    data, n = report.read_bytes(), agent.reports_written
    os.utime(report, (1000, 1000))
    agent.poll()
    assert report.stat().st_mtime > 1000 and (report.read_bytes(), agent.reports_written) == (data, n)
    report.unlink()
    agent.poll()
    assert (report.read_bytes(), agent.reports_written) == (data, n + 1)


@pytest.mark.parametrize("target", ["missing", "a ledger"])
def test_a_ledger_that_is_a_link_refuses_the_start(tmp_path: Path, target: str) -> None:
    """A link is no ledger, whatever it names: a dangling one would read as a first run and be replaced at the first save."""
    (tmp_path / "state").mkdir()
    there = tmp_path / "elsewhere"
    if target == "a ledger":
        there.write_text(json.dumps({"version": 1, "boot_id": None, "props": {}}), encoding="ascii")
    try:
        (tmp_path / "state" / ca.LEDGER_FILE).symlink_to(there)
    except OSError:
        pytest.skip("this account cannot make a symbolic link")
    dev = FakeDevice()
    with pytest.raises(ca.Refused, match="is a link"):
        make(tmp_path, dev)
    assert dev.calls == [] and (tmp_path / "state" / ca.LEDGER_FILE).is_symlink()


def test_an_unreadable_ledger_refuses_the_start(tmp_path: Path) -> None:
    (tmp_path / "state").mkdir()
    (tmp_path / "state" / ca.LEDGER_FILE).mkdir()       # a directory where the ledger stands
    dev = FakeDevice()
    with pytest.raises(ca.Refused):
        make(tmp_path, dev)
    assert dev.calls == []


@pytest.mark.parametrize("doc", [
    "{",
    "[]",
    json.dumps({"version": 2, "boot_id": None, "props": {}}),
    json.dumps({"version": 1, "boot_id": None}),
    json.dumps({"version": 1, "boot_id": None, "props": {}, "extra": 1}),
    json.dumps({"version": 1, "boot_id": "nope", "props": {}}),
    json.dumps({"version": 1, "boot_id": None, "props": {"0x12345678": {"reported": 1, "seq": 1}}}),
    json.dumps({"version": 1, "boot_id": None, "props": {"0x11400601": {"reported": 67, "seq": 1}}}),
    json.dumps({"version": 1, "boot_id": None, "props": {"0x11400601": {"reported": 65, "seq": 0}}}),
    json.dumps({"version": 1, "boot_id": None, "props": {"0x11400601": {"reported": 65, "seq": True}}}),
    json.dumps({"version": 1, "boot_id": None, "props": {"0x11400601": {"reported": 65}}}),
    json.dumps({"version": 1, "boot_id": None, "props": {"0x15600503:0x1": {"reported": 21.4, "seq": 1}}}),
    json.dumps({"version": 1, "boot_id": None, "props": {"0x11200604": {"reported": 1, "seq": 1}}}),
])
def test_a_corrupt_ledger_refuses_the_start(tmp_path: Path, doc: str) -> None:
    (tmp_path / "state").mkdir()
    (tmp_path / "state" / ca.LEDGER_FILE).write_text(doc, encoding="ascii")
    with pytest.raises(ca.Refused):
        make(tmp_path)


def test_a_missing_directory_or_a_local_serial_refuses_the_start(tmp_path: Path) -> None:
    dev = FakeDevice()
    with pytest.raises(ca.Refused):
        ca.Agent(dev, dev.clock, print, state_dir=tmp_path / "nope", report_dir=tmp_path)
    with pytest.raises(ca.Refused):
        ca.Agent(dev, dev.clock, print, state_dir=tmp_path, report_dir=tmp_path / "nope")
    for serial in ("emulator-5554", "localhost:5555", "board.invalid:5555", "192.0.2.10"):
        d = FakeDevice(serial=serial)
        with pytest.raises(ca.Refused):
            ca.Agent(d, d.clock, print, state_dir=tmp_path, report_dir=tmp_path)
    assert dev.calls == []


# --- the bridge down -----------------------------------------------------------------------------------------

@pytest.mark.parametrize("fail", ["connect", "get_state", "root", "boot_completed", "services"])
def test_adb_gone_reports_the_link_down_and_keeps_the_ledger(tmp_path: Path, fail: str) -> None:
    agent, dev, _ = make(tmp_path)
    agent.poll()
    before = (tmp_path / "state" / ca.LEDGER_FILE).read_bytes()
    dev.shells[-1].close()                   # the shell dies with the Pi 5
    dev.fail.add(fail)
    dev.vhal.values["0x11400600"] = 35
    agent.poll()
    assert (tmp_path / "state" / ca.LEDGER_FILE).read_bytes() == before
    assert report_of(tmp_path) == dict(AVD_VALUES, cockpit_link="down")
    agent.poll()
    assert (tmp_path / "state" / ca.LEDGER_FILE).read_bytes() == before
    assert report_of(tmp_path)["cockpit_link"] == "down"
    # on return, the VHAL first: the value changed while the link was down is a local change
    dev.fail.clear()
    agent.poll()
    assert report_of(tmp_path)["cockpit_link"] == "up" and report_of(tmp_path)["0x11400600"] == 35
    assert seqs(tmp_path)["0x11400600"] == 2


def test_an_adb_call_that_raises_is_the_link_down(tmp_path: Path) -> None:
    dev = FakeDevice()
    dev.raise_in.add("get_state")
    agent, dev, logs = make(tmp_path, dev)
    agent.poll()
    assert report_of(tmp_path) == {"cockpit_link": "down"}
    assert not (tmp_path / "state" / ca.LEDGER_FILE).exists()
    assert any("get_state" in m for m in logs)


def test_a_shell_that_ends_mid_reply_is_the_link_down(tmp_path: Path) -> None:
    agent, dev, _ = make(tmp_path)
    agent.poll()
    sh = dev.shells[-1]
    sh.end_after = 6
    dev.vhal.values["0x11400600"] = 35
    agent.poll()
    assert sh.closed
    assert report_of(tmp_path)["cockpit_link"] == "down"
    assert seqs(tmp_path)["0x11400600"] == 1


def test_a_silent_shell_is_killed_after_the_timeout(tmp_path: Path) -> None:
    agent, dev, _ = make(tmp_path)
    agent.poll()
    sh = dev.shells[-1]
    sh.hang = True
    t0 = dev.clock.t
    agent.poll()
    assert sh.closed and dev.clock.t - t0 == pytest.approx(ca.ACK_TIMEOUT_S)
    assert ca.ACK_TIMEOUT_S <= ca.POLL_S        # a poll's wait ends within one period
    assert report_of(tmp_path)["cockpit_link"] == "down"
    agent.poll()
    assert len(dev.shells) == 2 and report_of(tmp_path)["cockpit_link"] == "up"


CANT_FIND = "Can't find service: android.hardware.automotive.vehicle.IVehicle/default"


@pytest.mark.parametrize("reply", [[], [CANT_FIND]])
def test_a_poll_with_no_value_line_is_the_link_down(tmp_path: Path, reply: List[str]) -> None:
    """No --get gives a value line: a lost link, and the next poll walks the connect path again."""
    agent, dev, _ = make(tmp_path)
    agent.poll()
    before = (tmp_path / "state" / ca.LEDGER_FILE).read_bytes()
    for pid in ct.PROP_IDS:
        dev.vhal.raw[pid] = list(reply)
    agent.poll()
    assert dev.shells[-1].closed and agent.link == "down"
    assert report_of(tmp_path) == dict(AVD_VALUES, cockpit_link="down")
    assert (tmp_path / "state" / ca.LEDGER_FILE).read_bytes() == before
    n = dev.calls.count("services")
    agent.poll()
    assert dev.calls.count("services") == n + 1 and len(dev.shells) == 2
    assert report_of(tmp_path)["cockpit_link"] == "down"
    dev.vhal.raw.clear()
    dev.vhal.values["0x11400600"] = 35
    agent.poll()
    assert report_of(tmp_path)["cockpit_link"] == "up" and seqs(tmp_path)["0x11400600"] == 2


def test_a_gated_poll_with_no_value_line_is_the_link_down(tmp_path: Path) -> None:
    dev = FakeDevice()
    dev.vhal.marker = ""
    for pid in ct.PROP_IDS:
        dev.vhal.raw[pid] = [CANT_FIND]
    agent, dev, _ = make(tmp_path, dev)
    agent.poll()
    assert report_of(tmp_path) == {"cockpit_link": "down"} and dev.shells[-1].closed


def test_a_partial_reply_takes_nothing(tmp_path: Path) -> None:
    """A reply that ends before the poll's end mark takes no value, even the ones that came."""
    agent, dev, _ = make(tmp_path)
    agent.poll()
    dev.vhal.values["0x1140050e"] = 48
    sh = dev.shells[-1]
    sh.end_after = 9
    agent.poll()
    assert seqs(tmp_path)["0x1140050e"] == 1


def test_a_reply_that_falls_silent_before_its_end_mark_takes_nothing(tmp_path: Path) -> None:
    """The boot id, the marker and the first --get come, then nothing: the timeout, not a reply."""
    agent, dev, _ = make(tmp_path)
    agent.poll()
    dev.vhal.values["0x1140050e"] = 48
    sh = dev.shells[-1]
    sh.silent_after = 9
    agent.poll()
    assert sh.closed and agent.link == "down"
    assert seqs(tmp_path)["0x1140050e"] == 1 and report_of(tmp_path)["0x1140050e"] == 49


# --- the files: temp-then-rename -------------------------------------------------------------------------------------

def test_a_ledger_write_that_fails_before_the_rename_leaves_the_old_ledger_whole(tmp_path: Path,
                                                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    agent, dev, _ = make(tmp_path)
    agent.poll()
    before = (tmp_path / "state" / ca.LEDGER_FILE).read_bytes()
    rep_before = (tmp_path / "report" / ca.REPORT_FILE).read_bytes()

    def boom(src: str, dst: str) -> None:
        raise OSError("disk gone")

    monkeypatch.setattr(ca.os, "replace", boom)
    dev.vhal.values["0x11400600"] = 35
    with pytest.raises(OSError):
        agent.poll()
    assert (tmp_path / "state" / ca.LEDGER_FILE).read_bytes() == before
    assert (tmp_path / "report" / ca.REPORT_FILE).read_bytes() == rep_before


def test_the_files_go_through_a_temp_name_in_their_own_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: List[Tuple[str, str]] = []
    events: List[str] = []
    real = os.replace
    real_fsync = os.fsync

    def spy(src: str, dst: str) -> None:
        seen.append((str(src), str(dst)))
        events.append("replace " + Path(dst).name)
        real(src, dst)

    def fsync_spy(fd: int) -> None:
        events.append("fsync")
        real_fsync(fd)

    monkeypatch.setattr(ca.os, "replace", spy)
    monkeypatch.setattr(ca.os, "fsync", fsync_spy)
    agent, dev, _ = make(tmp_path)
    agent.poll()
    dsts = {Path(d).name: Path(s) for s, d in seen}
    assert set(dsts) == {ca.LEDGER_FILE, ca.REPORT_FILE}
    assert dsts[ca.LEDGER_FILE].parent == tmp_path / "state" and dsts[ca.LEDGER_FILE].name != ca.LEDGER_FILE
    assert dsts[ca.REPORT_FILE].parent == tmp_path / "report" and dsts[ca.REPORT_FILE].name != ca.REPORT_FILE
    # the report is written before the ledger: a crash between them repeats a change, never loses one
    assert [Path(d).name for _s, d in seen] == [ca.REPORT_FILE, ca.LEDGER_FILE]
    # each rename follows an fsync of its temp file, and (POSIX) an fsync of the directory follows the rename
    after = ["fsync"] if os.name == "posix" else []
    assert events == ["fsync", "replace " + ca.REPORT_FILE] + after + ["fsync", "replace " + ca.LEDGER_FILE] + after


@pytest.mark.skipif(not hasattr(os, "O_NOFOLLOW"), reason="no O_NOFOLLOW on this platform")
def test_a_link_at_the_temp_name_is_not_followed(tmp_path: Path) -> None:
    victim = tmp_path / "victim"
    victim.write_text("keep", encoding="ascii")
    os.symlink(str(victim), str(tmp_path / ".x.json.tmp"))
    with pytest.raises(OSError):
        ca.write_atomic(tmp_path, "x.json", b"new\n")
    assert victim.read_text(encoding="ascii") == "keep" and not (tmp_path / "x.json").exists()


@pytest.mark.skipif(os.name != "posix", reason="a directory cannot be opened for fsync elsewhere")
def test_write_atomic_syncs_the_directory_after_the_rename(tmp_path, monkeypatch):
    seen = []
    sync, rename = os.fsync, os.replace
    monkeypatch.setattr(ca.os, "fsync", lambda fd: (seen.append("dir" if stat.S_ISDIR(os.fstat(fd).st_mode) else "file"), sync(fd)))
    monkeypatch.setattr(ca.os, "replace", lambda a, b: (seen.append("rename"), rename(a, b)))
    ca.write_atomic(tmp_path, "x.json", b"new\n")
    assert seen == ["file", "rename", "dir"]


def _ledger_rename_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    real = os.replace

    def replace(src: str, dst: str) -> None:
        if Path(dst).name == ca.LEDGER_FILE:
            raise OSError("disk gone")
        real(src, dst)

    monkeypatch.setattr(ca.os, "replace", replace)


def test_a_failed_ledger_rename_alone_repeats_the_change_with_the_same_number(tmp_path: Path,
                                                                             monkeypatch: pytest.MonkeyPatch) -> None:
    agent, dev, _ = make(tmp_path)
    agent.poll()
    with monkeypatch.context() as m:
        _ledger_rename_fails(m)
        dev.vhal.values["0x11400600"] = 35
        with pytest.raises(OSError):
            agent.poll()
    # the report holds the change, the ledger the value before it: the change is repeated, never lost
    assert report_of(tmp_path)["0x11400600"] == 35
    props = ledger_of(tmp_path)["props"]
    assert isinstance(props, dict) and props["0x11400600"] == {"reported": 36, "seq": 1}
    agent.poll()
    props = ledger_of(tmp_path)["props"]
    assert isinstance(props, dict) and props["0x11400600"] == {"reported": 35, "seq": 2}
    assert report_of(tmp_path)["0x11400600"] == 35


def test_a_link_down_after_a_failed_ledger_write_keeps_the_reported_value(tmp_path: Path,
                                                                          monkeypatch: pytest.MonkeyPatch) -> None:
    agent, dev, _ = make(tmp_path)
    agent.poll()
    with monkeypatch.context() as m:
        _ledger_rename_fails(m)
        dev.vhal.values["0x11400600"] = 35
        with pytest.raises(OSError):
            agent.poll()
    dev.shells[-1].close()
    dev.fail.add("get_state")
    agent.poll()            # the shell found ended
    assert report_of(tmp_path) == dict(AVD_VALUES, cockpit_link="down", **{"0x11400600": 35})
    agent.poll()            # the connect path refused
    assert report_of(tmp_path) == dict(AVD_VALUES, cockpit_link="down", **{"0x11400600": 35})


def test_a_clean_stop_reports_the_link_down(tmp_path: Path) -> None:
    agent, dev, _ = make(tmp_path)
    agent.poll()
    agent.stop()
    assert report_of(tmp_path) == dict(AVD_VALUES, cockpit_link="down")
    assert dev.shells[-1].closed


def test_a_refused_start_leaves_the_report_as_it_was(tmp_path: Path) -> None:
    agent, dev, _ = make(tmp_path)
    agent.poll()
    agent.stop()
    rep = (tmp_path / "report" / ca.REPORT_FILE).read_bytes()
    (tmp_path / "state" / ca.LEDGER_FILE).write_text("{", encoding="ascii")
    with pytest.raises(ca.Refused):
        make(tmp_path, FakeDevice(dev.vhal, dev.clock))
    assert (tmp_path / "report" / ca.REPORT_FILE).read_bytes() == rep


def test_the_report_is_written_only_on_a_change(tmp_path: Path) -> None:
    agent, dev, _ = make(tmp_path)
    agent.poll()
    agent.poll()
    assert agent.reports_written == 1
    dev.shells[-1].close()
    dev.fail.add("get_state")
    agent.poll()
    agent.poll()
    assert agent.reports_written == 2


def test_no_desired_value_is_read(tmp_path: Path) -> None:
    agent, dev, _ = make(tmp_path)
    (tmp_path / "report" / "desired.json").write_text('{"0x11400600": 35}', encoding="ascii")
    agent.poll()
    assert report_of(tmp_path)["0x11400600"] == 36
    src = (AAOS / "cockpit_agent.py").read_text(encoding="utf-8")
    assert "desired.json" not in src


# --- read only -------------------------------------------------------------------------------------------------------

SET_VERBS = ("set-property-value", "--set", "setprop", " set ")


def test_no_command_the_agent_builds_holds_a_set_verb(tmp_path: Path) -> None:
    agent, dev, _ = make(tmp_path)
    for i in range(3):
        dev.vhal.values["0x11400600"] = 35 + i % 2
        agent.poll()
    dev.shells[-1].close()
    agent.poll()
    assert dev.sent
    for line in dev.sent + dev.calls:
        for verb in SET_VERBS:
            assert verb not in line, (verb, line)
    for pid in ct.PROP_IDS:
        assert any("--get 0x%08x" % pid in ln for ln in dev.sent)


def test_the_poll_line_uses_the_board_forms_get_and_no_area_flag() -> None:
    line = ca.poll_line(7, vf.form_named("board"))
    assert line.endswith("\n") and line.count("\n") == 1
    assert " -a " not in line
    for pid in ct.PROP_IDS:
        assert vf.form_named("board").get_command(pid) in line
    assert line.count("--get") == len(ct.PROP_IDS)


# --- the CLI ---------------------------------------------------------------------------------------------------------

def test_the_cli_once_writes_the_report(tmp_path: Path) -> None:
    (tmp_path / "state").mkdir()
    (tmp_path / "report").mkdir()
    dev = FakeDevice()
    rc = ca.main(["--serial", SERIAL, "--state-dir", str(tmp_path / "state"), "--report-dir", str(tmp_path / "report"),
                  "--once"], device=dev, clock=dev.clock, install_signals=False)
    assert rc == 0
    # the values it read, and the link down: the agent has stopped
    assert report_of(tmp_path) == dict(AVD_VALUES, cockpit_link="down")
    assert seqs(tmp_path) == {k: 1 for k in AVD_VALUES}


def _cli(tmp_path: Path, dev: FakeDevice, err: io.StringIO, once: bool = True, clock: Optional[FakeClock] = None,
         stop: Optional[List[int]] = None) -> int:
    (tmp_path / "state").mkdir(exist_ok=True)
    (tmp_path / "report").mkdir(exist_ok=True)
    argv = ["--serial", SERIAL, "--state-dir", str(tmp_path / "state"), "--report-dir", str(tmp_path / "report")]
    return ca.main(argv + (["--once"] if once else []), device=dev, clock=clock or dev.clock, err=err,
                   install_signals=False, stop=stop)


def test_the_cli_once_returns_1_when_the_link_is_down(tmp_path: Path) -> None:
    dev = FakeDevice()
    dev.fail.add("get_state")
    assert _cli(tmp_path, dev, io.StringIO()) == 1
    assert report_of(tmp_path) == {"cockpit_link": "down"}


def test_the_cli_once_returns_1_when_no_get_gives_a_value_line(tmp_path: Path) -> None:
    dev = FakeDevice()
    for pid in ct.PROP_IDS:
        dev.vhal.raw[pid] = [CANT_FIND]
    assert _cli(tmp_path, dev, io.StringIO()) == 1


def test_the_cli_once_logs_a_failed_write_and_returns_1(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(directory: Path, name: str, data: bytes) -> None:
        raise OSError("disk gone")

    monkeypatch.setattr(ca, "write_atomic", boom)
    err = io.StringIO()
    assert _cli(tmp_path, FakeDevice(), err) == 1
    assert "a file write failed" in err.getvalue()


class StopClock(FakeClock):
    """A fake clock whose sleep asks the CLI's loop to stop once `until` is passed."""

    def __init__(self, stop: List[int], until: float) -> None:
        super().__init__()
        self.stop = stop
        self.until = self.t + until

    def sleep(self, seconds: float) -> None:
        self.t += seconds
        if self.t >= self.until:
            self.stop.append(0)


def test_the_loop_survives_a_failed_write_and_stops_clean(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real = ca.write_atomic
    failed: List[str] = []

    def flaky(directory: Path, name: str, data: bytes) -> None:
        if name == ca.LEDGER_FILE and not failed:
            failed.append(name)
            raise OSError("disk gone")
        real(directory, name, data)

    monkeypatch.setattr(ca, "write_atomic", flaky)
    stop: List[int] = []
    clock = StopClock(stop, 2 * ca.POLL_S + 1)
    dev = FakeDevice(clock=clock)
    err = io.StringIO()
    assert _cli(tmp_path, dev, err, once=False, clock=clock, stop=stop) == 0
    assert failed and stop and len(dev.sent) >= 2
    assert "a file write failed" in err.getvalue()
    # the poll after the failed write wrote the ledger; the stop wrote the link down
    assert seqs(tmp_path) == {k: 1 for k in AVD_VALUES}
    assert report_of(tmp_path) == dict(AVD_VALUES, cockpit_link="down")


def test_the_cli_refuses_a_serial_the_board_form_does_not_take(tmp_path: Path) -> None:
    dev = FakeDevice(serial="emulator-5554")
    rc = ca.main(["--serial", "emulator-5554", "--state-dir", str(tmp_path), "--report-dir", str(tmp_path), "--once"],
                 device=dev, clock=dev.clock, install_signals=False)
    assert rc == 1 and dev.calls == []


def test_maybe_poll_polls_every_poll_s(tmp_path: Path) -> None:
    agent, dev, _ = make(tmp_path)
    assert agent.maybe_poll()
    assert not agent.maybe_poll()
    dev.clock.t += ca.POLL_S
    assert agent.maybe_poll()
    assert len(dev.sent) == 2


# --- the package -----------------------------------------------------------------------------------------------------

def test_the_modules_import_the_standard_library_and_sdv_aaos_only() -> None:
    own = {"vhal_map", "vhal_core", "vhal_form", "vhal_sink", "cockpit_table", "cockpit_agent"}
    own |= {"cockpit_rule", "car_motion", "vhal_launch", "vhal_orin"}      # the rule, the car's motion, and the launchers it takes
    for name in ("cockpit_table.py", "cockpit_agent.py", "cockpit_rule.py", "car_motion.py"):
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


def test_the_files_are_lf_only() -> None:
    for p in (AAOS / "cockpit_table.py", AAOS / "cockpit_agent.py", AAOS / "README.md", Path(__file__)):
        assert b"\r" not in p.read_bytes(), p


def test_no_property_label_stands_in_the_agents_code() -> None:
    """Property names are labels only: the agent never names one."""
    src = (AAOS / "cockpit_agent.py").read_text(encoding="utf-8")
    for e in ct.ENTRIES:
        assert e.label not in src


# AOSP's VehicleUnit names of the codes in the table (and their neighbours): none may stand in a code path.
UNIT_NAMES = ("CELSIUS", "FAHRENHEIT", "KELVIN", "METER", "KILOMETER", "MILE", "LITER", "US_GALLON", "IMPERIAL_GALLON",
              "KILOPASCAL", "PSI", "BAR", "WATT_HOUR", "AMPERE_HOURS", "KILOWATT_HOUR", "MILLIAMPERE", "METER_PER_SEC",
              "MILES_PER_HOUR", "KILOMETERS_PER_HOUR")


def _code_words(path: Path) -> List[str]:
    """Every name and every string constant of a module's code, its docstrings left out."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    docs = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                docs.add(id(first.value))
    out: List[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            out.append(node.id)
        elif isinstance(node, ast.Attribute):
            out.append(node.attr)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docs:
            out.append(node.value)
    return out


def test_no_unit_name_stands_in_either_modules_code() -> None:
    pattern = re.compile(r"\b(%s)\b" % "|".join(UNIT_NAMES))
    for name in ("cockpit_table.py", "cockpit_agent.py"):
        hits = [w for w in _code_words(AAOS / name) if pattern.search(w)]
        assert hits == [], (name, hits)


def _readme_section() -> str:
    text = (AAOS / "README.md").read_text(encoding="utf-8")
    start = text.index("## The cockpit agent (Orin)")
    assert text.index("## The units service (Pi 5)") < start
    last = text.rindex("\n## ")
    assert start < last
    end = text.index("\n## ", start + 1)
    assert end == last
    return " ".join(text[start:end].split())


def test_the_readme_section_says_once_what_it_does_not_show() -> None:
    section = _readme_section()
    assert section.lower().count("does not show") == 1
    for words in ("vendor.sdv.units_restored", "cockpit_link", "temp", "rename", "POLL_S", "set-property-value",
                  "whole state", "stops"):
        assert words in section, words
    assert not re.search(r"\b\d+(\.\d+)? ?s\b", section)


# --- the switch off is the read side alone, byte for byte ------------------------------------------------------------

def _transcript(base: Path, **kw: object) -> str:
    """Everything the agent does in one fixed run, as one text: the files' names and bytes after each poll and after
    the clean stop, then every adb call, every line sent and every log line, and the same for one CLI `--once` run; the
    run's own directory is written TMP. `kw` goes to Agent and, as `--downlink`/`--desired-dir`, to the CLI."""
    dev = FakeDevice()
    logs: List[str] = []
    state, report = base / "state", base / "report"
    state.mkdir(parents=True)
    report.mkdir()
    out: List[str] = []

    def snap(tag: str) -> None:
        out.append("== " + tag)
        for d in (state, report):
            for name in sorted(os.listdir(d)):
                out.append("%s/%s %s" % (d.name, name, (d / name).read_bytes().decode("ascii")))

    def reboot() -> None:
        dev.vhal.boot_id = BOOT_B
        dev.vhal.marker = ""
        dev.vhal.values["0x1140050e"] = 48

    def link_down() -> None:
        dev.shells[-1].close()
        dev.fail.add("get_state")

    steps = [
        ("first", lambda: None),
        ("change", lambda: dev.vhal.values.update({"0x11400600": 35, "0x15600503:0x4": 21.5})),
        ("reboot gated", reboot),
        ("marker", lambda: setattr(dev.vhal, "marker", "1")),
        ("link down", link_down),
        ("link back", dev.fail.clear),
        ("a code outside the set", lambda: dev.vhal.values.update({"0x11400601": 67})),
    ]
    agent = ca.Agent(dev, dev.clock, logs.append, state_dir=state, report_dir=report, **kw)  # type: ignore[arg-type]
    for tag, act in steps:
        act()
        agent.poll()
        snap(tag)
    agent.stop()
    snap("stop")
    out += ["call " + c for c in dev.calls] + ["sent " + s for s in dev.sent] + ["log " + m for m in logs]
    cli = base / "cli"
    (cli / "state").mkdir(parents=True)
    (cli / "report").mkdir()
    argv = ["--serial", SERIAL, "--state-dir", str(cli / "state"), "--report-dir", str(cli / "report"), "--once"]
    if "downlink" in kw:
        argv += ["--downlink", str(kw["downlink"])]
    if "desired_dir" in kw:
        argv += ["--desired-dir", str(kw["desired_dir"])]
    dev2 = FakeDevice()
    err = io.StringIO()
    rc = ca.main(argv, device=dev2, clock=dev2.clock, err=err, install_signals=False)
    out.append("== cli rc %d" % rc)
    for d in (cli / "state", cli / "report"):
        for name in sorted(os.listdir(d)):
            out.append("%s/%s %s" % (d.name, name, (d / name).read_bytes().decode("ascii")))
    out += ["call " + c for c in dev2.calls] + ["sent " + s for s in dev2.sent] + ["err " + ln for ln in
                                                                                  err.getvalue().splitlines()]
    return "\n".join(out).replace(str(base), "TMP").replace(os.sep, "/")


def _sha256(text: str) -> str:
    import hashlib
    return hashlib.sha256(text.encode("ascii")).hexdigest()


# The transcript of the read side alone (the agent with the switch off) on _transcript's fixed run: computed once on
# that code and copied here. Any change to what the agent sends, writes or logs with the switch off changes it. It also
# depends on the table's range and the fake's boot temperature (18.5, not the emulator's 17.0).
CK1_TRANSCRIPT_SHA256 = "e7b6b4d36052d04f90ddeab7423dc6e1ed8a4fdae455317f1adeed6b350eef06"


def test_the_transcript_is_ck1s(tmp_path: Path) -> None:
    assert _sha256(_transcript(tmp_path / "default")) == CK1_TRANSCRIPT_SHA256


def test_the_switch_off_is_ck1_byte_for_byte_with_a_desired_file_beside_it(tmp_path: Path) -> None:
    """`--downlink off`, given a desired directory that holds a valid desired.json and a downlink.json not of its form,
    sends, writes and logs exactly what the read side alone does: the desired file is never opened and no new
    file is written."""
    desired = tmp_path / "desired"
    desired.mkdir()
    (desired / "desired.json").write_text(json.dumps({"version": 1, "connection": 1, "shadow_version": 7,
                                                      "timestamp": 1765000100, "keys": {"0x11400600": {
                                                          "desired": 35, "desired_ts": 1765000050,
                                                          "reported_ts": 1765000010}}}), encoding="ascii")
    before = sorted(os.listdir(desired))
    assert _sha256(_transcript(tmp_path / "off", downlink="off", desired_dir=desired)) == CK1_TRANSCRIPT_SHA256
    assert sorted(os.listdir(desired)) == before


# --- smaller cases of the read side -----------------------------------------------------------------------------------

class _BootJunkShell(FakeShell):
    """The boot id read answers a boot id and then a second line."""

    def send(self, line: str) -> None:
        super().send(line)
        self.out = [x for s in self.out for x in (s.split("\n") if s.startswith(BOOT_A) else [s])]


class _BootJunkDevice(FakeDevice):
    def open_shell(self) -> FakeShell:
        self._c("open_shell")
        sh = _BootJunkShell(self.vhal, self)
        self.shells.append(sh)
        return sh


def test_a_boot_id_read_of_two_lines_opens_no_gate(tmp_path: Path) -> None:
    dev = _BootJunkDevice()
    dev.vhal.boot_id = BOOT_A + "\njunk"
    agent, _dev, _ = make(tmp_path, dev)
    agent.poll()
    assert agent.link == "up" and not (tmp_path / "state" / ca.LEDGER_FILE).exists()


class _ChattyShell(FakeShell):
    """A shell that answers every read with a noise line, 0.1 of a second apart on the fake clock."""

    def readline(self, timeout: float) -> Optional[str]:
        if self.closed:
            raise vc.ShellEnded()
        self.dev.clock.t += 0.1
        return "noise"


def test_a_chatty_shell_without_the_end_mark_is_killed_within_the_timeout(tmp_path: Path) -> None:
    dev = FakeDevice()
    agent, dev, _ = make(tmp_path, dev)
    agent.poll()
    chatty = _ChattyShell(dev.vhal, dev)
    agent._shell = chatty
    t0 = dev.clock.t
    agent.poll()
    assert chatty.closed and agent.link == "down"
    assert dev.clock.t - t0 <= ca.ACK_TIMEOUT_S + 0.1 + 1e-9


def test_value_lines_from_the_last_id_alone_keep_the_link_up(tmp_path: Path) -> None:
    dev = FakeDevice()
    for pid in ct.PROP_IDS:
        if pid != TEMP:
            dev.vhal.raw[pid] = [CANT_FIND]
    agent, dev, _ = make(tmp_path, dev)
    agent.poll()
    assert agent.link == "up"
    assert {k: v for k, v in report_of(tmp_path).items() if k.startswith("0x15600503")} == \
        {"0x15600503:0x%x" % a: 18.5 for a in AVD_TEMP_AREAS}


def test_the_cli_refused_by_a_corrupt_ledger_leaves_the_report(tmp_path: Path) -> None:
    agent, dev, _ = make(tmp_path)
    agent.poll()
    agent.stop()
    rep = (tmp_path / "report" / ca.REPORT_FILE).read_bytes()
    (tmp_path / "state" / ca.LEDGER_FILE).write_text("{", encoding="ascii")
    err = io.StringIO()
    assert _cli(tmp_path, FakeDevice(dev.vhal, dev.clock), err) == 1
    assert (tmp_path / "report" / ca.REPORT_FILE).read_bytes() == rep and "refused" in err.getvalue()


# --- the serial file -------------------------------------------------------------------------------------------------

posix_only = pytest.mark.skipif(os.name != "posix", reason="the serial file's owner and mode are POSIX's")
HOST = SERIAL.rsplit(":", 1)[0]
DEVICE_WORDS = "the serial file's device"


def _serial_file(tmp_path: Path, raw: bytes = (SERIAL + "\n").encode("ascii"), mode: int = 0o600) -> Path:
    f = tmp_path / "pi5-serial"
    f.write_bytes(raw)
    f.chmod(mode)
    return f


def _dirs(base: Path) -> List[str]:
    (base / "state").mkdir(parents=True)
    (base / "report").mkdir()
    return ["--state-dir", str(base / "state"), "--report-dir", str(base / "report")]


@posix_only
def test_a1_the_serial_file_is_read_once_and_runs_as_the_serial_does(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    f = _serial_file(tmp_path)
    reads: List[str] = []
    real_open = os.open

    def counted(path: object, *a: object, **kw: object) -> int:
        if str(path) == str(f):
            reads.append(str(path))
        return real_open(path, *a, **kw)  # type: ignore[arg-type]
    monkeypatch.setattr(os, "open", counted)
    made: List[Tuple[str, str, bool]] = []
    devices: List[FakeDevice] = []

    def adb_device(adb: str, serial: str, serial_by_env: bool = False) -> FakeDevice:
        made.append((adb, serial, serial_by_env))
        devices.append(FakeDevice(serial=serial))
        return devices[-1]
    monkeypatch.setattr(vs, "AdbDevice", adb_device)
    logs = []
    for k, who in enumerate((["--serial", SERIAL], ["--serial-file", str(f)])):
        err = io.StringIO()
        base = tmp_path / str(k)
        args = who + _dirs(base) + ["--adb", "/x/orin-adb"]
        stop: List[int] = []
        clock = StopClock(stop, 3)
        rc = ca.main(args, clock=clock, err=err, install_signals=False, stop=stop)
        assert rc == 0, err.getvalue()
        logs.append(err.getvalue().replace(str(base), "BASE"))
    assert made == [("/x/orin-adb", SERIAL, False), ("/x/orin-adb", SERIAL, True)]
    assert reads == [str(f)], "read once, at the start"
    assert report_of(tmp_path / "0") == report_of(tmp_path / "1") and ledger_of(tmp_path / "0") == ledger_of(tmp_path / "1")
    assert devices[0].calls == devices[1].calls and devices[0].sent == devices[1].sent
    assert SERIAL in logs[0] and logs[0].replace(SERIAL, DEVICE_WORDS) == logs[1]


@posix_only
@pytest.mark.parametrize("who", [[], ["--serial", SERIAL, "--serial-file", "FILE"]])
def test_a2_exactly_one_of_the_serial_and_its_file(tmp_path: Path, who: List[str], capsys: pytest.CaptureFixture[str]) -> None:
    f = _serial_file(tmp_path)
    with pytest.raises(SystemExit) as e:
        ca.main([str(f) if a == "FILE" else a for a in who] + _dirs(tmp_path) + ["--once"], device=FakeDevice(),
                install_signals=False)
    assert e.value.code == 2 and HOST not in capsys.readouterr().err


@posix_only
@pytest.mark.parametrize("raw, mode, why", [
    ((SERIAL + "\n").encode(), 0o640, "the serial file's mode is 0640: it must be its owner's only (0600)"),
    ((SERIAL + "\n").encode(), 0o602, "the serial file's mode is 0602: it must be its owner's only (0600)"),
    (b"", 0o600, "the serial file is not one IPv4 HOST:PORT line"),
    ((SERIAL + "\n\n").encode(), 0o600, "the serial file is not one IPv4 HOST:PORT line"),
    ((HOST + "\n").encode(), 0o600, "the serial file is not one IPv4 HOST:PORT line"),
    (b"emulator-5554\n", 0o600, "the serial file is not one IPv4 HOST:PORT line"),
])
def test_a3_a_fault_of_the_serial_file_refuses_the_start_with_no_address(tmp_path: Path, raw: bytes, mode: int, why: str) -> None:
    dev, err = FakeDevice(), io.StringIO()
    rc = ca.main(["--serial-file", str(_serial_file(tmp_path, raw, mode))] + _dirs(tmp_path) + ["--once"], device=dev,
                 clock=dev.clock, err=err, install_signals=False)
    assert rc == 1 and err.getvalue() == "cockpit_agent: refused: %s\n" % why
    assert dev.calls == [] and os.listdir(tmp_path / "state") == [] and os.listdir(tmp_path / "report") == []


@posix_only
def test_a3_a_missing_file_a_link_a_fifo_and_another_users_file_refuse(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    dirs = _dirs(tmp_path)
    whole = _serial_file(tmp_path)
    link, fifo = tmp_path / "link", tmp_path / "fifo"
    link.symlink_to(whole)
    os.mkfifo(fifo, 0o600)
    uid = os.getuid()
    for f, owner, why in ((tmp_path / "gone", uid, "is missing"), (link, uid, "is a link"), (fifo, uid, "is not a regular file"),
                          (whole, uid + 1, "is not the login's own")):
        monkeypatch.setattr(os, "getuid", lambda owner=owner: owner)
        err = io.StringIO()
        rc = ca.main(["--serial-file", str(f)] + dirs + ["--once"], device=FakeDevice(), err=err, install_signals=False)
        assert rc == 1 and err.getvalue() == "cockpit_agent: refused: the serial file %s\n" % why


# a docker on PATH for the real orin-adb: it notes its argv and ANDROID_SERIAL and answers as adb on a Pi 5 whose VHAL
# holds nothing the table reads (the agent's connect path is what is run here, and one poll)
STUB = r'''#!%(py)s -I
import json, os, sys
argv = sys.argv[1:]
fd = os.open(%(note)r, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
os.write(fd, (json.dumps({"argv": argv, "env": os.environ.get("ANDROID_SERIAL")}) + "\n").encode())
os.close(fd)
words = argv[argv.index("adb") + 1:]
case = %(case)r
if words[:1] == ["-s"]:
    words = words[2:]
if words[0] == "connect":
    print("failed to connect to " + words[1] if case == "connect" else "connected to " + words[1])
elif words == ["shell"]:
    for line in iter(sys.stdin.readline, ""):
        for part in line.strip().split("; "):
            if part.startswith("echo"):
                print(part[5:])
            elif part.startswith("dumpsys"):
                print("1-0: VehiclePropValue{timestamp: 1, areaId: 0, prop: %%d, status: AVAILABLE, value: RawPropValues{"
                      "int32Values: [0], floatValues: [], int64Values: [], byteValues: [], stringValue: }}"
                      %% int(part.split()[-1], 16))
        sys.stdout.flush()
elif case == "device" and words == ["get-state"]:
    print("error: device '" + os.environ.get("ANDROID_SERIAL", "?") + "' not found")
    sys.exit(1)
else:
    print({"get-state": "device", "shell id -u": "0", "shell getprop sys.boot_completed": "1",
           "shell dumpsys -l": "  android.hardware.automotive.vehicle.IVehicle/default"}.get(" ".join(words), ""))
'''


@posix_only
@pytest.mark.parametrize("case, says, rc", [
    ("connects", "the VHAL reads on the serial file's device", 0), ("connect", "adb connect the serial file's device failed", 1),
    ("device", "the serial file's device is not there", 1)])
def test_a4_under_the_serial_file_no_logged_line_and_no_argv_but_connects_holds_the_address(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str, says: str, rc: int) -> None:
    bindir, note = tmp_path / "bin", tmp_path / "calls.jsonl"
    bindir.mkdir()
    (bindir / "docker").write_text(STUB % {"py": sys.executable, "note": str(note), "case": case}, encoding="utf-8")
    (bindir / "docker").chmod(0o755)
    monkeypatch.setenv("PATH", "%s:%s" % (bindir, os.environ.get("PATH", "")))
    monkeypatch.delenv("ANDROID_SERIAL", raising=False)
    err = io.StringIO()
    got = ca.main(["--serial-file", str(_serial_file(tmp_path)), "--adb", str(AAOS / "orin-adb")] + _dirs(tmp_path) + ["--once"],
                  err=err, install_signals=False)
    assert got == rc, err.getvalue()
    assert HOST not in err.getvalue(), err.getvalue()
    assert says in err.getvalue(), err.getvalue()
    calls = [json.loads(ln) for ln in note.read_text(encoding="utf-8").splitlines()]
    assert calls[0]["argv"][6:] == ["connect", SERIAL]
    if case == "connects":
        assert calls[-1]["argv"][6:] == ["shell"], "the persistent shell"
    for c in calls:
        assert c["env"] == SERIAL and c["argv"][:6] == ["exec", "-i", "-e", "ANDROID_SERIAL", "sdv-aaos-adb", "adb"], c
        assert [a for a in c["argv"] if HOST in a] == ([SERIAL] if c["argv"][6] == "connect" else []), c
