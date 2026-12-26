"""An update as its user and its vehicle meet it (sdv/ota: ota_update.py, and ota-lite with ota.information, ota.vehicle and
ota.listed): UN R156, chapter 7.2.

  1  the statement's `information` and `rxswin`: their form, and that a statement without them reads as before;
  2  the user is told first: nothing is taken, pulled or spent before the answer to this very offer; no, yes, a yes that
     waits for the vehicle, and how it ended, told afterwards and after a reboot, from a stop at any moment;
  3  the vehicle's energy and its word that it cannot be driven: unknown refuses, and both are read again before the stop;
  4  a listed image needs its statement too once a release key is pinned;
  5  the statement of each admitted image is kept.

Uses the stand-ins of test_sdv_ota.py and test_sdv_ota_lite_release.py. Does not demonstrate: a person who reads the text, a
vehicle that reports its energy, or one that prevents driving.
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

import test_sdv_ota as base
import test_sdv_ota_cuts as cuts
import test_sdv_ota_lite_release as rel
from test_sdv_ota_lite_release import host, ota, rh  # noqa: F401  (fixtures)

_saved, sys.dont_write_bytecode = sys.dont_write_bytecode, True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "sdv" / "ota"))
import ota_update  # noqa: E402
import vehicle_standin  # noqa: E402
sys.dont_write_bytecode = _saved

FIX = Path(__file__).resolve().parent / "fixtures" / "ota" / "release"
INFO = {"purpose": "This update changes when the hazard warning lights come on by themselves.", "kind": "safety",
        "changes": ["The hazard warning lights stay on until the brake is released further."], "duration_min": 2,
        "unavailable": ["The hazard warning lights do not come on by themselves."],
        "instructions": ["Park the vehicle in a safe place and apply the parking brake."]}
NEW: Dict[str, Any] = {"information": INFO, "compat": {"ota_lite_min": "1.2.0"}}
needs = pytest.mark.skipif(bool(rel.MISSING), reason=str(rel.MISSING))


def _st(**over: Any) -> Dict[str, Any]:
    st = json.loads((FIX / "statement.json").read_text(encoding="utf-8"))
    st["compat"]["ota_lite_min"] = "1.2.0"
    st.update(over)
    return st


# --- 1: the statement ------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("over", [
    {}, {"information": INFO}, {"information": dict(INFO, manual="Chapter 4, hazard warning lights", unavailable=[])},
    {"information": dict(INFO, function="f" * 40)},
    {"rxswin": [{"regulation": "R79", "code": ""}]}, {"rxswin": [{"regulation": "R48", "code": "R48-0001/A"}, {"regulation": "R13", "code": ""}]},
])
def test_1_the_new_fields_are_taken(ota, over):  # noqa: F811
    assert ota.release.statement_problems(_st(**over)) == []


def test_1_a_statement_of_before_reads_as_before(ota):  # noqa: F811
    old = json.loads((FIX / "statement.json").read_text(encoding="utf-8"))
    assert "information" not in old and ota.release.statement_problems(old) == []


def test_1_the_longest_information_fits_a_statement(ota):  # noqa: F811
    long = {k: ["%d" % n + "x" * 159 for n in range(4)] for k in ("changes", "unavailable", "instructions")}
    st = _st(information=dict(long, purpose="x" * 200, kind="recall", duration_min=600, manual="x" * 200, function="x" * 40))
    assert ota.release.statement_problems(st) == [] and len(ota.release.canonical(st)) <= ota.release.MAX_BYTES


BAD_INFO: Dict[str, Dict[str, Any]] = {"a function over 40": {"function": "x" * 41}, "an empty function": {"function": ""},
            "no purpose": {"purpose": None}, "an empty text": {"purpose": ""}, "a text over 200": {"purpose": "x" * 201},
            "a text with a line end": {"purpose": "a\nb"}, "a text with a space at its end": {"purpose": "a "},
            "not ASCII": {"purpose": "\u00fcber"}, "another kind": {"kind": "other"}, "no change": {"changes": []},
            "five changes": {"changes": list("abcde")}, "a change twice": {"changes": ["a", "a"]}, "no minutes": {"duration_min": 0},
            "minutes as a text": {"duration_min": "2"}, "no instruction": {"instructions": []}, "no unavailable list": {"unavailable": None},
            "another field": {"more": "x"}}
BAD: Dict[str, Dict[str, Any]] = {k: {"information": {a: b for a, b in dict(INFO, **v).items() if b is not None}} for k, v in BAD_INFO.items()}
BAD.update({"no rxswin": {"rxswin": []}, "a regulation by its long name": {"rxswin": [{"regulation": "UN R79", "code": ""}]},
            "no code": {"rxswin": [{"regulation": "R79"}]}, "a code over 40": {"rxswin": [{"regulation": "R79", "code": "x" * 41}]},
            "a pair twice": {"rxswin": [{"regulation": "R79", "code": ""}] * 2},
            "information for an older ota-lite": {"information": INFO, "compat": dict(_st()["compat"], ota_lite_min="1.1.9")},
            "rxswin for an older ota-lite": {"rxswin": [{"regulation": "R79", "code": ""}], "compat": dict(_st()["compat"], ota_lite_min="0.9.9")},
            "the guest with an L4T": {"host_role": "pi4-linux"}, "the orin without one": {
                "compat": {k: v for k, v in _st()["compat"].items() if k != "l4t"}}})


@pytest.mark.parametrize("what", sorted(BAD))
def test_1_another_form_is_refused(ota, what):  # noqa: F811
    assert ota.release.statement_problems(_st(**BAD[what])) != []


def test_1_the_guest_is_a_target_without_an_l4t(ota):  # noqa: F811
    compat = {k: v for k, v in _st()["compat"].items() if k != "l4t"}
    assert ota.release.statement_problems(_st(host_role="pi4-linux", compat=compat)) == []
    assert ota.release.statement_problems(_st(host_role="pi4-linux", compat=dict(compat, ota_lite_min="1.1.0"))) != []


# --- 2: the user -----------------------------------------------------------------------------------------------------------

def _section(r: Any, **over: Any) -> Dict[str, Any]:
    s = dict(r.section(), **over)
    if "listed" not in over:
        del s["listed"]
    return s


def _update(r: Any) -> Optional[Dict[str, Any]]:
    p = r.h.status_dir / "update.json"
    return json.loads(p.read_text(encoding="ascii")) if p.exists() else None


def _answer(r: Any, word: str, **over: Any) -> None:
    u = _update(r)
    assert u is not None
    (r.h.spool_dir / "update-answer.json").write_text(json.dumps(dict({"statement": u["statement"], "ask": u["ask"], "answer": word}, **over)))


def _offered(r: Any, how: str = "confirm", **over: Any) -> Any:
    """v4 runs, and v5's record is offered to the user by the updater returned."""
    r.write()
    r.put(r.v4, seq=1)
    assert r.apply(r.v4) == "applied"
    section = _section(r, information=how, **over)
    if "bench" in section.get("vehicle", {}):
        del section["release_key"]
    r.write(section=section)
    r.put(r.v5, seq=2, **NEW)
    r.h.spool(r.v5.image_id)
    u = r.updater()
    u.run_start()
    assert cuts._polls(r, u, 1) == []
    return u


@needs
def test_2_the_user_is_told_and_nothing_is_touched_before_the_yes(rh):  # noqa: F811
    u = _offered(rh)
    calls, state = rh.pulled_app(), rh.release_state()
    assert cuts._polls(rh, u, 30) == [] and rh.pulled_app() == calls and rh.release_state() == state
    assert cuts._running(rh.h) == [rh.v4.image_id] and not (rh.h.state / "record.json").exists()
    shown = _update(rh)
    assert shown is not None
    assert (shown["state"], shown["app_version"], shown["confirm"], shown["information"]) == ("offered", "1.4.0", True, INFO)
    _answer(rh, "shown")                                                     # read, not yet agreed to
    assert cuts._polls(rh, u, 3) == []
    _answer(rh, "yes")
    assert cuts._polls(rh, u, 1) == ["applied"] and cuts._running(rh.h) == [rh.v5.image_id]
    after = _update(rh)
    assert after is not None and after["state"] == "applied" and after["information"]["changes"] == INFO["changes"]
    (rh.h.spool_dir / "update-answer.json").unlink()
    cuts._power_cut(rh.h)                                                    # /run is empty: still told
    v = rh.updater()
    v.run_start()
    assert _update(rh) == after


@needs
def test_2_shown_needs_the_screen_and_no_yes(rh):  # noqa: F811
    u = _offered(rh, "shown")
    assert cuts._polls(rh, u, 5) == []
    _answer(rh, "shown")
    assert cuts._polls(rh, u, 1) == ["applied"]


@needs
def test_2_a_no_refuses_and_is_not_asked_again(rh):  # noqa: F811
    u = _offered(rh)
    _answer(rh, "no")
    assert cuts._polls(rh, u, 5) == ["refused"] and base.refusals(rh.h)[-1][0] == "consent"
    got = _update(rh)
    assert got is not None and (got["state"], got["step"], got["said"]["answer"]) == ("refused", "consent", "no")
    assert cuts._running(rh.h) == [rh.v4.image_id] and rh.release_state()["spent"]["test"] == 1


@needs
def test_2_an_answer_from_before_the_question_counts_for_nothing(rh, monkeypatch):  # noqa: F811
    """Its `ask` can be guessed: it is the time."""
    u = _offered(rh)
    got = _update(rh)
    assert got is not None
    rh.h.spool(rh.v4.image_id)                                               # what runs: the offer goes
    cuts._polls(rh, u, 1)
    assert _update(rh) is None
    ask = int(u.wall()) + 1
    (rh.h.spool_dir / "update-answer.json").write_text(json.dumps({"statement": got["statement"], "ask": ask, "answer": "no"}))
    monkeypatch.setattr(u, "wall", lambda: float(ask))
    rh.h.spool(rh.v5.image_id)
    assert cuts._polls(rh, u, 5) == []
    got = _update(rh)
    assert got is not None and (got["state"], got["ask"]) == ("offered", ask)
    _answer(rh, "yes")
    assert cuts._polls(rh, u, 1) == ["applied"]


@needs
def test_2_a_restart_under_the_same_clock_puts_a_question_of_another_number(rh, monkeypatch):  # noqa: F811
    """A clock without a battery says the same second in two starts, and the cockpit app keeps its answer over both."""
    _offered(rh)
    first = _update(rh)
    assert first is not None
    v = rh.updater()
    monkeypatch.setattr(v, "wall", lambda: float(first["ask"]))
    v.run_start()
    cuts._polls(rh, v, 1)
    _answer(rh, "yes", ask=first["ask"])                                     # what the app kept
    assert cuts._polls(rh, v, 3) == []
    again = _update(rh)
    assert again is not None and (again["state"], again["ask"]) == ("offered", first["ask"] + 1)
    (rh.h.state / "update-ask").write_bytes(b"no number")                    # it counts as not there
    w = rh.updater()
    w.run_start()
    cuts._polls(rh, w, 1)
    again = _update(rh)
    assert again is not None and again["state"] == "offered"


@needs
def test_2_a_yes_that_ran_out_is_not_shown_beside_the_question_put_again(rh):  # noqa: F811
    u = _offered(rh)
    rh.h.source.speed = 30
    _answer(rh, "yes")
    cuts._polls(rh, u, 20)
    got = _update(rh)
    assert got is not None and (got["state"], got["said"]["answer"]) == ("waiting", "yes")
    cuts._polls(rh, u, 620)
    got = _update(rh)
    assert got is not None and got["state"] == "offered" and "said" not in got


@needs
def test_2_after_a_yes_no_other_answer_is_read_and_each_is_told_with_its_time(rh):  # noqa: F811
    u = _offered(rh)
    rh.h.source.speed = 30
    _answer(rh, "shown")
    cuts._polls(rh, u, 3)
    _answer(rh, "yes")
    cuts._polls(rh, u, 3)
    _answer(rh, "no")
    assert cuts._polls(rh, u, 20) == [] and base.refusals(rh.h) == []
    rh.h.source.speed = 0
    assert cuts._polls(rh, u, 6) == ["applied"]
    lines = [e for e in rh.h.log() if e["event"] == "answer"]
    got = _update(rh)
    assert got is not None and [e["answer"] for e in lines] == ["shown", "yes"] and {e["ask"] for e in lines} == {got["ask"]}
    assert got["said"] == {"answer": "yes", "time": int(lines[1]["t_wall"])} and ota_update.parse_update(ota_update.dump(got)) == got
    for bad in ({}, {"answer": "yes"}, {"answer": "maybe", "time": 1}, {"answer": "no", "time": "1"}, "no"):
        assert ota_update.parse_update(ota_update.dump(dict(got, said=bad))) is None


@needs
@pytest.mark.parametrize("over", [{"statement": "sha256:" + "0" * 64}, {"ask": 1}, {"ask": True}, {"answer": "YES"}, {"more": 1}])
def test_2_an_answer_to_another_offer_counts_for_nothing(rh, over):  # noqa: F811
    u = _offered(rh)
    _answer(rh, "yes", **over)
    assert cuts._polls(rh, u, 3) == []


@needs
def test_2_an_answer_through_a_link_or_too_long_counts_for_nothing(rh):  # noqa: F811
    u = _offered(rh)
    _answer(rh, "yes")
    p = rh.h.spool_dir / "update-answer.json"
    data = p.read_bytes()
    p.unlink()
    (rh.tmp / "a").write_bytes(data)
    p.symlink_to(rh.tmp / "a")
    assert cuts._polls(rh, u, 2) == []
    p.unlink()
    p.write_bytes(data + b" " * 600)
    assert cuts._polls(rh, u, 2) == []


@needs
def test_2_a_yes_waits_for_the_vehicle_and_is_asked_again_when_it_is_old(rh):  # noqa: F811
    u = _offered(rh)
    rh.h.source.speed = 30
    _answer(rh, "yes")
    assert cuts._polls(rh, u, 20) == [] and rh.pulled_app() == [rh.app_ref(rh.v4)]
    first = _update(rh)
    assert first is not None and (first["state"], first["step"]) == ("waiting", "may-run")
    assert base.refusals(rh.h) == []
    cuts._polls(rh, u, 620)
    again = _update(rh)
    assert again is not None and again["state"] == "offered" and again["ask"] > first["ask"]
    rh.h.source.speed = 0                                                    # parked now, and the old yes does not count
    assert cuts._polls(rh, u, 20) == []
    _answer(rh, "yes")
    assert cuts._polls(rh, u, 1) == ["applied"]


@needs
def test_2_a_yes_for_one_statement_admits_no_other(rh):  # noqa: F811
    u = _offered(rh)
    _answer(rh, "yes")
    rh.put(rh.v5, seq=3, **dict(NEW, information=dict(INFO, purpose="Something else.")))
    assert cuts._polls(rh, u, 1) == ["refused"] and base.refusals(rh.h)[-1][0] == "consent"
    assert cuts._running(rh.h) == [rh.v4.image_id]


@needs
def test_2_a_statement_without_information_is_refused_and_not_offered(rh):  # noqa: F811
    rh.write(section=_section(rh, information="confirm"))
    rh.put(rh.v5, seq=1)
    assert rh.apply(rh.v5) == "refused" and base.refusals(rh.h)[-1][0] == "information" and _update(rh) is None


@needs
def test_2_a_newer_record_takes_the_offers_place(rh):  # noqa: F811
    u = _offered(rh)
    rh.put(rh.v6, seq=3, **NEW)
    rh.h.spool(rh.v6.image_id)
    cuts._polls(rh, u, 1)
    got = _update(rh)
    assert got is not None and got["image_id"] == rh.v6.image_id
    rh.h.spool(rh.v4.image_id)                                               # the record taken before: nothing to do or to tell
    assert cuts._polls(rh, u, 1) == [] and _update(rh) is None


@needs
def test_2_a_statement_far_on_is_found_over_several_polls_and_then_offered(ota, rh, monkeypatch):  # noqa: F811
    """The registry's statement for this image is the fifth and a poll looks at two: nothing is taken or spent on the way to the
    offer, the driver is asked once, and after the yes the record goes the whole way without a second question."""
    monkeypatch.setattr(ota.lite, "STATEMENT_LOOKUPS", 2)
    section = _section(rh, information="confirm", statements={"via": "ecr"})
    del section["test_key"]
    rh.write(section=section)
    for seq in range(1, 6):
        rel._push(rh, rh.v6 if seq == 5 else rh.v5, seq, False, "rel-%04d" % seq, **NEW)
    rh.h.spool(rh.v6.image_id)
    u = rh.updater()
    for _ in range(2):
        assert u.run_poll() is None and _update(rh) is None and not (rh.h.state / "record.json").exists()
    assert u.run_poll() is None
    word = _update(rh)
    assert word is not None and word["state"] == "offered" and word["image_id"] == rh.v6.image_id
    assert rel._spent_of(rh, "release") is None
    pulls = len(rel._statement_pulls(rh))
    assert pulls == 5 and cuts._polls(rh, u, 3) == [] and len(rel._statement_pulls(rh)) == pulls
    _answer(rh, "yes")
    assert cuts._polls(rh, u, 4) == ["applied"] and cuts._running(rh.h) == [rh.v6.image_id] and rel._spent_of(rh, "release") == 5
    word = _update(rh)
    assert word is not None and word["state"] == "applied"
    states = [e["state"] for e in rh.h.log() if e["event"] == "update"]
    assert states == ["offered", "running", "applied"]


@needs
def test_2_without_the_setting_nobody_is_asked(rh):  # noqa: F811
    rh.put(rh.v5, seq=1, **NEW)
    assert rh.apply(rh.v5) == "applied" and _update(rh) is None


@needs
@pytest.mark.parametrize("power", [False, True], ids=["kill", "power-cut"])
def test_2_a_stop_at_any_moment_leaves_the_user_a_true_word(ota, tmp_path, power):  # noqa: F811
    at, names = 0, []  # type: ignore[var-annotated]
    while True:
        r = cuts._new(ota, tmp_path / str(at))
        u = _offered(r)
        _answer(r, "yes")
        points = cuts.Points(ota, r.h, at, "before")
        try:
            with points:
                assert u.run_poll() == "applied"
        except cuts.Cut:
            pass
        else:
            break
        names.append(points.names[-1])
        if power:
            cuts._power_cut(r.h)
            r.h.spool(r.v5.image_id)
        u = r.updater()
        u.run_start()
        cuts._polls(r, u, 3)
        got = _update(r)
        if got is not None and got["state"] == "offered":                   # not taken before the stop: asked anew
            assert cuts._running(r.h) == [r.v4.image_id], names[-1]
            _answer(r, "yes")
            cuts._polls(r, u, 2)
            got = _update(r)
        run = cuts._running(r.h)
        assert got is not None and len(run) == 1, names[-1]
        assert got["state"] == ("applied" if run == [r.v5.image_id] else "refused"), names[-1]
        assert not (r.h.status_dir / "drive-request.json").exists()
        at += 1
    assert at > 25


# --- 3: the vehicle --------------------------------------------------------------------------------------------------------

def _vehicle(r: Any, **over: Any) -> None:
    v = dict({"time": r.h.clock.time(), "mono": r.h.clock.mono(), "boot": ota_update.boot_id(), "energy_pct": 80,
              "drive_inhibited": True, "source": "stand-in"}, **over)
    (r.tmp / "vehicle.json").write_text(json.dumps({k: x for k, x in v.items() if x != "absent"}))


def _with_vehicle(r: Any, **cond: Any) -> None:
    section = {k: v for k, v in r.section().items() if k != "release_key"}               # a bench: test statements only
    r.write(section=dict(section, vehicle=dict({"file": str(r.tmp / "vehicle.json"), "bench": True}, **cond)))
    r.put(r.v5, seq=1)


@needs
@pytest.mark.parametrize("over,ok", [
    ({}, True), ({"energy_pct": 50}, True), ({"energy_pct": 49.9}, False), ({"energy_pct": "absent"}, False), ({"energy_pct": True}, False),
    ({"energy_pct": 101}, False), ({"energy_pct": "80"}, False), ({"time": 0}, False), ({"time": 4e9}, False), ({"time": "absent"}, False),
    ({"time": 10 ** 400}, False), ({"time": -(10 ** 400)}, False), ({"time": float("nan")}, False), ({"time": float("inf")}, False),
    ({"energy_pct": 10 ** 400}, False), ({"energy_pct": float("nan")}, False),
    ({"source": "absent"}, False), ({"source": ""}, False), ({"drive_inhibited": False}, True)])
def test_3_the_energy_is_known_and_enough_or_the_update_is_refused(rh, over, ok):  # noqa: F811
    _with_vehicle(rh, energy_min_pct=50)
    _vehicle(rh, **over)
    assert rh.apply(rh.v5) == ("applied" if ok else "refused")
    if not ok:
        assert base.refusals(rh.h)[-1][0] == "may-run" and rh.pulled_app() == []


@needs
def test_3_no_file_refuses_and_no_section_asks_nothing(rh):  # noqa: F811
    _with_vehicle(rh, energy_min_pct=50)
    assert rh.apply(rh.v5) == "refused"
    rh.write()
    rh.put(rh.v6, seq=2)
    assert rh.apply(rh.v6) == "applied" and [e["ok"] for e in rh.h.log() if e["event"] == "vehicle"] == [False]


@needs
def test_3_the_energy_is_read_again_before_the_stop(rh):  # noqa: F811
    rh.put(rh.v4, seq=1)
    assert rh.apply(rh.v4) == "applied"
    _with_vehicle(rh, energy_min_pct=50)
    rh.put(rh.v5, seq=2)
    _vehicle(rh)
    real = rh.h.docker.call

    def call(args: Any, env: Any = None, timeout: float = 120.0) -> Any:
        if args[0] == "pull":
            _vehicle(rh, energy_pct=10)
        return real(args, env, timeout)
    rh.h.docker.call = call
    assert rh.apply(rh.v5) == "refused" and cuts._running(rh.h) == [rh.v4.image_id]


class Car:
    """A stand-in for the vehicle: while ota-lite asks for it, it says that it cannot be driven (or never does)."""

    u: Any = None                                    # an updater whose request is renewed as this clock runs: its thread runs in real time

    def __init__(self, r: Any, obeys: bool) -> None:
        self.r, self.obeys, self.seen = r, obeys, []  # type: ignore[var-annotated]
        self.sleep = r.h.clock.sleep

    def __call__(self, s: float) -> None:
        self.sleep(s)
        asking = getattr(self.u, "_asking", None)
        if asking is not None:
            with asking._lock:
                asking._last = asking._look()
                asking._write()
        self.say()

    def say(self) -> None:
        asked = ota_update.drive_requested(self.r.h.status_dir, self.r.h.clock.time())
        self.seen.append(asked)
        _vehicle(self.r, drive_inhibited=asked and self.obeys)


@needs
def test_3_driving_is_prevented_from_before_the_switch_until_it_is_settled(rh):  # noqa: F811
    _with_vehicle(rh, drive_inhibited=True)
    car = Car(rh, True)
    car.say()
    journal: List[Any] = []
    real = rh.h.docker.call

    def call(args: Any, env: Any = None, timeout: float = 120.0) -> Any:
        car.say()                                                            # the vehicle's file is written all the time
        if args[0] == "run":
            journal.append((cuts._journal(rh.h)["state"], car.seen[-1]))
        return real(args, env, timeout)
    rh.h.docker.call = call
    assert rh.apply(rh.v5, sleep=car) == "applied"
    assert journal == [("switching", True)] and car.seen[0] is False
    assert not (rh.h.status_dir / "drive-request.json").exists()


@needs
def test_3_a_vehicle_that_can_still_be_driven_refuses_the_update_and_is_let_go(rh):  # noqa: F811
    _with_vehicle(rh, drive_inhibited=True)
    car = Car(rh, False)
    assert rh.apply(rh.v5, sleep=car) == "refused" and rh.pulled_app() == [] and any(car.seen)
    assert base.refusals(rh.h) == [("may-run", "the vehicle does not say that it cannot be driven")]
    assert not (rh.h.status_dir / "drive-request.json").exists()


@needs
def test_3_a_moving_vehicle_is_not_asked_to_prevent_driving(rh):  # noqa: F811
    _with_vehicle(rh, drive_inhibited=True)
    rh.h.source.speed = 5
    car = Car(rh, True)
    assert rh.apply(rh.v5, sleep=car) == "refused" and not any(car.seen)


@needs
def test_3_a_stand_ins_word_counts_on_a_bench_only(rh):  # noqa: F811
    _with_vehicle(rh, energy_min_pct=50)
    rh.write(section=dict(rh.section(), vehicle={"file": str(rh.tmp / "vehicle.json"), "energy_min_pct": 50}))
    _vehicle(rh)
    assert rh.apply(rh.v5) == "refused" and "stand-in" in base.refusals(rh.h)[-1][1]
    _vehicle(rh, source="battery")
    (rh.h.state / "processed").unlink()
    assert rh.apply(rh.v5) == "applied"


class Stall:
    """Stand-ins for a suspended ota-lite: at the call `at` of Docker or of the journal's write the clock steps by more than the
    vehicle waits, while the real thread that renews the request has not run. The vehicle lets go and says so."""

    def __init__(self, r: Any, monkeypatch: Any, at: str, times: int = 1, obeys_after: bool = True,
                 old_word: bool = False) -> None:
        self.r, self.times, self.car, self.stops, self.gates = r, times, Car(r, True), [], 0  # type: ignore[var-annotated]
        self.car.say()
        real, updater = r.h.docker.call, sys.modules["ota_lite"].Updater

        def stall(name: str) -> None:
            if name == at and self.times > 0 and cuts._running(r.h):
                self.times -= 1
                r.h.clock.t += 60
                self.car.obeys = obeys_after
                self.car.say()
                assert self.car.seen[-1] is False                            # let go
                if old_word:                                                 # the file still says what held just before that
                    _vehicle(r, drive_inhibited=True)

        def call(args: Any, env: Any = None, timeout: float = 120.0) -> Any:
            if args[0] == "stop":
                self.stops.append(ota_update.drive_requested(r.h.status_dir, r.h.clock.time()))
            self.car.say()
            got = real(args, env, timeout)
            if args[0] == at and self.times > 0:
                self.times -= 1
                r.h.clock.t += 60
                self.car.say()
            return got
        r.h.docker.call = call
        journal = updater._write_journal

        def write(u: Any, state: str, *a: Any, **k: Any) -> Any:
            got = journal(u, state, *a, **k)
            if state == "switching":
                stall("journal")
            return got
        monkeypatch.setattr(updater, "_write_journal", write)
        gate = updater._gate_may_run

        def gated(u: Any, *a: Any, **k: Any) -> Any:
            self.gates += 1
            return gate(u, *a, **k)
        monkeypatch.setattr(updater, "_gate_may_run", gated)

    def events(self, name: str) -> List[Any]:
        return [e for e in self.r.h.log() if e["event"] == name]


def _runs_v4(r: Any) -> None:
    r.put(r.v4, seq=1)
    assert r.apply(r.v4) == "applied"
    _with_vehicle(r, drive_inhibited=True)
    r.put(r.v5, seq=2)


@needs
def test_3_a_gap_before_the_stop_takes_the_whole_gate_again(rh, monkeypatch):  # noqa: F811
    _runs_v4(rh)
    s = Stall(rh, monkeypatch, "journal")
    assert rh.apply(rh.v5, sleep=s.car) == "applied"
    assert len(s.events("gate-again")) == 1 and s.stops[0] is True           # the stop comes under a fresh request
    assert s.events("drive-request") == []


@needs
@pytest.mark.parametrize("old_word", [False, True])
def test_3_a_vehicle_let_go_before_the_stop_that_does_not_obey_again_keeps_its_version(rh, monkeypatch, old_word):  # noqa: F811
    _runs_v4(rh)
    s = Stall(rh, monkeypatch, "journal", obeys_after=False, old_word=old_word)
    assert rh.apply(rh.v5, sleep=s.car) == "refused" and s.stops == []
    assert cuts._running(rh.h) == [rh.v4.image_id] and cuts._journal(rh.h)["state"] != "switching"
    assert base.refusals(rh.h)[-1] == ("may-run", "the vehicle does not say that it cannot be driven") and not _request(rh)


@needs
def test_3_a_gap_after_the_stop_brings_the_version_back_with_no_second_gate_and_is_said(rh, monkeypatch):  # noqa: F811
    """The vehicle was let go meanwhile, so the new version does not start."""
    _runs_v4(rh)
    s = Stall(rh, monkeypatch, "stop")
    before: List[int] = []
    run = rh.h.docker.call

    def call(args: Any, env: Any = None, timeout: float = 120.0) -> Any:
        if args[0] in ("stop", "run"):
            before.append(s.gates)
        return run(args, env, timeout)
    rh.h.docker.call = call
    assert rh.apply(rh.v5, sleep=s.car) == "rolled-back" and cuts._running(rh.h) == [rh.v4.image_id]
    assert before[0] == before[1] and s.events("gate-again") == []
    assert [e["kept"] for e in s.events("drive-request")] == [False] and not _request(rh)


def test_3_a_gap_in_the_renewals_is_seen_by_either_clock_and_stays_seen():
    up, wall = [0.0], [1000.0]
    clocks = (lambda: up[0], lambda: wall[0])
    wrote = threading.Event()

    def held(write: Any = wrote.set, **k: Any) -> Any:
        wrote.clear()
        return ota_update.Renewed(write, clocks=clocks, **k)
    r = held(every=60.0)                                                      # a paused renewer
    up[0] += ota_update.DRIVE_REQUEST_GAP_S
    assert r.kept()
    up[0] += 1
    assert not r.kept()
    r.stop()
    r = held(every=60.0)
    wall[0] += 60                                                             # the host slept: only the wall clock shows it
    assert not r.kept()
    r.stop()
    r = held(every=0.01, since=(up[0] - 60, wall[0]))                         # renewed again after the gap: still a gap
    assert wrote.wait(30.0) and not r.kept()
    r.stop()

    def full() -> None:
        wrote.set()
        raise OSError("a full disk")
    r = held(full, every=0.01)
    assert wrote.wait(30.0) and r.kept()
    up[0] += 60
    assert not r.kept()
    r.stop()


@needs
def test_3_no_bench_beside_a_release_key(rh):  # noqa: F811
    _with_vehicle(rh, drive_inhibited=True)
    m = json.loads(rh.h.manifest_path.read_text(encoding="utf-8"))
    check = sys.modules["ota_manifest"].check
    assert check(m, "orin", "arm64") == [] and "release_key" not in m["ota"]
    m["ota"]["release_key"] = rh.section()["release_key"]
    assert "/ota/vehicle/bench" in [p.split(":")[0] for p in check(m, "orin", "arm64")]


def _request(r: Any) -> bool:
    return (r.h.status_dir / "drive-request.json").exists()


def _killed(r: Any) -> None:
    """What a kill leaves that the cut's own `finally` took away: the request as it was last renewed."""
    (r.h.status_dir / "drive-request.json").write_text(json.dumps({"prevent_driving": True, "time": int(r.h.clock.time())}))


@needs
@pytest.mark.parametrize("fails", [False, True], ids=["passes", "fails"])
def test_3_a_switch_cut_at_any_point_leaves_no_request_and_its_repair_ends_it(ota, tmp_path, fails):  # noqa: F811
    """The switch cut before each of its points with the vehicle asked: the vehicle side drops what the dead updater left, the
    repair asks only while it touches containers, and nothing stands when it has ended, whether an app runs or none does."""
    at, repaired = 0, 0
    while True:
        r = cuts._new(ota, tmp_path / str(at))
        r.put(r.v4, seq=1)
        assert r.apply(r.v4) == "applied"
        _with_vehicle(r, drive_inhibited=True)
        r.put(r.v5, seq=2)
        car = Car(r, True)
        car.say()
        r.h.spool(r.v5.image_id)
        points = cuts.Points(ota, r.h, at, "before")
        u = r.updater(sleep=car)
        try:
            with points:
                assert u.run_poll() == "applied"
        except cuts.Cut:
            pass
        else:
            assert not _request(r)
            break
        assert u._asking is None and not _request(r), points.names[-1]
        _killed(r)
        now = r.h.clock.time()
        assert ota_update.drive_requested(r.h.status_dir, now) and not ota_update.drive_requested(r.h.status_dir, now + 17)
        switching = (r.h.state / "journal.json").exists() and cuts._journal(r.h)["state"] == "switching"
        if fails:
            r.h.behaviour[r.v5.image_id] = r.h.behaviour[r.v4.image_id] = "silent"
        asked: List[bool] = []
        real = r.h.docker.call

        def call(args: Any, env: Any = None, timeout: float = 120.0, r: Any = r, real: Any = real, asked: Any = asked) -> Any:
            if args[0] in ("stop", "run"):
                asked.append(_request(r))
            return real(args, env, timeout)
        r.h.docker.call = call
        v = car.u = r.updater(sleep=car)
        out = v.run_start()
        assert not _request(r) and v._asking is None, points.names[-1]
        if switching:
            repaired += 1
            assert asked and all(asked) and out == ("failed" if fails else "started"), points.names[-1]
        cuts._polls(r, v, 3)
        assert not _request(r), points.names[-1]
        at += 1
    assert at > 20 and repaired > 5


@needs
@pytest.mark.parametrize("how", ["expired", "measurement", "deferred", "unmade"])
def test_3_a_repair_that_touches_nothing_takes_the_request_away(ota, tmp_path, how):  # noqa: F811
    r = cuts._new(ota, tmp_path)
    u = _offered(r, vehicle={"file": str(r.tmp / "vehicle.json"), "drive_inhibited": True, "bench": True})
    car = Car(r, True)
    u.sleep = car
    car.say()
    _answer(r, "yes")
    points = cuts.Points(ota, r.h, -1, "after")
    points.named = ("docker stop", 0)
    with pytest.raises(cuts.Cut), points:
        cuts._polls(r, u, 1)
    _killed(r)
    kw: Dict[str, Any] = {}
    if how == "measurement":
        r.measurement.write_bytes(b"")
    elif how == "expired":
        kw["valid_until"] = r.h.clock.time() - 1
    elif how == "unmade":
        r.h.behaviour[r.v5.image_id] = r.h.behaviour[r.v4.image_id] = "silent"
    v = car.u = r.updater(sleep=car, **kw)
    if how == "deferred":
        real = r.h.docker.call
        r.h.docker.call = lambda args, env=None, timeout=120.0: ota.lite.ota_docker.Result(1, "", "no daemon")
    out = v.run_start()
    assert out == {"unmade": "failed"}.get(how, how) and not _request(r) and cuts._running(r.h) == []
    word = _update(r)
    assert word is not None and (word["state"], word["step"]) == (("running", None) if how == "deferred" else ("failed", "repair"))
    if how == "measurement":                                                 # the repair can be made now, and says how it ended
        r.measurement.unlink()
    elif how == "deferred":
        r.h.docker.call = real
    elif how == "unmade":
        r.h.behaviour.clear()
        v = car.u = r.updater(sleep=car)
        v.run_start()
    if how != "expired":
        cuts._polls(r, v, 3)
        word = _update(r)
        assert word is not None and word["state"] == "applied" and cuts._running(r.h) == [r.v5.image_id] and not _request(r)


@needs
def test_3_when_both_versions_fail_the_user_reads_that_none_runs(rh):  # noqa: F811
    u = _offered(rh)
    _answer(rh, "yes")
    rh.h.behaviour[rh.v5.image_id] = rh.h.behaviour[rh.v4.image_id] = "silent"
    assert cuts._polls(rh, u, 1) == ["rolled-back"] and cuts._running(rh.h) == []
    word = _update(rh)
    assert word is not None and (word["state"], word["step"]) == ("failed", "rollback")


def test_3_the_request_is_renewed_while_it_is_meant_and_not_after():
    n: List[int] = []
    seen = threading.Event()

    def write() -> None:
        n.append(1)
        if len(n) == 1:
            raise OSError("a full disk")
        if len(n) == 3:
            seen.set()
    held = ota_update.Renewed(write, every=0.01, hold=60.0)
    assert seen.wait(30.0)                                                   # a write that failed ends nothing
    held.stop()
    after = len(n)
    time.sleep(0.1)
    assert len(n) == after
    n[:] = [1]
    short = ota_update.Renewed(write, every=0.01, hold=0.05)                 # held for ever by somebody: it ends all the same
    time.sleep(1.0)
    assert len(n) <= 6
    short.stop()


@pytest.mark.parametrize("text", ["", "{}", "[" * 500, '{"prevent_driving":true}', '{"prevent_driving":1,"time":100}',
                                  '{"prevent_driving":true,"time":101}', '{"prevent_driving":true,"time":84}',
                                  '{"prevent_driving":true,"time":%s}' % ("9" * 400), '{"prevent_driving":true,"time":NaN}'])
def test_3_a_request_that_is_old_or_of_another_form_asks_nothing(tmp_path, text):
    f = tmp_path / ota_update.DRIVE_REQUEST_FILE
    f.write_text(text)
    assert not ota_update.drive_requested(tmp_path, 100.0)
    f.write_text('{"prevent_driving":true,"time":85}')
    assert ota_update.drive_requested(tmp_path, 100.0)


def test_2_a_deeply_nested_file_is_of_another_form():
    deep = b"[" * 8000
    assert ota_update.parse_update(deep) is None and ota_update.parse_identity(b"[" * 200000) == {}


@needs
def test_2_a_look_at_a_waiting_car_takes_one_reading_and_the_update_the_whole_time(rh, monkeypatch):  # noqa: F811
    """`parked: secured` with an offer that waits: each look reads the three leaves once and sleeps nothing, for a car that stands
    and for one that does not; the ten seconds are the update's own."""
    from test_sdv_ota_lite_release import LEAVES
    engaged = [1]
    reads: List[str] = []
    plain = type(rh.h.source).read

    def read(self: Any, paths: Any) -> Any:
        if len(paths) != 1:                                                  # the health check's
            return plain(self, paths)
        [leaf] = paths
        reads.append(leaf)
        return {leaf: {LEAVES[1]: 0, LEAVES[2]: engaged[0]}[leaf]} if leaf in LEAVES[1:] else plain(self, paths)
    monkeypatch.setattr(type(rh.h.source), "read", read)
    u = _offered(rh)
    u.parked_rule = "secured"
    reads.clear()                                                            # v4's own update asked for the speed
    slept: List[float] = []
    real = u.sleep
    u.sleep = lambda s: (slept.append(s), real(s))[1]
    why = u._not_yet()
    assert why is not None and "parked" in str(why) and reads == list(LEAVES[:3]) and slept == []
    engaged[0], reads[:] = 0, []
    assert u._not_yet() is None and reads == list(LEAVES[:3]) and slept == []
    _answer(rh, "yes")
    assert cuts._polls(rh, u, 1) == ["applied"] and slept.count(1.0) >= 20 and reads.count(LEAVES[2]) >= 22


def test_3_the_manifest_holds_the_new_settings(ota, tmp_path):  # noqa: F811
    def load(section: Dict[str, Any], role: str = "orin", **top: Any) -> Any:
        m = dict({k: v for k, v in rel._with(section).items() if k != "bench"}, **top)
        m["host_role"] = role
        return ota.manifest.load(base._write(tmp_path, m), role, "arm64")
    held = {"parked": "held"}                                                # a vehicle's
    good = [{"information": "confirm"}, {"information": "shown", "listed": "signed"}, {"listed": "as-listed"},
            {"vehicle": {"file": "/run/v.json", "energy_min_pct": 1}}, {"vehicle": {"file": "/run/v.json", "drive_inhibited": True}}]
    for over in good:
        load(rel._section(**over), bench=True)
    bad = [{"information": "yes"}, {"information": "shown", "listed": "as-listed"}, {"listed": "no"}, {"vehicle": {"file": "/run/v.json"}},
           {"vehicle": {"energy_min_pct": 5}}, {"vehicle": {"file": "/run/v.json", "energy_min_pct": 0}},
           {"vehicle": {"file": "/run/v.json", "drive_inhibited": False}}, {"vehicle": {"file": "~root/v.json", "energy_min_pct": 5}}]
    for over in bad:
        with pytest.raises(ota.manifest.ManifestRefused):
            load(rel._section(**over), bench=True)
    inhibit = {"file": "/run/v.json", "drive_inhibited": True}
    load(rel._section(vehicle=inhibit, **held), "pi4-linux", serves_no_speed=True)
    for section in (rel._section(**held), rel._section(vehicle={"file": "/run/v.json", "energy_min_pct": 5}, **held)):
        with pytest.raises(ota.manifest.ManifestRefused):
            load(section, "pi4-linux", serves_no_speed=True)
    load(rel._section(vehicle=inhibit, parked="speed"), "pi4-linux", serves_no_speed=True, bench=True)
    for rule in ("standstill", "secured"):                                   # a rule nothing could read, left out without a word
        load(rel._section(vehicle=inhibit, parked=rule, listed="signed", information="shown"), bench=True)
        with pytest.raises(ota.manifest.ManifestRefused, match="/ota/parked"):
            load(rel._section(vehicle=inhibit, parked=rule), "pi4-linux", serves_no_speed=True, bench=True)


# --- 4: listed images ------------------------------------------------------------------------------------------------------

def _list_v5(r: Any, section: Dict[str, Any], **over: Any) -> None:
    m = r.h.manifest_dict("orin", "arm64")
    tar = r.tmp / "v5.tar"
    data = base.save_tar(tar, r.v5)
    m["components"][1] = dict(m["components"][1], image_id=r.v5.image_id, app_version="1.4.0",
                              pull={"via": "tar", "tar_path": str(tar), "tar_sha256": "sha256:" + base._sha(data)}, **over)
    m["ota"] = section
    r.h.write_manifest(m)


@needs
def test_4_a_listed_image_needs_its_statement_once_a_release_key_is_pinned(rh):  # noqa: F811
    _list_v5(rh, _section(rh))
    assert rh.apply(rh.v5) == "refused" and base.refusals(rh.h)[-1][0] == "statement" and rh.h.started() == []
    rh.h.updater(host_role="orin", arch="arm64")                             # the state still loads
    rh.put(rh.v5, seq=1)
    (rh.h.state / "processed").unlink()
    assert rh.apply(rh.v5) == "applied"
    assert rh.release_state()["test"] == {"sequence": 1, "image_id": rh.v5.image_id}
    assert "load" in rh.h.docker.words() and rh.pulled_app() == []          # by the entry's own way


@needs
@pytest.mark.parametrize("over", [{"version": "1.4.1"}, {"allowed_scenarios": [base.S42]}])
def test_4_the_statement_and_the_entry_say_the_same(rh, over):  # noqa: F811
    _list_v5(rh, _section(rh))
    rh.put(rh.v5, seq=1, **over)
    assert rh.apply(rh.v5) == "refused" and "differ" in base.refusals(rh.h)[-1][1]


@needs
def test_4_an_older_listed_image_is_refused(rh):  # noqa: F811
    _list_v5(rh, _section(rh))
    rh.put(rh.v6, seq=3)
    assert rh.apply(rh.v6) == "applied"
    rh.put(rh.v5, seq=2)
    assert rh.apply(rh.v5) == "refused" and base.refusals(rh.h)[-1][0] == "anti-rollback"


@needs
def test_4_a_test_days_list_works_as_before(rh):  # noqa: F811
    _list_v5(rh, {k: v for k, v in _section(rh).items() if k != "release_key"})
    assert rh.apply(rh.v5) == "applied" and not (rh.h.state / "release.json").exists()


# --- 5: the identity -------------------------------------------------------------------------------------------------------

@needs
def test_5_the_statement_of_each_admitted_image_is_kept_and_verifies(ota, rh):  # noqa: F811
    want = {}
    for img, seq in ((rh.v4, 1), (rh.v5, 2), (rh.v6, 3)):
        want[img.image_id] = rh.put(img, seq=seq)
        assert rh.apply(img) == "applied"
    kept = ota.lite.ota_update.parse_identity((rh.h.state / "identity.json").read_bytes())
    assert kept[rh.v6.image_id] == want[rh.v6.image_id] and set(kept) <= set(want)
    data, sig = kept[rh.v6.image_id]
    assert ota.release.verify_signature(data, sig, rh.test_pub) and not ota.release.verify_signature(data + b" ", sig, rh.test_pub)
    assert (os.stat(rh.h.state / "identity.json").st_mode & 0o777) == 0o600


def test_5_a_damaged_identity_reads_as_not_kept(ota):  # noqa: F811
    u = ota.lite.ota_update
    for data in (None, b"", b"{", b"[]", b'{"version":1,"images":{"a":{"statement":"!","signature":""}}}', b'{"version":2,"images":{}}'):
        assert u.parse_identity(data) == {}


# --- the bench's stand-in for the vehicle ----------------------------------------------------------------------------------------

def _standin(tmp_path: Path, *args: str, asked: bool = False) -> List[Any]:
    """vehicle_standin.py for two of its writes: what ota-lite's check says after each, and then the file must be gone."""
    status = tmp_path / "status"
    status.mkdir()
    if asked:
        (status / ota_update.DRIVE_REQUEST_FILE).write_text('{"prevent_driving":true,"time":100}')
    f, t, got = tmp_path / "vehicle.json", [100.0], []

    def sleep(s: float) -> None:
        got.append(ota_update.vehicle_problem(f, t[0], 40, True, bench=True, mono=t[0]))
        t[0] += s
    assert vehicle_standin.main(["--file", str(f), "--for", "1", "--status-dir", str(status), *args], lambda: t[0], lambda: t[0], sleep) == 0
    assert not f.exists() and len(got) == 2
    return [p for p, source in got if source == "stand-in"]


def test_6_the_stand_in_says_what_ota_lite_reads(tmp_path):
    assert _standin(tmp_path, "--energy-pct", "80", asked=True) == [None, None]


@pytest.mark.parametrize("args,asked,word", [
    (["--energy-pct", "80"], False, "cannot be driven"), (["--energy-pct", "80", "--drivable"], True, "cannot be driven"),
    (["--energy-pct", "39"], True, "below"), ([], True, "energy is not known")])
def test_6_the_stand_in_can_play_a_vehicle_that_refuses(tmp_path, args, asked, word):
    got = _standin(tmp_path, *args, asked=asked)
    assert len(got) == 2 and all(word in p for p in got)
