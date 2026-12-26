"""A vehicle that is parked, and one that stops being parked, on a stand-in host (sdv/ota).

`ota.parked: held` on a host with a databroker and on a guest that has the vehicle's word instead, and what a drive-off does at
each step of an update. No vehicle, no board and no Docker takes part: the car is the test's.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_sdv_ota as base  # noqa: E402
import test_sdv_ota_cuts as cuts  # noqa: E402
import test_sdv_ota_lite_release as rel  # noqa: E402
from test_sdv_ota_lite_release import host, ota, rh  # noqa: E402,F401

needs = pytest.mark.skipif(bool(rel.MISSING), reason="openssl Ed25519: " + (rel.MISSING or "present"))
SPEED, PARK = "Vehicle.Speed", "Vehicle.Powertrain.Transmission.IsParkLockEngaged"
BRAKE, ENGAGED = "Vehicle.Chassis.ParkingBrake.IsEngaged", "Vehicle.DualVm.DriveState.Engagement"
MARK = "Vehicle.DualVm.ParkState.Source"
HELD: Dict[str, Any] = {SPEED: 0.0, PARK: True, BRAKE: True, ENGAGED: 0}


class Car:
    """The car's four values, and its word in the vehicle's file, written whenever time passes: on the Orin that it cannot be driven
    (`interlock` False: nothing says so), on the `guest`, which has no other value of the car, that it is parked too."""

    interlock = True
    mark: Any = None        # who the databroker says wrote the park lock and the brake
    u: Any = None

    def __init__(self, r: Any, guest: bool, bench: bool = False) -> None:
        self.r, self.guest, self.now, self.asked = r, guest, dict(HELD), False
        section = dict({k: v for k, v in r.section().items() if k != "release_key"}, parked="held")
        section["vehicle"] = {"file": str(r.tmp / "vehicle.json"), "drive_inhibited": True, **({"bench": True} if bench else {})}
        r.write(section=section)
        if guest:
            r.time_state.write_bytes(b"orin\n")
            m = json.loads(r.h.manifest_path.read_text(encoding="utf-8"))
            m.update(host_role="pi4-linux", serves_no_speed=True)
            r.h.write_manifest(m)
        plain, me = type(r.h.source).read, self

        def read(source: Any, paths: Sequence[str]) -> Dict[str, Any]:
            if list(paths)[0] in HELD:
                if guest:                            # its databroker is up and has no leaf of the car
                    raise base.importlib.import_module("ota_health").NotServed("no leaf of the car")
                return {p: me.mark if p == MARK else me.now[p] for p in paths}
            return plain(source, paths)
        r.h.source.read = lambda paths: read(r.h.source, paths)
        self.say()

    def say(self) -> None:
        parked = self.now == HELD
        update = base.importlib.import_module("ota_update")
        asked = update.drive_requested(self.r.h.status_dir, self.r.h.clock.time())
        self.asked = self.asked or asked
        word = {"drive_inhibited": parked and asked and self.interlock, **({"parked": parked} if self.guest else {})}
        (self.r.tmp / "vehicle.json").write_text(json.dumps(dict(self.stamp(), **word)))

    def stamp(self) -> Dict[str, Any]:
        """The word's times and its source, as every writer gives them."""
        return {"time": self.r.h.clock.time(), "mono": self.r.h.clock.mono(), "boot": sys.modules["ota_update"].boot_id(), "source": "interlock"}

    def drive_off(self) -> None:
        self.now.update({SPEED: 8.0, PARK: False, BRAKE: False})
        self.say()

    def park(self) -> None:
        self.now = dict(HELD)
        self.say()

    def sleep(self, s: float) -> None:
        self.r.h.clock.sleep(s)
        asking = getattr(self.u, "_asking", None)
        if asking is not None:                       # the updater's thread renews its request in real time, and this clock runs ahead of that
            with asking._lock:
                asking._last = asking._look()
                asking._write()
        self.say()

    def polls(self, u: Any, n: int) -> None:
        for _ in range(n):
            u.run_poll()
            self.sleep(1.0)

    def updater(self, **kw: Any) -> Any:
        if self.guest:
            kw.update(host_role="pi4-linux")
        self.u = self.r.updater(sleep=self.sleep, **kw)
        return self.u

    def put(self, img: Any, seq: int, **over: Any) -> None:
        if self.guest:
            over.update(host_role="pi4-linux", compat={"vss_generation_digest": rel._sha(self.r.vss.read_bytes()), "ota_lite_min": "1.2.0"})
            st = self.r.statement(img, seq)
            st.update(over)
            data, sig = self.r.sign(st)
            name = img.image_id.split(":")[1]
            (self.r.sdir / (name + ".json")).write_bytes(data)
            (self.r.sdir / (name + ".sig")).write_bytes(sig)
        else:
            self.r.put(img, seq, **over)

    def apply(self, img: Any) -> Optional[str]:
        self.r.h.spool(img.image_id)
        return self.updater().poll_once()


BOTH = pytest.mark.parametrize("guest", [False, True], ids=["orin", "guest"])


@pytest.fixture
def car(rh: Any, guest: bool) -> Car:  # noqa: F811
    c = Car(rh, guest)
    c.put(rh.v4, 1)
    assert c.apply(rh.v4) == "applied", base.refusals(rh.h)
    c.put(rh.v5, 2)
    c.asked = False
    return c


def at(car: Car, word: str, do: Callable[[], None], after: bool = False) -> List[str]:
    """`do` runs once at the first docker `word`, before or after it; every docker word from there on is returned."""
    real, words, done = car.r.h.docker.call, [], []  # type: ignore[var-annotated]

    def call(args: Any, env: Any = None, timeout: float = 120.0) -> Any:
        first = args[0] == word and not done
        if done:
            words.append(args[0])
        if first and not after:
            done.append(1)
            do()
        got = real(args, env, timeout)
        if first and after:
            done.append(1)
            do()
        car.say()
        return got
    car.r.h.docker.call = call
    return words


def spent(car: Car) -> int:
    """The highest sequence that is used up, whether its version was installed or came back."""
    return int(car.r.release_state()["spent"]["test"])


@needs
@BOTH
def test_a_parked_car_takes_the_update(car, guest):
    assert car.apply(car.r.v5) == "applied" and cuts._running(car.r.h) == [car.r.v5.image_id] and spent(car) == 2
    assert car.asked


@needs
@BOTH
def test_a_parked_car_that_nothing_holds_takes_no_update(car):
    """Asked, and it does not say that it cannot be driven: nothing is pulled or stopped."""
    car.interlock, pulled = False, car.r.pulled_app()
    car.say()
    assert car.apply(car.r.v5) == "refused"
    assert base.refusals(car.r.h)[-1] == ("may-run", "the vehicle does not say that it cannot be driven") and car.asked
    assert car.r.pulled_app() == pulled and cuts._running(car.r.h) == [car.r.v4.image_id] and spent(car) == 1


@needs
@BOTH
def test_a_hold_that_ends_while_the_old_version_stops_brings_the_same_version_back(car):
    """The car still stands with both brakes on, and somebody may drive it now."""
    def let_go() -> None:
        car.interlock = False
    at(car, "stop", let_go)
    assert car.apply(car.r.v5) == "rolled-back" and cuts._running(car.r.h) == [car.r.v4.image_id] and spent(car) == 1


@needs
@BOTH
def test_the_version_before_comes_back_in_a_parked_car_that_nothing_holds(car):
    """The new version fails its check. The one before ran here, so it does not need the word that the car cannot be driven."""
    def let_go() -> None:
        car.interlock = False
        car.say()
    car.r.h.behaviour[car.r.v5.image_id] = "silent"
    at(car, "run", let_go)
    assert car.apply(car.r.v5) == "rolled-back"
    assert cuts._running(car.r.h) == [car.r.v4.image_id] and spent(car) == 2
    assert not (car.r.h.status_dir / "drive-request.json").exists()


@needs
@BOTH
@pytest.mark.parametrize("word, got, runs", [("pull", "refused", "v4"), ("stop", "rolled-back", "v4"), ("rm", "rolled-back", "v4"),
                                             ("run", "applied", "v5")])
def test_a_hold_that_ends_at_a_docker_word_starts_no_new_version(car, word, got, runs):
    """The four values still read parked. Before the stop nothing is stopped, after it the version that ran comes back."""
    def let_go() -> None:
        car.interlock = False
        car.say()
    at(car, word, let_go)
    assert car.apply(car.r.v5) == got and cuts._running(car.r.h) == [getattr(car.r, runs).image_id]


@needs
@BOTH
def test_a_hold_that_ends_between_the_gate_and_the_stop_stops_nothing(car, monkeypatch):
    updater = sys.modules["ota_lite"].Updater
    real = updater._write_journal

    def journal(self: Any, state: str, *a: Any, **kw: Any) -> Any:
        got = real(self, state, *a, **kw)
        if state == "switching":
            car.interlock = False
            car.say()
        return got
    monkeypatch.setattr(updater, "_write_journal", journal)
    before = len(car.r.h.docker.calls)
    assert car.apply(car.r.v5) == "refused" and spent(car) == 1 and cuts._running(car.r.h) == [car.r.v4.image_id]
    assert not [c for c in car.r.h.docker.calls[before:] if c[0][0] in ("stop", "rm", "run")]


@needs
@pytest.mark.parametrize("how, power", [("no-interlock", False), ("no-interlock", True), ("no-file", False), ("stand-in", False), ("old-word", True)])
@BOTH
def test_a_cut_switch_starts_no_new_version_in_a_car_that_nothing_holds(ota, tmp_path, guest, power, how):  # noqa: F811
    """ota-lite is cut at each point of a switch. It comes back in a car that reads parked by its values and does not say that it cannot
    be driven. The version that ran until then starts again, and never the new one."""
    n = 0
    while True:
        r = cuts._new(ota, tmp_path / str(n))
        c = Car(r, guest)
        c.put(r.v4, 1)
        assert c.apply(r.v4) == "applied"
        c.put(r.v5, 2)
        r.h.spool(r.v5.image_id)
        points = cuts.Points(ota, r.h, n, "before")
        try:
            with points:
                c.updater().poll_once()
        except cuts.Cut:
            pass
        else:
            break
        ran = list(r.h.started())
        if power:
            cuts._power_cut(r.h)
        word, say, stamp = r.tmp / "vehicle.json", c.say, c.stamp
        c.interlock = how != "no-interlock"
        if how == "stand-in":
            c.stamp = lambda plain=stamp: dict(plain(), source="stand-in")  # type: ignore[method-assign]
        elif how in ("no-file", "old-word"):
            c.say()
            c.say = lambda: None  # type: ignore[method-assign]
            if how == "no-file":
                word.unlink()
            r.h.clock.sleep(30.0)
        c.park()
        u = c.updater()
        u.run_start()
        c.polls(u, 10)
        new = r.h.started()[len(ran):]
        assert r.v5.image_id in ran or r.v5.image_id not in new, points.names[-1]
        runs = cuts._running(r.h)                        # the version that ran is there at once, whether the word ever comes or not
        assert runs == [r.v4.image_id] or (runs == [r.v5.image_id] and r.v5.image_id in ran), points.names[-1]
        c.interlock, c.say, c.stamp = True, say, stamp  # type: ignore[method-assign]
        c.polls(u, 30)
        assert cuts._running(r.h) in ([r.v4.image_id], [r.v5.image_id]), points.names[-1]
        n += 1
    assert n > 9


@needs
@BOTH
def test_the_version_that_ran_starts_again_in_a_car_that_nothing_holds(car):
    """An application that ended is no change of the vehicle."""
    car.interlock = False
    car.drive_off()
    cuts._power_cut(car.r.h)
    u = car.updater()
    u.run_start()
    car.polls(u, 3)
    assert cuts._running(car.r.h) == [car.r.v4.image_id]


@needs
@pytest.mark.parametrize("bench", [False, True], ids=["vehicle", "bench"])
def test_a_simulated_cars_park_lock_and_brake_count_on_a_bench_only(rh, bench):  # noqa: F811
    c = Car(rh, guest=False, bench=bench)
    c.mark = "simulated"
    c.put(rh.v4, 1)
    assert c.apply(rh.v4) == ("applied" if bench else "refused")
    if not bench:
        assert base.refusals(rh.h)[-1] == ("may-run", "the vehicle is not parked")
        assert [e["leaf"] for e in rh.h.log() if e["event"] == "parked-simulated"] == [PARK]
        c.mark = "another word"
        (rh.h.state / "processed").unlink()
        assert c.apply(rh.v4) == "applied"


@needs
def test_a_databroker_without_the_mark_is_asked_for_the_value_alone(rh):  # noqa: F811
    c = Car(rh, guest=False)
    plain, asked = rh.h.source.read, []

    def read(paths: Sequence[str]) -> Dict[str, Any]:
        asked.append(list(paths))
        if MARK in paths:
            raise base.importlib.import_module("ota_health").NotServed("no such leaf")
        return dict(plain(paths))
    rh.h.source.read = read
    c.put(rh.v4, 1)
    assert c.apply(rh.v4) == "applied" and [PARK, MARK] in asked and [PARK] in asked


@needs
@BOTH
def test_a_stand_ins_word_counts_for_nothing_outside_a_bench(car):
    plain = car.stamp
    car.stamp = lambda: dict(plain(), source="stand-in")
    car.say()
    assert car.apply(car.r.v5) == "refused" and "stand-in" in base.refusals(car.r.h)[-1][1] and spent(car) == 1


@needs
@BOTH
@pytest.mark.parametrize("leaf, value", [(SPEED, 0.5), (SPEED, None), (PARK, False), (PARK, None), (BRAKE, False), (BRAKE, None),
                                         (ENGAGED, 1), (ENGAGED, None)])
def test_a_car_that_is_not_parked_refuses_before_the_pull(car, leaf, value):
    car.now[leaf] = value
    car.say()
    pulled = car.r.pulled_app()
    assert car.apply(car.r.v5) == "refused" and base.refusals(car.r.h)[-1][0] == "may-run"
    assert car.r.pulled_app() == pulled and cuts._running(car.r.h) == [car.r.v4.image_id] and spent(car) == 1


@needs
@BOTH
@pytest.mark.parametrize("over, why", [({"drive_inhibited": True}, "does not say that it is parked"),
                                       ({"parked": True}, "does not say that it cannot be driven"),
                                       ({"parked": 1, "drive_inhibited": True}, "does not say that it is parked")])
def test_neither_word_of_the_vehicle_stands_for_the_other(car, guest, over, why):
    """Parked is never written as `cannot be driven`, nor the other way."""
    if not guest:
        pytest.skip("the values themselves are read there")
    car.say = lambda: (car.r.tmp / "vehicle.json").write_text(json.dumps(  # type: ignore[method-assign]
        dict(car.stamp(), **over)))
    car.say()
    assert car.apply(car.r.v5) == "refused" and why in base.refusals(car.r.h)[-1][1]


@needs
@BOTH
def test_a_drive_off_during_the_pull_stops_nothing(car):
    words = at(car, "pull", car.drive_off)
    assert car.apply(car.r.v5) == "refused" and base.refusals(car.r.h)[-1][0] == "may-run"
    assert "stop" not in words and cuts._running(car.r.h) == [car.r.v4.image_id] and spent(car) == 1


@needs
@pytest.mark.parametrize("guest", [True], ids=["guest"])
@pytest.mark.parametrize("seconds", [1.0, 2.0, 4.0])
def test_the_word_of_a_writer_that_died_at_the_pull_counts_for_a_second_and_a_half(car, seconds):
    """Then nobody knows whether the car drives. A car that is held is kept so for longer than that (sdv/cpp/hold)."""
    def dies() -> None:
        car.say = lambda: None
        car.r.h.clock.sleep(seconds)
    words = at(car, "pull", dies)
    got = car.apply(car.r.v5)
    if seconds < 1.5:
        assert words and (got == "applied" or "old" in base.refusals(car.r.h)[-1][1])
        return
    assert got == "refused" and "old" in base.refusals(car.r.h)[-1][1] and "stop" not in words
    assert cuts._running(car.r.h) == [car.r.v4.image_id] and spent(car) == 1


@needs
@pytest.mark.parametrize("guest", [True], ids=["guest"])
@pytest.mark.parametrize("over, ok", [({}, True), ({"boot": "00000000-0000-4000-8000-000000000000"}, False), ({"boot": None}, False),
                                      ({"mono": -2.0}, False),
                                      ({"mono": 1.0}, False), ({"mono": None}, False), ({"mono": -1.0}, True)])
def test_a_word_of_an_earlier_start_does_not_count(car, over, ok):
    """Its wall time is right, as after a clock that was set back. `mono` here is against the updater's own clock."""
    said = car.say

    def say() -> None:
        said()
        doc = json.loads((car.r.tmp / "vehicle.json").read_text())
        doc.update({k: doc["mono"] + v if k == "mono" and v is not None else v for k, v in over.items()})
        (car.r.tmp / "vehicle.json").write_text(json.dumps(doc))
    car.say = say
    car.say()
    assert car.apply(car.r.v5) == ("applied" if ok else "refused")
    assert ok or "earlier start" in base.refusals(car.r.h)[-1][1]


@needs
@BOTH
def test_a_drive_off_between_the_gate_and_the_stop_stops_nothing(car, monkeypatch):
    """The journal's `switching` is the last thing written before the stop."""
    updater = sys.modules["ota_lite"].Updater
    real = updater._write_journal

    def journal(self: Any, state: str, *a: Any, **kw: Any) -> Any:
        got = real(self, state, *a, **kw)
        if state == "switching":
            car.drive_off()
        return got
    monkeypatch.setattr(updater, "_write_journal", journal)
    before = len(car.r.h.docker.calls)
    assert car.apply(car.r.v5) == "refused" and base.refusals(car.r.h)[-1] == ("may-run", "the vehicle is not parked any more")
    assert not [c for c in car.r.h.docker.calls[before:] if c[0][0] in ("stop", "rm", "run")]
    assert cuts._journal(car.r.h)["state"] == "settled" and cuts._running(car.r.h) == [car.r.v4.image_id] and spent(car) == 1


@needs
@BOTH
def test_a_drive_off_while_the_old_version_stops_brings_the_same_version_back(car):
    """The version the driver had until now runs again while the car drives; the new one is never started nor spent, and is taken
    when it is asked for at the next stop."""
    at(car, "stop", car.drive_off)
    started = len(car.r.h.started())
    assert car.apply(car.r.v5) == "rolled-back" and cuts._running(car.r.h) == [car.r.v4.image_id]
    assert len(car.r.h.started()) == started + 1 and spent(car) == 1
    assert [e["event"] for e in car.r.h.log()].count("drove-off") == 1
    j = cuts._journal(car.r.h)
    assert j["state"] == "settled" and j["current"]["image_id"] == car.r.v4.image_id and j.get("waiting") is None
    car.park()
    (car.r.h.state / "processed").unlink()
    assert car.apply(car.r.v5) == "applied" and spent(car) == 2


@needs
@BOTH
def test_a_drive_off_once_the_new_version_starts_stops_nothing_more(car):
    words = at(car, "run", car.drive_off)
    assert car.apply(car.r.v5) == "applied" and cuts._running(car.r.h) == [car.r.v5.image_id]
    assert not {"stop", "rm", "kill", "run"} & set(words)


@needs
@BOTH
def test_a_new_version_that_fails_while_the_car_drives_gives_way_at_once(car):
    """The version before ran here, so it may start while the car drives."""
    car.r.h.behaviour[car.r.v5.image_id] = "silent"
    at(car, "run", car.drive_off)
    assert car.apply(car.r.v5) == "rolled-back" and cuts._running(car.r.h) == [car.r.v4.image_id] and spent(car) == 2
    assert "waiting" not in cuts._journal(car.r.h)
    started = len(car.r.h.started())
    u = car.updater()
    u.run_start()
    car.polls(u, 80)
    assert cuts._running(car.r.h) == [car.r.v4.image_id] and len(car.r.h.started()) == started
    assert not (car.r.h.status_dir / "drive-request.json").exists()


@needs
@BOTH
def test_with_no_version_before_a_drive_off_starts_nothing(rh, guest):  # noqa: F811
    c = Car(rh, guest)
    c.put(rh.v5, 1)
    rh.h.docker.containers.clear()
    real, me = sys.modules["ota_lite"].Updater._stop_old, c

    def stop(self: Any) -> Any:
        got = real(self)
        me.drive_off()
        return got
    u = c.updater()
    u._stop_old = lambda: stop(u)
    rh.h.spool(rh.v5.image_id)
    assert u.poll_once() == "rolled-back" and cuts._running(rh.h) == [] and rh.h.started() == []
