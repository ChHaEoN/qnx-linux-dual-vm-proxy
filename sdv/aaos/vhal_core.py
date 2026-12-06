"""vhal_core.py -- the AAOS emulator bridge's sink: the start checks, the tick and the failure handling (sdv/aaos).

The sink keeps the latest value of each source path and, once per tick, writes each row whose converted value changed
through one persistent adb shell, as root, with the reference VHAL's debug `--set` (the bridge specification, the
project's local design notes, sections 5.3, 7 and 8; not in this tree). vhal_map.py holds the map, the conversions and
the command text. This module runs no process itself: it drives three interfaces, so that it can be tested on fakes
and the CLI can give it the real adb.

THE INTERFACES (the CLI implements them over adb.exe; the tests over fakes):

    Device.serial, Device.adb_path      the serial the bridge drives, and adb's path (named in a refusal)
    Device.tool_present() -> bool       adb exists at adb_path
    Device.connect() -> bool            `adb connect SERIAL` answered connected; asked of a network serial only
    Device.get_state() -> str           `adb -s SERIAL get-state`'s answer; "device" when the device is there
    Device.root() -> bool               `adb -s SERIAL root`, then the device back; True when adbd runs as root
    Device.boot_completed() -> bool     `getprop sys.boot_completed` is 1
    Device.services() -> [str]          `dumpsys -l`'s lines (each is stripped here)
    Device.open_shell() -> Shell        a new persistent `adb -s SERIAL shell` with pipes
    Shell.send(line)                    write one line (it ends with its LF); ShellEnded when the shell has ended
    Shell.readline(timeout) -> str|None one output line without its LF (a trailing CR may stay), None when none came
                                        within timeout (0 asks without waiting); ShellEnded at EOF
    Shell.close()                       kill the shell; idempotent
    Clock.monotonic() -> float, Clock.sleep(seconds)

Device methods return their answer; an adb that fails is a False, or a state other than "device". A Device call that
raises instead (a timeout, a missing adb) is an adb failure all the same: it refuses the start naming the call, and on
the reconnect path it is logged ("adb failed: <class> in <call>") and tried again RECONNECT_S later. A Shell's OSError
(a broken pipe, a reset) is its end, as ShellEnded is; a Shell raises nothing else. A close that fails is ignored: the
shell is dropped all the same. The per-tick fallback (one `adb shell "<line>"` per tick) is another Shell
behind the same interface.
The Sink is not thread-safe: offer, maybe_tick, tick, source_lost and close are called from one thread; only a Shell's
own reader may run beside it.

THE FORM (vhal_form.py): the emulator's by default, or the board's. It gives the VHAL's service, the debug command's
syntax, the reply strings and each row's id; the sink takes every one of them from its form, never from another.

THE START (`start`, once, never after `close`), refused with Refused, each check before the next effect: the serial by
the SERIAL rule and the form (the board form takes HOST:PORT only), a meta file named when the form's needs_meta is set
(it is set in neither form; `--meta FILE` is optional in both), the meta check on the form's ids when a file
is named (no adb call before any of these), adb at its path, `adb connect` for a network serial, the device by its
serial, `adb root` (a `user` build refuses it), the boot (polled every BOOT_POLL_S for at most BOOT_WAIT_S), the form's
VHAL service in `dumpsys -l`; then the shell, and the start check through it, one `--get` per supported row before the
first write: a row the form names unsupported is named once and never asked. In the emulator form a row whose property
the image does not know (the form's `No property`) is named once and never written, and the start is refused when no row
is left. In the board form the start check stands in for the meta file and refuses the start, naming the row, on a reply
that holds neither a value line of the form's value mark nor its no-property string (the board did not take the form's
get, or a failure echoed a value), on `No property` (the board's table names the row supported), and on a value that
is not the row's kind (one value in `int32Values` for an int row, in `floatValues` for a float row; vhal_form, THE
BOARD'S GET), with `--meta` given or not. A refused start leaves no shell open and may be tried again; each try asks
every row afresh. The reconnect path asks nothing again: the first write after a lost shell or the board's reboot is
not checked. The CLI calls `start` before it opens the source.

THE TICK (`maybe_tick` every TICK_S, or `tick`). `offer(path, value)` keeps the latest value per source path; a value
replaced before a tick took it is coalesced and counted, never queued. On a tick each supported row with a value is
converted. An OutOfRange value is counted once per value and never written: the row stays at its last valid value,
which is also what a reconnect writes again. A row is written only when its value differs from the last one sent
through the current shell (floats by their bits). The rows go in the fixed order R4, R5, R1, R2, R3, R6, all in one
line, and the sink reads to that tick's marker. A row is written when its `--set` printed the success line; any other
report, or none, counts as failed, is logged at most once per row per FAIL_LOG_S, and the value is not sent again until
it changes. A tick with nothing to write only drains the shell without waiting, at most DRAIN_MAX lines (the rest waits
for the next tick), which finds a shell that ended while nothing changed. Device text is logged in printable ASCII (any
other character as `?`), cut to LOG_TEXT_MAX, and each log line is capped as a failure is; empty lines are skipped.

THE FAILURES. No marker within ACK_TIMEOUT_S: the shell is killed. The shell ended: the same. Then the
reconnect path, every RECONNECT_S: `adb connect` for a network serial (the adb server may forget a network device when
it restarts or the board reboots), get-state, root, the boot (one probe), the VHAL's service, a new shell; after it every
row with a value is written once, whatever was sent before. The reconnect was read on the board: one
`adb kill-server` and one reboot, each followed by the sink's reconnect; the reboot case relied on the board's address
restored by hand before the reconnect. The source lost (`source_lost`): the VHAL holds the
last values, nothing is written in their place, and the report gives the time since the last value. `close` (on SIGINT
or SIGTERM, from the CLI) closes the shell and gives the counters: per row written, coalesced, failed and out of range,
local run output printed at exit, never a record figure.

Every rate, timeout and interval here is a design value. Standard library only, vhal_map and vhal_form.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional, Protocol, Sequence, Set, Tuple, TypeVar, Union

import vhal_form as vf
import vhal_map as vm

TICK_S = 0.1           # the design
ACK_TIMEOUT_S = 5.0    # the design
RECONNECT_S = 2.0      # the design
BOOT_WAIT_S = 300.0    # the design
BOOT_POLL_S = 2.0      # design: the boot is polled as often as the reconnect path tries
FAIL_LOG_S = 10.0      # the design: at most one log line per row and kind per this interval
LOG_TEXT_MAX = 200     # design: device text is logged cut to this many characters
DRAIN_MAX = 100        # design: an idle tick reads at most this many lines; the rest waits for the next tick

T = TypeVar("T")


class Refused(Exception):
    """The start is refused; nothing is written."""


class ShellEnded(Exception):
    """The shell has ended: EOF, a broken pipe, or a killed shell."""


SHELL_ENDS = (ShellEnded, OSError)   # what a Shell call raises when the shell has ended


class DeviceFailed(Exception):
    """A Device call raised instead of answering."""

    def __init__(self, call: str, cause: str) -> None:
        super().__init__("adb failed: %s in %s" % (cause, call))
        self.call = call
        self.cause = cause


class Shell(Protocol):
    def send(self, line: str) -> None: ...

    def readline(self, timeout: float) -> Optional[str]: ...

    def close(self) -> None: ...


class Device(Protocol):
    serial: str
    adb_path: str

    def tool_present(self) -> bool: ...

    def connect(self) -> bool: ...

    def get_state(self) -> str: ...

    def root(self) -> bool: ...

    def boot_completed(self) -> bool: ...

    def services(self) -> Sequence[str]: ...

    def open_shell(self) -> Shell: ...


class Clock(Protocol):
    def monotonic(self) -> float: ...

    def sleep(self, seconds: float) -> None: ...


def _printable(text: str) -> str:
    """text with every character outside printable ASCII as `?`: device and file text reaches a terminal."""
    return "".join(c if " " <= c <= "~" else "?" for c in text)


def _close(shell: Shell) -> None:
    """Close a shell that is being dropped; a close that fails drops it all the same."""
    try:
        shell.close()
    except SHELL_ENDS:
        pass


class _Checked:
    """The Device as the sink calls it: an exception from any call becomes DeviceFailed naming the call."""

    def __init__(self, dev: Device) -> None:
        self.dev = dev

    @property
    def serial(self) -> str:
        return self.dev.serial

    @property
    def adb_path(self) -> str:
        return self.dev.adb_path

    @staticmethod
    def _call(name: str, fn: Callable[[], T]) -> T:
        try:
            return fn()
        except Exception as exc:
            raise DeviceFailed(name, exc.__class__.__name__) from exc

    def tool_present(self) -> bool:
        return self._call("tool_present", self.dev.tool_present)

    def connect(self) -> bool:
        return self._call("connect", self.dev.connect)

    def get_state(self) -> str:
        return self._call("get_state", self.dev.get_state)

    def root(self) -> bool:
        return self._call("root", self.dev.root)

    def boot_completed(self) -> bool:
        return self._call("boot_completed", self.dev.boot_completed)

    def services(self) -> Sequence[str]:
        return self._call("services", self.dev.services)

    def open_shell(self) -> Shell:
        return self._call("open_shell", self.dev.open_shell)


@dataclass
class Counts:
    written: int = 0
    coalesced: int = 0
    failed: int = 0
    out_of_range: int = 0


class Sink:
    def __init__(self, device: Device, clock: Clock, log: Callable[[str], None],
                 meta: Optional[Union[str, Path]] = None, form: Optional[vf.Form] = None) -> None:
        self.device = device
        self._dev = _Checked(device)
        self.clock = clock
        self.log = log
        self.meta = meta
        self.form = form if form is not None else vf.EMULATOR
        self.counts: Dict[str, Counts] = {r.name: Counts() for r in self.form.rows}
        self.unsupported: Set[str] = set()
        self._shell: Optional[Shell] = None
        self._started = False
        self._closed = False
        self._seq = 0
        self._pending: Dict[str, object] = {}
        self._latest: Dict[str, object] = {}
        self._last_value_t: Optional[float] = None
        self._sent: Dict[str, vm.Value] = {}
        self._good: Dict[str, vm.Value] = {}
        self._next_tick = 0.0
        self._next_reconnect = 0.0
        self._logged: Dict[Tuple[str, str], float] = {}
        self._held_back: Dict[Tuple[str, str], int] = {}
        self._ignored: Set[str] = set()

    @property
    def connected(self) -> bool:
        return self._shell is not None

    # --- the start -----------------------------------------------------------------------------------------------

    def start(self) -> None:
        if self._started or self._closed:
            raise RuntimeError("start() once, and never after close()")
        try:
            self._start()
        except DeviceFailed as exc:
            raise Refused("%s on %s: the start is refused" % (exc, self.device.serial)) from None

    def _start(self) -> None:
        form = self.form
        try:
            network = vf.check_serial(form, self.device.serial) == "network"
        except vf.FormRefused as exc:
            raise Refused(str(exc)) from None
        if form.needs_meta and self.meta is None:
            raise Refused("the %s form needs --meta FILE, the %s build's own vehicle-types-meta.json" % (form.name, form.name))
        if self.meta is not None:
            problems = vm.meta_check(self.meta, rows=[r for r in form.rows if r.name not in form.unsupported])
            if problems:
                raise Refused("the meta check refuses %s: %s"
                              % (self.meta, "; ".join(_printable(p[:LOG_TEXT_MAX]) for p in problems)))
        dev = self._dev
        if not dev.tool_present():
            raise Refused("adb not found at %s" % dev.adb_path)
        if network and not dev.connect():
            raise Refused("adb connect %s failed: no device with serial %s" % (dev.serial, dev.serial))
        state = dev.get_state()
        if state != "device":
            raise Refused("no device with serial %s (get-state: %s)"
                          % (dev.serial, _printable(repr(state)[:LOG_TEXT_MAX])))
        if not dev.root():
            raise Refused("adb root refused on %s: the image cannot take debug writes" % dev.serial)
        deadline = self.clock.monotonic() + BOOT_WAIT_S
        while not dev.boot_completed():
            if self.clock.monotonic() >= deadline:
                raise Refused("the boot of %s is not complete after BOOT_WAIT_S (%.0f s)" % (dev.serial, BOOT_WAIT_S))
            self.clock.sleep(BOOT_POLL_S)
        if not self._vhal_listed():
            raise Refused("%s is not in dumpsys -l on %s: no AIDL VHAL to write" % (self.form.service, dev.serial))
        shell = dev.open_shell()
        try:
            self._check_rows(shell)
        except BaseException:
            _close(shell)
            raise
        self._shell = shell
        self._started = True
        self._next_tick = self.clock.monotonic()

    def _vhal_listed(self) -> bool:
        return self.form.service in [s.strip() for s in self._dev.services()]

    def _check_rows(self, shell: Shell) -> None:
        form = self.form
        self.unsupported.clear()
        for n in vm.ORDER:
            if n in form.unsupported:
                r = form.row(n)
                self.unsupported.add(n)
                self.log("%s %s %s: unsupported in the %s form's table; never written"
                         % (r.name, r.prop, vm.format_id(r.prop_id), form.name))
        rows = [form.row(n) for n in vm.ORDER if n not in form.unsupported]
        if not rows:
            raise Refused("no row is left to write")
        self._seq += 1
        line = vm.shell_line(self._seq, [(r.prop_id, form.get_command(r.prop_id)) for r in rows])
        try:
            shell.send(line)
        except SHELL_ENDS:
            raise Refused("the shell ended during the start check") from None
        segs, stray, end = self._read(shell, self._seq, [r.prop_id for r in rows])
        if end != "done":
            raise Refused("the start check: %s" % self._end_text(end))
        self._log_unexpected("start", stray)
        for r in rows:
            lines = segs.get(r.prop_id)
            if lines is None:
                raise Refused("the start check's reply has no marker for %s" % r.name)
            verdict, other = form.get_reply(lines, r)
            self._log_unexpected(r.name, other)
            head = "%s %s %s" % (r.name, r.prop, vm.format_id(r.prop_id))
            if verdict == "not understood":
                raise Refused("%s: the %s form's get was not understood (its reply holds neither a value line of '%s'"
                              " nor '%s')" % (head, form.name, form.get_value_mark, form.no_property))
            if verdict == "wrong kind":
                raise Refused("%s: the %s form's get holds no single %s value (%s), the row's kind"
                              % (head, form.name, r.vhal_type, vm.VALUE_FIELDS[r.vhal_type]))
            if verdict == "unknown" and form.strict_get:
                raise Refused("%s: the %s form's get answered '%s', but the %s form's table names the row supported"
                              % (head, form.name, form.no_property, form.name))
            if verdict == "unknown":
                self.unsupported.add(r.name)
                self.log("%s %s %s: unsupported by the image (%s); never written"
                         % (r.name, r.prop, vm.format_id(r.prop_id), form.no_property))
        if len(self.unsupported) == len(form.rows):
            raise Refused("no row's property is known to the image")

    # --- the source ----------------------------------------------------------------------------------------------

    def offer(self, path: str, value: object) -> None:
        """A source value. The latest per path is kept; one a tick has not taken yet is replaced and counted."""
        if path not in vm.SOURCES:
            if path not in self._ignored:
                self._ignored.add(path)
                self.log("ignored: %s is not a source of the map" % path)
            return
        if path in self._pending:
            for r in self.form.rows:
                if r.source == path:
                    self.counts[r.name].coalesced += 1
        self._pending[path] = value
        self._last_value_t = self.clock.monotonic()

    def source_lost(self) -> str:
        """The source is lost. The VHAL keeps the last values; this reports the time since the last value."""
        if self._last_value_t is None:
            msg = "source lost: no value has arrived yet; nothing is written"
        else:
            msg = "source lost: %.1f s since the last value; the VHAL holds the last values" % (
                self.clock.monotonic() - self._last_value_t)
        self.log(msg)
        return msg

    # --- the tick ------------------------------------------------------------------------------------------------

    def maybe_tick(self) -> bool:
        """Tick when one is due, every TICK_S; True when it ticked."""
        now = self.clock.monotonic()
        if now < self._next_tick:
            return False
        self._next_tick += TICK_S
        if self._next_tick <= now:
            self._next_tick = now + TICK_S
        self.tick()
        return True

    def tick(self) -> None:
        if not self._started:
            raise RuntimeError("start() first")
        if self._closed:
            return
        if self._shell is None and not self._reconnect():
            return
        shell = self._shell
        assert shell is not None
        fresh = set(self._pending)
        self._latest.update(self._pending)
        self._pending.clear()
        writes: List[Tuple[vm.Row, vm.Value]] = []
        for name in vm.ORDER:
            r = self.form.row(name)
            if name in self.unsupported or r.source not in self._latest:
                continue
            try:
                v = self._good[name] = vm.convert(r, self._latest[r.source])
            except vm.OutOfRange:
                if r.source in fresh:
                    self.counts[name].out_of_range += 1
                if name not in self._good:
                    continue
                v = self._good[name]
            prev = self._sent.get(name)
            if prev is not None and vm.same(prev, v):
                continue
            writes.append((r, v))
        if not writes:
            self._drain(shell)
            return
        self._seq += 1
        line = vm.shell_line(self._seq, [(r.prop_id, self.form.set_command(r, v)) for r, v in writes])
        for r, v in writes:
            self._sent[r.name] = v
        try:
            shell.send(line)
        except SHELL_ENDS:
            segs: Dict[int, List[str]] = {}
            stray: List[str] = []
            end = "ended"
        else:
            segs, stray, end = self._read(shell, self._seq, [r.prop_id for r, _v in writes])
        self._log_unexpected("tick", stray)
        for r, _v in writes:
            lines = segs.get(r.prop_id)
            outcome, other = self.form.set_outcome(lines) if lines is not None else ("none", [])
            self._log_unexpected(r.name, other)
            if outcome == "ok":
                self.counts[r.name].written += 1
                continue
            self.counts[r.name].failed += 1
            why = "failed to set" if outcome == "failed" else "no success line"
            self._capped(r.name, "failed", "%s %s %s: --set %s (%d failed so far); not retried until the value changes"
                         % (r.name, r.prop, vm.format_id(r.prop_id), why, self.counts[r.name].failed))
        if end != "done":
            self._lose(self._end_text(end))

    def _read(self, shell: Shell, seq: int, ids: Sequence[int]) -> Tuple[Dict[int, List[str]], List[str], str]:
        """Read to tick seq's marker: each id's output, the lines before the first marker, and 'done', 'timeout' or
        'ended'."""
        deadline = self.clock.monotonic() + ACK_TIMEOUT_S
        end_mark = vm.tick_mark_line(seq)
        segs: Dict[int, List[str]] = {}
        stray: List[str] = []
        current: Optional[List[str]] = None
        nxt = 0
        while True:
            remaining = deadline - self.clock.monotonic()
            if remaining <= 0:
                return segs, stray, "timeout"
            try:
                got = shell.readline(remaining)
            except SHELL_ENDS:
                return segs, stray, "ended"
            if got is None:
                return segs, stray, "timeout"
            text = got.rstrip("\r")
            if text == end_mark:
                return segs, stray, "done"
            if nxt < len(ids) and text == vm.prop_mark_line(ids[nxt]):
                current = segs[ids[nxt]] = []
                nxt += 1
            elif current is None:
                stray.append(text)
            else:
                current.append(text)

    def _drain(self, shell: Shell) -> None:
        """What the shell printed while nothing was asked, read without waiting: at most DRAIN_MAX lines a tick."""
        stray: List[str] = []
        try:
            for _ in range(DRAIN_MAX):
                got = shell.readline(0.0)
                if got is None:
                    break
                stray.append(got.rstrip("\r"))
        except SHELL_ENDS:
            self._log_unexpected("idle", stray)
            self._lose(self._end_text("ended"))
            return
        self._log_unexpected("idle", stray)

    @staticmethod
    def _end_text(end: str) -> str:
        if end == "timeout":
            return "no marker within ACK_TIMEOUT_S (%.1f s)" % ACK_TIMEOUT_S
        return "the shell ended"

    # --- the reconnect path --------------------------------------------------------------------------------------

    def _lose(self, why: str) -> None:
        if self._shell is not None:
            _close(self._shell)
        self._shell = None
        self._next_reconnect = self.clock.monotonic() + RECONNECT_S
        self.log("shell lost: %s; the shell is killed, reconnecting every RECONNECT_S (%.1f s)" % (why, RECONNECT_S))

    def _reconnect(self) -> bool:
        now = self.clock.monotonic()
        if now < self._next_reconnect:
            return False
        self._next_reconnect = now + RECONNECT_S
        dev = self._dev
        step = ""
        try:
            if vf.is_network(dev.serial) and not dev.connect():
                step = "adb connect %s failed" % dev.serial
            elif dev.get_state() != "device":
                step = "no device with serial %s" % dev.serial
            elif not dev.root():
                step = "adb root refused"
            elif not dev.boot_completed():
                step = "the boot is not complete"
            elif not self._vhal_listed():
                step = "%s is not listed" % self.form.service
            else:
                self._shell = dev.open_shell()
        except DeviceFailed as exc:
            step = str(exc)
        if self._shell is None:
            self._capped("reconnect", step, "reconnect: %s; trying again every RECONNECT_S" % step)
            return False
        self._sent.clear()
        self.log("reconnected to %s: every row with a value is written once" % dev.serial)
        return True

    # --- the end -------------------------------------------------------------------------------------------------

    def close(self) -> str:
        """Close the shell and give the counters, one line per row; idempotent."""
        if self._shell is not None:
            _close(self._shell)
            self._shell = None
        self._closed = True
        return self.counters_text()

    def counters_text(self) -> str:
        lines = []
        for r in self.form.rows:
            c = self.counts[r.name]
            lines.append("%s %s %s: written %d, coalesced %d, failed %d, out of range %d%s"
                         % (r.name, r.prop, vm.format_id(r.prop_id), c.written, c.coalesced, c.failed,
                            c.out_of_range, "; unsupported, never written" if r.name in self.unsupported else ""))
        return "\n".join(lines)

    # --- the log -------------------------------------------------------------------------------------------------

    def _capped(self, key: str, kind: str, msg: str) -> None:
        """Log msg unless this key and kind logged within FAIL_LOG_S; say how many were held back."""
        now = self.clock.monotonic()
        k = (key, kind)
        last = self._logged.get(k)
        if last is not None and now - last < FAIL_LOG_S:
            self._held_back[k] = self._held_back.get(k, 0) + 1
            return
        held = self._held_back.pop(k, 0)
        self._logged[k] = now
        self.log(msg + ("" if not held else " (%d like it held back)" % held))

    def _log_unexpected(self, key: str, lines: Sequence[str]) -> None:
        for s in lines:
            if s:
                self._capped(key, "unexpected", "%s: unexpected output: %s" % (key, _printable(s[:LOG_TEXT_MAX])))
