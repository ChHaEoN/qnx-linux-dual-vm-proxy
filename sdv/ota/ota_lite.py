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
                    [--armed-marker P] [--measurement-marker P] [--l4t-file F] [--vss-gen F] [--openssl EXE]
    ota_lite.py reconcile (run's arguments, without --once) [--wait-databroker S] [--valid-until T] [--check]
    ota_lite.py teardown [--docker PREFIX]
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
  start    app_run_argv(): the argv from `run` on (the Docker prefix goes in front), COMMON equal to
           sdv/stack/stack.py's (a test holds them equal), the image run by the reference whose config digest was
           proved, APP_IMAGE_ID the config digest.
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
  A record equal in bytes to the last processed one is not processed again (the mark is kept in the state directory,
  so it holds across restarts; `reprocess` clears it). The mark is written before the act: no record is retried, and
  one pull of the app at most is made per record (with the ecr statement source, one pull of its statement before it).

THE RELEASE CHECKS (only with the manifest's `ota` section)
  statement  at step 4, an image_id the manifest lacks is admitted only by its release statement: from
             the `ota` section's source (ecr: the statement is the next one, sdv-twin/releases:rel-NNNN
             (a test-statement day's test-NNNN), NNNN the spent sequence of the manifest's kind + 1, in at least four digits;
             the kind is release when the `ota` section pins release_key, else test; `docker pull
             <registry>/sdv-twin/releases:<that tag>` with DOCKER_CONFIG the credentials directory, then
             statement.json and statement.sig read from the image's layers in its save stream; the statement must be
             of its tag's kind and carry its tag's sequence, and no other tag is ever tried; dir: <path>/<hex>.json
             and <hex>.sig, never through a link), then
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
  may-run    every switch (a manifest image's too): the ota-armed marker set, the vehicle parked (SPEED_LEAF reads
             0 through the health check's source), the scenario lock free (taken, held through the act), no
             measurement marker (lexists), then the hour's bound.
  Each refusal comes before any pull of the app. The installed sequence rises only when the image passed its check,
  at its switch or when reconcile starts it after a cut. A verified statement the board acted on spends its sequence:
  refused at compat or anti-rollback, or its image started (passed, or rolled back after its check),
  at its switch or when reconcile starts it after a cut. A statement that fails to verify, names another image or is
  absent spends nothing. A statement that fails only on not_after (all else good) spends its sequence and is never
  applied. The spent sequence moves only the ecr lookup: with dir a statement is found by its image, and
  anti-rollback alone (the installed sequence) decides.
  Without an `ota` section none of this applies: an image the manifest lacks is refused at step 4.

THE PI 5'S PUSH (only with the manifest's `pi5` section)
  After a record's status is written, and only when that write succeeded, the record switched to an image a statement
  admitted in this record and the switch returned applied, the statement is a test statement with exactly one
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
  (`reprocess` is a new record, by hand). The log gets one line {"event": "pi5", "image_id", "payload", "result"};
  status.json keeps its three keys (the Orin's result). Any exception in the hook is logged as `pi5-error` with its
  kind only, and polling goes on. A test statement with companions and no `pi5` section logs one `pi5-skip` line.

THE JOURNAL AND RECONCILE (power loss, and the boot unit's form)
  Every switch writes journal.json ({"version", "state": "switching", "current": the new image, "rollback": the
  rollback target}) and syncs it and the directory before the stop; when the act ends it is settled (the state's
  current and previous). `reconcile`, which `run` does at its start and the boot unit ota-reconcile.service runs
  alone: past --valid-until (read first, and again after the wait) it ends expired; it takes an exclusive flock on
  <state>/reconcile.lock (made 0600, never removed), held by another reconcile it ends busy; no journal does nothing
  (no Docker call); a settled journal whose current Docker runs does nothing; with an `ota` section and the
  measurement marker set nothing is touched and the journal kept; then, before any container is removed, it
  probes the databroker: one read of the leaves the health check reads, through the check's source (a read that
  raises, or no source, is no answer; one that returns, values or None, is one), then one every PROBE_EVERY_S up to
  --wait-databroker seconds (0, run's: the one probe); no answer ends it deferred. Expired, busy and deferred touch
  nothing: no container removed or started, no start counted, no status written, the journal kept, exit 1; `run`
  reconciles again at each poll while its reconcile ends deferred or busy and processes no spool record until one
  ends otherwise (never after a failed one, which spent its starts). Else any sdv-ota-app is removed and the
  journal's current, then its rollback target, is started and checked, never pulled (an image gone from the store
  is skipped), each start within the hour's bound. The one started becomes the state's current and the next
  candidate its previous, as the journal is settled, and a statement image raises its kind's installed sequence.
  When every check fails the journal is kept for the next start; when nothing can be started it is settled with
  none. Reconcile is outside the may-run gate but for that marker (at boot /run holds no ota-armed marker and the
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
                  target). scenario: the one last accepted. starts: the wall-clock times of the last hour's starts.
  processed       the mark of the last record processed.
  journal.json    the switch in hand, or the settled outcome (above), with status_pending while a cut switch's
                  status is not yet written.
  reconcile.lock  one reconcile at a time (an flock; made 0600, never removed).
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
                  It is appended to without following a symbolic link (a link, or anything but a regular file, stops
                  the updater).

BOUNDS  at most STARTS_PER_HOUR container starts in any hour, rollbacks included; one pull of the app per record, and
        with the ecr statement source one pull of its statement before it; no retry.

Does not demonstrate: secure OTA (a signature check against a key file on the host; no secure boot, no root of trust;
registry access control is not signing), that a manifest-listed image is signed (the manifest admits it),
a platform or host rollback (only the app container moves), any timing, or that a heartbeat is a correct app (it is
the app's own report). The may-run gate reads markers and a simulated speed leaf, not a vehicle. The Pi 5's push is
tested against a fake adb only: that its result reaches the cloud (status.json keeps three keys) is not shown.
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import io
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
import time
import zlib
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import ota_docker
import ota_health
import ota_manifest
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
OUT_TMPFS = "/out:rw,nosuid,nodev,noexec,size=16m"   # the one departure from the manifest form of the design notes
COMMON = ["--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--log-opt", "max-size=10m",
          "--memory", "512m", "--memory-swap", "512m"]  # sdv/stack/stack.py's COMMON, held equal by a test

SPOOL_FILE = "desired.json"
STATUS_FILE = "status.json"
STATUS_TMP = ".status.json.tmp"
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
HOUR_S = 3600.0
AFTER_START_TIMEOUT_S = 30.0    # --after-start's bound per start, as the stack's SDV_AFTER_START
CPUSET_FORBIDDEN = (0, 1, 2, 4)  # the stack's rule: on the Orin QEMU's cores (0-2) and the probe's (4)
ACTIVE_STATES = ("active", "activating", "deactivating", "reloading", "refreshing")
REGISTRY_PLACEHOLDER = "<registry>"
OTA_LITE_VERSION = "1.1.0"      # what a statement's compat.ota_lite_min is held to
OTA_ARMED_MARKER = "/run/sdv-local/ota-armed"     # the owner's, per day (/run empties at a reboot)
MEASUREMENT_MARKER = "/run/sdv-local/measurement"  # set by whoever runs a measurement session
L4T_RELEASE_FILE = "/etc/nv_tegra_release"
L4T_FILE_MAX_BYTES = 4096
SPEED_LEAF = "Vehicle.Speed"    # the simulated source's speed: parked is 0
# design values: the spawned push's bound, above the sum of its steps' own bounds for a payload of 16 files and 32
# VHAL rows (a test sums them), so it ends a push that hangs, never one whose every step keeps its bound; and SIGTERM's
# grace before SIGKILL
PI5_PUSH_BOUND_S = 7200.0
PI5_PUSH_GRACE_S = 10.0
PI5_ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C"}   # the push's fixed environment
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
JOURNAL_STATES = ("switching", "settled")
RECONCILE_OK = ("no-journal", "running", "started")
RECONCILE_RETRY = ("deferred", "busy")   # touched nothing: `run` reconciles again at each poll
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


class SpoolRefused(Refused):
    """A spool record refused at step 1, 2 or 3 (its bytes, its JSON, its form)."""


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


def app_run_argv(name: str, image_id: str, reference: str, cpuset: Optional[str] = None) -> List[str]:
    """The start of the app container, from `run` on: the Docker prefix goes in front. `reference` is the store
    ID or the reference by digest whose config digest was proved to be `image_id`; `cpuset` is given exactly when the
    updater has one. ValueError for a value that is not of its form (none can become a flag)."""
    if not (isinstance(name, str) and len(name) <= 32 and _NAME.fullmatch(name)):
        raise ValueError("the app's name is not a manifest name")
    if not image_id_ok(image_id):
        raise ValueError("the image_id is not a config digest")
    if not (isinstance(reference, str) and _REF.fullmatch(reference)):
        raise ValueError("the reference is neither a store ID nor a reference by digest")
    if cpuset is not None:
        cpu_list(cpuset, "", "the cpuset")
    return (["run", "-d", "--name", APP_CONTAINER, "--label", "%s=%s" % (APP_LABEL, name), "--label", "%s=%s" % (IMAGE_LABEL, image_id)]
            + list(COMMON) + (["--cpuset-cpus", cpuset] if cpuset is not None else [])
            + ["--network", "host", "--read-only", "--tmpfs", OUT_TMPFS,
               "-e", "APP_IMAGE_ID=" + image_id, "-e", "KUKSA_ADDRESS=" + KUKSA_ADDRESS, "-e", "HBH_LOG=" + HBH_LOG,
               "--restart", "no", reference])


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


def write_status(directory: Any, image_id: Optional[str], scenario: Optional[str], result: str) -> Path:
    """Write DIRECTORY/status.json by write-then-rename through .status.json.tmp, mode 0644. Refuses a value
    outside the rules (StatusRefused, a ValueError) before any file is touched."""
    data = status_bytes(image_id, scenario, result)
    return _atomic_write(Path(directory), STATUS_FILE, STATUS_TMP, data, 0o644)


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


def kuksa_source(address: str) -> Any:
    """The health check's source through kuksa-client: the one place ota_kuksa is imported."""
    import ota_kuksa
    return ota_kuksa.KuksaSource(address)


# --- the release checks' inputs -------------------------------------------------------------------------------

def gate_armed_and_parked(armed_marker: Any, source_now: Callable[[], Any], log: Callable[..., None]) -> None:
    """The may-run gate's first two conditions, shared with ota_pi5: the ota-armed marker set and the vehicle
    parked (SPEED_LEAF reads 0 through `source_now()`, None when there is no source); Refused at may-run, else None. A
    `parked` line is logged either way."""
    if not os.path.exists(str(armed_marker)):
        raise Refused("may-run", "the ota-armed marker is not set")
    source = source_now()
    speed: Any = None
    if source is not None:
        try:
            speed = source.read([SPEED_LEAF]).get(SPEED_LEAF)
        except Exception as exc:  # noqa: BLE001 -- a speed that cannot be read is not parked, logged by its kind
            log("speed-error", error=type(exc).__name__)
    parked = isinstance(speed, (int, float)) and not isinstance(speed, bool) and speed == 0
    log("parked", parked=parked)
    if not parked:
        raise Refused("may-run", "the vehicle is not parked")


# --- the Pi 5's push binary and its hand-over ------------------------------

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
              grace: float = PI5_PUSH_GRACE_S) -> Tuple[str, int, str]:
    """/proc/self/fd/<fd> run with `args`, no shell, the fixed environment, every other descriptor closed, `cwd`, a session
    and process group of its own, the frame on stdin then EOF (a push that stops reading early is read by its exit, not as
    a broken pipe), stderr to a file in memory. ("exit", status), ("signal", number) or ("timeout", 0), each with
    pi5_said's line: at `bound` the group gets SIGTERM and `grace` to end. Whatever the end, nothing of the push's session
    outlives this call (_kill_session)."""
    err = os.memfd_create("pi5-stderr")
    try:
        p = subprocess.Popen(["/proc/self/fd/%d" % fd] + list(args), stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                             stderr=err, env=dict(PI5_ENV), cwd=cwd, close_fds=True, pass_fds=(fd,),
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
        except ValueError:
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
                 ip: str = "ip", sys_net: Any = "/sys/class/net", pi5_bound: Optional[float] = None) -> None:
        self.manifest = manifest
        self.wait_databroker, self.valid_until, self.chown = wait_databroker, valid_until, chown   # reconcile's
        self._retry = False                                  # run's: the last reconcile touched nothing
        self.ota: Optional[Dict[str, Any]] = manifest.get("ota")
        self.pi5: Optional[Dict[str, Any]] = manifest.get("pi5")
        self.proc, self.ip, self.sys_net, self.kuksa = proc, ip, sys_net, kuksa   # the push's inputs
        self.pi5_bound = PI5_PUSH_BOUND_S if pi5_bound is None else pi5_bound     # the spawned push's bound
        self._verified: Optional[Dict[str, Any]] = None     # this record's statement as ota-lite verified it
        self._switched: Optional[str] = None                 # the image this record switched to
        self.armed_marker, self.measurement_marker, self.l4t_file = Path(armed_marker), Path(measurement_marker), Path(l4t_file)
        self.vss_gen = None if vss_gen is None else Path(vss_gen)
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
        self.source_factory = source_factory if source_factory is not None else (lambda: kuksa_source(kuksa))
        self.clock, self.wall, self.sleep, self.hook = clock, wall, sleep, hook
        self._source: Any = None
        self._admitting: Optional[str] = None
        self.state = self._load_state()
        self.release = self._load_release()

    # -- the state, the mark, the log --

    def _load_state(self) -> Dict[str, Any]:
        p = self.state_dir / STATE_FILE
        if not p.exists():
            return _new_state()
        st = json.loads(p.read_text(encoding="utf-8"))
        ok = (isinstance(st, dict) and set(st) == set(_new_state()) and st["version"] == 1 and _image_rec_ok(st["current"])
              and _image_rec_ok(st["previous"]) and (st["scenario"] is None or scenario_ok(st["scenario"]))
              and isinstance(st["starts"], list) and all(isinstance(t, (int, float)) and not isinstance(t, bool) for t in st["starts"]))
        if not ok:
            raise ValueError("the state file %s is not the updater's" % p)
        return st

    def _save_state(self) -> None:
        data = json.dumps(self.state, sort_keys=True, separators=(",", ":")).encode("utf-8")
        _atomic_write(self.state_dir, STATE_FILE, "." + STATE_FILE + ".tmp", data, 0o600)

    def _load_release(self) -> Dict[str, Any]:
        p = self.state_dir / RELEASE_FILE
        if not p.exists():
            return _new_release()
        r = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(r, dict) and r.get("version") == 2 and "spent" not in r:     # a version 2 file: spent = installed
            r = dict(r, version=3, spent={k: r[k].get("sequence") if isinstance(r.get(k), dict) else None for k in KINDS})
        if not _release_ok(r):
            raise ValueError("the release state file %s is not ota-lite's" % p)
        return r

    def _save_release(self) -> None:
        keep = {rec["image_id"] for rec in (self.state["current"], self.state["previous"]) if rec is not None}
        keep |= {self.release[k]["image_id"] for k in KINDS if self.release[k]["image_id"] is not None}  # a record naming it needs no lookup
        self.release["admitted"] = {k: v for k, v in self.release["admitted"].items() if k in keep or k == self._admitting}
        data = json.dumps(self.release, sort_keys=True, separators=(",", ":")).encode("utf-8")
        _atomic_write(self.state_dir, RELEASE_FILE, "." + RELEASE_FILE + ".tmp", data, 0o600)

    def _read_journal(self) -> Optional[Dict[str, Any]]:
        p = self.state_dir / JOURNAL_FILE
        if not p.exists():
            return None
        j = json.loads(p.read_text(encoding="utf-8"))
        keys = {"version", "state", "current", "rollback"}
        if not (isinstance(j, dict) and set(j) - {"status_pending"} == keys and j["version"] == 1
                and j["state"] in JOURNAL_STATES and _image_rec_ok(j["current"]) and _image_rec_ok(j["rollback"])
                and j.get("status_pending", "applied") in ("applied", "rolled-back")
                and ("status_pending" not in j or j["state"] == "settled")):
            raise ValueError("the journal %s is not ota-lite's" % p)
        return j

    def _write_journal(self, state: str, current: Optional[Dict[str, Any]], rollback: Optional[Dict[str, Any]],
                       pending: Optional[str] = None) -> None:
        """The journal, written through a temporary file that is synced, renamed, and the directory synced: it holds
        across a power cut from the moment this returns. `pending` is a cut switch's status not yet written."""
        j: Dict[str, Any] = {"version": 1, "state": state, "current": current, "rollback": rollback}
        if pending is not None:
            j["status_pending"] = pending
        data = json.dumps(j, sort_keys=True, separators=(",", ":")).encode("utf-8")
        _atomic_write(self.state_dir, JOURNAL_FILE, "." + JOURNAL_FILE + ".tmp", data, 0o600)
        _sync_dir(self.state_dir)

    def _settle(self) -> None:
        self._write_journal("settled", self.state["current"], self.state["previous"])

    def _read_mark(self) -> Optional[str]:
        try:
            return (self.state_dir / MARK_FILE).read_text(encoding="utf-8")
        except FileNotFoundError:
            return None

    def _write_mark(self, mark: str) -> None:
        _atomic_write(self.state_dir, MARK_FILE, "." + MARK_FILE + ".tmp", mark.encode("utf-8"), 0o600)

    def log(self, event: str, **fields: Any) -> None:
        """One line appended to the log, opened without following a link and without blocking (OSError when the path
        is a link or anything but a regular file: the caller owns the state directory, root writes into it)."""
        rec: Dict[str, Any] = {"t_wall": round(self.wall(), 3), "event": event}
        rec.update(fields)
        data = (json.dumps(rec, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
        flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        fd = os.open(str(self.state_dir / LOG_FILE), flags, 0o600)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise OSError("the log %s is not a regular file" % LOG_FILE)
            _write_all(fd, data)
        finally:
            os.close(fd)

    # -- one record --

    def poll_once(self) -> Optional[str]:
        """Read the spool once; process the record when it is not the last one processed. The result written to the
        status, or None when nothing was processed."""
        data: Optional[bytes] = None
        unreadable: Optional[SpoolRefused] = None
        try:
            data = read_spool(self.spool_dir)
        except SpoolRefused as exc:
            unreadable = exc
        if data is not None:
            mark = "sha256:" + hashlib.sha256(data).hexdigest()
        elif unreadable is not None:
            mark = "unreadable: " + unreadable.reason
        else:
            return None
        if mark == self._read_mark():
            return None
        self._write_mark(mark)
        self.log("record", mark=mark)
        self._verified = self._switched = None
        try:
            if unreadable is not None:
                raise unreadable
            assert data is not None
            rec = parse_spool(data)
            self.log("request", image_id=rec["image_id"], scenario=rec["scenario"])
            result = self._decide_and_act(rec)
        except Refused as exc:
            self.log("refused", step=exc.step, reason=exc.reason)
            result = "refused"
        if self._write_status(result) and result == "applied":
            try:
                self._after_record()
            except Exception as exc:  # noqa: BLE001 -- the push's one boundary: its kind only, polling goes on
                self.log("pi5-error", error=type(exc).__name__)
        return result

    def _write_status(self, result: str) -> bool:
        image = self._running_image()
        try:
            write_status(self.status_dir, image, self.state["scenario"], result)
        except OSError as exc:
            self.log("status-error", error=exc.strerror or type(exc).__name__)
            return False
        self.log("status", image_id=image, scenario=self.state["scenario"], result=result)
        return True

    # -- the Pi 5's push --

    def _after_record(self) -> None:
        """The hook's remaining conditions, after an applied record whose status was written: the push when they hold."""
        v = self._verified
        if v is None or self._switched != v["image_id"]:
            return
        st = v["statement"]
        if v["kind"] != "test" or not st["companions"]:
            return
        if v["installed_before"] is not None and st["sequence"] <= v["installed_before"]:
            return
        if self.pi5 is None:
            self.log("pi5-skip", image_id=st["image_id"], reason="the manifest has no pi5 section")
            return
        self._push_pi5(v)

    def _push_pi5(self, v: Dict[str, Any]) -> None:
        """The hand-over: two or more companions are refused here, under the
        push's lock; one companion spawns the pinned push binary from its descriptor with the statement's bytes
        ota-lite verified on its stdin; its exit is mapped (pi5_outcome). The lock and the earlier status are the binary's."""
        st = v["statement"]
        companions = st["companions"]
        payload = companions[0] if len(companions) == 1 else None
        if payload is None:
            try:
                fd = pi5_lock(self.state_dir)
            except Refused as exc:
                self.log("pi5", image_id=st["image_id"], payload=payload, result="refused", step=exc.step, reason=exc.reason)
                return
            try:
                pi5_refuse(self.state_dir, self.wall, st["image_id"], "more than one companion: one payload per push")
            finally:
                os.close(fd)
            self.log("pi5", image_id=st["image_id"], payload=payload, result="refused")
            return
        assert self.pi5 is not None and self.ota is not None
        try:
            fd = pi5_binary(expand(self.pi5["push"], self.home), self.pi5["push_sha256"], self.home)
        except Refused as exc:
            self.log("pi5", image_id=st["image_id"], payload=payload, result="refused", step=exc.step, reason=exc.reason)
            return
        try:
            try:
                args = self._pi5_args(payload)
            except Refused as exc:
                self.log("pi5", image_id=st["image_id"], payload=payload, result="refused", step=exc.step, reason=exc.reason)
                return
            how, code, said = pi5_spawn(fd, args, pi5_frame(v["data"], v["sig"]), str(Path(self.state_dir).resolve()),
                                        self.pi5_bound)
        finally:
            os.close(fd)
        fields = pi5_outcome(how, code, said, self.state_dir, st["image_id"])
        if "error" in fields:
            self.log("pi5-error", image_id=st["image_id"], payload=payload, **fields)
        else:
            self.log("pi5", image_id=st["image_id"], payload=payload, **fields)

    def _pi5_args(self, payload: str) -> List[str]:
        """push-verified's command line: absolute paths only, no serial and no address; adb, docker and ip
        resolved here (refused at pi5-binary when one is not found), the adb image's pin read here (none named when it is
        unset: the push then refuses at `device`, as the Python push does)."""
        assert self.pi5 is not None and self.ota is not None
        prefix = list(self.docker.prefix)
        tools = [shutil.which(prefix[0]) if prefix else None, shutil.which(self.ip), shutil.which(expand(self.pi5["adb"], self.home))]
        if any(t is None or not os.path.isabs(t) for t in tools):
            raise Refused("pi5-binary", "the push's docker, ip or adb is not found as a program")
        docker, ip, adb = (str(t) for t in tools)
        key = self.ota["test_key"]
        args = ["push-verified", "--payload", os.path.abspath(os.path.join(expand(self.pi5["payloads"], self.home),
                                                                           payload.split(":", 1)[1])),
                "--state", os.path.abspath(str(self.state_dir)),
                "--serial-file", os.path.abspath(expand(self.pi5["serial_file"], self.home)), "--adb", adb, "--docker", docker]
        for w in prefix[1:]:
            args += ["--docker-word", w]
        args += ["--ip", ip, "--sys-net", os.path.abspath(str(self.sys_net)), "--proc", os.path.abspath(str(self.proc)),
                 "--test-key", os.path.abspath(expand(key["pub"], self.home)), "--test-key-pin", key["pin"].split(":", 1)[1],
                 "--armed", os.path.abspath(str(self.armed_marker)),
                 "--measurement", os.path.abspath(str(self.measurement_marker)), "--kuksa", self.kuksa,
                 "--home", self.home, "--repo", str(ota_manifest.REPO)]
        adb_image_id = pi5_adb_image()
        return args if adb_image_id is None else args + ["--adb-image", adb_image_id]

    def _decide_and_act(self, rec: Dict[str, Optional[str]]) -> str:
        img, scn = rec["image_id"], rec["scenario"]
        entry: Optional[Dict[str, Any]] = None
        if img is not None:
            entry = ota_manifest.container_entry(self.manifest, img)
            if entry is None and self.ota is not None:
                entry = self._installed_entry(img) or self._admit_by_statement(img)
            if entry is None:
                raise Refused("4", "the image ID is no container entry of the manifest")
            if entry["class"] != "app":
                raise Refused("5", "the image ID's entry is of class %s, not app: the updater never starts it" % entry["class"])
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
                self._gate_armed_and_parked()
                if lock_fd is None:
                    try:
                        lock_fd = take_lock(self.lock)
                    except Refused as exc:
                        raise Refused("may-run", exc.reason) from None
                if os.path.lexists(str(self.measurement_marker)):
                    raise Refused("may-run", "a measurement session is marked")
            if switch:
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
                    self.release["admitted"][entry["image_id"]]["ref"] = entry["pull"]["ref"]
                    self._save_release()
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

    def _running_image(self) -> Optional[str]:
        """Docker's truth: the config digest the running sdv-ota-app was started as, read from its own sdv.ota.image
        label; None when none runs or its label is not a config digest. The state is never asked."""
        if self.docker.status(APP_CONTAINER) != "running":
            return None
        label = self.docker.image_label(APP_CONTAINER)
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
            return e if e["class"] == "app" else None
        a = self.release["admitted"].get(image_id) if self.ota is not None else None
        if a is None:
            return None
        return {"name": a["name"], "class": "app", "form": "container", "image_id": image_id, "app_version": a["app_version"],
                "allowed_scenarios": list(a["allowed_scenarios"]),
                "pull": {"via": "ecr", "ref": a["ref"], "manifest_digest": ota_docker.digest_of(a["ref"])}}

    # -- the release checks --

    def _now(self) -> datetime.datetime:
        return datetime.datetime.fromtimestamp(self.wall(), tz=datetime.timezone.utc)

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
        if sequence <= self._spent_of(kind):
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

    def _fetch_statement(self, img: str) -> Tuple[bytes, bytes, Optional[Tuple[str, int]]]:
        """The statement's bytes and signature for this image from the `ota` section's source, and with the ecr source
        the (kind, sequence) its tag names; or Refused at `statement`. The ecr source's reference names the registry, so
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
                raise Refused("statement", str(exc)) from None
        kind = self._lookup_kind()
        expect = (kind, self._spent_of(kind) + 1)
        tag = lookup_tag(*expect)
        try:
            ref = self._runnable("%s/%s:%s" % (REGISTRY_PLACEHOLDER, RELEASES_REPO, tag))
        except ValueError as exc:
            raise Refused("statement", str(exc)) from None
        r = self.docker.pull(ref, self.docker_config)
        self.log("statement-pull", image_id=img, tag=tag, exit=r.rc)
        if r.rc != 0:
            raise Refused("statement", "no statement under the next sequence's tag could be pulled (docker pull: exit %d)" % r.rc)
        try:
            return statement_from_blobs(self.docker.save_blobs(ref)) + (expect,)
        except (ValueError, ota_docker.DockerError) as exc:
            raise Refused("statement", str(exc)) from None

    def _admit_by_statement(self, img: str) -> Dict[str, Any]:
        """The statement, compat and anti-rollback checks for an image the manifest lacks: the entry its verified
        statement admits, or Refused at `statement`, `compat` or `anti-rollback`, before any pull of the app."""
        assert self.ota is not None
        data, sig, expect = self._fetch_statement(img)
        problem = release.openssl_problem(self.openssl)
        if problem is not None:
            raise Refused("statement", problem)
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
            if exc.problems != [LAPSED]:
                raise Refused("statement", str(exc)) from None
            lapsed = str(exc)                           # release.verify checks not_after last: all before it passed
            st = release.parse(data, "statement")
        problem = self._statement_misfit(st, kind, expect, img)
        if problem is not None:
            raise Refused("statement", lapsed or problem)
        if lapsed is not None:
            self._spend(kind, st["sequence"])           # only not_after failed: spent, never applied
            raise Refused("statement", lapsed)
        self.log("statement", image_id=img, ok=True, sequence=st["sequence"], test=claims_test)
        try:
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
            return "the statement names another image than the record"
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
        try:
            l4t = l4t_release(self.l4t_file)
        except ValueError as exc:
            raise Refused("compat", "the L4T release cannot be read: %s" % exc) from None
        if compat["l4t"] != l4t:
            raise Refused("compat", "the statement's compat.l4t is %s, this host's L4T is %s" % (compat["l4t"], l4t))
        if self.vss_gen is None:
            raise Refused("compat", "no --vss-gen: the stack's VSS generation cannot be compared")
        try:
            gen = ota_docker.sha256_file(self.vss_gen)
        except OSError as exc:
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

    def _raise_installed(self, image_id: str) -> None:
        """The installed sequence of a statement-admitted image's kind raised to its sequence once it passed its check (at a
        switch, or when reconcile started it after a cut); never lowered, and a manifest image moves none."""
        a = self.release["admitted"].get(image_id) if self.ota is not None else None
        if a is None or ota_manifest.container_entry(self.manifest, image_id) is not None:
            return
        mine = self.release[a["kind"]]
        if mine["sequence"] is not None and a["sequence"] <= mine["sequence"]:
            return
        self.release[a["kind"]] = {"sequence": a["sequence"], "image_id": image_id}
        self.release["spent"][a["kind"]] = max(self._spent_of(a["kind"]), a["sequence"])     # installed is spent
        self._save_release()
        self.log("installed", image_id=image_id, sequence=a["sequence"], kind=a["kind"], spent=self.release["spent"][a["kind"]])

    def _gate_armed_and_parked(self) -> None:
        gate_armed_and_parked(self.armed_marker, self._source_now, self.log)

    def _recent_starts(self) -> List[float]:
        now = self.wall()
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
        self._write_journal("switching", new, target)
        if not self._stop_old():
            self._settle()
            raise Refused("stop", "the old container is still there after docker stop and docker rm: nothing is started")
        self.state["previous"] = target
        self._save_state()
        if "sequence" in entry:
            self._spend(entry["kind"], entry["sequence"])   # its image starts: spent whether it passes or rolls back
        if self._start_and_check(entry, ref):
            self.state["current"] = new
            self._save_state()
            self._raise_installed(entry["image_id"])       # before the settle: a cut between leaves the journal to reconcile
            self._settle()
            return "applied"
        removed = self._stop_old()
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
                if not self.docker.has_image(runnable):
                    why, runnable = "the previous image is no longer in the store: a docker run would pull it", None
        if runnable is None or target is None or target_entry is None:
            self.log("rollback", to=None, reason=why)
        else:
            self.log("rollback", to=target["image_id"])
            if self._start_and_check(target_entry, runnable):
                self.state["current"] = target
            else:
                self._stop_old()
        self._save_state()
        self._settle()
        return "rolled-back"

    def _stop_old(self) -> bool:
        """Stop and remove sdv-ota-app when there is one; True when none is left, as Docker reads it back."""
        if self.docker.status(APP_CONTAINER) is None:
            return True
        s = self.docker.stop(APP_CONTAINER)
        r = self.docker.remove(APP_CONTAINER)
        gone = self.docker.status(APP_CONTAINER) is None
        self.log("stop", container=APP_CONTAINER, stop_exit=s.rc, rm_exit=r.rc, gone=gone)
        return gone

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
        argv = app_run_argv(entry["name"], entry["image_id"], ref, self.cpuset)
        r = self.docker.run(argv)
        fields: Dict[str, Any] = {"image_id": entry["image_id"], "name": entry["name"], "app_version": entry["app_version"], "exit": r.rc}
        if r.rc != 0 and "/" not in ref:
            fields["err"] = r.err.strip()[-300:]
        self.log("start", **fields)
        if r.rc != 0:
            return False
        if self.after_start:
            rc = self.hook(list(self.after_start) + [APP_CONTAINER])
            self.log("after-start", exit=rc)
            if rc != 0:
                return False
        source = self._source_now()
        if source is None:
            self.log("check", image_id=entry["image_id"], ok=False, reason="no AppState source", beats=0)
            return False
        ok, reason, beats = ota_health.check(source, entry["name"], entry["app_version"], entry["image_id"],
                                             lambda: self.docker.status(APP_CONTAINER), self.clock, self.sleep)
        self.log("check", image_id=entry["image_id"], ok=ok, reason=reason, beats=beats)
        return ok

    # -- power loss --

    def reconcile(self) -> str:
        """The journal brought back in line with Docker after a start (the module docstring, THE JOURNAL AND RECONCILE).
        The outcome: no-journal, running, measurement (an `ota` manifest's measurement marker: nothing touched, the
        journal kept), started, stuck (an sdv-ota-app that cannot be removed), bounds, failed (every check failed: the
        journal is kept for the next start), none (nothing could be started: settled with none), and three that touch
        nothing and keep the journal: expired (past --valid-until, read before the probe and again before any
        container is removed), busy (another reconcile holds the lock) and deferred (the databroker did not answer
        within --wait-databroker)."""
        if self._expired("start"):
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
            return self._reconcile()
        finally:
            os.close(fd)

    def _expired(self, when: str) -> bool:
        """Past --valid-until, one log line; never without a bound."""
        if self.valid_until is None or self.wall() <= self.valid_until:
            return False
        self.log("reconcile", outcome="expired", at=when)
        return True

    def _wait_databroker(self, name: str) -> Tuple[bool, int]:
        """(answered, probes). A probe is one read of the leaves the health check reads, through the check's own
        source; a read that raises (kuksa-client raises when no databroker answers within its deadline) or no source at
        all is no answer, a read that returns (values or None) is one. One probe, then one every PROBE_EVERY_S until
        --wait-databroker seconds have passed (0: the one probe). A source whose read raised is closed and dropped, so the
        next probe opens a fresh one instead of a failed channel waiting out its own reconnect back-off."""
        _branch, fields = ota_health.leaf_fields(name)
        paths = sorted(fields)
        t0 = self.clock()
        probes = 0
        while True:
            probes += 1
            source = self._source_now()
            if source is not None:
                try:
                    source.read(paths)
                except Exception:  # noqa: BLE001 -- no answer within the source's deadline: not up yet
                    self._drop_source()
                else:
                    self.log("databroker", answered=True, probes=probes)
                    return True, probes
            if self.clock() - t0 >= self.wait_databroker:
                return False, probes
            self.sleep(PROBE_EVERY_S)

    def _drop_source(self) -> None:
        """The source closed (when it has a close) and forgotten: the next _source_now() makes a new one."""
        source, self._source = self._source, None
        close = getattr(source, "close", None)
        if close is not None:
            try:
                close()
            except Exception:  # noqa: BLE001 -- a channel that never connected may refuse to close: dropped anyway
                pass

    def _why_skip(self, rec: Dict[str, Any]) -> Tuple[str, Optional[Dict[str, Any]], str]:
        """(why reconcile skips the journal record, its manifest entry, its runnable reference): why is "" when it can be
        started. A record is skipped when it is no longer an app-class entry, or its image is not in the store (a read:
        reconcile never pulls)."""
        entry = self._app_entry(rec["image_id"])
        if entry is None:
            return "no longer an app-class entry", None, ""
        try:
            runnable = self._runnable(rec["ref"])
        except ValueError as exc:
            return str(exc), entry, ""
        if not self.docker.has_image(runnable):
            return "not in the store: reconcile never pulls", entry, runnable
        return "", entry, runnable

    def _probe_name(self, candidates: List[Dict[str, Any]]) -> str:
        """The app whose leaves the probe reads: the entry of the first candidate reconcile would start, as its check
        reads them; the first candidate's name when none can be started."""
        for rec in candidates:
            why, entry, _runnable = self._why_skip(rec)
            if not why and entry is not None:
                return str(entry["name"])
        return str(candidates[0]["name"])

    def _reconcile(self) -> str:
        j = self._read_journal()
        if j is None:
            self.log("reconcile", outcome="no-journal")
            return "no-journal"
        current = j["current"]
        pending: Optional[str] = j.get("status_pending")
        if j["state"] == "settled" and current is not None and self._running_image() == current["image_id"]:
            if pending is not None:
                self._status_after(pending, current, j["rollback"])     # the write touches no container
            self.log("reconcile", outcome="running", image_id=current["image_id"])
            return "running"
        if self.ota is not None and os.path.lexists(str(self.measurement_marker)):
            self.log("reconcile", outcome="measurement")
            return "measurement"
        switching = j["state"] == "switching"
        candidates: List[Dict[str, Any]] = []
        for rec in (current, j["rollback"]):
            if rec is not None and all(rec["image_id"] != c["image_id"] for c in candidates):
                candidates.append(rec)
        if candidates:
            answered, probes = self._wait_databroker(self._probe_name(candidates))
            if not answered:
                self.log("reconcile", outcome="deferred", probes=probes)
                return "deferred"
        if self._expired("wait"):
            return "expired"
        if not self._stop_old():
            self.log("reconcile", outcome="stuck")
            return "stuck"
        tried = False
        for i, rec in enumerate(candidates):
            why, entry, runnable = self._why_skip(rec)
            if why:
                self.log("reconcile-skip", image_id=rec["image_id"], reason=why)
                continue
            if len(self._recent_starts()) + 1 > STARTS_PER_HOUR:
                self.log("reconcile", outcome="bounds")
                return "bounds"
            tried = True
            assert entry is not None
            a = self.release["admitted"].get(rec["image_id"]) if self.ota is not None else None
            self._admitting = rec["image_id"]              # its admitted entry outlives the spend's save until it is raised
            try:
                if a is not None and ota_manifest.container_entry(self.manifest, rec["image_id"]) is None:
                    self._spend(a["kind"], a["sequence"])  # its image starts after a cut: spent (never lowered)
                if self._start_and_check(entry, runnable):
                    nxt = candidates[i + 1] if i + 1 < len(candidates) else None
                    self.state["current"], self.state["previous"] = rec, nxt   # the state as the journal is settled
                    self._save_state()
                    self._raise_installed(rec["image_id"])
                    cut = ("applied" if rec is current else "rolled-back") if switching else pending
                    self._write_journal("settled", rec, nxt, pending=cut)
                    self.log("reconcile", outcome="started", image_id=rec["image_id"])
                    self._status_after(cut, rec, nxt)
                    return "started"
            finally:
                self._admitting = None
            self._stop_old()
        if tried:
            self.log("reconcile", outcome="failed")
            if switching:
                self._write_cut_status("rolled-back")      # the journal stays switching: no pending needed
            else:
                self._refresh_status()
            return "failed"
        self.state["current"] = self.state["previous"] = None
        self._save_state()
        cut = "rolled-back" if switching else pending
        self._write_journal("settled", None, None, pending=cut)
        self.log("reconcile", outcome="none")
        self._status_after(cut, None, None)
        return "none"

    def _make_status_dir(self) -> bool:
        """The status directory made as `unit start` makes it (root, 0755, its parents as needed) when it is absent;
        False, with one `status-error` line, when it cannot be. It never raises."""
        d = self.status_dir
        if d.is_dir():
            return True
        try:
            os.makedirs(str(d.parent), mode=0o755, exist_ok=True)
            os.mkdir(str(d), 0o755)
            os.chmod(str(d), 0o755)
            self.chown(str(d), 0, 0)
        except OSError as exc:
            self.log("status-error", error=exc.strerror or type(exc).__name__)
            return False
        return True

    def _write_cut_status(self, result: str) -> bool:
        """A cut switch's status, written even where none exists (/run empties at a reboot): True when it was."""
        return self._make_status_dir() and self._write_status(result)

    def _status_after(self, cut: Optional[str], current: Optional[Dict[str, Any]], rollback: Optional[Dict[str, Any]]) -> None:
        """The status after reconcile settled the journal, with Docker's image (read now). A cut switch's record was
        processed and never got its status, so it gets `cut` now (applied when the journal's new image started and
        passed, else rolled-back); the journal holds it as status_pending until it is written, then is settled without
        it. After a plain reboot (`cut` None) an existing status keeps its result and none is written where none
        exists: no record was processed."""
        if cut is None:
            self._refresh_status()
            return
        if self._write_cut_status(cut):
            self._write_journal("settled", current, rollback)

    def _refresh_status(self) -> None:
        try:
            old = json.loads((self.status_dir / STATUS_FILE).read_bytes())
        except (OSError, ValueError):
            return
        kept = old.get("result") if isinstance(old, dict) else None
        if kept not in RESULTS:
            return
        self._write_status(kept)

    # -- run --

    def run_start(self) -> str:
        """`run`'s start: one reconcile (run takes no --wait-databroker: one probe). Deferred or busy, it touched nothing,
        and run_poll() reconciles again at each poll, processing no spool record, until a reconcile ends otherwise."""
        outcome = self.reconcile()
        self._retry = outcome in RECONCILE_RETRY
        return outcome

    def run_poll(self) -> Optional[str]:
        """One poll of `run`: a reconcile while the last one touched nothing (no spool read at that poll), else
        poll_once(). After any other outcome (started, failed, none, ...) it never reconciles again."""
        if self._retry:
            self._retry = self.reconcile() in RECONCILE_RETRY
            return None
        return self.poll_once()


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
    p.add_argument("--cpuset", default=None, help="the app container's CPU list; required on the orin")
    p.add_argument("--after-start", default=None, help="a command run after each start, the container's name appended")
    p.add_argument("--home", default=os.path.expanduser("~"), help="where a manifest path's '~/' points")
    p.add_argument("--docker", default="docker", help="the Docker command, shlex-split")
    p.add_argument("--kuksa", default=KUKSA_ADDRESS, help="the databroker the health check reads")
    p.add_argument("--armed-marker", default=OTA_ARMED_MARKER, help="the owner's ota-armed marker (an `ota` manifest's gate)")
    p.add_argument("--measurement-marker", default=MEASUREMENT_MARKER, help="present while a measurement session runs")
    p.add_argument("--l4t-file", default=L4T_RELEASE_FILE, help="the L4T release file a statement's compat.l4t is held to")
    p.add_argument("--vss-gen", default=None, help="the stack's VSS generation manifest, whose sha256 a statement names")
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
    t = sub.add_parser("teardown", help="stop and remove every container labelled sdv.ota.app")
    t.add_argument("--docker", default="docker")
    rp = sub.add_parser("reprocess", help="forget the last processed record, so the spool's record is processed again")
    rp.add_argument("--state", required=True)
    u = sub.add_parser("unit", help="the transient systemd unit ota-lite")
    us = u.add_subparsers(dest="unit_cmd", required=True)
    s = us.add_parser("start")
    _run_args(s)
    s.add_argument("--cpus", default=None, help="the unit's AllowedCPUs; required on the orin")
    s.add_argument("--python", default=sys.executable, help="the Python the unit runs (the venv with kuksa-client)")
    us.add_parser("stop")
    us.add_parser("status")
    return p


class Usage(Exception):
    pass


def _prepare(a: argparse.Namespace, launcher: bool = False) -> Tuple[Dict[str, Any], Optional[str], Optional[List[str]]]:
    """run's, reconcile's and unit start's checks, before anything starts: (the manifest, the cpuset, the after-start
    argv). With an ecr entry or an `ota` section (a statement-admitted image is always pulled from the registry), `run`
    reads the registry file (registry_host); the launcher, which runs as the login, never opens that root-only file and
    checks only what its path shows (registry_file_problems)."""
    problems = state_dir_problems(a.state)
    if problems:
        raise Usage("; ".join(problems))
    try:
        m = ota_manifest.load(a.manifest, a.host_role, a.arch)
    except ota_manifest.ManifestRefused as exc:
        raise Usage("the manifest is refused: %s" % exc) from None
    try:
        cpuset = cpu_list(a.cpuset, a.host_role, "--cpuset")
    except ValueError as exc:
        raise Usage(str(exc)) from None
    after: Optional[List[str]] = None
    if a.after_start is not None:
        try:
            after = shlex.split(a.after_start)
        except ValueError as exc:
            raise Usage("--after-start cannot be split by shlex (%s)" % exc) from None
        if not after:
            raise Usage("--after-start is empty")
    if m.get("ota") is not None or any(c.get("pull", {}).get("via") == "ecr" for c in m["components"] if c["class"] == "app"):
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
    state = _unit_state(runner)
    if state in ACTIVE_STATES:
        raise Usage("a unit %s is %s: stop it first (unit stop)" % (UNIT, state))
    if os.path.lexists(RECONCILE_UNIT_FILE):        # installed: one reconcile at a time, refused plainly here
        state = _unit_state(runner, RECONCILE_UNIT)
        if state in ACTIVE_STATES:
            raise Usage("the boot unit %s is %s: it reconciles (and may wait for the databroker); wait for it to end, or "
                        "remove it (install-reconcile.sh remove)" % (RECONCILE_UNIT, state))
    ab = os.path.abspath
    owner = (str(os.getuid()), str(os.getgid()))
    for path, mode, (uid, gid) in ((a.spool_dir, "0755", owner), (a.status_dir, "0755", ("root", "root")),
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
    if a.vss_gen is not None:
        run += ["--vss-gen", ab(a.vss_gen)]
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
    cmd = (["sudo", "-n", "systemd-run", "--unit=" + UNIT, "--property=Type=exec", "--property=NoNewPrivileges=yes"]
           + (["--property=AllowedCPUs=" + cpus] if cpus is not None else [])
           + ["--collect", a.python, "-B", str(Path(__file__).resolve())] + run)
    r = runner(cmd)
    if r.returncode != 0:
        print("ota-lite: unit start: systemd-run failed (exit %d)" % r.returncode, file=sys.stderr)
        return 1
    state = _unit_state(runner)
    print("ota-lite: unit %s is %s" % (UNIT, state))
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
            names = d.labelled(APP_LABEL)
            for n in names:
                d.stop(n)
                d.remove(n)
            left = d.labelled(APP_LABEL)
            print("ota-lite teardown: %d container(s) labelled %s removed, %d left" % (len(set(names) - set(left)), APP_LABEL, len(left)))
            return 0 if not left else 1
        if a.cmd == "unit":
            if a.unit_cmd == "start":
                return _unit_start(a, run_cmd)
            if a.unit_cmd == "stop":
                r = run_cmd(["sudo", "-n", "systemctl", "stop", UNIT])
                state = _unit_state(run_cmd)
                print("ota-lite: unit %s is %s" % (UNIT, state))
                if r.returncode != 0 or state != "inactive":
                    return 1
                return 0
            state = _unit_state(run_cmd)
            print("ota-lite: unit %s is %s" % (UNIT, state))
            return 0 if state == "active" else 1
        # run and reconcile
        m, cpuset, after = _prepare(a)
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
                    ip=a.ip, sys_net=a.sys_net, wait_databroker=wait, valid_until=until)
        u.log("updater-start", host_role=a.host_role, arch=a.arch, components=len(m["components"]), cpuset=cpuset,
              after_start=after is not None, manifest_sha256=ota_docker.sha256_file(Path(a.manifest).expanduser()),
              cmd=a.cmd, release_checks=m.get("ota") is not None)
        if a.cmd == "reconcile":
            outcome = u.reconcile()
            print("ota-lite reconcile: %s" % outcome)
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


if __name__ == "__main__":
    sys.exit(main())
