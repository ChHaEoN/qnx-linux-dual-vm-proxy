#!/usr/bin/env python3
"""guest_push.py -- push the Linux guest's updater and one app image to it, from the build PC, over SSH (sdv/ota/guest).

The Raspberry Pi 4's Linux guest runs ota-lite (the unit sdv-ota.service) and a databroker (sdv-databroker.service) from
/data/sdv, the guest's one writable disk. The guest has no registry and no uplink: the build PC makes the app image
(`docker build`, `docker save`), and this tool puts it there and asks the updater to switch to it. `ssh` and `scp` do the
transfer; only their order and the two small JSON files are this tool's.

    guest_push.py install --guest ADDR [--release-key KEY.pub.pem | --test-key KEY.pub.pem | --bench]
                          [--databroker-image REF [--databroker-tar FILE]]
                          [--hold BIN --hold-key FILE --hold-vehicle ADDR:PORT] [connection options]
    guest_push.py push    --guest ADDR --tar FILE --version X.Y.Z
                          (--statement FILE --signature FILE --public-key KEY.pub.pem [--bench [--held]] | --unsigned --bench)
                          [--no-request] [connection options]
    guest_push.py request --guest ADDR --image-id sha256:<64 hex> [--bench [--held]] [connection options]
    guest_push.py status  --guest ADDR [connection options]

  connection options: --user NAME (default root), --identity FILE, --known-hosts FILE, --port N. ADDR is an IPv4 literal;
  no name is resolved. Host keys are accepted on first use (accept-new): --known-hosts keeps them in a file of your own.

  install  Unpacks one archive into /data/sdv: the updater's files under repo/ (ota-lite's own layout, so its health check
           finds the AppState schema where it expects it), the two scripts the root image's units run (ota/run and
           databroker/run, mode 0755: the units' ConditionPathExists names them), tmpfiles.conf and the signal file
           appstate.vss.json; with --databroker-image writes databroker.env (the image the script runs) and with
           --databroker-tar also loads that tar into the guest's Docker; then restarts sdv-databroker.service and requires it
           active. Run it once, and again when the updater's files change; it never touches the manifest, the images or the
           updater's state.
           --release-key, --test-key or --bench says, at the first install, what the guest takes: it stands in keys/word from then on,
           beside the public key, and the updater refuses every manifest that does not fit it. So no push chooses the key, the first
           one included. A guest that has no word yet is refused without one of the three; a later install leaves it out or gives
           the same; another key means a new data disk. --release-key is taken only when it is the key that release-key.pin names,
           which is unset until the release key is made. --bench: a guest with no key, for a bench; never in a vehicle, and refused beside --hold.
           --hold puts the guest's sdv-hold (sdv/cpp/hold) there with the vehicle's key and the address of its other side; ota/run
           starts it. The key is the vehicle's own: --hold-key names its file, which is made here, mode 0600, when it is not there
           yet, and the same file goes to the Orin. Another vehicle gets another file. The key is never printed.
  push     With a release statement, its signature and the public key (sign_release.py's; host role pi4-linux), all three checked
           here first. The guest's updater then verifies them again itself, from /data/sdv/statements, and switches only to an
           image whose statement verifies. The key is the one the guest was installed with, from the first push on; a push under
           another key is refused, and a guest that was given none takes no push at all.
           --unsigned is the push without a statement. No switch then asks for the vehicle, so it is for a bench only: it takes
           --bench beside it, which writes "bench": true into the manifest, and a guest that was installed with --bench.
           1. reads the guest's manifest (none on a first install), adds this image's entry and checks the result with
              ota_manifest.check for host role pi4-linux, arch arm64;
           2. copies the tar to /data/sdv/images and the manifest to /data/sdv/manifest.json (through a rename), each copy read
              back by sha256sum;
           3. when /run/sdv-time/state reads "orin" (the guest is synchronised to the Orin) leaves the guest's clock alone; in
              every other case, a missing, empty or unreadable file included, sets it forward to this PC's time (never back; it
              prints the guest's time before and after). It says which of the two happened, and saves the clock for the next boot;
           4. restarts sdv-ota.service, which reads the manifest and repairs what a power cut left;
           5. clears the updater's mark of the last record (ota_lite.py reprocess), so the same request sent twice is processed
              twice, writes the request {"image_id": <the image>, "scenario": null} into the spool and waits for the updater's
              log to show this record followed by its status;
           6. prints status.json: image_id, scenario and result.
           --no-request stops after step 4. Exit 0 when the result is applied (and names the requested image), 1 for
           rolled-back or refused, 3 when no answer appeared within REQUEST_WAIT_S, 2 when a step failed: the message names
           it. Before the copy nothing has changed; after it the manifest may already list the new image, and the same push can
           be run again. Nothing removes an old tar or image: the data disk is 6 GiB (see the README).
           --bench with a statement: no vehicle is there to say that it cannot be driven, which a signed switch asks. The push then writes
           `bench` into the manifest's ota.vehicle, without which the updater refuses a stand-in's word. It takes a test
           statement: a manifest with a release key and `bench` is refused, here and by the updater. The next signed push
           without --bench takes it out. For the time of the request the guest has the ota-armed marker and
           sdv/ota/vehicle_standin.py, copied into /run for it (no guest image carries it); all go with the answer, or when
           the stand-in's time is over. Never on a guest in a vehicle.
           --held beside --bench: the word comes from the car's side through sdv-hold, installed before, and no stand-in is copied.
           A guest whose sdv-hold has written no word refuses the request.
  request  Steps 5 and 6 alone, for any image ID: one the manifest lacks is the updater's to refuse.
  status   Prints the guest's status.json.

What a signature is worth here: the guest's updater holds an image to it, and whoever holds the SSH key is root on the guest and
can write its manifest. In every push the manifest names the tar and the image by sha256, and the updater proves the image's
config digest before it touches the running container.

Does not demonstrate: that the guest is reachable, any timing, that a vehicle prevents driving, or a hardware root of trust.
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import io
import ipaddress
import json
import os
import re
import secrets
import shlex
import subprocess
import sys
import tarfile
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, NamedTuple, Optional, Sequence, Tuple

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
sys.path.insert(0, str(HERE.parent))

import ota_docker  # noqa: E402
import ota_manifest  # noqa: E402
import release  # noqa: E402
import sign_release  # noqa: E402

APP = "vehicle-view"
HOST_ROLE = "pi4-linux"
ARCH = "arm64"
ROOT = "/data/sdv"
MANIFEST = ROOT + "/manifest.json"
IMAGES = ROOT + "/images"
SPOOL = "/run/sdv-local/spool/v1/desired.json"
SPOOL_TMP = "/run/sdv-local/spool/v1/.desired.json.tmp"
STATUS = "/run/sdv-local/status/v1/status.json"
OTA_UNIT = "sdv-ota.service"
BROKER_UNIT = "sdv-databroker.service"
OTA_LITE = ROOT + "/repo/sdv/ota/ota_lite.py"
STATE = ROOT + "/state"
LOG = STATE + "/ota-lite.jsonl"
STATEMENTS = ROOT + "/statements"          # ota.statements: {"via": "dir"}
KEYS = ROOT + "/keys"
WORD = KEYS + "/word"                      # what the guest was installed with: a key's kind and pin, or bench (ota_manifest.key_word)
VEHICLE_FILE = "/run/sdv-local/vehicle.json"
ARMED = "/run/sdv-local/ota-armed"         # ota_lite.OTA_ARMED_MARKER
HOLD = "hold"                              # under ROOT: sdv-hold, key, vehicle (ota-run.sh)
STANDIN = "/run/sdv-local/vehicle_standin.py"        # only while --bench plays the vehicle
MODULES = ROOT + "/repo/sdv/ota"
FAKE_HWCLOCK_DEFAULTS = "/etc/default/fake-hwclock"
TIME_STATE = "/run/sdv-time/state"       # the guest time gate's word: "orin" = synchronised to the Orin
SCENARIO = "none"                  # the manifest needs one defined scenario for an app entry; a request never names it
CONNECT_TIMEOUT_S = 10
SSH_TIMEOUT_S = 60.0               # one remote command
COPY_TIMEOUT_S = 900.0             # one scp of an image tar
REQUEST_WAIT_S = 600               # a design bound: a load and its proof, a start (30 s health), a stop (10 s) and a rollback, on slow TCG
RESTART_WAIT_S = 20
MAX_COMPONENTS = 64                # the manifest schema's limit

# What `install` unpacks, from the repo root: (path in the repo, path under /data/sdv). ota_lite imports these (a test reads its
# imports) and ota_health reads the other two by their place under repo/.
OTA_FILES = ("ota_lite.py", "ota_docker.py", "ota_health.py", "ota_kuksa.py", "ota_manifest.py", "ota_update.py", "release.py",
             "manifest.schema.json", "release.schema.json")
EXECUTABLE = frozenset(("ota/run", "databroker/run"))     # the two files the image's units name; every other member is 0644
INSTALL_FILES = tuple(("sdv/ota/" + f, "repo/sdv/ota/" + f) for f in OTA_FILES) + (
    ("sdv/connector/appstate.py", "repo/sdv/connector/appstate.py"),
    ("sdv/apps/hard-brake-hazard/appstate.schema.json", "repo/sdv/apps/hard-brake-hazard/appstate.schema.json"),
    ("sdv/ota/guest/ota-run.sh", "ota/run"),
    ("sdv/ota/guest/databroker-run.sh", "databroker/run"),
    ("sdv/ota/guest/tmpfiles.conf", "tmpfiles.conf"),
    ("sdv/apps/vehicle-view/appstate.vss.json", "signals/appstate.vss.json"),
)

_USER = re.compile(r"[a-z_][a-z0-9_-]{0,31}")
_VERSION = re.compile(r"(0|[1-9][0-9]{0,2})[.](0|[1-9][0-9]{0,2})[.](0|[1-9][0-9]{0,2})")
_IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}")
_REF = re.compile(r"(sha256:[0-9a-f]{64}|[a-z0-9][a-z0-9._/-]{0,127}@sha256:[0-9a-f]{64})")
RESULTS = ("applied", "rolled-back", "refused")


class PushError(Exception):
    """A step that cannot go on; the message holds no key, address or path of the operator's."""


class Result(NamedTuple):
    rc: int
    out: bytes
    err: bytes


Runner = Callable[[List[str], Optional[bytes], float], Result]


def run_process(argv: List[str], data: Optional[bytes], timeout: float) -> Result:
    try:
        p = subprocess.run(argv, input=data, capture_output=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        return Result(124, b"", b"timed out")
    except OSError as exc:
        return Result(127, b"", type(exc).__name__.encode("ascii"))
    return Result(p.returncode, p.stdout, p.stderr)


# --- the connection ----------------------------------------------------------------------------------------------------------

class Remote:
    """One guest: every ssh and scp argument vector is made here, and only `runner` reaches a process."""

    def __init__(self, addr: str, user: str = "root", identity: Optional[str] = None, known_hosts: Optional[str] = None,
                 port: int = 22, runner: Runner = run_process) -> None:
        try:
            ipaddress.IPv4Address(addr)
        except ValueError:
            raise PushError("--guest is not an IPv4 address") from None
        if not _USER.fullmatch(user):
            raise PushError("--user is not a user name")
        if not 1 <= port <= 65535:
            raise PushError("--port is not a port")
        self.addr, self.user, self.identity, self.known_hosts, self.port, self.runner = addr, user, identity, known_hosts, port, runner

    def _opts(self) -> List[str]:
        o = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=%d" % CONNECT_TIMEOUT_S, "-o", "StrictHostKeyChecking=accept-new",
             "-o", "PasswordAuthentication=no"]
        if self.known_hosts:
            o += ["-o", 'UserKnownHostsFile="%s"' % self.known_hosts]
        if self.identity:
            o += ["-i", self.identity, "-o", "IdentitiesOnly=yes"]
        return o

    def ssh_argv(self, command: str) -> List[str]:
        return ["ssh"] + self._opts() + ["-p", str(self.port), "%s@%s" % (self.user, self.addr), command]

    def scp_argv(self, local: str, remote: str) -> List[str]:
        return ["scp", "-q"] + self._opts() + ["-P", str(self.port), local, "%s@%s:%s" % (self.user, self.addr, remote)]

    def ssh(self, command: str, data: Optional[bytes] = None, timeout: float = SSH_TIMEOUT_S) -> Result:
        return self.runner(self.ssh_argv(command), data, timeout)

    def scp(self, local: Path, remote: str, timeout: float = COPY_TIMEOUT_S) -> Result:
        return self.runner(self.scp_argv(str(local), remote), None, timeout)


def need(r: Result, what: str) -> Result:
    if r.rc != 0:
        raise PushError("%s failed (exit %d)" % (what, r.rc))
    return r


# --- the image and the manifest -------------------------------------------------------------------------------------------------

def sha256_of(path: Path) -> str:
    return ota_docker.sha256_file(path)


def _blob(tf: tarfile.TarFile, digest: str) -> bytes:
    name = "blobs/sha256/" + digest.split(":", 1)[1]
    for m in tf:
        if m.name in (name, "./" + name) and m.isreg() and m.size <= ota_docker.BLOB_LIMIT:
            f = tf.extractfile(m)
            raw = f.read() if f is not None else b""
            if "sha256:" + hashlib.sha256(raw).hexdigest() != digest:
                raise PushError("a blob of the tar does not hash to its name")
            return raw
    raise PushError("the tar holds no blob %s" % digest.split(":", 1)[1][:12])


def image_id_of(tar_path: Path) -> str:
    """The config digest of the one image a `docker save` tar holds: the image ID of the manifest and of the updater's proof.
    PushError for an image that is not linux/arm64 (the guest's), which would only fail when it starts."""
    manifest_digest = ota_docker.tar_manifest_digest(tar_path)
    with tarfile.open(str(tar_path), mode="r:") as tf:
        raw = _blob(tf, manifest_digest)
        try:
            cfg = json.loads(raw)["config"]["digest"]
        except (ValueError, KeyError, TypeError):
            raise PushError("the tar's manifest names no config digest") from None
        if not isinstance(cfg, str) or not _IMAGE_ID.fullmatch(cfg):
            raise PushError("the tar's config digest is not a sha256")
    with tarfile.open(str(tar_path), mode="r:") as tf:
        config = _blob(tf, cfg)
    try:
        arch = json.loads(config).get("architecture")
    except (ValueError, AttributeError):
        raise PushError("the tar's config is not JSON") from None
    if arch != ARCH:
        raise PushError("the image is not for %s" % ARCH)
    return cfg


def scenario_entry() -> Dict[str, Any]:
    empty = "sha256:" + hashlib.sha256(b"").hexdigest()
    return {"name": SCENARIO,
            "recording": {"path": ROOT + "/none.log", "sha256": empty, "format": "candump-log"},
            "source": {"generator": "sigsim", "vehicle": {"name": "none", "wheelbase_mm": 2700}, "params": {}},
            "profile_id": 1, "ownership": {"file": ROOT + "/none.json", "sha256": empty}}


class Signed(NamedTuple):
    """A statement that verified here: its bytes, its signature, the public key's PEM and pin, and whether it is a test's."""
    data: bytes
    sig: bytes
    pub: bytes
    pin: str
    kind: str


def read_signed(statement: Path, signature: Path, pub: Path, version: str, image_id: str, now: float) -> Signed:
    """The statement for this push, verified here before anything is copied; PushError naming the first check that fails."""
    try:
        data, sig, pem = (p.read_bytes() for p in (statement, signature, pub))
        pin = release.key_pin(pub)
        st = release.verify(data, sig, pub, datetime.datetime.fromtimestamp(now, datetime.timezone.utc), pin, allow_test=True)
    except OSError as exc:
        raise PushError("the statement, the signature or the key cannot be read (%s)" % (exc.strerror or "error")) from None
    except release.ReleaseRefused as exc:
        raise PushError("the statement is refused: %s" % exc) from None
    want = {"app": APP, "version": version, "image_id": image_id, "host_role": HOST_ROLE, "arch": ARCH, "allowed_scenarios": [SCENARIO]}
    differ = [k for k, v in want.items() if st[k] != v]
    if differ:
        raise PushError("the statement is for another push: it differs in %s" % ", ".join(differ))
    return Signed(data, sig, pem, pin, "test" if st.get("test") is True else "release")


def ota_section(existing: Optional[Mapping[str, Any]], s: Signed, bench: bool = False) -> Dict[str, Any]:
    """The manifest's `ota` section once this statement's key is pinned. A key of its kind that is pinned already stays.
    `bench`: a stand-in's word counts, until a push without it. The rule of parked is always the vehicle's."""
    ota: Dict[str, Any] = json.loads(json.dumps(existing)) if existing else {
        "statements": {"via": "dir", "path": STATEMENTS}, "listed": "signed", "vehicle": {"file": VEHICLE_FILE, "drive_inhibited": True}}
    pinned = ota.setdefault(s.kind + "_key", {"pub": "%s/%s.pub.pem" % (KEYS, s.kind), "pin": s.pin})
    if pinned["pin"] != s.pin:
        raise PushError("the guest pins another %s key" % s.kind)
    if ota["statements"] != {"via": "dir", "path": STATEMENTS}:
        raise PushError("the guest takes its statements from another place")
    ota["parked"] = ota_manifest.VEHICLE_RULE
    vehicle = ota.setdefault("vehicle", {"file": VEHICLE_FILE, "drive_inhibited": True})
    vehicle.pop("bench", None)
    if bench:
        vehicle["bench"] = True
    return ota


def tar_name(version: str, image_id: str) -> str:
    return "%s-%s-%s.tar" % (APP, version, image_id.split(":", 1)[1][:12])


def build_manifest(existing: Optional[Mapping[str, Any]], version: str, image_id: str, tar_sha256: str, day: str,
                   signed: Optional[Signed] = None, bench: bool = False) -> Dict[str, Any]:
    """The guest's manifest with this image's entry added: the existing one's entries stay (a rollback target is listed), an
    entry with the same image ID is replaced, and a manifest with no scenario gets the one the schema needs. `signed` adds the
    section by which the updater asks a statement of every image it is to switch to."""
    m: Dict[str, Any] = json.loads(json.dumps(existing)) if existing is not None else {
        "manifest_version": 1, "host_role": HOST_ROLE, "arch": ARCH, "written": day, "components": [], "scenarios": []}
    entry = {"name": APP, "class": "app", "form": "container", "image_id": image_id,
             "pull": {"via": "tar", "tar_path": "%s/%s" % (IMAGES, tar_name(version, image_id)), "tar_sha256": tar_sha256},
             "app_version": version, "allowed_scenarios": [SCENARIO], "added": day}
    comps = [c for c in m["components"] if c.get("image_id") != image_id]
    comps.append(entry)
    if len(comps) > MAX_COMPONENTS:
        raise PushError("the manifest would hold more than %d entries" % MAX_COMPONENTS)
    m["components"] = comps
    m["written"] = day
    if not any(s.get("name") == SCENARIO for s in m["scenarios"]):
        m["scenarios"].append(scenario_entry())
    if signed is not None:
        m["ota"] = ota_section(m.get("ota"), signed, bench)
        m.pop("bench", None)
        m["serves_no_speed"] = True          # the guest's databroker has no speed: the vehicle's word stands in its place
    elif "ota" in m:
        raise PushError("the guest takes signed updates only: give --statement, --signature and --public-key")
    elif bench:
        m["bench"] = True                    # without the section only a bench's manifest is taken
    problems = ota_manifest.check(m, HOST_ROLE, ARCH)
    if problems:
        raise PushError("the manifest would be refused: %s" % "; ".join(problems[:3]))
    return m


def manifest_bytes(m: Mapping[str, Any]) -> bytes:
    return (json.dumps(m, indent=1, sort_keys=True) + "\n").encode("utf-8")


def request_bytes(image_id: str) -> bytes:
    if not _IMAGE_ID.fullmatch(image_id):
        raise PushError("--image-id is not sha256:<64 hex>")
    return json.dumps({"image_id": image_id, "scenario": None}, separators=(",", ":")).encode("ascii")


# --- the steps --------------------------------------------------------------------------------------------------------------

def clock_command(epoch: int, defaults: str = FAKE_HWCLOCK_DEFAULTS, state: str = TIME_STATE) -> str:
    """Leave the guest's clock alone when `state` reads "orin" (the guest's own time gate: it is synchronised to the Orin),
    else, and for an absent, empty or unreadable file too, set it to `epoch` only when it is behind. Either way it prints which
    happened (the set one with the time before and after), then saves the clock for the next boot. fake-hwclock takes its file
    (on /data, since / is read-only) from the environment, which its unit reads from `defaults` and a shell does not: so the
    file is sourced here with every variable exported."""
    return ("s=$(cat %s 2>/dev/null); if [ \"$s\" = orin ]; then echo \"guest clock left alone: synchronised to the Orin\"; else "
            "now=$(date +%%s); if [ \"$now\" -lt %d ]; then date -u -s @%d >/dev/null || exit 1; "
            "echo \"guest clock set as now: was $now, now $(date +%%s)\"; else echo \"guest clock set as now: already ahead, kept at $now\"; fi; fi; "
            "set -a; . %s; set +a; fake-hwclock save"
            % (shlex.quote(state), epoch, epoch, shlex.quote(defaults)))


def restart_command() -> str:
    return ("systemctl restart %s && i=0 && while [ $i -lt %d ]; do systemctl is-active --quiet %s && exit 0; sleep 1; i=$((i+1)); done; exit 1"
            % (OTA_UNIT, RESTART_WAIT_S, OTA_UNIT))


_AWK = (r"""index($0, "\"event\":\"record\"") && index($0, m) { r = 1; next } """
        r"""r && index($0, "\"event\":\"status-error\"") { e = 1 } """
        r"""r && index($0, "\"event\":\"status\"") { f = 1 } END { exit f ? 0 : (e ? 5 : 1) }""")


def request_command(record: bytes, spool: str = SPOOL, spool_tmp: str = SPOOL_TMP, status: str = STATUS, log: str = LOG,
                    lite: str = OTA_LITE, state: str = STATE, python: str = "python3", wait: int = REQUEST_WAIT_S) -> str:
    """Send one record to the updater and wait for its answer. In this order: remove the old record and give the updater two
    polls to see the spool empty; clear its mark of the last record (`reprocess`), so a record equal to the last one is processed
    again; note how long its log is; write the record through a rename; then wait until the log, past that point, shows this
    record's mark followed by a status line, and print status.json. Exit 4: the record could not be written; 5: the updater could
    not write the status; 3: no answer within `wait` seconds."""
    mark = "sha256:" + hashlib.sha256(record).hexdigest()
    q = shlex.quote
    return ("rm -f %s; sleep 2; %s -B %s reprocess --state %s >/dev/null || exit 4; n=$(( $(cat %s 2>/dev/null | wc -l) )); "
            "printf %%s %s > %s && mv %s %s || exit 4; i=0; "
            "while [ $i -lt %d ]; do tail -n +$((n+1)) %s 2>/dev/null | awk -v m=%s %s; a=$?; "
            "if [ $a -eq 0 ]; then cat %s; exit 0; fi; if [ $a -eq 5 ]; then exit 5; fi; sleep 1; i=$((i+1)); done; exit 3"
            % (q(spool), python, q(lite), q(state), q(log), q(record.decode("ascii")), q(spool_tmp), q(spool_tmp), q(spool),
               wait, q(log), q(mark), q(_AWK), q(status)))


def bench_command(inner: str, seconds: int, armed: str = ARMED, vehicle: str = VEHICLE_FILE, standin: str = STANDIN,
                  python: str = "python3", modules: str = MODULES) -> str:
    """`inner` with the ota-armed marker set and the vehicle's stand-in (copied to `standin` before) running beside it. All of it is
    gone when `inner` ends, whose exit status is the command's; a command that is killed leaves it for `seconds` at most. A
    marker or a vehicle's file that was there before is somebody's: then nothing runs (exit 7)."""
    q = shlex.quote
    gone = "rm -f %s %s %s" % (q(armed), q(vehicle), q(standin))
    return ("[ ! -e %s ] && [ ! -e %s ] || { rm -f %s; exit 7; }; : > %s || exit 4; "
            "{ PYTHONPATH=%s %s -B %s --file %s --for %d & c=$!; trap 'kill $c 2>/dev/null' TERM; wait $c; wait $c 2>/dev/null; %s; } "
            "</dev/null >/dev/null 2>&1 & p=$!; trap 'kill $p 2>/dev/null; wait $p 2>/dev/null; %s' EXIT; trap 'exit 1' HUP INT TERM; %s"
            % (q(armed), q(vehicle), q(standin), q(armed), q(modules), q(python), q(standin), q(vehicle), seconds, gone, gone, inner))


def held_command(inner: str, seconds: int, armed: str = ARMED, vehicle: str = VEHICLE_FILE) -> str:
    """`inner` with the ota-armed marker set, on a guest whose sdv-hold writes the vehicle's file. The marker goes when `inner` ends,
    or after `seconds` when the command is killed. No file of the vehicle: nothing runs (exit 8)."""
    q = shlex.quote
    return ("[ ! -e %s ] || exit 7; [ -e %s ] || exit 8; : > %s || exit 4; "
            "{ sleep %d & c=$!; trap 'kill $c 2>/dev/null' TERM; wait $c; wait $c 2>/dev/null; rm -f %s; } </dev/null >/dev/null 2>&1 & p=$!; "
            "trap 'kill $p 2>/dev/null; wait $p 2>/dev/null; rm -f %s' EXIT; trap 'exit 1' HUP INT TERM; %s"
            % (q(armed), q(vehicle), q(armed), seconds, q(armed), q(armed), inner))


def parse_status(raw: bytes) -> Dict[str, Any]:
    try:
        doc = json.loads(raw.decode("ascii"))
    except (ValueError, UnicodeDecodeError):
        raise PushError("the status record is not JSON") from None
    if not isinstance(doc, dict) or list(doc) != ["image_id", "scenario", "result"] or doc["result"] not in RESULTS:
        raise PushError("the status record is not {image_id, scenario, result}")
    return doc


def copy_checked(remote: Remote, local: Path, path: str, what: str) -> None:
    need(remote.scp(local, path), "copying " + what)
    got = need(remote.ssh("sha256sum %s" % shlex.quote(path)), "reading %s back" % what).out.decode("ascii", "replace").split()
    if not got or got[0] != hashlib.sha256(local.read_bytes()).hexdigest():
        raise PushError("%s on the guest is not what was sent" % what)


def do_request(remote: Remote, image_id: str, out: Callable[[str], None], bench: bool = False, held: bool = False) -> int:
    """Steps 5 and 6: the exit code is 0 for applied, 1 for rolled-back or refused, 3 when no answer came."""
    command = request_command(request_bytes(image_id))
    if held:
        out("held: the word that the car is parked and held comes from its side; it is a stand-in's")
        command = held_command(command, REQUEST_WAIT_S + 20)
    elif bench:
        copy_checked(remote, HERE.parent / "vehicle_standin.py", STANDIN, "the vehicle's stand-in")
        out("bench: a stand-in says for the vehicle that it cannot be driven; nothing prevents driving")
        command = bench_command(command, REQUEST_WAIT_S + 20)
    r = remote.ssh(command, timeout=REQUEST_WAIT_S + 30.0)
    if held and r.rc == 8:
        raise PushError("the guest has no word of the car: sdv-hold is not installed there or hears nothing")
    if held and r.rc == 7:
        raise PushError("the guest has an ota-armed marker already")
    if bench and r.rc == 7:
        raise PushError("the guest has an ota-armed marker or a vehicle's file already: --bench is not for it")
    if r.rc == 4:
        raise PushError("the spool record could not be written")
    if r.rc == 5:
        raise PushError("the updater could not write its status")
    if r.rc == 3:
        out("no answer from the updater within %d s" % REQUEST_WAIT_S)
        return 3
    need(r, "the request")
    status = parse_status(r.out)
    if status["result"] == "applied" and status["image_id"] != image_id:
        raise PushError("the updater applied another image than the one requested")
    out(json.dumps(status, separators=(",", ":")))
    return 0 if status["result"] == "applied" else 1


def read_manifest(remote: Remote) -> Tuple[str, Optional[Dict[str, Any]]]:
    """(sha256 of the guest's manifest, or "none" when it has none; the manifest or None)."""
    r = need(remote.ssh("if [ -f %s ]; then cat %s; fi" % (shlex.quote(MANIFEST), shlex.quote(MANIFEST))), "reading the guest's manifest")
    if not r.out.strip():
        return "none", None
    try:
        m = ota_manifest.parse(r.out)
    except ota_manifest.ManifestRefused:
        raise PushError("the guest's manifest is not a manifest") from None
    if not isinstance(m, dict) or not isinstance(m.get("components"), list) or not isinstance(m.get("scenarios"), list):
        raise PushError("the guest's manifest is not a manifest")
    return hashlib.sha256(r.out).hexdigest(), m


def read_word(remote: Remote) -> Optional[Tuple[str, Optional[str]]]:
    """What the guest was installed with, or None when nobody said it yet."""
    r = need(remote.ssh("if [ -f %s ]; then cat %s; fi" % (shlex.quote(WORD), shlex.quote(WORD))), "reading the guest's key file")
    if not r.out:
        return None
    try:
        return ota_manifest.key_word(r.out)
    except ota_manifest.ManifestRefused as exc:
        raise PushError("the guest's key file is refused: %s" % exc) from None


def check_word(word: Optional[Tuple[str, Optional[str]]], signed: Optional[Signed]) -> None:
    """A push fits what the guest was installed with, or nothing is sent."""
    if word is None:
        raise PushError("the guest was given no key when it was installed, and it takes no update: run install with --release-key or "
                        "--test-key first")
    kind, pin = word
    if signed is None:
        if kind != "bench":
            raise PushError("the guest takes signed updates only: give --statement, --signature and --public-key")
    elif kind == "bench":
        raise PushError("the guest was installed for a bench, with no key: it takes no signed push")
    elif (signed.kind, signed.pin) != (kind, pin):
        raise PushError("the guest was installed with another key: it takes statements under its %s key only" % kind)


def move_command(expected: str) -> str:
    """Put the new manifest in place, and sync, only while the guest's manifest is still the one that was read (exit 6 if not)."""
    q = shlex.quote
    return ("if [ -f %s ]; then h=$(sha256sum %s | cut -d' ' -f1); else h=none; fi; [ \"$h\" = %s ] || exit 6; mv %s %s && sync"
            % (q(MANIFEST), q(MANIFEST), q(expected), q(MANIFEST + ".new"), q(MANIFEST)))


def do_push(remote: Remote, tar: Path, version: str, request: bool, out: Callable[[str], None], workdir: Path,
            now: Callable[[], float] = time.time, signing: Optional[Tuple[Path, Path, Path]] = None, bench: bool = False,
            held: bool = False) -> int:
    """`signing`: the files of the statement, its signature and the public key; None is the push without a statement."""
    if not _VERSION.fullmatch(version):
        raise PushError("--version is not MAJOR.MINOR.PATCH")
    if not tar.is_file():
        raise PushError("--tar is not a file")
    image_id = image_id_of(tar)
    signed = None if signing is None else read_signed(*signing, version, image_id, now())
    tar_sha = sha256_of(tar)
    day = datetime.datetime.fromtimestamp(now(), datetime.timezone.utc).date().isoformat()
    check_word(read_word(remote), signed)
    guest_manifest_hash, existing = read_manifest(remote)
    m = build_manifest(existing, version, image_id, tar_sha, day, signed, bench)    # step 1: nothing is changed yet
    local_manifest = workdir / "manifest.json"
    local_manifest.write_bytes(manifest_bytes(m))
    remote_tar = "%s/%s" % (IMAGES, tar_name(version, image_id))
    need(remote.ssh("mkdir -p %s" % shlex.quote(IMAGES)), "making the images directory")      # step 2
    need(remote.scp(tar, remote_tar), "copying the image")
    got = need(remote.ssh("sha256sum %s" % shlex.quote(remote_tar)), "reading the copy back").out.decode("ascii", "replace").split()
    if not got or "sha256:" + got[0] != tar_sha:
        raise PushError("the copy on the guest is not the tar sent")
    if signed is not None:                                                          # before the manifest that asks for them
        need(remote.ssh("mkdir -p %s %s" % (shlex.quote(STATEMENTS), shlex.quote(KEYS))), "making the statements directory")
        base = "%s/%s" % (STATEMENTS, image_id.split(":", 1)[1])
        for name, data, path in (("statement", signed.data, base + ".json"), ("signature", signed.sig, base + ".sig"),
                                 ("public key", signed.pub, "%s/%s.pub.pem" % (KEYS, signed.kind))):
            local = workdir / Path(path).name
            local.write_bytes(data)
            copy_checked(remote, local, path, "the " + name)
    need(remote.scp(local_manifest, MANIFEST + ".new"), "copying the manifest")
    got = need(remote.ssh("sha256sum %s" % shlex.quote(MANIFEST + ".new")), "reading the manifest back").out.decode("ascii", "replace").split()
    if not got or got[0] != hashlib.sha256(manifest_bytes(m)).hexdigest():
        raise PushError("the manifest on the guest is not the one sent")
    r = remote.ssh(move_command(guest_manifest_hash))
    if r.rc == 6:
        raise PushError("the manifest on the guest changed since it was read: run the push again")
    need(r, "moving the manifest into place")
    clock = need(remote.ssh(clock_command(int(now()))), "setting the guest's clock")               # step 3
    for line in clock.out.decode("ascii", "replace").splitlines():
        out(line)
    need(remote.ssh(restart_command()), "restarting the updater")                                  # step 4
    if not request:
        out("pushed %s %s, no request written" % (APP, version))
        return 0
    return do_request(remote, image_id, out, bench and signed is not None, held)                   # steps 5, 6


def install_archive(root: Path, extra: Mapping[str, bytes], mtime: int) -> bytes:
    """The tar `install` unpacks into /data/sdv: INSTALL_FILES read from `root`, plus `extra` (name -> bytes)."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for src, dst in INSTALL_FILES:
            data = (root / src).read_bytes()
            info = tarfile.TarInfo(dst)
            info.size, info.mtime, info.mode = len(data), mtime, 0o755 if dst in EXECUTABLE else 0o644
            info.uname = info.gname = "root"
            tf.addfile(info, io.BytesIO(data))
        for dst, data in sorted(extra.items()):
            info = tarfile.TarInfo(dst)
            info.size, info.mtime, info.mode = len(data), mtime, HOLD_MODES.get(dst, 0o644)
            info.uname = info.gname = "root"
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


HOLD_MODES = {HOLD + "/sdv-hold": 0o755, HOLD + "/key": 0o600}


def vehicle_key(path: Path) -> bytes:
    """The vehicle's key for sdv-hold's two sides: 64 hex digits and a newline, made here once, for this account alone."""
    try:
        fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        pass
    else:
        with os.fdopen(fd, "wb") as f:
            f.write(secrets.token_hex(32).encode("ascii") + b"\n")
    data = path.read_bytes()
    if os.name == "posix" and path.stat().st_mode & 0o077:
        raise PushError("--hold-key can be read by other accounts")
    if not re.fullmatch(rb"[0-9a-f]{64}\n", data):
        raise PushError("--hold-key is not a key of sdv-hold")
    return data


def hold_files(binary: Path, key: Path, vehicle: str) -> Dict[str, bytes]:
    host, _, port = vehicle.rpartition(":")
    try:
        ok = str(ipaddress.IPv4Address(host)) == host and re.fullmatch(r"[1-9][0-9]{0,4}", port) is not None and int(port) <= 65535
    except ValueError:
        ok = False
    if not ok:
        raise PushError("--hold-vehicle is not an IPv4 address and a port")
    if not binary.is_file():
        raise PushError("--hold is not a file")
    return {HOLD + "/sdv-hold": binary.read_bytes(), HOLD + "/key": vehicle_key(key), HOLD + "/vehicle": (vehicle + "\n").encode("ascii")}


def has_hold(remote: Remote) -> bool:
    q = shlex.quote(ROOT + "/" + HOLD + "/vehicle")
    return bool(need(remote.ssh("if [ -e %s ]; then echo hold; fi" % q), "looking for the car's word on the guest").out)


def key_files(remote: Remote, kind: Optional[str], pub: Optional[Path], release_pin: Any = None, hold: bool = False) -> Dict[str, bytes]:
    """The guest's word and its public key, for the first install; nothing when a later one leaves the word as it is. `kind` is
    release, test, bench or None (not given); `release_pin` is another release-key.pin (a test's); `hold`: this install brings
    the car's word, which no bench's guest takes."""
    word = read_word(remote)
    if "bench" in (kind, word[0] if word is not None and kind is None else None) and (hold or kind == "bench" and has_hold(remote)):
        raise PushError("a guest that takes the car's word (--hold) is no bench's: give it a key, not --bench")
    if kind is None:
        if word is None:
            raise PushError("the guest has no key yet: give --release-key or --test-key, or --bench for one that never drives")
        return {}
    pin = None
    if pub is not None:
        try:
            pin, pem = release.key_pin(pub), pub.read_bytes()
            committed = sign_release.committed_pin(release_pin)
        except OSError as exc:
            raise PushError("the public key cannot be read (%s)" % (exc.strerror or "error")) from None
        except release.ReleaseRefused as exc:
            raise PushError("the public key is refused: %s" % exc) from None
        if kind == "release" and pin != committed:
            raise PushError("--release-key is not the key that release-key.pin names" if committed else
                            "--release-key: release-key.pin is unset, so there is no release key yet")
        if kind == "test" and pin == committed:
            raise PushError("--test-key is the release key")
    if word is not None and word != (kind, pin):
        raise PushError("the guest was installed with another key or for another use: it changes only with a new data disk")
    _hash, m = read_manifest(remote)
    ota = (m or {}).get("ota") or {}
    pinned = {k: (ota.get(k + "_key") or {}).get("pin") for k in ("release", "test") if k + "_key" in ota}
    if pinned and pinned != {kind: pin}:
        raise PushError("the guest's manifest pins another key: it changes only with a new data disk")
    if pub is None:
        return {"keys/word": b"bench\n"}
    return {"keys/word": ("%s %s\n" % (kind, pin)).encode("ascii"), "keys/%s.pub.pem" % kind: pem}


def do_install(remote: Remote, databroker_image: Optional[str], databroker_tar: Optional[Path], out: Callable[[str], None],
               root: Path = REPO, now: Callable[[], float] = time.time, hold: Optional[Tuple[Path, Path, str]] = None,
               key: Optional[str] = None, pub: Optional[Path] = None, release_pin: Any = None) -> int:
    if databroker_tar is not None and databroker_image is None:
        raise PushError("--databroker-tar needs --databroker-image")
    extra: Dict[str, bytes] = {}        # never vss-auth.env: the token switch is the operator's, and an install leaves it as it is
    if databroker_image is not None:
        if not _REF.fullmatch(databroker_image):
            raise PushError("--databroker-image is neither a store ID nor a reference by digest")
        extra["databroker.env"] = ("DATABROKER_IMAGE=%s\n" % databroker_image).encode("ascii")
    given = key_files(remote, key, pub, release_pin, hold is not None)
    extra.update(given)
    if hold is not None:
        extra.update(hold_files(*hold))
    data = install_archive(root, extra, int(now()))
    unpack = "mkdir -p %s && tar -x -C %s --no-same-owner -f - && sync" % (shlex.quote(ROOT), shlex.quote(ROOT))
    need(remote.ssh(unpack, data), "unpacking the install archive")
    if databroker_tar is not None:
        if not databroker_tar.is_file():
            raise PushError("--databroker-tar is not a file")
        need(remote.ssh("mkdir -p %s" % shlex.quote(IMAGES)), "making the images directory")
        need(remote.scp(databroker_tar, IMAGES + "/databroker.tar"), "copying the databroker image")
        load = "docker load -i %s >/dev/null && sync" % shlex.quote(IMAGES + "/databroker.tar")
        need(remote.ssh(load, timeout=SSH_TIMEOUT_S * 5), "loading the databroker image")
    if databroker_image is not None:
        need(remote.ssh("systemctl restart %s" % BROKER_UNIT), "restarting the databroker")
        # a unit whose condition is unmet restarts "successfully" and stays inactive: the state is what is checked
        need(remote.ssh("systemctl is-active --quiet %s" % BROKER_UNIT), "the databroker unit being active")
    out("installed %d files into %s" % (len(INSTALL_FILES) + len(extra), ROOT))
    if given:
        out("the guest takes %s" % ("pushes without a statement: it is a bench's" if key == "bench" else
                                    "images with a statement under this %s key only" % key))
    return 0


def do_status(remote: Remote, out: Callable[[str], None]) -> int:
    r = need(remote.ssh("cat %s" % shlex.quote(STATUS)), "reading the status")
    out(json.dumps(parse_status(r.out), separators=(",", ":")))
    return 0


# --- the command line -------------------------------------------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="guest_push.py", description="Push the Linux guest's updater and one app image to it over SSH.")
    sub = p.add_subparsers(dest="command", required=True)

    def common(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--guest", required=True, help="the guest's IPv4 address")
        sp.add_argument("--user", default="root")
        sp.add_argument("--identity")
        sp.add_argument("--known-hosts")
        sp.add_argument("--port", type=int, default=22)

    i = sub.add_parser("install", help="unpack the updater, the two scripts and the signal file into /data/sdv")
    common(i)
    i.add_argument("--databroker-image")
    i.add_argument("--databroker-tar", type=Path)
    i.add_argument("--release-key", type=Path, metavar="PUB", help="the first install's: the release key's public key")
    i.add_argument("--test-key", type=Path, metavar="PUB", help="the first install's: a test key's public key instead")
    i.add_argument("--bench", action="store_true", help="the first install's: no key, for a guest on a bench; never beside --hold")
    i.add_argument("--hold", type=Path, metavar="BIN", help="the arm64 sdv-hold, for a guest that takes the car's word")
    i.add_argument("--hold-key", type=Path, metavar="FILE", help="the vehicle's own key: made here when the file is not there")
    i.add_argument("--hold-vehicle", metavar="ADDR:PORT", help="where the vehicle's side of sdv-hold listens")
    q = sub.add_parser("push", help="copy one app image, switch the manifest, restart the updater and request the image")
    common(q)
    q.add_argument("--tar", required=True, type=Path)
    q.add_argument("--version", required=True)
    q.add_argument("--statement", type=Path, help="the release statement of this image, for host role pi4-linux")
    q.add_argument("--signature", type=Path)
    q.add_argument("--public-key", type=Path)
    q.add_argument("--unsigned", action="store_true", help="push without a statement; with --bench only")
    q.add_argument("--no-request", action="store_true")
    r = sub.add_parser("request", help="write the request for an image ID and print the status")
    common(r)
    r.add_argument("--image-id", required=True)
    for sp in (q, r):
        sp.add_argument("--bench", action="store_true", help="this guest is on a bench: a stand-in plays the vehicle for the request of a signed "
                        "push, and --unsigned is taken; never in a vehicle")
        sp.add_argument("--held", action="store_true", help="with --bench: the car's word comes through sdv-hold, no stand-in is copied")
    s = sub.add_parser("status", help="print the guest's status.json")
    common(s)
    return p


def main(argv: Optional[Sequence[str]] = None, runner: Runner = run_process, out: Callable[[str], None] = print) -> int:
    a = build_parser().parse_args(argv)
    try:
        remote = Remote(a.guest, a.user, a.identity, a.known_hosts, a.port, runner)
        if a.command == "install":
            hold = (a.hold, a.hold_key, a.hold_vehicle)
            if any(hold) and not all(hold):
                raise PushError("--hold, --hold-key and --hold-vehicle go together")
            keys = [(k, p) for k, p in (("release", a.release_key), ("test", a.test_key)) if p] + ([("bench", None)] if a.bench else [])
            if len(keys) > 1:
                raise PushError("give one of --release-key, --test-key and --bench")
            key, pub = keys[0] if keys else (None, None)
            return do_install(remote, a.databroker_image, a.databroker_tar, out, hold=hold if all(hold) else None, key=key, pub=pub)
        if a.command in ("push", "request") and a.held and (not a.bench or getattr(a, "unsigned", False)):
            raise PushError("--held goes with --bench and a signed push")
        if a.command == "push":
            files = (a.statement, a.signature, a.public_key)
            signing = None if a.unsigned else (a.statement, a.signature, a.public_key)
            if a.unsigned == all(f is not None for f in files) or (a.unsigned and any(f is not None for f in files)):
                raise PushError("give --statement, --signature and --public-key, or --unsigned for a push without a statement")
            if a.unsigned and not a.bench:
                raise PushError("a push without a statement is for a bench only: give --bench with it, or sign the update")
            if a.bench and a.no_request and not a.unsigned:
                raise PushError("--bench is for the request of a signed push")
            import tempfile
            with tempfile.TemporaryDirectory() as d:
                return do_push(remote, a.tar, a.version, not a.no_request, out, Path(d), signing=signing, bench=a.bench,
                               held=a.held)
        if a.command == "request":
            return do_request(remote, a.image_id, out, a.bench, a.held)
        return do_status(remote, out)
    except (PushError, ota_docker.ProofError) as exc:
        print("guest_push: %s" % exc, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
