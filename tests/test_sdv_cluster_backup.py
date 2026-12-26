"""Instrument cluster backup source: the 32-byte QCB1 datagram, its drop rules and the receiver's freshness, in Python
and in C (sdv/cluster).

What is tested, and how:

1. The layout: 32 bytes, little-endian, at offsets written out here and packed here by hand (dg), not by clbackup; every
   drop rule alone, the order of the rules where two apply, and a refused datagram leaving the caller's cl_backup as it was.
2. The vectors, tests/fixtures/cluster/qcb1-vectors.txt, are what clbackup.vectors_text() writes now. The C, cl_backup.c
   with a driver written here, by gcc with -Werror -Wpedantic at -O0, at -O2 and under the sanitizers where gcc links them,
   agrees with clbackup on every one of them and on a seeded corpus; the header's constants are clbackup's.
3. The display unit: for all 65536 raw CAN speeds the backup's speed_kmh10 is the primary's (cl_state_from_feed of the
   float the stack serves), in C and in Python.
4. Freshness on a stepped clock: the value's own age counts; absence at once; a drop changes a counter and nothing else;
   the order rule, the feed's (tests/test_sdv_cluster_step.py), with the sender's own clock. On seeded random streams a
   shadow kept here says when a value may be fresh, and one long step ends where many small ones do.
5. A QCF1, QCF2 or QCS1 datagram is refused here, and a QCB1 one by the feed step and by the link.

Nothing here is a result: every value is a design value of sdv/cluster, a hand case or a simulated vehicle value.

What this does NOT show: the sender (tests/test_sdv_clbackup_cpp.py), the cluster drawing the backup or choosing it, the
QNX build, a network or a board, any timing, and any safety property.

The Python half needs only the standard library. The C half needs gcc on Linux (WSL Ubuntu-24.04 or CI's tooling job);
without it those tests skip, and under SDV_REQUIRE_GEN=1 they fail instead.
"""
import ast
import os
import random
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
VECTORS = HERE / "fixtures" / "cluster" / "qcb1-vectors.txt"
REQUIRE_ENV = "SDV_REQUIRE_GEN"

_saved = sys.dont_write_bytecode
sys.dont_write_bytecode = True
if str(CLUSTER) not in sys.path:
    sys.path.insert(0, str(CLUSTER))
import clbackup as cb  # noqa: E402
import clfeed as cf  # noqa: E402
import cllink as cl  # noqa: E402
from cluster_runs import MS, UP_MS, Runs  # noqa: E402

sys.dont_write_bytecode = _saved

CODES = {"length": 1, "magic": 2, "version": 3, "flags-reserved": 4, "reserved-nonzero": 5, "absent-nonzero": 6,
         "age-alone": 7, "seq-zero": 8, "order": 9}
ORDER = 9
STALE_MS, RESTART_MS = 500, 1000
I32_MIN, I32_MAX, U64_MAX = -(1 << 31), (1 << 31) - 1, (1 << 64) - 1


def dg(seq=7, mono=123456, age=0, v=None, gear=None):
    """A datagram packed by hand: only the slots given are present."""
    b = bytearray(32)
    b[0:4] = b"QCB1"
    b[4] = 1
    b[5] = (1 if v is not None else 0) | (2 if gear is not None else 0)
    b[6:8] = age.to_bytes(2, "little")
    b[8:16] = seq.to_bytes(8, "little")
    b[16:24] = mono.to_bytes(8, "little")
    b[24:28] = (v or 0).to_bytes(4, "little", signed=True)
    b[28:29] = (gear or 0).to_bytes(1, "little", signed=True)
    return bytes(b)


def patch(buf, *edits):
    b = bytearray(buf)
    for off, data in edits:
        b[off:off + len(data)] = data
    return bytes(b)


def ref_kmh10(v_mms):
    """Tenths of km/h from mm/s, rounded up, clamped: written here with a whole quotient and its rest."""
    q, r = divmod(abs(v_mms) * 36, 1000)
    return min(q + (r > 0), 3000)


# ============================================================ 1: the datagram and the drop rules

def test_the_constants_are_the_design_values():
    assert (cb.MAGIC, cb.VERSION, cb.BACKUP_BYTES, cb.PORT) == (b"QCB1", 1, 32, 7193)
    assert (cb.F_SPEED, cb.F_GEAR, cb.F_RESERVED) == (1, 2, 0xFC)
    assert cb.DROP_CODES == CODES and list(cb.DROP_CODES) == list(CODES)
    assert (cb.STALE_MS, cf.RESTART_MS, cb.SPEED_KMH10_MAX) == (STALE_MS, RESTART_MS, 3000)
    assert cb.SPEED_KMH10_MAX == cf.SPEED_KMH10_MAX
    assert cb.BACKUP_BYTES not in (cf.FEED_BYTES, 64, 72, cf.FEED2_BYTES)


def test_the_layout_with_every_byte_of_every_field_its_own():
    d = cb.encode(0x0102030405060708, 0x1112131415161718, age_ms=0x4142, v_mms=0x21222324, gear=0x31)
    assert d == bytes.fromhex("51434231" "01" "03" "4241" "0807060504030201" "1817161514131211" "24232221" "31" "000000")
    assert d == dg(0x0102030405060708, 0x1112131415161718, 0x4142, 0x21222324, 0x31)
    b = cb.decode(d)
    assert (b.flags, b.age_ms, b.seq, b.mono_ns, b.v_mms, b.gear) \
        == (3, 0x4142, 0x0102030405060708, 0x1112131415161718, 0x21222324, 0x31)


@pytest.mark.parametrize("kw", [{}, dict(v=-1), dict(gear=-2), dict(v=I32_MIN, gear=127), dict(v=0, gear=0)], ids=str)
def test_a_slot_is_signed_and_an_absent_one_is_zero_bytes(kw):
    age = 5 if kw else 0
    d = cb.encode(9, 1, age_ms=age, v_mms=kw.get("v"), gear=kw.get("gear"))
    assert d == dg(9, 1, age, **kw) and cb.drop_reasons(d) == []
    b = cb.decode(d)
    assert (b.v_mms, b.gear, b.speed_kmh10) == (kw.get("v", 0), kw.get("gear", 0), ref_kmh10(kw.get("v", 0)))
    assert b.flags == ("v" in kw) + 2 * ("gear" in kw)


@pytest.mark.parametrize("kw", [dict(seq=0), dict(seq=1 << 64), dict(mono_ns=-1), dict(age_ms=0x10000), dict(age_ms=-1),
                                dict(v_mms=1 << 31), dict(v_mms=I32_MIN - 1), dict(v_mms=1.0), dict(v_mms=True), dict(gear=128),
                                dict(gear=-129), dict(v_mms=None, gear=None)], ids=str)
def test_encode_refuses_what_an_honest_datagram_cannot_carry(kw):
    args = dict(dict(seq=7, mono_ns=1, age_ms=40, v_mms=10, gear=1), **kw)
    with pytest.raises(cb.BackupError):
        cb.encode(args.pop("seq"), args.pop("mono_ns"), **args)


BOTH, EMPTY = dg(age=40, v=13890, gear=3), dg(1, 0)
SPEED_ONLY, GEAR_ONLY = dg(age=40, v=13890), dg(age=40, gear=3)
DROP_CASES = (
    [("length-%d" % n, (BOTH + bytes(96))[:n], "length") for n in (0, 1, 31, 33, 48, 64, 72, 96)]
    + [("magic-byte-%d" % i, patch(BOTH, (i, bytes([BOTH[i] ^ 0x20]))), "magic") for i in range(4)]
    + [("version-%d" % x, patch(BOTH, (4, bytes([x]))), "version") for x in (0, 2, 255)]
    + [("flags-bit-%d" % k, patch(BOTH, (5, bytes([3 | 1 << k]))), "flags-reserved") for k in range(2, 8)]
    + [("reserved-byte-%d" % i, patch(BOTH, (i, b"\x01")), "reserved-nonzero") for i in (29, 30, 31)]
    + [("absent-speed-byte-%d" % i, patch(GEAR_ONLY, (i, b"\x80")), "absent-nonzero") for i in range(24, 28)]
    + [("absent-gear", patch(SPEED_ONLY, (28, b"\xff")), "absent-nonzero")]
    + [("age-alone-%d" % i, patch(EMPTY, (i, b"\x01")), "age-alone") for i in (6, 7)]
    + [("seq-zero", patch(BOTH, (8, bytes(8))), "seq-zero"), ("seq-zero-empty", patch(EMPTY, (8, bytes(8))), "seq-zero")]
)


@pytest.mark.parametrize("name,buf,code", DROP_CASES, ids=[c[0] for c in DROP_CASES])
def test_each_drop_rule_refuses_its_case_alone(name, buf, code):
    assert cb.drop_reasons(buf) == [code], name
    with pytest.raises(cb.BackupDrop) as ei:
        cb.decode(buf)
    assert ei.value.reason == code and ei.value.code == CODES[code]
    assert cb.result_line(buf) == "drop %d" % CODES[code]


ORDER_CASES = (
    (patch(BOTH, (0, b"X"), (4, b"\x02")), ["magic", "version"]),
    (patch(BOTH, (4, b"\x02"), (5, b"\x07")), ["version", "flags-reserved"]),
    (patch(BOTH, (5, b"\x07"), (29, b"\x01")), ["flags-reserved", "reserved-nonzero"]),
    (patch(GEAR_ONLY, (29, b"\x01"), (24, b"\x01")), ["reserved-nonzero", "absent-nonzero"]),
    (patch(EMPTY, (24, b"\x01"), (6, b"\x01")), ["absent-nonzero", "age-alone"]),
    (patch(EMPTY, (6, b"\x01"), (8, bytes(8))), ["age-alone", "seq-zero"]),
)


def test_the_rules_are_checked_in_their_numbers_order():
    for buf, want in ORDER_CASES:
        assert cb.drop_reasons(buf) == want
        assert cb.result_line(buf) == "drop %d" % CODES[want[0]]
    assert cb.drop_reasons(b"X" * 31) == ["length"], "nothing else is read of a wrong length"


def test_the_display_unit_by_hand():
    for v, want in ((0, 0), (1, 1), (27, 1), (28, 2), (125, 5), (-125, 5), (139, 6), (1000, 36), (-1000, 36), (13888, 500),
                    (13889, 501), (83305, 2999), (83306, 3000), (83347, 3000), (83348, 3000), (90000, 3000), (I32_MAX, 3000), (I32_MIN, 3000)):
        assert cb.speed_kmh10(v) == want == ref_kmh10(v), v


# ============================================================ 2: the vectors

def read_vectors():
    """The vector file: (datagrams [(name, bytes, result)], streams [(name, [(ms, bytes or None, state)])], senders)."""
    lines = VECTORS.read_text(encoding="ascii").split("\n")
    assert lines[0] == "clbackup-vectors\t1" and lines[-1] == ""
    grams, streams, senders = [], [], []
    for ln in lines[1:-1]:
        f = ln.split("\t")
        if f[0] == "datagram":
            grams.append((f[1], bytes.fromhex(f[2].replace("-", "")), f[3]))
        elif f[0] == "stream":
            streams.append((f[1], []))
        elif f[0] == "at":
            streams[-1][1].append((int(f[1]), bytes.fromhex(f[2].replace("-", "")), f[3]))
        elif f[0] == "tick":
            streams[-1][1].append((int(f[1]), None, f[2]))
        elif f[0] == "sender":
            senders.append(f[1])
        else:
            assert f[0] in ("codes", "fields", "state", "empty", "frame", "send", "counts"), f[0]
    return grams, streams, senders


def test_the_vector_file_is_what_clbackup_writes_now():
    assert VECTORS.read_bytes() == cb.vectors_text().encode("ascii"), "rewrite it: python3 -B sdv/cluster/clbackup.py vectors FILE"


def test_the_vector_command_writes_and_checks_the_file(tmp_path, capsys):
    out = tmp_path / "v.txt"
    assert cb.main(["vectors", str(out)]) == 0 and out.read_bytes() == VECTORS.read_bytes()
    assert cb.main(["check", str(out)]) == 0
    out.write_bytes(out.read_bytes() + b"x\n")
    assert cb.main(["check", str(out)]) == 1 and cb.main([]) == 2
    capsys.readouterr()


def test_the_vectors_hold_each_rule_alone_each_reserved_and_absent_byte_the_edges_and_the_streams():
    grams, streams, senders = read_vectors()
    broken = {tuple(cb.drop_reasons(b)) for _n, b, _r in grams}
    assert {(r,) for r in CODES if r != "order"} <= broken
    assert {tuple(w) for _b, w in ORDER_CASES} <= broken
    hit = {i for _n, b, r in grams if r in ("drop 5", "drop 6") for i in range(24, 32) if b[i]}
    assert hit == set(range(24, 32))
    good = [cb.decode(b) for _n, b, r in grams if r.startswith("ok")]
    assert {I32_MIN, I32_MAX, 125, -125, 83319, 83320, 0} <= {b.v_mms for b in good if b.flags & 1}
    assert {-128, -1, 0, 127} <= {b.gear for b in good if b.flags & 2}
    for name, events in streams:
        rx = cb.Rx()
        for ms, buf, state in events:
            if buf is None:
                rx.tick(ms)
                assert "- " + rx.line() == state, (name, ms)
            else:
                assert "%d %s" % (rx.step(ms, buf), rx.line()) == state, (name, ms)
    assert len(streams) >= 8 and len(senders) >= 8


def test_clbackup_imports_the_standard_library_only_and_the_files_are_ascii_with_lf_only():
    for node in ast.walk(ast.parse((CLUSTER / "clbackup.py").read_text(encoding="ascii"))):
        if isinstance(node, ast.Import):
            mods = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            mods = [node.module or ""]
        else:
            continue
        for m in mods:
            assert m == "clfeed" or m.split(".")[0] in getattr(sys, "stdlib_module_names", (m,)), m
    for p in [CLUSTER / n for n in ("cl_backup.h", "cl_backup.c", "clbackup.py")] + [VECTORS, Path(__file__)]:
        raw = p.read_bytes()
        assert b"\r" not in raw and all(b < 0x80 for b in raw), p.name


# ============================================================ the C

def _code(name):
    """A C file without its comments and string literals."""
    text = (CLUSTER / name).read_text(encoding="ascii")
    return re.sub(r'"(?:[^"\\]|\\.)*"', '""', re.sub(r"/\*.*?\*/", " ", text, flags=re.S))


def test_the_c_is_integers_only_with_no_socket_clock_or_file_and_does_not_include_cl_mode_h():
    allowed = {"<stddef.h>", "<stdint.h>", "<string.h>", '"cl_state.h"', '"cl_step.h"', '"cl_backup.h"'}
    for name in ("cl_backup.h", "cl_backup.c"):
        incs = set(re.findall(r"^\s*#\s*include\s+(\S+)", (CLUSTER / name).read_text(encoding="ascii"), re.M))
        assert incs and incs <= allowed, (name, incs - allowed)
        assert not re.search(r"\b(float|double|clock_gettime|time|socket|recv|fopen|printf)\b", _code(name)), name
    assert {'"cl_state.h"', '"cl_step.h"'} <= set(re.findall(r"#include (\S+)", (CLUSTER / "cl_backup.h").read_text(encoding="ascii")))


def test_the_receivers_four_values_are_named_and_typed_as_the_mode_logics_backup_input():
    body = re.search(r"typedef struct cl_backup_rx \{(.*?)\} cl_backup_rx;", _code("cl_backup.h"), re.S)
    assert body is not None
    fields = re.findall(r"(\w+)\s+(\w+)(?:\[\w+\])?;", body.group(1))
    assert fields[:4] == [("uint8_t", "speed_fresh"), ("uint8_t", "gear_fresh"), ("int32_t", "speed_kmh10"), ("int8_t", "gear")]
    assert fields[4:7] == [("uint64_t", "accepted"), ("uint64_t", "restarts"), ("uint64_t", "drops")]


CFLAGS = ("-std=c99", "-Wall", "-Wextra", "-ffp-contract=off", "-Werror", "-Wpedantic")
SAN = ("-O1", "-fsanitize=address,undefined", "-fno-sanitize-recover=all")

# The driver, one command per stdin line and one reply line each ("-" is no byte, the buffer NULL then):
#   decode HEX    cl_backup_decode, as clbackup.result_line writes it; `drop-wrote` when a drop changed the caller's struct
#   zero          a receiver zeroed by memset; init: one set up by cl_backup_rx_init over other bytes
#   at MS HEX     cl_backup_rx_step: its result and the receiver, as clbackup.Rx.line writes it
#   tick MS       cl_backup_rx_tick, the result "-"
#   feed HEX      cl_feed_step's result on a context just set up, and its accepted count
#   link HEX      cl_link_decode's result
#   raw           for each raw CAN speed, -32768 first: cl_backup's speed_kmh10 and cl_state_from_feed's, in hex
#   consts        the header's constants
DRIVER_C = r"""
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "cl_backup.h"
#include "cl_feed.h"
#include "cl_link.h"
#include "cl_step.h"

static unsigned char bytes[4096];

static size_t unhex(const char *s)
{
	size_t n = 0;
	unsigned x;

	if (*s == '-')
		return 0;
	while (sscanf(s + 2 * n, "%2x", &x) == 1)
		bytes[n++] = (unsigned char)x;
	return n;
}

static void decode(const char *hex)
{
	size_t n = unhex(hex);
	unsigned char *copy = n ? malloc(n) : NULL;
	cl_backup b, was;
	int r;

	if (copy)
		memcpy(copy, bytes, n);
	memset(&b, 0xA5, sizeof b);
	memcpy(&was, &b, sizeof b);
	r = cl_backup_decode(copy, n, &b);
	if (r != CL_BACKUP_OK)
		printf("%s %d\n", memcmp(&b, &was, sizeof b) ? "drop-wrote" : "drop", r);
	else
		printf("ok %02x %u %016" PRIx64 " %016" PRIx64 " %" PRId32 " %d %" PRId32 "\n", (unsigned)b.flags, (unsigned)b.age_ms,
			b.seq, b.mono_ns, b.v_mms, (int)b.gear, b.speed_kmh10);
	free(copy);
}

static void show(const cl_backup_rx *rx)
{
	int i;

	printf("%u %u %" PRId32 " %d %" PRIu64 " %" PRIu64 " ", (unsigned)rx->speed_fresh, (unsigned)rx->gear_fresh, rx->speed_kmh10,
		(int)rx->gear, rx->accepted, rx->restarts);
	for (i = 0; i < CL_BACKUP_DROPS; i++)
		printf("%s%" PRIu64, i ? "," : "", rx->drops[i]);
	printf("\n");
}

static void raw(void)
{
	long k;

	for (k = -32768; k <= 32767; k++) {
		unsigned char d[CL_BACKUP_BYTES] = { 'Q', 'C', 'B', '1', 1, 1, 0, 0, 1 };
		uint32_t u = (uint32_t)(int32_t)(k * 10);
		cl_feed f;
		cl_state st;
		cl_backup b;

		d[24] = (unsigned char)u;
		d[25] = (unsigned char)(u >> 8);
		d[26] = (unsigned char)(u >> 16);
		d[27] = (unsigned char)(u >> 24);
		memset(&f, 0, sizeof f);
		f.flags = CL_F_V;
		f.seq = 1;
		f.v = (float)((double)k * 0.01);
		cl_state_from_feed(&f, &st);
		if (cl_backup_decode(d, sizeof d, &b) != CL_BACKUP_OK)
			b.speed_kmh10 = -1;
		printf("%s%" PRIx32 ":%" PRIx32, k > -32768 ? " " : "", (uint32_t)b.speed_kmh10, (uint32_t)st.speed_kmh10);
	}
	printf("\n");
}

int main(void)
{
	static char line[8200], cmd[16], hex[8200];
	cl_backup_rx rx;
	unsigned long long ms;

	memset(&rx, 0, sizeof rx);
	while (fgets(line, sizeof line, stdin)) {
		if (sscanf(line, "at %llu %8191s", &ms, hex) == 2) {
			size_t n = unhex(hex);

			printf("%d ", cl_backup_rx_step(&rx, ms, n ? bytes : NULL, n));
			show(&rx);
		} else if (sscanf(line, "tick %llu", &ms) == 1) {
			cl_backup_rx_tick(&rx, ms);
			printf("- ");
			show(&rx);
		} else if (sscanf(line, "%15s %8191s", cmd, hex) == 2) {
			if (strcmp(cmd, "decode") == 0) {
				decode(hex);
			} else if (strcmp(cmd, "feed") == 0) {
				cl_step ctx;
				size_t n = unhex(hex);
				int r;

				cl_step_init(&ctx);
				r = cl_feed_step(&ctx, 5, bytes, n);
				printf("%d %" PRIu64 "\n", r, ctx.accepted);
			} else {
				cl_link_rec rec;

				printf("%d\n", cl_link_decode(bytes, unhex(hex), &rec));
			}
		} else if (strncmp(line, "zero", 4) == 0 || strncmp(line, "init", 4) == 0) {
			memset(&rx, line[0] == 'z' ? 0 : 0xA5, sizeof rx);
			if (line[0] == 'i')
				cl_backup_rx_init(&rx);
			show(&rx);
		} else if (strncmp(line, "raw", 3) == 0) {
			raw();
		} else {
			printf("%s %d %d %d %d %d %d %d %d %d %d %d %d %d %d %d %d\n", CL_BACKUP_MAGIC, CL_BACKUP_VERSION, CL_BACKUP_BYTES,
				CL_BACKUP_PORT, CL_BACKUP_F_SPEED, CL_BACKUP_F_GEAR, CL_BACKUP_F_RESERVED, CL_BACKUP_DROP_LENGTH,
				CL_BACKUP_DROP_MAGIC, CL_BACKUP_DROP_VERSION, CL_BACKUP_DROP_FLAGS, CL_BACKUP_DROP_RESERVED,
				CL_BACKUP_DROP_ABSENT, CL_BACKUP_DROP_AGE, CL_BACKUP_DROP_SEQ_ZERO, CL_BACKUP_DROP_ORDER, CL_BACKUP_DROPS);
		}
	}
	return 0;
}
"""


def _missing(what):
    value = os.environ.get(REQUIRE_ENV)
    if value == "1":
        pytest.fail("%s=1 and an input of the cluster backup tests is missing: %s" % (REQUIRE_ENV, what), pytrace=False)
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
    d = tmp_path_factory.mktemp("clbackup" + request.param.strip("-"))
    opts = (request.param,)
    if request.param == "san":
        if not _sanitizers_run(gcc, d):
            pytest.skip("gcc here does not link and run -fsanitize=address,undefined")
        opts = SAN
    src, out = d / "driver.c", d / "driver"
    src.write_text(DRIVER_C, encoding="ascii")
    files = [str(CLUSTER / n) for n in ("cl_backup.c", "cl_step.c", "cl_feed.c", "cl_link.c")]
    r = subprocess.run([gcc, *CFLAGS, *opts, "-I", str(CLUSTER), "-o", str(out), str(src), *files, "-lm"], capture_output=True, text=True,
                       timeout=300)
    assert r.returncode == 0, r.stderr
    return str(out)


def run(driver, lines):
    r = subprocess.run([driver], input="".join(ln + "\n" for ln in lines), capture_output=True, text=True, timeout=600)
    assert r.returncode == 0 and not r.stderr, (r.returncode, r.stderr[:2000])
    out = r.stdout.split("\n")
    assert out[-1] == "" and len(out) == len(lines) + 1
    return out[:-1]


def at(ms, buf):
    return "at %d %s" % (ms, buf.hex() or "-")


def tick(ms):
    return "tick %d" % ms


def test_the_headers_constants_are_clbackups(driver):
    want = [cb.MAGIC.decode(), cb.VERSION, cb.BACKUP_BYTES, cb.PORT, cb.F_SPEED, cb.F_GEAR, cb.F_RESERVED, *CODES.values(), 10]
    assert run(driver, ["consts"]) == [" ".join(str(x) for x in want)]


def test_the_c_decoder_agrees_with_every_vector_and_every_case_here(driver):
    grams = read_vectors()[0] + [(n, b, "drop %d" % CODES[c]) for n, b, c in DROP_CASES] \
        + [("order", b, "drop %d" % CODES[w[0]]) for b, w in ORDER_CASES]
    got = run(driver, ["decode %s" % (b.hex() or "-") for _n, b, _r in grams])
    bad = [(n, r, g) for (n, _b, r), g in zip(grams, got) if r != g]
    assert not bad, bad[:3]


def test_the_c_receiver_agrees_with_every_stream_vector(driver):
    for name, events in read_vectors()[1]:
        got = run(driver, ["init"] + [tick(ms) if b is None else at(ms, b) for ms, b, _s in events])
        assert got[1:] == [s for _ms, _b, s in events], name


def rand_datagram(rng, place=None):
    """Mostly honest; some with one byte changed, a rule's own field broken, or another length."""
    seq, mono = (rng.getrandbits(64) or 1, rng.getrandbits(64)) if place is None else place
    v = rng.choice((None, 0, 1, -1, 125, 13890, -83320, I32_MIN, I32_MAX, rng.randrange(I32_MIN, I32_MAX), rng.randrange(-90000, 90000)))
    gear = rng.choice((None, 0, 1, -1, -128, 127, rng.randrange(-128, 128)))
    age = 0 if v is None and gear is None else rng.choice((0, 1, 20, 249, 250, 251, 499, 500, 501, 0xFFFF, rng.randrange(600)))
    b = bytearray(dg(seq, mono, age, v, gear))
    r = rng.random()
    if r < 0.08:
        b[rng.randrange(32)] = rng.choice((0, 1, 2, 0x80, 0xFF, rng.randrange(256)))
    elif r < 0.16:
        off, data = rng.choice(((0, b"QCF1"), (4, b"\x02"), (5, b"\x83"), (8, bytes(8)), (30, b"\x01"), (5, b"\x00"), (6, b"\x01")))
        b[off:off + len(data)] = data
    elif r < 0.2:
        b = b[:rng.randrange(32)]
    elif r < 0.24:
        b += bytes(rng.randrange(1, 65))
    return bytes(b)


def test_the_c_decoder_agrees_with_clbackup_on_a_seeded_corpus_that_reaches_every_rule(driver):
    rng = random.Random(7193)
    bufs = [rand_datagram(rng) for _ in range(6000)]
    assert {(cb.drop_reasons(b) or ["ok"])[0] for b in bufs} == set(CODES) - {"order"} | {"ok"}
    got = run(driver, ["decode %s" % (b.hex() or "-") for b in bufs])
    bad = [(b.hex(), cb.result_line(b), g) for b, g in zip(bufs, got) if cb.result_line(b) != g]
    assert not bad, bad[:3]


# ============================================================ 3: the display unit against the primary's

def test_every_raw_can_speed_shows_the_number_the_primary_shows(driver):
    pairs = [tuple(int(x, 16) for x in p.split(":")) for p in run(driver, ["raw"])[0].split(" ")]
    assert len(pairs) == 65536
    bad = [(k - 32768, p) for k, p in enumerate(pairs) if p[0] != p[1]]
    assert not bad, (len(bad), bad[:3])
    assert [p[0] for p in pairs] == [cb.speed_kmh10(raw * 10) for raw in range(-32768, 32768)]
    assert max(p[1] for p in pairs) == 3000 and pairs[32768] == (0, 0)


# ============================================================ 4: the receiver, on a stepped clock

class Seen:
    """One reply of the driver: the call's result and the receiver."""

    def __init__(self, line):
        f = line.split(" ")
        self.result = None if f[0] == "-" else int(f[0])
        self.values = tuple(int(x) for x in f[1:5])             # speed_fresh, gear_fresh, speed_kmh10, gear
        self.accepted, self.restarts = int(f[5]), int(f[6])
        self.drops = [int(x) for x in f[7].split(",")]


def steps(driver, lines):
    """The events through the C receiver, and through clbackup's, which must say the same."""
    got = run(driver, ["init"] + lines)[1:]
    rx = cb.Rx()
    for ln, g in zip(lines, got):
        f = ln.split(" ")
        if f[0] == "tick":
            rx.tick(int(f[1]))
            assert "- " + rx.line() == g, ln
        else:
            assert "%d %s" % (rx.step(int(f[1]), bytes.fromhex(f[2].replace("-", ""))), rx.line()) == g, ln
    return [Seen(g) for g in got]


def test_a_receiver_set_up_or_zeroed_has_received_nothing(driver):
    none = "0 0 0 0 0 0 0,0,0,0,0,0,0,0,0,0"
    assert run(driver, ["zero", "init", "tick 0", "tick 10000", "zero", "tick 0"]) == [none, none, "- " + none, "- " + none, none, "- " + none]


@pytest.mark.parametrize("age", [0, 1, 250, 499])
def test_a_value_is_fresh_until_its_own_age_and_the_wait_make_500_ms(driver, age):
    for total, want in ((499, (1, 1, 360, -2)), (500, (0, 0, 0, 0)), (501, (0, 0, 0, 0))):
        got = steps(driver, [at(1000, dg(1, 0, age, 10000, -2)), tick(1000 + total - age)])
        assert got[0].result == 0 and got[0].values == (1, 1, 360, -2)
        assert got[1].values == want, total


@pytest.mark.parametrize("age", [500, 501, 0xFFFF])
def test_a_datagram_with_an_age_of_500_ms_or_more_is_accepted_and_fresh_for_no_one(driver, age):
    got = steps(driver, [at(1000, dg(1, 0, 10, 20000, 3)), at(1001, dg(2, 0, age, 10000, -2)), at(1002, dg(2, 0, 0, 1, 1))])
    assert [g.result for g in got] == [0, 0, ORDER] and [g.accepted for g in got] == [1, 2, 2]
    assert [g.values for g in got] == [(1, 1, 720, 3), (0, 0, 0, 0), (0, 0, 0, 0)]


def test_a_slot_absent_from_the_last_accepted_datagram_is_not_fresh_at_once(driver):
    got = steps(driver, [at(0, dg(1, v=10000, gear=3)), at(1, dg(2, gear=3)), at(2, dg(3, v=20000)), at(3, dg(4)), at(4, dg(5, v=0, gear=0))])
    assert [g.values for g in got] == [(1, 1, 360, 3), (0, 1, 0, 3), (1, 0, 720, 0), (0, 0, 0, 0), (1, 1, 0, 0)]


def test_a_drop_of_any_rule_is_counted_and_changes_nothing_else(driver):
    first = at(100, dg(50, age=100, v=10000, gear=3))
    for buf, want in [(b, CODES[c]) for _n, b, c in DROP_CASES] + [(dg(50, v=1, gear=1), ORDER), (dg(49, v=1, gear=1), ORDER)]:
        got = steps(driver, [first, at(400, buf), tick(499), tick(500), at(501, dg(51, v=20000))])
        assert got[1].result == want and got[1].drops == [int(i == want) for i in range(10)]
        assert [g.values for g in got[:4]] == [(1, 1, 360, 3)] * 3 + [(0, 0, 0, 0)], "refreshed nothing"
        assert (got[4].result, got[4].accepted, got[4].restarts, got[4].values) == (0, 2, 0, (1, 0, 720, 0))


def test_the_order_rule_and_the_restart(driver):
    got = steps(driver, [at(0, dg(900, v=10000)), at(999, dg(1, v=20000)), at(999, dg(900, v=20000)), at(1000, dg(900, v=30000)),
                         at(1001, dg(901, v=40000)), at(2001, dg(1, v=50000)), at(2002, dg(2, v=60000)), at(9000, dg(3, v=70000))])
    assert [g.result for g in got] == [0, ORDER, ORDER, 0, 0, 0, 0, 0]
    assert [g.restarts for g in got] == [0, 0, 0, 1, 1, 2, 2, 2] and got[-1].accepted == 6
    assert [g.values[2] for g in got] == [360, 0, 0, 1080, 1440, 1800, 2160, 2520]


def test_a_dropped_datagram_does_not_hold_off_the_restart(driver):
    got = steps(driver, [at(0, dg(900, v=10000)), at(500, dg(1, v=20000)), at(999, dg(2, v=20000)), at(1000, dg(3, v=30000))])
    assert [g.result for g in got] == [0, ORDER, ORDER, 0] and got[-1].restarts == 1 and got[-1].values == (1, 0, 1080, 0)


def test_seq_is_compared_over_its_64_bits(driver):
    for a, b in ((0xFFFFFFFF, 1 << 32), (U64_MAX - 1, U64_MAX)):
        got = steps(driver, [at(0, dg(a, v=0)), at(1, dg(b, v=0)), at(2, dg(a, v=0)), at(3, dg(1, v=0))])
        assert [g.result for g in got] == [0, 0, ORDER, ORDER]


def sent(seq, up_ms, **slots):
    """A datagram with the sending host's own clock in it."""
    return dg(seq, round(up_ms * MS), **slots)


def test_one_late_datagram_of_the_senders_earlier_run_is_dropped_and_the_running_one_goes_on(driver):
    events = [at(t, sent(1 + t // 100, UP_MS + t, v=33333)) for t in range(0, 1000, 100)]
    events += [at(1160 + t, sent(1 + t // 100, UP_MS + 1160 + t, v=8000)) for t in range(0, 500, 100)]
    events.insert(12, at(1280, sent(11, UP_MS + 1000, v=33333)))
    got = steps(driver, events)
    assert [i for i, g in enumerate(got) if g.result] == [12] and got[12].result == ORDER
    assert {g.values[2] for g in got[10:]} == {288} and got[-1].restarts == 1


def test_another_hosts_sender_is_dropped_while_one_sends_and_a_host_that_started_again_waits_restart_ms(driver):
    for off in (-UP_MS + 5000, UP_MS):
        got = steps(driver, [e for t in range(0, 2000, 100) for e in (at(t, sent(20 + t // 100, UP_MS + t, v=8000)),
                                                                      at(t + 50, sent(500 + t // 100, UP_MS + off + t, v=33333)))])
        assert [g.result for g in got] == [0, ORDER] * 20 and {g.values[2] for g in got} == {288}
    got = steps(driver, [at(0, sent(900, UP_MS, v=8000)), at(999, sent(1, 20, v=1000)), at(1000, sent(2, 21, v=1000))])
    assert [g.result for g in got] == [0, ORDER, 0] and got[-1].restarts == 1


def test_an_earlier_now_is_taken_at_the_latest_seen_and_the_clocks_end_does_not_wrap(driver):
    got = steps(driver, [at(1000, dg(1, v=10000)), tick(1499), tick(0), at(0, dg(2, v=20000)), tick(1998), tick(1999)])
    assert [g.values[2] for g in got] == [360, 360, 360, 720, 720, 0]
    end = U64_MAX
    got = steps(driver, [at(0, dg(1, age=400, v=10000)), tick(end), at(end, dg(2, age=499, v=10000)), tick(end)])
    assert [g.values[0] for g in got] == [1, 0, 1, 1], "age + elapsed does not fit 64 bits at the second"


def streams(seed, n):
    """n seeded streams of (now_ms, a datagram or None); the clock and the seq mostly go up."""
    rng = random.Random(seed)
    for _ in range(n):
        now, runs, out = rng.randrange(3000), Runs(rng), []
        for _k in range(rng.randrange(4, 40)):
            now = max(0, now + rng.choice((0, 1, 20, 100, 100, 100, 249, 250, 499, 500, 501, 999, 1000, 1001, -50)))
            if rng.random() < 0.4:
                out.append((now, None))
            else:
                out.append((now, rand_datagram(rng, runs.place(now))))
        yield out


def test_random_streams_never_show_a_value_500_ms_old_and_the_c_agrees_with_python(driver):
    """The shadow: what the last accepted datagram held, read from its bytes, and when it came."""
    lines, want = [], []
    for events in streams(32, 400):
        lines.append("init")
        want.append("")
        rx, latest, held = cb.Rx(), 0, None
        for now, buf in events:
            latest = max(latest, now)
            head = "-"
            if buf is None:
                rx.tick(now)
            else:
                r = rx.step(now, buf)
                head = str(r)
                if r == 0:
                    held = (latest,) + struct.unpack("<4sBBHQQib3x", buf)
            shown = (0, 0, 0, 0)
            if held is not None and latest - held[0] + held[4] < 500:
                shown = (held[3] & 1, held[3] >> 1 & 1, ref_kmh10(held[7]), held[8])
            assert (rx.speed_fresh, rx.gear_fresh, rx.speed_kmh10, rx.gear) == shown, (now, events)
            lines.append(tick(now) if buf is None else at(now, buf))
            want.append(head + " " + rx.line())
    got = run(driver, lines)
    bad = [(ln, w, g) for ln, w, g in zip(lines, want, got) if w and w != g]
    assert not bad, bad[:3]


def test_one_long_step_ends_where_many_small_ones_do(driver):
    for events in streams(33, 40):
        whole, split, kept, latest = ["init"], ["init"], [0], 0
        for now, b in events:
            ln = tick(now) if b is None else at(now, b)
            split += [tick(t) for t in range(latest, now, 7)] + [ln]
            kept.append(len(split) - 1)
            whole.append(ln)
            latest = max(latest, now)
        many = run(driver, split)
        assert run(driver, whole) == [many[k] for k in kept], events


# ============================================================ 5: the other datagrams

def test_another_datagram_is_refused_here_and_a_qcb1_one_by_the_feed_and_the_link(driver):
    v1, v2 = cf.encode(1, 0, v=1.0, gear=1), cf.encode2(1, 0, v=1.0, gear=1)
    rec = cl.encode(cl.Rec(state=cl.ZERO_STATE, seq=1, mono_ms=0))
    assert (len(v1), len(v2), len(rec)) == (48, 96, 72)
    others = (v1, v2, rec, v1[:32], v2[:32], rec[:32], bytes(64))
    assert [g.result for g in steps(driver, [at(0, b) for b in others])] == [1, 1, 1, 2, 2, 2, 1]
    for d in (BOTH, EMPTY):
        assert run(driver, ["feed " + d.hex(), "link " + d.hex()]) == ["1 0", "1"]
        assert cf.drop_reasons(d) == ["length"] and cl.refuse_reasons(d) == ["length"]


# ============================================================ the README

def test_the_readmes_section_stands_before_the_links_and_says_what_the_source_is_and_is_not():
    text = (CLUSTER / "README.md").read_text(encoding="utf-8")
    heads = re.findall(r"^## (.*)$", text, re.M)
    i = heads.index("The backup source: QCB1")
    assert heads[i + 1] == "The cluster link: QCS1" and heads[i - 1] == "The display units"
    sec = text[text.index("## The backup source: QCB1"):text.index("## The cluster link: QCS1")]
    words = " ".join(sec.split())
    firsts = " ".join(ln.split(" | ")[0] for ln in sec.split("\n") if ln.startswith("| `"))
    for name in ("cl_backup.h", "cl_backup.c", "clbackup.py", "../cpp/clbackup/"):
        assert "`%s`" % name in firsts, name
    for fact in ("32 bytes", "port 7193", "The hazard is not in it", "a second path from the same simulated bus", "`CL_BACKUP_DROP_*`",
                 "`CL_STALE_MS` (500)", "`CL_RESTART_MS` (1000)", "250 ms", "the player and its recording", "`vcan0`", "the switch",
                 "the Pi 4 and the cluster process", "`replay --feed vcan`", "`up --feed ros`", "never uses `vcan0`",
                 "`--feed dumpfile`", "validation, not integrity or authentication",
                 "`sdv-cluster-backup --can IFNAME --bind ADDR --to ADDR [--port 7193] [--seconds S]`",
                 "`python3 -B sdv/cluster/clbackup.py vectors tests/fixtures/cluster/qcb1-vectors.txt`",
                 "tests/test_sdv_cluster_backup.py", "tests/test_sdv_clbackup_cpp.py",
                 "do not show: the Orin, a real CAN bus, the cluster drawing",
                 "a value's true age when its frame came before the kernel had begun to stamp"):
        assert fact in words, fact
    assert "redundan" not in words.lower() and "independent sensor" not in words
