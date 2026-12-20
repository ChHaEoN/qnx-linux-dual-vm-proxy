"""cockpit_rule.py -- rule 2 of the cockpit settings: when a value the cloud wants for a cockpit setting may be written
to the Pi 5 (sdv/aaos; the cockpit specification and its decision table are in the project's design notes).

PURE. No I/O: the agent (cockpit_agent.py) reads and writes every file and sends every command; this module parses what
it read, decides, and encodes what it writes. Standard library and cockpit_table only.

THE SWITCH. OFF, DRY or APPLY (the agent's `--downlink`). Under OFF nothing here is called. DRY decides and records
`would_apply` where APPLY would write. APPLY needs the desired file's version 2 (the reported value beside its stamp,
which the connector writes): CONNECTOR_DESIRED_VERSION is the version the connector writes, and the agent refuses to
start under APPLY while it is below APPLY_MIN_VERSION; a version 1 file under APPLY (an older connector image) is
refused as row 1.

THE DESIRED FILE (DESIRED_FILE, written by the twin connector, read by the agent), ASCII JSON of at most
DESIRED_MAX_BYTES:
    {"version": 1, "connection": <n>, "shadow_version": <n>, "timestamp": <n>,
     "keys": {"<key>": {"desired": <value>, "desired_ts": <n>, "reported_ts": <n or null>}}}
version 2 adds `"reported": <value or null>` to each key: the reported value of the same get's answer as `reported_ts`.
Every <n> is an int from 0; a stamp is the shadow service's own. parse_desired() takes it whole or refuses it whole by
one of DESIRED_REASONS (row 1): fields other than these, a version it does not read, a key that is not one of the
table's settable keys, a field of the wrong type, a desired stamp after the file's `timestamp`. The `desired` value is
not judged here: row 4 decides a value of the wrong kind `not_allowed`.

THE TABLE (decide(), per settable key, at a poll, after rule 1). Preconditions, else hold (no decision, nothing
recorded): the switch DRY or APPLY, the gate open (a boot id and the units service's marker in this poll), the link up,
a value read for the key in this poll, a desired file taken, the key settable, no intent of the key open. Then the first
row that matches decides:
    2  the key not in the file                                  nothing
    3  its desired stamp <= decided_ts                          nothing (decided once)
    4  the value not of the key's kind / not in its set         not_allowed / out_of_range (never rounded)
    5  timestamp - desired stamp > TTL_S                        expired
    6  reported_ts null                                         hold
    7  a local change pending, not confirmed, or a version 2    superseded_local
       file whose reported value is not the car's
    8  desired stamp <= reported_ts (a tie goes to the car)     superseded_local
    9  a scenario runs (the busy check, asked only here)        busy_scenario
   10  the value equals the car's                               same
   11  otherwise                                                DRY: would_apply; APPLY: write (an intent)
A decision sets decided_ts to the desired stamp and the outcome; APPLY's write decides only at its read-back.

THE PENDING MARK (Pend). A local change of a key (rule 1's, not the agent's own write) sets it, once, with the stamp and
the value of the key's report that the desired file showed then when the change is the one the poll took, and with null
for a change found by the sequence gap alone (it may be in the shadow already). It is confirmed, and cleared, only by a
version 2 file whose reported value is the car's current value and whose reported stamp is newer than the one held; a
held stamp of null is older than any. A version 1 file never confirms one. The agent finds the local changes from the
ledger, not from one poll: each key's state keeps `seq`, the ledger's sequence number of the key it last accounted for,
and a key whose ledger number differs from it has a change to account for (one taken while the switch was off, before a
failed write of the state, or before a crash included). Row 7 also holds a version 2 file whose reported value is not
the car's: the shadow then lacks a local change, whatever the mark says.

THE READ-BACK (readback()). The car's value after a write: the intent's value is `applied`; the value before the write
waits, then is `apply_failed` once APPLY_CONFIRM_POLLS later polls have read it; a third value is a local change during
the apply, `superseded_local`. After a restart the value before is unknown: the intent's value is `applied`, anything
else `apply_failed`. No value read waits.

THE STATE (DOWNLINK_FILE, the agent's): {"version": 1, "keys": {"<key>": {"decided_ts", "outcome", "pend", "intent",
"seq"}}};
OUTCOME_FILE, read by the connector for its clear: {"version": 1, "keys": {"<key>": {"desired_ts", "outcome"}}}, no
value.

Every size, period and count here is a design value. Nothing here is a result.
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass, replace
from typing import Any, Callable, Dict, List, Optional, Tuple

import cockpit_table as ct

OFF, DRY, APPLY = "off", "dry", "apply"
SWITCHES: Tuple[str, ...] = (OFF, DRY, APPLY)
DESIRED_FILE = "desired.json"
DOWNLINK_FILE = "downlink.json"
OUTCOME_FILE = "outcome.json"
DESIRED_MAX_BYTES = 4096          # design: the connector's file holds eight keys at most
DESIRED_VERSIONS: Tuple[int, ...] = (1, 2)
CONNECTOR_DESIRED_VERSION = 2     # the version the twin connector writes (sdv/connector/cockpit.py's DESIRED_VERSION)
APPLY_MIN_VERSION = 2             # APPLY needs the reported value beside its stamp
TTL_S = 7 * 24 * 3600             # design: seven days, in the stamps' unit
APPLY_CONFIRM_POLLS = 2           # design: the read-back's later polls
STAMP_MAX = 2 ** 63 - 1
STATE_VERSION = 1
OUTCOME_VERSION = 1
OUTCOMES: Tuple[str, ...] = ("applied", "same", "would_apply", "superseded_local", "not_allowed", "out_of_range",
                             "expired", "apply_failed", "busy_scenario")
DESIRED_REASONS: Tuple[str, ...] = ("missing", "unreadable", "too-large", "not-ascii", "not-json", "duplicate-key",
                                    "not-object", "fields", "version", "apply-needs-version-2", "field-type", "key",
                                    "entry-fields", "stamp-order")
HOLD, NOTHING, DECIDED, WRITE = "hold", "nothing", "decided", "write"
_DOC_FIELDS = {"version", "connection", "shadow_version", "timestamp", "keys"}
_ENTRY_FIELDS = {"desired", "desired_ts", "reported_ts"}
SETTABLE: Tuple[str, ...] = tuple(e.key for e in ct.ENTRIES if e.settable)


# --- the desired file ------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Want:
    """One key of the desired file."""
    desired: Any
    desired_ts: int
    reported_ts: Optional[int]
    has_reported: bool = False
    reported: Any = None


@dataclass(frozen=True)
class DesiredDoc:
    version: int
    connection: int
    shadow_version: int
    timestamp: int
    keys: Dict[str, Want]


class _Duplicate(ValueError):
    pass


def _no_duplicates(pairs: List[Tuple[str, Any]]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise _Duplicate()
        out[key] = value
    return out


def _no_constant(name: str) -> Any:
    raise ValueError(name)        # NaN and the infinities are not JSON


def _finite_float(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise ValueError(text)    # 1e999 reads as inf: JSON grammar, but no number the files can hold
    return value


def _load(data: bytes) -> Tuple[Any, Optional[str]]:
    try:
        text = data.decode("ascii")
    except UnicodeDecodeError:
        return None, "not-ascii"
    try:
        return json.loads(text, object_pairs_hook=_no_duplicates, parse_constant=_no_constant,
                          parse_float=_finite_float), None
    except _Duplicate:
        return None, "duplicate-key"
    except (ValueError, RecursionError):
        return None, "not-json"


def is_stamp(value: Any) -> bool:
    return type(value) is int and 0 <= value <= STAMP_MAX


def parse_desired(data: bytes, switch: str) -> Tuple[Optional[DesiredDoc], Optional[str]]:
    """The desired file's bytes as a DesiredDoc, or None and the reason it is refused (row 1). The reason holds no
    value of the file."""
    if len(data) > DESIRED_MAX_BYTES:
        return None, "too-large"
    doc, why = _load(data)
    if why is not None:
        return None, why
    if not isinstance(doc, dict):
        return None, "not-object"
    if set(doc) != _DOC_FIELDS:
        return None, "fields"
    version = doc["version"]
    if type(version) is not int or version not in DESIRED_VERSIONS:
        return None, "version"
    if switch == APPLY and version < APPLY_MIN_VERSION:
        return None, "apply-needs-version-2"
    if not all(is_stamp(doc[f]) for f in ("connection", "shadow_version", "timestamp")) \
            or not isinstance(doc["keys"], dict):
        return None, "field-type"
    fields = _ENTRY_FIELDS | ({"reported"} if version >= 2 else set())
    keys: Dict[str, Want] = {}
    for key, entry in doc["keys"].items():
        if key not in SETTABLE:
            return None, "key"
        if not isinstance(entry, dict) or set(entry) != fields:
            return None, "entry-fields"
        if not is_stamp(entry["desired_ts"]) or not (entry["reported_ts"] is None or is_stamp(entry["reported_ts"])):
            return None, "field-type"
        if entry["desired_ts"] > doc["timestamp"]:
            return None, "stamp-order"
        keys[key] = Want(entry["desired"], entry["desired_ts"], entry["reported_ts"], version >= 2,
                         entry.get("reported"))
    return DesiredDoc(version, doc["connection"], doc["shadow_version"], doc["timestamp"], keys), None


# --- the agent's state per key ---------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Pend:
    """A local change not yet confirmed in the shadow: the report's stamp and value the desired file showed then."""
    reported_ts: Optional[int]
    reported: Any


@dataclass(frozen=True)
class Intent:
    """A write in flight: the desired stamp it answers and the value sent."""
    desired_ts: int
    value: Any


@dataclass(frozen=True)
class KeyState:
    decided_ts: Optional[int] = None
    outcome: Optional[str] = None
    pend: Optional[Pend] = None
    intent: Optional[Intent] = None
    seq: int = 0                 # the ledger's sequence number of the key last accounted for (0: none)


@dataclass(frozen=True)
class Decision:
    kind: str                    # HOLD, NOTHING, DECIDED or WRITE
    outcome: Optional[str]
    state: KeyState


def same(a: Any, b: Any) -> bool:
    """One value: one type and one value (a bool is never a code, a whole float never an int)."""
    return type(a) is type(b) and a == b


def of_kind(entry: ct.Entry, value: Any) -> bool:
    """value is of the entry's kind, allowed or not: an int code (never a bool), a bool, a float temperature."""
    if entry.kind == "enum":
        return type(value) is int
    if entry.kind == "bool":
        return type(value) is bool
    return type(value) is float


def _reported_same(entry: ct.Entry, reported: Any, c: Any) -> bool:
    """The shadow's reported value is the car's value: a temperature by number (the service may hand 17 back for
    17.0), never a bool for a number; anything else by same()."""
    if entry.kind == "temp":
        return type(reported) in (int, float) and type(c) is float and reported == c
    return same(reported, c)


def _reported_kept(entry: ct.Entry, reported: Any) -> Any:
    """The reported value a pend keeps: of the key's kind (a whole temperature as a float), or None."""
    if entry.kind == "temp" and type(reported) is int:
        try:
            return float(reported)
        except OverflowError:         # a whole number no float holds: nothing to keep
            return None
    return reported if of_kind(entry, reported) else None


def pend_confirmed(pend: Pend, want: Want, c: Any, entry: Optional[ct.Entry] = None) -> bool:
    """The pending change has reached the shadow: a version 2 file shows the car's value c as reported, with a stamp
    newer than the one held at the change (a held null is older than any)."""
    if not want.has_reported or want.reported_ts is None:
        return False
    if not (_reported_same(entry, want.reported, c) if entry is not None else same(want.reported, c)):
        return False
    return pend.reported_ts is None or want.reported_ts > pend.reported_ts


def note_local_change(state: KeyState, want: Optional[Want], entry: Optional[ct.Entry] = None) -> KeyState:
    """Rule 1 took a local change of the key: the pend is set, once, with what the desired file showed then."""
    if state.pend is not None:
        return state
    if want is None:
        return replace(state, pend=Pend(None, None))
    reported = want.reported if want.has_reported else None
    if entry is not None:
        reported = _reported_kept(entry, reported)
    return replace(state, pend=Pend(want.reported_ts, reported))


def decided(state: KeyState, desired_ts: int, outcome: str) -> KeyState:
    return replace(state, decided_ts=desired_ts, outcome=outcome, intent=None)


def decide(switch: str, gate_open: bool, link_up: bool, entry: ct.Entry, doc: Optional[DesiredDoc], c: Any,
           state: KeyState, busy: Callable[[], bool], may_write: bool) -> Decision:
    """The decision table for one settable key at one poll; `busy` is asked only when row 9 is reached."""
    if switch not in (DRY, APPLY):
        return Decision(HOLD, None, state)
    if not gate_open:
        return Decision(HOLD, None, state)
    if not link_up:
        return Decision(HOLD, None, state)
    if doc is None or c is None or not entry.settable or state.intent is not None:
        return Decision(HOLD, None, state)
    want = doc.keys.get(entry.key)
    if want is None:
        return Decision(NOTHING, None, state)
    if state.pend is not None and pend_confirmed(state.pend, want, c, entry):
        state = replace(state, pend=None)
    if state.decided_ts is not None and want.desired_ts <= state.decided_ts:
        return Decision(NOTHING, None, state)

    def done(outcome: str) -> Decision:
        return Decision(DECIDED, outcome, decided(state, want.desired_ts, outcome))

    if not of_kind(entry, want.desired):
        return done("not_allowed")
    if not ct.allowed_value(entry, want.desired):
        return done("out_of_range")
    if doc.timestamp - want.desired_ts > TTL_S:
        return done("expired")
    if want.reported_ts is None:
        return Decision(HOLD, None, state)
    if state.pend is not None:
        return done("superseded_local")
    if want.has_reported and not _reported_same(entry, want.reported, c):
        return done("superseded_local")      # the shadow does not hold the car's value: a local change not in it
    if want.desired_ts <= want.reported_ts:
        return done("superseded_local")
    if busy():
        return done("busy_scenario")
    if same(want.desired, c):
        return done("same")
    if switch == DRY:
        return done("would_apply")
    if not may_write:
        return Decision(HOLD, None, state)
    return Decision(WRITE, None, replace(state, intent=Intent(want.desired_ts, want.desired)))


def readback(intent: Intent, before: Any, c: Any, polls: int) -> Optional[str]:
    """The outcome of a write once the car's value c is read, or None to wait. `before` is the value before the write
    (None after a restart); `polls` the later polls that read it, 0 for the write's own poll."""
    if c is None:
        return None
    if same(c, intent.value):
        return "applied"
    if before is None:
        return "apply_failed"
    if same(c, before):
        return "apply_failed" if polls >= APPLY_CONFIRM_POLLS else None
    return "superseded_local"


# --- the set ---------------------------------------------------------------------------------------------------------

def value_text(entry: ct.Entry, value: Any) -> str:
    """value in the units service script's form: a decimal code, true or false, a temperature with one decimal."""
    if entry.kind == "bool":
        return "true" if value else "false"
    if entry.kind == "temp":
        return "%.1f" % value
    return "%d" % value


def set_command(entry: ct.Entry, value: Any) -> str:
    """The write through CarService, the user's path: the property id in hex, the area in decimal (0 for a global).
    ValueError for a report-only key or a value the table does not allow."""
    if not entry.settable:
        raise ValueError("%s is report only: never written" % entry.key)
    if not ct.allowed_value(entry, value):
        raise ValueError("%s: not a value the table allows" % entry.key)
    return "cmd car_service set-property-value 0x%08x %d %s" % (entry.prop_id, entry.area, value_text(entry, value))


# --- downlink.json and outcome.json ----------------------------------------------------------------------------------

def _dumps(doc: Any) -> bytes:
    return (json.dumps(doc, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode("ascii")


def encode_state(states: Dict[str, KeyState]) -> bytes:
    keys: Dict[str, Any] = {}
    for key, st in sorted(states.items()):
        if st == KeyState():
            continue
        keys[key] = {
            "decided_ts": st.decided_ts, "outcome": st.outcome,
            "pend": None if st.pend is None else {"reported_ts": st.pend.reported_ts, "reported": st.pend.reported},
            "intent": None if st.intent is None else {"desired_ts": st.intent.desired_ts, "value": st.intent.value},
            "seq": st.seq,
        }
    return _dumps({"version": STATE_VERSION, "keys": keys})


def _entry_problems(key: str, e: Any) -> List[str]:
    entry = ct.BY_KEY[key]
    if not isinstance(e, dict) or set(e) != {"decided_ts", "outcome", "pend", "intent", "seq"}:
        return ["%s: its fields are not exactly decided_ts, outcome, pend, intent and seq" % key]
    out: List[str] = []
    if (e["decided_ts"] is None) != (e["outcome"] is None):
        out.append("%s: decided_ts and outcome are not both set or both null" % key)
    if e["decided_ts"] is not None and not is_stamp(e["decided_ts"]):
        out.append("%s: decided_ts is not a stamp" % key)
    if e["outcome"] is not None and e["outcome"] not in OUTCOMES:
        out.append("%s: outcome is not one of the outcomes" % key)
    p = e["pend"]
    if p is not None and not (isinstance(p, dict) and set(p) == {"reported_ts", "reported"}
                              and (p["reported_ts"] is None or is_stamp(p["reported_ts"]))
                              and (p["reported"] is None or of_kind(entry, p["reported"]))):
        out.append("%s: pend is not of its form" % key)
    i = e["intent"]
    if i is not None and not (isinstance(i, dict) and set(i) == {"desired_ts", "value"} and is_stamp(i["desired_ts"])
                              and ct.allowed_value(entry, i["value"])):
        out.append("%s: intent is not of its form" % key)
    if not is_stamp(e["seq"]):
        out.append("%s: seq is not a number from 0" % key)
    return out


def parse_state(data: bytes) -> Tuple[Optional[Dict[str, KeyState]], List[str]]:
    """downlink.json's bytes as each key's state, or None and why not."""
    doc, why = _load(data)
    if why is not None:
        return None, ["it is " + why]
    if not isinstance(doc, dict) or set(doc) != {"version", "keys"}:
        return None, ["its fields are not exactly version and keys"]
    if type(doc["version"]) is not int or doc["version"] != STATE_VERSION:
        return None, ["version is not %d" % STATE_VERSION]
    if not isinstance(doc["keys"], dict):
        return None, ["keys is not a mapping"]
    problems: List[str] = []
    states: Dict[str, KeyState] = {}
    for key, e in doc["keys"].items():
        if key not in SETTABLE:
            problems.append("%r is not a settable key" % key if key.isascii() else "a key is not a settable key")
            continue
        found = _entry_problems(key, e)
        if found:
            problems += found
            continue
        p, i = e["pend"], e["intent"]
        states[key] = KeyState(e["decided_ts"], e["outcome"],
                               None if p is None else Pend(p["reported_ts"], p["reported"]),
                               None if i is None else Intent(i["desired_ts"], i["value"]), e["seq"])
    if problems:
        return None, problems
    return states, []


def encode_outcome(states: Dict[str, KeyState]) -> bytes:
    """outcome.json: each decided key's last desired stamp and outcome; no value."""
    keys = {k: {"desired_ts": st.decided_ts, "outcome": st.outcome}
            for k, st in sorted(states.items()) if st.decided_ts is not None}
    return _dumps({"version": OUTCOME_VERSION, "keys": keys})
