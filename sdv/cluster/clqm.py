"""clqm.py -- the QM scene and navigation feed QCQ1: encode, decode, the drop rules, the reader's step model and the vector
file (sdv/cluster).

One sender on the Orin, one UDP datagram form, two readers: the QNX cluster and the AAOS cockpit. Its C twin is cl_qm.c, held
to this module datagram by datagram by tests/test_sdv_cluster_qm.py, through tests/fixtures/cluster/qcq1-vectors.txt and a
seeded corpus. The layout is written out in cl_qm.h and QM-FEED.md; here are _OFF and the encoder.

THE DROP RULES, 17, each a pass over the whole datagram, in this order (DROP_CODES; cl_qm.h's CL_QM_DROP_* carry the same
numbers): length; magic; version; b10..b15 set; a non-zero reserved head byte; a non-zero byte in an absent field; a rule
between fields broken; a head value out of range; the street name; seq 0; more than 8 sections; a section header or body past
the end, or a body length not a multiple of 4; types not rising; the reserved u16 of a section; type 1 or 2 with a count out of
range or a length that does not match; an object that is broken; bytes left after the last section. `drop_reasons` names every
rule a datagram breaks, in that order (a wrong length alone: nothing else is read), and a receiver counts the first. Rule 18,
the order rule, belongs to the step. `encode` writes nothing these rules drop; every malformed datagram is a byte patch on a
packed one, as the tests build them, never a codec option.

THE STEP (`Step`; cl_qm.c's cl_qm_step and cl_qm_tick): the model the C is held to. Its rules are in cl_qm.h.

THE VECTORS. `python3 -B clqm.py vectors OUT` writes the vector file (`vectors_text`); `python3 -B clqm.py check FILE`
compares one with it (exit 0 current, 1 stale). ASCII, LF, fields separated by one tab: `clqm-vectors 1`, then `codes`,
`fields` and `records N`, then N records `NAME HEX RESULT`. RESULT is `result_line`'s text: `drop CODE`, or `ok` and the
decoded fields, integers in decimal and ids, seq and clock in lowercase hex.

THE PLAY FILE (`play`). JSON lines, `#` lines and blank lines ignored; one line is one state: `hold_ms` (the time to wait after
it, 1..3600000), and either `"silent": true` (no datagram) or the datagram's parts, each optional: `sim`, `cut` (booleans),
`map` and `route` (ids), `pose` {x, y, heading, speed, yaw, age}, `turn` [turn, distance dm], `street`, `limit`, `remaining`
[dm, s, age], `arrival`, `path` [age, [[x, y], ...]], `objects` [age, [[class, x, y, heading, length, width, height], ...]].
Each state is sent once per 50 ms tick (TICK_MS) for its hold, so `hold_ms` is a multiple of 50 and a state of 500 ms is ten
datagrams, as the sender's one per 50 ms is; the ages are as written in the state. The seq counts the datagrams sent from 1.
`python3 -B clqm.py play FILE --to 127.0.0.1 [--port 7194] [--scale 1.0]` sends them;
the address must be an IPv4 loopback address. It is a test tool.

Standard library only; nothing here imports another sdv package. It holds test inputs, no result.
"""
from __future__ import annotations

import json
import socket
import struct
import sys
import time
from dataclasses import dataclass, field, replace
from typing import Any, Dict, List, Optional, Sequence, Tuple

MAGIC = b"QCQ1"
VERSION = 1
PORT = 7194
HEAD_BYTES = 128
MAX_BYTES = 1200
MAX_SECTIONS = 8
PATH_MIN, PATH_MAX = 2, 60
OBJ_MAX = 32
OBJ_BYTES = 12
STREET_MAX = 40
XY_ABS_MAX = 10_000_000
HEADING_MAX = 35999
ARRIVAL_MAX = 1439
LIMIT_MAX = 250
SEC_PATH, SEC_OBJECTS, SEC_SPEED = 1, 2, 3
CLASS_MAX = 5

FRESH_MS = 500
LIST_MS = 1000
REMAIN_MS = 3000
RESTART_MS = 1000

# The present bits, flag bit i.
F_POSE, F_MAP, F_ROUTE, F_TURN, F_REMAIN, F_ARRIVAL, F_STREET, F_LIMIT, F_SIM, F_CUT = (1 << i for i in range(10))
F_RESERVED = 0xFC00
FLAG_NAMES = ("pose", "map", "route", "turn", "remaining", "arrival", "street", "limit", "simulated", "cut")

# The drop rules in the order they are checked, with cl_qm.h's numbers.
DROP_CODES: Dict[str, int] = {
    "length": 1,
    "magic": 2,
    "version": 3,
    "flags-reserved": 4,
    "reserved-nonzero": 5,
    "absent-nonzero": 6,
    "field-rule": 7,
    "head-range": 8,
    "street": 9,
    "seq-zero": 10,
    "sections-count": 11,
    "section-bounds": 12,
    "section-types": 13,
    "section-reserved": 14,
    "section-count": 15,
    "object": 16,
    "trailing": 17,
}
DROP_ORDER = 18                           # the step's rule: a seq not above the last accepted one
RESERVED_BYTES = (67,) + tuple(range(108, 128))

# Each field that exists only with its bit: (offset, length, bit).
ABSENT_SPANS = ((24, 4, F_MAP), (28, 4, F_ROUTE), (32, 16, F_POSE), (48, 4, F_TURN), (52, 8, F_REMAIN), (60, 2, F_ARRIVAL),
                (62, 2, F_REMAIN), (64, 1, F_TURN), (65, 1, F_LIMIT), (66, 1, F_STREET), (68, STREET_MAX, F_STREET))
# The rules between fields: a bit and the bits it needs.
DEPENDS = ((F_ROUTE, F_MAP), (F_TURN, F_ROUTE), (F_REMAIN, F_ROUTE), (F_ARRIVAL, F_REMAIN), (F_STREET, F_TURN),
           (F_LIMIT, F_MAP | F_POSE))


class QmError(Exception):
    """A datagram or request the rules refuse; `rule` names the first rule broken."""

    def __init__(self, message: str, rule: str = "") -> None:
        super().__init__(message)
        self.rule = rule


@dataclass
class Obj:
    cls: int = 0
    x: int = 0
    y: int = 0
    heading: int = 0
    length: int = 0
    width: int = 0
    height: int = 0


@dataclass
class Qm:
    """One accepted datagram as sent (cl_qm.h's cl_qm); an absent field is 0."""
    flags: int = 0
    nsections: int = 0
    seq: int = 0
    mono_ns: int = 0
    map_id: int = 0
    route_id: int = 0
    x: int = 0
    y: int = 0
    heading: int = 0
    speed: int = 0
    car: int = 0                          # the car's own speed: section 3's, else speed
    yaw: int = 0
    pose_age: int = 0
    turn_dist: int = 0
    remain_dm: int = 0
    remain_s: int = 0
    arrival: int = 0
    remain_age: int = 0
    turn: int = 0
    limit: int = 0
    street: bytes = b""
    has_path: bool = False
    path_age: int = 0
    path: List[Tuple[int, int]] = field(default_factory=list)
    has_objects: bool = False
    obj_age: int = 0
    objects: List[Obj] = field(default_factory=list)


def _u16(b: bytes, o: int) -> int:
    return int.from_bytes(b[o:o + 2], "little")


def _u32(b: bytes, o: int) -> int:
    return int.from_bytes(b[o:o + 4], "little")


def _u64(b: bytes, o: int) -> int:
    return int.from_bytes(b[o:o + 8], "little")


def _i16(b: bytes, o: int) -> int:
    return int.from_bytes(b[o:o + 2], "little", signed=True)


def _i32(b: bytes, o: int) -> int:
    return int.from_bytes(b[o:o + 4], "little", signed=True)


def _walk(buf: bytes) -> Tuple[List[Tuple[int, int, int, int, int, int]], bool, int]:
    """The sections as far as their headers lie inside the datagram: (type, count, body length, age, reserved, body
    offset) each, whether a header or body ran past the end or a body length was not a multiple of 4, and the offset
    after the last section walked."""
    n = int.from_bytes(buf[5:6], "little")
    pos = HEAD_BYTES
    secs = []
    bad = False
    for _ in range(n):
        if len(buf) - pos < 8:
            bad = True
            break
        typ, cnt, blen, age, res = buf[pos], buf[pos + 1], _u16(buf, pos + 2), _u16(buf, pos + 4), _u16(buf, pos + 6)
        pos += 8
        secs.append((typ, cnt, blen, age, res, pos))
        if blen % 4 or blen > len(buf) - pos:
            bad = True
            break
        pos += blen
    return secs, bad, pos


def _street_bad(buf: bytes) -> bool:
    n = buf[66]
    if n < 1 or n > STREET_MAX:
        return True
    name = buf[68:68 + n]
    if any(c < 0x20 or c == 0x7F for c in name):
        return True
    try:
        name.decode("utf-8")
    except UnicodeDecodeError:
        return True
    return any(buf[68 + n:68 + STREET_MAX])


def _range_bad(buf: bytes, flags: int) -> bool:
    if flags & F_MAP and _u32(buf, 24) == 0:
        return True
    if flags & F_ROUTE and _u32(buf, 28) == 0:
        return True
    if flags & F_POSE and (abs(_i32(buf, 32)) > XY_ABS_MAX or abs(_i32(buf, 36)) > XY_ABS_MAX or _u16(buf, 40) > HEADING_MAX):
        return True
    if flags & F_ARRIVAL and _u16(buf, 60) > ARRIVAL_MAX:
        return True
    if flags & F_TURN and not 1 <= buf[64] <= 4:
        return True
    return bool(flags & F_LIMIT and not 1 <= buf[65] <= LIMIT_MAX)


def _object_bad(o: bytes) -> bool:
    return o[1] != 0 or o[11] != 0 or _u16(o, 6) > HEADING_MAX or 0 in (o[8], o[9], o[10])


def drop_reasons(buf: bytes) -> List[str]:
    """Every rule the datagram breaks, in rule order. A length outside 128..1200 alone: nothing else is read."""
    if not HEAD_BYTES <= len(buf) <= MAX_BYTES:
        return ["length"]
    out: List[str] = []
    flags = _u16(buf, 6)
    nsec = buf[5]
    if buf[:4] != MAGIC:
        out.append("magic")
    if buf[4] != VERSION:
        out.append("version")
    if flags & F_RESERVED:
        out.append("flags-reserved")
    if any(buf[i] for i in RESERVED_BYTES):
        out.append("reserved-nonzero")
    if any(not flags & bit and any(buf[o:o + n]) for o, n, bit in ABSENT_SPANS):
        out.append("absent-nonzero")
    if any(flags & bit and flags & need != need for bit, need in DEPENDS) or (nsec and not flags & F_POSE):
        out.append("field-rule")
    if _range_bad(buf, flags):
        out.append("head-range")
    if flags & F_STREET and _street_bad(buf):
        out.append("street")
    if _u64(buf, 8) == 0:
        out.append("seq-zero")
    if nsec > MAX_SECTIONS:
        out.append("sections-count")
    secs, bad, pos = _walk(buf)
    if bad:
        out.append("section-bounds")
    if any(s[0] <= (secs[i - 1][0] if i else 0) for i, s in enumerate(secs)):
        out.append("section-types")
    if any(s[4] for s in secs):
        out.append("section-reserved")
    fits = []
    count_bad = False
    for typ, cnt, blen, _age, _res, body in secs:
        if typ == SEC_PATH and not (PATH_MIN <= cnt <= PATH_MAX and blen == 4 * cnt):
            count_bad = True
        elif typ == SEC_OBJECTS and not (cnt <= OBJ_MAX and blen == OBJ_BYTES * cnt):
            count_bad = True
        elif typ == SEC_OBJECTS and body + blen <= len(buf):
            fits.append((cnt, body))
    if count_bad:
        out.append("section-count")
    if any(_object_bad(buf[body + OBJ_BYTES * k:body + OBJ_BYTES * (k + 1)]) for cnt, body in fits for k in range(cnt)):
        out.append("object")
    if not bad and pos != len(buf):
        out.append("trailing")
    return out


def decode(buf: bytes) -> Qm:
    """The datagram as sent; QmError names the first rule broken."""
    reasons = drop_reasons(buf)
    if reasons:
        raise QmError("dropped: " + reasons[0], reasons[0])
    q = Qm(flags=_u16(buf, 6), nsections=buf[5], seq=_u64(buf, 8), mono_ns=_u64(buf, 16), map_id=_u32(buf, 24),
           route_id=_u32(buf, 28), x=_i32(buf, 32), y=_i32(buf, 36), heading=_u16(buf, 40), speed=_i16(buf, 42), car=_i16(buf, 42),
           yaw=_i16(buf, 44), pose_age=_u16(buf, 46), turn_dist=_u32(buf, 48), remain_dm=_u32(buf, 52),
           remain_s=_u32(buf, 56), arrival=_u16(buf, 60), remain_age=_u16(buf, 62), turn=buf[64], limit=buf[65],
           street=bytes(buf[68:68 + buf[66]]))
    for typ, cnt, _blen, age, _res, body in _walk(buf)[0]:
        if typ == SEC_PATH:
            q.has_path, q.path_age = True, age
            q.path = [(_i16(buf, body + 4 * i), _i16(buf, body + 4 * i + 2)) for i in range(cnt)]
        elif typ == SEC_OBJECTS:
            q.has_objects, q.obj_age = True, age
            for i in range(cnt):
                o = buf[body + OBJ_BYTES * i:body + OBJ_BYTES * (i + 1)]
                q.objects.append(Obj(o[0] if o[0] <= CLASS_MAX else 0, _i16(o, 2), _i16(o, 4), _u16(o, 6), o[8], o[9], o[10]))
        elif typ == SEC_SPEED and cnt == 1 and _blen == 4 and _u16(buf, body + 2) == 0:
            q.car = _i16(buf, body)
    return q


# --- the encoder ------------------------------------------------------------------------------------------------------

def encode(seq: int, mono_ns: int = 0, *, simulated: bool = False, cut: bool = False, map_id: Optional[int] = None,
           route_id: Optional[int] = None, pose: Optional[Dict[str, int]] = None, turn: Optional[Tuple[int, int]] = None,
           remaining: Optional[Tuple[int, int, int]] = None, arrival: Optional[int] = None, street: Optional[str] = None,
           limit: Optional[int] = None, path: Optional[Tuple[int, Sequence[Tuple[int, int]]]] = None,
           objects: Optional[Tuple[int, Sequence[Sequence[int]]]] = None,
           extra: Sequence[Tuple[int, int, bytes, int]] = ()) -> bytes:
    """One datagram. pose is {x, y, heading, speed, yaw, age}; turn (turn, distance dm); remaining (dm, s, age); path
    (age, [(x, y)]); objects (age, [(class, x, y, heading, length, width, height)]); extra [(type, count, body, age)]
    for a section of a type the reader skips. Refuses what the drop rules would drop."""
    head = bytearray(HEAD_BYTES)
    flags = (F_SIM if simulated else 0) | (F_CUT if cut else 0)
    if map_id is not None:
        flags |= F_MAP
        struct.pack_into("<I", head, 24, map_id)
    if route_id is not None:
        flags |= F_ROUTE
        struct.pack_into("<I", head, 28, route_id)
    if pose is not None:
        flags |= F_POSE
        struct.pack_into("<iiHhhH", head, 32, pose["x"], pose["y"], pose["heading"], pose["speed"], pose["yaw"], pose["age"])
    if turn is not None:
        flags |= F_TURN
        struct.pack_into("<I", head, 48, turn[1])
        head[64] = turn[0]
    if remaining is not None:
        flags |= F_REMAIN
        struct.pack_into("<IIH", head, 52, remaining[0], remaining[1], 0)
        struct.pack_into("<H", head, 62, remaining[2])
    if arrival is not None:
        flags |= F_ARRIVAL
        struct.pack_into("<H", head, 60, arrival)
    if street is not None:
        raw = street.encode("utf-8")
        flags |= F_STREET
        head[66] = len(raw)
        head[68:68 + len(raw)] = raw[:STREET_MAX]
    if limit is not None:
        flags |= F_LIMIT
        head[65] = limit
    secs: List[Tuple[int, int, bytes, int]] = []
    if path is not None:
        secs.append((SEC_PATH, len(path[1]), b"".join(struct.pack("<hh", x, y) for x, y in path[1]), path[0]))
    if objects is not None:
        secs.append((SEC_OBJECTS, len(objects[1]),
                     b"".join(struct.pack("<BBhhHBBBB", c, 0, x, y, h, ln, w, ht, 0) for c, x, y, h, ln, w, ht in objects[1]),
                     objects[0]))
    secs += list(extra)
    secs.sort(key=lambda s: s[0])
    head[0:4] = MAGIC
    head[4] = VERSION
    head[5] = len(secs)
    struct.pack_into("<HQQ", head, 6, flags, seq, mono_ns)
    out = bytes(head) + b"".join(struct.pack("<BBHHH", t, c, len(b), a, 0) + b for t, c, b, a in secs)
    reasons = drop_reasons(out)
    if reasons:
        raise QmError("the request breaks rule " + reasons[0], reasons[0])
    return out


# --- the display of a result ------------------------------------------------------------------------------------------

FORMAT = "clqm-vectors\t1"
FIELDS = ("ok flags nsections seq mono_ns map_id route_id x y heading speed yaw pose_age turn_dist remain_dm remain_s arrival"
          " remain_age turn limit street_hex | has_path path_age path | has_objects obj_age objects")


def _fields(q: Qm) -> List[str]:
    path = ",".join("%d:%d" % p for p in q.path) or "-"
    objs = ",".join("%d:%d:%d:%d:%d:%d:%d" % (o.cls, o.x, o.y, o.heading, o.length, o.width, o.height) for o in q.objects) or "-"
    return ["%04x" % q.flags, "%d" % q.nsections, "%016x" % q.seq, "%016x" % q.mono_ns, "%08x" % q.map_id, "%08x" % q.route_id,
            *("%d" % v for v in (q.x, q.y, q.heading, q.speed, q.yaw, q.pose_age, q.turn_dist, q.remain_dm, q.remain_s,
                                 q.arrival, q.remain_age, q.turn, q.limit)),
            q.street.hex() or "-", "%d" % q.has_path, "%d" % q.path_age, path, "%d" % q.has_objects, "%d" % q.obj_age, objs]


def result_line_of(q: Qm) -> str:
    return "\t".join(["ok"] + _fields(q))


def result_line(buf: bytes) -> str:
    """What the vector file and the C driver say about these bytes."""
    reasons = drop_reasons(buf)
    if reasons:
        return "drop\t%d" % DROP_CODES[reasons[0]]
    return result_line_of(decode(buf))


# --- the step model ---------------------------------------------------------------------------------------------------

class Step:
    """cl_qm.h's step, written again: the last accepted datagram, parts of it aged out by the caller's clock."""

    def __init__(self) -> None:
        self.pack_id = 0
        self.now = 0
        self.last: Optional[Qm] = None
        self.last_ms = 0
        self.last_seq = 0
        self.rejected_ms: Optional[int] = None
        self.accepted = 0
        self.restarts = 0
        self.drops = [0] * (DROP_ORDER + 1)
        self.view = Qm()
        self.qm_fresh = False
        self.map_ok = False

    def set_pack(self, map_id: int) -> None:
        self.pack_id = map_id
        self._view()

    def _advance(self, now: int) -> int:
        self.now = max(now, self.now)
        self._view()
        return self.now

    def _view(self) -> None:
        self.qm_fresh = self.map_ok = False
        if self.last is None:
            self.view = Qm()
            return
        v = replace(self.last, path=list(self.last.path), objects=list(self.last.objects))
        since = self.now - self.last_ms
        if v.flags & F_POSE and since < FRESH_MS and v.pose_age + since <= FRESH_MS:
            self.qm_fresh = True
            self.map_ok = bool(v.flags & F_MAP and self.pack_id != 0 and v.map_id == self.pack_id)
        else:
            v.flags &= ~(F_POSE | F_MAP | F_ROUTE | F_TURN | F_STREET | F_LIMIT)
            v.map_id = v.route_id = v.x = v.y = v.heading = v.speed = v.car = v.yaw = v.pose_age = v.turn_dist = 0
            v.turn = v.limit = 0
            v.street = b""
        if v.flags & F_REMAIN and v.remain_age + since > REMAIN_MS:
            v.flags &= ~(F_REMAIN | F_ARRIVAL)
            v.remain_dm = v.remain_s = v.arrival = v.remain_age = 0
        if v.has_path and v.path_age + since > LIST_MS:
            v.has_path, v.path_age, v.path = False, 0, []
        if v.has_objects and v.obj_age + since > LIST_MS:
            v.has_objects, v.obj_age, v.objects = False, 0, []
        self.view = v

    def _reject(self, now: int, rule: int) -> int:
        self.drops[rule] += 1
        self.rejected_ms = now
        return rule

    def step(self, now: int, buf: bytes) -> int:
        now = self._advance(now)
        reasons = drop_reasons(buf)
        if reasons:
            return self._reject(now, DROP_CODES[reasons[0]])
        q = decode(buf)
        if self.last is not None and q.seq <= self.last_seq:
            if now - self.last_ms < RESTART_MS:
                return self._reject(now, DROP_ORDER)
            self.restarts += 1
        self.last, self.last_ms, self.last_seq = q, now, q.seq
        self.accepted += 1
        self._view()
        return 0

    def tick(self, now: int) -> None:
        self._advance(now)

    def since_accepted(self) -> int:
        return self.now - self.last_ms if self.last is not None else (1 << 64) - 1

    def since_rejected(self) -> int:
        return self.now - self.rejected_ms if self.rejected_ms is not None else (1 << 64) - 1

    def snapshot(self) -> str:
        """The line the C driver prints after each call (tests/test_sdv_cluster_qm.py)."""
        head = [self.qm_fresh, self.map_ok, self.accepted, self.restarts, *self.drops]
        return " ".join("%d" % int(x) for x in head + [self.since_accepted(), self.since_rejected()]) + " " + result_line_of(self.view)


# --- the play file ----------------------------------------------------------------------------------------------------

HOLD_MAX_MS = 3_600_000
TICK_MS = 50
PLAY_KEYS = ("hold_ms", "silent", "sim", "cut", "map", "route", "pose", "turn", "street", "limit", "remaining", "arrival", "path",
             "objects")


@dataclass
class PlayState:
    hold_ms: int
    silent: bool
    args: Dict[str, Any]


def parse_play(text: str) -> List[PlayState]:
    """A play file's states; QmError names the first wrong line."""
    states: List[PlayState] = []
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        try:
            d = json.loads(line)
        except ValueError as e:
            raise QmError("line %d: not JSON: %s" % (n, e)) from None
        if not isinstance(d, dict) or set(d) - set(PLAY_KEYS):
            raise QmError("line %d: not an object of known keys" % n)
        hold = d.get("hold_ms")
        if not isinstance(hold, int) or isinstance(hold, bool) or not 1 <= hold <= HOLD_MAX_MS or hold % TICK_MS:
            raise QmError("line %d: hold_ms is a multiple of %d in 1..%d" % (n, TICK_MS, HOLD_MAX_MS))
        silent = d.get("silent", False)
        if silent is not False and silent is not True:
            raise QmError("line %d: silent is true or false" % n)
        if silent and set(d) - {"hold_ms", "silent"}:
            raise QmError("line %d: a silent line carries nothing else" % n)
        args: Dict[str, Any] = {}
        for key, name in (("sim", "simulated"), ("cut", "cut")):
            if key in d:
                if d[key] is not True and d[key] is not False:
                    raise QmError("line %d: %s is true or false" % (n, key))
                args[name] = d[key]
        for key, name in (("map", "map_id"), ("route", "route_id"), ("limit", "limit"), ("arrival", "arrival"),
                          ("street", "street")):
            if key in d:
                args[name] = d[key]
        try:
            if "pose" in d:
                args["pose"] = {k: int(d["pose"][k]) for k in ("x", "y", "heading", "speed", "yaw", "age")}
            if "turn" in d:
                args["turn"] = (int(d["turn"][0]), int(d["turn"][1]))
            if "remaining" in d:
                args["remaining"] = tuple(int(v) for v in d["remaining"])
            if "path" in d:
                args["path"] = (int(d["path"][0]), [(int(p[0]), int(p[1])) for p in d["path"][1]])
            if "objects" in d:
                args["objects"] = (int(d["objects"][0]), [tuple(int(v) for v in o) for o in d["objects"][1]])
        except (KeyError, IndexError, TypeError, ValueError) as e:
            raise QmError("line %d: a part is malformed: %r" % (n, e)) from None
        states.append(PlayState(hold, bool(silent), args))
    if not states:
        raise QmError("the play file has no state")
    return states


def play_datagrams(states: Sequence[PlayState]) -> List[Tuple[int, bytes]]:
    """(send time in ms from the start, datagram) for each tick of each state with one: a state is sent at its start and every
    TICK_MS after it while below its hold. The seq counts them from 1 and the sender's clock is the send time in ns. QmError
    when a state's datagram breaks a rule."""
    out: List[Tuple[int, bytes]] = []
    t = 0
    for i, s in enumerate(states):
        if not s.silent:
            for k in range(0, s.hold_ms, TICK_MS):
                try:
                    out.append((t + k, encode(len(out) + 1, (t + k) * 1_000_000, **s.args)))
                except (QmError, AttributeError, TypeError, KeyError, ValueError, struct.error) as e:
                    raise QmError("state %d: %s" % (i + 1, e)) from None
        t += s.hold_ms
    return out


def play(path: str, to: str, port: int = PORT, scale: float = 1.0) -> int:
    """Send the file's datagrams to to:port, each at its time times scale. Loopback IPv4 only."""
    import ipaddress

    addr = ipaddress.ip_address(to)
    if addr.version != 4 or not addr.is_loopback:
        raise QmError("play sends to an IPv4 loopback address only")
    with open(path, encoding="utf-8") as f:
        dgs = play_datagrams(parse_play(f.read()))
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect((str(addr), port))
        start = time.monotonic()
        for t, dg in dgs:
            wait = start + t * scale / 1000.0 - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            sock.send(dg)
    finally:
        sock.close()
    return len(dgs)


# --- the vectors ------------------------------------------------------------------------------------------------------

POSE = dict(x=123456, y=-654321, heading=9000, speed=-250, yaw=-1500, age=40)
PATH = [(0, 0), (200, 5), (400, 20), (600, 45), (800, 80)]
OBJS = [(1, 1500, -300, 18000, 45, 18, 15), (4, 2500, 250, 100, 22, 8, 14), (2, -3000, 0, 35999, 120, 25, 33)]


def full_datagram(seq: int = 7, **over: Any) -> bytes:
    """A datagram with every head field and both lists present, as the tests and the vectors start from."""
    kw: Dict[str, Any] = dict(simulated=True, cut=True, map_id=0x51D0A001, route_id=0x0BADCAFE, pose=POSE, turn=(2, 1850),
                              remaining=(123450, 4500, 60), arrival=1020, street="Müller-Straße", limit=50,
                              path=(30, PATH), objects=(30, OBJS))
    kw.update(over)
    return encode(seq, 1_234_567_890, **kw)


def _patched(buf: bytes, *edits: Tuple[int, bytes]) -> bytes:
    b = bytearray(buf)
    for off, data in edits:
        b[off:off + len(data)] = data
    return bytes(b)


def vector_records() -> List[Tuple[str, bytes]]:
    """The vector set, in file order: honest datagrams, each present bit alone, the ranges' edges, the lists, one of each
    malformed kind and the order cases. Each malformed record is checked to break the rules it is there for and no other."""
    recs: List[Tuple[str, bytes]] = []

    def add(name: str, data: bytes, rules: Optional[List[str]] = None) -> None:
        got = drop_reasons(data)
        if got != (rules or []):
            raise QmError("vector %s breaks %r, not %r" % (name, got, rules or []))
        recs.append((name, data))

    base = full_datagram()
    pose = POSE
    add("full", base)
    add("empty", encode(1))
    add("seq-max", encode((1 << 64) - 1, (1 << 64) - 1))
    add("pose-only", encode(2, pose=pose))
    add("map-only", encode(3, map_id=1))
    add("map-route", encode(4, map_id=0xFFFFFFFF, route_id=0xFFFFFFFF))
    add("turn", encode(5, map_id=1, route_id=2, turn=(1, 0)))
    add("remaining", encode(6, map_id=1, route_id=2, remaining=(0xFFFFFFFF, 0xFFFFFFFF, 0xFFFF)))
    add("arrival", encode(7, map_id=1, route_id=2, remaining=(1, 1, 0), arrival=0))
    add("street", encode(8, map_id=1, route_id=2, turn=(3, 5), street="A"))
    add("limit", encode(9, map_id=1, pose=pose, limit=1))
    add("sim-only", encode(10, simulated=True))
    add("cut-only", encode(11, cut=True))
    add("turn-left", encode(12, map_id=1, route_id=2, turn=(1, 99)))
    add("turn-right", encode(13, map_id=1, route_id=2, turn=(2, 99)))
    add("turn-uturn", encode(14, map_id=1, route_id=2, turn=(3, 99)))
    add("turn-arrive", encode(15, map_id=1, route_id=2, turn=(4, 0)))
    add("limit-250", encode(16, map_id=1, pose=pose, limit=250))
    add("arrival-1439", encode(17, map_id=1, route_id=2, remaining=(1, 1, 0), arrival=1439))
    add("heading-35999", encode(18, pose=dict(pose, heading=35999)))
    add("heading-0", encode(19, pose=dict(pose, heading=0)))
    for name, x, y in (("xy-max", XY_ABS_MAX, XY_ABS_MAX), ("xy-min", -XY_ABS_MAX, -XY_ABS_MAX)):
        add(name, encode(20, pose=dict(pose, x=x, y=y)))
    add("speed-yaw-edges", encode(21, pose=dict(pose, speed=-32768, yaw=32767, age=0xFFFF)))
    add("street-40", encode(22, map_id=1, route_id=2, turn=(1, 5), street="x" * 40))
    for i, name in enumerate(("Ä", "€", "\U0001F697", "a\u00e9\u20ac\U0001F697")):
        add("street-utf8-%d" % i, encode(23 + i, map_id=1, route_id=2, turn=(1, 5), street=name))
    add("street-printable-edges", encode(27, map_id=1, route_id=2, turn=(1, 5), street=" ~"))
    add("path-2", encode(28, pose=pose, path=(0, PATH[:2])))
    add("path-60", encode(29, pose=pose, path=(0xFFFF, [(i * 200 - 6000, 32767 - i) for i in range(60)])))
    add("path-extremes", encode(30, pose=pose, path=(5, [(-32768, 32767), (32767, -32768)])))
    add("objects-0", encode(31, pose=pose, objects=(7, [])))
    add("objects-32", encode(32, pose=pose, objects=(0, [(i % 6, 100 * i - 1500, -i, 1000 * i, 1 + i, 255 - i, 1) for i in range(32)])))
    add("objects-extremes", encode(33, pose=pose, objects=(9, [(0, -32768, 32767, 35999, 255, 255, 255), (5, 32767, -32768, 0, 1, 1, 1)])))
    add("objects-class-6", encode(34, pose=pose, objects=(9, [(6, 1, 2, 3, 4, 5, 6)])))
    add("objects-class-255", encode(35, pose=pose, objects=(9, [(255, 1, 2, 3, 4, 5, 6)])))
    for c in range(6):
        add("objects-class-%d" % c, encode(36 + c, pose=pose, objects=(9, [(c, 10, 20, 30, 4, 5, 6)])))
    add("path-and-objects", encode(42, pose=pose, path=(1, PATH), objects=(2, OBJS)))
    unk = (3, 2, bytes(range(8)), 11)
    add("unknown-alone", encode(43, pose=pose, extra=[unk]))
    add("unknown-after-objects", encode(44, pose=pose, objects=(2, OBJS), extra=[unk]))
    add("unknown-after-both", encode(45, pose=pose, path=(1, PATH), objects=(2, OBJS), extra=[unk]))
    add("unknown-type-255-empty", encode(46, pose=pose, extra=[(255, 0, b"", 0)]))
    add("unknown-two", encode(47, pose=pose, extra=[(3, 1, b"\x01\x02\x03\x04", 0), (200, 255, bytes(40), 9)]))
    add("unknown-empty", encode(48, pose=pose, extra=[(7, 0, b"", 0)]))
    add("length-1200", encode(49, pose=pose, extra=[(9, 0, bytes(1200 - 128 - 8), 0)]))
    add("length-128", encode(50))
    add("sections-8", encode(51, pose=pose, path=(0, PATH), objects=(0, OBJS),
                             extra=[(t, 0, b"", 0) for t in (3, 4, 5, 6, 7, 8)]))
    # one of each malformed kind
    bare = encode(1)
    for n in (0, 1, 127):
        add("length-%d" % n, base[:n], ["length"])
    for n in (1201, 1202, 1500, 4000):
        add("length-%d" % n, base + bytes(n - len(base)), ["length"])
    for i in range(4):
        add("magic-byte-%d" % i, _patched(base, (i, bytes([base[i] ^ 0x20]))), ["magic"])
    for ver in (0, 2, 255):
        add("version-%d" % ver, _patched(base, (4, bytes([ver]))), ["version"])
    for bit in range(10, 16):
        add("flags-b%d" % bit, _patched(base, (6, (_u16(base, 6) | 1 << bit).to_bytes(2, "little"))), ["flags-reserved"])
    for i in RESERVED_BYTES:
        add("reserved-byte-%d" % i, _patched(base, (i, b"\x01")), ["reserved-nonzero"])
    for off, n, _bit in ABSENT_SPANS:
        for i in range(off, off + n):
            add("absent-byte-%d" % i, _patched(bare, (i, b"\x01")), ["absent-nonzero"])
    # the rules between fields: a bit present with the bit it needs cleared (and that field's bytes zero)
    def lacking(data: bytes, bit: int, *spans: Tuple[int, int]) -> bytes:
        return _patched(data, (6, (_u16(data, 6) & ~bit).to_bytes(2, "little")), *((o, bytes(n)) for o, n in spans))

    kw: Dict[str, Any] = dict(map_id=1, route_id=2)
    add("field-rule-route-no-map", lacking(encode(1, **kw), F_MAP, (24, 4)), ["field-rule"])
    add("field-rule-turn-no-route", lacking(encode(1, turn=(1, 5), **kw), F_ROUTE, (28, 4)), ["field-rule"])
    add("field-rule-remaining-no-route", lacking(encode(1, remaining=(1, 1, 0), **kw), F_ROUTE, (28, 4)), ["field-rule"])
    add("field-rule-arrival-no-remaining", lacking(encode(1, remaining=(1, 1, 0), arrival=5, **kw), F_REMAIN, (52, 8), (62, 2)),
        ["field-rule"])
    add("field-rule-street-no-turn", lacking(encode(1, turn=(1, 5), street="a", **kw), F_TURN, (48, 4), (64, 1)), ["field-rule"])
    add("field-rule-limit-no-map-no-pose", _patched(bare, (6, F_LIMIT.to_bytes(2, "little")), (65, b"\x01")), ["field-rule"])
    add("field-rule-turn-no-map", _patched(encode(1, map_id=1, route_id=2, turn=(1, 5)), (6, (F_ROUTE | F_TURN).to_bytes(2, "little")),
                                          (24, bytes(4))), ["field-rule"])
    add("field-rule-limit-no-pose", _patched(encode(1, map_id=1, pose=pose, limit=7), (6, (F_MAP | F_LIMIT).to_bytes(2, "little")),
                                            (32, bytes(16))), ["field-rule"])
    add("field-rule-limit-no-map", _patched(encode(1, map_id=1, pose=pose, limit=7), (6, (F_POSE | F_LIMIT).to_bytes(2, "little")),
                                           (24, bytes(4))), ["field-rule"])
    one = encode(1, pose=pose, path=(0, PATH))
    add("field-rule-sections-no-pose", _patched(one, (6, b"\x00\x00"), (32, bytes(16))), ["field-rule"])
    # the head values' ranges
    mapped = encode(1, map_id=9, route_id=9, pose=pose)
    add("range-map-id-0", _patched(mapped, (24, bytes(4))), ["head-range"])
    add("range-route-id-0", _patched(mapped, (28, bytes(4))), ["head-range"])
    for name, off, val in (("x-over", 32, XY_ABS_MAX + 1), ("x-under", 32, -XY_ABS_MAX - 1), ("y-over", 36, XY_ABS_MAX + 1),
                           ("y-under", 36, -XY_ABS_MAX - 1), ("x-int-min", 32, -(1 << 31)), ("y-int-max", 36, (1 << 31) - 1)):
        add("range-" + name, _patched(mapped, (off, struct.pack("<i", val))), ["head-range"])
    for v in (36000, 0xFFFF):
        add("range-heading-%d" % v, _patched(mapped, (40, struct.pack("<H", v))), ["head-range"])
    rem = encode(1, map_id=1, route_id=2, remaining=(1, 1, 0), arrival=5)
    for v in (1440, 0xFFFF):
        add("range-arrival-%d" % v, _patched(rem, (60, struct.pack("<H", v))), ["head-range"])
    tr = encode(1, map_id=1, route_id=2, turn=(1, 1))
    for v in (0, 5, 255):
        add("range-turn-%d" % v, _patched(tr, (64, bytes([v]))), ["head-range"])
    lim = encode(1, map_id=1, pose=pose, limit=1)
    for v in (0, 251, 255):
        add("range-limit-%d" % v, _patched(lim, (65, bytes([v]))), ["head-range"])
    # the street name
    st = encode(1, map_id=1, route_id=2, turn=(1, 5), street="Abc")
    for n in (0, 41, 255):
        add("street-length-%d" % n, _patched(st, (66, bytes([n]))), ["street"])
    for name, bad in (("invalid-byte", b"\xff"), ("lone-continuation", b"\x80"), ("overlong", b"\xc0\xaf"),
                      ("surrogate", b"\xed\xa0\x80"), ("above-10ffff", b"\xf4\x90\x80\x80"), ("cut-character", b"\xe2\x82"),
                      ("cut-4-byte", b"\xf0\x9f\x9a"), ("truncated-2-byte", b"\xc3")):
        add("street-utf8-" + name, _patched(st, (66, bytes([len(bad)])), (68, bad + bytes(40 - len(bad)))), ["street"])
    for b in (0x01, 0x1F, 0x7F):
        add("street-control-%02x" % b, _patched(st, (69, bytes([b]))), ["street"])
    add("street-after-end", _patched(st, (71, b"x")), ["street"])
    add("street-after-end-last", _patched(st, (107, b"x")), ["street"])
    add("seq-zero", _patched(base, (8, bytes(8))), ["seq-zero"])
    # the sections
    nine = _patched(encode(1, pose=pose, extra=[(t, 0, b"", 0) for t in range(3, 11)]) + struct.pack("<BBHHH", 11, 0, 0, 0, 0), (5, b"\x09"))
    add("sections-9", nine, ["sections-count"])
    add("sections-9-header-missing", _patched(base, (5, b"\x09")), ["sections-count", "section-bounds"])
    add("sections-255", _patched(base, (5, b"\xff")), ["sections-count", "section-bounds"])
    add("bounds-header-cut", _patched(one[:128 + 7], (5, b"\x01")), ["section-bounds"])
    add("bounds-header-missing", _patched(encode(1, pose=pose), (5, b"\x01")), ["section-bounds"])
    add("bounds-second-header-missing", _patched(one, (5, b"\x02")), ["section-bounds"])
    add("bounds-body-past-end", one[:-1], ["section-bounds"])
    add("bounds-body-length-not-4", _patched(one, (130, struct.pack("<H", 18))), ["section-bounds", "section-count"])
    add("bounds-body-length-huge", _patched(one, (130, struct.pack("<H", 0xFFFC))), ["section-bounds", "section-count"])
    unk3 = encode(1, pose=pose, extra=[(3, 0, bytes(8), 0)])
    add("bounds-unknown-length-6", _patched(unk3, (130, struct.pack("<H", 6))), ["section-bounds"])
    add("bounds-unknown-past-end", unk3[:-1], ["section-bounds"])
    both = encode(1, pose=pose, path=(0, PATH), objects=(0, OBJS))      # path header at 128, objects header at 156
    add("types-equal", _patched(both, (156, b"\x01")), ["section-types", "section-count"])
    add("types-descending", _patched(encode(1, pose=pose, extra=[(5, 0, b"", 0), (7, 0, b"", 0)]), (128, b"\x07"), (136, b"\x05")),
        ["section-types"])
    add("types-zero", _patched(unk3, (128, b"\x00")), ["section-types"])
    for off in (6, 7):
        add("section-reserved-byte-%d" % (off - 6), _patched(one, (128 + off, b"\x01")), ["section-reserved"])
    add("section-reserved-unknown", _patched(unk3, (134, b"\x01")), ["section-reserved"])
    for n in (0, 1, 61, 255):
        add("path-count-%d" % n, _patched(one, (129, bytes([n]))), ["section-count"])
    add("path-count-1-honest-length", _patched(one[:-16], (129, b"\x01"), (130, struct.pack("<H", 4))), ["section-count"])
    p61 = encode(1, pose=pose, path=(0, [(i, i) for i in range(60)]))
    add("path-count-61-honest-length", _patched(p61 + bytes(4), (129, b"\x3d"), (130, struct.pack("<H", 244))), ["section-count"])
    obj = encode(1, pose=pose, objects=(0, OBJS))                         # header at 128, objects from 136
    add("objects-count-33-honest-length", _patched(encode(1, pose=pose, objects=(0, [(1, 1, 1, 1, 1, 1, 1)] * 32)) + bytes(12),
                                                    (129, b"\x21"), (130, struct.pack("<H", 12 * 33))), ["section-count"])
    add("objects-count-less-than-length", _patched(obj, (129, b"\x02")), ["section-count"])
    add("objects-count-more-than-length", _patched(obj, (129, b"\x04")), ["section-count"])
    add("objects-length-not-12k", _patched(obj + bytes(4), (130, struct.pack("<H", 12 * 3 + 4))), ["section-count"])
    for off in (1, 11):
        add("object-reserved-byte-%d" % off, _patched(obj, (136 + off, b"\x01")), ["object"])
    add("object-reserved-last-object", _patched(obj, (136 + 24 + 11, b"\x01")), ["object"])
    add("object-heading-36000", _patched(obj, (136 + 6, struct.pack("<H", 36000))), ["object"])
    add("object-heading-ffff-last", _patched(obj, (136 + 24 + 6, struct.pack("<H", 0xFFFF))), ["object"])
    for k, name in ((8, "length"), (9, "width"), (10, "height")):
        add("object-size-0-" + name, _patched(obj, (136 + k, b"\x00")), ["object"])
    add("trailing-1", base + b"\x00", ["trailing"])
    add("trailing-4", base + bytes(4), ["trailing"])
    add("trailing-no-sections", encode(1, pose=pose) + b"\x00", ["trailing"])
    add("trailing-head-only", bare + b"\x01", ["trailing"])
    # the order of the rules where two apply
    mapd = encode(1, map_id=5, route_id=6, pose=pose, turn=(1, 5), street="Abc", limit=5)
    hi = bytes([base[7] | 0x04])
    add("order-magic-version", _patched(base, (0, b"X"), (4, b"\x02")), ["magic", "version"])
    add("order-version-flags", _patched(base, (4, b"\x02"), (7, hi)), ["version", "flags-reserved"])
    add("order-flags-reserved", _patched(base, (7, hi), (67, b"\x01")), ["flags-reserved", "reserved-nonzero"])
    add("order-reserved-absent", _patched(bare, (67, b"\x01"), (24, b"\x01")), ["reserved-nonzero", "absent-nonzero"])
    add("order-absent-field", _patched(encode(1, **kw), (24, b"\x01"), (6, F_ROUTE.to_bytes(2, "little"))), ["absent-nonzero", "field-rule"])
    add("order-field-range", _patched(bare, (6, F_ROUTE.to_bytes(2, "little")), (28, bytes(4))), ["field-rule", "head-range"])
    add("order-range-street", _patched(mapd, (24, bytes(4)), (66, b"\x00")), ["head-range", "street"])
    add("order-street-seq", _patched(mapd, (66, b"\x00"), (8, bytes(8))), ["street", "seq-zero"])
    add("order-seq-sections", _patched(nine, (8, bytes(8))), ["seq-zero", "sections-count"])
    add("order-sections-bounds", _patched(base, (5, b"\x09")), ["sections-count", "section-bounds"])
    add("order-bounds-types", _patched(both, (156, b"\x01"), (158, struct.pack("<H", 0xFFFC))),
        ["section-bounds", "section-types", "section-count"])
    add("order-types-reserved", _patched(unk3, (128, b"\x00"), (134, b"\x01")), ["section-types", "section-reserved"])
    add("order-reserved-count", _patched(one, (129, b"\x01"), (134, b"\x01"), (130, struct.pack("<H", 20))),
        ["section-reserved", "section-count"])
    add("order-count-object", _patched(both, (129, b"\x01"), (164 + 1, b"\x01")), ["section-count", "object"])
    add("order-object-trailing", _patched(obj, (137, b"\x01")) + b"\x00", ["object", "trailing"])
    return recs


def _text(recs: Sequence[Tuple[str, bytes]]) -> str:
    names = [n for n, _d in recs]
    if len(set(names)) != len(names):
        raise QmError("two vectors share a name")
    lines = [FORMAT, "codes\t" + ",".join("%d=%s" % (c, n) for n, c in DROP_CODES.items()), "fields\t" + FIELDS,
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
    if len(args) >= 4 and args[0] == "play" and args[2] == "--to":
        port, scale = PORT, 1.0
        rest = args[4:]
        try:
            while rest:
                if rest[0] == "--port" and len(rest) > 1:
                    port = int(rest[1])
                elif rest[0] == "--scale" and len(rest) > 1:
                    scale = float(rest[1])
                else:
                    raise ValueError(rest[0])
                rest = rest[2:]
            n = play(args[1], args[3], port, scale)
        except (QmError, ValueError, OSError) as e:
            sys.stderr.write("clqm play: %s\n" % e)
            return 2
        print("sent %d datagrams" % n)
        return 0
    sys.stderr.write("usage: clqm.py vectors OUT | check FILE | play FILE --to 127.0.0.1 [--port N] [--scale X]\n")
    return 2


if __name__ == "__main__":
    sys.exit(main())
