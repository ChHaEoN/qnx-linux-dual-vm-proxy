# sdv/ota: the updater ota-lite

ota-lite is the updater: the only holder of Docker control on a
host, run as a transient systemd unit. It acts on app-class entries of the host's manifest only
and never on a platform image, its own unit, the guest's image or the manifest. A spool record from the connector
asks for an image and/or a scenario; the updater decides, acts, and writes one status record back.

## Commands

    ota_lite.py check --manifest M --host-role R --arch A
    ota_lite.py run --manifest M --host-role R --arch A --state DIR [--once] [--cpuset LIST] [--after-start CMD]
                    [--registry-file F] [--spool-dir D] [--status-dir D] [--runtime-dir D] [--docker-config D]
                    [--marker P] [--lock P] [--home D] [--docker PREFIX] [--kuksa HOST:PORT]
                    [--armed-marker P] [--measurement-marker P] [--time-state F] [--l4t-file F] [--vss-gen F]
                    [--feed-peer ADDR]
                    [--openssl EXE] [--ip EXE] [--sys-net DIR] [--vss-auth DIR]
    ota_lite.py reconcile (run's arguments, without --once) [--wait-databroker S] [--valid-until T] [--check]
    ota_lite.py teardown [--place NAME | --all] [--docker PREFIX] [--status-dir D]
    ota_lite.py reprocess --state DIR
    ota_lite.py unit start (run's arguments) [--cpus LIST] [--python P] | unit stop | unit status
    sw_ident.py --config FILE --release-key KEY.pub.pem --pin sha256:<64 hex> [--json]

- `check` loads the manifest for `--host-role` and `--arch` and says ok, or why not.
- `run` reconciles (below), then polls the spool every second and acts on each new record; `--once` reads it once,
  acts, and exits.
- `reconcile` brings the journal back in line with Docker and exits: 0 when nothing was needed or an image was
  started, 1 otherwise, as the Power loss section's outcome table lists. The boot unit runs it. `--check` only checks the arguments as reconcile reads them, with no
  Docker call, and exits 0 or 2; the installer runs it.
- `teardown` (with an application in a place of its own it asks for `--place NAME`, that application's container, or `--all`)
  stops and removes every container labelled `sdv.ota.app`, prints how many, and exits 0 only when none
  is left.
- `reprocess` clears the processed mark, so the spool's record is processed again.
- `unit start` makes the four directories of the table below with the owners and modes given there, refuses when a
  unit `ota-lite` is active, and runs
  `sudo -n systemd-run --unit=ota-lite --property=Type=exec --property=NoNewPrivileges=yes
  --property=Restart=on-failure --property=RestartSec=5 "--property=RestartPreventExitStatus=2 3"
  [--property=AllowedCPUs=<cpus>] --collect <python> -B <ota_lite.py> run ...`. `--cpus` is required on `orin`.
- `unit stop` stops the unit and reads it back inactive.
- `unit status` prints the unit's state.
- `sw_ident.py` reads out which software the boards run ([software identification](#software-identification)).

`--vss-auth DIR` (by default `SDV_VSS_AUTH`, else none) is for a databroker that checks tokens: it names the deployment
that [sdv/vssauth](../vssauth/README.md) makes. The app then starts with its own token, and ota-lite reads with its own.

## Files

Every path is an argument; the defaults are these.

| what | path | rule |
|---|---|---|
| spool | `/run/sdv-local/spool/v1/desired.json` | read only here; owner the login, directory 0700 |
| status | `/run/sdv-local/status/v1/status.json` | written only here; root, directory 0755, file 0644 |
| runtime | `/run/sdv-local/ota/` | root, 0700 |
| credentials | `/run/sdv-local/ota/docker/` | the `DOCKER_CONFIG` of every pull; root, 0700 |
| scenario hand-off | `/run/sdv-local/ota/scenario.json` | nothing in the updater reads it |
| twin-control marker | `/run/sdv-local/twin-control` | its existence is the mode |
| scenario lock | `/run/lock/sdv-scenario.lock` | made by the stack's start on `vcan0`, never by the updater; missing, it refuses every scenario request (step 8) and, with an `ota` section, every switch (may-run). So after a boot a request that comes before the stack's first start is refused, and it is spent: it has to be sent again |
| state | the directory `--state` | never `/var/lib`, never in the repo, must exist |
| manifest | `--manifest` | outside the repo |
| registry file | `--registry-file` | outside the repo, mode 0600, root-only on a pulling host; read by `run` only |
| ota-armed marker | `/run/sdv-local/ota-armed` | the owner's, per day; its existence lets a switch run (`ota` manifests only) |
| measurement marker | `/run/sdv-local/measurement` | present while a measurement session runs; refuses every switch (`ota` manifests only) |
| time state | `/run/sdv-time/state` | the time gate's word (`sdv/timesync`); a statement is judged only while it reads `network` |
| L4T release | `/etc/nv_tegra_release` | read for a statement's `compat.l4t` |
| update for the user | `/run/sdv-local/status/v1/update.json` | written only here, with `ota.information`; 0644 |
| the user's answer | `/run/sdv-local/spool/v1/update-answer.json` | read only here; written by `sdv-cockpit-push` |
| drive request | `/run/sdv-local/status/v1/drive-request.json` | there while an update asks the vehicle to prevent driving |
| the vehicle's state | `ota.vehicle.file` | read only here; written by the vehicle side, on a bench by `vehicle_standin.py` |
| VSS generation | `--vss-gen` | the stack's generation manifest; no default, and a statement is refused without it |

- The state directory also holds `journal.json`, `record.json` while a record is in hand and, once a statement was
  verified, `release.json` (below) and `identity.json`, and `update.json` and `update-ask` (the last question's number) with `ota.information`.

- The spool: the connector writes it; `sdv/connector/spool.py` is its definition.
- The status: exactly `image_id`, `scenario`, `result` in that order, compact ASCII, at most 256 bytes, written
  through `.status.json.tmp` and a rename. It never carries a cause. None exists before the first record is
  processed. Its `image_id` is read from Docker: the `sdv.ota.image` label of the `sdv-ota-app` that runs, or null
  when none runs. The state is never asked, so a crash between a start and the state's write leaves no false status.
- The credentials directory: no login is made by the updater; whatever put credentials there is outside it.
- The state directory holds `state.json`, `processed` and `ota-lite.jsonl`.
- The manifest's schema is `sdv/ota/manifest.schema.json`. A
  `local-build` pull carries `store_id`, and an `ecr` ref reads `<registry>/sdv-twin/<name>@sha256:...`.
- The registry file is the one `twinctl ecr-config` writes. Its `registry` key is the one place the registry host
  stands on a pulling host. `unit start` runs as the login and never opens it: it refuses a missing file, a
  path inside the repo, a symbolic link, anything but a regular file and a group or other bit, as far as the login
  can look the path up. `run` reads it as root in the unit and refuses before anything starts. So a file the login
  cannot look up is checked only as the unit starts: `unit start` can read the unit back as active before that
  refusal ends it, and `unit status` then says it is not.
- The scenario lock's default is the one file of the host that `stack.py` makes and every bridge it starts holds while it is
  connected, so the lock rule applies without `--lock`. On the Pi 4's guest `guest/tmpfiles.conf` makes it.

## One record

The updater decides in this order, and the first refusal wins:

1. at most 256 bytes;
2. UTF-8 JSON, one object, no duplicate key;
3. the form of `spool.py`;
4. the `image_id` is a container entry of the manifest;
5. the entry is of class `app`;
6. the scenario is defined;
7. the pair is in the `allowed_scenarios` of the new image, or of the image Docker runs;
8. a scenario only with the twin-control marker, and then a free scenario lock.

Then the hour's bound (below) and, with `--vss-auth`, the tokens of ota-lite, of the image's app and of the rollback
target's, which must last past `TOKEN_MARGIN_S` (step `tokens`). Then the act: get the image (`ecr` pull, `tar` load, or `local-build`); prove its
config digest from a `docker save` stream before the running container is touched; `docker stop -t 10` and remove
the old container; start the new one; run `--after-start` with the container's name appended; check its health; roll
back if the check fails.

- A container or an image is absent only when Docker says so ("No such container", "No such image"). An inspect that
  fails otherwise, or does not end, is not known: the record is refused at `docker` (at `stop` once the image is
  proved) with nothing touched. After a failed start the rollback target stays recorded and `run` reconciles at its next
  poll. A status whose `image_id` cannot be read, or that cannot be written, waits: `run` tries at each poll.
- An old container that is still there after the stop and the removal refuses the record at `stop`, and nothing
  is started. If the stop worked and only the removal failed, the old container is left stopped, and the status
  says that none runs.
- A record for the current image that Docker runs is applied with no restart. If Docker runs a container the
  state does not record as current, for example after a crash between a start and the state's write, the
  container is replaced: the requested image is started and checked.
- A scenario's hand-off is written to `.scenario.json.tmp` before anything is touched. If it cannot be written, the
  record is refused at `handoff`. It is renamed into place only when the rest of the record is applied, and a
  rollback or a refusal removes it. If that rename fails after an image passed, the record is still `applied`: the
  status keeps the old scenario and the log says why. This is the one case where `applied` covers less than the
  record asked for.

A record equal in bytes to the last processed one is not processed again.

A new record waits, with nothing touched, while a `reconcile` runs beside `run` (a switch holds `reconcile.lock`, so a
reconcile beside a switch ends `busy`), and while the state directory cannot be written.

**Stopped in a record.** `record.json` is written before the mark and removed once the record is answered and its
hand-over to the Pi 5 has ended. When ota-lite is stopped in between, `run`'s start finishes it: a switch that had begun is
finished by reconcile and gets its result; any other record is `applied` when what it asked for stands, else refused at `cut`
and not made again (`reprocess` does that). Then it makes the hand-over the record is due, if none had begun.

**A full state directory.** Before the running app is stopped, a state file that cannot be written, or a disk with less than
64 MiB free (a design value), refuses the record at `state`, with nothing touched; make room, then `reprocess`. After the stop a failed
write stops nothing: the new app or the old one is started all the same, the writes are kept in order and made again at each
poll, and no new record is taken until they are on disk. The log then holds one `state-error` line with the file and the cause,
and the lines it could not write in between. When `docker run` itself failed for the old app too, `run` tries again
every 10 minutes, within the hour's bound. The unit comes back by itself after a failure (`Restart=on-failure`), but not after
exit 2 (a refusal of its arguments) or exit 3 (below). A `reconcile` by itself whose writes failed ends 1 and says so; the next
start does it again.

**A state file of another form.** When `state.json`, `release.json` or `journal.json` is not ota-lite's (a file edited by hand, or a
damaged disk), ota-lite guesses nothing: it logs one `state-fault` line with the file and what to do, ends with exit 3 and is not
started again by itself. The container is left as it is. A person looks at the file, puts it right from a copy or moves it away, then
runs `unit start`. Without `journal.json` a reconcile does nothing; without `state.json` the board has no rollback target until the
next switch; without `release.json` it forgets the installed and spent sequences, and an older statement is taken again, so put that
file right rather than away.

## The release checks

They apply only when the manifest has an `ota` section; without one, every
rule above holds unchanged, and an image the manifest lacks is refused at step 4.

    "ota": { "statements": { "via": "ecr" } | { "via": "dir", "path": "<path>" },
             "release_key": { "pub": "<path>", "pin": "sha256:<64 hex>" },
             "test_key":    { "pub": "<path>", "pin": "sha256:<64 hex>" },
             "listed": "signed" | "as-listed",
             "information": "shown" | "confirm",
             "vehicle": { "file": "<path>", "energy_min_pct": <1..100>, "drive_inhibited": true },
             "parked": "held" | "secured" | "standstill" | "speed" }

On a host of a vehicle `parked` is `held` (below). `listed`, `information` and `vehicle` are optional ([below](#the-user-and-the-vehicle)). At least one key is required. The loader refuses one pin or one public key file for both keys. A pin is
`release.key_pin`'s value (`sign_release.py pin`).

Admission: an image is app-class when the manifest lists it, or when its statement verifies under the
pinned key. **A listed app image needs its statement too** when `listed` is `signed`; without `listed` that is so once a
`release_key` is pinned or `information` is asked, and with a test key alone the list admits it. The statement must
then name the entry's app, version, scenarios and digest, and the image still comes from where the entry says. An image that runs
already, and one that is only started again (a rollback, a reconcile), needs none. For an image the manifest lacks, at step 4, first refusal wins:

1. `statement`:
   - The statement is fetched. With the `ecr` source the statement is the next one: `sdv-twin/releases:rel-NNNN` (a
     test-statement day's `test-NNNN`), NNNN the spent sequence of the manifest's kind + 1, in at least four digits. A
     rollback is such a statement naming the older image. The kind is release when the `ota` section pins
     `release_key`, else test (a test-statement day's manifest pins only the test key); a manifest that pins both looks up
     release only, and that day's test statements come by the `dir` source. ota-lite runs
     `docker pull <registry>/sdv-twin/releases:<that tag>` with the credentials directory, then reads
     `statement.json` and `statement.sig` from the image's layers in its save stream. A statement that verifies, fits
     its tag and names another image is of a release this board was not given (it was off, or was sent straight to a later
     one): the next tag is tried, at most 16 statements in one poll (a design value). An
     absent tag, a network failure and a credential failure are one refusal, and the way on is to push the tag,
     then send a record whose bytes differ, or `reprocess`. With `dir`, it reads `<path>/<64 hex>.json` and `.sig`,
     never through a link.
   - `release.openssl_problem()` runs, then `release.verify`. `now` is timezone-aware and the state directory is
     its workdir. A statement that says `test: true` is verified under the test key's pin with
     `allow_test=True`; any other statement is verified under the release key's pin with `allow_test=False`. A
     statement whose key is not pinned is refused.
   - With `ecr`, the statement must be of its tag's kind (no `test: true` under `rel-`, no release under `test-`)
     and carry its tag's sequence: either mismatch is a misplaced push.
   - The statement must name exactly the record's `image_id`, and an `app` that the manifest lists as an
     app-class entry. A statement brings a new image of a listed app, never a new app.
   - With `ecr`, a record naming the image of the kind's installed sequence (the desired state sent again) needs no
     lookup: the entry `release.json` admitted is used, since its statement was verified when it was installed.
2. `compat`:
   - `host_role` and `arch` are the manifest's.
   - `compat.l4t` is `R<release>.<revision>` of `--l4t-file`.
   - `compat.vss_generation_digest` is the sha256 of `--vss-gen`.
   - `compat.ota_lite_min` is at most `OTA_LITE_VERSION` (1.3.1).
3. `anti-rollback`: a statement is held to its own kind's installed sequence, release or test, since the signer
   keeps one ledger per key and kind. A `sequence` below that one is refused, and so is that sequence for another
   image. A test statement is refused while a release is installed and the manifest pins the release key. So a
   release-day manifest pins no `test_key`, and a test-statement day's pins only the test key; a release is never refused
   by a test statement's sequence. A rollback is a fresh statement: a higher sequence that names the older image,
   signed as the ledger's highest + 1 and pushed under its own tag. The sequence is the kind's, not the app's: going back
   from the overspeed app to a hazard image that comes by statement needs a newer statement too.

The image is then pulled from `<registry>/sdv-twin/<app>@<manifest_digest>` and proved like any `ecr` image. Every
refusal above comes before any pull of the app. A pulled statement image stays in the store: nothing here removes
it. The installed sequence of the statement's kind rises only when the image passed its check, at its switch or
when reconcile starts it after a cut. A verified statement the board acted on spends its sequence:
refused at `compat` or `anti-rollback`, or its image started, at its switch or when reconcile starts it after a
cut, whether it passed or was rolled back after its check. A statement that fails to verify or is absent spends nothing.
Statements stepped over are spent together with the one found; a lookup that finds none spends nothing, so a record that arrives
before its statement, or names an image that has none, takes no other's. After 16 statements the lookup goes on at the next poll, also
after a restart (`record.json` holds its place); a new record takes its place. A statement that fails only on `not_after` (its signature, key, kind, sequence, image
and app all good) spends its sequence, so the `ecr` lookup moves to the next tag, and its image is never applied.
The spent sequence moves only the `ecr` lookup: with `dir` a statement is found by its image, and
anti-rollback alone (the installed sequence) decides.
`release.json` (version 3) keeps for
each kind the installed sequence and its image, and apart from it the spent sequence, plus each statement-admitted
image the state still names and each kind's installed image, with its sequence and kind, so a rollback, a
reconcile or a record naming the installed image can start it without its statement. A version 2 file, from
before the lookup by sequence, reads as spent = installed.
A board whose state is new looks up `rel-0001` (`test-0001`) and steps on from there. The repository keeps every release
statement; of the test statements only the newest 10, so a board further behind than that on a test-statement day takes its
statement by the `dir` source once.

The may-run gate. In an `ota` manifest, every switch passes these checks, after steps 6 to 8 and before the hour's
bound. A manifest image passes them too. Each refusal is at step `may-run`:

- the ota-armed marker exists;
- the vehicle is parked. **On the host roles `orin` and `pi4-linux` the rule is `held`**, and the loader refuses a manifest with any other
  unless it says that it is a bench's. It refuses one without `ota.vehicle.drive_inhibited` in the same way: nothing would keep the car from
  driving during an update. A speed counts only when `Vehicle.Speed` reads 0 through the health check's source and was written at most one second
  ago. A value that cannot be read, is older, or carries no time is not parked, so a 0 left behind by a provider that
  ended opens nothing. The Pi 5 push's binary holds the same bound. The `ota` section's `parked` names the rule, also for
  the push that `ota-lite` starts. A push by hand (`sdv-ota-pi5 push`) reads no manifest: it asks for the speed alone unless
  its `--parked` names the rule:

  | `parked` | what must read 0, or on | for how long |
  |---|---|---|
  | `held` (a vehicle's) | the speed 0, the park lock on (`Transmission.IsParkLockEngaged`), the parking brake on (`ParkingBrake.IsEngaged`), and `DriveState.Engagement` 0 (disengaged) | 10 s, a reading a second |
  | `speed` (a bench's default) | the speed | one reading |
  | `standstill` | the speed and the gear (`CurrentGear` 0: neutral or park) | 10 s, a reading a second |
  | `secured` | as `standstill`, and `DriveState.Engagement` (disengaged) | 10 s |

  A car that waits in a queue has a speed of 0 as well, and one that the automated driving holds may move off by itself.
  Neutral is not park: `CurrentGear` reads 0 for both, so `held` reads the park lock's own leaf. A selector that reports nothing is not park.
  With `held` and `secured` the producer of the drive state (`sdv/cpp/drivestate`) and Autoware's heartbeat must be there: an engagement
  that is not known is not disengaged. The rule says how the car stands and does not hold it while
  the update runs: `ota.vehicle.drive_inhibited` asks the vehicle for that ([below](#the-user-and-the-vehicle)), and a vehicle's manifest
  needs both. That word is read before the running app is stopped, right after the stop, and before a new version
  starts, also after a cut. A version that ran here before starts again without it. A look at the car while an offer waits takes one reading; the 10 s belong to the update. On a host that says
  `serves_no_speed` only `speed` is taken. A databroker that checks tokens must give `ota-lite` each leaf of the rule (`sdv/vssauth`): a
  deployment issued earlier needs a new token before such a rule is set, else nothing reads as parked;
- the park lock and the parking brake do not count while `Vehicle.DualVm.ParkState.Source` reads `simulated`, unless the manifest says
  `bench`. The mark counts until it is known to be over 3 s old (a design value), longer than the 1 s that the two values count; with no time, or one
  ahead of this clock, it counts. The databroker gives back the time at which each write arrived, not the writer's, so the mark, written first, always
  reads as older than the values beside it, and the times are not compared. A mark that nobody wrote refuses nothing, and one that cannot be read
  counts as `simulated`;
- the scenario lock is free (taken, and held through the act);
- no measurement marker exists (a dangling link counts).

The first two and the last are read again once the image is pulled and proved, right before the running app is stopped,
since a pull can take minutes. A refusal there stops nothing.

### A car that drives off

With `held` the car is read once more right before the stop and once right after it, and with `drive_inhibited` the vehicle's word too. The guest has that word alone.
A car that still stands but is no longer held counts as one that has driven off.

| the car drives off | what happens |
|---|---|
| before the pull, or while an offer waits | refused at `may-run`, the old version runs on |
| while the image is fetched and proved | the same, by the second gate |
| between that gate and the stop | the same: nothing is stopped |
| while the old version stops | the new one is not started. **The version that ran is started again, also while the car drives**; `rolled-back`, and the statement's sequence is not spent, so a new record brings it again |
| while the new version starts and is checked | nothing more is stopped. Passed, it stays: `applied` |
| and the new version fails its check | the failed container is removed, and the version that ran is started again at once, also while the car drives |
| while `ota-lite` itself is cut after the stop | the version that ran is started again, also while the car drives; the new one is not |

The version that is started again is the application that the driver had before. It is no change of the vehicle, so it may start while driving, as an
application that ended may (`held` is asked before any **other** version starts). The driver may end the hold of the car at any moment by an act of their own
([`sdv/cpp/hold`](../cpp/hold/README.md#the-drivers-act-and-who-can-send-it)); for `ota-lite` that is a car that has driven off.

The gate needs a provider that writes the speed now. **On a board whose replay has ended, updates refuse**: every switch under an
`ota` manifest and both pushes to the Pi 5, the Python one and the C++ one, end at `may-run` with `the vehicle is not
parked`. So play a standstill first and ask while it plays: a record that was refused by
`reprocess`, the Pi 5's payload by another push. `parked_log` in `sdv/drill/overspeed.py` makes such a log from a recording that
opens at rest. A player that starts anew leaves the speed without a fresh value for a moment, and a gate asked then refuses too.

The clock. A statement's `not_after` is judged only on a clock that the time gate set in this boot: before a
statement is fetched, the time state (`--time-state`) must read `network` (on the Pi 4's guest `orin`), else the record is refused at `may-run`, with
nothing pulled and nothing spent. The rule per host:

- the Orin: `network` alone is taken. On any other word (`own`, `own-step`, or one added later) or with no file (`sdv/timesync` not
  installed) no statement is. The way on: get the state to `network` (`sdv/timesync/README.md`; a reboot with the Wi-Fi up
  does it), then `reprocess`;
- the Pi 4's Linux guest: its follower gate writes `orin` or `none`, and `orin` is taken. The guest cannot know whether the
  Orin's own clock was checked: an Orin whose state is not `network` serves its time all the same, and the guest then reads `orin`
  on a clock nobody checked. So before a statement is given to the guest, read the Orin's state: it must be `network`.
  A guest whose manifest has no `ota` section (an unsigned push, [below](#the-raspberry-pi-4s-linux-guest)) does not read the file;
- the drill: `drill.py manifest` writes `bench` and no `ota` section, so it does not read the file, on a PC or a board;
- a PC run with an `ota` manifest: no gate runs there. Give `--time-state` a file of your own holding `network`, once you
  have checked the PC's clock;
- the Pi 5's push by hand (`ota_pi5.py push`, `sdv-ota-pi5 push`): the same gate with its own `--time-state`, `network` alone.
  Under ota-lite's hook the statement has passed ota-lite's gate and the push does not read the file again.

A manifest image, the installed image named again and `reconcile` judge no `not_after` and do not read the file.

On the host roles `orin` and `pi4-linux`, a manifest without an `ota` section is refused unless it says `"bench": true`: nothing
there asks whether the vehicle is parked. The drill's manifests and an unsigned push say it. No program can tell a bench from a vehicle, so
whoever writes the manifest answers for that word. Then only one thing is asked: a switch is refused at `may-run` while the databroker does not answer or
holds no `Vehicle.Speed` yet (one probe): the new image would fail its check, and so would the one rolled back to.

A record for the image that already runs needs no gate. A record refused at `may-run` is not retried when the
condition clears: run `reprocess` on the car. Selecting the same image again from the twin sends nothing new.

### The user and the vehicle

UN R156 asks that the user can be told about an update before it is made, with five items (7.2.2.2), and how it ended
(7.2.2.4); that there is enough energy (7.2.2.1.2); and that the vehicle cannot be driven where that would not be safe (7.2.2.3).
The paragraph numbers here are those of the 01 series of amendments.
It asks for no consent: its interpretation document leaves the user the decision, or a one-time authorisation. So the wait
for a yes is a setting. All three sections are off when absent, and `ota_update.py` holds the files' forms.

**`information`.** The statement carries a signed `information` (below). A new record's statement is verified with nothing taken, pulled
of the app or spent, and `update.json` in the status directory offers it:

| `state` | meaning |
|---|---|
| `offered` | the user reads it; the running version goes on |
| `waiting` | the user agreed, and the vehicle does not meet the may-run gate yet |
| `running` | the update is being made |
| `applied`, `rolled-back`, `refused` | how it ended; `step` names where a refusal came from |
| `failed` | no version runs: the way back failed too (`step` `rollback`), or a cut switch could not be repaired (`repair`) |

The cockpit app shows it ([sdv/aaos](../aaos/README.md)), and `sdv-cockpit-push` brings the answer back as `update-answer.json` in the
spool directory: `{"statement", "ask", "answer"}`. It counts only when it repeats the digest and the `ask` number of this
offer. An answer file that was there before the question answers nothing. With `shown` the answer `shown` or `yes` is enough: the text was on
the screen. With `confirm` it takes the `yes`. A `no`
refuses the record at `consent`, spends nothing and is not asked again until another record comes. A `yes` waits 10 minutes (a
design value) for the vehicle to be parked; then the user is asked again. The record then goes the whole way above from its
start, and a statement that is not the one the user saw is refused at `consent`. A statement without `information` is refused at
`information`. The last update's record outlives a reboot, so the changes can still be read after it.

An answer is a decision and no authority: whoever can write the spool can answer "yes" for the user, the connector and so the
backend's side included, and the signature and the gate decide as before. A `yes` cannot be taken back while it is valid: until then no other answer
is read. While an offer is open, `sdv-cockpit-push` asks the app for the answer every 2 s, with a nonce in each call that the app repeats.
Each answer is logged with its time (`answer` in ota-lite.jsonl), and the last one to the question that stands is in `update.json` as `said`, from where
`vehicle.py status` tells it. That time is the answer's arrival on the Orin, not the tap, and the ten minutes of a `yes` begin then. The way to the app is adb without a key that the board knows, so the
answer is not authenticated. It decides only about an update that the signature and the gate have admitted.
The image named again after it was installed, and the start of a version after an exit, are no update: nobody is asked.

**`vehicle`.** The vehicle side writes the file: `{"time", "mono", "boot", "energy_pct", "parked", "drive_inhibited", "source"}`, at least every 5 s; `parked` is asked where the host has no speed of its own.
`parked` and `drive_inhibited` count for 1.5 s only, so they are written twice a second. They need `mono`, the time by the monotonic clock, and `boot`, the
kernel's id of this start, so that no word of an earlier start counts. ota-lite reads it
with the parked check, before the act and again before the stop. A file that is missing, older than 5 s, from the future or of another
form refuses, and so does a value that is asked and not there: unknown is never enough. The limit `energy_min_pct` is a constant: nothing here works out what
an update and its recovery need. [`sdv-hold`](../cpp/hold/README.md) writes the file as a stand-in, without an energy: no board has
a source of its own, so no vehicle's manifest should ask for the Orin's yet, and `updater-start` says in the log whether the energy is asked.

With `drive_inhibited`, once every other condition holds, ota-lite writes `drive-request.json` into the status directory and gives
the vehicle 10 s to answer `true`. The request has an end in every case:

- ota-lite renews its `time` every 2 s while it is meant, and removes it when the switch is settled. One live ota-lite holds a request
  for two hours at most (a design value). Past that it ends, even while a switch is still open.
- The vehicle's side drops a request that is over 15 s old, so one that a dead updater left asks nothing. `drive_requested` in
  `ota_update.py` is that rule, for whoever writes the vehicle's side.
- **The vehicle's side may act on a request only while the vehicle is parked.** A repair asks at each start and at each later try, also in
  a vehicle that is driven or stands in traffic.
- A start after a cut asks again only for the time in which it stops and starts containers. A repair that has to wait (`measurement`,
  `deferred`), that starts a version that ran before with no databroker, or that is out of time (`expired`) asks nothing.
- **After a repair that failed the request is gone, and the vehicle can be driven without the application**; `update.json` says
  `failed`. A vehicle held still with no bound would be a hazard of its own. For an application that the vehicle must not be
  driven without, the vehicle's side has to decide by the application's own state.

**An ota-lite that was held up.** One that is suspended, or whose request cannot be written, renews nothing, and the vehicle lets go once
the request is too old. Right before `docker stop` ota-lite looks whether the request was renewed without such a gap, by the monotonic and by the wall
clock. After a gap it makes a new request and takes the whole gate again (`gate-again` in the log), three times at most; then the record is refused
and the old version runs on. Without `drive_inhibited` it takes the gate again when that is older than a vehicle's file may be. After the stop
no gate is taken: a wait would only make the time without the application longer. The switch goes on to its start and its check,
and the log says `drive-request` with `kept: false`. What stays open:

- a suspension between that last look and Docker's stop, or while Docker stops the container: the vehicle may be driven while the old
  application stops, and the new one is then started and checked in it;
- a suspension that neither clock shows, as that of a whole virtual machine whose clocks stand still with it;
- a step of the wall clock: the vehicle's side may read the request as old or as from the future, and lets go until the next
  renewal. A second ota-lite (`reconcile` by hand or by its service) that takes the request away does the same.

`vehicle_standin.py` plays the vehicle on a bench. Its `source` reads `stand-in`, and ota-lite refuses that word unless the manifest's
`vehicle` says `"bench": true`, which no vehicle's manifest may say. `ota.vehicle.bench` beside a `release_key` is refused: a stand-in's word goes
with test statements only. The manifest's own `bench`, which allows a lesser `parked`, may stand beside one. No guest image carries the program. The energy is asked again before the Pi 5's payload is handed over; the push of
that payload itself asks for no inhibition.

**What is kept.** `identity.json` in the state directory holds the statement and signature of each admitted image, so that
the readout can verify them again ([software identification](#software-identification)).

### The Pi 5's push from a record

With the
manifest's `pi5` section, ota-lite pushes the Pi 5's payload after the record's status is written, only when that write
succeeded, the record switched to an image a statement admitted in this record and the switch returned `applied`, the
statement names exactly one companion, and its sequence is above its kind's installed sequence as
it stood before the act. The push is the C++ binary `sdv-ota-pi5` (`sdv/cpp/otapi5`), deployed and pinned as
`pi5.push` and `pi5.push_sha256`; `ota_pi5.py` stays its reference and is never deployed. The hand-over: ota-lite opens
`pi5.push` without following a link, requires a regular file that group and others cannot write, owned by root, by the
login ota-lite runs as or by the deploy login, hashes it from that descriptor and compares with `pi5.push_sha256` (else
one `pi5` line refused at `pi5-binary`, no spawn). The deploy login is the owner of `--home`: the unit runs ota-lite as
root, and the deploy set, the push with it, is the login's (0755). That login could change its own file between the hash
and the run; it can change `ota_lite.py` and the manifest that holds the pin as well. docker, ip and adb are resolved to
absolute paths (one not found: refused at `pi5-binary`). It runs
`/proc/self/fd/N push-verified ...` (absolute paths, no serial and no address on the command line) with PATH and LANG=C
only, no other descriptor, the state directory as its working directory and a process group of its own. On stdin goes
one frame, `sdv-ota-pi5-handover/1 <len S> <len G> <sha256 of S>\n`, then the statement's bytes S (at most 64 KiB) and
signature G (64 bytes) ota-lite verified, then EOF; the binary refuses any other frame with no adb call, verifies the
statement again, takes `ota-pi5.lock` and removes the earlier `pi5-status.json` itself. Its exit: 0 `applied`; 1 the
result `pi5-status.json` holds for this record's image (or for none, a push refused before it read the statement); 2
refused at `handover`, the reason being the push's own line on stderr when that is one of its fixed texts (nothing else
it might print is logged); 3 refused at `lock`, before the earlier `pi5-status.json` was
removed, so that file stands and is not read (a push by hand holds the lock; or the lock is no regular file, or the
earlier status cannot be removed: `ota-pi5.jsonl` then says which); anything else, a signal, or the bound
`PI5_PUSH_BOUND_S` is `pi5-error` with its kind (`exit-N`, `signal-N`, `timeout`, `no-status`, the last with the push's
line). The bound is a design value above the sum of the push's own step bounds for a payload of 16 files and 32 VHAL
rows, so it ends a push that hangs, not a slow one; polling stands still until the push ends. At the bound the push gets
SIGTERM and a grace; then, as after any other end, SIGKILL goes to what is left of its session, so the adb, docker or ip
call it was in ends with it. `orin-adb` is a `docker exec`: the adb client inside `sdv-aaos-adb` is not in that session
and may run on until its own end. Two or more companions: no spawn, `pi5-status.json` `refused` ("more than one
companion: one payload per push"), under the push's lock. The hook imports no module of the Python push; besides
`ota_lite.py`'s own it needs `sdv/aaos/adb_image.py`, `adb_image.json` and `sdv/stack/bundle.py` (the adb image's pin)
beside it in the deploy set. There is no push for a refused or rolled-back record, a
record that needs no switch, a manifest image, the `ecr` source's installed-entry shortcut, `reconcile`, `teardown` or
`check`. A stop between the switch and the push does not lose it: the statement was kept in `record.json` before the switch,
and `run`'s start makes the push while the image runs. `record.json` says `begun` before the push starts: after a stop in it there
is no second push, and its end is what the push left in `pi5-status.json`, else `pi5-error` (`interrupted`).
ota-lite never pushes again on its own: one push at most per record, no retry; a push that ended `unreachable`
or `refused` is made again by hand (`sdv-ota-pi5 push --serial-file`), run as root with ota-lite's own
`--state`, so the lock and `pi5-status.json` are the push's (a push given another state directory is not held off by
its lock), and `reprocess` is a new record.
ota-lite's log gets one line `{"event": "pi5", "image_id", "payload", "result"}`; `status.json` keeps its three keys and
the Orin's result. When the hand-over ends, ota-lite writes `pi5-status.json` into its status directory, beside
`status.json`: `{"image_id", "result"}`, the release and the `pi5` line's result. The connector reads it there and reports
it to the cloud as `pi5_image_id` and `pi5_result`. A hand-over that ended as `pi5-error` removes the file; a record with
no hand-over leaves it, and it names its own image; a push made by hand does not write it. A write that fails
removes the earlier file too. Both records are under `/run`, which a reboot empties: the state directory keeps what
they last said (`status-kept.json`), and `run`'s start writes again the one that is missing, `status.json` only
when the image Docker shows then is the one its result was written with. A record that is there is left alone. `run` and `reconcile` refuse a `--status-dir` that is
the state directory or shares its path, since each holds a `pi5-status.json` of its own. An exception in the
hook is logged as `pi5-error` with its kind only, and polling goes on. A statement with companions and no `pi5`
section logs one `pi5-skip` line.

## Software identification

`sw_ident.py` reads out which software the three boards run, each part against the signed statement its board keeps. It runs on
the Orin, with a config like `sw_ident.example.json`, so that the vehicle gives the list itself; or on any PC that reaches the boards:

    python3 -B sdv/ota/sw_ident.py --config FILE --release-key KEY.pub.pem --pin sha256:<64 hex> [--json]

The config names each board, how a shell line is run on it, and its kind; the tool's docstring gives the form. It stays
outside the repository, since it can hold an address or a serial, and no output repeats that part. A verdict is `match`,
`differs`, `no statement`, `not read` or `not known`: a board or a part that this readout has no way to ask is listed too. The exit status is 0 only when every part was read and none differs. A part with
`no statement` does not fail the command, and it is **not** identified: read the list. It reads and changes nothing.

- **Orin, and the Pi 4's guest** (`ota-lite`): the running app against the statement `ota_lite.py` keeps, and every other container.
- **Pi 5** (`pi5`): the vendor copy its verifier admitted, the system image by its build fingerprint's digest, and the cockpit app: its
  version, the sha256 of its package, and whether it runs.
- **The Pi 4's QNX host** (`cluster`): the set that `sdv-set.sh` says it runs, whether it is still whole, and the sha256 of each of its
  programs.
- **Any board with Linux's /proc** (`running`): each program that runs from below a folder. A binary has the sha256 of the bytes that
  the kernel runs, so a file that was replaced under a running program does not hide what runs. A script, such as `ota_lite.py`,
  has the sha256 of its file and the version it states. It reads `not known` when it is not sure that this file is what runs: the file,
  or a folder on the way from the named one, that one too, changed in the second of the start or later (a file made in such a folder is enough), the
  path goes through a link, or the start line has only a short name or a module's (`-m`). Name the folder by its real path.
- **Any board** (`files`): the sha256 of stored files that no statement covers.

A digest that `sdv/stack/images.json` pins is shown with that entry's name and version, or, for a C++ program, with the digest of its
sources: a program without such a name is not the pinned build.

With each verified statement comes its `rxswin` list: a regulation and the vehicle manufacturer's code for it. Only the
manufacturer can give an RXSWIN. An empty or missing one is printed as `none assigned`.

Always `not known`: the systems below the containers beyond the kernel's name, the Pi 5's firmware, the QNX host's image and its
hypervisor. Not listed: stopped containers, the modules that a script loads, a command given with `-c`, a module started from outside the folder, and
a script of another user that was started by a short name. A program of another user (root's, when the readout is
not root) reads `not read`. The sha256 of a `files` entry, of the cockpit app and of a set's programs is that of the stored file. Whether
a script's file changed after the start is told by the clock: a clock that was set in between can spoil that word, and so can a
folder above the named one, renamed into place. An app that was installed before ota-lite 1.2.0 reads `no statement` until its next update, because no statement was kept for it.

Does not demonstrate: the readout through a vehicle's standard interface (the OBD port), which needs the vehicle and its
diagnostic service; or that a board answers truthfully, since root on it can answer anything.

## Power loss: the journal and reconcile

Every switch writes `journal.json` before it stops the old container: `state` `switching`, the new image as
`current`, the rollback target as `rollback`. The file is synced, renamed into place, and the directory synced.
When the act ends, the journal is settled to the state's current and previous images, with `status_pending` holding the
record's result until its status is written.

The app runs `--restart no`, so after a reboot no app runs. `reconcile` runs at `run`'s start and in the boot unit.
It does this, in order:

- Past `--valid-until` (the boot unit's; read first, and again after the wait) it ends `expired`.
- It takes an exclusive `flock` on `reconcile.lock` in the state directory (made 0600, never removed). Held by
  another reconcile, it ends `busy`.
- With no journal, it does nothing and makes no Docker call.
- With a settled journal whose `current` Docker runs, it does nothing.
- Only the measurement marker, in an `ota` manifest, stops it: nothing is touched and the journal is kept.
- Before it removes anything it probes the databroker: one read of the leaves the health check reads, through the
  check's own source. A read that raises (kuksa-client raises when no databroker answers within its deadline), or no
  source, is no answer; a read that returns, values or none, is an answer. So is the databroker's own "not found": it is
  up without the app's leaves, the app's health check then fails at its deadline, and the rollback target or the next
  record has its turn. Then it reads `Vehicle.Speed`, which must hold a value: the apps report `running` only with fresh
  inputs, so one started before the drive would fail its check, and a good image would be rolled back. A databroker that
  serves no speed (the Pi 4's guest's) is not waited for. A value left by a drive that has ended counts too.
  It probes again every 5 s up to `--wait-databroker` seconds (the boot unit's; 0, `run`'s, is the one probe). No answer or no speed, or with `--vss-auth` a token at its end:
  no check can judge an app. A new version that a cut switch had started and that runs unjudged is then stopped (a line `unchecked`), whatever follows. A
  version that ran before is started without a check when none runs, stays with a line `unjudged`, and a cut switch ends with it, `rolled-back`. When its own
  token has ended, or it does not stay up, it is tried again 10 minutes later, or as soon as the databroker answers. With no such version the
  reconcile ends `deferred`: a new version waits for the databroker. The
  leaves are those of the first candidate it would start (an app-class entry whose image is in the store). A source
  whose read raised is closed, and the next probe opens a new one.
- It reads which images are in the store before it removes anything. When Docker does not answer it ends `deferred`
  and leaves any container as it is. When Docker itself answers (`docker version`) and one image's inspect fails twice,
  that image is skipped, and the journal names it under `unreadable`.
- When the hour has no start left it ends `bounds`. It leaves any container as it is, but for one a cut switch had started
  and not yet judged: that one is stopped, so no unchecked image runs on.
- Otherwise it removes any `sdv-ota-app`. Then it starts the journal's `current` and checks it. If that check fails,
  it starts the `rollback` target and checks that.
- It never pulls: an image gone from the store is skipped. Each start counts against the hour's bound.
- The image it starts becomes the state's current, and the next candidate its previous, as the journal is settled.
  A statement image raises its kind's installed sequence, as at a switch.
- When every check fails, it keeps the journal for the next start.
- When nothing can be started, it settles the journal with none.
- The status after a cut switch is that record's: `applied` when the journal's new image started and passed, else
  `rolled-back`. It is written even where no status file exists, since `/run` empties at a reboot: the status
  directory is made first, as `unit start` makes it (root, 0755). The journal is settled with `status_pending`
  holding that result until the write is done. A directory that cannot be made logs one `status-error` and leaves
  `status_pending` for the next reconcile (the boot unit's, or `run`'s after `unit start` made the directory), which
  writes it from Docker's running image without touching a container. After a plain reboot (a settled journal), an
  existing status file gets Docker's `image_id` and keeps its result, and none is written where none exists. When the
  journal's current no longer passes and the version before runs, the status says `rolled-back`. A pending result is written as it was
  with a null `image_id` when nothing could be started.
- Reconcile is outside the may-run gate: at boot `/run` holds no ota-armed marker, and the databroker may not
  answer the speed.
- So after `teardown`, the next `run` or `unit start` starts the journal's current image again, unless a
  measurement is marked.

Its outcomes, and what each leaves:

| outcome | exit | what it leaves |
|---|---|---|
| `no-journal`, `running` | 0 | nothing touched (`running` writes a pending status) |
| `started` | 0 | the image started and checked; the journal settled |
| `measurement` | 1 | nothing touched, the journal kept; `run` reconciles as soon as the marker is gone |
| `stuck` | 1 | an `sdv-ota-app` that cannot be removed; nothing started, the journal kept; `run` tries every 10 minutes |
| `bounds` | 1 | the hour's bound reached before a start; the journal kept; `run` makes it again once the hour has room |
| `failed` | 1 | every check failed; the journal kept for the next start; `run` tries every 10 minutes when `docker run` itself had failed |
| `unreadable` | 1 | nothing could be started, and an image's inspect fails while Docker answers; the journal kept, naming it |
| `none` | 1 | nothing could be started; the journal settled with none |
| `not-parked` | 1 | a new version waits for a parked vehicle, and no version that ran before starts; the journal kept, naming it under `waiting` |
| `expired` | 1 | past `--valid-until`: nothing touched, no status, the journal kept |
| `busy` | 1 | another reconcile or a record's switch holds the lock, or the lock cannot be opened (a root-made `reconcile.lock` read by a login): nothing touched, no status, the journal kept; `run` keeps retrying until the file is fixed |
| `deferred` | 1 | no check could judge an app (above) and no version that ran before is to start now: nothing removed but a new version that ran unjudged, nothing started, no start counted, no status, the journal kept; or Docker did not answer an inspect: the journal kept, and nothing touched unless a first candidate had already failed its check |

`run` takes no `--wait-databroker` and no `--valid-until`. While its reconcile ends `deferred` or `busy`, it
reconciles again at each poll and processes no spool record. After `bounds` it reads records as usual and reconciles
once more when the hour has room for every image it may start, so many reboots in an hour delay the app and never leave
it stopped. After `unreadable` it reads records as usual and reconciles every 10 minutes. After any other outcome it
reconciles only when the app exits (a `failed` reconcile already spent its starts).

`run` looks at the app every 10 s. When the container of the recorded current image is there and has exited, it writes
the status (a null `image_id`) and reconciles: the same image first, then the rollback target. If the rollback target
runs then, the status reads `rolled-back`. It does so three times at most. Then the app is left down: one `app-exited`
line with `left_down`, and the status reads `rolled-back` with a null `image_id`. The count starts again with a switch
that was applied, once a restarted app has run for an hour, or with a new `run`. Every start counts against the hour's
bound. Nothing is restarted while a measurement is marked, nor after `teardown`, which removes the container. Like every
reconcile this is outside the may-run gate. `unit start` is refused while the installed boot unit is `active` or
`activating`, naming it.

A version that ran here before starts at any time, also while the vehicle drives: after an exit, after a cut, as a way back, and at each later try. No new
version starts while the vehicle is not parked, as the `ota` section's `parked` has it, or, with `vehicle.drive_inhibited`, while the vehicle does not say
that it cannot be driven: it is asked, and has the same time to answer as at the gate. A manifest without an `ota` section never asks. In a car that
is not parked and held that means:

- An app that exited and does not start again: the version before is started at once.
- A cut switch: an old version that still runs is left, and the switch is given up. A new one that already runs is judged as it runs. With
  neither running the old one starts, and the record reads `rolled-back`. Only when the old one cannot be started, or fails, does the new one wait
  (outcome `not-parked`), with the journal at `switching`. The wait outlives a restart of `run`, a reboot and a marked measurement; the journal names the
  version under `waiting`. A later record that is refused before its stop leaves the wait as it was.
- The two never take turns. A new version that failed its check after a cut is not tried again once the one before has been started and ended with no
  check to judge it: the switch is settled, and only the one before is tried again.
- A start that was cut while its version was being checked: that version is judged as it runs, never started a second time.
- A target without a speed (`"serves_no_speed": true`, the `pi4-linux` role only): the vehicle's word that it cannot be driven stands for it. Nothing writes that
  word in a vehicle yet, so there a new version waits until another update is applied. The loader refuses `serves_no_speed` for any other host
  role, and beside an `ota` section unless that asks `vehicle.drive_inhibited`.

Stop `run` before `teardown` while a version waits, or it starts once the vehicle is parked.

For the driver, `app-state.json` beside `status.json` says whether the application runs: `{"name", "state"}`, the state `running`, `missing`, or
`missing-until-parked` (a new version waits and none before it starts). `run` writes it at its start before it waits for anything, before it stops an app, after each act and at each look;
`teardown` writes `missing`. `sdv-cockpit-push` hands it to `sdv-app-status`, which sends it to the cockpit. A `running` or
`missing-until-parked` that is older than a minute, and a file that is not there, are sent as `not-known`: so while the updater is down, and during a marked
measurement, the driver reads that the state is not known. The look goes on beside a pull. `run` and `reconcile` that refuse the manifest write `missing` for the
journal's app before they end, unless it still runs.

The boot unit is `ota-reconcile.service`, `Type=exec` after `docker.service`, so the boot is not
held while it waits, with `RuntimeMaxSec=1200` (900 s of wait, two 30 s checks and Docker's calls; design values) and
no `Restart=`: one attempt per boot. It runs `ota_lite.py reconcile` only, from `/etc/sdv-local/ota-reconcile.env`.
It never starts the stack: the databroker is started after boot, by hand or by `sdv/vehicle`, within the wait, and the
unit then finishes the recovery. It has `Requisite=docker.service`, so it never starts Docker itself; where Docker does not start at boot
the unit fails and reconcile waits for `unit start`. The drop-in `ota-reconcile.service.d/cpus.conf` sets
`AllowedCPUs=` to `--cpuset`, so ota-lite, its check and the app run on that list. Read its result after it exits:
`systemctl show -p ActiveState,Result,ExecMainStatus` (`inactive`, `success`, 0; a `deferred` or `expired` exit 1
reads `failed`). `install-reconcile.sh` installs it for a board day and removes it at the day's end:

    sudo install-reconcile.sh install --python <venv python> -- --manifest M --host-role orin --arch arm64 --state DIR
      --cpuset LIST --vss-gen G --registry-file R --home <the login's home> --wait-databroker 900
      --valid-until <the day's end, UTC>
    sudo install-reconcile.sh remove

(one line on the board). `--home` is given because the installer's check and the unit run as root. When the databroker
checks tokens ([sdv/vssauth](../vssauth/README.md)), add `--vss-auth DIR`. Without it the databroker refuses the
unit's reads, which counts as no answer: a version that ran before starts unjudged, and a cut switch's new one never does. `reconcile` judges the tokens' ends once
the databroker answers, not at its start: they may have ended while the host was off, and `sdv/vehicle` renews them before it
starts the databroker.

- It refuses, before it writes anything: a relative `--python`; an argument with white space, `$`, `%` or a quote;
  a subcommand among the arguments; arguments without `--manifest`, `--host-role`, `--arch`, `--state`,
  `--wait-databroker` and `--valid-until` (and `--cpuset` with `--host-role orin`); `--check` or `--once` among
  them; an option word that is not one of the unit's in full (no abbreviation, no `--name=value`), which refuses
  `--spool-dir`, `--status-dir`, `--runtime-dir`, `--docker-config`, `--marker`, `--lock`, `--armed-marker`,
  `--measurement-marker` (absent at boot; the unit never reads the spool or pulls) and `--after-start`; a path the
  unit reads at boot (`--manifest`, `--state`, `--vss-gen`, `--registry-file`, `--l4t-file`, `--home`, `--vss-auth`, the
  `--python`, `ota_lite.py`'s directory) that is relative or lies under `/run`, `/tmp`, `/dev/shm` or `/var/tmp`,
  with its links resolved or with only its directory's (a link lying there goes at a reboot wherever it points), and
  `--docker`, `--openssl`, `--ip` or `--sys-net` given as an absolute path that lies there; a `--wait-databroker` that is not whole seconds from 0 to 900; a `--valid-until` not
  of the form `YYYY-MM-DDTHH:MM:SSZ`, in the past or more than 24 h ahead; and arguments that
  `<python> ota_lite.py reconcile --check` refuses, as the unit would at every boot.
- It also refuses code that another user could change, since root runs it at every boot: `ota_lite.py`'s directory, the
  `aaos` directory beside it, the `--python` and its venv, `--docker`, `--openssl` and `--ip` when given as an absolute
  path, and each directory above them belong to root or to the login that called `sudo`, and neither group nor others
  can write them. The login's private group may (umask 002), when `getent` shows it without another member. The refusal
  gives the `chmod` line with the path in it. Code that the login owns is installed with a warning: a program of that
  login can change what root runs. To rule that out, install from a copy that root owns, with a venv that root owns.
- It does not start the unit.
- `remove` stops the unit first and reads it back: still running, it removes nothing and exits 1. Then it disables
  it and removes the unit, the env file and the drop-in.
- `--place NAME` among the arguments makes it `ota-reconcile-NAME.service` with `ota-reconcile-NAME.env` ("A place of its own"); it starts after
  the time gate and the first place's unit, and runs beside it.
- Installing it on a board is a board deployment, approved on its own. A leftover unit found right after a boot is
  one still waiting for a databroker: every board day starts by removing it.
- `--valid-until` is held to the board's clock, which this does not check.

## A place of its own

One `ota-lite` runs one application: a request for another one replaces it. The manifest's optional `places` names the applications that run
beside the others, each in a place of its own:

    "places": ["overspeed-warning"]

Every other application stays in the first place, one at a time. An application with a place has its own container,
`sdv-ota-app-NAME`, and its own updater, with its own journal, sequence, rollback target, health check and repair:

    ota_lite.py unit start --place overspeed-warning --manifest M --state DIR2 ...     (unit ota-lite-overspeed-warning)
    sudo install-reconcile.sh install --python P -- --place overspeed-warning --manifest M --state DIR2 ...
    sudo install-reconcile.sh remove --place overspeed-warning

All of them read the same manifest and the same spool. Without `places` nothing here applies, and nothing differs.

- **The state directory.** Each place has one of its own; the file `place` in it says whose it is, and an updater of another place refuses to
  start on it.
- **Who answers.** The place whose application the request names, by the manifest or by the verified statement. The others mark it as
  processed and write no status. A request that names nobody known, one that cannot be read and a scenario alone are the
  first place's: its updater must run too.
- **The status.** There is one `status.json`, and the last answer stands, whichever place gave it: its `image_id` is that place's. After a
  reboot the latest of the kept answers comes back.
- **The driver's word.** `app-state.json` has room for one application. Each place writes `app-state.NAME.json`; the first place's updater
  puts the worst into `app-state.json`: missing, then waiting for a stop, then not looked at for a minute, then running.
- **Refused:** a new scenario beside an application with a place; a statement with a payload for the Pi 5 for one (its push counts in the
  first place's state directory); a switch while the same application still runs in another place, as after `places` changed: end the old
  one first (`teardown --place NAME`, or a request for another application there); `places` on the host role `pi4-linux`, whose guest starts one updater.
- **When `places` changes, start every updater again.** Each goes by the manifest of its start. Until then one that finds other `places` in the file
  leaves a request to the place the file names, and refuses one for its own.
- **The request not to drive** (`drive-request.json`) is one file for all. No place removes it, since another may still be in its switch: it ends by its
  age, 15 seconds after the last renewal, and so the vehicle stays held that much longer after a switch.
- **One request at a time.** The spool holds the last request only. One that is overwritten before its place read it is lost, with no status: ask for the
  second application after the first one's status.
- **Each place counts its own releases.** An older release of its application is refused, and a higher number of another place's stops none. A place
  that is new counts from nothing: what the first place installed of the application before does not hold it. So its first request has to be the newest release.
- **A new state directory is nobody's** until its first updater wrote to it, so nothing finds two new units given the same one by mistake.
- **Software identification** ([sw_ident.py](sw_ident.py)): one more board entry with the same `reach` and that state directory.
- One release statement still names one application. The sequence of a statement for another place counts as used here too.

## The start

    docker run -d --name sdv-ota-app --label sdv.ota.app=<name> --label sdv.ota.image=<image_id>
      <COMMON exactly as stack.COMMON> [--cpuset-cpus <cpuset>]
      --network host --read-only --tmpfs /out:rw,nosuid,nodev,noexec,size=16m
      -e APP_IMAGE_ID=<image_id> -e KUKSA_ADDRESS=127.0.0.1:55555 -e HBH_LOG=/out/hard-brake-hazard.jsonl
      --restart no <proved reference>

`COMMON` is equal to `sdv/stack/stack.py`'s (a test holds it). `--cpuset-cpus` is given exactly when the updater has
a cpuset. No other flag, mount or variable: never `docker.sock`, `--privileged`, a host mount or `--user`. The image
is run by the reference whose config digest was proved, and `APP_IMAGE_ID` is the config digest. The same proof refuses an
image whose config does not name a numeric user other than 0 (`USER 10001:10001`): no `--user` is given, so an app would
otherwise run as root. That comes before the running app is stopped.

## Health

Within 30 s, at least 3 heartbeats of the started entry's `app`, `app_version` and `image_id`, with `seq` rising
from one to the next. Each is valid against the AppState schema, the last one has the state `running`, and the
container is still running. A container that exits fails at once, and a heartbeat of another `image_id` never
counts. The leaves are read through kuksa-client in `ota_kuksa.py` only; the venv takes kuksa-client 0.6.0 from the
locks of `sdv/apps/hard-brake-hazard`. The client makes no call when it connects, and each read is one call
bounded by `RPC_TIMEOUT_S` (1 s). A databroker that does not answer makes reads with nothing in them, so the
check still ends at its deadline, overshooting by at most one read.

## Rollback

A failed start or check goes back to the rollback target, if it is still an app-class entry: the same flags,
checked again, and the status says `rolled-back`. Otherwise no app container runs and the status carries
`image_id` null.

The rollback target is the image Docker ran as the recorded current one when the switch began. If none ran that
way, the target recorded at an earlier switch is kept. A crashed or unknown image is never a rollback target.

No rollback is started in two cases:

- The failed container could not be removed. The status then names what Docker runs.
- The target's image is no longer in the local store. This is read with `docker image inspect` first, because a
  `docker run` of a missing image would pull it implicitly, outside the record's one pull of the app and without
  the credentials directory.

Remove images only after the updater is stopped: the read before a rollback cannot hold
against a removal that races it.

**When the databroker does not answer the check**, or has no speed while the app beats and does not say `running`, the check says nothing against
the version: an app says `degraded` when its input is gone. A new one goes all the same: it may not stay
unchecked. The version before ran here, so it is started and stays, with a line `unjudged` in the log. If its container has ended by then, it
is started again 10 minutes later, or as soon as the databroker answers. A version that fails a check the databroker answered is taken down as before.

## Bounds

At most 12 container starts in any hour, rollbacks included: a record needs room for its own start and, when
it has a rollback target, a rollback's. One pull of the app per record, and with the `ecr` statement source at
most 16 pulls of statements in one poll before it. No retry: the processed mark is written before the act. A recorded start
that is later than the clock reads now, because the clock was set back, counts as made now, so it leaves the hour like any
other. While the updater runs, a step of the clock moves the kept times with it, so a step forward forgets none.

## The log

`ota-lite.jsonl` in the state directory holds each record, each refusal by step and reason, and each pull, load,
proof, stop, start, after-start, check, rollback, hand-off and status. It never holds a registry host, a credential,
docker's error text from a command that names the registry, or a value of the names file. The state keeps an `ecr`
reference with `<registry>` in it. The log is appended to without following a symbolic link. A link, or anything
but a regular file, at its path stops the updater at a start or when a record is taken, never in the middle of a switch.

## The release statement and its signer

A release statement is the owner's signed word that one app-class image may run
on the Orin: `release.py` holds its format, its canonical encoding and the Ed25519 sign and verify functions, and
`sign_release.py` is the signer the owner runs on the PC. ota-lite checks statements with `release.verify`
("The release checks" above).

    sign_release.py sign --statement S --key K --ledger L --out DIR [--gate G] [--test] [--release-pub R]
                         [--continue-from N]
    sign_release.py verify --statement S --signature SIG --pub P [--pin sha256:...] [--allow-test]
    sign_release.py pin --pub P [--private]

- The format is `release.schema.json`: `statement` (`sdv-ota-release/1`), `app`, `version`, `image_id` (the config
  digest), `manifest_digest`, `arch` (arm64), `host_role` (orin), `compat` (`l4t`, `vss_generation_digest`,
  `ota_lite_min`), `allowed_scenarios`, `sequence`, `cloud_gate` (`record`, `run_id`), `companions` (Pi 5 payload
  digests) and `not_after` (a UTC time to the second). `host_role` is `orin` or `pi4-linux`; the guest has no L4T, so its
  `compat` names none. A mechanism test's statement says `test: true` and names no
  gate; `release.verify` refuses it unless the caller allows test statements.
- `information`, optional, is what the user is told ([above](#the-user-and-the-vehicle)): `purpose`, `kind` (`recall`, `safety`,
  `security` or `function`), `changes`, `duration_min` (whole minutes), `unavailable` (what does not work meanwhile, or an empty list),
  `instructions` and, optional, `manual` (where the manual changed) and `function`: in at most 40 characters what the software does for
  the driver ("Hazard lights on hard braking"), which the cockpit names when no version of it runs. Each text is 1 to 200 printable ASCII characters, each list
  has at most 4. Write sentences for a driver, and take the minutes from the slowest case, a rollback included.
- `rxswin`, optional, lists the type approval's identification numbers this software belongs to: `{"regulation": "R79",
  "code": ""}`. The code is the vehicle manufacturer's to give; an empty one says that none is assigned.
- **An ota-lite before 1.2.0 refuses a statement that uses one of these**, with nothing touched, and spends nothing: with the `ecr`
  source it cannot step past it either. So `sign` demands `compat.ota_lite_min` 1.2.0 or later with them. Statements without them read as before, on both.
  The Pi 5's own verifier takes both kinds. **The order, programs first and statements last:**
  1. build and pin `sdv-ota-pi5` again: a build from before these fields refuses such a statement at the hand-over. Build
     `sdv-cockpit-push` with it, which gained `--update` and `--answer`, and the cockpit app, which shows the text;
  2. install these three and ota-lite 1.2.0;
  3. sign the first such statement, and only then set `ota.information` in the manifest.

  `sign` refuses a statement with companions and one of these fields while the pinned arm64 `sdv-ota-pi5` is not built from the
  sources in the tree. It cannot see what is installed on a board.
- `sign` does not demand `information` on a release: a manifest that asks for it refuses a statement without it.
- `sign` refuses what a reader would refuse for its form or for its length: the canonical bytes are at most 4096.
- **A release may carry the Pi 5's payload, with a gate of its own.** The cloud gate's record names one `image_id`, the app's, so
  the payload has another: `companion_gates` lists for each of the `companions` its digest (`companion`) and the `record` and
  `run_id` of its gate, each companion once and nothing beside. The payload gate's record is a JSON file of five keys: `gate`
  (`sdv-ota-payload-gate/1`), `record`, `run_id`, `payload` (the sha256 of `payload.lst`) and `verdict`. `sign` takes one
  `--companion-gate FILE` for each and refuses without a PASS for exactly what the statement names. `compat.ota_lite_min` is then 1.3.0 or later,
  and the pinned arm64 `sdv-ota-pi5` built from this tree's sources. A test statement may carry companions and names no gate. No program here writes
  a payload gate's record: which run gives it is not set. Without one no release carries a payload.
- What is signed is the canonical encoding only: keys sorted, no space, ASCII, no float, no trailing newline.
  `verify` refuses signed bytes that are not that encoding.
- The cloud gate's record is a JSON file of five keys: `gate` (`sdv-ota-gate/1`), `record`, `run_id`, `image_id`
  and `verdict` (`PASS` or `FAIL`). `sign` refuses a release unless that record says PASS for exactly the
  statement's `image_id`, and is the record and run its `cloud_gate` names.
- `sign` also refuses a `not_after` already past, `--test` not matching the statement, and a `sequence` that is not
  exactly the ledger's highest + 1 (1 on an empty ledger), so the board finds each statement at its spent sequence +
  1. The ledger is a JSON-lines file outside the repo, one per key and kind: every entry names its key's pin
  and whether it was a test statement, and `sign` refuses a ledger with an entry of another key, of the other kind,
  with no key or kind, or with a sequence twice. From the ledger's read to its append `sign` holds an exclusive lock
  on `<ledger>.lock` beside it (`fcntl.flock`, on Windows `msvcrt.locking`), and a second signing that finds it held
  is refused with nothing appended. The sequence is appended, synced, before the two outputs are written; each output
  is created new, never written over. If a write fails after the append, run the same command
  again: for the ledger's highest entry and exactly its statement `sign` writes the same two files and appends nothing. No other
  statement is signed under that sequence. Push every signed statement before the next is signed. `<ledger>.lock` stays
  beside the ledger, also after a refusal; it holds no data. Sign from one side only (Windows or WSL): the two locks
  do not see each other.
- The release key signs no test statement. `--test` needs `--release-pub R`, the release key's public key, and
  `sign` refuses when the signing key is R's key. For a release, `--release-pub` is optional; when given, the
  signing key must be R's key. A wrong R would let the release key sign a test statement, so `release-key.pin`, a
  committed file, can hold the release key's pin (what `pin` prints; `unset` until then): once set, both rules hold
  against it whatever R names, R must be that key, and `--test` needs no `--release-pub`.
- It writes `statement.json` (the canonical bytes) and `statement.sig` (64 raw bytes) into DIR, which must exist
  and lie outside the repo. The key, the ledger and DIR are refused inside any git work tree (any directory above
  them holding `.git`), not only inside this checkout.
- openssl does the signing: `pkeyutl -sign/-verify -rawin` (OpenSSL 3.0 or later: 1.1.1's `pkeyutl` has no
  `-rawin`), called with an argument list, never a shell. The message goes through a file in a private temp
  directory, removed after; no private key is ever written there. `verify` puts the public key there too, from the one read
  whose digest it held to the pin, so a key file changed in between is not used.
- `pin` prints `sha256:` and the sha256 of the public key's DER: the value a board pins.

The key. Nothing here makes one: the owner makes the release key by hand on the PC, in a directory outside
the repo (`<keydir>` below), never in the repo, a temp directory or AWS:

    openssl genpkey -algorithm ed25519 -out <keydir>/ota-keys/release-ed25519.pem
    openssl pkey -in <keydir>/ota-keys/release-ed25519.pem -pubout -out <keydir>/ota-keys/release-ed25519.pub.pem

Only the public key goes to the boards, from the PC. `sign` refuses a key inside the repo, a link, anything but a
regular file, and a release key under a temp directory. On POSIX it also refuses a key with any group or other
bit. On Windows it reads the file's ACL (its entries, never the key) and refuses one that lets in anyone but you, SYSTEM
and Administrators. This line, in cmd, sets such an ACL:

    icacls <keydir>\ota-keys\release-ed25519.pem /inheritance:r /grant:r "%USERNAME%:F" "*S-1-5-18:F" "*S-1-5-32-544:F"

(the last two are SYSTEM and Administrators in any language). Under WSL, `/mnt/e` without the `metadata` mount
option shows every file as 0777, so a key there is always refused. Sign from Windows, or from a WSL path with
mode 0600. A test key is made the same way, wherever the test wants it, and signs only `--test` statements with
its own ledger.

### Changing a key

The key is lost, may have leaked, or is simply replaced. The boards keep the installed and the spent sequence whatever the key, and a
used tag is never used again, so the new key's ledger goes on from the old one's. One kind (release or test) at a time.

1. The owner, on the PC, when the old key may have leaked: first of all take its pin off every board (step 5's manifest, with the
   new pin or with none). Until then a board takes what the old key signs.
2. The owner, on the PC: make the new key pair as above, with a new file name and a new, empty ledger. Set its ACL. Keep the old
   ledger, and sign nothing more with the old key.
3. The owner, on the PC: `sign_release.py pin --pub <new public key>`. For the release key commit the new pin in `release-key.pin`; it
   must be in the checkout that signs before step 6.
4. Whoever operates the boards: find N, the highest of these for the kind: the old ledger's last sequence; the highest
   `rel-` (or `test-`) tag pushed; on each Orin the `spent` and the installed sequence in `release.json`; on each Pi 5 what
   `sdv-ota-verify accepted` prints. When the old ledger is lost, the others are enough.
5. Whoever operates the boards: copy the new public key to each Orin, put its path and pin into the manifest's `ota` section, and
   restart ota-lite (`unit stop`, `unit start`). The Pi 5 holds its keys on the read-only vendor partition
   (`/vendor/etc/sdv-ota/*.der`): it needs a vendor image built with the new key, and refuses the new key's payloads until then.
6. The owner, on the PC: sign the first statement with the new key as sequence N + 1: `sign ... --ledger <new ledger> --continue-from N`.
   The option is taken for the first entry of an empty ledger only, which records it (`continues`); every later one is highest + 1.
7. Statements of the old key that were pushed and that a board has not taken stand in its lookup's way (it stops at the first tag that
   does not verify). Give such a board the first new statement by the `dir` source; acted on, it spends N + 1, and the board goes back to
   `ecr`. A board whose spent sequence is N needs nothing.

The image that runs goes on running, and so do a rollback and a reconcile to an image admitted under the old key: its statement was
checked when it was admitted. An image that must not run any more is replaced by a newer statement.

The points `release.py` leaves to the caller (ota-lite, or a rehearsal):

- Call `release.openssl_problem()` before `release.verify`, so an openssl older than 3.0 is named as such instead
  of every good statement failing its signature. Every other failure of `verify` is `ReleaseRefused`, a `now` with
  no time zone and an openssl that cannot run included.
- `verify`'s `pin` is required. `allow_test=True` is for a test key's pin only: never pass it together with the
  release key's pin. The signer refuses a test statement under the release key, but a verifier that allowed test
  statements under the release pin would be the one place a statement that skipped the gate could pass.
- `verify` writes the statement's bytes and the signature into a temp directory, removed after: the system's,
  unless `workdir` names another (ota-lite's state directory, for example).
- `compat.vss_generation_digest` is `sha256:` plus the hex sha256 of the stack's generation manifest file
  (`sdv-out/gen/manifest.json` as deployed to the board). ota-lite hashes the file named by `--vss-gen` and refuses a
  statement when `--vss-gen` is not given.
- `compat.l4t` is `R<release>.<revision>`, such as `R39.2.1`. `/etc/nv_tegra_release` writes the release and the
  REVISION apart, so ota-lite composes it before it compares. `compat.ota_lite_min` is held to `OTA_LITE_VERSION` in
  `ota_lite.py` (1.3.1).
- `arch` and `host_role` name the target (arm64, orin), never the host a rehearsal runs on: a rehearsal's stand-ins
  answer arm64 and orin, so its statements stay in the format.
- A rollback is a fresh statement: the ledger's highest + 1, naming the older `image_id`,
  signed with that image's own gate record (a PASS for that `image_id`). There is no separate rollback form, and
  anti-rollback stays "refuse a `sequence` below the installed one".

## The Pi 5's payload and its push

The Pi 5 gets a user-space payload, never a system
image, pushed by the Orin over adb into one of two slots and started by a launcher on the vendor image. The
Pi 5's side and the Orin's push are a tool of their own; ota-lite's hook calls the push after a
statement with one companion, a release or a test's, is applied (The release checks, above), and the manifest's `pi5` section says how. The payload
reaches the Orin as a directory copied from the PC with the deploy set, under `<pi5.payloads>/<64 hex of its digest>`:
there is no ECR transport of the payload yet. The manifest's `pi5` section names the serial file, the
adb, the payload directory and the push binary with its sha256 (64 hex, no prefix; a digest, not a path); the manifest
holds no LAN address:

    "pi5": {"serial_file": "/etc/sdv-local/pi5-serial", "adb": "<the deploy set>/orin-adb", "payloads": "~/sdv-ota/pi5",
            "push": "<the deploy set>/sdv-ota-pi5", "push_sha256": "<64 hex>"}

Each is a path of the manifest's form. The loader refuses a `pi5` section with no key pinned (only a statement
carries the payload) or on any host role but `orin`. The serial file is its owner's only (0600: no group or
other bit; the owner is not checked, so keep it root's), outside the repo (it holds a LAN address: a serial file
inside the repo is refused), read without following a link, one IPv4 `HOST:PORT` line, read at the push and never
logged. The push's result is not folded into ota-lite's three-key status file, and a refused or unreachable push leaves
the Orin's applied image as it is.

    pi5_payload.py build --out OUT --run NAME --fingerprint PREFIX [--vhal 0xNNNNNNNN]... FILE...
    pi5_payload.py check DIR
    ota_pi5.py push --statement FILE --payload DIR (--serial HOST:PORT | --serial-file F) --adb PATH --state DIR
                    --manifest M [--host-role R] [--arch A] [--armed-marker P] [--measurement-marker P]
                    [--kuksa HOST:PORT] [--docker CMD] [--proc DIR] [--ip EXE] [--sys-net DIR] [--openssl EXE] [--home D]
                    [--time-state F] [--after-reset]
    sdv-ota-pi5 push --statement FILE --payload DIR (--serial HOST:PORT | --serial-file F) --adb PATH --state DIR
                    [--test-key PUB --test-key-pin HEX] [--release-key PUB --release-key-pin HEX] --repo DIR [--armed F] [--measurement F] [--kuksa HOST:PORT]
                    [--docker EXE [--docker-word W]...] [--proc DIR] [--ip EXE] [--sys-net DIR] [--home D] [--adb-image ID]
                    [--time-state F] [--after-reset]
    sdv-ota-pi5 push-verified ...   (ota-lite's hook only: the statement and signature from stdin's frame)

`sdv-ota-pi5` ports `ota_pi5.py push` (the reference, kept and tested unchanged; the tests hold the binary to it, below)
with these differences: it reads the keys and their pins from the command line (one kind or both; ota-lite gives the statement's),
never the manifest, and the adb image's ID from `--adb-image`; docker is one absolute program and its other words
`--docker-word`; each option and its value are two words, but for `--after-reset`, which has none (no `--option=value`, which `ota_pi5.py` takes from
argparse); its lines start `sdv-ota-pi5:`; "inside the repo" is `ota_manifest.inside(path, --repo)`; it accepts a PEM or
DER public key and loads no OpenSSL config. Its JSON reader is stricter than `json.loads` (NaN, Infinity, integers
outside int64, lone surrogates, nesting over 64): such a statement is refused as "not JSON" at the first parse where the
Python refuses it later, and a statement outside the format gets one fixed text; those cases are compared by outcome and
step only, not by the text.

- **The payload** is a directory of `payload.lst` and the files it names, nothing else. `payload.lst` is ASCII, LF
  only, its lines in this order: `sdv-pi5-payload/1`; one `fingerprint <prefix>` (the prefix of
  `ro.build.fingerprint` it needs); zero or more `vhal 0x<8 hex>`, ascending (the VHAL rows it needs); one or more
  `file <64 hex sha256> <name>`, names ascending, of `[A-Za-z0-9._-]` with no leading dot; one `run <name>` naming a
  listed file. Bounds (design values): 16 files, 1 MiB each, 32 rows, 64 KiB for the list. The companion digest is the
  sha256 of `payload.lst`'s bytes, so the statement's one signature covers every file.
- `build` refuses an OUT that exists or lies inside the repo, and prints the digest; `check` re-reads a directory. The
  first payload is `sdv/aaos/device/car_units_persist.sh` with `run car_units_persist.sh`.
- **The verifier**, `pi5/sdv_ota_verify.c`, is one C file to BoringSSL's API (`ED25519_verify`, `SHA256`), built in the
  AOSP tree by `pi5/Android.bp` as a vendor binary linking BoringSSL's shared `libcrypto`:
  `/vendor/bin/sdv-ota-verify`, with that library on the same read-only vendor partition. The keys are `/vendor/etc/sdv-ota/test-ed25519.der` and `release-ed25519.der`, each the 44-byte
  SubjectPublicKeyInfo DER, so it reads no PEM. Each refusal is one line on stderr and exit 1; usage is exit 2.
  - `verify SLOT FINGERPRINT`: in `/data/vendor/sdv-ota/SLOT`, `statement.json` and `statement.sig` verify under the
    key of the statement's own kind (the test key verifies test statements only, the release key the rest only), and
    the statement is read only in canonical form after that; `payload.lst`'s sha256 is one of its `companions`; each
    listed file's sha256 matches and no unlisted file is in the slot; FINGERPRINT starts with the list's prefix. It
    prints the `vhal` rows. It reads neither the order nor the expiry: the launcher runs it at every start, and an
    accepted payload goes on running when its statement lapses, and `previous` stays a way back.
  - `activate SLOT FINGERPRINT NOW` runs `verify` itself first. Then it refuses a statement whose `sequence` is below the
    highest one accepted of its kind, another statement of that same sequence, and one whose `not_after` is not after
    NOW (`YYYY-MM-DDTHH:MM:SSZ`). NOW is the Orin's checked time: the Pi 5's own clock is set once per start or not at all,
    so it is never asked, and a call without NOW is a usage error. It refuses while `pending` exists. Then, each step followed
    by an fsync of the directory: a stale `trial` is removed; `previous` is pointed at the old target (with none, a
    `previous` naming SLOT is removed); `pending` is written; `current` is pointed at SLOT; each by `rename(2)` of a new
    name over the old one. A stop after any step leaves `current` on the old target, so the unconfirmed slot never
    becomes current without its trial.
  - `accepted` prints `/data/vendor/sdv-ota/accepted`, a line per kind: `release` or `test`, the highest accepted sequence,
    the sha256 of that `statement.json`. No file prints nothing; a file of another form refuses, as it does at `activate` and `confirm`.
  - `confirm` (only for a pending slot that is current) checks the slot's statement and signature again, writes it into
    `accepted` (a new file, synced, renamed), and only then removes `trial`, then `pending`. A power cut after the record
    and before `trial` is gone ends in the launcher's rollback: the payload before runs, the same statement can be pushed
    again, and an older one cannot. `rollback` moves `current`
    only when it names the pending slot: back to `previous`'s slot, or removed when there is no other; a `current` that
    still names the old target (activate stopped before it) stays. Then it removes `trial` and `pending`. With nothing
    pending it removes a stray `trial` only.
- **The launcher**, `pi5/sdv-ota-launch.sh`, started by `pi5/init.sdv_ota_launch.rc` (service
  `vendor.sdv_ota_launch`, root, `seclabel u:r:shell:s0` under permissive SELinux) on `sys.boot_completed=1`. With
  `pending` and `trial` both present it runs `rollback` first; with `pending` alone it writes `trial`. It runs the
  first of `current`, `previous` that `verify` passes, else the vendor copy `/vendor/bin/car_units_persist.sh`, and
  logs which one under the tag `sdv_ota_launch`. When the `rollback` fails, or `trial` cannot be written,
  the slot `pending` names is not run at that start (with a `pending` of no slot, the slot `current` names). At its top, before it writes `trial`, it sets
  `vendor.sdv.units_restored` to 0 and `vendor.sdv.ota_slot` to `none`; just before it execs a payload it sets
  `vendor.sdv.ota_slot` to the slot, or to `vendor` for the vendor copy. So `trial` present, the marker
  1 and the pushed slot named can come only from a payload this start exec'd from that slot. It is the only launcher on
  the image: `init.car_units_persist.rc` is never installed beside it.
- **The push**, run on the Orin with the AAOS bridge's `orin-adb` as `--adb` (adb is never installed on L4T), holds the lock
  `ota-pi5.lock` in its state directory (an exclusive `flock`, not waiting, opened without following a link) from its
  first check to its status write: a second push while it is held is refused at `lock` with no adb call and no status
  written over the first's. Then, in order, the first refusal wins:
  0. with `--serial-file` (the hook's way) the serial file is read and checked (above);
  1. the Orin's own checks: the statement verifies by `release.py` under the key the manifest pins for its kind
     (a release under the release key only, a test statement under the test key only), and the payload's digest is one of its companions; then, at
     `anti-rollback`, the statement against this Orin's own record of that kind (below);
  2. may it run: the `ota-armed` marker and the vehicle parked, by ota-lite's own gate; no measurement session marked
     (ota-lite's measurement marker); the bridge's sink idle: no running container labelled `sdv.aaos.tap` and no
     `vhal_sink.py` process (a process table that cannot be read refuses);
  3. the adb server and the route, before any adb call, by `sdv/aaos/vhal_orin.py`'s own functions (read only): the
     `sdv-aaos-adb` container must run (else `unreachable`), from the adb image's pinned ID in `adb_image.json` (the
     check `vhal_orin` makes of a server it reuses; while the pin is unset, or for another image, `refused`); the route
     to the serial's address must be one on-link unicast route through a wired interface (never the Wi-Fi, never a
     gateway) and nothing may listen on 5037 at any address (else `refused` at `device`, the serial and its address
     taken out of the reason, and a docker query that fails named by its exit status only). Nothing in the push starts
     the `sdv-aaos-adb` container, and `vhal_orin.py` has no server-only start: its one command starts the server,
     the sink and the tap together (and removes a server it started when the sink ends), while the push needs the server
     running and the sink idle. So the run on the device starts the server apart from `vhal_orin.py`'s launcher, by the
     `docker run` line of its docstring with the adb image's pinned ID (`vhal_orin.py` reuses and leaves a server it did
     not start), authorises that server's fresh adb key on the Pi 5, and keeps the bridge (`vhal_orin.py`) stopped from
     before the record until `pi5-status.json` is written. Then, at `anti-rollback`, `sdv-ota-verify accepted` is read
     (a verifier that does not know the word ends the push) and compared with `pi5-accepted`: the Pi 5's record missing,
     lower, or naming another statement at the same sequence is refused, since its data was wiped or the file was
     changed and the Orin cannot tell which. After a factory reset or a new card, one push by hand with `--after-reset`
     goes on over that and its confirm writes the Pi 5's record anew; it still refuses what this Orin's record forbids, and
     ota-lite's hook cannot pass it. With no record on either side, a first run, the signature and the expiry alone decide.
     Then, on every push, `vendor.sdv.ota_slot` is polled (as
     below) until the launcher names the slot it exec'd, so a launcher start still to come after the boot or after an
     earlier push's closing restart (whose rollback sets it to `none`) is past its pending check before the push reads
     `pending`. Then a `pending` left by an earlier push (one that ended `unreachable`, or a stop) is rolled back and
     the launcher restarted first, `vendor.sdv.ota_slot` set to `none` before that restart and polled (every 2 s, within
     60 s) until the launcher names the slot it exec'd, so that start is past its pending check before `activate` writes
     `pending`; so the slot `previous` names is never emptied while a trial is pending; then the inactive slot (the one
     `current` does not name; `a` when none) is emptied, after `previous` is removed and synced when it names that slot
     (a refused activate never leaves `previous` naming a refilled, unconfirmed slot), and written: each file as `adb
     shell -T 'cat > PATH'` with the bytes the Orin checked on stdin, since `orin-adb` runs adb in a container that sees
     no path of the Orin's; then `sync`, so a power cut after the confirm finds the files whole. A write that fails is `unreachable` when `adb get-state` then no longer answers `device`,
     else `refused`. A `sync` that fails ends the same way. `verify` runs on the device with `$(getprop ro.build.fingerprint)`; each printed row answers a `cmd
     car_service get-property-value`;
  4. `activate` (a refused activate is followed by `rollback`); the marker set to 0 by the push too, then
     `setprop ctl.restart vendor.sdv_ota_launch`;
  5. confirmation within 60 s (a design value; polled every 2 s) by one device line, `[ -e /data/vendor/sdv-ota/trial ]
     && getprop vendor.sdv.units_restored && getprop vendor.sdv.ota_slot`: `trial` exists, the marker reads 1 and the
     ran slot is the pushed one, and `car_service` answers a get of the first listed row; then
     `confirm`. Otherwise `rollback`, `vendor.sdv.ota_slot` set to `none` and a restart. Before a rollback, `pending` and
     `current` are read: nothing pending and `current` on the pushed slot is a confirm whose answer was lost, and the
     push is `applied`. They are read again after the rollback, whatever it exits with: a confirm still running may have
     ended just before it. Each read asks `id -u` first. A state that cannot be read, or is not read as root, ends
     `unreachable`, never `rolled-back`.
- It keeps `pi5-accepted` in its state directory: `accepted SEQUENCE SHA256`, the highest test statement the Pi 5 confirmed
  to it (`pi5-accepted-release` for the releases, whose sequences are their own), and `trying SEQUENCE SHA256`, written before `confirm` is asked for. When the answer is lost, the next push takes
  `trying` for accepted if the Pi 5's record names it, and drops it otherwise.
- It writes `pi5-status.json` in its state directory: `image_id` (the statement's), `payload` (the digest) and `result`
  (`applied`, `rolled-back`, `refused` or `unreachable`), and `ota-pi5.jsonl`, a line per step. An earlier push's
  `pi5-status.json` is removed once the lock is taken, so a push that cannot write its own leaves none. An error on the
  Orin ends the push at its step by the error's kind: before `activate` an `OSError` (an unreadable `--proc`, a log
  write that fails) is `refused` and any other error is raised to the caller (under the hook, `pi5-error`); after
  `activate` any error is a rollback. ota-lite's status file keeps its three keys and is never
  written by the push. The serial, its address and the fingerprint are never written to a file or a log line: adb's
  messages are not logged, a command line that does not parse is answered with a fixed text, and the fingerprint is read
  on the device only.

What it does not demonstrate:

- An order or an expiry that holds against root on the Pi 5: a root shell over adb writes the slots, the links and
  `accepted` itself, or names any NOW. A record removed or lowered is seen at the next push, not before. When the Orin's
  `pi5-accepted` is lost too, only the expiry limits an older statement.
- Which slot the launcher ran: `applied` means `trial` existed, the marker read 1, `vendor.sdv.ota_slot` named the
  pushed slot and `car_service` answered after the restart, not that the slot's restore was correct (that is the
  payload's own report). Not checked on the device: that `setprop` returns only once the value is set, and that
  `ctl.restart` ends the old payload before the new start.
- That the Pi 5 is reachable through the boards' switch, or that the adb server container runs: the push checks both
  and starts neither.
- A slot verified or switched on the Pi 5 or the AVD: the tests build the verifier with WSL's gcc against a test-only
  shim onto OpenSSL 3. On the Pi 5 the launcher has run and started the vendor copy, functionally: that copy is the
  image's own, and no update was put in.
- adb through the tool image, or that `ctl.restart` works from adb on that build.
  Not checked: that `adb shell -T` through `orin-adb`'s `docker exec -i` carries a file's bytes (`statement.sig` is
  binary) unchanged on that adb version; the device's `verify` checks every byte.
- A security property: the Orin holds root adb to a permissive userdebug build, and the keys are files on the vendor
  image (no secure boot, no hardware root of trust). The files are verified, then run: a change between the two by
  root is not caught.
- Any timing: 60 s is a design bound.

## The Orin's own programs

The broker, the CAN provider, the connector and this updater are no app-class images, and ota-lite does not replace them. They change
together, as one signed set, by a program that is no part of it: [PLATFORM.md](PLATFORM.md). It is set up on no host.

## The Raspberry Pi 4's Linux guest

ota-lite also runs in the Linux guest on the Pi 4 (host role `pi4-linux`, arch `arm64`), where it switches one app
container, `vehicle-view` (`sdv/apps/vehicle-view`: a read-only web page of the cluster feed, v1 and v2), with the rollback and
the journal described above. Nothing in the updater changed for it but the role name: the guest has no GPU and no
registry, takes no scenario, and the image arrives as a `docker save` tar named by `pull.via: tar`.

The files are in `sdv/ota/guest/`; the guest keeps them in `/data/sdv`, its one writable disk, so a change here never
rebuilds the guest's root image. The image's units `sdv-ota.service` and `sdv-databroker.service` run `/data/sdv/ota/run`
and `/data/sdv/databroker/run` when those files exist, so the two scripts below are what is installed under those names;
the units load before `/data` is mounted, so nothing here can be a unit:

| file | what it is |
|---|---|
| `guest_push.py` | run on the build PC: `install` unpacks the updater, the two scripts and the signal file into `/data/sdv` (and syncs), restarts the databroker unit and requires it active, and at the first install gives the guest its key (below); `push` adds an image to the guest's manifest, copies the tar and the manifest (each read back by sha256), leaves the guest's clock alone when `/run/sdv-time/state` reads `orin`, else sets it forward (printing its time before and after; it says which happened), restarts the updater, clears the updater's mark of the last record, writes the request, waits for the updater's log to show that record answered and prints `status.json`; `request` and `status` are the last steps alone. A push needs a release statement, or `--unsigned` on a bench's guest (below). `ssh` and `scp` do the transfer. |
| `ota-run.sh` (installed as `ota/run`) | `ota_lite.py run` at every boot, once a manifest exists (it ends at once with status 0 before that, and `push` restarts the unit); at its start it repairs what a power cut left. Not `unit start`'s transient unit, which is for a board day with an end. |
| `databroker-run.sh` (installed as `databroker/run`) | the pinned KUKSA databroker 0.7.1 as a platform container on the guest's loopback, serving only `vehicle-view/appstate.vss.json`: the app's eight AppState leaves, so the stack's catalogue is not touched. `/data/sdv/vss-auth.env` turns its token check on ([sdv/vssauth](../vssauth/README.md)). |
| `tmpfiles.conf` | the directories of `/data/sdv` and `/run/sdv-local` both scripts create before they start (the status directory included: the updater writes `status.json` into it, and `/run` is empty at every boot). |

The manifest `push` writes lists every image it ever pushed (a rollback target stays listed), one application name, and one
placeholder scenario, `none`, because the manifest schema needs an app entry to name a scenario that exists. No request ever
names it and the guest has no twin-control marker. `push` checks the manifest with `ota_manifest.check` for the role before
it copies anything.

Exit codes of `push` and `request`: 0 applied (the status names the requested image); 1 rolled back or refused (the status
says which); 3 no answer within `REQUEST_WAIT_S` (600 s); 2 a step failed and the message names it; before the copy nothing
has changed, after it the manifest may already list the new image, and the same push can be run again. The wait is on the
updater's log (this record's line, then a status line), not on the status file, so an answer left by an earlier request is
never taken for this one. The guest's clock only goes forward; to put it back by hand: `date -u -s @<epoch>` over ssh, then
`set -a; . /etc/default/fake-hwclock; set +a; fake-hwclock save`.

Nothing removes an old tar or image. The data disk is 6 GiB: after a rollback test, remove the tars no manifest entry needs
(`ssh root@<guest> rm /data/sdv/images/vehicle-view-<version>-<id>.tar`, then `docker rmi <image id>` for the image).

The guest's side this needs from the guest's image: `/etc/default/fake-hwclock` holding `FILE=/data/fake-hwclock.data` (the root is
read-only, and `fake-hwclock save` over ssh does not read the unit's environment), and `RestartSec=10` in both units, so a
failed start is not retried every 100 ms.

Building the app image with no network (`--network=none`): the wheels of the arm64 lock are in a folder, given as the named
build context `wheels`; the lock is unchanged and pip still checks every hash. In WSL, from the repository root:

    docker buildx build --pull=false --network=none --platform linux/arm64 --provenance=false --sbom=false \
        -f sdv/apps/vehicle-view/Dockerfile --build-arg APP_VERSION=1.0.1 --build-arg APP_MODE=run \
        --build-context wheels=<folder of wheels> --output type=docker,dest=vehicle-view-1.0.1.tar sdv

`APP_MODE=broken` makes the image that starts and then fails its health check (the rollback test). Without
`--build-context`, the same command downloads the wheels.

**A signed push.** `push` takes `--statement`, `--signature` and `--public-key`: a release statement for host role `pi4-linux`,
with no `l4t`, `allowed_scenarios` `["none"]`, `ota_lite_min` 1.2.0 or later and the sha256 of `vehicle-view/appstate.vss.json`
as its `vss_generation_digest`. The build PC checks it first. The guest's updater then checks it itself, from
`/data/sdv/statements`, before it touches the running container. The updater switches to no image without a statement (`listed: signed`), from the first push on.

**The guest's key comes with its installation**, not with a push. The first `install` takes one of three words and writes it into
`/data/sdv/keys/word`; without one it is refused:

| word | the guest takes | |
|---|---|---|
| `--release-key KEY.pub.pem` | statements under the release key alone | refused while `release-key.pin` is unset, and for any other key |
| `--test-key KEY.pub.pem` | statements under this test key alone | |
| `--bench` | pushes without a statement alone | for a guest that never drives; refused beside `--hold`, and on a guest that has the car's word |

A later `install` leaves the word as it is or gives the same one. Another key means a new data disk, set up from the start. `push` reads the word first and sends nothing that does not
fit it; the updater reads it at every start (`--key-word`) and refuses a manifest that pins another key, or none. A guest with no word takes no update: one that was set up before the word
existed needs an `install` with it, and then a push whose manifest fits.

A signed switch also needs what every `ota` section asks. The guest's clock must be synchronised to the Orin
(`/run/sdv-time/state` reads `orin`), the `ota-armed` marker must be set, and the vehicle must say that it cannot be driven
(`/run/sdv-local/vehicle.json`) and that it is parked, because this guest serves no speed. **In a vehicle nothing says that yet, so no signed push reaches a guest in a
vehicle**: its own interlock is missing. `install --hold` brings the stand-in's way of the word ([`sdv/cpp/hold`](../cpp/hold/README.md)), and `--held --bench` uses it: the car, made up or
simulated, is then really held. On a bench without a car, with a test statement and a guest that pins no release key, `--bench` writes `bench` into the manifest, copies `vehicle_standin.py` to the guest's `/run`, sets the marker, and runs the
stand-in for the time of the request. The marker, the stand-in and its file go with the answer; a push whose shell was killed leaves them
until the stand-in's time is over, and one whose stand-in was killed too leaves them until the guest's next start (`--bench` refuses until
then). The next signed push without `--bench` takes `bench` out of the manifest. It prevents no driving, so it is never for a guest in a vehicle. `push` says `refused` when one of these is missing.

**An unsigned push** needs `--unsigned --bench` and a guest that was installed with `--bench`: the manifest then says `bench`, and the updater does not ask whether the vehicle is parked. It is never
for a guest in a vehicle. What admits it is that its writer holds the SSH key; the manifest fixes the tar and
the image by sha256. A guest that was pushed to before has a manifest with neither `ota` nor `bench`, which this updater refuses: push again after `install`.
Until then no app runs there after a restart of the updater. `install` comes first there: an older updater refuses the new manifest.

Whoever holds the guest's SSH key is root on it and can write its manifest and its key file. The signature binds the
updater to a release; it does not protect the guest from that key.

The updater's code runs on Python 3.11, Debian 12's: its files use no syntax or standard-library name newer than 3.11 (read
against ruff's 3.11 grammar and a search for the 3.12 additions). The health check needs
`kuksa-client` 0.6.0, which the guest's image carries under `/opt/sdv/py`.

Tests: `tests/test_sdv_ota_guest_push.py` (the push on a stand-in for ssh and scp, the two scripts, the install archive and its unpacking into a re-rooted updater run, and the
request text run by `sh` where there is one) and `tests/test_sdv_vehicle_view.py`.

The install, an update, and a rollback from a broken image have run on the board, functionally. The tests stand in for ssh,
Docker and the databroker. Does not demonstrate: any timing.

## Tests

`tests/test_sdv_ota.py` runs on stand-ins only: Docker, `sudo`, `systemd-run`, `systemctl`, the AppState source and
the clock. In WSL, from the repo root:

    ~/civenv/bin/python -m pytest -q -o addopts= -p no:cacheprovider tests/test_sdv_ota.py

`tests/test_sdv_ota_release.py` holds the release statement and its signer (above).
`tests/test_sdv_ota_lite_release.py` holds the release checks, the statement lookup by sequence, the may-run gate,
the journal, reconcile and the boot unit's installer (under a stand-in root and a stand-in systemctl). In both files,
the tests that sign make their keys in pytest's tmp dir and skip, with the reason named, where openssl lacks Ed25519;
the format, the canonical encoding and every refusal before openssl run without it.
`tests/test_sdv_ota_pi5.py` holds the payload's builder and the push, against a fake adb that logs every call, a fake
docker (the tap's `docker ps`, the adb server's container), a stub `ip` and `/proc` and `/sys/class/net` stand-ins;
`tests/test_sdv_ota_lite_release.py` holds ota-lite's hook and the hand-over against a stand-in push
binary that records its command line, environment and stdin, and the same tests again over `sdv-ota-pi5` itself.
`test_sdv_ota_pi5.py`'s `cppc` tests hold the C++ checks (`otapi5_vectors`) to `release.py`, `pi5_payload.py`, `realpath`
and `ota_manifest.inside`, and run every push test in lockstep over `ota_pi5.py` and the binary's `-test` variant (the
test's clock, the same fakes): the calls with their stdin, the exits, the output, the sleeps and the state directory's
files must be equal. Left out by name are the seven tests that reach inside the Python or its manifest; a speed that
cannot be read is logged under the gRPC code's name; each call's time bound is compared as a constant of the two sources,
not in a run. The `cppc` tests skip
without the binaries of this tree's sources (a failure under `SDVCPP_REQUIRED=1`).
`tests/test_sdv_ota_update.py` holds the user's information, the vehicle's conditions and the statement each host keeps;
`tests/test_sdv_sw_ident.py` runs the readout's shell text by `sh` over stand-ins for the three boards.
`tests/test_sdv_ota_pi5_device.py` builds the verifier with gcc and the shim
`tests/fixtures/ota-pi5/boringssl_shim.c` in pytest's tmp dir (never in the repo) and runs it on slots made there,
and runs the launcher under `sh` with stub `getprop`, `setprop`, `log` and a stub verifier. Both skip on Windows where
they need POSIX; the device tests also skip without gcc, `openssl/evp.h` or an openssl with Ed25519.

## What it does not demonstrate

- Secure OTA: ota-lite checks a signature against a public key file on the host. There is no secure boot and no
  hardware root of trust: the keys are files on hosts. Registry access control is not signing.
- That a manifest-listed image is signed: the manifest admits it.
- A vehicle: the may-run gate reads markers and a simulated speed leaf.
- That a board reboots into a running app: the boot unit is installed only for a board day, and at boot the
  databroker may not be up yet.
- That a signed image passed anything but the gate record it names: `sign` reads that record and never re-runs it.
- A platform, firmware or host rollback: only the app container moves.
- Any timing.
- That a heartbeat is a correct app: it is the app's own report.
- By the tests here, any run against a real Docker, databroker or app: they use stand-ins.
