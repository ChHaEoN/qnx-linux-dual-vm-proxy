"""release.py -- the release statement: its format, canonical encoding, Ed25519 signature and check (sdv/ota).

Standard library and the openssl CLI only (OpenSSL >= 3.0: 1.1.1's pkeyutl has no -rawin and signs no Ed25519), so
ota-lite can call it on the Orin with no package beyond what it already has. openssl is always called with an argument
list, never a shell. Every refusal is ReleaseRefused, an openssl that cannot run and a `now` with no time zone included.

WHAT IT HOLDS (release.schema.json beside this file)
  canonical(v)   the one encoding that is signed and verified: keys sorted, no space, ASCII with \\u escapes, no float
                 (a float has more than one spelling), no trailing newline.
  parse(data)    UTF-8 JSON, one object, no duplicate key (a reader that keeps the last duplicate would see another
                 value than the signer did), at most MAX_BYTES.
  statement_problems / gate_record_problems
                 the schema (statement, or $defs/gate_record) through ota_manifest's draft 2020-12 validator, then the
                 three checks the schema cannot express: not_after a real UTC date and time; compat.ota_lite_min at
                 least FIELDS_MIN when the statement uses what FIELDS_MIN's ota-lite was the first to read
                 (`information`, `rxswin`, a host_role other than orin); and the canonical encoding within MAX_BYTES,
                 which every reader refuses past it.
  gate_problems  the cloud gate: the record says PASS, for exactly the statement's image_id, and is the
                 record and run the statement's cloud_gate names.
  key_problems   the signing key's file: outside the repo and outside any git work tree, a regular file and no link,
                 no group or other bit (POSIX) or no ACL entry that lets in anyone but this user, SYSTEM and
                 Administrators (Windows; the entries are read, never the key), and a release key never under a
                 temp directory.
  verify         what ota-lite calls on a pulled statement, first refusal wins: `now` with a time zone, the
                 size, the signature's length, the key being Ed25519 and the pinned key (the pin is required), the
                 signature over the bytes as they came, then the parse, the bytes being canonical, the schema, `test`
                 only where allowed, and not_after still ahead.
  key_pin        "sha256:" and the hex sha256 of the public key's DER (SubjectPublicKeyInfo, 44 bytes for Ed25519):
                 the value a manifest pins (the manifest's field).
  openssl_problem why this openssl cannot do Ed25519 with -rawin: ota-lite calls it before verify, so an old openssl is
                 named as such instead of every good statement failing its signature.

Nothing here makes a key: the owner makes the release key by hand (README), tests make theirs in pytest's tmp dir.

Does not demonstrate: that a signed image runs or passed anything but the gate record it names, that the key on the
PC is safe, any compatibility check (ota-lite compares compat with the board), or any secure OTA property beyond a
signature check. No secure boot, no hardware root of trust: the keys are files on hosts.
"""
from __future__ import annotations

import base64
import datetime
import hashlib
import json
import os
import re
import stat
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import ota_manifest

REPO = ota_manifest.REPO
SCHEMA_FILE = Path(__file__).resolve().with_name("release.schema.json")
STATEMENT_ID = "sdv-ota-release/1"
GATE_ID = "sdv-ota-gate/1"
PASS = "PASS"
MAX_BYTES = 4096                    # a design bound: the fixture statement is a fraction of it
SIG_BYTES = 64                      # an Ed25519 signature
SEQUENCE_MAX = 2 ** 53 - 1          # the largest integer every JSON reader holds exactly
OPENSSL_TIMEOUT_S = 60
TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
NEW_FIELDS = ("information", "rxswin")      # an ota-lite before FIELDS_MIN refuses a statement that carries one
FIELDS_MIN = "1.2.0"
COMPANION_GATES_MIN = "1.3.0"               # the first ota-lite that reads `companion_gates`
ED25519_SPKI_PREFIX = bytes.fromhex("302a300506032b6570032100")   # RFC 8410's SubjectPublicKeyInfo head for Ed25519

_DACL = re.compile(r"D:[A-Z]*((?:\([^()]*\))+)")       # SDDL: the flags, then every entry; "no access control" has none
_SID = re.compile(r"S-1-[0-9-]+")
_VERSION = re.compile(r"OpenSSL (\d+)\.(\d+)\.(\d+)")


class ReleaseRefused(ValueError):
    """A statement, a gate record, a key or a signature fails a check: nothing is signed, written or accepted."""

    def __init__(self, problems: List[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = list(problems)


class CannotCheck(ReleaseRefused):
    """The check itself could not be made here (openssl, the key's file, a full disk): it says nothing about the statement."""


class _Duplicate(Exception):
    pass


def _no_duplicates(pairs: List[Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for k, v in pairs:
        if k in out:
            raise _Duplicate()
        out[k] = v
    return out


def _no_float(value: Any) -> None:
    if isinstance(value, float):
        raise ReleaseRefused(["a float has no canonical encoding"])
    if isinstance(value, dict):
        for v in value.values():
            _no_float(v)
    elif isinstance(value, list):
        for v in value:
            _no_float(v)


def canonical(value: Any) -> bytes:
    """The canonical encoding: sorted keys, compact, ASCII, no float, no trailing newline."""
    _no_float(value)
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode("ascii")


def parse(data: bytes, what: str) -> Dict[str, Any]:
    """The JSON object in `data`, or ReleaseRefused naming `what` and the rule."""
    if len(data) > MAX_BYTES:
        raise ReleaseRefused(["the %s is over %d bytes" % (what, MAX_BYTES)])
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise ReleaseRefused(["the %s is not UTF-8" % what]) from None
    try:
        value = json.loads(text, object_pairs_hook=_no_duplicates)
    except _Duplicate:
        raise ReleaseRefused(["the %s holds a duplicate key" % what]) from None
    except (ValueError, RecursionError):             # no JSON; or JSON nested deeper than the reader goes
        raise ReleaseRefused(["the %s is not JSON" % what]) from None
    if not isinstance(value, dict):
        raise ReleaseRefused(["the %s is not one JSON object" % what])
    return value


def load_schema() -> Dict[str, Any]:
    return json.loads(SCHEMA_FILE.read_text(encoding="utf-8"))


def parse_time(text: str) -> datetime.datetime:
    return datetime.datetime.strptime(text, TIME_FORMAT).replace(tzinfo=datetime.timezone.utc)


def _version(text: str) -> Tuple[int, ...]:
    return tuple(int(n) for n in text.split("."))


def statement_problems(st: Any) -> List[str]:
    """Every reason the statement is outside the format: [] when it is in it."""
    problems = ota_manifest.validate(load_schema(), st)
    if problems:
        return problems
    try:
        parse_time(st["not_after"])
    except ValueError:
        return ["/not_after: not a real UTC date and time"]
    if (any(k in st for k in NEW_FIELDS) or st["host_role"] != "orin") and _version(st["compat"]["ota_lite_min"]) < _version(FIELDS_MIN):
        return ["/compat/ota_lite_min: below %s, the first ota-lite that reads %s and a host_role other than orin"
                % (FIELDS_MIN, ", ".join(NEW_FIELDS))]
    gated = [g["companion"] for g in st.get("companion_gates", [])]
    if "test" not in st and sorted(gated) != sorted(st["companions"]):
        return ["/companion_gates: a release names one gate for each of its companions, and none beside"]
    if gated and _version(st["compat"]["ota_lite_min"]) < _version(COMPANION_GATES_MIN):
        return ["/compat/ota_lite_min: below %s, the first ota-lite that reads companion_gates" % COMPANION_GATES_MIN]
    if len(canonical(st)) > MAX_BYTES:
        return ["/: over %d bytes in its canonical encoding, which every reader refuses: shorten the information or the rxswin list" % MAX_BYTES]
    return []


def gate_record_problems(gate: Any, form: str = "gate_record") -> List[str]:
    """Every reason the gate record is outside its format: [] when it is in it."""
    schema = load_schema()
    return ota_manifest.validate({"$ref": "#/$defs/" + form}, gate, root=schema)


def load_gate(path: Any, form: str = "gate_record") -> Dict[str, Any]:
    """The gate record at `path`, in its format (`payload_gate_record`: a companion's), or ReleaseRefused."""
    try:
        with open(str(path), "rb") as f:
            data = f.read(MAX_BYTES + 1)
    except OSError as exc:
        raise ReleaseRefused(["the gate record cannot be read (%s)" % (exc.strerror or type(exc).__name__)]) from None
    gate = parse(data, "gate record")
    problems = gate_record_problems(gate, form)
    if problems:
        raise ReleaseRefused(["the gate record is outside its format: " + ", ".join(problems)])
    return gate


def gate_problems(st: Dict[str, Any], gate: Dict[str, Any]) -> List[str]:
    """Why the gate record does not pass this statement: [] only for a PASS for exactly its image_id, record and run."""
    problems: List[str] = []
    named = st.get("cloud_gate") or {}
    if gate.get("verdict") != PASS:
        problems.append("the gate record's verdict is not PASS")
    if gate.get("image_id") != st.get("image_id"):
        problems.append("the gate record is for another image_id")
    if gate.get("record") != named.get("record"):
        problems.append("the gate record is not the record the statement's cloud_gate names")
    if gate.get("run_id") != named.get("run_id"):
        problems.append("the gate record's run id is not the one the statement's cloud_gate names")
    return problems


def companion_gate_problems(st: Dict[str, Any], gates: List[Dict[str, Any]]) -> List[str]:
    """Why these payload gate records do not pass the statement's companions: [] only for one PASS each, for exactly the companion,
    record and run the statement names, and no record left over."""
    want = {(g["companion"], g["record"], g["run_id"]) for g in st.get("companion_gates", [])}
    have = [(g["payload"], g["record"], g["run_id"]) for g in gates]
    problems: List[str] = []
    if any(g["verdict"] != PASS for g in gates):
        problems.append("a payload gate record's verdict is not PASS")
    if want - set(have):
        problems.append("a companion has no payload gate record for the payload, record and run id the statement names")
    if set(have) - want or len(set(have)) != len(have):
        problems.append("a payload gate record is for no companion of the statement, or is given twice")
    return problems


def expired(st: Dict[str, Any], now: datetime.datetime) -> bool:
    """Whether `now` (timezone-aware) is at or after the statement's not_after."""
    return now >= parse_time(st["not_after"])


def aware(now: Any) -> None:
    """ReleaseRefused unless `now` is a datetime with a time zone (a naive one cannot be compared with not_after)."""
    if not isinstance(now, datetime.datetime) or now.utcoffset() is None:
        raise ReleaseRefused(["now carries no time zone"])


# --- the key's file --------------------------------------------------------------------------------------------------

def temp_roots() -> List[Path]:
    """The temp directories a release key never lies under: the system's and every one the environment names."""
    roots = [tempfile.gettempdir()] + [os.environ[v] for v in ("TMPDIR", "TEMP", "TMP") if os.environ.get(v)]
    return [Path(r).resolve() for r in roots]


def in_work_tree(path: Any) -> bool:
    """Whether the real path of `path`, or a directory above it, holds a `.git` entry: any checkout or worktree of any
    repo, this one's others included, not only this checkout."""
    real = Path(path).expanduser().resolve()
    return any(os.path.lexists(str(d / ".git")) for d in [real] + list(real.parents))


def acl_problem(acl: str, own_sid: str) -> Optional[str]:
    """Why a file whose access list is `acl` (SDDL, its D: part) may not hold the key, or None: an entry that allows
    anything to anyone but `own_sid`, SYSTEM and Administrators (an OWNER RIGHTS entry gives nothing new: a file's owner can
    change its list in any case). A list not in the expected form is refused."""
    m = _DACL.fullmatch(acl.strip())
    if m is None or not _SID.fullmatch(own_sid):
        return "the key's access list cannot be read"
    for ace in re.findall(r"\(([^()]*)\)", m.group(1)):
        fields = ace.split(";")
        if len(fields) != 6:
            return "the key's access list cannot be read"
        if fields[0] != "D" and fields[5] not in ("SY", "BA", "OW", own_sid):
            return "the key's access list lets in another account than this user, SYSTEM and Administrators"
    return None


def _windows_tool(argv: List[str]) -> "subprocess.CompletedProcess[bytes]":
    exe = os.path.join(os.environ.get("SystemRoot", "C:\\Windows"), "System32", argv[0])     # not Git's whoami
    return subprocess.run([exe] + argv[1:], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          timeout=OPENSSL_TIMEOUT_S, check=True)


def _acl_of(path: Path) -> str:
    """The file's access list as SDDL, by `icacls FILE /save`: accounts as SIDs, so no localised name. It reads the
    security descriptor, never the file."""
    with tempfile.TemporaryDirectory(prefix="sdv-acl-") as d:
        out = os.path.join(d, "acl")
        _windows_tool(["icacls.exe", str(path), "/save", out, "/q"])
        with open(out, "rb") as f:
            lines = f.read().decode("utf-16-le").lstrip("\ufeff").splitlines()
    return lines[1] if len(lines) == 2 else ""


def _own_sid() -> str:
    text = _windows_tool(["whoami.exe", "/user", "/fo", "csv", "/nh"]).stdout.decode("ascii", "replace")
    return text.strip().rsplit(",", 1)[-1].strip('"')


def key_problems(path: Any, test: bool) -> List[str]:
    """Why the private key's file may not be used: [] when it may. `test` lifts the temp rule only."""
    p = Path(path).expanduser()
    if ota_manifest.inside(p, REPO):
        return ["the key %s is inside the repo: a key never enters the repo" % p.name]
    if in_work_tree(p):
        return ["the key %s lies inside a git work tree: a key never enters a repo" % p.name]
    try:
        st = os.lstat(str(p))
    except OSError as exc:
        return ["the key cannot be read (%s)" % (exc.strerror or type(exc).__name__)]
    if stat.S_ISLNK(st.st_mode):
        return ["the key's path is a symbolic link"]
    if not stat.S_ISREG(st.st_mode):
        return ["the key's path is not a regular file"]
    if os.name == "posix" and st.st_mode & 0o077:
        return ["the key is readable or writable by group or others (chmod 600)"]
    if os.name == "nt":
        try:
            problem = acl_problem(_acl_of(p), _own_sid())
        except (OSError, subprocess.SubprocessError, UnicodeError):
            problem = "the key's access list cannot be read"
        if problem:
            return [problem + " (README: the icacls line)"]
    real = p.resolve()
    if not test and any(real == r or r in real.parents for r in temp_roots()):
        return ["the release key lies under a temp directory: it is kept in a directory of the owner's outside the repo"]
    return []


# --- openssl ---------------------------------------------------------------------------------------------------------

def _run(argv: List[str], data: Optional[bytes] = None, cwd: Optional[str] = None) -> "subprocess.CompletedProcess[bytes]":
    """One openssl call with an argument list and no shell; ReleaseRefused when it cannot start."""
    try:
        return subprocess.run(argv, input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=OPENSSL_TIMEOUT_S, cwd=cwd)
    except FileNotFoundError:
        raise CannotCheck(["openssl is not found"]) from None
    except subprocess.TimeoutExpired:
        raise CannotCheck(["openssl did not answer within %d s" % OPENSSL_TIMEOUT_S]) from None
    except OSError as exc:
        raise CannotCheck(["openssl cannot be run (%s)" % (exc.strerror or type(exc).__name__)]) from None


def openssl_problem(openssl: str = "openssl") -> Optional[str]:
    """Why this openssl cannot sign or verify Ed25519 with -rawin, or None when it can."""
    try:
        version = _run([openssl, "version"])
    except ReleaseRefused as exc:
        return str(exc)
    text = version.stdout.decode("ascii", "replace")
    m = _VERSION.match(text)
    if version.returncode != 0 or m is None:
        return "openssl is not OpenSSL (%s): Ed25519 with -rawin needs OpenSSL >= 3.0" % (text.split(" ")[0] or "no answer")
    if tuple(int(g) for g in m.groups()) < (3, 0, 0):
        return "openssl is older than 3.0: Ed25519 with -rawin needs OpenSSL >= 3.0"
    listed = _run([openssl, "list", "-public-key-algorithms"])
    if listed.returncode != 0 or b"ED25519" not in listed.stdout.upper():
        return "openssl lists no Ed25519"
    return None


def public_key_der(key: Any, private: bool = False, openssl: str = "openssl") -> bytes:
    """The Ed25519 public key's DER from a private key's or a public key's PEM file, or ReleaseRefused."""
    argv = [openssl, "pkey", "-in", str(key), "-pubout", "-outform", "DER"]
    if not private:
        argv[2:2] = ["-pubin"]
    done = _run(argv)
    der = done.stdout
    if done.returncode != 0:
        raise CannotCheck(["openssl cannot read the key"])
    if len(der) != len(ED25519_SPKI_PREFIX) + 32 or not der.startswith(ED25519_SPKI_PREFIX):
        raise CannotCheck(["the key is not an Ed25519 key"])
    return der


def key_pin(key: Any, private: bool = False, openssl: str = "openssl") -> str:
    """'sha256:' and the hex sha256 of the public key's DER."""
    return "sha256:" + hashlib.sha256(public_key_der(key, private, openssl)).hexdigest()


def _put(d: str, name: str, data: bytes) -> str:
    path = os.path.join(d, name)
    with open(path, "wb") as f:
        f.write(data)
    return path


def _no_temp(exc: OSError) -> ReleaseRefused:
    return CannotCheck(["no temp directory for the message (%s)" % (exc.strerror or type(exc).__name__)])


def sign_bytes(message: bytes, key: Any, openssl: str = "openssl", workdir: Optional[str] = None) -> bytes:
    """The Ed25519 signature of `message` under the private key at `key` (pkeyutl -rawin).

    The message goes in a file of a private temp directory under `workdir` (the system's temp directory when None),
    removed after: openssl 3's one-shot Ed25519 reads no stdin ("unable to determine file size"). Only the
    statement's bytes and its signature are ever written there, never a key."""
    try:
        with tempfile.TemporaryDirectory(prefix="sdv-ota-", dir=workdir) as d:
            msg = _put(d, "statement.json", message)
            done = _run([openssl, "pkeyutl", "-sign", "-inkey", str(key), "-rawin", "-in", msg])
    except OSError as exc:
        raise _no_temp(exc) from None
    if done.returncode != 0 or len(done.stdout) != SIG_BYTES:
        raise ReleaseRefused(["openssl did not sign (%d bytes back)" % len(done.stdout)])
    return done.stdout


def verify_signature(message: bytes, signature: bytes, key: Any, private: bool = False, openssl: str = "openssl",
                     workdir: Optional[str] = None) -> bool:
    """Whether `signature` is an Ed25519 signature of `message` under the key at `key` (public, or private's half).
    The two go through a private temp directory under `workdir`, as in sign_bytes."""
    if len(signature) != SIG_BYTES:
        return False
    try:
        with tempfile.TemporaryDirectory(prefix="sdv-ota-", dir=workdir) as d:
            argv = [openssl, "pkeyutl", "-verify", "-inkey", str(key), "-rawin", "-in", _put(d, "statement.json", message),
                    "-sigfile", _put(d, "statement.sig", signature)]
            if not private:
                argv[3:3] = ["-pubin"]
            done = _run(argv)
    except OSError as exc:
        raise _no_temp(exc) from None
    return done.returncode == 0 and b"Signature Verified Successfully" in done.stdout


def verify(data: bytes, signature: bytes, public_key: Any, now: datetime.datetime, pin: str, allow_test: bool = False,
           openssl: str = "openssl", workdir: Optional[str] = None) -> Dict[str, Any]:
    """The statement in `data` when every check passes, else ReleaseRefused naming the first that fails.

    `now` is timezone-aware; a naive one is refused. `pin` is required: the board's admission rule always pins.
    `allow_test` is for a test key's pin only: ota-lite never passes allow_test=True together with the release key's pin.
    The signer holds the other half (the release key signs no test statement), but a verifier that allows test
    statements under the release pin would be the one place a statement that skipped the gate could pass.
    `workdir` is where the message's temp directory goes (ota-lite may name its state directory)."""
    aware(now)
    if len(data) > MAX_BYTES:
        raise ReleaseRefused(["the statement is over %d bytes" % MAX_BYTES])
    if len(signature) != SIG_BYTES:
        raise ReleaseRefused(["the signature is not %d bytes" % SIG_BYTES])
    der = public_key_der(public_key, openssl=openssl)
    if "sha256:" + hashlib.sha256(der).hexdigest() != pin:
        raise ReleaseRefused(["the public key is not the pinned key"])
    try:
        with tempfile.TemporaryDirectory(prefix="sdv-ota-", dir=workdir) as d:
            # the key that was pinned, not a second read of the file, which could be another key by now
            pinned = _put(d, "key.pub.pem", b"-----BEGIN PUBLIC KEY-----\n" + base64.b64encode(der) + b"\n-----END PUBLIC KEY-----\n")
            good = verify_signature(data, signature, pinned, openssl=openssl, workdir=workdir)
    except OSError as exc:
        raise _no_temp(exc) from None
    if not good:
        raise ReleaseRefused(["the signature does not verify under the public key"])
    st = parse(data, "statement")
    if canonical(st) != data:
        raise ReleaseRefused(["the signed bytes are not the statement's canonical encoding"])
    problems = statement_problems(st)
    if problems:
        raise ReleaseRefused(["the statement is outside the format: " + ", ".join(problems)])
    if st.get("test") is True and not allow_test:
        raise ReleaseRefused(["a test statement, where none is allowed"])
    if expired(st, now):
        raise ReleaseRefused(["the statement's not_after has passed"])
    return st
