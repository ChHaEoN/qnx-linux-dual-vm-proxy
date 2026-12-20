"""Instrument cluster link: the QCS1 state record and the link rules in Python and in C (sdv/cluster).

What is tested, and how:

- The record: 72 bytes, little-endian, at the offsets of the design's table, written out here; the magic `QCS1`,
  version 1, the mode byte, the present and fresh bits b0..b5 (CL_SLOT_*) with b6 and b7 zero, the u64 seq and the
  guest's ms, the five i32 values, the i8 gear, the hazard byte and bytes 46..71 zero. The encoder writes what it is given
  (the guest's cl_state as it is); the check refuses.
- The refusal rules, each by hand cases built here: a length other than 72, each byte of the magic, the version, a mode
  other than 0 or 1, b6 and b7 of the present and of the fresh byte, each byte of 46..71, each value one beyond each end of
  its cl_state.h display range (speed and ctl 0..max, ax and steer +-max), the needle outside 0..CL_SPEED_KMH10_MAX, a
  hazard byte other than 0 or 1; each bound itself accepted, every int8 gear accepted, and the order of the rules.
- The link rules, on a fake clock, by scenarios whose outcomes are written here by hand: the stale rule (live before
  LINK_STALE_MS, the zeroed cl_state at it, never the last values), the UDP form's order rule (a seq not above the last
  refused, accepted after LINK_RESTART_MS at the bound and not before), a refused record refreshing nothing, and the
  shmem form's sequence lock (an odd counter, unequal counters forced by the reader's hook, a counter equal to the last
  taken, the first counter a receiver meets seen and not drawn, so a record left by a dead writer is never drawn, a
  record whose seq is not its counter refused, a writer restart that resets the counter, the zeroed region). Each
  scenario's line holds, per event, the code, the mode, the speed and whether the whole state is the zeroed cl_state or
  the whole state of the record last accepted, then the counters by code.
- The vectors: tests/fixtures/cluster/qcs1-vectors.txt is what cllink.vectors_text() writes now; it holds encodes of
  states, one record per refusal rule and edge, and the scenarios, each scenario row equal to its hand row here.
- The C: sdv/cluster/cl_link.c, built by gcc with the design's flags (-std=c99 -Wall -Wextra -ffp-contract=off) and
  no warning, alone with -Werror -Wpedantic at -O0 and -O2, and with a driver written here (its test hooks on) at -O0, -O2
  and under the sanitizers where gcc links them. It agrees with cllink on every encode, record and scenario, byte for byte
  of the driver's lines (the scenarios' counters and whole-state marks included); a refusal leaves the caller's record as
  it was; any non-zero present or fresh flag is written as its bit; the header's constants are cllink's. The sequence
  lock runs across two processes on a POSIX shared-memory stand-in: the zeroed region seen and not drawn, a record taken
  whole, a counter equal to the last taken refused, unequal counters forced by the reader's hook, an odd counter met by a
  read from the writer's hook, and a stress run in which every record taken is one the writer wrote. Where
  aarch64-linux-gnu-gcc is on the PATH (never required), the counter's acquire and release instructions are held in the
  writer's and the reader's assembly, compiled only.
- The package's rules: cllink imports the standard library only; cl_link.c includes the C library's headers and its own
  only, and calls no socket, shared-memory, clock, signal or Screen function; its hooks are empty unless a build defines
  them, and the reader's hook runs after its copy of the record (a hook that writes the record without moving the
  counter leaves the copy whole); the Makefile names cl_link.c in its own variable alone, which qnx-cluster's sources
  take and cluster-sim's do not; no other module in CI's mypy paths is named cllink; every file is ASCII with LF only.

Nothing here is a result: every value is the design's, a design value of sdv/cluster or a hand case.

What this does NOT show: the guest loop or the host's drawing, the vdev-shmem region under the QNX Hypervisor
(its attach from the host and its caching attributes are not checked here), anything of the QNX build (nothing here
builds with qcc or runs on QNX or on aarch64), the memory ordering on aarch64 (the two-process run is on the PC's
x86_64; the assembly check reads instructions, it runs nothing), any timing, and any safety property: the link's checks
are input validation, not integrity protection, and the cluster judges nothing.

The Python half needs only the standard library. The C half needs gcc on Linux (WSL Ubuntu-24.04 or CI's tooling job);
without it those tests skip, and under SDV_REQUIRE_GEN=1 they fail instead.
"""
import ast
import os
import re
import shutil
import struct
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
CLUSTER = REPO / "sdv" / "cluster"
VECTORS = HERE / "fixtures" / "cluster" / "qcs1-vectors.txt"
TOOLING = REPO / ".github" / "workflows" / "tooling.yml"
REQUIRE_ENV = "SDV_REQUIRE_GEN"

_saved = sys.dont_write_bytecode
sys.dont_write_bytecode = True
if str(CLUSTER) not in sys.path:
    sys.path.insert(0, str(CLUSTER))
import cllink as cl  # noqa: E402

sys.dont_write_bytecode = _saved

# The design's table, written out here.
LAYOUT = {"magic": (0, 4), "version": (4, 5), "mode": (5, 6), "present": (6, 7), "fresh": (7, 8), "seq": (8, 16),
          "mono": (16, 24), "speed": (24, 28), "ctl": (28, 32), "ax": (32, 36), "steer": (36, 40), "needle": (40, 44),
          "gear": (44, 45), "hazard": (45, 46), "zero": (46, 72)}
WIRE = struct.Struct("<4sBBBBQQiiiiibB26s")
CODES = {"length": 1, "magic": 2, "version": 3, "mode": 4, "bits-reserved": 5, "reserved-nonzero": 6, "range": 7,
         "needle": 8, "hazard": 9, "order": 10, "busy": 11, "torn": 12, "same": 13, "seq": 14}
# The display ranges as cl_state.h has them (read below) and the field each one bounds.
RANGE_FIELDS = (("speed", "speed_kmh10", 0, "CL_SPEED_KMH10_MAX"), ("ctl", "ctl_kmh10", 0, "CL_CTL_KMH10_MAX"),
                ("ax", "ax_cms2", -1, "CL_AX_CMS2_ABS_MAX"), ("steer", "steer_d10", -1, "CL_STEER_D10_ABS_MAX"),
                ("needle", "needle_kmh10", 0, "CL_SPEED_KMH10_MAX"))


def _defines(name):
    text = (CLUSTER / name).read_text(encoding="ascii")
    return {m.group(1): int(m.group(2)) for m in re.finditer(r"^#define\s+(\w+)\s+\(?(-?\d+)\)?", text, re.M)}


STATE_H = _defines("cl_state.h")
STEP_STALE_MS = _defines("cl_step.h")["CL_STALE_MS"]


def bounds(field):
    """The field's accepted range: (lo, hi) from cl_state.h."""
    for name, _attr, sign, macro in RANGE_FIELDS:
        if name == field:
            hi = STATE_H[macro]
            return (0 if sign == 0 else -hi), hi
    raise KeyError(field)


def live(**kw):
    """A live state with every slot present and fresh and in-range values, any field overridden."""
    base = dict(present=(1,) * 6, fresh=(1,) * 6, speed_kmh10=1234, ctl_kmh10=1300, ax_cms2=-150, steer_d10=45,
                gear=3, hazard=1, needle_kmh10=1200, mode=1)
    base.update(kw)
    return cl.State(**base)


def rec(state=None, seq=7, mono_ms=4242):
    return cl.Rec(state=live() if state is None else state, seq=seq, mono_ms=mono_ms)


def good(**kw):
    return cl.encode(rec(live(**kw)))


def patch(buf, off, data):
    b = bytearray(buf)
    b[off:off + len(data)] = data
    return bytes(b)


# ============================================================ the record

def test_the_constants_are_the_specifications_design_values():
    assert (cl.MAGIC, cl.VERSION, cl.LINK_BYTES) == (b"QCS1", 1, 72)
    assert (cl.SHM_BYTES, cl.SHM_RECORD) == (80, 8)
    assert cl.PORT == 7192
    assert (cl.LINK_STALE_MS, cl.LINK_RESTART_MS) == (500, 1000)
    assert cl.CODES == CODES and cl.REFUSE_CODES == {k: v for k, v in CODES.items() if v <= 9}
    for _name, _attr, _sign, macro in RANGE_FIELDS:
        assert getattr(cl, macro[3:]) == STATE_H[macro], macro
    assert (cl.MODE_NO_DATA, cl.MODE_LIVE) == (STATE_H["CL_MODE_NO_DATA"], STATE_H["CL_MODE_LIVE"])
    assert STATE_H["CL_SLOT_COUNT"] == 6 and STEP_STALE_MS == 500


def test_the_layout_is_the_specifications_table():
    st = live(speed_kmh10=2999, ctl_kmh10=17, ax_cms2=-1999, steer_d10=-899, needle_kmh10=3, gear=-2, hazard=1,
              present=(1, 0, 1, 0, 1, 1), fresh=(0, 1, 1, 0, 0, 1), mode=1)
    b = cl.encode(cl.Rec(state=st, seq=0x0102030405060708, mono_ms=0x1112131415161718))
    assert len(b) == 72 and sum(hi - lo for lo, hi in LAYOUT.values()) == 72
    magic, ver, mode, pres, fresh, seq, mono, speed, ctl, ax, steer, needle, gear, hazard, zero = WIRE.unpack(b)
    assert (magic, ver, mode) == (b"QCS1", 1, 1)
    assert (pres, fresh) == (0b110101, 0b100110)
    assert (seq, mono) == (0x0102030405060708, 0x1112131415161718)
    assert b[LAYOUT["seq"][0]] == 0x08 and b[LAYOUT["mono"][0]] == 0x18, "little-endian"
    assert (speed, ctl, ax, steer, needle, gear, hazard) == (2999, 17, -1999, -899, 3, -2, 1)
    assert zero == bytes(26)


def test_an_encoded_record_decodes_to_what_was_given():
    for st in (live(), cl.ZERO_STATE, live(mode=0, present=(0,) * 6, fresh=(0,) * 6, speed_kmh10=0, ctl_kmh10=0, ax_cms2=0,
                                           steer_d10=0, gear=0, hazard=0, needle_kmh10=0)):
        r = cl.Rec(state=st, seq=(1 << 64) - 1, mono_ms=0)
        assert cl.decode(cl.encode(r)) == r


def test_the_encoder_writes_out_of_range_values_as_given_and_refuses_only_what_a_field_cannot_hold():
    b = cl.encode(rec(live(speed_kmh10=-5, steer_d10=10 ** 6, mode=200, hazard=9)))
    assert struct.unpack_from("<i", b, 24)[0] == -5 and struct.unpack_from("<i", b, 36)[0] == 10 ** 6
    assert b[5] == 200 and b[45] == 9
    for bad in (dict(speed_kmh10=1 << 31), dict(gear=128), dict(gear=-129), dict(hazard=256), dict(mode=-1),
                dict(present=(1,) * 5), dict(fresh=(2, 0, 0, 0, 0, 0)), dict(ax_cms2=True), dict(steer_d10=1.0)):
        with pytest.raises(cl.LinkError):
            cl.encode(rec(live(**bad)))
    for seq in (-1, 1 << 64):
        with pytest.raises(cl.LinkError):
            cl.encode(rec(seq=seq))


def _refusal_cases():
    base = good()
    cases = []
    for n in (0, 8, 48, 64, 71):
        cases.append(("length-%d" % n, base[:n] if n <= 72 else base, "length"))
    cases.append(("length-73", base + b"\x00", "length"))
    cases.append(("length-80", base + bytes(8), "length"))
    for i in range(4):
        cases.append(("magic-byte-%d" % i, patch(base, i, bytes([base[i] ^ 0x20])), "magic"))
    cases.append(("magic-feed", patch(base, 0, b"QCF1"), "magic"))
    for v in (0, 2, 255):
        cases.append(("version-%d" % v, patch(base, 4, bytes([v])), "version"))
    for m in (2, 3, 255):
        cases.append(("mode-%d" % m, patch(base, 5, bytes([m])), "mode"))
    for off, name in ((6, "present"), (7, "fresh")):
        for bit in (6, 7):
            cases.append(("%s-b%d" % (name, bit), patch(base, off, bytes([base[off] | (1 << bit)])), "bits-reserved"))
    for i in range(46, 72):
        cases.append(("reserved-byte-%d" % i, patch(base, i, b"\x01"), "reserved-nonzero"))
    for field, attr, _sign, _macro in RANGE_FIELDS:
        lo, hi = bounds(field)
        why = "needle" if field == "needle" else "range"
        cases.append(("beyond-%s-lo" % field, good(**{attr: lo - 1}), why))
        cases.append(("beyond-%s-hi" % field, good(**{attr: hi + 1}), why))
    for h in (2, 0x80, 255):
        cases.append(("hazard-%d" % h, patch(base, 45, bytes([h])), "hazard"))
    return cases


@pytest.mark.parametrize("name,buf,why", _refusal_cases(), ids=[c[0] for c in _refusal_cases()])
def test_each_refusal_rule_refuses_its_case_alone(name, buf, why):
    assert cl.refuse_reasons(buf) == [why], name
    with pytest.raises(cl.LinkRefused) as e:
        cl.decode(buf)
    assert e.value.code == CODES[why]


@pytest.mark.parametrize("field", [f[0] for f in RANGE_FIELDS])
def test_each_display_bound_itself_is_accepted(field):
    attr = [f[1] for f in RANGE_FIELDS if f[0] == field][0]
    for v in bounds(field):
        assert cl.refuse_reasons(good(**{attr: v})) == [], (field, v)


def test_every_int8_gear_each_mode_and_each_hazard_byte_in_range_are_accepted():
    for g in range(-128, 128):
        assert cl.refuse_reasons(good(gear=g)) == [], g
    for m in (0, 1):
        assert cl.refuse_reasons(good(mode=m)) == []
    for h in (0, 1):
        assert cl.refuse_reasons(good(hazard=h)) == []
    assert cl.refuse_reasons(good(present=(1,) * 6, fresh=(1,) * 6)) == []
    assert cl.refuse_reasons(good(present=(0,) * 6, fresh=(0,) * 6)) == []


def test_the_all_zero_record_is_refused_and_the_zeroed_state_is_accepted():
    assert cl.refuse_reasons(bytes(72)) == ["magic", "version"]
    z = cl.encode(cl.Rec(state=cl.ZERO_STATE, seq=0, mono_ms=0))
    assert cl.refuse_reasons(z) == [] and cl.decode(z).state == cl.ZERO_STATE


def test_the_rules_are_checked_in_the_specifications_order():
    base = good()
    assert cl.refuse_reasons(base[:71]) == ["length"]
    assert cl.refuse_reasons(patch(patch(base, 0, b"X"), 4, b"\x02")) == ["magic", "version"]
    assert cl.refuse_reasons(patch(patch(base, 4, b"\x02"), 5, b"\x02")) == ["version", "mode"]
    assert cl.refuse_reasons(patch(patch(base, 5, b"\x02"), 6, b"\xff")) == ["mode", "bits-reserved"]
    assert cl.refuse_reasons(patch(patch(base, 7, b"\xff"), 71, b"\x01")) == ["bits-reserved", "reserved-nonzero"]
    assert cl.refuse_reasons(patch(good(speed_kmh10=-1), 46, b"\x01")) == ["reserved-nonzero", "range"]
    assert cl.refuse_reasons(good(steer_d10=901, needle_kmh10=-1)) == ["range", "needle"]
    assert cl.refuse_reasons(patch(good(needle_kmh10=3001), 45, b"\x02")) == ["needle", "hazard"]


def test_a_record_is_bytes_like_and_an_int_is_refused():
    assert cl.refuse_reasons(bytearray(good())) == [] and cl.refuse_reasons(memoryview(good())) == []
    with pytest.raises(TypeError):
        cl.refuse_reasons(72)  # type: ignore[arg-type]


# ============================================================ the link rules, by hand

# Each scenario: the form, the events and, per event, CODE/MODE/SPEED/VIEW after it ("-" for an event with no read; VIEW
# z when the whole state is the zeroed cl_state, h when it is the whole S(n) of the record last accepted), then " | ",
# accepted, restarts and CODE:COUNT for each code counted. S(n) is cllink.scenario_state(n), whose speed is 7n (mod 3001);
# in the UDP form an event u:SEQ sends S(SEQ) with that seq and x:SEQ sends it with mode byte 2 (refused); in the shmem
# form w publishes the next S(n), z the next one with mode byte 2, r reads, t reads while the hook publishes the next S(n)
# between the copy and the second counter read, m publishes the next S(n) with a read from the writer's hook in the middle
# of the record (CODE is that read's), y publishes the next S(n) and then sets the record's byte 71 to 1, R resets the
# counter to 0 (a writer restart, the old record left), O sets it to 5 (a writer that died mid-write), E raises it by 2
# with no record written, k is a tick; in the UDP form v:SEQ:MONO is u with mono_ms MONO.
# A receiver's first even, unmoved counter is seen and not drawn (13).
HAND = [
    ("udp-stale-edges", "udp", "0:u:1 499:k 500:k", "0/1/7/h -/1/7/h -/0/0/z | 1 0"),
    ("udp-stale-after-refresh", "udp", "0:u:1 300:u:2 799:k 800:k", "0/1/7/h 0/1/14/h -/1/14/h -/0/0/z | 2 0"),
    ("udp-order", "udp", "0:u:5 10:u:5 20:u:4 30:u:6", "0/1/35/h 10/1/35/h 10/1/35/h 0/1/42/h | 2 0 10:2"),
    ("udp-restart-edges", "udp", "0:u:5 999:u:3 1000:u:3", "0/1/35/h 10/0/0/z 0/1/21/h | 2 1 10:1"),
    ("udp-restart-equal-seq", "udp", "0:u:5 1000:u:5", "0/1/35/h 0/1/35/h | 2 1"),
    ("udp-restart-counts-from-last-accepted", "udp", "0:u:5 600:u:2 1000:u:2", "0/1/35/h 10/0/0/z 0/1/14/h | 2 1 10:1"),
    ("udp-refused-refreshes-nothing", "udp", "0:u:1 400:x:2 600:k", "0/1/7/h 4/1/7/h -/0/0/z | 1 0 4:1"),
    ("udp-refused-moves-no-order", "udp", "0:u:1 10:x:9 20:u:2", "0/1/7/h 4/1/7/h 0/1/14/h | 2 0 4:1"),
    ("udp-first-record-any-seq", "udp", "0:u:0", "0/1/0/h | 1 0"),
    ("udp-earlier-now-is-the-latest", "udp", "100:u:1 50:k 599:k 600:k", "0/1/7/h -/1/7/h -/1/7/h -/0/0/z | 1 0"),
    ("udp-earlier-now-after-stale", "udp", "0:u:1 600:k 100:k", "0/1/7/h -/0/0/z -/0/0/z | 1 0"),
    ("udp-restart-then-order", "udp", "0:u:9 1000:u:2 1010:u:2 1020:u:3 1519:k 1520:k",
     "0/1/63/h 0/1/14/h 10/1/14/h 0/1/21/h -/1/21/h -/0/0/z | 3 1 10:1"),
    ("udp-refused-only", "udp", "0:x:1 10:x:2 20:k", "4/0/0/z 4/0/0/z -/0/0/z | 0 0 4:2"),
    # S(2^64 - 1): its speed is (2^64 - 7) mod 3001 = 2423.
    ("udp-seq-max-then-restart", "udp", "0:u:18446744073709551615 10:u:1 1010:u:1",
     "0/1/2423/h 10/1/2423/h 0/1/7/h | 2 1 10:1"),
    ("shm-zero-region", "shm", "0:r 10:r", "13/0/0/z 13/0/0/z | 0 0 13:2"),
    ("shm-take-same-torn-busy", "shm", "0:r 5:w 10:r 20:r 30:t 40:r 50:m 60:r 559:k 560:k",
     "13/0/0/z -/0/0/z 0/1/7/h 13/1/7/h 12/1/7/h 0/1/14/h 11/1/14/h 0/1/21/h -/1/21/h -/0/0/z | 3 0 11:1 12:1 13:2"),
    ("shm-same-goes-stale", "shm", "0:r 0:w 0:r 100:r 499:r 500:r",
     "13/0/0/z -/0/0/z 0/1/7/h 13/1/7/h 13/1/7/h 13/0/0/z | 1 0 13:4"),
    ("shm-refused-taken-once", "shm", "0:r 5:w 10:r 20:z 30:r 40:r 509:k 510:k",
     "13/0/0/z -/0/0/z 0/1/7/h -/1/7/h 4/1/7/h 13/1/7/h -/1/7/h -/0/0/z | 1 0 4:1 13:2"),
    ("shm-writer-restart", "shm", "0:r 1:w 5:w 10:r 20:R 30:w 40:r",
     "13/0/0/z -/0/0/z -/0/0/z 0/1/14/h -/1/14/h -/1/14/h 0/1/21/h | 2 0 13:1"),
    ("shm-writer-restart-to-the-last-taken", "shm", "0:r 5:w 10:r 20:R 30:w 40:r 50:w 60:r",
     "13/0/0/z -/0/0/z 0/1/7/h -/1/7/h -/1/7/h 13/1/7/h -/1/7/h 0/1/21/h | 2 0 13:2"),
    ("shm-writer-died-mid-write", "shm", "0:r 5:w 10:r 20:O 30:r 40:w 50:r",
     "13/0/0/z -/0/0/z 0/1/7/h -/1/7/h 11/1/7/h -/1/7/h 0/1/14/h | 2 0 11:1 13:1"),
    ("shm-skipped-publishes", "shm", "0:r 1:w 2:w 3:w 4:r 5:w 6:r",
     "13/0/0/z -/0/0/z -/0/0/z -/0/0/z 0/1/21/h -/1/21/h 0/1/28/h | 2 0 13:1"),
    ("shm-torn-twice", "shm", "0:r 5:w 10:t 20:t 30:r 40:r",
     "13/0/0/z -/0/0/z 12/0/0/z 12/0/0/z 0/1/21/h 13/1/21/h | 1 0 12:2 13:2"),
    ("shm-busy-first", "shm", "0:m 10:r", "11/0/0/z 13/0/0/z | 0 0 11:1 13:1"),
    # A host started an hour after its guest's last publish draws NO DATA, never that record.
    ("shm-started-after-the-writer-died", "shm", "0:w 3600000:r 3600010:r 3600500:k",
     "-/0/0/z 13/0/0/z 13/0/0/z -/0/0/z | 0 0 13:2"),
    ("shm-started-on-a-live-writer", "shm", "0:w 10:r 20:w 30:r", "-/0/0/z 13/0/0/z -/0/0/z 0/1/14/h | 1 0 13:1"),
    # The counter put back to 0 with the record of seq 2 left: refused at 410, NO DATA from 520 (stale from 20), and the
    # writer's next publish (counter 2, seq 2) taken.
    ("shm-counter-reset-old-record", "shm", "0:r 10:w 20:r 400:R 410:r 519:k 520:k 530:w 540:r",
     "13/0/0/z -/0/0/z 0/1/7/h -/1/7/h 14/1/7/h -/1/7/h -/0/0/z -/0/0/z 0/1/14/h | 2 0 13:1 14:1"),
    ("udp-three-in-order", "udp", "0:u:1 10:u:2 20:u:3", "0/1/7/h 0/1/14/h 0/1/21/h | 3 0"),
    ("udp-stale-then-new", "udp", "0:u:1 600:k 700:u:2", "0/1/7/h -/0/0/z 0/1/14/h | 2 0"),
    ("shm-two-reads-two-writes", "shm", "0:r 5:w 10:r 20:w 30:r", "13/0/0/z -/0/0/z 0/1/7/h -/1/7/h 0/1/14/h | 2 0 13:1"),
    # The record's byte 71 set after a publish: refused as reserved (6) at 10; the next publish writes it back to 0.
    ("shm-last-byte-refused-then-rewritten", "shm", "0:r 5:y 10:r 20:w 30:r",
     "13/0/0/z -/0/0/z 6/0/0/z -/0/0/z 0/1/14/h | 1 0 6:1 13:1"),
    # The order is by seq: seq 6 with mono_ms 0 follows seq 5 with 1000; seq 4 with 2000 does not.
    ("udp-order-by-seq-not-mono", "udp", "0:v:5:1000 10:v:6:0 20:v:4:2000",
     "0/1/35/h 0/1/42/h 10/1/42/h | 2 0 10:1"),
    # The counter raised to 4 with the record of seq 2 (state 1) left: refused as a seq that is not the counter (14).
    ("shm-counter-raised-old-record", "shm", "0:r 10:w 20:r 30:E 40:r",
     "13/0/0/z -/0/0/z 0/1/7/h -/1/7/h 14/1/7/h | 1 0 13:1 14:1"),
]


@pytest.mark.parametrize("name,form,events,want", HAND, ids=[h[0] for h in HAND])
def test_the_link_rules_by_hand(name, form, events, want):
    assert cl.run_scenario(form, events) == want, name


def test_the_udp_form_keeps_each_accepted_record_s_own_mono_ms_and_orders_by_seq_alone():
    """The scenario line shows no mono_ms, so this holds it directly: seq 5 with mono_ms 1000, then seq 6 with 0."""
    rx = cl.LinkRx()
    assert rx.udp(0, cl.encode(cl.Rec(state=cl.scenario_state(5), seq=5, mono_ms=1000))) == cl.OK
    assert rx.held.mono_ms == 1000
    assert rx.udp(10, cl.encode(cl.Rec(state=cl.scenario_state(6), seq=6, mono_ms=0))) == cl.OK
    assert (rx.held.seq, rx.held.mono_ms, rx.state) == (6, 0, cl.scenario_state(6))


def test_the_reader_s_hook_runs_after_its_copy_of_the_record():
    """A hook that writes the record's last byte without moving the counter: the copy, taken before it, is whole."""
    rx = cl.LinkRx()
    region = bytearray(cl.SHM_BYTES)
    assert rx.shm(0, region) == cl.CODES["same"]
    cl.shm_publish(region, cl.scenario_state(1), 40)
    assert rx.shm(10, region) == cl.OK
    cl.shm_publish(region, cl.scenario_state(2), 80)

    def scribble(r):
        r[cl.SHM_BYTES - 1] = 1
    assert rx.shm(20, region, hook=scribble) == cl.OK and rx.state == cl.scenario_state(2)
    assert region[cl.SHM_BYTES - 1] == 1


def test_the_link_stale_bound_is_its_own_and_the_zeroed_state_is_drawn():
    rx = cl.LinkRx()
    assert rx.state == cl.ZERO_STATE
    assert rx.udp(1000, good()) == 0 and rx.state == live()
    rx.tick(1000 + cl.LINK_STALE_MS - 1)
    assert rx.state == live()
    rx.tick(1000 + cl.LINK_STALE_MS)
    assert rx.state == cl.ZERO_STATE
    assert (rx.accepted, rx.restarts, rx.counts[0]) == (1, 0, 0)


def test_the_counts_go_by_code():
    rx = cl.LinkRx()
    rx.udp(0, good())
    rx.udp(1, good())
    rx.udp(2, good()[:10])
    rx.udp(3, patch(good(), 45, b"\x05"))
    assert rx.accepted == 1 and rx.counts[CODES["order"]] == 1 and rx.counts[CODES["length"]] == 1
    assert rx.counts[CODES["hazard"]] == 1 and sum(rx.counts) == 3
    rx.udp(2000, cl.encode(rec(seq=1)))
    assert rx.accepted == 2 and rx.restarts == 1
    rx = cl.LinkRx()
    region = bytearray(cl.SHM_BYTES)
    assert rx.shm(0, region) == CODES["same"] and rx.state == cl.ZERO_STATE   # seen, not drawn
    cl.shm_publish(region, live(), 40)
    assert rx.shm(10, region) == 0 and rx.state == live()
    struct.pack_into("<Q", region, 0, 0)                 # the counter reset, the record of seq 2 left
    assert rx.shm(20, region) == CODES["seq"] and rx.state == live()
    assert (rx.accepted, rx.counts[CODES["same"]], rx.counts[CODES["seq"]], sum(rx.counts)) == (1, 1, 1, 2)


def test_the_shmem_writer_leaves_an_even_counter_and_the_record_at_offset_8():
    region = bytearray(cl.SHM_BYTES)
    seen = []
    cl.shm_publish(region, live(), 40, mid=lambda r: seen.append(struct.unpack_from("<Q", r, 0)[0]))
    assert seen == [1] and struct.unpack_from("<Q", region, 0)[0] == 2
    assert cl.decode(bytes(region[8:80])) == cl.Rec(state=live(), seq=2, mono_ms=40)
    struct.pack_into("<Q", region, 0, 5)                # a writer that died mid-write
    cl.shm_publish(region, live(), 80)
    assert struct.unpack_from("<Q", region, 0)[0] == 6


# ============================================================ the vectors

def read_vectors(text=None):
    lines = (VECTORS.read_text(encoding="ascii") if text is None else text).split("\n")
    assert lines[-1] == ""
    lines = lines[:-1]
    assert lines[0] == "cllink-vectors\t1"
    assert lines[1].startswith("codes\t") and lines[2].startswith("fields\t")
    out = {}
    i = 3
    for section, width in (("encode", 3), ("records", 3), ("scenarios", 4)):
        head, n = lines[i].split("\t")
        assert head == section
        rows = [ln.split("\t", width - 1) for ln in lines[i + 1:i + 1 + int(n)]]
        assert all(len(r) == width for r in rows), section
        out[section] = rows
        i += 1 + int(n)
    assert i == len(lines)
    return out


def test_the_committed_vectors_are_what_cllink_writes_now():
    assert VECTORS.read_text(encoding="ascii") == cl.vectors_text()


def test_the_vector_cli_writes_the_committed_file_and_checks_it(tmp_path):
    out = tmp_path / "v.txt"
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    r = subprocess.run([sys.executable, "-B", str(CLUSTER / "cllink.py"), "vectors", str(out)], capture_output=True,
                       text=True, env=env, timeout=120)
    assert r.returncode == 0, r.stderr
    assert out.read_bytes() == VECTORS.read_bytes()
    r = subprocess.run([sys.executable, "-B", str(CLUSTER / "cllink.py"), "check", str(VECTORS)], capture_output=True,
                       text=True, env=env, timeout=120)
    assert r.returncode == 0 and "current" in r.stdout
    out.write_text(VECTORS.read_text(encoding="ascii").replace("ok\t", "ok \t", 1), encoding="ascii", newline="\n")
    r = subprocess.run([sys.executable, "-B", str(CLUSTER / "cllink.py"), "check", str(out)], capture_output=True,
                       text=True, env=env, timeout=120)
    assert r.returncode == 1 and "STALE" in r.stdout
    r = subprocess.run([sys.executable, "-B", str(CLUSTER / "cllink.py")], capture_output=True, text=True, env=env,
                       timeout=120)
    assert r.returncode == 2


def test_the_vector_file_is_ascii_lf_with_unique_names_and_each_line_is_cllinks():
    data = VECTORS.read_bytes()
    data.decode("ascii")
    assert b"\r" not in data
    v = read_vectors()
    for section in ("encode", "records", "scenarios"):
        names = [r[0] for r in v[section]]
        assert len(set(names)) == len(names), section
    for name, hexs, result in v["records"]:
        assert cl.result_line(bytes.fromhex(hexs)) == result, name
    for name, form, events, results in v["scenarios"]:
        assert cl.run_scenario(form, events) == results, name


def test_the_vectors_hold_every_refusal_rule_each_bound_and_each_reserved_byte():
    v = read_vectors()
    recs = {n: r for n, _h, r in v["records"]}
    codes = {r.split("\t")[1] for r in recs.values() if r.startswith("refuse")}
    assert codes == {str(c) for c in range(1, 10)}
    for field, _attr, _sign, _macro in RANGE_FIELDS:
        why = CODES["needle" if field == "needle" else "range"]
        for end in ("lo", "hi"):
            assert recs["bound-%s-%s" % (field, end)].startswith("ok\t")
            assert recs["beyond-%s-%s" % (field, end)] == "refuse\t%d" % why
    for i in range(46, 72):
        assert recs["reserved-byte-%d" % i] == "refuse\t6"
    for name in ("present-b6", "present-b7", "fresh-b6", "fresh-b7"):
        assert recs[name] == "refuse\t5"
    assert recs["zero-record"] == "refuse\t2" and recs["zero-state"].startswith("ok\t")
    assert recs["gear-min"].startswith("ok\t") and recs["gear-max"].startswith("ok\t")
    assert recs["hazard-2"] == "refuse\t9" and recs["mode-2"] == "refuse\t4"
    assert sorted(tuple(h) for h in HAND) == sorted(tuple(s) for s in v["scenarios"])
    assert not any("?" in s[3] for s in v["scenarios"])
    enc = {n for n, _f, _h in v["encode"]}
    assert {"beyond-speed-hi", "beyond-ax-lo", "zero-state", "seq-max"} <= enc


# ============================================================ the package's rules

def _code(name):
    return re.sub(r"/\*.*?\*/", "", (CLUSTER / name).read_text(encoding="ascii"), flags=re.S)


def test_cllink_imports_the_standard_library_only():
    stdlib = set(sys.stdlib_module_names) if hasattr(sys, "stdlib_module_names") else None
    tree = ast.parse((CLUSTER / "cllink.py").read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            mods = [a.name.split(".")[0] for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            assert not node.level
            mods = [(node.module or "").split(".")[0]]
        else:
            continue
        for m in mods:
            assert m == "__future__" or stdlib is None or m in stdlib, m


def test_cl_link_includes_the_c_library_and_its_own_headers_only():
    allowed = {"<stdint.h>", "<stddef.h>", "<string.h>", '"cl_state.h"', '"cl_link.h"'}
    for name in ("cl_link.h", "cl_link.c"):
        incs = set(re.findall(r'^\s*#\s*include\s+(\S+)', (CLUSTER / name).read_text(encoding="ascii"), re.M))
        assert incs and incs <= allowed, (name, incs - allowed)


def test_cl_link_calls_no_socket_shared_memory_clock_signal_or_screen_function():
    for name in ("cl_link.h", "cl_link.c"):
        code = _code(name)
        for word in ("socket", "bind", "recv", "send", "shm_open", "mmap", "hyp_shm", "guest_shm", "clock_gettime",
                     "time", "gettimeofday", "signal", "sigaction", "kill", "printf", "malloc", "fork", "sleep"):
            assert not re.search(r"\b%s\s*\(" % word, code), (name, word)
        assert not re.search(r"\bscreen_\w+|\bSCREEN_\w+", code), name


def test_the_hooks_are_empty_unless_a_build_defines_them_and_each_is_called_once():
    code = _code("cl_link.c")
    for hook in ("CL_LINK_READ_HOOK", "CL_LINK_WRITE_HOOK"):
        assert re.search(r"#ifndef %s\s*\n\s*#define %s\(region\) \(\(void\)0\)\s*\n\s*#endif" % (hook, hook), code), hook
        assert len(re.findall(r"\b%s\(" % hook, code)) == 2, hook        # the default's definition and the one call


def test_the_makefile_names_cl_link_c_only_in_its_own_variable_which_qnx_sources_takes_and_sim_sources_does_not():
    make = (CLUSTER / "Makefile").read_text(encoding="ascii")
    assert re.search(r"^PORTABLE_LINK := cl_link\.c$", make, re.M)
    assert re.search(r"^PORTABLE := cl_step\.c cl_feed\.c cl_render\.c$", make, re.M)
    lines = [ln for ln in make.split("\n") if not ln.startswith("#")]
    assert [ln for ln in lines if "cl_link" in ln] == ["PORTABLE_LINK := cl_link.c"]
    uses = [ln.split(" :=")[0] for ln in lines if "$(PORTABLE_LINK)" in ln]
    assert uses == ["QNX_SOURCES"], uses
    assert re.search(r"^SIM_SOURCES := \$\(addprefix \$\(HERE\)/,cluster_sim\.c \$\(PORTABLE\)\)$", make, re.M)


def ci_mypy_paths():
    lines = TOOLING.read_text(encoding="utf-8").split("\n")
    start = next(i for i, ln in enumerate(lines) if ln.strip().startswith("mypy --no-incremental"))
    words = []
    for ln in lines[start:]:
        words += ln.strip().rstrip("\\").split()
        if not ln.rstrip().endswith("\\"):
            break
    return [w for w in words if w == "tests" or w.startswith(("scripts/", "sdv/"))]


def test_ci_s_mypy_checks_sdv_cluster_and_no_other_module_there_is_named_cllink():
    paths = ci_mypy_paths()
    assert "sdv/cluster" in paths and "tests" in paths, paths
    others = set()
    for rel in paths:
        if rel != "sdv/cluster":
            p = REPO / rel
            others |= {p.stem} if p.suffix == ".py" else {q.stem for q in p.rglob("*.py")}
    assert "cllink" not in others


def test_the_package_s_files_are_ascii_with_lf_only():
    for p in [CLUSTER / n for n in ("cl_link.h", "cl_link.c", "cllink.py", "Makefile")] + [VECTORS, Path(__file__)]:
        data = p.read_bytes()
        assert b"\r" not in data, p.name
        data.decode("ascii")


# ============================================================ the C

CFLAGS = ("-std=c99", "-Wall", "-Wextra", "-ffp-contract=off")       # the design's
STRICT = ("-Werror", "-Wpedantic")
SAN = ("-O1", "-fsanitize=address,undefined", "-fno-sanitize-recover=all")

# The test hooks, forced into cl_link.c by -include: each calls the driver's function pointer when one is set.
HOOKS_H = r"""
void cl_link_test_read_hook(const volatile void *region);
void cl_link_test_write_hook(volatile void *region);
#define CL_LINK_READ_HOOK(region) cl_link_test_read_hook(region)
#define CL_LINK_WRITE_HOOK(region) cl_link_test_write_hook(region)
"""

# The driver: `encode` reads one state per line and prints the record's hex; `decode` reads one hex record per line and
# prints cllink.result_line's text (`refuse-wrote` when a refusal wrote to the caller's record); `scenario` reads one
# FORM<TAB>EVENTS per line and prints cllink.run_scenario's text; `consts` prints the header's constants; `twoproc K`
# runs the sequence lock across two processes on a POSIX shared-memory object.
DRIVER_C = r"""
#define _POSIX_C_SOURCE 200809L
#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <unistd.h>
#include "cl_link.h"

static void (*read_fn)(const volatile void *region);
static void (*write_fn)(volatile void *region);

void cl_link_test_read_hook(const volatile void *region);
void cl_link_test_write_hook(volatile void *region);

void cl_link_test_read_hook(const volatile void *region)
{
	void (*f)(const volatile void *) = read_fn;

	read_fn = NULL;
	if (f)
		f(region);
}

void cl_link_test_write_hook(volatile void *region)
{
	void (*f)(volatile void *) = write_fn;

	write_fn = NULL;
	if (f)
		f(region);
}

/* Every field of two states equal. */
static int same_state(const cl_state *a, const cl_state *b)
{
	return a->speed_kmh10 == b->speed_kmh10 && a->ctl_kmh10 == b->ctl_kmh10 && a->ax_cms2 == b->ax_cms2 &&
		a->steer_d10 == b->steer_d10 && a->needle_kmh10 == b->needle_kmh10 && a->gear == b->gear &&
		a->hazard == b->hazard && a->mode == b->mode && memcmp(a->present, b->present, sizeof a->present) == 0 &&
		memcmp(a->fresh, b->fresh, sizeof a->fresh) == 0;
}

/* cllink.scenario_state(n), written out again here. */
static void scenario_state(uint64_t n, cl_state *st)
{
	int s;

	memset(st, 0, sizeof *st);
	for (s = 0; s < CL_SLOT_COUNT; s++) {
		st->present[s] = 1;
		st->fresh[s] = (uint8_t)(s != (int)(n % 7));
	}
	st->speed_kmh10 = (int32_t)((n * 7) % 3001);
	st->ctl_kmh10 = (int32_t)((n * 11) % 3001);
	st->ax_cms2 = (int32_t)((n * 13) % 4001) - 2000;
	st->steer_d10 = (int32_t)((n * 17) % 1801) - 900;
	st->needle_kmh10 = (int32_t)((n * 19) % 3001);
	st->gear = (int8_t)((int)(n % 9) - 4);
	st->hazard = (uint8_t)(n % 2);
	st->mode = CL_MODE_LIVE;
}

static int hexdigit(int c)
{
	if (c >= '0' && c <= '9')
		return c - '0';
	if (c >= 'a' && c <= 'f')
		return c - 'a' + 10;
	return -1;
}

static void bits_of(const uint8_t *v, char *out)
{
	int s;

	for (s = 0; s < CL_SLOT_COUNT; s++)
		out[s] = v[s] ? '1' : '0';
	out[CL_SLOT_COUNT] = 0;
}

static void result_line(const unsigned char *buf, size_t len)
{
	cl_link_rec r, before;
	char p[8], f[8];
	int code;

	memset(&r, 0x5a, sizeof r);
	before = r;
	code = cl_link_decode(buf, len, &r);
	if (code != CL_LINK_OK) {
		printf("%s\t%d\n", memcmp(&r, &before, sizeof r) ? "refuse-wrote" : "refuse", code);
		return;
	}
	bits_of(r.state.present, p);
	bits_of(r.state.fresh, f);
	printf("ok\t%s\t%s\t%" PRId32 "\t%" PRId32 "\t%" PRId32 "\t%" PRId32 "\t%d\t%u\t%" PRId32 "\t%u\t%" PRIu64 "\t%" PRIu64 "\n",
		p, f, r.state.speed_kmh10, r.state.ctl_kmh10, r.state.ax_cms2, r.state.steer_d10, (int)r.state.gear,
		(unsigned)r.state.hazard, r.state.needle_kmh10, (unsigned)r.state.mode, r.seq, r.mono_ms);
}

static int cmd_decode(void)
{
	static char line[4096];
	unsigned char buf[1024];

	while (fgets(line, sizeof line, stdin)) {
		size_t n = 0, i = 0;

		while (line[i] && line[i] != '\n') {
			int hi = hexdigit(line[i]), lo = hexdigit(line[i + 1]);

			if (hi < 0 || lo < 0 || n >= sizeof buf)
				return 3;
			buf[n++] = (unsigned char)(hi * 16 + lo);
			i += 2;
		}
		result_line(buf, n);
	}
	return 0;
}

static int cmd_encode(void)
{
	static char line[4096];

	while (fgets(line, sizeof line, stdin)) {
		char p[16], f[16];
		long mode, speed, ctl, ax, steer, needle, gear, hazard;
		unsigned long long seq, mono;
		cl_link_rec r;
		unsigned char out[CL_LINK_BYTES];
		int s;
		size_t i;

		if (sscanf(line, "%15s %15s %ld %ld %ld %ld %ld %ld %ld %ld %llu %llu", p, f, &mode, &speed, &ctl, &ax, &steer,
				&needle, &gear, &hazard, &seq, &mono) != 12)
			return 3;
		memset(&r, 0, sizeof r);
		for (s = 0; s < CL_SLOT_COUNT; s++) {
			if (p[s] < '0' || p[s] > '9' || f[s] < '0' || f[s] > '9')
				return 3;
			r.state.present[s] = (uint8_t)(p[s] - '0');
			r.state.fresh[s] = (uint8_t)(f[s] - '0');
		}
		r.state.mode = (uint8_t)mode;
		r.state.speed_kmh10 = (int32_t)speed;
		r.state.ctl_kmh10 = (int32_t)ctl;
		r.state.ax_cms2 = (int32_t)ax;
		r.state.steer_d10 = (int32_t)steer;
		r.state.needle_kmh10 = (int32_t)needle;
		r.state.gear = (int8_t)gear;
		r.state.hazard = (uint8_t)hazard;
		r.seq = (uint64_t)seq;
		r.mono_ms = (uint64_t)mono;
		cl_link_encode(out, &r);
		for (i = 0; i < CL_LINK_BYTES; i++)
			printf("%02x", out[i]);
		printf("\n");
	}
	return 0;
}

/* The scenario machine, as cllink.run_scenario. */
static uint64_t region_words[CL_LINK_SHM_BYTES / 8];
static cl_link_rx srx;
static uint64_t pub_n;
static uint64_t ev_now;
static int mid_code;

static void publish_next(int refused)
{
	cl_state st;

	pub_n++;
	scenario_state(pub_n, &st);
	if (refused)
		st.mode = 2;
	cl_link_shm_publish(region_words, &st, pub_n * 40);
}

static void hook_publish(const volatile void *region)
{
	(void)region;
	publish_next(0);
}

/* The record's last byte set from the reader's hook, the counter left as it is. */
static void hook_scribble(const volatile void *region)
{
	(void)region;
	((unsigned char *)region_words)[CL_LINK_SHM_BYTES - 1] = 1;
}

static void hook_read(volatile void *region)
{
	mid_code = cl_link_rx_shm(&srx, ev_now, (const void *)region);
}

/* cllink.view_mark: z the zeroed cl_state (built field by field), h the whole S(n) of the record last accepted, else ?. */
static char view_mark(int udp)
{
	cl_state zero, want;
	int s;

	for (s = 0; s < CL_SLOT_COUNT; s++) {
		zero.present[s] = 0;
		zero.fresh[s] = 0;
	}
	zero.speed_kmh10 = zero.ctl_kmh10 = zero.ax_cms2 = zero.steer_d10 = zero.needle_kmh10 = 0;
	zero.gear = 0;
	zero.hazard = 0;
	zero.mode = CL_MODE_NO_DATA;
	if (same_state(&srx.state, &zero))
		return 'z';
	scenario_state(udp ? srx.held.seq : srx.held.mono_ms / 40, &want);
	return same_state(&srx.state, &want) ? 'h' : '?';
}

static int cmd_scenario(void)
{
	static char line[8192];

	while (fgets(line, sizeof line, stdin)) {
		char *tab = strchr(line, '\t'), *tok, *save = NULL;
		int udp, first = 1, c;

		if (!tab)
			return 3;
		*tab = 0;
		udp = strcmp(line, "udp") == 0;
		if (!udp && strcmp(line, "shm") != 0)
			return 3;
		cl_link_rx_init(&srx);
		memset(region_words, 0, sizeof region_words);
		pub_n = 0;
		for (tok = strtok_r(tab + 1, " \n", &save); tok; tok = strtok_r(NULL, " \n", &save)) {
			char *op = strchr(tok, ':');
			int code = -1;

			if (!op)
				return 3;
			*op++ = 0;
			ev_now = strtoull(tok, NULL, 10);
			if (*op == 'k') {
				cl_link_rx_tick(&srx, ev_now);
			} else if (udp && (*op == 'u' || *op == 'x')) {
				cl_link_rec r;
				unsigned char out[CL_LINK_BYTES];

				r.seq = strtoull(op + 2, NULL, 10);
				scenario_state(r.seq, &r.state);
				if (*op == 'x')
					r.state.mode = 2;
				r.mono_ms = r.seq * 40;
				cl_link_encode(out, &r);
				code = cl_link_rx_udp(&srx, ev_now, out, sizeof out);
			} else if (udp && *op == 'v') {
				cl_link_rec r;
				unsigned char out[CL_LINK_BYTES];
				uint64_t mono;

				r.seq = strtoull(op + 2, &op, 10);
				scenario_state(r.seq, &r.state);
				mono = strtoull(op + 1, NULL, 10);
				r.mono_ms = mono;
				cl_link_encode(out, &r);
				code = cl_link_rx_udp(&srx, ev_now, out, sizeof out);
				if (code == CL_LINK_OK && srx.held.mono_ms != mono)
					return 4;	/* the record accepted is not held with its own mono_ms */
			} else if (!udp && *op == 'w') {
				publish_next(0);
			} else if (!udp && *op == 'z') {
				publish_next(1);
			} else if (!udp && *op == 'y') {
				publish_next(0);
				((unsigned char *)region_words)[CL_LINK_SHM_BYTES - 1] = 1;
			} else if (!udp && *op == 'R') {
				region_words[0] = 0;
			} else if (!udp && *op == 'O') {
				region_words[0] = 5;
			} else if (!udp && *op == 'E') {
				region_words[0] += 2;
			} else if (!udp && *op == 'r') {
				code = cl_link_rx_shm(&srx, ev_now, region_words);
			} else if (!udp && *op == 't') {
				read_fn = hook_publish;
				code = cl_link_rx_shm(&srx, ev_now, region_words);
				read_fn = NULL;
			} else if (!udp && *op == 'H') {
				read_fn = hook_scribble;
				code = cl_link_rx_shm(&srx, ev_now, region_words);
				read_fn = NULL;
			} else if (!udp && *op == 'm') {
				mid_code = -1;
				write_fn = hook_read;
				publish_next(0);
				write_fn = NULL;
				code = mid_code;
			} else {
				return 3;
			}
			if (!first)
				printf(" ");
			first = 0;
			if (code < 0)
				printf("-");
			else
				printf("%d", code);
			printf("/%u/%" PRId32 "/%c", (unsigned)srx.state.mode, srx.state.speed_kmh10, view_mark(udp));
		}
		printf(" | %" PRIu64 " %" PRIu64, srx.accepted, srx.restarts);
		for (c = 0; c < CL_LINK_CODES; c++)
			if (srx.counts[c])
				printf(" %d:%" PRIu64, c, srx.counts[c]);
		printf("\n");
	}
	return 0;
}

static int cmd_consts(void)
{
	printf("CL_LINK_BYTES %d\nCL_LINK_VERSION %d\nCL_LINK_PORT %d\nCL_LINK_STALE_MS %d\nCL_LINK_RESTART_MS %d\n",
		CL_LINK_BYTES, CL_LINK_VERSION, CL_LINK_PORT, CL_LINK_STALE_MS, CL_LINK_RESTART_MS);
	printf("CL_LINK_SHM_BYTES %d\nCL_LINK_SHM_RECORD %d\nCL_LINK_CODES %d\n", CL_LINK_SHM_BYTES, CL_LINK_SHM_RECORD,
		CL_LINK_CODES);
	printf("CL_LINK_OK %d\nCL_LINK_BAD_LENGTH %d\nCL_LINK_BAD_MAGIC %d\nCL_LINK_BAD_VERSION %d\nCL_LINK_BAD_MODE %d\n",
		CL_LINK_OK, CL_LINK_BAD_LENGTH, CL_LINK_BAD_MAGIC, CL_LINK_BAD_VERSION, CL_LINK_BAD_MODE);
	printf("CL_LINK_BAD_BITS %d\nCL_LINK_BAD_RESERVED %d\nCL_LINK_BAD_RANGE %d\nCL_LINK_BAD_NEEDLE %d\n"
		"CL_LINK_BAD_HAZARD %d\n", CL_LINK_BAD_BITS, CL_LINK_BAD_RESERVED, CL_LINK_BAD_RANGE, CL_LINK_BAD_NEEDLE,
		CL_LINK_BAD_HAZARD);
	printf("CL_LINK_ORDER %d\nCL_LINK_BUSY %d\nCL_LINK_TORN %d\nCL_LINK_SAME %d\nCL_LINK_SEQ %d\n", CL_LINK_ORDER,
		CL_LINK_BUSY, CL_LINK_TORN, CL_LINK_SAME, CL_LINK_SEQ);
	printf("sizeof_rec %d\n", (int)sizeof(cl_link_rec));
	return 0;
}

/* Two processes on one POSIX shared-memory object: the parent writes, the child reads. */
static int p2c[2], c2p[2];
static volatile unsigned char *shm_region;

static void put(int fd, char c)
{
	while (write(fd, &c, 1) != 1)
		if (errno != EINTR)
			_exit(20);
}

/* One byte from the other process; its end closed (it exited) or an error ends this one. */
static char get(int fd)
{
	char c;
	ssize_t n;

	while ((n = read(fd, &c, 1)) != 1)
		if (n == 0 || errno != EINTR)
			_exit(21);
	return c;
}

static void child_ask_writer(const volatile void *region)
{
	(void)region;
	put(c2p[1], 'b');
	(void)get(p2c[0]);
}

static void parent_ask_reader(volatile void *region)
{
	(void)region;
	put(p2c[1], 'c');
	(void)get(c2p[0]);
}

static int same_as(const cl_state *got, uint64_t n)
{
	cl_state want;

	scenario_state(n, &want);
	return same_state(got, &want);
}

static int child(uint64_t k)
{
	cl_link_rx rx;
	int c0, c1, c2, ok = 1;
	uint64_t taken = 0, last_mono = 0;

	close(p2c[1]);
	close(c2p[0]);
	cl_link_rx_init(&rx);
	c0 = cl_link_rx_shm(&rx, 0, (const void *)shm_region);
	put(c2p[1], 'P');
	(void)get(p2c[0]);
	c1 = cl_link_rx_shm(&rx, 0, (const void *)shm_region);
	c2 = cl_link_rx_shm(&rx, 0, (const void *)shm_region);
	printf("a %s\n", c0 == CL_LINK_SAME && rx.counts[CL_LINK_SAME] == 2 && c1 == CL_LINK_OK && same_as(&rx.state, 1) &&
		c2 == CL_LINK_SAME ? "ok" : "bad");
	put(c2p[1], 'A');

	read_fn = child_ask_writer;
	c1 = cl_link_rx_shm(&rx, 0, (const void *)shm_region);
	read_fn = NULL;
	c2 = cl_link_rx_shm(&rx, 0, (const void *)shm_region);
	printf("b %s\n", c1 == CL_LINK_TORN && c2 == CL_LINK_OK && same_as(&rx.state, 2) ? "ok" : "bad");
	put(c2p[1], 'C');

	(void)get(p2c[0]);
	c1 = cl_link_rx_shm(&rx, 0, (const void *)shm_region);
	put(c2p[1], 'D');
	(void)get(p2c[0]);
	c2 = cl_link_rx_shm(&rx, 0, (const void *)shm_region);
	printf("c %s\n", c1 == CL_LINK_BUSY && c2 == CL_LINK_OK && same_as(&rx.state, 3) ? "ok" : "bad");
	put(c2p[1], 'E');

	if (fcntl(p2c[0], F_SETFL, O_NONBLOCK) != 0)
		return 22;
	for (;;) {
		char c;
		ssize_t got = read(p2c[0], &c, 1);
		int code = cl_link_rx_shm(&rx, 0, (const void *)shm_region);

		if (code == CL_LINK_OK) {
			uint64_t n = rx.held.mono_ms / 40;

			if (!same_as(&rx.state, n) || rx.held.mono_ms % 40 || rx.held.mono_ms <= last_mono)
				ok = 0;
			last_mono = rx.held.mono_ms;
			taken++;
		} else if (code != CL_LINK_SAME && code != CL_LINK_BUSY && code != CL_LINK_TORN) {
			ok = 0;
		}
		if (got == 1)
			break;
	}
	c1 = cl_link_rx_shm(&rx, 0, (const void *)shm_region);
	if ((c1 != CL_LINK_OK && c1 != CL_LINK_SAME) || !same_as(&rx.state, 3 + k))
		ok = 0;
	printf("d %s\n", ok && taken > 0 ? "ok" : "bad");
	fflush(stdout);
	return 0;
}

static int cmd_twoproc(uint64_t k)
{
	char name[64];
	int fd, status;
	pid_t pid;
	uint64_t n;
	cl_state st;

	snprintf(name, sizeof name, "/cllink-test-%ld", (long)getpid());
	fd = shm_open(name, O_CREAT | O_EXCL | O_RDWR, 0600);
	if (fd < 0)
		return 10;
	shm_unlink(name);
	if (ftruncate(fd, CL_LINK_SHM_BYTES) != 0)
		return 11;
	shm_region = mmap(NULL, CL_LINK_SHM_BYTES, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
	close(fd);
	if (shm_region == MAP_FAILED)
		return 12;
	if (pipe(p2c) != 0 || pipe(c2p) != 0)
		return 13;
	fflush(stdout);
	pid = fork();
	if (pid < 0)
		return 14;
	if (pid == 0)
		_exit(child(k));
	close(p2c[0]);
	close(c2p[1]);

	(void)get(c2p[0]);
	scenario_state(1, &st);
	cl_link_shm_publish((void *)shm_region, &st, 40);
	put(p2c[1], 'a');
	(void)get(c2p[0]);

	(void)get(c2p[0]);
	scenario_state(2, &st);
	cl_link_shm_publish((void *)shm_region, &st, 80);
	put(p2c[1], 'B');
	(void)get(c2p[0]);

	write_fn = parent_ask_reader;
	scenario_state(3, &st);
	cl_link_shm_publish((void *)shm_region, &st, 120);
	write_fn = NULL;
	put(p2c[1], 'e');
	(void)get(c2p[0]);

	for (n = 4; n < 4 + k; n++) {
		scenario_state(n, &st);
		cl_link_shm_publish((void *)shm_region, &st, n * 40);
	}
	put(p2c[1], 'd');
	if (waitpid(pid, &status, 0) != pid || !WIFEXITED(status) || WEXITSTATUS(status) != 0)
		return 15;
	printf("twoproc done\n");
	return 0;
}

int main(int argc, char **argv)
{
	if (argc == 2 && strcmp(argv[1], "decode") == 0)
		return cmd_decode();
	if (argc == 2 && strcmp(argv[1], "encode") == 0)
		return cmd_encode();
	if (argc == 2 && strcmp(argv[1], "scenario") == 0)
		return cmd_scenario();
	if (argc == 2 && strcmp(argv[1], "consts") == 0)
		return cmd_consts();
	if (argc == 3 && strcmp(argv[1], "twoproc") == 0)
		return cmd_twoproc(strtoull(argv[2], NULL, 10));
	return 2;
}
"""


def _missing(what):
    """An input is not there: skip, or fail under SDV_REQUIRE_GEN=1 (read strictly: 1, or off)."""
    value = os.environ.get(REQUIRE_ENV)
    if value == "1":
        pytest.fail("%s=1 and an input of the cluster link tests is missing: %s" % (REQUIRE_ENV, what), pytrace=False)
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


def _sanitizers_run(gcc, d):
    """Whether gcc here links a program under SAN and it runs clean: the runtimes are not on every machine."""
    src, exe = d / "san-probe.c", d / "san-probe"
    src.write_text("#include <stdlib.h>\n\nint main(void)\n{\n\tchar *p = malloc(4);\n\n\tif (!p)\n\t\treturn 1;\n"
                   "\tp[0] = 0;\n\tfree(p);\n\treturn 0;\n}\n", encoding="ascii")
    if _compile([gcc, *CFLAGS, *SAN, "-o", str(exe), str(src)]).returncode != 0:
        return False
    r = subprocess.run([str(exe)], capture_output=True, text=True, timeout=60)
    return r.returncode == 0 and not r.stderr


@pytest.fixture(scope="module", params=["-O0", "-O2", "san"])
def driver(request, tmp_path_factory):
    gcc = _gcc()
    d = tmp_path_factory.mktemp("cllink-" + request.param.lstrip("-"))
    opts = [request.param]
    if request.param == "san":
        if not _sanitizers_run(gcc, d):
            pytest.skip("gcc here does not link and run -fsanitize=address,undefined")
        opts = list(SAN)
    (d / "hooks.h").write_text(HOOKS_H, encoding="ascii")
    (d / "driver.c").write_text(DRIVER_C, encoding="ascii")
    out = d / "driver"
    r = _compile([gcc, *CFLAGS, *STRICT, *opts, "-I", str(CLUSTER), "-c", "-o", str(d / "cl_link.o"), "-include",
                  str(d / "hooks.h"), str(CLUSTER / "cl_link.c")])
    assert r.returncode == 0 and not r.stderr, r.stderr
    r = _compile([gcc, *CFLAGS, *STRICT, *opts, "-I", str(CLUSTER), "-o", str(out), str(d / "driver.c"),
                  str(d / "cl_link.o"), "-lrt"])
    assert r.returncode == 0 and not r.stderr, r.stderr
    return str(out)


def run_driver(driver, cmd, lines):
    r = subprocess.run([driver, cmd], input="".join(ln + "\n" for ln in lines), capture_output=True, text=True,
                       timeout=300)
    assert r.returncode == 0 and not r.stderr, (r.returncode, r.stderr)
    out = r.stdout.split("\n")
    assert out[-1] == "" and len(out) == len(lines) + 1, r.stdout[-500:]
    return out[:-1]


@pytest.mark.parametrize("opt", ["-O0", "-O2"])
def test_cl_link_c_builds_alone_with_the_specification_s_flags_and_no_warning(tmp_path, opt):
    gcc = _gcc()
    for flags in (CFLAGS, CFLAGS + STRICT):
        r = _compile([gcc, *flags, opt, "-I", str(CLUSTER), "-c", "-o", str(tmp_path / "cl_link.o"),
                      str(CLUSTER / "cl_link.c")])
        assert r.returncode == 0 and r.stderr == "", (flags, r.stderr)


def test_cl_link_h_compiles_alone(tmp_path):
    gcc = _gcc()
    src = tmp_path / "alone.c"
    src.write_text('#include "cl_link.h"\n\nint cl_link_alone(void)\n{\n\treturn CL_LINK_BYTES;\n}\n', encoding="ascii")
    r = _compile([gcc, *CFLAGS, *STRICT, "-I", str(CLUSTER), "-c", "-o", str(tmp_path / "alone.o"), str(src)])
    assert r.returncode == 0 and r.stderr == "", r.stderr


def _encode_line(r):
    s = r.state
    bits = "".join(str(x) for x in s.present), "".join(str(x) for x in s.fresh)
    return " ".join([bits[0], bits[1]] + ["%d" % x for x in (s.mode, s.speed_kmh10, s.ctl_kmh10, s.ax_cms2, s.steer_d10,
                                                              s.needle_kmh10, s.gear, s.hazard, r.seq, r.mono_ms)])


def test_the_c_encoder_agrees_with_every_encode_vector(driver):
    v = read_vectors()
    lines = [cl.parse_encode_fields(f) for _n, f, _h in v["encode"]]
    got = run_driver(driver, "encode", [_encode_line(r) for r in lines])
    for (name, _f, hexs), g in zip(v["encode"], got):
        assert g == hexs, name


def test_the_c_encoder_writes_any_nonzero_flag_as_its_bit(driver):
    """cl_step writes only 0 or 1, and cllink's encoder takes nothing else, so this case is the C's alone."""
    tail = "1 1234 1300 -150 45 1200 3 1 7 4242"
    got = run_driver(driver, "encode", ["210009 000000 " + tail, "110001 000000 " + tail, "000000 920001 " + tail,
                                        "000000 110001 " + tail])
    assert got[0] == got[1] and got[2] == got[3], got
    assert got[1] != got[3] and bytes.fromhex(got[1])[6:8] == bytes([0b100011, 0])


def test_the_c_check_agrees_with_every_record_vector_and_a_refusal_writes_nothing(driver):
    v = read_vectors()
    got = run_driver(driver, "decode", [h for _n, h, _r in v["records"]])
    for (name, _h, want), g in zip(v["records"], got):
        assert g == want, name


def test_the_c_link_rules_agree_with_every_scenario(driver):
    v = read_vectors()
    got = run_driver(driver, "scenario", ["%s\t%s" % (f, e) for _n, f, e, _r in v["scenarios"]])
    for (name, _f, _e, want), g in zip(v["scenarios"], got):
        assert g == want, name


def test_the_c_reader_s_hook_runs_after_its_copy_of_the_record(driver):
    """The driver's op H (C only; cllink's scenarios do not know it) reads with a hook that sets the record's last byte
    without moving the counter: the copy, taken before the hook, is whole and accepted (with the hook before the copy
    it would be refused as reserved, 6); the next read finds the same counter."""
    got = run_driver(driver, "scenario", ["shm\t0:r 10:w 20:r 30:w 40:H 50:r"])
    assert got == ["13/0/0/z -/0/0/z 0/1/7/h -/1/7/h 0/1/14/h 13/1/14/h | 2 0 13:2"], got


def test_the_c_link_holds_each_accepted_v_record_s_own_mono_ms(driver):
    """The scenario line shows no mono_ms; the driver's op v exits 4 when a record it sent is accepted and held with
    another mono_ms than its own, so this row passing (exit 0) holds seq 5 with 1000, then seq 6 with 0."""
    got = run_driver(driver, "scenario", ["udp\t0:v:5:1000 10:v:6:0 20:v:4:2000"])
    assert got == [dict((h[0], h[3]) for h in HAND)["udp-order-by-seq-not-mono"]], got


def test_the_header_s_constants_are_cllink_s(driver):
    r = subprocess.run([driver, "consts"], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and not r.stderr
    got = dict(ln.split(" ") for ln in r.stdout.strip().split("\n"))
    want = {"CL_LINK_BYTES": 72, "CL_LINK_VERSION": 1, "CL_LINK_PORT": 7192, "CL_LINK_STALE_MS": 500,
            "CL_LINK_RESTART_MS": 1000, "CL_LINK_SHM_BYTES": 80, "CL_LINK_SHM_RECORD": 8, "CL_LINK_CODES": 15,
            "CL_LINK_OK": 0, "CL_LINK_BAD_LENGTH": 1, "CL_LINK_BAD_MAGIC": 2, "CL_LINK_BAD_VERSION": 3,
            "CL_LINK_BAD_MODE": 4, "CL_LINK_BAD_BITS": 5, "CL_LINK_BAD_RESERVED": 6, "CL_LINK_BAD_RANGE": 7,
            "CL_LINK_BAD_NEEDLE": 8, "CL_LINK_BAD_HAZARD": 9,
            "CL_LINK_ORDER": 10, "CL_LINK_BUSY": 11, "CL_LINK_TORN": 12, "CL_LINK_SAME": 13, "CL_LINK_SEQ": 14}
    assert {k: int(got[k]) for k in want} == want
    assert want["CL_LINK_STALE_MS"] == cl.LINK_STALE_MS and want["CL_LINK_RESTART_MS"] == cl.LINK_RESTART_MS
    assert want["CL_LINK_CODES"] == cl.CODE_COUNT == len(cl.CODES) + 1


def _asm_body(text, fn):
    m = re.search(r"^%s:\n(.*?)^\s*\.size\s+%s," % (fn, fn), text, re.M | re.S)
    assert m, fn
    return [ln.split("//")[0].strip() for ln in m.group(1).split("\n")]


def _at(body, pattern):
    hits = [i for i, ln in enumerate(body) if re.fullmatch(pattern, ln)]
    assert len(hits) == 1, (pattern, hits)
    return hits[0]


@pytest.mark.parametrize("opt", ["-O0", "-O2"])
def test_the_counter_s_acquire_and_release_on_aarch64_where_a_cross_gcc_is_there(tmp_path, opt):
    """Compiled only, never run: the writer's release fence before its record and its releasing store of the even
    counter, the reader's acquiring load of the counter and its acquire fence before the second load. Optional: it skips
    without aarch64-linux-gnu-gcc, under SDV_REQUIRE_GEN=1 too."""
    xgcc = shutil.which("aarch64-linux-gnu-gcc")
    if xgcc is None:
        pytest.skip("no aarch64-linux-gnu-gcc on the PATH: the check is optional")
    out = tmp_path / "cl_link.s"
    r = _compile([xgcc, *CFLAGS, *STRICT, opt, "-I", str(CLUSTER), "-S", "-o", str(out), str(CLUSTER / "cl_link.c")])
    assert r.returncode == 0 and r.stderr == "", r.stderr
    text = out.read_text(encoding="ascii")
    pub = _asm_body(text, "cl_link_shm_publish")
    assert _at(pub, r"dmb\s+ish") < _at(pub, r"stlr\s+\S+,\s*\[\S+\]")
    rd = _asm_body(text, "cl_link_rx_shm")
    assert _at(rd, r"ldar\s+\S+,\s*\[\S+\]") < _at(rd, r"dmb\s+ishld")


def test_the_sequence_lock_across_two_processes_on_a_posix_shared_memory_object(driver):
    r = subprocess.run([driver, "twoproc", "20000"], capture_output=True, text=True, timeout=300)
    assert r.returncode == 0 and not r.stderr, (r.returncode, r.stderr)
    assert r.stdout.split("\n") == ["a ok", "b ok", "c ok", "d ok", "twoproc done", ""], r.stdout
