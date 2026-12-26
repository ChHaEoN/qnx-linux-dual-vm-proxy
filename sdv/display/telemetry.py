"""The Display's telemetry input: the checks of one record and every field's age.

One writer puts a JSON record into telemetry.json through a temporary file and an atomic rename. `Telemetry.ingest`
checks the bytes it finds there and `Telemetry.snapshot` says what the pages may show. Standard library only.

Two forms are read. v1 is the prototype's record: `timestamp` (Unix seconds, the sample time of every value in it),
`speed_kmh`, `battery_pct`, `steering_deg`, `orin_c` and `mode` (free text). v2 (`schema_version` 2) adds `seq`,
`source`, `gear`, `steering_target_deg`, `estop`, a sample time per field (`sampled_at`), a source label per field
(`origin`), the hazard lights (`hazard`) and the boards' last-seen times (`heartbeat`); in v2 `mode` is "manual",
"autonomous" or "takeover" (the driver is asked to take over now), and in both
forms `speed_kmh` is the magnitude, reverse being `gear` "R". schema/telemetry-v2.schema.json states the same table.

The ages. A field's sample time is the writer's wall clock; at acceptance its age is the reader's wall clock minus
that time, and from then on the age grows by the reader's monotonic clock, so a wall-clock step on either side
never makes a value look newer. A value whose age reaches `MAX_AGE_S` is cleared, but for a takeover (README.md, The
driving mode): it stays, and is named under `stale` too, until a newer mode comes. `mode_of` is the rule that makes the
mode of the vehicle's two drive-state values; the Orin's egress has its port. Writer and reader share one wall
clock (the same host) or keep their skew well under `FUTURE_TOLERANCE_S`.
"""
from __future__ import annotations

import json
import math
import re
import unicodedata
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

SCHEMA_VERSION = 2
MAX_BYTES = 8192
MAX_DEPTH = 4  # nesting of objects and arrays; a record needs 2 (the record, then sampled_at, origin, heartbeat)
MAX_AGE_S = 1.5
HEARTBEAT_MAX_AGE_S = 3.0
FUTURE_TOLERANCE_S = 0.2
SEQ_MAX = 2 ** 53 - 1
TIME_MAX = 1e11  # Unix seconds; any later time is no sample of this era

# (minimum, maximum), both inclusive. speed_kmh is the magnitude: a negative speed is refused, reverse is gear "R".
NUMBERS: Dict[str, Tuple[float, float]] = {
    "speed_kmh": (0.0, 300.0),
    "battery_pct": (0.0, 100.0),
    "steering_deg": (-90.0, 90.0),
    "steering_target_deg": (-90.0, 90.0),
    "orin_c": (-40.0, 150.0),
}
ENUMS: Dict[str, Tuple[str, ...]] = {
    "mode": ("manual", "autonomous", "takeover"),
    "gear": ("P", "R", "N", "D"),
    "estop": ("engaged", "released"),
    "hazard": ("on", "off"),
}
TAKEOVER = "takeover"
V1_FIELDS = ("speed_kmh", "battery_pct", "steering_deg", "orin_c", "mode")
V2_FIELDS = ("speed_kmh", "gear", "mode", "estop", "hazard", "battery_pct", "steering_deg", "steering_target_deg", "orin_c")
BOARDS = ("orin", "pi5", "pi4", "cluster")  # who gives a sign of life: the boards, and the Pi 4's cluster
V1_MODE_MAX = 24
SOURCE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._:=/+-]{0,47}")
ORIGIN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._:=/+-]{0,63}")

# Why a whole record is refused; `ingest` returns one of these, "accepted" or "duplicate".
REFUSALS = ("too-large", "not-utf8", "too-deep", "not-json", "duplicate-key", "non-finite", "not-object", "bad-schema-version",
            "bad-timestamp", "future", "bad-seq", "bad-source", "bad-sampled-at", "bad-origin", "bad-heartbeat",
            "out-of-order", "restamped")


class _Refused(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _pairs(pairs: List[Tuple[str, Any]]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for k, v in pairs:
        if k in out:
            raise _Refused("duplicate-key")
        out[k] = v
    return out


def _constant(name: str) -> Any:
    raise _Refused("non-finite")


def _is_number(v: Any) -> bool:
    # an int of any size is finite (math.isfinite would overflow on a huge one); bool is not a number here
    return type(v) is int or (type(v) is float and math.isfinite(v))


def _is_time(v: Any) -> bool:
    return _is_number(v) and 0 <= v <= TIME_MAX


def _printable(s: str) -> bool:
    return all(unicodedata.category(c) not in ("Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp") for c in s)


def _depth(text: str) -> int:
    """The deepest nesting of objects and arrays, brackets inside strings not counted."""
    depth = peak = 0
    in_str = escaped = False
    for c in text:
        if in_str:
            if escaped:
                escaped = False
            elif c == "\\":
                escaped = True
            elif c == '"':
                in_str = False
        elif c == '"':
            in_str = True
        elif c in "[{":
            depth += 1
            peak = max(peak, depth)
        elif c in "]}":
            depth -= 1
    return peak


def parse(raw: bytes) -> Dict[str, Any]:
    """The record as a dict, or `_Refused` for bytes that are no record at all."""
    if len(raw) > MAX_BYTES:
        raise _Refused("too-large")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise _Refused("not-utf8") from None
    # checked before parsing, so the answer does not depend on the host's recursion limit (Windows and Linux Pythons
    # differ on a few thousand levels; the Orin egress's port must give the same answer)
    if _depth(text) > MAX_DEPTH:
        raise _Refused("too-deep")
    try:
        doc = json.loads(text, object_pairs_hook=_pairs, parse_constant=_constant)
    except (ValueError, RecursionError):
        raise _Refused("not-json") from None
    if not isinstance(doc, dict):
        raise _Refused("not-object")
    return doc


def check_value(name: str, value: Any, version: int) -> bool:
    """Whether one field's value may be shown: its type, finiteness, range, enum or length."""
    if name in NUMBERS:
        lo, hi = NUMBERS[name]
        return _is_number(value) and lo <= value <= hi
    if name == "mode" and version == 1:
        return isinstance(value, str) and 0 < len(value) <= V1_MODE_MAX and _printable(value) and value.strip() != ""
    if name in ENUMS:
        return isinstance(value, str) and value in ENUMS[name]
    return False


Stated = Tuple[int, Optional[float]]     # a drive-state value and its time stamp


def mode_of(engagement: Optional[Stated], level: Optional[Stated], now: float,
            max_age: float = MAX_AGE_S) -> Optional[Tuple[str, float]]:
    """The mode and its sample time from Vehicle.DualVm.DriveState's Engagement (0 manual, 1 engaged, 2 ending) and
    TakeoverLevel (0 no request, 2 take over now), each None where it has no value of its own type. The rules M1 to M4 are
    README.md's (The driving mode). Times are in one unit, `max_age` in the same."""
    def fresh(v: Optional[Stated]) -> bool:
        return v is not None and v[1] is not None and 0 <= now - v[1] < max_age

    def at(v: Optional[Stated]) -> float:                      # a stamp that is missing or ahead counts as now
        return now if v is None or v[1] is None or v[1] > now else v[1]

    known = [v for v in (engagement, level) if v is not None]
    ended = (engagement is not None and level is not None and engagement[0] == 0 and engagement[1] is not None
             and engagement[1] <= now and engagement[1] > at(level))
    if (engagement is not None and engagement[0] == 2) or (level is not None and level[0] == 2 and not ended):
        return TAKEOVER, max(at(v) for v in known)             # M1
    if engagement is None or engagement[0] not in (0, 1) or not fresh(engagement):
        return None                                            # M4
    if engagement[0] == 0:
        return "manual", max(at(v) for v in known)             # M3
    asked = level is None or level[0] != 0 or not fresh(level)
    return (TAKEOVER if asked else "autonomous"), max(at(v) for v in known)     # M2


@dataclass
class _Held:
    value: Any
    sample_t: float
    age0: float
    mono0: float
    origin: Optional[str]

    def age(self, mono: float, now: Optional[float] = None) -> float:
        # the age on the monotonic clock since arrival; with the wall clock given, never less than the wall-clock age
        # either: a host's monotonic clock may stop while it is suspended, and a wall-clock step forward only makes a
        # value stale sooner, while a step back cannot make it younger
        a = self.age0 + max(0.0, mono - self.mono0)
        return a if now is None else max(a, now - self.sample_t)


class Telemetry:
    """The fields last accepted, each with its own sample time and age; one writer's records, in order."""

    def __init__(self, max_age_s: float = MAX_AGE_S, heartbeat_max_age_s: float = HEARTBEAT_MAX_AGE_S,
                 future_tolerance_s: float = FUTURE_TOLERANCE_S) -> None:
        self.max_age_s = max_age_s
        self.heartbeat_max_age_s = heartbeat_max_age_s
        self.future_tolerance_s = future_tolerance_s
        self._fields: Dict[str, _Held] = {}
        self._beats: Dict[str, _Held] = {}
        self._record_t: Optional[float] = None
        self._seq: Optional[int] = None
        self._source: Optional[str] = None
        self._version: Optional[int] = None
        self._last_content: Optional[Dict[str, Any]] = None
        self._invalid: List[str] = []
        self.counts: Dict[str, int] = {}

    def _count(self, code: str) -> str:
        self.counts[code] = self.counts.get(code, 0) + 1
        return code

    def ingest(self, raw: bytes, now: float, mono: float) -> str:
        """Check one record read at wall time `now` and monotonic time `mono`; keep what passes."""
        try:
            return self._count(self._ingest(raw, now, mono))
        except _Refused as e:
            return self._count(e.code)

    def _ingest(self, raw: bytes, now: float, mono: float) -> str:
        doc = parse(raw)
        if "schema_version" not in doc:
            version = 1
        elif type(doc["schema_version"]) is int and doc["schema_version"] == SCHEMA_VERSION:
            version = 2
        else:
            raise _Refused("bad-schema-version")
        ts: Any = doc.get("timestamp")
        if not _is_time(ts):
            raise _Refused("bad-timestamp")
        if ts > now + self.future_tolerance_s:
            raise _Refused("future")
        seq: Optional[int] = None
        source: Optional[str] = None
        sampled: Dict[str, Any] = {}
        origin: Dict[str, Any] = {}
        beats: Dict[str, Any] = {}
        if version == 2:
            seq = doc.get("seq")
            if type(seq) is not int or not 1 <= seq <= SEQ_MAX:
                raise _Refused("bad-seq")
            source = doc.get("source")
            if not isinstance(source, str) or not SOURCE_RE.fullmatch(source):
                raise _Refused("bad-source")
            for key, code in (("sampled_at", "bad-sampled-at"), ("origin", "bad-origin"), ("heartbeat", "bad-heartbeat")):
                part = doc.get(key, {})
                if not isinstance(part, dict):
                    raise _Refused(code)
            sampled, origin, beats = doc.get("sampled_at", {}), doc.get("origin", {}), doc.get("heartbeat", {})
        if self._record_t is not None:
            if ts < self._record_t:
                raise _Refused("out-of-order")
            if ts == self._record_t:
                return "duplicate"
            # the last record sent again with only a new timestamp (same seq and source, same content) is no new
            # sample; a writer that restarts at a seq it used before sends new content and is accepted
            content = {k: v for k, v in doc.items() if k != "timestamp"}
            if seq is not None and seq == self._seq and source == self._source and content == self._last_content:
                raise _Refused("restamped")
        if self._version is not None and version != self._version:
            self._fields.clear()   # a v1 field (free-text mode) is never served under v2, nor the reverse
            self._beats.clear()
        self._record_t, self._seq, self._source, self._version = ts, seq, source, version
        self._last_content = {k: v for k, v in doc.items() if k != "timestamp"}
        invalid: List[str] = []
        for name in (V1_FIELDS if version == 1 else V2_FIELDS):
            if name not in doc:
                continue
            value = doc[name]
            t = sampled.get(name, ts)
            if not check_value(name, value, version) or not _is_time(t) or t > ts:
                invalid.append(name)
                continue
            label = origin.get(name)
            label = label if isinstance(label, str) and ORIGIN_RE.fullmatch(label) else None
            self._keep(self._fields, name, value, t, label, now, mono)
        for board, t in beats.items():
            if board not in BOARDS:
                if "heartbeat.?" not in invalid:
                    invalid.append("heartbeat.?")   # an unknown board, named once and never echoed
                continue
            if not _is_time(t) or t > now + self.future_tolerance_s:
                invalid.append("heartbeat." + board)
                continue
            self._keep(self._beats, board, True, t, None, now, mono)
        self._invalid = invalid
        return "accepted"

    @staticmethod
    def _keep(store: Dict[str, _Held], name: str, value: Any, t: float, label: Optional[str], now: float,
              mono: float) -> None:
        held = store.get(name)
        if held is not None and (t < held.sample_t or (t == held.sample_t and (value != TAKEOVER or held.value == TAKEOVER))):
            return  # the same sample again, or an older one: nothing is refreshed; of two modes at one time a takeover holds
        store[name] = _Held(value, t, max(0.0, now - t), mono, label)

    def snapshot(self, mono: float, now: Optional[float] = None) -> Tuple[int, Dict[str, Any]]:
        """(200, the fresh fields) or (503, why nothing may be shown). The service passes `now`, its wall clock (Held.age)."""
        values: Dict[str, Any] = {}
        ages: Dict[str, int] = {}
        origins: Dict[str, str] = {}
        stale: List[str] = []
        newest: Optional[float] = None
        for name in V2_FIELDS:
            held = self._fields.get(name)
            if held is None:
                continue
            age = held.age(mono, now)
            if age >= self.max_age_s:
                stale.append(name)
                if self._version == 1 or held.value != TAKEOVER:
                    continue                                   # a takeover stands until a newer mode ends it
            values[name] = held.value
            ages[name] = math.ceil(age * 1000)
            if held.origin is not None:
                origins[name] = held.origin
            newest = held.sample_t if newest is None else max(newest, held.sample_t)
        if not values:
            return 503, {"schema_version": SCHEMA_VERSION, "error": "no-fresh-data", "stale": stale}
        beats: Dict[str, str] = {}
        beat_ages: Dict[str, int] = {}
        for board in BOARDS:
            held = self._beats.get(board)
            if held is None:
                continue
            age = held.age(mono, now)
            beats[board] = "ok" if age < self.heartbeat_max_age_s else "late"
            if beats[board] == "ok":
                beat_ages[board] = math.ceil(age * 1000)
        out: Dict[str, Any] = {"schema_version": SCHEMA_VERSION, "input_version": self._version, "timestamp": newest}
        if self._seq is not None:
            out["seq"] = self._seq
        if self._source is not None:
            out["source"] = self._source
        out.update(values)
        out["age_ms"] = ages
        out["origin"] = origins
        out["heartbeat"] = beats
        out["heartbeat_age_ms"] = beat_ages
        out["stale"] = stale
        out["invalid"] = list(self._invalid)
        return 200, out
