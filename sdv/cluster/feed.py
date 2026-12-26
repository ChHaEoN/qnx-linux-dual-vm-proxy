#!/usr/bin/env python3
"""feed.py -- the instrument cluster's feeder: the cluster feed sent from a file or from the databroker (sdv/cluster).

The feeder sends one datagram (clfeed.py's encoder) per 100 ms tick, over UDP to the QNX cluster's port 7190 (the
cluster specification, the project's local design notes, sections 4.4 and 4.5; not in this tree): the feed v1's 48
bytes, or with --feed v2 the feed v2's 96 (THE FEED V2, below).

    feed.py play FILE --bind ADDR --to ADDR [--to ADDR]... [--port PORT] [--feed v1|v2]
    feed.py broker --bind ADDR --to ADDR [--to ADDR]... [--port PORT] [--feed v1|v2] [--databroker 127.0.0.1:PORT] [--seconds S]
                   [--drive-state]

THE SOCKET. At start, before anything is read or sent, one UDP socket is bound to --bind (the Orin's link address)
and then connected to --to and --port (the Pi's, 7190). A connected UDP socket is no listener, so a host's listener
snapshot (`ss -l`) does not list it. A send that fails, the receiver's refusal (ICMP port unreachable, reported on the
next send) among them, is counted as not delivered and the feeder goes on, as when the cluster is not running. Both
addresses are IPv4 literals in loopback (127.0.0.0/8) or RFC 1918; no name is resolved. No argument's value is ever
printed, a refused one included: argparse's own refusals (a stray word, an option mistyped, a value that is no number)
name the option at most, and no option is taken by an abbreviation of it.

MORE THAN ONE RECEIVER. --to may be given up to PEERS_MAX times, each address once: the cluster first, then the Linux guest's
vehicle view, say. Each gets the same bytes on the same port, from a socket of its own, and no send waits, so one that is
absent, refuses or cannot be reached delays and stops no other. The counts are the first one's; each further one has its own
at the end of the last line (to2_sent, to2_refused, to2_send_failed). With several, a socket that cannot be opened is tried
again at each datagram, and only a start that opens none ends the feeder; with one, that start ends it, as ever.

PLAY (a state file, no stack). FILE holds JSON lines; a blank line and a line starting with # are skipped. Each other
line is one object: "hold_ms" (a positive multiple of the 100 ms tick, at most HOLD_MAX_MS, an hour) and the slots to
send, any of "v", "a_x", "steer", "ctl_v" (numbers, in the databroker's units), "gear" (an int in -128..127), "hazard"
(true, false, 0 or 1) and "age_ms" (the age field, 0 when absent; it needs a periodic slot); a slot not named is sent
absent, and a slot named with null is refused (leave it out to send it absent). A line with "silent": true and no slot
sends nothing for its hold, so the cluster reaches NO DATA. Each state is sent once per tick for its hold, which is
counted, never expanded into a list of ticks; seq runs from 1, and the run ends after the last line. The whole file is
read and checked first: any wrong line (an unknown or repeated key, a null, a value the encoder refuses, NaN or
Infinity, a line nested too deeply for json) refuses the file and nothing is sent. Play sends the ages the file gives,
one over FEED_AGE_MAX_MS included, so a state can exercise the receiver's backstop; the feeder's own age bound is broker
mode's, below.

BROKER (the databroker on the same host: kuksa.val.v2 on 127.0.0.1, port 55555 by default, the stack's on the vcan
feed). Each tick makes one GetValues of the six paths, in slot order, with a deadline of READ_DEADLINE_MS:

    v        Vehicle.DualVm.Motion.LongitudinalVelocity       float
    a_x      Vehicle.Acceleration.Longitudinal                float
    steer    Vehicle.Chassis.Axle.Row1.SteeringAngle          float
    gear     Vehicle.Powertrain.Transmission.CurrentGear      int8, served as int32
    hazard   Vehicle.Body.Lights.Hazard.IsSignaling           boolean: its current value, which v2 serves
    ctl_v    Vehicle.DualVm.ControlCommand.Velocity           float

  - A slot is present only from a data point with a value in that tick's read, in the slot's own typed field (a gear
    within int8, a float finite); the value is passed as the databroker serves it, with no unit change. The hazard is no
    exception.
  - THE HAZARD'S AGE (SYS-SAF-05). The light is not periodic, but its provider writes it again every second (the stand-in,
    sdv/stack/mock/mock.py), so the stamp of its value is the provider's last sign of life. It is aged as v2's slow values
    are: without a stamp, or more than SLOW_AGE_MAX_MS after it, its slot is sent absent and the cluster shows the light as
    not known; it never enters the age field. Neither version has a place for that age, so the feeder is what judges it.
  - THE AGE BOUND. A periodic value (v, a_x, steer, gear, ctl_v) needs the data point's stamp (CLOCK_REALTIME, the
    databroker's), and its slot is sent absent once its age, truncated to ms, exceeds FEED_AGE_MAX_MS. The age is the
    feeder's realtime now less the stamp when the feeder first reads that stamp, and from then on it grows with the
    monotonic clock: a wall clock that is set makes no value of a stopped provider young again. A stamp that is ahead of
    now at that first read has no age, and its slot is sent absent until the provider writes with another stamp. A clock
    set back between the write and the first read by less than the value's age makes it that much younger than it is:
    at most a tick, while the reads succeed. At the feeder's start and after reads that failed the first read may come
    much later than the write, so there a clock that was set back meanwhile can make an old value of a stopped provider
    present for up to FEED_AGE_MAX_MS. The age field is the oldest present periodic value's age, 0
    when none is present, so it never exceeds the bound: a stack that froze while the feeder runs reaches the cluster
    as absent slots, never as old values redrawn as fresh.
  - THE READ RULE. A tick whose read fails (an error status, NOT_FOUND for a path the catalogue lacks among them, the
    deadline passed, no connection, a reply that does not hold six data points) sends no datagram. The feeder keeps no
    value from one tick to the next, only when it first read each stamp, so with the databroker gone nothing is sent, and
    the cluster shows NO DATA.
  - THE RECONNECT RULE. A failed read closes the channel it read through, and the next tick opens a new one, with the
    channel argument ("grpc.use_local_subchannel_pool", 1): no subchannel and no reconnect backoff carries from one tick
    to the next, so a feeder started before the databroker sends in the first tick after it serves. One exception: a read
    that ran into its deadline on a channel that has never answered and is younger than OPENING_NS keeps it, so that a
    connection (TLS, with a token deployment) may take longer to open than one read. That read has failed all the same.

THE FEED V2 (--feed v2; without it, or with --feed v1, every request and datagram is v1's). Everything above holds, with
these differences:

  - Broker: the read asks for eleven paths, the six above and these, whose units in the generated catalogue are the
    wire's, so no value is converted:

    a_y      Vehicle.Acceleration.Lateral                     float [m/s^2]
    odo_m    Vehicle.TraveledDistance                         uint32 [m]
    trip_m   Vehicle.TripMeterReading                         uint32 [m]
    range_m  Vehicle.Powertrain.Range                         uint32 [m]
    temp     Vehicle.Exterior.AirTemperature                  float [degrees C]

    sdv-car-state (sdv/cpp/carstate) writes them; a path with no value is sent absent. a_y is a periodic value as v1's
    are. The other four are slow: each needs a stamp no older than SLOW_AGE_MAX_MS and never enters the age, so a producer
    may write them once a second or slower. The engagement, the takeover level and its time left are not asked for and
    are sent absent.
  - Broker with --drive-state: the read asks for two paths more, which sdv-drive-state (sdv/cpp/drivestate) writes:

    engage    Vehicle.DualVm.DriveState.Engagement            uint8, served as uint32: 0 to 2
    takeover  Vehicle.DualVm.DriveState.TakeoverLevel         uint8, served as uint32: 0 to 2

    Both are periodic, with a bound of their own, DRIVE_AGE_MAX_MS: sdv-drive-state writes them every 100 ms, so one write
    may be missed; two in a row take an engaged state off at some places of the tick. They are in sdv/vss/drive-state.json,
    which the databroker is given beside the generated catalogue,
    and in no generated one: an unknown path would fail the whole read, so this is an option. The takeover's time left has
    no path and is sent absent.
  - Play: a line may also name "a_y", "odo_m", "trip_m", "range_m", "temp", "engage" (0 manual, 1 engaged, 2 ending),
    "takeover" (0, 1 or 2) and "takeover_left_ms" (it needs a takeover level, or an engagement of 1, which the
    producer's rule gives level 2); with v1 a file that names one is refused.
  - THE PRODUCER'S RULE, in both modes: an engagement of 1 (engaged) with no takeover level is sent with takeover level 2,
    so a level lost on the way asks the driver to take over; the cluster never guesses one. `level_rule` in the counts
    says how many datagrams it changed.

A failing stretch logs each kind of read failure (its status code, or the exception's class) once, the first time it
occurs, however the kinds alternate, and one line when reads succeed again; the next stretch logs afresh. SIGTERM or
SIGINT ends either mode after its current tick; at the end one line gives the counts (ticks, sent, read_failed, ...).
Exit 0 at an end, 2 for a refused argument, file or a missing gRPC client, 1 when the socket cannot be opened. The
broker needs grpcio and kuksa-client 0.6.0, imported in GetValuesReader only; play needs the standard library only. On
the Orin it runs from the deploy set by feeder-start.sh (sdv/cluster/README.md).

The feed never carries anything the QNX monitor produces, any address or host name, or any system figure. Its numbers
are the specification's design values; it holds no result.
"""
from __future__ import annotations

import argparse
import ipaddress
import json
import math
import os
import signal
import socket
import sys
import threading
import time
from functools import partial
from typing import Any, Callable, Dict, List, NamedTuple, NoReturn, Optional, Sequence, Set, Tuple, Union

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:                          # under python -I the script's own directory is not on the path
    sys.path.insert(0, _HERE)
import clfeed as cf  # noqa: E402

TICK_MS = 100                                      # design value: one datagram per tick, the kind 4 bridge's tick
TICK_NS = TICK_MS * 1_000_000
OPENING_NS = 1_000_000_000                          # design value: a channel with no answer yet is given up at this age
READ_DEADLINE_MS = 50                              # design value: the read's deadline, shorter than the tick
FEED_AGE_MAX_MS = cf.FEED_AGE_MAX_MS               # design value: the feeder's age bound
PORT = cf.PORT
PEERS_MAX = 4                                      # design: the most receivers of one feeder (cl_gw.cpp's GW_PEERS)
DATABROKER = "127.0.0.1:55555"                     # the stack's databroker on the vcan feed
CHANNEL_OPTIONS = (("grpc.use_local_subchannel_pool", 1),)
MS = 1_000_000
NS = 1_000_000_000

PATHS = ("Vehicle.DualVm.Motion.LongitudinalVelocity", "Vehicle.Acceleration.Longitudinal",
         "Vehicle.Chassis.Axle.Row1.SteeringAngle", "Vehicle.Powertrain.Transmission.CurrentGear",
         "Vehicle.Body.Lights.Hazard.IsSignaling", "Vehicle.DualVm.ControlCommand.Velocity")      # slot i is flag bit i
PATHS2 = PATHS + ("Vehicle.Acceleration.Lateral", "Vehicle.TraveledDistance", "Vehicle.TripMeterReading",
                  "Vehicle.Powertrain.Range", "Vehicle.Exterior.AirTemperature")
READ2 = cf.SLOT_NAMES + ("a_y", "odo_m", "trip_m", "range_m", "temp")      # the slot each of PATHS2 fills
PATHS_DRIVE = PATHS2 + ("Vehicle.DualVm.DriveState.Engagement", "Vehicle.DualVm.DriveState.TakeoverLevel")
DRIVE_SLOTS = ("engage", "takeover")
READ_DRIVE = READ2 + DRIVE_SLOTS
FEEDS = ("v1", "v2")
DRIVE = "v2+drive-state"                           # the feed's name here for v2 with --drive-state
FEED_PATHS = {"v1": PATHS, "v2": PATHS2, DRIVE: PATHS_DRIVE}
DRIVE_AGE_MAX_MS = 300                             # design value: the age bound of the engagement and the takeover level
SLOW_AGE_MAX_MS = 5000                             # design value: the age bound of v2's slow slots
KINDS = ("float", "float", "float", "int32", "bool", "float")      # the kuksa.val.v2 Value field each slot takes
KINDS2 = KINDS + ("float", "uint32", "uint32", "uint32", "float")
KINDS_DRIVE = KINDS2 + ("uint32", "uint32")
UINT32_MAX = {"engage": cf.ENGAGE_ENDING, "takeover": cf.TAKEOVER_LEVEL_MAX}      # and U32_MAX for the other uint32 slots
GEAR_MIN, GEAR_MAX = -128, 127
HOST_NETS = tuple(ipaddress.IPv4Network(n) for n in ("127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
LOOPBACK = ipaddress.IPv4Network("127.0.0.0/8")
COUNTERS = ("ticks", "sent", "refused", "send_failed", "read_failed", "valueless", "wrong_type", "untimed", "over_age",
            "not_finite", "age_negative")
COUNTERS2 = COUNTERS + ("level_rule",)
PLAY_SLOTS = ("v", "a_x", "steer", "ctl_v", "gear", "hazard", "age_ms")
PLAY_SLOTS2 = PLAY_SLOTS + cf.XSLOT_NAMES
HOLD_MAX_MS = 3_600_000                            # bound on one play line's hold: an hour, far past any state's need


class FeederError(ValueError):
    """An argument or a state file the feeder refuses."""


class ReadFailed(Exception):
    """A tick's read failed: `code` is the status code's name, or the exception's class."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class Point(NamedTuple):
    """One data point as read: the typed field holding its value (None: no value), the value, the stamp in ns."""
    kind: Optional[str]
    value: Any
    stamp_ns: Optional[int]


def _log(msg: str) -> None:
    sys.stderr.write("feed: %s\n" % msg)
    sys.stderr.flush()


# --- the hosts --------------------------------------------------------------------------------------------------------

def host_problem(host: Any) -> Optional[str]:
    """Why this is not a host the feeder binds to or sends to (None when it is): an IPv4 literal in loopback or RFC 1918,
    and nothing else; no name is resolved. The value is never repeated."""
    if not isinstance(host, str):
        return "not an IPv4 literal"
    try:
        ip = ipaddress.IPv4Address(host)
    except ValueError:
        return "not an IPv4 literal (no name is resolved)"
    if not any(ip in n for n in HOST_NETS):
        return "neither loopback (127.0.0.0/8) nor RFC 1918"
    return None


def databroker_problem(target: Any) -> Optional[str]:
    """Why this is not the databroker the feeder reads (None when it is): a loopback IPv4 literal and a port, HOST:PORT."""
    if not isinstance(target, str):
        return "not HOST:PORT"
    host, sep, port = target.rpartition(":")
    if not sep or not port.isdigit() or not 1 <= int(port) <= 65535:
        return "not HOST:PORT with a port in 1..65535"
    try:
        ip = ipaddress.IPv4Address(host)
    except ValueError:
        return "its host is not an IPv4 literal"
    if ip not in LOOPBACK:
        return "its host is not loopback: the feeder reads the databroker on its own host"
    return None


def open_socket(bind: str, to: str, port: int) -> socket.socket:
    """One UDP socket, bound to (bind, any port) and then connected to (to, port)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.bind((bind, 0))
        s.connect((to, port))
        s.setblocking(False)                       # a full send buffer is a send that failed, never a wait
    except OSError:
        s.close()
        raise
    return s


def deliver(send: Callable[[bytes], Any], datagram: bytes, n: Dict[str, int]) -> bool:
    """Send one datagram; a refused or failed send is counted as not delivered, and the feeder goes on."""
    try:
        send(datagram)
    except ConnectionRefusedError:
        n["refused"] += 1
        return False
    except OSError:
        n["send_failed"] += 1
        return False
    n["sent"] += 1
    return True


class Peers:
    """The receivers, each with a socket of its own (the module docstring, MORE THAN ONE RECEIVER). `send` is the first one's
    send, its errors its caller's to count; what becomes of the others is counted here."""

    def __init__(self, bind: str, to: Sequence[str], port: int) -> None:
        self._bind, self._to, self._port = bind, list(to), port
        self._socks: List[Any] = [None] * len(self._to)
        self._n = [dict.fromkeys(("sent", "refused", "send_failed"), 0) for _ in self._to[1:]]
        failed: Optional[OSError] = None
        for k in range(len(self._to)):
            try:
                self._open(k)
            except OSError as err:
                failed = err
        if failed is not None and all(s is None for s in self._socks):
            raise failed

    def _open(self, k: int) -> Any:
        if self._socks[k] is None:
            self._socks[k] = open_socket(self._bind, self._to[k], self._port)
        return self._socks[k]

    def _send(self, k: int, datagram: bytes) -> None:
        self._open(k).send(datagram)

    def send(self, datagram: bytes) -> None:
        try:
            self._send(0, datagram)
        finally:
            for k, n in enumerate(self._n, 1):
                deliver(partial(self._send, k), datagram, n)

    def counts(self) -> Dict[str, int]:
        return {"to%d_%s" % (k, name): v for k, n in enumerate(self._n, 2) for name, v in n.items()}

    def close(self) -> None:
        for s in self._socks:
            if s is not None:
                s.close()


# --- broker mode: the read, the slots, the age bound ------------------------------------------------------------------

def point_of(dp: Any) -> Point:
    """A kuksa.val.v2 Datapoint as a Point: its one typed field and value, or no value; its stamp in ns, or None."""
    stamp = dp.timestamp.seconds * NS + dp.timestamp.nanos if dp.HasField("timestamp") else None
    if not dp.HasField("value"):
        return Point(None, None, stamp)
    fields = dp.value.ListFields()
    if not fields:
        return Point(None, None, stamp)
    return Point(fields[0][0].name, fields[0][1], stamp)


def _code_of(err: BaseException) -> str:
    code = getattr(err, "code", None)
    if callable(code):
        try:
            return str(code().name)
        except Exception:  # noqa: BLE001 -- a code that cannot be read is named by the exception's class
            pass
    return type(err).__name__


class GetValuesReader:
    """One kuksa.val.v2 GetValues of the feed's paths per read, on an insecure channel it owns (the module docstring's
    read and reconnect rules). `modules` stands in for (grpc, types_pb2, val_pb2, val_pb2_grpc) in the tests; left out,
    they are imported here, from grpcio and kuksa-client."""

    def __init__(self, target: str = DATABROKER, deadline_ms: int = READ_DEADLINE_MS, modules: Optional[Sequence[Any]] = None,
                 feed: str = "v1") -> None:
        if modules is None:
            import grpc
            from kuksa.val.v2 import types_pb2, val_pb2, val_pb2_grpc
            modules = (grpc, types_pb2, val_pb2, val_pb2_grpc)
        self._grpc, types, val, self._stubs = modules
        self._target = target
        self._timeout = deadline_ms / 1000.0
        paths = FEED_PATHS[feed]
        self._count = len(paths)
        self._request = val.GetValuesRequest(signal_ids=[types.SignalID(path=p) for p in paths])
        self._channel: Any = None
        self._stub: Any = None
        self._opening: Optional[int] = None             # when the channel was opened; None once it has answered
        self.opened = 0
        self.closed = 0

    def read(self) -> List[Point]:
        if self._channel is None:
            self._channel = self._grpc.insecure_channel(self._target, options=list(CHANNEL_OPTIONS))
            self._stub = self._stubs.VALStub(self._channel)
            self._opening = time.monotonic_ns()
            self.opened += 1
        try:
            reply = self._stub.GetValues(self._request, timeout=self._timeout)
            points = [point_of(dp) for dp in reply.data_points]
        except Exception as err:  # noqa: BLE001 -- any failed read is the tick's, and closes the channel (THE RECONNECT RULE)
            code = _code_of(err)
            if code != "DEADLINE_EXCEEDED" or self._opening is None or time.monotonic_ns() - self._opening >= OPENING_NS:
                self._drop()
            raise ReadFailed(code) from err
        self._opening = None
        if len(points) != self._count:
            self._drop()
            raise ReadFailed("count")
        return points

    def _drop(self) -> None:
        channel, self._channel, self._stub = self._channel, None, None
        if channel is not None:
            self.closed += 1
            try:
                channel.close()
            except Exception:  # noqa: BLE001 -- the channel is given up either way
                pass

    def close(self) -> None:
        self._drop()


Ages = Dict[str, Tuple[int, int, int]]             # by slot: the stamp last read, its age then, the monotonic time then


def _age_ns(ages: Ages, name: str, stamp: int, now_ns: int, mono_ns: int) -> int:
    """The age of the slot's value (the module docstring, THE AGE BOUND); below 0 when it cannot be known."""
    held = ages.get(name)
    if held is None or held[0] != stamp:
        held = ages[name] = (stamp, now_ns - stamp, mono_ns)
    return held[1] if held[1] < 0 else held[1] + mono_ns - held[2]


def _take(names: Sequence[str], kinds: Sequence[str], points: Sequence[Point], now_ns: int, mono_ns: int, counts: Dict[str, int],
          held: Optional[Ages]) -> Dict[str, Any]:
    """The slots one tick's points fill and the age they make ("age_ms"), counting each slot left out in `counts` by why.
    `held` is the feeder's from tick to tick; None is a first read."""
    first: Ages = {} if held is None else held
    values: Dict[str, Any] = {}
    ages: List[int] = []
    for name, kind_wanted, point in zip(names, kinds, points):
        kind, value, stamp = point
        if kind is None:
            counts["valueless"] += 1
            continue
        if kind != kind_wanted or (name == "gear" and (isinstance(value, bool) or not GEAR_MIN <= value <= GEAR_MAX)) \
                or (kind == "uint32" and (isinstance(value, bool) or not 0 <= value <= UINT32_MAX.get(name, cf.U32_MAX))):
            counts["wrong_type"] += 1
            continue
        if stamp is None:
            counts["untimed"] += 1
            continue
        age_ns = _age_ns(first, name, stamp, now_ns, mono_ns)
        if age_ns < 0:                                   # the clock was set back: how old the value is cannot be known
            counts["age_negative"] += 1
            continue
        age_ms = age_ns // MS
        slow = name in cf.SLOW_SLOTS or name == "hazard"
        if age_ms > (SLOW_AGE_MAX_MS if slow else DRIVE_AGE_MAX_MS if name in DRIVE_SLOTS else FEED_AGE_MAX_MS):
            counts["over_age"] += 1
            continue
        if kind == "float" and not math.isfinite(value):
            counts["not_finite"] += 1
            continue
        values[name] = int(value) if name == "hazard" else value
        if not slow:
            ages.append(age_ms)
    values["age_ms"] = max(ages) if ages else 0
    return values


def pack(points: Sequence[Point], seq: int, now_ns: int, mono_ns: int, n: Optional[Dict[str, int]] = None,
         held: Optional[Ages] = None) -> bytes:
    """The v1 datagram one tick's six points make (the module docstring's slots and age bound), counting each slot sent
    absent in `n` by why."""
    counts = n if n is not None else dict.fromkeys(COUNTERS, 0)
    return cf.encode(seq, mono_ns, **_take(cf.SLOT_NAMES, KINDS, points, now_ns, mono_ns, counts, held))


def pack2(points: Sequence[Point], seq: int, now_ns: int, mono_ns: int, n: Optional[Dict[str, int]] = None,
          held: Optional[Ages] = None) -> bytes:
    """The v2 datagram one tick's points make, eleven or with --drive-state's two thirteen, counting as pack does."""
    counts = n if n is not None else dict.fromkeys(COUNTERS2, 0)
    return datagram2(seq, mono_ns, _take(READ_DRIVE, KINDS_DRIVE, points, now_ns, mono_ns, counts, held), counts)


def datagram2(seq: int, mono_ns: int, values: Dict[str, Any], counts: Dict[str, int]) -> bytes:
    """The v2 datagram of these values, every v2 datagram the feeder sends: the producer's rule (the module docstring) first,
    then clfeed's encoder. `values` is left as it is."""
    if values.get("engage") == cf.ENGAGE_ENGAGED and values.get("takeover") is None:
        values = dict(values, takeover=cf.TAKEOVER_LEVEL_MAX)
        counts["level_rule"] += 1
    return cf.encode2(seq, mono_ns, **values)


class Feeder:
    """Broker mode's tick: one read, then one datagram, or none when the read failed. It keeps no value between ticks,
    only when it first read each stamp."""

    def __init__(self, reader: Any, send: Callable[[bytes], Any], realtime_ns: Callable[[], int] = time.time_ns,
                 monotonic_ns: Callable[[], int] = time.monotonic_ns, log: Callable[[str], None] = _log, feed: str = "v1") -> None:
        self._reader = reader
        self._send = send
        self._realtime_ns = realtime_ns
        self._monotonic_ns = monotonic_ns
        self._log = log
        self._pack = pack if feed == "v1" else pack2
        self.seq = 0
        self._ages: Ages = {}
        self.n: Dict[str, int] = dict.fromkeys(COUNTERS if feed == "v1" else COUNTERS2, 0)
        self._failing: Set[str] = set()            # the kinds of failure logged since the last read that succeeded

    def tick(self) -> Optional[bytes]:
        self.n["ticks"] += 1
        try:
            points = self._reader.read()
        except ReadFailed as err:
            self.n["read_failed"] += 1
            if err.code not in self._failing:
                self._log("read failed (%s): nothing is sent until a read succeeds" % err.code)
            self._failing.add(err.code)
            return None
        if self._failing:
            self._log("read ok again")
            self._failing.clear()
        self.seq += 1
        mono_ns = self._monotonic_ns()                   # before the wall clock: a wait between the two makes a value older
        datagram = self._pack(points, self.seq, self._realtime_ns(), mono_ns, self.n, self._ages)
        deliver(self._send, datagram, self.n)
        return datagram


# --- play mode ----------------------------------------------------------------------------------------------------------

class PlayState(NamedTuple):
    """One line of a play file: its hold, and the slots to send (None: a silent stretch)."""
    hold_ms: int
    values: Optional[Dict[str, Any]]


def _pairs(pairs: List[Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for k, v in pairs:
        if k in out:
            raise FeederError("the key %r is given twice" % k)
        out[k] = v
    return out


def _no_constant(name: str) -> Any:
    raise ValueError("%s is no JSON number" % name)


def parse_play(text: str, feed: str = "v1") -> List[PlayState]:
    """A play file's states (the module docstring, PLAY); FeederError names the first wrong line."""
    slots = PLAY_SLOTS2 if feed == "v2" else PLAY_SLOTS
    states: List[PlayState] = []
    for n, raw in enumerate(text.split("\n"), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        try:
            obj = json.loads(line, object_pairs_hook=_pairs, parse_constant=_no_constant)
        except FeederError as err:
            raise FeederError("line %d: %s" % (n, err)) from None
        except ValueError as err:
            raise FeederError("line %d: not one JSON object (%s)" % (n, err)) from None
        except RecursionError:
            raise FeederError("line %d: not one JSON object (nested too deeply)" % n) from None
        if not isinstance(obj, dict):
            raise FeederError("line %d: not one JSON object" % n)
        newer = sorted(set(obj) & set(PLAY_SLOTS2) - set(slots))
        if newer:
            raise FeederError("line %d: %s needs --feed v2" % (n, ", ".join(newer)))
        unknown = sorted(set(obj) - {"hold_ms", "silent"} - set(slots))
        if unknown:
            raise FeederError("line %d: unknown key %s" % (n, ", ".join(unknown)))
        hold = obj.get("hold_ms")
        if isinstance(hold, bool) or not isinstance(hold, int) or hold > HOLD_MAX_MS or hold <= 0 or hold % TICK_MS:
            raise FeederError("line %d: hold_ms must be a positive multiple of %d, at most %d (an int)" % (n, TICK_MS, HOLD_MAX_MS))
        silent = obj.get("silent", False)
        if not isinstance(silent, bool):
            raise FeederError("line %d: silent is true or false" % n)
        nulls = [k for k in slots if k in obj and obj[k] is None]
        if nulls:
            raise FeederError("line %d: %s is null: leave a slot out to send it absent" % (n, ", ".join(nulls)))
        values = {k: obj[k] for k in slots if k in obj}
        if silent:
            if values:
                raise FeederError("line %d: a silent line names no slot" % n)
            states.append(PlayState(hold, None))
            continue
        try:
            if feed == "v2":
                datagram2(1, 0, values, dict.fromkeys(COUNTERS2, 0))
            else:
                cf.encode(1, 0, **values)
        except cf.FeedError as err:
            raise FeederError("line %d: %s" % (n, err)) from None
        states.append(PlayState(hold, values))
    if not states:
        raise FeederError("no state in the file")
    return states


def load_play(path: str, feed: str = "v1") -> List[PlayState]:
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except (OSError, UnicodeDecodeError) as err:
        raise FeederError("the state file cannot be read (%s)" % type(err).__name__) from None
    return parse_play(text, feed)


class Player:
    """Play mode's tick: the next tick of the file's states, each state's ticks counted down, never expanded."""

    def __init__(self, states: Sequence[PlayState], send: Callable[[bytes], Any],
                 monotonic_ns: Callable[[], int] = time.monotonic_ns, feed: str = "v1") -> None:
        self._states = list(states)
        self._ticks = [s.hold_ms // TICK_MS for s in states]
        self._send = send
        self._monotonic_ns = monotonic_ns
        self._i = 0                                # the state being sent
        self._k = 0                                # its ticks done
        self._skip()
        self.seq = 0
        self.n: Dict[str, int] = {"ticks": 0, "sent": 0, "refused": 0, "send_failed": 0, "silent": 0}
        self._v2 = feed == "v2"
        if self._v2:
            self.n["level_rule"] = 0

    def _skip(self) -> None:
        while self._i < len(self._states) and self._k >= self._ticks[self._i]:
            self._i += 1
            self._k = 0

    def finished(self) -> bool:
        return self._i >= len(self._states)

    def tick(self) -> Optional[bytes]:
        if self.finished():
            return None
        state = self._states[self._i]
        self._k += 1
        self._skip()
        self.n["ticks"] += 1
        if state.values is None:
            self.n["silent"] += 1
            return None
        self.seq += 1
        if self._v2:
            datagram = datagram2(self.seq, self._monotonic_ns(), state.values, self.n)
        else:
            datagram = cf.encode(self.seq, self._monotonic_ns(), **state.values)
        deliver(self._send, datagram, self.n)
        return datagram


# --- the tick loop and the command line ---------------------------------------------------------------------------------

def run_loop(tick: Callable[[], Any], finished: Callable[[], bool] = lambda: False, should_stop: Callable[[], bool] = lambda: False,
             seconds: Optional[float] = None, clock: Callable[[], int] = time.monotonic_ns, sleep: Callable[[float], Any] = time.sleep,
             tick_ns: int = TICK_NS) -> Dict[str, int]:
    """Call `tick` on a fixed grid of tick_ns from the first call, until `finished`, `should_stop` or `seconds` says so.
    A tick that ends past the next grid point skips to the first grid point after now; the skipped points are `late`."""
    start = clock()
    k = 0
    late = 0
    while not (should_stop() or finished()):
        if seconds is not None and clock() - start >= seconds * NS:
            break
        tick()
        k += 1
        now = clock()
        if now > start + k * tick_ns:
            nxt = (now - start) // tick_ns + 1
            late += nxt - k
            k = nxt
        sleep((start + k * tick_ns - now) / NS)
    return {"ticks": k - late, "late": late}


def run_broker(bind: str, to: Union[str, Sequence[str]], port: int, target: str = DATABROKER, seconds: Optional[float] = None, reader: Any = None,
               should_stop: Callable[[], bool] = lambda: False, log: Callable[[str], None] = _log,
               feed: str = "v1") -> Dict[str, int]:
    """Broker mode: the reader (imported here when not given), then the sockets, before the first read; then the ticks."""
    if reader is None:
        reader = GetValuesReader(target, feed=feed)
    try:
        sock = Peers(bind, [to] if isinstance(to, str) else to, port)
    except OSError:
        reader.close()
        raise
    try:
        feeder = Feeder(reader, sock.send, log=log, feed=feed)
        log("broker: socket bound and connected; reading the databroker")
        loop = run_loop(feeder.tick, should_stop=should_stop, seconds=seconds)
    finally:
        reader.close()
        sock.close()
    return dict(feeder.n, late=loop["late"], **sock.counts())


def _summary(counts: Dict[str, int]) -> str:
    return "stopped: " + " ".join("%s=%d" % kv for kv in counts.items())


class _Parser(argparse.ArgumentParser):
    """argparse that takes no option by an abbreviation, and whose refusals repeat no argument's value: argparse's own
    message quotes what it refuses (an address typed as a stray word, as --port's value or after a mistyped option), so
    only a message made of this parser's own names passes, and any other gives a fixed line naming the option at most."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        kwargs["allow_abbrev"] = False
        super().__init__(*args, **kwargs)

    def _names(self) -> Set[str]:
        """How argparse names this parser's arguments in its messages: an option's strings joined by '/', a metavar, a dest."""
        names: Set[str] = set()
        for action in self._actions:
            if action.option_strings:
                names.add("/".join(action.option_strings))
            for name in (action.metavar, action.dest):
                if name not in (None, argparse.SUPPRESS):
                    names.add(str(name))
        return names

    def error(self, message: str) -> NoReturn:
        names = self._names()
        head, _sep, rest = message.partition(": ")
        if head == "the following arguments are required" and rest and all(x in names for x in rest.split(", ")):
            why = message
        elif head.startswith("argument ") and head[len("argument "):] in names:
            why = "%s is refused" % head
        else:
            why = "the arguments are refused"
        self.print_usage(sys.stderr)
        self.exit(2, "%s: %s (%s --help)\n" % (self.prog, why, self.prog))


def _parser() -> argparse.ArgumentParser:
    p = _Parser(prog="feed.py", description="The instrument cluster's feeder: the cluster feed over UDP.")
    sub = p.add_subparsers(dest="mode", metavar="{play,broker}")
    for mode, what in (("play", "send a state file's states in turn"), ("broker", "send what the databroker serves")):
        q = sub.add_parser(mode, help=what, description=what)
        if mode == "play":
            q.add_argument("file", metavar="FILE", help="the state file: JSON lines (feed.py's docstring, PLAY)")
        q.add_argument("--bind", required=True, help="the address the socket is bound to (an IPv4 literal)")
        q.add_argument("--to", required=True, action="append", help="the cluster's address (an IPv4 literal); given again, a "
                       "further receiver's (%d at most)" % PEERS_MAX)
        q.add_argument("--port", type=int, default=PORT, help="the cluster's UDP port (default %d)" % PORT)
        q.add_argument("--feed", choices=FEEDS, default="v1", help="the feed's version (default v1)")
        if mode == "broker":
            q.add_argument("--databroker", default=DATABROKER, help="the databroker, HOST:PORT on loopback (default %s)" % DATABROKER)
            q.add_argument("--seconds", type=float, default=None, help="end after S seconds (default: run until SIGTERM)")
            q.add_argument("--drive-state", action="store_true", help="with --feed v2: send the engagement and the takeover level too")
    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    if args.mode is None:
        parser.print_usage(sys.stderr)
        sys.stderr.write("feed.py: give a mode, play or broker\n")
        return 2
    problems = []
    for opt, value in (("--bind", args.bind), *(("--to", to) for to in args.to)):
        why = host_problem(value)
        if why:
            problems.append("%s is %s" % (opt, why))
    if len(args.to) > PEERS_MAX:
        problems.append("--to is given more than %d times" % PEERS_MAX)
    if len(set(args.to)) != len(args.to):
        problems.append("--to names one address twice")
    if not 1 <= args.port <= 65535:
        problems.append("--port is outside 1..65535")
    if args.mode == "broker":
        why = databroker_problem(args.databroker)
        if why:
            problems.append("--databroker is %s" % why)
        if args.seconds is not None and not (math.isfinite(args.seconds) and args.seconds > 0):
            problems.append("--seconds must be a positive number")
        if args.drive_state and args.feed != "v2":
            problems.append("--drive-state needs --feed v2")
    if problems:
        for why in problems:
            _log(why)
        return 2
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda _s, _f: stop.set())
    if args.mode == "play":
        try:
            states = load_play(args.file, args.feed)
        except FeederError as err:
            _log("the state file is refused: %s" % err)
            return 2
        try:
            sock = Peers(args.bind, args.to, args.port)
        except OSError as err:
            _log("the socket cannot be opened (%s)" % type(err).__name__)
            return 1
        try:
            player = Player(states, sock.send, feed=args.feed)
            loop = run_loop(player.tick, finished=player.finished, should_stop=stop.is_set)
        finally:
            sock.close()
        _log(_summary(dict(player.n, late=loop["late"], **sock.counts())))
        return 0
    feed = DRIVE if args.drive_state else args.feed
    try:
        reader = GetValuesReader(args.databroker, feed=feed)
    except ImportError as err:
        _log("broker needs grpcio and kuksa-client 0.6.0 (sdv/stack/recorder/requirements.aarch64.lock): %s" % type(err).__name__)
        return 2
    try:
        counts = run_broker(args.bind, args.to, args.port, seconds=args.seconds, reader=reader, should_stop=stop.is_set,
                            feed=feed)
    except OSError as err:
        _log("the socket cannot be opened (%s)" % type(err).__name__)
        return 1
    _log(_summary(counts))
    return 0


if __name__ == "__main__":
    sys.exit(main())
