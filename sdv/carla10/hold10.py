#!/usr/bin/env python3
"""hold10.py -- the ego of CARLA 1.0 as the car of sdv-hold: its hand brake is really held (sdv/carla10, sdv/cpp/hold).

    usage: hold10.py [--host 127.0.0.1] [--controls FIFO] HOLD vehicle <sdv-hold's options>

It attaches to the one actor of role `ego` that the project client has spawned, never ticks, changes no setting and spawns nothing.
The driver's controls are sdv/sim/hold_car.py's words. Ten times a second it reads the newest snapshot and the ego's control:

  speed   the length of the velocity in km/h, rounded to SPEED_STEP_KMH: a standing car of the simulator still trembles
  brake   the control's hand_brake as the server gives it back, never what was asked
  park    DERIVED. CARLA's control has no park lock, and the native interface discards PARK (sdv/carla10/README.md). The rule: the hand
          brake reads back on and the speed reads 0 in every snapshot for PARK_AFTER_S, by this program's clock at the
          first sight of each frame. So this value is no second lock beside the brake: it says nothing that the other two do not.
          The controls' words `park on|off` do nothing here
  held    true when the last tick asked for the hold, this program applied the hand brake for it, and the server gives it back

While the car is held the hand brake is applied again whenever it does not read back, and the release switch does nothing. The switch
and the pedal together release it otherwise. A snapshot that no longer advances keeps its old time, so sdv-hold stops believing it and
writes neither leaf any more. sdv-hold writes both into the databroker once a snapshot, marked as simulated.

DOES NOT SHOW: a run against a CARLA server (the tests use a stand-in), nor which control wins on a server whose native interface
drives the same car: a hand brake that does not read back is not `held`, and no word says that the car cannot be driven.
"""
from __future__ import annotations

import argparse
import math
import os
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Sequence

HERE = Path(__file__).resolve().parent
for _p in (HERE, HERE.parent / "sim"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
import hold_car  # noqa: E402
import npc10  # noqa: E402

SPEED_STEP_KMH = 0.1
PARK_AFTER_S = 2.0          # design: longer than a stop on the way to a parking place, and well under sdv-hold's own ten seconds
GAP_S = 1.0                 # design: two snapshots further apart say nothing of the time between them (hold_core.hpp VALUE_MAX_AGE_NS)


class CarlaCar:
    def __init__(self, carla: Any, world: Any, ego: Any, clock: Callable[[], float] = time.monotonic) -> None:
        self._carla, self._world, self._ego, self._clock = carla, world, ego, clock
        self._frame: Optional[int] = None
        self._at = clock()
        self._applied = False
        self._stood: Optional[float] = None        # since when the car stands with its hand brake on
        self._seen = self._at

    def _apply(self, on: bool) -> None:
        c = self._ego.get_control()
        self._ego.apply_control(self._carla.VehicleControl(throttle=0.0, steer=c.steer, brake=1.0 if on else 0.0, hand_brake=on))

    def _parked(self, stands: bool) -> bool:
        """The derived park lock, by the times of the snapshots."""
        if not stands:
            self._stood = None
        elif self._stood is None or self._at - self._seen > GAP_S:
            self._stood = self._at
        self._seen = self._at
        return self._stood is not None and self._at - self._stood >= PARK_AFTER_S

    def step(self, asked: bool, driver: hold_car.Driver) -> Optional[Dict[str, Any]]:
        try:
            snapshot = self._world.get_snapshot()
            actor = snapshot.find(self._ego.id)
            if snapshot.frame != self._frame:
                self._frame, self._at = snapshot.frame, self._clock()
            brake = bool(self._ego.get_control().hand_brake)
            if asked:
                if not brake or not self._applied:
                    self._apply(True)
                held, self._applied = brake and self._applied, True
            else:
                held = self._applied = False
                if driver.apply:
                    self._apply(True)
                elif driver.release and driver.pedal and brake:
                    self._apply(False)
            driver.apply = False
        except RuntimeError as e:                 # CARLA's client: the server or the ego is gone. Nothing is said
            print("hold10: %s" % str(e).splitlines()[0][:120] if str(e) else "hold10: the server is gone", file=sys.stderr)
            return None
        if actor is None:
            return None
        v = actor.get_velocity()
        kmh = 3.6 * math.sqrt(v.x * v.x + v.y * v.y + v.z * v.z)
        speed = round(kmh / SPEED_STEP_KMH) * SPEED_STEP_KMH if math.isfinite(kmh) else None
        return {"t": self._at, "speed": speed, "park": self._parked(brake and speed == 0.0), "brake": brake, "held": held}


def attach(carla: Any, host: str) -> CarlaCar:
    world = npc10._connect(carla, host).get_world()
    why = npc10._first_tick(world)
    if why is not None:
        raise npc10.NpcRefused(why)
    egos = npc10._of_role(world, npc10.EGO_ROLE_NAME)
    if len(egos) != 1:
        raise npc10.NpcRefused("%d actors carry role_name ego, not one" % len(egos))
    return CarlaCar(carla, world, egos[0])


def main(argv: Optional[Sequence[str]] = None, carla: Any = None) -> int:
    def extra(p: argparse.ArgumentParser) -> None:
        p.add_argument("--host", default=npc10.HOST)
    a = hold_car.parse(argv, extra)
    try:
        npc10.preflight(a.host, None)
        if carla is None:
            import carla as module
            carla = module
        car = attach(carla, a.host)
    except (npc10.NpcRefused, ImportError, RuntimeError) as e:
        print("hold10: refused: %s" % e, file=sys.stderr)
        return 2
    driver = hold_car.Driver()
    hold_car.listen(driver, a.controls)
    hold = hold_car.Hold([a.hold, *a.options])
    try:
        return hold_car.run(hold, car, driver, lambda text: print(text, flush=True))
    except KeyboardInterrupt:
        return 130
    finally:
        hold.close()
        if a.controls is not None:
            os.unlink(a.controls)


if __name__ == "__main__":
    sys.exit(main())
