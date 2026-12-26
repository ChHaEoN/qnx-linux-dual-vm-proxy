"""vhal_core.py -- the AAOS emulator bridge's sink: the start checks, the tick and the failure handling (sdv/aaos).

The sink keeps the latest value of each source path and, once per tick, writes each row whose converted value changed
through one persistent adb shell, as root, with the reference VHAL's debug `--set` (the bridge specification is in the
project's design notes). vhal_map.py holds the map, the conversions and the command text. This module runs no process
itself: it drives three interfaces, so that it can be tested on fakes and the CLI can give it the real adb.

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
line, and the sink reads to that tick's marker. A continuous row (the speeds and the
steering angle) is held until SPACING_S after the answer to its last write: CarService gives a reader no value that is
stamped too soon after the one before, and the VHAL never repeats one, so the reader would keep the value before a last
one that came too soon (a speed of a car that has stopped). The value held is the latest, and a row's age is that of the
value in the VHAL. A row is written when its `--set` printed the success line; any other
report, or none, counts as failed, is logged at most once per row per FAIL_LOG_S, and the value is not sent again until
it changes. A tick with nothing to write only drains the shell without waiting, at most DRAIN_MAX lines (the rest waits
for the next tick), which finds a shell that ended while nothing changed. Device text is logged in printable ASCII (any
other character as `?`), cut to LOG_TEXT_MAX, and each log line is capped as a failure is; empty lines are skipped.

THE BEAT. The cockpit app has to see at once, and by the row, that a value has stopped coming. So
after a tick's writes the sink names the rows that are current, in one broadcast through the same
shell (vhal_map.beat_command): every BEAT_S, and at once when the set changes; none is sent while there is none to name
but the one that says so. A row is current when its value was written, no later value of it was refused or failed, and
its source still speaks: a periodic path by a value at most FRESH_S old that is not one of a subscription's first ones
(marked initial, of any age); the hazard, written again every second but not judged by its age, by a stream not lost since its last value.
`source_down` ends them all.

THE BEAT'S END. A beat says until when its rows are current: VALUE_MAX_S after the oldest periodic value it names, by the
databroker's stamp of that value (offer's `age`). It says so in the Pi 5's own time since its boot, which the sink asks
right before each beat: the answer was read there at some moment between the question and the reply, and the sink takes
the reply's, so an error of the round trip makes the end earlier and never later. The app takes the rows off at that
moment by itself. So the sink, the link or the Orin may end at any time, and a beat may wait in the link as long as it
will: a value leaves the screen by its own age. A beat that names the hazard alone counts from its own making.

THE GUARD. The VHAL holds a row's last value for ever, marked available, so any other reader would take the speed and the
gear of a lost source for the car's. So each row of vhal_map.GUARDED has a limit on the device, the same VALUE_MAX_S after
the value's stamp, which a beat moves on for the rows it names. A small loop on the device, the guard, looks twice a second
and takes the value of a row that is past its limit away; CarService then calls the property not available. The guard runs
apart from the shell and from adbd's control group: it does so too when the sink, the link, adbd or the Orin has ended, and
again when the VHAL has restarted with its defaults. While a row is past its limit it also asks CarService to work out its
restrictions of use from the driving state it has: a CarService that starts while that state is unknown sets none by itself.
The first write of such a row through a shell, or after its source was silent, is preceded by a limit that is over already,
so a shell that ends between the write and the beat leaves nothing behind. The guard notes when it took a value away, and
the sink reads that with the time before each beat: it then writes the rows again. A guarded row whose value is not current
is not written. One guard runs; the sink starts it with each shell, and again when it has not looked for
vhal_map.GUARD_DEAD_CS. It runs until the device's next boot, and a value set by hand past a limit goes too: `setprop
debug.sdv.until 0` ends the limits.

THE FAILURES. No marker within ACK_TIMEOUT_S: the shell is killed. The shell ended: the same. Then the
reconnect path, every RECONNECT_S: `adb connect` for a network serial (the adb server may forget a network device when
it restarts or the board reboots), get-state, root, the boot (one probe), the VHAL's service, a new shell; after it every
row with a value is written, whatever was sent before, and for AGAIN_S again, one row a tick: a line that the killed shell left on
the device may still run there after the new shell's first one, and would leave an old value under a beat that names
it. The VHAL restarted while the shell lives: every VHAL_CHECK_S
the sink asks `dumpsys --pid` for the VHAL's process id through the shell, before the tick's writes; a changed id, or none
where there was one, takes the same path, since the new process holds its defaults. The reconnect was read on the board: one
`adb kill-server` and one reboot, each followed by the sink's reconnect; the reboot case relied on the board's address
restored by hand before the reconnect. The source lost (`source_lost`): nothing is
written in the place of the last values, the guard takes the speed and the gear away, the steering angle and the hazard light
stay, and the report gives the time since the last value. The end of the input
(`finish`): the sink ticks until every last value is written, for at most FINISH_S, and says when one is not. `close` (on SIGINT
or SIGTERM, from the CLI) closes the shell and gives the counters: per row written, coalesced, failed and out of range,
run output printed at exit, never a figure of a result.

Every rate, timeout and interval here is a design value. Standard library only, vhal_map and vhal_form.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Protocol, Sequence, Set, Tuple, TypeVar, Union

import vhal_form as vf
import vhal_map as vm

TICK_S = 0.1           # the design
ACK_TIMEOUT_S = 5.0    # the design
RECONNECT_S = 2.0      # the design
BOOT_WAIT_S = 300.0    # the design
BOOT_POLL_S = 2.0      # design: the boot is polled as often as the reconnect path tries
FAIL_LOG_S = 10.0      # the design: at most one log line per row and kind per this interval
LOG_TEXT_MAX = 200     # design: device text is logged cut to this many characters
VHAL_CHECK_S = 5.0     # design: how often the VHAL's process id is asked
FINISH_S = 15.0        # design: how long the end of the input waits for a reconnect to write the last values
DRAIN_MAX = 100        # design: an idle tick reads at most this many lines; the rest waits for the next tick

FRESH_S = 1.0          # design: how old a periodic source's last value may be for its rows to be named
VALUE_MAX_S = 1.8      # design: how old, by its stamp in the databroker, a periodic value may be on the app's screen. The way from the
#                        bus into the databroker and the app's drawing have the rest of the 2 s bound (sdv/aaos/README.md)
SPACING_S = 0.2        # design: a continuous row's writes are so far apart. CarService's own driving state and the app read at 5 Hz, and
#                        it drops a value stamped less than 95 % of a reader's period after the last (ContCarPropertyEventTracker)
SET_RETRY_S = 2.0      # design: how long after a --set that failed the same value is set again
AGAIN_S = 10.0         # design: how long after a reconnect the rows are set again, one a tick; two ACK_TIMEOUT_S
BEAT_S = 0.5           # design: with FRESH_S under VALUE_MAX_S, so one lost beat blanks no source that speaks each 0.1 s
ON_CHANGE_ONLY = frozenset({vm.ROW_BY_NAME["R6"].source})      # sources that speak on a change only

PID_ID = 0             # the marker id of the process id's question; no property has it
BEAT_ID = 1            # the marker id of the beat; no property has it
UPTIME_ID = 2          # the marker id of the question for the device's time since its boot; no property has it
GUARD_ID = 3           # the marker ids of the guard: its start, the two questions about it, and the rows' limits
CLEARED_ID = 4
LIMITS_ID = 5
GUARD_START_S = 3.0    # design: how often at most a guard that does not look is started anew
PID_LINE = re.compile(r"[0-9]{1,10}\Z")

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
                 meta: Optional[Union[str, Path]] = None, form: Optional[vf.Form] = None,
                 hide: Optional[Callable[[str], str]] = None) -> None:
        """hide: what no log line may show, taken out of a device's or a file's text while it is whole, before its cut."""
        self.device = device
        self._hide = hide if hide is not None else str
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
        self._vhal_pid: Optional[str] = None
        self._next_vhal = 0.0
        self._unwritten: Set[str] = set()       # rows whose last --set had no success line
        self._retry_at: Dict[str, float] = {}   # when each of them is set again
        self._next_set: Dict[str, float] = {}   # when a continuous row may be written again
        self._held: Set[str] = set()            # the rows whose latest value waits for that
        self._as_of: Dict[str, float] = {}      # when the source said the value that is in the VHAL, for each row
        self._again_until = 0.0                 # after a reconnect: the rows are set again up to then,
        self._again_i = 0                       # this one of the order next
        self._refused: Set[str] = set()         # rows whose last value was out of range
        self._heard: Dict[str, float] = {}      # when each source last spoke; empty again once the source is down
        self._beat: Tuple[str, ...] = ()        # the rows the last beat named
        self._next_beat = 0.0
        self._limits: Dict[str, int] = {}       # each guarded row's limit as the device has it, in 1/100 s since its boot
        self._cleared = ""                      # when the guard last took a value away, as the device said
        self._next_guard = 0.0

    @property
    def connected(self) -> bool:
        return self._shell is not None

    @property
    def settled(self) -> bool:
        """Every value offered has been written, through a shell that still lives."""
        return self._shell is not None and not self._pending and not self._unwritten and not self._held

    def _shown(self, text: str) -> str:
        """A device's or a file's text as a log line may show it: hidden first, so the cut leaves no part of what is hidden."""
        return _printable(self._hide(text)[:LOG_TEXT_MAX])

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
                              % (self.meta, "; ".join(self._shown(p) for p in problems)))
        dev = self._dev
        if not dev.tool_present():
            raise Refused("adb not found at %s" % dev.adb_path)
        if network and not dev.connect():
            raise Refused("adb connect %s failed: no device with serial %s" % (dev.serial, dev.serial))
        state = dev.get_state()
        if state != "device":
            raise Refused("no device with serial %s (get-state: %s)"
                          % (dev.serial, self._shown(repr(state))))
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
        self._start_guard(shell)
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

    def offer(self, path: str, value: object, initial: bool = False, age: Optional[float] = 0.0) -> None:
        """A source value. The latest per path is kept; one a tick has not taken yet is replaced and counted. initial: one
        of a subscription's first values, which may be of any age. age: how old it is by its own stamp; None: not known, or
        ahead of the clock, and then a periodic value is written and never current."""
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
        if path in ON_CHANGE_ONLY:
            self._heard[path] = self._last_value_t
        elif age is None:
            self._heard.pop(path, None)
        elif not initial:
            self._heard[path] = self._last_value_t - age

    def source_down(self) -> None:
        """The source's stream has ended: no row is current until its source speaks again."""
        self._heard.clear()

    def source_lost(self) -> str:
        """The source is lost. The guard ends the speed and the gear; this reports the time since the last value."""
        if self._last_value_t is None:
            msg = "source lost: no value has arrived yet; nothing is written"
        else:
            held = self._shell is not None and not self._unwritten and not self._held
            msg = "source lost: %.1f s since the last value; %s" % (
                self.clock.monotonic() - self._last_value_t,
                "the speed and the gear end on the device" if held else "the last values are not all written")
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
        if self._vhal_lost(shell):
            return
        self._write_rows(shell)
        if self._shell is not None:
            self._send_beat(self._shell)

    def _write_rows(self, shell: Shell) -> None:
        fresh = set(self._pending)
        self._latest.update(self._pending)
        self._pending.clear()
        writes: List[Tuple[vm.Row, vm.Value]] = []
        self._held.clear()
        now = self.clock.monotonic()
        over = ""
        if now < self._again_until:
            over = vm.ORDER[self._again_i % len(vm.ORDER)]
            self._again_i += 1
        for name in vm.ORDER:
            r = self.form.row(name)
            if name in self.unsupported or r.source not in self._latest:
                continue
            try:
                v = self._good[name] = vm.convert(r, self._latest[r.source])
                self._refused.discard(name)
            except vm.OutOfRange:
                self._refused.add(name)
                if r.source in fresh:
                    self.counts[name].out_of_range += 1
                if name not in self._good:
                    continue
                v = self._good[name]
            if name in vm.GUARDED and (name in self._refused or not self._speaks(r.source)):
                self._sent.pop(name, None)
                self._unwritten.discard(name)
                continue
            prev = self._sent.get(name)
            again = name in self._unwritten and self.clock.monotonic() >= self._retry_at[name]
            same = prev is not None and vm.same(prev, v)
            if same and not again:
                self._as_of[name] = self._heard.get(r.source, now)
                if name != over:
                    continue
            if now < self._next_set.get(name, now):
                if not same:
                    self._held.add(name)
                continue
            writes.append((r, v))
        if not writes:
            self._drain(shell)
            return
        new = [r.name for r, _v in writes if r.name in vm.GUARDED and r.name not in self._beat]
        if new:                                 # over already: only the beat gives a value its time
            self._limits.update(dict.fromkeys(new, 1))
            if self._ask(shell, [(LIMITS_ID, vm.limits_command(self._limits))]) is None:
                return
        self._seq += 1
        line = vm.shell_line(self._seq, [(r.prop_id, self.form.set_command(r, v)) for r, v in writes])
        for r, v in writes:
            self._sent[r.name] = v
            self._as_of[r.name] = self._heard.get(r.source, now)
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
            if outcome != "failed":             # with no answer it may be in the VHAL all the same
                self._space([r.name])
            if outcome == "ok":
                self.counts[r.name].written += 1
                self._unwritten.discard(r.name)
                continue
            self._unwritten.add(r.name)
            self._retry_at[r.name] = self.clock.monotonic() + SET_RETRY_S
            self.counts[r.name].failed += 1
            why = "failed to set" if outcome == "failed" else "no success line"
            self._capped(r.name, "failed", "%s %s %s: --set %s (%d failed so far); set again every SET_RETRY_S until it is in"
                         % (r.name, r.prop, vm.format_id(r.prop_id), why, self.counts[r.name].failed))
        if end != "done":
            self._lose(self._end_text(end))

    def _space(self, names: Iterable[str]) -> None:
        """The VHAL has set these rows by now, or taken their value away: a continuous one waits before its next value."""
        until = self.clock.monotonic() + SPACING_S
        self._next_set.update({n: until for n in names if vm.ROW_BY_NAME[n].change_mode == "CONTINUOUS"})

    def _speaks(self, source: str) -> bool:
        heard = self._heard.get(source)
        return heard is not None and (source in ON_CHANGE_ONLY or self.clock.monotonic() - heard <= FRESH_S)

    def current(self) -> Tuple[str, ...]:
        """The rows whose value in the VHAL is the source's own of now, in the map's order."""
        return tuple(r.name for r in self.form.rows if r.name in self._sent and r.name not in self._unwritten
                     and r.name not in self._refused and self._speaks(r.source))

    def _ask(self, shell: Shell, asked: Sequence[Tuple[int, str]]) -> Optional[Dict[int, List[str]]]:
        """The replies of (marker, command)s in one line through the shell; None when the shell was lost over it."""
        return self._exchange(shell, vm.shell_line(self._next_seq(), asked), [m for m, _c in asked])

    def _next_seq(self) -> int:
        self._seq += 1
        return self._seq

    def _exchange(self, shell: Shell, line: str, markers: Sequence[int]) -> Optional[Dict[int, List[str]]]:
        try:
            shell.send(line)
        except SHELL_ENDS:
            self._lose(self._end_text("ended"))
            return None
        segs, stray, end = self._read(shell, self._seq, markers)
        self._log_unexpected("idle", stray)
        if end != "done":
            self._lose(self._end_text(end))
            return None
        return segs

    def _start_guard(self, shell: Shell) -> bool:
        """Start the guard on the device; False when the shell was lost over it."""
        self._next_guard = self.clock.monotonic() + GUARD_START_S
        ids = [self.form.row(n).prop_id for n in vm.GUARDED]     # one that is unsupported has no limit
        return self._exchange(shell, vm.guard_line(self._next_seq(), GUARD_ID, self.form.service, ids), [GUARD_ID]) is not None

    def _send_beat(self, shell: Shell) -> None:
        rows = self.current()
        now = self.clock.monotonic()
        if rows == self._beat and (not rows or now < self._next_beat):
            return
        until = 0
        if rows:
            got = self._ask(shell, [(UPTIME_ID, vm.UPTIME_COMMAND), (GUARD_ID, "getprop " + vm.GUARD_ALIVE),
                                    (CLEARED_ID, "getprop " + vm.GUARD_CLEARED)])
            if got is None:
                return
            there = vm.uptime_ms(got.get(UPTIME_ID, []))
            if there is None:
                self._capped("beat", "uptime", "the device's time since its boot was not given: no beat is sent, and the app shows NO DATA")
                return
            took = self.clock.monotonic()
            spoken = {r.name: self._as_of[r.name] for r in self.form.rows if r.name in rows and r.source not in ON_CHANGE_ONLY}
            until = there + int((min(spoken.values(), default=now) + VALUE_MAX_S - took) * 1000)
            self._limits.update({n: max(1, (there + int((spoken[n] + VALUE_MAX_S - took) * 1000)) // 10)
                                 for n in vm.GUARDED if n in spoken})
            if not vm.guard_alive(got.get(GUARD_ID, []), there) and took >= self._next_guard:
                self._capped("guard", "gone", "no guard looks on the device: it is started again")
                if not self._start_guard(shell):
                    return
            cleared = " ".join(got.get(CLEARED_ID, [])).strip()
            if cleared != self._cleared:        # it took a value away, perhaps after this shell wrote it: each is set again
                self._cleared = cleared
                self._space(vm.GUARDED)
                self._sent = {n: v for n, v in self._sent.items() if n not in vm.GUARDED}
        self._beat, self._next_beat = rows, now + BEAT_S
        beat = [(BEAT_ID, vm.beat_command(rows, max(0, until)))]
        got = self._ask(shell, ([(LIMITS_ID, vm.limits_command(self._limits))] if rows else []) + beat)
        reply = None if got is None else got.get(BEAT_ID, [])
        if reply is not None and not any(line.startswith(vm.BEAT_SENT) for line in reply):
            self._capped("beat", "failed", "the beat to the cockpit app was not sent: %s" % self._shown(" ".join(reply).strip()))

    def _vhal_lost(self, shell: Shell) -> bool:
        """Ask the VHAL's process id when it is due; True when the VHAL has gone or restarted (or the shell has), which
        is then on the reconnect path. The first id after a connect is the one later ones are held against."""
        now = self.clock.monotonic()
        if now < self._next_vhal:
            return False
        self._next_vhal = now + VHAL_CHECK_S
        self._seq += 1
        try:
            shell.send(vm.shell_line(self._seq, [(PID_ID, "dumpsys --pid " + self.form.service)]))
        except SHELL_ENDS:
            self._lose(self._end_text("ended"))
            return True
        segs, stray, end = self._read(shell, self._seq, [PID_ID])
        self._log_unexpected("idle", stray)
        if end != "done":
            self._lose(self._end_text(end))
            return True
        pids = [t.strip() for t in segs.get(PID_ID, []) if PID_LINE.match(t.strip())]
        pid = pids[0] if len(pids) == 1 else None
        if self._vhal_pid is None:
            self._vhal_pid = pid
            if pid is None:
                self._capped("vhal", "pid", "the VHAL's process id was not given: a restart of it would not be seen")
            return False
        if pid == self._vhal_pid:
            return False
        self._lose("the VHAL is gone" if pid is None else "the VHAL has restarted")
        return True

    def finish(self, stop: Callable[[], bool] = lambda: False) -> bool:
        """The input has ended: tick until every last value is written, for at most FINISH_S while the link is down
        or a value waits for its spacing. A row the VHAL does not take is not waited for. False, and a log line, when a last
        value is not written."""
        deadline = self.clock.monotonic() + FINISH_S
        asked = False
        self._next_vhal = self.clock.monotonic()
        while True:
            self.tick()
            if self.settled:
                return True
            if self._shell is None:
                asked = False
            elif self._held:                    # it goes out within SPACING_S; the deadline bounds this wait too
                pass
            elif asked:
                break
            else:                               # a set with no success: the VHAL itself may have gone
                asked = True
                self._next_vhal = self.clock.monotonic()
                continue
            if stop() or self.clock.monotonic() >= deadline:
                break
            self.clock.sleep(TICK_S)
        self.log("the last values are not all written: %s"
                 % (", ".join(n for n in vm.ORDER if n in self._unwritten | self._held) if self._shell is not None else "no link to the VHAL"))
        return False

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
        self._vhal_pid = None
        self._next_vhal = 0.0
        self._beat = ()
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
        # The device may have booted since, with the VHAL's own defaults: a row that had a value is over until it is written.
        self._limits = {n: 1 for n in vm.GUARDED if n in self._good}
        if not self._start_guard(self._shell) or \
                self._limits and self._ask(self._shell, [(LIMITS_ID, vm.limits_command(self._limits))]) is None:
            return False
        self._sent.clear()
        self._cleared = ""
        self._again_until, self._again_i = self.clock.monotonic() + AGAIN_S, 0
        self.log("reconnected to %s: every row with a value is written, and again for AGAIN_S" % dev.serial)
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
                self._capped(key, "unexpected", "%s: unexpected output: %s" % (key, self._shown(s)))
