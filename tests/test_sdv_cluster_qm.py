"""The QM scene and navigation feed QCQ1: the datagram in Python and in C, its drop rules, and the reader's step
(sdv/cluster).

What is tested, and how:

- The datagram: 128 bytes of head and sections, little-endian, at the offsets of a table written out here, packed here by hand
  (head, section) and not by clqm. Every field is given bytes of its own, so a swapped or shifted byte shows. Each present bit
  alone; an absent field is all zero bytes; encode gives the same bytes and refuses what no honest datagram carries.
- The drop rules, seventeen, each broken alone by a hand case (and every one of the vectors that name it), each byte of each
  reserved and absent span, every truncation of a full datagram; and the order of the rules where two apply, each pair
  by a vector that breaks both.
- The sections: the path and the objects at their limits, a class above 5 taken as 0, an unknown section skipped alone, after
  the objects, a present empty objects section kept distinct from none.
- The vectors: tests/fixtures/cluster/qcq1-vectors.txt is what clqm.vectors_text() writes now, and holds each rule alone and
  each pair in order.
- The C: cl_qm.c with a driver written here, by gcc with the design's flags and -Werror -Wpedantic, at -O0, at -O2
  and under the sanitizers where gcc links them, every input in a heap block of its exact length. It agrees with clqm on
  every vector and on a seeded corpus of damaged datagrams that reaches every rule; a drop leaves the caller's cl_qm as it was;
  the headers' constants are clqm's.
- The step, on a stepped clock: the order rule and the restart rule at their edges, QM fresh at each edge of its two bounds,
  each part's own age (path and objects 1000 ms, remaining 3000 ms, the rest of the head with the pose), nothing held over
  from an older datagram, the wrong map and no pack, a clock that stands still or goes back, the ms since the last accepted
  and the last rejected datagram. A model written in clqm is held to the C, call by call, on a seeded corpus of random streams.
- The live step, for a socket: one sender is followed while it sends, a second one with a seq far above it is dropped and
  counted; a restart on the same host, a host's restart, a burst that is lost, a late read. A model (`Live`, on clfeed's Run at
  this feed's tick) is held to the C on seeded streams of three senders.
- The play file: qm-play.jsonl parsed, every datagram of it decoded and stepped through the timeline it describes, and sent over
  loopback; a destination that is not loopback refused.
- The rules of the package: cl_qm.c and cl_qm.h take only <stdint.h>, <stddef.h>, <string.h>, cl_step.h and their own, no float and no
  allocation, LF and ASCII.

Nothing here is a result: every value is a design value of sdv/cluster, a hand case or a made-up value.

What this does NOT show: a sender, the map converter, the cluster's drawing, the QNX build, any timing, and any safety property:
this is the QM layer.

The Python half needs only the standard library. The C half needs gcc on Linux (WSL Ubuntu-24.04 or CI's tooling job); without
it those tests skip, and under SDV_REQUIRE_GEN=1 they fail instead.
"""
import importlib.util
import os
import random
import re
import shutil
import socket
import struct
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
CLUSTER = REPO / "sdv" / "cluster"
VECTORS = HERE / "fixtures" / "cluster" / "qcq1-vectors.txt"
PLAY = CLUSTER / "qm-play.jsonl"
REQUIRE_ENV = "SDV_REQUIRE_GEN"

_saved = sys.dont_write_bytecode
sys.dont_write_bytecode = True
for _dir in (CLUSTER, HERE):
    if str(_dir) not in sys.path:
        sys.path.insert(0, str(_dir))
import clmap  # noqa: E402
import clqm as cq  # noqa: E402
from cluster_runs import Runs  # noqa: E402

_spec = importlib.util.spec_from_file_location("clfeed_at_50_ms", CLUSTER / "clfeed.py")
assert _spec and _spec.loader
cf50: Any = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = cf50
_spec.loader.exec_module(cf50)
cf50.SEND_MS = cq.TICK_MS       # the vehicle feed's order rule, at this feed's tick

sys.dont_write_bytecode = _saved

CODES = {"length": 1, "magic": 2, "version": 3, "flags-reserved": 4, "reserved-nonzero": 5, "absent-nonzero": 6, "field-rule": 7,
         "head-range": 8, "street": 9, "seq-zero": 10, "sections-count": 11, "section-bounds": 12, "section-types": 13,
         "section-reserved": 14, "section-count": 15, "object": 16, "trailing": 17}
RULES = list(CODES)
NEVER = (1 << 64) - 1


# --- the wire, written out here ---------------------------------------------------------------------------------------

def head(flags=0, nsec=0, seq=1, mono=0, **fields):
    """A 128-byte head packed by hand: each field given by its name goes in at its own offset."""
    b = bytearray(128)
    b[0:4] = b"QCQ1"
    b[4] = 1
    b[5] = nsec
    struct.pack_into("<HQQ", b, 6, flags, seq, mono)
    layout = {"map": ("<I", 24), "route": ("<I", 28), "x": ("<i", 32), "y": ("<i", 36), "heading": ("<H", 40), "speed": ("<h", 42),
              "yaw": ("<h", 44), "pose_age": ("<H", 46), "turn_dist": ("<I", 48), "remain_dm": ("<I", 52),
              "remain_s": ("<I", 56), "arrival": ("<H", 60), "remain_age": ("<H", 62), "turn": ("<B", 64), "limit": ("<B", 65)}
    for name, x in fields.items():
        if name == "street":
            raw = x.encode("utf-8")
            b[66] = len(raw)
            b[68:68 + len(raw)] = raw
        else:
            fmt, off = layout[name]
            struct.pack_into(fmt, b, off, x)
    return bytes(b)


def section(typ, count, body, age=0, reserved=0, length=None):
    return struct.pack("<BBHHH", typ, count, len(body) if length is None else length, age, reserved) + body


def path_body(points):
    return b"".join(struct.pack("<hh", x, y) for x, y in points)


def obj_body(objs):
    return b"".join(struct.pack("<BBhhHBBBB", c, 0, x, y, h, ln, w, ht, 0) for c, x, y, h, ln, w, ht in objs)


B0, B1, B2, B3, B4, B5, B6, B7, B8, B9 = (1 << i for i in range(10))
POSE_FIELDS = dict(x=0x00123456, y=-0x00654321, heading=0x2345, speed=0x1234 - 0x2000, yaw=-0x1234, pose_age=0x7A7B)
FULL_FIELDS = dict(POSE_FIELDS, map=0x0A0B0C0D, route=0x01020304, turn_dist=0x11223344, remain_dm=0x55667788, remain_s=0x99AABBCC,
                   arrival=0x0203, remain_age=0xDEF0, turn=3, limit=0xC8, street="Rue Zoë")
FULL_FLAGS = B0 | B1 | B2 | B3 | B4 | B5 | B6 | B7 | B8 | B9
P_PTS = [(0x0102, -0x0304), (0x1112, 0x2122), (-0x3132, 0x4142)]
O_OBJS = [(3, 0x1213, -0x2223, 0x2A2B, 0x41, 0x52, 0x63), (5, -0x3233, 0x4243, 0x0001, 0xFF, 1, 0x80)]
FULL = (head(FULL_FLAGS, 2, 0x0102030405060708, 0x1112131415161718, **FULL_FIELDS) + section(1, 3, path_body(P_PTS), 0x3132)
        + section(2, 2, obj_body(O_OBJS), 0x4142))


def patch(buf, *edits):
    b = bytearray(buf)
    for off, data in edits:
        b[off:off + len(data)] = data
    return bytes(b)


def stripped(buf, type_to_drop):
    """buf without its sections of one type, its section count lowered by hand."""
    out, pos, n = bytearray(buf[:128]), 128, 0
    for _ in range(buf[5]):
        typ, blen = buf[pos], int.from_bytes(buf[pos + 2:pos + 4], "little")
        if typ != type_to_drop:
            out += buf[pos:pos + 8 + blen]
            n += 1
        pos += 8 + blen
    out[5] = n
    return bytes(out)


# --- the layout -------------------------------------------------------------------------------------------------------

def test_the_layout_every_field_has_bytes_of_its_own():
    q = cq.decode(FULL)
    f = FULL_FIELDS
    assert (q.flags, q.nsections, q.seq, q.mono_ns) == (FULL_FLAGS, 2, 0x0102030405060708, 0x1112131415161718)
    assert (q.map_id, q.route_id, q.x, q.y, q.heading) == (f["map"], f["route"], f["x"], f["y"], f["heading"])
    assert (q.speed, q.yaw, q.pose_age, q.turn_dist) == (f["speed"], f["yaw"], f["pose_age"], f["turn_dist"])
    assert (q.remain_dm, q.remain_s, q.arrival, q.remain_age) == (f["remain_dm"], f["remain_s"], f["arrival"], f["remain_age"])
    assert (q.turn, q.limit, q.street) == (3, 0xC8, "Rue Zoë".encode("utf-8"))
    assert (q.has_path, q.path_age, q.path) == (True, 0x3132, P_PTS)
    assert (q.has_objects, q.obj_age) == (True, 0x4142)
    assert [(o.cls, o.x, o.y, o.heading, o.length, o.width, o.height) for o in q.objects] == O_OBJS


def test_every_byte_of_every_field_reads_back_where_it_was_put():
    base = cq.decode(FULL)
    spans = {"map_id": (24, 4), "route_id": (28, 4), "x": (32, 4), "y": (36, 4), "heading": (40, 2), "speed": (42, 2),
             "yaw": (44, 2), "pose_age": (46, 2), "turn_dist": (48, 4), "remain_dm": (52, 4), "remain_s": (56, 4),
             "arrival": (60, 2), "remain_age": (62, 2), "mono_ns": (16, 8), "seq": (8, 8)}
    for name, (off, n) in spans.items():
        for i in range(n):
            data = patch(FULL, (off + i, bytes([FULL[off + i] ^ 0x01])))
            if cq.drop_reasons(data):                     # a flip that breaks a range is not a layout fact: flip another bit
                data = patch(FULL, (off + i, bytes([FULL[off + i] ^ 0x10])))
            if cq.drop_reasons(data):
                continue
            q = cq.decode(data)
            changed = {k for k, v in q.__dict__.items() if v != base.__dict__[k]}
            assert changed == ({"speed", "car"} if name == "speed" else {name}), (name, i, changed)


def test_each_present_bit_alone_and_the_absent_field_is_zero_bytes():
    chain = [(B0, dict(POSE_FIELDS)), (B1, dict(map=7)), (B8, {}), (B9, {}), (B1 | B2, dict(map=7, route=8)),
             (B1 | B2 | B3, dict(map=7, route=8, turn=1, turn_dist=5)),
             (B1 | B2 | B4, dict(map=7, route=8, remain_dm=1, remain_s=2, remain_age=3)),
             (B1 | B2 | B4 | B5, dict(map=7, route=8, remain_dm=1, remain_s=2, remain_age=3, arrival=1439)),
             (B1 | B2 | B3 | B6, dict(map=7, route=8, turn=1, turn_dist=5, street="A")),
             (B0 | B1 | B7, dict(map=7, limit=250, **POSE_FIELDS))]
    for bits, fields in chain:
        assert cq.drop_reasons(head(bits, **fields)) == []
        q = cq.decode(head(bits, **fields))
        assert q.flags == bits
        # a field is nonzero only when its bit is set
        assert (q.map_id != 0) == bool(bits & B1) and (q.route_id != 0) == bool(bits & B2)
        assert (q.turn != 0) == bool(bits & B3) and (q.limit != 0) == bool(bits & B7)
        assert (q.remain_dm != 0) == bool(bits & B4) and (q.arrival != 0) == bool(bits & B5)
        assert bool(q.street) == bool(bits & B6) and (q.heading != 0 or q.x != 0) == bool(bits & B0)
    empty = cq.decode(head(0))
    assert empty == cq.Qm(seq=1)


def test_encode_gives_the_hand_packed_bytes_and_refuses_what_the_rules_drop():
    got = cq.encode(0x0102030405060708, 0x1112131415161718, simulated=True, cut=True, map_id=0x0A0B0C0D, route_id=0x01020304,
                    pose=dict(x=FULL_FIELDS["x"], y=FULL_FIELDS["y"], heading=0x2345, speed=FULL_FIELDS["speed"],
                              yaw=FULL_FIELDS["yaw"], age=0x7A7B),
                    turn=(3, 0x11223344), remaining=(0x55667788, 0x99AABBCC, 0xDEF0), arrival=0x0203, street="Rue Zoë",
                    limit=0xC8, path=(0x3132, P_PTS), objects=(0x4142, O_OBJS))
    assert got == FULL
    for kw in (dict(map_id=0), dict(route_id=1), dict(pose=dict(x=10_000_001, y=0, heading=0, speed=0, yaw=0, age=0)),
               dict(map_id=1, route_id=2, turn=(0, 1)), dict(map_id=1, route_id=2, turn=(1, 1), street="x" * 41),
               dict(pose=dict(x=0, y=0, heading=36000, speed=0, yaw=0, age=0)), dict(path=(0, [(0, 0)])),
               dict(pose=dict(x=0, y=0, heading=0, speed=0, yaw=0, age=0), path=(0, [(0, 0)] * 61)),
               dict(pose=dict(x=0, y=0, heading=0, speed=0, yaw=0, age=0), objects=(0, [(1, 0, 0, 0, 0, 1, 1)]))):
        with pytest.raises(cq.QmError):
            cq.encode(1, **kw)
    with pytest.raises(cq.QmError):
        cq.encode(0)


# --- the sections -----------------------------------------------------------------------------------------------------

def test_the_lists_at_their_limits_a_high_class_and_the_empty_objects_section():
    p = dict(x=0, y=0, heading=0, speed=0, yaw=0, age=0)
    q = cq.decode(cq.encode(1, pose=p, path=(0, [(i, -i) for i in range(60)]), objects=(0, [(i % 6, i, i, i, 1, 1, 1) for i in range(32)])))
    assert len(q.path) == 60 and len(q.objects) == 32
    for cls in (6, 7, 100, 255):
        b = patch(head(B0, 1, **POSE_FIELDS) + section(2, 1, obj_body([(1, 1, 2, 3, 4, 5, 6)])), (128 + 8, bytes([cls])))
        assert cq.decode(b).objects[0].cls == 0
    empty = cq.decode(head(B0, 1, **POSE_FIELDS) + section(2, 0, b"", 9))
    none = cq.decode(head(B0, 0, **POSE_FIELDS))
    assert (empty.has_objects, empty.obj_age, empty.objects) == (True, 9, [])
    assert (none.has_objects, none.objects) == (False, [])
    two = cq.decode(head(B0, 1, **POSE_FIELDS) + section(1, 2, path_body([(1, 2), (3, 4)])))
    assert two.has_path and not two.has_objects


def test_an_unknown_section_is_skipped_alone_after_the_objects():
    unk = section(3, 2, bytes(range(8)), 5)
    unk2 = section(200, 9, bytes(16), 0)
    pose = head(B0, 0, **POSE_FIELDS)
    plain = cq.decode(FULL)
    for n, body in ((1, unk), (1, unk2), (2, unk + unk2)):
        alone = cq.decode(pose[:5] + bytes([n]) + pose[6:] + body)
        assert not alone.has_path and not alone.has_objects and alone.x == POSE_FIELDS["x"]
    after = FULL[:5] + bytes([3]) + FULL[6:] + unk
    got = cq.decode(after)
    assert (got.path, got.objects, got.has_objects) == (plain.path, plain.objects, True) and got.nsections == 3
    mid = FULL[:5] + bytes([3]) + FULL[6:128] + section(1, 3, path_body(P_PTS), 0x3132) + section(2, 0, b"", 7) + unk
    assert cq.decode(mid).has_objects and cq.decode(mid).objects == []


# --- the drop rules ---------------------------------------------------------------------------------------------------

def hand_cases():
    """(name, bytes, rule): each breaks that rule and no other, built from the hand packer above."""
    pose = head(B0, 0, **POSE_FIELDS)
    nav = head(B1 | B2 | B3 | B6, 0, map=1, route=2, turn=1, turn_dist=3, street="Abc")
    sec = pose[:5] + b"\x01" + pose[6:] + section(1, 2, path_body([(1, 2), (3, 4)]))
    objsec = pose[:5] + b"\x01" + pose[6:] + section(2, 1, obj_body([(1, 1, 2, 3, 4, 5, 6)]))
    return [
        ("length-127", FULL[:127], "length"),
        ("length-1201", FULL + bytes(1201 - len(FULL)), "length"),
        ("magic", b"QCQ2" + FULL[4:], "magic"),
        ("version", patch(FULL, (4, b"\x02")), "version"),
        ("flags-b10", patch(FULL, (7, bytes([FULL[7] | 0x04]))), "flags-reserved"),
        ("flags-b15", patch(FULL, (7, bytes([FULL[7] | 0x80]))), "flags-reserved"),
        ("reserved-67", patch(FULL, (67, b"\x01")), "reserved-nonzero"),
        ("reserved-127", patch(FULL, (127, b"\x01")), "reserved-nonzero"),
        ("absent-map", patch(pose, (24, b"\x01")), "absent-nonzero"),
        ("absent-limit", patch(pose, (65, b"\x01")), "absent-nonzero"),
        ("absent-street-name", patch(pose, (107, b"\x01")), "absent-nonzero"),
        ("field-route-no-map", patch(head(B2, 0, route=1)), "field-rule"),
        ("field-sections-no-pose", patch(head(0, 1) + section(3, 0, b"")), "field-rule"),
        ("range-heading", patch(pose, (40, struct.pack("<H", 36000))), "head-range"),
        ("range-turn", patch(nav, (64, b"\x05")), "head-range"),
        ("street-length-0", patch(nav, (66, b"\x00")), "street"),
        ("street-utf8", patch(nav, (68, b"\xff")), "street"),
        ("seq-zero", patch(FULL, (8, bytes(8))), "seq-zero"),
        ("sections-9", head(B0, 9, **POSE_FIELDS) + b"".join(section(t, 0, b"") for t in range(3, 12)), "sections-count"),
        ("bounds-body", sec[:-1], "section-bounds"),
        ("bounds-not-4", patch(head(B0, 1, **POSE_FIELDS) + section(3, 0, bytes(6), 0, 0, 6)), "section-bounds"),
        ("types-equal", pose[:5] + b"\x02" + pose[6:] + section(3, 0, b"") + section(3, 0, b""), "section-types"),
        ("section-reserved", pose[:5] + b"\x01" + pose[6:] + section(3, 0, b"", 0, 1), "section-reserved"),
        ("count-path-1", pose[:5] + b"\x01" + pose[6:] + section(1, 1, path_body([(1, 2)])), "section-count"),
        ("count-objects-33", pose[:5] + b"\x01" + pose[6:] + section(2, 33, obj_body([(1, 1, 1, 1, 1, 1, 1)] * 33)), "section-count"),
        ("object-heading", patch(objsec, (136 + 6, struct.pack("<H", 36000))), "object"),
        ("object-size", patch(objsec, (136 + 9, b"\x00")), "object"),
        ("trailing", FULL + b"\x00", "trailing"),
    ]


@pytest.mark.parametrize("name,data,rule", hand_cases(), ids=[c[0] for c in hand_cases()])
def test_each_rule_is_broken_alone_by_a_hand_case(name, data, rule):
    assert cq.drop_reasons(data) == [rule]


def test_hand_cases_cover_all_seventeen_rules():
    assert {c[2] for c in hand_cases()} == set(RULES)


def test_each_reserved_and_absent_byte_has_its_own_drop():
    pose = head(B0, 0, **POSE_FIELDS)
    for i in cq.RESERVED_BYTES:
        assert cq.drop_reasons(patch(FULL, (i, b"\x01"))) == ["reserved-nonzero"], i
    for off, n, bit in cq.ABSENT_SPANS:
        if bit == B0:
            continue
        for i in range(off, off + n):
            assert cq.drop_reasons(patch(pose, (i, b"\x80"))) == ["absent-nonzero"], i


def test_every_truncation_of_a_full_datagram_is_refused():
    for n in range(len(FULL)):
        assert cq.drop_reasons(FULL[:n]), n
    assert cq.drop_reasons(FULL) == []


def test_the_rules_are_numbered_as_the_headers_number_them():
    assert cq.DROP_CODES == CODES
    assert [cq.DROP_CODES[r] for r in RULES] == list(range(1, 18))
    assert cq.DROP_ORDER == 18


# --- the vectors ------------------------------------------------------------------------------------------------------

def read_vectors():
    lines = VECTORS.read_text(encoding="ascii").split("\n")
    assert lines[-1] == "" and lines[0] == "clqm-vectors\t1"
    assert lines[1].startswith("codes\t") and lines[2].startswith("fields\t") and lines[3].startswith("records\t")
    recs = [ln.split("\t", 2) for ln in lines[4:-1]]
    assert len(recs) == int(lines[3].split("\t")[1]) and len({r[0] for r in recs}) == len(recs)
    return lines, [(n, bytes.fromhex(h), r) for n, h, r in recs]


def test_the_vector_file_is_what_clqm_writes_now_and_is_ascii_with_lf():
    raw = VECTORS.read_bytes()
    assert b"\r" not in raw and raw.isascii()
    assert raw == cq.vectors_text().encode("ascii")


def test_the_vector_file_agrees_with_the_references_and_holds_each_rule_alone_and_each_pair_in_order():
    _lines, recs = read_vectors()
    alone, pairs = set(), set()
    for name, data, result in recs:
        reasons = cq.drop_reasons(data)
        assert result == cq.result_line(data), name
        if not reasons:
            assert result.startswith("ok\t"), name
            continue
        assert result == "drop\t%d" % CODES[reasons[0]], name
        if len(reasons) == 1:
            alone.add(reasons[0])
        if name.startswith("order-"):
            pairs.add((reasons[0], reasons[1]))
    assert alone == set(RULES)
    for a, b in zip(RULES[1:], RULES[2:]):         # rule 1 reads nothing else, so it has no pair
        assert (a, b) in pairs, (a, b)
    assert sum(1 for _n, _d, r in recs if r.startswith("ok\t")) >= 40


def test_clqm_check_command():
    assert cq.main(["check", str(VECTORS)]) == 0
    assert cq.main(["check"]) == 2


# --- the C ------------------------------------------------------------------------------------------------------------

CFLAGS = ("-std=c99", "-Wall", "-Wextra", "-ffp-contract=off", "-Werror", "-Wpedantic")
SAN = ("-O1", "-fsanitize=address,undefined", "-fno-sanitize-recover=all")

# The driver, one command per stdin line and one reply line each:
#   decode HEX       cl_qm_decode into a block filled with 0xA5 ("-": no byte); the line clqm.result_line writes, and BAD-OUT when a
#                    drop changed the block
#   init             cl_qm_init                    (every command below replies "RESULT SNAPSHOT": clqm.Step.snapshot after it)
#   pack ID          cl_qm_set_pack
#   feed NOW HEX     cl_qm_step
#   live NOW FROM HEX   cl_qm_step_live; its reply ends with the count of another sender's
#   tick NOW         cl_qm_tick
#   consts           the headers' constants, as NAME=VALUE
# Every input is copied into a heap block of exactly its length.
DRIVER_C = r"""
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "cl_qm.h"

static cl_qm_ctx ctx;

static unsigned char *unhex(const char *s, size_t *len)
{
	size_t n, i;
	unsigned char *p;

	if (s[0] == '-' && s[1] == 0) {
		*len = 0;
		return NULL;
	}
	n = strlen(s) / 2;
	p = malloc(n ? n : 1);
	for (i = 0; i < n; i++) {
		unsigned v;
		sscanf(s + 2 * i, "%2x", &v);
		p[i] = (unsigned char)v;
	}
	*len = n;
	return p;
}

static void print_qm(const cl_qm *q)
{
	unsigned i;

	printf("ok\t%04x\t%u\t%016" PRIx64 "\t%016" PRIx64 "\t%08lx\t%08lx\t%ld\t%ld\t%u\t%d\t%d\t%u\t%lu\t%lu\t%lu\t%u\t%u\t%u\t%u\t",
		(unsigned)q->flags, (unsigned)q->nsections, q->seq, q->mono_ns, (unsigned long)q->map_id, (unsigned long)q->route_id,
		(long)q->x_cm, (long)q->y_cm, (unsigned)q->heading_cdeg, (int)q->speed_cms, (int)q->yaw_mrads, (unsigned)q->pose_age_ms,
		(unsigned long)q->turn_dist_dm, (unsigned long)q->remain_dm, (unsigned long)q->remain_s, (unsigned)q->arrival_min,
		(unsigned)q->remain_age_ms, (unsigned)q->turn, (unsigned)q->limit_kmh);
	if (q->street_len == 0)
		printf("-");
	for (i = 0; i < q->street_len; i++)
		printf("%02x", (unsigned)q->street[i]);
	printf("\t%d\t%u\t", (int)q->has_path, (unsigned)q->path_age_ms);
	if (q->path_count == 0)
		printf("-");
	for (i = 0; i < q->path_count; i++)
		printf("%s%d:%d", i ? "," : "", (int)q->path_x_cm[i], (int)q->path_y_cm[i]);
	printf("\t%d\t%u\t", (int)q->has_objects, (unsigned)q->obj_age_ms);
	if (q->obj_count == 0)
		printf("-");
	for (i = 0; i < q->obj_count; i++)
		printf("%s%u:%d:%d:%u:%u:%u:%u", i ? "," : "", (unsigned)q->obj[i].cls, (int)q->obj[i].x_cm, (int)q->obj[i].y_cm,
			(unsigned)q->obj[i].heading_cdeg, (unsigned)q->obj[i].length_dm, (unsigned)q->obj[i].width_dm,
			(unsigned)q->obj[i].height_dm);
}

/* The car's own speed in the view, which the lines above leave out. */
static void car(const char *hex, size_t *len)
{
	unsigned char *p = unhex(hex, len);
	cl_qm q;

	if (cl_qm_decode(p, *len, &q) == CL_QM_OK)
		printf("%d %d\n", (int)q.car_cms, (int)q.speed_cms);
	else
		printf("drop\n");
	free(p);
}

static void snap(int r)
{
	int i;

	printf("%d %d %d %" PRIu64 " %" PRIu64, r, (int)ctx.qm_fresh, (int)ctx.map_ok, ctx.accepted, ctx.restarts);
	for (i = 0; i < CL_QM_STEP_DROPS; i++)
		printf(" %" PRIu64, ctx.drops[i]);
	printf(" %" PRIu64 " %" PRIu64 " ", cl_qm_since_accepted(&ctx), cl_qm_since_rejected(&ctx));
	print_qm(&ctx.view);
	printf("\n");
}

#define C(name) printf(#name "=%ld\n", (long)(name))

int main(void)
{
	char line[8192];

	cl_qm_init(&ctx);
	while (fgets(line, sizeof line, stdin)) {
		char cmd[16], arg[4096];
		unsigned long long now;
		size_t len;
		unsigned char *p;

		line[strcspn(line, "\n")] = 0;
		if (sscanf(line, "%15s", cmd) != 1)
			return 2;
		if (strcmp(cmd, "decode") == 0) {
			cl_qm a, b;
			int r;

			sscanf(line, "%*s %4095s", arg);
			p = unhex(arg, &len);
			memset(&a, 0xA5, sizeof a);
			memset(&b, 0xA5, sizeof b);
			r = cl_qm_decode(p, len, &a);
			if (r != CL_QM_OK) {
				printf(memcmp(&a, &b, sizeof a) == 0 ? "drop\t%d\n" : "BAD-OUT\t%d\n", r);
			} else {
				print_qm(&a);
				printf("\n");
			}
			free(p);
		} else if (strcmp(cmd, "car") == 0) {
			sscanf(line, "%*s %4095s", arg);
			car(arg, &len);
		} else if (strcmp(cmd, "init") == 0) {
			cl_qm_init(&ctx);
			snap(0);
		} else if (strcmp(cmd, "pack") == 0) {
			sscanf(line, "%*s %llu", &now);
			cl_qm_set_pack(&ctx, (uint32_t)now);
			snap(0);
		} else if (strcmp(cmd, "feed") == 0) {
			int r;

			sscanf(line, "%*s %llu %4095s", &now, arg);
			p = unhex(arg, &len);
			r = cl_qm_step(&ctx, now, p, len);
			free(p);
			snap(r);
		} else if (strcmp(cmd, "live") == 0) {
			unsigned long long from;
			int r;

			sscanf(line, "%*s %llu %llu %4095s", &now, &from, arg);
			p = unhex(arg, &len);
			r = cl_qm_step_live(&ctx, now, from, p, len);
			free(p);
			printf("%" PRIu64 " ", ctx.others);
			snap(r);
		} else if (strcmp(cmd, "tick") == 0) {
			sscanf(line, "%*s %llu", &now);
			cl_qm_tick(&ctx, now);
			snap(0);
		} else if (strcmp(cmd, "consts") == 0) {
			C(CL_QM_VERSION); C(CL_QM_PORT); C(CL_QM_HEAD_BYTES); C(CL_QM_MAX_BYTES); C(CL_QM_MAX_SECTIONS);
			C(CL_QM_PATH_MIN); C(CL_QM_PATH_MAX); C(CL_QM_OBJ_MAX); C(CL_QM_OBJ_BYTES); C(CL_QM_STREET_MAX);
			C(CL_QM_XY_ABS_MAX); C(CL_QM_HEADING_MAX); C(CL_QM_ARRIVAL_MAX); C(CL_QM_LIMIT_MAX);
			C(CL_QM_F_POSE); C(CL_QM_F_MAP); C(CL_QM_F_ROUTE); C(CL_QM_F_TURN); C(CL_QM_F_REMAIN); C(CL_QM_F_ARRIVAL);
			C(CL_QM_F_STREET); C(CL_QM_F_LIMIT); C(CL_QM_F_SIM); C(CL_QM_F_CUT); C(CL_QM_F_RESERVED);
			C(CL_QM_SEC_PATH); C(CL_QM_SEC_OBJECTS); C(CL_QM_SEC_SPEED);
			C(CL_QM_DROP_LENGTH); C(CL_QM_DROP_MAGIC); C(CL_QM_DROP_VERSION); C(CL_QM_DROP_FLAGS); C(CL_QM_DROP_RESERVED);
			C(CL_QM_DROP_ABSENT); C(CL_QM_DROP_DEPEND); C(CL_QM_DROP_RANGE); C(CL_QM_DROP_STREET); C(CL_QM_DROP_SEQ_ZERO);
			C(CL_QM_DROP_SECTIONS); C(CL_QM_DROP_BOUNDS); C(CL_QM_DROP_ORDER_TYPES); C(CL_QM_DROP_SEC_RESERVED);
			C(CL_QM_DROP_SEC_COUNT); C(CL_QM_DROP_OBJECT); C(CL_QM_DROP_TRAILING); C(CL_QM_DROP_COUNT);
			C(CL_QM_FRESH_MS); C(CL_QM_LIST_MS); C(CL_QM_REMAIN_MS); C(CL_QM_RESTART_MS); C(CL_QM_DROP_SEQ_ORDER);
			C(CL_QM_STEP_DROPS); C(CL_QM_SEND_MS); C(CL_QM_STEP_HELD);
		} else {
			return 2;
		}
		fflush(stdout);
	}
	return 0;
}
"""


def _missing(what):
    value = os.environ.get(REQUIRE_ENV)
    if value == "1":
        pytest.fail("%s=1 and an input of the QM feed tests is missing: %s" % (REQUIRE_ENV, what), pytrace=False)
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
    d = tmp_path_factory.mktemp("clqm" + request.param.strip("-"))
    opts = (request.param,)
    if request.param == "san":
        if not _sanitizers_run(gcc, d):
            pytest.skip("gcc here does not link and run -fsanitize=address,undefined")
        opts = SAN
    src, out = d / "driver.c", d / "driver"
    src.write_text(DRIVER_C, encoding="ascii")
    r = subprocess.run([gcc, *CFLAGS, *opts, "-I", str(CLUSTER), "-o", str(out), str(src),
                        *(str(CLUSTER / n) for n in ("cl_qm.c", "cl_step.c", "cl_feed.c")), "-lm"],
                       capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stderr
    return str(out)


def run(driver, lines):
    r = subprocess.run([driver], input="".join(ln + "\n" for ln in lines), capture_output=True, text=True, timeout=600)
    assert r.returncode == 0 and not r.stderr, (r.returncode, r.stderr)
    out = r.stdout.split("\n")
    assert out[-1] == "" and len(out) == len(lines) + 1
    return out[:-1]


def hx(b):
    return b.hex() or "-"


def test_the_c_decoder_agrees_with_every_vector(driver):
    _l, recs = read_vectors()
    got = run(driver, ["decode %s" % hx(b) for _n, b, _r in recs])
    bad = [(n, r, g) for (n, _b, r), g in zip(recs, got) if r != g]
    assert not bad, "%d of %d vectors differ, first: %r" % (len(bad), len(recs), bad[:3])


def test_the_c_refuses_every_truncation_and_agrees_with_clqm_on_each(driver):
    bufs = [FULL[:n] for n in range(len(FULL) + 1)] + [FULL + bytes(n) for n in (1, 7, 100, 1100)]
    got = run(driver, ["decode %s" % hx(b) for b in bufs])
    assert all(cq.result_line(b) == g for b, g in zip(bufs, got))
    assert all(g.startswith("drop") for b, g in zip(bufs, got) if b != FULL)


def test_the_c_agrees_on_each_hand_case_and_reserved_and_absent_byte(driver):
    pose = head(B0, 0, **POSE_FIELDS)
    bufs = [d for _n, d, _r in hand_cases()] + [patch(FULL, (i, b"\x01")) for i in cq.RESERVED_BYTES]
    bufs += [patch(pose, (i, b"\x80")) for off, n, bit in cq.ABSENT_SPANS if bit != B0 for i in range(off, off + n)]
    got = run(driver, ["decode %s" % hx(b) for b in bufs])
    assert all(cq.result_line(b) == g for b, g in zip(bufs, got))


def test_the_car_s_own_speed_is_section_3_s_or_the_head_s(driver):
    still, moving = dict(POSE), dict(POSE, speed=-700)
    own = struct.pack("<hH", 1234, 0)
    cases = [(cq.encode(1, pose=still), 0), (cq.encode(1, pose=moving), -700), (cq.encode(1, pose=still, extra=[(3, 1, own, 0)]), 1234),
             (cq.encode(1, pose=still, extra=[(3, 1, struct.pack("<hH", -1234, 0), 0)]), -1234),
             # another form of the section is a type nobody knows: the datagram counts, its speed is the head's
             (cq.encode(1, pose=moving, extra=[(3, 2, own, 0)]), -700), (cq.encode(1, pose=moving, extra=[(3, 1, own * 2, 0)]), -700),
             (cq.encode(1, pose=moving, extra=[(3, 1, struct.pack("<hH", 1234, 1), 0)]), -700),
             (cq.encode(1, pose=moving, extra=[(3, 0, b"", 0)]), -700),
             (cq.encode(1, pose=moving, extra=[(4, 1, own, 0)]), -700)]
    assert [cq.decode(b).car for b, _w in cases] == [w for _b, w in cases]
    assert run(driver, ["car " + hx(b) for b, _w in cases]) == ["%d %d" % (w, cq.decode(b).speed) for b, w in cases]


def rand_valid(rng, seq=None):
    """A seeded honest datagram: each part present about half the time, with the rules between fields kept."""
    kw = {}
    if rng.random() < 0.85:
        kw["pose"] = dict(x=rng.choice((0, -10_000_000, 10_000_000, rng.randrange(-10_000_000, 10_000_001))),
                          y=rng.randrange(-10_000_000, 10_000_001), heading=rng.choice((0, 35999, rng.randrange(36000))),
                          speed=rng.randrange(-32768, 32768), yaw=rng.randrange(-32768, 32768),
                          age=rng.choice((0, 1, 499, 500, 501, 0xFFFF, rng.randrange(0x10000))))
    if rng.random() < 0.7:
        kw["map_id"] = rng.choice((1, 0x51D0A001, 0xFFFFFFFF, rng.randrange(1, 1 << 32)))
        if rng.random() < 0.7:
            kw["route_id"] = rng.randrange(1, 1 << 32)
            if rng.random() < 0.6:
                kw["turn"] = (rng.randrange(1, 5), rng.randrange(1 << 32))
                if rng.random() < 0.5:
                    kw["street"] = rng.choice(("A", "Müller", "x" * 40, "€" * 13, "\U0001F697" * 10, "Sample Street"))
            if rng.random() < 0.6:
                kw["remaining"] = (rng.randrange(1 << 32), rng.randrange(1 << 32), rng.choice((0, 2999, 3000, rng.randrange(0x10000))))
                if rng.random() < 0.6:
                    kw["arrival"] = rng.randrange(1440)
        if "pose" in kw and rng.random() < 0.5:
            kw["limit"] = rng.randrange(1, 251)
    if "pose" in kw:
        if rng.random() < 0.6:
            kw["path"] = (rng.choice((0, 999, 1000, rng.randrange(0x10000))),
                          [(rng.randrange(-32768, 32768), rng.randrange(-32768, 32768)) for _ in range(rng.randrange(2, 61))])
        if rng.random() < 0.6:
            kw["objects"] = (rng.choice((0, 999, 1000, rng.randrange(0x10000))),
                             [(rng.randrange(0, 9), rng.randrange(-32768, 32768), rng.randrange(-32768, 32768), rng.randrange(36000),
                               rng.randrange(1, 256), rng.randrange(1, 256), rng.randrange(1, 256)) for _ in range(rng.randrange(33))])
        if rng.random() < 0.15:
            kw["extra"] = [(rng.randrange(3, 256), rng.randrange(256), bytes(4 * rng.randrange(6)), rng.randrange(0x10000))]
    return cq.encode(rng.randrange(1, 1 << 64) if seq is None else seq, rng.getrandbits(64), simulated=rng.random() < 0.5,
                     cut=rng.random() < 0.2, **kw)


def damage(rng, buf):
    b = bytearray(buf)
    if not b:
        return bytes(rng.randrange(1, 200))
    r = rng.random()
    if r < 0.5:
        for _ in range(rng.randrange(1, 4)):
            b[rng.randrange(len(b))] = rng.choice((0, 1, 2, 3, 5, 0x20, 0x7F, 0x80, 0xFF, rng.randrange(256)))
    elif r < 0.7:
        off = rng.choice((4, 5, 6, 7, 8, 24, 28, 32, 40, 46, 60, 64, 65, 66, 67, 68, 108, 127, 128, 129, 130, 131, 134, 136))
        b[off % len(b)] = rng.randrange(256)
    elif r < 0.85:
        b = b[:rng.randrange(len(b) + 1)]
    else:
        b += bytes(rng.randrange(1, 60))
    return bytes(b)


def corpus(n=4000, seed=4417):
    rng = random.Random(seed)
    out = [rand_valid(rng) for _ in range(n // 4)]
    out += [damage(rng, rand_valid(rng)) for _ in range(n // 2)]
    _l, recs = read_vectors()
    out += [damage(rng, d) for _n, d, _r in recs] + [d for _n, d, _r in recs]
    return out


def test_the_c_decoder_agrees_with_clqm_on_a_seeded_corpus_that_reaches_every_rule(driver):
    bufs = corpus()
    assert {(cq.drop_reasons(b) or ["ok"])[0] for b in bufs} == set(RULES) | {"ok"}
    got = run(driver, ["decode %s" % hx(b) for b in bufs])
    bad = [(b.hex(), cq.result_line(b), g) for b, g in zip(bufs, got) if cq.result_line(b) != g]
    assert not bad, "%d of %d differ, first: %r" % (len(bad), len(bufs), bad[:2])


def test_the_headers_constants_are_clqms(driver):
    out = subprocess.run([driver], input="consts\n", capture_output=True, text=True, timeout=60).stdout
    got = dict(ln.split("=") for ln in out.split())
    flags = {"POSE": cq.F_POSE, "MAP": cq.F_MAP, "ROUTE": cq.F_ROUTE, "TURN": cq.F_TURN, "REMAIN": cq.F_REMAIN,
             "ARRIVAL": cq.F_ARRIVAL, "STREET": cq.F_STREET, "LIMIT": cq.F_LIMIT, "SIM": cq.F_SIM, "CUT": cq.F_CUT,
             "RESERVED": cq.F_RESERVED}
    want = {"CL_QM_VERSION": cq.VERSION, "CL_QM_PORT": cq.PORT, "CL_QM_HEAD_BYTES": 128, "CL_QM_MAX_BYTES": 1200,
            "CL_QM_MAX_SECTIONS": 8, "CL_QM_PATH_MIN": 2, "CL_QM_PATH_MAX": 60, "CL_QM_OBJ_MAX": 32, "CL_QM_OBJ_BYTES": 12,
            "CL_QM_STREET_MAX": 40, "CL_QM_XY_ABS_MAX": cq.XY_ABS_MAX, "CL_QM_HEADING_MAX": cq.HEADING_MAX,
            "CL_QM_ARRIVAL_MAX": cq.ARRIVAL_MAX, "CL_QM_LIMIT_MAX": cq.LIMIT_MAX, "CL_QM_SEC_PATH": 1, "CL_QM_SEC_OBJECTS": 2, "CL_QM_SEC_SPEED": 3,
            "CL_QM_DROP_COUNT": 18, "CL_QM_FRESH_MS": cq.FRESH_MS, "CL_QM_LIST_MS": cq.LIST_MS, "CL_QM_REMAIN_MS": cq.REMAIN_MS,
            "CL_QM_RESTART_MS": cq.RESTART_MS, "CL_QM_DROP_SEQ_ORDER": 18, "CL_QM_STEP_DROPS": 19,
            "CL_QM_SEND_MS": cq.TICK_MS, "CL_QM_STEP_HELD": HELD}
    want.update({"CL_QM_F_" + k: v for k, v in flags.items()})
    c_names = ["LENGTH", "MAGIC", "VERSION", "FLAGS", "RESERVED", "ABSENT", "DEPEND", "RANGE", "STREET", "SEQ_ZERO", "SECTIONS",
               "BOUNDS", "ORDER_TYPES", "SEC_RESERVED", "SEC_COUNT", "OBJECT", "TRAILING"]
    want.update({"CL_QM_DROP_" + n: i + 1 for i, n in enumerate(c_names)})
    assert {k: int(v) for k, v in got.items()} == want


# --- the step ---------------------------------------------------------------------------------------------------------

class Both:
    """The C step (a driver process kept open) and the clqm model, called together: every reply is compared."""

    def __init__(self, driver):
        self.p = subprocess.Popen([driver], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.m = cq.Step()
        self.r = None
        self._ask("init")

    def reset(self):
        self.m = cq.Step()
        self.r = 0
        self._ask("init")

    def close(self):
        self.p.stdin.close()
        self.p.wait(timeout=60)

    def _ask(self, line, expect=None):
        self.p.stdin.write(line + "\n")
        self.p.stdin.flush()
        got = self.p.stdout.readline().rstrip("\n")
        if expect is not None:
            assert got == "%d %s" % (self.r, self.m.snapshot()), (line, got, "%d %s" % (self.r, self.m.snapshot()))
        return got

    def pack(self, map_id):
        self.m.set_pack(map_id)
        self.r = 0
        self._ask("pack %d" % map_id, True)

    def step(self, now, buf):
        self.r = self.m.step(now, buf)
        self._ask("feed %d %s" % (now, hx(buf)), True)
        return self.r

    def tick(self, now):
        self.m.tick(now)
        self.r = 0
        self._ask("tick %d" % now, True)


@pytest.fixture
def both(driver):
    b = Both(driver)
    yield b
    b.close()


POSE = dict(x=100, y=200, heading=300, speed=0, yaw=0, age=0)


def dgq(seq, age=0, **kw):
    base = dict(pose=dict(POSE, age=age))
    base.update(kw)
    return cq.encode(seq, 0, **base)


def test_the_order_rule_and_the_restart_rule_at_their_edges(both):
    assert both.step(1000, dgq(5)) == 0
    for seq in (5, 4, 1):
        assert both.step(1100, dgq(seq)) == 18
    assert both.m.drops[18] == 3 and both.m.accepted == 1 and both.m.restarts == 0
    assert both.step(1999, dgq(5)) == 18                          # 999 ms since the last accepted: still an order drop
    assert both.step(2000, dgq(4)) == 0                           # 1000 ms: a sender restart
    assert both.m.restarts == 1 and both.m.last_seq == 4
    assert both.step(2001, dgq(5)) == 0 and both.m.restarts == 1  # a higher seq is never a restart
    assert both.step(3001, dgq(5)) == 0 and both.m.restarts == 2  # equal seq after 1000 ms
    assert both.step(3002, dgq(6)) == 0


def test_a_dropped_datagram_changes_nothing_but_its_counter_and_the_rejected_age(both):
    assert both.step(0, dgq(1, objects=(0, [(1, 1, 1, 1, 1, 1, 1)]))) == 0
    before = both.m.view
    for i, bad in enumerate((b"", FULL[:100], patch(FULL, (8, bytes(8))), patch(FULL, (4, b"\x07")))):
        r = both.step(10 + i, bad)
        assert r in (1, 3, 10)
    assert both.m.view.objects == before.objects and both.m.accepted == 1
    assert (both.m.drops[1], both.m.drops[3], both.m.drops[10]) == (2, 1, 1)
    assert both.m.since_accepted() == 13 and both.m.since_rejected() == 0
    both.tick(20)
    assert both.m.since_accepted() == 20 and both.m.since_rejected() == 7


def test_nothing_accepted_yet_reads_as_never(both):
    assert both.m.since_accepted() == NEVER and both.m.since_rejected() == NEVER
    both.tick(5000)
    assert not both.m.qm_fresh and both.m.view == cq.Qm()
    both.step(5001, b"\x00" * 5)
    assert both.m.since_accepted() == NEVER and both.m.since_rejected() == 0


@pytest.mark.parametrize("age", [0, 1, 250, 499, 500])
def test_qm_fresh_at_each_edge_of_its_two_bounds(both, age):
    both.step(1000, dgq(1, age=age))
    for since in range(0, 520):
        both.tick(1000 + since)
        want = since < 500 and age + since <= 500
        assert bool(both.m.qm_fresh) == want, (age, since)
        assert bool(both.m.view.flags & cq.F_POSE) == want


def test_qm_fresh_needs_a_pose_in_the_last_accepted_datagram(both):
    both.step(0, dgq(1))
    assert both.m.qm_fresh
    both.step(10, cq.encode(2, simulated=True))
    assert not both.m.qm_fresh and both.m.view.flags == cq.F_SIM         # the older pose is not held over
    both.step(20, dgq(3))
    assert both.m.qm_fresh


def test_each_part_has_its_own_age_the_pose_group_lives_with_the_pose(both):
    kw = dict(map_id=7, route_id=8, turn=(2, 99), street="Abc", limit=30, remaining=(1, 2, 0), arrival=9, simulated=True, cut=True,
              path=(0, [(0, 0), (1, 1)]), objects=(0, [(1, 1, 1, 1, 1, 1, 1)]))
    both.pack(7)
    both.step(0, dgq(1, age=100, **kw))
    for since in (0, 399, 400, 401, 499, 500, 501, 999, 1000, 1001, 2999, 3000, 3001, 5000):
        both.tick(since)
        v = both.m.view
        pose_on = since < 500 and 100 + since <= 500
        assert bool(v.flags & cq.F_POSE) == pose_on and bool(both.m.qm_fresh) == pose_on
        for bit in (cq.F_MAP, cq.F_ROUTE, cq.F_TURN, cq.F_STREET, cq.F_LIMIT):
            assert bool(v.flags & bit) == pose_on
        assert (v.turn, v.limit, v.street, v.map_id, v.route_id) == ((2, 30, b"Abc", 7, 8) if pose_on else (0, 0, b"", 0, 0))
        assert bool(both.m.map_ok) == pose_on
        assert v.has_path == (since <= 1000) and v.has_objects == (since <= 1000)
        assert bool(v.flags & cq.F_REMAIN) == (since <= 3000) and bool(v.flags & cq.F_ARRIVAL) == (since <= 3000)
        assert (v.remain_dm, v.remain_s, v.arrival) == ((1, 2, 9) if since <= 3000 else (0, 0, 0))
        assert v.flags & (cq.F_SIM | cq.F_CUT) == cq.F_SIM | cq.F_CUT


def test_the_lists_and_the_remaining_values_age_by_their_own_age_field(both):
    for path_age, obj_age, rem_age in ((0, 0, 0), (999, 1000, 2999), (1000, 1001, 3000), (1, 500, 3001), (0xFFFF, 0xFFFF, 0xFFFF)):
        both.reset()
        both.step(0, cq.encode(1, pose=dict(POSE), map_id=1, route_id=2, remaining=(5, 6, rem_age), path=(path_age, [(1, 1), (2, 2)]),
                               objects=(obj_age, [(1, 1, 1, 1, 1, 1, 1)])))
        for since in (0, 1, 2, 499, 500, 999, 1000, 1001, 2999, 3000, 3001):
            both.tick(since)
            assert both.m.view.has_path == (path_age + since <= 1000), (path_age, since)
            assert both.m.view.has_objects == (obj_age + since <= 1000), (obj_age, since)
            assert bool(both.m.view.flags & cq.F_REMAIN) == (rem_age + since <= 3000), (rem_age, since)


def test_nothing_is_held_over_a_newer_datagram_without_a_part_has_none(both):
    both.step(0, dgq(1, objects=(0, [(1, 1, 1, 1, 1, 1, 1)]), path=(0, [(1, 1), (2, 2)]), map_id=3, route_id=4,
                     remaining=(1, 1, 0)))
    assert both.m.view.has_objects and both.m.view.has_path
    both.step(50, dgq(2))
    v = both.m.view
    assert not v.has_objects and not v.has_path and not v.flags & (cq.F_MAP | cq.F_REMAIN) and v.map_id == 0
    both.step(100, dgq(3, objects=(0, [])))
    assert both.m.view.has_objects and both.m.view.objects == []         # "sees nothing" is not "no source"


def test_the_wrong_map_and_no_pack_leave_the_path_and_the_objects_drawn(both):
    kw = dict(map_id=0x51D0A001, path=(0, [(1, 1), (2, 2)]), objects=(0, [(1, 1, 1, 1, 1, 1, 1)]))
    both.step(0, dgq(1, **kw))
    assert both.m.qm_fresh and not both.m.map_ok                          # no pack
    both.pack(0x51D0A002)
    assert not both.m.map_ok
    both.pack(0x51D0A001)
    assert both.m.map_ok and both.m.view.has_path and both.m.view.has_objects
    both.step(10, dgq(2, path=(0, [(1, 1), (2, 2)])))                    # no map id in the datagram
    assert not both.m.map_ok and both.m.view.has_path
    both.step(20, dgq(3, **kw))
    assert both.m.map_ok
    both.tick(20 + 500)
    assert not both.m.map_ok and not both.m.qm_fresh
    both.pack(0)
    both.step(1000, dgq(4, **kw))
    assert not both.m.map_ok


def test_a_clock_that_stands_still_or_goes_back_is_taken_at_the_latest_now(both):
    both.step(5000, dgq(1))
    both.tick(5000)
    both.tick(4000)
    assert both.m.now == 5000 and both.m.qm_fresh
    both.step(1000, dgq(2))
    assert both.m.last_ms == 5000 and both.m.accepted == 2 and both.m.since_accepted() == 0
    both.tick(5499)
    assert both.m.qm_fresh
    both.tick(5500)
    assert not both.m.qm_fresh


def rand_stream(rng, n=70):
    """A seeded stream of (now, bytes or None for a tick): honest datagrams (mostly rising seq), damaged ones, repeats, restarts,
    and clock steps taken at the edges of every age bound."""
    out, now, seq = [], 100_000, 0
    for _ in range(n):
        now += rng.choice((0, 0, 1, 2, 10, 49, 50, 51, 100, 400, 450, 498, 499, 500, 501, 600, 998, 999, 1000, 1001, 1500, 2998,
                           2999, 3000, 3001, 5000))
        r = rng.random()
        if r < 0.55:
            seq += rng.choice((1, 1, 1, 5))
            out.append((now, rand_valid(rng, seq)))
        elif r < 0.65:
            out.append((now, rand_valid(rng, max(1, seq - rng.choice((0, 0, 1, 3))))))
        elif r < 0.75:
            seq = rng.choice((1, 2, 3))
            out.append((now, rand_valid(rng, seq)))
        elif r < 0.85:
            out.append((now, damage(rng, rand_valid(rng, seq + 1))))
        elif r < 0.9:
            out.append((now - rng.choice((1, 5, 100)), rand_valid(rng, seq + 1)))
            seq += 1
        else:
            out.append((now, None))
    return out


def test_the_c_step_agrees_with_the_model_on_seeded_random_streams(driver):
    rng = random.Random(8130)
    for stream_no in range(40):
        pack = rng.choice((0, 0x51D0A001, 1, 0xFFFFFFFF))
        lines = ["init", "pack %d" % pack]
        model = cq.Step()
        model.set_pack(pack)
        want = ["0 " + cq.Step().snapshot(), "0 " + model.snapshot()]
        for now, buf in rand_stream(rng):
            if buf is None:
                model.tick(now)
                lines.append("tick %d" % now)
                want.append("0 " + model.snapshot())
            else:
                r = model.step(now, buf)
                lines.append("feed %d %s" % (now, hx(buf)))
                want.append("%d %s" % (r, model.snapshot()))
        got = run(driver, lines)
        bad = [(i, lines[i], w, g) for i, (w, g) in enumerate(zip(want, got)) if w != g]
        assert not bad, (stream_no, bad[:1])


# --- the play file ----------------------------------------------------------------------------------------------------

# --- the live step: one sender ------------------------------------------------------------------------------------------

HELD, ORDER = 19, 18            # cl_qm_step_live's results beside 0
MS = 10**6
UP = 3_600_000                  # the sending host's clock [ms] at this host's 0


class Live(cq.Step):
    """cl_qm_step_live written again: the last accepted datagram of the one sender that is followed."""

    def __init__(self):
        super().__init__()
        self.run, self.others, self.waiting = cf50.Run(), 0, 0

    def live(self, now, who, buf):
        now = self._advance(now)
        reasons = cq.drop_reasons(buf)
        if reasons:
            return self._reject(now, cq.DROP_CODES[reasons[0]])
        q, followed = cq.decode(buf), self.run.now and self.run.now[0]
        got = self.run.take(now, who, q.seq, q.mono_ns)
        if got == cf50.ORDER_HELD:
            return HELD
        if got == cf50.ORDER_DROP:
            self.waiting += who != followed
            return self._reject(now, ORDER)
        self.restarts += got == cf50.ORDER_RESTART
        self.others, self.waiting = self.others + (self.waiting if who == followed else 0), 0
        self.last, self.last_ms, self.last_seq = q, now, q.seq
        self.accepted += 1
        self._view()
        return 0


def played(driver, sent):
    """(ms, sender, datagram)s, in the order they came, through the C and the model, which must agree on each: the results by sender and
    the model."""
    m, want, results = Live(), [], {}
    for now, who, buf in sent:
        r = m.live(now, who, buf)
        results.setdefault(who, []).append((now, r))
        want.append("%d %d %s" % (m.others, r, m.snapshot()))
    got = run(driver, ["init"] + ["live %d %d %s" % (now, who, hx(buf)) for now, who, buf in sent])[1:]
    bad = [(i, sent[i][:2], w, g) for i, (w, g) in enumerate(zip(want, got)) if w != g]
    assert len(got) == len(want) and not bad, bad[:1]
    return results, m


def stream(who, t0, t1, seq=1, every=50, up=UP, x=0):
    """One sender's datagrams from t0 to t1, one per `every` ms: the seq counts from `seq`, the clock is its host's."""
    return [(t, who, cq.encode(seq + k, (up + t) * MS, pose=dict(POSE, x=x), limit=50 if x == 0 else 120, map_id=1))
            for k, t in enumerate(range(t0, t1, every))]


def merged(*streams):
    return sorted((d for s in streams for d in s), key=lambda d: d[0])


def taken(results, who):
    return [t for t, r in results.get(who, []) if r == 0]


def test_a_second_sender_with_a_far_higher_seq_never_reaches_the_view(driver):
    """The Orin's sender every 50 ms, another one every 500 ms with a seq from 2^40, for 30 s."""
    right, second = stream(1, 0, 30000), stream(2, 10, 30010, seq=1 << 40, every=500, x=999)
    assert (len(right), len(second)) == (600, 60)
    results, m = played(driver, merged(right, second))
    assert taken(results, 2) == [] and len(taken(results, 1)) == 599, "the first one is held until the second"
    assert m.view.x == 0 and m.view.limit == 50 and m.restarts == 0
    assert m.others == 59 == m.drops[ORDER], "all but the one that came while the first was held"


@pytest.mark.parametrize("every", [1, 20, 50, 200, 249])
def test_a_second_sender_at_any_pace_stays_out(driver, every):
    results, m = played(driver, merged(stream(1, 0, 3000), stream(2, 501, 3000, seq=1 << 40, every=every, x=999)))
    assert taken(results, 2) == [] and len(taken(results, 1)) == 59 and m.others >= len(results[2]) - 50 // every - 1


@pytest.mark.parametrize("gap", [0, 50, 200, 700, 3000])
def test_a_sender_that_starts_again_on_its_host_comes_in_after_a_quarter_second(driver, gap):
    """Its seq is 1 again, its clock goes on, its port is another. No second sender is counted."""
    last = 2000
    start = last + 50 + gap
    results, m = played(driver, merged(stream(1, 0, last + 1, seq=500), stream(2, start, start + 2000)))
    first = taken(results, 2)[0]
    assert first - last <= max(250, gap + 50 + (100 if gap >= 950 else 0)) + 50 and first - last < 1000 + gap
    assert m.restarts == 1 and m.others == 0 and taken(results, 2) == list(range(first, start + 2000, 50))


def test_a_sender_whose_host_started_again_comes_in_after_the_restart_time(driver):
    results, m = played(driver, merged(stream(1, 0, 2001, seq=500), stream(1, 2100, 5000, up=-2000)))
    back = [t for t in taken(results, 1) if t > 2000]
    assert back[0] == 3050 and m.restarts == 1, "1000 ms after the last one, once it has lasted 50 ms"
    results, m = played(driver, merged(stream(1, 0, 2001, seq=500), stream(1, 9000, 11000, up=-8000)))
    assert [t for t in taken(results, 1) if t > 2000][0] == 9050 and m.others == 0


def test_after_datagrams_that_were_lost_the_sender_goes_on(driver):
    """At this feed's tick: with the vehicle feed's, a burst of five lost would shut the sender out for a second."""
    for lost in range(30):
        results, m = played(driver, [d for k, d in enumerate(stream(1, 0, 4000)) if not 20 <= k < 20 + lost])
        back = [t for t in taken(results, 1) if t >= 1000]
        assert back[0] == (20 + lost) * 50 + (50 if lost >= 19 else 0) and m.others == 0 and m.drops[ORDER] == 0, lost


def test_a_late_read_keeps_the_sender_that_was_followed(driver):
    """The program stood for `stall` ms, and both senders' datagrams wait: whichever is read first, the one followed holds the view."""
    for stall in (100, 300, 600, 900):
        both_wait = merged(stream(1, 1000, 1000 + stall), stream(2, 1000, 1000 + stall, seq=1 << 40, x=999))
        for order in (both_wait, sorted(both_wait, key=lambda d: -d[1])):
            sent = stream(1, 0, 1000) + [(1000 + stall, who, d) for _t, who, d in order] + stream(1, 1050 + stall, 3000, seq=22 + stall // 50)
            _results, m = played(driver, sent)
            assert m.run.now[0] == 1 and m.view.x == 0, stall


def test_a_forger_of_the_senders_own_port_has_to_follow_its_clock_and_its_seq(driver):
    """What the rule leaves open, and what it does not: from the right address and port a seq far on is dropped, the next one is taken."""
    right = stream(1, 0, 1000)
    results, _m = played(driver, right + [(1001, 1, cq.encode(1 << 40, (UP + 1001) * MS))])
    assert results[1][-1] == (1001, ORDER)
    results, m = played(driver, right + [(1001, 1, cq.encode(21, (UP + 1001) * MS, pose=dict(POSE, x=999)))])
    assert results[1][-1] == (1001, 0) and m.view.x == 999


def test_the_live_step_agrees_with_the_model_on_seeded_streams_of_three_senders(driver):
    rng, seen = random.Random(7194), set()
    for _ in range(40):
        runs, now, sent = [Runs(rng, rng.choice((UP, UP, 5))) for _ in range(3)], 0, []
        for _ in range(150):
            now += rng.choice((0, 1, 10, 49, 50, 50, 50, 51, 100, 249, 250, 251, 400, 999, 1000, 1001))
            who = rng.choice((0, 0, 0, 1, 2))
            seq, mono = runs[who].place(now)
            buf = cq.encode(max(1, seq), mono, pose=dict(POSE))
            sent.append((now, who + 1, damage(rng, buf) if rng.random() < 0.05 else buf))
        results, m = played(driver, sent)
        seen |= {r for rs in results.values() for _t, r in rs} | ({"others"} if m.others else set()) | ({"restart"} if m.restarts else set())
    assert {0, HELD, ORDER, "others", "restart"} <= seen


def test_the_play_file_is_parsed_encoded_and_makes_the_timeline_it_describes():
    states = cq.parse_play(PLAY.read_text(encoding="utf-8"))
    dgs = cq.play_datagrams(states)
    sent = [st for st in states if not st.silent]
    assert len(states) == 10 and len(dgs) == sum(st.hold_ms // 50 for st in sent) and len(sent) == 9
    assert all(cq.drop_reasons(d) == [] for _t, d in dgs)
    assert [cq.decode(d).seq for _t, d in dgs] == list(range(1, len(dgs) + 1))
    assert [t for t, _d in dgs][:3] == [0, 50, 100] and len({t for t, _d in dgs}) == len(dgs)
    starts, t = [], 0
    for st in states:
        starts.append(t)
        t += st.hold_ms
    by_t = dict(dgs)
    assert clmap.SAMPLE_MAP_ID == cq.decode(by_t[0]).map_id
    m = cq.Step()
    m.set_pack(clmap.SAMPLE_MAP_ID)
    seen = {}
    fresh = {}
    for now in range(0, starts[-1] + 501):
        if now in by_t:
            assert m.step(now, by_t[now]) == 0
        else:
            m.tick(now)
        fresh[now] = m.qm_fresh
        if now in starts:
            seen[starts.index(now)] = (m.qm_fresh, m.map_ok, m.view.has_objects, bool(m.view.flags & cq.F_TURN), m.view.turn)
    assert seen[0] == (True, True, True, True, 1) and seen[2][4] == 1
    assert seen[3][2] is False and seen[3][3] is True                      # objects lost, the turn still shown
    assert seen[4][3] is False                                             # after the turn: none
    assert seen[5][4] == 4 and seen[5][2] is True
    silent = starts[6]
    assert all(fresh[x] for x in range(0, silent + 431))                   # the pose stays fresh until the last send's 480 ms
    assert not fresh[silent + 431] and not any(fresh[x] for x in range(silent + 431, starts[8]))     # silence, then no pose
    assert seen[8][:3] == (True, False, True)                              # the wrong map: lanes off, path and objects drawn
    assert seen[9][0] and seen[9][1] and seen[9][4] == 4


def test_the_play_file_has_lf_and_no_address_and_parse_errors_are_named():
    text = PLAY.read_bytes().decode("utf-8")
    assert "\r" not in text and not re.search(r"\d+\.\d+\.\d+\.\d+", text)
    for bad in ("", "not json", "[]", '{"hold_ms": 0}', '{"hold_ms": 50, "color": 1}', '{"hold_ms": 5}', '{"hold_ms": 75}',
                '{"hold_ms": 50, "sim": "false"}',
                '{"hold_ms": 50, "cut": 1}', '{"hold_ms": 50, "silent": true, "map": 1}',
                '{"hold_ms": 50, "pose": {"x": 1}}', '{"hold_ms": true}', '{"hold_ms": 3600001}'):
        with pytest.raises(cq.QmError):
            cq.parse_play(bad)
    for bad in ('{"hold_ms": 50, "turn": [1, 5]}', '{"hold_ms": 50, "map": 1, "route": 2, "turn": [1, 1], "street": 5}',
                '{"hold_ms": 50, "map": 1, "pose": {"x": 0, "y": 0, "heading": 0, "speed": 0, "yaw": 0, "age": 0}, "limit": 300}'):
        with pytest.raises(cq.QmError, match="state 1"):
            cq.play_datagrams(cq.parse_play(bad))


def test_play_sends_the_datagrams_over_loopback_and_refuses_any_other_destination(tmp_path):
    srv = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    srv.bind(("127.0.0.1", 0))
    srv.settimeout(10)
    port = srv.getsockname()[1]
    got = []

    want = [d for _t, d in cq.play_datagrams(cq.parse_play(PLAY.read_text(encoding="utf-8")))]

    def recv():
        for _ in range(len(want)):
            got.append(srv.recvfrom(2000)[0])

    t = threading.Thread(target=recv)
    t.start()
    assert cq.play(str(PLAY), "127.0.0.1", port, 0.0) == len(want)
    t.join(timeout=20)
    srv.close()
    assert got == want
    for dest in ("192.168.1.1", "10.0.0.1", ".".join("8888"), "::1", "0.0.0.0"):
        with pytest.raises(cq.QmError):
            cq.play(str(PLAY), dest, port, 0.0)
    with pytest.raises(ValueError):
        cq.play(str(PLAY), "localhost", port, 0.0)
    assert cq.main(["play", str(PLAY), "--to", "10.1.2.3"]) == 2


# --- the package's rules ----------------------------------------------------------------------------------------------

def test_the_c_sources_take_the_standard_headers_only_no_float_no_allocation_lf_and_ascii():
    for name in ("cl_qm.c", "cl_qm.h", "cl_map.c", "cl_map.h"):
        raw = (CLUSTER / name).read_bytes()
        assert b"\r" not in raw and raw.isascii(), name
        text = raw.decode("ascii")
        incs = set(re.findall(r'^\s*#\s*include\s+(\S+)', text, re.M))
        assert incs <= {"<stdint.h>", "<stddef.h>", "<string.h>", '"cl_step.h"', '"cl_qm.h"', '"cl_map.h"'}, (name, incs)
        code = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
        assert not re.search(r"\b(float|double|long double)\b|\b\d+\.\d+f?\b", code), name
        assert not re.search(r"\b(malloc|calloc|realloc|free|socket|clock|time|printf|fopen|abort|exit)\s*\(", code), name
    py = (CLUSTER / "clqm.py").read_text(encoding="utf-8")
    assert "import clmap" not in py and "from clmap" not in py
