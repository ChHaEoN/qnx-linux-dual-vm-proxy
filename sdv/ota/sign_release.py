#!/usr/bin/env python3
"""sign_release.py -- the owner's signer of a release statement, on the PC (sdv/ota).

    sign_release.py sign --statement S --key K --ledger L --out DIR [--gate G] [--test] [--release-pub R] [--openssl EXE]
    sign_release.py verify --statement S --signature SIG --pub P [--pin sha256:...] [--allow-test] [--openssl EXE]
    sign_release.py pin --pub P [--private] [--openssl EXE]
    sign_release.py image --statement S --out-dir DIR [--docker PREFIX]

`sign` is the only gate on the release path. It signs, first refusal wins, only when:
  1. `now` has a time zone, and the statement is in release.schema.json's format (a release carries no companions:
     the Pi 5 payload has no cloud gate yet);
  2. `--test` is given exactly when the statement says `test: true`, and a test statement comes with --release-pub;
  3. its not_after is still ahead;
  4. for a release (no `test`): the gate record G is in its format and says PASS for exactly the statement's
     image_id, and is the record and run its cloud_gate names (a test statement names no gate, and G is not read);
  5. the key's file passes release.key_problems (outside the repo and any git work tree, a regular file, no group or
     other bit on POSIX, a release key never under a temp directory);
  6. DIR is outside the repo and any git work tree, exists, and holds neither output file;
  7. the ledger L is outside the repo and any git work tree, no other signing holds its lock (L.lock beside it, held
     from this read to the append), it is readable, every entry names a key and a kind and is of this statement's kind
     (release or test), no sequence stands in it twice, and the statement's sequence is exactly its highest + 1 (1 on
     an empty ledger), so the board finds the next statement under rel-NNNN / test-NNNN at its spent + 1;
  8. openssl can do Ed25519 with -rawin (OpenSSL >= 3.0) and the key is an Ed25519 key;
  9. with --release-pub R: a test statement's key is not R's key (the release key signs no test statement), and a
     release's key is R's key;
 10. every entry of L names this key (one ledger per key);
 11. the signature openssl makes verifies under that key.
Then it appends the sequence to L (synced) before it writes DIR/statement.json (the canonical bytes) and
DIR/statement.sig (64 raw bytes), each created new: a sequence once in the ledger is never signed again, even if the
write after it fails, and the refusal then says so. The lock is released when sign returns or refuses; L.lock stays.

`verify` runs release.verify, what ota-lite runs on the Orin, on the PC. `pin` prints the key's pin.

`image` builds the statement image `twinctl push --statement` pushes, in WSL Ubuntu-24.04's Docker, from a
statement `sign` wrote on Windows: it reads S and the statement.sig beside it and touches no key and no ledger. It
refuses, before anything is written or built: a statement outside the format, or not in its canonical encoding (the
bytes sign writes; the push refuses any other); a statement.sig beside S that is no regular file of 64 bytes; a DIR
inside the repo or a git work tree (found by walking DIR and its parents for a .git file or directory, never by
running git), not a directory, or not empty. Then it copies exactly the two files into DIR with a two-line build
file, Dockerfile (FROM scratch, one COPY of the two files to /: no ENTRYPOINT, no CMD, no label, no RUN, so nothing
is emulated), and runs `<PREFIX> build --platform linux/arm64 --no-cache --provenance=false --sbom=false -q -t
sdv-statement:<rel|test>-<NNNN> DIR` (no attestation beside the image, which the push's one-platform proof would
refuse; the -t is a local name only, the tag twinctl's statement_tag gives, as the push refuses an image with no name
of its own). PREFIX (default docker) is split as a POSIX shell splits words. It prints the image ID docker printed,
the local name and the statement's and the signature's sha256, and nothing else. A docker that fails or prints no
image ID is refused after the three files are written: DIR keeps them, and is emptied before the next run. It does
not repeat the push's proof of the image: that proof is the check before anything leaves the PC.

Exit 0 when done, 2 when refused. Nothing here makes a key, reaches a network or calls AWS.

Does not demonstrate: that the gate record is true (it is read, never re-run), that the key on the PC is safe, any
check on the board, or what Docker stores for an image `image` builds (one platform and no attestation: the first
real push proves it).
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import re
import shlex
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any, List, Optional, Tuple

import ota_manifest
import release

if sys.platform == "win32":
    import msvcrt

    def _lock(fd: int) -> None:
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)

    def _unlock(fd: int) -> None:
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
else:
    import fcntl

    def _lock(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _unlock(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_UN)

STATEMENT_FILE = "statement.json"
SIGNATURE_FILE = "statement.sig"
LEDGER_MAX_BYTES = 1 << 20          # a design bound: about three thousand entries; past it sign refuses
LOCK_SUFFIX = ".lock"               # the ledger's lock file beside it: <ledger>.lock, never removed
SHA256 = re.compile(r"sha256:[0-9a-f]{64}")
# The statement image (`image`). IMAGE_TAGS are twinctl's STATEMENT_TAGS: the local name's tag is the one the push gives
IMAGE_NAME = "sdv-statement"
IMAGE_TAGS = {"release": "rel-%04d", "test": "test-%04d"}
IMAGE_PLATFORM = "linux/arm64"
BUILD_FILE = "Dockerfile"
BUILD_TEXT = b"FROM scratch\nCOPY statement.json statement.sig /\n"
DOCKER_TIMEOUT = 1800               # a design bound: the build copies two small files and runs nothing
KEPT = "the build directory keeps its three files: empty it before the next run"


def _refuse(problem: str) -> release.ReleaseRefused:
    return release.ReleaseRefused([problem])


def _why(exc: OSError) -> str:
    return exc.strerror or type(exc).__name__


def _outside(path: Path, what: str) -> None:
    if ota_manifest.inside(path, release.REPO):
        raise _refuse("the %s %s is inside the repo: it never enters the repo" % (what, path.name))
    if release.in_work_tree(path):
        raise _refuse("the %s %s lies inside a git work tree: it never enters a repo" % (what, path.name))


def read_ledger(path: Any, test: bool, pin: Optional[str] = None) -> int:
    """The highest sequence the ledger at `path` holds: 0 when there is no ledger yet.

    ReleaseRefused when it cannot be read, when an entry names no key (`key`, a pin) or no kind (`test`, a bool),
    when an entry is of the other kind than `test` (a release ledger is never a test key's, nor the reverse), when a
    sequence stands in it twice, and, with `pin`, when an entry names another key: one ledger per key, so a sequence
    is never checked against another key's history."""
    p = Path(path)
    try:
        st = os.lstat(str(p))
    except FileNotFoundError:
        return 0
    except OSError as exc:
        raise _refuse("the ledger cannot be read (%s)" % (exc.strerror or type(exc).__name__)) from None
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        raise _refuse("the ledger's path is a symbolic link or not a regular file")
    with open(str(p), "rb") as f:
        data = f.read(LEDGER_MAX_BYTES + 1)
    if len(data) > LEDGER_MAX_BYTES:
        raise _refuse("the ledger is over %d bytes" % LEDGER_MAX_BYTES)
    highest = 0
    seen = set()
    for n, line in enumerate(data.splitlines(), 1):
        if not line.strip():
            continue
        try:
            entry = release.parse(line, "ledger line")
        except release.ReleaseRefused:
            raise _refuse("ledger line %d is not one JSON object" % n) from None
        seq = entry.get("sequence")
        if not isinstance(seq, int) or isinstance(seq, bool):
            raise _refuse("ledger line %d has no integer sequence" % n)
        key, kind = entry.get("key"), entry.get("test")
        if not isinstance(key, str) or SHA256.fullmatch(key) is None or not isinstance(kind, bool):
            raise _refuse("ledger line %d names no key or no kind: start a new ledger for this key" % n)
        if kind != test:
            raise _refuse("this ledger is a release ledger: a test statement needs the test key's own" if test else
                          "this ledger is a test key's: a release needs the release key's own")
        if pin is not None and key != pin:
            raise _refuse("this ledger is another key's (line %d): one ledger per key" % n)
        if seq in seen:
            raise _refuse("ledger line %d holds sequence %d twice: read the ledger before signing again" % (n, seq))
        seen.add(seq)
        highest = max(highest, seq)
    return highest


def _lock_ledger(ledger: Path) -> int:
    """The ledger's lock taken, without waiting: the open lock file's descriptor, or ReleaseRefused when another signing
    holds it. Held from the ledger's read to its append, so two signings never both take highest + 1."""
    path = ledger.with_name(ledger.name + LOCK_SUFFIX)
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(str(path), flags, 0o600)
    except OSError as exc:
        raise _refuse("the ledger's lock file %s cannot be opened (%s)" % (path.name, _why(exc))) from None
    try:
        _lock(fd)
    except OSError:
        os.close(fd)
        raise _refuse("the ledger is locked by another signing: nothing is appended; sign one statement at a "
                      "time") from None
    return fd


def _unlock_ledger(fd: int) -> None:
    try:
        _unlock(fd)
    finally:
        os.close(fd)


def _append_ledger(path: Path, line: bytes) -> None:
    flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    fd = os.open(str(path), flags, 0o600)
    try:
        os.write(fd, line)
        os.fsync(fd)
    finally:
        os.close(fd)


def _write_new(path: Path, data: bytes) -> None:
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o644)
    try:
        os.write(fd, data)
        os.fsync(fd)
    finally:
        os.close(fd)


def sign(statement_path: Any, gate_path: Optional[Any], key_path: Any, ledger_path: Any, out_dir: Any,
         now: datetime.datetime, test: bool = False, openssl: str = "openssl",
         release_pub: Optional[Any] = None) -> Tuple[Path, Path]:
    """Sign the statement at `statement_path`; the two files written, or ReleaseRefused before anything is.

    `release_pub` is the release key's public key: required for a test statement, whose key must not be it, and
    checked when given for a release, whose key must be it."""
    release.aware(now)
    try:
        with open(str(statement_path), "rb") as f:
            raw = f.read(release.MAX_BYTES + 1)
    except OSError as exc:
        raise _refuse("the statement cannot be read (%s)" % (exc.strerror or type(exc).__name__)) from None
    st = release.parse(raw, "statement")
    problems = release.statement_problems(st)
    if problems:
        raise release.ReleaseRefused(["the statement is outside the format: " + ", ".join(problems)])
    if (st.get("test") is True) != test:
        raise _refuse("--test is given exactly when the statement says test: true")
    if test and release_pub is None:
        raise _refuse("a test statement needs the release key's public key (--release-pub): the release key signs no "
                      "test statement")
    if release.expired(st, now):
        raise _refuse("the statement's not_after has passed")
    if not test:
        if gate_path is None:
            raise _refuse("a release needs the cloud gate's record (--gate)")
        gate = release.load_gate(gate_path)
        problems = release.gate_problems(st, gate)
        if problems:
            raise release.ReleaseRefused(["the cloud gate does not pass this statement: " + "; ".join(problems)])
    problems = release.key_problems(key_path, test)
    if problems:
        raise release.ReleaseRefused(problems)
    out = Path(out_dir)
    _outside(out, "output directory")
    if not out.is_dir():
        raise _refuse("the output directory does not exist")
    targets = (out / STATEMENT_FILE, out / SIGNATURE_FILE)
    for t in targets:
        if os.path.lexists(str(t)):
            raise _refuse("%s exists in the output directory: nothing is written over" % t.name)
    ledger = Path(ledger_path)
    _outside(ledger, "ledger")
    lock = _lock_ledger(ledger)
    try:
        return _sign_locked(st, key_path, ledger, targets, now, test, openssl, release_pub)
    finally:
        _unlock_ledger(lock)


def _sign_locked(st: Any, key_path: Any, ledger: Path, targets: Tuple[Path, Path], now: datetime.datetime, test: bool,
                 openssl: str, release_pub: Optional[Any]) -> Tuple[Path, Path]:
    """sign()'s rules 7 to 11 and its writes, with the ledger's lock held."""
    highest = read_ledger(ledger, test)
    if st["sequence"] != highest + 1:
        raise _refuse("the sequence must be the ledger's highest + 1 (%d)" % (highest + 1))
    why = release.openssl_problem(openssl)
    if why is not None:
        raise _refuse(why)
    pin = release.key_pin(key_path, private=True, openssl=openssl)
    if release_pub is not None:
        release_pin = release.key_pin(release_pub, openssl=openssl)
        if test and pin == release_pin:
            raise _refuse("the release key signs no test statement: a test statement needs a test key")
        if not test and pin != release_pin:
            raise _refuse("the key is not the release key --release-pub names")
    read_ledger(ledger, test, pin)
    data = release.canonical(st)
    sig = release.sign_bytes(data, key_path, openssl)
    if not release.verify_signature(data, sig, key_path, private=True, openssl=openssl):
        raise _refuse("the signature fails its own check: nothing is written")
    entry = {"sequence": st["sequence"], "image_id": st["image_id"], "test": test, "key": pin,
             "statement_sha256": "sha256:" + hashlib.sha256(data).hexdigest(),
             "signed": now.astimezone(datetime.timezone.utc).strftime(release.TIME_FORMAT)}
    try:
        _append_ledger(ledger, release.canonical(entry) + b"\n")
    except OSError as exc:
        raise _refuse("the ledger cannot be written (%s): no output is written; read the ledger before signing again"
                      % _why(exc)) from None
    made = False
    try:
        _write_new(targets[0], data)
        made = True
        _write_new(targets[1], sig)
    except OSError as exc:
        if made:
            try:
                os.remove(str(targets[0]))
            except OSError:
                pass
        raise _refuse("the outputs could not be written (%s): sequence %d is in the ledger and is not signed again"
                      % (_why(exc), st["sequence"])) from None
    return targets


def image_tag(st: Any) -> str:
    """The statement's tag in sdv-twin/releases, as twinctl's statement_tag gives it: rel-NNNN, or test-NNNN for a test statement."""
    return IMAGE_TAGS["test" if st.get("test") is True else "release"] % st["sequence"]


def _read_signature(statement_path: Path) -> bytes:
    """The statement.sig beside the statement (sign writes both into one directory): a regular file of release.SIG_BYTES bytes."""
    p = statement_path.parent / SIGNATURE_FILE
    try:
        st = os.lstat(str(p))
    except OSError as exc:
        raise _refuse("the %s beside the statement cannot be read (%s)" % (SIGNATURE_FILE, _why(exc))) from None
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        raise _refuse("the %s beside the statement is a symbolic link or not a regular file" % SIGNATURE_FILE)
    with open(str(p), "rb") as f:
        sig = f.read(release.SIG_BYTES + 1)
    if len(sig) != release.SIG_BYTES:
        raise _refuse("the %s beside the statement is not %d bytes" % (SIGNATURE_FILE, release.SIG_BYTES))
    return sig


def image(statement_path: Any, out_dir: Any, docker: str = "docker") -> Tuple[str, str, str, str]:
    """The statement image built from the statement at `statement_path` and the statement.sig beside it, in the empty
    directory `out_dir`: (the image ID docker printed, the local name, the statement's sha256, the signature's sha256), or
    ReleaseRefused: before anything is written, except when docker fails or prints no image ID, where the directory keeps its
    three files (empty it before the next run). No key and no ledger is read; the push proves the image."""
    path = Path(statement_path)
    try:
        with open(str(path), "rb") as f:
            data = f.read(release.MAX_BYTES + 1)
    except OSError as exc:
        raise _refuse("the statement cannot be read (%s)" % _why(exc)) from None
    st = release.parse(data, "statement")
    problems = release.statement_problems(st)
    if problems:
        raise release.ReleaseRefused(["the statement is outside the format: " + ", ".join(problems)])
    if release.canonical(st) != data:
        raise _refuse("the statement is not in its canonical encoding (the bytes sign writes): the push would refuse it")
    sig = _read_signature(path)
    out = Path(out_dir)
    _outside(out, "build directory")
    if not out.is_dir():
        raise _refuse("the build directory does not exist, or is not a directory: make it, empty, first")
    if any(True for _ in out.iterdir()):
        raise _refuse("the build directory is not empty: everything in it would be the build's context")
    try:
        prefix = shlex.split(docker)
    except ValueError:
        prefix = []
    if not prefix:
        raise _refuse("--docker names no command")
    name = "%s:%s" % (IMAGE_NAME, image_tag(st))
    _write_new(out / STATEMENT_FILE, data)
    _write_new(out / SIGNATURE_FILE, sig)
    _write_new(out / BUILD_FILE, BUILD_TEXT)
    argv = prefix + ["build", "--platform", IMAGE_PLATFORM, "--no-cache", "--provenance=false", "--sbom=false", "-q", "-t", name,
                     str(out)]
    try:
        done = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                              timeout=DOCKER_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise _refuse("docker build could not be run to its end (%s); %s" % (type(exc).__name__, KEPT)) from None
    if done.returncode != 0:
        tail = done.stderr.decode("utf-8", "replace").strip().split("\n")[-1:]
        raise _refuse("docker build exited %d (%s); %s" % (done.returncode, "".join(tail), KEPT))
    words = done.stdout.decode("utf-8", "replace").split()
    if len(words) != 1 or SHA256.fullmatch(words[0]) is None:
        raise _refuse("docker build printed no image ID (sha256: and 64 lower-case hex digits); %s" % KEPT)
    return words[0], name, hashlib.sha256(data).hexdigest(), hashlib.sha256(sig).hexdigest()


def _cmd_image(a: argparse.Namespace) -> int:
    image_id, name, sha, sig_sha = image(a.statement, a.out_dir, docker=a.docker)
    print("image ID: %s" % image_id)
    print("local name: %s" % name)
    print("statement sha256: %s" % sha)
    print("signature sha256: %s" % sig_sha)
    return 0


def _cmd_sign(a: argparse.Namespace) -> int:
    now = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)
    st_path, sig_path = sign(a.statement, a.gate, a.key, a.ledger, a.out, now=now, test=a.test, openssl=a.openssl,
                             release_pub=a.release_pub)
    st = json.loads(st_path.read_bytes().decode("ascii"))
    print("signed sequence %d image_id %s key %s%s" % (st["sequence"], st["image_id"],
                                                       release.key_pin(a.key, private=True, openssl=a.openssl),
                                                       " (test)" if a.test else ""))
    print("wrote %s and %s" % (st_path, sig_path))
    return 0


def _cmd_verify(a: argparse.Namespace) -> int:
    now = datetime.datetime.now(datetime.timezone.utc)
    with open(a.statement, "rb") as f:
        data = f.read(release.MAX_BYTES + 1)
    with open(a.signature, "rb") as f:
        sig = f.read(release.SIG_BYTES + 1)
    pin = a.pin if a.pin is not None else release.key_pin(a.pub, openssl=a.openssl)     # no --pin: the key's own
    st = release.verify(data, sig, a.pub, now=now, pin=pin, allow_test=a.allow_test, openssl=a.openssl)
    print("ok sequence %d image_id %s%s" % (st["sequence"], st["image_id"], " (test)" if st.get("test") else ""))
    return 0


def _cmd_pin(a: argparse.Namespace) -> int:
    print(release.key_pin(a.pub, private=a.private, openssl=a.openssl))
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="sign_release.py", description="Sign or verify an OTA release statement.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("sign", help="sign a statement (refused without the cloud gate's PASS for a release)")
    s.add_argument("--statement", required=True)
    s.add_argument("--gate", default=None)
    s.add_argument("--key", required=True)
    s.add_argument("--ledger", required=True)
    s.add_argument("--out", required=True)
    s.add_argument("--test", action="store_true")
    s.add_argument("--release-pub", default=None, help="the release key's public key: required with --test")
    v = sub.add_parser("verify", help="verify a signed statement as ota-lite does")
    v.add_argument("--statement", required=True)
    v.add_argument("--signature", required=True)
    v.add_argument("--pub", required=True)
    v.add_argument("--pin", default=None)
    v.add_argument("--allow-test", action="store_true")
    p = sub.add_parser("pin", help="print a key's pin")
    p.add_argument("--pub", required=True)
    p.add_argument("--private", action="store_true")
    for parser in (s, v, p):
        parser.add_argument("--openssl", default="openssl")
    im = sub.add_parser("image", help="build a signed statement's image FROM scratch for linux/arm64 (no key, no ledger)")
    im.add_argument("--statement", required=True, help="the statement as sign wrote it; the statement.sig beside it is read too")
    im.add_argument("--out-dir", required=True, help="an empty directory outside every git work tree: the build's context")
    im.add_argument("--docker", default="docker", help="docker's argv prefix, split as a POSIX shell splits words")
    a = ap.parse_args(argv)
    try:
        return {"sign": _cmd_sign, "verify": _cmd_verify, "pin": _cmd_pin, "image": _cmd_image}[a.cmd](a)
    except release.ReleaseRefused as exc:
        print("refused: %s" % exc, file=sys.stderr)
        return 2
    except OSError as exc:
        print("refused: a file cannot be read or written (%s)" % _why(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
