"""AAOS emulator bridge: the tap, file mode, launcher and CLI (sdv/aaos; the bridge specification is in the
project's design notes).

What is tested, and how:

- The tap, vhal_tap.py, driven by fake grpc and kuksa.val.v2 modules handed in as sdv/connector/source.py's
  GrpcStream takes them: one Subscribe on exactly the map's five source paths, buffer_size 500 and wait_for_ready; one
  JSON line per value on stdout, in the witness's value record shape; the first response of every stream written first
  and marked initial; a datapoint with no value and a path not asked for dropped; a stream that ends, fails with an
  RpcError or fails otherwise reported by one line and opened again after RETRY_S (one second); a stop that cancels
  the call ends it without an error line; a closed stdout ends it; a stop signal that lands while the tap holds its lock
  still ends it (in a child process, bounded); its usage; its imports (the standard library at the top, grpc and kuksa
  only inside main, nothing of sdv/aaos: it runs alone in the recorder image).
- The live mode: vhal_sink.run_live on a fake sink and a scripted stdin on a fake clock: each value offered,
  ticks on time, a stream-ended or subscription-error line reported as the source lost, the end of stdin the
  same and the end of the run, lines that are not records counted and skipped; the same end to end on the real Sink
  over a fake adb that answers every command with its success line; the stdin reader cutting lines alike on a pipe's
  descriptor (read with os.read) and on a stream, and giving the end whatever ends its read.
- The file mode: a small witness log written here, paced by its records' t on a fake clock; records that are
  not value events, lines that are not JSON, values of paths that are not sources and malformed records skipped and
  counted; R6 reported as having no source and never written; a missing file or one with no source value refused
  before any adb call; the last values written before it ends; a stop ending it early.
- The CLI (vhal_sink.main): a refused start exits 1 naming why; the counters printed at the end; the sink started before
  the source is read; a terminal on stdin refused; --ready-fd written once the start has passed and closed unwritten on
  a refusal; a stop signal during the start refusing it; a stop signal while stdin is still open ending a child
  process of the sink's own main with 0 and the counters, never an abort at the interpreter's exit.
- The real adb: AdbDevice's calls, argument for argument, on an injected runner (adb itself is never run);
  AdbShell over a child Python process that stands for `adb shell` (lines both ways, a timeout, the EOF, a send after
  it, close); the per-tick fallback shell on an injected runner.
- The launcher, vhal_launch.py: the tap's docker run line to the word (the recorder image by its ID,
  --network host, the stack's own flags read from stack.py, a read-only root, the host user, the tap file mounted
  read-only); the recorder's tag read from images.json; the port of a fleet instance; the refusals, each before
  anything starts: not Linux, root, an unnamed or refused --beside, no docker, a Carla process on Windows (and a
  tasklist read that fails), an exit test, a step-3 run, a record run or a QEMU guest among the processes, a tap
  container already there, the dumpfile feed's databroker, no recorder image; with a stub docker and a stub
  tasklist.exe on PATH, --print's line as text and no `docker run`; a negative --instance a usage error; the run path
  on fake processes (the sink first and the tap only once the sink's start checks passed, none after a refusal; the
  pipe wired tap to sink; the tap stopped after the sink; a tap that ended by itself failing the launch; only this
  launch's container, by its label, stopped and removed; SIGHUP passed on, and a signal before the tap starts meaning
  it never does); run_pipe on child processes (that sink and a stub tap) giving 0 on a stop signal.
- The package: the new modules import the standard library and sdv/aaos only, are LF only, share no module name with
  CI's mypy paths; the README holds the new sections where they belong and states the launcher's refusals.

Nothing here is a result: every value is the specification's, a design value of sdv/aaos or a hand case. Nothing here
runs adb, starts the Android emulator or a container, imports grpc or kuksa, or opens a socket.

What this does NOT show: the tap against a real databroker or in the real recorder image; the docker run line accepted
by Docker; adb.exe's line ends or the per-tick fallback on a device; anything on the emulator;
that the launcher's process and container checks see every run the rule names (a replay meant to become
a record looks like a demo replay: --beside is the operator's word); any timing.
"""
import ast
import io
import json
import os
import re
import select
import shutil
import signal
import subprocess
import sys
import threading
import time
import types
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
AAOS = REPO / "sdv" / "aaos"
STACK = REPO / "sdv" / "stack"
TOOLING = REPO / ".github" / "workflows" / "tooling.yml"
CLI_FILES = ("vhal_tap.py", "vhal_sink.py", "vhal_launch.py")

_saved = sys.dont_write_bytecode
sys.dont_write_bytecode = True
if str(AAOS) not in sys.path:
    sys.path.insert(0, str(AAOS))
import vhal_map as vm  # noqa: E402
import vhal_core as vc  # noqa: E402
import vhal_tap as vt  # noqa: E402
import vhal_sink as vs  # noqa: E402
import vhal_launch as vl  # noqa: E402

sys.dont_write_bytecode = _saved

SPEED = "Vehicle.DualVm.Motion.LongitudinalVelocity"
SPEED_KMH = "Vehicle.Speed"
STEER = "Vehicle.Chassis.Axle.Row1.SteeringAngle"
GEARP = "Vehicle.Powertrain.Transmission.CurrentGear"
HAZARD = "Vehicle.Body.Lights.Hazard.IsSignaling"
FIVE = (SPEED, SPEED_KMH, STEER, GEARP, HAZARD)          # the design: the five source paths of R1-R6
SERVICE = "android.hardware.automotive.vehicle.IVehicle/default"
ROW_ID = {"R1": 0x11600207, "R2": 0x11600208, "R3": 0x11600209, "R4": 0x11400400, "R5": 0x11400401, "R6": 0x11400e03}
IMAGE_ID = "sha256:" + "ab" * 32                            # a made-up image ID
SET = re.compile(r"--set 0x([0-9a-f]{8}) (-[if]) ([^;\n]+)")


def sets(line):
    return [(int(m.group(1), 16), m.group(2), m.group(3)) for m in SET.finditer(line)]


# --- the fakes -------------------------------------------------------------------------------------------------------

class FakeClock:
    def __init__(self, t=500.0):
        self.t = t
        self.slept = []

    def monotonic(self):
        return self.t

    def sleep(self, s):
        assert s >= 0
        self.slept.append(s)
        self.t += s


class Code:
    def __init__(self, name):
        self.name = name


class FakeRpcError(Exception):
    def __init__(self, code):
        super().__init__(code.name)
        self._code = code

    def code(self):
        return self._code


CANCELLED, UNAVAILABLE = Code("CANCELLED"), Code("UNAVAILABLE")


class Field:
    def __init__(self, name):
        self.name = name


class Val:
    def __init__(self, **kw):
        self._fields = list(kw.items())
        for k, v in kw.items():
            setattr(self, k, v)

    def ListFields(self):
        return [(Field(k), v) for k, v in self._fields]


class Stamp:
    def __init__(self, seconds, nanos):
        self.seconds, self.nanos = seconds, nanos


class DP:
    """A Datapoint, stamped by the databroker; `stamp=None`: with no time stamp."""

    def __init__(self, stamp=(1000, 250_000_000), **kw):
        self.value = Val(**kw)
        self.stamped = stamp is not None
        self.timestamp = Stamp(*stamp) if stamp is not None else Stamp(0, 0)

    def HasField(self, name):
        assert name == "timestamp"
        return self.stamped


class Resp:
    def __init__(self, entries):
        self.entries = entries


class FakeCall:
    """One Subscribe call: its items are responses, or callables run in their place (a hook); then it ends, or raises
    `then`. A cancelled call raises CANCELLED at its next step, as grpc's does."""

    def __init__(self, items, then=None):
        self.items = list(items)
        self.then = then
        self.cancelled = False

    def __iter__(self):
        for it in self.items:
            if self.cancelled:
                raise FakeRpcError(CANCELLED)
            if callable(it):
                it()
                continue
            yield it
        if self.cancelled:
            raise FakeRpcError(CANCELLED)
        if self.then is not None:
            raise self.then

    def cancel(self):
        self.cancelled = True


class Grpc:
    """Stands for grpc, kuksa.val.v2.val_pb2 and val_pb2_grpc together: the channel, the request and the stub."""

    def __init__(self, calls):
        self.calls = list(calls)
        self.requests = []
        self.channels = []
        self.closed = 0
        self.RpcError = FakeRpcError
        self.StatusCode = types.SimpleNamespace(CANCELLED=CANCELLED, UNAVAILABLE=UNAVAILABLE)

    def insecure_channel(self, target, options):
        assert options == [("grpc.max_reconnect_backoff_ms", 2000)]
        self.channels.append(target)
        return self

    def close(self):
        self.closed += 1

    def SubscribeRequest(self, signal_paths, buffer_size):
        return {"signal_paths": list(signal_paths), "buffer_size": buffer_size}

    def VALStub(self, channel):
        assert channel is self
        return self

    def Subscribe(self, request, wait_for_ready=False):
        self.requests.append((request, wait_for_ready))
        return self.calls.pop(0)

    @property
    def modules(self):
        return (self, self, self)


def all_five(speed=12.5, kmh=45.0, steer=10.0, gear=1, hazard=False):
    return Resp({SPEED: DP(float=speed), SPEED_KMH: DP(float=kmh), STEER: DP(float=steer), GEARP: DP(int32=gear),
                 HAZARD: DP(bool=hazard)})


def tap_run(calls, out=None):
    """Run a tap on the scripted calls; the last call's end stops it. Returns (rc, lines, grpc, sleeps, tap)."""
    g = Grpc(calls)
    out = out if out is not None else io.StringIO()
    sleeps = []
    tap = vt.Tap("127.0.0.1:55555", g.modules, out, sleep=sleeps.append)
    n = len(calls)

    def stop_after_last(_s):
        sleeps.append(_s)
        if len(g.requests) >= n:
            tap.stop()
    tap.sleep = stop_after_last
    rc = tap.run()
    text = out.getvalue() if isinstance(out, io.StringIO) else ""
    return rc, [json.loads(x) for x in text.splitlines()], g, sleeps, tap


def values(lines):
    return [x for x in lines if x["event"] == "value"]


# --- the tap ---------------------------------------------------------------------------------------------------------

def test_the_tap_paths_are_the_maps_five_sources():
    assert vt.PATHS == vm.SOURCES
    assert set(vt.PATHS) == set(FIVE) and len(vt.PATHS) == 5


def test_the_tap_asks_one_subscribe_on_exactly_the_five_paths_with_buffer_500():
    rc, lines, g, sleeps, tap = tap_run([FakeCall([all_five()])])
    assert rc == 0
    assert g.channels == ["127.0.0.1:55555"]
    (req, ready), = g.requests[:1]
    assert req == {"signal_paths": list(vm.SOURCES), "buffer_size": 500} and ready is True
    assert vt.BUFFER_SIZE == 500


def test_the_first_response_is_written_first_and_marked_initial():
    rc, lines, g, sleeps, tap = tap_run([FakeCall([all_five(), Resp({SPEED: DP(float=3.5)})])])
    vals = values(lines)
    assert lines[:5] == vals[:5]
    assert [v["path"] for v in vals[:5]] == sorted(FIVE)
    assert all(v["initial"] is True for v in vals[:5])
    assert vals[5] == {"event": "value", "path": SPEED, "value": 3.5, "initial": False, "ts": 1000.25}


def test_a_value_with_no_stamp_says_so():
    _rc, lines, _g, _sleeps, _tap = tap_run([FakeCall([Resp({SPEED: DP(float=1.0, stamp=None)})])])
    assert [v["ts"] for v in values(lines)] == [None]


def test_one_json_line_per_value_with_its_type_kept():
    rc, lines, g, sleeps, tap = tap_run([FakeCall([all_five(speed=-3.25, gear=-1, hazard=True)])])
    got = {v["path"]: v["value"] for v in values(lines)}
    assert got == {SPEED: -3.25, SPEED_KMH: 45.0, STEER: 10.0, GEARP: -1, HAZARD: True}
    assert type(got[GEARP]) is int and type(got[HAZARD]) is bool and type(got[SPEED_KMH]) is float


def test_a_datapoint_with_no_value_and_a_path_not_asked_for_are_dropped():
    resp = Resp({SPEED: DP(), "Vehicle.Acceleration.Longitudinal": DP(float=1.0), GEARP: DP(int32=2)})
    rc, lines, g, sleeps, tap = tap_run([FakeCall([resp])])
    assert [(v["path"], v["value"]) for v in values(lines)] == [(GEARP, 2)]


def test_a_stream_that_ends_or_fails_is_reported_and_opened_again_after_one_second():
    calls = [FakeCall([all_five()]),
             FakeCall([Resp({SPEED: DP(float=1.0)})], then=FakeRpcError(UNAVAILABLE)),
             FakeCall([], then=RuntimeError("boom")),
             FakeCall([all_five(speed=2.0)])]
    rc, lines, g, sleeps, tap = tap_run(calls)
    assert rc == 0 and len(g.requests) == 5
    # one that gave values is first opened again at once: its token has ended, and the next one is there
    assert sleeps[:2] == [1.0, 1.0] and vt.RETRY_S == 1.0
    events = [x["event"] for x in lines if x["event"] != "value"]
    assert events[:3] == ["stream-ended", "subscription-error", "subscription-error"]
    errs = [x for x in lines if x["event"] == "subscription-error"]
    assert errs[0]["code"] == "UNAVAILABLE" and errs[1]["code"] == "RuntimeError"
    # each stream's first response is marked initial again
    assert [v["initial"] for v in values(lines) if v["path"] == SPEED] == [True, True, True]


@pytest.mark.parametrize("held, waits", [(120.0, []), (1.0, [1.0, 1.0])])
def test_each_end_of_a_token_is_followed_at_once_and_streams_that_end_shortly_are_not_run_after(monkeypatch, held, waits):
    """Five streams in a row that gave values and ended, each after `held` seconds."""
    now = [0.0]
    monkeypatch.setattr(vt, "time", types.SimpleNamespace(**dict(vars(time), monotonic=lambda: now[0])))
    ends = [FakeCall([all_five(), lambda: now.__setitem__(0, now[0] + held)]) for _ in range(5)]
    _rc, _lines, _g, sleeps, _tap = tap_run(ends + [FakeCall([], then=RuntimeError("the last"))])
    assert sleeps == waits + [1.0]


def test_a_stop_cancels_the_call_and_ends_with_a_stop_line_and_no_error():
    g = Grpc([])
    out = io.StringIO()
    tap = vt.Tap("127.0.0.1:55555", g.modules, out, sleep=lambda s: None)
    g.calls.append(FakeCall([all_five(), tap.stop, all_five(speed=9.0)]))
    assert tap.run() == 0
    lines = [json.loads(x) for x in out.getvalue().splitlines()]
    assert [x["event"] for x in lines] == ["value"] * 5 + ["stop"]
    assert g.calls == [] and len(g.requests) == 1 and g.closed == 1


class ClosedOut:
    def write(self, _s):
        raise BrokenPipeError("the sink is gone")

    def flush(self):
        pass


def test_a_closed_stdout_ends_the_tap_without_a_retry():
    g = Grpc([FakeCall([all_five()]), FakeCall([all_five()])])
    sleeps = []
    tap = vt.Tap("127.0.0.1:55555", g.modules, ClosedOut(), sleep=sleeps.append)
    assert tap.run() == 0
    assert len(g.requests) == 1 and sleeps == []


class NoCancelCall(FakeCall):
    """A call that goes on to its normal end although cancel() was asked of it."""

    def cancel(self):
        pass


def test_a_stop_while_the_call_ends_normally_gives_no_stream_ended_line_and_no_retry():
    g = Grpc([])
    out = io.StringIO()
    sleeps = []
    tap = vt.Tap("127.0.0.1:55555", g.modules, out, sleep=sleeps.append)
    g.calls.append(NoCancelCall([all_five(), tap.stop]))
    assert tap.run() == 0
    assert [json.loads(x)["event"] for x in out.getvalue().splitlines()] == ["value"] * 5 + ["stop"]
    assert sleeps == [] and len(g.requests) == 1


class ClosedFileOut:
    def write(self, _s):
        raise ValueError("I/O operation on closed file.")

    def flush(self):
        pass


def test_a_write_to_a_closed_file_ends_the_tap_without_a_retry():
    g = Grpc([FakeCall([all_five()]), FakeCall([all_five()])])
    sleeps = []
    tap = vt.Tap("127.0.0.1:55555", g.modules, ClosedFileOut(), sleep=sleeps.append)
    assert tap.run() == 0
    assert len(g.requests) == 1 and sleeps == []


TAP_LOCK_SIGNAL = """
import os, signal, sys
sys.dont_write_bytecode = True
sys.path.insert(0, sys.argv[1])
import vhal_tap as vt


class Call:
    def __iter__(self):
        return iter(())

    def cancel(self):
        pass


class Mods:
    RpcError = Exception

    def insecure_channel(self, target, options):
        return self

    def close(self):
        pass

    def VALStub(self, channel):
        return self

    def SubscribeRequest(self, signal_paths, buffer_size):
        return None

    def Subscribe(self, request, wait_for_ready=False):
        return Call()


class Firing:
    # the tap's own lock; SIGTERM is sent the first time it is taken, so the handler runs while it is held
    def __init__(self, inner):
        self.inner = inner
        self.fired = False

    def __enter__(self):
        self.inner.acquire()
        if not self.fired:
            self.fired = True
            os.kill(os.getpid(), signal.SIGTERM)
            for _ in range(1000):
                pass
        return self

    def __exit__(self, *exc):
        self.inner.release()


orig = vt.Tap.__init__


def init(self, *a, **k):
    orig(self, *a, **k)
    self._lock = Firing(self._lock)


vt.Tap.__init__ = init
m = Mods()
sys.exit(vt.main(["vhal_tap.py", "127.0.0.1:1"], modules=(m, m, m)))
"""


@pytest.mark.skipif(os.name != "posix", reason="a signal sent to the process itself: POSIX only")
def test_a_stop_signal_while_the_tap_holds_its_lock_still_ends_it(tmp_path):
    script = tmp_path / "lock_signal.py"
    script.write_text(TAP_LOCK_SIGNAL, encoding="utf-8")
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    try:
        p = subprocess.run([sys.executable, "-B", str(script), str(AAOS)], stdin=subprocess.DEVNULL, capture_output=True,
                           timeout=20, env=env, check=False)
    except subprocess.TimeoutExpired:
        pytest.fail("the tap hung: the handler's stop() waits for the lock the interrupted main thread holds")
    assert p.returncode == 0, p.stderr
    assert p.stdout.decode().splitlines() == ['{"event":"stop"}']


def test_the_tap_docstring_says_a_closed_stdout_ends_it_only_outside_a_container():
    doc = " ".join(vt.__doc__.split())
    assert "ends it at once, with no retry, when the tap runs outside a container" in doc
    assert "the launcher stops it" in doc


@pytest.mark.parametrize("argv", [["vhal_tap.py"], ["vhal_tap.py", "a:1", "b"], ["vhal_tap.py", "nocolon"]])
def test_the_tap_usage(argv, capsys):
    g = Grpc([])

    def at_once(_target, options):
        raise AssertionError("a bad argument was accepted: the tap went on to open a channel")
    g.insecure_channel = at_once       # an accepted bad target fails here at once, not in a retry loop
    assert vt.main(argv, modules=g.modules, install_signals=False) == 2
    assert "usage" in capsys.readouterr().err


def test_the_tap_main_runs_on_the_given_target():
    g = Grpc([FakeCall([all_five()], then=FakeRpcError(UNAVAILABLE))])
    out = io.StringIO()
    orig = vt.Tap.run

    def once(self):
        self.sleep = lambda s: self.stop()
        return orig(self)
    vt.Tap.run = once
    try:
        assert vt.main(["vhal_tap.py", "127.0.0.1:55561"], modules=g.modules, out=out, install_signals=False) == 0
    finally:
        vt.Tap.run = orig
    assert g.channels == ["127.0.0.1:55561"]


def top_imports(name):
    tree = ast.parse((AAOS / name).read_text(encoding="utf-8"))
    mods = []
    for node in tree.body:
        if isinstance(node, ast.Import):
            mods += [a.name.split(".")[0] for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            mods.append((node.module or "").split(".")[0])
    return mods, tree


def test_the_tap_imports_the_standard_library_at_the_top_and_grpc_only_inside_main():
    mods, tree = top_imports("vhal_tap.py")
    assert all(m in sys.stdlib_module_names for m in mods if m != "__future__"), mods
    inner = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            inner |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            inner.add(node.module or "")
    assert {"grpc", "kuksa.val.v2"} <= inner
    assert not {"vhal_map", "vhal_core", "vhal_sink"} & inner
    text = (AAOS / "vhal_tap.py").read_text(encoding="utf-8")
    assert "add_insecure_port" not in text and "grpc.server" not in text and "socket" not in mods


def test_the_tap_buffer_differs_from_every_buffer_a_gate_reads():
    witness = (STACK / "witness.py").read_text(encoding="utf-8")
    limits = (REPO / "sdv" / "connector" / "limits.py").read_text(encoding="utf-8")
    assert re.search(r"^BUFFER_SIZE = 1000$", witness, re.M)
    assert re.search(r"^SUBSCRIBE_BUFFER = 100$", limits, re.M)
    assert re.search(r"^SOURCE_RETRY_S = 1\.0$", limits, re.M)
    assert vt.BUFFER_SIZE + 1 not in (1001, 101, 1)


# --- the live mode ---------------------------------------------------------------------------------------------------

class RecSink:
    """Stands for vhal_core.Sink: notes every call with the fake clock's time; ticks every TICK_S as the Sink does."""

    def __init__(self, clock):
        self.clock = clock
        self.events = []
        self.next = clock.t
        self.started = False

    def start(self):
        self.started = True
        self.events.append(("start", self.clock.t))

    def offer(self, path, value, initial=False, age=0.0):
        self.events.append(("offer", self.clock.t, path, value))

    def maybe_tick(self):
        if self.clock.t < self.next:
            return False
        self.next += vc.TICK_S
        if self.next <= self.clock.t:
            self.next = self.clock.t + vc.TICK_S
        self.tick()
        return True

    def tick(self):
        self.events.append(("tick", self.clock.t))

    def finish(self, stop=lambda: False):
        self.tick()
        return True

    def source_down(self):
        pass

    def source_lost(self):
        self.events.append(("lost", self.clock.t))
        return "source lost"

    def close(self):
        self.events.append(("close", self.clock.t))
        return "counters"

    def offers(self):
        return [(e[2], e[3]) for e in self.events if e[0] == "offer"]


class Script:
    """A scripted stdin: (at, line) items handed out once the fake clock reaches `at`; vs.EOF at the end."""

    def __init__(self, clock, items):
        self.clock = clock
        self.items = list(items)

    def get(self, timeout):
        if self.items and self.clock.t >= self.items[0][0]:
            return self.items.pop(0)[1]
        if not self.items:
            raise AssertionError("read past the end of the script")
        step = min(timeout, self.items[0][0] - self.clock.t)
        self.clock.t += step
        return None


def rec(**kw):
    return json.dumps(kw).encode() + b"\n"


def value_line(path, value, initial=False, **more):
    return rec(event="value", path=path, value=value, initial=initial, **more)


def test_live_offers_each_value_and_ticks_every_tick_s():
    clock = FakeClock()
    sink = RecSink(clock)
    t0 = clock.t
    script = Script(clock, [(t0, value_line(SPEED, 1.0, True)), (t0 + 0.05, value_line(GEARP, 1)),
                            (t0 + 0.55, value_line(SPEED, 2.0)), (t0 + 0.6, vs.EOF)])
    logs = []
    assert vs.run_live(sink, script.get, clock, lambda: False, logs.append) == 0
    assert sink.offers() == [(SPEED, 1.0), (GEARP, 1), (SPEED, 2.0)]
    ticks = [e[1] - t0 for e in sink.events if e[0] == "tick"]
    assert len(ticks) >= 6 and all(b - a <= vc.TICK_S + vs.POLL_S + 1e-9 for a, b in zip(ticks, ticks[1:])), ticks


@pytest.mark.parametrize("line", [rec(event="stream-ended"), rec(event="subscription-error", code="UNAVAILABLE")])
def test_live_a_stream_that_ended_is_the_source_lost(line):
    clock = FakeClock()
    sink = RecSink(clock)
    script = Script(clock, [(clock.t, value_line(SPEED, 1.0, True)), (clock.t + 0.3, line), (clock.t + 0.5, vs.EOF)])
    logs = []
    vs.run_live(sink, script.get, clock, lambda: False, logs.append)
    kinds = [e[0] for e in sink.events]
    assert kinds.count("lost") == 2          # the line, then the end of stdin
    assert any("tap:" in x for x in logs), logs


def test_live_the_end_of_stdin_writes_what_is_pending_reports_the_source_lost_and_ends():
    clock = FakeClock()
    sink = RecSink(clock)
    script = Script(clock, [(clock.t + 0.01, value_line(SPEED, 1.0)), (clock.t + 0.01, vs.EOF)])
    vs.run_live(sink, script.get, clock, lambda: False, lambda m: None)
    kinds = [e[0] for e in sink.events]
    assert kinds[-2:] == ["tick", "lost"] and kinds.index("offer") < len(kinds) - 2


def test_live_lines_that_are_not_records_are_counted_and_skipped():
    clock = FakeClock()
    sink = RecSink(clock)
    junk = [b"not json\n", b"[1, 2]\n", rec(event="value", value=1.0), rec(event="value", path=7, value=1.0),
            rec(event="value", path="Vehicle.Not.A.Source", value=1.0),
            rec(path=SPEED, value=1.0), vs.TOO_LONG]
    script = Script(clock, [(clock.t, j) for j in junk] + [(clock.t, value_line(SPEED, 4.0)), (clock.t + 0.2, vs.EOF)])
    logs = []
    vs.run_live(sink, script.get, clock, lambda: False, logs.append)
    assert sink.offers() == [(SPEED, 4.0)]
    assert any("7 input lines skipped" in x for x in logs), logs


def test_live_a_flood_of_input_still_gets_a_look_at_the_tick_between_drains():
    clock = FakeClock()

    class CountingSink(RecSink):
        looks = 0

        def maybe_tick(self):
            self.looks += 1
            return super().maybe_tick()
    sink = CountingSink(clock)
    lines = [(clock.t, value_line(SPEED, float(i))) for i in range(vs.DRAIN_IN_MAX + 1)]
    script = Script(clock, lines + [(clock.t, vs.EOF)])
    vs.run_live(sink, script.get, clock, lambda: False, lambda m: None)
    assert len(sink.offers()) == vs.DRAIN_IN_MAX + 1
    assert sink.looks == 1          # one look after the first DRAIN_IN_MAX lines; the rest and the end of stdin follow it


def test_live_a_stop_ends_the_loop():
    clock = FakeClock()
    sink = RecSink(clock)
    script = Script(clock, [(clock.t + 100.0, vs.EOF)])
    flag = []

    def stop():
        if clock.t > 500.5:
            flag.append(1)
        return bool(flag)
    assert vs.run_live(sink, script.get, clock, stop, lambda m: None) == 0
    assert clock.t < 501.0


def test_the_stdin_reader_cuts_lines_and_marks_a_long_one_and_the_end():
    data = b'{"a": 1}\n' + b"x" * (vs.LINE_MAX + 10) + b"\n" + b'{"b": 2}\n'
    get = vs.stdin_reader(io.BytesIO(data))
    got = []
    for _ in range(200):
        item = get(1.0)
        if item is None:
            continue
        got.append(item)
        if item is vs.EOF:
            break
    assert got == [b'{"a": 1}\n', vs.TOO_LONG, b'{"b": 2}\n', vs.EOF]


def read_all(get):
    got = []
    for _ in range(2000):
        item = get(1.0)
        if item is None:
            continue
        got.append(item)
        if item is vs.EOF:
            break
    return got


def test_the_stdin_reader_on_a_descriptor_reads_it_with_os_read_and_cuts_lines_alike(monkeypatch):
    # a line of LINE_MAX bytes with its LF is kept, one byte more is too long; a long line spans reads, as does a short
    # one; a last line with no LF is given at the end
    keep = b"k" * (vs.LINE_MAX - 1) + b"\n"
    data = [b'{"a": ', b'1}\n' + keep, b"x" * (vs.READ_CHUNK - 3), b"x" * (vs.LINE_MAX + 5),
            b"y" * vs.LINE_MAX + b"\n" + b'{"b": 2}\n', b"z" * vs.LINE_MAX + b"\n" + b"tail"]
    want = [b'{"a": 1}\n', keep, vs.TOO_LONG, b'{"b": 2}\n', vs.TOO_LONG, b"tail", vs.EOF]
    reads = []
    real = os.read
    r, w = os.pipe()

    def counting(fd, n):
        if fd == r:
            reads.append(n)
        return real(fd, n)
    stream = os.fdopen(r, "rb")
    try:
        monkeypatch.setattr(vs.os, "read", counting)
        get = vs.stdin_reader(stream)
        for part in data:
            os.write(w, part)
            time.sleep(0.05)
        os.close(w)
        assert read_all(get) == want
    finally:
        stream.close()
    assert reads and set(reads) == {vs.READ_CHUNK}
    assert read_all(vs.stdin_reader(io.BytesIO(b"".join(data)))) == want
    assert read_all(vs.stdin_reader(io.BytesIO(b"w" * (vs.LINE_MAX + 1)))) == [vs.TOO_LONG, vs.EOF]   # no LF at the end


def test_the_stdin_reader_gives_the_end_whatever_ends_its_read(monkeypatch):
    raised = []
    monkeypatch.setattr(threading, "excepthook", lambda a: raised.append(a.exc_type))    # the thread's error, held here

    class Broken:
        def __init__(self):
            self.reads = 0

        def read1(self, n=-1):
            self.reads += 1
            if self.reads == 1:
                return b'{"a": 1}\n{"b"'
            raise KeyError("not a read error the reader names")
    get = vs.stdin_reader(Broken())
    got = []
    for _ in range(100):
        item = get(0.05)
        if item is not None:
            got.append(item)
            if item is vs.EOF:
                break
    for _ in range(100):
        if raised:
            break
        time.sleep(0.05)
    assert got == [b'{"a": 1}\n', b'{"b"', vs.EOF] and raised == [KeyError]


class OkShell:
    """A shell returning a synthetic success reply and an empty line for every --set."""

    def __init__(self, dev):
        self.dev = dev
        self.out = []
        self.closed = False

    def send(self, line):
        if "; setsid sh -c '" in line:            # the guard's start
            self.out += ["", line.split("; ")[1][5:], "", line[:-1].rsplit("; echo ", 1)[1]]
            return
        assert re.match(r"[0-9a-zA-Z._ /;$-]*\n\Z", line), line
        self.dev.lines.append(line)
        for part in line.rstrip("\n").split("; "):
            if part == "echo":
                self.out.append("")
            elif part.startswith("echo "):
                self.out.append(part[5:])
            elif " --set " in part:
                self.out += ["Set property: synthetic success", ""]
            elif " --get " in part:
                self.out += ["VehiclePropValue{synthetic-get}", ""]
            elif part.startswith("dumpsys --pid "):
                self.out.append("409")
            elif part == "cat /proc/uptime":
                self.out.append("5000.00 1.00")
            elif part.startswith("cmd activity broadcast "):
                self.out.append("Broadcasting: Intent { }")

    def readline(self, timeout):
        if self.out:
            return self.out.pop(0)
        self.dev.clock.t += timeout
        return None

    def close(self):
        self.closed = True


class OkDevice:
    def __init__(self, clock, root_ok=True):
        self.clock = clock
        self.serial = "emulator-5554"
        self.adb_path = "/fake/adb.exe"
        self.root_ok = root_ok
        self.calls = []
        self.lines = []
        self.shells = []

    def tool_present(self):
        self.calls.append("tool_present")
        return True

    def get_state(self):
        self.calls.append("get_state")
        return "device"

    def root(self):
        self.calls.append("root")
        return self.root_ok

    def boot_completed(self):
        self.calls.append("boot_completed")
        return True

    def services(self):
        self.calls.append("services")
        return ["  " + SERVICE]

    def open_shell(self):
        self.calls.append("open_shell")
        sh = OkShell(self)
        self.shells.append(sh)
        return sh


def written(dev):
    """Every (id, value text) a --set carried, in order, the start's --get line excluded."""
    return [(pid, text) for line in dev.lines for pid, _f, text in sets(line)]


def test_live_end_to_end_on_the_real_sink():
    clock = FakeClock()
    dev = OkDevice(clock)
    logs = []
    sink = vc.Sink(dev, clock, logs.append)
    sink.start()
    t0, now = clock.t, {"ts": time.time()}
    script = Script(clock, [(t0, value_line(SPEED, 12.5, True)), (t0, value_line(GEARP, 1, **now)),
                            (t0, value_line(HAZARD, True, True)), (t0, value_line(SPEED, 13.0, **now)),
                            (t0 + 0.3, value_line(SPEED, "12.5; reboot")), (t0 + 0.6, vs.EOF)])
    vs.run_live(sink, script.get, clock, lambda: False, logs.append)
    w = written(dev)
    assert (ROW_ID["R4"], "8") in w and (ROW_ID["R5"], "16") in w and (ROW_ID["R6"], "1") in w
    assert [t for pid, t in w if pid == ROW_ID["R1"]] == ["13"]
    assert sink.counts["R1"].coalesced == 1 and sink.counts["R1"].out_of_range == 1
    assert all("reboot" not in line for line in dev.lines)
    assert any(x.startswith("source lost") for x in logs), logs


class LosesItsShell(OkDevice):
    """Its first shell ends once a --set has carried `at`; `back`: whether the device answers after that."""

    def __init__(self, clock, at, back=True):
        super().__init__(clock)
        self.at, self.back, self.lost = at, back, False

    def get_state(self):
        return "device" if self.back or not self.lost else "offline"

    def open_shell(self):
        sh = super().open_shell()
        send, dev = sh.send, self

        def losing(line):
            send(line)
            if not dev.lost and any(text == dev.at for _p, _f, text in sets(line)):
                dev.lost = True

        def readline(timeout, read=sh.readline):
            if dev.lost and sh is dev.shells[0] and not sh.out:
                raise vc.ShellEnded("EOF")
            return read(timeout)
        sh.send, sh.readline = losing, readline
        return sh


@pytest.mark.parametrize("back", [True, False])
@pytest.mark.parametrize("mode", ["live", "file"])
def test_a_shell_lost_before_the_last_value_is_waited_for_and_an_unwritten_end_is_status_1(tmp_path, mode, back):
    clock, logs = FakeClock(), []
    dev = LosesItsShell(clock, "-10", back)
    sink = vc.Sink(dev, clock, logs.append)
    sink.start()
    if mode == "live":
        t0 = clock.t
        script = Script(clock, [(t0 + 0.2 * i, value_line(STEER, v)) for i, v in enumerate((10.0, 5.0, 1.0))]
                        + [(t0 + 0.41, vs.EOF)])
        rc = vs.run_live(sink, script.get, clock, lambda: False, logs.append)
    else:
        path = witness_log(tmp_path / "w.jsonl", [w_value(STEER, v, 100.0 + 0.2 * i) for i, v in enumerate((10.0, 5.0, 1.0))])
        rc = vs.run_file(sink, vs.load_witness(path), clock, lambda: False, logs.append)
    last = [t for pid, t in written(dev) if pid == ROW_ID["R3"]][-1]
    assert (rc, last) == ((0, "-1") if back else (1, "-10")), logs
    assert any("end on the device" in x for x in logs) == back and any("not all written" in x for x in logs) != back


# --- the file mode ---------------------------------------------------------------------------------------------------

def witness_log(path, recs, extra=b""):
    path.write_bytes(b"".join(json.dumps(r).encode() + b"\n" for r in recs) + extra)
    return path


def w_value(p, v, t, initial=False):
    return {"event": "value", "path": p, "value": v, "initial": initial, "t": t, "t_wall": 1.0}


SMALL = [
    {"event": "start", "target": "127.0.0.1:55555", "paths": [], "buffer_size": 1000, "t": 99.0, "t_wall": 1.0},
    {"event": "subscribed", "paths": [], "t": 99.5, "t_wall": 1.0},
    w_value(GEARP, 1, 100.0),
    w_value(SPEED, 0.0, 100.0),
    w_value("Vehicle.Acceleration.Longitudinal", 0.5, 100.02),
    w_value(SPEED, 5.0, 100.25),
    w_value(SPEED_KMH, 18.0, 100.25),
    w_value(STEER, -2.5, 100.7),
    w_value(SPEED, 6.0, 101.5),
    {"event": "stop", "counts": {}, "signal": 15, "t": 102.0, "t_wall": 1.0},
]


def test_the_witness_log_is_read_with_what_is_skipped_counted(tmp_path):
    path = witness_log(tmp_path / "vss-witness.jsonl", SMALL + [{"event": "value", "path": SPEED, "value": 1.0},
                                                                {"event": "value", "path": SPEED, "value": 1.0, "t": True},
                                                                {"event": "value", "path": SPEED, "value": 1.0, "t": float("inf")},
                                                                {"event": "value", "value": 1.0, "t": 103.0}],
                       extra=b"not json\n[3]\n")
    w = vs.load_witness(path)
    assert [(r[1], r[2]) for r in w.records] == [(GEARP, 1), (SPEED, 0.0), (SPEED, 5.0), (SPEED_KMH, 18.0), (STEER, -2.5),
                                                 (SPEED, 6.0)]
    assert [round(r[0], 6) for r in w.records] == [0.0, 0.0, 0.25, 0.25, 0.7, 1.5]
    assert w.skipped == {"not_json": 2, "not_value": 3, "other_path": 1, "malformed": 4}


def test_a_t_that_goes_back_is_due_at_once_not_before_the_record_ahead_of_it(tmp_path):
    path = witness_log(tmp_path / "w.jsonl", [w_value(SPEED, 1.0, 10.0), w_value(SPEED, 2.0, 11.0), w_value(SPEED, 3.0, 10.5)])
    assert [r[0] for r in vs.load_witness(path).records] == [0.0, 1.0, 1.0]


def test_the_file_mode_paces_by_the_records_t(tmp_path):
    w = vs.load_witness(witness_log(tmp_path / "w.jsonl", SMALL))
    clock = FakeClock()
    sink = RecSink(clock)
    t0 = clock.t
    assert vs.run_file(sink, w, clock, lambda: False, lambda m: None) == 0
    offers = [(round(e[1] - t0, 6), e[2]) for e in sink.events if e[0] == "offer"]
    want = [(r[0], r[1]) for r in w.records]
    assert [p for _t, p in offers] == [p for _t, p in want]
    for (got_t, _p), (want_t, _q) in zip(offers, want):
        assert want_t - 1e-6 <= got_t <= want_t + vs.POLL_S + 1e-6, (offers, want)
    kinds = [e[0] for e in sink.events]
    assert kinds[-1] == "tick" and kinds.count("tick") >= 15


def test_the_file_mode_stops_early_on_a_stop(tmp_path):
    w = vs.load_witness(witness_log(tmp_path / "w.jsonl", SMALL))
    clock = FakeClock()
    sink = RecSink(clock)
    t0 = clock.t
    vs.run_file(sink, w, clock, lambda: clock.t - t0 > 0.5, lambda m: None)
    assert [e[2] for e in sink.events if e[0] == "offer"] == [GEARP, SPEED, SPEED, SPEED_KMH]


def main_file(tmp_path, recs, dev=None, extra=b"", meta=None, ready_fd=None, install_signals=False):
    path = witness_log(tmp_path / "vss-witness.jsonl", recs, extra)
    clock = FakeClock()
    dev = dev or OkDevice(clock)
    out, err = io.StringIO(), io.StringIO()
    argv = ["--from-witness", str(path)] + (["--meta", meta] if meta else [])
    argv += ["--ready-fd", str(ready_fd)] if ready_fd is not None else []
    rc = vs.main(argv, device=dev, clock=clock, out=out, err=err, install_signals=install_signals)
    return rc, dev, out.getvalue(), err.getvalue()


def is_closed(fd):
    try:
        os.fstat(fd)
    except OSError:
        return True
    return False


STOP_SIGNALS = [signal.SIGTERM, signal.SIGINT] + ([signal.SIGHUP] if hasattr(signal, "SIGHUP") else [])


@pytest.fixture
def caught():
    """A handler of the test's own on every stop signal, so that a signal the code under test does not take lands here
    and is noted, never on pytest; the handlers before it are put back after."""
    got = []

    def mine(s, _f):
        got.append(s)
    saved = {s: signal.getsignal(s) for s in STOP_SIGNALS}
    for s in STOP_SIGNALS:
        signal.signal(s, mine)
    yield got, mine
    for s, h in saved.items():
        signal.signal(s, h)


def test_the_file_mode_reports_r6_as_having_no_source_and_never_writes_it(tmp_path):
    rc, dev, out, err = main_file(tmp_path, SMALL)
    assert rc == 0
    r6 = [x for x in err.splitlines() if "R6" in x]
    assert r6 and "no source" in r6[0], err
    assert ROW_ID["R6"] not in {pid for pid, _t in written(dev)}


def test_the_file_mode_writes_the_last_values_before_it_ends(tmp_path):
    rc, dev, out, err = main_file(tmp_path, SMALL)
    w = written(dev)
    last = {}
    for pid, text in w:
        last[pid] = text
    assert last[ROW_ID["R1"]] == "6" and last[ROW_ID["R2"]] == "5" and last[ROW_ID["R3"]] == "2.5"
    assert last[ROW_ID["R4"]] == "8" and last[ROW_ID["R5"]] == "16"
    assert "R1 PERF_VEHICLE_SPEED 0x11600207: written" in out
    assert dev.shells[-1].closed


def test_the_file_mode_names_every_row_whose_source_the_file_lacks(tmp_path):
    rc, dev, out, err = main_file(tmp_path, [w_value(SPEED, 1.0, 1.0)])
    named = {x.split(" ")[1] for x in err.splitlines() if "no source" in x}
    assert named == {"R2", "R3", "R4", "R5", "R6"}, err


@pytest.mark.parametrize("recs, extra, why", [
    ([], b"", "no value"),
    ([{"event": "start", "t": 1.0}, w_value("Vehicle.Acceleration.Longitudinal", 1.0, 2.0)], b"", "no value"),
    ([], b"\x00\xff garbage\n", "no value"),
])
def test_a_file_with_no_source_value_is_refused_before_any_adb_call(tmp_path, recs, extra, why):
    rc, dev, out, err = main_file(tmp_path, recs, extra=extra)
    assert rc == 1 and dev.calls == [] and "refused" in err and why in err, err


def test_a_missing_file_is_refused_before_any_adb_call(tmp_path):
    clock = FakeClock()
    dev = OkDevice(clock)
    err = io.StringIO()
    rc = vs.main(["--from-witness", str(tmp_path / "absent.jsonl")], device=dev, clock=clock, out=io.StringIO(), err=err,
                 install_signals=False)
    assert rc == 1 and dev.calls == [] and "cannot be read" in err.getvalue()


# --- the CLI ---------------------------------------------------------------------------------------------------------

def test_the_ready_fd_is_written_once_the_start_has_passed_and_closed_unwritten_on_a_refusal(tmp_path):
    r, w = os.pipe()
    rc, dev, out, err = main_file(tmp_path, SMALL, ready_fd=w)
    try:
        assert rc == 0 and is_closed(w) and os.read(r, 2) == b"1", err
    finally:
        os.close(r)
    r, w = os.pipe()
    rc, dev, out, err = main_file(tmp_path, SMALL, dev=OkDevice(FakeClock(), root_ok=False), ready_fd=w)
    try:
        assert rc == 1 and is_closed(w) and os.read(r, 1) == b"", err
    finally:
        os.close(r)


@pytest.mark.skipif(os.name != "posix", reason="a signal raised in the process itself: POSIX only")
def test_a_stop_signal_during_the_start_refuses_it_naming_why(tmp_path, caught):
    got, mine = caught

    class SlowBoot(OkDevice):
        def boot_completed(self):
            self.calls.append("boot_completed")
            if self.calls.count("boot_completed") == 1:
                signal.raise_signal(signal.SIGTERM)
            return False
    rc, dev, out, err = main_file(tmp_path, SMALL, dev=SlowBoot(FakeClock()), install_signals=True)
    assert rc == 1 and "refused: stopped during the start" in err, err
    assert got == [] and dev.calls.count("boot_completed") == 1 and "open_shell" not in dev.calls
    assert all(signal.getsignal(s) is mine for s in STOP_SIGNALS)


SINK_RUNNER = """
import sys
sys.dont_write_bytecode = True
sys.path.insert(0, %r)
import vhal_sink as vs


class Shell:
    # every --set answers the success line and an empty line, as OkShell does, at once
    def __init__(self):
        self.out = []

    def send(self, line):
        for part in line.rstrip("\\n").split("; "):
            if part == "echo":
                self.out.append("")
            elif part.startswith("echo "):
                self.out.append(part[5:])
            elif " --set " in part:
                self.out += ["Set property: synthetic success", ""]
            elif " --get " in part:
                self.out += ["VehiclePropValue{synthetic-get}", ""]
            elif part.startswith("dumpsys --pid "):
                self.out.append("409")
            elif part == "cat /proc/uptime":
                self.out.append("5000.00 1.00")
            elif part.startswith("cmd activity broadcast "):
                self.out.append("Broadcasting: Intent { }")

    def readline(self, timeout):
        return self.out.pop(0) if self.out else None

    def close(self):
        pass


class Device:
    serial = "emulator-5554"
    adb_path = "/fake/adb.exe"

    def tool_present(self):
        return True

    def get_state(self):
        return "device"

    def root(self):
        return True

    def boot_completed(self):
        return True

    def services(self):
        return ["  " + %r]

    def open_shell(self):
        return Shell()


sys.exit(vs.main(sys.argv[1:], device=Device()))
"""


def sink_runner(tmp_path):
    """vhal_sink.py's own main in a child process, on the real stdin and the real clock, with a device of the test's."""
    script = tmp_path / "sink_runner.py"
    script.write_text(SINK_RUNNER % (str(AAOS), SERVICE), encoding="utf-8")
    return [sys.executable, "-B", str(script)]


@pytest.mark.skipif(os.name != "posix", reason="a signal sent to a child process: POSIX only")
@pytest.mark.parametrize("sig", STOP_SIGNALS)
def test_a_stop_signal_with_stdin_still_open_ends_the_sink_with_0_and_its_counters(tmp_path, sig):
    # the live mode's usual end: the tap still runs, so the reader thread is blocked in its read when the signal comes
    ready_r, ready_w = os.pipe()
    data_r, data_w = os.pipe()
    p = subprocess.Popen(sink_runner(tmp_path) + ["--ready-fd", str(ready_w)], stdin=data_r, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, pass_fds=(ready_w,), env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))
    os.close(data_r)
    os.close(ready_w)
    try:
        assert select.select([ready_r], [], [], 20.0)[0] and os.read(ready_r, 1) == b"1"
        os.write(data_w, value_line(SPEED_KMH, 36.0, True))
        time.sleep(0.5)
        p.send_signal(sig)
        out, err = p.communicate(timeout=20)
    finally:
        os.close(ready_r)
        os.close(data_w)
        if p.poll() is None:
            p.kill()
            p.wait()
    assert b"Fatal Python error" not in err, err.decode("utf-8", "replace")
    assert p.returncode == 0, err.decode("utf-8", "replace")
    assert [x.split()[0] for x in out.decode().splitlines()] == list(ROW_ID)


def test_a_refused_start_exits_1_naming_why(tmp_path):
    clock = FakeClock()
    rc, dev, out, err = main_file(tmp_path, SMALL, dev=OkDevice(clock, root_ok=False))
    assert rc == 1 and "refused: adb root refused" in err and out == ""


def test_the_cli_starts_the_sink_before_it_reads_stdin():
    clock = FakeClock()
    dev = OkDevice(clock)
    order = []

    class In:
        def read1(self, n=-1):
            order.append(("read", list(dev.calls)))
            return b""
    out = io.StringIO()
    rc = vs.main([], device=dev, clock=clock, stdin=In(), out=out, err=io.StringIO(), install_signals=False)
    assert rc == 0
    assert order and "open_shell" in order[0][1]
    assert "R6 HAZARD_LIGHTS_STATE 0x11400e03: written 0" in out.getvalue()


def test_the_meta_option_reaches_the_sink(tmp_path):
    bad = tmp_path / "meta.json"
    bad.write_text("[]", encoding="utf-8")
    rc, dev, out, err = main_file(tmp_path, SMALL, meta=str(bad))
    assert rc == 1 and dev.calls == [] and "meta check" in err


def test_a_terminal_on_stdin_is_refused(monkeypatch):
    class Tty(io.BytesIO):
        def isatty(self):
            return True
    monkeypatch.setattr(sys, "stdin", types.SimpleNamespace(buffer=Tty(), isatty=lambda: True))
    clock = FakeClock()
    dev = OkDevice(clock)
    err = io.StringIO()
    assert vs.main([], device=dev, clock=clock, out=io.StringIO(), err=err, install_signals=False) == 1
    assert dev.calls == [] and "terminal" in err.getvalue()


def test_the_cli_names_adb_by_option_then_by_its_environment_variable(monkeypatch):
    monkeypatch.setenv("SDV_AAOS_ADB", "/env/adb.exe")
    assert vs.adb_path_of(None) == "/env/adb.exe"
    assert vs.adb_path_of("/opt/adb.exe") == "/opt/adb.exe"
    monkeypatch.delenv("SDV_AAOS_ADB")
    assert vs.adb_path_of(None) == "adb.exe"


# --- the real adb ----------------------------------------------------------------------------------------------------

class Runner:
    def __init__(self, answers):
        self.answers = answers
        self.calls = []
        self.timeouts = []

    def __call__(self, argv, timeout):
        assert timeout > 0
        self.calls.append(list(argv))
        self.timeouts.append(timeout)
        a = self.answers[tuple(argv[3:])]
        if isinstance(a, BaseException):
            raise a
        return a


def adb_dev(answers, per_tick=False):
    run = Runner(answers)
    return vs.AdbDevice("/w/adb.exe", "emulator-5554", run=run, per_tick=per_tick), run


def test_adb_device_calls_argument_for_argument():
    dev, run = adb_dev({("get-state",): (0, "device\r\n"), ("root",): (0, "synthetic adbd restart\n"),
                        ("wait-for-device",): (0, ""), ("shell", "id", "-u"): (0, "0\r\n"),
                        ("shell", "getprop", "sys.boot_completed"): (0, "1\n"),
                        ("shell", "dumpsys", "-l"): (0, "synthetic header:\n  " + SERVICE + "\r\n")})
    assert dev.get_state() == "device"
    assert dev.root() is True
    assert dev.boot_completed() is True
    assert [s.strip() for s in dev.services()] == ["synthetic header:", SERVICE]
    pre = ["/w/adb.exe", "-s", "emulator-5554"]
    assert run.calls == [pre + ["get-state"], pre + ["root"], pre + ["wait-for-device"], pre + ["shell", "id", "-u"],
                         pre + ["shell", "getprop", "sys.boot_completed"], pre + ["shell", "dumpsys", "-l"]]
    # only wait-for-device has the longer wait; every other call has ADB_CALL_S
    assert run.timeouts == [vs.ADB_CALL_S, vs.ADB_CALL_S, vs.ROOT_WAIT_S] + [vs.ADB_CALL_S] * 3


def test_adb_root_refused_on_a_user_build_and_a_failed_get_state():
    dev, run = adb_dev({("root",): (0, "synthetic root refusal\n"), ("wait-for-device",): (0, ""),
                        ("shell", "id", "-u"): (0, "2000\n"), ("get-state",): (1, "synthetic: device not found\n"),
                        ("shell", "getprop", "sys.boot_completed"): (0, "\n")})
    assert dev.root() is False
    assert dev.get_state() != "device" and "not found" in dev.get_state()
    assert dev.boot_completed() is False


def test_an_adb_call_that_times_out_raises_for_the_sink_to_name():
    dev, run = adb_dev({("get-state",): subprocess.TimeoutExpired("adb", 1)})
    with pytest.raises(subprocess.TimeoutExpired):
        dev.get_state()


def test_tool_present_reads_the_path(tmp_path):
    exe = tmp_path / "adb.exe"
    assert vs.AdbDevice(str(exe), "s", run=Runner({})).tool_present() is False
    exe.write_bytes(b"")
    assert vs.AdbDevice(str(exe), "s", run=Runner({})).tool_present() is True


ECHO = ("import sys\n"
        "out = sys.stdout.buffer\n"
        "for line in iter(sys.stdin.buffer.readline, b''):\n"
        "    line = line.rstrip(b'\\n')\n"
        "    if line == b'bye':\n"
        "        out.write(b'last-no-lf')\n"
        "        out.flush()\n"
        "        break\n"
        "    out.write(b'got:' + line + b'\\r\\n')\n"
        "    out.flush()\n")


def test_adb_shell_over_a_child_process():
    seen = []

    def popen(argv, **kw):
        seen.append(argv)
        return subprocess.Popen([sys.executable, "-c", ECHO], **kw)
    dev = vs.AdbDevice("/w/adb.exe", "emulator-5554", run=Runner({}), popen=popen)
    sh = dev.open_shell()
    try:
        assert seen == [["/w/adb.exe", "-s", "emulator-5554", "shell"]]
        sh.send("hello\n")
        assert sh.readline(10.0) == "got:hello\r"
        assert sh.readline(0.0) is None
        assert sh.readline(0.05) is None
        sh.send("bye\n")
        assert sh.readline(10.0) == "last-no-lf"
        with pytest.raises(vc.ShellEnded):
            sh.readline(10.0)
        with pytest.raises(vc.SHELL_ENDS):
            sh.readline(0.0)
        with pytest.raises(vc.SHELL_ENDS):
            for _ in range(50):
                sh.send("more\n")
    finally:
        sh.close()
        sh.close()


def test_the_per_tick_fallback_shell():
    line = vm.shell_line(3, [(ROW_ID["R4"], vm.set_command(vm.row("R4"), 8))])
    dev, run = adb_dev({("shell", line[:-1]): (0, "\n__vhb_p 0x11400400\r\nSet property: VehiclePropValue{}\r\n\n__vhb_t 3\n")},
                       per_tick=True)
    sh = dev.open_shell()
    sh.send(line)
    got = []
    while True:
        x = sh.readline(1.0)
        if x is None:
            break
        got.append(x)
    assert got == ["", "__vhb_p 0x11400400\r", "Set property: VehiclePropValue{}\r", "", "__vhb_t 3"]
    assert run.calls == [["/w/adb.exe", "-s", "emulator-5554", "shell", line[:-1]]]


def test_the_per_tick_fallback_ends_on_an_adb_failure():
    dev, run = adb_dev({("shell", "echo"): (1, "synthetic adb failure\n"),
                        ("shell", "echo; echo x"): subprocess.TimeoutExpired("adb", 1)}, per_tick=True)
    sh = dev.open_shell()
    sh.send("echo\n")
    assert sh.readline(1.0) == "synthetic adb failure"
    with pytest.raises(vc.ShellEnded):
        sh.readline(1.0)
    sh2 = dev.open_shell()
    with pytest.raises(vc.ShellEnded):
        sh2.send("echo; echo x\n")


def test_the_sink_over_the_fallback_shell_writes_and_reads_its_marker():
    clock = FakeClock()

    def answer(argv, timeout):
        if argv[3:] == ["shell", "id", "-u"]:
            return 0, "0\n"
        if argv[3:] == ["shell", "getprop", "sys.boot_completed"]:
            return 0, "1\n"
        if argv[3:] == ["shell", "dumpsys", "-l"]:
            return 0, "  " + SERVICE + "\n"
        if argv[3:4] == ["shell"]:
            out = ""
            for part in argv[4].split("; "):
                if part == "echo":
                    out += "\n"
                elif part.startswith("echo "):
                    out += part[5:] + "\n"
                elif " --set " in part:
                    out += "Set property: VehiclePropValue{}\n"
                else:
                    out += "VehiclePropValue{synthetic-get}\n"
            return 0, out
        return 0, "device\n" if argv[3:] == ["get-state"] else ""
    calls = []

    def run(argv, timeout):
        calls.append(argv)
        return answer(argv, timeout)

    class Present(vs.AdbDevice):
        def tool_present(self):
            return True
    dev = Present("/w/adb.exe", "emulator-5554", run=run, per_tick=True)
    sink = vc.Sink(dev, clock, lambda m: None)
    sink.start()
    sink.offer(GEARP, 1)
    sink.tick()
    assert sink.counts["R4"].written == 1 and sink.connected


# --- the launcher ----------------------------------------------------------------------------------------------------

def stack_literal(name):
    tree = ast.parse((STACK / "stack.py").read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for tgt in node.targets:
                if isinstance(tgt, ast.Name) and tgt.id == name:
                    return ast.literal_eval(node.value)
                if isinstance(tgt, ast.Tuple):
                    names = [e.id for e in tgt.elts if isinstance(e, ast.Name)]
                    if name in names:
                        return ast.literal_eval(node.value)[names.index(name)]
    raise KeyError(name)


def test_the_launchers_flags_are_the_stacks_own():
    assert vl.COMMON == stack_literal("COMMON")
    twin = (REPO / "sdv" / "cpp" / "lib" / "vhal.cpp").read_text(encoding="utf-8")
    assert ", ".join('"%s"' % w for w in vl.COMMON) in " ".join(twin.split())          # the C++ launcher's words, in order
    assert vl.FLEET_BROKER_PORT_BASE == stack_literal("FLEET_BROKER_PORT_BASE")
    assert vl.BROKER_HOST == "127.0.0.1" and vl.BROKER_PORT == 55555
    text = (STACK / "stack.py").read_text(encoding="utf-8")
    assert '"127.0.0.1", (55555 if INSTANCE is None else FLEET_BROKER_PORT_BASE + INSTANCE)' in text
    assert 'attr.DATABROKER: "sdv-stack-databroker" + SUFFIX' in text and vl.DATABROKER == "sdv-stack-databroker"
    assert 'SUFFIX = "" if INSTANCE is None else "-f%d" % INSTANCE' in text


NONCE = "0123456789abcdef"                                   # a made-up launch nonce
CID = "c0ffee" * 10 + "abcd"                                 # a made-up container ID


def test_the_tap_line_to_the_word():
    argv = vl.tap_argv("/usr/bin/docker", IMAGE_ID, 1000, 1001, 55555, "/r/sdv/aaos/vhal_tap.py", NONCE)
    assert argv == (["/usr/bin/docker", "run", "--rm", "--pull", "never", "--name", "sdv-aaos-tap", "--label",
                     "sdv.aaos.tap=" + NONCE, "--network", "host"] + stack_literal("COMMON")
                    + ["--read-only", "--user", "1000:1001", "-v", "/r/sdv/aaos/vhal_tap.py:/vhal_tap.py:ro",
                       "--entrypoint", "python", IMAGE_ID, "/vhal_tap.py", "127.0.0.1:55555"])
    for bad in ("--privileged", "-p", "--publish", "/var/run/docker.sock", "--cap-add"):
        assert not any(a == bad or a.startswith(bad + "=") or bad in a.split(":") for a in argv), bad
    for word in ("1", "", "0123456789ABCDEF", NONCE + "0", "x; rm"):
        with pytest.raises(ValueError):
            vl.tap_argv("/usr/bin/docker", IMAGE_ID, 1000, 1001, 55555, "/t.py", word)
    assert re.match(r"[0-9a-f]{16}\Z", vl.new_nonce()) and vl.new_nonce() != vl.new_nonce()


def test_the_sink_line():
    assert vl.sink_argv("/usr/bin/python3", "/r/sdv/aaos/vhal_sink.py", "emulator-5554", None, None, False) == [
        "/usr/bin/python3", "/r/sdv/aaos/vhal_sink.py", "--serial", "emulator-5554"]
    assert vl.sink_argv("py", "s.py", "emulator-5556", "/a/adb.exe", "/m.json", True) == [
        "py", "s.py", "--serial", "emulator-5556", "--adb", "/a/adb.exe", "--meta", "/m.json", "--per-tick-shell"]


def test_the_recorder_tag_is_read_from_images_json():
    images = json.loads((STACK / "images.json").read_text(encoding="utf-8"))
    assert vl.recorder_tag() == images["local"]["kuksa-csv-provider-recorder"]["tag"]


def test_the_recorder_tag_refused_when_images_json_lacks_it(tmp_path):
    p = tmp_path / "images.json"
    p.write_text('{"local": {}}', encoding="utf-8")
    with pytest.raises(vl.LaunchRefused, match="images.json"):
        vl.recorder_tag(p)


@pytest.mark.parametrize("instance, port", [(None, 55555), (0, 55560), (3, 55563)])
def test_the_port_of_the_stack_or_of_a_fleet_instance(instance, port):
    assert vl.broker_port(instance) == port
    assert vl.databroker_name(instance) == ("sdv-stack-databroker" if instance is None else "sdv-stack-databroker-f%d" % instance)


@pytest.mark.parametrize("beside", ["demo", "lab"])
def test_beside_a_demo_or_a_lab_replay_is_accepted(beside):
    vl.check_beside(beside)


@pytest.mark.parametrize("beside", ["exit-test", "step3", "record", "latency", "", "Demo", "anything"])
def test_beside_anything_else_is_refused_naming_the_rule(beside):
    with pytest.raises(vl.LaunchRefused, match="never runs beside an exit test, a step-3 run, a record run or a latency run"):
        vl.check_beside(beside)


def fake_proc(tmp_path, procs):
    root = tmp_path / "proc"
    root.mkdir(exist_ok=True)
    (root / "self").mkdir(exist_ok=True)
    (root / "version").write_text("x", encoding="utf-8")
    for pid, argv in procs.items():
        d = root / str(pid)
        d.mkdir(exist_ok=True)
        if argv is not None:
            (d / "cmdline").write_bytes(b"\0".join(a.encode() for a in argv) + b"\0")
    return root


@pytest.mark.parametrize("argv, why", [
    (["/home/u/sdv-sim-venv/bin/python", "sdv/stack/step3.py", "--mode", "can"], "step-3 run"),
    (["python3", "/x/sdv/stack/stack.py", "exit-test"], "exit test"),
    (["python3", "sdv/drill/drill.py", "run", "--record", "/r"], "record run"),
    (["python3", "tool.py", "--record=/r"], "record run"),
    (["/usr/bin/qemu-system-aarch64", "-M", "virt"], "QEMU guest"),
    (["/usr/bin/python3", "/abs/sdv/stack/step3.py"], "step-3 run"),
    (["python", "stack.py", "exit-test", "--name", "x"], "exit test"),
    (["qemu-system-x86_64", "-m", "1G"], "QEMU guest"),
    (["python3", "sdv/cloud/twinctl.py", "bundle", "--record", "abc"], "record run"),
])
def test_a_process_of_a_run_the_rule_names_is_found(tmp_path, argv, why):
    root = fake_proc(tmp_path, {11: ["bash"], 12: argv, 13: None})
    found = vl.scan_processes(root, own_pid=99)
    assert len(found) == 1 and found[0][0] == 12 and why in found[0][1], found


def test_benign_processes_and_the_launchers_own_are_not_found(tmp_path):
    root = fake_proc(tmp_path, {11: ["python3", "sdv/stack/stack.py", "replay", "--feed", "vcan"],
                                12: ["python3", "sdv/stack/stack.py", "up", "--feed", "ros"],
                                13: ["python3", "sdv/aaos/vhal_launch.py", "--record"],
                                14: ["vim", "step3.py.notes"],
                                15: ["python3", "sdv/stack/stack.py", "replay", "--feed", "dumpfile"],
                                16: ["bash", "-c", "echo --recorder"],
                                17: ["python3", "sdv/stack/stack.py", "down", "--exit-code-file", "x"]})   # another subcommand
    assert vl.scan_processes(root, own_pid=13) == []


TASKLIST_NONE = '"System Idle Process","0","Services","0","8 K"\r\n"explorer.exe","4100","Console","1","90,000 K"\r\n'


@pytest.mark.parametrize("name", ["CarlaUnreal.exe", "CarlaUnreal-Win64-Shipping.exe", "CarlaUE4.exe", "carlaunreal.exe"])
def test_a_carla_process_on_windows_refuses(name):
    text = TASKLIST_NONE + '"%s","4242","Console","1","1,000 K"\r\n' % name
    assert vl.carla_processes(text) == [name]
    with pytest.raises(vl.LaunchRefused, match="CARLA"):
        vl.check_windows(lambda argv, timeout: (0, text), "/mnt/c/Windows/System32/tasklist.exe")


def test_no_carla_process_passes():
    assert vl.carla_processes(TASKLIST_NONE) == []
    assert vl.carla_processes(TASKLIST_NONE + '"NotCarla.exe","4243","Console","1","1,000 K"\r\n') == []
    vl.check_windows(lambda argv, timeout: (0, TASKLIST_NONE), "/t/tasklist.exe")


@pytest.mark.parametrize("answer", [(1, "ERROR: Access denied\r\n"), (0, ""), (0, "INFO: nothing\r\n"),
                                    (0, '"a","b"\r\n')])
def test_a_tasklist_read_that_fails_refuses(answer):
    with pytest.raises(vl.LaunchRefused, match="the CARLA check"):
        vl.check_windows(lambda argv, timeout: answer, "/t/tasklist.exe")


class Docker:
    """Answers the launcher's docker queries from a table; notes every call."""

    def __init__(self, image=(0, IMAGE_ID + "\n"), ps=(0, ""), net=(1, "Error: No such container\n")):
        self.image, self.ps, self.net = image, ps, net
        self.calls = []

    def __call__(self, argv, timeout):
        self.calls.append(list(argv))
        if argv[1:2] == ["tasklist.exe"] or argv[0].endswith("tasklist.exe"):
            return 0, TASKLIST_NONE
        sub = argv[1:3]
        if sub == ["image", "inspect"]:
            return self.image
        if sub == ["ps", "-a"]:
            return self.ps
        if sub == ["container", "inspect"]:
            return self.net
        if sub[:1] in (["stop"], ["rm"]):
            return 0, ""
        raise AssertionError(argv)


def launch(tmp_path, argv, docker=None, procs=None, system="Linux", uid=1000, which=None, popen=None,
           install_signals=False):
    docker = docker if docker is not None else Docker()
    root = fake_proc(tmp_path, procs or {})
    out, err = io.StringIO(), io.StringIO()
    tools = {"docker": "/usr/bin/docker", "tasklist.exe": "/mnt/c/Windows/System32/tasklist.exe"}
    if which is not None:
        tools.update(which)
    rc = vl.main(argv, run=docker, popen=popen, proc_root=root, system=lambda: system, ids=lambda: (uid, uid),
                 which=lambda n: tools.get(n), out=out, err=err, install_signals=install_signals, nonce=lambda: NONCE)
    return rc, docker, out.getvalue(), err.getvalue()


def test_the_launcher_prints_the_pipe_and_starts_nothing(tmp_path):
    rc, docker, out, err = launch(tmp_path, ["--beside", "demo", "--print"])
    assert rc == 0, err
    tap = vl.tap_argv("/usr/bin/docker", IMAGE_ID, 1000, 1000, 55555, str(AAOS / "vhal_tap.py"), NONCE)
    sink = vl.sink_argv(sys.executable, str(AAOS / "vhal_sink.py"), "emulator-5554", None, None, False)
    import shlex
    assert out == shlex.join(tap) + " | " + shlex.join(sink) + "\n"
    assert not any(c[1:2] == ["run"] for c in docker.calls)
    assert "the line is for reading, not for running by hand" in err and "the rule is not checked again" in err


def test_a_negative_instance_is_a_usage_error(tmp_path):
    with pytest.raises(SystemExit) as e:
        launch(tmp_path, ["--beside", "demo", "--instance", "-1", "--print"])
    assert e.value.code == 2


@pytest.mark.parametrize("kw, why", [
    ({"system": "Windows"}, "WSL"),
    ({"uid": 0}, "root"),
    ({"which": {"docker": None}}, "docker not found"),
    ({"which": {"tasklist.exe": None}}, "the CARLA check"),
    ({"procs": {40: ["python3", "sdv/stack/step3.py"]}}, "step-3 run"),
    ({"docker": Docker(ps=(0, "other\nsdv-aaos-tap\n"))}, "sdv-aaos-tap"),
    ({"docker": Docker(net=(0, "container:abc\n"))}, "dumpfile"),
    ({"docker": Docker(net=(0, "none\n"))}, "dumpfile"),
    ({"docker": Docker(image=(1, "Error: No such image\n"))}, "recorder image"),
    ({"docker": Docker(image=(0, "synthetic/other-recorder\n"))}, "recorder image"),
])
def test_each_refusal_comes_before_anything_starts(tmp_path, kw, why):
    started = []
    rc, docker, out, err = launch(tmp_path, ["--beside", "demo"], popen=lambda *a, **k: started.append(a), **kw)
    assert rc == 1 and why in err and started == [], (rc, err)
    assert not any(c[1:2] in (["run"], ["stop"], ["rm"]) for c in docker.calls)


def left_tap(proc, word, cid=CID):
    """Docker with one sdv-aaos-tap whose launcher label is `word`, until it is removed by its ID."""
    there, calls = [cid], []

    def run(argv, timeout):
        calls.append(list(argv))
        if argv[1] == "rm":
            there.remove(argv[-1])
        elif argv[1:3] == ["ps", "-a"] and "label=sdv.aaos.launcher" in argv:
            return 0, "".join("%s sdv-aaos-tap %s\n" % (c, word) for c in there) if word else ""
        elif argv[1:3] == ["ps", "-a"]:
            return 0, "sdv-aaos-tap\n" * len(there)
        return 0, ""
    return run, calls, there


@pytest.fixture
def proc(tmp_path):
    """A /proc with this launcher (pid 50), process 1, and pid 40, a launcher that started at 700."""
    root = tmp_path / "proc-l"
    (root / "sys/kernel/random").mkdir(parents=True)
    (root / "sys/kernel/random/boot_id").write_text("01234567-89ab-cdef-0123-456789abcdef\n")
    (root / "self/ns").mkdir(parents=True)
    (root / "self/ns/pid").write_text("")

    def put(pid, start, state="S"):
        (root / str(pid)).mkdir(exist_ok=True)
        (root / str(pid) / "stat").write_text("%d (a (b) c) %s %s %d 0 0\n" % (pid, state, " ".join("0" * 18), start))
    put(1, 3)
    put(40, 700)
    put(os.getpid(), 900)
    return types.SimpleNamespace(root=root, put=put, word=vl.launcher_word(root, 40))


def test_a_tap_whose_own_launcher_was_killed_is_removed_and_the_next_one_starts(proc):
    assert proc.word and proc.word.endswith(".40.700")
    shutil.rmtree(proc.root / "40")
    run, calls, there = left_tap(proc.root, proc.word)
    err = io.StringIO()
    vl.clear_left_tap(run, "/usr/bin/docker", proc.root, err)
    assert there == [] and "has ended" in err.getvalue() and CID[:12] in err.getvalue()
    assert [c[1:] for c in calls if c[1] in ("stop", "rm")] == [["stop", "-t", "10", CID], ["rm", "-f", CID]]


@pytest.mark.parametrize("case", ["pid used again", "zombie"])
def test_a_launcher_is_told_from_a_later_process_with_its_pid(proc, case):
    proc.put(40, *((701,) if case == "pid used again" else (700, "Z")))
    assert vl.launcher_gone(proc.word, proc.root)


@pytest.mark.parametrize("case", ["lives", "no label", "another boot", "another namespace", "not a word", "hidden processes", "no stat"])
def test_a_tap_whose_launcher_is_not_known_to_have_ended_is_left_and_refuses_the_start(proc, case):
    word = proc.word
    if case != "lives":
        shutil.rmtree(proc.root / "40")
    if case == "no label":
        word = ""
    elif case == "another boot":
        word = "f" + word[1:]
    elif case == "another namespace":
        word = word.replace(".", ".9", 1)
    elif case == "not a word":
        word = "x.40.700"
    elif case == "hidden processes":
        shutil.rmtree(proc.root / "1")
    elif case == "no stat":
        (proc.root / "40").mkdir()
        (proc.root / "40" / "stat").write_text("40 (")
    run, calls, there = left_tap(proc.root, word)
    with pytest.raises(vl.LaunchRefused, match="not known to have ended"):
        vl.clear_left_tap(run, "/usr/bin/docker", proc.root, io.StringIO())
    assert there == [CID] and not [c for c in calls if c[1] in ("stop", "rm")]


@pytest.mark.skipif(not Path("/proc/self/stat").exists(), reason="needs Linux's /proc")
def test_this_process_is_not_gone_and_an_ended_one_is():
    p = subprocess.Popen(["sleep", "60"])
    try:
        word = vl.launcher_word(pid=p.pid)
        assert word and not vl.launcher_gone(word) and not vl.launcher_gone(vl.launcher_word())
    finally:
        p.kill()
        p.wait()
    assert vl.launcher_gone(word)


def test_beside_is_required_and_a_refused_value_names_the_rule(tmp_path):
    with pytest.raises(SystemExit):
        launch(tmp_path, [])
    rc, docker, out, err = launch(tmp_path, ["--beside", "record"])
    assert rc == 1 and "record run" in err and docker.calls == []


def test_the_launcher_asks_the_port_and_databroker_of_a_fleet_instance(tmp_path):
    rc, docker, out, err = launch(tmp_path, ["--beside", "lab", "--instance", "2", "--print"])
    assert rc == 0 and "127.0.0.1:55562" in out
    assert ["/usr/bin/docker", "container", "inspect", "-f", "{{.HostConfig.NetworkMode}}", "sdv-stack-databroker-f2"] in docker.calls


@pytest.mark.parametrize("mode, passes", [("host", True), ("sdv-stack-databroker-net", True), ("sdv-stack-databroker-f2-net", False),
                                          ("bridge", False), ("none", False)])
def test_a_databroker_on_the_hosts_loopback_passes(tmp_path, mode, passes):
    """In the host's namespace, or in its own of `stack.py up --standing` with its port published there."""
    rc, docker, out, err = launch(tmp_path, ["--beside", "demo", "--print"], docker=Docker(net=(0, mode + "\n")))
    assert (rc == 0) == passes, err


class Proc:
    """A fake child process. A sink handed --ready-fd writes the ready byte on it when `ready`; `done` is one that has
    already ended (poll gives rc at once); `on_popen` and `on_wait` run when it is made and in its wait()."""

    def __init__(self, argv, kw, rc=0, log=None, ready=True, done=False, on_popen=None, on_wait=None):
        self.argv, self.kw, self.rc = argv, kw, rc
        self.done = done
        self.log = log if log is not None else []
        self.signals = []
        self.on_wait = on_wait
        self.stdout = types.SimpleNamespace(close=lambda: None)
        self.name = "sink" if any(str(a).endswith("vhal_sink.py") for a in argv) else argv[1]
        self.log.append(("popen", self.name))
        if on_popen is not None:
            on_popen(self)
        if self.name == "sink" and ready and kw.get("pass_fds"):
            os.write(kw["pass_fds"][0], b"1")

    def poll(self):
        return self.rc if self.done else None

    def wait(self, timeout=None):
        self.log.append(("wait", self.name))
        if self.on_wait is not None:
            self.on_wait(self)
        self.done = True
        return self.rc

    def terminate(self):
        self.log.append(("terminate", self.name))
        self.done = True

    def kill(self):
        self.done = True

    def send_signal(self, sig):
        self.log.append(("signal", self.name))
        self.signals.append(sig)


def popen_of(procs, log, **per_name):
    """A popen that makes a Proc, with per_name["sink"] or per_name["run"] (the tap) as its keywords."""
    def popen(argv, **kw):
        name = "sink" if any(str(a).endswith("vhal_sink.py") for a in argv) else argv[1]
        p = Proc(argv, kw, log=log, **per_name.get(name, {}))
        procs.append(p)
        return p
    return popen


class LabelDocker(Docker):
    """Docker whose `ps -a` lists, once the tap has been stopped, `own` for this launch's label and another launcher's
    sdv-aaos-tap for the name."""

    def __init__(self, log, own=(CID,)):
        super().__init__()
        self.log = log
        self.own = own

    def __call__(self, argv, timeout):
        if argv[1:3] == ["ps", "-a"] and any(e[0] == "terminate" for e in self.log):
            self.calls.append(list(argv))
            if "label=sdv.aaos.tap=" + NONCE in argv:
                return 0, "".join(c + "\n" for c in self.own)
            if any(str(a).startswith("label=") for a in argv):
                return 0, ""
            return 0, "sdv-aaos-tap\n"
        return super().__call__(argv, timeout)


class Pipes:
    def __init__(self):
        self.made = []

    def __call__(self):
        r, w = os.pipe()
        self.made.append((r, w))
        return r, w


def stops(docker):
    return [c for c in docker.calls if c[1:2] in (["stop"], ["rm"])]


def test_the_run_path_starts_the_sink_first_and_the_tap_once_the_sinks_checks_passed():
    log, procs = [], []
    pipes = Pipes()
    docker = LabelDocker(log)
    rc = vl.run_pipe(["/usr/bin/docker", "run", "x"], ["py", "/r/sdv/aaos/vhal_sink.py", "--serial", "s"],
                     popen_of(procs, log), docker, "/usr/bin/docker", NONCE, False, io.StringIO(), pipe=pipes)
    assert rc == 0
    sink, tap = procs
    (data_r, data_w), (ready_r, ready_w) = pipes.made
    assert [e for e in log if e[0] == "popen"] == [("popen", "sink"), ("popen", "run")]
    assert sink.argv == ["py", "/r/sdv/aaos/vhal_sink.py", "--serial", "s", "--ready-fd", str(ready_w)]
    assert sink.kw == {"stdin": data_r, "pass_fds": (ready_w,)}
    assert tap.kw == {"stdin": subprocess.DEVNULL, "stdout": data_w}
    assert all(is_closed(fd) for fd in (data_r, data_w, ready_r, ready_w))
    assert log.index(("wait", "sink")) < log.index(("terminate", "run"))
    assert stops(docker) == [["/usr/bin/docker", "stop", "-t", "10", CID], ["/usr/bin/docker", "rm", "-f", CID]]


def test_a_sink_that_refuses_its_start_starts_no_container(tmp_path):
    log, procs = [], []
    docker = LabelDocker(log)
    rc, _d, out, err = launch(tmp_path, ["--beside", "demo"], docker=docker,
                              popen=popen_of(procs, log, sink={"rc": 1, "ready": False}))
    assert rc == 1, err
    assert [e for e in log if e[0] == "popen"] == [("popen", "sink")]
    assert not any(c[1:2] in (["run"], ["stop"], ["rm"]) for c in docker.calls)


def test_the_clean_up_touches_only_this_launchs_container(tmp_path):
    for own in ((CID,), ()):
        log, procs = [], []
        docker = LabelDocker(log, own=own)
        rc, _d, out, err = launch(tmp_path, ["--beside", "demo"], docker=docker, popen=popen_of(procs, log))
        assert rc == 0, err
        assert ["/usr/bin/docker", "ps", "-a", "-q", "--no-trunc", "--filter", "label=sdv.aaos.tap=" + NONCE] in docker.calls
        want = [["/usr/bin/docker", "stop", "-t", "10", CID], ["/usr/bin/docker", "rm", "-f", CID]] if own else []
        assert stops(docker) == want, docker.calls


def test_the_run_path_gives_the_sinks_exit_status(tmp_path):
    log, procs = [], []
    rc, docker, out, err = launch(tmp_path, ["--beside", "demo"], docker=LabelDocker(log, own=()),
                                  popen=popen_of(procs, log, sink={"rc": 1}))
    assert rc == 1


def test_a_tap_that_ended_by_itself_fails_the_launch(tmp_path):
    for sink_rc, want in ((0, 1), (3, 3)):
        log, procs = [], []
        rc, _d, out, err = launch(tmp_path, ["--beside", "demo"], docker=LabelDocker(log, own=()),
                                  popen=popen_of(procs, log, sink={"rc": sink_rc}, run={"rc": 125, "done": True}))
        assert rc == want and "the tap ended by itself with status 125" in err, (rc, err)
    log, procs = [], []
    rc, _d, out, err = launch(tmp_path, ["--beside", "demo"], docker=LabelDocker(log, own=()),
                              popen=popen_of(procs, log, run={"rc": 0, "done": True}))
    assert rc == 0 and "ended by itself" not in err


@pytest.mark.skipif(not hasattr(signal, "SIGHUP"), reason="SIGHUP is POSIX only")
def test_sighup_is_passed_on_as_sigterm_and_the_handlers_are_put_back(tmp_path, caught):
    got, mine = caught
    log, procs = [], []
    rc, _d, out, err = launch(tmp_path, ["--beside", "demo"], docker=LabelDocker(log, own=()), install_signals=True,
                              popen=popen_of(procs, log, sink={"on_wait": lambda p: os.kill(os.getpid(), signal.SIGHUP)}))
    sink, tap = procs
    assert got == [] and sink.signals == [signal.SIGTERM] and tap.signals == [signal.SIGTERM], (got, log)
    assert all(signal.getsignal(s) is mine for s in STOP_SIGNALS)


@pytest.mark.skipif(os.name != "posix", reason="a signal sent to the process itself: POSIX only")
def test_run_pipe_forwards_a_stop_signal_to_the_sink_and_to_the_tap_itself(caught):
    got, mine = caught
    log, procs = [], []
    err = io.StringIO()
    rc = vl.run_pipe(["/usr/bin/docker", "run", "x"], ["py", "/r/sdv/aaos/vhal_sink.py"],
                     popen=popen_of(procs, log, sink={"on_wait": lambda p: os.kill(os.getpid(), signal.SIGTERM)}),
                     run=LabelDocker(log, own=()), docker="/usr/bin/docker", nonce=NONCE, install_signals=True, err=err)
    sink, tap = procs
    assert rc == 0 and got == [], (rc, got, err.getvalue())
    assert sink.signals == [signal.SIGTERM] and tap.signals == [signal.SIGTERM]
    assert log.index(("signal", "run")) < log.index(("terminate", "run"))     # forwarded, not only the clean-up's terminate


TAP_STUB = ("import signal, sys, time\n"
            "def stop(n, f):\n"
            "    time.sleep(1.5)\n"         # as `docker run` takes a while to end: the sink's stdin outlives its stop
            "    sys.exit(0)\n"             # as vhal_tap ends on a stop: status 0
            "signal.signal(signal.SIGTERM, stop)\n"
            "sys.stdout.buffer.write(%r)\n"
            "sys.stdout.flush()\n"
            "time.sleep(60)\n")


@pytest.mark.skipif(os.name != "posix", reason="a signal sent to the process itself: POSIX only")
def test_run_pipe_on_real_processes_gives_0_on_a_stop_signal(tmp_path, caught):
    got, mine = caught
    procs = []
    sink_err = tmp_path / "sink.err"

    def popen(argv, **kw):
        if argv[:1] == [sys.executable] and "sink_runner.py" in " ".join(argv):
            with open(sink_err, "wb") as f:
                p = subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=f, **kw)
        else:
            p = subprocess.Popen(argv, stderr=subprocess.DEVNULL, **kw)
            threading.Timer(0.5, os.kill, (os.getpid(), signal.SIGTERM)).start()
        procs.append(p)
        return p
    err = io.StringIO()
    tap = [sys.executable, "-B", "-c", TAP_STUB % value_line(SPEED_KMH, 36.0, True)]
    try:
        rc = vl.run_pipe(tap, sink_runner(tmp_path), popen=popen, run=lambda argv, timeout: (0, ""), docker="docker",
                         nonce=NONCE, install_signals=True, err=err)
    finally:
        for p in procs:
            if p.poll() is None:
                p.kill()
                p.wait()
    text = sink_err.read_text(encoding="utf-8", errors="replace")
    assert len(procs) == 2 and got == [], (got, err.getvalue())
    assert "Fatal Python error" not in text, text
    assert rc == 0, (rc, err.getvalue(), text)


@pytest.mark.skipif(os.name != "posix", reason="a signal sent to the process itself: POSIX only")
def test_a_signal_before_the_tap_starts_means_it_never_does(tmp_path, caught):
    got, mine = caught
    log, procs = [], []
    rc, docker, out, err = launch(tmp_path, ["--beside", "demo"], docker=LabelDocker(log, own=()), install_signals=True,
                                  popen=popen_of(procs, log, sink={"on_popen": lambda p: os.kill(os.getpid(), signal.SIGTERM)}))
    assert got == [] and [e for e in log if e[0] == "popen"] == [("popen", "sink")], (got, log)
    assert procs[0].signals == [signal.SIGTERM]
    assert not any(c[1:2] in (["run"], ["stop"], ["rm"]) for c in docker.calls)


STUB_DOCKER = """#!/bin/sh
echo "$*" >> "$STUB_LOG"
case "$1 $2" in
  "image inspect") echo "sha256:%s" ;;
  "ps -a") ;;
  "container inspect") echo "Error: No such container: $6" >&2; exit 1 ;;
  *) echo "unexpected" >&2; exit 3 ;;
esac
""" % ("ab" * 32)
STUB_TASKLIST = """#!/bin/sh
printf '"System Idle Process","0","Services","0","8 K"\\r\\n"explorer.exe","4100","Console","1","90,000 K"\\r\\n'
"""


@pytest.mark.skipif(os.name != "posix", reason="the launcher runs in WSL; a stub on PATH needs a POSIX shell")
def test_with_a_stub_docker_on_path_the_line_is_printed_and_nothing_runs(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, text in (("docker", STUB_DOCKER), ("tasklist.exe", STUB_TASKLIST)):
        p = bin_dir / name
        p.write_text(text, encoding="utf-8")
        p.chmod(0o755)
    log = tmp_path / "stub.log"
    monkeypatch.setenv("STUB_LOG", str(log))
    monkeypatch.setenv("PATH", str(bin_dir) + os.pathsep + os.environ.get("PATH", ""))
    root = fake_proc(tmp_path, {})
    out, err = io.StringIO(), io.StringIO()
    rc = vl.main(["--beside", "demo", "--serial", "emulator-5556", "--print"], proc_root=root, out=out, err=err,
                 install_signals=False)
    assert rc == 0, err.getvalue()
    line = out.getvalue()
    docker = str(bin_dir / "docker")
    assert re.match(re.escape(docker) + r" run --rm --pull never --name sdv-aaos-tap --label sdv\.aaos\.tap=[0-9a-f]{16} "
                    r"--network host --cap-drop ALL --security-opt no-new-privileges ", line), line
    assert " --read-only --user %d:%d -v %s:/vhal_tap.py:ro --entrypoint python sha256:%s /vhal_tap.py 127.0.0.1:55555 | " % (
        os.getuid(), os.getgid(), AAOS / "vhal_tap.py", "ab" * 32) in line
    assert line.rstrip("\n").endswith("vhal_sink.py --serial emulator-5556")
    calls = log.read_text(encoding="utf-8").splitlines()
    assert "image inspect -f {{.Id}} %s" % vl.recorder_tag() in calls, calls
    assert not any(c.startswith(("run", "stop", "rm")) for c in calls), calls


# --- the package -----------------------------------------------------------------------------------------------------

def test_the_new_modules_import_the_standard_library_and_sdv_aaos_only():
    own = {"vhal_map", "vhal_core", "vhal_form"}
    for name in ("vhal_sink.py", "vhal_launch.py"):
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


def test_the_new_files_are_lf_only():
    for p in [AAOS / n for n in CLI_FILES] + [AAOS / "README.md", Path(__file__)]:
        assert b"\r" not in p.read_bytes(), p


def test_no_new_module_shares_a_name_with_cis_mypy_paths():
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
    assert not {Path(n).stem for n in CLI_FILES} & others
    assert "sdv/aaos" in words


def readme():
    return (AAOS / "README.md").read_text(encoding="utf-8")


def test_the_readme_holds_the_new_sections_before_integration_limits():
    heads = [ln for ln in readme().split("\n") if ln.startswith("## ")]
    ab1 = ["## The map", "## The shell", "## The sink", "## The meta check", "## Where it runs", "## Integration limits",
           "## Tests", "## What this does not demonstrate"]
    assert [h for h in heads if h in ab1] == ab1
    new = heads[heads.index("## Where it runs") + 1:heads.index("## Integration limits")]
    assert new == ["## The tap", "## The file mode", "## The launcher", "## The CLI"], heads


def test_the_readme_states_the_launchers_refusals_and_the_tap_flags():
    text = " ".join(readme().split())
    for words in ("never runs beside an exit test, a step-3 run or a record run",
                  "never while a CARLA 0.10.0 server runs on Windows",
                  "No AAOS image material is included",
                  "--network host", "every capability dropped", "no-new-privileges", "a read-only root", "the host user",
                  "mounted read-only", "--beside", "--from-witness", "R6 has no source",
                  "test_sdv_aaos_tap.py"):
        assert words in text, words


def test_the_readme_intro_file_table_is_contiguous_through_the_launcher_row():
    lines = readme().split(chr(10))
    head = lines.index("| file | what it is |")
    last = next(i for i, ln in enumerate(lines) if ln.startswith("| `vhal_launch.py` |"))
    assert last > head
    assert all(ln.startswith("|") for ln in lines[head:last + 1]), lines[head:last + 1]


def test_the_readme_says_where_the_rules_checks_run_and_what_print_is_for():
    text = readme()
    lines = text.split("\n")
    at = [i for i, ln in enumerate(lines) if ln.startswith("    python3 sdv/aaos/vhal_launch.py")]
    assert len(at) == 1, at
    synopsis = lines[at[0]] + " " + lines[at[0] + 1].strip()        # the synopsis and its one continuation line
    assert "[--instance K] [--per-tick-shell] [--print]" in synopsis, synopsis
    flat = " ".join(text.split())
    for words in ("the file mode and a sink run by hand make no check: there the rule, the CARLA check included, is the operator's",
                  "once, at its start", "for reading, not for running by hand", "by its own label",
                  "The sink starts first", "0 or more"):
        assert words in flat, words
    file_mode = text[text.index("## The file mode"):text.index("## The launcher")]
    assert "the rule of where the bridge runs, the CARLA check included, is the operator's" in " ".join(file_mode.split())


# --- the reader's ends, the file mode's pace, the launcher's stop and order, the ready byte, the tap's stop -----------

class Chunks:
    """A stream without a descriptor whose read1 gives the parts in turn, then the end."""

    def __init__(self, parts):
        self.parts = list(parts)

    def read1(self, n=-1):
        return self.parts.pop(0) if self.parts else b""


def test_the_tail_of_a_too_long_line_pending_at_the_end_gives_no_fragment():
    # LINE_MAX bytes with no LF, then 10 more with none, then the end: the tail is part of the long line
    assert read_all(vs.stdin_reader(Chunks([b"q" * vs.LINE_MAX, b"0123456789"]))) == [vs.TOO_LONG, vs.EOF]


def test_a_last_line_of_exactly_line_max_bytes_with_no_lf_is_too_long():
    # the boundary for a last line with no LF is that of a line with its LF: LINE_MAX bytes and the LF it
    # lacks are longer than LINE_MAX, so it is too long; one byte less is given
    assert read_all(vs.stdin_reader(Chunks([b"z" * vs.LINE_MAX]))) == [vs.TOO_LONG, vs.EOF]
    short = b"z" * (vs.LINE_MAX - 1)
    assert read_all(vs.stdin_reader(Chunks([short]))) == [short, vs.EOF]


def test_a_read_that_raises_valueerror_gives_the_end_and_no_thread_error(monkeypatch):
    # a read of a closed stream raises ValueError; the reader takes it as the end, no thread error
    raised = []
    monkeypatch.setattr(threading, "excepthook", lambda a: raised.append(a.exc_type))

    class Closed:
        def __init__(self):
            self.reads = 0

        def read1(self, n=-1):
            self.reads += 1
            if self.reads == 1:
                return b'{"a": 1}\n'
            raise ValueError("read of closed file")
    assert read_all(vs.stdin_reader(Closed())) == [b'{"a": 1}\n', vs.EOF]
    time.sleep(0.2)
    assert raised == []


def test_the_file_mode_wakes_at_a_records_due_time_before_poll_s(tmp_path):
    # two records 0.005 s apart; the wait between them is that, not POLL_S
    w = vs.load_witness(witness_log(tmp_path / "w.jsonl", [w_value(SPEED, 1.0, 10.0), w_value(SPEED, 2.0, 10.005)]))
    clock = FakeClock()
    sink = RecSink(clock)
    t0 = clock.t
    assert vs.run_file(sink, w, clock, lambda: False, lambda m: None) == 0
    assert abs(clock.slept[0] - 0.005) < 1e-6, clock.slept
    offers = [e[1] - t0 for e in sink.events if e[0] == "offer"]
    assert len(offers) == 2 and abs(offers[1] - 0.005) < 1e-6, offers


def test_a_tap_that_ignores_sigterm_is_killed_after_stop_wait_s():
    log = []

    class Stubborn:
        def poll(self):
            return None

        def terminate(self):
            log.append("terminate")

        def wait(self, timeout=None):
            log.append(("wait", timeout))
            if timeout is not None:
                raise subprocess.TimeoutExpired("tap", timeout)
            return -9

        def kill(self):
            log.append("kill")
    vl._stop(Stubborn())
    assert log == ["terminate", ("wait", vl.STOP_WAIT_S), "kill", ("wait", None)], log


class CarlaDocker(Docker):
    """Docker whose tasklist read lists a CARLA server."""

    def __call__(self, argv, timeout):
        if argv[0].endswith("tasklist.exe"):
            self.calls.append(list(argv))
            return 0, TASKLIST_NONE + '"CarlaUnreal.exe","4242","Console","1","1,000 K"\r\n'
        return super().__call__(argv, timeout)


def test_the_windows_check_comes_before_the_process_check(tmp_path):
    # the docstring's order; a CARLA server and a step-3 run at once give the CARLA refusal
    rc, docker, out, err = launch(tmp_path, ["--beside", "demo", "--print"], docker=CarlaDocker(),
                                  procs={40: ["python3", "sdv/stack/step3.py"]})
    assert rc == 1 and "CARLA" in err and "step-3" not in err, err


def test_a_container_whose_name_only_starts_with_the_taps_is_not_refused(tmp_path):
    rc, docker, out, err = launch(tmp_path, ["--beside", "demo", "--print"],
                                  docker=Docker(ps=(0, "sdv-aaos-tap-old\nx-sdv-aaos-tap\n")))
    assert rc == 0, err


class StopInStart(OkDevice):
    """A device whose start is passed at once (boot complete, no wait), with a stop signal landing during it."""

    def boot_completed(self):
        os.kill(os.getpid(), signal.SIGTERM)
        return super().boot_completed()


@pytest.mark.skipif(os.name != "posix", reason="a signal sent to the process itself: POSIX only")
def test_a_stop_during_a_start_that_never_waits_closes_the_ready_fd_unwritten(tmp_path, caught):
    r, w = os.pipe()
    try:
        rc, dev, out, err = main_file(tmp_path, SMALL, dev=StopInStart(FakeClock()), ready_fd=w, install_signals=True)
        assert rc == 0 and is_closed(w) and os.read(r, 1) == b"", err
    finally:
        os.close(r)
    assert caught[0] == []


def test_a_stop_line_of_the_tap_logs_no_source_lost():
    calls, logs = [], []
    sink = types.SimpleNamespace(source_lost=lambda: calls.append("source_lost"), offer=lambda p, v: calls.append(p))
    vs.Feed(sink, logs.append).line(b'{"event": "stop", "counts": {}, "signal": 15}\n')
    assert calls == [] and logs == ["tap: stopped"], (calls, logs)


def test_a_stop_before_the_call_is_registered_still_cancels_it():
    # the stop lands while Subscribe has not returned, so stop() sees no call to cancel
    call = FakeCall([all_five()])

    class Early(Grpc):
        def Subscribe(self, request, wait_for_ready=False):
            tap.stop()
            return super().Subscribe(request, wait_for_ready)
    g = Early([call])
    out = io.StringIO()
    tap = vt.Tap("127.0.0.1:55555", g.modules, out, sleep=lambda s: None)
    assert tap.run() == 0
    assert call.cancelled
    assert [json.loads(x)["event"] for x in out.getvalue().splitlines()] == ["stop"]
