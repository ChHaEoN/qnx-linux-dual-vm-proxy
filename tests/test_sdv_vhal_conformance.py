"""The conformance check of our own VHAL rows (sdv/aaos/vhal_conformance.py; the application-layer plan
is in the project's design notes).

What is tested, and how:

- The rows: the checked set is vhal_map's six rows (by the form's rows) and cockpit_table's twelve entries, taken by
  import at each run: an entry added to the table adds its checks. R1-R6 have C1-C5 and C7 (R4-R6's range is C7 over
  every value the row writes); each cockpit entry has C1-C7.
- A clean device: a fake runner answering from tests/fixtures/aaos/conformance/ (device text in the form recorded on
  the AAOS emulator image, timestamps written 0; the R1-R6 text hand-written from the map, see the folder's index)
  passes every check, and the run is PASS with exit 0. The R1-R6 text carries the device's form: a float's unit word,
  an enum's NAME(0x..), R4's and R5's configArray of gears; the fake's set-property-value reply is the device's success
  line, which holds no word of SET_FAILURE_WORDS.
- Per check a tampered reply that must FAIL: C1 a `Property:` line of another id (one that starts with the row's id
  among them) or two lines; C2 the value type, C3 the access (the property's or an area's), C4 the change mode; C5 an
  area missing, an area added, a global property in an area or with no areaId line; C6 a configArray that is a subset
  or a superset of the table's codes, an area's f min or f max off the vehicle's grid's ends.
- The vehicle's grid: a temperature configArray of 3 or 6 ints, each triple well formed, gives its
  Celsius triple and anything else none (C6 FAIL, its C7 UNRUN with nothing read or set); a well-formed grid other than
  TEMP_GRID passes; an area's limits compared as binary32, both 0.0 not judged; C6 and C7 pass on AOSP's impl/3 config
  (the AVD's fixture) and on impl/current as Google's Android 17 image printed it (`config17-`); C7's trial value at the
  bottom, the middle, one below the top and the top of each; a first value on TEMP_GRID but off the vehicle's grid
  FAILs, one on the vehicle's grid but off TEMP_GRID passes; a step of 3 held as binary32; the grid taken from the
  config already read, none when C1 failed or the config was UNRUN.
- C7, the round trip: a read-back that differs, a set that prints a failure string (its own first line printed), a
  set whose read-back fails before a restore that passes (the FAIL stands), a set back that does not take, the restore
  (read, set, read, set the first value, read, and the device left as it was), the set back sent when the runner
  raises after a set, a report-only entry read and checked but never set, a value read off the table (a settable
  entry's too: never set), a temperature at the grid's top or one step below it set within the grid, a float read back
  as -0.0 for 0.0 (binary32 bits, never ==).
- UNRUN, per reply kind (empty, a non-zero exit, `No property`, unparsable): the run INCOMPLETE with exit 2, never PASS;
  one level down too: a config field, an areaId line or a configArray not of the form, a set that exits non-zero or
  prints no outcome (its read-back not judged), an empty read-back, a value reply of two lines, a garbled int value,
  a value line with text after its closing brace, a field printed twice, an enum entry with no other allowed code to
  set (C7, nothing set), a row the form names unsupported (never asked).
- Android 17's value line: the two lines read on Google's Android 17 image (the `value17-` fixtures)
  parse to their value and kind, and API 35's still do; a 17 line's SystemStatus other than AVAILABLE is UNRUN; a line
  mixing the shapes (both statuses, SystemStatus with no VendorStatus, VendorStatus with Status) is refused; a
  VendorStatus other than 0 is not; the id and area compare and the end anchor hold for the 17 shape; a whole run
  answered in the 17 shape gives the verdicts the 35 shape gives, every C7 PASS.
- adb: every call an argv list (never a shell string) of the form `adb -s SERIAL shell ...`, each shell argument held
  to vhal_map's character set; a serial vhal_form.check_serial refuses is refused before any call; a network serial
  in the board form connected first, and taken only when the connect's answer names it; the default runner given the
  argv list itself, with no shell.
- The report: row, check and verdict; on a FAIL the expected and the printed field, cut to LOG_TEXT_MAX (equal to
  vhal_core's), a control character printed as `?`; no timestamp or sample rate (a fake printing distinctive digits in
  those fields leaves none in it).
- The CLI: its report file, its exit codes, `--out` inside a work tree or one that cannot be made refused before any
  call; the report holds no key but its own.
- The package's rules: the module imports the standard library, vhal_map, vhal_form and cockpit_table only; no other
  module of CI's mypy paths is named vhal_conformance; the files are LF only; the fixtures' timestamp fields are 0;
  the index names every fixture file; the README's section stands where it belongs.

Nothing here is a result: every value is a recorded reply's form, a design value of sdv/aaos or a hand case. Nothing
runs adb, starts an emulator or a container, or opens a socket.

What this does NOT show: anything on the emulator or the board (the value line after a set is the fake's own, and so
is the reply of each set, in the device's form), VTS itself, that the sampled values cover every value a row can hold,
any timing.
"""
from __future__ import annotations

import ast
import dataclasses
import json
import re
import sys
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
AAOS = REPO / "sdv" / "aaos"
FIXTURES = HERE / "fixtures" / "aaos" / "conformance"
TOOLING = REPO / ".github" / "workflows" / "tooling.yml"

_saved = sys.dont_write_bytecode
sys.dont_write_bytecode = True
if str(AAOS) not in sys.path:
    sys.path.insert(0, str(AAOS))
import cockpit_table as ct  # noqa: E402
import vhal_conformance as conf  # noqa: E402
import vhal_core as vcore  # noqa: E402
import vhal_form as vf  # noqa: E402
import vhal_map as vm  # noqa: E402

sys.dont_write_bytecode = _saved

SERIAL = "emulator-5554"
NET_SERIAL = "192.0.2.10:5555"     # RFC 5737 documentation address
TEMP = ct.TEMP_SET_ID
R_CHECKS = ("C1", "C2", "C3", "C4", "C5", "C7")
ENTRY_CHECKS = ("C1", "C2", "C3", "C4", "C5", "C6", "C7")
VALUE_TAIL = re.compile(r"Value: [^{}]*\}\Z")


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def hexid(pid: int) -> str:
    return "0x%08x" % pid


def entry_kind(pid: int) -> Optional[str]:
    for e in ct.ENTRIES:
        if e.prop_id == pid:
            return e.kind
    return None


def row_of(pid: int) -> Optional[vm.Row]:
    for r in vm.ROWS:
        if r.prop_id == pid:
            return r
    return None


class FakeDevice:
    """A fake adb: each call is an argv list; `adb -s SERIAL shell <args>` is answered from the fixtures, a set changes
    the fake's state, and a later get prints the fixture's line with its value replaced."""

    def __init__(self, serial: str = SERIAL) -> None:
        self.serial = serial
        self.calls: List[List[str]] = []
        self.argvs: List[object] = []
        self.configs: Dict[int, str] = {}
        self.lines: Dict[Tuple[int, int], str] = {}
        for e in ct.ENTRIES:
            self.configs[e.prop_id] = fixture("config-%s.txt" % hexid(e.prop_id))
            name = ("value-%s.txt" % hexid(e.prop_id) if e.area == 0
                    else "value-%s-area-0x%x.txt" % (hexid(e.prop_id), e.area))
            self.lines[(e.prop_id, e.area)] = fixture(name)
        for r in vm.ROWS:
            self.configs[r.prop_id] = fixture("config-%s.txt" % hexid(r.prop_id))
            self.lines[(r.prop_id, 0)] = fixture("value-%s.txt" % hexid(r.prop_id))
        self.initial = dict(self.lines)
        self.overrides: Dict[str, Tuple[int, str]] = {}
        self.set_output: Optional[str] = None    # printed by each set-property-value; None: the device's success line
        self.apply_sets = True
        self.readback: Callable[[str], str] = lambda text: text    # the value text a set leaves
        self.connect_rc = 0
        self.connect_text = "connected to %s\n" % serial
        # before(args): a reply that stands in for the fake's own (nothing applied), or None; it may raise.
        self.before: Optional[Callable[[List[str]], Optional[Tuple[int, str]]]] = None
        # after(args, reply): the reply printed once the fake has answered (and applied a set).
        self.after: Optional[Callable[[List[str], Tuple[int, str]], Tuple[int, str]]] = None

    def __call__(self, argv: List[str]) -> Tuple[int, str]:
        self.argvs.append(argv)
        assert type(argv) is list and all(type(a) is str for a in argv), argv
        if argv[1:2] == ["connect"]:
            assert argv == ["adb", "connect", self.serial]
            self.calls.append(argv)
            return self.connect_rc, self.connect_text
        assert argv[:4] == ["adb", "-s", self.serial, "shell"], argv
        args = argv[4:]
        self.calls.append(args)
        if self.before is not None:
            got = self.before(args)
            if got is not None:
                return got
        reply = self._answer(args)
        return self.after(args, reply) if self.after is not None else reply

    def _answer(self, args: List[str]) -> Tuple[int, str]:
        key = " ".join(args)
        if key in self.overrides:
            return self.overrides[key]
        if args[:3] == ["cmd", "car_service", "get-carpropertyconfig"] and len(args) == 4:
            return 0, self.configs[int(args[3], 16)]
        if args[:3] == ["cmd", "car_service", "get-property-value"] and len(args) in (4, 5):
            k = (int(args[3], 16), int(args[4], 16) if len(args) == 5 else 0)
            return 0, self.lines[k]
        if args[:3] == ["cmd", "car_service", "set-property-value"] and len(args) == 6:
            pid, area, text = int(args[3], 16), int(args[4], 16), args[5]
            kind = entry_kind(pid)
            if kind == "enum":
                shown = "UNIT(0x%x)" % int(text)
            elif kind == "bool":
                shown = {"true": "TRUE", "false": "FALSE"}[text]
            else:
                shown = "%s CELSIUS" % text
            self._store((pid, area), shown)
            return 0, self.set_output if self.set_output is not None else set_reply(self.lines[(pid, area)], text)
        if args[:2] == ["dumpsys", vm.SERVICE] and len(args) == 6 and args[2] == "--set":
            pid, flag, text = int(args[3], 16), args[4], args[5]
            r = row_of(pid)
            assert r is not None
            if flag == "-f":
                shown = repr(float(text))
            else:
                names = {v: n for n, v in vm.ENUMS[r.data_enum or ""].items()}
                shown = "%s(0x%x)" % (names.get(int(text), "X"), int(text))
            self._store((pid, 0), shown)
            return 0, vm.SUCCESS_PREFIX + hexid(pid) + "\n"
        raise AssertionError("unexpected call %r" % args)

    def _store(self, k: Tuple[int, int], shown: str) -> None:
        if self.apply_sets:
            line = self.lines[k].rstrip("\n")
            self.lines[k] = VALUE_TAIL.sub(lambda m: "Value: %s}" % self.readback(shown), line) + "\n"

    def state(self) -> Dict[Tuple[int, int], object]:
        """Each key's value as a number or a bool, whatever name the line gives it."""
        return {k: norm(line) for k, line in self.lines.items()}

    def sets(self) -> List[List[str]]:
        return [c for c in self.calls if "set-property-value" in c or "--set" in c]


def set_reply(line: str, text: str) -> str:
    """A passing set-property-value's reply in the device's form, its names taken from the value line of that id and
    area: `Property NAME(0x..) area ID AREA(0x..) is set to TEXT successfully`."""
    m = re.search(r"Property ID: ([A-Za-z0-9_]+\(0x[0-9a-f]+\)), Area ID: ([A-Za-z0-9_]+\(0x[0-9a-f]+\)),", line)
    assert m, line
    return "Property %s area ID %s is set to %s successfully\n" % (m.group(1), m.group(2), text)


def norm(line: str) -> object:
    m = re.search(r"Value: ([^{}]*)\}$", line.rstrip("\n"))
    assert m, line
    text = m.group(1)
    h = re.fullmatch(r"[A-Z_]+\(0x([0-9a-f]+)\)", text)
    if h:
        return int(h.group(1), 16)
    if text in ("TRUE", "FALSE"):
        return text == "TRUE"
    if re.fullmatch(r"-?\d+", text):
        return int(text)
    return float(text.split(" ")[0])


def run(dev: FakeDevice, form: vf.Form = vf.EMULATOR, serial: str = SERIAL) -> List[conf.Result]:
    return conf.check_device(serial, dev, form=form)


def verdicts(results: List[conf.Result]) -> Dict[Tuple[str, str], str]:
    out: Dict[Tuple[str, str], str] = {}
    for r in results:
        assert (r.row, r.check) not in out, (r.row, r.check)
        out[(r.row, r.check)] = r.verdict
    return out


def only(results: List[conf.Result], row: str, check: str) -> conf.Result:
    hits = [r for r in results if r.row == row and r.check == check]
    assert len(hits) == 1, (row, check, hits)
    return hits[0]


def bad(results: List[conf.Result]) -> Dict[Tuple[str, str], str]:
    return {k: v for k, v in verdicts(results).items() if v != conf.PASS}


# --- the rows ---------------------------------------------------------------------------------------------------------

def test_the_checked_rows_are_the_maps_rows_and_the_tables_entries():
    subs = conf.subjects()
    assert [s.name for s in subs] == [r.name for r in vf.EMULATOR.rows] + [e.key for e in ct.ENTRIES]
    assert {s.name for s in subs[:6]} == {r.name for r in vm.ROWS}
    for s in subs[:6]:
        assert s.checks == R_CHECKS, s
    for s in subs[6:]:
        assert s.checks == ENTRY_CHECKS, s
    assert len(subs) == 18


def test_the_expectations_are_the_rows_and_the_entries_fields():
    by_name = {s.name: s for s in conf.subjects()}
    for r in vm.ROWS:
        s = by_name[r.name]
        assert (s.prop_id, s.value_type, s.access, s.change_mode, s.areas) == (
            r.prop_id, r.vhal_type, r.access, r.change_mode, frozenset({0}))
    kinds = {"enum": "INT32", "bool": "BOOLEAN", "temp": "FLOAT"}
    for e in ct.ENTRIES:
        s = by_name[e.key]
        areas = frozenset(x.area for x in ct.ENTRIES if x.prop_id == e.prop_id)
        assert (s.prop_id, s.area, s.value_type, s.access, s.change_mode, s.areas) == (
            e.prop_id, e.area, kinds[e.kind], "READ_WRITE", "ON_CHANGE", areas)
    assert by_name["0x15600503:0x1"].areas == frozenset({0x1, 0x4, 0x10, 0x40, 0x20})


def test_an_entry_added_to_the_table_adds_its_checks(monkeypatch):
    extra = ct.Entry("0x11400606", "A MADE-UP ENTRY", 0x11400606, 0, "enum", (0x1, 0x2), True)
    dev = FakeDevice()
    monkeypatch.setattr(ct, "ENTRIES", ct.ENTRIES + (extra,))
    subs = conf.subjects()
    assert subs[-1].name == "0x11400606" and subs[-1].checks == ENTRY_CHECKS
    dev.overrides["cmd car_service get-carpropertyconfig 0x11400606"] = (0, "")
    dev.overrides["cmd car_service get-property-value 0x11400606"] = (0, "")
    got = verdicts(run(dev))
    assert ("0x11400606", "C1") in got and got[("0x11400606", "C1")] == conf.UNRUN


# --- a clean device ---------------------------------------------------------------------------------------------------

def test_a_clean_device_passes_every_check():
    dev = FakeDevice()
    results = run(dev)
    got = verdicts(results)
    assert set(got) == {(s.name, c) for s in conf.subjects() for c in s.checks}
    assert bad(results) == {}
    assert conf.run_verdict(results) == conf.PASS
    assert conf.EXIT_CODES[conf.PASS] == 0


def test_the_board_form_on_a_network_serial_connects_first_and_passes():
    dev = FakeDevice(NET_SERIAL)
    results = run(dev, form=vf.form_named("board"), serial=NET_SERIAL)
    assert dev.calls[0] == ["adb", "connect", NET_SERIAL]
    assert conf.run_verdict(results) == conf.PASS


def test_a_failed_connect_leaves_every_check_unrun_and_asks_nothing():
    dev = FakeDevice(NET_SERIAL)
    dev.connect_rc = 1
    results = run(dev, form=vf.form_named("board"), serial=NET_SERIAL)
    assert dev.calls == [["adb", "connect", NET_SERIAL]]
    assert {r.verdict for r in results} == {conf.UNRUN}
    assert conf.run_verdict(results) == conf.INCOMPLETE


# --- C1 listed --------------------------------------------------------------------------------------------------------

def test_c1_a_config_that_prints_nothing_is_unrun_never_pass():
    dev = FakeDevice()
    dev.configs[0x11600207] = ""
    results = run(dev)
    assert only(results, "R1", "C1").verdict == conf.UNRUN
    assert all(only(results, "R1", c).verdict == conf.UNRUN for c in ("C2", "C3", "C4", "C5"))
    assert conf.run_verdict(results) == conf.INCOMPLETE


def test_c1_a_property_line_of_another_id_that_starts_with_the_rows_fails():
    dev = FakeDevice()
    dev.configs[0x11600207] = dev.configs[0x11600207].replace("(0x11600207)", "(0x116002071)")
    results = run(dev)
    assert only(results, "R1", "C1").verdict == conf.FAIL
    assert conf.run_verdict(results) == conf.FAIL


def test_c1_two_property_lines_fail_even_when_the_first_is_the_rows():
    dev = FakeDevice()
    dev.configs[0x11600207] = dev.configs[0x11600207] + dev.configs[0x11600208]
    results = run(dev)
    assert only(results, "R1", "C1").verdict == conf.FAIL


def test_c1_a_property_line_of_another_id_alone_fails():
    dev = FakeDevice()
    dev.configs[0x1140050e] = dev.configs[0x11400600]
    results = run(dev)
    assert only(results, "0x1140050e", "C1").verdict == conf.FAIL


# --- C2 to C5 ---------------------------------------------------------------------------------------------------------

def tamper(dev: FakeDevice, pid: int, old: str, new: str, count: int = 1) -> None:
    text = dev.configs[pid]
    assert old in text, (old, text)
    dev.configs[pid] = text.replace(old, new, count)


def test_c2_a_value_type_other_than_the_rows_fails():
    dev = FakeDevice()
    tamper(dev, 0x11600207, "valueType:FLOAT(0x600000)", "valueType:INT32(0x400000)")
    tamper(dev, 0x11200604, "valueType:BOOLEAN(0x200000)", "valueType:INT32(0x400000)")
    results = run(dev)
    assert bad(results) == {("R1", "C2"): conf.FAIL, ("0x11200604", "C2"): conf.FAIL}


def test_c3_an_access_other_than_the_rows_fails():
    dev = FakeDevice()
    tamper(dev, 0x11400400, "    access:READ(0x1)", "    access:READ_WRITE(0x3)")
    tamper(dev, 0x11400600, "    access:READ_WRITE(0x3)", "    access:READ(0x1)")
    results = run(dev)
    assert bad(results) == {("R4", "C3"): conf.FAIL, ("0x11400600", "C3"): conf.FAIL}


def test_c3_an_areas_access_other_than_the_rows_fails():
    dev = FakeDevice()
    tamper(dev, TEMP, "areaId:ROW_2_RIGHT(0x40), access:READ_WRITE(0x3)", "areaId:ROW_2_RIGHT(0x40), access:READ(0x1)")
    results = run(dev)
    assert {k[1] for k in bad(results)} == {"C3"}
    assert ("0x15600503:0x40", "C3") in bad(results)


def test_c4_a_change_mode_other_than_the_rows_fails():
    dev = FakeDevice()
    tamper(dev, 0x11600209, "changeMode:CONTINUOUS(0x2)", "changeMode:ON_CHANGE(0x1)")
    tamper(dev, 0x11400605, "changeMode:ON_CHANGE(0x1)", "changeMode:CONTINUOUS(0x2)")
    results = run(dev)
    assert bad(results) == {("R3", "C4"): conf.FAIL, ("0x11400605", "C4"): conf.FAIL}


def _only_check_fails(pid: int, check: str, pattern: str, repl: str) -> None:
    dev = FakeDevice()
    dev.configs[pid] = re.sub(pattern, repl, dev.configs[pid], count=1)
    results = run(dev)
    want = {(s.name, check) for s in conf.subjects() if s.prop_id == pid}
    assert want
    got = bad(results)
    assert set(got) == want, got
    assert all(v == conf.FAIL for v in got.values()), got


@pytest.mark.parametrize("pid", [r.prop_id for r in vm.ROWS] + list(ct.PROP_IDS))
def test_c2_each_row_and_entry_fails_alone(pid):
    _only_check_fails(pid, "C2", r"valueType:[A-Z0-9_]+\(0x[0-9a-f]+\)", "valueType:STRING(0x100000)")


@pytest.mark.parametrize("pid", [r.prop_id for r in vm.ROWS] + list(ct.PROP_IDS))
def test_c4_each_row_and_entry_fails_alone(pid):
    _only_check_fails(pid, "C4", r"changeMode:[A-Z0-9_]+\(0x[0-9a-f]+\)", "changeMode:STATIC(0x0)")


def drop_line(text: str, mark: str) -> str:
    lines = text.split("\n")
    hit = [ln for ln in lines if mark in ln]
    assert len(hit) == 1, mark
    return "\n".join(ln for ln in lines if mark not in ln)


def test_c5_an_area_missing_fails():
    dev = FakeDevice()
    dev.configs[TEMP] = drop_line(dev.configs[TEMP], "areaId:ROW_2_CENTER(0x20)")
    results = run(dev)
    for e in ct.ENTRIES:
        if e.prop_id == TEMP:
            assert only(results, e.key, "C5").verdict == conf.FAIL
    assert only(results, "0x15600503:0x20", "C6").verdict != conf.PASS


def test_c5_an_area_added_fails():
    dev = FakeDevice()
    extra = "        areaId:ROW_3_LEFT(0x100), access:READ_WRITE(0x3), f min:16.000000, f max:28.000000, i min:0, " \
            "i max:0, i64 min:0, i64 max:0\n"
    dev.configs[TEMP] = dev.configs[TEMP] + extra
    results = run(dev)
    assert {k for k in bad(results)} == {(e.key, "C5") for e in ct.ENTRIES if e.prop_id == TEMP}


def test_c5_a_global_property_in_an_area_fails():
    dev = FakeDevice()
    tamper(dev, 0x11400e03, "areaId:GLOBAL(0x0)", "areaId:ROW_1_LEFT(0x1)")
    tamper(dev, 0x11400602, "areaId:GLOBAL(0x0)", "areaId:ROW_1_LEFT(0x1)")
    results = run(dev)
    assert bad(results) == {("R6", "C5"): conf.FAIL, ("0x11400602", "C5"): conf.FAIL}


# --- C6 range ---------------------------------------------------------------------------------------------------------

def test_c6_a_config_array_that_is_a_subset_fails():
    dev = FakeDevice()
    tamper(dev, 0x11400602, "configArray:[112, 113, 114]", "configArray:[112, 113]")
    results = run(dev)
    assert bad(results) == {("0x11400602", "C6"): conf.FAIL}


def test_c6_a_config_array_that_is_a_superset_fails():
    dev = FakeDevice()
    tamper(dev, 0x11400600, "configArray:[35, 36]", "configArray:[35, 36, 37]")
    tamper(dev, 0x11200604, "configArray:[]", "configArray:[1]")
    results = run(dev)
    assert bad(results) == {("0x11400600", "C6"): conf.FAIL, ("0x11200604", "C6"): conf.FAIL}


def test_c6_a_config_array_in_another_order_passes():
    dev = FakeDevice()
    tamper(dev, 0x11400603, "configArray:[96, 100, 101]", "configArray:[101, 96, 100]")
    assert bad(run(dev)) == {}


def test_c6_a_well_formed_temperature_grid_other_than_the_tables_passes_and_c7_steps_by_it():
    # C6 judges the vehicle's grid for form, never against TEMP_GRID
    dev = FakeDevice()
    tamper(dev, TEMP, "configArray:[160, 280, 5,", "configArray:[160, 280, 10,")
    results = run(dev)
    assert bad(results) == {}
    assert [c[5] for c in calls_for(dev, TEMP, 0x4) if c[2] == "set-property-value"] == ["18.0", "17.0"]


def test_c6_an_areas_f_min_or_f_max_other_than_the_grids_ends_fails():
    dev = FakeDevice()
    tamper(dev, TEMP, "areaId:ROW_1_RIGHT(0x4), access:READ_WRITE(0x3), f min:16.000000",
           "areaId:ROW_1_RIGHT(0x4), access:READ_WRITE(0x3), f min:15.500000")
    tamper(dev, TEMP, "areaId:ROW_2_LEFT(0x10), access:READ_WRITE(0x3), f min:16.000000, f max:28.000000",
           "areaId:ROW_2_LEFT(0x10), access:READ_WRITE(0x3), f min:16.000000, f max:30.000000")
    results = run(dev)
    assert bad(results) == {(k, c): v for k in ("0x15600503:0x4", "0x15600503:0x10")
                            for c, v in (("C6", conf.FAIL), ("C7", conf.UNRUN))}
    r = only(results, "0x15600503:0x4", "C6")
    assert (r.expected, r.printed) == ("f min 16.0 f max 28.0", "f min 15.5 f max 28.0")


# --- the vehicle's grid ---------------------------------------------------------------------------------------------

TEMP_KEYS = [e.key for e in ct.ENTRIES if e.prop_id == TEMP]
IMPL_CURRENT = "config17-0x15600503.txt"     # Google's 16968706: AOSP's impl/current config, as car_service printed it


def temps_at(dev: FakeDevice, text: str, areas: Tuple[int, ...] = (0x1, 0x4, 0x10, 0x40, 0x20)) -> None:
    """Each of those temperature areas reads `text` CELSIUS from the start."""
    for a in areas:
        k = (TEMP, a)
        dev.lines[k] = VALUE_TAIL.sub("Value: %s CELSIUS}" % text, dev.lines[k].rstrip("\n")) + "\n"
    dev.initial = dict(dev.lines)


def impl_current(dev: FakeDevice) -> FakeDevice:
    dev.configs[TEMP] = fixture(IMPL_CURRENT)
    return dev


def temp_sets(dev: FakeDevice, area: int = 0x4) -> List[str]:
    return [c[5] for c in calls_for(dev, TEMP, area) if c[2] == "set-property-value"]


@pytest.mark.parametrize("arr,grid", [
    ([160, 280, 5], (160, 280, 5)),
    ([160, 280, 5, 608, 824, 9], (160, 280, 5)),
    ([175, 325, 5, 600, 900, 10], (175, 325, 5)),
    ([160, 280, 3], (160, 280, 3)),
    ([-400, 400, 5], (-400, 400, 5)),
], ids=["three", "impl-3", "impl-current", "step-3", "negative-lo"])
def test_g1_g2_a_well_formed_config_array_gives_its_celsius_triple(arr, grid):
    assert conf.vehicle_grid(arr) == grid


@pytest.mark.parametrize("arr", [
    None, [], [160, 280], [160, 280, 5, 608], [160, 280, 5, 608, 824, 9, 1],
    [160, 280, 5, 608, 824, 9, 160, 280, 5], [160, 280, 0], [160, 280, -5], [280, 160, 5], [160, 160, 5], [160, 283, 5],
    [160, 280, 5, 608, 824, 0], [160, 280, 5, 824, 608, 9], [160, 280, 5, 608, 824, 7], [160, 280, 5, 608, 608, 9],
], ids=["none", "empty", "two", "four", "seven", "nine-well-formed", "step-0", "step-negative", "lo-above-hi",
        "lo-equals-hi",
        "span-not-a-multiple", "f-step-0", "f-lo-above-hi", "f-span-not-a-multiple", "f-lo-equals-hi"])
def test_g1_g2_a_config_array_not_well_formed_gives_no_grid(arr):
    assert conf.vehicle_grid(arr) is None


@pytest.mark.parametrize("arr", ["[160, 280]", "[160, 280, 5, 608]", "[160, 280, 5, 608, 824, 9, 1]",
                                 "[160, 280, 5, 608, 824, 9, 160, 280, 5]", "[160, 280, 0]",
                                 "[160, 280, -5]", "[280, 160, 5]", "[160, 283, 5]", "[160, 280, 5, 608, 824, 7]"],
                         ids=["two", "four", "seven", "nine", "step-0", "step-negative", "lo-above-hi", "span",
                              "f-triple"])
def test_c6_a_temperature_config_array_not_well_formed_fails_and_c7_is_unrun_with_nothing_set(arr):
    dev = FakeDevice()
    tamper(dev, TEMP, "configArray:[160, 280, 5, 608, 824, 9]", "configArray:%s" % arr)
    results = run(dev)
    want = {(k, "C6"): conf.FAIL for k in TEMP_KEYS}
    want.update({(k, "C7"): conf.UNRUN for k in TEMP_KEYS})
    assert bad(results) == want
    r = only(results, "0x15600503:0x1", "C6")
    assert (r.expected, r.printed) == ("a well-formed configArray", arr)
    assert only(results, "0x15600503:0x1", "C7").why == "no grid in the config"
    assert not any(c[3] == hexid(TEMP) for c in dev.sets())
    assert not any(c[3] == hexid(TEMP) for c in dev.calls if c[2:3] == ["get-property-value"])


def test_c6_an_impl_current_fahrenheit_triple_not_well_formed_fails_and_c7_is_unrun():
    dev = impl_current(FakeDevice())
    temps_at(dev, "18.5")
    tamper(dev, TEMP, "configArray:[175, 325, 5, 600, 900, 10]", "configArray:[175, 325, 5, 600, 900, 7]")
    results = run(dev)
    want = {(k, "C6"): conf.FAIL for k in TEMP_KEYS}
    want.update({(k, "C7"): conf.UNRUN for k in TEMP_KEYS})
    assert bad(results) == want
    assert only(results, "0x15600503:0x1", "C6").printed == "[175, 325, 5, 600, 900, 7]"


def test_c6_and_c7_pass_on_impl_current_as_car_service_printed_it():
    # Google's 16968706 (impl/current, as car_service printed it): every area's limits equal the configArray's ends
    dev = impl_current(FakeDevice())
    temps_at(dev, "18.5")
    results = run(dev)
    assert bad(results) == {}
    assert temp_sets(dev) == ["19.0", "18.5"]
    assert dev.state() == {k: norm(v) for k, v in dev.initial.items()}


@pytest.mark.parametrize("config,start,trial", [
    ("impl-3", "16.0", "16.5"), ("impl-3", "22.0", "22.5"), ("impl-3", "27.5", "28.0"), ("impl-3", "28.0", "27.5"),
    ("impl-current", "17.5", "18.0"), ("impl-current", "25.0", "25.5"), ("impl-current", "32.0", "32.5"),
    ("impl-current", "32.5", "32.0"),
    ("step-3", "16.0", "16.3"), ("step-3", "22.0", "22.3"), ("step-3", "27.7", "28.0"), ("step-3", "28.0", "27.7"),
], ids=["3-bottom", "3-middle", "3-one-below-top", "3-top", "current-bottom", "current-middle", "current-one-below-top",
        "current-top", "3s-bottom", "3s-middle", "3s-one-below-top", "3s-top"])
def test_c7_the_trial_value_is_one_step_up_or_one_down_at_the_top_of_the_vehicles_grid(config, start, trial):
    # mutants: the step down at the top goes up; the grid's top taken as off the grid; TEMP_GRID's step and ends, not
    # the vehicle's
    dev = FakeDevice()
    if config == "impl-current":
        impl_current(dev)
    if config == "step-3":
        tamper(dev, TEMP, "configArray:[160, 280, 5,", "configArray:[160, 280, 3,")
    temps_at(dev, start)
    results = run(dev)
    assert temp_sets(dev) == [trial, start]
    assert bad(results) == {}


def test_c7_a_first_value_on_temp_grid_but_off_the_vehicles_fails_and_is_never_set():
    # 30.0 and 32.5 are on TEMP_GRID but above the emulator's 28.0
    dev = FakeDevice()
    temps_at(dev, "18.5")
    temps_at(dev, "30.0", (0x4,))
    temps_at(dev, "32.5", (0x20,))
    assert ct.temp_on_grid(30.0) and ct.temp_on_grid(32.5)
    results = run(dev)
    assert bad(results) == {("0x15600503:0x4", "C7"): conf.FAIL, ("0x15600503:0x20", "C7"): conf.FAIL}
    r = only(results, "0x15600503:0x4", "C7")
    assert (r.expected, r.printed) == ("a value on the vehicle's grid", "30.0 CELSIUS")
    assert temp_sets(dev) == []


def test_c7_a_first_value_on_the_vehicles_grid_but_off_temp_grid_passes():
    # the emulator's grid, 16.0 to 28.0: 16.0 is on it and below the table's 17.5
    dev = FakeDevice()
    temps_at(dev, "18.5")
    temps_at(dev, "16.0", (0x4, 0x40))
    results = run(dev)
    assert bad(results) == {}
    assert temp_sets(dev) == ["16.5", "16.0"]
    assert not ct.temp_on_grid(16.0)


def test_c7_a_grid_of_step_3_holds_its_values_as_binary32():
    dev = FakeDevice()
    tamper(dev, TEMP, "configArray:[160, 280, 5,", "configArray:[160, 280, 3,")
    temps_at(dev, "16.3")
    temps_at(dev, "28.0", (0x1,))
    temps_at(dev, "16.5", (0x40,))
    results = run(dev)
    assert bad(results) == {("0x15600503:0x40", "C7"): conf.FAIL}
    assert temp_sets(dev) == ["16.6", "16.3"]
    assert temp_sets(dev, 0x1) == ["27.7", "28.0"]


@pytest.mark.parametrize("value,tenths", [
    (vm.f32(16.3), 163), (vm.f32(16.6), 166), (vm.f32(28.0), 280), (vm.f32(16.0), 160), (16.3, 163),
    (vm.f32(16.5), None), (vm.f32(15.7), None), (vm.f32(28.3), None), (float("nan"), None), (float("inf"), None),
    (1e308, None), (-1e308, None),
], ids=["16.3", "16.6", "top", "bottom", "a-double-of-that-binary32", "off-the-lattice", "below", "above", "nan", "inf",
        "beyond-binary32", "beyond-binary32-negative"])
def test_g4_a_value_is_on_the_grid_only_as_t_over_10_in_binary32(value, tenths):
    assert conf.grid_tenths((160, 280, 3), value) == tenths


def test_g4_a_value_one_binary32_step_off_a_grid_point_is_off_the_grid():
    import struct
    v = vm.f32(16.3)
    bits = struct.unpack("<I", struct.pack("<f", v))[0]
    for b in (bits - 1, bits + 1):
        near = struct.unpack("<f", struct.pack("<I", b))[0]
        assert conf.grid_tenths((160, 280, 3), near) is None
    assert conf.grid_tenths((160, 280, 3), -0.0) is None and conf.grid_tenths((-30, 30, 3), 0.0) == 0
    assert conf.grid_tenths((160, 280, 5), 17) is None      # an int is not a temperature value


def test_c6_an_area_with_no_limits_is_not_judged():
    # an area whose f min and f max are both 0.0 takes the configArray's triple; one of them 0.0 is judged
    dev = FakeDevice()
    tamper(dev, TEMP, "(0x4), access:READ_WRITE(0x3), f min:16.000000, f max:28.000000",
           "(0x4), access:READ_WRITE(0x3), f min:0.000000, f max:0.000000")
    tamper(dev, TEMP, "(0x10), access:READ_WRITE(0x3), f min:16.000000, f max:28.000000",
           "(0x10), access:READ_WRITE(0x3), f min:0.000000, f max:28.000000")
    tamper(dev, TEMP, "(0x40), access:READ_WRITE(0x3), f min:16.000000, f max:28.000000",
           "(0x40), access:READ_WRITE(0x3), f min:16.000000, f max:0.000000")
    # equal limits that are not both 0.0 are judged: 28.0 and 28.0, 16.0 and 16.0 disagree with the configArray
    tamper(dev, TEMP, "(0x1), access:READ_WRITE(0x3), f min:16.000000, f max:28.000000",
           "(0x1), access:READ_WRITE(0x3), f min:28.000000, f max:28.000000")
    tamper(dev, TEMP, "(0x20), access:READ_WRITE(0x3), f min:16.000000, f max:28.000000",
           "(0x20), access:READ_WRITE(0x3), f min:16.000000, f max:16.000000")
    results = run(dev)
    assert bad(results) == {(k, c): v for k in ("0x15600503:0x10", "0x15600503:0x40", "0x15600503:0x1",
                                                "0x15600503:0x20")
                            for c, v in (("C6", conf.FAIL), ("C7", conf.UNRUN))}
    assert temp_sets(dev) == ["17.5", "17.0"]     # 0x4, both 0.0: stepped by the configArray's triple


def test_c6_the_area_limits_are_compared_as_binary32_never_as_doubles():
    # 16.100001 and 16.1 are one binary32; 16.100003 is the next one up
    dev = FakeDevice()
    tamper(dev, TEMP, "configArray:[160, 280, 5,", "configArray:[161, 281, 5,")
    tamper(dev, TEMP, "f min:16.000000, f max:28.000000", "f min:16.100001, f max:28.100000", count=5)
    temps_at(dev, "17.1")
    tamper(dev, TEMP, "(0x4), access:READ_WRITE(0x3), f min:16.100001",
           "(0x4), access:READ_WRITE(0x3), f min:16.100003")
    results = run(dev)
    assert bad(results) == {("0x15600503:0x4", "C6"): conf.FAIL, ("0x15600503:0x4", "C7"): conf.UNRUN}
    assert temp_sets(dev, 0x1) == ["17.6", "17.1"]


def test_c6_an_area_limit_off_the_ends_fails_on_impl_current_too():
    dev = impl_current(FakeDevice())
    temps_at(dev, "18.5")
    tamper(dev, TEMP, "(0x20), access:READ_WRITE(0x3), f min:17.500000, f max:32.500000",
           "(0x20), access:READ_WRITE(0x3), f min:17.500000, f max:28.000000")
    results = run(dev)
    assert bad(results) == {("0x15600503:0x20", "C6"): conf.FAIL, ("0x15600503:0x20", "C7"): conf.UNRUN}
    r = only(results, "0x15600503:0x20", "C6")
    assert (r.expected, r.printed) == ("f min 17.5 f max 32.5", "f min 17.5 f max 28.0")


def test_c7_a_temperature_whose_config_fails_c1_is_unrun_and_never_set():
    # no grid from C6 when C1 failed: the config's first block is not taken
    dev = FakeDevice()
    dev.configs[TEMP] = dev.configs[TEMP] + dev.configs[0x11400600]
    results = run(dev)
    for k in TEMP_KEYS:
        assert only(results, k, "C1").verdict == conf.FAIL
        assert only(results, k, "C7").verdict == conf.UNRUN
    assert not any(c[3] == hexid(TEMP) for c in dev.sets())


@pytest.mark.parametrize("reply", [(0, ""), (1, None)], ids=["empty", "exit-1-with-its-text"])
def test_c7_a_temperature_whose_config_is_unrun_is_unrun_and_never_set(reply):
    dev = FakeDevice()
    rc, text = reply
    dev.overrides["cmd car_service get-carpropertyconfig %s" % hexid(TEMP)] = (rc, dev.configs[TEMP] if text is None
                                                                               else text)
    results = run(dev)
    assert {only(results, k, "C7").verdict for k in TEMP_KEYS} == {conf.UNRUN}
    assert not any(c[3] == hexid(TEMP) for c in dev.sets())


def test_c7_takes_the_grid_from_the_config_already_read():
    dev = FakeDevice()
    run(dev)
    asked = [c for c in dev.calls if c[2:3] == ["get-carpropertyconfig"] and c[3] == hexid(TEMP)]
    assert len(asked) == 1


def test_an_area_whose_limits_fail_g3_has_no_grid_so_c7_is_unrun_with_nothing_read_or_set():
    # the grid is per area: C7 never steps an area whose limits C6 judged inconsistent
    dev = FakeDevice()
    tamper(dev, TEMP, "f min:16.000000, f max:28.000000", "f min:17.000000, f max:28.000000", count=5)
    results = run(dev)
    want = {(k, "C6"): conf.FAIL for k in TEMP_KEYS}
    want.update({(k, "C7"): conf.UNRUN for k in TEMP_KEYS})
    assert bad(results) == want
    assert only(results, "0x15600503:0x4", "C7").why == "no grid in the config"
    assert not any(c[3] == hexid(TEMP) for c in dev.sets())
    assert not any(c[3] == hexid(TEMP) for c in dev.calls if c[2:3] == ["get-property-value"])


def test_only_the_area_whose_limits_fail_g3_loses_its_grid():
    # a first value at the configArray's top but past the area's own printed f max is never stepped
    dev = FakeDevice()
    tamper(dev, TEMP, "configArray:[160, 280, 5, 608, 824, 9]", "configArray:[160, 280, 5]")
    tamper(dev, TEMP, "(0x4), access:READ_WRITE(0x3), f min:16.000000, f max:28.000000",
           "(0x4), access:READ_WRITE(0x3), f min:16.000000, f max:25.000000")
    temps_at(dev, "25.0")
    results = run(dev)
    assert bad(results) == {("0x15600503:0x4", "C6"): conf.FAIL, ("0x15600503:0x4", "C7"): conf.UNRUN}
    assert calls_for(dev, TEMP, 0x4) == []
    assert temp_sets(dev, 0x1) == ["25.5", "25.0"]


def test_an_area_not_listed_still_takes_the_config_arrays_triple_in_c7():
    # an area not listed has no limits to disagree with the grid, so C6 is UNRUN and C7 steps
    dev = FakeDevice()
    dev.configs[TEMP] = "\n".join(ln for ln in dev.configs[TEMP].split("\n") if "(0x4)" not in ln)
    results = run(dev)
    assert only(results, "0x15600503:0x4", "C6").verdict == conf.UNRUN
    assert only(results, "0x15600503:0x4", "C7").verdict == conf.PASS
    assert temp_sets(dev) == ["17.5", "17.0"]


def test_c6_a_config_array_not_well_formed_fails_before_an_area_not_listed_is_unrun():
    # the order: the configArray is judged before the area
    dev = FakeDevice()
    dev.configs[TEMP] = "\n".join(ln for ln in dev.configs[TEMP].split("\n") if "(0x4)" not in ln)
    tamper(dev, TEMP, "configArray:[160, 280, 5, 608, 824, 9]", "configArray:[160, 280, 0]")
    r = only(run(dev), "0x15600503:0x4", "C6")
    assert (r.verdict, r.expected) == (conf.FAIL, "a well-formed configArray")


def test_an_area_line_not_of_the_form_leaves_c5_and_c6_unrun_and_c7_steps_by_the_triple():
    # area_grid gives no grid when an areaId line is not of the form: that behaviour is pinned
    dev = FakeDevice()
    old = "areaId:ROW_2_CENTER(0x20), access:READ_WRITE(0x3), f min"
    assert old in dev.configs[TEMP]
    dev.configs[TEMP] = dev.configs[TEMP].replace(old, old[:-5] + "g min")
    results = run(dev)
    assert only(results, "0x15600503:0x4", "C5").verdict == conf.UNRUN
    assert only(results, "0x15600503:0x4", "C6").verdict == conf.UNRUN
    assert only(results, "0x15600503:0x4", "C7").verdict == conf.PASS
    assert temp_sets(dev) == ["17.5", "17.0"]


def test_c6_a_malformed_temperature_config_array_fails_even_when_the_entrys_area_is_not_listed():
    # FAIL comes first: the order holds for an area not listed too
    dev = FakeDevice()
    dev.configs[TEMP] = drop_line(dev.configs[TEMP], "areaId:ROW_2_CENTER(0x20)")
    tamper(dev, TEMP, "configArray:[160, 280, 5, 608, 824, 9]", "configArray:[160, 280, 0, 608, 824, 9]")
    r = only(run(dev), "0x15600503:0x20", "C6")
    assert (r.verdict, r.expected) == (conf.FAIL, "a well-formed configArray")


def test_a_temperature_with_no_grid_has_no_trial_value():
    # never an assert: trial_values gives nothing to set when it is handed no grid
    s = next(s for s in conf.subjects() if s.name == "0x15600503:0x4")
    assert conf.Checker(SERIAL, FakeDevice()).trial_values(s, vm.f32(22.0), None) == []


# --- C7 round trip ----------------------------------------------------------------------------------------------------

def calls_for(dev: FakeDevice, pid: int, area: int) -> List[List[str]]:
    hid = hexid(pid)
    out = []
    for c in dev.calls:
        if c[:2] == ["cmd", "car_service"] and c[2] in ("get-property-value", "set-property-value") and c[3] == hid:
            a = int(c[4], 16) if len(c) > 4 else 0
            if a == area:
                out.append(c)
    return out


def test_c7_a_settable_entry_is_read_set_read_set_back_and_read():
    dev = FakeDevice()
    run(dev)
    seq = calls_for(dev, 0x1140050e, 0)
    assert seq == [
        ["cmd", "car_service", "get-property-value", "0x1140050e"],
        ["cmd", "car_service", "set-property-value", "0x1140050e", "0", "48"],
        ["cmd", "car_service", "get-property-value", "0x1140050e"],
        ["cmd", "car_service", "set-property-value", "0x1140050e", "0", "49"],
        ["cmd", "car_service", "get-property-value", "0x1140050e"],
    ]
    seq = calls_for(dev, TEMP, 0x4)
    assert [c[2] for c in seq] == ["get-property-value", "set-property-value", "get-property-value",
                                   "set-property-value", "get-property-value"]
    assert [c[5] for c in seq if c[2] == "set-property-value"] == ["17.5", "17.0"]
    assert seq[1][4] == "0x4"
    seq = calls_for(dev, 0x11200604, 0)
    assert [c[5] for c in seq if c[2] == "set-property-value"] == ["false", "true"]


def test_c7_the_device_is_left_as_it_was():
    dev = FakeDevice()
    run(dev)
    assert dev.state() == {k: norm(v) for k, v in dev.initial.items()}


def test_c7_a_report_only_entry_is_read_and_never_set():
    dev = FakeDevice()
    results = run(dev)
    for e in ct.ENTRIES:
        seq = calls_for(dev, e.prop_id, e.area)
        if not e.settable:
            assert [c[2] for c in seq] == ["get-property-value"], e.key
        assert only(results, e.key, "C7").verdict == conf.PASS
    assert not any(c[3] == "0x11400605" for c in dev.sets())
    assert not any(c[3] == hexid(TEMP) and int(c[4], 16) in (0x10, 0x40, 0x20) for c in dev.sets())


def test_c7_a_report_only_value_off_the_table_fails():
    dev = FakeDevice()
    dev.lines[(0x11400605, 0)] = dev.lines[(0x11400605, 0)].replace("Value: 144}", "Value: 146}")
    dev.lines[(TEMP, 0x20)] = dev.lines[(TEMP, 0x20)].replace("Value: 17.0 CELSIUS}", "Value: 17.2 CELSIUS}")
    results = run(dev)
    assert bad(results) == {("0x11400605", "C7"): conf.FAIL, ("0x15600503:0x20", "C7"): conf.FAIL}


def test_c7_a_read_back_that_differs_fails():
    dev = FakeDevice()
    dev.readback = lambda text: "UNIT(0x23)" if text == "UNIT(0x30)" else text
    results = run(dev)
    assert bad(results) == {("0x1140050e", "C7"): conf.FAIL}
    r = only(results, "0x1140050e", "C7")
    assert r.expected and r.printed and r.expected != r.printed


def test_c7_a_set_that_never_applies_fails():
    dev = FakeDevice()
    dev.apply_sets = False
    results = run(dev)
    want = {(e.key, "C7") for e in ct.ENTRIES if e.settable} | {(r.name, "C7") for r in vm.ROWS}
    assert set(bad(results)) == want
    assert set(bad(results).values()) == {conf.FAIL}


def test_c7_a_set_that_prints_a_failure_string_fails_though_the_value_reads_back():
    dev = FakeDevice()
    dev.set_output = "Failed to set property: IllegalArgumentException\n"
    results = run(dev)
    want = {(e.key, "C7"): conf.FAIL for e in ct.ENTRIES if e.settable}
    assert bad(results) == want


def test_c7_a_failed_read_back_stands_though_the_restore_passes():
    dev = FakeDevice()
    flips = []

    def once(text: str) -> str:
        if text == "UNIT(0x30)" and not flips:     # the first set of 0x1140050e only
            flips.append(text)
            return "UNIT(0x23)"
        return text
    dev.readback = once
    results = run(dev)
    assert bad(results) == {("0x1140050e", "C7"): conf.FAIL}
    assert dev.state()[(0x1140050e, 0)] == norm(dev.initial[(0x1140050e, 0)])


# The hand-written fixtures' first values of R1-R6 (value-<id>.txt).
ORIGINAL: Dict[str, vm.Value] = {"R1": 0.0, "R2": 0.0, "R3": 0.0, "R4": vm.VEHICLE_GEAR["GEAR_PARK"],
                                 "R5": vm.VEHICLE_GEAR["GEAR_PARK"], "R6": vm.VEHICLE_LIGHT_STATE["OFF"]}


def test_c7_the_bridges_rows_are_set_by_its_own_command_text_and_restored():
    dev = FakeDevice()
    results = run(dev)
    for r in vm.ROWS:
        sets = [c for c in dev.sets() if c[3] == hexid(r.prop_id)]
        if r.vhal_type == "FLOAT":
            values = list(conf.DESIGN_VALUES[r.name])
        else:
            values = [vm.ENUMS[r.data_enum or ""][w] for w in r.writes]
        assert [" ".join(c) for c in sets[:-1]] == [vm.set_command(r, v) for v in values], r.name
        assert " ".join(sets[-1]) == vm.set_command(r, ORIGINAL[r.name]), r.name
        assert only(results, r.name, "C7").verdict == conf.PASS
    assert dev.state() == {k: norm(v) for k, v in dev.initial.items()}
    assert conf.DESIGN_VALUES["R1"][0] == 0.0 and any(v > 0 for v in conf.DESIGN_VALUES["R1"])
    assert any(v < 0 for v in conf.DESIGN_VALUES["R1"]) and any(v < 0 for v in conf.DESIGN_VALUES["R3"])
    assert any(v > 0 for v in conf.DESIGN_VALUES["R2"])
    assert set(conf.DESIGN_VALUES) == {r.name for r in vm.ROWS if r.vhal_type == "FLOAT"}


def test_c7_a_float_read_back_with_its_sign_lost_fails():
    dev = FakeDevice()
    dev.readback = lambda text: text.lstrip("-")
    results = run(dev)
    assert bad(results) == {("R1", "C7"): conf.FAIL, ("R3", "C7"): conf.FAIL}


def test_c7_a_debug_set_that_reports_failure_fails():
    dev = FakeDevice()
    dev.overrides[vm.set_command(vm.row("R5"), vm.VEHICLE_GEAR["GEAR_3"])] = (
        0, "failed to set property 0x11400401: made-up reason\n")
    results = run(dev)
    assert bad(results) == {("R5", "C7"): conf.FAIL}


# --- UNRUN ------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("reply", [(0, ""), (1, "made-up error text\n"), (0, "No property 0x11400600\n"),
                                   (0, "something else entirely\n")], ids=["empty", "non-zero", "no-property",
                                                                           "unparsable"])
def test_an_unrun_reply_makes_the_run_incomplete_never_pass(reply):
    dev = FakeDevice()
    dev.overrides["cmd car_service get-carpropertyconfig 0x11400600"] = reply
    results = run(dev)
    assert bad(results) == {("0x11400600", c): conf.UNRUN for c in ("C1", "C2", "C3", "C4", "C5", "C6")}
    assert conf.run_verdict(results) == conf.INCOMPLETE
    assert conf.EXIT_CODES[conf.INCOMPLETE] == 2


@pytest.mark.parametrize("reply", [(0, ""), (1, ""), (0, "No property 0x11400601\n"), (0, "HalPropValue{garbled}\n")],
                         ids=["empty", "non-zero", "no-property", "unparsable"])
def test_a_value_read_that_is_unrun_leaves_c7_unrun_and_sets_nothing(reply):
    dev = FakeDevice()
    dev.overrides["cmd car_service get-property-value 0x11400601"] = reply
    results = run(dev)
    assert bad(results) == {("0x11400601", "C7"): conf.UNRUN}
    assert not any(c[3] == "0x11400601" for c in dev.sets())


def test_a_value_not_available_is_unrun():
    dev = FakeDevice()
    k = (0x11400603, 0)
    dev.lines[k] = dev.lines[k].replace("Status: AVAILABLE(0x0)", "Status: UNAVAILABLE(0x1)")
    results = run(dev)
    assert bad(results) == {("0x11400603", "C7"): conf.UNRUN}
    assert conf.run_verdict(results) == conf.INCOMPLETE


def test_a_value_line_of_another_id_or_area_is_unrun():
    dev = FakeDevice()
    dev.lines[(TEMP, 0x4)] = dev.lines[(TEMP, 0x1)]
    dev.lines[(0x11400600, 0)] = dev.lines[(0x11400601, 0)]
    results = run(dev)
    assert bad(results) == {("0x15600503:0x4", "C7"): conf.UNRUN, ("0x11400600", "C7"): conf.UNRUN}


def test_a_fail_and_an_unrun_make_the_run_fail():
    dev = FakeDevice()
    dev.overrides["cmd car_service get-carpropertyconfig 0x11400600"] = (0, "")
    tamper(dev, 0x11400601, "configArray:[65, 66]", "configArray:[65]")
    results = run(dev)
    assert conf.run_verdict(results) == conf.FAIL
    assert conf.EXIT_CODES[conf.FAIL] == 1


def test_run_verdict():
    r = conf.Result
    assert conf.run_verdict([r("R1", "C1", conf.PASS), r("R1", "C2", conf.PASS)]) == conf.PASS
    assert conf.run_verdict([r("R1", "C1", conf.PASS), r("R1", "C2", conf.UNRUN)]) == conf.INCOMPLETE
    assert conf.run_verdict([r("R1", "C1", conf.UNRUN), r("R1", "C2", conf.FAIL),
                             r("R1", "C3", conf.PASS)]) == conf.FAIL
    assert conf.run_verdict([]) == conf.INCOMPLETE


def test_combine_never_lets_a_later_pass_mask_a_fail():
    assert conf.combine([conf.FAIL, conf.PASS]) == conf.FAIL
    assert conf.combine([conf.PASS, conf.UNRUN, conf.PASS]) == conf.UNRUN
    assert conf.combine([conf.UNRUN, conf.FAIL]) == conf.FAIL
    assert conf.combine([conf.PASS, conf.PASS]) == conf.PASS


# --- adb --------------------------------------------------------------------------------------------------------------

def test_every_call_is_an_argv_list_never_a_shell_string():
    dev = FakeDevice()
    run(dev)
    assert dev.argvs and all(type(a) is list for a in dev.argvs)
    for a in dev.argvs:
        assert isinstance(a, list) and a[:4] == ["adb", "-s", SERIAL, "shell"] and len(a) > 4


def test_shell_argv_holds_each_argument_to_the_character_set():
    assert conf.shell_argv("adb", SERIAL, ["cmd", "car_service", "get-property-value", "0x11400600"]) == [
        "adb", "-s", SERIAL, "shell", "cmd", "car_service", "get-property-value", "0x11400600"]
    for arg in ("a|b", "x`y`", "$(id)'", "a\nb", "a>b", "a&b", ""):
        with pytest.raises(ValueError):
            conf.shell_argv("adb", SERIAL, ["cmd", arg])
    with pytest.raises(ValueError):
        conf.shell_argv("adb", SERIAL, [])


@pytest.mark.parametrize("serial", ["bad;serial", "-s", "a b", "203.0.113.5:0", ""])
def test_a_serial_check_serial_refuses_is_refused_before_any_call(serial):
    dev = FakeDevice(serial)
    with pytest.raises(vf.FormRefused):
        conf.check_device(serial, dev)
    assert dev.argvs == []


def test_the_board_form_refuses_a_local_serial_before_any_call():
    dev = FakeDevice()
    with pytest.raises(vf.FormRefused):
        conf.check_device(SERIAL, dev, form=vf.form_named("board"))
    assert dev.argvs == []


def test_the_default_runner_refuses_a_shell_string():
    with pytest.raises(TypeError):
        conf.default_runner("adb devices")     # type: ignore[arg-type]


# --- the report -------------------------------------------------------------------------------------------------------

def test_the_log_text_max_is_vhal_cores():
    assert conf.LOG_TEXT_MAX == vcore.LOG_TEXT_MAX


def test_the_report_holds_row_check_verdict_and_on_a_fail_the_fields_cut():
    dev = FakeDevice()
    tamper(dev, 0x11600207, "valueType:FLOAT(0x600000)", "valueType:%s(0x600000)" % ("X" * 400))
    results = run(dev)
    doc = conf.report(results, "emulator")
    assert doc["run"] == conf.FAIL and doc["form"] == "emulator"
    rows = doc["checks"]
    assert len(rows) == len(results)
    failed = [c for c in rows if c["verdict"] == conf.FAIL]
    assert len(failed) == 1 and failed[0]["row"] == "R1" and failed[0]["check"] == "C2"
    assert failed[0]["expected"] == "FLOAT"
    assert 0 < len(failed[0]["printed"]) <= conf.LOG_TEXT_MAX
    for c in rows:
        if c["verdict"] == conf.PASS:
            assert set(c) == {"row", "check", "verdict"}


def test_the_report_holds_no_timestamp_and_no_sample_rate():
    dev = FakeDevice()
    for pid, text in dev.configs.items():
        dev.configs[pid] = text.replace("SampleRateHz:0.000000", "SampleRateHz:7654.321000")
    for k, line in dev.lines.items():
        dev.lines[k] = line.replace("ElapsedRealtimeNanos: 0,", "ElapsedRealtimeNanos: 987654321,")
    dev.initial = dict(dev.lines)
    dev.readback = lambda text: "UNIT(0x23)" if text == "UNIT(0x30)" else text
    tamper(dev, 0x11400602, "configArray:[112, 113, 114]", "configArray:[112, 113]")
    results = run(dev)
    assert conf.run_verdict(results) == conf.FAIL
    text = json.dumps(conf.report(results, "emulator")) + "".join(conf.format_lines(results))
    for digits in ("987654321", "7654", "321000"):
        assert digits not in text
    assert "ElapsedRealtimeNanos" not in text and "SampleRate" not in text and "timestamp" not in text


# --- the CLI ----------------------------------------------------------------------------------------------------------

def test_the_cli_writes_its_report_and_exits_0_on_a_pass(tmp_path, capsys):
    out = tmp_path / "live"
    dev = FakeDevice()
    rc = conf.main(["--serial", SERIAL, "--out", str(out)], runner=dev)
    assert rc == 0
    doc = json.loads((out / conf.REPORT_FILE).read_text(encoding="utf-8"))
    assert doc["run"] == conf.PASS and len(doc["checks"]) == len(verdicts(run(FakeDevice())))
    assert sorted(p.name for p in out.iterdir()) == [conf.REPORT_FILE]
    assert capsys.readouterr().out.strip().split("\n")[-1] == "run PASS"


def test_the_cli_exits_1_on_a_fail_and_2_on_an_unrun(tmp_path):
    dev = FakeDevice()
    tamper(dev, 0x11600207, "changeMode:CONTINUOUS(0x2)", "changeMode:STATIC(0x0)")
    assert conf.main(["--serial", SERIAL, "--out", str(tmp_path / "a")], runner=dev) == 1
    dev = FakeDevice()
    dev.configs[0x11600207] = ""
    assert conf.main(["--serial", SERIAL, "--out", str(tmp_path / "b")], runner=dev) == 2


def test_the_cli_refuses_out_inside_a_work_tree_before_any_call(tmp_path):
    (tmp_path / ".git").write_text("gitdir: elsewhere\n", encoding="utf-8")
    dev = FakeDevice()
    rc = conf.main(["--serial", SERIAL, "--out", str(tmp_path / "sub" / "out")], runner=dev)
    assert rc == 2 and dev.argvs == [] and not (tmp_path / "sub").exists()


def test_the_cli_refuses_a_bad_serial_before_any_call(tmp_path):
    dev = FakeDevice("bad;serial")
    rc = conf.main(["--serial", "bad;serial", "--out", str(tmp_path / "o")], runner=dev)
    assert rc == 2 and dev.argvs == [] and not (tmp_path / "o").exists()


def test_the_cli_takes_an_ipv4_serial_only_with_the_form_named(tmp_path):
    dev = FakeDevice(NET_SERIAL)
    assert conf.main(["--serial", NET_SERIAL, "--out", str(tmp_path / "o")], runner=dev) == 2
    assert dev.argvs == []
    rc = conf.main(["--serial", NET_SERIAL, "--form", "board", "--out", str(tmp_path / "p")], runner=dev)
    assert rc == 0 and dev.calls[0] == ["adb", "connect", NET_SERIAL]


# --- an unjudgeable field, a set that cannot be judged, the set back, the connect -------------------------------------

def r_set(name: str, i: int = 0) -> str:
    """The bridge's own set command text of row `name`'s i-th written value."""
    r = vm.row(name)
    return vm.set_command(r, vm.ENUMS[r.data_enum or ""][r.writes[i]])


def is_set_of(args: List[str], pid: int) -> bool:
    return args[:4] == ["cmd", "car_service", "set-property-value", hexid(pid)]


def is_get_of(args: List[str], pid: int) -> bool:
    return args[:4] == ["cmd", "car_service", "get-property-value", hexid(pid)]


@pytest.mark.parametrize("old,new,check", [
    ("valueType:INT32(0x400000),", "", "C2"),
    ("    access:READ_WRITE(0x3), changeMode", "    changeMode", "C3"),
    ("changeMode:ON_CHANGE(0x1), ", "", "C4")], ids=["valueType", "access", "changeMode"])
def test_a_field_not_of_the_form_is_unrun_never_pass(old, new, check):
    dev = FakeDevice()
    tamper(dev, 0x11400600, old, new)
    results = run(dev)
    assert bad(results) == {("0x11400600", check): conf.UNRUN}
    assert conf.run_verdict(results) == conf.INCOMPLETE


def test_an_area_line_not_of_the_form_leaves_c3_and_c5_unrun():
    dev = FakeDevice()
    tamper(dev, 0x11400600, "areaId:GLOBAL(0x0), access", "areaId:GLOBAL(0x0), extra:1, access")
    results = run(dev)
    assert bad(results) == {("0x11400600", "C3"): conf.UNRUN, ("0x11400600", "C5"): conf.UNRUN}
    assert conf.run_verdict(results) == conf.INCOMPLETE


def test_a_config_array_not_of_the_form_is_unrun():
    dev = FakeDevice()
    tamper(dev, 0x11400600, "configArray:[35, 36]", "configArray:[a, b]")
    results = run(dev)
    assert bad(results) == {("0x11400600", "C6"): conf.UNRUN}


def test_c7_a_set_whose_exit_is_not_0_leaves_c7_unrun_not_fail():
    # mutant: the set may never have reached the VHAL, so the read-back after it is not judged
    dev = FakeDevice()
    dev.overrides["cmd car_service set-property-value 0x1140050e 0 48"] = (1, "")
    dev.overrides[r_set("R6")] = (255, "")
    results = run(dev)
    assert bad(results) == {("0x1140050e", "C7"): conf.UNRUN, ("R6", "C7"): conf.UNRUN}
    assert conf.run_verdict(results) == conf.INCOMPLETE
    assert [c[5] for c in dev.sets() if c[3] == "0x1140050e"] == ["48", "49"]     # the set back is still sent


def test_c7_a_set_that_applies_but_exits_non_zero_or_prints_no_outcome_is_unrun():
    # mutants: the value reads back, yet the set itself cannot be judged
    dev = FakeDevice()
    odd = {"cmd car_service set-property-value 0x1140050e 0 48": (1, ""), r_set("R5", 1): (1, ""),
           r_set("R4"): (0, "")}
    dev.after = lambda args, reply: odd.get(" ".join(args), reply)
    results = run(dev)
    assert bad(results) == {("0x1140050e", "C7"): conf.UNRUN, ("R5", "C7"): conf.UNRUN, ("R4", "C7"): conf.UNRUN}
    assert dev.state() == {k: norm(v) for k, v in dev.initial.items()}


def test_c7_an_empty_read_back_after_a_set_is_unrun() -> None:
    dev = FakeDevice()
    seen: List[int] = []

    def before(args: List[str]) -> Optional[Tuple[int, str]]:
        if is_set_of(args, 0x1140050e):
            seen.append(1)
        elif is_get_of(args, 0x1140050e) and len(seen) == 1:
            seen.append(2)
            return 0, ""
        return None
    dev.before = before
    results = run(dev)
    assert bad(results) == {("0x1140050e", "C7"): conf.UNRUN}
    assert conf.run_verdict(results) == conf.INCOMPLETE


def test_c7_a_set_back_that_does_not_take_fails() -> None:
    # mutant: the trial value applies, the set back is dropped; the last read-back is judged
    dev = FakeDevice()
    sets: List[List[str]] = []

    def before(args: List[str]) -> Optional[Tuple[int, str]]:
        if is_set_of(args, 0x1140050e):
            sets.append(args)
            if len(sets) == 2:
                return 0, ""
        return None
    dev.before = before
    results = run(dev)
    assert bad(results) == {("0x1140050e", "C7"): conf.FAIL}
    r = only(results, "0x1140050e", "C7")
    assert r.expected == "0x31" and "0x30" in r.printed


def test_c7_a_set_back_that_prints_a_failure_string_fails() -> None:
    # the set back is sent and applies, yet its own reply says it failed
    dev = FakeDevice()
    sets: List[int] = []

    def after(args: List[str], reply: Tuple[int, str]) -> Tuple[int, str]:
        if is_set_of(args, 0x1140050e):
            sets.append(1)
            if len(sets) == 2:
                return 0, "Failed to set property: made-up reason\n"
        return reply
    dev.after = after
    results = run(dev)
    assert bad(results) == {("0x1140050e", "C7"): conf.FAIL}


def test_c7_an_unjudgeable_read_back_after_a_set_is_unrun() -> None:
    # the set applies, the read after it is garbled; never PASS
    dev = FakeDevice()
    seen: List[int] = []

    def before(args: List[str]) -> Optional[Tuple[int, str]]:
        if is_set_of(args, 0x1140050e):
            seen.append(1)
        elif is_get_of(args, 0x1140050e) and len(seen) == 1:
            seen.append(2)
            return 0, "HalPropValue{garbled}\n"
        return None
    dev.before = before
    results = run(dev)
    assert bad(results) == {("0x1140050e", "C7"): conf.UNRUN}
    assert conf.run_verdict(results) == conf.INCOMPLETE


def test_a_config_read_that_exits_non_zero_leaves_c1_to_c6_unrun() -> None:
    # the text is the row's own fixture, only the exit is not 0
    dev = FakeDevice()
    dev.after = lambda args, reply: ((1, reply[1]) if args[:3] == ["cmd", "car_service", "get-carpropertyconfig"]
                                     and args[3] == "0x11400600" else reply)
    results = run(dev)
    got = bad(results)
    assert got and {k[0] for k in got} == {"0x11400600"} and set(got.values()) == {conf.UNRUN}
    assert {k[1] for k in got} == {"C1", "C2", "C3", "C4", "C5", "C6"}
    assert conf.run_verdict(results) == conf.INCOMPLETE


def test_c7_a_debug_set_that_reports_failure_fails_though_the_value_reads_back() -> None:
    # the set applies, its own reply says failed
    dev = FakeDevice()
    name = vm.set_command(vm.row("R5"), vm.VEHICLE_GEAR["GEAR_3"])
    dev.after = lambda args, reply: ((0, "failed to set property 0x11400401: made-up reason\n")
                                     if " ".join(args) == name else reply)
    results = run(dev)
    assert bad(results) == {("R5", "C7"): conf.FAIL}
    assert dev.state()[(vm.row("R5").prop_id, 0)] == norm(dev.initial[(vm.row("R5").prop_id, 0)])


def test_c7_a_debug_set_that_exits_non_zero_with_its_success_line_is_unrun() -> None:
    # mutant: the reply text reads as a success, only the exit is not 0
    dev = FakeDevice()
    name = vm.set_command(vm.row("R5"), vm.VEHICLE_GEAR["GEAR_3"])
    dev.after = lambda args, reply: ((1, reply[1]) if " ".join(args) == name else reply)
    results = run(dev)
    assert bad(results) == {("R5", "C7"): conf.UNRUN}
    assert conf.run_verdict(results) == conf.INCOMPLETE


def test_c7_the_first_value_is_set_back_when_the_runner_raises_mid_round_trip() -> None:
    # mutant: an exception (Ctrl-C at the default runner) after the trial set still sends the set back
    dev = FakeDevice()
    seen: List[int] = []

    def before(args: List[str]) -> Optional[Tuple[int, str]]:
        if is_set_of(args, 0x1140050e):
            seen.append(1)
        elif is_get_of(args, 0x1140050e) and seen == [1]:
            seen.append(2)
            raise KeyboardInterrupt
        return None
    dev.before = before
    with pytest.raises(KeyboardInterrupt):
        run(dev)
    assert calls_for(dev, 0x1140050e, 0)[-1] == ["cmd", "car_service", "set-property-value", "0x1140050e", "0", "49"]
    assert dev.state()[(0x1140050e, 0)] == norm(dev.initial[(0x1140050e, 0)])


def test_c7_a_value_reply_of_two_lines_is_unrun_and_sets_nothing():
    dev = FakeDevice()
    k = (0x11400601, 0)
    dev.overrides["cmd car_service get-property-value 0x11400601"] = (0, dev.lines[k] + "a second line\n")
    results = run(dev)
    assert bad(results) == {("0x11400601", "C7"): conf.UNRUN}
    assert not any(c[3] == "0x11400601" for c in dev.sets())


def test_c7_a_garbled_int_value_is_unrun():
    dev = FakeDevice()
    k = (0x11400601, 0)
    dev.lines[k] = dev.lines[k].replace("Value: US_GALLON(0x42)}", "Value: 4x}")
    results = run(dev)
    assert bad(results) == {("0x11400601", "C7"): conf.UNRUN}
    assert not any(c[3] == "0x11400601" for c in dev.sets())


def test_c7_a_settable_entry_read_off_the_table_fails_and_is_never_set():
    dev = FakeDevice()
    k = (0x1140050e, 0)
    dev.lines[k] = dev.lines[k].replace("Value: FAHRENHEIT(0x31)}", "Value: UNIT(0x35)}")
    results = run(dev)
    assert bad(results) == {("0x1140050e", "C7"): conf.FAIL}
    assert not any(c[3] == "0x1140050e" for c in dev.sets())


def test_c7_a_failed_set_prints_the_sets_own_reply():
    # mutant: the printed field of a set that fails is its reply's first line, cut
    dev = FakeDevice()
    dev.set_output = "\nFailed to set property: made-up reason\nsecond line\n"
    dev.overrides[r_set("R5", 1)] = (0, "failed to set property 0x11400401: made-up reason\n")
    results = run(dev)
    assert only(results, "0x1140050e", "C7").printed == "Failed to set property: made-up reason"
    assert only(results, "R5", "C7").printed == "failed to set property 0x11400401: made-up reason"
    dev = FakeDevice()
    dev.set_output = "Failed: " + "y" * 400 + "\n"
    r = only(run(dev), "0x1140050e", "C7")
    assert r.verdict == conf.FAIL and r.printed.startswith("Failed: y") and len(r.printed) == conf.LOG_TEXT_MAX


def test_rows_the_form_names_unsupported_are_unrun_and_never_asked():
    # mutant: the board's write guard
    form = dataclasses.replace(vf.EMULATOR, unsupported=frozenset({"R1"}))
    dev = FakeDevice()
    results = run(dev, form=form)
    assert bad(results) == {("R1", c): conf.UNRUN for c in R_CHECKS}
    assert conf.run_verdict(results) == conf.INCOMPLETE
    pid = vm.row("R1").prop_id
    assert not any(a.lower().startswith("0x") and int(a, 16) == pid for c in dev.calls for a in c)


@pytest.mark.parametrize("text", ["failed to connect to %s\n" % NET_SERIAL, "connected to 192.0.2.11:5555\n", "",
                                  "connected\n"], ids=["failed", "another-serial", "empty", "bare"])
def test_a_connect_that_does_not_name_the_serial_leaves_every_check_unrun(text):
    # mutant: adb may exit 0 on a connect that failed; the answer must name this serial
    dev = FakeDevice(NET_SERIAL)
    dev.connect_text = text
    results = run(dev, form=vf.form_named("board"), serial=NET_SERIAL)
    assert dev.calls == [["adb", "connect", NET_SERIAL]]
    assert {r.verdict for r in results} == {conf.UNRUN}


def test_an_already_connected_serial_is_taken():
    dev = FakeDevice(NET_SERIAL)
    dev.connect_text = "already connected to %s\n" % NET_SERIAL
    assert conf.run_verdict(run(dev, form=vf.form_named("board"), serial=NET_SERIAL)) == conf.PASS


def test_the_report_holds_no_key_but_its_own():
    # mutant: nothing else (a time field, a serial) enters the report
    dev = FakeDevice()
    dev.configs[0x11600207] = ""
    tamper(dev, 0x11400602, "configArray:[112, 113, 114]", "configArray:[112, 113]")
    doc = conf.report(run(dev), "emulator")
    assert set(doc) == {"run", "form", "checks"}
    verdict_seen = set()
    for c in doc["checks"]:
        assert set(c) <= {"row", "check", "verdict", "expected", "printed", "why"}, c
        verdict_seen.add(c["verdict"])
    assert verdict_seen == {conf.PASS, conf.FAIL, conf.UNRUN}


def test_the_cli_refuses_an_out_that_cannot_be_made_before_any_call(tmp_path):
    f = tmp_path / "a-file"
    f.write_text("x\n", encoding="utf-8")
    for out in (f, f / "sub"):
        dev = FakeDevice()
        rc = conf.main(["--serial", SERIAL, "--out", str(out)], runner=dev)
        assert rc == 2 and dev.argvs == [], out
    assert f.read_text(encoding="utf-8") == "x\n"


# --- the device's set reply, the grid's top, minus zero, a field or area line amiss, the runner, the text -------------

# A passing set-property-value's reply as the AVD printed it (a cockpit entry's set; the value is the fixture's own).
DEVICE_SET_REPLY = "Property DISTANCE_DISPLAY_UNITS(0x11400600) area ID GLOBAL(0x0) is set to 35 successfully\n"


def test_the_fakes_set_reply_is_the_devices_success_line_and_holds_no_failure_word():
    # mutant: a failure word that the device's success line holds fails every set
    dev = FakeDevice()
    assert dev(["adb", "-s", SERIAL, "shell", "cmd", "car_service", "set-property-value", "0x11400600", "0", "35"]) == (
        0, DEVICE_SET_REPLY)
    assert not any(w in DEVICE_SET_REPLY.lower() for w in conf.SET_FAILURE_WORDS)
    results = run(FakeDevice())
    assert bad(results) == {}
    assert all(only(results, e.key, "C7").verdict == conf.PASS for e in ct.ENTRIES if e.settable)


def test_c7_a_float_read_back_of_minus_zero_for_zero_fails():
    # mutant: floats compared with == (0.0 == -0.0), not by their binary32 bits
    dev = FakeDevice()
    dev.readback = lambda text: "-0.0" if text == "0.0" else text
    results = run(dev)
    assert bad(results) == {("R1", "C7"): conf.FAIL, ("R2", "C7"): conf.FAIL, ("R3", "C7"): conf.FAIL}


def test_c5_a_global_property_with_no_area_line_fails():
    # mutant: no areaId line taken as the global area
    dev = FakeDevice()
    dev.configs[0x11400600] = drop_line(dev.configs[0x11400600], "areaId:GLOBAL(0x0)")
    results = run(dev)
    assert bad(results) == {("0x11400600", "C5"): conf.FAIL}


def test_a_field_printed_twice_is_unrun_never_pass():
    # mutant: the first of two fields taken
    dev = FakeDevice()
    tamper(dev, 0x11400600, "valueType:INT32(0x400000),", "valueType:INT32(0x400000), valueType:INT32(0x400000),")
    results = run(dev)
    assert bad(results) == {("0x11400600", "C2"): conf.UNRUN}
    assert conf.run_verdict(results) == conf.INCOMPLETE


def test_the_default_runner_runs_the_argv_list_itself_with_no_shell(monkeypatch) -> None:
    # mutants: subprocess.run(" ".join(argv), shell=True); check=True; stderr not merged
    seen: List[Tuple[tuple, dict]] = []

    def fake_run(*args, **kw):
        seen.append((args, kw))
        return conf.subprocess.CompletedProcess(args[0], 3, b"made-up output\n")
    monkeypatch.setattr(conf.subprocess, "run", fake_run)
    argv = ["adb", "-s", SERIAL, "shell", "cmd", "car_service", "get-property-value", "0x11400600"]
    assert conf.default_runner(argv) == (3, "made-up output\n")
    assert len(seen) == 1
    args, kw = seen[0]
    assert len(args) == 1 and args[0] is argv and args[0] == ["adb", "-s", SERIAL, "shell", "cmd", "car_service",
                                                              "get-property-value", "0x11400600"]
    assert kw.get("shell", False) is False
    assert kw.get("timeout") == conf.RUN_TIMEOUT_S
    assert kw.get("check", False) is False
    assert kw.get("stderr") is conf.subprocess.STDOUT


def test_a_failed_fields_control_characters_are_printed_as_question_marks():
    # mutants: _cut keeps control characters; _cut keeps DEL and non-ASCII
    dev = FakeDevice()
    dev.set_output = "\x1b[31mFailed to set\x07 property\x7f\u00e9\x1b[0m\n"
    results = run(dev)
    assert only(results, "0x1140050e", "C7").printed == "?[31mFailed to set? property???[0m"
    text = json.dumps(conf.report(results, "emulator")) + "".join(conf.format_lines(results))
    assert "\x1b" not in text and "\\u001b" not in text and "\x07" not in text and "\\u0007" not in text
    assert "\x7f" not in text and "\u00e9" not in text and "\\u00e9" not in text


def test_the_three_code_unit_enum_is_set_to_the_first_other_code_and_then_back():
    # mutant: the last other allowed code taken instead of the first
    dev = FakeDevice()
    run(dev)
    assert [c[5] for c in dev.sets() if c[3] == "0x11400602"] == ["112", "113"]     # PSI (0x71) is the fixture value


def test_a_value_line_with_text_after_its_brace_is_unrun_and_sets_nothing():
    # mutant: VALUE_LINE_RE without its end anchor
    dev = FakeDevice()
    k = (0x11400601, 0)
    dev.lines[k] = dev.lines[k].rstrip("\n") + " trailing\n"
    results = run(dev)
    assert bad(results) == {("0x11400601", "C7"): conf.UNRUN}
    assert not any(c[3] == "0x11400601" for c in dev.sets())


def test_an_enum_entry_with_one_allowed_code_leaves_c7_unrun_and_sets_nothing(monkeypatch):
    # mutant: the trial value taken as the first allowed code other than the first value, unguarded
    extra = ct.Entry("0x11400606", "A MADE-UP ENTRY", 0x11400606, 0, "enum", (0x1,), True)
    dev = FakeDevice()
    monkeypatch.setattr(ct, "ENTRIES", ct.ENTRIES + (extra,))
    dev.overrides["cmd car_service get-carpropertyconfig 0x11400606"] = (0, "")
    dev.overrides["cmd car_service get-property-value 0x11400606"] = (0, (
        "HalPropValue{Property ID: MADE_UP(0x11400606), Area ID: GLOBAL(0x0), ElapsedRealtimeNanos: 0, "
        "Status: AVAILABLE(0x0), Value: UNIT(0x1)}\n"))
    results = run(dev)
    r = only(results, "0x11400606", "C7")
    assert r.verdict == conf.UNRUN and r.why
    assert not any(c[3] == "0x11400606" for c in dev.sets())
    assert {k for k, v in bad(results).items() if k[0] != "0x11400606"} == set()
    assert conf.run_verdict(results) == conf.INCOMPLETE
    for e in ct.ENTRIES:                        # mutant: every other settable enum entry still sets one value
        if e.settable and e.kind == "enum" and e is not extra:
            assert len([c for c in calls_for(dev, e.prop_id, e.area) if c[2] == "set-property-value"]) == 2, e.key
    assert "(an enum entry with no other allowed code: C7 UNRUN, nothing set)" in " ".join((conf.__doc__ or "").split())


# --- Android 17's value line ------------------------------------------------------------------------------------------

V17_HEAD = ("HalPropValue{Property ID: DISTANCE_DISPLAY_UNITS(0x11400600), Area ID: GLOBAL(0x0), "
            "ElapsedRealtimeNanos: 0, ")
V17_ID = 0x11400600


def to17(line: str, vendor: str = "0") -> str:
    """An API 35 value line in Android 17's shape: `SystemStatus:` for `Status:`, then `VendorStatus: <vendor>, `."""
    out, n = re.subn(r", Status: ([A-Z_]+\(0x[0-9a-fA-F]+\)), ", r", SystemStatus: \1, VendorStatus: %s, " % vendor,
                     line)
    assert n == 1, line
    return out


def parse17(status: str, value: str = "MILE(0x24)", pid: int = V17_ID) -> Tuple[object, str]:
    return conf.parse_value([V17_HEAD + status + "Value: %s}" % value], pid, 0, "INT32")


def test_android_17s_value_lines_parse_to_the_right_value_and_kind():
    # mutant: parse_value tries API 35's shape only
    unit = conf.parse_value(conf._lines(fixture("value17-0x11400600.txt")), V17_ID, 0, "INT32")
    assert unit == (0x24, "MILE(0x24)") and type(unit[0]) is int
    temp = conf.parse_value(conf._lines(fixture("value17-0x15600503-area-0x1.txt")), TEMP, 0x1, "FLOAT")
    assert temp == (vm.f32(18.5), "18.5 CELSIUS") and type(temp[0]) is float
    for name in ("value17-0x11400600.txt", "value17-0x15600503-area-0x1.txt"):
        line = fixture(name).strip()
        assert conf.VALUE_LINE_17_RE.match(line) and not conf.VALUE_LINE_RE.match(line), name
        assert ", SystemStatus: AVAILABLE(0x0), VendorStatus: 0, " in line and ", Status: " not in line, name


def test_api_35s_value_lines_still_parse_as_before():
    assert conf.parse_value(conf._lines(fixture("value-0x11400600.txt")), V17_ID, 0, "INT32") == (0x24, "MILE(0x24)")
    assert conf.parse_value(conf._lines(fixture("value-0x15600503-area-0x1.txt")), TEMP, 0x1, "FLOAT") == (
        vm.f32(17.0), "17.0 CELSIUS")
    for p in sorted(FIXTURES.glob("value-*.txt")):
        line = p.read_text(encoding="utf-8").strip()
        assert conf.VALUE_LINE_RE.match(line) and not conf.VALUE_LINE_17_RE.match(line), p.name


def test_a_17_line_whose_system_status_is_not_available_is_unrun():
    # mutant: the 17 shape's status taken as AVAILABLE whatever it prints
    assert parse17("SystemStatus: UNAVAILABLE(0x1), VendorStatus: 0, ") == (None, "status not AVAILABLE")
    assert parse17("SystemStatus: ERROR(0x2), VendorStatus: 0, ") == (None, "status not AVAILABLE")
    assert parse17("SystemStatus: AVAILABLE_X(0x0), VendorStatus: 0, ") == (None, "status not AVAILABLE")
    dev = FakeDevice()
    k = (0x11400603, 0)
    dev.lines[k] = to17(dev.lines[k]).replace("SystemStatus: AVAILABLE(0x0)", "SystemStatus: UNAVAILABLE(0x1)")
    results = run(dev)
    assert bad(results) == {("0x11400603", "C7"): conf.UNRUN}
    assert only(results, "0x11400603", "C7").why == "status not AVAILABLE"
    assert not any(c[3] == "0x11400603" for c in dev.sets())


@pytest.mark.parametrize("status", [
    "Status: AVAILABLE(0x0), SystemStatus: AVAILABLE(0x0), VendorStatus: 0, ",
    "SystemStatus: AVAILABLE(0x0), VendorStatus: 0, Status: AVAILABLE(0x0), ",
    "SystemStatus: AVAILABLE(0x0), ",
    "Status: AVAILABLE(0x0), VendorStatus: 0, ",
    "VendorStatus: 0, SystemStatus: AVAILABLE(0x0), ",
    "SystemStatus: AVAILABLE(0x0), VendorStatus: , ",
    "SystemStatus: AVAILABLE(0x0), VendorStatus: OK(0x0), ",
    "SystemStatus: AVAILABLE(0x0), VendorStatus: 0 , ",
    "SystemStatus: AVAILABLE, VendorStatus: 0, ",
    "SystemStatus: AVAILABLE(0x0), VendorStatus: 0, VendorStatus: 0, ",
    "SystemStatus: AVAILABLE(0x0), VendorStatus: 12345678901, ",
    "SystemStatus: available(0x0), VendorStatus: 0, ",
    "SystemStatus: AVAILABLE(0x0),  VendorStatus: 0, ",
    "SystemStatus: AVAILABLE(0), VendorStatus: 0, ",
    "SystemStatus: AVAILABLE(0x0), VendorStatus: +1, ",
    "SystemStatus:AVAILABLE(0x0), VendorStatus: 0, ",
    "SystemStatus: AVAILABLE(0x0) VendorStatus: 0, ",
    "SystemStatus: (0x0), VendorStatus: 0, ",
    "SystemStatus: AVAILABLE(0xZ), VendorStatus: 0, ",
], ids=["both-35-first", "both-17-first", "no-vendor", "35-with-vendor", "vendor-first", "vendor-empty",
        "vendor-named", "vendor-space", "status-no-code", "vendor-twice", "vendor-11-digits", "status-lower",
        "two-spaces", "code-not-hex", "vendor-plus", "no-space-after-colon", "no-comma", "status-no-name",
        "code-bad-hex"])
def test_a_line_mixing_the_two_shapes_is_refused(status):
    # mutants: VendorStatus optional; `(?:System)?Status` in the 17 shape; any VendorStatus text; VendorStatus of any
    # length; a lower-case status name; `,\s*`; any status code text
    assert parse17(status) == (None, "not a value line of the asked id and area")
    dev = FakeDevice()
    k = (0x11400601, 0)
    dev.lines[k] = dev.lines[k].replace("Status: AVAILABLE(0x0), ", status)
    results = run(dev)
    assert bad(results) == {("0x11400601", "C7"): conf.UNRUN}
    assert not any(c[3] == "0x11400601" for c in dev.sets())


@pytest.mark.parametrize("old,new", [
    ("Property ID: DISTANCE_DISPLAY_UNITS(", "Property ID: DISTANCE DISPLAY_UNITS("),
    ("HalPropValue{", "HalPropValue"),
    ("VendorStatus: 0, Value:", "VendorStatus: 0,  Value:"),
    ("VendorStatus: 0, Value:", "VendorStatus: 0 Value:"),
    ("SystemStatus: AVAILABLE(0x0)", "SystemStatus: AVAILABLE(0x)"),
], ids=["name-with-space", "no-brace", "two-spaces-before-value", "no-comma-before-value", "code-empty-hex"])
def test_the_17_shape_refuses_a_loosened_head_or_separator(old, new):
    # loosenings: any property name; `HalPropValue\{?`; `,\s*Value`; `,? Value`; an empty status code
    line = fixture("value17-0x11400600.txt").strip()
    assert old in line
    assert conf.parse_value([line.replace(old, new, 1)], V17_ID, 0, "INT32") == (
        None, "not a value line of the asked id and area")


def test_the_17_shape_takes_twenty_digits_of_nanos_and_an_empty_value_is_judged_by_its_kind():
    # nanos at most 19 digits, and an empty Value refused as a line rather than as a float
    line = fixture("value17-0x15600503-area-0x1.txt").strip()
    longer = line.replace("ElapsedRealtimeNanos: 0,", "ElapsedRealtimeNanos: 12345678901234567890,")
    assert conf.parse_value([longer], TEMP, 0x1, "FLOAT") == (vm.f32(18.5), "18.5 CELSIUS")
    empty = line.replace("Value: 18.5 CELSIUS}", "Value: }")
    assert empty != line
    assert conf.parse_value([empty], TEMP, 0x1, "FLOAT") == (None, "not a float value")


@pytest.mark.parametrize("vendor", ["0", "7", "-1", "2147483647", "-2147483648"])
def test_a_vendor_status_other_than_0_does_not_refuse_the_line(vendor):
    # mutants: VendorStatus 0 only; VendorStatus unsigned
    assert parse17("SystemStatus: AVAILABLE(0x0), VendorStatus: %s, " % vendor) == (0x24, "MILE(0x24)")
    assert "VendorStatus" in (conf.parse_value.__doc__ or "")


def test_the_id_and_area_compare_and_the_end_anchor_hold_for_the_17_shape():
    # mutants: the 17 shape's end anchor dropped; the area compare dropped
    line = fixture("value17-0x15600503-area-0x1.txt").strip()
    why = "not a value line of the asked id and area"
    assert conf.parse_value([line], TEMP, 0x4, "FLOAT") == (None, why)
    assert conf.parse_value([line], 0x15600504, 0x1, "FLOAT") == (None, why)
    assert conf.parse_value([line + " trailing"], TEMP, 0x1, "FLOAT") == (None, why)
    assert conf.parse_value([line + "}"], TEMP, 0x1, "FLOAT") == (None, why)
    assert conf.parse_value([line, line], TEMP, 0x1, "FLOAT") == (None, "not one value line")
    assert conf.parse_value(["x" + line], TEMP, 0x1, "FLOAT") == (None, why)    # mutants: the start anchor
    assert conf.parse_value([line.replace("ElapsedRealtimeNanos: 0,", "ElapsedRealtimeNanos: x,")], TEMP, 0x1,
                            "FLOAT") == (None, why)                              # mutant: any nanos text
    assert conf.parse_value([line.replace("ElapsedRealtimeNanos: 0,", "ElapsedRealtimeNanos: -3,")], TEMP, 0x1,
                            "FLOAT") == (vm.f32(18.5), "18.5 CELSIUS")           # negative, as in API 35
    assert conf.parse_value(["  " + line + " \t"], TEMP, 0x1, "FLOAT") == (vm.f32(18.5), "18.5 CELSIUS")   # strip
    dev = FakeDevice()
    dev.lines[(TEMP, 0x4)] = line + "\n"
    dev.lines[(0x11400600, 0)] = to17(dev.lines[(0x11400601, 0)])
    dev.lines[(0x11400602, 0)] = to17(dev.lines[(0x11400602, 0)]).rstrip("\n") + " trailing\n"
    results = run(dev)
    assert bad(results) == {("0x15600503:0x4", "C7"): conf.UNRUN, ("0x11400600", "C7"): conf.UNRUN,
                            ("0x11400602", "C7"): conf.UNRUN}


def test_the_35_shape_keeps_its_anchors_nanos_and_strip():
    # the same rules as the 17 shape's, on API 35's pattern
    line = fixture("value-0x15600503-area-0x1.txt").strip()
    why = "not a value line of the asked id and area"
    assert conf.parse_value([line], TEMP, 0x1, "FLOAT") == (vm.f32(17.0), "17.0 CELSIUS")
    assert conf.parse_value(["x" + line], TEMP, 0x1, "FLOAT") == (None, why)
    assert conf.parse_value([line + "}"], TEMP, 0x1, "FLOAT") == (None, why)
    assert conf.parse_value([line + " trailing"], TEMP, 0x1, "FLOAT") == (None, why)
    assert conf.parse_value([line.replace("ElapsedRealtimeNanos: 0,", "ElapsedRealtimeNanos: x,")], TEMP, 0x1,
                            "FLOAT") == (None, why)
    assert conf.parse_value([line.replace("ElapsedRealtimeNanos: 0,", "ElapsedRealtimeNanos: -3,")], TEMP, 0x1,
                            "FLOAT") == (vm.f32(17.0), "17.0 CELSIUS")
    assert conf.parse_value(["  " + line + " \t"], TEMP, 0x1, "FLOAT") == (vm.f32(17.0), "17.0 CELSIUS")


def test_a_whole_run_in_the_17_shape_passes_c7_where_the_35_shape_did():
    # the same mutant on the whole run: every C7 is UNRUN when the 17 shape is not read
    # only the value lines are Android 17's; the set replies are the fake's API 35 text (no set reply was read on 17)
    dev35 = FakeDevice()
    results35 = run(dev35)
    dev = FakeDevice()
    for k in dev.lines:
        dev.lines[k] = to17(dev.lines[k])
    dev.lines[(V17_ID, 0)] = fixture("value17-0x11400600.txt")
    dev.lines[(TEMP, 0x1)] = fixture("value17-0x15600503-area-0x1.txt")
    start = dev.state()
    results = run(dev)
    assert verdicts(results) == verdicts(results35)
    c7 = [r for r in results if r.check == "C7"]
    assert len(c7) == len(conf.subjects()) and {r.verdict for r in c7} == {conf.PASS}
    assert conf.run_verdict(results) == conf.PASS
    assert dev.state() == start                     # every value set back
    assert all(", SystemStatus: AVAILABLE(0x0), VendorStatus: 0, " in ln for ln in dev.lines.values())
    assert len(dev.sets()) == len(dev35.sets()) and dev.sets() and all(
        a[:5] == b[:5] for a, b in zip(dev.sets(), dev35.sets()))


def test_a_17_shape_whole_run_with_a_vendor_status_other_than_0_passes():
    dev = FakeDevice()
    for k in dev.lines:
        dev.lines[k] = to17(dev.lines[k], vendor="-1")
    results = run(dev)
    assert bad(results) == {} and conf.run_verdict(results) == conf.PASS


# --- the package's rules ----------------------------------------------------------------------------------------------

def test_the_module_imports_the_standard_library_and_three_modules_only():
    tree = ast.parse((AAOS / "vhal_conformance.py").read_text(encoding="utf-8"))
    own = {"vhal_map", "vhal_form", "cockpit_table"}
    seen = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            mods = [a.name.split(".")[0] for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            mods = [(node.module or "").split(".")[0]]
        else:
            continue
        for m in mods:
            assert m in sys.stdlib_module_names or m in own, m
            seen.add(m)
    assert own <= seen


def test_the_rows_are_imported_never_copied():
    src = (AAOS / "vhal_conformance.py").read_text(encoding="utf-8")
    for r in vm.ROWS:
        assert "0x%08x" % r.prop_id not in src and "%#x" % r.prop_id not in src, r.name
    for e in ct.ENTRIES:
        assert e.label not in src and "0x%08x" % e.prop_id not in src, e.key


def test_no_other_module_of_cis_mypy_paths_is_named_vhal_conformance():
    lines = TOOLING.read_text(encoding="utf-8").split("\n")
    start = next(i for i, ln in enumerate(lines) if ln.strip().startswith("mypy --no-incremental"))
    words: List[str] = []
    for ln in lines[start:]:
        words += ln.strip().rstrip("\\").split()
        if not ln.rstrip().endswith("\\"):
            break
    assert "sdv/aaos" in words and "tests" in words
    others = set()
    for rel in [w for w in words if w.startswith(("scripts/", "sdv/")) and w != "sdv/aaos"]:
        p = REPO / rel
        others |= {p.stem} if p.suffix == ".py" else {q.stem for q in p.rglob("*.py")}
    assert "vhal_conformance" not in others
    assert list(REPO.joinpath("tests").rglob("test_sdv_vhal_conformance.py")) == [Path(__file__).resolve()]


def test_the_files_are_lf_only_and_ascii():
    paths = [AAOS / "vhal_conformance.py", Path(__file__)] + sorted(FIXTURES.iterdir())
    for p in paths:
        data = p.read_bytes()
        assert b"\r" not in data, p
        data.decode("ascii")


def test_the_fixtures_timestamps_and_sample_rates_are_zero():
    for p in sorted(FIXTURES.glob("*.txt")):
        text = p.read_text(encoding="utf-8")
        for m in re.finditer(r"ElapsedRealtimeNanos: (\d+)|timestamp: (\d+)", text):
            assert m.group(0).endswith(": 0"), (p.name, m.group(0))
        for m in re.finditer(r"SampleRateHz:([0-9.]+)", text):
            assert m.group(1) == "0.000000", p.name
        assert not text.startswith(">") and "rc=" not in text, p.name


def test_the_hand_written_r1_to_r6_replies_carry_the_devices_form():
    # mutants: a bare float; a bare enum number; an empty configArray
    unit = {"R1": "METER_PER_SEC", "R2": "METER_PER_SEC", "R3": "DEGREES"}
    gears = {"R4": ("GEAR_PARK", "GEAR_NEUTRAL", "GEAR_REVERSE", "GEAR_DRIVE", "GEAR_1", "GEAR_2", "GEAR_3", "GEAR_4",
                    "GEAR_5"),
             "R5": ("GEAR_PARK", "GEAR_NEUTRAL", "GEAR_REVERSE", "GEAR_1", "GEAR_2", "GEAR_3", "GEAR_4", "GEAR_5"),
             "R6": ()}
    for r in vm.ROWS:
        line = fixture("value-%s.txt" % hexid(r.prop_id))
        m = conf.VALUE_LINE_RE.match(line.strip())
        assert m, r.name
        text = m.group(4)
        if r.vhal_type == "FLOAT":
            assert re.fullmatch(r"-?\d+\.\d+ %s" % unit[r.name], text), (r.name, text)
        else:
            e = re.fullmatch(r"([A-Z][A-Z0-9_]*)\((0x[0-9a-f]+)\)", text)
            assert e, (r.name, text)
            assert vm.ENUMS[r.data_enum or ""][e.group(1)] == int(e.group(2), 16), (r.name, text)
            cfg = conf.parse_config(conf._lines(fixture("config-%s.txt" % hexid(r.prop_id))))
            assert cfg is not None
            assert cfg.config_array == [vm.VEHICLE_GEAR[g] for g in gears[r.name]], r.name
    assert set(unit) | set(gears) == {r.name for r in vm.ROWS}


def test_the_index_names_every_fixture_and_marks_the_hand_written_ones():
    index = fixture("index.md")
    names = sorted(p.name for p in FIXTURES.iterdir() if p.name != "index.md")
    rows = {m.group(1): m.group(2) for m in re.finditer(r"^\| `([^`]+)` \| [^|]+ \| ([^|]+) \|$", index, re.M)}
    assert sorted(rows) == names
    for r in vm.ROWS:
        for kind in ("config", "value"):
            assert rows["%s-%s.txt" % (kind, hexid(r.prop_id))].startswith("HAND-WRITTEN (%s)" % r.name)
    for e in ct.ENTRIES:
        assert rows["config-%s.txt" % hexid(e.prop_id)].startswith("RECORDED form")
    assert rows[IMPL_CURRENT].startswith("RECORDED form, Android 17")
    for name in ("value17-0x11400600.txt", "value17-0x15600503-area-0x1.txt"):
        assert rows[name].startswith("RECORDED form, Android 17"), name


def readme_section() -> str:
    text = (AAOS / "README.md").read_text(encoding="utf-8")
    start = text.index("### The conformance check")
    assert text.index("## The meta check") < start < text.index("## The board form")
    end = text.index("## The board form")
    return text[start:end]


def test_the_readme_section_stands_between_the_meta_check_and_the_board_form():
    section = " ".join(readme_section().split())
    assert section.lower().count("does not demonstrate") == 1
    for words in ("test_sdv_vhal_conformance.py", "tests/fixtures/aaos/conformance", "C1", "C7", "PASS", "FAIL",
                  "UNRUN", "INCOMPLETE", "check_serial", "get-carpropertyconfig", "set-property-value", "VTS"):
        assert words in section, words
    assert not re.search(r"\b\d+(\.\d+)? ?(s|ms|Hz)\b", section)


def test_the_readme_section_names_both_value_line_shapes_and_c6_on_googles_image():
    section = " ".join(readme_section().split())
    for words in ("API 35", "Android 17", "`Status:`", "`SystemStatus:`", "`VendorStatus:`", "Cuttlefish", "C6"):
        assert words in section, words
    assert "Android 17's `SystemStatus:`" in section
    # C6 judges the vehicle's own grid for form, so Google's other range is not a FAIL
    assert "C6 is FAIL" not in section
    for words in ("the vehicle's grid", "well formed", "`TEMP_GRID`", "the cloud's offer", "C6 passes there"):
        assert words in section, words
    assert "175" not in section and "325" not in section
    # VendorStatus is said not to be judged, and the check leaves the table alone
    assert "`VendorStatus:` is not judged" in section and "does not change the table" in section
    assert "A value line is read in two shapes" in (conf.__doc__ or "")              # the module docstring


def test_the_readme_file_table_row_follows_vhal_forms():
    lines = (AAOS / "README.md").read_text(encoding="utf-8").split("\n")
    i = next(n for n, ln in enumerate(lines) if ln.startswith("| `vhal_form.py` |"))
    assert lines[i + 1].startswith("| `vhal_conformance.py` |")


def test_the_checks_are_named_once():
    assert conf.CHECKS == ("C1", "C2", "C3", "C4", "C5", "C6", "C7")
    assert dataclasses.is_dataclass(conf.Result)
