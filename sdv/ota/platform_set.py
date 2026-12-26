#!/usr/bin/env python3
"""platform_set.py -- the list of a platform set, which one release statement signs (sdv/ota/PLATFORM.md).

    platform_set.py build DIR [--pins IMAGES_JSON] [--image sha256:...]...
    platform_set.py check DIR

A platform set is a directory with the Orin's own programs: the deploy tree as the board runs it. `build` writes DIR/platform.lst, one
line for each image the programs run and for each file, and prints its sha256: the statement's `image_id`. The images are the
broker's, the CAN provider's and the connector's of IMAGES_JSON (sdv/stack/images.json, or the set's own copy when it has one), and
each --image. `check` holds DIR to its list as sdv-platform-switch does, and prints the same.

DIR may hold platform.lst, statement.json and statement.sig, which are not listed. A link, a name with another character than letters,
digits and `._+-@/`, or a file over 256 MiB is refused. Run `build` where a file's execute bit is kept: in WSL, not on Windows.

Exit 0 when done, 2 when refused. Nothing is signed here, and no image is read, pulled or built.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

LIST = "platform.lst"
HEAD = "sdv-platform-set/1"
APP = "platform"                                             # the statement's `app`
BESIDE = (LIST, "statement.json", "statement.sig")
IMAGE = re.compile(r"sha256:[0-9a-f]{64}")
PATH = re.compile(r"[A-Za-z0-9._+@-]+(/[A-Za-z0-9._+@-]+)*")
LINE = re.compile(r"file ([0-9a-f]{64}) (644|755) (.+)")
LIST_MAX, FILE_MAX, FILES_MAX, IMAGES_MAX, PATH_MAX = 1 << 20, 256 << 20, 4096, 32, 240


class SetRefused(Exception):
    """The directory is no platform set, or not the one its list names."""


def path_ok(path: str) -> bool:
    return len(path) <= PATH_MAX and PATH.fullmatch(path) is not None and not {".", ".."} & set(path.split("/"))


def pinned(images: Dict[str, Any]) -> List[str]:
    """The images of the platform's own programs, by the ID the board's image store gives them."""
    try:
        return [images["upstream"][n]["index_digest"] for n in ("kuksa-databroker", "kuksa-can-provider")] + [images["connector"]["arm64"]["id"]]
    except (KeyError, TypeError):
        raise SetRefused("the image pins name no broker, CAN provider or connector") from None


def _sha(path: Path) -> str:
    if path.stat().st_size > FILE_MAX:
        raise SetRefused("%s is over %d bytes" % (path.name, FILE_MAX))
    return hashlib.sha256(path.read_bytes()).hexdigest()


def files(root: Path) -> List[Tuple[str, str, str]]:
    """(path, mode, sha256) of every file under root, in the list's order."""
    out: List[Tuple[str, str, str]] = []
    for where, dirs, names in os.walk(str(root)):
        for n in dirs + names:
            p = Path(where) / n
            rel, mode = p.relative_to(root).as_posix(), p.lstat().st_mode
            if stat.S_ISDIR(mode) or rel in BESIDE:
                continue
            if not stat.S_ISREG(mode):
                raise SetRefused("%s is a link or no regular file" % rel)
            if not path_ok(rel):
                raise SetRefused("%r cannot stand in a list" % rel)
            out.append((rel, "755" if mode & 0o100 else "644", _sha(p)))
    if not 0 < len(out) <= FILES_MAX:
        raise SetRefused("%d files: a set has 1 to %d" % (len(out), FILES_MAX))
    return sorted(out)


def text(images: Sequence[str], listed: Sequence[Tuple[str, str, str]]) -> bytes:
    if len(set(images)) > IMAGES_MAX or any(IMAGE.fullmatch(i) is None for i in images):
        raise SetRefused("an image is not named by its ID, or there are over %d" % IMAGES_MAX)
    data = "".join([HEAD + "\n"] + ["image %s\n" % i for i in sorted(set(images))] + ["file %s %s %s\n" % (sha, mode, p) for p, mode, sha in listed])
    if len(data) > LIST_MAX:
        raise SetRefused("the list is over %d bytes" % LIST_MAX)
    return data.encode("ascii")


def digest(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def check(root: Path) -> str:
    """The list's digest when the directory is exactly what the list names."""
    try:
        data = (root / LIST).read_bytes()
        lines = data.decode("ascii").split("\n")
    except (OSError, UnicodeDecodeError):
        raise SetRefused("%s cannot be read" % LIST) from None
    images = [ln[len("image "):] for ln in lines if ln.startswith("image ")]
    named = [(m.group(3), m.group(2), m.group(1)) for m in map(LINE.fullmatch, lines) if m]
    if data != text(images, sorted(named)):
        raise SetRefused("%s is not of the format" % LIST)
    here = {p: sha for p, _mode, sha in files(root)}
    wrong = sorted({p for p, _m, _s in named} ^ set(here)) or [p for p, _m, sha in named if here[p] != sha]
    if wrong:
        raise SetRefused("not as listed: " + ", ".join(wrong[:5]))
    return digest(data)


def main(argv: Optional[Sequence[str]] = None) -> int:
    p = argparse.ArgumentParser(prog="platform_set.py", description="Write or check the list of a platform set.")
    sub = p.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="write DIR/platform.lst and print the statement's image_id")
    b.add_argument("dir", type=Path)
    b.add_argument("--pins", type=Path, help="the image pins (default: the set's own sdv/stack/images.json)")
    b.add_argument("--image", action="append", default=[], help="a further image the programs run, by its ID")
    c = sub.add_parser("check", help="hold DIR to its list")
    c.add_argument("dir", type=Path)
    a = p.parse_args(argv)
    try:
        if a.cmd == "check":
            print(check(a.dir))
            return 0
        if os.name != "posix":
            raise SetRefused("build the list where a file keeps its execute bit: in WSL")
        pins = a.pins or a.dir / "sdv" / "stack" / "images.json"
        try:
            images = json.loads(pins.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise SetRefused("the image pins cannot be read") from None
        data = text(pinned(images) + a.image, files(a.dir))
        (a.dir / LIST).write_bytes(data)
        print(digest(data))
        return 0
    except (SetRefused, OSError) as exc:
        print("platform_set: refused: %s" % exc, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
