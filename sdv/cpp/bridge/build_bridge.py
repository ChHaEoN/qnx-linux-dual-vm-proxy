#!/usr/bin/env python3
"""build_bridge.py -- the C++ claim bridge's runtime image, sdv-claim-bridge (sdv/cpp/bridge; the cpp-rewrite plan's CPP-B).

The cpp-rewrite plan, sections 3.3, 3.4 and 5 (the project's local design notes; not in this tree). Run in WSL, from the
repo root, where Docker Engine runs:

    python3 sdv/cpp/bridge/build_bridge.py image --arch A [--gen DIR]      the runtime image from the cached binary
    python3 sdv/cpp/bridge/build_bridge.py pin --arch A --image ID         images.json's bridgecpp member of the arch

THE BINARIES. The bridge is a package of sdvcpp's build (sdv/cpp/README.md, Package targets): targets.json names
sdv-claim-bridge, bridgecpp_vectors and bridgecpp_drive, targets.cmake defines them by sdvcpp_target, and
sdv/cpp/build_image.py builds, checks and caches them (`build --arch A --image ID --targets
sdv-claim-bridge,bridgecpp_vectors,bridgecpp_drive --extract --twice`), in ~/.cache/sdvcpp/<arch>/<target>/<sources_sha256>/
(SDVCPP_CACHE moves the root). Their one sources digest is build_image.py's rule over every file of this directory, this
script and the Dockerfile among them (sources_sha256 below), so a change here moves it too. This script builds no binary.

THE IMAGE. sdv/cpp/bridge/Dockerfile: FROM the stack's pinned python base by digest (images.json base.python, which must
be in the store as linux/A: nothing is pulled), the cached sdv-claim-bridge of this tree's digest, and gen/ with
vss_contract.py, vss_contract.json (contract_json.py) and manifest.json. The context is staged outside the repo (under
~/sdv-cache/bridgecpp-image/, SDV_CACHE moves the root; removed after the build); the build is `docker build -q
--provenance=false --sbom=false --pull=false --network=none` (amd64) or `docker buildx build -q --platform linux/arm64
--provenance=false --sbom=false --pull=false --network=none --load` (arm64, under QEMU's binfmt), labelled with the three
kind 4 labels the Python bridge's image carries and the binary's sources digest and sha256, tagged
sdv-local/sdv-claim-bridge:0.1.0[-arm64] (the package's own tags, never pushed).

THE PIN. `pin --arch A --image ID`: {A: {"id", "config_digest", "tag", "sources_sha256", "binary_sha256"}, "labels":
{...}} for images.json's bridgecpp entry, the config proved from the image's save stream (build_image.py's saved_config),
refused unless its platform is linux/A, its entrypoint the binary, its user 10001:10001, its three kind 4 labels those
images.json's bridge entry pins, its sdv.cpp.sources_sha256 label this tree's bridge digest and its sdv.cpp.binary_sha256
64 hex. The binary itself is pinned in cppbuild.binaries under the bridge's three keys (build_image.py's record of a
--twice build); the member's binary_sha256 is that pin's sha256 of the arch, so the binary and its image name the same
bytes.

It prints one JSON record. Image IDs and digests go into the package's notes and images.json by hand; this script edits
no file of the tree. Standard library only (and the files it loads).

Does not demonstrate: that the image runs on the Orin; that an arm64 binary built under QEMU equals one built on the
metal; anything about any binary's speed.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from types import ModuleType
from typing import Any, Dict, List, Optional, Sequence

HERE = Path(__file__).resolve().parent
CPP = HERE.parent
REPO = CPP.parents[1]
IMAGES_FILE = REPO / "sdv" / "stack" / "images.json"
DOCKERFILE = HERE / "Dockerfile"
GEN = Path(os.environ.get("SDV_GEN") or REPO / "sdv-out" / "gen")
BINARY = "sdv-claim-bridge"
TAGS = {"amd64": "sdv-local/sdv-claim-bridge:0.1.0", "arm64": "sdv-local/sdv-claim-bridge:0.1.0-arm64"}
ENTRYPOINT = ["/app/bin/sdv-claim-bridge"]
USER = "10001:10001"
LABEL_KEYS = ("sdv.kind4.catalog_digest", "sdv.kind4.contract_sha256", "sdv.kind4.dbc_sha256")
STAGE_CACHE = Path(os.environ.get("SDV_CACHE", "~/sdv-cache")).expanduser()
CACHE = Path(os.environ.get("SDVCPP_CACHE", "~/.cache/sdvcpp")).expanduser()


def _by_file(key: str, path: Path) -> ModuleType:
    if key in sys.modules:
        return sys.modules[key]
    spec = importlib.util.spec_from_file_location(key, str(path))
    if spec is None or spec.loader is None:
        raise RuntimeError("cannot load %s" % path)
    mod = importlib.util.module_from_spec(spec)
    saved = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.dont_write_bytecode = saved
    sys.modules[key] = mod
    return mod


bi = _by_file("_sdv_cpp_build_image", CPP / "build_image.py")
cj = _by_file("_sdv_cpp_bridge_contract_json", HERE / "contract_json.py")
BuildError = bi.BuildError


def sources_sha256() -> str:
    """The bridge's sources digest: build_image.py's for its targets, one for the three (every file of this directory)."""
    return str(bi.sources_sha256(BINARY))


# --- the runtime image ----------------------------------------------------------------------------------------------------

def kind4_labels(gen: Path) -> Dict[str, str]:
    """The three kind 4 labels of a generation, as sdv/bridge/build_image.py computes them."""
    vf = cj.vssframe()
    contract = vf.load_contract(gen)
    manifest = json.loads((gen / "manifest.json").read_text(encoding="utf-8"))
    dbc = bi.sha256_file(REPO / "sdv" / "vss" / "slice.dbc")
    if manifest.get("inputs", {}).get("slice.dbc") != dbc:
        raise BuildError("sdv/vss/slice.dbc (sha256 %s) is not the one %s was generated from: regenerate first" % (dbc, gen))
    return {"catalog_digest": "0x%08X" % contract.CATALOG_DIGEST, "contract_sha256": bi.sha256_file(gen / "vss_contract.py"),
            "dbc_sha256": dbc}


def image_build_args(ids: Dict[str, str], sources: str, binary_sha: str, ctx: Path, arch: str) -> List[str]:
    """docker's arguments for the runtime image of the arch."""
    common = ["--provenance=false", "--sbom=false", "--pull=false", "--network=none",
              "--build-arg", "SDV_CATALOG_DIGEST=" + ids["catalog_digest"],
              "--build-arg", "SDV_CONTRACT_SHA256=" + ids["contract_sha256"],
              "--build-arg", "SDV_DBC_SHA256=" + ids["dbc_sha256"],
              "--build-arg", "SDV_SOURCES_SHA256=" + sources,
              "--build-arg", "SDV_BINARY_SHA256=" + binary_sha,
              "-f", str(ctx / "Dockerfile"), "-t", TAGS[bi._arch(arch)], str(ctx)]
    if arch == "amd64":
        return ["build", "-q"] + common
    return ["buildx", "build", "-q", "--platform", "linux/arm64", "--load"] + common


def image(arch: str, gen: Path) -> Dict[str, Any]:
    arch = bi._arch(arch)
    images = bi.load_images()
    base = images["base"]["python"]
    bi.present("%s@%s" % (base["repo"], base["index_digest"]), arch, "the python base")
    digest = sources_sha256()
    binary = CACHE / arch / BINARY / digest / BINARY
    if binary.is_symlink() or not binary.is_file():
        raise BuildError("no %s: build it first (sdv/cpp/build_image.py build --arch %s --image ID --targets %s --extract)"
                         % (binary, arch, ",".join(json.loads((HERE / "targets.json").read_text(encoding="utf-8"))["targets"])))
    ids = kind4_labels(gen)
    root = STAGE_CACHE / "bridgecpp-image"
    root.mkdir(parents=True, exist_ok=True)
    ctx = Path(tempfile.mkdtemp(prefix="ctx-", dir=str(root)))
    try:
        if bi._inside_repo(ctx):
            raise BuildError("the staging directory %s is inside the repo" % ctx)
        shutil.copyfile(DOCKERFILE, ctx / "Dockerfile")
        shutil.copyfile(binary, ctx / BINARY)
        os.chmod(ctx / BINARY, 0o755)
        (ctx / "gen").mkdir()
        for name in ("vss_contract.py", "manifest.json"):
            shutil.copyfile(gen / name, ctx / "gen" / name)
        cj.convert(ctx / "gen" / "vss_contract.py", ctx / "gen" / "vss_contract.json")
        binary_sha = bi.sha256_file(ctx / BINARY)
        args = image_build_args(ids, digest, binary_sha, ctx, arch)
        bi.docker(*args, timeout=1800 if arch == "amd64" else 3600)
        iid = bi.present(TAGS[arch], arch, "the built image")
        return {"arch": arch, "image_id": iid, "tag": TAGS[arch], "labels": ids, "sources_sha256": digest,
                "binary_sha256": binary_sha, "dockerfile_sha256": bi.sha256_file(DOCKERFILE),
                "build": "docker " + " ".join(a if not a.startswith(str(ctx)) else "<ctx>" + a[len(str(ctx)):] for a in args)}
    finally:
        shutil.rmtree(ctx, ignore_errors=True)


def pin(arch: str, iid: str) -> Dict[str, Any]:
    arch = bi._arch(arch)
    images = bi.load_images()
    config_digest, saved = bi.saved_config(iid)
    if (saved.get("os"), saved.get("architecture")) != ("linux", arch):
        raise BuildError("the image %s is %s/%s, not linux/%s" % (iid, saved.get("os"), saved.get("architecture"), arch))
    conf = saved.get("config") or {}
    if conf.get("Entrypoint") != ENTRYPOINT or conf.get("User") != USER:
        raise BuildError("the image %s's entrypoint %r and user %r are not %r and %s" % (iid, conf.get("Entrypoint"), conf.get("User"),
                                                                                       ENTRYPOINT, USER))
    lbl = conf.get("Labels") or {}
    want = images["bridge"]["labels"]
    got = {k: lbl.get(k) for k in LABEL_KEYS}
    if got != want:
        raise BuildError("the image %s's kind 4 labels %s are not images.json's bridge labels %s" % (iid, got, want))
    sources, binary = lbl.get("sdv.cpp.sources_sha256"), lbl.get("sdv.cpp.binary_sha256")
    if sources != sources_sha256() or not re.fullmatch(r"[0-9a-f]{64}", str(binary)):
        raise BuildError("the image %s's sdv.cpp labels (sources %r, binary %r) are not this tree's bridge sources and a "
                         "binary's sha256: rebuild it (build_image.py build --extract, then image)" % (iid, sources, binary))
    return {arch: {"id": iid, "config_digest": config_digest, "tag": TAGS[arch], "sources_sha256": sources,
                   "binary_sha256": binary}, "labels": got}


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="build_bridge.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    im = sub.add_parser("image")
    im.add_argument("--arch", required=True, choices=bi.ARCHES)
    im.add_argument("--gen", default=str(GEN))
    pn = sub.add_parser("pin")
    pn.add_argument("--arch", required=True, choices=bi.ARCHES)
    pn.add_argument("--image", required=True)
    args = ap.parse_args(argv)
    try:
        rec: Dict[str, Any]
        if args.cmd == "image":
            rec = image(args.arch, Path(args.gen))
        else:
            rec = pin(args.arch, args.image)
    except (BuildError, cj.ConvertError, subprocess.TimeoutExpired, OSError) as err:
        print("build_bridge.py: %s" % err, file=sys.stderr, flush=True)
        return 1
    print(json.dumps(rec, indent=1, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
