# sdv/drill: the OTA drill

The drill moves the app container of a running stack through three
versions and two refusals, by the updater (`sdv/ota`), and records what the updater's status says after each step.
The same six steps run on every host; `compare` holds the hosts' sequences against each other. With `--hazard-check`
two more steps put v1 and then 2.0.0 under the moderate-stop replay and read the hazard light, and `gate`
writes the cloud gate's record from that run. Functional only.

## Commands

    drill.py manifest --host-role R --arch amd64|arm64 --transport local-build|tar|ecr --stack-run DIR --out FILE
                      [--pins FILE] [--store-ids FILE] [--tar FILE] [--recording DIR]
    drill.py run      --manifest FILE --state DIR --record DIR --stack-run DIR --sim-python PY --ota-python PY
                      [--via spool|twin] [--cpuset LIST] [--registry-file F] [--docker-config D] [--home D]
                      [--spool-dir D] [--status-dir D] [--sudo PREFIX] [--docker PREFIX] [--step-timeout-s N]
                      [--hazard-check]
    drill.py compare  --host ROLE=DIR [--host ROLE=DIR ...] --out DIR
    drill.py gate     --result R --record NAME --run-id ID --image-id ID --out FILE

    overspeed.py ...  the second app, overspeed-warning: its own section below

    build_drill.py build --arch arm64 [--write-pins] [--out FILE] [--docker PREFIX]
    build_drill.py build --arch amd64 --store-ids FILE [--out FILE] [--docker PREFIX]
    REPO_COMMIT=<commit> build_drill.py save --out DIR/sdv-drill.tar [--docker PREFIX]

Exit status of `drill.py`: 0 when the run's verdict is ok, and with `--hazard-check` its hazard verdict too (or the
hosts compare equal, or `gate` wrote a PASS), 1 when it ran and a verdict is not ok (or they differ, or `gate` wrote a
FAIL), 2 for a refusal: nothing started, or what started was undone (`gate`: nothing written). `manifest` ends with the
status of the updater's `ota_lite.py check` on the file it wrote. Both tools are standard library only (the hosts'
Python 3.12); `drill.py` also loads the connector's `spool.py`, and `build_drill.py` sdv/arm64's `a64scan.py`.

- `manifest` writes one host's manifest: the three versions of `hard-brake-hazard` (class app, each allowed the
  drill's one scenario only), the claim bridge (class platform, by its config digest; the updater never starts it) and
  the stack run's scenario (its staged `in/sigsim.log` and its `ownership.json`, each by path and sha256). arm64's
  images come from `--pins` (default `sdv/drill/drill-images.json`) and the bridge's from images.json's `bridge.arm64`;
  amd64's, the bridge's included, from `--store-ids`, on local-build only. Each app entry's pull is its store ID
  (local-build), its own tar (tar) or `<registry>/sdv-twin/hard-brake-hazard@<manifest digest>` (ecr: the placeholder,
  never a registry host; the digest is the pin's `ecr_manifest_digest` where the pins file holds one, its store ID
  otherwise). The host roles are stack.py's `HOST_ROLES` (`c7g-vm`, the cloud gate's host, among them),
  read at run time; the updater's check judges. A session's
  manifest and tars are never overwritten: an existing `--out`, or a tar already in `drill-tars/`, is refused; so is a
  tar transport whose `--out` directory has a character outside the manifest's path form (`[A-Za-z0-9._/-]`), before any
  tar is written. When the pins (or the store IDs) also hold 2.0.0, hazard v2's release image, a fourth app
  entry follows the three: `app_version` 2.0.0, allowed the same one scenario, pulled as they are (with tar transport
  its own tar in `drill-tars/`, and `--tar` must then list the four). Without 2.0.0 the manifest is the three versions'
  as before, byte for byte. `run`'s six steps never ask for 2.0.0: `run` takes a manifest of the three, or of the three
  and 2.0.0, and runs the same six steps on either; any other app entry is refused.
- `run` drives the six steps against a stack already up (`stack.py up --feed vcan --app external --recorder on`: the caller's, never
  started or stopped here). It starts the updater with `ota_lite.py unit start` (`--cpus` is `--cpuset`; what the
  launcher says is printed line by line to the drill's output, so a refusal has its reason there, and never enters the
  record), plays the stack's staged recording on vcan0 in a loop with the sim venv's `python -m can.player`, waits (at most
  `SPEED_WAIT_S`) for the databroker to hold a speed, without which the updater refuses a switch at `may-run`, writes each
  step's spool record (`--via spool`) or `next-step.json` for the connector to bring through the twin (`--via twin`),
  waits for the updater's answer and reads the status. At the end, whatever happened: the player stopped, `unit stop`,
  `teardown`, and the updater's log and state copied into the record. A player each of whose starts exited non-zero
  never played the recording: that is a problem, and the verdict is not ok.
- `compare` writes `compare.json` from each host's `drill-result.json`: equal only when every host holds the six steps,
  each answered, with the same key. A step missing on a host (a run refused or cut short) or without an answer is a
  difference at that step, even when every host lacks it alike; a record whose steps are not steps 1 to k in order (k
  at most eight) is refused. The hazard check's steps 7 and 8 are never compared, so the six-step records stay comparable.
- `gate` writes the `sdv-ota-gate/1` record (below) from a `--hazard-check` run's `drill-result.json`.
- `build_drill.py build` makes v2, v3 and 2.0.0 on v1, proves each, scans the arm64 ones, and writes the pins (arm64)
  or the store IDs (amd64). `save` writes the save of the pinned arm64 IDs (the three, and 2.0.0 once it is pinned)
  and its sum file for the bare-metal session.

## The second app: `overspeed.py`

    overspeed.py build    --arch arm64|amd64 --app-images FILE [--out FILE] [--docker PREFIX]
    overspeed.py manifest --host-role R --arch amd64|arm64 --transport local-build|ecr --stack-run DIR --out FILE
                          [--app-images FILE] [--pins FILE] [--store-ids FILE] [--recording DIR]
    overspeed.py run      (the options of `drill.py run`, without `--hazard-check`)
    overspeed.py gate     --result R --record NAME --run-id ID --image-id ID --out FILE

It takes `overspeed-warning` through the same updater, on `drill.py`'s own run and record. `drill.py`, its images and its
six steps stay as they are.

| n | asks | expected status after it | while the recording plays |
|---|---|---|---|
| 1 | the hazard app 1.0.0 | hazard 1.0.0, `applied` | |
| 2 | overspeed 1.0.0 | overspeed 1.0.0, `applied` | limit 50, the warning on and off |
| 3 | overspeed 1.1.0 | overspeed 1.1.0, `applied` | limit 30, the warning on and off |
| 4 | overspeed 1.2.0, which exits at once | overspeed 1.1.0, `rolled-back` | limit 30, the warning on and off |
| 5 | the hazard app 1.0.0 | hazard 1.0.0, `applied` | the overspeed app said `stopping` and no warning |

- **One place.** The drill's manifest gives no app a place of its own ([sdv/ota](../ota/README.md)), so one app runs at a time: while the overspeed
  app is installed there is no hazard app. `side_by_side.py` is the drill of the two together: `manifest` makes one manifest of the two
  drills' own, the overspeed app in a place of its own, and `run` updates and rolls back each while the other one's heartbeat has to go on.
- **Only while parked.** The recording must open at a standstill. The drill plays that standstill around each switch and
  writes a step's record only after the databroker's speed reads 0. If it does not, the step is not asked.
- **The signals.** Start the stack with `SDV_APP_SIGNALS=overspeed-warning`; `run` refuses a stack without them. The updater
  itself does not know: it starts the app, reads no heartbeat, and rolls back at the health check's deadline. If the
  stack comes back without the signals while the app is installed, the same check fails and the version before it, or the
  next record, has its turn.
- **The images.** `build` packs the C++ binary that images.json pins and writes the three images' digests to a file outside
  the repo. For arm64 that file also holds the A72 scan's answer, under sdv/arm64's rule: the words it flags in the app's
  binary lie in OpenSSL's constant tables and are listed for exactly these bytes in `arm64.py`'s `REVIEWED`. After a new
  build of the binary the answer is `not clean` until `sdv/arm64/review_tables.py` has made its entry anew. An image that
  is `not clean` does not go to a1.metal, and `overspeed.py` has no tar transport.
- **The pins.** `overspeed-images.json` is the arm64 `build`'s file, committed; `manifest` reads it by default. A new build
  of the images replaces it whole.
- **The gate.** `gate` gives PASS to the pinned 1.0.0 or 1.1.0 from a run on the cloud gate's host role (`c7g-vm`) whose
  two verdicts are ok, and FAIL to anything else: a run on the PC never yields a record a release can be signed on. No
  harness runs this gate yet: `run-ota-drill.sh` knows the hazard app only.
- **The arm64 images on the PC.** The C++ app runs there under emulation. The hazard app's Python does not send its first
  heartbeat before the health check's deadline, so a rehearsal names the hazard app's amd64 image in the pins file.
- **Signed statements.** `overspeed.py` writes `bench` and no `ota` section. A host whose manifest has one accepts a statement only for
  an app its manifest already lists, so its manifest needs one overspeed entry first. A signed release of the app needs
  the gate record of exactly its image.
  Sequences are per kind, not per app: going back to a hazard image that comes by statement needs a newer statement.

## The six steps

| n | asks | expected status after it | refusal step in the log |
|---|---|---|---|
| 1 | image v1 | 1.0.0, scenario null, `applied` | none |
| 2 | image v2 | 1.1.0, null, `applied` | none |
| 3 | image v3 | 1.1.0, null, `rolled-back` | none (a `rollback` event) |
| 4 | the bridge's image (class platform) | 1.1.0, null, `refused` | 5 |
| 5 | an image ID in no entry (a documentation value) | 1.1.0, null, `refused` | 4 |
| 6 | the drill's scenario, no image, no marker | 1.1.0, null, `refused` | 8 |

A step's answer is the first `status` event in the updater's log after the `record` event of that step's record (the
sha256 of its bytes); only then is the status file read. Steps 4 to 6 write the same status bytes, and their events
tell them apart. A step with no answer within `--step-timeout-s` is a problem, and the next step runs.

The hazard app is this drill's example: every step names its version, so the drill does not rest on it being installed. In a
vehicle it is not installed by default ([why](../apps/hard-brake-hazard/README.md)), and a drill leaves none running: its end
stops the updater's unit and tears the app down.

## The hazard check (`run --hazard-check`)

The six steps stay on 1.1.0 and 1.2.0, and 2.0.0 is pinned beside them. With `--hazard-check`, after the six:

| n | asks | expected status after it | refusal step in the log |
|---|---|---|---|
| 7 | image v1 (hazard check) | 1.0.0, null, `applied` | none |
| 8 | image 2.0.0 (hazard check): the manifest's 2.0.0 entry | 2.0.0, null, `applied` | none |

Each is a spool record answered and judged as the six are, and enters the run's verdict as they do. A step that
applied its image is then held until the looped replay has played through once in full after its answer: a start of
the player that began after the hold began and exited 0. The hold is at most two plays of the staged log (the span of
its candump stamps: the play in flight, then a whole one), one player restart and a margin (`HOLD_MARGIN_S`, a design
value). That is a design bound, never a timing. Then two containers' own logs are read through `--docker`:

- the mock provider's (`docker logs -t sdv-stack-mock-provider`): its `Feeding 'Vehicle.Body.Lights.Hazard.IsSignaling'
  with value ...` lines (stack.py's reading of the light) whose dockerd stamp is later than the log's last line when the
  step began. Each is a write the mock was about to make, so every line in that span must be an INFO record
  (replaycheck's rule: a line with no stamp, an empty one too, is not). Step 7's span runs on to step 8's first read
  of the log, so a line v1's container wrote after step 7's read still counts for v1;
- the app container's (`docker logs sdv-ota-app`, the container the updater started for that step): its
  IsHazardRequested, as its `decision` records and its heartbeats publish it, collapsed. Every heartbeat must name the
  step's image.

`drill-result.json` gains `hazard`: `v1` and `v2` (per step: `n`, `image_id`, `applied`, `played_through`,
`hold_bound_s`, `logs_read`, `lights`, `mock_offending`, `requested`, `app_log_other_image`), `verdict` and `why`.
The verdict is ok only when both steps applied, played through, had their logs read clean with every heartbeat their
own, v1's light and requests held no True, and 2.0.0's light and requests each went True and later False. The light
enters only `hazard`, never the run's `verdict`. Refused before anything starts, beside the refusals below: a manifest
without the 2.0.0 entry, a stack whose mock provider is not running, and a staged log with no candump stamp. The
replay is the stack's staged recording: on the gate it is the moderate-stop recording, whose
manifest line carries the marker and which the stack reads with no window judged. Without the flag the run, its
record and its exit status are as before.

## The gate record (`gate`)

`drill.py gate` writes `{gate: "sdv-ota-gate/1", record, run_id, image_id, verdict}` (sdv/ota/release.schema.json's
`gate_record`, the record `sign_release.py sign` reads). It writes PASS only when the run's `verdict` and its
`hazard.verdict` are ok, `hazard.v2` and the run's one step 8 are on the `--image-id` given (step 8 `applied`), and
`--image-id` is the pins' 2.0.0 `config_digest` (drill-images.json). Otherwise it writes FAIL and prints each reason.
The record is checked with `release.gate_record_problems` (sdv/ota/release.py, loaded read-only) before it is
written, and it is created new. Nothing is written, and the exit is 2, for an existing `--out`, an `--out` inside the
repo, a missing `--out` directory, a `--result` (the file or its record directory) that is not a drill record, an
`--image-id` that is not a digest, a record name or run id outside the format, pins that cannot be read, a release.py
(or its schema, or ota_manifest.py) that cannot be loaded, or a write that fails (a part-written `--out` is removed).
It imports release.py with bytecode writing off. The PC rehearsal's amd64 image is not the pins' 2.0.0, so a
rehearsal record is a FAIL by this rule. The statement's `manifest_digest` is not the gate's: it is known only after
the push.

## Refused before anything starts

A stack run that is not up by stack.py's own record of it (its run manifest saying `app: external` and the manifest's
host role, its `up/` directory, its staged recording, its databroker running under its `sdv.stack.run` label); a stack
whose CAN provider is not running (the recording on vcan0 reaches the databroker only through it, and an app without
fresh inputs is degraded, so no health check could pass); no vcan0, one that is down, or one that something else already sends on, such as the
drive of a standing `sdv/vehicle` (`down`, then `up --without drive`); a QEMU that runs (the drill runs without a guest); an `sdv-ota-app`
container; an active unit `ota-lite`; the twin-control marker; a record directory that exists; a state directory with
anything in it; a record already in the spool; a manifest that is not a drill's; `REPO_COMMIT` set to anything but a
commit; a `--sim-python` or `--ota-python` that is not an executable file; what `ota_lite.py unit start` would refuse
only once the record directory is made (an ecr manifest without `--registry-file`, the orin without `--cpuset`); a
`--sudo` prefix that cannot run `cat -- /dev/null` (the updater's log and state are read through it, so every step
would otherwise wait its whole timeout).

## The record

`--record` holds:

- `drill-result.json` (format 1): `host_role`, `arch`, `transport`, `via`, `repo_commit` (`REPO_COMMIT` or null),
  `manifest_sha256`; per step `n`, `asks`, `image_id` (information: it differs by architecture), `app_version` (the
  manifest's for the status's `image_id`; null when null), `scenario`, `result`, `refused_step`, `rollback`,
  `waited_s` (information, never judged), `timed_out`; then `player`, `end`, `verdict` (`ok` when every step equals
  the table and nothing else went wrong) and `problems`; with `--hazard-check`, steps 7 and 8 among the steps and
  `hazard` after `problems`.
- `status-<n>.json`: the status file's bytes after step n (to 8 with `--hazard-check`).
- `ota-lite.jsonl` and `state.json`: the updater's own, read through `--sudo` (they are root's, mode 0600).
- with `--via twin`, `next-step.json`: the last step's number and the record it expected.

It holds no registry host, no credential and no host path.

## The images

- v1: arm64 is images.json's `local.hard-brake-hazard.arm64` pin; amd64 is the PC's own build (`stack.py prepare`).
- v2: v1 plus one layer, `/app/hazard.py` replaced by the app's own file edited on a staged copy in two constants:
  `APP_VERSION` 1.1.0, and `DECEL_OFF_MPS2` 2.5 for 3.0 (the hazard lights stay on until the deceleration falls below
  2.5). Each old text must stand once. Label `org.opencontainers.image.version=1.1.0`. Tag
  `sdv-drill/hard-brake-hazard:1.1.0` (`-arm64` for arm64).
- v3: v2's image with only its entrypoint changed, to one that exits non-zero at once: a new config and manifest over
  v2's layers, loaded with `docker load` (tag `...:1.2.0`). No layer, and its config differs from v2's in the
  entrypoint alone. Its manifest entry says 1.2.0; it never publishes a heartbeat.
- 2.0.0, hazard v2's release image (`sdv/apps/hard-brake-hazard/hazard_v2.py`): v1 plus one layer,
  `/app/hazard.py` replaced by the copy `hazard_v2.stage()` writes into the staged context outside the repo
  (`APP_VERSION` 2.0.0, `DECEL_ON_MPS2` 3.5 for 4.0: hazard_v2's own edits, each line standing once, none written in
  the builder). The Dockerfile is `release.Dockerfile.in` with v1's tag after FROM, label
  `org.opencontainers.image.version=2.0.0`, tag `sdv-drill/hard-brake-hazard:2.0.0` (`-arm64` for arm64). It is built
  after the three, proved from a `docker save` of its ID, held to v1 plus exactly one layer and its label, and scanned
  (arm64). `v2.Dockerfile.in` stays the drill's 1.1.0 unchanged.
- `drill-images.json` pins the arm64 v1 (a copy of images.json's pin, held equal by a test), v2 and v3, each with the
  pair it was made on, and 2.0.0 once its pin is committed as `build --write-pins` wrote it (base: v1's pair; the file's
  other keys and text unchanged). The amd64 images are never pinned. A version may also carry `ecr_manifest_digest`, the
  digest the registry reports after `twinctl push`, which the orchestrator adds when it is not the store's ID;
  `manifest --transport ecr` then pulls by it (`build_drill.py build --write-pins` writes none).
- `save` writes `docker save` of the pinned arm64 IDs (the three, then 2.0.0 when pinned: `check_save` then takes
  exactly the four) and `<tar>.sha256` beside it: `<64 hex>  sdv-drill.tar` and
  `commit <REPO_COMMIT>`. For tar transport `manifest` splits that save into one tar per version beside `--out`
  (`drill-tars/`), since the updater's tar transport loads a tar of one image. The Orin's images go to ECR by
  `twinctl push`, one call per version.

## What it does not demonstrate

Anything on a real stack, updater or host by itself (the tests run on stand-ins); secure OTA (no signing, no secure
boot, no root of trust); a platform or host rollback; that a heartbeat is a correct app (it is the app's own report);
that v2's change shows on the bus or in the twin; with `--via twin`, anything about the twin beyond the connector
having written the record; any timing (`waited_s` is information only).

The gate has passed on a c7g-vm instance, functionally. For 2.0.0 the tests do not show: that the image was built
(they use a stand-in store; the build is a session step) or that it runs; that 2.0.0 is a correct app beyond its
health check and the hazard steps; that the cloud gate passes on any host or that a non-metal c7g runs the stack;
anything on the Orin, the Pi 5 or in the account; a signed release statement or its `manifest_digest` (`build
--write-pins` writes no `ecr_manifest_digest`: the registry's digest is known only after the push); that the real
updater runs the six steps on a manifest that also holds 2.0.0 as it does on three (the tests' updater is a stand-in).

The tests of the hazard check and the gate record do not show: that 2.0.0's lights switch on under the moderate-stop
replay on any real stack (their mock and app logs are stand-ins; the PC rehearsal is a session step); that the
Pi 5 shows the lights, or that the AVD has a UI indicator for them; more than what two containers' own logs
say (a mock's line is a write it was about to make; the databroker is not asked); that the replay is a real drive (it
is sigsim's seed-1 drive with one segment's braking changed; the thresholds are design values and the moderate stop a
simulated vehicle value); any timing (the hold is a design bound, `waited_s` information only); secure OTA (the
signer reads the gate record and never re-runs it). Every number here is a design value, a count or a simulated
vehicle value.

## The gate on an instance

`run-ota-drill.sh` runs the gate when its session gives it `GATE=1` and `RECORDING=<name>`: on `VSS_HOST=c7g-vm`, the
cloud gate's host, where both are required, and on `c7g-metal` as its fallback (refused on `a1-metal`). The harness then
requires 2.0.0 among the pins and a tar of exactly the four, stages `RECORDING` (the bundle's extra recording, checked by
`bundle.py verify --extra-recording`), runs `drill.py run --hazard-check`, and after the stack is down runs `drill.py gate
--image-id <the pins' arm64 2.0.0 config_digest>` into the record's `gate.json`. The record name is `ota-gate-<the repo
tarball's commit, 12 hex>` and the run id `<UTC start>-<role>`. Exit 0 ends the harness DONE; 1 (a FAIL, `gate.json`
kept) and 2 (a refusal, nothing written) end it FAILED at `gate`. Without `GATE=1` the harness runs as before. The
tests (`tests/test_ota_drill_harness.py`) run it against stand-ins: they show nothing about an instance.
