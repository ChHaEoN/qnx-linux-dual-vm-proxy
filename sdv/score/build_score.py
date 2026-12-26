#!/usr/bin/env python3
"""build_score.py -- build libcl_score.so and cl-gw inside a clone of S-CORE's communication (sdv/score).

    build_score.py check                                  the staged files are whole and the BUILD file names them all
    build_score.py build --clone DIR [--arch amd64|arm64]   build, and put the results in the cache
    build_score.py build --clone DIR --arch qnx --sdp SDP   the same for QNX 8 on aarch64
    build_score.py sources                                each staged file's sha256, the sources digest, the cache paths

DIR is a clone of https://github.com/eclipse-score/communication at PIN (v0.7.0), checked out and unedited: a clone at
another commit, with an edited tracked file or with a user.bazelrc is refused. The build is upstream's own (its Bazel,
lock file and toolchains; Bazel fetches what they pin, and reads no settings of the user or the host): the STAGED files
are copied into DIR as the untracked package PACKAGE, with BUILD.overlay as its BUILD, built with -c opt and at most JOBS
jobs, and the package is removed again, on a failure too.
One build at a time runs in a clone (a lock on its directory).

SDP is a directory that stands in for the QNX SDP upstream's build would download: an installed SDP's host tools, headers
and libraries under the BUILD.bazel that upstream gives its own. It is needed with --arch qnx and refused without it.

The results, each an ELF file of the arch, go with S-CORE's LICENSE, NOTICE and baselibs.NOTICE and a SHA256SUMS to
~/.cache/sdvscore/<arch>/<sources digest>/ (SDVSCORE_CACHE names another cache), never into the tree; for Linux also with
the copyright file of the libacl that is linked into them (libacl.copyright) and the text of its licence
(libacl.LGPL-2.1). The digest is of the pin, the flags, each arch's configuration and every staged file, so an edit of one
needs a new build; a finished one is not run again, but for QNX, whose SDP the digest does not cover.

Exit 0, 2 for a refused argument or clone, 1 for a build that failed. Standard library only; the build runs on Linux.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

HERE = Path(__file__).resolve().parent
PIN = "e4fba937dbd9882455b42da53c331221581138e2"       # eclipse-score/communication v0.7.0
STAGED = ("BUILD.overlay", "cl_ends.h", "cl_gw.cpp", "cl_late.h", "cl_score.cpp", "cl_score.h")
PACKAGE = "score/someip/sdv_score"
RESULTS = ("libcl_score.so", "cl-gw")
TRAVEL = ("LICENSE", "NOTICE", "baselibs.NOTICE")      # S-CORE's own, with every deployed binary
BASELIBS_NOTICE = "external/score_baselibs+/NOTICE"    # under Bazel's output base; its LICENSE is communication's
ACL_TRAVEL = ("libacl.copyright", "libacl.LGPL-2.1")   # and libacl's two where it is linked in
# Where Bazel unpacks the libacl1-dev that baselibs links statically, under its output base. QNX has no libacl.
ACL_COPYRIGHT = {"amd64": "external/score_baselibs++_repo_rules+acl-deb/usr/share/doc/libacl1-dev/copyright",
                 "arm64": "external/score_baselibs++_repo_rules+acl-deb-aarch64/usr/share/doc/libacl1-dev/copyright"}
# The text that copyright file points to, where Debian and Ubuntu keep it; the package itself does not hold it.
LGPL_TEXT = Path("/usr/share/common-licenses/LGPL-2.1")
SUMS = "SHA256SUMS"
JOBS = 4
FLAGS = ("-c", "opt")
MACHINE = {"amd64": 62, "arm64": 183, "qnx": 183}      # arch: the ELF header's e_machine
CONFIG: Dict[str, Tuple[str, ...]] = {                 # arch: upstream's own configuration in its .bazelrc
    "amd64": (), "arm64": ("--config=linux_arm64_gcc_12",), "qnx": ("--config=qnx_arm64",)}
LOADER = b"ld-linux-aarch64.so.1"                      # what tells an arm64 program from a QNX one
SDP_REPOSITORY = "score_bazel_cpp_toolchains++gcc+score_qcc_aarch64_toolchain_pkg"
CACHE_ENV = "SDVSCORE_CACHE"
# aspect_tools_telemetry, a module among upstream's, reports each fetch to its maker. It reads this in a repository rule:
# the option hands it there whatever the .bazelrc says of the environment, and bazel_env covers a bazel without the option.
NO_REPORT = "--repo_env=DO_NOT_TRACK=1"


class ScoreError(Exception):
    """What build_score refuses (exit 2)."""


class BuildFailed(Exception):
    """A build that ran and did not give its results (exit 1)."""


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def sources_digest(directory: Path = HERE) -> str:
    """The digest the results are stored under: the pin, the flags, the configurations and every staged file."""
    h = hashlib.sha256()
    for line in (PIN, " ".join(FLAGS), *(" ".join((arch, *CONFIG[arch])) for arch in sorted(CONFIG)),
                 *("%s  %s" % (sha256(directory / name), name) for name in STAGED)):
        h.update((line + "\n").encode("ascii"))
    return h.hexdigest()


def out_dir(arch: str) -> Path:
    cache = os.environ.get(CACHE_ENV)
    return (Path(cache) if cache else Path.home() / ".cache" / "sdvscore") / arch / sources_digest()


def travel(arch: str) -> Tuple[str, ...]:
    """The licence files that go with the results."""
    return TRAVEL + (ACL_TRAVEL if arch in ACL_COPYRIGHT else ())


def _sums(directory: Path, arch: str) -> str:
    return "".join("%s  %s\n" % (sha256(directory / name), name) for name in RESULTS + travel(arch))


def built(arch: str) -> Optional[Path]:
    """The directory of the results of the sources as they are, or None when it is not there or not whole."""
    out = out_dir(arch)
    try:
        return out if (out / SUMS).read_text(encoding="ascii") == _sums(out, arch) else None
    except OSError:
        return None


def check() -> None:
    """The staged files are there with Unix line ends, and BUILD.overlay names each source once."""
    for name in STAGED:
        path = HERE / name
        if not path.is_file():
            raise ScoreError("%s is missing" % name)
        if b"\r" in path.read_bytes():
            raise ScoreError("%s holds a carriage return" % name)
    named = re.findall(r'"([A-Za-z0-9_]+\.(?:c|cpp|h))"', (HERE / "BUILD.overlay").read_text(encoding="ascii"))
    if sorted(named) != sorted(set(STAGED) - {"BUILD.overlay"}):
        raise ScoreError("BUILD.overlay and the staged file list differ")


def _git(clone: Path, *args: str) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    got = subprocess.run(["git", "-C", str(clone), *args], env=env, capture_output=True, text=True)
    if got.returncode != 0:
        raise ScoreError("--clone: not a git work tree")
    return got.stdout.strip()


def check_clone(clone: Path) -> None:
    if not (clone / ".git").exists():
        raise ScoreError("--clone: not a git work tree")
    if _git(clone, "rev-parse", "HEAD") != PIN:
        raise ScoreError("--clone: at another commit than the pin %s" % PIN[:8])
    if _git(clone, "status", "--porcelain", "--untracked-files=no"):
        raise ScoreError("--clone: a tracked file is edited")
    if os.path.lexists(str(clone / "user.bazelrc")):       # upstream's .bazelrc reads it, and its .gitignore hides it
        raise ScoreError("--clone: a user.bazelrc is there")


def check_elf(path: Path, arch: str) -> None:
    """A 64-bit file of the arch's machine; arm64 and qnx have one machine, and their programs' loaders differ."""
    data = path.read_bytes()
    if data[:6] != b"\x7fELF\x02\x01" or int.from_bytes(data[18:20], "little") != MACHINE[arch]:
        raise BuildFailed("%s is no %s ELF file" % (path.name, arch))
    if path.name == "cl-gw" and (LOADER in data) != (arch == "arm64"):
        raise BuildFailed("%s has the loader of another system than %s" % (path.name, arch))


def check_sdp(arch: str, sdp: Optional[Path]) -> None:
    if (arch == "qnx") != (sdp is not None):
        raise ScoreError("--sdp: needed with --arch qnx, and refused without it")
    if sdp is not None and not (sdp / "BUILD.bazel").is_file():
        raise ScoreError("--sdp: no BUILD.bazel is there")


def bazel_env() -> Dict[str, str]:
    """The caller's environment for bazel: no setting of git's, and no report to a module's maker."""
    return {**{k: v for k, v in os.environ.items() if not k.startswith("GIT_")}, "DO_NOT_TRACK": "1"}


def _bazel() -> str:
    found = shutil.which("bazel") or shutil.which("bazel", path=str(Path.home() / "bin"))
    if found is None:
        raise ScoreError("bazel is not on the PATH, nor in ~/bin")
    return found


def _store(clone: Path, arch: str) -> Path:
    """The results out of bazel-bin into the cache, in one step."""
    out = out_dir(arch)
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".new-", dir=str(out.parent)) as tmp:
        new = Path(tmp) / "new"
        new.mkdir()
        for name in RESULTS:
            made = clone / "bazel-bin" / PACKAGE / name
            if not made.is_file():
                raise BuildFailed("%s was not built" % name)
            check_elf(made, arch)
            shutil.copyfile(str(made), str(new / name))
            (new / name).chmod(0o755)
        # bazel-out stands at <output base>/execroot/_main/bazel-out
        base = (clone / "bazel-out").resolve().parent.parent.parent
        texts = [clone / "LICENSE", clone / "NOTICE", base / BASELIBS_NOTICE]
        if arch in ACL_COPYRIGHT:
            texts += [base / ACL_COPYRIGHT[arch], LGPL_TEXT]
        for name, path in zip(travel(arch), texts):
            if not path.is_file():
                raise BuildFailed("the source of %s is not there" % name)
            shutil.copyfile(str(path), str(new / name))
        (new / SUMS).write_text(_sums(new, arch), encoding="ascii")
        if out.exists():
            shutil.rmtree(str(out))
        new.rename(out)
    return out


def build(clone: Path, arch: str, sdp: Optional[Path] = None) -> Path:
    import fcntl

    check()
    check_sdp(arch, sdp)
    check_clone(clone)
    done = built(arch) if sdp is None else None
    if done is not None:
        return done
    bazel = _bazel()
    lock = os.open(str(clone), os.O_RDONLY)
    package = clone / PACKAGE
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)           # the clean-up below is armed only once this build holds the lock
        try:
            if sdp is not None:                    # an older SDP's set must not stand for this build when it fails
                shutil.rmtree(str(out_dir(arch)), ignore_errors=True)
            if package.exists():                   # a build that was killed left it
                shutil.rmtree(str(package))
            package.mkdir()
            for name in STAGED:
                shutil.copyfile(str(HERE / name), str(package / ("BUILD" if name == "BUILD.overlay" else name)))
            argv = ["nice", "-n", "19", bazel, "--nohome_rc", "--nosystem_rc", "--max_idle_secs=600", "build", *FLAGS, *CONFIG[arch],
                    *(["--override_repository=%s=%s" % (SDP_REPOSITORY, sdp)] if sdp is not None else []),
                    "--jobs=%d" % JOBS, NO_REPORT, "--color=no", "--curses=no", "--show_progress_rate_limit=60",
                    *("//%s:%s" % (PACKAGE, name) for name in RESULTS)]
            if subprocess.run(argv, cwd=str(clone), env=bazel_env()).returncode != 0:
                raise BuildFailed("bazel failed")
            return _store(clone, arch)
        finally:
            shutil.rmtree(str(package), ignore_errors=True)
    finally:
        os.close(lock)


def sources() -> Dict[str, str]:
    return {name: sha256(HERE / name) for name in STAGED}


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="build_score.py", description="build libcl_score.so and cl-gw")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("check")
    sub.add_parser("sources")
    b = sub.add_parser("build")
    b.add_argument("--clone", required=True, type=Path)
    b.add_argument("--arch", default="amd64", choices=sorted(MACHINE))
    b.add_argument("--sdp", type=Path)
    a = parser.parse_args(argv)
    try:
        if a.command == "build":
            print("build_score: %s" % build(a.clone.resolve(), a.arch, a.sdp and a.sdp.resolve()))
            return 0
        check()
        lines: List[str] = ["pin %s" % PIN]
        if a.command == "sources":
            lines += ["%s  %s" % (digest, name) for name, digest in sources().items()]
        lines += ["sources digest %s" % sources_digest(), *("results %s" % out_dir(arch) for arch in MACHINE)]
        print("\n".join(lines))
        return 0
    except ScoreError as err:
        print("build_score: %s" % err, file=sys.stderr)
        return 2
    except BuildFailed as err:
        print("build_score: %s" % err, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
