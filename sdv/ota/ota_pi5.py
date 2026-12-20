#!/usr/bin/env python3
"""ota_pi5.py -- the Orin's push of the Pi 5's payload over adb (sdv/ota): a tool of its own, and the push ota-lite's
hook calls (push_verified).

    ota_pi5.py push --statement FILE --payload DIR (--serial HOST:PORT | --serial-file F) --adb PATH --state DIR
                    --manifest M [--host-role R] [--arch A] [--armed-marker P] [--measurement-marker P]
                    [--kuksa HOST:PORT] [--docker CMD] [--proc DIR] [--ip EXE] [--sys-net DIR] [--openssl EXE] [--home D]

Run on the Orin with the bridge's orin-adb as --adb (adb is never installed on L4T). FILE is a statement's
<name>.json, its signature <name>.sig beside it (the `dir` source's form), each read without following a link; DIR a
payload directory (pi5_payload.py). --serial-file names a file of its owner's only (0600), outside the repo, holding the
Pi 5's one IPv4 HOST:PORT line (the file the manifest's `pi5` section names), so the address is never on a
command line; exactly one of --serial and --serial-file is given. ota-lite's hook calls push_verified with the
statement's bytes it verified itself, the payload directory <pi5.payloads>/<64 hex>, the `pi5` section and its own
state directory, markers and docker.

THE LOCK  ota-pi5.lock in the state directory, an exclusive flock taken without waiting and opened without
  following a link, held from the push's first check to its status write. A push that finds it held is refused at
  `lock` with no adb call and no status written over the holder's (the hook takes the lock itself and hands it in).

THE ORDER (the first refusal wins, each logged by step and reason)
  0  serial: with --serial-file (the hook's way), the file is read: outside the repo, a regular file of its owner's only
     (no group or other bit; the owner is not checked), not through a link, one IPv4 HOST:PORT line; else refused, the
     value in no text.
  1  statement, payload: the Orin's own checks, before anything else is asked. The manifest (ota_manifest.load) must
     pin a test key; a statement without `test: true` is refused (the Pi 5 payload joins no release); then
     release.openssl_problem() and release.verify under the test key's pin with allow_test=True, a timezone-aware now
     and the state directory as openssl's workdir; then the payload directory's check (pi5_payload.load, which keeps
     the bytes it checked), and its digest must be one of the statement's companions. The hook's push runs these on
     the bytes it is handed: verified twice, one code path for both callers.
  2  may-run: the ota-armed marker and the vehicle parked, by ota-lite's own gate (ota_lite.gate_armed_and_parked, run
     on this tool's marker, speed source and log); no measurement session marked (ota-lite's measurement marker, as its
     switch path reads it); then the bridge's sink idle: no running container labelled sdv.aaos.tap (`docker ps -q
     --no-trunc --filter label=sdv.aaos.tap`; one that fails refuses) and no process with a vhal_sink.py argument in
     --proc (a --proc that cannot be read refuses).
  3  device: first the adb server and the route, by sdv/aaos/vhal_orin's own functions (read only): the bridge's
     sdv-aaos-adb container must run (else unreachable, "no adb server container is running"; nothing here starts
     it) from the adb image's pinned ID (adb_image.image_pin, the check vhal_orin makes of a server it reuses; a pin
     unset or another image refuses), the route to the serial's address must be one on-link unicast route through a
     wired interface (vhal_orin's route_device: never over the Wi-Fi, never through a gateway) and nothing may listen
     on 5037 beyond loopback; a refusal of these is refused at `device` with the serial and its address taken out (a
     docker query that fails is named by its exit status only). Then `adb connect` must answer the serial connected,
     `get-state` device, then `root`, connect again, and `shell id -u` 0 (unreachable when the device does not answer,
     refused when the shell is not root). slot: vendor.sdv.ota_slot is polled (as below) until the launcher names the
     slot it exec'd, on every push, so a start still to come after the boot or after an earlier push's closing restart
     is past its pending check before the push reads `pending`; then a `pending` left by an earlier push (one
     that ended unreachable, or a stop) is rolled back first (`sdv-ota-verify rollback`, vendor.sdv.ota_slot set to
     `none`, a restart, then vendor.sdv.ota_slot polled every CONFIRM_POLL_S within CONFIRM_S until the launcher names
     the slot it exec'd, so that start is past its pending check before activate writes `pending`; else the push ends
     at `slot`), so the slot `previous` names is never emptied while a trial is pending; the inactive slot is the one
     `current` does not name (`a` when none); a current naming no slot refuses. push: when `previous` names that slot
     it is removed and synced first (a refused activate never leaves `previous` naming a refilled, unconfirmed
     slot; the launcher then falls back to the vendor copy), then the slot is emptied, then statement.json,
     statement.sig, payload.lst and each listed file written into /data/vendor/sdv-ota/<slot>/ as `adb shell -T 'cat >
     PATH'` with the bytes on stdin: the bytes this tool checked (orin-adb runs adb in a container that sees no path of
     the Orin's, so no host path is ever an adb argument). A write that fails is unreachable when `get-state` then no
     longer answers device, else refused. verify: `sdv-ota-verify verify <slot> "$(getprop ro.build.fingerprint)"` runs
     on the device, so the fingerprint never reaches the Orin; the rows it prints must be the list's; vhal: each answers
     `cmd car_service get-property-value`.
  4  activate: `sdv-ota-verify activate <slot> ...` (which verifies again itself); a refused activate is followed by
     `sdv-ota-verify rollback` (a stop inside activate leaves nothing pending). Then the marker
     vendor.sdv.units_restored set to 0 by this tool too, so a 1 left by the payload that ran before is never read as
     this start's, then `setprop ctl.restart vendor.sdv_ota_launch` (the launcher writes `trial` and runs the slot).
  5  confirm (a trial is confirmed only on these checks): within CONFIRM_S (a design value), polled every
     CONFIRM_POLL_S, one device line (TRIAL_QUERY) answers that `trial` exists, the marker reads 1 and
     vendor.sdv.ota_slot (which the launcher sets to the slot it execs, after resetting both at its top, before
     `trial` is written) names the pushed slot, and car_service answers a get of the first listed row (none
     needed when none is listed); then `sdv-ota-verify confirm`: applied. Otherwise, or when anything after activate
     fails (any error on the Orin included, its kind logged), `sdv-ota-verify rollback`, vendor.sdv.ota_slot set to
     `none` and a restart: rolled-back. A rollback that cannot be made is unreachable: the launcher rolls the
     unconfirmed trial back at its next start.

WHAT IT WRITES (the state directory: it must exist, outside the repo)
  pi5-status.json  {"image_id", "payload", "result"}, compact ASCII, through a temp file and a rename: the
                   statement's image_id, the payload's digest (null where not yet read) and the result: applied,
                   rolled-back, refused or unreachable. An earlier push's file is removed once the lock is taken, so a
                   push that cannot write its own leaves none, never the last one. ota-lite's status file keeps its
                   three keys and is never written here.
  ota-pi5.lock     the lock (above).
  ota-pi5.jsonl    a line per step: its event, and for a refusal its step and reason. An error on the Orin ends the
                   push at its step with the error's kind only: before activate an OSError (a --proc, a log or a write
                   that fails) is refused and any other error is raised to the caller; after activate any error is a
                   rollback.
  Neither the serial, its address nor the fingerprint is ever written to a file or a log line (a leak): adb's own
  messages are never logged, only exit statuses, the device verifier's refusal line is logged only in its own form
  (lower-case words, no slash, no colon: no fingerprint passes), with the serial and its address taken out, and a
  command line that does not parse is answered with a fixed text that repeats no argument.

Exit 0 applied, 1 any other result, 2 usage (nothing is written).

Does not demonstrate: anything on the Orin or the Pi 5 (the tests run a fake adb, a fake docker, a stub ip and /proc
and /sys/class/net stand-ins), adb through the tool image (not checked: that `adb shell -T` through orin-adb's `docker
exec -i` carries statement.sig's bytes unchanged on that adb version; the device's verify checks every byte), that
ctl.restart works from adb on that build or that setprop and ctl.restart behave as the confirmation rule infers, that
the slot the launcher names ran correctly (vendor.sdv.ota_slot says which slot was exec'd, the marker that a restore
pass ended), any anti-rollback on the Pi 5 (the device's verifier reads no sequence and no not_after), or any timing:
60 s is a design bound.
"""
from __future__ import annotations

import argparse
import datetime
import ipaddress
import json
import os
import re
import shlex
import stat
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, NoReturn, Optional, Sequence, Tuple

import ota_lite
import ota_manifest
import pi5_payload
import release

DEVICE_ROOT = "/data/vendor/sdv-ota"
VERIFIER = "/vendor/bin/sdv-ota-verify"
SERVICE = "vendor.sdv_ota_launch"
MARKER = "vendor.sdv.units_restored"
FINGERPRINT = '"$(getprop ro.build.fingerprint)"'     # expanded by the device's shell: the Orin never holds it
SLOTS = ("a", "b")
TAP_LABEL = "sdv.aaos.tap"                             # the label on the bridge's tap container
SINK_NAME = "vhal_sink.py"
STATUS_FILE = "pi5-status.json"
STATUS_TMP = ".pi5-status.json.tmp"
LOG_FILE = "ota-pi5.jsonl"
RESULTS = ("applied", "rolled-back", "refused", "unreachable")
CONFIRM_S = 60.0               # design values: the confirmation's bound and its poll
CONFIRM_POLL_S = 2.0
ADB_CALL_S = 60.0              # one adb call
ADB_PUSH_S = 120.0             # one file written (at most 1 MiB)
ROOT_WAIT_S = 60.0             # wait-for-device after `adb root`
ROOT_CONNECT_TRIES = 5         # connects after `adb root`, ROOT_CONNECT_GAP_S apart (as vhal_sink's)
ROOT_CONNECT_GAP_S = 2.0
QUERY_S = 30.0                 # one docker query
REASON_MAX = 200
CONNECTED = ("connected to ", "already connected to ")
PENDING_QUERY = "if [ -e %s/pending ]; then echo pending; else echo none; fi" % DEVICE_ROOT
SLOT_PROP = "vendor.sdv.ota_slot"                      # the slot the launcher exec'd, `vendor` for the vendor copy
TRIAL_QUERY = "[ -e %s/trial ] && getprop %s && getprop %s" % (DEVICE_ROOT, MARKER, SLOT_PROP)   # no trial: no output
LOCK_FILE = "ota-pi5.lock"
SERIAL_FILE_MAX = 64           # bytes: one IPv4 HOST:PORT line
_DOCKER = "\0docker"           # stands for the docker prefix in vhal_orin's argv; the adapter expands it
_VHAL = re.compile(r"0x[0-9a-f]{8}")
_DEVICE_LINE = re.compile(r"sdv-ota-verify: [a-z0-9 ,'()._-]{1,%d}" % REASON_MAX)

# argv, timeout, the bytes for its stdin (None: no stdin) -> (exit status, stdout, stderr)
Runner = Callable[[Sequence[str], float, Optional[bytes]], Tuple[int, str, str]]


class Stop(Exception):
    """The push ends at a step: its result (refused or unreachable), the step and the reason."""

    def __init__(self, step: str, reason: str, result: str = "refused") -> None:
        super().__init__("%s: %s" % (step, reason))
        self.step, self.reason, self.result = step, reason, result


class Usage(Exception):
    pass


class _Parser(argparse.ArgumentParser):
    """argparse whose errors are a fixed text: its own message repeats argument values (the serial among them)."""

    def error(self, message: str) -> NoReturn:
        raise Usage("the command line does not parse: see --help")


def default_runner(argv: Sequence[str], timeout: float, data: Optional[bytes] = None) -> Tuple[int, str, str]:
    """argv with no shell, stdin `data` (none when None); (exit status, stdout, stderr); 124 on a timeout, 127 when it
    cannot start."""
    feed: Dict[str, Any] = {"stdin": subprocess.DEVNULL} if data is None else {"input": data}
    try:
        p = subprocess.run(list(argv), stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout, **feed)
    except subprocess.TimeoutExpired:
        return 124, "", ""
    except OSError:
        return 127, "", ""
    return p.returncode, p.stdout.decode("utf-8", "replace"), p.stderr.decode("utf-8", "replace")


def serial_ok(serial: str) -> bool:
    """An IPv4 HOST:PORT, adb connect's form for the boards' switch."""
    host, sep, port = serial.rpartition(":")
    if not sep or not port.isdigit() or not 1 <= int(port) <= 65535 or port != str(int(port)):
        return False
    try:
        ipaddress.IPv4Address(host)
    except ValueError:
        return False
    return True


class Log:
    """ota-pi5.jsonl in the state directory: one JSON line per event, appended without following a link."""

    def __init__(self, state: Path, wall: Callable[[], float]) -> None:
        self.path, self.wall = state / LOG_FILE, wall

    def __call__(self, event: str, **fields: Any) -> None:
        rec: Dict[str, Any] = {"t_wall": round(self.wall(), 3), "event": event}
        rec.update(fields)
        data = (json.dumps(rec, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
        fd = os.open(str(self.path), os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise OSError("the log %s is not a regular file" % LOG_FILE)
            os.write(fd, data)
        finally:
            os.close(fd)

    def quiet(self, event: str, **fields: Any) -> None:
        """A line when it can be written: what is logged after an error must not raise one again."""
        try:
            self(event, **fields)
        except OSError:
            pass


def write_status(state: Path, image_id: Optional[str], payload: Optional[str], result: str) -> None:
    """pi5-status.json, compact ASCII, through a temp file and a rename."""
    if result not in RESULTS:
        raise ValueError("a result outside %s" % (RESULTS,))
    data = json.dumps({"image_id": image_id, "payload": payload, "result": result}, separators=(",", ":"),
                      ensure_ascii=True).encode("ascii")
    tmp = state / STATUS_TMP
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o644)
    try:
        os.write(fd, data)
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(str(tmp), str(state / STATUS_FILE))


def _read_small(path: Path, limit: int, what: str) -> bytes:
    try:
        fd = os.open(str(path), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
    except OSError as exc:
        raise Stop("statement", "the %s cannot be opened as a regular file (%s)" % (what, exc.strerror or type(exc).__name__)) from None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise Stop("statement", "the %s is not a regular file" % what)
        data = os.read(fd, limit + 1)
    finally:
        os.close(fd)
    if len(data) > limit:
        raise Stop("statement", "the %s is over %d bytes" % (what, limit))
    return data


def read_serial_file(path: Any) -> str:
    """The Pi 5's adb address from its file: outside the repo (it holds a LAN address: it never enters the
    repo), a regular file, not through a link, of its owner's only (no group or other bit; the owner is not checked), one
    IPv4 HOST:PORT line (a final LF or none). Stop at `serial` naming no value."""
    if ota_manifest.inside(Path(path)):
        raise Stop("serial", "the serial file is inside the repo: it never enters the repo")
    try:
        fd = os.open(str(path), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except OSError as exc:
        raise Stop("serial", "the serial file cannot be opened as a regular file (%s)" % (exc.strerror or type(exc).__name__)) from None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise Stop("serial", "the serial file is not a regular file")
        if st.st_mode & 0o077:
            raise Stop("serial", "the serial file's mode is %04o: it must be its owner's only (0600)" % stat.S_IMODE(st.st_mode))
        data = os.read(fd, SERIAL_FILE_MAX + 1)
    finally:
        os.close(fd)
    text = data[:-1] if data.endswith(b"\n") else data
    try:
        serial = text.decode("ascii")
    except UnicodeDecodeError:
        serial = ""
    if len(data) > SERIAL_FILE_MAX or "\n" in serial or not serial_ok(serial):
        raise Stop("serial", "the serial file is not one IPv4 HOST:PORT line")
    return serial


def take_lock(state: Any) -> int:
    """ota-pi5.lock in the state directory, taken without waiting: the open descriptor, or Stop at `lock`."""
    import fcntl
    path = Path(state) / LOCK_FILE
    try:
        fd = os.open(str(path), os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0), 0o600)
    except OSError as exc:
        raise Stop("lock", "the lock %s cannot be opened as a regular file (%s)" % (LOCK_FILE, exc.strerror or type(exc).__name__)) from None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise Stop("lock", "the lock %s is not a regular file" % LOCK_FILE)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise Stop("lock", "another push holds the lock %s" % LOCK_FILE) from None
    except BaseException:
        os.close(fd)
        raise
    return fd


def remove_status(state: Any) -> None:
    """The earlier push's pi5-status.json removed (none left reads as no result recorded)."""
    try:
        os.unlink(str(Path(state) / STATUS_FILE))
    except FileNotFoundError:
        pass


def refuse_here(state: Any, wall: Callable[[], float], image_id: Optional[str], step: str, reason: str) -> str:
    """A push refused before it starts (the hook's two-companion case): the log line and pi5-status.json refused."""
    Log(Path(state), wall).quiet("refused", step=step, reason=reason)
    write_status(Path(state), image_id, None, "refused")
    return "refused"


def vhal_orin() -> Any:
    """sdv/aaos/vhal_orin, read only: its directory put on sys.path once, so it finds vhal_form, vhal_launch and
    adb_image beside it."""
    aaos = str(Path(__file__).resolve().parents[1] / "aaos")
    if aaos not in sys.path:
        sys.path.append(aaos)
    import vhal_orin as vo
    return vo


def source_once(factory: Callable[[], Any], log: Callable[..., None]) -> Callable[[], Any]:
    """The speed source made at the first read and kept; None (not parked) when it cannot be made, logged by kind."""
    held: List[Any] = []

    def now() -> Any:
        if not held:
            try:
                held.append(factory())
            except Exception as exc:  # noqa: BLE001 -- no source is not parked, logged by its kind only
                log("source-error", error=type(exc).__name__)
                return None
        return held[0]
    return now


class Push:
    """One push: the inputs, the runner, the clock; run() returns the result written to pi5-status.json. `given`, the
    statement's bytes and signature ota-lite verified, and `manifest`, its loaded manifest, replace the CLI's files;
    `lock_fd` is the hook's lock, handed in."""

    def __init__(self, a: argparse.Namespace, run: Runner, source_factory: Callable[[], Any], wall: Callable[[], float],
                 clock: Callable[[], float], sleep: Callable[[float], None], given: Optional[Tuple[bytes, bytes]] = None,
                 manifest: Optional[Dict[str, Any]] = None, lock_fd: Optional[int] = None) -> None:
        self.a, self.run_cmd = a, run
        self.wall, self.clock, self.sleep = wall, clock, sleep
        self.given, self.manifest, self.lock_fd = given, manifest, lock_fd
        self.state = Path(a.state)
        self.log = Log(self.state, wall)
        self.source_now = source_once(source_factory, self.log)
        self.docker: List[str] = list(a.docker)
        self.serial: Optional[str] = a.serial
        self.image_id: Optional[str] = None
        self.payload: Optional[str] = None
        self.parts: Dict[str, Any] = {}
        self.bodies: Dict[str, bytes] = {}
        self.step = "statement"
        self.activated = False

    # -- the runner, the scrub --

    def hide(self, text: str) -> str:
        """`text` with the serial and its address taken out."""
        if self.serial:
            for s in (self.serial, self.serial.rpartition(":")[0]):
                text = text.replace(s, "<serial>")
        return text

    def scrub(self, text: str) -> str:
        """The device verifier's refusal line as logged: its first line with the serial and its address taken out, shown
        only when it is the verifier's own form (`sdv-ota-verify: ` and lower-case words, no slash and no colon, so no
        fingerprint can pass); anything else, adb's own messages included, is not shown."""
        line = self.hide((text.strip().splitlines() or [""])[0])
        if _DEVICE_LINE.fullmatch(line) is None:
            return "(the device's message is not shown)"
        return line

    def adb(self, *args: str, timeout: float = ADB_CALL_S, data: Optional[bytes] = None) -> Tuple[int, str, str]:
        assert self.serial is not None
        return self.run_cmd([self.a.adb, "-s", self.serial] + list(args), timeout, data)

    def shell(self, cmd: str, timeout: float = ADB_CALL_S) -> Tuple[int, str, str]:
        return self.adb("shell", cmd, timeout=timeout)

    def connect(self) -> bool:
        assert self.serial is not None
        rc, out, _err = self.run_cmd([self.a.adb, "connect", self.serial], ADB_CALL_S, None)
        held = [p + self.serial for p in CONNECTED]
        return rc == 0 and any(ln.strip() in held for ln in out.splitlines())

    def vrun(self, argv: Sequence[str], timeout: float) -> Tuple[int, str]:
        """vhal_launch's Runner over this push's: no stdin, (exit status, stdout and stderr); _DOCKER expands to the
        docker prefix, and a docker call that fails answers its exit status only."""
        words = list(argv)
        docker = words[:1] == [_DOCKER]
        if docker:
            words = self.docker + words[1:]
        rc, out, err = self.run_cmd(words, timeout, None)
        if docker and rc != 0:                           # docker's own message never reaches a refusal
            return rc, "exit %d" % rc
        return rc, out + err

    def failed(self, step: str, reason: str) -> NoReturn:
        """A device call failed: unreachable when the device no longer answers `get-state` with device, else refused."""
        rc, out, _err = self.adb("get-state")
        raise Stop(step, reason, "refused" if rc == 0 and out.strip() == "device" else "unreachable")

    # -- the steps --

    def run(self) -> str:
        own_lock = self.lock_fd is None
        if own_lock:
            try:
                self.lock_fd = take_lock(self.state)
            except Stop as exc:
                self.log.quiet("refused", step=exc.step, reason=exc.reason)
                return "refused"
        try:
            return self._locked()
        finally:
            if own_lock and self.lock_fd is not None:
                os.close(self.lock_fd)
                self.lock_fd = None

    def _locked(self) -> str:
        remove_status(self.state)
        try:
            self.log("push", statement=os.path.basename(self.a.statement) if self.a.statement else "(handed over)")
            if self.serial is None:
                self.step = "serial"
                self.serial = read_serial_file(self.a.serial_file)
            self.own_checks()
            self.may_run()
            result = self.device()
        except Stop as exc:
            self.log.quiet("refused" if exc.result == "refused" else "unreachable", step=exc.step, reason=exc.reason)
            result = exc.result
        except Exception as exc:  # noqa: BLE001 -- after activate any error ends in a rollback
            if not (self.activated or isinstance(exc, OSError)):
                raise
            reason = "an error on the Orin (%s)" % type(exc).__name__
            if self.activated:
                result = self.rollback_after_error()
                self.log.quiet("error", step=self.step, reason=reason, result=result)
            else:
                result = "refused"
                self.log.quiet("refused", step=self.step, reason=reason)
        write_status(self.state, self.image_id, self.payload, result)
        self.log.quiet("status", image_id=self.image_id, payload=self.payload, result=result)
        return result

    def own_checks(self) -> None:
        a = self.a
        self.step = "statement"
        m = self.manifest
        if m is None:
            try:
                m = ota_manifest.load(a.manifest, a.host_role, a.arch)
            except ota_manifest.ManifestRefused as exc:
                raise Stop("statement", "the manifest is refused: %s" % exc) from None
        key = (m.get("ota") or {}).get("test_key")
        if key is None:
            raise Stop("statement", "the manifest pins no test key: the Pi 5 payload comes with a test statement only")
        if self.given is not None:
            data, sig = self.given                       # the bytes ota-lite verified: no path read again
        else:
            data = _read_small(Path(a.statement), release.MAX_BYTES, "statement file")
            sig = _read_small(Path(a.statement[:-len(".json")] + ".sig"), release.SIG_BYTES, "signature file")
        try:
            claimed = release.parse(data, "statement")
        except release.ReleaseRefused as exc:
            raise Stop("statement", str(exc)) from None
        if isinstance(claimed.get("image_id"), str) and ota_lite.image_id_ok(claimed["image_id"]):
            self.image_id = claimed["image_id"]
        if claimed.get("test") is not True:
            raise Stop("statement", "a release statement: the Pi 5 payload joins no release (OT.O6)")
        problem = release.openssl_problem(a.openssl)
        if problem is not None:
            raise Stop("statement", problem)
        now = datetime.datetime.fromtimestamp(self.wall(), tz=datetime.timezone.utc)
        try:
            st = release.verify(data, sig, ota_lite.expand(key["pub"], a.home), now, pin=key["pin"], allow_test=True,
                                openssl=a.openssl, workdir=str(self.state))
        except release.ReleaseRefused as exc:
            raise Stop("statement", str(exc)) from None
        self.log("statement", ok=True, image_id=st["image_id"], sequence=st["sequence"])
        self.step = "payload"
        try:
            self.payload, self.parts, files = pi5_payload.load(a.payload)
        except pi5_payload.PayloadRefused as exc:
            raise Stop("payload", str(exc)) from None
        if self.payload not in st["companions"]:
            raise Stop("payload", "the payload's digest is none of the statement's companions")
        self.bodies = {"statement.json": data, "statement.sig": sig}
        self.bodies.update(files)
        self.log("payload", ok=True, payload=self.payload, files=len(self.parts["files"]), rows=len(self.parts["vhal"]))

    def may_run(self) -> None:
        self.step = "may-run"
        try:
            ota_lite.gate_armed_and_parked(self.a.armed_marker, self.source_now, self.log)
        except ota_lite.Refused as exc:
            raise Stop(exc.step, exc.reason) from None
        if os.path.lexists(str(self.a.measurement_marker)):
            raise Stop("may-run", "a measurement session is marked")
        rc, out, _err = self.run_cmd(self.docker + ["ps", "-q", "--no-trunc", "--filter", "label=" + TAP_LABEL], QUERY_S, None)
        if rc != 0:
            raise Stop("may-run", "docker ps failed (exit %d): whether the bridge's sink runs cannot be read" % rc)
        if out.split():
            raise Stop("may-run", "the bridge's sink is not idle: a running container labelled %s" % TAP_LABEL)
        pid = sink_process(self.a.proc)
        if pid is not None:
            raise Stop("may-run", "the bridge's sink is not idle: a %s process (pid %d)" % (SINK_NAME, pid))
        self.log("may-run", ok=True)

    def server_and_route(self) -> None:
        """Before any adb call: the bridge's adb server container running from the adb image's pinned ID, a wired on-link
        route to the serial's address, nothing on 5037 beyond loopback (vhal_orin's checks, read only)."""
        vo = vhal_orin()
        assert self.serial is not None
        try:
            found = vo.find_server(self.vrun, _DOCKER)
            if found is None or found[1] != "running":
                raise Stop("device", "no adb server container is running (%s): it is started apart from the push" % vo.ADB_NAME,
                           "unreachable")
            try:
                pinned = vo.ai.image_pin()["id"]
            except vo.ai.PinError:
                raise Stop("device", "the adb image's pin is unset or out of its form (adb_image.json): the server found "
                                     "cannot be checked") from None
            if found[2] != pinned:
                raise Stop("device", "the adb server found running is not the pinned adb image (%s)" % vo.ADB_NAME)
            vo.route_device(self.vrun, self.a.ip, self.serial.rpartition(":")[0], self.a.sys_net)
            vo.check_loopback_only(self.a.proc)
        except vo.LaunchRefused as exc:
            raise Stop("device", self.hide(str(exc))) from None
        self.log("server", ok=True)

    def device(self) -> str:
        self.step = "device"
        self.server_and_route()
        if not self.connect():
            raise Stop("device", "adb connect did not answer the serial connected", "unreachable")
        rc, out, _err = self.adb("get-state")
        if rc != 0 or out.strip() != "device":
            raise Stop("device", "adb get-state did not answer device (exit %d)" % rc, "unreachable")
        self.adb("root")
        for i in range(ROOT_CONNECT_TRIES):
            if i:
                self.sleep(ROOT_CONNECT_GAP_S)
            if self.connect():
                break
        self.adb("wait-for-device", timeout=ROOT_WAIT_S)
        rc, out, _err = self.shell("id -u")
        if rc != 0:
            raise Stop("device", "adb shell did not answer (exit %d)" % rc, "unreachable")
        if out.strip() != "0":
            raise Stop("device", "the device's adb shell is not root")
        self.log("device", ok=True)
        self.step = "slot"
        self.wait_exec("the launcher named no slot it ran within %d s: its start since the boot or its last restart "
                       "has not reached its exec" % CONFIRM_S)                  # before the pending query
        self.clear_pending()
        slot = self.inactive_slot()
        self.step = "push"
        self.push_slot(slot)
        self.step = "verify"
        self.verify_slot(slot)
        self.step = "activate"
        rc, _out, err = self.shell("%s activate %s %s" % (VERIFIER, slot, FINGERPRINT))
        if rc != 0:
            why = "the device's verifier refused to activate (exit %d): %s" % (rc, self.scrub(err))
            rb, _out, _err = self.shell(VERIFIER + " rollback")
            self.log("rollback", ok=rb == 0, after="activate")
            self.failed("activate", why)
        self.activated = True
        self.log("activate", slot=slot)
        self.step = "confirm"
        if self.restart(reset=True) and self.confirmed(slot):
            rc, _out, _err = self.shell(VERIFIER + " confirm")
            if rc == 0:
                self.log("confirm", ok=True)
                return "applied"
            self.log("confirm", ok=False, reason="sdv-ota-verify confirm failed (exit %d)" % rc)
        return self.rollback()

    def clear_pending(self) -> None:
        """A `pending` left by an earlier push is rolled back (and the launcher restarted) before any slot is chosen."""
        rc, out, _err = self.shell(PENDING_QUERY)
        if rc != 0:
            self.failed("slot", "whether a trial is pending could not be read (exit %d)" % rc)
        if out.strip() == "none":
            return
        if out.strip() != "pending":
            raise Stop("slot", "the device's answer on a pending trial is neither pending nor none")
        rc, _out, _err = self.shell(VERIFIER + " rollback")
        if rc != 0:
            self.failed("slot", "an earlier trial is pending and could not be rolled back (exit %d)" % rc)
        rc, _out, _err = self.shell("setprop %s none" % SLOT_PROP)
        if rc != 0:
            self.failed("slot", "the ran-slot property could not be reset (exit %d)" % rc)
        if not self.restart(reset=False):
            self.failed("slot", "the launcher could not be restarted after an earlier trial was rolled back")
        self.wait_exec()
        self.log("slot", pending="rolled-back")

    def wait_exec(self, why: str = "the launcher named no slot it ran within %d s of its restart" % CONFIRM_S) -> None:
        """Until the launcher names the slot it exec'd (vendor.sdv.ota_slot a slot or `vendor`, not `none` or unset):
        that start is then past its pending check, so it never takes the `pending` activate writes for its own trial.
        Read on every push before the pending query (a start may still be to come after the boot, or after an earlier
        push's closing restart) and again after clear_pending's restart. Polled every CONFIRM_POLL_S within
        CONFIRM_S; else failed at `slot` with `why`, nothing pushed."""
        start = self.clock()
        while True:
            rc, out, _err = self.shell("getprop " + SLOT_PROP)
            if rc == 0 and out.strip() in SLOTS + ("vendor",):
                return
            if self.clock() - start >= CONFIRM_S:
                self.failed("slot", why)
            self.sleep(CONFIRM_POLL_S)

    def inactive_slot(self) -> str:
        rc, out, _err = self.shell("readlink %s/current || echo none" % DEVICE_ROOT)
        if rc != 0:
            raise Stop("slot", "the current link could not be read (exit %d)" % rc, "unreachable")
        cur = out.strip()
        if cur == "none":
            slot = "a"
        elif cur in SLOTS:
            slot = "b" if cur == "a" else "a"
        else:
            raise Stop("slot", "the device's current link names no slot")
        self.log("slot", current=None if cur == "none" else cur, slot=slot)
        return slot

    def push_slot(self, slot: str) -> None:
        d = "%s/%s" % (DEVICE_ROOT, slot)
        rc, out, _err = self.shell("readlink %s/previous || echo none" % DEVICE_ROOT)
        if rc != 0:
            self.failed("push", "the previous link could not be read (exit %d)" % rc)
        if out.strip() == slot:                          # never a previous naming a refilled, unconfirmed slot
            rc, _out, _err = self.shell("rm -f %s/previous && sync" % DEVICE_ROOT)
            if rc != 0:
                self.failed("push", "the previous link naming the slot could not be removed (exit %d)" % rc)
            self.log("previous", dropped=slot)
        rc, _out, _err = self.shell("rm -rf %s && mkdir -p %s" % (d, d))
        if rc != 0:
            self.failed("push", "the slot could not be emptied (exit %d)" % rc)
        names = ["statement.json", "statement.sig", pi5_payload.LIST_NAME] + [n for _h, n in self.parts["files"]]
        for name in names:
            rc, _out, _err = self.adb("shell", "-T", "cat > %s/%s" % (d, name), timeout=ADB_PUSH_S, data=self.bodies[name])
            if rc != 0:
                self.failed("push", "the write of %s failed (exit %d)" % (name, rc))
        self.log("pushed", slot=slot, files=len(names))

    def verify_slot(self, slot: str) -> None:
        rc, out, err = self.shell("%s verify %s %s" % (VERIFIER, slot, FINGERPRINT))
        if rc != 0:
            raise Stop("verify", "the device's verifier refused (exit %d): %s" % (rc, self.scrub(err)))
        rows = out.split()
        if rows != self.parts["vhal"] or any(_VHAL.fullmatch(r) is None for r in rows):
            raise Stop("verify", "the device's verifier printed other rows than the payload lists")
        for row in rows:
            if not self.answers(row):
                raise Stop("vhal", "row %s does not answer a get" % row)
        self.log("verify", ok=True, slot=slot, rows=len(rows))

    def answers(self, row: str) -> bool:
        rc, out, _err = self.shell("cmd car_service get-property-value " + row)
        return rc == 0 and "Value: " in out

    def restart(self, reset: bool, log: Optional[Callable[..., None]] = None) -> bool:
        note = log or self.log
        if reset:
            rc, _out, _err = self.shell("setprop %s 0" % MARKER)
            if rc != 0:
                note("restart", ok=False, reason="the marker could not be reset (exit %d)" % rc)
                return False
        rc, _out, _err = self.shell("setprop ctl.restart " + SERVICE)
        note("restart", ok=rc == 0)
        return rc == 0

    def confirmed(self, slot: str) -> bool:
        """The confirmation rule: `trial` exists, the marker reads 1, vendor.sdv.ota_slot names `slot`, and
        car_service answers a get of the first listed row."""
        rows = self.parts["vhal"]
        start = self.clock()
        while True:
            rc, out, _err = self.shell(TRIAL_QUERY)
            if rc == 0 and out.split() == ["1", slot] and (not rows or self.answers(rows[0])):
                return True
            if self.clock() - start >= CONFIRM_S:
                self.log("confirm", ok=False, reason="no confirmation within %d s" % CONFIRM_S)
                return False
            self.sleep(CONFIRM_POLL_S)

    def rollback(self, log: Optional[Callable[..., None]] = None) -> str:
        note = log or self.log
        rc, _out, _err = self.shell(VERIFIER + " rollback")
        if rc != 0:
            raise Stop("rollback", "the rollback could not be made (exit %d): the launcher rolls the unconfirmed trial back "
                                   "at its next start" % rc, "unreachable")
        note("rollback", ok=True)
        rc, _out, _err = self.shell("setprop %s none" % SLOT_PROP)        # the next push waits for this start
        if rc != 0:
            note("slot", ok=False, reason="the ran-slot property could not be reset before the restart (exit %d)" % rc)
        if not self.restart(reset=False, log=note):
            raise Stop("rollback", "the launcher could not be restarted after the rollback: it runs the rolled-back slot at "
                                   "its next start", "unreachable")
        return "rolled-back"

    def rollback_after_error(self) -> str:
        """After an error on the Orin past activate: the rollback, logged quietly; its result."""
        try:
            return self.rollback(log=self.log.quiet)
        except Stop as exc:
            return exc.result
        except OSError:
            return "unreachable"


def sink_process(proc: Any) -> Optional[int]:
    """The pid of a process with a vhal_sink.py argument (its base name) in the /proc at `proc`, or None; a process table
    that cannot be read refuses (Stop at may-run)."""
    root = Path(proc)
    try:
        entries: List[Path] = sorted(root.iterdir(), key=lambda p: p.name)
    except OSError:
        raise Stop("may-run", "the process table cannot be read: whether the bridge's sink runs is not known") from None
    for d in entries:
        if not d.name.isdigit() or int(d.name) == os.getpid():
            continue
        try:
            raw = (d / "cmdline").read_bytes()
        except OSError:
            continue
        if any(os.path.basename(w.decode("utf-8", "replace")) == SINK_NAME for w in raw.split(b"\0") if w):
            return int(d.name)
    return None


def push_verified(statement: bytes, signature: bytes, payload_dir: str, section: Dict[str, Any], manifest: Dict[str, Any],
                  state: Any, *, lock_fd: Optional[int] = None, armed_marker: Any = ota_lite.OTA_ARMED_MARKER,
                  measurement_marker: Any = ota_lite.MEASUREMENT_MARKER, source_factory: Callable[[], Any],
                  docker: Sequence[str] = ("docker",), proc: Any = "/proc", ip: str = "ip", sys_net: Any = "/sys/class/net",
                  openssl: str = "openssl", home: Optional[str] = None, run: Optional[Runner] = None,
                  wall: Callable[[], float] = time.time, clock: Callable[[], float] = time.monotonic,
                  sleep: Callable[[float], None] = time.sleep) -> str:
    """ota-lite's hook's push: the statement's bytes and signature ota-lite verified, the payload
    directory, the manifest's `pi5` section (its serial file and adb) and the loaded manifest; the result written to
    pi5-status.json. The same checks as the CLI's push, run on the bytes handed in; `lock_fd` is the hook's lock."""
    h = home if home is not None else os.path.expanduser("~")
    a = argparse.Namespace(statement=None, payload=payload_dir, serial=None,
                           serial_file=ota_lite.expand(section["serial_file"], h), adb=ota_lite.expand(section["adb"], h),
                           state=str(state), manifest=None, host_role=manifest["host_role"], arch=manifest["arch"],
                           armed_marker=str(armed_marker), measurement_marker=str(measurement_marker), docker=list(docker),
                           proc=proc, ip=ip, sys_net=sys_net, openssl=openssl, home=h)
    return Push(a, run or default_runner, source_factory, wall, clock, sleep, given=(statement, signature), manifest=manifest,
                lock_fd=lock_fd).run()


def build_parser() -> argparse.ArgumentParser:
    p = _Parser(prog="ota_pi5.py", description="the Orin's push of the Pi 5's payload", allow_abbrev=False)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("push", help="verify, push, activate and confirm one payload on the Pi 5", allow_abbrev=False)
    s.add_argument("--statement", required=True, help="the test statement's <name>.json; its <name>.sig beside it")
    s.add_argument("--payload", required=True, help="the payload directory (pi5_payload.py)")
    who = s.add_mutually_exclusive_group(required=True)
    who.add_argument("--serial", default=None, help="the Pi 5's adb address, IPv4 HOST:PORT (never written anywhere)")
    who.add_argument("--serial-file", default=None,
                     help="a file of its owner's only (0600), outside the repo, of one IPv4 HOST:PORT line (the `pi5` section's)")
    s.add_argument("--adb", required=True, help="the adb to run: the bridge's orin-adb on the Orin")
    s.add_argument("--state", required=True, help="the directory of pi5-status.json and the log: exists, outside the repo")
    s.add_argument("--manifest", required=True, help="the host's manifest, whose `ota` section pins the test key")
    s.add_argument("--host-role", default="orin", help="the manifest's host_role (default orin)")
    s.add_argument("--arch", default="arm64", help="the manifest's arch (default arm64)")
    s.add_argument("--armed-marker", default=ota_lite.OTA_ARMED_MARKER, help="the ota-armed marker")
    s.add_argument("--measurement-marker", default=ota_lite.MEASUREMENT_MARKER,
                   help="present while a measurement session runs: the push refuses (ota-lite's)")
    s.add_argument("--kuksa", default=ota_lite.KUKSA_ADDRESS, help="the databroker the speed leaf is read from")
    s.add_argument("--docker", default="docker", help="the docker command (shlex-split) for the tap's and the adb server's container")
    s.add_argument("--proc", default="/proc", help="where processes and the TCP listeners are read")
    s.add_argument("--ip", default="ip", help="the ip whose `-j route get` names the route to the Pi 5")
    s.add_argument("--sys-net", default="/sys/class/net", help="where the route's interface is looked up")
    s.add_argument("--openssl", default="openssl", help="the openssl release.py runs")
    s.add_argument("--home", default=None, help="what a manifest path's ~/ stands for (default the login's home)")
    return p


def _args(argv: Optional[Sequence[str]]) -> argparse.Namespace:
    try:
        a = build_parser().parse_args(argv)
    except SystemExit as exc:
        raise Usage("" if exc.code == 0 else "see --help") from None
    if a.serial is not None and not serial_ok(a.serial):
        raise Usage("--serial is not an IPv4 HOST:PORT")
    try:
        docker = shlex.split(a.docker)
    except ValueError:
        docker = []
    if not docker:
        raise Usage("--docker does not split into a command")
    if not a.statement.endswith(".json"):
        raise Usage("--statement names no <name>.json")
    problems = ota_lite.state_dir_problems(a.state)
    if problems:
        raise Usage("--state: " + "; ".join(problems))
    if a.home is None:
        a.home = os.path.expanduser("~")
    a.docker = docker
    return a


def main(argv: Optional[Sequence[str]] = None, run: Optional[Runner] = None,
         source_factory: Optional[Callable[[], Any]] = None, wall: Callable[[], float] = time.time,
         clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep) -> int:
    try:
        a = _args(argv)
    except Usage as exc:
        if str(exc):
            print("ota_pi5: usage: %s" % exc, file=sys.stderr)
        return 2
    factory = source_factory if source_factory is not None else (lambda: ota_lite.kuksa_source(a.kuksa))
    try:
        result = Push(a, run or default_runner, factory, wall, clock, sleep).run()
    except OSError as exc:
        print("ota_pi5: the status could not be written (%s): no result is recorded" % type(exc).__name__, file=sys.stderr)
        return 1
    print("ota_pi5: %s" % result)
    return 0 if result == "applied" else 1


if __name__ == "__main__":
    sys.exit(main())
