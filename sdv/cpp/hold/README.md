# sdv/cpp/hold: sdv-hold

Whether the car is parked, whether it is held for an update, and how a guest that sees no signal of the car gets to know both.
`sdv-hold` is a **stand-in for the vehicle's own drive interlock**: it shows the way of the word, on a PC, on a bench and with a simulator.
Its word always names its source, `stand-in`, and `ota-lite` takes that only where the manifest's `ota.vehicle` says `bench`.

    the car's adapter  -- lines ten times a second -->   sdv-hold vehicle  -- park and brake -->  databroker
                       <-- hold or not, what to tell --       |      ^
                                                              |      +-- the engagement (sdv/cpp/drivestate)
                          ota-lite of this host  <-- vehicle.json, drive-request.json
                                                              |
                                              UDP, each datagram with a code under the vehicle's key
                                                              |
                          ota-lite of the guest  <-- vehicle.json, drive-request.json -- sdv-hold guest

| file | what it is |
|---|---|
| `hold_core.hpp`, `.cpp` | the rules H1 to H8; each call is given the time |
| `hold_link.hpp`, `.cpp` | the datagrams, the code, the key file, the two files of `ota-lite` |
| `sdv_hold.cpp` | the program |
| `hold_vectors.cpp` | the tests' driver of the rules, never deployed |

The cars: [`sdv/sim/hold_car.py`](../../sim/hold_car.py) is a made-up one, [`sdv/carla10/hold10.py`](../../carla10/hold10.py) the ego of CARLA 1.0.

## Rules

- **H1. Parked** is four things at once: the speed is 0, the park lock is on, the parking brake is on, the automation is not engaged; each at most
  1 s old, in every line of the car and every reading, for 10 s. A value that is missing is not a yes. One line that says otherwise begins the 10 s again.
- **H2. Parked is not held.** `drive_inhibited` is true only while an update asks, the car is parked, and the car itself says that it is held:
  its brake reads on and it refuses the driver's release. No state gives it by itself.
- **H3. The hold begins** only for a car that is parked and whose driver's two controls are read. Once it has begun it stays asked for while the
  request stands, also when a value of the car fails: the word is then taken back.
- **H4. The hold ends** with the request, with a request that is not renewed for 15 s, after two hours, by the driver's act (H5), when the driver's
  controls are not read for 3 s, or with either program: a driver who cannot end a hold is not held.
  Its end releases nothing: the parking brake stays on until the driver releases it.
- **H5. The driver's act** is the foot brake pressed **and** the brake's release switch held, both, for 3 s. Each line of the car must say both, no
  two of them more than 0.5 s apart, and the switch must have been open since the hold began, for 200 ms and three lines: a contact that bounces is no hand that let go.
- **H6. After the act** the word says neither parked nor held until this request has ended, wherever the car stands. No new hold begins within 60 s of
  the act (a design value), and none before the car was parked by H1 for 10 s that begin when both controls were let go.
- **H7. No word outlives the hold.** An updater takes "parked, cannot be driven" for at most 1.5 s (`WORD_MAX_AGE_S`), counted from before the car's
  side wrote it. The car keeps its hold for that long and 0.5 s more after the last line of `sdv-hold` (`HOLD_KEPT_S`, 2 s). The 0.5 s cover the
  time between two lines: 0.1 s, or 0.3 s beside a databroker that does not answer. Both numbers are in `sdv/ota/ota_update.py`; the C++ has
  the same two, and a test compares them. Where the hold ends by itself or by the act, the word goes 2 s earlier: 1 s after both controls were
  pressed, and 2 s before a request runs out.
- **H8. A word belongs to one start.** It carries the kernel's id of this start and the time by the monotonic clock, so neither a file that was
  left behind nor a wall clock that was set back makes an old word count. Each program takes an earlier file away when it starts, and the guest's
  side takes its own word back after 1 s without an answer.

## Where the park lock and the parking brake come from

`sdv-hold vehicle` writes both into the databroker, and `Vehicle.DualVm.ParkState.Source` = `simulated` before them. A databroker that does not take
that word gets neither value. The databroker gives each write the time it arrived, so a line of the car is written once, and not at all when it is over
1 s old: both grow old when the car's source stops.

| car | parking brake | park lock |
|---|---|---|
| CARLA 1.0 (`hold10.py`) | `hand_brake` of the vehicle's control, as the server gives it back | **derived**: CARLA has none. On once the hand brake reads on and the speed reads 0 in every snapshot for 2 s (a design value). It says nothing that the brake and the speed do not |
| made up (`hold_car.py`) | the program's own | the word `park` of its controls |

## The driver's act, and who can send it

One line is no act. Neither is a press under 3 s, two short presses, one control alone, a lost line, silence, a switch that is stuck, or the end
of a program. The two controls come from one place, a line of their own on the pipe between the adapter and `sdv-hold`. No option, file, databroker
path or datagram names them: a datagram with one member more than the form is refused even when its code is right. So the cloud and the guest can
ask for a hold and end their own request. They cannot act for the driver.

The guest is told that a word has ended in the tick in which it ends, and five ticks over, since a datagram may be lost. `ota-lite`'s part is in
[`sdv/ota`](../../ota/README.md#a-car-that-drives-off).

What the driver reads, on the adapter's own output: that an update runs and the car is held, with the act in words; the seconds that are left while
both controls are pressed; that the hold is ended and the car can be driven.

## The way to the guest

The guest asks twice a second, with whether its updater wants the hold. The vehicle answers each ask. Both are JSON behind an HMAC-SHA256 under one key.

- An answer counts only for the guest's last ask, by that ask's random number, and is as old as the ask: a held-back answer is no news.
- An ask counts only with the number of the vehicle's last answer, once, and within 2 s of it. A recorded ask holds no car. One that was held
  back on the way starts nothing after those 2 s; a younger one can start a hold, which ends 15 s later when no other ask follows.
- The word is as old as the oldest value under it.
- Each side takes 16 datagrams at a pass, wrong ones too. A flood that nobody signed cannot keep the car's lines back. It can push the asks out: then the
  word is missing and the update is refused, and the hold ends as after any 15 s without an ask.

**One key for a vehicle**, 32 random bytes, made by `guest_push.py install --hold` when the guest is installed and kept in one file of the
owner's (mode 0600), which the vehicle's side reads with `--key`. The program refuses a key file that other accounts can read. The key is never printed.

## Run

    python3 sdv/sim/hold_car.py sdv-hold vehicle --listen 203.0.113.10:7195 --peer 203.0.113.20 --key vehicle.key
    python3 sdv/ota/guest/guest_push.py install ... --hold sdv-hold --hold-key vehicle.key --hold-vehicle 203.0.113.10:7195

In the guest the updater's start script keeps `sdv-hold guest` running. An `ota-lite` on the car's own host needs no datagram: `--file` and `--requests` name its two files.

## What the deployed files of the Orin need

An Orin that was set up before this program needs four things, or its updates are refused:

- the updater's manifest, section `ota`: `"parked": "held"` and `"vehicle": {"file": "<the word's file>", "drive_inhibited": true}`. A manifest
  without the two is refused, unless it says `"bench": true`. Beside `sdv-hold` it is a bench's: `"bench": true` inside `vehicle`, since the word
  is a stand-in's;
- `sdv-hold vehicle` with `--file` set to that same file and `--requests` to the updater's status directory, both of one start of the Orin;
- the part `drive_state` of [`sdv/vehicle`](../../vehicle/README.md)'s configuration: without a known engagement no car is parked;
- the databroker with this tree's `sdv/vss/drive-state.json`, which has `ParkState.Source`. With tokens, `ota-lite` and `hold` each need a new one.

## Tests

`tests/test_sdv_hold.py`: the rules at given times, the codes against Python's own, forged and repeated datagrams, and both programs with a made-up car,
a databroker of the tests and the updater's own reading of the word; either side is killed there, answers are lost, and a flood runs.
`tests/test_sdv_hold_update.py`: the updater's own loop beside both programs, with a driver who drives off, and
an Orin's updater beside `sdv-hold --file`. `tests/test_sdv_ota_parked.py`: a car that drives
off at each step of an update.

## What this does not show

- A vehicle's interlock. The held brake is the adapter's refusal, and nothing here judges whether a car can be moved: one that is loaded onto a truck with both
  held reads as parked.
- An update of a vehicle. A vehicle's manifest, for the Orin and for the guest, has to ask for the word `cannot be driven` (`ota.vehicle.drive_inhibited`), and
  this program's word counts only where the manifest says `bench`.
- That every simulated park lock has the mark. `ota-lite` and the Pi 5's push refuse a marked one outside a bench; the ROS feeder's, from a planning simulator, has none and counts.
- That the car's line is true. With CARLA the four values of `held` rest on three: the park lock follows from the brake and the speed.
- A run with a CARLA server, on a board or in a guest, and any timing.
- A driver's display: neither the cluster nor the cockpit draws what the driver reads here.
