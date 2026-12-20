"""cllink.py -- the cluster link: the QCS1 state record, its refusal rules and the link rules, the reference (sdv/cluster).

qnx-cluster-guest, a program for a QNX guest, runs the cluster's feed step and publishes the resulting cl_state
(cl_state.h) once per frame period; the QNX host reads it and draws it. This module is the reference for the record and
the rules the host applies; its C twin is cl_link.c, held to this module by tests/test_sdv_cluster_link.py through
tests/fixtures/cluster/qcs1-vectors.txt.

    bytes    field
    0..3     magic, ASCII QCS1
    4        version, 1
    5        mode: 0 NO DATA, 1 live (cl_state.h's CL_MODE_*)
    6        present bits: b0..b5 = CL_SLOT_*; b6, b7 zero
    7        fresh bits, as byte 6
    8..15    u64 seq: in the UDP form from 1 at each guest start; in the shmem form the lock's counter
    16..23   u64 the guest's CLOCK_MONOTONIC in ms at publish, for logs, never compared with the host's clock
    24..43   i32 speed_kmh10, ctl_kmh10, ax_cms2, steer_d10, needle_kmh10
    44       i8 gear
    45       u8 hazard, 0 or 1
    46..71   zero

Little-endian, 72 bytes: not the feed's 48 and not a monitor frame's 64. `encode` writes the state it is given as it is
(it refuses only what a field cannot hold); the host's check refuses.

THE REFUSAL RULES, checked in this order (REFUSE_CODES; cl_link.h's CL_LINK_BAD_* carry the same numbers): a length
other than 72; a wrong magic; a wrong version; a mode other than 0 or 1; b6 or b7 set in the present or the fresh byte;
a non-zero byte in 46..71; a value outside its cl_state.h display range (speed_kmh10 0..SPEED_KMH10_MAX, ctl_kmh10
0..CTL_KMH10_MAX, ax_cms2 within +-AX_CMS2_ABS_MAX, steer_d10 within +-STEER_D10_ABS_MAX); a needle outside
0..SPEED_KMH10_MAX; a hazard byte other than 0 or 1. The gear has no display range: every int8 is accepted.
`refuse_reasons` names every rule a record breaks, in that order (a wrong length alone: nothing else is read), and the
host counts the first. A refused record is counted and changes nothing else.

THE LINK RULES (LinkRx; cl_link.c's cl_link_rx_*). Each call takes the caller's now_ms, on any clock that does not go
backward; a call with an earlier now_ms than one before is taken at the latest seen.
  - The stale rule: the host draws the last accepted record's state while less than LINK_STALE_MS has passed since it
    was accepted, and the zeroed cl_state (NO DATA, nothing present) from then on and before any: never the last
    values. Only an accepted record refreshes it.
  - The UDP form: a record whose seq is not above the last accepted one's is refused (order), unless LINK_RESTART_MS or
    more passed since the last accepted record, with nothing accepted between: that is a guest restart, accepted and
    counted in restarts.
  - The shmem form: the region holds a u64 lock counter at offset 0 (native byte order, little-endian on both hosts)
    and the record at offset SHM_RECORD. The guest, its sole writer, makes the counter odd, writes the record (seq = the
    even value to come), then makes it even. The host reads the counter, copies the record, reads the counter again,
    and takes the copy only if the two are equal, even and different from the last taken (busy, torn, same). The
    first such counter a receiver just set up meets is marked taken and not drawn (same): only a publish made while
    the host watches is drawn, so a record left by a guest that died before the host started is never drawn, at the
    cost of one publish period at the host's start. A copy taken is then checked, so a refused record is judged once,
    and refused (seq) when its seq is not the counter it was read under: a counter reset or zeroed with the old record
    left in place. A writer that starts on an odd counter (one that died mid-write) continues from the next even
    value; a writer restart that resets the counter is accepted from its first publish whose counter differs from the
    last taken (when that is the very value last taken, from the next).

THE VECTORS. `python3 -B cllink.py vectors OUT` writes the vector file (`vectors_text`); `python3 -B cllink.py check
FILE` compares one with it (exit 0 current, 1 stale). ASCII, LF, fields separated by one tab: `cllink-vectors 1`, then
`codes` and `fields`; then `encode N` and N lines `NAME FIELDS HEX` (FIELDS as `parse_encode_fields` reads them, HEX the
record `encode` writes); `records N` and N lines `NAME HEX RESULT` (RESULT is `result_line`'s text); `scenarios N` and N
lines `NAME FORM EVENTS RESULTS` (`run_scenario`: the form, udp or shm, the events, per event CODE/MODE/SPEED/VIEW,
then the counters).

Standard library only; nothing here imports another sdv package. Its numbers are sdv/cluster's design values; it holds
test inputs, no result.
"""
from __future__ import annotations

import struct
import sys
from dataclasses import dataclass, replace
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

MAGIC = b"QCS1"
VERSION = 1
LINK_BYTES = 72
SHM_RECORD = 8                  # the record's offset in the shmem region, after the u64 lock counter
SHM_BYTES = SHM_RECORD + LINK_BYTES
PORT = 7192                     # design value: the UDP form's port on the host
LINK_STALE_MS = 500             # design value: no new valid record this long and the host draws NO DATA
LINK_RESTART_MS = 1000          # design value: a gap with nothing accepted after which a lower seq is a guest restart
SPEED_KMH10_MAX = 3000          # cl_state.h's display ranges
CTL_KMH10_MAX = 3000
AX_CMS2_ABS_MAX = 2000
STEER_D10_ABS_MAX = 900
MODE_NO_DATA = 0
MODE_LIVE = 1
SLOT_COUNT = 6

O_MAGIC, O_VERSION, O_MODE, O_PRESENT, O_FRESH, O_SEQ, O_MONO = 0, 4, 5, 6, 7, 8, 16
O_SPEED, O_CTL, O_AX, O_STEER, O_NEEDLE, O_GEAR, O_HAZARD, O_RESERVED = 24, 28, 32, 36, 40, 44, 45, 46
HALF = 36                       # the writer's test hook comes after this many bytes of the record

# The refusal rules in the order they are checked, with cl_link.h's numbers (0 is CL_LINK_OK), then the link's own.
REFUSE_CODES: Dict[str, int] = {
    "length": 1,
    "magic": 2,
    "version": 3,
    "mode": 4,
    "bits-reserved": 5,
    "reserved-nonzero": 6,
    "range": 7,
    "needle": 8,
    "hazard": 9,
}
LINK_CODES: Dict[str, int] = {"order": 10, "busy": 11, "torn": 12, "same": 13, "seq": 14}
CODES: Dict[str, int] = dict(REFUSE_CODES, **LINK_CODES)
CODE_COUNT = 15
OK = 0

# magic, version, mode, present, fresh, seq, mono_ms, speed, ctl, ax, steer, needle, gear, hazard, zero.
_REC = struct.Struct("<4sBBBBQQiiiiibB26x")
assert _REC.size == LINK_BYTES
_COUNTER = struct.Struct("<Q")

U64_MAX = (1 << 64) - 1
FORMAT = "cllink-vectors\t1"
FIELDS = ("encode: present fresh mode speed_kmh10 ctl_kmh10 ax_cms2 steer_d10 needle_kmh10 gear hazard seq mono_ms"
          " | records: ok present fresh speed_kmh10 ctl_kmh10 ax_cms2 steer_d10 gear hazard needle_kmh10 mode seq mono_ms"
          " | scenarios: CODE/MODE/SPEED/VIEW per event, then | accepted restarts CODE:COUNT")


class LinkError(ValueError):
    """Values a field cannot hold (encode), or a scenario or vector set that is not what it says."""


class LinkRefused(ValueError):
    """A record the host refuses: `reason` the first rule it breaks, `code` that rule's number, `reasons` every one."""

    def __init__(self, reasons: Sequence[str]) -> None:
        self.reasons = list(reasons)
        self.reason = self.reasons[0]
        self.code = REFUSE_CODES[self.reason]
        super().__init__("cluster link record refused: " + ", ".join(self.reasons))


@dataclass(frozen=True)
class State:
    """cl_state.h's cl_state: per slot (b0 first) present and fresh as 0 or 1, the values, the needle and the mode."""
    present: Tuple[int, ...]
    fresh: Tuple[int, ...]
    speed_kmh10: int
    ctl_kmh10: int
    ax_cms2: int
    steer_d10: int
    gear: int
    hazard: int
    needle_kmh10: int
    mode: int


ZERO_STATE = State(present=(0,) * SLOT_COUNT, fresh=(0,) * SLOT_COUNT, speed_kmh10=0, ctl_kmh10=0, ax_cms2=0, steer_d10=0,
                   gear=0, hazard=0, needle_kmh10=0, mode=MODE_NO_DATA)


@dataclass(frozen=True)
class Rec:
    """One record: the state, the seq and the guest's ms."""
    state: State
    seq: int
    mono_ms: int


# --- the record -------------------------------------------------------------------------------------------------------

def _check_int(name: str, x: Any, lo: int, hi: int) -> int:
    if isinstance(x, bool) or not isinstance(x, int):
        raise LinkError("%s must be an int, not %r" % (name, x))
    if not lo <= x <= hi:
        raise LinkError("%s %d outside %d..%d" % (name, x, lo, hi))
    return x


def _bits(name: str, flags: Any) -> int:
    if not isinstance(flags, tuple) or len(flags) != SLOT_COUNT:
        raise LinkError("%s must be a tuple of %d flags, not %r" % (name, SLOT_COUNT, flags))
    out = 0
    for s, f in enumerate(flags):
        out |= _check_int("%s[%d]" % (name, s), f, 0, 1) << s
    return out


def encode(rec: Rec) -> bytes:
    """The record for rec, each value written as it is (the check, not the encoder, refuses a value out of range)."""
    st = rec.state
    i32 = (-(1 << 31), (1 << 31) - 1)
    return _REC.pack(MAGIC, VERSION, _check_int("mode", st.mode, 0, 255), _bits("present", st.present),
                     _bits("fresh", st.fresh), _check_int("seq", rec.seq, 0, U64_MAX),
                     _check_int("mono_ms", rec.mono_ms, 0, U64_MAX), _check_int("speed_kmh10", st.speed_kmh10, *i32),
                     _check_int("ctl_kmh10", st.ctl_kmh10, *i32), _check_int("ax_cms2", st.ax_cms2, *i32),
                     _check_int("steer_d10", st.steer_d10, *i32), _check_int("needle_kmh10", st.needle_kmh10, *i32),
                     _check_int("gear", st.gear, -128, 127), _check_int("hazard", st.hazard, 0, 255))


def refuse_reasons(buf: bytes) -> List[str]:
    """Every refusal rule these bytes break, in the order they are checked (an empty list: the record is accepted)."""
    if not isinstance(buf, (bytes, bytearray, memoryview)):
        raise TypeError("a record is bytes, not %r" % type(buf).__name__)
    b = bytes(buf)
    if len(b) != LINK_BYTES:
        return ["length"]
    out: List[str] = []
    if b[O_MAGIC:O_MAGIC + 4] != MAGIC:
        out.append("magic")
    if b[O_VERSION] != VERSION:
        out.append("version")
    if b[O_MODE] > MODE_LIVE:
        out.append("mode")
    if b[O_PRESENT] & 0xC0 or b[O_FRESH] & 0xC0:
        out.append("bits-reserved")
    if any(b[O_RESERVED:LINK_BYTES]):
        out.append("reserved-nonzero")
    speed, ctl, ax, steer, needle = struct.unpack_from("<5i", b, O_SPEED)
    in_range = (0 <= speed <= SPEED_KMH10_MAX,
                0 <= ctl <= CTL_KMH10_MAX,
                -AX_CMS2_ABS_MAX <= ax <= AX_CMS2_ABS_MAX,
                -STEER_D10_ABS_MAX <= steer <= STEER_D10_ABS_MAX)
    if not all(in_range):
        out.append("range")
    if not 0 <= needle <= SPEED_KMH10_MAX:
        out.append("needle")
    if b[O_HAZARD] > 1:
        out.append("hazard")
    return out


def decode(buf: bytes) -> Rec:
    """The record, or LinkRefused naming the rules it breaks."""
    reasons = refuse_reasons(buf)
    if reasons:
        raise LinkRefused(reasons)
    _m, _v, mode, present, fresh, seq, mono, speed, ctl, ax, steer, needle, gear, hazard = _REC.unpack(bytes(buf))
    st = State(present=tuple((present >> s) & 1 for s in range(SLOT_COUNT)),
               fresh=tuple((fresh >> s) & 1 for s in range(SLOT_COUNT)), speed_kmh10=speed, ctl_kmh10=ctl, ax_cms2=ax,
               steer_d10=steer, gear=gear, hazard=hazard, needle_kmh10=needle, mode=mode)
    return Rec(state=st, seq=seq, mono_ms=mono)


def _flags(v: Tuple[int, ...]) -> str:
    return "".join("1" if x else "0" for x in v)


def result_line(buf: bytes) -> str:
    """What the vector file and the C driver say about these bytes (module docstring, THE VECTORS)."""
    reasons = refuse_reasons(buf)
    if reasons:
        return "refuse\t%d" % REFUSE_CODES[reasons[0]]
    r = decode(buf)
    s = r.state
    return "\t".join(["ok", _flags(s.present), _flags(s.fresh)] +
                     ["%d" % x for x in (s.speed_kmh10, s.ctl_kmh10, s.ax_cms2, s.steer_d10, s.gear, s.hazard,
                                         s.needle_kmh10, s.mode, r.seq, r.mono_ms)])


# --- the shmem writer -------------------------------------------------------------------------------------------------

def shm_publish(region: bytearray, state: State, mono_ms: int, mid: Optional[Callable[[bytearray], None]] = None) -> None:
    """Publish state into region (SHM_BYTES) as its sole writer: the counter odd, the record (seq = the even value to
    come), the counter even. mid, a test hook, runs after the record's first HALF bytes."""
    even = ((_COUNTER.unpack_from(region, 0)[0] | 1) + 1) & U64_MAX
    data = encode(Rec(state=state, seq=even, mono_ms=mono_ms))
    _COUNTER.pack_into(region, 0, (even - 1) & U64_MAX)
    region[SHM_RECORD:SHM_RECORD + HALF] = data[:HALF]
    if mid is not None:
        mid(region)
    region[SHM_RECORD + HALF:SHM_BYTES] = data[HALF:]
    _COUNTER.pack_into(region, 0, even)


# --- the host's link rules --------------------------------------------------------------------------------------------

class LinkRx:
    """The host's side of the link (module docstring, THE LINK RULES). The caller reads state, accepted, restarts and
    counts (by CODES; counts[OK] stays 0) and writes none of them."""

    def __init__(self) -> None:
        self.state = ZERO_STATE
        self.accepted = 0
        self.restarts = 0
        self.counts = [0] * CODE_COUNT
        self.now_ms = 0
        self.last_ms = 0
        self.last_counter = 0
        self.have_last = False
        self.have_counter = False
        self.held = Rec(state=ZERO_STATE, seq=0, mono_ms=0)

    def _advance(self, now_ms: int) -> None:
        if now_ms > self.now_ms:
            self.now_ms = now_ms

    def _view(self) -> None:
        if self.have_last and self.now_ms - self.last_ms < LINK_STALE_MS:
            self.state = self.held.state
        else:
            self.state = ZERO_STATE

    def _count(self, code: int) -> int:
        self.counts[code] += 1
        self._view()
        return code

    def _accept(self, rec: Rec) -> int:
        self.held = rec
        self.have_last = True
        self.last_ms = self.now_ms
        self.accepted += 1
        self._view()
        return OK

    def tick(self, now_ms: int) -> None:
        """Bring the state to now_ms with no record."""
        self._advance(now_ms)
        self._view()

    def udp(self, now_ms: int, buf: bytes) -> int:
        """Take one datagram of the UDP form: OK, or the code counted."""
        self._advance(now_ms)
        reasons = refuse_reasons(buf)
        if reasons:
            return self._count(REFUSE_CODES[reasons[0]])
        rec = decode(buf)
        if self.have_last and rec.seq <= self.held.seq:
            if self.now_ms - self.last_ms < LINK_RESTART_MS:
                return self._count(CODES["order"])
            self.restarts += 1
        return self._accept(rec)

    def shm(self, now_ms: int, region: bytearray, hook: Optional[Callable[[bytearray], None]] = None) -> int:
        """Read the shmem region once: OK, or the code counted. hook, a test hook, runs between the copy of the record
        and the second read of the counter."""
        self._advance(now_ms)
        c1 = _COUNTER.unpack_from(region, 0)[0]
        if c1 & 1:
            return self._count(CODES["busy"])
        copy = bytes(region[SHM_RECORD:SHM_BYTES])
        if hook is not None:
            hook(region)
        c2 = _COUNTER.unpack_from(region, 0)[0]
        if c1 != c2:
            return self._count(CODES["torn"])
        if not self.have_counter:               # a receiver just set up: the counter it finds is seen, not drawn
            self.have_counter = True
            self.last_counter = c1
            return self._count(CODES["same"])
        if c1 == self.last_counter:
            return self._count(CODES["same"])
        self.last_counter = c1
        reasons = refuse_reasons(copy)
        if reasons:
            return self._count(REFUSE_CODES[reasons[0]])
        rec = decode(copy)
        if rec.seq != c1:
            return self._count(CODES["seq"])
        return self._accept(rec)


# --- the scenarios ----------------------------------------------------------------------------------------------------

def scenario_state(n: int) -> State:
    """The scenarios' state number n: every slot present, slot n mod 7 not fresh, each value a function of n in range
    (each product taken modulo 2^64, as the C driver's u64 arithmetic has it)."""
    def m(k: int) -> int:
        return (n * k) & U64_MAX

    return State(present=(1,) * SLOT_COUNT, fresh=tuple(0 if s == n % 7 else 1 for s in range(SLOT_COUNT)),
                 speed_kmh10=m(7) % 3001, ctl_kmh10=m(11) % 3001, ax_cms2=m(13) % 4001 - 2000,
                 steer_d10=m(17) % 1801 - 900, gear=n % 9 - 4, hazard=n % 2, needle_kmh10=m(19) % 3001, mode=MODE_LIVE)


def view_mark(form: str, rx: LinkRx) -> str:
    """What rx draws, as a whole: z the zeroed cl_state, h the whole scenario state of the record last accepted (its
    number the seq in the UDP form, mono_ms / 40 in the shmem form), ? anything else."""
    if rx.state == ZERO_STATE:
        return "z"
    n = rx.held.seq if form == "udp" else rx.held.mono_ms // 40
    return "h" if rx.state == scenario_state(n) else "?"


def counters_text(rx: LinkRx) -> str:
    """The counters: accepted, restarts, then CODE:COUNT for each code counted, in code order."""
    return " ".join(["%d" % rx.accepted, "%d" % rx.restarts] +
                    ["%d:%d" % (c, n) for c, n in enumerate(rx.counts) if n])


def run_scenario(form: str, events: str) -> str:
    """Run the events on a fresh LinkRx and return, per event, CODE/MODE/SPEED/VIEW after it (CODE "-" when the event
    reads nothing, VIEW view_mark's letter), then " | " and counters_text. Events are T:OP or T:OP:ARG, T the event's
    now_ms. Both forms: k a tick. UDP: u:SEQ sends
    scenario_state(SEQ) with that seq and mono_ms SEQ x 40 (modulo 2^64), x:SEQ the same with mode byte 2,
    v:SEQ:MONO the same as u with mono_ms MONO (the order is by seq, never by mono_ms). Shmem, on a zeroed region:
    w publishes the next scenario_state(n) (n counts the publishes, mono_ms n x 40), z the next with mode byte 2, r reads,
    t reads while its hook publishes the next, m publishes the next with a read from its mid hook (CODE is that read's),
    y publishes the next and then sets the record's byte 71 to 1 (refused as reserved; the next w writes it back to 0),
    R resets the counter to 0 (a writer restart), O sets it to 5 (a writer that died mid-write),
    E raises it by 2 with no record written."""
    if form not in ("udp", "shm"):
        raise LinkError("form %r is udp or shm" % (form,))
    rx = LinkRx()
    region = bytearray(SHM_BYTES)
    pub = [0]
    out: List[str] = []

    def publish(refused: bool = False, mid: Optional[Callable[[bytearray], None]] = None) -> None:
        pub[0] += 1
        st = scenario_state(pub[0])
        shm_publish(region, replace(st, mode=2) if refused else st, pub[0] * 40, mid=mid)

    for tok in events.split():
        parts = tok.split(":")
        now, op = int(parts[0]), parts[1]
        code: Optional[int] = None
        if op == "k" and len(parts) == 2:
            rx.tick(now)
        elif form == "udp" and op in ("u", "x") and len(parts) == 3:
            seq = int(parts[2])
            st = scenario_state(seq)
            code = rx.udp(now, encode(Rec(state=replace(st, mode=2) if op == "x" else st, seq=seq,
                                          mono_ms=(seq * 40) & U64_MAX)))
        elif form == "udp" and op == "v" and len(parts) == 4:
            seq = int(parts[2])
            code = rx.udp(now, encode(Rec(state=scenario_state(seq), seq=seq, mono_ms=int(parts[3]))))
        elif form == "shm" and op in ("w", "z") and len(parts) == 2:
            publish(refused=op == "z")
        elif form == "shm" and op == "y" and len(parts) == 2:
            publish()
            region[SHM_BYTES - 1] = 1
        elif form == "shm" and op == "R" and len(parts) == 2:
            _COUNTER.pack_into(region, 0, 0)
        elif form == "shm" and op == "O" and len(parts) == 2:
            _COUNTER.pack_into(region, 0, 5)
        elif form == "shm" and op == "E" and len(parts) == 2:
            _COUNTER.pack_into(region, 0, (_COUNTER.unpack_from(region, 0)[0] + 2) & U64_MAX)
        elif form == "shm" and op == "r" and len(parts) == 2:
            code = rx.shm(now, region)
        elif form == "shm" and op == "t" and len(parts) == 2:
            code = rx.shm(now, region, hook=lambda _r: publish())
        elif form == "shm" and op == "m" and len(parts) == 2:
            mid_code: List[int] = []

            def mid_read(r: bytearray, at: int = now, got: List[int] = mid_code) -> None:
                got.append(rx.shm(at, r))

            publish(mid=mid_read)
            code = mid_code[0]
        else:
            raise LinkError("event %r is not one of the %s form's" % (tok, form))
        out.append("%s/%d/%d/%s" % ("-" if code is None else "%d" % code, rx.state.mode, rx.state.speed_kmh10,
                                    view_mark(form, rx)))
    return " ".join(out) + " | " + counters_text(rx)


# The scenarios in the vector file: the stale, order, restart and refusal rules of the UDP form and the sequence lock
# (most shmem ones read once before the first publish, as a host started before its guest does).
SCENARIOS: Tuple[Tuple[str, str, str], ...] = (
    ("udp-stale-edges", "udp", "0:u:1 499:k 500:k"),
    ("udp-stale-after-refresh", "udp", "0:u:1 300:u:2 799:k 800:k"),
    ("udp-order", "udp", "0:u:5 10:u:5 20:u:4 30:u:6"),
    ("udp-restart-edges", "udp", "0:u:5 999:u:3 1000:u:3"),
    ("udp-restart-equal-seq", "udp", "0:u:5 1000:u:5"),
    ("udp-restart-counts-from-last-accepted", "udp", "0:u:5 600:u:2 1000:u:2"),
    ("udp-refused-refreshes-nothing", "udp", "0:u:1 400:x:2 600:k"),
    ("udp-refused-moves-no-order", "udp", "0:u:1 10:x:9 20:u:2"),
    ("udp-first-record-any-seq", "udp", "0:u:0"),
    ("udp-earlier-now-is-the-latest", "udp", "100:u:1 50:k 599:k 600:k"),
    ("udp-earlier-now-after-stale", "udp", "0:u:1 600:k 100:k"),
    ("udp-restart-then-order", "udp", "0:u:9 1000:u:2 1010:u:2 1020:u:3 1519:k 1520:k"),
    ("udp-refused-only", "udp", "0:x:1 10:x:2 20:k"),
    ("udp-seq-max-then-restart", "udp", "0:u:18446744073709551615 10:u:1 1010:u:1"),
    ("shm-zero-region", "shm", "0:r 10:r"),
    ("shm-take-same-torn-busy", "shm", "0:r 5:w 10:r 20:r 30:t 40:r 50:m 60:r 559:k 560:k"),
    ("shm-same-goes-stale", "shm", "0:r 0:w 0:r 100:r 499:r 500:r"),
    ("shm-refused-taken-once", "shm", "0:r 5:w 10:r 20:z 30:r 40:r 509:k 510:k"),
    ("shm-writer-restart", "shm", "0:r 1:w 5:w 10:r 20:R 30:w 40:r"),
    ("shm-writer-restart-to-the-last-taken", "shm", "0:r 5:w 10:r 20:R 30:w 40:r 50:w 60:r"),
    ("shm-writer-died-mid-write", "shm", "0:r 5:w 10:r 20:O 30:r 40:w 50:r"),
    ("shm-skipped-publishes", "shm", "0:r 1:w 2:w 3:w 4:r 5:w 6:r"),
    ("shm-torn-twice", "shm", "0:r 5:w 10:t 20:t 30:r 40:r"),
    ("shm-busy-first", "shm", "0:m 10:r"),
    ("shm-started-after-the-writer-died", "shm", "0:w 3600000:r 3600010:r 3600500:k"),
    ("shm-started-on-a-live-writer", "shm", "0:w 10:r 20:w 30:r"),
    ("shm-counter-reset-old-record", "shm", "0:r 10:w 20:r 400:R 410:r 519:k 520:k 530:w 540:r"),
    ("udp-three-in-order", "udp", "0:u:1 10:u:2 20:u:3"),
    ("udp-stale-then-new", "udp", "0:u:1 600:k 700:u:2"),
    ("shm-two-reads-two-writes", "shm", "0:r 5:w 10:r 20:w 30:r"),
    ("shm-last-byte-refused-then-rewritten", "shm", "0:r 5:y 10:r 20:w 30:r"),
    ("udp-order-by-seq-not-mono", "udp", "0:v:5:1000 10:v:6:0 20:v:4:2000"),
    ("shm-counter-raised-old-record", "shm", "0:r 10:w 20:r 30:E 40:r"),
)


# --- the vectors ------------------------------------------------------------------------------------------------------

def encode_fields(rec: Rec) -> str:
    """A record's inputs as the encode section writes them (and the C driver reads them)."""
    s = rec.state
    return " ".join([_flags(s.present), _flags(s.fresh)] +
                    ["%d" % x for x in (s.mode, s.speed_kmh10, s.ctl_kmh10, s.ax_cms2, s.steer_d10, s.needle_kmh10,
                                        s.gear, s.hazard, rec.seq, rec.mono_ms)])


def parse_encode_fields(text: str) -> Rec:
    """The inverse of encode_fields."""
    w = text.split(" ")
    if len(w) != 12 or any(len(f) != SLOT_COUNT or set(f) - {"0", "1"} for f in w[:2]):
        raise LinkError("encode fields %r" % (text,))
    n = [int(x) for x in w[2:]]
    st = State(present=tuple(int(c) for c in w[0]), fresh=tuple(int(c) for c in w[1]), mode=n[0], speed_kmh10=n[1],
               ctl_kmh10=n[2], ax_cms2=n[3], steer_d10=n[4], needle_kmh10=n[5], gear=n[6], hazard=n[7])
    return Rec(state=st, seq=n[8], mono_ms=n[9])


RANGE_FIELDS = (("speed", "speed_kmh10", 0, SPEED_KMH10_MAX), ("ctl", "ctl_kmh10", 0, CTL_KMH10_MAX),
                ("ax", "ax_cms2", -AX_CMS2_ABS_MAX, AX_CMS2_ABS_MAX),
                ("steer", "steer_d10", -STEER_D10_ABS_MAX, STEER_D10_ABS_MAX),
                ("needle", "needle_kmh10", 0, SPEED_KMH10_MAX))


def vector_records() -> List[Tuple[str, Optional[Rec], bytes]]:
    """The vector set, in file order: encodes of states (in range and out of it), then one record per refusal rule and
    edge as a byte patch on an encoded one, and the order cases. Each record is checked to break the rules its name
    says, and only those."""
    recs: List[Tuple[str, Optional[Rec], bytes]] = []
    full = State(present=(1,) * 6, fresh=(1,) * 6, speed_kmh10=1234, ctl_kmh10=1300, ax_cms2=-150, steer_d10=45, gear=3,
                 hazard=1, needle_kmh10=1200, mode=MODE_LIVE)

    def add(name: str, rec: Optional[Rec], data: bytes, want: Sequence[str]) -> None:
        got = refuse_reasons(data)
        if got != list(want):
            raise LinkError("vector %s breaks %r, not %r" % (name, got, list(want)))
        recs.append((name, rec, bytes(data)))

    def enc(name: str, st: State, want: Sequence[str] = (), seq: Optional[int] = None, mono: Optional[int] = None) -> None:
        n = len(recs) + 1
        r = Rec(state=st, seq=n if seq is None else seq, mono_ms=n * 40 if mono is None else mono)
        add(name, r, encode(r), want)

    def patched(name: str, data: bytes, want: Sequence[str], *edits: Tuple[int, bytes]) -> None:
        b = bytearray(data)
        for off, val in edits:
            b[off:off + len(val)] = val
        add(name, None, bytes(b), want)

    # encodes of states
    enc("zero-state", ZERO_STATE, seq=0, mono=0)
    enc("live-full", full)
    enc("no-data-after-live", ZERO_STATE)
    enc("partial-slots", replace(full, present=(1, 0, 1, 0, 1, 0), fresh=(1, 0, 0, 0, 1, 0), ctl_kmh10=0, ax_cms2=0,
                                 gear=0))
    enc("seq-max", full, seq=U64_MAX, mono=U64_MAX)
    enc("seq-word-edges", full, seq=1 << 32, mono=0xFFFFFFFF)
    enc("gear-min", replace(full, gear=-128))
    enc("gear-max", replace(full, gear=127))
    enc("gear-reverse", replace(full, gear=-1))
    for m in (0, 1):
        enc("mode-%d" % m, replace(full, mode=m))
    for h in (0, 1):
        enc("hazard-%d" % h, replace(full, hazard=h))
    for field, attr, lo, hi in RANGE_FIELDS:
        why = ["needle" if field == "needle" else "range"]

        def at(v: int, a: str = attr) -> State:
            kw: Dict[str, Any] = {a: v}
            return replace(full, **kw)

        enc("bound-%s-lo" % field, at(lo))
        enc("bound-%s-hi" % field, at(hi))
        enc("beyond-%s-lo" % field, at(lo - 1), why)
        enc("beyond-%s-hi" % field, at(hi + 1), why)
        enc("int32-min-%s" % field, at(-(1 << 31)), why)
        enc("int32-max-%s" % field, at((1 << 31) - 1), why)
    enc("encode-mode-2", replace(full, mode=2), ["mode"])
    enc("encode-hazard-2", replace(full, hazard=2), ["hazard"])
    for n in range(1, 9):
        enc("scenario-state-%d" % n, scenario_state(n))
    # one record per refusal rule and edge
    base = encode(Rec(state=full, seq=99, mono_ms=3960))
    add("zero-record", None, bytes(LINK_BYTES), ["magic", "version"])
    for n in (0, 8, 48, 64, 71):
        patched("length-%d" % n, base[:n], ["length"])
    patched("length-73", base + b"\x00", ["length"])
    patched("length-80", base + bytes(8), ["length"])
    for i in range(4):
        patched("magic-byte-%d" % i, base, ["magic"], (i, bytes([base[i] ^ 0x20])))
    patched("magic-feed", base, ["magic"], (O_MAGIC, b"QCF1"))
    patched("magic-zero", base, ["magic"], (O_MAGIC, bytes(4)))
    for v in (0, 2, 255):
        patched("version-%d" % v, base, ["version"], (O_VERSION, bytes([v])))
    for m in (2, 3, 255):
        patched("mode-%d" % m, base, ["mode"], (O_MODE, bytes([m])))
    for off, name in ((O_PRESENT, "present"), (O_FRESH, "fresh")):
        for bit in (6, 7):
            patched("%s-b%d" % (name, bit), base, ["bits-reserved"], (off, bytes([base[off] | (1 << bit)])))
        patched("%s-c0-only" % name, base, ["bits-reserved"], (off, b"\xc0"))
    for i in range(O_RESERVED, LINK_BYTES):
        patched("reserved-byte-%d" % i, base, ["reserved-nonzero"], (i, b"\x01"))
    patched("reserved-byte-71-high", base, ["reserved-nonzero"], (71, b"\x80"))
    for h in (2, 0x80, 255):
        patched("hazard-%d" % h, base, ["hazard"], (O_HAZARD, bytes([h])))
    # the order of the rules where several apply
    patched("order-magic-version", base, ["magic", "version"], (0, b"X"), (O_VERSION, b"\x02"))
    patched("order-version-mode", base, ["version", "mode"], (O_VERSION, b"\x02"), (O_MODE, b"\x02"))
    patched("order-mode-bits", base, ["mode", "bits-reserved"], (O_MODE, b"\x02"), (O_PRESENT, b"\xff"))
    patched("order-bits-reserved", base, ["bits-reserved", "reserved-nonzero"], (O_FRESH, b"\xff"), (71, b"\x01"))
    patched("order-reserved-range", base, ["reserved-nonzero", "range"], (O_RESERVED, b"\x01"),
            (O_SPEED, struct.pack("<i", -1)))
    patched("order-range-needle", base, ["range", "needle"], (O_STEER, struct.pack("<i", 901)),
            (O_NEEDLE, struct.pack("<i", -1)))
    patched("order-needle-hazard", base, ["needle", "hazard"], (O_NEEDLE, struct.pack("<i", 3001)), (O_HAZARD, b"\x02"))
    return recs


def vectors_text() -> str:
    """The vector file's text (module docstring, THE VECTORS)."""
    recs = vector_records()
    names = [n for n, _r, _d in recs]
    if len(set(names)) != len(names) or len({s[0] for s in SCENARIOS}) != len(SCENARIOS):
        raise LinkError("two vectors share a name")
    encs = [(n, r, d) for n, r, d in recs if r is not None]
    lines = [FORMAT, "codes\t" + ",".join("%d=%s" % (c, n) for n, c in CODES.items()), "fields\t" + FIELDS]
    lines += ["encode\t%d" % len(encs)] + ["%s\t%s\t%s" % (n, encode_fields(r), d.hex()) for n, r, d in encs]
    lines += ["records\t%d" % len(recs)] + ["%s\t%s\t%s" % (n, d.hex(), result_line(d)) for n, _r, d in recs]
    lines += ["scenarios\t%d" % len(SCENARIOS)]
    lines += ["%s\t%s\t%s\t%s" % (n, f, e, run_scenario(f, e)) for n, f, e in SCENARIOS]
    return "\n".join(lines) + "\n"


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) == 2 and args[0] == "vectors":
        text = vectors_text()
        with open(args[1], "w", encoding="ascii", newline="\n") as f:
            f.write(text)
        return 0
    if len(args) == 2 and args[0] == "check":
        with open(args[1], "rb") as f:
            current = f.read() == vectors_text().encode("ascii")
        print("vectors %s: %s" % ("current" if current else "STALE", args[1]))
        return 0 if current else 1
    sys.stderr.write("usage: cllink.py vectors OUT | check FILE\n")
    return 2


if __name__ == "__main__":
    sys.exit(main())
