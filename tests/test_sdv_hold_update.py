"""ota-lite's loop beside a living sdv-hold, in real time: a guest's updater, the hold of a made-up car and its driver (sdv/ota, sdv/cpp/hold).

The updater, sdv-hold on both sides and the car are the tree's own; Docker, the application and the databroker are the tests'.

Does not show: a guest, a board, a vehicle's interlock, or any timing.
"""
from __future__ import annotations

import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, List, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_sdv_ota as base  # noqa: E402
import test_sdv_ota_cuts as cuts  # noqa: E402
from test_sdv_carstate import bi, broker, grpc_python  # noqa: E402,F401
from test_sdv_hold import ENGAGEMENT, PROGRAM, Pair, cpp, hold_car, linux  # noqa: E402,F401
from test_sdv_ota_lite_release import host, ota, rh  # noqa: E402,F401
from test_sdv_ota_parked import Car, needs  # noqa: E402

PAUSE_S = 60.0                  # hold_core.hpp, HOLD_PAUSE_NS


class RealClock:
    """The harness's clock on this host's: sdv-hold runs in real time."""

    @property
    def t(self) -> float:
        return time.monotonic()

    def mono(self) -> float:
        return time.monotonic()

    def time(self) -> float:
        return time.time()

    def sleep(self, s: float) -> None:
        time.sleep(max(s, 0.0))


def wait(what: Callable[[], Any], seconds: float, why: str) -> None:
    end = time.monotonic() + seconds
    while not what():
        assert time.monotonic() < end, why
        time.sleep(0.02)


@needs
@linux
def test_the_driver_ends_the_hold_and_the_version_before_comes_back_while_the_car_drives(cpp, broker, rh, tmp_path):  # noqa: F811
    """The new version fails after the driver has driven off. The version before comes back at once: it waits neither for a stop nor for
    a hold, and the car is not held again, at the next stop either."""
    h, v4, v5 = rh.h, rh.v4, rh.v5
    h.clock = RealClock()
    car = Car(rh, True, bench=True)                          # sdv-hold is a stand-in
    car.say = lambda: None  # type: ignore[method-assign]
    (rh.tmp / "vehicle.json").unlink()
    pair = Pair(cpp, broker, tmp_path, rh.tmp / "vehicle.json", h.status_dir)
    holds: List[Tuple[float, bool]] = []
    act: List[float] = []
    stop = threading.Event()

    def watch() -> None:
        while not stop.wait(0.02):
            holds.append((time.monotonic(), pair.hold.asked()))
    threading.Thread(target=watch, daemon=True).start()
    real = h.docker.call

    def call(args: Any, env: Any = None, timeout: float = 120.0) -> Any:
        got = real(args, env, timeout)
        if args[0] == "run" and v5.image_id in h.started() and not act:
            assert pair.car.brake and pair.hold.asked()
            pair.driver.word("release on")
            pair.driver.word("pedal on")
            wait(lambda: not pair.car.brake, 20, "the driver cannot end the hold")
            act.append(time.monotonic())
            for word in ("release off", "pedal off", "park off", "drive"):
                pair.driver.word(word)
            wait(lambda: pair.car.speed > 0, 5, "the car does not drive")
        return got
    h.docker.call = call
    u = None
    try:
        wait(lambda: pair.problem(inhibited=False) is None, 40, "the car does not stand parked")
        car.put(v4, 1)
        assert car.apply(v4) == "applied", base.refusals(h)
        wait(lambda: not pair.hold.asked(), 10, "the hold outlives the update")
        h.behaviour[v5.image_id] = "silent"
        car.put(v5, 2)
        assert car.apply(v5) == "rolled-back", base.refusals(h)
        assert act and pair.car.speed > 0 and cuts._running(h) == [v4.image_id] and h.started()[-1] == v4.image_id

        u = car.updater()
        u.run_start()
        for word in ("brake", "park on"):
            pair.driver.word(word)
        started = len(h.started())
        for _ in range(20):
            u.run_poll()
            time.sleep(0.5)
        assert time.monotonic() - act[0] < PAUSE_S and cuts._running(h) == [v4.image_id] and len(h.started()) == started
        assert not [t for t, on in holds if on and t > act[0] + 0.5], "held again too soon after the driver's act"
        for _ in range(2):
            u.run_poll()
        wait(lambda: not pair.hold.asked(), 20, "the hold outlives the repair")
        for word in ("release on", "pedal on"):
            pair.driver.word(word)
        wait(lambda: not pair.car.brake, 5, "the car cannot be driven after the update")
    finally:
        stop.set()
        pair.close()


@needs
@linux
def test_an_orins_updater_beside_the_word_that_the_hold_writes_on_its_own_host(cpp, broker, rh, tmp_path):  # noqa: F811
    """`sdv-hold vehicle --file --requests`, no datagram. The updater reads the four values of the same car and the word: the update runs
    in the held car, and one whose sdv-hold dies at the stop brings the version back that ran."""
    h, v4, v5 = rh.h, rh.v4, rh.v5
    h.clock = RealClock()
    car = Car(rh, False, bench=True)
    car.say = lambda: None  # type: ignore[method-assign]
    word = rh.tmp / "vehicle.json"
    word.unlink()
    stop, made, driver = threading.Event(), hold_car.MadeUpCar(), hold_car.Driver()

    def engage() -> None:
        while not stop.wait(0.1):
            broker.set(ENGAGEMENT, 0, time.time_ns(), kind="uint32")
    threads = [threading.Thread(target=engage, daemon=True)]
    threads[0].start()
    hold = hold_car.Hold([str(cpp[PROGRAM]), "vehicle", "--databroker", broker.target, "--file", str(word), "--requests", str(h.status_dir)])
    threads.append(threading.Thread(target=hold_car.run, args=(hold, made, driver, lambda _s: None), daemon=True))
    threads[1].start()
    real, held = h.docker.call, []  # type: ignore[var-annotated]

    def call(args: Any, env: Any = None, timeout: float = 120.0) -> Any:
        got = real(args, env, timeout)
        if args[0] == "stop":
            held.append(hold.asked())
            if len(held) == kill_at:
                hold._child.kill()
                time.sleep(2.0)                              # past WORD_MAX_AGE_S
        return got
    h.docker.call = call
    kill_at = 0
    try:
        wait(word.exists, 20, "sdv-hold writes no word")
        time.sleep(11.0)                                     # parked is ten seconds
        car.put(v4, 1)
        assert car.apply(v4) == "applied", base.refusals(h)
        wait(lambda: not hold.asked(), 10, "the hold outlives the update")
        car.put(v5, 2)
        held.clear()
        kill_at = 1
        assert car.apply(v5) == "rolled-back", base.refusals(h)
        assert held and held[0] and cuts._running(h) == [v4.image_id]
    finally:
        stop.set()
        driver.quit = True
        hold.close()
