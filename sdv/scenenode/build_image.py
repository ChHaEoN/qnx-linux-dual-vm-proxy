#!/usr/bin/env python3
"""build_image.py -- build the QM feed's live sender's image, sdv-scenenode (sdv/scenenode), and give the
image's sdv/stack/images.json entry. A is amd64 (the default) or arm64, the Orin's. Run in WSL, from the repo root, where
Docker Engine runs:

    python3 sdv/scenenode/build_image.py build [--arch A]              the image
    python3 sdv/scenenode/build_image.py compile [--arch A] --out DIR  the nodes alone, in a container of the base: no image
    python3 sdv/scenenode/build_image.py pin [--arch A] --image ID     images.json's scenenode entry for an image of this tree
    python3 sdv/scenenode/build_image.py sources                       this tree's sources_sha256

THE SOURCES. The scene node is a thin shell over sdv/cpp/scene's scene_core, and the drive node takes its constants from
sdv/cpp/drivestate's drive_core, so the build stages those and the sdvcpp sources the nodes need (SHARED) from sdv/cpp,
unchanged and at their places there, under the package's cpp/. All of them, the package's own files, the
Dockerfile and the project entrypoint are in sources_sha256: a change to scene_core means a rebuild and a new pin.

THE BASE. Autoware's Jazzy 2.1.0 image (images.json's autoware2 entry), which must already be in the image store: absent, it
is refused and nothing is pulled. The Dockerfile's one FROM must be that entry's amd64 manifest digest; for arm64 the staged
copy has the arm64 member's in its place, and nothing else differs. The arm64 build runs under the host's emulation. Its toolchain is
read in a container of it before the build and goes into the labels (both are sdv/stack/imagebase.py's, loaded by its
file).

THE BUILD. It stages a context outside the repo (under ~/sdv-cache, SDV_CACHE moves the root; removed after the build), each
file hashed again as staged, and builds with `docker build -q --provenance=false --sbom=false --pull=false --network=none`,
tagged TAG (sdv-scenenode:local, unless SCENENODE_TAG names another). It checks the built image's labels, entrypoint and
user. It removes no image: the record names the one the tag left, if any.

THE PIN. The entry is refused unless the config, read from the image's save stream by sdv/rosvss/build_image.py's
saved_config (loaded by its file), is the architecture's and carries this tree's sources, images.json's base, a read toolchain and the project's
entrypoint and user. It goes into images.json by hand: this script edits no file of the tree.

Standard library only (and the files it loads). Does not demonstrate: that a node runs anywhere but in this image on the PC.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
DOCKERFILE = HERE / "Dockerfile"
DEFAULT_TAG = "sdv-scenenode:local"
TAG = os.environ.get("SCENENODE_TAG") or DEFAULT_TAG
ARCHES = ("amd64", "arm64")
PACKAGE = "sdv_scenenode"
NODES_IN_IMAGE = {n: "/opt/sdv-scenenode/install/%s/lib/%s/%s" % (PACKAGE, PACKAGE, n)
                  for n in ("sdv_scene_node", "sdv_drive_node", "sdv_backup_node")}
ENTRYPOINT = "sdv/aw/aw-entrypoint.sh"
OWN = ("CMakeLists.txt", "package.xml", "src/sdv_backup_node.cpp", "src/sdv_drive_node.cpp", "src/sdv_scene_node.cpp")
# what the nodes take from sdv/cpp, as it lies there
SHARED = ("clbackup/clbackup_core.cpp", "clbackup/clbackup_core.hpp", "drivestate/drive_core.hpp", "scene/scene_core.cpp",
          "scene/scene_core.hpp", "lib/clock_real.cpp", "lib/fs.cpp", "lib/json.cpp", "lib/sha256.cpp",
          "lib/include/sdvcpp/clock.hpp", "lib/include/sdvcpp/fs.hpp", "lib/include/sdvcpp/json.hpp",
          "lib/include/sdvcpp/sha256.hpp")
LABEL_KEYS = tuple("sdv.scenenode." + k for k in ("base_digest", "sources_sha256", "gxx", "cmake", "colcon"))
BUILD_ARGS = ("SDV_BASE_DIGEST", "SDV_SOURCES_SHA256", "SDV_GXX", "SDV_CMAKE", "SDV_COLCON")


class BuildError(RuntimeError):
    pass


def _by_file(rel: str) -> Any:
    key = "_sdv_scenenode_build_" + rel.split("/")[1]
    if key in sys.modules:
        return sys.modules[key]
    spec = importlib.util.spec_from_file_location(key, str(REPO / rel))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    saved = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.dont_write_bytecode = saved
    sys.modules[key] = mod
    return mod


def _base() -> Any:
    return _by_file("sdv/stack/imagebase.py")


def project_sources() -> Dict[str, str]:
    """{tree path: its place in the context}, in tree path order."""
    out = {ENTRYPOINT: "aw-entrypoint.sh", "sdv/scenenode/Dockerfile": "Dockerfile"}
    out.update({"sdv/scenenode/" + f: "src/%s/%s" % (PACKAGE, f) for f in OWN})
    out.update({"sdv/cpp/" + f: "src/%s/cpp/%s" % (PACKAGE, f) for f in SHARED})
    for rel in out:
        if (REPO / rel).is_symlink() or not (REPO / rel).is_file():
            raise BuildError("%s is not a regular file" % rel)
    return dict(sorted(out.items()))


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def sources_sha256() -> str:
    """sha256 of `<sha256>  <path>\\n` for each staged project file in path order (sha256sum's lines)."""
    lines = "".join("%s  %s\n" % (_sha256(REPO / rel), rel) for rel in project_sources())
    return hashlib.sha256(lines.encode("utf-8")).hexdigest()


def check_dockerfile(images: Dict[str, Any]) -> None:
    """Its one FROM is images.json's autoware2 amd64 manifest, and no other line names an image."""
    reads = _by_file("sdv/carlaif/build_image.py")
    want = "%s@%s" % (images["autoware2"]["repo"], images["autoware2"]["amd64"]["manifest_digest"])
    text = DOCKERFILE.read_text(encoding="utf-8")
    froms = [(m.group(1) or "").strip() for m in map(reads.FROM_RE.match, text.splitlines()) if m is not None]
    if froms != [want] or reads.other_images(text):
        raise BuildError("the Dockerfile's images are %s and %s, not the one %s" % (froms, reads.other_images(text), want))


def tag_of(arch: str, tag: str) -> str:
    return tag if arch == "amd64" else tag + "-" + arch


def stage(ctx: Path, arch: str = "amd64") -> Dict[str, str]:
    """The context; the sha256 of each staged file, checked against its source. For arm64 the Dockerfile's FROM is then that member's."""
    out: Dict[str, str] = {}
    for rel, place in project_sources().items():
        dst = ctx / place
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(REPO / rel, dst)
        out[rel] = _sha256(dst)
        if out[rel] != _sha256(REPO / rel):
            raise BuildError("the staged %s differs from its source" % rel)
    if arch != "amd64":
        base = _base().load_images()["autoware2"]
        text = (ctx / "Dockerfile").read_text(encoding="utf-8")
        (ctx / "Dockerfile").write_text(text.replace("@" + base["amd64"]["manifest_digest"], "@" + base[arch]["manifest_digest"]), encoding="utf-8")
    return out


def compile_only(arch: str, out: Path) -> Dict[str, Any]:
    """The Dockerfile's colcon build with the staged sources mounted read-only in a container of the base: the nodes in OUT/lib."""
    cc = _base()
    base = cc.check_base(cc.load_images(), arch)
    out.mkdir(parents=True, exist_ok=True)
    src = sources_sha256()
    script = ("set -eo pipefail; source /opt/ros/jazzy/setup.bash; source /opt/autoware/setup.bash; export HOME=/tmp; "
              "colcon --log-base /tmp/log build --base-paths /in/src --packages-select %s --build-base /tmp/build --install-base /tmp/install "
              "--event-handlers console_direct+ --cmake-args -DBUILD_TESTING=OFF -DSDV_SCENENODE_SOURCES=%s; "
              "cp -r /tmp/install/%s/lib/%s /out/lib" % (PACKAGE, src, PACKAGE, PACKAGE))
    if (out / "lib").exists():
        raise BuildError("the output directory holds a lib already")
    with tempfile.TemporaryDirectory(prefix="scenenode-compile-") as ctx:
        stage(Path(ctx), arch)
        cc.docker("run", "--rm", "--pull=never", "--network=none", "--platform", "linux/" + arch, "--user", "%d:%d" % (os.getuid(), os.getgid()),
                  "--tmpfs", "/tmp:exec", "-v", "%s:/in:ro" % ctx, "-v", "%s:/out" % out.resolve(), "--entrypoint", "/bin/bash", base, "-c", script,
                  timeout=5400)
    return {"arch": arch, "sources_sha256": src, "nodes": {n: _sha256(out / "lib" / n) for n in sorted(NODES_IN_IMAGE)}}


def check_config(cfg: Dict[str, Any], want: Dict[str, str]) -> None:
    """An image's config: these labels, every one of them read, and the project's entrypoint and user."""
    got = {k: (cfg.get("Labels") or {}).get(k) for k in LABEL_KEYS}
    if got != want or not all(v and v != "unset" for v in got.values()):
        raise BuildError("the image's labels are %s, not %s" % (got, want))
    if cfg.get("Entrypoint") != ["/sdv-aw/aw-entrypoint.sh"] or cfg.get("User") != "aw":
        raise BuildError("the image's entrypoint %r or user %r is not the project's" % (cfg.get("Entrypoint"), cfg.get("User")))


def build(arch: str = "amd64") -> Dict[str, Any]:
    cc = _base()
    images = cc.load_images()
    check_dockerfile(images)
    tool = cc.probe(cc.check_base(images, arch), arch=arch)
    labels = dict(zip(LABEL_KEYS, (images["autoware2"][arch]["manifest_digest"], sources_sha256(), tool["gxx"], tool["cmake"],
                                   tool["colcon"])))
    tag = tag_of(arch, TAG)
    before = cc.image_id(tag)
    argv: List[str] = ["build", "-q", "--provenance=false", "--sbom=false", "--pull=false", "--network=none", "-t", tag]
    if arch != "amd64":
        argv += ["--platform", "linux/" + arch]
    for arg, key in zip(BUILD_ARGS, LABEL_KEYS):
        argv += ["--build-arg", "%s=%s" % (arg, labels[key])]
    cache = Path(os.environ.get("SDV_CACHE", "~/sdv-cache")).expanduser()
    cache.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="scenenode-build-", dir=str(cache)) as ctx:
        staged = stage(Path(ctx), arch)
        cc.docker(*argv, ctx, timeout=1800 if arch == "amd64" else 7200)
    iid = cc.image_id(tag)
    if iid is None:
        raise BuildError("the build left no image tagged %s" % tag)
    check_config(json.loads(cc.docker("image", "inspect", "--format", "{{json .Config}}", iid)), labels)
    return {"image": iid, "tag": tag, "labels": labels, "staged_sha256": staged, "argv": ["docker"] + argv + ["<context>"],
            "tag_left": before if before != iid else None}


def pin(iid: str, arch: str = "amd64") -> Dict[str, Any]:
    """images.json's scenenode entry for the image iid, all but its about (THE PIN); for arm64 the member that entry gets beside amd64's."""
    images = _base().load_images()
    saver = _by_file("sdv/rosvss/build_image.py")
    try:
        config_digest, saved = saver.saved_config(iid, arch)
    except saver.BuildError as err:
        raise BuildError(str(err)) from None
    cfg = saved.get("config") or {}
    labels: Dict[str, Any] = {k: (cfg.get("Labels") or {}).get(k) for k in LABEL_KEYS}
    check_config(cfg, dict(labels, **{LABEL_KEYS[0]: images["autoware2"][arch]["manifest_digest"], LABEL_KEYS[1]: sources_sha256()}))
    return {arch: {"id": iid, "config_digest": config_digest, "tag": tag_of(arch, DEFAULT_TAG)}, "labels": labels}


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="build_image.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("build")
    sub.add_parser("pin").add_argument("--image", required=True)
    sub.add_parser("compile").add_argument("--out", required=True)
    for word in ("build", "pin", "compile"):
        sub.choices[word].add_argument("--arch", choices=ARCHES, default="amd64")
    sub.add_parser("sources")
    args = ap.parse_args(argv)
    try:
        if args.cmd == "sources":
            print(sources_sha256())
            return 0
        rec = (build(args.arch) if args.cmd == "build" else pin(args.image, args.arch) if args.cmd == "pin"
               else compile_only(args.arch, Path(args.out)))
    except (RuntimeError, subprocess.TimeoutExpired, OSError) as err:          # the loaded files' BuildErrors are RuntimeErrors
        print("build_image.py: %s" % err, file=sys.stderr, flush=True)
        return 1
    print(json.dumps(rec, indent=1, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
