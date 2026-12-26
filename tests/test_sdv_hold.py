"""sdv-hold (sdv/cpp/hold): when a car is parked, when it is held, how the driver ends that, and the way of the word to a guest.

The rules run through hold_vectors at given times; the program runs with a made-up car, a databroker of the tests and a guest's side
over loopback. The C++ needs this tree's build (sdv/cpp/build_image.py).

Does not show: a board, a vehicle's interlock, any timing, or a run against CARLA.
"""
from __future__ import annotations

import hashlib
import hmac
import importlib.util
import json
import os
import signal
import socket
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Sequence

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(HERE))
import test_sdv_carstate as tsc  # noqa: E402
from test_sdv_carstate import bi, broker, grpc_python  # noqa: E402,F401
from test_sdv_drivestate import databroker  # noqa: E402,F401

sys.path.insert(0, str(REPO / "sdv" / "ota"))
import ota_lite  # noqa: E402
import ota_update  # noqa: E402

linux = pytest.mark.skipif(sys.platform != "linux", reason="sdv-hold runs on Linux")
PROGRAM, VECTORS = "sdv-hold", "hold_vectors"
KEY = "0b" * 32
SOURCE = "Vehicle.DualVm.ParkState.Source"
PARK, BRAKE = "Vehicle.Powertrain.Transmission.IsParkLockEngaged", "Vehicle.Chassis.ParkingBrake.IsEngaged"
ENGAGEMENT = "Vehicle.DualVm.DriveState.Engagement"


def _module(path: str) -> Any:
    spec = importlib.util.spec_from_file_location(Path(path).stem, REPO / path)
    assert spec is not None and spec.loader is not None
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


hold_car = _module("sdv/sim/hold_car.py")


@pytest.fixture(scope="module")
def cpp(bi: Any) -> Dict[str, Path]:  # noqa: F811
    if sys.platform != "linux":
        tsc.skip_or_fail("the C++ binaries run on Linux only")
    out = {}
    for target in (PROGRAM, VECTORS):
        f = tsc.CACHE_ROOT / "amd64" / target / bi.sources_sha256(target) / target
        if not f.is_file():
            tsc.skip_or_fail("no %s: python3 sdv/cpp/build_image.py build --arch amd64 --image ID --targets %s --extract" % (f, target))
        out[target] = f
    return out


def ask(cpp: Dict[str, Path], lines: Sequence[str]) -> List[str]:
    r = subprocess.run([str(cpp[VECTORS])], input="".join(x + "\n" for x in lines), capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    return r.stdout.splitlines()


def line(t: int, **over: Any) -> str:
    car: Dict[str, Any] = {"t": t, "speed": 0.0, "park": True, "brake": True, "held": False}
    return json.dumps(dict(car, **over))


def controls(t: int, release: Any = False, pedal: Any = False, **over: Any) -> str:
    return json.dumps(dict({"t": t, "release": release, "pedal": pedal}, **over))


class Script:
    """The car's values, its driver's controls and one tick each 100 ms, with the engagement and the request beside them."""

    def __init__(self) -> None:
        self.out: List[str] = []
        self.at: List[int] = []
        self.t = 0

    def go(self, ms: int, asks: Optional[bool] = None, engaged: Optional[str] = "0", car: bool = True,
           driver: Optional[bool] = None, release: bool = False, pedal: bool = False, **over: Any) -> "Script":
        end = self.t + ms
        while self.t < end:
            if car if driver is None else driver:
                self.out.append("car " + controls(self.t, release, pedal))
            if car:
                self.out.append("car " + line(self.t, **over))
            if engaged is not None:
                self.out.append("eng %d %s" % (self.t, engaged))
            if asks is not None:
                self.out.append("ask %d %d" % (self.t, asks))
            self.out.append("at %d" % self.t)
            self.t += 100
        return self

    def run(self, cpp: Dict[str, Path]) -> List[Dict[str, Any]]:
        got = [x.split() for x in ask(cpp, self.out) if x not in ("ok", "bad")]
        return [{"state": g[0], "parked": g[1] == "1", "inhibited": g[2] == "1", "hold": g[3] == "1", "left": int(g[4]), "t": int(g[5])} for g in got]


STAND = 10000


def test_the_last_time_that_a_line_may_have_is_no_overflow(cpp: Dict[str, Path]) -> None:
    """The request's end is found by a difference of two times, never by a sum past the range; a sum makes the word an ended one or a new one."""
    last = 9223372036854
    got = ask(cpp, ["ask %d 1" % last, "at %d" % last])
    assert got[-1].split()[:4] == ["unknown", "0", "0", "0"]


def test_the_programs_limits_are_the_updaters() -> None:
    text = (REPO / "sdv/cpp/hold/hold_core.hpp").read_text(encoding="utf-8")
    for name, seconds in (("PARKED_FOR_NS", ota_lite.STANDSTILL_S), ("REQUEST_MAX_AGE_NS", ota_update.DRIVE_REQUEST_MAX_AGE_S),
                          ("REQUEST_MAX_NS", ota_update.DRIVE_REQUEST_HOLD_S)):
        assert "%s = %d * SEC;" % (name, seconds) in text
    # one place for how long a word counts and how long a car keeps its hold: ota_update.py
    assert ota_update.WORD_MAX_AGE_S == 3 / 2 and "WORD_MAX_AGE_NS = 3 * SEC / 2;" in text
    assert ota_update.HOLD_KEPT_S - ota_update.WORD_MAX_AGE_S == 1 / 2 and "HOLD_KEPT_NS = WORD_MAX_AGE_NS + SEC / 2;" in text
    assert hold_car.ASK_MAX_AGE_S == ota_update.HOLD_KEPT_S
    program = (REPO / "sdv/cpp/hold/sdv_hold.cpp").read_text(encoding="utf-8")
    assert {PARK, BRAKE, "Vehicle.Speed", ENGAGEMENT} == set(ota_lite.PARKED["held"])
    assert all('"%s"' % p in program for p in (PARK, BRAKE, ENGAGEMENT))
    assert '"source", Value::string("%s")' % ota_update.STAND_IN in (REPO / "sdv/cpp/hold/hold_link.cpp").read_text(encoding="utf-8")


@linux
def test_ten_seconds_of_a_parked_car_and_no_hold_without_a_request(cpp: Dict[str, Path]) -> None:
    got = Script().go(STAND + 1000).run(cpp)
    assert [g["state"] for g in got] == ["standing"] * 100 + ["parked"] * 10
    assert not any(g["inhibited"] or g["hold"] for g in got) and [g["parked"] for g in got] == [False] * 100 + [True] * 10


@linux
@pytest.mark.parametrize("over, state", [
    ({"speed": 0.1}, "not-parked"), ({"park": False}, "not-parked"), ({"brake": False}, "not-parked"), ({"speed": None}, "unknown"),
    ({"park": None}, "unknown"), ({"brake": None}, "unknown"), ({"engaged": "1"}, "not-parked"), ({"engaged": "2"}, "not-parked"),
    ({"engaged": "-"}, "unknown")])
def test_each_of_the_four_ends_the_ten_seconds(cpp: Dict[str, Path], over: Dict[str, Any], state: str) -> None:
    """Also in the last tick of them: the whole time begins again."""
    got = Script().go(STAND - 100).go(100, **over).go(STAND).run(cpp)
    assert got[99]["state"] == state and not any(g["parked"] for g in got) and Script().go(STAND).go(100, **over).run(cpp)[-1]["parked"] is False


@linux
def test_silence_is_not_parked_after_a_second(cpp: Dict[str, Path]) -> None:
    for quiet in ({"car": False}, {"engaged": None}):
        got = Script().go(STAND + 500).go(2000, **quiet).run(cpp)          # type: ignore[arg-type]
        assert [g["parked"] for g in got[105:]] == [True] * 10 + [False] * 10 and got[-1]["state"] == "unknown"


@linux
def test_a_value_that_changes_between_two_ticks_is_seen(cpp: Dict[str, Path]) -> None:
    s = Script().go(STAND)
    s.out += ["car " + line(s.t, brake=False), "car " + line(s.t + 1)]
    s.t += 100
    assert s.go(1000).run(cpp)[-1]["state"] == "standing"


@linux
def test_parked_is_never_cannot_be_driven_until_the_car_says_so(cpp: Dict[str, Path]) -> None:
    got: Any = Script().go(STAND + 100, asks=True).go(1000, asks=True).go(1000, asks=True, held=True).go(200, asks=True)
    got = got.go(200, asks=False, held=True).run(cpp)
    assert not got[99]["hold"] and got[100]["state"] == "holding" and got[110]["hold"] and got[110]["parked"] and not got[110]["inhibited"]
    assert got[111]["state"] == "held" and got[111]["inhibited"]
    assert got[121]["state"] == "holding" and got[122]["hold"], "the car no longer confirms it: asked again"
    assert got[123]["state"] == "parked" and not got[123]["hold"] and not got[123]["inhibited"], "the request has ended"


@linux
def test_a_request_of_a_car_that_is_not_parked_holds_nothing(cpp: Dict[str, Path]) -> None:
    assert not any(g["hold"] for g in Script().go(20000, asks=True, speed=3.0).run(cpp))


@linux
def test_a_request_ends_when_it_is_not_renewed_and_after_two_hours(cpp: Dict[str, Path]) -> None:
    got = Script().go(STAND + 100).go(100, asks=True, held=True).go(16000, held=True).run(cpp)
    assert got[101]["hold"] and got[101 + 150]["hold"] and not got[101 + 151]["hold"]
    s = Script().go(STAND + 100)
    s.go(100, asks=True, held=True)
    began = s.t - 100
    for t in range(began + 10000, began + 7300000, 10000):
        s.out += ["car " + controls(t), "car " + line(t, held=True), "eng %d 0" % t, "ask %d 1" % t, "at %d" % t]
    holds = [g["hold"] for g in s.run(cpp)][102:]
    assert holds[:720] == [True] * 720 and not any(holds[720:])


@linux
def test_a_car_that_moves_while_it_is_held_takes_the_word_back_and_stays_asked_for(cpp: Dict[str, Path]) -> None:
    got = Script().go(STAND + 100).go(500, asks=True, held=True).go(500, asks=True, held=True, speed=1.0).go(1500, asks=True, car=False).run(cpp)
    assert got[105]["inhibited"] and all(g["hold"] and not g["parked"] and not g["inhibited"] for g in got[106:]) and got[-1]["state"] == "unknown"


ACT: Dict[str, Any] = {"asks": True, "held": True, "release": True, "pedal": True}


def held() -> Script:
    return Script().go(STAND + 100).go(1000, asks=True, held=True)


@linux
def test_both_controls_for_three_seconds_end_the_hold_until_the_request_ends(cpp: Dict[str, Path]) -> None:
    got = held().go(3500, **ACT).go(20000, asks=True).go(1000, asks=False).run(cpp)
    act = got[111:]
    assert all(g["hold"] for g in act[:30]) and [g["left"] for g in act[:30]] == [3] * 10 + [2] * 10 + [1] * 10
    assert [g["inhibited"] for g in act[:30]] == [True] * 10 + [False] * 20, "the word goes before the hold does"
    assert act[30]["state"] == "overridden" and not (act[30]["hold"] or act[30]["parked"] or act[30]["inhibited"])
    assert all(g["state"] == "overridden" for g in act[30:235]), "the car stands parked again and is not held again by the same request"
    assert act[235]["state"] == "parked"


@linux
def test_after_the_act_a_new_request_waits_a_minute_and_for_ten_seconds_of_a_parked_car(cpp: Dict[str, Path]) -> None:
    act = STAND + 100 + 1000 + 3000                                  # when it is complete
    s = held().go(3500, **ACT).go(500, asks=False)
    got = s.go(80000, asks=True, held=True).run(cpp)
    first = [i for i, g in enumerate(got) if g["hold"] and i * 100 > act][0] * 100
    assert first == act + 60000 and got[-1]["inhibited"]
    # the pedal is not let go for 70 s: ten seconds of a parked car begin after that, and a steady look at both controls
    s = held().go(3100, **ACT).go(500, asks=False, pedal=True).go(70000, asks=True, pedal=True)
    let_go = s.t
    got = s.go(12000, asks=True).run(cpp)
    assert [i * 100 for i, g in enumerate(got) if g["hold"] and i * 100 > act][0] == let_go + 200 + STAND
    assert not any(g["parked"] for g in got[act // 100:let_go // 100])
    # the same when the car moved after the act, and stops again within the minute's end
    s = held().go(3500, **ACT).go(56000, asks=False, speed=8.0, brake=False)
    stood = s.t
    got = s.go(12000, asks=True).run(cpp)
    assert [i * 100 for i, g in enumerate(got) if g["hold"] and i * 100 > act][0] == stood + STAND


LAST = ota_update.WORD_MAX_AGE_S * 1000


@linux
@pytest.mark.parametrize("ends", [
    lambda s: s.go(4000, **ACT),
    lambda s: s.go(20000, held=True),                                          # the request is not renewed
    lambda s: s.go(5000, asks=True, held=True, driver=False),                  # the controls are not read
    lambda s: s.go(5000, asks=True, car=False)])
def test_no_word_outlives_the_hold(cpp: Dict[str, Path], ends: Any) -> None:
    """The youngest word that says `cannot be driven` is too old for an updater before the car is let go."""
    got = ends(held()).run(cpp)
    word = max(g["t"] for g in got if g["inhibited"])
    end = [i * 100 for i, g in enumerate(got) if i > 111 and not g["hold"]][0]
    assert word + LAST < end


@linux
def test_no_word_outlives_the_longest_hold(cpp: Dict[str, Path]) -> None:
    s = held()
    began = STAND + 100
    for t in range(began + 5000, began + 7190000, 5000):
        s.out += ["car " + controls(t), "car " + line(t, held=True), "eng %d 0" % t, "ask %d 1" % t, "at %d" % t]
    n, s.t = len([x for x in s.out if x.startswith("at ")]), began + 7190000
    got = s.go(12000, asks=True, held=True).run(cpp)[n:]
    word = max(g["t"] for g in got if g["inhibited"])
    end = [began + 7190000 + i * 100 for i, g in enumerate(got) if not g["hold"]][0]
    assert end == began + 7200100 and word + LAST < end


@linux
def test_a_hold_whose_drivers_controls_are_not_read_ends_after_three_seconds(cpp: Dict[str, Path]) -> None:
    """A car that says nothing, or only its values, is let go, and held again after ten seconds of whole lines at the earliest."""
    for car in (False, True):
        got = held().go(5000, asks=True, held=True, car=car, driver=False).go(12000, asks=True, held=True).run(cpp)
        gone = got[111:]
        assert [g["hold"] for g in gone[:50]] == [True] * 30 + [False] * 20
        assert not any(g["inhibited"] for g in gone[10:50]) and "overridden" not in {g["state"] for g in gone}
        back = [i for i, g in enumerate(gone) if g["hold"] and i >= 50][0]
        assert back == (130 if car else 150)
    never = Script().go(30000, asks=True, driver=False).run(cpp)
    assert never[-1]["parked"] and not any(g["hold"] for g in never), "a driver who cannot end a hold is not held"


@linux
@pytest.mark.parametrize("wrong", [{"speed": float("nan")}, {"more": 1}, {"park": 1}])
def test_a_wrong_value_of_the_car_does_not_take_the_drivers_controls_along(cpp: Dict[str, Path], wrong: Dict[str, Any]) -> None:
    got = held().go(3200, **dict(ACT, **wrong)).run(cpp)[111:]
    assert got[29]["hold"] and got[30]["state"] == "overridden" and not got[30]["hold"]
    # both forms in one line, as an adapter of another make may write them: neither, so the hold ends in three seconds
    s = held()
    for _ in range(40):
        s.out += ["car " + line(s.t, release=True, pedal=True, **wrong), "eng %d 0" % s.t, "ask %d 1" % s.t, "at %d" % s.t]
        s.t += 100
    assert [g["hold"] for g in s.run(cpp)[111:]] == [True] * 30 + [False] * 10


@linux
@pytest.mark.parametrize("why, script", [
    ("one line", lambda s: s.go(100, **ACT)),
    ("a short press", lambda s: s.go(2900, **ACT)),
    ("two short presses", lambda s: s.go(2000, **ACT).go(100, asks=True, held=True).go(2000, **ACT)),
    ("one line without the pedal", lambda s: s.go(1500, **ACT).go(100, **dict(ACT, pedal=False)).go(2000, **ACT)),
    ("the switch alone", lambda s: s.go(9000, **dict(ACT, pedal=False))),
    ("the pedal alone", lambda s: s.go(9000, **dict(ACT, release=False))),
    ("lost lines", lambda s: s.go(1500, **ACT).go(600, asks=True, car=False).go(1500, **ACT)),
    ("lines and silence between them", lambda s: s.go(300, **ACT).go(2800, asks=True, car=False).go(100, **ACT)),
    ("silence", lambda s: s.go(2800, asks=True, car=False)),
])
def test_nothing_less_than_the_act_ends_the_hold(cpp: Dict[str, Path], why: str, script: Any) -> None:
    assert all(g["hold"] for g in script(held()).go(500, asks=True, held=True).run(cpp)[111:]), why


@linux
def test_a_switch_that_was_pressed_before_the_hold_began_counts_only_once_it_was_let_go(cpp: Dict[str, Path]) -> None:
    stuck = Script().go(STAND + 100, release=True, pedal=True).go(9000, **ACT)
    assert all(g["hold"] for g in stuck.run(cpp)[102:])
    # one line or two with the switch open are a contact that bounces, three over a fifth of a second a hand that let go
    for ms, holds in ((100, True), (200, True), (300, False)):
        s = Script().go(STAND + 100, release=True, pedal=True).go(4000, **ACT).go(ms, **dict(ACT, release=False)).go(3100, **ACT)
        assert s.run(cpp)[-1]["hold"] is holds, ms
    for every, holds in ((20, True), (100, False)):                 # three lines, nearer than that
        s = Script().go(STAND + 100, release=True, pedal=True).go(1000, **ACT)
        s.out += ["car " + controls(s.t + n * every, False, True) for n in range(3)]
        s.t += 300
        assert s.go(3100, **ACT).run(cpp)[-1]["hold"] is holds, every


@linux
def test_a_line_of_another_form_is_lost(cpp: Dict[str, Path]) -> None:
    bad = ["{}", "[]", "x", line(5, speed="0"), line(5, park=1), line(5, held=None), controls(5, None), controls(5, pedal=1), controls(-1),
           line(5, release=False, pedal=False), controls(5, more=1), controls(5, speed=0.0, park=True), line(5, more=1), line(-1),
           line(5).replace("5", "0.5", 1), line(5).replace('"brake": true, ', ""), line(5) + " " * 600, line(5, speed=float("nan"))]
    assert ask(cpp, ["car " + b for b in bad]) == ["bad"] * len(bad) and ask(cpp, ["car " + line(5), "car " + controls(5)]) == ["ok", "ok"]


# --- the datagrams ------------------------------------------------------------------------------------------------------

def sealed(doc: Dict[str, Any], key: str = KEY) -> str:
    text = json.dumps(doc, separators=(",", ":"))
    return hmac.new(bytes.fromhex(key), text.encode("ascii"), hashlib.sha256).hexdigest() + " " + text


def an_ask(n: str = "a", seen: str = "1", prevent: bool = True, **more: Any) -> Dict[str, Any]:
    return dict({"to": "vehicle", "ask": n * 32, "seen": seen * 32, "prevent": prevent}, **more)


def a_reply(n: str = "a", count: int = 1, **more: Any) -> Dict[str, Any]:
    return dict({"to": "guest", "ask": n * 32, "n": count, "next": "2" * 32, "parked": True, "inhibited": True, "age_ms": 100}, **more)


@linux
def test_the_code_is_rfc_2104s(cpp: Dict[str, Path]) -> None:
    for key, text in ((KEY, "Hi There"), ("4a656665", "what do ya want for nothing?"), ("aa" * 131, "a key over a block")):
        assert ask(cpp, ["mac %s %s" % (key, text)]) == [hmac.new(bytes.fromhex(key), text.encode(), hashlib.sha256).hexdigest()]


@linux
def test_a_forged_a_changed_and_a_turned_round_datagram_are_none(cpp: Dict[str, Path]) -> None:
    good, reply = sealed(an_ask()), sealed(a_reply())
    bad = [sealed(an_ask(), "0c" * 32), good.replace("true", "false"), good[1:], good + " ", "0" * 64 + good[64:], sealed(an_ask(to="guest")),
           sealed(a_reply(to="vehicle")), sealed(an_ask(release=True)), sealed(an_ask(release=True, pedal=True)), sealed(dict(an_ask(), prevent=1)),
           sealed({k: v for k, v in an_ask().items() if k != "seen"}), sealed(a_reply(age_ms=-1)), sealed(a_reply(age_ms=9999999)), "x"]
    assert ask(cpp, ["open %s %s" % (KEY, d) for d in [good, reply, *bad]]) == ["ask", "reply"] + ["none"] * len(bad)


@linux
def test_an_ask_counts_once_and_only_with_the_vehicles_last_number(cpp: Dict[str, Path]) -> None:
    first, second = sealed(an_ask()), sealed(an_ask("b", "2", False))
    asks = [sealed(an_ask(seen="0")), first, first, second, first, second, sealed(an_ask("c", "3"))]
    assert ask(cpp, ["asks 100 %s %s" % (KEY, d) for d in asks]) == ["no", "counts", "no", "counts", "no", "no", "counts"]


@linux
def test_an_ask_that_was_held_back_for_over_two_seconds_starts_nothing(cpp: Dict[str, Path]) -> None:
    """The vehicle's number has lived out by then, and a new one goes out with the answer."""
    kept, after = sealed(an_ask()), sealed(an_ask("b", "2"))
    assert ask(cpp, ["asks 2000 %s %s" % (KEY, kept)]) == ["counts"]
    assert ask(cpp, ["asks %d %s %s" % (t, KEY, d) for t, d in ((2001, kept), (2100, kept), (2200, after), (35000, kept))]) == [
        "no", "no", "counts", "no"]


@linux
def test_a_reply_counts_for_the_last_ask_and_is_as_old_as_its_ask(cpp: Dict[str, Path]) -> None:
    lines = ["word %s %s" % (KEY, sealed(a_reply())), "sent %s 5000" % ("a" * 32)]
    lines += ["word %s %s" % (KEY, sealed(d))
              for d in (a_reply("b"), a_reply(count=3), a_reply(count=3), a_reply(count=2), a_reply(count=4, age_ms=0))]
    lines += ["sent %s 6000" % ("b" * 32), "word %s %s" % (KEY, sealed(a_reply(count=9)))]
    assert ask(cpp, lines) == ["old", "old", "4900", "old", "old", "5000", "old"]


# --- the made-up car ----------------------------------------------------------------------------------------------------

def test_the_made_up_car_moves_only_released_and_refuses_the_release_while_it_is_held() -> None:
    car, driver = hold_car.MadeUpCar(), hold_car.Driver()
    for word in ("park off", "drive"):
        assert driver.word(word)
    assert car.step(False, driver) == {"speed": 0.0, "park": False, "brake": True, "held": False}
    driver.word("release on")
    driver.word("pedal on")
    assert car.step(True, driver)["held"] and car.step(True, driver)["brake"] and car.step(True, driver)["speed"] == 0.0
    assert not car.step(False, driver)["brake"]
    driver.word("pedal off")
    assert car.step(False, driver)["speed"] == hold_car.SPEED_KMH and car.step(True, driver)["held"] is False
    driver.word("brake")
    assert car.step(False, driver)["speed"] == 0.0 and not driver.word("release") and not driver.word("held on")


def test_a_hold_that_is_no_longer_asked_for_ends_by_itself() -> None:
    now = [0.0]
    says = "print('{\"hold\":true,\"state\":\"held\",\"release_in_s\":null}', flush=True); input()"
    h = hold_car.Hold([sys.executable, "-c", says], lambda: now[0])
    end = time.monotonic() + 30
    while not h.asked() and time.monotonic() < end:
        time.sleep(0.01)
    assert h.asked()
    now[0] = hold_car.ASK_MAX_AGE_S + 0.01
    assert not h.asked() and h.last()["state"] == "ended"
    h.close()


def test_the_drivers_controls_are_said_whatever_the_car_says() -> None:
    """A speed that is no number is not known, and a car that says nothing still has a driver."""
    said: List[Any] = []

    class Sink:
        def asked(self) -> bool:
            return False

        def last(self) -> Dict[str, Any]:
            return {"hold": False, "state": "unknown", "release_in_s": None}

        def tell(self, *lines: Any) -> bool:
            said.append(lines)
            return True

    class Odd:
        def __init__(self) -> None:
            speeds = (float("nan"), float("inf"), None, 1.0)
            self.values: List[Any] = [None] + [{"speed": v, "park": True, "brake": True, "held": False} for v in speeds]

        def step(self, _asked: bool, driver: Any) -> Any:
            driver.quit = len(self.values) == 1
            return self.values.pop(0)

    driver = hold_car.Driver()
    driver.word("release on")
    assert hold_car.run(Sink(), Odd(), driver, print, sleep=lambda _s: None, clock=lambda: 1.0) == 0
    assert [x[0] for x in said] == [{"t": 1000, "release": True, "pedal": False}] * 5 and [len(x) for x in said] == [1, 2, 2, 2, 2]
    assert [x[1]["speed"] for x in said[1:]] == [None, None, None, 1.0]


# --- the program ----------------------------------------------------------------------------------------------------------

def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class Relay:
    """The way between the two sides; `up` and `down` off lose what goes that way."""

    def __init__(self, vehicle: int) -> None:
        self.a, self.b = socket.socket(socket.AF_INET, socket.SOCK_DGRAM), socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.a.bind(("127.0.0.1", 0))
        self.b.bind(("127.0.0.1", 0))
        self.port, self.vehicle, self.up, self.down, self.end = int(self.a.getsockname()[1]), vehicle, True, True, False
        self.guest: Any = None
        self.threads = [threading.Thread(target=f, daemon=True) for f in (self._up, self._down)]
        for s in (self.a, self.b):
            s.settimeout(0.2)
        for t in self.threads:
            t.start()

    def _up(self) -> None:
        while not self.end:
            try:
                d, self.guest = self.a.recvfrom(2048)
                if self.up:
                    self.b.sendto(d, ("127.0.0.1", self.vehicle))
            except OSError:
                pass

    def _down(self) -> None:
        while not self.end:
            try:
                d = self.b.recv(2048)
                if self.down and self.guest is not None:
                    self.a.sendto(d, self.guest)
            except OSError:
                pass

    def close(self) -> None:
        self.end = True
        for t in self.threads:
            t.join(5)
        self.a.close()
        self.b.close()


class Pair:
    """The vehicle's side with the made-up car, the guest's side, a databroker that says `disengaged`, and an ota-lite's two files on
    the guest."""

    def __init__(self, cpp: Dict[str, Path], broker_: Any, tmp: Path, word: Optional[Path] = None, requests: Optional[Path] = None) -> None:
        self.tmp, self.driver = tmp, hold_car.Driver()
        self.word, self.requests = word or tmp / "vehicle.json", requests or tmp / "status"
        self.told: List[Any] = []
        self.requests.mkdir(exist_ok=True)
        key = tmp / "key"
        key.write_text(KEY + "\n")
        key.chmod(0o600)
        self.broker, self.stop = broker_, threading.Event()
        self.engaged: Optional[int] = 0
        self.port = port = free_port()
        self.relay = Relay(port)
        self.threads = [threading.Thread(target=self._engage, daemon=True)]
        self.threads[0].start()
        self.hold = hold_car.Hold([str(cpp[PROGRAM]), "vehicle", "--databroker", broker_.target, "--listen", "127.0.0.1:%d" % port, "--peer",
                                   "127.0.0.1", "--key", str(key)])
        self.car = hold_car.MadeUpCar()
        self.guest_line = [str(cpp[PROGRAM]), "guest", "--vehicle", "127.0.0.1:%d" % self.relay.port, "--key", str(key), "--file", str(self.word),
                           "--requests", str(self.requests)]
        self.guest = subprocess.Popen(self.guest_line)
        self.threads.append(threading.Thread(target=hold_car.run, args=(self.hold, self.car, self.driver, self.told.append), daemon=True))
        self.threads[1].start()

    def _engage(self) -> None:
        while not self.stop.wait(0.1):
            if self.engaged is not None:
                self.broker.set(ENGAGEMENT, self.engaged, time.time_ns(), kind="uint32")

    def request(self) -> None:
        tmp = self.requests / ".r"
        tmp.write_bytes(ota_update.dump({"prevent_driving": True, "time": int(time.time())}))
        os.replace(tmp, self.requests / ota_update.DRIVE_REQUEST_FILE)

    def problem(self, parked: bool = True, inhibited: bool = True) -> Optional[str]:
        """What ota-lite makes of the file now."""
        why: Optional[str] = ota_update.vehicle_problem(self.word, time.time(), None, inhibited, True, parked)[0]
        return why

    def until(self, what: Any, seconds: float = 30.0) -> None:
        end = time.monotonic() + seconds
        while not what():
            assert time.monotonic() < end, (self.word.read_text() if self.word.exists() else "no word", self.told)
            time.sleep(0.02)

    def close(self) -> None:
        self.stop.set()
        self.threads[0].join(10)
        self.driver.quit = True
        self.hold.close()
        if self.guest.poll() is None:
            self.guest.terminate()
            self.guest.wait(10)
        self.relay.close()


@pytest.fixture
def pair(cpp: Dict[str, Path], broker: Any, tmp_path: Path) -> Iterator[Pair]:  # noqa: F811
    p = Pair(cpp, broker, tmp_path)
    try:
        yield p
    finally:
        p.close()


@linux
def test_the_word_reaches_the_guest_and_the_driver_ends_the_hold(pair: Pair) -> None:
    pair.until(lambda: pair.problem(inhibited=False) is None)
    doc = json.loads(pair.word.read_text())
    assert doc["parked"] is True and doc["drive_inhibited"] is False and doc["source"] == "stand-in" and set(doc) == {
        "time", "mono", "boot", "parked", "drive_inhibited", "source"}
    assert ota_update.vehicle_problem(pair.word, time.time(), None, False, False, True)[0] is not None, "never without the bench's word"
    pair.request()
    pair.until(lambda: pair.problem() is None)
    assert pair.told[-1] == hold_car.TOLD["held"]
    # a short act changes nothing
    pair.driver.word("release on")
    pair.driver.word("pedal on")
    time.sleep(1.0)
    pair.driver.word("release off")
    pair.until(lambda: pair.problem() is None, 5.0)
    assert pair.car.brake and any(x == hold_car.COUNTING % 3 for x in pair.told)
    pair.driver.word("release on")
    pair.until(lambda: not pair.car.brake)
    pair.until(lambda: pair.problem(False, True) is not None, 2.0)
    assert hold_car.TOLD["overridden"] in pair.told
    for word in ("park off", "pedal off", "drive"):
        pair.driver.word(word)
    pair.until(lambda: pair.car.speed > 0)
    pair.request()
    time.sleep(1.0)
    assert pair.car.speed > 0 and pair.problem(False, True) is not None, "a request that goes on does not hold it again"
    said = pair.broker.published()
    assert {e["path"] for e in said} == {PARK, BRAKE, SOURCE} and {e["value"] for e in said if e["path"] == SOURCE} == {"simulated"}


@linux
def test_a_datagram_of_another_sender_is_said_once_and_without_its_address(cpp: Dict[str, Path], broker: Any, tmp_path: Path) -> None:  # noqa: F811
    """The line that sdv-fault-watch records (sdv/cpp/faultlog/lines.cpp)."""
    key, port = tmp_path / "key", free_port()
    key.write_text(KEY + "\n")
    key.chmod(0o600)
    p = subprocess.Popen([str(cpp[PROGRAM]), "vehicle", "--databroker", broker.target, "--listen", "127.0.0.1:%d" % port, "--peer", "127.0.0.1",
                          "--key", str(key)], stdin=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as other, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as peer:
            other.bind(("127.0.0.9", 0))
            for _ in range(30):
                peer.sendto(b"x", ("127.0.0.1", port))
                other.sendto(b"x", ("127.0.0.1", port))
                time.sleep(0.05)
    finally:
        p.terminate()
        said = p.communicate(timeout=20)[1]
    assert said.count("sdv-hold: a datagram of another sender is refused\n") == 1 and "127.0.0.9" not in said


@linux
def test_a_park_value_is_written_only_beside_the_word_that_it_is_simulated(cpp: Dict[str, Path], broker: Any, tmp_path: Path) -> None:  # noqa: F811
    """Once a line of the car, since the databroker stamps each write with its arrival; nothing while the lines keep one time: the source has
    stopped."""
    hold = hold_car.Hold([str(cpp[PROGRAM]), "vehicle", "--databroker", broker.target, "--file", str(tmp_path / "v.json"),
                          "--requests", str(tmp_path)])

    def lines(seconds: float, at: Optional[float] = None, **over: Any) -> List[Dict[str, Any]]:
        broker.new()
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            t = int((time.monotonic() if at is None else at) * 1000)
            assert hold.tell(dict({"t": t, "speed": 0.0, "park": True, "brake": True, "held": False}, **over))
            time.sleep(0.05)
        got: List[Dict[str, Any]] = broker.new()
        return got
    try:
        lines(1.0)
        got = lines(1.0)
        assert [e["path"] for e in got[:6]] in ([SOURCE, PARK, BRAKE] * 2, [PARK, BRAKE, SOURCE] * 2, [BRAKE, SOURCE, PARK] * 2)
        assert {e["path"] for e in lines(1.0, park=None)[3:]} == {SOURCE, BRAKE}, "a value that is not known is not written"
        lines(0.3)
        stopped = time.monotonic()
        assert len(lines(0.5, at=stopped)) <= 6, "the last line of before, and this one once"
        assert lines(1.0, at=stopped) == [], "the source has stopped"
        broker.refuse([SOURCE])
        lines(0.5)
        assert lines(1.0) == [], "neither value without its mark"
        broker.refuse([])
        lines(0.5)
        assert {e["path"] for e in lines(1.0)} == {SOURCE, PARK, BRAKE}
    finally:
        hold.close()


@linux
def test_the_word_of_a_killed_side_is_too_old_before_the_car_is_let_go(pair: Pair) -> None:
    pair.request()
    pair.until(lambda: pair.problem() is None)
    pair.hold._child.kill()
    pair.driver.word("release on")
    pair.driver.word("pedal on")
    said = False
    end = time.monotonic() + 20
    while pair.car.brake and time.monotonic() < end:
        said = said or pair.problem() is not None
        time.sleep(0.01)
    assert said and not pair.car.brake and not pair.hold.asked() and pair.problem() is not None


@linux
def test_an_ended_side_keeps_the_car_as_long_as_its_word_may_count(pair: Pair) -> None:
    """Its last datagram is lost."""
    pair.request()
    pair.until(lambda: pair.problem() is None)
    pair.relay.down = False
    pair.hold._child.send_signal(signal.SIGTERM)
    assert pair.hold._child.wait(10) == 0
    said = False
    end = time.monotonic() + 20
    while pair.hold.asked() and time.monotonic() < end:
        said = said or pair.problem() is not None
        time.sleep(0.01)
    assert said and not pair.hold.asked() and pair.problem() is not None


@linux
def test_with_every_answer_lost_the_word_is_gone_before_the_driver_ends_the_hold(pair: Pair) -> None:
    pair.request()
    pair.until(lambda: pair.problem() is None)
    pair.driver.word("release on")
    pair.driver.word("pedal on")
    time.sleep(0.8)
    pair.relay.down = False
    said = False
    end = time.monotonic() + 20
    while pair.car.brake and time.monotonic() < end:
        said = said or pair.problem() is not None
        time.sleep(0.01)
    assert said and not pair.car.brake and pair.problem() is not None


@linux
def test_the_guests_side_takes_its_word_back_when_nobody_answers(pair: Pair) -> None:
    """So no step of the wall clock brings it into its time again; and the word comes back with the answers."""
    pair.request()
    pair.until(lambda: pair.problem() is None)
    old = json.loads(pair.word.read_text())
    pair.relay.down = False
    pair.until(lambda: json.loads(pair.word.read_text())["parked"] is False, 5.0)
    assert json.loads(pair.word.read_text())["drive_inhibited"] is False
    pair.until(lambda: time.monotonic() - old["mono"] > ota_update.WORD_MAX_AGE_S)
    pair.word.write_text(json.dumps(old))
    assert ota_update.vehicle_problem(pair.word, old["time"] + 1.0, None, True, True, True)[0] is not None, "a clock that was set back"
    pair.relay.down = True
    pair.request()
    pair.until(lambda: pair.problem() is None, 10.0)


@linux
def test_a_word_that_an_earlier_start_left_is_taken_away(cpp: Dict[str, Path], tmp_path: Path) -> None:
    key, word = tmp_path / "key", tmp_path / "vehicle.json"
    key.write_text(KEY + "\n")
    key.chmod(0o600)
    word.write_text("{}")
    p = subprocess.Popen([str(cpp[PROGRAM]), "guest", "--vehicle", "127.0.0.1:%d" % free_port(), "--key", str(key), "--file", str(word),
                          "--requests", str(tmp_path)])
    try:
        end = time.monotonic() + 20
        while word.exists() and time.monotonic() < end:
            time.sleep(0.02)
        assert not word.exists() and p.poll() is None
    finally:
        p.terminate()
        p.wait(10)


FLOOD = """
import socket, sys, time
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
d = b"0" * 64 + b' {"to":"vehicle","ask":"' + b"a" * 32 + b'","seen":"' + b"1" * 32 + b'","prevent":true,"pad":"' + b"x" * 300 + b'"}'
end = time.monotonic() + 30
while time.monotonic() < end:
    s.sendto(d, ("127.0.0.1", int(sys.argv[1])))
"""


@linux
def test_a_flood_that_nobody_signed_does_not_keep_the_cars_lines_back(pair: Pair) -> None:
    """So the car stays held. What may fail beside it is the guest's word, and an updater refuses then."""
    pair.request()
    pair.until(lambda: pair.problem() is None)
    pair.request()
    time.sleep(1.0)
    senders = [subprocess.Popen([sys.executable, "-c", FLOOD, str(pair.port)]) for _ in range(2)]
    try:
        end, last, seen, longest = time.monotonic() + 5, time.monotonic(), pair.hold._at, 0.0
        while time.monotonic() < end:
            assert pair.hold.asked() and pair.car.brake
            if pair.hold._at != seen:
                longest, last, seen = max(longest, time.monotonic() - last), time.monotonic(), pair.hold._at
            time.sleep(0.005)
        assert seen > end - 1.0 and longest < 1.0 and all(p.poll() is None for p in senders)
    finally:
        for p in senders:
            p.kill()
            p.wait()
    pair.request()
    pair.until(lambda: pair.problem() is None, 10.0)


@linux
def test_a_killed_guest_side_lets_the_word_grow_old_and_the_request_end(pair: Pair) -> None:
    pair.request()
    pair.until(lambda: pair.problem() is None)
    pair.guest.kill()
    pair.guest.wait()
    pair.until(lambda: pair.problem() is not None, ota_update.WORD_MAX_AGE_S + 3)
    pair.until(lambda: not pair.hold.asked(), ota_update.DRIVE_REQUEST_MAX_AGE_S + 5)
    assert pair.car.brake


@linux
def test_an_ended_guest_side_takes_its_word_away(pair: Pair) -> None:
    pair.until(lambda: pair.word.exists())
    pair.guest.send_signal(signal.SIGTERM)
    assert pair.guest.wait(10) == 0 and not pair.word.exists()


@linux
def test_an_engaged_car_or_a_lost_drive_state_is_not_parked(pair: Pair) -> None:
    pair.until(lambda: pair.problem(inhibited=False) is None)
    pair.engaged = 1
    pair.until(lambda: pair.problem(inhibited=False) is not None, 3.0)
    pair.engaged = 0
    pair.until(lambda: pair.problem(inhibited=False) is None)
    pair.engaged = None
    pair.until(lambda: pair.problem(inhibited=False) is not None, 5.0)


@linux
@pytest.mark.parametrize("args, status, why", [
    ([], 2, "vehicle or guest"), (["vehicle"], 2, "no reader of the word"), (["vehicle", "--listen", "127.0.0.1:1"], 2, "go together"),
    (["vehicle", "--databroker", "203.0.113.5:1", "--file", "f", "--requests", "d"], 2, "not on loopback"),
    (["guest", "--vehicle", "name:1", "--key", "KEY", "--file", "f", "--requests", "d"], 2, "IPv4"),
    (["guest", "--vehicle", "127.0.0.1:1", "--key", "OPEN", "--file", "f", "--requests", "d"], 1, "other accounts"),
    (["guest", "--vehicle", "127.0.0.1:1", "--key", "SHORT", "--file", "f", "--requests", "d"], 1, "64 hex digits"),
    (["guest", "--vehicle", "127.0.0.1:1", "--key", "NONE", "--file", "f", "--requests", "d"], 1, "missing"),
    (["vehicle", "--release", "1"], 2, "unknown")])
def test_the_command_line_is_refused_without_its_values(cpp: Dict[str, Path], tmp_path: Path, args: List[str], status: int, why: str) -> None:
    for name, text, mode in (("KEY", KEY + "\n", 0o600), ("OPEN", KEY + "\n", 0o640), ("SHORT", KEY, 0o600)):
        (tmp_path / name).write_text(text)
        (tmp_path / name).chmod(mode)
    r = subprocess.run([str(cpp[PROGRAM]), *[str(tmp_path / a) if a.isupper() else a for a in args]], stdin=subprocess.DEVNULL,
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == status and why in r.stderr and KEY not in r.stderr and str(tmp_path) not in r.stderr and "203.0" not in r.stderr


def test_the_car_can_be_told_nothing_but_by_its_own_controls() -> None:
    """No option, no datagram and no file names the driver's two controls: only a line of the car does."""
    program = (REPO / "sdv/cpp/hold/sdv_hold.cpp").read_text(encoding="utf-8")
    link = (REPO / "sdv/cpp/hold/hold_link.cpp").read_text(encoding="utf-8")
    assert '"release"' not in program + link and '"pedal"' not in program + link
    core = (REPO / "sdv/cpp/hold/hold_core.cpp").read_text(encoding="utf-8")
    assert core.count("overridden_ = pressed_ = true") == core.count("overridden_ =") - 1 == 1 and core.count('flag(v, "release"') == 1


def test_the_driver_is_heard_once_more_when_the_hold_of_an_ended_program_is_over() -> None:
    """The word runs out between the tick's step and its line: the loop does not end on a car that was held to its last step."""
    asked = iter([True, False, False, False])
    steps: List[bool] = []

    class Ended:
        def asked(self) -> bool:
            return next(asked)

        def tell(self, *_lines: Any) -> bool:
            return False

        def last(self) -> Dict[str, Any]:
            return {"hold": False, "state": "ended", "release_in_s": None}
    car, driver = hold_car.MadeUpCar(), hold_car.Driver()
    driver.word("release on")
    driver.word("pedal on")
    real = car.step

    def step(held: bool, d: Any) -> Any:
        steps.append(held)
        return real(held, d)
    car.step = step
    assert hold_car.run(Ended(), car, driver, lambda _s: None, lambda _s: None) == 1
    assert steps == [True, False] and not car.brake


# --- CARLA, by its stand-in ------------------------------------------------------------------------------------------------

class Carla:
    """A server with one ego: what the control gives back is what was applied, unless `obeys` is off."""

    class VehicleControl:
        def __init__(self, throttle: float = 0.0, steer: float = 0.0, brake: float = 0.0, hand_brake: bool = False) -> None:
            self.throttle, self.steer, self.brake, self.hand_brake = throttle, steer, brake, hand_brake

    def __init__(self) -> None:
        self.id, self.frame, self.v, self.obeys, self.gone = 7, 1, 0.0, True, False
        self.control, self.applied = self.VehicleControl(hand_brake=True), []  # type: ignore[var-annotated]

    def get_control(self) -> Any:
        if self.gone:
            raise RuntimeError("the actor is destroyed")
        return self.control

    def apply_control(self, c: Any) -> None:
        self.applied.append(c.hand_brake)
        if self.obeys:
            self.control = c

    def get_snapshot(self) -> Any:
        return self

    def find(self, _id: int) -> Any:
        return self

    def get_velocity(self) -> Any:
        return type("V", (), {"x": self.v, "y": 0.0, "z": 0.0})()


def carla_car() -> Any:
    m, sim, now = _module("sdv/carla10/hold10.py"), Carla(), [0.0]
    return m.CarlaCar(sim, sim, sim, lambda: now[0]), sim, now


def test_the_simulators_car_is_held_by_its_hand_brake_as_it_reads_back() -> None:
    car, sim, now = carla_car()
    driver = hold_car.Driver()
    assert car.step(False, driver) == {"t": 0.0, "speed": 0.0, "park": False, "brake": True, "held": False} and sim.applied == []
    assert not car.step(True, driver)["held"] and sim.applied == [True] and car.step(True, driver)["held"]
    driver.word("release on")
    driver.word("pedal on")
    assert car.step(True, driver)["held"] and sim.control.hand_brake
    sim.control = Carla.VehicleControl()                  # something else took it off
    got = car.step(True, driver)
    assert not got["held"] and not got["brake"] and sim.control.hand_brake
    car.step(False, driver)
    assert not sim.control.hand_brake, "no longer held, the driver's two controls release it"


def test_a_simulator_that_does_not_obey_or_stands_still_is_not_held() -> None:
    car, sim, now = carla_car()
    driver = hold_car.Driver()
    sim.obeys, sim.control = False, Carla.VehicleControl()
    assert not any(car.step(True, driver)["held"] for _ in range(5))
    now[0] = 9.0
    assert car.step(True, driver)["t"] == 0.0, "no new frame: the values are as old as they are"
    sim.frame, sim.v = 2, 0.01
    assert car.step(True, driver)["t"] == 9.0 and car.step(True, driver)["speed"] == 0.0
    sim.v = 1.0
    assert car.step(True, driver)["speed"] == pytest.approx(3.6)
    sim.v = float("nan")
    assert car.step(True, driver)["speed"] is None
    sim.gone = True
    assert car.step(True, driver) is None


READ = """
import json, sys
import grpc
from kuksa.val.v2 import types_pb2, val_pb2, val_pb2_grpc
stub = val_pb2_grpc.VALStub(grpc.insecure_channel(sys.argv[1]))
r = stub.GetValues(val_pb2.GetValuesRequest(signal_ids=[types_pb2.SignalID(path=p) for p in sys.argv[2:]]), timeout=10)
print(json.dumps([[getattr(d.value, d.value.WhichOneof("typed_value")), d.timestamp.ToNanoseconds()] for d in r.data_points]))
"""


@linux
def test_the_pinned_databroker_takes_the_mark_and_both_values(cpp: Dict[str, Path], grpc_python: Any, databroker: str,  # noqa: F811
                                                              tmp_path: Path) -> None:
    hold = hold_car.Hold([str(cpp[PROGRAM]), "vehicle", "--databroker", databroker, "--file", str(tmp_path / "v.json"),
                          "--requests", str(tmp_path)])
    try:
        before = time.time_ns()
        for _ in range(40):
            assert hold.tell({"t": int(time.monotonic() * 1000), "speed": 0.0, "park": False, "brake": True, "held": False})
            time.sleep(0.05)
        r = subprocess.run([str(grpc_python), "-I", "-B", "-c", READ, databroker, SOURCE, PARK, BRAKE], capture_output=True, text=True, timeout=60)
    finally:
        hold.close()
    assert r.returncode == 0, r.stderr[-1500:]
    got = json.loads(r.stdout)
    assert [v for v, _ts in got] == ["simulated", False, True] and all(before - 10**9 < ts <= time.time_ns() for _v, ts in got)


def test_the_park_lock_is_derived_from_the_hand_brake_and_two_seconds_of_standing() -> None:
    """CARLA has none, so the controls' own word for it says nothing."""
    car, sim, now = carla_car()
    driver = hold_car.Driver()
    driver.word("park off")

    def at(t: float, new: bool = True) -> Any:
        now[0] = t
        sim.frame += new
        return car.step(False, driver)["park"]
    ticks = [i / 10 for i in range(1, 60)]
    first = next(t for t in ticks if at(t))
    assert first == pytest.approx(2.1) and at(2.9)
    sim.v = 1.0                                           # rolls with the brake on
    assert not at(3.0)
    sim.v = 0.0
    assert not any(at(t) for t in (3.1, 4.0, 5.0)) and at(5.2)
    sim.control = Carla.VehicleControl()                  # no brake
    assert not at(5.3)
    sim.control = Carla.VehicleControl(hand_brake=True)
    assert not any(at(t) for t in (5.4, 6.3, 7.2)) and at(7.5)
    assert not at(9.0), "nothing is known of the time between two snapshots that are far apart"
    assert not at(11.5, new=False), "a server that stands still counts for nothing"
    assert not at(11.6)
    sim.v = float("nan")
    assert not at(11.7)


def test_the_simulators_line_grows_old_when_its_server_stops() -> None:
    car, sim, now = carla_car()
    driver = hold_car.Driver()
    sim.frame, now[0] = 2, 1.0
    assert car.step(False, driver)["t"] == 1.0
    now[0] = 5.0
    assert car.step(False, driver)["t"] == 1.0
    sim.gone = True
    assert car.step(False, driver) is None


# --- the vehicle's key ---------------------------------------------------------------------------------------------------------

def test_the_install_makes_one_key_for_a_vehicle_and_keeps_it(tmp_path: Path) -> None:
    gp = _module("sdv/ota/guest/guest_push.py")
    binary, key = tmp_path / "sdv-hold", tmp_path / "vehicle.key"
    binary.write_bytes(b"\x7fELF")
    first = gp.hold_files(binary, key, "203.0.113.10:7195")
    assert set(first) == {"hold/sdv-hold", "hold/key", "hold/vehicle"} and first["hold/vehicle"] == b"203.0.113.10:7195\n"
    assert len(first["hold/key"]) == 65 and gp.hold_files(binary, key, "203.0.113.10:7195") == first
    assert gp.hold_files(binary, tmp_path / "other.key", "203.0.113.10:7195")["hold/key"] != first["hold/key"]
    if os.name == "posix":
        assert stat.S_IMODE(key.stat().st_mode) == 0o600
        key.chmod(0o644)
        with pytest.raises(gp.PushError, match="other accounts"):
            gp.vehicle_key(key)
        key.chmod(0o600)
    key.write_bytes(b"0" * 63 + b"\n")
    with pytest.raises(gp.PushError, match="not a key"):
        gp.vehicle_key(key)
    for bad in ("name:1", "203.0.113.10", "203.0.113.10:0", "203.0.113.10:70000"):
        with pytest.raises(gp.PushError, match="--hold-vehicle"):
            gp.hold_files(binary, key, bad)
    import io
    import tarfile
    modes = {m.name: m.mode for m in tarfile.open(fileobj=io.BytesIO(gp.install_archive(REPO, first, 0)))}
    assert modes["hold/key"] == 0o600 and modes["hold/sdv-hold"] == 0o755
