"""vhal_sink.py -- the AAOS emulator bridge's CLI: the sink on the real adb, fed by the tap or by a witness log (sdv/aaos).

Standard library only, in WSL's own python3; it drives vhal_core.Sink (the start checks, the tick, the failures) with
vhal_map's map and command text, and gives them the real adb (the bridge specification is in the project's design
notes):

    vhal_tap.py's lines | python3 sdv/aaos/vhal_sink.py [--form F] [--serial S] [--adb PATH] [--meta FILE] [--per-tick-shell]
    python3 sdv/aaos/vhal_sink.py --from-witness FILE [--form F] [--serial S] [--adb PATH] [--meta FILE] [--per-tick-shell]
    either with --form board --serial-file F in place of --serial S

THE FORM (vhal_form.py). `--form emulator` (the default, SERIAL by default emulator-5554) or `--form board`, which
takes `--serial HOST:PORT` only (the board's adb address in `adb connect` form). `--meta FILE` (the image's own
vehicle-types-meta.json) is optional in both forms; in the board form the start check's `--get` of each supported row
stands in for it (vhal_core, THE START). A serial of neither kind, or one the form does not take, is a usage error,
and so is a serial at an IPv4 address with no `--form`: it may be the board (vhal_form.resolve). The board form is
refused, exit 1, before any adb call while a value of its table is unset (vhal_form.BOARD, read on the board). The first
log line names the form and SERIAL.

THE SERIAL FILE. `--serial-file F`, in the board form only and never beside --serial, takes SERIAL from a file of this
user's (read_serial_file: a regular file, no link, of this user's only, one IPv4 HOST:PORT line), read once at the
start; a fault of the file refuses the start, exit 1, naming no value. SERIAL then reaches adb in the environment
(ANDROID_SERIAL, which adb reads when no -s is given; orin-adb passes it into the container by name), so no command
line but `adb connect`'s names it, and the first log line says `the serial file`. vhal_core's start refusals still name
SERIAL, so the log may hold it.

vhal_launch.py runs the first form as its own pipe, never through PowerShell, whose pipes re-encode text; it hands
the sink `--ready-fd N`, a pipe on which the sink writes one byte once its start checks have passed, and starts the tap
only then. Neither form run directly checks the rule of where the bridge runs (the CARLA check included): the launcher
checks it, at its start, for the live mode it starts; in the file mode and in a sink run by hand the rule is the
operator's.

THE TWO MODES
  live (stdin): each line is one record of the tap (vhal_tap.py): a value is offered to the sink; a stream-ended or
  subscription-error line is the source lost (the speed and the gear end on the device, the rest is held, and the sink says how long
  since the last value), logged at most once per vhal_core.FAIL_LOG_S with the number of such lines held back; the end of
  stdin writes what is pending, reports the source lost and ends the run. A line that is not a record of the tap is
  skipped and counted, never offered; a line longer than LINE_MAX is one such line. A terminal on stdin is refused: the
  tap is piped in. The sink starts (and its start checks pass) before stdin is read. A value's age is this host's wall
  clock less its `ts`; without one, or with one ahead of that clock, its age is not known and its row is never current.
  file (--from-witness FILE): a finished run's witness log (vss-witness.jsonl, sdv/stack/witness.py's records)
  replayed with neither Docker nor the databroker. Its value records of the map's sources are offered in file order,
  each when the replay's clock has run its t less the first such record's t (a t that goes back is due at once, never
  before the record ahead of it). Records that are not value events, lines that are not JSON objects, values of paths
  that are not sources and value records without a path, a value or a numeric t are skipped and counted. The witness
  logs the CAN-fed paths only, so R6 has no source in this mode: each row whose source the file lacks is named at the
  start and never written. A file that cannot be read, or holds no value of a source, is refused before any adb call.
  After the last record one more tick writes the last values; the run then ends. The VHAL holds
  the steering angle and the hazard; the speed and the gear end on the device (vhal_core, THE GUARD).

THE REAL ADB (vhal_core's Device and Shell). AdbDevice runs `adb -s SERIAL ...` (adb.exe through WSL interop; --adb,
or SDV_AAOS_ADB, or `adb.exe` on PATH): get-state; root, then wait-for-device and `shell id -u`, which must answer 0
(a `user` build refuses root); `shell getprop sys.boot_completed`; `shell dumpsys -l`. A network serial (HOST:PORT) is
also connected, `adb connect HOST:PORT` (no `-s`), which must answer the line `connected to HOST:PORT` or `already
connected to HOST:PORT` of that serial, never another device's; after
`adb root`, whose restart of adbd may drop the connection (`adb root` ran in each of the board form's sink runs;
whether adbd restarted or the connection dropped there was not read), it is connected again, up to ROOT_CONNECT_TRIES
times ROOT_CONNECT_GAP_S apart, before wait-for-device. Each call is bounded by
ADB_CALL_S (wait-for-device by ROOT_WAIT_S); one that times out raises, and the Sink names it. The persistent shell is
`adb -s SERIAL shell` with pipes (AdbShell): one reader thread cuts its output at each LF (a CR stays; the Sink strips
it), and the end of its output is the shell's end. With --per-tick-shell each tick's line is one
`adb -s SERIAL shell <line>` instead (OneShotShell, the specification's fallback), bounded by vhal_core.ACK_TIMEOUT_S;
an adb that fails or times out ends that shell, and the Sink's reconnect path takes over.

THE END. SIGINT, SIGTERM or SIGHUP ends the loop; the shell is closed and the counters (per row written, coalesced,
failed, out of range) are printed on stdout: run output, never a figure of a result. The handlers are set before the
start: a signal during the start refuses it at the boot's poll (exit 1), or ends the run once the start is done (exit
0, with the counters). Exit 0 at the end of a run, 1 on a refusal (its reason on stderr), 2 on a usage error. Every log
line goes to stderr.

DESIGN VALUES: POLL_S (the loop's longest wait), LINE_MAX, READ_CHUNK, DRAIN_IN_MAX (lines read between two ticks),
ADB_CALL_S, ROOT_WAIT_S, ROOT_CONNECT_TRIES, ROOT_CONNECT_GAP_S; vhal_core's TICK_S, ACK_TIMEOUT_S, RECONNECT_S,
BOOT_WAIT_S.

Does not demonstrate: adb.exe's line ends on a device, or the per-tick form on a device; a restart of adbd by
`adb root` over the network, or a connection it dropped (neither read on the board); the board's adb port across a
reboot without its address restored by hand; anything on the board beyond the board form's runs (README, What this does
not demonstrate); that every value reached the VHAL (values are coalesced by design); that the replay keeps the drive's
timing (it paces by t on this host's clock, and no timing is claimed).
"""
from __future__ import annotations

import argparse
import errno
import json
import math
import os
import queue
import shutil
import signal
import stat
import subprocess
import sys
import threading
import time
from typing import Any, Callable, Dict, IO, List, Optional, Sequence, Tuple, Union

sys.dont_write_bytecode = True     # no __pycache__ beside the modules it imports
import vhal_core as vc  # noqa: E402
import vhal_form as vf  # noqa: E402
import vhal_map as vm  # noqa: E402

POLL_S = 0.02          # design: the loop waits at most this long for input before it looks at the tick
LINE_MAX = 4096        # design: a tap line is far shorter; a longer one is skipped
READ_CHUNK = 65536     # design: the most stdin's reader takes in one read
DRAIN_IN_MAX = 1000    # design: input lines taken between two looks at the tick
ADB_CALL_S = 30.0      # design: one adb call
ROOT_WAIT_S = 60.0     # design: wait-for-device after `adb root` restarts adbd
ROOT_CONNECT_TRIES = 5      # design: connects of a network serial after `adb root`, before wait-for-device
ROOT_CONNECT_GAP_S = 1.0    # design: the wait between two of them
CONNECTED = ("connected to ", "already connected to ")   # adb's answers to a connect that holds
ADB_ENV = "SDV_AAOS_ADB"
DEFAULT_SERIAL = "emulator-5554"   # the emulator's first console port's serial
SERIAL_ENV = "ANDROID_SERIAL"      # adb's own variable: the serial of a call that gives no -s
FILE_DEVICE = "the serial file's device"
SERIAL_FILE_MAX = 64               # design: bytes; one IPv4 HOST:PORT line is shorter


class _Mark:
    def __init__(self, name: str) -> None:
        self.name = name

    def __repr__(self) -> str:
        return self.name


EOF = _Mark("EOF")            # stdin has ended
TOO_LONG = _Mark("TOO_LONG")  # a line longer than LINE_MAX, dropped to its LF

Line = Union[bytes, str, _Mark]
Runner = Callable[[Sequence[str], float], Tuple[int, str]]


def _printable(text: str) -> str:
    return "".join(c if " " <= c <= "~" else "?" for c in text)


def adb_path_of(option: Optional[str]) -> str:
    """--adb, else SDV_AAOS_ADB, else `adb.exe` (looked up on PATH)."""
    return option or os.environ.get(ADB_ENV) or "adb.exe"


# --- the serial file -------------------------------------------------------------------------------------------------

def read_serial_file(path: Union[str, "os.PathLike[str]"]) -> str:
    """The board's adb address from its file: a regular file, not through a link, this user's own and only (no group or
    other bit), holding one IPv4 HOST:PORT line (a final LF or none). vhal_form.FormRefused else, naming no value."""
    try:
        fd = os.open(str(path), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except OSError as exc:
        why = {errno.ENOENT: "is missing", errno.ELOOP: "is a link"}.get(exc.errno or 0, "cannot be opened")
        raise vf.FormRefused("the serial file " + why) from None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise vf.FormRefused("the serial file is not a regular file")
        if st.st_uid != os.getuid():
            raise vf.FormRefused("the serial file is not the login's own")
        if st.st_mode & 0o077:
            raise vf.FormRefused("the serial file's mode is %04o: it must be its owner's only (0600)" % stat.S_IMODE(st.st_mode))
        data = os.read(fd, SERIAL_FILE_MAX + 1)
    except OSError:
        raise vf.FormRefused("the serial file cannot be read") from None
    finally:
        os.close(fd)
    serial = (data[:-1] if data.endswith(b"\n") else data).decode("ascii", "replace")
    if len(data) > SERIAL_FILE_MAX or not vf.needs_form(serial):
        raise vf.FormRefused("the serial file is not one IPv4 HOST:PORT line")
    return serial


# --- the real adb ----------------------------------------------------------------------------------------------------

def _run(argv: Sequence[str], timeout: float, env: Optional[Dict[str, str]] = None) -> Tuple[int, str]:
    """One adb call: its exit status and its output (stdout, then stderr), decoded with every byte kept."""
    p = subprocess.run(list(argv), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                       timeout=timeout, check=False, env=env)
    return p.returncode, p.stdout.decode("utf-8", "replace")


class AdbShell:
    """`adb -s SERIAL shell` with pipes; one reader thread cuts its output into lines."""

    def __init__(self, proc: Any) -> None:
        self.proc = proc
        self._q: "queue.Queue[Union[bytes, _Mark]]" = queue.Queue()
        self._eof = False
        self._closed = False
        t = threading.Thread(target=self._reader, name="vhal-shell-reader", daemon=True)
        t.start()

    def _reader(self) -> None:
        try:
            for raw in iter(self.proc.stdout.readline, b""):
                self._q.put(raw)
        except (OSError, ValueError):
            pass
        self._q.put(EOF)

    def send(self, line: str) -> None:
        if self._eof or self._closed or self.proc.poll() is not None:
            raise vc.ShellEnded("the shell has ended")
        try:
            self.proc.stdin.write(line.encode("ascii"))
            self.proc.stdin.flush()
        except ValueError:               # a write to a closed pipe object
            raise vc.ShellEnded("the shell's input is closed") from None

    def readline(self, timeout: float) -> Optional[str]:
        if self._eof:
            raise vc.ShellEnded("EOF")
        try:
            item = self._q.get(timeout=timeout) if timeout > 0 else self._q.get_nowait()
        except queue.Empty:
            return None
        if isinstance(item, _Mark):
            self._eof = True
            raise vc.ShellEnded("EOF")
        text = item.decode("ascii", "replace")
        return text[:-1] if text.endswith("\n") else text

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            if self.proc.poll() is None:
                self.proc.kill()
            self.proc.wait(timeout=ADB_CALL_S)
        except (OSError, subprocess.TimeoutExpired):
            pass


class OneShotShell:
    """The per-tick fallback: each line one `adb -s SERIAL shell <line>`; its output is read back line by line."""

    def __init__(self, run: Runner, prefix: Sequence[str]) -> None:
        self.run = run
        self.prefix = list(prefix)
        self._out: List[str] = []
        self._ended = False

    def send(self, line: str) -> None:
        if self._ended:
            raise vc.ShellEnded("the shell has ended")
        try:
            rc, text = self.run(self.prefix + ["shell", line.rstrip("\n")], vc.ACK_TIMEOUT_S)
        except (OSError, subprocess.SubprocessError) as exc:
            self._ended = True
            raise vc.ShellEnded("adb shell failed: %s" % exc.__class__.__name__) from None
        lines = text.split("\n")
        if lines and lines[-1] == "":
            lines.pop()
        self._out.extend(lines)
        if rc != 0:
            self._ended = True

    def readline(self, timeout: float) -> Optional[str]:
        if self._out:
            return self._out.pop(0)
        if self._ended:
            raise vc.ShellEnded("adb shell ended")
        return None

    def close(self) -> None:
        self._ended = True


class AdbDevice:
    """vhal_core's Device over `adb -s SERIAL`, or, with serial_by_env, over `adb` with SERIAL in ANDROID_SERIAL (only
    `adb connect`, which does not read it, still names it). `run` and `popen` stand in for subprocess in the tests."""

    def __init__(self, adb_path: str, serial: str, run: Optional[Runner] = None, popen: Optional[Callable[..., Any]] = None,
                 per_tick: bool = False, sleep: Callable[[float], None] = time.sleep, serial_by_env: bool = False) -> None:
        self.adb_path = adb_path
        self.serial = serial
        self._env = dict(os.environ, **{SERIAL_ENV: serial}) if serial_by_env else None
        self._run: Runner = run or (lambda argv, timeout: _run(argv, timeout, self._env))
        self._popen = popen or subprocess.Popen
        self.per_tick = per_tick
        self._sleep = sleep

    def _pre(self) -> List[str]:
        return [self.adb_path] if self._env is not None else [self.adb_path, "-s", self.serial]

    def _adb(self, *args: str, timeout: float = ADB_CALL_S) -> Tuple[int, str]:
        return self._run(self._pre() + list(args), timeout)

    def tool_present(self) -> bool:
        if os.path.isfile(self.adb_path):
            return True
        return os.sep not in self.adb_path and "/" not in self.adb_path and shutil.which(self.adb_path) is not None

    def connect(self) -> bool:
        """`adb connect HOST:PORT`, a server command, so without `-s`: True when adb answers it connected."""
        rc, text = self._run([self.adb_path, "connect", self.serial], ADB_CALL_S)
        held = [prefix + self.serial for prefix in CONNECTED]       # a line naming this serial, never another device
        return rc == 0 and any(ln.strip() in held for ln in text.splitlines())

    def get_state(self) -> str:
        rc, text = self._adb("get-state")
        return text.strip() if rc == 0 else " ".join(text.split())

    def root(self) -> bool:
        self._adb("root")
        if vf.is_network(self.serial):
            for i in range(ROOT_CONNECT_TRIES):
                if i:
                    self._sleep(ROOT_CONNECT_GAP_S)
                if self.connect():
                    break
        self._adb("wait-for-device", timeout=ROOT_WAIT_S)
        rc, text = self._adb("shell", "id", "-u")
        return rc == 0 and text.strip() == "0"

    def boot_completed(self) -> bool:
        rc, text = self._adb("shell", "getprop", "sys.boot_completed")
        return rc == 0 and text.strip() == "1"

    def services(self) -> List[str]:
        rc, text = self._adb("shell", "dumpsys", "-l")
        return text.splitlines() if rc == 0 else []

    def open_shell(self) -> vc.Shell:
        if self.per_tick:
            return OneShotShell(self._run, self._pre())
        kw: Dict[str, Any] = {} if self._env is None else {"env": self._env}
        proc = self._popen(self._pre() + ["shell"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, bufsize=0, **kw)
        return AdbShell(proc)


class RealClock:
    def monotonic(self) -> float:
        return time.monotonic()

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)


class StartClock:
    """The sink's clock: while `starting`, a wait after a stop signal refuses the start instead of sleeping."""

    def __init__(self, clock: Any, stopping: List[int]) -> None:
        self.clock = clock
        self.stopping = stopping
        self.starting = True

    def monotonic(self) -> float:
        return float(self.clock.monotonic())

    def sleep(self, seconds: float) -> None:
        if self.starting and self.stopping:
            raise vc.Refused("stopped during the start")
        self.clock.sleep(seconds)


STOP_SIGNALS = tuple(s for s in (signal.SIGTERM, signal.SIGINT, getattr(signal, "SIGHUP", None)) if s is not None)


# --- the live mode ---------------------------------------------------------------------------------------------------

def stdin_reader(stream: IO[bytes]) -> Callable[[float], Optional[Line]]:
    """A reader thread on stream; the function it returns gives the next line, None when none came within its timeout,
    TOO_LONG for a line longer than LINE_MAX (its LF included), and EOF at the end.

    A stream with a file descriptor is read with os.read on that descriptor, never through the stream's buffer: a
    daemon thread blocked inside the buffer's read holds its lock, and the interpreter's exit then aborts on it (a stop
    signal while the tap still runs). A stream without one (a test's) is read with its own read1."""
    q: "queue.Queue[Line]" = queue.Queue()
    try:
        fd: Optional[int] = stream.fileno()
    except (OSError, ValueError, AttributeError):
        fd = None

    def chunk() -> bytes:
        if fd is not None:
            return os.read(fd, READ_CHUNK)
        read1 = getattr(stream, "read1", None)
        return bytes(read1(READ_CHUNK) if read1 is not None else stream.read(READ_CHUNK))

    def reader() -> None:
        dropping = False
        buf = b""
        try:
            while True:
                data = chunk()
                if not data:
                    break
                parts = (buf + data).split(b"\n")
                buf = parts.pop()
                for part in parts:
                    if dropping:
                        dropping = False        # the LF that ends a line too long
                        continue
                    if len(part) >= LINE_MAX:
                        q.put(TOO_LONG)
                        continue
                    q.put(part + b"\n")
                if len(buf) >= LINE_MAX:
                    if not dropping:
                        dropping = True
                        q.put(TOO_LONG)
                    buf = b""
        except (OSError, ValueError):
            pass
        finally:
            if buf and not dropping:
                q.put(buf)                      # a last line with no LF
            q.put(EOF)                          # whatever ended the read, the run sees the end of its input

    threading.Thread(target=reader, name="vhal-stdin-reader", daemon=True).start()

    def get(timeout: float) -> Optional[Line]:
        try:
            return q.get(timeout=timeout) if timeout > 0 else q.get_nowait()
        except queue.Empty:
            return None
    return get


def age_of(ts: Any, now: float) -> Optional[float]:
    """How old a value stamped ts is at now, both on the wall clock; None for no stamp, or one ahead of the clock."""
    if isinstance(ts, bool) or not isinstance(ts, (int, float)) or not math.isfinite(ts) or ts > now:
        return None
    return now - ts


class Feed:
    """The tap's lines into the sink. A source-lost line (stream-ended, subscription-error) is logged, and the sink
    told, at most once per vhal_core.FAIL_LOG_S on clock (that its rows are no longer current it is told each time); the
    next one logged says how many were held back. flush(), once per pass of the live loop, logs a held one with no value
    after it once its FAIL_LOG_S has passed, so a loss is not hidden by the cap; summary() says how many were still held at the end."""

    def __init__(self, sink: Any, log: Callable[[str], None], clock: Optional[vc.Clock] = None,
                 wall: Callable[[], float] = time.time) -> None:
        self.sink = sink
        self.wall = wall
        self.log = log
        self.clock: vc.Clock = clock if clock is not None else RealClock()
        self.skipped = 0
        self._lost_logged: Optional[float] = None
        self._lost_held = 0
        self._lost_open = False     # a held source-lost line with no value after it

    def line(self, raw: Line) -> None:
        rec: Any = None
        if not isinstance(raw, _Mark):
            try:
                rec = json.loads(raw)
            except ValueError:
                rec = None
        if not isinstance(rec, dict) or not isinstance(rec.get("event"), str):
            self._skip(raw)
            return
        event = rec["event"]
        if event == "value":
            if not isinstance(rec.get("path"), str) or rec["path"] not in vm.SOURCES or "value" not in rec:
                self._skip(raw)
                return
            self._lost_open = False
            self.sink.offer(rec["path"], rec["value"], initial=rec.get("initial") is True, age=age_of(rec.get("ts"), self.wall()))
        elif event in ("stream-ended", "subscription-error"):
            self.sink.source_down()
            now = self.clock.monotonic()
            if self._lost_logged is not None and now - self._lost_logged < vc.FAIL_LOG_S:
                self._lost_open = True
                self._lost_held += 1
                return
            held, self._lost_held, self._lost_logged = self._lost_held, 0, now
            self._lost_open = False
            code = rec.get("code")
            self.log("tap: %s%s%s" % (event, "" if code is None else " (%s)" % _printable(str(code))[:vc.LOG_TEXT_MAX],
                                      "" if not held else " (%d source-lost lines held back)" % held))
            self.sink.source_lost()
        elif event == "stop":
            self.log("tap: stopped")

    def _skip(self, raw: Line) -> None:
        self.skipped += 1
        if self.skipped == 1:
            text = raw.name if isinstance(raw, _Mark) else (raw.decode("ascii", "replace") if isinstance(raw, bytes) else raw)
            self.log("skipped an input line that is not a record of the tap: %s"
                     % _printable(text.rstrip("\r\n"))[:vc.LOG_TEXT_MAX])

    def flush(self) -> None:
        """Log a held source-lost line with no value after it once FAIL_LOG_S has passed since the last one logged."""
        if not self._lost_open or self._lost_logged is None:
            return
        now = self.clock.monotonic()
        if now - self._lost_logged >= vc.FAIL_LOG_S:
            held, self._lost_held, self._lost_logged, self._lost_open = self._lost_held, 0, now, False
            self.log("tap: %d source-lost lines held back" % held)
            self.sink.source_lost()

    def summary(self) -> None:
        if self.skipped:
            self.log("%d input lines skipped (not a record of the tap)" % self.skipped)
        if self._lost_held:
            self.log("%d source-lost lines held back at the end" % self._lost_held)


def run_live(sink: Any, get: Callable[[float], Optional[Line]], clock: vc.Clock, stop: Callable[[], bool],
             log: Callable[[str], None]) -> int:
    """Feed the tap's lines to the sink and tick it, until stdin ends or stop() says so. 1 when stdin ended and the last
    values are not all written."""
    feed = Feed(sink, log, clock)
    try:
        while not stop():
            item = get(POLL_S)
            n = 0
            while item is not None:
                if item is EOF:
                    written = sink.finish(stop)
                    log("the tap's output has ended")
                    sink.source_lost()
                    return 0 if written or stop() else 1
                feed.line(item)
                n += 1
                if n >= DRAIN_IN_MAX:
                    break
                item = get(0.0)
            feed.flush()
            sink.maybe_tick()
        return 0
    finally:
        feed.summary()


# --- the file mode ---------------------------------------------------------------------------------------------------

class WitnessError(Exception):
    """The witness log cannot be replayed."""


class Witness:
    def __init__(self, records: List[Tuple[float, str, Any]], skipped: Dict[str, int]) -> None:
        self.records = records      # (due, path, value): due in seconds after the replay's start
        self.skipped = skipped


def load_witness(path: Union[str, "os.PathLike[str]"]) -> Witness:
    """The value records of the map's sources in a witness log, each with the time it is due, and what was skipped."""
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError as exc:
        raise WitnessError("the witness log %s cannot be read: %s" % (path, exc.__class__.__name__)) from None
    skipped = {"not_json": 0, "not_value": 0, "other_path": 0, "malformed": 0}
    found: List[Tuple[float, str, Any]] = []
    for raw in data.split(b"\n"):
        if not raw.strip():
            continue
        try:
            rec = json.loads(raw)
        except ValueError:
            rec = None
        if not isinstance(rec, dict):
            skipped["not_json"] += 1
            continue
        if rec.get("event") != "value":
            skipped["not_value"] += 1
            continue
        p, t = rec.get("path"), rec.get("t")
        if not isinstance(p, str) or "value" not in rec or isinstance(t, bool) or not isinstance(t, (int, float)) \
                or not math.isfinite(t):
            skipped["malformed"] += 1
            continue
        if p not in vm.SOURCES:
            skipped["other_path"] += 1
            continue
        found.append((float(t), p, rec["value"]))
    if not found:
        raise WitnessError("no value of the map's sources in the witness log %s" % path)
    t0 = found[0][0]
    due = 0.0
    records = []
    for t, p, v in found:
        due = max(due, t - t0)
        records.append((due, p, v))
    return Witness(records, skipped)


def no_source_rows(w: Witness) -> List[vm.Row]:
    have = {p for _d, p, _v in w.records}
    return [r for r in vm.ROWS if r.source not in have]


def run_file(sink: Any, w: Witness, clock: vc.Clock, stop: Callable[[], bool], log: Callable[[str], None]) -> int:
    """Offer the witness log's values, each when due, ticking the sink, then tick on until the last values are written. 1
    when they are not all written."""
    start = clock.monotonic()
    recs = [(start + due, p, v) for due, p, v in w.records]     # absolute: a wait is never below the clock's resolution
    i = 0
    while not stop():
        now = clock.monotonic()
        while i < len(recs) and recs[i][0] <= now:
            sink.offer(recs[i][1], recs[i][2])
            i += 1
        ticked = sink.maybe_tick()
        if i >= len(recs):
            if ticked:
                if sink.finish(stop):
                    log("the witness log is replayed to its end: the speed and the gear end on the device")
                    return 0
                return 0 if stop() else 1
            wait = POLL_S
        else:
            wait = min(POLL_S, recs[i][0] - now)
        if wait > 0:
            clock.sleep(wait)
    return 0


# --- the CLI ---------------------------------------------------------------------------------------------------------

def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="vhal_sink.py", description="The AAOS bridge's sink (sdv/aaos).")
    ap.add_argument("--form", choices=vf.FORMS, default=None,
                    help="the emulator's form (the default for an emulator's serial) or the board's, which takes "
                         "--serial HOST:PORT only; a serial at an IPv4 address needs it named")
    ap.add_argument("--serial", default=None,
                    help="the adb serial: the emulator's (default %s) or HOST:PORT in adb connect form" % DEFAULT_SERIAL)
    ap.add_argument("--serial-file", default=None, metavar="F",
                    help="with --form board, in place of --serial: a file of this user's only holding the HOST:PORT line")
    ap.add_argument("--adb", default=None, help="adb's path (default: $%s, else adb.exe on PATH)" % ADB_ENV)
    ap.add_argument("--meta", default=None, help="the image's types-meta JSON: the start is refused when the table disagrees")
    ap.add_argument("--from-witness", default=None, metavar="FILE", help="replay a finished run's witness log instead of stdin")
    ap.add_argument("--per-tick-shell", action="store_true", help="one adb shell per tick instead of the persistent shell")
    ap.add_argument("--ready-fd", type=int, default=None, metavar="N",
                    help="write one byte to fd N once the start checks have passed, then close it (vhal_launch.py)")
    return ap


def _ready(fd: Optional[int], ok: bool) -> None:
    if fd is None:
        return
    try:
        if ok:
            os.write(fd, b"1")
    except OSError:
        pass
    try:
        os.close(fd)
    except OSError:
        pass


def main(argv: Optional[Sequence[str]] = None, device: Any = None, clock: Any = None, stdin: Optional[IO[bytes]] = None,
         out: Optional[IO[str]] = None, err: Optional[IO[str]] = None, install_signals: bool = True) -> int:
    ap = parser()
    args = ap.parse_args(argv)
    by_file = args.serial_file is not None
    if by_file and (args.serial is not None or args.form != "board"):
        ap.error("--serial-file stands in place of --serial, with --form board")
    form_name, serial = "board", ""
    if not by_file:
        try:
            form_name, serial = vf.resolve(args.form, args.serial, DEFAULT_SERIAL)
        except vf.FormRefused as exc:
            ap.error(str(exc))
    out = out if out is not None else sys.stdout
    err = err if err is not None else sys.stderr

    def hide(text: str) -> str:
        if by_file and serial:           # the serial file's address in no line, whatever text it came in
            text = text.replace(serial, FILE_DEVICE).replace(serial.rsplit(":", 1)[0], FILE_DEVICE)
        return text

    def log(msg: str) -> None:
        print("vhal_sink: " + hide(msg), file=err, flush=True)

    def dated(msg: str) -> None:
        log("%s [%s]" % (msg, time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())))

    try:
        form = vf.form_named(form_name)
        if by_file:
            serial = read_serial_file(args.serial_file)
    except vf.FormRefused as exc:
        log("refused: %s" % exc)
        _ready(args.ready_fd, False)
        return 1
    log("form %s on %s" % (form.name, "the serial file" if by_file else serial))

    clock = clock if clock is not None else RealClock()
    witness: Optional[Witness] = None
    if args.from_witness is not None:
        try:
            witness = load_witness(args.from_witness)
        except WitnessError as exc:
            log("refused: %s" % _printable(str(exc)))
            return 1
        log("the witness log: %d values of the map's sources; skipped: %s"
            % (len(witness.records), ", ".join("%s %d" % kv for kv in sorted(witness.skipped.items()))))
        for r in no_source_rows(witness):
            log("%s %s %s: no source in this file%s; not written in the file mode"
                % (r.name, r.prop, vm.format_id(r.prop_id),
                   " (the witness logs the CAN-fed paths only)" if r.name == "R6" else ""))
    elif stdin is None:
        if sys.stdin is None or sys.stdin.isatty():
            log("refused: stdin is a terminal: pipe the tap into it (vhal_launch.py does), or name --from-witness FILE")
            return 1
        stdin = sys.stdin.buffer
    if device is None:
        by_env: Dict[str, Any] = {"serial_by_env": True} if by_file else {}     # with --serial the call is as it was
        device = AdbDevice(adb_path_of(args.adb), serial, per_tick=args.per_tick_shell, **by_env)
    stopping: List[int] = []
    old: Dict[int, Any] = {}
    if install_signals:
        for s in STOP_SIGNALS:
            old[s] = signal.signal(s, lambda n, _f: stopping.append(n))
    try:
        start_clock = StartClock(clock, stopping)
        sink = vc.Sink(device, start_clock, dated, meta=args.meta, form=form, hide=hide)
        try:
            sink.start()
        except vc.Refused as exc:
            log("refused: %s" % exc)
            _ready(args.ready_fd, False)
            return 1
        start_clock.starting = False
        _ready(args.ready_fd, not stopping)
        try:
            if witness is not None:
                rc = run_file(sink, witness, start_clock, lambda: bool(stopping), log)
            else:
                assert stdin is not None
                rc = run_live(sink, stdin_reader(stdin), start_clock, lambda: bool(stopping), dated)
        finally:
            print(sink.close(), file=out, flush=True)
        return rc
    finally:
        for s, h in old.items():
            signal.signal(s, h)


if __name__ == "__main__":
    sys.exit(main())
