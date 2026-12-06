"""vhal_form.py -- the AAOS bridge's two forms, the emulator's and the board's, and the SERIAL rule (sdv/aaos).

The bridge was built against the PC's Android Emulator (an API 35 image). Its board form, for AAOS built from source
and booted natively on a Raspberry Pi 5 (AOSP 17), is added beside the emulator form, never in place of it (the
project's local design notes for the board; not in this tree). Each form is one Form: the VHAL's debug
service, the debug command's syntax (its set and get verbs and its float and int flags), the reply strings the sink
judges a command by, the property id of each of the map's six rows, and the rows the form names unsupported. The map's
sources, conversions and order are the same in both forms (vhal_map.py).

THE EMULATOR FORM (EMULATOR) is vhal_map's own values, read on the emulator's image: its command text is unchanged to
the byte, and it takes any serial of the SERIAL rule.

THE BOARD FORM (`board_form`) is built from the table BOARD. Every value in it is the board's own, read on the board and
written in here from the reads' logs, each with a comment naming the read it came from: the first reads (the VHAL's service in
`dumpsys -l`, the debug `--help`, `--list` and a `--get` of each row's id, and one `--set`'s success line) on the first
board day, the refused-write reads (a `--get` and a refused `--set` of an id the board does not list) on the next. A
value unset (None, or the word UNVERIFIED) refuses the form: `board_form` names every value unset, missing, unknown or
outside its set; it never falls back to an emulator value. A row the table names unsupported is named once at the start
and never asked or written; the start refuses when no row is left. The board form takes a network serial only.
`--meta FILE`, the board build's own vehicle-types-meta.json, is optional (the file cannot be had); when given it is
checked against the form's own ids as before. What stands in for it is the start check below.

THE SETS a board value must be in, since the service, the verbs and the flags reach the shell: the service
[A-Za-z0-9._/]+ starting with a letter; a verb `--` and a lowercase word; a flag `-` and letters or digits; a reply
string REPLY_MIN to REPLY_MAX printable ASCII characters, not all spaces; an id an int from 1 to 0xffffffff, each
row's its own; a `supported` a bool. The set verb and the get verb differ, and so do the float flag and the int flag.
No value comes from the databroker.

THE BOARD'S GET (`Form.get_reply`). The emulator form takes a row as known whenever its get's reply lacks the form's
no-property string, as it always has. The board form (strict_get) takes it as known only when a line of the reply holds
the form's value mark; a reply that holds neither is not understood, and the sink refuses its start, since then the
board does not take the form's debug syntax and the start check would prove nothing. A line holding the mark that does
not end in `}`, or that holds one of the form's set failure strings, is not understood either: it is a failure echoing a
value (the board's refused `--set` has that shape), not a value. Given the row, it also holds the value's kind to the
row's (vhal_map.get_value_kind): one value in `int32Values` for an int row, in `floatValues` for a float row, a number
of that kind, and no value in `int64Values` or `byteValues`; any other reply is the wrong kind. The reply's `status` and
`prop` number are not read, nor a failure in other words that ends as a value line does. The sink's start check in the
board form, one `--get` per supported row before the first write, refuses the start, naming the row, on a reply that is
not understood, of the wrong kind, or `No property` (the table names the row supported, so the board contradicts it),
with `--meta` given or not: the board answers for its own ids and kinds each time, as the meta file would have.

THE SERIAL RULE (`serial_kind`). SERIAL is either a local serial (the emulator's `emulator-5554`, or a USB device's:
ASCII letters and digits, then those, `.`, `_` or `-`), or HOST:PORT in `adb connect` form, a network device: an IPv4
address of four decimal octets (0 to 255, no leading zero), or the word `localhost`, and a port from 1 to 65535 (no
leading zero). Anything else is refused (another hostname, IPv6, a leading `-`, a space or a shell character among
them). The board form takes an IPv4 HOST:PORT only: its USB port is its power input. The emulator form takes every kind,
`localhost:PORT` among them (an emulator reached with `adb connect`). The CLIs (`resolve`) take a serial at an IPv4
address only with `--form` named: it may be the board, and a forgotten flag must never run the emulator form's values on
it. A network serial is connected with `adb connect` before the device is asked anything, after `adb root` restarts
adbd, and on every try of the sink's reconnect path, since the adb server may forget a network device when it restarts
(`adb kill-server`) or the board reboots (`adb reboot`). The reconnect was read on the board: one `adb kill-server` and
one reboot, each followed by the sink's reconnect. The reboot case relied on the board's address restored by hand before
the reconnect (and on `persist.adb.tcp.port`, set for that step and cleared after).

Standard library only, and vhal_map. Nothing here is a result: the board's values are ids and strings its debug
command printed, not figures.
"""
from __future__ import annotations

import dataclasses
import re
from dataclasses import dataclass
from typing import Any, Dict, FrozenSet, List, Mapping, Optional, Sequence, Tuple

import vhal_map as vm

FORMS: Tuple[str, ...] = ("emulator", "board")
UNVERIFIED = "UNVERIFIED"
STRING_KEYS: Tuple[str, ...] = ("service", "set_verb", "get_verb", "float_flag", "int_flag", "success_prefix",
                                "set_failures", "no_property", "get_value_mark")
ROW_KEYS: Tuple[str, ...] = ("id", "supported")
REPLY_MAX = 200        # design: the longest reply string a form may name
REPLY_MIN = 4          # design: the shortest; a shorter one (`S`) would match text that is no reply of the command

SERVICE_RE = re.compile(r"[A-Za-z][A-Za-z0-9._/]*\Z")
VERB_RE = re.compile(r"--[a-z][a-z0-9-]*\Z")
FLAG_RE = re.compile(r"-[A-Za-z0-9]+\Z")
LOCAL_SERIAL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*\Z")
OCTET = r"(0|[1-9][0-9]{0,2})"
NETWORK_SERIAL_RE = re.compile(r"%s\.%s\.%s\.%s:([1-9][0-9]{0,4})\Z" % ((OCTET,) * 4))
LOCALHOST_SERIAL_RE = re.compile(r"localhost:([1-9][0-9]{0,4})\Z")
DISTINCT: Tuple[Tuple[str, str], ...] = (("set_verb", "get_verb"), ("float_flag", "int_flag"))

# The board's values, read over adb as root on the board (AOSP 17): the first reads on its first day, the refused-write
# reads on the next. Each comment names the read it came from; the reads' logs are in the project's local board-day notes (not
# in this tree). Every value equals the emulator form's, and is written in here as the board's own all the same, never taken
# from vhal_map.
BOARD: Dict[str, Any] = {
    "service": "android.hardware.automotive.vehicle.IVehicle/default",   # the services read (`dumpsys -l`)
    "set_verb": "--set",                         # the --help read; the first --set used it
    "get_verb": "--get",                         # the --help read; each row's --get used it
    "float_flag": "-f",                          # the --help read; the first --set used it
    "int_flag": "-i",                            # the --help read; only in the refused --set
    "success_prefix": "Set property: ",          # the first --set's line, with its trailing space
    "set_failures": ["failed to set property"],  # the refused --set's text before ': '
    "no_property": "No property",                # the refused --get (asked twice, the same), minus the id
    "get_value_mark": "VehiclePropValue{",       # each row's --get, its first line
    "rows": {   # each row's id as `--list` names it; supported: listed there and answered by its own --get
        "R1": {"id": 0x11600207, "supported": True},   # the --list read; the R1 --get
        "R2": {"id": 0x11600208, "supported": True},   # the --list read; the R2 --get
        "R3": {"id": 0x11600209, "supported": True},   # the --list read; the R3 --get
        "R4": {"id": 0x11400400, "supported": True},   # the --list read; the R4 --get
        "R5": {"id": 0x11400401, "supported": True},   # the --list read; the R5 --get
        "R6": {"id": 0x11400e03, "supported": True},   # the --list read; the R6 --get
    },
}


class FormRefused(Exception):
    """A form cannot be built, or a serial is not one it takes; nothing has run."""


@dataclass(frozen=True)
class Form:
    name: str
    service: str
    set_verb: str
    get_verb: str
    float_flag: str
    int_flag: str
    success_prefix: str
    set_failures: Tuple[str, ...]
    no_property: str
    get_value_mark: str
    rows: Tuple[vm.Row, ...]
    unsupported: FrozenSet[str]
    needs_meta: bool
    network_only: bool
    strict_get: bool = False

    def row(self, name: str) -> vm.Row:
        for r in self.rows:
            if r.name == name:
                return r
        raise KeyError(name)

    def set_command(self, r: vm.Row, value: vm.Value) -> str:
        return vm.set_command(r, value, service=self.service, verb=self.set_verb, float_flag=self.float_flag,
                              int_flag=self.int_flag)

    def get_command(self, prop_id: int) -> str:
        return vm.get_command(prop_id, service=self.service, verb=self.get_verb)

    def set_outcome(self, lines: Sequence[str]) -> Tuple[str, List[str]]:
        return vm.set_outcome(lines, success=self.success_prefix, failures=self.set_failures + (self.no_property,))

    def get_outcome(self, lines: Sequence[str]) -> Tuple[bool, List[str]]:
        return vm.get_outcome(lines, no_property=self.no_property, value_mark=self.get_value_mark)

    def get_reply(self, lines: Sequence[str], r: Optional[vm.Row] = None) -> Tuple[str, List[str]]:
        """('known', 'unknown', 'not understood' or 'wrong kind', the unexpected lines) for one --get's output; with a
        row, a strict_get form also holds the value's kind to the row's."""
        known, other = self.get_outcome(lines)
        if not known:
            return "unknown", other
        marked = [s.rstrip() for s in lines if self.get_value_mark in s]
        if self.strict_get and (not marked or any(not s.endswith("}") or any(f in s for f in self.set_failures)
                                                  for s in marked)):
            return "not understood", other
        if self.strict_get and r is not None and vm.get_value_kind(lines, self.get_value_mark) != r.vhal_type:
            return "wrong kind", other
        return "known", other


EMULATOR = Form("emulator", vm.SERVICE, vm.SET_VERB, vm.GET_VERB, vm.FLOAT_FLAG, vm.INT_FLAG, vm.SUCCESS_PREFIX,
                tuple(f for f in vm.FAILURE_STRINGS if f != vm.NO_PROPERTY), vm.NO_PROPERTY, vm.GET_VALUE_MARK, vm.ROWS,
                frozenset(), needs_meta=False, network_only=False)


def _unset(v: object) -> bool:
    return v is None or v == UNVERIFIED


def _reply_ok(v: object) -> bool:
    return isinstance(v, str) and REPLY_MIN <= len(v) <= REPLY_MAX and bool(v.strip()) and all(" " <= c <= "~" for c in v)


def _check_string(key: str, v: object) -> Optional[str]:
    """Why a board string value is outside its set, or None."""
    if key == "service":
        ok = isinstance(v, str) and bool(SERVICE_RE.match(v))
    elif key in ("set_verb", "get_verb"):
        ok = isinstance(v, str) and bool(VERB_RE.match(v))
    elif key in ("float_flag", "int_flag"):
        ok = isinstance(v, str) and bool(FLAG_RE.match(v))
    elif key == "set_failures":
        ok = isinstance(v, (list, tuple)) and all(_reply_ok(x) for x in v)
    else:
        ok = _reply_ok(v)
    return None if ok else "%s %s is outside its set" % (key, _shown(v))


def _shown(v: object) -> str:
    return "".join(c if " " <= c <= "~" else "?" for c in repr(v))[:80]


def board_form(values: Optional[Mapping[str, Any]] = None) -> Form:
    """The board form from a table of BOARD's shape (BOARD itself by default); FormRefused naming every value that is
    unset, missing, unknown or outside its set."""
    doc = BOARD if values is None else values
    unset: List[str] = []
    bad: List[str] = []
    if not isinstance(doc, Mapping):
        raise FormRefused("the board table is not a mapping")
    for key in doc:
        if key not in STRING_KEYS and key != "rows":
            bad.append("unknown key %s" % _shown(key))
    for key in STRING_KEYS:
        if key not in doc:
            bad.append("missing key %s" % key)
            continue
        v = doc[key]
        if key == "set_failures" and isinstance(v, (list, tuple)) and (not v or any(_unset(x) for x in v)):
            unset.append(key)
        elif _unset(v):
            unset.append(key)
        else:
            why = _check_string(key, v)
            if why:
                bad.append(why)
    for first, second in DISTINCT:
        v = doc.get(second)
        if isinstance(v, str) and not _unset(v) and v == doc.get(first):
            bad.append("%s %s is %s's too: outside its set" % (second, _shown(v), first))
    rows = doc.get("rows")
    ids: Dict[int, str] = {}
    supported: Dict[str, bool] = {}
    if not isinstance(rows, Mapping):
        bad.append("missing key rows" if "rows" not in doc else "rows is not a mapping")
        rows = {}
    for name in rows:
        if name not in vm.ROW_BY_NAME:
            bad.append("unknown row %s" % _shown(name))
    for name in sorted(vm.ROW_BY_NAME):
        entry = rows.get(name) if rows else None
        if not isinstance(entry, Mapping):
            bad.append("missing row %s" % name)
            continue
        for key in entry:
            if key not in ROW_KEYS:
                bad.append("%s: unknown key %s" % (name, _shown(key)))
        pid, sup = entry.get("id"), entry.get("supported")
        if "id" not in entry or _unset(pid):
            unset.append("%s.id" % name)
        elif type(pid) is not int or not 0 < pid <= 0xFFFFFFFF:
            bad.append("%s.id %s is outside its set" % (name, _shown(pid)))
        elif pid in ids:
            bad.append("%s.id is %s's too" % (name, ids[pid]))
        else:
            ids[pid] = name
        if "supported" not in entry or _unset(sup):
            unset.append("%s.supported" % name)
        elif type(sup) is not bool:
            bad.append("%s.supported %s is outside its set" % (name, _shown(sup)))
        else:
            supported[name] = sup
    if unset or bad:
        parts = []
        if unset:
            parts.append("unset (UNVERIFIED until the board's reads have read them): " + ", ".join(unset))
        if bad:
            parts.append("; ".join(bad))
        raise FormRefused("the board form is refused, never filled from the emulator's values: " + "; ".join(parts))
    if not any(supported.values()):
        raise FormRefused("the board form is refused: no row is supported")
    by_id = {name: pid for pid, name in ids.items()}
    return Form("board", doc["service"], doc["set_verb"], doc["get_verb"], doc["float_flag"], doc["int_flag"],
                doc["success_prefix"], tuple(doc["set_failures"]), doc["no_property"], doc["get_value_mark"],
                tuple(dataclasses.replace(r, prop_id=by_id[r.name]) for r in vm.ROWS),
                frozenset(n for n, s in supported.items() if not s), needs_meta=False, network_only=True,
                strict_get=True)


def form_named(name: str) -> Form:
    """The form of that name: EMULATOR, or the board form from BOARD (FormRefused while BOARD has an unset value)."""
    if name == "emulator":
        return EMULATOR
    if name == "board":
        return board_form(BOARD)
    raise FormRefused("no form %s: the forms are %s" % (_shown(name), ", ".join(FORMS)))


# --- the SERIAL rule -------------------------------------------------------------------------------------------------

def serial_kind(serial: str) -> str:
    """'network' for HOST:PORT in adb connect form, 'local' for an emulator's or a device's serial; FormRefused else."""
    if isinstance(serial, str):
        m = NETWORK_SERIAL_RE.match(serial)
        n = LOCALHOST_SERIAL_RE.match(serial)
        if m:
            if all(int(o) <= 255 for o in m.groups()[:4]) and int(m.group(5)) <= 65535:
                return "network"
        elif n:
            if int(n.group(1)) <= 65535:
                return "network"
        elif LOCAL_SERIAL_RE.match(serial):
            return "local"
    raise FormRefused("serial %s is neither an emulator's or a device's serial nor HOST:PORT (an IPv4 address or "
                      "localhost, and a port) in adb connect form" % _shown(serial))


def is_network(serial: str) -> bool:
    try:
        return serial_kind(serial) == "network"
    except FormRefused:
        return False


def is_localhost(serial: str) -> bool:
    return is_network(serial) and serial.startswith("localhost:")


def needs_form(serial: str) -> bool:
    """A serial at an IPv4 address: it may be the board, so the CLIs take it only with --form named."""
    return is_network(serial) and not is_localhost(serial)


def check_serial(form: Form, serial: str) -> str:
    """serial_kind of a serial the form takes; FormRefused naming why else."""
    kind = serial_kind(serial)
    if form.network_only and (kind != "network" or is_localhost(serial)):
        raise FormRefused("the %s form reaches its device over the network only: SERIAL is HOST:PORT in adb connect "
                          "form at an IPv4 address, not %s" % (form.name, _shown(serial)))
    return kind


def resolve(form: Optional[str], serial: Optional[str], default_serial: str) -> Tuple[str, str]:
    """The form's name and the serial a CLI runs on, from its --form and --serial (each None when not given);
    FormRefused with the usage error's text else. With no serial the emulator form runs on default_serial; with no
    form a local or localhost serial runs the emulator form, and a serial at an IPv4 address is refused."""
    if serial is None:
        if form not in (None, "emulator"):
            raise FormRefused("--form %s needs --serial HOST:PORT (its adb address in adb connect form)" % form)
        return "emulator", default_serial
    serial_kind(serial)
    if form is None:
        if needs_form(serial):
            raise FormRefused("--serial %s is at an IPv4 address and may be the board: name the form, --form board "
                              "for the board or --form emulator for an emulator reached with adb connect" % serial)
        form = "emulator"
    if form != "emulator" and not needs_form(serial):
        raise FormRefused("--form %s takes --serial HOST:PORT only, at an IPv4 address (its adb address in adb connect "
                          "form)" % form)
    return form, serial
