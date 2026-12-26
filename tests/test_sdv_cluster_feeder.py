"""Instrument cluster feeder: the feeder, `feed.py play FILE` and `feed.py broker`, and its deploy set for the Orin
(sdv/cluster).

What is tested, and how:

- The read: one kuksa.val.v2 GetValues of the six paths per tick, in slot order, with READ_DEADLINE_MS, on a channel
  the reader opens with ("grpc.use_local_subchannel_pool", 1). Held here with stand-in grpc modules: a read that fails
  (an error status, the deadline, no connection, a reply of the wrong length) closes the channel, and the next read opens a
  new one; a read that succeeds keeps it.
- The tick: a slot is present only from a data point with a value in that tick's read, the hazard included; a tick
  whose read fails sends nothing, and the feeder keeps no value from one tick to the next ("databroker gone, feeder
  alive"); each value is passed as the databroker serves it, in its own typed field, and a value in another field, a gear
  outside int8, a periodic value with no stamp or a non-finite one makes its slot absent. A failing stretch logs each
  kind of failure once, however the kinds alternate, and one line when reads succeed again.
- The age bound, with a stepped clock and a held databroker value: each periodic slot is sent absent once its stamp
  is more than FEED_AGE_MAX_MS old, by kind 4's rule (now less the stamp, truncated to ms), or lies
  ahead of now, and the hazard once its stamp is more than SLOW_AGE_MAX_MS old; the age field is
  the oldest present periodic value's, and the hazard never enters it.
- The socket: bound to its address and then connected, before the first read; on Linux a connected UDP socket is
  no listener (ESTABLISHED in /proc/net/udp, so `ss -l` lists it not); a send the receiver refuses is counted and the
  feeder goes on. The hosts are IPv4 literals in loopback or RFC 1918, the databroker a loopback literal with a port.
- play FILE: its JSON lines, each a state held for hold_ms (a multiple of the tick, at most HOLD_MAX_MS) or a silent
  stretch, are refused whole before anything is sent when any line is wrong (a slot named with null, and a line nested
  too deeply for json, among them); then each state is sent once per tick, seq from 1, its hold counted, never expanded.
- The tick loop: a fixed grid of TICK_MS; a late tick skips to the next grid point and is counted.
- The command line: usage, the refusals (exit 2, nothing sent, no argument's value echoed, argparse's own refusals
  included), no option taken by an abbreviation, play end to end over loopback, and the start under `python -I`.
- The deploy set: wheelhouse.txt names the 25 wheels of the two aarch64 locks (17 and 9, typing-extensions in
  both under one hash) by name, version, file and sha256; feeder-deploy.sha256 is the set's manifest (the feeder's files
  and the wheels), current, and checked against the files here; `deployset.py verify DIR` refuses a manifest that does
  not name exactly the set (the feeder's files, and each wheel of DIR's wheelhouse.txt by its sha256, each once), and a
  missing, an extra or an altered file, a symbolic link among the extra; feeder-start.sh starts feed.py broker under
  taskset on SDV_CONTAINER_CPUSET and refuses that variable as the stack does (core 0, 1, 2 or 4 among its rules), and a
  missing address, before anything runs.
- Over real gRPC (a stub databroker on loopback, with grpcio and kuksa-client 0.6.0 at the recorder lock's pins): the
  feeder started before its stub sends its first datagram in the first tick after the stub serves; with the stub gone
  it sends nothing, and again in the first tick after the stub is back; a data point with no value makes its slot
  absent; NOT_FOUND sends nothing; the broker command ends on SIGTERM with exit 0.
- The package's own rules: no __init__.py; feed.py imports the standard library and clfeed at module level (grpc and
  kuksa only inside the reader), deployset.py the standard library only; no module name CI's mypy would see twice; the
  six paths in every run type's generated catalogue with the slot's datatype; the README's section; LF only.

Nothing here is a result: every value is the design's, a design value of sdv/cluster or a hand case.

What this does NOT show: the feeder on the Orin, or against the stack's own databroker (the gRPC tests use a stub that
serves GetValues); any timing (the gRPC tests are
functional: which tick sends, not how fast); the receiver's side (feed step), the renderer or the QNX build;
anything about the wheels themselves (no wheel is downloaded or installed here); and any safety property: the cluster
judges nothing.

The gRPC tests need a Python with grpcio and kuksa-client 0.6.0: SDV_FEED_GRPC_PYTHON, or this one, or
~/sdv-cache/probe-venv/bin/python (WSL's). Without one they skip, as the connector's broker tests are
left out of hosted CI; under SDV_REQUIRE_FEED_GRPC=1 they fail instead. The socket and start-line tests need Linux.
"""
import ast
import hashlib
import json
import math
import os
import re
import shutil
import signal
import socket
import struct
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
CLUSTER = REPO / "sdv" / "cluster"
FEED = CLUSTER / "feed.py"
DEPLOYSET = CLUSTER / "deployset.py"
START = CLUSTER / "feeder-start.sh"
WHEELHOUSE = CLUSTER / "wheelhouse.txt"
MANIFEST = CLUSTER / "feeder-deploy.sha256"
README = CLUSTER / "README.md"
GEN = REPO / "sdv-out" / "gen"
TOOLING = REPO / ".github" / "workflows" / "tooling.yml"
RECORDER_LOCK = REPO / "sdv" / "stack" / "recorder" / "requirements.aarch64.lock"
SIM_LOCK = REPO / "sdv" / "sim" / "requirements.aarch64.lock"
RECORDER_LOCK_X86 = REPO / "sdv" / "stack" / "recorder" / "requirements.lock"
REQUIRE_ENV = "SDV_REQUIRE_GEN"
GRPC_PY_ENV = "SDV_FEED_GRPC_PYTHON"
REQUIRE_GRPC_ENV = "SDV_REQUIRE_FEED_GRPC"
PROBE_VENV_PY = Path.home() / "sdv-cache" / "probe-venv" / "bin" / "python"

_saved = sys.dont_write_bytecode
sys.dont_write_bytecode = True
if str(CLUSTER) not in sys.path:
    sys.path.insert(0, str(CLUSTER))
import clfeed as cf  # noqa: E402
import deployset as ds  # noqa: E402
import feed as fd  # noqa: E402

sys.dont_write_bytecode = _saved

NS = 1_000_000_000
MS = 1_000_000
S = 1_800_000_000 * NS                    # a databroker stamp on CLOCK_REALTIME, in ns
SLOTS = ("v", "a_x", "steer", "gear", "hazard", "ctl_v")          # by flag bit, b0..b5
PERIODIC = ("v", "a_x", "steer", "gear", "ctl_v")
FLAG = {"v": 0x01, "a_x": 0x02, "steer": 0x04, "gear": 0x08, "hazard": 0x10, "ctl_v": 0x20}
SPAN = {"v": (24, 28), "a_x": (28, 32), "steer": (32, 36), "ctl_v": (36, 40), "gear": (40, 41), "hazard": (41, 42)}
# The design's six paths, in slot order, with the typed field kuksa.val.v2 serves each in and the datatype
# the generated catalogue gives it.
PATHS = ("Vehicle.DualVm.Motion.LongitudinalVelocity", "Vehicle.Acceleration.Longitudinal",
         "Vehicle.Chassis.Axle.Row1.SteeringAngle", "Vehicle.Powertrain.Transmission.CurrentGear",
         "Vehicle.Body.Lights.Hazard.IsSignaling", "Vehicle.DualVm.ControlCommand.Velocity")
KIND = {"v": "float", "a_x": "float", "steer": "float", "gear": "int32", "hazard": "bool", "ctl_v": "float"}
DATATYPE = {"v": "float", "a_x": "float", "steer": "float", "gear": "int8", "hazard": "boolean", "ctl_v": "float"}
HELD = dict(v=13.5, a_x=0.5, steer=-2.0, gear=3, hazard=True, ctl_v=12.0)
NOVALUE = object()
DEPLOY_FILES = ("clfeed.py", "deployset.py", "feed.py", "feeder-start.sh", "wheelhouse.txt")
NEW_FILES = ("feed.py", "deployset.py", "feeder-start.sh", "wheelhouse.txt", "feeder-deploy.sha256")


def f2b(x):
    return struct.unpack("<I", struct.pack("<f", x))[0]


def pts(stamp=S, stamps=None, **over):
    """Six data points as the reader hands them over, in slot order: each slot's value from HELD unless given, its
    stamp `stamp` unless `stamps` names another; NOVALUE makes a data point with no value."""
    vals = dict(HELD, **over)
    out = []
    for name in SLOTS:
        st = (stamps or {}).get(name, stamp)
        v = vals[name]
        out.append(fd.Point(None, None, st) if v is NOVALUE else fd.Point(KIND[name], v, st))
    return out


class Reader:
    """A databroker stand-in for Feeder: each read returns the next item of `script` (six points, or an exception it
    raises), and the last one again once the script is used up."""

    def __init__(self, *script):
        self.script = list(script)
        self.reads = 0

    def read(self):
        item = self.script[min(self.reads, len(self.script) - 1)]
        self.reads += 1
        if isinstance(item, BaseException):
            raise item
        return list(item)

    def close(self):
        pass


class Rig:
    """A Feeder on a stepped clock with a send that keeps what it is given."""

    def __init__(self, reader, rt=S):
        self.rt = rt
        self.mono = 7 * NS
        self.sent = []
        self.logs = []
        self.feeder = fd.Feeder(reader, self.sent.append, realtime_ns=lambda: self.rt, monotonic_ns=lambda: self.mono,
                                log=self.logs.append)

    def tick(self):
        return self.feeder.tick()


def present(buf):
    f = cf.decode(buf)
    return {s for s in SLOTS if f.flags & FLAG[s]}


# ============================================================ the constants and the paths

def test_the_constants_are_the_specifications_design_values():
    assert fd.TICK_MS == 100 and fd.TICK_NS == 100 * MS
    assert fd.READ_DEADLINE_MS == 50 and fd.READ_DEADLINE_MS < fd.TICK_MS
    assert fd.FEED_AGE_MAX_MS == cf.FEED_AGE_MAX_MS == 500
    assert fd.PORT == cf.PORT == 7190
    assert fd.DATABROKER == "127.0.0.1:55555"
    assert fd.CHANNEL_OPTIONS == (("grpc.use_local_subchannel_pool", 1),)


def test_the_six_paths_are_the_slots_in_flag_order_with_their_typed_fields():
    assert fd.PATHS == PATHS
    assert cf.SLOT_NAMES == SLOTS
    assert fd.KINDS == tuple(KIND[s] for s in SLOTS)


def test_the_six_paths_are_in_every_run_type_s_generated_catalogue_with_the_slot_s_datatype():
    cats = sorted(GEN.glob("vss-databroker*.json"))
    if len(cats) < 4:
        value = os.environ.get(REQUIRE_ENV)
        if value == "1":
            pytest.fail("%s=1 and the generated catalogues are missing from %s" % (REQUIRE_ENV, GEN), pytrace=False)
        pytest.skip("needs the generated catalogues (sdv/vss/generate.py)")
    for cat in cats:
        tree = json.loads(cat.read_text(encoding="utf-8"))
        for name, path in zip(SLOTS, PATHS):
            node = {"children": tree}
            for part in path.split("."):
                node = node["children"][part]
            assert node["datatype"] == DATATYPE[name], (cat.name, path, node["datatype"])


# ============================================================ the tick

def test_each_value_is_passed_as_the_databroker_serves_it():
    rig = Rig(Reader(pts(v=13.9, a_x=-0.3, steer=12.25, gear=-1, hazard=False, ctl_v=13.89, stamp=S - 35 * MS)))
    d = rig.tick()
    f = cf.decode(d)
    assert len(d) == 48 and f.seq == 1 and f.mono_ns == 7 * NS
    assert present(d) == set(SLOTS)
    assert f.bits("v") == f2b(13.9) and f.bits("a_x") == f2b(-0.3) and f.bits("steer") == f2b(12.25)
    assert f.bits("ctl_v") == f2b(13.89) and f.gear == -1 and f.hazard == 0
    assert f.age_ms == 35
    assert rig.sent == [d]


def test_the_databroker_gone_the_feeder_alive_sends_nothing_after_a_failed_read_until_a_read_succeeds():
    script = [pts(), pts(v=1.0), fd.ReadFailed("UNAVAILABLE"), fd.ReadFailed("DEADLINE_EXCEEDED"), fd.ReadFailed("no connection"),
              pts(**{s: NOVALUE for s in PERIODIC}), pts(v=2.0)]
    rig = Rig(Reader(*script))
    out = [rig.tick() for _ in script]
    assert [d is not None for d in out] == [True, True, False, False, False, True, True]
    assert rig.sent == [d for d in out if d is not None]
    assert [cf.decode(d).seq for d in rig.sent] == [1, 2, 3, 4]
    assert present(out[5]) == {"hazard"}, "no value is kept from the tick before the failed reads"
    assert cf.decode(out[5]).age_ms == 0
    assert present(out[6]) == set(SLOTS) and cf.decode(out[6]).v == 2.0
    assert rig.feeder.n["read_failed"] == 3 and rig.feeder.n["sent"] == 4
    assert any("UNAVAILABLE" in ln for ln in rig.logs) and any("read ok" in ln for ln in rig.logs)


def test_a_failed_read_at_the_start_sends_nothing():
    rig = Rig(Reader(fd.ReadFailed("UNAVAILABLE"), fd.ReadFailed("UNAVAILABLE"), pts()))
    assert [rig.tick(), rig.tick()] == [None, None] and rig.sent == []
    assert cf.decode(rig.tick()).seq == 1
    assert sum("read failed" in ln for ln in rig.logs) == 1, "one line for a run of one failure"


def test_a_failing_stretch_logs_each_kind_of_failure_once_however_the_kinds_alternate():
    """A databroker that answers DEADLINE_EXCEEDED and UNAVAILABLE in turn, tick by tick, logs one line per kind for the
    stretch, not one per tick; a read that succeeds ends the stretch with one line, and the next stretch logs afresh."""
    flip = [fd.ReadFailed("UNAVAILABLE"), fd.ReadFailed("DEADLINE_EXCEEDED")] * 20
    script = flip + [fd.ReadFailed("count"), pts(), pts(), fd.ReadFailed("UNAVAILABLE"), fd.ReadFailed("DEADLINE_EXCEEDED"),
                     fd.ReadFailed("UNAVAILABLE"), pts()]
    rig = Rig(Reader(*script))
    for _ in script:
        rig.tick()
    assert [ln.split(":")[0] for ln in rig.logs] == [
        "read failed (UNAVAILABLE)", "read failed (DEADLINE_EXCEEDED)", "read failed (count)", "read ok again",
        "read failed (UNAVAILABLE)", "read failed (DEADLINE_EXCEEDED)", "read ok again"], rig.logs
    assert rig.feeder.n["read_failed"] == len(flip) + 4 and rig.feeder.n["sent"] == 3


def test_a_failure_of_one_kind_is_logged_again_after_a_read_that_succeeded():
    """UNAVAILABLE, then two good reads, then UNAVAILABLE again: three lines, the failure, the recovery once, the failure."""
    rig = Rig(Reader(fd.ReadFailed("UNAVAILABLE"), pts(), pts(), fd.ReadFailed("UNAVAILABLE")))
    for _ in range(4):
        rig.tick()
    assert [ln.split(":")[0] for ln in rig.logs] == ["read failed (UNAVAILABLE)", "read ok again", "read failed (UNAVAILABLE)"], rig.logs


@pytest.mark.parametrize("slot", SLOTS)
def test_a_data_point_with_no_value_makes_its_slot_absent(slot):
    rig = Rig(Reader(pts(**{slot: NOVALUE})))
    d = rig.tick()
    assert present(d) == set(SLOTS) - {slot}
    lo, hi = SPAN[slot]
    assert d[lo:hi] == bytes(hi - lo)
    assert rig.feeder.n["valueless"] == 1


def test_a_tick_with_no_value_at_all_still_sends_an_empty_datagram():
    rig = Rig(Reader(pts(**{s: NOVALUE for s in SLOTS})))
    f = cf.decode(rig.tick())
    assert f.flags == 0 and f.age_ms == 0 and f.seq == 1


@pytest.mark.parametrize("slot, kind, value", [("v", "double", 1.0), ("a_x", "int32", 1), ("steer", "string", "x"),
                                               ("ctl_v", "bool", True), ("gear", "float", 3.0), ("gear", "int64", 3),
                                               ("gear", "int32", 128), ("gear", "int32", -129), ("gear", "bool", True), ("gear", "int32", True),
                                               ("hazard", "int32", 1), ("hazard", "float", 1.0)])
def test_a_value_in_another_typed_field_or_a_gear_outside_int8_makes_its_slot_absent(slot, kind, value):
    points = pts()
    points[SLOTS.index(slot)] = fd.Point(kind, value, S)
    rig = Rig(Reader(points))
    d = rig.tick()
    assert present(d) == set(SLOTS) - {slot}
    assert rig.feeder.n["wrong_type"] == 1


@pytest.mark.parametrize("gear", [-128, 127, 0])
def test_a_gear_at_int8_s_ends_is_sent(gear):
    assert cf.decode(Rig(Reader(pts(gear=gear))).tick()).gear == gear


@pytest.mark.parametrize("slot", PERIODIC)
def test_a_periodic_value_with_no_stamp_makes_its_slot_absent(slot):
    rig = Rig(Reader(pts(stamps={slot: None})))
    assert present(rig.tick()) == set(SLOTS) - {slot}
    assert rig.feeder.n["untimed"] == 1


@pytest.mark.parametrize("slot", ("v", "a_x", "steer", "ctl_v"))
@pytest.mark.parametrize("value", (math.inf, -math.inf, math.nan))
def test_a_non_finite_value_makes_its_slot_absent(slot, value):
    rig = Rig(Reader(pts(**{slot: value})))
    assert present(rig.tick()) == set(SLOTS) - {slot}
    assert rig.feeder.n["not_finite"] == 1


@pytest.mark.parametrize("value, byte", [(True, 1), (False, 0)])
def test_the_hazard_is_sent_until_its_provider_has_written_nothing_for_five_seconds(value, byte):
    """Its provider writes it every second, so an older stamp is a provider that is gone."""
    for age_ms, why in ((0, None), (5000, None), (5001, "over_age"), (3_600_000, "over_age"), (-1, "age_negative"), (None, "untimed")):
        rig = Rig(Reader(pts(hazard=value, stamps={"hazard": None if age_ms is None else S - age_ms * MS})))
        d = rig.tick()
        assert ("hazard" in present(d)) is (why is None) and d[41] == (byte if why is None else 0), age_ms
        assert why is None or rig.feeder.n[why] == 1
        assert cf.decode(d).age_ms == 0, "the hazard never enters the age"


# ============================================================ the age bound

def test_the_age_bound_with_a_stepped_clock_and_a_held_value_sends_each_slot_absent_by_its_own_bound():
    """The databroker holds its values with the stamp S; the feeder's two clocks step together past the bound."""
    rig = Rig(Reader(pts(stamp=S)))
    steps = [(0, 0), (100 * MS, 100), (200 * MS, 200), (400 * MS, 400), (500 * MS, 500), (500 * MS + 999_999, 500),
             (501 * MS, None), (600 * MS, None), (700 * MS, None), (5 * NS, None), (60 * NS, None)]
    for offset, age in steps:
        rig.rt, rig.mono = S + offset, 7 * NS + offset
        d = rig.tick()
        f = cf.decode(d)
        if age is not None:
            assert present(d) == set(SLOTS) and f.age_ms == age, offset
        else:
            known = offset <= 5 * NS
            assert present(d) == ({"hazard"} if known else set()) and f.hazard == (1 if known else None) and f.age_ms == 0, offset
            assert d[24:41] == bytes(17), "every periodic slot all zero bytes"
    assert len(rig.sent) == len(steps), "a frozen stack still sends"
    assert rig.feeder.n["over_age"] == 5 * len(PERIODIC) + 1, "five ticks past the bound, the last past the hazard's too"


def test_the_age_bound_takes_each_slot_by_its_own_stamp_and_the_age_is_the_oldest_present_one():
    stamps = {"v": S, "a_x": S + 200 * MS, "steer": S + 50 * MS, "gear": S + 300 * MS, "ctl_v": S + 450 * MS}
    rig = Rig(Reader(pts(stamps=stamps)), rt=S + 700 * MS)
    d = rig.tick()
    assert present(d) == {"a_x", "gear", "hazard", "ctl_v"}
    assert cf.decode(d).age_ms == 500, "a_x's age, the oldest still present"


@pytest.mark.parametrize("oldest", PERIODIC)
def test_each_periodic_slot_in_turn_as_the_oldest_present_one_sets_the_age_field(oldest):
    """Every periodic stamp is 100 ms before the clock but the one slot's, which is 400 ms before it: that slot's age is
    the field, whichever slot it is."""
    stamps = {s: S + 400 * MS for s in PERIODIC}
    stamps[oldest] = S + 100 * MS
    rig = Rig(Reader(pts(stamps=stamps)), rt=S + 500 * MS)
    d = rig.tick()
    assert present(d) == set(SLOTS) and cf.decode(d).age_ms == 400


@pytest.mark.parametrize("ahead", [1, 2 * NS, 3600 * NS])
def test_a_stamp_ahead_of_the_feeders_clock_is_no_value(ahead):
    """The clock was set back after the stamp: a stopped value must not count as fresh until the clock has passed it."""
    rig = Rig(Reader(pts(stamp=S + ahead)), rt=S)
    d = rig.tick()
    assert present(d) == set() and cf.decode(d).age_ms == 0
    assert rig.feeder.n["age_negative"] == len(SLOTS)
    rig = Rig(Reader(pts(stamp=S)), rt=S)
    assert present(rig.tick()) == set(SLOTS) and rig.feeder.n["age_negative"] == 0


def test_the_age_field_never_passes_the_bound_so_the_receivers_backstop_never_fires():
    for offset in range(0, 900 * MS, 37 * MS):
        rig = Rig(Reader(pts(stamp=S)), rt=S + offset)
        assert cf.decode(rig.tick()).age_ms <= cf.FEED_AGE_MAX_MS


# ============================================================ the read: stand-in grpc modules

class FakeRpcError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self._code = code

    def code(self):
        return SimpleNamespace(name=self._code)


class FakeValue:
    def __init__(self, kind, value):
        self.kind, self.value = kind, value

    def ListFields(self):
        return [(SimpleNamespace(name=self.kind), self.value)] if self.kind else []


class FakeDatapoint:
    def __init__(self, kind=None, value=None, stamp_ns=None, value_message=None):
        self._value_set = kind is not None or value_message
        self.value = FakeValue(kind, value)
        self._stamp = stamp_ns
        self.timestamp = SimpleNamespace(seconds=stamp_ns // NS, nanos=stamp_ns % NS) if stamp_ns is not None else None

    def HasField(self, name):
        return {"value": bool(self._value_set), "timestamp": self._stamp is not None}[name]


class FakeGrpc:
    """grpc, types_pb2, val_pb2 and val_pb2_grpc as far as GetValuesReader uses them. `replies` is the script of
    GetValues: a list of data points to answer with, or an exception to raise."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.channels = []
        self.calls = []
        self.grpc = SimpleNamespace(insecure_channel=self._channel, RpcError=FakeRpcError)
        self.types = SimpleNamespace(SignalID=lambda path: SimpleNamespace(path=path))
        self.val = SimpleNamespace(GetValuesRequest=lambda signal_ids: SimpleNamespace(signal_ids=list(signal_ids)))
        self.stubs = SimpleNamespace(VALStub=self._stub)

    def modules(self):
        return (self.grpc, self.types, self.val, self.stubs)

    def _channel(self, target, options=None):
        ch = SimpleNamespace(target=target, options=options, closed=0)
        ch.close = lambda: setattr(ch, "closed", ch.closed + 1)
        self.channels.append(ch)
        return ch

    def _stub(self, channel):
        def get_values(request, **kw):
            self.calls.append((channel, [s.path for s in request.signal_ids], kw))
            reply = self.replies.pop(0)
            if isinstance(reply, BaseException):
                raise reply
            return SimpleNamespace(data_points=list(reply))
        return SimpleNamespace(GetValues=get_values)


def six_dps(stamp=S):
    return [FakeDatapoint(KIND[s], HELD[s], stamp) for s in SLOTS]


def test_the_reader_asks_one_getvalues_of_the_six_paths_with_the_deadline_on_a_channel_of_its_own():
    g = FakeGrpc(six_dps(), six_dps())
    r = fd.GetValuesReader("127.0.0.1:55555", modules=g.modules())
    got = r.read()
    assert got == [fd.Point(KIND[s], HELD[s], S) for s in SLOTS]
    assert len(g.channels) == 1 and g.channels[0].target == "127.0.0.1:55555"
    assert [tuple(o) for o in g.channels[0].options] == [("grpc.use_local_subchannel_pool", 1)]
    ch, paths, kw = g.calls[0]
    assert paths == list(PATHS) and kw == {"timeout": 0.05}
    r.read()
    assert len(g.channels) == 1 and g.channels[0].closed == 0, "a read that succeeds keeps its channel"
    assert r.opened == 1 and r.closed == 0


@pytest.mark.parametrize("failure", [FakeRpcError("UNAVAILABLE"), FakeRpcError("DEADLINE_EXCEEDED"), FakeRpcError("NOT_FOUND"),
                                     ValueError("Cannot invoke RPC on closed channel!")])
def test_a_failed_read_closes_its_channel_and_the_next_read_opens_a_new_one_with_the_option(failure):
    g = FakeGrpc(six_dps(), failure, six_dps())
    r = fd.GetValuesReader("127.0.0.1:55555", modules=g.modules())
    r.read()
    with pytest.raises(fd.ReadFailed) as info:
        r.read()
    want = failure.code().name if isinstance(failure, FakeRpcError) else "ValueError"
    assert info.value.code == want
    assert g.channels[0].closed == 1 and r.closed == 1
    r.read()
    assert len(g.channels) == 2 and g.calls[2][0] is g.channels[1]
    assert [tuple(o) for o in g.channels[1].options] == [("grpc.use_local_subchannel_pool", 1)]
    assert r.opened == 2


def test_a_channel_that_is_still_opening_outlives_a_read_that_ran_into_its_deadline_and_no_other(monkeypatch):
    """With TLS a connection may take longer to open than a read may last. It is given up at one second all the same."""
    now = [0]
    monkeypatch.setattr(fd.time, "monotonic_ns", lambda: now[0])
    late, refused = FakeRpcError("DEADLINE_EXCEEDED"), FakeRpcError("UNAVAILABLE")

    def reads(*replies, step=100_000_000):
        g = FakeGrpc(*replies)
        r = fd.GetValuesReader("127.0.0.1:55555", modules=g.modules())
        for reply in replies:
            if isinstance(reply, Exception):
                with pytest.raises(fd.ReadFailed):          # no values, whatever becomes of the channel
                    r.read()
            else:
                r.read()
            now[0] += step
        return [g.channels.index(c[0]) for c in g.calls]
    assert reads(late, late, six_dps(), late, late) == [0, 0, 0, 0, 1], "once it has answered, a late answer closes it"
    assert reads(late, refused, late) == [0, 0, 1]
    assert reads(*[late] * 13) == [0] * 11 + [1, 1]


def test_the_feeder_reads_through_a_connection_that_takes_longer_to_open_than_a_read(grpc_python, tmp_path):
    drv = tmp_path / "slow.py"
    drv.write_text(SLOW_DRIVER, encoding="ascii")
    r = subprocess.run([grpc_python, "-I", "-B", str(drv), str(CLUSTER), str(Path(__file__).parent)], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr[-3000:]
    reads, connections = json.loads(r.stdout)
    assert reads[0] == "DEADLINE_EXCEEDED" and reads[-1] == "ok" and connections == 1, reads


SLOW_DRIVER = r'''
import json, sys, time
from concurrent import futures
sys.path[:0] = sys.argv[1:3]
import grpc
from kuksa.val.v2 import types_pb2, val_pb2, val_pb2_grpc
import feed as fd
from slow_port import SlowPort


class Stub(val_pb2_grpc.VALServicer):
    def GetValues(self, request, context):
        return val_pb2.GetValuesResponse(data_points=[types_pb2.Datapoint() for _ in request.signal_ids])


server = grpc.server(futures.ThreadPoolExecutor(max_workers=2))
val_pb2_grpc.add_VALServicer_to_server(Stub(), server)
slow = SlowPort(server.add_insecure_port("127.0.0.1:0"), 0.25)
server.start()
reader, reads = fd.GetValuesReader("127.0.0.1:%d" % slow.port), []
while len(reads) < 12 and "ok" not in reads:
    try:
        reader.read()
        reads.append("ok")
    except fd.ReadFailed as err:
        reads.append(err.code)
    time.sleep(0.05)
reader.close()
print(json.dumps([reads, slow.connections]))
server.stop(0)
'''


def test_a_reply_that_does_not_hold_six_data_points_is_a_failed_read():
    g = FakeGrpc(six_dps()[:5], six_dps() + six_dps()[:1], six_dps())
    r = fd.GetValuesReader("127.0.0.1:55555", modules=g.modules())
    for _ in range(2):
        with pytest.raises(fd.ReadFailed):
            r.read()
    assert r.read() and r.opened == 3 and r.closed == 2


def test_the_reader_hands_a_data_point_with_no_value_over_as_no_value_with_its_stamp():
    dps = six_dps()
    dps[2] = FakeDatapoint(None, None, S + 5)                       # no Value message: GetValues' form for no value
    dps[3] = FakeDatapoint(None, None, None, value_message=True)    # a Value message with no field set
    g = FakeGrpc(dps)
    got = fd.GetValuesReader("127.0.0.1:55555", modules=g.modules()).read()
    assert got[2] == fd.Point(None, None, S + 5) and got[3] == fd.Point(None, None, None)


def test_close_closes_the_open_channel_once():
    g = FakeGrpc(six_dps())
    r = fd.GetValuesReader("127.0.0.1:55555", modules=g.modules())
    r.close()
    assert r.closed == 0
    r.read()
    r.close()
    r.close()
    assert g.channels[0].closed == 1 and r.closed == 1


# ============================================================ the socket

def _receiver():
    rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    rx.bind(("127.0.0.1", 0))
    rx.settimeout(5)
    return rx


def test_the_socket_is_bound_to_its_address_and_then_connected(monkeypatch):
    calls = []

    class FakeSocket:
        def __init__(self, family, kind):
            calls.append(("socket", family, kind))

        def bind(self, addr):
            calls.append(("bind", addr))

        def connect(self, addr):
            calls.append(("connect", addr))

        def setblocking(self, flag):
            calls.append(("setblocking", flag))

        def close(self):
            calls.append(("close",))

    monkeypatch.setattr(fd.socket, "socket", FakeSocket)
    fd.open_socket("192.0.2.1", "192.0.2.2", 7190)
    assert calls == [("socket", socket.AF_INET, socket.SOCK_DGRAM), ("bind", ("192.0.2.1", 0)), ("connect", ("192.0.2.2", 7190)),
                     ("setblocking", False)]


def test_a_connected_socket_sends_to_its_peer_from_its_bound_address():
    rx = _receiver()
    s = fd.open_socket("127.0.0.1", "127.0.0.1", rx.getsockname()[1])
    try:
        assert s.getsockname()[0] == "127.0.0.1" and s.getpeername() == rx.getsockname()
        d = fd.Feeder(Reader(pts()), s.send, log=lambda _m: None).tick()
        assert rx.recvfrom(100) == (d, s.getsockname())
    finally:
        s.close()
        rx.close()


@pytest.mark.skipif(not os.path.exists("/proc/net/udp"), reason="reads Linux's /proc/net/udp")
def test_on_linux_the_connected_socket_is_no_listener():
    rx = _receiver()
    s = fd.open_socket("127.0.0.1", "127.0.0.1", rx.getsockname()[1])
    try:
        port = "%04X" % s.getsockname()[1]
        lines = Path("/proc/net/udp").read_text().split("\n")[1:]
        # (local, remote, state) of each row for this port: a busy host's table can list one socket twice while it is read
        mine = {tuple(ln.split()[1:4]) for ln in lines if ln.split() and ln.split()[1].endswith(":" + port)}
        assert len(mine) == 1, mine
        (_local, remote, state), = mine
        assert state == "01", "ESTABLISHED, not UNCONN (07): `ss -l` lists only the latter"
        assert remote.endswith(":%04X" % rx.getsockname()[1])
    finally:
        s.close()
        rx.close()


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux reports the refusal on the connected socket")
def test_a_send_the_receiver_refuses_is_counted_and_the_feeder_goes_on():
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()                                 # nothing listens there now: the kernel answers port unreachable
    s = fd.open_socket("127.0.0.1", "127.0.0.1", port)
    try:
        f = fd.Feeder(Reader(pts()), s.send, log=lambda _m: None)
        out = [f.tick() for _ in range(4)]
        assert all(d is not None for d in out), "every tick still packs its datagram"
        assert f.n["refused"] >= 1 and f.n["sent"] + f.n["refused"] == 4 and f.n["send_failed"] == 0
        assert [cf.decode(d).seq for d in out] == [1, 2, 3, 4]
    finally:
        s.close()


@pytest.mark.parametrize("error, counter", [(ConnectionRefusedError(), "refused"), (OSError(101, "unreachable"), "send_failed")])
def test_a_send_that_fails_is_counted_not_delivered_and_the_next_tick_sends(error, counter):
    calls = []

    def send(d):
        calls.append(d)
        if len(calls) == 1:
            raise error

    f = fd.Feeder(Reader(pts()), send, log=lambda _m: None)
    assert f.tick() is not None and f.tick() is not None
    assert f.n[counter] == 1 and f.n["sent"] == 1 and len(calls) == 2


@pytest.mark.parametrize("host", ["127.0.0.1", "127.5.6.7", "10.0.0.2", "172.16.0.1", "172.31.255.254", "192.168.1.10",
                                  "10.255.255.255", "192.168.0.0", "172.20.1.1", "127.255.255.254"])
def test_a_host_in_loopback_or_rfc_1918_is_taken(host):
    assert fd.host_problem(host) is None


def dotted(head, last):
    """head + "." + last, put together when the test runs: an address outside RFC 5737, RFC 1918 and loopback, written out
    whole, is a finding of tests/test_no_real_identifiers.py, which reads this file."""
    return "%s.%s" % (head, last)


@pytest.mark.parametrize("host", ["192.0.2.1", "198.51.100.7", "203.0.113.5", dotted("8.8.8", 8), dotted("172.15.255", 255),
                                  dotted("100.64.0", 1), "localhost", "::1", "", "127.0.0.1 ", "127.1", None, 7190,
                                  "0.0.0.0", "255.255.255.255", "169.254.1.1", "192.168.1.300", "10.0.0.256",
                                  dotted("11.0.0", 1), dotted("172.32.0", 1), dotted("9.255.255", 255)])
def test_any_other_host_is_refused_and_no_name_is_resolved(host):
    assert fd.host_problem(host) is not None


@pytest.mark.parametrize("target, ok", [("127.0.0.1:55555", True), ("127.0.0.2:1", True), ("127.0.0.1", False),
                                        ("127.0.0.1:0", False), ("127.0.0.1:65536", False), ("127.0.0.1:x", False),
                                        ("10.0.0.2:55555", False), ("localhost:55555", False), (":55555", False)])
def test_the_databroker_is_a_loopback_literal_with_a_port(target, ok):
    assert (fd.databroker_problem(target) is None) == ok


def test_the_broker_opens_its_socket_before_its_first_read(monkeypatch):
    events = []
    real = fd.open_socket

    def opened(*a):
        events.append("socket")
        return real(*a)

    class R(Reader):
        def read(self):
            events.append("read")
            return super().read()

    rx = _receiver()
    monkeypatch.setattr(fd, "open_socket", opened)
    reader = R(pts())
    try:
        out = fd.run_broker("127.0.0.1", "127.0.0.1", rx.getsockname()[1], reader=reader, should_stop=lambda: reader.reads >= 2,
                            log=lambda _m: None)
    finally:
        rx.close()
    assert events[:2] == ["socket", "read"] and out["sent"] == 2


# ============================================================ more than one receiver

def _bound(addr, port=0):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind((addr, port))
    s.settimeout(5)
    return s


linux_loopback = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="127.0.0.0/8 and its refusals as Linux has them")


@linux_loopback
def test_every_receiver_gets_the_same_bytes_and_the_first_one_s_do_not_change(monkeypatch):
    def run(to):
        got = []
        n = fd.run_broker("127.0.0.1", to, port, reader=(r := Reader(pts())), should_stop=lambda: r.reads >= 3, log=lambda _m: None)
        for rx in (one, two)[:len(to)]:
            got.append([rx.recv(200) for _ in range(3)])
        return got, n

    one = _bound("127.0.0.2")
    port = one.getsockname()[1]
    two = _bound("127.0.0.3", port)
    monkeypatch.setattr(fd.Feeder.__init__, "__defaults__", (lambda: S, lambda: NS, fd._log, "v1"))
    try:
        (alone,), n1 = run(["127.0.0.2"])
        (first, second), n2 = run(["127.0.0.2", "127.0.0.3"])
    finally:
        one.close()
        two.close()
    assert first == second == alone and [cf.decode(d).seq for d in first] == [1, 2, 3]
    assert not [k for k in n1 if k.startswith("to")]
    assert (n2["sent"], n2["to2_sent"], n2["to2_refused"], n2["to2_send_failed"]) == (3, 3, 0, 0)


@linux_loopback
@pytest.mark.parametrize("dead", [0, 1])
def test_a_receiver_that_refuses_costs_the_other_nothing_and_gets_the_feed_once_it_listens(dead):
    to = ["127.0.0.2", "127.0.0.3"]
    live = _bound(to[1 - dead])
    port = live.getsockname()[1]
    peers = fd.Peers("127.0.0.1", to, port)
    n = {"sent": 0, "refused": 0, "send_failed": 0}
    try:
        for k in range(6):
            fd.deliver(peers.send, b"%d" % k, n)
            assert live.recv(9) == b"%d" % k
        counts = [n, {k[4:]: v for k, v in peers.counts().items()}]
        assert counts[1 - dead] == {"sent": 6, "refused": 0, "send_failed": 0}
        assert counts[dead]["refused"] >= 1 and sum(counts[dead].values()) == 6
        late = _bound(to[dead], port)
        try:
            for k in (b"x", b"y"):                     # the first one may only bring the last refusal
                fd.deliver(peers.send, k, n)
            assert late.recv(9) in (b"x", b"y")
        finally:
            late.close()
    finally:
        peers.close()
        live.close()


@linux_loopback
def test_four_receivers_each_get_every_datagram_while_one_of_them_refuses():
    """PEERS_MAX of them; a fifth is refused at the command line (test_play_refuses_a_bad_target_before_sending_and_echoes_no_address)."""
    to = ["127.0.0.%d" % k for k in range(2, 2 + fd.PEERS_MAX)]
    assert len(to) == 4
    first = _bound(to[0])
    port = first.getsockname()[1]
    live = [first, _bound(to[1], port), _bound(to[3], port)]          # the third one is absent
    peers = fd.Peers("127.0.0.1", to, port)
    n = {"sent": 0, "refused": 0, "send_failed": 0}
    try:
        for k in range(6):
            fd.deliver(peers.send, b"%d" % k, n)
            assert [rx.recv(9) for rx in live] == [b"%d" % k] * 3
        assert n == {"sent": 6, "refused": 0, "send_failed": 0}
    finally:
        peers.close()
        for rx in live:
            rx.close()


@pytest.mark.parametrize("dead", [0, 1])
@pytest.mark.parametrize("why", [OSError(101, "unreachable"), BlockingIOError(11, "the send buffer is full")])
def test_a_receiver_that_cannot_be_reached_is_tried_again_and_the_other_goes_on(monkeypatch, dead, why):
    """At the start (no route: no socket) and at a send (a full buffer): counted for that one alone."""
    to, sent, up = ["127.0.0.2", "127.0.0.3"], [], []

    def opened(_bind, addr, _port):
        def send(d):
            if addr == to[dead] and up == ["route"]:
                raise why
            sent.append((addr, d))
        if addr == to[dead] and not up:
            raise why
        return SimpleNamespace(send=send, close=lambda: None)

    monkeypatch.setattr(fd, "open_socket", opened)
    peers = fd.Peers("127.0.0.1", to, 7190)
    n = {"sent": 0, "refused": 0, "send_failed": 0}
    for k, state in enumerate(([], ["route"], ["route", "room"])):
        up[:] = state
        fd.deliver(peers.send, b"%d" % k, n)
    assert [d for a, d in sent if a == to[1 - dead]] == [b"0", b"1", b"2"]
    assert [d for a, d in sent if a == to[dead]] == [b"2"]
    counts = [n, {k[4:]: v for k, v in peers.counts().items()}]
    assert counts[dead] == {"sent": 1, "refused": 0, "send_failed": 2} and counts[1 - dead]["sent"] == 3


def test_a_start_that_opens_no_receiver_s_socket_fails(monkeypatch):
    def opened(*_a):
        raise OSError(99, "no such address")
    monkeypatch.setattr(fd, "open_socket", opened)
    for to in (["127.0.0.2"], ["127.0.0.2", "127.0.0.3"]):
        with pytest.raises(OSError):
            fd.Peers("127.0.0.1", to, 7190)


# ============================================================ the tick loop

def test_the_loop_ticks_on_a_fixed_grid_and_a_late_tick_skips_to_the_next_grid_point():
    clock = {"t": 5 * NS}
    starts = []

    def sleep(s):
        clock["t"] += round(s * NS)

    def tick():
        starts.append(clock["t"])
        if len(starts) == 2:
            clock["t"] += 250 * MS                   # this tick overruns two grid points

    out = fd.run_loop(tick, finished=lambda: len(starts) >= 5, clock=lambda: clock["t"], sleep=sleep)
    t0 = 5 * NS
    assert starts == [t0, t0 + 100 * MS, t0 + 400 * MS, t0 + 500 * MS, t0 + 600 * MS]
    assert out == {"ticks": 5, "late": 2}


def test_the_loop_ends_on_its_stop_and_after_its_seconds():
    clock = {"t": 0}

    def sleep(s):
        clock["t"] += round(s * NS)

    n = []
    fd.run_loop(lambda: n.append(1), should_stop=lambda: len(n) >= 3, clock=lambda: clock["t"], sleep=sleep)
    assert len(n) == 3
    n.clear()
    out = fd.run_loop(lambda: n.append(1), seconds=1.0, clock=lambda: clock["t"], sleep=sleep)
    assert len(n) == 10 and out["ticks"] == 10


# ============================================================ play FILE

PLAY = """# the golden states, in turn
{"hold_ms": 200, "v": 0.0, "a_x": 0.0, "steer": 0.0, "gear": 0, "hazard": 0}

{"hold_ms": 100, "silent": true}
{"hold_ms": 300, "v": 13.9, "gear": 3, "hazard": true, "ctl_v": 13.89, "age_ms": 20}
{"hold_ms": 100, "hazard": 1}
"""


def test_play_parses_each_state_and_its_hold():
    states = fd.parse_play(PLAY)
    assert [s.hold_ms for s in states] == [200, 100, 300, 100]
    assert states[1].values is None
    assert states[2].values == {"v": 13.9, "gear": 3, "hazard": True, "ctl_v": 13.89, "age_ms": 20}


def test_play_sends_each_state_once_a_tick_for_its_hold_seq_from_one_and_nothing_while_silent():
    sent = []
    p = fd.Player(fd.parse_play(PLAY), sent.append, monotonic_ns=lambda: 9 * NS)
    out = []
    while not p.finished():
        out.append(p.tick())
    assert [d is not None for d in out] == [True, True, False, True, True, True, True]
    assert sent == [d for d in out if d is not None]
    decoded = [cf.decode(d) for d in sent]
    assert [f.seq for f in decoded] == [1, 2, 3, 4, 5, 6]
    assert present(sent[0]) == {"v", "a_x", "steer", "gear", "hazard"} and decoded[0].gear == 0
    assert present(sent[2]) == {"v", "gear", "hazard", "ctl_v"} and decoded[2].age_ms == 20 and decoded[2].hazard == 1
    assert present(sent[5]) == {"hazard"}
    assert p.tick() is None and p.n["silent"] == 1 and p.n["sent"] == 6


@pytest.mark.parametrize("text, why", [
    ("", "no state"),
    ("# only a comment\n", "no state"),
    ('{"hold_ms": 100, "v": 1.0', "JSON"),
    ('[1, 2]', "object"),
    ('{"v": 1.0}', "hold_ms"),
    ('{"hold_ms": 150, "v": 1.0}', "hold_ms"),
    ('{"hold_ms": 0, "v": 1.0}', "hold_ms"),
    ('{"hold_ms": -100, "v": 1.0}', "hold_ms"),
    ('{"hold_ms": 100.0, "v": 1.0}', "hold_ms"),
    ('{"hold_ms": true, "v": 1.0}', "hold_ms"),
    ('{"hold_ms": 100, "speed": 1.0}', "speed"),
    ('{"hold_ms": 100, "v": 1.0, "v": 2.0}', "twice"),
    ('{"hold_ms": 100, "silent": true, "v": 1.0}', "silent"),
    ('{"hold_ms": 100, "silent": 1}', "silent"),
    ('{"hold_ms": 100, "v": NaN}', "JSON"),
    ('{"hold_ms": 100, "v": Infinity}', "JSON"),
    ('{"hold_ms": 100, "v": 1e39}', "binary32"),
    ('{"hold_ms": 100, "v": "1"}', "number"),
    ('{"hold_ms": 100, "gear": 200}', "gear"),
    ('{"hold_ms": 100, "hazard": 2}', "hazard"),
    ('{"hold_ms": 100, "hazard": 1, "age_ms": 5}', "age"),
    ('{"hold_ms": 100, "gear": 1.5}', "gear"),
    ('{"hold_ms": 100, "hazard": "on"}', "hazard"),
    ('{"hold_ms": 100, "v": 1.0, "age_ms": 70000}', "age_ms"),
    ('{"hold_ms": 100, "v": true}', "number"),
    ('{"hold_ms": 100, "silent": null}', "silent"),
    ('{"hold_ms": "100", "v": 1.0}', "hold_ms"),
    ('{"hold_ms": 100, "v": 1.0}\n{"hold_ms": 100, "v": 1.0, "x": 1}', "line 2"),
    ('{"hold_ms": 3600100, "v": 1.0}', "hold_ms"),
    ('{"hold_ms": 100000000000000000, "v": 1.0}', "hold_ms"),
    ('{"hold_ms": 100, "v": null}', "null"),
    ('{"hold_ms": 100, "hazard": null}', "null"),
    ('{"hold_ms": 100, "gear": null, "v": 1.0}', "null"),
    ('{"hold_ms": 100, "v": 1.0, "age_ms": null}', "null"),
    ('{"hold_ms": 100, "silent": true, "ctl_v": null}', "null"),
])
def test_play_refuses_a_file_with_any_wrong_line_whole(text, why):
    with pytest.raises(fd.FeederError) as info:
        fd.parse_play(text)
    assert why in str(info.value), str(info.value)


def test_play_takes_a_hold_up_to_one_hour_its_bound():
    assert fd.HOLD_MAX_MS == 3_600_000
    assert fd.parse_play('{"hold_ms": 3600000, "hazard": 1}\n{"hold_ms": 3600000, "silent": true}\n')[0].hold_ms == 3_600_000


DEEP = '{"hold_ms": 100, "v": %s1.0%s}' % ("[" * 100_000, "]" * 100_000)


def test_play_refuses_a_line_nested_too_deeply_for_json():
    with pytest.raises(fd.FeederError) as info:
        fd.parse_play('{"hold_ms": 100, "hazard": 1}\n' + DEEP + "\n")
    assert "line 2" in str(info.value) and "JSON" in str(info.value), str(info.value)


def test_the_player_counts_each_hold_and_never_expands_it_into_a_plan_of_ticks():
    """Six states of an hour each are 216,000 ticks: a per-tick plan would take megabytes before the first send."""
    import tracemalloc
    hour = 3_600_000
    states = [fd.PlayState(hour, {"v": float(i)}) for i in range(6)]
    tracemalloc.start()
    try:
        p = fd.Player(states, lambda _d: None, monotonic_ns=lambda: 0)
        _now, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 64 * 1024, peak
    ticks = hour // fd.TICK_MS
    out = [p.tick() for _ in range(ticks + 1)]
    assert [cf.decode(d).v for d in out[:2]] == [0.0, 0.0] and cf.decode(out[ticks - 1]).v == 0.0
    assert cf.decode(out[ticks]).v == 1.0 and cf.decode(out[ticks]).seq == ticks + 1 and not p.finished()


def test_play_takes_crlf_lines_and_an_age_over_the_bound_which_exercises_the_receivers_backstop():
    states = fd.parse_play('{"hold_ms": 100, "v": 1.0, "age_ms": 501}\r\n')
    sent = []
    p = fd.Player(states, sent.append)
    p.tick()
    assert cf.decode(sent[0]).age_ms == 501
    blanks = '{"hold_ms": 100, "v": 1.0}\r\n\r\n \t\r\n{"hold_ms": 200, "hazard": 1}\r\n'
    assert [s.hold_ms for s in fd.parse_play(blanks)] == [100, 200]


# ============================================================ the command line

def _feed(*args, timeout=60, env=None):
    return subprocess.run([sys.executable, "-I", "-B", str(FEED), *args], capture_output=True, text=True, timeout=timeout,
                          env=env)


def test_the_command_line_without_a_mode_prints_its_usage_and_exits_2():
    r = _feed()
    assert r.returncode == 2 and "play" in r.stderr and "broker" in r.stderr


def test_the_command_line_runs_under_python_dash_i_from_any_directory(tmp_path):
    r = subprocess.run([sys.executable, "-I", "-B", str(FEED), "play", "--help"], capture_output=True, text=True, timeout=60,
                       cwd=str(tmp_path))
    assert r.returncode == 0 and "FILE" in r.stdout


def test_play_end_to_end_over_loopback_sends_the_files_states_in_turn(tmp_path):
    rx = _receiver()
    f = tmp_path / "states.jsonl"
    f.write_text(PLAY, encoding="ascii")
    try:
        r = _feed("play", str(f), "--bind", "127.0.0.1", "--to", "127.0.0.1", "--port", str(rx.getsockname()[1]))
        got = []
        rx.settimeout(0.5)
        while True:
            try:
                got.append(rx.recv(100))
            except socket.timeout:
                break
    finally:
        rx.close()
    assert r.returncode == 0, r.stderr
    assert [cf.decode(d).seq for d in got] == [1, 2, 3, 4, 5, 6]
    assert [present(d) for d in got][2:] == [{"v", "gear", "hazard", "ctl_v"}] * 3 + [{"hazard"}]
    assert "127.0.0.1" not in r.stderr, "no address is echoed"


@pytest.mark.parametrize("args, word", [
    (["--bind", "127.0.0.1", "--to", "203.0.113.5"], "--to"),
    (["--bind", "198.51.100.7", "--to", "127.0.0.1"], "--bind"),
    (["--bind", "127.0.0.1", "--to", "127.0.0.1", "--to", "203.0.113.5"], "--to"),
    (["--bind", "127.0.0.1", "--to", "127.0.0.2", "--to", "127.0.0.2"], "twice"),
    (["--bind", "127.0.0.1", *[w for k in range(5) for w in ("--to", "127.0.0.%d" % (k + 2))]], "more than 4"),
    (["--bind", "127.0.0.1", "--to", "127.0.0.1", "--port", "0"], "--port"),
    (["--bind", "127.0.0.1", "--to", "127.0.0.1", "--port", "65536"], "--port"),
])
def test_play_refuses_a_bad_target_before_sending_and_echoes_no_address(tmp_path, args, word):
    f = tmp_path / "s.jsonl"
    f.write_text('{"hold_ms": 100, "hazard": 1}\n', encoding="ascii")
    r = _feed("play", str(f), *args)
    assert r.returncode == 2 and word in r.stderr
    assert "203.0.113.5" not in r.stderr and "198.51.100.7" not in r.stderr


# An address typed into the wrong place, a stray word, the value of a numeric option or a mistyped option, is refused by
# argparse itself before main() sees it; that refusal names the option at most, never the value.
@pytest.mark.parametrize("args, addr, word", [
    (["play", "F", "--bind", "127.0.0.1", "--to", "127.0.0.1", "192.0.2.77"], "192.0.2.77", "refused"),
    (["play", "F", "--bind", "127.0.0.1", "--to", "127.0.0.1", "--port", "198.51.100.23"], "198.51.100.23", "--port"),
    (["broker", "--bind", "127.0.0.1", "--to", "127.0.0.1", "--seconds", "203.0.113.9"], "203.0.113.9", "--seconds"),
    (["broker", "--bind", "127.0.0.1", "--to", "127.0.0.1", "--too", "192.0.2.78"], "192.0.2.78", "refused"),
    (["broker", "--bind", "127.0.0.1", "--to", "127.0.0.1", "--port=198.51.100.24"], "198.51.100.24", "--port"),
    (["203.0.113.10", "--bind", "127.0.0.1"], "203.0.113.10", "refused"),
    (["play", "--bind", "192.0.2.79"], "192.0.2.79", "--to"),
    (["broker", "--bind", "127.0.0.1", "--to", "127.0.0.1", "--databroker"], "127.0.0.1", "--databroker"),
])
def test_no_refusal_of_the_command_line_repeats_an_argument_s_value(tmp_path, args, addr, word):
    f = tmp_path / "s.jsonl"
    f.write_text('{"hold_ms": 100, "hazard": 1}\n', encoding="ascii")
    r = _feed(*[str(f) if a == "F" else a for a in args])
    assert r.returncode == 2 and word in r.stderr, r.stderr
    assert addr not in r.stderr, r.stderr
    assert "Traceback" not in r.stderr


def test_no_option_is_taken_by_an_abbreviation(tmp_path):
    rx = _receiver()
    f = tmp_path / "s.jsonl"
    f.write_text('{"hold_ms": 100, "hazard": 1}\n', encoding="ascii")
    try:
        r = _feed("play", str(f), "--b", "127.0.0.1", "--t", "127.0.0.1", "--po", str(rx.getsockname()[1]))
        rx.settimeout(0.3)
        with pytest.raises(socket.timeout):
            rx.recv(100)
    finally:
        rx.close()
    assert r.returncode == 2 and "127.0.0.1" not in r.stderr, r.stderr


def test_play_refuses_a_bad_file_with_exit_2_and_sends_nothing(tmp_path):
    rx = _receiver()
    f = tmp_path / "s.jsonl"
    f.write_text('{"hold_ms": 100, "hazard": 1}\n{"hold_ms": 100, "v": "fast"}\n', encoding="ascii")
    try:
        r = _feed("play", str(f), "--bind", "127.0.0.1", "--to", "127.0.0.1", "--port", str(rx.getsockname()[1]))
        rx.settimeout(0.3)
        with pytest.raises(socket.timeout):
            rx.recv(100)
    finally:
        rx.close()
    assert r.returncode == 2 and "line 2" in r.stderr


def test_play_refuses_a_bad_file_before_it_opens_its_socket(tmp_path, monkeypatch):
    f = tmp_path / "s.jsonl"
    f.write_text('{"hold_ms": 100, "v": "fast"}\n', encoding="ascii")
    opened = []
    monkeypatch.setattr(fd, "open_socket", lambda *a: opened.append(a))
    monkeypatch.setattr(fd.signal, "signal", lambda *_a: None)
    assert fd.main(["play", str(f), "--bind", "127.0.0.1", "--to", "127.0.0.1"]) == 2
    assert opened == []


def test_verify_of_a_directory_with_no_manifest_is_a_one_line_refusal(tmp_path):
    r = _ds(REPO, "verify", str(tmp_path))
    assert r.returncode == 1 and r.stdout.strip() == "deploy set REFUSED: no manifest"
    assert "Traceback" not in r.stderr and str(tmp_path) not in r.stdout + r.stderr


def test_play_refuses_a_line_nested_too_deeply_with_exit_2_and_no_traceback(tmp_path):
    f = tmp_path / "s.jsonl"
    f.write_text(DEEP + "\n", encoding="ascii")
    r = _feed("play", str(f), "--bind", "127.0.0.1", "--to", "127.0.0.1", "--port", "9")
    assert r.returncode == 2 and "the state file is refused" in r.stderr and "Traceback" not in r.stderr, r.stderr[-500:]


@pytest.mark.parametrize("args, word", [
    (["--bind", "127.0.0.1", "--to", "127.0.0.1", "--databroker", "10.0.0.2:55555"], "--databroker"),
    (["--bind", "127.0.0.1", "--to", "127.0.0.1", "--seconds", "0"], "--seconds"),
    (["--bind", "127.0.0.1", "--to", "192.0.2.2"], "--to"),
])
def test_broker_refuses_a_bad_argument_with_exit_2(args, word):
    r = _feed("broker", *args)
    assert r.returncode == 2 and word in r.stderr and "192.0.2.2" not in r.stderr


def test_broker_without_grpc_says_what_it_needs_and_exits_2():
    probe = subprocess.run([sys.executable, "-I", "-c", "import grpc, kuksa.val.v2"], capture_output=True, timeout=60)
    if probe.returncode == 0:
        pytest.skip("this Python has grpc and kuksa-client: the gRPC tests below run the broker")
    r = _feed("broker", "--bind", "127.0.0.1", "--to", "127.0.0.1")
    assert r.returncode == 2 and "grpcio" in r.stderr and "kuksa-client" in r.stderr


# ============================================================ the deploy set

LOCK_ENTRY = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==(\S+) \\\n\s+--hash=sha256:([0-9a-f]{64})\n\s+# (\S+\.whl)$", re.M)


def lock_entries(path):
    return LOCK_ENTRY.findall(path.read_text(encoding="utf-8"))


def wheelhouse_rows():
    rows = []
    for ln in WHEELHOUSE.read_text(encoding="ascii").split("\n"):
        if ln and not ln.startswith("#"):
            rows.append(tuple(ln.split("\t")))
    return rows


def test_the_wheelhouse_names_the_25_wheels_of_the_two_aarch64_locks_with_typing_extensions_once():
    rec, sim = lock_entries(RECORDER_LOCK), lock_entries(SIM_LOCK)
    assert len(rec) == 17 and len(sim) == 9
    rows = wheelhouse_rows()
    assert len(rows) == 25 and all(len(r) == 5 for r in rows)
    by_name = {r[0]: r for r in rows}
    assert len(by_name) == 25
    for label, entries in (("recorder", rec), ("sim", sim)):
        for name, version, sha, file in entries:
            row = by_name[name]
            assert row[1:4] == (version, file, sha) and label in row[4].split(","), name
    assert by_name["typing-extensions"][4] == "recorder,sim"
    assert by_name["kuksa-client"][1] == "0.6.0"
    assert [r[0] for r in rows] == sorted(r[0] for r in rows)


def manifest_rows():
    out = {}
    for ln in MANIFEST.read_text(encoding="ascii").split("\n"):
        if ln:
            m = re.fullmatch(r"([0-9a-f]{64})  (\S+)", ln)
            assert m, ln
            assert m.group(2) not in out
            out[m.group(2)] = m.group(1)
    return out


def test_the_manifest_names_the_feeders_files_and_the_wheels_and_each_sha256_is_the_files():
    rows = manifest_rows()
    wheels = {"wheels/" + r[2]: r[3] for r in wheelhouse_rows()}
    assert set(rows) == set(DEPLOY_FILES) | set(wheels)
    for name in DEPLOY_FILES:
        assert rows[name] == hashlib.sha256((CLUSTER / name).read_bytes()).hexdigest(), name
    for path, sha in wheels.items():
        assert rows[path] == sha
    assert list(rows) == sorted(rows), "sorted, so a rewrite gives the same bytes"


def test_the_committed_wheelhouse_and_manifest_are_what_deployset_writes_now():
    assert ds.wheelhouse_text(ds.wheelhouse_entries(REPO)) == WHEELHOUSE.read_text(encoding="ascii")
    assert ds.manifest_text(CLUSTER, ds.wheelhouse_entries(REPO)) == MANIFEST.read_text(encoding="ascii")


def test_the_wheelhouse_reads_back_as_the_rows_deployset_wrote():
    assert ds.wheelhouse_rows(WHEELHOUSE.read_text(encoding="ascii")) == ds.wheelhouse_entries(REPO)


def _tree_copy(tmp_path):
    t = tmp_path / "tree"
    shutil.copytree(CLUSTER, t / "sdv" / "cluster", ignore=shutil.ignore_patterns("__pycache__"))
    for lock in (RECORDER_LOCK, SIM_LOCK):
        dst = t / lock.relative_to(REPO)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(lock, dst)
    return t


def _ds(tree, *args):
    return subprocess.run([sys.executable, "-I", "-B", str(tree / "sdv" / "cluster" / "deployset.py"), *args], capture_output=True,
                          text=True, timeout=60)


def test_deployset_check_passes_on_the_tree_and_finds_a_changed_file_until_write(tmp_path):
    t = _tree_copy(tmp_path)
    assert _ds(t, "check").returncode == 0
    feed = t / "sdv" / "cluster" / "feed.py"
    feed.write_bytes(feed.read_bytes() + b"# changed\n")
    r = _ds(t, "check")
    assert r.returncode == 1 and "feeder-deploy.sha256" in r.stdout
    assert _ds(t, "write").returncode == 0 and _ds(t, "check").returncode == 0
    line = [ln for ln in (t / "sdv" / "cluster" / MANIFEST.name).read_text().split("\n") if ln.endswith("  feed.py")]
    assert line == ["%s  feed.py" % hashlib.sha256(feed.read_bytes()).hexdigest()]


def test_deployset_refuses_a_package_two_locks_pin_differently(tmp_path):
    t = _tree_copy(tmp_path)
    sim = t / SIM_LOCK.relative_to(REPO)
    text = sim.read_text(encoding="utf-8")
    sha = dict((n, h) for n, _v, h, _f in lock_entries(SIM_LOCK))["typing-extensions"]
    assert text.count(sha) == 1
    sim.write_text(text.replace(sha, "0" * 64), encoding="utf-8")          # the same name, version and file, another sha256
    with pytest.raises(ds.DeployError) as info:
        ds.wheelhouse_entries(t)
    assert "typing-extensions is pinned differently" in str(info.value)


def test_deployset_refuses_a_lock_package_line_out_of_its_form(tmp_path):
    t = _tree_copy(tmp_path)
    rec = t / RECORDER_LOCK.relative_to(REPO)
    text = rec.read_text(encoding="utf-8")
    two = text.replace("cmd2==4.2.4 \\\n", "cmd2==4.2.4 \\\n    --hash=sha256:%s \\\n" % ("0" * 64), 1)
    assert two != text
    rec.write_text(two, encoding="utf-8")
    with pytest.raises(ds.DeployError) as info:
        ds.wheelhouse_entries(t)
    assert "recorder" in str(info.value)


@pytest.mark.parametrize("other", ["cmd2-4.2.5-py3-none-any.whl", "rich-4.2.4-py3-none-any.whl"])
def test_deployset_refuses_a_lock_entry_whose_wheel_file_is_another_distribution_or_version(tmp_path, other):
    t = _tree_copy(tmp_path)
    rec = t / RECORDER_LOCK.relative_to(REPO)
    rec.write_text(rec.read_text(encoding="utf-8").replace("# cmd2-4.2.4-py3-none-any.whl", "# " + other), encoding="utf-8")
    with pytest.raises(ds.DeployError):
        ds.wheelhouse_entries(t)


WHEEL_A = "wheels/a-1.0-py3-none-any.whl"


def _manifest_of(d, paths):
    return "".join("%s  %s\n" % (hashlib.sha256((d / p).read_bytes()).hexdigest(), p) for p in sorted(paths))


def _layout(tmp_path):
    """A laid-out deploy set of stand-ins, whole as verify wants it: each of the feeder's files, one wheel under wheels/
    with wheelhouse.txt's row for it, and the manifest of them all."""
    d = tmp_path / "deploy"
    (d / "wheels").mkdir(parents=True)
    (d / WHEEL_A).write_bytes(b"stand-in wheel\n")
    row = ds.Wheel("a", "1.0", WHEEL_A.split("/")[1], hashlib.sha256(b"stand-in wheel\n").hexdigest(), "recorder")
    for name in DEPLOY_FILES:
        (d / name).write_bytes(ds.wheelhouse_text([row]).encode("ascii") if name == "wheelhouse.txt" else b"stand-in %s\n" % name.encode())
    text = _manifest_of(d, DEPLOY_FILES + (WHEEL_A,))
    (d / ds.MANIFEST).write_text(text, encoding="ascii")
    return d, text


def test_verify_takes_a_laid_out_deploy_set_and_refuses_a_missing_an_extra_or_an_altered_file(tmp_path):
    d, text = _layout(tmp_path)
    assert ds.verify_dir(d, text) == []
    assert _ds(REPO, "verify", str(d)).returncode == 0
    (d / "wheels" / "b-1.0-py3-none-any.whl").write_bytes(b"x")
    assert ds.verify_dir(d, text) == ["extra: wheels/b-1.0-py3-none-any.whl"]
    (d / "wheels" / "b-1.0-py3-none-any.whl").unlink()
    (d / "feed.py").write_bytes(b"altered\n")
    assert ds.verify_dir(d, text) == ["sha256 differs: feed.py"]
    (d / "feed.py").unlink()
    assert ds.verify_dir(d, text) == ["missing: feed.py"]
    r = _ds(REPO, "verify", str(d))
    assert r.returncode == 1 and "missing: feed.py" in r.stdout


@pytest.mark.parametrize("line", ["%s  ../feed.py" % ("0" * 64), "%s  /etc/passwd" % ("0" * 64), "nonsense", "%s feed.py" % ("0" * 64),
                                  "%s  wheels\\x.whl" % ("0" * 64)])
def test_verify_refuses_a_manifest_line_that_is_not_a_relative_path_inside_the_set(tmp_path, line):
    d, text = _layout(tmp_path)
    n = text.count("\n") + 1
    assert "manifest line %d is not 'SHA256  RELATIVE/PATH'" % n in ds.verify_dir(d, text + line + "\n")


def _cli_verify(d):
    r = _ds(REPO, "verify", str(d))
    return r.returncode, r.stdout.strip().split("\n")


def test_verify_refuses_an_empty_set_whose_manifest_is_empty(tmp_path):
    d = tmp_path / "deploy"
    d.mkdir()
    (d / ds.MANIFEST).write_bytes(b"")
    rc, out = _cli_verify(d)
    assert rc == 1 and out[-1] == "deploy set REFUSED", out
    assert {"manifest lacks: %s" % n for n in DEPLOY_FILES} <= set(out), out


def test_verify_refuses_a_set_cut_down_with_its_manifest_to_match(tmp_path):
    """The feeder's real files but clfeed.py, no wheels, and a manifest with those lines cut: each is named as lacking."""
    d = tmp_path / "deploy"
    d.mkdir()
    for name in DEPLOY_FILES:
        if name != "clfeed.py":
            shutil.copyfile(CLUSTER / name, d / name)
    keep = [ln for ln in MANIFEST.read_text(encoding="ascii").split("\n") if ln and not ln.endswith(("  clfeed.py", ".whl"))]
    (d / ds.MANIFEST).write_text("\n".join(keep) + "\n", encoding="ascii")
    rc, out = _cli_verify(d)
    lacking = sorted(p[len("manifest lacks: "):] for p in out if p.startswith("manifest lacks: "))
    assert rc == 1 and out[-1] == "deploy set REFUSED", out
    assert lacking == sorted(["clfeed.py"] + ["wheels/" + r[2] for r in wheelhouse_rows()]) and len(lacking) == 26


def test_verify_refuses_a_path_the_manifest_names_twice(tmp_path):
    d, text = _layout(tmp_path)
    line = next(ln for ln in text.split("\n") if ln.endswith("  feed.py"))
    assert ds.verify_dir(d, text + line + "\n") == ["manifest names twice: feed.py"]


def test_verify_refuses_a_manifest_naming_a_path_beyond_the_set(tmp_path):
    d, text = _layout(tmp_path)
    (d / "notes.txt").write_bytes(b"x\n")
    (d / "wheels" / "b-1.0-py3-none-any.whl").write_bytes(b"y\n")
    more = _manifest_of(d, DEPLOY_FILES + (WHEEL_A, "notes.txt", "wheels/b-1.0-py3-none-any.whl"))
    assert ds.verify_dir(d, more) == ["manifest names beyond the set: notes.txt", "manifest names beyond the set: wheels/b-1.0-py3-none-any.whl"]


def test_verify_refuses_a_wheel_whose_manifest_sha256_is_not_the_wheelhouse_s(tmp_path):
    d, _text = _layout(tmp_path)
    (d / WHEEL_A).write_bytes(b"another wheel\n")
    text = _manifest_of(d, DEPLOY_FILES + (WHEEL_A,))
    (d / ds.MANIFEST).write_text(text, encoding="ascii")
    assert ds.verify_dir(d, text) == ["manifest's sha256 is not wheelhouse.txt's: %s" % WHEEL_A]


@pytest.mark.parametrize("body", [
    None, b"a\t1.0\ta-1.0-py3-none-any.whl\n", b"a\t1.0\t../a-1.0-py3-none-any.whl\t%s\trecorder\n" % (b"0" * 64),
    (b"a\t1.0\ta-1.0-py3-none-any.whl\t%s\trecorder\n" % hashlib.sha256(b"stand-in wheel\n").hexdigest().encode()) * 2,
    b"a\t1.0\ta-1.0-py3-none-any.whl\t%s\trecorder\n" % (b"z" * 64)])
def test_verify_refuses_a_set_whose_wheelhouse_cannot_be_read_as_deployset_writes_it(tmp_path, body):
    d, _text = _layout(tmp_path)
    if body is None:
        (d / "wheelhouse.txt").unlink()
    else:
        (d / "wheelhouse.txt").write_bytes(body)
    text = _manifest_of(d, [p for p in DEPLOY_FILES + (WHEEL_A,) if (d / p).exists()])
    problems = ds.verify_dir(d, text)
    assert any(p.startswith("wheelhouse.txt cannot be read") for p in problems), problems


def _symlink(link, target, is_dir):
    try:
        os.symlink(str(target), str(link), target_is_directory=is_dir)
    except (OSError, NotImplementedError) as err:
        pytest.skip("cannot make a symbolic link here (%s)" % type(err).__name__)


@pytest.mark.parametrize("name, kind", [("grpc", "dir"), ("kuksa", "dir"), ("wheels/c-1.0-py3-none-any.whl", "file"), ("feed.py", "named")])
def test_verify_refuses_a_symbolic_link_in_the_set_file_or_directory(tmp_path, name, kind):
    """feed.py puts its own directory first on sys.path, so a linked directory named grpc there would be imported first.
    `named`: the file the manifest names, moved out of the set and linked back, so its sha256 still matches through the link."""
    d, text = _layout(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "__init__.py").write_bytes(b"")
    if kind == "named":
        (d / name).rename(outside / name)
        target, is_dir = outside / name, False
    else:
        target, is_dir = (outside, True) if kind == "dir" else (outside / "__init__.py", False)
    _symlink(d / name, target, is_dir)
    problems = ds.verify_dir(d, text)
    assert "extra: %s (not a regular file)" % name in problems, problems
    assert ("missing: %s" % name in problems) == (kind == "named"), problems


# ============================================================ the start line

def _start_rig(tmp_path):
    venv = tmp_path / "venv"
    (venv / "bin").mkdir(parents=True)
    stub = venv / "bin" / "python"
    stub.write_text("#!/bin/sh\nprintf '%s\\n' \"$@\" > \"$STUB_OUT\"\ngrep Cpus_allowed_list /proc/self/status >> \"$STUB_OUT\"\n",
                    encoding="ascii")
    stub.chmod(0o755)
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "FEED_VENV": str(venv), "FEED_BIND": "192.0.2.1",
           "FEED_TO": "192.0.2.2", "STUB_OUT": str(tmp_path / "argv.txt"), "HOME": str(tmp_path)}      # the lock's
    return env, tmp_path / "argv.txt"


def _allowed_cpu():
    if not hasattr(os, "sched_getaffinity") or shutil.which("taskset") is None or shutil.which("sh") is None:
        pytest.skip("needs Linux with sh and taskset")
    free = sorted(set(os.sched_getaffinity(0)) - {0, 1, 2, 4})
    if not free:
        pytest.skip("no CPU outside 0, 1, 2 and 4 here")
    return free[0]


def test_the_start_line_runs_feed_py_broker_in_the_venv_under_taskset_on_the_stack_s_cpuset(tmp_path):
    cpu = _allowed_cpu()
    env, out = _start_rig(tmp_path)
    env["SDV_CONTAINER_CPUSET"] = str(cpu)
    r = subprocess.run(["sh", str(START), "--port", "7191"], env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    lines = out.read_text().split("\n")
    assert lines[:10] == ["-I", "-B", str(FEED), "broker", "--bind", "192.0.2.1", "--to", "192.0.2.2", "--port", "7191"]
    assert lines[10] == "Cpus_allowed_list:\t%d" % cpu
    for second, more in (("", []), ("192.0.2.3", ["--to", "192.0.2.3"])):
        r = subprocess.run(["sh", str(START)], env=dict(env, FEED_TO2=second), capture_output=True, text=True, timeout=60)
        assert r.returncode == 0, r.stderr
        assert out.read_text().split("\n")[3:-2] == ["broker", "--bind", "192.0.2.1", "--to", "192.0.2.2", *more]


@pytest.mark.parametrize("cpuset", ["", "0", "1", "2", "4", "3,4", "0,5", "3,3", "03", "3-5", "3 5", " 3", "3,", ",3", "a", "3,,5",
                                    "+3", "3.0", "3;5", "-3", "3,5,3"])
def test_the_start_line_refuses_the_cpuset_as_the_stack_does_and_starts_nothing(tmp_path, cpuset):
    if shutil.which("sh") is None:
        pytest.skip("needs sh")
    env, out = _start_rig(tmp_path)
    env["SDV_CONTAINER_CPUSET"] = cpuset
    r = subprocess.run(["sh", str(START)], env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode == 2 and "SDV_CONTAINER_CPUSET" in r.stderr and not out.exists()
    assert "192.0.2" not in r.stderr


@pytest.mark.parametrize("var", ["HOME", "FEED_VENV", "FEED_BIND", "FEED_TO", "SDV_CONTAINER_CPUSET"])
def test_the_start_line_refuses_a_missing_variable_and_starts_nothing(tmp_path, var):
    if shutil.which("sh") is None:
        pytest.skip("needs sh")
    env, out = _start_rig(tmp_path)
    env["SDV_CONTAINER_CPUSET"] = "3"
    env.pop(var)
    r = subprocess.run(["sh", str(START)], env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode == 2 and not out.exists()
    assert "feeder-start: %s is unset" % var in r.stderr, "the script's own refusal, not the shell's set -u"
    assert "192.0.2" not in r.stderr


# ============================================================ the package's own rules

def _module_imports(path):
    """The top-level modules a file imports: (at module level, inside a function or class)."""
    top, inner = set(), set()

    def visit(node, inside):
        if isinstance(node, ast.ImportFrom):
            assert not node.level, "a relative import, though sdv/cluster is no package"
            (inner if inside else top).add((node.module or "").split(".")[0])
        elif isinstance(node, ast.Import):
            (inner if inside else top).update(a.name.split(".")[0] for a in node.names)
        else:
            body = isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            for child in ast.iter_child_nodes(node):
                visit(child, inside or body)

    visit(ast.parse(path.read_text(encoding="utf-8")), False)
    return top, inner


def test_feed_imports_the_standard_library_and_clfeed_and_grpc_only_inside_the_reader():
    stdlib = set(sys.stdlib_module_names) if hasattr(sys, "stdlib_module_names") else None
    top, inner = _module_imports(FEED)
    assert "clfeed" in top and not {"grpc", "kuksa", "kuksa_client", "google"} & top, top
    assert {"grpc", "kuksa"} <= inner, inner
    for m in top - {"clfeed", "__future__"}:
        assert stdlib is None or m in stdlib, m
    top, inner = _module_imports(DEPLOYSET)
    for m in (top | inner) - {"__future__"}:
        assert stdlib is None or m in stdlib, m


def test_sdv_cluster_holds_no_init_and_the_new_modules_share_no_name_with_one_ci_s_mypy_checks_beside_them():
    assert not (CLUSTER / "__init__.py").exists()
    for name in NEW_FILES:
        assert (CLUSTER / name).is_file(), name
    lines = TOOLING.read_text(encoding="utf-8").split("\n")
    start = next(i for i, ln in enumerate(lines) if ln.strip().startswith("mypy --no-incremental"))
    words = []
    for ln in lines[start:]:
        words += ln.strip().rstrip("\\").split()
        if not ln.rstrip().endswith("\\"):
            break
    paths = [w for w in words if w == "tests" or w.startswith(("scripts/", "sdv/"))]
    assert "sdv/cluster" in paths
    others = set()
    for rel in paths:
        if rel != "sdv/cluster":
            p = REPO / rel
            others |= {p.stem} if p.suffix == ".py" else {q.stem for q in p.rglob("*.py")}
    assert not {"feed", "deployset", "clfeed"} & others


def test_the_grpc_tests_take_the_recorder_lock_s_pins_of_the_client_set():
    pins = _pins()
    assert pins["kuksa-client"] == "0.6.0" and set(pins) == {"kuksa-client", "grpcio", "protobuf"}
    rec = {n: v for n, v, _h, _f in lock_entries(RECORDER_LOCK)}
    assert all(rec[d] == v for d, v in pins.items()), "the aarch64 lock the feeder's venv is made from pins the same versions"


def test_every_new_file_is_lf_only():
    for p in [CLUSTER / n for n in NEW_FILES] + [Path(__file__)]:
        assert b"\r" not in p.read_bytes(), p.name


def _sections(text):
    """The README's level-2 sections as (heading, body lines), in order."""
    out = []
    for ln in text.split("\n"):
        if ln.startswith("## "):
            out.append((ln[3:], []))
        elif out:
            out[-1][1].append(ln)
    return out


def test_the_readme_has_the_feeders_section_between_tests_and_what_this_does_not_demonstrate():
    secs = _sections(README.read_text(encoding="utf-8"))
    heads = [h for h, _b in secs]
    i = heads.index("The feeder")
    assert heads[i - 1] == "Tests" and heads[i + 1] == "What this does not demonstrate"
    body = secs[i][1]
    k = body.index("| file | what it is |")
    assert body[k + 1] == "|---|---|"
    rows = []
    for ln in body[k + 2:]:
        if not ln.startswith("|"):
            break
        rows.append(ln)
    named = [re.match(r"\| ((?:`[^`]+`(?:, )?)+) \|", r).group(1) for r in rows]
    files = {f for cell in named for f in re.findall(r"`([^`]+)`", cell)}
    assert files == set(NEW_FILES), files
    words = " ".join(" ".join(body).split())
    assert "tests/test_sdv_cluster_feeder.py" in words
    assert "do not show: the feeder on the Orin" in words


# ============================================================ over real gRPC: a stub databroker on loopback

def _pins():
    text = RECORDER_LOCK_X86.read_text(encoding="utf-8")
    return {d: re.search(r"^%s==(\S+)" % re.escape(d), text, re.M).group(1) for d in ("kuksa-client", "grpcio", "protobuf")}


GRPC_PROBE = ("import grpc, kuksa.val.v2.val_pb2_grpc, kuksa_client, json\n"
              "from importlib.metadata import version\n"
              "print(json.dumps({d: version(d) for d in ('kuksa-client', 'grpcio', 'protobuf')}))\n")


def _usable(py):
    try:
        r = subprocess.run([str(py), "-I", "-c", GRPC_PROBE], capture_output=True, text=True, timeout=120)
    except OSError:
        return None
    if r.returncode != 0:
        return None
    try:
        return json.loads(r.stdout)
    except ValueError:
        return None


@pytest.fixture(scope="module")
def grpc_python():
    """A Python with grpcio and kuksa-client at the recorder lock's pins: SDV_FEED_GRPC_PYTHON (an unusable one fails), else
    this one, else the probe venv; without one, skip, or fail under SDV_REQUIRE_FEED_GRPC=1."""
    pins = _pins()
    given = os.environ.get(GRPC_PY_ENV)
    cands = [Path(given)] if given else [Path(sys.executable), PROBE_VENV_PY]
    for py in cands:
        got = _usable(py) if py.exists() else None
        if got == pins:
            return str(py)
        if given:
            pytest.fail("%s names a Python without grpcio and kuksa-client at the recorder lock's pins %s: %s" % (GRPC_PY_ENV, pins, got),
                        pytrace=False)
    value = os.environ.get(REQUIRE_GRPC_ENV)
    if value == "1":
        pytest.fail("%s=1 and no Python with grpcio and kuksa-client at %s was found" % (REQUIRE_GRPC_ENV, pins), pytrace=False)
    if value not in (None, "", "0"):
        pytest.fail("%s is %r: it is 1, or unset" % (REQUIRE_GRPC_ENV, value), pytrace=False)
    pytest.skip("needs a Python with grpcio and kuksa-client 0.6.0 (%s, or the probe venv in WSL)" % GRPC_PY_ENV)


# The driver: in the gRPC Python, the feeder (the real GetValuesReader, a socket bound and connected to a loopback
# receiver) runs on its tick loop from t0; the stub databroker serves GetValues on loopback only from t0 + 3.25 s, is
# stopped at 4.25 s, serves again with steer's data point holding no value at 5.25 s, answers NOT_FOUND from 5.75 s and
# serves as at first from 6.25 s; the feeder stops at 6.75 s. It prints the marks, each tick's start and datagram, what the
# receiver got and the reader's channel counts, as JSON. Every mark is taken after the change it names.
GRPC_DRIVER = r'''
import json, socket, sys, threading, time
from concurrent import futures
sys.dont_write_bytecode = True
sys.path.insert(0, sys.argv[1])
import grpc
from google.protobuf.timestamp_pb2 import Timestamp
from kuksa.val.v2 import types_pb2, val_pb2, val_pb2_grpc
import feed as fd

MODE = {"m": "ok"}
VALUES = [types_pb2.Value(float=13.5), types_pb2.Value(float=0.5), types_pb2.Value(float=-2.0), types_pb2.Value(int32=3),
          types_pb2.Value(bool=True), types_pb2.Value(float=12.0)]


class Stub(val_pb2_grpc.VALServicer):
    def GetValues(self, request, context):
        if MODE["m"] == "notfound":
            context.abort(grpc.StatusCode.NOT_FOUND, "stand-in: a path the catalogue lacks")
        now = time.time_ns()
        out = []
        for sid in request.signal_ids:
            i = fd.PATHS.index(sid.path)
            ts = Timestamp(seconds=now // 10**9, nanos=now % 10**9)
            if MODE["m"] == "novalue" and i == 2:
                out.append(types_pb2.Datapoint(timestamp=ts))
            else:
                out.append(types_pb2.Datapoint(timestamp=ts, value=VALUES[i]))
        return val_pb2.GetValuesResponse(data_points=out)


def serve(port):
    server = grpc.server(futures.ThreadPoolExecutor(max_workers=4))
    val_pb2_grpc.add_VALServicer_to_server(Stub(), server)
    assert server.add_insecure_port("127.0.0.1:%d" % port) == port
    server.start()
    return server


probe = socket.socket()
probe.bind(("127.0.0.1", 0))
port = probe.getsockname()[1]
probe.close()
rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
rx.bind(("127.0.0.1", 0))
rx.settimeout(0.2)
received = []
done = threading.Event()


def receive():
    while not done.is_set():
        try:
            received.append(rx.recv(100).hex())
        except socket.timeout:
            pass


rt = threading.Thread(target=receive)
rt.start()
reader = fd.GetValuesReader("127.0.0.1:%d" % port)
sock = fd.open_socket("127.0.0.1", "127.0.0.1", rx.getsockname()[1])
feeder = fd.Feeder(reader, sock.send, log=lambda m: None)
ticks = []


def tick():
    t = time.monotonic_ns()
    d = feeder.tick()
    ticks.append([t, d.hex() if d is not None else None])


stop = threading.Event()
loop = threading.Thread(target=fd.run_loop, args=(tick,), kwargs={"should_stop": stop.is_set})
t0 = time.monotonic_ns()
loop.start()
marks = {}


def at(ms):
    delay = (t0 + ms * 1_000_000 - time.monotonic_ns()) / 1e9
    if delay > 0:
        time.sleep(delay)


at(3250)
server = serve(port)
marks["serve"] = time.monotonic_ns()
at(4250)
server.stop(0).wait()
marks["gone"] = time.monotonic_ns()
at(5250)
MODE["m"] = "novalue"
server = serve(port)
marks["back"] = time.monotonic_ns()
at(5750)
MODE["m"] = "notfound"
marks["notfound"] = time.monotonic_ns()
at(6250)
MODE["m"] = "ok"
marks["ok"] = time.monotonic_ns()
at(6750)
stop.set()
loop.join()
server.stop(0).wait()
time.sleep(0.3)
done.set()
rt.join()
reader.close()
sock.close()
print(json.dumps({"marks": marks, "ticks": ticks, "received": received, "opened": reader.opened, "closed": reader.closed}))
'''


@pytest.fixture(scope="module")
def grpc_run(grpc_python, tmp_path_factory):
    d = tmp_path_factory.mktemp("feeder-grpc")
    drv = d / "driver.py"
    drv.write_text(GRPC_DRIVER, encoding="ascii")
    r = subprocess.run([grpc_python, "-I", "-B", str(drv), str(CLUSTER)], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr[-3000:]
    out = json.loads(r.stdout)
    out["ticks"] = [(t, bytes.fromhex(h) if h else None) for t, h in out["ticks"]]
    return out


def _between(run, a, b):
    lo = run["marks"][a] if a else 0
    hi = run["marks"][b] if b else float("inf")
    return [(t, d) for t, d in run["ticks"] if lo < t < hi]


def test_the_feeder_started_before_its_stub_databroker_sends_its_first_datagram_in_the_first_tick_after_the_stub_serves(grpc_run):
    before = _between(grpc_run, None, "serve")
    assert len(before) >= 25 and all(d is None for _t, d in before), "nothing while no databroker serves"
    serving = _between(grpc_run, "serve", "gone")
    assert serving and serving[0][1] is not None, "the first tick after the stub serves sends"
    assert all(d is not None for _t, d in serving)
    assert present(serving[0][1]) == set(SLOTS) and cf.decode(serving[0][1]).seq == 1
    assert grpc_run["opened"] >= len(before) + 1, "each failed tick closed its channel, and the next opened a new one"


def test_over_grpc_the_databroker_gone_sends_nothing_and_back_sends_again_in_the_first_tick(grpc_run):
    gone = _between(grpc_run, "gone", "back")
    assert len(gone) >= 5 and all(d is None for _t, d in gone)
    back = _between(grpc_run, "back", "notfound")
    assert back and all(d is not None for _t, d in back), "the first tick after the stub is back sends"


def test_over_grpc_a_data_point_with_no_value_makes_its_slot_absent(grpc_run):
    back = _between(grpc_run, "back", "notfound")
    assert back and all(present(d) == set(SLOTS) - {"steer"} for _t, d in back)
    assert all(cf.decode(d).hazard == 1 for _t, d in back)


def test_over_grpc_not_found_sends_nothing_and_the_next_good_read_sends(grpc_run):
    nf = _between(grpc_run, "notfound", "ok")
    assert len(nf) >= 3 and all(d is None for _t, d in nf)
    ok = _between(grpc_run, "ok", None)
    assert ok and all(d is not None and present(d) == set(SLOTS) for _t, d in ok)


def test_over_grpc_the_receiver_got_every_datagram_sent_with_seq_from_one(grpc_run):
    sent = [d for _t, d in grpc_run["ticks"] if d is not None]
    got = [bytes.fromhex(h) for h in grpc_run["received"]]
    assert got == sent
    assert [cf.decode(d).seq for d in got] == list(range(1, len(got) + 1))


def test_the_broker_command_ends_on_sigterm_with_exit_0_and_sends_nothing_with_no_databroker(grpc_python):
    rx = _receiver()
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    p = subprocess.Popen([grpc_python, "-I", "-B", str(FEED), "broker", "--bind", "127.0.0.1", "--to", "127.0.0.1", "--port",
                          str(rx.getsockname()[1]), "--databroker", "127.0.0.1:%d" % port], stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, text=True)
    try:
        time.sleep(1.0)
        p.send_signal(signal.SIGTERM)
        _out, err = p.communicate(timeout=30)
        rx.settimeout(0.2)
        with pytest.raises(socket.timeout):
            rx.recv(100)
    finally:
        if p.poll() is None:
            p.kill()
        rx.close()
    assert p.returncode == 0, err
    assert "read failed" in err and "stopped" in err and "sent=0" in err
    assert "127.0.0.1" not in err
