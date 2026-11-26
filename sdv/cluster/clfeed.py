"""clfeed.py -- the cluster feed v1: encode, decode, the drop rules and the display-unit reference (sdv/cluster).

The instrument cluster's one-way UDP feed, from a feeder on the Orin to the QNX cluster on a Raspberry Pi (the cluster
specification, the project's local design notes, sections 4.4 and 6.1; not in this tree). Its C twin is cl_feed.c, held
to this module datagram by datagram by tests/test_sdv_cluster_feed.py, through tests/fixtures/cluster/feed-v1-vectors.txt
and a seeded corpus.

    bytes    field
    0..3     magic, ASCII QCF1
    4        version, 1
    5        flags, each "a value is present": b0 v, b1 a_x, b2 steer, b3 gear, b4 hazard, b5 ctl_v; b6, b7 zero
    6..7     u16 age [ms] of the oldest present periodic value (v, a_x, steer, gear, ctl_v) at packing, saturated at
             0xFFFF; 0 when none is present; the hazard never enters it
    8..15    u64 seq, from 1 at each feeder start
    16..23   u64 the feeder's CLOCK_MONOTONIC [ns], carried for logs, never compared with the receiver's clock
    24..27   f32 v [m/s], signed (Vehicle.DualVm.Motion.LongitudinalVelocity)
    28..31   f32 a_x [m/s^2] (Vehicle.Acceleration.Longitudinal)
    32..35   f32 steering angle [degrees], positive left (Vehicle.Chassis.Axle.Row1.SteeringAngle)
    36..39   f32 ctl_v [m/s] (Vehicle.DualVm.ControlCommand.Velocity)
    40       i8 gear (Vehicle.Powertrain.Transmission.CurrentGear)
    41       u8 hazard, 0 or 1 (Vehicle.Body.Lights.Hazard.IsSignaling)
    42..47   zero

Little-endian; every f32 is IEEE binary32. An absent slot is all zero bytes (0.0, never -0.0); a present -0.0 is a value.
The feeder passes each value as the databroker serves it: only the cluster converts units, here and in cl_feed.c.

THE DROP RULES, checked in this order (DROP_CODES; cl_feed.h's CL_DROP_* carry the same numbers): a length other than
48; a wrong magic; a wrong version; b6 or b7 set; a non-zero byte in 42..47; a non-zero byte in an absent slot; a
non-zero age with no periodic slot present; a present f32 that is not finite; a present hazard byte other than 0 or 1;
seq 0. `drop_reasons` names every rule a datagram breaks, in that order (a wrong length alone: nothing else is read),
and a receiver counts the first. `encode` writes nothing these rules drop and refuses a non-finite value, which
`pack_bits` injects (it takes each f32 slot's exact bits); every other malformed datagram is a byte patch on a packed
one, as the tests build them, never a codec option.

THE DISPLAY UNITS (`state_from_feed`; cl_feed.c's cl_state_from_feed). The receiver's backstop first: in a datagram whose
age exceeds FEED_AGE_MAX_MS every periodic slot is taken as absent, and the hazard is kept. Then each present f32 input
is clamped to [-IN_ABS_MAX, IN_ABS_MAX], multiplied once in binary32, rounded once half to even (lrintf in its default
mode) and clamped to its display range: speed_kmh10 = |v| x 36 and ctl_kmh10 = |ctl_v| x 36 in [0, SPEED_KMH10_MAX] and
[0, CTL_KMH10_MAX], ax_cms2 = a_x x 100 within +-AX_CMS2_ABS_MAX, steer_d10 = steer x 10 within +-STEER_D10_ABS_MAX.
Here the binary32 product is the two binary32 values' product in binary64, which is exact (two 24-bit significands make
at most 48 bits), rounded once to binary32; the clamp keeps it inside binary32's range. The state is the datagram's as
just accepted: each present slot fresh, the needle settled at the speed, the mode live, and an absent slot's value 0.

THE VECTORS. `python3 -B clfeed.py vectors OUT` writes the vector file (`vectors_text`); `python3 -B clfeed.py check
FILE` compares one with it (exit 0 current, 1 stale). ASCII, LF, fields separated by one tab: `clfeed-vectors 1`, then
`codes`, `fields` and `records N`, then N records `NAME HEX RESULT`. HEX is the datagram (any length, the length rule
needs others); RESULT is `result_line`'s text, `drop CODE` or `ok` with the decoded fields (flags, age, seq, mono_ns, the
four f32 slots' bits, gear, hazard) and the display state (present and fresh as one digit per slot, b0 first, then the
eight integers), integers in decimal and bits in lowercase hex.

Standard library only; nothing here imports another sdv package. Its numbers are the specification's and sdv/cluster's
design values; it holds test inputs, no result.
"""
from __future__ import annotations

import struct
import sys
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

MAGIC = b"QCF1"
VERSION = 1
FEED_BYTES = 48
PORT = 7190                     # the receiver's UDP port
AGE_SATURATED = 0xFFFF
FEED_AGE_MAX_MS = 500           # design value: the feeder's age bound, and the receiver's backstop above it
IN_ABS_MAX = 1000.0             # design value: the input clamp, exact in binary32
SPEED_KMH10_MAX = 3000          # design values set here: the display ranges
CTL_KMH10_MAX = 3000
AX_CMS2_ABS_MAX = 2000
STEER_D10_ABS_MAX = 900

O_MAGIC, O_VERSION, O_FLAGS, O_AGE, O_SEQ, O_MONO = 0, 4, 5, 6, 8, 16
O_V, O_AX, O_STEER, O_CTL_V, O_GEAR, O_HAZARD, O_RESERVED = 24, 28, 32, 36, 40, 41, 42

SLOT_NAMES = ("v", "a_x", "steer", "gear", "hazard", "ctl_v")     # slot i is flag bit i (cl_state.h's CL_SLOT_*)
SLOT_V, SLOT_AX, SLOT_STEER, SLOT_GEAR, SLOT_HAZARD, SLOT_CTL_V = range(6)
SLOT_SPANS = ((O_V, O_V + 4), (O_AX, O_AX + 4), (O_STEER, O_STEER + 4), (O_GEAR, O_GEAR + 1), (O_HAZARD, O_HAZARD + 1),
              (O_CTL_V, O_CTL_V + 4))
F_V, F_AX, F_STEER, F_GEAR, F_HAZARD, F_CTL_V = 0x01, 0x02, 0x04, 0x08, 0x10, 0x20     # 1 << slot
F_PERIODIC = F_V | F_AX | F_STEER | F_GEAR | F_CTL_V
F_RESERVED = 0xC0
F32_SLOTS = (("v", SLOT_V, O_V), ("a_x", SLOT_AX, O_AX), ("steer", SLOT_STEER, O_STEER), ("ctl_v", SLOT_CTL_V, O_CTL_V))

MODE_NO_DATA = 0
MODE_LIVE = 1

# The drop rules in the order they are checked, with cl_feed.h's numbers (0 is CL_FEED_OK).
DROP_CODES: Dict[str, int] = {
    "length": 1,
    "magic": 2,
    "version": 3,
    "flags-reserved": 4,
    "reserved-nonzero": 5,
    "absent-nonzero": 6,
    "age-without-periodic": 7,
    "not-finite": 8,
    "hazard-range": 9,
    "seq-zero": 10,
}

# magic, version, flags, age, seq, mono_ns, the four f32 slots as raw bits (v, a_x, steer, ctl_v), gear, hazard, zero.
_WIRE = struct.Struct("<4sBBHQQIIIIbB6x")
assert _WIRE.size == FEED_BYTES

U64_MAX = (1 << 64) - 1
FLT_MAX_BITS = 0x7F7FFFFF
FORMAT = "clfeed-vectors\t1"
FIELDS = ("ok flags age_ms seq mono_ns v_bits a_x_bits steer_bits ctl_v_bits gear hazard"
          " | present fresh speed_kmh10 ctl_kmh10 ax_cms2 steer_d10 gear hazard needle_kmh10 mode")


class FeedError(ValueError):
    """Values an honest datagram cannot carry (encode and pack_bits), or a vector set that is not what it says."""


class FeedDrop(ValueError):
    """A datagram a receiver drops: `reason` the first rule it breaks, `code` that rule's number, `reasons` every one."""

    def __init__(self, reasons: Sequence[str]) -> None:
        self.reasons = list(reasons)
        self.reason = self.reasons[0]
        self.code = DROP_CODES[self.reason]
        super().__init__("cluster feed datagram dropped: " + ", ".join(self.reasons))


# --- binary32 helpers -------------------------------------------------------------------------------------------------

def f32_bits(x: float) -> int:
    """The binary32 bits of x rounded to binary32 (FeedError if it overflows binary32)."""
    try:
        return struct.unpack("<I", struct.pack("<f", x))[0]
    except (OverflowError, struct.error) as err:
        raise FeedError("%r does not fit a binary32" % (x,)) from err


def bits_f32(bits: int) -> float:
    """The binary32 with these bits, widened to a Python float (a signalling NaN may come back quieted)."""
    return struct.unpack("<f", struct.pack("<I", bits))[0]


def f32(x: float) -> float:
    """x rounded once to binary32 (ties to even) and widened back."""
    return bits_f32(f32_bits(x))


def f32_is_finite_bits(bits: int) -> bool:
    return ((bits >> 23) & 0xFF) != 0xFF


def f32_next_up(x: float) -> float:
    """The next binary32 above the binary32 x (x must already be a finite binary32 value)."""
    if f32(x) != x:
        raise FeedError("%r is not a binary32 value" % (x,))
    b = f32_bits(x)
    if b == 0x80000000:
        b = 0
    b = b - 1 if b & 0x80000000 else b + 1
    return bits_f32(b)


def f32_next_down(x: float) -> float:
    return -f32_next_up(-x)


# --- packing ----------------------------------------------------------------------------------------------------------

def _check_int(name: str, x: Any, lo: int, hi: int) -> int:
    if isinstance(x, bool) or not isinstance(x, int):
        raise FeedError("%s must be an int, not %r" % (name, x))
    if not lo <= x <= hi:
        raise FeedError("%s %d outside %d..%d" % (name, x, lo, hi))
    return x


def pack_bits(seq: int, mono_ns: int, v_bits: Optional[int] = None, ax_bits: Optional[int] = None,
              steer_bits: Optional[int] = None, ctl_bits: Optional[int] = None, gear: Optional[int] = None,
              hazard: Optional[int] = None, age_ms: int = 0) -> bytes:
    """Pack a datagram from raw parts: each f32 slot as its exact binary32 bits (None = absent), so any pattern,
    a non-finite one included, can be injected. It still refuses what no rule lets a field hold (seq 0, a field
    outside its width, a hazard other than 0 or 1, an age with no periodic value present); the other malformed
    datagrams are byte patches on a packed one (module docstring)."""
    _check_int("seq", seq, 1, U64_MAX)
    _check_int("mono_ns", mono_ns, 0, U64_MAX)
    _check_int("age_ms", age_ms, 0, AGE_SATURATED)
    flags = 0
    raw: List[int] = []
    for (name, slot, _off), bits in zip(F32_SLOTS, (v_bits, ax_bits, steer_bits, ctl_bits)):
        if bits is None:
            raw.append(0)
        else:
            raw.append(_check_int(name + " bits", bits, 0, 0xFFFFFFFF))
            flags |= 1 << slot
    g = 0
    if gear is not None:
        g = _check_int("gear", gear, -128, 127)
        flags |= F_GEAR
    h = 0
    if hazard is not None:
        h = int(hazard) if isinstance(hazard, bool) else _check_int("hazard", hazard, 0, 1)
        flags |= F_HAZARD
    if not flags & F_PERIODIC and age_ms != 0:
        raise FeedError("age %d ms with no periodic value present (the age of none is 0)" % age_ms)
    return _WIRE.pack(MAGIC, VERSION, flags, age_ms, seq, mono_ns, raw[0], raw[1], raw[2], raw[3], g, h)


def encode(seq: int, mono_ns: int, v: Optional[float] = None, a_x: Optional[float] = None,
           steer: Optional[float] = None, ctl_v: Optional[float] = None, gear: Optional[int] = None,
           hazard: Optional[int] = None, age_ms: int = 0) -> bytes:
    """Pack an honest datagram: each present value a finite number inside binary32 (an int packs as its float; a
    bool is not a number), the gear an int in -128..127, the hazard a bool or 0 or 1. None = the slot is absent."""
    bits: List[Optional[int]] = []
    for (name, _slot, _off), x in zip(F32_SLOTS, (v, a_x, steer, ctl_v)):
        if x is None:
            bits.append(None)
            continue
        if isinstance(x, bool) or not isinstance(x, (int, float)):
            raise FeedError("%s: %r is not a number" % (name, x))
        try:
            fx = float(x)
        except OverflowError as err:            # an int beyond a double is beyond a binary32 too
            raise FeedError("%s: an integer that does not fit a binary32" % name) from err
        b = f32_bits(fx)
        if not f32_is_finite_bits(b):
            raise FeedError("%s: %r is not finite (inject non-finite values with pack_bits)" % (name, x))
        bits.append(b)
    return pack_bits(seq, mono_ns, v_bits=bits[0], ax_bits=bits[1], steer_bits=bits[2], ctl_bits=bits[3], gear=gear,
                     hazard=hazard, age_ms=age_ms)


# --- the drop rules and the decode ------------------------------------------------------------------------------------

def drop_reasons(buf: bytes) -> List[str]:
    """Every drop rule these bytes break, in the order they are checked (an empty list: the datagram is accepted)."""
    if not isinstance(buf, (bytes, bytearray, memoryview)):
        raise TypeError("a datagram is bytes, not %r" % type(buf).__name__)
    b = bytes(buf)
    if len(b) != FEED_BYTES:
        return ["length"]
    out: List[str] = []
    if b[O_MAGIC:O_MAGIC + 4] != MAGIC:
        out.append("magic")
    if b[O_VERSION] != VERSION:
        out.append("version")
    flags = b[O_FLAGS]
    if flags & F_RESERVED:
        out.append("flags-reserved")
    if any(b[O_RESERVED:FEED_BYTES]):
        out.append("reserved-nonzero")
    if any(not flags & (1 << s) and any(b[lo:hi]) for s, (lo, hi) in enumerate(SLOT_SPANS)):
        out.append("absent-nonzero")
    if not flags & F_PERIODIC and struct.unpack_from("<H", b, O_AGE)[0] != 0:
        out.append("age-without-periodic")
    if any(flags & (1 << s) and not f32_is_finite_bits(struct.unpack_from("<I", b, off)[0]) for _n, s, off in F32_SLOTS):
        out.append("not-finite")
    if flags & F_HAZARD and b[O_HAZARD] > 1:
        out.append("hazard-range")
    if struct.unpack_from("<Q", b, O_SEQ)[0] == 0:
        out.append("seq-zero")
    return out


@dataclass(frozen=True)
class Feed:
    """One accepted datagram as sent: the flags, the age, the seq, the clock, each f32 slot's bits (v, a_x, steer,
    ctl_v; 0 when absent), and the gear and hazard bytes (0 when absent). The backstop is not applied here."""
    flags: int
    age_ms: int
    seq: int
    mono_ns: int
    raw: Tuple[int, int, int, int]
    gear_raw: int
    hazard_raw: int

    def present(self, slot: Any) -> bool:
        s = SLOT_NAMES.index(slot) if isinstance(slot, str) else slot
        return bool(self.flags & (1 << s))

    def bits(self, name: str) -> int:
        return self.raw[[n for n, _s, _o in F32_SLOTS].index(name)]

    def _value(self, name: str) -> Optional[float]:
        return bits_f32(self.bits(name)) if self.present(name) else None

    @property
    def v(self) -> Optional[float]:
        return self._value("v")

    @property
    def a_x(self) -> Optional[float]:
        return self._value("a_x")

    @property
    def steer(self) -> Optional[float]:
        return self._value("steer")

    @property
    def ctl_v(self) -> Optional[float]:
        return self._value("ctl_v")

    @property
    def gear(self) -> Optional[int]:
        return self.gear_raw if self.present(SLOT_GEAR) else None

    @property
    def hazard(self) -> Optional[int]:
        return self.hazard_raw if self.present(SLOT_HAZARD) else None


def decode(buf: bytes) -> Feed:
    """The datagram, or FeedDrop naming the rules it breaks."""
    reasons = drop_reasons(buf)
    b = bytes(buf)
    if reasons:
        raise FeedDrop(reasons)
    _magic, _version, flags, age, seq, mono, v, ax, st, ctl, gear, hazard = _WIRE.unpack(b)
    return Feed(flags=flags, age_ms=age, seq=seq, mono_ns=mono, raw=(v, ax, st, ctl), gear_raw=gear, hazard_raw=hazard)


# --- the display units ------------------------------------------------------------------------------------------------

def clamp_input(x: float) -> float:
    """The input clamp: x within [-IN_ABS_MAX, IN_ABS_MAX], in its own unit, before the product."""
    if x > IN_ABS_MAX:
        return IN_ABS_MAX
    if x < -IN_ABS_MAX:
        return -IN_ABS_MAX
    return x


def _mul32(x: float, k: float) -> float:
    """The binary32 product of the binary32 values x and k: exact in binary64, then rounded once to binary32."""
    return f32(x * k)


def _rint(x: float) -> int:
    """x rounded to an integer half to even, as lrintf does in the default rounding mode."""
    return round(x)


def _out(r: int, lo: int, hi: int) -> int:
    """The display clamp."""
    return lo if r < lo else hi if r > hi else r


def speed_kmh10(v: float) -> int:
    """The speed in tenths of km/h from v [m/s]: |v| x 36, never negative."""
    return _out(_rint(_mul32(abs(clamp_input(v)), 36.0)), 0, SPEED_KMH10_MAX)


def ctl_kmh10(c: float) -> int:
    """The set speed in tenths of km/h from ctl_v [m/s]: |ctl_v| x 36, never negative."""
    return _out(_rint(_mul32(abs(clamp_input(c)), 36.0)), 0, CTL_KMH10_MAX)


def ax_cms2(a: float) -> int:
    """The longitudinal acceleration in cm/s^2 from a_x [m/s^2]."""
    return _out(_rint(_mul32(clamp_input(a), 100.0)), -AX_CMS2_ABS_MAX, AX_CMS2_ABS_MAX)


def steer_d10(d: float) -> int:
    """The steering angle in tenths of a degree, positive left."""
    return _out(_rint(_mul32(clamp_input(d), 10.0)), -STEER_D10_ABS_MAX, STEER_D10_ABS_MAX)


def speed_digits(kmh10: int) -> int:
    """The speed's digits in whole km/h: (speed_kmh10 + 5) / 10 in integer arithmetic."""
    return (kmh10 + 5) // 10


@dataclass(frozen=True)
class State:
    """cl_state.h's cl_state as cl_state_from_feed writes it: per slot (b0 first) present and fresh, the values in
    integer display units (0 for an absent slot), the needle, and the mode."""
    present: Tuple[bool, ...]
    fresh: Tuple[bool, ...]
    speed_kmh10: int
    ctl_kmh10: int
    ax_cms2: int
    steer_d10: int
    gear: int
    hazard: int
    needle_kmh10: int
    mode: int


def state_from_feed(feed: Feed) -> State:
    """The accepted datagram in display units, with the receiver's backstop applied (module docstring)."""
    periodic_ok = feed.age_ms <= FEED_AGE_MAX_MS
    present = tuple(bool(feed.flags & (1 << s)) and (s == SLOT_HAZARD or periodic_ok) for s in range(len(SLOT_NAMES)))
    v, ax, st, ctl = (bits_f32(b) for b in feed.raw)
    speed = speed_kmh10(v) if present[SLOT_V] else 0
    return State(present=present, fresh=present, speed_kmh10=speed,
                 ctl_kmh10=ctl_kmh10(ctl) if present[SLOT_CTL_V] else 0,
                 ax_cms2=ax_cms2(ax) if present[SLOT_AX] else 0,
                 steer_d10=steer_d10(st) if present[SLOT_STEER] else 0,
                 gear=feed.gear_raw if present[SLOT_GEAR] else 0,
                 hazard=feed.hazard_raw if present[SLOT_HAZARD] else 0,
                 needle_kmh10=speed, mode=MODE_LIVE)


def result_line(buf: bytes) -> str:
    """What the vector file and the C driver say about these bytes (module docstring, THE VECTORS)."""
    reasons = drop_reasons(buf)
    if reasons:
        return "drop\t%d" % DROP_CODES[reasons[0]]
    f = decode(buf)
    s = state_from_feed(f)
    flags = ["%02x" % f.flags, "%d" % f.age_ms, "%016x" % f.seq, "%016x" % f.mono_ns]
    slots = ["%08x" % b for b in f.raw] + ["%d" % f.gear_raw, "%d" % f.hazard_raw]
    state = ["".join("1" if p else "0" for p in s.present), "".join("1" if p else "0" for p in s.fresh)]
    state += ["%d" % x for x in (s.speed_kmh10, s.ctl_kmh10, s.ax_cms2, s.steer_d10, s.gear, s.hazard, s.needle_kmh10,
                                 s.mode)]
    return "\t".join(["ok"] + flags + slots + state)


# --- the vectors ------------------------------------------------------------------------------------------------

CONVERSIONS = (("v", 36.0, SPEED_KMH10_MAX), ("a_x", 100.0, AX_CMS2_ABS_MAX), ("steer", 10.0, STEER_D10_ABS_MAX),
               ("ctl_v", 36.0, CTL_KMH10_MAX))
TIE_KINDS = ("exact-down", "exact-up", "double-above", "double-below")


def _tie_inputs(k: float, start: int) -> List[Tuple[str, float]]:
    """Binary32 inputs x > 0 at the ties of the binary32 product x * k, walking the products n + 1/2 from n = start:
    the first exact tie that half to even rounds down (n even) and the first it rounds up (n odd), and the first x
    whose exact product lies just above a tie that rounds down, or just below one that rounds up, while its binary32
    product is that tie: there one rounding and two (or none) differ."""
    found: Dict[str, Optional[float]] = {kind: None for kind in TIE_KINDS}
    n = start
    while any(x is None for x in found.values()):
        if n > start + 100000:
            raise FeedError("no tie of kind %s for k %r from %d" % ([k_ for k_, x in found.items() if x is None], k, start))
        t = n + 0.5
        cands = [f32(t / k)]
        lo = hi = cands[0]
        for _ in range(4):
            lo, hi = f32_next_down(lo), f32_next_up(hi)
            cands += [lo, hi]
        for x in sorted(set(cands)):
            p = x * k                           # exact in binary64
            if f32(p) != t:
                continue
            if p == t:
                kind = "exact-up" if n % 2 else "exact-down"
            elif p > t and n % 2 == 0:
                kind = "double-above"
            elif p < t and n % 2 == 1:
                kind = "double-below"
            else:
                continue
            if found[kind] is None:
                found[kind] = x
        n += 1
    return [(kind, x) for kind, x in found.items() if x is not None]


def vector_records() -> List[Tuple[str, bytes]]:
    """The vector set, in file order: honest datagrams, the backstop's bound, the edge vectors, the ties, the
    display clamps' edges, one of each malformed kind and the order cases. Each malformed record is checked to break
    the rule its name says, and only that one unless it is an order case."""
    recs: List[Tuple[str, bytes]] = []

    def tick() -> Tuple[int, int]:
        n = len(recs) + 1
        return n, n * 100_000_000

    def add(name: str, data: bytes, want: Optional[Sequence[str]] = None) -> None:
        got = drop_reasons(data)
        if want is not None and got != list(want):
            raise FeedError("vector %s breaks %r, not %r" % (name, got, list(want)))
        recs.append((name, bytes(data)))

    def honest(name: str, **kw: Any) -> None:
        add(name, encode(*tick(), **kw), want=())

    def patched(data: bytes, *edits: Tuple[int, bytes]) -> bytes:
        b = bytearray(data)
        for off, val in edits:
            b[off:off + len(val)] = val
        return bytes(b)

    # honest datagrams
    honest("empty")
    honest("parked-n", v=0.0, a_x=0.0, steer=0.0, gear=0, hazard=0, age_ms=20)
    honest("moving-d", v=13.9, a_x=0.5, steer=-3.25, ctl_v=13.89, gear=3, hazard=0, age_ms=35)
    honest("reversing-r", v=-1.5, a_x=-0.3, steer=12.0, gear=-1, hazard=0, age_ms=10)
    honest("hazard-on", v=8.0, a_x=-2.5, steer=0.0, gear=2, hazard=1, age_ms=15)
    honest("hazard-only-on", hazard=1)
    honest("hazard-only-off", hazard=0)
    honest("ctl-only", ctl_v=12.5, age_ms=60)
    honest("negative-zero", v=-0.0, a_x=-0.0, steer=-0.0, ctl_v=-0.0, age_ms=5)
    honest("gear-min", gear=-128, age_ms=1)
    honest("gear-max", gear=127, age_ms=1)
    add("seq-max", encode(U64_MAX, U64_MAX, v=1.0, age_ms=1), want=())
    add("seq-low-word-zero", encode(1 << 32, 0, v=1.0, age_ms=1), want=())
    add("seq-top-bit", encode(1 << 63, 0, v=1.0, age_ms=1), want=())
    add("seq-low-half-zero", encode(1 << 32, 1 << 32, v=1.0, age_ms=1), want=())
    add("seq-high-half-zero-low-set", encode(0xFFFFFFFF, 1, v=1.0, age_ms=1), want=())
    # the receiver's backstop: at the bound every slot is kept, above it the periodic ones are absent
    full = dict(v=10.0, a_x=0.5, steer=-2.0, ctl_v=11.0, gear=3)
    honest("age-at-bound", hazard=1, age_ms=FEED_AGE_MAX_MS, **full)
    honest("age-over-bound", hazard=1, age_ms=FEED_AGE_MAX_MS + 1, **full)
    honest("age-saturated", hazard=0, age_ms=AGE_SATURATED, **full)
    honest("age-over-bound-no-hazard", age_ms=FEED_AGE_MAX_MS + 1, **full)
    # the edge vectors: each f32 input alone
    flt_max = bits_f32(FLT_MAX_BITS)
    tiny = bits_f32(1)
    beyond = f32_next_up(IN_ABS_MAX)
    inside = f32_next_down(IN_ABS_MAX)
    edges = (("flt-max", flt_max), ("minus-flt-max", -flt_max), ("tiny", tiny), ("minus-tiny", -tiny),
             ("in-max", IN_ABS_MAX), ("minus-in-max", -IN_ABS_MAX), ("beyond-in-max", beyond),
             ("beyond-minus-in-max", -beyond), ("inside-in-max", inside), ("inside-minus-in-max", -inside))
    for slot, _k, _hi in CONVERSIONS:
        for ename, x in edges:
            honest("edge-%s-%s" % (slot, ename), age_ms=1, **{slot: x})
    # the ties of each conversion, low and near the display range's end, in both signs
    for slot, k, hi in CONVERSIONS:
        for band, start in (("low", 0), ("high", hi - 60)):
            for kind, x in _tie_inputs(k, start):
                for sign, sx in (("", x), ("-neg", -x)):
                    honest("tie-%s-%s-%s%s" % (slot, band, kind, sign), age_ms=1, **{slot: sx})
    # the display clamps' edges: products one below, at and one above each end
    for slot, k, hi in CONVERSIONS:
        for d in (-1, 0, 1):
            x = f32((hi + d) / k)
            honest("display-%s-%+d" % (slot, d), age_ms=1, **{slot: x})
            honest("display-%s-%+d-neg" % (slot, d), age_ms=1, **{slot: -x})
    # one of each malformed kind
    base = encode(*tick(), v=10.0, a_x=0.5, steer=-2.0, ctl_v=11.0, gear=3, hazard=0, age_ms=40)
    empty = encode(*tick())
    hazard_only = encode(*tick(), hazard=1)
    for n in (0, 1, 47):
        add("length-%d" % n, base[:n], want=["length"])
    add("length-49", base + bytes(1), want=["length"])
    add("length-64", base + bytes(16), want=["length"])
    for i in range(4):
        add("magic-byte-%d" % i, patched(base, (i, bytes([base[i] ^ 0x20]))), want=["magic"])
    add("magic-zero", patched(base, (0, bytes(4))), want=["magic"])
    for ver in (0, 2, 255):
        add("version-%d" % ver, patched(base, (O_VERSION, bytes([ver]))), want=["version"])
    for f in (0x40, 0x80, 0xC0):
        add("flags-%02x" % f, patched(base, (O_FLAGS, bytes([base[O_FLAGS] | f]))), want=["flags-reserved"])
    for i in range(O_RESERVED, FEED_BYTES):
        add("reserved-byte-%d" % i, patched(base, (i, b"\x01")), want=["reserved-nonzero"])
    values: Dict[str, Any] = dict(v=10.0, a_x=0.5, steer=-2.0, ctl_v=11.0, gear=3, hazard=0)
    for s, (lo, hi) in enumerate(SLOT_SPANS):
        name = SLOT_NAMES[s]
        without = encode(*tick(), age_ms=40, **{k_: x for k_, x in values.items() if k_ != name})
        for i in range(lo, hi):
            val = b"\x80" if i == hi - 1 and hi - lo == 4 else b"\x01"      # an f32 slot's sign byte: -0.0
            add("absent-%s-byte-%d" % (name, i), patched(without, (i, val)), want=["absent-nonzero"])
    add("age-alone", patched(empty, (O_AGE, b"\x01\x00")), want=["age-without-periodic"])
    add("age-with-hazard-only", patched(hazard_only, (O_AGE, b"\xff\xff")), want=["age-without-periodic"])
    add("age-high-byte-alone", patched(empty, (O_AGE, b"\x00\x01")), want=["age-without-periodic"])
    add("age-high-byte-with-hazard-only", patched(hazard_only, (O_AGE, b"\x00\x01")), want=["age-without-periodic"])
    for name, _s, off in F32_SLOTS:
        for bits in (0x7F800000, 0xFF800000, 0x7FC00000, 0x7F800001, 0xFFFFFFFF):
            add("not-finite-%s-%08x" % (name, bits), patched(base, (off, struct.pack("<I", bits))), want=["not-finite"])
    for h in (2, 0x80, 0xFF):
        add("hazard-%d" % h, patched(base, (O_HAZARD, bytes([h]))), want=["hazard-range"])
    add("seq-zero", patched(base, (O_SEQ, bytes(8))), want=["seq-zero"])
    add("seq-zero-empty", patched(empty, (O_SEQ, bytes(8))), want=["seq-zero"])
    # the order of the rules where several apply
    hazard_off = encode(*tick(), hazard=0)
    no_v = encode(*tick(), a_x=0.5, age_ms=1)
    inf = struct.pack("<I", 0x7F800000)
    add("order-magic-version", patched(base, (0, b"X"), (O_VERSION, b"\x02")), want=["magic", "version"])
    add("order-magic-seq", patched(base, (0, b"X"), (O_SEQ, bytes(8))), want=["magic", "seq-zero"])
    add("order-version-flags", patched(base, (O_VERSION, b"\x02"), (O_FLAGS, b"\x7f")), want=["version", "flags-reserved"])
    add("order-flags-reserved", patched(base, (O_FLAGS, b"\x7f"), (O_RESERVED, b"\x01")),
        want=["flags-reserved", "reserved-nonzero"])
    add("order-reserved-absent", patched(empty, (O_RESERVED, b"\x01"), (O_V, b"\x01")),
        want=["reserved-nonzero", "absent-nonzero"])
    add("order-absent-age", patched(empty, (O_V, b"\x01"), (O_AGE, b"\x01")), want=["absent-nonzero", "age-without-periodic"])
    add("order-absent-finite", patched(no_v, (O_V, b"\x01"), (O_AX, inf)), want=["absent-nonzero", "not-finite"])
    add("order-age-hazard", patched(hazard_off, (O_HAZARD, b"\x02"), (O_AGE, b"\x01")),
        want=["age-without-periodic", "hazard-range"])
    add("order-finite-hazard", patched(base, (O_HAZARD, b"\x02"), (O_V, inf)), want=["not-finite", "hazard-range"])
    add("order-hazard-seq", patched(base, (O_HAZARD, b"\x02"), (O_SEQ, bytes(8))), want=["hazard-range", "seq-zero"])
    return recs


def vectors_text() -> str:
    """The vector file's text (module docstring, THE VECTORS)."""
    recs = vector_records()
    names = [n for n, _d in recs]
    if len(set(names)) != len(names):
        raise FeedError("two vectors share a name")
    lines = [FORMAT, "codes\t" + ",".join("%d=%s" % (c, n) for n, c in DROP_CODES.items()), "fields\t" + FIELDS,
             "records\t%d" % len(recs)]
    lines += ["%s\t%s\t%s" % (n, d.hex(), result_line(d)) for n, d in recs]
    return "\n".join(lines) + "\n"


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) == 2 and args[0] == "vectors":
        text = vectors_text()
        with open(args[1], "w", encoding="ascii", newline="\n") as f:
            f.write(text)
        return 0
    if len(args) == 2 and args[0] == "check":
        with open(args[1], "rb") as f:
            current = f.read() == vectors_text().encode("ascii")
        print("vectors %s: %s" % ("current" if current else "STALE", args[1]))
        return 0 if current else 1
    sys.stderr.write("usage: clfeed.py vectors OUT | check FILE\n")
    return 2


if __name__ == "__main__":
    sys.exit(main())
