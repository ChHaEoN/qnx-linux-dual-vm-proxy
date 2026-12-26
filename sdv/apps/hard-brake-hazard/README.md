# sdv/apps/hard-brake-hazard: the slice's first app

A containerised app on the local databroker: it switches the hazard lights on when the vehicle brakes
hard and off again when the braking eases, and publishes its heartbeat.

## An example, not a vehicle function

This application is the example the update drill installs, updates and takes back. It is not part of the vehicle's default
set, and nothing starts it but a test, a replay, or an update someone asks for (`sdv/showall` asks for it when it is started). The reason is UN R48:

- 6.6.7, first part: the hazard warning signal is given by a separate manual control, or by an automated driving system.
- 6.6.7, second part: it may go on by itself only after a collision, after the emergency stop signal has ended, or to tell of an
  imminent danger that a UN Regulation defines. A hard braking alone is none of these.
- 6.23: the signal for a hard braking is the emergency stop signal. It belongs to the brake control, which knows the
  braking demand; this application sees only an acceleration.

So this application may not switch the lights on in any case it can know of, and holding them on after the stop does not
change that. It has no input for a collision or for the end of the emergency stop signal. That a program must never clear
what the driver switched on is this project's own rule, not a paragraph: on the test bench the actuator has one target
value for both, so the rule can only be kept by leaving the application out.

## What is here

| file | what it is |
|---|---|
| `hazard.py` | The pure core: the deceleration along the direction of travel, the decision with its hysteresis, the lifecycle state, the AppState record, the Monitor display. Standard library only; every design value with its reason. |
| `app.py` | The container's entry point: kuksa-client I/O around the core (two kuksa.val.v2 subscriptions, the heartbeat publication, the actuation) and the JSON-lines log. |
| `hazard_v2.py` | v2 (2.0.0): `hazard.py` edited on a copy in two whole lines, `APP_VERSION` to 2.0.0 and `DECEL_ON_MPS2` 4.0 to 3.5, so a moderate stop switches the lights on; `hazard.py` itself stays v1. No image of v2 is built here; `sdv/drill/build_drill.py` builds its release image. |
| `appstate.schema.json` | The AppState record's schema, version 1, the design's file unchanged. |
| `Dockerfile`, `requirements.lock` | The image: the pinned Python base by digest, kuksa-client and its resolution by exact version and hash. |
| `requirements.aarch64.lock` | The lock's arm64 twin, staged as the context's `requirements.lock` by `sdv/stack/stack.py`'s `build_local_arm64`; the amd64 build still uses this directory as its context. |

## Inputs and outputs

- **Reads** the signed longitudinal velocity (`Vehicle.DualVm.Motion.LongitudinalVelocity`) and the
  longitudinal acceleration (`Vehicle.Acceleration.Longitudinal`); the deceleration is minus the
  acceleration times the sign of the velocity, so braking in reverse counts and a standing vehicle
  never brakes. It decides only from two present, fresh, finite inputs. The values the databroker kept from before,
  which come first on every subscription, are logged and never used: they can be of any age. A value's age is counted from
  the databroker's stamp. The bus gives no time of its own, so values that waited in the CAN provider's queue come with new
  stamps; they show by their pace. After a break an input counts again once it has come for `PACE_S` no faster than before, once so
  many values came that they make up for the break, or, when it comes faster, after `CATCH_UP_S`, unless it comes as fast as a queue does; and after
  `DISTRUST_MAX_S` in any case. So a hard braking lights at most that much later right after a break, and one that is over by then does not light.
  Two limits follow from `DISTRUST_MAX_S`. An input that breaks off again and again, as over a loose plug, may never show its pace: a hard braking then
  lights with the first values after that time, so a pause may come on top. And a queue that comes out for longer than that is judged from then on:
  an old hard braking in the rest of it lights the lights late, until the queue shows its end, or as after any hard stop when the car stopped in it.
  The keeper of the stack ends a writer that was held for a second, so such a queue needs a stack without its keeper, or a computer that stood still as a whole. A request that stands is made again when the stream of the inputs opens again.
- **Actuates** `Vehicle.Body.Lights.Hazard.IsSignaling` through the kuksa.val.v1 target value: the
  pinned mock provider serves actuators through v1 only, and the databroker answers a v2 Actuate for
  an actuator with no v2 provider as unavailable. So the Actuate outcome it reports is ok or error,
  never unavailable. After an error it asks again at each heartbeat. It repeats "off" only until `OFF_ASKED_S` after the
  reason for the lights ended; then the lights are left to the driver's switch, and the
  app reports `degraded`. The light is one value for the app and the driver, so any "off" of the app, also the first, ends
  lights that a person has switched on meanwhile.
- **Takes a standing request back** when it can no longer tell whether the car brakes (an input older than
  `INPUTS_LOST_S`) and when it is stopped. That is so for a request held after a hard stop as well: an
  update of the app, or its stop, while the car stands there ends the lights. A value that is not finite, or a speed above
  300 km/h (`SPEED_MAX_MPS`), is no value, so an input that
  sends only such values is lost too. An "off" refused at the stop is asked for once more, `STOP_RETRY_S` later; refused
  again, or after a crash, the provider of the lights ends the request once the heartbeat has not come for 4 s
  (`SILENT_S` in [`mock.py`](../../stack/mock/mock.py)).
- **Judges a request that it finds.** At the start it reads the light's target, which a killed app leaves as it was, in whatever version
  the next one comes. Its own first two inputs decide on it, once: where the car drives and does not brake hard it asks for "off"; where the
  car still brakes hard it makes the request its own; where the car stands it does what `HBH_AFTER_STOP` says, so with `hold` the light
  stays until the car drives on. When no input tells within `INPUTS_LOST_S` it asks for "off". A light that the driver has switched on is
  no target, and is left alone. An app that is back before the provider has ended the request keeps the light on without a break. One that comes
  later finds the target still on and the light off, and asks again for a request that it keeps, so the light comes on where the car brakes hard
  or still stands after it. It tells the provider's end from the driver's switch by the time of the last heartbeat before its own: a light
  that is off sooner than `ENDED_S` after it, or that goes off before the first inputs, was switched off by the driver, and the request ends.
  The silence is counted up to the app's own first heartbeat, however late its inputs come.
  A driver who switched it off within those 4 s after a crash, with the app back later, sees it come on once more.
  Two cases leave a car that still stands dark, with no request: a clock set back between the last heartbeat and the start of the next app, since a
  silence below zero counts as none; and an app that gives one heartbeat and ends, with the next one there within 4 s of it, faster than the
  updater starts one.
- **After a hard stop**, a hard braking that brings the car to a stand or a crawl, `HBH_AFTER_STOP` decides. With `hold`,
  the default, the request stands until the car drives on
  or the driver switches the lights off; one that ended because the driver eased the brake just before the stand comes
  back. With `end` the request ends with the braking. `sdv/stack` starts its own app with `end`: a replay's window for the
  light's end closes when the vehicle moves again, and the recorded trip then only backs off more slowly than `HOLD_MPS`.
- **Publishes** the eight AppState leaves under `Vehicle.DualVm.AppState.HardBrakeHazard`, and
  nothing else.
- **Displays** the last verdict of the Monitor branch in its own log only. No decision, no AppState
  field and no lifecycle state reads the Monitor branch, its value or whether it is fresh; the
  tests drive the core with different Monitor histories and require identical effects. The display
  also has its own lock in the shell, and a heartbeat is judged at the time it fell due, so a burst of
  Monitor updates cannot hold up a heartbeat or make it read its inputs as stale.
- **Logs** every decision and actuation, every heartbeat and every display line as JSON lines with the
  host clock and the monotonic clock, in a bounded file (it and one older one, `<HBH_LOG>.1`). With
  `HBH_LOG_INPUTS=1`, which the stack sets for its replays, every input update too, and the file is not cut.
  A record that cannot be written is dropped and counted (`log-lost`): the app goes on. If its heartbeat or a
  subscription's task ever ends, the app exits 1 (`task-ended`), so its container never runs doing nothing.

## Configuration

`APP_IMAGE_ID` (required: the image ID the starter ran, `sha256:` and hex; the app refuses to start
without it), `HBH_AFTER_STOP` (`hold` or `end`, above; the app refuses to start with another value; the Dockerfile sets
`hold`, which `ota-lite` leaves as it is), `KUKSA_ADDRESS` (the databroker, loopback by default),
`HBH_LOG` (the log file),
`HBH_LOG_INPUTS` (`1`: log the inputs too; `ota-lite` does not set it). Nothing else is read. `sdv/stack/stack.py` builds the image and starts it by image ID.

## Tests

`tests/test_sdv_stack.py`: the decision at its edges in both directions of travel, at standstill and
on stale or non-finite inputs, and on a queue that comes out at once; the end of a request whose inputs are lost, that was refused or whose app is stopped; both values of `HBH_AFTER_STOP`;
the lifecycle; the leaf map against the schema and the generated
catalogue; the records against the schema; the write set; the Monitor independence, with seeded
variants that leak a verdict or its freshness and must fail it; and the shell (`app.py`, with
stand-ins for kuksa-client) under a burst of Monitor updates while an actuation holds the shared
lock.

`tests/test_sdv_hazard_v2.py`: v2's edit, its decision at the moved edge, and the PC replay
`tests/fixtures/ota5-replay/` (sigsim's seed-1 drive with its hard brake made a 3.75 m/s^2 stop),
under which v1 leaves the hazard lights off and v2 switches them on.

## What this does not demonstrate

That the lights would switch in any real vehicle, or on time: the thresholds are design values for
the sigsim trip, and nothing here measures a latency. That the Monitor branch cannot leak through
the app's permitted fields on purpose: the schema and the tests stop honest mistakes, not a
malicious app. Anything about the QNX guest.
