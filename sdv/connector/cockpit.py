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

desired.json (the connector's; written here, never read): DIRECTORY/DESIRED_FILE, ASCII JSON, version 2,
    {"version": 2, "connection": <n>, "shadow_version": <int>, "timestamp": <int>,
     "keys": {"<key>": {"desired": <value>, "desired_ts": <int>, "reported_ts": <int or null>,
                        "reported": <value or null>}}}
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
  alone removes one. Its reader must not take a key in it as still wanted without a later get's answer. `connection`
  counts this process's connections from 1; the connector removes the file at its start, so a file that stands was
  written by this process, and none stands from a start until the first get's answer.

THE STAMPS are the shadow service's own: a get's answer carries `metadata.desired.<key>.timestamp` and
`metadata.reported.<key>.timestamp`, a delta `metadata.<key>.timestamp`. That is our reading of the service's
documentation, from memory, so a delta's stamp is also taken from `metadata.desired.<key>.timestamp`. A key with no
stamp of an int is not written.

Every size, period and file name here is a design value. Does not demonstrate: the service's metadata or delta (the
tests' fake shadow is our reading), that the agent writes what this reads (its own tests), or anyone
reading desired.json (the cockpit rule).

outcome.json (the cockpit agent's; read here, never written): DIRECTORY/OUTCOME_FILE in the report's directory,
read by the same opener as report.json, at most OUTCOME_MAX_BYTES of ASCII JSON, exactly
    {"version": 1, "keys": {"<settable key>": {"desired_ts": <int>, "outcome": <one of OUTCOMES>}}}
read_outcome() returns Outcome(keys, why): {key: (desired_ts, outcome)} and None, or None and a reason (MISSING,
"unreadable", "too-large", "not-ascii", "not-json", "duplicate-key", "not-object", "fields", "version", "key",
"report-only", "entry-fields", "stamp", "outcome"). OUTCOMES and CLEAR_REASONS are this file's own copies of
cockpit_rule's words (the image ships alone); a test holds them equal. clears() says which view keys a config report
clears: each decided key whose outcome names the view's desired stamp, never `would_apply`; its cockpit_last is the
reason, or null for `applied` and `same`.
"""
from __future__ import annotations

import json
import math
import os
import stat
from pathlib import Path
from typing import Any, Dict, List, NamedTuple, Optional, Tuple

REPORT_FILE = "report.json"
DESIRED_FILE = "desired.json"
REPORT_MAX_BYTES = 1024          # design: COCKPIT_REPORT_MAX_BYTES
ENUM_MAX = 0xFFFFFFFF            # design: the largest enum code desired.json takes (a 32-bit property value)
MIN_INTERVAL_S = 60              # design: COCKPIT_MIN_INTERVAL_S, no closer between two reports that carry cockpit keys
DESIRED_VERSION = 2                # each entry carries `reported` beside `reported_ts`
OUTCOME_FILE = "outcome.json"
OUTCOME_MAX_BYTES = 1024          # design: eight keys, the largest stamp and the longest word fit
OUTCOME_VERSION = 1
STAMP_MAX = 2 ** 63 - 1
OUTCOMES: Tuple[str, ...] = ("applied", "same", "would_apply", "superseded_local", "not_allowed", "out_of_range",
                             "expired", "apply_failed", "busy_scenario")
CLEAR_REASONS: Tuple[str, ...] = ("superseded_local", "not_allowed", "out_of_range", "expired", "apply_failed", "busy_scenario")
WOULD_APPLY = "would_apply"
LINK_KEY = "cockpit_link"
LINKS = ("up", "down")
MISSING = "missing"
REASONS = (MISSING, "unreadable", "too-large", "not-ascii", "not-json", "not-object", "duplicate-key", "key", "value", "link")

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


def _read(directory: Any, name: str, cap: int) -> Tuple[Optional[bytes], Optional[str]]:
    """DIRECTORY/name's first cap + 1 bytes, opened without waiting, a regular file only: (data, None) or (None, why)."""
    path = Path(directory) / name
    try:
        fd = os.open(str(path), os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
    except (FileNotFoundError, NotADirectoryError):
        return None, MISSING
    except OSError:
        return None, "unreadable"
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None, "unreadable"
        chunks: List[bytes] = []
        size = 0
        while size <= cap:
            chunk = os.read(fd, cap + 1 - size)
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
    except OSError:
        return None, "unreadable"
    finally:
        os.close(fd)
    return b"".join(chunks), None


def read_report(directory: Any) -> Report:
    """DIRECTORY/report.json, read once: Report(values, None), or Report(None, why)."""
    data, why = _read(directory, REPORT_FILE, REPORT_MAX_BYTES)
    if data is None:
        return Report(None, why)
    return parse_report(data)


def reported_view(reported: Any) -> Dict[str, Any]:
    """The cockpit part of a get's answer's `state.reported`: its cockpit keys and cockpit_link, as they stand."""
    if not isinstance(reported, dict):
        return {}
    return {k: v for k, v in reported.items() if is_key(k) or k == LINK_KEY}


# --- desired.json ----------------------------------------------------------------------------------

def _int(value: Any) -> Optional[int]:
    return value if type(value) is int else None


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

    def __init__(self, connection: int) -> None:
        self.connection = connection
        self.shadow_version: Optional[int] = None
        self.timestamp: Optional[int] = None
        self.keys: Dict[str, Dict[str, Any]] = {}
        self.reported_stamps: Dict[str, int] = {}          # the last get's answer's reported stamps of the settable keys
        self.reported_values: Dict[str, Any] = {}          # and its reported values of them, each of its kind
        self.answered = False                              # a get's answer was taken (a clear needs one)
        self.taken = 0                                     # how many get answers were taken: one take_get took is told by it

    def _entries(self, handed: Dict[str, Any], meta: Any, flat: bool, reported_meta: Any) -> Tuple[Dict[str, Dict[str, Any]], int]:
        """The settable keys of `handed` (config.py's Outcome.cockpit) with a value of their kind and a stamp, and how many
        of the keys it handed were dropped."""
        out: Dict[str, Dict[str, Any]] = {}
        dropped = 0
        for key, value in handed.items():
            ts = _stamp(meta, key, flat) if is_key(key) else None
            if key not in SETTABLE or not of_kind(key, value) or ts is None:
                dropped += 1
                continue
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

    def take_get(self, doc: Dict[str, Any], handed: Dict[str, Any]) -> int:
        """A get's answer replaces the view whole: `handed` is the cockpit part of its desired state (config.py), `doc` the
        answer, for its stamps, version and timestamp. Returns how many of the handed keys it dropped."""
        version, timestamp = _int(doc.get("version")), _int(doc.get("timestamp"))
        if version is None or timestamp is None:
            return 0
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
        keys, dropped = self._entries(handed, meta, False, reported_meta)
        self.keys = keys
        self.shadow_version, self.timestamp = version, timestamp
        self.answered = True
        self.taken += 1
        return dropped

    def take_delta(self, doc: Dict[str, Any], handed: Dict[str, Any]) -> int:
        """A delta merges key by key: a key it names is replaced, a key it does not name stays (a key withdrawn in the
        cloud too: only a get's answer removes one). A key the view does not hold takes its reported stamp from the
        last get's answer."""
        version, timestamp = _int(doc.get("version")), _int(doc.get("timestamp"))
        if version is None or timestamp is None:
            return 0
        keys, dropped = self._entries(handed, doc.get("metadata"), True, None)
        changed = {k: e for k, e in keys.items() if self.keys.get(k) != e}
        if changed:                          # a delta that repeats what the view holds moves nothing, its version neither
            self.keys.update(changed)
            self.shadow_version, self.timestamp = version, timestamp
        return dropped

    def encode(self, stale: Any = frozenset()) -> Optional[bytes]:
        """desired.json's bytes, or None before the view took any message. A key in `stale` (the stale rule) is written
        with its two reported fields null; the view keeps them."""
        if self.shadow_version is None:
            return None
        keys = {k: dict(e, reported_ts=None, reported=None) if k in stale else e for k, e in self.keys.items()}
        doc = {"version": DESIRED_VERSION, "connection": self.connection, "shadow_version": self.shadow_version,
               "timestamp": self.timestamp, "keys": keys}
        return (json.dumps(doc, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode("ascii")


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

class Outcome(NamedTuple):
    keys: Optional[Dict[str, Tuple[int, str]]]          # {key: (desired_ts, outcome)}, or None
    why: Optional[str]                                  # None, or why the file was refused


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
    out: Dict[str, Tuple[int, str]] = {}
    for key, entry in doc["keys"].items():
        if not is_key(key):
            return Outcome(None, "key")
        if key not in SETTABLE:
            return Outcome(None, "report-only")
        if not isinstance(entry, dict) or set(entry) != {"desired_ts", "outcome"}:
            return Outcome(None, "entry-fields")
        ts, word = entry["desired_ts"], entry["outcome"]
        if type(ts) is not int or not 0 <= ts <= STAMP_MAX:
            return Outcome(None, "stamp")
        if not isinstance(word, str) or word not in OUTCOMES:
            return Outcome(None, "outcome")
        out[key] = (ts, word)
    return Outcome(out, None)


def read_outcome(directory: Any) -> Outcome:
    """DIRECTORY/outcome.json, read once by report.json's opener: Outcome(keys, None), or Outcome(None, why)."""
    data, why = _read(directory, OUTCOME_FILE, OUTCOME_MAX_BYTES)
    if data is None:
        return Outcome(None, why)
    return parse_outcome(data)


def clears(view: Dict[str, Dict[str, Any]], decided: Dict[str, Tuple[int, str]], gone: Any = frozenset()) -> Dict[str, Optional[str]]:
    """The keys a config report clears, each with its cockpit_last: a key of the view whose decision names the view's
    desired stamp, not `would_apply`, and not in `gone` (the (key, stamp) pairs a clear already went out for); the
    reason, or None for `applied` and `same`."""
    out: Dict[str, Optional[str]] = {}
    for key, (ts, word) in decided.items():
        if key not in view or view[key]["desired_ts"] != ts or word == WOULD_APPLY or (key, ts) in gone:
            continue
        out[key] = word if word in CLEAR_REASONS else None
    return out
