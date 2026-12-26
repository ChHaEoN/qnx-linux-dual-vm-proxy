#!/usr/bin/env python3
"""ota_lite.py -- the updater ota-lite: switches the app container on a spool record and reports the outcome (sdv/ota).

Standard library only, but for the health check's source (ota_kuksa.py, kuksa-client
0.6.0 from the app's locks), which only `run` loads. It runs as a transient systemd unit, the only
holder of Docker control on the host; it acts on app-class entries of the host's manifest only, and never on a
platform image, its own unit, the guest's image or the manifest itself.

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

THE INTERFACES
  spool    SPOOL_DIR/desired.json, the connector's two-field record (sdv/connector/spool.py is its writer and its
           definition); read here, never written.
  status   STATUS_DIR/status.json, written here only, by write_status(): exactly {"image_id", "scenario", "result"} in
           that order, compact, ASCII, at most 256 bytes, through .status.json.tmp and a rename, mode 0644. image_id is
           the config digest of the app container running when it was written, read from that container's own
           sdv.ota.image label (Docker's truth, never the state; null when none runs); scenario the one last accepted;
           result the outcome of the latest record processed: applied, rolled-back or refused. It never carries a
           cause. No status file exists before the first record is processed.
           STATUS_DIR/pi5-status.json, beside it, written here only, after the hand-over to the Pi 5 (below) ended:
           exactly {"image_id", "result"}, the release's image and the push's result as the `pi5` log line has it
           (applied, rolled-back, refused, unreachable), the same way. A hand-over that ended as `pi5-error` removes
           it, so the file never names an outcome that is not known; a record with no hand-over leaves it as it is,
           and it names its own image. The connector reads it for the cloud (sdv/connector/status.py). A push made
           by hand does not write it. A write that fails removes the earlier file too: it never names another
           hand-over's end.
           Both records are under /run, which a reboot empties. What they last said is kept in the state directory
           (status-kept.json: the last status written, its image with its result, and the Pi 5's record or null),
           and `run`'s start, after its reconcile, writes again the one that is missing: status.json with the kept
           result and the scenario of the state, and only when the image Docker shows now is the kept one (null with
           null included), so a result is never put beside an image it was not written for; pi5-status.json as it
           was kept. A record that is there is left alone, so
           a restart without a reboot changes nothing. `run` and `reconcile` refuse a --status-dir that is the state
           directory, or lies in it or around it: the push's own pi5-status.json lives in the state directory.
  start    app_run_argv(): the argv from `run` on (the Docker prefix goes in front), COMMON equal to
           sdv/stack/stack.py's (a test holds them equal), the image run by the reference whose config digest was
           proved, APP_IMAGE_ID the config digest.
  tokens   --vss-auth DIR (default SDV_VSS_AUTH, else none: as before) names the deployment sdv/vssauth/vss_auth.py made.
           The app then starts under the deployment's token_run.py with its own token's directory mounted and no other's;
           the health check and the Pi 5's push read with ota-lite's. Refused before anything starts when a token of
           ota-lite's or of a manifest app's is missing, ends within TOKEN_MARGIN_S, or --kuksa is not on loopback. The ends
           are read again before a record's switch (refused at `tokens`) and before a reconcile's (deferred): nothing is
           stopped or started, so a token that ran out never makes a good image count as failed. `reconcile` judges the ends
           there only, once the databroker answers: at a boot the tokens may have ended while the host was off, and
           sdv/vehicle renews them before it starts the databroker.
  paths    SPOOL_DIR, STATUS_DIR, RUNTIME_DIR, DOCKER_CONFIG_DIR, TWIN_CONTROL_MARKER; each is an argument.

ONE RECORD (first refusal wins)
  1  at most 256 bytes (257 are read; the 257th refuses); a symbolic link or anything but a regular file is refused;
  2  UTF-8 JSON, one object, no duplicate key;            3  spool.py's rules: exactly two fields, their forms, not
  both null;  4  a non-null image_id is a container entry;  5  of class app;  6  a non-null scenario is defined;
  7  the pair (the new image or the one Docker runs, the new or current scenario) is in that image's
     allowed_scenarios;
  8  a scenario request needs the twin-control marker (without it every scenario request is refused) and then a
     free scenario lock (a non-blocking flock on --lock, held through the act; the file is never created here);
  bounds  the hour's starts leave room for every start the record may need (its own and, when there is a rollback
     target, a rollback's);
  tokens  with --vss-auth, the tokens of ota-lite, the image's app and the rollback target's last past TOKEN_MARGIN_S;
  act  for an image: get it (ecr: `docker pull` of the reference with <registry> replaced from --registry-file, with
     DOCKER_CONFIG the credentials directory, never a login and never an AWS call; tar: its sha256 checked, then
     `docker load`; local-build: the store ID), prove its config digest from a save stream (ota_docker.py), and only
     then stop (docker stop -t 10) and remove the old sdv-ota-app (one still there after both is refused at `stop`
     and nothing is started; a stop that worked before its rm failed leaves it stopped, which the status says), start
     the new one, run --after-start (shlex-split, never a shell, the container's name appended; non-zero is a failed
     start), and check its health (ota_health.py). A failed start or check stops and removes it and starts the
     rollback target (the state's `previous`) with the same flags, and checks that again: rolled-back. No rollback is
     started when the failed container could not be removed, or when the target's image has left the store (read by
     `docker image inspect`, so no `docker run` pulls it implicitly). A record for the current image that Docker runs
     as recorded is applied with no restart; a container Docker runs that the state does not record as current (a
     crash between a start and the state's write) is stopped and the requested image started and checked.
     For a scenario: its recording's sha256 checked, then the hand-off RUNTIME_DIR/scenario.json (the name, the
     recording's path and sha256; nothing in the updater reads it), staged as .scenario.json.tmp before anything is
     touched (a stage that cannot be written refuses the record at `handoff`) and renamed into place only once the
     rest of the record is applied; a rollback or a refusal removes the stage. Should that rename fail after an image
     passed, the record is still applied, with the scenario unchanged and the cause in the log.
  docker  a container or an image is absent only when Docker says so. An inspect that fails or does not end refuses the
     record at `docker` (at `stop` once the image is proved) with nothing touched. After a failed start it drops nothing:
     the target stays recorded and `run` reconciles at its next poll. A status whose image_id cannot be read, or whose
     write fails, is written once it can be (one status-error line; `run` tries at each poll).
  A record equal in bytes to the last processed one is not processed again (the mark is kept in the state directory,
  so it holds across restarts; `reprocess` clears it). The mark is written before the act: no record is retried, and
  one pull of the app at most is made per record (with the ecr statement source, the pulls of its lookup before it).
  A new record waits, with nothing touched, while a reconcile runs beside it or the state directory cannot be written.
  A record in which ota-lite was stopped (killed, or a power cut) is answered at `run`'s start (record.json): a switch
  that had begun is finished by reconcile and gets its result; else it is applied when what it asked for stands, and
  refused at `cut` when not. Then the hand-over to the Pi 5 it is due, once.

A FULL STATE DIRECTORY
  Before the running app is stopped, a file of the state that cannot be written, or a disk with under ROOM_BYTES free,
  refuses the record at `state` with nothing touched. After the stop a write that fails stops nothing: the act goes on,
  the write and all later ones are kept in order and made again at each poll, and until they are on disk no new record
  is taken. So the disk always holds what a power cut at some moment would have left. The log says `state-error` with the file and the cause; its own
  lines are kept too (LOG_KEEP) and written later. When `docker run` itself failed for the rollback target too,
  `run` reconciles every UNREADABLE_EVERY_S. The transient unit has Restart=on-failure (not after exit 2, a refusal of its
  arguments, or EXIT_STATE, a state file that is not ota-lite's: the log and stderr say which, and a person
  decides), so an updater that dies comes back and reconciles.

THE RELEASE CHECKS (only with the manifest's `ota` section)
  statement  at step 4, an image_id the manifest lacks is admitted only by its release statement: from
             the `ota` section's source (ecr: the statement is the next one, sdv-twin/releases:rel-NNNN
             (a test-statement day's test-NNNN), NNNN the spent sequence of the manifest's kind + 1, in at least four digits;
             the kind is release when the `ota` section pins release_key, else test; `docker pull
             <registry>/sdv-twin/releases:<that tag>` with DOCKER_CONFIG the credentials directory, then
             statement.json and statement.sig read from the image's layers in its save stream; the statement must be
             of its tag's kind and carry its tag's sequence. One that verifies and names another image is of a release
             this host was not given: the next tag is tried, STATEMENT_LOOKUPS statements at most in one poll (the
             next one goes on), and what was stepped over is spent with the statement found, else not. An absent tag ends the lookup; dir:
             <path>/<hex>.json and <hex>.sig, never through a link), then
             release.openssl_problem(), then release.verify with a timezone-aware now, the pin of the key the
             statement claims (a test statement under the test key with allow_test=True, any other under the
             release key with allow_test=False; the loader refuses one pin for both), and the state directory as
             openssl's workdir. The statement must name exactly the record's image_id and an app of an app-class
             entry of the manifest; the image is then pulled from <registry>/sdv-twin/<app>@<manifest_digest>.
  compat     the statement's host_role and arch are the manifest's; compat.l4t is R<release>.<revision> of
             --l4t-file (/etc/nv_tegra_release); compat.vss_generation_digest is the sha256 of --vss-gen (the
             stack's generation manifest; none given refuses); compat.ota_lite_min is at most OTA_LITE_VERSION.
  anti-rollback  against the statement's own kind (release or test: the signer keeps one ledger per key and kind), a
             sequence below the installed one is refused, and so is the installed sequence for another image; a test
             statement is refused while a release is installed and the manifest pins the release key. A rollback is a
             fresh statement: a higher sequence naming the older image. With the ecr source a record
             naming the image of the kind's installed sequence takes its admitted entry, with no lookup.
  listed     with ota.listed `signed` (the default once a release key is pinned, or information is asked) an app image the
             manifest lists needs its statement as well, which must name the entry's app, version, scenarios and digest;
             the image still comes from where the entry says.
  information  with ota.information the user is told first (ota_update.py). A new record's statement is verified with
             nothing touched or spent, and update.json offers its `information`; the record is not taken, and the
             running version goes on, until update-answer.json answers this very offer. `shown`: the text was on a screen.
             `confirm`: the user's yes; a no refuses the record at `consent`. After the yes the conditions of may-run
             are waited for, YES_VALID_S at most: then the user is asked again. Then the record goes the whole normal way,
             and a statement that is not the one shown is refused at `consent`. update.json then says how it ended.
             A statement without `information` is refused at `information`.
  may-run    every switch (a manifest image's too): the ota-armed marker set, the vehicle parked (the `ota` section's
             `parked`, PARKED; a vehicle's manifest says `held`: speed 0, the park lock on, the parking brake on and the
             automation not engaged, in every reading of STANDSTILL_S; a host with no speed takes the vehicle's word,
             which must say parked and cannot be driven), the scenario lock free (taken, held through the act), no
             measurement marker (lexists), then the hour's bound. The marker, the speed and the measurement marker are
             read once more when the image is pulled and proved, before the running app is stopped; a refusal
             there stops nothing. With `held` the car is read once more right before the stop, and once after it. It has
             driven off after the stop: the new version is not started, the version that ran is started again (it is the
             application the driver had before, so it may start while driving), the record is rolled-back and its sequence
             is not spent. From the new version's start on nothing is stopped because the car drives. With ota.vehicle
             the vehicle's file is read beside the speed, both times: its energy, and its word that it cannot be driven,
             which drive-request.json asks for until the journal is settled. Before any statement is fetched: the clock was
             set in this boot (--time-state reads the time gate's word, sdv/timesync: `network`, or `orin` on the Pi 4's
             guest, which follows the Orin); a missing, unreadable or other word (`own`, `none`) is refused with
             nothing pulled or spent, since not_after can be judged only on a right clock.
  Each refusal comes before any pull of the app. The installed sequence rises only when the image passed its check,
  at its switch or when reconcile starts it after a cut. A verified statement the board acted on spends its sequence:
  refused at compat or anti-rollback, or its image started (passed, or rolled back after its check),
  at its switch or when reconcile starts it after a cut. A statement that fails to verify or is absent spends nothing, nor
  does a lookup that finds no statement for the record's image. A statement that fails only on
  not_after (all else good) spends its sequence and is never applied. The spent sequence moves only the ecr lookup: with
  dir a statement is found by its image, and anti-rollback alone (the installed sequence) decides.
  A manifest without an `ota` section is a bench's, never a vehicle's: ota_manifest refuses it for the two boards that sit in
  one (orin, pi4-linux) unless it says `"bench": true`, and with an `ota` section a `parked` other than `held`, or no
  `vehicle.drive_inhibited`, too. Without the section none of this applies: an image the manifest lacks is refused at step 4.
  One thing only is asked then at may-run: a switch is refused while the databroker does not answer or has no speed yet
  (reconcile's probe, once), since the new image and the one rolled back to would both fail their checks.

THE PI 5'S PUSH (only with the manifest's `pi5` section)
  After a record's status is written, and only when that write succeeded, the record switched to an image a statement
  admitted in this record and the switch returned applied, the statement names exactly one
  companion and its sequence is above its kind's installed sequence as it stood before the act, ota-lite spawns the
  push, the sdv-ota-pi5 binary (ota_pi5.py stays its reference: never deployed, never imported here): pi5.push opened
  without following a link, a regular file of root's, this process's login or the deploy login's (the owner of --home:
  the unit runs as root, the deploy set is the login's) that group and others cannot write, its sha256 read from that
  descriptor equal to pi5.push_sha256 (else refused at pi5-binary, no spawn), run as /proc/self/fd/N (what runs is
  the bytes hashed) with `push-verified`'s command line (absolute paths, no serial and no address), the fixed
  environment PI5_ENV, the state directory as its working directory and a process group of its own; on its stdin one
  frame: PI5_HANDOVER's header line, the statement's bytes and signature ota-lite verified itself (never a path read
  again), then EOF. The push takes its lock (ota-pi5.lock) and removes the earlier pi5-status.json itself. Exit 0 is
  applied, 1 the result pi5-status.json holds for this record's image, 2 refused at handover (the reason is the push's
  own line on stderr when it is of its fixed form), 3 refused at lock, before the earlier pi5-status.json was removed,
  so it stands and is not read (a push by hand holds the lock; or the lock is no regular file, or that status cannot be
  removed, which ota-pi5.jsonl then says); any other exit, a signal or the bound
  PI5_PUSH_BOUND_S (then SIGTERM to its group, and SIGKILL to whatever is left of its session, so the adb call it was
  in ends too) is `pi5-error` with its kind (exit-N, signal-N, timeout, no-status: the last with the push's line). Two
  or more companions: no spawn, pi5-status.json refused ("more than one companion: one payload per push") under the
  push's lock. Never for a refused or rolled-back record, a record that needs no switch, a manifest image, the ecr
  source's installed-entry shortcut, reconcile, teardown or check; at most one push per record and no retry
  (`reprocess` is a new record, by hand). The statement is kept (record.json) before the switch, so a stop before the
  push does not lose it: `run`'s start makes it, when the image still runs. record.json says `begun` before the
  push is spawned: a stop in it is never followed by a second push, and its end is what the push's own pi5-status.json says,
  else `pi5-error` (interrupted). The log gets one line {"event": "pi5", "image_id", "payload", "result"};
  status.json keeps its three keys (the Orin's result). Any exception in the hook is logged as `pi5-error` with its
  kind only, and polling goes on. A statement with companions and no `pi5` section logs one `pi5-skip` line.

THE JOURNAL AND RECONCILE (power loss, and the boot unit's form)
  Every switch writes journal.json ({"version", "state": "switching", "current": the new image, "rollback": the
  rollback target}) and syncs it and the directory before the stop; when the act ends it is settled (the state's
  current and previous), with status_pending until the record's status is written. A switch holds reconcile.lock, so a
  reconcile beside it ends busy. `reconcile`, which `run` does at its start and the boot unit ota-reconcile.service runs
  alone: past --valid-until (read first, and again after the wait) it ends expired; it takes an exclusive flock on
  <state>/reconcile.lock (made 0600, never removed), held by another reconcile it ends busy; no journal does nothing
  (no Docker call); a settled journal whose current Docker runs does nothing; with an `ota` section and the
  measurement marker set nothing is touched and the journal kept; then, before any container is removed, it
  probes the databroker: one read of the leaves the health check reads, through the check's source (a read that
  raises, or no source, is no answer; one that returns, values or None, is one), and then one of SPEED_LEAF, which must
  hold a value where the databroker serves it: an app started before its inputs flow fails its check, and a good image
  would be rolled back; then a probe every PROBE_EVERY_S up to
  --wait-databroker seconds (0, run's: the one probe). With no answer, no speed yet or, with --vss-auth, a token at its end, no
  check can judge an app: a new version whose check was cut and that still runs is stopped, and when none runs a version that ran before
  is started all the same, its own token good, and stays while it runs; one that ends so is tried again every UNREADABLE_EVERY_S, or as soon
  as the databroker answers. A cut switch ends with that, rolled-back. When there is no such version, or it still runs, the reconcile ends
  deferred, and so does a Docker that does not
  answer an inspect (never read as an image gone from the store; when Docker itself answers and one image's inspect
  fails twice, that image is skipped and the journal names it under `unreadable`); an hour with no start left ends it at
  its bound, any container left as it is but one a cut switch had started and not yet judged, which is stopped. Expired, busy and deferred touch
  nothing but that unjudged new version: no other container removed, none started, no start counted, no status written, the journal kept,
  exit 1; `run`
  reconciles again at each poll while its reconcile ends deferred or busy and processes no spool record until one
  ends otherwise (never after a failed one, which spent its starts, but for one whose `docker run` itself failed; one
  that ends at the hour's bound is made again by itself, below; one that found a measurement marked, once the marker is gone; a stuck one
  every UNREADABLE_EVERY_S). Else any sdv-ota-app is removed and the
  journal's current, then its rollback target, is started and checked, never pulled (an image gone from the store
  is skipped), each start within the hour's bound. The one started becomes the state's current and the next
  candidate its previous, as the journal is settled, and a statement image raises its kind's installed sequence.
  When every check fails the journal is kept for the next start; when nothing can be started it is settled with
  none, or kept when an image was unreadable (`run` reconciles again every UNREADABLE_EVERY_S, reading the spool between).
  An app that exits while `run` polls is reconciled too, at most APP_RESTARTS times (_check_app); then it is left down,
  and the status reads rolled-back with a null image_id.
  No new version is started while the vehicle is not parked (_may_change: the `ota` section's `parked`,
  read right before the start, and with `vehicle.drive_inhibited` the vehicle's word that it cannot be driven; a bench's
  manifest has no section and never asks). A version that ran here before may start again at any time, also while the vehicle drives:
    an app that exited and does not start again: the version before is started;
    a switch whose new version fails its check: its rollback is started;
    a cut switch: a new version that already runs is judged as it runs, an old one that still runs is left and the
    switch given up, and with neither running the old one, which ran until the switch, is started again. The new one waits for a
    vehicle that is parked and held only when there is no old one or it does not start, the journal staying `switching` and naming it (`waiting`).
    When the new one was tried and the old one then ended with no check to judge it, only the old one is tried again.
  A check that failed because the databroker did not answer says nothing against a version: one that ran before stays, or is started
  again at each APP_CHECK_S; a new one is taken down.
  A version the journal names and that already runs (an ota-lite that ended inside its check had started it) is judged as
  it runs, so a way back is made once. For a new version that waits `run` looks for the stop at each APP_CHECK_S, over any number of its
  own and the board's restarts. When a version before the applied one runs, the status reads rolled-back. A speed that is not read is not parked. On
  a target that serves none (`"serves_no_speed": true`, the pi4-linux role only) the vehicle's word that it cannot be
  driven (`ota.vehicle.file`) stands for it: until a vehicle writes that word, a new update is the only way on.
  For the driver app-state.json in the status directory says whether the application runs: {"name", "state"}, state `running`,
  `missing` or `missing-until-parked` (a new version of it waits for the next stop, and no other can start). It is written at `run`'s start
  before anything waits, before an app is stopped, after each act and at each APP_CHECK_S, also beside a pull, so its time is
  that of the last look: its reader takes a `running` or a `missing-until-parked` older than a minute, and a file that is
  not there, for not known, and says so.
  It is never removed: an app nobody can start stays missing. A `run` or `reconcile` whose manifest is refused writes
  `missing` for the journal's app when that does not run. Beside a marked measurement nothing is looked at.
  Reconcile is outside the may-run gate but for that marker
  (at boot /run holds no ota-armed marker and the
  databroker may not answer the speed). The status: after a cut switch, the cut record's result (applied when its
  new image started, else rolled-back), written even where none exists, the status directory made first as `unit
  start` makes it (root, 0755); the journal is settled with status_pending holding that result until the write is
  done, so a directory that cannot be made (one status-error line) leaves it for the next reconcile, which writes it
  from Docker's running image without touching a container (with `run`, after `unit start` made the directory).
  After a plain reboot an existing status gets Docker's image_id, its result kept, and none is written where none
  exists; a pending result likewise is written as it was, with whichever image Docker runs then (the rollback
  target's, or none). A lock that cannot be opened is busy too: `run` retries until the file is fixed. `unit start`
  is refused while the installed boot unit is active or activating.

THE STATE DIRECTORY (--state; never /var/lib, never inside the repo; it must exist)
  state.json      {"version": 1, "current", "previous", "scenario", "starts"}, an image as {"image_id", "name",
                  "app_version", "ref"} (an ecr reference kept as the manifest writes it, <registry> and all).
                  current: the image the updater last started that passed its check (null after a failed one), taken
                  as running only while Docker's own label on sdv-ota-app names it. previous: the rollback target, set
                  once a switch has removed the old container: the current image when Docker ran it as recorded at
                  the switch's start, else the previous one kept (a crashed or unknown image is never a rollback
                  target). scenario: the one last accepted. starts: the wall-clock times of the last hour's starts,
                  moved with a step of the clock.
  processed       the mark of the last record processed.
  record.json     the record in hand, from before its mark until it is answered and its hand-over ended: {"version", "mark",
                  "image_id", "scenario", "result" (null, or applied while the hand-over is due), "pi5" (null, or the
                  statement and signature in base64 and `begun`)}. One of another mark than `processed` counts for nothing.
                  `looked`, only while a lookup goes on: the {"kind", "sequence"} it reached.
  status-kept.json  what the status directory's two records last said (above).
  journal.json    the switch in hand, or the settled outcome (above), with status_pending while a switch's
                  status is not yet written, unreadable: the images the last reconcile could not read, and waiting: the
                  image that waits for a parked vehicle.
  reconcile.lock  one reconcile or record at a time (an flock; made 0600, never removed).
  release.json    {"version": 3, "release", "test", "admitted", "spent"}: per kind the installed statement's
                  {"sequence", "image_id"}, and each statement-admitted image ({"name", "app_version", "ref",
                  "allowed_scenarios", "sequence", "kind"}) the state still names, each kind's installed image and the
                  one being switched to, so a rollback, a reconcile or a record naming the installed image finds it
                  without the statement; spent: per kind the highest sequence spent
                  (null or at least the installed one). A version 2 file (from before the lookup by sequence) reads as
                  spent = installed.
  ota-lite.jsonl  the log: every record processed, each refusal by step and reason, each pull, load, proof, stop,
                  start, after-start, check, rollback, hand-off and status. It never holds a registry host, a
                  credential, a docker error text from a command that names the registry, or a value of the names file.
                  It is appended to without following a symbolic link (a link, or anything but a regular file, at a start
                  or when a record is taken stops the updater).

BOUNDS  at most STARTS_PER_HOUR container starts in any hour, rollbacks included; one pull of the app per record, and
        with the ecr statement source at most STATEMENT_LOOKUPS pulls of statements in one poll before it; no retry. A reconcile of
        `run` that ends at the bound is made again once the hour has room for every candidate it may start, so many reboots in an hour
        delay the app and never leave it stopped; meanwhile records are read, and one that needs a start is refused.
        A start recorded later than the clock reads now (the clock was set back since) counts as made now.

Does not demonstrate: secure OTA (a signature check against a key file on the host; no secure boot, no root of trust;
registry access control is not signing), that a manifest-listed image is signed (the manifest admits it),
a platform or host rollback (only the app container moves), any timing, or that a heartbeat is a correct app (it is
the app's own report). The may-run gate reads markers and a simulated speed leaf, not a vehicle. The Pi 5's push is
tested against a fake adb only.
"""
from __future__ import annotations

import argparse
import base64
import contextlib
import datetime
import errno
import hashlib
import io
import ipaddress
import json
import os
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tarfile
import threading
import time
import zlib
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence, Tuple

import ota_docker
import ota_health
import ota_manifest
import ota_update
import release

SPOOL_DIR = "/run/sdv-local/spool/v1"
STATUS_DIR = "/run/sdv-local/status/v1"
RUNTIME_DIR = "/run/sdv-local/ota"
DOCKER_CONFIG_DIR = "/run/sdv-local/ota/docker"
TWIN_CONTROL_MARKER = "/run/sdv-local/twin-control"
SCENARIO_LOCK = "/run/lock/sdv-scenario.lock"        # the bridge's designated lock path (sdv/bridge/vss_claim_bridge.py)
APP_CONTAINER = "sdv-ota-app"
APP_LABEL = "sdv.ota.app"
IMAGE_LABEL = "sdv.ota.image"
UNIT = "ota-lite"
HOST_ROLES = ("pc", "a1-metal", "c7g-metal", "orin", "c7g-vm", "g5g-vm", "pi4-linux")   # stack.py's HOST_ROLES, the schema's enum (a test)
KUKSA_ADDRESS = "127.0.0.1:55555"
HBH_LOG = "/out/hard-brake-hazard.jsonl"
OUT_TMPFS = "/out:rw,nosuid,nodev,noexec,size=16m"   # the app's one writable place
COMMON = ["--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--log-opt", "max-size=10m",
          "--memory", "512m", "--memory-swap", "512m", "--pids-limit", "512"]  # sdv/stack/stack.py's COMMON, held equal by a test

SPOOL_FILE = "desired.json"
STATUS_FILE = "status.json"
STATUS_TMP = ".status.json.tmp"
PI5_SEEN, PI5_SEEN_TMP = "pi5-status.json", ".pi5-status.json.tmp"          # in STATUS_DIR: the hand-over's end, for the connector
APP_STATE_FILE, APP_STATE_TMP = "app-state.json", ".app-state.json.tmp"     # in STATUS_DIR: whether the app runs, for the driver
FAULT_FILE, FAULT_TMP = "fault.json", ".fault.json.tmp"                     # in STATUS_DIR: the last fault, for the board's record of them
FAULT_REFUSED, FAULT_BACK, FAULT_UNCHECKED = "release-refused", "rolled-back", "release-unchecked"
APP_RUNS, APP_MISSING, APP_WAITS = "running", "missing", "missing-until-parked"
APP_STATE_OLD_S = 60.0          # app_status's APP_STATE_MAX_AGE_S (a test): an older `running` says nothing
PLACE_FILE = "place"            # in the state directory of an application's own place: that application's name
PI5_SEEN_RESULTS = ("applied", "rolled-back", "refused", "unreachable")
KEPT_FILE, KEPT_TMP = "status-kept.json", ".status-kept.json.tmp"           # in the state directory: what the two records last said
SCENARIO_FILE = "scenario.json"
SCENARIO_TMP = ".scenario.json.tmp"
STATE_FILE = "state.json"
MARK_FILE = "processed"
LOG_FILE = "ota-lite.jsonl"
SPOOL_MAX_BYTES = 256
STATUS_MAX_BYTES = 256
REGISTRY_FILE_MAX_BYTES = 4096
RESULTS = ("applied", "rolled-back", "refused")
POLL_S = 1.0                    # the spool is read every second
STARTS_PER_HOUR = 12            # a design value: the drill's few switches and their rollbacks, with room to spare
CLOCK_STEP_S = 1.0               # the wall clock moved this far against the monotonic one: a step
HOUR_S = 3600.0
AFTER_START_TIMEOUT_S = 30.0    # --after-start's bound per start, as the stack's SDV_AFTER_START
CPUSET_FORBIDDEN = (0, 1, 2, 4)  # the stack's rule: on the Orin QEMU's cores (0-2) and the probe's (4)
ACTIVE_STATES = ("active", "activating", "deactivating", "reloading", "refreshing")
REGISTRY_PLACEHOLDER = "<registry>"
OTA_LITE_VERSION = "1.3.1"      # what a statement's compat.ota_lite_min is held to
OTA_ARMED_MARKER = "/run/sdv-local/ota-armed"     # the owner's, per day (/run empties at a reboot)
MEASUREMENT_MARKER = "/run/sdv-local/measurement"  # set by whoever runs a measurement session
TIME_STATE_FILE = "/run/sdv-time/state"   # the time gate's word (sdv/timesync/guest/sdv-time-gate.sh)
TIME_STATE_NETWORK = "network"          # the word that lets a statement's not_after be judged: set from the network
TIME_STATE_FOLLOWER = {"pi4-linux": "orin"}   # but on a guest that takes its time from the Orin, its follower gate's word
L4T_RELEASE_FILE = "/etc/nv_tegra_release"
L4T_FILE_MAX_BYTES = 4096
SPEED_LEAF = "Vehicle.Speed"    # the simulated source's speed: parked is 0
GEAR_LEAF = "Vehicle.Powertrain.Transmission.CurrentGear"               # 0 is neutral, and park where the car says so
ENGAGEMENT_LEAF = "Vehicle.DualVm.DriveState.Engagement"                # 0 is disengaged (sdv/cpp/drivestate)
# The `ota` section's `parked`: the leaves that must read 0, and the time over which every rule but speed asks for it. A car
# in a queue reads a speed of 0 too. `held` is a vehicle's rule, the others a bench's (ota_manifest): its two switches must read
# true. A gear of 0 is neutral as well, so `held` does not read it.
PARK_LEAF = "Vehicle.Powertrain.Transmission.IsParkLockEngaged"         # true in park only (sdv/rosvss, sdv/cpp/hold)
BRAKE_LEAF = "Vehicle.Chassis.ParkingBrake.IsEngaged"                   # sdv/cpp/hold
PARKED: Dict[str, Tuple[str, ...]] = {"speed": (SPEED_LEAF,), "standstill": (SPEED_LEAF, GEAR_LEAF),
                                      "secured": (SPEED_LEAF, GEAR_LEAF, ENGAGEMENT_LEAF),
                                      "held": (SPEED_LEAF, PARK_LEAF, BRAKE_LEAF, ENGAGEMENT_LEAF)}
SWITCHES = (PARK_LEAF, BRAKE_LEAF)      # the leaves of PARKED that must read true
MARK_LEAF = "Vehicle.DualVm.ParkState.Source"
SIMULATED = "simulated"                 # what sdv-hold writes there, before SWITCHES, for its bench's car
STANDSTILL_S = 10               # a design value
GATE_AGAIN_MAX = 3              # design: how often the gate is taken again right before a stop
# design values: the spawned push's bound, above the sum of its steps' own bounds for a payload of 16 files and 32
# VHAL rows (a test sums them), so it ends a push that hangs, never one whose every step keeps its bound; and SIGTERM's
# grace before SIGKILL
PI5_PUSH_BOUND_S = 7200.0
PI5_PUSH_GRACE_S = 10.0
PI5_ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C"}   # the push's fixed environment
VSS_AUTH_ENV, VSS_TOKEN_ENV = "SDV_VSS_AUTH", "SDV_VSS_TOKEN_FILE"
VSS_READER = "ota-lite"         # this updater's row in sdv/vssauth/access.py
APP_PROGRAM = "/app/app.py"     # what an app image's own Python entry point runs (sdv/apps/*/Dockerfile)
TOKEN_MARGIN_S = 300.0          # design: a token's rest at a start, above --after-start's bound and two health checks
NATIVE_APPS = ("overspeed-warning",)    # their image's entry point is a C++ program, which reads the token itself
PI5_HANDOVER = "sdv-ota-pi5-handover/1"
PI5_LOCK, PI5_LOG = "ota-pi5.lock", "ota-pi5.jsonl"     # the push's own files in the state directory (ota_pi5.py's)
PI5_STATUS, PI5_STATUS_TMP = "pi5-status.json", ".pi5-status.json.tmp"
PI5_SAID_MAX = 512              # bytes read of the push's stderr
# the push's one line there, in its own fixed form (no dotted digits: never an address), all that is shown of it
PI5_SAID = re.compile(r"sdv-ota-pi5: ((?!.*[0-9]\.[0-9])(?:usage: |handover: |the status could not be written )"
                      r"[A-Za-z0-9 ,;:'()<>._/-]{1,200})\n")
RELEASES_REPO = "sdv-twin/releases"
# a statement image's tag in sdv-twin/releases: its kind's prefix, its sequence in at least four digits (twinctl's)
STATEMENT_TAGS = {"release": "rel-%04d", "test": "test-%04d"}
STATEMENT_NAME = "statement.json"
SIGNATURE_NAME = "statement.sig"
STATEMENT_LAYERS_MAX = 4
JOURNAL_FILE = "journal.json"
RELEASE_FILE = "release.json"
RECORD_FILE = "record.json"     # in the state directory: the record in hand, until its status is written and its hand-over ended
LOG_KEEP = 500                  # lines kept while the log cannot be written (a design value)
ROOM_BYTES = 64 << 20           # free room the state directory's file system needs before a running app is stopped (a design value)
STATEMENT_LOOKUPS = 16          # how many statements one poll looks at with the ecr source (a design value)
EXIT_STATE = 3                  # the exit status when a file of the state directory is not ota-lite's: the unit does not restart on it
OTHER_IMAGE = "the statement names another image than the record"
JOURNAL_STATES = ("switching", "settled")
RECONCILE_OK = ("no-journal", "running", "started")
APP_CHECK_S = 10.0              # how often `run` reads whether the app it started has exited (a design value)
APP_RESTARTS = 3                # how often `run` starts an app that exited before it leaves it down (a design value)
UNREADABLE_EVERY_S = 600.0      # how long `run` waits before it reconciles again after an unreadable image (a design value)
RECONCILE_RETRY = ("deferred", "busy")   # started nothing: `run` reconciles again at each poll
WAIT_KEPT = RECONCILE_RETRY + ("expired", "measurement", "stuck", "bounds")   # a reconcile that ends no wait for a parked vehicle
RECONCILE_LOCK = "reconcile.lock"        # in the state directory: one reconcile at a time
RECONCILE_UNIT = "ota-reconcile.service"
RECONCILE_UNIT_FILE = "/etc/systemd/system/ota-reconcile.service"   # where install-reconcile.sh puts the boot unit
PROBE_EVERY_S = 5.0             # a design value: the databroker probe's period while reconcile waits
VALID_UNTIL_FORM = "%Y-%m-%dT%H:%M:%SZ"   # --valid-until, UTC
KINDS = ("release", "test")     # a statement's kind: its key, and its own installed sequence (the signer keeps one ledger per kind)
LAPSED = "the statement's not_after has passed"     # release.verify's last check: alone, it spends

_IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}")
_SCENARIO = re.compile(r"[a-z0-9][a-z0-9-]{0,47}")
_NAME = re.compile(r"[a-z][a-z0-9]*(-[a-z][a-z0-9]*)*")
_REF = re.compile(r"sha256:[0-9a-f]{64}|[a-z0-9.-]+(:[0-9]+)?/[a-z0-9._/-]+@sha256:[0-9a-f]{64}")
_REGISTRY = re.compile(r"[0-9]{12}\.dkr\.ecr\.[a-z0-9-]+\.amazonaws\.com")
_CPU = re.compile(r"0|[1-9][0-9]*")
_L4T = re.compile(r"# R([1-9][0-9]{0,2}) \(release\), REVISION: (0|[1-9][0-9]{0,2})\.(0|[1-9][0-9]{0,2})(,|$)")


class Refused(Exception):
    """A record refused at a step: the status says refused, the log says the step and the reason."""

    def __init__(self, step: str, reason: str) -> None:
        super().__init__("%s: %s" % (step, reason))
        self.step = step
        self.reason = reason


class StateFault(ValueError):
    """A file of the state directory is not of its form: nothing is guessed, a person has to look at it (EXIT_STATE)."""


class LookupPaused(Exception):
    """The ecr lookup reached its bound for this poll with nothing found and nothing spent: the next poll goes on."""

    def __init__(self, kind: str, sequence: int) -> None:
        super().__init__(kind, sequence)
        self.kind, self.sequence = kind, sequence


class SpoolRefused(Refused):
    """A spool record refused at step 1, 2 or 3 (its bytes, its JSON, its form)."""


class Elsewhere(Exception):
    """The record in hand is another place's: this updater answers nothing, and that place's does."""


class StatusRefused(ValueError):
    """A status record outside the status rules: nothing is written."""


class _Duplicate(Exception):
    pass


def _no_duplicates(pairs: List[Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for k, v in pairs:
        if k in out:
            raise _Duplicate()
        out[k] = v
    return out


def _no_constant(_name: str) -> Any:
    raise ValueError("NaN and Infinity are not JSON")


def image_id_ok(value: Any) -> bool:
    return isinstance(value, str) and _IMAGE_ID.fullmatch(value) is not None


def scenario_ok(value: Any) -> bool:
    return isinstance(value, str) and _SCENARIO.fullmatch(value) is not None


# --- placement and the start ----------------------------------------------------------

def cpu_list(value: Optional[str], role: str, what: str) -> Optional[str]:
    """A CPU list as given, or None when none is given off the Orin: the stack's rule (sdv/stack/stack.py,
    container_cpuset). Required on orin; refused when empty, when it is not N[,N...] of distinct decimal integers, or
    when it holds a core of CPUSET_FORBIDDEN, on every role. ValueError names the argument, never a host value."""
    if value is None:
        if role == "orin":
            raise ValueError("%s is required on the orin: the CPU list the app runs on (cores 0-2 are QEMU's and core 4 the "
                             "probe's)" % what)
        return None
    if not value:
        raise ValueError("%s is empty: give a CPU list N[,N...]" % what)
    items = value.split(",")
    if not all(_CPU.fullmatch(i) for i in items):
        raise ValueError("%s is not a CPU list N[,N...] of decimal integers (no space, range or leading zero)" % what)
    cpus = [int(i) for i in items]
    if len(set(cpus)) != len(cpus):
        raise ValueError("%s names a CPU twice" % what)
    bad = sorted(set(cpus) & set(CPUSET_FORBIDDEN))
    if bad:
        raise ValueError("%s holds CPU %s: on the Orin cores 0-2 are QEMU's and core 4 the probe's"
                         % (what, ", ".join(str(c) for c in bad)))
    return value


def vss_auth_args(directory: str, name: str) -> List[str]:
    """The app container's mounts, variable and entry point when the databroker checks tokens (sdv/vssauth/vss_auth.py's
    client_args, by the same names; a test holds them equal)."""
    own = ["--mount", "type=bind,src=%s/%s,dst=/vss-auth/own,readonly" % (directory, name),
           "-e", "%s=/vss-auth/own/token" % VSS_TOKEN_ENV]
    if name in NATIVE_APPS:
        return own
    return own + ["--mount", "type=bind,src=%s/bin/token_run.py,dst=/vss-auth/token_run.py,readonly" % directory, "--entrypoint", "python"]


def vss_auth_command(name: str) -> List[str]:
    """The command of that container, after the image."""
    return [] if name in NATIVE_APPS else ["/vss-auth/token_run.py", APP_PROGRAM]


def token_end(path: str) -> int:
    """The end a token names for itself; ValueError when the file holds no such token, OSError when it cannot be read. The
    signature and the rights are the databroker's to judge."""
    with open(path, "rb") as f:
        parts = f.read(8193).split(b".")
    if len(parts) != 3:
        raise ValueError("no token")
    got = json.loads(base64.urlsafe_b64decode(parts[1] + b"=" * (-len(parts[1]) % 4)))
    end = got.get("exp") if isinstance(got, dict) else None
    if isinstance(end, bool) or not isinstance(end, int):
        raise ValueError("no end")
    return end


def token_problems(directory: str, names: Sequence[str], now: float) -> List[str]:
    """Which of the named components' tokens cannot carry a start and its health check: no end to read, or too near."""
    out = []
    for name in names:
        try:
            if token_end("%s/%s/token" % (directory, name)) <= now + TOKEN_MARGIN_S:
                out.append("%s: the token has ended or ends within %d s: renew the deployment (vss_auth.py renew)" % (name, TOKEN_MARGIN_S))
        except (OSError, ValueError, RecursionError):
            out.append("%s: the token cannot be read" % name)
    return out


def vss_auth_problems(directory: str, apps: Sequence[str], now: float, kuksa: str = KUKSA_ADDRESS) -> List[str]:
    """Why the deployment at `directory` may not be used here: a path of another form, a databroker that is not on
    loopback, a file that is not there, or a token at its end (token_problems)."""
    if not ota_health.LOOPBACK.fullmatch(kuksa):
        return ["--vss-auth: --kuksa is not on loopback: a deployment's databroker is on this host"]
    if not re.fullmatch(r"(?:/[A-Za-z0-9_.@-]+)+", directory):
        return ["--vss-auth (or SDV_VSS_AUTH) is not a plain absolute path"]
    need = [name + "/" + f for name in [VSS_READER] + list(apps) for f in ("token", ota_health.BROKER_CERT)] + ["bin/token_run.py"]
    absent = ["--vss-auth: %s is missing or empty in the deployment (sdv/vssauth/vss_auth.py)" % n
              for n in need if not (os.path.isfile(os.path.join(directory, n)) and os.path.getsize(os.path.join(directory, n)))]
    return absent or ["--vss-auth: " + p for p in token_problems(directory, [VSS_READER] + list(apps), now)]


def feed_peer_ok(text: Any) -> bool:
    """An IPv4 literal in loopback or RFC 1918: the rule of the cluster's --feed-peer and of the app's VV_FEED_PEER."""
    try:
        o = ipaddress.IPv4Address(text).packed if isinstance(text, str) else None
    except ValueError:
        o = None
    return o is not None and (o[0] in (127, 10) or (o[0] == 172 and 16 <= o[1] <= 31) or (o[0] == 192 and o[1] == 168))


def of_place(name: str, place: Optional[str]) -> str:
    """The container, unit or start of a temporary file of a place: the name itself for the first place, which every host has."""
    return name if place is None else "%s-%s" % (name, place)


def app_run_argv(name: str, image_id: str, reference: str, cpuset: Optional[str] = None, feed_peer: Optional[str] = None,
                 vss_auth: Optional[str] = None, place: Optional[str] = None) -> List[str]:
    """The start of the app container, from `run` on: the Docker prefix goes in front. `reference` is the store
    ID or the reference by digest whose config digest was proved to be `image_id`; `cpuset` is given exactly when the
    updater has one, and `feed_peer`, the one address the app takes the cluster feed
    from. ValueError for a value that is not of its form (none can become a flag)."""
    if not (isinstance(name, str) and len(name) <= 32 and _NAME.fullmatch(name)):
        raise ValueError("the app's name is not a manifest name")
    if not image_id_ok(image_id):
        raise ValueError("the image_id is not a config digest")
    if not (isinstance(reference, str) and _REF.fullmatch(reference)):
        raise ValueError("the reference is neither a store ID nor a reference by digest")
    if cpuset is not None:
        cpu_list(cpuset, "", "the cpuset")
    if feed_peer is not None and not feed_peer_ok(feed_peer):
        raise ValueError("the feed peer is not an IPv4 literal in loopback or RFC 1918")
    return (["run", "-d", "--name", of_place(APP_CONTAINER, place), "--label", "%s=%s" % (APP_LABEL, name),
             "--label", "%s=%s" % (IMAGE_LABEL, image_id)]
            + list(COMMON) + (["--cpuset-cpus", cpuset] if cpuset is not None else [])
            + ["--network", "host", "--read-only", "--tmpfs", OUT_TMPFS,
               "-e", "APP_IMAGE_ID=" + image_id, "-e", "KUKSA_ADDRESS=" + KUKSA_ADDRESS, "-e", "HBH_LOG=" + HBH_LOG]
            + (["-e", "VV_FEED_PEER=" + feed_peer] if feed_peer is not None else [])
            + ["--restart", "no"] + (vss_auth_args(vss_auth, name) if vss_auth is not None else []) + [reference]
            + (vss_auth_command(name) if vss_auth is not None else []))


# --- the status record ----------------------------------------------------------------------------------

def status_bytes(image_id: Optional[str], scenario: Optional[str], result: str) -> bytes:
    """The status file's bytes, or StatusRefused for a value outside the rules (the record never carries a cause)."""
    if image_id is not None and not image_id_ok(image_id):
        raise StatusRefused("image_id is not null or a config digest")
    if scenario is not None and not scenario_ok(scenario):
        raise StatusRefused("scenario is not null or a scenario name")
    if not (isinstance(result, str) and result in RESULTS):
        raise StatusRefused("result is not one of %s" % ", ".join(RESULTS))
    data = json.dumps({"image_id": image_id, "scenario": scenario, "result": result}, separators=(",", ":")).encode("ascii")
    if len(data) > STATUS_MAX_BYTES:
        raise StatusRefused("a status record of %d bytes" % len(data))
    return data


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        view = view[os.write(fd, view):]


def _write_tmp(directory: Path, tmp_name: str, data: bytes, mode: int) -> Path:
    tmp = directory / tmp_name
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), mode)
    try:
        os.fchmod(fd, mode)
        _write_all(fd, data)
        os.fsync(fd)
    finally:
        os.close(fd)
    return tmp


def _atomic_write(directory: Path, name: str, tmp_name: str, data: bytes, mode: int) -> Path:
    tmp = _write_tmp(directory, tmp_name, data, mode)
    target = directory / name
    os.replace(str(tmp), str(target))
    return target


def write_status(directory: Any, image_id: Optional[str], scenario: Optional[str], result: str, place: Optional[str] = None) -> Path:
    """Write DIRECTORY/status.json by write-then-rename through .status.json.tmp (a place's updater through its own), mode 0644.
    Refuses a value outside the rules (StatusRefused, a ValueError) before any file is touched."""
    data = status_bytes(image_id, scenario, result)
    return _atomic_write(Path(directory), STATUS_FILE, of_place(STATUS_TMP, place), data, 0o644)


def write_pi5_seen(directory: Any, image_id: str, result: Optional[str]) -> None:
    """DIRECTORY/pi5-status.json, {"image_id", "result"}, by write-then-rename, mode 0644; removed when `result` is None
    (the hand-over ended without a known result). A result outside PI5_SEEN_RESULTS is a ValueError before any file is
    touched."""
    d = Path(directory)
    if result is None:
        try:
            os.unlink(str(d / PI5_SEEN))
        except FileNotFoundError:
            pass
        return
    if result not in PI5_SEEN_RESULTS:
        raise ValueError("a result outside %s" % (PI5_SEEN_RESULTS,))
    data = json.dumps({"image_id": image_id, "result": result}, separators=(",", ":"), ensure_ascii=True).encode("ascii")
    _atomic_write(d, PI5_SEEN, PI5_SEEN_TMP, data, 0o644)


def app_state_file(place: Optional[str]) -> str:
    """Where an updater says whether its app runs: the first place's file is the one every reader takes; the others' lie beside it."""
    return APP_STATE_FILE if place is None else "app-state.%s.json" % place


def read_app_state(directory: Any, place: str) -> Optional[Tuple[str, str, float]]:
    """(name, state, time of the last look) from a place's own file, None when there is none of the form."""
    f = Path(directory) / app_state_file(place)
    got = ota_update.read_small(f, STATUS_MAX_BYTES)
    if got is None or set(got) != {"name", "state"} or got["name"] != place or got["state"] not in (APP_RUNS, APP_MISSING, APP_WAITS):
        return None
    try:
        return place, got["state"], f.stat().st_mtime
    except OSError:
        return None


def worst_app(apps: Sequence[Tuple[str, str, float]], now: float) -> Tuple[str, str, float]:
    """The one application the driver is told of, since the readers' form has room for one: a missing one before one that waits for a
    stop, that before one whose updater no longer looks, and that before one that runs. The first of equals."""
    def rank(app: Tuple[str, str, float]) -> int:
        return 0 if app[1] == APP_MISSING else 2 if now - app[2] > APP_STATE_OLD_S else 1 if app[1] == APP_WAITS else 3
    return min(apps, key=rank)


def write_app_state(directory: Any, name: str, state: str, place: Optional[str] = None, at: Optional[float] = None) -> None:
    """DIRECTORY/app-state.json, {"name", "state"}, by write-then-rename, mode 0644: the app's manifest name, and APP_RUNS,
    APP_MISSING, or APP_WAITS (a new version of it waits for a parked vehicle and none before it starts). Its reader takes the
    file's time as that of the last look: `at`, where the word is another place's."""
    data = json.dumps({"name": name, "state": state}, separators=(",", ":")).encode("ascii")
    tmp = _write_tmp(Path(directory), of_place(APP_STATE_TMP, place), data, 0o644)
    if at is not None:
        os.utime(str(tmp), (at, at))
    os.replace(str(tmp), str(Path(directory) / app_state_file(place)))


def write_fault(directory: Any, code: str, at: float, place: Optional[str] = None) -> None:
    """DIRECTORY/fault.json, {"at", "code"}, by write-then-rename, mode 0644: the last release statement refused after it was read
    (FAULT_REFUSED) or could not be checked here (FAULT_UNCHECKED), or
    update taken back (FAULT_BACK), and its time in ms. No reason and no name of an image: sdv-fault-watch
    (sdv/cpp/faultlog) reads it into the board's fault record."""
    data = json.dumps({"at": int(at * 1000), "code": code}, separators=(",", ":")).encode("ascii")
    _atomic_write(Path(directory), FAULT_FILE, of_place(FAULT_TMP, place), data, 0o644)


def make_status_dir(d: Path, chown: Callable[[str, int, int], Any]) -> None:
    """D made as `unit start` makes it (root, 0755, its parents as needed) when it is absent; OSError when it cannot be."""
    if not d.is_dir():
        os.makedirs(str(d.parent), mode=0o755, exist_ok=True)
        os.mkdir(str(d), 0o755)
        os.chmod(str(d), 0o755)
        chown(str(d), 0, 0)


def journal_app_recs(j: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The journal's images, the one that ran last first: its name is the app the driver is told of."""
    return [rec for rec in ((j["rollback"], j["current"]) if j["state"] == "switching" else (j["current"], j["rollback"])) if rec]


def read_app_name(directory: Any, place: Optional[str] = None) -> Optional[str]:
    """The name in DIRECTORY/app-state.json (or the place's own file), or None."""
    try:
        got = json.loads((Path(directory) / app_state_file(place)).read_bytes())
    except (OSError, ValueError):
        return None
    return got["name"] if isinstance(got, dict) and isinstance(got.get("name"), str) else None


# --- the spool record ----------------------------------------------------------------------------------------------

def read_spool(directory: Any) -> Optional[bytes]:
    """At most SPOOL_MAX_BYTES + 1 bytes of DIRECTORY/desired.json, or None when there is none. A symbolic link, a
    directory, a FIFO or anything else that is not a regular file is SpoolRefused at step 1 (opened without following a
    link and without blocking)."""
    path = Path(directory) / SPOOL_FILE
    try:
        fd = os.open(str(path), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise SpoolRefused("1", "the spool file cannot be opened as a regular file (%s)" % (exc.strerror or type(exc).__name__)) from None
    try:
        mode = os.fstat(fd).st_mode
        if not stat.S_ISREG(mode):
            raise SpoolRefused("1", "the spool file is not a regular file")
        chunks: List[bytes] = []
        n = 0
        while n < SPOOL_MAX_BYTES + 1:
            b = os.read(fd, SPOOL_MAX_BYTES + 1 - n)
            if not b:
                break
            chunks.append(b)
            n += len(b)
        return b"".join(chunks)
    finally:
        os.close(fd)


def spool_problems(record: Any) -> List[str]:
    """spool.py's rules for the record's form (sdv/connector/spool.py, problems()): [] when it is one."""
    if not isinstance(record, dict) or len(record) != 2 or set(record) != {"image_id", "scenario"}:
        return ["the record's fields are not exactly the two of the spool"]
    out: List[str] = []
    if record["image_id"] is not None and not image_id_ok(record["image_id"]):
        out.append("image_id is not null or an image ID (sha256: and 64 lower-case hex digits)")
    if record["scenario"] is not None and not scenario_ok(record["scenario"]):
        out.append("scenario is not null or a scenario name (1 to 48 of a-z, 0-9 and '-', never a path)")
    if not out and record["image_id"] is None and record["scenario"] is None:
        out.append("both are null: the record asks for nothing")
    return out


def parse_spool(data: bytes) -> Dict[str, Optional[str]]:
    """The record in these bytes, or SpoolRefused at the first step it fails (1: size, 2: UTF-8 JSON, one object, no
    duplicate key, 3: the spool's form). No reason repeats a value."""
    if len(data) > SPOOL_MAX_BYTES:
        raise SpoolRefused("1", "the record is over %d bytes" % SPOOL_MAX_BYTES)
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise SpoolRefused("2", "the record is not UTF-8") from None
    try:
        obj = json.loads(text, object_pairs_hook=_no_duplicates, parse_constant=_no_constant)
    except _Duplicate:
        raise SpoolRefused("2", "the record holds a duplicate key") from None
    except ValueError:
        raise SpoolRefused("2", "the record is not JSON") from None
    if not isinstance(obj, dict):
        raise SpoolRefused("2", "the record is not one JSON object")
    found = spool_problems(obj)
    if found:
        raise SpoolRefused("3", "; ".join(found))
    return {"image_id": obj["image_id"], "scenario": obj["scenario"]}


# --- files the updater reads -----------------------------------------------------------------------------------------

def registry_host(path: Optional[Any]) -> str:
    """The registry host from the pulling host's root-only file (the `registry` key of the file `twinctl
    ecr-config` writes). ValueError, naming no value, when there is no file, it lies inside the repo, is not a regular
    file of its owner's only (no group or other bit), is over REGISTRY_FILE_MAX_BYTES, is not one JSON object, or its
    registry is not an ECR registry host."""
    if path is None:
        raise ValueError("no --registry-file: an ecr entry's registry host stands in that file only")
    p = Path(path)
    if ota_manifest.inside(p):
        raise ValueError("the registry file is inside the repo: it never enters the repo")
    try:
        fd = os.open(str(p), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except OSError as exc:
        raise ValueError("the registry file cannot be opened (%s)" % (exc.strerror or type(exc).__name__)) from None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError("the registry file is not a regular file")
        if st.st_mode & 0o077:
            raise ValueError("the registry file's mode is %04o: it must be its owner's only (0600)" % stat.S_IMODE(st.st_mode))
        data = os.read(fd, REGISTRY_FILE_MAX_BYTES + 1)
    finally:
        os.close(fd)
    if len(data) > REGISTRY_FILE_MAX_BYTES:
        raise ValueError("the registry file is over %d bytes" % REGISTRY_FILE_MAX_BYTES)
    try:
        obj = json.loads(data.decode("utf-8"), object_pairs_hook=_no_duplicates)
    except (_Duplicate, UnicodeDecodeError, ValueError):
        raise ValueError("the registry file is not one JSON object") from None
    host = obj.get("registry") if isinstance(obj, dict) else None
    if not isinstance(host, str) or not _REGISTRY.fullmatch(host):
        raise ValueError("the registry file's registry is not an ECR registry host")
    return host


def registry_file_problems(path: Optional[Any]) -> List[str]:
    """What `unit start` can say about the registry file without opening it: [] or why it refuses. The launcher runs as
    the login and the file is root-only on a pulling host, so it never reads the content: no file named, a path
    inside the repo, a missing file, a symbolic link, anything but a regular file, or a group or other bit refuse; a
    file the login cannot even look up (a parent it may not search) passes. `run`, as root in the unit, reads the file
    (registry_host) before anything starts and refuses there."""
    if path is None:
        return ["no --registry-file: an ecr entry's registry host stands in that file only"]
    where = Path(path)
    if ota_manifest.inside(where):
        return ["the registry file is inside the repo: it never enters the repo"]
    try:
        st = os.lstat(str(where))
    except PermissionError:
        return []
    except OSError as exc:
        return ["the registry file cannot be looked up (%s)" % (exc.strerror or type(exc).__name__)]
    if stat.S_ISLNK(st.st_mode):
        return ["the registry file is a symbolic link"]
    if not stat.S_ISREG(st.st_mode):
        return ["the registry file is not a regular file"]
    if stat.S_IMODE(st.st_mode) & 0o077:
        return ["the registry file's mode is %04o: it must be its owner's only (0600)" % stat.S_IMODE(st.st_mode)]
    return []


def expand(path: str, home: str) -> str:
    """A manifest path with a leading '~/' put under `home` (the loader refuses '~user')."""
    if path == "~":
        return home
    if path.startswith("~/"):
        return os.path.join(home, path[2:])
    return path


def state_dir_problems(path: Any) -> List[str]:
    """Why `path` cannot be the updater's state directory: [] when it can (it exists; neither in the repo nor /var/lib)."""
    d = Path(path).expanduser()
    if ota_manifest.inside(d):
        return ["the state directory is inside the repo"]
    r = d.resolve()
    if r == Path("/var/lib") or Path("/var/lib") in r.parents:
        return ["the state directory is under /var/lib: Phase 6 leaves nothing there"]
    if not d.is_dir():
        return ["the state directory does not exist or is not a directory"]
    return []


def status_dir_problems(status_dir: Any, state_dir: Any) -> List[str]:
    """Why `status_dir` cannot be the status directory beside the state directory `state_dir`: [] when it can. The two
    hold a file of one name (pi5-status.json: the push's own record in the state directory, ota-lite's for the
    connector in the status directory), so neither may be the other, lie in it or hold it."""
    s, t = Path(status_dir).expanduser().resolve(), Path(state_dir).expanduser().resolve()
    if s == t or t in s.parents or s in t.parents:
        return ["the status directory is the state directory, or one lies in the other: each holds a pi5-status.json of its own"]
    return []


def parse_kept(data: Optional[bytes]) -> Dict[str, Any]:
    """What the status directory's two records last said, from status-kept.json's bytes: {"status": {"image_id" (a
    config digest or None), "result" (one of RESULTS)} or None, "pi5": {"image_id", "result"} or None}. No bytes, or
    bytes of another form, read as nothing kept; a part of another form reads as None."""
    out: Dict[str, Any] = {"status": None, "pi5": None}
    try:
        got = json.loads(data) if data is not None and len(data) <= STATUS_MAX_BYTES * 4 else None
    except ValueError:
        return out
    if not isinstance(got, dict):
        return out
    st = got.get("status")
    if (isinstance(st, dict) and set(st) - {"at"} == {"image_id", "result"} and (st["image_id"] is None or image_id_ok(st["image_id"]))
            and isinstance(st["result"], str) and st["result"] in RESULTS):
        out["status"] = {"image_id": st["image_id"], "result": st["result"]}
        if ota_update.age(st.get("at"), 0.0) is not None:   # only where the status directory is shared (Updater.shares)
            out["status"]["at"] = st["at"]
    pi5 = got.get("pi5")
    if (isinstance(pi5, dict) and set(pi5) == {"image_id", "result"} and image_id_ok(pi5["image_id"])
            and isinstance(pi5["result"], str) and pi5["result"] in PI5_SEEN_RESULTS):
        out["pi5"] = {"image_id": pi5["image_id"], "result": pi5["result"]}
    return out


def parse_record(data: Optional[bytes]) -> Optional[Dict[str, Any]]:
    """The record in hand from record.json's bytes; None when there is none or it is of another form."""
    try:
        r: Any = json.loads(data) if data is not None else None
        ok = (isinstance(r, dict) and set(r) - {"looked"} == {"version", "mark", "image_id", "scenario", "result", "pi5"}
              and r["version"] == 1
              and isinstance(r["mark"], str) and (r["image_id"] is None or image_id_ok(r["image_id"]))
              and (r["scenario"] is None or scenario_ok(r["scenario"])) and r["result"] in (None, "applied"))
        if ok and "looked" in r:
            at = r["looked"]
            ok = set(at) == {"kind", "sequence"} and at["kind"] in KINDS and type(at["sequence"]) is int and at["sequence"] > 0
        if ok and r["pi5"] is not None:
            p = r["pi5"]
            ok = (set(p) == {"statement", "signature", "begun"} and isinstance(p["begun"], bool)
                  and all(isinstance(base64.b64decode(p[k], validate=True), bytes) for k in ("statement", "signature")))
    except (ValueError, TypeError):
        return None
    return r if ok else None


def pi5_left(state_dir: Any, image_id: str, payload: Optional[str]) -> Optional[str]:
    """The result a push that nobody waited for left in pi5-status.json for this image and payload, or None."""
    try:
        got = json.loads((Path(state_dir) / PI5_STATUS).read_bytes())
    except (OSError, ValueError):
        return None
    if isinstance(got, dict) and got.get("image_id") == image_id and got.get("payload") == payload \
            and isinstance(got.get("result"), str) and got["result"] in PI5_SEEN_RESULTS:
        return str(got["result"])
    return None


def free_bytes(directory: Any) -> Optional[int]:
    """What this process may still write into the directory's file system; None when it cannot be read."""
    try:
        v = os.statvfs(str(directory))
    except OSError:
        return None
    return v.f_bavail * v.f_frsize


def take_lock(path: Any) -> int:
    """A non-blocking exclusive flock on the scenario lock, returned as the open descriptor that holds it. The file is
    opened read-only and never created (the bridge's host file; one made here would be root's and refuse the bridge).
    Refused at step 8 when it cannot be opened, is not a regular file, or someone holds it."""
    import fcntl
    lock_path = str(path)
    try:
        fd = os.open(lock_path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except OSError as exc:
        raise Refused("8", "the scenario lock cannot be opened (%s), so it cannot be tested" % (exc.strerror or type(exc).__name__)) from None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise Refused("8", "the scenario lock is not a regular file")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Refused("8", "the scenario lock is held") from None
    except BaseException:
        os.close(fd)
        raise
    return fd


def take_reconcile_lock(state_dir: Any) -> Optional[int]:
    """A non-blocking exclusive flock on <state>/reconcile.lock (made 0600 if absent, opened without following a link,
    never removed), returned as the descriptor that holds it; None when another process holds it. OSError
    when it cannot be opened."""
    import fcntl
    fd = os.open(str(Path(state_dir) / RECONCILE_LOCK), os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return None
    except BaseException:
        os.close(fd)
        raise
    return fd


def valid_until(value: str) -> float:
    """--valid-until's UTC time (YYYY-MM-DDTHH:MM:SSZ) as seconds since the epoch; ValueError for any other form."""
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", value):
        raise ValueError("--valid-until is not YYYY-MM-DDTHH:MM:SSZ (UTC)")
    return datetime.datetime.strptime(value, VALID_UNTIL_FORM).replace(tzinfo=datetime.timezone.utc).timestamp()


def chown_root(path: str, uid: int, gid: int) -> None:
    """os.chown when this process is root (reconcile at boot), else nothing: a login cannot give a directory away."""
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        os.chown(path, uid, gid)


def run_hook(argv: Sequence[str]) -> int:
    """--after-start: argv (the container's name already appended), no shell, under AFTER_START_TIMEOUT_S. Its exit
    status; -1 when it timed out, -2 when it could not be started."""
    try:
        p = subprocess.run(list(argv), capture_output=True, text=True, timeout=AFTER_START_TIMEOUT_S, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return -1
    except OSError:
        return -2
    return p.returncode


def kuksa_source(address: str, token_file: Optional[str] = None) -> Any:
    """The health check's source through kuksa-client: the one place ota_kuksa is imported."""
    import ota_kuksa
    return ota_kuksa.KuksaSource(address, token_file)


# --- the release checks' inputs -------------------------------------------------------------------------------

def gate_armed_and_parked(armed_marker: Any, source_now: Callable[[], Any], log: Callable[..., None], rule: str = "speed",
                          sleep: Callable[[float], None] = time.sleep, seconds: int = STANDSTILL_S, bench: bool = False) -> None:
    """The may-run gate's first two conditions, shared with ota_pi5: the ota-armed marker set and the vehicle
    parked (is_parked through `source_now()`, None when there is no source); Refused at may-run, else None. A
    `parked` line is logged either way."""
    if not os.path.exists(str(armed_marker)):
        raise Refused("may-run", "the ota-armed marker is not set")
    if not is_parked(source_now, log, rule, sleep, seconds, bench):
        raise Refused("may-run", "the vehicle is not parked")


def reads_parked(source_now: Callable[[], Any], log: Callable[..., None], leaf: str = SPEED_LEAF, bench: bool = False) -> bool:
    """Whether one of PARKED's leaves reads as in a parked car through `source_now()`: a number of 0, and true for SWITCHES.
    Without `bench` a switch does not count while MARK_LEAF says that it is a simulated car's. The source gives that mark for
    ota_kuksa.MARK_MAX_AGE_S after its last write. A databroker that does not serve the mark has none."""
    source = source_now()
    value: Any = None
    if source is not None:
        asks_mark = leaf in SWITCHES and not bench
        try:
            try:
                got = source.read([leaf, MARK_LEAF] if asks_mark else [leaf])
            except ota_health.NotServed:
                if not asks_mark:
                    raise
                got = source.read([leaf])
            value = got.get(leaf)
            if asks_mark and value is True and got.get(MARK_LEAF) == SIMULATED:
                log("parked-simulated", leaf=leaf)
                return False
        except Exception as exc:  # noqa: BLE001 -- a value that cannot be read is not parked, logged by its kind
            log("speed-error", error=type(exc).__name__)
    if leaf in SWITCHES:
        return value is True
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value == 0


def is_parked(source_now: Callable[[], Any], log: Callable[..., None], rule: str = "speed",
              sleep: Callable[[float], None] = time.sleep, seconds: int = STANDSTILL_S, bench: bool = False) -> bool:
    """The `ota` section's `parked`: every leaf of PARKED[rule] reads as in a parked car (reads_parked); one that cannot be read
    is not parked. With any rule but speed they are read once a second for `seconds`, and the first other value ends it.
    0 is one reading: a look at a car, never the word that it is parked."""
    if rule == "speed":
        parked = reads_parked(source_now, log)
        log("parked", parked=parked)
        return parked
    for i in range(seconds + 1):
        if i:
            sleep(1.0)
        for leaf in PARKED[rule]:
            if not reads_parked(source_now, log, leaf, bench):
                log("parked", parked=False, rule=rule, leaf=leaf)
                return False
    log("parked", parked=True, rule=rule)
    return True


# --- the Pi 5's push binary and its hand-over ------------------------------

def gate_clock(time_state: Any, want: str = TIME_STATE_NETWORK) -> None:
    """The clock's gate, shared with ota_pi5: Refused at may-run unless the time gate's file reads `want`."""
    try:
        with open(str(time_state), "rb") as f:
            word = f.read(64).strip()
    except OSError as exc:
        raise Refused("may-run", "the clock is not checked: the time state cannot be read (%s)"
                      % (exc.strerror or type(exc).__name__)) from None
    if word != want.encode("ascii"):
        raise Refused("may-run", "the clock is not checked: the time state is not %s" % want)


def pi5_login(home: str) -> int:
    """The uid of the login the deploy set is of, the owner of the Updater's `home`; -1, no uid, when it cannot be read."""
    try:
        return os.stat(home).st_uid
    except OSError:
        return -1


def pi5_binary(path: str, pin: str, home: str) -> int:
    """The push binary at `path` opened without following a link or waiting on a FIFO: a regular file owned by root, this
    process's login or the deploy login (pi5_login: in the unit this process is root), writable by neither group nor
    others, whose sha256 (read from the descriptor) is `pin` (64 hex). The open descriptor, which the spawn executes, so
    what runs is the file hashed, whatever the path names by then; Refused at pi5-binary otherwise, with no spawn."""
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NONBLOCK", 0))
    except OSError as exc:
        raise Refused("pi5-binary", "the push binary cannot be opened as a regular file (%s)" % (exc.strerror or type(exc).__name__)) from None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise Refused("pi5-binary", "the push binary is not a regular file")
        if st.st_uid not in (0, os.getuid(), pi5_login(home)):
            raise Refused("pi5-binary", "the push binary is owned by neither root nor the login")
        if st.st_mode & 0o022:
            raise Refused("pi5-binary", "the push binary is writable by group or others")
        h = hashlib.sha256()
        while True:
            chunk = os.read(fd, 1 << 20)
            if not chunk:
                break
            h.update(chunk)
        if h.hexdigest() != pin:
            raise Refused("pi5-binary", "the push binary's sha256 is not pi5.push_sha256")
    except BaseException:
        os.close(fd)
        raise
    return fd


def pi5_frame(statement: bytes, signature: bytes) -> bytes:
    """The hand-over's one stdin frame: its header line, the statement's bytes ota-lite verified, the signature."""
    head = "%s %d %d %s\n" % (PI5_HANDOVER, len(statement), len(signature), hashlib.sha256(statement).hexdigest())
    return head.encode("ascii") + statement + signature


def _kill_group(pid: int, sig: int) -> None:
    try:
        os.killpg(pid, sig)
    except (ProcessLookupError, PermissionError):
        pass


def _kill_session(sid: int) -> None:
    """SIGKILL to every process of session `sid`, the spawned push's own: the push runs each tool in a process group of its
    own, which a kill of the push's group never reaches. Looked through again until none is left (a tool may have been
    starting another), a bounded number of times (a process the kernel holds ends when it is let go)."""
    for _ in range(50):
        left = False
        for d in os.listdir("/proc"):
            if not d.isdigit():
                continue
            try:
                with open("/proc/%s/stat" % d, "rb") as f:
                    fields = f.read().rpartition(b")")[2].split()           # state, ppid, pgrp, session, ...
                if int(fields[3]) == sid and fields[0] not in (b"Z", b"X"):
                    left = True
                    os.kill(int(d), signal.SIGKILL)
            except (OSError, IndexError):                                   # it ended meanwhile
                continue
        if not left:
            return
        time.sleep(0.02)


def pi5_said(err: int) -> str:
    """The push's one line in the file `err` its stderr went to, without its prefix, when it is of PI5_SAID's form (one
    of the push's fixed texts); else ""."""
    m = PI5_SAID.match(os.pread(err, PI5_SAID_MAX, 0).decode("ascii", "replace"))
    return m.group(1) if m else ""


def pi5_spawn(fd: int, args: Sequence[str], frame: bytes, cwd: str, bound: float,
              grace: float = PI5_PUSH_GRACE_S, token_file: Optional[str] = None) -> Tuple[str, int, str]:
    """/proc/self/fd/<fd> run with `args`, no shell, the fixed environment, every other descriptor closed, `cwd`, a session
    and process group of its own, the frame on stdin then EOF (a push that stops reading early is read by its exit, not as
    a broken pipe), stderr to a file in memory. ("exit", status), ("signal", number) or ("timeout", 0), each with
    pi5_said's line: at `bound` the group gets SIGTERM and `grace` to end. Whatever the end, nothing of the push's session
    outlives this call (_kill_session)."""
    env = dict(PI5_ENV) if token_file is None else dict(PI5_ENV, **{VSS_TOKEN_ENV: token_file})
    err = os.memfd_create("pi5-stderr")
    try:
        p = subprocess.Popen(["/proc/self/fd/%d" % fd] + list(args), stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                             stderr=err, env=env, cwd=cwd, close_fds=True, pass_fds=(fd,),
                             start_new_session=True)
        timed_out = False
        try:
            p.communicate(frame, timeout=bound)
        except subprocess.TimeoutExpired:
            timed_out = True
            _kill_group(p.pid, signal.SIGTERM)
            try:
                p.wait(timeout=grace)
            except subprocess.TimeoutExpired:
                pass
        finally:
            _kill_session(p.pid)
            p.wait()
        said = pi5_said(err)
    finally:
        os.close(err)
    if timed_out:
        return "timeout", 0, said
    rc = p.returncode
    return ("signal", -rc, said) if rc < 0 else ("exit", rc, said)


def pi5_outcome(how: str, code: int, said: str, state_dir: Any, image_id: str) -> Dict[str, Any]:
    """The hook's mapping of the push's exit to its `pi5` line's fields (or `pi5-error`'s, with "error"): 0 applied, 1 the
    result pi5-status.json holds for `image_id` (a push refused before it read the statement names no image; `applied` is
    exit 0's alone, so there it is another push's), 2 refused at handover for the reason the push `said`, 3 refused at lock
    with the earlier pi5-status.json standing (not read: it is another push's); anything else, a signal or the bound an
    error of that kind only."""
    if how == "timeout":
        return {"error": "timeout"}
    if how == "signal":
        return {"error": "signal-%d" % code}
    if code == 0:
        return {"result": "applied"}
    if code == 1:
        try:
            got = json.loads((Path(state_dir) / PI5_STATUS).read_bytes())
        except (OSError, ValueError):
            got = None
        if isinstance(got, dict) and (
                (got.get("image_id") == image_id and got.get("result") in ("rolled-back", "refused", "unreachable"))
                or ("image_id" in got and got["image_id"] is None and got.get("result") == "refused")):
            return {"result": got["result"]}
        return dict({"error": "no-status"}, **({"reason": said} if said else {}))
    if code == 2:
        return {"result": "refused", "step": "handover", "reason": said or "the push refused its command line or the hand-over"}
    if code == 3:
        return {"result": "refused", "step": "lock",
                "reason": "the push was refused at its lock ota-pi5.lock or at the earlier pi5-status.json, which stands "
                          "(ota-pi5.jsonl names an unusable one)"}
    return {"error": "exit-%d" % code}


def pi5_lock(state_dir: Any) -> int:
    """The push's lock (ota-pi5.lock) for the one refusal the hook writes itself, taken as the push takes it, not waiting:
    the open descriptor, or Refused at lock."""
    import fcntl
    try:
        fd = os.open(str(Path(state_dir) / PI5_LOCK),
                     os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0), 0o600)
    except OSError as exc:
        raise Refused("lock", "the lock %s cannot be opened as a regular file (%s)" % (PI5_LOCK, exc.strerror or type(exc).__name__)) from None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise Refused("lock", "the lock %s is not a regular file" % PI5_LOCK)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise Refused("lock", "another push holds the lock %s" % PI5_LOCK) from None
    except BaseException:
        os.close(fd)
        raise
    return fd


def pi5_refuse(state_dir: Any, wall: Callable[[], float], image_id: str, reason: str) -> None:
    """A statement refused here at `payload`, without the push, under pi5_lock: the earlier pi5-status.json removed, the
    push's log line (when it can be written) and pi5-status.json `refused`, as ota_pi5.py writes them."""
    state = Path(state_dir)
    try:
        os.unlink(str(state / PI5_STATUS))
    except FileNotFoundError:
        pass
    line = {"t_wall": round(wall(), 3), "event": "refused", "step": "payload", "reason": reason}
    try:
        fd = os.open(str(state / PI5_LOG), os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
                     | getattr(os, "O_NONBLOCK", 0), 0o600)
        try:
            if stat.S_ISREG(os.fstat(fd).st_mode):
                os.write(fd, (json.dumps(line, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii"))
        finally:
            os.close(fd)
    except OSError:
        pass
    status = json.dumps({"image_id": image_id, "payload": None, "result": "refused"}, separators=(",", ":"))
    _atomic_write(state, PI5_STATUS, PI5_STATUS_TMP, status.encode("ascii"), 0o644)


def pi5_adb_image() -> Optional[str]:
    """The adb server image's pinned ID (sdv/aaos/adb_image.json, read through adb_image.py), or None when it is unset or
    outside its form."""
    aaos = str(Path(__file__).resolve().parents[1] / "aaos")
    if aaos not in sys.path:
        sys.path.append(aaos)
    import adb_image
    try:
        return adb_image.image_pin()["id"]
    except adb_image.PinError:
        return None


def l4t_release(path: Any) -> str:
    """'R<release>.<revision>' from the L4T release file's first line ('# R39 (release), REVISION: 2.1, GCID: ...' is
    R39.2.1: the file writes the release and the revision apart). ValueError, naming no value, when the file cannot be
    read or its first line is not of that form."""
    try:
        with open(str(path), "rb") as f:
            data = f.read(L4T_FILE_MAX_BYTES + 1)
    except OSError as exc:
        raise ValueError("the L4T release file cannot be read (%s)" % (exc.strerror or type(exc).__name__)) from None
    m = _L4T.match(data.split(b"\n", 1)[0].decode("ascii", "replace"))
    if m is None:
        raise ValueError("the L4T release file's first line is not '# R<release> (release), REVISION: <a>.<b>, ...'")
    return "R%s.%s.%s" % m.groups()[:3]


def version_tuple(v: str) -> Tuple[int, ...]:
    return tuple(int(p) for p in v.split("."))


def _read_regular(where: Path, limit: int, what: str) -> bytes:
    """At most `limit` bytes of a regular file opened without following a link and without blocking; ValueError when it
    is missing (FileNotFoundError), a link or anything but a regular file, or over `limit`."""
    fd = os.open(str(where), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("the %s is not a regular file" % what)
        data = os.read(fd, limit + 1)
    finally:
        os.close(fd)
    if len(data) > limit:
        raise ValueError("the %s is over %d bytes" % (what, limit))
    return data


def statement_from_blobs(blobs: Dict[str, bytes]) -> Tuple[bytes, bytes]:
    """(statement.json, statement.sig) from the blobs of a statement image's save stream: exactly one image manifest,
    1 to STATEMENT_LAYERS_MAX layers each in the save, and across them exactly one regular file of each name (at the
    layer's root, './' allowed) within its size bound. ValueError otherwise. The bytes are only read here; what they
    are worth is release.verify's to say."""
    mans: List[Dict[str, Any]] = []
    for raw in blobs.values():
        try:
            v = json.loads(raw)
        except (ValueError, RecursionError):
            continue
        if isinstance(v, dict) and v.get("mediaType") in ota_docker.MANIFEST_TYPES:
            mans.append(v)
    if len(mans) != 1:
        raise ValueError("the statement image's save holds %d image manifests, not one" % len(mans))
    layers = mans[0].get("layers")
    if not isinstance(layers, list) or not 1 <= len(layers) <= STATEMENT_LAYERS_MAX:
        raise ValueError("the statement image has not 1 to %d layers" % STATEMENT_LAYERS_MAX)
    limits = {STATEMENT_NAME: release.MAX_BYTES, SIGNATURE_NAME: release.SIG_BYTES}
    found: Dict[str, List[bytes]] = {STATEMENT_NAME: [], SIGNATURE_NAME: []}
    for layer in layers:
        digest = layer.get("digest") if isinstance(layer, dict) else None
        blob = blobs.get(digest) if isinstance(digest, str) else None
        if blob is None:
            raise ValueError("a layer of the statement image is not in its save")
        try:
            with tarfile.open(fileobj=io.BytesIO(blob), mode="r:*") as tf:
                for m in tf:
                    name = m.name[2:] if m.name.startswith("./") else m.name
                    if name not in found:
                        continue
                    if not m.isreg() or m.size > limits[name]:
                        raise ValueError("%s in the statement image is not a regular file of at most %d bytes" % (name, limits[name]))
                    f = tf.extractfile(m)
                    found[name].append(f.read() if f is not None else b"")
        except (tarfile.TarError, EOFError, OSError, zlib.error):
            raise ValueError("a layer of the statement image is not a tar") from None
    for name, got in found.items():
        if len(got) != 1:
            raise ValueError("the statement image holds %d files %s, not one" % (len(got), name))
    return found[STATEMENT_NAME][0], found[SIGNATURE_NAME][0]


def _sync_dir(directory: Path) -> None:
    """fsync a directory, so a rename in it survives a power cut (POSIX; elsewhere a directory cannot be opened)."""
    if os.name != "posix":
        return
    fd = os.open(str(directory), os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _new_state() -> Dict[str, Any]:
    return {"version": 1, "current": None, "previous": None, "scenario": None, "starts": []}


def lookup_tag(kind: str, sequence: int) -> str:
    """The tag the statement of `kind` and `sequence` stands under in sdv-twin/releases (rel-0007, test-0001, rel-10000)."""
    return STATEMENT_TAGS[kind] % sequence


def _new_release() -> Dict[str, Any]:
    return {"version": 3, "admitted": {}, "spent": {k: None for k in KINDS},
            **{k: {"sequence": None, "image_id": None} for k in KINDS}}


_ADMITTED_KEYS = {"name", "app_version", "ref", "allowed_scenarios", "sequence", "kind"}


def _sequence_ok(seq: Any) -> bool:
    return isinstance(seq, int) and not isinstance(seq, bool) and 1 <= seq <= release.SEQUENCE_MAX


def _release_ok(r: Any) -> bool:
    if not (isinstance(r, dict) and set(r) == set(_new_release()) and r["version"] == 3 and isinstance(r["admitted"], dict)
            and isinstance(r["spent"], dict) and set(r["spent"]) == set(KINDS)):
        return False
    for kind in KINDS:
        inst = r[kind]
        if not (isinstance(inst, dict) and set(inst) == {"sequence", "image_id"}):
            return False
        seq, img = inst["sequence"], inst["image_id"]
        if (seq is None) != (img is None) or (seq is not None and not (_sequence_ok(seq) and image_id_ok(img))):
            return False
        spent = r["spent"][kind]
        if spent is None:
            if seq is not None:
                return False
        elif not (_sequence_ok(spent) and (seq is None or spent >= seq)):
            return False
    return all(image_id_ok(k) and isinstance(v, dict) and set(v) == _ADMITTED_KEYS and isinstance(v["name"], str)
               and isinstance(v["app_version"], str) and isinstance(v["ref"], str) and isinstance(v["allowed_scenarios"], list)
               and all(scenario_ok(s) for s in v["allowed_scenarios"]) and _sequence_ok(v["sequence"]) and v["kind"] in KINDS
               for k, v in r["admitted"].items())


def _image_rec_ok(v: Any) -> bool:
    return v is None or (isinstance(v, dict) and set(v) == {"image_id", "name", "app_version", "ref"}
                         and all(isinstance(v[k], str) for k in v) and image_id_ok(v["image_id"]))


# --- the updater -----------------------------------------------------------------------------------------------------

class _Answers:
    """A health check's source, which remembers whether the databroker answered every read."""

    def __init__(self, source: Any) -> None:
        self._source, self._reads, self._failed = source, 0, False

    def read(self, paths: Sequence[str]) -> Dict[str, Any]:
        self._reads += 1
        try:
            return dict(self._source.read(paths))
        except ota_health.NotServed:                         # an answer: this databroker lacks the leaves
            raise
        except Exception:
            self._failed = True
            raise

    def answered(self, paths: Sequence[str]) -> bool:
        """A check that ended before its first read, with the container, asks once now."""
        if self._reads == 0:
            try:
                self.read(paths)
            except Exception:  # noqa: BLE001 -- noted by read()
                pass
        return not self._failed


class Updater:
    """One host's updater over a loaded manifest. poll_once() reads the spool once and processes a new record."""

    def __init__(self, manifest: Dict[str, Any], state_dir: Any, *, spool_dir: Any = SPOOL_DIR, status_dir: Any = STATUS_DIR,
                 runtime_dir: Any = RUNTIME_DIR, docker_config: Any = DOCKER_CONFIG_DIR, marker: Any = TWIN_CONTROL_MARKER,
                 lock: Any = SCENARIO_LOCK, registry_file: Any = None, cpuset: Optional[str] = None,
                 after_start: Optional[Sequence[str]] = None, home: Optional[str] = None, kuksa: str = KUKSA_ADDRESS,
                 docker: Any = None, source_factory: Optional[Callable[[], Any]] = None,
                 clock: Callable[[], float] = time.monotonic, wall: Callable[[], float] = time.time,
                 sleep: Callable[[float], None] = time.sleep, hook: Callable[[Sequence[str]], int] = run_hook,
                 wait_databroker: float = 0.0, valid_until: Optional[float] = None,
                 chown: Callable[[str, int, int], None] = chown_root,
                 armed_marker: Any = OTA_ARMED_MARKER, measurement_marker: Any = MEASUREMENT_MARKER,
                 l4t_file: Any = L4T_RELEASE_FILE, vss_gen: Any = None, openssl: str = "openssl", proc: Any = "/proc",
                 ip: str = "ip", sys_net: Any = "/sys/class/net", pi5_bound: Optional[float] = None,
                 time_state: Any = TIME_STATE_FILE, feed_peer: Optional[str] = None, vss_auth: Optional[str] = None,
                 place: Optional[str] = None, manifest_file: Any = None) -> None:
        self.manifest, self.manifest_file = manifest, manifest_file
        self.places: List[str] = list(manifest.get("places", ()))    # the applications with a place of their own
        self.place, self.shares = place, bool(self.places)           # this updater's; shares: others write the status directory too
        self.container = of_place(APP_CONTAINER, place)
        self._known = False                                  # the record in hand is known to be this place's
        self.wait_databroker, self.valid_until, self.chown = wait_databroker, valid_until, chown   # reconcile's
        self._retry = False                                  # run's: the last reconcile touched nothing
        self._held = False                                   # run's: the last reconcile ended at the hour's bound
        self._room_for = 0                                   # the starts that reconcile may need: its candidates
        self._owed: Optional[str] = None                     # a result whose status waits for Docker to answer
        self._again_at: Optional[float] = None               # run's: when to reconcile again after an unreadable image
        self._blind_at: Optional[float] = None               # no start without the databroker's answer before this (_starts_blind)
        self._app_at: Optional[float] = None               # run's: when the app was last looked at (_check_app)
        self._down: Optional[str] = None                     # run's: the image that exited, until a reconcile ends it
        self._unparked = False                               # run's: a version waits for a parked vehicle
        self._app_said_at: Optional[float] = None            # when app-state.json was last written
        self._app_unsaid = False                             # ... and that it could not be, said once
        self._measured = False                               # run's: the last reconcile found a measurement marked
        self._owed_answers = False                           # the owed status answers the record in hand
        self._run_failed = False                             # the last `docker run` itself failed
        self._unread = False                                 # the last check failed, and the databroker did not answer all of it
        self._waits = False                                  # a new record waits for a reconcile beside it (said once)
        self._due: List[Tuple[str, Optional[bytes]]] = []    # the state's writes not yet on disk, in order (_put)
        self._due_said = self._log_said = False              # ... and the log's: each said once
        self._late: List[bytes] = []                         # log lines not yet written
        self._lost = 0                                       # log lines beyond LOG_KEEP
        self._restarts, self._restarted_at = 0, 0.0          # run's: the starts of an exited app, and the last one's time
        self.ota: Optional[Dict[str, Any]] = manifest.get("ota")
        self.pi5: Optional[Dict[str, Any]] = manifest.get("pi5")
        self.parked_rule: str = (self.ota or {}).get("parked", "speed")
        self.bench: bool = ota_manifest.is_bench(manifest)
        self.proc, self.ip, self.sys_net, self.kuksa = proc, ip, sys_net, kuksa   # the push's inputs
        self.pi5_bound = PI5_PUSH_BOUND_S if pi5_bound is None else pi5_bound     # the spawned push's bound
        self._verified: Optional[Dict[str, Any]] = None     # this record's statement as ota-lite verified it
        self._offer: Optional[Dict[str, Any]] = None         # the update the user is told about, until it is answered
        self._accepted: Optional[str] = None                 # the digest of the statement the user was shown
        self._refused_at: Optional[str] = None               # the step the record in hand was refused at
        self._gated_at = 0.0                                 # when the may-run gate last passed
        self._let_go_said = False                            # a gap in the request is in the log
        self._asking: Optional[ota_update.Renewed] = None    # the request to prevent driving, renewed while it is meant
        self._look = self._quiet = False                     # a look at a statement that spends nothing; no log lines
        self._update_due = False                             # update.json is not yet written as the state has it
        self._switched: Optional[str] = None                 # the image this record switched to
        self.armed_marker, self.measurement_marker, self.l4t_file = Path(armed_marker), Path(measurement_marker), Path(l4t_file)
        self.vss_auth = vss_auth
        self.token_file = None if vss_auth is None else "%s/%s/token" % (vss_auth, VSS_READER)
        self.vss_gen = None if vss_gen is None else Path(vss_gen)
        self.time_state, self.feed_peer = Path(time_state), feed_peer
        self.openssl = openssl
        self.state_dir = Path(state_dir)
        self.spool_dir, self.status_dir, self.runtime_dir = Path(spool_dir), Path(status_dir), Path(runtime_dir)
        self.docker_config, self.marker, self.lock = Path(docker_config), Path(marker), Path(lock)
        self.registry_file = registry_file
        if cpuset is not None:
            cpu_list(cpuset, "", "the cpuset")
        self.cpuset = cpuset
        self.after_start = list(after_start) if after_start else None
        self.home = home if home is not None else os.path.expanduser("~")
        self.docker = docker if docker is not None else ota_docker.Docker()
        self.source_factory = source_factory if source_factory is not None else (
            lambda: kuksa_source(kuksa) if self.token_file is None else kuksa_source(kuksa, self.token_file))
        self.clock, self.wall, self.sleep, self.hook = clock, wall, sleep, hook
        self._source: Any = None
        self._admitting: Optional[str] = None
        self._looked: Optional[Dict[str, Any]] = None        # where the lookup of the record in hand goes on
        self._looking: Optional[Dict[str, Any]] = None       # and where that for an offer does, with the record's mark
        self._reload()
        self._read_one = False                               # a statement for this record was read
        self._unchecked = False                              # and this host could not check it
        self._clocks = (self.wall(), self.clock())           # the pair _recent_starts tells a step of the wall clock by
        # a start stamped ahead of the clock (it was set back while no updater ran) counts from now, not until it catches up:
        # once here and written down, since _reload() reads the file again and _recent_starts() moves the starts with a step
        starts = [min(t, self._clocks[0]) for t in self.state["starts"]]
        if starts != self.state["starts"]:
            self.state["starts"] = starts
            self._save_state()

    # -- the state, the mark, the log --

    def _put(self, name: str, data: Optional[bytes]) -> bool:
        """One file of the state directory written (synced, renamed, the directory synced) or, with None, removed. True
        when it and every write before it are on disk. A write that fails raises nothing: it and all later ones are kept in
        order and tried again at the next one and at each poll, so the disk always holds what a power cut at some moment
        would have left, which reconcile knows how to finish."""
        if self._due and self._due[-1][0] == name:
            self._due[-1] = (name, data)
        else:
            self._due.append((name, data))
        return self._flush()

    def _flush(self) -> bool:
        while self._due:
            name, data = self._due[0]
            try:
                if data is not None:
                    _atomic_write(self.state_dir, name, "." + name + ".tmp", data, 0o600)
                elif os.path.lexists(str(self.state_dir / name)):
                    os.unlink(str(self.state_dir / name))
                _sync_dir(self.state_dir)
            except OSError as exc:
                if not self._due_said:
                    self._due_said = True
                    self.log("state-error", file=name, error=exc.strerror or type(exc).__name__)
                return False
            self._due.pop(0)
        self._due_said = False
        return True

    def _bytes(self, name: str) -> Optional[bytes]:
        """A state file as last written, the disk behind or not; None when there is none."""
        for due, data in reversed(self._due):
            if due == name:
                return data
        try:
            return (self.state_dir / name).read_bytes()
        except FileNotFoundError:
            return None

    def _reload(self) -> None:
        """The state, the releases and the record in hand read from the disk: another process's reconcile may have moved them."""
        if self._flush():
            self.state = self._load_state()
            self.release = self._load_release()
            rec = parse_record(self._bytes(RECORD_FILE))
            self._record = rec if rec is not None and rec["mark"] == self._read_mark() else None
            self._update = ota_update.parse_update(self._bytes(ota_update.UPDATE_FILE))

    def _put_record(self) -> bool:
        return self._put(RECORD_FILE, json.dumps(self._record, sort_keys=True, separators=(",", ":")).encode("utf-8"))

    def _drop_record(self) -> None:
        self._record = None
        self._put(RECORD_FILE, None)

    def _parse(self, name: str, data: bytes) -> Any:
        try:
            return json.loads(data.decode("utf-8"))
        except (ValueError, RecursionError):
            raise self._fault(name, "%s is not ota-lite's: it is not JSON" % (self.state_dir / name)) from None

    def _fault(self, name: str, what: str) -> StateFault:
        """The stop for a person: one log line saying which file and what to do; main() ends with EXIT_STATE."""
        self.log("state-fault", file=name, todo="put the file right or move it away (README, A state file of another form), then unit start")
        return StateFault(what)

    def _load_state(self) -> Dict[str, Any]:
        p = self.state_dir / STATE_FILE
        if not p.exists():
            return _new_state()
        st = self._parse(STATE_FILE, p.read_bytes())
        ok = (isinstance(st, dict) and set(st) == set(_new_state()) and st["version"] == 1 and _image_rec_ok(st["current"])
              and _image_rec_ok(st["previous"]) and (st["scenario"] is None or scenario_ok(st["scenario"]))
              and isinstance(st["starts"], list) and all(isinstance(t, (int, float)) and not isinstance(t, bool) for t in st["starts"]))
        if not ok:
            raise self._fault(STATE_FILE, "the state file %s is not the updater's" % p)
        return st

    def _save_state(self) -> None:
        self._put(STATE_FILE, json.dumps(self.state, sort_keys=True, separators=(",", ":")).encode("utf-8"))

    def _load_release(self) -> Dict[str, Any]:
        p = self.state_dir / RELEASE_FILE
        if not p.exists():
            return _new_release()
        r = self._parse(RELEASE_FILE, p.read_bytes())
        if isinstance(r, dict) and r.get("version") == 2 and "spent" not in r:     # a version 2 file: spent = installed
            r = dict(r, version=3, spent={k: r[k].get("sequence") if isinstance(r.get(k), dict) else None for k in KINDS})
        if not _release_ok(r):
            raise self._fault(RELEASE_FILE, "the release state file %s is not ota-lite's" % p)
        return r

    def _save_release(self) -> None:
        keep = {rec["image_id"] for rec in (self.state["current"], self.state["previous"]) if rec is not None}
        keep |= {self.release[k]["image_id"] for k in KINDS if self.release[k]["image_id"] is not None}  # a record naming it needs no lookup
        j = self._read_journal()                             # a switch not yet finished still needs its images' entries
        keep |= {rec["image_id"] for rec in ((j["current"], j["rollback"]) if j is not None else ()) if rec is not None}
        self.release["admitted"] = {k: v for k, v in self.release["admitted"].items() if k in keep or k == self._admitting}
        self._put(RELEASE_FILE, json.dumps(self.release, sort_keys=True, separators=(",", ":")).encode("utf-8"))

    def _keep_identity(self, v: Dict[str, Any]) -> None:
        """identity.json: the verified statement of the image about to be started, beside those of the images still admitted."""
        kept = ota_update.parse_identity(self._bytes(ota_update.IDENTITY_FILE))
        kept = {k: x for k, x in kept.items() if k in self.release["admitted"]}
        kept[v["image_id"]] = (v["data"], v["sig"])
        self._put(ota_update.IDENTITY_FILE, ota_update.identity_bytes(kept))

    def _read_journal(self) -> Optional[Dict[str, Any]]:
        data = self._bytes(JOURNAL_FILE)
        if data is None:
            return None
        j = self._parse(JOURNAL_FILE, data)
        keys = {"version", "state", "current", "rollback"}
        if not (isinstance(j, dict) and set(j) - {"status_pending", "unreadable", "waiting"} == keys and j["version"] == 1
                and ("waiting" not in j or image_id_ok(j["waiting"]))
                and isinstance(j.get("unreadable", []), list) and all(image_id_ok(x) for x in j.get("unreadable", []))
                and j["state"] in JOURNAL_STATES and _image_rec_ok(j["current"]) and _image_rec_ok(j["rollback"])
                and j.get("status_pending", "applied") in ("applied", "rolled-back")
                and ("status_pending" not in j or j["state"] == "settled")):
            raise self._fault(JOURNAL_FILE, "the journal %s is not ota-lite's" % (self.state_dir / JOURNAL_FILE))
        return j

    def _write_journal(self, state: str, current: Optional[Dict[str, Any]], rollback: Optional[Dict[str, Any]],
                       pending: Optional[str] = None, unreadable: Sequence[str] = (), waiting: Optional[str] = None) -> None:
        """The journal (_put): it holds across a power cut from the moment this returns with nothing due. `pending` is a
        finished switch's status not yet written;
        `unreadable` the images the last reconcile skipped because their inspect failed while Docker answered; `waiting`
        the image that waits for a parked vehicle."""
        j: Dict[str, Any] = {"version": 1, "state": state, "current": current, "rollback": rollback}
        if pending is not None:
            j["status_pending"] = pending
        if unreadable:
            j["unreadable"] = list(unreadable)
        if waiting is not None:
            j["waiting"] = waiting
        self._put(JOURNAL_FILE, json.dumps(j, sort_keys=True, separators=(",", ":")).encode("utf-8"))

    def _settle(self, pending: Optional[str] = None) -> None:
        self._write_journal("settled", self.state["current"], self.state["previous"], pending=pending)

    def _untouched(self, j: Optional[Dict[str, Any]]) -> None:
        """A switch refused before its stop: what waited in the journal `j` that it found waits on."""
        if j is None or "waiting" not in j:
            self._settle()
        else:
            self._write_journal(j["state"], j["current"], j["rollback"], unreadable=j.get("unreadable", ()), waiting=j["waiting"])

    def _clear_pending(self) -> None:
        """The journal's status_pending taken out: that status is written, or a newer record's takes its place."""
        j = self._read_journal()
        if j is not None and "status_pending" in j:
            self._write_journal(j["state"], j["current"], j["rollback"], unreadable=j.get("unreadable", ()), waiting=j.get("waiting"))

    def _waiting(self) -> Optional[str]:
        """The image the journal says waits for a parked vehicle, or None."""
        j = self._read_journal()
        return None if j is None else j.get("waiting")

    def _say_app(self) -> None:
        """app-state.json as Docker and the journal have it now: whether the app runs, and when it does not, whether a new
        version of it starts at the next stop. Nothing while no app was ever switched to or Docker does not answer. It
        never raises: the next look writes it again."""
        first, self._app_said_at = self._app_said_at is None, self.clock()
        if not first and self.ota is not None and os.path.lexists(str(self.measurement_marker)):
            return                                           # nothing is done beside a measurement: a `running` grows old
        j = self._read_journal()
        recs = [] if j is None else journal_app_recs(j)
        name = recs[0]["name"] if recs else read_app_name(self.status_dir, self.place)
        if j is None or name is None or not (recs or self._mine(name)):
            self._say_others()
            return
        try:
            runs = self._running_image() is not None
        except ota_docker.DockerError:
            return
        # another app that waits does not bring this one's function back
        back = any(rec["image_id"] == j.get("waiting") and rec["name"] == name for rec in recs)
        self._write_app_state(name, APP_RUNS if runs else APP_WAITS if back else APP_MISSING)

    @contextlib.contextmanager
    def _look_beside(self) -> Iterator[None]:
        """The look at the app goes on beside a pull, which can take minutes: else the driver reads that it is not known."""
        done = threading.Event()

        def look() -> None:
            while not done.wait(APP_CHECK_S):
                try:
                    self._say_app()
                except Exception:                            # the journal's fault: the polling thread meets it and says it
                    return
        t = threading.Thread(target=look, daemon=True)
        t.start()
        try:
            yield
        finally:
            done.set()
            t.join()

    def _others(self) -> List[Tuple[str, str, float]]:
        """What the other places' updaters say of their apps; only the first place's updater asks."""
        return [] if self.place is not None else [a for a in (read_app_state(self.status_dir, p) for p in self.places) if a is not None]

    def _say_others(self) -> None:
        """app-state.json from the other places alone: this one has no app to speak of."""
        others = self._others()
        if others:
            self._put_app_state(*worst_app(others, self.wall()))

    def _write_app_state(self, name: str, state: str) -> None:
        others = self._others()
        if not others:
            self._put_app_state(name, state)
            return
        now = self.wall()
        self._put_app_state(*worst_app([(name, state, now), *others], now))

    def _put_app_state(self, name: str, state: str, at: Optional[float] = None) -> None:
        if not self._make_status_dir(quiet=True):
            return
        try:
            write_app_state(self.status_dir, name, state, self.place, at)
            self._app_unsaid = False
        except OSError as exc:
            if not self._app_unsaid:
                self._app_unsaid = True
                self.log("status-error", error=exc.strerror or type(exc).__name__)

    def _may_change(self, repair: bool = False) -> bool:
        """Whether another version than the one that ran may start now: only in a parked vehicle, as the `ota` section's
        `parked` has it. A speed that is not read is not parked. With ota.vehicle.drive_inhibited the vehicle's word that it cannot
        be driven is needed too, and on a host that serves no speed it stands in the speed's place. A `repair` has asked for that
        word and waits VEHICLE_WAIT_S for it. A manifest without that section is a bench's: nothing there drives."""
        if self.ota is None:
            return True
        if not self.manifest.get("serves_no_speed"):
            parked = self._reads_as_parked()
            if not parked or not self._asks_inhibit():
                return parked
        end = self.clock() + (ota_update.VEHICLE_WAIT_S if repair else 0)
        while True:
            why, source = self._vehicle_word()
            if why is None or self.clock() >= end:
                self.log("vehicle", ok=why is None, source=source, energy=False, drive_inhibited=True)
                return why is None
            self.sleep(0.5)

    def _reads_as_parked(self, seconds: int = STANDSTILL_S) -> bool:
        return is_parked(self._source_now, self.log, self.parked_rule, self.sleep, seconds, self.bench)

    def _read_mark(self) -> Optional[str]:
        data = self._bytes(MARK_FILE)
        return None if data is None else data.decode("utf-8")

    def check_log(self) -> None:
        """OSError when the log's path is a link or anything but a regular file: the caller owns the state directory, root
        writes into it. Read at a start and before a record is taken, never in the middle of an act."""
        try:
            mode = os.lstat(str(self.state_dir / LOG_FILE)).st_mode
        except FileNotFoundError:
            return
        if not stat.S_ISREG(mode):
            raise OSError(errno.ELOOP if stat.S_ISLNK(mode) else errno.EINVAL, "the log %s is not a regular file" % LOG_FILE)

    def log(self, event: str, **fields: Any) -> None:
        """One line appended to the log, opened without following a link and without blocking. It never raises: a line that
        cannot be written (a full disk) is kept, LOG_KEEP of them, and written in order when it can be; said once on
        stderr."""
        if self._quiet:
            return
        rec: Dict[str, Any] = {"t_wall": round(self.wall(), 3), "event": event}
        rec.update(fields)
        if len(self._late) < LOG_KEEP:
            self._late.append((json.dumps(rec, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8"))
        else:
            self._lost += 1
        self._write_log()

    def _write_log(self) -> None:
        flags = os.O_RDWR | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        try:
            fd = os.open(str(self.state_dir / LOG_FILE), flags, 0o600)
            try:
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    raise OSError("the log %s is not a regular file" % LOG_FILE)
                while self._late:
                    end = os.lseek(fd, 0, os.SEEK_END)
                    try:
                        _write_all(fd, self._late[0])
                    except OSError:
                        os.ftruncate(fd, end)                # no half line
                        raise
                    self._late.pop(0)
                    if not self._late and self._lost:
                        lost, self._lost = self._lost, 0
                        self._late.append((json.dumps({"t_wall": round(self.wall(), 3), "event": "log-lost", "lines": lost},
                                                      sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8"))
            finally:
                os.close(fd)
        except OSError as exc:
            if not self._log_said:
                self._log_said = True
                print("ota-lite: the log cannot be written (%s): its lines are kept and written later"
                      % (exc.strerror or type(exc).__name__), file=sys.stderr)
            return
        self._log_said = False

    # -- one record --

    def poll_once(self) -> Optional[str]:
        """Read the spool once; process the record when it is not the last one processed. The result written to the
        status, or None when nothing was processed: also when a new record waits, with nothing touched, for a state
        directory that can be written or for a reconcile beside this one to end."""
        if self._owed is not None:
            self._retry_owed()
        data: Optional[bytes] = None
        unreadable: Optional[Refused] = None
        try:
            data = read_spool(self.spool_dir)
        except SpoolRefused as exc:
            unreadable = exc
        if data is not None:
            mark: Optional[str] = "sha256:" + hashlib.sha256(data).hexdigest()
        elif unreadable is not None:
            mark = "unreadable: " + unreadable.reason
        else:
            mark = None
        goes_on = self._record is not None and "looked" in self._record
        if mark is None or mark == self._read_mark():
            if not goes_on:
                if mark is not None and self._offer is not None:     # the spool went back to the record already taken
                    self._offer = None
                    self._withdraw()
                return None
            assert self._record is not None
            mark = self._record["mark"]
        else:
            goes_on = False                                  # a new record takes the place of one still looked up
        self.check_log()
        if not self._flush():
            return None
        self._refused_at = None
        if not goes_on and data is not None and self.ota is not None and "information" in self.ota:
            try:
                assert mark is not None
                if self._user_waits(data, mark):
                    return None
            except Refused as exc:
                unreadable = exc
        try:
            fd = take_reconcile_lock(self.state_dir)         # held through the act: a reconcile beside it ends busy
        except OSError:
            fd = None
        if fd is None:
            if not self._waits:
                self._waits = True
                self.log("record-waits", mark=mark, reason="another reconcile holds the lock, or it cannot be opened")
            return None
        self._waits = False
        try:
            result = self._go_on() if goes_on else self._one_record(data, unreadable, mark)
        finally:
            os.close(fd)
        if result is not None:
            self._finish_record()
        return result

    def _one_record(self, data: Optional[bytes], refused: Optional[Refused], mark: str) -> Optional[str]:
        """The new record of `mark`, from its bytes or as refused already: written down (record.json, then the mark) before
        anything else, acted on, and its status written. None when it could not be written down: it is read again."""
        self._reload()
        self._clear_pending()                                # an earlier record's: this one's status takes its place
        self._verified = self._switched = None
        rec: Dict[str, Optional[str]] = {"image_id": None, "scenario": None}
        if data is not None:
            try:
                rec = parse_spool(data)
            except Refused as exc:
                refused = exc
        self._record = {"version": 1, "mark": mark, "image_id": rec["image_id"], "scenario": rec["scenario"], "result": None, "pi5": None}
        if not (self._put_record() and self._put(MARK_FILE, mark.encode("utf-8"))):
            self._due.clear()                                # nothing was touched: the record is taken when it can be
            self._record = None
            return None
        self._owed, self._owed_answers = None, False
        self._looked = None
        self.log("record", mark=mark)
        return self._act(rec, refused)

    def _go_on(self) -> Optional[str]:
        """The record in hand whose lookup reached its bound: looked up further. Its `looked` stays on disk until its
        statement is found: before that nothing is touched, so a stop leaves a lookup to go on with."""
        self._reload()
        if self._record is None or "looked" not in self._record:
            return None
        self._verified = self._switched = None
        self._looked = self._record.pop("looked")
        return self._act({"image_id": self._record["image_id"], "scenario": self._record["scenario"]}, None)

    def _act(self, rec: Dict[str, Optional[str]], refused: Optional[Refused]) -> Optional[str]:
        """The record acted on and its status written; None when its lookup goes on at the next poll."""
        self._read_one = self._unchecked = self._known = False
        try:
            if refused is not None:
                self._known = refused.step == "consent"          # the user's no to an offer of this place
                raise refused
            self.log("request", image_id=rec["image_id"], scenario=rec["scenario"])
            result = self._decide_and_act(rec)
        except LookupPaused as at:
            assert self._record is not None
            self._record["looked"] = {"kind": at.kind, "sequence": at.sequence}
            self._put_record()
            return None
        except Elsewhere as exc:
            self._leave(str(exc))
            return None
        except Refused as exc:
            if self.place is not None and not self._known:
                self._leave("not known to be this place's: the first place answers (%s)" % exc)
                return None
            self.log("refused", step=exc.step, reason=exc.reason)
            result, self._refused_at = "refused", exc.step
            if self._read_one and exc.step in ("statement", "information", "compat", "anti-rollback"):     # not what a good one waits for
                self._say_fault(FAULT_REFUSED)
            elif self._unchecked:
                self._say_fault(FAULT_UNCHECKED)
        except ota_docker.DockerError as exc:                # only from a read before the act: nothing is touched
            if self.place is not None and not self._known:
                self._leave("Docker does not answer: the first place says it")
                return None
            self.log("refused", step="docker", reason=str(exc))
            result = "refused"
        if result == "rolled-back":
            self._say_fault(FAULT_BACK)
        if self._write_status(result, answers=True):
            self._answered(result)
        return result

    def _leave(self, why: str) -> None:
        """The record in hand is not this place's to answer: it stays marked as processed, and no status is written."""
        self.log("elsewhere", reason=why)
        self._drop_record()

    def claim_state_dir(self) -> None:
        """The state directory marked as this place's, so that no other place's updater starts on it (place_problems)."""
        assert self.place is not None
        if not (self.state_dir / PLACE_FILE).exists():
            _atomic_write(self.state_dir, PLACE_FILE, "." + PLACE_FILE + ".tmp", (self.place + "\n").encode("ascii"), 0o644)
            _sync_dir(self.state_dir)

    def _mine(self, name: str) -> bool:
        """Whether this updater's place is the application's: its own place, or the first one for an app that has none."""
        return name == self.place if self.place is not None else name not in self.places

    def _manifest_now(self) -> Dict[str, Any]:
        """The manifest file as it is now, for its `places` and names alone: this updater goes by the one of its start. A file that is
        away or half written is no word of a change."""
        if self.manifest_file is not None:
            try:
                m = json.loads(Path(self.manifest_file).read_bytes())
                if isinstance(m["components"], list) and all(isinstance(c, dict) for c in m["components"]) and isinstance(m.get("places", []), list):
                    return m
            except (OSError, ValueError, KeyError, TypeError):
                pass
        return self.manifest

    def _places_now(self) -> List[str]:
        return [str(p) for p in self._manifest_now().get("places", ())]

    def _take(self, name: str) -> None:
        """The record's application is known: Elsewhere unless this is its place, by the manifest file as it is now. Refused when that
        file's `places` are not those this updater started with: two updaters of two minds could each act on one record, or end the
        other's application."""
        now = self._places_now()
        if name != self.place if self.place is not None and self.place in now else self.place is not None or name in now:
            raise Elsewhere("%s is another place's" % name)
        self._known = True
        if sorted(now) != sorted(self.places):
            raise Refused("may-run", "the manifest's places changed since this updater's start: start every updater again")

    def _gate_no_second(self, name: str) -> None:
        """Refused while another place's container runs the same application, as after a change of the manifest's `places`: two of
        them would write the same values."""
        if any(n != self.container and self.docker.status(n) == "running" for n in self.docker.labelled("%s=%s" % (APP_LABEL, name))):
            raise Refused("may-run", "%s still runs in another place: take it away there first (teardown --place %s)" % (name, name))

    def _say_fault(self, code: str) -> None:
        try:
            write_fault(self.status_dir, code, self.wall(), self.place)
        except OSError as exc:                               # the act and its status go on without it
            self.log("fault-file", error=exc.strerror or type(exc).__name__)

    # -- the user --

    def _user_waits(self, data: bytes, mark: str) -> bool:
        """Whether the new record waits for the user, or for the vehicle after the user's answer; nothing is taken or
        spent meanwhile. False when it may be taken, or when there is nothing to tell: no switch, or a statement the normal
        way refuses. Refused at `consent` when the user said no."""
        assert self.ota is not None
        o = self._offer
        if o is None or o["mark"] != mark:
            self._offer = self._accepted = None
            try:
                o = self._make_offer(data, mark)
            except LookupPaused as at:                       # nothing is found yet, taken or spent: the next poll looks on
                self._looking = {"mark": mark, "kind": at.kind, "sequence": at.sequence}
                return True
            self._looking = None
            if o is None:
                self._withdraw()                             # an offer this record takes the place of
                return False
            self._offer = o
            self._say_update("offered")
        if o["go"]:                                          # answered; the record waits for a reconcile, or for a disk
            return False
        assert self._update is not None
        now = self.clock()
        if o["since"] is None:                               # after a yes nothing is read: neither a no nor another yes changes it
            answer = self._new_answer(o)
            if answer == "no":
                raise Refused("consent", "the user said no to this update")
            if answer is None or (answer == "shown" and self.ota["information"] == "confirm"):
                return True
            o["since"] = now
        elif now - o["since"] > ota_update.YES_VALID_S:
            o.update(since=None, look_at=0.0, said=None, there=ota_update.answer_stamp(self.spool_dir))
            self._say_update("offered")                      # asked again: the answer in the spool names the earlier `ask`
            return True
        if now < o["look_at"]:
            return True
        why = self._not_yet()
        if why is not None:
            o["look_at"] = now + ota_update.CONDITIONS_EVERY_S
            if self._update["state"] != "waiting":
                self.log("update-waits", step=why.step, reason=why.reason)
                self._say_update("waiting", why.step)
            return True
        o["go"], self._accepted = True, o["statement"]
        self._say_update("running")
        return False

    def _make_offer(self, data: bytes, mark: str) -> Optional[Dict[str, Any]]:
        """The update a new record asks for, from its statement, verified and held to every check with nothing pulled of the
        app, spent or written; None when the record brings no update the user can be told about."""
        self._reload()
        self._look, self._verified = True, None
        self._looked = self._looking if self._looking is not None and self._looking["mark"] == mark else None
        try:
            img = parse_spool(data)["image_id"]
            if img is None or self._runs(img) or self._image_entry(img) is None or self._verified is None:
                return None
            v = self._verified
        except (Refused, Elsewhere, ota_docker.DockerError):
            return None
        finally:
            self._look, self._verified, self._looked = False, None, None
        st = v["statement"]
        digest = "sha256:" + hashlib.sha256(v["data"]).hexdigest()
        assert self.ota is not None
        self._update = {"version": 1, "state": "offered", "step": None, "ask": 0, "statement": digest, "image_id": img, "app": st["app"],
                        "app_version": st["version"], "confirm": self.ota["information"] == "confirm", "information": st["information"]}
        return {"mark": mark, "statement": digest, "since": None, "look_at": 0.0, "go": False, "said": None,
                "there": ota_update.answer_stamp(self.spool_dir)}

    def _new_answer(self, o: Dict[str, Any]) -> Optional[str]:
        """The answer to the offer `o`, None while there is none. A file from before the question answers nothing, whatever it says.
        Each new answer goes with its time into the log, and into update.json at the update's next state, for whoever runs the car."""
        assert self._update is not None
        if ota_update.answer_stamp(self.spool_dir) == o["there"]:
            return None
        answer = ota_update.read_answer(self.spool_dir, o["statement"], self._update["ask"])
        if answer is not None and answer != o["said"]:
            o["said"] = answer
            self._update["said"] = {"answer": answer, "time": int(self.wall())}
            self._put(ota_update.UPDATE_FILE, ota_update.dump(self._update))
            self.log("answer", statement=o["statement"], ask=self._update["ask"], answer=answer)
        return answer

    def _not_yet(self) -> Optional[Refused]:
        """The may-run condition the vehicle does not meet now, None when it meets them. Driving is not yet prevented: that is
        requested when the record is taken, and the standstill time of `parked` is waited for there too: a look takes one
        reading. The log gets no line of these looks."""
        self._quiet = True
        try:
            self._gate_may_run(inhibited=False, seconds=0)
            self._gate_no_measurement()
        except Refused as exc:
            return exc
        finally:
            self._quiet = False
        return None

    def _say_update(self, state: str, step: Optional[str] = None) -> None:
        """The update's new state, kept in the state directory and shown in the status directory. A new offer gets a new `ask`,
        so no earlier answer fits it: above the last one on the disk too, since a clock without a battery can say the same second
        in two starts. The answer to the question before goes with it."""
        u = self._update
        if u is None:
            return
        u["state"], u["step"] = state, step
        if state == "offered":
            last = self._bytes(ota_update.ASK_FILE) or b""
            u["ask"] = max(u["ask"] + 1, int(self.wall()), int(last) + 1 if re.fullmatch(rb"[0-9]{1,15}", last) else 0)
            u.pop("said", None)
            self._put(ota_update.ASK_FILE, b"%d" % u["ask"])
        self.log("update", state=state, step=step, statement=u["statement"], ask=u["ask"])
        self._put(ota_update.UPDATE_FILE, ota_update.dump(u))
        self._show_update()

    def _show_update(self) -> None:
        """update.json in the status directory as the state has it; one that cannot be written is tried again at each poll."""
        try:
            if self._others_update():
                pass
            elif self._update is None:
                if os.path.lexists(str(self.status_dir / ota_update.UPDATE_FILE)):
                    os.unlink(str(self.status_dir / ota_update.UPDATE_FILE))
            else:
                _atomic_write(self.status_dir, ota_update.UPDATE_FILE, of_place(ota_update.UPDATE_TMP, self.place),
                              ota_update.dump(self._update), 0o644)
        except OSError as exc:
            if not self._update_due:
                self.log("update-error", error=exc.strerror or type(exc).__name__)
            self._update_due = True
            return
        self._update_due = False

    def _others_update(self) -> bool:
        """Whether update.json tells of another place's update, and of a later one than this updater's: it then stays."""
        if not self.shares:
            return False
        try:
            shown = ota_update.parse_update((self.status_dir / ota_update.UPDATE_FILE).read_bytes())
        except OSError:
            return False
        return shown is not None and not self._mine(shown["app"]) and (self._update is None or shown["ask"] > self._update["ask"])

    def _restore_update(self) -> None:
        """`run`'s start: how the last update ended is shown again after a reboot. An offer nobody answered is made anew when
        its record is read again, so it goes."""
        self._withdraw()
        if self._update is not None and self._make_status_dir():
            self._show_update()

    def _withdraw(self) -> None:
        if self._update is not None and self._update["state"] in ("offered", "waiting"):
            self._update = None
            self._put(ota_update.UPDATE_FILE, None)
            self._show_update()

    def _end_update(self) -> None:
        """A running update whose record is gone with no result (a stop before the record was taken) ends as refused."""
        if self._update is None or self._update["state"] != "running" or self._record is not None or self._owed is not None \
                or self._offer is not None:
            return
        j = self._read_journal()
        if j is None or (j["state"] != "switching" and "status_pending" not in j):
            self._say_update("refused", "cut")

    def _write_status(self, result: str, answers: bool = False) -> bool:
        """status.json with Docker's image now. False when Docker does not say it or the write fails: the result is then
        owed, and `run` tries again at each poll. `answers`: it is the result of the record in hand (_answered)."""
        try:
            image, scenario = self._running_image(), self._scenario()
            write_status(self.status_dir, image, scenario, result, self.place)
        except (ota_docker.DockerError, OSError) as exc:     # never a null image_id that is not known to be one
            self._owe(result, answers, getattr(exc, "strerror", None) or (str(exc) if isinstance(exc, ota_docker.DockerError)
                                                                          else type(exc).__name__))
            return False
        self._owed, self._owed_answers = None, False
        self.log("status", image_id=image, scenario=scenario, result=result)
        self._keep(status=dict({"image_id": image, "result": result}, **({"at": self.wall()} if self.shares else {})))
        return True

    def _shown(self) -> Dict[str, Any]:
        """status.json as it stands, {} when it holds none of the form."""
        got = ota_update.read_small(self.status_dir / STATUS_FILE, STATUS_MAX_BYTES)
        try:
            status_bytes(got["image_id"], got["scenario"], got["result"]) if got is not None else None
        except (KeyError, StatusRefused):
            return {}
        return got or {}

    def _scenario(self) -> Optional[str]:
        """The scenario in force. It is the first place's: another place's updater repeats what the status says of it."""
        if self.place is None:
            return self.state["scenario"]
        shown = self._shown().get("scenario")
        return shown if isinstance(shown, str) else None

    def _owe(self, result: str, answers: bool, why: str) -> None:
        if self._owed is None:
            self.log("status-error", error=why)
        self._owed, self._owed_answers = result, answers

    def _retry_owed(self) -> None:
        result, answers = self._owed, self._owed_answers
        assert result is not None
        if self._write_cut_status(result, answers) and answers:
            self._answered(result)

    def _answered(self, result: str) -> None:
        """The record in hand has its status: the record goes, unless it was applied and its hand-over to the Pi 5 is still
        to be made, and then the journal's status_pending. In this order: after a stop between the two reconcile writes the
        same status again, while a record in hand with nothing pending would read as one stopped before its act."""
        rec = self._record
        if rec is not None and rec["result"] is None:
            u = self._update
            if u is not None and u["state"] not in ota_update.ENDED and u["image_id"] == rec["image_id"]:
                self._offer = self._accepted = None
                if result == "rolled-back" and self.state["current"] is None:
                    self._say_update("failed", "rollback")   # the version before it failed too: none runs
                else:
                    self._say_update(result, (self._refused_at or "cut") if result == "refused" else None)
            if result == "applied" and rec["pi5"] is not None:
                rec["result"] = result
                self._put_record()
            else:
                self._drop_record()
        self._clear_pending()

    def _finish_record(self) -> None:
        """For `run`: what the record in hand still lacks, after the act or after a stop at any moment of it. Its status,
        when neither the act nor a reconcile wrote it: applied when what it asked for stands, else refused at `cut`
        (the act is never made again). Then the hand-over it is due. Nothing while a switch is not finished, or a
        lookup goes on."""
        rec = self._record
        if rec is None or self._owed is not None or "looked" in rec:
            return
        if rec["result"] is None:
            j = self._read_journal()
            if j is not None and (j["state"] == "switching" or "status_pending" in j):
                return
            try:
                stands = self._stands(rec)
            except ota_docker.DockerError:
                return
            if self.shares and not stands and not self._answers(rec):
                return
            if not stands:
                self.log("refused", step="cut", reason="ota-lite was stopped before this record was done: it is not made again")
            result = "applied" if stands else "refused"
            if self._write_cut_status(result, True):
                self._answered(result)
        if self._record is not None and self._record["result"] is not None:
            self._hand_over_due(self._record)

    def _answers(self, rec: Dict[str, Any]) -> bool:
        """Whether a record that a stop cut is this place's to answer. One whose application was not known yet, so that nothing was
        touched, is forgotten by a place of its own and read again; the first place answers it."""
        img = rec["image_id"]
        entry = ota_manifest.container_entry(self.manifest, img) if img is not None else None
        name = (entry or self.release["admitted"].get(img) or {}).get("name")
        if self._mine(name) if name is not None else self.place is None:
            return True
        self._leave("a stop cut it before it was known whose it is" if name is None else "%s is another place's" % name)
        if name is None:
            self._put(MARK_FILE, None)
        return False

    def _stands(self, rec: Dict[str, Any]) -> bool:
        """Whether what the record asked for is so now: its image runs as recorded, its scenario is the accepted one (the
        state's, or the hand-off file's when the stop came between that file's rename and the state's write)."""
        img, scn = rec["image_id"], rec["scenario"]
        if (img is None and scn is None) or (img is not None and not self._runs(img)):
            return False
        if scn is not None and self.state["scenario"] != scn:
            try:
                got = json.loads((self.runtime_dir / SCENARIO_FILE).read_bytes())
            except (OSError, ValueError):
                return False
            if not isinstance(got, dict) or got.get("scenario") != scn:
                return False
            self.state["scenario"] = scn
            self._save_state()
        return True

    def _keep(self, **parts: Any) -> None:
        """The part of the status directory's records just written, kept in the state directory (status-kept.json, the
        other part as it was) for the start after a reboot."""
        kept = dict(parse_kept(self._bytes(KEPT_FILE)), **parts)
        self._put(KEPT_FILE, json.dumps(kept, sort_keys=True, separators=(",", ":")).encode("ascii"))

    def restore_status(self) -> None:
        """After a reboot emptied /run: the status record and the Pi 5's, each written again from what the state
        directory keeps when it is not there. A record that is there is left alone. The status is written only when
        the image Docker shows now is the one the kept result was written with (no image with no image included): an
        app that was left down and started again, or one that ran and no longer does, gets no result that was another
        image's. When Docker does not answer, nothing is written. It never raises: a directory that cannot be made or a
        write that fails is logged, and the next record writes its own status as before."""
        kept = parse_kept(self._bytes(KEPT_FILE))
        try:
            st = kept["status"]
            if self.shares:
                self._restore_shared(st)
            elif st is not None and not os.path.lexists(str(self.status_dir / STATUS_FILE)):
                try:
                    same = self._running_image() == st["image_id"]
                except ota_docker.DockerError:
                    same = False
                if same and self._write_cut_status(st["result"]):
                    self.log("status-restored", record="status")
            if kept["pi5"] is not None and self.status_dir.is_dir() and not os.path.lexists(str(self.status_dir / PI5_SEEN)):
                write_pi5_seen(self.status_dir, kept["pi5"]["image_id"], kept["pi5"]["result"])
                self.log("status-restored", record="pi5")
        except (OSError, ValueError) as exc:
            self.log("status-error", error=getattr(exc, "strerror", None) or type(exc).__name__)

    def _restore_shared(self, st: Optional[Dict[str, Any]]) -> None:
        """restore_status() where several places write one status: the last answer of any of them is the one that stands, by the
        time each kept with its own, and the file's time is that answer's. The scenario is put right by the first place."""
        path, shown = self.status_dir / STATUS_FILE, self._shown()
        at = os.stat(str(path)).st_mtime if shown else None
        scenario = self._scenario()
        try:
            mine = st is not None and (at is None or st.get("at", 0.0) > at) and self._running_image() == st["image_id"]
        except ota_docker.DockerError:
            mine = False
        if st is not None and mine:
            image, result, at = st["image_id"], st["result"], st.get("at", 0.0)
        elif shown and shown["scenario"] != scenario:
            image, result = shown["image_id"], shown["result"]
        else:
            return
        if shown != {"image_id": image, "scenario": scenario, "result": result} and self._make_status_dir():
            write_status(self.status_dir, image, scenario, result, self.place)
            assert at is not None
            os.utime(str(path), (at, at))
            self.log("status-restored", record="status")

    # -- the Pi 5's push --

    def _push_wanted(self, v: Optional[Dict[str, Any]], image_id: str) -> bool:
        """The push's conditions that stand before the switch: a statement with companions, admitted in this record for the image
        switched to, with a sequence above its kind's installed one."""
        return (v is not None and v["image_id"] == image_id and bool(v["statement"]["companions"])
                and (v["installed_before"] is None or v["statement"]["sequence"] > v["installed_before"]))

    def _hand_over_due(self, rec: Dict[str, Any]) -> None:
        """The hand-over an applied record is due, at most once: record.json says `begun`, on disk, before the push is
        spawned, so one that ota-lite was stopped in is not made again; its end is then read from the push's own
        pi5-status.json, or is `pi5-error`. Not before that write can be made, and never when another image runs by now."""
        p, image = rec["pi5"], rec["image_id"]
        data = base64.b64decode(p["statement"])
        st = release.parse(data, "statement")
        if p["begun"]:
            payload = st["companions"][0] if len(st["companions"]) == 1 else None
            left = pi5_left(self.state_dir, image, payload)
            if left is None:
                self.log("pi5-error", image_id=image, payload=payload, error="interrupted")
            else:
                self.log("pi5", image_id=image, payload=payload, result=left)
            self._say_pi5(image, left)
            self._drop_record()
            return
        try:
            runs = self._running_image() == image
        except ota_docker.DockerError:
            return
        if self.pi5 is None or not runs:
            self.log("pi5-skip", image_id=image, reason="the manifest has no pi5 section" if self.pi5 is None else "another image runs, or none")
            self._drop_record()
            return
        p["begun"] = True
        if not self._put_record():
            p["begun"] = False
            self._put_record()
            return
        try:
            self._push_pi5({"statement": st, "data": data, "sig": base64.b64decode(p["signature"])})
        except Exception as exc:  # noqa: BLE001 -- the push's one boundary: its kind only, polling goes on
            self.log("pi5-error", error=type(exc).__name__)
        self._drop_record()

    def _push_pi5(self, v: Dict[str, Any]) -> None:
        """The hand-over (_hand_over), then its end said (_say_pi5)."""
        result: Optional[str] = None
        try:
            result = self._hand_over(v)
        finally:
            self._say_pi5(v["statement"]["image_id"], result)

    def _say_pi5(self, image: str, result: Optional[str]) -> None:
        """A hand-over's end written beside the status record for the connector (write_pi5_seen):
        the result, or no file when it ended as an error. A write that fails is logged by its kind, and the earlier
        file is then removed (when that fails too, it is logged again): the record never names another hand-over's end.
        What was to be written is kept in the state directory either way (_keep), for the start after a reboot."""
        try:
            write_pi5_seen(self.status_dir, image, result)
        except (OSError, ValueError) as exc:
            self.log("pi5-status-error", error=getattr(exc, "strerror", None) or type(exc).__name__)
            try:
                os.unlink(str(self.status_dir / PI5_SEEN))
            except FileNotFoundError:
                pass
            except OSError as again:
                self.log("pi5-status-error", error=again.strerror or type(again).__name__, step="remove")
        self._keep(pi5=None if result is None else {"image_id": image, "result": result})

    def _hand_over(self, v: Dict[str, Any]) -> Optional[str]:
        """The hand-over: two or more companions are refused here, under the
        push's lock; one companion spawns the pinned push binary from its descriptor with the statement's bytes
        ota-lite verified on its stdin; its exit is mapped (pi5_outcome). The lock and the earlier status are the binary's.
        Returns the `pi5` line's result, or None after a `pi5-error` line."""
        st = v["statement"]
        companions = st["companions"]
        payload = companions[0] if len(companions) == 1 else None
        if payload is None:
            try:
                fd = pi5_lock(self.state_dir)
            except Refused as exc:
                self.log("pi5", image_id=st["image_id"], payload=payload, result="refused", step=exc.step, reason=exc.reason)
                return "refused"
            try:
                pi5_refuse(self.state_dir, self.wall, st["image_id"], "more than one companion: one payload per push")
            finally:
                os.close(fd)
            self.log("pi5", image_id=st["image_id"], payload=payload, result="refused")
            return "refused"
        assert self.pi5 is not None and self.ota is not None
        try:
            self._gate_vehicle(inhibited=False)              # the energy again: the switch before it took its share
            fd = pi5_binary(expand(self.pi5["push"], self.home), self.pi5["push_sha256"], self.home)
        except Refused as exc:
            self.log("pi5", image_id=st["image_id"], payload=payload, result="refused", step=exc.step, reason=exc.reason)
            return "refused"
        try:
            try:
                args = self._pi5_args(payload, "test" if st.get("test") is True else "release")
            except Refused as exc:
                self.log("pi5", image_id=st["image_id"], payload=payload, result="refused", step=exc.step, reason=exc.reason)
                return "refused"
            how, code, said = pi5_spawn(fd, args, pi5_frame(v["data"], v["sig"]), str(Path(self.state_dir).resolve()),
                                        self.pi5_bound, token_file=self.token_file)
        finally:
            os.close(fd)
        fields = pi5_outcome(how, code, said, self.state_dir, st["image_id"])
        if "error" in fields:
            self.log("pi5-error", image_id=st["image_id"], payload=payload, **fields)
            return None
        self.log("pi5", image_id=st["image_id"], payload=payload, **fields)
        return str(fields["result"])

    def _pi5_args(self, payload: str, kind: str) -> List[str]:
        """push-verified's command line: absolute paths only, no serial and no address; adb, docker and ip
        resolved here (refused at pi5-binary when one is not found), the adb image's pin read here (none named when it is
        unset: the push then refuses at `device`, as the Python push does)."""
        assert self.pi5 is not None and self.ota is not None
        prefix = list(self.docker.prefix)
        tools = [shutil.which(prefix[0]) if prefix else None, shutil.which(self.ip), shutil.which(expand(self.pi5["adb"], self.home))]
        if any(t is None or not os.path.isabs(t) for t in tools):
            raise Refused("pi5-binary", "the push's docker, ip or adb is not found as a program")
        docker, ip, adb = (str(t) for t in tools)
        key = self.ota.get(kind + "_key")
        if key is None:                                      # the manifest changed since the image was applied
            raise Refused("statement", "the manifest pins no %s key" % kind)
        names = ("--test-key", "--test-key-pin") if kind == "test" else ("--release-key", "--release-key-pin")
        args = ["push-verified", "--payload", os.path.abspath(os.path.join(expand(self.pi5["payloads"], self.home),
                                                                           payload.split(":", 1)[1])),
                "--state", os.path.abspath(str(self.state_dir)),
                "--serial-file", os.path.abspath(expand(self.pi5["serial_file"], self.home)), "--adb", adb, "--docker", docker]
        for w in prefix[1:]:
            args += ["--docker-word", w]
        args += ["--ip", ip, "--sys-net", os.path.abspath(str(self.sys_net)), "--proc", os.path.abspath(str(self.proc)),
                 names[0], os.path.abspath(expand(key["pub"], self.home)), names[1], key["pin"].split(":", 1)[1],
                 "--armed", os.path.abspath(str(self.armed_marker)),
                 "--measurement", os.path.abspath(str(self.measurement_marker)), "--kuksa", self.kuksa,
                 "--home", self.home, "--repo", str(ota_manifest.REPO)]
        if self.parked_rule != "speed":
            args += ["--parked", self.parked_rule]
        if self.bench:
            args.append("--bench")
        adb_image_id = pi5_adb_image()
        return args if adb_image_id is None else args + ["--adb-image", adb_image_id]

    def _decide_and_act(self, rec: Dict[str, Optional[str]]) -> str:
        img, scn = rec["image_id"], rec["scenario"]
        entry: Optional[Dict[str, Any]] = None
        if img is None and self.place is not None:
            raise Elsewhere("a scenario alone is the first place's")
        if img is not None:
            if sorted(self._places_now()) != sorted(self.places):     # it may be an application this updater does not know yet
                for c in self._manifest_now()["components"]:
                    if c.get("image_id") == img and c.get("class") == "app":
                        self._take(str(c.get("name")))
            entry = self._image_entry(img)
            if entry is None:
                raise Refused("4", "the image ID is no container entry of the manifest")
            if entry["class"] != "app":
                raise Refused("5", "the image ID's entry is of class %s, not app: the updater never starts it" % entry["class"])
            self._take(entry["name"])
            if self.place is not None and scn is not None:
                if scn != self._scenario():
                    raise Refused("6", "a new scenario beside an application with a place of its own: ask for the scenario alone")
                scn = None                                   # the one that is in force: nothing to change
        scenario: Optional[Dict[str, Any]] = None
        if scn is not None:
            scenario = ota_manifest.scenario_entry(self.manifest, scn)
            if scenario is None:
                raise Refused("6", "the scenario is not defined in the manifest")
        pair_img = img if img is not None else self._running_image()
        pair_scn = scn if scn is not None else self.state["scenario"]
        if pair_img is not None and pair_scn is not None:
            pe = entry if img is not None else self._app_entry(pair_img)
            if pe is None:
                raise Refused("7", "the running image is no app-class entry of the manifest, so no pair can be checked")
            if pair_scn not in pe["allowed_scenarios"]:
                raise Refused("7", "the pair of image and scenario is not in the image's allowed_scenarios")
        lock_fd: Optional[int] = None
        staged = False
        try:
            recording: Optional[Tuple[str, str]] = None
            if scenario is not None:
                if not os.path.exists(str(self.marker)):
                    raise Refused("8", "a scenario request with no twin-control marker: every one is refused")
                lock_fd = take_lock(self.lock)
                recording = self._verify_recording(scenario)
            switch = entry is not None and not self._runs(entry["image_id"])
            target = self._rollback_target() if switch else None
            if switch and self.ota is not None:
                self._prevent_driving()
                self._gate_may_run()
                if lock_fd is None:
                    try:
                        lock_fd = take_lock(self.lock)
                    except Refused as exc:
                        raise Refused("may-run", exc.reason) from None
                self._gate_no_measurement()
            if switch:
                assert entry is not None
                self._gate_no_second(entry["name"])
                self._gate_tokens([entry, self._rollback_entry(target)])
                if self.ota is None:          # with one, the parked gate has read the speed already
                    why, _probes = self._wait_databroker(entry["name"])          # `run`'s one probe: no check could pass without it
                    if why:
                        raise Refused("may-run", why)
                self._admit(target)
            if scenario is not None and recording is not None:
                staged = True
                self._handoff_stage(scenario, *recording)
            result = "applied"
            if switch:
                assert entry is not None
                if "sequence" in entry:
                    self._admitting = entry["image_id"]
                    self.release["admitted"][entry["image_id"]] = {k: entry[k] for k in ("name", "app_version", "allowed_scenarios",
                                                                                         "sequence", "kind")}
                    self.release["admitted"][entry["image_id"]]["ref"] = entry["pull"].get("ref", "")
                    self._save_release()
                v = self._verified
                if v is not None:
                    self._keep_identity(v)
                if self._record is not None and v is not None and self._push_wanted(v, entry["image_id"]):
                    self._record["pi5"] = {"statement": base64.b64encode(v["data"]).decode("ascii"),
                                           "signature": base64.b64encode(v["sig"]).decode("ascii"), "begun": False}
                    self._put_record()                       # on disk before the switch: a stop in it loses no hand-over
                try:
                    self._switched = entry["image_id"]
                    result = self._switch(entry, target)
                finally:
                    self._admitting = None
            elif entry is not None:
                self.log("running", image_id=entry["image_id"], note="the requested image runs: no restart")
            if scenario is not None and staged and result == "applied":
                staged = False
                if not self._handoff_commit(scenario) and not switch:
                    raise Refused("handoff", "the scenario hand-off could not be renamed into place")
            return result
        finally:
            if staged:
                self._handoff_discard()
            if lock_fd is not None:
                os.close(lock_fd)
            self._allow_driving()

    def _image_entry(self, img: str) -> Optional[Dict[str, Any]]:
        """The entry a record's image is taken by: the manifest's, with a verified statement's sequence and kind when a listed
        app image needs one and does not run already; else the one a statement admits; None when neither knows the image."""
        entry = ota_manifest.container_entry(self.manifest, img)
        if self.ota is None:
            return entry
        if entry is None:
            return self._installed_entry(img) or self._admit_by_statement(img)
        if entry["class"] == "app":
            self._take(entry["name"])                        # before its statement is fetched
        if entry["class"] != "app" or not ota_manifest.listed_signed(self.manifest) or self._runs(img) or self._installed_entry(img) is not None:
            return entry
        got = self._admit_by_statement(img)
        differ = [k for k, a, b in (("app", got["name"], entry["name"]), ("version", got["app_version"], entry["app_version"]),
                                    ("allowed_scenarios", sorted(got["allowed_scenarios"]), sorted(entry["allowed_scenarios"])),
                                    ("manifest_digest", got["pull"]["manifest_digest"],
                                     entry["pull"].get("manifest_digest", got["pull"]["manifest_digest"]))) if a != b]
        if differ:
            raise Refused("statement", "the statement and the manifest's entry of this image differ in %s" % ", ".join(differ))
        return dict(entry, sequence=got["sequence"], kind=got["kind"])

    def _running_image(self) -> Optional[str]:
        """Docker's truth: the config digest the running sdv-ota-app was started as, read from its own sdv.ota.image
        label; None when none runs or its label is not a config digest. The state is never asked."""
        if self.docker.status(self.container) != "running":
            return None
        label = self.docker.image_label(self.container)
        return label if image_id_ok(label) else None

    def _current_runs(self) -> bool:
        """Whether Docker runs the image the state records as current."""
        cur = self.state["current"]
        return cur is not None and self._running_image() == cur["image_id"]

    def _runs(self, image_id: str) -> bool:
        """Whether a record for `image_id` needs no restart: it is the current image, and Docker runs it as recorded."""
        cur = self.state["current"]
        return cur is not None and cur["image_id"] == image_id and self._current_runs()

    def _rollback_target(self) -> Optional[Dict[str, Any]]:
        """The image a failed switch goes back to: the current one when Docker runs it as recorded, else the previous
        one kept from an earlier switch (a crashed or unknown image is never a rollback target)."""
        return self.state["current"] if self._current_runs() else self.state["previous"]

    def _rollback_entry(self, prev: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        """The previous image's entry when it is recorded and still an app-class entry of the manifest."""
        if prev is None:
            return None
        return self._app_entry(prev["image_id"])

    def _app_entry(self, image_id: Optional[str]) -> Optional[Dict[str, Any]]:
        """The image's app-class entry: the manifest's when it lists the image (None when it lists it as platform), else
        the entry a verified statement admitted (release.json), else None."""
        if not image_id:
            return None
        e = ota_manifest.container_entry(self.manifest, image_id)
        if e is not None:
            return e if e["class"] == "app" and self._mine(e["name"]) else None
        a = self.release["admitted"].get(image_id) if self.ota is not None else None
        if a is None or not a["ref"] or not self._mine(a["name"]):   # no ref: a listed image that came by a tar, listed no more
            return None
        return {"name": a["name"], "class": "app", "form": "container", "image_id": image_id, "app_version": a["app_version"],
                "allowed_scenarios": list(a["allowed_scenarios"]),
                "pull": {"via": "ecr", "ref": a["ref"], "manifest_digest": ota_docker.digest_of(a["ref"])}}

    # -- the release checks --

    def _now(self) -> datetime.datetime:
        return datetime.datetime.fromtimestamp(self.wall(), tz=datetime.timezone.utc)

    def _gate_clock(self) -> None:
        """Refused at may-run unless the time gate set this boot's clock from this host's own source (the network, or the
        Orin on its guest): a statement's not_after judged on another clock could spend a good statement, or admit a
        lapsed one. The guest cannot tell whether the Orin's own clock was checked (README)."""
        gate_clock(self.time_state, TIME_STATE_FOLLOWER.get(self.manifest["host_role"], TIME_STATE_NETWORK))

    def _lookup_kind(self) -> str:
        """The kind the ecr source looks up: the manifest's, release when it pins the release key, else test."""
        assert self.ota is not None
        return "release" if self.ota.get("release_key") is not None else "test"

    def _spent_of(self, kind: str) -> int:
        spent = self.release["spent"][kind]
        return 0 if spent is None else spent

    def _spend(self, kind: str, sequence: int) -> None:
        """The kind's spent sequence raised to `sequence` (a verified statement the board acted on); never
        lowered."""
        if self._look or sequence <= self._spent_of(kind):
            return
        self.release["spent"][kind] = sequence
        self._save_release()
        self.log("spent", kind=kind, sequence=sequence)

    def _installed_entry(self, img: str) -> Optional[Dict[str, Any]]:
        """With the ecr source, the admitted entry of the image of the lookup kind's installed sequence: its statement was
        verified when it was installed, so no lookup is made for it (a rollback names an older image: it is looked up)."""
        assert self.ota is not None
        if self.ota["statements"]["via"] != "ecr" or self.release[self._lookup_kind()]["image_id"] != img:
            return None
        return self._app_entry(img)

    def _fetch_statement(self, img: str, ahead: int = 0) -> Tuple[bytes, bytes, Optional[Tuple[str, int]]]:
        """The statement's bytes and signature for this image from the `ota` section's source, and with the ecr source
        the (kind, sequence) its tag names, the spent one + 1 + `ahead`; or Refused at `statement`. The ecr source's reference names the registry, so
        the tag and the exit status are logged, never the reference."""
        assert self.ota is not None
        hexd = img.split(":", 1)[1]
        src = self.ota["statements"]
        if src["via"] == "dir":
            d = Path(expand(src["path"], self.home))
            try:
                return (_read_regular(d / (hexd + ".json"), release.MAX_BYTES, "statement file"),
                        _read_regular(d / (hexd + ".sig"), release.SIG_BYTES, "signature file"), None)
            except FileNotFoundError:
                raise Refused("statement", "no statement for this image in the statement directory") from None
            except OSError as exc:
                raise Refused("statement", "a statement file cannot be opened as a regular file (%s)"
                              % (exc.strerror or type(exc).__name__)) from None
            except ValueError as exc:
                self._read_one = True
                raise Refused("statement", str(exc)) from None
        kind = self._lookup_kind()
        expect = (kind, self._spent_of(kind) + 1 + ahead)
        tag = lookup_tag(*expect)
        try:
            ref = self._runnable("%s/%s:%s" % (REGISTRY_PLACEHOLDER, RELEASES_REPO, tag))
        except ValueError as exc:
            raise Refused("statement", str(exc)) from None
        with self._look_beside():
            r = self.docker.pull(ref, self.docker_config)
        self.log("statement-pull", image_id=img, tag=tag, exit=r.rc)
        if r.rc != 0:
            raise Refused("statement", "%sno statement under the next sequence's tag could be pulled (docker pull: exit %d)"
                          % (OTHER_IMAGE + ", and " if ahead else "", r.rc))
        try:
            return statement_from_blobs(self.docker.save_blobs(ref)) + (expect,)
        except (ValueError, ota_docker.DockerError) as exc:
            self._read_one = isinstance(exc, ValueError)
            raise Refused("statement", str(exc)) from None

    def _admit_by_statement(self, img: str) -> Dict[str, Any]:
        """The statement, compat and anti-rollback checks for an image the manifest lacks: the entry its verified
        statement admits, or Refused at `may-run` (the clock), `statement`, `compat` or `anti-rollback`, before any pull of
        the app. With the ecr source a statement that verifies, fits its tag and names another image is one this host was not
        given (it was off, or was given a later one): it is stepped over, STATEMENT_LOOKUPS of them at most in one
        poll (LookupPaused: the next one goes on). What is stepped over is spent with the statement that is found; a lookup that
        finds none spends nothing, so a record that comes before its statement, or names an image that has none, takes no other's."""
        assert self.ota is not None
        self._gate_clock()
        at, ahead = self._looked, 0
        if at is not None and self.ota["statements"]["via"] == "ecr" and at["kind"] == self._lookup_kind():
            ahead = max(0, at["sequence"] - self._spent_of(at["kind"]))
        first = ahead
        while True:
            data, sig, expect = self._fetch_statement(img, ahead)
            problem = release.openssl_problem(self.openssl)
            if problem is not None:
                self._unchecked = True
                raise Refused("statement", problem)
            self._read_one = True                            # from here on it is the statement that is refused, not its absence
            try:
                claims_test = release.parse(data, "statement").get("test") is True
            except release.ReleaseRefused:
                claims_test = False
            kind = "test" if claims_test else "release"
            key = self.ota.get(kind + "_key")
            if key is None:
                raise Refused("statement", "a %s statement, and the manifest pins no %s key" % (kind, kind))
            lapsed: Optional[str] = None
            try:
                st = release.verify(data, sig, expand(key["pub"], self.home), self._now(), pin=key["pin"], allow_test=claims_test,
                                    openssl=self.openssl, workdir=str(self.state_dir))
            except release.ReleaseRefused as exc:
                self.log("statement", image_id=img, ok=False, reason=str(exc))
                self._unchecked = isinstance(exc, release.CannotCheck)
                self._read_one = not self._unchecked
                if exc.problems != [LAPSED]:
                    raise Refused("statement", str(exc)) from None
                lapsed = str(exc)                           # release.verify checks not_after last: all before it passed
                st = release.parse(data, "statement")
            problem = self._statement_misfit(st, kind, expect, img)
            if problem is None:
                break
            if problem != OTHER_IMAGE or expect is None:
                raise Refused("statement", lapsed or problem)
            self.log("statement-passed", image_id=st["image_id"], sequence=st["sequence"], test=claims_test)
            self._read_one = False
            ahead += 1
            if ahead - first >= STATEMENT_LOOKUPS:
                raise LookupPaused(kind, st["sequence"])
        if at is not None and not self._look:
            self._put_record()                               # the lookup is over: a stop from here on answers the record
        if not self._mine(st["app"]):
            self._spend(kind, st["sequence"])           # never this place's: its next lookup goes on after it
        self._take(st["app"])
        if lapsed is not None:
            self._spend(kind, st["sequence"])           # only not_after failed: spent, never applied
            raise Refused("statement", lapsed)
        self.log("statement", image_id=img, ok=True, sequence=st["sequence"], test=claims_test)
        asked = "information" in self.ota
        if asked and not self._look and "information" in st and "sha256:" + hashlib.sha256(data).hexdigest() != self._accepted:
            raise Refused("consent", "the user was not shown this statement")
        try:
            if asked and "information" not in st:
                raise Refused("information", "the statement carries no information for the user")
            if self.place is not None and st["companions"]:  # the Pi 5's push counts its releases in the first place's state directory
                raise Refused("compat", "a release with a payload for the Pi 5 comes with an application of the first place")
            self._compat(st)
            self._anti_rollback(st, kind)
        except Refused:
            self._spend(kind, st["sequence"])           # verified and acted on: refused
            raise
        self._verified = {"image_id": img, "data": data, "sig": sig, "statement": st, "kind": kind,
                          "installed_before": self.release[kind]["sequence"]}     # read before the act raises it
        return {"name": st["app"], "class": "app", "form": "container", "image_id": img, "app_version": st["version"],
                "allowed_scenarios": list(st["allowed_scenarios"]), "sequence": st["sequence"], "kind": kind,
                "pull": {"via": "ecr", "manifest_digest": st["manifest_digest"],
                         "ref": "%s/%s%s@%s" % (REGISTRY_PLACEHOLDER, ota_manifest.ECR_REPO_PREFIX, st["app"], st["manifest_digest"])}}

    def _statement_misfit(self, st: Dict[str, Any], kind: str, expect: Optional[Tuple[str, int]], img: str) -> Optional[str]:
        """Why a statement that verified (or failed only on not_after) does not fit this record: its tag's kind and
        sequence (ecr), its image and its app; None when it fits."""
        if expect is not None:
            tag = lookup_tag(*expect)
            if kind != expect[0]:
                return "a %s statement under the tag %s: a misplaced push" % (kind, tag)
            if st["sequence"] != expect[1]:
                return "the statement's sequence %d is not its tag's %d: a misplaced push" % (st["sequence"], expect[1])
        if st["image_id"] != img:
            return OTHER_IMAGE
        if not any(c["name"] == st["app"] and c["class"] == "app" for c in self.manifest["components"]):
            return ("the statement's app has no app-class entry in the manifest: a statement brings a new image of a listed "
                    "app only")
        return None

    def _compat(self, st: Dict[str, Any]) -> None:
        if st["host_role"] != self.manifest["host_role"]:
            raise Refused("compat", "the statement's host_role is %s, this host's is %s" % (st["host_role"], self.manifest["host_role"]))
        if st["arch"] != self.manifest["arch"]:
            raise Refused("compat", "the statement's arch is %s, this host's is %s" % (st["arch"], self.manifest["arch"]))
        compat = st["compat"]
        if "l4t" in compat:                                  # the schema asks it of the orin alone
            try:
                l4t = l4t_release(self.l4t_file)
            except ValueError as exc:
                self._read_one = False                       # this host's own fault, as the two below: the statement was not judged
                raise Refused("compat", "the L4T release cannot be read: %s" % exc) from None
            if compat["l4t"] != l4t:
                raise Refused("compat", "the statement's compat.l4t is %s, this host's L4T is %s" % (compat["l4t"], l4t))
        if self.vss_gen is None:
            self._read_one = False
            raise Refused("compat", "no --vss-gen: the stack's VSS generation cannot be compared")
        try:
            gen = ota_docker.sha256_file(self.vss_gen)
        except OSError as exc:
            self._read_one = False
            raise Refused("compat", "the VSS generation file cannot be read (%s)" % (exc.strerror or type(exc).__name__)) from None
        if compat["vss_generation_digest"] != gen:
            raise Refused("compat", "the statement's VSS generation digest is not the stack's")
        if version_tuple(compat["ota_lite_min"]) > version_tuple(OTA_LITE_VERSION):
            raise Refused("compat", "the statement needs ota-lite %s or later (compat.ota_lite_min); this is %s"
                          % (compat["ota_lite_min"], OTA_LITE_VERSION))

    def _anti_rollback(self, st: Dict[str, Any], kind: str) -> None:
        """A statement against its own kind's installed sequence only (the signer keeps one ledger per key and kind, so
        the two count apart). A test statement never replaces an installed release while the manifest pins the release key:
        a release day's manifest pins no test key, and a test-statement day's no release key."""
        if kind == "test" and self.release["release"]["sequence"] is not None and self.ota is not None and self.ota.get("release_key") is not None:
            raise Refused("anti-rollback", "a test statement, while a release is installed and the manifest pins the release key")
        mine = self.release[kind]
        installed = mine["sequence"]
        if installed is None:
            return
        if st["sequence"] < installed:
            raise Refused("anti-rollback", "the statement's sequence %d is below the installed sequence %d" % (st["sequence"], installed))
        if st["sequence"] == installed and st["image_id"] != mine["image_id"]:
            raise Refused("anti-rollback", "the statement's sequence %d is the installed one, for another image" % installed)

    def _by_statement(self, image_id: str) -> Optional[Dict[str, Any]]:
        """The admitted record of an image that a statement admits under this manifest, else None."""
        if self.ota is None or (ota_manifest.container_entry(self.manifest, image_id) is not None
                                and not ota_manifest.listed_signed(self.manifest)):
            return None
        return self.release["admitted"].get(image_id)

    def _raise_installed(self, image_id: str) -> None:
        """The installed sequence of a statement-admitted image's kind raised to its sequence once it passed its check (at a
        switch, or when reconcile started it after a cut); never lowered, and an image the manifest alone admits moves none."""
        a = self._by_statement(image_id)
        if a is None:
            return
        mine = self.release[a["kind"]]
        if mine["sequence"] is not None and a["sequence"] <= mine["sequence"]:
            return
        self.release[a["kind"]] = {"sequence": a["sequence"], "image_id": image_id}
        self.release["spent"][a["kind"]] = max(self._spent_of(a["kind"]), a["sequence"])     # installed is spent
        self._save_release()
        self.log("installed", image_id=image_id, sequence=a["sequence"], kind=a["kind"], spent=self.release["spent"][a["kind"]])

    def _gate_armed_and_parked(self, seconds: int = STANDSTILL_S) -> None:
        gate_armed_and_parked(self.armed_marker, self._source_now, self.log, self.parked_rule, self.sleep, seconds, self.bench)

    def _gate_may_run(self, inhibited: bool = True, seconds: int = STANDSTILL_S) -> None:
        """The marker and the vehicle: parked by its speed, and what ota.vehicle asks. On a host that serves no speed the
        vehicle's word that it cannot be driven stands in the speed's place (the loader asks for it there)."""
        if not self.manifest.get("serves_no_speed"):
            self._gate_armed_and_parked(seconds)
        elif not os.path.exists(str(self.armed_marker)):
            raise Refused("may-run", "the ota-armed marker is not set")
        self._gate_vehicle(inhibited)
        self._gated_at = self.clock()

    def _asks_word_parked(self) -> bool:
        """Whether the vehicle's file has to say that the vehicle is parked: where the values of `held` are not served here."""
        return self.parked_rule == ota_manifest.VEHICLE_RULE and bool(self.manifest.get("serves_no_speed"))

    def _vehicle_word(self, energy: Optional[int] = None, inhibited: bool = True) -> Tuple[Optional[str], str]:
        """ota_update.vehicle_problem on the file of ota.vehicle, which the caller knows to be there."""
        assert self.ota is not None
        c = self.ota["vehicle"]
        return ota_update.vehicle_problem(expand(c["file"], self.home), self.wall(), energy, inhibited, bool(c.get("bench")),
                                          self._asks_word_parked(), self.clock())

    def _still_parked(self) -> bool:
        """One look right before the stop and one after it: nobody has driven off meanwhile, and a vehicle that was asked to prevent
        driving still does. On a host that serves no speed it is the vehicle's word alone."""
        if self.ota is None:
            return True
        if self.manifest.get("serves_no_speed"):
            return self._may_change()
        if not self._reads_as_parked(0):
            return False
        if not self._asks_inhibit():
            return True
        why, source = self._vehicle_word()
        self.log("vehicle", ok=why is None, source=source, energy=False, drive_inhibited=True)
        return why is None

    def _gate_vehicle(self, inhibited: bool = True) -> None:
        """ota.vehicle's conditions, from the file the vehicle side writes; `inhibited` False leaves out the one that is
        requested first."""
        c = (self.ota or {}).get("vehicle")
        if c is None or ("energy_min_pct" not in c and not inhibited and not self._asks_word_parked()):
            return
        why, source = self._vehicle_word(c.get("energy_min_pct"), inhibited and "drive_inhibited" in c)
        self.log("vehicle", ok=why is None, source=source, energy="energy_min_pct" in c, drive_inhibited=inhibited and "drive_inhibited" in c)
        if why is not None:
            raise Refused("may-run", why)

    def _asks_inhibit(self) -> bool:
        return "drive_inhibited" in ((self.ota or {}).get("vehicle") or {})

    def _request_inhibit(self) -> None:
        """drive-request.json written, and renewed by a thread until _allow_driving: a pull or a stop can take minutes."""
        if self._asking is not None:
            return

        since = (self.clock(), self.wall())

        def renew() -> None:
            data = ota_update.dump({"prevent_driving": True, "time": int(self.wall())})
            _atomic_write(self.status_dir, ota_update.DRIVE_REQUEST_FILE, of_place(ota_update.DRIVE_REQUEST_TMP, self.place), data, 0o644)
        renew()
        self._asking = ota_update.Renewed(renew, clocks=(self.clock, self.wall), since=since)
        self._let_go_said = False

    def _prevent_driving(self) -> None:
        """With ota.vehicle.drive_inhibited: once every other condition holds, the vehicle is asked to prevent driving, and has
        VEHICLE_WAIT_S to say that it does. Whether it did is the gate's to judge."""
        if not self._asks_inhibit():
            return
        self._gate_may_run(inhibited=False)
        try:
            self._request_inhibit()
        except OSError as exc:
            raise Refused("may-run", "the request to prevent driving cannot be written (%s)" % (exc.strerror or type(exc).__name__)) from None
        end = self.clock() + ota_update.VEHICLE_WAIT_S
        while self._vehicle_word()[0] is not None and self.clock() < end:
            self.sleep(0.5)

    def _gate_holds(self) -> bool:
        """Whether what the may-run gate found still counts: the request was renewed without a gap, or, where none is made, the
        gate is no older than a vehicle's file may be."""
        if self._asking is not None:
            return self._asking.kept()
        return self.clock() - self._gated_at <= ota_update.VEHICLE_MAX_AGE_S

    def _gate_again(self) -> None:
        """Right before the stop. An ota-lite that was suspended, or whose request was not renewed, may find a vehicle that was
        let go: the whole gate is taken again, with a request of its own. The wait lets a word of the vehicle from before that
        request grow too old to count. Between this look and Docker's stop nothing looks."""
        for _ in range(GATE_AGAIN_MAX):
            if self._gate_holds():
                return
            self.log("gate-again", reason="the vehicle may have been let go since the gate")
            asking, self._asking = self._asking, None
            if asking is not None:
                asking.stop()
            self._prevent_driving()
            if self._asking is not None:
                self.sleep(ota_update.VEHICLE_MAX_AGE_S)
            self._gate_may_run()
            self._gate_no_measurement()
        if not self._gate_holds():
            raise Refused("may-run", "the request to prevent driving could not be kept up until the stop")

    def _say_let_go(self) -> None:
        """Once the old application is stopped no gate is taken: a wait would only lengthen the time without it. The switch goes
        on to its start and its check, and the log says that the vehicle may have been driven meanwhile."""
        if self._asking is not None and not self._let_go_said and not self._asking.kept():
            self._let_go_said = True
            self.log("drive-request", kept=False, note="the vehicle may have been let go while the switch was open; it goes on")

    def _allow_driving(self) -> None:
        """The request ends with the act that asked for it, however that ended: a switch, a repair, or one that could not be
        made. A switch that stays open asks again when its repair is tried. One that a killed ota-lite left is not renewed, so
        the vehicle side drops it, and the next start removes it here. Where several places share the file it is never removed: it
        may be the other's by now, and one that nobody renews ends by its age (ota_update.DRIVE_REQUEST_MAX_AGE_S)."""
        self._say_let_go()
        asking, self._asking = self._asking, None
        if asking is not None:
            asking.stop()
        if self.shares or self._places_now():
            return
        try:
            os.unlink(str(self.status_dir / ota_update.DRIVE_REQUEST_FILE))
        except FileNotFoundError:
            pass
        except OSError as exc:
            self.log("drive-request-error", error=exc.strerror or type(exc).__name__)

    def _gate_no_measurement(self) -> None:
        if os.path.lexists(str(self.measurement_marker)):
            raise Refused("may-run", "a measurement session is marked")

    def _token_problems(self, entries: Sequence[Optional[Dict[str, Any]]]) -> List[str]:
        if self.vss_auth is None:
            return []
        return token_problems(self.vss_auth, [VSS_READER] + sorted({e["name"] for e in entries if e is not None}), self.wall())

    def _gate_tokens(self, entries: Sequence[Optional[Dict[str, Any]]]) -> None:
        """Before anything is stopped: the tokens the start, its check and its rollback need."""
        problems = self._token_problems(entries)
        if problems:
            raise Refused("tokens", "; ".join(problems))

    def _recent_starts(self) -> List[float]:
        """The starts of the last hour that passed. A step of the wall clock, seen against the monotonic one, moves the kept
        times with it: a step forward would forget them, one back would hold them too long."""
        now, up = self.wall(), self.clock()
        step = (now - self._clocks[0]) - (up - self._clocks[1])
        if abs(step) >= CLOCK_STEP_S:                      # less adds up in the pair until it is one
            self._clocks = (now, up)
            self.state["starts"] = [t + step for t in self.state["starts"]]
            self._save_state()
        return [t for t in self.state["starts"] if t > now - HOUR_S]

    def _admit(self, target: Optional[Dict[str, Any]]) -> None:
        needed = 1 + (1 if self._rollback_entry(target) is not None else 0)
        recent = len(self._recent_starts())
        if recent + needed > STARTS_PER_HOUR:
            raise Refused("bounds", "%d container starts in the last hour, and this record may need %d more: the bound is %d"
                          % (recent, needed, STARTS_PER_HOUR))

    def _verify_recording(self, scenario: Dict[str, Any]) -> Tuple[str, str]:
        path = expand(scenario["recording"]["path"], self.home)
        try:
            got = ota_docker.sha256_file(path)
        except OSError as exc:
            raise Refused("recording", "the recording cannot be read (%s)" % (exc.strerror or type(exc).__name__)) from None
        if got != scenario["recording"]["sha256"]:
            raise Refused("recording", "the recording's sha256 is not the manifest's")
        return path, got

    def _handoff_stage(self, scenario: Dict[str, Any], path: str, sha: str) -> None:
        """The hand-off written to its temporary file before anything is touched, or Refused at `handoff`."""
        data = json.dumps({"scenario": scenario["name"], "recording": {"path": path, "sha256": sha}}, separators=(",", ":")).encode("utf-8")
        try:
            _write_tmp(self.runtime_dir, SCENARIO_TMP, data, 0o644)
        except OSError as exc:
            why = exc.strerror or type(exc).__name__
            self.log("handoff-failed", stage="write", error=why)
            raise Refused("handoff", "the scenario hand-off cannot be written (%s): nothing is touched" % why) from None

    def _handoff_commit(self, scenario: Dict[str, Any]) -> bool:
        """The staged hand-off renamed into place and the scenario accepted; False (the stage removed, the cause logged)
        when the rename fails."""
        try:
            os.replace(str(self.runtime_dir / SCENARIO_TMP), str(self.runtime_dir / SCENARIO_FILE))
        except OSError as exc:
            self.log("handoff-failed", stage="rename", error=exc.strerror or type(exc).__name__)
            self._handoff_discard()
            return False
        self.state["scenario"] = scenario["name"]
        self._save_state()
        self.log("handoff", scenario=scenario["name"])
        return True

    def _handoff_discard(self) -> None:
        try:
            os.unlink(str(self.runtime_dir / SCENARIO_TMP))
        except OSError:
            pass

    # -- an image: get, prove, stop, start, check, roll back --

    def _runnable(self, ref: str) -> str:
        """A kept reference made runnable: <registry> replaced from the registry file (ValueError when it cannot be)."""
        if ref.startswith(REGISTRY_PLACEHOLDER + "/"):
            return registry_host(self.registry_file) + ref[len(REGISTRY_PLACEHOLDER):]
        return ref

    def _obtain(self, entry: Dict[str, Any]) -> Tuple[str, str, str]:
        """(the reference to run, the digest it names, the reference as the state keeps it), or Refused at pull or load
        before anything runs."""
        pull, img = entry["pull"], entry["image_id"]
        via = pull["via"]
        if via == "local-build":
            return pull["store_id"], pull["store_id"], pull["store_id"]
        if via == "tar":
            path = expand(pull["tar_path"], self.home)
            try:
                got = ota_docker.sha256_file(path)
            except OSError as exc:
                raise Refused("load", "the tar cannot be read (%s)" % (exc.strerror or type(exc).__name__)) from None
            if got != pull["tar_sha256"]:
                self.log("load", via="tar", image_id=img, exit=None, note="the tar's sha256 is not the manifest's: not loaded")
                raise Refused("load", "the tar's sha256 is not the manifest's")
            try:
                digest = ota_docker.tar_manifest_digest(path)
            except (ota_docker.ProofError, OSError) as exc:
                raise Refused("load", "the tar's index: %s" % ((exc.strerror or type(exc).__name__) if isinstance(exc, OSError) else exc)) from None
            with self._look_beside():
                r = self.docker.load(path)
            self.log("load", via="tar", image_id=img, exit=r.rc, err=r.err.replace(path, "<tar>").strip()[-300:] if r.rc else "")
            if r.rc != 0:
                raise Refused("load", "docker load: exit %d" % r.rc)
            return digest, digest, digest
        if via == "ecr":
            try:
                ref = self._runnable(pull["ref"])
            except ValueError as exc:
                raise Refused("pull", str(exc)) from None
            with self._look_beside():
                r = self.docker.pull(ref, self.docker_config)
            self.log("pull", via="ecr", image_id=img, exit=r.rc)
            if r.rc != 0:
                raise Refused("pull", "docker pull: exit %d" % r.rc)
            return ref, ota_docker.digest_of(ref), pull["ref"]
        raise Refused("pull", "an app's image comes by ecr, tar or local-build; %s is not the updater's" % via)

    def _switch(self, entry: Dict[str, Any], target: Optional[Dict[str, Any]]) -> str:
        """The act for an image; `target` is the rollback target read when the record's act began."""
        ref, digest, kept = self._obtain(entry)
        try:
            self.docker.prove(ref, digest, entry["image_id"])
        except (ota_docker.ProofError, ota_docker.DockerError) as exc:
            self.log("proof", image_id=entry["image_id"], ok=False, reason=str(exc))
            raise Refused("proof", str(exc)) from None
        self.log("proof", image_id=entry["image_id"], ok=True)
        new = {"image_id": entry["image_id"], "name": entry["name"], "app_version": entry["app_version"], "ref": kept}
        if self.ota is not None:                             # the pull and the proof took their time: asked again before the stop
            self._gate_may_run()
            self._gate_no_measurement()
        found = self._read_journal()
        room = free_bytes(self.state_dir)
        if room is not None and room < ROOM_BYTES:
            raise Refused("state", "the state directory's disk is nearly full: nothing is touched")
        self._write_journal("switching", new, target)
        if self._due:                                        # no journal on disk, no stop
            self._due = [d for d in self._due if d[0] != JOURNAL_FILE]
            self._untouched(found)
            raise Refused("state", "the state directory cannot be written: nothing is touched")
        if self.ota is not None:
            try:
                self._gate_again()
                if not self._still_parked():
                    raise Refused("may-run", "the vehicle is not parked any more")
            except Refused:
                self._untouched(found)
                raise
        try:
            gone = self._stop_old()
        except ota_docker.DockerError as exc:
            self._untouched(found)
            raise Refused("stop", "whether the old container is there cannot be read (%s): nothing is touched" % exc) from None
        if not gone:
            self._untouched(found)
            raise Refused("stop", "the old container is still there after docker stop and docker rm: nothing is started")
        self._say_let_go()
        self.state["previous"] = target
        self._save_state()
        if not self._still_parked():
            return self._drove_off(target)
        if "sequence" in entry:
            self._spend(entry["kind"], entry["sequence"])   # its image starts: spent whether it passes or rolls back
        if self._start_and_check(entry, ref):
            self.state["current"] = new
            self._save_state()
            self._raise_installed(entry["image_id"])       # before the settle: a cut between leaves the journal to reconcile
            self._settle(pending="applied")
            return "applied"
        return self._go_back(target, self._drop_started())

    def _drove_off(self, target: Optional[Dict[str, Any]]) -> str:
        """The old application is stopped and the vehicle is not parked any more. The new version is not started and its statement
        not spent: the version that ran until now starts again, which a driving vehicle allows."""
        self.log("drove-off", note="the vehicle was not parked after the stop: the new version is not started")
        return self._go_back(target, True)

    def _go_back(self, target: Optional[Dict[str, Any]], removed: bool) -> str:
        """The rollback target started: it ran here before, so it asks neither for a parked vehicle nor for the databroker.
        `removed`: no container is in its way."""
        self.state["current"] = None
        target_entry = self._rollback_entry(target)
        runnable: Optional[str] = None
        why = ""
        if target is None:
            why = "no previous image recorded"
        elif target_entry is None:
            why = "the previous image is no longer an app-class entry of the manifest"
        elif not removed:
            why = "the started container could not be removed, so no other can take its name"
        else:
            try:
                runnable = self._runnable(target["ref"])
            except ValueError as exc:
                why = str(exc)
            else:
                try:
                    if not self.docker.has_image(runnable):
                        why, runnable = "the previous image is no longer in the store: a docker run would pull it", None
                except ota_docker.DockerError as exc:
                    why, runnable = "whether the previous image is in the store cannot be read (%s): the next reconcile starts it" % exc, None
                    self._retry = True
        if runnable is None or target is None or target_entry is None:
            self.log("rollback", to=None, reason=why)
        else:
            self.log("rollback", to=target["image_id"])
            if self._start_and_check(target_entry, runnable) or self._stays_unjudged(target):
                self.state["current"] = target
            else:
                self._again_at = self._try_again_at()
                self._blind_at = self.clock() + UNREADABLE_EVERY_S
                self._drop_started()
        self._save_state()
        self._settle(pending="rolled-back")
        return "rolled-back"

    def _stop_old(self) -> bool:
        """Stop and remove sdv-ota-app when there is one; True when none is left, as Docker reads it back (or, when it
        cannot be read back, as its `rm` ended). DockerError, with nothing touched, when it cannot be read first."""
        if self.docker.status(self.container) is None:
            return True
        j = self._read_journal()
        rec = None if j is None else (j["rollback"] or j["current"] if j["state"] == "switching" else j["current"] or j["rollback"])
        if rec is not None:                                  # said before it is so: an ota-lite that ends now leaves no `running`
            self._write_app_state(rec["name"], APP_MISSING)
        s = self.docker.stop(self.container)
        r = self.docker.remove(self.container)
        try:
            gone = self.docker.status(self.container) is None
        except ota_docker.DockerError:
            gone = r.rc == 0
        self.log("stop", container=self.container, stop_exit=s.rc, rm_exit=r.rc, gone=gone)
        return gone

    def _drop_started(self) -> bool:
        """_stop_old() on a container this switch started; when Docker cannot be read it is not removed, and `run`
        reconciles at its next poll (the journal, settled by then, names the rollback target)."""
        try:
            return self._stop_old()
        except ota_docker.DockerError as exc:
            self.log("stop", container=self.container, gone=False, reason=str(exc))
            self._retry = True
            return False

    def _stays_unjudged(self, rec: Dict[str, Any]) -> bool:
        """Whether `rec`, a version that ran here before, runs on although its check failed: the databroker did not answer all of
        it, or had no speed for the app, so the check says nothing against the version, and no other has a better claim."""
        try:
            stays = self._unread and self.docker.status(self.container) == "running"
        except ota_docker.DockerError:
            return False
        if stays:
            self.log("unjudged", image_id=rec["image_id"], reason="the databroker did not answer the whole check, or had no speed: it stays")
        return stays

    def _try_again_at(self) -> Optional[float]:
        """When a start that failed for another reason than the image is made again: a `docker run` that itself failed, for a full
        disk for one, or a check that the databroker did not answer or had no speed for. The reconcile then waits until it answers."""
        return self.clock() + (UNREADABLE_EVERY_S if self._run_failed else APP_CHECK_S) if self._run_failed or self._unread else None

    def _source_now(self) -> Any:
        if self._source is None:
            try:
                self._source = self.source_factory()
            except Exception as exc:  # noqa: BLE001 -- no source is a failed check, logged by its kind only
                self.log("source-error", error=type(exc).__name__)
                return None
        return self._source

    def _start_and_check(self, entry: Dict[str, Any], ref: str) -> bool:
        now = self.wall()
        self.state["starts"] = self._recent_starts() + [now]
        self._save_state()
        argv = app_run_argv(entry["name"], entry["image_id"], ref, self.cpuset, self.feed_peer, self.vss_auth, self.place)
        r = self.docker.run(argv)
        fields: Dict[str, Any] = {"image_id": entry["image_id"], "name": entry["name"], "app_version": entry["app_version"], "exit": r.rc}
        if r.rc != 0 and "/" not in ref:
            fields["err"] = r.err.strip()[-300:]
        self.log("start", **fields)
        self._run_failed, self._unread = r.rc != 0, False
        return r.rc == 0 and self._check_started(entry)

    def _check_started(self, entry: Dict[str, Any]) -> bool:
        """The hook and the check on the container that runs. _unread says afterwards whether a failed one counts for nothing."""
        self._unread = False
        if self.after_start:
            rc = self.hook(list(self.after_start) + [self.container])
            self.log("after-start", exit=rc)
            if rc != 0:
                return False
        source = self._source_now()
        if source is None:
            self.log("check", image_id=entry["image_id"], ok=False, reason="no AppState source", beats=0)
            self._unread = True
            return False
        seen = _Answers(source)
        ok, reason, beats = ota_health.check(seen, entry["name"], entry["app_version"], entry["image_id"],
                                             lambda: self.docker.status(self.container), self.clock, self.sleep)
        self.log("check", image_id=entry["image_id"], ok=ok, reason=reason, beats=beats)
        self._unread = not ok and (not seen.answered(sorted(ota_health.leaf_fields(entry["name"])[1]))
                                   or beats >= ota_health.BEATS and self._without_speed(source))
        return ok

    def _without_speed(self, source: Any) -> bool:
        """Whether an app that beats and does not say `running` may lack only its input: the databroker has no speed now."""
        try:
            return not self._has_speed(source) and self.docker.status(self.container) == "running"
        except Exception:  # noqa: BLE001 -- the speed's read had no answer
            return True

    # -- power loss --

    def reconcile(self) -> str:
        """The journal brought back in line with Docker after a start (the module docstring, THE JOURNAL AND RECONCILE).
        The outcome: no-journal, running, measurement (an `ota` manifest's measurement marker: nothing touched, the
        journal kept), started, stuck (an sdv-ota-app that cannot be removed), bounds, failed (every check failed: the
        journal is kept for the next start), unreadable (nothing could be started, and an image's inspect fails while Docker
        itself answers: the journal kept, naming it), not-parked (a new version waits for a parked vehicle:
        the journal kept, naming it), none (nothing could be started: settled with none), and three that keep the journal and touch
        nothing but a new version that runs unjudged: expired (past --valid-until, read before the probe and again before any
        container is removed), busy (another reconcile holds the lock) and deferred (the databroker did not answer
        within --wait-databroker and no version that ran before is to start, or Docker did not answer an inspect: an image or a container
        that cannot be read is never taken for one that is gone. Should Docker stop answering between two candidates, the first is spent)."""
        if self._app_said_at is None:                        # first of all: what follows may wait for the databroker for long
            self._say_app()
        if self._expired("start"):
            self._allow_driving()
            self._say_open("expired")
            return "expired"
        try:
            fd = take_reconcile_lock(self.state_dir)
        except OSError as exc:
            why = exc.strerror or type(exc).__name__
            self.log("reconcile", outcome="busy", reason="the reconcile lock cannot be opened (%s)" % why)
            return "busy"
        if fd is None:
            self.log("reconcile", outcome="busy", reason="another reconcile holds the lock")
            return "busy"
        try:
            self._reload()
            outcome = self._reconcile()
            self._say_open(outcome)
            if outcome != "deferred":
                self._say_app()
            return outcome
        except ota_docker.DockerError as exc:
            self.log("reconcile", outcome="deferred", reason=str(exc))
            return "deferred"
        finally:
            self._allow_driving()
            os.close(fd)

    def _ask_for_repair(self) -> None:
        """Before a cut switch's containers are touched, or a version that waited starts: the vehicle is asked to prevent driving."""
        if not self._asks_inhibit() or not self._make_status_dir():
            return
        try:
            self._request_inhibit()
        except OSError as exc:
            self.log("drive-request-error", error=exc.strerror or type(exc).__name__)

    def _say_open(self, outcome: str) -> None:
        """The user's word on an update whose switch a reconcile left open: `failed` at `repair`, since no version is known to
        run. `deferred` is tried again at the next poll and says nothing; a repair that works says how it ended."""
        j, u = self._read_journal(), self._update
        if outcome != "deferred" and j is not None and j["state"] == "switching" and u is not None and u["state"] == "running":
            self._say_update("failed", "repair")

    def _expired(self, when: str) -> bool:
        """Past --valid-until, one log line; never without a bound."""
        if self.valid_until is None or self.wall() <= self.valid_until:
            return False
        self.log("reconcile", outcome="expired", at=when)
        return True

    def _wait_databroker(self, name: str) -> Tuple[str, int]:
        """(why no app can be judged yet or "", probes). A probe is one read of the leaves the health check reads, through the check's own
        source; a read that raises (kuksa-client raises when no databroker answers within its deadline) or no source at
        all is no answer, a read that returns (values or None) is one, and so is NotServed: the databroker is up without the
        app's leaves, so the health check judges the app at its deadline and the rest goes on.
        When it answers with the leaves, SPEED_LEAF must hold a value too: the apps of a host with a speed report `running`
        only with fresh inputs, and the drive may start long after the databroker. It is the one input ota-lite's token may
        read. NotServed there is a host without a speed (the Pi 4's guest): nothing more to wait for. A value the databroker
        keeps from a drive that has ended counts as one.
        One probe, then one every PROBE_EVERY_S until
        --wait-databroker seconds have passed (0: the one probe). A source whose read raised is closed and dropped, so the
        next probe opens a fresh one instead of a failed channel waiting out its own reconnect back-off."""
        _branch, fields = ota_health.leaf_fields(name)
        paths = sorted(fields)
        t0 = self.clock()
        probes = 0
        while True:
            probes += 1
            why = "the databroker does not answer"
            source = self._source_now()
            if source is not None:
                try:
                    source.read(paths)
                    fed = self._has_speed(source)
                except ota_health.NotServed:
                    self.log("databroker", answered=True, probes=probes, leaves=False)
                    return "", probes
                except Exception:  # noqa: BLE001 -- no answer within the source's deadline: not up yet
                    self._drop_source()
                else:
                    if fed:
                        self.log("databroker", answered=True, probes=probes)
                        return "", probes
                    why = "the databroker has no %s yet: no drive has begun" % SPEED_LEAF
            if self.clock() - t0 >= self.wait_databroker:
                return why, probes
            self.sleep(PROBE_EVERY_S)

    @staticmethod
    def _has_speed(source: Any) -> bool:
        """SPEED_LEAF holds a value, or this databroker does not serve it. A read without an answer raises."""
        try:
            return source.read([SPEED_LEAF]).get(SPEED_LEAF) is not None
        except ota_health.NotServed:
            return True

    def _drop_source(self) -> None:
        """The source closed (when it has a close) and forgotten: the next _source_now() makes a new one."""
        source, self._source = self._source, None
        close = getattr(source, "close", None)
        if close is not None:
            try:
                close()
            except Exception:  # noqa: BLE001 -- a channel that never connected may refuse to close: dropped anyway
                pass

    def _in_store(self, image_id: str, runnable: str, unreadable: List[str]) -> bool:
        """has_image() for a reconcile. An inspect that fails is asked once more after Docker itself answered; when it fails
        again the fault is the image's: False, with `image_id` added to `unreadable`. DockerError while Docker does not
        answer."""
        try:
            return self.docker.has_image(runnable)
        except ota_docker.DockerError:
            if not self.docker.answers():
                raise
        try:
            return self.docker.has_image(runnable)
        except ota_docker.DockerError:
            unreadable.append(image_id)
            return False

    def _why_skip(self, rec: Dict[str, Any], unreadable: List[str]) -> Tuple[str, Optional[Dict[str, Any]], str]:
        """(why reconcile skips the journal record, its manifest entry, its runnable reference): why is "" when it can be
        started. A record is skipped when it is no longer an app-class entry, or its image is not in the store (a read:
        reconcile never pulls) or cannot be read (_in_store, which adds it to `unreadable`; it is not asked again)."""
        entry = self._app_entry(rec["image_id"])
        if entry is None:
            return "no longer an app-class entry", None, ""
        try:
            runnable = self._runnable(rec["ref"])
        except ValueError as exc:
            return str(exc), entry, ""
        if rec["image_id"] not in unreadable and not self._in_store(rec["image_id"], runnable, unreadable) \
                and rec["image_id"] not in unreadable:
            return "not in the store: reconcile never pulls", entry, runnable
        if rec["image_id"] in unreadable:
            return "its inspect fails while Docker answers", entry, runnable
        return "", entry, runnable

    def _probe_name(self, candidates: List[Dict[str, Any]], unreadable: List[str]) -> str:
        """The app whose leaves the probe reads: the entry of the first candidate reconcile would start, as its check
        reads them; the first candidate's name when none can be started."""
        for rec in candidates:
            why, entry, _runnable = self._why_skip(rec, unreadable)
            if not why and entry is not None:
                return str(entry["name"])
        return str(candidates[0]["name"])

    def _back_in_line(self, j: Dict[str, Any], rec: Dict[str, Any], nxt: Optional[Dict[str, Any]], pending: Optional[str],
                      unreadable: Sequence[str]) -> str:
        """`rec` runs and passed its check: the state and the journal settled on it, then the status."""
        switching = j["state"] == "switching"
        self.state["current"], self.state["previous"] = rec, nxt   # the state as the journal is settled
        self._save_state()
        self._raise_installed(rec["image_id"])
        cut = ("applied" if rec is j["current"] else "rolled-back") if switching else pending
        if not switching and j["current"] is not None and rec is not j["current"]:
            cut = "rolled-back"                              # the image that was applied no longer runs
        self._write_journal("settled", rec, nxt, pending=cut, unreadable=unreadable)
        self.log("reconcile", outcome="started", image_id=rec["image_id"])
        self._status_after(cut)
        return "started"

    def _adopt(self, rec: Dict[str, Any], new: bool = False) -> bool:
        """Whether `rec`, which runs and was started by an ota-lite that ended before it judged it, passes its check as it runs.
        One that does not is stopped. A `new` one has to pass; one that ran before stays also when the databroker does not answer."""
        entry = self._app_entry(rec["image_id"])
        self.log("adopt", image_id=rec["image_id"])
        if entry is not None and (self._check_started(entry) or (not new and self._stays_unjudged(rec))):
            return True
        self._stop_old()
        return False

    def _cut_while_driving(self, j: Dict[str, Any], plan: Sequence[Tuple[str, Any, str]], candidates: Sequence[Dict[str, Any]],
                           unreadable: Sequence[str], new: Optional[Dict[str, Any]]) -> Optional[str]:
        """A cut switch in a vehicle where no new version may start, and none that ran before is stopped. The old one still runs:
        the switch is not made. The new one runs, not judged: it is, as it runs. Else None: the old one is to start again, which it
        may at any time. When it cannot be started, both wait."""
        current, old = j["current"], j["rollback"]
        runs = self._running_image()
        if old is not None and runs == old["image_id"] and self.state["current"] is not None \
                and self.state["current"]["image_id"] == runs:
            self._settle()                                   # the record in hand is then refused at `cut`
            self.log("reconcile", outcome="running", image_id=runs, reason="cut before its stop, and the vehicle is not parked")
            return "running"
        if current is not None and runs == current["image_id"] and self._adopt(current, new=True):
            return self._back_in_line(j, current, old if old is not None and old["image_id"] != runs else None, None, unreadable)
        if any(not why and rec is not new for (why, _e, _r), rec in zip(plan, candidates)):
            return None
        waiting = next((rec["image_id"] for (why, _e, _r), rec in zip(plan, candidates) if not why), None)
        self._write_journal("switching", current, old, unreadable=unreadable, waiting=waiting)
        self.log("reconcile", outcome="not-parked")
        self._refresh_status()
        return "not-parked"

    def _reconcile(self) -> str:
        j = self._read_journal()
        if j is None:
            self.log("reconcile", outcome="no-journal")
            return "no-journal"
        current = j["current"]
        pending: Optional[str] = j.get("status_pending")
        if j["state"] == "settled" and current is not None and self._running_image() == current["image_id"]:
            if pending is not None:
                self._status_after(pending)     # the write touches no container
            if "waiting" in j:                               # it runs again: nothing waits
                self._write_journal("settled", current, j["rollback"], unreadable=j.get("unreadable", ()),
                                    pending=(self._read_journal() or j).get("status_pending"))
            self.log("reconcile", outcome="running", image_id=current["image_id"])
            return "running"
        if self.ota is not None and os.path.lexists(str(self.measurement_marker)):
            self.log("reconcile", outcome="measurement")
            return "measurement"
        switching = j["state"] == "switching"
        self._run_failed = self._unread = False
        candidates: List[Dict[str, Any]] = []
        for rec in (current, j["rollback"]):
            if rec is not None and all(rec["image_id"] != c["image_id"] for c in candidates):
                candidates.append(rec)
        unreadable: List[str] = []
        old = j["rollback"]
        new = current if switching and current is not None and (old is None or old["image_id"] != current["image_id"]) else None
        blind = ""                                           # why no check can judge an app now
        probes = 0
        if candidates:
            blind, probes = self._wait_databroker(self._probe_name(candidates, unreadable))
        if self._expired("wait"):
            return "expired"
        plan = [self._why_skip(rec, unreadable) for rec in candidates]    # read, and the hour's bound held, before anything is touched
        blind = blind or "; ".join(self._token_problems([entry for why, entry, _runnable in plan if not why]))
        if blind and new is not None and self._running_image() == new["image_id"]:
            self.log("unchecked", image_id=new["image_id"], reason=blind)      # its check was cut, and none can be made
            if not self._stop_old():
                self.log("reconcile", outcome="stuck")
                return "stuck"
        if not switching:
            runs = self._running_image()
            for rec in candidates:                           # an ota-lite that ended in its check started it: it starts once
                if rec["image_id"] == runs and self._adopt(rec):
                    return self._back_in_line(j, rec, None, pending, unreadable)
        waiting: Optional[str] = None
        if blind:
            if not self._starts_blind(switching, new, candidates, plan):
                self.log("reconcile", outcome="deferred", probes=probes, reason=blind)
                return "deferred"
            self.log("databroker", answered=False, probes=probes, reason=blind, note="a version that ran before starts without it")
            waiting = j.get("waiting") if new is not None and j.get("waiting") == new["image_id"] else None
            plan = [p for p, rec in zip(plan, candidates) if rec is not new]
            candidates = [rec for rec in candidates if rec is not new]
        elif switching:
            self._ask_for_repair()
            if any(not why for why, _entry, _runnable in plan) and not self._may_change(repair=True):
                cut = self._cut_while_driving(j, plan, candidates, unreadable, new)
                if cut is not None:
                    return cut
                waiting = next((rec["image_id"] for (why, _e, _r), rec in zip(plan, candidates) if rec is new and not why), None)
        if any(not why for why, _entry, _runnable in plan) and len(self._recent_starts()) + 1 > STARTS_PER_HOUR:
            self._room_for = len(candidates)
            if switching and self._unchecked_runs(current, old):
                if not self._stop_old():
                    self.log("reconcile", outcome="stuck")
                    return "stuck"
                self._refresh_status()
            self.log("reconcile", outcome="bounds")
            return "bounds"
        if not self._stop_old():
            self.log("reconcile", outcome="stuck")
            return "stuck"
        tried = False
        for i, rec in enumerate(candidates):
            why, entry, runnable = plan[i]
            if why:
                self.log("reconcile-skip", image_id=rec["image_id"], reason=why)
                continue
            if rec is new and waiting is not None:           # found above that it may not start
                self._log_not_parked(rec)
                continue
            if len(self._recent_starts()) + 1 > STARTS_PER_HOUR:
                self._room_for = len(candidates)
                self.log("reconcile", outcome="bounds")
                return "bounds"
            if rec is new and not self._may_change():        # read here: what came before took its time
                self._log_not_parked(rec)
                waiting = rec["image_id"]
                continue
            tried = True
            assert entry is not None
            a = self._by_statement(rec["image_id"])
            self._admitting = rec["image_id"]              # its admitted entry outlives the spend's save until it is raised
            try:
                if a is not None:
                    self._spend(a["kind"], a["sequence"])  # its image starts after a cut: spent (never lowered)
                if self._start_and_check(entry, runnable) or (rec is not new and self._stays_unjudged(rec)):
                    nxt = candidates[i + 1] if i + 1 < len(candidates) else None
                    return self._back_in_line(j, rec, nxt, pending, unreadable)
            finally:
                self._admitting = None
            self._stop_old()
            if self._unread and rec is not new:              # nothing is known against it: no older version takes its place
                self._blind_at = self.clock() + UNREADABLE_EVERY_S
                if rec is old and plan[0][0] == "" and candidates[0] is new and waiting is None:
                    return self._new_one_had_its_try(old, unreadable)
                break
        if tried or unreadable or waiting:                 # never settled with none over an image that is not known to be gone
            outcome = "not-parked" if waiting else "failed" if tried else "unreadable"
            if unreadable or waiting or "waiting" in j:
                self._write_journal(j["state"], current, old, pending=pending, unreadable=unreadable, waiting=waiting)
            self.log("reconcile", outcome=outcome)
            if switching and not waiting:
                self._write_cut_status("rolled-back")      # the journal stays switching: no pending needed
            else:
                self._refresh_status()
            return outcome
        self.state["current"] = self.state["previous"] = None
        self._save_state()
        cut = "rolled-back" if switching else pending
        self._write_journal("settled", None, None, pending=cut)
        self.log("reconcile", outcome="none")
        self._status_after(cut)
        return "none"

    def _log_not_parked(self, rec: Dict[str, Any]) -> None:
        self.log("reconcile-skip", image_id=rec["image_id"], reason="another version, and the vehicle is not parked")

    def _starts_blind(self, switching: bool, new: Optional[Dict[str, Any]], candidates: Sequence[Dict[str, Any]],
                      plan: Sequence[Tuple[str, Optional[Dict[str, Any]], str]]) -> bool:
        """Whether a reconcile that no check can judge starts a version all the same: one that ran before, when none runs, and
        with --vss-auth only one whose own token is good. One that ended so is tried again every UNREADABLE_EVERY_S, or as soon
        as the databroker answers: the hour's starts are not used up while it is away."""
        if self._blind_at is not None and self.clock() < self._blind_at:
            return False
        if switching and self._running_image() is not None:
            return False                                     # the version before still runs
        return any(not why and rec is not new and not (self.vss_auth and entry is not None and token_problems(
            self.vss_auth, [entry["name"]], self.wall())) for (why, entry, _r), rec in zip(plan, candidates))

    def _new_one_had_its_try(self, old: Dict[str, Any], unreadable: Sequence[str]) -> str:
        """After a cut the new version failed its check, and the one before ended while no check could judge it. The switch is
        given up: only the one before is tried again, so the two do not take turns."""
        self.state["current"], self.state["previous"] = None, old
        self._save_state()
        self._write_journal("settled", None, old, pending="rolled-back", unreadable=unreadable)
        self.log("reconcile", outcome="failed")
        self._status_after("rolled-back")
        return "failed"

    def _unchecked_runs(self, new: Optional[Dict[str, Any]], rollback: Optional[Dict[str, Any]]) -> bool:
        """Whether Docker runs the image a cut switch had started and not yet judged (never the rollback target's)."""
        return (new is not None and (rollback is None or rollback["image_id"] != new["image_id"])
                and self._running_image() == new["image_id"])

    def _make_status_dir(self, quiet: bool = False) -> bool:
        """The status directory made as `unit start` makes it (root, 0755, its parents as needed) when it is absent;
        False, with one `status-error` line, when it cannot be. It never raises."""
        try:
            make_status_dir(self.status_dir, self.chown)
        except OSError as exc:
            if self._owed is None and not quiet:
                self.log("status-error", error=exc.strerror or type(exc).__name__)
            return False
        return True

    def _write_cut_status(self, result: str, answers: bool = False) -> bool:
        """A cut switch's status, written even where none exists (/run empties at a reboot): True when it was."""
        if not self._make_status_dir():
            self._owed, self._owed_answers = result, answers     # said by _make_status_dir
            return False
        return self._write_status(result, answers)

    def _status_after(self, cut: Optional[str]) -> None:
        """The status after reconcile settled the journal, with Docker's image (read now). A cut switch's record was
        processed and never got its status, so it gets `cut` now (applied when the journal's new image started and
        passed, else rolled-back); the journal holds it as status_pending until it is written, then is settled without
        it. After a plain reboot (`cut` None) an existing status keeps its result and none is written where none
        exists: no record was processed."""
        if cut is None:
            self._refresh_status()
            return
        if self._write_cut_status(cut, True):
            self._answered(cut)

    def _refresh_status(self) -> None:
        if self._owed is not None:                           # the last record's own result was never written
            self._retry_owed()
            return
        try:
            old = json.loads((self.status_dir / STATUS_FILE).read_bytes())
        except (OSError, ValueError):
            return
        kept = old.get("result") if isinstance(old, dict) else None
        if kept not in RESULTS:
            return
        mine = parse_kept(self._bytes(KEPT_FILE))["status"]
        if self.shares and (mine is None or (mine["image_id"], mine["result"]) != (old.get("image_id"), kept)):
            return                                           # another place's answer stands there
        self._write_status(kept)

    # -- run --

    def run_start(self) -> str:
        """`run`'s start: one reconcile (run takes no --wait-databroker: one probe). Deferred or busy, it touched nothing,
        and run_poll() reconciles again at each poll, processing no spool record, until a reconcile ends otherwise. What the
        journal says waits for a parked vehicle still waits when that reconcile judged nothing."""
        self._unparked = self._waiting() is not None
        outcome = self.reconcile()
        self._after_reconcile(outcome)
        self.restore_status()
        self._restore_update()
        if not (self._retry or self._measured):
            self._finish_record()
        return outcome

    def _after_reconcile(self, outcome: str) -> None:
        self._retry = outcome in RECONCILE_RETRY
        self._held = outcome == "bounds"
        self._measured = outcome == "measurement"
        if self._unparked and outcome == "running":
            self._down = None
        # one that ended before it judged a candidate (expired, measurement, stuck, bounds, deferred, busy) ends no wait
        self._unparked = outcome == "not-parked" or (self._unparked and outcome in WAIT_KEPT)
        self._again_at = (self.clock() + UNREADABLE_EVERY_S if outcome in ("unreadable", "stuck")
                          else self._try_again_at() if outcome in ("failed", "not-parked") else None)
        if self._down is not None and outcome in ("started", "failed", "unreadable", "none"):
            was, self._down = self._down, None
            self._restarted_at = self.clock()
            cur = self.state["current"]
            if outcome != "started" or cur is None or cur["image_id"] != was:
                self._write_cut_status("rolled-back")      # the image that was applied no longer runs

    def _check_app(self) -> None:
        """Every APP_CHECK_S, for `run`: the app this updater started and recorded as current reads exited (its container is
        there, by its own label): the status is written again (its image_id null), then one reconcile. At most
        APP_RESTARTS of them; past that the app is left down and the status reads rolled-back with no image. The count
        starts again with a switch that was applied, or once a restarted app has run for an hour. A reconcile that
        touched nothing is no try and is made again at the next look, and the spool is read meanwhile. A container that was
        removed (teardown) is not restarted, and nothing is done while a measurement is marked."""
        now, cur = self.clock(), self.state["current"]
        if self._app_at is None:
            self._app_at = now
        if now - self._app_at < APP_CHECK_S:
            return
        self._app_at = now
        if self._held or (self.ota is not None and os.path.lexists(str(self.measurement_marker))):
            return
        if self._unparked:                                 # none runs: a version waits for the vehicle's next stop
            quiet, self._quiet = self._quiet, True
            try:
                # a vehicle that only prevents driving when it is asked says no more than that it is parked: the reconcile asks
                if self._asks_word_parked():
                    parked = self._vehicle_word(inhibited=False)[0] is None
                elif self._asks_inhibit() and not self.manifest.get("serves_no_speed"):
                    parked = self._reads_as_parked()
                else:
                    parked = self._may_change()
            finally:
                self._quiet = quiet
            if parked:
                outcome = self.reconcile()
                if outcome not in RECONCILE_RETRY:
                    self._after_reconcile(outcome)
            return
        if cur is None or self._restarts > APP_RESTARTS:
            return
        try:
            state = self.docker.status(self.container)
            if state == "running" and self._restarts and now - self._restarted_at >= 3600.0:
                self._restarts = 0
            if state not in ("exited", "dead") or self.docker.image_label(self.container) != cur["image_id"]:
                return
            self.sleep(POLL_S)                             # a teardown removes what it stopped: that is no exit of the app's
            if self.docker.status(self.container) != state:
                return
        except ota_docker.DockerError:
            return
        if self._down is None:
            self._restarts += 1
            left = self._restarts > APP_RESTARTS
            self.log("app-exited", image_id=cur["image_id"], restarts=self._restarts - 1, left_down=left)
            if left:
                self._write_cut_status("rolled-back")
                return
            self._down = cur["image_id"]
            self._refresh_status()
            self._say_app()                                  # before it is tried again, which takes its time
        outcome = self.reconcile()
        if outcome not in RECONCILE_RETRY:
            self._after_reconcile(outcome)

    def run_poll(self) -> Optional[str]:
        """One poll of `run`, and app-state.json written again: after an act, and else every APP_CHECK_S."""
        result = self._poll()
        if result is not None or self._app_said_at is None or self.clock() - self._app_said_at >= APP_CHECK_S:
            self._say_app()
        return result

    def _poll(self) -> Optional[str]:
        """One poll of `run`: a reconcile while the last one touched nothing (no spool read at that poll), else
        poll_once(). After one that found a measurement marked: a reconcile as soon as the marker is gone. After one that ended at the
        hour's bound: poll_once() until the hour has room for every candidate (with
        room for one only, a failing first one would take it each time and the rollback target never start), then a
        reconcile. After an unreadable image, a container that could not be removed or a `docker run` that itself failed:
        poll_once(), and a reconcile every UNREADABLE_EVERY_S. After any other
        outcome (started, failed, none, ...) it reconciles only when the app exits (_check_app)."""
        if self._due:
            self._flush()
        if self._late:
            self._write_log()
        if self._update_due:
            self._show_update()
        if (self._retry or (self._again_at is not None and self.clock() >= self._again_at)
                or (self._measured and not os.path.lexists(str(self.measurement_marker)))
                or (self._held and len(self._recent_starts()) + self._room_for <= STARTS_PER_HOUR)):
            self._after_reconcile(self.reconcile())
            if not self._retry:
                self.restore_status()                      # run_start's own came before the app ran
                if not self._measured:
                    self._finish_record()
            return None
        if self._record is not None and not self._measured:
            self._finish_record()
        result = self.poll_once()
        if result == "applied" and self._switched is not None:
            self._restarts, self._down, self._unparked = 0, None, False
        elif result is not None and self._unparked and self._waiting() is None:
            self._down, self._unparked = None, False         # a switch rolled back: its outcome replaced what waited
        if result is None:
            self._check_app()
        self._end_update()
        return result


# --- the commands ----------------------------------------------------------------------------------------------------

def _run_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--manifest", required=True, help="the host's manifest, outside the repo")
    p.add_argument("--host-role", required=True, choices=HOST_ROLES)
    p.add_argument("--arch", required=True, choices=("amd64", "arm64"))
    p.add_argument("--state", required=True, help="the updater's state directory: it exists, never /var/lib, never in the repo")
    p.add_argument("--spool-dir", default=SPOOL_DIR)
    p.add_argument("--status-dir", default=STATUS_DIR)
    p.add_argument("--runtime-dir", default=RUNTIME_DIR)
    p.add_argument("--docker-config", default=DOCKER_CONFIG_DIR, help="DOCKER_CONFIG of every pull")
    p.add_argument("--marker", default=TWIN_CONTROL_MARKER, help="the twin-control marker")
    p.add_argument("--lock", default=SCENARIO_LOCK, help="the scenario lock (an flock; never created here)")
    p.add_argument("--registry-file", default=None, help="the pulling host's root-only file with the registry host")
    p.add_argument("--place", default=None, help="the application whose own place this updater serves, one of the manifest's `places`; "
                   "not given: the first place, with every application that has none")
    p.add_argument("--key-word", default=None, help="the file that names the key this guest was installed with: a manifest that "
                   "pins another, or none, is refused (guest_push.py install)")
    p.add_argument("--cpuset", default=None, help="the app container's CPU list; required on the orin")
    p.add_argument("--after-start", default=None, help="a command run after each start, the container's name appended")
    p.add_argument("--home", default=os.path.expanduser("~"), help="where a manifest path's '~/' points")
    p.add_argument("--docker", default="docker", help="the Docker command, shlex-split")
    p.add_argument("--kuksa", default=KUKSA_ADDRESS, help="the databroker the health check reads")
    p.add_argument("--armed-marker", default=OTA_ARMED_MARKER, help="the owner's ota-armed marker (an `ota` manifest's gate)")
    p.add_argument("--measurement-marker", default=MEASUREMENT_MARKER, help="present while a measurement session runs")
    p.add_argument("--time-state", default=TIME_STATE_FILE, help="the time gate's state file; a statement is judged only while "
                   "it reads network (orin on pi4-linux)")
    p.add_argument("--feed-peer", default=None, help="the one address the app takes the cluster feed from (its VV_FEED_PEER): an "
                   "IPv4 literal in loopback or RFC 1918; not given, any sender's")
    p.add_argument("--l4t-file", default=L4T_RELEASE_FILE, help="the L4T release file a statement's compat.l4t is held to")
    p.add_argument("--vss-gen", default=None, help="the stack's VSS generation manifest, whose sha256 a statement names")
    p.add_argument("--vss-auth", default=os.environ.get(VSS_AUTH_ENV), help="the databroker's token deployment (default: "
                   "SDV_VSS_AUTH; neither: the databroker checks no token)")
    p.add_argument("--openssl", default="openssl", help="the openssl a statement is verified with (OpenSSL >= 3.0)")
    p.add_argument("--ip", default="ip", help="the ip the Pi 5's push checks its route with (a `pi5` manifest)")
    p.add_argument("--sys-net", default="/sys/class/net", help="where the Pi 5's push reads the route's interfaces")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="ota_lite.py", description="ota-lite: the app container's updater")
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check", help="load the manifest and say whether it passes")
    c.add_argument("--manifest", required=True)
    c.add_argument("--host-role", required=True, choices=HOST_ROLES)
    c.add_argument("--arch", required=True, choices=("amd64", "arm64"))
    r = sub.add_parser("run", help="poll the spool every second and act on each new record")
    _run_args(r)
    r.add_argument("--once", action="store_true", help="read the spool once, act on a new record, and exit")
    rc = sub.add_parser("reconcile", help="bring the journal back in line with Docker after a reboot, and exit (the boot unit)")
    _run_args(rc)
    rc.add_argument("--check", action="store_true", help="only check the arguments as reconcile reads them (as root, the "
                    "registry file included), and exit: no Docker call, nothing written (install-reconcile.sh runs it)")
    rc.add_argument("--wait-databroker", default="0", help="seconds to wait for the databroker before any start: one probe, "
                    "then one every 5 s (0: the one probe); not answering ends it deferred (the boot unit's)")
    rc.add_argument("--valid-until", default=None, help="YYYY-MM-DDTHH:MM:SSZ: past it, reconcile ends expired and touches "
                    "nothing (the boot unit's day)")
    t = sub.add_parser("teardown", help="stop and remove the container labelled sdv.ota.app; with several, --place or --all says which")
    t.add_argument("--docker", default="docker")
    which = t.add_mutually_exclusive_group()
    which.add_argument("--place", default=None, metavar="NAME", help="only that application's container, in whichever place it is")
    which.add_argument("--all", action="store_true", help="every application's")
    t.add_argument("--status-dir", default=STATUS_DIR, help="where app-state.json says that the app is missing")
    rp = sub.add_parser("reprocess", help="forget the last processed record, so the spool's record is processed again")
    rp.add_argument("--state", required=True)
    u = sub.add_parser("unit", help="the transient systemd unit ota-lite")
    us = u.add_subparsers(dest="unit_cmd", required=True)
    s = us.add_parser("start")
    _run_args(s)
    s.add_argument("--cpus", default=None, help="the unit's AllowedCPUs; required on the orin")
    s.add_argument("--python", default=sys.executable, help="the Python the unit runs (the venv with kuksa-client)")
    for word in ("stop", "status"):
        us.add_parser(word).add_argument("--place", default=None, help="the unit of that application's own place")
    return p


class Usage(Exception):
    pass


class RefusedManifest(Usage):
    pass


def _say_missing(a: argparse.Namespace, docker: Any) -> None:
    """At a refused manifest: app-state.json says that the journal's app is missing, which nobody starts now. An app that still
    runs is left to its last word, which grows old. It never raises: the refusal is what the caller has to say."""
    try:
        j = json.loads((Path(a.state).expanduser() / JOURNAL_FILE).read_bytes())
        name = journal_app_recs(j)[0]["name"]
        d = docker if docker is not None else ota_docker.Docker(shlex.split(a.docker))
        if d.status(of_place(APP_CONTAINER, a.place)) != "running":
            make_status_dir(Path(a.status_dir), chown_root)
            write_app_state(a.status_dir, name, APP_MISSING, a.place)
    except FileNotFoundError:
        return                                               # no app was ever installed
    except (OSError, ValueError, KeyError, IndexError, TypeError, ota_docker.DockerError) as exc:
        print("ota-lite: %s is not written (%s)" % (APP_STATE_FILE, type(exc).__name__), file=sys.stderr)


def place_problems(place: Optional[str], places: Sequence[str], state: Any) -> List[str]:
    """Why an updater of `place` may not start: the manifest gives that application none, or the state directory is another place's.
    Two updaters on one state directory would each take the other's journal for its own."""
    if place is not None and place not in places:
        return ["--place names no application of the manifest's places"]
    d = Path(state).expanduser()
    try:
        there: Optional[str] = (d / PLACE_FILE).read_text(encoding="ascii").strip()
    except FileNotFoundError:
        there = None
    except (OSError, ValueError):
        return ["the state directory's file %s cannot be read" % PLACE_FILE]
    if there != place and (there is not None or (d / STATE_FILE).exists() or (d / JOURNAL_FILE).exists()):
        return ["the state directory is another place's: each place needs one of its own"]
    return []


def _prepare(a: argparse.Namespace, launcher: bool = False) -> Tuple[Dict[str, Any], Optional[str], Optional[List[str]]]:
    """run's, reconcile's and unit start's checks, before anything starts: (the manifest, the cpuset, the after-start
    argv). With an ecr entry or an `ota` section (a statement-admitted image is always pulled from the registry), `run`
    reads the registry file (registry_host); the launcher, which runs as the login, never opens that root-only file and
    checks only what its path shows (registry_file_problems)."""
    problems = state_dir_problems(a.state) or status_dir_problems(a.status_dir, a.state)
    if problems:
        raise Usage("; ".join(problems))
    if a.feed_peer is not None and not feed_peer_ok(a.feed_peer):
        raise Usage("--feed-peer is not an IPv4 literal in loopback or RFC 1918")
    try:
        m = ota_manifest.load(a.manifest, a.host_role, a.arch)
        problems = [] if a.key_word is None else ota_manifest.key_word_problems(m, a.key_word)
        if problems:
            raise ota_manifest.ManifestRefused(problems)
    except ota_manifest.ManifestRefused as exc:
        raise RefusedManifest("the manifest is refused: %s" % exc) from None
    problems = place_problems(a.place, m.get("places", ()), a.state)
    if problems:
        raise Usage("; ".join(problems))
    try:
        cpuset = cpu_list(a.cpuset, a.host_role, "--cpuset")
    except ValueError as exc:
        raise Usage(str(exc)) from None
    if a.vss_auth is not None:
        now = float("-inf") if a.cmd == "reconcile" else time.time()          # reconcile judges the ends after its wait
        problems = vss_auth_problems(a.vss_auth, [c["name"] for c in m["components"] if c["class"] == "app"], now, a.kuksa)
        if problems:
            raise Usage("; ".join(problems))
    after: Optional[List[str]] = None
    if a.after_start is not None:
        try:
            after = shlex.split(a.after_start)
        except ValueError as exc:
            raise Usage("--after-start cannot be split by shlex (%s)" % exc) from None
        if not after:
            raise Usage("--after-start is empty")
    # the Pi 4's guest has no way to the registry: a statement there admits an image its manifest lists as a tar
    if (m.get("ota") is not None and a.host_role != "pi4-linux") or any(
            c.get("pull", {}).get("via") == "ecr" for c in m["components"] if c["class"] == "app"):
        if launcher:
            found = registry_file_problems(a.registry_file)
            if found:
                raise Usage("; ".join(found))
        else:
            try:
                registry_host(a.registry_file)
            except ValueError as exc:
                raise Usage(str(exc)) from None
    return m, cpuset, after


def _default_runner(cmd: Sequence[str]) -> Any:
    return subprocess.run(list(cmd), capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL)


def _unit_state(runner: Callable[[Sequence[str]], Any], unit: str = UNIT) -> str:
    r = runner(["systemctl", "is-active", unit])
    return (r.stdout or "").strip() or "unknown"


def _reconcile_bounds(a: argparse.Namespace) -> Tuple[float, Optional[float]]:
    """reconcile's --wait-databroker (finite seconds, 0 or more) and --valid-until (None or seconds since the epoch)."""
    try:
        wait = float(a.wait_databroker)
    except ValueError:
        wait = -1.0
    if not (wait >= 0 and wait != float("inf")):
        raise Usage("--wait-databroker is not a number of seconds, 0 or more")
    until: Optional[float] = None
    if a.valid_until is not None:
        try:
            until = valid_until(a.valid_until)
        except ValueError:
            raise Usage("--valid-until is not YYYY-MM-DDTHH:MM:SSZ (UTC)") from None
    return wait, until


def _unit_start(a: argparse.Namespace, runner: Callable[[Sequence[str]], Any]) -> int:
    _m, cpuset, _after = _prepare(a, launcher=True)
    try:
        cpus = cpu_list(a.cpus, a.host_role, "--cpus")
    except ValueError as exc:
        raise Usage(str(exc)) from None
    unit, boot_unit = of_place(UNIT, a.place), RECONCILE_UNIT
    boot_file = RECONCILE_UNIT_FILE
    if a.place is not None:
        boot_unit, boot_file = (n.replace(".service", "-%s.service" % a.place) for n in (boot_unit, boot_file))
    state = _unit_state(runner, unit)
    if state in ACTIVE_STATES:
        raise Usage("a unit %s is %s: stop it first (unit stop)" % (unit, state))
    if os.path.lexists(boot_file):                  # installed: one reconcile at a time, refused plainly here
        state = _unit_state(runner, boot_unit)
        if state in ACTIVE_STATES:
            raise Usage("the boot unit %s is %s: it reconciles (and may wait for the databroker); wait for it to end, or "
                        "remove it (install-reconcile.sh remove)" % (boot_unit, state))
    ab = os.path.abspath
    owner = (str(os.getuid()), str(os.getgid()))
    for path, mode, (uid, gid) in ((a.spool_dir, "0700", owner), (a.status_dir, "0755", ("root", "root")),
                                   (a.runtime_dir, "0700", ("root", "root")), (a.docker_config, "0700", ("root", "root"))):
        r = runner(["sudo", "-n", "install", "-d", "-m", mode, "-o", uid, "-g", gid, ab(path)])
        if r.returncode != 0:
            print("ota-lite: unit start: making %s failed (exit %d)" % (ab(path), r.returncode), file=sys.stderr)
            return 1
    run = ["run", "--manifest", ab(a.manifest), "--host-role", a.host_role, "--arch", a.arch, "--state", ab(a.state),
           "--spool-dir", ab(a.spool_dir), "--status-dir", ab(a.status_dir), "--runtime-dir", ab(a.runtime_dir),
           "--docker-config", ab(a.docker_config), "--marker", ab(a.marker), "--lock", ab(a.lock), "--home", ab(a.home),
           "--docker", a.docker, "--kuksa", a.kuksa, "--armed-marker", ab(a.armed_marker),
           "--measurement-marker", ab(a.measurement_marker), "--openssl", a.openssl]
    if a.l4t_file != L4T_RELEASE_FILE:          # the default is the unit's own: no /etc path in the launcher's argv
        run += ["--l4t-file", ab(a.l4t_file)]
    if a.time_state != TIME_STATE_FILE:
        run += ["--time-state", ab(a.time_state)]
    if a.feed_peer is not None:
        run += ["--feed-peer", a.feed_peer]
    if a.vss_gen is not None:
        run += ["--vss-gen", ab(a.vss_gen)]
    if a.key_word is not None:
        run += ["--key-word", ab(a.key_word)]
    if a.place is not None:
        run += ["--place", a.place]
    if a.vss_auth is not None:
        run += ["--vss-auth", a.vss_auth]
    if a.ip != "ip":
        run += ["--ip", a.ip]
    if a.sys_net != "/sys/class/net":
        run += ["--sys-net", ab(a.sys_net)]
    if a.registry_file is not None:
        run += ["--registry-file", ab(a.registry_file)]
    if cpuset is not None:
        run += ["--cpuset", cpuset]
    if a.after_start is not None:
        run += ["--after-start", a.after_start]
    cmd = (["sudo", "-n", "systemd-run", "--unit=" + unit, "--property=Type=exec", "--property=NoNewPrivileges=yes",
            "--property=Restart=on-failure", "--property=RestartSec=5", "--property=RestartPreventExitStatus=2 %d" % EXIT_STATE]
           + (["--property=AllowedCPUs=" + cpus] if cpus is not None else [])
           + ["--collect", a.python, "-B", str(Path(__file__).resolve())] + run)
    r = runner(cmd)
    if r.returncode != 0:
        print("ota-lite: unit start: systemd-run failed (exit %d)" % r.returncode, file=sys.stderr)
        return 1
    state = _unit_state(runner, unit)
    print("ota-lite: unit %s is %s" % (unit, state))
    return 0 if state == "active" else 1


def main(argv: Optional[Sequence[str]] = None, runner: Optional[Callable[[Sequence[str]], Any]] = None, docker: Any = None,
         source_factory: Optional[Callable[[], Any]] = None, clock: Optional[Callable[[], float]] = None,
         wall: Optional[Callable[[], float]] = None, sleep: Optional[Callable[[float], None]] = None,
         hook: Optional[Callable[[Sequence[str]], int]] = None) -> int:
    a = build_parser().parse_args(argv)
    run_cmd = runner if runner is not None else _default_runner
    try:
        if a.cmd == "check":
            try:
                m = ota_manifest.load(a.manifest, a.host_role, a.arch)
            except ota_manifest.ManifestRefused as exc:
                raise Usage("the manifest is refused: %s" % exc) from None
            apps = sum(1 for c in m["components"] if c["class"] == "app")
            print("ota-lite check: the manifest is ok: %d components (%d app-class), %d scenarios"
                  % (len(m["components"]), apps, len(m["scenarios"])))
            return 0
        if a.cmd == "reprocess":
            problems = state_dir_problems(a.state)
            if problems:
                raise Usage("; ".join(problems))
            mark = Path(a.state).expanduser() / MARK_FILE
            existed = mark.exists()
            if existed:
                mark.unlink()
            print("ota-lite reprocess: %s" % ("the mark is cleared: the spool's record is processed again" if existed
                                              else "no record was marked processed"))
            return 0
        if a.cmd == "teardown":
            d = docker if docker is not None else ota_docker.Docker(shlex.split(a.docker))
            label = APP_LABEL if a.place is None else "%s=%s" % (APP_LABEL, a.place)

            def there() -> List[str]:
                return list(d.labelled(label))
            names = there()
            if a.place is None and not a.all and any(n.startswith(APP_CONTAINER + "-") for n in names):
                raise Usage("there are places of their own (%s): --place NAME takes one application away, --all every one" % ", ".join(sorted(names)))
            for n in names:
                d.stop(n)
                d.remove(n)
            left = there()
            try:
                pre = APP_CONTAINER + "-"
                own = {n[len(pre):] for n in names if n.startswith(pre)}
                for place in ([None] if a.place is None or APP_CONTAINER in names else []) + sorted(own or {a.place} - {None}):
                    name = (a.place if names else None) or read_app_name(a.status_dir, place)     # the first place's file may name another's
                    if name is not None and not left:
                        write_app_state(a.status_dir, name, APP_MISSING, place)
            except OSError as exc:
                print("ota-lite teardown: %s cannot be written (%s)" % (APP_STATE_FILE, exc.strerror or type(exc).__name__), file=sys.stderr)
                return 1
            print("ota-lite teardown: %d container(s) labelled %s removed, %d left" % (len(set(names) - set(left)), label, len(left)))
            return 0 if not left else 1
        if a.cmd == "unit":
            if a.unit_cmd == "start":
                return _unit_start(a, run_cmd)
            unit = of_place(UNIT, a.place)
            if a.unit_cmd == "stop":
                r = run_cmd(["sudo", "-n", "systemctl", "stop", unit])
                state = _unit_state(run_cmd, unit)
                print("ota-lite: unit %s is %s" % (unit, state))
                if r.returncode != 0 or state != "inactive":
                    return 1
                return 0
            state = _unit_state(run_cmd, unit)
            print("ota-lite: unit %s is %s" % (unit, state))
            return 0 if state == "active" else 1
        # run and reconcile
        try:
            m, cpuset, after = _prepare(a)
        except RefusedManifest:
            if not getattr(a, "check", False):
                _say_missing(a, docker)
            raise
        wait, until = _reconcile_bounds(a) if a.cmd == "reconcile" else (0.0, None)
        if a.cmd == "reconcile" and a.check:
            print("ota-lite reconcile --check: the arguments pass")
            return 0
        u = Updater(m, a.state, spool_dir=a.spool_dir, status_dir=a.status_dir, runtime_dir=a.runtime_dir,
                    docker_config=a.docker_config, marker=a.marker, lock=a.lock, registry_file=a.registry_file, cpuset=cpuset,
                    after_start=after, home=a.home, kuksa=a.kuksa,
                    docker=docker if docker is not None else ota_docker.Docker(shlex.split(a.docker)),
                    source_factory=source_factory, clock=clock or time.monotonic, wall=wall or time.time,
                    sleep=sleep or time.sleep, hook=hook or run_hook, armed_marker=a.armed_marker,
                    measurement_marker=a.measurement_marker, l4t_file=a.l4t_file, vss_gen=a.vss_gen, openssl=a.openssl,
                    ip=a.ip, sys_net=a.sys_net, wait_databroker=wait, valid_until=until, time_state=a.time_state,
                    feed_peer=a.feed_peer, vss_auth=a.vss_auth, place=a.place, manifest_file=Path(a.manifest).expanduser())
        try:
            u.check_log()
        except OSError as exc:
            raise Usage(str(exc.strerror)) from None
        if a.place is not None:
            u.claim_state_dir()
        u.log("updater-start", host_role=a.host_role, arch=a.arch, components=len(m["components"]), cpuset=cpuset,
              feed_peer=a.feed_peer is not None, after_start=after is not None, manifest_sha256=ota_docker.sha256_file(Path(a.manifest).expanduser()),
              cmd=a.cmd, release_checks=m.get("ota") is not None, listed_signed=ota_manifest.listed_signed(m),
              bench=ota_manifest.is_bench(m),
              information=(m.get("ota") or {}).get("information"), energy_asked="energy_min_pct" in ((m.get("ota") or {}).get("vehicle") or {}))
        if a.cmd == "reconcile":
            outcome = u.reconcile()
            print("ota-lite reconcile: %s" % outcome)
            if not u._flush():                               # no poll follows that would write it
                print("ota-lite reconcile: the state directory cannot be written: the next start does this again", file=sys.stderr)
                return 1
            return 0 if outcome in RECONCILE_OK else 1
        u.run_start()
        if a.once:
            u.run_poll()
            return 0
        stopping: List[bool] = []

        def _stop(_signum: int, _frame: Any) -> None:
            stopping.append(True)
        signal.signal(signal.SIGTERM, _stop)
        signal.signal(signal.SIGINT, _stop)
        while not stopping:
            u.run_poll()
            u.sleep(POLL_S)
        u.log("updater-stop")
        return 0
    except Usage as exc:
        print("ota-lite: refused: %s" % exc, file=sys.stderr)
        return 2
    except StateFault as exc:
        print("ota-lite: stopped: %s: put the file right or move it away, then start again (sdv/ota/README.md, A state file of "
              "another form)" % exc, file=sys.stderr)
        return EXIT_STATE


if __name__ == "__main__":
    sys.exit(main())
