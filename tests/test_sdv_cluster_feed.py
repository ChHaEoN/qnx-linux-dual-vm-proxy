"""Instrument cluster feed: the cluster feed v1 in Python and in C (sdv/cluster).

What is tested, and how:

- The datagram: 48 bytes, little-endian, at the offsets of the design's table, written out here; the magic
  `QCF1`, version 1, the six presence flags b0..b5 and their slots, b6 and b7 zero, bytes 42..47 zero; port 7190. An
  absent slot is all zero bytes (0.0, never -0.0); a present -0.0 keeps its flag.
- The encoder: an honest datagram decodes to the binary32 of what was given; what an honest datagram cannot carry is
  refused (seq 0, a field out of its range, a non-finite or too large value, a bool for a number, an age with no periodic
  slot present, the hazard alone among them); pack_bits takes each f32 slot's exact bits, so a non-finite value is only
  injected there.
- The drop rules, each by hand cases built here as byte patches on an honest datagram: a length other than 48, each
  byte of the magic, the version, b6 and b7, each byte of 42..47, each byte of each absent slot (-0.0 in an absent f32
  slot among them), a non-zero age with no periodic slot present, each non-finite pattern in each f32 slot, a present
  hazard byte other than 0 or 1, seq 0; and the order of the rules where several apply.
- The receiver's backstop: an age above FEED_AGE_MAX_MS takes every periodic slot as absent and keeps the hazard;
  an age at the bound keeps them all. The decode itself keeps the flags as sent.
- The conversions: each input clamped to +-IN_ABS_MAX, one binary32 product, one rounding half to even, then the
  display clamp. Held to a reference written here with fractions (the binary32 rounding done by hand, not by struct) on
  every vector and on a seeded corpus, and to hand cases: the ties of each conversion, the edge vectors, -0.0, the clamp.
- The vectors: tests/fixtures/cluster/feed-v1-vectors.txt is what clfeed.vectors_text() writes now; it holds one of
  each malformed kind and the order cases, the backstop's bound, the edge vectors of each f32 input (FLT_MAX, -FLT_MAX,
  the smallest subnormal and its negative, +-IN_ABS_MAX and the next binary32 beyond each), exact ties of each conversion
  in both directions of the even rule, inputs whose binary32 product is a tie though their exact product is not (where
  one rounding and two differ), and the display clamps' edges.
- The C decoder: sdv/cluster/cl_feed.c and a driver written here, built by gcc with the design's flags
  (-std=c99 -Wall -Wextra -ffp-contract=off, -lm) and -Werror -Wpedantic, at -O0 and at -O2, into pytest's tmp
  directory. It agrees with clfeed on every vector and on a seeded corpus, byte for byte of the driver's lines; a drop
  leaves the caller's cl_feed as it was; the headers' constants are clfeed's; cl_state has the fields and types
  listed here (the renderer includes it), and each header compiles alone.
- The package's own rule: sdv/cluster holds the feed's five files and no __init__.py (any other file is no fault);
  clfeed imports the standard library only; the C includes C99's standard headers only; CI's mypy command checks
  sdv/cluster and no other module there is named clfeed; every file is LF only.
- The words the renderer draws from: cl_state.h and the README say that the needle is drawn only while the speed
  is fresh and the mode live, and hidden otherwise, and that the hazard telltale goes by presence and the mode.

Nothing here is a result: every value is the design's, a design value of sdv/cluster or a hand case.

What this does NOT show: the feeder (the databroker's reads, the age bound on the feeder's side, the socket), the
feed step (the order rule, RESTART_MS, STALE_MS, NO DATA, the drop counters), the renderer, anything of the
QNX build (nothing here builds it with qcc; nothing here runs on QNX or on aarch64, where an unclamped conversion may saturate
instead of giving LONG_MIN), any timing, and any safety property: the cluster judges nothing.

The Python half needs only the standard library and runs on Windows and in WSL alike. The C half needs gcc on Linux
(WSL Ubuntu-24.04 or CI's tooling job); without it those tests skip, and under SDV_REQUIRE_GEN=1 they fail instead.
"""
import ast
import math
import os
import random
import re
import shutil
import struct
import subprocess
import sys
from fractions import Fraction
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
CLUSTER = REPO / "sdv" / "cluster"
VECTORS = HERE / "fixtures" / "cluster" / "feed-v1-vectors.txt"
SHOWN = HERE / "fixtures" / "cluster" / "shown-speed.txt"
TOOLING = REPO / ".github" / "workflows" / "tooling.yml"
REQUIRE_ENV = "SDV_REQUIRE_GEN"

_saved = sys.dont_write_bytecode
sys.dont_write_bytecode = True
if str(CLUSTER) not in sys.path:
    sys.path.insert(0, str(CLUSTER))
import clfeed as cf  # noqa: E402

sys.dont_write_bytecode = _saved

# The design's table, written out here.
LAYOUT = {"magic": (0, 4), "version": (4, 5), "flags": (5, 6), "age": (6, 8), "seq": (8, 16), "mono": (16, 24),
          "v": (24, 28), "a_x": (28, 32), "steer": (32, 36), "ctl_v": (36, 40), "gear": (40, 41), "hazard": (41, 42),
          "zero": (42, 48)}
FLAG = {"v": 0x01, "a_x": 0x02, "steer": 0x04, "gear": 0x08, "hazard": 0x10, "ctl_v": 0x20}
SLOTS = ("v", "a_x", "steer", "gear", "hazard", "ctl_v")          # by flag bit, b0..b5
F32_SLOTS = ("v", "a_x", "steer", "ctl_v")
PERIODIC = ("v", "a_x", "steer", "gear", "ctl_v")
WIRE = struct.Struct("<4sBBHQQIIIIbB6s")
CODES = {"length": 1, "magic": 2, "version": 3, "flags-reserved": 4, "reserved-nonzero": 5, "absent-nonzero": 6,
         "age-without-periodic": 7, "not-finite": 8, "hazard-range": 9, "seq-zero": 10}
# The design values sdv/cluster sets (IN_ABS_MAX; the display ranges), written out here.
IN_ABS_MAX = 1000
DISPLAY = {"v": (0, 3000), "ctl_v": (0, 3000), "a_x": (-2000, 2000), "steer": (-900, 900)}
FACTOR = {"v": 36, "ctl_v": 36, "a_x": 100, "steer": 10}
ABSOLUTE = {"v": True, "ctl_v": True, "a_x": False, "steer": False}
STATE_FIELD = {"v": "speed_kmh10", "ctl_v": "ctl_kmh10", "a_x": "ax_cms2", "steer": "steer_d10"}

FLT_MAX_BITS = 0x7F7FFFFF
TINY_BITS = 0x00000001
NONFINITE = (0x7F800000, 0xFF800000, 0x7FC00000, 0x7F800001, 0xFFFFFFFF)


def b2f(bits):
    return struct.unpack("<f", struct.pack("<I", bits))[0]


def f2b(x):
    return struct.unpack("<I", struct.pack("<f", x))[0]


FLT_MAX = b2f(FLT_MAX_BITS)
TINY = b2f(TINY_BITS)


def good(**kw):
    """An honest datagram with every slot present."""
    base = dict(v=10.0, a_x=0.5, steer=-2.0, ctl_v=11.0, gear=3, hazard=0, age_ms=40)
    base.update(kw)
    seq = base.pop("seq", 7)
    mono = base.pop("mono_ns", 123456)
    return cf.encode(seq, mono, **base)


def patch(buf, off, data):
    b = bytearray(buf)
    b[off:off + len(data)] = data
    return bytes(b)


def reasons(buf):
    return cf.drop_reasons(buf)


# --- the reference, written here -------------------------------------------------------------------------------------

def ref_f32(x):
    """The Fraction x rounded once to binary32, ties to even, by hand: the quantum 2^q under 24 significant bits, or the
    subnormal quantum 2^-149. x stays inside binary32's range here (the clamp keeps it there)."""
    if x == 0:
        return Fraction(0)
    a = abs(x)
    e = a.numerator.bit_length() - a.denominator.bit_length()
    while Fraction(2) ** e > a:
        e -= 1
    while Fraction(2) ** (e + 1) <= a:
        e += 1
    q = max(e - 23, -149)
    n = round(a / Fraction(2) ** q)                  # Fraction's round: half to even
    r = n * Fraction(2) ** q
    assert r < Fraction(2) ** 128
    return r if x > 0 else -r


def ref_below(bits):
    """The binary32 next below |x|, toward zero, by its bits; 0 for 0."""
    mag = min(bits & 0x7FFFFFFF, f2b(IN_ABS_MAX))
    return Fraction(b2f(mag - 1)) if mag else Fraction(0)


def ref_unclamped(slot, bits):
    """The conversion before the display clamp: the input clamp, one binary32 product, half to even; the speed's is rounded
    up from the binary32 below it, in exact arithmetic."""
    if slot == "v":
        return math.ceil(ref_below(bits) * FACTOR[slot])
    x = Fraction(b2f(bits))
    x = min(max(x, Fraction(-IN_ABS_MAX)), Fraction(IN_ABS_MAX))
    if ABSOLUTE[slot]:
        x = abs(x)
    return round(ref_f32(x * FACTOR[slot]))


def ref_conv(slot, bits):
    lo, hi = DISPLAY[slot]
    return min(max(ref_unclamped(slot, bits), lo), hi)


def ref_state(buf):
    """The display state cl_state_from_feed gives an accepted datagram, from its bytes: the backstop, then each conversion."""
    _magic, _ver, flags, age, _seq, _mono, vb, ab, sb, cb, gear, hazard, _z = WIRE.unpack(buf)
    bits = {"v": vb, "a_x": ab, "steer": sb, "ctl_v": cb}
    present = {s: bool(flags & FLAG[s]) and (s == "hazard" or age <= 500) for s in SLOTS}
    out = {STATE_FIELD[s]: (ref_conv(s, bits[s]) if present[s] else 0) for s in F32_SLOTS}
    out["gear"] = gear if present["gear"] else 0
    out["hazard"] = hazard if present["hazard"] else 0
    out["needle_kmh10"] = out["speed_kmh10"]
    out["present"] = tuple(present[s] for s in SLOTS)
    out["fresh"] = out["present"]
    out["mode"] = 1
    return out


def state_dict(st):
    return {k: getattr(st, k) for k in ("speed_kmh10", "ctl_kmh10", "ax_cms2", "steer_d10", "gear", "hazard",
                                         "needle_kmh10", "present", "fresh", "mode")}


# ============================================================ the datagram

def test_the_constants_are_the_specifications_and_sdv_cluster_s_design_values():
    assert cf.MAGIC == b"QCF1" and cf.VERSION == 1 and cf.FEED_BYTES == 48 and cf.PORT == 7190
    assert cf.FEED_AGE_MAX_MS == 500 and cf.AGE_SATURATED == 0xFFFF
    assert cf.IN_ABS_MAX == IN_ABS_MAX and cf.IN_ABS_MAX == b2f(f2b(float(IN_ABS_MAX))), "IN_ABS_MAX is exact in binary32"
    assert (cf.SPEED_KMH10_MAX, cf.CTL_KMH10_MAX, cf.AX_CMS2_ABS_MAX, cf.STEER_D10_ABS_MAX) == (3000, 3000, 2000, 900)
    assert cf.SLOT_NAMES == SLOTS
    assert {s: 1 << i for i, s in enumerate(cf.SLOT_NAMES)} == FLAG
    assert cf.F_RESERVED == 0xC0 and cf.F_PERIODIC == sum(FLAG[s] for s in PERIODIC) == 0x2F
    assert cf.DROP_CODES == CODES and list(cf.DROP_CODES) == list(CODES), "the codes in the order the rules are checked"
    assert (cf.MODE_NO_DATA, cf.MODE_LIVE) == (0, 1)


def test_the_layout_is_the_specifications_table():
    d = cf.encode(0x0102030405060708, 0x1112131415161718, v=1.5, a_x=-0.25, steer=12.0, ctl_v=2.0, gear=-2, hazard=True,
                  age_ms=0x1234)
    assert len(d) == 48
    assert d[slice(*LAYOUT["magic"])] == b"QCF1" and d[4] == 1 and d[5] == 0x3F
    assert struct.unpack_from("<H", d, 6)[0] == 0x1234
    assert struct.unpack_from("<Q", d, 8)[0] == 0x0102030405060708
    assert struct.unpack_from("<Q", d, 16)[0] == 0x1112131415161718
    for slot, x in (("v", 1.5), ("a_x", -0.25), ("steer", 12.0), ("ctl_v", 2.0)):
        assert d[slice(*LAYOUT[slot])] == struct.pack("<f", x), slot
    assert d[40] == 0xFE and d[41] == 1 and d[42:48] == bytes(6)


@pytest.mark.parametrize("slot", SLOTS)
def test_an_absent_slot_is_all_zero_bytes_and_its_flag_clear(slot):
    kw = dict(v=-0.0, a_x=-0.0, steer=-0.0, ctl_v=-0.0, gear=-1, hazard=1, age_ms=1)
    kw[slot] = None
    d = cf.encode(9, 9, **kw)
    lo, hi = LAYOUT[slot]
    assert d[lo:hi] == bytes(hi - lo) and not d[5] & FLAG[slot]
    assert d[5] == 0x3F & ~FLAG[slot]
    for other in F32_SLOTS:
        if other != slot:
            assert d[slice(*LAYOUT[other])] == b"\x00\x00\x00\x80", "a present -0.0 keeps its sign and its flag"


def test_an_honest_datagram_decodes_to_the_binary32_of_what_was_given():
    d = cf.encode(42, 77, v=13.9, a_x=0.1, steer=-3.3, ctl_v=13.89, gear=4, hazard=False, age_ms=35)
    f = cf.decode(d)
    assert (f.seq, f.mono_ns, f.flags, f.age_ms, f.gear, f.hazard) == (42, 77, 0x3F, 35, 4, 0)
    for slot, x in (("v", 13.9), ("a_x", 0.1), ("steer", -3.3), ("ctl_v", 13.89)):
        assert getattr(f, slot) == b2f(f2b(x)), slot
        assert f.bits(slot) == f2b(x), slot
    e = cf.decode(cf.encode(1, 0))
    assert e.flags == 0 and e.v is None and e.gear is None and e.hazard is None and e.age_ms == 0
    assert all(not e.present(s) for s in SLOTS)
    assert cf.decode(cf.encode((1 << 64) - 1, (1 << 64) - 1, v=1.0)).seq == (1 << 64) - 1
    assert cf.decode(cf.encode(1 << 32, 0, v=1.0)).seq == 1 << 32
    assert cf.decode(cf.encode(3, 0, v=5)).v == 5.0, "an int packs as its float"


@pytest.mark.parametrize("kw", [
    dict(seq=0), dict(seq=1 << 64), dict(seq=-1), dict(mono_ns=-1), dict(mono_ns=1 << 64), dict(seq=True),
    dict(age_ms=-1), dict(age_ms=0x10000), dict(age_ms=1.0),
    dict(gear=128), dict(gear=-129), dict(gear=True), dict(gear=1.0),
    dict(hazard=2), dict(hazard=-1), dict(hazard=1.0), dict(hazard="1"),
    dict(v=float("inf")), dict(a_x=float("-inf")), dict(steer=float("nan")), dict(ctl_v=1e39), dict(v=True),
    dict(v="1"), dict(a_x=10 ** 400),
    dict(mono_ns=True), dict(age_ms=True), dict(steer=-1e39), dict(v=float("-nan")),
    dict(hazard=True, v=None, a_x=None, steer=None, ctl_v=None, gear=None, age_ms=1),
], ids=lambda kw: ",".join("%s=%r" % i for i in kw.items()))
def test_encode_refuses_what_an_honest_datagram_cannot_carry(kw):
    with pytest.raises(cf.FeedError):
        good(**kw)


def test_encode_refuses_an_age_with_no_periodic_slot_present_the_hazard_alone_among_them():
    with pytest.raises(cf.FeedError):
        cf.encode(1, 0, age_ms=1)
    with pytest.raises(cf.FeedError):
        cf.encode(1, 0, hazard=1, age_ms=1)
    assert cf.encode(1, 0, hazard=1, age_ms=0)[5] == 0x10
    for slot in PERIODIC:
        assert cf.decode(cf.encode(1, 0, age_ms=1, **{slot: 1})).age_ms == 1, slot


def test_pack_bits_takes_each_f32_slots_exact_bits_and_decode_refuses_the_non_finite_ones():
    for bits in NONFINITE:
        d = cf.pack_bits(5, 0, v_bits=bits, age_ms=1)
        assert d[24:28] == struct.pack("<I", bits) and d[5] == 0x01
        assert reasons(d) == ["not-finite"]
    d = cf.pack_bits(5, 0, ax_bits=0x80000000, steer_bits=FLT_MAX_BITS, ctl_bits=TINY_BITS, gear=1, hazard=1, age_ms=2)
    assert cf.decode(d).bits("a_x") == 0x80000000 and cf.decode(d).bits("steer") == FLT_MAX_BITS
    with pytest.raises(cf.FeedError):
        cf.pack_bits(5, 0, v_bits=1 << 32)
    with pytest.raises(cf.FeedError):
        cf.pack_bits(0, 0)


# ============================================================ the drop rules

def _absent(slot, off, value):
    kw = {slot: None}
    return patch(good(**kw), off, bytes([value]))


DROP_CASES = (
    [("length %d" % n, good()[:n], "length") for n in range(48)]
    + [("length %d" % n, good() + bytes(n - 48), "length") for n in (49, 50, 63, 64, 65, 96)]
    + [("magic byte %d" % i, patch(good(), i, bytes([good()[i] ^ 0x20])), "magic") for i in range(4)]
    + [("magic zero", patch(good(), 0, bytes(4)), "magic")]
    + [("version %d" % v, patch(good(), 4, bytes([v])), "version") for v in (0, 2, 255)]
    + [("flags 0x%02X" % f, patch(good(), 5, bytes([0x3F | f])), "flags-reserved") for f in (0x40, 0x80, 0xC0)]
    + [("byte %d" % i, patch(good(), i, b"\x01"), "reserved-nonzero") for i in range(42, 48)]
    + [("absent %s byte %d" % (s, i), _absent(s, i, 0x80 if i == LAYOUT[s][1] - 1 and s in F32_SLOTS else 0x01),
        "absent-nonzero") for s in SLOTS for i in range(*LAYOUT[s])]
    + [("age alone", patch(cf.encode(1, 0), 6, b"\x01\x00"), "age-without-periodic"),
       ("age high byte alone", patch(cf.encode(1, 0), 6, b"\x00\x01"), "age-without-periodic"),
       ("age with the hazard alone", patch(cf.encode(1, 0, hazard=1), 6, b"\xff\xff"), "age-without-periodic")]
    + [("%s 0x%08X" % (s, b), patch(good(), LAYOUT[s][0], struct.pack("<I", b)), "not-finite")
       for s in F32_SLOTS for b in NONFINITE]
    + [("hazard %d" % h, patch(good(hazard=0), 41, bytes([h])), "hazard-range") for h in (2, 0x80, 0xFF)]
    + [("seq 0", patch(good(), 8, bytes(8)), "seq-zero"), ("seq 0 empty", patch(cf.encode(1, 0), 8, bytes(8)), "seq-zero")]
)


@pytest.mark.parametrize("name,buf,code", DROP_CASES, ids=[c[0] for c in DROP_CASES])
def test_each_drop_rule_refuses_its_case_alone(name, buf, code):
    assert reasons(buf) == [code], name
    with pytest.raises(cf.FeedDrop) as ei:
        cf.decode(buf)
    assert ei.value.reason == code and ei.value.code == CODES[code] and ei.value.reasons == [code]
    assert cf.result_line(buf) == "drop\t%d" % CODES[code]


def test_the_seq_zero_rule_reads_all_eight_bytes():
    for seq in (1 << 32, 1 << 40, 1 << 63, 0xFFFFFFFF00000000):
        assert reasons(good(seq=seq)) == [], hex(seq)


def test_a_datagram_is_bytes_like_and_an_int_is_refused():
    for bad in (48, None, "x" * 48):
        for fn in (cf.drop_reasons, cf.decode):
            with pytest.raises(TypeError):
                fn(bad)
    assert cf.decode(bytearray(good())).seq == cf.decode(memoryview(good())).seq


def test_a_minus_zero_in_an_absent_slot_is_a_drop_and_a_present_one_is_not():
    assert reasons(patch(good(v=None), 24, b"\x00\x00\x00\x80")) == ["absent-nonzero"]
    assert reasons(good(v=-0.0)) == []


def test_the_hazard_range_rule_reads_a_present_hazard_only():
    assert reasons(patch(good(hazard=None), 41, b"\x02")) == ["absent-nonzero"]
    assert reasons(patch(good(hazard=1), 41, b"\x01")) == []


def test_the_rules_are_checked_in_the_specifications_order():
    e = cf.encode(1, 0)
    hz = cf.encode(1, 0, hazard=0)
    cases = [
        (patch(patch(good(), 0, b"X"), 8, bytes(8)), ["magic", "seq-zero"]),
        (patch(patch(good(), 0, b"X"), 4, b"\x02"), ["magic", "version"]),
        (patch(patch(good(), 4, b"\x02"), 5, b"\x7f"), ["version", "flags-reserved"]),
        (patch(patch(good(), 5, b"\x7f"), 42, b"\x01"), ["flags-reserved", "reserved-nonzero"]),
        (patch(patch(e, 42, b"\x01"), 24, b"\x01"), ["reserved-nonzero", "absent-nonzero"]),
        (patch(patch(e, 24, b"\x01"), 6, b"\x01"), ["absent-nonzero", "age-without-periodic"]),
        (patch(patch(hz, 41, b"\x02"), 6, b"\x01"), ["age-without-periodic", "hazard-range"]),
        (patch(patch(good(), 41, b"\x02"), 24, struct.pack("<I", 0x7F800000)), ["not-finite", "hazard-range"]),
        (patch(patch(good(), 41, b"\x02"), 8, bytes(8)), ["hazard-range", "seq-zero"]),
    ]
    for buf, want in cases:
        assert reasons(buf) == want
        assert cf.result_line(buf) == "drop\t%d" % CODES[want[0]]
    assert reasons(good()[:47]) == ["length"], "a wrong length is the only reason: nothing else is read"


# ============================================================ the backstop

def test_the_backstop_takes_every_periodic_slot_as_absent_above_the_bound_and_keeps_the_hazard():
    at = cf.state_from_feed(cf.decode(good(hazard=1, age_ms=500)))
    assert at.present == (True,) * 6 and at.fresh == (True,) * 6 and at.speed_kmh10 == 360 and at.gear == 3
    for age in (501, 0xFFFF):
        f = cf.decode(good(hazard=1, age_ms=age))
        assert f.flags == 0x3F and f.age_ms == age, "the decode keeps the flags as sent"
        st = cf.state_from_feed(f)
        assert st.present == (False, False, False, False, True, False) and st.fresh == st.present
        assert (st.speed_kmh10, st.ctl_kmh10, st.ax_cms2, st.steer_d10, st.gear, st.needle_kmh10) == (0,) * 6
        assert st.hazard == 1 and st.mode == cf.MODE_LIVE


# ============================================================ the conversions

HAND = [
    # exact ties: 0.125 * 36 = 4.5; 0.375 * 36 = 13.5 -> 14 both ways. The speed goes up, the set speed to the even one
    ("v", 0.125, 5), ("v", 0.375, 14), ("v", 0.625, 23), ("v", 0.875, 32), ("v", -0.125, 5), ("v", -0.375, 14),
    ("ctl_v", 0.125, 4), ("ctl_v", -0.375, 14),
    ("a_x", 0.125, 12), ("a_x", 0.375, 38), ("a_x", -0.125, -12), ("a_x", -0.375, -38),
    ("steer", 0.25, 2), ("steer", 0.75, 8), ("steer", -0.25, -2), ("steer", -0.75, -8),
    # plain values
    ("v", 13.9, 501), ("v", -1.5, 54), ("v", 27.78, 1001), ("a_x", -3.0, -300), ("a_x", 0.1, 10), ("steer", 12.34, 123),
    ("ctl_v", 8.0, 288),
    # -0.0 and the subnormals
    ("v", -0.0, 0), ("a_x", -0.0, 0), ("steer", -0.0, 0), ("ctl_v", -0.0, 0),
    ("v", TINY, 0), ("v", -TINY, 0), ("a_x", TINY, 0), ("a_x", -TINY, 0), ("steer", -TINY, 0), ("ctl_v", TINY, 0),
    # the clamps: the input clamp keeps the product finite, the display clamp bounds the result
    ("v", FLT_MAX, 3000), ("v", -FLT_MAX, 3000), ("ctl_v", FLT_MAX, 3000), ("ctl_v", -FLT_MAX, 3000),
    ("a_x", FLT_MAX, 2000), ("a_x", -FLT_MAX, -2000), ("steer", FLT_MAX, 900), ("steer", -FLT_MAX, -900),
    ("v", 1000.0, 3000), ("a_x", -1000.0, -2000), ("steer", 1000.0, 900), ("steer", -1000.0, -900),
    ("v", 3000 / 36, 3000), ("v", 2999 / 36, 2999), ("v", 3001 / 36, 3000), ("a_x", 20.0, 2000), ("a_x", 20.01, 2000),
    ("a_x", -19.99, -1999), ("steer", 90.0, 900), ("steer", 89.9, 899), ("steer", -90.1, -900),
]


@pytest.mark.parametrize("slot,x,want", HAND, ids=["%s=%r" % (s, x) for s, x, _w in HAND])
def test_each_conversion_by_hand(slot, x, want):
    st = cf.state_from_feed(cf.decode(cf.encode(1, 0, age_ms=1, **{slot: x})))
    assert getattr(st, STATE_FIELD[slot]) == want
    assert ref_conv(slot, f2b(x)) == want, "the reference agrees with the hand case"
    assert st.needle_kmh10 == st.speed_kmh10


def test_the_input_clamp_alone():
    nu = cf.f32_next_up(1000.0)
    nd = cf.f32_next_down(1000.0)
    assert nu > 1000.0 > nd
    for x, want in ((FLT_MAX, 1000.0), (-FLT_MAX, -1000.0), (1000.0, 1000.0), (-1000.0, -1000.0), (nu, 1000.0),
                    (-nu, -1000.0), (nd, nd), (-nd, -nd), (TINY, TINY), (-0.0, -0.0), (0.0, 0.0)):
        assert cf.clamp_input(x) == want, x


def test_the_speed_digits_are_tenths_rounded_up_in_integers():
    assert [cf.speed_digits(k) for k in (0, 1, 9, 10, 11, 990, 991, 2990, 2991, 3000)] == [0, 1, 1, 1, 2, 99, 100, 299, 300, 300]


def shown_speeds():
    """shown-speed.txt's km/h rows (the cockpit app's tests read the same file): the received bits and the number shown."""
    rows = [ln.split("\t") for ln in SHOWN.read_text(encoding="ascii").splitlines() if ln and not ln.startswith("#")]
    return [(int(bits, 16), int(shown)) for bits, _read, unit, shown in rows if unit == "km/h"]


def test_the_shown_speed_is_the_shared_table_s_and_never_below_the_received_one():
    """UN R39, 5.4: 0 <= shown - true <= true / 10 + 4, stepped in the feed's own unit, not in tenths of km/h."""
    rows = shown_speeds()
    assert len(rows) >= 20
    for bits, shown in rows:
        assert cf.speed_digits(cf.speed_kmh10(b2f(bits))) == shown, "%08x" % bits
    for bits in [b for b, _s in rows] + [f2b(k / 700) for k in range(0, 58000, 7)] + [f2b(31.04 / 3.6)]:
        shown, low = cf.speed_digits(cf.speed_kmh10(b2f(bits))), ref_below(bits) * Fraction(36, 10)
        assert low <= shown < low + 1, "%08x" % bits


def test_the_c_state_shows_the_shared_table_s_speeds(driver):
    rows = shown_speeds()
    lines = [cf.encode(k + 1, 0, v=b2f(bits)).hex() for k, (bits, _s) in enumerate(rows)]
    r = subprocess.run([driver, "decode"], input="".join(ln + "\n" for ln in lines), capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    got = [ln.split("\t") for ln in r.stdout.splitlines()]
    assert [(int(g[13]) + 9) // 10 for g in got] == [s for _b, s in rows]
    assert all(g[13] == g[19] for g in got), "the needle is at the same number"


def test_every_ok_vector_and_the_corpus_agree_with_the_fraction_reference():
    bufs = [bytes.fromhex(h) for _n, h, _r in read_vectors()[1]] + corpus()
    n = 0
    for buf in bufs:
        if cf.drop_reasons(buf):
            continue
        assert state_dict(cf.state_from_feed(cf.decode(buf))) == ref_state(buf), buf.hex()
        n += 1
    assert n > 1000


# ============================================================ the vectors

def read_vectors():
    text = VECTORS.read_bytes().decode("ascii")
    lines = text.split("\n")
    assert lines[-1] == "", "the file ends in one newline"
    lines = lines[:-1]
    assert lines[0] == "clfeed-vectors\t1"
    head = dict(ln.split("\t", 1) for ln in lines[1:4])
    assert set(head) == {"codes", "fields", "records"}
    recs = [tuple(ln.split("\t", 2)) for ln in lines[4:]]
    assert int(head["records"]) == len(recs)
    return head, recs


def test_the_committed_vectors_are_what_clfeed_writes_now():
    assert VECTORS.read_bytes() == cf.vectors_text().encode("ascii"), (
        "stale: regenerate with `python3 -B sdv/cluster/clfeed.py vectors tests/fixtures/cluster/feed-v1-vectors.txt`")


def test_the_vector_cli_writes_the_committed_file_and_checks_it(tmp_path):
    cli = [sys.executable, "-B", str(CLUSTER / "clfeed.py")]
    out = tmp_path / "v.txt"
    assert subprocess.run(cli + ["vectors", str(out)], capture_output=True, timeout=120).returncode == 0
    assert out.read_bytes() == VECTORS.read_bytes()
    r = subprocess.run(cli + ["check", str(VECTORS)], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0 and "current" in r.stdout
    stale = tmp_path / "stale.txt"
    stale.write_bytes(VECTORS.read_bytes()[:-1])
    assert subprocess.run(cli + ["check", str(stale)], capture_output=True, timeout=120).returncode == 1
    assert subprocess.run(cli, capture_output=True, timeout=120).returncode == 2


def test_the_vector_cli_leaves_out_as_it_was_when_the_text_cannot_be_made(tmp_path, monkeypatch):
    out = tmp_path / "v.txt"
    out.write_bytes(b"keep\n")

    def boom():
        raise cf.FeedError("stand-in")

    monkeypatch.setattr(cf, "vectors_text", boom)
    with pytest.raises(cf.FeedError):
        cf.main(["vectors", str(out)])
    assert out.read_bytes() == b"keep\n"


def test_the_vector_file_is_ascii_lf_with_unique_names_and_each_result_is_clfeeds():
    raw = VECTORS.read_bytes()
    assert b"\r" not in raw and all(c < 0x80 for c in raw)
    head, recs = read_vectors()
    assert head["codes"] == ",".join("%d=%s" % (v, k) for k, v in CODES.items())
    names = [r[0] for r in recs]
    assert len(set(names)) == len(names) and all(re.fullmatch(r"[a-z0-9][a-z0-9_.+-]*", n) for n in names)
    for name, hexs, result in recs:
        assert re.fullmatch(r"(?:[0-9a-f]{2})*", hexs), name
        assert cf.result_line(bytes.fromhex(hexs)) == result, name


def test_the_vectors_hold_one_of_each_malformed_kind_and_the_order_cases():
    _h, recs = read_vectors()
    firsts = {}
    for _name, hexs, _result in recs:
        rs = cf.drop_reasons(bytes.fromhex(hexs))
        if rs:
            firsts.setdefault(rs[0], []).append(rs)
    assert set(firsts) == set(CODES)
    for code, lists in firsts.items():
        assert [code] in lists, "%s: a vector with that reason alone" % code
    pairs = {tuple(rs[:2]) for lists in firsts.values() for rs in lists if len(rs) > 1}
    for pair in (("magic", "version"), ("version", "flags-reserved"), ("flags-reserved", "reserved-nonzero"),
                 ("reserved-nonzero", "absent-nonzero"), ("absent-nonzero", "age-without-periodic"),
                 ("age-without-periodic", "hazard-range"), ("not-finite", "hazard-range"), ("hazard-range", "seq-zero"),
                 ("magic", "seq-zero")):
        assert pair in pairs, pair
    seqs = {struct.unpack_from("<Q", bytes.fromhex(h), 8)[0] for _n, h, r in recs if r.startswith("ok")}
    assert any(s >> 32 and not s & 0xFFFFFFFF for s in seqs), "an accepted seq whose low word is zero"
    ages = {struct.unpack_from("<H", bytes.fromhex(h), 6)[0] for _n, h, r in recs if r == "drop\t7"}
    assert any(a >> 8 and not a & 0xFF for a in ages), "an age with only its high byte and no periodic slot"
    assert ("absent-nonzero", "not-finite") in pairs
    lengths = {len(bytes.fromhex(h)) for _n, h, r in recs if r == "drop\t1"}
    assert {0, 47, 49, 64} <= lengths
    absent = {(s, i) for _n, h, r in recs if r == "drop\t6" for s in SLOTS for i in range(*LAYOUT[s])
              if not bytes.fromhex(h)[5] & FLAG[s] and bytes.fromhex(h)[i]}
    assert absent == {(s, i) for s in SLOTS for i in range(*LAYOUT[s])}, "each byte of each absent slot"
    nonfinite = {(s, struct.unpack_from("<I", bytes.fromhex(h), LAYOUT[s][0])[0]) for _n, h, r in recs if r == "drop\t8"
                 for s in F32_SLOTS if bytes.fromhex(h)[5] & FLAG[s]}
    assert {(s, b) for s in F32_SLOTS for b in NONFINITE} <= nonfinite


def _ok_vectors():
    out = []
    for name, hexs, _result in read_vectors()[1]:
        buf = bytes.fromhex(hexs)
        if not cf.drop_reasons(buf):
            out.append((name, buf))
    return out


def _alone(buf, slot):
    """The bits of `slot` when it is the only f32 slot present and the backstop keeps it, else None."""
    flags, age = buf[5], struct.unpack_from("<H", buf, 6)[0]
    if age > 500 or not flags & FLAG[slot] or any(flags & FLAG[s] for s in F32_SLOTS if s != slot):
        return None
    return struct.unpack_from("<I", buf, LAYOUT[slot][0])[0]


def test_the_vectors_hold_the_edge_vectors_of_each_f32_input():
    ok = _ok_vectors()
    nu = f2b(cf.f32_next_up(1000.0))
    edges = {FLT_MAX_BITS, FLT_MAX_BITS | 1 << 31, TINY_BITS, TINY_BITS | 1 << 31, f2b(1000.0), f2b(-1000.0), nu,
             nu | 1 << 31}
    for slot in F32_SLOTS:
        seen = {_alone(buf, slot) for _n, buf in ok}
        assert edges <= seen, (slot, sorted(edges - seen))


def test_the_vectors_hold_ties_and_double_rounding_cases_of_each_conversion():
    ok = _ok_vectors()
    for slot in F32_SLOTS:
        kinds = set()
        for _n, buf in ok:
            bits = _alone(buf, slot)
            if bits is None:
                continue
            x = Fraction(b2f(bits))
            if abs(x) > IN_ABS_MAX:
                continue
            exact = (abs(x) if ABSOLUTE[slot] else x) * FACTOR[slot]
            p = ref_f32(exact)
            if p.denominator != 2:
                continue
            if exact == p:
                kinds.add("exact-up" if round(p) > p else "exact-down")     # half to even, up or down in value
            elif round(exact) != round(p):
                kinds.add("double")                  # rounding the exact product would differ from one binary32 rounding
        assert {"exact-up", "exact-down", "double"} <= kinds, (slot, kinds)
        if not ABSOLUTE[slot]:
            negs = [b for _n, buf in ok for b in [_alone(buf, slot)]
                    if b is not None and b >> 31 and -IN_ABS_MAX <= b2f(b) < 0]
            assert any(ref_f32(Fraction(b2f(b)) * FACTOR[slot]).denominator == 2 for b in negs), slot


def test_the_vectors_hold_the_backstop_bound_and_the_display_clamps_edges():
    ok = _ok_vectors()
    ages = {struct.unpack_from("<H", buf, 6)[0] for _n, buf in ok if buf[5] & 0x10 and buf[5] & 0x2F}
    assert {500, 501, 0xFFFF} <= ages
    for slot in F32_SLOTS:
        lo, hi = DISPLAY[slot]
        un = {ref_unclamped(slot, b) for _n, buf in ok for b in [_alone(buf, slot)] if b is not None}
        assert {hi - 1, hi, hi + 1} <= un, slot
        if lo < 0:
            assert {lo + 1, lo, lo - 1} <= un, slot


# ============================================================ the package's own rule

CL1A_FILES = frozenset({"clfeed.py", "cl_state.h", "cl_feed.h", "cl_feed.c", "README.md"})


def cluster_dir_problems(names):
    """What the feed's rule finds wrong with the names in sdv/cluster: each of the feed's five files that is missing, and an
    __init__.py. Any other file is none (the feeder, the renderer, the feed step and cluster-sim live there
    too)."""
    return sorted(CL1A_FILES - set(names)) + (["__init__.py"] if "__init__.py" in names else [])


def test_the_cluster_dir_rule_takes_a_later_package_s_files_and_refuses_an_init():
    assert cluster_dir_problems(CL1A_FILES) == []
    assert cluster_dir_problems(CL1A_FILES | {"cl_render.c", "cl_render.h", "feed.py", "cluster_sim.c"}) == []
    assert cluster_dir_problems(CL1A_FILES | {"__init__.py"}) == ["__init__.py"]
    assert cluster_dir_problems(CL1A_FILES - {"cl_feed.c"}) == ["cl_feed.c"]


def test_sdv_cluster_holds_feed_files_and_no_init_and_clfeed_imports_the_standard_library_only():
    names = {p.name for p in CLUSTER.iterdir() if p.name != "__pycache__"}
    assert cluster_dir_problems(names) == [], "the feed's five files and no __init__.py"
    stdlib = set(sys.stdlib_module_names) if hasattr(sys, "stdlib_module_names") else None
    tree = ast.parse((CLUSTER / "clfeed.py").read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            mods = [a.name.split(".")[0] for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            assert not node.level, "a relative import, though sdv/cluster is no package"
            mods = [(node.module or "").split(".")[0]]
        else:
            continue
        for m in mods:
            assert m == "__future__" or stdlib is None or m in stdlib, m


def _comment_words(path):
    """The words of a C file's first comment as one line, its leading stars and line breaks taken out."""
    text = path.read_text(encoding="ascii")
    body = text[text.index("/*") + 2:text.index("*/")]
    return " ".join(w for ln in body.split("\n") for w in re.sub(r"^\s*\*", "", ln).split())


def test_cl_state_h_says_when_the_needle_and_the_hazard_telltale_are_drawn():
    """cl_state.h is what the renderer draws from; the cluster never draws a zero it did not receive. A datagram over
    the backstop is live with the speed not fresh and needle_kmh10 at 0, so the needle goes by the speed's freshness and
    the mode; the hazard telltale goes by presence and the mode, with no STALE_MS (the hazard's own rule)."""
    over = cf.state_from_feed(cf.decode(good(hazard=1, age_ms=501)))
    v = SLOTS.index("v")
    assert over.mode == cf.MODE_LIVE and not over.fresh[v] and over.needle_kmh10 == 0, "the case the needle's rule is for"
    words = _comment_words(CLUSTER / "cl_state.h")
    for rule in ("A periodic value is drawn only while its slot is fresh",
                 "The needle is drawn only while fresh[CL_SLOT_V] is 1 and the mode is CL_MODE_LIVE, and is hidden "
                 "otherwise",
                 "the hazard telltale follows hazard while present[CL_SLOT_HAZARD] is 1 and the mode is CL_MODE_LIVE, "
                 "and is not known otherwise"):
        assert rule in words, rule
    assert "A value is drawn only while its slot is fresh" not in words, "the hazard goes by presence, not freshness"


def test_the_readme_says_when_the_needle_and_the_hazard_telltale_are_drawn():
    words = " ".join((CLUSTER / "README.md").read_text(encoding="utf-8").split())
    for rule in ("A periodic slot's value is drawn only while `fresh[slot]` is 1",
                 "The needle is drawn only while `fresh[CL_SLOT_V]` is 1 and the mode is live, and is hidden otherwise",
                 "The hazard telltale follows `hazard` while `present[CL_SLOT_HAZARD]` is 1 and the mode is live, "
                 'and is "--" in grey otherwise'):
        assert rule in words, rule


def test_the_c_includes_c99_standard_headers_and_its_own_only():
    allowed = {"<stdint.h>", "<stddef.h>", "<string.h>", "<math.h>", '"cl_state.h"', '"cl_feed.h"'}
    for name in ("cl_state.h", "cl_feed.h", "cl_feed.c"):
        text = (CLUSTER / name).read_text(encoding="ascii")
        incs = set(re.findall(r'^\s*#\s*include\s+(\S+)', text, re.M))
        assert incs and incs <= allowed, (name, incs - allowed)


def ci_mypy_paths():
    """The paths tooling.yml's one mypy command checks (the command and its continued lines), in its order."""
    lines = TOOLING.read_text(encoding="utf-8").split("\n")
    start = next(i for i, ln in enumerate(lines) if ln.strip().startswith("mypy --no-incremental"))
    words = []
    for ln in lines[start:]:
        words += ln.strip().rstrip("\\").split()
        if not ln.rstrip().endswith("\\"):
            break
    return [w for w in words if w == "tests" or w.startswith(("scripts/", "sdv/"))]


def test_ci_s_mypy_checks_sdv_cluster_and_no_other_module_there_is_named_clfeed():
    paths = ci_mypy_paths()
    assert "sdv/cluster" in paths and "tests" in paths, paths
    others = set()
    for rel in paths:
        if rel != "sdv/cluster":
            p = REPO / rel
            others |= {p.stem} if p.suffix == ".py" else {q.stem for q in p.rglob("*.py")}
    assert "clfeed" not in others


def test_every_file_of_the_package_is_lf_only():
    for p in sorted(CLUSTER.iterdir()) + [VECTORS, Path(__file__)]:
        if p.is_file():
            assert b"\r" not in p.read_bytes(), p.name


# ============================================================ the C decoder

CFLAGS = ("-std=c99", "-Wall", "-Wextra", "-ffp-contract=off")       # the design's
STRICT = ("-Werror", "-Wpedantic")

# The driver: `decode` reads one hex datagram per line on stdin and prints clfeed.result_line's text for it; `consts`
# prints the headers' constants. A drop that wrote to the caller's cl_feed prints `drop-wrote` instead of `drop`.
DRIVER_C = r"""
#include <fenv.h>
#include <inttypes.h>
#include <stdio.h>
#include <string.h>
#include "cl_feed.h"
#include "cl_state.h"

static int hexdigit(int c)
{
	if (c >= '0' && c <= '9')
		return c - '0';
	if (c >= 'a' && c <= 'f')
		return c - 'a' + 10;
	return -1;
}

static uint32_t fbits(float f)
{
	uint32_t b;
	memcpy(&b, &f, sizeof b);
	return b;
}

static void consts(void)
{
	printf("CL_FEED_MAGIC %s\n", CL_FEED_MAGIC);
	printf("CL_FEED_VERSION %d\nCL_FEED_BYTES %d\nCL_FEED_PORT %d\n", CL_FEED_VERSION, CL_FEED_BYTES, CL_FEED_PORT);
	printf("CL_FEED_AGE_MAX_MS %d\nCL_FEED_AGE_SATURATED %d\n", CL_FEED_AGE_MAX_MS, CL_FEED_AGE_SATURATED);
	printf("CL_IN_ABS_MAX %.9g\n", (double)CL_IN_ABS_MAX);
	printf("CL_SPEED_KMH10_MAX %d\nCL_CTL_KMH10_MAX %d\n", CL_SPEED_KMH10_MAX, CL_CTL_KMH10_MAX);
	printf("CL_AX_CMS2_ABS_MAX %d\nCL_STEER_D10_ABS_MAX %d\n", CL_AX_CMS2_ABS_MAX, CL_STEER_D10_ABS_MAX);
	printf("CL_SLOT_V %d\nCL_SLOT_AX %d\nCL_SLOT_STEER %d\n", CL_SLOT_V, CL_SLOT_AX, CL_SLOT_STEER);
	printf("CL_SLOT_GEAR %d\nCL_SLOT_HAZARD %d\nCL_SLOT_CTL_V %d\n", CL_SLOT_GEAR, CL_SLOT_HAZARD, CL_SLOT_CTL_V);
	printf("CL_SLOT_COUNT %d\n", CL_SLOT_COUNT);
	printf("CL_F_V %d\nCL_F_AX %d\nCL_F_STEER %d\n", CL_F_V, CL_F_AX, CL_F_STEER);
	printf("CL_F_GEAR %d\nCL_F_HAZARD %d\nCL_F_CTL_V %d\n", CL_F_GEAR, CL_F_HAZARD, CL_F_CTL_V);
	printf("CL_F_PERIODIC %d\nCL_F_RESERVED %d\n", CL_F_PERIODIC, CL_F_RESERVED);
	printf("CL_FEED_OK %d\nCL_DROP_LENGTH %d\nCL_DROP_MAGIC %d\n", CL_FEED_OK, CL_DROP_LENGTH, CL_DROP_MAGIC);
	printf("CL_DROP_VERSION %d\nCL_DROP_FLAGS %d\n", CL_DROP_VERSION, CL_DROP_FLAGS);
	printf("CL_DROP_RESERVED %d\nCL_DROP_ABSENT %d\n", CL_DROP_RESERVED, CL_DROP_ABSENT);
	printf("CL_DROP_AGE %d\nCL_DROP_NONFINITE %d\n", CL_DROP_AGE, CL_DROP_NONFINITE);
	printf("CL_DROP_HAZARD %d\nCL_DROP_SEQ_ZERO %d\nCL_DROP_COUNT %d\n", CL_DROP_HAZARD, CL_DROP_SEQ_ZERO, CL_DROP_COUNT);
	printf("CL_MODE_NO_DATA %d\nCL_MODE_LIVE %d\n", CL_MODE_NO_DATA, CL_MODE_LIVE);
}

int main(int argc, char **argv)
{
	static char line[1024];
	unsigned char buf[256];

	if (argc == 2 && strcmp(argv[1], "consts") == 0) {
		consts();
		return 0;
	}
	if (argc != 2 || strcmp(argv[1], "decode") != 0)
		return 2;
	while (fgets(line, sizeof line, stdin)) {
		size_t n = strlen(line), i, len;
		cl_feed f, poison;
		cl_state s;
		char pr[CL_SLOT_COUNT + 1], fr[CL_SLOT_COUNT + 1];
		int rc;

		if (n == 0 || line[n - 1] != '\n')
			return 3;
		line[--n] = '\0';
		if (n % 2 != 0 || n / 2 > sizeof buf)
			return 3;
		len = n / 2;
		for (i = 0; i < len; i++) {
			int hi = hexdigit(line[2 * i]), lo = hexdigit(line[2 * i + 1]);
			if (hi < 0 || lo < 0)
				return 3;
			buf[i] = (unsigned char)(hi * 16 + lo);
		}
		memset(&f, 0xA5, sizeof f);
		memcpy(&poison, &f, sizeof f);
		rc = cl_feed_decode(buf, len, &f);
		if (rc != CL_FEED_OK) {
			printf("%s\t%d\n", memcmp(&f, &poison, sizeof f) != 0 ? "drop-wrote" : "drop", rc);
			continue;
		}
		memset(&s, 0xA5, sizeof s);
		feclearexcept(FE_ALL_EXCEPT);
		cl_state_from_feed(&f, &s);
		if (fetestexcept(FE_INVALID | FE_OVERFLOW)) {
			printf("fpe\n");
			continue;
		}
		for (i = 0; i < CL_SLOT_COUNT; i++) {
			pr[i] = (char)('0' + s.present[i]);
			fr[i] = (char)('0' + s.fresh[i]);
		}
		pr[CL_SLOT_COUNT] = fr[CL_SLOT_COUNT] = '\0';
		printf("ok\t%02x\t%u\t%016" PRIx64 "\t%016" PRIx64 "\t%08" PRIx32 "\t%08" PRIx32 "\t%08" PRIx32 "\t%08" PRIx32
			"\t%d\t%u\t%s\t%s\t%ld\t%ld\t%ld\t%ld\t%d\t%u\t%ld\t%u\n",
			(unsigned)f.flags, (unsigned)f.age_ms, f.seq, f.mono_ns, fbits(f.v), fbits(f.a_x), fbits(f.steer),
			fbits(f.ctl_v), (int)f.gear, (unsigned)f.hazard, pr, fr, (long)s.speed_kmh10, (long)s.ctl_kmh10,
			(long)s.ax_cms2, (long)s.steer_d10, (int)s.gear, (unsigned)s.hazard, (long)s.needle_kmh10,
			(unsigned)s.mode);
	}
	return 0;
}
"""

# cl_state's fields as cl_state.h defines them, with the types sdv/cluster gives them: each line fails to compile under -Werror
# when a field is missing or of another type (the renderer includes cl_state.h).
INTERFACE_C = r"""
#include <stddef.h>
#include <stdint.h>
#include "cl_state.h"
#include "cl_feed.h"

typedef char cl_slot_count_is_six[CL_SLOT_COUNT == 6 ? 1 : -1];

int cl_interface_check(void);

int cl_interface_check(void)
{
	cl_state s;
	cl_feed f;
	uint8_t (*present)[CL_SLOT_COUNT] = &s.present;
	uint8_t (*fresh)[CL_SLOT_COUNT] = &s.fresh;
	int32_t *speed = &s.speed_kmh10, *ctl = &s.ctl_kmh10, *ax = &s.ax_cms2, *steer = &s.steer_d10;
	int8_t *gear = &s.gear;
	uint8_t *hazard = &s.hazard;
	int32_t *needle = &s.needle_kmh10;
	uint8_t *mode = &s.mode;
	uint8_t *fflags = &f.flags;
	uint16_t *fage = &f.age_ms;
	uint64_t *fseq = &f.seq, *fmono = &f.mono_ns;
	float *fv = &f.v, *fax = &f.a_x, *fsteer = &f.steer, *fctl = &f.ctl_v;
	int8_t *fgear = &f.gear;
	uint8_t *fhazard = &f.hazard;
	int (*dec)(const unsigned char *, size_t, cl_feed *) = cl_feed_decode;
	void (*conv)(const cl_feed *, cl_state *) = cl_state_from_feed;

	(void)present; (void)fresh; (void)speed; (void)ctl; (void)ax; (void)steer; (void)gear; (void)hazard;
	(void)needle; (void)mode; (void)fflags; (void)fage; (void)fseq; (void)fmono; (void)fv; (void)fax; (void)fsteer;
	(void)fctl; (void)fgear; (void)fhazard; (void)dec; (void)conv;
	return 0;
}
"""


def _missing(what):
    """An input is not there: skip, or fail under SDV_REQUIRE_GEN=1 (read strictly: 1, or off)."""
    value = os.environ.get(REQUIRE_ENV)
    if value == "1":
        pytest.fail("%s=1 and an input of the cluster feed tests is missing: %s" % (REQUIRE_ENV, what), pytrace=False)
    if value not in (None, "", "0"):
        pytest.fail("%s is %r: it is 1, or unset (a mistyped switch must not read as off)" % (REQUIRE_ENV, value),
                    pytrace=False)
    pytest.skip(what)


def _gcc():
    gcc = shutil.which("gcc")
    if gcc is None or not sys.platform.startswith("linux"):
        _missing("needs gcc on Linux: runs in WSL and in CI's tooling job")
    return gcc


def _compile(args):
    return subprocess.run(args, capture_output=True, text=True, timeout=300)


@pytest.fixture(scope="module", params=["-O0", "-O2"])
def driver(request, tmp_path_factory):
    gcc = _gcc()
    d = tmp_path_factory.mktemp("clfeed" + request.param[1:])
    src = d / "driver.c"
    src.write_text(DRIVER_C, encoding="ascii")
    out = d / "driver"
    r = _compile([gcc, *CFLAGS, *STRICT, request.param, "-I", str(CLUSTER), "-o", str(out), str(src),
                  str(CLUSTER / "cl_feed.c"), "-lm"])
    assert r.returncode == 0, r.stderr
    return str(out)


def run_driver(driver, bufs):
    r = subprocess.run([driver, "decode"], input="".join(b.hex() + "\n" for b in bufs), capture_output=True, text=True,
                       timeout=300)
    assert r.returncode == 0 and not r.stderr, (r.returncode, r.stderr)
    out = r.stdout.split("\n")
    assert out[-1] == "" and len(out) == len(bufs) + 1
    return out[:-1]


def test_the_c_decoder_agrees_with_every_vector(driver):
    _h, recs = read_vectors()
    got = run_driver(driver, [bytes.fromhex(h) for _n, h, _r in recs])
    bad = [(n, r, g) for (n, _h, r), g in zip(recs, got) if r != g]
    assert not bad, "%d of %d vectors differ, first: %r" % (len(bad), len(recs), bad[:3])


POOL = (0x00000000, 0x80000000, TINY_BITS, TINY_BITS | 1 << 31, FLT_MAX_BITS, FLT_MAX_BITS | 1 << 31, f2b(1000.0),
        f2b(-1000.0), f2b(1000.0) + 1, f2b(-1000.0) + 1, f2b(1000.0) - 1, f2b(0.125), f2b(0.375), f2b(0.25), f2b(0.75),
        f2b(-0.125), f2b(83.33333), f2b(20.0), f2b(90.0)) + NONFINITE


def _f32slot(rng, flags, bit):
    if not flags & bit:
        return 0
    r = rng.random()
    if r < 0.3:
        return rng.choice(POOL)
    if r < 0.55:
        return f2b(rng.uniform(-100.0, 100.0))
    if r < 0.8:
        return f2b(rng.uniform(-3000.0, 3000.0))
    return rng.getrandbits(32)


def corpus(n=4000, seed=7190):
    """Seeded datagrams: honest, patched and malformed, every slot pattern, ties, edges and non-finite bits among them."""
    rng = random.Random(seed)
    out = []
    for _ in range(n):
        flags = rng.randrange(64)
        if rng.random() < 0.03:
            flags |= rng.choice((0x40, 0x80, 0xC0))
        v, ax, st, ctl = (_f32slot(rng, flags, bit) for bit in (0x01, 0x02, 0x04, 0x20))
        gear = rng.randrange(-128, 128) if flags & 0x08 else 0
        hz = rng.choice((0, 1, 0, 1, 2, 255)) if flags & 0x10 else 0
        if flags & 0x2F:
            age = rng.choice((0, 1, 40, 499, 500, 501, 0xFFFF, rng.randrange(65536)))
        else:
            age = 0 if rng.random() < 0.9 else rng.randrange(1, 65536)
        seq = rng.choice((1, (1 << 64) - 1, rng.getrandbits(64), rng.getrandbits(64)))
        if rng.random() < 0.02:
            seq = 0
        d = bytearray(WIRE.pack(b"QCF1", 1, flags, age, seq, rng.getrandbits(64), v, ax, st, ctl, gear, hz, bytes(6)))
        r = rng.random()
        if r < 0.05:
            d[rng.randrange(48)] = rng.randrange(256)
        elif r < 0.07:
            d = d[:rng.randrange(48)]
        elif r < 0.08:
            d += bytes(rng.randrange(1, 17))
        out.append(bytes(d))
    return out


def test_the_corpus_reaches_every_drop_rule_and_acceptance():
    seen = {(cf.drop_reasons(b) or ["ok"])[0] for b in corpus()}
    assert seen == set(CODES) | {"ok"}, sorted(seen)


def test_the_c_decoder_agrees_with_clfeed_on_the_seeded_corpus(driver):
    bufs = corpus()
    got = run_driver(driver, bufs)
    bad = [(b.hex(), cf.result_line(b), g) for b, g in zip(bufs, got) if cf.result_line(b) != g]
    assert not bad, "%d of %d differ, first: %r" % (len(bad), len(bufs), bad[:3])


def test_the_headers_constants_are_clfeeds(driver):
    r = subprocess.run([driver, "consts"], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    got = dict(ln.split(" ", 1) for ln in r.stdout.strip().split("\n"))
    want = {
        "CL_FEED_MAGIC": cf.MAGIC.decode("ascii"), "CL_FEED_VERSION": cf.VERSION, "CL_FEED_BYTES": cf.FEED_BYTES,
        "CL_FEED_PORT": cf.PORT, "CL_FEED_AGE_MAX_MS": cf.FEED_AGE_MAX_MS, "CL_FEED_AGE_SATURATED": cf.AGE_SATURATED,
        "CL_IN_ABS_MAX": "%g" % cf.IN_ABS_MAX, "CL_SPEED_KMH10_MAX": cf.SPEED_KMH10_MAX,
        "CL_CTL_KMH10_MAX": cf.CTL_KMH10_MAX, "CL_AX_CMS2_ABS_MAX": cf.AX_CMS2_ABS_MAX,
        "CL_STEER_D10_ABS_MAX": cf.STEER_D10_ABS_MAX, "CL_SLOT_COUNT": len(SLOTS),
        "CL_F_PERIODIC": cf.F_PERIODIC, "CL_F_RESERVED": cf.F_RESERVED, "CL_FEED_OK": 0,
        "CL_DROP_COUNT": len(CODES) + 1, "CL_MODE_NO_DATA": cf.MODE_NO_DATA, "CL_MODE_LIVE": cf.MODE_LIVE,
    }
    for i, s in enumerate(SLOTS):
        c = {"v": "V", "a_x": "AX", "steer": "STEER", "gear": "GEAR", "hazard": "HAZARD", "ctl_v": "CTL_V"}[s]
        want["CL_SLOT_" + c] = i
        want["CL_F_" + c] = FLAG[s]
    for k, c in (("length", "LENGTH"), ("magic", "MAGIC"), ("version", "VERSION"), ("flags-reserved", "FLAGS"),
                 ("reserved-nonzero", "RESERVED"), ("absent-nonzero", "ABSENT"), ("age-without-periodic", "AGE"),
                 ("not-finite", "NONFINITE"), ("hazard-range", "HAZARD"), ("seq-zero", "SEQ_ZERO")):
        want["CL_DROP_" + c] = CODES[k]
    assert got == {k: str(v) for k, v in want.items()}


def test_cl_state_has_the_fields_and_types_the_specification_fixes_and_each_header_compiles_alone(tmp_path):
    gcc = _gcc()
    src = tmp_path / "iface.c"
    src.write_text(INTERFACE_C, encoding="ascii")
    r = _compile([gcc, *CFLAGS, *STRICT, "-I", str(CLUSTER), "-c", "-o", str(tmp_path / "iface.o"), str(src)])
    assert r.returncode == 0, r.stderr
    for h in ("cl_state.h", "cl_feed.h"):
        one = tmp_path / ("alone-" + h.replace(".h", ".c"))
        one.write_text('#include "%s"\n#include "%s"\nint cl_alone;\n' % (h, h), encoding="ascii")
        r = _compile([gcc, *CFLAGS, *STRICT, "-I", str(CLUSTER), "-c", "-o", str(tmp_path / "alone.o"), str(one)])
        assert r.returncode == 0, (h, r.stderr)
    body = re.search(r"typedef struct cl_state \{(.*?)\} cl_state;", (CLUSTER / "cl_state.h").read_text(encoding="ascii"),
                     re.S)
    assert body, "cl_state is a typedef'd struct"
    fields = re.findall(r"\b(\w+)(?:\[\w+\])?;", re.sub(r"/\*.*?\*/", "", body.group(1), flags=re.S))
    assert fields == ["present", "fresh", "speed_kmh10", "ctl_kmh10", "ax_cms2", "steer_d10", "gear", "hazard",
                      "needle_kmh10", "mode",
                      # the extension family, the feed v2's slots, after v1's fields (tests/test_sdv_cluster_feed2.py)
                      "xpresent", "xfresh", "ay_cms2", "odo_km", "trip_hm", "range_km", "temp_c", "engage", "takeover",
                      "takeover_s"]


def test_cl_feed_h_states_cl_state_from_feed_s_precondition():
    words = " ".join(re.sub(r"\n\s*\*", " ", (CLUSTER / "cl_feed.h").read_text(encoding="ascii")).split())
    assert "feed must be one cl_feed_decode filled (its f32 fields finite); for any other the result is unspecified" \
        in words
