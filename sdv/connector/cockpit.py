"""cockpit.py -- the twin connector's cockpit part: the cockpit keys, the report file it reads and the desired file it
writes (sdv/connector).

Standard library only. The connector ships alone in its image, so this file holds its own copy of the cockpit table
(sdv/aaos/cockpit_table.py): the twelve keys, each one's kind, its allowed codes and whether the cloud may set it. A test
holds the copy equal to the table.

THE KEYS. The cockpit agent's form: `0x%08x` for a global property, `0x%08x:0x%x` for an area of one. A value is an int code (never a
bool), a bool, or a temperature: a float from 17.5 to 32.5 in 0.5 steps, never rounded. Eight keys are settable; the
speed display units and the three rear-row temperatures are report only. Beside them the report holds `cockpit_link`,
`up` or `down`.

report.json (the agent's; read here, never written): DIRECTORY/REPORT_FILE, at most REPORT_MAX_BYTES of ASCII JSON, one
object, its keys within the twelve and cockpit_link, each value of its key's kind and allowed by the table, the link up
or down. read_report() returns Report(values, why): the object and None, or None and one of REASONS. Anything else
refuses the whole file: nothing of it is taken. A reason holds no value of what was read. The file is opened without
waiting (a FIFO in its place is refused), read once, and never raises.
  The agent sets the file's time at every poll, so a time that stands still is an agent that stopped: Watch.read() then
  gives {"cockpit_link": "down"} alone and the reason `stale`, after REPORT_MAX_AGE_S. A file that is not there, cannot
  be read or is refused takes down only an `up` the shadow shows, after the same time.

desired.json (the connector's; written here, never read): DIRECTORY/DESIRED_FILE, ASCII JSON, version 3,
    {"version": 3, "boot": "<id>", "connection": <n>, "shadow_version": <int>, "timestamp": <int>,
     "keys": {"<key>": {"desired": <value>, "desired_ts": <int>, "reported_ts": <int or null>,
                        "reported": <value or null>, "made": <int>}}}
  the connection's view of the cockpit part of `config` desired (DesiredView): replaced whole by a get's answer,
  merged key by key by a delta; `shadow_version` and `timestamp` are those of the message that last changed it (a
  delta that only repeats what the view holds, as the service repeats one after every accepted update, changes
  nothing). Only the eight settable keys, each with a value of its kind and the service's stamp of it (`desired_ts`);
  `reported_ts` is the stamp of the key's reported value in the last get's answer on this connection (kept for a key a
  delta brings later, too), or null: no reported value of the key was in that answer, or no answer was taken yet.
  `reported` is the key's reported value in that same answer, when it is of the key's kind (a whole temperature as a
  float); a value not of its kind, or none, writes both `reported` and `reported_ts` null. THE STALE RULE: while the
  connector knows the shadow's reported value of a key is behind the car (the key is due or touched, or a report that
  carried it went out since the last get's answer), encode() writes that key's two reported fields null, until the next
  get's answer taken into the view; the view itself keeps them. A
  value of its kind that the table does not allow (a code outside the configArray, a temperature off the grid) is
  written all the same: refusing it is the cockpit rule's, which clears it with a reason. A temperature that came as a
  whole number is written as a float; an enum code is held to ENUM_MAX. Nothing else of the cloud's reaches the disk.
  write_atomic() writes it temp-then-rename: a temporary name in the same directory, fsync, then a rename over the file.
  A KEY IN IT MAY HAVE BEEN WITHDRAWN SINCE: a delta names only what still differs, so a desired key the cloud cleared
  (an operator's --clear, the rule's own clear after an apply) stays in the file until the next get's answer, which
  alone removes one. So while the view holds an open wish (undecided()) the connector asks the get again,
  limits.WISH_REASK_S after the cloud last showed it; until that answer the agent can still apply a wish taken back.
  With no answer for DESIRED_MAX_AGE_S (a link that is down) the file is removed until one comes. `connection`
  counts this process's connections from 1; the connector removes the file at its start and at its stop, so a file that
  stands was written by this process, or by one that was killed, and none stands from a start until the first get's answer.

WHEN A WISH WAS MADE (`made`). The agent drops a wish that is too old. A stamp of the service cannot be compared with this
host's wall clock, which may be wrong or step, so `made` is on this host's time since its boot (CLOCK_BOOTTIME, which counts a
suspend and never steps), in ms and below 0 for a wish older than this boot. How long a message was under way, or lay unread in
a host that slept, no message says. So a get's answer counts from when its get was asked: `made` is that time less the
wish's age in the answer, one second earlier as the stamps are whole seconds. A wish can look older by the answer's whole way, never younger.
  From an answer the view keeps the difference between the two clocks (offset_ms). Nobody asked for a delta, so it takes that
  difference while its own arrival fits it within CLOCK_SLACK_MS. If not, the delta was slow or the service's clock was set back, and
  nobody here can tell which: its wish is left out of the file until the next get's answer (`unsure`: the connector asks at once).
  A message stamped ahead makes the difference smaller, so its own wishes look older; the next answer puts the difference right.
  Of all the times one wish was given, the earliest stands, the time this process first saw it included (`made`, kept over every
  connection), so no step of the service's clock makes a wish the car has seen younger.
  An answer names no get. It is taken for the oldest one unanswered: after a lost get, later answers may count from the get
  before their own, and then no earlier than the difference already kept.
  NOT KNOWN: a step back of the service's clock between the wish and the first message that shows it makes the wish look younger
  by that step, and so does a step ahead while the delta that shows it lies unread, by the shorter of the two.
`boot` is the kernel's id of this boot: the agent takes nothing from a file of another one, whose `made` is on another clock.

THE STAMPS are the shadow service's own: a get's answer carries `metadata.desired.<key>.timestamp` and
`metadata.reported.<key>.timestamp`, a delta `metadata.<key>.timestamp`. That is our reading of the service's
documentation, from memory, so a delta's stamp is also taken from `metadata.desired.<key>.timestamp`. A key with no
stamp of an int is not written.

Every size, period and file name here is a design value. Does not demonstrate: the service's metadata or delta (the
tests' fake shadow is our reading), that the agent writes what this reads (its own tests), or anyone
reading desired.json (the cockpit rule).

outcome.json (the cockpit agent's; read here, never written): DIRECTORY/OUTCOME_FILE in the report's directory,
read by the same opener as report.json, at most OUTCOME_MAX_BYTES of ASCII JSON, exactly
    {"version": 1, "keys": {"<settable key>": {"desired_ts": <int>, "outcome": <one of OUTCOMES>,
                                                       "value_sha256": <the value's mark>}}}
the mark only from an agent that writes it. read_outcome() returns Outcome(keys, why): {key: Decided} and None, or None and a reason (MISSING,
"unreadable", "too-large", "not-ascii", "not-json", "duplicate-key", "not-object", "fields", "version", "key",
"report-only", "entry-fields", "stamp", "outcome", "mark"). OUTCOMES and CLEAR_REASONS are this file's own copies of
cockpit_rule's words (the image ships alone); a test holds them equal. clears() says which view keys a config report
clears: each decided key whose decision names the view's desired stamp and, by its mark, the view's value (the service
stamps in seconds, so two wishes can share a stamp), never `would_apply`; its cockpit_last is the
reason, or null for `applied` and `same`.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import stat
from pathlib import Path
from typing import Any, Dict, List, Mapping, NamedTuple, Optional, Set, Tuple

REPORT_FILE = "report.json"
DESIRED_FILE = "desired.json"
REPORT_MAX_BYTES = 1024          # design: COCKPIT_REPORT_MAX_BYTES
ENUM_MAX = 0xFFFFFFFF            # design: the largest enum code desired.json takes (a 32-bit property value)
MIN_INTERVAL_S = 60              # design: COCKPIT_MIN_INTERVAL_S, no closer between two reports that carry cockpit keys
DESIRED_VERSION = 3                # each entry carries `reported` beside `reported_ts`, and `made`
OUTCOME_FILE = "outcome.json"
OUTCOME_MAX_BYTES = 2048          # design: eight keys, the largest stamp, the longest word and a mark each fit
OUTCOME_VERSION = 1
STAMP_MAX = 2 ** 63 - 1
DESIRED_MAX_AGE_S = 960          # design: limits.WISH_REASK_S and two of CONFIG_REASK_S, how long an open wish stands with no word of it
CLOCK_SLACK_MS = 10_000          # design: how far a message's way may stretch the difference of the two clocks before it is asked anew
MADE_KEPT = 64                   # design: the wishes whose time is kept; eight stand at a time
BOOT_ID_PATH = "/proc/sys/kernel/random/boot_id"         # the kernel's, the same in a container
DECIDED_DIGITS = 16               # design: of the value's sha256, in decided_mark; the value is one of a few, so none is met by chance
STAMP_LEAD_S = 5                 # design: whether the service can stamp a key a second or so after its message is not established
OUTCOMES: Tuple[str, ...] = ("applied", "same", "would_apply", "superseded_local", "not_allowed", "out_of_range",
                             "expired", "apply_failed", "busy_scenario", "not_standing")
CLEAR_REASONS: Tuple[str, ...] = ("superseded_local", "not_allowed", "out_of_range", "expired", "apply_failed", "busy_scenario",
                                  "not_standing")
WOULD_APPLY = "would_apply"
LINK_KEY = "cockpit_link"
LINKS = ("up", "down")
MISSING = "missing"
REASONS = (MISSING, "unreadable", "too-large", "not-ascii", "not-json", "not-object", "duplicate-key", "key", "value", "link", "stale")
REPORT_MAX_AGE_S = 15             # design: three of the agent's polls; the Display's bound (sdv/cpp/display/cockpit.hpp), held equal by a test

KINDS: Tuple[str, ...] = ("enum", "bool", "temp")
TEMP_GRID: Tuple[int, int, int] = (175, 325, 5)          # the Pi 5's: min, max and step, tenths of a degree Celsius
_T = "0x15600503"
# (key, kind, allowed codes, settable): sdv/aaos/cockpit_table.py's ENTRIES, in its order
ENTRIES: Tuple[Tuple[str, str, Tuple[int, ...], bool], ...] = (
    ("0x1140050e", "enum", (0x31, 0x30), True),
    ("0x11400600", "enum", (0x23, 0x24), True),
    ("0x11400601", "enum", (0x41, 0x42), True),
    ("0x11400602", "enum", (0x70, 0x71, 0x72), True),
    ("0x11400603", "enum", (0x60, 0x64, 0x65), True),
    ("0x11200604", "bool", (), True),
    ("0x11400605", "enum", (0x01, 0x90, 0x91), False),
    (_T + ":0x1", "temp", (), True),
    (_T + ":0x4", "temp", (), True),
    (_T + ":0x10", "temp", (), False),
    (_T + ":0x40", "temp", (), False),
    (_T + ":0x20", "temp", (), False),
)
BY_KEY: Dict[str, Tuple[str, str, Tuple[int, ...], bool]] = {e[0]: e for e in ENTRIES}
KEYS: Tuple[str, ...] = tuple(e[0] for e in ENTRIES)
SETTABLE: Tuple[str, ...] = tuple(e[0] for e in ENTRIES if e[3])


def is_key(key: Any) -> bool:
    """key is one of the twelve (not cockpit_link, which no desired state holds)."""
    return isinstance(key, str) and key in BY_KEY


def same(a: Any, b: Any) -> bool:
    """One reported value: one type and one value (a bool is never a code, a whole float never an int)."""
    return type(a) is type(b) and a == b


def known_same(key: str, known: Any, value: Any) -> bool:
    """A report file's value is the one the shadow is known to hold: same(), but a temperature by number, so a whole
    number the service may hand back (17 for 17.0) is the same temperature. Never a bool for a number."""
    if key in BY_KEY and BY_KEY[key][1] == "temp":
        return type(known) in (int, float) and type(value) in (int, float) and known == value
    return same(known, value)


def temp_on_grid(value: float) -> bool:
    if not math.isfinite(value):
        return False
    tenths = value * 10
    lo, hi, step = TEMP_GRID
    return tenths.is_integer() and lo <= tenths <= hi and (int(tenths) - lo) % step == 0


def allowed(key: str, value: Any) -> bool:
    """value is one the table lets the key hold: one of its codes (an int, never a bool), a bool, a float on the grid."""
    _key, kind, codes, _settable = BY_KEY[key]
    if kind == "enum":
        return type(value) is int and value in codes
    if kind == "bool":
        return type(value) is bool
    return type(value) is float and temp_on_grid(value)


def of_kind(key: str, value: Any) -> bool:
    """value is of the key's kind, allowed or not: an int code from 0 to ENUM_MAX, a bool, or a finite number for a
    temperature."""
    kind = BY_KEY[key][1]
    if kind == "enum":
        return type(value) is int and 0 <= value <= ENUM_MAX
    if kind == "bool":
        return type(value) is bool
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:          # an integer no float holds
        return False


# --- report.json -----------------------------------------------------------------------------------

class Report(NamedTuple):
    values: Optional[Dict[str, Any]]          # the file's object, or None
    why: Optional[str]                        # None, or one of REASONS


class _Duplicate(ValueError):
    pass


def _no_duplicates(pairs: List[Tuple[str, Any]]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise _Duplicate()
        out[key] = value
    return out


def parse_report(data: bytes) -> Report:
    """The report in `data`, the bytes of a report file, or why not."""
    if len(data) > REPORT_MAX_BYTES:
        return Report(None, "too-large")
    try:
        text = data.decode("ascii")
    except UnicodeDecodeError:
        return Report(None, "not-ascii")
    try:
        doc = json.loads(text, object_pairs_hook=_no_duplicates)
    except _Duplicate:
        return Report(None, "duplicate-key")
    except (ValueError, RecursionError):
        return Report(None, "not-json")
    if not isinstance(doc, dict):
        return Report(None, "not-object")
    for key, value in doc.items():
        if key == LINK_KEY:
            if not isinstance(value, str) or value not in LINKS:
                return Report(None, "link")
        elif not is_key(key):
            return Report(None, "key")
        elif not allowed(key, value):
            return Report(None, "value")
    return Report(doc, None)


def _read(directory: Any, name: str, cap: int) -> Tuple[Optional[bytes], Optional[str], int]:
    """DIRECTORY/name's first cap + 1 bytes, opened without waiting, a regular file only: (data, None, its
    time in ns) or (None, why, 0)."""
    path = Path(directory) / name
    try:
        fd = os.open(str(path), os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
    except (FileNotFoundError, NotADirectoryError):
        return None, MISSING, 0
    except OSError:
        return None, "unreadable", 0
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return None, "unreadable", 0
        chunks: List[bytes] = []
        size = 0
        while size <= cap:
            chunk = os.read(fd, cap + 1 - size)
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
    except OSError:
        return None, "unreadable", 0
    finally:
        os.close(fd)
    return b"".join(chunks), None, st.st_mtime_ns


def read_report(directory: Any) -> Report:
    """DIRECTORY/report.json, read once, whatever its time: Report(values, None), or Report(None, why)."""
    return _timed_report(directory)[0]


def _timed_report(directory: Any) -> Tuple[Report, int]:
    data, why, mtime_ns = _read(directory, REPORT_FILE, REPORT_MAX_BYTES)
    return (Report(None, why) if data is None else parse_report(data)), mtime_ns


class Watch:
    """The report file over the ticks, and whether the agent still writes it. Its time is compared with the wall clock at
    the first sight only; from then on a time that is another than before is the sign of life, and its age is counted on the
    monotonic clock. So a wall clock that steps, forward or back, ends and prolongs nothing, and a time ahead of the clock
    (the clock was set back after the agent's last poll) is no life until it moves.

    A file that is gone, cannot be read or is refused says nothing of the link. It takes down only an `up` that the shadow
    shows (`shown`), when no sign of life came for the bound since the first read: a host that lost its power, say, and
    started again without the agent."""

    def __init__(self) -> None:
        self._since: Optional[float] = None         # the first read, on the monotonic clock
        self._mtime_ns: Optional[int] = None
        self._life: Optional[float] = None          # when the agent last gave a sign, on the monotonic clock

    def read(self, directory: Any, wall_ms: int, monotonic: float, shown: Any = None) -> Report:
        got, mtime_ns = _timed_report(directory)
        if self._since is None:
            self._since = monotonic
        if got.why not in (MISSING, "unreadable") and mtime_ns != self._mtime_ns:
            age = wall_ms / 1000.0 - mtime_ns / 1e9
            if self._mtime_ns is not None:
                self._life = monotonic
            elif -1.0 <= age <= REPORT_MAX_AGE_S:          # 1 s: the file system's clock may be a little ahead of the read one
                self._life = monotonic - max(age, 0.0)
            self._mtime_ns = mtime_ns
        if self._life is not None and monotonic - self._life <= REPORT_MAX_AGE_S:
            return got
        if got.values is None and (shown != "up" or monotonic - self._since <= REPORT_MAX_AGE_S):
            return got
        return Report({LINK_KEY: "down"}, "stale")


def reported_view(reported: Any) -> Dict[str, Any]:
    """The cockpit part of a get's answer's `state.reported`: its cockpit keys and cockpit_link, as they stand."""
    if not isinstance(reported, dict):
        return {}
    return {k: v for k, v in reported.items() if is_key(k) or k == LINK_KEY}


# --- desired.json ----------------------------------------------------------------------------------

def _int(value: Any) -> Optional[int]:
    """A version or a stamp as the agent takes one: a whole number from 0 to STAMP_MAX."""
    return value if type(value) is int and 0 <= value <= STAMP_MAX else None


def _stamp(meta: Any, key: str, flat: bool = False) -> Optional[int]:
    """The service's stamp of `key` in a metadata section, or None."""
    if not isinstance(meta, dict):
        return None
    entry = meta.get(key) if flat else None
    if not isinstance(entry, dict):
        desired = meta.get("desired")
        entry = desired.get(key) if isinstance(desired, dict) else None
    return _int(entry.get("timestamp")) if isinstance(entry, dict) else None


class DesiredView:
    """One connection's view of the cockpit part of `config` desired, as desired.json holds it."""

    def __init__(self, connection: int, boot: str, made: Optional[Dict[Tuple[str, int, str], int]] = None) -> None:
        self.connection, self.boot = connection, boot
        self.made = {} if made is None else made           # wish(): the earliest time it was given; handed on to the next view
        self.dated: Set[Tuple[str, int, str]] = set()      # those a message of this connection could date
        self.shadow_version: Optional[int] = None
        self.timestamp: Optional[int] = None
        self.keys: Dict[str, Dict[str, Any]] = {}
        self.reported_stamps: Dict[str, int] = {}          # the last get's answer's reported stamps of the settable keys
        self.reported_values: Dict[str, Any] = {}          # and its reported values of them, each of its kind
        self.answered = False                              # a get's answer was taken (a clear needs one)
        self.taken = 0                                     # how many get answers were taken: one take_get took is told by it
        self.offset_ms: Optional[int] = None               # this host's time since boot less the service's, as the last answer gave it

    @property
    def unsure(self) -> bool:
        """A wish of the view has no time yet: only a get's answer can give it."""
        return any(wish(k, e) not in self.dated for k, e in self.keys.items())

    def _hear(self, timestamp: int, heard_ms: int, asked_ms: Optional[int], alone: bool) -> Optional[int]:
        """The difference of the two clocks for a message stamped `timestamp` (s) by the service and read at heard_ms, never above the
        true one; None when nobody can say. asked_ms: when its get was asked (None: nobody asked, or not known); `alone`: no other
        get was unanswered, so it is this one's answer."""
        came, kept = heard_ms - timestamp * 1000, self.offset_ms
        if asked_ms is not None:
            offset = asked_ms - timestamp * 1000
            self.offset_ms = offset if alone or kept is None else max(offset, min(kept, came))
        elif kept is None or came > kept + CLOCK_SLACK_MS:
            return None
        else:
            self.offset_ms = min(kept, came)
        return self.offset_ms

    def _date(self, of: Tuple[str, int, str], heard_ms: int, offset: Optional[int]) -> None:
        """When the wish `of` was made, by a message read at heard_ms: the earliest time ever given it stands."""
        times = [heard_ms] + ([(of[1] - 1) * 1000 + offset] if offset is not None else [])
        if of in self.made:
            times.append(self.made.pop(of))          # put back last: a wish that stands is not the one forgotten
        stand = {wish(k, e) for k, e in self.keys.items()}          # these are never forgotten: encode() reads their times
        while len(self.made) >= MADE_KEPT:
            old = next(m for m in self.made if m not in stand)
            del self.made[old]
            self.dated.discard(old)
        self.made[of] = min(times)
        if offset is not None:
            self.dated.add(of)

    def _entries(self, handed: Dict[str, Any], meta: Any, flat: bool, reported_meta: Any, timestamp: int,
                 heard_ms: int, offset: Optional[int]) -> Tuple[Dict[str, Dict[str, Any]], int]:
        """The settable keys of `handed` (config.py's Outcome.cockpit) with a value of their kind and a stamp at most
        STAMP_LEAD_S after the message's own, and how many of the keys it handed were dropped. A key dropped for its stamp
        leaves the wish the view already holds for it. Each wish handed, a dropped one too, is dated (_date)."""
        out: Dict[str, Dict[str, Any]] = {}
        dropped = 0
        for key, value in handed.items():
            ts = _stamp(meta, key, flat) if is_key(key) else None
            if key not in SETTABLE or not of_kind(key, value):
                dropped += 1
                continue
            if ts is not None:
                self._date(wish_of(key, ts, value), heard_ms, offset)
            if ts is None or ts > timestamp + STAMP_LEAD_S:
                dropped += 1
                held = self.keys.get(key)
                if held is None or held["desired_ts"] > timestamp + STAMP_LEAD_S:
                    continue
                value, ts = held["desired"], held["desired_ts"]
            if reported_meta is None:
                reported_ts = self.keys[key]["reported_ts"] if key in self.keys else self.reported_stamps.get(key)
                reported = self.keys[key]["reported"] if key in self.keys else self.reported_values.get(key)
            else:
                reported_ts = _stamp({"desired": reported_meta}, key)
                reported = self.reported_values.get(key)
            if reported_ts is None or reported is None:          # a stamp with no value of its kind, or none: both null
                reported_ts, reported = None, None
            out[key] = {"desired": float(value) if BY_KEY[key][1] == "temp" else value, "desired_ts": ts, "reported_ts": reported_ts,
                        "reported": reported}
        return out, dropped

    def take_get(self, doc: Dict[str, Any], handed: Dict[str, Any], heard_ms: int, asked_ms: Optional[int],
                 alone: bool = True) -> int:
        """A get's answer replaces the view whole: `handed` is the cockpit part of its desired state (config.py), `doc` the
        answer, for its stamps, version and timestamp, `heard_ms` when it was read and `asked_ms` when its get was asked (time since
        boot; None: not known), `alone` whether that was the one get unanswered. Returns how many of the handed keys it dropped."""
        version, timestamp = _int(doc.get("version")), _int(doc.get("timestamp"))
        if version is None or timestamp is None:
            return 0
        offset = self._hear(timestamp, heard_ms, asked_ms, alone)
        meta = doc.get("metadata")
        reported_meta = meta.get("reported") if isinstance(meta, dict) else None
        reported_meta = reported_meta if isinstance(reported_meta, dict) else {}
        stamps = {k: _stamp({"desired": reported_meta}, k) for k in SETTABLE}
        self.reported_stamps = {k: ts for k, ts in stamps.items() if ts is not None}
        state = doc.get("state")
        values = state.get("reported") if isinstance(state, dict) else None
        values = values if isinstance(values, dict) else {}
        self.reported_values = {k: float(values[k]) if BY_KEY[k][1] == "temp" else values[k]
                                for k in SETTABLE if k in values and of_kind(k, values[k])}
        keys, dropped = self._entries(handed, meta, False, reported_meta, timestamp, heard_ms, offset)
        self.keys = keys
        self.shadow_version, self.timestamp = version, timestamp
        self.answered = True
        self.taken += 1
        return dropped

    def take_delta(self, doc: Dict[str, Any], handed: Dict[str, Any], heard_ms: int) -> int:
        """A delta merges key by key: a key it names is replaced, a key it does not name stays (a key withdrawn in the
        cloud too: only a get's answer removes one). A key the view does not hold takes its reported stamp from the
        last get's answer."""
        version, timestamp = _int(doc.get("version")), _int(doc.get("timestamp"))
        if version is None or timestamp is None:
            return 0
        offset = self._hear(timestamp, heard_ms, None, False)
        keys, dropped = self._entries(handed, doc.get("metadata"), True, None, timestamp, heard_ms, offset)
        changed = {k: e for k, e in keys.items() if self.keys.get(k) != e}
        if changed:                          # a delta that repeats what the view holds moves nothing, its version neither
            later = [k for k, e in self.keys.items() if k not in changed and e["desired_ts"] > timestamp + STAMP_LEAD_S]
            for k in later:                  # stamped long after a newer message: kept, its stamp would be the file's time
                del self.keys[k]
            dropped += len(later)
            self.keys.update(changed)
            self.shadow_version, self.timestamp = version, timestamp
        return dropped

    def encode(self, stale: Any = frozenset()) -> Optional[bytes]:
        """desired.json's bytes, or None before the view took any message. A key in `stale` (the stale rule) is written
        with its two reported fields null; the view keeps them. The file's timestamp is no earlier than its keys' stamps:
        the agent refuses a file with a later one. A wish nobody can date yet is left out."""
        if self.shadow_version is None or self.timestamp is None:
            return None
        keys = {k: dict(e, made=self.made[wish(k, e)], **({"reported_ts": None, "reported": None} if k in stale else {}))
                for k, e in self.keys.items() if wish(k, e) in self.dated}
        doc = {"version": DESIRED_VERSION, "boot": self.boot, "connection": self.connection, "shadow_version": self.shadow_version,
               "timestamp": max([self.timestamp] + [e["desired_ts"] for e in keys.values()]), "keys": keys}
        return (json.dumps(doc, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode("ascii")


def boot_id() -> str:
    """The kernel's id of this boot; empty when it cannot be read, and the agent then takes nothing."""
    try:
        return Path(BOOT_ID_PATH).read_text(encoding="ascii").strip()
    except (OSError, ValueError):
        return ""


def write_atomic(directory: Any, name: str, data: bytes) -> None:
    """data to DIRECTORY/name by temp-then-rename: a temporary name in the same directory, fsync, then the rename."""
    target = Path(directory) / name
    tmp = Path(directory) / ("." + name + ".tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o644)
    try:
        os.write(fd, data)
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(str(tmp), str(target))


# --- outcome.json ----------------------------------------------------------------------------------

class Decided(NamedTuple):
    desired_ts: int
    outcome: str
    mark: Optional[str] = None                          # value_mark of the value decided; None from an older agent


class Outcome(NamedTuple):
    keys: Optional[Dict[str, Decided]]                  # each key's decision, or None
    why: Optional[str]                                  # None, or why the file was refused


def value_mark(value: Any) -> str:
    """cockpit_rule.value_mark, held equal by a test."""
    text = type(value).__name__ if isinstance(value, (list, dict)) else json.dumps(value)
    return hashlib.sha256(text.encode("ascii")).hexdigest()


def wish(key: str, entry: Mapping[str, Any]) -> Tuple[str, int, str]:
    """What tells one operator's wish of a view's key from another: the key, the stamp and the value's mark."""
    return key, entry["desired_ts"], value_mark(entry["desired"])


def wish_of(key: str, stamp: Any, value: Any) -> Tuple[str, Any, str]:
    """wish() of a key as a message names it, its value in the form the view keeps."""
    return key, stamp, value_mark(float(value) if BY_KEY[key][1] == "temp" and of_kind(key, value) else value)


def decided_mark(of: Tuple[str, Any, str]) -> str:
    """What `cockpit_decided` reports of a wish (wish(), wish_of()): its stamp and the start of its value's mark, since the service
    stamps in whole seconds and two values written in one second carry the same stamp."""
    return "%d-%s" % (of[1], of[2][:DECIDED_DIGITS])


def names(entry: Mapping[str, Any], got: Decided) -> bool:
    """The decision is of the wish the view's entry holds."""
    return got.desired_ts == entry["desired_ts"] and got.mark in (None, value_mark(entry["desired"]))


def parse_outcome(data: bytes) -> Outcome:
    """The agent's decisions in `data`, the bytes of an outcome file, or why not. No value of the file is in a reason."""
    if len(data) > OUTCOME_MAX_BYTES:
        return Outcome(None, "too-large")
    try:
        doc = json.loads(data.decode("ascii"), object_pairs_hook=_no_duplicates)
    except UnicodeDecodeError:
        return Outcome(None, "not-ascii")
    except _Duplicate:
        return Outcome(None, "duplicate-key")
    except (ValueError, RecursionError):
        return Outcome(None, "not-json")
    if not isinstance(doc, dict):
        return Outcome(None, "not-object")
    if set(doc) != {"version", "keys"} or not isinstance(doc["keys"], dict):
        return Outcome(None, "fields")
    if type(doc["version"]) is not int or doc["version"] != OUTCOME_VERSION:
        return Outcome(None, "version")
    out: Dict[str, Decided] = {}
    for key, entry in doc["keys"].items():
        if not is_key(key):
            return Outcome(None, "key")
        if key not in SETTABLE:
            return Outcome(None, "report-only")
        if not isinstance(entry, dict) or set(entry) - {"value_sha256"} != {"desired_ts", "outcome"}:
            return Outcome(None, "entry-fields")
        ts, word = entry["desired_ts"], entry["outcome"]
        if type(ts) is not int or not 0 <= ts <= STAMP_MAX:
            return Outcome(None, "stamp")
        if not isinstance(word, str) or word not in OUTCOMES:
            return Outcome(None, "outcome")
        mark = entry.get("value_sha256")
        if "value_sha256" in entry and not (isinstance(mark, str) and re.fullmatch("[0-9a-f]{64}", mark)):
            return Outcome(None, "mark")
        out[key] = Decided(ts, word, mark)
    return Outcome(out, None)


def read_outcome(directory: Any) -> Outcome:
    """DIRECTORY/outcome.json, read once by report.json's opener: Outcome(keys, None), or Outcome(None, why)."""
    data, why, _mtime_ns = _read(directory, OUTCOME_FILE, OUTCOME_MAX_BYTES)
    if data is None:
        return Outcome(None, why)
    return parse_outcome(data)


def undecided(view: Dict[str, Dict[str, Any]], decided: Dict[str, Decided]) -> List[str]:
    """The view's open wishes, which the agent may still write: no decision names the wish, or a `dry` agent's
    `would_apply` does, which one started with `apply` decides anew."""
    return [key for key, e in view.items() if key not in decided or not names(e, decided[key]) or decided[key].outcome == WOULD_APPLY]


def clears(view: Dict[str, Dict[str, Any]], decided: Dict[str, Decided], gone: Any = frozenset()) -> Dict[str, Optional[str]]:
    """The keys a config report clears, each with its cockpit_last: a key of the view whose decision names the view's
    wish, not `would_apply`, and not in `gone` (the wishes a clear already went out for); the
    reason, or None for `applied` and `same`."""
    out: Dict[str, Optional[str]] = {}
    for key, got in decided.items():
        if key not in view or not names(view[key], got) or got.outcome == WOULD_APPLY or wish(key, view[key]) in gone:
            continue
        out[key] = got.outcome if got.outcome in CLEAR_REASONS else None
    return out
