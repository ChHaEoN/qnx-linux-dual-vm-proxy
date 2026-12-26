"""AAOS bridge, the board form beside the emulator form: the per-form values, the SERIAL rule and the board's reconnect
(sdv/aaos; the board form and the bridge specification it keeps are in the project's design notes).

What is tested, and how:

- The forms (vhal_form.py): the emulator form is the map's own values, so its command text is unchanged to the byte; the
  board table as it stands holds the values the board's reads printed (BOARD_READ below, each naming the read it came
  from), written in literals, each naming the same reads as BOARD_READ, and the board form built from it uses them; on a
  fake adb that answers in the board's reply shape its start takes every row as known and one tick writes each row once;
  with two values left unset it is refused naming exactly those two; one value unset, missing, unknown or outside its
  set refuses it; a complete stand-in table, written here with made-up values that differ from the emulator's in every
  field, gives a board form that uses its own values only, never the emulator's. The board's values equal the
  emulator's, so only the stand-in table can catch a fallback to an emulator value.
- The SERIAL rule: an emulator or device serial, or HOST:PORT in `adb connect` form (an IPv4 address, or `localhost`,
  and a port); anything else refused; the board form takes an IPv4 HOST:PORT only; the CLIs take a serial at an IPv4
  address only with `--form` named, so that a forgotten flag never runs the emulator form on the board.
- The real adb on a network serial (AdbDevice, on an injected runner; adb is never run): `adb connect HOST:PORT`
  without `-s`, its answers read; `adb root` followed by a connect before wait-for-device; an emulator serial never
  connects.
- The sink on a network serial (on fakes, on a fake clock): the connect before get-state at the start and on every try
  of the reconnect path, so that after `adb kill-server` or `adb reboot` of the board (the fakes forget a network
  device then, as the adb server may; the reconnect after one of each was read on the board) the sink connects
  again, waits for the boot, and writes every row once.
- The sink in the board form: it starts without --meta, and a form that needs it still refuses without it
  before any adb call; the meta check, when a file is given, on the board's own ids; the start check, one get per
  supported row before the first write, refuses the start naming the row on a reply holding neither the board's value
  mark nor its no-property string, on its no-property string, and on a value that is not the row's kind (int32Values
  for an int row, floatValues for a float row; empty, both, two values or no field), with --meta given or not; the
  parser on the board's own line shapes (copied as shapes, ids as in BOARD, values made up); the emulator
  form's get unchanged by it; its writes in its own service, verbs, flags and ids; a write judged by the board's own
  success line; a row the table names unsupported named once, never asked and never written; no string from the
  source reaches the shell.
- The CLI and the launcher: `--form board` needs `--serial HOST:PORT` and runs without `--meta`; a serial of neither
  form, or one at an IPv4 address with no `--form`, is a usage error; the sink names its form and serial once; the
  real adb is made with the serial given; the board form with an unset value (a table with every value unset, put in
  its place) is refused before any adb call, by the launcher before any check; the emulator form's sink line is
  unchanged.
- The sink's live mode, as it runs beside the board form (on fakes, on a fake clock): a run of the tap's source-lost
  lines logged, and the sink told, once per FAIL_LOG_S on the run's own clock, the next logged line naming how many
  were held back, the end of stdin never held; the stdin reader's buffer bounded on a long line with no LF (read by
  the length of what stands before each chunk it joins, since what the reader gives is the same either way); a board
  get line that ends at one closing brace taken as known.
- The package: vhal_form.py imports the standard library and vhal_map only, is LF only, shares no module name with CI's
  mypy paths; the README states the board form and its start check, its tests paragraph only what a test here holds
  (each clause held by the test marked with it), and no text says the board form needs --meta; the texts state the
  sink's reconnect as read on the board, with the reboot case's hand-restored address as its limit; no vhal module
  names a section of the project's design notes.

Nothing here is a result: every value is the specification's, a design value of sdv/aaos, an id or a string the
board's debug command printed, a made-up stand-in or a documentation address (RFC 5737). Nothing here runs adb, starts
the emulator, touches a board, opens a socket or reads the board's logs.

What this does NOT show: anything on the board or on AOSP 17 itself (that BOARD_READ is what its logs hold is checked by
reading them, not here; the meta file; that the board's get prints every row's value in the shape the first reads saw on
every boot; that R2-R6 take a `--set` or that an accepted `-i` set works: only R1's `--set` was taken); that
`adb connect`, `adb root` over the network or the adb port across a reboot behave as these fakes do; any timing.
"""
import ast
import copy
import dataclasses
import io
import json
import re
import sys
import types
from pathlib import Path
from typing import Any, Dict

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
AAOS = REPO / "sdv" / "aaos"
STANDIN = HERE / "fixtures" / "aaos" / "types-meta-standin.json"
TOOLING = REPO / ".github" / "workflows" / "tooling.yml"

_saved = sys.dont_write_bytecode
sys.dont_write_bytecode = True
if str(AAOS) not in sys.path:
    sys.path.insert(0, str(AAOS))
import vhal_map as vm  # noqa: E402
import vhal_core as vc  # noqa: E402
import vhal_form as vf  # noqa: E402
import vhal_sink as vs  # noqa: E402
import vhal_launch as vl  # noqa: E402
from test_sdv_aaos import FakeClock, FakeDevice, offer  # noqa: E402

sys.dont_write_bytecode = _saved

SPEED = "Vehicle.DualVm.Motion.LongitudinalVelocity"
SPEED_KMH = "Vehicle.Speed"
STEER = "Vehicle.Chassis.Axle.Row1.SteeringAngle"
GEARP = "Vehicle.Powertrain.Transmission.CurrentGear"
HAZARD = "Vehicle.Body.Lights.Hazard.IsSignaling"
DRIVE = {SPEED: 12.5, SPEED_KMH: 45.0, STEER: 10.0, GEARP: 1, HAZARD: True}
ORDER = ("R4", "R5", "R1", "R2", "R3", "R6")
EMU_ID = {"R1": 0x11600207, "R2": 0x11600208, "R3": 0x11600209, "R4": 0x11400400, "R5": 0x11400401, "R6": 0x11400e03}
ALLOWED = re.compile(r"[0-9a-zA-Z._ /;$-]*\n\Z")
NET = "192.0.2.2:5555"                      # a documentation address (RFC 5737), in adb connect form
STRING_KEYS = ("service", "set_verb", "get_verb", "float_flag", "int_flag", "success_prefix", "set_failures",
               "no_property", "get_value_mark")


def holds(clause):
    """Marks a test as the one that holds this clause of the README's tests paragraph (README_HELD below)."""
    def mark(test):
        test.readme_clause = clause
        return test
    return mark

# A made-up board table: every value differs from the emulator form's, so a fallback to an emulator value shows. None of
# it is the board's: the board's values are read on the board.
FULL: Dict[str, Any] = {
    "service": "android.hardware.automotive.vehicle.IVehicle/standin",
    "set_verb": "--put",
    "get_verb": "--read",
    "float_flag": "-F",
    "int_flag": "-I",
    "success_prefix": "Standin put: ",
    "set_failures": ["standin put refused"],
    "no_property": "Standin unknown property",
    "get_value_mark": "StandinValue{",
    "rows": {"R1": {"id": 0x21600207, "supported": True}, "R2": {"id": 0x21600208, "supported": True},
             "R3": {"id": 0x21600209, "supported": True}, "R4": {"id": 0x21400400, "supported": True},
             "R5": {"id": 0x21400401, "supported": True}, "R6": {"id": 0x21400e03, "supported": False}},
}
BOARD_ID = {n: FULL["rows"][n]["id"] for n in ORDER}

# The board's values as its reads printed them, over adb as root on the board (AOSP 17). Each comment names the read it
# came from; the reads' logs are in the project's design notes, and no test reads them. Written here apart from
# vhal_form.BOARD, so that a change to either shows.
BOARD_READ: Dict[str, Any] = {
    "service": "android.hardware.automotive.vehicle.IVehicle/default",   # the services read
    "set_verb": "--set",                           # the --help read; the first --set
    "get_verb": "--get",                           # the --help read; each row's --get
    "float_flag": "-f",                            # the --help read; the first --set
    "int_flag": "-i",                              # the --help read; the refused --set
    "success_prefix": "Set property: ",            # the first --set, with its trailing space
    "set_failures": ["failed to set property"],    # the refused --set
    "no_property": "No property",                  # the refused --get
    "get_value_mark": "VehiclePropValue{",         # each row's --get, its first line
    "rows": {"R1": {"id": 0x11600207, "supported": True},   # the --list read; the R1 --get
             "R2": {"id": 0x11600208, "supported": True},   # the --list read; the R2 --get
             "R3": {"id": 0x11600209, "supported": True},   # the --list read; the R3 --get
             "R4": {"id": 0x11400400, "supported": True},   # the --list read; the R4 --get
             "R5": {"id": 0x11400401, "supported": True},   # the --list read; the R5 --get
             "R6": {"id": 0x11400e03, "supported": True}},  # the --list read; the R6 --get
}
READ_SERVICE = BOARD_READ["service"]


def full(**changes):
    doc = copy.deepcopy(FULL)
    doc.update(changes)
    return doc


def board():
    return vf.board_form(full())


def value_paths(doc):
    """Every leaf key of a board table, as `service` or `rows.R1.id`."""
    out = []
    for k, v in doc.items():
        if k == "rows":
            out += ["rows.%s.%s" % (n, f) for n in v for f in v[n]]
        else:
            out.append(k)
    return out


def with_value(doc, path, value):
    doc = copy.deepcopy(doc)
    if path.startswith("rows."):
        _r, name, field = path.split(".")
        doc["rows"][name][field] = value
    else:
        doc[path] = value
    return doc


def named(path):
    """How a refusal names a value: `service`, or `R1.id`."""
    return path[5:] if path.startswith("rows.") else path


def all_unset():
    """A board table of BOARD's shape with every value None."""
    doc = copy.deepcopy(BOARD_READ)
    for path in value_paths(doc):
        doc = with_value(doc, path, None)
    return doc


# How a refusal of the board form heads its list of unset values (vhal_form.board_form).
UNSET_HEAD = "unset (not yet filled in from the board's reads): "


def unset_named(text):
    """The values a refusal names unset, in its order."""
    return text.split(UNSET_HEAD)[1].split(";")[0].split(", ")


# --- the board's get reply shapes ------------------------------------------------------------------------------------

# A --get's reply in the board's own shape (each row's --get, its first line), its timestamp and value
# made up: one value in the field of the row's kind, int32Values for an int row, floatValues for a float row.
def raw_values(ints="[]", floats="[]", longs="[]", octets="[]"):
    return ("RawPropValues{int32Values: %s, floatValues: %s, int64Values: %s, byteValues: %s, stringValue: }"
            % (ints, floats, longs, octets))


def raw_of(kind):
    return raw_values(ints="[0]") if kind == "INT32" else raw_values(floats="[0.000000]")


def other_kind(kind):
    return "FLOAT" if kind == "INT32" else "INT32"


def board_get_line(pid, raw, mark="VehiclePropValue{"):
    """One --get reply line in the board's shape; mark is a form's own value mark (the board's by default)."""
    return "1: %stimestamp: 0, areaId: 0, prop: %d, status: AVAILABLE, value: %s}" % (mark, pid, raw)


# The ways a reply in the board's shape holds no single value of the row's kind (each is refused by the start check).
BAD_VALUES = {
    "board_other_kind": lambda kind: raw_of(other_kind(kind)),
    "board_empty": lambda kind: raw_values(),
    "board_both": lambda kind: raw_values(ints="[0]", floats="[0.000000]"),
    "board_two": lambda kind: raw_values(ints="[0, 0]") if kind == "INT32" else raw_values(floats="[0.000000, 0.000000]"),
    "board_bare": lambda kind: "RawPropValues{}",
    "board_int64_too": lambda kind: raw_of(kind).replace("int64Values: []", "int64Values: [5]"),
    "board_bytes_too": lambda kind: raw_of(kind).replace("byteValues: []", "byteValues: [1]"),
    "board_not_a_number": lambda kind: raw_values(ints="[abc]") if kind == "INT32" else raw_values(floats="[abc]"),
}
FIELD = {"INT32": "int32Values", "FLOAT": "floatValues"}


# --- the fakes for the board form and a network serial ---------------------------------------------------------------

class FormShell:
    """One persistent shell that answers in a form's own syntax: an echo prints its words, a command of the form's
    service and verbs answers as the device's script says for its verb ('set' or 'get') and id."""

    def __init__(self, dev, form):
        self.dev = dev
        self.form = form
        self.out = []
        self.ended = False
        self.closed = False
        self.cmd = re.compile(r"dumpsys %s (%s|%s) 0x([0-9a-f]{8})(?: (%s|%s) (\S+))?\Z" % tuple(
            re.escape(x) for x in (form.service, form.set_verb, form.get_verb, form.float_flag, form.int_flag)))
        self.kind = {r.prop_id: r.vhal_type for r in form.rows}

    def send(self, line):
        if self.closed or self.ended:
            raise vc.ShellEnded("the fake shell has ended")
        if "; setsid sh -c '" in line:                # the guard's start; not in dev.lines
            self.dev.guards.append(line)
            self.out += ["", line.split("; ")[1][5:], "", line[:-1].rsplit("; echo ", 1)[1]]
            return
        assert ALLOWED.match(line), repr(line)
        ask = "; dumpsys --pid %s; " % self.form.service
        if ask in line:                               # the VHAL's process id, asked through the shell; not in dev.lines
            self.out += [p[5:] for p in line.split(ask)[0].split("; ")] + ["409", "", line[:-1].rsplit("; echo ", 1)[1]]
            return
        if re.search("; (cat /proc/uptime|cmd activity broadcast|setprop) ?", line):   # the time, the beat, the limits; not in dev.lines
            for part in line[:-1].split("; "):
                self.out += [part[5:]] if part.startswith("echo") else ["5000.00 1.00"] if part.startswith("cat ") else \
                    ["77.500000"] if part == "getprop debug.sdv.guard" else [""] if part.startswith("getprop ") else \
                    [] if part.startswith("setprop ") else ["Broadcasting: Intent { }"]
            return
        self.dev.lines.append(line)
        for part in line[:-1].split("; "):
            if part == "echo" or part.startswith("echo "):
                self.out.append(part[5:])
                continue
            m = self.cmd.match(part)
            assert m, part
            verb = "set" if m.group(1) == self.form.set_verb else "get"
            pid = int(m.group(2), 16)
            how = self.dev.script.get((verb, pid), "ok")
            if how == "ok" and verb == "set":
                self.out += [self.form.success_prefix + "synthetic prop=%d" % pid, ""]
            elif how == "ok":
                self.out += [self.form.get_value_mark + "synthetic prop=%d, value: %s}" % (pid, raw_of(self.kind[pid])), ""]
            elif how == "emulator_ok":
                self.out += [vm.SUCCESS_PREFIX + "synthetic prop=%d" % pid, ""]
            elif how == "noprop":
                self.out += [self.form.no_property + " %d" % pid]
            elif how == "fail":
                self.out += [self.form.set_failures[0] + " %d" % pid]
            elif how == "garbage":                    # a debug command whose syntax the device does not take
                self.out += ["Unknown option %s" % m.group(1)]
            elif how == "header":                     # a get whose value mark stands on its second line
                self.out += ["Property 0x%08x:" % pid,
                             self.form.get_value_mark + "synthetic prop=%d, value: %s}" % (pid, raw_of(self.kind[pid])), ""]
            elif how == "board" and verb == "set":    # the board's reply shapes, in its own words (values made up)
                self.out += ["Set property: VehiclePropValue{timestamp: 0, areaId: 0, prop: %d, status: AVAILABLE, "
                             "value: RawPropValues{int32Values: [], floatValues: [], int64Values: [], byteValues: [], "
                             "stringValue: }}" % pid, ""]
            elif how == "board":
                self.out += [board_get_line(pid, raw_of(self.kind[pid])), ""]
            elif how in BAD_VALUES:                   # a get in the board's shape whose value is not the row's kind
                self.out += [board_get_line(pid, BAD_VALUES[how](self.kind[pid]), self.form.get_value_mark), ""]
            elif how == "board_noprop":
                self.out += ["No property %d" % pid]
            elif how == "board_echo":                 # a get failing as the board's refused --set does, value made up
                self.out += ["%s: %s, error: property: %d not registered: INVALID_ARG"
                             % (self.form.set_failures[0],
                                board_get_line(pid, raw_of(self.kind[pid]), self.form.get_value_mark)[3:], pid)]
            elif how == "board_refused":
                self.out += ["failed to set property: VehiclePropValue{timestamp: 0, areaId: 0, prop: %d, status: "
                             "AVAILABLE, value: RawPropValues{int32Values: [], floatValues: [], int64Values: [], "
                             "byteValues: [], stringValue: }}, error: property: %d not registered: INVALID_ARG"
                             % (pid, pid)]
            else:
                raise AssertionError(how)

    def readline(self, timeout):
        if self.out:
            return self.out.pop(0)
        if self.ended:
            raise vc.ShellEnded("EOF")
        self.dev.clock.t += timeout
        return None

    def close(self):
        self.closed = True


class NetDevice(FakeDevice):
    """A device on a network serial: the adb server knows it only after a connect, as after `adb kill-server`."""

    def __init__(self, clock, form=None):
        super().__init__(clock)
        self.serial = NET
        self.form = form
        self.known = False                # whether the adb server knows the device
        self.connect_answers = []         # each connect takes the next; the last stands; empty means True
        self.reachable = True
        if form is not None:
            self.services_list = ["  SurfaceFlinger", "  " + form.service]

    def connect(self):
        self.calls.append("connect")
        ok = self.connect_answers.pop(0) if len(self.connect_answers) > 1 else (
            self.connect_answers[0] if self.connect_answers else True)
        ok = ok and self.reachable
        if ok:
            self.known = True
        return ok

    def get_state(self):
        self.calls.append("get_state")
        return self.state if self.known else "error: device '%s' not found" % self.serial

    def open_shell(self):
        if self.form is None:
            return super().open_shell()
        self.calls.append("open_shell")
        sh = FormShell(self, self.form)
        self.shells.append(sh)
        return sh

    def kill_server(self):
        """`adb kill-server`: the shell ends and the new server knows no network device."""
        self.shells[-1].ended = True
        self.known = False


def board_meta(tmp_path, ids=None):
    """The stand-in metadata with each row's id replaced by the board table's (made-up) id."""
    doc = json.loads(STANDIN.read_text(encoding="utf-8"))
    ids = BOARD_ID if ids is None else ids
    for e in doc:
        if e.get("name") == "VehicleProperty":
            for v in e["values"]:
                for n, pid in EMU_ID.items():
                    if v.get("value") == pid:
                        v["value"] = ids[n]
    p = tmp_path / "board-meta.json"
    p.write_text(json.dumps(doc), encoding="utf-8")
    return p


def board_sink(tmp_path, form=None, meta=True, **kw):
    """The sink in the board form on a fake adb; with the stand-in metadata on the board's ids unless meta is False."""
    clock = FakeClock()
    form = form if form is not None else board()
    dev = NetDevice(clock, form)
    for k, v in kw.items():
        setattr(dev, k, v)
    logs = []
    sink = vc.Sink(dev, clock, logs.append, meta=str(board_meta(tmp_path)) if meta else None, form=form)
    return sink, dev, clock, logs


CMD_ID = re.compile(r"0x([0-9a-f]{8})")


def ids_in(line):
    return [int(x, 16) for x in CMD_ID.findall(line)]


# --- the forms -------------------------------------------------------------------------------------------------------

def test_the_emulator_form_is_the_maps_own_values_and_its_lines_are_unchanged():
    e = vf.EMULATOR
    assert e.name == "emulator" and vf.form_named("emulator") is e
    assert e.service == vm.SERVICE and e.rows == vm.ROWS and e.unsupported == frozenset()
    assert (e.set_verb, e.get_verb, e.float_flag, e.int_flag) == ("--set", "--get", "-f", "-i")
    assert e.success_prefix == vm.SUCCESS_PREFIX and e.no_property == vm.NO_PROPERTY
    assert e.set_failures + (e.no_property,) == vm.FAILURE_STRINGS
    assert e.needs_meta is False and e.network_only is False
    for r in vm.ROWS:
        v = 1.5 if r.vhal_type == "FLOAT" else 8
        assert e.set_command(r, v) == vm.set_command(r, v)
        assert e.get_command(r.prop_id) == vm.get_command(r.prop_id)
    assert vm.set_command(vm.row("R1"), 12.5) == ("dumpsys android.hardware.automotive.vehicle.IVehicle/default"
                                                 " --set 0x11600207 -f 12.5")


def test_the_board_table_as_it_stands_holds_the_values_read_on_the_board():
    assert set(vf.BOARD) == set(STRING_KEYS) | {"rows"}
    assert list(vf.BOARD["rows"]) == sorted(ORDER)
    for path in value_paths(BOARD_READ):
        v, want = vf.BOARD, BOARD_READ
        for part in path.split("."):
            v, want = v[part], want[part]
        assert v == want and type(v) is type(want), (path, v)
    assert vf.BOARD == BOARD_READ


# The reads a board-table comment can name, in plain words, and those each value's comment in vhal_form.BOARD names,
# exactly: its own read, and the reads that used it.
READS = ("the services read", "the --help read", "the --list read", "the first --set", "the refused --set",
         "the refused --get", "each row's --get") + tuple("the %s --get" % n for n in ORDER)
BOARD_LOGS: Dict[str, Any] = {
    "service": {"the services read"},
    "set_verb": {"the --help read", "the first --set"},
    "get_verb": {"the --help read", "each row's --get"},
    "float_flag": {"the --help read", "the first --set"},
    "int_flag": {"the --help read", "the refused --set"},
    "success_prefix": {"the first --set"},
    "set_failures": {"the refused --set"},
    "no_property": {"the refused --get"},
    "get_value_mark": {"each row's --get"},
}
BOARD_LOGS.update({n: {"the --list read", "the %s --get" % n} for n in ORDER})


def reads_named(comment):
    """The reads of READS a comment names."""
    return {r for r in READS if r in comment}


MUTATORS = {"update", "setdefault", "pop", "popitem", "clear", "append", "extend", "insert", "remove", "sort",
            "reverse", "__setitem__", "__delitem__"}


def test_the_board_table_is_written_in_literals_each_naming_the_read_it_came_from():
    src = (AAOS / "vhal_form.py").read_text(encoding="utf-8")
    node = next(n for n in ast.parse(src).body
                if isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name) and n.target.id == "BOARD")
    for sub in ast.walk(node.value):                  # never a name, such as vhal_map's own value, nor a call
        assert isinstance(sub, (ast.Dict, ast.List, ast.Constant, ast.Load)), ast.dump(sub)
    # Nor a value put in after the table: no other statement of the package's modules rebinds BOARD or stores into it.
    for path in sorted(AAOS.glob("*.py")):
        mod = ast.parse(path.read_text(encoding="utf-8"))
        parent = {c: p for p in ast.walk(mod) for c in ast.iter_child_nodes(p)}
        for n in ast.walk(mod):
            if isinstance(n, ast.Name) and n.id == "BOARD" and path.name == "vhal_form.py" and n.lineno != node.lineno:
                assert isinstance(n.ctx, ast.Load), (path.name, n.lineno)
            elif not (isinstance(n, ast.Attribute) and n.attr == "BOARD"):
                continue
            top = n
            while isinstance(parent.get(top), (ast.Subscript, ast.Attribute)) and parent[top].value is top:
                top = parent[top]
                assert not (isinstance(top, ast.Attribute) and top.attr in MUTATORS), (path.name, top.lineno)
            assert isinstance(getattr(top, "ctx", ast.Load()), ast.Load), (path.name, top.lineno)
        assert not any(isinstance(n, ast.Global) and "BOARD" in n.names for n in ast.walk(mod)), path.name
    keyed = [ln for ln in src.split("\n")[node.lineno:node.end_lineno] if re.match(r'\s*"\w+": ', ln)]
    assert len(keyed) == len(STRING_KEYS) + 1 + len(ORDER)
    seen = set()
    for ln in keyed:                                  # each value's comment names its own read, the reads that used it
        m = re.match(r'\s*"(\w+)": ', ln)
        key = m.group(1) if m else ""
        if key != "rows":
            assert "#" in ln, ln
            named = reads_named(ln.split("#", 1)[1])
            assert named == BOARD_LOGS[key], (key, sorted(named))
            assert not re.search(r"\.txt\b|\blines? \d", ln.split("#", 1)[1]), ln    # no log file name, no line number
            seen.add(key)
    assert seen == set(BOARD_LOGS)
    # Each value's comment names the same reads as its entry in BOARD_READ, read from this file's own source.
    read_src = Path(__file__).read_text(encoding="utf-8")
    read_node = next(n for n in ast.parse(read_src).body
                     if isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name) and n.target.id == "BOARD_READ")
    board_reads, read_reads = comment_reads(src, node), comment_reads(read_src, read_node)
    assert set(board_reads) == set(read_reads) == set(BOARD_LOGS), (sorted(board_reads), sorted(read_reads))
    for key, named in board_reads.items():
        assert named and named == read_reads[key] == BOARD_LOGS[key], (key, named, read_reads[key])


def comment_reads(src, node):
    """{key: the reads its comment names} for a board table's literal in src: each string key's line, and each row's
    line (BOARD_READ's R1 shares its line with `"rows": {`); the `rows` line itself is skipped."""
    out: Dict[str, Any] = {}
    for ln in src.split("\n")[node.lineno - 1:node.end_lineno]:
        code, _sep, comment = ln.partition("#")
        keys = [k for k in re.findall(r'"(\w+)": ', code) if k != "rows"]
        if keys and keys[0] in BOARD_LOGS:
            assert keys[0] not in out, keys[0]
            out[keys[0]] = reads_named(comment)
    return out


def test_the_board_form_as_it_stands_is_built_from_the_values_read_on_the_board():
    b = vf.board_form()
    assert vf.form_named("board") == b
    assert b.name == "board" and b.needs_meta is False and b.network_only is True and b.strict_get is True
    assert (b.service, b.set_verb, b.get_verb, b.float_flag, b.int_flag) == (READ_SERVICE, "--set", "--get", "-f", "-i")
    assert b.success_prefix == "Set property: " and b.set_failures == ("failed to set property",)
    assert b.no_property == "No property" and b.get_value_mark == "VehiclePropValue{"
    assert [(r.name, r.prop_id) for r in b.rows] == [(n, BOARD_READ["rows"][n]["id"]) for n in sorted(ORDER)]
    assert b.unsupported == frozenset()
    assert b.set_command(b.row("R1"), 12.5) == "dumpsys %s --set 0x11600207 -f 12.5" % READ_SERVICE
    assert b.set_command(b.row("R4"), 8) == "dumpsys %s --set 0x11400400 -i 8" % READ_SERVICE
    assert b.get_command(b.row("R6").prop_id) == "dumpsys %s --get 0x11400e03" % READ_SERVICE


def test_the_board_form_with_the_two_values_the_second_day_read_unset_is_refused_naming_exactly_them(monkeypatch):
    doc = with_value(with_value(BOARD_READ, "no_property", None), "set_failures", None)
    monkeypatch.setattr(vf, "BOARD", doc)
    with pytest.raises(vf.FormRefused) as e:
        vf.form_named("board")
    text = str(e.value)
    assert unset_named(text) == ["set_failures", "no_property"], text
    assert "never filled from the emulator's values" in text and "outside its set" not in text, text


def test_a_complete_board_table_gives_the_board_form_with_its_own_values():
    b = board()
    assert b.name == "board" and b.needs_meta is False and b.network_only is True
    assert (b.service, b.set_verb, b.get_verb, b.float_flag, b.int_flag) == (
        FULL["service"], "--put", "--read", "-F", "-I")
    assert b.success_prefix == "Standin put: " and b.set_failures == ("standin put refused",)
    assert b.no_property == "Standin unknown property" and b.get_value_mark == "StandinValue{"
    assert [r.name for r in b.rows] == [r.name for r in vm.ROWS]
    for r, er in zip(b.rows, vm.ROWS):
        assert r.prop_id == BOARD_ID[r.name] != er.prop_id
        assert (r.source, r.conversion, r.vhal_type, r.data_enum, r.writes) == (
            er.source, er.conversion, er.vhal_type, er.data_enum, er.writes)
    assert b.unsupported == frozenset({"R6"})
    assert b.set_command(b.row("R4"), 8) == "dumpsys %s --put 0x21400400 -I 8" % FULL["service"]
    assert b.set_command(b.row("R1"), -1.5) == "dumpsys %s --put 0x21600207 -F -1.5" % FULL["service"]
    assert b.get_command(0x21600208) == "dumpsys %s --read 0x21600208" % FULL["service"]
    assert b.set_outcome(["Standin put: x"]) == ("ok", [])
    assert b.set_outcome([vm.SUCCESS_PREFIX + "x"])[0] == "none"
    assert b.set_outcome(["standin put refused 1"])[0] == "failed"
    assert b.set_outcome(["Standin unknown property 1"])[0] == "failed"
    assert b.get_outcome(["Standin unknown property 1"]) == (False, [])
    assert b.get_outcome(["StandinValue{x}"]) == (True, [])
    assert b.get_outcome(["VehiclePropValue{x}"]) == (True, ["VehiclePropValue{x}"])


@pytest.mark.parametrize("path", value_paths(FULL))
@pytest.mark.parametrize("unset", [None, "UNVERIFIED"])
def test_one_board_value_unset_refuses_the_board_form_naming_it(path, unset):
    with pytest.raises(vf.FormRefused) as e:
        vf.board_form(with_value(FULL, path, unset))
    text = str(e.value)
    assert "never filled from the emulator's values" in text, text
    unset_list = text.split(UNSET_HEAD)[1].split(";")[0]
    assert unset_list.split(", ") == [named(path)], text


@pytest.mark.parametrize("unset", [[], [None], ["UNVERIFIED"], ["standin put refused", "UNVERIFIED"]])
def test_a_failure_list_with_an_unset_entry_refuses_the_board_form(unset):
    with pytest.raises(vf.FormRefused, match="set_failures"):
        vf.board_form(full(set_failures=unset))


def test_a_missing_or_unknown_board_key_is_refused():
    for key in STRING_KEYS + ("rows",):
        doc = full()
        del doc[key]
        with pytest.raises(vf.FormRefused, match=key):
            vf.board_form(doc)
    with pytest.raises(vf.FormRefused, match="sevrice"):
        vf.board_form(full(sevrice="x"))
    doc = full()
    del doc["rows"]["R3"]
    with pytest.raises(vf.FormRefused, match="R3"):
        vf.board_form(doc)
    doc = full()
    doc["rows"]["R7"] = {"id": 0x21600300, "supported": True}
    with pytest.raises(vf.FormRefused, match="R7"):
        vf.board_form(doc)
    doc = full()
    doc["rows"]["R1"]["area"] = 0
    with pytest.raises(vf.FormRefused, match="area"):
        vf.board_form(doc)


@pytest.mark.parametrize("path, bad", [
    ("service", "android.hardware.automotive.vehicle.IVehicle/default; reboot"),
    ("service", "IVehicle/default $(id)"),
    ("service", "IVehicle default"),
    ("service", "-x"),
    ("service", 5),
    ("set_verb", "--set; reboot"), ("set_verb", "set"), ("set_verb", "--Set"), ("set_verb", "--"),
    ("get_verb", "--get 0x1"), ("get_verb", 1),
    ("float_flag", "f"), ("float_flag", "-f;"), ("float_flag", "--f"), ("float_flag", "-"),
    ("int_flag", "-i 1"), ("int_flag", True),
    ("success_prefix", ""), ("success_prefix", "   "), ("success_prefix", "Set\tproperty"), ("success_prefix", 3),
    ("set_failures", "failed to set property"), ("set_failures", ["ok", ""]), ("set_failures", ["\x1b[31m"]),
    ("no_property", ""), ("get_value_mark", "x" * 201),
    ("rows.R1.id", "0x11600207"), ("rows.R1.id", True), ("rows.R1.id", 0), ("rows.R1.id", -1),
    ("rows.R1.id", 0x100000000), ("rows.R1.id", 1.0),
    ("rows.R2.supported", 1), ("rows.R2.supported", "yes"),
    ("get_verb", "--put"), ("int_flag", "-F"), ("success_prefix", "S"), ("get_value_mark", "Val"),
    ("no_property", "abc"), ("set_failures", ["abc"]),
    ("get_value_mark", "    "), ("success_prefix", "    "), ("no_property", "    "), ("set_failures", ["    "]),
])
@holds("a reply string of spaces only refuses the board form")
def test_a_board_value_outside_its_set_is_refused(path, bad):
    with pytest.raises(vf.FormRefused, match=re.escape(named(path))):
        vf.board_form(with_value(FULL, path, bad))


def test_two_rows_with_one_id_or_every_row_unsupported_are_refused():
    with pytest.raises(vf.FormRefused, match="R2"):
        vf.board_form(with_value(FULL, "rows.R2.id", BOARD_ID["R1"]))
    doc = full()
    for n in ORDER:
        doc["rows"][n]["supported"] = False
    with pytest.raises(vf.FormRefused, match="no row"):
        vf.board_form(doc)


def test_a_form_with_every_row_unsupported_refuses_the_start_before_any_line_is_sent():
    # board_form refuses such a table, so only a hand-built Form reaches the sink's own guard
    form = dataclasses.replace(vf.form_named("board"), unsupported=frozenset(ORDER))
    clock = FakeClock()
    dev = NetDevice(clock, form)
    logs = []
    sink = vc.Sink(dev, clock, logs.append, form=form)
    with pytest.raises(vc.Refused, match="no row is left to write"):
        sink.start()
    assert dev.lines == [], dev.lines


def test_an_unknown_form_is_refused():
    with pytest.raises(vf.FormRefused, match="tablet"):
        vf.form_named("tablet")
    assert vf.FORMS == ("emulator", "board")


# --- the SERIAL rule -------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("serial, kind", [
    ("emulator-5554", "local"), ("emulator-5556", "local"), ("0123456789ABCDEF", "local"), ("R5CT10ABCDE", "local"),
    (NET, "network"), ("192.0.2.2:1", "network"), ("198.51.100.254:65535", "network"), ("203.0.113.10:5037", "network"),
    ("0.0.0.0:5555", "network"), ("emulator-5682", "local"), ("a", "local"), ("255.255.255.255:65535", "network"),
    ("198.51.100.7:5555", "network"), ("localhost:5555", "network"), ("localhost:65535", "network"),
])
def test_the_serial_kinds(serial, kind):
    assert vf.serial_kind(serial) == kind
    assert vf.is_network(serial) is (kind == "network")


@pytest.mark.parametrize("serial", [
    "", "-s", "--serial", "emulator-5554;id", "emulator 5554", "emulator-5554\n", "a/b", "$(id)",
    "192.0.2.2:", ":5555", "192.0.2.2:0", "192.0.2.2:05555", "192.0.2.2:65536", "192.0.2.2:99999",
    "192.0.2.256:5555", "192.0.2.02:5555", "192.0.2:5555", "192.0.2.2.1:5555", "192.0.2.2:5555:1",
    "[2001:db8::1]:5555", "board.local:5555", "192.0.2.2:5555 ", chr(0xFF11) + ".0.2.2:5555",   # a fullwidth 1
    "192.0.2.2:" + chr(0x665) + "555", "localhost:0", "localhost:05555", "localhost:65536", "LOCALHOST:5555",
    "localhost.:5555", "localhost:", "xlocalhost:5555", "192.0.2.2:5555\t", "0x7f.0.0.1:5555", "192.0.2.2:+5555", "192.0.2.2:-1", "192.0.2.-2:5555",
    "emulator-5554:", "usb:1-1", ".emulator", "_x",
])
def test_a_serial_of_neither_form_is_refused(serial):
    with pytest.raises(vf.FormRefused):
        vf.serial_kind(serial)
    assert vf.is_network(serial) is False


def test_the_board_form_takes_a_network_serial_only():
    assert vf.check_serial(board(), NET) == "network"
    with pytest.raises(vf.FormRefused, match="HOST:PORT"):
        vf.check_serial(board(), "emulator-5554")
    assert vf.check_serial(vf.EMULATOR, "emulator-5554") == "local"
    assert vf.check_serial(vf.EMULATOR, NET) == "network"


def test_the_emulator_form_takes_localhost_port_and_the_board_form_does_not():
    assert vf.check_serial(vf.EMULATOR, "localhost:5555") == "network"
    with pytest.raises(vf.FormRefused, match="IPv4"):
        vf.check_serial(board(), "localhost:5555")
    assert vf.is_localhost("localhost:5555") and not vf.is_localhost(NET) and not vf.is_localhost("emulator-5554")


class Runner:
    """adb on a table keyed by the argument list after adb's path; notes every call."""

    def __init__(self, answers):
        self.answers = answers
        self.calls = []

    def __call__(self, argv, timeout):
        assert timeout > 0
        self.calls.append(list(argv[1:]))
        a = self.answers.get(tuple(argv[1:]), (0, ""))
        if isinstance(a, list):
            a = a.pop(0) if len(a) > 1 else a[0]
        if isinstance(a, BaseException):
            raise a
        return a


@pytest.mark.parametrize("answer, ok", [
    ((0, "connected to %s\n" % NET), True),
    ((0, "already connected to %s\r\n" % NET), True),
    ((0, "failed to connect to '%s': Connection refused\n" % NET), False),
    ((0, "cannot connect to %s: No route to host (113)\n" % NET), False),
    ((1, "connected to %s\n" % NET), False),
    ((0, ""), False),
    ((0, "* daemon not running; starting now at tcp:5037\n* daemon started successfully\nconnected to %s\n" % NET), True),
    ((0, "connected to 198.51.100.9:5555\n"), False),
    ((0, "already connected to 198.51.100.9:5555\n"), False),
    ((0, "connected to %s0\n" % NET), False),
    ((0, "x connected to %s\n" % NET), False),
])
def test_adb_connect_is_called_without_s_and_its_answer_read(answer, ok):
    run = Runner({("connect", NET): answer})
    dev = vs.AdbDevice("/w/adb.exe", NET, run=run, sleep=lambda s: None)
    assert dev.connect() is ok
    assert run.calls == [["connect", NET]]


def test_adb_root_on_a_network_serial_connects_again_before_wait_for_device():
    slept = []
    run = Runner({("connect", NET): [(0, "failed to connect to '%s': Connection refused\n" % NET),
                                     (0, "connected to %s\n" % NET)],
                  ("-s", NET, "shell", "id", "-u"): (0, "0\n")})
    dev = vs.AdbDevice("/w/adb.exe", NET, run=run, sleep=slept.append)
    assert dev.root() is True
    pre = ["-s", NET]
    assert run.calls == [pre + ["root"], ["connect", NET], ["connect", NET], pre + ["wait-for-device"],
                         pre + ["shell", "id", "-u"]]
    assert slept == [vs.ROOT_CONNECT_GAP_S]


def test_adb_root_on_a_network_serial_tries_connect_at_most_root_connect_tries_times():
    run = Runner({("connect", NET): (0, "failed to connect\n"), ("-s", NET, "shell", "id", "-u"): (0, "0\n")})
    dev = vs.AdbDevice("/w/adb.exe", NET, run=run, sleep=lambda s: None)
    dev.root()
    assert run.calls.count(["connect", NET]) == vs.ROOT_CONNECT_TRIES
    assert vs.ROOT_CONNECT_TRIES == 5 and vs.ROOT_CONNECT_GAP_S == 1.0


def test_adb_device_on_the_emulators_serial_never_connects():
    run = Runner({("-s", "emulator-5554", "shell", "id", "-u"): (0, "0\n"),
                  ("-s", "emulator-5554", "get-state"): (0, "device\n")})
    dev = vs.AdbDevice("/w/adb.exe", "emulator-5554", run=run)
    assert dev.root() is True and dev.get_state() == "device"
    assert not any("connect" in c for c in run.calls), run.calls


def test_the_start_on_a_network_serial_connects_before_get_state():
    clock = FakeClock()
    dev = NetDevice(clock)
    sink = vc.Sink(dev, clock, lambda m: None)
    sink.start()
    assert dev.calls == ["tool_present", "connect", "get_state", "root", "boot_completed", "services", "open_shell"]


def test_a_refused_connect_refuses_the_start_naming_the_serial():
    clock = FakeClock()
    dev = NetDevice(clock)
    dev.connect_answers = [False]
    sink = vc.Sink(dev, clock, lambda m: None)
    with pytest.raises(vc.Refused, match=re.escape("adb connect %s failed" % NET)):
        sink.start()
    assert dev.calls == ["tool_present", "connect"] and dev.shells == []


def test_the_start_on_the_emulators_serial_never_connects():
    clock = FakeClock()
    dev = FakeDevice(clock)
    sink = vc.Sink(dev, clock, lambda m: None)
    sink.start()
    assert "connect" not in dev.calls


def test_after_adb_kill_server_the_reconnect_path_connects_again_and_resends_every_row():
    clock = FakeClock()
    dev = NetDevice(clock)
    logs = []
    sink = vc.Sink(dev, clock, logs.append)
    sink.start()
    offer(sink, DRIVE)
    sink.tick()
    dev.kill_server()
    del dev.calls[:]
    sink.tick()                               # the shell's end is found
    assert not sink.connected
    clock.advance(vc.RECONNECT_S)
    offer(sink, DRIVE)
    sink.tick()
    assert sink.connected, logs
    assert dev.calls[:2] == ["connect", "get_state"]
    assert ids_in(dev.lines[-1]) == [EMU_ID[n] for n in ORDER for _ in (0, 1)]
    assert any("reconnected to %s" % NET in x for x in logs), logs


def test_after_adb_reboot_the_reconnect_path_tries_until_the_board_is_back_then_resends():
    clock = FakeClock()
    dev = NetDevice(clock)
    logs = []
    sink = vc.Sink(dev, clock, logs.append)
    sink.start()
    offer(sink, DRIVE)
    sink.tick()
    dev.kill_server()                         # a reboot drops the connection as the server's restart does
    dev.reachable = False
    sink.tick()
    tries = 0
    for _ in range(3):
        clock.advance(vc.RECONNECT_S)
        sink.tick()
        tries += 1
        assert not sink.connected
    assert dev.calls.count("connect") == 1 + tries
    dev.reachable = True
    dev.boot_after = 1
    clock.advance(vc.RECONNECT_S)
    sink.tick()
    assert not sink.connected                 # connected, but the boot is not complete yet
    clock.advance(vc.RECONNECT_S)
    offer(sink, DRIVE)
    sink.tick()
    assert sink.connected
    assert ids_in(dev.lines[-1])[::2] == [EMU_ID[n] for n in ORDER]
    assert any("adb connect %s failed" % NET in x for x in logs), logs


def test_the_emulators_serial_reconnects_without_connect():
    clock = FakeClock()
    dev = FakeDevice(clock)
    sink = vc.Sink(dev, clock, lambda m: None)
    sink.start()
    offer(sink, DRIVE)
    sink.tick()
    dev.shells[-1].ended = True
    sink.tick()
    clock.advance(vc.RECONNECT_S)
    sink.tick()
    assert sink.connected and "connect" not in dev.calls


# --- the sink in the board form --------------------------------------------------------------------------------------

def test_the_board_form_starts_without_meta_and_asks_every_supported_row_before_the_first_write(tmp_path):
    sink, dev, clock, logs = board_sink(tmp_path, meta=False)
    sink.start()
    assert sink.connected and sink.unsupported == {"R6"}, logs
    assert len(dev.lines) == 1
    asked = [c for c in dev.lines[0][:-1].split("; ") if not c.startswith("echo")]
    assert asked == ["dumpsys %s --read 0x%08x" % (FULL["service"], BOARD_ID[n]) for n in ORDER if n != "R6"], asked
    offer(sink, DRIVE)
    sink.tick()
    assert len(dev.lines) == 2 and " --put " in dev.lines[1] and " --read " not in dev.lines[1]
    for n in ("R1", "R2", "R3", "R4", "R5"):
        assert sink.counts[n].written == 1, (n, logs)


def test_a_form_that_needs_meta_still_refuses_its_start_without_it_before_any_adb_call():
    form = dataclasses.replace(board(), needs_meta=True)
    clock = FakeClock()
    dev = NetDevice(clock, form)
    sink = vc.Sink(dev, clock, lambda m: None, form=form)
    with pytest.raises(vc.Refused, match="--meta"):
        sink.start()
    assert dev.calls == []


@pytest.mark.parametrize("how", sorted(BAD_VALUES))
@pytest.mark.parametrize("n", ORDER[:5])
def test_a_board_get_whose_value_is_not_the_rows_kind_refuses_the_start_naming_it(tmp_path, n, how):
    sink, dev, clock, logs = board_sink(tmp_path, meta=False)
    dev.script = {("get", BOARD_ID[n]): how}
    r = board().row(n)
    with pytest.raises(vc.Refused) as e:
        sink.start()
    text = str(e.value)
    assert text.startswith("%s %s 0x%08x: " % (n, r.prop, BOARD_ID[n])), text
    assert FIELD[r.vhal_type] in text and "board form" in text, text
    assert dev.shells[-1].closed and not sink.connected and len(dev.lines) == 1


@pytest.mark.parametrize("meta", [False, True])
def test_the_kind_check_runs_with_meta_given_too(tmp_path, meta):
    sink, dev, clock, logs = board_sink(tmp_path, meta=meta)
    dev.script = {("get", BOARD_ID["R1"]): "board_other_kind"}
    with pytest.raises(vc.Refused, match=r"\AR1 PERF_VEHICLE_SPEED 0x21600207: .*floatValues"):
        sink.start()
    assert len(dev.lines) == 1


def test_the_board_form_refuses_a_local_serial_before_any_adb_call(tmp_path):
    sink, dev, clock, logs = board_sink(tmp_path, serial="emulator-5554")
    with pytest.raises(vc.Refused, match="HOST:PORT"):
        sink.start()
    assert dev.calls == []


def test_a_serial_of_neither_form_refuses_the_start_before_any_adb_call():
    clock = FakeClock()
    dev = FakeDevice(clock)
    dev.serial = "emulator-5554;reboot"
    sink = vc.Sink(dev, clock, lambda m: None)
    with pytest.raises(vc.Refused, match="serial"):
        sink.start()
    assert dev.calls == []


def test_the_board_forms_meta_check_uses_its_own_ids(tmp_path):
    sink, dev, clock, logs = board_sink(tmp_path)
    sink.start()
    assert sink.connected
    clock = FakeClock()
    dev = NetDevice(clock, board())
    sink = vc.Sink(dev, clock, lambda m: None, meta=str(STANDIN), form=board())
    with pytest.raises(vc.Refused, match="meta check"):
        sink.start()
    assert dev.calls == []
    assert vm.meta_check(STANDIN) == []
    assert vm.meta_check(board_meta(tmp_path), rows=board().rows[:5]) == []


def test_the_board_forms_meta_check_skips_a_row_it_names_unsupported(tmp_path):
    ids = dict(BOARD_ID)
    ids["R6"] = 0x21400e99                    # the metadata lacks the unsupported row's id
    clock = FakeClock()
    dev = NetDevice(clock, board())
    sink = vc.Sink(dev, clock, lambda m: None, meta=str(board_meta(tmp_path, ids)), form=board())
    sink.start()
    ids["R5"] = 0x21400499
    sink = vc.Sink(NetDevice(clock, board()), clock, lambda m: None, meta=str(board_meta(tmp_path, ids)), form=board())
    with pytest.raises(vc.Refused, match="R5"):
        sink.start()


def test_the_board_form_asks_and_writes_with_its_own_service_verbs_flags_and_ids(tmp_path):
    sink, dev, clock, logs = board_sink(tmp_path)
    sink.start()
    start_line = dev.lines[0]
    assert ids_in(start_line)[::2] == [BOARD_ID[n] for n in ORDER if n != "R6"]
    assert " --read 0x" in start_line and " --get " not in start_line
    offer(sink, DRIVE)
    sink.tick()
    line = dev.lines[-1]
    assert FULL["service"] + " --put 0x21400400 -I 8" in line
    assert FULL["service"] + " --put 0x21600207 -F 12.5" in line
    assert vm.SERVICE not in line and " --set " not in line and " -f " not in line and " -i " not in line
    assert not set(EMU_ID.values()) & set(ids_in(line))
    for n in ("R1", "R2", "R3", "R4", "R5"):
        assert sink.counts[n].written == 1, (n, logs)


def test_a_row_the_board_table_names_unsupported_is_named_once_never_asked_never_written(tmp_path):
    sink, dev, clock, logs = board_sink(tmp_path)
    sink.start()
    assert "R6" in sink.unsupported
    assert [x for x in logs if x.startswith("R6 ")] == [
        "R6 HAZARD_LIGHTS_STATE 0x21400e03: unsupported in the board form's table; never written"]
    for v in (True, False, True):
        sink.offer(HAZARD, v)
        offer(sink, {SPEED: 1.0 + v})
        sink.tick()
    assert all(BOARD_ID["R6"] not in ids_in(ln) for ln in dev.lines)
    assert sink.counts["R6"].written == 0
    assert "R6 HAZARD_LIGHTS_STATE 0x21400e03: written 0" in sink.close()


@pytest.mark.parametrize("meta", [False, True])
def test_a_board_get_answering_its_no_property_refuses_the_start_naming_that_row(tmp_path, meta):
    sink, dev, clock, logs = board_sink(tmp_path, meta=meta)
    dev.script = {("get", BOARD_ID["R3"]): "noprop"}
    with pytest.raises(vc.Refused, match=r"\AR3 PERF_STEERING_ANGLE 0x21600209: .*'Standin unknown property'"):
        sink.start()
    assert dev.shells[-1].closed and not sink.connected and len(dev.lines) == 1


def test_a_board_start_with_every_row_answering_no_property_is_refused_naming_the_first_asked(tmp_path):
    sink, dev, clock, logs = board_sink(tmp_path, meta=False)
    dev.script = {("get", BOARD_ID[n]): "noprop" for n in ("R1", "R2", "R3", "R4", "R5")}
    with pytest.raises(vc.Refused, match=r"\AR4 GEAR_SELECTION 0x21400400: "):
        sink.start()
    assert dev.shells[-1].closed


@holds("a reply holding neither the value mark nor the no-property string refuses the start")
def test_a_board_get_the_device_does_not_understand_refuses_the_start(tmp_path):
    sink, dev, clock, logs = board_sink(tmp_path)
    dev.script = {("get", BOARD_ID[n]): "garbage" for n in ("R1", "R2", "R3", "R4", "R5")}
    with pytest.raises(vc.Refused, match="R4 .*the board form's get was not understood"):
        sink.start()
    assert dev.shells[-1].closed and not sink.connected


def test_one_board_row_whose_get_is_not_understood_refuses_the_start_naming_it(tmp_path):
    sink, dev, clock, logs = board_sink(tmp_path)
    dev.script = {("get", BOARD_ID["R3"]): "garbage"}
    with pytest.raises(vc.Refused, match=r"R3 PERF_STEERING_ANGLE 0x21600209: the board form's get was not understood"):
        sink.start()
    assert dev.shells[-1].closed
    assert vf.EMULATOR.strict_get is False and board().strict_get is True


def test_the_board_form_judges_a_write_by_its_own_success_line_only(tmp_path):
    sink, dev, clock, logs = board_sink(tmp_path)
    dev.script = {("set", BOARD_ID["R4"]): "emulator_ok", ("set", BOARD_ID["R5"]): "fail"}
    sink.start()
    offer(sink, DRIVE)
    sink.tick()
    assert sink.counts["R4"].failed == 1 and sink.counts["R4"].written == 0
    assert sink.counts["R5"].failed == 1
    assert sink.counts["R1"].written == 1
    assert any("R4 GEAR_SELECTION 0x21400400: --set no success line" in x for x in logs), logs
    assert any("R5 CURRENT_GEAR 0x21400401: --set failed to set" in x for x in logs), logs


@holds("a `--get` whose value mark stands on a later line takes the row as known")
def test_a_board_get_with_its_value_mark_on_a_later_line_takes_the_row_as_known(tmp_path):
    sink, dev, clock, logs = board_sink(tmp_path)
    dev.script = {("get", BOARD_ID[n]): "header" for n in ORDER}
    sink.start()
    assert sink.connected and sink.unsupported == {"R6"}, logs


def read_sink(script, meta=True):
    """The sink in the board form as BOARD stands, on a fake adb that answers in the board's reply shape; with the
    stand-in metadata (the emulator's ids, which are the board's) unless meta is False."""
    form = vf.form_named("board")
    clock = FakeClock()
    dev = NetDevice(clock, form)
    dev.script = {(v, r.prop_id): "board" for r in form.rows for v in ("set", "get")}
    dev.script.update({(v, form.row(n).prop_id): how for (v, n), how in script.items()})
    logs = []
    sink = vc.Sink(dev, clock, logs.append, meta=str(STANDIN) if meta else None, form=form)
    return sink, dev, form, logs


@pytest.mark.parametrize("meta", [False, True])
def test_the_board_form_as_it_stands_takes_the_boards_replies_and_writes_each_row_once(meta):
    sink, dev, form, logs = read_sink({}, meta=meta)
    sink.start()
    assert sink.connected and sink.unsupported == set(), logs
    assert len(dev.lines) == 1
    asked = [c for c in dev.lines[0][:-1].split("; ") if not c.startswith("echo")]
    assert asked == ["dumpsys %s --get 0x%08x" % (READ_SERVICE, BOARD_READ["rows"][n]["id"]) for n in ORDER]
    offer(sink, DRIVE)
    sink.tick()
    cmds = [c for c in dev.lines[-1][:-1].split("; ") if not c.startswith("echo")]
    assert [ids_in(c) for c in cmds] == [[BOARD_READ["rows"][n]["id"]] for n in ORDER], cmds
    for c, n in zip(cmds, ORDER):
        flag = "-f" if form.row(n).vhal_type == "FLOAT" else "-i"
        assert re.fullmatch(r"dumpsys %s --set 0x[0-9a-f]{8} %s \S+" % (re.escape(READ_SERVICE), flag), c), c
    for n in ORDER:
        assert (sink.counts[n].written, sink.counts[n].failed) == (1, 0), (n, logs)


def test_the_board_form_as_it_stands_reads_the_boards_refused_set_line():
    sink, dev, form, logs = read_sink({("set", "R4"): "board_refused"}, meta=False)
    sink.start()
    offer(sink, DRIVE)
    sink.tick()
    assert (sink.counts["R4"].written, sink.counts["R4"].failed) == (0, 1), logs
    assert sink.counts["R3"].written == 1 and sink.counts["R1"].written == 1
    assert any("R4 GEAR_SELECTION 0x11400400: --set failed to set" in x for x in logs), logs


@pytest.mark.parametrize("meta", [False, True])
@pytest.mark.parametrize("n", ["R1", "R2", "R3", "R4", "R5", "R6"])
def test_a_board_get_answering_no_property_refuses_the_start_in_the_board_form_as_it_stands(n, meta):
    sink, dev, form, logs = read_sink({("get", n): "board_noprop"}, meta=meta)
    r = form.row(n)
    with pytest.raises(vc.Refused) as e:
        sink.start()
    text = str(e.value)
    assert text.startswith("%s %s 0x%08x: " % (n, r.prop, BOARD_READ["rows"][n]["id"])), text
    assert "'No property'" in text and "names the row supported" in text, text
    assert dev.shells[-1].closed and not sink.connected and len(dev.lines) == 1
    assert all(sink.counts[m].written == 0 for m in ORDER)


@pytest.mark.parametrize("how", sorted(BAD_VALUES))
@pytest.mark.parametrize("n", ["R1", "R2", "R3", "R4", "R5", "R6"])
def test_a_board_get_whose_value_is_not_the_rows_kind_refuses_the_board_form_as_it_stands(n, how):
    sink, dev, form, logs = read_sink({("get", n): how}, meta=False)
    r = form.row(n)
    with pytest.raises(vc.Refused) as e:
        sink.start()
    text = str(e.value)
    assert text.startswith("%s %s 0x%08x: " % (n, r.prop, BOARD_READ["rows"][n]["id"])), text
    assert "holds no single %s value (%s)" % (r.vhal_type, FIELD[r.vhal_type]) in text, text
    assert dev.shells[-1].closed and not sink.connected and len(dev.lines) == 1


# --- the start check's parser, on the board's own line shapes --------------------------------------------------------

def test_the_value_kind_of_the_boards_get_lines():
    mark = BOARD_READ["get_value_mark"]
    f = board_get_line(0x11600207, raw_values(floats="[0.000000]"))      # the R1 --get's shape
    i = board_get_line(0x11400400, raw_values(ints="[0]"))               # the R4 --get's shape
    assert vm.get_value_kind([f, ""], mark) == "FLOAT"
    assert vm.get_value_kind([i, ""], mark) == "INT32"
    assert vm.get_value_kind([i + "\r"], mark) == "INT32"
    assert vm.get_value_kind([board_get_line(1, raw_values(ints="[-3]"))], mark) == "INT32"
    assert vm.get_value_kind([board_get_line(1, raw_values(floats="[-1.500000]"))], mark) == "FLOAT"
    assert vm.get_value_kind(["Property 0x11400400:", i], mark) == "INT32"
    assert vm.get_value_kind(["No property %d" % 0x11400400], mark) is None          # the refused --get's shape
    assert vm.get_value_kind([], mark) is None
    for bad in (raw_values(), raw_values(ints="[0]", floats="[0.000000]"), raw_values(ints="[0, 0]"),
                raw_values(floats="[0.000000, 0.000000]"), raw_values(ints="[ ]"), "RawPropValues{}",
                raw_values(ints="[0,0]")):
        assert vm.get_value_kind([board_get_line(1, bad)], mark) is None, bad
    assert vm.get_value_kind([i.replace(mark, "Other{")], mark) is None      # the value field off the mark's line
    assert vm.get_value_kind([i, f], mark) is None                           # two values of two kinds
    assert vm.get_value_kind([board_get_line(1, "RawPropValues{int32Values: [0]}")], mark) is None   # a field missing
    assert vm.get_value_kind([board_get_line(1, "RawPropValues{floatValues: [0.000000]}")], mark) is None
    assert vm.get_value_kind([i, i], mark) == "INT32"
    twice = i.replace("int64Values: []", "int32Values: [0]")
    assert vm.get_value_kind([twice], mark) is None                          # a field named twice
    assert vm.get_value_kind([f.replace("floatValues", "xfloatValues")], mark) is None


@pytest.mark.parametrize("n", ["R1", "R2", "R3", "R4", "R5", "R6"])
def test_the_value_kind_of_every_rows_board_line_with_a_trailing_cr(n):
    r = vf.form_named("board").row(n)
    line = board_get_line(r.prop_id, raw_of(r.vhal_type)) + "\r"
    assert vm.get_value_kind([line, ""], BOARD_READ["get_value_mark"]) == r.vhal_type
    wrong = board_get_line(r.prop_id, raw_of(other_kind(r.vhal_type))) + "\r"
    assert vm.get_value_kind([wrong], BOARD_READ["get_value_mark"]) == other_kind(r.vhal_type)


def test_the_emulator_forms_get_is_unchanged_by_the_kind_check():
    e = vf.EMULATOR
    for r in e.rows:
        assert e.get_reply(["VehiclePropValue{synthetic-get}", ""], r) == ("known", [])
        assert e.get_reply([board_get_line(r.prop_id, raw_of(other_kind(r.vhal_type)))], r)[0] == "known"
        assert e.get_reply(["No property %d" % r.prop_id], r) == ("unknown", [])
    b = vf.form_named("board")
    for r in b.rows:
        assert b.get_reply([board_get_line(r.prop_id, raw_of(r.vhal_type))], r) == ("known", [])
        assert b.get_reply([board_get_line(r.prop_id, raw_of(other_kind(r.vhal_type)))], r)[0] == "wrong kind"
        assert b.get_reply(["No property %d" % r.prop_id], r) == ("unknown", [])
        assert b.get_reply(["Unknown option --get"], r)[0] == "not understood"


def test_the_value_kind_holds_the_number_and_the_fields_no_row_fills():
    mark = BOARD_READ["get_value_mark"]
    for raw, kind in ((raw_values(ints="[+4]"), "INT32"), (raw_values(floats="[1e-3]"), "FLOAT"),
                      (raw_values(floats="[.5]"), "FLOAT"), (raw_values(floats="[nan]"), "FLOAT"),
                      (raw_values(floats="[-inf]"), "FLOAT"), (raw_values(floats="[3]"), "FLOAT"),
                      (raw_values(floats="[NaN]"), "FLOAT"), (raw_values(floats="[-Inf]"), "FLOAT"),   # upper case too
                      (raw_values(ints="[ ]", floats="[0.000000]"), "FLOAT"),        # a blank field is an empty one
                      (raw_values(ints="[0]", floats="[ ]"), "INT32")):
        assert vm.get_value_kind([board_get_line(1, raw)], mark) == kind, raw
    for raw in (raw_values(ints="[0]", longs="[5]"), raw_values(ints="[0]", octets="[1]"),
                raw_values(floats="[0.000000]", longs="[5]"), raw_values(floats="[0.000000]", octets="[1]"),
                raw_values(ints="[abc]"), raw_values(ints="[1.5]"), raw_values(ints="[0x10]"),
                raw_values(floats="[abc]"), raw_values(floats="[0.000000 1.000000]"), raw_values(ints="[0 1]"),
                raw_values(floats="[1.0.0]"), raw_values(ints="[-]")):
        assert vm.get_value_kind([board_get_line(1, raw)], mark) is None, raw
    assert vm.get_value_kind([board_get_line(1, raw_values(ints="[0]", longs="[ ]"))], mark) == "INT32"


def test_a_board_value_line_that_echoes_a_failure_is_not_understood():
    b = vf.form_named("board")
    for r in b.rows:
        line = board_get_line(r.prop_id, raw_of(r.vhal_type))
        echo = "%s: %s, error: property: %d not registered: INVALID_ARG" % (b.set_failures[0], line[3:], r.prop_id)
        assert b.get_reply([echo], r)[0] == "not understood"                     # the board's refused --set's shape
        assert b.get_reply([line + ", error: x"], r)[0] == "not understood"        # text after the value
        assert b.get_reply(["%s: %s" % (b.set_failures[0], line[3:])], r)[0] == "not understood"
        assert b.get_reply([line, echo], r)[0] == "not understood"
        assert b.get_reply([line + "  \r", ""], r) == ("known", [])
        assert vf.EMULATOR.get_reply([echo], r)[0] == "known"                       # the emulator form is unchanged


@pytest.mark.parametrize("n", ["R1", "R2", "R3", "R4", "R5", "R6"])
def test_a_board_get_echoing_a_failure_refuses_the_start_naming_the_row(n):
    sink, dev, form, logs = read_sink({("get", n): "board_echo"}, meta=False)
    r = form.row(n)
    with pytest.raises(vc.Refused) as e:
        sink.start()
    text = str(e.value)
    assert text.startswith("%s %s 0x%08x: the board form's get was not understood" % (n, r.prop, r.prop_id)), text
    assert dev.shells[-1].closed and not sink.connected and len(dev.lines) == 1
    assert all(sink.counts[m].written == 0 for m in ORDER)


def test_the_texts_state_what_the_start_check_does_not_hold():
    readme = " ".join((AAOS / "README.md").read_text(encoding="utf-8").split())
    sink_part = readme[readme.index("## The sink"):readme.index("## ", readme.index("## The sink") + 3)]
    assert "never written (the board form refuses instead: see below)" in sink_part
    board_part = readme[readme.index("## The board form"):]
    board_part = board_part[:board_part.index("## ", 3)]
    for words in ("written as a number of that kind, with nothing in `int64Values` or `byteValues`",
                  "A value line that does not end in `}` or holds the board's `failed to set property`",
                  "The check does not hold the reply's `status`, its `prop` number, or a failure in other words",
                  "The reconnect path asks nothing again: the first write after a lost shell or the board's reboot "
                  "is not checked."):
        assert words in board_part, words
    core = " ".join((vc.__doc__ or "").split())
    assert "the first write after a lost shell or the board's reboot is not checked" in core
    form = " ".join((vf.__doc__ or "").split())
    assert "`status` and `prop` number are not read" in form and "the board's refused `--set` has that shape" in form
    assert "It does not read the line's `status` or its `prop` number." in " ".join((vm.__doc__ or "").split())


STRINGS = ["12.5; reboot", "$(reboot)", "1\nreboot", "`id`", "0x11600207", "-f 1", "8", "true", "NaN", ""]


@pytest.mark.parametrize("text", STRINGS)
def test_no_string_from_the_source_reaches_the_board_forms_shell(tmp_path, text):
    sink, dev, clock, logs = board_sink(tmp_path)
    sink.start()
    for p in (SPEED, SPEED_KMH, STEER, GEARP, HAZARD):
        sink.offer(p, text)
    sink.offer(SPEED, {"v": text})
    sink.offer(GEARP, [text])
    sink.tick()
    assert len(dev.lines) == 1                # nothing was written: only the start's line
    assert all(sink.counts[n].written == 0 for n in ORDER)
    assert all(sink.counts[n].out_of_range == 1 for n in ("R1", "R2", "R3", "R4", "R5"))
    for p in (SPEED_KMH, STEER, GEARP, HAZARD):
        sink.offer(p, text)
    sink.offer(SPEED, 12.5)
    sink.tick()
    assert len(dev.lines) == 2 and ALLOWED.match(dev.lines[1]), dev.lines
    cmds = [c for c in dev.lines[1][:-1].split("; ") if not c.startswith("echo")]
    assert cmds == ["dumpsys %s --put 0x21600207 -F 12.5" % FULL["service"]], cmds


# --- the CLI and the launcher ----------------------------------------------------------------------------------------

def sink_main(argv, device=None):
    out, err = io.StringIO(), io.StringIO()
    rc = vs.main(argv, device=device, clock=FakeClock(), stdin=io.BytesIO(b""), out=out, err=err,
                 install_signals=False)
    return rc, out.getvalue(), err.getvalue()


@pytest.mark.parametrize("argv", [
    ["--form", "board"],
    ["--form", "board", "--serial", "emulator-5554"],
    ["--serial", "emulator-5554;id"],
    ["--serial", "192.0.2.2:0"],
    ["--form", "tablet"],
])
def test_the_sink_cli_refuses_a_serial_the_form_cannot_take_as_a_usage_error(argv):
    dev = FakeDevice(FakeClock())
    with pytest.raises(SystemExit) as e:
        sink_main(argv, device=dev)
    assert e.value.code == 2 and dev.calls == []


def test_the_sink_cli_refuses_the_board_form_while_its_values_are_unset_before_any_adb_call(tmp_path, monkeypatch):
    monkeypatch.setattr(vf, "BOARD", all_unset())
    clock = FakeClock()
    dev = NetDevice(clock)
    rc, out, err = sink_main(["--form", "board", "--serial", NET, "--meta", str(board_meta(tmp_path))], device=dev)
    assert rc == 1 and dev.calls == []
    assert "refused" in err and "service" in err and "R1.id" in err and "the board's reads" in err, err


def test_the_sink_cli_runs_the_board_form_on_a_complete_table(tmp_path, monkeypatch):
    monkeypatch.setattr(vf, "BOARD", full())
    clock = FakeClock()
    dev = NetDevice(clock, board())
    rc, out, err = sink_main(["--form", "board", "--serial", NET, "--meta", str(board_meta(tmp_path))], device=dev)
    assert rc == 0, err
    assert dev.calls[:2] == ["tool_present", "connect"]
    assert " --read 0x21400400" in dev.lines[0]


def test_the_sink_cli_runs_the_board_form_without_meta(monkeypatch):
    monkeypatch.setattr(vf, "BOARD", full())
    clock = FakeClock()
    dev = NetDevice(clock, board())
    rc, out, err = sink_main(["--form", "board", "--serial", NET], device=dev)
    assert rc == 0, err
    assert dev.calls[:2] == ["tool_present", "connect"]
    assert " --read 0x21400400" in dev.lines[0] and " --put " not in dev.lines[0]


def test_the_sink_cli_refuses_the_board_form_whose_start_check_gets_no_property_naming_the_row(monkeypatch):
    monkeypatch.setattr(vf, "BOARD", full())
    clock = FakeClock()
    dev = NetDevice(clock, board())
    dev.script = {("get", BOARD_ID["R2"]): "noprop"}
    rc, out, err = sink_main(["--form", "board", "--serial", NET], device=dev)
    assert rc == 1 and len(dev.lines) == 1
    assert "vhal_sink: refused: R2 PERF_VEHICLE_SPEED_DISPLAY 0x21600208: " in err, err


def test_the_sink_cli_keeps_the_emulators_default_serial():
    assert vf.resolve(None, None, vs.DEFAULT_SERIAL) == ("emulator", "emulator-5554")
    clock = FakeClock()
    dev = FakeDevice(clock)
    rc, out, err = sink_main([], device=dev)
    assert rc == 0, err
    assert vs.DEFAULT_SERIAL == "emulator-5554"
    assert err.split("\n")[0] == "vhal_sink: form emulator on emulator-5554", err


@pytest.mark.parametrize("serial", [NET, "203.0.113.10:5555", "127.0.0.1:5555"])
def test_the_sink_cli_refuses_a_serial_at_an_ipv4_address_with_no_form_named(serial):
    dev = NetDevice(FakeClock())
    with pytest.raises(SystemExit) as e:
        sink_main(["--serial", serial], device=dev)
    assert e.value.code == 2 and dev.calls == []
    with pytest.raises(vf.FormRefused, match="--form board .*--form emulator"):
        vf.resolve(None, serial, vs.DEFAULT_SERIAL)


def test_the_sink_cli_runs_the_emulator_form_on_a_network_serial_only_when_named():
    dev = NetDevice(FakeClock())
    rc, out, err = sink_main(["--form", "emulator", "--serial", NET], device=dev)
    assert rc == 0, err
    assert dev.calls[:3] == ["tool_present", "connect", "get_state"]
    assert "vhal_sink: form emulator on %s" % NET in err.split("\n"), err


def test_the_sink_cli_runs_the_emulator_form_on_localhost_with_no_form_named():
    dev = NetDevice(FakeClock())
    dev.serial = "localhost:5555"
    rc, out, err = sink_main(["--serial", "localhost:5555"], device=dev)
    assert rc == 0, err
    assert dev.calls[:2] == ["tool_present", "connect"]
    with pytest.raises(SystemExit) as e:
        sink_main(["--form", "board", "--serial", "localhost:5555"], device=NetDevice(FakeClock()))
    assert e.value.code == 2


def test_the_sink_cli_makes_the_real_adb_with_the_serial_given(tmp_path, monkeypatch):
    seen = []

    def stand_in(adb_path, serial, per_tick=False):
        seen.append(serial)
        if vf.is_network(serial):
            return NetDevice(FakeClock(), vf.form_named("board"))
        dev = FakeDevice(FakeClock())
        dev.serial = serial
        return dev

    monkeypatch.setattr(vs, "AdbDevice", stand_in)
    assert sink_main([])[0] == 0 and seen == ["emulator-5554"]
    assert sink_main(["--serial", "emulator-5556"])[0] == 0 and seen[-1] == "emulator-5556"
    monkeypatch.setattr(vf, "BOARD", full())
    rc, out, err = sink_main(["--form", "board", "--serial", NET, "--meta", str(board_meta(tmp_path))])
    assert rc == 0, err
    assert seen == ["emulator-5554", "emulator-5556", NET]


def launch(tmp_path, argv):
    import test_sdv_aaos_tap as tt
    return tt.launch(tmp_path, argv)


def test_the_launcher_hands_the_board_form_and_its_serial_to_the_sink(tmp_path, monkeypatch):
    monkeypatch.setattr(vf, "BOARD", full())
    rc, docker, out, err = launch(tmp_path, ["--beside", "demo", "--form", "board", "--serial", NET, "--meta", "/m.json",
                                             "--print"])
    assert rc == 0, err
    assert out.rstrip("\n").endswith("vhal_sink.py --serial %s --meta /m.json --form board" % NET), out
    assert vl.sink_argv("py", "s.py", NET, None, "/m.json", False, form="board") == [
        "py", "s.py", "--serial", NET, "--meta", "/m.json", "--form", "board"]
    assert vl.sink_argv("py", "s.py", "emulator-5554", None, None, False, form="emulator") == [
        "py", "s.py", "--serial", "emulator-5554"]


def test_the_launcher_hands_the_emulator_form_named_with_a_serial_at_an_ipv4_address(tmp_path):
    rc, docker, out, err = launch(tmp_path, ["--beside", "demo", "--form", "emulator", "--serial", NET, "--print"])
    assert rc == 0, err
    assert out.rstrip("\n").endswith("vhal_sink.py --serial %s --form emulator" % NET), out
    assert vl.sink_argv("py", "s.py", "localhost:5555", None, None, False) == ["py", "s.py", "--serial", "localhost:5555"]
    with pytest.raises(SystemExit) as e:
        launch(tmp_path, ["--beside", "demo", "--serial", NET, "--print"])
    assert e.value.code == 2


def test_the_launcher_refuses_the_board_form_while_its_values_are_unset_before_any_check(tmp_path, monkeypatch):
    monkeypatch.setattr(vf, "BOARD", all_unset())
    rc, docker, out, err = launch(tmp_path, ["--beside", "demo", "--form", "board", "--serial", NET, "--meta", "/m.json",
                                             "--print"])
    assert rc == 1 and out == "" and docker.calls == []
    assert "vhal_launch: refused: " in err and "the board's reads" in err, err


def test_the_launcher_runs_the_board_form_without_meta(tmp_path, monkeypatch):
    monkeypatch.setattr(vf, "BOARD", full())
    rc, docker, out, err = launch(tmp_path, ["--beside", "demo", "--form", "board", "--serial", NET, "--print"])
    assert rc == 0, err
    assert out.rstrip("\n").endswith("vhal_sink.py --serial %s --form board" % NET), out
    assert "--meta" not in out


def test_the_launcher_still_refuses_a_form_that_needs_meta_without_it(tmp_path, monkeypatch):
    monkeypatch.setattr(vf, "BOARD", full())
    needy = dataclasses.replace(board(), needs_meta=True)
    monkeypatch.setattr(vf, "form_named", lambda name: needy)
    with pytest.raises(SystemExit) as e:
        launch(tmp_path, ["--beside", "demo", "--form", "board", "--serial", NET, "--print"])
    assert e.value.code == 2
    rc, docker, out, err = launch(tmp_path, ["--beside", "demo", "--form", "board", "--serial", NET, "--meta", "/m.json",
                                             "--print"])
    assert rc == 0, err


@pytest.mark.parametrize("argv", [
    ["--form", "board"],
    ["--form", "board", "--serial", "emulator-5554"],
    ["--serial", "192.0.2.2:65536"],
    ["--serial", "-x"],
])
def test_the_launcher_refuses_a_serial_the_form_cannot_take_before_anything(tmp_path, argv):
    with pytest.raises(SystemExit) as e:
        launch(tmp_path, ["--beside", "demo", "--print"] + argv)
    assert e.value.code == 2


def test_the_launchers_emulator_line_is_unchanged(tmp_path):
    rc, docker, out, err = launch(tmp_path, ["--beside", "demo", "--print"])
    assert rc == 0 and out.rstrip("\n").endswith("vhal_sink.py --serial emulator-5554"), out


# --- the package -----------------------------------------------------------------------------------------------------

def test_vhal_form_imports_the_standard_library_and_vhal_map_only_and_is_lf_only():
    path = AAOS / "vhal_form.py"
    assert b"\r" not in path.read_bytes() and b"\r" not in Path(__file__).read_bytes()
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            mods = [a.name.split(".")[0] for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            mods = [(node.module or "").split(".")[0]]
        else:
            continue
        for m in mods:
            assert m in sys.stdlib_module_names or m == "vhal_map", m


def test_vhal_form_shares_no_name_with_cis_mypy_paths():
    lines = TOOLING.read_text(encoding="utf-8").split("\n")
    start = next(i for i, ln in enumerate(lines) if ln.strip().startswith("mypy --no-incremental"))
    words = []
    for ln in lines[start:]:
        words += ln.strip().rstrip("\\").split()
        if not ln.rstrip().endswith("\\"):
            break
    others = set()
    for rel in [w for w in words if w.startswith(("scripts/", "sdv/")) and w != "sdv/aaos"]:
        p = REPO / rel
        others |= {p.stem} if p.suffix == ".py" else {q.stem for q in p.rglob("*.py")}
    assert "vhal_form" not in others and "sdv/aaos" in words


def test_the_readme_states_the_board_form():
    text = (AAOS / "README.md").read_text(encoding="utf-8")
    heads = [ln for ln in text.split("\n") if ln.startswith("## ")]
    assert heads.index("## The board form") == heads.index("## The meta check") + 1
    flat = " ".join(text.split())
    for words in ("| `vhal_form.py` |", "beside the emulator form, never in place of it",
                  "every board value is read on the board", "over adb, each with a comment",
                  "In `vhal_form.BOARD`", "refuses the board form",
                  "never falls back to the emulator's", "a made-up table", "`--form board`", "HOST:PORT",
                  "`adb connect`", "`adb kill-server`", "`adb reboot`",
                  "never the home Wi-Fi", "the board build's", "test_sdv_aaos_board.py",
                  "log lines name SERIAL", "redacted before it is kept", "`localhost:PORT`",
                  "at an IPv4 address only with `--form` named",
                  "A value unset (None or `UNVERIFIED`) refuses the board form",
                  "each with a comment naming the read it came from", "boards' switch, which has no uplink",
                  "over the boards' switch, which has no uplink, from the PC's own Ethernet port to the board"):
        assert words in flat, words
    assert "every board value is unset" not in flat.lower() and "direct cable" not in flat


# Each clause of the README's sentence on the board's reply shapes, and the test of this file that holds it.
README_HELD = {
    "a `--get` whose value mark stands on a later line takes the row as known":
        "test_a_board_get_with_its_value_mark_on_a_later_line_takes_the_row_as_known",
    "a reply holding neither the value mark nor the no-property string refuses the start":
        "test_a_board_get_the_device_does_not_understand_refuses_the_start",
    "a reply string of spaces only refuses the board form": "test_a_board_value_outside_its_set_is_refused",
}


def readme_marks_are_held(names):
    """Every test in names marked as holding a clause is the one README_HELD names for it, and no other is marked."""
    marked = {f.readme_clause: name for name, f in names.items()
              if name.startswith("test_") and hasattr(f, "readme_clause")}
    assert marked == README_HELD


def test_a_fourth_test_marked_as_holding_a_clause_is_refused():
    # mutant: the marks only checked to exist, so a test of another clause marked as holding one passes
    names = dict(globals())

    @holds("a reply string of spaces only refuses the board form")
    def test_another():
        pass
    names["test_another"] = test_another
    with pytest.raises(AssertionError):
        readme_marks_are_held(names)
    readme_marks_are_held(globals())


def test_the_readmes_tests_paragraph_states_only_what_a_test_of_this_file_holds():
    text = " ".join((AAOS / "README.md").read_text(encoding="utf-8").split())
    tests = text[text.index("## Tests"):]
    tests = tests[:tests.index("## ", 3)]
    para = tests[tests.index("[tests/test_sdv_aaos_board.py]"):tests.index("[tests/test_sdv_aaos_tap.py]")]
    for words, test in README_HELD.items():
        assert words in para, words
        assert callable(globals().get(test)), test
        assert getattr(globals()[test], "readme_clause", None) == words, test     # the test marked as holding it
    readme_marks_are_held(globals())
    c = list(README_HELD)
    assert para.rstrip().endswith("It holds the board's reply shapes as well: " + c[0] + ", " + c[1] + ", and " + c[2]
                                  + "."), para
    cases = [c.args for c in test_a_board_value_outside_its_set_is_refused.pytestmark if c.name == "parametrize"][0][1]
    assert ("get_value_mark", "    ") in cases and ("success_prefix", "    ") in cases


def test_no_text_says_the_board_form_needs_meta_and_the_texts_state_the_start_check():
    texts = {"README.md": (AAOS / "README.md").read_text(encoding="utf-8")}
    for mod in (vc, vf, vs, vl, vm):
        texts[mod.__name__] = mod.__doc__ or ""
    for name, ap in (("vhal_sink parser", vs.parser()), ("vhal_launch parser", vl.parser())):
        texts[name] = " ".join(a.help or "" for a in ap._actions)
        form_help = [a.help or "" for a in ap._actions if "--form" in a.option_strings]
        assert len(form_help) == 1 and "--meta" not in form_help[0], (name, form_help)
    for name, text in texts.items():
        flat = " ".join(text.split())
        said = re.search(r"(needs|needed|required|requires|must)[^.;]*--meta", flat)
        assert not said, (name, said)
        # the words after --meta too; a dot inside a name (vehicle-types-meta.json) ends no sentence
        said = re.search(r"--meta(?:[^.;]|\.(?=\S))*?\b(is|are|be) (required|needed|mandatory)", flat)
        assert not said, (name, said)
        said = re.search(r"--meta(?:[^.;]|\.(?=\S))*?\brequired (for|by|in)\b", flat)
        assert not said, (name, said)
        assert "without `--meta`" not in flat, name
    for name in ("README.md", "vhal_core", "vhal_form"):
        flat = " ".join(texts[name].split())
        for words in ("one `--get` per supported row", "`int32Values`", "`floatValues`", "`No property`"):
            assert words in flat, (name, words)
    flat = " ".join(texts["README.md"].split())
    assert "`--meta FILE` is optional" in flat and "the meta check runs as before" in flat
    for words in ("when it is `No property`", "one value in `int32Values` for an int row, in `floatValues` for a float row"):
        assert words in flat, words


def test_the_sinks_reconnect_is_stated_as_read_on_the_board_with_its_limit():
    texts = {"README.md": (AAOS / "README.md").read_text(encoding="utf-8")}
    for mod in (vc, vf, vs):
        texts[mod.__name__] = mod.__doc__ or ""
    for name, text in texts.items():
        flat = " ".join(text.split())
        for gone in ("UNVERIFIED until", "the adb server forgets a network device", "not verified on the board",
                     "drops the connection"):
            assert gone not in flat, (name, gone)
    for name in ("README.md", "vhal_core", "vhal_form"):
        flat = " ".join(texts[name].split())
        for words in ("The reconnect was read on the board: one `adb kill-server`",
                      "one `adb kill-server` and one reboot",
                      "each followed by the sink's reconnect",
                      "reboot case relied on the board's address restored by hand before the reconnect"):
            assert words in flat, (name, words)
    # the claim and its limit as one string, so that nothing widening the claim stands between them
    limit = "the board's address restored by hand before the reconnect"
    for name in ("README.md", "vhal_form"):
        assert "each followed by the sink's reconnect. The reboot case relied on " + limit in " ".join(texts[name].split())
    assert ("each followed by the sink's reconnect; the reboot case relied on " + limit + ". The source lost"
            in " ".join(texts["vhal_core"].split()))
    sink = " ".join(texts["vhal_sink"].split())
    assert "(vhal_form.BOARD, read on the board)" in sink
    assert "whose restart of adbd may drop the connection" in sink
    assert ("(`adb root` ran in each of the board form's sink runs; whether adbd restarted or the connection dropped "
            "there was not read)") in sink
    assert "`adb root` ran in each of the board form's sink runs;" in sink
    assert "`persist.adb.tcp.port`, set for that step and cleared after" in " ".join(texts["vhal_form"].split())
    readme = " ".join(texts["README.md"].split())
    assert "`persist.adb.tcp.port`, set for that step and cleared after" in readme
    part = readme[readme.index("- **Anything on the board"):]
    part = part[:part.index(" - **", 3)]
    for words in ("have not run", "Its values are not known here", "What ran there", "unverified"):
        assert words not in part, words
    for words in ("- **Anything on the board beyond the board form's runs.** Read on the board: the board form's "
                  "start check",
                  "the board form's start check and the file mode,",
                  "the live mode beside a demo replay,", "after one `adb kill-server` and", "after one reboot.",
                  "Not every term of the file-mode run and the live-mode run was read; what was not is not claimed.",
                  "Not shown: that every value arrived, the hazard ON, any other row or recording, more than one "
                  "reconnect of each kind, or a reboot without the board's address restored by hand"):
        assert words in part, words


def test_the_sinks_not_demonstrated_list_leaves_out_what_was_read_on_the_board():
    sink = " ".join((vs.__doc__ or "").split())
    said = sink[sink.index("Does not demonstrate:"):]
    for gone in ("`adb connect`, `adb root` over the network", "anything on the board;",
                 "adb.exe through WSL interop, its line ends"):
        assert gone not in said, gone
    for words in ("a restart of adbd by `adb root` over the network, or a connection it dropped (neither read on the "
                  "board)", "the board's adb port across a reboot without its address restored by hand",
                  "anything on the board beyond the board form's runs (README, What this does not demonstrate)",
                  "Does not demonstrate: adb.exe's line ends on a device, or the per-tick form on a device;"):
        assert words in said, words


# --- the live mode's source-lost lines, the reader's buffer, a get line's closing brace, the modules' pointers -------

LOST = b'{"event": "subscription-error", "code": "UNAVAILABLE"}\n'
ENDED = b'{"event": "stream-ended"}\n'


def lost_sink(logs):
    """Stands for vhal_core.Sink in the live mode: its source_lost logs one line, as the Sink's does."""
    return types.SimpleNamespace(source_lost=lambda: logs.append("source lost"), offer=lambda p, v, initial, age: None, source_down=lambda: None,
                                 tick=lambda: None, maybe_tick=lambda: False, finish=lambda stop: True)


def test_a_run_of_source_lost_lines_is_logged_once_per_fail_log_s_with_the_number_held_back():
    # mutants: no cap; the held-back number left out; the cap's window not FAIL_LOG_S
    clock, logs = FakeClock(), []
    feed = vs.Feed(lost_sink(logs), logs.append, clock)
    step = vc.FAIL_LOG_S / 10
    for i in range(21):                         # one line every FAIL_LOG_S / 10 for twice FAIL_LOG_S
        feed.line(LOST if i % 2 == 0 else ENDED)
        clock.advance(step)
    assert logs == ["tap: subscription-error (UNAVAILABLE)", "source lost",
                    "tap: subscription-error (UNAVAILABLE) (9 source-lost lines held back)", "source lost",
                    "tap: subscription-error (UNAVAILABLE) (9 source-lost lines held back)", "source lost"], logs
    clock.advance(vc.FAIL_LOG_S - 2 * step)     # FAIL_LOG_S after the last logged line, less one step: still held
    feed.line(ENDED)
    assert len(logs) == 6, logs
    clock.advance(step)                         # FAIL_LOG_S after it: logged
    feed.line(ENDED)
    assert logs[-2:] == ["tap: stream-ended (1 source-lost lines held back)", "source lost"], logs
    said = " ".join((vs.__doc__ or "").split()) + " " + " ".join((vs.Feed.__doc__ or "").split())
    for words in ("logged at most once per vhal_core.FAIL_LOG_S with the number of such lines held back",
                  "is logged, and the sink told, at most once per vhal_core.FAIL_LOG_S on clock"):
        assert words in said, words


def scripted_get(clock, items, to_the_end=False):
    """run_live's get over (due, line) items on clock: it waits on clock up to its timeout, and gives an item once the
    clock has reached its due; with to_the_end, a read past the last item fails the test."""
    def get(timeout):
        if not items:
            assert not to_the_end, "read past the end"
            clock.advance(timeout)
            return None
        if clock.t < items[0][0]:
            clock.advance(min(timeout, items[0][0] - clock.t))
        return items.pop(0)[1] if clock.t >= items[0][0] else None
    return get


def test_the_live_mode_caps_source_lost_lines_on_its_own_clock_and_the_end_is_never_held():
    # mutant: run_live's Feed on another clock than the run's
    clock, logs = FakeClock(), []
    t0 = clock.t
    items = [(t0, LOST), (t0 + vc.FAIL_LOG_S / 2, LOST), (t0 + vc.FAIL_LOG_S, ENDED), (t0 + vc.FAIL_LOG_S, vs.EOF)]
    assert vs.run_live(lost_sink(logs), scripted_get(clock, items, True), clock, lambda: False, logs.append) == 0
    assert logs == ["tap: subscription-error (UNAVAILABLE)", "source lost",
                    "tap: stream-ended (1 source-lost lines held back)", "source lost",
                    "the tap's output has ended", "source lost"], logs


VALUE = b'{"event": "value", "path": "%s", "value": 12.5}\n' % SPEED.encode("ascii")


def test_a_held_source_lost_line_with_no_value_after_it_is_logged_once_its_window_has_passed():
    # mutants: run_live never flushes; a held line leaves the source lost unmarked: a value, a loss
    # (logged), values again, a second loss inside FAIL_LOG_S (held), then no line at all, as when the tap's next
    # Subscribe waits for the databroker
    clock, logs, lost_at = FakeClock(), [], []
    t0, step = clock.t, vc.FAIL_LOG_S / 10
    sink = lost_sink(logs)
    sink.source_lost = lambda: (logs.append("source lost"), lost_at.append(clock.t - t0))
    items = [(t0, VALUE), (t0 + step, ENDED), (t0 + 2 * step, VALUE), (t0 + 3 * step, VALUE), (t0 + 6 * step, LOST)]
    end = t0 + 3 * vc.FAIL_LOG_S
    assert vs.run_live(sink, scripted_get(clock, items), clock, lambda: clock.t >= end, logs.append) == 0
    assert logs == ["tap: stream-ended", "source lost", "tap: 1 source-lost lines held back", "source lost"], logs
    assert step + vc.FAIL_LOG_S <= lost_at[1] <= step + vc.FAIL_LOG_S + 2 * vs.POLL_S, lost_at


def test_flush_logs_a_held_loss_with_no_value_after_it_and_summary_the_count_still_held():
    # mutants: the window's end itself not yet due; a value after the held line not heeded; a value leaves the source
    # lost; the flush keeps the old window; the flush keeps the count; the sink not told; the count still held not
    # said; a logged line leaves the source lost
    clock, logs = FakeClock(), []
    feed = vs.Feed(lost_sink(logs), logs.append, clock)
    step = vc.FAIL_LOG_S / 10
    feed.line(LOST)                             # logged
    clock.advance(step)
    feed.line(VALUE)                            # the source is back
    clock.advance(step)
    feed.line(ENDED)                            # lost again inside the window: held
    clock.advance(vc.FAIL_LOG_S - 3 * step)
    feed.flush()                                # less than FAIL_LOG_S since the logged line: still held
    assert len(logs) == 2, logs
    clock.advance(step)
    feed.flush()                                # FAIL_LOG_S since it: logged, a new window from here
    assert logs[2:] == ["tap: 1 source-lost lines held back", "source lost"], logs
    feed.line(LOST)                             # inside the new window: held
    assert len(logs) == 4, logs
    clock.advance(vc.FAIL_LOG_S)
    feed.line(LOST)                             # the window has passed: logged with the one held
    assert logs[4:] == ["tap: subscription-error (UNAVAILABLE) (1 source-lost lines held back)", "source lost"], logs
    clock.advance(vc.FAIL_LOG_S)
    feed.flush()                                # nothing held: nothing logged
    assert len(logs) == 6, logs
    feed.line(LOST)                             # logged
    clock.advance(step)
    feed.line(LOST)                             # held
    clock.advance(step)
    feed.line(VALUE)                            # the source is back: the held line is not logged by itself
    clock.advance(2 * vc.FAIL_LOG_S)
    feed.flush()
    assert len(logs) == 8, logs
    feed.summary()
    assert logs[8:] == ["1 source-lost lines held back at the end"], logs
    said = " ".join((vs.Feed.__doc__ or "").split())
    assert "logs a held one with no value after it once its FAIL_LOG_S has passed" in said, said


def test_a_value_between_two_losses_does_not_reset_the_source_lost_window():
    # mutant: a value line sets the window back (the cap is by time only, as Sink._capped is)
    clock, logs = FakeClock(), []
    feed = vs.Feed(lost_sink(logs), logs.append, clock)
    step = vc.FAIL_LOG_S / 10
    feed.line(LOST)                             # logged
    clock.advance(step)
    feed.line(VALUE)                            # the source is back
    clock.advance(step)
    feed.line(LOST)                             # lost again inside FAIL_LOG_S: held
    assert logs == ["tap: subscription-error (UNAVAILABLE)", "source lost"], logs
    clock.advance(vc.FAIL_LOG_S - 2 * step)
    feed.line(LOST)                             # FAIL_LOG_S since the logged one: logged with the held one
    assert logs[2:] == ["tap: subscription-error (UNAVAILABLE) (1 source-lost lines held back)", "source lost"], logs


def test_the_stdin_readers_buffer_stays_bounded_on_a_long_line_with_no_lf(monkeypatch):
    # mutant (the reader keeps a too-long line's bytes): what it gives is the same, so the buffer is read here, by
    # the length of what stands before each chunk it joins
    joined = []

    class Spy(bytes):
        def __radd__(self, other):
            joined.append(len(other))
            return bytes(other) + bytes(self)
    fake_fd = 987654                            # not a descriptor of this process: os.read below answers it
    parts = [Spy(b"x" * vs.LINE_MAX) for _ in range(20)]
    real = vs.os.read

    def read(fd, n):
        if fd != fake_fd:
            return real(fd, n)
        return parts.pop(0) if parts else b""

    class Stream:
        def fileno(self):
            return fake_fd
    monkeypatch.setattr(vs.os, "read", read)
    get = vs.stdin_reader(Stream())
    got = []
    for _ in range(200):
        item = get(0.05)
        if item is not None:
            got.append(item)
        if item is vs.EOF:
            break
    assert got == [vs.TOO_LONG, vs.EOF]
    assert len(joined) == 20 and max(joined) < 2 * vs.LINE_MAX, joined


def test_a_board_get_line_that_ends_at_one_closing_brace_is_known_without_a_row():
    # mutant: the line's end taken as two closing braces, as every board line with its value has
    b = vf.form_named("board")
    line = "1: %stimestamp: 0, areaId: 0, prop: 1, status: AVAILABLE}" % BOARD_READ["get_value_mark"]
    assert b.get_reply([line]) == ("known", [])
    assert b.get_reply([line[:-1]])[0] == "not understood"


def test_the_vhal_modules_name_no_section_of_the_local_notes():
    # mutant: a section pointer into the project's design notes
    paths = sorted(AAOS.glob("vhal_*.py"))
    assert [p.name for p in paths] == ["vhal_conformance.py", "vhal_core.py", "vhal_form.py", "vhal_launch.py",
                                       "vhal_map.py", "vhal_orin.py", "vhal_sink.py", "vhal_tap.py"]
    for p in paths:
        flat = " ".join(p.read_text(encoding="utf-8").split())
        said = re.search(r"\bsections? \d|\bthe fallback of \d", flat)
        assert not said, (p.name, said)
    for mod in (vc, vs, vl, vm):
        assert "the project's design notes" in " ".join((mod.__doc__ or "").split()), mod.__name__
