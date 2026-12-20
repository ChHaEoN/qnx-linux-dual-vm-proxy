"""adb_image.py -- the adb tool image for the AAOS bridge's sink on the Orin: its recipe, its pins, save and verify (sdv/aaos).

Standard library only, and sdv/stack/bundle.py's checks of an image and of a `docker save` tar (the project's design
notes for the board):

    python3 sdv/aaos/adb_image.py render              # print the recipe, rendered from the pin file and images.json's base
    python3 sdv/aaos/adb_image.py check               # adb.Dockerfile equals the rendering, and the pin file is well formed
    python3 sdv/aaos/adb_image.py save --out DIR      # the PC, in WSL: `docker save` of the pinned ID, with its sha256
    python3 sdv/aaos/adb_image.py verify --loaded     # the Orin: the pinned ID present as linux/arm64, its config digest the pin's

THE IMAGE. adb on the Orin comes from this image, never from a package installed on L4T: one container of it, by its
pinned ID, is the adb server the sink reaches the Pi 5 through (vhal_orin.py). It is the stack's Python/Debian base by its
arm64 manifest digest (sdv/stack/images.json base.python, read only), Debian's `adb` package at a pinned version from a
pinned snapshot of the Debian archive (apt brings the package's own dependencies; no other package is asked for), and a
non-root user whose home is a tmpfs at run time. Built for linux/arm64 only.

THE PINS (adb_image.json). image: tag, id, config_digest; debian: snapshot, suite, version; user: name, uid, gid, home.
images.json is not written: the pins are this file's own. The snapshot and the version are the recipe's design pins;
the image was built from this recipe on the PC and the snapshot held that version (apt refuses a version the snapshot
does not hold); the suite must be the base's Debian release (images.json base.python version ends in it).
image.id and image.config_digest are that build's, written by hand; a value unset (null, or the word UNVERIFIED)
refuses every command that needs it, naming the field, and a value outside its form refuses, naming the field,
everywhere.

THE RECIPE (adb.Dockerfile) is rendered from the pins and the base, and `check` holds the file equal to the rendering:
edit the pin file and render again, never the recipe by hand.

SAVE (the PC, in WSL). DIR must lie outside the repo; `sdv-aaos-adb-arm64.tar` must not be there yet. The image must be
present by the pinned ID as linux/arm64; `docker save -o DIR/sdv-aaos-adb-arm64.tar ID`; the tar is then checked as
bundle.py checks its image tars (the manifest hashes to the ID, its config digest is the pin's, the config says
linux/arm64, every layer hashes to its digest, nothing else in it); a tar that fails is removed. Then
`sdv-aaos-adb-arm64.tar.sha256` beside it, in sha256sum's form. The tar goes to the Orin beside the deploy set, not
through sdv/stack/bundle.py; `docker load` there is the operator's.

VERIFY --loaded (the Orin, after the load). The image present by the pinned ID as linux/arm64 (`docker image inspect`),
and its config digest the pin's: `docker save` of the ID into a temporary directory, checked as above, then removed.

NOT HERE. The build itself (the base pulled by digest, the package fetched from the snapshot, then the pins written) is a
separate step, with names and sizes; no command here builds, pulls or loads anything.

The tests do not demonstrate: anything on the Orin (the load there, that adb on the image takes the nodaemon server
argv, mDNS); that Docker accepts the save on a given store (they run it on a stub docker).
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable, Dict, IO, List, Optional, Sequence, Tuple

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
PINS = HERE / "adb_image.json"
RECIPE = HERE / "adb.Dockerfile"
IMAGES = REPO / "sdv" / "stack" / "images.json"

sys.dont_write_bytecode = True     # no __pycache__ beside the modules it imports
if str(REPO / "sdv" / "stack") not in sys.path:
    sys.path.insert(0, str(REPO / "sdv" / "stack"))
import bundle as bd  # noqa: E402

TAR = "sdv-aaos-adb-arm64.tar"
NAME = "aaos-adb"                  # the pin's name in bundle.py's reports
PACKAGE = "adb"                    # Debian's package: the one the recipe asks for
PLATFORM = "linux/arm64"
UNVERIFIED = "UNVERIFIED"
QUERY_S = 120.0                    # design: one docker inspect
SAVE_S = 1800.0                    # design: one docker save
KEYS: Dict[str, Tuple[str, ...]] = {"image": ("tag", "id", "config_digest"), "debian": ("snapshot", "suite", "version"),
                                    "user": ("name", "uid", "gid", "home")}
TOP_KEYS = ("format", "about") + tuple(KEYS)
DIGEST_RE = re.compile(r"sha256:[0-9a-f]{64}\Z")
TAG_RE = re.compile(r"[a-z0-9][a-z0-9._/-]*:[A-Za-z0-9._-]+\Z")
SNAPSHOT_RE = re.compile(r"[0-9]{8}T[0-9]{6}Z\Z")
SUITE_RE = re.compile(r"[a-z]+\Z")
VERSION_RE = re.compile(r"([0-9]+:)?[0-9][A-Za-z0-9.+~-]*\Z")
USER_RE = re.compile(r"[a-z][a-z0-9_-]{0,31}\Z")
HOME_RE = re.compile(r"/[A-Za-z0-9._/-]+\Z")
ID_MIN, ID_MAX = 1000, 65533       # design: a uid or gid of the image's user, never root's or a system account's
FORMS = {"image.tag": "REPO:TAG", "image.id": "sha256:<64 hex>", "image.config_digest": "sha256:<64 hex>",
         "debian.snapshot": "a snapshot time YYYYMMDDTHHMMSSZ", "debian.suite": "a Debian release's lowercase name",
         "debian.version": "a Debian version, [EPOCH:]VERSION", "user.name": "a user name other than root",
         "user.uid": "an int from %d to %d" % (ID_MIN, ID_MAX), "user.gid": "an int from %d to %d" % (ID_MIN, ID_MAX),
         "user.home": "an absolute path"}

Runner = Callable[[Sequence[str], float], Tuple[int, str]]


class PinError(Exception):
    """The pin file or images.json's base cannot give what a command needs; nothing has run."""


def _shown(v: object) -> str:
    return "".join(c if " " <= c <= "~" else "?" for c in repr(v))[:80]


def _named(v: object) -> str:
    """A key as it is written, printable, never quoted."""
    return "".join(c if " " <= c <= "~" else "?" for c in str(v))[:40]


def _unset(v: object) -> bool:
    return v is None or v == UNVERIFIED


def _run(argv: Sequence[str], timeout: float) -> Tuple[int, str]:
    p = subprocess.run(list(argv), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                       timeout=timeout, check=False)
    return p.returncode, p.stdout.decode("utf-8", "replace")


# --- the pins --------------------------------------------------------------------------------------------------------

def load(pins: Path = PINS) -> Dict[str, Any]:
    try:
        doc = json.loads(Path(pins).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise PinError("%s cannot be read as JSON (%s)" % (Path(pins).name, exc.__class__.__name__)) from None
    if not isinstance(doc, dict):
        raise PinError("%s is not an object" % Path(pins).name)
    return doc


def _form(field: str, v: object) -> bool:
    """Whether a set value is in its field's form."""
    if field in ("image.id", "image.config_digest"):
        return isinstance(v, str) and bool(DIGEST_RE.match(v))
    if field == "image.tag":
        return isinstance(v, str) and bool(TAG_RE.match(v))
    if field == "debian.snapshot":
        return isinstance(v, str) and bool(SNAPSHOT_RE.match(v))
    if field == "debian.suite":
        return isinstance(v, str) and bool(SUITE_RE.match(v))
    if field == "debian.version":
        return isinstance(v, str) and bool(VERSION_RE.match(v))
    if field == "user.name":
        return isinstance(v, str) and bool(USER_RE.match(v)) and v != "root"
    if field in ("user.uid", "user.gid"):
        return type(v) is int and ID_MIN <= v <= ID_MAX
    if field == "user.home":
        return isinstance(v, str) and bool(HOME_RE.match(v)) and ".." not in v.split("/")
    return False


def problems_of(doc: Any, may_be_unset: Sequence[str] = ("image.id", "image.config_digest"),
                heads: Sequence[str] = tuple(KEYS)) -> Tuple[List[str], List[str]]:
    """(the fields unset that may not be, every other problem) of a pin file's document, for the parts heads names (and
    its top level when it names every part)."""
    unset: List[str] = []
    bad: List[str] = []
    if not isinstance(doc, dict):
        return unset, ["the pin file is not an object"]
    if tuple(heads) == tuple(KEYS):
        for key in doc:
            if key not in TOP_KEYS:
                bad.append("unknown key %s" % _named(key))
    if doc.get("format") != 1:
        bad.append("format %s is not 1" % _shown(doc.get("format")))
    for head in heads:
        keys = KEYS[head]
        part = doc.get(head)
        if not isinstance(part, dict):
            bad.append("missing key %s" % head if head not in doc else "%s is not an object" % head)
            continue
        for key in part:
            if key not in keys:
                bad.append("unknown key %s.%s" % (head, _named(key)))
        for key in keys:
            field = "%s.%s" % (head, key)
            if key not in part:
                bad.append("missing key %s" % field)
            elif _unset(part[key]):
                if field not in may_be_unset:
                    unset.append(field)
            elif not _form(field, part[key]):
                bad.append("%s %s is not %s" % (field, _shown(part[key]), FORMS[field]))
    return unset, bad


def _refuse(pins: Path, unset: List[str], bad: List[str]) -> None:
    if unset or bad:
        parts = []
        if unset:
            parts.append("unset (the build step writes the image's two): " + ", ".join(unset))
        if bad:
            parts.append("; ".join(bad))
        raise PinError("%s is refused: %s" % (Path(pins).name, "; ".join(parts)))


def image_pin(pins: Path = PINS) -> Dict[str, str]:
    """{tag, id, config_digest} of the image; PinError naming every field unset or outside its form."""
    doc = load(pins)
    unset, bad = problems_of(doc, may_be_unset=(), heads=("image",))
    _refuse(pins, unset, bad)
    part = doc["image"]
    return {"tag": part["tag"], "id": part["id"], "config_digest": part["config_digest"]}


def user(pins: Path = PINS) -> Tuple[int, int, str]:
    """(uid, gid, home) of the image's user; PinError naming every user field unset or outside its form."""
    doc = load(pins)
    unset, bad = problems_of(doc, heads=("user",))
    _refuse(pins, unset, bad)
    part = doc["user"]
    return part["uid"], part["gid"], part["home"]


def base(images: Path = IMAGES) -> Dict[str, str]:
    """images.json base.python: repo, tag, arm64_manifest, version (read only)."""
    try:
        doc = json.loads(Path(images).read_text(encoding="utf-8"))
        b = doc["base"]["python"]
        got = {k: b[k] for k in ("repo", "tag", "arm64_manifest", "version")}
    except (OSError, ValueError, KeyError, TypeError):
        raise PinError("images.json names no base.python with repo, tag, arm64_manifest and version") from None
    if not all(isinstance(v, str) and v for v in got.values()) or not DIGEST_RE.match(got["arm64_manifest"]):
        raise PinError("images.json's base.python is not repo, tag, version and an arm64_manifest sha256:<64 hex>")
    return got


# --- the recipe ------------------------------------------------------------------------------------------------------

def render(pins: Path = PINS, images: Path = IMAGES) -> str:
    """The recipe from the pins and images.json's base; PinError naming every field unset or outside its form."""
    doc = load(pins)
    unset, bad = problems_of(doc)
    b = base(images)
    deb, usr = doc.get("debian"), doc.get("user")
    if isinstance(deb, dict) and isinstance(deb.get("suite"), str) and not b["version"].endswith("-" + deb["suite"]):
        bad.append("debian.suite %s is not the base's Debian release (images.json base.python version %s)"
                   % (_shown(deb["suite"]), _shown(b["version"])))
    _refuse(pins, unset, bad)
    assert isinstance(deb, dict) and isinstance(usr, dict)
    return "\n".join([
        "# adb.Dockerfile -- the adb tool image for the AAOS bridge's sink on the Orin (sdv/aaos)",
        "#",
        "# Rendered by sdv/aaos/adb_image.py from adb_image.json and sdv/stack/images.json's base (read only); `adb_image.py",
        "# check` holds this file equal to the rendering: edit the pin file and render again, never this file by hand.",
        "# The base is the stack's Python image by its arm64 manifest digest. One Debian package, adb, at a pinned version",
        "# from a pinned snapshot of the Debian archive (apt brings its own dependencies). A non-root user; its home is a",
        "# tmpfs at run time (vhal_orin.py), so adb's key lives for one session only. Built for linux/arm64 only, in a",
        "# separate step; no command of adb_image.py builds it.",
        "FROM %s:%s@%s" % (b["repo"], b["tag"], b["arm64_manifest"]),
        "",
        'LABEL sdv.aaos.adb_image="1" \\',
        '      org.opencontainers.image.title="sdv-aaos-adb"',
        "",
        "RUN rm -f /etc/apt/sources.list /etc/apt/sources.list.d/* \\",
        " && echo 'deb [check-valid-until=no] https://snapshot.debian.org/archive/debian/%s/ %s main' \\"
        % (deb["snapshot"], deb["suite"]),
        "    > /etc/apt/sources.list.d/snapshot.list \\",
        " && apt-get update \\",
        " && apt-get install -y --no-install-recommends %s=%s \\" % (PACKAGE, deb["version"]),
        " && rm -rf /var/lib/apt/lists/* \\",
        " && groupadd --gid %d %s \\" % (usr["gid"], usr["name"]),
        " && useradd --uid %d --gid %d --home-dir %s --no-create-home --shell /usr/sbin/nologin %s"
        % (usr["uid"], usr["gid"], usr["home"], usr["name"]),
        "",
        "ENV HOME=%s" % usr["home"],
        "USER %d:%d" % (usr["uid"], usr["gid"]),
        "ENTRYPOINT []",
        "",
    ])


def check(pins: Path = PINS, images: Path = IMAGES, recipe: Path = RECIPE) -> List[str]:
    """Every problem of the pin file (the image's ID and config digest may be unset) and of the recipe against its
    rendering; [] when there is none."""
    try:
        doc = load(pins)
    except PinError as exc:
        return [str(exc)]
    unset, bad = problems_of(doc)
    out = ["%s is unset" % f for f in unset] + bad
    if out:
        return out
    try:
        want = render(pins, images)
    except PinError as exc:
        return [str(exc)]
    try:
        have = Path(recipe).read_text(encoding="utf-8")
    except OSError as exc:
        return ["%s cannot be read (%s)" % (Path(recipe).name, exc.__class__.__name__)]
    if have != want:
        return ["%s differs from the rendering of %s: render it again" % (Path(recipe).name, Path(pins).name)]
    return []


# --- save and verify -------------------------------------------------------------------------------------------------

def _inspect(run: Runner, docker: str, pin: Dict[str, str]) -> List[str]:
    """bundle.py's loaded_problems for the pinned ID: present, that ID, linux/arm64."""
    rc, text = run([docker, "image", "inspect", pin["id"]], QUERY_S)
    info: Optional[Dict[str, Any]] = None
    why = ""
    if rc != 0:
        why = bd.tail(text) or "exit %d" % rc
    else:
        try:
            data = json.loads(text)
            if isinstance(data, list) and len(data) == 1 and isinstance(data[0], dict):
                info = data[0]
            else:
                why = "docker image inspect printed no single record"
        except ValueError:
            why = "docker image inspect printed no JSON"
    return bd.loaded_problems(NAME, pin, info, why)


def _save_checked(run: Runner, docker: str, pin: Dict[str, str], tar: Path) -> List[str]:
    """`docker save -o TAR ID`, then bundle.py's check of the tar against the pin."""
    rc, text = run([docker, "save", "-o", str(tar), pin["id"]], SAVE_S)
    if rc != 0:
        return ["docker save %s: exit %d (%s)" % (pin["id"], rc, bd.tail(text))]
    if not tar.is_file():
        return ["docker save %s wrote no %s" % (pin["id"], tar.name)]
    try:
        _report, problems = bd.check_images_tar(tar, {NAME: pin})
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        return ["%s cannot be read as a docker save tar (%s)" % (tar.name, exc.__class__.__name__)]
    return problems


def save(out_dir: str, run: Runner, docker: str, pins: Path, err: IO[str]) -> int:
    pin = image_pin(pins)
    try:
        out = bd.outside_repo(Path(out_dir))
    except bd.BundleError as exc:
        raise PinError(str(exc)) from None
    tar = out / TAR
    sums = out / (TAR + ".sha256")
    if tar.exists() or sums.exists():
        print("adb_image: refused: %s is already there: save writes a new one only" % tar, file=err, flush=True)
        return 1
    problems = _inspect(run, docker, pin)
    if problems:
        print("adb_image: refused: %s" % "; ".join(problems), file=err, flush=True)
        return 1
    out.mkdir(parents=True, exist_ok=True)
    problems = _save_checked(run, docker, pin, tar)
    if problems:
        tar.unlink(missing_ok=True)
        print("adb_image: refused: the saved tar is not the pin, removed: %s" % "; ".join(problems), file=err, flush=True)
        return 1
    digest = bd.sha256_file(tar)
    sums.write_text("%s  %s\n" % (digest, TAR), encoding="utf-8")
    print("adb_image: saved %s and %s" % (tar, sums.name), file=err, flush=True)
    return 0


def verify_loaded(run: Runner, docker: str, pins: Path, out: IO[str], err: IO[str]) -> int:
    pin = image_pin(pins)
    problems = _inspect(run, docker, pin)
    if not problems:
        with tempfile.TemporaryDirectory(prefix="sdv-aaos-adb-") as tmp:
            problems = _save_checked(run, docker, pin, Path(tmp) / TAR)
    if problems:
        print("adb_image: verify --loaded failed: %s" % "; ".join(problems), file=err, flush=True)
        return 1
    print("adb_image: verify --loaded passed: %s present as %s, its config digest the pin's" % (pin["id"], PLATFORM),
          file=out, flush=True)
    return 0


# --- the CLI ---------------------------------------------------------------------------------------------------------

def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="adb_image.py", description="The adb tool image for the AAOS bridge's sink on the Orin (sdv/aaos).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("render", help="print the recipe rendered from the pin file and images.json's base")
    sub.add_parser("check", help="adb.Dockerfile equals the rendering, and the pin file is well formed")
    s = sub.add_parser("save", help="the PC: docker save of the pinned ID to DIR/%s, with its sha256" % TAR)
    s.add_argument("--out", required=True, metavar="DIR", help="a directory outside the repo")
    v = sub.add_parser("verify", help="the Orin: the pinned ID present as linux/arm64 with the pin's config digest")
    v.add_argument("--loaded", action="store_true", required=True, help="check the image loaded in the daemon")
    return ap


def main(argv: Optional[Sequence[str]] = None, run: Optional[Runner] = None,
         which: Callable[[str], Optional[str]] = shutil.which, out: Optional[IO[str]] = None, err: Optional[IO[str]] = None,
         pins: Path = PINS, images: Path = IMAGES, recipe: Path = RECIPE) -> int:
    args = parser().parse_args(argv)
    out = out if out is not None else sys.stdout
    err = err if err is not None else sys.stderr
    run = run or _run
    try:
        if args.cmd == "render":
            out.write(render(pins, images))
            out.flush()
            return 0
        if args.cmd == "check":
            problems = check(pins, images, recipe)
            for p in problems:
                print("adb_image: %s" % p, file=err, flush=True)
            if not problems:
                print("adb_image: check passed: %s is the rendering of %s" % (Path(recipe).name, Path(pins).name), file=out, flush=True)
            return 1 if problems else 0
        image_pin(pins)                     # an unset or malformed pin refuses before docker is looked for
        docker = which("docker")
        if docker is None:
            raise PinError("docker not found on PATH")
        if args.cmd == "save":
            return save(args.out, run, docker, pins, err)
        return verify_loaded(run, docker, pins, out, err)
    except PinError as exc:
        print("adb_image: refused: %s" % exc, file=err, flush=True)
        return 1
    except (OSError, subprocess.SubprocessError) as exc:
        print("adb_image: refused: a docker call failed (%s)" % exc.__class__.__name__, file=err, flush=True)
        return 1


if __name__ == "__main__":
    sys.exit(main())
