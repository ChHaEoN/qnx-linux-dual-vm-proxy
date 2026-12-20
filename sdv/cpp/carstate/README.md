# sdv/cpp/carstate: sdv-car-state

CL-P1 of the cluster feed v2's producers. One host process beside the cluster feeder, on the Orin's loopback databroker.
It reads `Vehicle.DualVm.Motion.LongitudinalVelocity` (m/s) and `Vehicle.AngularVelocity.Yaw` (degrees/s) every 50 ms and
publishes the five standard paths that `sdv/cluster/feed.py --feed v2` reads and that nothing wrote before. It edits no
catalogue, DBC, stack code or feeder. Engagement and takeover (CL-P2) are not here.

| path | type, unit | what is written | rate |
|---|---|---|---|
| `Vehicle.Acceleration.Lateral` | float, m/s^2, left positive | `v x yaw x pi/180` | up to 20 Hz |
| `Vehicle.TraveledDistance` | uint32, m | the saved odometer | 1 Hz |
| `Vehicle.TripMeterReading` | uint32, m | the saved trip | 1 Hz |
| `Vehicle.Powertrain.Range` | uint32, m | 400 km minus the saved trip, floored at 0; only with `--simulate range` | 1 Hz |
| `Vehicle.Exterior.AirTemperature` | float, Celsius | a fixed 15; only with `--simulate temp` | 1 Hz |

## Rules

- **Lateral acceleration is derived, not sensed.** It is the steady-turn value with no sideslip. It is written only when
  both inputs are at most 200 ms old (the databroker's stamps, read against the wall clock after both reads), their
  stamps lie within 100 ms of each other and the yaw stamp is not the one used last: a held input never becomes a
  fresh output. A value that is not finite, or over 20 m/s^2 in size, is not written and is counted. The path has no
  other writer: `/localization/acceleration`'s lateral value stays out.
- **Odometer and trip** are the trapezoid of |v| over the databroker's stamps. A step longer than 500 ms or backwards adds
  nothing and is counted, so a gap undercounts and never invents distance. A speed sample that is not finite or over
  1000 m/s in size is refused and counted. Reverse driving adds distance. A replay of a recording adds its distance
  every time it is played: this is the simulated car's odometer. A silent speed stops no write of the odometer: the
  saved value goes on being written once a second; it does not move.
- **Only a saved value is published**, so a crash loses at most one save step and the display does not run backwards.
- **The store** is in `--state-dir`, an absolute path on the Orin's own disk (never tmpfs; `car-state-start.sh` refuses
  RAM-backed file systems and an unset directory), outside the repo and every deploy set. The directory is mode 0700,
  the files 0600, and one lock file, `lock`, admits one process. Two slots, `odo-a.json` and `odo-b.json`, each hold
  `format` (1), `seq`, `odo_mm`, `trip_mm` (integers, millimetres) and a `sha256` over the other four as compact JSON
  with sorted keys. A save goes to the older slot: temporary file, fsync, rename, directory fsync, every 50 m driven or
  every 10 s while the distance changed, and at SIGTERM. The valid slot with the higher sequence wins at a restart.
- **One slot corrupt:** it is renamed to `<slot>.bad-<sequence of the other>`, never deleted, the other is used and the
  log says so; the value may be one save step behind what was shown. **Both corrupt, or no store:** odometer, trip and
  range stay no value for the whole run and lateral acceleration goes on; the process never starts again from 0 by
  itself. After a corruption a person moves the directory aside and runs `init`.
- **A save that fails** is tried again at the next step. After three failures in a row the odometer, trip and range stop
  being written (a frozen odometer on a moving car is a wrong value); they are written again after the next save that
  succeeds.
- **The databroker lost:** every call fails, the log says so once, a fresh channel is made after each failed call, and the paths
  are written again when it answers. The address is an IPv4 loopback `HOST:PORT` only (default `127.0.0.1:55555`).

## Commands

    sdv-car-state init --state-dir D          a store at 0; refused when either slot file exists
    sdv-car-state run --state-dir D [--databroker 127.0.0.1:PORT] [--simulate range,temp]
    sdv-car-state reset-trip --state-dir D    the trip to 0 (a full tank for the range); `run` stopped, as it takes the lock

`run` prints one compact JSON line per event on stdout. The first, the start record, names what is simulated
(`"simulated":["range","temp"]`) and the store (`"store":"ok"`, `"none"` or `"bad"`); a day's record copies that line.
`car-state-start.sh` runs it under `taskset` on `SDV_CONTAINER_CPUSET` (refused as `sdv/cluster/feeder-start.sh` refuses
it) with `CARSTATE_BIN`, `CARSTATE_STATE_DIR`, and optionally `CARSTATE_DATABROKER` and `CARSTATE_SIMULATE`. It starts
after the stack and before the feeder; the order is not critical, because a missing value is only absent. It is outside
`stack.py`, so the stack's ownership table neither lists nor checks it, and the twin's allowlist holds none of these
paths, so nothing new goes to the cloud.

## The simulated values carry no mark on the databroker

Range and temperature are simulated values, written only when the start line names them. The VSS paths carry no mark;
the mark on the cluster is its permanent SIM sign (`sdv/cluster/README.md`), which covers every value it shows. The
start record names the simulated paths. `TripMeterReading` is an actuator node: it is published with `PublishValue` and no
actuation provider is registered for it.

## What this does not show

No sensed lateral acceleration, no energy model and no real temperature. The odometer is the integral of a simulated or
replayed speed, not a car's. A takeover request is not here. No timing of anything.
