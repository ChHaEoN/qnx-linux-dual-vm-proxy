#!/usr/bin/env python3
"""build_lifecycle.py -- build S-CORE's launch manager, lc-super and their configuration in a clone of S-CORE's lifecycle.

    build_lifecycle.py check                                  the staged files are whole and LC.BUILD.overlay names them all
    build_lifecycle.py build --clone DIR [--arch amd64|arm64]   build, and put the results in the cache
    build_lifecycle.py sources                                each staged file's sha256, the sources digest, the cache paths

As build_score.py, whose helpers it takes, for the feed's other supervisor (lc_super.cpp). DIR is a clone of
https://github.com/eclipse-score/lifecycle at PIN (v0.12.1, S-CORE 1.0's), checked out and unedited; a clone at another
commit, with an edited tracked file or with a user.bazelrc is refused. The build is upstream's own: its Bazel, its lock
file, its toolchains. The launch manager is built from upstream's sources alone. Ours are copied into DIR as the untracked
package PACKAGE, with LC.BUILD.overlay as its BUILD, and removed after the build, a failed one too.

The results, a complete set for the deploy directory, go to ~/.cache/sdvscore/lifecycle-<arch>/<sources digest>/
(SDVSCORE_CACHE names another cache), never into the tree: launch_manager, lc-super, lc_feed.bin (lc_feed.json checked
against upstream's schema and compiled), lc_com.json (upstream's own example, which the launch manager reads at its start),
lc_logging.json, the licence files and SHA256SUMS. The licence files begin with lc_, so that they can lie beside
build_score.py's.

Linux only: no QNX build. Exit 0, 2 for a refused argument or clone, 1 for a build that failed. Standard library only.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Dict, List, Optional, Sequence

from build_score import (CACHE_ENV, HERE, JOBS, LGPL_TEXT, MACHINE, NO_REPORT, SUMS, BuildFailed, ScoreError, _bazel, _git,
                         bazel_env, sha256)

PIN = "f7b11caa0be010d32376f1467e2a78e7aae4426b"       # eclipse-score/lifecycle v0.12.1
PACKAGE = "sdv_lc"
OVERLAY = "LC.BUILD.overlay"
STAGED: Dict[str, Path] = {                            # name in the clone: the file here
    "BUILD": HERE / OVERLAY, "lc_super.cpp": HERE / "lc_super.cpp", "lc_feed.json": HERE / "lc_feed.json",
    "cl_super.c": HERE.parent / "cluster" / "cl_super.c", "cl_super.h": HERE.parent / "cluster" / "cl_super.h"}
LOGGING = HERE / "lc_logging.json"                     # copied beside the results as it is
FLAGS = ("-c", "opt")
CONFIG: Dict[str, str] = {"amd64": "--config=x86_64-linux", "arm64": "--config=arm64-linux"}   # upstream's .bazelrc
TARGETS = ("//%s:lc-super" % PACKAGE, "//%s:feed_config" % PACKAGE, "//score/launch_manager:launch_manager")
PROGRAMS: Dict[str, str] = {                           # result: its place under bazel-bin
    "launch_manager": "score/launch_manager/src/daemon/launch_manager", "lc-super": PACKAGE + "/lc-super"}
FEED_CONFIG = PACKAGE + "/feed_config/lc_feed.bin"     # under bazel-bin
COM = "score/launch_manager/docs/product_documentation/examples/mw_com_config.json"        # in the clone
ACL = {"amd64": "acl-deb", "arm64": "acl-deb-aarch64"}
# result: its place under Bazel's output base, for what upstream's build fetches and links statically
FETCHED = {"lc_baselibs.NOTICE": "external/score_baselibs+/NOTICE",
           "lc_communication.NOTICE": "external/score_communication+/NOTICE",
           "lc_libacl.copyright": "external/score_baselibs++_repo_rules+%s/usr/share/doc/libacl1-dev/copyright"}
RESULTS = (*PROGRAMS, "lc_feed.bin", "lc_com.json", "lc_logging.json", "lc_LICENSE", "lc_NOTICE", *FETCHED, "lc_libacl.LGPL-2.1")


def sources_digest() -> str:
    """The digest the results are stored under: the pin, the flags, the configurations and every file of ours."""
    h = hashlib.sha256()
    for line in (PIN, " ".join(FLAGS), *("%s %s" % c for c in sorted(CONFIG.items())),
                 *("%s  %s" % (digest, name) for name, digest in sources().items())):
        h.update((line + "\n").encode("ascii"))
    return h.hexdigest()


def sources() -> Dict[str, str]:
    return {name: sha256(path) for name, path in sorted({**STAGED, LOGGING.name: LOGGING}.items())}


def out_dir(arch: str) -> Path:
    cache = os.environ.get(CACHE_ENV)
    return (Path(cache) if cache else Path.home() / ".cache" / "sdvscore") / ("lifecycle-" + arch) / sources_digest()


def _sums(directory: Path) -> str:
    return "".join("%s  %s\n" % (sha256(directory / name), name) for name in RESULTS)


def built(arch: str) -> Optional[Path]:
    """The directory of the results of the sources as they are, or None when it is not there or not whole."""
    out = out_dir(arch)
    try:
        return out if (out / SUMS).read_text(encoding="ascii") == _sums(out) else None
    except OSError:
        return None


def check() -> None:
    """The files are there with Unix line ends, and the overlay names each staged one."""
    for path in (*STAGED.values(), LOGGING):
        if not path.is_file():
            raise ScoreError("%s is missing" % path.name)
        if b"\r" in path.read_bytes():
            raise ScoreError("%s holds a carriage return" % path.name)
    overlay = STAGED["BUILD"].read_text(encoding="ascii")
    for name in STAGED:
        if name != "BUILD" and '"%s"' % name not in overlay and '":%s"' % name not in overlay:
            raise ScoreError("%s does not name %s" % (OVERLAY, name))


def check_clone(clone: Path) -> None:
    if not (clone / ".git").exists():
        raise ScoreError("--clone: not a git work tree")
    if _git(clone, "rev-parse", "HEAD") != PIN:
        raise ScoreError("--clone: at another commit than the pin %s" % PIN[:8])
    if _git(clone, "status", "--porcelain", "--untracked-files=no"):
        raise ScoreError("--clone: a tracked file is edited")
    if os.path.lexists(str(clone / "user.bazelrc")):
        raise ScoreError("--clone: a user.bazelrc is there")


def _copy(source: Path, target: Path, mode: int = 0o644) -> None:
    if not source.is_file():
        raise BuildFailed("the source of %s is not there" % target.name)
    shutil.copyfile(str(source), str(target))
    target.chmod(mode)


def _store(clone: Path, arch: str) -> Path:
    """The results into the cache, in one step."""
    out = out_dir(arch)
    out.parent.mkdir(parents=True, exist_ok=True)
    bin_dir, base = clone / "bazel-bin", (clone / "bazel-out").resolve().parent.parent.parent
    with tempfile.TemporaryDirectory(prefix=".new-", dir=str(out.parent)) as tmp:
        new = Path(tmp) / "new"
        new.mkdir()
        for name, place in PROGRAMS.items():
            _copy(bin_dir / place, new / name, 0o755)
            head = (new / name).read_bytes()[:20]
            if head[:6] != b"\x7fELF\x02\x01" or int.from_bytes(head[18:20], "little") != MACHINE[arch]:
                raise BuildFailed("%s is no %s ELF file" % (name, arch))
        _copy(bin_dir / FEED_CONFIG, new / "lc_feed.bin")
        _copy(clone / COM, new / "lc_com.json")
        _copy(LOGGING, new / LOGGING.name)
        _copy(clone / "LICENSE", new / "lc_LICENSE")
        _copy(clone / "NOTICE", new / "lc_NOTICE")
        for name, place in FETCHED.items():
            _copy(base / (place % ACL[arch] if "%s" in place else place), new / name)
        _copy(LGPL_TEXT, new / "lc_libacl.LGPL-2.1")
        (new / SUMS).write_text(_sums(new), encoding="ascii")
        if out.exists():
            shutil.rmtree(str(out))
        new.rename(out)
    return out


def build(clone: Path, arch: str) -> Path:
    import fcntl

    check()
    check_clone(clone)
    done = built(arch)
    if done is not None:
        return done
    bazel = _bazel()
    package = clone / PACKAGE
    lock = os.open(str(clone), os.O_RDONLY)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            if package.exists():                       # a build that was killed left it
                shutil.rmtree(str(package))
            package.mkdir()
            for name, path in STAGED.items():
                shutil.copyfile(str(path), str(package / name))
            argv = ["nice", "-n", "19", bazel, "--nohome_rc", "--nosystem_rc", "--max_idle_secs=600", "build", *FLAGS, CONFIG[arch],
                    "--lockfile_mode=error", "--jobs=%d" % JOBS, NO_REPORT, "--color=no", "--curses=no", "--show_progress_rate_limit=60", *TARGETS]
            if subprocess.run(argv, cwd=str(clone), env=bazel_env()).returncode != 0:
                raise BuildFailed("bazel failed")
            return _store(clone, arch)
        finally:
            shutil.rmtree(str(package), ignore_errors=True)
    finally:
        os.close(lock)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="build_lifecycle.py", description="build the feed's launch manager set")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("check")
    sub.add_parser("sources")
    b = sub.add_parser("build")
    b.add_argument("--clone", required=True, type=Path)
    b.add_argument("--arch", default="amd64", choices=sorted(CONFIG))
    a = parser.parse_args(argv)
    try:
        if a.command == "build":
            print("build_lifecycle: %s" % build(a.clone.resolve(), a.arch))
            return 0
        check()
        lines: List[str] = ["pin %s" % PIN]
        if a.command == "sources":
            lines += ["%s  %s" % (digest, name) for name, digest in sources().items()]
        lines += ["sources digest %s" % sources_digest(), *("results %s" % out_dir(arch) for arch in CONFIG)]
        print("\n".join(lines))
        return 0
    except ScoreError as err:
        print("build_lifecycle: %s" % err, file=sys.stderr)
        return 2
    except BuildFailed as err:
        print("build_lifecycle: %s" % err, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
