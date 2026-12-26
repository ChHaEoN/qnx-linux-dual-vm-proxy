"""clbackup.py -- the cluster's backup source, the reference: the QCB1 datagram, its drop rules, the receiver and the
sender's rules (sdv/cluster).

Beside the feed (clfeed.py) the cluster takes a second source of the speed and the gear: sdv-cluster-backup on the Orin
(sdv/cpp/clbackup) reads them from the CAN bus and sends them as QCB1, 32 bytes over UDP to port 7193. The layout, the
receiver's rules and what each means are in cl_backup.h. This module is what cl_backup.c is held to, by
tests/test_sdv_cluster_backup.py, and what the sender's core is held to, by tests/test_sdv_clbackup_cpp.py, both
through tests/fixtures/cluster/qcb1-vectors.txt.

THE DROP RULES, in order (DROP_CODES; cl_backup.h's CL_BACKUP_DROP_* carry the same numbers): a length other than 32; a
wrong magic; a wrong version; one of b2..b7 set; a non-zero byte in 29..31; a non-zero byte in an absent slot; a non-zero
age with no slot present; seq 0. `drop_reasons` names every rule a datagram breaks (a wrong length alone: nothing else is
read), and the receiver counts the first; its own, order, is the ninth.

THE SENDER'S RULES (`Sender`). It is handed CAN frames, each with the kernel's receive time on the wall clock, and the
time it was read at on both clocks. Taken: a standard data frame SPEED_ID of 8 bytes, the speed the i16 at bytes 0..1 in
0.01 m/s; GEAR_ID of 8 bytes with bytes 1..7 zero, the gear the i8 at byte 0. Any other is malformed; one with no stamp is
not used. A taken value's time on the monotonic clock is the read's less the wait since the stamp, fixed at the read. When
the wall clock was set back since the socket was last read empty (`empty`), or the stamp is ahead of it, the wait is the
longest it can be: all the time since the socket was empty. Each datagram carries the values at most AGE_MAX_MS old then,
with the older one's age in ms, rounded up; with neither it goes out all the same, flags 0 and age 0.
A source that was held sends at once what it missed: old values in new frames. So each speed frame adds FRAME_NS, half the
car's own cycle, and the time since the last one is taken off, never below 0 nor above 2 * AHEAD_MAX_NS; over
AHEAD_MAX_NS no value goes out. That time is the difference of the two stamps, never below 0 (the wall clock was set back) and never
more than since the socket was last empty before the earlier one (it was set on).

THE VECTORS. `python3 -B clbackup.py vectors OUT` writes the file, `check FILE` compares one (exit 0 current, 1 stale).
ASCII, LF, fields separated by one tab, "-" for no bytes, hex in lowercase:
    datagram NAME HEX RESULT               RESULT as `result_line` gives it
    stream NAME, then per event
        at MS HEX RESULT-AND-STATE         the receiver takes the datagram; `Rx.line` after it
        tick MS STATE                      "-" and `Rx.line`
    sender NAME, then per event, the first an empty
        empty WALL MONO                    the CAN socket held no frame at WALL and MONO (ns)
        frame ID DATA STAMP WALL MONO WORD the frame read at WALL and MONO (ns); WORD is what became of it
        send MONO HEX                      a tick, and the datagram it sends
        counts SPEED GEAR MALFORMED UNSTAMPED

Standard library only, and clfeed.py beside it: the receiver's order rule is the feed's.
"""
import os
import struct
import sys
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:                          # loaded by its path, or under python -I
    sys.path.insert(0, _HERE)
import clfeed as cf  # noqa: E402

MAGIC = b"QCB1"
VERSION = 1
BACKUP_BYTES = 32
PORT = 7193
F_SPEED, F_GEAR, F_RESERVED = 0x01, 0x02, 0xFC
DROP_CODES = {"length": 1, "magic": 2, "version": 3, "flags-reserved": 4, "reserved-nonzero": 5, "absent-nonzero": 6,
              "age-alone": 7, "seq-zero": 8, "order": 9}
# cl_state.h's and cl_step.h's
SPEED_KMH10_MAX = 3000
STALE_MS = 500
# the sender's: sdv/vss/slice.dbc's frames, profiles.toml's age_max_ms
SPEED_ID, GEAR_ID = 0x100, 0x101
CAN_LENGTH = 8
MMS_PER_RAW = 10
AGE_MAX_MS = 250

U64_MAX = (1 << 64) - 1
I32_MIN, I32_MAX = -(1 << 31), (1 << 31) - 1
MS = 1_000_000
FRAME_NS = 10 * MS                                 # half of the speed frame's cycle
AHEAD_MAX_NS = AGE_MAX_MS * MS // 2                # the frames of AGE_MAX_MS, half a cycle each
_WIRE = struct.Struct("<4sBBHQQib3s")


class BackupError(ValueError):
    """A value no honest datagram carries."""


class BackupDrop(ValueError):
    """A datagram the rules drop: `reason` names the first rule broken, `code` its number."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason
        self.code = DROP_CODES[reason]


def _int(name: str, x: Any, lo: int, hi: int) -> int:
    if isinstance(x, bool) or not isinstance(x, int) or not lo <= x <= hi:
        raise BackupError("%s is not an int in %d..%d" % (name, lo, hi))
    return x


def speed_kmh10(v_mms: int) -> int:
    """|v| in tenths of km/h, rounded up as the feed's speed is, at most SPEED_KMH10_MAX."""
    return min((abs(v_mms) * 36 + 999) // 1000, SPEED_KMH10_MAX)


def encode(seq: int, mono_ns: int, age_ms: int = 0, v_mms: Optional[int] = None, gear: Optional[int] = None) -> bytes:
    """One honest datagram; a slot left out, or None, is absent."""
    flags = (F_SPEED if v_mms is not None else 0) | (F_GEAR if gear is not None else 0)
    _int("age_ms", age_ms, 0, 0xFFFF if flags else 0)
    return _WIRE.pack(MAGIC, VERSION, flags, age_ms, _int("seq", seq, 1, U64_MAX), _int("mono_ns", mono_ns, 0, U64_MAX),
                      0 if v_mms is None else _int("v_mms", v_mms, I32_MIN, I32_MAX),
                      0 if gear is None else _int("gear", gear, -128, 127), bytes(3))


def drop_reasons(buf: bytes) -> List[str]:
    """Every rule the datagram breaks, in the rules' order; a wrong length alone."""
    b = bytes(buf)
    if len(b) != BACKUP_BYTES:
        return ["length"]
    flags = b[5]
    broken = {
        "magic": b[0:4] != MAGIC,
        "version": b[4] != VERSION,
        "flags-reserved": bool(flags & F_RESERVED),
        "reserved-nonzero": any(b[29:32]),
        "absent-nonzero": (not flags & F_SPEED and any(b[24:28])) or (not flags & F_GEAR and b[28] != 0),
        "age-alone": not flags & (F_SPEED | F_GEAR) and any(b[6:8]),
        "seq-zero": not any(b[8:16]),
    }
    return [r for r in DROP_CODES if broken.get(r)]


@dataclass(frozen=True)
class Backup:
    """One accepted datagram, as cl_backup: an absent slot's values are 0."""
    flags: int
    age_ms: int
    seq: int
    mono_ns: int
    v_mms: int
    gear: int

    @property
    def speed_kmh10(self) -> int:
        return speed_kmh10(self.v_mms)


def decode(buf: bytes) -> Backup:
    """The datagram's fields, or BackupDrop with the first rule it breaks."""
    reasons = drop_reasons(buf)
    if reasons:
        raise BackupDrop(reasons[0])
    _magic, _version, flags, age_ms, seq, mono_ns, v_mms, gear, _zero = _WIRE.unpack(buf)
    return Backup(flags=flags, age_ms=age_ms, seq=seq, mono_ns=mono_ns, v_mms=v_mms, gear=gear)


def result_line(buf: bytes) -> str:
    """What the vector file and the C driver say about these bytes: `drop CODE`, or `ok` with the fields and the display value."""
    reasons = drop_reasons(buf)
    if reasons:
        return "drop %d" % DROP_CODES[reasons[0]]
    b = decode(buf)
    return "ok %02x %d %016x %016x %d %d %d" % (b.flags, b.age_ms, b.seq, b.mono_ns, b.v_mms, b.gear, b.speed_kmh10)


class Rx:
    """The receiver, as cl_backup_rx. The caller reads the values and the counters and writes none of them."""

    def __init__(self) -> None:
        self.speed_fresh = 0
        self.gear_fresh = 0
        self.speed_kmh10 = 0
        self.gear = 0
        self.accepted = 0
        self.restarts = 0
        self.drops = [0] * (len(DROP_CODES) + 1)
        self.now_ms = 0
        self.last: Optional[Tuple[int, Backup]] = None       # when the last datagram was accepted, and it

    def tick(self, now_ms: int) -> None:
        """Bring the values to now_ms with no datagram."""
        self.now_ms = max(self.now_ms, now_ms)
        flags = 0
        if self.last is not None:
            at, b = self.last
            if b.age_ms + (self.now_ms - at) < STALE_MS:
                flags = b.flags
                self.speed_kmh10, self.gear = b.speed_kmh10, b.gear
        self.speed_fresh, self.gear_fresh = int(bool(flags & F_SPEED)), int(bool(flags & F_GEAR))
        if not self.speed_fresh:
            self.speed_kmh10 = 0
        if not self.gear_fresh:
            self.gear = 0

    def step(self, now_ms: int, buf: bytes) -> int:
        """Take one datagram: 0, or the drop's number, counted."""
        self.tick(now_ms)
        reasons = drop_reasons(buf)
        if not reasons and self.last is not None:
            at, was = self.last
            b = decode(buf)
            what = cf.order(was.seq, was.mono_ns, self.now_ms - at, b.seq, b.mono_ns)
            if what == cf.ORDER_DROP:
                reasons = ["order"]
            self.restarts += what == cf.ORDER_RESTART
        if reasons:
            self.drops[DROP_CODES[reasons[0]]] += 1
            return DROP_CODES[reasons[0]]
        self.accepted += 1
        self.last = (self.now_ms, decode(buf))
        self.tick(self.now_ms)
        return 0

    def line(self) -> str:
        """The receiver in the vector file: the four values, accepted, restarts and the drops by number from 0."""
        return "%d %d %d %d %d %d %s" % (self.speed_fresh, self.gear_fresh, self.speed_kmh10, self.gear, self.accepted, self.restarts,
                                         ",".join(str(n) for n in self.drops))


class Sender:
    """The sender's core (the module docstring's THE SENDER'S RULES), on the caller's times in ns."""

    def __init__(self, wall: int, mono: int) -> None:
        self.empty(wall, mono)                               # just before the socket is opened
        self.seq = 0
        self.counts = {"speed": 0, "gear": 0, "malformed": 0, "unstamped": 0}
        self.held: Dict[str, Tuple[int, int]] = {}           # by "speed" and "gear": the value, its monotonic time
        self.ahead = 0                                       # how far the speed frames are ahead of twice their own pace
        self.last: Optional[Tuple[int, int]] = None          # the last speed frame's stamp, and the monotonic time it came after

    def empty(self, wall: int, mono: int) -> None:
        """The CAN socket held no frame at wall and mono: a later one came after it."""
        self.empty_at = (wall, mono)

    def frame(self, can_id: int, data: bytes, stamp: Optional[int], wall: int, mono: int) -> str:
        """Take one frame read at wall and mono, stamped by the kernel at stamp: what became of it, counted."""
        if can_id == SPEED_ID and len(data) == CAN_LENGTH:
            word, value = "speed", struct.unpack_from("<h", data)[0] * MMS_PER_RAW
        elif can_id == GEAR_ID and len(data) == CAN_LENGTH and not any(data[1:]):
            word, value = "gear", struct.unpack_from("<b", data)[0]
        else:
            word, value = "malformed", 0
        if word != "malformed":
            if stamp is None:
                word = "unstamped"
            else:
                set_back = (mono - self.empty_at[1]) - (wall - self.empty_at[0])
                unknown = stamp > wall or set_back >= MS
                self.held[word] = (value, min(self.empty_at[1], mono) if unknown else mono - (wall - stamp))
                if word == "speed":
                    passed = 0 if self.last is None else min(max(0, stamp - self.last[0]), max(0, mono - self.last[1]))
                    self.ahead = min(2 * AHEAD_MAX_NS, max(0, self.ahead - passed) + FRAME_NS)
                    self.last = (stamp, self.empty_at[1])
        self.counts[word] += 1
        return word

    def datagram(self, mono: int) -> bytes:
        """The datagram of the tick at mono."""
        self.seq += 1
        ages = {k: max(0, mono - at) for k, (_x, at) in self.held.items()}
        on = {k: self.held[k][0] for k in ages if ages[k] <= AGE_MAX_MS * MS and self.ahead <= AHEAD_MAX_NS}
        age_ms = -(-max([ages[k] for k in on], default=0) // MS)
        return encode(self.seq, mono, age_ms=age_ms, v_mms=on.get("speed"), gear=on.get("gear"))


# --- the vectors ------------------------------------------------------------------------------------------------------

def _patched(data: bytes, *edits: Tuple[int, bytes]) -> bytes:
    b = bytearray(data)
    for off, val in edits:
        b[off:off + len(val)] = val
    return bytes(b)


def datagram_vectors() -> List[Tuple[str, bytes]]:
    """Honest datagrams, the display unit's edges, each rule broken alone and the pairs that show the order. Each malformed
    one is checked to break the rules its name is for and no other."""
    recs: List[Tuple[str, bytes]] = []

    def add(name: str, data: bytes, *want: str) -> None:
        if drop_reasons(data) != list(want):
            raise BackupError("vector %s breaks %r, not %r" % (name, drop_reasons(data), list(want)))
        recs.append((name, data))

    add("empty", encode(1, 0))
    add("bytes", encode(0x0102030405060708, 0x1112131415161718, 0x4142, 0x21222324, 0x31))
    add("bytes-negative", encode(0xF1F2F3F4F5F6F7F8, 0xE1E2E3E4E5E6E7E8, 0xD1D2, -0x21222324, -0x31))
    for k, (v, g) in enumerate(((13890, 3), (-1500, -1), (0, 0))):
        add("both-%d" % k, encode(10 + k, 1, 20, v, g))
    for g in (-128, -1, 0, 1, 127):
        add("gear-%d" % g, encode(2, 1, 1, gear=g))
    for v in (0, 1, 13, 14, 124, 125, 126, 83319, 83320, 83347, 83348, 327670, 327680, I32_MAX):
        for x in sorted({v, -v}):
            add("speed-%d" % x, encode(3, 1, 1, v_mms=x))
    add("speed-%d" % I32_MIN, encode(3, 1, 1, v_mms=I32_MIN))
    for seq in (0xFFFFFFFF, 1 << 32, 1 << 63, U64_MAX):
        add("seq-%x" % seq, encode(seq, seq, 1, v_mms=1))
    for age in (0, 250, 499, 500, 0xFFFF):
        add("age-%d" % age, encode(4, 1, age, 1000, 1))
    both, bare = encode(5, 1, 40, 13890, 3), encode(5, 1)
    speed, gear = encode(5, 1, 40, v_mms=13890), encode(5, 1, 40, gear=3)
    for n in (0, 1, 31):
        add("length-%d" % n, both[:n], "length")
    for n in (33, 48, 64, 72, 96):
        add("length-%d" % n, both + bytes(n - BACKUP_BYTES), "length")
    for i in range(4):
        add("magic-byte-%d" % i, _patched(both, (i, bytes([both[i] ^ 0x20]))), "magic")
    for ver in (0, 2, 255):
        add("version-%d" % ver, _patched(both, (4, bytes([ver]))), "version")
    for bit in range(2, 8):
        add("flags-bit-%d" % bit, _patched(both, (5, bytes([3 | 1 << bit]))), "flags-reserved")
    for i in (29, 30, 31):
        add("reserved-byte-%d" % i, _patched(both, (i, b"\x01")), "reserved-nonzero")
    for i in range(24, 28):
        add("absent-speed-byte-%d" % i, _patched(gear, (i, b"\x01")), "absent-nonzero")
    add("absent-gear-byte-28", _patched(speed, (28, b"\x01")), "absent-nonzero")
    for i in (6, 7):
        add("age-alone-byte-%d" % i, _patched(bare, (i, b"\x01")), "age-alone")
    add("seq-zero", _patched(both, (8, bytes(8))), "seq-zero")
    add("order-magic-version", _patched(both, (0, b"X"), (4, b"\x02")), "magic", "version")
    add("order-version-flags", _patched(both, (4, b"\x02"), (5, b"\x07")), "version", "flags-reserved")
    add("order-flags-reserved", _patched(both, (5, b"\x07"), (29, b"\x01")), "flags-reserved", "reserved-nonzero")
    add("order-reserved-absent", _patched(gear, (29, b"\x01"), (24, b"\x01")), "reserved-nonzero", "absent-nonzero")
    add("order-absent-age", _patched(bare, (24, b"\x01"), (6, b"\x01")), "absent-nonzero", "age-alone")
    add("order-age-seq", _patched(bare, (6, b"\x01"), (8, bytes(8))), "age-alone", "seq-zero")
    return recs


Event = Tuple[int, Optional[bytes]]


def stream_vectors() -> List[Tuple[str, List[Event]]]:
    """The receiver's streams: freshness with each age, absence, drops, order, restart and the clock."""
    up = 3_600_000                                 # the sending host's clock at the receiver's 0, in ms

    def at(ms: int, seq: int, age: int = 0, v: Optional[int] = 10000, g: Optional[int] = 3, sent: Optional[int] = None,
           up: int = up) -> Event:
        """The datagram taken at ms, sent then or at `sent` on the receiver's clock."""
        return ms, encode(seq, (up + (ms if sent is None else sent)) * MS, age, v, g)

    out: List[Tuple[str, List[Event]]] = [("nothing", [(0, None), (500, None), (10000, None)])]
    for age in (0, 1, 250, 499):
        out.append(("fresh-age-%d" % age, [at(1000, 1, age)] + [(1000 + t - age, None) for t in (499, 500, 501)]))
    for age in (500, 0xFFFF):
        out.append(("stale-at-once-age-%d" % age, [at(1000, 1), at(1001, 2, age), (1002, None), at(1003, 3)]))
    out.append(("absence-at-once", [at(0, 1), at(1, 2, v=None), at(2, 3, g=None), at(3, 4, v=None, g=None), at(4, 5)]))
    bad = _patched(encode(51, (up + 400) * MS, 0, 99999, 9), (30, b"\x01"))
    out.append(("a-drop-refreshes-nothing", [at(0, 50), (400, bad), (450, b""), (499, None), (500, None), at(501, 51)]))
    out.append(("order", [at(0, 50), at(100, 50, v=20000, sent=0), at(200, 49, v=20000, sent=-100), at(300, 52, v=20000),
                          at(301, 51, v=30000, sent=100), (800, None)]))
    out.append(("a-sender-that-started-again", [at(0, 900), at(130, 1, v=20000), at(249, 2, v=20000), at(250, 3, v=20000), at(330, 4, v=20000)]))
    out.append(("one-late-of-the-earlier-run", [at(0, 900), at(260, 1, v=20000), at(300, 901, v=30000, sent=100), at(360, 2, v=20000)]))
    out.append(("a-second-sender-beside-the-first", [at(0, 900), at(130, 1, v=20000)] + [
        e for k in range(5) for e in (at(200 + 100 * k, 902 + k, v=30000), at(230 + 100 * k, 2 + k, v=20000))]))
    for name, other in (("a-host-that-started-later", 5_000), ("a-host-that-started-earlier", 7_200_000)):
        out.append((name, [e for k in range(12) for e in (at(100 * k, 20 + k), at(100 * k + 50, 30 + k, v=20000, up=other))]))
    # as far ahead as a sender counts, and one further; as far on as the other clock may be, and one further
    out.append(("the-edges", [at(0, 10), at(300, 16), at(300, 15), at(400, 17, sent=1401), at(400, 17, sent=1400)]))
    out.append(("restart-edge", [at(0, 900), at(999, 1, v=20000, up=-900), at(1000, 1, v=30000, up=-900), at(1100, 2, v=40000, up=-900)]))
    out.append(("restart-same-seq", [at(0, 900), at(999, 900, v=20000, sent=0), at(1000, 900, v=30000, sent=0)]))
    out.append(("a-gap-with-a-higher-seq-is-no-restart", [at(0, 1), at(5000, 2, v=20000)]))
    out.append(("an-earlier-now", [at(1000, 1), (0, None), at(0, 2, v=20000, sent=1100), (1499, None), (1500, None)]))
    out.append(("the-clocks-end", [at(0, 1, 400), (U64_MAX, None), at(U64_MAX, 2, 499, sent=100), (U64_MAX, None)]))
    return out


_WALL, _MONO = 1_800_000_000_000_000_000, 5_000_000_000_000


def sender_vectors() -> List[Tuple[str, List[Tuple[Any, ...]]]]:
    """The sender's cases: ("empty", wall, mono), ("frame", id, data, stamp, wall, mono) and ("send", mono), the two clocks at
    one pace but where a case sets the wall clock back."""
    def f(can_id: int, data: bytes, at_ms: int, read_ms: Optional[int] = None, stamped: bool = True) -> Tuple[Any, ...]:
        r = at_ms if read_ms is None else read_ms
        return ("frame", can_id, data, _WALL + at_ms * MS if stamped else None, _WALL + r * MS, _MONO + r * MS)

    def v(raw: int) -> bytes:
        return struct.pack("<hhhh", raw, 0x0102, -2, 0x7FFF)

    def g(n: int) -> bytes:
        return struct.pack("<b7x", n)

    def s(ms: int, ns: int = 0) -> Tuple[Any, ...]:
        return ("send", _MONO + ms * MS + ns)

    def e(ms: int, back: int = 0) -> Tuple[Any, ...]:
        return ("empty", _WALL + (ms - back) * MS, _MONO + ms * MS)

    def b(at_ms: int, read_ms: int, stamp_back: int, back: int, ns: int = 0) -> Tuple[Any, ...]:
        """A speed frame stamped with the wall clock set back by stamp_back ms, read with it set back by back ms and ns."""
        return ("frame", SPEED_ID, v(1), _WALL + (at_ms - stamp_back) * MS, _WALL + (read_ms - back) * MS - ns, _MONO + read_ms * MS)

    extended, remote = 0x80000000, 0x40000000
    cases = [
        ("no-frame", [s(0), s(100), s(200)]),
        ("both", [f(SPEED_ID, v(1389), 10), f(GEAR_ID, g(3), 30), s(100), s(200), s(260), s(261), s(280), s(281)]),
        ("signs", [f(SPEED_ID, v(-32768), 0), f(GEAR_ID, g(-128), 0), s(0), f(SPEED_ID, v(32767), 50), f(GEAR_ID, g(127), 50), s(100),
                   f(SPEED_ID, v(-2), 150), f(GEAR_ID, g(-1), 150), s(200)]),
        ("the-speeds-bytes", [f(SPEED_ID, v(0x1234), 0), s(0)]),
        ("edge", [f(SPEED_ID, v(1), 0), s(250), s(250, 1), s(251)]),
        ("rounded-up", [f(SPEED_ID, v(1), 0), s(0, 1), s(1), s(1, 1)]),
        ("queued", [f(SPEED_ID, v(1), 0, 200), s(200), s(250), s(251), f(GEAR_ID, g(1), 0, 300), s(300)]),
        ("stamp-ahead", [f(SPEED_ID, v(1), 90, 50), s(50), s(250), s(251), e(260), f(SPEED_ID, v(1), 300, 270), s(270)]),
        ("set-back-while-it-waits", [e(100), b(110, 300, 0, 50), s(300), s(350), s(351), e(400), b(410, 420, 50, 50), s(420)]),
        ("set-back-far", [e(100), b(110, 140, 0, 3_600_000), s(140), e(150, 3_600_000), b(160, 170, 3_600_000, 3_600_000), s(170)]),
        ("set-back-before-it-came", [e(100), b(150, 170, 40, 40), s(170)]),
        ("set-back-edge", [e(100), b(150, 170, 0, 0, MS - 1), s(170), b(180, 190, 0, 0, MS), s(190)]),
        ("older-of-two", [f(GEAR_ID, g(2), 0), f(SPEED_ID, v(5), 200), s(240), s(260)]),
        ("malformed", [f(SPEED_ID, v(5), 0), f(GEAR_ID, g(1), 0), f(SPEED_ID, v(9)[:7], 90), f(SPEED_ID, b"", 90), f(GEAR_ID, g(9)[:1], 90)]
         + [f(GEAR_ID, _patched(g(9), (i, b"\x01")), 90) for i in range(1, 8)]
         + [f(i, v(9), 90) for i in (0x0FF, 0x102, SPEED_ID | extended, SPEED_ID | remote, GEAR_ID | extended)] + [s(100), s(251)]),
        ("unstamped", [f(SPEED_ID, v(5), 0), f(SPEED_ID, v(9), 50, stamped=False), f(GEAR_ID, g(9), 50, stamped=False), s(100)]),
        ("a-tick-before-the-read", [f(SPEED_ID, v(1), 100), s(99)]),
        ("twelve-at-once", [f(GEAR_ID, g(3), 990)] + [f(SPEED_ID, v(9), 1000)] * 12 + [s(1000)]),
        ("thirteen-at-once", [f(GEAR_ID, g(3), 990)] + [f(SPEED_ID, v(9), 1000)] * 13 + [s(1000), e(1000)]
         + [f(SPEED_ID, v(7), t) for t in range(1020, 1041, 20)] + [s(1040), e(1040)]
         + [f(SPEED_ID, v(7), t) for t in range(1060, 1601, 20)] + [s(1600)]),
        ("thirteen-in-step-that-waited", [f(SPEED_ID, v(9), t, 350) for t in range(110, 351, 20)] + [s(350)]),
        ("thirteen-in-step-and-set-back", [e(100)] + [b(t, 350, 0, 5) for t in range(110, 331, 20)] + [b(350, 350, 5, 5), s(350)]),
        ("at-once-and-set-on", [e(1000)] + [b(1001, 1001, 0, 0)] * 10 + [e(1001)] + [b(1002, 1002, -5000, -5000)] * 10 + [s(1002)]),
    ]
    return [(name, [e(0)] + steps) for name, steps in cases]


def vectors_text() -> str:
    """The vector file's text (module docstring, THE VECTORS)."""
    out = ["clbackup-vectors\t1", "codes\t" + ",".join("%d=%s" % (c, n) for n, c in DROP_CODES.items()),
           "fields\tok flags age_ms seq mono_ns v_mms gear speed_kmh10",
           "state\tresult speed_fresh gear_fresh speed_kmh10 gear accepted restarts drops"]
    out += ["datagram\t%s\t%s\t%s" % (n, d.hex() or "-", result_line(d)) for n, d in datagram_vectors()]
    for name, events in stream_vectors():
        out.append("stream\t" + name)
        rx = Rx()
        for ms, buf in events:
            if buf is None:
                rx.tick(ms)
                out.append("tick\t%d\t- %s" % (ms, rx.line()))
            else:
                r = rx.step(ms, buf)
                out.append("at\t%d\t%s\t%d %s" % (ms, buf.hex() or "-", r, rx.line()))
    for name, steps in sender_vectors():
        out.append("sender\t" + name)
        tx = Sender(*steps[0][1:])
        for e in steps:
            if e[0] == "empty":
                tx.empty(e[1], e[2])
                out.append("empty\t%d\t%d" % (e[1], e[2]))
            elif e[0] == "send":
                out.append("send\t%d\t%s" % (e[1], tx.datagram(e[1]).hex()))
            else:
                _kind, can_id, data, stamp, wall, mono = e
                out.append("frame\t%03x\t%s\t%s\t%d\t%d\t%s" % (can_id, data.hex() or "-", "-" if stamp is None else stamp, wall, mono,
                                                               tx.frame(can_id, data, stamp, wall, mono)))
        out.append("counts\t%d\t%d\t%d\t%d" % tuple(tx.counts.values()))
    return "\n".join(out) + "\n"


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) == 2 and args[0] == "vectors":
        with open(args[1], "w", encoding="ascii", newline="\n") as f:
            f.write(vectors_text())
        return 0
    if len(args) == 2 and args[0] == "check":
        with open(args[1], "rb") as fb:
            current = fb.read() == vectors_text().encode("ascii")
        print("vectors %s: %s" % ("current" if current else "STALE", args[1]))
        return 0 if current else 1
    sys.stderr.write("usage: clbackup.py vectors OUT | check FILE\n")
    return 2


if __name__ == "__main__":
    sys.exit(main())
