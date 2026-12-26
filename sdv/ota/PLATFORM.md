# The Orin's own programs, updated by a signed release

The broker, the CAN provider, the connector, the updater and the programs around them (`sdv/vehicle`) are changed together, as one
**platform set**, under the same release statement as an application. `sdv-platform-switch`
([source](../cpp/otapi5/platform_switch.cpp)) does the change: it is no part of what it stops. It is not set up on any host, and
without its configuration it does nothing.

## Why one set, and why another program

- The programs are pinned to one another: one signal generation, one list of image IDs, one set of start lines. A broker changed alone
  would leave a combination that nobody has tested, and a way back through several of them. A set has one way back.
- The updater cannot replace itself and still see whether the new one works. The switch outlives it: the old updater is stopped
  as a part of the old set, the new one is started and checked as a part of the new one.
- The switch itself is not changed by a set. A new one is installed by hand, as the program that boots a board is.

## What is signed

A set is the deploy tree with a list, `platform.lst`: each image by its ID, then each file by its sha256, its mode and its path.
[`platform_set.py`](platform_set.py) writes and checks it. The statement is the usual one (`sdv-ota-release/1`), signed by
`sign_release.py` with the same key, ledger and gate, with these values:

| member | value |
|---|---|
| `app` | `platform` |
| `image_id` | the sha256 of `platform.lst` |
| `compat.vss_generation_digest` | the sha256 of the set's own signal generation, a file of the list |
| `companions` | none |

`ota-lite` has no use for such a statement: the image it names is in no store. The cloud gate's record names the same digest, so the gate has
to run the set, not one image.

    python3 sdv/ota/platform_set.py build DIR       # prints the statement's image_id
    python3 sdv/ota/platform_set.py check DIR

## The order

| | step | when it fails |
|---|---|---|
| 1 | the clock is checked; the signature, the key's pin, `not_after`, the app, the host, the sequence, L4T and the generation fit | refused, nothing touched |
| 2 | the set is copied into the slot that is not in use, each file held to the list, and synced | refused |
| 3 | every file of both versions is as listed, and every image of both is in the store: the way back is whole before anything stops | refused |
| 4 | the owner's mark is set and no measurement is marked; the vehicle is asked to prevent driving and says that it is parked and held | refused |
| 5 | the updater's journal says that nothing is open or due, and its lock is taken | refused |
| 6 | the journal is written; the vehicle's word is read once more | refused |
| 7 | the old version is stopped by its own command | back |
| 8 | the vehicle's word again, no older than the request | back |
| 9 | the new version is started from its slot | back |
| 10 | the check passes several times in a row, within a bound | back |
| 11 | the sequence is recorded, then the link `current` is renamed onto the new slot: **the confirmation, one rename** | back |
| 12 | the journal goes, and the car is let go | - |

**Back** stops what runs and starts the version of `current`, whatever the car does: that version ran before. It tries three times. After
the third try the programs are left as they stand, the journal stays, and the exit says so (4).

A sequence counts as spent once the set was confirmed. A set that failed may be tried again; an older statement than the confirmed one is refused.

## Loss of power, and a switch that is killed

`current` names the confirmed version at every moment, and the board's start takes that one. A new version is never started at
boot before it was confirmed, since nobody knows then whether the car is parked.

| cut at step | what the board starts | what `recover` finds |
|---|---|---|
| 1 to 5 | the old version; it never stopped | nothing. Half a copy lies in the free slot, and the next copy empties it |
| 6 to 10 | the old version | a journal of an earlier start: it is dropped, nothing is started or stopped |
| 11, before the rename | the old version | the same. The sequence is recorded, and the same statement may come again |
| 11, after the rename | the new version, which has passed its check | the journal is dropped |

When only the switch is killed and the board goes on, `recover` goes back in the same way: it stops what the journal says was started and
starts the old version. It never repeats a start of the new one. A start or a stop that the killed switch had begun may go on by itself, and the programs refuse another
beside it: `recover` asks for the stop again, a second apart, for `stop_timeout_s`. `apply` refuses while a journal is there. The programs are down from the kill until `recover` runs, so the
unit that runs `apply` runs `recover` after it, however it ended (below).

## The parked and held car

- The word is the vehicle's file `vehicle.json`, as for an application: `parked` and `drive_inhibited` both true, at most 1.5 s old, of this
  start of the board, and written after the switch asked. The speed is not read from the broker, which is one of the programs that stop.
- Step 8 asks for the word while the broker is down. **`sdv-hold` cannot give it then**: it reads the automation's engagement from the
  broker and takes its word back after a second ([H1](../cpp/hold/README.md#rules)). With it, each switch ends in the old version. That is the safe
  side, and it stays so until the word comes from an interlock that needs none of these programs. This is open.
- The driver may end the hold at any time. Before step 9 the old version comes back. After it the check decides, and the
  car may drive meanwhile without these programs, as it may when they fail.
- While the set is down, the cockpit and the cluster get no values. What they show then is their own rule for lost data.

## Setting it up

Nothing here installs it. It needs, each the owner's to make:

1. the release key's pin and its public key on the Orin;
2. a directory for the versions, of the account that runs the programs and writable by nobody else, with the first set brought in by
   `sdv-platform-switch adopt`. It takes the same statement and the same car, and starts nothing: do it with the version that runs already;
3. the start at boot pointed at `<root>/current/sdv/vehicle/vehicle.py`, and no other start of these programs. The unit is written with this
   path, the link's, by hand: `vehicle.py enable` as it is writes the slot behind the link, and the board would start that slot after the next switch too;
4. the configuration, a file of root or of that account that nobody else can write;
5. a unit of its own for `apply`: `Type=oneshot`, `KillMode=process`, so that the programs it started stay, and `ExecStopPost=sdv-platform-switch recover --config FILE`.
   Its `TimeoutStopSec` has to leave `recover` the time of three ways back: systemd's own would cut it.

With a token deployment ([`sdv/vssauth`](../vssauth/README.md)) nothing is to be done between two versions: it lies outside both, and each
version's start renews it, which writes that version's own launcher into it. Both versions have to be ones whose `renew` does so. A version
that changes the deployment's `FORMAT` refuses the old deployment, as the old version refuses a new one: such a change needs a rule
of its own, a deployment for each version, before it can be brought in this way.

The configuration has every member below and no other. `bench: true` is a member of a bench's only: it lets a stand-in's word and test statements count, and is refused beside `kind: release`.

```json
{
  "root": "/opt/sdv-platform",
  "kind": "release",
  "key_pub": "/etc/sdv-local/release.pub.pem",
  "key_pin": "sha256:0000000000000000000000000000000000000000000000000000000000000000",
  "l4t_file": "/etc/nv_tegra_release",
  "time_state": "/run/sdv-time/state",
  "vehicle_file": "/run/sdv-local/vehicle.json",
  "request_dir": "/run/sdv-local/status/v1",
  "armed_marker": "/run/sdv-local/ota-armed",
  "measurement_marker": "/run/sdv-local/measurement",
  "updater_state": "/opt/sdv-ota/state",
  "vss_generation": "sdv-out/gen/manifest.json",
  "docker": ["/usr/bin/docker"],
  "start": ["/bin/sh", "{set}/sdv/ota/platform-run.sh", "start", "{set}", "/etc/sdv-local/platform"],
  "stop": ["/bin/sh", "{set}/sdv/ota/platform-run.sh", "stop", "{set}", "/etc/sdv-local/platform"],
  "check": ["/bin/sh", "{set}/sdv/ota/platform-run.sh", "check", "{set}", "/etc/sdv-local/platform"],
  "start_timeout_s": 300,
  "stop_timeout_s": 120,
  "check_timeout_s": 30,
  "check_rounds": 5,
  "check_every_s": 5,
  "check_within_s": 180
}
```

`{set}` is the slot of the version that is meant. The times are design values for a first try, set on no board. A command that leaves a program behind must let go of
its output, or the switch waits for the end of its time. [`platform-run.sh`](platform-run.sh) starts the vehicle's programs and then the updater, stops
them the other way round, and checks both; its last word names a directory with the files `vehicle` and `updater`, the words of `vehicle.py up` and of `ota_lite.py unit start`.

    sdv-platform-switch adopt   --config FILE --set DIR
    sdv-platform-switch apply   --config FILE --set DIR
    sdv-platform-switch recover --config FILE
    sdv-platform-switch status  --config FILE

Exit: 0 done, 1 refused with nothing stopped, 2 a command line or a configuration that is none, 3 the version before runs again, 4 no version
passes or the state cannot be told. The log is `<root>/state/platform.jsonl`.

## Not built, and why

- **The way from the cloud to the Orin.** A person copies the set and its images. Whether `ota-lite` fetches it, and the switch is started
  by it, is the owner's to say.
- **What the driver is told**, and the yes that is asked for an application: `information` is signed, but nothing shows it here.
- **The unit, the root and the boot's start**, since they decide which account may change the programs.

## What this does not show

- The vehicle's real programs changed by it: the tests use made-up ones, a made-up car and a docker that knows image IDs only.
- Any protection against the account that runs the programs, or root: either can write the slots, the link and the records.
- A board that loses power: the tests kill the switch and lay the states on the disk.
- That a set which passes the check is a good one. The check sees that the parts run.
- A fault that is not the set's. The check is `vehicle.py status`: another board that is away fails it too, and the old version comes back.
