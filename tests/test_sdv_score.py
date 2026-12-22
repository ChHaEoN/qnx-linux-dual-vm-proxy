"""The cluster feed over S-CORE's mw::com inside a board (sdv/score): libcl_score, cl-gw, the probe and the builder.
The specification is in the project's design notes, not in this tree.

What is tested, and how:

- Without S-CORE, in hosted CI too: the pin and the staged file list of build_score.py, and its build step by step on a
  stand-in clone and a stand-in bazel; that only cl_score.cpp includes S-CORE; the two configurations' instances; the late
  and gap rules of cl_late.h at, one below and one above their bounds, through a gcc driver; the workflow's mypy list; the
  README's text; cl_gw.cpp built by g++ against a stand-in cl_score written in C (no S-CORE), in both modes: bind address,
  lengths, counts, SIGINT, and the gap rule's emptying at its worst (an empty datagram in a stopped gateway's queue).
- With the binaries build_score.py made for the sources as they are (skipped without them, failed under
  SDV_SCORE_REQUIRED=1), on x86 Linux, every process in one `unshare -rm` of the test's own with a private /dev/shm and
  /tmp, on loopback addresses: both hops for every vector of the feed v1 and v2 fixtures, byte for byte, against the same
  step without S-CORE; the cluster's play walk against its goldens; each process killed and started again;
  start orders; a second provider; a gateway paused past the stale bound; the refused arguments; what /dev/shm holds after
  each order of ending, and the modes of what is there; a sample whose length field is out of range; a reader that falls
  behind; a configuration S-CORE cannot use; the C interface's promises from a driver of its own (opens before the start,
  the look every 100 ms, the newest 3, the late bound, a buffer too small, a bad length with a big buffer).

The probe (score_probe.c) is built here by gcc from today's cluster files and loads libcl_score.so with dlopen.

Every value sent is a simulated vehicle value or a fixture's; every time below is a design value or a margin.

What these tests do NOT show: the feed on a board, on aarch64 or on QNX; any timing (a wait ends on what is awaited, and its
bound is a margin); the network between the boards; more than one reader of an instance; any safety property.
"""
from __future__ import annotations

import contextlib
import json
import os
import random
import re
import select
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
SCORE = REPO / "sdv" / "score"
CLUSTER = REPO / "sdv" / "cluster"
FIXTURES = HERE / "fixtures" / "cluster"
MANIFEST = FIXTURES / "render" / "manifest-1920x1080.sha256"
PLAY = CLUSTER / "day2-play.jsonl"
PI4, ORIN = SCORE / "pi4.json", SCORE / "orin.json"
PI4_SPEC, ORIN_SPEC = "sdv/cluster/pi4", "sdv/cluster/orin"
REQUIRE_ENV, REQUIRE_GCC_ENV = "SDV_SCORE_REQUIRED", "SDV_REQUIRE_GEN"
CFLAGS = ("-std=c99", "-Wall", "-Wextra", "-ffp-contract=off", "-O2", "-Werror", "-Wpedantic")
MS = 1_000_000

_saved = sys.dont_write_bytecode
sys.dont_write_bytecode = True
for _p in (SCORE, CLUSTER):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
import build_score as bs  # noqa: E402
import clfeed as cf  # noqa: E402
import feed as fd  # noqa: E402

sys.dont_write_bytecode = _saved

# Margins and design values of this file.
WAIT_S = 20.0            # the bound of every wait on a process
PAUSE_S = 1.2            # a pause past the stale bound, with datagrams queued all through it
QUIET_S = 0.6            # past CL_STALE_MS, with no datagram
LATE_MS = 100            # the late and the gap bound (cl_late.h)


def _missing(env, what):
    """An input is not there: skip, or fail under env=1 (read strictly: 1, or off)."""
    value = os.environ.get(env)
    if value == "1":
        pytest.fail("%s=1 and an input of the score tests is missing: %s" % (env, what), pytrace=False)
    if value not in (None, "", "0"):
        pytest.fail("%s is %r: it is 1, or unset (a mistyped switch must not read as off)" % (env, value), pytrace=False)
    pytest.skip(what)


def _gcc():
    gcc = shutil.which("gcc")
    if gcc is None or not sys.platform.startswith("linux"):
        _missing(REQUIRE_GCC_ENV, "gcc on Linux")
    return gcc


# ============================================================ the pin, the staged files, the configurations

def test_the_pin_is_s_core_communication_v0_7_0_and_the_staged_list_is_the_files_of_the_build():
    assert bs.PIN == "e4fba937dbd9882455b42da53c331221581138e2"
    assert bs.STAGED == ("BUILD.overlay", "cl_gw.cpp", "cl_late.h", "cl_score.cpp", "cl_score.h")
    assert bs.PACKAGE == "score/someip/sdv_score"
    overlay = (SCORE / "BUILD.overlay").read_text(encoding="ascii")
    named = set(re.findall(r'"([A-Za-z_0-9]+\.(?:cpp|h|c))"', overlay))
    assert named == set(bs.STAGED) - {"BUILD.overlay"}, named
    for name in bs.STAGED:
        assert b"\r" not in (SCORE / name).read_bytes(), name
    assert bs.main(["check"]) == 0


def test_no_file_but_cl_score_cpp_includes_s_core():
    found = []
    for p in sorted((REPO / "sdv").rglob("*")):
        if p.suffix in (".c", ".cc", ".cpp", ".h", ".hpp") and re.search(
                r'(?m)^\s*#\s*include\s*["<]score/', p.read_text(encoding="utf-8", errors="replace")):
            found.append(p.relative_to(REPO).as_posix())
    assert found == ["sdv/score/cl_score.cpp"]


@pytest.mark.parametrize("path, spec, number", [(ORIN, ORIN_SPEC, 1), (PI4, PI4_SPEC, 2)], ids=["orin", "pi4"])
def test_each_configuration_has_its_own_instance_of_the_one_service(path, spec, number):
    conf = json.loads(path.read_text(encoding="ascii"))
    (kind,), (instance,) = conf["serviceTypes"], conf["serviceInstances"]
    other = json.loads((PI4 if path == ORIN else ORIN).read_text(encoding="ascii"))
    assert kind == other["serviceTypes"][0], "one service type on both boards"
    assert [e["eventName"] for e in kind["bindings"][0]["events"]] == ["Datagram"]
    assert instance["instanceSpecifier"] == spec
    assert instance["serviceTypeName"] == kind["serviceTypeName"] and instance["version"] == kind["version"]
    (deployed,) = instance["instances"]
    assert (deployed["instanceId"], deployed["asil-level"], deployed["binding"]) == (number, "QM", "SHM")
    assert deployed["events"] == [{"eventName": "Datagram", "numberOfSampleSlots": 8, "maxSubscribers": 2}]


def test_the_interface_s_design_values_are_the_specification_s():
    header = (SCORE / "cl_score.h").read_text(encoding="ascii")
    assert re.findall(r"(?m)^#define CL_SCORE_BYTES (\d+)$", header) == ["1400"]
    late = (SCORE / "cl_late.h").read_text(encoding="ascii")
    assert re.findall(r"(?m)^#define (CL_(?:LATE|GAP)_NS) (\d+)ull\b", late) == [
        ("CL_LATE_NS", str(LATE_MS * MS)), ("CL_GAP_NS", str(LATE_MS * MS))]
    gw = (SCORE / "cl_gw.cpp").read_text(encoding="ascii")
    assert re.findall(r"(?m)^#define GW_PORT (\d+)\b", gw) == [str(cf.PORT)]
    # no test may bind the fixed port, so the default is read in the source
    assert "o->port = value[3] ? parse_port(value[3]) : static_cast<std::uint16_t>(GW_PORT);" in gw
    assert re.findall(r"(?m)^#define (GW_(?:IN|OUT)_WAIT_MS) (\d+)\b", gw) == [("GW_IN_WAIT_MS", "50"), ("GW_OUT_WAIT_MS", "10")]


# ============================================================ cl_late.h, in plain C

LATE_C = r"""
#include <inttypes.h>
#include <stdio.h>
#include <string.h>
#include "cl_late.h"

int main(void)
{
	char rule[8];
	uint64_t a, b;

	while (scanf("%7s %" SCNu64 " %" SCNu64, rule, &a, &b) == 3)
		printf("%d\n", strcmp(rule, "late") ? cl_gap(a, b) : cl_late(a, b));
	return 0;
}
"""
BOUND = LATE_MS * MS
BASE = 10 ** 15
LATE_CASES = [(BASE, BASE + BOUND - 1, 0), (BASE, BASE + BOUND, 0), (BASE, BASE + BOUND + 1, 1), (BASE, BASE, 0),
              (BASE + 1, BASE, 0), (BASE + 10 * BOUND, BASE, 0), (2 ** 64 - 1, 0, 0), (0, 2 ** 64 - 1, 1), (0, BOUND, 0),
              (0, BOUND + 1, 1)]


@pytest.fixture(scope="module")
def late_driver(tmp_path_factory):
    gcc = _gcc()
    d = tmp_path_factory.mktemp("late")
    (d / "late.c").write_text(LATE_C, encoding="ascii")
    subprocess.run([gcc, *CFLAGS, "-I", str(SCORE), "-o", str(d / "late"), str(d / "late.c")], check=True)
    return d / "late"


@pytest.mark.parametrize("rule", ["late", "gap"])
def test_the_rule_drops_over_its_bound_only_and_never_a_time_after_now(late_driver, rule):
    text = "".join("%s %d %d\n" % (rule, a, b) for a, b, _want in LATE_CASES)
    got = subprocess.run([str(late_driver)], input=text, capture_output=True, text=True, check=True).stdout.split()
    assert got == [str(want) for _a, _b, want in LATE_CASES]


# ============================================================ build_score.py, on a stand-in clone and a stand-in bazel

BAZEL = r"""#!/bin/bash
printf '%s\n' "$*" >> "$STUB/args"
ls score/someip/sdv_score > "$STUB/staged"
[ ! -e "$STUB/fail" ] || exit 7
mkdir -p bazel-bin/score/someip/sdv_score "$STUB/base/execroot/_main/bazel-out"
ln -sfn "$STUB/base/execroot/_main/bazel-out" bazel-out
for f in libcl_score.so cl-gw; do cp "$STUB/elf" bazel-bin/score/someip/sdv_score/$f; done
"""


ARM_LOADER = b"/lib/ld-linux-aarch64.so.1\0"


def elf(machine, tail=b"", bits=2):
    """The head of an ELF file for a machine, and a tail."""
    return b"\x7fELF" + bytes([bits, 1, 1]) + bytes(11) + machine.to_bytes(2, "little") + bytes(44) + tail


def _git(d, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-C", str(d), *args], check=True,
                   capture_output=True)


@pytest.fixture
def clone(tmp_path, monkeypatch):
    """A repository with one commit, taken as the pin, and a bazel that records its arguments."""
    if shutil.which("git") is None or not sys.platform.startswith("linux"):
        _missing(REQUIRE_GCC_ENV, "git on Linux")
    for name in [n for n in os.environ if n.startswith("GIT_")]:
        monkeypatch.delenv(name)
    c, stub = tmp_path / "clone", tmp_path / "stub"
    (c / "score" / "someip").mkdir(parents=True)
    stub.mkdir()
    for name in ("LICENSE", "NOTICE", "score/someip/BUILD"):
        (c / name).write_text("%s of the stand-in\n" % name, encoding="ascii")
    (c / ".gitignore").write_text("bazel-*\nuser.bazelrc\n", encoding="ascii")
    for arch, name in (("amd64", "acl-deb"), ("arm64", "acl-deb-aarch64")):
        acl = stub / "base" / "external" / ("score_baselibs++_repo_rules+" + name) / "usr" / "share" / "doc" / "libacl1-dev"
        acl.mkdir(parents=True)
        (acl / "copyright").write_text("libacl of the stand-in, %s\n" % arch, encoding="ascii")
    (stub / "base" / "external" / "score_baselibs+").mkdir()
    (stub / "base" / bs.BASELIBS_NOTICE).write_text("baselibs of the stand-in\n", encoding="ascii")
    (stub / "LGPL-2.1").write_text("the licence of the stand-in\n", encoding="ascii")
    monkeypatch.setattr(bs, "LGPL_TEXT", stub / "LGPL-2.1")
    _git(tmp_path, "init", "-q", str(c))
    _git(c, "add", "-A")
    _git(c, "commit", "-q", "-m", "one")
    head = subprocess.run(["git", "-C", str(c), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
    (stub / "bazel").write_text(BAZEL, encoding="ascii")
    (stub / "bazel").chmod(0o755)
    (stub / "elf").write_bytes(elf(62))
    monkeypatch.setenv("STUB", str(stub))
    monkeypatch.setenv("PATH", "%s:%s" % (stub, os.environ["PATH"]))
    monkeypatch.setenv(bs.CACHE_ENV, str(tmp_path / "cache"))
    monkeypatch.setattr(bs, "PIN", head)
    return c


def _build(clone, *more):
    return bs.main(["build", "--clone", str(clone), *more])


def test_a_build_stages_the_listed_files_runs_bazel_and_leaves_the_clone_as_it_was(clone, tmp_path):
    stub = tmp_path / "stub"
    assert _build(clone) == 0
    (args,) = (stub / "args").read_text().splitlines()
    assert args.split(" build ")[0].split()[:2] == ["--nohome_rc", "--nosystem_rc"], "no settings from outside the clone"
    assert "--config" not in args and "--override_repository" not in args
    assert " build " in args and " -c opt " in args and " --jobs=4 " in args
    assert "//score/someip/sdv_score:libcl_score.so" in args and "//score/someip/sdv_score:cl-gw" in args
    assert (stub / "staged").read_text().split() == sorted(["BUILD", "cl_gw.cpp", "cl_late.h", "cl_score.cpp", "cl_score.h"])
    assert not (clone / bs.PACKAGE).exists()
    out = bs.out_dir("amd64")
    assert out == tmp_path / "cache" / "amd64" / bs.sources_digest()
    assert sorted(p.name for p in out.iterdir()) == ["LICENSE", "NOTICE", "SHA256SUMS", "baselibs.NOTICE", "cl-gw",
                                                    "libacl.LGPL-2.1", "libacl.copyright", "libcl_score.so"]
    assert (out / "NOTICE").read_text() == "NOTICE of the stand-in\n"
    assert (out / "baselibs.NOTICE").read_text() == "baselibs of the stand-in\n"
    assert (out / "libacl.copyright").read_text() == "libacl of the stand-in, amd64\n"
    assert (out / "libacl.LGPL-2.1").read_text() == "the licence of the stand-in\n"
    assert {ln.split("  ")[1] for ln in (out / "SHA256SUMS").read_text().splitlines()} == {
        p.name for p in out.iterdir()} - {"SHA256SUMS"}
    assert bs.built("amd64") == out
    assert _build(clone) == 0 and len((stub / "args").read_text().splitlines()) == 1, "a finished build is not run again"
    (out / "cl-gw").write_bytes(b"changed")
    assert bs.built("amd64") is None
    assert _build(clone) == 0 and bs.built("amd64") == out, "a spoilt one is"


def test_an_arm64_build_takes_upstream_s_configuration_and_goes_to_a_directory_of_its_own(clone, tmp_path):
    stub = tmp_path / "stub"
    (stub / "elf").write_bytes(elf(183, ARM_LOADER))
    assert _build(clone, "--arch", "arm64") == 0
    (args,) = (stub / "args").read_text().splitlines()
    assert " -c opt --config=linux_arm64_gcc_12 --jobs=4 " in args and "--override_repository" not in args
    out = bs.built("arm64")
    assert out == tmp_path / "cache" / "arm64" / bs.sources_digest() and bs.built("amd64") is None
    assert out is not None and (out / "libacl.copyright").read_text() == "libacl of the stand-in, arm64\n"
    assert _build(clone, "--arch", "arm64") == 0 and len((stub / "args").read_text().splitlines()) == 1


@pytest.mark.parametrize("what", [elf(62), elf(183), elf(183, b"/usr/lib/ldqnx-64.so.2\0")], ids=["amd64", "no loader", "QNX"])
def test_a_program_of_another_system_is_no_arm64_result(clone, tmp_path, what):
    (tmp_path / "stub" / "elf").write_bytes(what)
    assert _build(clone, "--arch", "arm64") == 1
    assert bs.built("arm64") is None and not list((tmp_path / "cache").rglob("cl-gw"))


def test_a_32_bit_file_of_the_right_machine_is_no_result(clone, tmp_path, capsys):
    (tmp_path / "stub" / "elf").write_bytes(elf(62, bits=1))
    assert _build(clone) == 1
    assert "no amd64 ELF file" in capsys.readouterr().err and bs.built("amd64") is None


def test_bazel_runs_at_the_lowest_priority(clone, tmp_path):
    stub = tmp_path / "stub"
    (stub / "bazel").write_text(BAZEL + 'nice > "$STUB/nice"\n', encoding="ascii")
    assert _build(clone) == 0
    assert (stub / "nice").read_text().strip() == "19"


def test_git_settings_of_the_caller_reach_neither_git_nor_bazel(clone, tmp_path, monkeypatch):
    stub = tmp_path / "stub"
    (stub / "bazel").write_text(BAZEL + 'env > "$STUB/env"\n', encoding="ascii")
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "nowhere"))
    assert _build(clone) == 0
    assert "GIT_DIR" not in (stub / "env").read_text()


def test_a_staged_file_with_a_carriage_return_or_a_list_that_differs_is_refused(tmp_path, monkeypatch, capsys):
    for name in bs.STAGED:
        shutil.copy(SCORE / name, tmp_path / name)
    monkeypatch.setattr(bs, "HERE", tmp_path)
    assert bs.main(["check"]) == 0
    late, overlay = tmp_path / "cl_late.h", tmp_path / "BUILD.overlay"
    late.write_bytes(late.read_bytes().replace(b"\n", b"\r\n", 1))
    assert bs.main(["check"]) == 2 and "carriage return" in capsys.readouterr().err
    shutil.copy(SCORE / "cl_late.h", late)
    overlay.write_text(overlay.read_text(encoding="ascii").replace('["cl_gw.cpp"]', '["cl_gw.cpp", "more.cpp"]'), encoding="ascii")
    assert bs.main(["check"]) == 2 and "differ" in capsys.readouterr().err


def test_a_clone_at_another_commit_or_with_an_edited_tracked_file_is_refused(clone, tmp_path, monkeypatch, capsys):
    (clone / "NOTICE").write_text("edited\n", encoding="ascii")
    assert _build(clone) == 2
    assert "edited" in capsys.readouterr().err
    _git(clone, "checkout", "-q", "--", "NOTICE")
    monkeypatch.setattr(bs, "PIN", "0" * 40)
    assert _build(clone) == 2
    assert "commit" in capsys.readouterr().err
    assert _build(tmp_path) == 2, "no clone"
    assert not (tmp_path / "stub" / "args").exists() and not (tmp_path / "cache").exists()


def test_a_clone_with_a_user_bazelrc_is_refused(clone, tmp_path, capsys):
    """Upstream's .bazelrc reads the file when it is there, and upstream's .gitignore keeps it out of git's status."""
    (clone / "user.bazelrc").write_text("build -c dbg\n", encoding="ascii")
    assert _build(clone) == 2
    assert "user.bazelrc" in capsys.readouterr().err
    assert not (tmp_path / "stub" / "args").exists() and not (tmp_path / "cache").exists()


@pytest.mark.parametrize("what", ["copyright", "LGPL-2.1"])
def test_a_build_without_libacl_s_copyright_file_or_its_licence_s_text_gives_no_result(clone, tmp_path, what):
    for path in (tmp_path / "stub").rglob(what):
        path.unlink()
    assert _build(clone) == 1
    assert bs.built("amd64") is None and not list((tmp_path / "cache").rglob("cl-gw"))


def test_a_failed_build_or_another_machine_leaves_no_result_and_no_staged_package(clone, tmp_path):
    stub = tmp_path / "stub"
    (stub / "fail").touch()
    assert _build(clone) == 1
    assert not (clone / bs.PACKAGE).exists() and bs.built("amd64") is None
    (stub / "fail").unlink()
    (stub / "elf").write_bytes(elf(183))
    assert _build(clone) == 1
    assert not (clone / bs.PACKAGE).exists() and bs.built("amd64") is None
    assert not list((tmp_path / "cache").rglob("cl-gw"))


def test_the_sources_digest_moves_with_each_staged_file_and_with_the_pin(tmp_path, monkeypatch, capsys):
    for name in bs.STAGED:
        shutil.copy(SCORE / name, tmp_path / name)
    first = bs.sources_digest(tmp_path)
    assert first == bs.sources_digest()
    seen = {first}
    for name in bs.STAGED:
        (tmp_path / name).write_bytes((tmp_path / name).read_bytes() + b"\n")
        seen.add(bs.sources_digest(tmp_path))
    monkeypatch.setattr(bs, "PIN", "0" * 40)
    seen.add(bs.sources_digest(tmp_path))
    assert len(seen) == len(bs.STAGED) + 2
    assert bs.main(["sources"]) == 0
    printed = capsys.readouterr().out
    assert all(name in printed for name in bs.STAGED) and bs.sources_digest() in printed


def test_the_sources_digest_moves_with_the_build_flags_and_with_an_arch_s_configuration(monkeypatch):
    first = bs.sources_digest()
    monkeypatch.setattr(bs, "FLAGS", ("-c", "dbg"))
    assert bs.sources_digest() != first
    monkeypatch.undo()
    for arch in bs.CONFIG:
        monkeypatch.setattr(bs, "CONFIG", {**bs.CONFIG, arch: ("--config=another",)})
        assert bs.sources_digest() != first, arch
        monkeypatch.undo()


def test_a_package_left_by_a_killed_build_is_replaced_and_an_untracked_file_is_no_reason_to_refuse(clone, tmp_path):
    (clone / bs.PACKAGE).mkdir(parents=True)
    (clone / bs.PACKAGE / "left_over.cpp").write_text("from a build that was killed\n", encoding="ascii")
    (clone / "notes.txt").write_text("somebody's, untracked\n", encoding="ascii")
    assert _build(clone) == 0
    assert (tmp_path / "stub" / "staged").read_text().split() == sorted(["BUILD", "cl_gw.cpp", "cl_late.h", "cl_score.cpp",
                                                                          "cl_score.h"])
    assert not (clone / bs.PACKAGE).exists() and (clone / "notes.txt").exists()
    assert bs.built("amd64") is not None


def test_the_two_binaries_in_the_cache_are_executable(clone):
    assert _build(clone) == 0
    out = bs.built("amd64")
    assert out is not None
    assert [(out / name).stat().st_mode & 0o777 for name in bs.RESULTS] == [0o755, 0o755]


def test_a_build_interrupted_while_it_waits_for_the_lock_leaves_the_running_builds_package(clone, tmp_path):
    """The build that holds the lock has its package staged; the one that waits must not clean it up when it is stopped."""
    import fcntl

    package = clone / bs.PACKAGE
    package.mkdir(parents=True)
    (package / "BUILD").write_text("the running build's\n", encoding="ascii")
    held = os.open(str(clone), os.O_RDONLY)
    fcntl.flock(held, fcntl.LOCK_EX)
    main = threading.main_thread().ident
    assert main is not None
    timer = threading.Timer(0.5, lambda: signal.pthread_kill(main, signal.SIGINT))
    timer.start()
    try:
        with pytest.raises(KeyboardInterrupt):
            bs.build(clone, "amd64")
        assert (package / "BUILD").read_text() == "the running build's\n"
        assert not (tmp_path / "stub" / "args").exists(), "it never ran bazel"
    finally:
        timer.cancel()
        os.close(held)


# ============================================================ with the binaries: the namespace and its processes

class Proc:
    """One process inside the box; its standard output and error are files of the box's directory."""

    def __init__(self, box, name, argv):
        self.name, self.out, self.err = name, box.dir / (name + ".out"), box.dir / (name + ".err")
        with open(self.out, "wb") as out, open(self.err, "wb") as err:
            self.p = subprocess.Popen(box.enter + [str(a) for a in argv], stdin=subprocess.PIPE, stdout=out, stderr=err)

    def lines(self, start=""):
        """The finished lines printed so far that begin with start: S-CORE's own log lines are among the rest."""
        text = self.out.read_bytes().decode("utf-8", "replace")
        return [ln for ln in text.split("\n")[:-1] if ln.startswith(start)]

    def say(self, line):
        assert self.p.stdin is not None
        self.p.stdin.write((line + "\n").encode("ascii"))
        self.p.stdin.flush()

    def wait_line(self, start, after=0, timeout=WAIT_S):
        """The line number `after` (from 0) of those that begin with start."""
        end = time.monotonic() + timeout
        while True:
            got = self.lines(start)
            if len(got) > after:
                return got[after]
            assert self.p.poll() is None, "%s ended (%r): %s" % (self.name, self.p.returncode, self.text())
            assert time.monotonic() < end, "%s: no line %r: %s" % (self.name, start, self.text())
            time.sleep(0.002)

    def text(self):
        return (self.out.read_bytes() + self.err.read_bytes()).decode("utf-8", "replace")

    def end(self, sig=None):
        """End it: by the signal, or by closing its standard input. Its exit code."""
        if sig is not None:
            self.p.send_signal(sig)
        elif self.p.stdin is not None:
            self.p.stdin.close()
            self.p.stdin = None
        return self.p.wait(WAIT_S)

    def stopped(self):
        """SIGSTOP, and the state it brings seen."""
        self.p.send_signal(signal.SIGSTOP)
        end = time.monotonic() + WAIT_S
        while Path("/proc/%d/stat" % self.p.pid).read_text().rsplit(")", 1)[1].split()[0] != "T":
            assert time.monotonic() < end, "not stopped"
            time.sleep(0.001)


# Loaded into cl-gw before libc: a pause at one exact point, where SIGSTOP would hit one by luck only. While the file
# /srv/pause-NAME is there, the next call NAME on an IPv4 socket (recv: one that has a datagram to return) removes it,
# makes /srv/paused-NAME and waits for /srv/go-NAME: recv and send before they act, bind once it is done, and "drained"
# is a recv that found nothing. While /srv/slow-poll is there, every poll of such a socket returns SLOW_MS later.
HOOK_C = r"""
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <stdio.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>

#define SLOW_MS 25

static int inet(int fd)
{
	struct sockaddr_storage sa;
	socklen_t n = sizeof sa;

	return getsockname(fd, (struct sockaddr *)&sa, &n) == 0 && sa.ss_family == AF_INET;
}

static void gate(const char *name)
{
	const struct timespec ms = { 0, 1000000 };
	char path[64];

	snprintf(path, sizeof path, "/srv/pause-%s", name);
	if (unlink(path) != 0)
		return;
	snprintf(path, sizeof path, "/srv/paused-%s", name);
	close(open(path, O_CREAT | O_WRONLY, 0600));
	snprintf(path, sizeof path, "/srv/go-%s", name);
	while (access(path, F_OK) != 0)
		nanosleep(&ms, NULL);
}

ssize_t recv(int fd, void *buf, size_t len, int flags)
{
	ssize_t (*real)(int, void *, size_t, int) = (ssize_t (*)(int, void *, size_t, int))dlsym(RTLD_NEXT, "recv");
	ssize_t r;
	char one;

	if (inet(fd) && real(fd, &one, 1, MSG_PEEK | MSG_DONTWAIT) >= 0)
		gate("recv");
	r = real(fd, buf, len, flags);
	if (r < 0 && inet(fd))
		gate("drained");
	return r;
}

ssize_t send(int fd, const void *buf, size_t len, int flags)
{
	ssize_t (*real)(int, const void *, size_t, int) = (ssize_t (*)(int, const void *, size_t, int))dlsym(RTLD_NEXT, "send");

	if (inet(fd))
		gate("send");
	return real(fd, buf, len, flags);
}

int bind(int fd, const struct sockaddr *sa, socklen_t len)
{
	int (*real)(int, const struct sockaddr *, socklen_t) =
		(int (*)(int, const struct sockaddr *, socklen_t))dlsym(RTLD_NEXT, "bind");
	int r = real(fd, sa, len);

	if (inet(fd))
		gate("bind");
	return r;
}

int poll(struct pollfd *fds, nfds_t n, int timeout)
{
	int (*real)(struct pollfd *, nfds_t, int) = (int (*)(struct pollfd *, nfds_t, int))dlsym(RTLD_NEXT, "poll");
	const struct timespec slow = { 0, SLOW_MS * 1000000L };
	int r = real(fds, n, timeout), err = errno;

	if (n == 1 && inet(fds[0].fd) && access("/srv/slow-poll", F_OK) == 0)
		nanosleep(&slow, NULL);
	errno = err;
	return r;
}
"""


class Box:
    """A user and mount namespace with its own /dev/shm and /tmp, held by a `cat` that ends with this process. The test's
    directory is under the host's /tmp, so inside the box it stands at /srv."""

    def __init__(self, directory, binaries, probe):
        self.dir, self.bin = directory, binaries
        shutil.copy(probe, directory / "score-probe")
        self.procs = []
        self.holder = subprocess.Popen(
            ["unshare", "-rm", "sh", "-c", "mount --bind \"$0\" /srv && mount -t tmpfs tmpfs /tmp && "
             "mount -t tmpfs tmpfs /dev/shm && echo up && exec cat", str(directory)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        assert self.holder.stdout is not None and self.holder.stdout.readline() == b"up\n", "no user namespace"
        self.enter = ["nsenter", "-t", str(self.holder.pid), "-U", "-m", "--preserve-credentials", "--"]
        self.n = 0

    def start(self, name, *argv):
        self.n += 1
        p = Proc(self, "%02d-%s" % (self.n, name), argv)
        self.procs.append(p)
        return p

    def send(self, spec, conf, *offset_ms):
        p = self.start("send", "/srv/score-probe", "send", self.bin / "libcl_score.so", conf, spec, *offset_ms)
        p.wait_line("probe: ready")
        return p

    def read(self, spec, conf):
        p = self.start("read", "/srv/score-probe", "read", self.bin / "libcl_score.so", conf, spec)
        p.wait_line("probe: ready")
        return p

    def gw(self, mode, spec, conf, *args, ready=True, hook=False):
        preload = ["env", "LD_PRELOAD=/srv/hook.so"] if hook else []
        p = self.start("gw-" + mode, *preload, self.bin / "cl-gw", mode, "--config", conf, "--instance", spec, *args)
        if ready:
            p.wait_line("cl-gw: ready")
        return p

    def hook(self):
        """hook.so, built in the box's directory."""
        (self.dir / "hook.c").write_text(HOOK_C, encoding="ascii")
        subprocess.run([_gcc(), "-Wall", "-Werror", "-O2", "-shared", "-fPIC", "-o", str(self.dir / "hook.so"),
                        str(self.dir / "hook.c"), "-ldl"], check=True)

    def arm(self, name):
        (self.dir / ("pause-" + name)).touch()

    def paused(self, name):
        """The hooked call stands at its gate."""
        end = time.monotonic() + WAIT_S
        while not (self.dir / ("paused-" + name)).exists():
            assert time.monotonic() < end, "%s is not reached" % name
            time.sleep(0.001)

    def go(self, name):
        (self.dir / ("go-" + name)).touch()

    def run(self, *argv):
        return subprocess.run(self.enter + [str(a) for a in argv], capture_output=True, text=True, check=True).stdout

    def close(self):
        for p in self.procs:
            if p.p.poll() is None:
                p.p.kill()
            p.p.wait(WAIT_S)
            if p.p.stdin is not None:
                try:
                    p.p.stdin.close()
                except BrokenPipeError:
                    pass
        assert self.holder.stdin is not None and self.holder.stdout is not None
        self.holder.stdin.close()
        self.holder.wait(WAIT_S)
        self.holder.stdout.close()


@pytest.fixture(scope="module")
def binaries():
    found = bs.built("amd64") if sys.platform.startswith("linux") else None
    if found is None:
        _missing(REQUIRE_ENV, "the binaries of these sources (build_score.py build --clone DIR)")
    return found


@pytest.fixture(scope="module")
def probe(tmp_path_factory):
    gcc = _gcc()
    out = tmp_path_factory.mktemp("probe") / "score-probe"
    subprocess.run([gcc, *CFLAGS, "-I", str(SCORE), "-I", str(CLUSTER), "-o", str(out), str(SCORE / "score_probe.c")]
                   + [str(CLUSTER / n) for n in ("cl_step.c", "cl_feed.c", "cl_render.c")] + ["-ldl", "-lm"], check=True)
    return out


@pytest.fixture
def box(binaries, probe, tmp_path):
    b = Box(tmp_path, binaries, probe)
    try:
        yield b
    finally:
        b.close()


def loopback():
    """A loopback address of this test's own, so that a port free on it stays free."""
    return "127.%d.%d.%d" % (random.randint(1, 254), random.randint(0, 255), random.randint(1, 254))


def free_port(host):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind((host, 0))
        return s.getsockname()[1]


class Chain:
    """Both hops on one host: probe send -> cl-gw out -> UDP -> cl-gw in -> probe read."""

    def __init__(self, box):
        self.box, self.out_addr, self.in_addr = box, loopback(), loopback()
        self.port = free_port(self.in_addr)
        self.p = {}

    def start(self, which):
        b = self.box
        if which == "send":
            self.p[which] = b.send(ORIN_SPEC, ORIN)
        elif which == "out":
            self.p[which] = b.gw("out", ORIN_SPEC, ORIN, "--bind", self.out_addr, "--to", self.in_addr, "--port", self.port)
        elif which == "in":
            self.p[which] = b.gw("in", PI4_SPEC, PI4, "--bind", self.in_addr, "--port", self.port)
        else:
            self.p[which] = b.read(PI4_SPEC, PI4)
        return self.p[which]


def took(line):
    """A `probe: took` line as (now_ms, result, the datagram)."""
    f = line.split(" ")
    return int(f[2]), int(f[3]), bytes.fromhex(f[4])


def state(reader):
    """The reader's state now, as a dictionary."""
    n = len(reader.lines("probe: state "))
    reader.say("state")
    f = reader.wait_line("probe: state ", after=n).split(" ")[2:]
    return dict(zip(f[::2], f[1::2]))


def wait_state(reader, good, what, timeout=WAIT_S):
    end = time.monotonic() + timeout
    while True:
        s = state(reader)
        if good(s):
            return s
        assert time.monotonic() < end, "%s: %r" % (what, s)
        time.sleep(0.02)


def live(s):
    return s["mode"] == "1" and s["fresh"][0] == "1"


def no_data(s):
    return s["mode"] == "0"


def counts(proc):
    """The gateway's counts line as a dictionary."""
    (line,) = proc.lines("cl-gw: %s " % ("in" if "gw-in" in proc.name else "out"))
    f = line.split(" ")[2:]
    return {k: int(v) for k, v in zip(f[::2], f[1::2])}


class Feeder:
    """A tick every 100 ms, as the feeder's: seq from 1 and the speed, handed to `give` with the time it was handed over."""

    def __init__(self, give, v=10.0):
        self.give, self.v, self.sent, self.on = give, v, {}, True
        self.stop = threading.Event()
        self.t = threading.Thread(target=self._run, daemon=True)
        self.t.start()

    def _run(self):
        seq = 0
        while not self.stop.wait(0.1):
            if not self.on:
                continue
            seq += 1
            now = time.monotonic_ns()
            self.sent[seq] = now
            try:
                self.give(cf.encode(seq, now, v=self.v))
            except (BrokenPipeError, ValueError, OSError):
                return

    def end(self):
        self.stop.set()
        self.t.join(WAIT_S)


def vectors(name):
    rows = [ln.split("\t") for ln in (FIXTURES / name).read_text(encoding="ascii").splitlines()]
    count = next(int(r[1]) for r in rows if r[0] == "records")
    out = [bytes.fromhex(r[1]) for r in rows if len(r) > 2 and r[2] in ("ok", "drop")]
    assert len(out) == count, (len(out), count)
    return out


# ============================================================ both hops

def test_the_library_exports_the_interface_and_nothing_else(binaries):
    out = subprocess.run(["nm", "-D", "--defined-only", str(binaries / "libcl_score.so")], check=True, capture_output=True,
                         text=True).stdout
    names = {ln.split()[-1] for ln in out.splitlines()}
    declared = set(re.findall(r"(?m)^[a-z].*?\b\*?(cl_score_\w+)\(", (SCORE / "cl_score.h").read_text(encoding="ascii")))
    assert names == declared and len(names) == 8


@pytest.mark.parametrize("name", ["feed-v1-vectors.txt", "qcf2-vectors.txt"])
def test_every_vector_crosses_both_hops_byte_for_byte_and_drops_as_without_s_core(box, name):
    """One at a time. A datagram a loaded host held up for more than the late bound is dropped by rule, so it is sent again
    until it arrives."""
    chain = Chain(box)
    for which in ("read", "in", "out", "send"):
        chain.start(which)
    send, read = chain.p["send"], chain.p["read"]
    sent = 0
    want = vectors(name)
    # the two hops find their providers within a look or two: the first datagram is sent until it arrives
    for i, data in enumerate(want):
        for _try in range(50):
            send.say(data.hex())
            assert send.wait_line("probe: sent", after=sent) == "probe: sent 0"
            sent += 1
            end = time.monotonic() + 2.0
            while len(read.lines("probe: took ")) <= i and time.monotonic() < end:
                time.sleep(0.001)
            if len(read.lines("probe: took ")) > i:
                break
        assert took(read.wait_line("probe: took ", after=i))[2] == data, i
    last = state(read)
    got = read.lines("probe: took ")
    assert [took(ln)[2] for ln in got] == want, "each once, in order"
    # the same bytes at the same times through the same step, with no S-CORE
    step = box.start("step", "/srv/score-probe", "step")
    for ln in got:
        now, _result, data = took(ln)
        step.say("%d %s" % (now, data.hex()))
    step.say("state %s" % last["now"])
    ref = step.wait_line("probe: state ").split(" ")[2:]
    assert step.lines("probe: took ") == got, "the same result for each"
    ref_state = dict(zip(ref[::2], ref[1::2]))
    own = ("late", "bad")            # the library's two counters, which step has none of
    assert {k: v for k, v in last.items() if k not in own} == {k: v for k, v in ref_state.items() if k not in own}
    assert any(int(n) for n in last["drops"].split(",")), "the vectors exercise the drops"
    assert chain.p["out"].end(signal.SIGTERM) == 0 and chain.p["in"].end(signal.SIGTERM) == 0
    o, i = counts(chain.p["out"]), counts(chain.p["in"])
    assert o["sent"] + o["refused"] + o["failed"] == o["taken"]
    assert i["published"] + i["flushed"] == i["received"] and i["failed"] == i["oversize"] == 0
    assert len(got) + int(last["late"]) <= i["published"] <= i["received"] <= o["sent"] <= sent


def test_play_s_walk_through_cl_gw_in_draws_each_golden_in_turn(box):
    """No hold is timed: a state of the walk is sent, one datagram at a time, until its golden is drawn and drawn again after
    the next datagram. A datagram a loaded host held up is dropped by rule (late, or flushed) and the panel may read NO DATA;
    the counts at the end allow for those and for no other loss."""
    text = PLAY.read_text(encoding="ascii")
    tags = re.findall(r"(?m)^# golden: (\S+)$", text)
    states = fd.parse_play(text)
    assert len(states) == len(tags) + 1 == 8
    golden = {m.group(2): m.group(1) for m in re.finditer(r"(?m)^(\w{64})  ([a-z-]+)-1920x1080\.ppm$",
                                                          MANIFEST.read_text(encoding="ascii"))}
    addr = loopback()
    port = free_port(addr)
    gw = box.gw("in", PI4_SPEC, PI4, "--bind", addr, "--port", port)
    read = box.read(PI4_SPEC, PI4)
    seq = 0

    def dump():
        k = len(read.lines("probe: dump "))
        read.say("dump /srv/dump.ppm 1920 1080")
        assert read.wait_line("probe: dump ", after=k) == "probe: dump 0"
        return bs.sha256(box.dir / "dump.ppm")

    def arrived():
        return [took(ln)[2] for ln in read.lines("probe: took ")]

    assert dump() == golden["no-data"], "before the feed"
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.connect((addr, port))

        def draw(values):
            """The next datagram of a state, a tick after the last, awaited at the reader; then what is drawn."""
            nonlocal seq
            seq += 1
            time.sleep(fd.TICK_MS / 1000)
            data = cf.encode(seq, time.monotonic_ns(), **values)
            s.send(data)
            end = time.monotonic() + 2.0             # one that is late or flushed never arrives
            while data not in arrived()[-1:] and time.monotonic() < end:
                time.sleep(0.002)
            return dump()

        draw(states[0].values)
        for name, st in zip(tags, states[1:]):
            end = time.monotonic() + 2 * WAIT_S
            drawn = 0
            while drawn < 2:
                assert time.monotonic() < end, "%s is not drawn" % name
                got = draw(st.values)
                assert not drawn or got in (golden[name], golden["no-data"]), "%s is settled" % name
                drawn = drawn + 1 if got == golden[name] else 0
    wait_state(read, no_data, "the feed ended")
    assert dump() == golden["no-data"]
    late, n = int(state(read)["late"]), len(arrived())
    assert gw.end(signal.SIGTERM) == 0
    c = counts(gw)
    assert c["received"] == seq and c["published"] + c["flushed"] == seq and n + late == c["published"], (seq, n, late, c)


# ============================================================ restarts, start orders, one provider

def _feed(chain):
    """The chain's feeder into whichever probe send runs."""
    return Feeder(lambda data: chain.p["send"].say(data.hex()))


@pytest.mark.parametrize("which", ["send", "out", "in", "read"])
def test_each_process_killed_and_started_again_gives_no_data_then_values(box, which):
    chain = Chain(box)
    for name in ("send", "out", "in", "read"):
        chain.start(name)
    feeder = _feed(chain)
    try:
        wait_state(chain.p["read"], live, "before the kill")
        chain.p[which].end(signal.SIGKILL)
        if which == "read":
            chain.start("read")
        else:
            wait_state(chain.p["read"], no_data, "%s is dead" % which)
            time.sleep(QUIET_S)
            assert no_data(state(chain.p["read"])), "and stays so"
            chain.start(which)
            if which == "send":          # a feeder started again counts from 1
                feeder.end()
                feeder = _feed(chain)
        wait_state(chain.p["read"], live, "%s is back" % which)
    finally:
        feeder.end()


@pytest.mark.parametrize("order", [("read", "in", "out", "send"), ("out", "send", "read", "in"), ("in", "read", "send", "out"),
                                   ("send", "out", "in", "read")], ids="-".join)
def test_any_start_order_works(box, order):
    chain = Chain(box)
    for name in order[:-1]:
        chain.start(name)
    if "read" in chain.p:
        time.sleep(QUIET_S)
        assert no_data(state(chain.p["read"])), "nothing is drawn before the last one runs"
    chain.start(order[-1])
    feeder = _feed(chain)
    try:
        wait_state(chain.p["read"], live, "-".join(order))
    finally:
        feeder.end()


def test_a_second_provider_of_an_instance_is_refused_and_the_first_goes_on(box):
    first = box.send(PI4_SPEC, PI4)
    second = box.start("send", "/srv/score-probe", "send", box.bin / "libcl_score.so", PI4, PI4_SPEC)
    assert second.p.wait(WAIT_S) == 1 and second.lines("probe: ready") == []
    gateway = box.gw("in", PI4_SPEC, PI4, "--bind", "127.0.0.1", "--port", free_port("127.0.0.1"), ready=False)
    assert gateway.p.wait(WAIT_S) == 1 and gateway.lines("cl-gw: ready") == []
    read = box.read(PI4_SPEC, PI4)
    feeder = Feeder(lambda data: first.say(data.hex()))
    try:
        wait_state(read, live, "the first provider")
    finally:
        feeder.end()


def test_a_reader_behind_takes_the_newest_three_in_order_and_skips_the_older_uncounted(box):
    send, read = box.send(PI4_SPEC, PI4, 60000), box.read(PI4_SPEC, PI4)
    send.say("aa")
    read.wait_line("probe: took ")
    read.stopped()
    for k in range(12):
        send.say("%02x" % k)
        assert send.wait_line("probe: sent", after=k + 1) == "probe: sent 0", "a reader behind never holds the sender up"
    read.p.send_signal(signal.SIGCONT)
    read.wait_line("probe: took ", after=3)
    send.say("bb")
    read.wait_line("probe: took ", after=4)
    assert [took(ln)[2].hex() for ln in read.lines("probe: took ")] == ["aa", "09", "0a", "0b", "bb"]
    s = state(read)
    assert (s["late"], s["bad"]) == ("0", "0")


# ============================================================ the late and the gap rule, at their call sites

def test_a_sample_stamped_over_the_bound_is_dropped_and_counted_and_one_stamped_ahead_is_kept(box):
    data = cf.encode(1, 0, v=10.0)
    send = box.send(PI4_SPEC, PI4, -5000)
    read = box.read(PI4_SPEC, PI4)
    end = time.monotonic() + WAIT_S
    while state(read)["late"] == "0":
        assert time.monotonic() < end
        send.say(data.hex())
        time.sleep(0.05)
    assert read.lines("probe: took ") == [], "a late sample is never handed out"
    assert send.end() == 0 and read.end() == 0
    send = box.send(PI4_SPEC, PI4, 5000)
    send.say(data.hex())
    read = box.read(PI4_SPEC, PI4)
    assert took(read.wait_line("probe: took "))[1:] == (0, data)
    assert state(read)["late"] == "0"


@pytest.mark.parametrize("sender", ["runs on", "falls silent"])
@pytest.mark.parametrize("which", ["in", "out"])
def test_a_gateway_paused_past_the_stale_bound_never_draws_the_old_queue(box, which, sender):
    """The one exception the specification states: a process paused between its last clock read and its send can still send
    that one datagram on resume, so one old datagram, the one in hand at the pause, is allowed here and no more."""
    chain = Chain(box)
    for name in ("read", "in", "out", "send"):
        chain.start(name)
    feeder, read = _feed(chain), chain.p["read"]
    try:
        wait_state(read, live, "before the pause")
        chain.p[which].stopped()
        paused = time.monotonic_ns()
        time.sleep(PAUSE_S)
        assert no_data(state(read)), "the pause is past the stale bound"
        if sender == "falls silent":
            feeder.on = False
            time.sleep(QUIET_S)
        before = len(read.lines("probe: took "))
        resumed = time.monotonic_ns()
        chain.p[which].p.send_signal(signal.SIGCONT)
        if sender == "runs on":
            wait_state(read, live, "after the resume")
        else:
            time.sleep(QUIET_S)
    finally:
        feeder.end()
    old = _old(feeder, read, before, resumed)
    assert len(old) <= 1, "the old queue is drawn: %r" % old
    assert all(feeder.sent[seq] < paused + LATE_MS * MS for seq in old), "only the one in hand at the pause"
    queued = [seq for seq, at in feeder.sent.items() if paused + LATE_MS * MS < at < resumed - LATE_MS * MS]
    assert len(queued) >= 5, "datagrams came during the pause"
    assert chain.p[which].end(signal.SIGTERM) == 0
    c = counts(chain.p[which])
    if which == "in":
        assert c["flushed"] >= len(queued) and c["published"] + c["flushed"] == c["received"]
    else:
        assert c["late"] >= 1


def _old(feeder, read, before, resumed):
    """The datagrams taken since the line `before` that were over the bound when the gateway ran again."""
    seqs = [int.from_bytes(took(ln)[2][8:16], "little") for ln in read.lines("probe: took ")[before:]]
    return [seq for seq in seqs if feeder.sent[seq] < resumed - LATE_MS * MS]


@pytest.mark.parametrize("where", ["recv", "bind", "drained"])
def test_cl_gw_in_paused_at_its_worst_points_publishes_nothing_that_queued(box, where):
    """The pause falls between the turn's clock read and the receive, after the bind and before the first turn, or right
    after the emptying that followed an earlier pause."""
    addr = loopback()
    port = free_port(addr)
    box.hook()
    read = box.read(PI4_SPEC, PI4)
    if where == "bind":
        box.arm(where)
    gateway = box.gw("in", PI4_SPEC, PI4, "--bind", addr, "--port", port, ready=where != "bind", hook=True)
    if where == "bind":
        box.paused(where)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        feeder = Feeder(lambda data: s.sendto(data, (addr, port)))
        try:
            if where != "bind":
                wait_state(read, live, "before the pause")
                if where == "drained":
                    gateway.stopped()
                    time.sleep(QUIET_S)
                box.arm(where)
                gateway.p.send_signal(signal.SIGCONT)
                box.paused(where)
            time.sleep(PAUSE_S)
            feeder.on = False                       # so that every datagram that waits is old, the newest too
            time.sleep(QUIET_S)
            before = len(read.lines("probe: took "))
            resumed = time.monotonic_ns()
            box.go(where)
            feeder.on = True
            wait_state(read, live, "after the resume")
        finally:
            feeder.end()
    assert _old(feeder, read, before, resumed) == [], "not even the one just received"
    assert gateway.end(signal.SIGTERM) == 0
    c = counts(gateway)
    assert c["flushed"] >= 5 and c["published"] + c["flushed"] == c["received"]


def test_cl_gw_out_reads_its_clock_at_every_take_so_only_the_datagram_in_hand_is_sent_old(box):
    """Three samples wait at one look, and the pause falls between the first one's clock read and its send: that one goes
    out old, the exception the specification states, and the two behind it are late."""
    addr = loopback()
    box.hook()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind((addr, 0))
        s.settimeout(WAIT_S)
        out = box.gw("out", ORIN_SPEC, ORIN, "--bind", "127.0.0.1", "--to", addr, "--port", s.getsockname()[1], hook=True)
        send = box.send(ORIN_SPEC, ORIN, 60000)
        send.say("00")
        assert s.recv(100) == b"\0", "the gateway has its subscription"
        send.end()
        send = box.send(ORIN_SPEC, ORIN, 900)       # stamped ahead: late only after the pause
        out.stopped()
        box.arm("send")
        for k in (1, 2, 3):
            send.say("%02x" % k)
            send.wait_line("probe: sent 0", after=k - 1)
        out.p.send_signal(signal.SIGCONT)
        box.paused("send")
        time.sleep(PAUSE_S)
        box.go("send")
        assert s.recv(100) == b"\1"
        s.settimeout(QUIET_S)
        with pytest.raises(TimeoutError):
            s.recv(100)
    assert out.end(signal.SIGTERM) == 0
    c = counts(out)
    assert (c["taken"], c["sent"], c["late"]) == (2, 2, 2)


def test_cl_gw_in_publishes_what_comes_and_counts_one_too_long_for_a_sample(box):
    addr = loopback()
    port = free_port(addr)
    gateway, read = box.gw("in", PI4_SPEC, PI4, "--bind", addr, "--port", port), box.read(PI4_SPEC, PI4)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        feeder = Feeder(lambda data: s.sendto(data, (addr, port)))
        try:
            wait_state(read, live, "values")
            s.sendto(bytes(1401), (addr, port))        # longer than a sample holds
            wait_state(read, lambda st: int(st["accepted"]) >= 5, "and more values")
        finally:
            feeder.end()
    assert gateway.end(signal.SIGTERM) == 0
    c = counts(gateway)
    assert c["oversize"] == 1 and c["published"] >= 5 and c["failed"] == 0
    assert c["received"] == c["published"] + c["flushed"] + c["oversize"]


def test_cl_gw_in_measures_a_gap_from_its_last_turn_not_from_its_last_datagram(box):
    """Turns of up to 75 ms, under the gap bound, and a datagram every 100 ms, over it: they are published. One turn in five
    may be held up past the bound by a loaded host."""
    addr = loopback()
    port = free_port(addr)
    box.hook()
    (box.dir / "slow-poll").touch()
    gateway, read = box.gw("in", PI4_SPEC, PI4, "--bind", addr, "--port", port, hook=True), box.read(PI4_SPEC, PI4)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        feeder = Feeder(lambda data: s.sendto(data, (addr, port)))
        try:
            end = time.monotonic() + WAIT_S
            while len(feeder.sent) < 30:
                assert time.monotonic() < end
                time.sleep(0.02)
            wait_state(read, live, "values")
        finally:
            feeder.end()
    assert gateway.end(signal.SIGTERM) == 0
    c = counts(gateway)
    assert c["received"] >= 25 and c["flushed"] * 5 <= c["received"], c


def test_a_sample_whose_length_is_over_the_bound_is_dropped_as_bad_and_an_empty_one_passes(box):
    """cl_score_send refuses such a length, so the length field is overwritten in the provider's shared memory."""
    send = box.send(PI4_SPEC, PI4, 60000)
    marker = bytes(range(64, 64 + 48))
    send.say(marker.hex())
    send.wait_line("probe: sent 0")
    box.run(sys.executable, "-c", "import glob, sys\n"
            "(path,) = glob.glob('/dev/shm/lola-data-*')\n"
            "with open(path, 'r+b') as f:\n"
            "    at = f.read().index(bytes.fromhex(sys.argv[1]))\n"
            "    f.seek(at - 8)\n"
            "    assert f.read(4) == (48).to_bytes(4, 'little')\n"
            "    f.seek(at - 8)\n"
            "    f.write((1401).to_bytes(4, 'little'))\n", marker.hex())
    read = box.read(PI4_SPEC, PI4)
    wait_state(read, lambda s: s["bad"] == "1", "bad")
    assert read.lines("probe: took ") == []
    send.say("")
    assert took(read.wait_line("probe: took "))[1:] == (cf.DROP_CODES["length"], b"")
    send.say(bytes(1400).hex())
    assert took(read.wait_line("probe: took ", after=1))[2] == bytes(1400)
    send.say(bytes(1401).hex())
    assert send.wait_line("probe: sent", after=3) == "probe: sent -1"


# ============================================================ the gateway's arguments and its end

GOOD_IN = ["in", "--config", str(PI4), "--instance", PI4_SPEC, "--bind", "127.0.0.1"]
GOOD_OUT = ["out", "--config", str(ORIN), "--instance", ORIN_SPEC, "--bind", "127.0.0.1", "--to", "127.0.0.1"]


def _with(argv, option, value):
    i = argv.index(option)
    return argv[:i + 1] + [value] + argv[i + 2:]


REFUSED = {
    "nothing": [],
    "another mode": ["both"] + GOOD_IN[1:],
    "no config": GOOD_IN[:1] + GOOD_IN[3:],
    "no instance": GOOD_IN[:3] + GOOD_IN[5:],
    "no bind": GOOD_IN[:5],
    "out without to": GOOD_OUT[:7],
    "in with to": GOOD_IN + ["--to", "127.9.8.7"],
    "an option twice": GOOD_IN + ["--bind", "127.9.8.7"],
    "an unknown option": GOOD_IN + ["--listen", "127.9.8.7"],
    "an abbreviation": GOOD_OUT[:5] + ["--b", "127.9.8.7"] + GOOD_OUT[7:],
    "a value missing": GOOD_IN + ["--port"],
    "a name": _with(GOOD_IN, "--bind", "localhost"),
    "a public address": _with(GOOD_IN, "--bind", "203.0.113.7"),
    "another public one": _with(GOOD_OUT, "--to", "203.0.113.7"),
    "a public bind of out": _with(GOOD_OUT, "--bind", "203.0.113.7"),
    "out bound to any": _with(GOOD_OUT, "--bind", "0.0.0.0"),
    "out to any": _with(GOOD_OUT, "--to", "0.0.0.0"),
    # range bounds, not identifiers: built from their octets
    "below 172.16": _with(GOOD_IN, "--bind", "172.%d.255.255" % 15),
    "above 172.31": _with(GOOD_IN, "--bind", "172.%d.0.0" % 32),
    "below 192.168": _with(GOOD_IN, "--bind", "192.%d.0.1" % 167),
    "above 192.168": _with(GOOD_IN, "--bind", "192.%d.0.1" % 169),
    "a short form": _with(GOOD_IN, "--bind", "127.1"),
    "a leading zero": _with(GOOD_IN, "--bind", "127.0.0.01"),
    "port 0": GOOD_IN + ["--port", "0"],
    "port 65536": GOOD_IN + ["--port", "65536"],
    "a signed port": GOOD_IN + ["--port", "+7190"],
    "a port with a tail": GOOD_IN + ["--port", "7190x"],
}


@pytest.mark.parametrize("argv", REFUSED.values(), ids=REFUSED)
def test_a_refused_argument_exits_2_and_no_value_is_printed(binaries, argv):
    got = subprocess.run([str(binaries / "cl-gw"), *argv], capture_output=True, text=True, timeout=WAIT_S)
    text = got.stdout + got.stderr
    assert got.returncode == 2, text
    assert re.match(r"cl-gw: .+", text), text
    assert not re.search(r"\d+\.\d+\.\d+", text), text
    assert "localhost" not in text and "7190x" not in text and "65536" not in text


@pytest.mark.parametrize("host", ["10.255.255.255", "172.16.0.0", "172.31.255.255", "192.168.0.1", "127.255.0.1"])
def test_the_hosts_taken_are_feed_py_s(box, host):
    """A host feed.py takes is not a refused argument: the gateway gets as far as its socket, which is this PC's matter."""
    assert fd.host_problem(host) is None
    p = box.gw("out", ORIN_SPEC, ORIN, "--bind", "127.0.0.1", "--to", host, "--port", free_port("127.0.0.1"), ready=False)
    end = time.monotonic() + WAIT_S
    while p.p.poll() is None and not p.lines("cl-gw: ready"):
        assert time.monotonic() < end
        time.sleep(0.005)
    assert p.p.poll() in (None, 1), p.text()
    assert host not in p.text()


def test_what_cannot_start_exits_1_and_names_no_address(box):
    addr = loopback()
    port = free_port(addr)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind((addr, port))
        taken = box.gw("in", PI4_SPEC, PI4, "--bind", addr, "--port", port, ready=False)
        assert taken.p.wait(WAIT_S) == 1
    other = box.gw("in", "sdv/cluster/nowhere", PI4, "--bind", addr, "--port", port, ready=False)
    assert other.p.wait(WAIT_S) == 1
    absent = box.gw("in", PI4_SPEC, "/srv/absent.json", "--bind", addr, "--port", port, ready=False)
    assert absent.p.wait(WAIT_S) == 1
    for p in (taken, other, absent):
        assert p.lines("cl-gw: ready") == [] and addr not in p.text()


NO_START = "cl-gw: --config: S-CORE cannot start on it"
BAD_CONFIGS = {
    "garbage": b"this is no JSON\n",
    "empty": b"",
    "an empty object": b"{}",
    "no instances": b'{"serviceTypes": []}',
    "truncated": PI4.read_bytes()[:200],
    "a directory": None,
}


@pytest.mark.parametrize("mode", ["in", "out"])
@pytest.mark.parametrize("what", BAD_CONFIGS)
def test_a_configuration_s_core_cannot_use_exits_1_with_one_fixed_line(box, what, mode):
    """S-CORE ends the process inside cl_score_init on most of these; the gateway's exit code and line are its own."""
    path, content = box.dir / "unusable.json", BAD_CONFIGS[what]
    if content is None:
        path.mkdir()
    else:
        path.write_bytes(content)
    addr = loopback()
    to = ["--to", addr] if mode == "out" else []
    p = box.gw(mode, PI4_SPEC, "/srv/unusable.json", "--bind", addr, *to, "--port", free_port(addr), ready=False)
    assert p.p.wait(WAIT_S) == 1, p.text()
    assert [ln for ln in p.text().splitlines() if "cl-gw" in ln] == [NO_START], "the rest is S-CORE's own log"


def test_the_library_refuses_a_configuration_that_is_no_regular_file(box):
    (box.dir / "dir.json").mkdir()
    os.mkfifo(box.dir / "fifo.json")
    for name in ("dir.json", "fifo.json", "absent.json"):
        p = box.start("read", "/srv/score-probe", "read", box.bin / "libcl_score.so", "/srv/" + name, PI4_SPEC)
        assert p.p.wait(WAIT_S) == 1, name
        assert "cl_score_init refused the configuration" in p.text(), name


def test_the_library_refuses_a_configuration_it_may_not_read(binaries, probe, tmp_path):
    """Outside the box, whose user may read everything."""
    if os.geteuid() == 0:
        pytest.skip("root reads every file")
    path = tmp_path / "closed.json"
    shutil.copy(PI4, path)
    path.chmod(0)
    got = subprocess.run([str(probe), "read", str(binaries / "libcl_score.so"), str(path), PI4_SPEC], capture_output=True, text=True,
                         stdin=subprocess.DEVNULL, timeout=WAIT_S)
    assert got.returncode == 1 and "cl_score_init refused the configuration" in got.stderr


def test_an_abort_after_the_start_is_not_taken_for_a_refused_configuration(box):
    addr = loopback()
    p = box.gw("in", PI4_SPEC, PI4, "--bind", addr, "--port", free_port(addr))
    assert p.end(signal.SIGABRT) == -signal.SIGABRT
    assert NO_START not in p.text()


def test_in_takes_every_local_address_and_both_modes_end_on_sigterm_with_one_counts_line(box):
    port = free_port("127.0.0.1")
    gateways = [box.gw("in", PI4_SPEC, PI4, "--bind", "0.0.0.0", "--port", port),
                box.gw("out", ORIN_SPEC, ORIN, "--bind", "127.0.0.1", "--to", "127.0.0.1", "--port", port)]
    for p, keys in zip(gateways, (["received", "published", "flushed", "oversize", "failed"],
                                  ["taken", "sent", "refused", "failed", "late", "bad"])):
        assert p.end(signal.SIGTERM) == 0
        assert list(counts(p)) == keys
        assert "127.0.0.1" not in p.text() and "0.0.0.0" not in p.text()


def test_cl_gw_out_counts_a_refused_send_and_goes_on(box):
    addr = loopback()
    port = free_port(addr)
    out = box.gw("out", ORIN_SPEC, ORIN, "--bind", "127.0.0.1", "--to", addr, "--port", port)
    send = box.send(ORIN_SPEC, ORIN)
    feeder = Feeder(lambda data: send.say(data.hex()))
    try:
        time.sleep(QUIET_S)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.bind((addr, port))
            s.settimeout(WAIT_S)
            assert len(s.recv(100)) == cf.FEED_BYTES, "it goes on once there is a receiver"
    finally:
        feeder.end()
    assert out.end(signal.SIGTERM) == 0
    c = counts(out)
    assert c["refused"] >= 1 and c["sent"] >= 1 and c["taken"] == c["sent"] + c["refused"] + c["failed"]


# ============================================================ what is left in /dev/shm

def test_dev_shm_is_empty_when_the_reader_ends_first_and_the_next_offer_cleans_it_when_the_provider_does(box):
    """LoLa keeps the files of a provider that ends while a reader still maps them: they are its partial-restart design, and
    the next offer of the instance, with no reader left, makes them anew and removes them at its end."""
    data = cf.encode(1, 0, v=10.0).hex()

    def shm():
        return box.run("ls", "/dev/shm").split()

    def both():
        send, read = box.send(PI4_SPEC, PI4, 60000), box.read(PI4_SPEC, PI4)
        send.say(data)
        read.wait_line("probe: took ")
        assert len(shm()) >= 2
        return send, read

    send, read = both()
    assert read.end() == 0 and send.end() == 0
    assert shm() == [], "the reader ended first"
    send, read = both()
    assert send.end() == 0
    left = shm()
    assert left and all(n.startswith("lola-") for n in left), "the provider ended first: LoLa keeps its files"
    assert read.end() == 0
    assert shm() == left, "and the reader removes nothing"
    send, read = both()
    assert read.end() == 0 and send.end() == 0
    assert shm() == [], "the next offer cleaned them"


def test_lola_s_control_file_and_directories_are_open_to_every_user_as_the_readme_says(box):
    """Whatever the umask, the tightest here: the configurations name no allowed user. Only the data file follows it."""
    send = box.start("send", "sh", "-c", 'umask 077; exec "$@"', "sh", "/srv/score-probe", "send",
                     box.bin / "libcl_score.so", PI4, PI4_SPEC)
    send.wait_line("probe: ready")
    got = box.run("sh", "-c", "stat -c '%a %n' /dev/shm/lola-* /tmp/mw_com_lola /tmp/mw_com_lola/*").splitlines()
    modes = {re.sub(r"-\d+-\d+$", "", ln.split(" ")[1]): ln.split(" ")[0] for ln in got}
    assert modes == {"/dev/shm/lola-ctl": "666", "/dev/shm/lola-data": "600", "/tmp/mw_com_lola": "777",
                     "/tmp/mw_com_lola/partial_restart": "777", "/tmp/mw_com_lola/service_discovery": "777"}
    text = " ".join((SCORE / "README.md").read_text(encoding="utf-8").split())
    for want in ("`/dev/shm/lola-ctl-*` has mode 0666", "`/tmp/mw_com_lola` and the directories in it 0777",
                 "`/dev/shm/lola-data-*` follows the umask", "`allowedConsumer`", "`allowedProvider`"):
        assert want in text, want
    for path in (PI4, ORIN):
        assert "allowed" not in path.read_text(encoding="ascii"), "the README says that neither names one"


# ============================================================ cl-gw's own code over a stand-in library, with no S-CORE

# A stand-in for libcl_score under cl-gw: it logs each call to $FAKE_LOG. FAKE_SEND=-1 refuses every send; FAKE_SLOW makes
# a send last 30 ms; FAKE_TAKE is a list of lengths handed out in turn (-1: an error), then 0 for ever.
FAKE_C = r"""
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#include "cl_score.h"

static int one;

static void logs(const char *s)
{
	FILE *f = fopen(getenv("FAKE_LOG"), "a");

	if (f) {
		fprintf(f, "%s\n", s);
		fclose(f);
	}
}

int cl_score_init(const char *path)
{
	(void)path;
	logs("init");
	return 0;
}

cl_score_tx *cl_score_tx_open(const char *instance)
{
	(void)instance;
	logs("tx_open");
	return (cl_score_tx *)&one;
}

cl_score_rx *cl_score_rx_open(const char *instance)
{
	(void)instance;
	logs("rx_open");
	return (cl_score_rx *)&one;
}

int cl_score_send(cl_score_tx *tx, const unsigned char *buf, size_t len, uint64_t stamp_ns)
{
	char line[100];

	(void)tx;
	snprintf(line, sizeof line, "send %zu %d %llu", len, len ? buf[0] : -1, (unsigned long long)stamp_ns);
	logs(line);
	if (getenv("FAKE_SLOW"))
		usleep(30000);
	return getenv("FAKE_SEND") ? -1 : 0;
}

void cl_score_tx_close(cl_score_tx *tx)
{
	if (tx)
		logs("tx_close");
}

void cl_score_rx_close(cl_score_rx *rx)
{
	if (rx)
		logs("rx_close");
}

int cl_score_take(cl_score_rx *rx, uint64_t now_ns, unsigned char *buf, size_t size, size_t *len)
{
	static char *next;
	static int began;
	long v;

	(void)rx;
	(void)now_ns;
	if (!began) {
		began = 1;
		next = getenv("FAKE_TAKE");
	}
	if (!next || !*next)
		return 0;
	v = strtol(next, &next, 10);
	if (*next == ',')
		next++;
	if (v < 0)
		return -1;
	if ((size_t)v > size)
		abort();
	memset(buf, 0x5a, (size_t)v);
	*len = (size_t)v;
	return 1;
}

void cl_score_rx_counts(const cl_score_rx *rx, uint64_t *late, uint64_t *bad)
{
	(void)rx;
	*late = 3;
	*bad = 4;
}
"""


@pytest.fixture(scope="module")
def stand_in(tmp_path_factory):
    """cl_gw.cpp as it is, built with g++ against the stand-in: the gateway's own code alone."""
    gcc, gxx = _gcc(), shutil.which("g++")
    if gxx is None:
        _missing(REQUIRE_GCC_ENV, "g++ on Linux")
    d = tmp_path_factory.mktemp("stand-in")
    (d / "fake.c").write_text(FAKE_C, encoding="ascii")
    subprocess.run([gcc, "-std=gnu99", "-Wall", "-Wextra", "-Werror", "-O2", "-I", str(SCORE), "-c", str(d / "fake.c"),
                    "-o", str(d / "fake.o")], check=True)
    subprocess.run([gxx, "-std=c++17", "-Wall", "-Wextra", "-Werror", "-O2", "-I", str(SCORE), str(SCORE / "cl_gw.cpp"),
                    str(d / "fake.o"), "-o", str(d / "gw-fake")], check=True)
    return d / "gw-fake"


@contextlib.contextmanager
def stand_gw(exe, tmp_path, mode, addr, port, *more, **env):
    """The stand-in gateway, started and ready; yields it and its call log. Whatever is left of it is killed."""
    log = tmp_path / "calls.log"
    argv = [str(exe), mode, "--config", "c", "--instance", "i/x", "--bind", addr, "--port", str(port), *more]
    p = subprocess.Popen(argv, env=dict(os.environ, FAKE_LOG=str(log), **env), stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, text=True)
    try:
        assert p.stdout is not None
        assert select.select([p.stdout], [], [], WAIT_S)[0] and p.stdout.readline() == "cl-gw: ready\n"
        yield p, log
    finally:
        if p.poll() is None:
            p.kill()
        p.wait(WAIT_S)
        for f in (p.stdout, p.stderr):
            if f is not None:
                f.close()


def gw_end(p, sig=signal.SIGTERM):
    """End the gateway by the signal: its exit code, what it printed, and what it printed on stderr."""
    p.send_signal(sig)
    out, err = p.communicate(timeout=WAIT_S)
    return p.returncode, out.strip(), err.strip()


def calls(log, start):
    return [ln for ln in (log.read_text().splitlines() if log.exists() else []) if ln.startswith(start)]


def rx_queue(addr, port):
    """The bytes waiting in the receive queue of the UDP socket bound to addr:port; None when there is no such socket."""
    want = "%s:%04X" % (socket.inet_aton(addr)[::-1].hex().upper(), port)
    for ln in Path("/proc/net/udp").read_text().splitlines()[1:]:
        f = ln.split()
        if f[1] == want:
            return int(f[4].split(":")[1], 16)
    return None


def drained(addr, port):
    """Wait until the gateway has received everything that was sent to it."""
    end = time.monotonic() + WAIT_S
    while rx_queue(addr, port) != 0:
        assert time.monotonic() < end, "the queue is not emptied"
        time.sleep(0.002)


def sendto(addr, port, *datagrams):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        for data in datagrams:
            s.sendto(data, (addr, port))


def test_stand_in_in_publishes_lengths_0_and_1400_counts_1401_as_oversize_and_ends_on_sigint(stand_in, tmp_path):
    addr = loopback()
    port = free_port(addr)
    with stand_gw(stand_in, tmp_path, "in", addr, port) as (p, log):
        sendto(addr, port, b"", b"\1" * 1400, b"\2" * 1401, b"\3")
        drained(addr, port)
        assert gw_end(p, signal.SIGINT) == (0, "cl-gw: in received 4 published 3 flushed 0 oversize 1 failed 0", "")
    assert calls(log, "tx_close") == ["tx_close"] and calls(log, "rx_close") == []
    assert [ln.split()[1:3] for ln in calls(log, "send ")] == [["0", "-1"], ["1400", "1"], ["1", "3"]]


def test_stand_in_in_counts_a_publish_the_library_refuses_as_failed_and_not_as_published(stand_in, tmp_path):
    addr = loopback()
    port = free_port(addr)
    with stand_gw(stand_in, tmp_path, "in", addr, port, FAKE_SEND="-1") as (p, _log):
        sendto(addr, port, b"x")
        drained(addr, port)
        assert gw_end(p)[1] == "cl-gw: in received 1 published 0 flushed 0 oversize 0 failed 1"


def test_stand_in_in_stopped_past_the_bound_empties_the_whole_queue_an_empty_datagram_included(stand_in, tmp_path):
    """If the emptying ended at the empty datagram, the datagrams behind it would be published with a fresh stamp."""
    addr = loopback()
    port = free_port(addr)
    with stand_gw(stand_in, tmp_path, "in", addr, port) as (p, log):
        time.sleep(0.2)
        p.send_signal(signal.SIGSTOP)
        end = time.monotonic() + WAIT_S
        while Path("/proc/%d/stat" % p.pid).read_text().rsplit(")", 1)[1].split()[0] != "T":
            assert time.monotonic() < end, "not stopped"
            time.sleep(0.001)
        sendto(addr, port, b"\1", b"", b"\2", b"\3")
        time.sleep(QUIET_S)
        p.send_signal(signal.SIGCONT)
        drained(addr, port)
        assert gw_end(p)[1] == "cl-gw: in received 4 published 0 flushed 4 oversize 0 failed 0"
    assert calls(log, "send ") == []


def test_stand_in_in_measures_a_gap_from_its_last_receive_so_a_long_turn_of_short_steps_is_none(stand_in, tmp_path):
    """Eight datagrams at once, each publish taking 30 ms: the turn is longer than the bound and no step is."""
    addr = loopback()
    port = free_port(addr)
    with stand_gw(stand_in, tmp_path, "in", addr, port, FAKE_SLOW="1") as (p, log):
        time.sleep(0.1)
        sendto(addr, port, *[b"x"] * 8)
        end = time.monotonic() + WAIT_S
        while len(calls(log, "send ")) < 8:
            assert time.monotonic() < end, "not published"
            time.sleep(0.005)
        assert gw_end(p)[1] == "cl-gw: in received 8 published 8 flushed 0 oversize 0 failed 0"


def test_stand_in_out_sends_from_its_bind_address_in_order_and_goes_on_after_an_error(stand_in, tmp_path):
    here, there = loopback(), loopback()
    port = free_port(there)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind((there, port))
        s.settimeout(WAIT_S)
        with stand_gw(stand_in, tmp_path, "out", here, port, "--to", there, FAKE_TAKE="0,5,1400,-1,7") as (p, log):
            got = [s.recvfrom(2000) for _ in range(4)]
            assert gw_end(p) == (0, "cl-gw: out taken 4 sent 4 refused 0 failed 0 late 3 bad 4", "")
    assert calls(log, "rx_close") == ["rx_close"] and calls(log, "tx_close") == []
    assert [len(data) for data, _ in got] == [0, 5, 1400, 7]
    assert {sender[0] for _, sender in got} == {here}, "it is --bind that the datagrams come from"


# ============================================================ libcl_score's interface, from a C driver

# The driver of cl_score.h: its provider is a forked child told what to do over a pipe, so that the reader's clock is the
# driver's own and every time in it is chosen. It prints one line "FAIL <line> <check>" per check that does not hold.
DRIVER_C = r"""
#define _GNU_SOURCE
#include <fcntl.h>
#include <glob.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>

#include "cl_late.h"
#include "cl_score.h"

#define MSX 1000000ull
#define MARK 0x9d

static int bad;
#define CK(c) do { int ok_ = !!(c); bad += !ok_; if (!ok_) printf("FAIL %d %s\n", __LINE__, #c); fflush(stdout); } while (0)

static int cmd[2], ack[2];
struct order {
	int op, len, fill;
	uint64_t stamp;
};

/* What the provider is told: o open, c close, s send len bytes of fill (n: a NULL buffer). Its answer. */
static int ask(int op, int len, int fill, uint64_t stamp)
{
	struct order o = { op, len, fill, stamp };
	int r;

	if (write(cmd[1], &o, sizeof o) != (ssize_t)sizeof o || read(ack[0], &r, sizeof r) != (ssize_t)sizeof r)
		return -99;
	return r;
}

static void provider(const char *conf, const char *spec)
{
	struct order o;
	unsigned char b[2000];
	cl_score_tx *tx = NULL;
	int r;

	cl_score_init(conf);
	while (read(cmd[0], &o, sizeof o) == (ssize_t)sizeof o) {
		if (o.op == 'o') {
			tx = cl_score_tx_open(spec);
			r = tx ? 0 : -1;
		} else if (o.op == 'c') {
			cl_score_tx_close(tx);
			tx = NULL;
			r = 0;
		} else {
			memset(b, o.fill, sizeof b);
			r = cl_score_send(tx, o.op == 'n' ? NULL : b, (size_t)o.len, o.stamp);
		}
		if (write(ack[1], &r, sizeof r) != (ssize_t)sizeof r)
			break;
	}
	_exit(0);
}

/* cl_score_send refuses a length over the bound: the length field of the sample of 48 bytes of MARK is overwritten in the
 * provider's shared memory. 0, or -1 when that sample is not found. */
static int overwrite_len(void)
{
	glob_t g;
	struct stat st;
	unsigned char mark[48], *image, *hit;
	uint32_t was = 48, more = CL_SCORE_BYTES + 1;
	size_t size;
	int fd, ok = -1;

	memset(mark, MARK, sizeof mark);
	if (glob("/dev/shm/lola-data-*", 0, NULL, &g) != 0)
		return -1;
	if (g.gl_pathc == 1 && (fd = open(g.gl_pathv[0], O_RDWR)) >= 0) {
		if (fstat(fd, &st) == 0 && (image = malloc((size_t)st.st_size)) != NULL) {
			size = (size_t)st.st_size;
			hit = pread(fd, image, size, 0) == st.st_size ? memmem(image, size, mark, sizeof mark) : NULL;
			if (hit && hit - image >= 8 && memcmp(hit - 8, &was, 4) == 0) {
				if (pwrite(fd, &more, 4, (off_t)(hit - image) - 8) == 4)
					ok = 0;
			}
			free(image);
		}
		close(fd);
	}
	globfree(&g);
	return ok;
}

int main(int argc, char **argv)
{
	const char *conf = argv[1], *spec = argv[2];
	uint64_t T = 1000000 * MSX, late, badn;
	unsigned char b[1400], canary[64], *big = malloc(65536);
	size_t n = 777;
	cl_score_rx *rx;
	int r, i;

	if (argc != 3 || big == NULL || pipe(cmd) || pipe(ack))
		return 2;
	if (fork() == 0) {
		close(cmd[1]);
		close(ack[0]);
		provider(conf, spec);
	}
	close(cmd[0]);
	close(ack[1]);
	/* nothing opens before the start; the start is once, and a file that is no file is refused */
	CK(cl_score_tx_open(spec) == NULL);
	CK(cl_score_rx_open(spec) == NULL);
	CK(cl_score_init(NULL) == -1);
	CK(cl_score_init("/nonexistent") == -1);
	CK(cl_score_init(conf) == 0);
	CK(cl_score_init(conf) == -1);
	/* an instance the configuration does not name, or none, is refused by both opens */
	CK(cl_score_tx_open(NULL) == NULL);
	CK(cl_score_tx_open("sdv/cluster/none") == NULL);
	CK(cl_score_rx_open("sdv/cluster/none") == NULL);
	CK(cl_score_rx_open("") == NULL);
	CK(cl_score_rx_open("/bad//x/") == NULL);
	CK(cl_score_send(NULL, b, 1, 1) == -1);
	cl_score_tx_close(NULL);
	cl_score_rx_close(NULL);
	cl_score_rx_counts(NULL, NULL, NULL);
	CK((rx = cl_score_rx_open(spec)) != NULL);
	CK(cl_score_take(NULL, T, b, 1400, &n) == -1);
	CK(cl_score_take(rx, T, NULL, 1400, &n) == -1);
	CK(cl_score_take(rx, T, b, 1400, NULL) == -1);
	CK(cl_score_take(rx, T, b, 1400, &n) == 0);		/* no provider: the first look is at T */
	CK(ask('o', 0, 0, 0) == 0);
	CK(ask('s', 10, 1, T + 60 * 1000 * MSX) == 0);
	r = 0;
	for (i = 1; i < 100; i++)
		r |= cl_score_take(rx, T + (uint64_t)i * MSX - 1, b, 1400, &n);
	CK(r == 0);						/* no look within 100 ms of the last one */
	T += 100 * MSX;
	for (i = 0; i < 200 && (r = cl_score_take(rx, T, b, 1400, &n)) == 0; i++) {
		usleep(10000);
		T += 100 * MSX;
	}
	CK(r == 1 && n == 10 && b[0] == 1);
	T += 100000 * MSX;
	/* five sent and none taken: the newest three, oldest first */
	for (i = 1; i <= 5; i++)
		CK(ask('s', i, i, T) == 0);
	for (i = 3; i <= 5; i++) {
		r = cl_score_take(rx, T, b, 1400, &n);
		CK(r == 1 && n == (size_t)i && b[0] == i);
	}
	CK(cl_score_take(rx, T, b, 1400, &n) == 0);
	/* the late bound: at 100 ms it is kept, 1 ns over it is dropped and counted */
	CK(ask('s', 4, 7, T) == 0);
	CK(cl_score_take(rx, T + 100 * MSX, b, 1400, &n) == 1);
	CK(ask('s', 4, 7, T) == 0);
	CK(cl_score_take(rx, T + 100 * MSX + 1, b, 1400, &n) == 0);
	cl_score_rx_counts(rx, &late, &badn);
	CK(late == 1 && badn == 0);
	/* a queue held across calls is judged at each call */
	for (i = 1; i <= 3; i++)
		ask('s', i, i, T);
	CK(cl_score_take(rx, T, b, 1400, &n) == 1 && n == 1);
	CK(cl_score_take(rx, T + 101 * MSX, b, 1400, &n) == 0);
	cl_score_rx_counts(rx, &late, NULL);
	CK(late == 3);
	/* a buffer too small: -1, and nothing written */
	memset(canary, 0xEE, sizeof canary);
	n = 777;
	ask('s', 20, 9, T);
	CK(cl_score_take(rx, T, canary, 10, &n) == -1 && canary[0] == 0xEE && canary[10] == 0xEE && n == 777);
	ask('s', 6, 8, T);
	CK(cl_score_take(rx, T, canary, 10, &n) == 1 && n == 6);
	/* an empty datagram is handed out; a length over the bound is refused, 1400 is not */
	CK(ask('n', 0, 0, T) == 0);
	n = 9;
	CK(cl_score_take(rx, T, b, 1400, &n) == 1 && n == 0);
	CK(ask('n', 1, 0, T) == -1);
	CK(ask('s', 1401, 0, T) == -1);
	CK(ask('s', 1400, 5, T) == 0);
	CK(cl_score_take(rx, T, b, 1400, &n) == 1 && n == 1400 && b[1399] == 5);
	/* 50 sends with nobody taking: never refused */
	for (r = 0, i = 0; i < 50; i++)
		r |= ask('s', 1, i, T);
	CK(r == 0);
	CK(cl_score_take(rx, T, b, 1400, &n) == 1 && b[0] == 47);
	cl_score_take(rx, T, b, 1400, &n);
	cl_score_take(rx, T, b, 1400, &n);
	/* a sample whose length field is over the bound is dropped and counted as bad, with a buffer as big as it says */
	cl_score_rx_counts(rx, NULL, &badn);
	CK(badn == 0);
	CK(ask('s', 48, MARK, T) == 0);
	CK(overwrite_len() == 0);
	n = 9;
	CK(cl_score_take(rx, T, big, 65536, &n) == 0 && n == 9);
	cl_score_rx_counts(rx, NULL, &badn);
	CK(badn == 1);
	/* the provider closes and offers again: the same reader goes on */
	CK(ask('c', 0, 0, 0) == 0);
	usleep(300000);
	cl_score_take(rx, T, b, 1400, &n);
	CK(ask('o', 0, 0, 0) == 0);
	for (i = 0, r = 0; i < 200 && r != 1; i++) {
		ask('s', 2, 77, T);
		usleep(10000);
		T += 100 * MSX;
		ask('s', 2, 77, T);
		r = cl_score_take(rx, T, b, 1400, &n);
	}
	CK(r == 1 && b[0] == 77);
	cl_score_rx_close(rx);
	close(cmd[1]);
	wait(NULL);
	printf("bad %d\n", bad);
	return bad != 0;
}
"""


@pytest.fixture(scope="module")
def driver(tmp_path_factory, binaries):
    d = tmp_path_factory.mktemp("driver")
    (d / "api.c").write_text(DRIVER_C, encoding="ascii")
    subprocess.run([_gcc(), "-std=gnu99", "-Wall", "-Wextra", "-Werror", "-O2", "-I", str(SCORE), "-o", str(d / "api"),
                    str(d / "api.c"), "-L", str(binaries), "-lcl_score", "-Wl,-rpath,%s" % binaries], check=True)
    return d / "api"


def test_the_c_interface_holds_each_promise_of_its_header_in_a_driver_of_its_own(box, driver):
    shutil.copy(driver, box.dir / "api")
    p = box.start("api", "/srv/api", PI4, PI4_SPEC)
    rc = p.p.wait(3 * WAIT_S)
    assert p.lines("FAIL") == [], p.text()
    assert rc == 0 and p.lines("bad ") == ["bad 0"], p.text()


# ============================================================ the workflow and the README

def test_the_workflow_s_mypy_list_names_the_directory():
    text = (REPO / ".github" / "workflows" / "tooling.yml").read_text(encoding="utf-8")
    call = text[text.index("mypy --no-incremental --exclude"):text.index("for f in sdv/connector")]
    assert "sdv/score" in call.split()


def test_the_readme_names_each_file_and_holds_what_the_specification_puts_in_it():
    text = (SCORE / "README.md").read_text(encoding="utf-8")
    for p in sorted(SCORE.iterdir()):
        if p.name not in ("README.md", "__pycache__"):
            assert "| `%s` |" % p.name in text, p.name
    words = " ".join(text.split())
    for want in ("v0.7.0", bs.PIN[:8], "0.2.21", "0.3.0", "Apache-2.0", "SDV_SCORE_REQUIRED=1", "/dev/shm",
                 "Nothing here is certified", "applicationID"):
        assert want in words, want
    assert all(n in words for n in bs.TRAVEL) and all("`%s`" % n in words for n in bs.ACL_TRAVEL)


def test_licences_md_has_a_row_for_each_project_the_binaries_hold():
    lines = (REPO / "sdv" / "licences.md").read_text(encoding="utf-8").splitlines()
    rows = [ln for ln in lines if ln.startswith("| Eclipse S-CORE ")]
    assert len(rows) == 2 and "communication" in rows[0] and bs.PIN in rows[0] and "baselibs" in rows[1] and "0.2.21" in rows[1]
    (acl,) = [ln for ln in lines if ln.startswith("| libacl ")]
    assert "2.3.1-1" in acl and "LGPL-2.1-or-later" in acl and "Linked statically" in acl
    assert "| Eclipse S-CORE " not in (SCORE / "README.md").read_text(encoding="utf-8"), "one place"


def test_the_hosted_build_takes_the_builders_pin_builds_every_time_and_never_for_qnx():
    """score-build.yml, read as text: what it must not do is skip the build or the tests, or bring in QNX."""
    text = (REPO / ".github" / "workflows" / "score-build.yml").read_text(encoding="ascii")
    steps = "\n".join(ln for ln in text.splitlines() if not ln.lstrip().startswith("#"))
    assert bs.PIN not in steps and "ref: ${{ steps.score.outputs.pin }}" in steps, "one place holds the pin"
    assert "build_score.py build --clone" in steps and "SDV_SCORE_REQUIRED: '1'" in steps
    assert "sdvscore" not in steps, "a cached result would pass for a build"
    assert "if: ${{ github.event_name != 'schedule' }}\n        uses: actions/cache@" in steps, "the weekly run starts from nothing"
    assert "--arch" not in steps and "--sdp" not in steps, "x86 Linux only"
    assert "contents: read" in steps and "continue-on-error" not in steps
    assert "upload-artifact" not in steps, "the binaries stay on the runner"


def test_the_hosted_build_starts_on_every_file_its_tests_read():
    """score-build.yml's two lists of paths: the same, with both directories, the tests it runs and what those import."""
    text = (REPO / ".github" / "workflows" / "score-build.yml").read_text(encoding="ascii")
    lists = [re.findall(r"- '(.+)'", block) for block in re.findall(r"    paths:\n((?:      - .*\n)+)", text)]
    assert len(lists) == 2 and lists[0] == lists[1], "push and pull_request"
    tests, todo = set(), set(re.findall(r"tests/(test_\w+)\.py(?!')", text))
    assert Path(__file__).stem in todo
    while todo:
        name = todo.pop()
        tests.add(name)
        source = (HERE / (name + ".py")).read_text(encoding="utf-8")
        todo |= set(re.findall(r"^(?:import|from) (test_\w+)", source, re.M)) - tests
    want = {"sdv/score/**", "sdv/cluster/**", "tests/fixtures/cluster/**", "tests/conftest.py", ".github/workflows/score-build.yml"}
    assert set(lists[0]) == want | {"tests/%s.py" % name for name in tests}


def test_the_files_have_unix_line_ends():
    for p in [*SCORE.iterdir(), Path(__file__)]:
        if p.is_file():
            assert b"\r" not in p.read_bytes(), p.name
