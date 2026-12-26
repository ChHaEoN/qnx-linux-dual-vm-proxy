"""Instrument cluster feed v2: the 96-byte QCF2 datagram in Python and in C, the step that takes it beside v1, and the
feeder's --feed v2 (sdv/cluster).

What is tested, and how:

- The datagram: 96 bytes, little-endian, at the offsets of a table written out here, packed here by hand (dg2) and
  not by clfeed. An absent slot is all zero bytes. encode2 gives the same bytes and refuses what no honest datagram
  carries.
- The drop rules, thirteen, each broken alone by a hand case: every length beside 96 that is tried, each byte of the
  magic, the version, b14 and b15, byte 5 and each byte of 68..95, each byte of each absent slot, an age with no fast
  slot present, each non-finite pattern in each f32 slot, a hazard other than 0 or 1, seq 0, an engagement and a takeover
  level above 2, a takeover time left without a level; and the order of the rules where two apply.
- The backstop: an age above FEED_AGE_MAX_MS takes every fast slot as absent (v1's five periodic ones, a_y, the
  engagement, the takeover level and its time left) and keeps the hazard and the slow slots (odometer, trip, range,
  temperature).
- The display units against hand cases and against a reference written here with fractions and integers.
- The vectors: tests/fixtures/cluster/qcf2-vectors.txt is what clfeed.vectors2_text() writes now, and holds each drop
  rule alone, each reserved and each absent byte, the backstop's bound and each display range's edge.
- The C: cl_feed.c and cl_step.c with a driver written here, by gcc with the design's flags and -Werror
  -Wpedantic, at -O0, at -O2 and under the sanitizers where gcc links them. It agrees with clfeed on every vector and on
  a seeded corpus; a drop leaves the caller's cl_feed2 as it was; the headers' constants are clfeed's.
- The step, on a stepped clock: which datagrams go to v2 and which to v1's path; every v1 vector taken as before, with
  the extension family absent; a v2 drop counted by rule in drops2, never in drops, with a return value inside the
  callers' name tables; one seq and one restart rule for both versions; each extension slot fresh until CL_STALE_MS
  after it was last present; a rejected datagram refreshing nothing; the ms since the last accepted and the last
  rejected datagram. A model written here is held to the C on a seeded corpus of mixed streams.
- The feeder: v1 stays the default, its requests and datagrams as they were (the bytes of a pack and the sha256 of
  day2-play.jsonl's stream, held here); with v2 the eleven paths, each in every generated catalogue in the unit and the
  datatype the feeder takes it in; the fast and the slow age bounds; an engaged state with no takeover level sent as level
  2 and counted; with --drive-state two paths more; the play keys; day3-play.jsonl, parsed, refused under v1, and driven through the step.

Nothing here is a result: every value is a design value of sdv/cluster, a hand case or a simulated vehicle value.

What this does NOT show: a producer of the new signals (sdv/cpp/carstate writes five of them, sdv/cpp/drivestate the
engagement and the takeover level, nothing the time left), the feeder on the Orin or against the stack's own databroker, a renderer
that draws the new slots, the QNX build, any timing, and any safety property: the cluster judges nothing.

The Python half needs only the standard library. The C half needs gcc on Linux (WSL Ubuntu-24.04 or CI's tooling job);
without it those tests skip, and under SDV_REQUIRE_GEN=1 they fail instead.
"""
import hashlib
import json
import math
import os
import random
import re
import shutil
import socket
import struct
import subprocess
import sys
import time
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
CLUSTER = REPO / "sdv" / "cluster"
VECTORS = HERE / "fixtures" / "cluster" / "qcf2-vectors.txt"
V1_VECTORS = HERE / "fixtures" / "cluster" / "feed-v1-vectors.txt"
DAY2, DAY3 = CLUSTER / "day2-play.jsonl", CLUSTER / "day3-play.jsonl"
GEN = REPO / "sdv-out" / "gen"
REQUIRE_ENV = "SDV_REQUIRE_GEN"

_saved = sys.dont_write_bytecode
sys.dont_write_bytecode = True
if str(CLUSTER) not in sys.path:
    sys.path.insert(0, str(CLUSTER))
import clfeed as cf  # noqa: E402
from cluster_runs import Runs  # noqa: E402
import feed as fd  # noqa: E402

sys.dont_write_bytecode = _saved

NS, MS = 1_000_000_000, 1_000_000
S = 1_800_000_000 * NS                    # a databroker stamp on CLOCK_REALTIME, in ns

# The wire, written out here: each slot by its flag bit, b0..b13, with its bytes.
SLOTS1 = ("v", "a_x", "steer", "gear", "hazard", "ctl_v")
XSLOTS = ("a_y", "odo_m", "trip_m", "range_m", "temp", "engage", "takeover", "takeover_left_ms")
SLOTS = SLOTS1 + XSLOTS
SPAN = {"v": (24, 28), "a_x": (28, 32), "steer": (32, 36), "ctl_v": (36, 40), "a_y": (40, 44), "temp": (44, 48),
        "odo_m": (48, 52), "trip_m": (52, 56), "range_m": (56, 60), "takeover_left_ms": (62, 64), "gear": (64, 65),
        "hazard": (65, 66), "engage": (66, 67), "takeover": (67, 68)}
FMT = {"v": "<f", "a_x": "<f", "steer": "<f", "ctl_v": "<f", "a_y": "<f", "temp": "<f", "odo_m": "<I", "trip_m": "<I",
       "range_m": "<I", "takeover_left_ms": "<H", "gear": "<b", "hazard": "<B", "engage": "<B", "takeover": "<B"}
F32 = ("v", "a_x", "steer", "ctl_v", "a_y", "temp")
FLAG = {s: 1 << i for i, s in enumerate(SLOTS)}
SLOW = ("odo_m", "trip_m", "range_m", "temp")
FAST = tuple(s for s in SLOTS if s not in SLOW and s != "hazard")
CODES = {"length": 1, "magic": 2, "version": 3, "flags-reserved": 4, "reserved-nonzero": 5, "absent-nonzero": 6,
         "age-without-fast": 7, "not-finite": 8, "hazard-range": 9, "seq-zero": 10, "engage-range": 11,
         "takeover-range": 12, "left-without-level": 13}
NONFINITE = (0x7F800000, 0xFF800000, 0x7FC00000, 0x7F800001, 0xFFFFFFFF)
FLT_MAX = struct.unpack("<f", struct.pack("<I", 0x7F7FFFFF))[0]
U32_MAX = (1 << 32) - 1
XVALUES = ("ay_cms2", "odo_km", "trip_hm", "range_km", "temp_c", "engage", "takeover", "takeover_s")
VALUES = ("speed_kmh10", "ctl_kmh10", "ax_cms2", "steer_d10", "gear", "hazard", "needle_kmh10")
STALE_MS, RESTART_MS = 500, 1000
V1_DROPS, ORDER = 12, 11                  # cl_step.h's CL_STEP_DROPS and CL_DROP_ORDER, as they were before v2
V2_DROPS = 14
DROP2 = 3                                 # what cl_feed_step returns for any v2 drop: CL_DROP_VERSION, inside the tables
NEVER = (1 << 64) - 1

FULL = dict(v=10.0, a_x=0.5, steer=-2.0, gear=3, hazard=0, ctl_v=11.0, a_y=-1.25, odo_m=12_345_678, trip_m=45_678,
            range_m=321_999, temp=-3.5, engage=1, takeover=1, takeover_left_ms=7_999)


def dg2(seq=7, mono=123456, age=40, **slots):
    """A v2 datagram packed by hand from the table above: only the slots given are present."""
    b = bytearray(96)
    flags = 0
    for name, x in slots.items():
        struct.pack_into(FMT[name], b, SPAN[name][0], x)
        flags |= FLAG[name]
    struct.pack_into("<4sBBHQQ", b, 0, b"QCF2", 2, 0, flags, seq, mono)
    struct.pack_into("<H", b, 60, age if any(s in slots for s in FAST) else 0)
    return bytes(b)


def but(*names, **over):
    """FULL without the named slots, with the given ones changed."""
    return {k: x for k, x in dict(FULL, **over).items() if k not in names}


def patch(buf, *edits):
    b = bytearray(buf)
    for off, data in edits:
        b[off:off + len(data)] = data
    return bytes(b)


# --- the reference, written here --------------------------------------------------------------------------------------

def ref_f32(x):
    """The Fraction x rounded once to binary32, ties to even (normal range only: the products here need no more)."""
    if x == 0:
        return Fraction(0)
    a, e = abs(x), 0
    while Fraction(2) ** (e + 1) <= a:
        e += 1
    while Fraction(2) ** e > a:
        e -= 1
        if e < -149:
            break
    q = max(e - 23, -149)
    r = round(a / Fraction(2) ** q) * Fraction(2) ** q
    return r if x > 0 else -r


def ref_speed(x):
    """|x| x 36 rounded up from the binary32 below it, toward zero, in exact arithmetic (UN R39, 5.4)."""
    b = struct.unpack("<I", struct.pack("<f", min(abs(x), 1000.0)))[0]
    low = struct.unpack("<f", struct.pack("<I", b - 1))[0] if b else 0.0
    return min(math.ceil(Fraction(low) * 36), 3000)


def ref_float(x, factor, bound, absolute=False):
    c = min(max(Fraction(x), Fraction(-1000)), Fraction(1000))
    r = round(ref_f32((abs(c) if absolute else c) * factor))
    return min(max(r, 0 if absolute else -bound), bound)


REF = {
    "v": ("speed_kmh10", ref_speed),
    "ctl_v": ("ctl_kmh10", lambda x: ref_float(x, 36, 3000, True)),
    "a_x": ("ax_cms2", lambda x: ref_float(x, 100, 2000)),
    "steer": ("steer_d10", lambda x: ref_float(x, 10, 900)),
    "gear": ("gear", lambda x: x),
    "hazard": ("hazard", lambda x: x),
    "a_y": ("ay_cms2", lambda x: ref_float(x, 100, 2000)),
    "odo_m": ("odo_km", lambda x: min(x // 1000, 999_999)),
    "trip_m": ("trip_hm", lambda x: min(x // 100, 99_999)),
    "range_m": ("range_km", lambda x: min(x // 1000, 9_999)),
    "temp": ("temp_c", lambda x: ref_float(x, 1, 99)),
    "engage": ("engage", lambda x: x),
    "takeover": ("takeover", lambda x: x),
    "takeover_left_ms": ("takeover_s", lambda x: min(x // 1000, 60)),
}


def ref_state(buf):
    """The display state an accepted v2 datagram gives as just accepted, from its bytes."""
    flags, age = struct.unpack_from("<H", buf, 6)[0], struct.unpack_from("<H", buf, 60)[0]
    on = {s: bool(flags & FLAG[s]) and (s not in FAST or age <= 500) for s in SLOTS}
    out = {REF[s][0]: REF[s][1](struct.unpack_from(FMT[s], buf, SPAN[s][0])[0]) if on[s] else 0 for s in SLOTS}
    out["needle_kmh10"] = out["speed_kmh10"]
    out["mode"] = 1
    out["present"] = tuple(int(on[s]) for s in SLOTS1)
    out["xpresent"] = tuple(int(on[s]) for s in XSLOTS)
    out["fresh"], out["xfresh"] = out["present"], out["xpresent"]
    return out


def py_state(buf):
    """clfeed's state of an accepted v2 datagram, as ref_state gives it."""
    s = cf.state_from_feed2(cf.decode2(buf))
    out = {k: getattr(s, k) for k in VALUES + XVALUES + ("mode",)}
    for k in ("present", "fresh", "xpresent", "xfresh"):
        out[k] = tuple(int(b) for b in getattr(s, k))
    return out


def zero_state():
    z = dict.fromkeys(VALUES + XVALUES + ("mode",), 0)
    z.update(present=(0,) * 6, fresh=(0,) * 6, xpresent=(0,) * 8, xfresh=(0,) * 8)
    return z


# ============================================================ the datagram

def test_the_constants_are_the_design_values_and_v1_s_stand():
    assert cf.MAGIC2 == b"QCF2" and cf.VERSION2 == 2 and cf.FEED2_BYTES == 96
    assert (cf.MAGIC, cf.VERSION, cf.FEED_BYTES, cf.PORT) == (b"QCF1", 1, 48, 7190)
    assert cf.XSLOT_NAMES == XSLOTS and cf.SLOT_NAMES == SLOTS1
    assert cf.F2_FAST == sum(FLAG[s] for s in FAST) and cf.F2_RESERVED == 0xC000
    assert cf.DROP2_CODES == CODES and list(cf.DROP2_CODES) == list(CODES)
    assert (cf.AY_CMS2_ABS_MAX, cf.ODO_KM_MAX, cf.TRIP_HM_MAX, cf.RANGE_KM_MAX, cf.TEMP_C_ABS_MAX, cf.TAKEOVER_S_MAX) \
        == (2000, 999_999, 99_999, 9_999, 99, 60)


def test_the_layout_is_the_table_with_every_byte_of_every_field_its_own():
    kw = dict(v=1.1, a_x=-0.3, steer=12.3, ctl_v=2.7, a_y=-4.7, temp=21.3, odo_m=0x01020304, trip_m=0x11121314,
              range_m=0x21222324, gear=-2, hazard=1, engage=2, takeover=1, takeover_left_ms=0x3132)
    d = cf.encode2(0x0102030405060708, 0x1112131415161718, age_ms=0x4142, **kw)
    assert d == dg2(0x0102030405060708, 0x1112131415161718, 0x4142, **kw)
    assert len(d) == 96 and d[:6] == b"QCF2\x02\x00" and d[6:8] == b"\xff\x3f" and d[68:] == bytes(28)
    assert d[48:60] == bytes.fromhex("040302011413121124232221") and d[60:64] == b"\x42\x41\x32\x31"
    f = cf.decode2(d)
    assert (f.seq, f.mono_ns, f.flags, f.age_ms) == (0x0102030405060708, 0x1112131415161718, 0x3FFF, 0x4142)
    for s in SLOTS:
        assert f.value(s) == struct.unpack_from(FMT[s], d, SPAN[s][0])[0], s


@pytest.mark.parametrize("slot", SLOTS)
def test_each_slot_alone_and_each_slot_absent(slot):
    kw = {slot: FULL[slot]}
    if slot == "takeover_left_ms":
        kw["takeover"] = 1
    age = 9 if any(s in FAST for s in kw) else 0
    d = cf.encode2(7, 123456, age_ms=age, **kw)
    assert d == dg2(age=age, **kw) and cf.drop_reasons2(d) == []
    f = cf.decode2(d)
    assert {s for s in SLOTS if f.value(s) is not None} == set(kw)
    gone = ("takeover", "takeover_left_ms") if slot == "takeover" else (slot,)
    d = cf.encode2(7, 123456, age_ms=40, **but(*gone))
    lo, hi = SPAN[slot]
    assert d == dg2(**but(*gone)) and d[lo:hi] == bytes(hi - lo) and cf.decode2(d).value(slot) is None


@pytest.mark.parametrize("kw", [
    dict(seq=0), dict(seq=1 << 64), dict(mono_ns=-1), dict(age_ms=0x10000), dict(gear=128), dict(hazard=2), dict(v=float("nan")),
    dict(a_y=float("inf")), dict(a_y=1e39), dict(a_y=True), dict(a_y="1"), dict(temp=float("nan")), dict(temp=10 ** 400),
    dict(odo_m=-1), dict(odo_m=1 << 32), dict(odo_m=1.0), dict(odo_m=True), dict(trip_m=1 << 32), dict(range_m=-1),
    dict(engage=3), dict(engage=-1), dict(engage=True), dict(takeover=3), dict(takeover=-1), dict(takeover=1.0),
    dict(takeover_left_ms=65536), dict(takeover_left_ms=-1), dict(takeover=None),
], ids=lambda kw: ",".join("%s=%.12r" % i for i in kw.items()))
def test_encode2_refuses_what_an_honest_datagram_cannot_carry(kw):
    args = dict(FULL, seq=7, mono_ns=1, age_ms=40)
    args.update(kw)
    with pytest.raises(cf.FeedError):
        cf.encode2(args.pop("seq"), args.pop("mono_ns"), **args)


def test_encode2_refuses_an_age_with_no_fast_slot_the_slow_ones_and_the_hazard_among_them():
    slow = {s: FULL[s] for s in SLOW + ("hazard",)}
    assert cf.encode2(1, 0, **slow) == dg2(1, 0, 0, **slow)
    with pytest.raises(cf.FeedError):
        cf.encode2(1, 0, age_ms=1, **slow)


# ============================================================ the drop rules

ALL = dg2(**FULL)
EMPTY = dg2(1, 0)
SLOW_ONLY = dg2(**{s: FULL[s] for s in SLOW + ("hazard",)})
V1 = bytes.fromhex("51434631013f2300050000000000000000863ba10100000066665e419a9999be00004441713d5e41ff01000000000000")


def _without(slot):
    """FULL with `slot` absent, and with it the time left when the level goes (the time left needs a level)."""
    return dg2(**but(*(("takeover", "takeover_left_ms") if slot == "takeover" else (slot,))))


DROP_CASES = (
    [("length-%d" % n, (ALL + bytes(200))[:n], "length") for n in (0, 1, 48, 64, 72, 95, 97, 192)] + [("v1", V1, "length")]
    + [("magic-byte-%d" % i, patch(ALL, (i, bytes([ALL[i] ^ 0x20]))), "magic") for i in range(4)]
    + [("magic-qcf1", patch(ALL, (3, b"1")), "magic")]
    + [("version-%d" % x, patch(ALL, (4, bytes([x]))), "version") for x in (0, 1, 3, 255)]
    + [("flags-%04x" % x, patch(ALL, (6, struct.pack("<H", 0x3FFF | x))), "flags-reserved") for x in (0x4000, 0x8000, 0xC000)]
    + [("reserved-byte-%d" % i, patch(ALL, (i, b"\x01")), "reserved-nonzero") for i in [5] + list(range(68, 96))]
    + [("absent-%s-byte-%d" % (s, i), patch(_without(s), (i, b"\x80" if s in F32 and i == SPAN[s][1] - 1 else b"\x01")),
        "absent-nonzero") for s in SLOTS for i in range(*SPAN[s])]
    + [("age-empty", patch(EMPTY, (60, b"\x01")), "age-without-fast"), ("age-slow", patch(SLOW_ONLY, (60, b"\x01")), "age-without-fast"),
       ("age-high-byte", patch(SLOW_ONLY, (61, b"\x01")), "age-without-fast")]
    + [("not-finite-%s-%08x" % (s, b), patch(ALL, (SPAN[s][0], struct.pack("<I", b))), "not-finite") for s in F32 for b in NONFINITE]
    + [("hazard-%d" % x, patch(ALL, (65, bytes([x]))), "hazard-range") for x in (2, 128, 255)]
    + [("seq-zero", patch(ALL, (8, bytes(8))), "seq-zero"), ("seq-zero-empty", patch(EMPTY, (8, bytes(8))), "seq-zero")]
    + [("engage-%d" % x, patch(ALL, (66, bytes([x]))), "engage-range") for x in (3, 128, 255)]
    + [("takeover-%d" % x, patch(ALL, (67, bytes([x]))), "takeover-range") for x in (3, 128, 255)]
    + [("left-alone", dg2(takeover_left_ms=1), "left-without-level"), ("left-zero-alone", dg2(takeover_left_ms=0), "left-without-level"),
       ("left-engaged", dg2(**but("takeover")), "left-without-level")]
)


@pytest.mark.parametrize("name,buf,code", DROP_CASES, ids=[c[0] for c in DROP_CASES])
def test_each_drop_rule_refuses_its_case_alone(name, buf, code):
    assert cf.drop_reasons2(buf) == [code], name
    with pytest.raises(cf.FeedDrop) as ei:
        cf.decode2(buf)
    assert ei.value.reason == code and ei.value.code == CODES[code]
    assert cf.result_line2(buf) == "drop\t%d" % CODES[code]


INF = struct.pack("<I", 0x7F800000)
ORDER_CASES = (
    (patch(ALL, (0, b"X"), (4, b"\x01")), ["magic", "version"]),
    (patch(ALL, (4, b"\x01"), (7, b"\x7f")), ["version", "flags-reserved"]),
    (patch(ALL, (7, b"\x7f"), (68, b"\x01")), ["flags-reserved", "reserved-nonzero"]),
    (patch(_without("a_y"), (5, b"\x01"), (40, b"\x01")), ["reserved-nonzero", "absent-nonzero"]),
    (patch(EMPTY, (40, b"\x01"), (60, b"\x01")), ["absent-nonzero", "age-without-fast"]),
    (patch(SLOW_ONLY, (60, b"\x01"), (44, INF)), ["age-without-fast", "not-finite"]),
    (patch(ALL, (44, INF), (65, b"\x02")), ["not-finite", "hazard-range"]),
    (patch(ALL, (65, b"\x02"), (8, bytes(8))), ["hazard-range", "seq-zero"]),
    (patch(ALL, (8, bytes(8)), (66, b"\x03")), ["seq-zero", "engage-range"]),
    (patch(ALL, (66, b"\x03\x03")), ["engage-range", "takeover-range"]),
    (patch(dg2(**but("takeover")), (66, b"\x03")), ["engage-range", "left-without-level"]),
)


def test_the_rules_are_checked_in_their_numbers_order():
    for buf, want in ORDER_CASES:
        assert cf.drop_reasons2(buf) == want
        assert cf.result_line2(buf) == "drop\t%d" % CODES[want[0]]


def test_an_engaged_datagram_with_no_level_is_accepted_and_the_level_stays_absent():
    buf = dg2(engage=1, v=10.0)
    s = py_state(buf)
    assert s["engage"] == 1 and s["xpresent"] == (0, 0, 0, 0, 0, 1, 0, 0) and s["takeover"] == 0


# ============================================================ the backstop and the display units

def test_the_backstop_takes_the_fast_slots_as_absent_and_keeps_the_hazard_and_the_slow_ones():
    at = py_state(dg2(**but(hazard=1), age=500))
    assert at["present"] == (1,) * 6 and at["xpresent"] == (1,) * 8
    for age in (501, 0xFFFF):
        buf = dg2(**but(hazard=1), age=age)
        assert cf.decode2(buf).flags == 0x3FFF, "the decode keeps the flags as sent"
        s = py_state(buf)
        assert s["present"] == (0, 0, 0, 0, 1, 0) and s["xpresent"] == (0, 1, 1, 1, 1, 0, 0, 0)
        assert (s["speed_kmh10"], s["ay_cms2"], s["engage"], s["takeover"], s["takeover_s"]) == (0,) * 5
        assert (s["odo_km"], s["trip_hm"], s["range_km"], s["temp_c"], s["hazard"]) == (12345, 456, 321, -4, 1)


HAND = [
    ("a_y", 0.125, 12), ("a_y", 0.375, 38), ("a_y", -0.125, -12), ("a_y", -0.375, -38), ("a_y", 19.99, 1999), ("a_y", 20.0, 2000),
    ("a_y", 20.01, 2000), ("a_y", -19.99, -1999), ("a_y", -20.01, -2000), ("a_y", FLT_MAX, 2000), ("a_y", -FLT_MAX, -2000), ("a_y", -0.0, 0),
    ("temp", 0.5, 0), ("temp", 1.5, 2), ("temp", 2.5, 2), ("temp", -0.5, 0), ("temp", -1.5, -2), ("temp", 21.4, 21), ("temp", 98.4, 98),
    ("temp", 99.0, 99), ("temp", 100.0, 99), ("temp", -98.4, -98), ("temp", -100.0, -99), ("temp", FLT_MAX, 99), ("temp", -FLT_MAX, -99),
    ("odo_m", 0, 0), ("odo_m", 999, 0), ("odo_m", 1000, 1), ("odo_m", 999_998_999, 999_998), ("odo_m", 999_999_000, 999_999),
    ("odo_m", 1_000_000_000, 999_999), ("odo_m", U32_MAX, 999_999),
    ("trip_m", 99, 0), ("trip_m", 100, 1), ("trip_m", 9_999_899, 99_998), ("trip_m", 9_999_900, 99_999), ("trip_m", 10_000_000, 99_999),
    ("trip_m", U32_MAX, 99_999),
    ("range_m", 999, 0), ("range_m", 1000, 1), ("range_m", 9_998_999, 9_998), ("range_m", 9_999_000, 9_999), ("range_m", 10_000_000, 9_999),
    ("range_m", U32_MAX, 9_999),
    ("takeover_left_ms", 0, 0), ("takeover_left_ms", 999, 0), ("takeover_left_ms", 1000, 1), ("takeover_left_ms", 59_999, 59),
    ("takeover_left_ms", 60_000, 60), ("takeover_left_ms", 61_000, 60), ("takeover_left_ms", 65_535, 60),
]


@pytest.mark.parametrize("slot,x,want", HAND, ids=["%s=%.9r" % (s, x) for s, x, _w in HAND])
def test_each_new_conversion_by_hand(slot, x, want):
    buf = dg2(**dict({slot: x}, **({"takeover": 1} if slot == "takeover_left_ms" else {})))
    assert py_state(buf)[REF[slot][0]] == want == ref_state(buf)[REF[slot][0]]


# ============================================================ the vectors

def read_vectors(path=VECTORS):
    lines = path.read_bytes().decode("ascii").split("\n")
    assert lines[-1] == ""
    head = dict(ln.split("\t", 1) for ln in lines[:4])
    recs = [tuple(ln.split("\t", 2)) for ln in lines[4:-1]]
    assert int(head["records"]) == len(recs)
    return head, [(n, bytes.fromhex(h), r) for n, h, r in recs]


def test_the_committed_vectors_are_what_clfeed_writes_now_and_agree_with_the_reference():
    assert VECTORS.read_bytes() == cf.vectors2_text().encode("ascii"), (
        "stale: regenerate with `python3 -B sdv/cluster/clfeed.py vectors2 tests/fixtures/cluster/qcf2-vectors.txt`")
    head, recs = read_vectors()
    assert head["clfeed-vectors"] == "2" and head["codes"] == ",".join("%d=%s" % (v, k) for k, v in CODES.items())
    assert len({n for n, _b, _r in recs}) == len(recs)
    for name, buf, result in recs:
        assert cf.result_line2(buf) == result, name
        if not cf.drop_reasons2(buf):
            assert py_state(buf) == ref_state(buf), name


def test_the_vector_cli_writes_the_committed_file_and_checks_it(tmp_path):
    cli = [sys.executable, "-B", str(CLUSTER / "clfeed.py")]
    out = tmp_path / "v.txt"
    assert subprocess.run(cli + ["vectors2", str(out)], capture_output=True, timeout=120).returncode == 0
    assert out.read_bytes() == VECTORS.read_bytes()
    r = subprocess.run(cli + ["check2", str(VECTORS)], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0 and "current" in r.stdout
    assert subprocess.run(cli + ["check2", str(V1_VECTORS)], capture_output=True, timeout=120).returncode == 1


def test_the_vectors_hold_each_rule_alone_each_zero_byte_the_bounds_and_the_order_cases():
    _h, recs = read_vectors()
    reasons = [(b, cf.drop_reasons2(b)) for _n, b, _r in recs]
    alone = {rs[0] for _b, rs in reasons if len(rs) == 1}
    assert alone == set(CODES)
    pairs = {tuple(rs[:2]) for _b, rs in reasons if len(rs) > 1}
    assert {tuple(w) for _b, w in ORDER_CASES} <= pairs
    zero = {i for b, rs in reasons if rs == ["reserved-nonzero"] for i in [5] + list(range(68, 96)) if b[i]}
    assert zero == {5} | set(range(68, 96))
    absent = {(s, i) for b, rs in reasons if rs == ["absent-nonzero"] for s in SLOTS for i in range(*SPAN[s])
              if not struct.unpack_from("<H", b, 6)[0] & FLAG[s] and b[i]}
    assert absent == {(s, i) for s in SLOTS for i in range(*SPAN[s])}
    bad = {(s, struct.unpack_from("<I", b, SPAN[s][0])[0]) for b, rs in reasons if rs == ["not-finite"] for s in F32}
    assert {(s, x) for s in F32 for x in NONFINITE} <= bad
    ok = [b for b, rs in reasons if not rs]
    assert {500, 501, 0xFFFF} <= {struct.unpack_from("<H", b, 60)[0] for b in ok}
    sent = {(s, cf.decode2(b).value(s)) for b in ok for s in XSLOTS}
    for s, x, _want in HAND:
        assert (s, struct.unpack("<f", struct.pack("<f", x))[0] if s in F32 else x) in sent, (s, x)
    assert {(s, x) for s in ("engage", "takeover") for x in (0, 1, 2)} <= sent


# ============================================================ the C

CFLAGS = ("-std=c99", "-Wall", "-Wextra", "-ffp-contract=off", "-Werror", "-Wpedantic")
SAN = ("-O1", "-fsanitize=address,undefined", "-fno-sanitize-recover=all")

# The driver, one command per stdin line and one reply line each:
#   decode HEX       cl_feed2_decode and cl_state_from_feed2, as clfeed.result_line2 writes them ("-": no byte)
#   init             cl_step_init; a snapshot
#   feed NOW HEX     cl_feed_step; a snapshot
#   tick NOW         cl_tick; a snapshot
#   consts           the headers' constants, as NAME=VALUE
# A snapshot: the call's result, the mode, present[6], fresh[6], the seven v1 values, xpresent[8], xfresh[8], the eight
# extension values, accepted, restarts, drops[], drops2[], and the ms since the last accepted and the last rejected one.
DRIVER_C = r"""
#include <fenv.h>
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "cl_feed.h"
#include "cl_state.h"
#include "cl_step.h"

static cl_step ctx;

static void flags_of(const uint8_t *p, int n, const char *sep)
{
	int i;

	for (i = 0; i < n; i++)
		printf("%s%d", i ? sep : "", (int)p[i]);
}

static void xvalues(const cl_state *s, char sep)
{
	printf("%ld%c%ld%c%ld%c%ld%c%ld%c%d%c%d%c%ld", (long)s->ay_cms2, sep, (long)s->odo_km, sep, (long)s->trip_hm, sep,
		(long)s->range_km, sep, (long)s->temp_c, sep, (int)s->engage, sep, (int)s->takeover, sep, (long)s->takeover_s);
}

static void snap(int code)
{
	const cl_state *s = &ctx.state;
	int i;

	printf("%d %d ", code, (int)s->mode);
	flags_of(s->present, CL_SLOT_COUNT, " ");
	printf(" ");
	flags_of(s->fresh, CL_SLOT_COUNT, " ");
	printf(" %ld %ld %ld %ld", (long)s->speed_kmh10, (long)s->ctl_kmh10, (long)s->ax_cms2, (long)s->steer_d10);
	printf(" %d %d %ld ", (int)s->gear, (int)s->hazard, (long)s->needle_kmh10);
	flags_of(s->xpresent, CL_XSLOT_COUNT, " ");
	printf(" ");
	flags_of(s->xfresh, CL_XSLOT_COUNT, " ");
	printf(" ");
	xvalues(s, ' ');
	printf(" %" PRIu64 " %" PRIu64, ctx.accepted, ctx.restarts);
	for (i = 0; i < CL_STEP_DROPS; i++)
		printf(" %" PRIu64, ctx.drops[i]);
	for (i = 0; i < CL_DROP2_COUNT; i++)
		printf(" %" PRIu64, ctx.drops2[i]);
	printf(" %" PRIu64 " %" PRIu64 "\n", cl_step_since_accepted(&ctx), cl_step_since_rejected(&ctx));
}

static uint32_t fbits(float f)
{
	uint32_t b;

	memcpy(&b, &f, sizeof b);
	return b;
}

static void decode(const unsigned char *buf, size_t n)
{
	cl_feed2 f, poison;
	cl_state s;
	int rc;

	memset(&f, 0xA5, sizeof f);
	memcpy(&poison, &f, sizeof f);
	rc = cl_feed2_decode(buf, n, &f);
	if (rc != CL_FEED_OK) {
		printf("%s\t%d\n", memcmp(&f, &poison, sizeof f) != 0 ? "drop-wrote" : "drop", rc);
		return;
	}
	if (f.v1.flags != (f.flags & 0x3F)) {
		printf("v1flags\n");
		return;
	}
	memset(&s, 0xA5, sizeof s);
	feclearexcept(FE_ALL_EXCEPT);
	cl_state_from_feed2(&f, &s);
	if (fetestexcept(FE_INVALID | FE_OVERFLOW)) {
		printf("fpe\n");
		return;
	}
	printf("ok\t%04x\t%u\t%016" PRIx64 "\t%016" PRIx64, (unsigned)f.flags, (unsigned)f.v1.age_ms, f.v1.seq, f.v1.mono_ns);
	printf("\t%08" PRIx32 "\t%08" PRIx32 "\t%08" PRIx32 "\t%08" PRIx32 "\t%08" PRIx32 "\t%08" PRIx32, fbits(f.v1.v),
		fbits(f.v1.a_x), fbits(f.v1.steer), fbits(f.v1.ctl_v), fbits(f.a_y), fbits(f.temp));
	printf("\t%" PRIu32 "\t%" PRIu32 "\t%" PRIu32 "\t%u\t%d\t%u\t%u\t%u\t", f.odo_m, f.trip_m, f.range_m,
		(unsigned)f.takeover_left_ms, (int)f.v1.gear, (unsigned)f.v1.hazard, (unsigned)f.engage, (unsigned)f.takeover);
	flags_of(s.present, CL_SLOT_COUNT, "");
	printf("\t");
	flags_of(s.fresh, CL_SLOT_COUNT, "");
	printf("\t%ld\t%ld\t%ld\t%ld\t%d\t%u\t%ld\t%u\t", (long)s.speed_kmh10, (long)s.ctl_kmh10, (long)s.ax_cms2,
		(long)s.steer_d10, (int)s.gear, (unsigned)s.hazard, (long)s.needle_kmh10, (unsigned)s.mode);
	flags_of(s.xpresent, CL_XSLOT_COUNT, "");
	printf("\t");
	flags_of(s.xfresh, CL_XSLOT_COUNT, "");
	printf("\t");
	xvalues(&s, '\t');
	printf("\n");
}

static size_t unhex(const char *h, unsigned char *buf)
{
	size_t n = 0;
	unsigned x;

	if (*h == '-')
		return 0;
	while (sscanf(h + 2 * n, "%2x", &x) == 1)
		buf[n++] = (unsigned char)x;
	return n;
}

#define C(name) printf(#name "=%ld ", (long)(name))

static void consts(void)
{
	printf("CL_FEED2_MAGIC=%s ", CL_FEED2_MAGIC);
	C(CL_FEED2_VERSION); C(CL_FEED2_BYTES); C(CL_XSLOT_COUNT); C(CL_SLOT_COUNT); C(CL_F2_FAST); C(CL_F2_RESERVED);
	C(CL_XSLOT_AY); C(CL_XSLOT_ODO); C(CL_XSLOT_TRIP); C(CL_XSLOT_RANGE); C(CL_XSLOT_TEMP); C(CL_XSLOT_ENGAGE);
	C(CL_XSLOT_TAKEOVER); C(CL_XSLOT_TAKEOVER_LEFT);
	C(CL_F2_AY); C(CL_F2_ODO); C(CL_F2_TRIP); C(CL_F2_RANGE); C(CL_F2_TEMP); C(CL_F2_ENGAGE); C(CL_F2_TAKEOVER);
	C(CL_F2_TAKEOVER_LEFT);
	C(CL_DROP2_LENGTH); C(CL_DROP2_MAGIC); C(CL_DROP2_VERSION); C(CL_DROP2_FLAGS); C(CL_DROP2_RESERVED);
	C(CL_DROP2_ABSENT); C(CL_DROP2_AGE); C(CL_DROP2_NONFINITE); C(CL_DROP2_HAZARD); C(CL_DROP2_SEQ_ZERO);
	C(CL_DROP2_ENGAGE); C(CL_DROP2_TAKEOVER); C(CL_DROP2_LEFT); C(CL_DROP2_COUNT);
	C(CL_AY_CMS2_ABS_MAX); C(CL_ODO_KM_MAX); C(CL_TRIP_HM_MAX); C(CL_RANGE_KM_MAX); C(CL_TEMP_C_ABS_MAX);
	C(CL_TAKEOVER_S_MAX); C(CL_ENGAGE_MANUAL); C(CL_ENGAGE_ENGAGED); C(CL_ENGAGE_ENDING); C(CL_TAKEOVER_LEVEL_MAX);
	C(CL_STEP_DROPS); C(CL_DROP_COUNT); C(CL_DROP_ORDER); C(CL_STEP_DROP2);
	printf("never=%d\n", CL_STEP_NEVER == UINT64_MAX);
}

int main(void)
{
	static char line[2048];
	unsigned char buf[1024];

	cl_step_init(&ctx);
	while (fgets(line, sizeof line, stdin)) {
		char *cmd = strtok(line, " \n"), *a = strtok(NULL, " \n"), *b = strtok(NULL, " \n");

		if (!strcmp(cmd, "decode")) {
			decode(buf, unhex(a, buf));
		} else if (!strcmp(cmd, "init")) {
			cl_step_init(&ctx);
			snap(0);
		} else if (!strcmp(cmd, "feed")) {
			size_t n = unhex(b, buf);

			snap(cl_feed_step(&ctx, strtoull(a, NULL, 10), n ? buf : NULL, n));
		} else if (!strcmp(cmd, "tick")) {
			cl_tick(&ctx, strtoull(a, NULL, 10));
			snap(0);
		} else if (!strcmp(cmd, "consts")) {
			consts();
		} else {
			return 3;
		}
	}
	return 0;
}
"""


def _missing(what):
    value = os.environ.get(REQUIRE_ENV)
    if value == "1":
        pytest.fail("%s=1 and an input of the cluster feed v2 tests is missing: %s" % (REQUIRE_ENV, what), pytrace=False)
    if value not in (None, "", "0"):
        pytest.fail("%s is %r: it is 1, or unset (a mistyped switch must not read as off)" % (REQUIRE_ENV, value), pytrace=False)
    pytest.skip(what)


def _sanitizers_run(gcc, d):
    src, exe = d / "probe.c", d / "probe"
    src.write_text("int main(void)\n{\n\treturn 0;\n}\n", encoding="ascii")
    if subprocess.run([gcc, *SAN, "-o", str(exe), str(src)], capture_output=True, timeout=300).returncode != 0:
        return False
    return subprocess.run([str(exe)], capture_output=True, timeout=60).returncode == 0


@pytest.fixture(scope="module", params=["-O0", "-O2", "san"])
def driver(request, tmp_path_factory):
    gcc = shutil.which("gcc")
    if gcc is None or not sys.platform.startswith("linux"):
        _missing("needs gcc on Linux: runs in WSL and in CI's tooling job")
    d = tmp_path_factory.mktemp("clfeed2" + request.param.strip("-"))
    opts = (request.param,)
    if request.param == "san":
        if not _sanitizers_run(gcc, d):
            pytest.skip("gcc here does not link and run -fsanitize=address,undefined")
        opts = SAN
    src, out = d / "driver.c", d / "driver"
    src.write_text(DRIVER_C, encoding="ascii")
    r = subprocess.run([gcc, *CFLAGS, *opts, "-I", str(CLUSTER), "-o", str(out), str(src), str(CLUSTER / "cl_step.c"),
                        str(CLUSTER / "cl_feed.c"), "-lm"], capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stderr
    return str(out)


def run(driver, lines):
    r = subprocess.run([driver], input="".join(ln + "\n" for ln in lines), capture_output=True, text=True, timeout=600)
    assert r.returncode == 0 and not r.stderr, (r.returncode, r.stderr)
    out = r.stdout.split("\n")
    assert out[-1] == "" and len(out) == len(lines) + 1
    return out[:-1]


def test_the_c_decoder_agrees_with_every_vector(driver):
    _h, recs = read_vectors()
    got = run(driver, ["decode %s" % (b.hex() or "-") for _n, b, _r in recs])
    bad = [(n, r, g) for (n, _b, r), g in zip(recs, got) if r != g]
    assert not bad, "%d of %d vectors differ, first: %r" % (len(bad), len(recs), bad[:3])


def rand_slots(rng):
    """Seeded slots of an honest-looking v2 datagram: each present half the time."""
    pool = (0.0, -0.0, 0.125, -0.375, 0.5, 1.5, 20.0, -20.01, 99.4, -99.6, 1000.0, -1000.1, FLT_MAX, -FLT_MAX)
    out = {}
    names = SLOW + ("hazard",) if rng.random() < 0.1 else SLOTS        # a tenth with no fast slot: the age rule
    for s in names:
        if rng.random() < 0.5:
            continue
        if s in F32:
            out[s] = rng.choice(pool) if rng.random() < 0.4 else rng.uniform(-120, 120)
        elif s in SLOW:
            out[s] = rng.choice((0, 99, 1000, 9_999_900, 999_999_999, U32_MAX, rng.getrandbits(32), rng.getrandbits(24)))
        else:
            out[s] = {"gear": rng.randrange(-128, 128), "hazard": rng.randrange(2), "engage": rng.randrange(3),
                      "takeover": rng.randrange(3), "takeover_left_ms": rng.randrange(65536)}[s]
    if "takeover" not in out and rng.random() < 0.95:
        out.pop("takeover_left_ms", None)
    return out


def rand_datagram2(rng, place=None):
    seq, mono = (rng.getrandbits(64), rng.getrandbits(64)) if place is None else place
    b = bytearray(dg2(seq, mono, rng.choice((0, 1, 40, 499, 500, 501, 0xFFFF)), **rand_slots(rng)))
    r = rng.random()
    if r < 0.12:                          # one byte anywhere; often a rule broken, sometimes another honest value
        b[rng.randrange(96)] = rng.choice((0, 1, 2, 3, 0x80, 0xFF, rng.randrange(256)))
    elif r < 0.2:                         # a field of the rules' own
        off, data = rng.choice(((4, b"\x01"), (7, b"\xff"), (8, bytes(8)), (44, INF), (40, INF), (60, b"\x07\x00"), (65, b"\x02"),
                                (66, b"\x03"), (67, b"\x03"), (0, b"QCF1")))
        b[off:off + len(data)] = data
    elif r < 0.23:
        b = b[:rng.randrange(96)]
    elif r < 0.25:
        b += bytes(rng.randrange(1, 40))
    return bytes(b)


def corpus(n=4000, seed=9602):
    rng = random.Random(seed)
    return [rand_datagram2(rng) for _ in range(n)]


def test_the_c_decoder_agrees_with_clfeed_on_a_seeded_corpus_that_reaches_every_rule(driver):
    bufs = corpus()
    assert {(cf.drop_reasons2(b) or ["ok"])[0] for b in bufs} == set(CODES) | {"ok"}
    got = run(driver, ["decode %s" % (b.hex() or "-") for b in bufs])
    bad = [(b.hex(), cf.result_line2(b), g) for b, g in zip(bufs, got) if cf.result_line2(b) != g]
    assert not bad, "%d of %d differ, first: %r" % (len(bad), len(bufs), bad[:3])
    for b in bufs:
        if not cf.drop_reasons2(b):
            assert py_state(b) == ref_state(b), b.hex()


def test_the_headers_constants_are_clfeeds_and_v1_s_counts_stand(driver):
    got = dict(w.split("=") for w in run(driver, ["consts"])[0].split())
    names = ("AY", "ODO", "TRIP", "RANGE", "TEMP", "ENGAGE", "TAKEOVER", "TAKEOVER_LEFT")
    want = {"CL_FEED2_MAGIC": "QCF2", "CL_FEED2_VERSION": 2, "CL_FEED2_BYTES": 96, "CL_XSLOT_COUNT": 8, "CL_SLOT_COUNT": 6,
            "CL_F2_FAST": cf.F2_FAST, "CL_F2_RESERVED": cf.F2_RESERVED, "CL_AY_CMS2_ABS_MAX": cf.AY_CMS2_ABS_MAX,
            "CL_ODO_KM_MAX": cf.ODO_KM_MAX, "CL_TRIP_HM_MAX": cf.TRIP_HM_MAX, "CL_RANGE_KM_MAX": cf.RANGE_KM_MAX,
            "CL_TEMP_C_ABS_MAX": cf.TEMP_C_ABS_MAX, "CL_TAKEOVER_S_MAX": cf.TAKEOVER_S_MAX, "CL_ENGAGE_MANUAL": 0,
            "CL_ENGAGE_ENGAGED": 1, "CL_ENGAGE_ENDING": 2, "CL_TAKEOVER_LEVEL_MAX": 2, "CL_STEP_DROPS": V1_DROPS, "CL_DROP_COUNT": 11,
            "CL_DROP_ORDER": ORDER, "CL_STEP_DROP2": DROP2, "CL_DROP2_COUNT": V2_DROPS, "never": 1}
    for i, (n, s) in enumerate(zip(names, XSLOTS)):
        want["CL_XSLOT_" + n] = i
        want["CL_F2_" + n] = FLAG[s]
    for i, n in enumerate(("LENGTH", "MAGIC", "VERSION", "FLAGS", "RESERVED", "ABSENT", "AGE", "NONFINITE", "HAZARD", "SEQ_ZERO",
                           "ENGAGE", "TAKEOVER", "LEFT"), 1):
        want["CL_DROP2_" + n] = i
    assert got == {k: str(v) for k, v in want.items()}


# ============================================================ the step

def feed(now, buf):
    return "feed %d %s" % (now, buf.hex() or "-")


def tick(now):
    return "tick %d" % now


def parse_snap(line):
    w = [int(x) for x in line.split()]
    it = iter(w)

    def take(n):
        return tuple(next(it) for _ in range(n))

    out = SimpleNamespace(code=next(it))
    st = {"mode": next(it), "present": take(6), "fresh": take(6)}
    st.update(zip(VALUES, take(7)))
    st.update(xpresent=take(8), xfresh=take(8))
    st.update(zip(XVALUES, take(8)))
    out.st, out.accepted, out.restarts = st, next(it), next(it)
    out.drops, out.drops2 = list(take(V1_DROPS)), list(take(V2_DROPS))
    out.since_accepted, out.since_rejected = take(2)
    assert next(it, None) is None, line
    return out


def steps(driver, events):
    return [parse_snap(ln) for ln in run(driver, ["init"] + list(events))[1:]]


def ones(n, **at):
    return [at.get("i%d" % i, 0) for i in range(n)]


def test_each_v2_drop_is_counted_by_its_rule_in_drops2_and_changes_nothing_else(driver):
    good = dg2(1, **FULL)
    cases = [(b, CODES[c]) for _n, b, c in DROP_CASES if len(b) == 96 and b[:4] == b"QCF2"]
    assert {c for _b, c in cases} == set(range(3, 14)), "every rule a 96-byte QCF2 datagram can break"
    got = steps(driver, [feed(0, good)] + [feed(10, b) for b, _c in cases])
    want = [0] * V2_DROPS
    for (buf, code), g in zip(cases, got[1:]):
        want[code] += 1
        assert g.drops2 == want and g.drops == [0] * V1_DROPS, buf.hex()
        assert g.code == DROP2 and 0 < g.code < V1_DROPS, "an index every caller's name table holds"
        assert g.st == ref_state(good) and (g.accepted, g.restarts) == (1, 0)


@pytest.mark.parametrize("name,buf,rule", [
    ("96-bytes-not-qcf2", bytes(96), "length"), ("96-bytes-qcf1", patch(ALL, (3, b"1")), "length"), ("qcf2-of-95", ALL[:95], "length"),
    ("qcf2-of-97", ALL + b"\0", "length"), ("qcf2-of-48", ALL[:48], "magic"), ("qcf2-of-4", b"QCF2", "length"), ("none", b"", "length"),
], ids=lambda x: x if isinstance(x, str) else "")
def test_anything_but_96_bytes_that_begin_qcf2_is_v1_s_drop(driver, name, buf, rule):
    g, = steps(driver, [feed(5, buf)])
    want = [0] * V1_DROPS
    want[cf.DROP_CODES[rule]] = 1
    assert (g.code, g.drops, g.drops2, g.st) == (cf.DROP_CODES[rule], want, [0] * V2_DROPS, zero_state())


def test_every_v1_vector_is_taken_as_before_with_the_extension_family_absent(driver):
    """Each v1 vector on a step of its own: the result and the state of feed-v1-vectors.txt, which v2 did not change."""
    _h, recs = read_vectors(V1_VECTORS)
    out = run(driver, [ln for _n, b, _r in recs for ln in ("init", feed(0, b))])
    accepted = 0
    for (name, _b, result), line in zip(recs, out[1::2]):
        g, w = parse_snap(line), result.split("\t")
        if w[0] == "drop":
            want = [0] * V1_DROPS
            want[int(w[1])] = 1
            assert (g.code, g.drops, g.st) == (int(w[1]), want, zero_state()), name
            continue
        accepted += 1
        st = dict(zero_state(), present=tuple(map(int, w[11])), fresh=tuple(map(int, w[12])), mode=int(w[20]))
        st.update(zip(VALUES, map(int, w[13:20])))
        assert (g.code, g.accepted, g.drops, g.drops2, g.st) == (0, 1, [0] * V1_DROPS, [0] * V2_DROPS, st), name
    assert accepted > 100


def v1(seq, **slots):
    return cf.encode(seq, 123456, **slots)          # dg2's clock: the two versions are one feeder's


def test_one_seq_and_one_order_rule_hold_for_both_versions(driver):
    got = steps(driver, [feed(0, v1(5, v=1.0)), feed(10, dg2(5, v=2.0)), feed(20, dg2(6, v=3.0)), feed(30, v1(6, v=4.0)),
                         feed(40, v1(7, v=5.0)), feed(50, dg2(7, v=6.0))])
    assert [g.code for g in got] == [0, ORDER, 0, ORDER, 0, ORDER]
    assert got[-1].drops[ORDER] == 3 and got[-1].drops2 == [0] * V2_DROPS and got[-1].accepted == 3
    assert got[-1].st["speed_kmh10"] == 180


def test_one_restart_rule_holds_for_both_versions(driver):
    for a, b in ((v1(900, v=1.0), dg2(1, **FULL)), (dg2(900, **FULL), v1(1, v=1.0))):
        got = steps(driver, [feed(0, a), feed(999, b), feed(1000, b)])
        assert [g.code for g in got] == [0, ORDER, 0] and got[-1].restarts == 1 and got[-1].accepted == 2


@pytest.mark.parametrize("slot", XSLOTS)
def test_each_extension_slot_is_fresh_until_stale_ms_after_it_was_last_present(driver, slot):
    i, field = XSLOTS.index(slot), REF[slot][0]
    full = ref_state(dg2(**FULL))
    assert full[field] != 0
    gone = but(*(("takeover", "takeover_left_ms") if slot == "takeover" else (slot,)))
    events = [feed(1000, dg2(1, **FULL)), feed(1300, dg2(2, **gone)), tick(1499), tick(1500), feed(1550, dg2(3, **FULL))]
    got = steps(driver, events)
    for g in got[1:3]:
        assert (g.st["xpresent"][i], g.st["xfresh"][i], g.st[field]) == (0, 1, full[field])
    assert (got[3].st["xfresh"][i], got[3].st[field]) == (0, 0) and got[3].st["mode"] == 1
    others = [j for j in range(8) if XSLOTS[j] in gone]
    assert all(got[3].st["xfresh"][j] and got[3].st[XVALUES[j]] == full[XVALUES[j]] for j in others), "by slot, not for all"
    assert got[4].st == dict(full, needle_kmh10=got[4].st["needle_kmh10"])


def test_a_takeover_time_left_outlives_its_level_as_fresh_but_not_as_present(driver):
    """A level 2 that comes without a time left: the level 1 one's is still fresh, and xpresent tells it is not level 2's."""
    level = dict(v=10.0, engage=1)
    got = steps(driver, [feed(0, dg2(1, takeover=1, takeover_left_ms=9000, **level)), feed(100, dg2(2, takeover=2, **level)),
                         tick(499), tick(500), feed(550, dg2(3, takeover=2, takeover_left_ms=4000, **level))])
    assert [(g.st["takeover"], g.st["takeover_s"], g.st["xfresh"][7], g.st["xpresent"][7]) for g in got] == [
        (1, 9, 1, 1), (2, 9, 1, 0), (2, 9, 1, 0), (2, 0, 0, 0), (2, 4, 1, 1)]


def test_the_header_and_the_readme_say_the_time_left_is_drawn_only_while_fresh_and_present():
    rule = "only while xfresh and xpresent of CL_XSLOT_TAKEOVER_LEFT are both 1"
    header = " ".join((CLUSTER / "cl_state.h").read_text(encoding="ascii").replace("\n *", " ").split())
    readme = " ".join((CLUSTER / "README.md").read_text(encoding="utf-8").replace("`", "").split())
    assert rule in header
    assert rule in readme


def test_after_a_v1_datagram_the_extension_family_goes_stale_and_under_no_data_it_is_gone(driver):
    got = steps(driver, [feed(0, dg2(1, **FULL)), feed(400, v1(2, v=10.0)), tick(499), tick(500), feed(600, dg2(3, **FULL)),
                         tick(1099), tick(1100)])
    assert got[1].st["xpresent"] == (0,) * 8 and got[2].st["xfresh"] == (1,) * 8
    assert got[3].st["xfresh"] == (0,) * 8 and got[3].st["mode"] == 1 and [got[3].st[k] for k in XVALUES] == [0] * 8
    assert got[5].st["xfresh"] == (1,) * 8 and got[6].st == zero_state()


def test_the_backstop_through_the_step_refreshes_the_slow_slots_and_no_fast_one(driver):
    got = steps(driver, [feed(0, dg2(1, **FULL)), feed(400, dg2(2, age=501, **FULL)), tick(499), tick(500), tick(899)])
    assert got[1].code == 0 and got[1].st["xpresent"] == (0, 1, 1, 1, 1, 0, 0, 0)
    assert got[2].st["xfresh"] == (1,) * 8
    for g in got[3:]:
        assert g.st["xfresh"] == (0, 1, 1, 1, 1, 0, 0, 0) and g.st["fresh"] == (0, 0, 0, 0, 1, 0) and g.st["odo_km"] == 12345


def test_a_rejected_datagram_of_either_version_refreshes_nothing_and_holds_off_no_no_data(driver):
    bad2, bad1, old = patch(dg2(9, **FULL), (66, b"\x03")), patch(v1(9, v=1.0), (4, b"\x02")), dg2(1, **FULL)
    for bad in (bad2, bad1, old):
        got = steps(driver, [feed(0, dg2(1, **FULL)), feed(300, bad), feed(499, bad), feed(500, bad)])
        assert got[2].st == ref_state(old) and got[3].st == zero_state() and got[3].accepted == 1


def test_the_step_tells_the_ms_since_the_last_accepted_and_the_last_rejected_datagram(driver):
    bad = patch(dg2(2, **FULL), (67, b"\x03"))
    got = steps(driver, [tick(5), feed(100, dg2(1, **FULL)), tick(150), feed(200, bad), tick(260), feed(300, dg2(1, v=1.0)),
                         feed(310, b""), tick(250), feed(400, dg2(2, v=1.0)), tick(5400)])
    assert [(g.since_accepted, g.since_rejected) for g in got] == [
        (NEVER, NEVER), (0, NEVER), (50, NEVER), (100, 0), (160, 60), (200, 0), (210, 0), (210, 0), (0, 90), (5000, 5090)]
    first, = steps(driver, [feed(70, bad)])
    assert (first.since_accepted, first.since_rejected) == (NEVER, 0)


class Model:
    """The step for both versions, written here from cl_step.h's rules, apart from cl_step.c (the needle left out)."""

    def __init__(self):
        self.now, self.last, self.rejected, self.seq, self.mono = 0, None, None, 0, 0
        self.held = {}                    # slot: (its display value, the ms it was last present)
        self.on = set()                   # the slots present in the last accepted datagram
        self.accepted, self.restarts, self.drops, self.drops2 = 0, 0, [0] * V1_DROPS, [0] * V2_DROPS

    def step(self, now, buf=None):
        self.now = now = max(now, self.now)
        if buf is None:
            return 0
        code = self.take(now, buf)
        if code:
            self.rejected = now
        return code

    def take(self, now, buf):
        v2 = len(buf) == 96 and buf[:4] == b"QCF2"
        rs = cf.drop_reasons2(buf) if v2 else cf.drop_reasons(buf)
        if rs:
            (self.drops2 if v2 else self.drops)[(CODES if v2 else cf.DROP_CODES)[rs[0]]] += 1
            return DROP2 if v2 else cf.DROP_CODES[rs[0]]
        seq, mono = struct.unpack_from("<QQ", buf, 8)
        if self.last is not None:
            what = cf.order(self.seq, self.mono, now - self.last, seq, mono)     # held to cl_order by test_sdv_cluster_step.py
            if what == cf.ORDER_DROP:
                self.drops[ORDER] += 1
                return ORDER
            self.restarts += what == cf.ORDER_RESTART
        if v2:
            st = ref_state(buf)
            on = [s for s, p in zip(SLOTS, st["present"] + st["xpresent"]) if p]
        else:
            s1 = cf.state_from_feed(cf.decode(buf))
            st = {k: getattr(s1, k) for k in VALUES}
            on = [s for s, p in zip(SLOTS1, s1.present) if p]
        self.on = set(on)
        for s in on:
            self.held[s] = (st[REF[s][0]], now)
        self.last, self.seq, self.mono = now, seq, mono
        self.accepted += 1
        return 0

    def state(self):
        st = zero_state()
        if self.last is None or self.now - self.last >= STALE_MS:
            return st
        fresh = {s for s, (_x, t) in self.held.items() if (s in self.on if s == "hazard" else self.now - t < STALE_MS)}
        st.update({REF[s][0]: self.held[s][0] for s in fresh}, mode=1)
        for names, p, f in ((SLOTS1, "present", "fresh"), (XSLOTS, "xpresent", "xfresh")):
            st[p], st[f] = tuple(int(s in self.on) for s in names), tuple(int(s in fresh) for s in names)
        return st


def test_the_step_agrees_with_the_model_on_a_seeded_corpus_of_mixed_streams(driver):
    rng = random.Random(717)
    events, want, seen = [], [], set()
    for _ in range(60):
        m, now, runs = Model(), rng.randrange(1000), Runs(rng)
        events.append("init")
        want.append((0, m.state(), 0, 0, list(m.drops), list(m.drops2), NEVER, NEVER))
        for _ in range(80):
            now += rng.choice((0, 1, 50, 99, 100, 100, 100, 250, 499, 500, 999, 1000, -30))
            now = max(now, 0)
            buf = None
            if rng.random() < 0.85:
                place = runs.place(now)
                if rng.random() < 0.7:
                    buf = rand_datagram2(rng, place)
                else:
                    kw = {s: x for s, x in rand_slots(rng).items() if s in SLOTS1}
                    buf = cf.encode(*place, age_ms=rng.choice((0, 500, 501)) if set(kw) - {"hazard"} else 0, **kw)
            code = m.step(now, buf)
            events.append(tick(now) if buf is None else feed(now, buf))
            since = [NEVER if t is None else m.now - t for t in (m.last, m.rejected)]
            want.append((code, m.state(), m.accepted, m.restarts, list(m.drops), list(m.drops2), *since))
            seen.add(code)
            seen.add("no-data" if not want[-1][1]["mode"] else "live")
            seen |= {"restart"} if m.restarts else set()
    assert {0, DROP2, ORDER, "no-data", "live", "restart"} <= seen
    for i, (ev, line, w) in enumerate(zip(events, run(driver, events), want)):
        g = parse_snap(line)
        g.st["needle_kmh10"] = 0
        assert (g.code, g.st, g.accepted, g.restarts, g.drops, g.drops2, g.since_accepted, g.since_rejected) == w, (i, ev)


def test_cl_state_keeps_v1_s_fields_first_and_the_callers_tables_hold_the_v2_drop_s_return():
    text = re.sub(r"/\*.*?\*/", "", (CLUSTER / "cl_state.h").read_text(encoding="ascii"), flags=re.S)
    body = re.search(r"typedef struct cl_state \{(.*?)\} cl_state;", text, re.S).group(1)
    fields = re.findall(r"\b(\w+)(?:\[\w+\])?;", body)
    assert fields == ["present", "fresh", "speed_kmh10", "ctl_kmh10", "ax_cms2", "steer_d10", "gear", "hazard", "needle_kmh10",
                      "mode", "xpresent", "xfresh"] + list(XVALUES)
    assert "float" not in text and "double" not in text
    for name in ("cl_app.c", "cl_guest.c", "cluster_sim.c"):
        table = re.search(r"drop_name\[CL_STEP_DROPS\] = \{(.*?)\};", (CLUSTER / name).read_text(encoding="ascii"), re.S).group(1)
        names = re.findall(r'"([^"]*)"', table)
        assert len(names) == V1_DROPS and names[DROP2] == "version", name


# ============================================================ the feeder

PATHS1 = ("Vehicle.DualVm.Motion.LongitudinalVelocity", "Vehicle.Acceleration.Longitudinal", "Vehicle.Chassis.Axle.Row1.SteeringAngle",
          "Vehicle.Powertrain.Transmission.CurrentGear", "Vehicle.Body.Lights.Hazard.IsSignaling", "Vehicle.DualVm.ControlCommand.Velocity")
# slot, path, the catalogue's datatype and unit (the wire's own SI unit, so the feeder converts nothing), the v2 Value field
XPATHS = (("a_y", "Vehicle.Acceleration.Lateral", "float", "m/s^2", "float"),
          ("odo_m", "Vehicle.TraveledDistance", "uint32", "m", "uint32"),
          ("trip_m", "Vehicle.TripMeterReading", "uint32", "m", "uint32"),
          ("range_m", "Vehicle.Powertrain.Range", "uint32", "m", "uint32"),
          ("temp", "Vehicle.Exterior.AirTemperature", "float", "Celsius", "float"))
READ = SLOTS1 + tuple(r[0] for r in XPATHS)
KIND = dict(zip(SLOTS1, ("float", "float", "float", "int32", "bool", "float")), **{r[0]: r[4] for r in XPATHS})
HELD = {s: FULL[s] for s in READ}
V1_COUNTERS = ("ticks", "sent", "refused", "send_failed", "read_failed", "valueless", "wrong_type", "untimed", "over_age", "not_finite",
               "age_negative")


def pts(ages=None, kinds=None, stamp=S, **over):
    """The eleven data points in the read's order: HELD's values unless given, each `ages[slot]` ms old (default 35)."""
    vals, out = dict(HELD, **over), []
    for s in READ:
        st = stamp - (ages or {}).get(s, 35) * MS
        out.append(fd.Point(None, None, st) if vals[s] is None else fd.Point((kinds or {}).get(s, KIND[s]), vals[s], st))
    return out


def pack2(points, n=None):
    return fd.pack2(points, 5, S, 9, n)


def counters():
    return dict.fromkeys(fd.COUNTERS2, 0)


def test_v1_is_the_default_and_its_request_datagrams_and_counters_are_as_they_were():
    points = [fd.Point(KIND[s], x, S - 35 * MS) for s, x in zip(SLOTS1, (13.9, -0.3, 12.25, -1, True, 13.89))]
    want = ("51434631013f2300050000000000000000863ba10100000066665e419a9999be00004441713d5e41ff01000000000000")
    assert fd.pack(points, 5, S, 7 * NS).hex() == want
    assert fd.PATHS == PATHS1 and fd.COUNTERS == V1_COUNTERS
    sent = []
    f = fd.Feeder(SimpleNamespace(read=lambda: points), sent.append, realtime_ns=lambda: S, monotonic_ns=lambda: 7 * NS)
    for _ in range(5):
        f.tick()
    assert sent[4].hex() == want and tuple(f.n) == V1_COUNTERS
    out = []
    p = fd.Player(fd.parse_play(DAY2.read_text(encoding="utf-8")), out.append, monotonic_ns=lambda: len(out) * fd.TICK_NS)
    while not p.finished():
        p.tick()
    assert hashlib.sha256(b"".join(out)).hexdigest() == "0674a19b72f7f61ec687bcdd75a8661fbda322f64366ee6a58fd9eb221bf8791"
    assert tuple(p.n) == ("ticks", "sent", "refused", "send_failed", "silent")


def test_the_eleven_paths_are_in_every_generated_catalogue_in_the_datatype_and_unit_the_wire_carries():
    assert fd.PATHS2 == PATHS1 + tuple(r[1] for r in XPATHS)
    cats = sorted(GEN.glob("vss-databroker*.json"))
    if len(cats) < 4:
        _missing("needs the generated catalogues (sdv/vss/generate.py)")
    for cat in cats:
        tree = json.loads(cat.read_text(encoding="utf-8"))
        for _slot, path, datatype, unit, _kind in XPATHS:
            node = {"children": tree}
            for part in path.split("."):
                node = node["children"][part]
            assert (node["datatype"], node["unit"]) == (datatype, unit), (cat.name, path)


def test_the_reader_asks_the_six_paths_for_v1_and_the_eleven_for_v2_and_holds_the_reply_to_their_count():
    asked = []
    dp = SimpleNamespace(HasField=lambda _n: False)

    def modules(count):
        stub = SimpleNamespace(GetValues=lambda req, timeout: asked.append(req) or SimpleNamespace(data_points=[dp] * count))
        return (SimpleNamespace(insecure_channel=lambda _t, options: SimpleNamespace(close=lambda: None)),
                SimpleNamespace(SignalID=lambda path: path), SimpleNamespace(GetValuesRequest=lambda signal_ids: tuple(signal_ids)),
                SimpleNamespace(VALStub=lambda _c: stub))

    assert len(fd.GetValuesReader(modules=modules(6)).read()) == 6
    assert len(fd.GetValuesReader(modules=modules(11), feed="v2").read()) == 11
    assert asked == [PATHS1, fd.PATHS2]
    for count, version in ((11, "v1"), (6, "v2"), (10, "v2"), (12, "v2")):
        with pytest.raises(fd.ReadFailed):
            fd.GetValuesReader(modules=modules(count), feed=version).read()


def test_pack2_sends_each_value_as_served_and_the_states_with_no_path_absent():
    n = counters()
    d = pack2(pts(), n)
    assert d == dg2(5, 9, 35, **HELD) and sum(n.values()) == 0
    f = cf.decode2(d)
    assert {s for s in SLOTS if f.value(s) is None} == {"engage", "takeover", "takeover_left_ms"}


@pytest.mark.parametrize("slot", READ)
def test_a_point_with_no_value_no_stamp_or_another_type_makes_its_slot_alone_absent(slot):
    i = READ.index(slot)
    rest = {s: x for s, x in HELD.items() if s != slot}
    for point, counter in ((fd.Point(None, None, S), "valueless"), (fd.Point("string", "1", S), "wrong_type"),
                           (fd.Point(KIND[slot], HELD[slot], None), "untimed")):
        p = pts()
        p[i] = point
        n = counters()
        assert pack2(p, n) == dg2(5, 9, 35, **rest) and n[counter] == 1 and sum(n.values()) == 1, counter


@pytest.mark.parametrize("slot,value,counter", [("odo_m", 1 << 32, "wrong_type"), ("trip_m", -1, "wrong_type"), ("range_m", True, "wrong_type"),
                                                ("a_y", float("nan"), "not_finite"), ("temp", float("inf"), "not_finite")])
def test_a_value_no_wire_field_holds_makes_its_slot_absent(slot, value, counter):
    n = counters()
    assert pack2(pts(**{slot: value}), n) == dg2(5, 9, 35, **{s: x for s, x in HELD.items() if s != slot}) and n[counter] == 1


def test_the_fast_values_make_the_age_and_go_over_it_at_500_ms_and_the_slow_ones_neither():
    assert fd.SLOW_AGE_MAX_MS == 5000
    for slot in ("v", "a_x", "steer", "gear", "ctl_v", "a_y"):
        assert pack2(pts(ages={slot: 500})) == dg2(5, 9, 500, **HELD), slot
        n = counters()
        assert pack2(pts(ages={slot: 501}), n) == dg2(5, 9, 35, **{s: x for s, x in HELD.items() if s != slot}), slot
        assert n["over_age"] == 1
    for slot in SLOW + ("hazard",):
        assert pack2(pts(ages={slot: 5000})) == dg2(5, 9, 35, **HELD), "a slow value never enters the age"
        n = counters()
        assert pack2(pts(ages={slot: 5001}), n) == dg2(5, 9, 35, **{s: x for s, x in HELD.items() if s != slot}), slot
        assert n["over_age"] == 1
    old = {s: 4000 for s in READ}
    assert pack2(pts(ages=old)) == dg2(5, 9, 0, **{s: HELD[s] for s in SLOW + ("hazard",)}), "a frozen fast half: age 0, no speed"


def test_under_v2_a_uint32_top_and_a_gear_outside_int8_are_taken_as_served():
    assert pack2(pts(odo_m=U32_MAX)) == dg2(5, 9, 35, **dict(HELD, odo_m=U32_MAX))
    n = counters()
    assert pack2(pts(gear=300), n) == dg2(5, 9, 35, **{s: x for s, x in HELD.items() if s != "gear"}) and n["wrong_type"] == 1


def test_under_v2_a_stamp_ahead_of_the_clock_takes_its_slot_fast_or_slow():
    for slot in READ:
        n = counters()
        left = {s: x for s, x in HELD.items() if s != slot}
        assert pack2(pts(ages={slot: -50}), n) == dg2(5, 9, 35, **left), slot
        assert n["age_negative"] == 1 and sum(n.values()) == 1


def drive(engage, takeover, ages=(35, 35), kinds=("uint32", "uint32")):
    """The thirteen points of --drive-state: pts()'s and the two drive states; None is no value."""
    return pts() + [fd.Point(None, None, S) if v is None else fd.Point(k, v, S - a * MS) for v, a, k in zip((engage, takeover), ages, kinds)]


def test_with_the_drive_state_the_reader_asks_two_paths_more_and_pack2_fills_their_slots():
    assert fd.PATHS_DRIVE == fd.PATHS2 + ("Vehicle.DualVm.DriveState.Engagement", "Vehicle.DualVm.DriveState.TakeoverLevel")
    assert fd.FEED_PATHS[fd.DRIVE] == fd.PATHS_DRIVE and fd.DRIVE not in fd.FEEDS
    for engage in range(3):
        for takeover in range(3):
            n = counters()
            assert pack2(drive(engage, takeover), n) == dg2(5, 9, 35, engage=engage, takeover=takeover, **HELD) and not sum(n.values())
    assert pack2(drive(None, None)) == pack2(pts()), "no producer: no value"
    assert pack2(drive(0, 0, ages=(35, 300))) == dg2(5, 9, 300, engage=0, takeover=0, **HELD), "both enter the age"


@pytest.mark.parametrize("points, slots, counted", [
    (drive(3, 0), dict(takeover=0), "wrong_type"), (drive(0, 3), dict(engage=0), "wrong_type"),
    (drive(1, 0, kinds=("int32", "uint32")), dict(takeover=0), "wrong_type"), (drive(True, 0), dict(takeover=0), "wrong_type"),
    (drive(1, 0, ages=(301, 35)), dict(takeover=0), "over_age"),
    (drive(1, 0, ages=(35, 301)), dict(engage=1, takeover=2), "over_age"), (drive(1, None), dict(engage=1, takeover=2), "valueless")])
def test_a_drive_state_no_slot_takes_is_absent_and_an_engaged_state_without_its_level_asks_for_the_driver(points, slots, counted):
    n = counters()
    assert pack2(points, n) == dg2(5, 9, 35, **slots, **HELD)
    assert n[counted] == 1 and n["level_rule"] == (slots.get("takeover") == 2) and sum(n.values()) == 1 + n["level_rule"]


def test_the_producer_s_rule_an_engaged_state_with_no_takeover_level_goes_out_as_level_2_and_is_counted():
    n = counters()
    assert fd.datagram2(3, 4, dict(v=1.0, engage=1, age_ms=8), n) == dg2(3, 4, 8, v=1.0, engage=1, takeover=2)
    assert n["level_rule"] == 1
    assert fd.datagram2(3, 4, dict(engage=1, takeover_left_ms=900), n) == dg2(3, 4, 0, engage=1, takeover=2, takeover_left_ms=900)
    assert n["level_rule"] == 2
    for kw in (dict(engage=1, takeover=0), dict(engage=1, takeover=1), dict(engage=0), dict(engage=2), dict(v=1.0)):
        values = dict(kw)
        assert fd.datagram2(3, 4, values, n) == dg2(3, 4, 0, **kw) and values == kw, kw
    assert n["level_rule"] == 2 and sum(n.values()) == 2


def test_a_play_line_s_time_left_is_held_to_the_level_the_producer_s_rule_gives():
    state, = fd.parse_play('{"hold_ms": 100, "engage": 1, "takeover_left_ms": 900}', "v2")
    assert state.values == dict(engage=1, takeover_left_ms=900), "taken, and kept as written"
    p = fd.Player([state], lambda _d: None, monotonic_ns=lambda: 0, feed="v2")
    assert p.tick() == dg2(1, 0, 0, engage=1, takeover=2, takeover_left_ms=900) and p.n["level_rule"] == 1
    assert "or an engagement of 1, which the producer's rule gives level 2" in " ".join(fd.__doc__.split())


def test_pack2_and_the_player_both_send_through_the_producer_s_rule(monkeypatch):
    calls = []
    real = fd.datagram2
    monkeypatch.setattr(fd, "datagram2", lambda *a: calls.append(a) or real(*a))
    pack2(pts())
    assert len(calls) == 1
    p = fd.Player(fd.parse_play('{"hold_ms": 200, "engage": 1}', "v2"), lambda _d: None, monotonic_ns=lambda: 0, feed="v2")
    del calls[:]
    out = [p.tick(), p.tick()]
    assert out == [dg2(i, 0, 0, engage=1, takeover=2) for i in (1, 2)] and len(calls) == 2 and p.n["level_rule"] == 2


def test_the_feeder_s_v2_tick_reads_packs_and_counts_as_v1_s_does():
    script = [pts(), fd.ReadFailed("UNAVAILABLE"), pts(v=2.0)]

    def read():
        item = script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    sent = []
    f = fd.Feeder(SimpleNamespace(read=read), sent.append, realtime_ns=lambda: S, monotonic_ns=lambda: 9, log=lambda _m: None, feed="v2")
    out = [f.tick() for _ in range(3)]
    assert out == [dg2(1, 9, 35, **HELD), None, dg2(2, 9, 35, **dict(HELD, v=2.0))] and sent == [out[0], out[2]]
    assert tuple(f.n) == V1_COUNTERS + ("level_rule",) and f.n["sent"] == 2 and f.n["read_failed"] == 1


@pytest.mark.parametrize("key", XSLOTS)
def test_a_play_line_takes_each_new_key_with_v2_and_refuses_it_with_v1(key):
    slots = {key: FULL[key]}
    if key == "takeover_left_ms":
        slots["takeover"] = 1
    text = json.dumps(dict(slots, hold_ms=100))
    assert fd.parse_play(text, "v2")[0].values == slots
    with pytest.raises(fd.FeederError) as info:
        fd.parse_play(text)
    assert key in str(info.value) and "--feed v2" in str(info.value)
    with pytest.raises(fd.FeederError) as info:
        fd.parse_play(json.dumps({key: None, "hold_ms": 100}), "v2")
    assert "null" in str(info.value)


@pytest.mark.parametrize("slots,why", [
    (dict(speed=1), "speed"), (dict(engage=3), "engage"), (dict(takeover=3, engage=1), "takeover"), (dict(takeover_left_ms=5), "takeover"),
    (dict(takeover_left_ms=5, engage=2), "takeover"), (dict(odo_m=1.5), "odo_m"), (dict(temp="cold"), "temp"), (dict(odo_m=5, age_ms=1), "age"),
])
def test_a_wrong_v2_play_line_refuses_the_file(slots, why):
    with pytest.raises(fd.FeederError) as info:
        fd.parse_play('{"hold_ms": 100, "v": 1}\n' + json.dumps(dict(slots, hold_ms=100)), "v2")
    assert "line 2" in str(info.value) and why in str(info.value)


def test_a_silent_line_names_no_v2_key_either():
    with pytest.raises(fd.FeederError):
        fd.parse_play('{"hold_ms": 100, "silent": true, "engage": 0}', "v2")


def _feed(*args):
    return subprocess.run([sys.executable, "-B", str(CLUSTER / "feed.py"), *args], capture_output=True, text=True, timeout=60)


def test_the_command_line_sends_v1_unless_v2_is_asked_for(tmp_path):
    f1, f2 = tmp_path / "one.jsonl", tmp_path / "two.jsonl"
    f1.write_text('{"hold_ms": 200, "v": 1.0}\n', encoding="utf-8")
    f2.write_text('{"hold_ms": 200, "v": 1.0, "engage": 1}\n', encoding="utf-8")
    rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    rx.bind(("127.0.0.1", 0))
    rx.settimeout(20)
    to = ["--bind", "127.0.0.1", "--to", "127.0.0.1", "--port", str(rx.getsockname()[1])]
    try:
        for args, size, word in (([str(f1)], 48, "silent=0 late"), ([str(f1), "--feed", "v1"], 48, "silent=0 late"),
                                 ([str(f1), "--feed", "v2"], 96, "level_rule=0"), ([str(f2), "--feed", "v2"], 96, "level_rule=2")):
            r = _feed("play", *args, *to)
            assert r.returncode == 0 and word in r.stderr, r.stderr
            got = [rx.recv(2048) for _ in range(2)]
            assert [len(b) for b in got] == [size] * 2
        assert cf.decode2(got[1]).value("takeover") == 2 and cf.decode2(got[1]).seq == 2
        for args in ([str(f2)], [str(f2), "--feed", "v1"], [str(f1), "--feed", "v3"]):
            assert _feed("play", *args, *to).returncode == 2
        rx.settimeout(0.2)
        with pytest.raises(socket.timeout):
            rx.recv(2048)
    finally:
        rx.close()


def test_the_broker_command_hands_its_feed_to_the_reader_and_the_feeder(monkeypatch):
    made = []

    class Reader:
        def __init__(self, target, feed="v1"):
            made.append((target, feed))

        def read(self):
            now = time.clock_gettime_ns(time.CLOCK_REALTIME)
            return [p._replace(stamp_ns=now) for p in drive(1, 0)][:len(fd.FEED_PATHS[made[-1][1]])]

        def close(self):
            pass

    sent = []
    sock = SimpleNamespace(send=sent.append, close=lambda: None)
    monkeypatch.setattr(fd, "GetValuesReader", Reader)
    monkeypatch.setattr(fd, "open_socket", lambda *_a: sock)
    monkeypatch.setattr(fd.signal, "signal", lambda *_a: None)
    monkeypatch.setattr(fd.time, "time_ns", lambda: S)
    args = ["broker", "--bind", "127.0.0.1", "--to", "127.0.0.1", "--seconds", "0.05"]
    for extra, version, size in (([], "v1", 48), (["--feed", "v1"], "v1", 48), (["--feed", "v2"], "v2", 96),
                                 (["--feed", "v2", "--drive-state"], fd.DRIVE, 96)):
        del sent[:]
        assert fd.main(args + extra) == 0
        assert made[-1][1] == version and sent and {len(b) for b in sent} == {size}
        assert size == 48 or {cf.decode2(b).value("engage") for b in sent} == {1 if version == fd.DRIVE else None}
    del sent[:]
    assert fd.main(args + ["--drive-state"]) == 2 and fd.main(args + ["--feed", "v1", "--drive-state"]) == 2 and not sent


def test_run_broker_makes_its_reader_with_the_feed_it_was_given(monkeypatch):
    made = []
    monkeypatch.setattr(fd, "GetValuesReader", lambda target, feed="v1": made.append(feed) or SimpleNamespace(read=pts, close=lambda: None))
    monkeypatch.setattr(fd, "open_socket", lambda *_a: SimpleNamespace(send=lambda _b: None, close=lambda: None))
    fd.run_broker("127.0.0.1", "127.0.0.1", 1, seconds=0.05, log=lambda _m: None, feed="v2")
    assert made == ["v2"]


# ============================================================ day3-play.jsonl

def day3():
    return fd.parse_play(DAY3.read_text(encoding="utf-8"), "v2")


def day3_walk():
    """day3-play.jsonl's lines grouped into the walk's states: [((engage, takeover), or None for the gap; its lines)]."""
    walk = []
    for s in day3():
        key = None if s.values is None else (s.values.get("engage"), s.values.get("takeover"))
        if not walk or walk[-1][0] != key:
            walk.append((key, []))
        walk[-1][1].append(s)
    return walk


def test_day3_play_is_refused_under_v1_and_walks_the_states_in_order():
    raw = DAY3.read_bytes()
    assert b"\r" not in raw and all(c < 0x80 for c in raw) and b"simulated" in raw
    with pytest.raises(fd.FeederError):
        fd.load_play(str(DAY3))
    walk = day3_walk()
    assert [k for k, _lines in walk] == [(0, 0), (1, 0), (1, 1), (1, 2), (0, 0), None, (0, 0), (1, 0), (1, None), (0, 0)]
    assert all(sum(s.hold_ms for s in lines) > 2 * STALE_MS for _k, lines in walk), "each state outlasts the one before it going stale"


def test_day3_play_s_takeover_time_left_counts_down_a_second_a_second():
    left = [(k[1], s.hold_ms, s.values["takeover_left_ms"]) for k, lines in day3_walk() if k in ((1, 1), (1, 2)) for s in lines]
    assert left == [(1, 1000, ms) for ms in range(9000, 4000, -1000)] + [(2, 1000, ms) for ms in range(4000, -1000, -1000)]
    assert not any("takeover_left_ms" in (s.values or {}) for k, lines in day3_walk() if k not in ((1, 1), (1, 2)) for s in lines)


def test_day3_play_through_the_step_shows_each_state_the_gap_as_no_data_and_the_missing_level_as_level_2(driver):
    sent, events, marks, shown = [], [], [], []
    walk = day3_walk()
    p = fd.Player(day3(), sent.append, monotonic_ns=lambda: 0, feed="v2")
    now = 0
    for key, lines in walk:
        for s in lines:
            for _ in range(s.hold_ms // fd.TICK_MS):
                d = p.tick()
                events.append(tick(now) if d is None else feed(now, d))
                now += fd.TICK_MS
            if key in ((1, 1), (1, 2)):
                shown.append(len(events) - 1)
        marks.append(len(events) - 1)
    assert p.finished() and p.n["level_rule"] == sum(s.hold_ms for s in walk[8][1]) // fd.TICK_MS
    got = steps(driver, events)
    assert got[-1].accepted == len(sent) and not any(got[-1].drops + got[-1].drops2)
    states = [got[i].st for i in marks]
    assert [(st["mode"], st["engage"], st["takeover"]) for st in states] == [
        (1, 0, 0), (1, 1, 0), (1, 1, 1), (1, 1, 2), (1, 0, 0), (0, 0, 0), (1, 0, 0), (1, 1, 0), (1, 1, 2), (1, 0, 0)]
    assert states[5] == zero_state() and got[marks[5]].since_accepted >= STALE_MS
    assert [got[i].st["takeover_s"] for i in shown] == list(range(9, -1, -1))
    for i, (key, lines) in enumerate(walk):
        if key is not None:
            missing = {"takeover"} if i == 8 else set()
            on = {x for x, f in zip(XSLOTS, states[i]["xfresh"]) if f}
            assert on == (set(lines[-1].values) | missing) & set(XSLOTS), i
    odo = [st["odo_km"] for st in states if st["mode"]]
    assert odo == sorted(odo)


# ============================================================ the package's own rule

def test_the_readme_states_the_feed_v2_in_the_feed_s_section():
    text = (CLUSTER / "README.md").read_text(encoding="utf-8")
    sec = text[text.index("## The feed (v1)"):text.index("## The display units")]
    words = " ".join(sec[sec.index("### The feed v2: QCF2"):].split())
    for fact in ("`QCF2`", "exactly 96 bytes", "`--feed v2`", "`CL_XSLOT_*`",
                 "`CL_DROP2_*`", "`ctx.drops2`", "`CL_STEP_DROP2`", "`SLOW_AGE_MAX_MS` (5000)", "`day3-play.jsonl`", "`level_rule`",
                 "tests/test_sdv_cluster_feed2.py", "qcf2-vectors.txt", "`--render-state` of `cluster-sim` and `qnx-cluster` takes v1 only",
                 "sent absent", "simulated", "do not show"):
        assert fact in words, fact
    for s in SLOTS:
        lo, hi = SPAN[s]
        assert re.search(r"^\| %s \|" % (str(lo) if hi == lo + 1 else "%d\\.\\.%d" % (lo, hi - 1)), sec, re.M), s


def test_the_new_and_changed_files_are_ascii_with_lf_only():
    for p in [CLUSTER / n for n in ("cl_state.h", "cl_feed.h", "cl_feed.c", "cl_step.h", "cl_step.c", "clfeed.py", "feed.py",
                                    "day3-play.jsonl")] + [VECTORS, Path(__file__)]:
        data = p.read_bytes()
        assert b"\r" not in data, p.name
        data.decode("ascii")
