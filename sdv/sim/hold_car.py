#!/usr/bin/env python3
"""hold_car.py -- a car for sdv-hold: the pipe to it, the driver's controls, and a made-up car on a PC (sdv/sim, sdv/cpp/hold).

    hold_car.py [--controls FIFO] HOLD vehicle <sdv-hold's options>

HOLD is the sdv-hold program; it is started here, gets the car's values and the driver's controls ten times a second, a line each, and
answers with one at each of its ticks: whether the car is to be held, and what the driver is told. A hold is kept for ASK_MAX_AGE_S after the
last such line, also when sdv-hold is killed: an updater may take its last word for a little less (ota_update.HOLD_KEPT_S). After that
nothing is held, and the parking brake stays on until the driver releases it.

The controls are words, one a line, on stdin or on a FIFO made here: `park on|off` the selector, `release on|off` the release switch of
the parking brake, `pedal on|off` the foot brake, `brake` the brake's apply switch, `drive` asks for speed, `quit`. They are the driver's:
nothing else reaches the release switch and the pedal, no datagram, no file and no value of the databroker.

THE MADE-UP CAR moves only in gear with the parking brake off. The switch and the pedal together release the brake, unless the car is
held. sdv/carla10/hold10.py puts a car of CARLA in its place.

Does not demonstrate: a vehicle's interlock. The held brake is this program's own refusal, and every value is made up.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Sequence, TextIO

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ota"))
import ota_update  # noqa: E402

TICK_S = 0.1
ASK_MAX_AGE_S = ota_update.HOLD_KEPT_S
SPEED_KMH = 8.0                 # the made-up car's one speed
# What the driver reads, by sdv-hold's state.
TOLD = {"holding": "An update is about to start. The car is being held.",
        "held": "An update is running and the car is held. To drive: press the foot brake and hold the release switch for 3 seconds.",
        "overridden": "You have ended the hold. The car can be driven. The update stops where it can.",
        "ended": "The car is no longer held."}
COUNTING = "Keep both pressed: %d"


class Hold:
    """sdv-hold as a child: tell() gives it the car's line, asked() is whether it wants the car held now."""

    def __init__(self, argv: Sequence[str], clock: Callable[[], float] = time.monotonic) -> None:
        self._clock, self._last, self._at = clock, {"hold": False, "state": "unknown", "release_in_s": None}, clock()
        self._child = subprocess.Popen(list(argv), stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1)
        self._thread = threading.Thread(target=self._read, daemon=True)
        self._thread.start()

    def _read(self) -> None:
        assert self._child.stdout is not None
        for line in self._child.stdout:
            try:
                doc = json.loads(line)
            except ValueError:
                continue
            if isinstance(doc, dict) and isinstance(doc.get("hold"), bool):
                self._last, self._at = doc, self._clock()

    def last(self) -> Dict[str, Any]:
        """The last answer, or that the hold has ended once it is too old."""
        doc = self._last
        return doc if self._clock() - self._at <= ASK_MAX_AGE_S else {"hold": False, "state": "ended", "release_in_s": None}

    def asked(self) -> bool:
        return self.last()["hold"] is True

    def tell(self, *lines: Dict[str, Any]) -> bool:
        assert self._child.stdin is not None
        try:
            for line in lines:
                self._child.stdin.write(json.dumps(line, separators=(",", ":"), allow_nan=False) + "\n")
            self._child.stdin.flush()
        except (OSError, ValueError):
            return False
        return self._child.poll() is None

    def close(self) -> int:
        try:
            assert self._child.stdin is not None
            self._child.stdin.close()
        except OSError:
            pass
        try:
            return self._child.wait(5)
        except subprocess.TimeoutExpired:
            self._child.kill()
            return self._child.wait()


class Driver:
    """The driver's controls as they stand now, by the words read."""

    def __init__(self) -> None:
        self.park, self.release, self.pedal = True, False, False
        self.apply = self.drive = self.quit = False

    def word(self, line: str) -> bool:
        what = line.split()
        if len(what) == 2 and what[0] in ("park", "release", "pedal") and what[1] in ("on", "off"):
            setattr(self, what[0], what[1] == "on")
            if what == ["park", "on"]:
                self.drive = False
        elif what == ["brake"]:
            self.apply, self.drive = True, False
        elif what == ["drive"]:
            self.drive = True
        elif what == ["quit"]:
            self.quit = True
        else:
            return False
        return True

    def listen(self, f: TextIO) -> None:
        def read() -> None:
            for line in f:
                if line.strip() and not self.word(line):
                    print("hold_car: not a control: park|release|pedal on|off, brake, drive, quit", file=sys.stderr)
        threading.Thread(target=read, daemon=True).start()


class MadeUpCar:
    def __init__(self) -> None:
        self.speed, self.brake = 0.0, True

    def step(self, asked: bool, driver: Driver) -> Dict[str, Any]:
        """One tick: what the controls do, and the car's values after it."""
        if driver.apply:
            self.brake, driver.apply = True, False
        if driver.release and driver.pedal and not asked:
            self.brake = False
        moves = driver.drive and not driver.park and not self.brake and not driver.pedal
        self.speed = SPEED_KMH if moves else 0.0
        return {"speed": self.speed, "park": driver.park, "brake": self.brake, "held": asked and self.brake}


def run(hold: Hold, car: Any, driver: Driver, say: Callable[[str], None], sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic) -> int:
    """The car's loop until `quit` or sdv-hold's end. A car whose step gives None says nothing at this tick; the driver's controls are said
    whatever the car does, on a line of their own. A speed that is no number is not known."""
    told: Optional[str] = None
    while not driver.quit:
        asked = hold.asked()                     # once for the tick: the last step before the end is one of a car that is not held
        values = car.step(asked, driver)
        lines = [{"t": int(clock() * 1000), "release": driver.release, "pedal": driver.pedal}]
        if values is not None:
            t, speed = values.pop("t", clock()), values.pop("speed")
            lines.append(dict({"t": int(t * 1000), "speed": speed if speed is not None and math.isfinite(speed) else None}, **values))
        if not hold.tell(*lines) and not asked:
            print("hold_car: sdv-hold has ended: the car is not held", file=sys.stderr)
            return 1
        now = hold.last()
        text = COUNTING % now["release_in_s"] if now.get("release_in_s") is not None else TOLD.get(now["state"], "")
        if text != told:
            told = text
            if text:
                say(text)
        sleep(TICK_S)
    return 0


def parse(argv: Optional[Sequence[str]], extra: Callable[[argparse.ArgumentParser], None] = lambda _p: None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="a car for sdv-hold")
    p.add_argument("--controls", help="a FIFO for the driver's words, made here (default: stdin)")
    extra(p)
    p.add_argument("hold", help="the sdv-hold program")
    p.add_argument("options", nargs=argparse.REMAINDER, help="its command line")
    return p.parse_args(argv)


def listen(driver: Driver, controls: Optional[str]) -> None:
    if controls is None:
        driver.listen(sys.stdin)
        return
    os.mkfifo(controls, 0o600)
    # opened for both directions: the FIFO has no end while this program runs
    driver.listen(os.fdopen(os.open(controls, os.O_RDWR), "r", encoding="ascii", errors="replace"))


def main(argv: Optional[Sequence[str]] = None) -> int:
    a = parse(argv)
    driver = Driver()
    listen(driver, a.controls)
    hold = Hold([a.hold, *a.options])
    try:
        return run(hold, MadeUpCar(), driver, lambda text: print(text, flush=True))
    except KeyboardInterrupt:
        return 130
    finally:
        hold.close()
        if a.controls is not None:
            os.unlink(a.controls)


if __name__ == "__main__":
    sys.exit(main())
