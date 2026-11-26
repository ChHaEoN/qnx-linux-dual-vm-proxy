#!/usr/bin/env python3
"""deployset.py -- the feeder's deploy set for the Orin: its wheelhouse list and its manifest (sdv/cluster).

The feeder runs on L4T as a plain host process, outside the stack, from a venv of its own (the cluster specification,
the project's local design notes, section 4.5; not in this tree). What it needs there travels as the cluster's own
deploy set, beside the stack's upload bundle and not in it, so sdv/stack/bundle.py does not change:

    feed.py, clfeed.py, deployset.py, feeder-start.sh, wheelhouse.txt     from this directory
    wheels/<file>                                                         the 25 wheels wheelhouse.txt names
    feeder-deploy.sha256                                                  the manifest: every file above, by sha256

THE WHEELHOUSE LIST (wheelhouse.txt). The wheels the two aarch64 locks name: sdv/stack/recorder/requirements.aarch64.lock
(kuksa-client 0.6.0 and what it pins: the feeder's venv) and sdv/sim/requirements.aarch64.lock (the stack's host venv).
One line per wheel, tab-separated: name, version, file, sha256, and the locks naming it ("recorder", "sim" or
"recorder,sim"); a wheel both locks name appears once, and a package they pin differently is refused. Each lock entry
must be `name==version`, one `--hash=sha256:` and its wheel's file name as the comment after it, the file being that
name and version. No wheel is fetched here: the wheels are downloaded on the PC for the offline deploy set.

THE MANIFEST (feeder-deploy.sha256). `sha256sum -c` lines, sorted by path: the five files above and wheels/<file> for
each wheel, its sha256 the lock's. Checked against a laid-out set with `sha256sum -c feeder-deploy.sha256` in it, or with
`verify DIR`, which also holds the manifest to the set it must describe: the five files above, and wheels/<file> for each
row of DIR's wheelhouse.txt with that row's sha256, each named once and nothing else, so a manifest cut down with its set
does not pass. It also refuses a file the manifest does not name, a symbolic link (to a file or a directory: feed.py puts
its own directory first on sys.path) and anything else that is no regular file. Inside DIR the manifest is held to DIR
alone; its anchor is the repository's copy, sdv/cluster/feeder-deploy.sha256, which the deployed commit's deploy.sha256
covers, and the deployment check compares the two byte for byte.

    python3 -B sdv/cluster/deployset.py write        rewrite wheelhouse.txt, then feeder-deploy.sha256, from the tree
    python3 -B sdv/cluster/deployset.py check        exit 0 when both are what `write` gives now, 1 when stale
    python3 -B deployset.py verify DIR               DIR laid out as above: exit 0 when it is exactly the manifest's,
                                                     and the manifest names exactly the set

On the Orin the venvs are made from the bundle's CPython 3.12 with `pip install --require-hashes --no-deps --no-index
--no-cache-dir --find-links DIR/wheels -r LOCK`: the feeder's from the recorder's aarch64 lock, the stack's host venv
from the sim's. Standard library only; it holds no result.
"""
from __future__ import annotations

import hashlib
import os
import re
import sys
from pathlib import Path
from typing import Dict, List, NamedTuple, Optional, Sequence, Tuple

HERE = Path(__file__).resolve().parent
LOCKS = (("recorder", "sdv/stack/recorder/requirements.aarch64.lock"), ("sim", "sdv/sim/requirements.aarch64.lock"))
TREE_FILES = ("clfeed.py", "deployset.py", "feed.py", "feeder-start.sh", "wheelhouse.txt")
WHEELHOUSE = "wheelhouse.txt"
MANIFEST = "feeder-deploy.sha256"
WHEELS = "wheels"
_ENTRY = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==(\S+) \\\n[ \t]+--hash=sha256:([0-9a-f]{64})\n[ \t]+# (\S+\.whl)[ \t]*$", re.M)
_LINE = re.compile(r"([0-9a-f]{64})  (\S+)")
_WHEEL_FILE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+!-]*\.whl")
_SHA256 = re.compile(r"[0-9a-f]{64}")
HEADER = (
    "# wheelhouse.txt -- the wheels of the feeder's deploy set for the Orin (sdv/cluster), from the two aarch64\n"
    "# locks: sdv/stack/recorder/requirements.aarch64.lock (the feeder's venv) and sdv/sim/requirements.aarch64.lock (the\n"
    "# stack's host venv). One line per wheel, tab-separated: name, version, file, sha256, the locks naming it. Written by\n"
    "# `python3 -B sdv/cluster/deployset.py write`, never by hand; no wheel is fetched by it.\n")


class DeployError(ValueError):
    """A lock or a deploy set that is not what deployset.py takes."""


class Wheel(NamedTuple):
    name: str
    version: str
    file: str
    sha256: str
    locks: str


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def lock_wheels(text: str, label: str) -> List[Wheel]:
    """The wheels one lock names (the module docstring's entry form); DeployError for any package line out of it."""
    found = _ENTRY.findall(text)
    pinned = re.findall(r"^[A-Za-z0-9][A-Za-z0-9._-]*==", text, re.M)
    if not found or len(found) != len(pinned):
        raise DeployError("the %s lock has a package line out of the form name==version, one sha256, its wheel's file" % label)
    out = []
    for name, version, sha, file in found:
        parts = file[:-len(".whl")].split("-")
        if len(parts) < 5 or _norm(parts[0]) != _norm(name) or parts[1] != version:
            raise DeployError("the %s lock names %s for %s==%s: another distribution or version" % (label, file, name, version))
        out.append(Wheel(name, version, file, sha, label))
    return out


def wheelhouse_entries(repo: Path) -> List[Wheel]:
    """The wheels of both locks, each once, sorted by name."""
    merged: Dict[str, Wheel] = {}
    for label, rel in LOCKS:
        for w in lock_wheels((repo / rel).read_text(encoding="utf-8"), label):
            key = _norm(w.name)
            old = merged.get(key)
            if old is None:
                merged[key] = w
            elif (old.version, old.file, old.sha256) != (w.version, w.file, w.sha256):
                raise DeployError("%s is pinned differently by the %s and %s locks" % (w.name, old.locks, label))
            else:
                merged[key] = old._replace(locks=old.locks + "," + label)
    return sorted(merged.values(), key=lambda w: _norm(w.name))


def wheelhouse_text(wheels: Sequence[Wheel]) -> str:
    return HEADER + "".join("\t".join(w) + "\n" for w in wheels)


def wheelhouse_rows(text: str) -> List[Wheel]:
    """The wheels a wheelhouse.txt lists, read in the form wheelhouse_text writes (a # line is a comment); DeployError for
    a line out of it, or a wheel file listed twice."""
    rows: List[Wheel] = []
    for n, line in enumerate(text.split("\n"), 1):
        if not line or line.startswith("#"):
            continue
        parts = line.split("\t")
        if (len(parts) != len(Wheel._fields) or not _WHEEL_FILE.fullmatch(parts[2]) or not _SHA256.fullmatch(parts[3])
                or any(w.file == parts[2] for w in rows)):
            raise DeployError("%s line %d is not one wheel: name, version, file, sha256, locks" % (WHEELHOUSE, n))
        rows.append(Wheel(*parts))
    return rows


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def manifest_text(cluster: Path, wheels: Sequence[Wheel], wheelhouse: Optional[str] = None) -> str:
    """The manifest of the deploy set: the tree files' sha256 (wheelhouse.txt's from `wheelhouse` when given) and each
    wheel's, sorted by path."""
    rows: List[Tuple[str, str]] = []
    for name in TREE_FILES:
        if name == WHEELHOUSE and wheelhouse is not None:
            rows.append((name, hashlib.sha256(wheelhouse.encode("ascii")).hexdigest()))
        else:
            rows.append((name, _sha256(cluster / name)))
    rows += [("%s/%s" % (WHEELS, w.file), w.sha256) for w in wheels]
    return "".join("%s  %s\n" % (sha, path) for path, sha in sorted(rows))


def manifest_gaps(root: Path, want: Dict[str, str]) -> List[str]:
    """What the manifest `want` (path: sha256) lacks, or names beyond, of the set it must describe: every name of
    TREE_FILES, and wheels/<file> for each row of root's wheelhouse.txt with that row's sha256, and nothing else."""
    problems: List[str] = []
    expect: Dict[str, Optional[str]] = dict.fromkeys(TREE_FILES)
    listed = root / WHEELHOUSE
    try:
        if listed.is_symlink() or not listed.is_file():
            raise DeployError("no regular file")
        rows: Optional[List[Wheel]] = wheelhouse_rows(listed.read_text(encoding="ascii"))
    except (OSError, UnicodeDecodeError, DeployError):
        problems.append("%s cannot be read as deployset.py writes it, so which wheels the manifest must name is unknown" % WHEELHOUSE)
        rows = None
    for w in rows or []:
        expect["%s/%s" % (WHEELS, w.file)] = w.sha256
    problems += ["manifest lacks: %s" % rel for rel in sorted(set(expect) - set(want))]
    problems += ["manifest names beyond the set: %s" % rel for rel in sorted(set(want) - set(expect))
                 if rows is not None or not rel.startswith(WHEELS + "/")]
    problems += ["manifest's sha256 is not %s's: %s" % (WHEELHOUSE, rel) for rel in sorted(set(want) & set(expect))
                 if expect[rel] is not None and want[rel] != expect[rel]]
    return problems


def verify_dir(root: Path, text: str) -> List[str]:
    """What is wrong with the laid-out deploy set in `root` against the manifest `text`: each line that is not a
    relative path inside it, each path named twice, what manifest_gaps finds, each file missing or with another sha256,
    and each file the manifest does not name (the manifest itself apart), every symbolic link and anything else that is
    no regular file among them. An empty list: it is exactly the manifest's, and the manifest names exactly the set."""
    problems: List[str] = []
    want: Dict[str, str] = {}
    for n, line in enumerate(text.split("\n"), 1):
        if not line:
            continue
        m = _LINE.fullmatch(line)
        rel = m.group(2) if m else ""
        if not m or rel.startswith("/") or ".." in rel.split("/") or "\\" in rel:
            problems.append("manifest line %d is not 'SHA256  RELATIVE/PATH'" % n)
            continue
        if rel in want:
            problems.append("manifest names twice: %s" % rel)
            continue
        want[rel] = m.group(1)
    problems += manifest_gaps(root, want)
    have = set()
    odd = set()
    for dirpath, dirs, files in os.walk(root):
        for f in dirs + files:
            path = os.path.join(dirpath, f)
            rel = os.path.relpath(path, root).replace(os.sep, "/")
            if os.path.islink(path) or (f in files and not os.path.isfile(path)):
                odd.add(rel)                       # never part of a set; os.walk does not follow a linked directory
            elif f in files and rel != MANIFEST:
                have.add(rel)
    for rel in sorted(want):
        if rel not in have:
            problems.append("missing: %s" % rel)
        elif _sha256(root / rel) != want[rel]:
            problems.append("sha256 differs: %s" % rel)
    problems += ["extra: %s" % rel for rel in sorted(have - set(want))]
    problems += ["extra: %s (not a regular file)" % rel for rel in sorted(odd)]
    return problems


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    repo = HERE.parent.parent
    if args in (["write"], ["check"]):
        wheels = wheelhouse_entries(repo)
        wh = wheelhouse_text(wheels)
        if args == ["write"]:
            (HERE / WHEELHOUSE).write_bytes(wh.encode("ascii"))
            (HERE / MANIFEST).write_bytes(manifest_text(HERE, wheels).encode("ascii"))
            return 0
        stale = [name for name, text in ((WHEELHOUSE, wh), (MANIFEST, manifest_text(HERE, wheels, wh)))
                 if not (HERE / name).is_file() or (HERE / name).read_bytes() != text.encode("ascii")]
        print("deploy set %s" % ("current" if not stale else "STALE: " + ", ".join(stale)))
        return 1 if stale else 0
    if len(args) == 2 and args[0] == "verify":
        root = Path(args[1])
        try:
            manifest = (root / MANIFEST).read_text(encoding="ascii")
        except OSError:
            print("deploy set REFUSED: no manifest")
            return 1
        problems = verify_dir(root, manifest)
        for p in problems:
            print(p)
        print("deploy set %s" % ("verified" if not problems else "REFUSED"))
        return 1 if problems else 0
    sys.stderr.write("usage: deployset.py write | check | verify DIR\n")
    return 2


if __name__ == "__main__":
    sys.exit(main())
