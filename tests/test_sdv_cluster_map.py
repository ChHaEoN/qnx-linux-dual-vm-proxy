"""The QM feed's map pack QCM1: the file in Python and in C, its thirteen refusals and the typed reads (sdv/cluster).

What is tested, and how:

- The layout: a small pack packed here by hand, byte by byte, at the offsets of a table written out here (head, each part)
  and not by clmap; clmap decodes it to what was put in, and refuses nothing. The made-up sample map has the junction the
  tests and the play file use, and nothing real.
- The refusals, thirteen, each broken alone by a hand case and by the vectors, in order where two apply; every count, offset,
  first+count and index tested at its last valid value and one past it; every truncation of the sample, and every one-byte
  growth; the 512 KiB bound at its edge; a hash that is wrong by one bit in any byte.
- The vectors: tests/fixtures/cluster/qcm1-vectors.txt is what clmap.vectors_text() writes now.
- The C: cl_map.c with a driver written here, by gcc with the design's flags and -Werror -Wpedantic, at -O0, at -O2
  and under the sanitizers where gcc links them, every input in a heap block of its exact length. It agrees with clmap on every
  vector, on a seeded corpus of damaged packs that reaches every refusal, and on the typed reads of every sound pack; a
  refusal leaves the caller's cl_map as it was; the header's constants are clmap's.
- The rules of the package: no pack file in the tree, a credit that is never empty, the made-up map named so.

Nothing here is a result: every value is a design value of sdv/cluster, a hand case or made-up geometry.

What this does NOT show: the converter that makes a pack from a real map, any real map's data, any drawing, the QNX build, and
any timing.

The Python half needs only the standard library. The C half needs gcc on Linux (WSL Ubuntu-24.04 or CI's tooling job); without
it those tests skip, and under SDV_REQUIRE_GEN=1 they fail instead.
"""
import os
import random
import shutil
import struct
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
CLUSTER = REPO / "sdv" / "cluster"
VECTORS = HERE / "fixtures" / "cluster" / "qcm1-vectors.txt"
REQUIRE_ENV = "SDV_REQUIRE_GEN"

_saved = sys.dont_write_bytecode
sys.dont_write_bytecode = True
if str(CLUSTER) not in sys.path:
    sys.path.insert(0, str(CLUSTER))
import clmap as cm  # noqa: E402

sys.dont_write_bytecode = _saved

CODES = {"size": 1, "magic": 2, "version": 3, "reserved": 4, "map-id": 5, "length": 6, "parts": 7, "hash": 8, "credit": 9,
         "line": 10, "building": 11, "lane": 12, "successor": 13}
RULES = list(CODES)


def fnv(data):
    """FNV-1a 32, written here with its published constants."""
    h = 0x811C9DC5
    for b in data:
        h = ((h ^ b) * 0x01000193) % (1 << 32)
    return h


def hand_pack():
    """A pack packed by hand, every field with bytes of its own: 2 lines, 1 building, 2 lanes, 3 successors, 6 points."""
    lines = struct.pack("<IHBB", 0, 2, 1, 0) + struct.pack("<IHBB", 2, 4, 5, 0)
    building = struct.pack("<IHH", 3, 3, 0x0A0B)
    lane0 = (struct.pack("<I", 0x01020304) + struct.pack("<I", 0) + struct.pack("<H", 3) + bytes([2, 0x32]) + struct.pack("<I", 0x11223344)
             + struct.pack("<I", 6) + bytes([3, 0, 0, 0]) + struct.pack("<I", 0) + struct.pack("<H", 2) + bytes([0, 0]))
    lane1 = (struct.pack("<I", 0x01020305) + struct.pack("<I", 3) + struct.pack("<H", 3) + bytes([0, 0]) + struct.pack("<I", 0x55667788)
             + struct.pack("<I", 9) + bytes([0, 0, 0, 0]) + struct.pack("<I", 2) + struct.pack("<H", 1) + bytes([0, 0]))
    succs = struct.pack("<III", 1, 0, 1)
    pts = [(1, -2), (0x00123456, -0x00654321), (7, 8), (9, 10), (-11, 12), (13, -14)]
    points = b"".join(struct.pack("<ii", x, y) for x, y in pts)
    text = b"(c) Hi" + b"Rue"
    body = lines + building + lane0 + lane1 + succs + points + text
    head = bytearray(64)
    head[0:4] = b"QCM1"
    head[4] = 1
    struct.pack_into("<I", head, 8, 0x0A0B0C0D)
    struct.pack_into("<I", head, 12, 64 + len(body))
    struct.pack_into("<I", head, 16, fnv(body))
    for off, v in ((20, 2), (24, 6), (28, 2), (32, 3), (36, 1), (40, len(text)), (44, 6)):
        struct.pack_into("<I", head, off, v)
    return bytes(head) + body, pts, text


def test_the_hand_packed_pack_decodes_to_what_was_put_in():
    buf, pts, text = hand_pack()
    assert cm.refuse_reasons(buf) == []
    p = cm.decode(buf)
    assert (p.map_id, p.length, p.credit_len, p.points, p.text) == (0x0A0B0C0D, len(buf), 6, pts, text)
    assert p.lines == [(0, 2, 1), (2, 4, 5)] and p.buildings == [(3, 3, 0x0A0B)] and p.succs == [1, 0, 1]
    l0, l1 = p.lanes
    assert (l0.id, l0.first_point, l0.count, l0.turn, l0.limit, l0.length, l0.name_off, l0.name_len, l0.first_succ, l0.succ_count) == (
        0x01020304, 0, 3, 2, 0x32, 0x11223344, 6, 3, 0, 2)
    assert (l1.id, l1.first_point, l1.turn, l1.limit, l1.length, l1.name_off, l1.name_len, l1.first_succ, l1.succ_count) == (
        0x01020305, 3, 0, 0, 0x55667788, 9, 0, 2, 1)
    assert p.credit == b"(c) Hi" and p.name(l0) == b"Rue" and p.name(l1) == b""


def test_clmap_encodes_the_hand_packed_bytes():
    buf, pts, _text = hand_pack()
    got = cm.encode(0x0A0B0C0D, "(c) Hi", lines=[(0, 2, 1), (2, 4, 5)], buildings=[(3, 3, 0x0A0B)],
                    lanes=[dict(id=0x01020304, first_point=0, count=3, turn=2, limit=0x32, length=0x11223344, name="Rue", succs=[1, 0]),
                           dict(id=0x01020305, first_point=3, count=3, length=0x55667788, succs=[1])], points=pts)
    assert got == buf


def test_the_sample_map_is_made_up_and_its_turns_follow_the_pack_rule():
    pack = cm.sample_pack()
    p = cm.decode(pack)
    assert p.map_id == cm.SAMPLE_MAP_ID and b"Made-up" in p.credit and p.credit_len >= 1
    assert [ln.turn for ln in p.lanes] == [0, 1, 2, 0, 3, 0, 0]
    chosen = {s for ln in p.lanes if ln.succ_count >= 2 for s in p.succs[ln.first_succ:ln.first_succ + ln.succ_count]}
    assert {i for i, ln in enumerate(p.lanes) if ln.turn} <= chosen            # a turn only where a lane before it has a choice
    assert any(ln.succ_count == 1 for ln in p.lanes)                           # a bend with no choice
    assert {k for _f, _c, k in p.lines} == {1, 2, 4, 3, 5} and len(p.buildings) == 2
    assert p.name(p.lanes[1]).decode("utf-8") == "M\u00fcllerweg" and p.name(p.lanes[4]) == b""
    ids = [ln.id for ln in p.lanes]
    assert ids == sorted(set(ids))
    assert not list(REPO.glob("**/*.qcm"))


def test_the_credit_is_never_empty_and_nothing_the_rules_refuse_is_encoded():
    with pytest.raises(cm.MapError):
        cm.encode(1, "")
    for kw in (dict(map_id=0), dict(lines=[(0, 1, 1)]), dict(lines=[(0, 2, 6)], points=[(0, 0), (1, 1)]),
               dict(lines=[(0, 2, 1)], points=[(0, 0)]), dict(buildings=[(0, 2, 0)], points=[(0, 0), (1, 1)]),
               dict(lanes=[dict(id=1, first_point=0, count=2, turn=4)], points=[(0, 0), (1, 1)]),
               dict(lanes=[dict(id=1, first_point=0, count=2, limit=251)], points=[(0, 0), (1, 1)]),
               dict(lanes=[dict(id=2, first_point=0, count=2), dict(id=2, first_point=0, count=2)], points=[(0, 0), (1, 1)]),
               dict(lanes=[dict(id=1, first_point=0, count=2, succs=[1])], points=[(0, 0), (1, 1)])):
        kw.setdefault("map_id", 1)
        with pytest.raises(cm.MapError):
            cm.encode(kw.pop("map_id"), "c", **kw)


def hand_cases():
    """(name, bytes, rule): each breaks that rule and no other."""
    buf, _p, _t = hand_pack()
    b = bytearray(buf)

    def fixed(*edits):
        return cm.rehash(cm.patched(buf, *edits))

    return [
        ("size-63", buf[:63], "size"),
        ("magic", b"QCM2" + buf[4:], "magic"),
        ("version", cm.patched(buf, (4, b"\x02")), "version"),
        ("reserved-5", cm.patched(buf, (5, b"\x01")), "reserved"),
        ("reserved-63", cm.patched(buf, (63, b"\x01")), "reserved"),
        ("map-id", cm.patched(buf, (8, bytes(4))), "map-id"),
        ("length", cm.patched(buf, (12, struct.pack("<I", len(buf) + 1))), "length"),
        ("parts-lines", cm.patched(buf, (20, struct.pack("<I", 3))), "parts"),
        ("parts-trailing", cm.refile(buf + b"x"), "parts"),
        ("hash", cm.patched(buf, (16, bytes([b[16] ^ 0x80]))), "hash"),
        ("credit-0", cm.patched(buf, (44, bytes(4))), "credit"),
        ("credit-past-text", cm.patched(buf, (44, struct.pack("<I", 11))), "credit"),
        ("line-count-1", fixed((64 + 4, struct.pack("<H", 1))), "line"),
        ("line-kind-6", fixed((64 + 6, b"\x06")), "line"),
        ("building-count-2", fixed((64 + 16 + 4, struct.pack("<H", 2))), "building"),
        ("lane-id-equal", fixed((64 + 24 + 32, struct.pack("<I", 0x01020304))), "lane"),
        ("lane-turn-4", fixed((64 + 24 + 10, b"\x04")), "lane"),
        ("successor", fixed((64 + 24 + 64, struct.pack("<I", 2))), "successor"),
    ]


@pytest.mark.parametrize("name,data,rule", hand_cases(), ids=[c[0] for c in hand_cases()])
def test_each_refusal_is_broken_alone_by_a_hand_case(name, data, rule):
    assert cm.refuse_reasons(data) == [rule]


def test_hand_cases_cover_all_thirteen_refusals():
    assert {c[2] for c in hand_cases()} == set(RULES)
    assert cm.REFUSE_CODES == CODES


def test_every_truncation_and_every_growth_of_the_sample_is_refused():
    pack = cm.sample_pack()
    for n in range(len(pack)):
        assert cm.refuse_reasons(pack[:n]), n
    for n in range(64, len(pack)):
        assert cm.refuse_reasons(cm.refile(pack[:n])), n
    for extra in (1, 2, 8, 100):
        assert cm.refuse_reasons(pack + bytes(extra)), extra
        assert cm.refuse_reasons(cm.refile(pack + bytes(extra))) == ["parts"]


def test_the_hash_catches_a_one_bit_change_in_every_byte_after_the_head():
    pack = cm.sample_pack()
    for i in range(64, len(pack)):
        assert "hash" in cm.refuse_reasons(cm.patched(pack, (i, bytes([pack[i] ^ 1])))), i


def test_the_512_kib_bound_sits_between_the_two_largest_sizes():
    top = cm.MAX_BYTES
    ok = cm.encode(7, "a" * (top - 64))
    assert len(ok) == top and cm.refuse_reasons(ok) == []
    over = cm.refile(ok + b"a")
    assert len(over) == top + 1 and cm.refuse_reasons(over) == ["size"]
    assert cm.refuse_reasons(ok[:-1]) != [] and cm.refuse_reasons(cm.refile(ok[:-1])) == ["parts"]


# --- the vectors ------------------------------------------------------------------------------------------------------

def read_vectors():
    lines = VECTORS.read_text(encoding="ascii").split("\n")
    assert lines[-1] == "" and lines[0] == "clmap-vectors\t1"
    assert lines[1].startswith("codes\t") and lines[2].startswith("fields\t") and lines[3].startswith("records\t")
    recs = [ln.split("\t", 2) for ln in lines[4:-1]]
    assert len(recs) == int(lines[3].split("\t")[1]) and len({r[0] for r in recs}) == len(recs)
    return [(n, bytes.fromhex(h), r) for n, h, r in recs]


def test_the_vector_file_is_what_clmap_writes_now_and_is_ascii_with_lf():
    raw = VECTORS.read_bytes()
    assert b"\r" not in raw and raw.isascii()
    assert raw == cm.vectors_text().encode("ascii")
    assert cm.main(["check", str(VECTORS)]) == 0 and cm.main(["check"]) == 2


def test_the_vectors_hold_each_refusal_alone_each_pair_in_order_and_each_index_at_its_edge():
    recs = read_vectors()
    alone, pairs, names = set(), set(), {n for n, _d, _r in recs}
    for name, data, result in recs:
        reasons = cm.refuse_reasons(data)
        assert result == cm.result_line(data), name
        if reasons:
            assert result == "drop\t%d" % CODES[reasons[0]], name
            if len(reasons) == 1:
                alone.add(reasons[0])
            if name.startswith("order-"):
                pairs.add((reasons[0], reasons[1]))
        else:
            assert result.startswith("ok\t"), name
    assert alone == set(RULES)
    for a, b in zip(RULES[1:], RULES[2:]):
        assert (a, b) in pairs, (a, b)
    # an edge is a sound record at the last valid value beside a refused one past it
    for ok, bad in (("line-end-exact", "line-end-plus-1"), ("building-end-exact", "building-end-plus-1"),
                    ("lane-points-end-exact", "lane-points-end-plus-1"), ("lane-name-end-exact", "lane-name-end-plus-1"),
                    ("lane-succ-end-exact", "lane-succ-end-plus-1"), ("succ-last-lane", "succ-one-past"),
                    ("credit-text", "credit-text-plus-1"), ("lane-limit-250", "lane-limit-251"), ("lane-turn-3", "lane-turn-4")):
        assert {ok, bad} <= names, (ok, bad)
        assert cm.refuse_reasons(dict((n, d) for n, d, _r in recs)[ok]) == []
        assert cm.refuse_reasons(dict((n, d) for n, d, _r in recs)[bad]) != []


# --- the C ------------------------------------------------------------------------------------------------------------

CFLAGS = ("-std=c99", "-Wall", "-Wextra", "-ffp-contract=off", "-Werror", "-Wpedantic")
SAN = ("-O1", "-fsanitize=address,undefined", "-fno-sanitize-recover=all")

# The driver, one command per stdin line and one reply line each:
#   open HEX      cl_map_open ("-": no byte) and, when it opens, every typed read, as clmap.result_line writes them; BAD-OUT when a
#                 refusal changed the caller's cl_map
#   synth N       a file of exactly N bytes (a credit as long as the text, no other part, its hash made right), opened the same way
#   consts        the header's constants, as NAME=VALUE
# Every input is copied into a heap block of exactly its length.
DRIVER_C = r"""
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "cl_map.h"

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

static void put32(unsigned char *p, uint32_t v)
{
	p[0] = (unsigned char)v;
	p[1] = (unsigned char)(v >> 8);
	p[2] = (unsigned char)(v >> 16);
	p[3] = (unsigned char)(v >> 24);
}

static void hex(const unsigned char *p, uint32_t n)
{
	uint32_t i;

	if (n == 0)
		printf("-");
	for (i = 0; i < n; i++)
		printf("%02x", (unsigned)p[i]);
}

static void show(const cl_map *m)
{
	uint32_t i, n;
	const unsigned char *c;

	printf("ok\t%08lx\t%lu\t%lu\t%lu\t%lu\t%lu\t%lu\t%lu\t%lu\t", (unsigned long)m->map_id, (unsigned long)m->len,
		(unsigned long)m->n_lines, (unsigned long)m->n_points, (unsigned long)m->n_lanes, (unsigned long)m->n_succ,
		(unsigned long)m->n_buildings, (unsigned long)m->text_bytes, (unsigned long)m->credit_len);
	if (m->n_lines == 0)
		printf("-");
	for (i = 0; i < m->n_lines; i++) {
		cl_map_line l;

		cl_map_line_at(m, i, &l);
		printf("%s%lu:%u:%u", i ? "," : "", (unsigned long)l.first_point, (unsigned)l.count, (unsigned)l.kind);
	}
	printf("\t");
	if (m->n_buildings == 0)
		printf("-");
	for (i = 0; i < m->n_buildings; i++) {
		cl_map_building b;

		cl_map_building_at(m, i, &b);
		printf("%s%lu:%u:%u", i ? "," : "", (unsigned long)b.first_point, (unsigned)b.count, (unsigned)b.height_dm);
	}
	printf("\t");
	if (m->n_lanes == 0)
		printf("-");
	for (i = 0; i < m->n_lanes; i++) {
		cl_map_lane l;

		cl_map_lane_at(m, i, &l);
		printf("%s%lu:%lu:%u:%u:%u:%lu:%lu:%u:%lu:%u", i ? "," : "", (unsigned long)l.id, (unsigned long)l.first_point,
			(unsigned)l.count, (unsigned)l.turn, (unsigned)l.limit_kmh, (unsigned long)l.length_cm, (unsigned long)l.name_off,
			(unsigned)l.name_len, (unsigned long)l.first_succ, (unsigned)l.succ_count);
	}
	printf("\t");
	if (m->n_succ == 0)
		printf("-");
	for (i = 0; i < m->n_succ; i++)
		printf("%s%lu", i ? "," : "", (unsigned long)cl_map_succ_at(m, i));
	printf("\t");
	if (m->n_points == 0)
		printf("-");
	for (i = 0; i < m->n_points; i++) {
		int32_t x, y;

		cl_map_point_at(m, i, &x, &y);
		printf("%s%ld:%ld", i ? "," : "", (long)x, (long)y);
	}
	printf("\t");
	c = cl_map_credit(m, &n);
	hex(c, n);
	printf("\t");
	if (m->n_lanes == 0)
		printf("-");
	for (i = 0; i < m->n_lanes; i++) {
		cl_map_lane l;

		cl_map_lane_at(m, i, &l);
		printf(i ? "," : "");
		hex(cl_map_name(m, &l), l.name_len);
	}
	printf("\n");
}

static void open_and_show(const unsigned char *p, size_t len)
{
	cl_map a, b;
	int r;

	memset(&a, 0xA5, sizeof a);
	memset(&b, 0xA5, sizeof b);
	r = cl_map_open(p, len, &a);
	if (r != CL_MAP_OK)
		printf(memcmp(&a, &b, sizeof a) == 0 ? "drop\t%d\n" : "BAD-OUT\t%d\n", r);
	else
		show(&a);
}

#define C(name) printf(#name "=%ld\n", (long)(name))

int main(void)
{
	static char line[1 << 16];

	while (fgets(line, sizeof line, stdin)) {
		char cmd[16];
		unsigned char *p;
		size_t len;

		line[strcspn(line, "\n")] = 0;
		if (sscanf(line, "%15s", cmd) != 1)
			return 2;
		if (strcmp(cmd, "open") == 0) {
			static char arg[1 << 16];

			sscanf(line, "%*s %65535s", arg);
			p = unhex(arg, &len);
			open_and_show(p, len);
			free(p);
		} else if (strcmp(cmd, "synth") == 0) {
			unsigned long n;
			uint32_t h = 2166136261u;
			size_t i;

			sscanf(line, "%*s %lu", &n);
			p = malloc(n ? n : 1);
			memset(p, 0, n);
			if (n >= 64) {
				memcpy(p, "QCM1", 4);
				p[4] = 1;
				put32(p + 8, 7);
				put32(p + 12, (uint32_t)n);
				put32(p + 40, (uint32_t)(n - 64));
				put32(p + 44, (uint32_t)(n - 64));
				memset(p + 64, 'a', n - 64);
				for (i = 64; i < n; i++) {
					h ^= p[i];
					h *= 16777619u;
				}
				put32(p + 16, h);
			}
			open_and_show(p, n);
			free(p);
		} else if (strcmp(cmd, "consts") == 0) {
			C(CL_MAP_VERSION); C(CL_MAP_HEAD_BYTES); C(CL_MAP_MAX_BYTES); C(CL_MAP_LINE_BYTES); C(CL_MAP_BUILDING_BYTES);
			C(CL_MAP_LANE_BYTES); C(CL_MAP_SUCC_BYTES); C(CL_MAP_POINT_BYTES); C(CL_MAP_LIMIT_MAX); C(CL_MAP_KIND_EDGE);
			C(CL_MAP_KIND_DIVIDER); C(CL_MAP_KIND_SOLID); C(CL_MAP_KIND_DASHED); C(CL_MAP_KIND_JUNCTION);
			C(CL_MAP_REFUSE_SIZE); C(CL_MAP_REFUSE_MAGIC); C(CL_MAP_REFUSE_VERSION); C(CL_MAP_REFUSE_RESERVED);
			C(CL_MAP_REFUSE_MAP_ID); C(CL_MAP_REFUSE_LENGTH); C(CL_MAP_REFUSE_PARTS); C(CL_MAP_REFUSE_HASH);
			C(CL_MAP_REFUSE_CREDIT); C(CL_MAP_REFUSE_LINE); C(CL_MAP_REFUSE_BUILDING); C(CL_MAP_REFUSE_LANE);
			C(CL_MAP_REFUSE_SUCC); C(CL_MAP_REFUSE_COUNT);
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
        pytest.fail("%s=1 and an input of the QM map pack tests is missing: %s" % (REQUIRE_ENV, what), pytrace=False)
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
    d = tmp_path_factory.mktemp("clmap" + request.param.strip("-"))
    opts = (request.param,)
    if request.param == "san":
        if not _sanitizers_run(gcc, d):
            pytest.skip("gcc here does not link and run -fsanitize=address,undefined")
        opts = SAN
    src, out = d / "driver.c", d / "driver"
    src.write_text(DRIVER_C, encoding="ascii")
    r = subprocess.run([gcc, *CFLAGS, *opts, "-I", str(CLUSTER), "-o", str(out), str(src), str(CLUSTER / "cl_map.c")],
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


def test_the_c_reader_agrees_with_every_vector_and_hand_case(driver):
    recs = read_vectors()
    bufs = [d for _n, d, _r in recs] + [d for _n, d, _r in hand_cases()]
    got = run(driver, ["open %s" % hx(b) for b in bufs])
    bad = [(b.hex()[:60], cm.result_line(b), g) for b, g in zip(bufs, got) if cm.result_line(b) != g]
    assert not bad, "%d of %d differ, first: %r" % (len(bad), len(bufs), bad[:2])
    vec = [r for _n, _d, r in recs]
    assert vec == got[:len(vec)]


def test_the_c_refuses_every_truncation_and_growth_and_reads_the_sample_as_clmap_does(driver):
    pack = cm.sample_pack()
    bufs = [pack[:n] for n in range(len(pack))] + [cm.refile(pack[:n]) for n in range(64, len(pack))]
    bufs += [pack + bytes(n) for n in (1, 5, 64)] + [cm.refile(pack + bytes(n)) for n in (1, 5, 64)]
    got = run(driver, ["open %s" % hx(b) for b in bufs] + ["open %s" % hx(pack)])
    assert all(cm.result_line(b) == g for b, g in zip(bufs, got))
    assert all(g.startswith("drop") for g in got[:-1]) and got[-1].startswith("ok\t") and got[-1] == cm.result_line(pack)


def test_the_c_takes_the_512_kib_file_and_refuses_one_byte_more(driver):
    got = run(driver, ["synth %d" % n for n in (0, 63, 64, 65, cm.MAX_BYTES - 1, cm.MAX_BYTES, cm.MAX_BYTES + 1, 2 * cm.MAX_BYTES)])
    assert [g.split("\t")[0] + g.split("\t")[1] if g.startswith("drop") else g.split("\t")[0] for g in got] == [
        "drop1", "drop1", "drop9", "ok", "ok", "ok", "drop1", "drop1"]
    assert got[5] == cm.result_line(cm.encode(7, "a" * (cm.MAX_BYTES - 64)))


def damage(rng, buf, refix):
    b = bytearray(buf)
    r = rng.random()
    if r < 0.45:
        for _ in range(rng.randrange(1, 4)):
            b[rng.randrange(len(b))] = rng.choice((0, 1, 2, 3, 4, 5, 6, 0x20, 0x80, 0xFF, rng.randrange(256)))
    elif r < 0.65:
        off = rng.choice((0, 1, 2, 3, 4, 5, 8, 12, 16, 20, 24, 28, 32, 36, 40, 44, 48, 63, 64, 66, 70, 88, 100, 150, 220, 300))
        b[off % len(b)] = rng.randrange(256)
    elif r < 0.8:
        b = b[:rng.randrange(len(b) + 1)]
    elif r < 0.9:
        b += bytes(rng.randrange(1, 40))
    else:
        i = rng.randrange(20, 44, 4)
        struct.pack_into("<I", b, i, rng.choice((0, 1, 0xFFFF, 0xFFFFFFFF, rng.getrandbits(32))))
    out = bytes(b)
    if refix and len(out) >= 64 and rng.random() < 0.9:
        out = cm.rehash(out)
        if rng.random() < 0.5:
            out = cm.patched(out, (12, struct.pack("<I", len(out))))
    return out


def corpus(n=3000, seed=2771):
    rng = random.Random(seed)
    out = []
    for _ in range(n):
        d = rng.choice((cm.sample_pack(), hand_pack()[0], cm.sample_pack(rng.randrange(1, 1 << 32))))
        out.append(damage(rng, d, rng.random() < 0.8))
    out += [d for _n, d, _r in read_vectors()]
    return out


def test_the_c_agrees_with_clmap_on_a_seeded_corpus_that_reaches_every_refusal(driver):
    bufs = corpus()
    assert {(cm.refuse_reasons(b) or ["ok"])[0] for b in bufs} == set(RULES) | {"ok"}
    got = run(driver, ["open %s" % hx(b) for b in bufs])
    bad = [(b.hex()[:80], cm.result_line(b), g) for b, g in zip(bufs, got) if cm.result_line(b) != g]
    assert not bad, "%d of %d differ, first: %r" % (len(bad), len(bufs), bad[:2])


def test_the_headers_constants_are_clmaps(driver):
    out = subprocess.run([driver], input="consts\n", capture_output=True, text=True, timeout=60).stdout
    got = {k: int(v) for k, v in (ln.split("=") for ln in out.split())}
    want = {"CL_MAP_VERSION": 1, "CL_MAP_HEAD_BYTES": cm.HEAD_BYTES, "CL_MAP_MAX_BYTES": cm.MAX_BYTES, "CL_MAP_LINE_BYTES": 8,
            "CL_MAP_BUILDING_BYTES": 8, "CL_MAP_LANE_BYTES": 32, "CL_MAP_SUCC_BYTES": 4, "CL_MAP_POINT_BYTES": 8,
            "CL_MAP_LIMIT_MAX": cm.LIMIT_MAX, "CL_MAP_KIND_EDGE": cm.KIND_EDGE, "CL_MAP_KIND_DIVIDER": cm.KIND_DIVIDER,
            "CL_MAP_KIND_SOLID": cm.KIND_SOLID, "CL_MAP_KIND_DASHED": cm.KIND_DASHED, "CL_MAP_KIND_JUNCTION": cm.KIND_JUNCTION,
            "CL_MAP_REFUSE_COUNT": 14}
    want.update({"CL_MAP_REFUSE_" + n: CODES[k] for n, k in (("SIZE", "size"), ("MAGIC", "magic"), ("VERSION", "version"),
                                                              ("RESERVED", "reserved"), ("MAP_ID", "map-id"), ("LENGTH", "length"),
                                                              ("PARTS", "parts"), ("HASH", "hash"), ("CREDIT", "credit"),
                                                              ("LINE", "line"), ("BUILDING", "building"), ("LANE", "lane"),
                                                              ("SUCC", "successor"))})
    assert got == want
