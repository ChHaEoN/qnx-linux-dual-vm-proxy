"""clmap.py -- the QM feed's static map pack QCM1: encode, decode, the refusals and the vector file (sdv/cluster).

The pack holds a map's road geometry once, so that no datagram has to: one file per map, `<map id in hex>.qcm`, copied
to the card; this tree holds none. Its C twin is cl_map.c, held to this module by tests/test_sdv_cluster_map.py through
tests/fixtures/cluster/qcm1-vectors.txt. The layout is in cl_map.h and QM-FEED.md.

THE REFUSALS, 13, in the order they are checked (REFUSE_CODES; cl_map.h's CL_MAP_REFUSE_* carry the same numbers): a size
under 64 or over 512 KiB; magic; version; a non-zero reserved byte; map id 0; a file length field that is not the length;
parts that do not fill the file exactly; the hash; a credit length of 0 or past the text; a line; a building; a lane; a
successor index. `refuse_reasons` names every rule a file breaks, in that order (a wrong size alone: nothing else is read;
the line, building, lane and successor rules are read only when the parts fit), and a reader reports the first. `encode`
writes nothing these rules refuse; every malformed file is a byte patch on a packed one, as the tests build them.

THE VECTORS. `python3 -B clmap.py vectors OUT` writes the vector file (`vectors_text`); `python3 -B clmap.py check FILE`
compares one with it (exit 0 current, 1 stale). ASCII, LF, fields separated by one tab: `clmap-vectors 1`, then `codes`,
`fields` and `records N`, then N records `NAME HEX RESULT`. RESULT is `result_line`'s text: `drop CODE`, or `ok` with the head
and then every part as the typed reads give it.

THE SAMPLE (`sample_pack`) is a made-up map for the tests and the play file: a junction with a left, a right, a straight
and a U-turn lane, a bend with no choice, two kinds of line, a building and street names. It is not a real place and holds
no real map data.

What a pack does NOT show: the map it was made from, where it was made (the converter is another program), and any
drawing: this module only encodes and checks bytes.

Standard library only; nothing here imports another sdv package.
"""
from __future__ import annotations

import struct
import sys
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

MAGIC = b"QCM1"
VERSION = 1
HEAD_BYTES = 64
MAX_BYTES = 524288
LINE_BYTES, BUILDING_BYTES, LANE_BYTES, SUCC_BYTES, POINT_BYTES = 8, 8, 32, 4, 8
LIMIT_MAX = 250
KIND_EDGE, KIND_DIVIDER, KIND_SOLID, KIND_DASHED, KIND_JUNCTION = 1, 2, 3, 4, 5
SAMPLE_MAP_ID = 0x51D0A001

REFUSE_CODES: Dict[str, int] = {
    "size": 1,
    "magic": 2,
    "version": 3,
    "reserved": 4,
    "map-id": 5,
    "length": 6,
    "parts": 7,
    "hash": 8,
    "credit": 9,
    "line": 10,
    "building": 11,
    "lane": 12,
    "successor": 13,
}


class MapError(Exception):
    """A pack or request the rules refuse; `rule` names the first rule broken."""

    def __init__(self, message: str, rule: str = "") -> None:
        super().__init__(message)
        self.rule = rule


@dataclass
class Lane:
    id: int
    first_point: int
    count: int
    turn: int = 0
    limit: int = 0
    length: int = 0
    name_off: int = 0
    name_len: int = 0
    first_succ: int = 0
    succ_count: int = 0


@dataclass
class Pack:
    map_id: int
    length: int
    lines: List[Tuple[int, int, int]] = field(default_factory=list)          # first point, count, kind
    buildings: List[Tuple[int, int, int]] = field(default_factory=list)      # first point, count, height dm
    lanes: List[Lane] = field(default_factory=list)
    succs: List[int] = field(default_factory=list)
    points: List[Tuple[int, int]] = field(default_factory=list)
    text: bytes = b""
    credit_len: int = 0

    @property
    def credit(self) -> bytes:
        return self.text[:self.credit_len]

    def name(self, lane: Lane) -> bytes:
        return self.text[lane.name_off:lane.name_off + lane.name_len]


def fnv1a(data: bytes) -> int:
    h = 2166136261
    for b in data:
        h = ((h ^ b) * 16777619) & 0xFFFFFFFF
    return h


def _u16(b: bytes, o: int) -> int:
    return int.from_bytes(b[o:o + 2], "little")


def _u32(b: bytes, o: int) -> int:
    return int.from_bytes(b[o:o + 4], "little")


def _i32(b: bytes, o: int) -> int:
    return int.from_bytes(b[o:o + 4], "little", signed=True)


def _sizes(buf: bytes) -> Optional[List[int]]:
    """The part sizes of the head's counts when they fill the file exactly, else None."""
    n_lines, n_points, n_lanes, n_succ, n_build, n_text = (_u32(buf, o) for o in (20, 24, 28, 32, 36, 40))
    sizes = [n_lines * LINE_BYTES, n_build * BUILDING_BYTES, n_lanes * LANE_BYTES, n_succ * SUCC_BYTES, n_points * POINT_BYTES,
             n_text]
    return sizes if HEAD_BYTES + sum(sizes) == len(buf) else None


def _line_bad(buf: bytes, off: int, n_points: int) -> bool:
    first, count, kind, zero = _u32(buf, off), _u16(buf, off + 4), buf[off + 6], buf[off + 7]
    return count < 2 or first + count > n_points or not KIND_EDGE <= kind <= KIND_JUNCTION or zero != 0


def _building_bad(buf: bytes, off: int, n_points: int) -> bool:
    return _u16(buf, off + 4) < 3 or _u32(buf, off) + _u16(buf, off + 4) > n_points


def _lane_bad(buf: bytes, off: int, prev: Optional[int], n_points: int, n_text: int, n_succ: int) -> bool:
    lid, fp, count, turn, limit = _u32(buf, off), _u32(buf, off + 4), _u16(buf, off + 8), buf[off + 10], buf[off + 11]
    name_off, name_len, fs, sc = _u32(buf, off + 16), buf[off + 20], _u32(buf, off + 24), _u16(buf, off + 28)
    return (prev is not None and lid <= prev or count < 2 or fp + count > n_points or turn > 3 or limit > LIMIT_MAX
            or name_off + name_len > n_text or any(buf[off + 21:off + 24]) or fs + sc > n_succ or _u16(buf, off + 30) != 0)


def refuse_reasons(buf: bytes) -> List[str]:
    """Every rule the file breaks, in rule order. A size outside 64..512 KiB alone: nothing else is read."""
    if not HEAD_BYTES <= len(buf) <= MAX_BYTES:
        return ["size"]
    out: List[str] = []
    if buf[:4] != MAGIC:
        out.append("magic")
    if buf[4] != VERSION:
        out.append("version")
    if any(buf[5:8]) or any(buf[48:64]):
        out.append("reserved")
    if _u32(buf, 8) == 0:
        out.append("map-id")
    if _u32(buf, 12) != len(buf):
        out.append("length")
    sizes = _sizes(buf)
    if sizes is None:
        out.append("parts")
    if _u32(buf, 16) != fnv1a(buf[HEAD_BYTES:]):
        out.append("hash")
    credit, n_text = _u32(buf, 44), _u32(buf, 40)
    if credit < 1 or credit > n_text:
        out.append("credit")
    if sizes is None:
        return out
    n_lines, n_points, n_lanes, n_succ, n_build = (_u32(buf, o) for o in (20, 24, 28, 32, 36))
    off_lines = HEAD_BYTES
    off_build = off_lines + sizes[0]
    off_lanes = off_build + sizes[1]
    off_succ = off_lanes + sizes[2]
    if any(_line_bad(buf, off_lines + LINE_BYTES * i, n_points) for i in range(n_lines)):
        out.append("line")
    if any(_building_bad(buf, off_build + BUILDING_BYTES * i, n_points) for i in range(n_build)):
        out.append("building")
    ids = [_u32(buf, off_lanes + LANE_BYTES * i) for i in range(n_lanes)]
    if any(_lane_bad(buf, off_lanes + LANE_BYTES * i, ids[i - 1] if i else None, n_points, n_text, n_succ) for i in range(n_lanes)):
        out.append("lane")
    if any(_u32(buf, off_succ + SUCC_BYTES * i) >= n_lanes for i in range(n_succ)):
        out.append("successor")
    return out


def decode(buf: bytes) -> Pack:
    """The pack; MapError names the first rule broken."""
    reasons = refuse_reasons(buf)
    if reasons:
        raise MapError("refused: " + reasons[0], reasons[0])
    n_lines, n_points, n_lanes, n_succ, n_build, n_text = (_u32(buf, o) for o in (20, 24, 28, 32, 36, 40))
    pos = HEAD_BYTES
    p = Pack(_u32(buf, 8), len(buf), credit_len=_u32(buf, 44))
    for i in range(n_lines):
        o = pos + LINE_BYTES * i
        p.lines.append((_u32(buf, o), _u16(buf, o + 4), buf[o + 6]))
    pos += n_lines * LINE_BYTES
    for i in range(n_build):
        o = pos + BUILDING_BYTES * i
        p.buildings.append((_u32(buf, o), _u16(buf, o + 4), _u16(buf, o + 6)))
    pos += n_build * BUILDING_BYTES
    for i in range(n_lanes):
        o = pos + LANE_BYTES * i
        p.lanes.append(Lane(_u32(buf, o), _u32(buf, o + 4), _u16(buf, o + 8), buf[o + 10], buf[o + 11], _u32(buf, o + 12),
                            _u32(buf, o + 16), buf[o + 20], _u32(buf, o + 24), _u16(buf, o + 28)))
    pos += n_lanes * LANE_BYTES
    p.succs = [_u32(buf, pos + SUCC_BYTES * i) for i in range(n_succ)]
    pos += n_succ * SUCC_BYTES
    p.points = [(_i32(buf, pos + POINT_BYTES * i), _i32(buf, pos + POINT_BYTES * i + 4)) for i in range(n_points)]
    pos += n_points * POINT_BYTES
    p.text = bytes(buf[pos:pos + n_text])
    return p


def encode(map_id: int, credit: str, *, lines: Sequence[Tuple[int, int, int]] = (), buildings: Sequence[Tuple[int, int, int]] = (),
           lanes: Sequence[Dict[str, object]] = (), points: Sequence[Tuple[int, int]] = ()) -> bytes:
    """A pack. A lane is {id, first_point, count, turn, limit, length, name, succs} (name a str or absent, succs a list of lane
    indices); the names go into the text after the credit, in lane order. Refuses what the rules would refuse."""
    raw_credit = credit.encode("utf-8")
    text = bytearray(raw_credit)
    succs: List[int] = []
    lane_bytes = bytearray()
    for ln in lanes:
        name = str(ln.get("name", "")).encode("utf-8")
        off = len(text)
        text += name
        ss = [int(s) for s in ln.get("succs", ())]       # type: ignore[attr-defined]
        lane_bytes += struct.pack("<IIHBBIIB3xIHH", int(ln["id"]), int(ln["first_point"]), int(ln["count"]),  # type: ignore[call-overload]
                                  int(ln.get("turn", 0)), int(ln.get("limit", 0)), int(ln.get("length", 0)),  # type: ignore[call-overload]
                                  off, len(name), len(succs), len(ss), 0)
        succs += ss
    body = b"".join(struct.pack("<IHBx", f, c, k) for f, c, k in lines)
    body += b"".join(struct.pack("<IHH", f, c, h) for f, c, h in buildings)
    body += bytes(lane_bytes)
    body += b"".join(struct.pack("<I", s) for s in succs)
    body += b"".join(struct.pack("<ii", x, y) for x, y in points)
    body += bytes(text)
    head = bytearray(HEAD_BYTES)
    head[0:4] = MAGIC
    head[4] = VERSION
    struct.pack_into("<IIIIIIIII", head, 8, map_id, HEAD_BYTES + len(body), fnv1a(body), len(lines), len(points), len(lanes),
                     len(succs), len(buildings), len(text))
    struct.pack_into("<I", head, 44, len(raw_credit))
    out = bytes(head) + body
    reasons = refuse_reasons(out)
    if reasons:
        raise MapError("the request breaks rule " + reasons[0], reasons[0])
    return out


def sample_pack(map_id: int = SAMPLE_MAP_ID) -> bytes:
    """The made-up map (module docstring): points in cm in the map frame, a junction at the origin."""
    pts: List[Tuple[int, int]] = []

    def run(*xy: Tuple[int, int]) -> Tuple[int, int]:
        first = len(pts)
        pts.extend(xy)
        return first, len(xy)

    approach = run((-6000, 0), (-3000, 0), (0, 0))
    left = run((0, 0), (800, 400), (1200, 1200), (1200, 4000))
    right = run((0, 0), (800, -400), (1200, -1200), (1200, -4000))
    straight = run((0, 0), (3000, 0), (6000, 0))
    uturn = run((0, 0), (600, 600), (0, 1200), (-1000, 1200))
    bend = run((20000, 0), (23000, 500), (25000, 2500), (25500, 5500))
    after_bend = run((25500, 5500), (25500, 9000))
    edge_a = run((-6000, 175), (-3000, 175), (0, 175))
    edge_b = run((-6000, -175), (-3000, -175), (0, -175))
    divider = run((0, 0), (6000, 0))
    inside = run((0, 0), (1200, 1200))
    house = run((2000, 3000), (4000, 3000), (4000, 5000), (2000, 5000))
    house_b = run((2500, -3000), (4500, -3000), (4500, -4500))
    lanes: List[Dict[str, object]] = [
        dict(id=100, first_point=approach[0], count=approach[1], turn=0, limit=50, length=6000, name="Sample Street", succs=[1, 2, 3, 4]),
        dict(id=101, first_point=left[0], count=left[1], turn=1, limit=30, length=4300, name="Müllerweg", succs=[]),
        dict(id=102, first_point=right[0], count=right[1], turn=2, limit=30, length=4300, name="Rechtsstraße", succs=[]),
        dict(id=103, first_point=straight[0], count=straight[1], turn=0, limit=50, length=6000, name="Sample Street", succs=[]),
        dict(id=104, first_point=uturn[0], count=uturn[1], turn=3, limit=0, length=2400, succs=[]),
        dict(id=110, first_point=bend[0], count=bend[1], turn=0, limit=0, length=6200, name="Bendway", succs=[6]),
        dict(id=111, first_point=after_bend[0], count=after_bend[1], turn=0, limit=0, length=3500, succs=[]),
    ]
    return encode(map_id, "\u00a9 Made-up test map, not a real place",
                  lines=[(edge_a[0], edge_a[1], KIND_EDGE), (edge_b[0], edge_b[1], KIND_EDGE), (divider[0], divider[1], KIND_DIVIDER),
                         (inside[0], inside[1], KIND_JUNCTION), (approach[0], approach[1], KIND_DASHED),
                         (straight[0], straight[1], KIND_SOLID)],
                  buildings=[(house[0], house[1], 90), (house_b[0], house_b[1], 0)], lanes=lanes, points=pts)


# --- the display of a result ------------------------------------------------------------------------------------------

FORMAT = "clmap-vectors\t1"
FIELDS = ("ok map_id length lines points lanes succs buildings text credit_len | lines first:count:kind | buildings first:count:height"
          " | lanes id:first:count:turn:limit:length:name_off:name_len:first_succ:succ_count | succs | points x:y | credit_hex"
          " | names_hex per lane")


def result_line(buf: bytes) -> str:
    """What the vector file and the C driver say about these bytes."""
    reasons = refuse_reasons(buf)
    if reasons:
        return "drop\t%d" % REFUSE_CODES[reasons[0]]
    p = decode(buf)
    head = ["ok", "%08x" % p.map_id, "%d" % p.length, "%d" % len(p.lines), "%d" % len(p.points), "%d" % len(p.lanes),
            "%d" % len(p.succs), "%d" % len(p.buildings), "%d" % len(p.text), "%d" % p.credit_len]
    parts = [",".join("%d:%d:%d" % x for x in p.lines) or "-", ",".join("%d:%d:%d" % x for x in p.buildings) or "-",
             ",".join("%d:%d:%d:%d:%d:%d:%d:%d:%d:%d" % (ln.id, ln.first_point, ln.count, ln.turn, ln.limit, ln.length, ln.name_off,
                                                       ln.name_len, ln.first_succ, ln.succ_count) for ln in p.lanes) or "-",
             ",".join("%d" % s for s in p.succs) or "-", ",".join("%d:%d" % x for x in p.points) or "-", p.credit.hex(),
             ",".join(p.name(ln).hex() or "-" for ln in p.lanes) or "-"]
    return "\t".join(head + parts)


# --- the vectors ------------------------------------------------------------------------------------------------------

def rehash(buf: bytes) -> bytes:
    """buf with its hash field made right for its bytes after the head."""
    b = bytearray(buf)
    struct.pack_into("<I", b, 16, fnv1a(bytes(b[HEAD_BYTES:])))
    return bytes(b)


def refile(buf: bytes) -> bytes:
    """buf with its length field and its hash made right."""
    b = bytearray(buf)
    struct.pack_into("<I", b, 12, len(b))
    return rehash(bytes(b))


def patched(buf: bytes, *edits: Tuple[int, bytes]) -> bytes:
    b = bytearray(buf)
    for off, data in edits:
        b[off:off + len(data)] = data
    return bytes(b)


def layout(buf: bytes) -> Dict[str, int]:
    """The offset of each part of a sound pack."""
    n_lines, n_points, n_lanes, n_succ, n_build = (_u32(buf, o) for o in (20, 24, 28, 32, 36))
    lines = HEAD_BYTES
    build = lines + n_lines * LINE_BYTES
    lanes = build + n_build * BUILDING_BYTES
    succ = lanes + n_lanes * LANE_BYTES
    pts = succ + n_succ * SUCC_BYTES
    return dict(lines=lines, buildings=build, lanes=lanes, succs=succ, points=pts, text=pts + n_points * POINT_BYTES)


def vector_records() -> List[Tuple[str, bytes]]:
    """The vector set, in file order: sound packs, then one of each malformed kind and the order cases. Each malformed record is
    checked to break the rules it is there for and no other. The 512 KiB bound is in the tests, not here."""
    recs: List[Tuple[str, bytes]] = []

    def add(name: str, data: bytes, rules: Optional[List[str]] = None) -> None:
        got = refuse_reasons(data)
        if got != (rules or []):
            raise MapError("vector %s breaks %r, not %r" % (name, got, rules or []))
        recs.append((name, data))

    base = sample_pack()
    lay = layout(base)
    nl, np_, nlanes, ns = (_u32(base, o) for o in (20, 24, 28, 32))
    add("sample", base)
    add("minimal", encode(1, "c"))
    add("credit-only-utf8", encode(0xFFFFFFFF, "\u00a9 \u20ac \U0001F697"))
    add("one-line", encode(2, "c", lines=[(0, 2, 1)], points=[(0, 0), (1, 1)]))
    add("one-building", encode(3, "c", buildings=[(0, 3, 0)], points=[(-1, -1), (2147483647, -2147483648), (5, 5)]))
    add("one-lane", encode(4, "c", lanes=[dict(id=0xFFFFFFFF, first_point=0, count=2, turn=3, limit=250, length=0xFFFFFFFF, name="n")],
                           points=[(0, 0), (1, 1)]))
    add("lane-self-successor", encode(5, "c", lanes=[dict(id=1, first_point=0, count=2, succs=[0, 0])], points=[(0, 0), (1, 1)]))
    add("lane-name-empty", encode(6, "c", lanes=[dict(id=1, first_point=0, count=2)], points=[(0, 0), (1, 1)]))
    for k in range(1, 6):
        add("line-kind-%d" % k, encode(7, "c", lines=[(0, 2, k)], points=[(0, 0), (1, 1)]))
    # one of each malformed kind
    for n in (0, 1, 63):
        add("size-%d" % n, base[:n], ["size"])
    for i in range(4):
        add("magic-byte-%d" % i, patched(base, (i, bytes([base[i] ^ 0x20]))), ["magic"])
    for v in (0, 2, 255):
        add("version-%d" % v, patched(base, (4, bytes([v]))), ["version"])
    for i in list(range(5, 8)) + list(range(48, 64)):
        add("reserved-byte-%d" % i, patched(base, (i, b"\x01")), ["reserved"])
    add("map-id-0", patched(base, (8, bytes(4))), ["map-id"])
    add("length-plus-1", patched(base, (12, struct.pack("<I", len(base) + 1))), ["length"])
    add("length-minus-1", patched(base, (12, struct.pack("<I", len(base) - 1))), ["length"])
    add("length-0", patched(base, (12, bytes(4))), ["length"])
    for name, off in (("lines", 20), ("points", 24), ("lanes", 28), ("succs", 32), ("buildings", 36), ("text", 40)):
        add("parts-%s-plus-1" % name, patched(base, (off, struct.pack("<I", _u32(base, off) + 1))), ["parts"])
        add("parts-%s-minus-1" % name, patched(base, (off, struct.pack("<I", _u32(base, off) - 1))), ["parts"])
        add("parts-%s-huge" % name, patched(base, (off, b"\xff\xff\xff\xff")), ["parts"])
    add("parts-file-longer", refile(base + b"\x00"), ["parts"])
    add("parts-file-shorter", refile(base[:-1]), ["parts"])
    add("parts-head-only", refile(base[:64]), ["parts"])
    add("hash-field", patched(base, (16, bytes([base[16] ^ 1]))), ["hash"])
    add("hash-last-byte", patched(base, (len(base) - 1, bytes([base[-1] ^ 1]))), ["hash"])
    add("hash-first-body-byte", patched(base, (HEAD_BYTES, bytes([base[HEAD_BYTES] ^ 0x10]))), ["hash"])
    add("credit-0", patched(base, (44, bytes(4))), ["credit"])
    text = _u32(base, 40)
    add("credit-text", patched(base, (44, struct.pack("<I", text))))
    add("credit-text-plus-1", patched(base, (44, struct.pack("<I", text + 1))), ["credit"])
    add("credit-huge", patched(base, (44, b"\xff\xff\xff\xff")), ["credit"])

    def fix(off: int, data: bytes) -> bytes:
        return rehash(patched(base, (off, data)))

    lo, bo, lao, so = lay["lines"], lay["buildings"], lay["lanes"], lay["succs"]
    # lines: first+count at the end of the points, one past, count 1 and 0, kind, the zero byte
    add("line-end-exact", fix(lo, struct.pack("<IH", np_ - 2, 2)))
    add("line-end-plus-1", fix(lo, struct.pack("<IH", np_ - 1, 2)), ["line"])
    add("line-first-past", fix(lo, struct.pack("<I", np_)), ["line"])
    add("line-first-huge", fix(lo, b"\xff\xff\xff\xff"), ["line"])
    add("line-count-huge", fix(lo + 4, b"\xff\xff"), ["line"])
    for c in (0, 1):
        add("line-count-%d" % c, fix(lo + 4, struct.pack("<H", c)), ["line"])
    for k in (0, 6, 255):
        add("line-kind-%d" % k, fix(lo + 6, bytes([k])), ["line"])
    add("line-zero-byte", fix(lo + 7, b"\x01"), ["line"])
    add("line-last-bad", fix(lo + LINE_BYTES * (nl - 1) + 4, struct.pack("<H", 1)), ["line"])
    add("building-end-exact", fix(bo, struct.pack("<IH", np_ - 3, 3)))
    add("building-end-plus-1", fix(bo, struct.pack("<IH", np_ - 2, 3)), ["building"])
    add("building-first-huge", fix(bo, b"\xff\xff\xff\xff"), ["building"])
    add("building-count-huge", fix(bo + 4, b"\xff\xff"), ["building"])
    for c in (0, 1, 2):
        add("building-count-%d" % c, fix(bo + 4, struct.pack("<H", c)), ["building"])
    add("building-last-bad", fix(bo + BUILDING_BYTES, struct.pack("<IH", np_, 3)), ["building"])
    # lanes: id order, centre points, turn, limit, name, successors, the reserved bytes
    add("lane-id-equal", fix(lao + LANE_BYTES, base[lao:lao + 4]), ["lane"])
    add("lane-id-falling", fix(lao + LANE_BYTES, struct.pack("<I", 1)), ["lane"])
    add("lane-id-first-0", fix(lao, bytes(4)))
    add("lane-points-end-exact", fix(lao + 4, struct.pack("<IH", np_ - 3, 3)))
    add("lane-points-end-plus-1", fix(lao + 4, struct.pack("<IH", np_ - 2, 3)), ["lane"])
    add("lane-points-first-huge", fix(lao + 4, b"\xff\xff\xff\xff"), ["lane"])
    for c in (0, 1):
        add("lane-points-count-%d" % c, fix(lao + 8, struct.pack("<H", c)), ["lane"])
    add("lane-points-count-huge", fix(lao + 8, b"\xff\xff"), ["lane"])
    add("lane-turn-3", fix(lao + 10, b"\x03"))
    add("lane-turn-4", fix(lao + 10, b"\x04"), ["lane"])
    add("lane-limit-250", fix(lao + 11, bytes([250])))
    add("lane-limit-251", fix(lao + 11, bytes([251])), ["lane"])
    add("lane-name-end-exact", fix(lao + 16, struct.pack("<I", text - 1)[:4] + b"\x01"))
    add("lane-name-end-plus-1", fix(lao + 16, struct.pack("<I", text) + b"\x01"), ["lane"])
    add("lane-name-off-huge", fix(lao + 16, b"\xff\xff\xff\xff"), ["lane"])
    add("lane-name-len-huge", fix(lao + 20, b"\xff"), ["lane"])
    for i in (21, 22, 23):
        add("lane-name-reserved-%d" % i, fix(lao + i, b"\x01"), ["lane"])
    add("lane-succ-end-exact", fix(lao + 24, struct.pack("<IH", ns - 1, 1)))
    add("lane-succ-end-plus-1", fix(lao + 24, struct.pack("<IH", ns, 1)), ["lane"])
    add("lane-succ-first-huge", fix(lao + 24, b"\xff\xff\xff\xff"), ["lane"])
    add("lane-succ-count-huge", fix(lao + 28, b"\xff\xff"), ["lane"])
    for i in (30, 31):
        add("lane-reserved-%d" % i, fix(lao + i, b"\x01"), ["lane"])
    add("lane-last-bad", fix(lao + LANE_BYTES * (nlanes - 1) + 8, struct.pack("<H", 1)), ["lane"])
    # successors: an index one past the last lane
    add("succ-last-lane", fix(so, struct.pack("<I", nlanes - 1)))
    add("succ-one-past", fix(so, struct.pack("<I", nlanes)), ["successor"])
    add("succ-huge", fix(so, b"\xff\xff\xff\xff"), ["successor"])
    add("succ-last-entry-bad", fix(so + SUCC_BYTES * (ns - 1), struct.pack("<I", nlanes)), ["successor"])
    # the order of the rules where two apply
    add("order-magic-version", patched(base, (0, b"X"), (4, b"\x02")), ["magic", "version"])
    add("order-version-reserved", patched(base, (4, b"\x02"), (5, b"\x01")), ["version", "reserved"])
    add("order-reserved-map-id", patched(base, (5, b"\x01"), (8, bytes(4))), ["reserved", "map-id"])
    add("order-map-id-length", patched(base, (8, bytes(4)), (12, struct.pack("<I", len(base) + 1))), ["map-id", "length"])
    add("order-length-parts", patched(base, (12, struct.pack("<I", len(base) + 1)), (20, struct.pack("<I", nl + 1))), ["length", "parts"])
    add("order-parts-hash", patched(base, (20, struct.pack("<I", nl + 1)), (16, bytes([base[16] ^ 1]))), ["parts", "hash"])
    add("order-hash-credit", patched(base, (16, bytes([base[16] ^ 1])), (44, bytes(4))), ["hash", "credit"])
    add("order-credit-line", rehash(patched(base, (44, bytes(4)), (lo + 4, struct.pack("<H", 1)))), ["credit", "line"])
    add("order-line-building", rehash(patched(base, (lo + 4, struct.pack("<H", 1)), (bo + 4, struct.pack("<H", 1)))),
        ["line", "building"])
    add("order-building-lane", rehash(patched(base, (bo + 4, struct.pack("<H", 1)), (lao + 10, b"\x04"))), ["building", "lane"])
    add("order-lane-successor", rehash(patched(base, (lao + 10, b"\x04"), (so, struct.pack("<I", nlanes)))), ["lane", "successor"])
    return recs


def _text(recs: Sequence[Tuple[str, bytes]]) -> str:
    names = [n for n, _d in recs]
    if len(set(names)) != len(names):
        raise MapError("two vectors share a name")
    lines = [FORMAT, "codes\t" + ",".join("%d=%s" % (c, n) for n, c in REFUSE_CODES.items()), "fields\t" + FIELDS,
             "records\t%d" % len(recs)]
    lines += ["%s\t%s\t%s" % (n, d.hex(), result_line(d)) for n, d in recs]
    return "\n".join(lines) + "\n"


def vectors_text() -> str:
    """The vector file's text."""
    return _text(vector_records())


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) == 2 and args[0] == "vectors":
        with open(args[1], "w", encoding="ascii", newline="\n") as f:
            f.write(vectors_text())
        return 0
    if len(args) == 2 and args[0] == "check":
        with open(args[1], "rb") as f:
            current = f.read() == vectors_text().encode("ascii")
        print("vectors %s: %s" % ("current" if current else "STALE", args[1]))
        return 0 if current else 1
    sys.stderr.write("usage: clmap.py vectors OUT | check FILE\n")
    return 2


if __name__ == "__main__":
    sys.exit(main())
