#!/usr/bin/env python3
"""vehicle_standin.py -- a stand-in for the vehicle side of ota-lite's ota.vehicle conditions, for a bench (sdv/ota).

    vehicle_standin.py --file FILE --for SECONDS [--energy-pct N] [--status-dir DIR] [--drivable]

It writes FILE twice a second (through a rename) and removes it at its end: {"time", "mono", "boot", "energy_pct", "parked",
"drive_inhibited", "source": "stand-in"}. `parked` is always true: a bench stands. `energy_pct` is the N given by hand, left out when none is:
ota-lite then refuses, as it does for any unknown energy.
`drive_inhibited` is true while ota-lite's drive-request.json in DIR asks for it by the vehicle side's rule
(ota_update.drive_requested): a request that is no longer renewed asks nothing. --drivable plays a vehicle that does not obey.

ota-lite takes a stand-in's word only where the manifest says `ota.vehicle.bench`, and no guest image carries this file:
guest_push.py --bench brings it for one request.

In a vehicle two parts take its place: the battery management gives the energy, and the drive's control unit prevents driving
while the request stands and says so. ota-lite writes `stand-in` into its log with each check.

sdv-hold (sdv/cpp/hold) is the other stand-in: its word comes from a made-up or a simulated car that is really held.

Does not demonstrate: any energy, or that anything prevents driving. Every value is made up here.
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parent))

import ota_update  # noqa: E402

SOURCE = ota_update.STAND_IN
EVERY_S = 0.5


def state(now: float, mono: float, energy_pct: Optional[int], status_dir: Any, drivable: bool) -> Dict[str, Any]:
    asked = ota_update.drive_requested(status_dir, now)
    v: Dict[str, Any] = {"time": now, "mono": mono, "boot": ota_update.boot_id(), "parked": True, "drive_inhibited": asked and not drivable,
                         "source": SOURCE}
    if energy_pct is not None:
        v["energy_pct"] = energy_pct
    return v


def write(path: Path, value: Dict[str, Any]) -> None:
    tmp = path.with_name("." + path.name + ".tmp")
    tmp.write_bytes(ota_update.dump(value))
    os.replace(str(tmp), str(path))


def main(argv: Optional[Sequence[str]] = None, wall: Callable[[], float] = time.time, clock: Callable[[], float] = time.monotonic,
         sleep: Callable[[float], None] = time.sleep) -> int:
    p = argparse.ArgumentParser(prog="vehicle_standin.py", description="a bench's stand-in for the vehicle's energy and drive interlock")
    p.add_argument("--file", required=True, type=Path, help="ota.vehicle.file of the manifest")
    p.add_argument("--for", dest="seconds", required=True, type=float, help="how long, then the file is removed")
    p.add_argument("--energy-pct", type=int, default=None, choices=range(101), metavar="0..100")
    p.add_argument("--status-dir", default="/run/sdv-local/status/v1")
    p.add_argument("--drivable", action="store_true", help="never says that the vehicle cannot be driven")
    a = p.parse_args(argv)
    end = clock() + a.seconds
    print("vehicle_standin: a stand-in writes the vehicle's state: nothing here is measured, and nothing prevents driving", flush=True)
    try:
        while clock() < end:
            write(a.file, state(wall(), clock(), a.energy_pct, a.status_dir, a.drivable))
            sleep(EVERY_S)
    except KeyboardInterrupt:
        pass
    finally:
        try:
            os.unlink(str(a.file))
        except FileNotFoundError:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
