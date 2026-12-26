"""clfeed.py -- the cluster feed v1 and v2: encode, decode, the drop rules and the display-unit reference (sdv/cluster).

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
    16..23   u64 the feeder's CLOCK_MONOTONIC [ns], by which a receiver tells one run of the feeder from another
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

THE ORDER RULE (`order`; cl_step.c's cl_order, whose header says it in full) is a receiver's, not the codec's: what a
datagram is after the last accepted one, by the two's seq and mono_ns and the time between them on the receiver's own clock.
`Run` is the rule for a feed that is running (cl_run_take): it follows one sender's run and holds a new one back until it
has lasted.

THE DISPLAY UNITS (`state_from_feed`; cl_feed.c's cl_state_from_feed). The receiver's backstop first: in a datagram whose
age exceeds FEED_AGE_MAX_MS every periodic slot is taken as absent, and the hazard is kept. Then each present f32 input
is clamped to [-IN_ABS_MAX, IN_ABS_MAX], multiplied once in binary32, rounded once half to even (lrintf in its default
mode) and clamped to its display range: speed_kmh10 = |v| x 36 and ctl_kmh10 = |ctl_v| x 36 in [0, SPEED_KMH10_MAX] and
[0, CTL_KMH10_MAX], ax_cms2 = a_x x 100 within +-AX_CMS2_ABS_MAX, steer_d10 = steer x 10 within +-STEER_D10_ABS_MAX.
The speed is rounded up instead, so that no display shows less than was received (UN R39, 5.4): a binary32 stands for every
number that rounds to it, so the binary32 next below |v|, toward zero, times 36 in exact arithmetic, goes up to the next
whole tenth, and `speed_digits` goes up again to the next whole km/h, which together is one rounding up.
Here the binary32 product is the two binary32 values' product in binary64, which is exact (two 24-bit significands make
at most 48 bits), rounded once to binary32; the clamp keeps it inside binary32's range. The state is the datagram's as
just accepted: each present slot fresh, the needle settled at the speed, the mode live, and an absent slot's value 0.

THE VECTORS. `python3 -B clfeed.py vectors OUT` writes the vector file (`vectors_text`); `python3 -B clfeed.py check
FILE` compares one with it (exit 0 current, 1 stale). ASCII, LF, fields separated by one tab: `clfeed-vectors 1`, then
`codes`, `fields` and `records N`, then N records `NAME HEX RESULT`. HEX is the datagram (any length, the length rule
needs others); RESULT is `result_line`'s text, `drop CODE` or `ok` with the decoded fields (flags, age, seq, mono_ns, the
four f32 slots' bits, gear, hazard) and the display state (present and fresh as one digit per slot, b0 first, then the
eight integers), integers in decimal and bits in lowercase hex.

THE FEED V2 (QCF2), 96 bytes, beside v1 on the same port (the layout and the thirteen drop rules are in cl_feed.h; here
_WIRE2 and DROP2_CODES). It carries v1's six slots and the extension family: a_y [m/s^2, positive left], the odometer, the
trip and the range [m], the outside temperature [degrees C], the engagement (0 manual, 1 engaged, 2 ending), the takeover
level (0..2) and the takeover time left [ms]. `encode2`, `pack_bits2`, `drop_reasons2`, `decode2`, `state_from_feed2`,
`result_line2` and `vectors2_text` are v1's functions for it; the command line's `vectors2 OUT` and `check2 FILE` write and
compare tests/fixtures/cluster/qcf2-vectors.txt. The age and the backstop cover the fast slots only (F2_FAST): the odometer,
the trip, the range and the temperature may be written far less often than the feed is sent, and their age must not blank
the speed. The new display units: ay_cms2 = a_y x 100 and temp_c = the temperature, converted as v1's f32 inputs are; odo_km,
trip_hm (hundreds of metres), range_km and takeover_s by integer division, truncated; each clamped to its display range.
`encode2` takes an engaged state with no takeover level as given: filling the level is the producer's rule (feed.py).

Standard library only; nothing here imports another sdv package. Its numbers are the specification's and sdv/cluster's
design values; it holds test inputs, no result.
"""
from __future__ import annotations

import math
import struct
import sys
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

MAGIC = b"QCF1"
VERSION = 1
FEED_BYTES = 48
PORT = 7190                     # the receiver's UDP port
AGE_SATURATED = 0xFFFF
FEED_AGE_MAX_MS = 500           # design value: the feeder's age bound, and the receiver's backstop above it
RESTART_MS = 1000               # design values: cl_step.h's CL_RESTART_MS and CL_SEND_MS (the senders' tick)
SEND_MS = 100
TAKEOVER_MS, PROVE_MS, AHEAD_MS = 250, 50, 200                    # CL_TAKEOVER_MS, CL_PROVE_MS, CL_AHEAD_MS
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

ORDER_NEXT, ORDER_RESTART, ORDER_DROP, ORDER_HELD = 0, 1, 2, 3    # cl_step.h's CL_ORDER_*; `order` gives the first three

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

# --- the feed v2 ------------------------------------------------------------------------------------------------------

MAGIC2 = b"QCF2"
VERSION2 = 2
FEED2_BYTES = 96
AY_CMS2_ABS_MAX = 2000          # design values set here: the extension family's display ranges
ODO_KM_MAX = 999_999
TRIP_HM_MAX = 99_999
RANGE_KM_MAX = 9_999
TEMP_C_ABS_MAX = 99
TAKEOVER_S_MAX = 60
ENGAGE_MANUAL, ENGAGE_ENGAGED, ENGAGE_ENDING = 0, 1, 2
TAKEOVER_LEVEL_MAX = 2
U32_MAX = (1 << 32) - 1

# Extension slot i is flag bit 6 + i (cl_state.h's CL_XSLOT_*).
XSLOT_NAMES = ("a_y", "odo_m", "trip_m", "range_m", "temp", "engage", "takeover", "takeover_left_ms")
SLOT2_NAMES = SLOT_NAMES + XSLOT_NAMES
SLOT2_SPANS: Dict[str, Tuple[int, int]] = {
    "v": (24, 28), "a_x": (28, 32), "steer": (32, 36), "gear": (64, 65), "hazard": (65, 66), "ctl_v": (36, 40),
    "a_y": (40, 44), "odo_m": (48, 52), "trip_m": (52, 56), "range_m": (56, 60), "temp": (44, 48), "engage": (66, 67),
    "takeover": (67, 68), "takeover_left_ms": (62, 64)}
F2 = {name: 1 << i for i, name in enumerate(SLOT2_NAMES)}
F2_RESERVED = 0xC000
SLOW_SLOTS = ("odo_m", "trip_m", "range_m", "temp")
F2_FAST = sum(bit for name, bit in F2.items() if name != "hazard" and name not in SLOW_SLOTS)
F32_SLOTS2 = ("v", "a_x", "steer", "ctl_v", "a_y", "temp")       # in the datagram's order
O2_SPARE, O2_FLAGS, O2_AGE, O2_RESERVED = 5, 6, 60, 68

# v2's drop rules in the order they are checked: v1's ten for this layout, then the extension family's.
DROP2_CODES: Dict[str, int] = {
    "length": 1,
    "magic": 2,
    "version": 3,
    "flags-reserved": 4,
    "reserved-nonzero": 5,
    "absent-nonzero": 6,
    "age-without-fast": 7,
    "not-finite": 8,
    "hazard-range": 9,
    "seq-zero": 10,
    "engage-range": 11,
    "takeover-range": 12,
    "left-without-level": 13,
}

# magic, version, zero, flags, seq, mono_ns, the six f32 slots as raw bits (F32_SLOTS2), odometer, trip, range, age,
# takeover time left, gear, hazard, engagement, takeover level, zero.
_WIRE2 = struct.Struct("<4sBxHQQ6I3IHHbBBB28x")
assert _WIRE2.size == FEED2_BYTES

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

    def __init__(self, reasons: Sequence[str], codes: Dict[str, int] = DROP_CODES) -> None:
        self.reasons = list(reasons)
        self.reason = self.reasons[0]
        self.code = codes[self.reason]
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


def _number_bits(name: str, x: Any) -> int:
    """The binary32 bits of a present value: a finite number inside binary32, or FeedError."""
    if isinstance(x, bool) or not isinstance(x, (int, float)):
        raise FeedError("%s: %r is not a number" % (name, x))
    try:
        fx = float(x)
    except OverflowError as err:            # an int beyond a double is beyond a binary32 too
        raise FeedError("%s: an integer that does not fit a binary32" % name) from err
    b = f32_bits(fx)
    if not f32_is_finite_bits(b):
        raise FeedError("%s: %r is not finite (inject non-finite values with pack_bits)" % (name, x))
    return b


def encode(seq: int, mono_ns: int, v: Optional[float] = None, a_x: Optional[float] = None,
           steer: Optional[float] = None, ctl_v: Optional[float] = None, gear: Optional[int] = None,
           hazard: Optional[int] = None, age_ms: int = 0) -> bytes:
    """Pack an honest datagram: each present value a finite number inside binary32 (an int packs as its float; a
    bool is not a number), the gear an int in -128..127, the hazard a bool or 0 or 1. None = the slot is absent."""
    bits = [None if x is None else _number_bits(name, x)
            for (name, _slot, _off), x in zip(F32_SLOTS, (v, a_x, steer, ctl_v))]
    return pack_bits(seq, mono_ns, v_bits=bits[0], ax_bits=bits[1], steer_bits=bits[2], ctl_bits=bits[3], gear=gear,
                     hazard=hazard, age_ms=age_ms)


def pack_bits2(seq: int, mono_ns: int, age_ms: int = 0, **slots: Optional[int]) -> bytes:
    """Pack a v2 datagram from raw parts, by SLOT2_NAMES: each f32 slot (F32_SLOTS2) as its exact binary32 bits, the others
    as their value (None, or not named, = absent). It refuses what no rule lets a field hold, as pack_bits does: an age with
    no fast slot present and a takeover time left with no takeover level among them."""
    _check_int("seq", seq, 1, U64_MAX)
    _check_int("mono_ns", mono_ns, 0, U64_MAX)
    _check_int("age_ms", age_ms, 0, AGE_SATURATED)
    hazard = slots.get("hazard")
    if isinstance(hazard, bool):
        slots["hazard"] = int(hazard)
    limits = {"gear": (-128, 127), "hazard": (0, 1), "engage": (0, ENGAGE_ENDING), "takeover": (0, TAKEOVER_LEVEL_MAX),
              "takeover_left_ms": (0, 0xFFFF)}
    flags = 0
    raw = dict.fromkeys(SLOT2_NAMES, 0)
    for name, x in slots.items():
        if name not in F2:
            raise FeedError("%s is no slot" % name)
        if x is not None:
            lo, hi = limits.get(name, (0, U32_MAX))
            _check_int(name, x, lo, hi)
            raw[name] = x
            flags |= F2[name]
    if not flags & F2_FAST and age_ms != 0:
        raise FeedError("age %d ms with no fast value present (the age of none is 0)" % age_ms)
    if flags & F2["takeover_left_ms"] and not flags & F2["takeover"]:
        raise FeedError("a takeover time left with no takeover level")
    return _WIRE2.pack(MAGIC2, VERSION2, flags, seq, mono_ns, *(raw[n] for n in F32_SLOTS2), raw["odo_m"], raw["trip_m"],
                       raw["range_m"], age_ms, raw["takeover_left_ms"], raw["gear"], raw["hazard"], raw["engage"], raw["takeover"])


def encode2(seq: int, mono_ns: int, age_ms: int = 0, **slots: Any) -> bytes:
    """Pack an honest v2 datagram from values by SLOT2_NAMES, as encode does: an f32 slot a finite number inside binary32,
    every other an int in its field's range (the hazard also a bool). None, or not named, = the slot is absent."""
    return pack_bits2(seq, mono_ns, age_ms,
                      **{n: _number_bits(n, x) if n in F32_SLOTS2 and x is not None else x for n, x in slots.items()})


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


def drop_reasons2(buf: bytes) -> List[str]:
    """Every v2 drop rule these bytes break, in the order they are checked (an empty list: the datagram is accepted)."""
    if not isinstance(buf, (bytes, bytearray, memoryview)):
        raise TypeError("a datagram is bytes, not %r" % type(buf).__name__)
    b = bytes(buf)
    if len(b) != FEED2_BYTES:
        return ["length"]
    flags = struct.unpack_from("<H", b, O2_FLAGS)[0]

    def at(name: str) -> bytes:
        lo, hi = SLOT2_SPANS[name]
        return b[lo:hi]

    broken = {
        "magic": b[O_MAGIC:O_MAGIC + 4] != MAGIC2,
        "version": b[O_VERSION] != VERSION2,
        "flags-reserved": bool(flags & F2_RESERVED),
        "reserved-nonzero": b[O2_SPARE] != 0 or any(b[O2_RESERVED:]),
        "absent-nonzero": any(not flags & F2[n] and any(at(n)) for n in SLOT2_NAMES),
        "age-without-fast": not flags & F2_FAST and any(b[O2_AGE:O2_AGE + 2]),
        "not-finite": any(flags & F2[n] and not f32_is_finite_bits(struct.unpack("<I", at(n))[0]) for n in F32_SLOTS2),
        "hazard-range": bool(flags & F2["hazard"]) and at("hazard")[0] > 1,
        "seq-zero": not any(b[O_SEQ:O_SEQ + 8]),
        "engage-range": bool(flags & F2["engage"]) and at("engage")[0] > ENGAGE_ENDING,
        "takeover-range": bool(flags & F2["takeover"]) and at("takeover")[0] > TAKEOVER_LEVEL_MAX,
        "left-without-level": bool(flags & F2["takeover_left_ms"]) and not flags & F2["takeover"],
    }
    return [name for name in DROP2_CODES if broken.get(name)]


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


# --- the order rule ---------------------------------------------------------------------------------------------------

def order(last_seq: int, last_mono_ns: int, waited_ms: int, seq: int, mono_ns: int) -> int:
    """What the datagram with seq and mono_ns is, waited_ms on the receiver's clock after the last accepted one:
    ORDER_NEXT, the run's next; ORDER_RESTART, another run's, taken in its place; or ORDER_DROP."""
    if waited_ms >= RESTART_MS:
        return ORDER_RESTART if seq <= last_seq or mono_ns < last_mono_ns else ORDER_NEXT
    on_ms = (mono_ns - last_mono_ns) // 1_000_000
    if on_ms < 0 or on_ms > waited_ms + RESTART_MS:
        return ORDER_DROP
    if seq <= last_seq:
        return ORDER_RESTART if mono_ns > last_mono_ns and waited_ms >= TAKEOVER_MS else ORDER_DROP
    return ORDER_DROP if seq - last_seq > on_ms // SEND_MS + 2 else ORDER_NEXT


Point = Tuple[int, int, int]                                       # when a datagram came [ms], its seq, its mono_ns


def _ahead(at: Point, now_ms: int, mono_ns: int) -> bool:
    return (mono_ns - at[2]) // 1_000_000 - (now_ms - at[0]) > AHEAD_MS


class Run:
    """cl_step.h's cl_run: the run that is followed and the one that is being proved, each its sender, the datagram that came
    soonest after its sending, and its last one."""

    def __init__(self) -> None:
        self.now: Optional[Tuple[Any, Point, Point]] = None
        self.next: Optional[Tuple[Any, Point, Point]] = None
        self.before: Optional[Tuple[Any, Point, int]] = None       # whose place another sender's took: its last, that one's mono_ns

    def take(self, now_ms: int, sender: Any, seq: int, mono_ns: int) -> int:
        """What the datagram that came at now_ms from `sender` is: one of ORDER_*."""
        at = (now_ms, seq, mono_ns)
        if self.now is None or now_ms - self.now[2][0] >= RESTART_MS:
            return self._prove(sender, at)
        who, first, last = self.now
        waited = now_ms - last[0]
        got = order(last[1], last[2], waited, seq, mono_ns)
        if self._goes_on_before(sender, at) and not _ahead(first, now_ms, mono_ns):
            self.before = None
        elif got == ORDER_DROP or (sender != who and waited < TAKEOVER_MS) or _ahead(first, now_ms, mono_ns):
            return ORDER_DROP
        elif sender != who:
            self.before = (who, last, mono_ns)
        if (mono_ns - first[2]) // 1_000_000 > now_ms - first[0]:
            first = at
        self.now, self.next = (sender, first, at), None
        return got if sender == who else ORDER_RESTART

    def _goes_on_before(self, sender: Any, at: Point) -> bool:
        if self.before is None:
            return False
        (who, last, taken_ns), (now_ms, seq, mono_ns) = self.before, at
        waited = now_ms - last[0]
        return (sender == who and mono_ns > taken_ns and waited < RESTART_MS
                and order(last[1], last[2], waited, seq, mono_ns) == ORDER_NEXT)

    def _prove(self, sender: Any, at: Point) -> int:
        now_ms, seq, mono_ns = at
        if self.next is not None:
            who, first, last = self.next
            waited = now_ms - last[0]
            if (sender == who and waited < RESTART_MS and order(last[1], last[2], waited, seq, mono_ns) == ORDER_NEXT
                    and not _ahead(first, now_ms, mono_ns)):
                if now_ms - first[0] < PROVE_MS:
                    self.next = (who, first, at)
                    return ORDER_HELD
                old, self.now, self.next, self.before = self.now, (who, first, at), None, None
                return ORDER_RESTART if old and (old[0] != sender or seq <= old[2][1] or mono_ns < old[2][2]) else ORDER_NEXT
            if waited < TAKEOVER_MS and (mono_ns <= last[2] if sender == who else self.now is None or sender != self.now[0]):
                return ORDER_HELD
        self.next = (sender, at, at)
        return ORDER_HELD


@dataclass(frozen=True)
class Feed2:
    """One accepted v2 datagram as sent: `raw` has each slot's field by SLOT2_NAMES, an f32 slot as its bits, an absent
    slot as 0. The backstop is not applied here."""
    flags: int
    age_ms: int
    seq: int
    mono_ns: int
    raw: Dict[str, int]

    def value(self, name: str) -> Any:
        """The slot's value as sent (None: absent)."""
        if not self.flags & F2[name]:
            return None
        return bits_f32(self.raw[name]) if name in F32_SLOTS2 else self.raw[name]


def decode2(buf: bytes) -> Feed2:
    """The v2 datagram, or FeedDrop naming the rules it breaks."""
    reasons = drop_reasons2(buf)
    if reasons:
        raise FeedDrop(reasons, DROP2_CODES)
    _magic, _version, flags, seq, mono, *rest = _WIRE2.unpack(bytes(buf))
    age = rest.pop(len(F32_SLOTS2) + 3)
    names = F32_SLOTS2 + ("odo_m", "trip_m", "range_m", "takeover_left_ms", "gear", "hazard", "engage", "takeover")
    return Feed2(flags=flags, age_ms=age, seq=seq, mono_ns=mono, raw=dict(zip(names, rest)))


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
    """The speed in tenths of km/h from v [m/s]: |v| x 36 rounded up (module docstring), never negative."""
    a = abs(clamp_input(v))
    return _out(math.ceil(f32_next_down(a) * 36.0) if a else 0, 0, SPEED_KMH10_MAX)


def ctl_kmh10(c: float) -> int:
    """The set speed in tenths of km/h from ctl_v [m/s]: |ctl_v| x 36, never negative."""
    return _out(_rint(_mul32(abs(clamp_input(c)), 36.0)), 0, CTL_KMH10_MAX)


def ax_cms2(a: float) -> int:
    """The longitudinal acceleration in cm/s^2 from a_x [m/s^2]."""
    return _out(_rint(_mul32(clamp_input(a), 100.0)), -AX_CMS2_ABS_MAX, AX_CMS2_ABS_MAX)


def steer_d10(d: float) -> int:
    """The steering angle in tenths of a degree, positive left."""
    return _out(_rint(_mul32(clamp_input(d), 10.0)), -STEER_D10_ABS_MAX, STEER_D10_ABS_MAX)


def ay_cms2(a: float) -> int:
    """The lateral acceleration in cm/s^2 from a_y [m/s^2], positive left."""
    return _out(_rint(_mul32(clamp_input(a), 100.0)), -AY_CMS2_ABS_MAX, AY_CMS2_ABS_MAX)


def temp_c(t: float) -> int:
    """The outside temperature in whole degrees C."""
    return _out(_rint(clamp_input(t)), -TEMP_C_ABS_MAX, TEMP_C_ABS_MAX)


def speed_digits(kmh10: int) -> int:
    """The speed's digits in whole km/h: (speed_kmh10 + 9) / 10 in integer arithmetic, rounded up."""
    return (kmh10 + 9) // 10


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


@dataclass(frozen=True)
class State2(State):
    """cl_state with the extension family, as cl_state_from_feed2 writes it: xpresent and xfresh by XSLOT_NAMES."""
    xpresent: Tuple[bool, ...]
    xfresh: Tuple[bool, ...]
    ay_cms2: int
    odo_km: int
    trip_hm: int
    range_km: int
    temp_c: int
    engage: int
    takeover: int
    takeover_s: int


def state_from_feed2(feed: Feed2) -> State2:
    """The accepted v2 datagram in display units, the backstop applied to the fast slots (module docstring)."""
    flags = feed.flags if feed.age_ms <= FEED_AGE_MAX_MS else feed.flags & ~F2_FAST
    raw = feed.raw
    base = state_from_feed(Feed(flags=feed.flags & 0x3F, age_ms=feed.age_ms, seq=feed.seq, mono_ns=feed.mono_ns,
                                raw=(raw["v"], raw["a_x"], raw["steer"], raw["ctl_v"]), gear_raw=raw["gear"],
                                hazard_raw=raw["hazard"]))
    present = tuple(bool(flags & F2[n]) for n in XSLOT_NAMES)
    x = {n: raw[n] if p else 0 for n, p in zip(XSLOT_NAMES, present)}
    return State2(**vars(base), xpresent=present, xfresh=present, ay_cms2=ay_cms2(bits_f32(x["a_y"])),
                  odo_km=min(x["odo_m"] // 1000, ODO_KM_MAX), trip_hm=min(x["trip_m"] // 100, TRIP_HM_MAX),
                  range_km=min(x["range_m"] // 1000, RANGE_KM_MAX), temp_c=temp_c(bits_f32(x["temp"])), engage=x["engage"],
                  takeover=x["takeover"], takeover_s=min(x["takeover_left_ms"] // 1000, TAKEOVER_S_MAX))


def _digits(bits: Sequence[bool]) -> str:
    return "".join("1" if b else "0" for b in bits)


def result_line2(buf: bytes) -> str:
    """result_line for v2: `drop CODE`, or `ok` with the fields FIELDS2 names."""
    reasons = drop_reasons2(buf)
    if reasons:
        return "drop\t%d" % DROP2_CODES[reasons[0]]
    f = decode2(buf)
    s = state_from_feed2(f)
    out = ["ok", "%04x" % f.flags, "%d" % f.age_ms, "%016x" % f.seq, "%016x" % f.mono_ns]
    out += ["%08x" % f.raw[n] for n in F32_SLOTS2]
    out += ["%d" % f.raw[n] for n in ("odo_m", "trip_m", "range_m", "takeover_left_ms", "gear", "hazard", "engage", "takeover")]
    out += [_digits(s.present), _digits(s.fresh)]
    out += ["%d" % x for x in (s.speed_kmh10, s.ctl_kmh10, s.ax_cms2, s.steer_d10, s.gear, s.hazard, s.needle_kmh10, s.mode)]
    out += [_digits(s.xpresent), _digits(s.xfresh)]
    out += ["%d" % x for x in (s.ay_cms2, s.odo_km, s.trip_hm, s.range_km, s.temp_c, s.engage, s.takeover, s.takeover_s)]
    return "\t".join(out)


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


def _text(recs: Sequence[Tuple[str, bytes]], form: str, codes: Dict[str, int], fields: str, line: Callable[[bytes], str]) -> str:
    names = [n for n, _d in recs]
    if len(set(names)) != len(names):
        raise FeedError("two vectors share a name")
    lines = [form, "codes\t" + ",".join("%d=%s" % (c, n) for n, c in codes.items()), "fields\t" + fields, "records\t%d" % len(recs)]
    lines += ["%s\t%s\t%s" % (n, d.hex(), line(d)) for n, d in recs]
    return "\n".join(lines) + "\n"


def vectors_text() -> str:
    """The vector file's text (module docstring, THE VECTORS)."""
    return _text(vector_records(), FORMAT, DROP_CODES, FIELDS, result_line)


FORMAT2 = "clfeed-vectors\t2"
FIELDS2 = ("ok flags age_ms seq mono_ns v_bits a_x_bits steer_bits ctl_v_bits a_y_bits temp_bits odo_m trip_m range_m takeover_left_ms"
           " gear hazard engage takeover | present fresh speed_kmh10 ctl_kmh10 ax_cms2 steer_d10 gear hazard needle_kmh10 mode"
           " xpresent xfresh ay_cms2 odo_km trip_hm range_km temp_c engage takeover takeover_s")


def vector2_records() -> List[Tuple[str, bytes]]:
    """The v2 vector set, in file order: honest datagrams, each slot alone, the backstop's bound, the extension family's
    conversions at their edges, one of each malformed kind and the order cases. As in vector_records, each malformed record
    is checked to break the rules it is there for and no other. v1's own conversions have v1's vectors."""
    recs: List[Tuple[str, bytes]] = []

    def add(name: str, data: bytes, want: Sequence[str] = ()) -> None:
        got = drop_reasons2(data)
        if got != list(want):
            raise FeedError("vector %s breaks %r, not %r" % (name, got, list(want)))
        recs.append((name, data))

    def make(age_ms: int = 0, **kw: Any) -> bytes:
        n = len(recs) + 1
        return encode2(n, n * 100_000_000, age_ms, **kw)

    def patched(data: bytes, *edits: Tuple[int, bytes]) -> bytes:
        b = bytearray(data)
        for off, val in edits:
            b[off:off + len(val)] = val
        return bytes(b)

    full: Dict[str, Any] = dict(v=10.0, a_x=0.5, steer=-2.0, gear=3, hazard=1, ctl_v=11.0, a_y=-1.25, odo_m=12_345_678, trip_m=45_678,
                                range_m=321_999, temp=-3.5, engage=1, takeover=1, takeover_left_ms=7_999)

    def without(name: str) -> Dict[str, Any]:
        gone = ("takeover", "takeover_left_ms") if name == "takeover" else (name,)
        return {k: x for k, x in full.items() if k not in gone}

    slow = {n: full[n] for n in SLOW_SLOTS + ("hazard",)}
    # honest datagrams; every byte of every field its own value, so a field read elsewhere or turned round differs
    own = dict(v=1.1, a_x=-0.3, steer=12.3, ctl_v=2.7, a_y=-4.7, temp=21.3, odo_m=0x01020304, trip_m=0x00212223,
               range_m=0x00313233, gear=-2, hazard=1, engage=2, takeover=1, takeover_left_ms=0x5152)
    add("empty", make())
    add("full", make(40, **full))
    add("bytes", encode2(0x0102030405060708, 0x1112131415161718, 0x4142, **own))
    add("bytes-fresh", encode2(0x0102030405060708, 0x1112131415161718, 0x0102, **own))
    add("slow-and-hazard", make(**slow))
    for name in SLOT2_NAMES:
        one = {name: full[name], **({"takeover": 1} if name == "takeover_left_ms" else {})}
        add("only-%s" % name.replace("_", "-"), make(1 if any(F2[n] & F2_FAST for n in one) else 0, **one))
        add("without-%s" % name.replace("_", "-"), make(40, **without(name)))
    for engage in range(ENGAGE_ENDING + 1):
        add("engaged-%d-no-level" % engage, make(1, engage=engage))
        for level in range(TAKEOVER_LEVEL_MAX + 1):
            add("engaged-%d-level-%d" % (engage, level), make(1, engage=engage, takeover=level))
    for seq in (U64_MAX, 1 << 32, 0xFFFFFFFF, 1 << 63):
        add("seq-%x" % seq, encode2(seq, seq, 1, v=1.0))
    # the receiver's backstop: above the bound the fast slots are absent, the hazard and the slow ones are kept
    for age in (0, FEED_AGE_MAX_MS - 1, FEED_AGE_MAX_MS, FEED_AGE_MAX_MS + 1, AGE_SATURATED):
        add("age-%d" % age, make(age, **full))
    # the extension family's conversions, at their edges, ties and clamps
    flt_max = bits_f32(FLT_MAX_BITS)
    floats = {
        "a_y": [0.125, 0.375, 19.99, 20.0, 20.01, 0.0, bits_f32(1), flt_max, IN_ABS_MAX, f32_next_up(IN_ABS_MAX)]
        + [x for _kind, x in _tie_inputs(100.0, 0)],
        "temp": [0.5, 1.5, 2.5, 21.4, 98.4, 98.5, 99.0, 99.5, 100.0, 0.0, bits_f32(1), flt_max, IN_ABS_MAX],
    }
    for name, xs in floats.items():
        for i, x in enumerate(xs):
            for sign, sx in (("", x), ("-neg", -x)):
                add("%s-%d%s" % (name.replace("_", "-"), i, sign), make(1 if name == "a_y" else 0, **{name: sx}))
    ints = (("odo_m", 1000, ODO_KM_MAX, U32_MAX), ("trip_m", 100, TRIP_HM_MAX, U32_MAX), ("range_m", 1000, RANGE_KM_MAX, U32_MAX),
            ("takeover_left_ms", 1000, TAKEOVER_S_MAX, 0xFFFF))
    for name, unit, top, end in ints:
        for value in (0, unit - 1, unit, top * unit - 1, top * unit, (top + 1) * unit, end):
            kw = {name: value, **({"takeover": 1} if name == "takeover_left_ms" else {})}
            add("%s-%d" % (name.replace("_", "-"), value), make(0, **kw))
    # one of each malformed kind
    base = make(40, **full)
    empty = make()
    slow_only = make(**slow)
    for n in (0, 1, FEED_BYTES, 64, 72, 95):
        add("length-%d" % n, base[:n], ["length"])
    for n in (97, 192):
        add("length-%d" % n, base + bytes(n - FEED2_BYTES), ["length"])
    add("length-v1", encode(1, 0, v=1.0), ["length"])
    for i in range(4):
        add("magic-byte-%d" % i, patched(base, (i, bytes([base[i] ^ 0x20]))), ["magic"])
    add("magic-qcf1", patched(base, (0, MAGIC)), ["magic"])
    for ver in (0, 1, 3, 255):
        add("version-%d" % ver, patched(base, (O_VERSION, bytes([ver]))), ["version"])
    for bits in (0x40, 0x80, 0xC0):
        add("flags-high-%02x" % bits, patched(base, (O2_FLAGS + 1, bytes([0x3F | bits]))), ["flags-reserved"])
    for i in [O2_SPARE] + list(range(O2_RESERVED, FEED2_BYTES)):
        add("reserved-byte-%d" % i, patched(base, (i, b"\x01")), ["reserved-nonzero"])
    for name in SLOT2_NAMES:
        lo, hi = SLOT2_SPANS[name]
        data = make(40, **without(name))
        for i in range(lo, hi):
            val = b"\x80" if name in F32_SLOTS2 and i == hi - 1 else b"\x01"           # an f32 slot's sign byte: -0.0
            add("absent-%s-byte-%d" % (name.replace("_", "-"), i), patched(data, (i, val)), ["absent-nonzero"])
    for name, data in (("empty", empty), ("slow", slow_only)):
        add("age-alone-%s" % name, patched(data, (O2_AGE, b"\x01")), ["age-without-fast"])
        add("age-high-byte-%s" % name, patched(data, (O2_AGE + 1, b"\x01")), ["age-without-fast"])
    for name in F32_SLOTS2:
        for bits in (0x7F800000, 0xFF800000, 0x7FC00000, 0x7F800001, 0xFFFFFFFF):
            add("not-finite-%s-%08x" % (name.replace("_", "-"), bits), patched(base, (SLOT2_SPANS[name][0], struct.pack("<I", bits))),
                ["not-finite"])
    at = {n: lo for n, (lo, _hi) in SLOT2_SPANS.items()}
    for k in (2, 0x80, 0xFF):
        add("hazard-%d" % k, patched(base, (at["hazard"], bytes([k]))), ["hazard-range"])
    add("seq-zero", patched(base, (O_SEQ, bytes(8))), ["seq-zero"])
    for k in (3, 0x80, 0xFF):
        add("engage-%d" % k, patched(base, (at["engage"], bytes([k]))), ["engage-range"])
        add("takeover-%d" % k, patched(base, (at["takeover"], bytes([k]))), ["takeover-range"])
    no_level = patched(make(40, **without("takeover")), (O2_FLAGS + 1, b"\x2f"))        # b13 set, b12 clear, its bytes 0
    add("left-without-level", no_level, ["left-without-level"])
    add("left-without-level-value", patched(no_level, (at["takeover_left_ms"], b"\x01")), ["left-without-level"])
    # the order of the rules where two apply
    inf = struct.pack("<I", 0x7F800000)
    no_ay = make(40, **without("a_y"))
    add("order-magic-version", patched(base, (0, b"X"), (O_VERSION, b"\x01")), ["magic", "version"])
    add("order-version-flags", patched(base, (O_VERSION, b"\x01"), (O2_FLAGS + 1, b"\x7f")), ["version", "flags-reserved"])
    add("order-flags-reserved", patched(base, (O2_FLAGS + 1, b"\x7f"), (O2_RESERVED, b"\x01")), ["flags-reserved", "reserved-nonzero"])
    add("order-reserved-absent", patched(no_ay, (O2_SPARE, b"\x01"), (at["a_y"], b"\x01")), ["reserved-nonzero", "absent-nonzero"])
    add("order-absent-age", patched(empty, (at["a_y"], b"\x01"), (O2_AGE, b"\x01")), ["absent-nonzero", "age-without-fast"])
    add("order-age-finite", patched(slow_only, (O2_AGE, b"\x01"), (at["temp"], inf)), ["age-without-fast", "not-finite"])
    add("order-finite-hazard", patched(base, (at["temp"], inf), (at["hazard"], b"\x02")), ["not-finite", "hazard-range"])
    add("order-hazard-seq", patched(base, (at["hazard"], b"\x02"), (O_SEQ, bytes(8))), ["hazard-range", "seq-zero"])
    add("order-seq-engage", patched(base, (O_SEQ, bytes(8)), (at["engage"], b"\x03")), ["seq-zero", "engage-range"])
    add("order-engage-takeover", patched(base, (at["engage"], b"\x03"), (at["takeover"], b"\x03")), ["engage-range", "takeover-range"])
    add("order-engage-left", patched(no_level, (at["engage"], b"\x03")), ["engage-range", "left-without-level"])
    return recs


def vectors2_text() -> str:
    """The v2 vector file's text."""
    return _text(vector2_records(), FORMAT2, DROP2_CODES, FIELDS2, result_line2)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) == 2 and args[0] in ("vectors", "vectors2"):
        text = vectors_text() if args[0] == "vectors" else vectors2_text()
        with open(args[1], "w", encoding="ascii", newline="\n") as f:
            f.write(text)
        return 0
    if len(args) == 2 and args[0] in ("check", "check2"):
        with open(args[1], "rb") as f:
            current = f.read() == (vectors_text() if args[0] == "check" else vectors2_text()).encode("ascii")
        print("vectors %s: %s" % ("current" if current else "STALE", args[1]))
        return 0 if current else 1
    sys.stderr.write("usage: clfeed.py vectors OUT | check FILE | vectors2 OUT | check2 FILE\n")
    return 2


if __name__ == "__main__":
    sys.exit(main())
