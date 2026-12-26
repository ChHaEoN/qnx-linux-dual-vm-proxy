"""The shared C++ base, sdvcpp (sdv/cpp), held to the Python it ports.

sdv/cpp/ holds one CMake project: libsdvcpp, a static C++17 library every later C++ binary of the Orin's side links (the
strict JSON reader and the compact writer, sha256, the runner, the guarded read, the non-blocking flock, the JSONL log,
vhal_form's serial_kind, vhal_orin's route_device, find_server, listeners and server_argv, the kuksa.val.v2 client and the
clock seam), its self-test and its vector driver, compiled in a container of the toolchain build image
(sdv/cpp/Dockerfile.build, one per arch FROM Autoware 2.1.0 by the arch's manifest digest) by sdv/cpp/build_image.py.

What is tested, and how:

- Everywhere (hosted CI too): the Dockerfile's FROM lines and that it holds no project source; the CMake project's flags,
  its refusal of a build type, the static link and the link maps; the sources digest per target; build_image.py's checks
  of the .debs directory, its docker paths against a stand-in `docker` on PATH (POSIX only), the readelf and link-map
  reads on hand texts; images.json's cppbuild entry and the autoware2 arm64 member's pull date; tooling.yml's mypy lines;
  sdv/licences.md's rows; the protos' header.
- In WSL, against the amd64 binaries of this tree's sources (~/.cache/sdvcpp/amd64/<target>/<sources_sha256>/, SDVCPP_CACHE
  moves the root; build_image.py build --arch amd64 --extract puts them there): each binary's --sources; the self-test;
  NEEDED and the highest GLIBC_ version; the two link maps of each target; sdvcpp_vectors against the Python: the JSON
  reader and writer against json.loads and json.dumps(separators=(",", ":")), sha256 against hashlib, serial_kind against
  vhal_form's, and route_device, find_server, listeners and server_argv against vhal_orin's on one fixture set (a stub
  `ip` and `docker`, a fake /sys/class/net and /proc/net/tcp); the read, flock, runner and log rules on their own cases;
  the kuksa client against a fake databroker (Python grpc and kuksa-client 0.6.0: SDVCPP_GRPC_PYTHON, or this Python, or
  WSL's ~/sdv-cache/probe-venv); the protos against the wheel's descriptors (the same Python); the clock seam (the -test
  variant driven by a socket the test owns; the deployed binary ignores it).

WHEN IT RUNS. A test that needs the binaries, a POSIX host or the gRPC Python skips with the reason; with SDVCPP_REQUIRED=1
every such skip is a failure instead. A tree whose sources digest names no cache entry skips, so a stale binary is never
tested as the current code. Hosted CI builds no C++ and skips those tests.

Nothing here is a result: every value is a design value, a documentation value (RFC 5737 addresses, made-up digests) or a
hand case. Nothing here builds or pulls an image or reaches past loopback.

What this does NOT show: anything on arm64 beyond build_image.py's reads at build time and the build's own self-test and
--sources runs under QEMU's user emulation (the tests run no arm64 binary); anything on the Orin; that agreement on these
cases is agreement on every input; any timing (a wait only bounds when an event may come).
"""
import hashlib
import importlib.util
import io
import json
import os
import re
import shutil
import socket
import ssl
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
PKG = REPO / "sdv" / "cpp"
AAOS = REPO / "sdv" / "aaos"
IMAGES_FILE = REPO / "sdv" / "stack" / "images.json"
TOOLING = REPO / ".github" / "workflows" / "tooling.yml"
LICENCES = REPO / "sdv" / "licences.md"
REQUIRED = os.environ.get("SDVCPP_REQUIRED") == "1"
CACHE_ROOT = Path(os.environ.get("SDVCPP_CACHE", "~/.cache/sdvcpp")).expanduser()
TARGETS = ("sdvcpp_selftest", "sdvcpp_vectors")
ARCH = "amd64"
POSIX = os.name == "posix"
GRPC_PY_ENV = "SDVCPP_GRPC_PYTHON"
PROBE_VENV_PY = Path.home() / "sdv-cache" / "probe-venv" / "bin" / "python"
WHEEL_SHA256 = "be1066840ef9d0877caa3a26ac2412eaf6e0e961fca5fd0e160182235c8dfac0"   # kuksa-client 0.6.0, the bridge's lock
ADDR = "192.0.2.2"                                         # the Pi 5: a documentation address (RFC 5737)
FIXED_ENV = ["PATH=/usr/sbin:/usr/bin:/sbin:/bin", "LANG=C"]


def skip_or_fail(why):
    """Every skip in this module goes through here: under SDVCPP_REQUIRED=1 it is a failure."""
    if REQUIRED:
        pytest.fail("SDVCPP_REQUIRED=1, so this does not skip: " + why)
    pytest.skip(why)


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    if spec is None or spec.loader is None:
        pytest.fail("cannot load %s" % path)
    mod = importlib.util.module_from_spec(spec)
    saved = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.dont_write_bytecode = saved
    sys.modules[name] = mod
    return mod


@pytest.fixture(scope="module")
def bi():
    p = PKG / "build_image.py"
    if not p.is_file():
        pytest.fail("no sdv/cpp/build_image.py: the C++ base is not here")
    return sys.modules.get("_sdv_cpp_build_image") or _load("_sdv_cpp_build_image", p)


@pytest.fixture(scope="module")
def aaos():
    saved = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    if str(AAOS) not in sys.path:
        sys.path.insert(0, str(AAOS))
    try:
        import vhal_form as vf
        import vhal_launch as vl
        import vhal_orin as vo
    finally:
        sys.dont_write_bytecode = saved
    return vf, vl, vo


def images():
    return json.loads(IMAGES_FILE.read_text(encoding="utf-8"))


def cached_binaries(bi, root=CACHE_ROOT, arch=ARCH):
    """({name: path}, [(name, directory) missing]) of every target of the tree (the common two and each package's) and its
    -test variant, and their maps, in root's cache of this tree's sources."""
    out, missing = {}, []
    for t in bi.discover_targets():
        d = root / arch / t / bi.sources_sha256(t)
        for name in (t, t + "-test", t + ".map", t + "-test.map"):
            if (d / name).is_file():
                out[name] = d / name
            else:
                missing.append((name, d))
    return out, missing


@pytest.fixture(scope="module")
def cpp(bi):
    """The amd64 binaries of this tree's sources: {name: path} for each target and its -test variant, and the maps."""
    if not sys.platform.startswith("linux"):
        skip_or_fail("the C++ binaries run in WSL Ubuntu-24.04 only")
    out, missing = cached_binaries(bi)
    if missing:
        skip_or_fail("no %s in %s: build it with `python3 sdv/cpp/build_image.py build --arch amd64 --extract`" % missing[0])
    return out


def vectors(cpp, cases, binary="sdvcpp_vectors", env=None, timeout=120, pass_fds=(), cwd=None):
    """sdvcpp_vectors on one JSON line per case: one JSON reply per case, in order."""
    text = "".join(json.dumps(c) + "\n" for c in cases)
    p = subprocess.run([str(cpp[binary])], input=text.encode("utf-8"), capture_output=True, timeout=timeout,
                       env=env if env is not None else {"PATH": "/usr/bin:/bin", "LANG": "C"}, pass_fds=pass_fds,
                       cwd=None if cwd is None else str(cwd))
    assert p.returncode == 0, (p.returncode, p.stderr.decode("utf-8", "replace")[-2000:])
    out = [json.loads(ln) for ln in p.stdout.decode("utf-8").splitlines()]
    assert len(out) == len(cases), out
    return out


def one(cpp, case, **kw):
    return vectors(cpp, [case], **kw)[0]


# ============================================================ the Dockerfile and the CMake project (everywhere)

def test_the_dockerfile_takes_autoware_2_1_0_by_each_arch_manifest_digest_and_names_no_other_image(bi):
    """One stage per arch FROM Autoware 2.1.0 by images.json's autoware2 manifest digest of that arch, the image stage
    FROM the one of its TARGETARCH, no other image named (sdv/carlaif/build_image.py's reading)."""
    aw2 = images()["autoware2"]
    want = {a: "%s@%s" % (bi.BASE_REPO, aw2[a]["manifest_digest"]) for a in ("amd64", "arm64")}
    assert bi.check_dockerfile(images()) == want
    text = (PKG / "Dockerfile.build").read_text(encoding="utf-8")
    froms = [ln.split()[1:] for ln in text.splitlines() if ln.startswith("FROM ")]
    assert froms == [[want["amd64"], "AS", "base-amd64"], [want["arm64"], "AS", "base-arm64"], ["base-${TARGETARCH}"]], froms


def test_the_dockerfile_refuses_a_from_that_is_not_the_pin(bi, monkeypatch, tmp_path):
    good = (PKG / "Dockerfile.build").read_text(encoding="utf-8")
    aw2 = images()["autoware2"]
    for bad in (good.replace(aw2["arm64"]["manifest_digest"], "sha256:" + "ab" * 32),
                good.replace("FROM base-${TARGETARCH}", "FROM base-amd64"),
                good + "COPY --from=python:3.12-slim /x /x\n"):
        f = tmp_path / "Dockerfile.build"
        f.write_text(bad, encoding="utf-8")
        monkeypatch.setattr(bi, "DOCKERFILE", f)
        with pytest.raises(bi.BuildError):
            bi.check_dockerfile(images())


def test_the_dockerfile_holds_no_project_source_and_installs_the_checked_debs_without_a_network():
    """The .debs are bound into the one RUN read-only, never copied into a layer; nothing is fetched."""
    text = (PKG / "Dockerfile.build").read_text(encoding="utf-8")
    copies = [ln.split() for ln in text.splitlines() if ln.startswith(("COPY", "ADD"))]
    assert copies == [], copies
    assert "RUN --mount=type=bind,source=debs,target=/tmp/sdv-debs \\\n" in text
    for words in ("sha256sum --strict -c SHA256SUMS", "dpkg -i"):
        assert words in text, words
    for word in ("apt-get update", "curl", "wget", "http://", "https://"):
        assert word not in text, word


def test_the_dockerfile_labels_the_toolchain_and_checks_it_inside_the_image(bi):
    """The image's labels: the base digest, g++, CMake, OpenSSL, protoc and gRPC (whose grpc_cpp_plugin is
    protobuf-compiler-grpc's) versions and the package set's sha256, each from a build argument the RUN checks."""
    text = (PKG / "Dockerfile.build").read_text(encoding="utf-8")
    assert len(bi.BUILD_ARGS) == len(bi.LABEL_KEYS) - 1 and bi.LABEL_KEYS[-1] == "sdv.cppbuild.arch"
    for key, arg in zip(bi.LABEL_KEYS[:-1], bi.BUILD_ARGS):
        assert "ARG %s=unset\n" % arg in text, arg
        assert '%s="${%s}"' % (key, arg) in text, key
    for check in ('[ "$(g++ --version | head -1)" = "${SDV_GXX}" ]', '[ "$(cmake --version | head -1)" = "cmake version ${SDV_CMAKE}" ]',
                  'case "$(openssl version)" in "OpenSSL ${SDV_OPENSSL} "*) ;; *) exit 1 ;; esac',
                  '[ "$(protoc --version)" = "libprotoc ${SDV_PROTOC}" ]'):
        assert check in text, check
    assert bi.TOOLCHAIN == {"gxx": "g++ (Ubuntu 13.3.0-6ubuntu2~24.04.1) 13.3.0", "cmake": "3.28.3", "openssl": "3.0.13"}


def test_the_cmake_project_has_ctlcpps_flags_no_build_type_and_static_runtime_links():
    text = (PKG / "CMakeLists.txt").read_text(encoding="utf-8")
    assert "set(SDVCPP_FLAGS -O2 -Wall -Wextra -Werror -ffp-contract=off)" in text
    assert re.search(r"if\(CMAKE_BUILD_TYPE\)\n\s+message\(FATAL_ERROR", text)
    assert "set(CMAKE_CXX_STANDARD 17)" in text and "set(CMAKE_CXX_EXTENSIONS OFF)" in text
    for word in ("-march", "-ffast-math", "-Ofast"):
        assert word not in text, word
    assert "-static-libstdc++ -static-libgcc" in text
    assert "-l:libcares_static.a" in text, "c-ares links its static archive by name: no libcares.a exists"
    assert "-Wl,-Map=" in text
    assert "add_library(sdvcpp STATIC" in text


def test_the_clock_objects_stand_outside_the_library_and_each_target_has_a_test_variant():
    text = (PKG / "CMakeLists.txt").read_text(encoding="utf-8")
    lib = re.search(r"add_library\(sdvcpp STATIC(.*?)\)", text, re.S)
    assert lib is not None and "clock_" not in lib.group(1), "the clock objects are linked per binary, not from the archive"
    assert "add_library(sdvcpp_clock_real OBJECT lib/clock_real.cpp)" in text
    assert "add_library(sdvcpp_clock_virtual OBJECT lib/clock_virtual.cpp)" in text
    assert re.search(r"\$<TARGET_OBJECTS:sdvcpp_clock_real>", text) and re.search(r"\$<TARGET_OBJECTS:sdvcpp_clock_virtual>", text)


def test_the_sources_digest_of_a_target_is_sha256sums_lines_over_the_common_files_and_its_own(bi):
    for t in TARGETS:
        files = bi.project_sources(t)
        assert "sdv/cpp/CMakeLists.txt" in files and "sdv/cpp/proto/val.proto" in files and "sdv/cpp/proto/types.proto" in files
        assert "sdv/cpp/src/%s.cpp" % t in files
        others = [x for x in TARGETS if x != t]
        assert all("sdv/cpp/src/%s.cpp" % o not in files for o in others)
        assert any(r.startswith("sdv/cpp/lib/") for r in files)
        assert "sdv/cpp/Dockerfile.build" not in files and "sdv/cpp/build_image.py" not in files
        lines = "".join("%s  %s\n" % (hashlib.sha256(files[r].read_bytes()).hexdigest(), r) for r in sorted(files))
        assert bi.sources_sha256(t) == hashlib.sha256(lines.encode("utf-8")).hexdigest()
    assert bi.sources_sha256("sdvcpp_selftest") != bi.sources_sha256("sdvcpp_vectors")


# ============================================================ package targets: sdv/cpp/<pkg>/ with targets.json and targets.cmake

FAKE_PKG = {"targets.json": '{"targets": ["fake-tool", "fake_vectors"]}\n',
            "targets.cmake": "sdvcpp_target(fake-tool SOURCES main.cpp)\nsdvcpp_target(fake_vectors SOURCES main.cpp)\n",
            "main.cpp": "int main() { return 0; }\n", "sub/core.hpp": "// nested\n", ".clang-format": "dot-file\n",
            "with space.cpp": "// a space in the name\n"}


def write_tree(root, files):
    for rel, body in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes((body).encode("utf-8"))


def pkg_files(names):
    """A made-up package directory's files: targets.json naming names, a fragment defining each from x.cpp, and x.cpp."""
    return {"targets.json": json.dumps({"targets": names}),
            "targets.cmake": "".join("sdvcpp_target(%s SOURCES x.cpp)\n" % n for n in names), "x.cpp": "x\n"}


@pytest.fixture
def fake(bi, tmp_path, monkeypatch):
    """A tree of the build tool's shape under tmp_path/tree/sdv/cpp, made-up contents: the common files, the two common
    sources, and one package directory, fakepkg, with two targets, a nested file, a dot-file and a space in a name. The
    module reads it in place of the repo's (HERE, REPO). Returns sdv/cpp."""
    cpp = tmp_path / "tree" / "sdv" / "cpp"
    write_tree(cpp, {"CMakeLists.txt": "# made-up\n", "README.md": "not a source\n", "build_image.py": "# not a source\n",
                     "lib/a.cpp": "a\n", "lib/include/sdvcpp/a.hpp": "h\n", "proto/val.proto": "v\n", "proto/types.proto": "t\n",
                     "src/sdvcpp_selftest.cpp": "s\n", "src/sdvcpp_vectors.cpp": "v\n"})
    write_tree(cpp / "fakepkg", FAKE_PKG)
    monkeypatch.setattr(bi, "HERE", cpp)
    monkeypatch.setattr(bi, "REPO", tmp_path / "tree")
    return cpp


def test_this_trees_targets_are_cpp0s_two_from_src_then_each_package_directorys(bi):
    got = bi.discover_targets()
    assert list(got)[:2] == ["sdvcpp_selftest", "sdvcpp_vectors"] and got["sdvcpp_selftest"] == got["sdvcpp_vectors"] == "src"
    for t, d in list(got.items())[2:]:
        assert (PKG / d / "targets.json").is_file() and (PKG / d / "targets.cmake").is_file(), (t, d)


def test_the_targets_are_cpp0s_two_then_each_package_directorys_in_sorted_order_as_listed(bi, fake):
    write_tree(fake / "another", pkg_files(["zz-first", "aa-second"]))
    assert list(bi.discover_targets().items()) == [("sdvcpp_selftest", "src"), ("sdvcpp_vectors", "src"), ("zz-first", "another"),
                                                   ("aa-second", "another"), ("fake-tool", "fakepkg"), ("fake_vectors", "fakepkg")]
    assert bi.check_targets(None) == list(bi.discover_targets())
    assert bi.check_targets(["fake_vectors", "sdvcpp_selftest"]) == ["sdvcpp_selftest", "fake_vectors"]
    with pytest.raises(bi.BuildError, match="no target made-up"):
        bi.check_targets(["made-up"])


def test_a_package_targets_sources_are_the_common_set_and_every_regular_file_of_its_directory(bi, fake):
    common = ["sdv/cpp/CMakeLists.txt", "sdv/cpp/lib/a.cpp", "sdv/cpp/lib/include/sdvcpp/a.hpp", "sdv/cpp/proto/types.proto",
              "sdv/cpp/proto/val.proto"]
    own = ["sdv/cpp/fakepkg/" + r for r in FAKE_PKG]
    for t in ("fake-tool", "fake_vectors"):
        files = bi.project_sources(t)
        assert list(files) == sorted(common + own), list(files)
        lines = "".join("%s  %s\n" % (hashlib.sha256(files[r].read_bytes()).hexdigest(), r) for r in files)
        assert bi.sources_sha256(t) == hashlib.sha256(lines.encode("utf-8")).hexdigest()
    assert bi.sources_sha256("fake-tool") == bi.sources_sha256("fake_vectors"), "a package's targets share its digest"
    assert list(bi.project_sources("sdvcpp_selftest")) == sorted(common + ["sdv/cpp/src/sdvcpp_selftest.cpp"])
    before = {t: bi.sources_sha256(t) for t in bi.discover_targets()}
    (fake / "fakepkg" / "sub" / "core.hpp").write_bytes(("// changed\n").encode("utf-8"))
    after = {t: bi.sources_sha256(t) for t in bi.discover_targets()}
    assert [t for t in before if before[t] != after[t]] == ["fake-tool", "fake_vectors"], "a package file moves its own only"
    write_tree(fake / "another", pkg_files(["other"]))
    assert {t: bi.sources_sha256(t) for t in after} == after, "another package's directory moves no digest of these"
    (fake / "CMakeLists.txt").write_bytes(("# changed\n").encode("utf-8"))
    assert all(bi.sources_sha256(t) != after[t] for t in after), "CMakeLists.txt is in every digest"


def _fault(bi, fake, case):
    pkg = fake / "fakepkg"
    if case == "link-in-package":
        (pkg / "sub" / "link.hpp").symlink_to("core.hpp")
    elif case == "linked-directory-in-package":
        (pkg / "linked").symlink_to("sub")
    elif case == "linked-package-directory":
        (fake / "linked").symlink_to("fakepkg")
    elif case == "linked-targets-json":
        (pkg / "targets.json").rename(pkg / "real.json")
        (pkg / "targets.json").symlink_to("real.json")
    elif case in ("targets-json-a-directory", "targets-cmake-a-directory"):
        name = "targets.json" if case == "targets-json-a-directory" else "targets.cmake"
        (pkg / name).unlink()
        (pkg / name).mkdir()
    elif case == "fifo-in-package":
        os.mkfifo(pkg / "fifo")
    elif case == "control-character-in-a-name":
        (pkg / "tab\there.cpp").write_bytes(("x\n").encode("utf-8"))
    elif case == "newline-in-a-name":
        (pkg / "a\nb.cpp").write_bytes(("x\n").encode("utf-8"))
    elif case == "del-in-a-name":
        (pkg / "a\x7fb.cpp").write_bytes(("x\n").encode("utf-8"))
    elif case == "backslash-in-a-name":
        (pkg / "back\\slash.cpp").write_bytes(("x\n").encode("utf-8"))
    elif case == "empty-package-directory":
        (fake / "empty").mkdir()
    elif case == "no-targets-json":
        write_tree(fake / "nojson", {"main.cpp": "m\n", "targets.cmake": "# made-up\n"})
    elif case == "no-targets-cmake":
        write_tree(fake / "nocmake", {"targets.json": '{"targets": ["lone"]}'})
    elif case.startswith("json:"):
        (pkg / "targets.json").write_bytes((case[5:]).encode("utf-8"))
    elif case.startswith("name:"):
        (pkg / "targets.json").write_bytes((json.dumps({"targets": ["fake-tool", case[5:]]})).encode("utf-8"))
    elif case == "nested-targets-only":
        write_tree(fake / "deep" / "sub", {"targets.json": '{"targets": ["other"]}', "targets.cmake": "# made-up\n"})
    elif case == "duplicate-in-a-package":
        (pkg / "targets.json").write_bytes(('{"targets": ["fake-tool", "fake-tool"]}').encode("utf-8"))
    elif case == "duplicate-across-packages":
        write_tree(fake / "another", pkg_files(["fake_vectors"]))
    elif case == "duplicate-of-cpp0s":
        write_tree(pkg, pkg_files(["sdvcpp_vectors"]))
    elif case == "directory-name-off-the-pattern":
        write_tree(fake / "Fake.Pkg", {"targets.json": '{"targets": ["other"]}', "targets.cmake": "# made-up\n"})
    elif case.startswith("fragment:"):
        (pkg / "targets.cmake").write_bytes(case[9:].encode("utf-8"))
    elif case.startswith("include:"):
        (pkg / "main.cpp").write_bytes(("// made-up\n" + case[8:] + "\nint main() { return 0; }\n").encode("utf-8"))
    elif case in INCLUDE_BYTES:
        (pkg / "main.cpp").write_bytes(INCLUDE_BYTES[case])
    elif case == "include-in-a-header":
        (pkg / "sub" / "core.hpp").write_bytes(('// nested\n#include "../../other/x.hpp"\n').encode("utf-8"))
    elif case == "include-in-a-c++-source":
        (pkg / "main.c++").write_bytes(('// made-up\n#include "../other/x.hpp"\nint main() { return 0; }\n').encode("utf-8"))
        (pkg / "targets.cmake").write_bytes(b"sdvcpp_target(fake-tool SOURCES main.c++)\nsdvcpp_target(fake_vectors SOURCES main.cpp)\n")
    elif case == "source-of-another-suffix":
        (pkg / "blob.s").write_bytes((".incbin \"../other/x.bin\"\n").encode("utf-8"))
        (pkg / "targets.cmake").write_bytes(("sdvcpp_target(fake-tool SOURCES main.cpp blob.s)\n"
                                           "sdvcpp_target(fake_vectors SOURCES main.cpp)\n").encode("utf-8"))
    elif case == "source-of-c":
        (pkg / "helper.c").write_bytes(b"#error helper.c is compiled\n")
        (pkg / "targets.cmake").write_bytes(b"sdvcpp_target(fake-tool SOURCES main.cpp helper.c)\n"
                                            b"sdvcpp_target(fake_vectors SOURCES main.cpp)\n")
    elif case == "source-in-another-package":
        write_tree(fake / "other", pkg_files(["other"]))
        (pkg / "targets.cmake").write_bytes(("sdvcpp_target(fake-tool SOURCES main.cpp ../other/x.cpp)\n"
                                           "sdvcpp_target(fake_vectors SOURCES main.cpp)\n").encode("utf-8"))
    elif case == "pycache-in-package":
        write_tree(pkg, {"helper.py": "x = 1\n", "__pycache__/helper.cpython-312.pyc": "made-up bytecode\n"})
    elif case == "pyc-in-package":
        write_tree(pkg, {"helper.pyc": "made-up bytecode\n"})
    elif case == "pyo-in-package":
        write_tree(pkg, {"helper.pyo": "made-up bytecode\n"})
    elif case == "pycache-under-sdv-cpp":
        write_tree(fake, {"__pycache__/build_image.cpython-312.pyc": "made-up bytecode\n"})
    elif case == "name-not-utf-8":
        fd = os.open(os.fsencode(pkg) + b"/bad\xff.cpp", os.O_WRONLY | os.O_CREAT, 0o644)
        os.close(fd)
    elif case == "deeply-nested-json":
        (pkg / "targets.json").write_bytes(('{"targets": ' + "[" * 200000 + "]" * 200000 + "}").encode("utf-8"))
    else:
        raise AssertionError(case)


POSIX_FAULTS = ("link-in-package", "linked-directory-in-package", "linked-package-directory", "linked-targets-json",
                "fifo-in-package", "control-character-in-a-name", "newline-in-a-name", "del-in-a-name",
                "backslash-in-a-name", "name-not-utf-8")
FRAG = "sdv/cpp/fakepkg/targets.cmake line %d: a package's fragment holds sdvcpp_target(<t> SOURCES <file>...) calls"
TWO = "sdvcpp_target(fake-tool SOURCES main.cpp)\nsdvcpp_target(fake_vectors SOURCES main.cpp)\n"
OUTSIDE = "is not a path inside the package directory"
INCLUDE = "sdv/cpp/fakepkg/main.cpp line 2: an #include must name a file"
RESERVED = "in sdv/cpp/fakepkg/targets.json is reserved"
# main.cpp as bytes, a directive the preprocessor reads that leaves the package directory: a byte
# order mark before line 1, blanks of the form feed and the vertical tab, and line ends of CR alone
INCLUDE_BYTES = {
    "include-after-a-bom": b'\xef\xbb\xbf#include "../other/x.hpp"\nint main() { return 0; }\n',
    "include-after-a-form-feed": b'// made-up\n\x0c#include "../other/x.hpp"\nint main() { return 0; }\n',
    "include-vertical-tab-after-the-hash": b'// made-up\n#\x0binclude "../other/x.hpp"\nint main() { return 0; }\n',
    "include-cr-line-ends": b'// made-up\r#include "../other/x.hpp"\rint main() { return 0; }\r',
}
# Every name build_image.py's RESERVED_NAMES holds, each a row below (test_every_reserved_name_is_a_row keeps the two equal).
RESERVED_ALL = ("sdvcpp", "sdvcpp_proto", "sdvcpp_clock_real", "sdvcpp_clock_virtual", "gen", "proto", "all", "clean", "depend",
                "edit_cache", "help", "install", "list_install_components", "package", "package_source", "preinstall",
                "rebuild_cache", "test")


@pytest.mark.parametrize("case, word", [
    ("link-in-package", "sdv/cpp/fakepkg/sub/link.hpp is not a regular file"),
    ("linked-directory-in-package", "sdv/cpp/fakepkg/linked is not a regular file"),
    ("linked-package-directory", "sdv/cpp/linked is a symbolic link"),
    ("linked-targets-json", "sdv/cpp/fakepkg/targets.json is not a regular file"),
    ("targets-json-a-directory", "sdv/cpp/fakepkg/targets.json is not a regular file"),
    ("targets-cmake-a-directory", "sdv/cpp/fakepkg/targets.cmake is not a regular file"),
    ("fifo-in-package", "sdv/cpp/fakepkg/fifo is not a regular file"),
    ("control-character-in-a-name", "a control character or a backslash"),
    ("newline-in-a-name", "a control character or a backslash"),
    ("del-in-a-name", "a control character or a backslash"),
    ("backslash-in-a-name", "a control character or a backslash"),
    ("empty-package-directory", "sdv/cpp/empty is an empty package directory"),
    ("no-targets-json", "sdv/cpp/nojson holds no targets.json"),
    ("no-targets-cmake", "sdv/cpp/nocmake holds no targets.cmake"),
    ("json:[]", 'is not {"targets": [names]}'),
    ('json:{"targets": []}', 'is not {"targets": [names]}'),
    ('json:{"targets": "fake-tool"}', 'is not {"targets": [names]}'),
    ('json:{"targets": [1]}', 'is not {"targets": [names]}'),
    ('json:{"targets": ["fake-tool"], "more": 1}', 'is not {"targets": [names]}'),
    ("json:not json", 'is not {"targets": [names]}'),
    ('json:{"targets": ["x"], "targets": ["y"]}', 'is not {"targets": [names]}'),
    ("name:Fake", "'Fake' in sdv/cpp/fakepkg/targets.json is not [a-z0-9_-]+"),
    ("name:fake tool", "'fake tool' in sdv/cpp/fakepkg/targets.json is not [a-z0-9_-]+"),
    ("name:fake.tool", "'fake.tool' in sdv/cpp/fakepkg/targets.json is not [a-z0-9_-]+"),
    ("name:", "'' in sdv/cpp/fakepkg/targets.json is not [a-z0-9_-]+"),
    ("name:fake/../x", "'fake/../x' in sdv/cpp/fakepkg/targets.json is not [a-z0-9_-]+"),
    ("name:fake-tool\n", "in sdv/cpp/fakepkg/targets.json is not [a-z0-9_-]+"),
    ("name:fake_tool!", "'fake_tool!' in sdv/cpp/fakepkg/targets.json is not [a-z0-9_-]+"),
    ("name: fake", "' fake' in sdv/cpp/fakepkg/targets.json is not [a-z0-9_-]+"),
    ("name:fak\u00e9", "'fak\u00e9' in sdv/cpp/fakepkg/targets.json is not [a-z0-9_-]+"),
    ('json:{"targets": ["fake-tool", null]}', 'is not {"targets": [names]}'),
    ('json:{"Targets": ["fake-tool"]}', 'is not {"targets": [names]}'),
    ("nested-targets-only", "sdv/cpp/deep holds no targets.json"),
    ("duplicate-in-a-package", "target 'fake-tool' is named twice"),
    ("duplicate-across-packages", "target 'fake_vectors' is named twice"),
    ("duplicate-of-cpp0s", "target 'sdvcpp_vectors' is named twice"),
    ("directory-name-off-the-pattern", "the package directory 'Fake.Pkg' under sdv/cpp is not [a-z0-9_-]+"),
    # a source outside the package directory would be compiled but in no digest of the target
    ("source-in-another-package", "line 1: source '../other/x.cpp' " + OUTSIDE),
    ("fragment:sdvcpp_target(fake-tool SOURCES /tmp/x.cpp)\nsdvcpp_target(fake_vectors SOURCES main.cpp)\n",
     "line 1: source '/tmp/x.cpp' " + OUTSIDE),
    ("fragment:sdvcpp_target(fake-tool SOURCES sub/../main.cpp)\nsdvcpp_target(fake_vectors SOURCES main.cpp)\n",
     "line 1: source 'sub/../main.cpp' " + OUTSIDE),
    ("fragment:sdvcpp_target(fake-tool SOURCES ./main.cpp)\nsdvcpp_target(fake_vectors SOURCES main.cpp)\n",
     "line 1: source './main.cpp' " + OUTSIDE),
    ("fragment:sdvcpp_target(fake-tool SOURCES a$b.cpp)\nsdvcpp_target(fake_vectors SOURCES main.cpp)\n",
     "line 1: source 'a$b.cpp' " + OUTSIDE),
    ("fragment:sdvcpp_target(fake-tool SOURCES main.cpp)\nsdvcpp_target(fake_vectors SOURCES ${D}/x.cpp)\n",
     "line 2: source '${D}/x.cpp' " + OUTSIDE),
    ('fragment:sdvcpp_target(fake-tool SOURCES "main.cpp")\nsdvcpp_target(fake_vectors SOURCES main.cpp)\n',
     "line 1: source '\"main.cpp\"' " + OUTSIDE),
    ("fragment:sdvcpp_target(fake-tool SOURCES main.cpp)\nsdvcpp_target(fake_vectors SOURCES sub)\n",
     "line 2: source 'sub' is no regular file of sdv/cpp/fakepkg"),
    ("fragment:sdvcpp_target(fake-tool SOURCES main.cpp)\nsdvcpp_target(fake_vectors SOURCES none.cpp)\n",
     "line 2: source 'none.cpp' is no regular file of sdv/cpp/fakepkg"),
    # a fragment's set() reaches other packages through PARENT_SCOPE or CACHE: nothing but the calls may stand
    ("fragment:set(SDVCPP_FLAGS ${SDVCPP_FLAGS} -DSDVCPP_LEAK PARENT_SCOPE)\n" + TWO, FRAG % 1),
    ("fragment:" + TWO + "set(SDVCPP_FLAGS -O0 CACHE STRING \"\" FORCE)\n", FRAG % 3),
    ("fragment:# a comment\n\nset(X 1)\n" + TWO, FRAG % 3),
    ("fragment:add_compile_options(-O0)\n" + TWO, FRAG % 1),
    ("fragment:" + TWO + "target_compile_options(sdvcpp PRIVATE -O0)\n", FRAG % 3),
    ("fragment:sdvcpp_target(fake-tool SOURCES main.cpp) # trailing\nsdvcpp_target(fake_vectors SOURCES main.cpp)\n", FRAG % 1),
    ("fragment:#[[ a bracket comment\nset(X 1) ]]\n" + TWO, FRAG % 1),
    ("fragment:SDVCPP_TARGET(fake-tool SOURCES main.cpp)\nsdvcpp_target(fake_vectors SOURCES main.cpp)\n", FRAG % 1),
    ("fragment:sdvcpp_target(fake-tool SOURCES)\nsdvcpp_target(fake_vectors SOURCES main.cpp)\n", FRAG % 1),
    ("fragment:sdvcpp_target(fake-tool main.cpp)\nsdvcpp_target(fake_vectors SOURCES main.cpp)\n", FRAG % 1),
    ("fragment:sdvcpp_target(fake-tool main.cpp x.cpp)\nsdvcpp_target(fake_vectors SOURCES main.cpp)\n", FRAG % 1),
    ("fragment:sdvcpp_target(fake-tool SOURCES main.cpp)\r\nsdvcpp_target(fake_vectors SOURCES main.cpp)\r\n", FRAG % 1),
    ("fragment:sdvcpp_target(fake-tool SOURCES main.cpp)\n",
     "sdv/cpp/fakepkg/targets.cmake defines ['fake-tool'], not the targets its targets.json names"),
    ("fragment:" + TWO + "sdvcpp_target(other SOURCES main.cpp)\n",
     "sdv/cpp/fakepkg/targets.cmake defines ['fake-tool', 'fake_vectors', 'other'], not the targets"),
    ("fragment:" + TWO + "sdvcpp_target(fake-tool SOURCES main.cpp)\n",
     "sdv/cpp/fakepkg/targets.cmake line 3: target 'fake-tool' is defined twice"),
    ("fragment:", "sdv/cpp/fakepkg/targets.cmake defines [], not the targets"),
    # an #include that leaves the package directory reaches a file in no digest of the target
    ('include:#include "../other/x.hpp"', INCLUDE),
    ("include:#include <../other/x.hpp>", INCLUDE),
    ('include:  #  include "sub/../../other/x.hpp"', INCLUDE),
    ('include:#include "/abs/x.hpp"', INCLUDE),
    ("include:#include HEADER", INCLUDE),
    ('include:#include_next "../x.hpp"', INCLUDE),
    ('include:#include "sub\\core.hpp"', INCLUDE),
    ('include:#include ""', INCLUDE),
    # one-line directives GCC reads that the check must read too
    ('include:%:include "../other/x.hpp"', INCLUDE),
    ('include:#import "../other/x.hpp"', INCLUDE),
    ('include:/* c */ #include "../other/x.hpp"', INCLUDE),
    ('include:#/* c */include "../other/x.hpp"', INCLUDE),
    ("include-after-a-bom", "sdv/cpp/fakepkg/main.cpp line 1: an #include must name a file"),
    ("include-after-a-form-feed", INCLUDE),
    ("include-vertical-tab-after-the-hash", INCLUDE),
    ("include-cr-line-ends", INCLUDE),
    ("include-in-a-header", "sdv/cpp/fakepkg/sub/core.hpp line 2: an #include must name a file"),
    # a C++ source of a suffix CMake compiles is read too; a source of a suffix the check does not read is refused
    ("include-in-a-c++-source", "sdv/cpp/fakepkg/main.c++ line 2: an #include must name a file"),
    ("source-of-another-suffix", "sdv/cpp/fakepkg/targets.cmake line 1: source 'blob.s' is not a C++ source or header"),
    # CMake compiles no .c in a CXX-only project: a .c in SOURCES would be read and silently not built
    ("source-of-c", "sdv/cpp/fakepkg/targets.cmake line 1: source 'helper.c' is not a C++ source or header"),
    # a call followed by anything on its line, a second call included, is refused here, not at configure
    ("fragment:sdvcpp_target(fake-tool SOURCES main.cpp)sdvcpp_target(fake_vectors SOURCES main.cpp)\n", FRAG % 1),
    ("fragment:sdvcpp_target(fake-tool SOURCES main.cpp)\n\t sdvcpp_target(fake_vectors SOURCES main.cpp)  ;\n", FRAG % 2),
    # a carriage return off a call's line end too
    ("fragment:\r\n" + TWO, FRAG % 1),
    # generated files enter a package's digest silently
    ("pycache-in-package", "sdv/cpp/fakepkg/__pycache__ is generated: remove it"),
    ("pyc-in-package", "sdv/cpp/fakepkg/helper.pyc is generated: remove it"),
    ("pyo-in-package", "sdv/cpp/fakepkg/helper.pyo is generated: remove it"),
    ("pycache-under-sdv-cpp", "sdv/cpp/__pycache__ is generated: remove it"),
    # names that CMake or sdvcpp_target already uses: every RESERVED_NAMES entry
    *[("name:" + n, "'%s' " % n + RESERVED) for n in RESERVED_ALL],
    ("name:fake-tool-test", "'fake-tool-test' " + RESERVED),
    ("name:fake-tool_main", "'fake-tool_main' " + RESERVED),
    ("name:-", "'-' " + RESERVED),
    ("name:--help", "'--help' " + RESERVED),
    # inputs that ended in a traceback
    ("name-not-utf-8", "a file name that is not UTF-8"),
    ("deeply-nested-json", 'is not {"targets": [names]}'),
])
def test_a_package_directory_that_breaks_a_rule_is_refused_by_name(bi, fake, capsys, case, word):
    if case in POSIX_FAULTS and not POSIX:
        skip_or_fail("links, fifos and such file names are made on POSIX only")
    _fault(bi, fake, case)
    with pytest.raises(bi.BuildError, match=re.escape(word)):
        for t in bi.discover_targets():
            bi.project_sources(t)
    assert bi.main(["sources"]) == 1
    assert word in capsys.readouterr().err
    if case == "linked-targets-json":
        with pytest.raises(bi.BuildError, match=re.escape(word)):
            bi.discover_targets()                       # discovery alone reads no targets.json through a link


def test_a_fragment_of_calls_comments_and_blank_lines_with_sources_in_the_package_directory_is_taken(bi, fake):
    write_tree(fake / "fakepkg", {
        "targets.cmake": ("# fake-tool and fake_vectors\n\n  # an indented comment\nsdvcpp_target(fake-tool SOURCES main.cpp\n"
                          "  # a comment inside the call\n\tsub/core.cpp\n  with_plus+.cpp tool.c++ sub/core.hpp)\n"
                          "\tsdvcpp_target(\n  fake_vectors\n  SOURCES\n  main.cpp\n)\n"),
        "sub/core.cpp": '#include "sub/core.hpp"\n#include <sdvcpp/json.hpp>\n#  include <vector>\n',
        "tool.c++": '#include "sub/core.hpp"\n',
        "with_plus+.cpp": "// x\n", "sub/notes.txt": '#include "../not/a/source.hpp" in a text file is no include\n'})
    assert list(bi.discover_targets())[2:] == ["fake-tool", "fake_vectors"]
    assert "sdv/cpp/fakepkg/sub/core.cpp" in bi.project_sources("fake-tool")


def test_every_reserved_name_is_a_row(bi):
    assert tuple(bi.RESERVED_NAMES) == RESERVED_ALL


def test_the_include_check_reads_every_suffix_cmake_compiles_as_cxx_and_the_header_suffixes_matched_exactly(bi):
    # CMake 3.28's CMAKE_CXX_SOURCE_FILE_EXTENSIONS (the toolchain's) with CXX the project's only language
    cmake_cxx = ("C", "M", "c++", "cc", "cpp", "cxx", "m", "mm", "mpp", "CPP", "ixx", "cppm", "ccm", "cxxm", "c++m")
    headers = ("h", "H", "hh", "hpp", "HPP", "hxx", "h++", "inc", "inl", "ipp", "tcc", "tpp")
    assert set(bi.CXX_SUFFIXES) == {"." + s for s in cmake_cxx + headers + ("c",)}
    assert set(bi.SOURCE_SUFFIXES) == {"." + s for s in cmake_cxx + headers}, "a SOURCES entry: no .c"
    assert [bi._suffix(n) for n in ("main.c++", "a.b.CPP", ".hpp", "Makefile", "x.Cpp")] == [".c++", ".CPP", ".hpp", "", ".Cpp"]
    assert bi._suffix("x.Cpp") not in bi.CXX_SUFFIXES, "matched exactly: case counts"


def test_stage_sources_stages_only_the_targets_it_is_given(bi, fake, tmp_path):
    with pytest.raises(TypeError):
        bi.stage_sources(tmp_path / "none")
    staged = bi.stage_sources(tmp_path / "one", ["fake_vectors"])
    assert "sdv/cpp/fakepkg/with space.cpp" in staged and "sdv/cpp/src/sdvcpp_vectors.cpp" not in staged


def _build_sh_head(bi, stage):
    """BUILD_SH up to the configure step, run in stage in place of /src: the digest checks alone."""
    return bi.BUILD_SH[:bi.BUILD_SH.index("cmake -S")].replace("cd /src\n", "cd '%s'\n" % stage) + "echo checked\n"


def _sh_env(bi, names, **over):
    env = dict(os.environ, SDVCPP_TARGETS=",".join(names), SDVCPP_DIGESTS=",".join(bi.sources_sha256(t) for t in names),
               SDVCPP_PKGS=",".join(bi.discover_targets()[t] for t in names))
    env.update(over)
    return env


@pytest.mark.parametrize("names", [["sdvcpp_selftest", "sdvcpp_vectors", "fake-tool", "fake_vectors"], ["fake_vectors"],
                                   ["sdvcpp_vectors"]])
def test_the_build_script_computes_pythons_digest_on_a_staged_tree_with_a_nested_file_a_dot_file_and_a_space(bi, fake,
                                                                                                               tmp_path, names):
    if not POSIX or shutil.which("bash") is None or shutil.which("sha256sum") is None:
        skip_or_fail("the build script is bash with coreutils")
    # names whose order the C locale and a language's collation do not share: the digest's lines are in C order
    write_tree(fake / "fakepkg", {"B.cpp": "b\n", "_u.cpp": "u\n", "a-b.cpp": "a\n"})
    stage = tmp_path / "stage"
    bi.stage_sources(stage, names)
    if "fake-tool" in names:
        assert (stage / "sdv/cpp/fakepkg/with space.cpp").is_file() and (stage / "sdv/cpp/fakepkg/.clang-format").is_file()
    # What Python's glob("*.proto") leaves out stays out of the script's digest too: a file that is no .proto, and a
    # .proto one directory down.
    write_tree(stage / "sdv" / "cpp" / "proto", {"README": "not a proto\n", "sub/x.proto": "// one level down\n"})
    r = subprocess.run(["bash", "-c", _build_sh_head(bi, stage)], env=_sh_env(bi, names), capture_output=True, text=True)
    assert (r.returncode, r.stdout.strip()) == (0, "checked"), (r.returncode, r.stdout, r.stderr)


@pytest.mark.parametrize("fault, word", [
    ("changed-file", "sources of fake-tool: "),
    ("dot-file-changed", "sources of fake-tool: "),
    ("link", "a symbolic link in the sources"),
    ("name-off-the-pattern", "target name Fake-Tool is not [a-z0-9_-]+"),
    ("package-off-the-pattern", "package directory fake.pkg is not [a-z0-9_-]+"),
    ("duplicate", "target fake-tool is named twice"),
    ("no-targets-json", "sdv/cpp/fakepkg holds no targets.json or no targets.cmake"),
    ("no-targets-cmake", "sdv/cpp/fakepkg holds no targets.json or no targets.cmake"),
    ("unpaired", "targets, digests and package directories do not pair"),
    ("unpaired-digests", "targets, digests and package directories do not pair"),
    ("missing-source", "sources of sdvcpp_vectors: unreadable"),
    ("nested-file-changed", "sources of fake-tool: "),
    ("new-file-in-package", "sources of fake-tool: "),
    ("lib-changed", "sources of sdvcpp_vectors: "),
    ("package-dir-is-src-name-of-target", "target name sdvcpp vectors is not [a-z0-9_-]+"),
])
def test_the_build_script_stops_with_exit_3_on_each_fault_of_the_staged_tree(bi, fake, tmp_path, fault, word):
    if not POSIX or shutil.which("bash") is None or shutil.which("sha256sum") is None:
        skip_or_fail("the build script is bash with coreutils")
    names = ["sdvcpp_vectors", "fake-tool"]
    stage = tmp_path / "stage"
    bi.stage_sources(stage, names)
    sp = stage / "sdv" / "cpp" / "fakepkg"
    env = _sh_env(bi, names)
    if fault == "changed-file":
        (sp / "with space.cpp").write_text("// changed\n", encoding="utf-8")
    elif fault == "dot-file-changed":
        (sp / ".clang-format").write_text("changed\n", encoding="utf-8")
    elif fault == "link":
        (sp / "sub" / "link.hpp").symlink_to("core.hpp")
    elif fault == "name-off-the-pattern":
        env["SDVCPP_TARGETS"] = "sdvcpp_vectors,Fake-Tool"
    elif fault == "package-off-the-pattern":
        env["SDVCPP_PKGS"] = "src,fake.pkg"
    elif fault == "duplicate":
        env.update(SDVCPP_TARGETS="fake-tool,fake-tool", SDVCPP_PKGS="fakepkg,fakepkg",
                   SDVCPP_DIGESTS=",".join([bi.sources_sha256("fake-tool")] * 2))
    elif fault == "no-targets-json":
        (sp / "targets.json").unlink()
    elif fault == "no-targets-cmake":
        (sp / "targets.cmake").unlink()
    elif fault == "unpaired":
        env["SDVCPP_PKGS"] = "src"
    elif fault == "unpaired-digests":
        env["SDVCPP_DIGESTS"] = bi.sources_sha256("sdvcpp_vectors")
    elif fault == "nested-file-changed":
        (sp / "sub" / "core.hpp").write_text("// changed\n", encoding="utf-8")
    elif fault == "new-file-in-package":
        (sp / "extra.cpp").write_text("x\n", encoding="utf-8")
    elif fault == "lib-changed":
        (stage / "sdv/cpp/lib/a.cpp").write_text("changed\n", encoding="utf-8")
    elif fault == "package-dir-is-src-name-of-target":
        env["SDVCPP_TARGETS"] = "sdvcpp vectors,fake-tool"
    elif fault == "missing-source":
        (stage / "sdv/cpp/src/sdvcpp_vectors.cpp").unlink()
    r = subprocess.run(["bash", "-c", _build_sh_head(bi, stage)], env=env, capture_output=True, text=True)
    assert r.returncode == 3 and word in r.stderr, (r.returncode, r.stdout, r.stderr)


# A stand-in cmake and readelf for the whole build script: the configure step records each -DSDVCPP_SOURCES_<t>=<digest>,
# the build step makes <t> and <t>-test (each printing its digest for --sources; sdvcpp_selftest logs each run and exits as
# SELFTEST_RC says) and their maps, for the targets configured only.
STUB_CMAKE = r'''#!/bin/sh
if [ "$1" = -S ]; then
  for a in "$@"; do
    case "$a" in -DSDVCPP_SOURCES_*) echo "${a#-DSDVCPP_SOURCES_}" >> "$STUB_LOG.defs" ;; esac
  done
  exit 0
fi
B=$2
while IFS= read -r d; do
  t=${d%%=*}
  for v in "$t" "$t-test"; do
    if [ "$t" = sdvcpp_selftest ]; then
      printf '#!/bin/sh\n[ "$1" = --sources ] && { echo %s; exit 0; }\necho ran >> %s.selftest\nexit ${SELFTEST_RC:-0}\n' \
        "${d#*=}" "$STUB_LOG" > "$B/$v"
    else
      printf '#!/bin/sh\necho %s\n' "${d#*=}" > "$B/$v"
    fi
    chmod +x "$B/$v"
    echo map > "$B/$v.map"
  done
done < "$STUB_LOG.defs"
'''


def _run_build_sh(bi, fake, tmp_path, names, selftest_rc=0):
    stage, out, bdir, log = tmp_path / "stage", tmp_path / "out", tmp_path / "bin", tmp_path / "stub"
    for d in (out, bdir):
        d.mkdir()
    bi.stage_sources(stage, names)
    (bdir / "cmake").write_text(STUB_CMAKE, encoding="utf-8")
    (bdir / "readelf").write_text("#!/bin/sh\necho readelf\n", encoding="utf-8")
    for f in ("cmake", "readelf"):
        os.chmod(bdir / f, 0o755)
    sh = (bi.BUILD_SH.replace("cd /src\n", "cd '%s'\n" % stage).replace("/src/sdv/cpp", "%s/sdv/cpp" % stage)
          .replace("B=/tmp/sdvcpp-build", "B='%s/b'" % tmp_path).replace('"/out/', '"%s/' % out))
    (tmp_path / "b").mkdir()
    env = _sh_env(bi, names, PATH=str(bdir) + os.pathsep + os.environ["PATH"], STUB_LOG=str(log), SELFTEST_RC=str(selftest_rc))
    r = subprocess.run(["bash", "-c", sh], env=env, capture_output=True, text=True)
    defs = (tmp_path / "stub.defs").read_text(encoding="utf-8").split() if (tmp_path / "stub.defs").is_file() else []
    ran = (tmp_path / "stub.selftest").read_text(encoding="utf-8").split() if (tmp_path / "stub.selftest").is_file() else []
    return r, defs, ran, sorted(os.listdir(out))


def test_the_build_script_configures_only_the_targets_asked_and_runs_the_self_test_only_when_it_was_built(bi, fake, tmp_path):
    if not POSIX or shutil.which("bash") is None or shutil.which("sha256sum") is None:
        skip_or_fail("the build script is bash with coreutils")
    (tmp_path / "pkg").mkdir()
    r, defs, ran, out = _run_build_sh(bi, fake, tmp_path / "pkg", ["fake_vectors"])
    assert r.returncode == 0, r.stderr
    assert defs == ["fake_vectors=" + bi.sources_sha256("fake_vectors")], defs
    assert ran == [], "no self-test where sdvcpp_selftest was not built"
    assert out == sorted("fake_vectors" + s for s in ("", ".map", ".readelf", ".sources", "-test", "-test.map", "-test.readelf",
                                                      "-test.sources")), out
    (tmp_path / "both").mkdir()
    r, defs, ran, out = _run_build_sh(bi, fake, tmp_path / "both", ["sdvcpp_selftest", "fake-tool"])
    assert r.returncode == 0, r.stderr
    assert sorted(d.split("=")[0] for d in defs) == ["fake-tool", "sdvcpp_selftest"] and ran == ["ran"], (defs, ran)
    (tmp_path / "fails").mkdir()
    r, defs, ran, out = _run_build_sh(bi, fake, tmp_path / "fails", ["sdvcpp_selftest", "fake-tool"], selftest_rc=1)
    assert r.returncode != 0 and ran == ["ran"] and out == [], "a failing self-test leaves nothing in /out"


def test_the_build_passes_each_targets_package_directory_and_caches_a_package_target(bi, fake, stub_docker, capsys):
    pin = stage_build(bi, stub_docker)
    assert bi.main(["build", "--arch", "amd64", "--image", pin, "--unpinned", "--extract",
                    "--targets", "fake_vectors,sdvcpp_vectors"]) == 0, capsys.readouterr().err
    rec = json.loads(capsys.readouterr().out)
    r = [c for c in stub_docker.calls() if c[0] == "run"][0]
    assert "SDVCPP_TARGETS=sdvcpp_vectors,fake_vectors" in r and "SDVCPP_PKGS=src,fakepkg" in r, r
    assert "SDVCPP_DIGESTS=%s,%s" % (bi.sources_sha256("sdvcpp_vectors"), bi.sources_sha256("fake_vectors")) in r
    d = bi.CACHE / "amd64" / "fake_vectors" / bi.sources_sha256("fake_vectors")
    assert sorted(os.listdir(d)) == ["fake_vectors", "fake_vectors-test", "fake_vectors-test.map", "fake_vectors.map"]
    assert rec["targets"]["fake_vectors"]["sources_sha256"] == bi.sources_sha256("fake_vectors")


def test_the_cmake_project_defines_every_target_through_one_function_and_includes_each_package_fragment():
    text = (PKG / "CMakeLists.txt").read_text(encoding="utf-8")
    assert "SDVCPP_TARGETS" not in text, "no fixed list of targets"
    fn = re.search(r"\nfunction\(sdvcpp_target name\)\n(.*?)\nendfunction\(\)\n", text, re.S)
    assert fn is not None
    body = fn.group(1)
    assert 'cmake_parse_arguments(PARSE_ARGV 1 _st "" "" "SOURCES")' in body
    assert re.search(r"if\(NOT DEFINED SDVCPP_SOURCES_\$\{name\}\)\n\s+return\(\)", body), "not asked for: not defined"
    assert 'if(NOT SDVCPP_SOURCES_${name} MATCHES "^[0-9a-f]+$")' in body
    for word in ("add_executable(", "-Wl,-Map=", "$<TARGET_OBJECTS:sdvcpp_clock_real>", "$<TARGET_OBJECTS:sdvcpp_clock_virtual>",
                 '"SDVCPP_SOURCES=\\"${SDVCPP_SOURCES_${name}}\\""', "${CMAKE_CURRENT_LIST_DIR}", "add_dependencies(${name}_main sdvcpp_proto)"):
        assert word in body, word
    assert "target_include_directories(${name}_main SYSTEM PRIVATE ${CMAKE_BINARY_DIR}/gen)" in body
    assert "foreach(_v ${name} ${name}-test)" in body, "each target has its -test variant"
    assert 'set(_s "${CMAKE_CURRENT_LIST_DIR}/${_s}")' in body, "a source is relative to the calling fragment's directory"
    assert ("target_include_directories(${name}_main PRIVATE ${CMAKE_SOURCE_DIR}/lib/include ${CMAKE_CURRENT_LIST_DIR})"
            in body), "the package directory is on the include path"
    assert "if(_st_UNPARSED_ARGUMENTS OR NOT _st_SOURCES)" in body
    assert 'message(FATAL_ERROR "sdvcpp_target(${name} SOURCES <file>...) takes its sources and nothing else")' in body
    assert text.count("add_executable(") == 1 and text.count("-Wl,-Map=") == 1, "the per-target lines stand once, in the function"
    assert "\nsdvcpp_target(sdvcpp_selftest SOURCES src/sdvcpp_selftest.cpp)\nsdvcpp_target(sdvcpp_vectors SOURCES src/sdvcpp_vectors.cpp)\n" in text
    inc = text[text.index("sdvcpp_target(sdvcpp_vectors SOURCES"):]
    assert "file(GLOB _pkgs LIST_DIRECTORIES true RELATIVE ${CMAKE_SOURCE_DIR} ${CMAKE_SOURCE_DIR}/*)" in inc
    assert "list(SORT _pkgs)" in inc and "include(${CMAKE_SOURCE_DIR}/${_pkg}/targets.cmake)" in inc
    loop = inc[inc.index("foreach(_pkg IN LISTS _pkgs)"):]
    assert re.match(r"foreach\(_pkg IN LISTS _pkgs\)\n[^\n]*\n\s+sdvcpp_package\(\$\{_pkg\}\)\n", loop), "each fragment is included"
    assert re.search(r"function\(sdvcpp_package _pkg\)\n\s+include\(\$\{CMAKE_SOURCE_DIR\}/\$\{_pkg\}/targets.cmake\)\nendfunction\(\)",
                     text), "each fragment is included in a function's scope: its variables do not reach the next"


def test_the_readme_states_the_package_target_contract():
    text = (PKG / "README.md").read_text(encoding="utf-8")
    for words in ("sdv/cpp/<pkg>/", "targets.json", '{"targets": [', "targets.cmake", "sdvcpp_target(<t> SOURCES",
                  "nothing follows it on its line",
                  "[a-z0-9_-]+", "every regular file under `sdv/cpp/<pkg>/`", "LC_ALL=C", "`<t>-test`", "--sources",
                  "not defined", "only when", "a symbolic link", "no shared file", "no `set()`", "`PARENT_SCOPE`",
                  "no `.` or `..` part", "not absolute", "stay inside it", "`#include`", "`__pycache__`",
                  "end in `-test` or\n  `_main`", "`RESERVED_NAMES`", "before anything is staged", "`CXX_SUFFIXES`",
                  "`SOURCE_SUFFIXES`", "CMake compiles no `.c` here", "`#import`", "`%:`", "a byte order mark",
                  "`/* */` comments", "for example a line splice", "an included file of another suffix",
                  "an inline `.incbin`", "by the contract",
                  # the --sources answer is each main's own
                  "Each target's main answers `--sources` itself", "the macro `SDVCPP_SOURCES`", "exits 0",
                  "before anything else", "in both variants", "refuses another answer"):
        assert words in " ".join(text.split()) or words in text, words
    flat = " ".join(text.split())
    assert "every file a package target compiles is in its" not in flat, "the check does not see every directive"
    assert "a comment between `#` and `include`" not in flat, "the check reads a comment between # and the directive"


def test_the_package_target_lines_keep_the_files_width_of_120():
    readme = (PKG / "README.md").read_text(encoding="utf-8")
    section = readme[readme.index("## Package targets"):readme.index("The kuksa client's tests")]
    sh = (PKG / "build_image.py").read_text(encoding="utf-8")
    comment = sh[sh.index("# The build in a container of the build image."):sh.index('BUILD_SH = r"""')]
    for where, text in (("README.md, Package targets", section), ("build_image.py, BUILD_SH's comment", comment)):
        wide = [ln for ln in text.splitlines() if len(ln) > 120]
        assert wide == [], (where, wide)


def test_the_protos_are_the_wheels_api_under_their_licence_header():
    names = sorted(p.name for p in (PKG / "proto").iterdir())
    assert names == ["types.proto", "val.proto"], names
    for n in names:
        text = (PKG / "proto" / n).read_text(encoding="ascii")
        assert "SPDX-License-Identifier: Apache-2.0" in text and "kuksa-client 0.6.0" in text
        assert 'syntax = "proto3";' in text and "package kuksa.val.v2;" in text
    val = (PKG / "proto" / "val.proto").read_text(encoding="ascii")
    for rpc in ("rpc GetValue(GetValueRequest) returns (GetValueResponse);",
                "rpc Subscribe(SubscribeRequest) returns (stream SubscribeResponse);",
                "rpc PublishValue(PublishValueRequest) returns (PublishValueResponse);"):
        assert rpc in val, rpc


def test_the_new_files_are_lf_only_and_hold_no_address_of_a_real_network():
    files = [p for p in PKG.rglob("*") if p.is_file()] + [Path(__file__)]
    for p in files:
        raw = p.read_bytes()
        assert b"\r" not in raw, p
        text = raw.decode("utf-8")
        for m in re.finditer(r"(?<![\d.])(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})(?![\d.])", text):
            a, octets = m.group(0), [int(x) for x in m.groups()]
            ok = (a.startswith(("192.0.2.", "198.51.100.", "203.0.113.", "127.")) or a in ("0.0.0.0", "255.255.255.255")
                  or all(o < 10 for o in octets) or octets[0] > 255)
            assert ok, (p, a)


# ============================================================ build_image.py: the .debs, the readelf and link-map reads

def debs_dir(bi, tmp_path, arch="amd64", drop=None, extra=None, lie=None, stray=None, dup=None):
    """A .debs directory in the form check_debs takes: the arch's 15 names, made-up contents, and SHA256SUMS over them."""
    d = tmp_path / ("debs-" + arch)
    d.mkdir(parents=True)
    lines = []
    for name, version in bi.DEB_SET:
        if name == drop:
            continue
        f = d / ("%s_%s_%s.deb" % (name, version, arch))
        f.write_bytes(("made-up %s\n" % name).encode())
        digest = hashlib.sha256(f.read_bytes()).hexdigest()
        if name == lie:
            digest = "0" * 64
        lines.append("%s  %s\n" % (digest, f.name))
        if name == dup:                                    # the same line twice
            lines.append(lines[-1])
    if extra:
        (d / extra).write_bytes(b"made-up extra\n")
        lines.append("%s  %s\n" % (hashlib.sha256(b"made-up extra\n").hexdigest(), extra))
    if stray:                                                  # a .deb beside the set that SHA256SUMS does not list
        (d / stray).write_bytes(b"made-up stray\n")
    (d / "SHA256SUMS").write_text("".join(lines), encoding="utf-8")
    return d


def test_the_deb_set_is_the_snapshots_fifteen_packages(bi):
    names = [n for n, _v in bi.DEB_SET]
    assert len(names) == 15 == len(set(names))
    for n in ("libgrpc++-dev", "libgrpc-dev", "protobuf-compiler", "protobuf-compiler-grpc", "libprotobuf-dev",
              "libabsl-dev", "libre2-dev", "libc-ares-dev"):
        assert n in names, n
    assert dict(bi.DEB_SET)["libprotobuf-dev"] == "3.21.12-8.2ubuntu0.4" and dict(bi.DEB_SET)["libgrpc++-dev"] == "1.51.1-4.1build5"
    assert bi.SNAPSHOT == "20261201T000000Z"


def test_check_debs_takes_a_complete_set_and_names_each_fault(bi, tmp_path, monkeypatch):
    monkeypatch.setattr(bi, "DEBS_SHA256", {})          # made-up contents: the SHA256SUMS pin is checked on its own below
    got = bi.check_debs(debs_dir(bi, tmp_path / "ok", "amd64"), "amd64")
    assert sorted(got) == sorted("%s_%s_amd64.deb" % nv for nv in bi.DEB_SET)
    for kw, word in ((dict(drop="libre2-dev"), "libre2-dev"), (dict(extra="libx_1_amd64.deb"), "libx_1_amd64.deb"),
                     (dict(stray="libstray_1_amd64.deb"), "libstray_1_amd64.deb"), (dict(lie="libcares2"), "libcares2"),
                     (dict(dup="libcares2"), "twice")):
        root = tmp_path / ("bad-" + word)
        root.mkdir()
        with pytest.raises(bi.BuildError, match=re.escape(word)):
            bi.check_debs(debs_dir(bi, root, "amd64", **kw), "amd64")
    root = tmp_path / "arm"
    root.mkdir()
    with pytest.raises(bi.BuildError):
        bi.check_debs(debs_dir(bi, root, "arm64"), "amd64")


def test_check_debs_refuses_a_sums_file_that_is_not_the_pinned_one_and_a_directory_in_the_repo(bi, tmp_path):
    assert bi.DEBS_SHA256 == {"amd64": "dc2f91c827cdc8310f6755bd765c00d7edb1425f65dc926abede6c1fd323847b",
                              "arm64": "f3dbe095b0051b2dfe6fe2f43d59ff4b7b2076595aaace3b130f4102d2e1328e"}
    with pytest.raises(bi.BuildError, match="SHA256SUMS"):
        bi.check_debs(debs_dir(bi, tmp_path, "amd64"), "amd64")
    with pytest.raises(bi.BuildError, match="inside the repo"):
        bi.check_debs(PKG, "amd64")


def test_check_debs_refuses_a_sums_file_that_is_a_symbolic_link(bi, tmp_path, monkeypatch):
    if not POSIX:
        skip_or_fail("the link is made on POSIX only")
    monkeypatch.setattr(bi, "DEBS_SHA256", {})
    d = debs_dir(bi, tmp_path, "amd64")
    (d / "SHA256SUMS").rename(tmp_path / "sums-elsewhere")
    (d / "SHA256SUMS").symlink_to(tmp_path / "sums-elsewhere")
    with pytest.raises(bi.BuildError, match="has no SHA256SUMS"):
        bi.check_debs(d, "amd64")


READELF_OK = """
Dynamic section at offset 0x2d8 contains 26 entries:
  Tag        Type                         Name/Value
 0x0000000000000001 (NEEDED)             Shared library: [libc.so.6]
 0x0000000000000001 (NEEDED)             Shared library: [ld-linux-x86-64.so.2]
 0x000000000000000c (INIT)               0x1000

Version needs section '.gnu.version_r' contains 2 entries:
 Addr: 0x0000000000000000  Offset: 0x000548  Link: 7 (.dynstr)
  000000: Version: 1  File: libc.so.6  Cnt: 3
  0x0010:   Name: GLIBC_2.34  Flags: none  Version: 5
  0x0020:   Name: GLIBC_2.39  Flags: none  Version: 4
  0x0030:   Name: GLIBC_2.4  Flags: none  Version: 3
  0x0040: Version: 1  File: ld-linux-x86-64.so.2  Cnt: 1
  0x0050:   Name: GLIBC_2.3  Flags: none  Version: 2
"""


def test_check_elf_takes_libc_and_the_loader_and_glibc_up_to_2_39(bi):
    assert bi.check_elf(READELF_OK, "amd64") == {"needed": ["libc.so.6", "ld-linux-x86-64.so.2"], "glibc_max": "2.39"}
    arm = READELF_OK.replace("ld-linux-x86-64.so.2", "ld-linux-aarch64.so.1")
    assert bi.check_elf(arm, "arm64")["needed"] == ["libc.so.6", "ld-linux-aarch64.so.1"]
    with pytest.raises(bi.BuildError, match="ld-linux-aarch64"):
        bi.check_elf(arm, "amd64")
    libm = READELF_OK.replace(" (INIT)", " (NEEDED)             Shared library: [libm.so.6]\n 0x000000000000000c (INIT)", 1)
    assert bi.check_elf(libm, "amd64")["needed"] == ["libc.so.6", "ld-linux-x86-64.so.2", "libm.so.6"], "glibc's libm is glibc"


@pytest.mark.parametrize("change, word", [
    (("GLIBC_2.39", "GLIBC_2.40"), "2.40"),
    (("GLIBC_2.34", "GLIBC_2.41"), "2.41"),
    (("GLIBC_2.4 ", "GLIBC_3.1 "), "3.1"),
])
def test_check_elf_refuses_a_glibc_version_above_2_39(bi, change, word):
    with pytest.raises(bi.BuildError, match=re.escape(word)):
        bi.check_elf(READELF_OK.replace(*change), "amd64")


@pytest.mark.parametrize("lib", ["libstdc++.so.6", "libgcc_s.so.1", "libgrpc++.so.1.51", "libcares.so.2", "libssl.so.3",
                                 "libprotobuf.so.32", "libz.so.1", "libatomic.so.1", "ld-linux-aarch64.so.1"])
def test_check_elf_refuses_any_other_needed_library(bi, lib):
    text = READELF_OK.replace(" (INIT)", " (NEEDED)             Shared library: [%s]\n 0x000000000000000c (INIT)" % lib, 1)
    with pytest.raises(bi.BuildError, match=re.escape(lib)):
        bi.check_elf(text, "amd64")


def test_check_elf_refuses_a_binary_that_does_not_need_libc(bi):
    """A binary whose NEEDED holds only the loader (and glibc's libm) is not one of this build's: libc.so.6 is required."""
    no_libc = READELF_OK.replace(" 0x0000000000000001 (NEEDED)             Shared library: [libc.so.6]\n", "", 1)
    assert "[libc.so.6]" not in no_libc
    with_libm = no_libc.replace(" (INIT)", " (NEEDED)             Shared library: [libm.so.6]\n 0x000000000000000c (INIT)", 1)
    for text in (no_libc, with_libm):
        with pytest.raises(bi.BuildError, match="needs"):
            bi.check_elf(text, "amd64")


def test_check_elf_refuses_a_text_with_no_dynamic_section_or_no_glibc_version(bi):
    with pytest.raises(bi.BuildError):
        bi.check_elf("There is no dynamic section in this file.\n", "amd64")
    with pytest.raises(bi.BuildError):
        bi.check_elf(READELF_OK.split("Version needs")[0], "amd64")


MAP = """Archive member included to satisfy reference by file (symbol)

libsdvcpp.a(json.cpp.o)        CMakeFiles/sdvcpp_vectors.dir/src/sdvcpp_vectors.cpp.o (_ZN3sdv4json5parseE)
/usr/lib/gcc/x86_64-linux-gnu/13/libstdc++.a(string-inst.o)
                              libsdvcpp.a(json.cpp.o) (_ZNSs4_Rep)

Memory Configuration

Linker script and memory map

LOAD /usr/lib/x86_64-linux-gnu/Scrt1.o
LOAD CMakeFiles/sdvcpp_vectors.dir/src/sdvcpp_vectors.cpp.o
LOAD CMakeFiles/sdvcpp_clock_real.dir/lib/clock_real.cpp.o
LOAD libsdvcpp.a
"""


def test_the_link_maps_may_differ_only_in_the_clock_object(bi):
    test_map = MAP.replace("sdvcpp_clock_real.dir/lib/clock_real", "sdvcpp_clock_virtual.dir/lib/clock_virtual")
    bi.check_link_maps(MAP, test_map)
    for bad in (MAP, test_map.replace("LOAD libsdvcpp.a", "LOAD libsdvcpp.a\nLOAD CMakeFiles/x.dir/x.cpp.o"),
                test_map.replace("libsdvcpp.a(json.cpp.o)        ", "libsdvcpp.a(sha256.cpp.o)        ")):
        with pytest.raises(bi.BuildError):
            bi.check_link_maps(MAP, bad)


def test_a_package_object_whose_name_holds_clock_virtual_is_not_taken_for_the_clock(bi):
    # only the clock object's line is read as the clock's: a package source may be named so
    view = "LOAD libsdvcpp.a\nLOAD CMakeFiles/fake-tool_main.dir/fakepkg/clock_virtual_view.cpp.o"
    deployed = MAP.replace("LOAD libsdvcpp.a", view)
    test_map = deployed.replace("sdvcpp_clock_real.dir/lib/clock_real", "sdvcpp_clock_virtual.dir/lib/clock_virtual")
    bi.check_link_maps(deployed, test_map)
    with pytest.raises(bi.BuildError, match="differ beyond the clock object"):
        bi.check_link_maps(deployed, test_map.replace("clock_virtual_view", "clock_real_view"))


# ============================================================ build_image.py against a stand-in docker (POSIX)

# The stand-in logs each argument vector and answers from a state file the test writes; `run` of the build image plays the
# build script's outputs into the /out mount (each binary a shell script printing its digest for --sources). No real docker.
STUB_DOCKER = r'''
import json, os, sys
st = os.environ["SDVCPP_STUB_STATE"]
a = sys.argv[1:]
with open(os.path.join(st, "argv.log"), "a") as f:
    f.write(json.dumps(a) + "\n")
s = json.load(open(os.path.join(st, "state.json")))
if a[:2] == ["image", "inspect"]:
    ref = a[-1]
    if "{{.Id}} {{.Os}}/{{.Architecture}}" == a[3]:
        if ref in s.get("present", {}):
            print(s["present"][ref]); sys.exit(0)
        sys.exit(1)
    if "{{.Id}}" == a[3]:
        if ref in s.get("present", {}):
            print(s["present"][ref].split()[0]); sys.exit(0)
        sys.exit(1)
    if "{{json .Config}}" == a[3]:
        print(json.dumps(s.get("config", {}))); sys.exit(0)
if a[0] == "build":
    ctx = a[-1]
    with open(os.path.join(st, "context.json"), "w") as f:
        json.dump(sorted(os.path.relpath(os.path.join(r, n), ctx) for r, _d, ns in os.walk(ctx) for n in ns), f)
    sys.exit(s.get("build_rc", 0))
if a[0] == "save":
    with open(os.path.join(st, "save.tar"), "rb") as f:
        sys.stdout.buffer.write(f.read())
    sys.exit(0)
if a[0] == "run":
    if "--network=none" not in a or "--pull=never" not in a:
        sys.exit(9)
    script = a[-1]
    if "cmake --build" not in script:
        print("\n".join(s.get("probe", ["g++ (Ubuntu 13.3.0-6ubuntu2~24.04.1) 13.3.0", "cmake version 3.28.3",
                                         "OpenSSL 3.0.13 30 Jan 2024 (Library: OpenSSL 3.0.13 30 Jan 2024)"])))
        sys.exit(0)
    if s.get("run_rc"):
        sys.exit(s["run_rc"])
    env = dict(a[i + 1].split("=", 1) for i, w in enumerate(a) if w == "-e")
    out = [a[i + 1].split(":")[0] for i, w in enumerate(a) if w == "-v" and a[i + 1].endswith(":/out")][0]
    builds = os.path.join(st, "builds")
    k = int(open(builds).read()) if os.path.exists(builds) else 0
    open(builds, "w").write(str(k + 1))
    for t, d in zip(env["SDVCPP_TARGETS"].split(","), env["SDVCPP_DIGESTS"].split(",")):
        for v in (t, t + "-test"):
            p = os.path.join(out, v)
            with open(p, "w") as f:
                f.write("#!/bin/sh\necho %s\n" % (s.get("digest_lie") or d))
                if k and s.get("differ_second") in (True, t):
                    f.write("# the second build's bytes\n")
            os.chmod(p, 0o755)
            open(p + ".map", "w").write(s["map"] if v == t else s["map"].replace("clock_real", "clock_virtual"))
            open(p + ".readelf", "w").write(s["readelf"])
            open(p + ".sources", "w").write((s.get("digest_lie") or d) + "\n")
    sys.exit(0)
sys.exit(3)
'''


class StubDocker:
    def __init__(self, root, bi):
        self.state_dir = root / "state"
        self.state_dir.mkdir()
        self.bi = bi

    def state(self, **st):
        st.setdefault("map", MAP)
        st.setdefault("readelf", READELF_OK)
        (self.state_dir / "state.json").write_text(json.dumps(st), encoding="utf-8")

    def calls(self):
        log = self.state_dir / "argv.log"
        return [json.loads(ln) for ln in log.read_text(encoding="utf-8").splitlines()] if log.is_file() else []


@pytest.fixture
def stub_docker(bi, tmp_path, monkeypatch):
    if not POSIX:
        skip_or_fail("the stand-in docker is a POSIX script")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "docker").write_text("#!%s\n%s" % (sys.executable, STUB_DOCKER), encoding="utf-8")
    os.chmod(bindir / "docker", 0o755)
    monkeypatch.setenv("PATH", str(bindir) + os.pathsep + os.environ.get("PATH", ""))
    monkeypatch.setenv("SDVCPP_STUB_STATE", str(tmp_path / "state"))
    monkeypatch.setattr(bi, "CACHE", tmp_path / "cache")
    monkeypatch.setattr(bi, "STAGE_CACHE", tmp_path / "stage")
    return StubDocker(tmp_path, bi)


def aw2_ref():
    """The base by its index digest: the store answers for each member through it (--platform)."""
    return "%s@%s" % ("ghcr.io/autowarefoundation/autoware", images()["autoware2"]["index_digest"])


def aw2_member(arch, platform=None):
    return "%s linux/%s" % (images()["autoware2"][arch]["manifest_digest"], platform or arch)


def test_the_probe_runs_the_arch_member_by_digest_with_no_network_and_no_pull(bi, stub_docker, capsys):
    stub_docker.state(present={aw2_ref(): aw2_member("arm64")})
    assert bi.main(["probe", "--arch", "arm64"]) == 0
    rec = json.loads(capsys.readouterr().out)
    assert rec["probe"] == {"gxx": "g++ (Ubuntu 13.3.0-6ubuntu2~24.04.1) 13.3.0", "cmake": "3.28.3", "openssl": "3.0.13"}
    runs = [c for c in stub_docker.calls() if c[0] == "run"]
    assert runs == [["run", "--rm", "--pull=never", "--network=none", "--platform", "linux/arm64", "--entrypoint", "/bin/bash",
                     aw2_ref(), "-c", bi.PROBE_SH]], runs


def test_the_probe_refuses_a_base_that_is_absent_or_of_another_arch_and_pulls_nothing(bi, stub_docker, capsys):
    for present in ({}, {aw2_ref(): aw2_member("arm64", "amd64")}, {aw2_ref(): "sha256:" + "11" * 32 + " linux/arm64"}):
        stub_docker.state(present=present)
        assert bi.main(["probe", "--arch", "arm64"]) == 1
        assert "nothing is pulled" in capsys.readouterr().err
    assert not [c for c in stub_docker.calls() if c[0] in ("run", "pull", "build")]


def test_build_image_checks_the_debs_first_then_builds_offline_from_a_context_outside_the_repo(bi, stub_docker, tmp_path,
                                                                                                capsys, monkeypatch):
    monkeypatch.setattr(bi, "DEBS_SHA256", {})
    stub_docker.state(present={aw2_ref(): aw2_member("amd64"),
                               bi.TAGS["amd64"]: "sha256:" + "33" * 32 + " linux/amd64"},
                      config={"Labels": {}, "Entrypoint": ["/bin/bash"]})
    bad = tmp_path / "bad"
    bad.mkdir()
    assert bi.main(["build-image", "--arch", "amd64", "--debs", str(debs_dir(bi, bad, "amd64", lie="libgrpc29t64"))]) == 1
    capsys.readouterr()
    assert not [c for c in stub_docker.calls() if c[0] == "build"], "a deb fault is found before any build"
    ok = tmp_path / "ok"
    ok.mkdir()
    rc = bi.main(["build-image", "--arch", "amd64", "--debs", str(debs_dir(bi, ok, "amd64"))])
    builds = [c for c in stub_docker.calls() if c[0] == "build"]
    assert len(builds) == 1, builds
    b = builds[0]
    assert b[:7] == ["build", "-q", "--provenance=false", "--sbom=false", "--pull=false", "--network=none", "--platform"]
    assert b[7] == "linux/amd64" and b[b.index("-t") + 1] == bi.TAGS["amd64"]
    assert not b[-1].startswith(str(REPO)), "the context is outside the repo"
    ctx = json.loads((stub_docker.state_dir / "context.json").read_text(encoding="utf-8"))
    assert ctx == sorted(["Dockerfile"] + ["debs/" + n for n in sorted(os.listdir(ok / "debs-amd64"))]), ctx
    args = dict(b[i + 1].split("=", 1) for i, w in enumerate(b) if w == "--build-arg")
    assert args["SDV_BASE_DIGEST"] == images()["autoware2"]["amd64"]["manifest_digest"]
    assert args["SDV_DEBS_SHA256"] == hashlib.sha256((ok / "debs-amd64" / "SHA256SUMS").read_bytes()).hexdigest()
    assert args["SDV_PROTOC"] == "3.21.12" and args["SDV_GRPC"] == "1.51.1" and args["SDV_SNAPSHOT"] == bi.SNAPSHOT
    assert (args["SDV_GXX"], args["SDV_CMAKE"], args["SDV_OPENSSL"]) == (bi.TOOLCHAIN["gxx"], "3.28.3", "3.0.13")
    assert rc == 1, "the stand-in image carries none of the labels, so the built image's check refuses it"
    assert not list(bi.STAGE_CACHE.glob("cppbuild-image-*")), "the staged context is removed after the build"


def build_image_ok(bi, stub_docker, tmp_path, monkeypatch, **st):
    monkeypatch.setattr(bi, "DEBS_SHA256", {})
    st.setdefault("present", {aw2_ref(): aw2_member("amd64"), bi.TAGS["amd64"]: "sha256:" + "33" * 32 + " linux/amd64"})
    stub_docker.state(config={"Labels": {}, "Entrypoint": ["/bin/bash"]}, **st)
    root = tmp_path / "ok"
    root.mkdir()
    return debs_dir(bi, root, "amd64")


@pytest.mark.parametrize("present", [{}, "other-arch", "other-id"])
def test_build_image_refuses_a_base_absent_or_of_another_arch_before_any_build(bi, stub_docker, tmp_path, capsys, monkeypatch,
                                                                                present):
    """--pull=false does not keep docker build from fetching an absent FROM, so the base's member is checked first."""
    member = {"other-arch": aw2_member("amd64", "arm64"), "other-id": "sha256:" + "11" * 32 + " linux/amd64"}
    debs = build_image_ok(bi, stub_docker, tmp_path, monkeypatch,
                          present={} if present == {} else {aw2_ref(): member[present]})
    assert bi.main(["build-image", "--arch", "amd64", "--debs", str(debs)]) == 1
    assert "nothing is pulled" in capsys.readouterr().err
    assert not [c for c in stub_docker.calls() if c[0] in ("build", "pull")]


def test_build_image_refuses_a_base_whose_toolchain_is_not_the_pinned_one(bi, stub_docker, tmp_path, capsys, monkeypatch):
    debs = build_image_ok(bi, stub_docker, tmp_path, monkeypatch,
                          probe=["g++ (Ubuntu 13.3.0-6ubuntu2~24.04.1) 13.3.0", "cmake version 3.30.0", "OpenSSL 3.0.13 30 Jan 2024"])
    assert bi.main(["build-image", "--arch", "amd64", "--debs", str(debs)]) == 1
    assert "toolchain" in capsys.readouterr().err
    assert not [c for c in stub_docker.calls() if c[0] == "build"]


def test_build_image_refuses_a_deb_in_the_directory_that_its_sums_do_not_list(bi, stub_docker, tmp_path, capsys, monkeypatch):
    debs = build_image_ok(bi, stub_docker, tmp_path, monkeypatch)
    (debs / "libx_1_amd64.deb").write_bytes(b"made-up sixteenth\n")
    assert bi.main(["build-image", "--arch", "amd64", "--debs", str(debs)]) == 1
    assert "libx_1_amd64.deb" in capsys.readouterr().err
    assert not [c for c in stub_docker.calls() if c[0] == "build"]


def test_build_image_labels_the_pinned_sums_digest_not_a_fresh_read(bi, stub_docker, tmp_path, capsys, monkeypatch):
    """When DEBS_SHA256 names the arch's SHA256SUMS, that pinned value is the label (check_debs proved the file equal)."""
    debs = build_image_ok(bi, stub_docker, tmp_path, monkeypatch)
    names = sorted(p.name for p in debs.iterdir() if p.name.endswith(".deb"))
    monkeypatch.setattr(bi, "check_debs", lambda _d, _a: names)
    monkeypatch.setattr(bi, "DEBS_SHA256", {"amd64": "ab" * 32})
    bi.main(["build-image", "--arch", "amd64", "--debs", str(debs)])
    capsys.readouterr()
    b = [c for c in stub_docker.calls() if c[0] == "build"][0]
    args = dict(b[i + 1].split("=", 1) for i, w in enumerate(b) if w == "--build-arg")
    assert args["SDV_DEBS_SHA256"] == "ab" * 32


def save_stream(arch="amd64", cfg=None, platform=None, corrupt=False):
    """A `docker save` tar in the containerd store's form (sdv/arm64/a64scan.py's reading): the manifest and its config
    as blobs/sha256/<hex>. Returns (the manifest digest, the config digest, the tar's bytes)."""
    os_, arch_ = platform or ("linux", arch)
    raw_cfg = json.dumps({"os": os_, "architecture": arch_, "config": cfg or {}}).encode()
    cd = "sha256:" + hashlib.sha256(raw_cfg).hexdigest()
    man = {"schemaVersion": 2, "mediaType": "application/vnd.oci.image.manifest.v1+json",
           "config": {"mediaType": "application/vnd.oci.image.config.v1+json", "digest": cd, "size": len(raw_cfg)}, "layers": []}
    raw_man = json.dumps(man).encode()
    md = "sha256:" + hashlib.sha256(raw_man).hexdigest()
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for digest, raw in ((md, raw_man), (cd, raw_cfg + (b" " if corrupt else b""))):
            info = tarfile.TarInfo("blobs/sha256/" + digest.split(":", 1)[1])
            info.size = len(raw)
            tf.addfile(info, io.BytesIO(raw))
    return md, cd, buf.getvalue()


def test_pin_reads_the_config_from_the_save_stream_and_checks_it(bi, stub_docker, capsys):
    lbl = bi.labels("amd64", images())
    md, cd, tar = save_stream(cfg={"Labels": lbl, "Entrypoint": ["/bin/bash"]})
    (stub_docker.state_dir / "save.tar").write_bytes(tar)
    stub_docker.state()
    assert bi.main(["pin", "--arch", "amd64", "--image", md]) == 0, capsys.readouterr().err
    assert json.loads(capsys.readouterr().out) == {"amd64": {"id": md, "config_digest": cd, "tag": bi.TAGS["amd64"]},
                                                    "labels": {"amd64": lbl}}


@pytest.mark.parametrize("fault", ["labels", "platform", "entrypoint", "config-hash"])
def test_pin_refuses_wrong_labels_platform_entrypoint_or_a_config_that_does_not_hash(bi, stub_docker, capsys, fault):
    lbl = bi.labels("amd64", images())
    cfg = {"Labels": dict(lbl, **{"sdv.cppbuild.cmake": "3.30.0"}) if fault == "labels" else lbl,
           "Entrypoint": ["/bin/sh"] if fault == "entrypoint" else ["/bin/bash"]}
    md, _cd, tar = save_stream(cfg=cfg, platform=("linux", "arm64") if fault == "platform" else None, corrupt=fault == "config-hash")
    (stub_docker.state_dir / "save.tar").write_bytes(tar)
    stub_docker.state()
    assert bi.main(["pin", "--arch", "amd64", "--image", md]) == 1
    assert capsys.readouterr().out == ""


def stage_build(bi, stub_docker, **st):
    pin = "sha256:" + "44" * 32
    stub_docker.state(present={pin: pin + " linux/amd64"}, **st)
    return pin


def test_build_takes_only_the_pinned_image_unless_told_unpinned(bi, stub_docker, capsys, monkeypatch):
    pin = stage_build(bi, stub_docker)
    assert bi.main(["build", "--arch", "amd64", "--image", pin]) == 1
    assert "--unpinned" in capsys.readouterr().err
    assert not [c for c in stub_docker.calls() if c[0] == "run"]
    assert bi.main(["build", "--arch", "amd64", "--image", pin, "--unpinned"]) == 0
    assert json.loads(capsys.readouterr().out)["pinned"] is False
    imgs = images()
    imgs["cppbuild"]["amd64"]["id"] = pin
    monkeypatch.setattr(bi, "load_images", lambda: imgs)
    assert bi.main(["build", "--arch", "amd64", "--image", pin]) == 0
    assert json.loads(capsys.readouterr().out)["pinned"] is True


def test_build_refuses_a_tag_for_the_image_and_runs_nothing(bi, stub_docker, capsys):
    stub_docker.state(present={bi.TAGS["amd64"]: "sha256:" + "44" * 32 + " linux/amd64"})
    assert bi.main(["build", "--arch", "amd64", "--image", bi.TAGS["amd64"], "--unpinned"]) == 1
    assert "never by a tag" in capsys.readouterr().err
    assert not [c for c in stub_docker.calls() if c[0] == "run"]


def test_build_and_sources_take_the_targets_named(bi, stub_docker, capsys):
    pin = stage_build(bi, stub_docker)
    assert bi.main(["build", "--arch", "amd64", "--image", pin, "--unpinned", "--targets", "sdvcpp_selftest"]) == 0
    rec = json.loads(capsys.readouterr().out)
    assert list(rec["targets"]) == ["sdvcpp_selftest"]
    r = [c for c in stub_docker.calls() if c[0] == "run"][0]
    assert "SDVCPP_TARGETS=sdvcpp_selftest" in r and "SDVCPP_DIGESTS=" + bi.sources_sha256("sdvcpp_selftest") in r
    assert bi.main(["build", "--arch", "amd64", "--image", pin, "--unpinned", "--targets", "sdvcpp_made_up"]) == 1
    assert "sdvcpp_made_up" in capsys.readouterr().err
    assert bi.main(["sources", "--target", "sdvcpp_vectors"]) == 0
    assert json.loads(capsys.readouterr().out) == {"sdvcpp_vectors": bi.sources_sha256("sdvcpp_vectors")}
    assert bi.main(["sources"]) == 0
    assert list(json.loads(capsys.readouterr().out)) == sorted(bi.discover_targets()), "exactly the tree's targets"


def test_build_runs_the_image_by_id_with_no_network_and_the_sources_read_only(bi, stub_docker, capsys):
    pin = stage_build(bi, stub_docker)
    assert bi.main(["build", "--arch", "amd64", "--image", pin, "--extract", "--unpinned"]) == 0, capsys.readouterr().err
    rec = json.loads(capsys.readouterr().out)
    runs = [c for c in stub_docker.calls() if c[0] == "run"]
    assert len(runs) == 1
    r = runs[0]
    assert r[:6] == ["run", "--rm", "--pull=never", "--network=none", "--platform", "linux/amd64"], r
    assert r[r.index("--entrypoint") + 1] == "/bin/bash" and r[-3:-1] == [pin, "-c"] and r[-1] == bi.BUILD_SH
    mounts = [r[i + 1] for i, w in enumerate(r) if w == "-v"]
    assert any(m.endswith(":/src:ro") for m in mounts) and any(m.endswith(":/out") for m in mounts), mounts
    assert all(not m.startswith(str(REPO)) for m in mounts), "the sources are staged outside the repo"
    assert r[r.index("--user") + 1] == "%d:%d" % (os.getuid(), os.getgid())
    for t in TARGETS:
        d = bi.CACHE / "amd64" / t / bi.sources_sha256(t)
        assert sorted(os.listdir(d)) == sorted([t, t + "-test", t + ".map", t + "-test.map"]), os.listdir(d)
        for b in (t, t + "-test"):                         # extracted executable, whatever the copy's default mode
            assert stat.S_IMODE(os.stat(d / b).st_mode) == 0o755, (b, oct(os.stat(d / b).st_mode))
        assert rec["targets"][t]["sources_sha256"] == bi.sources_sha256(t)
        assert rec["targets"][t]["elf"][t] == {"needed": ["libc.so.6", "ld-linux-x86-64.so.2"], "glibc_max": "2.39"}


def test_the_self_test_is_a_build_step(bi):
    """The build script runs sdvcpp_selftest, when it is among the targets built, after the build and before anything is
    copied to /out, under `set -e`, so a self-test that fails fails the build and leaves no binary (the stand-in run above
    shows it runs only when built)."""
    sh = bi.BUILD_SH
    assert sh.lstrip().startswith("set -euo pipefail")
    i_build = sh.index("cmake --build")
    i_self = sh.index('"$B/sdvcpp_selftest"')
    i_copy = sh.index("/out/")
    assert i_build < i_self < i_copy, (i_build, i_self, i_copy)
    # the self-test is a line of its own between the build and the copy loop: no `|| true`, no argument that turns it into
    # another run (a mutant that ordered the same three words still passed the ordering above)
    assert ('\ncmake --build "$B" -j "$(nproc)"\ncase ",$SDVCPP_TARGETS," in *,sdvcpp_selftest,*) "$B/sdvcpp_selftest" ;; esac\n'
            'for t in') in sh


def test_the_build_script_stops_on_a_sources_digest_that_is_not_the_one_given(bi):
    sh = bi.BUILD_SH
    assert '  [ "$got" = "${D[$i]}" ] || { echo "sources of $t: $got, not ${D[$i]}" >&2; exit 3; }\n' in sh
    assert sh.index('[ "$got" = "${D[$i]}" ] ||') < sh.index("cmake -S")


@pytest.mark.parametrize("st, word", [
    ({"run_rc": 1}, "exit 1"),
    ({"digest_lie": "f" * 64}, "--sources"),
    ({"readelf": READELF_OK.replace("GLIBC_2.39", "GLIBC_2.40")}, "2.40"),
    # a map with no clock object (one that loads a clock_virtual.o of its own in both maps is the same map)
    ({"map": MAP.replace("LOAD CMakeFiles/sdvcpp_clock_real.dir/lib/clock_real.cpp.o\n", "")}, "link map"),
])
def test_a_failed_build_or_a_binary_that_fails_a_check_leaves_no_cache_entry(bi, stub_docker, capsys, st, word):
    pin = stage_build(bi, stub_docker, **st)
    assert bi.main(["build", "--arch", "amd64", "--image", pin, "--extract", "--unpinned"]) == 1
    assert word in capsys.readouterr().err
    assert not (bi.CACHE / "amd64").exists() or not any((bi.CACHE / "amd64").rglob("sdvcpp_selftest"))


def test_build_refuses_an_image_absent_by_its_id_or_of_another_arch(bi, stub_docker, capsys):
    pin = "sha256:" + "44" * 32
    for present in ({}, {pin: pin + " linux/arm64"}):
        stub_docker.state(present=present)
        assert bi.main(["build", "--arch", "amd64", "--image", pin, "--unpinned"]) == 1
        capsys.readouterr()
    stub_docker.state(present={bi.TAGS["amd64"]: pin + " linux/amd64", "sdv-cppbuild:made-up": pin + " linux/amd64"})
    for tag in (bi.TAGS["amd64"], "sdv-cppbuild:made-up", "44" * 32):
        assert bi.main(["build", "--arch", "amd64", "--image", tag, "--unpinned"]) == 1
        assert "never by a tag" in capsys.readouterr().err, tag
    assert not [c for c in stub_docker.calls() if c[0] == "run"]


def test_build_twice_compares_every_binarys_sha256(bi, stub_docker, capsys):
    pin = stage_build(bi, stub_docker)
    assert bi.main(["build", "--arch", "amd64", "--image", pin, "--twice", "--unpinned"]) == 0, capsys.readouterr().err
    rec = json.loads(capsys.readouterr().out)
    assert rec["reproducible"] is True and "second" not in rec
    assert len([c for c in stub_docker.calls() if c[0] == "run"]) == 2


def test_build_twice_says_when_the_second_builds_bytes_differ(bi, stub_docker, capsys):
    pin = stage_build(bi, stub_docker, differ_second=True)
    assert bi.main(["build", "--arch", "amd64", "--image", pin, "--twice", "--unpinned"]) == 0, capsys.readouterr().err
    rec = json.loads(capsys.readouterr().out)
    assert rec["reproducible"] is False
    for t in TARGETS:
        assert rec["second"][t][t] != rec["targets"][t]["sha256"][t]


def test_build_twice_compares_the_last_target_too(bi, stub_docker, capsys):
    """Only the second target's second build differs: the record says not reproducible and names its bytes."""
    pin = stage_build(bi, stub_docker, differ_second="sdvcpp_vectors")
    assert bi.main(["build", "--arch", "amd64", "--image", pin, "--twice", "--unpinned"]) == 0, capsys.readouterr().err
    rec = json.loads(capsys.readouterr().out)
    assert rec["reproducible"] is False
    assert rec["second"]["sdvcpp_selftest"] == rec["targets"]["sdvcpp_selftest"]["sha256"]
    assert rec["second"]["sdvcpp_vectors"]["sdvcpp_vectors"] != rec["targets"]["sdvcpp_vectors"]["sha256"]["sdvcpp_vectors"]


# ============================================================ images.json, tooling.yml, licences.md (everywhere)

HEX64 = re.compile(r"sha256:[0-9a-f]{64}\Z")


def test_the_cppbuild_entry_pins_both_arches_by_id_and_config_digest_with_their_labels(bi):
    e = images()["cppbuild"]
    assert set(e) >= {"about", "amd64", "arm64", "labels"}, set(e)
    aw2 = images()["autoware2"]
    for arch in ("amd64", "arm64"):
        assert set(e[arch]) == {"id", "config_digest", "tag"}
        assert HEX64.match(e[arch]["id"]) and HEX64.match(e[arch]["config_digest"]), e[arch]
        assert e[arch]["tag"] == bi.TAGS[arch]
        lbl = e["labels"][arch]
        assert set(lbl) == set(bi.LABEL_KEYS)
        assert lbl["sdv.cppbuild.base_digest"] == aw2[arch]["manifest_digest"]
        assert lbl["sdv.cppbuild.debs_sha256"] == bi.DEBS_SHA256[arch] and lbl["sdv.cppbuild.snapshot"] == bi.SNAPSHOT
        assert lbl["sdv.cppbuild.protoc"] == "3.21.12" and lbl["sdv.cppbuild.grpc"] == "1.51.1"
        assert lbl["sdv.cppbuild.arch"] == arch
        assert lbl == bi.labels(arch, images()), "the pinned labels are the ones build-image gives and pin checks"
    for words in ("Dockerfile.build", "never pushed", "by ID", "no project source"):
        assert words in e["about"], words


def test_the_cppbuild_entry_pins_each_targets_deployed_binary_of_this_trees_sources(bi):
    """Each binary is pinned by sha256 once two builds agree; the deploy set's manifest takes the arm64
    pin, and the board checks the copied binary against it. A change under sdv/cpp is a rebuild of both arches and a
    new pin: this fails until the pin names the tree's sources. The keys are exactly the tree's targets, the common two and
    each package directory's: no stray key, none missing."""
    pins = images()["cppbuild"]["binaries"]
    assert sorted(pins) == ["amd64", "arm64"], sorted(pins)
    targets = bi.discover_targets()
    for arch in ("amd64", "arm64"):
        assert sorted(pins[arch]) == sorted(targets), pins[arch]
        for t in targets:
            assert sorted(pins[arch][t]) == ["sha256", "sources_sha256"], pins[arch][t]
            assert pins[arch][t]["sources_sha256"] == bi.sources_sha256(t), (arch, t, "the pin is not this tree's sources")
            assert re.fullmatch(r"[0-9a-f]{64}", pins[arch][t]["sha256"]), pins[arch][t]
    readme = (PKG / "README.md").read_text(encoding="utf-8")
    assert "cppbuild.binaries" in readme and "a new pin" in readme


def test_the_cppbuild_entry_stands_before_ctlcpp_and_the_arm64_member_of_2_1_0_carries_its_pull_date():
    keys = list(images())
    assert keys.index("cppbuild") + 1 == keys.index("ctlcpp"), keys
    assert images()["autoware2"]["arm64"]["pulled"] == "2026-12-12"


def test_the_cppbuild_entry_is_in_no_group_the_stack_pulls_builds_bundles_or_scans():
    imgs = images()
    for group in ("upstream", "local", "base", "test_only", "connector", "bridge"):
        assert "cppbuild" not in imgs[group], group


def _mypy_block(text):
    start = text.index("      - name: mypy")
    return text[start:text.index("\n  pytest:", start)]


def test_ci_checks_sdv_cpp_in_the_mypy_call_and_its_build_image_on_a_line_of_its_own():
    block = _mypy_block(TOOLING.read_text(encoding="utf-8"))
    main = block[block.index("mypy --no-incremental --exclude"):block.index("for f in")]
    excluded = re.search(r"--exclude '([^']+)'", main)
    assert excluded is not None and re.search(excluded.group(1), "sdv/cpp/build_image.py")
    assert not re.search(excluded.group(1), "sdv/cpp/other.py")
    if re.search(r"\ssdv/cpp\s", main):
        # mypy refuses a directory whose every .py the exclude drops ("There are no .py[i] files in directory")
        assert [p for p in PKG.rglob("*.py") if not re.search(excluded.group(1), p.relative_to(REPO).as_posix())], main
    else:
        assert [p.name for p in PKG.rglob("*.py")] == ["build_image.py"], "sdv/cpp holds another .py: it joins the call"
    assert "\n          mypy --no-incremental sdv/cpp/build_image.py\n" in block


def test_licences_name_the_protos_and_every_library_linked_into_a_deployed_binary():
    text = LICENCES.read_text(encoding="utf-8")
    rows = {ln.split("|")[1].strip(): ln for ln in text.splitlines() if ln.startswith("| ")}
    proto = rows.get("kuksa.val.v2 API (`val.proto`, `types.proto`)")
    assert proto is not None and "Apache-2.0" in proto and "kuksa-client 0.6.0" in proto and "sdv/cpp/proto" in proto
    for name, version in (("gRPC C++ (with upb and address_sorting)", "1.51.1"), ("Protocol Buffers C++ runtime", "3.21.12"),
                          ("Abseil C++", "20220623.1"), ("RE2", "20230301"), ("c-ares", "1.27.0"), ("OpenSSL", "3.0.13"),
                          ("zlib", "1.3")):
        row = rows.get(name)
        assert row is not None, name
        assert version in row and "statically" in row and "to be confirmed" in row, row


def test_the_readme_names_the_grpc_python_the_kuksa_tests_need():
    """The kuksa and proto tests need grpcio, grpc_tools and kuksa-client 0.6.0 (WSL's probe venv; CI's venv has no gRPC):
    under SDVCPP_REQUIRED=1 the venv is a prerequisite, so the README names it."""
    text = (PKG / "README.md").read_text(encoding="utf-8")
    assert "~/sdv-cache/probe-venv" in text and "SDVCPP_GRPC_PYTHON" in text


# ============================================================ the binaries (WSL, this tree's amd64 build)

def test_the_binaries_the_tests_run_are_every_target_of_the_tree_a_packages_included(bi, fake, tmp_path):
    targets = list(bi.discover_targets())
    assert targets[2:] == ["fake-tool", "fake_vectors"]
    for t in targets:
        d = tmp_path / "cache" / "amd64" / t / bi.sources_sha256(t)
        write_tree(d, {n: "made-up\n" for n in (t, t + "-test", t + ".map", t + "-test.map")})
    out, missing = cached_binaries(bi, tmp_path / "cache", "amd64")
    assert missing == [] and sorted(out) == sorted(t + s for t in targets for s in ("", "-test", ".map", "-test.map"))
    (tmp_path / "cache" / "amd64" / "fake-tool" / bi.sources_sha256("fake-tool") / "fake-tool.map").unlink()
    assert [n for n, _d in cached_binaries(bi, tmp_path / "cache", "amd64")[1]] == ["fake-tool.map"]


def test_each_binary_prints_this_trees_sources_digest(bi, cpp):
    for t in bi.discover_targets():
        for v in (t, t + "-test"):
            p = subprocess.run([str(cpp[v]), "--sources"], capture_output=True, text=True, timeout=60)
            assert p.returncode == 0 and p.stdout.strip() == bi.sources_sha256(t), (v, p.stdout, p.stderr)


def test_the_self_test_passes(cpp):
    p = subprocess.run([str(cpp["sdvcpp_selftest"])], capture_output=True, text=True, timeout=300,
                       env={"PATH": "/usr/bin:/bin", "LANG": "C"})
    assert p.returncode == 0, p.stdout[-2000:] + p.stderr[-2000:]
    assert p.stdout.strip().splitlines()[-1] == "sdvcpp_selftest: ok", p.stdout[-500:]


def test_each_binary_needs_only_glibc_at_2_39_or_below(bi, cpp):
    if shutil.which("readelf") is None:
        skip_or_fail("no readelf on PATH")
    for t in bi.discover_targets():
        for v in (t, t + "-test"):
            text = subprocess.run(["readelf", "-d", "-V", "--wide", str(cpp[v])], capture_output=True, text=True,
                                  timeout=60).stdout
            got = bi.check_elf(text, ARCH)
            assert "libc.so.6" in got["needed"] and set(got["needed"]) <= {"libc.so.6", "libm.so.6", "ld-linux-x86-64.so.2"}, got


def test_the_cached_binaries_of_this_tree_hash_to_the_pin(bi, cpp):
    """The amd64 binaries the tests run and the arm64 ones the deploy set carries are the pinned bytes: every target of
    the tree, a package directory's included."""
    pins = images()["cppbuild"]["binaries"]
    for t in bi.discover_targets():
        for arch in ("amd64", "arm64"):
            b = CACHE_ROOT / arch / t / bi.sources_sha256(t) / t
            if not b.is_file():
                skip_or_fail("no %s %s in the cache for this tree: build_image.py build --arch %s --extract" % (arch, t, arch))
            assert hashlib.sha256(b.read_bytes()).hexdigest() == pins[arch][t]["sha256"], (arch, t)


def test_each_targets_two_link_maps_differ_only_in_the_clock_object(bi, cpp):
    for t in bi.discover_targets():
        deployed = cpp[t + ".map"].read_text(encoding="utf-8", errors="replace")
        test = cpp[t + "-test.map"].read_text(encoding="utf-8", errors="replace")
        assert "clock_real.cpp.o" in deployed and "clock_virtual" not in deployed
        assert "clock_virtual.cpp.o" in test and "clock_real" not in test
        bi.check_link_maps(deployed, test)


# --- JSON ---------------------------------------------------------------------------------------------------------------

JSON_DOCS = [
    '{"b":1,"a":[1,2.5,-0.0,1e16,1e-05,123456789.125,0.1,true,false,null],"c":{}}',
    '  [ "\\u00e9t\\u00e9", "\\ud83d\\ude00", "\\n\\t\\r\\b\\f\\"\\\\/", "\\u007f\\u0001\\u001f", "~ !" ]  ',
    '{"z":{"y":[[],[{}]],"x":-9223372036854775808},"\\u00e9":0,"A":1e300,"m":-1.5e-300,"k":9223372036854775807}',
    '"caf\xc3\xa9 \xe2\x82\xac \xf0\x9f\x9a\x97"',
    '[0.30000000000000004,1.0,100.0,1e+22,12345678901234567890.0,5e-324,1.7976931348623157e308]',
    '{"image_id":"sha256:0123","scenario":"demo","result":"PASS","n":[3,2,1]}',
    '[1e15,1e16,123456789012345.0,1234567890123456.0,9999999999999998.0,1e-4,1e-5]',     # repr's switch to an exponent at 1e16
    "[" + "{}," * 100 + "{}]", "[" + "[]," * 100 + "[]]",         # an empty container gives its level back: 101 of them, 1 deep
    '["\\u00E9t\\u00C9", "\\uD83D\\uDE00", "\\u007F\\u001F\\uABCD\\uFFFD"]',     # uppercase hex digits, which json.loads takes
    '["\\udbff\\udfff", "\\uDBFF\\uDFFF"]',                                  # the top surrogate pair, U+10FFFF
]


def test_json_writer_equals_python_dumps_on_every_document(cpp):
    cases = [{"op": "json", "text": t, "max_bytes": 65536, "sort_keys": s} for t in JSON_DOCS for s in (False, True)]
    for c, got in zip(cases, vectors(cpp, cases)):
        want = json.dumps(json.loads(c["text"]), separators=(",", ":"), sort_keys=c["sort_keys"])
        assert got == {"ok": True, "out": want}, (c, got)
    assert all("\\u" in json.dumps(json.loads(t)) for t in JSON_DOCS[1:2] + JSON_DOCS[3:4])


NOT_UTF_8 = [b"\xff", b"a\xc3", b"\xe2\x82A", b"\xed\xa0\x80", b"\xf0\x9f\x98", b"\xc0\xaf", b"\xf4\x90\x80\x80",
             b"ok \xc3\xa9 \x80\xbf\xfe"]


def test_json_writer_writes_each_byte_that_is_not_utf_8_as_python_surrogateescape_does(cpp):
    """A string the library holds that is not UTF-8 (a child's output in a log record) is written one \\udcXX escape per
    byte not UTF-8, as json.dumps writes the str that bytes.decode('utf-8', 'surrogateescape') gives."""
    got = vectors(cpp, [{"op": "json-string", "hex": b.hex()} for b in NOT_UTF_8])
    for b, g in zip(NOT_UTF_8, got):
        assert g == {"out": json.dumps(b.decode("utf-8", "surrogateescape"))}, (b, g)


def test_json_the_header_says_sort_keys_is_pythons_order_for_utf_8_keys_only():
    """The writer sorts keys by their bytes: Python's order for UTF-8 keys, not for a key holding a byte that is not UTF-8
    (Python sorts its surrogateescape U+DC80..U+DCFF below U+E000). No reader path builds such a key; the header says so."""
    hpp = " ".join((PKG / "lib" / "include" / "sdvcpp" / "json.hpp").read_text(encoding="utf-8").replace("//", " ").split())
    assert "Python's for keys that are UTF-8 only" in hpp and "U+DC80..U+DCFF below U+E000" in hpp
    # the case the header names: Python puts the escaped byte 0xFF first, the bytes put U+E000's UTF-8 first
    assert sorted(["\ue000", b"\xff".decode("utf-8", "surrogateescape")]) == ["\udcff", "\ue000"]
    assert sorted([b"\xff", "\ue000".encode("utf-8")]) == [b"\xee\x80\x80", b"\xff"]


def test_json_a_duplicate_key_is_refused_where_python_keeps_the_last(cpp):
    for text in ('{"a":1,"a":2}', '{"x":{"a":1,"b":2,"a":3}}', '[{"k":1},{"k":2,"k":2}]'):
        got = one(cpp, {"op": "json", "text": text, "max_bytes": 4096, "sort_keys": False})
        assert got["ok"] is False and "duplicate key" in got["error"], (text, got)
        json.loads(text)                                   # Python takes it (the last value wins): the C++ reader is stricter
    assert one(cpp, {"op": "json", "text": '{"a":1,"b":{"a":2}}', "max_bytes": 4096, "sort_keys": False})["ok"] is True


def test_json_a_document_over_the_bound_is_refused(cpp):
    doc = '{"k":"' + "x" * 100 + '"}'
    got = vectors(cpp, [{"op": "json", "text": doc, "max_bytes": len(doc), "sort_keys": False},
                        {"op": "json", "text": doc, "max_bytes": len(doc) - 1, "sort_keys": False},
                        {"op": "json", "text": "[" * 65 + "]" * 65, "max_bytes": 4096, "sort_keys": False},
                        {"op": "json", "text": "[" * 64 + "1" + "]" * 64, "max_bytes": 4096, "sort_keys": False},
                        {"op": "json", "text": "[" * 64 + "[]" + "]" * 64, "max_bytes": 4096, "sort_keys": False}])
    assert got[3]["ok"] is True, "64 arrays around a scalar are 64 deep: a scalar is not a level"
    assert got[4]["ok"] is False and "too deep" in got[4]["error"], got[4]
    assert got[0]["ok"] is True
    assert got[1]["ok"] is False and "too large" in got[1]["error"], got[1]
    assert got[2]["ok"] is False and "too deep" in got[2]["error"], got[2]


@pytest.mark.parametrize("text, word", [
    ("NaN", "unexpected"), ('{"a":Infinity}', "unexpected"), ("[1,]", "unexpected"), ('{"a":1,}', "key expected"),
    ("1 2", "extra data"), ("", "value expected"), ('"\xff"', "UTF-8"), ('"\\ud800"', "lone surrogate escape"),
    ('"\\udc00"', "lone surrogate escape"), ('"a\\udc00"', "lone surrogate escape"), ('"\\udfff"', "lone surrogate escape"),
    ('"\\udc00\\ud800"', "lone surrogate escape"), ('"\\ud800A"', "lone surrogate escape"),
    ('"\\udbff\\ud800"', "lone surrogate escape"),                                   # a high half not followed by a low one
    ('"\\ud800\\ue000"', "lone surrogate escape"),                                   # a "low half" just above the range
    ("9223372036854775808", "out of range"), ("1e400", "out of range"), ('"a\x01"', "control character"),
    ("\f1", "unexpected"), ("1\f", "extra data"), ('"\x1f"', "control character"), ('"\x00"', "control character"),
    ('"\xe0\x80\x80"', "UTF-8"), ('"\xed\xa0\x80"', "UTF-8"), ('"\xf4\x90\x80\x80"', "UTF-8"),   # overlong, encoded surrogate, > U+10FFFF
])
def test_json_the_reader_refuses_what_strict_json_refuses(cpp, text, word):
    got = one(cpp, {"op": "json", "text_hex": text.encode("latin-1").hex(), "max_bytes": 4096, "sort_keys": False})
    assert got["ok"] is False and word in got["error"], (text, got)


def test_json_the_duplicate_key_check_costs_one_lookup_a_key(cpp):
    """An object of as many short keys as the 1 MiB bound holds parses well inside a bound a linear scan per key cannot
    meet (its cost grows with the square of the keys): a statement read from stdin is bounded in time, not only in bytes.
    The bound is a design value, wide enough for a loaded machine."""
    alpha = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
    keys = [a + b + c + d for a in alpha for b in alpha for c in alpha for d in alpha[:30]][:116000]
    doc = "{" + ",".join('"%s":0' % k for k in keys) + "}"
    assert len(doc) <= 1 << 20
    got = one(cpp, {"op": "json", "text": doc, "max_bytes": 1 << 20, "sort_keys": False}, timeout=5)
    assert got["ok"] is True and got["out"] == doc


# --- sha256 and serial_kind ---------------------------------------------------------------------------------------------

def test_sha256_equals_hashlib(cpp):
    datas = [b"", b"abc", bytes(range(256)) * 5, b"a" * 55, b"a" * 56, b"a" * 63, b"a" * 64, b"a" * 65, b"\x00" * 1000]
    got = vectors(cpp, [{"op": "sha256", "hex": d.hex()} for d in datas])
    assert [g["sha256"] for g in got] == [hashlib.sha256(d).hexdigest() for d in datas]


SERIALS = ["emulator-5554", "R58M123ABC", "a.b_c-d", "192.0.2.2:5555", "0.0.0.0:1", "255.255.255.255:65535", "256.1.1.1:5555",
           "192.0.2.4:65536", "192.0.2.4:0", "127.0.0.01:5", "127.01.0.1:5", "192.0.2.4:05", "localhost:5555", "localhost:65536",
           "localhost:0", "localhost", "192.0.2.4", "-x", "a b", "a;b", "", "::1:5555", "host.invalid:5555", "192.0.2.4:5555\n",
           "\u00e9", "1.2.3:5", "198.51.100.300:1", "203.0.113.7:99999", "LOCALHOST:5555", "x" * 300]


def test_serial_kind_equals_vhal_forms(cpp, aaos):
    vf = aaos[0]
    got = vectors(cpp, [{"op": "serial-kind", "serial": s} for s in SERIALS])
    for s, g in zip(SERIALS, got):
        try:
            want = {"kind": vf.serial_kind(s)}
        except vf.FormRefused:
            want = {"refused": True}
        assert {k: (True if k == "refused" else v) for k, v in g.items()} == want, (s, g)
        if "refused" in g:
            assert s == "" or s not in g["refused"], "a refusal never echoes the serial"


# --- the guarded read, flock and the log --------------------------------------------------------------------------------

def test_read_takes_a_regular_file_and_bounds_its_size(cpp, tmp_path):
    f = tmp_path / "f.bin"
    f.write_bytes(b"made-up\x00bytes\n" * 10)
    got = vectors(cpp, [{"op": "read", "path": str(f), "max": 140}, {"op": "read", "path": str(f), "max": 139},
                        {"op": "read", "path": str(tmp_path / "none"), "max": 10},
                        {"op": "read", "path": str(f) + "/x", "max": 10}])      # a path through a regular file: ENOTDIR
    assert got[0] == {"ok": True, "sha256": hashlib.sha256(f.read_bytes()).hexdigest(), "size": 140}
    assert got[1] == {"ok": False, "error": "too-large"} and got[2] == {"ok": False, "error": "missing"}
    assert got[3] == {"ok": False, "error": "missing"}, got[3]


def test_read_refuses_a_symbolic_link(cpp, tmp_path):
    f = tmp_path / "f"
    f.write_bytes(b"x")
    (tmp_path / "link").symlink_to(f)
    assert one(cpp, {"op": "read", "path": str(tmp_path / "link"), "max": 10}) == {"ok": False, "error": "link"}


def test_read_refuses_a_fifo_and_a_directory(cpp, tmp_path):
    fifo = tmp_path / "fifo"
    os.mkfifo(fifo)
    got = vectors(cpp, [{"op": "read", "path": str(fifo), "max": 10}, {"op": "read", "path": str(tmp_path), "max": 10}],
                  timeout=20)
    assert got == [{"ok": False, "error": "not-regular"}] * 2


def test_flock_is_non_blocking(cpp, tmp_path):
    import fcntl                                      # POSIX only: Windows collects this module and skips
    lock = tmp_path / "ota-pi5.lock"
    fd = os.open(str(lock), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        assert one(cpp, {"op": "flock", "path": str(lock)}, timeout=10) == {"taken": False}
    finally:
        os.close(fd)
    assert one(cpp, {"op": "flock", "path": str(lock)}, timeout=10) == {"taken": True}


def test_flock_refuses_a_link_at_the_lock_path(cpp, tmp_path):
    (tmp_path / "elsewhere").write_bytes(b"")
    (tmp_path / "x.lock").symlink_to(tmp_path / "elsewhere")
    got = one(cpp, {"op": "flock", "path": str(tmp_path / "x.lock")}, timeout=10)
    assert got == {"error": "link"}, got


def test_the_log_appends_one_compact_line_per_record_as_python_writes_it(cpp, tmp_path):
    p = tmp_path / "ota-pi5.jsonl"
    p.write_bytes(b'{"before":1}\n')
    recs = [{"t": 1.5, "event": "refused", "check": "lock", "z": None, "a": ["\u00e9", 2]}, {"b": True, "a": {}}]
    assert one(cpp, {"op": "log", "path": str(p), "records": recs}) == {"ok": True}
    want = b'{"before":1}\n' + "".join(json.dumps(r, sort_keys=True, separators=(",", ":")) + "\n" for r in recs).encode()
    assert p.read_bytes() == want


def test_the_log_and_the_lock_are_created_for_their_owner_only(cpp, tmp_path):
    log, lock = tmp_path / "ota-pi5.jsonl", tmp_path / "ota-pi5.lock"
    old = os.umask(0)
    try:
        assert one(cpp, {"op": "log", "path": str(log), "records": [{"a": 1}]}) == {"ok": True}
        assert one(cpp, {"op": "flock", "path": str(lock)}, timeout=10) == {"taken": True}
    finally:
        os.umask(old)
    assert stat.S_IMODE(os.stat(log).st_mode) == 0o600 and stat.S_IMODE(os.stat(lock).st_mode) == 0o600


def test_the_log_refuses_a_link(cpp, tmp_path):
    (tmp_path / "real").write_bytes(b"")
    (tmp_path / "log.jsonl").symlink_to(tmp_path / "real")
    got = one(cpp, {"op": "log", "path": str(tmp_path / "log.jsonl"), "records": [{"a": 1}]})
    assert got["ok"] is False and (tmp_path / "real").read_bytes() == b""


def test_the_log_refuses_a_fifo_and_does_not_wait_for_a_reader(cpp, tmp_path):
    fifo = tmp_path / "log.jsonl"
    os.mkfifo(fifo)
    case = {"op": "log", "path": str(fifo), "records": [{"a": 1}]}
    assert one(cpp, case, timeout=20)["ok"] is False
    fd = os.open(str(fifo), os.O_RDONLY | os.O_NONBLOCK)
    try:
        assert one(cpp, case, timeout=20)["ok"] is False and os.read(fd, 10) == b""
    finally:
        os.close(fd)


# --- the runner ---------------------------------------------------------------------------------------------------------

def test_runner_passes_argv_without_a_shell(cpp):
    got = one(cpp, {"op": "run", "argv": ["/bin/echo", "a b", "$HOME;x", "*", "`id`"], "timeout_s": 10})
    assert got["status"] == "exit" and got["code"] == 0, got
    assert bytes.fromhex(got["stdout_hex"]) == b"a b $HOME;x * `id`\n"


def test_runner_environment_is_the_fixed_one(cpp):
    env = {"PATH": "/usr/bin:/bin", "LANG": "C", "SDVCPP_TEST_LEAK": "made-up", "LD_PRELOAD": ""}
    got = one(cpp, {"op": "run", "argv": ["/usr/bin/env"], "timeout_s": 10}, env=env)
    assert bytes.fromhex(got["stdout_hex"]).decode().splitlines() == FIXED_ENV, got
    got = one(cpp, {"op": "run", "argv": ["/usr/bin/env"], "env": ["A=1"], "timeout_s": 10}, env=env)
    assert bytes.fromhex(got["stdout_hex"]).decode().splitlines() == ["A=1"], got


def test_runner_writes_stdin_bytes_and_reads_both_streams(cpp):
    data = bytes(range(256)) * 300
    got = vectors(cpp, [{"op": "run", "argv": ["/bin/cat"], "stdin_hex": data.hex(), "timeout_s": 20},
                        {"op": "run", "argv": ["/bin/sh", "-c", "echo out; echo err >&2"], "timeout_s": 10},
                        {"op": "run", "argv": ["/bin/sh", "-c", "echo out; echo err >&2"], "merge_stderr": True, "timeout_s": 10}])
    assert bytes.fromhex(got[0]["stdout_hex"]) == data
    assert bytes.fromhex(got[1]["stdout_hex"]) == b"out\n" and bytes.fromhex(got[1]["stderr_hex"]) == b"err\n"
    assert bytes.fromhex(got[2]["stdout_hex"]) == b"out\nerr\n" and got[2]["stderr_hex"] == ""


def test_runner_a_child_that_reads_no_stdin_gives_the_writer_epipe_never_a_sigpipe(cpp):
    """4 MiB to a child that exits without reading fills the pipe and meets a closed end: the runner takes EPIPE and goes
    on, never a SIGPIPE that ends the binary. subprocess gives the driver SIGPIPE's default action, so a runner that does
    not block it dies by the signal here."""
    got = one(cpp, {"op": "run", "argv": ["/bin/true"], "stdin_hex": "41" * (4 << 20), "timeout_s": 20}, timeout=120)
    assert (got["status"], got["code"]) == ("exit", 0), got


PARENT_PROC = {"op": "run", "argv": ["/bin/sh", "-c", "cat /proc/$PPID/stat /proc/$PPID/status"], "timeout_s": 10}
SIGPIPE_BIT = 1 << 12                                   # SIGPIPE is 13: bit 12 of /proc's SigBlk mask


def parent_proc(got):
    """The driver's own CPU ticks (utime + stime) and its SigBlk mask, as a child it ran printed them from /proc."""
    assert (got["status"], got["code"]) == ("exit", 0), got
    text = bytes.fromhex(got["stdout_hex"]).decode()
    stat, _, status = text.partition("\n")
    fields = stat.rsplit(")", 1)[1].split()
    blk = [ln.split()[1] for ln in status.splitlines() if ln.startswith("SigBlk:")]
    assert len(blk) == 1, text
    return int(fields[11]) + int(fields[12]), int(blk[0], 16)


# The driver's mask as a child sees it: the runner blocks every signal in the parent until the fork is made, and the child's
# shell can read /proc before the parent has restored its mask, so the read is repeated (at most 50 times, 20 ms apart)
# while SIGPIPE shows blocked. A mask that stays blocked still shows it on the last read.
PARENT_MASK = {"op": "run", "argv": ["/bin/sh", "-c",
                                     "for i in $(seq 50); do s=$(cat /proc/$PPID/status); m=$(printf '%s\\n' \"$s\" | "
                                     "sed -n 's/^SigBlk:[[:space:]]*//p'); [ $(( 0x${m#${m%????}} & 0x1000 )) -eq 0 ] && break; "
                                     "sleep 0.02; done; cat /proc/$PPID/stat; printf '%s\\n' \"$s\""], "timeout_s": 10}


def test_runner_gives_the_caller_its_signal_mask_back_after_an_epipe(cpp):
    """write_quiet holds SIGPIPE off only for its write: after a run that met EPIPE the driver's thread has its mask as
    before, SIGPIPE not blocked. A child of the next run reads the driver's SigBlk from /proc."""
    got = vectors(cpp, [PARENT_MASK,
                        {"op": "run", "argv": ["/bin/true"], "stdin_hex": "41" * (4 << 20), "timeout_s": 20},
                        PARENT_MASK], timeout=120)
    assert (got[1]["status"], got[1]["code"]) == ("exit", 0), got[1]
    assert not parent_proc(got[0])[1] & SIGPIPE_BIT, got[0]
    assert not parent_proc(got[2])[1] & SIGPIPE_BIT, got[2]


def test_runner_closes_stdin_on_epipe_and_does_not_spin_while_the_child_lives(cpp):
    """A child that closes its stdin and lives on: the first EPIPE closes the runner's end, so the runner waits in poll
    for the child's end. A runner that keeps the end open meets POLLERR and EPIPE again at once, round after round, and
    spends the child's whole life on the CPU. The bound is a quarter of the child's life."""
    life_s = 2
    got = vectors(cpp, [PARENT_PROC,
                        {"op": "run", "argv": ["/bin/sh", "-c", "exec 0<&-; sleep %d" % life_s],
                         "stdin_hex": "41" * (4 << 20), "timeout_s": 20},
                        PARENT_PROC], timeout=120)
    assert (got[1]["status"], got[1]["code"]) == ("exit", 0), got[1]
    spent = parent_proc(got[2])[0] - parent_proc(got[0])[0]
    assert spent < life_s * os.sysconf("SC_CLK_TCK") / 4, (spent, got[1])


def test_runner_gives_a_child_that_reads_stdin_its_end_when_no_bytes_are_given(cpp):
    """No stdin bytes means EOF at once, as subprocess's input=b'' does: a child that reads its stdin ends, never waits."""
    got = one(cpp, {"op": "run", "argv": ["/bin/cat"], "timeout_s": 5}, timeout=30)
    assert (got["status"], got["code"], got["stdout_hex"]) == ("exit", 0, ""), got


def test_runner_child_holds_only_its_three_descriptors(cpp):
    """A descriptor the binary inherited without close-on-exec (a -test variant's control socket, a hook-passed binary)
    never reaches the child: what Python's close_fds=True gives. ls's own directory descriptor is the one more."""
    r, w = os.pipe()
    try:
        got = one(cpp, {"op": "run", "argv": ["/bin/sh", "-c", "ls /proc/self/fd"], "timeout_s": 10}, pass_fds=(r, w))
    finally:
        os.close(r)
        os.close(w)
    assert (got["status"], got["code"]) == ("exit", 0), got
    assert sorted(int(x) for x in bytes.fromhex(got["stdout_hex"]).decode().split()) == [0, 1, 2, 3], got


def test_runner_a_child_ends_with_a_caller_that_is_killed(cpp, tmp_path):
    """SIGKILL to the caller, which can then stop nothing itself: the program it was running is gone too."""
    pid_file = tmp_path / "pid"
    p = subprocess.Popen([str(cpp["sdvcpp_vectors"])], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL)
    p.stdin.write((json.dumps({"op": "run", "argv": ["/bin/sh", "-c", 'echo $$ > "%s.t" && mv "%s.t" "%s"; exec sleep 60' % ((pid_file,) * 3)],
                               "timeout_s": 60}) + "\n").encode())
    p.stdin.flush()
    end = time.monotonic() + 20
    while not pid_file.exists() and time.monotonic() < end:
        time.sleep(0.01)
    child = Path("/proc") / pid_file.read_text().strip() / "stat"

    def alive():
        try:
            return child.read_text().rsplit(")", 1)[1].split()[0] != "Z"
        except OSError:
            return False
    assert alive()
    p.kill()
    p.wait(timeout=20)
    p.stdin.close()
    end = time.monotonic() + 10
    while alive() and time.monotonic() < end:
        time.sleep(0.01)
    assert not alive()


def test_runner_starts_a_program_with_default_signals_whatever_its_caller_ignores(cpp):
    """SIGXFSZ, SIGHUP and SIGPIPE ignored in the caller are back at their defaults in the program, no signal blocked."""
    argv = [str(cpp["sdvcpp_vectors"])]
    p = subprocess.run(["/bin/sh", "-c", "trap '' HUP PIPE XFSZ; exec \"$0\""] + argv, capture_output=True, timeout=60,
                       input=(json.dumps({"op": "run", "argv": ["/bin/cat", "/proc/self/status"], "timeout_s": 10}) + "\n").encode())
    status = dict(ln.split(":", 1) for ln in bytes.fromhex(json.loads(p.stdout)["stdout_hex"]).decode().splitlines())
    assert int(status["SigIgn"], 16) == int(status["SigBlk"], 16) == 0, status


def test_runner_refuses_while_sigchld_is_ignored_and_runs_nothing(cpp, tmp_path):
    """A binary started with SIGCHLD ignored keeps it so, and the kernel then drops how its programs ended. The runner says
    so before any spawn: it does not wait out its timeout for an end it cannot see."""
    mark = tmp_path / "ran"
    p = subprocess.run(["env", "--ignore-signal=CHLD", str(cpp["sdvcpp_vectors"])], capture_output=True, timeout=60,
                       input=(json.dumps({"op": "run", "argv": ["/bin/sh", "-c", "echo ran > %s" % mark], "timeout_s": 2}) + "\n").encode())
    got = json.loads(p.stdout)
    assert (got["status"], got.get("errno")) == ("spawn-error", "ECHILD"), got
    assert not mark.exists(), "a program ran whose end nobody can know"


def test_each_program_that_runs_others_takes_sigchlds_default_back_at_its_start():
    """The six programs, by their main; run() is called in no other deployed one."""
    callers = {"appstatus/sdv_app_status.cpp", "cockpitorin/sdv_cockpit_orin.cpp", "cockpitpush/sdv_cockpit_push.cpp", "otapi5/sdv_ota_pi5.cpp",
               "display/sdv_display_egress.cpp", "keeper/sdv_stack_keeper.cpp"}
    root = REPO / "sdv" / "cpp"
    mains = {p.relative_to(root).as_posix(): p.read_text(encoding="utf-8").partition("\nint main(")[2] for p in root.rglob("sdv_*.cpp")}
    assert {name for name, main in mains.items() if "sdv::run::keep_child_ends();" in main} == callers
    for name, main in mains.items():
        before, call, after = main.partition("sdv::run::keep_child_ends();")
        assert not call or ("try" not in before and "init(" not in before and "return" in after), name
    runs = {p.relative_to(root).parts[0] for p in root.rglob("*.cpp")
            if re.search(r"\brun::run\(|\bvhal::(run|adb|docker)", p.read_text(encoding="utf-8"))}
    assert runs - {"lib", "src"} <= {name.split("/")[0] for name in callers}


def test_runner_bounds_each_stream_and_says_so(cpp):
    got = vectors(cpp, [{"op": "run", "argv": ["/bin/sh", "-c", "head -c 100000 /dev/zero; head -c 5000 /dev/zero >&2"],
                         "max_output": 1000, "timeout_s": 20},
                        {"op": "run", "argv": ["/bin/sh", "-c", "head -c 100000 /dev/zero"], "max_output": 100000, "timeout_s": 20}])
    assert bytes.fromhex(got[0]["stdout_hex"]) == b"\0" * 1000 and bytes.fromhex(got[0]["stderr_hex"]) == b"\0" * 1000
    assert got[0]["truncated"] is True and got[0]["status"] == "exit" and got[0]["code"] == 0, got[0]["status"]
    assert bytes.fromhex(got[1]["stdout_hex"]) == b"\0" * 100000 and got[1]["truncated"] is False


def test_runner_exit_codes_signals_and_a_spawn_failure(cpp):
    got = vectors(cpp, [{"op": "run", "argv": ["/bin/sh", "-c", "exit 7"], "timeout_s": 10},
                        {"op": "run", "argv": ["/bin/sh", "-c", "kill -TERM $$"], "timeout_s": 10},
                        {"op": "run", "argv": ["/nonexistent/made-up"], "timeout_s": 10},
                        {"op": "run", "argv": ["bin/sh"], "timeout_s": 10}])
    assert (got[0]["status"], got[0]["code"]) == ("exit", 7)
    assert (got[1]["status"], got[1]["code"]) == ("signal", 15)
    assert got[2]["status"] == "spawn-error" and got[2]["errno"] == "ENOENT", got[2]
    assert got[3]["status"] == "spawn-error", "a relative program is never looked up on a PATH"


def test_runner_refuses_a_relative_program_and_runs_nothing(cpp, tmp_path):
    """A program is named by its full path: one named relative to a directory where it exists (the driver's own and the
    child's) is still refused before any spawn, and nothing runs."""
    mark = tmp_path / "ran"
    for name in ("prog", "sh"):
        p = tmp_path / name
        p.write_text("#!/bin/sh\necho ran >> %s\n" % mark, encoding="utf-8")
        os.chmod(p, 0o755)
    got = vectors(cpp, [{"op": "run", "argv": [n], "cwd": str(tmp_path), "timeout_s": 10} for n in ("prog", "sh", "./prog")],
                  cwd=tmp_path)
    for g in got:
        assert (g["status"], g.get("errno")) == ("spawn-error", "ENOENT"), got
    assert not mark.exists(), "a relative program ran"


def test_runner_runs_the_child_in_the_directory_given(cpp, tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    got = vectors(cpp, [{"op": "run", "argv": ["/bin/pwd"], "cwd": str(work), "timeout_s": 10},
                        {"op": "run", "argv": ["/bin/pwd"], "timeout_s": 10},
                        {"op": "run", "argv": ["/bin/pwd"], "cwd": str(tmp_path / "made-up"), "timeout_s": 10}], cwd=tmp_path)
    assert (got[0]["status"], got[0]["code"]) == ("exit", 0), got[0]
    assert bytes.fromhex(got[0]["stdout_hex"]).decode() == os.path.realpath(work) + "\n"
    assert bytes.fromhex(got[1]["stdout_hex"]).decode() == os.path.realpath(tmp_path) + "\n", "no cwd: the caller's"
    assert (got[2]["status"], got[2].get("errno")) == ("spawn-error", "ENOENT"), got[2]


def test_runner_timeout_kills_the_process_group(cpp, tmp_path):
    pidf = tmp_path / "pid"
    t0 = time.monotonic()
    got = one(cpp, {"op": "run", "argv": ["/bin/sh", "-c", "sleep 30 & echo $! > %s; wait" % pidf], "timeout_s": 1.0}, timeout=25)
    assert got["status"] == "timeout", got
    assert time.monotonic() - t0 < 20
    pid = int(pidf.read_text().strip())
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        try:
            st = Path("/proc/%d/stat" % pid).read_text()
        except OSError:
            return
        if st.split(") ", 1)[1].startswith("Z"):
            return
        time.sleep(0.05)
    pytest.fail("the grandchild %d outlived the timeout: the process group was not killed" % pid)


# --- vhal_orin's four checks, one fixture set -----------------------------------------------------------------------

WIRED = [{"dst": ADDR, "dev": "eth0", "prefsrc": "192.0.2.1", "flags": [], "uid": 1000, "cache": []}]

ROUTE_CASES = [
    ((0, json.dumps(WIRED)), None),
    ((0, json.dumps([{"dst": ADDR, "dev": "end0", "prefsrc": "192.0.2.1"}])), {"end0": False}),
    ((0, json.dumps([dict(WIRED[0], dev="wlan0")])), None),
    ((0, json.dumps([dict(WIRED[0], dev="wlP1p1s0")])), {"wlP1p1s0": True, "eth0": False}),
    ((0, json.dumps([dict(WIRED[0], dev="enx0")])), {"enx0": True}),
    ((0, json.dumps([dict(WIRED[0], dev="eth1")])), None),
    ((0, json.dumps([dict(WIRED[0], dev="../wlan0")])), None),
    ((0, json.dumps([dict(WIRED[0], gateway="192.0.2.254")])), None),
    ((0, json.dumps([dict(WIRED[0], via={"family": "inet6", "host": "fe80::1"})])), None),
    ((0, json.dumps([{"type": "local", "dst": ADDR, "dev": "lo"}])), {"lo": False}),
    ((0, json.dumps([{"type": "unreachable", "dst": ADDR}])), None),
    ((0, json.dumps([{"type": 5, "dst": ADDR}])), None),
    ((0, json.dumps([dict(WIRED[0], dev="eth0", type="unicast")])), None),
    ((0, json.dumps([dict(WIRED[0], dev="a" * 16)])), None),
    ((0, json.dumps([dict(WIRED[0], dev="")])), None),
    ((0, json.dumps([dict(WIRED[0], dev=7)])), None),
    ((0, json.dumps([dict(WIRED[0], dev="wl0")])), {"wl0": "phy"}),
    ((2, "RTNETLINK answers: Network is unreachable\n"), None),
    ((0, ""), None),
    ((0, "[]"), None),
    ((0, json.dumps(WIRED + WIRED)), None),
    ((0, json.dumps([{"dst": ADDR}])), None),
    ((0, json.dumps({"dev": "eth0"})), None),
    ((0, "{not json"), None),
    ((0, json.dumps([{"dst": ADDR, "dev": "wlan0", "prefsrc": "eth0", "oif": "eth0"}])), None),
    ((0, json.dumps([{"dst": ADDR, "dev": "eth0", "prefsrc": "wlan0"}])), None),
]

STACKED = [
    ("wlan0.10", {"wlan0.10": (False, ["wlan0"], []), "wlan0": (True, [], [])}),
    ("mv0", {"mv0": (False, ["bond0"], []), "bond0": (False, ["eth0", "wlan0"], []), "eth0": (False, [], []),
             "wlan0": (True, [], [])}),
    ("br0", {"br0": (False, [], ["eth0", "wlan0"]), "eth0": (False, [], []), "wlan0": (True, [], [])}),
    ("br0", {"br0": (False, [], ["eth9"])}),
    ("br0", {"br0": (False, [], ["eth0"]), "eth0": (False, [], [])}),
    ("eth0.10", {"eth0.10": (False, ["eth0"], []), "eth0": (False, [], [])}),
    ("v0", dict({"v%d" % i: (False, ["v%d" % (i + 1)], []) for i in range(10)}, v10=(False, [], []))),
    ("v0", dict({"v%d" % i: (False, ["v%d" % (i + 1)], []) for i in range(8)}, v8=(False, [], []))),
    ("v0", dict({"v%d" % i: (False, ["v%d" % (i + 1)], []) for i in range(9)}, v9=(False, [], []))),
    ("br0", {"br0": (False, [], ["eth0"]), "eth0": (False, ["br0"], [])}),     # a port that stands on its own bridge: a cycle
    ("eth0", {"eth0": (False, ["eth0"], [])}),                                  # an interface that stands on itself
]


def fake_net(root, devs):
    for name, wireless in (devs if devs is not None else {"eth0": False, "wlan0": True}).items():
        (root / name).mkdir(parents=True, exist_ok=True)
        if wireless == "phy":
            (root / name / "phy80211").mkdir(exist_ok=True)
        elif wireless:
            (root / name / "wireless").mkdir(exist_ok=True)
    return root


def stacked_net(root, links):
    for name, (wireless, lowers, ports) in links.items():
        node = root / name
        node.mkdir(parents=True, exist_ok=True)
        if wireless:
            (node / "wireless").mkdir(exist_ok=True)
        for low in lowers:
            (node / ("lower_" + low)).mkdir(exist_ok=True)
        for port in ports:
            (node / "brif" / port).mkdir(parents=True, exist_ok=True)
    return root


def stub_tool(d, rc, answer):
    """An executable that logs its argv and prints ANSWER with exit RC (a stand-in for `ip`)."""
    d.mkdir(parents=True, exist_ok=True)
    (d / "answer").write_text(answer, encoding="utf-8")
    (d / "rc").write_text(str(rc), encoding="utf-8")
    tool = d / "tool"
    tool.write_text('#!/bin/sh\nd=$(dirname "$0")\nprintf \'%s\\n\' "$@" > "$d/argv"\ncat "$d/answer"\nexit $(cat "$d/rc")\n',
                    encoding="utf-8")
    os.chmod(tool, 0o755)
    return tool


def py_route(vl, vo, tool, net):
    try:
        return {"dev": vo.route_device(vl._run, str(tool), ADDR, net)}
    except vl.LaunchRefused as exc:
        return {"refused": str(exc)}


def test_e1_route_device_equals_vhal_orins_on_every_answer(cpp, aaos, tmp_path):
    _vf, vl, vo = aaos
    cases, want = [], []
    for i, ((rc, answer), devs) in enumerate(ROUTE_CASES):
        tool = stub_tool(tmp_path / ("ip%d" % i), rc, answer)
        net = fake_net(tmp_path / ("net%d" % i), devs)
        want.append(py_route(vl, vo, tool, net))
        cases.append({"op": "route-device", "ip": str(tool), "addr": ADDR, "sys_net": str(net)})
    got = vectors(cpp, cases)
    for i, (g, w) in enumerate(zip(got, want)):
        assert g == w, (ROUTE_CASES[i], g, w)
        argv = (tmp_path / ("ip%d" % i) / "argv").read_text(encoding="utf-8").splitlines()
        assert argv == ["-j", "route", "get", ADDR]
        assert ADDR not in json.dumps(g), "the address is never echoed"
    assert sum("dev" in w for w in want) >= 4 and sum("refused" in w for w in want) >= 15


def test_e1_route_device_equals_vhal_orins_on_stacked_interfaces(cpp, aaos, tmp_path):
    _vf, vl, vo = aaos
    cases, want = [], []
    for i, (dev, links) in enumerate(STACKED):
        tool = stub_tool(tmp_path / ("ip%d" % i), 0, json.dumps([dict(WIRED[0], dev=dev)]))
        net = stacked_net(tmp_path / ("net%d" % i), links)
        want.append(py_route(vl, vo, tool, net))
        cases.append({"op": "route-device", "ip": str(tool), "addr": ADDR, "sys_net": str(net)})
    assert vectors(cpp, cases) == want
    assert [("dev" in w) for w in want] == [False, False, False, False, True, True, False, True, False, True, True], want


def test_e1_route_device_a_missing_ip_is_a_failed_query_as_in_vhal_orin(cpp, aaos, tmp_path):
    _vf, vl, vo = aaos
    tool = tmp_path / "no-such-ip"
    want = py_route(vl, vo, tool, fake_net(tmp_path / "net", None))
    assert want == {"refused": "ip route get failed (FileNotFoundError): the route to the Pi 5 cannot be checked"}
    assert one(cpp, {"op": "route-device", "ip": str(tool), "addr": ADDR, "sys_net": str(tmp_path / "net")}) == want


def test_e1_route_device_each_failed_query_is_worded_as_in_vhal_orin(cpp, aaos, tmp_path):
    """A tool that cannot run is named by its Python exception class, and one killed by a signal by its negative number:
    a tool that is not executable, one under a regular file, one killed by SIGKILL, an empty name."""
    _vf, vl, vo = aaos
    net = fake_net(tmp_path / "net", None)
    plain = tmp_path / "plain"
    plain.write_text("x", encoding="utf-8")
    shut = stub_tool(tmp_path / "shut", 0, json.dumps(WIRED))
    os.chmod(shut, 0o644)
    killed = tmp_path / "killed"
    killed.mkdir()
    (killed / "tool").write_text("#!/bin/sh\nkill -9 $$\n", encoding="utf-8")
    os.chmod(killed / "tool", 0o755)
    tools = [shut, plain / "ip", killed / "tool", ""]
    want = [py_route(vl, vo, t, net) for t in tools]    # the last: an empty program name
    assert [w["refused"] for w in want] == [
        "ip route get failed (PermissionError): the route to the Pi 5 cannot be checked",
        "ip route get failed (NotADirectoryError): the route to the Pi 5 cannot be checked",
        "no route to the Pi 5's address (ip exited -9): it is reached over the boards' switch only",
        "ip route get failed (PermissionError): the route to the Pi 5 cannot be checked"], want
    got = vectors(cpp, [{"op": "route-device", "ip": str(t), "addr": ADDR, "sys_net": str(net)} for t in tools])
    assert got == want


def test_e1_route_device_refuses_where_sys_class_net_cannot_be_read(cpp, aaos, tmp_path):
    """A node this user may not search, or a brif it may not list: pathlib raises PermissionError there, so vhal_orin
    refuses nothing and stops; the C++ refuses, never passing the route as checked."""
    if os.geteuid() == 0:
        skip_or_fail("root reads every node: the case needs an ordinary user")
    _vf, vl, vo = aaos
    cases = [("eth0", {"eth0": (False, [], [])}, "eth0"), ("br0", {"br0": (False, [], ["eth0"]), "eth0": (False, [], [])}, "br0/brif")]
    for i, (dev, links, shut) in enumerate(cases):
        tool = stub_tool(tmp_path / ("ip%d" % i), 0, json.dumps([dict(WIRED[0], dev=dev)]))
        net = stacked_net(tmp_path / ("net%d" % i), links)
        os.chmod(net / shut, 0)
        try:
            with pytest.raises(PermissionError):
                vo.route_device(vl._run, str(tool), ADDR, net)
            got = one(cpp, {"op": "route-device", "ip": str(tool), "addr": ADDR, "sys_net": str(net)})
        finally:
            os.chmod(net / shut, 0o755)
        assert got == {"refused": "the route to the Pi 5 leaves through %s, and /sys/class/net cannot be read there: the route "
                                  "cannot be checked" % dev}, got


def test_e1_route_device_a_nested_type_is_equal_for_latin_1_and_the_rest_is_said(cpp, aaos, tmp_path):
    _vf, vl, vo = aaos
    types = [["x\xad", "\xa0y", "\x7f", "it's", 'a"b'], {"k\xe9": 1.5e300, "q": [None, True]}, ["\t\n", "\\"]]
    cases, want = [], []
    for i, ty in enumerate(types):
        tool = stub_tool(tmp_path / ("ip%d" % i), 0, json.dumps([dict(WIRED[0], type=ty)]))
        net = fake_net(tmp_path / ("net%d" % i), None)
        want.append(py_route(vl, vo, tool, net))
        cases.append({"op": "route-device", "ip": str(tool), "addr": ADDR, "sys_net": str(net)})
    assert vectors(cpp, cases) == want
    assert all("not a unicast route" in w["refused"] for w in want), want
    hpp = (PKG / "lib" / "include" / "sdvcpp" / "vhal.hpp").read_text(encoding="utf-8")
    assert "equal only in part" in hpp and "U+2028" in hpp, "the header says where the nested text differs"
    assert "nested `type`" in (PKG / "README.md").read_text(encoding="utf-8")


def test_e1_route_device_differs_where_said_the_fixed_environment_and_the_answers_bound(cpp, aaos, tmp_path, monkeypatch):
    """vhal.hpp: run_query gives the tool the runner's fixed environment, where vl._run passes the caller's (the C++ equals
    vhal_orin run with no HOME), and route_device takes an answer of at most 1 MiB, where vhal_orin reads any length. Both
    differ from the Python here, and both are said in the header and the README."""
    _vf, vl, vo = aaos
    home = tmp_path / "home"
    home.mkdir()
    (home / "tool").write_text("#!/bin/sh\n[ -n \"$HOME\" ] || exit 1\necho '%s'\n" % json.dumps(WIRED), encoding="utf-8")
    big = tmp_path / "big"
    big.mkdir()
    (big / "tool").write_text("#!/bin/sh\nprintf '[{\"dst\":\"%s\",\"dev\":\"eth0\",\"pad\":\"'\nhead -c 1100000 /dev/zero | "
                              "tr '\\0' a\nprintf '\"}]'\n" % ADDR, encoding="utf-8")
    cases, want = [], []
    for d in (home, big):
        os.chmod(d / "tool", 0o755)
        net = fake_net(d / "net", None)
        want.append(py_route(vl, vo, d / "tool", net))
        cases.append({"op": "route-device", "ip": str(d / "tool"), "addr": ADDR, "sys_net": str(net)})
    assert want == [{"dev": "eth0"}, {"dev": "eth0"}], want
    monkeypatch.delenv("HOME", raising=False)
    no_home = py_route(vl, vo, home / "tool", home / "net")
    assert "refused" in no_home, no_home
    got = vectors(cpp, cases, env={"PATH": "/usr/bin:/bin", "LANG": "C", "HOME": str(home)})
    assert got[0] == no_home, (got[0], no_home)
    assert got[1] == {"refused": "ip route get's answer for the Pi 5's address is not understood: the route cannot be "
                                 "checked"}, got[1]
    hpp = " ".join((PKG / "lib" / "include" / "sdvcpp" / "vhal.hpp").read_text(encoding="utf-8").replace("//", " ").split())
    assert "no HOME, no DOCKER_* variable" in hpp and "at most 1 MiB" in hpp, "the header says both differences"
    readme = " ".join((PKG / "README.md").read_text(encoding="utf-8").split())
    assert "fixed environment (PATH and LANG=C only: no HOME" in readme and "at most 1 MiB" in readme


FIND_CASES = [
    ((0, ""), (0, "")),
    ((0, "%s sdv-aaos-adb running\n" % ("f0" * 32)), (0, "sha256:%s\n" % ("ad" * 32))),
    ((0, "%s sdv-aaos-adb exited\n" % ("f0" * 6)), (1, "Error: no such container\n")),
    ((0, "%s sdv-aaos-adb-2 running\n%s other sdv-aaos-adb\n" % ("0d" * 32, "0e" * 32)), (0, "x")),
    ((0, "XYZ sdv-aaos-adb running\n%s sdv-aaos-adb running extra\n" % ("0d" * 32)), (0, "x")),
    ((1, "Cannot connect to the Docker daemon\x07\xe9 at unix:///var/run/docker.sock.\n"), (0, "")),
    ((0, "%s  sdv-aaos-adb\tcreated\r\n" % ("ab" * 32)), (0, "  sha256:%s  \n" % ("cd" * 32))),
    ((0, "%s\xa0sdv-aaos-adb\xa0running\n" % ("0d" * 32)), (0, "x")),         # str.split() splits on NBSP (and splitlines on NEL)
    ((1, b"made-up \xe2\x82 \xff\xfe \xf0\x9f\x98 \xed\xa0\x80 end\n"), (0, b"")),     # not UTF-8: Python's replacement
    ((0, "%s sdv-aaos-adb running\n" % ("a" * 11)), (0, "x")),                  # CONTAINER_ID_RE's bounds: 12 to 64 digits
    ((0, "%s sdv-aaos-adb running\n" % ("b" * 65)), (0, "x")),
    ((0, "%s sdv-aaos-adb running\n" % ("AB" * 6)), (0, "x")),                 # upper-case hex digits are not an id
]


def docker_stub(d, ps, inspect):
    d.mkdir(parents=True, exist_ok=True)
    for name, (rc, text) in (("ps", ps), ("container", inspect)):
        (d / (name + ".out")).write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))
        (d / (name + ".rc")).write_text(str(rc), encoding="utf-8")
    tool = d / "docker"
    tool.write_text('#!/bin/sh\nd=$(dirname "$0")\nprintf \'%s\\n\' "$*" >> "$d/argv"\ncat "$d/$1.out"\nexit $(cat "$d/$1.rc")\n',
                    encoding="utf-8")
    os.chmod(tool, 0o755)
    return tool


def test_e1_find_server_equals_vhal_orins(cpp, aaos, tmp_path):
    _vf, vl, vo = aaos
    cases, want = [], []
    for i, (ps, inspect) in enumerate(FIND_CASES):
        tool = docker_stub(tmp_path / ("d%d" % i), ps, inspect)
        try:
            found = vo.find_server(vl._run, str(tool))
            want.append({"found": list(found) if found is not None else None})
        except vl.LaunchRefused as exc:
            want.append({"refused": str(exc)})
        cases.append({"op": "find-server", "docker": str(tool)})
    py_argv = [(tmp_path / ("d%d" % i) / "argv").read_text(encoding="utf-8") for i in range(len(FIND_CASES))]
    for i in range(len(FIND_CASES)):
        (tmp_path / ("d%d" % i) / "argv").unlink()
    got = vectors(cpp, cases)
    assert got == want
    assert [(tmp_path / ("d%d" % i) / "argv").read_text(encoding="utf-8") for i in range(len(FIND_CASES))] == py_argv
    assert want[1] == {"found": ["f0" * 32, "running", "sha256:" + "ad" * 32]} and want[0] == {"found": None}


TCP_HEAD = "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"
TCP_TAIL = " 00000000:00000000 00:00000000 00000000  1000        0 4242 1 0000000000000000 100 0 0 10 0\n"


def tcp_line(local, state="0A", rem="00000000:0000"):
    return "   0: %s %s %s%s" % (local, rem, state, TCP_TAIL)


R6 = "00000000000000000000000000000000:0000"
TCP4 = [tcp_line("0100007F:13AD"), tcp_line("00000000:13AD"), tcp_line("010200C0:13AD"), tcp_line("0100007F:13AE"),
        tcp_line("00000000:13AD", state="01"), tcp_line("0100007F:0x13ad"), tcp_line("0100007F:13_AD"), tcp_line("0100007G:13AD"),
        tcp_line("01007F:13AD"), tcp_line("0100007F13AD"), "garbage\n", "   1: x\n", tcp_line("0200007F:+13AD"),
        tcp_line("020200C0:13AD"), tcp_line("0300007F:_13AD"), tcp_line("0400007F:1__3AD")]
TCP6 = [tcp_line("00000000000000000000000001000000:13AD", rem=R6), tcp_line("0000000000000000FFFF00000100007F:13AD", rem=R6),
        tcp_line("00000000000000000000000000000000:13AD", rem=R6), tcp_line("B80D0120000000000000000001000000:13AD", rem=R6),
        tcp_line("000080FE000000000000000001000000:13AD", rem=R6), tcp_line("B80D0120000000000000000000000000:13AD", rem=R6),
        tcp_line("0000000000000000FFFF0000030200C0:13AD", rem=R6), tcp_line("B80D0120010000000000000000000000:13AD", rem=R6),
        tcp_line("00000100020000000000000004000300:13AD", rem=R6),            # 1:0:0:2:0:0:3:4, two runs of two zero groups
        tcp_line("B80D0120010000000100010001000100:13AD", rem=R6)]            # 2001:db8:0:1:1:1:1:1, one zero group: not compressed


def test_e1_listeners_equal_vhal_orins(cpp, aaos, tmp_path):
    _vf, _vl, vo = aaos
    proc = tmp_path / "proc"
    (proc / "net").mkdir(parents=True)
    (proc / "net" / "tcp").write_bytes((TCP_HEAD + "".join(TCP4)).encode() + b"   9: \xff\xfe:13AD x 0A\n")
    (proc / "net" / "tcp6").write_text(TCP_HEAD + "".join(TCP6), encoding="utf-8")
    cases = [{"op": "listeners", "proc_root": str(proc), "port": p} for p in (5037, 5038, 0)]
    got = vectors(cpp, cases)
    want = [{"listeners": [list(x) for x in vo.listeners(proc, c["port"])]} for c in cases]
    assert got == want
    lo = dict(tuple(x) for x in want[0]["listeners"])
    assert lo["127.0.0.1"] is True and lo["0.0.0.0"] is False and lo["::1"] is True
    assert len(want[0]["listeners"]) >= 10
    (proc / "net" / "tcp6").unlink()
    assert one(cpp, cases[0]) == {"listeners": [list(x) for x in vo.listeners(proc, 5037)]}


def test_e1_listeners_follow_a_link_at_net_tcp_as_vhal_orin_does(cpp, aaos, tmp_path):
    _vf, _vl, vo = aaos
    real = tmp_path / "real-tcp"
    real.write_text(TCP_HEAD + tcp_line("0100007F:13AD") + tcp_line("00000000:13AD"), encoding="utf-8")
    proc = tmp_path / "proc"
    (proc / "net").mkdir(parents=True)
    (proc / "net" / "tcp").symlink_to(real)
    want = vo.listeners(proc, 5037)
    assert want == [("127.0.0.1", True), ("0.0.0.0", False)], want
    assert one(cpp, {"op": "listeners", "proc_root": str(proc), "port": 5037}) == {"listeners": [list(x) for x in want]}


NONCE = "0123456789abcdef"
ADB_ID = "sha256:" + "ad" * 32


@pytest.mark.parametrize("args", [
    ["/usr/bin/docker", ADB_ID, NONCE, 1000, 1000, "/home/adb", None],
    ["/usr/bin/docker", ADB_ID, NONCE, 1000, 1001, "/tmp/h", "2-3"],
    ["docker", ADB_ID, "fedcba9876543210", 4242, 4242, "/home/adb", ""],
    ["/usr/bin/docker", "adb:latest", NONCE, 1000, 1000, "/home/adb", None],
    ["/usr/bin/docker", "sha256:" + "AD" * 32, NONCE, 1000, 1000, "/home/adb", None],
    ["/usr/bin/docker", ADB_ID, "0123456789ABCDEF", 1000, 1000, "/home/adb", None],
    ["/usr/bin/docker", ADB_ID, NONCE + "0", 1000, 1000, "/home/adb", None],
    ["/usr/bin/docker", ADB_ID, NONCE, 0, 1000, "/home/adb", None],
    ["/usr/bin/docker", ADB_ID, NONCE, 1000, 0, "/home/adb", None],
    ["/usr/bin/docker", ADB_ID, NONCE, -5, 1000, "/home/adb", None],
])
def test_e1_server_argv_equals_vhal_orins(cpp, aaos, args):
    _vf, _vl, vo = aaos
    try:
        want = {"argv": vo.server_argv(*args)}
    except ValueError as exc:
        want = {"error": str(exc)}
    keys = ("docker", "image_id", "nonce", "uid", "gid", "home", "cpuset")
    case = dict(zip(keys, args), op="server-argv")
    assert one(cpp, case) == want


# --- the kuksa.val.v2 client against a fake databroker --------------------------------------------------------------------

GRPC_PROBE = ("import grpc, kuksa.val.v2.val_pb2_grpc, json\nfrom importlib.metadata import version\n"
              "print(json.dumps({d: version(d) for d in ('kuksa-client', 'grpcio')}))\n")


@pytest.fixture(scope="module")
def grpc_python():
    given = os.environ.get(GRPC_PY_ENV)
    cands = [Path(given)] if given else [Path(sys.executable), PROBE_VENV_PY]
    for py in cands:
        if not py.exists():
            continue
        r = subprocess.run([str(py), "-I", "-c", GRPC_PROBE], capture_output=True, text=True, timeout=120)
        if r.returncode == 0 and json.loads(r.stdout).get("kuksa-client") == "0.6.0":
            return str(py)
        if given:
            pytest.fail("%s names a Python without grpcio and kuksa-client 0.6.0" % GRPC_PY_ENV, pytrace=False)
    skip_or_fail("needs a Python with grpcio and kuksa-client 0.6.0 (%s, or WSL's probe venv)" % GRPC_PY_ENV)


FAKE_BROKER = r'''
import json, sys, threading
from concurrent import futures
sys.dont_write_bytecode = True
import grpc
from google.protobuf.timestamp_pb2 import Timestamp
from kuksa.val.v2 import types_pb2, val_pb2, val_pb2_grpc

LOG = sys.argv[1]
TS = Timestamp(seconds=1000000000, nanos=123456789)
VALUES = {"Vehicle.Speed": types_pb2.Value(float=13.5), "Vehicle.Chassis.Wheelbase": types_pb2.Value(uint32=2850),
          "Vehicle.Powertrain.Transmission.CurrentGear": types_pb2.Value(int32=-1),
          "Vehicle.Body.Lights.Hazard.IsSignaling": types_pb2.Value(bool=True),
          "Vehicle.Cabin.Infotainment.HMI.CurrentLanguage": types_pb2.Value(string="de-DE"),
          "Vehicle.TraveledDistanceHighRes": types_pb2.Value(double=12345.25),
          "Vehicle.Made.Up.Int64": types_pb2.Value(int64=-9000000000), "Vehicle.Made.Up.Uint64": types_pb2.Value(uint64=9000000000),
          "Vehicle.NoTimestamp": types_pb2.Value(float=7.5)}
SILENT = "Vehicle.Made.Up.Silent"                   # accepted, never answered: held until the client goes or the test ends
lock = threading.Lock()
release = threading.Event()


def log(rec):
    with lock, open(LOG, "a") as f:
        f.write(json.dumps(rec) + "\n")


def hold(context):
    while context.is_active() and not release.wait(0.05):
        pass


class Fake(val_pb2_grpc.VALServicer):
    def GetValue(self, request, context):
        log({"rpc": "GetValue", "path": request.signal_id.path})
        if request.signal_id.path == SILENT:
            hold(context)
            return val_pb2.GetValueResponse()
        if request.signal_id.path == "Vehicle.NoValue":
            return val_pb2.GetValueResponse(data_point=types_pb2.Datapoint(timestamp=TS))
        if request.signal_id.path == "Vehicle.NoTimestamp":
            return val_pb2.GetValueResponse(data_point=types_pb2.Datapoint(value=VALUES[request.signal_id.path]))
        if request.signal_id.path not in VALUES:
            context.abort(grpc.StatusCode.NOT_FOUND, "made-up: not in the catalogue")
        return val_pb2.GetValueResponse(data_point=types_pb2.Datapoint(timestamp=TS, value=VALUES[request.signal_id.path]))

    def Subscribe(self, request, context):
        log({"rpc": "Subscribe", "paths": list(request.signal_paths)})
        if SILENT in request.signal_paths:
            hold(context)
            return
        for k in range(2):
            ts = Timestamp(seconds=1000000000 + k, nanos=5)
            yield val_pb2.SubscribeResponse(entries={p: types_pb2.Datapoint(timestamp=ts, value=VALUES[p])
                                                     for p in request.signal_paths})

    def PublishValue(self, request, context):
        dp = request.data_point
        log({"rpc": "PublishValue", "path": request.signal_id.path, "value": dp.value.WhichOneof("typed_value"),
             "float": dp.value.float, "has_ts": dp.HasField("timestamp"),
             "ts": [dp.timestamp.seconds, dp.timestamp.nanos]})
        if request.signal_id.path == SILENT:
            hold(context)
        return val_pb2.PublishValueResponse()


server = grpc.server(futures.ThreadPoolExecutor(max_workers=4))
val_pb2_grpc.add_VALServicer_to_server(Fake(), server)
port = server.add_insecure_port("127.0.0.1:0")
server.start()
print(port, flush=True)
sys.stdin.read()
release.set()
server.stop(0)
'''


@pytest.fixture
def broker(grpc_python, tmp_path):
    script = tmp_path / "fake_broker.py"
    script.write_text(FAKE_BROKER, encoding="utf-8")
    log = tmp_path / "broker.jsonl"
    p = subprocess.Popen([grpc_python, "-I", "-B", str(script), str(log)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE)
    port = int(p.stdout.readline().decode().strip())
    try:
        yield "127.0.0.1:%d" % port, log
    finally:
        p.stdin.close()
        p.wait(timeout=30)


def broker_log(log):
    return [json.loads(ln) for ln in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []


def test_kuksa_get_value_asks_the_path_and_returns_the_datapoints_timestamp(cpp, broker):
    target, log = broker
    paths = ["Vehicle.Speed", "Vehicle.Chassis.Wheelbase", "Vehicle.Powertrain.Transmission.CurrentGear",
             "Vehicle.Body.Lights.Hazard.IsSignaling", "Vehicle.Cabin.Infotainment.HMI.CurrentLanguage",
             "Vehicle.TraveledDistanceHighRes", "Vehicle.Made.Up.Int64", "Vehicle.Made.Up.Uint64"]
    got = vectors(cpp, [{"op": "kuksa-get", "target": target, "path": p, "timeout_s": 10} for p in paths])
    assert [r["path"] for r in broker_log(log)] == paths
    want = [{"float": 13.5}, {"uint32": 2850}, {"int32": -1}, {"bool": True}, {"string": "de-DE"}, {"double": 12345.25},
            {"int64": -9000000000}, {"uint64": 9000000000}]
    for g, w in zip(got, want):
        assert g == {"ok": True, "value": w, "has_ts": True, "ts_ns": 1000000000123456789}, g


def test_kuksa_a_datapoint_with_no_timestamp_says_so(cpp, broker):
    target, _log = broker
    got = one(cpp, {"op": "kuksa-get", "target": target, "path": "Vehicle.NoTimestamp", "timeout_s": 10})
    assert got == {"ok": True, "value": {"float": 7.5}, "has_ts": False, "ts_ns": 0}, got


def test_kuksa_get_value_without_a_value_or_on_an_unknown_path(cpp, broker):
    target, _log = broker
    got = vectors(cpp, [{"op": "kuksa-get", "target": target, "path": "Vehicle.NoValue", "timeout_s": 10},
                        {"op": "kuksa-get", "target": target, "path": "Vehicle.Unknown", "timeout_s": 10},
                        {"op": "kuksa-get", "target": "127.0.0.1:1", "path": "Vehicle.Speed", "timeout_s": 2}])
    assert got[0] == {"ok": True, "value": None, "has_ts": True, "ts_ns": 1000000000123456789}
    assert got[1]["ok"] is False and got[1]["code"] == 5, got[1]           # NOT_FOUND
    assert got[2]["ok"] is False and got[2]["code"] in (4, 14), got[2]     # DEADLINE_EXCEEDED or UNAVAILABLE


def test_kuksa_a_failed_call_carries_the_codes_name_and_never_an_address(cpp, broker):
    """gRPC's own text names the target ("ipv4:HOST:PORT: Failed to connect"): a Status a caller prints carries only the
    code's fixed name (no address in any output), never gRPC's or the server's text."""
    target, _log = broker
    got = vectors(cpp, [{"op": "kuksa-get", "target": "127.0.0.1:1", "path": "Vehicle.Speed", "timeout_s": 2},
                        {"op": "kuksa-get", "target": target, "path": "Vehicle.Unknown", "timeout_s": 10}])
    assert got[0]["ok"] is False and (got[0]["code"], got[0]["message"]) in ((14, "UNAVAILABLE"), (4, "DEADLINE_EXCEEDED")), got[0]
    assert got[1] == {"ok": False, "code": 5, "message": "NOT_FOUND"}, got[1]
    assert "127.0.0.1" not in json.dumps(got) and "made-up" not in json.dumps(got)


SCHEME_HOSTS = ["unix", "unix-abstract", "UNIX", "Unix-Abstract", "dns", "ipv4", "ipv6", "vsock", "xds", "google-c2p"]


def test_kuksa_a_target_that_is_not_host_port_is_refused_without_a_channel(cpp, broker):
    """A host that names one of gRPC's resolver schemes passes HOST:PORT's grammar, and gRPC alone reads `unix:N` as a socket
    N in the working directory and `unix-abstract:N` as an abstract socket: listening sockets of those names, with the
    driver run in their directory, stay silent."""
    target, log = broker
    port = target.rsplit(":", 1)[1]
    bad = ["dns:///127.0.0.1:" + port, "ipv4:127.0.0.1:" + port, "unix:/tmp/made-up.sock", "127.0.0.1", "127.0.0.1:0",
           "127.0.0.1:70000", "127.0.0.1:+" + port, "made up:" + port, ":" + port, "", "[::1:" + port]
    bad += [h + ":" + port for h in SCHEME_HOSTS]
    d = Path(tempfile.mkdtemp(prefix="sdvcpp-"))           # short: a socket's path is bounded at 108 bytes
    traps = [socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) for _ in range(2)]
    try:
        traps[0].bind(str(d / port))
        traps[1].bind("\0" + port)
        for t in traps:
            t.listen(8)
            t.setblocking(False)
        got = vectors(cpp, [{"op": "kuksa-get", "target": b, "path": "Vehicle.Speed", "timeout_s": 3} for b in bad], cwd=d)
        for t in traps:
            with pytest.raises(BlockingIOError):
                t.accept()[0].close()
    finally:
        for t in traps:
            t.close()
        shutil.rmtree(d, ignore_errors=True)
    assert got == [{"ok": False, "code": 3, "message": "the target is not HOST:PORT"}] * len(bad), got
    assert broker_log(log) == [], "no refused target reached the databroker"
    ok = vectors(cpp, [{"op": "kuksa-get", "target": t, "path": "Vehicle.Speed", "timeout_s": 10}
                       for t in (target, "localhost:" + port)])
    assert [g["ok"] for g in ok] == [True, True], ok


def test_kuksa_the_channel_names_the_dns_scheme_so_grpc_takes_none_from_the_target(cpp):
    """kuksa.hpp: the channel is made for `dns:///` and the target, never for the caller's text as gRPC would parse it."""
    good = ["127.0.0.1:55555", "[::1]:55555", "localhost:55555", "databroker.invalid:55555", "unixx:55555", "dnsx:1"]
    bad = [h + ":55555" for h in SCHEME_HOSTS] + ["google-c2p-experimental:55555", "unix:/tmp/made-up.sock", "127.0.0.1"]
    got = vectors(cpp, [{"op": "kuksa-channel", "target": t} for t in good + bad])
    assert got == [{"channel": "dns:///" + t} for t in good] + [{"channel": None}] * len(bad), got


def test_kuksa_a_token_goes_to_loopback_only(cpp, tmp_path):
    """kuksa.hpp's THE TOKEN: sdv/vssauth/token_run.py's rule, on the same targets; with no token asked for, any target is taken."""
    (tmp_path / "token").write_text("a.b.c", encoding="ascii")
    good = ["127.0.0.1:55555", "127.9.8.7:1", "localhost:55555", "[::1]:55555"]
    bad = ["203.0.113.5:55555", "127.0.0.1.example:55555", "127.example.invalid:55555", "127.0.0:55555", "127.0.0.0001:1", "localhost.example:1",
           "[::2]:55555", "databroker.invalid:55555", "dns:///localhost:5"]
    cases = [{"op": "kuksa-token", "target": t} for t in good + bad]
    env = {"PATH": "/usr/bin:/bin", "LANG": "C"}
    block = "-----BEGIN CERTIFICATE-----\nAAAA\n-----END CERTIFICATE-----\n"
    for cert in (None, "", "no certificate", block * 2, block[:-1]):          # nothing to know the databroker by: no start
        if cert is not None:
            (tmp_path / "broker.pem").write_text(cert, encoding="ascii", newline="\n")
        got = vectors(cpp, cases[:1], env=dict(env, SDV_VSS_TOKEN_FILE=str(tmp_path / "token")))
        assert "the databroker's certificate (broker.pem, beside the token)" in got[0]["problem"], cert
    (tmp_path / "broker.pem").write_text(block, encoding="ascii", newline="\n")
    got = vectors(cpp, cases, env=dict(env, SDV_VSS_TOKEN_FILE=str(tmp_path / "token")))
    assert got[:len(good)] == [{"problem": "", "sent": True}] * len(good), got
    assert all(g["sent"] is False and "not on loopback" in g["problem"] for g in got[len(good):]), got
    assert vectors(cpp, cases, env=env) == [{"problem": "", "sent": False}] * len(cases)
    sys.path.insert(0, str(REPO / "sdv" / "vssauth"))
    try:
        import token_run
    finally:
        sys.path.remove(str(REPO / "sdv" / "vssauth"))
    assert [bool(token_run.LOOPBACK.fullmatch(t)) for t in good + bad] == [True] * len(good) + [False] * len(bad)


def test_kuksa_grpcs_own_trace_does_not_print_the_token(cpp, tmp_path):
    """GRPC_TRACE has gRPC write each call's metadata to stderr, a program's log. With a token both variables are taken away first."""
    sys.path.insert(0, str(REPO / "sdv" / "vssauth"))
    try:
        import vss_auth
    finally:
        sys.path.pop(0)
    d = tmp_path / "dep"
    vss_auth.make(str(d), "vcan", 1.0)
    with socket.create_server(("127.0.0.1", 0)) as s:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(str(d / "broker" / "tls.pem"), str(d / "broker" / "tls.key"))
        ctx.set_alpn_protocols(["h2"])
        heard = []

        def serve():
            try:
                c = ctx.wrap_socket(s.accept()[0], server_side=True)
                c.sendall(bytes([0, 0, 0, 4, 0, 0, 0, 0, 0]))          # SETTINGS: the client then sends its call
                while True:
                    heard.append(c.recv(65536))
                    if not heard[-1]:
                        return
            except OSError:
                return
        threading.Thread(target=serve, daemon=True).start()
        ask = json.dumps({"op": "kuksa-get", "target": "127.0.0.1:%d" % s.getsockname()[1], "path": "Vehicle.Speed", "timeout_s": 2})
        got = subprocess.run([str(cpp["sdvcpp_vectors"])], input=ask + "\n", capture_output=True, text=True, timeout=60, env={
            "PATH": "/usr/bin:/bin", "GRPC_VERBOSITY": "DEBUG", "GRPC_TRACE": "all", "SDV_VSS_TOKEN_FILE": str(d / "vss-witness" / "token")})
    token = (d / "vss-witness" / "token").read_text().strip()
    assert sum(map(len, heard)) > len(token), "the call reached the databroker"
    assert "authorization" not in got.stderr and token.split(".")[2][:24] not in got.stderr


@pytest.mark.parametrize("cert", ["missing", "one that is no certificate"])
def test_kuksa_a_client_that_cannot_know_its_databroker_makes_no_call(cpp, broker, tmp_path, cert):
    """channel.hpp: with a token file and no usable certificate beside it there is no channel, least of all one without TLS."""
    target, log = broker
    (tmp_path / "token").write_text("a.b.c", encoding="ascii")
    if cert != "missing":
        (tmp_path / "broker.pem").write_text("-----BEGIN CERTIFICATE-----\nAAAA\n-----END CERTIFICATE-----\n", encoding="ascii", newline="\n")
    got = one(cpp, {"op": "kuksa-get", "target": target, "path": "Vehicle.Speed", "timeout_s": 2},
              env={"PATH": "/usr/bin:/bin", "LANG": "C", "SDV_VSS_TOKEN_FILE": str(tmp_path / "token")})
    assert got["ok"] is False and broker_log(log) == [], got


@pytest.mark.parametrize("call", ["get", "subscribe", "publish"])
def test_kuksa_each_call_ends_at_its_deadline_on_a_databroker_that_never_answers(cpp, broker, call):
    """kuksa.hpp: every call has a deadline. The fake databroker takes the call and never answers (Subscribe sends
    nothing): the call returns DEADLINE_EXCEEDED, well inside the driver's own bound, after the databroker saw it."""
    target, log = broker
    case = {"get": {"op": "kuksa-get", "path": "Vehicle.Made.Up.Silent"},
            "subscribe": {"op": "kuksa-subscribe", "paths": ["Vehicle.Made.Up.Silent"], "count": 1},
            "publish": {"op": "kuksa-publish", "path": "Vehicle.Made.Up.Silent", "value": {"float": 1.5}}}[call]
    t0 = time.monotonic()
    got = one(cpp, dict(case, target=target, timeout_s=1), timeout=40)
    assert time.monotonic() - t0 < 20, "the call outlived its deadline by far"
    assert got == {"ok": False, "code": 4, "message": "DEADLINE_EXCEEDED"}, got
    assert [r["rpc"] for r in broker_log(log)] == [{"get": "GetValue", "subscribe": "Subscribe", "publish": "PublishValue"}[call]]


def test_kuksa_no_proxy_variable_sends_the_channel_elsewhere(cpp, broker):
    """gRPC honours grpc_proxy, https_proxy and http_proxy unless the channel switches its proxy off (kuksa.hpp)."""
    target, log = broker
    trap = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    trap.bind(("127.0.0.1", 0))
    trap.listen(8)
    url = "http://127.0.0.1:%d" % trap.getsockname()[1]
    env = {"PATH": "/usr/bin:/bin", "LANG": "C"}
    env.update({k: url for k in ("grpc_proxy", "https_proxy", "http_proxy", "HTTPS_PROXY", "HTTP_PROXY")})
    try:
        got = one(cpp, {"op": "kuksa-get", "target": target, "path": "Vehicle.Speed", "timeout_s": 3}, env=env, timeout=30)
        trap.setblocking(False)
        try:
            conn, _peer = trap.accept()
            conn.close()
            pytest.fail("the client connected to the proxy variable's listener")
        except BlockingIOError:
            pass
    finally:
        trap.close()
    assert got["ok"] is True, got
    assert broker_log(log) == [{"rpc": "GetValue", "path": "Vehicle.Speed"}]
    # a proxy that cannot be reached (RFC 5737 TEST-NET-1): a channel that honoured http_proxy would fail or stall on it
    env = {"PATH": "/usr/bin:/bin", "LANG": "C", "http_proxy": "http://192.0.2.9:9", "HTTP_PROXY": "http://192.0.2.9:9"}
    got = one(cpp, {"op": "kuksa-get", "target": target, "path": "Vehicle.Speed", "timeout_s": 5}, env=env, timeout=30)
    assert got["ok"] is True, got


def test_kuksa_subscribe_streams_each_response_with_its_datapoint_timestamps(cpp, broker):
    target, log = broker
    paths = ["Vehicle.Speed", "Vehicle.Chassis.Wheelbase"]
    got = one(cpp, {"op": "kuksa-subscribe", "target": target, "paths": paths, "count": 2, "timeout_s": 10})
    assert broker_log(log) == [{"rpc": "Subscribe", "paths": paths}]
    assert got == {"ok": True, "updates": [
        [["Vehicle.Chassis.Wheelbase", {"uint32": 2850}, 1000000000000000005], ["Vehicle.Speed", {"float": 13.5}, 1000000000000000005]],
        [["Vehicle.Chassis.Wheelbase", {"uint32": 2850}, 1000000001000000005], ["Vehicle.Speed", {"float": 13.5}, 1000000001000000005]]]}


def test_kuksa_subscribe_answers_in_path_order_whatever_order_the_paths_were_asked_in(cpp, broker):
    target, log = broker
    paths = ["Vehicle.TraveledDistanceHighRes", "Vehicle.Powertrain.Transmission.CurrentGear", "Vehicle.Made.Up.Uint64",
             "Vehicle.Made.Up.Int64", "Vehicle.Chassis.Wheelbase", "Vehicle.Cabin.Infotainment.HMI.CurrentLanguage",
             "Vehicle.Body.Lights.Hazard.IsSignaling", "Vehicle.Speed"]
    got = one(cpp, {"op": "kuksa-subscribe", "target": target, "paths": paths, "count": 1, "timeout_s": 10})
    assert broker_log(log) == [{"rpc": "Subscribe", "paths": paths}]
    assert got["ok"] is True and len(got["updates"]) == 1, got
    assert [e[0] for e in got["updates"][0]] == sorted(paths), got
    assert got["updates"][0][0] == ["Vehicle.Body.Lights.Hazard.IsSignaling", {"bool": True}, 1000000000000000005]


def test_kuksa_publish_value_sends_the_path_the_value_and_the_timestamp(cpp, broker):
    target, log = broker
    got = vectors(cpp, [{"op": "kuksa-publish", "target": target, "path": "Vehicle.Speed", "value": {"float": 2.5},
                         "ts_ns": 1000000000000000007, "timeout_s": 10},
                        {"op": "kuksa-publish", "target": target, "path": "Vehicle.Speed", "value": {"float": 0.5},
                         "timeout_s": 10}])
    assert got == [{"ok": True}, {"ok": True}]
    assert broker_log(log) == [
        {"rpc": "PublishValue", "path": "Vehicle.Speed", "value": "float", "float": 2.5, "has_ts": True, "ts": [1000000000, 7]},
        {"rpc": "PublishValue", "path": "Vehicle.Speed", "value": "float", "float": 0.5, "has_ts": False, "ts": [0, 0]}]


def test_kuksa_publish_refuses_an_int32_out_of_range_and_sends_a_time_before_the_epoch_normalised(cpp, broker):
    """An int32 outside int32 is refused (code 3, INVALID_ARGUMENT) before any call, never sent truncated; a timestamp
    before the epoch is sent as the protobuf Timestamp has it: seconds floored, nanos in [0, 1e9)."""
    target, log = broker
    pub = {"op": "kuksa-publish", "target": target, "path": "Vehicle.Powertrain.Transmission.CurrentGear", "timeout_s": 10}
    got = vectors(cpp, [dict(pub, value={"int32": 2**31}), dict(pub, value={"int32": -2**31 - 1}),
                        dict(pub, value={"int32": -2**31}, ts_ns=-1), dict(pub, value={"int32": 2**31 - 1}, ts_ns=-1500000000),
                        dict(pub, value={"uint32": 2**32})])        # a uint32 over its range is refused the same way
    assert [g["ok"] for g in got] == [False, False, True, True, False], got
    assert got[0]["code"] == got[1]["code"] == got[4]["code"] == 3, got
    assert [(r["value"], r["has_ts"], r["ts"]) for r in broker_log(log)] == [("int32", True, [-1, 999999999]),
                                                                            ("int32", True, [-2, 500000000])]


CHECK_DESC = r'''
import json, shutil, subprocess, sys, tempfile
from pathlib import Path
import grpc_tools
from google.protobuf import descriptor_pb2
from kuksa.val.v2 import types_pb2, val_pb2
src = Path(sys.argv[1])
with tempfile.TemporaryDirectory() as d:
    root = Path(d) / "p" / "kuksa" / "val" / "v2"
    root.mkdir(parents=True)
    for n in ("types.proto", "val.proto"):
        shutil.copyfile(src / n, root / n)
    out = Path(d) / "set.pb"
    subprocess.run([sys.executable, "-m", "grpc_tools.protoc", "-I", str(Path(d) / "p"), "-I",
                    str(Path(grpc_tools.__file__).parent / "_proto"), "--descriptor_set_out=" + str(out),
                    "kuksa/val/v2/types.proto", "kuksa/val/v2/val.proto"], check=True)
    def strip(m):
        for f in m.field:
            f.ClearField("json_name")
        for n in m.nested_type:
            strip(n)
    got = {}
    for f in descriptor_pb2.FileDescriptorSet.FromString(out.read_bytes()).file:
        for m in f.message_type:
            strip(m)
        got[f.name] = f
    print(json.dumps({m.DESCRIPTOR.name: got[m.DESCRIPTOR.name].SerializeToString(deterministic=True)
                      == descriptor_pb2.FileDescriptorProto.FromString(m.DESCRIPTOR.serialized_pb).SerializeToString(deterministic=True)
                      for m in (types_pb2, val_pb2)}))
'''


def test_the_protos_compile_to_the_wheels_own_descriptors(grpc_python, tmp_path):
    r = subprocess.run([grpc_python, "-I", "-B", "-c", CHECK_DESC, str(PKG / "proto")], capture_output=True, text=True,
                       timeout=300, cwd=str(tmp_path))
    if "No module named 'grpc_tools'" in r.stderr:
        skip_or_fail("the gRPC Python has no grpc_tools")
    assert r.returncode == 0, r.stderr[-2000:]
    assert json.loads(r.stdout) == {"kuksa/val/v2/types.proto": True, "kuksa/val/v2/val.proto": True}


# --- the clock seam -----------------------------------------------------------------------------------------------------

def test_the_deployed_binary_keeps_the_real_clock_whatever_its_environment(cpp):
    a, b = socket.socketpair()
    try:
        env = {"PATH": "/usr/bin:/bin", "LANG": "C", "SDVCPP_CLOCK_FD": str(b.fileno())}
        got = one(cpp, {"op": "clock", "sleep_ns": 20000000}, env=env, pass_fds=(b.fileno(),), timeout=30)
    finally:
        a.close()
        b.close()
    assert got["kind"] == "real", got
    assert got["mono1"] - got["mono0"] >= 20000000 and abs(got["wall0"] - time.time_ns()) < 3600 * 10**9


def test_the_test_variant_takes_its_time_from_the_control_socket(cpp):
    a, b = socket.socketpair()
    heard = []

    def answer():
        f = a.makefile("rwb", buffering=0)
        now = [1000, 5000]
        for line in f:
            heard.append(line.decode().strip())
            if line.startswith(b"now"):
                f.write(b"%d %d\n" % tuple(now))
            elif line.startswith(b"sleep "):
                d = int(line.split()[1])
                now = [now[0] + d, now[1] + d]
                f.write(b"ok\n")
    t = threading.Thread(target=answer, daemon=True)
    t.start()
    try:
        env = {"PATH": "/usr/bin:/bin", "LANG": "C", "SDVCPP_CLOCK_FD": str(b.fileno())}
        got = one(cpp, {"op": "clock", "sleep_ns": 7}, binary="sdvcpp_vectors-test", env=env, pass_fds=(b.fileno(),), timeout=30)
    finally:
        b.close()
    assert got == {"kind": "virtual", "mono0": 1000, "wall0": 5000, "mono1": 1007, "wall1": 5007}, got
    assert heard == ["now", "now", "sleep 7", "now", "now"], heard
    a.close()


def test_the_test_variant_refuses_to_run_without_its_control_socket(cpp):
    p = subprocess.run([str(cpp["sdvcpp_vectors-test"])], input=b'{"op":"clock","sleep_ns":1}\n', capture_output=True,
                       timeout=30, env={"PATH": "/usr/bin:/bin", "LANG": "C"})
    assert p.returncode == 2 and b"SDVCPP_CLOCK_FD" in p.stderr, (p.returncode, p.stderr)



NOT_OPEN = b"names a descriptor that is not open"


@pytest.mark.parametrize("value, why", [("-1", b"names no descriptor"), ("1000", NOT_OPEN), ("+1000", NOT_OPEN), (" 3", NOT_OPEN)])
def test_the_test_variant_refuses_at_init_a_descriptor_that_is_negative_or_not_open(cpp, value, why):
    """Refused at init(), before any case is read: a case that never asks the clock still ends with exit 2. A negative
    number is no descriptor at all, refused before fcntl is asked."""
    p = subprocess.run([str(cpp["sdvcpp_vectors-test"])], input=b'{"op":"sha256","hex":""}\n', capture_output=True,
                       timeout=30, env={"PATH": "/usr/bin:/bin", "LANG": "C", "SDVCPP_CLOCK_FD": value})
    assert p.returncode == 2 and b"SDVCPP_CLOCK_FD " + why in p.stderr and p.stdout == b"", (value, p.returncode, p.stdout,
                                                                                               p.stderr)


@pytest.mark.parametrize("answer", [b"no\n", b"ok \n", b"OK\n", b"\n"])
def test_the_test_variant_stops_on_a_sleep_answered_other_than_ok(cpp, answer):
    a, b = socket.socketpair()

    def control():
        f = a.makefile("rwb", buffering=0)
        for line in f:
            f.write(b"0 0\n" if line.startswith(b"now") else answer)
    t = threading.Thread(target=control, daemon=True)
    t.start()
    try:
        p = subprocess.run([str(cpp["sdvcpp_vectors-test"])], input=b'{"op":"clock","sleep_ns":5}\n', capture_output=True,
                           timeout=30, pass_fds=(b.fileno(),),
                           env={"PATH": "/usr/bin:/bin", "LANG": "C", "SDVCPP_CLOCK_FD": str(b.fileno())})
    finally:
        b.close()
    a.close()
    assert p.returncode == 2 and b"sleep" in p.stderr and p.stdout == b"", (answer, p.returncode, p.stdout, p.stderr)


@pytest.mark.parametrize("answer", [b"1\n", b"1 2 x\n", b"x 2\n", b"1 2 \n",
                                    b"9223372036854775808 0\n", b"0 9223372036854775808\n"])
def test_the_test_variant_stops_on_a_time_that_is_not_two_numbers(cpp, answer):
    """clock.hpp: the control socket's answer to `now` is `<mono_ns> <wall_ns>` and nothing else: one number, a third word,
    a first word that is no number, a trailing space and a number past int64 all end the process with exit 2 and nothing on stdout."""
    a, b = socket.socketpair()

    def control():
        f = a.makefile("rwb", buffering=0)
        for line in f:
            f.write(answer if line.startswith(b"now") else b"ok\n")
    t = threading.Thread(target=control, daemon=True)
    t.start()
    try:
        p = subprocess.run([str(cpp["sdvcpp_vectors-test"])], input=b'{"op":"clock","sleep_ns":0}\n', capture_output=True,
                           timeout=30, pass_fds=(b.fileno(),),
                           env={"PATH": "/usr/bin:/bin", "LANG": "C", "SDVCPP_CLOCK_FD": str(b.fileno())})
    finally:
        b.close()
    a.close()
    assert p.returncode == 2 and b"not `<mono_ns> <wall_ns>`" in p.stderr and p.stdout == b"", (answer, p.returncode, p.stdout,
                                                                                               p.stderr)
