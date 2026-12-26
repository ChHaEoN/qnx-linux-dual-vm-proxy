"""test_sdv_drill.py -- the drill (sdv/drill; SDV Phase 6 WP3).

Every test runs on stand-ins: Docker is a fake image store that interprets the argv the
build tool builds, or a recording runner that answers the drill's read-only questions; sudo, systemctl and the updater's
launcher (ota_lite.py unit start, unit stop, teardown) are that runner; the updater itself is a fake that reads the spool
and writes the status record with WP1's own write_status and a log in WP1's event shapes; the player is a fake process;
the clock is a fake one, and the fake updater acts only when the drill sleeps. Nothing starts a container, reaches a
registry or the network, or writes under /run, /etc or /var/lib. The one real program run is WP1's `ota_lite.py check`,
the judge of every manifest `drill.py manifest` writes (its schema file is read where WP1 keeps it, never copied).

What it holds (the OTA drill contract sections 2.1 to 2.3 and 3, and section 3's mutants):
  * the command lines word for word, and the exit statuses (0 ok, 1 ran and not ok, 2 a refusal);
  * `manifest`: for each transport and architecture a manifest the updater's own check takes (and refuses once broken):
    the three drill versions of class app, the bridge of class platform, the stack run's scenario by path and sha256;
    tar transport as one tar per version that the updater's own tar reader takes; ecr naming only the placeholder; the
    host roles read from stack.py at run time;
  * `run`: the six steps' records in order on both architectures and both ways in (spool, twin), each step's status
    read only after its own status event (two consecutive refusals told apart), app_version from the manifest; a step
    with no status event a problem while the rest still run; the end (the player stopped, the unit stopped, the
    updater's teardown, the log and state copied) on every way out; the refusals before anything starts (a stack that
    is not up, a QEMU, an app container, an active unit, the twin-control marker, an existing record); the stack never
    started or stopped; no registry host and no outside path in the record;
  * `compare`: equal across architectures (image IDs never in the key), the first difference otherwise, a step missing
    or unanswered on every host alike included;
  * `build_drill.py`: v2's edit of exactly two constants on a staged copy (missing or doubled old text refused), v3's
    config differing from v2's in the entrypoint alone with no layer, an index refused, the build's and the save's argv,
    the pins file, the amd64 store IDs, and the v1 arm64 pin held equal to images.json's;
  * hazard v2's release image 2.0.0: with three pins the manifest and the save byte for byte as with three versions
    alone; with 2.0.0 pinned one more app entry, a save of four and check_save taking exactly four; its staged copy
    hazard_v2's own, byte for byte, staged outside the repo only; its build on v1 (one layer, label 2.0.0, scanned) and
    its pin's base v1's pair; edit_v2 counting its lines as hazard_v2 does;
  * the hazard check and the gate record: `run --hazard-check` adds step 7 (image v1) and step 8 (image
    2.0.0) after the six, each held until the looped replay has played through once in full, reads the light from the
    mock provider's own log (its 'Feeding' lines since the step began, the log clean) and the app's IsHazardRequested
    (its decisions and heartbeats), and records `hazard` ok only when v1 wrote no True and 2.0.0 wrote True then False;
    without the flag the run is as before; `compare` compares steps 1 to 6 only; `gate` writes an sdv-ota-gate/1 record,
    PASS only for a run whose verdict and hazard verdict are ok and whose step 8 applied the given image_id, the pins'
    2.0.0 config digest, checked against release.gate_record_problems and never written over; a PASS that
    sign_release.py's sign accepts (the release statement fixtures as the pattern, a key made in pytest's tmp dir only).

Every digest, date, account id and host here is a documentation value. Does not demonstrate: anything on a real stack,
updater, Docker or host; that v2's change shows on the bus or in the twin; any timing.

"WP1" is the updater, sdv/ota. "SDV Phase 6", "WP3" and "spec-2" name a phase, a package and a
specification of the project's design notes.
"""
from __future__ import annotations

import ast
import datetime
import difflib
import hashlib
import importlib
import importlib.util
import io
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import types
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, NamedTuple, Optional, Sequence, Tuple

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
DRILL_DIR = REPO / "sdv" / "drill"
OTA_DIR = REPO / "sdv" / "ota"
CONNECTOR_DIR = REPO / "sdv" / "connector"
STACK_FILE = REPO / "sdv" / "stack" / "stack.py"
IMAGES_FILE = REPO / "sdv" / "stack" / "images.json"
HAZARD_FILE = REPO / "sdv" / "apps" / "hard-brake-hazard" / "hazard.py"
HAZARD_V2_FILE = REPO / "sdv" / "apps" / "hard-brake-hazard" / "hazard_v2.py"
OTA_LITE = OTA_DIR / "ota_lite.py"
FIX = HERE / "fixtures" / "drill"
STORE_IDS = FIX / "store-ids-amd64.json"

OCI_MANIFEST = "application/vnd.oci.image.manifest.v1+json"
OCI_INDEX = "application/vnd.oci.image.index.v1+json"
OCI_CONFIG = "application/vnd.oci.image.config.v1+json"
OCI_LAYER = "application/vnd.oci.image.layer.v1.tar+gzip"
REGISTRY = "123456789012.dkr.ecr.us-east-1.amazonaws.com"      # AWS's documentation account id
APP = "hard-brake-hazard"
BRIDGE = "vss-claim-bridge"
SCENARIO = "20990101-sigsim-42"
VERSIONS = ("1.0.0", "1.1.0", "1.2.0")
RELEASE = "2.0.0"                     # hazard v2's release image: pinned beside the three, never one of the six steps
WRITTEN = "2099-01-01"                # the manifest's `written`, held fixed where its bytes are compared
SUDO = ["fakesudo", "-n"]
COMMIT = "0123456789abcdef0123456789abcdef01234567"
# spec-2 section 2.2's table: n, asks, app_version, scenario, result, the log's refusal step, a rollback event came
TABLE = [
    (1, "image v1", "1.0.0", None, "applied", None, False),
    (2, "image v2", "1.1.0", None, "applied", None, False),
    (3, "image v3", "1.1.0", None, "rolled-back", None, True),
    (4, "the bridge's image", "1.1.0", None, "refused", "5", False),
    (5, "an image ID in no entry", "1.1.0", None, "refused", "4", False),
    (6, "the drill's scenario", "1.1.0", None, "refused", "8", False),
]
USAGE = (
    "drill.py manifest --host-role R --arch amd64|arm64 --transport local-build|tar|ecr --stack-run DIR --out FILE",
    "[--pins FILE] [--store-ids FILE] [--tar FILE] [--recording DIR]",
    "drill.py run      --manifest FILE --state DIR --record DIR --stack-run DIR --sim-python PY --ota-python PY",
    "[--via spool|twin] [--cpuset LIST] [--registry-file F] [--docker-config D] [--home D]",
    "[--spool-dir D] [--status-dir D] [--sudo PREFIX] [--docker PREFIX] [--step-timeout-s N] [--hazard-check]",
    "drill.py compare  --host ROLE=DIR [--host ROLE=DIR ...] --out DIR",
    "drill.py gate     --result R --record NAME --run-id ID --image-id ID --out FILE",
)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _import(directory: Path, name: str) -> Any:
    saved = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    if str(directory) not in sys.path:
        sys.path.insert(0, str(directory))
    try:
        return importlib.import_module(name)
    finally:
        sys.dont_write_bytecode = saved


@pytest.fixture()
def dr() -> Any:
    """drill.py, imported by name from sdv/drill as its own command line imports it."""
    mod = _import(DRILL_DIR, "drill")
    assert Path(str(mod.__file__)).resolve().parent == DRILL_DIR.resolve(), mod.__file__
    return mod


@pytest.fixture()
def bd() -> Any:
    mod = _import(DRILL_DIR, "build_drill")
    assert Path(str(mod.__file__)).resolve().parent == DRILL_DIR.resolve(), mod.__file__
    return mod


@pytest.fixture(scope="module")
def ota() -> Any:
    """WP1's updater modules: the status writer, the manifest loader, the tar reader. Read, never copied."""
    lite = _import(OTA_DIR, "ota_lite")
    return lite, _import(OTA_DIR, "ota_manifest"), _import(OTA_DIR, "ota_docker")


@pytest.fixture(scope="module")
def spool() -> Any:
    return _import(CONNECTOR_DIR, "spool")


@pytest.fixture(scope="module")
def hv2() -> Any:
    """sdv/apps/hard-brake-hazard/hazard_v2.py, read where the app keeps it under a name of its own (never put in
    sys.modules, so test_sdv_hazard_v2.py's import of it is untouched). Only edited_source and EDITS are used here: its
    stage() is never called by a test."""
    spec = importlib.util.spec_from_file_location("hazard_v2_seen_by_the_drill_tests", str(HAZARD_V2_FILE))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    saved = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.dont_write_bytecode = saved
    return mod


# --- images: what a docker save holds ------------------------------------------------------------------------------

class Img(NamedTuple):
    id: str                 # the manifest digest: the containerd store's ID of a built or loaded image
    manifest: bytes
    config: bytes
    config_digest: str      # the image_id of every Phase 6 record
    layers: Tuple[bytes, ...]

    def blobs(self) -> Dict[str, bytes]:
        out = {self.id: self.manifest, self.config_digest: self.config}
        out.update({"sha256:" + _sha(lay): lay for lay in self.layers})
        return out


def config_doc(arch: str, layers: Sequence[bytes], version: str, entrypoint: Sequence[str]) -> Dict[str, Any]:
    return {"architecture": arch, "os": "linux", "created": "2099-01-01T00:00:00Z",
            "config": {"User": "10001:10001", "Env": ["PYTHONDONTWRITEBYTECODE=1"], "Entrypoint": list(entrypoint),
                       "WorkingDir": "/app", "Labels": {"org.opencontainers.image.version": version, "sdv.stack": "1"}},
            "rootfs": {"type": "layers", "diff_ids": ["sha256:" + _sha(lay) for lay in layers]},
            "history": [{"created": "2099-01-01T00:00:00Z", "created_by": "layer %d" % i} for i in range(len(layers))]}


def image_of(cfg: Dict[str, Any], layers: Sequence[bytes]) -> Img:
    config = json.dumps(cfg, separators=(",", ":")).encode()
    cd = "sha256:" + _sha(config)
    man = json.dumps({"schemaVersion": 2, "mediaType": OCI_MANIFEST,
                      "config": {"mediaType": OCI_CONFIG, "digest": cd, "size": len(config)},
                      "layers": [{"mediaType": OCI_LAYER, "digest": "sha256:" + _sha(lay), "size": len(lay)} for lay in layers]},
                     separators=(",", ":")).encode()
    return Img("sha256:" + _sha(man), man, config, cd, tuple(layers))


def synth(arch: str, layers: Sequence[bytes], version: str = "1.0.0",
          entrypoint: Sequence[str] = ("python", "/app/app.py")) -> Img:
    return image_of(config_doc(arch, layers, version, entrypoint), layers)


def drill_set(arch: str = "arm64") -> Dict[str, Img]:
    """v1, v2 (v1 plus one layer) and v3 (v2 with another entrypoint), each synthetic."""
    base = [("%s base layer %d " % (arch, i)).encode() * 8 for i in range(2)]
    top = base + [("%s v2 hazard layer" % arch).encode()]
    return {"1.0.0": synth(arch, base, "1.0.0"), "1.1.0": synth(arch, top, "1.1.0"),
            "1.2.0": synth(arch, top, "1.1.0", ("python", "-c", "raise SystemExit(3)"))}


def drill_set4(arch: str = "arm64") -> Dict[str, Img]:
    """drill_set's three and hazard v2's release image 2.0.0: v1 plus one layer of its own (not v2's)."""
    imgs = drill_set(arch)
    base = list(imgs["1.0.0"].layers)
    imgs[RELEASE] = synth(arch, base + [("%s 2.0.0 hazard layer" % arch).encode()], RELEASE)
    return imgs


def _add(tf: tarfile.TarFile, name: str, data: bytes) -> None:
    ti = tarfile.TarInfo(name)
    ti.size, ti.mode, ti.mtime = len(data), 0o644, 0
    tf.addfile(ti, io.BytesIO(data))


def save_tar(path: Path, imgs: Iterable[Img], index_type: str = OCI_MANIFEST, names: Optional[Dict[str, str]] = None) -> None:
    """What `docker save <ID>...` writes under the containerd store: an OCI layout (index.json naming each manifest),
    oci-layout, the legacy manifest.json naming no tag, an empty repositories, every blob once."""
    imgs = list(imgs)
    blobs: Dict[str, bytes] = {}
    for img in imgs:
        blobs.update(img.blobs())
    descs = []
    for img in imgs:
        d: Dict[str, Any] = {"mediaType": index_type, "digest": img.id, "size": len(img.manifest)}
        if names and img.id in names:
            d["annotations"] = {"io.containerd.image.name": "docker.io/" + names[img.id],
                                "org.opencontainers.image.ref.name": names[img.id].rsplit(":", 1)[1]}
        descs.append(d)
    legacy = [{"Config": "blobs/sha256/" + img.config_digest[7:], "RepoTags": None,
               "Layers": ["blobs/sha256/" + _sha(lay) for lay in img.layers]} for img in imgs]
    path.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(str(path), "w") as tf:
        for dname in ("blobs", "blobs/sha256"):
            ti = tarfile.TarInfo(dname)
            ti.type, ti.mode = tarfile.DIRTYPE, 0o755
            tf.addfile(ti)
        for digest, data in sorted(blobs.items()):
            _add(tf, "blobs/sha256/" + digest[7:], data)
        _add(tf, "index.json", json.dumps({"schemaVersion": 2, "mediaType": OCI_INDEX, "manifests": descs}).encode())
        _add(tf, "manifest.json", json.dumps(legacy).encode())
        _add(tf, "oci-layout", b'{"imageLayoutVersion":"1.0.0"}')
        _add(tf, "repositories", b"{}")


def rewrite_tar(path: Path, replace: Dict[str, bytes]) -> None:
    """The tar at path again with the named regular members' bytes replaced, every name kept."""
    held: List[Tuple[tarfile.TarInfo, Optional[bytes]]] = []
    with tarfile.open(str(path)) as tf:
        for m in tf.getmembers():
            f = tf.extractfile(m) if m.isreg() else None
            held.append((m, f.read() if f is not None else None))
    assert set(replace) <= {m.name for m, _data in held}, "a member to replace is not in the tar"
    with tarfile.open(str(path), "w") as out:
        for m, data in held:
            if data is not None and m.name in replace:
                data = replace[m.name]
                m.size = len(data)
            out.addfile(m, io.BytesIO(data) if data is not None else None)


def tar_names(path: Path) -> List[str]:
    with tarfile.open(str(path)) as tf:
        return [m.name for m in tf.getmembers()]


def write_pins(path: Path, imgs: Dict[str, Img], ecr: Optional[Dict[str, str]] = None) -> Path:
    """drill-images.json's shape for imgs; with `ecr`, each version's ecr_manifest_digest (the digest the registry
    reports after `twinctl push`, which the operator adds to the pins)."""
    v1, v2, v3 = (imgs[v] for v in VERSIONS)
    doc: Dict[str, Any] = {"format": 1, "app": APP, "arm64": {
        "1.0.0": {"id": v1.id, "config_digest": v1.config_digest, "tag": "sdv-local/hard-brake-hazard:1.0.0-arm64",
                  "base": "images.json local.hard-brake-hazard.arm64"},
        "1.1.0": {"id": v2.id, "config_digest": v2.config_digest, "tag": "sdv-drill/hard-brake-hazard:1.1.0-arm64",
                  "base": {"id": v1.id, "config_digest": v1.config_digest}},
        "1.2.0": {"id": v3.id, "config_digest": v3.config_digest, "tag": "sdv-drill/hard-brake-hazard:1.2.0-arm64",
                  "base": {"id": v2.id, "config_digest": v2.config_digest}}}}
    if RELEASE in imgs:
        doc["arm64"][RELEASE] = {"id": imgs[RELEASE].id, "config_digest": imgs[RELEASE].config_digest,
                                 "tag": "sdv-drill/hard-brake-hazard:2.0.0-arm64", "base": {"id": v1.id, "config_digest": v1.config_digest}}
    for v, digest in (ecr or {}).items():
        doc["arm64"][v]["ecr_manifest_digest"] = digest
    path.write_text(json.dumps(doc, indent=1) + "\n", encoding="utf-8")
    return path


# --- the stack run and the manifest ----------------------------------------------------------------------------------

def stack_run(tmp_path: Path, host_role: str = "pc") -> Path:
    """A stack run directory as `stack.py up` leaves it, from the fixture (whose recording is kept as sigsim.candump:
    the repo ignores *.log), its recording staged under the stack's own name."""
    d = tmp_path / "runs" / "20990101-ota-drill"
    shutil.copytree(str(FIX / "stack-run"), str(d))
    (d / "in" / "sigsim.candump").rename(d / "in" / "sigsim.log")
    (d / "up").mkdir()
    m = json.loads((d / "manifest.json").read_text(encoding="utf-8"))
    m["host_role"] = host_role
    (d / "manifest.json").write_text(json.dumps(m, indent=1) + "\n", encoding="utf-8")
    return d


def manifest_argv(tmp_path: Path, host_role: str, arch: str, transport: str, sr: Path,
                  imgs: Optional[Dict[str, Img]] = None) -> Tuple[List[str], Path]:
    out = tmp_path / "work" / "manifest.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    argv = ["manifest", "--host-role", host_role, "--arch", arch, "--transport", transport, "--stack-run", str(sr),
            "--out", str(out)]
    if arch == "arm64":
        imgs = imgs or drill_set()
        argv += ["--pins", str(write_pins(tmp_path / "pins.json", imgs))]
    else:
        argv += ["--store-ids", str(STORE_IDS)]
    if transport == "tar":
        tar = tmp_path / "in" / "sdv-drill.tar"
        save_tar(tar, (imgs or drill_set()).values())
        argv += ["--tar", str(tar)]
    return argv, out


def updater_check(path: Path, host_role: str, arch: str) -> int:
    """WP1's `ota_lite.py check`, run as the drill runs it."""
    p = subprocess.run([sys.executable, "-B", str(OTA_LITE), "check", "--manifest", str(path), "--host-role", host_role,
                        "--arch", arch], capture_output=True, text=True, timeout=120)
    return p.returncode


def bridge_pin_arm64() -> Dict[str, str]:
    return json.loads(IMAGES_FILE.read_text(encoding="utf-8"))["bridge"]["arm64"]


# --- the command lines -----------------------------------------------------------------------------------------------

def test_the_usage_block_holds_the_four_command_lines_word_for_word(dr: Any) -> None:
    doc = " ".join((dr.__doc__ or "").split())
    for line in USAGE:
        assert " ".join(line.split()) in doc, line


@pytest.mark.parametrize("cmd, needed, optional", [
    ("manifest", ["--host-role", "--arch", "--transport", "--stack-run", "--out"], ["--pins", "--store-ids", "--tar", "--recording"]),
    ("run", ["--manifest", "--state", "--record", "--stack-run", "--sim-python", "--ota-python"],
     ["--via", "--cpuset", "--registry-file", "--docker-config", "--home", "--spool-dir", "--status-dir", "--sudo", "--docker",
      "--step-timeout-s", "--hazard-check"]),
    ("compare", ["--host", "--out"], []),
    ("gate", ["--result", "--record", "--run-id", "--image-id", "--out"], []),
])
def test_each_command_takes_exactly_its_options(dr: Any, cmd: str, needed: List[str], optional: List[str]) -> None:
    sub = dr.build_parser()._subparsers._group_actions[0].choices[cmd]
    opts = {s for a in sub._actions for s in a.option_strings if s.startswith("--") and s != "--help"}
    assert opts == set(needed) | set(optional)
    required = {s for a in sub._actions for s in a.option_strings if a.required}
    assert required == set(needed)


def test_the_choices_are_the_specs(dr: Any) -> None:
    subs = dr.build_parser()._subparsers._group_actions[0].choices
    acts = {cmd: {a.option_strings[0]: a for a in p._actions if a.option_strings} for cmd, p in subs.items()}
    assert tuple(acts["manifest"]["--arch"].choices) == ("amd64", "arm64")
    assert tuple(acts["manifest"]["--transport"].choices) == ("local-build", "tar", "ecr")
    assert tuple(acts["run"]["--via"].choices) == ("spool", "twin")
    assert acts["run"]["--via"].default == "spool"
    assert acts["run"]["--step-timeout-s"].default == 300


def test_drill_and_build_drill_use_the_standard_library_only() -> None:
    repo_modules = {"drill", "spool", "limits", "a64scan"}
    for name in ("drill.py", "build_drill.py"):
        tree = ast.parse((DRILL_DIR / name).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                mods = [a.name.split(".")[0] for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                mods = [node.module.split(".")[0]]
            else:
                continue
            for m in mods:
                assert m in sys.stdlib_module_names or m in repo_modules, (name, m)


def test_the_connector_dir_is_searched_before_the_pythonpath_and_the_site_packages(tmp_path: Path) -> None:
    """drill.py run as a script with a `spool` and a `limits` module that raise on PYTHONPATH (as site-packages might
    hold modules of those names): it still starts, because the connector's directory comes right after its own."""
    decoys = tmp_path / "decoys"
    decoys.mkdir()
    for name in ("spool", "limits"):
        (decoys / (name + ".py")).write_text("raise ImportError('a decoy %s module')\n" % name, encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH" and not k.startswith(("GIT_", "REPO_"))}
    env.update(PYTHONPATH=str(decoys), PYTHONDONTWRITEBYTECODE="1")
    p = subprocess.run([sys.executable, "-B", str(DRILL_DIR / "drill.py"), "--help"], capture_output=True, text=True, env=env,
                       cwd=str(tmp_path), timeout=120)
    assert p.returncode == 0, p.stderr
    assert p.stdout.startswith("usage: drill.py")


# --- manifest ----------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("host_role, arch, transport", [
    ("pc", "amd64", "local-build"), ("a1-metal", "arm64", "local-build"), ("a1-metal", "arm64", "tar"), ("orin", "arm64", "ecr"),
])
def test_the_manifest_passes_the_updaters_own_check(dr: Any, ota: Any, tmp_path: Path, host_role: str, arch: str,
                                                     transport: str) -> None:
    sr = stack_run(tmp_path, host_role)
    imgs = drill_set()
    argv, out = manifest_argv(tmp_path, host_role, arch, transport, sr, imgs)
    assert dr.main(argv) == 0
    m = json.loads(out.read_text(encoding="utf-8"))
    assert ota[1].check(m, host_role, arch) == []                 # WP1's schema file, read where WP1 keeps it
    assert updater_check(out, host_role, arch) == 0
    assert (m["manifest_version"], m["host_role"], m["arch"]) == (1, host_role, arch)
    apps = [c for c in m["components"] if c["class"] == "app"]
    platform = [c for c in m["components"] if c["class"] == "platform"]
    assert [c["app_version"] for c in apps] == list(VERSIONS)
    assert all(c["name"] == APP and c["form"] == "container" and c["allowed_scenarios"] == [SCENARIO] for c in apps)
    if arch == "arm64":
        want = {v: (imgs[v].config_digest, imgs[v].id) for v in VERSIONS}
        bridge = bridge_pin_arm64()
        bridge_ids = (bridge["config_digest"], bridge["id"])
    else:
        ids = json.loads(STORE_IDS.read_text(encoding="utf-8"))
        want = {v: (ids["images"][v]["config_digest"], ids["images"][v]["store_id"]) for v in VERSIONS}
        bridge_ids = (ids["bridge"]["config_digest"], ids["bridge"]["store_id"])
    assert {c["app_version"]: c["image_id"] for c in apps} == {v: want[v][0] for v in VERSIONS}
    assert len(platform) == 1 and platform[0]["name"] == BRIDGE and platform[0]["form"] == "container"
    assert platform[0]["image_id"] == bridge_ids[0]
    assert platform[0]["pull"] == {"via": "local-build", "store_id": bridge_ids[1]}
    for c in apps:
        store = want[c["app_version"]][1]
        if transport == "local-build":
            assert c["pull"] == {"via": "local-build", "store_id": store}
        elif transport == "ecr":
            assert c["pull"] == {"via": "ecr", "ref": "<registry>/sdv-twin/hard-brake-hazard@" + store, "manifest_digest": store}
        else:
            assert c["pull"]["via"] == "tar" and Path(c["pull"]["tar_path"]).is_file()
    [scn] = m["scenarios"]
    log = sr / "in" / "sigsim.log"
    assert scn["name"] == SCENARIO
    assert scn["recording"] == {"path": str(log), "sha256": "sha256:" + _sha(log.read_bytes()), "format": "candump-log"}
    own = sr / "ownership.json"
    assert scn["ownership"] == {"file": str(own), "sha256": "sha256:" + _sha(own.read_bytes())}
    owned = json.loads(own.read_text(encoding="utf-8"))
    assert scn["source"] == owned["source"] and scn["profile_id"] == owned["profile_id"]


def test_tar_transport_gives_each_version_a_tar_of_its_one_image(dr: Any, ota: Any, tmp_path: Path) -> None:
    sr = stack_run(tmp_path, "a1-metal")
    imgs = drill_set()
    argv, out = manifest_argv(tmp_path, "a1-metal", "arm64", "tar", sr, imgs)
    assert dr.main(argv) == 0
    m = json.loads(out.read_text(encoding="utf-8"))
    paths = set()
    for c in (c for c in m["components"] if c["class"] == "app"):
        img = imgs[c["app_version"]]
        path = Path(c["pull"]["tar_path"])
        paths.add(path)
        assert c["pull"]["tar_sha256"] == "sha256:" + _sha(path.read_bytes())
        assert ota[2].tar_manifest_digest(path) == img.id          # the updater's own reader takes it
        names = set(tar_names(path))
        assert {"blobs/sha256/" + d[7:] for d in img.blobs()} <= names
        others = {i.id for v, i in imgs.items() if v != c["app_version"]}
        assert not {"blobs/sha256/" + d[7:] for d in others} & names
        # what a `docker save` of this one ID holds besides its blobs: the layout marker, and the legacy manifest.json
        # naming this version's config alone
        assert {"oci-layout", "index.json", "manifest.json"} <= names
        with tarfile.open(str(path)) as tf:
            legacy = json.loads(tf.extractfile("manifest.json").read())             # type: ignore[union-attr]
        assert [e["Config"] for e in legacy] == ["blobs/sha256/" + img.config_digest[7:]]
        assert Path(dr.__file__).resolve().parents[2] not in path.resolve().parents
    assert len(paths) == 3


def test_ecr_transport_names_the_placeholder_and_never_a_host(dr: Any, tmp_path: Path) -> None:
    sr = stack_run(tmp_path, "orin")
    argv, out = manifest_argv(tmp_path, "orin", "arm64", "ecr", sr)
    assert dr.main(argv) == 0
    text = out.read_text(encoding="utf-8")
    assert "dkr.ecr" not in text and REGISTRY not in text and "<registry>/sdv-twin/hard-brake-hazard@sha256:" in text


@pytest.mark.parametrize("transport", ["ecr", "local-build", "tar"])
def test_the_registrys_digest_in_the_pins_is_the_ecr_pulls_and_only_its(dr: Any, ota: Any, tmp_path: Path, transport: str) -> None:
    """A pin's optional ecr_manifest_digest (the digest the registry reports after `twinctl push`, added by the
    operator) is the ecr pull's ref digest and manifest_digest; the image_id stays the config digest, and the other
    transports never use it."""
    role = "orin" if transport == "ecr" else "a1-metal"
    sr = stack_run(tmp_path, role)
    imgs = drill_set()
    argv, out = manifest_argv(tmp_path, role, "arm64", transport, sr, imgs)
    ecr = {v: "sha256:" + _sha(("the registry's manifest of %s" % v).encode()) for v in VERSIONS}
    write_pins(tmp_path / "pins.json", imgs, ecr)
    assert dr.main(argv) == 0
    m = json.loads(out.read_text(encoding="utf-8"))
    assert updater_check(out, role, "arm64") == 0
    for c in (c for c in m["components"] if c["class"] == "app"):
        v = c["app_version"]
        assert c["image_id"] == imgs[v].config_digest
        if transport == "ecr":
            assert c["pull"] == {"via": "ecr", "ref": "<registry>/sdv-twin/hard-brake-hazard@" + ecr[v], "manifest_digest": ecr[v]}
        elif transport == "local-build":
            assert c["pull"] == {"via": "local-build", "store_id": imgs[v].id}
        else:
            assert ota[2].tar_manifest_digest(Path(c["pull"]["tar_path"])) == imgs[v].id
    if transport != "ecr":
        text = out.read_text(encoding="utf-8")
        assert not any(d[7:] in text for d in ecr.values())


@pytest.mark.parametrize("transport", ["tar", "local-build"])
def test_manifest_never_overwrites_a_sessions_manifest_or_its_tars(dr: Any, tmp_path: Path, transport: str) -> None:
    """A second `manifest` into the same --out is refused: neither the manifest nor (tar transport) a split tar is
    replaced, and with the manifest gone the tars left in drill-tars/ still refuse it."""
    sr = stack_run(tmp_path, "a1-metal")
    argv, out = manifest_argv(tmp_path, "a1-metal", "arm64", transport, sr)
    assert dr.main(argv) == 0
    tars = sorted((out.parent / "drill-tars").glob("*.tar")) if transport == "tar" else []
    assert len(tars) == (3 if transport == "tar" else 0)
    before = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in [out] + tars}
    assert dr.main(argv) == 2
    assert {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in [out] + tars} == before
    if transport == "tar":
        out.unlink()
        assert dr.main(argv) == 2 and not out.exists()
        assert {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in tars} == {p: before[p] for p in tars}
        assert sorted(p.name for p in (out.parent / "drill-tars").iterdir()) == [p.name for p in tars]


@pytest.mark.parametrize("breakage", ["bridge-as-app", "undefined-scenario", "two-v1"])
def test_a_broken_manifest_fails_the_updaters_check(dr: Any, tmp_path: Path, breakage: str) -> None:
    sr = stack_run(tmp_path, "pc")
    argv, out = manifest_argv(tmp_path, "pc", "amd64", "local-build", sr)
    assert dr.main(argv) == 0
    m = json.loads(out.read_text(encoding="utf-8"))
    if breakage == "bridge-as-app":
        next(c for c in m["components"] if c["name"] == BRIDGE)["class"] = "app"
    elif breakage == "undefined-scenario":
        m["components"][0]["allowed_scenarios"] = ["20990101-not-defined"]
    else:
        m["components"][1]["image_id"] = m["components"][0]["image_id"]
    broken = tmp_path / "work" / "broken.json"
    broken.write_text(json.dumps(m), encoding="utf-8")
    assert updater_check(broken, "pc", "amd64") == 2


def test_the_host_roles_are_stack_pys_read_at_run_time(dr: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tree = ast.parse(STACK_FILE.read_text(encoding="utf-8"))
    want = next(ast.literal_eval(n.value) for n in tree.body if isinstance(n, ast.Assign)
                and any(isinstance(t, ast.Name) and t.id == "HOST_ROLES" for t in n.targets))
    assert tuple(dr.host_roles()) == tuple(want)
    fake = tmp_path / "stack.py"
    fake.write_text('"""a stand-in"""\nHOST_ROLES = ("pc", "x-metal")\n', encoding="utf-8")
    monkeypatch.setattr(dr, "STACK_FILE", fake)
    assert tuple(dr.host_roles()) == ("pc", "x-metal")
    sr = stack_run(tmp_path, "a1-metal")
    argv, out = manifest_argv(tmp_path, "a1-metal", "arm64", "local-build", sr)
    assert dr.main(argv) == 2 and not out.exists()


def test_c7g_metal_is_the_updaters_to_judge(dr: Any, tmp_path: Path) -> None:
    """stack.py's roles hold c7g-metal, so the drill writes the manifest; whether the updater takes it is its check's."""
    assert "c7g-metal" in dr.host_roles()
    sr = stack_run(tmp_path, "c7g-metal")
    argv, out = manifest_argv(tmp_path, "c7g-metal", "arm64", "local-build", sr)
    rc = dr.main(argv)
    assert json.loads(out.read_text(encoding="utf-8"))["host_role"] == "c7g-metal"
    assert rc == updater_check(out, "c7g-metal", "arm64")


@pytest.mark.parametrize("case", ["out-in-repo", "amd64-no-store-ids", "amd64-tar", "amd64-ecr", "tar-no-tar", "arm64-store-ids",
                                  "no-ownership", "no-recording", "other-host-role", "tar-other-images", "tar-an-index",
                                  "recording-differs", "pins-short", "pins-one-digest-twice", "amd64-store-ids-not-amd64",
                                  "out-dir-missing", "stack-run-path-with-a-space", "pins-ecr-digest-malformed",
                                  "pins-ecr-digest-twice", "pins-ecr-digest-another-versions-id", "tar-out-with-a-space",
                                  "tar-amd64-image", "tar-corrupt-layer", "recording-other-name"])
def test_manifest_refusals_write_nothing(dr: Any, tmp_path: Path, case: str) -> None:
    arch, transport, role = ("amd64", "local-build", "pc") if case.startswith("amd64") else ("arm64", "local-build", "a1-metal")
    if case in ("amd64-tar", "tar-no-tar", "tar-other-images", "tar-an-index", "tar-out-with-a-space", "tar-amd64-image",
                "tar-corrupt-layer"):
        transport = "tar"
    if case == "amd64-ecr" or case.startswith("pins-ecr"):
        transport = "ecr"
    sr = stack_run(tmp_path, role)
    imgs = drill_set()
    argv, out = manifest_argv(tmp_path, role, arch, "local-build", sr, imgs)
    argv[argv.index("--transport") + 1] = transport
    if case == "out-in-repo":
        out = DRILL_DIR / "manifest-from-a-test.json"
        argv[argv.index("--out") + 1] = str(out)
    elif case == "amd64-no-store-ids":
        i = argv.index("--store-ids")
        del argv[i:i + 2]
    elif case in ("amd64-tar", "tar-other-images", "tar-an-index"):
        tar = tmp_path / "in" / "sdv-drill.tar"
        if case == "tar-other-images":
            save_tar(tar, [imgs["1.0.0"], imgs["1.1.0"], synth("arm64", [b"another"], "9.9.9")])
        elif case == "tar-an-index":
            save_tar(tar, imgs.values(), index_type=OCI_INDEX)
        else:
            save_tar(tar, imgs.values())
        argv += ["--tar", str(tar)]
    elif case == "tar-out-with-a-space":
        # the split tars are named in the manifest by path, and a space is outside the schema's path form: the refusal
        # comes before the tars are written, not after
        tar = tmp_path / "in" / "sdv-drill.tar"
        save_tar(tar, imgs.values())
        argv += ["--tar", str(tar)]
        out = tmp_path / "work dir" / "manifest.json"
        out.parent.mkdir()
        argv[argv.index("--out") + 1] = str(out)
    elif case in ("tar-amd64-image", "tar-corrupt-layer"):
        tar = tmp_path / "in" / "sdv-drill.tar"
        if case == "tar-amd64-image":
            # the pins and the save agree on every digest: only one image's config says amd64
            odd = dict(imgs, **{"1.2.0": synth("amd64", [b"an amd64 layer"], "1.1.0", ("python", "-c", "raise SystemExit(3)"))})
            write_pins(tmp_path / "pins.json", odd)
            save_tar(tar, odd.values())
        else:
            save_tar(tar, imgs.values())
            top = json.loads(imgs["1.1.0"].manifest)["layers"][-1]["digest"]
            rewrite_tar(tar, {"blobs/sha256/" + top[7:]: b"bytes that are not the layer"})
        argv += ["--tar", str(tar)]
    elif case == "arm64-store-ids":
        argv += ["--store-ids", str(STORE_IDS)]
    elif case == "no-ownership":
        (sr / "ownership.json").unlink()
    elif case == "no-recording":
        (sr / "in" / "sigsim.log").unlink()
    elif case == "other-host-role":
        argv[argv.index("--host-role") + 1] = "orin"
    elif case == "recording-differs":
        rec = tmp_path / "recording"
        rec.mkdir()
        (rec / "sigsim.log").write_bytes(b"(0.000000) vcan0 0C8#FFFFFFFFFFFFFFFF\n")
        (rec / "manifest-line.json").write_text(json.dumps({"name": SCENARIO, "recording": {"sha256": "0" * 64}}), encoding="utf-8")
        argv += ["--recording", str(rec)]
    elif case == "recording-other-name":
        # the same bytes as the staged copy, listed under another scenario's name
        rec = tmp_path / "recording"
        rec.mkdir()
        data = (sr / "in" / "sigsim.log").read_bytes()
        (rec / "sigsim.log").write_bytes(data)
        (rec / "manifest-line.json").write_text(json.dumps({"name": "20990101-another-scenario", "recording": {"sha256": _sha(data)}}),
                                                encoding="utf-8")
        argv += ["--recording", str(rec)]
    elif case == "pins-short":
        doc = json.loads((tmp_path / "pins.json").read_text(encoding="utf-8"))
        del doc["arm64"]["1.2.0"]
        (tmp_path / "pins.json").write_text(json.dumps(doc), encoding="utf-8")
    elif case == "pins-one-digest-twice":
        doc = json.loads((tmp_path / "pins.json").read_text(encoding="utf-8"))
        doc["arm64"]["1.1.0"]["id"] = doc["arm64"]["1.0.0"]["id"]
        (tmp_path / "pins.json").write_text(json.dumps(doc), encoding="utf-8")
    elif case == "amd64-store-ids-not-amd64":
        doc = json.loads(STORE_IDS.read_text(encoding="utf-8"))
        doc["arch"] = "arm64"
        (tmp_path / "ids.json").write_text(json.dumps(doc), encoding="utf-8")
        argv[argv.index("--store-ids") + 1] = str(tmp_path / "ids.json")
    elif case == "out-dir-missing":
        out = tmp_path / "nowhere" / "manifest.json"
        argv[argv.index("--out") + 1] = str(out)
    elif case == "stack-run-path-with-a-space":
        spaced = tmp_path / "runs" / "with space"
        shutil.move(str(sr), str(spaced))
        argv[argv.index("--stack-run") + 1] = str(spaced)
    elif case.startswith("pins-ecr"):
        doc = json.loads((tmp_path / "pins.json").read_text(encoding="utf-8"))
        a = doc["arm64"]
        if case == "pins-ecr-digest-malformed":
            a["1.1.0"]["ecr_manifest_digest"] = "sha256:" + "z" * 64
        elif case == "pins-ecr-digest-twice":
            a["1.0.0"]["ecr_manifest_digest"] = a["1.1.0"]["ecr_manifest_digest"] = "sha256:" + "e" * 64
        else:
            a["1.1.0"]["ecr_manifest_digest"] = a["1.0.0"]["id"]
        (tmp_path / "pins.json").write_text(json.dumps(doc), encoding="utf-8")
    try:
        assert dr.main(argv) == 2
        assert not out.exists()
        assert not (out.parent / "drill-tars").exists() or not any((out.parent / "drill-tars").iterdir())
        if case == "tar-out-with-a-space":
            assert not (out.parent / "drill-tars").exists()          # refused before the directory is made, not emptied after
    finally:
        if case == "out-in-repo" and out.exists():
            out.unlink()


def test_a_recording_directory_that_matches_is_taken(dr: Any, tmp_path: Path) -> None:
    sr = stack_run(tmp_path, "pc")
    rec = tmp_path / "recording"
    rec.mkdir()
    data = (sr / "in" / "sigsim.log").read_bytes()
    (rec / "sigsim.log").write_bytes(data)
    (rec / "manifest-line.json").write_text(json.dumps({"name": SCENARIO, "recording": {"sha256": _sha(data)}}), encoding="utf-8")
    argv, out = manifest_argv(tmp_path, "pc", "amd64", "local-build", sr)
    assert dr.main(argv + ["--recording", str(rec)]) == 0 and out.exists()


# --- manifest and save: hazard v2's release image 2.0.0 beside the three ---------------------------------

RELEASE_AMD64 = {"store_id": "sha256:" + "2a" * 32, "config_digest": "sha256:" + "2b" * 32}    # documentation digests


def store_ids_with_release(tmp_path: Path) -> Path:
    """The fixture's amd64 store IDs file with 2.0.0's pair added, as build_drill.py build --arch amd64 now writes it."""
    doc = json.loads(STORE_IDS.read_text(encoding="utf-8"))
    doc["images"][RELEASE] = dict(RELEASE_AMD64)
    p = tmp_path / "store-ids-amd64-with-2.0.0.json"
    p.write_text(json.dumps(doc, indent=1), encoding="utf-8")
    return p


def todays_manifest(host_role: str, arch: str, transport: str, sr: Path, apps: Dict[str, Tuple[str, str]],
                    bridge: Tuple[str, str], tars: Optional[Dict[str, Path]] = None) -> bytes:
    """The bytes `drill.py manifest` wrote for three versions alone, rebuilt here field by
    field in its key order: apps maps each version to (config digest, store ID), bridge is (config digest, store ID)."""
    log, own = sr / "in" / "sigsim.log", sr / "ownership.json"
    owned = json.loads(own.read_text(encoding="utf-8"))
    comps: List[Dict[str, Any]] = []
    for v, (cd, sid) in apps.items():
        if transport == "local-build":
            pull: Dict[str, Any] = {"via": "local-build", "store_id": sid}
        elif transport == "tar":
            assert tars is not None
            pull = {"via": "tar", "tar_path": str(tars[v]), "tar_sha256": "sha256:" + _sha(tars[v].read_bytes())}
        else:
            pull = {"via": "ecr", "ref": "<registry>/sdv-twin/hard-brake-hazard@" + sid, "manifest_digest": sid}
        comps.append({"name": APP, "class": "app", "form": "container", "image_id": cd, "pull": pull, "app_version": v,
                      "allowed_scenarios": [SCENARIO], "added": WRITTEN})
    comps.append({"name": BRIDGE, "class": "platform", "form": "container", "image_id": bridge[0],
                  "pull": {"via": "local-build", "store_id": bridge[1]}, "added": WRITTEN})
    scn = {"name": owned["scenario"],
           "recording": {"path": str(log), "sha256": "sha256:" + _sha(log.read_bytes()), "format": owned["recording"]["format"]},
           "source": owned.get("source"), "profile_id": owned.get("profile_id"),
           "ownership": {"file": str(own), "sha256": "sha256:" + _sha(own.read_bytes())}}
    doc = {"manifest_version": 1, "bench": True, "host_role": host_role, "arch": arch, "written": WRITTEN, "components": comps, "scenarios": [scn]}
    return (json.dumps(doc, indent=1) + "\n").encode("utf-8")


@pytest.mark.parametrize("arch, transport", [("arm64", "local-build"), ("arm64", "tar"), ("arm64", "ecr"), ("amd64", "local-build")])
def test_three_pins_give_todays_manifest_byte_for_byte(dr: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, arch: str,
                                                       transport: str) -> None:
    """With no 2.0.0 among the pins (or the store IDs) the manifest is the one drill.py writes for three versions, byte for
    byte, and tar transport splits exactly the three tars."""
    monkeypatch.setattr(dr, "today", lambda: WRITTEN)
    role = {"amd64": "pc", "ecr": "orin"}.get(arch if arch == "amd64" else transport, "a1-metal")
    sr = stack_run(tmp_path, role)
    imgs = drill_set()
    argv, out = manifest_argv(tmp_path, role, arch, transport, sr, imgs)
    assert dr.main(argv) == 0
    if arch == "arm64":
        apps = {v: (imgs[v].config_digest, imgs[v].id) for v in VERSIONS}
        b = bridge_pin_arm64()
        bridge = (b["config_digest"], b["id"])
    else:
        ids = json.loads(STORE_IDS.read_text(encoding="utf-8"))
        apps = {v: (ids["images"][v]["config_digest"], ids["images"][v]["store_id"]) for v in VERSIONS}
        bridge = (ids["bridge"]["config_digest"], ids["bridge"]["store_id"])
    tars = {v: out.parent / "drill-tars" / ("%s-%s-arm64.tar" % (APP, v)) for v in VERSIONS} if transport == "tar" else None
    assert out.read_bytes() == todays_manifest(role, arch, transport, sr, apps, bridge, tars)
    if transport == "tar":
        names = sorted(p.name for p in (out.parent / "drill-tars").iterdir())
        assert names == sorted(p.name for p in tars.values())  # type: ignore[union-attr]


@pytest.mark.parametrize("arch, transport", [("arm64", "local-build"), ("arm64", "tar"), ("arm64", "ecr"), ("amd64", "local-build")])
def test_four_pins_add_the_release_entry_and_change_nothing_else(dr: Any, ota: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                 arch: str, transport: str) -> None:
    """With 2.0.0 among the pins (arm64) or the store IDs (amd64) the manifest gains one app entry, 2.0.0, allowed the
    stack run's one scenario, pulled like the three; without that entry it is the three-version manifest byte for
    byte. The updater's own check takes it."""
    monkeypatch.setattr(dr, "today", lambda: WRITTEN)
    role = {"amd64": "pc", "ecr": "orin"}.get(arch if arch == "amd64" else transport, "a1-metal")
    sr = stack_run(tmp_path, role)
    imgs = drill_set4()
    argv, out = manifest_argv(tmp_path, role, arch, transport, sr, imgs)
    if arch == "amd64":
        argv[argv.index("--store-ids") + 1] = str(store_ids_with_release(tmp_path))
    assert dr.main(argv) == 0
    m = json.loads(out.read_text(encoding="utf-8"))
    assert updater_check(out, role, arch) == 0
    apps = [c for c in m["components"] if c["class"] == "app"]
    assert [c["app_version"] for c in apps] == list(VERSIONS) + [RELEASE]
    rel = apps[-1]
    want_cd, want_sid = (imgs[RELEASE].config_digest, imgs[RELEASE].id) if arch == "arm64" else \
        (RELEASE_AMD64["config_digest"], RELEASE_AMD64["store_id"])
    assert (rel["name"], rel["class"], rel["form"], rel["image_id"]) == (APP, "app", "container", want_cd)
    assert rel["allowed_scenarios"] == [SCENARIO] and rel["added"] == WRITTEN
    if transport == "local-build":
        assert rel["pull"] == {"via": "local-build", "store_id": want_sid}
    elif transport == "ecr":
        assert rel["pull"] == {"via": "ecr", "ref": "<registry>/sdv-twin/hard-brake-hazard@" + want_sid, "manifest_digest": want_sid}
    else:
        part = Path(rel["pull"]["tar_path"])
        assert part == out.parent / "drill-tars" / ("%s-2.0.0-arm64.tar" % APP)
        assert ota[2].tar_manifest_digest(part) == imgs[RELEASE].id and rel["pull"]["tar_sha256"] == "sha256:" + _sha(part.read_bytes())
        assert len(list((out.parent / "drill-tars").iterdir())) == 4
    # the rest is the three-version manifest, byte for byte
    m["components"] = [c for c in m["components"] if c.get("app_version") != RELEASE]
    if arch == "arm64":
        three = {v: (imgs[v].config_digest, imgs[v].id) for v in VERSIONS}
        b = bridge_pin_arm64()
        bridge = (b["config_digest"], b["id"])
    else:
        ids = json.loads(STORE_IDS.read_text(encoding="utf-8"))
        three = {v: (ids["images"][v]["config_digest"], ids["images"][v]["store_id"]) for v in VERSIONS}
        bridge = (ids["bridge"]["config_digest"], ids["bridge"]["store_id"])
    tars = {v: out.parent / "drill-tars" / ("%s-%s-arm64.tar" % (APP, v)) for v in VERSIONS} if transport == "tar" else None
    assert (json.dumps(m, indent=1) + "\n").encode("utf-8") == todays_manifest(role, arch, transport, sr, three, bridge, tars)


def test_the_release_pins_registry_digest_is_its_ecr_pull(dr: Any, tmp_path: Path) -> None:
    """2.0.0 follows the pins' one rule for ecr_manifest_digest (build_drill.py writes none; it is added by hand
    after the push): the ecr pull's digest when it stands, the store ID otherwise."""
    sr = stack_run(tmp_path, "orin")
    imgs = drill_set4()
    argv, out = manifest_argv(tmp_path, "orin", "arm64", "ecr", sr, imgs)
    pushed = "sha256:" + _sha(b"the registry's manifest of 2.0.0")
    write_pins(tmp_path / "pins.json", imgs, {RELEASE: pushed})
    assert dr.main(argv) == 0
    rel = [c for c in json.loads(out.read_text(encoding="utf-8"))["components"] if c.get("app_version") == RELEASE]
    assert [c["pull"] for c in rel] == [{"via": "ecr", "ref": "<registry>/sdv-twin/hard-brake-hazard@" + pushed, "manifest_digest": pushed}]


@pytest.mark.parametrize("case", ["release-id-is-v1s", "release-config-is-v2s", "release-not-a-pair", "release-null",
                                  "release-ecr-is-v1s-id", "tar-without-the-release", "tar-release-exists",
                                  "amd64-release-id-is-v1s", "amd64-release-null"])
def test_manifest_refuses_a_release_pin_that_is_not_its_own_and_writes_nothing(dr: Any, tmp_path: Path, case: str) -> None:
    arch, transport, role = ("amd64", "local-build", "pc") if case.startswith("amd64") else ("arm64", "local-build", "a1-metal")
    if case.startswith("tar-"):
        transport = "tar"
    if case == "release-ecr-is-v1s-id":
        transport = "ecr"
    sr = stack_run(tmp_path, role)
    imgs = drill_set4()
    argv, out = manifest_argv(tmp_path, role, arch, transport, sr, imgs)
    pins = tmp_path / "pins.json"
    if arch == "arm64":
        doc = json.loads(pins.read_text(encoding="utf-8"))
        rel = doc["arm64"][RELEASE]
        if case == "release-id-is-v1s":
            rel["id"] = doc["arm64"]["1.0.0"]["id"]
        elif case == "release-config-is-v2s":
            rel["config_digest"] = doc["arm64"]["1.1.0"]["config_digest"]
        elif case == "release-not-a-pair":
            rel["config_digest"] = "sha256:" + "z" * 64
        elif case == "release-null":
            doc["arm64"][RELEASE] = None
        elif case == "release-ecr-is-v1s-id":
            rel["ecr_manifest_digest"] = doc["arm64"]["1.0.0"]["id"]
        pins.write_text(json.dumps(doc), encoding="utf-8")
    else:
        ids = json.loads(store_ids_with_release(tmp_path).read_text(encoding="utf-8"))
        if case == "amd64-release-null":
            ids["images"][RELEASE] = None                  # a null 2.0.0 is not an absent one
        else:
            ids["images"][RELEASE]["store_id"] = ids["images"]["1.0.0"]["store_id"]
        (tmp_path / "ids.json").write_text(json.dumps(ids), encoding="utf-8")
        argv[argv.index("--store-ids") + 1] = str(tmp_path / "ids.json")
    held: List[Path] = []
    if case == "tar-without-the-release":
        save_tar(tmp_path / "in" / "sdv-drill.tar", [imgs[v] for v in VERSIONS])        # the save of the three alone
    elif case == "tar-release-exists":
        d = out.parent / "drill-tars"
        d.mkdir()
        held = [d / ("%s-2.0.0-arm64.tar" % APP)]
        held[0].write_bytes(b"an earlier session's tar of 2.0.0")
    assert dr.main(argv) == 2
    assert not out.exists()
    tars = out.parent / "drill-tars"
    assert sorted(tars.iterdir() if tars.exists() else []) == held
    if held:
        assert held[0].read_bytes() == b"an earlier session's tar of 2.0.0"


def test_check_save_takes_the_four_when_the_pins_hold_2_0_0_and_never_fewer_or_more(dr: Any, tmp_path: Path) -> None:
    imgs = drill_set4()
    four = dr.read_pins(write_pins(tmp_path / "pins4.json", imgs))
    assert list(four) == list(VERSIONS) + [RELEASE]
    assert four[RELEASE] == {"id": imgs[RELEASE].id, "config_digest": imgs[RELEASE].config_digest}
    three = dr.read_pins(write_pins(tmp_path / "pins3.json", drill_set()))
    assert list(three) == list(VERSIONS)
    save_tar(tmp_path / "four.tar", imgs.values())
    save_tar(tmp_path / "three.tar", [imgs[v] for v in VERSIONS])
    with dr.OciTar(tmp_path / "four.tar") as t:
        proved = dr.check_save(t, four, "arm64")
    assert {v: proved[v][2] for v in proved} == {v: imgs[v].config_digest for v in list(VERSIONS) + [RELEASE]}
    with dr.OciTar(tmp_path / "three.tar") as t:
        assert sorted(dr.check_save(t, three, "arm64")) == sorted(VERSIONS)
        with pytest.raises(dr.DrillError, match="the pins' four"):
            dr.check_save(t, four, "arm64")                         # a save of three is not the four pins
    with dr.OciTar(tmp_path / "four.tar") as t:
        with pytest.raises(dr.DrillError, match="the pins' three"):
            dr.check_save(t, three, "arm64")                        # nor a save of four the three


# --- run: the world the drill runs against -------------------------------------------------------------------------

class Done(NamedTuple):
    returncode: int
    stdout: str
    stderr: str


class FakeUpdater:
    """The updater as the drill sees it: it reads the spool when the drill sleeps, logs WP1's events, and after `lag`
    more polls decides as WP1's decision order does for the drill's records and writes the status with WP1's own
    write_status. Records for the images in `ignore` are never processed (no record event, no status)."""

    def __init__(self, w: "World", manifest: Path, state: Path) -> None:
        self.w = w
        m = json.loads(manifest.read_text(encoding="utf-8"))
        self.entries = {c["image_id"]: c for c in m["components"] if c["form"] == "container"}
        self.log_path = state / "ota-lite.jsonl"
        self.current: Optional[str] = None
        self.last: Optional[str] = None
        self.pending: Optional[List[Any]] = None
        self.log("updater-start", host_role=m["host_role"], arch=m["arch"])

    def log(self, event: str, **fields: Any) -> None:
        rec = dict(fields, t_wall=round(self.w.t, 3), event=event)
        with open(self.log_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, sort_keys=True, separators=(",", ":")) + "\n")

    def poll(self) -> None:
        if self.pending is not None:
            self.pending[1] -= 1
            if self.pending[1] <= 0:
                self.act(self.pending[0])
                self.pending = None
            return
        try:
            data = (self.w.spool / "desired.json").read_bytes()
        except FileNotFoundError:
            return
        mark = "sha256:" + _sha(data)
        if mark == self.last:
            return
        self.last = mark
        rec = json.loads(data)
        if rec["image_id"] in self.w.ignore:
            return
        self.log("record", mark=mark)
        self.log("request", image_id=rec["image_id"], scenario=rec["scenario"])
        self.pending = [rec, self.w.lag]

    def act(self, rec: Dict[str, Any]) -> None:
        img, result = rec["image_id"], "applied"
        if img is not None:
            e = self.entries.get(img)
            if e is None:
                self.log("refused", step="4", reason="the image ID is no container entry of the manifest")
                result = "refused"
            elif e["class"] != "app":
                self.log("refused", step="5", reason="the image ID's entry is of class platform, not app")
                result = "refused"
            elif e["app_version"] == "1.2.0":
                self.log("start", image_id=img, exit=0)
                self.log("check", image_id=img, ok=False, reason="the container exited", beats=0)
                self.log("rollback", to=self.current)
                result = "rolled-back"
            else:
                self.log("start", image_id=img, exit=0)
                self.current = img
                self.w.app_started(img, e["app_version"])
        else:
            self.log("refused", step="8", reason="a scenario request with no twin-control marker")
            result = "refused"
        if self.w.status_broken:
            return
        self.w.ota[0].write_status(self.w.status, self.current, None, result)
        if self.w.reorder_status:
            doc = json.loads((self.w.status / "status.json").read_text(encoding="utf-8"))
            (self.w.status / "status.json").write_text(
                json.dumps({"result": doc["result"], "scenario": doc["scenario"], "image_id": doc["image_id"]}), encoding="utf-8")
        if self.w.break_status_at is not None and img is not None and self.entries.get(img, {}).get("app_version") == self.w.break_status_at:
            (self.w.status / "status.json").unlink()
            (self.w.status / "status.json").mkdir()         # an error whose text names a host path
            self.w.status_broken = True
        state: Dict[str, Any] = {"version": 1, "current": self.current, "previous": None, "scenario": None, "starts": []}
        (self.log_path.parent / "state.json").write_text(json.dumps(state, sort_keys=True), encoding="utf-8")
        self.log("status", image_id=self.current, scenario=None, result=result)


class FakeProc:
    def __init__(self, w: "World", cmd: List[str]) -> None:
        self.w, self.cmd, self.polls = w, cmd, 0
        self.returncode: Optional[int] = None
        self.args = cmd
        self.k = k = len(w.procs)                         # this start's index: its exit status is player_rcs[k], or 0
        self.rc = w.player_rcs[k] if k < len(w.player_rcs) else 0

    def poll(self) -> Optional[int]:
        if self.returncode is None and self.w.player_exit_after is not None:
            self.polls += 1
            if self.polls >= self.w.player_exit_after:
                self.returncode = self.rc
                if self.rc == 0:
                    self.w.play_ended(self.k)             # a whole play: what the app did during it reaches the logs
        return self.returncode

    def terminate(self) -> None:
        self.w.calls.append(("terminate", self.cmd))
        if self.returncode is None:
            self.returncode = -15

    def kill(self) -> None:
        self.w.calls.append(("kill", self.cmd))
        if self.returncode is None:
            self.returncode = -9

    def wait(self, timeout: Optional[float] = None) -> int:
        if self.w.wait_timeouts > 0:                      # a player that does not end when asked: wait times out
            self.w.wait_timeouts -= 1
            raise subprocess.TimeoutExpired(self.cmd, timeout or 0)
        return self.returncode if self.returncode is not None else -15


class World:
    """The host as the drill's runner, popen, clock and sleep see it."""

    def __init__(self, tmp_path: Path, ota: Any, spool_mod: Any, monkeypatch: pytest.MonkeyPatch, dr: Any) -> None:
        self.tmp, self.ota, self.spool_mod = tmp_path, ota, spool_mod
        self.spool, self.status = tmp_path / "spool", tmp_path / "status"
        self.state, self.record = tmp_path / "ota-state", tmp_path / "record"
        self.spool.mkdir()
        self.status.mkdir()
        self.t = 1000.0
        self.calls: List[Any] = []
        self.procs: List[FakeProc] = []
        self.unexpected: List[List[str]] = []
        self.unit = "inactive"
        self.unit_start_rc = 0
        self.unit_start_err = ""                          # what a refused `unit start` says on its stderr
        self.on_unit_stop: Optional[Callable[[], None]] = None     # runs when the drill calls `unit stop`
        self.stack_run_name: Optional[str] = None         # the stack run directory's name: stack.py's label is `<name>/up`
        self.wait_timeouts = 0                            # the next waits on a player that raise TimeoutExpired
        self.reorder_status = False                       # the updater's status file holds its keys in another order
        self.updater: Optional[FakeUpdater] = None
        self.lag = 2
        self.ignore: Tuple[Optional[str], ...] = ()
        self.stack_up = True
        self.stack_names = ["sdv-stack-databroker", "sdv-stack-mock-provider", "sdv-stack-recorder", "sdv-stack-witness",
                            "sdv-stack-can-provider"]
        self.break_status_at: Optional[str] = None
        self.status_broken = False
        self.ota_app = False
        self.player_exit_after: Optional[int] = None
        self.player_rcs: List[int] = []                   # the k-th player's exit status (0 beyond the list)
        self.sudo_ok = True                               # False: the --sudo prefix cannot run (no NOPASSWD)
        self.popen_error = False
        self.speed_reads_empty = 0                        # the databroker holds no speed for this many reads after the player's start
        self.cat_error_at: Optional[int] = None
        self.cats = 0
        self.stop_at_sleep: Optional[int] = None
        self.sleeps = 0
        self.twin = False
        self.twin_lag = 2
        self.twin_seen: Dict[int, int] = {}
        self.lights: Dict[str, List[bool]] = {}           # the mock's writes of the light once that version runs ('Feeding')
        self.off_after: Optional[int] = None              # so many reads of the mock's log miss the light's last write
        self.requested: Dict[str, List[bool]] = {}        # the app's decisions (IsHazardRequested) once that version runs
        self.mock_extra: Dict[str, List[str]] = {}        # further lines the mock logs once that version runs
        self.heartbeat_image: Optional[str] = None        # the image_id the app's heartbeats name (default: the one started)
        self.logs_rc = 0                                  # docker logs' exit status
        self.stamps = 0
        self.mock_lines: List[str] = []                   # the mock provider's `docker logs -t` lines (its stderr)
        self.mock_line("INFO:mock_service:Feeding 'Vehicle.Body.Lights.Hazard.IsSignaling' with value False")   # its start
        self.app_log = ""                                 # `docker logs sdv-ota-app`: the running app container's records
        self.queued: List[Tuple[int, List[str], str]] = []    # per app start: (players started before it, mock lines, app log)
        self.mock_reads = 0                               # `docker logs -t` reads of the mock so far
        self.mock_late: Dict[int, List[str]] = {}         # lines the mock writes just before its k-th read (1-based)
        self.mock_read_rc: Dict[int, int] = {}            # the k-th read's exit status, where it is not logs_rc
        self.app_reads = 0                                # `docker logs` reads of the app so far
        self.app_read_rc: Dict[int, int] = {}             # as mock_read_rc
        self.marker = tmp_path / "twin-control"
        monkeypatch.setenv("SDV_TWIN_CONTROL_MARKER", str(self.marker))
        monkeypatch.delenv("REPO_COMMIT", raising=False)
        self.proc = tmp_path / "proc"
        (self.proc / "1").mkdir(parents=True)
        (self.proc / "1" / "comm").write_text("systemd\n", encoding="utf-8")
        self.net = tmp_path / "net"
        (self.net / "vcan0").mkdir(parents=True)
        (self.net / "vcan0" / "flags").write_text("0xc1\n", encoding="ascii")          # NOARP, RUNNING, UP
        (self.net / "lo").mkdir()
        monkeypatch.setattr(dr, "PROC", str(self.proc))
        monkeypatch.setattr(dr, "NET_SYSFS", str(self.net))
        monkeypatch.setattr(dr, "LISTEN_S", 0.0)          # nobody else sends here; the cases with a sender say so
        bins = tmp_path / "bin"
        bins.mkdir()
        self.sim_py, self.ota_py = str(bins / "sim-python"), str(bins / "ota-python")
        for p in (self.sim_py, self.ota_py):
            Path(p).write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            os.chmod(p, 0o755)
        self.dr = dr

    # -- the seams --

    def runner(self, cmd: Sequence[str]) -> Done:
        cmd = list(cmd)
        self.calls.append(("run", cmd))
        inner = cmd[len(SUDO):] if cmd[:len(SUDO)] == SUDO else cmd
        if inner[:2] == ["cat", "--"] and len(inner) == 3:
            if cmd[:len(SUDO)] == SUDO and not self.sudo_ok:
                return Done(1, "", "sudo: a password is required")
            if inner[2] == "/dev/null":
                return Done(0, "", "")
            self.cats += 1
            if self.cat_error_at is not None and self.cats == self.cat_error_at:
                raise RuntimeError("a stand-in's runner broke")
            try:
                return Done(0, Path(inner[2]).read_text(encoding="utf-8"), "")
            except FileNotFoundError:
                return Done(1, "", "cat: no such file")
        if cmd == ["systemctl", "is-active", "ota-lite"]:
            return Done(0 if self.unit == "active" else 3, self.unit + "\n", "")
        if cmd[:2] == ["docker", "ps"]:
            if any(a.startswith("label=sdv.stack.run=") for a in cmd):
                # only stack.py's own label, `<run>/up`, names the stack's containers; any other filter finds none
                mine = cmd == ["docker", "ps", "--filter", "label=sdv.stack.run=%s/up" % self.stack_run_name, "--format", "{{.Names}}"]
                return Done(0, "".join(n + "\n" for n in self.stack_names) if self.stack_up and mine else "", "")
            if any(a.startswith("name=") for a in cmd):
                return Done(0, "sdv-ota-app\n" if self.ota_app else "", "")
        if cmd == ["docker", "logs", "-t", "sdv-stack-mock-provider"]:
            self.mock_reads += 1
            for body in self.mock_late.get(self.mock_reads, []):
                self.mock_line(body)
            lines = self.mock_lines
            if self.off_after and lines[-1:] and lines[-1].endswith("value False") and any(x.endswith("value True") for x in lines):
                self.off_after -= 1
                lines = lines[:-1]
            return Done(self.mock_read_rc.get(self.mock_reads, self.logs_rc), "", "".join(line + "\n" for line in lines))
        if cmd == ["docker", "logs", "sdv-ota-app"]:
            self.app_reads += 1
            return Done(self.app_read_rc.get(self.app_reads, self.logs_rc), self.app_log, "")
        if cmd[:3] == [self.ota_py, "-B", str(OTA_LITE)]:
            sub = cmd[3:]
            if sub[:2] == ["unit", "start"]:
                if self.unit_start_rc == 0:
                    self.unit = "active"
                    self.updater = FakeUpdater(self, Path(sub[sub.index("--manifest") + 1]), Path(sub[sub.index("--state") + 1]))
                return Done(self.unit_start_rc, "ota-lite: unit ota-lite is %s\n" % self.unit, self.unit_start_err)
            if sub == ["unit", "stop"]:
                if self.on_unit_stop is not None:
                    self.on_unit_stop()
                self.unit = "inactive"
                return Done(0, "ota-lite: unit ota-lite is inactive\n", "")
            if sub == ["teardown", "--docker", "docker"]:
                return Done(0, "ota-lite teardown: 0 container(s) labelled sdv.ota.app removed, 0 left\n", "")
        if cmd[:3] == [self.ota_py, "-B", "-c"] and cmd[5:] == ["127.0.0.1:55555", "Vehicle.Speed"]:
            assert self.procs, "the speed was asked for before the player ran"
            self.speed_reads_empty -= 1
            return Done(0, json.dumps({"Vehicle.Speed": 12.5 if self.speed_reads_empty < 0 else None}), "")
        self.unexpected.append(cmd)
        return Done(127, "", "not a call this stand-in knows")

    def mock_line(self, body: str) -> None:
        """One line of the mock's log as `docker logs -t` gives it: dockerd's stamp (trailing zeros cut, as docker cuts
        them) and the body."""
        k = self.stamps
        self.stamps += 1
        self.mock_lines.append("2099-01-01T%02d:%02d:%02d.%sZ %s" % (k // 3600, k // 60 % 60, k % 60, ("5", "25", "125")[k % 3], body))

    def app_started(self, img: str, version: str) -> None:
        """The updater started `version` (image `img`): the app container's log is the new container's first heartbeat.
        What that version does under the replay (the mock's writes of its lights and its further lines, and the app's
        decisions, each followed by a heartbeat that publishes it) is queued, and reaches the two logs only when a play
        that started after this start ends with exit 0 (play_ended): the replay's braking comes within a whole play."""
        bodies = ["INFO:mock_service:Feeding 'Vehicle.Body.Lights.Hazard.IsSignaling' with value %s" % value
                  for value in self.lights.get(version, [])] + list(self.mock_extra.get(version, []))
        named = self.heartbeat_image or img

        def beat(seq: int, requested: bool) -> Dict[str, Any]:
            return {"event": "heartbeat", "record": {"schema_version": 1, "app": APP, "app_version": version, "image_id": named,
                                                     "seq": seq, "state": "ok", "hazard_requested": requested, "actuate_result": "none"},
                    "inputs_received": {}, "t": float(seq), "t_wall": 4070908800.0 + seq}
        recs = [{"event": "subscribed", "t": 0.0}, beat(1, False)]
        for i, value in enumerate(self.requested.get(version, [])):
            recs.append({"event": "decision", "hazard": value, "v": 10.0, "a": -3.6, "decel": 3.6, "trigger": "a", "t": 1.5 + i})
            recs.append({"event": "actuate", "value": value, "result": "ok", "t": 1.6 + i})
            recs.append(beat(2 + i, value))
        self.app_log = "".join(json.dumps(r, sort_keys=True) + "\n" for r in recs[:2])
        self.queued.append((len(self.procs), bodies, "".join(json.dumps(r, sort_keys=True) + "\n" for r in recs)))

    def play_ended(self, k: int) -> None:
        """The k-th start of the player ended with exit 0: every queued start before it reaches the mock's log, and the
        latest one (the running container) its app log too."""
        due = [q for q in self.queued if q[0] <= k]
        if not due:
            return
        self.queued = [q for q in self.queued if q[0] > k]
        for _after, bodies, _log in due:
            for body in bodies:
                self.mock_line(body)
        if not self.queued:
            self.app_log = due[-1][2]

    def popen(self, cmd: Sequence[str]) -> FakeProc:
        self.calls.append(("popen", list(cmd)))
        if self.popen_error:
            raise OSError(2, "No such file or directory")
        p = FakeProc(self, list(cmd))
        self.procs.append(p)
        return p

    def clock(self) -> float:
        return self.t

    def sleep(self, s: float) -> None:
        self.sleeps += 1
        if self.stop_at_sleep is not None and self.sleeps == self.stop_at_sleep:
            raise self.dr.Stopped(signal.SIGTERM)
        self.t += s
        if self.twin:
            self.connector()
        if self.unit == "active" and self.updater is not None:
            self.updater.poll()

    def connector(self) -> None:
        """The twin connector's stand-in: the record next-step.json names reaches the spool a few polls later."""
        nxt = self.record / "next-step.json"
        if not nxt.exists():
            return
        doc = json.loads(nxt.read_text(encoding="utf-8"))
        n = doc["n"]
        self.twin_seen[n] = self.twin_seen.get(n, 0) + 1
        if self.twin_seen[n] == self.twin_lag:
            want = self.spool_mod.encode(doc["record"])
            try:
                assert (self.spool / "desired.json").read_bytes() != want, "the drill wrote the spool itself"
            except FileNotFoundError:
                pass
            self.spool_mod.write(self.spool, doc["record"])

    # -- reading what happened --

    def named(self) -> List[str]:
        out = []
        for c in self.calls:
            if c[0] in ("popen", "terminate", "kill"):
                out.append(c[0])
                continue
            cmd = c[1]
            inner = cmd[len(SUDO):] if cmd[:len(SUDO)] == SUDO else cmd
            if inner[:2] == ["cat", "--"]:
                out.append("cat " + Path(inner[2]).name)
            elif cmd[:3] == [self.ota_py, "-B", str(OTA_LITE)]:
                out.append(" ".join(cmd[3:5]) if cmd[3] == "unit" else cmd[3])
            else:
                out.append(" ".join(cmd[:2]))
        return out

    def unit_start(self) -> List[str]:
        return next(c[1] for c in self.calls if c[0] == "run" and c[1][3:5] == ["unit", "start"])


@pytest.fixture()
def world(tmp_path: Path, ota: Any, spool: Any, monkeypatch: pytest.MonkeyPatch, dr: Any) -> World:
    return World(tmp_path, ota, spool, monkeypatch, dr)


def write_manifest(dr: Any, tmp_path: Path, host_role: str, arch: str, transport: str = "local-build") -> Tuple[Path, Path]:
    sr = stack_run(tmp_path, host_role)
    argv, out = manifest_argv(tmp_path, host_role, arch, transport, sr)
    assert dr.main(argv) == 0
    return out, sr


def run_argv(w: World, manifest: Path, sr: Path, via: str = "spool", timeout: int = 20, extra: Sequence[str] = ()) -> List[str]:
    w.stack_run_name = sr.name
    return ["run", "--manifest", str(manifest), "--state", str(w.state), "--record", str(w.record), "--stack-run", str(sr),
            "--sim-python", w.sim_py, "--ota-python", w.ota_py, "--via", via, "--spool-dir", str(w.spool),
            "--status-dir", str(w.status), "--sudo", " ".join(SUDO), "--step-timeout-s", str(timeout)] + list(extra)


def drill_run(dr: Any, w: World, argv: List[str]) -> int:
    return int(dr.main(argv, runner=w.runner, popen=w.popen, clock=w.clock, sleep=w.sleep))


def result(w: World) -> Dict[str, Any]:
    return json.loads((w.record / "drill-result.json").read_text(encoding="utf-8"))


def rows(res: Dict[str, Any]) -> List[Tuple[Any, ...]]:
    return [(s["n"], s["asks"], s["app_version"], s["scenario"], s["result"], s["refused_step"], s["rollback"]) for s in res["steps"]]


def assert_the_end_ran(w: World) -> None:
    names = w.named()
    tail = names[max(i for i, n in enumerate(names) if n == "unit start") + 1:]
    assert "terminate" in tail and "unit stop" in tail and "teardown" in tail
    assert tail.index("terminate") < tail.index("unit stop") < tail.index("teardown")
    assert "cat state.json" in tail and "cat ota-lite.jsonl" in tail
    assert names.count("unit stop") == 1 and names.count("teardown") == 1
    assert w.unit == "inactive"
    assert w.procs and all(p.returncode is not None for p in w.procs)


# --- run: the six steps --------------------------------------------------------------------------------------------

@pytest.mark.parametrize("host_role, arch, via", [("pc", "amd64", "spool"), ("a1-metal", "arm64", "spool"), ("pc", "amd64", "twin")])
def test_the_six_steps_records_in_order(dr: Any, world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                        host_role: str, arch: str, via: str) -> None:
    monkeypatch.setenv("REPO_COMMIT", COMMIT)
    manifest, sr = write_manifest(dr, tmp_path, host_role, arch)
    world.twin = via == "twin"
    assert drill_run(dr, world, run_argv(world, manifest, sr, via)) == 0
    res = result(world)
    assert rows(res) == TABLE
    assert res["format"] == 1 and res["verdict"] == "ok" and res["problems"] == []
    assert (res["host_role"], res["arch"], res["transport"], res["via"], res["repo_commit"]) == (host_role, arch, "local-build", via, COMMIT)
    assert res["manifest_sha256"] == "sha256:" + _sha(manifest.read_bytes())
    m = json.loads(manifest.read_text(encoding="utf-8"))
    by_version = {c["app_version"]: c["image_id"] for c in m["components"] if c["class"] == "app"}
    want_ids = [by_version["1.0.0"]] + [by_version["1.1.0"]] * 5
    for step, want in zip(res["steps"], want_ids):
        raw = (world.record / ("status-%d.json" % step["n"])).read_bytes()
        assert json.loads(raw) == {"image_id": want, "scenario": None, "result": step["result"]}
        assert step["image_id"] == want and isinstance(step["waited_s"], (int, float)) and step["timed_out"] is False
    assert (world.record / "ota-lite.jsonl").read_bytes() == (world.state / "ota-lite.jsonl").read_bytes()
    assert_the_end_ran(world)
    assert world.unexpected == []
    if via == "twin":
        nxt = json.loads((world.record / "next-step.json").read_text(encoding="utf-8"))
        assert nxt["n"] == 6 and nxt["record"] == {"image_id": None, "scenario": SCENARIO}


def write_manifest4(dr: Any, tmp_path: Path, host_role: str, arch: str) -> Tuple[Path, Path]:
    """The manifest `drill.py manifest` writes once 2.0.0 is pinned (arm64) or among the store IDs (amd64)."""
    sr = stack_run(tmp_path, host_role)
    argv, out = manifest_argv(tmp_path, host_role, arch, "local-build", sr, drill_set4() if arch == "arm64" else None)
    if arch == "amd64":
        argv[argv.index("--store-ids") + 1] = str(store_ids_with_release(tmp_path))
    assert dr.main(argv) == 0
    return out, sr


@pytest.mark.parametrize("host_role, arch", [("a1-metal", "arm64"), ("pc", "amd64")])
def test_the_six_steps_run_unchanged_on_a_manifest_that_holds_the_release(dr: Any, world: World, tmp_path: Path,
                                                                          host_role: str, arch: str) -> None:
    """With 2.0.0 pinned beside the three, the manifest has four app entries and the six steps still run on
    it as they did on three: the same table, every record one of the three versions' or the bridge's, never 2.0.0's."""
    manifest, sr = write_manifest4(dr, tmp_path, host_role, arch)
    m = json.loads(manifest.read_text(encoding="utf-8"))
    by_version = {c["app_version"]: c["image_id"] for c in m["components"] if c["class"] == "app"}
    assert sorted(by_version) == list(VERSIONS) + [RELEASE]
    assert drill_run(dr, world, run_argv(world, manifest, sr)) == 0
    res = result(world)
    assert rows(res) == TABLE
    assert res["verdict"] == "ok" and res["problems"] == []
    assert by_version[RELEASE] not in [s["image_id"] for s in res["steps"]]
    assert_the_end_ran(world)
    assert world.unexpected == []
    ids = dr.drill_ids(m)
    assert sorted(ids) == sorted(list(VERSIONS) + ["bridge", "scenario", "transport"])
    assert [ids[v] for v in VERSIONS] == [by_version[v] for v in VERSIONS]


@pytest.mark.parametrize("case", ["fourth-is-another-version", "release-twice", "release-holds-the-unknown-id",
                                  "release-not-a-digest", "release-of-another-app", "release-without-a-v3",
                                  "release-names-v2s-id", "release-names-the-bridges-id", "release-other-transport"])
def test_run_refuses_a_fourth_app_entry_that_is_not_the_release(dr: Any, world: World, tmp_path: Path, case: str) -> None:
    """Only the three, or the three and 2.0.0, are a drill's app entries: any other fourth (or fifth) entry is refused
    before anything starts, and so is a 2.0.0 entry whose image ID is not a config digest, is the drill's unknown one,
    or is another entry's."""
    manifest, sr = write_manifest4(dr, tmp_path, "a1-metal", "arm64")
    m = json.loads(manifest.read_text(encoding="utf-8"))
    rel = next(c for c in m["components"] if c.get("app_version") == RELEASE)
    if case == "fourth-is-another-version":
        rel["app_version"] = "1.3.0"
    elif case == "release-twice":
        m["components"].append(dict(rel, image_id="sha256:" + "2c" * 32))
    elif case == "release-holds-the-unknown-id":
        rel["image_id"] = dr.UNKNOWN_IMAGE_ID
    elif case == "release-not-a-digest":
        rel["image_id"] = "not-a-digest"
    elif case == "release-of-another-app":
        rel["name"] = "another-app"
    elif case == "release-names-v2s-id":           # a status naming that ID could not tell 1.1.0 from 2.0.0
        rel["image_id"] = next(c["image_id"] for c in m["components"] if c.get("app_version") == "1.1.0")
    elif case == "release-names-the-bridges-id":   # a status naming it could not tell 2.0.0 from the bridge
        rel["image_id"] = next(c["image_id"] for c in m["components"] if c.get("class") == "platform")
    elif case == "release-other-transport":        # the four app entries share one transport
        rel["pull"] = {"via": "ecr", "ref": "<registry>/sdv-twin/hard-brake-hazard@" + rel["pull"]["store_id"],
                       "manifest_digest": rel["pull"]["store_id"]}
    else:
        m["components"] = [c for c in m["components"] if c.get("app_version") != "1.2.0"]
    manifest.write_text(json.dumps(m), encoding="utf-8")
    with pytest.raises(dr.DrillError):
        dr.drill_ids(m)
    assert drill_run(dr, world, run_argv(world, manifest, sr)) == 2
    names = world.named()
    assert "unit start" not in names and "popen" not in names and "teardown" not in names
    assert not world.record.exists()


def test_each_spool_record_is_the_connectors_form(dr: Any, world: World, tmp_path: Path, spool: Any) -> None:
    """The records the drill writes are spool.py's own bytes, one per step, the platform one naming the bridge."""
    manifest, sr = write_manifest(dr, tmp_path, "pc", "amd64")
    seen: List[bytes] = []
    real = world.sleep

    def watch(s: float) -> None:
        try:
            data = (world.spool / "desired.json").read_bytes()
        except FileNotFoundError:
            data = b""
        if data and (not seen or seen[-1] != data):
            seen.append(data)
        real(s)
    world_sleep = watch
    assert int(dr.main(run_argv(world, manifest, sr), runner=world.runner, popen=world.popen, clock=world.clock,
                       sleep=world_sleep)) == 0
    m = json.loads(manifest.read_text(encoding="utf-8"))
    apps = {c["app_version"]: c["image_id"] for c in m["components"] if c["class"] == "app"}
    bridge = next(c["image_id"] for c in m["components"] if c["class"] == "platform")
    recs = [{"image_id": apps["1.0.0"], "scenario": None}, {"image_id": apps["1.1.0"], "scenario": None},
            {"image_id": apps["1.2.0"], "scenario": None}, {"image_id": bridge, "scenario": None},
            {"image_id": dr.UNKNOWN_IMAGE_ID, "scenario": None}, {"image_id": None, "scenario": SCENARIO}]
    assert seen == [spool.encode(r) for r in recs]
    assert dr.UNKNOWN_IMAGE_ID not in json.dumps(m)


def test_app_version_is_the_manifests_on_amd64_whose_ids_no_pin_holds(dr: Any, world: World, tmp_path: Path) -> None:
    manifest, sr = write_manifest(dr, tmp_path, "pc", "amd64")
    pins = json.loads((DRILL_DIR / "drill-images.json").read_text(encoding="utf-8"))
    assert not set(json.dumps(pins).split('"')) & {c["image_id"] for c in json.loads(manifest.read_text())["components"]}
    assert drill_run(dr, world, run_argv(world, manifest, sr)) == 0
    assert [s["app_version"] for s in result(world)["steps"]] == ["1.0.0"] + ["1.1.0"] * 5


def test_a_slow_updater_is_waited_for(dr: Any, world: World, tmp_path: Path) -> None:
    """Each step's status is read only after its own status event: a lag of many polls changes nothing."""
    manifest, sr = write_manifest(dr, tmp_path, "pc", "amd64")
    world.lag = 9
    assert drill_run(dr, world, run_argv(world, manifest, sr, timeout=30)) == 0
    assert rows(result(world)) == TABLE


def test_two_consecutive_refusals_are_told_apart_by_their_events(dr: Any) -> None:
    """Steps 4 and 5 write the same status bytes; each step's outcome is the first status event after its own record."""
    status = {"event": "status", "image_id": "sha256:" + "a" * 64, "scenario": None, "result": "refused"}
    log = [{"event": "record", "mark": "sha256:" + "4" * 64}, {"event": "refused", "step": "5", "reason": "r"}, dict(status, t_wall=1.0),
           {"event": "record", "mark": "sha256:" + "5" * 64}]
    assert dr.outcome(log, "sha256:" + "4" * 64, 0)["refused_step"] == "5"
    assert dr.outcome(log, "sha256:" + "5" * 64, 0) is None
    log += [{"event": "refused", "step": "4", "reason": "r"}, dict(status, t_wall=2.0)]
    got = dr.outcome(log, "sha256:" + "5" * 64, 0)
    assert got["refused_step"] == "4" and got["status"]["t_wall"] == 2.0 and got["rollback"] is False
    assert dr.outcome(log, "sha256:" + "4" * 64, 3) is None          # an earlier step's events are not this one's


# --- run: a step that never gets its status, and the end on every way out --------------------------------------------

def test_a_step_without_its_status_event_is_a_problem_and_the_rest_still_run(dr: Any, world: World, tmp_path: Path) -> None:
    manifest, sr = write_manifest(dr, tmp_path, "pc", "amd64")
    v2 = next(c["image_id"] for c in json.loads(manifest.read_text())["components"] if c.get("app_version") == "1.1.0")
    world.ignore = (v2,)
    assert drill_run(dr, world, run_argv(world, manifest, sr, timeout=7)) == 1
    res = result(world)
    assert [s["n"] for s in res["steps"]] == [1, 2, 3, 4, 5, 6]
    s2 = res["steps"][1]
    assert s2["timed_out"] is True and s2["result"] is None and s2["app_version"] is None
    assert [s["result"] for s in res["steps"][2:]] == ["rolled-back", "refused", "refused", "refused"]
    assert res["verdict"] == "not ok" and any("step 2" in p for p in res["problems"])
    assert_the_end_ran(world)


def test_the_last_step_timing_out_still_stops_everything(dr: Any, world: World, tmp_path: Path) -> None:
    manifest, sr = write_manifest(dr, tmp_path, "pc", "amd64")
    world.ignore = (None,)                 # the scenario request (no image) is never processed
    assert drill_run(dr, world, run_argv(world, manifest, sr, timeout=5)) == 1
    assert result(world)["steps"][-1]["timed_out"] is True
    assert_the_end_ran(world)
    assert (world.record / "state.json").exists() and (world.record / "ota-lite.jsonl").exists()


def test_an_error_mid_run_still_runs_the_end(dr: Any, world: World, tmp_path: Path) -> None:
    manifest, sr = write_manifest(dr, tmp_path, "pc", "amd64")
    world.cat_error_at = 12
    assert drill_run(dr, world, run_argv(world, manifest, sr)) == 1
    res = result(world)
    assert res["verdict"] == "not ok" and res["problems"]
    assert_the_end_ran(world)


def test_an_error_naming_a_host_path_leaves_no_path_in_the_record(dr: Any, world: World, tmp_path: Path) -> None:
    manifest, sr = write_manifest(dr, tmp_path, "pc", "amd64")
    world.break_status_at = "1.1.0"
    assert drill_run(dr, world, run_argv(world, manifest, sr, timeout=5)) == 1
    res = result(world)
    assert any("step 2" in p and "IsADirectoryError" in p for p in res["problems"])
    for f in world.record.iterdir():
        text = f.read_text(encoding="utf-8")
        assert str(tmp_path) not in text and "/tmp/" not in text, f.name
    assert_the_end_ran(world)


def test_a_stop_signal_mid_run_still_runs_the_end(dr: Any, world: World, tmp_path: Path) -> None:
    manifest, sr = write_manifest(dr, tmp_path, "pc", "amd64")
    world.stop_at_sleep = 8
    assert drill_run(dr, world, run_argv(world, manifest, sr)) == 1
    res = result(world)
    assert len(res["steps"]) < 6 and any("signal" in p for p in res["problems"])
    assert_the_end_ran(world)


def test_sigterm_raises_stopped_once_the_handlers_are_installed(dr: Any) -> None:
    saved = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGINT)}
    try:
        dr.install_signals()
        with pytest.raises(dr.Stopped):
            os.kill(os.getpid(), signal.SIGTERM)
            for _ in range(1000):
                pass
    finally:
        for s, h in saved.items():
            signal.signal(s, h)


def test_a_second_stop_signal_while_the_end_runs_does_not_cut_the_end_short(dr: Any, world: World, tmp_path: Path) -> None:
    """The first stop signal comes mid-run; a second one comes while `ota_lite.py unit stop` runs (the caller's cap
    repeating itself). The end ignores it: the record is written and the teardown and the copies still happen."""
    manifest, sr = write_manifest(dr, tmp_path, "pc", "amd64")
    world.stop_at_sleep = 8
    world.on_unit_stop = lambda: os.kill(os.getpid(), signal.SIGTERM)
    saved = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGINT)}
    try:
        dr.install_signals()
        assert drill_run(dr, world, run_argv(world, manifest, sr)) == 1
    finally:
        for s, h in saved.items():
            signal.signal(s, h)
    assert (world.record / "drill-result.json").exists()
    names = world.named()
    tail = names[names.index("unit stop") + 1:]
    assert "teardown" in tail and "cat ota-lite.jsonl" in tail and "cat state.json" in tail
    assert names.count("unit stop") == 1 and names.count("teardown") == 1 and world.unit == "inactive"


def test_a_failed_unit_start_is_undone_and_refused(dr: Any, world: World, tmp_path: Path) -> None:
    manifest, sr = write_manifest(dr, tmp_path, "pc", "amd64")
    world.unit_start_rc = 1
    assert drill_run(dr, world, run_argv(world, manifest, sr)) == 2
    names = world.named()
    assert "unit stop" in names and "teardown" in names and "popen" not in names
    assert world.unexpected == []


def test_a_refused_unit_start_prints_the_updaters_reason_and_the_record_does_not_hold_it(
        dr: Any, world: World, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A metal session's run.log is the drill's output: the launcher's reason (its stdout and stderr, line by line, each
    prefixed as the drill's own lines are) is there, and the record, which is the updater's and the drill's facts, holds
    none of it."""
    manifest, sr = write_manifest(dr, tmp_path, "pc", "amd64")
    world.unit_start_rc = 2
    world.unit_start_err = "ota-lite: refused: a stand-in's reason\nand its second line\n"
    capsys.readouterr()
    assert drill_run(dr, world, run_argv(world, manifest, sr)) == 2
    out = capsys.readouterr().out
    assert "drill.py run: ota_lite.py unit start exited 2\n" in out
    assert "drill.py run: ota-lite: refused: a stand-in's reason\n" in out and "drill.py run: and its second line\n" in out
    assert "drill.py run: ota-lite: unit ota-lite is inactive\n" in out                 # its stdout, the same way
    for f in world.record.iterdir():
        assert "a stand-in's reason" not in f.read_text(encoding="utf-8"), f.name


def test_a_player_that_cannot_start_is_undone_and_refused(dr: Any, world: World, tmp_path: Path) -> None:
    manifest, sr = write_manifest(dr, tmp_path, "pc", "amd64")
    world.popen_error = True
    assert drill_run(dr, world, run_argv(world, manifest, sr)) == 2
    names = world.named()
    assert names.index("unit start") < names.index("popen") < names.index("unit stop") < names.index("teardown")
    assert world.unit == "inactive"


def test_no_record_is_written_before_the_replays_first_speed_is_in_the_databroker(dr: Any, world: World, tmp_path: Path) -> None:
    """The updater refuses a switch while the databroker holds no speed: the first record waits for one."""
    manifest, sr = write_manifest(dr, tmp_path, "pc", "amd64")
    world.speed_reads_empty = 3
    seen: List[bool] = []
    sleep = world.sleep

    def watched(s: float) -> None:
        if world.speed_reads_empty >= 0:
            seen.append((world.spool / "desired.json").exists())
        sleep(s)
    world.sleep = watched                                             # type: ignore[method-assign]
    assert drill_run(dr, world, run_argv(world, manifest, sr)) == 0
    assert seen == [False] * 3 and rows(result(world)) == TABLE


def test_a_replay_whose_speed_never_reaches_the_databroker_is_undone_and_refused(dr: Any, world: World, tmp_path: Path) -> None:
    manifest, sr = write_manifest(dr, tmp_path, "pc", "amd64")
    world.speed_reads_empty = 10 ** 6
    assert drill_run(dr, world, run_argv(world, manifest, sr)) == 2
    res = result(world)
    assert res["steps"] == [] and any("no speed reached the databroker" in p for p in res["problems"])
    assert not (world.spool / "desired.json").exists() and world.unit == "inactive" and "terminate" in world.named()


def test_the_player_plays_the_stacks_recording_on_vcan0_in_a_loop(dr: Any, world: World, tmp_path: Path) -> None:
    manifest, sr = write_manifest(dr, tmp_path, "pc", "amd64")
    world.player_exit_after = 4
    assert drill_run(dr, world, run_argv(world, manifest, sr)) == 0
    starts = [c[1] for c in world.calls if c[0] == "popen"]
    assert len(starts) > 2
    assert all(cmd == [world.sim_py, "-m", "can.player", "-i", "socketcan", "-c", "vcan0", str(sr / "in" / "sigsim.log")]
               for cmd in starts)
    assert "terminate" in world.named()
    assert result(world)["player"]["starts"] == len(starts)


def test_a_player_that_never_played_is_a_problem(dr: Any, world: World, tmp_path: Path) -> None:
    """Every start of the player exiting non-zero at once (no python-can in the sim venv, no vcan0 access): the
    recording was never played, so the verdict is not ok whatever the updater said; the last start, which ended by
    itself before the end, counts as one of them."""
    manifest, sr = write_manifest(dr, tmp_path, "pc", "amd64")
    world.player_exit_after = 1
    world.player_rcs = [1] * 1000
    assert drill_run(dr, world, run_argv(world, manifest, sr)) == 1
    res = result(world)
    assert rows(res) == TABLE                                         # the updater's stand-in answers regardless
    assert res["player"]["starts"] == len(world.procs) > 2
    assert res["player"]["nonzero_exits"] == res["player"]["starts"]
    assert res["verdict"] == "not ok" and any("player never played" in p for p in res["problems"])
    names = world.named()
    assert "unit stop" in names and "teardown" in names and world.unit == "inactive"


def test_a_player_that_failed_once_and_then_played_is_no_problem(dr: Any, world: World, tmp_path: Path) -> None:
    """The rule is every start: one start that exited non-zero and later ones that played leave the verdict ok, and the
    one failure stands in the record's count."""
    manifest, sr = write_manifest(dr, tmp_path, "pc", "amd64")
    world.player_exit_after = 4
    world.player_rcs = [1]
    assert drill_run(dr, world, run_argv(world, manifest, sr)) == 0
    res = result(world)
    assert res["verdict"] == "ok" and res["player"]["nonzero_exits"] == 1 < res["player"]["starts"]


@pytest.mark.parametrize("rc, counted", [(1, 1), (0, 0)])
def test_a_player_that_ended_on_its_own_before_the_stop_is_counted_by_its_exit_status(dr: Any, rc: int, counted: int) -> None:
    """stop() finds a player that has already exited: a non-zero status is one of the record's nonzero_exits, a zero
    status is none."""
    class Ended:
        def poll(self) -> int:
            return rc

    p = dr.Player(["player"], lambda cmd: Ended(), lambda: 0.0)
    p.start()
    assert p.stop() is True
    assert p.record() == {"starts": 1, "nonzero_exits": counted}


def test_a_player_that_does_not_end_when_asked_is_killed(dr: Any, world: World, tmp_path: Path) -> None:
    """The first wait after terminate times out (a player that ignores it): the end kills it, and says it is stopped."""
    manifest, sr = write_manifest(dr, tmp_path, "pc", "amd64")
    world.wait_timeouts = 1
    assert drill_run(dr, world, run_argv(world, manifest, sr)) == 0
    names = world.named()
    assert names.index("terminate") < names.index("kill") < names.index("unit stop")
    assert result(world)["end"]["player_stopped"] is True


def test_a_status_file_with_its_keys_in_another_order_is_not_the_status_record(dr: Any, world: World, tmp_path: Path) -> None:
    """The status record is image_id, scenario, result in that order (write_status's bytes); the same keys in another
    order are not it, so no step reads a status from them."""
    manifest, sr = write_manifest(dr, tmp_path, "pc", "amd64")
    world.reorder_status = True
    assert drill_run(dr, world, run_argv(world, manifest, sr)) == 1
    res = result(world)
    assert len([p for p in res["problems"] if "not the status record" in p]) == 6
    assert all(s["result"] is None and s["app_version"] is None for s in res["steps"])
    assert res["verdict"] == "not ok"
    assert_the_end_ran(world)


def test_a_twin_record_that_never_reaches_the_spool_is_a_problem_that_names_the_spool(dr: Any, world: World, tmp_path: Path) -> None:
    """--via twin: the connector's stand-in never writes. Each step waits for the record in the spool, times out there
    (not later, at the updater's log) and the rest still run."""
    manifest, sr = write_manifest(dr, tmp_path, "pc", "amd64")
    world.twin, world.twin_lag = True, 10 ** 9
    assert drill_run(dr, world, run_argv(world, manifest, sr, "twin", timeout=4)) == 1
    res = result(world)
    assert [s["n"] for s in res["steps"]] == [1, 2, 3, 4, 5, 6] and all(s["timed_out"] and s["result"] is None for s in res["steps"])
    steps = [p for p in res["problems"] if p.startswith("step ")]
    assert len(steps) == 6 and all("did not reach the spool" in p for p in steps), steps
    assert not (world.spool / "desired.json").exists()
    assert_the_end_ran(world)


def test_the_unit_start_carries_the_runs_arguments(dr: Any, world: World, tmp_path: Path) -> None:
    manifest, sr = write_manifest(dr, tmp_path, "orin", "arm64", "ecr")
    reg = tmp_path / "registry.json"
    reg.write_text(json.dumps({"registry": REGISTRY}), encoding="utf-8")
    os.chmod(str(reg), 0o600)
    extra = ["--cpuset", "3,5", "--registry-file", str(reg), "--docker-config", str(tmp_path / "dcfg"), "--home", str(tmp_path)]
    assert drill_run(dr, world, run_argv(world, manifest, sr, extra=extra)) == 0
    argv = world.unit_start()
    pairs = {argv[i]: argv[i + 1] for i in range(5, len(argv) - 1) if argv[i].startswith("--")}
    assert argv[:5] == [world.ota_py, "-B", str(OTA_LITE), "unit", "start"]
    assert pairs["--manifest"] == str(manifest) and pairs["--host-role"] == "orin" and pairs["--arch"] == "arm64"
    assert pairs["--state"] == str(world.state) and pairs["--python"] == world.ota_py
    assert pairs["--cpuset"] == "3,5" and pairs["--cpus"] == "3,5" and pairs["--registry-file"] == str(reg)
    assert pairs["--spool-dir"] == str(world.spool) and pairs["--status-dir"] == str(world.status)
    assert pairs["--marker"] == str(world.marker) and pairs["--docker"] == "docker"
    assert pairs["--docker-config"] == str(tmp_path / "dcfg") and pairs["--home"] == str(tmp_path)
    # the record holds no registry host and no path outside it; the updater's log in it is the updater's own
    for f in world.record.iterdir():
        text = f.read_text(encoding="utf-8")
        assert REGISTRY not in text and "dkr.ecr" not in text, f.name
        assert str(tmp_path) not in text and "/tmp/" not in text, f.name


def test_the_log_and_state_are_read_through_sudo(dr: Any, world: World, tmp_path: Path) -> None:
    manifest, sr = write_manifest(dr, tmp_path, "pc", "amd64")
    (world.state).mkdir()
    assert drill_run(dr, world, run_argv(world, manifest, sr)) == 0
    cats = [c[1] for c in world.calls if c[0] == "run" and "cat" in c[1]]
    assert cats and all(c[:len(SUDO) + 2] == SUDO + ["cat", "--"] for c in cats)
    assert cats[0] == SUDO + ["cat", "--", "/dev/null"]          # the probe of --sudo, before anything starts
    assert world.named().index("cat null") < world.named().index("unit start")
    assert {Path(c[-1]).name for c in cats[1:]} == {"ota-lite.jsonl", "state.json"}


def test_run_never_starts_or_stops_the_stack(dr: Any, world: World, tmp_path: Path) -> None:
    manifest, sr = write_manifest(dr, tmp_path, "pc", "amd64")
    assert drill_run(dr, world, run_argv(world, manifest, sr)) == 0
    for c in world.calls:
        if c[0] == "run":
            assert not any("stack.py" in a for a in c[1]), c
            if c[1][0] == "docker":
                assert c[1][1] == "ps", c
    assert world.unexpected == []


# --- run: the refusals before anything starts ------------------------------------------------------------------------

def another_sender(dr: Any, net: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The drive of a standing sdv/vehicle: vcan0's counter moves while the drill listens."""
    counter = net / "vcan0" / "statistics" / "rx_packets"
    counter.parent.mkdir()
    counter.write_text("41\n", encoding="ascii")
    monkeypatch.setattr(dr, "LISTEN_S", 0.01)
    real = dr.time.sleep

    def sleep(seconds: float) -> None:                # one more a call: a thread an earlier test left may sleep before the drill reads
        counter.write_text("%d\n" % (int(counter.read_text(encoding="ascii") or 41) + 1), encoding="ascii")
        real(seconds)
    monkeypatch.setattr(dr.time, "sleep", sleep)


@pytest.mark.skipif(sys.platform != "linux", reason="vehicle.py is Linux's")
@pytest.mark.parametrize("counts, busy", [(("5", "6"), True), (("5", "5"), False), (("0", "1"), True), (("x", "6"), False), ((None, "6"), False),
                                          (("5", None), False), (("6", "5"), False)])
def test_the_drill_and_the_vehicle_find_another_sender_by_one_rule(dr: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                  counts: Tuple[Optional[str], Optional[str]], busy: bool) -> None:
    spec = importlib.util.spec_from_file_location("sdv_vehicle_for_the_drill", REPO / "sdv" / "vehicle" / "vehicle.py")
    assert spec is not None and spec.loader is not None
    vehicle: Any = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(vehicle)
    counter = tmp_path / "vcan0" / "statistics" / "rx_packets"
    counter.parent.mkdir(parents=True)

    def put(text: Optional[str]) -> None:
        counter.unlink() if counter.exists() else None
        if text is not None:
            counter.write_text(text + "\n", encoding="ascii")
    monkeypatch.setattr(dr, "NET_SYSFS", str(tmp_path))
    monkeypatch.setattr(vehicle, "NET", tmp_path)
    monkeypatch.setattr(dr.time, "sleep", lambda seconds: put(counts[1]))
    said = []
    for look in (dr.frames_seen, vehicle.frames_seen):
        put(counts[0])
        said.append(look(1.0))
    assert said == [busy, busy]


REFUSALS = ["no-stack-manifest", "stack-app-not-external", "stack-not-up", "stack-down", "databroker-not-running",
            "can-provider-not-running", "stack-other-host",
            "qemu", "ota-app", "unit-active", "marker", "record-exists", "state-not-empty", "spool-record", "no-vcan0", "vcan0-down", "vcan0-busy",
            "repo-commit", "manifest-not-a-drills", "no-sim-python", "sudo-cannot-run", "unit-activating", "marker-unlookable",
            "marker-relative", "no-ota-python", "state-is-a-file", "step-timeout-zero", "state-in-repo",
            "manifest-holds-the-unknown-id"]


@pytest.mark.parametrize("case", REFUSALS)
def test_run_refuses_before_anything_starts(dr: Any, world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                               capsys: pytest.CaptureFixture[str], case: str) -> None:
    manifest, sr = write_manifest(dr, tmp_path, "pc", "amd64")
    argv = run_argv(world, manifest, sr)
    if case == "no-stack-manifest":
        (sr / "manifest.json").unlink()
    elif case == "stack-app-not-external":
        m = json.loads((sr / "manifest.json").read_text(encoding="utf-8"))
        m["app"] = "stack"
        (sr / "manifest.json").write_text(json.dumps(m), encoding="utf-8")
    elif case == "stack-not-up":
        (sr / "up").rmdir()
    elif case == "stack-down":
        world.stack_up = False
    elif case == "databroker-not-running":
        world.stack_names.remove("sdv-stack-databroker")
    elif case == "can-provider-not-running":
        world.stack_names.remove("sdv-stack-can-provider")
    elif case == "stack-other-host":
        m = json.loads((sr / "manifest.json").read_text(encoding="utf-8"))
        m["host_role"] = "a1-metal"
        (sr / "manifest.json").write_text(json.dumps(m), encoding="utf-8")
    elif case == "qemu":
        (world.proc / "4242").mkdir()
        (world.proc / "4242" / "comm").write_text("qemu-system-aar\n", encoding="utf-8")
    elif case == "ota-app":
        world.ota_app = True
    elif case == "unit-active":
        world.unit = "active"
    elif case == "marker":
        world.marker.write_text("", encoding="utf-8")
    elif case == "record-exists":
        world.record.mkdir()
    elif case == "state-not-empty":
        world.state.mkdir()
        (world.state / "processed").write_text("sha256:" + "0" * 64, encoding="utf-8")
    elif case == "spool-record":
        (world.spool / "desired.json").write_bytes(b'{"image_id":null,"scenario":"20990101-sigsim-42"}')
    elif case == "no-vcan0":
        shutil.rmtree(world.net / "vcan0")
    elif case == "vcan0-down":
        (world.net / "vcan0" / "flags").write_text("0x80\n", encoding="ascii")
    elif case == "vcan0-busy":
        another_sender(dr, world.net, monkeypatch)
    elif case == "repo-commit":
        monkeypatch.setenv("REPO_COMMIT", "not-a-commit")
    elif case == "manifest-not-a-drills":
        m = json.loads(manifest.read_text(encoding="utf-8"))
        m["components"] = [c for c in m["components"] if c.get("app_version") != "1.2.0"]
        manifest.write_text(json.dumps(m), encoding="utf-8")
    elif case == "no-sim-python":
        os.unlink(world.sim_py)
    elif case == "sudo-cannot-run":
        world.sudo_ok = False                 # no NOPASSWD: every log read would fail and each step wait its whole timeout
    elif case == "unit-activating":
        world.unit = "activating"             # ACTIVE_STATES holds more than `active`
    elif case == "marker-unlookable":
        real_lstat = os.lstat

        def lstat(path: Any, *args: Any, **kwargs: Any) -> Any:
            if str(path) == str(world.marker):
                raise PermissionError(13, "Permission denied")        # the entry cannot be looked for: it counts as there
            return real_lstat(path, *args, **kwargs)
        monkeypatch.setattr(dr.os, "lstat", lstat)
    elif case == "marker-relative":
        monkeypatch.setenv("SDV_TWIN_CONTROL_MARKER", "twin-control")
    elif case == "no-ota-python":
        os.unlink(world.ota_py)
    elif case == "state-is-a-file":
        world.state.write_text("a file, not a directory", encoding="utf-8")
    elif case == "step-timeout-zero":
        argv = run_argv(world, manifest, sr, timeout=0)
    elif case == "state-in-repo":
        argv[argv.index("--state") + 1] = str(dr.REPO / "state-from-a-test")           # never made: the refusal comes first
    elif case == "manifest-holds-the-unknown-id":
        m = json.loads(manifest.read_text(encoding="utf-8"))
        m["components"][0]["image_id"] = dr.UNKNOWN_IMAGE_ID
        manifest.write_text(json.dumps(m), encoding="utf-8")
    before = world.record.exists()
    try:
        assert drill_run(dr, world, argv) == 2
    finally:
        if case == "state-in-repo" and (dr.REPO / "state-from-a-test").exists():
            shutil.rmtree(str(dr.REPO / "state-from-a-test"))
    names = world.named()
    assert "unit start" not in names and "popen" not in names and "teardown" not in names
    assert world.record.exists() == before
    if case == "record-exists":
        assert list(world.record.iterdir()) == []
    if case == "vcan0-busy":
        cap = capsys.readouterr()
        assert "something else already sends on vcan0" in cap.out + cap.err and "--without drive" in cap.out + cap.err
    if case == "spool-record":              # what an earlier run leaves: the refusal says how to clear it
        cap = capsys.readouterr()
        assert "an earlier run leaves its last one" in cap.out + cap.err and "remove desired.json" in cap.out + cap.err


@pytest.mark.parametrize("transport, cpuset, registry, rc", [
    ("ecr", "3,5", False, 2), ("ecr", None, True, 2), ("local-build", "3,5", False, 0), ("ecr", "3,5", True, 0)],
    ids=["ecr-without-registry-file", "orin-without-cpuset", "orin-local-build-needs-no-registry-file", "orin-ecr-with-both"])
def test_run_refuses_up_front_what_the_units_launcher_would_refuse(dr: Any, world: World, tmp_path: Path, transport: str,
                                                                   cpuset: Optional[str], registry: bool, rc: int) -> None:
    """ota_lite.py unit start refuses an ecr manifest without --registry-file and the orin without a CPU list; the drill
    refuses both before it makes the record directory, so a refused run leaves nothing that blocks the next."""
    manifest, sr = write_manifest(dr, tmp_path, "orin", "arm64", transport)
    reg = tmp_path / "registry.json"
    reg.write_text(json.dumps({"registry": REGISTRY}), encoding="utf-8")
    os.chmod(str(reg), 0o600)
    extra = (["--cpuset", cpuset] if cpuset else []) + (["--registry-file", str(reg)] if registry else [])
    assert drill_run(dr, world, run_argv(world, manifest, sr, extra=extra)) == rc
    names = world.named()
    if rc == 2:
        assert "unit start" not in names and "popen" not in names and "teardown" not in names
        assert not world.record.exists() and not world.state.exists()
    else:
        assert "unit start" in names and result(world)["verdict"] == "ok"


def test_a_qemu_is_found_by_its_comm_whole_or_cut(dr: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    proc = tmp_path / "proc"
    for pid, comm in (("1", "systemd"), ("77", "qemu-system-aar"), ("78", "python3"), ("79", "qemu-kvm"), ("self", "pytest")):
        (proc / pid).mkdir(parents=True)
        (proc / pid / "comm").write_text(comm + "\n", encoding="utf-8")
    monkeypatch.setattr(dr, "PROC", str(proc))
    assert dr.qemu_pids() == [77, 79]                      # the older launcher name, qemu-kvm, is a QEMU too
    (proc / "77" / "comm").write_text("qemu-system-aarch64\n", encoding="utf-8")
    assert dr.qemu_pids() == [77, 79]
    shutil.rmtree(str(proc / "77"))
    assert dr.qemu_pids() == [79]
    shutil.rmtree(str(proc / "79"))
    assert dr.qemu_pids() == []


# --- compare -----------------------------------------------------------------------------------------------------------

def host_result(tmp_path: Path, role: str, arch: str, change: Optional[Tuple[int, str, Any]] = None) -> Path:
    ids = {"amd64": ("sha256:" + "1" * 64, "sha256:" + "2" * 64), "arm64": ("sha256:" + "3" * 64, "sha256:" + "4" * 64)}[arch]
    steps = []
    for n, asks, ver, scn, res, refused, rb in TABLE:
        steps.append({"n": n, "asks": asks, "image_id": ids[0] if n == 1 else ids[1], "app_version": ver, "scenario": scn,
                      "result": res, "refused_step": refused, "rollback": rb, "waited_s": 1.5 * n, "timed_out": False})
    if change:
        steps[change[0] - 1][change[1]] = change[2]
    d = tmp_path / role
    d.mkdir()
    doc = {"format": 1, "host_role": role, "arch": arch, "transport": "tar", "via": "spool", "repo_commit": None,
           "manifest_sha256": "sha256:" + _sha(role.encode()), "steps": steps, "verdict": "ok", "problems": []}
    (d / "drill-result.json").write_text(json.dumps(doc, indent=1), encoding="utf-8")
    return d


def test_compare_is_equal_across_architectures(dr: Any, tmp_path: Path) -> None:
    pc, metal = host_result(tmp_path, "pc", "amd64"), host_result(tmp_path, "a1-metal", "arm64")
    out = tmp_path / "cmp"
    assert dr.main(["compare", "--host", "pc=%s" % pc, "--host", "a1-metal=%s" % metal, "--out", str(out)]) == 0
    doc = json.loads((out / "compare.json").read_text(encoding="utf-8"))
    assert doc["equal"] is True and doc["first_difference"] is None
    assert doc["key"] == ["asks", "app_version", "scenario", "result", "refused_step"]
    assert [h["role"] for h in doc["hosts"]] == ["pc", "a1-metal"]


@pytest.mark.parametrize("change, n", [((5, "refused_step", "5"), 5), ((3, "result", "applied"), 3), ((2, "app_version", "1.0.0"), 2),
                                       ((6, "scenario", SCENARIO), 6), ((4, "asks", "image v1"), 4)])
def test_compare_names_the_first_difference(dr: Any, tmp_path: Path, change: Tuple[int, str, Any], n: int) -> None:
    pc, metal = host_result(tmp_path, "pc", "amd64"), host_result(tmp_path, "a1-metal", "arm64", change)
    out = tmp_path / "cmp"
    assert dr.main(["compare", "--host", "pc=%s" % pc, "--host", "a1-metal=%s" % metal, "--out", str(out)]) == 1
    doc = json.loads((out / "compare.json").read_text(encoding="utf-8"))
    assert doc["equal"] is False and doc["first_difference"]["n"] == n


def test_compare_ignores_what_is_not_in_the_key(dr: Any, tmp_path: Path) -> None:
    pc = host_result(tmp_path, "pc", "amd64", (3, "waited_s", 99.0))
    metal = host_result(tmp_path, "a1-metal", "arm64", (3, "rollback", False))
    assert dr.main(["compare", "--host", "pc=%s" % pc, "--host", "a1-metal=%s" % metal, "--out", str(tmp_path / "c")]) == 0


def test_compare_with_a_missing_step_is_a_difference(dr: Any, tmp_path: Path) -> None:
    pc, metal = host_result(tmp_path, "pc", "amd64"), host_result(tmp_path, "a1-metal", "arm64")
    doc = json.loads((metal / "drill-result.json").read_text(encoding="utf-8"))
    doc["steps"] = doc["steps"][:4]
    (metal / "drill-result.json").write_text(json.dumps(doc), encoding="utf-8")
    out = tmp_path / "cmp"
    assert dr.main(["compare", "--host", "pc=%s" % pc, "--host", "a1-metal=%s" % metal, "--out", str(out)]) == 1
    assert json.loads((out / "compare.json").read_text(encoding="utf-8"))["first_difference"]["n"] == 5


@pytest.mark.parametrize("case, n", [("no-steps", 1), ("the-same-two-steps", 3), ("no-answer-anywhere", 1),
                                     ("both-unanswered-at-step-2", 2)])
def test_compare_is_never_equal_without_six_answered_steps(dr: Any, tmp_path: Path, case: str, n: int) -> None:
    """Two records that lack the same steps (both runs refused at unit start, or cut by a signal after the same steps),
    or whose same step got no answer on both, do not hold 2.2's six-step sequence: they are a difference at the first
    missing or unanswered step, exit 1, never `equal`."""
    pc, metal = host_result(tmp_path, "pc", "amd64"), host_result(tmp_path, "a1-metal", "arm64")
    for d in (pc, metal):
        doc = json.loads((d / "drill-result.json").read_text(encoding="utf-8"))
        if case == "no-steps":
            doc["steps"] = []
        elif case == "the-same-two-steps":
            doc["steps"] = doc["steps"][:2]
        else:
            for s in doc["steps"] if case == "no-answer-anywhere" else doc["steps"][1:2]:
                s.update(image_id=None, app_version=None, scenario=None, result=None, refused_step=None, rollback=False,
                         timed_out=True)
        doc["verdict"] = "not ok"
        (d / "drill-result.json").write_text(json.dumps(doc), encoding="utf-8")
    out = tmp_path / "cmp"
    assert dr.main(["compare", "--host", "pc=%s" % pc, "--host", "a1-metal=%s" % metal, "--out", str(out)]) == 1
    doc = json.loads((out / "compare.json").read_text(encoding="utf-8"))
    assert doc["equal"] is False and doc["first_difference"]["n"] == n
    why = doc["first_difference"]["why"]
    assert ("no step %d on pc, a1-metal" % n if case in ("no-steps", "the-same-two-steps")
            else "step %d has no answer on pc, a1-metal" % n) == why


@pytest.mark.parametrize("case", ["role-mismatch", "missing-result", "same-role-twice", "no-equals", "compare-exists", "unknown-role",
                                  "steps-out-of-order", "nine-steps", "a-step-not-an-object", "out-is-a-file", "format-2"])
def test_compare_refusals(dr: Any, tmp_path: Path, case: str) -> None:
    pc, metal = host_result(tmp_path, "pc", "amd64"), host_result(tmp_path, "a1-metal", "arm64")
    out = tmp_path / "cmp"
    hosts = ["pc=%s" % pc, "a1-metal=%s" % metal]
    if case == "role-mismatch":
        hosts[1] = "orin=%s" % metal
    elif case == "unknown-role":
        hosts[1] = "laptop=%s" % host_result(tmp_path, "laptop", "arm64")     # its own role's record: only HOST_ROLES refuses it
    elif case in ("steps-out-of-order", "nine-steps", "a-step-not-an-object"):
        doc = json.loads((metal / "drill-result.json").read_text(encoding="utf-8"))
        if case == "steps-out-of-order":
            doc["steps"][2], doc["steps"][3] = doc["steps"][3], doc["steps"][2]
        elif case == "nine-steps":              # steps 7 and 8 are the hazard check's; a ninth is no drill's
            doc["steps"] += [dict(doc["steps"][-1], n=n) for n in (7, 8, 9)]
        else:
            doc["steps"][2] = "step 3"
        (metal / "drill-result.json").write_text(json.dumps(doc), encoding="utf-8")
    elif case == "missing-result":
        (metal / "drill-result.json").unlink()
    elif case == "same-role-twice":
        # both records are a pc's, so only the duplicate role can refuse them
        doc = json.loads((metal / "drill-result.json").read_text(encoding="utf-8"))
        doc["host_role"] = "pc"
        (metal / "drill-result.json").write_text(json.dumps(doc), encoding="utf-8")
        hosts[1] = "pc=%s" % metal
    elif case == "format-2":
        doc = json.loads((metal / "drill-result.json").read_text(encoding="utf-8"))
        doc["format"] = 2
        (metal / "drill-result.json").write_text(json.dumps(doc), encoding="utf-8")
    elif case == "no-equals":
        hosts[1] = str(metal)
    elif case == "out-is-a-file":
        out.write_text("a file, not a directory", encoding="utf-8")
    elif case == "compare-exists":
        out.mkdir()
        (out / "compare.json").write_text("{}", encoding="utf-8")
    argv = ["compare"] + [x for h in hosts for x in ("--host", h)] + ["--out", str(out)]
    assert dr.main(argv) == 2
    if case != "compare-exists":
        assert not (out / "compare.json").exists()


# --- run --hazard-check: steps 7 and 8, and the gate record ---------------------------------------------

GATE_RECORD = "20990101T-ota-s1-gate"   # documentation values in the gate record's name form
GATE_RUN = "ota-s1-r1"
FEEDING = "INFO:mock_service:Feeding 'Vehicle.Body.Lights.Hazard.IsSignaling' with value %s"
HAZARD_ROWS = [(7, "image v1 (hazard check)", "1.0.0", None, "applied", None, False),
               (8, "image 2.0.0 (hazard check)", RELEASE, None, "applied", None, False)]
TODAYS_KEYS = ["format", "host_role", "arch", "transport", "via", "repo_commit", "manifest_sha256", "steps", "player", "end",
               "verdict", "problems"]


@pytest.fixture(scope="module")
def rel() -> Any:
    """sdv/ota/release.py, read where it is kept (never edited): the gate record's format."""
    return _import(OTA_DIR, "release")


@pytest.fixture(scope="module")
def signer() -> Any:
    """sdv/ota/sign_release.py, read where it is kept (never edited): the signer the gate record is for."""
    return _import(OTA_DIR, "sign_release")


def _ed25519_missing() -> str:
    """Why openssl cannot sign with Ed25519 and -rawin here, or '' when it can (the signing test reads it the same way)."""
    exe = shutil.which("openssl")
    if exe is None:
        return "openssl is not on PATH"
    ver = subprocess.run([exe, "version"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60).stdout
    m = re.match(rb"OpenSSL (\d+)\.", ver)
    if m is None or int(m.group(1)) < 3:
        return "this openssl is not OpenSSL 3.0 or later (Ed25519 with -rawin needs OpenSSL >= 3.0)"
    out = subprocess.run([exe, "list", "-public-key-algorithms"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
    if out.returncode != 0 or b"ED25519" not in out.stdout.upper():
        return "this openssl lacks Ed25519 (needs OpenSSL >= 3.0)"
    return ""


ED25519_MISSING = _ed25519_missing()
needs_openssl = pytest.mark.skipif(bool(ED25519_MISSING), reason="openssl Ed25519: " + (ED25519_MISSING or "present"))


def make_test_key(d: Path) -> Path:
    """A test key, made only in pytest's tmp dir (0600), as the signing tests make theirs."""
    d.mkdir(parents=True, exist_ok=True)
    key = d / "k.pem"
    done = subprocess.run(["openssl", "genpkey", "-algorithm", "ed25519", "-out", str(key)], capture_output=True, timeout=60)
    assert done.returncode == 0, done.stderr
    os.chmod(str(key), 0o600)
    return key


def hazard_world(w: World) -> None:
    """The world the hazard check expects: v1 writes no light, 2.0.0 switches it on and off, the player ends and starts
    again (so the replay plays through in full)."""
    w.lights = {RELEASE: [True, False]}
    w.requested = {RELEASE: [True, False]}
    w.player_exit_after = 3


def gate_argv(res: Path, out: Path, image_id: str, record: str = GATE_RECORD, run_id: str = GATE_RUN) -> List[str]:
    return ["gate", "--result", str(res), "--record", record, "--run-id", run_id, "--image-id", image_id, "--out", str(out)]


def release_id(imgs: Optional[Dict[str, Img]] = None) -> str:
    return (imgs or drill_set4())[RELEASE].config_digest


def hazard_run(dr: Any, w: World, tmp_path: Path, arch: str = "arm64") -> Tuple[int, Path]:
    manifest, sr = write_manifest4(dr, tmp_path, "a1-metal" if arch == "arm64" else "pc", arch)
    return drill_run(dr, w, run_argv(w, manifest, sr, extra=["--hazard-check"])), manifest


@pytest.mark.parametrize("arch", ["arm64", "amd64"])
def test_the_hazard_check_adds_steps_7_and_8_and_records_hazard_ok(dr: Any, world: World, tmp_path: Path, arch: str) -> None:
    hazard_world(world)
    rc, manifest = hazard_run(dr, world, tmp_path, arch)
    res = result(world)
    assert rc == 0, res["problems"]
    assert rows(res) == TABLE + HAZARD_ROWS
    assert res["verdict"] == "ok" and res["problems"] == []
    by_version = {c["app_version"]: c["image_id"] for c in json.loads(manifest.read_text(encoding="utf-8"))["components"]
                  if c["class"] == "app"}
    assert [s["image_id"] for s in res["steps"][6:]] == [by_version["1.0.0"], by_version[RELEASE]]
    h = res["hazard"]
    assert list(h) == ["v1", "v2", "verdict", "why"]
    assert (h["verdict"], h["why"]) == ("ok", [])
    assert (h["v1"]["n"], h["v1"]["image_id"], h["v1"]["lights"], h["v1"]["requested"]) == (7, by_version["1.0.0"], [], [False])
    assert (h["v2"]["n"], h["v2"]["image_id"], h["v2"]["lights"], h["v2"]["requested"]) == (8, by_version[RELEASE], [True, False],
                                                                                           [False, True, False])
    for key in ("v1", "v2"):
        assert h[key]["applied"] is True and h[key]["played_through"] is True and h[key]["logs_read"] is True
        assert h[key]["mock_offending"] == 0 and h[key]["app_log_other_image"] is False
    assert [json.loads((world.record / ("status-%d.json" % n)).read_bytes())["image_id"] for n in (7, 8)] == [
        by_version["1.0.0"], by_version[RELEASE]]
    assert_the_end_ran(world)
    assert world.unexpected == []


@pytest.mark.parametrize("reads, verdict", [(3, "ok"), (10 ** 6, "not ok")])
def test_step_8_is_held_on_until_the_held_light_goes_off(dr: Any, world: World, tmp_path: Path, reads: int, verdict: str) -> None:
    """The app holds its request until the car drives on, in the next play: the light goes off after the play the step waits for."""
    hazard_world(world)
    world.off_after = reads
    rc, _m = hazard_run(dr, world, tmp_path)
    h = result(world)["hazard"]
    assert (h["verdict"], rc) == (verdict, 0 if verdict == "ok" else 1), h["why"]
    assert h["v2"]["played_through"] and h["v2"]["lights"] == ([True, False] if verdict == "ok" else [True])


def test_the_hazard_check_runs_on_a_stack_staged_from_a_marked_recording(dr: Any, world: World, tmp_path: Path) -> None:
    """The gate's replay is the moderate stop, a sigsim recording whose manifest line carries the hazard-window marker
    (source.params.hazard_window "none"): `manifest --recording` takes its directory, the marker survives into the
    manifest's scenario from the stack's ownership.json, and the hazard check runs on that manifest."""
    hazard_world(world)
    sr = stack_run(tmp_path, "a1-metal")
    own = json.loads((sr / "ownership.json").read_text(encoding="utf-8"))
    own["source"]["params"]["hazard_window"] = "none"
    (sr / "ownership.json").write_text(json.dumps(own, indent=1), encoding="utf-8")
    rec = tmp_path / "recording"
    rec.mkdir()
    data = (sr / "in" / "sigsim.log").read_bytes()
    (rec / "sigsim.log").write_bytes(data)
    (rec / "manifest-line.json").write_text(json.dumps({"name": SCENARIO, "recording": {"sha256": _sha(data)},
                                                        "source": own["source"]}), encoding="utf-8")
    argv, manifest = manifest_argv(tmp_path, "a1-metal", "arm64", "local-build", sr, drill_set4())
    assert dr.main(argv + ["--recording", str(rec)]) == 0
    assert json.loads(manifest.read_text(encoding="utf-8"))["scenarios"][0]["source"]["params"]["hazard_window"] == "none"
    assert drill_run(dr, world, run_argv(world, manifest, sr, extra=["--hazard-check"])) == 0
    assert result(world)["hazard"]["verdict"] == "ok"


def test_without_the_hazard_check_the_run_is_as_before(dr: Any, world: World, tmp_path: Path) -> None:
    """No flag: the six steps alone, today's record keys and no read of a container's log, on a manifest that holds 2.0.0
    and with the mock and the app writing lights the check would read."""
    hazard_world(world)
    manifest, sr = write_manifest4(dr, tmp_path, "a1-metal", "arm64")
    assert drill_run(dr, world, run_argv(world, manifest, sr)) == 0
    res = result(world)
    assert list(res) == TODAYS_KEYS and rows(res) == TABLE
    assert not any(c[0] == "run" and c[1][:2] == ["docker", "logs"] for c in world.calls)
    assert world.unexpected == []


def test_earlier_steps_lights_do_not_count_toward_step_7(dr: Any, world: World, tmp_path: Path) -> None:
    """The light is read from the mock's lines since the step began: 1.1.0 switching it on and off at step 2 is not v1's."""
    hazard_world(world)
    world.lights["1.1.0"] = [True, False]
    rc, _m = hazard_run(dr, world, tmp_path)
    h = result(world)["hazard"]
    assert rc == 0 and h["verdict"] == "ok" and h["v1"]["lights"] == []
    assert sum(1 for line in world.mock_lines if line.endswith(FEEDING % "True")) == 2      # 1.1.0's and 2.0.0's


def test_a_v1_write_between_steps_7_and_8_counts_for_v1(dr: Any, world: World, tmp_path: Path) -> None:
    """A True the mock writes after step 7's logs were read and before step 8 began is still v1's: step 8's first read
    of the mock's log closes step 7's window, so the two windows join."""
    hazard_world(world)
    world.mock_late = {3: [FEEDING % "True", "ERROR:a.b:refused"]}            # the reads: step 7's mark, step 7's logs, step 8's mark
    rc, _m = hazard_run(dr, world, tmp_path)
    h = result(world)["hazard"]
    assert rc == 1 and h["verdict"] == "not ok"
    assert h["v1"]["lights"] == [True] and h["v2"]["lights"] == [True, False]
    assert "v1: the mock provider wrote the light True" in h["why"]
    assert h["v1"]["mock_offending"] == 1


def test_a_failed_first_read_of_the_mocks_log_at_step_8_leaves_its_logs_unread_and_no_run_problem(
        dr: Any, world: World, tmp_path: Path) -> None:
    """Step 8's first read of the mock's log (its mark) exits non-zero and no other read does: step 8 still runs and
    applies, its logs count as not read, and nothing of it enters the run's problems or verdict."""
    step_8_read_fails(dr, world, tmp_path, 3)       # the reads: step 7's mark, step 7's logs, step 8's mark


def test_a_failed_second_read_of_the_mocks_log_at_step_8_leaves_its_logs_unread_and_no_run_problem(
        dr: Any, world: World, tmp_path: Path) -> None:
    """Step 8's second read of the mock's log (its lines after the mark) alone exits non-zero: the same as the first."""
    step_8_read_fails(dr, world, tmp_path, 4)


def test_a_failed_read_of_the_apps_log_at_step_8_leaves_its_logs_unread_and_no_run_problem(
        dr: Any, world: World, tmp_path: Path) -> None:
    """The app's log alone is refused at step 8 (step 7 read it once): the same as the mock's."""
    step_8_read_fails(dr, world, tmp_path, 2, app=True)


def step_8_read_fails(dr: Any, world: World, tmp_path: Path, k: int, app: bool = False) -> None:
    hazard_world(world)
    if app:
        world.app_read_rc = {k: 1}
    else:
        world.mock_read_rc = {k: 1}
    rc, _m = hazard_run(dr, world, tmp_path)
    res = result(world)
    h = res["hazard"]
    assert rc == 1 and h["verdict"] == "not ok" and h["v2"]["applied"] is True and h["v2"]["logs_read"] is False
    assert "v2: the containers' logs could not be read" in h["why"], h["why"]
    assert not [p for p in res["problems"] if p.startswith("step 8")] and res["verdict"] == "ok", res["problems"]
    assert_the_end_ran(world)
    assert world.unexpected == []


def test_a_failed_start_under_the_hazard_check_says_the_hazard_steps_did_not_run(dr: Any, world: World, tmp_path: Path) -> None:
    hazard_world(world)
    manifest, sr = write_manifest4(dr, tmp_path, "a1-metal", "arm64")
    world.unit_start_rc = 1
    assert drill_run(dr, world, run_argv(world, manifest, sr, extra=["--hazard-check"])) == 2
    h = result(world)["hazard"]
    assert (h["v1"], h["v2"], h["verdict"]) == (None, None, "not ok")
    assert h["why"] == ["v1: the step did not run", "v2: the step did not run"]


def test_the_hold_waits_for_a_play_started_after_it_and_at_most_its_bound(dr: Any) -> None:
    """Run.hold on its own: the play in flight when it began ending with exit 0 does not end it; with no later play it
    gives up at hold_s (within one poll), and a later play that ends 0 ends it."""
    t = [0.0]
    procs: List[Any] = []

    class P:
        def __init__(self) -> None:
            self.rc: Optional[int] = None

        def poll(self) -> Optional[int]:
            return self.rc

    def popen(_cmd: Sequence[str]) -> P:
        procs.append(P())
        return procs[-1]

    def sleep(s: float) -> None:
        t[0] += s

    player = dr.Player(["play"], popen, lambda: t[0])
    player.start()
    held = types.SimpleNamespace(player=player, hold_s=10.0, clock=lambda: t[0], tick=player.tick, sleep=sleep)
    procs[0].rc = 0                                 # the play in flight ends whole at once
    t0 = t[0]
    assert dr.Run.hold(held) is False
    assert held.hold_s <= t[0] - t0 < held.hold_s + dr.POLL_S
    t0 = t[0]

    def sleep_then_end(s: float) -> None:
        t[0] += s
        if t[0] - t0 >= 3.0:
            procs[-1].rc = 0
    held.sleep = sleep_then_end
    assert dr.Run.hold(held) is True
    assert t[0] - t0 < held.hold_s


@pytest.mark.parametrize("case, why", [
    ("true-under-v1", "v1: the mock provider wrote the light True"),
    ("app-requests-under-v1", "v1: the app requested the hazard lights"),
    ("no-true-under-2.0.0", "v2: the mock provider did not write the light True then False"),
    ("true-without-false-under-2.0.0", "v2: the mock provider did not write the light True then False"),
    ("false-then-true-under-2.0.0", "v2: the mock provider did not write the light True then False"),
    ("app-never-requests-under-2.0.0", "v2: the app did not request the hazard lights and then release them"),
    ("mock-log-not-clean", "v2: the mock provider's log holds 1 line(s) that are not INFO records"),
    ("heartbeat-of-another-image", "v2: the app's log holds a heartbeat of another image"),
    ("logs-unreadable", "v1: the containers' logs could not be read"),
    ("never-plays-through", "v1: the replay did not play through in full within"),
    ("step-8-not-applied", "v2: the step did not apply its image"),
])
def test_the_hazard_verdict_is_not_ok_and_the_gate_writes_fail(dr: Any, world: World, tmp_path: Path,
                                                                monkeypatch: pytest.MonkeyPatch, case: str, why: str) -> None:
    hazard_world(world)
    if case == "true-under-v1":
        world.lights["1.0.0"] = [True, False]
    elif case == "app-requests-under-v1":
        world.requested["1.0.0"] = [True, False]
    elif case == "no-true-under-2.0.0":
        world.lights[RELEASE] = []
    elif case == "true-without-false-under-2.0.0":
        world.lights[RELEASE] = [True]
    elif case == "false-then-true-under-2.0.0":
        world.lights[RELEASE] = [False, True]
    elif case == "app-never-requests-under-2.0.0":
        world.requested[RELEASE] = []
    elif case == "mock-log-not-clean":
        world.mock_extra[RELEASE] = ["ERROR:mock_service:the write was refused"]
    elif case == "heartbeat-of-another-image":
        world.heartbeat_image = "sha256:" + "5e" * 32
    elif case == "logs-unreadable":
        world.logs_rc = 1
    elif case == "never-plays-through":
        world.player_exit_after = None
    elif case == "step-8-not-applied":
        world.ignore = (release_id(),)
    rc, _m = hazard_run(dr, world, tmp_path)
    res = result(world)
    assert rc == 1
    assert res["hazard"]["verdict"] == "not ok"
    assert any(w.startswith(why) for w in res["hazard"]["why"]), res["hazard"]["why"]
    if case == "heartbeat-of-another-image":
        assert any(w.startswith("v1: the app's log holds a heartbeat of another image") for w in res["hazard"]["why"])
    assert res["verdict"] == ("not ok" if case == "step-8-not-applied" else "ok")
    monkeypatch.setattr(dr, "PINS_FILE", tmp_path / "pins.json")
    out = tmp_path / "gate.json"
    assert dr.main(gate_argv(world.record, out, release_id())) == 1
    assert json.loads(out.read_text(encoding="utf-8"))["verdict"] == "FAIL"
    assert_the_end_ran(world)


@pytest.mark.parametrize("n, change, problem", [
    (7, "rolled-back", "step 7 (image v1 (hazard check)): result is 'rolled-back', the table's is 'applied'"),
    (8, "rolled-back", "step 8 (image 2.0.0 (hazard check)): result is 'rolled-back', the table's is 'applied'"),
    (8, "image-1.1.0", "step 8 (image 2.0.0 (hazard check)): app_version is '1.1.0', the table's is '2.0.0'"),
    (7, "image-1.1.0", "step 7 (image v1 (hazard check)): app_version is '1.1.0', the table's is '1.0.0'"),
])
def test_a_hazard_step_answered_off_its_row_is_a_problem_and_reads_no_logs_after(
        dr: Any, world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, n: int, change: str, problem: str) -> None:
    """Steps 7 and 8 are judged as the six are: an answer (not a timeout) with another result or another app's image goes
    into the run's problems and verdict, and a step that did not apply its own image holds no logs read after it."""
    hazard_world(world)
    acts = [0]
    original = FakeUpdater.act

    def act(self: Any, rec: Dict[str, Any]) -> None:
        acts[0] += 1
        original(self, rec)
        if acts[0] == n:                                   # the n-th record the updater acts on is step n's
            doc = json.loads((self.w.status / "status.json").read_text(encoding="utf-8"))
            image = doc["image_id"]
            if change == "image-1.1.0":
                image = next(i for i, e in self.entries.items() if e["class"] == "app" and e["app_version"] == "1.1.0")
            self.w.ota[0].write_status(self.w.status, image, doc["scenario"], "rolled-back" if change == "rolled-back" else doc["result"])

    monkeypatch.setattr(FakeUpdater, "act", act)
    rc, _m = hazard_run(dr, world, tmp_path)
    res = result(world)
    assert rc == 1 and res["verdict"] == "not ok"
    assert [p for p in res["problems"] if p.startswith("step %d " % n)] == [problem]
    h = res["hazard"]["v1" if n == 7 else "v2"]
    assert h["applied"] is False and h["logs_read"] is False and h["lights"] == [] and h["requested"] == []
    assert res["hazard"]["verdict"] == "not ok"


@pytest.mark.parametrize("case", ["no-release-in-the-manifest", "mock-provider-not-running", "staged-log-has-no-stamps"])
def test_the_hazard_check_refuses_before_anything_starts(dr: Any, world: World, tmp_path: Path, case: str) -> None:
    hazard_world(world)
    if case == "no-release-in-the-manifest":
        manifest, sr = write_manifest(dr, tmp_path, "a1-metal", "arm64")
    else:
        manifest, sr = write_manifest4(dr, tmp_path, "a1-metal", "arm64")
    if case == "mock-provider-not-running":
        world.stack_names.remove("sdv-stack-mock-provider")
    elif case == "staged-log-has-no-stamps":
        (sr / "in" / "sigsim.log").write_text("not a candump log\n", encoding="utf-8")
    assert drill_run(dr, world, run_argv(world, manifest, sr, extra=["--hazard-check"])) == 2
    names = world.named()
    assert "unit start" not in names and "popen" not in names and "teardown" not in names
    assert not world.record.exists()


def test_the_hold_is_bound_by_two_plays_of_the_staged_log(dr: Any, tmp_path: Path) -> None:
    sr = stack_run(tmp_path)
    assert dr.log_span_s(sr / "in" / "sigsim.log") == pytest.approx(0.04)
    assert dr.hold_bound_s(sr / "in" / "sigsim.log") == pytest.approx(2 * 0.04 + dr.PLAYER_RESTART_S + dr.HOLD_MARGIN_S)
    assert dr.HOLD_MARGIN_S == 30.0
    late = tmp_path / "late.log"
    late.write_text("(1000000000.000000) can0 123#00\n(1000000000.500000) can0 123#00\n", encoding="utf-8")
    assert dr.log_span_s(late) == pytest.approx(0.5)


def test_a_full_play_must_start_after_the_hold_began(dr: Any) -> None:
    """A play that was already running when the hold began does not count: only one started after it and ended 0."""
    t = [0.0]
    procs: List[Any] = []

    class P:
        def __init__(self) -> None:
            self.rc: Optional[int] = None

        def poll(self) -> Optional[int]:
            return self.rc

    def popen(_cmd: Sequence[str]) -> P:
        procs.append(P())
        return procs[-1]
    player = dr.Player(["play"], popen, lambda: t[0])
    player.start()
    s0 = player.starts
    procs[0].rc = 0
    t[0] += 2.0
    player.tick()                                   # the play in flight when the hold began ended: not a full play
    assert not player.played_since(s0)
    procs[1].rc = 0
    t[0] += 2.0
    player.tick()
    assert player.played_since(s0)
    procs[2].rc = 1
    t[0] += 2.0
    player.tick()
    assert not player.played_since(player.starts - 1)
    assert not player.played_since(2)


def test_the_mock_log_is_read_as_the_stack_reads_it(dr: Any) -> None:
    """The drill's 'Feeding' pattern is the one stack.py reads the light by, and its INFO and stamp patterns are
    replaycheck's."""
    stack_src = STACK_FILE.read_text(encoding="utf-8")
    assert 'r"%s"' % dr.FEEDING.pattern in stack_src
    rc_src = (REPO / "sdv" / "stack" / "replaycheck.py").read_text(encoding="utf-8")
    assert 'INFO_RECORD = re.compile(r"%s")' % dr.INFO_RECORD.pattern in rc_src
    text = ("2099-01-01T00:00:01.5Z " + FEEDING % "False" + "\n"
            "2099-01-01T00:00:01.50001Z " + FEEDING % "True" + "\n"         # later than 01.5, though it sorts before as text
            "2099-01-01T00:00:02Z " + FEEDING % "False" + "\n")
    mark = dr.mock_mark("2099-01-01T00:00:01.5Z " + FEEDING % "False" + "\n")
    assert dr.mock_writes_since(text, mark) == ([True, False], 0)
    assert dr.mock_writes_since(text + "no stamp\n", mark) == ([True, False], 1)
    assert dr.mock_writes_since(text, dr.mock_mark("")) == ([False, True, False], 0)
    # an empty line inside the text has no stamp and counts as replaycheck counts it; the text's last newline ends a line
    assert dr.mock_writes_since(text + "\n" + "2099-01-01T00:00:03Z " + FEEDING % "True" + "\n", mark) == ([True, False, True], 1)
    assert dr.mock_mark(text + "\n") == (("2099-01-01T00:00:02", 0), 1)
    # the stamp's fraction is read as a number (padded on the right) and the lines are ordered by it: a mark at .25, lines
    # as stdout then stderr give them (out of stamp order); .2 is before the mark, .3 and .75 are after it
    mixed = ("2099-01-01T00:00:01.75Z " + FEEDING % "False" + "\n"
             "2099-01-01T00:00:01.2Z " + FEEDING % "True" + "\n"
             "2099-01-01T00:00:01.3Z " + FEEDING % "True" + "\n")
    quarter = dr.mock_mark("2099-01-01T00:00:01.25Z " + FEEDING % "False" + "\n")
    assert dr.mock_writes_since(mixed, quarter) == ([True, False], 0)
    # a line with no stamp from before the mark is not counted again after it
    before = "2099-01-01T00:00:01Z " + FEEDING % "False" + "\nno stamp\n"
    assert dr.mock_writes_since(before + "2099-01-01T00:00:02Z " + FEEDING % "True" + "\n", dr.mock_mark(before)) == ([True], 0)


def test_the_apps_requests_are_its_decisions_and_heartbeats(dr: Any) -> None:
    img = "sha256:" + "6f" * 32
    lines = [{"event": "heartbeat", "record": {"image_id": img, "hazard_requested": False}},
             {"event": "decision", "hazard": True}, {"event": "decision", "hazard": False},     # between two heartbeats
             {"event": "heartbeat", "record": {"image_id": img, "hazard_requested": False}}]
    text = "".join(json.dumps(x) + "\n" for x in lines) + "a line that is not JSON\n"
    assert dr.app_requested(text, img) == ([False, True, False], False)
    assert dr.app_requested(text, "sha256:" + "70" * 32) == ([True, False], True)


# --- gate ------------------------------------------------------------------------------------------------------------

def gate_result(tmp_path: Path, image_id: str, change: Optional[str] = None) -> Path:
    """A drill-result.json as `run --hazard-check` writes it for a good run, changed as `change` says."""
    steps = [{"n": n, "asks": asks, "image_id": "sha256:" + "4" * 64, "app_version": ver, "scenario": scn, "result": res,
              "refused_step": refused, "rollback": rb, "waited_s": 1.0, "timed_out": False}
             for n, asks, ver, scn, res, refused, rb in TABLE + HAZARD_ROWS]
    steps[-1]["image_id"] = image_id
    doc: Dict[str, Any] = {"format": 1, "host_role": "a1-metal", "arch": "arm64", "transport": "tar", "via": "spool",
                           "repo_commit": None, "manifest_sha256": "sha256:" + "8" * 64, "steps": steps, "player": {}, "end": {},
                           "verdict": "ok", "problems": [], "hazard": {"v1": {}, "v2": {"image_id": image_id}, "verdict": "ok",
                                                                    "why": []}}
    if change == "drill-verdict-not-ok":
        doc.update(verdict="not ok", problems=["step 3 (image v3): result is 'applied', the table's is 'rolled-back'"])
    elif change == "hazard-not-ok":
        doc["hazard"]["verdict"] = "not ok"
    elif change == "no-hazard-check":
        del doc["hazard"]
        doc["steps"] = doc["steps"][:6]
    elif change == "step-8-not-applied":
        steps[-1].update(result="refused", refused_step="4")
    elif change == "step-8-another-image":
        steps[-1]["image_id"] = "sha256:" + "9" * 64
    elif change == "no-step-8":
        doc["steps"] = doc["steps"][:7]
    elif change == "step-8-twice":
        doc["steps"].append(dict(steps[-1]))
    elif change == "hazard-v2-another-image":
        doc["hazard"]["v2"]["image_id"] = "sha256:" + "9" * 64
    d = tmp_path / "record"
    d.mkdir()
    (d / "drill-result.json").write_text(json.dumps(doc, indent=1), encoding="utf-8")
    return d


def test_gate_writes_a_pass_record_in_its_format(dr: Any, rel: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    imgs = drill_set4()
    monkeypatch.setattr(dr, "PINS_FILE", write_pins(tmp_path / "pins.json", imgs))
    rec = gate_result(tmp_path, release_id(imgs))
    out = tmp_path / "gate.json"
    assert dr.main(gate_argv(rec / "drill-result.json", out, release_id(imgs))) == 0
    raw = out.read_bytes()
    doc = json.loads(raw)
    assert list(doc) == ["gate", "record", "run_id", "image_id", "verdict"]
    assert doc == {"gate": "sdv-ota-gate/1", "record": GATE_RECORD, "run_id": GATE_RUN, "image_id": release_id(imgs), "verdict": "PASS"}
    assert rel.gate_record_problems(doc) == [] and rel.load_gate(out) == doc
    assert raw.endswith(b"\n") and b"\r" not in raw
    out2 = tmp_path / "gate2.json"
    assert dr.main(gate_argv(rec, out2, release_id(imgs))) == 0          # the record directory names its drill-result.json
    assert out2.read_bytes() == raw


@pytest.mark.parametrize("change", ["drill-verdict-not-ok", "hazard-not-ok", "no-hazard-check", "step-8-not-applied",
                                    "step-8-another-image", "no-step-8", "step-8-twice", "hazard-v2-another-image",
                                    "image-id-not-the-pins-release", "pins-without-release"])
def test_gate_writes_fail_unless_everything_holds(dr: Any, rel: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                  change: str) -> None:
    imgs = drill_set4()
    pins = write_pins(tmp_path / "pins.json", imgs if change != "pins-without-release" else drill_set())
    monkeypatch.setattr(dr, "PINS_FILE", pins)
    image = release_id(imgs)
    if change == "image-id-not-the-pins-release":
        image = imgs["1.1.0"].config_digest            # step 8 applied it too: only the pins can tell it is not 2.0.0
    rec = gate_result(tmp_path, image, change)
    out = tmp_path / "gate.json"
    assert dr.main(gate_argv(rec, out, image)) == 1
    doc = json.loads(out.read_text(encoding="utf-8"))
    assert doc["verdict"] == "FAIL" and doc["image_id"] == image and rel.gate_record_problems(doc) == []


@pytest.mark.parametrize("case", ["out-exists", "out-dir-missing", "no-result", "not-a-drill-result", "image-id-not-a-digest",
                                  "record-name-outside-the-format", "run-id-outside-the-format", "pins-unreadable",
                                  "out-inside-the-repo", "release-not-importable", "release-schema-unreadable", "write-fails"])
def test_gate_refusals_write_nothing(dr: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str) -> None:
    imgs = drill_set4()
    monkeypatch.setattr(dr, "PINS_FILE", write_pins(tmp_path / "pins.json", imgs))
    rec = gate_result(tmp_path, release_id(imgs))
    out = tmp_path / "gate.json"
    argv = gate_argv(rec, out, release_id(imgs))
    if case == "out-exists":
        out.write_text("an earlier gate record", encoding="utf-8")
    elif case == "out-dir-missing":
        out = tmp_path / "missing" / "gate.json"
        argv = gate_argv(rec, out, release_id(imgs))
    elif case == "no-result":
        (rec / "drill-result.json").unlink()
    elif case == "not-a-drill-result":
        (rec / "drill-result.json").write_text(json.dumps({"format": 2, "steps": []}), encoding="utf-8")
    elif case == "image-id-not-a-digest":
        argv = gate_argv(rec, out, "2.0.0")
    elif case == "record-name-outside-the-format":
        argv = gate_argv(rec, out, release_id(imgs), record="a record name/with a slash")
    elif case == "run-id-outside-the-format":
        argv = gate_argv(rec, out, release_id(imgs), run_id="ota-s1 r1")             # a space: outside the name form
    elif case == "pins-unreadable":
        monkeypatch.setattr(dr, "PINS_FILE", tmp_path / "no-pins.json")
    elif case == "out-inside-the-repo":
        monkeypatch.setattr(dr, "REPO", tmp_path)                   # --out stands inside it, as gate.json in a work tree would
    elif case == "release-not-importable":                         # the upload lacks sdv/ota/release.py, or it does not parse
        def broken() -> Any:
            raise SyntaxError("invalid syntax")
        monkeypatch.setattr(dr, "release_module", broken)
    elif case == "release-schema-unreadable":                      # release.py is there, release.schema.json is not
        def no_schema(_record: Any) -> List[str]:
            raise FileNotFoundError(2, "No such file or directory")
        monkeypatch.setattr(dr, "release_module", lambda: types.SimpleNamespace(GATE_ID="sdv-ota-gate/1", PASS="PASS",
                                                                                gate_record_problems=no_schema))
    elif case == "write-fails":                                    # created new, then the write fails (a full disk)
        def full(fd: int, *_a: Any, **_k: Any) -> Any:
            os.close(fd)
            raise OSError(28, "No space left on device")
        monkeypatch.setattr(dr.os, "fdopen", full)
    assert dr.main(argv) == 2
    if case == "out-exists":
        assert out.read_text(encoding="utf-8") == "an earlier gate record"
    else:
        assert not out.exists()


def test_release_module_imports_without_writing_bytecode(dr: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """gate imports release.py (and through it ota_manifest.py) with bytecode writing off, so no __pycache__ lands in
    sdv/ota; the setting is restored after."""
    seen: List[bool] = []

    def spy(name: str) -> Any:
        seen.append(sys.dont_write_bytecode)
        return types.SimpleNamespace(name=name)
    monkeypatch.setattr(sys, "dont_write_bytecode", False)
    monkeypatch.setattr(dr.importlib, "import_module", spy)
    assert dr.release_module().name == "release"
    assert seen == [True] and sys.dont_write_bytecode is False


@needs_openssl
def test_a_hazard_ok_run_gives_a_pass_that_sign_release_accepts(dr: Any, world: World, signer: Any, tmp_path: Path,
                                                               monkeypatch: pytest.MonkeyPatch) -> None:
    """End to end on stand-ins: v1 silent and 2.0.0 True then False, the gate's PASS for 2.0.0's config digest, and the
    signer signing v2's release statement on it (the statement fixture with 2.0.0's image_id, the gate's record and
    run id, sequence 1; a key made here; the temp rule lifted as the signing tests lift it)."""
    hazard_world(world)
    rc, _m = hazard_run(dr, world, tmp_path)
    assert rc == 0
    monkeypatch.setattr(dr, "PINS_FILE", tmp_path / "pins.json")         # manifest_argv's pins of drill_set4
    gate = tmp_path / "gate.json"
    assert dr.main(gate_argv(world.record, gate, release_id())) == 0
    st = json.loads((HERE / "fixtures" / "ota" / "release" / "statement.json").read_text(encoding="utf-8"))
    st.update(image_id=release_id(), cloud_gate={"record": GATE_RECORD, "run_id": GATE_RUN}, sequence=1,
              allowed_scenarios=[SCENARIO])
    stp = tmp_path / "statement-in.json"
    stp.write_text(json.dumps(st), encoding="utf-8")
    key = make_test_key(tmp_path / "keys")
    monkeypatch.setattr(signer.release, "temp_roots", lambda: [])
    signed = tmp_path / "signed"
    signed.mkdir()
    now = datetime.datetime(2099, 1, 2, 12, 0, 0, tzinfo=datetime.timezone.utc)
    st_path, sig_path = signer.sign(stp, gate, key, tmp_path / "ledger.jsonl", signed, now=now)
    assert json.loads(st_path.read_bytes())["image_id"] == release_id() and sig_path.stat().st_size == 64
    gate.write_text(json.dumps(dict(json.loads(gate.read_text(encoding="utf-8")), verdict="FAIL")), encoding="utf-8")
    st["sequence"] = 2
    stp.write_text(json.dumps(st), encoding="utf-8")
    signed2 = tmp_path / "signed2"
    signed2.mkdir()
    with pytest.raises(signer.release.ReleaseRefused):
        signer.sign(stp, gate, key, tmp_path / "ledger.jsonl", signed2, now=now)       # a FAIL is never signed


def test_compare_compares_steps_1_to_6_only(dr: Any, tmp_path: Path) -> None:
    """A hazard-check run (eight steps) and a plain run (six) compare equal, and compare.json's sequence holds six steps."""
    pc, metal = host_result(tmp_path, "pc", "amd64"), host_result(tmp_path, "a1-metal", "arm64")
    doc = json.loads((metal / "drill-result.json").read_text(encoding="utf-8"))
    doc["steps"] += [dict(doc["steps"][0], n=7, asks="image v1 (hazard check)"),
                     dict(doc["steps"][0], n=8, asks="image 2.0.0 (hazard check)", app_version=RELEASE, result=None)]
    (metal / "drill-result.json").write_text(json.dumps(doc), encoding="utf-8")
    out = tmp_path / "cmp"
    assert dr.main(["compare", "--host", "a1-metal=%s" % metal, "--host", "pc=%s" % pc, "--out", str(out)]) == 0
    cmp = json.loads((out / "compare.json").read_text(encoding="utf-8"))
    assert cmp["equal"] is True and [s["asks"] for s in cmp["sequence"]] == [r[1] for r in TABLE]


# --- build_drill.py: its refusals -------------------------------------------------------------------------------------

@pytest.mark.parametrize("case", ["amd64-write-pins", "arm64-store-ids", "amd64-no-store-ids", "save-out-exists", "save-bad-commit"])
def test_build_drill_refusals(bd: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str) -> None:
    """A refusal is exit 2 before anything is asked of the image store."""
    store = FakeStore(tmp_path)
    argv = {"amd64-write-pins": ["build", "--arch", "amd64", "--store-ids", str(tmp_path / "ids.json"), "--write-pins"],
            "arm64-store-ids": ["build", "--arch", "arm64", "--store-ids", str(tmp_path / "ids.json")],
            "amd64-no-store-ids": ["build", "--arch", "amd64"],
            "save-out-exists": ["save", "--out", str(tmp_path / "sdv-drill.tar")],
            "save-bad-commit": ["save", "--out", str(tmp_path / "new.tar")]}[case]
    if case == "save-out-exists":
        monkeypatch.setenv("REPO_COMMIT", COMMIT)
        (tmp_path / "sdv-drill.tar").write_bytes(b"a tar already there")
    elif case == "save-bad-commit":
        monkeypatch.setenv("REPO_COMMIT", "abc")
    elif case == "amd64-no-store-ids":
        # outside the repo, so that `<cwd>/None` is no path inside it: the missing option is the only refusal left
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr(bd, "WORK_ROOT", tmp_path / "work")
    assert bd.main(argv, docker=store) == 2
    assert store.calls == []


# --- the images: v2's edit, v3's config, the proof -------------------------------------------------------------------

def test_v2s_edit_changes_exactly_the_two_constants(bd: Any, tmp_path: Path) -> None:
    src = HAZARD_FILE.read_text(encoding="utf-8")
    out = bd.edit_v2(src)
    diff = [d for d in difflib.ndiff(src.splitlines(), out.splitlines()) if d[:2] in ("- ", "+ ")]
    assert sorted(diff) == sorted(['- APP_VERSION = "1.0.0"', '+ APP_VERSION = "1.1.0"', "- DECEL_OFF_MPS2 = 3.0", "+ DECEL_OFF_MPS2 = 2.5"])
    assert "DECEL_OFF_MPS2 = 3.0 m/s^2." in out          # the docstring is not a constant
    f = tmp_path / "hazard_v2.py"
    f.write_text(out, encoding="utf-8")
    spec = importlib.util.spec_from_file_location("hazard_v2", str(f))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    saved = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    sys.modules["hazard_v2"] = mod                       # a dataclass looks its module up while it is made
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.dont_write_bytecode = saved
        del sys.modules["hazard_v2"]
    assert (mod.APP_VERSION, mod.DECEL_OFF_MPS2, mod.DECEL_ON_MPS2) == ("1.1.0", 2.5, 4.0)
    assert mod.decide(True, 2.6) is True and mod.decide(True, 2.4) is False     # the behaviour the change shows


def test_v2s_edit_counts_whole_lines_with_their_indentation(bd: Any) -> None:
    """An indented copy of an old line is not that line: it is neither counted nor edited, as hazard_v2 counts."""
    src = HAZARD_FILE.read_text(encoding="utf-8")
    block = '\nif True:\n    APP_VERSION = "1.0.0"\n    DECEL_OFF_MPS2 = 3.0\n'
    assert bd.edit_v2(src + block) == bd.edit_v2(src) + block


@pytest.mark.parametrize("case", ["version-missing", "decel-missing", "version-doubled", "decel-doubled", "applied-twice",
                                  "version-doubled-adjacent", "decel-doubled-adjacent", "version-also-the-first-line",
                                  "decel-also-the-last-line-without-its-end"])
def test_v2s_edit_refuses_a_source_whose_old_text_is_missing_or_doubled(bd: Any, case: str) -> None:
    """Each old line is counted line by line, as hazard_v2 counts its own: two adjacent copies count as two, and so do a
    copy on the first line and one on a last line with no line end (a count of the line between two line ends saw one)."""
    src = HAZARD_FILE.read_text(encoding="utf-8")
    if case == "version-missing":
        src = src.replace('\nAPP_VERSION = "1.0.0"\n', '\nAPP_VERSION = "1.0.1"\n')
    elif case == "decel-missing":
        src = src.replace("\nDECEL_OFF_MPS2 = 3.0\n", "\nDECEL_OFF_MPS2 = 3.5\n")
    elif case == "version-doubled":
        src = src + '\nAPP_VERSION = "1.0.0"\n'
    elif case == "decel-doubled":
        src = src + "\nDECEL_OFF_MPS2 = 3.0\n"
    elif case == "version-doubled-adjacent":
        src = src.replace('\nAPP_VERSION = "1.0.0"\n', '\nAPP_VERSION = "1.0.0"\nAPP_VERSION = "1.0.0"\n')
    elif case == "decel-doubled-adjacent":
        src = src.replace("\nDECEL_OFF_MPS2 = 3.0\n", "\nDECEL_OFF_MPS2 = 3.0\nDECEL_OFF_MPS2 = 3.0\n")
    elif case == "version-also-the-first-line":
        src = 'APP_VERSION = "1.0.0"\n' + src
    elif case == "decel-also-the-last-line-without-its-end":
        src = src + "DECEL_OFF_MPS2 = 3.0"
    else:
        src = bd.edit_v2(src)
    with pytest.raises(bd.BuildError):
        bd.edit_v2(src)


def test_v2s_edit_keeps_every_other_byte(bd: Any) -> None:
    """Line ends included: a CRLF source keeps its CRLF on the edited lines, and nothing but the two lines changes."""
    src = HAZARD_FILE.read_text(encoding="utf-8")
    crlf = src.replace("\n", "\r\n")
    assert bd.edit_v2(crlf) == bd.edit_v2(src).replace("\n", "\r\n")


def test_the_apps_source_holds_each_old_text_once(bd: Any) -> None:
    lines = HAZARD_FILE.read_text(encoding="utf-8").splitlines()
    assert [lines.count(old) for old, _new in bd.EDITS] == [1, 1]
    assert [old.strip() for old, _new in bd.EDITS] == ['APP_VERSION = "1.0.0"', "DECEL_OFF_MPS2 = 3.0"]


def test_v2s_staged_context_is_the_edited_copy_and_its_dockerfile(bd: Any, tmp_path: Path) -> None:
    ctx = tmp_path / "ctx"
    ctx.mkdir()
    rec = bd.stage_v2(ctx, "sdv-local/hard-brake-hazard:1.0.0-arm64")
    assert sorted(p.name for p in ctx.iterdir()) == ["Dockerfile", "hazard.py"]
    assert (ctx / "hazard.py").read_text(encoding="utf-8") == bd.edit_v2(HAZARD_FILE.read_text(encoding="utf-8"))
    lines = [ln for ln in (ctx / "Dockerfile").read_text(encoding="utf-8").splitlines() if ln.strip() and not ln.startswith("#")]
    assert lines == ["FROM sdv-local/hard-brake-hazard:1.0.0-arm64", 'LABEL org.opencontainers.image.version="1.1.0"',
                     "COPY hazard.py /app/hazard.py"]
    assert rec["hazard.py"] == "sha256:" + _sha((ctx / "hazard.py").read_bytes())
    assert HAZARD_FILE.read_text(encoding="utf-8").count('APP_VERSION = "1.0.0"') == 1      # the repo's copy is untouched
    with pytest.raises(bd.BuildError):
        bd.stage_v2(DRILL_DIR, "sdv-local/hard-brake-hazard:1.0.0-arm64")


class StageSpy:
    """hazard_v2 as build_drill.py loads it, with each stage() call's directory recorded before it is passed on."""

    def __init__(self, real: Any) -> None:
        self.real = real
        self.dirs: List[Path] = []

    def __getattr__(self, name: str) -> Any:
        return getattr(self.real, name)

    def stage(self, directory: Path, path: Path = HAZARD_FILE) -> Path:
        self.dirs.append(Path(directory))
        return self.real.stage(directory, path)


def spy_on_stage(bd: Any, monkeypatch: pytest.MonkeyPatch) -> StageSpy:
    spy = StageSpy(bd.hazard_v2())
    monkeypatch.setattr(bd, "hazard_v2", lambda: spy)
    return spy


def test_the_releases_staged_context_is_hazard_v2s_copy_and_its_dockerfile(bd: Any, hv2: Any, tmp_path: Path,
                                                                            monkeypatch: pytest.MonkeyPatch) -> None:
    """2.0.0's context: hazard_v2's own edited copy of the app's hazard.py, byte for byte (the builder holds no edit of
    its own), and release.Dockerfile.in with v1's tag after FROM and the label 2.0.0. stage() is called once, outside the
    repo; a staging directory inside the repo is refused before it is called."""
    seen = sys.modules.get("hazard_v2")             # test_sdv_hazard_v2.py's own import, when it ran first in this process
    assert bd.hazard_v2() is not seen and sys.modules.get("hazard_v2") is seen      # loaded under no name in sys.modules
    spy = spy_on_stage(bd, monkeypatch)
    ctx = tmp_path / "ctx"
    ctx.mkdir()
    rec = bd.stage_release(ctx, "sdv-local/hard-brake-hazard:1.0.0-arm64")
    assert sys.modules.get("hazard_v2") is seen
    assert sorted(p.name for p in ctx.iterdir()) == ["Dockerfile", "hazard.py"]
    v1 = HAZARD_FILE.read_bytes()
    assert (ctx / "hazard.py").read_bytes() == hv2.edited_source(v1.decode("utf-8")).encode("utf-8") != v1
    assert spy.dirs == [ctx] and REPO.resolve() not in ctx.resolve().parents
    lines = [ln for ln in (ctx / "Dockerfile").read_text(encoding="utf-8").splitlines() if ln.strip() and not ln.startswith("#")]
    assert lines == ["FROM sdv-local/hard-brake-hazard:1.0.0-arm64", 'LABEL org.opencontainers.image.version="2.0.0"',
                     "COPY hazard.py /app/hazard.py"]
    assert rec == {n: "sha256:" + _sha((ctx / n).read_bytes()) for n in ("hazard.py", "Dockerfile")}
    assert HAZARD_FILE.read_bytes() == v1                                             # the repo's copy is untouched
    with pytest.raises(bd.BuildError):
        bd.stage_release(DRILL_DIR, "sdv-local/hard-brake-hazard:1.0.0-arm64")
    with pytest.raises(bd.BuildError):
        bd.stage_release(tmp_path / "another", "not a reference")
    assert spy.dirs == [ctx]
    assert not (DRILL_DIR / "hazard.py").exists() and not (DRILL_DIR / "Dockerfile").exists()


def test_a_hazard_v2_of_another_version_is_refused_before_it_stages(bd: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    spy = spy_on_stage(bd, monkeypatch)
    spy.V2_VERSION = "2.0.1"                     # type: ignore[attr-defined]
    ctx = tmp_path / "ctx"
    ctx.mkdir()
    with pytest.raises(bd.BuildError, match="2.0.1"):
        bd.stage_release(ctx, "sdv-local/hard-brake-hazard:1.0.0-arm64")
    assert spy.dirs == [] and list(ctx.iterdir()) == []


@pytest.mark.parametrize("which", ["release", "v2"])
@pytest.mark.parametrize("base_lines", [0, 2])
def test_a_template_that_does_not_name_its_base_once_is_refused_before_anything_is_staged(
        bd: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, which: str, base_lines: int) -> None:
    """release.Dockerfile.in (and v2.Dockerfile.in) must name {base} exactly once: none or two is a BuildError, and
    nothing is staged (hazard_v2's stage() is never called for the release)."""
    spy = spy_on_stage(bd, monkeypatch)
    attr = "RELEASE_TEMPLATE" if which == "release" else "V2_TEMPLATE"
    text = getattr(bd, attr).read_text(encoding="utf-8")
    assert text.count("{base}") == 1
    t = tmp_path / ("%s.Dockerfile.in" % which)
    t.write_text(text.replace("FROM {base}", "FROM {base}\nFROM {base}") if base_lines == 2 else text.replace("{base}", "scratch"),
                 encoding="utf-8")
    monkeypatch.setattr(bd, attr, t)
    ctx = tmp_path / "ctx"
    ctx.mkdir()
    stage = bd.stage_release if which == "release" else bd.stage_v2
    name = "release.Dockerfile.in" if which == "release" else "v2.Dockerfile.in"
    with pytest.raises(bd.BuildError, match="%s does not name its base once" % re.escape(name)):
        stage(ctx, "sdv-local/hard-brake-hazard:1.0.0-arm64")
    assert spy.dirs == [] and list(ctx.iterdir()) == []


@pytest.mark.parametrize("case, reason", [
    ("decel-on-doubled", "2.0.0's edit"),
    ("version-2.0.1", "hazard_v2.py makes 2.0.1"),
    ("template-two-bases", "release.Dockerfile.in does not name its base once"),
    ("template-no-base", "release.Dockerfile.in does not name its base once"),
    ("template-missing", "release.Dockerfile.in cannot be read"),
])
@pytest.mark.parametrize("arch", ["arm64", "amd64"])
def test_build_refuses_a_release_its_docker_free_checks_catch_before_any_docker_call(
        bd: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], case: str, reason: str,
        arch: str) -> None:
    """What the release's own files decide (hazard_v2's version and edits on the app's hazard.py, release.Dockerfile.in's
    base) is refused before the first docker call: exit 2, no tag moved, no pins and no store IDs written."""
    store = FakeStore(tmp_path)
    v1 = drill_set()["1.0.0"]
    store.add(v1, "sdv-local/hard-brake-hazard:1.0.0-arm64")
    monkeypatch.setattr(bd, "IMAGES_FILE", images_json_with(tmp_path, v1))
    pins = tmp_path / "drill-images.json"
    monkeypatch.setattr(bd, "PINS_FILE", pins)
    monkeypatch.setattr(bd, "WORK_ROOT", tmp_path / "work")
    if case == "decel-on-doubled":
        src = HAZARD_FILE.read_text(encoding="utf-8").replace("\nDECEL_ON_MPS2 = 4.0\n", "\nDECEL_ON_MPS2 = 4.0\nDECEL_ON_MPS2 = 4.0\n")
        fake = tmp_path / "src" / "hazard.py"
        fake.parent.mkdir()
        fake.write_text(src, encoding="utf-8")
        monkeypatch.setattr(bd, "HAZARD", fake)
    elif case == "version-2.0.1":
        spy = spy_on_stage(bd, monkeypatch)
        spy.V2_VERSION = "2.0.1"                 # type: ignore[attr-defined]
    elif case.startswith("template"):
        t = tmp_path / "release.Dockerfile.in"
        text = bd.RELEASE_TEMPLATE.read_text(encoding="utf-8")
        if case == "template-two-bases":
            t.write_text(text.replace("FROM {base}", "FROM {base}\nFROM {base}"), encoding="utf-8")
        elif case == "template-no-base":
            t.write_text(text.replace("{base}", "scratch"), encoding="utf-8")
        monkeypatch.setattr(bd, "RELEASE_TEMPLATE", t)
    argv = ["build", "--arch", arch] + (["--write-pins"] if arch == "arm64" else ["--store-ids", str(tmp_path / "ids.json")])
    capsys.readouterr()
    rc = bd.main(argv, docker=store, scan=lambda *a: [])
    err = capsys.readouterr().err
    assert rc == 2, err
    assert reason in err
    assert store.calls == []
    assert not pins.exists() and not (tmp_path / "ids.json").exists() and not (tmp_path / "work").exists()


def test_the_release_and_v2_are_their_own_versions(bd: Any, dr: Any, hv2: Any) -> None:
    """2.0.0 is hazard_v2's version, the drill's three stay the three, and v2's template is the one it was."""
    assert dr.RELEASE == bd.RELEASE == hv2.V2_VERSION == RELEASE
    assert tuple(dr.VERSIONS) == VERSIONS and RELEASE not in dr.VERSIONS
    assert bd.TAG % (RELEASE + "-arm64") == "sdv-drill/hard-brake-hazard:2.0.0-arm64"
    v2 = (DRILL_DIR / "v2.Dockerfile.in").read_text(encoding="utf-8")
    assert [ln for ln in v2.splitlines() if not ln.startswith("#")] == [
        "FROM {base}", 'LABEL org.opencontainers.image.version="1.1.0"', "COPY hazard.py /app/hazard.py"]


@pytest.mark.parametrize("case", ["decel-on-missing", "decel-on-doubled", "version-missing", "version-doubled-adjacent"])
def test_the_releases_edit_refuses_a_source_whose_line_is_missing_or_doubled(bd: Any, tmp_path: Path,
                                                                            monkeypatch: pytest.MonkeyPatch, case: str) -> None:
    """hazard_v2's own refusal, as the build's: a BuildError, and nothing staged."""
    src = HAZARD_FILE.read_text(encoding="utf-8")
    if case == "decel-on-missing":
        src = src.replace("\nDECEL_ON_MPS2 = 4.0\n", "\nDECEL_ON_MPS2 = 4.5\n")
    elif case == "decel-on-doubled":
        src = src.replace("\nDECEL_ON_MPS2 = 4.0\n", "\nDECEL_ON_MPS2 = 4.0\nDECEL_ON_MPS2 = 4.0\n")
    elif case == "version-missing":
        src = src.replace('\nAPP_VERSION = "1.0.0"\n', '\nAPP_VERSION = "1.0.9"\n')
    else:
        src = src.replace('\nAPP_VERSION = "1.0.0"\n', '\nAPP_VERSION = "1.0.0"\nAPP_VERSION = "1.0.0"\n')
    assert src != HAZARD_FILE.read_text(encoding="utf-8")
    fake = tmp_path / "src" / "hazard.py"
    fake.parent.mkdir()
    fake.write_text(src, encoding="utf-8")
    monkeypatch.setattr(bd, "HAZARD", fake)
    ctx = tmp_path / "ctx"
    ctx.mkdir()
    with pytest.raises(bd.BuildError, match="2.0.0"):
        bd.stage_release(ctx, "sdv-local/hard-brake-hazard:1.0.0-arm64")
    assert list(ctx.iterdir()) == []


def _paths(a: Any, b: Any, at: str = "") -> List[str]:
    if isinstance(a, dict) and isinstance(b, dict):
        out = []
        for k in sorted(set(a) | set(b)):
            out += _paths(a.get(k), b.get(k), at + "." + k if at else k)
        return out
    return [] if a == b else [at]


def test_v3s_config_differs_from_v2s_in_the_entrypoint_alone(bd: Any) -> None:
    v2 = drill_set()["1.1.0"]
    v3 = bd.v3_config(v2.config)
    a, b = json.loads(v2.config), json.loads(v3)
    assert _paths(a, b) == ["config.Entrypoint"]
    assert b["config"]["Entrypoint"] == ["python", "-c", "raise SystemExit(3)"]
    assert bd.config_problems(a, b) == []


@pytest.mark.parametrize("case, reason", [("a-layer", "layers are not v2's"), ("a-label", "beyond the entrypoint"),
                                          ("same-entrypoint", "entrypoint is v2's"), ("history", "history is not v2's")],
                         ids=["a-layer", "a-label", "same-entrypoint", "history"])
def test_config_problems_refuse_anything_but_the_entrypoint(bd: Any, case: str, reason: str) -> None:
    a = json.loads(drill_set()["1.1.0"].config)
    b = json.loads(bd.v3_config(json.dumps(a).encode()))
    if case == "a-layer":
        b["rootfs"]["diff_ids"].append("sha256:" + "9" * 64)
    elif case == "a-label":
        b["config"]["Labels"]["org.opencontainers.image.version"] = "1.2.0"
    elif case == "same-entrypoint":
        b["config"]["Entrypoint"] = a["config"]["Entrypoint"]
    else:
        b["history"].append({"created_by": "another"})
    problems = bd.config_problems(a, b)
    assert any(reason in p for p in problems), problems


def test_v3s_image_has_v2s_layers_and_no_other(bd: Any, tmp_path: Path) -> None:
    v2 = drill_set()["1.1.0"]
    src = tmp_path / "v2.tar"
    save_tar(src, [v2])
    out = tmp_path / "v3.tar"
    made = bd.v3_layout(src, v2.id, out, "sdv-drill/hard-brake-hazard:1.2.0-arm64")
    with tarfile.open(str(out)) as tf:
        idx = json.loads(tf.extractfile("index.json").read())                       # type: ignore[union-attr]
        [desc] = idx["manifests"]
        man_raw = tf.extractfile("blobs/sha256/" + desc["digest"][7:]).read()        # type: ignore[union-attr]
        man = json.loads(man_raw)
        names = {m.name for m in tf.getmembers()}
    v2man = json.loads(v2.manifest)
    assert man["layers"] == v2man["layers"] and man["mediaType"] == v2man["mediaType"]
    assert desc["digest"] == "sha256:" + _sha(man_raw) == made["id"]
    assert man["config"]["digest"] == made["config_digest"] != v2.config_digest
    assert desc["annotations"]["io.containerd.image.name"] == "docker.io/sdv-drill/hard-brake-hazard:1.2.0-arm64"
    layer_names = {"blobs/sha256/" + d["digest"][7:] for d in v2man["layers"]}
    assert names == {"oci-layout", "index.json", "blobs", "blobs/sha256", "blobs/sha256/" + desc["digest"][7:],
                     "blobs/sha256/" + made["config_digest"][7:]} | layer_names


@pytest.mark.parametrize("case", ["one-layer-more", "no-layer-more", "base-changed"])
def test_v2_is_v1_plus_one_layer(bd: Any, case: str) -> None:
    s = drill_set()
    v1, v2 = json.loads(s["1.0.0"].config), json.loads(s["1.1.0"].config)
    if case == "one-layer-more":
        assert bd.layer_problems(v1, v2) == []
        return
    if case == "no-layer-more":
        v2["rootfs"]["diff_ids"] = list(v1["rootfs"]["diff_ids"])
    else:
        v2["rootfs"]["diff_ids"][0] = "sha256:" + "8" * 64
    assert bd.layer_problems(v1, v2)


def test_an_index_is_refused_where_an_image_is_proved(dr: Any) -> None:
    img = drill_set()["1.0.0"]
    idx = json.dumps({"schemaVersion": 2, "mediaType": OCI_INDEX, "manifests": [
        {"mediaType": OCI_MANIFEST, "digest": img.id, "size": len(img.manifest)}]}).encode()
    blobs = dict(img.blobs(), **{"sha256:" + _sha(idx): idx})
    man, cfg, cd = dr.image_of(blobs.get, img.id)
    assert cd == img.config_digest and cfg["architecture"] == "arm64"
    with pytest.raises(dr.DrillError, match="index"):
        dr.image_of(blobs.get, "sha256:" + _sha(idx))
    bare = json.dumps({"schemaVersion": 2, "manifests": []}).encode()        # an index with no mediaType
    with pytest.raises(dr.DrillError, match="index"):
        dr.image_of({"sha256:" + _sha(bare): bare}.get, "sha256:" + _sha(bare))
    with pytest.raises(dr.DrillError):
        dr.image_of({img.id: img.manifest + b" "}.get, img.id)              # a blob that is not its digest


# --- the pins ------------------------------------------------------------------------------------------------------------

def test_drill_images_pins_v1_as_images_json_does_and_v2_v3_on_their_bases() -> None:
    """The committed pins: the three, and 2.0.0 once it is pinned (committed as build --write-pins wrote it), on v1."""
    pins = json.loads((DRILL_DIR / "drill-images.json").read_text(encoding="utf-8"))
    pin = json.loads(IMAGES_FILE.read_text(encoding="utf-8"))["local"][APP]["arm64"]
    a = pins["arm64"]
    versions = list(VERSIONS) + ([RELEASE] if RELEASE in a else [])
    assert list(a) == versions
    assert {k: a["1.0.0"][k] for k in ("id", "config_digest", "tag")} == {k: pin[k] for k in ("id", "config_digest", "tag")}
    assert a["1.1.0"]["base"] == {"id": a["1.0.0"]["id"], "config_digest": a["1.0.0"]["config_digest"]}
    assert a["1.2.0"]["base"] == {"id": a["1.1.0"]["id"], "config_digest": a["1.1.0"]["config_digest"]}
    assert (a["1.1.0"]["tag"], a["1.2.0"]["tag"]) == ("sdv-drill/hard-brake-hazard:1.1.0-arm64", "sdv-drill/hard-brake-hazard:1.2.0-arm64")
    if RELEASE in a:
        assert a[RELEASE]["base"] == {"id": a["1.0.0"]["id"], "config_digest": a["1.0.0"]["config_digest"]}
        assert a[RELEASE]["tag"] == "sdv-drill/hard-brake-hazard:2.0.0-arm64"
    ids = [a[v][k] for v in versions for k in ("id", "config_digest")]
    assert len(set(ids)) == 2 * len(versions) and all(len(i) == 71 and i.startswith("sha256:") for i in ids)


# --- build_drill.py against a stand-in image store ------------------------------------------------------------------

class FakeStore:
    """Docker's image store as build_drill.py's seam sees it: inspect, save -o, build and buildx build of a staged
    context (one layer holding the edited hazard.py), and load of an OCI layout named by its annotation."""

    def __init__(self, tmp_path: Path) -> None:
        self.tmp = tmp_path
        self.images: Dict[str, Img] = {}
        self.tags: Dict[str, str] = {}
        self.calls: List[List[str]] = []
        self.index_type = OCI_MANIFEST         # how a save's index.json types each image it lists
        self.keep_base_label = False           # a build leaves the base's version label as it was (it does not set 1.1.0)
        self.load_under_another_id = False     # a load registers the image under a manifest of the store's own: another ID
        self.save_extra: Optional[Img] = None  # a save of one ID lists this image too
        self.platform_check = True             # buildx refuses a --platform that is not its base's architecture

    def add(self, img: Img, tag: Optional[str] = None) -> None:
        self.images[img.id] = img
        if tag:
            self.tags[tag] = img.id

    def resolve(self, ref: str) -> Optional[Img]:
        if ref in self.images:
            return self.images[ref]
        return self.images.get(self.tags.get(ref, ""))

    def run(self, args: Sequence[str], timeout: Optional[float] = None) -> Done:
        args = list(args)
        self.calls.append(args)
        if args[:2] == ["image", "inspect"] and args[2:4] == ["-f", "{{.Id}}"]:
            img = self.resolve(args[4])
            return Done(0, img.id + "\n", "") if img else Done(1, "", "Error: No such image")
        if args[:2] == ["save", "-o"]:
            imgs = [self.resolve(r) for r in args[3:]]
            if not all(imgs):
                return Done(1, "", "no such image")
            if self.save_extra is not None and len(imgs) == 1:
                imgs.append(self.save_extra)
            save_tar(Path(args[2]), [i for i in imgs if i is not None], index_type=self.index_type)
            return Done(0, "", "")
        if args[:2] == ["buildx", "build"] or args[:1] == ["build"]:
            ctx = Path(args[-1])
            tag = args[args.index("-t") + 1]
            dockerfile = Path(args[args.index("-f") + 1]).read_text(encoding="utf-8")
            base_ref = next(ln.split()[1] for ln in dockerfile.splitlines() if ln.startswith("FROM "))
            base = self.resolve(base_ref)
            if base is None:
                return Done(1, "", "base not found")
            cfg = json.loads(base.config)
            if args[0] == "buildx" and self.platform_check and args[args.index("--platform") + 1] != "linux/" + cfg["architecture"]:
                return Done(1, "", "platform")
            layer = b"layer holding /app/hazard.py: " + (ctx / "hazard.py").read_bytes()
            cfg["rootfs"]["diff_ids"].append("sha256:" + _sha(layer))
            if not self.keep_base_label:
                # the Dockerfile's own LABEL line sets the version label, as a build does
                label = next(ln for ln in dockerfile.splitlines() if ln.startswith("LABEL org.opencontainers.image.version="))
                cfg["config"]["Labels"]["org.opencontainers.image.version"] = label.split("=", 1)[1].strip('"')
            cfg["history"].append({"created": "2099-01-02T00:00:00Z", "created_by": "COPY hazard.py /app/hazard.py"})
            img = image_of(cfg, list(base.layers) + [layer])
            self.add(img, tag)
            return Done(0, img.id + "\n", "")
        if args[:2] == ["load", "-i"]:
            with tarfile.open(args[2]) as tf:
                idx = json.loads(tf.extractfile("index.json").read())                  # type: ignore[union-attr]
                blobs = {m.name: tf.extractfile(m).read() for m in tf.getmembers() if m.isreg()}  # type: ignore[union-attr]
            for d in idx["manifests"]:
                man_raw = blobs["blobs/sha256/" + d["digest"][7:]]
                man = json.loads(man_raw)
                cfg_raw = blobs["blobs/sha256/" + man["config"]["digest"][7:]]
                layers = tuple(blobs["blobs/sha256/" + lay["digest"][7:]] for lay in man["layers"])
                if self.load_under_another_id:
                    man_raw = json.dumps(dict(man, annotations={"made": "by the store, not by the layout"}), separators=(",", ":")).encode()
                    d = dict(d, digest="sha256:" + _sha(man_raw))
                img = Img(d["digest"], man_raw, cfg_raw, man["config"]["digest"], layers)
                name = d["annotations"]["io.containerd.image.name"]
                self.add(img, name[len("docker.io/"):] if name.startswith("docker.io/") else name)
            return Done(0, "Loaded image\n", "")
        return Done(1, "", "unsupported in the stand-in: %s" % args[:2])


def images_json_with(tmp_path: Path, v1_arm64: Img) -> Path:
    doc = json.loads(IMAGES_FILE.read_text(encoding="utf-8"))
    doc["local"][APP]["arm64"]["id"] = v1_arm64.id
    doc["local"][APP]["arm64"]["config_digest"] = v1_arm64.config_digest
    p = tmp_path / "images.json"
    p.write_text(json.dumps(doc), encoding="utf-8")
    return p


def test_build_arm64_builds_v2_v3_and_the_release_on_the_pinned_v1(bd: Any, hv2: Any, tmp_path: Path,
                                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    """v2 and v3 as before, then 2.0.0: built on v1's tag from hazard_v2's staged copy, proved from a save of its ID,
    scanned, label 2.0.0, v1 plus one layer that holds hazard_v2's copy byte for byte, pinned with base v1's pair. The
    pins file is the committed one's shape with the one entry added: its other keys and the three entries' keys are
    as they were."""
    store = FakeStore(tmp_path)
    v1 = drill_set()["1.0.0"]
    store.add(v1, "sdv-local/hard-brake-hazard:1.0.0-arm64")
    monkeypatch.setattr(bd, "IMAGES_FILE", images_json_with(tmp_path, v1))
    pins = tmp_path / "drill-images.json"
    monkeypatch.setattr(bd, "PINS_FILE", pins)
    monkeypatch.setattr(bd, "WORK_ROOT", tmp_path / "work")
    spy = spy_on_stage(bd, monkeypatch)
    scanned: List[Tuple[str, str]] = []

    def scan(path: str, image_id: str, config_digest: str) -> List[str]:
        scanned.append((image_id, config_digest))
        return []
    out = tmp_path / "build.json"
    assert bd.main(["build", "--arch", "arm64", "--write-pins", "--out", str(out)], docker=store, scan=scan) == 0
    written = json.loads(pins.read_text(encoding="utf-8"))
    doc = written["arm64"]
    assert list(doc) == list(VERSIONS) + [RELEASE]
    v2, v3, rel = store.resolve(doc["1.1.0"]["id"]), store.resolve(doc["1.2.0"]["id"]), store.resolve(doc[RELEASE]["id"])
    assert v2 is not None and v3 is not None and rel is not None
    assert (doc["1.0.0"]["id"], doc["1.0.0"]["config_digest"]) == (v1.id, v1.config_digest)
    assert doc["1.1.0"]["config_digest"] == v2.config_digest and doc["1.2.0"]["config_digest"] == v3.config_digest
    assert store.tags["sdv-drill/hard-brake-hazard:1.1.0-arm64"] == v2.id and store.tags["sdv-drill/hard-brake-hazard:1.2.0-arm64"] == v3.id
    assert _paths(json.loads(v2.config), json.loads(v3.config)) == ["config.Entrypoint"]
    assert bd.layer_problems(json.loads(v1.config), json.loads(v2.config)) == []
    # 2.0.0
    assert doc[RELEASE] == {"id": rel.id, "config_digest": rel.config_digest, "tag": "sdv-drill/hard-brake-hazard:2.0.0-arm64",
                            "base": {"id": v1.id, "config_digest": v1.config_digest}}
    assert store.tags["sdv-drill/hard-brake-hazard:2.0.0-arm64"] == rel.id
    rcfg = json.loads(rel.config)
    assert rcfg["config"]["Labels"]["org.opencontainers.image.version"] == RELEASE
    assert bd.layer_problems(json.loads(v1.config), rcfg) == [] and rel.layers[:-1] == v1.layers
    staged = hv2.edited_source(HAZARD_FILE.read_text(encoding="utf-8")).encode("utf-8")
    assert rel.layers[-1] == b"layer holding /app/hazard.py: " + staged                # hazard_v2's copy, byte for byte
    assert len(spy.dirs) == 1 and REPO.resolve() not in spy.dirs[0].resolve().parents
    assert sorted(scanned) == sorted([(i.id, i.config_digest) for i in (v1, v2, v3, rel)])
    builds = [c for c in store.calls if c[:2] == ["buildx", "build"]]
    assert [b[b.index("-t") + 1] for b in builds] == ["sdv-drill/hard-brake-hazard:1.1.0-arm64", "sdv-drill/hard-brake-hazard:2.0.0-arm64"]
    for b in builds:
        assert b[b.index("--platform") + 1] == "linux/arm64" and "--provenance=false" in b and "--sbom=false" in b and "--load" in b
        assert REPO.resolve() not in Path(b[-1]).resolve().parents
    # the release's save is asked for by its store ID, and only once the release is built
    assert ["save", "-o"] == next(c[:2] for c in store.calls if c[:1] == ["save"] and c[-1] == rel.id)
    verbs = {c[0] if c[0] != "image" else "image " + c[1] for c in store.calls}
    assert verbs <= {"image inspect", "save", "buildx", "load"}
    assert not (tmp_path / "work").exists() or not any((tmp_path / "work").iterdir())
    rec = json.loads(out.read_text(encoding="utf-8"))
    assert rec["pins"]["1.2.0"]["id"] == v3.id and rec["pins"][RELEASE]["id"] == rel.id and rec["scans"][RELEASE] == "clean"
    assert rec["release_edits"] == [list(e) for e in hv2.EDITS]
    # the pin is committed as written: beside the one new entry, it is the committed file's shape and text
    committed = json.loads((DRILL_DIR / "drill-images.json").read_text(encoding="utf-8"))
    assert list(written) == list(committed)
    assert {k: written[k] for k in written if k != "arm64"} == {k: committed[k] for k in committed if k != "arm64"}
    assert {v: sorted(doc[v]) for v in VERSIONS} == {v: sorted(committed["arm64"][v]) for v in VERSIONS}


@pytest.mark.parametrize("case, reason", [
    ("release-label-left-at-1.1.0", "2.0.0's version label is not 2.0.0"),
    ("release-scan-flags-a-word", "the scan of"),
    ("release-not-v1-plus-one-layer", "2.0.0 is not v1 plus one layer"),
    ("release-build-fails", "2.0.0's build"),
])
def test_build_refuses_a_release_its_checks_catch(bd: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                  capsys: pytest.CaptureFixture[str], case: str, reason: str) -> None:
    """Each refusal is the release's own check, after v2 and v3 passed theirs: exit 1, no pins written."""
    store = FakeStore(tmp_path)
    v1 = drill_set()["1.0.0"]
    store.add(v1, "sdv-local/hard-brake-hazard:1.0.0-arm64")
    pins = tmp_path / "drill-images.json"
    monkeypatch.setattr(bd, "IMAGES_FILE", images_json_with(tmp_path, v1))
    monkeypatch.setattr(bd, "PINS_FILE", pins)
    monkeypatch.setattr(bd, "WORK_ROOT", tmp_path / "work")
    flagged: List[str] = []

    def scan(path: str, image_id: str, config_digest: str) -> List[str]:
        if case == "release-scan-flags-a-word" and image_id == store.tags.get("sdv-drill/hard-brake-hazard:2.0.0-arm64"):
            flagged.append(image_id)
            return ["1 unguarded word(s)"]
        return []
    if case == "release-label-left-at-1.1.0":
        t = tmp_path / "release.Dockerfile.in"
        t.write_text(bd.RELEASE_TEMPLATE.read_text(encoding="utf-8").replace('version="2.0.0"', 'version="1.1.0"'), encoding="utf-8")
        monkeypatch.setattr(bd, "RELEASE_TEMPLATE", t)
    elif case == "release-not-v1-plus-one-layer":
        t = tmp_path / "release.Dockerfile.in"
        t.write_text(bd.RELEASE_TEMPLATE.read_text(encoding="utf-8").replace("{base}", "{base}-v2-instead"), encoding="utf-8")
        monkeypatch.setattr(bd, "RELEASE_TEMPLATE", t)
        store.tags["sdv-local/hard-brake-hazard:1.0.0-arm64-v2-instead"] = ""      # resolved once v2 is built (below)
        real_run = store.run

        def run(args: Sequence[str], timeout: Optional[float] = None) -> Done:
            store.tags["sdv-local/hard-brake-hazard:1.0.0-arm64-v2-instead"] = store.tags.get("sdv-drill/hard-brake-hazard:1.1.0-arm64", "")
            return real_run(args, timeout)
        monkeypatch.setattr(store, "run", run)
    elif case == "release-build-fails":
        real = store.run

        def failing(args: Sequence[str], timeout: Optional[float] = None) -> Done:
            if "sdv-drill/hard-brake-hazard:2.0.0-arm64" in args and args[:1] == ["buildx"]:
                return Done(1, "", "a build that failed")
            return real(args, timeout)
        monkeypatch.setattr(store, "run", failing)
    capsys.readouterr()
    rc = bd.main(["build", "--arch", "arm64", "--write-pins"], docker=store, scan=scan)
    err = capsys.readouterr().err
    assert rc == 1, err
    assert not pins.exists()
    assert reason in err
    assert store.tags.get("sdv-drill/hard-brake-hazard:1.2.0-arm64")              # v2 and v3 were made before the release
    if case == "release-scan-flags-a-word":
        assert flagged


def test_build_refuses_a_v1_tag_that_is_not_the_pin(bd: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The tag names another manifest of the same config: only the store ID tells it from the pin."""
    store = FakeStore(tmp_path)
    s = drill_set()
    man = json.loads(s["1.0.0"].manifest)
    man["annotations"] = {"org.opencontainers.image.title": "another manifest of the same config"}
    raw = json.dumps(man, separators=(",", ":")).encode()
    other = Img("sha256:" + _sha(raw), raw, s["1.0.0"].config, s["1.0.0"].config_digest, s["1.0.0"].layers)
    store.add(other, "sdv-local/hard-brake-hazard:1.0.0-arm64")
    monkeypatch.setattr(bd, "IMAGES_FILE", images_json_with(tmp_path, s["1.0.0"]))
    monkeypatch.setattr(bd, "PINS_FILE", tmp_path / "drill-images.json")
    monkeypatch.setattr(bd, "WORK_ROOT", tmp_path / "work")
    assert bd.main(["build", "--arch", "arm64", "--write-pins"], docker=store, scan=lambda *a: []) == 1
    assert not (tmp_path / "drill-images.json").exists()
    assert not [c for c in store.calls if c[:1] in (["buildx"], ["load"])]


def test_build_refuses_a_store_save_that_lists_an_index(bd: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = FakeStore(tmp_path)
    v1 = drill_set()["1.0.0"]
    store.add(v1, "sdv-local/hard-brake-hazard:1.0.0-arm64")
    store.index_type = OCI_INDEX
    monkeypatch.setattr(bd, "IMAGES_FILE", images_json_with(tmp_path, v1))
    monkeypatch.setattr(bd, "PINS_FILE", tmp_path / "drill-images.json")
    monkeypatch.setattr(bd, "WORK_ROOT", tmp_path / "work")
    assert bd.main(["build", "--arch", "arm64", "--write-pins"], docker=store, scan=lambda *a: []) == 1
    assert not (tmp_path / "drill-images.json").exists()
    assert not [c for c in store.calls if c[:1] in (["buildx"], ["load"])]


def test_build_refuses_a_scan_that_flags_a_word(bd: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = FakeStore(tmp_path)
    v1 = drill_set()["1.0.0"]
    store.add(v1, "sdv-local/hard-brake-hazard:1.0.0-arm64")
    monkeypatch.setattr(bd, "IMAGES_FILE", images_json_with(tmp_path, v1))
    monkeypatch.setattr(bd, "PINS_FILE", tmp_path / "drill-images.json")
    monkeypatch.setattr(bd, "WORK_ROOT", tmp_path / "work")
    assert bd.main(["build", "--arch", "arm64", "--write-pins"], docker=store, scan=lambda *a: ["1 unguarded word(s)"]) == 1
    assert not (tmp_path / "drill-images.json").exists()


def scan_summary(objects: int) -> Dict[str, Any]:
    """What a64scan.scan_saved_image reports, as a64_scan reads it, for a clean image of `objects` objects."""
    return {"summary": {"objects": objects, "exec_words": 1000, "lse": 0, "guarded": 0, "unguarded": 0, "ldapr": 0, "lor": 0,
                        "code_read_as_none": [], "errors": []}}


@pytest.mark.parametrize("case, reason", [
    ("v2-without-its-version-label", "version label is not 1.1.0"),
    ("v3-loaded-under-another-id", "not the v3 written here"),
    ("a-save-listing-two-images", "lists other images"),
    ("v1-of-another-architecture", "not linux/arm64"),
    ("scan-below-the-floor", "below the floor"),
    ("scan-at-the-floor", ""),
])
def test_build_refuses_what_its_post_build_checks_catch(bd: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                         capsys: pytest.CaptureFixture[str], case: str, reason: str) -> None:
    """Each refusal is the check named, not another: the stand-in store lets every other check pass. The build ends 1
    with no pins written (and, for the floor, 0 with them at the floor itself)."""
    store = FakeStore(tmp_path)
    v1 = drill_set("amd64" if case == "v1-of-another-architecture" else "arm64")["1.0.0"]
    store.add(v1, "sdv-local/hard-brake-hazard:1.0.0-arm64")
    pins = tmp_path / "drill-images.json"
    monkeypatch.setattr(bd, "IMAGES_FILE", images_json_with(tmp_path, v1))
    monkeypatch.setattr(bd, "PINS_FILE", pins)
    monkeypatch.setattr(bd, "WORK_ROOT", tmp_path / "work")
    def clean_scan(path: str, image_id: str, config_digest: str) -> List[str]:
        return []
    scan: Optional[Callable[[str, str, str], List[str]]] = clean_scan
    if case == "v2-without-its-version-label":
        store.keep_base_label = True
    elif case == "v3-loaded-under-another-id":
        store.load_under_another_id = True
    elif case == "a-save-listing-two-images":
        store.save_extra = synth("arm64", [b"another image"], "9.9.9")
        store.add(store.save_extra)
    elif case == "v1-of-another-architecture":
        store.platform_check = False            # buildx would refuse the platform: the proof of v1 must refuse it first
    else:
        scan = None                             # a64_scan itself, over a scanner that reports this many objects
        n = bd.SCAN_FLOOR_OBJECTS - (1 if case == "scan-below-the-floor" else 0)
        monkeypatch.setattr(bd.a64scan, "scan_saved_image", lambda path, image_id, config_digest=None: scan_summary(n))
    capsys.readouterr()
    rc = bd.main(["build", "--arch", "arm64", "--write-pins"], docker=store, scan=scan)
    err = capsys.readouterr().err
    assert rc == (0 if case == "scan-at-the-floor" else 1), err
    assert pins.exists() == (case == "scan-at-the-floor")
    assert reason in err
    if case == "v1-of-another-architecture":
        assert not [c for c in store.calls if c[:1] in (["buildx"], ["load"])]


def test_build_amd64_writes_the_store_ids_outside_the_repo(bd: Any, dr: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = FakeStore(tmp_path)
    s = drill_set("amd64")
    bridge = synth("amd64", [b"bridge layer"], "0.1.0")
    store.add(s["1.0.0"], "sdv-local/hard-brake-hazard:1.0.0")
    store.add(bridge, "sdv-local/vss-claim-bridge:0.1.0")
    monkeypatch.setattr(bd, "WORK_ROOT", tmp_path / "work")
    monkeypatch.delenv("SDV_BRIDGE_IMAGE", raising=False)
    out = tmp_path / "store-ids-amd64.json"
    assert bd.main(["build", "--arch", "amd64", "--store-ids", str(out)], docker=store, scan=lambda *a: ["never asked"]) == 0
    doc = json.loads(out.read_text(encoding="utf-8"))
    assert doc["arch"] == "amd64" and list(doc["images"]) == list(VERSIONS) + [RELEASE]
    assert doc["images"]["1.0.0"] == {"store_id": s["1.0.0"].id, "config_digest": s["1.0.0"].config_digest}
    assert doc["bridge"] == {"store_id": bridge.id, "config_digest": bridge.config_digest}
    v2, v3 = store.resolve(doc["images"]["1.1.0"]["store_id"]), store.resolve(doc["images"]["1.2.0"]["store_id"])
    assert v2 is not None and v3 is not None and _paths(json.loads(v2.config), json.loads(v3.config)) == ["config.Entrypoint"]
    rel = store.resolve(doc["images"][RELEASE]["store_id"])
    assert rel is not None and rel.config_digest == doc["images"][RELEASE]["config_digest"]
    assert store.tags["sdv-drill/hard-brake-hazard:2.0.0"] == rel.id and rel.layers[:-1] == s["1.0.0"].layers
    assert json.loads(rel.config)["config"]["Labels"]["org.opencontainers.image.version"] == RELEASE
    builds = [c for c in store.calls if c[:1] == ["build"]]
    assert [b[:4] for b in builds] == [["build", "-q", "--provenance=false", "--sbom=false"]] * 2
    assert [b[b.index("-t") + 1] for b in builds] == ["sdv-drill/hard-brake-hazard:1.1.0", "sdv-drill/hard-brake-hazard:2.0.0"]
    assert list(dr.read_store_ids(out)[0]) == list(VERSIONS) + [RELEASE]
    assert list(dr.read_store_ids(STORE_IDS)[0]) == list(VERSIONS)                     # an earlier file of three is still read
    assert bd.main(["build", "--arch", "amd64", "--store-ids", str(DRILL_DIR / "store-ids.json")], docker=store) == 2
    assert not (DRILL_DIR / "store-ids.json").exists()


def test_save_writes_the_three_arm64_pins_and_its_sum_file(bd: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = FakeStore(tmp_path)
    s = drill_set()
    for img in s.values():
        store.add(img)
    pins = write_pins(tmp_path / "drill-images.json", s)
    monkeypatch.setattr(bd, "PINS_FILE", pins)
    tar = tmp_path / "out" / "sdv-drill.tar"
    tar.parent.mkdir()
    monkeypatch.delenv("REPO_COMMIT", raising=False)
    assert bd.main(["save", "--out", str(tar)], docker=store) == 2 and not tar.exists()
    monkeypatch.setenv("REPO_COMMIT", COMMIT)
    assert bd.main(["save", "--out", str(tar)], docker=store) == 0
    assert store.calls[-1] == ["save", "-o", str(tar)] + [s[v].id for v in VERSIONS]
    sums = (tar.parent / "sdv-drill.tar.sha256").read_text(encoding="utf-8")
    assert sums == "%s  sdv-drill.tar\ncommit %s\n" % (_sha(tar.read_bytes()), COMMIT)
    with tarfile.open(str(tar)) as tf:
        idx = json.loads(tf.extractfile("index.json").read())          # type: ignore[union-attr]
    assert sorted(d["digest"] for d in idx["manifests"]) == sorted(i.id for i in s.values())


def test_save_writes_the_four_ids_when_2_0_0_is_pinned(bd: Any, dr: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """With 2.0.0 among the pins the save is of the four IDs, the three first in their order, checked by check_save
    against the four, and its sum file is in the same two-line form."""
    store = FakeStore(tmp_path)
    s = drill_set4()
    for img in s.values():
        store.add(img)
    pins = write_pins(tmp_path / "drill-images.json", s)
    monkeypatch.setattr(bd, "PINS_FILE", pins)
    monkeypatch.setenv("REPO_COMMIT", COMMIT)
    tar = tmp_path / "out" / "sdv-drill.tar"
    tar.parent.mkdir()
    assert bd.main(["save", "--out", str(tar)], docker=store) == 0
    assert store.calls[-1] == ["save", "-o", str(tar)] + [s[v].id for v in list(VERSIONS) + [RELEASE]]
    digest = (tar.parent / "sdv-drill.tar.sha256").read_text(encoding="utf-8")
    assert digest == "%s  sdv-drill.tar\ncommit %s\n" % (_sha(tar.read_bytes()), COMMIT)
    with dr.OciTar(tar) as t:
        assert sorted(dr.check_save(t, dr.read_pins(pins), "arm64")) == sorted(list(VERSIONS) + [RELEASE])


def test_save_refuses_a_save_that_lacks_the_pinned_release(bd: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A store whose save leaves 2.0.0 out (the pins hold four): refused, and no tar or sum file is left."""
    store = FakeStore(tmp_path)
    s = drill_set4()
    for img in s.values():
        store.add(img)
    real = store.run

    def drop_release(args: Sequence[str], timeout: Optional[float] = None) -> Done:
        return real([a for a in args if a != s[RELEASE].id], timeout)
    monkeypatch.setattr(store, "run", drop_release)
    monkeypatch.setattr(bd, "PINS_FILE", write_pins(tmp_path / "drill-images.json", s))
    monkeypatch.setenv("REPO_COMMIT", COMMIT)
    tar = tmp_path / "sdv-drill.tar"
    assert bd.main(["save", "--out", str(tar)], docker=store) == 1
    assert not tar.exists() and not (tmp_path / "sdv-drill.tar.sha256").exists()


def test_save_refuses_a_tar_that_is_not_the_pins(bd: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = FakeStore(tmp_path)
    s = drill_set()
    for img in s.values():
        store.add(img)
    pins = write_pins(tmp_path / "drill-images.json", s)
    doc = json.loads(pins.read_text(encoding="utf-8"))
    doc["arm64"]["1.2.0"]["config_digest"] = "sha256:" + "7" * 64
    pins.write_text(json.dumps(doc), encoding="utf-8")
    monkeypatch.setattr(bd, "PINS_FILE", pins)
    monkeypatch.setenv("REPO_COMMIT", COMMIT)
    tar = tmp_path / "sdv-drill.tar"
    assert bd.main(["save", "--out", str(tar)], docker=store) == 1
    assert not (tmp_path / "sdv-drill.tar.sha256").exists()
    assert not tar.exists()                                  # the save that is not the pins is not left behind


def test_the_package_files_are_lf_only() -> None:
    files = [p for p in sorted(DRILL_DIR.rglob("*")) + [Path(__file__)] + sorted(FIX.rglob("*")) if p.is_file()]
    assert len(files) >= 10
    for p in files:
        assert b"\r" not in p.read_bytes(), p
