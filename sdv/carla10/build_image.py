#!/usr/bin/env python3
"""build_image.py -- copy CARLA 1.0's client wheel out of its server image, build CARLA 1.0's client image,
sdv-carla10client (sdv/carla10; SDV Phase 9's CARLA 1.0 switch), and read its proof.

The switch's specification, its 4.1 and 4.2 (the project's local design notes; not in this tree). Run in WSL, from the
repo root, where Docker Engine runs:

    python3 sdv/carla10/build_image.py wheel --out DIR
    python3 sdv/carla10/build_image.py build --wheels DIR [--proof]
    python3 sdv/carla10/build_image.py proof [--image ID]          (default: images.json's carla10client.amd64.id)

THE WHEEL. `wheel` copies the one wheel wheel.lock names out of the CARLA 1.0 server image (images.json's carla10: the
repository at its manifest digest, which under the containerd store is also the store's ID; refused unless the store
answers that ID, and nothing is pulled) into DIR: `docker create --pull never --platform linux/amd64 --network none` of
the image by digest under a name of the script's own (wheel_container_name; created, never started), `docker cp` of
WHEEL_DIR_IN_SERVER/<the lock's file> and `docker rm` of the container, whatever ended the create or the copy (a docker
failure, a timeout or an interrupt, which then goes on): by its ID, or by its name when a create that timed out or was
interrupted gave no ID; a create docker answered with an error made nothing and is followed by no rm. The copied file
must be a regular file with the lock's sha256, or it is removed and refused; a copy that failed leaves nothing at the
wheel's path. A container that cannot be removed fails the run with its ID and name, after the copy was checked. DIR may
not lie inside the repo (the wheel is never committed), judged by file identity as well as by the path's spelling, and a
file of the wheel's name already there is never overwritten.

THE BUILD, on sdv/carlaif/build_image.py's pattern without its pin, amd64 only. --wheels is a folder holding the wheel
wheel.lock names; its sha256 must be the lock's. Nothing is fetched: the base must already be in the image store (read
with `docker image inspect` by images.json's autoware2 index digest), and the build runs with --pull=false and
--network=none. It stages a context outside the repo (under ~/sdv-cache/carla10client-build/, SDV_CACHE moves the root;
removed after the build): the Dockerfile, wheel.lock, sdv/aw/aw-entrypoint.sh as aw-entrypoint.sh and wheels/<the wheel>
(hashed again as staged), and nothing else: every project tool the image runs is mounted from the export. Before building
it checks that the Dockerfile's one FROM (its keyword read in any case and after leading whitespace, as docker reads it)
is the Autoware image by images.json's autoware2.amd64 manifest digest (never a tag) and that no other line names an image
(a COPY or ADD --from=, a RUN --mount from= that is not a stage name, a `# syntax=` directive), and reads the host check
(sdv/aw/hostcheck.sh); a reading that fails stops it. It builds with `docker build -q --provenance=false --sbom=false
--pull=false --network=none` (check_build_argv refuses an argument vector with provenance or an SBOM other than false, or
any attestation), with the three labels as build arguments. It reads the built image's config digest from a `docker save`
stream of its ID (the manifest and the config each checked against its digest by sdv/arm64/a64scan.py's reader; the
config's platform linux/amd64) and refuses a config whose entrypoint is not the project's, whose user is not aw or whose
three labels are not the ones given, before anything is proved or pinned. It reads the host check again and compares the
two readings; a build that fails after the first reading reads it again too. It prints one JSON record: the image ID, the
config digest, the tag, the labels, the base, the build's argument vector, the sha256 of the Dockerfile and of every
staged file, the host check's two readings, and `pin`, the carla10client entry for sdv/stack/images.json ({"amd64": {id,
config_digest, tag, lock}, "labels": {...}}), entered by hand. An image this tag named before and the rebuild left
untagged is removed (the tag is this script's alone), unless it is the one images.json's carla10client.amd64 pins, which
the runs take by its ID and which stays until a re-pin; nothing else is pruned.

THE PROOF (--proof, or the proof command on an image already built), read inside the image by its ID under the project's
flags (--rm --network none --pull never --platform linux/amd64 --user aw --cap-drop ALL --security-opt no-new-privileges
--entrypoint /sdv-aw/aw-entrypoint.sh, the tree's sdv/aw mounted read-only and nothing else) and with the environment a
run gives (LAUNCH_ENV: the venv's bin first), in one Python process: which python3 runs, the venv's base prefix (the
system's install under /usr; it does not tell which python3 made the venv, since a venv the base image's own
/opt/autoware-venv/bin/python3 makes has the same one) and the command its pyvenv.cfg records (VENV_COMMAND: the
system's /usr/bin/python3, the one line where the two venvs differ), carla's version, module and client version, rclpy
and the message modules the 1.0 client and its nodes import (MSG_MODULES), the distributions the venv holds, what
/opt/sdv-carla10 holds and whether /sdv exists; proof_problems judges them. The tree's sdv/aw is mounted over /sdv-aw,
as every run mounts it, so the entrypoint that runs is the tree's: the baked entrypoint is never run, and the build
holds it instead, its bytes by the sources label (the staged file's sha256), its path by the config's entrypoint and its
mode by the Dockerfile's chmod. The record is a functional result: it stays with the run, never in a tree file.

Standard library only (and sdv/arm64/a64scan.py, loaded by its file, for the save stream). Does not demonstrate: that the
client reaches a 1.0 server, that a project tool mounted into the image runs, or anything on an arm64 host (no arm64
image is built: the server image, and so its wheels, are linux/amd64 alone).
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import importlib.util
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
IMAGES_FILE = REPO / "sdv" / "stack" / "images.json"
A64SCAN_FILE = REPO / "sdv" / "arm64" / "a64scan.py"
HOSTCHECK = REPO / "sdv" / "aw" / "hostcheck.sh"
ENTRYPOINT_SRC = REPO / "sdv" / "aw" / "aw-entrypoint.sh"

TAG = "sdv-carla10client:local"
ENTRY = "carla10client"                                     # images.json's entry of this image
SERVER_ENTRY = "carla10"                                    # images.json's entry of the server image the wheel comes from
DOCKERFILE = HERE / "Dockerfile"
LOCK = HERE / "wheel.lock"
LOCK_REL = "sdv/carla10/wheel.lock"
BASE_REPO = "ghcr.io/autowarefoundation/autoware"
BASE_ENTRY = "autoware2"                                    # images.json's entry of the base: Autoware 2.1.0
SERVER_REPO = "carlasim/carla"
WHEEL_DIR_IN_SERVER = "/workspace/PythonAPI/carla/dist"     # where the server image keeps its client wheels
WHEEL_CONTAINER_PREFIX = "sdv-carla10-wheel-"               # take_wheel's container names: this, the process ID, 8 random hex
SHA_RE = re.compile(r"sha256:[0-9a-f]{64}")
FROM_RE = re.compile(r"^\s*FROM(?:\s(.*))?$", re.IGNORECASE)     # a FROM instruction as docker reads one; group 1: what follows
# Where else a Dockerfile names an image: COPY/ADD --from=X, RUN --mount=...,from=X, a `# syntax=` parser directive.
FROM_OPT_RE = re.compile(r"(?:^|\s)--from[=\s]+(\S+)", re.IGNORECASE)
MOUNT_RE = re.compile(r"(?:^|\s)--mount[=\s]+(\S+)", re.IGNORECASE)
SYNTAX_RE = re.compile(r"^\s*#\s*syntax\s*=\s*(\S*)", re.IGNORECASE)
STAGE_RE = re.compile(r"^\s*FROM\s+\S+\s+AS\s+(\S+)\s*$", re.IGNORECASE)
ENTRYPOINT_IN_IMAGE = "/sdv-aw/aw-entrypoint.sh"           # the Dockerfile's COPY target and ENTRYPOINT
IMAGE_USER = "aw"                                           # the Dockerfile's USER: the base's own user (uid 1000)
VENV = "/opt/sdv-carla10/venv"
OPT_DIR = "/opt/sdv-carla10"                                # holds the venv and nothing else
WHEEL_VERSION = "1.0"
# What every command of this image is run under, after the entrypoint's two setup files: the venv's bin first, so that
# python3 is the venv's Python, which sees carla and, through the PYTHONPATH the setup files set, rclpy and the messages.
LAUNCH_ENV = "export PATH=%s/bin:$PATH" % VENV
# What sdv.carla10client.sources_sha256 covers: the project files the build stages, in path order (the Dockerfile is held
# to its text by the tests, the wheel by its own label).
PROJECT_SOURCES = ("sdv/aw/aw-entrypoint.sh", "sdv/carla10/wheel.lock")
LABEL_KEYS = ("sdv.carla10client.base_digest", "sdv.carla10client.sources_sha256", "sdv.carla10client.wheel_sha256")
# The message modules the 1.0 path's project tools import beside rclpy: the
# detected objects, /initialpose's pose, and the odometry of arm A's node.
MSG_MODULES = ("geometry_msgs.msg", "nav_msgs.msg", "autoware_perception_msgs.msg")
VENV_DISTS = ("carla", "pip")                               # what the venv may hold: the wheel, and the pip venv made
# The venv's sys.base_prefix: the system's install under /usr. It does not tell which python3 made the venv: a base
# prefix is never a venv, so a venv the base's own venv's python3 makes (/opt/autoware-venv, first on PATH by the base's
# ENV) reads /usr too. The command line its pyvenv.cfg records does tell: the Dockerfile names /usr/bin/python3.
VENV_BASE_PREFIX = "/usr"
VENV_COMMAND = "/usr/bin/python3 -m venv --system-site-packages " + VENV
CACHE = Path(os.environ.get("SDV_CACHE", "~/sdv-cache")).expanduser()
SAVE_BLOB_LIMIT = 4 << 20       # a save stream's blobs kept to read the manifest and its config (sdv/stack/stack.py's bound)
LOCK_RE = re.compile(r"^([a-z0-9-]+)==(\S+) \\\n\s+--hash=sha256:([0-9a-f]{64})\n\s+# (\S+\.whl)$", re.M)
# The proof's reads, by /usr/bin/env python3 under LAUNCH_ENV, in one process: one JSON line between two marker lines.
PROOF_PY = r"""
import importlib, importlib.metadata, json, os, shutil, sys, sysconfig
out = {"python3": shutil.which("python3"), "executable": sys.executable, "base_prefix": sys.base_prefix}
try:
    with open(os.path.join(sys.prefix, "pyvenv.cfg"), encoding="utf-8") as cfg:
        out["venv_command"] = [ln.split("=", 1)[1].strip() for ln in cfg if ln.split("=", 1)[0].strip() == "command"]
except Exception as err:
    out["venv_command"] = "error: %s: %s" % (type(err).__name__, err)
import carla
out["carla_file"] = carla.__file__
out["carla_version"] = importlib.metadata.version("carla")
try:
    out["client_version"] = carla.Client("127.0.0.1", 2000).get_client_version()
except Exception as err:
    out["client_version"] = "error: %s" % err
try:
    import rclpy
    out["rclpy_file"] = rclpy.__file__
except Exception as err:
    out["rclpy_file"] = "error: %s: %s" % (type(err).__name__, err)
mods = {}
for name in MSG_MODULES:
    try:
        mods[name] = importlib.import_module(name).__file__
    except Exception as err:
        mods[name] = "error: %s: %s" % (type(err).__name__, err)
out["msg_modules"] = mods
site = sorted({sysconfig.get_paths()[k] for k in ("purelib", "platlib")})
out["venv_dists"] = sorted({(d.metadata["Name"] or "").lower() for d in importlib.metadata.distributions(path=site)})
out["opt_sdv_carla10"] = sorted(os.listdir(OPT_DIR)) if os.path.isdir(OPT_DIR) else None
out["sdv_dir"] = os.path.exists("/sdv")
print("== reads")
print(json.dumps(out, sort_keys=True))
print("== end")
""".replace("MSG_MODULES", repr(MSG_MODULES)).replace("OPT_DIR", repr(OPT_DIR))


class BuildError(RuntimeError):
    pass


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def inside_repo(path: Path) -> bool:
    """Whether path, resolved, is the repo or lies below it: by its spelling, or by file identity, since on a case-insensitive
    file system (drvfs under WSL) another spelling of the repo's path names the same folder and is no prefix of the repo's.
    Each folder of the path that exists, from the nearest one up, is compared with the repo by os.path.samefile."""
    p, r = Path(path).resolve(), Path(REPO).resolve()
    if p == r or str(p).startswith(str(r) + os.sep):
        return True
    for q in (p, *p.parents):
        try:
            if os.path.samefile(q, r):
                return True
        except OSError:
            continue
    return False


def read_lock(path: Optional[Path] = None) -> Dict[str, str]:
    """The lock's one pin: name, version, sha256 and the wheel's file name."""
    p = path if path is not None else LOCK
    text = Path(p).read_text(encoding="ascii")
    pins = LOCK_RE.findall(text)
    if len(pins) != 1 or len(re.findall(r"^[a-z0-9-]+==", text, re.M)) != 1:
        raise BuildError("the lock %s holds %d pins with a hash and a wheel file, not one" % (p, len(pins)))
    name, version, sha, wheel = pins[0]
    if (name, version) != ("carla", WHEEL_VERSION):
        raise BuildError("the lock %s pins %s==%s, not carla==%s" % (p, name, version, WHEEL_VERSION))
    return {"name": name, "version": version, "sha256": sha, "file": wheel}


def project_files() -> Dict[str, Path]:
    """PROJECT_SOURCES' paths as this build reads them (the module's own, so that they can be moved together)."""
    return {"sdv/aw/aw-entrypoint.sh": ENTRYPOINT_SRC, "sdv/carla10/wheel.lock": LOCK}


def sources_sha256() -> str:
    """sha256 of `<sha256>  <path>\\n` for each of PROJECT_SOURCES in order (sha256sum's lines): the sources label."""
    files = project_files()
    lines = "".join("%s  %s\n" % (sha256_file(files[rel]), rel) for rel in PROJECT_SOURCES)
    return hashlib.sha256(lines.encode("ascii")).hexdigest()


def labels(images: Dict[str, Any]) -> Dict[str, str]:
    """The three labels: the base digest (images.json's autoware2.amd64 manifest digest), the staged project files' digest,
    the wheel's sha256 (the lock's)."""
    return {"sdv.carla10client.base_digest": images[BASE_ENTRY]["amd64"]["manifest_digest"],
            "sdv.carla10client.sources_sha256": sources_sha256(), "sdv.carla10client.wheel_sha256": read_lock()["sha256"]}


def server_ref(images: Dict[str, Any]) -> str:
    """The server image's reference, SERVER_REPO@<images.json's carla10.amd64.manifest_digest>: refused unless the entry
    names that repository, its digest is sha256:<64 hex> and its image_id is that digest (a single-platform manifest with no
    index: the containerd store's ID is the manifest digest)."""
    e = images[SERVER_ENTRY]
    amd = e["amd64"]
    digest = amd.get("manifest_digest")
    if e.get("repo") != SERVER_REPO:
        raise BuildError("images.json's %s names the repo %r, not %s" % (SERVER_ENTRY, e.get("repo"), SERVER_REPO))
    if not isinstance(digest, str) or not SHA_RE.fullmatch(digest):
        raise BuildError("images.json's %s.amd64.manifest_digest %r is not sha256:<64 hex>" % (SERVER_ENTRY, digest))
    if amd.get("image_id") != digest:
        raise BuildError("images.json's %s.amd64.image_id %r is not its manifest digest %s" % (SERVER_ENTRY, amd.get("image_id"), digest))
    return "%s@%s" % (SERVER_REPO, digest)


def other_images(text: str) -> List[str]:
    """What a Dockerfile names as an image beside its FROM lines: a `# syntax=` parser directive (BuildKit's frontend image,
    looked for on any comment line), and every COPY or ADD --from= and RUN --mount=...,from= whose value is not a stage name
    a `FROM ... AS name` declares (docker reads stage names in any case). Continued lines are joined first, comment and
    empty lines skipped as docker skips them, also inside a continued instruction."""
    out: List[str] = []
    instructions: List[str] = []
    pending = ""
    for ln in text.splitlines():
        m = SYNTAX_RE.match(ln)
        if m is not None:
            out.append("# syntax=%s" % m.group(1))
        if not ln.strip() or ln.lstrip().startswith("#"):
            continue
        if ln.rstrip().endswith("\\"):
            pending += ln.rstrip()[:-1] + " "
            continue
        instructions.append(pending + ln)
        pending = ""
    if pending:
        instructions.append(pending)
    stages = {m.group(1).lower() for m in (STAGE_RE.match(i) for i in instructions) if m is not None}
    for ins in instructions:
        word = ins.strip().split(None, 1)[0].upper() if ins.strip() else ""
        named = FROM_OPT_RE.findall(ins) if word in ("COPY", "ADD") else []
        if word == "RUN":
            for opt in MOUNT_RE.findall(ins):
                named += [kv.split("=", 1)[1] for kv in opt.split(",") if kv.lower().startswith("from=")]
        out += ["%s --from=%s" % (word, v) for v in named if v.strip("\"'").lower() not in stages]
    return out


def check_inputs(images: Dict[str, Any]) -> str:
    """The Dockerfile's one FROM, which must be BASE_REPO@<images.json's autoware2.amd64 manifest digest> (never a tag), and
    no other image named in it (other_images); every project file present. Returns the FROM's reference."""
    want = "%s@%s" % (BASE_REPO, images[BASE_ENTRY]["amd64"]["manifest_digest"])
    text = DOCKERFILE.read_text(encoding="utf-8")
    found = (FROM_RE.match(ln) for ln in text.splitlines())
    froms = [(m.group(1) or "").strip() for m in found if m is not None]
    if froms != [want]:
        raise BuildError("the Dockerfile's FROM lines are %s, not the one %s (images.json's %s.amd64 manifest digest)" % (froms, want, BASE_ENTRY))
    others = other_images(text)
    if others:
        raise BuildError("the Dockerfile names another image beside its FROM (by tag or digest, a second base nothing pins): %s"
                         % "; ".join(others))
    missing = [rel for rel, src in project_files().items() if not src.is_file()]
    if missing:
        raise BuildError("missing project files: %s" % missing)
    return want


def check_wheel(wheels: Path, lock: Dict[str, str]) -> Path:
    """The lock's wheel in the folder, a regular file, its sha256 the lock's."""
    f = Path(wheels) / lock["file"]
    if not f.is_file() or f.is_symlink():
        raise BuildError("no wheel %s in %s (the lock's file, a regular file)" % (lock["file"], wheels))
    got = sha256_file(f)
    if got != lock["sha256"]:
        raise BuildError("the wheel %s has sha256 %s, not the lock's %s" % (f, got, lock["sha256"]))
    return f


def check_build_argv(argv: Sequence[str]) -> None:
    """docker build's argument vector must carry --provenance=false and --sbom=false, each once, and no other provenance,
    SBOM or attestation argument (an attestation would carry the build's time into the image)."""
    wanted = {"--provenance=false", "--sbom=false"}
    risky = [a for a in argv if a.startswith(("--provenance", "--sbom", "--attest"))]
    if sorted(risky) != sorted(wanted):
        raise BuildError("docker build's provenance, sbom and attest arguments are %s, not exactly --provenance=false and --sbom=false" % risky)


def docker(*args: str, timeout: float = 120) -> str:
    p = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout)
    if p.returncode != 0:
        raise BuildError("docker %s: exit %d: %s" % (" ".join(args[:2]), p.returncode, (p.stderr or p.stdout).strip()[-2000:]))
    return p.stdout.strip()


def docker_stream(*args: str) -> "subprocess.Popen[bytes]":
    """`docker ARGS` with its stdout and stderr as pipes, for the save stream read as it comes (a seam the tests replace)."""
    return subprocess.Popen(["docker", *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def image_id(ref: str) -> Optional[str]:
    p = subprocess.run(["docker", "image", "inspect", "--format", "{{.Id}}", ref], capture_output=True, text=True, timeout=60)
    return p.stdout.strip() if p.returncode == 0 else None


def _store_id(ref: str) -> str:
    """The store's ID for ref, or "" when the store has no such image (a read only: nothing is pulled)."""
    try:
        return docker("image", "inspect", "--format", "{{.Id}}", ref)
    except BuildError:
        return ""


def check_base(images: Dict[str, Any]) -> str:
    """The base in the image store, read by images.json's autoware2 index digest (under the containerd store a pulled
    image's ID is its index digest): absent, it is refused and nothing is pulled."""
    ref = "%s@%s" % (BASE_REPO, images[BASE_ENTRY]["index_digest"])
    got = _store_id(ref)
    if got != images[BASE_ENTRY]["index_digest"]:
        raise BuildError("the base %s is not in the image store (read %r): nothing is pulled; the base is kept, never fetched" % (ref, got))
    return ref


def check_server(images: Dict[str, Any]) -> str:
    """The server image in the image store by server_ref, its ID images.json's carla10.amd64.image_id: absent or another
    ID, it is refused and nothing is pulled."""
    ref = server_ref(images)
    want = images[SERVER_ENTRY]["amd64"]["image_id"]
    got = _store_id(ref)
    if got != want:
        raise BuildError("the server image %s is not in the image store as %s (read %r): nothing is pulled" % (ref, want, got))
    return ref


def wheel_container_name() -> str:
    """A name of this script's own for take_wheel's container, so that one whose create gave no ID (timed out or interrupted
    after the daemon made it) can still be found and removed: WHEEL_CONTAINER_PREFIX, the process ID, eight random hex."""
    return "%s%d-%s" % (WHEEL_CONTAINER_PREFIX, os.getpid(), secrets.token_hex(4))


def _said(exc: BaseException) -> str:
    """A failure in words: a BuildError's own, any other with its type (a timeout's, an interrupt's)."""
    return str(exc) if isinstance(exc, BuildError) else ("%s %s" % (type(exc).__name__, exc)).strip()


def _remove_copy(dst: Path) -> None:
    """Whatever stands at dst, which take_wheel found absent before its copy: a folder (never followed through a symlink)
    removed with what it holds, anything else unlinked."""
    if dst.is_dir() and not dst.is_symlink():
        shutil.rmtree(dst)
    elif dst.exists() or dst.is_symlink():
        dst.unlink()


def _removal_failure(cid: Optional[str], name: str) -> Optional[str]:
    """docker rm of take_wheel's container, by its ID, or by its name when the create gave none: None when nothing is left
    (by name, docker's "No such container" means the create made none), else why the removal failed."""
    try:
        docker("rm", cid if cid is not None else name)
    except (BuildError, subprocess.TimeoutExpired, OSError) as exc:
        if cid is None and "No such container" in str(exc):
            return None
        return _said(exc)
    return None


def take_wheel(images: Dict[str, Any], out: Path) -> Dict[str, Any]:
    """The lock's wheel copied out of the server image into out (the `wheel` command): the folder outside the repo and no
    file of the wheel's name in it, the server found in the store by digest, a container created under wheel_container_name
    (never started), the one file copied, the container removed whatever ended the create or the copy, the copy checked
    against the lock (removed if it fails), and then the first failure raised: the removal's (naming the container and
    saying what became of the copy, the cause the failure before it), the create's or the copy's (as it was raised, a
    timeout and an interrupt included), the check's."""
    lock = read_lock()
    out = Path(out)
    if inside_repo(out):
        raise BuildError("the wheel's folder %s is inside the repo: the wheel is never kept in the tree" % out)
    dst = out / lock["file"]
    if dst.exists() or dst.is_symlink():
        raise BuildError("%s exists: nothing is overwritten" % dst)
    ref = check_server(images)
    out.mkdir(parents=True, exist_ok=True)
    name = wheel_container_name()
    cid: Optional[str] = None
    failed: Optional[BaseException] = None
    try:
        cid = docker("create", "--pull", "never", "--platform", "linux/amd64", "--network", "none", "--name", name, ref)
        docker("cp", "%s:%s/%s" % (cid, WHEEL_DIR_IN_SERVER, lock["file"]), str(out))
    except BaseException as exc:        # a docker failure, a timeout or an interrupt: held until the container is dealt with
        failed = exc
    left: Optional[str] = None
    # A create docker answered with an error, or that never ran (OSError), made nothing; any other create that gave no ID
    # (a timeout, an interrupt) may have made the container, which is then removed by its name.
    if cid is not None or (failed is not None and not isinstance(failed, (BuildError, OSError))):
        left = _removal_failure(cid, name)
    checked: Optional[BuildError] = None
    if failed is not None:
        _remove_copy(dst)                       # what a copy cut short wrote
    else:
        try:
            check_wheel(out, lock)
        except BuildError as exc:
            _remove_copy(dst)
            checked = exc
    if left is not None:
        if failed is not None:
            what = _said(failed)
        elif checked is not None:
            what = "%s (the copy was removed)" % checked
        else:
            what = "the copy has the lock's sha256 and is kept in %s" % out
        container = "%s, named %s," % (cid, name) if cid is not None else "named %s" % name
        raise BuildError("%s; the container %s could not be removed: %s" % (what, container, left)) from failed
    if failed is not None:
        raise failed
    if checked is not None:
        raise checked
    return {"server": ref, "container": cid, "name": name, "removed": True, "wheel": lock["file"], "folder": str(out),
            "sha256": lock["sha256"]}


def hostcheck(args: List[str]) -> subprocess.CompletedProcess:
    """sdv/aw/hostcheck.sh with args (no argument: read; --compare BEFORE AFTER), under bash; a seam the tests replace."""
    return subprocess.run(["bash", str(HOSTCHECK)] + list(args), capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)


def read_host() -> str:
    p = hostcheck([])
    if p.returncode != 0 or not p.stdout.startswith("format="):
        raise BuildError("the host check (sdv/aw/hostcheck.sh) cannot be read (exit %d): %s"
                         % (p.returncode, (p.stderr or p.stdout).strip()[-300:] or "no output"))
    return p.stdout


def _a64scan() -> Any:
    """sdv/arm64/a64scan.py, loaded by its file once, no bytecode written."""
    key = "_sdv_a64scan_for_carla10client_build"
    if key in sys.modules:
        return sys.modules[key]
    spec = importlib.util.spec_from_file_location(key, str(A64SCAN_FILE))
    if spec is None or spec.loader is None:
        raise BuildError("cannot load %s" % A64SCAN_FILE)
    mod = importlib.util.module_from_spec(spec)
    saved = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.dont_write_bytecode = saved
    sys.modules[key] = mod
    return mod


def saved_config(store_id: str) -> Tuple[str, Dict[str, Any]]:
    """(config digest, config) of the manifest store_id names, from a `docker save` stream read once and to its end: the
    manifest must hash to the ID and be one image manifest (an index is refused), the config to its digest, and the config's
    platform must be linux/amd64."""
    p = docker_stream("save", store_id)
    assert p.stdout is not None and p.stderr is not None
    blobs: Dict[str, bytes] = {}
    try:
        try:
            with tarfile.open(fileobj=p.stdout, mode="r|") as tf:
                for m in tf:
                    if m.isreg() and m.name.startswith("blobs/sha256/") and m.size <= SAVE_BLOB_LIMIT:
                        f = tf.extractfile(m)
                        if f is not None:
                            blobs["sha256:" + m.name.rsplit("/", 1)[1]] = f.read()
        except tarfile.TarError as exc:
            raise BuildError("docker save %s: not a tar stream (%s)" % (store_id, exc)) from None
        for _chunk in iter(lambda: p.stdout.read(1 << 20), b""):    # type: ignore[union-attr]
            pass
    except BaseException:
        p.kill()
        raise
    finally:
        err = p.stderr.read().decode("utf-8", "replace")
        rc = p.wait(timeout=1800)
    if rc != 0:
        raise BuildError("docker save %s: exit %d: %s" % (store_id, rc, err.strip()[-500:]))
    a64 = _a64scan()

    def get(digest: str) -> bytes:
        if digest not in blobs:
            raise a64.ScanError("the save stream has no blob %s" % digest)
        return blobs[digest]
    try:
        man, cfg = a64.saved_image(get, store_id)
    except (a64.ScanError, ValueError, KeyError, TypeError) as exc:
        raise BuildError("the image %s: its config digest is not proved by its save stream: %s" % (store_id, exc)) from None
    if (cfg.get("os"), cfg.get("architecture")) != ("linux", "amd64"):
        raise BuildError("the image %s is %s/%s, not linux/amd64" % (store_id, cfg.get("os"), cfg.get("architecture")))
    return str(man["config"]["digest"]), cfg


def build_args(lbl: Dict[str, str], ctx: Path) -> List[str]:
    """docker's arguments: the rosvss build's, no pull and no network for RUN, with the three labels as build arguments."""
    return ["build", "-q", "--provenance=false", "--sbom=false", "--pull=false", "--network=none",
            "--build-arg", "SDV_BASE_DIGEST=" + lbl["sdv.carla10client.base_digest"],
            "--build-arg", "SDV_SOURCES_SHA256=" + lbl["sdv.carla10client.sources_sha256"],
            "--build-arg", "SDV_WHEEL_SHA256=" + lbl["sdv.carla10client.wheel_sha256"],
            "-f", str(ctx / "Dockerfile"), "-t", TAG, str(ctx)]


def compare_host(before: str, after: str, where: Path) -> List[str]:
    """hostcheck.sh --compare on the two readings (written into where): the `changed` lines; a comparison that cannot be
    made is a BuildError."""
    (where / "host-before.txt").write_text(before, encoding="utf-8")
    (where / "host-after.txt").write_text(after, encoding="utf-8")
    p = hostcheck(["--compare", str(where / "host-before.txt"), str(where / "host-after.txt")])
    if p.returncode not in (0, 1):
        raise BuildError("the host check's comparison failed (exit %d): %s" % (p.returncode, (p.stderr or "").strip()[-300:]))
    return [ln.strip() for ln in p.stdout.splitlines() if ln.startswith("changed ")]


def host_after_failure(before_host: str, where: Path) -> str:
    """What the host check says after a build that failed, compared with the reading before it. Nothing is reverted."""
    try:
        changed = compare_host(before_host, read_host(), where)
    except (BuildError, OSError, subprocess.SubprocessError) as exc:
        return "the host check after it could not be read or compared: %s" % exc
    if changed:
        return "the host check after it: %s (nothing reverted it)" % "; ".join(changed)
    return "the host check after it: the four settings as before"


def stage(ctx: Path, wheel: Path, lock: Dict[str, str]) -> Dict[str, str]:
    """The context: the Dockerfile, the lock, the entrypoint and the wheel (hashed again as staged), nothing else. Returns
    the sha256 of each staged file."""
    out: Dict[str, str] = {}
    for name, src in (("Dockerfile", DOCKERFILE), ("wheel.lock", LOCK), ("aw-entrypoint.sh", ENTRYPOINT_SRC)):
        shutil.copyfile(src, ctx / name)
        out[name] = sha256_file(ctx / name)
    (ctx / "wheels").mkdir()
    staged_wheel = ctx / "wheels" / lock["file"]
    shutil.copyfile(wheel, staged_wheel)
    out["wheels/" + lock["file"]] = sha256_file(staged_wheel)
    if out["wheels/" + lock["file"]] != lock["sha256"]:
        raise BuildError("the staged wheel's sha256 is %s, not the lock's %s" % (out["wheels/" + lock["file"]], lock["sha256"]))
    return out


def proof_problems(reads: Dict[str, Any]) -> List[str]:
    """Why the proof's reads do not show the venv's carla 1.0 beside rclpy in one process, in an image that carries the
    venv and the entrypoint only."""
    out: List[str] = []

    def under(path: Any, root: str) -> bool:
        return isinstance(path, str) and path.startswith(root.rstrip("/") + "/")
    if reads.get("carla_version") != WHEEL_VERSION:
        out.append("carla's version is %r, not %s" % (reads.get("carla_version"), WHEEL_VERSION))
    if reads.get("client_version") != WHEEL_VERSION:
        out.append("the client's own version is %r, not %s" % (reads.get("client_version"), WHEEL_VERSION))
    if not under(reads.get("carla_file"), VENV):
        out.append("carla's module %r is not the venv's (%s)" % (reads.get("carla_file"), VENV))
    if reads.get("python3") != VENV + "/bin/python3" or not under(reads.get("executable"), VENV):
        out.append("python3 resolves to %r (%r), not the venv's %s/bin/python3" % (reads.get("python3"), reads.get("executable"), VENV))
    if reads.get("base_prefix") != VENV_BASE_PREFIX:
        out.append("the venv's base prefix is %r, not the system's install under %s" % (reads.get("base_prefix"), VENV_BASE_PREFIX))
    if reads.get("venv_command") != [VENV_COMMAND]:
        out.append("the venv was made by %r, not by the one command %r (a venv /opt/autoware-venv/bin/python3 makes differs "
                   "from it in this line alone)" % (reads.get("venv_command"), VENV_COMMAND))
    if not under(reads.get("rclpy_file"), "/opt/ros/jazzy"):
        out.append("rclpy is %r, not ROS 2 Jazzy's under /opt/ros/jazzy in the same process" % reads.get("rclpy_file"))
    read_mods = reads.get("msg_modules")
    mods: Dict[str, Any] = read_mods if isinstance(read_mods, dict) else {}
    for name in MSG_MODULES:
        got = mods.get(name)
        if not isinstance(got, str) or not got.startswith("/") or under(got, VENV):
            out.append("the message module %s is %r, not the image's" % (name, got))
    dists = reads.get("venv_dists")
    if not isinstance(dists, list) or "carla" not in dists or not set(dists) <= set(VENV_DISTS):
        out.append("the venv holds %r, not carla (beside pip) alone" % (dists,))
    if reads.get("opt_sdv_carla10") != ["venv"]:
        out.append("%s holds %r, not the venv alone" % (OPT_DIR, reads.get("opt_sdv_carla10")))
    if reads.get("sdv_dir") is not False:
        out.append("the image has a /sdv (read %r): it carries no project tool, each is mounted from the export" % reads.get("sdv_dir"))
    return out


def run_argv(image: str, command: str) -> List[str]:
    """docker run of the image by its ID under the project's flags, the tree's sdv/aw read-only (the entrypoint's folder,
    as every run mounts it, so the entrypoint that runs is the tree's) and nothing else, the command under LAUNCH_ENV
    through bash."""
    return ["run", "--rm", "--network", "none", "--pull", "never", "--platform", "linux/amd64", "--user", IMAGE_USER,
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--entrypoint", ENTRYPOINT_IN_IMAGE,
            "-e", "ROS_LOG_DIR=/tmp/ros-log", "-v", "%s:/sdv-aw:ro" % (REPO / "sdv" / "aw"),
            image, "bash", "-c", "%s && %s" % (LAUNCH_ENV, command)]


def proof(image: str) -> Dict[str, Any]:
    """The proof's reads, inside the image by its ID; problems as proof_problems names them."""
    if not SHA_RE.fullmatch(image):
        raise BuildError("the proof runs an image by its ID, never by tag: %r" % image)
    out = docker(*run_argv(image, "exec /usr/bin/env python3 -c %s" % _sh_quote(PROOF_PY)), timeout=600)
    lines = out.splitlines()
    try:
        reads = json.loads(lines[lines.index("== reads") + 1])
    except (ValueError, IndexError) as err:
        raise BuildError("the proof's reads gave no record (%s): %s" % (err, out[-1000:])) from None
    return {"image": image, "reads": reads, "problems": proof_problems(reads)}


def _sh_quote(text: str) -> str:
    return "'" + text.replace("'", "'\"'\"'") + "'"


def built_record(images: Dict[str, Any], lbl: Dict[str, str], base: str, ctx: Path, wheel: Path, lock: Dict[str, str],
                 with_proof: bool) -> Dict[str, Any]:
    """Stage, build, read the config digest from the save stream, refuse a config that is not the project's entrypoint, user
    aw and the three labels given (before anything is proved or pinned), take care of the image the tag named before, and
    prove when asked: the record, without the host check's second reading."""
    staged = stage(ctx, wheel, lock)
    before = image_id(TAG)
    args = build_args(lbl, ctx)
    check_build_argv(args)
    docker(*args, timeout=7200)
    iid = image_id(TAG)
    if iid is None:
        raise BuildError("the build left no image tagged %s" % TAG)
    config_digest, cfg = saved_config(iid)
    conf = cfg.get("config") or {}
    if conf.get("Entrypoint") != [ENTRYPOINT_IN_IMAGE] or str(conf.get("User") or "").split(":")[0] != IMAGE_USER:
        raise BuildError("the built image %s has the entrypoint %r and the user %r, not [%r] and %s: the base's entrypoint would "
                         "run, or the image as root; nothing is proved or pinned" % (
                             iid, conf.get("Entrypoint"), conf.get("User"), ENTRYPOINT_IN_IMAGE, IMAGE_USER))
    got = {k: (conf.get("Labels") or {}).get(k) for k in LABEL_KEYS}
    if got != lbl:
        raise BuildError("the built image %s carries the labels %s, not the ones given %s; nothing is proved or pinned" % (iid, got, lbl))
    record: Dict[str, Any] = {
        "image_id": iid, "config_digest": config_digest, "tag": TAG,
        "built_utc": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "base": base,
        "build": "docker " + " ".join(a if not a.startswith(str(ctx)) else "<ctx>" + a[len(str(ctx)):] for a in args),
        "labels": lbl, "config_user": conf.get("User"), "config_entrypoint": conf.get("Entrypoint"),
        "dockerfile_sha256": sha256_file(DOCKERFILE), "staged": staged,
        "pin": {"amd64": {"id": iid, "config_digest": config_digest, "tag": TAG, "lock": LOCK_REL}, "labels": dict(lbl)}}
    if before is not None and before != iid:
        if image_id(before) is None:
            record["replaced_image"] = {"id": before, "left": "gone (the image store dropped it with its tag)"}
        elif before == ((images.get(ENTRY) or {}).get("amd64") or {}).get("id"):
            record["replaced_image"] = {"id": before, "left": "kept (images.json pins it)"}
        elif json.loads(docker("image", "inspect", "--format", "{{json .RepoTags}}", before) or "[]") == []:
            docker("image", "rm", before)
            record["replaced_image"] = {"id": before, "left": "removed (untagged by this build)"}
        else:
            record["replaced_image"] = {"id": before, "left": "kept (another tag names it)"}
    if with_proof:
        record["proof"] = proof(iid)
        if record["proof"]["problems"]:
            raise BuildError("the proof of %s: %s" % (iid, "; ".join(record["proof"]["problems"])))
    return record


def build(images: Dict[str, Any], wheels: Path, proof: bool = False) -> Dict[str, Any]:
    """check_inputs, the lock and the wheel checked, the base found in the store, the host check read, built_record in a
    staged context, the host check read again and compared: a difference fails the build with the setting named. A build
    that fails after the first reading is failed with the second reading's words added."""
    base = check_inputs(images)
    lock = read_lock()
    wheel = check_wheel(wheels, lock)
    lbl = labels(images)
    root = CACHE / "carla10client-build"
    if inside_repo(root):
        raise BuildError("the staging root %s is inside the repo" % root)
    check_base(images)
    before_host = read_host()
    root.mkdir(parents=True, exist_ok=True)
    ctx = Path(tempfile.mkdtemp(prefix="ctx-", dir=str(root)))
    try:
        try:
            record = built_record(images, lbl, base, ctx, wheel, lock, proof)
        except Exception as err:
            raise BuildError("%s; %s" % (err, host_after_failure(before_host, ctx))) from err
        after_host = read_host()
        changed = compare_host(before_host, after_host, ctx)
        record["host_check"] = {"before": before_host, "after": after_host, "changed": changed}
        if changed:
            raise BuildError("the host check changed during the build, nothing reverted it: %s" % "; ".join(changed))
        return record
    finally:
        shutil.rmtree(ctx, ignore_errors=True)


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    w = sub.add_parser("wheel", help="copy the locked wheel out of the CARLA 1.0 server image into a folder outside the repo")
    w.add_argument("--out", required=True, type=Path, help="the folder the wheel is copied into")
    b = sub.add_parser("build", help="build the image from the locked wheel")
    b.add_argument("--wheels", required=True, type=Path, help="the folder holding the wheel wheel.lock names")
    b.add_argument("--proof", action="store_true", help="read the proof inside the built image")
    p = sub.add_parser("proof", help="read the proof inside an image already built")
    p.add_argument("--image", help="the image ID (default: images.json's carla10client.amd64.id)")
    a = ap.parse_args(argv)
    try:
        images = json.loads(IMAGES_FILE.read_text(encoding="utf-8"))
        if a.cmd == "wheel":
            record = take_wheel(images, a.out)
        elif a.cmd == "build":
            record = build(images, a.wheels, a.proof)
        else:
            record = proof(a.image or images[ENTRY]["amd64"]["id"])
    except (BuildError, OSError, ValueError, KeyError, subprocess.TimeoutExpired) as err:
        print("build_image: %s" % str(err).replace("\n", " "), file=sys.stderr)
        return 1
    print(json.dumps(record, indent=1, sort_keys=True))
    if a.cmd == "proof" and record["problems"]:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
