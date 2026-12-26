"""The fuzz targets of sdv/fuzz, replayed once over their seeds with AddressSanitizer and UndefinedBehaviorSanitizer.

- Each target is built with gcc and g++ and the seeds of seeds.py go through it: no sanitizer report, no rule of a target broken.
- The seeds hold the inputs that found a fault: the databroker stamps of senders and bridge.
- stamp_ns by hand: a protobuf Timestamp in nanoseconds, held to 146 years either side of the epoch.
- build.sh and seeds.py name the same targets, and each target has a source file.
- The Python targets of py_fuzz.py play their seeds, which hold the inputs that found a fault: numbers no float holds and texts nested
  deeper than Python's calls go. A short long run, with a fixed first random number, finds a fault that is planted.
- fz_look finds each of three planted faults: an element the open picture lost, in its static layer or a frame, and one that never opens.

In hosted CI (CI set, as GitHub sets it) only HOSTED's two targets are built, for the time a build takes; SDV_FUZZ_ALL=1 builds every one
there too. Anywhere else every target is built.

Does not demonstrate: that a target finds what a long run finds (sdv/fuzz/README.md says how to start one), or anything about a
target that needs gRPC's headers (fz_kuksa). Without sdv/ctlcpp, fz_json holds only the strict reader, and fz_client
and fz_ctl are not built; each says so as a skip.
"""
import importlib.util
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import List

import pytest

REPO = Path(__file__).resolve().parents[1]
FUZZ = REPO / "sdv" / "fuzz"
TARGETS = ("fz_json", "fz_cluster", "fz_draw", "fz_scene", "fz_senders", "fz_ota", "fz_tools", "fz_bridge", "fz_display",
           "fz_http", "fz_apps", "fz_feed", "fz_look", "fz_render", "fz_street", "fz_contract", "fz_drive", "fz_gw", "fz_update",
           "fz_hold", "fz_fault", "fz_accepted", "fz_misc", "fz_client", "fz_ctl")
CTLCORE = ("fz_client", "fz_ctl")                       # made of sdv/ctlcpp alone: build.sh leaves them out where it is absent
OPENSSL = ("fz_ota", "fz_update", "fz_accepted")        # they hold sources that include its headers
PY_TARGETS = ("py_cloud", "py_config", "py_files", "py_release", "py_sink", "py_update", "py_view", "py_wish")
HOSTED = ("fz_senders", "fz_bridge")                    # their seeds hold the inputs that found a fault


def _missing():
    if not sys.platform.startswith("linux"):
        return "needs Linux"
    for tool in ("bash", "gcc", "g++"):
        if shutil.which(tool) is None:
            return "needs " + tool
    return None


needs_gcc = pytest.mark.skipif(_missing() is not None, reason=str(_missing()))


@pytest.fixture(scope="module")
def seeds(tmp_path_factory):
    d = tmp_path_factory.mktemp("seeds")
    subprocess.run([sys.executable, "-B", str(FUZZ / "seeds.py"), str(d)], check=True, stdout=subprocess.DEVNULL, timeout=60)
    return d


def test_the_targets_are_the_same_everywhere(seeds):
    spec = importlib.util.spec_from_file_location("sdv_fuzz_seeds", FUZZ / "seeds.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert set(mod.SEEDS) == set(TARGETS) | {"fz_kuksa"} | set(PY_TARGETS)
    assert set(TARGETS) | {"fz_kuksa"} == {p.stem for p in FUZZ.glob("fz_*.cpp")}
    assert all(any((seeds / t).iterdir()) for t in mod.SEEDS)


@pytest.mark.skipif(shutil.which("bash") is None or not sys.platform.startswith("linux"), reason="needs Linux and bash")
@pytest.mark.parametrize("ctlcpp", [True, False])
def test_a_build_with_no_target_named_makes_every_one_this_tree_can(tmp_path, ctlcpp):
    """build.sh in a copy with and without sdv/ctlcpp, with a compiler that does nothing."""
    (tmp_path / "sdv" / "fuzz").mkdir(parents=True)
    if ctlcpp:
        (tmp_path / "sdv" / "ctlcpp").mkdir()
    shutil.copy(str(FUZZ / "build.sh"), str(tmp_path / "sdv" / "fuzz"))
    p = subprocess.run(["bash", str(tmp_path / "sdv" / "fuzz" / "build.sh"), str(tmp_path / "out")], stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, text=True, timeout=120, env=dict(os.environ, CC="true", CXX="true", FZ_ENGINE="replay"))
    assert p.returncode == 0, p.stderr
    assert tuple(p.stdout.split()) == (TARGETS if ctlcpp else tuple(t for t in TARGETS if t not in CTLCORE))
    assert ("no fz_client" in p.stderr) is not ctlcpp


def _built(env):
    return TARGETS if env.get("SDV_FUZZ_ALL") == "1" or not env.get("CI") else HOSTED


def test_hosted_ci_builds_two_targets_and_one_word_builds_all():
    assert _built({}) == _built({"CI": "true", "SDV_FUZZ_ALL": "1"}) == TARGETS
    assert _built({"CI": "true"}) == HOSTED and len(HOSTED) == 2 and set(HOSTED) < set(TARGETS)


def test_the_bridge_seeds_hold_a_batch_in_each_float_slot(seeds):
    """All four float slots held is what reaches the spread's code: a batch's kind is a multiple of 3, its slot kind // 64."""
    raw = (seeds / "fz_bridge" / "0-0-0").read_bytes()
    at = 2 + int.from_bytes(raw[:2], "little") + 1
    kinds = [raw[at + 22 * i] for i in range(4)]
    assert [k % 3 for k in kinds] == [0] * 4 and [k // 64 for k in kinds] == [0, 1, 2, 3] and not any(k & 16 for k in kinds)


def _openssl():
    return any(Path(d, "openssl", "sha.h").is_file() for d in ("/usr/include", "/usr/local/include"))


@pytest.fixture(scope="module")
def programs(tmp_path_factory):
    d = tmp_path_factory.mktemp("programs")
    names = [t for t in _built(os.environ) if (t not in OPENSSL or _openssl()) and (t not in CTLCORE or (REPO / "sdv" / "ctlcpp").is_dir())]
    b = subprocess.run(["bash", str(FUZZ / "build.sh"), str(d)] + names, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                       timeout=1800)
    assert b.returncode == 0, b.stdout[-3000:]
    return d


@needs_gcc
@pytest.mark.parametrize("target", TARGETS)
def test_no_seed_breaks_a_rule_or_draws_a_sanitizer_report(target, seeds, programs):
    if target not in _built(os.environ):
        pytest.skip("hosted CI builds two targets: SDV_FUZZ_ALL=1 builds every one")
    if target in OPENSSL and not _openssl():
        pytest.skip("needs OpenSSL's headers")
    if target in CTLCORE and not (REPO / "sdv" / "ctlcpp").is_dir():
        pytest.skip("sdv/ctlcpp is not in this tree")
    env = dict(os.environ, ASAN_OPTIONS="", UBSAN_OPTIONS="print_stacktrace=1")
    p = subprocess.run([str(programs / target), str(seeds / target)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                       errors="replace", timeout=900, env=env)
    assert p.returncode == 0, p.stderr[-3000:]
    assert p.stdout == "replayed %d\n" % len(list((seeds / target).iterdir()))
    if target == "fz_json" and not (REPO / "sdv" / "ctlcpp").is_dir():
        pytest.skip("sdv/ctlcpp is not in this tree: the strict reader's seeds passed, ctlcore's reader was not built")


LOST = {                                                # planted: what the open picture loses, and the closed one keeps
    "the gauge's face": ("cl_r2_static.c", "\t\tgauge_face(dc);\n", "\t\tif (lines)\n\t\t\tgauge_face(dc);\n"),
    "the speed": ("cl_r2.c", "\tdraw_speed(", "\tif (!((const cl_r2 *)dc->r)->open)\n\t\tdraw_speed("),
    "nothing at all": ("cl_r2.c", "\tr->open = on && ", "\tr->open = 0 && on && ")}


@needs_gcc
@pytest.mark.parametrize("what", LOST)
def test_fz_look_finds_an_element_the_open_picture_lost(what, seeds, tmp_path):
    if "fz_look" not in _built(os.environ):
        pytest.skip("hosted CI builds two targets: SDV_FUZZ_ALL=1 builds every one")
    name, was, planted = LOST[what]
    for d in ("fuzz", "cluster"):
        shutil.copytree(str(REPO / "sdv" / d), str(tmp_path / "sdv" / d), ignore=shutil.ignore_patterns("__pycache__"))
    c = tmp_path / "sdv" / "cluster" / name
    text = c.read_text(encoding="ascii")
    assert was in text
    text = text.replace(was, planted)
    if what == "the gauge's face":                      # static_parts is told whether the road has its lines
        text = text.replace("static_parts(const r2_dc *dc, int a)", "static_parts(const r2_dc *dc, int a, int lines)")
        text = text.replace("static_parts(dc, a);", "static_parts(dc, a, lines);").replace("static_parts(dim, a);", "static_parts(dim, a, 1);")
    c.write_text(text, encoding="ascii")
    b = subprocess.run(["bash", str(tmp_path / "sdv" / "fuzz" / "build.sh"), str(tmp_path / "out"), "fz_look"], stdout=subprocess.PIPE,
                       stderr=subprocess.STDOUT, text=True, timeout=900)
    assert b.returncode == 0, b.stdout[-3000:]
    p = subprocess.run([str(tmp_path / "out" / "fz_look"), str(seeds / "fz_look")], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       text=True, errors="replace", timeout=900)
    assert p.returncode != 0 and "fz_look.cpp" in p.stderr, p.stderr[-2000:]


def _python(*args):
    return subprocess.run([sys.executable, "-B", str(FUZZ / "py_fuzz.py")] + [str(a) for a in args], stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, text=True, errors="replace", timeout=300)


@pytest.mark.parametrize("target", PY_TARGETS)
def test_no_seed_breaks_a_python_reader(target, seeds):
    p = _python(target, seeds / target)
    assert p.returncode == 0, p.stderr[-3000:]
    assert p.stdout == "replayed %d\n" % len(list((seeds / target).iterdir()))


def test_the_seeds_reach_the_displays_record_and_a_page_that_gives_an_age(seeds, monkeypatch):
    """A seed that every reader refuses at its door tries nothing behind it."""
    monkeypatch.setattr(sys, "path", [str(FUZZ)] + sys.path)
    spec = importlib.util.spec_from_file_location("sdv_fuzz_py_targets", FUZZ / "py_fuzz.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    sources, pages = [], []
    record, page_of = mod.twin_display.record, mod.twin_view.page_of
    monkeypatch.setattr(mod.twin_display, "record", lambda *a: (sources.append(a[1]), record(*a))[1])
    monkeypatch.setattr(mod.twin_view, "page_of", lambda *a: (pages.append(page_of(*a)), pages[-1])[1])
    for target in ("py_cloud", "py_view"):
        for f in sorted((seeds / target).iterdir()):
            mod.TARGETS[target](f.read_bytes())
    assert "replay:twin-snapshot=20231114T2213Z" in sources and any(s.startswith("replay:local-run=") for s in sources)
    assert any("days old when it was read" in p and "For at least one of them the time is not known." in p for p in pages)


def test_a_python_long_run_keeps_the_input_that_breaks_a_rule_and_plays_it_again(tmp_path):
    # the fault: a planted reader that takes a scenario's name with a space, through the same runner
    script = tmp_path / "planted.py"
    script.write_text("""import sys
sys.path.insert(0, sys.argv.pop(1))
import py_fuzz
def planted(data):
    py_fuzz.check(b" " not in data, "a space")
py_fuzz.TARGETS["planted"] = planted
sys.exit(py_fuzz.main())
""", encoding="utf-8")
    seed, corpus = tmp_path / "seed", tmp_path / "corpus"
    seed.write_bytes(b"town10-1")
    run = [sys.executable, "-B", str(script), str(FUZZ), "planted"]
    p = subprocess.run(run + ["--seconds", "5", "--seed", "1", "--corpus", str(corpus), str(seed)], stdout=subprocess.PIPE, text=True, timeout=120)
    assert p.returncode == 1 and p.stdout.endswith("faults 1\n")
    (kept,) = corpus.glob("crash-*")
    assert b" " in kept.read_bytes()
    again = subprocess.run(run + [str(kept)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=120)
    assert again.returncode != 0 and "a space" in again.stderr


@needs_gcc
def test_stamp_ns_by_hand(tmp_path):
    src = tmp_path / "stamp.cpp"
    src.write_text("""#include <cstdio>
#include "sdvcpp/kuksa.hpp"
int main() {
    long long s; int n;
    while (std::scanf("%lld %d", &s, &n) == 2) std::printf("%lld\\n", static_cast<long long>(sdv::kuksa::stamp_ns(s, n)));
}
""", encoding="utf-8")
    subprocess.run(["g++", "-std=c++17", "-Wall", "-Wextra", "-Werror", "-fsanitize=undefined", "-fno-sanitize-recover=all",
                    "-I", str(REPO / "sdv" / "cpp" / "lib" / "include"), str(src), "-o", str(tmp_path / "stamp")], check=True, timeout=120)
    most = 4611686018427387903                              # 2**62 - 1
    cases = [(0, 0, 0), (1, 5, 1000000005), (-1, 999999999, -1), (1700000000, 123, 1700000000000000123),
             (4611686018, 427387903, most), (4611686018, 427387904, most), (9223372036, 854775808, most),
             (2**63 - 1, 999999999, most), (-4611686019, 572612097, -most), (-(2**63), 0, -most)]
    p = subprocess.run([str(tmp_path / "stamp")], input="".join("%d %d\n" % c[:2] for c in cases), stdout=subprocess.PIPE,
                       text=True, check=True, timeout=20)
    assert [int(x) for x in p.stdout.split()] == [c[2] for c in cases]


def _double_reads(text: str) -> List[str]:
    """The expressions of a target that read the input twice where the order is the compiler's choice: two arguments of one
    call, or two sides of an operator. Braces, ?:, && and || have an order; so has a read whose length is a read."""
    text = re.sub(r'//.*|"(?:\\.|[^"\\])*"|' + r"'(?:\\.|[^'\\])+'", " ", text)
    text = re.sub(r"\bin\.(?:num<[\w: ]+>|rest)\(\)|\b(?!if|for|while|switch|return)\w+\((?:\w+, )?in\)", "READ", text).replace("::", "")
    text = re.sub(r"\b(?:if|for|while|switch) \(((?:[^()]|\([^()]*\))*)\)", r";\1;", text)
    while True:
        text, n = re.subn(r"\bin\.part\([^()]*\)|\b(?:near|around|value_of|line|bytes)\(in,[^()]*\)", "READ", text)
        text, m = re.subn(r"\((READ(?: [%&>] \w+)*)\)|static_cast<[^<>]*>\(([^(),]*)\)", lambda x: x.group(1) or x.group(2) or "", text)
        if n + m == 0:
            break
    open_: List[str] = []
    kept = []
    for c in text:                                       # a comma has an order outside a call's parentheses
        if c in "([{":
            open_.append(c)
        elif c in ")]}" and open_:
            open_.pop()
        kept.append(";" if c == "," and open_[-1:] != ["("] else c)
    text = re.sub(r"&&|\|\||[?:{}]", ";", "".join(kept))
    return [e.strip() for e in text.split(";") if e.count("READ") > 1]


def test_no_target_reads_the_input_twice_in_one_expression() -> None:
    """g++ and clang take the arguments of a call in different orders: an input kept by the one is another input to the other."""
    assert _double_reads("f(in.num<std::uint8_t>() & 1, x, stamp(in));") and _double_reads("a = wide(in.num<int>()) * (in.num<int>() & 1 ? 2 : 1);")
    assert not _double_reads("a = in.part(in.num<int>() % 4); b = in.num<int>() ? in.num<int>() : 1; T c = {in.num<int>(), in.num<int>()};")
    found = {p.name: reads for p in sorted(FUZZ.glob("fz_*.[ch]pp")) for reads in [_double_reads(p.read_text(encoding="utf-8"))] if reads}
    assert not found, found
