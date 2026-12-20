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
                    [--armed-marker P] [--measurement-marker P] [--l4t-file F] [--vss-gen F] [--openssl EXE]
                    [--ip EXE] [--sys-net DIR]
    ota_lite.py reconcile (run's arguments, without --once) [--wait-databroker S] [--valid-until T] [--check]
    ota_lite.py teardown [--docker PREFIX]
    ota_lite.py reprocess --state DIR
    ota_lite.py unit start (run's arguments) [--cpus LIST] [--python P] | unit stop | unit status

- `check` loads the manifest for `--host-role` and `--arch` and says ok, or why not.
- `run` reconciles (below), then polls the spool every second and acts on each new record; `--once` reads it once,
  acts, and exits.
- `reconcile` brings the journal back in line with Docker and exits: 0 when nothing was needed or an image was
  started, 1 otherwise: `deferred`, `busy` and `expired` touch nothing and exit 1, as the Power loss section's
  outcome table lists. The boot unit runs it. `--check` only checks the arguments as reconcile reads them, with no
  Docker call, and exits 0 or 2; the installer runs it.
- `teardown` stops and removes every container labelled `sdv.ota.app`, prints how many, and exits 0 only when none
  is left.
- `reprocess` clears the processed mark, so the spool's record is processed again.
- `unit start` makes the four directories of the table below with the owners and modes given there, refuses when a
  unit `ota-lite` is active, and runs
  `sudo -n systemd-run --unit=ota-lite --property=Type=exec --property=NoNewPrivileges=yes
  [--property=AllowedCPUs=<cpus>] --collect <python> -B <ota_lite.py> run ...`. `--cpus` is required on `orin`.
- `unit stop` stops the unit and reads it back inactive.
- `unit status` prints the unit's state.

## Files

Every path is an argument; the defaults are these.

| what | path | rule |
|---|---|---|
| spool | `/run/sdv-local/spool/v1/desired.json` | read only here; owner the login, directory 0755 |
| status | `/run/sdv-local/status/v1/status.json` | written only here; root, directory 0755, file 0644 |
| runtime | `/run/sdv-local/ota/` | root, 0700 |
| credentials | `/run/sdv-local/ota/docker/` | the `DOCKER_CONFIG` of every pull; root, 0700 |
| scenario hand-off | `/run/sdv-local/ota/scenario.json` | nothing in the updater reads it |
| twin-control marker | `/run/sdv-local/twin-control` | its existence is the mode |
| scenario lock | `/run/lock/sdv-scenario.lock` | never created by the updater; missing, it refuses every scenario request (step 8) and, with an `ota` section, every switch (may-run) |
| state | the directory `--state` | never `/var/lib`, never in the repo, must exist |
| manifest | `--manifest` | outside the repo |
| registry file | `--registry-file` | outside the repo, mode 0600, root-only on a pulling host; read by `run` only |
| ota-armed marker | `/run/sdv-local/ota-armed` | the owner's, per day; its existence lets a switch run (`ota` manifests only) |
| measurement marker | `/run/sdv-local/measurement` | present while a measurement session runs; refuses every switch (`ota` manifests only) |
| L4T release | `/etc/nv_tegra_release` | read for a statement's `compat.l4t` |
| VSS generation | `--vss-gen` | the stack's generation manifest; no default, and a statement is refused without it |

- The state directory also holds `journal.json` and, once a statement was verified, `release.json` (below).

- The spool: the connector writes it; `sdv/connector/spool.py` is its definition.
- The status: exactly `image_id`, `scenario`, `result` in that order, compact ASCII, at most 256 bytes, written
  through `.status.json.tmp` and a rename. It never carries a cause. None exists before the first record is
  processed. Its `image_id` is read from Docker: the `sdv.ota.image` label of the `sdv-ota-app` that runs, or null
  when none runs. The state is never asked, so a crash between a start and the state's write leaves no false status.
- The credentials directory: no login is made by the updater; whatever put credentials there is outside it.
- The state directory holds `state.json`, `processed` and `ota-lite.jsonl`.
- The manifest's schema is `sdv/ota/manifest.schema.json`: the design notes' manifest form with a few changes. A
  `local-build` pull carries `store_id`, and an `ecr` ref reads `<registry>/sdv-twin/<name>@sha256:...`.
- The registry file is the one `twinctl ecr-config` writes. Its `registry` key is the one place the registry host
  stands on a pulling host. `unit start` runs as the login and never opens it: it refuses a missing file, a
  path inside the repo, a symbolic link, anything but a regular file and a group or other bit, as far as the login
  can look the path up. `run` reads it as root in the unit and refuses before anything starts. So a file the login
  cannot look up is checked only as the unit starts: `unit start` can read the unit back as active before that
  refusal ends it, and `unit status` then says it is not.
- The scenario lock's default is the bridge image's path. The stack's bridge locks its run's own `scenario.lock`,
  bind-mounted there, so `--lock` must name that host file for the lock rule to apply.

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

Then the hour's bound (below). Then the act: get the image (`ecr` pull, `tar` load, or `local-build`); prove its
config digest from a `docker save` stream before the running container is touched; `docker stop -t 10` and remove
the old container; start the new one; run `--after-start` with the container's name appended; check its health; roll
back if the check fails.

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

## The release checks

They apply only when the manifest has an `ota` section; without one, every
rule above holds unchanged, and an image the manifest lacks is refused at step 4.

    "ota": { "statements": { "via": "ecr" } | { "via": "dir", "path": "<path>" },
             "release_key": { "pub": "<path>", "pin": "sha256:<64 hex>" },
             "test_key":    { "pub": "<path>", "pin": "sha256:<64 hex>" } }

At least one key is required. The loader refuses one pin or one public key file for both keys. A pin is
`release.key_pin`'s value (`sign_release.py pin`).

Admission: an image is app-class when the manifest lists it, or when its statement verifies under the
pinned key. For an image the manifest lacks, at step 4, first refusal wins:

1. `statement`:
   - The statement is fetched. With the `ecr` source the statement is the next one: `sdv-twin/releases:rel-NNNN` (a
     test-statement day's `test-NNNN`), NNNN the spent sequence of the manifest's kind + 1, in at least four digits. A
     rollback is such a statement naming the older image. The kind is release when the `ota` section pins
     `release_key`, else test (a test-statement day's manifest pins only the test key); a manifest that pins both looks up
     release only, and that day's test statements come by the `dir` source. ota-lite runs
     `docker pull <registry>/sdv-twin/releases:<that tag>` with the credentials directory, then reads
     `statement.json` and `statement.sig` from the image's layers in its save stream. No other tag is tried: an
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
   - `compat.ota_lite_min` is at most `OTA_LITE_VERSION` (1.1.0).
3. `anti-rollback`: a statement is held to its own kind's installed sequence, release or test, since the signer
   keeps one ledger per key and kind. A `sequence` below that one is refused, and so is that sequence for another
   image. A test statement is refused while a release is installed and the manifest pins the release key. So a
   release-day manifest pins no `test_key`, and a test-statement day's pins only the test key; a release is never refused
   by a test statement's sequence. A rollback is a fresh statement: a higher sequence that names the older image,
   signed as the ledger's highest + 1 and pushed under its own tag.

The image is then pulled from `<registry>/sdv-twin/<app>@<manifest_digest>` and proved like any `ecr` image. Every
refusal above comes before any pull of the app. A pulled statement image stays in the store: nothing here removes
it. The installed sequence of the statement's kind rises only when the image passed its check, at its switch or
when reconcile starts it after a cut. A verified statement the board acted on spends its sequence:
refused at `compat` or `anti-rollback`, or its image started, at its switch or when reconcile starts it after a
cut, whether it passed or was rolled back after its check. A statement that fails to verify, names another image
or is absent spends nothing. A statement that fails only on `not_after` (its signature, key, kind, sequence, image
and app all good) spends its sequence, so the `ecr` lookup moves to the next tag, and its image is never applied.
The spent sequence moves only the `ecr` lookup: with `dir` a statement is found by its image, and
anti-rollback alone (the installed sequence) decides.
`release.json` (version 3) keeps for
each kind the installed sequence and its image, and apart from it the spent sequence, plus each statement-admitted
image the state still names and each kind's installed image, with its sequence and kind, so a rollback, a
reconcile or a record naming the installed image can start it without its statement. A version 2 file, from
before the lookup by sequence, reads as spent = installed.
A board whose state is new looks up `rel-0001` (`test-0001`) and takes every statement in order.

The may-run gate. In an `ota` manifest, every switch passes these checks, after steps 6 to 8 and before the hour's
bound. A manifest image passes them too. Each refusal is at step `may-run`:

- the ota-armed marker exists;
- the vehicle is parked: `Vehicle.Speed` reads 0 through the health check's source, and a value that cannot be read
  is not parked;
- the scenario lock is free (taken, and held through the act);
- no measurement marker exists (a dangling link counts).

A record for the image that already runs needs no gate. A record refused at `may-run` is not retried when the
condition clears: run `reprocess`, or select again.

The Pi 5's push. With the
manifest's `pi5` section, ota-lite pushes the Pi 5's payload after the record's status is written, only when that write
succeeded, the record switched to an image a statement admitted in this record and the switch returned `applied`, the
statement is a test statement naming exactly one companion, and its sequence is above its kind's installed sequence as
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
`check`. ota-lite never pushes again on its own: one push at most per record, no retry; a push that ended `unreachable`
or `refused` is made again by hand (`sdv-ota-pi5 push --serial-file`), run as root with ota-lite's own
`--state`, so the lock and `pi5-status.json` are the push's (a push given another state directory is not held off by
its lock), and `reprocess` is a new record.
ota-lite's log gets one line `{"event": "pi5", "image_id", "payload", "result"}`; `status.json` keeps its three keys and
the Orin's result, so the cloud does not see the Pi 5's outcome until the connector carries it. An exception in the
hook is logged as `pi5-error` with its kind only, and polling goes on. A test statement with companions and no `pi5`
section logs one `pi5-skip` line.

## Power loss: the journal and reconcile

Every switch writes `journal.json` before it stops the old container: `state` `switching`, the new image as
`current`, the rollback target as `rollback`. The file is synced, renamed into place, and the directory synced.
When the act ends, the journal is settled to the state's current and previous images.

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
  source, is no answer; a read that returns, values or none, is an answer. It probes again every 5 s up to
  `--wait-databroker` seconds (the boot unit's; 0, `run`'s, is the one probe). No answer: it ends `deferred`. The
  leaves are those of the first candidate it would start (an app-class entry whose image is in the store). A source
  whose read raised is closed, and the next probe opens a new one.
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
  existing status file gets Docker's `image_id` and keeps its result, and none is written where none exists. In the
  same way a pending result is written as it was, with whichever image Docker runs then: the rollback target's when
  the journal's current fails its check, none when nothing could be started.
- Reconcile is outside the may-run gate: at boot `/run` holds no ota-armed marker, and the databroker may not
  answer the speed.
- So after `teardown`, the next `run` or `unit start` starts the journal's current image again, unless a
  measurement is marked.

Its outcomes, and what each leaves:

| outcome | exit | what it leaves |
|---|---|---|
| `no-journal`, `running` | 0 | nothing touched (`running` writes a pending status) |
| `started` | 0 | the image started and checked; the journal settled |
| `measurement` | 1 | nothing touched, the journal kept |
| `stuck` | 1 | an `sdv-ota-app` that cannot be removed; nothing started, the journal kept |
| `bounds` | 1 | the hour's bound reached; the journal kept |
| `failed` | 1 | every check failed; the journal kept for the next start |
| `none` | 1 | nothing could be started; the journal settled with none |
| `expired` | 1 | past `--valid-until`: nothing touched, no status, the journal kept |
| `busy` | 1 | another reconcile holds the lock, or the lock cannot be opened (a root-made `reconcile.lock` read by a login): nothing touched, no status, the journal kept; `run` keeps retrying until the file is fixed |
| `deferred` | 1 | the databroker did not answer: nothing removed or started, no start counted, no status, the journal kept |

`run` takes no `--wait-databroker` and no `--valid-until`. While its reconcile ends `deferred` or `busy`, it
reconciles again at each poll and processes no spool record; after any other outcome it never reconciles again (a
`failed` reconcile already spent its starts). `unit start` is refused while the installed boot unit is `active` or
`activating`, naming it.

The boot unit is `ota-reconcile.service`, `Type=exec` after `docker.service`, so the boot is not
held while it waits, with `RuntimeMaxSec=1200` (900 s of wait, two 30 s checks and Docker's calls; design values) and
no `Restart=`: one attempt per boot. It runs `ota_lite.py reconcile` only, from `/etc/sdv-local/ota-reconcile.env`.
It never starts the stack: the databroker is started by hand after boot, within the wait, and the unit then finishes
the recovery. It has `Requisite=docker.service`, so it never starts Docker itself; where Docker does not start at boot
the unit fails and reconcile waits for `unit start`. The drop-in `ota-reconcile.service.d/cpus.conf` sets
`AllowedCPUs=` to `--cpuset`, so ota-lite, its check and the app run on that list. Read its result after it exits:
`systemctl show -p ActiveState,Result,ExecMainStatus` (`inactive`, `success`, 0; a `deferred` or `expired` exit 1
reads `failed`). `install-reconcile.sh` installs it for a board day and removes it at the day's end:

    sudo install-reconcile.sh install --python <venv python> -- --manifest M --host-role orin --arch arm64 --state DIR
      --cpuset LIST --vss-gen G --registry-file R --home <the login's home> --wait-databroker 900
      --valid-until <the day's end, UTC>
    sudo install-reconcile.sh remove

(one line on the board). `--home` is given because the installer's check and the unit run as root.

- It refuses, before it writes anything: a relative `--python`; an argument with white space, `$`, `%` or a quote;
  a subcommand among the arguments; arguments without `--manifest`, `--host-role`, `--arch`, `--state`,
  `--wait-databroker` and `--valid-until` (and `--cpuset` with `--host-role orin`); `--check` or `--once` among
  them; an option word that is not one of the unit's in full (no abbreviation, no `--name=value`), which refuses
  `--spool-dir`, `--status-dir`, `--runtime-dir`, `--docker-config`, `--marker`, `--lock`, `--armed-marker`,
  `--measurement-marker` (absent at boot; the unit never reads the spool or pulls) and `--after-start`; a path the
  unit reads at boot (`--manifest`, `--state`, `--vss-gen`, `--registry-file`, `--l4t-file`, `--home`, the
  `--python`, `ota_lite.py`'s directory) that is relative or lies under `/run`, `/tmp`, `/dev/shm` or `/var/tmp`,
  with its links resolved or with only its directory's (a link lying there goes at a reboot wherever it points), and
  `--docker`, `--openssl`, `--ip` or `--sys-net` given as an absolute path that lies there; a `--wait-databroker` that is not whole seconds from 0 to 900; a `--valid-until` not
  of the form `YYYY-MM-DDTHH:MM:SSZ`, in the past or more than 24 h ahead; and arguments that
  `<python> ota_lite.py reconcile --check` refuses, as the unit would at every boot.
- It does not start the unit.
- `remove` stops the unit first and reads it back: still running, it removes nothing and exits 1. Then it disables
  it and removes the unit, the env file and the drop-in.
- Installing it on a board is a board deployment, approved on its own. A leftover unit found right after a boot is
  one still waiting for a databroker: every board day starts by removing it.
- `--valid-until` is held to the board's clock, which this does not check.

## The start

    docker run -d --name sdv-ota-app --label sdv.ota.app=<name> --label sdv.ota.image=<image_id>
      <COMMON exactly as stack.COMMON> [--cpuset-cpus <cpuset>]
      --network host --read-only --tmpfs /out:rw,nosuid,nodev,noexec,size=16m
      -e APP_IMAGE_ID=<image_id> -e KUKSA_ADDRESS=127.0.0.1:55555 -e HBH_LOG=/out/hard-brake-hazard.jsonl
      --restart no <proved reference>

`COMMON` is equal to `sdv/stack/stack.py`'s (a test holds it). `--cpuset-cpus` is given exactly when the updater has
a cpuset. No other flag, mount or variable: never `docker.sock`, `--privileged`, a host mount or `--user`. The image
is run by the reference whose config digest was proved, and `APP_IMAGE_ID` is the config digest.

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

## Bounds

At most 12 container starts in any hour, rollbacks included: a record needs room for its own start and, when
it has a rollback target, a rollback's. One pull of the app per record, and with the `ecr` statement source one
pull of its statement before it. No retry: the processed mark is written before the act.

## The log

`ota-lite.jsonl` in the state directory holds each record, each refusal by step and reason, and each pull, load,
proof, stop, start, after-start, check, rollback, hand-off and status. It never holds a registry host, a credential,
docker's error text from a command that names the registry, or a value of the names file. The state keeps an `ecr`
reference with `<registry>` in it. The log is appended to without following a symbolic link. A link, or anything
but a regular file, at its path stops the updater.

## The release statement and its signer

A release statement is the owner's signed word that one app-class image may run
on the Orin: `release.py` holds its format, its canonical encoding and the Ed25519 sign and verify functions, and
`sign_release.py` is the signer the owner runs on the PC. ota-lite checks statements with `release.verify`
("The release checks" above).

    sign_release.py sign --statement S --key K --ledger L --out DIR [--gate G] [--test] [--release-pub R]
    sign_release.py verify --statement S --signature SIG --pub P [--pin sha256:...] [--allow-test]
    sign_release.py pin --pub P [--private]

- The format is `release.schema.json`: `statement` (`sdv-ota-release/1`), `app`, `version`, `image_id` (the config
  digest), `manifest_digest`, `arch` (arm64), `host_role` (orin), `compat` (`l4t`, `vss_generation_digest`,
  `ota_lite_min`), `allowed_scenarios`, `sequence`, `cloud_gate` (`record`, `run_id`), `companions` (Pi 5 payload
  digests) and `not_after` (a UTC time to the second). A mechanism test's statement says `test: true` and names no
  gate; `release.verify` refuses it unless the caller allows test statements.
- A release carries no companions. The gate record names one `image_id`, the app's, so a payload digest in a
  release would be signed with no gate of its own; the Pi 5 payload joins a release only once its own cloud gate
  exists, and the format then gains a gate per companion. A test statement may carry companions.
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
  is created new, never written over. If a write fails after the append, the refusal says the sequence is spent: the
  next statement takes the next one. No statement can be signed under the lost sequence, so with the `ecr` source the
  board stops at its tag; the way past is the next statement by the `dir` source (acted on, it spends its sequence, and
  the `ecr` lookup goes on from there). Push every signed statement before the next is signed. `<ledger>.lock` stays
  beside the ledger, also after a refusal; it holds no data. Sign from one side only (Windows or WSL): the two locks
  do not see each other.
- The release key signs no test statement. `--test` needs `--release-pub R`, the release key's public key, and
  `sign` refuses when the signing key is R's key. For a release, `--release-pub` is optional; when given, the
  signing key must be R's key.
- It writes `statement.json` (the canonical bytes) and `statement.sig` (64 raw bytes) into DIR, which must exist
  and lie outside the repo. The key, the ledger and DIR are refused inside any git work tree (any directory above
  them holding `.git`), not only inside this checkout.
- openssl does the signing: `pkeyutl -sign/-verify -rawin` (OpenSSL 3.0 or later: 1.1.1's `pkeyutl` has no
  `-rawin`), called with an argument list, never a shell. The message goes through a file in a private temp
  directory, removed after; no key is ever written there.
- `pin` prints `sha256:` and the sha256 of the public key's DER: the value a board pins.

The key. Nothing here makes one: the owner makes the release key by hand on the PC, in a directory outside
the repo (`<keydir>` below), never in the repo, a temp directory or AWS:

    openssl genpkey -algorithm ed25519 -out <keydir>/ota-keys/release-ed25519.pem
    openssl pkey -in <keydir>/ota-keys/release-ed25519.pem -pubout -out <keydir>/ota-keys/release-ed25519.pub.pem

Only the public key goes to the boards, from the PC. `sign` refuses a key inside the repo, a link, anything but a
regular file, and a release key under a temp directory. On POSIX it also refuses a key with any group or other
bit. On Windows it cannot read the ACL, so that check is skipped. Under WSL, `/mnt/e` without the `metadata` mount
option shows every file as 0777, so a key there is always refused. Sign from Windows, or from a WSL path with
mode 0600. A test key is made the same way, wherever the test wants it, and signs only `--test` statements with
its own ledger.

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
  `ota_lite.py` (1.1.0).
- `arch` and `host_role` name the target (arm64, orin), never the host a rehearsal runs on: a rehearsal's stand-ins
  answer arm64 and orin, so its statements stay in the format.
- A rollback is a fresh statement: the ledger's highest + 1, naming the older `image_id`,
  signed with that image's own gate record (a PASS for that `image_id`). There is no separate rollback form, and
  anti-rollback stays "refuse a `sequence` below the installed one".

## The Pi 5's payload and its push

The Pi 5 gets a user-space payload, never a system
image, pushed by the Orin over adb into one of two slots and started by a launcher on the vendor image. The
Pi 5's side and the Orin's push are a tool of their own; ota-lite's hook calls the push after a test
statement with one companion is applied (The release checks, above), and the manifest's `pi5` section says how. The payload
reaches the Orin as a directory copied from the PC with the deploy set, under `<pi5.payloads>/<64 hex of its digest>`:
there is no ECR transport of the payload yet. The manifest's `pi5` section names the serial file, the
adb, the payload directory and the push binary with its sha256 (64 hex, no prefix; a digest, not a path); the manifest
holds no LAN address:

    "pi5": {"serial_file": "/etc/sdv-local/pi5-serial", "adb": "<the deploy set>/orin-adb", "payloads": "~/sdv-ota/pi5",
            "push": "<the deploy set>/sdv-ota-pi5", "push_sha256": "<64 hex>"}

Each is a path of the manifest's form. The loader refuses a `pi5` section with no `ota.test_key` (only a test statement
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
    sdv-ota-pi5 push --statement FILE --payload DIR (--serial HOST:PORT | --serial-file F) --adb PATH --state DIR
                    --test-key PUB --test-key-pin HEX --repo DIR [--armed F] [--measurement F] [--kuksa HOST:PORT]
                    [--docker EXE [--docker-word W]...] [--proc DIR] [--ip EXE] [--sys-net DIR] [--home D] [--adb-image ID]
    sdv-ota-pi5 push-verified ...   (ota-lite's hook only: the statement and signature from stdin's frame)

`sdv-ota-pi5` ports `ota_pi5.py push` (the reference, kept and tested unchanged; the tests hold the binary to it, below)
with these differences: it reads the test key and its pin from the command line (`--test-key`, `--test-key-pin`),
never the manifest, and the adb image's ID from `--adb-image`; docker is one absolute program and its other words
`--docker-word`; each option and its value are two words (no `--option=value`, which `ota_pi5.py` takes from
argparse); its lines start `sdv-ota-pi5:`; "inside the repo" is `ota_manifest.inside(path, --repo)`; it accepts a PEM or
DER public key and loads no OpenSSL config. Its JSON reader is stricter than `json.loads` (NaN, Infinity, integers
outside int64, lone surrogates, nesting over 64): such a statement is refused as "not JSON" at the first parse where the
Python refuses it later, and a statement outside the format gets one fixed text; those cases are compared by outcome and
step only, not by the text.

- **The payload** is a directory of `payload.lst` and the files it names, nothing else. `payload.lst` is ASCII, LF
  only, its lines in this order: `sdv-pi5-payload/1`; one `fingerprint <prefix>` (the prefix of
  `ro.build.fingerprint` it needs); zero or more `vhal 0x<8 hex>`, ascending (the VHAL rows it needs); one or more
  `file <64 hex sha256> <name>`, names ascending, of `[A-Za-z0-9._-]` with no leading dot; one `run <name>` naming a
  listed file. Bounds (design values): 16 files, 1 MiB each, 64 KiB for the list. The companion digest is the sha256
  of `payload.lst`'s bytes, so the statement's one signature covers every file.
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
    prints the `vhal` rows.
  - `activate SLOT FINGERPRINT` runs `verify` itself first and refuses while `pending` exists. Then, each step followed
    by an fsync of the directory: a stale `trial` is removed; `previous` is pointed at the old target (with none, a
    `previous` naming SLOT is removed); `pending` is written; `current` is pointed at SLOT; each by `rename(2)` of a new
    name over the old one. A stop after any step leaves `current` on the old target, so the unconfirmed slot never
    becomes current without its trial.
  - `confirm` (only for a pending slot that is current) removes `trial`, then `pending`. `rollback` moves `current`
    only when it names the pending slot: back to `previous`'s slot, or removed when there is no other; a `current` that
    still names the old target (activate stopped before it) stays. Then it removes `trial` and `pending`. With nothing
    pending it removes a stray `trial` only.
- **The launcher**, `pi5/sdv-ota-launch.sh`, started by `pi5/init.sdv_ota_launch.rc` (service
  `vendor.sdv_ota_launch`, root, `seclabel u:r:shell:s0` under permissive SELinux) on `sys.boot_completed=1`. With
  `pending` and `trial` both present it runs `rollback` first; with `pending` alone it writes `trial`. It runs the
  first of `current`, `previous` that `verify` passes, else the vendor copy `/vendor/bin/car_units_persist.sh`, and
  logs which one under the tag `sdv_ota_launch`. At its top, before it writes `trial`, it sets
  `vendor.sdv.units_restored` to 0 and `vendor.sdv.ota_slot` to `none`; just before it execs a payload it sets
  `vendor.sdv.ota_slot` to the slot, or to `vendor` for the vendor copy. So `trial` present, the marker
  1 and the pushed slot named can come only from a payload this start exec'd from that slot. It is the only launcher on
  the image: `init.car_units_persist.rc` is never installed beside it.
- **The push**, run on the Orin with the AAOS bridge's `orin-adb` as `--adb` (adb is never installed on L4T), holds the lock
  `ota-pi5.lock` in its state directory (an exclusive `flock`, not waiting, opened without following a link) from its
  first check to its status write: a second push while it is held is refused at `lock` with no adb call and no status
  written over the first's. Then, in order, the first refusal wins:
  0. with `--serial-file` (the hook's way) the serial file is read and checked (above);
  1. the Orin's own checks: the statement verifies by `release.py` under the test key the manifest pins (a release
     statement is refused: the payload joins no release), and the payload's digest is one of its companions;
  2. may it run: the `ota-armed` marker and the vehicle parked, by ota-lite's own gate; no measurement session marked
     (ota-lite's measurement marker); the bridge's sink idle: no running container labelled `sdv.aaos.tap` and no
     `vhal_sink.py` process (a process table that cannot be read refuses);
  3. the adb server and the route, before any adb call, by `sdv/aaos/vhal_orin.py`'s own functions (read only): the
     `sdv-aaos-adb` container must run (else `unreachable`), from the adb image's pinned ID in `adb_image.json` (the
     check `vhal_orin` makes of a server it reuses; while the pin is unset, or for another image, `refused`); the route
     to the serial's address must be one on-link unicast route through a wired interface (never the Wi-Fi, never a
     gateway) and nothing may listen on 5037 beyond loopback (else `refused` at `device`, the serial and its address
     taken out of the reason, and a docker query that fails named by its exit status only). Nothing in the push starts
     the `sdv-aaos-adb` container, and `vhal_orin.py` has no server-only start: its one command starts the server,
     the sink and the tap together (and removes a server it started when the sink ends), while the push needs the server
     running and the sink idle. So the run on the device starts the server apart from `vhal_orin.py`'s launcher, by the
     `docker run` line of its docstring with the adb image's pinned ID (`vhal_orin.py` reuses and leaves a server it did
     not start), authorises that server's fresh adb key on the Pi 5, and keeps the bridge (`vhal_orin.py`) stopped from
     before the record until `pi5-status.json` is written. Then, on every push, `vendor.sdv.ota_slot` is polled (as
     below) until the launcher names the slot it exec'd, so a launcher start still to come after the boot or after an
     earlier push's closing restart (whose rollback sets it to `none`) is past its pending check before the push reads
     `pending`. Then a `pending` left by an earlier push (one that ended `unreachable`, or a stop) is rolled back and
     the launcher restarted first, `vendor.sdv.ota_slot` set to `none` before that restart and polled (every 2 s, within
     60 s) until the launcher names the slot it exec'd, so that start is past its pending check before `activate` writes
     `pending`; so the slot `previous` names is never emptied while a trial is pending; then the inactive slot (the one
     `current` does not name; `a` when none) is emptied, after `previous` is removed and synced when it names that slot
     (a refused activate never leaves `previous` naming a refilled, unconfirmed slot), and written: each file as `adb
     shell -T 'cat > PATH'` with the bytes the Orin checked on stdin, since `orin-adb` runs adb in a container that sees
     no path of the Orin's. A write that fails is `unreachable` when `adb get-state` then no longer answers `device`,
     else `refused`. `verify` runs on the device with `$(getprop ro.build.fingerprint)`; each printed row answers a `cmd
     car_service get-property-value`;
  4. `activate` (a refused activate is followed by `rollback`); the marker set to 0 by the push too, then
     `setprop ctl.restart vendor.sdv_ota_launch`;
  5. confirmation within 60 s (a design value; polled every 2 s) by one device line, `[ -e /data/vendor/sdv-ota/trial ]
     && getprop vendor.sdv.units_restored && getprop vendor.sdv.ota_slot`: `trial` exists, the marker reads 1 and the
     ran slot is the pushed one, and `car_service` answers a get of the first listed row; then
     `confirm`. Otherwise `rollback`, `vendor.sdv.ota_slot` set to `none` and a restart.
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

- No anti-rollback on the Pi 5: its verifier reads no `sequence`, so an older signed payload can be pushed again. It
  reads no `not_after` either: a lapsed signed test statement still verifies on the Pi 5 at every start (the Orin's
  `release.verify` reads it at push time).
- Which slot the launcher ran: `applied` means `trial` existed, the marker read 1, `vendor.sdv.ota_slot` named the
  pushed slot and `car_service` answered after the restart, not that the slot's restore was correct (that is the
  payload's own report). Not checked on the device: that `setprop` returns only once the value is set, and that
  `ctl.restart` ends the old payload before the new start.
- That the Pi 5 is reachable through the boards' switch, or that the adb server container runs: the push checks both
  and starts neither.
- A slot verified or switched on the Pi 5 or the AVD: the tests build the verifier with WSL's gcc against a test-only
  shim onto OpenSSL 3. On the Pi 5 the launcher has run and started the vendor copy, functionally.
- adb through the tool image, or that `ctl.restart` works from adb on that build.
  Not checked: that `adb shell -T` through `orin-adb`'s `docker exec -i` carries a file's bytes (`statement.sig` is
  binary) unchanged on that adb version; the device's `verify` checks every byte.
- A security property: the Orin holds root adb to a permissive userdebug build, and the keys are files on the vendor
  image (no secure boot, no hardware root of trust). The files are verified, then run: a change between the two by
  root is not caught.
- Any timing: 60 s is a design bound.

## The Raspberry Pi 4's Linux guest

ota-lite also runs in the Linux guest on the Pi 4 (host role `pi4-linux`, arch `arm64`), where it switches one app
container, `vehicle-view` (`sdv/apps/vehicle-view`: a read-only web page of the cluster feed, v1 and v2), with the rollback and
the journal described above. Nothing in the updater changed for it but the role name: the guest has no GPU and no
registry, takes no `ota` section and no scenario, and the image arrives as a `docker save` tar named by `pull.via: tar`.

The files are in `sdv/ota/guest/`; the guest keeps them in `/data/sdv`, its one writable disk, so a change here never
rebuilds the guest's root image. The image's units `sdv-ota.service` and `sdv-databroker.service` run `/data/sdv/ota/run`
and `/data/sdv/databroker/run` when those files exist, so the two scripts below are what is installed under those names;
the units load before `/data` is mounted, so nothing here can be a unit:

| file | what it is |
|---|---|
| `guest_push.py` | run on the build PC: `install` unpacks the updater, the two scripts and the signal file into `/data/sdv` (and syncs), restarts the databroker unit and requires it active; `push` adds an image to the guest's manifest, copies the tar and the manifest (each read back by sha256), leaves the guest's clock alone when `/run/sdv-time/state` reads `orin`, else sets it forward (printing its time before and after; it says which happened), restarts the updater, clears the updater's mark of the last record, writes the request, waits for the updater's log to show that record answered and prints `status.json`; `request` and `status` are the last steps alone. `ssh` and `scp` do the transfer. |
| `ota-run.sh` (installed as `ota/run`) | `ota_lite.py run` at every boot, once a manifest exists (it ends at once with status 0 before that, and `push` restarts the unit); at its start it repairs what a power cut left. Not `unit start`'s transient unit, which is for a board day with an end. |
| `databroker-run.sh` (installed as `databroker/run`) | the pinned KUKSA databroker 0.7.1 as a platform container on the guest's loopback, serving only `vehicle-view/appstate.vss.json`: the app's eight AppState leaves, so the stack's catalogue is not touched. |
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

The update is **not signed**. What admits it is that its writer holds the SSH key to the guest; the manifest then fixes each
tar and image by sha256, and the updater proves the image's config digest before it touches the running container. Signed
updates need four changes to ota-lite (the statement's host role is `orin` only, it demands an L4T version, its image comes
from the cloud registry, and the switch reads `Vehicle.Speed` as 0) and belong with the cloud source.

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
binary that records its command line, environment and stdin, and the H tests again over `sdv-ota-pi5` itself.
`test_sdv_ota_pi5.py`'s `cppc` tests hold the C++ checks (`otapi5_vectors`) to `release.py`, `pi5_payload.py`, `realpath`
and `ota_manifest.inside`, and run every push test in lockstep over `ota_pi5.py` and the binary's `-test` variant (the
test's clock, the same fakes): the calls with their stdin, the exits, the output, the sleeps and the state directory's
files must be equal. Left out by name are the seven tests that reach inside the Python or its manifest; a speed that
cannot be read is logged under the gRPC code's name; each call's time bound is compared as a constant of the two sources,
not in a run. The `cppc` tests skip
without the binaries of this tree's sources (a failure under `SDVCPP_REQUIRED=1`).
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
