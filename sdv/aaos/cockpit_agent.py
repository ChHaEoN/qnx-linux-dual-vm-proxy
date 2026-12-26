"""cockpit_agent.py -- the cockpit agent on the Orin: it reads the Pi 5's cockpit settings over adb, keeps its ledger
and writes the report file, and, behind a switch that is off by default, decides the values the cloud wants by rule 2
and writes an accepted one to the Pi 5 (sdv/aaos; the cockpit specification is in the project's design notes).

THE READ SIDE. The agent reads the VHAL through its debug `--get`, in the board form's syntax (vhal_form.py), the
restored marker with one `getprop` and the Pi 5's boot id with one `cat`. It never sends the debug set verb or
`setprop`. adb reaches it only through vhal_core's Device and Shell interfaces, so the tests run it on fakes; the CLI
gives it vhal_sink's AdbDevice. The board form takes a network serial only (HOST:PORT at an IPv4 address). With
`--serial-file F`, in place of `--serial`, it comes from a file of this user's only (vhal_sink.read_serial_file), read
once at the start; a fault of the file refuses the start naming no value, no logged line names the address, and adb
gets it in ANDROID_SERIAL, so no command line but `adb connect`'s holds it.

THE SWITCH (`--downlink`, cockpit_rule's OFF, DRY or APPLY; default OFF; any other value refuses the start). OFF is the
read side alone, byte for byte as before the switch: the desired file (cockpit_rule.DESIRED_FILE) is not opened, no
`set-property-value` is sent, the scenario is not checked, and DOWNLINK_FILE and OUTCOME_FILE are neither read nor
written. DRY and APPLY need `--desired-dir`, the connector's directory, read only here. APPLY refuses the start while
the connector writes a desired file of a version below cockpit_rule.APPLY_MIN_VERSION (an older connector image): with
one the agent runs DRY at most. The connector's own switch must be on too for any desired file to exist.

THE DOWNLINK (DRY and APPLY, in a poll whose gate is open and whose link is up, after rule 1 has taken, numbered and
reported the poll's local changes). The desired file is read once (opened without waiting, a regular file of at most
DESIRED_MAX_BYTES) and parsed by cockpit_rule; a file missing or refused holds every key, logged by its reason when the
reason changes and counted. A file that was not written anew for cockpit_rule.DESIRED_STILL_S, counted on
the monotonic clock over every poll (a closed gate's looks at the file's time and opens nothing), decides no key until
it is: a live connector writes a file with an open wish anew within that time or removes it, so this one's is gone
(killed), and nobody knows whether the wish still stands. An agent that starts counts from its own first poll. Each
settable key whose ledger sequence number is not the one DOWNLINK_FILE keeps for it
has a local change to account for: one rule 1 took in this poll, or earlier while the switch was off, before a failed
write of DOWNLINK_FILE or before a crash (no DOWNLINK_FILE beside a ledger: every key the ledger holds). It sets the
key's pending mark, unless the ledger holds the value of the key's open intent (the agent's own write), and the number
is kept. An open intent is then read back (cockpit_rule.readback). Then each settable key goes through
cockpit_rule.decide; `busy` is the scenario check (ScenarioCheck: a process of a run vhal_launch's rule names; a /proc
that cannot be read counts as busy), asked at most once a poll and only when a key reaches that row. `motion` asks
car_motion.CarMotion anew each time: the agent's own subscriber on the databroker, started with DRY and APPLY, so that the word on
the car's standstill needs neither the bridge nor the Pi 5. A decision is logged by its key and outcome and counted, and when no wish
is taken for the car's motion, why; no desired or reported value is logged.

WHAT NEVER WAITS. At the start of every poll, before the device is asked anything, the desired file's undecided wishes go
through the table's rows that need no value of the car: a wish that is too old is `expired` and one met while the car
moves is `not_standing`, for good, also while the gate is closed, the link is down or the shadow's reported stamp
is awaited. So no wish the agent has met waits through a drive the databroker tells of. While nobody knows whether the car stands a wish waits, for
its ten minutes at most. What a wish met between two polls is not seen: the poll decides (cockpit_rule.refused_for_driving).

THE APPLY (APPLY, the decision table's row 12; one a poll, none while any intent is open). The intent (the desired stamp
and the value) is written to DOWNLINK_FILE first; the device is then asked for its time since its boot, and the
databroker's word is asked once more: a car that moves now
makes it `not_standing` with nothing sent, one nobody can tell of any more takes the intent back until the
next poll, a wish whose time ran out `expired`. Then one line through the poll's shell sends
`cmd car_service set-property-value` in the units service script's form (cockpit_rule.set_command) and the key's `--get`. The set stands
behind a test of the device's own time against the standstill's end, or the wish's own when that comes first, turned into that
time: a line that runs later writes nothing, says SET_LATE, and the wish is `expired`, or waits for the next poll. So a set begins at
most STANDS_MAX_S after the stamp of the speed of 0.
A reply other
than the success line is logged without its text; the read-back decides: the value is `applied` and the ledger takes it
with the key's next sequence number, which DOWNLINK_FILE keeps as accounted for (the report shows it; the agent's own
write sets no pending mark); a third value is a local change, taken so, pending, and decided `superseded_local`; the
value before waits up to APPLY_CONFIRM_POLLS later polls, then `apply_failed`. A shell that ends at the set loses the
link and keeps the intent, the poll's other keys wait for the next poll, and `sets_sent` counts only a set whose line
was sent. At a start with an intent on disk the first open-gate poll that reads the key decides it, `applied` when it
holds the intent's value, else `apply_failed`; it is never sent again.

THE DOWNLINK'S FILES. STATE_DIR/DOWNLINK_FILE: each settable key's last decided desired stamp, outcome and value mark, its pending
mark, its intent and the ledger's sequence number it last accounted for (cockpit_rule's form); one not of its form, or
that cannot be read, refuses the start of DRY and APPLY, as the ledger does, since a lost stamp could apply an old value
again. REPORT_DIR/OUTCOME_FILE: each decided key's stamp and outcome, no value, for the connector's later clear. Both
are written temp-then-rename and only when their bytes differ from the file's; the ledger's form is unchanged.

THE LAST REFUSAL (APPLY only). REPORT_DIR/cockpit_rule.REFUSED_FILE names the setting of the last wish that was refused
and why, by the outcome's own word (cockpit_rule.REFUSALS), for the cockpit app's links page: app_status.py sends it. It is
information for the user and nothing reads it back. The same refusal again changes the file's bytes by one newline, so that it is sent
again. It goes once a wish with a newer stamp is applied or finds the car at its value,
after REFUSAL_SHOWN_S, and when no desired file stands, as after the consent was taken back; the start and a clean stop remove it.
Its time is set at every poll, so the file of an agent that was killed goes old. A failed write of it is logged and changes nothing else.

THE POLL (`maybe_poll` every POLL_S, or `poll`; `stop` at a clean stop). With no shell the agent first walks the
connect path: `adb connect`, the device by its serial, `adb root`, the boot, the VHAL's service in `dumpsys -l`, a new
persistent shell. Then one line through the shell: the boot id (BOOT_ID_PATH), the marker (MARKER), and one `--get` per
property id of cockpit_table, by its id alone (the VHAL answers every area of an area property at once, one line per
area; an area flag is not taken). Each command's output follows its own marker line and the line ends with the poll's
marker; the agent reads to that marker for at most ACK_TIMEOUT_S. A reply in which no `--get` gave a line of the `--get`
shape (the VHAL's service gone after the connect, for one) is a lost link too: the shell is killed, so the next poll
walks the connect path and its service check again.

THE PARSER. The reads do not go through the board form's parser as it stands: the board form's `get_outcome` reads one
value per `--get`, and the VHAL answers an area property with one line per area. The agent takes the board form's
command (`get_command`) and its value mark (VALUE_MARK, `get_value_mark`, checked at the start) and parses the lines
with its own pattern (GET_LINE_RE); a number of more than twenty digits is not of the shape.

THE GATE. A poll takes nothing as a local change unless its reply holds a boot id of the kernel's form and the marker
reads exactly `1`. The units service sets the marker after its restore; it is not persist, so each boot of the Pi 5
starts without it, and a new boot id is gated until the marker is set in that boot. The marker is read on every poll,
never remembered. A gated poll leaves the ledger as it is.

RULE 1 (read before write). Each value of the reply is parsed (`parse_get`): a line of the `--get` shape, the asked
property's id, status AVAILABLE, the area picked by the line's `areaId:` field (decimal), one value of the entry's
kind, and a value cockpit_table allows (a code of the property's configArray, a bool, a temperature on the grid). A
value that fails any of these is not taken and is logged; its entry keeps its last reported value. A taken value that
differs from the ledger's last reported value of its key is a local change: it gets that key's next local sequence
number (monotonic per key, kept in the ledger) and is reported. No Pi 5 or Orin time orders anything.

THE LEDGER. STATE_DIR/LEDGER_FILE, JSON: `{"version": 1, "boot_id": <the last boot id taken, or null>,
"props": {KEY: {"reported": <value>, "seq": <n>}}}`. It is loaded at the start, and a ledger that is not of that form
(an unknown key, a value the table does not allow, a sequence number below 1) refuses the start: the sequence numbers
must never restart; an unreadable one refuses it too. No ledger is a first run, logged at the start, and the log line
says so when the report file already holds values (a state directory lost: every value then becomes a local change
again, numbered from 1). After an Orin reboot the first poll's differences from the ledger are the local changes made
while the Orin was down.

THE REPORT. REPORT_DIR/REPORT_FILE, JSON: each key last reported with its value, and `cockpit_link`, `up` when a
`--get` of the poll gave a value line and `down` when adb, the device or the shell failed or no `--get` gave one (the
ledger unchanged, the values kept). It holds nothing else: no sequence number, nothing the monitor produces, no
desired value. The file is whole state: a flip of `cockpit_link` alone rewrites every key, so its reader publishes only
the keys whose value differs from its own last accepted publish. It is written only when its bytes differ from the
file's (read at the start). Both files are written temp-then-rename (a temporary name in the same directory, fsync,
then a rename over the file), as the connector's spool does, the report before the ledger: a crash between the two
repeats a change at the next poll, with the same sequence number, never loses one; a report written from a change the
ledger failed to save stays the report's base until the ledger holds it. A clean stop (the CLI's loop and `--once`)
writes the report with `cockpit_link` `down`; a refused start writes nothing and leaves the file as it was, and a crash
leaves its last link state: neither can be told from a live agent by the file alone. The agent is the only writer of
the report file and makes no directory.

Every period and timeout here is a design value. Standard library only, and sdv/aaos's cockpit_table, cockpit_rule,
vhal_core, vhal_form, vhal_map and vhal_launch (vhal_sink and car_motion in the CLI). Nothing here is a result.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import signal
import stat
import sys
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import AbstractSet, Any, Callable, Dict, List, Optional, Sequence, Set, Tuple, Union

sys.dont_write_bytecode = True     # no __pycache__ beside the modules it imports
import cockpit_rule as cr  # noqa: E402
import cockpit_table as ct  # noqa: E402
import vhal_core as vc  # noqa: E402
import vhal_form as vf  # noqa: E402
import vhal_launch as vl  # noqa: E402
import vhal_map as vm  # noqa: E402

POLL_S = 5.0           # design: the units service's poll period
ACK_TIMEOUT_S = 5.0    # design: a poll's reply must reach its marker within this
ONCE_WAIT_S = 10.0     # design: --once waits this long at most for the word on whether the car stands
LOOP_S = 0.2           # design: the CLI's loop looks at the poll this often
REFUSAL_SHOWN_S = 600.0    # design: the last refusal is shown for this long at most, on the monotonic clock
LOG_TEXT_MAX = 200     # design: device text is logged cut to this many characters
LEDGER_FILE = "ledger.json"
REPORT_FILE = "report.json"
LEDGER_VERSION = 1
LINK_UP, LINK_DOWN = "up", "down"
LINK_KEY = "cockpit_link"
BOOT_ID_PATH = "/proc/sys/kernel/random/boot_id"
MARKER = "vendor.sdv.units_restored"
KEY_MARK = "__ck_k"
END_MARK = "__ck_t"
SET_LATE = "__ck_late"  # the device's word that the car's standstill had ended before the set
BOOT_ID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z")
VALUE_MARK = vf.form_named("board").get_value_mark     # "VehiclePropValue{": each --get value line opens with it
NUM = r"-?\d{1,20}"      # design: a number of more digits is not of the --get shape (no int conversion of it)
GET_LINE_RE = re.compile(
    re.escape(VALUE_MARK) + r"timestamp: " + NUM + r", areaId: (" + NUM + r"), prop: (" + NUM + r"), status: ([A-Z_]+), "
    r"value: RawPropValues\{int32Values: \[([^\]]*)\], floatValues: \[([^\]]*)\], int64Values: \[([^\]]*)\], "
    r"byteValues: \[([^\]]*)\], stringValue: [^{}]*\}\}\Z")
INT_TEXT = re.compile(NUM + r"\Z")
FLOAT_TEXT = re.compile(r"-?\d{1,20}(\.\d{1,20})?\Z")
# the set's success line, the AAOS emulator's reply (cmd car_service set-property-value); not checked on the board
SET_OK_RE = re.compile(r"Property \S+ area ID \S+ is set to \S+ successfully\Z")

Value = ct.Value


class Refused(Exception):
    """The start is refused: nothing was asked of adb and no file was written."""


def _printable(text: str) -> str:
    return "".join(c if " " <= c <= "~" else "?" for c in text)[:LOG_TEXT_MAX]


def same(a: object, b: object) -> bool:
    """Two values are the same reported value: one type, one value (a bool is never a code)."""
    return type(a) is type(b) and a == b


# --- the --get parse -------------------------------------------------------------------------------------------------

def _items(text: str) -> List[str]:
    return [s.strip() for s in text.split(",")] if text.strip() else []


def _value(entry: ct.Entry, ints: List[str], floats: List[str], others: List[str]) -> Optional[Value]:
    """The one value of the entry's kind in a line's fields, or None."""
    if others:
        return None
    if entry.kind == "temp":
        if ints or len(floats) != 1 or not FLOAT_TEXT.match(floats[0]):
            return None
        return float(floats[0])
    if floats or len(ints) != 1 or not INT_TEXT.match(ints[0]):
        return None
    n = int(ints[0])
    if entry.kind == "bool":
        return {0: False, 1: True}.get(n)
    return n


def parse_get(lines: Sequence[str], prop_id: int) -> Tuple[Dict[str, Value], List[str]]:
    """The values one `--get prop_id` reply gives the table's entries of that id, by key, and the problems of the lines
    it holds (an entry the reply has no line for is simply absent)."""
    entries = {e.area: e for e in ct.ENTRIES if e.prop_id == prop_id}
    by_area: Dict[int, List[Tuple[str, Tuple[str, ...]]]] = {}
    problems: List[str] = []
    for raw in lines:
        s = raw.rstrip("\r").rstrip()
        if VALUE_MARK not in s:
            continue
        m = GET_LINE_RE.search(s)
        if m is None:
            problems.append("0x%08x: a value line not of the --get shape" % prop_id)
            continue
        area, prop, status = int(m.group(1)), int(m.group(2)), m.group(3)
        if prop != prop_id:
            problems.append("0x%08x: a line for another property (%d)" % (prop_id, prop))
            continue
        if area in entries:
            by_area.setdefault(area, []).append((status, m.groups()[3:]))
    got: Dict[str, Value] = {}
    for area, found in by_area.items():
        e = entries[area]
        if len(found) != 1:
            problems.append("%s: %d lines for one area" % (e.key, len(found)))
            continue
        status, fields = found[0]
        if status != "AVAILABLE":
            problems.append("%s: status %s" % (e.key, status))
            continue
        ints, floats = _items(fields[0]), _items(fields[1])
        others = _items(fields[2]) + _items(fields[3])
        v = _value(e, ints, floats, others)
        if v is None:
            problems.append("%s: no single value of its kind (%s)" % (e.key, e.kind))
        elif not ct.allowed_value(e, v):
            problems.append("%s: %r is outside its allowed set" % (e.key, v))
        else:
            got[e.key] = v
    return got, problems


# --- the ledger and the files ----------------------------------------------------------------------------------------

@dataclass
class Ledger:
    boot_id: Optional[str] = None
    props: Dict[str, Tuple[Value, int]] = field(default_factory=dict)


def ledger_problems(doc: Any) -> List[str]:
    """Why doc is not a ledger: [] when it is one."""
    if not isinstance(doc, dict) or set(doc) != {"version", "boot_id", "props"}:
        return ["its fields are not exactly version, boot_id and props"]
    out: List[str] = []
    if type(doc["version"]) is not int or doc["version"] != LEDGER_VERSION:
        out.append("version is not %d" % LEDGER_VERSION)
    b = doc["boot_id"]
    if b is not None and not (isinstance(b, str) and BOOT_ID_RE.match(b)):
        out.append("boot_id is neither null nor a boot id")
    props = doc["props"]
    if not isinstance(props, dict):
        return out + ["props is not a mapping"]
    for key, entry in props.items():
        e = ct.BY_KEY.get(key)
        if e is None:
            out.append("%s is not a key of the table" % _printable(repr(key)))
        elif not isinstance(entry, dict) or set(entry) != {"reported", "seq"}:
            out.append("%s: its fields are not exactly reported and seq" % key)
        elif not ct.allowed_value(e, entry["reported"]):
            out.append("%s: its reported value is not one the table allows" % key)
        elif type(entry["seq"]) is not int or entry["seq"] < 1:
            out.append("%s: its seq is not a number from 1" % key)
    return out


def load_ledger(path: Path) -> Ledger:
    """The ledger at path; an empty one when there is no file; Refused when it is a link or not a ledger."""
    if path.is_symlink():
        raise Refused("the ledger %s is a link: a ledger is a file of the state directory" % path)
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return Ledger()
    except OSError as exc:
        raise Refused("the ledger %s cannot be read: %s" % (path, exc.__class__.__name__)) from None
    try:
        doc = json.loads(data.decode("ascii"))
    except (UnicodeDecodeError, ValueError):
        raise Refused("the ledger %s is not JSON: the start is refused, the sequence numbers must not restart" % path) \
            from None
    found = ledger_problems(doc)
    if found:
        raise Refused("the ledger %s is refused: %s" % (path, "; ".join(found)))
    return Ledger(doc["boot_id"], {k: (e["reported"], e["seq"]) for k, e in doc["props"].items()})


def encode_ledger(ledger: Ledger) -> bytes:
    doc = {"version": LEDGER_VERSION, "boot_id": ledger.boot_id,
           "props": {k: {"reported": v, "seq": n} for k, (v, n) in sorted(ledger.props.items())}}
    return (json.dumps(doc, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii")


def encode_report(ledger: Ledger, link: str) -> bytes:
    doc: Dict[str, Union[Value, str]] = {k: v for k, (v, _n) in ledger.props.items()}
    doc[LINK_KEY] = link
    return (json.dumps(doc, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii")


def write_atomic(directory: Path, name: str, data: bytes) -> None:
    """data to directory/name by temp-then-rename: a temporary name in the same directory, fsync, the rename, then an
    fsync of the directory, so the rename survives a power cut (POSIX; elsewhere a directory cannot be opened)."""
    target = directory / name
    tmp = directory / ("." + name + ".tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o644)
    try:
        os.write(fd, data)
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(str(tmp), str(target))
    if os.name != "posix":
        return
    dfd = os.open(str(directory), os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(dfd)
    finally:
        os.close(dfd)


# --- the poll line ---------------------------------------------------------------------------------------------------

def poll_commands(form: vf.Form) -> List[str]:
    """The commands one poll sends, in order: the boot id, the marker, one --get per property id."""
    return ["cat " + BOOT_ID_PATH, "getprop " + MARKER] + [form.get_command(pid) for pid in ct.PROP_IDS]


def poll_line(seq: int, form: vf.Form) -> str:
    """One poll's line: each command after its index's marker, then the poll's marker, then one LF."""
    parts: List[str] = []
    for i, cmd in enumerate(poll_commands(form)):
        parts.append("echo; echo %s %d" % (KEY_MARK, i))
        parts.append(cmd)
    parts.append("echo; echo %s %d" % (END_MARK, seq))
    return vm.check_shell_text("; ".join(parts)) + "\n"


def uptime_line(seq: int) -> str:
    """The question for the device's time since its boot, after marker 0, then the line's marker and one LF."""
    return vm.check_shell_text("echo; echo %s 0; %s; echo; echo %s %d" % (KEY_MARK, vm.UPTIME_COMMAND, END_MARK, seq)) + "\n"


def set_line(seq: int, form: vf.Form, entry: ct.Entry, value: Value, end_ms: int) -> str:
    """One apply's line: the set after marker 0, only while the device's time since its boot is before end_ms, the key's --get
    after marker 1, then the line's marker and one LF. The test counts in 1/100 s, as the device's file does: a shell of 32-bit
    numbers holds that for 248 days."""
    before = vm.check_shell_text("echo; echo %s 0" % KEY_MARK)
    guarded = ["read -r t x < /proc/uptime", "if [ ${t%%.*}${t#*.} -lt %d ]" % max(0, end_ms // 10),
               "then " + vm.check_shell_text(cr.set_command(entry, value)), "else echo %s" % SET_LATE, "fi"]
    after = vm.check_shell_text("; ".join(["echo; echo %s 1" % KEY_MARK, form.get_command(entry.prop_id),
                                           "echo; echo %s %d" % (END_MARK, seq)]))
    return "; ".join([before, *guarded, after]) + "\n"


def set_succeeded(lines: Sequence[str]) -> bool:
    """The set's reply is one success line (the AVD's form; the board's is not read)."""
    got = [s.rstrip("\r").strip() for s in lines if s.strip()]
    return len(got) == 1 and SET_OK_RE.match(got[0]) is not None


# --- the downlink's files --------------------------------------------------------------------------------------------

def read_desired(directory: Path) -> Tuple[Optional[bytes], Optional[str]]:
    """DIRECTORY/the desired file's bytes, read once and opened without waiting (a FIFO in its place is refused), or
    None and `missing` or `unreadable`. At most one byte past the size cap is read."""
    path = Path(directory) / cr.DESIRED_FILE
    try:
        fd = os.open(str(path), os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
    except (FileNotFoundError, NotADirectoryError):
        return None, "missing"
    except OSError:
        return None, "unreadable"
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None, "unreadable"
        chunks: List[bytes] = []
        size = 0
        while size <= cr.DESIRED_MAX_BYTES:
            chunk = os.read(fd, cr.DESIRED_MAX_BYTES + 1 - size)
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
    except OSError:
        return None, "unreadable"
    finally:
        os.close(fd)
    return b"".join(chunks), None


def load_downlink(path: Path) -> Dict[str, cr.KeyState]:
    """The downlink state at path; empty when there is no file; Refused when the file is not of its form."""
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return {}
    except OSError as exc:
        raise Refused("the downlink state %s cannot be read: %s" % (path, exc.__class__.__name__)) from None
    states, problems = cr.parse_state(data)
    if states is None:
        raise Refused("the downlink state %s is refused: %s; a lost stamp could apply an old value again"
                      % (path, _printable("; ".join(problems))))
    return states


# --- the scenario check ----------------------------------------------------------------------------------------------

class ScenarioCheck:
    """A process of a run vhal_launch's rule names (an exit test, a record run, a guest) runs on this host; a /proc that
    cannot be read counts as one. The bridge is none: whether the car drives beside it is the databroker's word."""

    def __init__(self, proc_root: Any = "/proc", own_pid: Optional[int] = None) -> None:
        self.proc_root = proc_root
        self.own_pid = own_pid

    def __call__(self) -> bool:
        try:
            return bool(vl.scan_processes(self.proc_root, self.own_pid))
        except OSError:
            return True


# --- the agent -------------------------------------------------------------------------------------------------------

class Agent:
    def __init__(self, device: vc.Device, clock: vc.Clock, log: Callable[[str], None],
                 state_dir: Union[str, Path], report_dir: Union[str, Path], form: Optional[vf.Form] = None,
                 downlink: str = cr.OFF, desired_dir: Union[str, Path, None] = None,
                 scenario: Optional[Callable[[], bool]] = None, serial_hidden: bool = False,
                 motion: Any = None) -> None:
        self.device = device
        self.serial_hidden = serial_hidden       # --serial-file: the log says the serial file's device, never the serial
        self.clock = clock
        self.log = log
        try:
            self.form = form if form is not None else vf.form_named("board")
            vf.check_serial(self.form, device.serial)
        except vf.FormRefused as exc:
            raise Refused(str(exc)) from None
        if self.form.get_value_mark != VALUE_MARK:
            raise Refused("the form's value mark is not the board form's: parse_get reads that line shape only")
        self.state_dir = Path(state_dir)
        self.report_dir = Path(report_dir)
        for d in (self.state_dir, self.report_dir):
            if not d.is_dir():
                raise Refused("%s is not a directory: the agent makes none" % d)
        if downlink not in cr.SWITCHES:
            raise Refused("--downlink %r: one of %s" % (_printable(str(downlink)), ", ".join(cr.SWITCHES)))
        self.downlink = downlink
        # the connector's directory: kept under OFF too, opened only under DRY and APPLY
        self.desired_dir: Optional[Path] = Path(desired_dir) if desired_dir is not None else None
        self._desired_seen: Tuple[Optional[Tuple[int, int]], float] = (None, 0.0)     # which desired file stands, and since when (_see_desired)
        self.dl: Dict[str, cr.KeyState] = {}
        self.counts: Dict[str, int] = {}
        self._before: Dict[str, Value] = {}       # an intent's key: the value read before its set (this run only)
        self._polls: Dict[str, int] = {}          # an intent's key: the later polls that read it
        self._last_downlink = cr.encode_state({})
        self._last_outcome = cr.encode_outcome({})
        self.scenario = scenario if scenario is not None else ScenarioCheck()
        self.motion = motion                     # car_motion.CarMotion, or None: nobody knows then whether the car stands
        host_boot = getattr(self.clock, "boot_id", None)
        self.boot: str = host_boot() if host_boot is not None else ""          # empty: no file of version 3 is taken
        if downlink != cr.OFF:
            if desired_dir is None or not Path(desired_dir).is_dir():
                raise Refused("--downlink %s needs --desired-dir, the connector's directory" % downlink)
            if downlink == cr.APPLY and cr.CONNECTOR_DESIRED_VERSION < cr.APPLY_MIN_VERSION:
                raise Refused("--downlink apply needs the desired file's version %d, which an older connector "
                              "image does not write: the agent runs dry at most" % cr.APPLY_MIN_VERSION)
            self.dl = load_downlink(self.state_dir / cr.DOWNLINK_FILE)
            for d, name, attr in ((self.state_dir, cr.DOWNLINK_FILE, "_last_downlink"),
                                  (self.report_dir, cr.OUTCOME_FILE, "_last_outcome")):
                try:
                    setattr(self, attr, (d / name).read_bytes())
                except OSError:
                    pass
        first = not os.path.lexists(str(self.state_dir / LEDGER_FILE))
        self._first_run = first                  # a first run's changes hold no stamp (_rule1)
        self.ledger = load_ledger(self.state_dir / LEDGER_FILE)
        self.link: Optional[str] = None
        self._refusal: Optional[Tuple[bytes, float]] = None       # the last refused wish's file, and when it was refused
        self._refusal_written: Optional[bytes] = None
        self._refused_ts = 0                     # the stamp of the wish _refusal names
        self.reports_written = 0
        self.ledgers_written = 0
        self._shell: Optional[vc.Shell] = None
        self._seq = 0
        self._next_poll = 0.0
        self._last_report = self._report_on_disk()
        self._reported = self.ledger      # what the report file was last written from (the ledger may lag it)
        self._noted: Dict[str, str] = {}
        self._show_refusal()                     # one that an earlier process left says nothing of this one's wishes
        if first:
            self.log("no ledger at %s: a first run, every sequence number starts at 1%s"
                     % (self.state_dir / LEDGER_FILE,
                        "; the report file already holds values: was the state directory lost?"
                        if self._report_holds_values() else ""))

    def _report_on_disk(self) -> Optional[bytes]:
        try:
            return (self.report_dir / REPORT_FILE).read_bytes()
        except OSError:
            return None

    def _report_holds_values(self) -> bool:
        try:
            doc = json.loads((self._last_report or b"").decode("ascii"))
        except (UnicodeDecodeError, ValueError):
            return False
        return isinstance(doc, dict) and any(k != LINK_KEY for k in doc)

    # --- the poll ------------------------------------------------------------------------------------------------

    def maybe_poll(self) -> bool:
        """Poll when one is due, every POLL_S; True when it polled."""
        now = self.clock.monotonic()
        if now < self._next_poll:
            return False
        self._next_poll = now + POLL_S
        self.poll()
        return True

    def _see_desired(self) -> None:
        """Whether the desired file is another than at the last look, unopened. Its time is only compared with the one before;
        how long it stood is counted on the monotonic clock, so no step of the wall clock makes an old file new."""
        if self.downlink == cr.OFF or self.desired_dir is None:
            return
        try:
            st = os.stat(str(self.desired_dir / cr.DESIRED_FILE))
            which: Optional[Tuple[int, int]] = (st.st_mtime_ns, st.st_ino)
        except OSError:
            which = None
        if which != self._desired_seen[0]:
            self._desired_seen = (which, self.clock.monotonic())

    def _show_refusal(self) -> None:
        """The last refusal's file as it should be now: written with the time of now, or gone."""
        if self._refusal is not None and (self._desired_seen[0] is None
                                          or self.clock.monotonic() - self._refusal[1] > REFUSAL_SHOWN_S):
            self._refusal = None
        path = self.report_dir / cr.REFUSED_FILE
        try:
            if self._refusal is None:
                if os.path.lexists(str(path)):
                    os.unlink(str(path))
            elif self._refusal[0] == self._refusal_written and path.exists():
                os.utime(str(path))
            else:
                write_atomic(self.report_dir, cr.REFUSED_FILE, self._refusal[0])
                self._refusal_written = self._refusal[0]
            self._noted.pop("refusal", None)
        except OSError as exc:
            self._note("refusal", "the last refusal's file failed (%s): the screen may not show it" % exc.__class__.__name__)

    def _boot_ms(self) -> int:
        """The host's time since its boot, which the connector's `made` is on; a clock with none stands by its monotonic time."""
        boot_ms = getattr(self.clock, "boot_ms", None)
        return int(boot_ms() if boot_ms is not None else self.clock.monotonic() * 1000)

    def _refuse_waiting(self) -> None:
        """The refusals that need no value of the car (WHAT NEVER WAITS), whatever this poll then finds."""
        if self.downlink == cr.OFF or self.desired_dir is None or self._desired_still():
            return
        data, _why = read_desired(self.desired_dir)
        doc = cr.parse_desired(data, self.downlink, self.boot)[0] if data is not None else None
        if doc is None:
            return                           # _downlink says why
        states = dict(self.dl)
        for e in ct.ENTRIES:
            if e.key not in doc.keys:
                continue
            d = cr.decide(self.downlink, False, False, e, doc, None, states.get(e.key, cr.KeyState()), lambda: True, lambda: self._car()[0], False,
                          self._boot_ms())
            if d.kind == cr.DECIDED and d.outcome is not None:
                states[e.key] = self._decided(e.key, d.state, d.state.decided_ts, d.outcome, doc.keys[e.key].desired)
        if states != self.dl:
            self._save(states)

    def _desired_still(self) -> bool:
        return self.clock.monotonic() - self._desired_seen[1] > cr.DESIRED_STILL_S

    def poll(self) -> None:
        self._see_desired()                  # with the gate closed or the link down too: its age counts from its last change
        self._refuse_waiting()
        self._show_refusal()
        if self._shell is None and not self._connect():
            self._report(self._reported, LINK_DOWN)
            return
        shell = self._shell
        assert shell is not None
        self._seq += 1
        segs, end = self._exchange(shell, self._seq)
        if end != "done":
            self._lose("no poll marker within ACK_TIMEOUT_S" if end == "timeout" else "the shell ended")
            self._report(self._reported, LINK_DOWN)
            return
        if not any(GET_LINE_RE.search(s.rstrip()) for i in range(len(ct.PROP_IDS)) for s in segs.get(2 + i, [])):
            self._lose("no --get gave a value line (the VHAL's service gone?)")
            self._report(self._reported, LINK_DOWN)
            return
        self._note("link", "the VHAL reads on %s" % self._named())
        boot = self._boot_id(segs.get(0, []))
        restored = [s for s in segs.get(1, []) if s] == ["1"]
        if boot is None or not restored:
            self._note("gate", "gated: %s; nothing is taken as a local change"
                       % ("no boot id read" if boot is None else "%s is not 1" % MARKER))
            self._report(self._reported, LINK_UP)
            return
        self._note("gate", "the marker is 1 on this boot: values are taken")
        props = dict(self.ledger.props)
        changed = boot != self.ledger.boot_id
        taken: Dict[str, Value] = {}
        fresh: Set[str] = set()           # the keys this poll took as changed
        for i, pid in enumerate(ct.PROP_IDS):
            got, problems = parse_get(segs.get(2 + i, []), pid)
            if problems:
                self._note("get 0x%08x" % pid, "not taken: " + _printable("; ".join(problems)))
            else:
                self._noted.pop("get 0x%08x" % pid, None)
            for e in ct.ENTRIES:
                if e.prop_id != pid:
                    continue
                if e.key not in got:
                    self._note(e.key, "%s: no value taken; its last reported value stands" % e.key)
                    continue
                self._noted.pop(e.key, None)
                v = got[e.key]
                taken[e.key] = v
                old = props.get(e.key)
                if old is not None and same(old[0], v):
                    continue
                props[e.key] = (v, (old[1] if old is not None else 0) + 1)
                fresh.add(e.key)
                changed = True
        if changed:
            new = Ledger(boot, props)
            self._report(new, LINK_UP)
            write_atomic(self.state_dir, LEDGER_FILE, encode_ledger(new))
            self.ledgers_written += 1
            self.ledger = new
        else:
            self._report(self._reported, LINK_UP)
        self._downlink(shell, taken, fresh)

    def _report(self, ledger: Ledger, link: str) -> None:
        if link != self.link:
            self.log("cockpit_link %s" % link)
        self.link = link
        data = encode_report(ledger, link)
        if data == self._last_report:
            self._reported = ledger
            if self._touch():
                return
        write_atomic(self.report_dir, REPORT_FILE, data)
        self._last_report = data
        self._reported = ledger
        self.reports_written += 1

    def _touch(self) -> bool:
        """The report file's time set: it says that the agent runs (app_status.py, the connector). False: it was taken away."""
        try:
            os.utime(str(self.report_dir / REPORT_FILE))
        except FileNotFoundError:
            return False
        return True

    @staticmethod
    def _boot_id(lines: Sequence[str]) -> Optional[str]:
        got = [s.strip() for s in lines if s.strip()]
        if len(got) == 1 and BOOT_ID_RE.match(got[0]):
            return got[0]
        return None

    def _exchange(self, shell: vc.Shell, seq: int, line: Optional[str] = None,
                  n: Optional[int] = None) -> Tuple[Dict[int, List[str]], str]:
        """Send one poll's line (or `line`, of `n` commands) and read to its marker: each command's lines by index, and
        'done', 'timeout', 'ended', or 'unsent' (the shell ended at the send)."""
        segs: Dict[int, List[str]] = {}
        try:
            shell.send(line if line is not None else poll_line(seq, self.form))
        except vc.SHELL_ENDS:
            return segs, "unsent"
        deadline = self.clock.monotonic() + ACK_TIMEOUT_S
        end = "%s %d" % (END_MARK, seq)
        n = n if n is not None else len(ct.PROP_IDS) + 2
        current: Optional[List[str]] = None
        nxt = 0
        while True:
            remaining = deadline - self.clock.monotonic()
            if remaining <= 0:
                return segs, "timeout"
            try:
                got = shell.readline(remaining)
            except vc.SHELL_ENDS:
                return segs, "ended"
            if got is None:
                return segs, "timeout"
            text = got.rstrip("\r")
            if text == end:
                return segs, "done"
            if nxt < n and text == "%s %d" % (KEY_MARK, nxt):
                current = segs[nxt] = []
                nxt += 1
            elif current is not None:
                current.append(text)

    # --- the downlink (DRY and APPLY) -----------------------------------------------------------------------------

    def _count(self, name: str) -> None:
        self.counts[name] = self.counts.get(name, 0) + 1

    def _downlink(self, shell: vc.Shell, taken: Dict[str, Value], fresh: AbstractSet[str]) -> None:
        """Rule 2 for one poll whose gate is open and whose link is up, after rule 1 took the poll's local changes;
        nothing at all under OFF."""
        if self.downlink == cr.OFF or self.desired_dir is None:
            return
        self._see_desired()
        data, why = read_desired(self.desired_dir)
        doc: Optional[cr.DesiredDoc] = None
        if data is not None:
            doc, why = cr.parse_desired(data, self.downlink, self.boot)
        if doc is None:
            self._count("desired_held")
            self._note("desired", "the desired file is held (%s): nothing is decided" % why)
        else:
            self._note("desired", "the desired file is taken")
        states = dict(self.dl)
        states = self._rule1(states, doc, fresh)
        self._first_run = False                  # only the first poll that took values is a first run's
        if doc is not None and self._desired_still():
            self._note("desired-still", "the desired file has not changed for long: no wish in it is decided until it does")
            doc = None                       # the connector may be gone, and a wish in it taken back since
        elif doc is not None:
            self._noted.pop("desired-still", None)
        states = self._rule2(shell, states, taken, doc)
        self._save(states)

    def _rule1(self, states: Dict[str, cr.KeyState], doc: Optional[cr.DesiredDoc],
               fresh: AbstractSet[str]) -> Dict[str, cr.KeyState]:
        """Each settable key whose ledger sequence number is not the one its state accounted for marks its key
        pending, unless the ledger holds the value of the key's open intent; the number is then accounted for. The
        ledger, not this poll's changes, is the source: a change whose state was not saved is still found. The pend
        keeps what the desired file shows now only for the one change this poll took; a change found by the gap alone
        may be in the shadow already, which reports a key again only when its value changes, so its pend holds no
        stamp and a file showing the car's value as reported confirms it. So does a change taken at a first run (no ledger
        at the start): beside a shadow that holds the car's values it is no news to the shadow."""
        for key, (value, n) in sorted(self.ledger.props.items()):
            e = ct.BY_KEY[key]
            if not e.settable:
                continue
            st = states.get(key, cr.KeyState())
            if st.seq == n:
                continue
            if not (st.intent is not None and same(value, st.intent.value)):
                this_poll = key in fresh and st.seq == n - 1
                if self._first_run and n == 1:
                    this_poll = False
                st = cr.note_local_change(st, doc.keys.get(key) if doc is not None and this_poll else None, e)
            states[key] = replace(st, seq=n)
        return states

    def _rule2(self, shell: vc.Shell, states: Dict[str, cr.KeyState], taken: Dict[str, Value],
               doc: Optional[cr.DesiredDoc]) -> Dict[str, cr.KeyState]:
        """The open intents' read-back, then the decision table for each settable key."""
        for key, st in sorted(states.items()):
            if st.intent is None or key not in taken:
                continue
            if key in self._before:
                self._polls[key] += 1
                out = cr.readback(st.intent, self._before[key], taken[key], self._polls[key])
            else:
                out = cr.readback(st.intent, None, taken[key], 0)
            if out is not None:
                states[key] = self._decided(key, st, st.intent.desired_ts, out, st.intent.value)
        asked: List[bool] = []

        def busy() -> bool:
            if not asked:
                asked.append(bool(self.scenario()))
                self._touch()                # the query may take long, and a set after it: the file must not look abandoned
            return asked[0]

        wrote = False
        for e in ct.ENTRIES:
            if not e.settable:
                continue
            st = states.get(e.key, cr.KeyState())
            may_write = not wrote and all(s.intent is None for s in states.values())
            d = cr.decide(self.downlink, True, True, e, doc, taken.get(e.key), st, busy, lambda: self._car()[0], may_write, self._boot_ms())
            if d.kind == cr.DECIDED and d.outcome is not None and doc is not None:
                states[e.key] = self._decided(e.key, d.state, d.state.decided_ts, d.outcome, doc.keys[e.key].desired)
            elif d.kind == cr.WRITE and d.state.intent is not None and doc is not None:
                states[e.key] = d.state
                wrote = True
                states = self._apply(shell, e, d.state.intent, taken[e.key], states, doc)
                if self._shell is None:
                    break
            else:
                states[e.key] = d.state
        return states

    def _car(self) -> Tuple[str, int]:
        """cockpit_rule.car_motion's word now, and for how many ms it holds."""
        now = self.clock.monotonic() * 1000
        word, until = self.motion.word() if self.motion is not None else (cr.UNKNOWN, now)
        if word == cr.STANDS:
            self._noted.pop("motion", None)
        else:
            self._note("motion", "no wish is taken: %s" % ("the car moves" if word == cr.MOVES else "whether the car stands is not known"))
        return word, max(0, int(until - now))

    def _decided(self, key: str, st: cr.KeyState, desired_ts: Optional[int], outcome: str,
                 value: Any) -> cr.KeyState:
        assert desired_ts is not None
        self._before.pop(key, None)
        self._polls.pop(key, None)
        self._count("decided_" + outcome)
        self.log("%s: decided %s" % (key, outcome))
        if self.downlink == cr.APPLY:
            if outcome in cr.REFUSALS:
                data = cr.encode_refused(key, outcome)
                if data == self._refusal_written:
                    data += b"\n"                # the same words again are news: the push sends only a file whose bytes changed
                self._refusal, self._refused_ts = (data, self.clock.monotonic()), desired_ts
            elif desired_ts > self._refused_ts:
                self._refusal = None
        return cr.decided(st, desired_ts, outcome, value)

    def _apply(self, shell: vc.Shell, e: ct.Entry, intent: cr.Intent, before: Value,
               states: Dict[str, cr.KeyState], doc: cr.DesiredDoc) -> Dict[str, cr.KeyState]:
        """Row 12 under APPLY: the intent on disk, then the set and the key's --get in one line, then the read-back."""
        self._before[e.key] = before
        self._polls[e.key] = 0
        self._save(states)

        def refused(outcome: str) -> Dict[str, cr.KeyState]:
            states[e.key] = self._decided(e.key, states[e.key], intent.desired_ts, outcome, intent.value)
            return states

        def taken_back() -> Dict[str, cr.KeyState]:
            """Nothing was written, and nobody knows whether the car still stands: the wish waits for the next poll."""
            self._before.pop(e.key, None)
            self._polls.pop(e.key, None)
            states[e.key] = replace(states[e.key], intent=None)
            self._save(states)
            return states
        self._seq += 1
        segs, end = self._exchange(shell, self._seq, uptime_line(self._seq), 1)
        if end != "done":
            self._lose("no answer to the question for the device's time before a set")
            self._report(self._reported, LINK_DOWN)
            return refused("apply_failed")
        there = vm.uptime_ms(segs.get(0, []))
        if there is None:
            self.log("%s: the device's time since its boot was not given: nothing is set" % e.key)
            return refused("apply_failed")
        car, left = self._car()              # read after the reply, so the end on the device is early by the way back
        if cr.refused_for_driving(doc.keys[e.key], car):
            return refused("not_standing")
        if car != cr.STANDS:
            return taken_back()
        life = cr.life_ms(doc, doc.keys[e.key], self._boot_ms())
        if life is None or life < 0:
            return refused("expired")
        ran_out, left = life < left, min(life, left)
        self._seq += 1
        segs, end = self._exchange(shell, self._seq, set_line(self._seq, self.form, e, intent.value, there + left), 2)
        if end != "unsent":
            self._count("sets_sent")
        if end == "done" and [s.strip() for s in segs.get(0, []) if s.strip()] == [SET_LATE]:
            self._count("sets_late")
            return refused("expired") if ran_out else taken_back()
        if end != "done":
            self._lose("no line marker after a set within ACK_TIMEOUT_S" if end == "timeout"
                       else "the shell ended after a set")
            self._report(self._reported, LINK_DOWN)
            return states
        if not set_succeeded(segs.get(0, [])):
            self._count("set_reply_not_success")
            self.log("%s: the set's reply is not the success line; the read-back decides" % e.key)
        got, _problems = parse_get(segs.get(1, []), e.prop_id)
        c = got.get(e.key)
        out = cr.readback(intent, before, c, 0)
        if out is None:
            return states
        assert c is not None
        self._take(e.key, c)
        st = replace(states[e.key], seq=self.ledger.props[e.key][1])     # the agent's own take: accounted for
        if out == "superseded_local":
            st = cr.note_local_change(st, doc.keys.get(e.key), e)
        states[e.key] = self._decided(e.key, st, intent.desired_ts, out, intent.value)
        return states

    def _take(self, key: str, value: Value) -> None:
        """The ledger takes a value read back after a set: the key's next sequence number, the report first."""
        props = dict(self.ledger.props)
        old = props.get(key)
        props[key] = (value, (old[1] if old is not None else 0) + 1)
        new = Ledger(self.ledger.boot_id, props)
        self._report(new, LINK_UP)
        write_atomic(self.state_dir, LEDGER_FILE, encode_ledger(new))
        self.ledgers_written += 1
        self.ledger = new

    def _save(self, states: Dict[str, cr.KeyState]) -> None:
        """downlink.json, then outcome.json, each temp-then-rename and only when its bytes differ from the file's."""
        data = cr.encode_state(states)
        if data != self._last_downlink:
            write_atomic(self.state_dir, cr.DOWNLINK_FILE, data)
            self._last_downlink = data
        self.dl = states
        out = cr.encode_outcome(states)
        if out != self._last_outcome:
            write_atomic(self.report_dir, cr.OUTCOME_FILE, out)
            self._last_outcome = out
        self._show_refusal()

    # --- the connect path ----------------------------------------------------------------------------------------

    def _connect(self) -> bool:
        dev = self.device
        call = ""
        step = ""
        try:
            call = "connect"
            if vf.is_network(dev.serial) and not dev.connect():
                step = "adb connect %s failed" % self._named()
            else:
                call = "get_state"
                if dev.get_state() != "device":
                    step = "the serial file's device is not there" if self.serial_hidden else "no device with serial %s" % dev.serial
                else:
                    call = "root"
                    if not dev.root():
                        step = "adb root refused"
                    else:
                        call = "boot_completed"
                        if not dev.boot_completed():
                            step = "the boot is not complete"
                        else:
                            call = "services"
                            if self.form.service not in [s.strip() for s in dev.services()]:
                                step = "%s is not listed" % self.form.service
                            else:
                                call = "open_shell"
                                self._shell = dev.open_shell()
        except Exception as exc:
            step = "adb failed: %s in %s" % (exc.__class__.__name__, call)
        if self._shell is None:
            self._note("link", "link down: %s; tried again at each poll" % step)
            return False
        return True

    def _lose(self, why: str) -> None:
        if self._shell is not None:
            try:
                self._shell.close()
            except vc.SHELL_ENDS:
                pass
        self._shell = None
        self._note("link", "link down: %s; the shell is killed" % why)

    def _named(self) -> str:
        """The device as a log line names it."""
        return "the serial file's device" if self.serial_hidden else self.device.serial

    def _note(self, key: str, msg: str) -> None:
        """Log msg when it is not what this key logged last."""
        if self._noted.get(key) != msg:
            self._noted[key] = msg
            self.log(msg)

    def stop(self) -> None:
        """A clean stop: the report says the link is down (its values kept), then the shell is closed. A crash writes
        nothing: the report then keeps its last link state."""
        self._refusal = None
        self._show_refusal()
        try:
            self._report(self._reported, LINK_DOWN)
        except OSError as exc:
            self.log("the report's last write failed (%s): it may still say %s" % (exc.__class__.__name__, self.link))
        self.close()

    def close(self) -> None:
        if self._shell is not None:
            try:
                self._shell.close()
            except vc.SHELL_ENDS:
                pass
            self._shell = None


# --- the CLI ---------------------------------------------------------------------------------------------------------

class RealClock:
    def monotonic(self) -> float:
        return time.monotonic()

    def boot_ms(self) -> int:
        """A suspend counted: the connector's clock for `made` (sdv/connector)."""
        clock = getattr(time, "CLOCK_BOOTTIME", None)          # None: not a Linux host
        return (time.monotonic_ns() if clock is None else time.clock_gettime_ns(clock)) // 1_000_000

    def boot_id(self) -> str:
        """The kernel's id of this boot; empty where there is none."""
        try:
            return Path(BOOT_ID_PATH).read_text(encoding="ascii").strip()
        except (OSError, ValueError):
            return ""

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)


STOP_SIGNALS = (signal.SIGINT, signal.SIGTERM)


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="cockpit_agent.py",
                                 description="The cockpit agent: the Pi 5's cockpit settings to a report file "
                                             "and, with --downlink dry or apply, rule 2 on the connector's desired "
                                             "file (sdv/aaos). The switch is off by default: then it only reads.")
    who = ap.add_mutually_exclusive_group(required=True)
    who.add_argument("--serial", help="the Pi 5's adb address, HOST:PORT at an IPv4 address")
    who.add_argument("--serial-file", metavar="F", help="a file of this user's only holding that address, one line")
    ap.add_argument("--state-dir", required=True, help="the directory of the ledger (%s)" % LEDGER_FILE)
    ap.add_argument("--report-dir", required=True, help="the directory of the report file (%s)" % REPORT_FILE)
    ap.add_argument("--adb", default="adb", help="adb's path (default: adb on PATH)")
    ap.add_argument("--once", action="store_true",
                    help="one poll, then exit: 0 when a --get gave a value line and the files were written, 1 else")
    ap.add_argument("--downlink", choices=cr.SWITCHES, default=cr.OFF,
                    help="off (the default: the read side alone), dry (decide and record, write nothing) or apply "
                         "(refused while the connector writes a desired file of version 1)")
    ap.add_argument("--desired-dir", help="the connector's directory of the desired file, for dry and apply")
    ap.add_argument("--docker", default="docker",
                    help="docker's path, for the subscriber that tells whether the car stands (car_motion.py), with dry and apply")
    return ap


def main(argv: Optional[Sequence[str]] = None, device: Any = None, clock: Any = None,
         err: Any = None, install_signals: bool = True, stop: Optional[List[int]] = None,
         proc_root: Any = "/proc", motion: Any = None) -> int:
    """The CLI; `stop` is the loop's stop list (a signal appends to it), `proc_root` the scenario check's /proc,
    `motion` what tells whether the car stands (car_motion.CarMotion), all given by the tests."""
    args = parser().parse_args(argv)
    err = err if err is not None else sys.stderr

    def log(msg: str) -> None:
        print("cockpit_agent: " + msg, file=err, flush=True)

    serial, by_file = args.serial, args.serial_file is not None
    if by_file:
        import vhal_sink
        try:
            serial = vhal_sink.read_serial_file(args.serial_file)
        except vf.FormRefused as exc:
            log("refused: %s" % exc)
            return 1
    if device is None:
        import vhal_sink
        device = vhal_sink.AdbDevice(args.adb, serial, serial_by_env=by_file)
    clock = clock if clock is not None else RealClock()
    if motion is None and args.downlink != cr.OFF:
        import car_motion
        motion = car_motion.CarMotion(log, args.docker)
    try:
        agent = Agent(device, clock, log, args.state_dir, args.report_dir, downlink=args.downlink,
                      desired_dir=args.desired_dir,
                      scenario=ScenarioCheck(proc_root), serial_hidden=by_file, motion=motion)
    except Refused as exc:
        log("refused: %s" % exc)
        return 1
    if args.once:
        ok = False
        try:
            if motion is not None:
                motion.start()
                until = clock.monotonic() + ONCE_WAIT_S
                while motion.word()[0] == cr.UNKNOWN and clock.monotonic() < until:
                    clock.sleep(LOOP_S)
            agent.poll()
            ok = agent.link == LINK_UP
        except OSError as exc:
            log("a file write failed (%s) in the one poll: the ledger stands as it was" % exc.__class__.__name__)
        finally:
            agent.stop()
            if motion is not None:
                motion.stop()
        return 0 if ok else 1
    stopping: List[int] = stop if stop is not None else []
    old: Dict[int, Any] = {}
    if install_signals:
        for s in STOP_SIGNALS:
            old[s] = signal.signal(s, lambda n, _f: stopping.append(n))
    try:
        if motion is not None:
            motion.start()
        while not stopping:
            try:
                agent.maybe_poll()
            except OSError as exc:
                log("a file write failed (%s): the ledger stands as it was; tried again at the next poll"
                    % exc.__class__.__name__)
            clock.sleep(LOOP_S)
        return 0
    finally:
        agent.stop()
        if motion is not None:
            motion.stop()
        for num, handler in old.items():
            signal.signal(num, handler)


if __name__ == "__main__":
    sys.exit(main())
