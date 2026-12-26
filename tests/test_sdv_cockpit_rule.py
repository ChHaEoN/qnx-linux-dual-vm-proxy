"""The cockpit agent's downlink: rule 2 (sdv/aaos/cockpit_rule.py) and the agent's switch, apply and confirmation
(sdv/aaos/cockpit_agent.py; the cockpit specification is in the project's design notes).

What is tested, and how:

- The rule, as pure functions: desired.json's parser (every refusal of row 1 by its reason, version 1 and the version 2
  form with `reported`, a version 1 file under `apply` refused), each row of the decision table with its outcome and
  what it records (rows 2 to 12, the tie, the ten minutes' boundary, the gate, the link and the switch holding everything),
  the pending mark (set by a local change, never by the agent's own write, confirmed only by value and a newer stamp),
  the read-back's three outcomes and its window, the set's command line for each kind (none for a report-only key),
  and downlink.json's and outcome.json's forms (a file not of its form refused; no value in outcome.json).
- The agent on the read side's fakes (test_sdv_cockpit's FakeDevice and FakeVhal) with a shell that also answers `cmd
  car_service set-property-value` and logs every call, desired.json files built by hand in the connector's form, a fake
  clock, temp directories and a fake /proc for the scenario check: `off` never opens desired.json and
  sends no set; an unknown switch and `apply` (while the connector's version is set to 1) refuse the start; `dry`
  records `would_apply` and sends nothing; `apply` writes its intent before the set, confirms by read-back in the same
  poll or up to APPLY_CONFIRM_POLLS later ones, takes an applied value into the ledger without a pending mark, and on a
  restart with an intent on disk decides it without sending again; one apply per poll; each desired stamp decided once,
  across a restart; a scenario (a run the launcher's rule names, a /proc that cannot be read) refuses, and so does a car
  that moves, also between the intent and the set, while a car nobody can tell of keeps the wish waiting; a file of another boot
  writes nothing; no desired value in any log line.
- The design's cases of a poll and a write, as the agent plays them (the connector's own case is not here).

The set's success line is the AAOS emulator's reply to `cmd car_service set-property-value` as read in a live run; the
error line is the same run's reply to a refused set. Both are labelled where used; the board's replies are not read.
Every stamp is a hand value in the shadow service's unit as the connector's fake shadow gives it (epoch seconds).
Nothing here is a result. Nothing runs adb, docker or a socket.

What this does NOT show: the connector writing what the parser reads (test_sdv_cockpit_link.py runs the agent beside the
connector's fake shadow), the shadow service's real stamps, anything on the board or the AVD, that the set works on AOSP
17 or how fast it reads back, any timing.
"""
from __future__ import annotations

import ast
import io
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import pytest

HERE = Path(__file__).resolve().parent
AAOS = HERE.parent / "sdv" / "aaos"

_saved = sys.dont_write_bytecode
sys.dont_write_bytecode = True
if str(AAOS) not in sys.path:
    sys.path.insert(0, str(AAOS))
import cockpit_table as ct  # noqa: E402
import cockpit_rule as cr  # noqa: E402
import cockpit_agent as ca  # noqa: E402
import vhal_form as vf  # noqa: E402
import vhal_map as vm  # noqa: E402
from test_sdv_cockpit import (BOOT_B, SERIAL, FakeClock, FakeDevice, FakeShell, FakeVhal, ran,  # noqa: E402
                              ledger_of, report_of, seqs)

sys.dont_write_bytecode = _saved

T0 = 1765000000            # a hand stamp, epoch seconds as the connector's fake shadow gives them
DIST = "0x11400600"        # an enum, settable; the AVD holds 36
FUEL = "0x11400601"        # an enum, settable; the AVD holds 66
BOOL = "0x11200604"        # a bool, settable; the AVD holds True
LEFT = "0x15600503:0x1"    # a temperature, settable; the Pi 5 boots at 18.5
SPEED = "0x11400605"       # report only
REAR = "0x15600503:0x10"   # report only

# The emulator's replies to `cmd car_service set-property-value`, as a live run on the emulator read them:
# the success line's form, and a refused set's line (that run's refusal of a property no settings row
# holds; its ids here are this test's).
SET_OK = "Property DISTANCE_DISPLAY_UNITS(0x11400600) area ID GLOBAL(0x0) is set to 35 successfully"
SET_ERR = ("Cannot set a property: android.os.ServiceSpecificException: failed to set value for propID: 289408512, "
           "areaID: 0 (code 4)")


# --- desired.json fixtures, the connector's form built by hand ------------------------------------------------------

BOOT = "01234567-89ab-cdef-0123-456789abcdef"
MADE = 1_000_000          # FakeClock's start, in ms: a wish made as the test begins


def dk(desired: Any, desired_ts: Any = T0 + 50, reported_ts: Any = T0 + 10, **more: Any) -> Dict[str, Any]:
    out = {"desired": desired, "desired_ts": desired_ts, "reported_ts": reported_ts}
    out.update(more)
    return out


def doc(keys: Dict[str, Dict[str, Any]], version: int = 1, timestamp: int = T0 + 100, shadow_version: int = 7,
        connection: int = 1) -> Dict[str, Any]:
    """A file of `version`; from version 3 on a wish is made at MADE unless its entry says when."""
    if version >= 3:
        keys = {k: dict({"made": MADE}, **e) for k, e in keys.items()}
    return {**({"boot": BOOT} if version >= 3 else {}), "version": version, "connection": connection,
            "shadow_version": shadow_version, "timestamp": timestamp, "keys": keys}


def raw(d: Any) -> bytes:
    return (json.dumps(d, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii")


def parsed(d: Dict[str, Any], switch: str = cr.DRY) -> "cr.DesiredDoc":
    got, why = cr.parse_desired(raw(d), switch, BOOT)
    assert why is None and got is not None, why
    return got


def never_busy() -> bool:
    return False


def always_busy() -> bool:
    return True


def decide(key: str, d: Optional[Dict[str, Any]], c: Any, state: Optional["cr.KeyState"] = None, switch: str = cr.DRY,
           gate: bool = True, link: bool = True, busy: Callable[[], bool] = never_busy,
           motion: str = cr.STANDS, may_write: bool = True,
           version: int = 1, timestamp: int = T0 + 100, now_ms: int = MADE) -> "cr.Decision":
    keys = {key: d} if d is not None else {}
    the_doc = parsed(doc(keys, version=version, timestamp=timestamp), switch if switch != cr.OFF else cr.DRY)
    return cr.decide(switch, gate, link, ct.BY_KEY[key], the_doc, c, state or cr.KeyState(), busy, lambda: motion, may_write, now_ms)


# --- the parser (row 1) -----------------------------------------------------------------------------------------------

def test_a_version_1_file_of_ck2s_form_is_taken() -> None:
    got = parsed(doc({DIST: dk(35), LEFT: dk(21.5, reported_ts=None), BOOL: dk(False)}))
    assert got.version == 1 and got.timestamp == T0 + 100 and got.shadow_version == 7 and got.connection == 1
    assert set(got.keys) == {DIST, LEFT, BOOL}
    assert got.keys[DIST].desired == 35 and got.keys[DIST].desired_ts == T0 + 50
    assert got.keys[DIST].reported_ts == T0 + 10
    assert got.keys[LEFT].reported_ts is None and type(got.keys[LEFT].desired) is float
    assert got.keys[BOOL].desired is False
    assert not got.keys[DIST].has_reported


def test_a_version_2_file_carries_the_reported_value() -> None:
    got = parsed(doc({DIST: dk(35, reported=36), LEFT: dk(21.5, reported=None)}, version=3))
    assert got.version == 3
    assert got.keys[DIST].has_reported and got.keys[DIST].reported == 36
    assert got.keys[LEFT].has_reported and got.keys[LEFT].reported is None


def test_an_empty_keys_object_is_a_file_with_nothing_wanted() -> None:
    assert parsed(doc({})).keys == {}


def _refused(data: bytes, switch: str = cr.DRY) -> str:
    got, why = cr.parse_desired(data, switch, BOOT)
    assert got is None and why is not None
    assert why in cr.DESIRED_REASONS
    return why


@pytest.mark.parametrize("data,why", [
    (b"x" * (cr.DESIRED_MAX_BYTES + 1), "too-large"),
    (b'{"version": 1}\xc3\xa9', "not-ascii"),
    (b"{", "not-json"),
    (b'{"version": NaN}', "not-json"),
    (raw(doc({LEFT: dk(21.5, reported=1.5)}, version=3)).replace(b"1.5", b"1e999"), "not-json"),   # inf: no number
    (raw(doc({LEFT: dk(21.5, reported=1.5)}, version=3)).replace(b"21.5", b"-1e999"), "not-json"),
    (b'{"version": 1, "version": 1}', "duplicate-key"),
    (b"[]", "not-object"),
    (raw({"version": 1, "connection": 1, "shadow_version": 7, "timestamp": T0, "keys": {}, "extra": 1}), "fields"),
    (raw({"version": 1, "connection": 1, "shadow_version": 7, "keys": {}}), "fields"),
    (raw(doc({}, version=4)), "version"),
    (raw(doc({}, version=0)), "version"),
    (raw(dict(doc({}), version=True)), "version"),
    (raw(dict(doc({}), connection="1")), "field-type"),
    (raw(dict(doc({}), shadow_version=1.5)), "field-type"),
    (raw(dict(doc({}), timestamp=None)), "field-type"),
    (raw(dict(doc({}), timestamp=-1)), "field-type"),
    (raw(dict(doc({}), keys=[])), "field-type"),
    (raw(doc({"0x12345678": dk(1)})), "key"),
    (raw(doc({SPEED: dk(144)})), "key"),
    (raw(doc({REAR: dk(20.0)})), "key"),
    (raw(doc({"cockpit_link": dk("up")})), "key"),
    (raw(doc({DIST: {"desired": 35, "desired_ts": T0}})), "entry-fields"),
    (raw(doc({DIST: dk(35, extra=1)})), "entry-fields"),
    (raw(doc({DIST: dk(35, reported=36)})), "entry-fields"),            # `reported` in a version 1 file
    (raw(doc({DIST: dk(35)}, version=3)), "entry-fields"),             # no `reported` in a version 2 file
    (raw(doc({DIST: dk(35, desired_ts=True)})), "field-type"),
    (raw(doc({DIST: dk(35, desired_ts=1.0)})), "field-type"),
    (raw(doc({DIST: dk(35, reported_ts="x")})), "field-type"),
    (raw(doc({DIST: dk(35, desired_ts=T0 + 101)})), "stamp-order"),   # a desired stamp after the file's timestamp
], ids=lambda v: v if isinstance(v, str) else None)
def test_a_desired_file_not_of_its_form_is_refused_by_its_reason(data: bytes, why: str) -> None:
    assert _refused(data) == why


def test_a_version_1_file_under_apply_is_refused() -> None:
    assert _refused(raw(doc({DIST: dk(35)})), cr.APPLY) == "apply-needs-version-3"
    assert parsed(doc({DIST: dk(35, reported=36)}, version=3), cr.APPLY).version == 3


def test_the_refusal_reasons_hold_no_value() -> None:
    for why in cr.DESIRED_REASONS:
        assert re.fullmatch(r"[a-z0-9-]+", why), why


def test_a_desired_value_of_any_kind_reaches_the_rule_not_the_parser() -> None:
    """Row 4 judges the value: the parser takes a wrong kind so that it is decided `not_allowed`, not held."""
    got = parsed(doc({DIST: dk("35"), FUEL: dk(True), LEFT: dk(21), BOOL: dk(None)}))
    assert got.keys[DIST].desired == "35" and got.keys[LEFT].desired == 21 and got.keys[BOOL].desired is None


# --- the decision table -----------------------------------------------------------------------------------------------

def test_row_11_dry_records_would_apply() -> None:
    d = decide(DIST, dk(35), 36)
    assert d.kind == cr.DECIDED and d.outcome == "would_apply"
    assert d.state.decided_ts == T0 + 50 and d.state.outcome == "would_apply" and d.state.intent is None


def test_row_11_apply_writes_an_intent_and_decides_nothing_yet() -> None:
    d = decide(DIST, dk(35, reported=36), 36, switch=cr.APPLY, version=3)
    assert d.kind == cr.WRITE and d.outcome is None
    assert d.state.intent == cr.Intent(T0 + 50, 35) and d.state.decided_ts is None


def test_row_11_apply_holds_when_it_may_not_write() -> None:
    d = decide(DIST, dk(35, reported=36), 36, switch=cr.APPLY, version=3, may_write=False)
    assert d.kind == cr.HOLD and d.state == cr.KeyState()


@pytest.mark.parametrize("switch", [cr.OFF, "on", "", "APPLY"])
def test_any_switch_but_dry_or_apply_holds(switch: str) -> None:
    d = decide(DIST, dk(35), 36, switch=switch)
    assert d.kind == cr.HOLD and d.state == cr.KeyState()


@pytest.mark.parametrize("gate,link", [(False, True), (True, False), (False, False)])
def test_a_closed_gate_or_a_link_down_holds(gate: bool, link: bool) -> None:
    for switch, version in ((cr.DRY, 1), (cr.APPLY, 3)):
        extra = {"reported": 36} if version == 3 else {}
        d = decide(DIST, dk(35, **extra), 36, switch=switch, gate=gate, link=link, version=version)
        assert d.kind == cr.HOLD and d.state == cr.KeyState()


def test_no_value_read_this_poll_holds() -> None:
    d = decide(DIST, dk(35), None)
    assert d.kind == cr.HOLD


def test_no_desired_document_holds() -> None:
    d = cr.decide(cr.DRY, True, True, ct.BY_KEY[DIST], None, 36, cr.KeyState(), never_busy, lambda: cr.STANDS, True, MADE)
    assert d.kind == cr.HOLD


def test_a_report_only_entry_is_never_decided() -> None:
    the_doc = parsed(doc({DIST: dk(35)}))
    for key in (SPEED, REAR):
        d = cr.decide(cr.DRY, True, True, ct.BY_KEY[key], the_doc, 144 if key == SPEED else 18.5, cr.KeyState(),
                      never_busy, lambda: cr.STANDS, True, MADE)
        assert d.kind == cr.HOLD


def test_an_open_intent_holds_its_key() -> None:
    st = cr.KeyState(intent=cr.Intent(T0 + 50, 35))
    d = decide(DIST, dk(35, desired_ts=T0 + 60, reported=36), 36, state=st, switch=cr.APPLY, version=3)
    assert d.kind == cr.HOLD and d.state == st


def test_row_2_a_key_not_in_the_file_is_nothing() -> None:
    d = decide(DIST, None, 36)
    assert d.kind == cr.NOTHING and d.state == cr.KeyState()


@pytest.mark.parametrize("decided", [T0 + 50, T0 + 51])
def test_row_3_a_stamp_already_decided_is_nothing(decided: int) -> None:
    st = cr.KeyState(decided_ts=decided, outcome="would_apply")
    d = decide(DIST, dk(35), 36, state=st)
    assert d.kind == cr.NOTHING and d.state == st


def test_row_3_a_newer_stamp_is_decided_again() -> None:
    st = cr.KeyState(decided_ts=T0 + 49, outcome="would_apply")
    d = decide(DIST, dk(35), 36, state=st)
    assert d.kind == cr.DECIDED and d.state.decided_ts == T0 + 50


def test_row_3_another_value_under_the_decided_stamp_is_decided() -> None:
    """The stamps are whole seconds: a second write of the key in the second of the first is a new wish, decided once."""
    first = decide(DIST, dk(35), 36).state
    d = decide(DIST, dk(999), 36, state=first)
    assert (d.kind, d.outcome, d.state.decided_ts) == (cr.DECIDED, "out_of_range", T0 + 50)
    again = decide(DIST, dk(999), 36, state=d.state)
    assert again.kind == cr.NOTHING and again.state == d.state
    back, problems = cr.parse_state(cr.encode_state({DIST: d.state}))
    assert problems == [] and back == {DIST: d.state}
    assert decide(DIST, dk(35, desired_ts=T0 + 49), 36, state=d.state).kind == cr.NOTHING


def test_row_3_another_value_under_the_stamp_of_an_applied_write_is_written() -> None:
    """The write 1 of the second is applied by its read-back; write 2 of that second is an intent of its own."""
    wrote = decide(DIST, dk(35, reported=36), 36, switch=cr.APPLY, version=3)
    assert wrote.kind == cr.WRITE and wrote.state.intent is not None
    st = cr.decided(wrote.state, wrote.state.intent.desired_ts, "applied", wrote.state.intent.value)
    d = decide(DIST, dk(36, reported=35), 35, state=st, switch=cr.APPLY, version=3)
    assert d.kind == cr.WRITE and d.state.intent == cr.Intent(T0 + 50, 36)


def test_the_value_mark_tells_types_apart_and_takes_any_json_value() -> None:
    values: List[Any] = [17, 17.0, True, None, "17", "\u00e9", [], {}]
    marks = [cr.value_mark(v) for v in values]
    assert len(set(marks)) == len(marks) and cr.value_mark([1]) == cr.value_mark([[2]])


def test_row_3_reads_the_stamp_not_the_documents_version() -> None:
    """A shadow made anew starts its version again: a new stamp under a low version is decided, an old stamp under a
    high version is not."""
    st = cr.KeyState(decided_ts=T0 + 50, outcome="would_apply")
    low = parsed(doc({DIST: dk(35, desired_ts=T0 + 90)}, shadow_version=1))
    d = cr.decide(cr.DRY, True, True, ct.BY_KEY[DIST], low, 36, st, never_busy, lambda: cr.STANDS, True, MADE)
    assert d.kind == cr.DECIDED and d.state.decided_ts == T0 + 90
    high = parsed(doc({DIST: dk(35, desired_ts=T0 + 50)}, shadow_version=10 ** 9))
    d = cr.decide(cr.DRY, True, True, ct.BY_KEY[DIST], high, 36, st, never_busy, lambda: cr.STANDS, True, MADE)
    assert d.kind == cr.NOTHING


@pytest.mark.parametrize("key,value", [(DIST, "35"), (DIST, True), (DIST, 35.0), (BOOL, 1), (BOOL, "true"),
                                       (LEFT, 21), (LEFT, "21.5"), (LEFT, True), (DIST, None), (DIST, [35])])
def test_row_4_a_value_not_of_the_keys_kind_is_not_allowed(key: str, value: Any) -> None:
    d = decide(key, dk(value), 36 if key == DIST else (True if key == BOOL else 18.5))
    assert d.kind == cr.DECIDED and d.outcome == "not_allowed" and d.state.decided_ts == T0 + 50


@pytest.mark.parametrize("value", [17.5, 18.0, 28.5, 32.0, 32.5])
def test_row_4_a_temperature_from_the_pi5s_bottom_to_its_top_is_in_range(value: float) -> None:
    d = decide(LEFT, dk(value), 18.5)
    assert d.kind == cr.DECIDED and d.outcome == "would_apply"


@pytest.mark.parametrize("key,value", [(DIST, 34), (DIST, 0x43), (FUEL, 0x43), (DIST, -1), (DIST, 2 ** 40),
                                       (LEFT, 21.25), (LEFT, 21.4), (LEFT, 17.0), (LEFT, 33.0), (LEFT, 16.5), (LEFT, 32.75), (LEFT, 0.0)])
def test_row_4_a_value_outside_the_tables_set_is_out_of_range_never_rounded(key: str, value: Any) -> None:
    d = decide(key, dk(value), 36 if key in (DIST, FUEL) else 18.5)
    assert d.kind == cr.DECIDED and d.outcome == "out_of_range"


def test_row_4_comes_before_the_ttl() -> None:
    d = decide(DIST, dk(99, desired_ts=T0), 36, timestamp=T0 + cr.TTL_S + 1)
    assert d.outcome == "out_of_range"


def test_row_5_a_desired_value_older_than_the_ttl_expired() -> None:
    d = decide(DIST, dk(35, desired_ts=T0, reported_ts=T0 - 10), 36, timestamp=T0 + cr.TTL_S + 1)
    assert d.kind == cr.DECIDED and d.outcome == "expired" and d.state.decided_ts == T0


def test_row_5_a_value_exactly_the_ttl_old_is_not_expired() -> None:
    d = decide(DIST, dk(35, desired_ts=T0, reported_ts=T0 - 10), 36, timestamp=T0 + cr.TTL_S)
    assert d.outcome == "would_apply"


def test_a_wish_is_valid_for_ten_minutes() -> None:
    """The README says it too."""
    assert cr.TTL_S == 600


@pytest.mark.parametrize("now_ms,outcome", [(MADE, "would_apply"), (MADE + 600_000, "would_apply"), (MADE + 600_001, "expired")])
def test_row_5_counts_from_when_the_wish_was_made_not_by_the_files_time(now_ms: int, outcome: str) -> None:
    for made, now in ((MADE, now_ms), (-300_000, now_ms - MADE - 300_000)):          # made before this host's boot too
        assert decide(DIST, dk(35, reported=36, made=made), 36, version=3, now_ms=now).outcome == outcome


def test_a_time_ahead_of_the_clock_is_no_usable_time() -> None:
    far = dk(35, reported=36, made=MADE + cr.MADE_AHEAD_MS + 1)
    assert decide(DIST, far, 36, switch=cr.APPLY, version=3).kind == cr.HOLD
    assert decide(DIST, far, 36, switch=cr.APPLY, version=3, motion=cr.MOVES).outcome == "not_standing"
    assert decide(DIST, dk(35, reported=36, made=MADE + cr.MADE_AHEAD_MS), 36, switch=cr.APPLY, version=3).kind == cr.WRITE


WAITS: Dict[str, Dict[str, Any]] = {
    "reported-stamp": {}, "gate": {"gate": False}, "link": {"link": False}, "value": {"c": None}, "may-write": {"may_write": False},
    "intent": {"state": cr.KeyState(intent=cr.Intent(T0 + 40, 36))}}


@pytest.mark.parametrize("why", WAITS)
def test_a_wish_that_would_wait_is_refused_for_good_once_the_car_does_not_stand_or_its_time_is_over(why: str) -> None:
    kw = dict(WAITS[why])
    c = kw.pop("c", 36)
    d = dk(35, reported=36, reported_ts=None if why == "reported-stamp" else T0 + 10)
    assert decide(DIST, d, c, switch=cr.APPLY, version=3, **kw).kind == cr.HOLD
    for outcome, more in (("not_standing", {"motion": cr.MOVES}), ("expired", {"now_ms": MADE + 600_001})):
        got = decide(DIST, d, c, switch=cr.APPLY, version=3, **dict(kw, **more))
        assert (got.kind, got.outcome, got.state.intent) == (cr.DECIDED, outcome, None)
        assert decide(DIST, d, 36, switch=cr.APPLY, version=3, state=got.state).kind == cr.NOTHING          # at the next stop


@pytest.mark.parametrize("d", [dk(35, desired_ts=T0 + 50, reported=36), dk(36, desired_ts=T0 + 49, reported=36)], ids=["its-own", "an-older"])
def test_a_write_in_flight_waits_for_its_read_back_also_while_the_car_drives(d: Dict[str, Any]) -> None:
    st = cr.KeyState(intent=cr.Intent(T0 + 50, 35))
    got = decide(DIST, d, None, switch=cr.APPLY, version=3, state=st, motion=cr.MOVES, now_ms=MADE + 700_000)
    assert got.kind == cr.HOLD and got.state == st


@pytest.mark.parametrize("made", [None, 1.0, True, "1", 2 ** 63])
def test_a_file_with_no_whole_time_of_a_wish_is_refused(made: Any) -> None:
    assert _refused(raw(doc({DIST: dk(35, reported=36, made=made)}, version=3))) == "field-type"
    entry = dk(35, reported=36, made=1)
    del entry["made"]
    whole = doc({}, version=3)
    whole["keys"][DIST] = entry
    assert _refused(raw(whole)) == "entry-fields"


def test_row_7_a_null_reported_stamp_holds() -> None:
    d = decide(DIST, dk(35, reported_ts=None), 36)
    assert d.kind == cr.HOLD and d.state == cr.KeyState()


def test_row_7_a_pending_local_change_supersedes() -> None:
    st = cr.KeyState(pend=cr.Pend(T0 + 10, None))
    d = decide(DIST, dk(35, reported_ts=T0 + 20), 36, state=st)
    assert d.kind == cr.DECIDED and d.outcome == "superseded_local" and d.state.pend == cr.Pend(T0 + 10, None)


def test_row_7_before_ck3c_a_version_1_file_never_confirms() -> None:
    st = cr.KeyState(pend=cr.Pend(T0 + 10, None))
    d = decide(DIST, dk(35, reported_ts=T0 + 40), 36, state=st)
    assert d.outcome == "superseded_local" and d.state.pend is not None


def test_row_7_confirmed_by_the_value_and_a_newer_stamp() -> None:
    st = cr.KeyState(pend=cr.Pend(T0 + 10, 35))
    d = decide(DIST, dk(35, desired_ts=T0 + 50, reported_ts=T0 + 40, reported=36), 36, state=st, version=3)
    # the shadow holds the car's value (36) with a stamp newer than the one held at the change: pending ends
    assert d.state.pend is None and d.outcome == "would_apply"


def test_row_7_a_newer_stamp_of_another_value_does_not_confirm() -> None:
    st = cr.KeyState(pend=cr.Pend(T0 + 10, 35))
    d = decide(DIST, dk(35, desired_ts=T0 + 50, reported_ts=T0 + 40, reported=35), 36, state=st, version=3)
    assert d.outcome == "superseded_local" and d.state.pend == cr.Pend(T0 + 10, 35)


def test_row_7_the_same_stamp_does_not_confirm() -> None:
    st = cr.KeyState(pend=cr.Pend(T0 + 10, 36))
    d = decide(DIST, dk(35, desired_ts=T0 + 50, reported_ts=T0 + 10, reported=36), 36, state=st, version=3)
    assert d.outcome == "superseded_local" and d.state.pend is not None


def test_row_7_a_pend_held_with_no_stamp_is_confirmed_by_any_stamp_and_the_value() -> None:
    st = cr.KeyState(pend=cr.Pend(None, None))
    d = decide(DIST, dk(35, desired_ts=T0 + 50, reported_ts=T0 + 40, reported=36), 36, state=st, version=3)
    assert d.state.pend is None and d.outcome == "would_apply"


@pytest.mark.parametrize("held", [cr.Pend(None, None), cr.Pend(T0 + 10, 35)])
def test_a_pend_is_confirmed_by_a_file_whose_desired_stamp_is_already_decided(held: "cr.Pend") -> None:
    """Rows 2 and 3: the confirmation comes before the once-only row, so a pend follows the car's report whatever
    the row decided."""
    st = cr.KeyState(decided_ts=T0 + 50, outcome="would_apply", pend=held)
    d = decide(DIST, dk(35, desired_ts=T0 + 50, reported_ts=T0 + 40, reported=36), 36, state=st, version=3)
    assert d.kind == cr.NOTHING and d.state.pend is None and d.state.decided_ts == T0 + 50
    d = decide(DIST, dk(35, desired_ts=T0 + 50, reported_ts=T0 + 40, reported=34), 36, state=st, version=3)
    assert d.kind == cr.NOTHING and d.state.pend == held        # a reported value that is not the car's: no confirmation


def test_a_confirmation_needs_a_value_of_one_type() -> None:
    assert not cr.pend_confirmed(cr.Pend(None, None), parsed(doc({BOOL: dk(False, reported=1)}, version=3)).keys[BOOL],
                                 True)
    assert cr.pend_confirmed(cr.Pend(None, None), parsed(doc({BOOL: dk(False, reported=True)}, version=3)).keys[BOOL],
                             True)


@pytest.mark.parametrize("desired_ts,reported_ts,outcome", [
    (T0 + 50, T0 + 50, "superseded_local"),     # a tie goes to the car
    (T0 + 50, T0 + 60, "superseded_local"),     # the car's report reached the service after the cloud's write
    (T0 + 50, T0 + 49, "would_apply"),          # the cloud's write came after the car's last report
])
def test_row_9_the_stamps_with_local_winning_a_tie(desired_ts: int, reported_ts: int, outcome: str) -> None:
    d = decide(DIST, dk(35, desired_ts=desired_ts, reported_ts=reported_ts), 36)
    assert d.outcome == outcome


def test_row_10_a_scenario_running_refuses_and_is_decided() -> None:
    d = decide(DIST, dk(35), 36, busy=always_busy)
    assert d.kind == cr.DECIDED and d.outcome == "busy_scenario" and d.state.decided_ts == T0 + 50


def test_row_10_comes_after_the_stamps_and_the_query_is_made_only_when_reached() -> None:
    asked: List[int] = []

    def busy() -> bool:
        asked.append(1)
        return True

    assert decide(DIST, dk(35, reported_ts=T0 + 60), 36, busy=busy).outcome == "superseded_local"
    assert decide(DIST, dk(99), 36, busy=busy).outcome == "out_of_range"
    assert decide(DIST, dk(35, reported_ts=None), 36, busy=busy).kind == cr.HOLD
    assert asked == []
    assert decide(DIST, dk(35), 36, busy=busy).outcome == "busy_scenario"
    assert asked == [1]


def test_row_6_a_car_that_moves_refuses_and_is_decided_once() -> None:
    for switch, version, extra in ((cr.DRY, 1, {}), (cr.APPLY, 3, {"reported": 36})):
        d = decide(DIST, dk(35, **extra), 36, switch=switch, version=version, motion=cr.MOVES)
        assert (d.kind, d.outcome, d.state.intent, d.state.decided_ts) == (cr.DECIDED, "not_standing", None, T0 + 50)
        again = decide(DIST, dk(35, **extra), 36, state=d.state, switch=switch, version=version)          # it stands now
        assert again.kind == cr.NOTHING
    assert decide(DIST, dk(36), 36, motion=cr.MOVES).outcome == "not_standing"           # before the same value
    assert decide(DIST, dk(35), 36, busy=always_busy, motion=cr.MOVES).outcome == "not_standing"
    assert decide(DIST, dk(99), 36, motion=cr.MOVES).outcome == "out_of_range"


def test_row_7_a_car_nobody_can_tell_of_holds_the_wish_until_its_time_is_over() -> None:
    for switch, version, extra in ((cr.DRY, 1, {}), (cr.APPLY, 3, {"reported": 36})):
        d = decide(DIST, dk(35, **extra), 36, switch=switch, version=version, motion=cr.UNKNOWN)
        assert (d.kind, d.outcome, d.state) == (cr.HOLD, None, cr.KeyState())
    assert decide(DIST, dk(35, reported=36), 36, version=3, motion=cr.UNKNOWN, now_ms=MADE + 600_001).outcome == "expired"


@pytest.mark.parametrize("speed, gear, word, until", [
    ((0, 5900), (1, 5500), cr.STANDS, 5500), ((0.0, 5400), (0, 5500), cr.STANDS, 5400), ((-0.0, 5400), (-1, 5500), cr.STANDS, 5400),
    ((0.01, 5400), (1, 5500), cr.MOVES, 5400), ((-3, 5400), None, cr.MOVES, 5400),
    ((0, 4999), (1, 5500), cr.UNKNOWN, None), ((50, 4999), (1, 5500), cr.UNKNOWN, None), ((0, 5500), (1, 4999), cr.UNKNOWN, None),
    (None, (1, 5500), cr.UNKNOWN, None), ((0, 5500), None, cr.UNKNOWN, None), ((False, 5500), (1, 5500), cr.UNKNOWN, None),
    (("0", 5500), (1, 5500), cr.UNKNOWN, None), ((None, 5500), (1, 5500), cr.UNKNOWN, None), ((float("nan"), 5500), (1, 5500), cr.UNKNOWN, None),
])
def test_only_a_fresh_speed_of_0_beside_a_fresh_gear_stands(speed: Any, gear: Any, word: str, until: Optional[int]) -> None:
    seen = [None if v is None else cr.Seen(*v) for v in (speed, gear)]
    got = cr.car_motion(seen[0], seen[1], 5000.0)
    assert got[0] == word and got[1] == (until if until is not None else 5000)


def test_row_11_a_desired_value_equal_to_the_cars_is_same_with_no_write() -> None:
    for switch, version in ((cr.DRY, 1), (cr.APPLY, 3)):
        extra = {"reported": 35} if version == 3 else {}
        d = decide(DIST, dk(35, **extra), 35, switch=switch, version=version)
        assert d.kind == cr.DECIDED and d.outcome == "same" and d.state.intent is None


def test_row_11_compares_the_type_too() -> None:
    d = decide(LEFT, dk(21.0), 21.0)
    assert d.outcome == "same"
    d = decide(BOOL, dk(False), False)
    assert d.outcome == "same"


# --- the pending mark and the read-back -------------------------------------------------------------------------------

def test_a_local_change_sets_the_pend_once_with_what_the_file_showed() -> None:
    entry = parsed(doc({DIST: dk(35, reported_ts=T0 + 10, reported=36)}, version=3)).keys[DIST]
    st = cr.note_local_change(cr.KeyState(), entry)
    assert st.pend == cr.Pend(T0 + 10, 36)
    later = parsed(doc({DIST: dk(35, reported_ts=T0 + 30, reported=34)}, version=3)).keys[DIST]
    assert cr.note_local_change(st, later).pend == cr.Pend(T0 + 10, 36)     # further changes leave it as set
    assert cr.note_local_change(cr.KeyState(), None).pend == cr.Pend(None, None)
    v1 = parsed(doc({DIST: dk(35, reported_ts=T0 + 10)})).keys[DIST]
    assert cr.note_local_change(cr.KeyState(), v1).pend == cr.Pend(T0 + 10, None)


@pytest.mark.parametrize("before,c,polls,outcome", [
    (36, 35, 0, "applied"),
    (36, 36, 0, None),
    (36, 36, cr.APPLY_CONFIRM_POLLS - 1, None),
    (36, 36, cr.APPLY_CONFIRM_POLLS, "apply_failed"),
    (36, 35, cr.APPLY_CONFIRM_POLLS, "applied"),
    (36, None, cr.APPLY_CONFIRM_POLLS + 5, None),        # no value read: the window waits
    (36, 34, 0, "superseded_local"),                     # a third value: a local change during the apply
    (None, 35, 0, "applied"),                             # a restart: equal to the intent's value
    (None, 36, 0, "apply_failed"),                        # a restart: anything else
    (None, 34, 0, "apply_failed"),
])
def test_the_read_back(before: Any, c: Any, polls: int, outcome: Optional[str]) -> None:
    assert cr.readback(cr.Intent(T0 + 50, 35), before, c, polls) == outcome


def test_the_read_back_compares_the_type() -> None:
    assert cr.readback(cr.Intent(T0 + 50, True), False, True, 0) == "applied"
    assert cr.readback(cr.Intent(T0 + 50, 21.0), 18.5, 21.0, 0) == "applied"


def test_the_confirmation_window_is_two_later_polls() -> None:
    assert cr.APPLY_CONFIRM_POLLS == 2


def test_decided_clears_the_intent() -> None:
    st = cr.decided(cr.KeyState(intent=cr.Intent(T0 + 50, 35), pend=cr.Pend(None, None)), T0 + 50, "applied", 35)
    assert st == cr.KeyState(decided_ts=T0 + 50, outcome="applied", pend=cr.Pend(None, None), intent=None,
                             decided_sha256=cr.value_mark(35))


# --- the set's command line -------------------------------------------------------------------------------------------

@pytest.mark.parametrize("key,value,line", [
    (DIST, 35, "cmd car_service set-property-value 0x11400600 0 35"),
    ("0x1140050e", 48, "cmd car_service set-property-value 0x1140050e 0 48"),
    (BOOL, False, "cmd car_service set-property-value 0x11200604 0 false"),
    (BOOL, True, "cmd car_service set-property-value 0x11200604 0 true"),
    (LEFT, 22.5, "cmd car_service set-property-value 0x15600503 1 22.5"),
    ("0x15600503:0x4", 21.0, "cmd car_service set-property-value 0x15600503 4 21.0"),
    ("0x15600503:0x4", 17.5, "cmd car_service set-property-value 0x15600503 4 17.5"),
])
def test_the_sets_command_line_for_each_kind(key: str, value: Any, line: str) -> None:
    assert cr.set_command(ct.BY_KEY[key], value) == line


def _first_value(entry: ct.Entry) -> Any:
    return {"enum": lambda: entry.allowed[0], "bool": lambda: True, "temp": lambda: 17.5}[entry.kind]()


@pytest.mark.parametrize("entry", [e for e in ct.ENTRIES if e.settable], ids=lambda e: e.key)
def test_the_set_command_for_every_settable_key(entry: ct.Entry) -> None:
    line = cr.set_command(entry, _first_value(entry))
    assert line.startswith("cmd car_service set-property-value 0x%08x %d " % (entry.prop_id, entry.area))


@pytest.mark.parametrize("entry", [e for e in ct.ENTRIES if not e.settable], ids=lambda e: e.key)
def test_no_set_command_for_any_report_only_key(entry: ct.Entry) -> None:
    with pytest.raises(ValueError):
        cr.set_command(entry, _first_value(entry))


@pytest.mark.parametrize("key,value", [(SPEED, 144), (REAR, 20.0), ("0x15600503:0x20", 20.0),
                                       ("0x15600503:0x40", 20.0), (DIST, 34), (DIST, True), (LEFT, 21.25), (BOOL, 1)])
def test_no_set_for_a_report_only_key_or_a_value_the_table_does_not_allow(key: str, value: Any) -> None:
    with pytest.raises(ValueError):
        cr.set_command(ct.BY_KEY[key], value)


# --- downlink.json and outcome.json -----------------------------------------------------------------------------------

def test_downlink_json_round_trips() -> None:
    states = {DIST: cr.KeyState(T0 + 50, "applied", cr.Pend(T0 + 10, 36), None, 4),
              LEFT: cr.KeyState(None, None, None, cr.Intent(T0 + 60, 21.5)),
              BOOL: cr.KeyState(T0 + 70, "same", cr.Pend(None, None), None),
              FUEL: cr.KeyState(seq=2)}
    data = cr.encode_state(states)
    assert json.loads(data)["keys"][DIST]["seq"] == 4 and json.loads(data)["keys"][FUEL]["seq"] == 2
    assert data.endswith(b"\n") and data.decode("ascii")
    back, problems = cr.parse_state(data)
    assert problems == [] and back == states
    assert cr.parse_state(cr.encode_state({}))[0] == {}


def test_downlink_json_leaves_out_a_key_with_nothing_to_keep() -> None:
    assert json.loads(cr.encode_state({DIST: cr.KeyState()}))["keys"] == {}


def _state_doc(entry: Dict[str, Any], key: str = DIST) -> bytes:
    return raw({"version": cr.STATE_VERSION, "keys": {key: entry}})


GOOD = {"decided_ts": T0, "outcome": "would_apply", "pend": None, "intent": None, "seq": 3}


@pytest.mark.parametrize("data", [
    b"{",
    b"[]",
    raw({"version": 2, "keys": {}}),
    raw({"version": 1}),
    raw({"version": 1, "keys": {}, "extra": 1}),
    _state_doc(GOOD, key=SPEED),
    _state_doc(GOOD, key="0x12345678"),
    _state_doc(dict(GOOD, outcome="nope")),
    _state_doc(dict(GOOD, outcome=None)),
    _state_doc(dict(GOOD, decided_ts=None)),
    _state_doc(dict(GOOD, decided_ts=True)),
    _state_doc(dict(GOOD, decided_ts=-1)),
    _state_doc({"decided_ts": T0, "outcome": "same", "pend": None}),
    _state_doc({"decided_ts": T0, "outcome": "same", "pend": None, "intent": None}),     # no seq
    _state_doc(dict(GOOD, decided_sha256="0" * 63)),
    _state_doc(dict(GOOD, decided_sha256=None)),
    _state_doc(dict(GOOD, decided_ts=None, outcome=None, decided_sha256="0" * 64)),
    _state_doc(dict(GOOD, seq=-1)),
    _state_doc(dict(GOOD, seq=True)),
    _state_doc(dict(GOOD, seq=None)),
    _state_doc(dict(GOOD, seq=1.0)),
    _state_doc(dict(GOOD, pend={"reported_ts": T0})),
    _state_doc(dict(GOOD, pend={"reported_ts": "x", "reported": None})),
    _state_doc(dict(GOOD, pend={"reported_ts": T0, "reported": "36"})),
    _state_doc(dict(GOOD, intent={"desired_ts": T0, "value": 34})),          # a value the table does not allow
    _state_doc(dict(GOOD, intent={"desired_ts": T0, "value": True})),
    _state_doc(dict(GOOD, intent={"desired_ts": T0})),
    _state_doc(dict(GOOD, intent={"desired_ts": None, "value": 35})),
    b'{"version": 1, "keys": {}}\xc3\xa9',
])
def test_downlink_json_not_of_its_form_is_refused(data: bytes) -> None:
    back, problems = cr.parse_state(data)
    assert back is None and problems


def test_downlink_json_of_its_form_is_taken_with_its_seq() -> None:
    assert cr.parse_state(_state_doc(GOOD)) == ({DIST: cr.KeyState(T0, "would_apply", None, None, 3)}, [])


def test_outcome_json_names_the_value_decided_by_its_mark() -> None:
    first, second = (json.loads(cr.encode_outcome({DIST: cr.decided(cr.KeyState(), T0, "applied", v)}))["keys"][DIST] for v in (35, 36))
    assert first == {"desired_ts": T0, "outcome": "applied", "value_sha256": cr.value_mark(35)}
    assert first != second


def test_outcome_json_of_a_state_with_no_mark_holds_the_stamp_and_the_outcome_only() -> None:
    states = {DIST: cr.KeyState(T0 + 50, "would_apply", cr.Pend(T0 + 10, 36), None),
              LEFT: cr.KeyState(None, None, None, cr.Intent(T0 + 60, 21.5)),
              BOOL: cr.KeyState(T0 + 70, "superseded_local", None, None)}
    out = json.loads(cr.encode_outcome(states))
    assert out == {"version": cr.OUTCOME_VERSION,
                   "keys": {DIST: {"desired_ts": T0 + 50, "outcome": "would_apply"},
                            BOOL: {"desired_ts": T0 + 70, "outcome": "superseded_local"}}}


def test_the_outcomes_are_the_spec_reasons_and_four_of_its_own() -> None:
    assert set(cr.OUTCOMES) == {"applied", "same", "would_apply", "superseded_local", "not_allowed", "out_of_range",
                                "expired", "apply_failed", "busy_scenario", "not_standing"}


def test_the_rule_imports_the_standard_library_and_cockpit_table_only() -> None:
    tree = ast.parse((AAOS / "cockpit_rule.py").read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            mods = [a.name.split(".")[0] for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            mods = [(node.module or "").split(".")[0]]
        else:
            continue
        for m in mods:
            assert m in sys.stdlib_module_names or m == "cockpit_table", m
        for m in mods:
            assert m not in ("os", "subprocess", "socket", "pathlib", "io", "shutil", "time"), m


def test_the_new_files_are_lf_only_and_ascii() -> None:
    for p in (AAOS / "cockpit_rule.py", Path(__file__)):
        data = p.read_bytes()
        assert b"\r" not in data and data.decode("ascii"), p


# --- the agent: fakes -------------------------------------------------------------------------------------------------

class SetShell(FakeShell):
    """The read side's fake shell that also answers `cmd car_service set-property-value P A V` from the device's set
    mode, and logs every set it is sent."""

    def send(self, line: str) -> None:
        dev = self.dev
        assert isinstance(dev, SetDevice)
        dev.events.append("send")
        dev.apply_lagged()
        if "cmd car_service" in line:
            dev.clock.t += dev.shell_slow_s
        parts = ran(line, dev.clock.t)
        rest = []
        for part in parts:
            if part.startswith("cmd car_service set-property-value "):
                dev.sets.append(part)
                rest.append("echo " + dev.answer_set(part))
            else:
                rest.append(part)
        super().send("; ".join(rest) + "\n")
        # the line logged is the one the agent sent, not the rewritten one
        dev.sent[-1] = line


class SetDevice(FakeDevice):
    def __init__(self, vhal: Optional[FakeVhal] = None, clock: Optional[FakeClock] = None) -> None:
        super().__init__(vhal, clock)
        self.sets: List[str] = []
        self.events: List[str] = []
        self.mode = "ok"            # ok | refuse | lag | third
        self.lag = 0
        self.shell_slow_s = 0.0     # how long the line of a set waits before the device's shell runs it
        self.third: Any = None
        self._lagged: List[Tuple[int, str, Any]] = []

    def open_shell(self) -> FakeShell:
        self._c("open_shell")
        sh = SetShell(self.vhal, self)
        self.shells.append(sh)
        return sh

    def answer_set(self, part: str) -> str:
        _cmd, _svc, _verb, prop, area, text = part.split()
        key = ct.key_of(int(prop, 16), int(area))
        e = ct.BY_KEY[key]
        value: Any = {"true": True, "false": False}[text] if e.kind == "bool" else (
            float(text) if e.kind == "temp" else int(text))
        if self.mode == "refuse":
            return SET_ERR
        if self.mode == "third":
            self.vhal.values[key] = self.third
        elif self.mode == "lag":
            self._lagged.append((self.lag, key, value))
        else:
            self.vhal.values[key] = value
        return SET_OK

    def apply_lagged(self) -> None:
        keep = []
        for n, key, value in self._lagged:
            if n <= 0:
                self.vhal.values[key] = value
            else:
                keep.append((n - 1, key, value))
        self._lagged = keep


class Check:
    """The agent's own scenario check over a fake /proc; it counts its calls."""

    def __init__(self, proc: Path) -> None:
        self.calls = 0
        self.check = ca.ScenarioCheck(proc, own_pid=1)

    def __call__(self) -> bool:
        self.calls += 1
        return self.check()


def fake_proc(root: Path, cmdlines: Dict[int, List[str]]) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    for pid, argv in cmdlines.items():
        (root / str(pid)).mkdir()
        (root / str(pid) / "cmdline").write_bytes(b"\0".join(a.encode("ascii") for a in argv) + b"\0")
    (root / "self").mkdir(exist_ok=True)
    return root


def write_desired(tmp_path: Path, d: Any) -> None:
    (tmp_path / "desired").mkdir(exist_ok=True)
    data = d if isinstance(d, bytes) else raw(d)
    new = tmp_path / "desired" / "new"          # renamed into place as the connector does, so that two writes of one clock tick differ
    new.write_bytes(data)
    new.replace(tmp_path / "desired" / cr.DESIRED_FILE)


def accounted(tmp_path: Path, states: Optional[Dict[str, "cr.KeyState"]] = None) -> bytes:
    """downlink.json as a dry agent leaves it once every value the ledger holds has been accounted for and confirmed:
    each settable key's ledger sequence number, no pend; `states` gives a key's other fields (its seq is the
    ledger's)."""
    ledger = json.loads((tmp_path / "state" / ca.LEDGER_FILE).read_text(encoding="ascii"))["props"]
    keys = {k: cr.KeyState(seq=e["seq"]) for k, e in ledger.items() if k in cr.SETTABLE}
    for k, st in (states or {}).items():
        keys[k] = cr.KeyState(st.decided_ts, st.outcome, st.pend, st.intent, keys[k].seq)
    data = cr.encode_state(keys)
    (tmp_path / "state" / cr.DOWNLINK_FILE).write_bytes(data)
    return data


def settle(tmp_path: Path, vhal: Optional[FakeVhal] = None, clock: Optional[FakeClock] = None,
           with_downlink: bool = True) -> Tuple[FakeVhal, FakeClock]:
    """One poll of an agent with the switch off: the ledger and the report hold the AVD's values; with_downlink, a
    downlink.json that has accounted for them (accounted()), so nothing is a local change or pending for the next
    agent on the same state directory."""
    dev = FakeDevice(vhal, clock)
    for d in ("state", "report", "desired"):
        (tmp_path / d).mkdir(exist_ok=True)
    agent = ca.Agent(dev, dev.clock, lambda m: None, state_dir=tmp_path / "state", report_dir=tmp_path / "report")
    agent.poll()
    agent.close()
    if with_downlink:
        accounted(tmp_path)
    return dev.vhal, dev.clock


class Motion:
    """car_motion.CarMotion's word, given by hand."""

    def __init__(self, parked: bool = False) -> None:
        self.clock: Any = None
        self.parked = parked
        self.said: Tuple[str, float] = (cr.UNKNOWN, 0.0)

    def stands(self, ahead_s: float) -> None:
        self.said = (cr.STANDS, (self.clock.monotonic() + ahead_s) * 1000)

    def moves(self) -> None:
        self.said = (cr.MOVES, float("inf"))

    def unknown(self) -> None:
        self.said = (cr.UNKNOWN, 0.0)

    def word(self) -> Tuple[str, float]:
        now = self.clock.monotonic() * 1000
        if self.parked:
            return cr.STANDS, now + 1000
        return (self.said[0], min(self.said[1], now + 1000)) if self.said[1] >= now else (cr.UNKNOWN, now)


def agent_with(tmp_path: Path, switch: str, dev: Optional[SetDevice] = None, proc: Optional[Path] = None,
               settled: bool = True, check: Optional[Check] = None,
               motion: Optional["Motion"] = None) -> Tuple["ca.Agent", SetDevice, List[str], Check]:
    """An agent beside a car that stands, or that does what `motion` says."""
    if dev is None:
        vhal, clock = settle(tmp_path) if settled else (None, None)
        dev = SetDevice(vhal, clock)
    for d in ("state", "report", "desired"):
        (tmp_path / d).mkdir(exist_ok=True)
    logs: List[str] = []
    check = check if check is not None else Check(proc if proc is not None else fake_proc(tmp_path / "proc", {}))
    agent = ca.Agent(dev, dev.clock, logs.append, state_dir=tmp_path / "state", report_dir=tmp_path / "report",
                     downlink=switch, desired_dir=tmp_path / "desired", scenario=check,
                     motion=motion if motion is not None else Motion(parked=True))
    agent.boot = BOOT
    if agent.motion.clock is None:
        agent.motion.clock = dev.clock
    return agent, dev, logs, check


@pytest.fixture
def v2_writer() -> None:
    """The connector writes desired.json's version 2, so `apply` may start: asserted, not patched."""
    assert cr.CONNECTOR_DESIRED_VERSION == 3


def outcome_of(tmp_path: Path) -> Dict[str, Any]:
    return json.loads((tmp_path / "report" / cr.OUTCOME_FILE).read_text(encoding="ascii"))


def downlink_of(tmp_path: Path) -> Dict[str, Any]:
    return json.loads((tmp_path / "state" / cr.DOWNLINK_FILE).read_text(encoding="ascii"))


def decision_of(tmp_path: Path, key: str) -> Dict[str, Any]:
    """The key's entry in outcome.json without the value's mark."""
    return {k: v for k, v in outcome_of(tmp_path)["keys"][key].items() if k != "value_sha256"}


def outcomes(tmp_path: Path) -> Dict[str, str]:
    return {k: e["outcome"] for k, e in outcome_of(tmp_path)["keys"].items()}


def v2(keys: Dict[str, Dict[str, Any]], **kw: Any) -> Dict[str, Any]:
    return doc(keys, version=3, **kw)


def want(value: Any, reported: Any, **kw: Any) -> Dict[str, Any]:
    return dk(value, reported=reported, **kw)


# --- the switch -------------------------------------------------------------------------------------------------------

def test_the_default_switch_is_off_and_off_opens_no_desired_file(tmp_path: Path,
                                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    opened: List[Any] = []
    real = ca.read_desired

    def spy_read(d: Path) -> Tuple[Optional[bytes], Optional[str]]:
        opened.append(d)
        return real(d)

    monkeypatch.setattr(ca, "read_desired", spy_read)
    write_desired(tmp_path, doc({DIST: dk(35)}))
    vhal, clock = settle(tmp_path, with_downlink=False)
    dev = SetDevice(vhal, clock)
    check = Check(tmp_path / "no-proc")
    for switch in (None, cr.OFF):
        kw: Dict[str, Any] = {} if switch is None else {"downlink": switch, "desired_dir": tmp_path / "desired",
                                                         "scenario": check}
        agent = ca.Agent(dev, dev.clock, lambda m: None, state_dir=tmp_path / "state", report_dir=tmp_path / "report",
                         **kw)
        assert agent.downlink == cr.OFF
        for _ in range(3):
            agent.poll()
        agent.close()
    assert opened == [] and dev.sets == [] and check.calls == 0
    assert sorted(os.listdir(tmp_path / "state")) == [ca.LEDGER_FILE]
    assert sorted(os.listdir(tmp_path / "report")) == [ca.REPORT_FILE]
    assert all("set-property-value" not in ln for ln in dev.sent)


def test_off_ignores_a_downlink_json_that_is_not_of_its_form(tmp_path: Path) -> None:
    settle(tmp_path)
    (tmp_path / "state" / cr.DOWNLINK_FILE).write_text("{", encoding="ascii")
    dev = FakeDevice()
    agent = ca.Agent(dev, dev.clock, lambda m: None, state_dir=tmp_path / "state", report_dir=tmp_path / "report",
                     downlink=cr.OFF)
    agent.poll()
    assert (tmp_path / "state" / cr.DOWNLINK_FILE).read_text(encoding="ascii") == "{"


@pytest.mark.parametrize("switch", ["on", "", "APPLY", "1", "dry "])
def test_an_unknown_switch_refuses_the_start(tmp_path: Path, switch: str) -> None:
    dev = SetDevice()
    with pytest.raises(ca.Refused):
        ca.Agent(dev, dev.clock, lambda m: None, state_dir=tmp_path, report_dir=tmp_path, downlink=switch,
                 desired_dir=tmp_path)
    assert dev.calls == []


def test_the_cli_takes_the_three_switch_values_only(tmp_path: Path) -> None:
    (tmp_path / "s").mkdir()
    (tmp_path / "r").mkdir()
    base = ["--serial", SERIAL, "--state-dir", str(tmp_path / "s"), "--report-dir", str(tmp_path / "r"), "--once"]
    with pytest.raises(SystemExit) as exc:
        ca.main(base + ["--downlink", "on"], device=SetDevice(), install_signals=False, err=io.StringIO())
    assert exc.value.code == 2
    assert ca.parser().parse_args(base).downlink == cr.OFF


def test_dry_or_apply_without_a_desired_directory_refuses_the_start(tmp_path: Path) -> None:
    dev = SetDevice()
    for switch in (cr.DRY, cr.APPLY):
        with pytest.raises(ca.Refused):
            ca.Agent(dev, dev.clock, lambda m: None, state_dir=tmp_path, report_dir=tmp_path, downlink=switch)
        with pytest.raises(ca.Refused):
            ca.Agent(dev, dev.clock, lambda m: None, state_dir=tmp_path, report_dir=tmp_path, downlink=switch,
                     desired_dir=tmp_path / "nope")
    assert dev.calls == []


def test_apply_starts_now_that_the_connector_writes_version_2(tmp_path: Path) -> None:
    """The constant is 2, so `apply` starts; a version 1 file (an older connector image) is still row 1
    under `apply`, every key held."""
    assert cr.CONNECTOR_DESIRED_VERSION == 3 and cr.APPLY_MIN_VERSION == 3
    write_desired(tmp_path, doc({DIST: dk(35), LEFT: dk(22.5)}))
    agent, dev, logs, check = agent_with(tmp_path, cr.APPLY)
    assert agent.downlink == cr.APPLY
    agent.poll()
    assert dev.sets == [] and not (tmp_path / "report" / cr.OUTCOME_FILE).exists()
    assert [m for m in logs if "apply-needs-version-3" in m] and agent.counts.get("desired_held") == 1
    write_desired(tmp_path, v2({DIST: want(35, 36)}))
    agent.poll()
    assert dev.sets == ["cmd car_service set-property-value 0x11400600 0 35"] and outcomes(tmp_path) == {DIST: "applied"}


def test_apply_is_refused_at_the_start_while_the_connector_would_write_version_1(tmp_path: Path,
                                                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    """The start's guard, live under a constant patched to 1 in this test only (an agent paired with an older
    connector's version)."""
    monkeypatch.setattr(cr, "CONNECTOR_DESIRED_VERSION", 1)
    assert cr.APPLY_MIN_VERSION == 3
    (tmp_path / "desired").mkdir()
    dev = SetDevice()
    with pytest.raises(ca.Refused) as exc:
        ca.Agent(dev, dev.clock, lambda m: None, state_dir=tmp_path, report_dir=tmp_path, downlink=cr.APPLY,
                 desired_dir=tmp_path / "desired")
    assert "dry" in str(exc.value)
    err = io.StringIO()
    rc = ca.main(["--serial", SERIAL, "--state-dir", str(tmp_path), "--report-dir", str(tmp_path), "--once",
                  "--downlink", "apply", "--desired-dir", str(tmp_path / "desired")], device=dev, clock=dev.clock,
                 install_signals=False, err=err)
    assert rc == 1 and dev.calls == [] and "refused" in err.getvalue()


@pytest.mark.parametrize("text", ["{", "[]", json.dumps({"version": 1, "keys": {SPEED: GOOD}})])
def test_a_downlink_json_not_of_its_form_refuses_the_start_of_dry(tmp_path: Path, text: str) -> None:
    settle(tmp_path)
    (tmp_path / "state" / cr.DOWNLINK_FILE).write_text(text, encoding="ascii")
    with pytest.raises(ca.Refused):
        agent_with(tmp_path, cr.DRY, dev=SetDevice())


def test_an_unreadable_downlink_json_refuses_the_start(tmp_path: Path) -> None:
    settle(tmp_path, with_downlink=False)
    (tmp_path / "state" / cr.DOWNLINK_FILE).mkdir()
    with pytest.raises(ca.Refused):
        agent_with(tmp_path, cr.DRY, dev=SetDevice())


# --- dry --------------------------------------------------------------------------------------------------------------

def test_case_c_dry_records_would_apply_and_sends_nothing(tmp_path: Path) -> None:
    write_desired(tmp_path, doc({DIST: dk(35), LEFT: dk(22.5)}))
    agent, dev, logs, check = agent_with(tmp_path, cr.DRY)
    agent.poll()
    assert outcomes(tmp_path) == {DIST: "would_apply", LEFT: "would_apply"}
    assert outcome_of(tmp_path)["keys"][DIST]["desired_ts"] == T0 + 50
    assert dev.sets == [] and all("set-property-value" not in ln for ln in dev.sent)
    assert report_of(tmp_path)[DIST] == 36
    assert check.calls == 1          # the scenario asked once in the poll, for both keys
    assert downlink_of(tmp_path)["keys"][DIST]["decided_ts"] == T0 + 50


def test_each_desired_stamp_is_decided_once_across_a_restart(tmp_path: Path) -> None:
    write_desired(tmp_path, doc({DIST: dk(35)}))
    agent, dev, logs, check = agent_with(tmp_path, cr.DRY)
    agent.poll()
    agent.poll()
    assert agent.counts.get("decided_would_apply") == 1
    agent.close()
    agent2, dev2, logs2, check2 = agent_with(tmp_path, cr.DRY, dev=SetDevice(dev.vhal, dev.clock))
    agent2.poll()
    assert agent2.counts.get("decided_would_apply", 0) == 0 and check2.calls == 0
    # a newer stamp is decided again
    write_desired(tmp_path, doc({DIST: dk(35, desired_ts=T0 + 60)}))
    agent2.poll()
    assert agent2.counts.get("decided_would_apply") == 1
    assert outcome_of(tmp_path)["keys"][DIST]["desired_ts"] == T0 + 60


def test_an_older_connections_file_with_a_decided_stamp_is_nothing(tmp_path: Path) -> None:
    write_desired(tmp_path, doc({DIST: dk(35, desired_ts=T0 + 60)}, connection=2, shadow_version=3))
    agent, dev, logs, check = agent_with(tmp_path, cr.DRY)
    agent.poll()
    write_desired(tmp_path, doc({DIST: dk(35, desired_ts=T0 + 60)}, connection=1, shadow_version=99))
    agent.poll()
    assert agent.counts.get("decided_would_apply") == 1


def test_the_outcome_file_is_written_only_when_it_changes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    write_desired(tmp_path, doc({DIST: dk(35)}))
    agent, dev, logs, check = agent_with(tmp_path, cr.DRY)
    names: List[str] = []
    real = ca.write_atomic

    def spy(directory: Path, name: str, data: bytes) -> None:
        names.append(name)
        real(directory, name, data)

    monkeypatch.setattr(ca, "write_atomic", spy)
    agent.poll()
    agent.poll()
    agent.poll()
    assert names.count(cr.OUTCOME_FILE) == 1 and names.count(cr.DOWNLINK_FILE) == 1


def test_downlink_json_goes_through_a_temp_name_in_its_own_directory(tmp_path: Path,
                                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    write_desired(tmp_path, doc({DIST: dk(35)}))
    agent, dev, logs, check = agent_with(tmp_path, cr.DRY)
    seen: List[Tuple[str, str]] = []
    events: List[str] = []
    real, real_fsync = os.replace, os.fsync

    def spy(src: str, dst: str) -> None:
        seen.append((str(src), str(dst)))
        events.append("replace " + Path(dst).name)
        real(src, dst)

    monkeypatch.setattr(ca.os, "replace", spy)

    def fsync_spy(fd: int) -> None:
        events.append("fsync")
        real_fsync(fd)

    monkeypatch.setattr(ca.os, "fsync", fsync_spy)
    agent.poll()
    dsts = {Path(d).name: Path(s) for s, d in seen}
    assert dsts[cr.DOWNLINK_FILE].parent == tmp_path / "state" and dsts[cr.DOWNLINK_FILE].name != cr.DOWNLINK_FILE
    assert dsts[cr.OUTCOME_FILE].parent == tmp_path / "report" and dsts[cr.OUTCOME_FILE].name != cr.OUTCOME_FILE
    after = ["fsync"] if os.name == "posix" else []          # the directory's, after each rename
    assert events == ["fsync", "replace " + cr.DOWNLINK_FILE] + after + ["fsync", "replace " + cr.OUTCOME_FILE] + after


def test_outcome_json_holds_no_value(tmp_path: Path) -> None:
    write_desired(tmp_path, doc({DIST: dk(35), FUEL: dk(0x43), BOOL: dk(False, reported_ts=T0 + 60)}))
    agent, dev, logs, check = agent_with(tmp_path, cr.DRY)
    agent.poll()
    out = outcome_of(tmp_path)
    assert set(out) == {"version", "keys"}
    for e in out["keys"].values():
        assert set(e) == {"desired_ts", "outcome", "value_sha256"}
    assert outcomes(tmp_path) == {DIST: "would_apply", FUEL: "out_of_range", BOOL: "superseded_local"}


# --- desired.json held, and its refusals ------------------------------------------------------------------------------

def test_no_desired_file_holds_and_is_logged_once(tmp_path: Path) -> None:
    agent, dev, logs, check = agent_with(tmp_path, cr.DRY)
    for _ in range(3):
        agent.poll()
    assert not (tmp_path / "report" / cr.OUTCOME_FILE).exists()
    assert len([m for m in logs if "missing" in m]) == 1
    assert agent.counts.get("desired_held") == 3


@pytest.mark.parametrize("data,why", [
    (b"{", "not-json"),
    (raw(doc({SPEED: dk(1)})), "key"),
    (raw(doc({DIST: dk(35)}, version=5)), "version"),
    (b"x" * (cr.DESIRED_MAX_BYTES + 1), "too-large"),
])
def test_a_refused_desired_file_holds_every_key_and_logs_its_reason_once(tmp_path: Path, data: bytes, why: str) -> None:
    write_desired(tmp_path, data)
    agent, dev, logs, check = agent_with(tmp_path, cr.DRY)
    agent.poll()
    agent.poll()
    assert not (tmp_path / "report" / cr.OUTCOME_FILE).exists()
    assert len([m for m in logs if why in m]) == 1
    write_desired(tmp_path, doc({DIST: dk(35)}))
    agent.poll()
    assert outcomes(tmp_path) == {DIST: "would_apply"}


def _padded(total: int) -> bytes:
    """A valid version 1 document with spaces after its opening brace, `total` bytes long."""
    body = raw(doc({DIST: dk(35)}))
    return b"{" + b" " * (total - len(body)) + body[1:]


def test_the_desired_files_size_cap_at_its_boundary(tmp_path: Path) -> None:
    data = _padded(cr.DESIRED_MAX_BYTES)
    assert len(data) == cr.DESIRED_MAX_BYTES
    write_desired(tmp_path, data)
    agent, dev, logs, check = agent_with(tmp_path, cr.DRY)
    agent.poll()
    assert outcomes(tmp_path) == {DIST: "would_apply"}
    assert not [m for m in logs if "too-large" in m]


def test_one_byte_over_the_desired_files_cap_is_held_too_large(tmp_path: Path) -> None:
    data = _padded(cr.DESIRED_MAX_BYTES + 1)
    assert len(data) == cr.DESIRED_MAX_BYTES + 1
    write_desired(tmp_path, data)
    agent, dev, logs, check = agent_with(tmp_path, cr.DRY)
    agent.poll()
    assert not (tmp_path / "report" / cr.OUTCOME_FILE).exists()
    assert len([m for m in logs if "the desired file is held (too-large)" in m]) == 1


def test_a_fifo_in_the_desired_files_place_is_refused_without_waiting(tmp_path: Path) -> None:
    if not hasattr(os, "mkfifo"):
        pytest.skip("no FIFO on this platform")
    (tmp_path / "desired").mkdir()
    os.mkfifo(str(tmp_path / "desired" / cr.DESIRED_FILE))
    agent, dev, logs, check = agent_with(tmp_path, cr.DRY)
    agent.poll()
    assert any("unreadable" in m for m in logs)


VALUES_SEEN = ("35", "34", "36", "65", "66", "22.5", "21.5", "18.5", "0x23", "true", "false")


def _no_value_in(logs: List[str]) -> None:
    for m in logs:
        for v in VALUES_SEEN:
            assert not re.search(r"(?<![0-9a-fx.])%s(?![0-9.])" % re.escape(v), m.lower()), (v, m)


def test_no_desired_or_reported_value_in_any_log_line(tmp_path: Path, v2_writer: None) -> None:
    write_desired(tmp_path, v2({DIST: want(35, 36), LEFT: want(22.5, 18.5), FUEL: want(0x43, 66),
                                BOOL: want(False, True, reported_ts=T0 + 60)}))
    agent, dev, logs, check = agent_with(tmp_path, cr.APPLY)
    dev.mode = "refuse"
    for _ in range(5):
        agent.poll()
    write_desired(tmp_path, b"{")
    agent.poll()
    assert logs
    _no_value_in(logs)
    for name in agent.counts:
        assert re.fullmatch(r"[a-z_]+", name), name


# --- apply (the connector's version raised to 2 in the test only) -----------------------------------------------------

def test_apply_writes_its_intent_before_the_set_and_confirms_in_the_same_poll(tmp_path: Path, v2_writer: None,
                                                                              monkeypatch: pytest.MonkeyPatch) -> None:
    write_desired(tmp_path, v2({DIST: want(35, 36)}))
    agent, dev, logs, check = agent_with(tmp_path, cr.APPLY)
    real = ca.write_atomic
    intents: List[Any] = []

    def spy(directory: Path, name: str, data: bytes) -> None:
        if name == cr.DOWNLINK_FILE:
            dev.events.append("downlink " + json.dumps(json.loads(data)["keys"].get(DIST, {}).get("intent")))
            intents.append(json.loads(data)["keys"].get(DIST, {}).get("intent"))
        real(directory, name, data)

    monkeypatch.setattr(ca, "write_atomic", spy)
    before = seqs(tmp_path)[DIST]
    agent.poll()
    assert dev.sets == ["cmd car_service set-property-value 0x11400600 0 35"]
    # the intent on disk before the line with the set was sent
    i_intent = dev.events.index('downlink {"desired_ts": %d, "value": 35}' % (T0 + 50))
    i_set = max(i for i, e in enumerate(dev.events) if e == "send")
    assert i_intent < i_set
    assert outcomes(tmp_path) == {DIST: "applied"}
    assert downlink_of(tmp_path)["keys"][DIST]["intent"] is None
    assert downlink_of(tmp_path)["keys"][DIST]["pend"] is None          # the agent's own write sets no pend
    assert report_of(tmp_path)[DIST] == 35 and seqs(tmp_path)[DIST] == before + 1
    props = ledger_of(tmp_path)["props"]
    assert isinstance(props, dict) and props[DIST]["reported"] == 35
    assert downlink_of(tmp_path)["keys"][DIST]["seq"] == before + 1     # the agent's own take, accounted for
    # nothing repeats: the stamp is decided, and the own take is not found again as a local change
    agent.poll()
    assert len(dev.sets) == 1 and seqs(tmp_path)[DIST] == before + 1
    assert downlink_of(tmp_path)["keys"][DIST]["pend"] is None


@pytest.mark.parametrize("key,value,reported,line", [
    (BOOL, False, True, "cmd car_service set-property-value 0x11200604 0 false"),
    (LEFT, 22.5, 18.5, "cmd car_service set-property-value 0x15600503 1 22.5"),
    ("0x15600503:0x4", 17.5, 18.5, "cmd car_service set-property-value 0x15600503 4 17.5"),
    (FUEL, 65, 66, "cmd car_service set-property-value 0x11400601 0 65"),
])
def test_apply_sends_the_set_in_each_kinds_form(tmp_path: Path, v2_writer: None, key: str, value: Any, reported: Any,
                                                line: str) -> None:
    write_desired(tmp_path, v2({key: want(value, reported)}))
    agent, dev, logs, check = agent_with(tmp_path, cr.APPLY)
    agent.poll()
    assert dev.sets == [line]
    assert outcomes(tmp_path) == {key: "applied"} and report_of(tmp_path)[key] == value


def test_case_k_a_set_the_vhal_refuses_is_apply_failed_after_the_window(tmp_path: Path, v2_writer: None) -> None:
    write_desired(tmp_path, v2({DIST: want(35, 36)}))
    agent, dev, logs, check = agent_with(tmp_path, cr.APPLY)
    dev.mode = "refuse"
    agent.poll()
    assert len(dev.sets) == 1 and not (tmp_path / "report" / cr.OUTCOME_FILE).exists()
    assert downlink_of(tmp_path)["keys"][DIST]["intent"] == {"desired_ts": T0 + 50, "value": 35}
    assert any("not the success line" in m for m in logs)
    for _ in range(cr.APPLY_CONFIRM_POLLS - 1):
        agent.poll()
        assert not (tmp_path / "report" / cr.OUTCOME_FILE).exists()
    agent.poll()
    assert outcomes(tmp_path) == {DIST: "apply_failed"}
    assert report_of(tmp_path)[DIST] == 36 and downlink_of(tmp_path)["keys"][DIST]["intent"] is None
    agent.poll()
    assert len(dev.sets) == 1            # never sent again


def test_a_read_back_that_lags_one_poll_is_applied_with_no_pend(tmp_path: Path, v2_writer: None) -> None:
    write_desired(tmp_path, v2({DIST: want(35, 36)}))
    agent, dev, logs, check = agent_with(tmp_path, cr.APPLY)
    dev.mode, dev.lag = "lag", 0           # in effect at the next line sent: the next poll
    agent.poll()
    assert not (tmp_path / "report" / cr.OUTCOME_FILE).exists()
    agent.poll()
    assert outcomes(tmp_path) == {DIST: "applied"}
    assert downlink_of(tmp_path)["keys"][DIST]["pend"] is None
    assert report_of(tmp_path)[DIST] == 35


def test_a_read_back_that_lags_past_the_window_is_apply_failed(tmp_path: Path, v2_writer: None) -> None:
    write_desired(tmp_path, v2({DIST: want(35, 36)}))
    agent, dev, logs, check = agent_with(tmp_path, cr.APPLY)
    dev.mode, dev.lag = "lag", cr.APPLY_CONFIRM_POLLS
    for _ in range(cr.APPLY_CONFIRM_POLLS + 1):
        agent.poll()
    assert outcomes(tmp_path) == {DIST: "apply_failed"}
    # the value comes after all: a local change, reported, with a pend
    agent.poll()
    assert report_of(tmp_path)[DIST] == 35
    assert downlink_of(tmp_path)["keys"][DIST]["pend"] is not None


def test_a_third_value_at_the_read_back_is_a_local_change_and_supersedes(tmp_path: Path, v2_writer: None) -> None:
    """The user picks the third code of a three-code property while the agent's set is in flight."""
    tire = "0x11400602"                  # codes 0x70, 0x71 and 0x72; the AVD holds 0x71
    write_desired(tmp_path, v2({tire: want(0x70, 0x71)}))
    agent, dev, logs, check = agent_with(tmp_path, cr.APPLY)
    dev.mode, dev.third = "third", 0x72
    before = seqs(tmp_path)[tire]
    agent.poll()
    assert dev.sets == ["cmd car_service set-property-value 0x11400602 0 112"]
    assert outcomes(tmp_path) == {tire: "superseded_local"}
    assert report_of(tmp_path)[tire] == 0x72 and seqs(tmp_path)[tire] == before + 1
    # the change was taken in the set's own poll: the pend keeps the desired file's stamp and reported value
    assert downlink_of(tmp_path)["keys"][tire]["pend"] == {"reported_ts": T0 + 10, "reported": 0x71}
    assert downlink_of(tmp_path)["keys"][tire]["intent"] is None


def test_one_apply_per_poll_and_none_while_an_intent_is_open(tmp_path: Path, v2_writer: None) -> None:
    write_desired(tmp_path, v2({DIST: want(35, 36), FUEL: want(65, 66)}))
    agent, dev, logs, check = agent_with(tmp_path, cr.APPLY)
    dev.mode, dev.lag = "lag", 1           # each set in effect two lines later
    agent.poll()
    assert len(dev.sets) == 1
    agent.poll()                           # the first's read-back still old: its intent open, no second set
    assert len(dev.sets) == 1 and not (tmp_path / "report" / cr.OUTCOME_FILE).exists()
    agent.poll()                           # the first confirmed, then the second sent
    assert len(dev.sets) == 2 and outcomes(tmp_path) == {DIST: "applied"}
    agent.poll()
    agent.poll()
    assert outcomes(tmp_path) == {DIST: "applied", FUEL: "applied"} and len(dev.sets) == 2


def test_two_keys_ready_in_one_poll_get_one_set(tmp_path: Path, v2_writer: None) -> None:
    write_desired(tmp_path, v2({DIST: want(35, 36), FUEL: want(65, 66)}))
    agent, dev, logs, check = agent_with(tmp_path, cr.APPLY)
    agent.poll()
    assert len(dev.sets) == 1
    agent.poll()
    assert len(dev.sets) == 2 and outcomes(tmp_path) == {DIST: "applied", FUEL: "applied"}


@pytest.mark.parametrize("on_device,outcome", [(35, "applied"), (36, "apply_failed")])
def test_a_restart_with_an_intent_on_disk_decides_it_and_never_sends_again(tmp_path: Path, v2_writer: None,
                                                                           on_device: int, outcome: str) -> None:
    write_desired(tmp_path, v2({DIST: want(35, 36)}))
    vhal, clock = settle(tmp_path)
    accounted(tmp_path, {DIST: cr.KeyState(intent=cr.Intent(T0 + 50, 35))})
    vhal.values[DIST] = on_device
    agent, dev, logs, check = agent_with(tmp_path, cr.APPLY, dev=SetDevice(vhal, clock))
    agent.poll()
    assert dev.sets == []
    assert outcomes(tmp_path) == {DIST: outcome}
    pend = downlink_of(tmp_path)["keys"][DIST]["pend"]
    assert pend is None                     # 35 is the agent's own write; 36 is no change
    agent.poll()
    assert dev.sets == []


def test_a_restart_with_an_intent_waits_for_the_gate(tmp_path: Path, v2_writer: None) -> None:
    write_desired(tmp_path, v2({DIST: want(35, 36)}))
    vhal, clock = settle(tmp_path)
    accounted(tmp_path, {DIST: cr.KeyState(intent=cr.Intent(T0 + 50, 35))})
    vhal.marker = ""
    agent, dev, logs, check = agent_with(tmp_path, cr.APPLY, dev=SetDevice(vhal, clock))
    agent.poll()
    assert not (tmp_path / "report" / cr.OUTCOME_FILE).exists() and dev.sets == []
    vhal.marker = "1"
    vhal.values[DIST] = 35
    agent.poll()
    assert outcomes(tmp_path) == {DIST: "applied"} and dev.sets == []


def test_the_intent_is_kept_when_the_shell_ends_after_the_set(tmp_path: Path, v2_writer: None) -> None:
    write_desired(tmp_path, v2({DIST: want(35, 36)}))
    agent, dev, logs, check = agent_with(tmp_path, cr.APPLY)
    agent.poll()
    assert outcomes(tmp_path) == {DIST: "applied"}
    write_desired(tmp_path, v2({FUEL: want(65, 66)}))
    sh = dev.shells[-1]

    real_send = sh.send

    def send_then_die(line: str) -> None:
        real_send(line)
        if "set-property-value" in line:
            sh.end_after = 0

    sh.send = send_then_die  # type: ignore[method-assign]
    agent.poll()
    assert agent.link == "down" and report_of(tmp_path)["cockpit_link"] == "down"
    assert downlink_of(tmp_path)["keys"][FUEL]["intent"] == {"desired_ts": T0 + 50, "value": 65}
    agent.poll()           # the connect path, then the read decides it: the fake set had taken effect
    assert outcomes(tmp_path)[FUEL] == "applied" and len(dev.sets) == 2


def test_apply_of_a_version_1_file_holds(tmp_path: Path, v2_writer: None) -> None:
    write_desired(tmp_path, doc({DIST: dk(35)}))
    agent, dev, logs, check = agent_with(tmp_path, cr.APPLY)
    agent.poll()
    assert dev.sets == [] and not (tmp_path / "report" / cr.OUTCOME_FILE).exists()
    assert any("apply-needs-version-3" in m for m in logs)


def test_no_set_for_a_report_only_key_in_any_path(tmp_path: Path, v2_writer: None) -> None:
    write_desired(tmp_path, v2({SPEED: want(145, 144)}))
    agent, dev, logs, check = agent_with(tmp_path, cr.APPLY)
    agent.poll()
    write_desired(tmp_path, v2({DIST: want(35, 36)}))
    agent.poll()
    for line in dev.sets + dev.sent:
        for key in (SPEED, REAR, "0x15600503:0x20", "0x15600503:0x40"):
            pid, _, area = key.partition(":")
            if area:
                assert "set-property-value %s %d " % (pid, int(area, 16)) not in line
            else:
                assert "set-property-value %s " % pid not in line


# --- the scenario check (row 10) ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("argv", [
    ["python3", "step3.py"],
    ["python3", "sdv/stack/stack.py", "exit-test"],
    ["python3", "rec.py", "--record"],
    ["/usr/bin/qemu-system-aarch64", "-M", "virt"],
])
def test_a_process_the_rule_names_is_a_scenario(tmp_path: Path, argv: List[str]) -> None:
    write_desired(tmp_path, doc({DIST: dk(35)}))
    proc = fake_proc(tmp_path / "proc", {4242: argv})
    agent, dev, logs, _ = agent_with(tmp_path, cr.DRY, proc=proc)
    agent.poll()
    assert outcomes(tmp_path) == {DIST: "busy_scenario"}


def test_an_unreadable_proc_counts_as_a_scenario(tmp_path: Path) -> None:
    write_desired(tmp_path, doc({DIST: dk(35)}))
    agent, dev, logs, _ = agent_with(tmp_path, cr.DRY, proc=tmp_path / "no-proc")
    agent.poll()
    assert outcomes(tmp_path) == {DIST: "busy_scenario"}


def test_an_idle_orin_and_a_running_bridge_are_no_scenario(tmp_path: Path) -> None:
    write_desired(tmp_path, doc({DIST: dk(35)}))
    proc = fake_proc(tmp_path / "proc", {4242: ["python3", "cockpit_agent.py", "--downlink", "dry"],
                                         4243: ["python3", "/opt/sdv/aaos/vhal_sink.py", "--serial", SERIAL]})
    agent, dev, logs, _ = agent_with(tmp_path, cr.DRY, proc=proc)
    agent.poll()
    assert outcomes(tmp_path) == {DIST: "would_apply"}


# --- the car's standstill (row 6) ------------------------------------------------------------------------------------

def test_a_wish_is_applied_beside_a_running_bridge_while_the_car_stands(tmp_path: Path, v2_writer: None) -> None:
    motion = Motion()
    write_desired(tmp_path, v2({DIST: want(35, 36)}))
    proc = fake_proc(tmp_path / "proc", {4243: ["python3", "/opt/sdv/aaos/vhal_sink.py", "--serial", SERIAL]})
    agent, dev, _logs, _check = agent_with(tmp_path, cr.APPLY, proc=proc, motion=motion)
    motion.stands(0.9)
    agent.poll()
    assert outcomes(tmp_path) == {DIST: "applied"} and len(dev.sets) == 1


def test_a_wish_is_refused_once_while_the_car_moves(tmp_path: Path, v2_writer: None) -> None:
    motion = Motion()
    write_desired(tmp_path, v2({DIST: want(35, 36)}))
    agent, dev, logs, _check = agent_with(tmp_path, cr.APPLY, motion=motion)
    motion.moves()
    agent.poll()
    assert outcomes(tmp_path) == {DIST: "not_standing"} and dev.sets == []
    assert len([x for x in logs if x.startswith("no wish is taken: ")]) == 1
    motion.stands(0.9)                                 # the next stop: a refused wish stays refused
    agent.poll()
    assert outcomes(tmp_path) == {DIST: "not_standing"} and dev.sets == []
    write_desired(tmp_path, v2({DIST: want(35, 36, desired_ts=T0 + 60)}))          # a new wish is another matter
    motion.stands(0.9)
    agent.poll()
    assert outcomes(tmp_path) == {DIST: "applied"}


@pytest.mark.parametrize("then, word", [("stands", "applied"), ("moves", "not_standing"), ("nothing", "expired")])
def test_while_nobody_knows_whether_the_car_stands_a_wish_waits_and_nothing_is_written(tmp_path: Path, v2_writer: None, then: str,
                                                                                       word: str) -> None:
    """A car that drives with a dead feed reads just so: no value is ever taken as a standstill."""
    motion = Motion()
    write_desired(tmp_path, v2({DIST: want(35, 36)}))
    agent, dev, logs, _check = agent_with(tmp_path, cr.APPLY, motion=motion)
    for _ in range(50):
        agent.poll()
        dev.clock.t += ca.POLL_S
        assert dev.sets == [] and not (tmp_path / "report" / cr.OUTCOME_FILE).exists()
    assert len([x for x in logs if "whether the car stands is not known" in x]) == 1
    if then == "stands":
        motion.stands(0.9)
    elif then == "moves":
        motion.moves()
    else:
        dev.clock.t += cr.TTL_S
    agent.poll()
    assert outcomes(tmp_path) == {DIST: word} and len(dev.sets) == (word == "applied")


def test_an_agent_that_nobody_tells_of_the_car_applies_nothing(tmp_path: Path, v2_writer: None) -> None:
    write_desired(tmp_path, v2({DIST: want(35, 36)}))
    agent, dev, _logs, _check = agent_with(tmp_path, cr.APPLY)
    agent.motion = None
    agent.poll()
    assert dev.sets == [] and not (tmp_path / "report" / cr.OUTCOME_FILE).exists()


def test_a_parked_cars_wish_outlives_a_pi_5_that_was_away(tmp_path: Path, v2_writer: None) -> None:
    write_desired(tmp_path, v2({DIST: want(35, 36)}))
    agent, dev, _logs, _check = agent_with(tmp_path, cr.APPLY)
    dev.fail.add("connect")
    agent.poll()
    assert not (tmp_path / "report" / cr.OUTCOME_FILE).exists()
    dev.fail.clear()
    dev.clock.t += ca.POLL_S
    agent.poll()
    assert outcomes(tmp_path) == {DIST: "applied"} and dev.vhal.values[DIST] == 35


@pytest.mark.parametrize("boot", ["89abcdef-0123-4567-89ab-cdef01234567", "", None])
def test_a_desired_file_of_another_boot_writes_nothing(tmp_path: Path, v2_writer: None, boot: Optional[str]) -> None:
    """A power cut leaves the file; its times count from the boot before, so any of them may look young in this one."""
    write_desired(tmp_path, dict(v2({DIST: want(35, 36)}), boot=boot))
    agent, dev, logs, _check = agent_with(tmp_path, cr.APPLY)
    for _ in range(3):
        agent.poll()
        dev.clock.t += ca.POLL_S
    assert dev.sets == [] and not (tmp_path / "report" / cr.OUTCOME_FILE).exists() and agent.counts["desired_held"] == 3
    assert len([x for x in logs if "the desired file is held (other-boot)" in x]) == 1
    write_desired(tmp_path, v2({DIST: want(35, 36)}))
    agent.boot = ""                                                            # a host that gives no id takes none
    agent.poll()
    assert dev.sets == []


@pytest.mark.parametrize("then, outcome", [("moves", "not_standing"), ("unknown", None)])
def test_a_car_that_starts_between_the_decision_and_the_set_gets_no_set(tmp_path: Path, v2_writer: None, monkeypatch: pytest.MonkeyPatch,
                                                                         then: str, outcome: Optional[str]) -> None:
    motion = Motion()
    write_desired(tmp_path, v2({DIST: want(35, 36)}))
    agent, dev, _logs, _check = agent_with(tmp_path, cr.APPLY, motion=motion)
    motion.stands(0.9)
    save = agent._save

    def slow_save(states: Any) -> None:
        save(states)
        getattr(motion, then)()
    monkeypatch.setattr(agent, "_save", slow_save)
    agent.poll()
    assert dev.sets == [] and "sets_sent" not in agent.counts
    kept = downlink_of(tmp_path)["keys"][DIST]
    assert kept["intent"] is None and kept["outcome"] == outcome
    monkeypatch.setattr(agent, "_save", save)
    motion.stands(0.9)
    agent.poll()
    assert outcomes(tmp_path) == {DIST: outcome or "applied"}                  # one that nobody could tell of was not refused


@pytest.mark.parametrize("slow, outcome", [(0.0, "applied"), (0.88, "applied"), (0.91, None), (3.0, None)])
def test_a_set_whose_line_runs_after_the_standstills_end_writes_nothing(tmp_path: Path, v2_writer: None, slow: float,
                                                                        outcome: Optional[str]) -> None:
    motion = Motion()
    write_desired(tmp_path, v2({DIST: want(35, 36)}))
    agent, dev, _logs, _check = agent_with(tmp_path, cr.APPLY, motion=motion)
    motion.stands(0.9)
    dev.shell_slow_s = slow
    agent.poll()
    assert len(dev.sets) == (outcome == "applied") and dev.vhal.values[DIST] == (35 if outcome == "applied" else 36)
    assert agent._shell is not None and agent.counts["sets_sent"] == 1
    kept = downlink_of(tmp_path)["keys"][DIST]
    assert kept["intent"] is None and kept["outcome"] == outcome
    dev.shell_slow_s = 0.0
    motion.stands(0.9)
    agent.poll()                                       # nothing was written, so the wish was only waiting
    assert outcomes(tmp_path) == {DIST: "applied"} and len(dev.sets) == 1


@pytest.mark.parametrize("wait", ["link", "gate", "reported-stamp"])
@pytest.mark.parametrize("then", ["drives", "time-over", "time-over-and-a-new-agent"])
def test_a_wish_that_waits_is_refused_at_the_poll_that_finds_it_so_and_never_applied(tmp_path: Path, v2_writer: None, wait: str,
                                                                                     then: str) -> None:
    motion = Motion()
    held = v2({DIST: want(35, 36, reported_ts=None if wait == "reported-stamp" else T0 + 10)})
    write_desired(tmp_path, held)
    agent, dev, _logs, _check = agent_with(tmp_path, cr.APPLY, motion=motion)
    marker = dev.vhal.marker
    if wait == "link":
        dev.fail.add("connect")
    elif wait == "gate":
        dev.vhal.marker = "0"
    motion.stands(0.9)
    agent.poll()
    assert not (tmp_path / "report" / cr.OUTCOME_FILE).exists()
    if then == "drives":
        motion.moves()
    else:
        dev.clock.t += cr.TTL_S + 1
        if then != "time-over":
            agent, dev, _logs, _check = agent_with(tmp_path, cr.APPLY, dev=dev, motion=motion)
        motion.stands(0.9)
    word = "not_standing" if then == "drives" else "expired"
    agent.poll()
    assert outcomes(tmp_path) == {DIST: word} and refused_of(tmp_path) == {"version": 1, "key": DIST, "reason": word}
    dev.fail.clear()
    dev.vhal.marker = marker
    write_desired(tmp_path, v2({DIST: want(35, 36)}))                          # the get's answer
    for _ in range(3):
        motion.stands(0.9)
        agent.poll()
        dev.clock.t += ca.POLL_S
    assert dev.sets == [] and outcomes(tmp_path) == {DIST: word}


@pytest.mark.parametrize("left_ms,slow,sent", [(300, 0.5, 1), (300, 0.1, 1), (-1, 0.0, 0)], ids=["ran-out-on-the-way", "in-time", "ran-out-before"])
def test_a_wish_whose_time_ends_between_the_decision_and_the_set_is_not_written(tmp_path: Path, v2_writer: None, left_ms: int, slow: float,
                                                                                sent: int) -> None:
    write_desired(tmp_path, v2({DIST: want(35, 36, made=MADE)}))
    agent, dev, _logs, _check = agent_with(tmp_path, cr.APPLY)
    now = iter([MADE] * (2 + cr.SETTABLE.index(DIST)))                         # the pass at the poll's start, then the table's to this key
    agent._boot_ms = lambda: next(now, MADE + cr.TTL_S * 1000 - left_ms)  # type: ignore[method-assign]
    dev.shell_slow_s = slow
    agent.poll()
    written = left_ms > slow * 1000
    assert outcomes(tmp_path) == {DIST: "applied" if written else "expired"} and len(dev.sets) == written
    assert agent.counts.get("sets_sent", 0) == sent


def test_the_line_of_a_shell_that_was_given_up_writes_nothing_when_it_runs(tmp_path: Path, v2_writer: None) -> None:
    motion = Motion()
    write_desired(tmp_path, v2({DIST: want(35, 36)}))
    agent, dev, _logs, _check = agent_with(tmp_path, cr.APPLY, motion=motion)
    motion.stands(0.9)
    agent.poll()
    line = next(x for x in dev.sent if "cmd car_service" in x)
    assert [p for p in ran(line, dev.clock.t + ca.ACK_TIMEOUT_S) if p.startswith("cmd")] == []


def test_with_no_time_from_the_device_nothing_is_set(tmp_path: Path, v2_writer: None) -> None:
    write_desired(tmp_path, v2({DIST: want(35, 36)}))
    agent, dev, logs, _check = agent_with(tmp_path, cr.APPLY)
    dev.no_uptime = True
    agent.poll()
    assert dev.sets == [] and outcomes(tmp_path) == {DIST: "apply_failed"} and any("was not given" in x for x in logs)


@pytest.mark.skipif(not Path("/proc/uptime").exists(), reason="Linux's /proc/uptime")
@pytest.mark.parametrize("ahead_ms, runs", [(-20, False), (-60_000, False), (60_000, True)])
def test_a_real_shell_takes_the_set_only_before_the_end(tmp_path: Path, ahead_ms: int, runs: bool) -> None:
    for name in ("cmd", "dumpsys"):
        tool = tmp_path / name
        tool.write_text("#!/bin/sh\necho %s $1\n" % name, encoding="ascii")
        tool.chmod(0o755)
    there = vm.uptime_ms([Path("/proc/uptime").read_text(encoding="ascii")])
    assert there is not None
    line = ca.set_line(7, vf.form_named("board"), ct.BY_KEY[DIST], 35, there + ahead_ms)
    p = subprocess.run(["/bin/sh"], input=line, env={"PATH": "%s:/usr/bin:/bin" % tmp_path}, capture_output=True, text=True, timeout=30)
    said = [x for x in p.stdout.split("\n") if x]
    assert said == ["__ck_k 0", "cmd car_service" if runs else ca.SET_LATE, "__ck_k 1",
                    "dumpsys android.hardware.automotive.vehicle.IVehicle/default", "__ck_t 7"] and p.stderr == ""


# --- the design's cases, as the agent plays them ---------------------------------------------------------------------

def test_case_a_a_change_in_the_car_supersedes_a_desired_value_older_than_its_report(tmp_path: Path) -> None:
    agent, dev, logs, check = agent_with(tmp_path, cr.DRY)
    dev.vhal.values[DIST] = 35
    agent.poll()                        # rule 1: the change is taken and reported first
    assert report_of(tmp_path)[DIST] == 35
    write_desired(tmp_path, doc({DIST: dk(36, desired_ts=T0 + 50, reported_ts=T0 + 60)}))
    agent.poll()
    assert outcomes(tmp_path) == {DIST: "superseded_local"}


def test_case_b_d_a_change_made_offline_beats_a_desired_value_in_the_same_poll(tmp_path: Path) -> None:
    """Rule 1 runs before rule 2: a local change taken in this poll marks the key pending before desired.json is
    looked at, so a desired value stamped after the car's last report still loses."""
    write_desired(tmp_path, doc({DIST: dk(35, desired_ts=T0 + 50, reported_ts=T0 + 10)}))
    agent, dev, logs, check = agent_with(tmp_path, cr.DRY)
    dev.vhal.values[DIST] = 35          # the user picks the unit the cloud wants: still a local change
    dev.vhal.values[FUEL] = 65
    write_desired(tmp_path, doc({DIST: dk(35, desired_ts=T0 + 50, reported_ts=T0 + 10),
                                 FUEL: dk(66, desired_ts=T0 + 50, reported_ts=T0 + 10)}))
    agent.poll()
    assert outcomes(tmp_path) == {DIST: "superseded_local", FUEL: "superseded_local"}
    assert downlink_of(tmp_path)["keys"][FUEL]["pend"] == {"reported_ts": T0 + 10, "reported": None}


def test_case_e_a_pi5_reboot_holds_until_the_marker(tmp_path: Path) -> None:
    agent, dev, logs, check = agent_with(tmp_path, cr.DRY)
    agent.poll()
    dev.vhal.boot_id = BOOT_B
    dev.vhal.marker = ""
    write_desired(tmp_path, doc({DIST: dk(35)}))
    agent.poll()
    agent.poll()
    assert not (tmp_path / "report" / cr.OUTCOME_FILE).exists() and check.calls == 0
    dev.vhal.marker = "1"
    agent.poll()
    assert outcomes(tmp_path) == {DIST: "would_apply"}


def test_case_e_a_value_lost_to_a_power_cut_comes_back_as_a_local_change(tmp_path: Path) -> None:
    agent, dev, logs, check = agent_with(tmp_path, cr.DRY)
    agent.poll()
    dev.vhal.boot_id = BOOT_B
    dev.vhal.values[DIST] = 35          # the units service's save missed it
    write_desired(tmp_path, doc({DIST: dk(36, desired_ts=T0 + 50, reported_ts=T0 + 10)}))
    agent.poll()
    assert outcomes(tmp_path) == {DIST: "superseded_local"}


def test_case_f_an_orin_restart_takes_changes_made_while_it_was_down_first(tmp_path: Path) -> None:
    vhal, clock = settle(tmp_path)
    vhal.values[DIST] = 35
    write_desired(tmp_path, doc({DIST: dk(36, desired_ts=T0 + 50, reported_ts=T0 + 10)}))
    agent, dev, logs, check = agent_with(tmp_path, cr.DRY, dev=SetDevice(vhal, clock))
    agent.poll()
    assert seqs(tmp_path)[DIST] == 2 and outcomes(tmp_path) == {DIST: "superseded_local"}


def test_case_g_a_stale_desired_value_expires(tmp_path: Path) -> None:
    write_desired(tmp_path, doc({DIST: dk(35, desired_ts=T0, reported_ts=T0 - 10)}, timestamp=T0 + cr.TTL_S + 1))
    agent, dev, logs, check = agent_with(tmp_path, cr.DRY)
    agent.poll()
    assert outcomes(tmp_path) == {DIST: "expired"} and check.calls == 0


def test_case_h_an_invalid_desired_value_is_refused_by_its_reason(tmp_path: Path) -> None:
    write_desired(tmp_path, doc({DIST: dk(0x21), LEFT: dk(21.25), BOOL: dk(1)}))
    agent, dev, logs, check = agent_with(tmp_path, cr.DRY)
    agent.poll()
    assert outcomes(tmp_path) == {DIST: "out_of_range", LEFT: "out_of_range", BOOL: "not_allowed"}
    assert agent.counts.get("decided_out_of_range") == 2 and agent.counts.get("decided_not_allowed") == 1


def test_case_i_the_link_down_holds_and_leaves_desired_for_later(tmp_path: Path) -> None:
    agent, dev, logs, check = agent_with(tmp_path, cr.DRY)
    agent.poll()
    dev.shells[-1].close()
    dev.fail.add("get_state")
    write_desired(tmp_path, doc({DIST: dk(35)}))
    agent.poll()
    assert not (tmp_path / "report" / cr.OUTCOME_FILE).exists()
    dev.fail.clear()
    agent.poll()
    assert outcomes(tmp_path) == {DIST: "would_apply"}


def test_case_c_under_apply_the_value_shows_reported_and_decided(tmp_path: Path, v2_writer: None) -> None:
    write_desired(tmp_path, v2({LEFT: want(22.5, 18.5)}))
    agent, dev, logs, check = agent_with(tmp_path, cr.APPLY)
    agent.poll()
    assert dev.vhal.values[LEFT] == 22.5 and report_of(tmp_path)[LEFT] == 22.5
    assert outcomes(tmp_path) == {LEFT: "applied"}


def test_a_pending_change_confirmed_by_a_version_2_file_lets_a_later_desired_apply(tmp_path: Path,
                                                                                   v2_writer: None) -> None:
    agent, dev, logs, check = agent_with(tmp_path, cr.APPLY)
    dev.vhal.values[DIST] = 35
    write_desired(tmp_path, v2({DIST: want(36, 36, desired_ts=T0 + 50, reported_ts=T0 + 10)}))
    agent.poll()
    assert outcomes(tmp_path) == {DIST: "superseded_local"} and dev.sets == []
    # the connector's next get shows the car's value reported with a newer stamp; the operator writes after it
    write_desired(tmp_path, v2({DIST: want(36, 35, desired_ts=T0 + 90, reported_ts=T0 + 70)}, timestamp=T0 + 95))
    agent.poll()
    assert dev.sets == ["cmd car_service set-property-value 0x11400600 0 36"]
    assert outcomes(tmp_path) == {DIST: "applied"}


def test_a_stamp_only_catch_up_does_not_confirm_a_second_change(tmp_path: Path, v2_writer: None) -> None:
    """The race: A->B reported (stamp s1), B->C before the get that shows s1. The get's reported value is B, not C:
    pending stays, and an operator value stamped after s1 does not overwrite C."""
    agent, dev, logs, check = agent_with(tmp_path, cr.APPLY)
    dev.vhal.values[DIST] = 35            # B
    write_desired(tmp_path, v2({}))
    agent.poll()
    dev.vhal.values[DIST] = 36            # C (back to the AVD's code: a third state in time)
    agent.poll()
    write_desired(tmp_path, v2({DIST: want(35, 35, desired_ts=T0 + 90, reported_ts=T0 + 70)}, timestamp=T0 + 95))
    agent.poll()
    assert dev.sets == [] and outcomes(tmp_path) == {DIST: "superseded_local"}


# --- the pending mark from the ledger, not from one poll --------------------------------------------------------------

def _ledger_value(tmp_path: Path, key: str) -> Any:
    return json.loads((tmp_path / "state" / ca.LEDGER_FILE).read_text(encoding="ascii"))["props"][key]["reported"]


def _no_downlink_write(monkeypatch: pytest.MonkeyPatch) -> None:
    real = ca.write_atomic

    def full(directory: Path, name: str, data: bytes) -> None:
        if name == cr.DOWNLINK_FILE:
            raise OSError(28, "no space left on device")
        real(directory, name, data)

    monkeypatch.setattr(ca, "write_atomic", full)


def test_a_failed_downlink_json_write_does_not_lose_the_pend(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The poll that takes a local change fails to write downlink.json (the CLI logs it and goes on): the ledger holds
    the change, so the next poll still marks it pending, and a desired value stamped after the shadow's old report
    loses."""
    agent, dev, logs, check = agent_with(tmp_path, cr.DRY)
    agent.poll()
    dev.vhal.values[DIST] = 35                 # the user changes the unit in the car; no desired file yet
    with monkeypatch.context() as m:
        _no_downlink_write(m)
        with pytest.raises(OSError):
            agent.poll()
    assert _ledger_value(tmp_path, DIST) == 35            # rule 1 took it
    write_desired(tmp_path, doc({DIST: dk(36, desired_ts=T0 + 50, reported_ts=T0 + 10)}))
    agent.poll()
    assert outcomes(tmp_path) == {DIST: "superseded_local"}
    assert downlink_of(tmp_path)["keys"][DIST]["pend"] is not None


def test_a_failed_downlink_json_write_under_apply_sends_no_set(tmp_path: Path, v2_writer: None,
                                                               monkeypatch: pytest.MonkeyPatch) -> None:
    agent, dev, logs, check = agent_with(tmp_path, cr.APPLY)
    agent.poll()
    dev.vhal.values[DIST] = 35
    with monkeypatch.context() as m:
        _no_downlink_write(m)
        with pytest.raises(OSError):
            agent.poll()
    write_desired(tmp_path, v2({DIST: want(36, 36, desired_ts=T0 + 50, reported_ts=T0 + 10)}))
    agent.poll()
    assert dev.sets == [] and outcomes(tmp_path) == {DIST: "superseded_local"} and dev.vhal.values[DIST] == 35


def test_a_restart_between_the_ledgers_write_and_downlink_jsons_keeps_the_pend(tmp_path: Path,
                                                                                monkeypatch: pytest.MonkeyPatch) -> None:
    agent, dev, logs, check = agent_with(tmp_path, cr.DRY)
    agent.poll()
    dev.vhal.values[DIST] = 35

    def die(*_a: Any, **_k: Any) -> None:
        raise KeyboardInterrupt()          # the process dies after the ledger took the change

    with monkeypatch.context() as m:
        m.setattr(ca.Agent, "_downlink", die)
        with pytest.raises(KeyboardInterrupt):
            agent.poll()
    assert _ledger_value(tmp_path, DIST) == 35
    agent2, dev2, logs2, check2 = agent_with(tmp_path, cr.DRY, dev=SetDevice(dev.vhal, dev.clock))
    write_desired(tmp_path, doc({DIST: dk(36, desired_ts=T0 + 50, reported_ts=T0 + 10)}))
    agent2.poll()
    assert outcomes(tmp_path) == {DIST: "superseded_local"}


def _change_under_off(tmp_path: Path) -> Tuple[FakeVhal, FakeClock]:
    vhal, clock = settle(tmp_path)
    vhal.values[DIST] = 35
    dev = FakeDevice(vhal, clock)
    off = ca.Agent(dev, dev.clock, lambda m: None, state_dir=tmp_path / "state", report_dir=tmp_path / "report")
    off.poll()
    off.close()
    assert _ledger_value(tmp_path, DIST) == 35
    return vhal, clock


def test_a_change_taken_with_the_switch_off_is_pending_under_dry(tmp_path: Path) -> None:
    vhal, clock = _change_under_off(tmp_path)
    write_desired(tmp_path, doc({DIST: dk(36, desired_ts=T0 + 50, reported_ts=T0 + 10)}))
    agent, dev, logs, check = agent_with(tmp_path, cr.DRY, dev=SetDevice(vhal, clock))
    agent.poll()
    assert outcomes(tmp_path) == {DIST: "superseded_local"}


def test_a_change_taken_with_the_switch_off_is_not_overwritten_under_apply(tmp_path: Path, v2_writer: None) -> None:
    vhal, clock = _change_under_off(tmp_path)
    write_desired(tmp_path, v2({DIST: want(36, 36, desired_ts=T0 + 50, reported_ts=T0 + 10)}))
    agent, dev, logs, check = agent_with(tmp_path, cr.APPLY, dev=SetDevice(vhal, clock))
    agent.poll()
    assert dev.sets == [] and vhal.values[DIST] == 35 and outcomes(tmp_path) == {DIST: "superseded_local"}


def test_a_first_start_of_dry_beside_a_ledger_marks_its_keys_pending(tmp_path: Path) -> None:
    """No downlink.json beside an existing ledger: the agent cannot tell which of the ledger's values reached the
    shadow, so each settable key the ledger holds is pending until a version 2 file confirms it."""
    vhal, clock = settle(tmp_path, with_downlink=False)
    assert not (tmp_path / "state" / cr.DOWNLINK_FILE).exists()
    write_desired(tmp_path, doc({DIST: dk(35, desired_ts=T0 + 50, reported_ts=T0 + 10)}))
    agent, dev, logs, check = agent_with(tmp_path, cr.DRY, dev=SetDevice(vhal, clock))
    agent.poll()
    assert outcomes(tmp_path) == {DIST: "superseded_local"}
    assert set(downlink_of(tmp_path)["keys"]) == set(cr.SETTABLE)


def test_row_7_a_version_2_file_whose_reported_value_is_not_the_cars_supersedes() -> None:
    """The shadow does not hold the car's value: a local change has not reached it, whatever the pend says."""
    d = decide(DIST, dk(36, desired_ts=T0 + 50, reported_ts=T0 + 10, reported=36), 35, version=3)
    assert d.kind == cr.DECIDED and d.outcome == "superseded_local" and d.state.pend is None
    d = decide(DIST, dk(36, desired_ts=T0 + 50, reported_ts=T0 + 10, reported=None), 35, version=3)
    assert d.outcome == "superseded_local"
    assert decide(DIST, dk(36, desired_ts=T0 + 50, reported_ts=T0 + 10, reported=35), 35,
                  version=3).outcome == "would_apply"
    assert decide(LEFT, dk(22.5, desired_ts=T0 + 50, reported_ts=T0 + 10, reported=21), 21.0,
                  version=3).outcome == "would_apply"          # a temperature's reported value by number


@pytest.mark.parametrize("held", [None, b"{"], ids=["missing", "refused"])
def test_a_local_change_with_no_desired_file_taken_sets_a_pend(tmp_path: Path, held: Optional[bytes]) -> None:
    """The offline case: the change is taken while desired.json is missing or refused; the pend holds no stamp, and
    a desired value stamped after its reported stamp still loses."""
    if held is not None:
        write_desired(tmp_path, held)
    agent, dev, logs, check = agent_with(tmp_path, cr.DRY)
    agent.poll()
    dev.vhal.values[DIST] = 35
    agent.poll()
    assert downlink_of(tmp_path)["keys"][DIST]["pend"] == {"reported_ts": None, "reported": None}
    write_desired(tmp_path, doc({DIST: dk(36, desired_ts=T0 + 50, reported_ts=T0 + 10)}))
    agent.poll()
    assert outcomes(tmp_path) == {DIST: "superseded_local"}


def test_a_local_change_of_a_report_only_key_sets_no_pend_and_the_agent_starts_again(tmp_path: Path) -> None:
    write_desired(tmp_path, doc({DIST: dk(35)}))
    agent, dev, logs, check = agent_with(tmp_path, cr.DRY)
    agent.poll()
    dev.vhal.values[SPEED] = 0x91 if dev.vhal.values[SPEED] != 0x91 else 0x90
    dev.vhal.values[REAR] = 20.0
    agent.poll()
    assert _ledger_value(tmp_path, SPEED) == dev.vhal.values[SPEED] and _ledger_value(tmp_path, REAR) == 20.0
    assert set(downlink_of(tmp_path)["keys"]) <= set(cr.SETTABLE)
    agent.close()
    agent2, dev2, logs2, check2 = agent_with(tmp_path, cr.DRY, dev=SetDevice(dev.vhal, dev.clock))
    agent2.poll()
    assert agent2.link == "up"


def test_after_a_shell_lost_at_a_set_the_other_keys_wait_for_the_next_poll(tmp_path: Path, v2_writer: None) -> None:
    agent, dev, logs, check = agent_with(tmp_path, cr.APPLY)
    agent.poll()
    write_desired(tmp_path, v2({DIST: want(35, 36), FUEL: want(0x41, 66)}))
    sh = dev.shells[-1]
    real_send = sh.send

    def send_then_die(line: str) -> None:
        real_send(line)
        if "set-property-value" in line:
            sh.end_after = 0

    sh.send = send_then_die  # type: ignore[method-assign]
    agent.poll()
    assert agent.link == "down" and len(dev.sets) == 1
    assert not (tmp_path / "report" / cr.OUTCOME_FILE).exists()       # FUEL is not decided in that poll
    assert downlink_of(tmp_path)["keys"][DIST]["intent"] == {"desired_ts": T0 + 50, "value": 35}
    agent.poll()
    assert outcomes(tmp_path) == {DIST: "applied", FUEL: "applied"} and len(dev.sets) == 2


def test_a_restarted_dry_agent_with_nothing_new_writes_neither_file(tmp_path: Path,
                                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    write_desired(tmp_path, doc({DIST: dk(35)}))
    agent, dev, logs, check = agent_with(tmp_path, cr.DRY)
    agent.poll()
    assert outcomes(tmp_path) == {DIST: "would_apply"}
    agent.close()
    names: List[str] = []
    real = ca.write_atomic

    def spy(directory: Path, name: str, data: bytes) -> None:
        names.append(name)
        real(directory, name, data)

    monkeypatch.setattr(ca, "write_atomic", spy)
    agent2, dev2, logs2, check2 = agent_with(tmp_path, cr.DRY, dev=SetDevice(dev.vhal, dev.clock))
    agent2.poll()
    assert cr.DOWNLINK_FILE not in names and cr.OUTCOME_FILE not in names


def test_a_set_whose_send_fails_is_not_counted_sent(tmp_path: Path, v2_writer: None) -> None:
    agent, dev, logs, check = agent_with(tmp_path, cr.APPLY)
    agent.poll()
    write_desired(tmp_path, v2({DIST: want(35, 36)}))
    sh = dev.shells[-1]
    real_send = sh.send

    def refuse_the_set(line: str) -> None:
        if "set-property-value" in line:
            raise ca.vc.ShellEnded()
        real_send(line)

    sh.send = refuse_the_set  # type: ignore[method-assign]
    agent.poll()
    assert dev.sets == [] and agent.link == "down"
    assert "sets_sent" not in agent.counts
    assert downlink_of(tmp_path)["keys"][DIST]["intent"] == {"desired_ts": T0 + 50, "value": 35}


# --- the CLI ----------------------------------------------------------------------------------------------------------

class Told(Motion):
    """A subscriber whose first word comes a second after its start."""

    def __init__(self) -> None:
        super().__init__()
        self.calls: List[str] = []

    def start(self) -> None:
        self.calls.append("start")
        self.since = self.clock.monotonic()

    def stop(self) -> None:
        self.calls.append("stop")

    def word(self) -> Tuple[str, float]:
        now = self.clock.monotonic()
        return (cr.STANDS, (now + 1) * 1000) if now - self.since >= 1 else (cr.UNKNOWN, now * 1000)


def test_the_cli_runs_dry_with_its_inputs(tmp_path: Path) -> None:
    write_desired(tmp_path, doc({DIST: dk(35)}))
    vhal, clock = settle(tmp_path)
    dev = SetDevice(vhal, clock)
    motion = Told()
    motion.clock = clock
    proc = fake_proc(tmp_path / "proc", {})
    err = io.StringIO()
    rc = ca.main(["--serial", SERIAL, "--state-dir", str(tmp_path / "state"), "--report-dir", str(tmp_path / "report"),
                  "--once", "--downlink", "dry", "--desired-dir", str(tmp_path / "desired"), "--docker", "/x/docker"],
                 device=dev, clock=dev.clock, install_signals=False, err=err, proc_root=proc, motion=motion)
    assert rc == 0 and motion.calls == ["start", "stop"]
    assert outcomes(tmp_path) == {DIST: "would_apply"} and dev.sets == []


# --- cases that mutants showed untested ------------------------------------------------------------------------------

def test_a_desired_stamp_equal_to_the_files_timestamp_is_taken_and_decided(tmp_path: Path) -> None:
    d = doc({DIST: dk(35, desired_ts=T0 + 100)}, timestamp=T0 + 100)
    got, why = cr.parse_desired(raw(d), cr.DRY, BOOT)
    assert why is None and got is not None and got.keys[DIST].desired_ts == got.timestamp
    write_desired(tmp_path, d)
    agent, dev, logs, check = agent_with(tmp_path, cr.DRY)
    agent.poll()
    assert outcomes(tmp_path) == {DIST: "would_apply"}
    got, why = cr.parse_desired(raw(doc({DIST: dk(35, desired_ts=T0 + 101)}, timestamp=T0 + 100)), cr.DRY, BOOT)
    assert got is None and why == "stamp-order"


def test_row_10_before_row_11_a_scenario_wins_over_a_value_equal_to_the_cars() -> None:
    asked: List[int] = []

    def busy() -> bool:
        asked.append(1)
        return True

    d = decide(DIST, dk(35), 35, busy=busy)
    assert d.outcome == "busy_scenario" and asked == [1]


def test_row_5_before_row_7_an_expired_value_with_no_reported_stamp_is_expired_not_held() -> None:
    d = decide(DIST, dk(35, desired_ts=T0, reported_ts=None), 36, timestamp=T0 + cr.TTL_S + 1)
    assert d.kind == cr.DECIDED and d.outcome == "expired" and d.state.decided_ts == T0


def test_a_pend_on_a_temperature_is_confirmed_by_a_reported_whole_number() -> None:
    st = cr.KeyState(pend=cr.Pend(T0 + 10, 18.5))
    d = decide(LEFT, dk(22.5, desired_ts=T0 + 50, reported_ts=T0 + 40, reported=21), 21.0, state=st, version=3)
    assert d.state.pend is None and d.outcome == "would_apply"
    d = decide(LEFT, dk(22.5, desired_ts=T0 + 50, reported_ts=T0 + 40, reported=21), 21.5, state=st, version=3)
    assert d.state.pend is not None and d.outcome == "superseded_local"


def test_the_set_replys_text_is_never_logged_and_the_read_back_still_decides(tmp_path: Path, v2_writer: None,
                                                                              monkeypatch: pytest.MonkeyPatch) -> None:
    reply = "Cannot set value 35 for DISTANCE: hidden-reply-text (code 4)"
    monkeypatch.setattr(SetDevice, "answer_set", lambda self, part: reply)
    write_desired(tmp_path, v2({DIST: want(35, 36)}))
    agent, dev, logs, check = agent_with(tmp_path, cr.APPLY)
    for _ in range(cr.APPLY_CONFIRM_POLLS + 1):
        agent.poll()
    assert len(dev.sets) == 1 and outcomes(tmp_path) == {DIST: "apply_failed"}
    assert any("not the success line" in m for m in logs)
    for m in logs:
        assert "hidden-reply-text" not in m and "Cannot set" not in m and "code 4" not in m
    assert agent.counts.get("set_reply_not_success") == 1


@pytest.mark.parametrize("gated", ["marker", "boot_id"])
def test_a_gated_poll_applies_no_wish_of_a_car_that_stands(tmp_path: Path, gated: str) -> None:
    write_desired(tmp_path, doc({DIST: dk(35)}))
    agent, dev, logs, check = agent_with(tmp_path, cr.DRY)
    boot = dev.vhal.boot_id
    if gated == "marker":
        dev.vhal.marker = "0"
    else:
        dev.vhal.boot_id = None
    agent.poll()
    agent.poll()
    assert not (tmp_path / "report" / cr.OUTCOME_FILE).exists()
    dev.vhal.marker = "1"
    dev.vhal.boot_id = boot
    agent.poll()
    assert outcomes(tmp_path) == {DIST: "would_apply"}


def test_a_reported_whole_number_no_float_holds_keeps_no_value_and_leaves_no_crash(tmp_path: Path) -> None:
    huge = 10 ** 400
    entry = parsed(doc({LEFT: dk(22.5, reported=huge)}, version=3)).keys[LEFT]
    assert cr.note_local_change(cr.KeyState(), entry, ct.BY_KEY[LEFT]).pend == cr.Pend(T0 + 10, None)
    write_desired(tmp_path, doc({LEFT: dk(22.5, reported=huge)}, version=3))
    agent, dev, logs, check = agent_with(tmp_path, cr.DRY)
    dev.vhal.values[LEFT] = 20.0
    agent.poll()
    agent.poll()
    assert downlink_of(tmp_path)["keys"][LEFT]["pend"] == {"reported_ts": T0 + 10, "reported": None}
    assert agent.link == "up"


# --- the pend of a change found by the sequence gap, and more cases that were found untested -----------------------

@pytest.mark.parametrize("file_at_first_poll", [True, False], ids=["file", "no-file"])
def test_a_change_found_by_the_gap_is_confirmed_by_a_version_2_file_showing_the_cars_value(
        tmp_path: Path, v2_writer: None, file_at_first_poll: bool) -> None:
    """A change the ledger took with the switch off, found at the first apply start by the sequence gap, may have
    reached the shadow already, and the connector reports a key again only when its value changes: its pend holds no
    stamp, so a version 2 file that shows the car's value as reported confirms it, and the cloud's writes apply."""
    vhal, clock = _change_under_off(tmp_path)              # 36 -> 35 with the switch off
    later = v2({DIST: want(36, 35, desired_ts=T0 + 150, reported_ts=T0 + 100)}, timestamp=T0 + 160)
    if file_at_first_poll:
        write_desired(tmp_path, later)
    agent, dev, logs, check = agent_with(tmp_path, cr.APPLY, dev=SetDevice(vhal, clock))
    agent.poll()
    if not file_at_first_poll:
        assert downlink_of(tmp_path)["keys"][DIST]["pend"] == {"reported_ts": None, "reported": None}
        write_desired(tmp_path, later)
        agent.poll()
    assert dev.sets == ["cmd car_service set-property-value 0x11400600 0 36"]
    assert outcomes(tmp_path) == {DIST: "applied"}
    day = 86400
    write_desired(tmp_path, v2({DIST: want(35, 36, desired_ts=T0 + day + 150, reported_ts=T0 + day + 100)},
                               timestamp=T0 + day + 160))
    agent.poll()
    assert dev.sets[1:] == ["cmd car_service set-property-value 0x11400600 0 35"]
    assert outcomes(tmp_path) == {DIST: "applied"}


def test_a_change_this_poll_on_top_of_one_found_by_the_gap_holds_no_stamp(tmp_path: Path) -> None:
    """Two changes since the number accounted for, the first taken with the switch off: the pend is set at the first,
    which may be in the shadow already, so it holds no stamp although the second was taken in this poll."""
    vhal, clock = _change_under_off(tmp_path)              # 36 -> 35 with the switch off
    vhal.values[DIST] = 36                                 # and back, in the dry agent's first poll
    write_desired(tmp_path, doc({DIST: dk(35, desired_ts=T0 + 50, reported_ts=T0 + 10)}))
    agent, dev, logs, check = agent_with(tmp_path, cr.DRY, dev=SetDevice(vhal, clock))
    agent.poll()
    assert seqs(tmp_path)[DIST] == 3
    assert downlink_of(tmp_path)["keys"][DIST]["pend"] == {"reported_ts": None, "reported": None}
    assert outcomes(tmp_path) == {DIST: "superseded_local"}


def test_a_pend_confirmed_on_the_real_sequence_flow_stays_cleared(tmp_path: Path) -> None:
    """No downlink.json made by the test: a dry agent's first run with no desired file marks each settable key
    pending with no stamp; a version 2 file that shows the car's value confirms it, the key's number is accounted for,
    and the pend does not come back, at a later stamp or a poll with no desired file."""
    agent, dev, logs, check = agent_with(tmp_path, cr.DRY, settled=False)
    agent.poll()
    assert downlink_of(tmp_path)["keys"][DIST]["pend"] == {"reported_ts": None, "reported": None}
    write_desired(tmp_path, v2({DIST: want(35, 36, desired_ts=T0 + 50, reported_ts=T0 + 10)}))
    agent.poll()
    assert outcomes(tmp_path) == {DIST: "would_apply"}
    assert downlink_of(tmp_path)["keys"][DIST]["pend"] is None
    assert downlink_of(tmp_path)["keys"][DIST]["seq"] == seqs(tmp_path)[DIST]
    write_desired(tmp_path, v2({DIST: want(35, 36, desired_ts=T0 + 90, reported_ts=T0 + 10)}, timestamp=T0 + 95))
    agent.poll()
    assert decision_of(tmp_path, DIST) == {"desired_ts": T0 + 90, "outcome": "would_apply"}
    (tmp_path / "desired" / cr.DESIRED_FILE).unlink()
    agent.poll()
    assert downlink_of(tmp_path)["keys"][DIST]["pend"] is None
    assert downlink_of(tmp_path)["keys"][DIST]["seq"] == seqs(tmp_path)[DIST]
    assert dev.sets == []


def test_a_third_value_on_a_later_poll_while_the_set_lags_is_a_local_change_with_a_pend(tmp_path: Path,
                                                                                        v2_writer: None) -> None:
    """The lag path: the set has not taken effect in its own poll, and before the next poll the user picks the
    third code. The read-back decides superseded_local, rule 1 takes the value with a pend, and a later desired stamp
    whose report is not newer than the pend's loses."""
    tire = "0x11400602"                  # codes 0x70, 0x71 and 0x72; the AVD holds 0x71
    write_desired(tmp_path, v2({tire: want(0x70, 0x71)}))
    agent, dev, logs, check = agent_with(tmp_path, cr.APPLY)
    dev.mode = "refuse"                  # the set takes no effect
    agent.poll()
    assert len(dev.sets) == 1
    assert downlink_of(tmp_path)["keys"][tire]["intent"] == {"desired_ts": T0 + 50, "value": 0x70}
    dev.vhal.values[tire] = 0x72
    agent.poll()
    assert outcomes(tmp_path) == {tire: "superseded_local"}
    assert downlink_of(tmp_path)["keys"][tire]["pend"] == {"reported_ts": T0 + 10, "reported": 0x71}
    write_desired(tmp_path, v2({tire: want(0x71, 0x72, desired_ts=T0 + 90, reported_ts=T0 + 10)}, timestamp=T0 + 95))
    agent.poll()
    assert decision_of(tmp_path, tire) == {"desired_ts": T0 + 90, "outcome": "superseded_local"}
    assert len(dev.sets) == 1


def test_a_set_answered_by_no_marker_kills_the_shell_and_keeps_the_intent(tmp_path: Path, v2_writer: None) -> None:
    """The shell answers nothing after the set's line: within ACK_TIMEOUT_S the link is down and the shell closed, the
    intent stays on disk, and the next poll decides it by read-back without sending it again."""
    agent, dev, logs, check = agent_with(tmp_path, cr.APPLY)
    agent.poll()
    write_desired(tmp_path, v2({DIST: want(35, 36)}))
    sh = dev.shells[-1]
    real_send = sh.send

    def hang_at_the_set(line: str) -> None:
        if "set-property-value" in line:
            sh.hang = True
        real_send(line)

    sh.send = hang_at_the_set  # type: ignore[method-assign]
    agent.poll()
    assert agent.link == "down" and sh.closed and report_of(tmp_path)["cockpit_link"] == "down"
    assert len(dev.sets) == 1 and not (tmp_path / "report" / cr.OUTCOME_FILE).exists()
    assert downlink_of(tmp_path)["keys"][DIST]["intent"] == {"desired_ts": T0 + 50, "value": 35}
    agent.poll()
    assert outcomes(tmp_path) == {DIST: "applied"} and len(dev.sets) == 1


def test_an_open_intent_whose_key_gives_no_value_waits_for_it(tmp_path: Path, v2_writer: None) -> None:
    """With an intent open, a poll whose --get of the key's property gives no value line decides nothing and raises
    nothing; the poll that reads the value again decides it."""
    write_desired(tmp_path, v2({DIST: want(35, 36)}))
    agent, dev, logs, check = agent_with(tmp_path, cr.APPLY)
    dev.mode, dev.lag = "lag", 1           # the set in effect two lines later
    agent.poll()
    assert downlink_of(tmp_path)["keys"][DIST]["intent"] == {"desired_ts": T0 + 50, "value": 35}
    dev.vhal.raw[0x11400600] = []
    agent.poll()
    assert agent.link == "up" and not (tmp_path / "report" / cr.OUTCOME_FILE).exists()
    assert downlink_of(tmp_path)["keys"][DIST]["intent"] == {"desired_ts": T0 + 50, "value": 35}
    del dev.vhal.raw[0x11400600]
    agent.poll()
    assert outcomes(tmp_path) == {DIST: "applied"} and len(dev.sets) == 1


def test_the_success_line_followed_by_a_second_line_is_not_a_successful_reply(tmp_path: Path, v2_writer: None,
                                                                              monkeypatch: pytest.MonkeyPatch) -> None:
    assert ca.set_succeeded([SET_OK]) and ca.set_succeeded(["", SET_OK, ""])
    assert ca.set_succeeded(["  " + SET_OK + "\r "])      # whitespace and a carriage return around the line
    assert not ca.set_succeeded([SET_OK, "a second line"]) and not ca.set_succeeded([])
    real = SetDevice.answer_set
    monkeypatch.setattr(SetDevice, "answer_set", lambda self, part: real(self, part) + "; echo a second line")
    write_desired(tmp_path, v2({DIST: want(35, 36)}))
    agent, dev, logs, check = agent_with(tmp_path, cr.APPLY)
    agent.poll()
    assert agent.counts.get("set_reply_not_success") == 1
    assert outcomes(tmp_path) == {DIST: "applied"}       # the read-back decides


# --- two small cases, a first run's changes, and the window on the connector's new form -------------------------------

def test_a_pend_taken_beside_a_whole_number_reported_temperature_keeps_a_float_and_starts_again(tmp_path: Path) -> None:
    """The pend keeps 20.0, not 20, so parse_state takes it at the next start."""
    write_desired(tmp_path, v2({LEFT: want(22.5, 20, reported_ts=T0 + 10)}))
    agent, dev, logs, check = agent_with(tmp_path, cr.DRY)
    dev.vhal.values[LEFT] = 20.0                      # the user, in the poll that reads the file
    agent.poll()
    agent.close()
    pend = downlink_of(tmp_path)["keys"][LEFT]["pend"]
    assert pend == {"reported_ts": T0 + 10, "reported": 20.0} and type(pend["reported"]) is float
    again, _dev, _logs, _docker = agent_with(tmp_path, cr.DRY, dev=SetDevice(dev.vhal, dev.clock))
    assert again.dl[LEFT].pend == cr.Pend(T0 + 10, 20.0)


def test_a_pend_with_no_stamp_is_not_confirmed_by_an_entry_with_no_reported_stamp() -> None:
    """An entry whose reported_ts is null confirms nothing, even when its
    reported value is the car's."""
    held = cr.KeyState(pend=cr.Pend(None, None))
    got = decide(DIST, dk(35, reported_ts=None, reported=36), 36, held, version=3)
    assert got.kind == cr.HOLD and got.state.pend == cr.Pend(None, None)


def test_a_change_taken_at_a_first_run_holds_no_stamp(tmp_path: Path) -> None:
    """No ledger at the start, beside a shadow that holds the car's values: the first poll's changes are
    no news to the shadow, so their pends hold no stamp, the file's reported value confirms them, and a later write
    is decided by the stamps."""
    write_desired(tmp_path, v2({DIST: want(35, 36, desired_ts=T0 + 5, reported_ts=T0 + 10)}))
    agent, dev, logs, check = agent_with(tmp_path, cr.DRY, settled=False)
    agent.poll()
    assert outcomes(tmp_path) == {DIST: "superseded_local"}                # its write is older than the car's report
    assert downlink_of(tmp_path)["keys"][DIST]["pend"] is None             # confirmed in the same poll
    assert downlink_of(tmp_path)["keys"][FUEL]["pend"] == {"reported_ts": None, "reported": None}
    write_desired(tmp_path, v2({DIST: want(35, 36, desired_ts=T0 + 50, reported_ts=T0 + 10)}, timestamp=T0 + 60))
    agent.poll()
    assert decision_of(tmp_path, DIST) == {"desired_ts": T0 + 50, "outcome": "would_apply"}
    dev.vhal.values[DIST] = 35                                             # a change after the first poll keeps the file's stamp
    agent.poll()
    assert downlink_of(tmp_path)["keys"][DIST]["pend"] == {"reported_ts": T0 + 10, "reported": 36}


def test_a_key_first_taken_by_a_first_runs_later_poll_keeps_the_files_stamp(tmp_path: Path) -> None:
    """A key with no value at a first run's first poll: its first value, at a later poll, is a change like any other and its
    pend keeps the file's reported stamp and value."""
    vhal = FakeVhal()
    vhal.raw[int(FUEL, 16)] = []
    write_desired(tmp_path, v2({FUEL: want(0x41, 0x40, desired_ts=T0 + 50, reported_ts=T0 + 10)}))
    agent, dev, logs, check = agent_with(tmp_path, cr.DRY, dev=SetDevice(vhal, FakeClock()), settled=False)
    agent.poll()
    assert FUEL not in seqs(tmp_path) and downlink_of(tmp_path)["keys"][DIST]["pend"] == {"reported_ts": None, "reported": None}
    del vhal.raw[int(FUEL, 16)]
    agent.poll()
    assert seqs(tmp_path)[FUEL] == 1
    assert downlink_of(tmp_path)["keys"][FUEL]["pend"] == {"reported_ts": T0 + 10, "reported": 0x40}


def test_a_key_first_taken_on_a_run_with_a_ledger_keeps_the_files_stamp(tmp_path: Path) -> None:
    """This is for a first run only: with a ledger at the start, a key not yet in it that is taken in the poll that
    reads a version 2 file (its sequence number 1) keeps the file's reported stamp and value in its pend."""
    vhal = FakeVhal()
    vhal.raw[int(FUEL, 16)] = []                           # the first run's poll takes no value for FUEL: the ledger has no entry
    settle(tmp_path, vhal)
    assert FUEL not in json.loads((tmp_path / "state" / ca.LEDGER_FILE).read_text(encoding="ascii"))["props"]
    del vhal.raw[int(FUEL, 16)]
    write_desired(tmp_path, v2({FUEL: want(0x41, 0x40, desired_ts=T0 + 50, reported_ts=T0 + 10)}))
    agent, dev, logs, check = agent_with(tmp_path, cr.DRY, dev=SetDevice(vhal, FakeClock()))
    agent.poll()
    assert seqs(tmp_path)[FUEL] == 1
    assert downlink_of(tmp_path)["keys"][FUEL]["pend"] == {"reported_ts": T0 + 10, "reported": 0x40}


def _after_an_apply(tmp_path: Path) -> Tuple["ca.Agent", SetDevice]:
    write_desired(tmp_path, v2({DIST: want(35, 36)}))
    agent, dev, logs, check = agent_with(tmp_path, cr.APPLY)
    agent.poll()
    assert outcomes(tmp_path) == {DIST: "applied"} and dev.vhal.values[DIST] == 35
    return agent, dev


def test_cxa_a_poll_between_the_delta_and_the_gets_answer_holds_then_the_write_applies(tmp_path: Path) -> None:
    """The window probe cxa on the connector's new form: the window file carries no reported
    view for the key, so the poll holds and nothing is consumed; the answer's file applies the write."""
    agent, dev = _after_an_apply(tmp_path)
    write_desired(tmp_path, v2({DIST: want(36, None, desired_ts=T0 + 500, reported_ts=None)}, timestamp=T0 + 500))
    agent.poll()
    assert decision_of(tmp_path, DIST) == {"desired_ts": T0 + 50, "outcome": "applied"} and len(dev.sets) == 1
    write_desired(tmp_path, v2({DIST: want(36, 35, desired_ts=T0 + 500, reported_ts=T0 + 200)}, timestamp=T0 + 501))
    agent.poll()
    assert len(dev.sets) == 2 and dev.vhal.values[DIST] == 36
    assert decision_of(tmp_path, DIST) == {"desired_ts": T0 + 500, "outcome": "applied"}


def test_ctla_the_same_write_seen_only_after_the_gets_answer_is_applied(tmp_path: Path) -> None:
    agent, dev = _after_an_apply(tmp_path)
    write_desired(tmp_path, v2({DIST: want(36, 35, desired_ts=T0 + 500, reported_ts=T0 + 200)}, timestamp=T0 + 501))
    agent.poll()
    assert len(dev.sets) == 2 and dev.vhal.values[DIST] == 36
    assert decision_of(tmp_path, DIST) == {"desired_ts": T0 + 500, "outcome": "applied"}


def test_cxa2_case_a_then_a_later_cloud_write_in_the_window_holds_then_applies(tmp_path: Path) -> None:
    """The window probe cxa2 on the new form: a plain apply, then a cloud write stamped after the car's report,
    seen first in the window file (no reported view), then in the answer's."""
    write_desired(tmp_path, v2({DIST: want(36, 36, desired_ts=T0 + 5, reported_ts=T0 + 10)}))
    agent, dev, logs, check = agent_with(tmp_path, cr.APPLY)
    agent.poll()
    dev.vhal.values[DIST] = 35                # the user, in the car
    agent.poll()
    write_desired(tmp_path, v2({DIST: want(36, None, desired_ts=T0 + 500, reported_ts=None)}, timestamp=T0 + 500))
    agent.poll()
    assert dev.sets == [] and outcome_of(tmp_path)["keys"][DIST]["desired_ts"] == T0 + 5
    write_desired(tmp_path, v2({DIST: want(36, 35, desired_ts=T0 + 500, reported_ts=T0 + 200)}, timestamp=T0 + 501))
    agent.poll()
    assert dev.sets == ["cmd car_service set-property-value 0x11400600 0 36"] and dev.vhal.values[DIST] == 36
    assert decision_of(tmp_path, DIST) == {"desired_ts": T0 + 500, "outcome": "applied"}


# --- after a dry run, and the report's time ---------------------------------------------------------------------------

def test_a_wish_dry_would_have_applied_is_applied_by_a_restart_with_apply(tmp_path: Path, v2_writer: None) -> None:
    write_desired(tmp_path, v2({DIST: want(35, 36)}))
    agent, dev, _logs, _check = agent_with(tmp_path, cr.DRY)
    agent.poll()
    assert outcomes(tmp_path) == {DIST: "would_apply"} and dev.sets == []
    agent.close()
    agent2, dev2, _logs2, _check2 = agent_with(tmp_path, cr.APPLY, dev=SetDevice(dev.vhal, dev.clock))
    agent2.poll()
    assert dev2.sets == ["cmd car_service set-property-value 0x11400600 0 35"] and outcomes(tmp_path) == {DIST: "applied"}
    agent2.poll()
    assert len(dev2.sets) == 1


def test_only_a_dry_word_is_decided_again_and_only_under_apply_at_its_own_stamp() -> None:
    mark = cr.value_mark(35)
    for word in cr.OUTCOMES:
        for switch in (cr.DRY, cr.APPLY):
            st = cr.KeyState(decided_ts=T0 + 50, outcome=word, decided_sha256=mark)
            d = decide(DIST, dk(35, reported=36), 36, state=st, switch=switch, version=3)
            assert d.kind == (cr.WRITE if (word, switch) == ("would_apply", cr.APPLY) else cr.NOTHING), (word, switch)
    later = cr.KeyState(decided_ts=T0 + 51, outcome="would_apply", decided_sha256=mark)
    assert decide(DIST, dk(35, reported=36), 36, state=later, switch=cr.APPLY, version=3).kind == cr.NOTHING
    st = cr.KeyState(decided_ts=T0 + 50, outcome="would_apply", decided_sha256=mark, pend=cr.Pend(None, None))
    d = decide(DIST, dk(35, reported=20), 36, state=st, switch=cr.APPLY, version=3)
    assert d.outcome == "superseded_local"          # a change in the car since the dry run wins


def test_the_reports_time_is_set_again_after_the_scenario_query(tmp_path: Path, v2_writer: None) -> None:
    """The query and the set may each wait long: together with the poll they would pass the connector's bound on its age."""
    report = tmp_path / "report" / ca.REPORT_FILE
    seen: List[float] = []

    class Slow(Check):
        def __call__(self) -> bool:
            os.utime(report, (1000, 1000))          # the time that passed while the query ran
            return super().__call__()

    write_desired(tmp_path, v2({DIST: want(35, 36)}))
    agent, dev, _logs, _check = agent_with(tmp_path, cr.APPLY, check=Slow(fake_proc(tmp_path / "proc", {})))
    answer = dev.answer_set

    def answer_set(part: Any) -> Any:
        seen.append(report.stat().st_mtime)
        return answer(part)

    dev.answer_set = answer_set                     # type: ignore[method-assign]
    agent.poll()
    assert len(seen) == 1 and seen[0] > 1000


def test_a_desired_file_nobody_writes_any_more_decides_nothing_until_it_changes(tmp_path: Path, v2_writer: None, monkeypatch: Any) -> None:
    """The file of a killed connector, met with the gate closed: the age counts through the polls that decide nothing, and a
    step of the wall clock, forward or back, neither ends nor prolongs it."""
    write_desired(tmp_path, v2({DIST: want(35, 36)}))
    agent, dev, _logs, _check = agent_with(tmp_path, cr.APPLY)
    marker, dev.vhal.marker = dev.vhal.marker, "0"
    agent.poll()
    agent.clock.sleep(cr.DESIRED_STILL_S + 1)
    monkeypatch.setattr(ca.time, "time", lambda: 0.0)
    dev.vhal.marker = marker
    agent.poll()
    assert dev.sets == [] and not (tmp_path / "report" / cr.OUTCOME_FILE).exists()
    write_desired(tmp_path, dict(v2({DIST: want(35, 36, made=round(dev.clock.t * 1000))}), timestamp=T0 + 181))  # a new wish
    agent.poll()
    assert dev.sets == ["cmd car_service set-property-value 0x11400600 0 35"] and outcomes(tmp_path) == {DIST: "applied"}


def test_a_live_connector_writes_an_open_wish_anew_before_the_agent_calls_its_file_still() -> None:
    from test_sdv_connector import CONNECTOR_DIR
    text = (CONNECTOR_DIR / "cockpit.py").read_text(encoding="utf-8")
    found = re.search(r"^DESIRED_MAX_AGE_S = ([0-9]+) ", text, re.M)
    assert found is not None and int(found.group(1)) + 30 <= cr.DESIRED_STILL_S <= int(found.group(1)) + 120


# --- the last refusal, for the screen ---------------------------------------------------------------------------------

def refused_of(tmp_path: Path) -> Optional[Dict[str, Any]]:
    p = tmp_path / "report" / cr.REFUSED_FILE
    return json.loads(p.read_text(encoding="ascii")) if p.exists() else None


def a_refusal(tmp_path: Path, switch: str = cr.APPLY) -> Tuple["ca.Agent", SetDevice, List[str], Motion]:
    """An agent that has just refused a wish for the distance unit, as the car moved."""
    motion = Motion()
    write_desired(tmp_path, v2({DIST: want(35, 36)}))
    agent, dev, logs, _check = agent_with(tmp_path, switch, motion=motion)
    motion.moves()
    agent.poll()
    return agent, dev, logs, motion


NOT_STANDING = {"version": 1, "key": DIST, "reason": "not_standing"}


def test_the_refusals_are_the_outcomes_that_did_not_meet_a_wish() -> None:
    assert set(cr.OUTCOMES) - set(cr.REFUSALS) == {"applied", "same", "would_apply"}


def test_a_refused_wish_is_told_until_the_next_one_is_applied(tmp_path: Path, v2_writer: None) -> None:
    agent, dev, _logs, motion = a_refusal(tmp_path)
    assert refused_of(tmp_path) == NOT_STANDING
    write_desired(tmp_path, v2({}))                              # the connector cleared the wish: the word stays
    agent.poll()
    assert refused_of(tmp_path) == NOT_STANDING
    write_desired(tmp_path, v2({FUEL: want(7, 66, desired_ts=T0 + 60)}))
    agent.poll()
    assert refused_of(tmp_path) == {"version": 1, "key": FUEL, "reason": "out_of_range"}      # the last one only
    write_desired(tmp_path, v2({DIST: want(35, 36, desired_ts=T0 + 70)}))
    motion.stands(0.9)
    agent.poll()
    assert outcomes(tmp_path)[DIST] == "applied" and refused_of(tmp_path) is None


def test_the_same_refusal_again_changes_the_file_and_counts_its_time_anew(tmp_path: Path, v2_writer: None) -> None:
    agent, dev, _logs, _motion = a_refusal(tmp_path)
    p = tmp_path / "report" / cr.REFUSED_FILE
    seen = [p.read_bytes()]
    for n in (1, 2):
        dev.clock.t += ca.REFUSAL_SHOWN_S - 10
        write_desired(tmp_path, v2({DIST: want(35, 36, desired_ts=T0 + 60 + n, made=round(dev.clock.t * 1000))}))
        agent.poll()
        agent.poll()                                             # not decided again: the bytes stay
        assert refused_of(tmp_path) == NOT_STANDING and p.read_bytes() != seen[-1]
        seen.append(p.read_bytes())
    dev.clock.t += ca.REFUSAL_SHOWN_S + 1
    agent.poll()
    assert refused_of(tmp_path) is None


@pytest.mark.parametrize("fuel_ts, told", [(0, True), (-1, True), (1, False)])
def test_only_a_wish_with_a_newer_stamp_takes_the_refusal_away(tmp_path: Path, v2_writer: None, fuel_ts: int, told: bool) -> None:
    """Two wishes of one file, decided in one poll: the distance unit is refused, then the fuel unit is applied."""
    motion = Motion()
    a, b = T0 + 60, T0 + 60 + fuel_ts
    write_desired(tmp_path, v2({DIST: want(7, 36, desired_ts=a), FUEL: want(65, 66, desired_ts=b)}))
    agent, dev, _logs, _check = agent_with(tmp_path, cr.APPLY, motion=motion)
    motion.stands(0.9)
    agent.poll()
    assert outcomes(tmp_path) == {DIST: "out_of_range", FUEL: "applied"}
    assert refused_of(tmp_path) == ({"version": 1, "key": DIST, "reason": "out_of_range"} if told else None)


def test_a_wish_that_finds_its_value_takes_the_refusal_away(tmp_path: Path, v2_writer: None) -> None:
    agent, dev, _logs, motion = a_refusal(tmp_path)
    write_desired(tmp_path, v2({DIST: want(36, 36, desired_ts=T0 + 70)}))
    motion.stands(0.9)
    agent.poll()
    assert outcomes(tmp_path)[DIST] == "same" and refused_of(tmp_path) is None


def test_the_refusal_goes_after_its_time_and_its_file_is_kept_young_until_then(tmp_path: Path, v2_writer: None) -> None:
    agent, dev, _logs, _motion = a_refusal(tmp_path)
    p = tmp_path / "report" / cr.REFUSED_FILE
    os.utime(p, (T0, T0))
    dev.clock.t += ca.REFUSAL_SHOWN_S
    agent.poll()
    assert refused_of(tmp_path) == NOT_STANDING and p.stat().st_mtime > T0
    dev.clock.t += 1
    agent.poll()
    assert refused_of(tmp_path) is None
    agent.poll()
    assert refused_of(tmp_path) is None                          # the wish still stands in the file and is not decided again


def test_the_refusal_goes_with_the_desired_file_also_while_the_link_is_down(tmp_path: Path, v2_writer: None) -> None:
    agent, _dev, _logs, _motion = a_refusal(tmp_path)
    (tmp_path / "desired" / cr.DESIRED_FILE).unlink()            # the connector takes it away when the consent goes
    agent.close()
    agent._connect = lambda: False  # type: ignore[method-assign]
    agent.poll()
    assert refused_of(tmp_path) is None


@pytest.mark.parametrize("switch", [cr.OFF, cr.DRY, cr.APPLY])
def test_a_start_and_a_clean_stop_leave_no_refusal(tmp_path: Path, v2_writer: None, switch: str) -> None:
    agent, _dev, _logs, _motion = a_refusal(tmp_path)
    left = (tmp_path / "report" / cr.REFUSED_FILE).read_bytes()
    agent.stop()
    assert refused_of(tmp_path) is None
    (tmp_path / "report" / cr.REFUSED_FILE).write_bytes(left)    # a killed agent's
    agent_with(tmp_path, switch, settled=False)
    assert refused_of(tmp_path) is None


def test_a_dry_agent_tells_no_refusal(tmp_path: Path) -> None:
    a_refusal(tmp_path, cr.DRY)
    assert outcomes(tmp_path) == {DIST: "not_standing"} and refused_of(tmp_path) is None


def test_a_refusal_that_cannot_be_written_changes_nothing_else(tmp_path: Path, v2_writer: None,
                                                               monkeypatch: pytest.MonkeyPatch) -> None:
    real = ca.write_atomic

    def full(directory: Path, name: str, data: bytes) -> None:
        if name == cr.REFUSED_FILE:
            raise OSError(28, "No space left on device")
        real(directory, name, data)
    monkeypatch.setattr(ca, "write_atomic", full)
    agent, _dev, logs, _motion = a_refusal(tmp_path)
    agent.poll()
    assert outcomes(tmp_path) == {DIST: "not_standing"} and refused_of(tmp_path) is None
    assert len([x for x in logs if "the last refusal's file failed (OSError)" in x]) == 1
