#!/usr/bin/env python3
"""pi5_payload.py -- the Pi 5's OTA payload: its directory, payload.lst, the builder and the check (sdv/ota).

    pi5_payload.py build --out OUT --run NAME --fingerprint PREFIX [--vhal 0xNNNNNNNN]... FILE...
    pi5_payload.py check DIR

THE PAYLOAD
  A directory holding payload.lst and the files it names, nothing else. payload.lst is ASCII, LF only, every line ended
  by LF, in this order:
    sdv-pi5-payload/1                        one
    fingerprint <prefix>                     one: the prefix of ro.build.fingerprint the payload needs (1 to PREFIX_MAX
                                             printable ASCII characters, no space)
    vhal 0x<8 hex>                           zero to MAX_ROWS, lower-case hex, ascending, no repeat: the VHAL rows it needs
    file <64 hex sha256> <name>              one to MAX_FILES, names ascending (byte order), no repeat; a name is
                                             1 to NAME_MAX of [A-Za-z0-9._-], no leading dot, never payload.lst,
                                             statement.json or statement.sig (the slot's own files)
    run <name>                               one, naming a listed file: the entry script
  Bounds (design values): MAX_FILES files, MAX_FILE_BYTES each, MAX_ROWS rows, MAX_LIST_BYTES for the list. The companion
  digest is "sha256:" and the hex sha256 of payload.lst's bytes, so a statement's one signature covers every file. The
  device's verifier (pi5/sdv_ota_verify.c) holds the same rules but MAX_ROWS, which bounds the push's gets.

  build  copies FILE... (named by their base names, a regular file each) into OUT, writes payload.lst, checks OUT
         again and prints the digest. OUT must not exist (it is made with mkdir, so nothing is ever overwritten) and
         must lie outside the repo. The first payload is sdv/aaos/device/car_units_persist.sh with `run
         car_units_persist.sh`.
  check  re-reads DIR: the list in its format, every listed file a regular file (no link) within its bound and of its
         sha256, no file the list does not name; prints the digest. load() is check() with the bytes it read, which
         ota_pi5.py sends to the device, so no file is read again after its check.
  Exit 0 done, 1 refused (one line on stderr), 2 usage.

Standard library and ota_manifest (read only, for the repo's path) only.

Does not demonstrate: that a payload runs on the Pi 5, that its rows exist on a given VHAL, or anything about the
statement that names it (release.py and the device's verifier check that).
"""
from __future__ import annotations

import argparse
import hashlib
import os
import re
import stat
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import ota_manifest

FORMAT = "sdv-pi5-payload/1"
LIST_NAME = "payload.lst"
RESERVED = (LIST_NAME, "statement.json", "statement.sig")
MAX_FILES = 16                      # design values
MAX_FILE_BYTES = 1 << 20
MAX_ROWS = 32                       # ota_lite.PI5_PUSH_BOUND_S covers a get for each
MAX_LIST_BYTES = 64 << 10
NAME_MAX = 64
PREFIX_MAX = 128

_NAME = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9._-]{0,%d}" % (NAME_MAX - 1))
_PREFIX = re.compile(r"[!-~]{1,%d}" % PREFIX_MAX)
_VHAL = re.compile(r"0x[0-9a-f]{8}")
_FILE = re.compile(r"file ([0-9a-f]{64}) (.*)")


class PayloadRefused(ValueError):
    """A payload, its list or a build's input is outside the format: nothing is accepted or written."""


def name_ok(name: str) -> bool:
    return _NAME.fullmatch(name) is not None and name not in RESERVED


def digest(lst: bytes) -> str:
    """The companion digest: the sha256 of payload.lst's bytes."""
    return "sha256:" + hashlib.sha256(lst).hexdigest()


def render_list(fingerprint: str, vhal: Sequence[str], files: Sequence[Tuple[str, str]], run: str) -> bytes:
    """payload.lst's bytes for these parts, in the format's order (files as (sha256 hex, name))."""
    lines = [FORMAT, "fingerprint " + fingerprint] + ["vhal " + v for v in vhal]
    lines += ["file %s %s" % (h, n) for h, n in files] + ["run " + run]
    return ("\n".join(lines) + "\n").encode("ascii")


def parse_list(data: bytes) -> Dict[str, Any]:
    """The parts of payload.lst: {"fingerprint", "vhal", "files" [(hex, name)], "run"}; PayloadRefused otherwise."""
    if len(data) > MAX_LIST_BYTES:
        raise PayloadRefused("the list is over %d bytes" % MAX_LIST_BYTES)
    try:
        text = data.decode("ascii")
    except UnicodeDecodeError:
        raise PayloadRefused("the list is not ASCII") from None
    if "\r" in text:
        raise PayloadRefused("the list holds a carriage return")
    if not text.endswith("\n"):
        raise PayloadRefused("the list's last line has no LF")
    lines = text[:-1].split("\n")
    if lines[0] != FORMAT:
        raise PayloadRefused("the list's first line is not %s" % FORMAT)
    if len(lines) < 2 or not lines[1].startswith("fingerprint ") or _PREFIX.fullmatch(lines[1][12:]) is None:
        raise PayloadRefused("the list's second line is not `fingerprint <prefix>`")
    fingerprint = lines[1][12:]
    i = 2
    vhal: List[str] = []
    while i < len(lines) and lines[i].startswith("vhal "):
        row = lines[i][5:]
        if _VHAL.fullmatch(row) is None:
            raise PayloadRefused("a vhal line is not `vhal 0x<8 lower-case hex>`")
        if vhal and int(row, 16) <= int(vhal[-1], 16):
            raise PayloadRefused("the vhal rows are not ascending without a repeat")
        vhal.append(row)
        if len(vhal) > MAX_ROWS:
            raise PayloadRefused("the list names more than %d vhal rows" % MAX_ROWS)
        i += 1
    files: List[Tuple[str, str]] = []
    while i < len(lines) and lines[i].startswith("file "):
        m = _FILE.fullmatch(lines[i])
        if m is None or not name_ok(m.group(2)):
            raise PayloadRefused("a file line is not `file <64 lower-case hex> <name>` with a name of [A-Za-z0-9._-], "
                                 "no leading dot, not one of the slot's own files")
        if files and m.group(2).encode("ascii") <= files[-1][1].encode("ascii"):
            raise PayloadRefused("the file names are not ascending without a repeat")
        files.append((m.group(1), m.group(2)))
        if len(files) > MAX_FILES:
            raise PayloadRefused("the list names more than %d files" % MAX_FILES)
        i += 1
    if not files:
        raise PayloadRefused("the list names no file")
    if i != len(lines) - 1 or not lines[i].startswith("run "):
        raise PayloadRefused("the list does not end with one `run <name>` line after its file lines")
    run = lines[i][4:]
    if run not in [n for _h, n in files]:
        raise PayloadRefused("the run line names no listed file")
    return {"fingerprint": fingerprint, "vhal": vhal, "files": files, "run": run}


def _read_regular(path: Path, limit: int, what: str) -> bytes:
    """At most `limit` bytes of a regular file opened without following a link; PayloadRefused otherwise."""
    try:
        fd = os.open(str(path), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
                     | getattr(os, "O_NONBLOCK", 0))
    except OSError as exc:
        raise PayloadRefused("%s cannot be opened as a regular file (%s)" % (what, exc.strerror or type(exc).__name__)) from None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise PayloadRefused("%s is not a regular file" % what)
        chunks: List[bytes] = []
        size = 0
        while size <= limit:
            chunk = os.read(fd, min(1 << 16, limit + 1 - size))
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
    finally:
        os.close(fd)
    if size > limit:
        raise PayloadRefused("%s is over %d bytes" % (what, limit))
    return b"".join(chunks)


def load(directory: Any) -> Tuple[str, Dict[str, Any], Dict[str, bytes]]:
    """check()'s digest and parts, and the bytes it checked by name (payload.lst's under its own name), so a caller
    sends exactly the bytes that were checked; PayloadRefused when the directory is outside the format."""
    d = Path(directory)
    if os.path.islink(str(d)) or not d.is_dir():
        raise PayloadRefused("the payload is not a directory")
    lst = _read_regular(d / LIST_NAME, MAX_LIST_BYTES, "payload.lst")
    parts = parse_list(lst)
    names = [n for _h, n in parts["files"]]
    for name in sorted(os.listdir(str(d))):
        if name != LIST_NAME and name not in names:
            raise PayloadRefused("the payload directory holds a file the list does not name: it is not listed")
    bodies = {LIST_NAME: lst}
    for h, name in parts["files"]:
        data = _read_regular(d / name, MAX_FILE_BYTES, "a listed file")
        if hashlib.sha256(data).hexdigest() != h:
            raise PayloadRefused("a listed file's sha256 is not the list's")
        bodies[name] = data
    return digest(lst), parts, bodies


def check(directory: Any) -> Tuple[str, Dict[str, Any]]:
    """(the companion digest, the list's parts) of the payload directory; PayloadRefused when it is outside the format."""
    got, parts, _bodies = load(directory)
    return got, parts


def build(out: Any, files: Sequence[Any], run: str, fingerprint: str, vhal: Sequence[str]) -> str:
    """Write the payload directory OUT from `files` and print nothing; its companion digest, or PayloadRefused (OUT is
    then not made, or removed again when a check after the copy fails)."""
    o = Path(out)
    if ota_manifest.inside(o):
        raise PayloadRefused("OUT lies inside the repo: a payload is written outside it")
    if os.path.lexists(str(o)):
        raise PayloadRefused("OUT exists: a payload directory is never written over")
    srcs = [Path(f) for f in files]
    names = [s.name for s in srcs]
    if not srcs or len(srcs) > MAX_FILES:
        raise PayloadRefused("a payload holds 1 to %d files" % MAX_FILES)
    if len(set(names)) != len(names):
        raise PayloadRefused("two files of one name")
    bad = [n for n in names if not name_ok(n)]
    if bad:
        raise PayloadRefused("a file's name is outside [A-Za-z0-9._-], starts with a dot or is one of the slot's own files")
    if run not in names:
        raise PayloadRefused("--run names no file of the payload")
    rows = sorted(set(vhal), key=lambda r: int(r, 16) if _VHAL.fullmatch(r) else -1)
    if len(rows) != len(vhal) or any(_VHAL.fullmatch(r) is None for r in rows):
        raise PayloadRefused("a --vhal is not 0x<8 lower-case hex>, or one is given twice")
    if _PREFIX.fullmatch(fingerprint) is None:
        raise PayloadRefused("--fingerprint is not 1 to %d printable ASCII characters without a space" % PREFIX_MAX)
    bodies = {s.name: _read_regular(s, MAX_FILE_BYTES, "an input file") for s in srcs}
    listed = sorted(names, key=lambda n: n.encode("ascii"))
    lst = render_list(fingerprint, rows, [(hashlib.sha256(bodies[n]).hexdigest(), n) for n in listed], run)
    parse_list(lst)
    try:
        os.mkdir(str(o), 0o755)
    except OSError as exc:
        raise PayloadRefused("OUT cannot be made (%s)" % (exc.strerror or type(exc).__name__)) from None
    try:
        for n in listed:
            _write_new(o / n, bodies[n])
        _write_new(o / LIST_NAME, lst)
        got, _parts = check(o)
    except BaseException:
        for p in o.iterdir():
            p.unlink()
        o.rmdir()
        raise
    return got


def _write_new(path: Path, data: bytes) -> None:
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o644)
    try:
        view = memoryview(data)
        while view:
            view = view[os.write(fd, view):]
    finally:
        os.close(fd)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="pi5_payload.py", description="the Pi 5's OTA payload")
    sub = p.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="write a payload directory from named files and print its digest")
    b.add_argument("--out", required=True, help="the payload directory to make: must not exist, outside the repo")
    b.add_argument("--run", required=True, help="the entry script: the base name of one FILE")
    b.add_argument("--fingerprint", required=True, help="the prefix of ro.build.fingerprint the payload needs")
    b.add_argument("--vhal", action="append", default=[], help="a VHAL row the payload needs, 0x<8 hex> (repeatable)")
    b.add_argument("files", nargs="+", metavar="FILE")
    c = sub.add_parser("check", help="re-read a payload directory and print its digest")
    c.add_argument("dir", metavar="DIR")
    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    try:
        a = build_parser().parse_args(argv)
    except SystemExit as exc:
        return 0 if exc.code == 0 else 2
    try:
        if a.cmd == "build":
            got = build(a.out, a.files, a.run, a.fingerprint, a.vhal)
        else:
            got, _parts = check(a.dir)
    except PayloadRefused as exc:
        print("pi5_payload: refused: %s" % exc, file=sys.stderr)
        return 1
    print(got)
    return 0


if __name__ == "__main__":
    sys.exit(main())
