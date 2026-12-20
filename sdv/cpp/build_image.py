#!/usr/bin/env python3
"""build_image.py -- the C++ base's toolchain build image, sdv-cppbuild, and the binaries built in it (sdv/cpp; the
cpp-rewrite plan's CPP-0, its steps 4 and 5).

The cpp-rewrite plan, sections 2, 3 and 6 (the project's local design notes; not in this tree). Run in WSL, from the repo
root, where Docker Engine runs:

    python3 sdv/cpp/build_image.py probe --arch A                    the base's toolchain, read in a container of it
    python3 sdv/cpp/build_image.py build-image --arch A --debs DIR   the toolchain build image of the arch
    python3 sdv/cpp/build_image.py pin --arch A --image ID           images.json's cppbuild member and labels of the arch
    python3 sdv/cpp/build_image.py build --arch A --image ID [--targets T,T] [--extract] [--twice] [--unpinned]
                                                                     sdvcpp and its binaries, built in that image
    python3 sdv/cpp/build_image.py sources [--target T]              each target's sources_sha256

THE BASE. Autoware's Jazzy 2.1.0 image (images.json's autoware2 entry) by the arch's manifest digest, which must already
be in the image store as linux/A; absent, or of another platform, it is refused and nothing is pulled. The Dockerfile's
FROM lines must be the two arch stages by images.json's manifest digests and the image's stage FROM base-${TARGETARCH},
and no other line may name an image (sdv/carlaif/build_image.py's reading, loaded by its file). The store is read through
the index digest with --platform: under the containerd store an amd64 member pulled with its index has no record of its
own, and the member's ID must be the pinned manifest digest.

THE PROBE. In a container of the base by its index reference (--rm --pull=never --network=none --platform linux/A, the base's own
entrypoint replaced by /bin/bash, which only reads): g++'s first line, CMake's and OpenSSL's versions. They must be
TOOLCHAIN's: build-image runs the probe first and refuses another toolchain, and gives the three as labels.

THE IMAGE (step 4). The .debs directory is an argument and never a directory of the repo. Its SHA256SUMS must hash to the
arch's pinned DEBS_SHA256 and list exactly the fifteen packages of DEB_SET at their versions, for the arch, each file
present and hashing to its line, no other .deb in the directory: all of it checked before any build. The context is
staged outside the repo (under ~/sdv-cache/cppbuild-image/, SDV_CACHE moves the root; removed after the build): the
Dockerfile and debs/, each staged file hashed again against its source. The build is `docker build -q --provenance=false
--sbom=false --pull=false --network=none --platform linux/A` with the labels as build arguments, tagged TAGS[A], the
package's own tag (never pushed). `--pull=false` does not keep docker build from fetching an absent FROM and
`--network=none` governs RUN only, so the base is checked in the store (check_base) before the build is called. The built
image's labels and entrypoint are checked. arm64 builds under QEMU's binfmt in WSL (slow): run it in the background and
wait for its record.

THE PIN. `pin --arch A --image ID`: {A: {"id", "config_digest", "tag"}, "labels": {A: {...}}} for images.json's cppbuild
entry, the config proved from the image's save stream (sdv/arm64/a64scan.py's saved_image, loaded by its file: the
manifest against the ID, the config against its digest) and refused unless its labels are this script's for the arch,
its platform linux/A and its entrypoint /bin/bash.

THE BUILD (step 5). The image runs by its ID, which must be images.json's cppbuild.<arch>.id (whose labels pin checked,
and which the ID, a digest of the config, fixes); --unpinned takes another local image of the arch by its ID, for a new
image before its pin, and the record says "pinned": false. It runs --rm --pull=never --network=none --platform linux/A,
--user the caller's uid and gid, the project's sources staged outside the repo and mounted read-only at /src, an output
directory at /out. --targets builds and checks only the targets named (default all; CMake defines only the targets given
a digest, and CMakeLists.txt is in every digest, so every target's moves when it does). The
build script (BUILD_SH) checks each target's sources digest against the one given, configures and builds the CMake
project (CMAKE_BUILD_TYPE unset: the flags are the project's own), runs sdvcpp_selftest when it is among the targets
built, and only then copies each target
and its -test variant (the virtual clock linked in place of the real one) to /out with its link map, `readelf -d -V
--wide` and the binary's own --sources. Each binary must print its target's digest, need only libc and the loader with
no GLIBC_ version above 2.39 (check_elf), and the two link maps of a target may differ only in the clock object
(check_link_maps). --extract puts the arch's binaries and maps in ~/.cache/sdvcpp/<arch>/<target>/<sources_sha256>/
(SDVCPP_CACHE moves the root), through a directory of its own renamed into place; the arm64 ones are kept beside them for
the deploy set; the build runs the arm64 self-test and each arm64 binary's --sources once under QEMU's user emulation,
and nothing runs them on arm64 hardware here. --twice builds twice in fresh containers and compares every binary's sha256:
the record says whether they matched (CPP.O4).

THE TARGETS. CPP-0's two, sdvcpp_selftest and sdvcpp_vectors, each from src/<target>.cpp; then each package's: a
directory sdv/cpp/<pkg>/ (any but lib, proto and src) holds targets.json, {"targets": [names]}, and targets.cmake, which
defines them by CMakeLists.txt's sdvcpp_target (discover_targets; the contract is the README's). A target's sources
digest is sha256sum's lines over CMakeLists.txt, every file under lib/ and the protos, and its own: src/<target>.cpp, or
every regular file under its package directory, so a package's targets share one digest and a package moves no other
target's. A link, an empty package directory, one without targets.json or targets.cmake, a name off [a-z0-9_-]+ or
reserved (RESERVED_NAMES, a leading '-', a -test or _main ending), a name twice in the tree, a file name with a
control character or a backslash or not UTF-8, and a generated file (__pycache__, .pyc, .pyo) are refused by name. A
targets.cmake may hold only the sdvcpp_target calls of its targets.json's names, nothing after a call on its line, each
source a file of the package directory with a suffix of SOURCE_SUFFIXES (_check_fragment). An #include, #include_next
or #import with a .. part or an absolute path on one line of a C or C++ file (a suffix of CXX_SUFFIXES) is refused, %:
for #, a byte order mark, blanks and /* */ comments before and after the # and any line end (LF, CR LF, CR) included
(_check_includes); a directive the check cannot see (for example a line splice, an included file of another suffix, an
inline .incbin) is not, so a package keeps its sources and headers inside its directory by the contract. Each target's
main answers --sources itself (the README's contract): the build runs every binary so and refuses another answer.

THE BINARIES' PIN. images.json's cppbuild.binaries holds, per arch and target, the sources_sha256 and the deployed
binary's sha256 a reproducible build (--twice) of this tree printed: the deploy set's manifest takes the arm64 ones, the
board day checks the copied binary against them, and the tests hold the cached binaries of this tree to them; its keys
are exactly the tree's targets. A change under sdv/cpp (a target's sources) means a rebuild of both arches and a new
pin; a package adds its own keys and changes no other.

It prints one JSON record. Image IDs and the binaries' digests go into the package's notes and images.json by hand; this
script edits no file of the tree. Standard library only (and the two files it loads).

Does not demonstrate: that the binaries run on the Orin (the board proof is the next board day's); that an arm64 binary
built under QEMU equals one built on the metal; anything about the speed of any binary.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import re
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
CARLAIF_BUILD = REPO / "sdv" / "carlaif" / "build_image.py"
A64SCAN_FILE = REPO / "sdv" / "arm64" / "a64scan.py"
DOCKERFILE = HERE / "Dockerfile.build"

ARCHES = ("amd64", "arm64")
BASE_REPO = "ghcr.io/autowarefoundation/autoware"
BASE_ENTRY = "autoware2"                    # images.json's entry of the base: Autoware 2.1.0
TAGS = {"amd64": "sdv-cppbuild:amd64", "arm64": "sdv-cppbuild:arm64"}
ENTRYPOINT = ["/bin/bash"]
LABEL_KEYS = ("sdv.cppbuild.base_digest", "sdv.cppbuild.debs_sha256", "sdv.cppbuild.snapshot", "sdv.cppbuild.protoc",
              "sdv.cppbuild.grpc", "sdv.cppbuild.gxx", "sdv.cppbuild.cmake", "sdv.cppbuild.openssl", "sdv.cppbuild.arch")
BUILD_ARGS = ("SDV_BASE_DIGEST", "SDV_DEBS_SHA256", "SDV_SNAPSHOT", "SDV_PROTOC", "SDV_GRPC", "SDV_GXX", "SDV_CMAKE",
              "SDV_OPENSSL")                # LABEL_KEYS but the arch, in order (the arch is the build's TARGETARCH)
PROTOC = "3.21.12"
GRPC = "1.51.1"
# The base's own toolchain, the same on both arches (the plan's step 2): the probe must read exactly these.
TOOLCHAIN = {"gxx": "g++ (Ubuntu 13.3.0-6ubuntu2~24.04.1) 13.3.0", "cmake": "3.28.3", "openssl": "3.0.13"}
SNAPSHOT = "20261201T000000Z"               # the one Ubuntu snapshot every .deb comes from (CPP.O2)
# The fifteen packages of the .debs directory, at their snapshot versions (the plan's step 3).
DEB_SET: List[Tuple[str, str]] = [
    ("libgrpc++-dev", "1.51.1-4.1build5"), ("libgrpc-dev", "1.51.1-4.1build5"), ("libgrpc++1.51t64", "1.51.1-4.1build5"),
    ("libgrpc29t64", "1.51.1-4.1build5"), ("protobuf-compiler-grpc", "1.51.1-4.1build5"),
    ("libprotobuf-dev", "3.21.12-8.2ubuntu0.4"), ("libprotobuf-lite32t64", "3.21.12-8.2ubuntu0.4"),
    ("libprotoc32t64", "3.21.12-8.2ubuntu0.4"), ("protobuf-compiler", "3.21.12-8.2ubuntu0.4"),
    ("libabsl-dev", "20220623.1-3.1ubuntu3.2"), ("libabsl20220623t64", "20220623.1-3.1ubuntu3.2"),
    ("libre2-dev", "20230301-3build1"), ("libre2-10", "20230301-3build1"),
    ("libc-ares-dev", "1.27.0-1.0ubuntu1.1"), ("libcares2", "1.27.0-1.0ubuntu1.1"),
]
# sha256 of each arch's SHA256SUMS (the plan's step 3): the file the .debs are checked against.
DEBS_SHA256 = {"amd64": "dc2f91c827cdc8310f6755bd765c00d7edb1425f65dc926abede6c1fd323847b",
               "arm64": "f3dbe095b0051b2dfe6fe2f43d59ff4b7b2076595aaace3b130f4102d2e1328e"}
# CPP-0's own targets, each from src/<target>.cpp. Every other target is a package's: sdv/cpp/<pkg>/ holds targets.json,
# {"targets": [names]}, and targets.cmake, which defines them through CMakeLists.txt's sdvcpp_target (discover_targets).
CPP0_TARGETS = ("sdvcpp_selftest", "sdvcpp_vectors")
CPP0_DIR = "src"
RESERVED_DIRS = ("lib", "proto", "src")     # the common set's and CPP-0's directories: never a package's
NAME_RE = re.compile(r"[a-z0-9_-]+")        # a target's and a package directory's name, whole
# Names a package target may not take: CMakeLists.txt's own targets, the build directory's gen and proto, the names CMake
# keeps for itself (CMP0037) or its generators make; and sdvcpp_target derives <t>-test and <t>_main from each name, so a
# name may not end in either (nor start with '-', which --targets could not take).
RESERVED_NAMES = ("sdvcpp", "sdvcpp_proto", "sdvcpp_clock_real", "sdvcpp_clock_virtual", "gen", "proto", "all", "clean",
                  "depend", "edit_cache", "help", "install", "list_install_components", "package", "package_source",
                  "preinstall", "rebuild_cache", "test")
PACKAGE_FILES = ("targets.json", "targets.cmake")
FRAGMENT_CALL_RE = re.compile(r"sdvcpp_target\(([^()]*)\)")
FRAGMENT_WS = " \t\n"
FRAGMENT_EOL_RE = re.compile(r"[ \t]*(?:\n|\Z)")    # what may follow a call on its line: CMake wants a line end there
PATH_PART_RE = re.compile(r"[A-Za-z0-9_.+-]+")
# The suffixes the #include check reads, matched exactly (case counts; _suffix): CMake 3.28's C++ source suffixes with
# CXX the project's only language (the toolchain's CMAKE_CXX_SOURCE_FILE_EXTENSIONS), C's .c, and the header suffixes.
# A fragment's SOURCES entry of any other suffix is refused (_check_fragment).
CXX_SUFFIXES = (".C", ".M", ".c++", ".cc", ".cpp", ".cxx", ".m", ".mm", ".mpp", ".CPP", ".ixx", ".cppm", ".ccm", ".cxxm", ".c++m",
                ".c", ".h", ".H", ".hh", ".hpp", ".HPP", ".hxx", ".h++", ".inc", ".inl", ".ipp", ".tcc", ".tpp")
# A SOURCES entry's suffixes: CXX_SUFFIXES but .c, which the CXX-only project would leave uncompiled without a word.
SOURCE_SUFFIXES = tuple(s for s in CXX_SUFFIXES if s != ".c")
# A directive on one line as GCC reads it: a byte order mark (the text is read as Latin-1), blanks (space, tab, form
# feed, vertical tab) and /* */ comments before the # or its digraph %: and between it and include, include_next or
# import. _check_includes ends lines at LF, CR LF and CR alike.
INCLUDE_RE = re.compile(r"^(?:\xef\xbb\xbf)?(?:[ \t\f\v]|/\*(?:[^*\n]|\*(?!/))*\*/)*(?:#|%:)"
                        r"(?:[\t\f\v ]|/\*(?:[^*\n]|\*(?!/))*\*/)*(?:include(?:_next)?|import)\b[ \t]*(.*)$", re.M)
GENERATED = "is generated: remove it (every file there is a source)"
LOADERS = {"amd64": "ld-linux-x86-64.so.2", "arm64": "ld-linux-aarch64.so.1"}
GLIBC_MAX = (2, 39)                         # Ubuntu 24.04's glibc, the Orin's R39 and WSL's: no symbol version above it
COMMON_FILES = ("CMakeLists.txt",)
COMMON_DIRS = ("lib",)
PROTO_DIR = "proto"
STAGE_CACHE = Path(os.environ.get("SDV_CACHE", "~/sdv-cache")).expanduser()
CACHE = Path(os.environ.get("SDVCPP_CACHE", "~/.cache/sdvcpp")).expanduser()
PROBE_SH = r"""
g++ --version | head -1
cmake --version | head -1
openssl version
"""
# The build in a container of the build image. SDVCPP_TARGETS, SDVCPP_DIGESTS and SDVCPP_PKGS name each target, the
# digest build_image.py computed and the directory under sdv/cpp holding the target's own sources (src for CPP-0's two,
# where its own source is src/<t>.cpp; a package directory, where it is every regular file under it). The script
# refuses what discover_targets refuses that a staged tree can show (a link, a name off the pattern, a name twice, a
# package directory without its two files), computes each digest again from /src by the same rule (the names
# NUL-separated, so a space is a space) and stops on a difference, all with exit 3. Only the targets named are
# configured (CMake defines no target without its SDVCPP_SOURCES_<t>), and the self-test runs when sdvcpp_selftest is
# among them, after the build and before anything reaches /out, under set -e: a failing self-test leaves no binary.
BUILD_SH = r"""set -euo pipefail
cd /src
B=/tmp/sdvcpp-build
IFS=, read -r -a T <<< "$SDVCPP_TARGETS"
IFS=, read -r -a D <<< "$SDVCPP_DIGESTS"
IFS=, read -r -a P <<< "$SDVCPP_PKGS"
[ "${#T[@]}" -eq "${#D[@]}" ] && [ "${#T[@]}" -eq "${#P[@]}" ] \
  || { echo "targets, digests and package directories do not pair" >&2; exit 3; }
L=$(find sdv/cpp -type l -print -quit)
[ -z "$L" ] || { echo "a symbolic link in the sources: $L" >&2; exit 3; }
DEFS=()
SEEN=,
for i in "${!T[@]}"; do
  t=${T[$i]}
  p=${P[$i]}
  [[ "$t" =~ ^[a-z0-9_-]+$ ]] || { echo "target name $t is not [a-z0-9_-]+" >&2; exit 3; }
  [[ "$p" =~ ^[a-z0-9_-]+$ ]] || { echo "package directory $p is not [a-z0-9_-]+" >&2; exit 3; }
  case "$SEEN" in *",$t,"*) echo "target $t is named twice" >&2; exit 3 ;; esac
  SEEN="$SEEN$t,"
  if [ "$p" != src ] && ! { [ -f "sdv/cpp/$p/targets.json" ] && [ -f "sdv/cpp/$p/targets.cmake" ]; }; then
    echo "sdv/cpp/$p holds no targets.json or no targets.cmake" >&2; exit 3
  fi
  got=$( { printf '%s\0' sdv/cpp/CMakeLists.txt; find sdv/cpp/lib -type f -print0
           find sdv/cpp/proto -maxdepth 1 -type f -name '*.proto' -print0
           if [ "$p" = src ]; then printf '%s\0' "sdv/cpp/src/$t.cpp"; else find "sdv/cpp/$p" -type f -print0; fi; } \
         | LC_ALL=C sort -z | xargs -0 sha256sum -- | sha256sum | cut -d' ' -f1 ) \
    || { echo "sources of $t: unreadable" >&2; exit 3; }
  [ "$got" = "${D[$i]}" ] || { echo "sources of $t: $got, not ${D[$i]}" >&2; exit 3; }
  DEFS+=("-DSDVCPP_SOURCES_$t=${D[$i]}")
done
cmake -S /src/sdv/cpp -B "$B" "${DEFS[@]}" > "$B.configure.log" 2>&1 || { cat "$B.configure.log" >&2; exit 4; }
cmake --build "$B" -j "$(nproc)"
case ",$SDVCPP_TARGETS," in *,sdvcpp_selftest,*) "$B/sdvcpp_selftest" ;; esac
for t in "${T[@]}"; do
  for v in "$t" "$t-test"; do
    cp "$B/$v" "/out/$v"
    cp "$B/$v.map" "/out/$v.map"
    readelf -d -V --wide "$B/$v" > "/out/$v.readelf"
    "$B/$v" --sources > "/out/$v.sources"
  done
done
"""


class BuildError(RuntimeError):
    pass


def sha256_file(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _by_file(key: str, path: Path) -> Any:
    if key in sys.modules:
        return sys.modules[key]
    spec = importlib.util.spec_from_file_location(key, str(path))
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


def _carlaif() -> Any:
    return _by_file("_sdv_carlaif_build_for_cpp", CARLAIF_BUILD)


def _a64scan() -> Any:
    return _by_file("_sdv_a64scan_for_cpp", A64SCAN_FILE)


def _arch(arch: str) -> str:
    if arch not in ARCHES:
        raise BuildError("the arch is amd64 or arm64, not %r" % arch)
    return arch


def load_images() -> Dict[str, Any]:
    return json.loads(IMAGES_FILE.read_text(encoding="utf-8"))


# --- the sources ----------------------------------------------------------------------------------------------------

def _rel(p: Path) -> str:
    """A path of the tree by its tree path (sdv/cpp/...); any other path as it is."""
    try:
        return p.relative_to(REPO).as_posix()
    except ValueError:
        return str(p)


def _regular(p: Path) -> Path:
    if p.is_symlink() or not p.is_file():
        raise BuildError("%s is not a regular file" % _rel(p))
    return p


def _tree_files(root: Path) -> Dict[str, Path]:
    """Every regular file under root by tree path; a link, a fifo or any other non-regular entry is refused, and so is a
    name with a control character or a backslash (sha256sum escapes those, so the build script's lines would differ)."""
    out: Dict[str, Path] = {}
    for p in sorted(root.rglob("*")):
        if p.is_symlink() or not (p.is_file() or p.is_dir()):
            raise BuildError("%s is not a regular file" % _rel(p))
        if any(ord(c) < 0x20 or c in "\x7f\\" for c in p.name):
            raise BuildError("%r under %s: a file name with a control character or a backslash" % (p.name, _rel(root)))
        try:
            p.name.encode("utf-8")
        except UnicodeEncodeError:
            raise BuildError("%r under %s: a file name that is not UTF-8" % (p.name, _rel(root))) from None
        if p.name == "__pycache__" or p.suffix in (".pyc", ".pyo"):
            raise BuildError("%s %s" % (_rel(p), GENERATED))
        if p.is_file():
            out[_rel(p)] = p
    return out


def _suffix(name: str) -> str:
    """A file name's last suffix as CMake reads it, from its last '.' ('' when it has none)."""
    return name[name.rfind("."):] if "." in name else ""


def _check_fragment(d: Path, names: List[str], files: Dict[str, Path]) -> None:
    """A package's targets.cmake: blank lines, whole-line # comments and sdvcpp_target(<t> SOURCES <file>...) calls only
    (a call may span lines, and nothing follows one on its line), one for each name of targets.json and no other; each
    <file> a relative path with no . or .. part, no $, quote or other character outside [A-Za-z0-9_.+-] in a name,
    naming a regular file of the package directory whose suffix is one of SOURCE_SUFFIXES (CXX_SUFFIXES but .c, which
    CMake does not compile here), all of which the #include check reads. So a fragment sets no variable
    (PARENT_SCOPE and CACHE included), no property and touches no other target, and every source a target names is a
    file of its directory, in its digest. Refused by the file's name and line otherwise."""
    rel = _rel(d / "targets.cmake")
    try:
        text = (d / "targets.cmake").read_bytes().decode("utf-8")      # as it is: a carriage return is refused
    except UnicodeDecodeError:
        raise BuildError("%s is not UTF-8" % rel) from None
    body = "\n".join("" if re.match(r"[ \t]*#(?!\[)", ln) else ln for ln in text.split("\n"))
    defined: List[str] = []
    pos = 0
    while True:
        while pos < len(body) and body[pos] in FRAGMENT_WS:
            pos += 1
        if pos == len(body):
            break
        line = body.count("\n", 0, pos) + 1
        m = FRAGMENT_CALL_RE.match(body, pos)
        words = [w for w in re.split(r"[ \t\n]+", m.group(1)) if w] if m is not None else []
        if m is None or len(words) < 3 or words[1] != "SOURCES" or not NAME_RE.fullmatch(words[0]):
            raise BuildError("%s line %d: a package's fragment holds sdvcpp_target(<t> SOURCES <file>...) calls, blank "
                             "lines and whole-line # comments only" % (rel, line))
        if words[0] in defined:
            raise BuildError("%s line %d: target %r is defined twice" % (rel, line, words[0]))
        defined.append(words[0])
        for s in words[2:]:
            if any(p in (".", "..") or not PATH_PART_RE.fullmatch(p) for p in s.split("/")):
                raise BuildError("%s line %d: source %r is not a path inside the package directory (relative, no . or .. "
                                 "part, each name in [A-Za-z0-9_.+-])" % (rel, line, s))
            if _rel(d / s) not in files:
                raise BuildError("%s line %d: source %r is no regular file of %s" % (rel, line, s, _rel(d)))
            if _suffix(s.rsplit("/", 1)[-1]) not in SOURCE_SUFFIXES:
                raise BuildError("%s line %d: source %r is not a C++ source or header (its suffix is not one of "
                                 "SOURCE_SUFFIXES: CMake compiles no .c here, and the #include check reads no other)"
                                 % (rel, line, s))
        pos = m.end()
        if FRAGMENT_EOL_RE.match(body, pos) is None:
            raise BuildError("%s line %d: a package's fragment holds sdvcpp_target(<t> SOURCES <file>...) calls, blank "
                             "lines and whole-line # comments only, nothing after a call on its line"
                             % (rel, body.count("\n", 0, pos) + 1))
    if sorted(defined) != sorted(names):
        raise BuildError("%s defines %s, not the targets its targets.json names, %s" % (rel, defined, names))


def _check_includes(d: Path, files: Dict[str, Path]) -> None:
    """Every #include of a package's C and C++ files (a suffix of CXX_SUFFIXES) names a file in quotes or angle
    brackets, with no .. part and not absolute (lib/include's <sdvcpp/...> and the system's stay open). It reads a
    directive on one line, as INCLUDE_RE says: one it cannot see (for example a line splice, an included file of
    another suffix, an inline .incbin) is not refused, so a package keeps its sources and headers inside its directory
    by the contract."""
    for rel, p in files.items():
        if _suffix(p.name) not in CXX_SUFFIXES:
            continue
        text = p.read_bytes().decode("latin-1").replace("\r\n", "\n").replace("\r", "\n")
        for m in INCLUDE_RE.finditer(text):
            line = text.count("\n", 0, m.start()) + 1
            arg = re.match(r'"([^"]*)"|<([^>]*)>', m.group(1))
            path = "" if arg is None else (arg.group(1) if arg.group(1) is not None else arg.group(2))
            if arg is None or not path or path.startswith("/") or "\\" in path or ".." in path.split("/"):
                raise BuildError("%s line %d: an #include must name a file in quotes or angle brackets inside the package "
                                 "directory or lib/include (no .. part, not absolute): %r" % (rel, line, m.group(0).strip()))


def _no_repeated_key(pairs: List[Tuple[str, Any]]) -> Dict[str, Any]:
    """json.loads' object_pairs_hook: a repeated key is refused, where json keeps the last one."""
    out: Dict[str, Any] = {}
    for k, v in pairs:
        if k in out:
            raise ValueError("a repeated key %r" % k)
        out[k] = v
    return out


def _package_targets(d: Path) -> List[str]:
    """The targets a package directory's targets.json names, after its two files, its file names, its fragment and its
    #include lines are checked."""
    rel = _rel(d)
    if not NAME_RE.fullmatch(d.name):
        raise BuildError("the package directory %r under sdv/cpp is not [a-z0-9_-]+" % d.name)
    if not any(d.iterdir()):
        raise BuildError("%s is an empty package directory" % rel)
    for name in PACKAGE_FILES:
        if not (d / name).is_symlink() and not (d / name).exists():
            raise BuildError("%s holds no %s" % (rel, name))
        _regular(d / name)
    files = _tree_files(d)
    try:
        doc = json.loads((d / "targets.json").read_text(encoding="utf-8"), object_pairs_hook=_no_repeated_key)
    except (ValueError, UnicodeDecodeError, RecursionError):
        doc = None
    names = doc.get("targets") if isinstance(doc, dict) and set(doc) == {"targets"} else None
    if not isinstance(names, list) or not names or not all(isinstance(n, str) for n in names):
        raise BuildError('%s/targets.json is not {"targets": [names]}, a list of one or more names' % rel)
    for n in names:
        if not NAME_RE.fullmatch(n):
            raise BuildError("target name %r in %s/targets.json is not [a-z0-9_-]+" % (n, rel))
        if n in RESERVED_NAMES or n.startswith("-") or n.endswith(("-test", "_main")):
            raise BuildError("target name %r in %s/targets.json is reserved: not %s, nor a name that starts with '-' or "
                             "ends in -test or _main (sdvcpp_target derives <t>-test and <t>_main)"
                             % (n, rel, ", ".join(RESERVED_NAMES)))
        if names.count(n) > 1:
            raise BuildError("target %r is named twice: in %s/targets.json" % (n, rel))
    _check_fragment(d, names, files)
    _check_includes(d, files)
    return names


def discover_targets() -> Dict[str, str]:
    """Every target of the tree in build order, each with the directory under sdv/cpp holding its own sources: CPP-0's
    two (src), then each package directory's, the directories in sorted order and each one's targets as its targets.json
    lists them. A package directory is any directory under sdv/cpp but lib, proto and src; a link there, a directory
    that breaks a rule of _package_targets and a target named twice in the tree are refused by name."""
    out: Dict[str, str] = {t: CPP0_DIR for t in CPP0_TARGETS}
    for d in sorted(HERE.iterdir()):
        if d.is_symlink():
            raise BuildError("%s is a symbolic link" % _rel(d))
        if not d.is_dir() or d.name in RESERVED_DIRS:
            continue
        if d.name == "__pycache__":
            raise BuildError("%s %s" % (_rel(d), GENERATED))
        for t in _package_targets(d):
            if t in out:
                raise BuildError("target %r is named twice: in sdv/cpp/%s and sdv/cpp/%s" % (t, out[t], d.name))
            out[t] = d.name
    return out


def project_sources(target: str) -> Dict[str, Path]:
    """The files a target is built from, by tree path, in path order: CMakeLists.txt, every file under lib/, the protos,
    and the target's own: src/<target>.cpp for CPP-0's two, every regular file under sdv/cpp/<pkg>/ for a package's
    (targets.json and targets.cmake among them). Not the Dockerfile, not this script: they make the image, not the
    binary."""
    targets = discover_targets()
    if target not in targets:
        raise BuildError("no target %r: the targets are %s" % (target, ", ".join(targets)))
    out: Dict[str, Path] = {}
    for name in COMMON_FILES:
        out["sdv/cpp/" + name] = _regular(HERE / name)
    for d in COMMON_DIRS:
        out.update(_tree_files(HERE / d))
    for p in sorted((HERE / PROTO_DIR).glob("*.proto")):
        out[_rel(p)] = _regular(p)
    own = targets[target]
    if own == CPP0_DIR:
        out["sdv/cpp/src/%s.cpp" % target] = _regular(HERE / CPP0_DIR / ("%s.cpp" % target))
    else:
        out.update(_tree_files(HERE / own))
    return dict(sorted(out.items()))


def sources_sha256(target: str) -> str:
    """sha256 of `<sha256>  <path>\\n` for each of the target's files in path order (sha256sum's lines): compiled into the
    binary (--sources) and naming its cache directory."""
    lines = "".join("%s  %s\n" % (sha256_file(src), rel) for rel, src in project_sources(target).items())
    return hashlib.sha256(lines.encode("utf-8")).hexdigest()


# --- the Dockerfile and the .debs ----------------------------------------------------------------------------------------

def check_dockerfile(images: Dict[str, Any]) -> Dict[str, str]:
    """The Dockerfile's three FROM lines (each arch's stage by images.json's manifest digest, the image's stage FROM
    base-${TARGETARCH}) and no other image named. Returns each arch's base reference."""
    cb = _carlaif()
    want = {a: "%s@%s" % (BASE_REPO, images[BASE_ENTRY][a]["manifest_digest"]) for a in ARCHES}
    text = DOCKERFILE.read_text(encoding="utf-8")
    froms = [(m.group(1) or "").strip() for m in (cb.FROM_RE.match(ln) for ln in text.splitlines()) if m is not None]
    expect = ["%s AS base-amd64" % want["amd64"], "%s AS base-arm64" % want["arm64"], "base-${TARGETARCH}"]
    if froms != expect:
        raise BuildError("the Dockerfile's FROM lines are %s, not %s (images.json's %s manifest digests)" % (froms, expect, BASE_ENTRY))
    others = cb.other_images(text)
    if others:
        raise BuildError("the Dockerfile names another image beside its FROM lines: %s" % "; ".join(others))
    return want


def _inside_repo(p: Path) -> bool:
    try:
        p.resolve().relative_to(REPO)
        return True
    except ValueError:
        return False


def check_debs(debs: Path, arch: str) -> List[str]:
    """The .debs directory of the arch: outside the repo; its SHA256SUMS the pinned one (when DEBS_SHA256 names one for
    the arch); exactly DEB_SET's fifteen files for the arch listed, present and hashing to their lines; no other .deb (a file
    of another name, a note beside them, is neither checked nor staged). Returns the .deb file names."""
    arch = _arch(arch)
    debs = Path(debs)
    if _inside_repo(debs):
        raise BuildError("the .debs directory %s is inside the repo: the .debs are kept outside it" % debs)
    sums = debs / "SHA256SUMS"
    if sums.is_symlink() or not sums.is_file():
        raise BuildError("%s has no SHA256SUMS" % debs)
    pinned = DEBS_SHA256.get(arch)
    if pinned is not None and sha256_file(sums) != pinned:
        raise BuildError("%s's SHA256SUMS is not the pinned one for %s (sha256 %s, pinned %s)" % (debs, arch, sha256_file(sums), pinned))
    want = {"%s_%s_%s.deb" % (n, v, arch) for n, v in DEB_SET}
    listed: Dict[str, str] = {}
    for ln in sums.read_text(encoding="utf-8").splitlines():
        m = re.fullmatch(r"([0-9a-f]{64})  ([A-Za-z0-9.+~_-]+\.deb)", ln)
        if m is None:
            raise BuildError("SHA256SUMS holds a line that is not `<sha256>  <file>.deb`: %r" % ln[:120])
        if m.group(2) in listed:
            raise BuildError("SHA256SUMS lists %s twice" % m.group(2))
        listed[m.group(2)] = m.group(1)
    extra = sorted(set(listed) - want)
    missing = sorted(want - set(listed))
    if extra or missing:
        raise BuildError("SHA256SUMS for %s lists %s more and %s missing" % (arch, extra, missing))
    present = sorted(p.name for p in debs.iterdir() if p.name.endswith(".deb"))    # notes beside them are not staged
    if sorted(present) != sorted(want):
        raise BuildError("%s holds %s beside the set and lacks %s" % (debs, sorted(set(present) - want), sorted(want - set(present))))
    for name, digest in listed.items():
        f = _regular(debs / name)
        if sha256_file(f) != digest:
            raise BuildError("%s does not hash to its SHA256SUMS line" % name)
    return sorted(listed)


# --- the readelf and link-map reads ---------------------------------------------------------------------------------------

NEEDED_RE = re.compile(r"\(NEEDED\)\s+Shared library: \[([^\]]+)\]")
GLIBC_RE = re.compile(r"Name: GLIBC_(\d+)\.(\d+)(?:\.(\d+))?\b")


def check_elf(text: str, arch: str) -> Dict[str, Any]:
    """`readelf -d -V --wide` of a binary: it needs glibc only (libc.so.6, at most libm.so.6, which libstdc++'s and
    Abseil's maths reach and which glibc ships beside libc, and the arch's loader), and no GLIBC_ symbol version above
    2.39. Returns {"needed": [...], "glibc_max": "X.Y"}."""
    arch = _arch(arch)
    if "Dynamic section" not in text:
        raise BuildError("readelf shows no dynamic section: not a dynamically linked binary of this build")
    needed = NEEDED_RE.findall(text)
    allowed = {"libc.so.6", "libm.so.6", LOADERS[arch]}
    other = [n for n in needed if n not in allowed]
    if other or "libc.so.6" not in needed:
        raise BuildError("the binary needs %s: only %s may be needed (the rest is linked statically)" % (needed, sorted(allowed)))
    versions = [(int(a), int(b)) + ((int(c),) if c else ()) for a, b, c in GLIBC_RE.findall(text)]
    if not versions:
        raise BuildError("readelf shows no GLIBC_ version: the glibc bound cannot be checked")
    top = max(versions)
    if top[:2] > GLIBC_MAX:
        raise BuildError("the binary needs GLIBC_%s, above %d.%d" % (".".join(str(x) for x in top), *GLIBC_MAX))
    return {"needed": needed, "glibc_max": ".".join(str(x) for x in top)}


MEMBER_RE = re.compile(r"^(\S+\.a)\((\S+)\)")
CLOCK_RE = re.compile(r"sdvcpp_clock_(real|virtual)\.dir/lib/clock_(real|virtual)\.cpp\.o")


def _map_reads(text: str) -> Tuple[List[str], List[str]]:
    loads = [ln.strip() for ln in text.splitlines() if ln.startswith("LOAD ")]
    members = sorted(m.group(0) for m in (MEMBER_RE.match(ln) for ln in text.splitlines()) if m is not None)
    return loads, members


def check_link_maps(deployed: str, test: str) -> None:
    """A target's two link maps: the same objects loaded and the same archive members pulled in, but that the deployed
    one links the real clock object and the -test one the virtual."""
    dl, dm = _map_reads(deployed)
    tl, tm = _map_reads(test)
    if not any(CLOCK_RE.search(x) and "real" in x for x in dl):
        raise BuildError("the deployed link map loads no real clock object")
    if not any(CLOCK_RE.search(x) and "virtual" in x for x in tl):
        raise BuildError("the -test link map loads no virtual clock object")
    norm = [CLOCK_RE.sub(lambda m: m.group(0).replace("virtual", "real"), x) for x in tl]   # the clock object's only
    if dl != norm or dm != tm:
        raise BuildError("the link maps differ beyond the clock object: loads %s against %s, members differ: %s"
                         % (dl, tl, sorted(set(dm) ^ set(tm))[:10]))


# --- docker ---------------------------------------------------------------------------------------------------------------

def docker(*args: str, timeout: float = 120) -> str:
    p = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout)
    if p.returncode != 0:
        raise BuildError("docker %s: exit %d: %s" % (" ".join(args[:2]), p.returncode, (p.stderr or p.stdout).strip()[-3000:]))
    return p.stdout.strip()


def present(ref: str, arch: str, what: str, want_id: Optional[str] = None) -> str:
    """The ID of ref's linux/arch member when the store holds it (and it is want_id, when given); refused else: nothing is
    pulled."""
    p = subprocess.run(["docker", "image", "inspect", "--format", "{{.Id}} {{.Os}}/{{.Architecture}}", "--platform", "linux/" + arch,
                        ref], capture_output=True, text=True, timeout=60)
    words = p.stdout.split() if p.returncode == 0 else []
    if len(words) != 2 or words[1] != "linux/" + arch or (want_id is not None and words[0] != want_id):
        raise BuildError("%s %s is not in the image store as linux/%s%s (read %r): nothing is pulled"
                         % (what, ref, arch, "" if want_id is None else " by " + want_id, " ".join(words)))
    return words[0]


def base_ref(images: Dict[str, Any]) -> str:
    """The base by its index digest: the containerd store answers for a member through its index (--platform)."""
    return "%s@%s" % (BASE_REPO, images[BASE_ENTRY]["index_digest"])


def check_base(arch: str, images: Dict[str, Any]) -> str:
    """The base's member of the arch in the store, by images.json's manifest digest; refused else."""
    return present(base_ref(images), arch, "the base", images[BASE_ENTRY][arch]["manifest_digest"])


def parse_probe(text: str) -> Dict[str, str]:
    lines = [ln.strip() for ln in text.strip().splitlines() if ln.strip()]
    m = re.match(r"OpenSSL (\S+)", lines[2]) if len(lines) == 3 else None
    if m is None or not lines[0].startswith("g++ ") or not lines[1].startswith("cmake version "):
        raise BuildError("the probe's output is not g++'s, cmake's and OpenSSL's versions: %r" % text[-500:])
    g = re.search(r"(\d+)\.\d+\.\d+\s*$", lines[0])
    if g is None or int(g.group(1)) < 11:
        raise BuildError("g++ %r: the shortest float formatting needs GCC 11 or later" % lines[0])
    return {"gxx": lines[0], "cmake": lines[1][len("cmake version "):], "openssl": m.group(1)}


def probe(arch: str, images: Dict[str, Any]) -> Dict[str, Any]:
    ref = base_ref(images)
    base_id = check_base(arch, images)
    out = docker("run", "--rm", "--pull=never", "--network=none", "--platform", "linux/" + arch, "--entrypoint", "/bin/bash",
                 ref, "-c", PROBE_SH, timeout=600)
    return {"base": ref, "base_id": base_id, "probe": parse_probe(out)}


def labels(arch: str, images: Dict[str, Any]) -> Dict[str, str]:
    return {"sdv.cppbuild.base_digest": images[BASE_ENTRY][arch]["manifest_digest"], "sdv.cppbuild.debs_sha256": DEBS_SHA256.get(arch, ""),
            "sdv.cppbuild.snapshot": SNAPSHOT, "sdv.cppbuild.protoc": PROTOC, "sdv.cppbuild.grpc": GRPC,
            "sdv.cppbuild.gxx": TOOLCHAIN["gxx"], "sdv.cppbuild.cmake": TOOLCHAIN["cmake"],
            "sdv.cppbuild.openssl": TOOLCHAIN["openssl"], "sdv.cppbuild.arch": arch}


def check_config(cfg: Dict[str, Any], lbl: Dict[str, str], what: str) -> None:
    got = {k: (cfg.get("Labels") or {}).get(k) for k in LABEL_KEYS}
    if got != lbl:
        raise BuildError("%s's labels are %s, not %s" % (what, got, lbl))
    if cfg.get("Entrypoint") != ENTRYPOINT:
        raise BuildError("%s's entrypoint is %r, not %r" % (what, cfg.get("Entrypoint"), ENTRYPOINT))


def build_image(arch: str, debs: Path) -> Dict[str, Any]:
    arch = _arch(arch)
    images = load_images()
    base = check_dockerfile(images)[arch]
    names = check_debs(debs, arch)
    check_base(arch, images)
    tool = probe(arch, images)["probe"]
    if tool != TOOLCHAIN:
        raise BuildError("the base's toolchain is %s, not %s" % (tool, TOOLCHAIN))
    lbl = labels(arch, images)
    if not lbl["sdv.cppbuild.debs_sha256"]:              # no pinned SHA256SUMS for the arch: the file's own (check_debs read it)
        lbl["sdv.cppbuild.debs_sha256"] = sha256_file(Path(debs) / "SHA256SUMS")
    STAGE_CACHE.mkdir(parents=True, exist_ok=True)
    ctx = Path(tempfile.mkdtemp(prefix="cppbuild-image-", dir=str(STAGE_CACHE)))
    try:
        if _inside_repo(ctx):
            raise BuildError("the context %s is inside the repo" % ctx)
        (ctx / "debs").mkdir()
        shutil.copyfile(DOCKERFILE, ctx / "Dockerfile")
        staged = {"Dockerfile": sha256_file(ctx / "Dockerfile")}
        for n in names + ["SHA256SUMS"]:
            shutil.copyfile(Path(debs) / n, ctx / "debs" / n)
            staged["debs/" + n] = sha256_file(ctx / "debs" / n)
            if staged["debs/" + n] != sha256_file(Path(debs) / n):
                raise BuildError("the staged %s differs from its source" % n)
        argv = ["build", "-q", "--provenance=false", "--sbom=false", "--pull=false", "--network=none", "--platform", "linux/" + arch]
        for key, arg in zip(LABEL_KEYS[:-1], BUILD_ARGS):
            argv += ["--build-arg", "%s=%s" % (arg, lbl[key])]
        argv += ["-t", TAGS[arch]]
        _carlaif().check_build_argv(argv)
        docker(*argv, str(ctx), timeout=4 * 3600)
    finally:
        shutil.rmtree(ctx, ignore_errors=True)
    iid = present(TAGS[arch], arch, "the built image")
    check_config(json.loads(docker("image", "inspect", "--format", "{{json .Config}}", iid)), lbl, "the built image")
    return {"arch": arch, "image": iid, "tag": TAGS[arch], "labels": lbl, "base": base, "argv": ["docker"] + argv + ["<context>"],
            "staged_sha256": staged, "toolchain": tool}


def saved_config(iid: str) -> Tuple[str, Dict[str, Any]]:
    """(config digest, config) of the manifest iid names, from a `docker save` stream read once and to its end, both
    hash-checked by a64scan.saved_image."""
    p = subprocess.Popen(["docker", "save", iid], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    assert p.stdout is not None and p.stderr is not None
    blobs: Dict[str, bytes] = {}
    try:
        try:
            with tarfile.open(fileobj=p.stdout, mode="r|") as tf:
                for m in tf:
                    if m.isreg() and m.name.startswith("blobs/sha256/") and m.size <= (4 << 20):
                        f = tf.extractfile(m)
                        if f is not None:
                            blobs["sha256:" + m.name.rsplit("/", 1)[1]] = f.read()
        except tarfile.TarError as exc:
            raise BuildError("docker save %s: not a tar stream (%s)" % (iid, exc)) from None
        for _chunk in iter(lambda: p.stdout.read(1 << 20), b""):    # type: ignore[union-attr]
            pass
    except BaseException:
        p.kill()
        raise
    finally:
        err = p.stderr.read().decode("utf-8", "replace")
        rc = p.wait(timeout=3600)
    if rc != 0:
        raise BuildError("docker save %s: exit %d: %s" % (iid, rc, err.strip()[-500:]))
    a64 = _a64scan()

    def get(digest: str) -> bytes:
        if digest not in blobs:
            raise a64.ScanError("the save stream has no blob %s" % digest)
        return blobs[digest]
    try:
        man, cfg = a64.saved_image(get, iid)
    except (a64.ScanError, ValueError, KeyError, TypeError) as exc:
        raise BuildError("the image %s: its config digest is not proved by its save stream: %s" % (iid, exc)) from None
    return str(man["config"]["digest"]), cfg


def pin(arch: str, iid: str) -> Dict[str, Any]:
    arch = _arch(arch)
    images = load_images()
    config_digest, saved = saved_config(iid)
    if (saved.get("os"), saved.get("architecture")) != ("linux", arch):
        raise BuildError("the image %s is %s/%s, not linux/%s" % (iid, saved.get("os"), saved.get("architecture"), arch))
    conf = saved.get("config") or {}
    check_config(conf, labels(arch, images), "the image %s" % iid)
    return {arch: {"id": iid, "config_digest": config_digest, "tag": TAGS[arch]}, "labels": {arch: labels(arch, images)}}


# --- the build ------------------------------------------------------------------------------------------------------------

def stage_sources(root: Path, targets: Sequence[str]) -> Dict[str, str]:
    """The named targets' files under root (root/sdv/cpp/...), each hashed again as staged."""
    out: Dict[str, str] = {}
    for t in targets:
        for rel, src in project_sources(t).items():
            if rel in out:
                continue
            dst = root / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dst)
            out[rel] = sha256_file(dst)
            if out[rel] != sha256_file(src):
                raise BuildError("the staged %s differs from its source" % rel)
    return out


def build_once(arch: str, iid: str, digests: Dict[str, str], work: Path, k: int) -> Tuple[Path, Dict[str, Any]]:
    """One build of the targets digests names, in a fresh container."""
    targets = list(digests)
    dirs = discover_targets()
    src = work / ("src%d" % k)
    out = work / ("out%d" % k)
    src.mkdir()
    out.mkdir()
    staged = stage_sources(src, targets)
    argv = ["run", "--rm", "--pull=never", "--network=none", "--platform", "linux/" + arch, "--user", "%d:%d" % (os.getuid(), os.getgid()),
            "-e", "SDVCPP_TARGETS=" + ",".join(targets), "-e", "SDVCPP_DIGESTS=" + ",".join(digests[t] for t in targets),
            "-e", "SDVCPP_PKGS=" + ",".join(dirs[t] for t in targets),
            "-v", "%s:/src:ro" % src, "-v", "%s:/out" % out, "--entrypoint", "/bin/bash", iid, "-c", BUILD_SH]
    docker(*argv, timeout=4 * 3600)
    rec: Dict[str, Any] = {}
    for t in targets:
        rec[t] = {"sources_sha256": digests[t], "elf": {}, "sha256": {}}
        for v in (t, t + "-test"):
            for suffix in ("", ".map", ".readelf", ".sources"):
                f = out / (v + suffix)
                if f.is_symlink() or not f.is_file():
                    raise BuildError("the build left no %s" % (v + suffix))
            said = (out / (v + ".sources")).read_text(encoding="utf-8").strip()
            if said != digests[t]:
                raise BuildError("%s --sources printed %r, not %s" % (v, said, digests[t]))
            rec[t]["elf"][v] = check_elf((out / (v + ".readelf")).read_text(encoding="utf-8", errors="replace"), arch)
            rec[t]["sha256"][v] = sha256_file(out / v)
        check_link_maps((out / (t + ".map")).read_text(encoding="utf-8", errors="replace"),
                        (out / (t + "-test.map")).read_text(encoding="utf-8", errors="replace"))
    return out, {"targets": rec, "staged": len(staged)}


def pinned_image(arch: str, images: Dict[str, Any]) -> Optional[str]:
    """images.json's cppbuild.<arch>.id, or None when the entry has no member of the arch."""
    member = (images.get("cppbuild") or {}).get(arch) or {}
    iid = member.get("id")
    return iid if isinstance(iid, str) else None


def check_targets(targets: Optional[Sequence[str]]) -> List[str]:
    """The targets named (all of the tree's when none), each once, in discover_targets' order."""
    known = list(discover_targets())
    if not targets:
        return known
    bad = sorted(set(targets) - set(known))
    if bad:
        raise BuildError("no target %s: the targets are %s" % (", ".join(bad), ", ".join(known)))
    return [t for t in known if t in targets]


def build(arch: str, iid: str, extract: bool, twice: bool, targets: Optional[Sequence[str]] = None,
          unpinned: bool = False) -> Dict[str, Any]:
    arch = _arch(arch)
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", iid):
        raise BuildError("the build image runs by its ID, sha256:<64 hex>, never by a tag")
    pinned = pinned_image(arch, load_images())
    if iid != pinned and not unpinned:
        raise BuildError("the build image %s is not images.json's cppbuild.%s.id (%s): give --unpinned to build in another "
                         "image, and the record says so" % (iid, arch, pinned))
    present(iid, arch, "the build image")
    names = check_targets(targets)
    digests = {t: sources_sha256(t) for t in names}
    STAGE_CACHE.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="cppbuild-src-", dir=str(STAGE_CACHE)))
    try:
        if _inside_repo(work):
            raise BuildError("the staging directory %s is inside the repo" % work)
        out, first = build_once(arch, iid, digests, work, 0)
        rec: Dict[str, Any] = {"arch": arch, "image": iid, "pinned": iid == pinned, "targets": first["targets"]}
        if twice:
            _out2, second = build_once(arch, iid, digests, work, 1)
            same = all(first["targets"][t]["sha256"] == second["targets"][t]["sha256"] for t in names)
            rec["reproducible"] = same
            if not same:
                rec["second"] = {t: second["targets"][t]["sha256"] for t in names}
        if extract:
            rec["cache"] = {}
            for t in names:
                CACHE.mkdir(parents=True, exist_ok=True)
                dest = CACHE / arch / t / digests[t]
                dest.parent.mkdir(parents=True, exist_ok=True)
                tmp = Path(tempfile.mkdtemp(prefix=".extract-", dir=str(dest.parent)))
                for name in (t, t + "-test", t + ".map", t + "-test.map"):
                    shutil.copyfile(out / name, tmp / name)
                    if not name.endswith(".map"):
                        os.chmod(tmp / name, 0o755)
                if dest.exists():
                    shutil.rmtree(dest)
                tmp.rename(dest)
                rec["cache"][t] = str(dest)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return rec


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="build_image.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    pr = sub.add_parser("probe")
    pr.add_argument("--arch", required=True, choices=ARCHES)
    bi = sub.add_parser("build-image")
    bi.add_argument("--arch", required=True, choices=ARCHES)
    bi.add_argument("--debs", required=True)
    pn = sub.add_parser("pin")
    pn.add_argument("--arch", required=True, choices=ARCHES)
    pn.add_argument("--image", required=True)
    b = sub.add_parser("build")
    b.add_argument("--arch", required=True, choices=ARCHES)
    b.add_argument("--image", required=True)
    b.add_argument("--targets", default="", help="comma-separated; default every target")
    b.add_argument("--extract", action="store_true")
    b.add_argument("--twice", action="store_true")
    b.add_argument("--unpinned", action="store_true", help="build in an image that is not images.json's cppbuild member")
    so = sub.add_parser("sources")
    so.add_argument("--target", default=None)
    args = ap.parse_args(argv)
    try:
        rec: Dict[str, Any]
        if args.cmd == "sources":
            rec = {t: sources_sha256(t) for t in check_targets([args.target] if args.target else None)}
        elif args.cmd == "probe":
            images = load_images()
            check_dockerfile(images)
            rec = probe(args.arch, images)
        elif args.cmd == "build-image":
            rec = build_image(args.arch, Path(args.debs))
        elif args.cmd == "pin":
            rec = pin(args.arch, args.image)
        else:
            rec = build(args.arch, args.image, args.extract, args.twice, [t for t in args.targets.split(",") if t], args.unpinned)
    except (BuildError, subprocess.TimeoutExpired, OSError) as err:
        print("build_image.py: %s" % err, file=sys.stderr, flush=True)
        return 1
    print(json.dumps(rec, indent=1, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
