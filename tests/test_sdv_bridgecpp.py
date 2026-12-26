"""The C++ claim bridge, sdv-claim-bridge (sdv/cpp/bridge), held to the Python bridge it ports.

sdv/bridge/vss_claim_bridge.py with bridge_sources.py stays the reference (unchanged here); the C++ binary
is the bridge in broker mode as the stack drives it: the core (held values, the pausable intake and tick, the 1-deep queue
with seq at packing, the accounting identity, the connection with its backoff, peek and reply timeout, the scenario lock,
reason 21, the demo-ODD window, the start refusals, the script runner), the broker adapter (one Subscribe on the five slot
paths, the datapoint timestamp as the age source, the slots' datatypes and the served Wheelbase checked at start), the
Monitor write-back and `check`. can and replay modes are refused with exit 2. What is tested, and how (tiers 1-3;
tier 4, the live PC run, is a Docker run of its own):

- Everywhere (hosted CI too): the runtime image's Dockerfile (FROM the stack's pinned python base by digest, nothing else
  named, the binary and the contract copied in, uid 10001, SDV_SCENARIO_LOCK_MUST_EXIST=1, /run/lock root's, ENTRYPOINT
  the binary); the package's targets.json and targets.cmake (sdvcpp's package targets: sdv/cpp/build_image.py builds the
  three); the sources digest (build_image.py's rule, every file of the package); the contract converter (contract_json.py)
  against vssframe's loader; images.json's bridgecpp entry, its place, and the binaries' pins in cppbuild.binaries; the
  image build's docker argument vectors.
- In WSL, against the amd64 binaries of this tree's bridge sources (~/.cache/sdvcpp/amd64/<target>/<sources_sha256>/,
  SDVCPP_CACHE moves the root; sdv/cpp/build_image.py build --arch amd64 --extract puts them there): each binary's --sources,
  NEEDED and the highest GLIBC_ version, the link maps; tier 1, bridgecpp_vectors against the Python on shared cases
  (packing, raw values, ages, rule 26's arithmetic, the accounting step function and the reply checks, bind's refusals,
  the script parser, the broker's notifications, the start checks, the write-back's items, the scenario lock's refusals,
  Python's repr); tier 2, bridgecpp_drive against a Python driver of the Python Bridge on one event script per broker-mode
  P case (source updates, monitor replies, closes, refusals, a lock held elsewhere, pauses, injections, the stop's drain):
  bridge.jsonl event for event (t_mono masked), replies.jsonl and summary.json byte for byte, the write-back's items equal;
  tier 3, both bridges as processes against one fake databroker (Python grpc and kuksa-client 0.6.0: SDVCPP_GRPC_PYTHON, or
  WSL's ~/sdv-cache/probe-venv) and one fake monitor: the Subscribe and GetValue requests, the first write-back record's
  PublishValue requests byte for byte, every write-back call's field, and the Wheelbase and datatype refusals equal; the
  failure paths equal (a fatal run's exit 1, a run record that cannot be written, a databroker that never answers, one
  killed mid-run, a publish held past its deadline, two bridges on one scenario lock); and the command line's refusals
  equal.

WHEN IT RUNS. A test that needs the binaries, a POSIX host or the gRPC Python skips with the reason; with SDVCPP_REQUIRED=1
every such skip is a failure instead. A tree whose bridge sources digest names no cache entry skips, so a stale binary is
never tested as the current code. Hosted CI builds no C++ and skips those tests.

Nothing here is a result: every value is a design value, a documentation value (RFC 5737 addresses, made-up digests) or a
hand case. Nothing here builds or pulls an image or reaches past loopback.

What this does NOT show: that the C++ bridge behaves as the Python one beyond these cases (tier 2 drives the two cores
through the same calls on one schedule; the C++ claim loop's own wait, threads and signals are exercised only by tier 3's
real runs, whose timing is not compared); anything on arm64 or the Orin; the image's run (tier 4, or on the board);
any timing.
"""
import datetime
import errno
import fcntl
import hashlib
import importlib.util
import json
import os
import queue
import re
import resource
import shutil
import signal
import socket
import struct
import subprocess
import sys
import threading
import time
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_sdv_bundle as tb  # noqa: E402 -- its kit fixture and helpers: the bundle's synthetic world
from test_sdv_bundle import kit  # noqa: E402,F401 -- the fixture, by name

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
CPP = REPO / "sdv" / "cpp"
PKG = CPP / "bridge"
BRIDGE_DIR = REPO / "sdv" / "bridge"
FRAME_DIR = REPO / "sdv" / "frame"
GEN = Path(os.environ.get("SDV_GEN") or REPO / "sdv-out" / "gen")
IMAGES_FILE = REPO / "sdv" / "stack" / "images.json"
REQUIRED = os.environ.get("SDVCPP_REQUIRED") == "1"
CACHE_ROOT = Path(os.environ.get("SDVCPP_CACHE", "~/.cache/sdvcpp")).expanduser()
ARCH = "amd64"
BINARY = "sdv-claim-bridge"
TARGETS = (BINARY, "bridgecpp_vectors", "bridgecpp_drive")
GRPC_PY_ENV = "SDVCPP_GRPC_PYTHON"
PROBE_VENV_PY = Path.home() / "sdv-cache" / "probe-venv" / "bin" / "python"
ADDR = "192.0.2.4"                                         # a documentation address (RFC 5737): never reached
REFUSE_CAN = "the C++ bridge runs broker mode only (CPP.O5 (a)): bridge mode %r is the Python bridge's (--bridge-impl py)"
MS = 1_000_000
TICK = 100 * MS


def skip_or_fail(why):
    """Every skip in this module goes through here: under SDVCPP_REQUIRED=1 it is a failure."""
    if REQUIRED:
        pytest.fail("SDVCPP_REQUIRED=1, so this does not skip: " + why)
    pytest.skip(why)


def _load(name, path):
    if name in sys.modules:
        return sys.modules[name]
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


def _reference():
    saved = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    for d in (FRAME_DIR, BRIDGE_DIR):
        if str(d) not in sys.path:
            sys.path.insert(0, str(d))
    try:
        import bridge_sources as bs
        import vss_claim_bridge as vb
    finally:
        sys.dont_write_bytecode = saved
    return vb, bs


vb, bs = _reference()
vf = vb.vf
rules = vb.rules


@pytest.fixture(scope="module")
def bb():
    p = PKG / "build_bridge.py"
    if not p.is_file():
        pytest.fail("no sdv/cpp/bridge/build_bridge.py: the C++ bridge is not here")
    return _load("_sdv_cpp_build_bridge", p)


@pytest.fixture(scope="module")
def cj():
    p = PKG / "contract_json.py"
    if not p.is_file():
        pytest.fail("no sdv/cpp/bridge/contract_json.py")
    return _load("_sdv_cpp_bridge_contract_json", p)


def images():
    return json.loads(IMAGES_FILE.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def cpp(bb):
    """The amd64 binaries of this tree's bridge sources: {name: path} for each target, its -test variant and the maps."""
    if not sys.platform.startswith("linux"):
        skip_or_fail("the C++ binaries run in WSL Ubuntu-24.04 only")
    digest = bb.sources_sha256()
    out = {}
    for t in TARGETS:
        d = CACHE_ROOT / ARCH / t / digest
        for name in (t, t + "-test", t + ".map", t + "-test.map"):
            if not (d / name).is_file():
                skip_or_fail("no %s in %s: build it with `python3 sdv/cpp/build_image.py build --arch amd64 --image ID "
                             "--targets %s --extract`" % (name, d, ",".join(TARGETS)))
            out[name] = d / name
    return out


@pytest.fixture(scope="module")
def gen(tmp_path_factory, cj):
    """The generation's contract and its JSON form side by side, as the image bakes them."""
    if not (GEN / "vss_contract.py").is_file():
        skip_or_fail("no generated contract at %s" % GEN)
    d = tmp_path_factory.mktemp("gen")
    shutil.copyfile(GEN / "vss_contract.py", d / "vss_contract.py")
    cj.convert(d / "vss_contract.py", d / "vss_contract.json")
    return d


@pytest.fixture(scope="module")
def C(gen):
    return vf.load_contract(gen)


def run_vectors(cpp, cases, timeout=120):
    """One JSON line per case into bridgecpp_vectors, one JSON line per case back."""
    text = "".join(json.dumps(c, separators=(",", ":")) + "\n" for c in cases)
    r = subprocess.run([str(cpp["bridgecpp_vectors"])], input=text, capture_output=True, text=True, timeout=timeout)
    assert r.returncode == 0, r.stderr[-2000:]
    out = [json.loads(ln) for ln in r.stdout.splitlines()]
    assert len(out) == len(cases), (len(out), len(cases), r.stderr[-500:])
    return out


def nominal(C):
    return int(C.LIVE_DEFAULT_PROFILE["sigsim"])


def vehicle(C, pid):
    row = {int(r["id"]): r for r in C.PROFILES}[pid]
    return {"name": row["source_vehicle"], "wheelbase_mm": row["l_mm"]}


def header(C, pid=None, **kw):
    pid = pid or nominal(C)
    h = {"bridge_mode": "broker", "profile_id": pid, "profile_source": "scenario", "source_vehicle": vehicle(C, pid),
         "age_max_ms": C.AGE_MAX_MS}
    h.update(kw)
    return h


def demo_pid(C):
    return [int(r["id"]) for r in C.PROFILES if "run_window_max_ms" in r][0]


# ======================================================================== everywhere: the files

def test_the_dockerfile_is_the_runtime_image_from_the_pinned_python_base_by_digest():
    text = (PKG / "Dockerfile").read_text(encoding="utf-8")
    base = images()["base"]["python"]
    froms = [ln for ln in text.splitlines() if ln.startswith("FROM ")]
    assert froms == ["FROM docker.io/library/python:3.12-slim@%s" % base["index_digest"]], froms
    assert "USER 10001:10001" in text
    assert re.search(r"^ENV SDV_SCENARIO_LOCK_MUST_EXIST=1$", text, re.M)
    assert "chmod 0755 /run/lock" in text
    assert 'ENTRYPOINT ["/app/bin/sdv-claim-bridge"]' in text
    assert "COPY sdv-claim-bridge /app/bin/sdv-claim-bridge" in text
    assert "COPY gen/ /app/sdv-out/gen/" in text
    for label in ("sdv.kind4.catalog_digest", "sdv.kind4.contract_sha256", "sdv.kind4.dbc_sha256", "sdv.cpp.sources_sha256",
                  "sdv.cpp.binary_sha256"):
        assert label in text
    assert 'org.opencontainers.image.title="sdv-claim-bridge"' in text
    assert "pip" not in text and "apt" not in text                   # nothing installed: the binary needs glibc only


def test_the_bridge_is_a_package_of_sdvcpps_build_by_its_targets_json_and_fragment(bb):
    """sdvcpp's package targets (sdv/cpp/README.md, Package targets): targets.json names the three targets, targets.cmake
    defines each by sdvcpp_target and holds nothing else, and sdv/cpp/build_image.py builds them with the base's flags and
    static link line. Nothing of the bridge's own configures the base project, and build_bridge.py builds no binary: it
    makes the runtime image only."""
    assert json.loads((PKG / "targets.json").read_text(encoding="utf-8")) == {"targets": list(TARGETS)}
    assert bb.bi._package_targets(PKG) == list(TARGETS)          # the fragment's calls, its sources and #include lines checked
    found = bb.bi.discover_targets()
    assert {t: found.get(t) for t in TARGETS} == {t: "bridge" for t in TARGETS}
    base = (CPP / "CMakeLists.txt").read_text(encoding="utf-8")
    for t in TARGETS:
        assert t not in base
    assert sorted(p.name for p in PKG.iterdir() if p.suffix == ".cmake") == ["targets.cmake"]
    assert not hasattr(bb, "BUILD_SH") and not hasattr(bb, "build")
    with pytest.raises(SystemExit) as e:
        bb.main(["build", "--arch", "amd64", "--image", "sha256:" + "0" * 64])
    assert e.value.code == 2


def test_cppbuild_binaries_pins_the_bridges_three_targets_and_each_image_pin_carries_the_same_binary(bb):
    """cppbuild.binaries holds every target of the tree, so the bridge's three under their own keys, each of this
    tree's sources; the deployed binary's sha256 of each arch is the one the bridgecpp member of the arch carries (its
    image's sdv.cpp.binary_sha256 label): the binary and its image are pinned to the same bytes."""
    im = images()
    pins = im["cppbuild"]["binaries"]
    for arch in ("amd64", "arm64"):
        for t in TARGETS:
            assert sorted(pins[arch][t]) == ["sha256", "sources_sha256"], (arch, t)
            assert pins[arch][t]["sources_sha256"] == bb.bi.sources_sha256(t) == bb.sources_sha256(), (arch, t)
        member = im["bridgecpp"][arch]
        assert (member["sources_sha256"], member["binary_sha256"]) == (pins[arch][BINARY]["sources_sha256"], pins[arch][BINARY]["sha256"])


def test_the_bridgecpp_entry_stands_between_rosvss_and_cppbuild():
    """images.json's order is held by the other entries' tests (cppbuild just before ctlcpp, ctlcpp just before carlaif, the
    last four fixed): the one place left for bridgecpp is just after rosvss, just before cppbuild."""
    keys = list(images())
    assert keys.index("bridgecpp") == keys.index("rosvss") + 1 == keys.index("cppbuild") - 1, keys


def test_the_bridges_python_helpers_are_a_package_so_mypy_names_them_apart():
    """CI's mypy takes sdv/cpp as a directory once it holds a .py beside build_image.py, and another
    directory may hold a contract_json.py too. bridge/__init__.py makes the bridge's two helpers bridge.contract_json and
    bridge.build_bridge to mypy (no other module named bridge is in the call), so neither is a duplicate module."""
    assert (PKG / "__init__.py").is_file()
    for root in ("sdv", "tests", "scripts"):
        assert not [p for p in (REPO / root).rglob("bridge.py")], root
    assert not [p for p in (REPO / "sdv").rglob("bridge") if p.is_dir() and p != PKG and (p / "__init__.py").exists()]


def test_the_bridge_sources_digest_is_build_images_rule_over_every_file_of_the_package(bb):
    """One digest for the three targets: sha256sum's lines over CMakeLists.txt, lib/, the protos and every regular file of
    sdv/cpp/bridge (the Dockerfile and the two Python helpers too), as build_image.py computes it."""
    files = bb.bi.project_sources(BINARY)
    rels = list(files)
    assert rels == sorted(rels)
    assert "sdv/cpp/CMakeLists.txt" in rels and any(r.startswith("sdv/cpp/lib/") for r in rels)
    assert any(r.startswith("sdv/cpp/proto/") for r in rels)
    own = {r for r in rels if r.startswith("sdv/cpp/bridge/")}
    assert own == {"sdv/cpp/bridge/" + p.relative_to(PKG).as_posix() for p in PKG.rglob("*") if p.is_file()}
    assert {"sdv/cpp/bridge/" + n for n in ("targets.json", "targets.cmake", "Dockerfile", "build_bridge.py", "contract_json.py")} <= own
    lines = "".join("%s  %s\n" % (hashlib.sha256(p.read_bytes()).hexdigest(), r) for r, p in files.items())
    assert bb.sources_sha256() == hashlib.sha256(lines.encode()).hexdigest()
    assert [bb.bi.sources_sha256(t) for t in TARGETS] == [bb.sources_sha256()] * 3


def test_the_contract_json_is_the_loaders_module(cj, gen, C):
    doc = json.loads((gen / "vss_contract.json").read_text(encoding="ascii"))
    assert doc["format"] == "bridgecpp-contract" and doc["version"] == 1
    assert doc["source_sha256"] == hashlib.sha256((gen / "vss_contract.py").read_bytes()).hexdigest()
    m = doc["module"]
    assert m["CATALOG_DIGEST"] == C.CATALOG_DIGEST and m["SLOT_PATHS"] == list(C.SLOT_PATHS)
    assert m["ATTRIBUTION_SPREAD_MS"] == {str(k): v for k, v in sorted(C.ATTRIBUTION_SPREAD_MS.items())}
    assert [r["id"] for r in m["PROFILES"]] == [r["id"] for r in C.PROFILES]
    assert set(m) == set(cj.NAMES)


def test_the_contract_converter_refuses_a_bad_contract_and_an_existing_output(cj, tmp_path):
    bad = tmp_path / "vss_contract.py"
    bad.write_text((GEN / "vss_contract.py").read_text(encoding="utf-8").replace("CATALOG_DIGEST = 0x", "CATALOG_DIGEST = 0x1"),
                   encoding="utf-8")
    with pytest.raises(cj.ConvertError, match="CATALOG_DIGEST is not FNV-1 32"):
        cj.convert(bad, tmp_path / "out.json")
    assert not (tmp_path / "out.json").exists()
    (tmp_path / "x.json").write_text("{}", encoding="ascii")
    with pytest.raises(cj.ConvertError, match="exists"):
        cj.convert(GEN / "vss_contract.py", tmp_path / "x.json")


def test_the_contract_converter_refuses_an_int_outside_int64(cj):
    """The C++ bridge reads int64: the bounds pass, one past either is refused by its name."""
    lo, hi = -(1 << 63), (1 << 63) - 1
    assert cj.module_dict(types.SimpleNamespace(AGE_MAX_MS=lo, SLOT_UIDS=(hi,))) == {"SLOT_UIDS": [hi], "AGE_MAX_MS": lo}
    for x in (lo - 1, hi + 1):
        with pytest.raises(cj.ConvertError, match=r"^SLOT_UIDS\[0\]: the int -?\d+ is outside int64"):
            cj.module_dict(types.SimpleNamespace(SLOT_UIDS=(x,)))


def test_images_json_pins_the_cpp_bridge_by_id_with_the_bridges_labels():
    im = images()
    e = im["bridgecpp"]
    assert e["labels"] == im["bridge"]["labels"]
    for arch in ("amd64", "arm64"):
        if arch not in e:
            continue
        assert sorted(e[arch]) == ["binary_sha256", "config_digest", "id", "sources_sha256", "tag"], e[arch]
        assert re.fullmatch(r"sha256:[0-9a-f]{64}", e[arch]["id"]) and re.fullmatch(r"sha256:[0-9a-f]{64}", e[arch]["config_digest"])
        assert re.fullmatch(r"[0-9a-f]{64}", e[arch]["binary_sha256"]) and re.fullmatch(r"[0-9a-f]{64}", e[arch]["sources_sha256"])
        assert e[arch]["tag"] == "sdv-local/sdv-claim-bridge:0.1.0" + ("-arm64" if arch == "arm64" else "")
    assert "amd64" in e and "arm64" in e                    # both arches pinned
    for member in im["cppbuild"]["binaries"].values():      # every target of the tree: the bridge's three among them
        assert set(TARGETS) <= set(member)


def test_the_cpp_bridges_binary_pin_is_this_trees_sources(bb):
    """Each runtime image's pin carries the sources digest and the sha256 of the binary in it (the image's sdv.cpp labels,
    build_bridge.py pin): a source change moves the digest, so the binary and both images are rebuilt and re-pinned
    together. arm64's binary_sha256 is the deployed binary's (the deploy set's manifest; the stack checks it when loaded)."""
    for arch in ("amd64", "arm64"):
        member = images()["bridgecpp"][arch]
        assert member["sources_sha256"] == bb.sources_sha256(), arch


def _saved_image(bb):
    """What `docker save` of a good amd64 runtime image holds: the platform, the entrypoint and user, images.json's bridge
    labels (the generation), and the sdv.cpp labels of this tree's sources and a made-up binary digest."""
    labels = dict(images()["bridge"]["labels"], **{"sdv.cpp.sources_sha256": bb.sources_sha256(), "sdv.cpp.binary_sha256": "2" * 64})
    return {"os": "linux", "architecture": "amd64", "config": {"Entrypoint": ["/app/bin/sdv-claim-bridge"], "User": "10001:10001",
                                                               "Labels": labels}}


def _with_label(key, value):
    return lambda s: s["config"]["Labels"].__setitem__(key, value)


@pytest.mark.parametrize("name, edit", [
    ("os", lambda s: s.update(os="windows")),
    ("architecture", lambda s: s.update(architecture="arm64")),
    ("user", lambda s: s["config"].update(User="0:0")),
    ("entrypoint", lambda s: s["config"].update(Entrypoint=["/bin/sh"])),
    ("kind4-label", _with_label("sdv.kind4.dbc_sha256", "3" * 64)),
    ("sources-label", _with_label("sdv.cpp.sources_sha256", "2" * 64)),
    ("binary-label", _with_label("sdv.cpp.binary_sha256", "x")),
])
def test_build_bridge_pin_records_a_good_image_and_refuses_each_wrong_one(bb, monkeypatch, name, edit):
    """`build_bridge.py pin` writes the images.json member the stack and the bundle trust: the image's platform, its
    entrypoint and user, the kind 4 labels of images.json's bridge entry and the sdv.cpp labels of this tree's sources
    (and a sha256-shaped binary) are all held, each by itself (docker's saved config stubbed; nothing runs)."""
    iid, cfg = "sha256:" + "a" * 64, "sha256:" + "c" * 64
    saved = _saved_image(bb)
    monkeypatch.setattr(bb.bi, "saved_config", lambda ref: (cfg, saved))
    rec = bb.pin("amd64", iid)
    assert rec == {"amd64": {"id": iid, "config_digest": cfg, "tag": bb.TAGS["amd64"], "sources_sha256": bb.sources_sha256(),
                             "binary_sha256": "2" * 64}, "labels": images()["bridge"]["labels"]}
    edit(saved)
    with pytest.raises(bb.BuildError):
        bb.pin("amd64", iid)


def test_an_image_staged_inside_the_repo_is_refused_before_anything_is_copied(bb, monkeypatch, tmp_path):
    monkeypatch.setattr(bb, "CACHE", tmp_path / "cache")
    monkeypatch.setattr(bb, "STAGE_CACHE", tmp_path / "tree" / "cache")          # tmp_path / "tree" stands for the repo
    monkeypatch.setattr(bb.bi, "REPO", tmp_path / "tree")
    monkeypatch.setattr(bb.bi, "present", lambda ref, arch, what, want_id=None: ref)
    monkeypatch.setattr(bb.bi, "docker", lambda *a, **k: pytest.fail("docker was called"))
    monkeypatch.setattr(bb, "sources_sha256", lambda: "c" * 64)
    monkeypatch.setattr(bb, "kind4_labels", lambda gen: {})
    binary = tmp_path / "cache" / "amd64" / bb.BINARY / ("c" * 64) / bb.BINARY
    binary.parent.mkdir(parents=True)
    binary.write_bytes(b"x")
    with pytest.raises(bb.BuildError, match="is inside the repo"):
        bb.image("amd64", GEN)
    assert list((tmp_path / "tree" / "cache" / "bridgecpp-image").iterdir()) == []


def test_the_cached_amd64_binary_is_the_one_the_amd64_image_pin_carries(cpp):
    assert hashlib.sha256(cpp[BINARY].read_bytes()).hexdigest() == images()["bridgecpp"]["amd64"]["binary_sha256"]


@pytest.fixture
def bundle_kit(kit):  # noqa: F811 -- the imported fixture, by name
    """tests/test_sdv_bundle.py's synthetic world (its kit: the fake docker, the pins, images.json), with its module."""
    return tb, kit


def _cpp_pin_in_the_daemon(tb, k):
    """The C++ bridge's arm64 image in the kit's fake daemon (made-up digests) and its pin, not yet in images.json."""
    own = {"sdv.cpp.sources_sha256": "1" * 64, "sdv.cpp.binary_sha256": "2" * 64}
    img = tb.make_image(k.root / "blobs", [b"a shared base layer", b"the C++ bridge's own layer"], dict(k.labels, **own))
    tag = "sdv-local/sdv-claim-bridge:0.1.0-arm64"
    pin = {"id": img["id"], "config_digest": img["config_digest"], "tag": tag, "sources_sha256": "1" * 64, "binary_sha256": "2" * 64}
    st = k.get_state()
    st["images"][pin["id"]] = dict(img["info"], RepoTags=[tag])
    st["refs"][tag] = pin["id"]
    k.put_state(st)
    return pin


def test_the_cpp_bridges_member_is_checked_at_build_at_verify_and_by_the_loaded_check(bundle_kit, capsys, monkeypatch):
    tb, kit = bundle_kit  # noqa: F811 -- the fixture's value
    pin = _cpp_pin_in_the_daemon(tb, kit)
    kit.edit_json(kit.images_file, lambda d: d.update(bridgecpp={"arm64": pin, "labels": kit.labels}))
    real = tb.bundle.check_images_tar
    monkeypatch.setattr(tb.bundle, "check_images_tar", lambda path, pins, f=None: (
        ({}, ["index.json lists 2 images"]) if list(pins) == ["bridgecpp"] else real(path, pins, f)))
    assert tb.bundle.main(kit.build_args(kit.root / "out-tar")) == 1          # a saved tar that is not exactly the pin
    assert "the saved C++ bridge tar: index.json lists 2 images" in capsys.readouterr().err and not (kit.root / "out-tar").exists()
    monkeypatch.setattr(tb.bundle, "check_images_tar", real)
    out = kit.root / "out"
    assert tb.bundle.main(kit.build_args(out)) == 0, capsys.readouterr().err
    tb.one_record(capsys)
    rc = tb.bundle.main(["verify", "--in", str(out), "--loaded", "--bridgecpp"])
    assert rc == 0 and tb.one_record(capsys)["loaded_images"]["bridgecpp"] == {"id": pin["id"], "platform": "linux/arm64"}
    st = kit.get_state()
    arch = st["images"][pin["id"]]["Architecture"]
    st["images"][pin["id"]]["Architecture"] = "amd64"
    kit.put_state(st)
    rc = tb.bundle.main(["verify", "--in", str(out), "--loaded", "--bridgecpp"])
    assert rc == 1 and [x for x in tb.one_record(capsys)["problems"] if x.startswith("bridgecpp: ") and "linux/amd64, not linux/arm64" in x]
    st["images"][pin["id"]]["Architecture"] = arch
    st["images"][pin["id"]]["Config"] = {"Labels": dict(kit.labels, **{"sdv.cpp.binary_sha256": "3" * 64})}
    kit.put_state(st)
    rc = tb.bundle.main(["verify", "--in", str(out), "--loaded", "--bridgecpp"])
    assert rc == 1 and [x for x in tb.one_record(capsys)["problems"] if x.startswith("bridgecpp: ") and "labels differ from the pin's" in x]
    del st["images"][pin["id"]]
    kit.put_state(st)
    rc = tb.bundle.main(["verify", "--in", str(out), "--loaded", "--bridgecpp"])
    assert rc == 1 and [x for x in tb.one_record(capsys)["problems"] if x.startswith("bridgecpp: ") and "is not in the image store" in x]
    assert tb.bundle.main(["verify", "--in", str(out)]) == 0          # the files alone are still the bundle's
    tb.one_record(capsys)


def test_loaded_alone_never_looks_for_the_cpp_bridge_as_the_setup_harness_loads_only_the_images_tar(bundle_kit, capsys):
    """The setup harnesses (run-vss-setup.sh's and run-gate-setup.sh's load step) load sdv-arm64-images.tar alone and then
    run `verify --loaded`: a bundle carrying the C++ bridge's member passes there on a daemon holding exactly that tar's
    pins, the C++ bridge's image absent. The member's file is checked all the same; --bridgecpp asks for its pin in the
    daemon too (the Orin's day) and refuses it absent, and refuses outright when images.json pins no C++ bridge."""
    tb, kit = bundle_kit  # noqa: F811 -- the fixture's value
    pin = _cpp_pin_in_the_daemon(tb, kit)
    kit.edit_json(kit.images_file, lambda d: d.update(bridgecpp={"arm64": pin, "labels": kit.labels}))
    out = kit.root / "out"
    assert tb.bundle.main(kit.build_args(out)) == 0, capsys.readouterr().err
    tb.one_record(capsys)
    assert "sdv-bridgecpp-arm64.tar" in os.listdir(out)
    st = kit.get_state()          # the daemon after `docker load -i sdv-arm64-images.tar` alone: the C++ bridge's image is not in it
    del st["images"][pin["id"]]
    st["refs"].pop(pin["tag"], None)
    kit.put_state(st)
    pins = tb.bundle.arm64_pins(json.loads(kit.images_file.read_text(encoding="utf-8")))          # what the images tar holds
    assert {p["id"] for p in pins.values()} <= set(st["images"]) and pin["id"] not in st["images"]
    assert tb.bundle.main(["verify", "--in", str(out), "--loaded"]) == 0
    rec = tb.one_record(capsys)
    assert rec["ok"] is True and set(rec["loaded_images"]) == set(pins)
    assert rec["bridgecpp_image"] and "bridgecpp" not in rec["loaded_images"]          # the member's tar checked, its pin not looked for
    assert tb.bundle.main(["verify", "--in", str(out), "--loaded", "--bridgecpp"]) == 1
    rec = tb.one_record(capsys)
    assert rec["loaded_images"]["bridgecpp"] is None
    assert [x for x in rec["problems"] if x.startswith("bridgecpp: ") and "is not in the image store" in x]
    kit.edit_json(kit.images_file, lambda d: d.pop("bridgecpp"))
    assert tb.bundle.main(["verify", "--in", str(out), "--bridgecpp"]) == 1
    assert "images.json has no bridgecpp entry with an arm64 pin" in tb.one_record(capsys)["problems"]


@pytest.mark.parametrize("change", [{"id": "latest"}, {"config_digest": "sha256:short"}, {"sources_sha256": "x"}, {"binary_sha256": "x"}])
def test_a_cpp_pin_that_is_not_sha256_shaped_is_refused_before_the_daemon_is_asked(bundle_kit, capsys, change):
    tb, kit = bundle_kit  # noqa: F811 -- the fixture's value
    pin = dict(_cpp_pin_in_the_daemon(tb, kit), **change)
    kit.edit_json(kit.images_file, lambda d: d.update(bridgecpp={"arm64": pin, "labels": kit.labels}))
    before = len(kit.calls())
    assert tb.bundle.main(kit.build_args(kit.root / "out")) == 1
    assert "the C++ bridge's arm64 pin is not {id, config_digest} as sha256:<64 hex>" in capsys.readouterr().err
    assert not (kit.root / "out").exists() and not [c for c in kit.calls()[before:] if c[:1] == ["save"]]


def test_the_bundle_carries_the_cpp_bridges_arm64_image_as_a_member_when_its_pin_exists(bundle_kit, capsys):
    tb, kit = bundle_kit  # noqa: F811 -- the fixture's value
    pin = _cpp_pin_in_the_daemon(tb, kit)
    out = kit.root / "out"
    assert tb.bundle.main(kit.build_args(out)) == 0          # no bridgecpp entry: the bundle as before
    tb.one_record(capsys)
    assert "sdv-bridgecpp-arm64.tar" not in os.listdir(out)
    kit.edit_json(kit.images_file, lambda d: d.update(bridgecpp={"arm64": pin, "labels": kit.labels}))
    out = kit.root / "out2"
    assert tb.bundle.main(kit.build_args(out)) == 0, capsys.readouterr().err
    tb.one_record(capsys)
    doc = json.loads((out / "bundle.json").read_text(encoding="utf-8"))
    m = doc["members"][-1]
    assert (m["name"], m["role"]) == ("sdv-bridgecpp-arm64.tar", "bridgecpp")
    assert m["labels"] == dict(kit.labels, **{"sdv.cpp.sources_sha256": "1" * 64, "sdv.cpp.binary_sha256": "2" * 64})          # the binary too
    assert {x["role"] for x in doc["members"]} <= set(tb.bundle.ROLES)          # bundle.py's list of roles names this one too
    assert m["images"] == {"bridgecpp": {k: pin[k] for k in ("id", "config_digest", "tag")}} and doc["bridgecpp_report"]
    assert tb.bundle.main(["verify", "--in", str(out)]) == 0
    assert tb.one_record(capsys)["ok"] is True
    # the image must carry the binary the pin names: another binary_sha256 in images.json refuses the build
    kit.edit_json(kit.images_file, lambda d: d["bridgecpp"]["arm64"].update(binary_sha256="3" * 64))
    assert tb.bundle.main(kit.build_args(kit.root / "out-bin")) == 1
    assert "bridgecpp: labels differ from the pin's" in capsys.readouterr().err and not (kit.root / "out-bin").exists()
    kit.edit_json(kit.images_file, lambda d: d["bridgecpp"]["arm64"].pop("binary_sha256"))          # a pin with no binary named
    assert tb.bundle.main(kit.build_args(kit.root / "out-nobin")) == 1
    assert "with its binary's sources_sha256 and binary_sha256 as 64 hex" in capsys.readouterr().err
    kit.edit_json(kit.images_file, lambda d: d["bridgecpp"]["arm64"].update(binary_sha256="2" * 64))

    def drop(d):
        d["members"] = [x for x in d["members"] if x["name"] != "sdv-bridgecpp-arm64.tar"]
    kit.edit_json(out / "bundle.json", drop)
    (out / "sdv-bridgecpp-arm64.tar").unlink()
    assert tb.bundle.main(["verify", "--in", str(out)]) == 1
    assert "sdv-bridgecpp-arm64.tar: not in bundle.json" in tb.one_record(capsys)["problems"]
    st = kit.get_state()
    st["images"][pin["id"]]["Config"] = {"Labels": {}}
    kit.put_state(st)
    assert tb.bundle.main(kit.build_args(kit.root / "out3")) == 1
    assert "bridgecpp: labels differ from the pin's" in capsys.readouterr().err
    assert not (kit.root / "out3").exists()


def test_a_bundle_with_both_later_members_names_each_by_its_own_role(bundle_kit, capsys):
    tb, kit = bundle_kit  # noqa: F811 -- the fixture's value
    pin = _cpp_pin_in_the_daemon(tb, kit)
    kit.edit_json(kit.images_file, lambda d: d.update(bridgecpp={"arm64": pin, "labels": kit.labels}))
    out = kit.root / "out"
    assert tb.bundle.main(kit.build_args(out, "--connector")) == 0, capsys.readouterr().err
    tb.one_record(capsys)
    last = json.loads((out / "bundle.json").read_text(encoding="utf-8"))["members"][-2:]
    assert [(m["name"], m["role"]) for m in last] == [(tb.CONNECTOR_TAR, "connector"), ("sdv-bridgecpp-arm64.tar", "bridgecpp")]
    assert tb.bundle.main(["verify", "--in", str(out), "--connector", "--bridgecpp"]) == 0


def test_verify_refuses_a_cpp_bridge_tar_that_is_not_the_pins_save_whatever_bundle_json_says(bundle_kit, capsys):
    """The images tar's bytes under the C++ bridge's member name, its bytes and sha256 in bundle.json rewritten to match: only
    verify's own check of the tar's content can refuse it."""
    tb, kit = bundle_kit  # noqa: F811 -- the fixture's value
    pin = _cpp_pin_in_the_daemon(tb, kit)
    kit.edit_json(kit.images_file, lambda d: d.update(bridgecpp={"arm64": pin, "labels": kit.labels}))
    out = kit.root / "out"
    assert tb.bundle.main(kit.build_args(out)) == 0, capsys.readouterr().err
    tb.one_record(capsys)
    other = (out / tb.bundle.IMAGES_TAR).read_bytes()
    (out / "sdv-bridgecpp-arm64.tar").write_bytes(other)

    def restate(d):
        [m] = [x for x in d["members"] if x["name"] == "sdv-bridgecpp-arm64.tar"]
        m.update(bytes=len(other), sha256=hashlib.sha256(other).hexdigest())
    kit.edit_json(out / "bundle.json", restate)
    rc = tb.bundle.main(["verify", "--in", str(out)])
    problems = tb.one_record(capsys)["problems"]
    assert rc == 1 and [x for x in problems if x.startswith("sdv-bridgecpp-arm64.tar: index.json lists ") and pin["id"] in x], problems
    assert all(x.startswith(("sdv-bridgecpp-arm64.tar: ", "bridgecpp: ")) for x in problems), problems          # nothing else caught it


def test_the_bridge_readme_names_the_binary_deployed_and_the_python_the_reference():
    text = (BRIDGE_DIR / "README.md").read_text(encoding="utf-8")
    assert "sdv-claim-bridge" in text and "reference" in text and "not retired" in text and "sdv-bridgecpp-arm64.tar" in text


# ======================================================================== the build tool on a stand-in docker

@pytest.fixture
def stand_in_docker(tmp_path, monkeypatch):
    if os.name != "posix":
        skip_or_fail("the stand-in docker is a POSIX shell script")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "docker.log"
    (bin_dir / "docker").write_text('#!/bin/sh\nprintf "%%s\\n" "$*" >> %s\nexit 7\n' % log, encoding="ascii")
    os.chmod(bin_dir / "docker", 0o755)
    monkeypatch.setenv("PATH", "%s:%s" % (bin_dir, os.environ.get("PATH", "")))
    return log


def test_the_image_build_is_quiet_unattested_offline_and_tags_only_its_own(bb, stand_in_docker, monkeypatch, tmp_path):
    ctx = tmp_path / "ctx"
    ctx.mkdir()
    argv = bb.image_build_args({"catalog_digest": "0x00000000", "contract_sha256": "a" * 64, "dbc_sha256": "b" * 64},
                               "c" * 64, "d" * 64, ctx, "amd64")
    assert argv[:6] == ["build", "-q", "--provenance=false", "--sbom=false", "--pull=false", "--network=none"]
    assert argv[argv.index("-t") + 1] == "sdv-local/sdv-claim-bridge:0.1.0"
    arm = bb.image_build_args({"catalog_digest": "0x00000000", "contract_sha256": "a" * 64, "dbc_sha256": "b" * 64},
                              "c" * 64, "d" * 64, ctx, "arm64")
    assert arm[:5] == ["buildx", "build", "-q", "--platform", "linux/arm64"] and "--load" in arm
    assert arm[arm.index("-t") + 1] == "sdv-local/sdv-claim-bridge:0.1.0-arm64"


@pytest.mark.parametrize("arch", ["amd64", "arm64"])
def test_the_image_build_is_refused_naming_the_build_command_when_the_cached_binary_is_absent(bb, monkeypatch, tmp_path, arch):
    monkeypatch.setattr(bb, "CACHE", tmp_path / "cache")
    monkeypatch.setattr(bb.bi, "present", lambda ref, arch, what, want_id=None: ref)
    with pytest.raises(bb.BuildError, match="sdv/cpp/build_image.py build --arch %s" % arch) as ei:
        bb.image(arch, GEN)
    assert "sdv-claim-bridge,bridgecpp_vectors,bridgecpp_drive" in str(ei.value)


def test_the_image_build_stages_an_executable_binary_and_the_contract_with_its_json(bb, monkeypatch, tmp_path):
    """The context docker is given: the Dockerfile, the binary with mode 0755 and gen/ with the contract, its JSON and the
    manifest; and nothing of it left after the build."""
    if os.name != "posix":
        skip_or_fail("a file mode")
    if not (GEN / "vss_contract.py").is_file():
        pytest.skip("no sdv-out/gen")
    monkeypatch.setattr(bb, "CACHE", tmp_path / "cache")
    monkeypatch.setattr(bb, "STAGE_CACHE", tmp_path / "stage")
    monkeypatch.setattr(bb.bi, "present", lambda ref, arch, what, want_id=None: "sha256:" + "a" * 64)
    d = tmp_path / "cache" / "amd64" / BINARY / bb.sources_sha256()
    d.mkdir(parents=True)
    (d / BINARY).write_bytes(b"made-up")
    (d / BINARY).chmod(0o600)
    seen = []

    def docker(*args, **_kw):
        ctx = Path(args[-1])
        seen.append((sorted(p.relative_to(ctx).as_posix() for p in ctx.rglob("*") if p.is_file()),
                     (ctx / BINARY).stat().st_mode & 0o777, json.loads((ctx / "gen" / "vss_contract.json").read_text())["format"]))
    monkeypatch.setattr(bb.bi, "docker", docker)
    assert bb.image("amd64", GEN)["binary_sha256"] == hashlib.sha256(b"made-up").hexdigest()
    assert seen == [(["Dockerfile", "gen/manifest.json", "gen/vss_contract.json", "gen/vss_contract.py", BINARY], 0o755,
                     "bridgecpp-contract")]
    assert list((tmp_path / "stage" / "bridgecpp-image").iterdir()) == []


# ======================================================================== the binaries

def test_each_binary_prints_this_trees_bridge_sources_digest(cpp, bb):
    for t in TARGETS:
        for v in (t, t + "-test"):
            r = subprocess.run([str(cpp[v]), "--sources"], capture_output=True, text=True, timeout=30)
            assert (r.returncode, r.stdout) == (0, bb.sources_sha256() + "\n"), (v, r.stderr)


def test_each_binary_needs_glibc_only_and_no_version_above_2_39(cpp, bb):
    for t in TARGETS:
        r = subprocess.run(["readelf", "-d", "-V", "--wide", str(cpp[t])], capture_output=True, text=True, timeout=60)
        rec = bb.bi.check_elf(r.stdout, ARCH)
        assert "libc.so.6" in rec["needed"]


def test_each_targets_link_maps_differ_only_in_the_clock_object(cpp, bb):
    for t in TARGETS:
        bb.bi.check_link_maps(cpp[t + ".map"].read_text(errors="replace"), cpp[t + "-test.map"].read_text(errors="replace"))


# ======================================================================== tier 1: vectors

def py_repr_cases():
    return [None, True, False, 0, -7, 2 ** 40, 1.5, -0.0, 1e16, 1e-5, 0.1, "x", "it's", 'say "hi"', "both ' and \"", "tab\there",
            "nl\n", "back\\slash", "\x01\x7f", [], [1, "a", None], {}, {"a": 1, "b": [True]}, {"k": {"z": 1.25}}]


def test_t1_python_repr(cpp):
    cases = [{"op": "repr", "value": v} for v in py_repr_cases()]
    for c, got in zip(cases, run_vectors(cpp, cases)):
        assert got == {"repr": repr(c["value"])}, c


def _pack_py(c):
    try:
        return {"hex": vf.pack_bits(c["seq"], c["tstamp"], c["profile"], c["digest"], c["bits"], c["gear"], c["age"]).hex()}
    except vf.FrameError as err:
        return {"error": str(err)}


PACK_CASES = [
    dict(seq=1, tstamp=0, profile=1, digest=0x4D68EA68, bits=[0x40A00000, None, 0x80000000, 0x7FC00001], gear=-1, age=0),
    dict(seq=(1 << 63) - 1, tstamp=(1 << 63) - 1, profile=255, digest=0xFFFFFFFF, bits=[None] * 4, gear=None, age=0),
    dict(seq=7, tstamp=123456789, profile=0, digest=1, bits=[1, 2, 3, 4], gear=127, age=0xFFFF),
    dict(seq=7, tstamp=1, profile=2, digest=1, bits=[None] * 4, gear=None, age=3),
    dict(seq=0, tstamp=1, profile=2, digest=1, bits=[None] * 4, gear=None, age=0),
]


def test_t1_packing_is_vssframes_byte_for_byte(cpp):
    cases = [dict(c, op="pack") for c in PACK_CASES]
    for c, got in zip(cases, run_vectors(cpp, cases)):
        assert got == _pack_py(c), c


AGE_CASES = [(10 ** 12, [10 ** 12]), (10 ** 12, [10 ** 12 - 999_999]), (10 ** 12, [10 ** 12 - 250 * MS, 10 ** 12]),
             (10 ** 12, [10 ** 12 + 1]), (10 ** 12, [0]), (5, []), (10 ** 12, [10 ** 12 - 65535 * MS - 1])]


def test_t1_the_age_field_truncates_saturates_and_flags_a_negative_difference(cpp):
    cases = [{"op": "age", "now": n, "samples": s} for n, s in AGE_CASES]
    for (n, s), got in zip(AGE_CASES, run_vectors(cpp, cases)):
        age, neg = vf.age_field(n, s)
        assert got == {"age": age, "negative": neg}


RAW_CASES = [(0, 5.0), (0, 5), (0, -0.0), (0, 3.4028235e38), (0, 3.5e38), (0, 1e300), (0, True), (0, "5"), (0, None),
             (4, 1), (4, -128), (4, 128), (4, 1.0), (4, False), (3, 2 ** 63 - 1), (1, 0.1), (2, -1e-46)]


def _raw_py(slot, value):
    try:
        return {"raw": vb.raw_of(slot, value)}
    except vf.FrameError as err:
        return {"error": str(err)}


def test_t1_raw_values_are_the_bridges_wire_forms_and_refusals(cpp):
    cases = [{"op": "raw_of", "slot": s, "value": v} for s, v in RAW_CASES]
    for (s, v), got in zip(RAW_CASES, run_vectors(cpp, cases)):
        assert got == _raw_py(s, v), (s, v)


def test_t1_rule_26s_arithmetic_is_the_reference_judges_bit_for_bit(cpp, gen, C):
    t = rules.Tables.from_contract(C)
    xs = [0.0, 1e-9, 0.25, 0.5, 0.75, 0.9948376736367679, 1.0]
    cases = [{"op": "tan", "x": x} for x in xs]
    trip = [(av, ad, l_mm) for av in (0.0, 1.0, 4.999, 9.5, 20.0) for ad in (0.0, 0.1, 13.7, 40.0, 57.0) for l_mm in (2700, 2819, 6000)]
    cases += [{"op": "kin", "gen": str(gen), "av": av, "ad": ad, "l_mm": l} for av, ad, l in trip]
    got = run_vectors(cpp, cases)
    for x, g in zip(xs, got[:len(xs)]):
        assert g == {"repr": repr(rules.vss_tan(x))}
    for (av, ad, l), g in zip(trip, got[len(xs):]):
        kin, ay = rules.kinematics(av, ad, l, t)
        assert g == {"kin": repr(kin), "ay": repr(ay)}, (av, ad, l)


def _raw_snap(slots):
    """[[value, t_ns] | None] x 5 as the snapshot of raw values."""
    return [None if s is None else [vb.raw_of(i, s[0]), s[1]] for i, s in enumerate(slots)]


def _core_py(C, case):
    """The ClaimCore step function on the reference: every instant passed in (vss_claim_bridge.py, ClaimCore)."""
    cfg = vb.Config.from_header(case["header"], case.get("host", "127.0.0.1"), case["port"])
    tables, problems = vb.bind(cfg, C)
    assert not problems, problems
    log = vb.EventLog()
    core = vb.ClaimCore(cfg, C, tables, log)
    out, sent = [], None
    for st in case["steps"]:
        k = st["do"]
        try:
            if k == "tick":
                snap = tuple(None if s is None else (s[0], s[1]) for s in st["snap"])
                p = core.tick(snap, st["src"], st["mono"])
                out.append(None if p is None else {"seq": p.seq, "hex": p.frame.hex(), "profile": p.profile, "inject": p.inject,
                                                   "demo": p.demo, "age_ms": p.age_ms, "age_slot": p.age_slot,
                                                   "spread_ns": p.spread_ns,
                                                   "a_y_kin": None if p.a_y_kin is None else repr(p.a_y_kin)})
            elif k == "send":
                sent = core.take()
                if sent is not None:
                    sent.sent_mono = st["mono"]
                out.append(None if sent is None else sent.seq)
            elif k == "reply":
                b = bytearray(sent.frame)
                for i, v in st.get("patch", {}).items():
                    b[int(i)] = v
                b[vf.FRAME_HEADER_BYTES + vf.P_VERDICT], b[vf.FRAME_HEADER_BYTES + vf.P_REASON] = st["verdict"], st["reason"]
                data = bytes(b)[:st.get("len", 64)]
                ok, rec = core.reply(sent, data)
                out.append([ok, rec])
                sent = None
            elif k == "lost":
                core.lost(sent, st["why"])
                sent = None
                out.append(None)
            elif k == "drop":
                q = core.take()
                if q is not None:
                    core.drop(q, st["why"])
                out.append(None)
            elif k == "inject":
                core.set_injection(st["mode"], st["frames"])
                out.append(None)
        except vb.BridgeError as err:
            out.append({"error": str(err)})
    core.log_demo_window()
    return {"steps": out, "counters": core.n, "by_reason": {str(k): v for k, v in sorted(core.by_reason.items())},
            "rejected_by_origin": dict(sorted(core.rejected_by_origin.items())), "partition": core.seq_partition(),
            "seqs": [core.replied_seqs, core.dropped_seqs, core.lost_seqs], "demo": core.demo,
            "log": [{k: v for k, v in r.items() if k != "t_mono"} for r in log.records]}


def _ts(t, **slots):
    names = ("v", "a_x", "delta", "psi_dot", "gear")
    return [None if n not in slots else ([slots[n], t] if not isinstance(slots[n], tuple) else list(slots[n])) for n in names]


def core_cases(C):
    nom, demo = nominal(C), demo_pid(C)
    t0 = 10 ** 15
    honest = dict(v=5.0, a_x=0.0, delta=0.0, psi_dot=0.0, gear=1)
    yaw = dict(v=5.0, a_x=0.0, delta=10.0, psi_dot=0.0, gear=1)
    steps_basic = [
        {"do": "tick", "snap": [None] * 5, "src": t0, "mono": 1},
        {"do": "tick", "snap": _raw_snap(_ts(t0, **honest)), "src": t0 + 3 * MS + 7, "mono": 2},
        {"do": "send", "mono": 3}, {"do": "reply", "verdict": 0, "reason": 0},
        {"do": "tick", "snap": _raw_snap(_ts(t0, **honest)), "src": t0 + 300 * MS, "mono": 4},
        {"do": "tick", "snap": _raw_snap(_ts(t0, **honest)), "src": t0 - 5, "mono": 5},
        {"do": "send", "mono": 6}, {"do": "reply", "verdict": 1, "reason": 22},
        {"do": "tick", "snap": _raw_snap(_ts(t0, **honest)), "src": t0, "mono": 7},
        {"do": "send", "mono": 8}, {"do": "lost", "why": "peer closed"},
        {"do": "tick", "snap": _raw_snap(_ts(t0, **honest)), "src": t0, "mono": 9}, {"do": "drop", "why": "stop"},
    ]
    steps_spread = [
        {"do": "tick", "snap": _raw_snap(_ts(t0, v=(5.0, t0), a_x=(0.0, t0), delta=(10.0, t0 - 30 * MS), psi_dot=(0.0, t0 - 30 * MS - 1),
                                              gear=(1, t0))), "src": t0, "mono": 1},
        {"do": "send", "mono": 2}, {"do": "reply", "verdict": 1, "reason": 26},
        {"do": "tick", "snap": _raw_snap(_ts(t0, **yaw)), "src": t0, "mono": 3},
        {"do": "send", "mono": 4}, {"do": "reply", "verdict": 1, "reason": 26},
        {"do": "tick", "snap": _raw_snap(_ts(t0, v=30.0, a_x=0.0, delta=1.0, psi_dot=0.0)), "src": t0, "mono": 5},
        {"do": "tick", "snap": _raw_snap(_ts(t0, v=5.0, delta=50.0, psi_dot=0.0)), "src": t0, "mono": 6},
        {"do": "tick", "snap": _raw_snap(_ts(t0, v=float("nan"), delta=1.0, psi_dot=0.0)), "src": t0, "mono": 7},
    ]
    steps_inject = [
        {"do": "inject", "mode": "nan", "frames": 1},
        {"do": "tick", "snap": _raw_snap(_ts(t0, **honest)), "src": t0, "mono": 1},
        {"do": "inject", "mode": "reserved", "frames": 1},
        {"do": "tick", "snap": _raw_snap(_ts(t0, **honest)), "src": t0, "mono": 2},
        {"do": "inject", "mode": "digest", "frames": 2},
        {"do": "tick", "snap": _raw_snap(_ts(t0, **honest)), "src": t0, "mono": 3},
        {"do": "send", "mono": 3}, {"do": "reply", "verdict": 1, "reason": 21},
        {"do": "tick", "snap": _raw_snap(_ts(t0, **honest)), "src": t0, "mono": 4},
        {"do": "send", "mono": 4}, {"do": "reply", "verdict": 1, "reason": 21},
        {"do": "inject", "mode": "profile0", "frames": 1},
        {"do": "tick", "snap": _raw_snap(_ts(t0, **honest)), "src": t0, "mono": 5},
        {"do": "send", "mono": 5}, {"do": "reply", "verdict": 1, "reason": 21},
        {"do": "tick", "snap": _raw_snap(_ts(t0, **honest)), "src": t0, "mono": 6},
        {"do": "send", "mono": 6}, {"do": "reply", "verdict": 0, "reason": 0, "patch": {"30": 9}},
        {"do": "tick", "snap": _raw_snap(_ts(t0, **honest)), "src": t0, "mono": 7},
        {"do": "send", "mono": 7}, {"do": "reply", "verdict": 0, "reason": 5},
        {"do": "tick", "snap": _raw_snap(_ts(t0, **honest)), "src": t0, "mono": 8},
        {"do": "send", "mono": 8}, {"do": "reply", "verdict": 0, "reason": 0, "len": 63},
        {"do": "tick", "snap": _raw_snap(_ts(t0, **honest)), "src": t0, "mono": 9},
        {"do": "send", "mono": 9}, {"do": "reply", "verdict": 2, "reason": 0},
    ]
    top = [str(vf.FRAME_HEADER_BYTES + at + 7) for at in (vf.P_T_IN, vf.P_T_OUT)]
    steps_stamps = []                                    # a reply's stamps are u64: the top bit of each, then of both
    for k, patch in enumerate(({top[0]: 0x80}, {top[1]: 0xFF}, {top[0]: 0x80, top[1]: 0x80})):
        steps_stamps += [{"do": "tick", "snap": _raw_snap(_ts(t0, **honest)), "src": t0, "mono": k + 1}, {"do": "send", "mono": k + 1},
                         {"do": "reply", "verdict": 0, "reason": 0, "patch": patch}]
    w = {"profile_id": demo, "start_s": 0.2, "duration_s": 0.3}
    steps_demo = []
    for i in range(8):
        steps_demo += [{"do": "tick", "snap": _raw_snap(_ts(t0, **honest)), "src": t0, "mono": 10 ** 9 + i * TICK},
                       {"do": "send", "mono": 10 ** 9 + i * TICK},
                       {"do": "reply", "verdict": 1 if 2 <= i <= 4 else 0, "reason": 23 if 2 <= i <= 4 else 0}]
    return [
        {"header": header(C), "port": 7160, "steps": steps_basic},
        {"header": header(C), "port": 7160, "steps": steps_spread},
        {"header": header(C, 3), "port": 7160, "steps": steps_spread},
        {"header": header(C), "port": 7160, "steps": steps_inject},
        {"header": header(C), "port": 7161, "steps": steps_basic},
        {"header": header(C), "port": 7161, "steps": steps_stamps},
        {"header": header(C, nom, demo_odd_window=w), "port": 7160, "steps": steps_demo},
    ]


def test_t1_the_accounting_step_function_and_the_reply_checks_are_the_references(cpp, gen, C):
    cases = core_cases(C)
    got = run_vectors(cpp, [dict(c, op="core", gen=str(gen)) for c in cases])
    for c, g in zip(cases, got):
        assert g == json.loads(json.dumps(_core_py(C, c))), c["steps"][:2]


def bind_cases(C):
    nom, demo = nominal(C), demo_pid(C)
    sv = vehicle(C, nom)
    rows = {int(r["id"]): r for r in C.PROFILES}
    limit = rows[demo]["run_window_max_ms"]
    return [
        header(C),
        header(C, bridge_mode="bus"),
        header(C, profile_source="guess"),
        header(C, profile_id=0),
        header(C, profile_id=99),
        header(C, profile_id=True),
        header(C, profile_id="1"),
        header(C, profile_id=300),
        header(C, source_vehicle={"name": "x"}),
        header(C, source_vehicle="car"),
        header(C, source_vehicle=dict(sv, wheelbase_mm=sv["wheelbase_mm"] + 1)),
        header(C, source_vehicle=dict(sv, wheelbase_mm=999)),
        header(C, source_vehicle=dict(sv, wheelbase_mm=1000)),
        header(C, source_vehicle=dict(sv, wheelbase_mm=6000)),
        header(C, source_vehicle=dict(sv, wheelbase_mm=6001)),
        header(C, age_max_ms=C.AGE_MAX_MS + 1),
        header(C, age_max_ms=float(C.AGE_MAX_MS)),
        header(C, age_max_ms="250"),
        header(C, demo_odd_window={"profile_id": demo}),
        header(C, demo_odd_window=[1, 2]),
        header(C, demo_odd_window={"profile_id": demo, "start_s": -1, "duration_s": 0}),
        header(C, demo_odd_window={"profile_id": demo, "start_s": 0, "duration_s": limit / 1000 + 0.001}),
        header(C, demo_odd_window={"profile_id": demo, "start_s": 1e300, "duration_s": 1}),
        header(C, demo_odd_window={"profile_id": demo, "start_s": 9223372037, "duration_s": 1}),
        header(C, demo_odd_window={"profile_id": demo, "start_s": 2**63 / 1e9, "duration_s": 1}),
        header(C, demo_odd_window={"profile_id": demo, "start_s": 9223372036.85477, "duration_s": 1}),
        header(C, demo_odd_window={"profile_id": demo, "start_s": 0, "duration_s": limit // 1000}),
        header(C, demo_odd_window={"profile_id": nom, "start_s": 0, "duration_s": 1}),
        header(C, demo_odd_window={"profile_id": demo, "start_s": "0", "duration_s": True}),
    ]


def test_t1_binds_refusals_are_the_references_word_for_word(cpp, gen, C):
    hs = bind_cases(C)
    ports = [7160] * len(hs) + [0, 65536, 7161]
    hs = hs + [header(C)] * 3
    cases = [{"op": "bind", "gen": str(gen), "header": h, "port": p} for h, p in zip(hs, ports)]
    for c, g in zip(cases, run_vectors(cpp, cases)):
        cfg = vb.Config.from_header(c["header"], "127.0.0.1", c["port"])
        _t, problems = vb.bind(cfg, C)
        assert g == {"problems": problems}, c


def test_t1_a_header_missing_a_bridge_item_is_refused_as_the_reference_refuses_it(cpp, gen, C):
    cases = []
    for k in ("bridge_mode", "profile_id", "age_max_ms"):
        h = header(C)
        del h[k]
        cases.append({"op": "from_header", "header": h})
    cases.append({"op": "from_header", "header": {}})
    for c, g in zip(cases, run_vectors(cpp, cases)):
        with pytest.raises(vb.BridgeError) as e:
            vb.Config.from_header(c["header"], "127.0.0.1", 7160)
        assert g == {"error": str(e.value)}


SCRIPTS = [
    {"format": 1, "steps": []},
    {"format": 1, "steps": [{"at_ns": 0, "call": "pause_tick"}, {"at_ns": 5, "call": "inject", "mode": "nan", "frames": 2},
                            {"at_ns": 5, "call": "end"}]},
    {"format": 2, "steps": []}, {"steps": []}, [1], {"format": 1, "steps": {}}, {"format": 1, "steps": [3]},
    {"format": 1, "steps": [{"at_ns": 0, "call": "explode"}]},
    {"format": 1, "steps": [{"at_ns": 0, "call": "pause_tick", "mode": "nan"}]},
    {"format": 1, "steps": [{"at_ns": -1, "call": "end"}]},
    {"format": 1, "steps": [{"at_ns": True, "call": "end"}]},
    {"format": 1, "steps": [{"at_ns": 5, "call": "pause_tick"}, {"at_ns": 4, "call": "resume_tick"}]},
    {"format": 1, "steps": [{"at_ns": 5, "call": "end"}, {"at_ns": 6, "call": "resume_tick"}]},
    {"format": 1, "steps": [{"at_ns": 5, "call": "inject", "mode": "x", "frames": 1}]},
    {"format": 1, "steps": [{"at_ns": 5, "call": "inject", "mode": "nan", "frames": 0}]},
]


def test_t1_the_script_parser_takes_and_refuses_as_the_reference(cpp):
    cases = [{"op": "script", "doc": d} for d in SCRIPTS]
    for c, g in zip(cases, run_vectors(cpp, cases)):
        try:
            want = {"steps": [s.record() for s in vb.parse_script(c["doc"])]}
        except vb.BridgeError as err:
            want = {"error": str(err)}
        assert g == want, c


class Notes:
    """A BrokerClient stand-in for BrokerSource.updates: the notifications given, then the end."""

    def __init__(self, notes, types=None, served=(False, None), raises=None):
        self.notes, self.types, self.served, self.raises = notes, types or {}, served, raises
        self.published = []

    def value_types(self, paths):
        if self.raises == "types":
            raise bs.BrokerError("the datatypes of %s: NOT_FOUND" % ", ".join(paths))
        return {p: self.types.get(p) for p in paths}

    def get_value(self, path):
        return self.served

    def subscribe(self, paths, buffer_size):
        yield from self.notes

    def cancel(self):
        pass

    def publish(self, items):
        self.published.append([list(i) for i in items])


def broker_cases(C):
    p = list(C.SLOT_PATHS)
    t = 1_700_000_000_123_456_789
    return [
        [{p[0]: [5.0, t], p[2]: [1.5, t + 1]}],
        [{p[4]: [1, t]}, {p[0]: [None, t]}, {p[1]: [0.5, None]}, {"Vehicle.Other": [1, t]}, {p[1]: [0.25, None]}],
        [{p[3]: [2.0, t], p[1]: [0.5, t - 3], p[0]: [None, None]}, {}],
    ]


def test_t1_the_broker_holds_each_value_with_its_datapoint_timestamp_and_counts_the_rest(cpp, gen, C):
    cases = broker_cases(C)
    got = run_vectors(cpp, [{"op": "broker_batches", "gen": str(gen), "notes": n} for n in cases])
    for notes, g in zip(cases, got):
        logs = []
        src = bs.BrokerSource(Notes([{k: tuple(v) for k, v in n.items()} for n in notes]), C, clock=lambda: 0)
        src.attach_log(lambda event, _logs=logs, **f: _logs.append(dict(f, event=event)))
        batches = [[[u.slot, u.value, u.t_ns] for u in b] for b in src.updates()]
        assert g == {"batches": batches, "n": src.n, "log": logs}


def start_check_cases(C):
    want = dict(zip(C.SLOT_PATHS, C.SLOT_DATATYPES))
    l_mm = vehicle(C, nominal(C))["wheelbase_mm"]
    wrong = dict(want, **{C.SLOT_PATHS[4]: "uint8", C.SLOT_PATHS[0]: "double"})
    return [(want, [False, None], l_mm), (want, [True, l_mm], l_mm), (want, [True, l_mm + 1], l_mm), (want, [True, 0], l_mm),
            (want, [True, float(l_mm)], l_mm), (want, [True, True], 1), (want, [True, "2700"], l_mm), (wrong, [True, l_mm], l_mm),
            ({}, [False, None], l_mm)]


def test_t1_the_broker_start_checks_take_and_refuse_as_the_reference(cpp, gen, C):
    cases = start_check_cases(C)
    got = run_vectors(cpp, [{"op": "start_checks", "gen": str(gen), "types": t, "served": s, "l_mm": l} for t, s, l in cases])
    for (t, s, l), g in zip(cases, got):
        src = bs.BrokerSource(Notes([], types=t, served=tuple(s)), C)
        try:
            want = {"record": src.start_checks(l)}
        except vb.BridgeError as err:
            want = {"error": str(err), "type": type(err).__name__}
        assert g == json.loads(json.dumps(want)), (t, s)


def monitor_types(C):
    tree = json.loads((GEN / "vss-databroker.json").read_text(encoding="utf-8"))
    out = {}

    def walk(node, prefix):
        for k, v in node.items():
            q = prefix + "." + k if prefix else k
            if "children" in v:
                walk(v["children"], q)
            elif "datatype" in v:
                out[q] = v["datatype"]
    walk(tree, "")
    return {p: out[p] for p in vb.writeback_paths(C).values()}


def test_t1_the_writeback_publishes_a_records_leaves_only_with_the_served_types(cpp, gen, C):
    types_ = monitor_types(C)
    recs = [{"Verdict": None, "Reason": None, "LastSeq": None, "Packed": 0, "Replied": 0, "Accepted": 0, "Rejected": 0,
             "Dropped": 0, "LostOnReconnect": 0, "IsConnected": True, "Reconnects": 0},
            {"Verdict": 1, "Reason": 22, "LastSeq": 9, "Packed": 9, "Replied": 8, "Accepted": 5, "Rejected": 3, "Dropped": 1,
             "LostOnReconnect": 0, "IsConnected": False, "Reconnects": 2},
            {"Verdict": 0, "Nonsense": 1}]
    cases = [{"op": "writeback", "gen": str(gen), "types": types_, "records": recs},
             {"op": "writeback", "gen": str(gen), "types": dict(types_, **{next(iter(types_)): ""}), "records": []}]
    got = run_vectors(cpp, cases)
    fake = Notes([], types=types_)
    wb = bs.MonitorWriteBack(fake, C)
    outcomes = []
    for r in recs:
        try:
            wb(r)
            outcomes.append("written")
        except KeyError:
            outcomes.append("failed")
    assert got[0] == {"publishes": fake.published, "outcomes": outcomes}
    with pytest.raises(bs.BrokerError) as e:
        bs.MonitorWriteBack(Notes([], types=cases[1]["types"]), C)
    assert got[1] == {"error": str(e.value), "type": "BrokerError"}


@pytest.mark.parametrize("n, most, held, want", [
    (3, 64, False, {"ok": True, "counts": {"offered": 3, "written": 2, "dropped": 1, "failed": 0}, "written": [1, 3]}),
    (1, 64, False, {"ok": True, "counts": {"offered": 1, "written": 1, "dropped": 0, "failed": 0}, "written": [1]}),
    (4, 2, False, {"ok": True, "counts": {"offered": 4, "written": 2, "dropped": 2, "failed": 0}, "written": [1, 3]}),
    (3, 64, True, {"ok": False, "counts": {"offered": 3, "written": 0, "dropped": 2, "failed": 0}, "written": [1]}),
])
def test_t1_a_stop_writes_the_newest_queued_record_and_counts_the_rest_as_the_reference(cpp, n, most, held, want):
    """The sink holds the first record while the others are offered; `held`: it lets go only once the stop has given up."""
    entered, gate, got = threading.Event(), threading.Event(), []

    def sink(rec):
        entered.set()
        gate.wait(10)
        got.append(rec["n"])

    wb = vb.WriteBack(sink, most)
    wb.start()
    wb.offer({"n": 1})
    assert entered.wait(10)
    for i in range(2, n + 1):
        wb.offer({"n": i})
    if not held:
        threading.Timer(0.2, gate.set).start()
    ok = wb.stop(0.1 if held else 5.0)
    py = {"ok": ok, "counts": dict(wb.n)}
    gate.set()
    wb.stop(5.0)
    assert dict(py, written=got) == want
    assert run_vectors(cpp, [{"op": "writeback_stop", "n": n, "max": most, "held": held}]) == [want]


def test_t1_the_scenario_locks_start_refusals_are_the_references(cpp, tmp_path, monkeypatch):
    designated = tmp_path / "run" / "lock" / "sdv-scenario.lock"
    designated.parent.mkdir(parents=True)
    mountinfo = tmp_path / "mountinfo"
    mountinfo.write_text("36 35 98:0 / /mnt rw - ext3 /dev/x rw\n", encoding="utf-8")
    other = tmp_path / "other.lock"
    other.write_text("", encoding="ascii")
    fifo = tmp_path / "fifo"
    os.mkfifo(fifo)
    ro_dir = tmp_path / "ro"
    ro_dir.mkdir()
    combos = [("0", None, None), ("0", str(other), None), ("0", "/dev/null", None), ("0", str(fifo), None),
              ("0", str(tmp_path / "missing" / "x.lock"), None), ("1", None, None), ("1", str(other), None),
              ("1", None, str(other)), ("2", None, None), ("1", None, "/dev/null")]
    monkeypatch.setattr(vb, "DEFAULT_LOCK", str(designated))
    monkeypatch.setattr(vb, "MOUNTINFO", str(mountinfo))
    cases, wants = [], []
    for k, (must, flag, env) in enumerate(combos):
        if must == "1" and k == 5:
            designated.write_text("", encoding="ascii")          # exists, not a mount point
        cases.append({"op": "scenario_lock", "must_exist": must, "lock": flag, "env_lock": env, "default_lock": str(designated),
                      "mountinfo": str(mountinfo)})
        monkeypatch.setenv(vb.LOCK_MUST_EXIST_ENV, must)
        if env is None:
            monkeypatch.delenv("SDV_SCENARIO_LOCK", raising=False)
        else:
            monkeypatch.setenv("SDV_SCENARIO_LOCK", env)
        cfg = vb.Config(host="127.0.0.1", port=7160, mode="broker", profile_id=1, profile_source="scenario",
                        source_vehicle={}, lock_path=flag)
        try:
            lock = vb.scenario_lock(cfg)
            wants.append({"path": str(lock.path), "create": lock.create})
        except vb.BridgeError as err:
            wants.append({"error": str(err)})
    for c, g, w in zip(cases, run_vectors(cpp, cases), wants):
        assert g == w, c
    mountinfo.write_text("36 35 98:0 / %s rw - ext3 /dev/x rw\n" % str(designated).replace(" ", "\\040"), encoding="utf-8")
    c = dict(cases[5])
    monkeypatch.setenv(vb.LOCK_MUST_EXIST_ENV, "1")
    monkeypatch.delenv("SDV_SCENARIO_LOCK", raising=False)
    lock = vb.scenario_lock(vb.Config(host="h", port=1, mode="broker", profile_id=1, profile_source="s", source_vehicle={}))
    assert run_vectors(cpp, [c]) == [{"path": str(lock.path), "create": False}]
    # a space in the path is \040 in mountinfo, one character of it after the reading, never the escape's digits left behind
    spaced = tmp_path / "run 040" / "sdv scenario.lock"
    spaced.parent.mkdir()
    spaced.write_text("", encoding="ascii")
    mountinfo.write_text("36 35 98:0 / %s rw - ext3 /dev/x rw\n" % str(spaced).replace(" ", "\\040"), encoding="utf-8")
    monkeypatch.setattr(vb, "DEFAULT_LOCK", str(spaced))
    lock = vb.scenario_lock(vb.Config(host="h", port=1, mode="broker", profile_id=1, profile_source="s", source_vehicle={}))
    assert run_vectors(cpp, [dict(c, default_lock=str(spaced))]) == [{"path": str(lock.path), "create": False}]


# ======================================================================== tier 2: event scripts through both cores

class Peer:
    """The scripted monitor both drivers play (bridgecpp_drive's Peer): per connect attempt an outcome, per send a way it
    fails or not, per frame sent an answer (accept, a reject, a patched byte, twice, silent, close, or accept-close: the
    reply, then the connection closed behind it). Past each list's end: ok, ok, accept."""

    def __init__(self, spec):
        self.connects = list(spec.get("connects", []))
        self.sends = list(spec.get("sends", []))
        self.answers = list(spec.get("answers", []))
        self.buf = b""
        self.closed = False
        self.pending = None

    def ready(self, state):
        if state == vb.CONNECTING:
            return "connect" if self.pending in ("pending:ok", "pending:refused") else None
        if state == vb.CONNECTED and (self.buf or self.closed):
            return "read"
        return None


class FakeSock:
    def __init__(self, peer):
        self.peer = peer

    def setblocking(self, _flag):
        pass

    def setsockopt(self, *_a):
        pass

    def connect_ex(self, _addr):
        o = self.peer.connects.pop(0) if self.peer.connects else "ok"
        self.peer.buf, self.peer.closed, self.peer.pending = b"", False, None
        if o == "ok":
            return 0
        if o == "refused":
            return errno.ECONNREFUSED
        self.peer.pending = o
        return errno.EINPROGRESS

    def getsockopt(self, _level, _opt):
        o, self.peer.pending = self.peer.pending, None
        return 0 if o == "pending:ok" else errno.ECONNREFUSED

    def send(self, data):
        how = self.peer.sends.pop(0) if self.peer.sends else "ok"
        if how == "epipe":
            raise BrokenPipeError(errno.EPIPE, os.strerror(errno.EPIPE))
        if how == "short":
            return 10
        a = self.peer.answers.pop(0) if self.peer.answers else "accept"
        h = vf.FRAME_HEADER_BYTES
        if a == "silent":
            return len(data)
        if a == "close":
            self.peer.closed = True
            return len(data)
        b = bytearray(data)
        if isinstance(a, list) and a[0] == "reject":
            b[h + vf.P_VERDICT], b[h + vf.P_REASON] = 1, a[1]
        if isinstance(a, list) and a[0] == "patch":
            b[a[1]] = a[2]
        self.peer.buf += bytes(b) * (2 if a == "twice" else 1)
        if a == "accept-close":
            self.peer.closed = True
        return len(data)

    def recv(self, n, flags=0):
        if flags & socket.MSG_PEEK:
            if self.peer.buf:
                return self.peer.buf[:1]
            if self.peer.closed:
                return b""
            raise BlockingIOError(errno.EAGAIN, "would block")
        if self.peer.buf:
            out, self.peer.buf = self.peer.buf[:n], self.peer.buf[n:]
            return out
        if self.peer.closed:
            return b""
        raise BlockingIOError(errno.EAGAIN, "would block")

    def close(self):
        pass


class FakeClient:
    def __init__(self, types_):
        self.types = types_
        self.published = []

    def value_types(self, paths):
        return {p: self.types.get(p) for p in paths}

    def publish(self, items):
        self.published.append([list(i) for i in items])


# bridgecpp_drive has no threads and writes this; tier 3 holds the binary's own record to it after a clean stop
FIXED_THREADS = {"claim_alive": False, "intake_alive": False, "writeback_stopped": True, "script_alive": False}


def drive_py(script, out, C):
    """The reference's side of tier 2: the Python Bridge's own methods called in the order its claim loop calls them, at
    each scripted instant (a pass: what the wait saw, then _check_timeouts, the tick when due, _try_send), against the
    scripted Peer; the stop's drain and the claim thread's finally as written; the summary as stop() writes it."""
    clock = {"src": 0}
    source = vb.QueueSource(clock=lambda: clock["src"])
    cfg = vb.Config.from_header(script["header"], "127.0.0.1", script["port"], lock_path=script["lock"])
    client = FakeClient(script.get("types", {})) if script.get("writeback") else None
    sink = bs.MonitorWriteBack(client, C) if client is not None else None
    peer = Peer(script.get("peer", {}))
    fake = types.SimpleNamespace(**{k: getattr(socket, k) for k in ("AF_INET", "SOCK_STREAM", "IPPROTO_TCP", "TCP_NODELAY",
                                                                       "SOL_SOCKET", "SO_ERROR", "MSG_PEEK", "socketpair",
                                                                       "getaddrinfo")})
    fake.socket = lambda *_a: FakeSock(peer)
    saved = vb.socket
    vb.socket = fake
    holder = None
    try:
        b = vb.Bridge(cfg, source, contract=C, writeback_sink=sink, run_dir=out)
        b.log.write("start", **b.run_items())
        nt, end, done = None, None, False
        for ev in script["events"]:
            if done:
                break
            now, op = ev["at"], ev["op"]
            if "src" in ev:
                clock["src"] = ev["src"]
            try:
                if op == "updates":
                    b.intake.offer([vb.Update(*it) for it in ev["items"]])
                elif op in ("pass", "stop"):
                    if op == "pass":
                        r = peer.ready(b._state) if b._sock is not None or b._state != vb.DISCONNECTED else None
                        if r == "connect":
                            b._connect_done(now)
                        elif r == "read":
                            b._readable()
                    else:
                        b._draining = True
                        end = now + vb.DRAIN_NS
                    if end is None:
                        nt = now if nt is None else nt
                        b._check_timeouts(now)
                        if now >= nt:
                            b._tick(now)
                            nt += vb.TICK_NS
                            if nt <= now:
                                b.core.n["tick_overruns"] += 1
                                nt = now + vb.TICK_NS
                        b._try_send(now)
                    else:
                        b._check_timeouts(now)
                        if now < end:
                            b._try_send(now)
                        if b._out is None:
                            done = True
                elif op == "inject":
                    b.inject(ev["mode"], ev["frames"])
                elif op in ("pause_tick", "resume_tick", "pause_intake", "resume_intake"):
                    getattr(b, op)()
                elif op == "hold_lock":
                    holder = os.open(script["lock"], os.O_RDWR)
                    fcntl.flock(holder, fcntl.LOCK_EX | fcntl.LOCK_NB)
                elif op == "free_lock":
                    os.close(holder)
                    holder = None
                elif op == "lock_dir":
                    os.unlink(script["lock"])
                    os.mkdir(script["lock"])
                elif op == "writeback":
                    _drain_writeback(b)
            except vb.BridgeError as err:
                if op in ("inject", "pause_tick", "pause_intake"):
                    continue
                b.fatal = "%s: %s" % (type(err).__name__, err)
                b.log.write("fatal", error=b.fatal)
                done = True
            except Exception as err:  # noqa: BLE001 -- the claim thread's catch
                b.fatal = "%s: %s" % (type(err).__name__, err)
                b.log.write("fatal", error=b.fatal)
                done = True
        b._close("stop" if b.fatal is None else "fatal")
        if b.core.queued is not None:
            b.core.drop(b.core.take(), "stop")
        b.core.log_demo_window()
        if sink is not None:
            _drain_writeback(b)
        s = b.summary()
        s["threads"] = dict(FIXED_THREADS)
        b.log.write("stop", identity_holds=s["identity"]["holds"], ticks_identity_holds=s["ticks_identity"]["holds"], fatal=b.fatal)
        (out / "summary.json").write_text(json.dumps(s, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        b.log.close()
        b.replies.close()
        b._wake_r.close()
        b._wake_w.close()
        with open(out / "writeback.jsonl", "w", encoding="utf-8") as f:
            for items in (client.published if client is not None else []):
                f.write(json.dumps(items, separators=(",", ":")) + "\n")
    finally:
        vb.socket = saved
        if holder is not None:
            os.close(holder)


def _drain_writeback(b):
    while True:
        try:
            rec = b.writeback.q.get_nowait()
        except queue.Empty:
            return
        try:
            b.writeback.sink(rec)
            b.writeback.n["written"] += 1
        except Exception:  # noqa: BLE001 -- as WriteBack._run counts it
            b.writeback.n["failed"] += 1


def _masked(path, lock):
    out = []
    for ln in path.read_text(encoding="utf-8").splitlines():
        rec = json.loads(ln)
        rec.pop("t_mono", None)
        out.append(json.loads(json.dumps(rec).replace(lock, "<lock>")))
    return out


def run_drive(cpp, script, tmp_path, name, C):
    """Both drivers on one script, each with its own lock file and run directory; their outputs compared."""
    outs = {}
    for side in ("py", "cpp"):
        d = tmp_path / name / side
        d.mkdir(parents=True)
        lock = d / "scenario.lock"
        sc = dict(script, lock=str(lock), gen=str(tmp_path / "gen"))
        run = d / "run"
        if side == "py":
            run.mkdir()
            drive_py(sc, run, C)
        else:
            (d / "script.json").write_text(json.dumps(sc), encoding="utf-8")
            r = subprocess.run([str(cpp["bridgecpp_drive"]), str(d / "script.json"), str(run)], capture_output=True, text=True,
                               timeout=120)
            assert r.returncode == 0, r.stderr[-2000:]
        outs[side] = (run, str(lock))
    (py, plock), (cc, clock_) = outs["py"], outs["cpp"]
    assert _masked(cc / "bridge.jsonl", clock_) == _masked(py / "bridge.jsonl", plock)
    assert (cc / "replies.jsonl").read_bytes() != b"" or (py / "replies.jsonl").read_bytes() == b""
    assert _masked(cc / "replies.jsonl", clock_) == _masked(py / "replies.jsonl", plock)
    assert (cc / "summary.json").read_text().replace(clock_, "<lock>") == (py / "summary.json").read_text().replace(plock, "<lock>")
    assert (cc / "writeback.jsonl").read_bytes() == (py / "writeback.jsonl").read_bytes()
    return json.loads((py / "summary.json").read_text())


@pytest.fixture(scope="module")
def drive_gen(gen, tmp_path_factory):
    return gen


def held(C, t, **slots):
    names = ("v", "a_x", "delta", "psi_dot", "gear")
    return [[names.index(n), v, t] for n, v in slots.items()]


def passes(t0, n, step=TICK, reply_after=MS, src=None):
    """n claim-loop passes on the tick grid, each followed by one at reply_after (the reply's arrival)."""
    out = []
    for k in range(n):
        at = t0 + k * step
        out.append({"at": at, "op": "pass", **({"src": src + k * step} if src is not None else {})})
        out.append({"at": at + reply_after, "op": "pass"})
    return out


T0 = 10 ** 9
SRC0 = 1_700_000_000 * 10 ** 9
HONEST = dict(v=5.0, a_x=0.0, delta=0.0, psi_dot=0.0, gear=1)


def scripts(C):
    """One script per broker-mode P case of tests/test_sdv_bridge.py and test_sdv_bridge_sources.py that the core decides."""
    up = {"at": T0 - 1, "op": "updates", "items": held(C, SRC0, **HONEST)}
    stop = lambda at: [{"at": at, "op": "stop"}, {"at": at + MS, "op": "pass"}, {"at": at + 600 * MS, "op": "pass"}]  # noqa: E731
    wb = {"writeback": True, "types": monitor_types(C)}
    demo = demo_pid(C)
    base = {"header": header(C), "port": 7160}
    s = {}
    s["p1_p2_accepts_and_ages"] = dict(base, events=[up] + passes(T0, 4, src=SRC0 + 7 * MS) + stop(T0 + 5 * TICK), **wb)
    s["p2_ages_into_over_max"] = dict(base, events=[up] + passes(T0, 4, src=SRC0 + 240 * MS) +
                                      [{"at": T0 + 4 * TICK, "op": "updates", "items": held(C, SRC0 + 600 * MS, v=6.0)}] +
                                      passes(T0 + 4 * TICK, 2, src=SRC0 + 640 * MS) + stop(T0 + 7 * TICK))
    s["p3_nothing_held_never_connects"] = dict(base, events=passes(T0, 3, src=SRC0) + stop(T0 + 4 * TICK))
    s["p6_injections"] = dict(base, events=[up, {"at": T0, "op": "inject", "mode": "nan", "frames": 1}] + passes(T0, 1, src=SRC0) +
                              [{"at": T0 + TICK - 1, "op": "inject", "mode": "reserved", "frames": 1}] + passes(T0 + TICK, 1, src=SRC0) +
                              [{"at": T0 + 2 * TICK - 1, "op": "inject", "mode": "digest", "frames": 2}] +
                              passes(T0 + 2 * TICK, 2, src=SRC0) +
                              [{"at": T0 + 4 * TICK - 1, "op": "inject", "mode": "profile0", "frames": 1}] +
                              passes(T0 + 4 * TICK, 2, src=SRC0) + stop(T0 + 7 * TICK),
                              peer={"answers": ["accept", ["reject", 10], ["reject", 21], ["reject", 21], ["reject", 8],
                                                ["reject", 21]]})
    s["p6_refused_on_the_stamp_port"] = dict(base, port=7161, events=[up, {"at": T0, "op": "inject", "mode": "nan", "frames": 1},
                                                                       {"at": T0, "op": "pause_tick"}, {"at": T0, "op": "pause_intake"}] +
                                             passes(T0, 2, src=SRC0) + stop(T0 + 3 * TICK))
    s["p7_backoff_then_connect"] = dict(base, events=[up] + passes(T0, 40, step=TICK, src=SRC0) + stop(T0 + 41 * TICK),
                                        peer={"connects": ["refused", "refused", "pending:refused", "pending:never", "refused",
                                                           "pending:ok"]})
    s["p7_backoff_reaches_its_cap"] = dict(base, events=[up] + passes(T0, 90, step=TICK, src=SRC0) + stop(T0 + 91 * TICK),
                                           peer={"connects": ["refused"] * 7 + ["ok"]})
    s["p7_reply_timeout_closes_and_reconnects"] = dict(
        base, events=[up] + passes(T0, 9, src=SRC0) + stop(T0 + 10 * TICK),
        peer={"answers": ["accept", "silent", "accept"]}, **wb)
    s["p7_peer_closed_before_a_send"] = dict(base, events=[up] + passes(T0, 5, src=SRC0) + stop(T0 + 6 * TICK),
                                             peer={"answers": ["accept", "close", "accept"]})
    # one pass per tick: the reply and the close behind it are read in the pass that sends next, so only the peek before
    # that send sees the close
    s["p7_peer_closed_behind_a_reply_seen_by_the_peek"] = dict(base, events=[up] + [{"at": T0 + k * TICK, "op": "pass", "src": SRC0}
                                                                                    for k in range(6)] + stop(T0 + 6 * TICK),
                                                               peer={"answers": ["accept", "accept-close", "accept"]})
    # two refusals grow the backoff; a connect resets it, so the refusal after the next close backs off 100 ms again
    s["p7_backoff_starts_again_after_a_connect"] = dict(base, events=[up] + passes(T0, 30, src=SRC0) + stop(T0 + 31 * TICK),
                                                        peer={"connects": ["refused", "refused", "ok", "refused", "ok"],
                                                              "answers": ["accept", "close", "accept"]})
    s["p7_send_fails"] = dict(base, events=[up] + passes(T0, 6, src=SRC0) + stop(T0 + 7 * TICK),
                              peer={"sends": ["ok", "epipe", "ok", "short"]})
    s["invalid_and_stray_replies"] = dict(base, events=[up] + passes(T0, 6, src=SRC0) + stop(T0 + 7 * TICK),
                                          peer={"answers": ["accept", ["patch", 20, 1], "accept", "twice", "accept"]})
    s["p7_drain_at_stop"] = dict(base, events=[up] + passes(T0, 2, src=SRC0) +
                                 [{"at": T0 + 2 * TICK, "op": "pass", "src": SRC0}, {"at": T0 + 3 * TICK, "op": "pass", "src": SRC0},
                                  {"at": T0 + 3 * TICK + 1, "op": "stop"}, {"at": T0 + 3 * TICK + 2 * MS, "op": "pass"},
                                  {"at": T0 + 3 * TICK + 3 * MS, "op": "pass"}, {"at": T0 + 3 * TICK + 4 * MS, "op": "pass"}],
                                 peer={"answers": ["accept", "accept", "silent", "accept"]})
    s["p8_pause_tick_drops_the_queued_frame"] = dict(
        base, events=[up] + passes(T0, 2, src=SRC0) +
        [{"at": T0 + 2 * TICK, "op": "pass", "src": SRC0}, {"at": T0 + 3 * TICK, "op": "pass", "src": SRC0},
         {"at": T0 + 3 * TICK + 1, "op": "pause_tick"}, {"at": T0 + 3 * TICK + 2, "op": "pass"}] +
        passes(T0 + 4 * TICK, 3, src=SRC0) + [{"at": T0 + 7 * TICK, "op": "resume_tick"}] + passes(T0 + 7 * TICK, 2, src=SRC0) +
        stop(T0 + 10 * TICK), peer={"answers": ["accept", "accept", "silent"]})
    s["p8_pause_intake_discards"] = dict(
        base, events=[up, {"at": T0, "op": "pause_intake"}, {"at": T0 + 1, "op": "updates", "items": held(C, SRC0 + 50 * MS, v=7.0)}] +
        passes(T0, 2, src=SRC0 + 60 * MS) + [{"at": T0 + 2 * TICK, "op": "resume_intake"},
                                              {"at": T0 + 2 * TICK + 1, "op": "updates", "items": held(C, SRC0 + 250 * MS, v=8.0)}] +
        passes(T0 + 2 * TICK, 2, src=SRC0 + 260 * MS) + stop(T0 + 5 * TICK))
    s["p15_spread_and_attribution"] = dict(
        base, header=header(C, 3), events=[{"at": T0 - 1, "op": "updates", "items": held(C, SRC0, v=5.0, a_x=0.0, gear=1) +
                                             [[2, 10.0, SRC0 - 40 * MS], [3, 0.0, SRC0 - 1]]}] +
        passes(T0, 3, src=SRC0) + stop(T0 + 4 * TICK), peer={"answers": [["reject", 26], "accept", ["reject", 26]]})
    s["p16_a_lock_held_elsewhere"] = dict(base, events=[up, {"at": T0 - 1, "op": "hold_lock"}] + passes(T0, 4, src=SRC0) +
                                          [{"at": T0 + 4 * TICK, "op": "free_lock"}] + passes(T0 + 4 * TICK, 4, src=SRC0) +
                                          stop(T0 + 9 * TICK))
    # the lock is released at a close: another holder takes it before the reconnect, which then waits for it
    s["p16_the_lock_is_released_at_a_close"] = dict(base, events=[up] + passes(T0, 2, src=SRC0) +
                                                    [{"at": T0 + TICK + MS + 1, "op": "hold_lock"}] + passes(T0 + 2 * TICK, 3, src=SRC0) +
                                                    [{"at": T0 + 5 * TICK, "op": "free_lock"}] + passes(T0 + 5 * TICK, 3, src=SRC0) +
                                                    stop(T0 + 9 * TICK), peer={"answers": ["accept", "close", "accept"]})
    s["p17_demo_window"] = dict(base, header=header(C, nominal(C), demo_odd_window={"profile_id": demo, "start_s": 0.2,
                                                                                     "duration_s": 0.25}),
                                events=[up] + passes(T0, 8, src=SRC0) + stop(T0 + 9 * TICK),
                                peer={"answers": ["accept", "accept", ["reject", 23], ["reject", 23], ["reject", 23]]})
    s["p18_a_full_writeback_queue_drops"] = dict(base, events=[up] + passes(T0, 14, src=SRC0) + [{"at": T0 + 14 * TICK, "op": "writeback"}] +
                                                 passes(T0 + 15 * TICK, 2, src=SRC0) + stop(T0 + 18 * TICK), **wb)
    s["r21_logged_once_counted_always"] = dict(base, events=[up] + passes(T0, 3, src=SRC0) + stop(T0 + 4 * TICK),
                                               peer={"answers": [["reject", 21]] * 3})
    s["refused_and_odd_updates"] = dict(base, events=[{"at": T0 - 1, "op": "updates", "items": [[0, True, 1], [9, 1.0, 1], [4, 1.5, 1],
                                                                                                [0, 5.0, 1.5], [0, 5.0, SRC0]]}] +
                                        passes(T0, 2, src=SRC0) + stop(T0 + 3 * TICK))
    s["overrun"] = dict(base, events=[up, {"at": T0, "op": "pass", "src": SRC0}, {"at": T0 + 3 * TICK + 5, "op": "pass", "src": SRC0},
                                      {"at": T0 + 3 * TICK + 6, "op": "pass"}] + stop(T0 + 5 * TICK))
    s["fatal_lock_replaced_mid_run"] = dict(base, events=[up] + passes(T0, 1, src=SRC0) +
                                            [{"at": T0 + TICK, "op": "pass", "src": SRC0}, {"at": T0 + TICK + 1, "op": "lock_dir"}] +
                                            passes(T0 + 2 * TICK, 3, src=SRC0),
                                            peer={"answers": ["accept", "close"]})
    return s


SCRIPT_NAMES = ("p1_p2_accepts_and_ages", "p2_ages_into_over_max", "p3_nothing_held_never_connects", "p6_injections",
                "p6_refused_on_the_stamp_port", "p7_backoff_then_connect", "p7_backoff_reaches_its_cap",
                "p7_reply_timeout_closes_and_reconnects",
                "p7_peer_closed_before_a_send", "p7_peer_closed_behind_a_reply_seen_by_the_peek",
                "p7_backoff_starts_again_after_a_connect", "p16_the_lock_is_released_at_a_close", "p7_send_fails",
                "invalid_and_stray_replies", "p7_drain_at_stop",
                "p8_pause_tick_drops_the_queued_frame", "p8_pause_intake_discards", "p15_spread_and_attribution",
                "p16_a_lock_held_elsewhere", "p17_demo_window", "p18_a_full_writeback_queue_drops",
                "r21_logged_once_counted_always", "refused_and_odd_updates", "overrun", "fatal_lock_replaced_mid_run")


@pytest.mark.parametrize("name", SCRIPT_NAMES)
def test_t2_each_event_script_gives_the_references_logs_replies_and_summary(cpp, gen, C, tmp_path, name):
    (tmp_path / "gen").symlink_to(gen)
    s = run_drive(cpp, scripts(C)[name], tmp_path, name, C)
    if name != "fatal_lock_replaced_mid_run":
        assert s["identity"]["holds"] and s["ticks_identity"]["holds"] and s["seq_partition"]["holds"], s
    expect = {"p6_injections": lambda s: s["counters"]["injected"] == 5 and s["counters"]["r21_injected"] == 2,
              "p6_refused_on_the_stamp_port": lambda s: s["counters"]["injected"] == 0,
              "p7_backoff_then_connect": lambda s: s["counters"]["connect_failures"] == 5 and s["counters"]["connects"] == 1,
              "p7_backoff_reaches_its_cap": lambda s: s["counters"]["connect_failures"] == 7 and s["counters"]["connects"] == 1,
              "p7_reply_timeout_closes_and_reconnects": lambda s: s["counters"]["reply_timeouts"] == 1 and s["counters"]["reconnects"] == 1,
              "p7_send_fails": lambda s: s["counters"]["lost_on_reconnect"] == 2,
              "p7_peer_closed_behind_a_reply_seen_by_the_peek": lambda s: s["counters"]["connects"] == 2,
              "p7_backoff_starts_again_after_a_connect": lambda s: s["counters"]["connect_failures"] == 3 and s["counters"]["connects"] == 2,
              "p16_the_lock_is_released_at_a_close": lambda s: s["counters"]["lock_busy"] >= 1 and s["counters"]["connects"] == 2,
              "invalid_and_stray_replies": lambda s: s["counters"]["reply_invalid"] == 1 and s["counters"]["stray_bytes"] == 64,
              "p8_pause_tick_drops_the_queued_frame": lambda s: s["counters"]["ticks_paused"] >= 1 and s["counters"]["drop"] >= 1,
              "p8_pause_intake_discards": lambda s: s["intake"]["discarded"] == 1,
              "p15_spread_and_attribution": lambda s: s["counters"]["spread_exceeded"] == 3,
              "p16_a_lock_held_elsewhere": lambda s: s["counters"]["lock_busy"] >= 1 and s["counters"]["connects"] == 1,
              "p17_demo_window": lambda s: s["demo_odd"]["frames"] >= 2,
              "p18_a_full_writeback_queue_drops": lambda s: s["writeback"]["dropped"] >= 1,
              "r21_logged_once_counted_always": lambda s: s["counters"]["r21"] == 3,
              "refused_and_odd_updates": lambda s: s["intake"]["refused"] == 4,
              "overrun": lambda s: s["counters"]["tick_overruns"] == 1,
              "fatal_lock_replaced_mid_run": lambda s: s["fatal"] is not None}
    if name in expect:
        assert expect[name](s), s


# ======================================================================== tier 3: the broker path, both bridges as processes

def grpc_python():
    for cand in (os.environ.get(GRPC_PY_ENV), sys.executable, str(PROBE_VENV_PY)):
        if not cand or not Path(cand).is_file():
            continue
        r = subprocess.run([cand, "-I", "-c", "import grpc, kuksa_client, kuksa.val.v1.val_pb2, kuksa.val.v2.val_pb2"],
                           capture_output=True, timeout=60)
        if r.returncode == 0:
            return cand
    skip_or_fail("no Python with grpc and kuksa-client 0.6.0 (%s, this Python, %s)" % (GRPC_PY_ENV, PROBE_VENV_PY))


FAKE_BROKER = r'''
import json, sys, threading, time
from concurrent import futures
import grpc
from kuksa.val.v1 import types_pb2 as t1, val_pb2 as v1, val_pb2_grpc as g1
from kuksa.val.v2 import types_pb2 as t2, val_pb2 as v2, val_pb2_grpc as g2

cfg = json.loads(sys.argv[1])
log = open(sys.argv[2], "a", buffering=1)
types = cfg["types"]
lock = threading.Lock()
held = threading.Event()

def rec(kind, msg):
    with lock:
        log.write(json.dumps({"call": kind, "bytes": msg.SerializeToString(deterministic=True).hex()}) + "\n")

class V2(g2.VALServicer):
    def ListMetadata(self, req, ctx):
        rec("ListMetadata", req)
        dt = types.get(req.root)
        if dt is None:
            ctx.abort(grpc.StatusCode.NOT_FOUND, "no " + req.root)
        return v2.ListMetadataResponse(metadata=[t2.Metadata(path=req.root, id=1,
                                       data_type=t2.DataType.Value("DATA_TYPE_" + dt.upper()))])
    def GetValue(self, req, ctx):
        rec("GetValue", req)
        w = cfg.get("wheelbase")
        if w is None:
            ctx.abort(grpc.StatusCode.NOT_FOUND, "no")
        return v2.GetValueResponse(data_point=t2.Datapoint(value=t2.Value(uint32=w)))
    def Subscribe(self, req, ctx):
        rec("Subscribe", req)
        for note in cfg["notes"]:
            r = v2.SubscribeResponse()
            for path, (val, ts) in note.items():
                dp = r.entries[path]
                if isinstance(ts, list):             # [age_ns]: a past instant with a nanosecond part, fixed when it is served
                    ts = (time.time_ns() - ts[0]) // 10**9 * 10**9 + 900_000_000
                    with lock:
                        log.write(json.dumps({"call": "Stamp", "ts": ts}) + "\n")
                elif ts == "served":                 # now, as it is served: the bridge has started
                    ts = time.time_ns()
                if val is not None:
                    dp.value.float = val
                if ts is not None:
                    dp.timestamp.seconds, dp.timestamp.nanos = ts // 10**9, ts % 10**9
            yield r
        while ctx.is_active():
            time.sleep(0.05)
    def PublishValue(self, req, ctx):
        rec("PublishValue", req)
        with lock:                                   # the leaf and its typed_value case, for every request
            log.write(json.dumps({"call": "Published", "path": req.signal_id.path,
                                  "case": req.data_point.value.WhichOneof("typed_value")}) + "\n")
        if cfg.get("hold_first_publish") and not held.is_set():          # never answered: until its caller gives up
            held.set()
            while ctx.is_active():
                time.sleep(0.02)
        return v2.PublishValueResponse()

class V1(g1.VALServicer):
    def Get(self, req, ctx):
        out = v1.GetResponse()
        for e in req.entries:
            dt = types.get(e.path)
            if dt is None:
                ctx.abort(grpc.StatusCode.NOT_FOUND, "no " + e.path)
            out.entries.append(t1.DataEntry(path=e.path, metadata=t1.Metadata(data_type=t1.DataType.Value("DATA_TYPE_" + dt.upper()))))
        return out

s = grpc.server(futures.ThreadPoolExecutor(max_workers=8))
g2.add_VALServicer_to_server(V2(), s)
g1.add_VALServicer_to_server(V1(), s)
port = s.add_insecure_port("127.0.0.1:0")
s.start()
print(port, flush=True)
sys.stdin.read()
s.stop(0)
'''


class Monitor(threading.Thread):
    """A TCP monitor that accepts every frame (verdict 0, reason 0), on loopback."""

    def __init__(self, delay=0.0):
        super().__init__(daemon=True)
        self.delay = delay                    # seconds before each reply: a frame outstanding when the run stops
        self.srv = socket.socket()
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(8)
        self.port = self.srv.getsockname()[1]
        self.stop = threading.Event()
        self.frames = []                      # (arrival time_ns, the 64 bytes), every frame it was sent
        self.start()

    def run(self):
        self.srv.settimeout(0.1)
        while not self.stop.is_set():
            try:
                c, _ = self.srv.accept()
            except OSError:
                continue
            threading.Thread(target=self.serve, args=(c,), daemon=True).start()

    def serve(self, c):
        buf = b""
        with c:
            while not self.stop.is_set():
                try:
                    data = c.recv(64)
                except OSError:
                    return
                if not data:
                    return
                buf += data
                while len(buf) >= 64:
                    self.frames.append((time.time_ns(), buf[:64]))
                    time.sleep(self.delay)
                    c.sendall(buf[:64])
                    buf = buf[64:]


@pytest.fixture
def broker(tmp_path):
    py = grpc_python()
    procs = []

    def start(cfg):
        script = tmp_path / "fake_broker.py"
        script.write_text(FAKE_BROKER, encoding="utf-8")
        log = tmp_path / ("broker-%d.jsonl" % len(procs))
        p = subprocess.Popen([py, "-I", "-B", str(script), json.dumps(cfg), str(log)], stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, text=True)
        procs.append(p)
        port = int(p.stdout.readline())
        return types.SimpleNamespace(port=port, log=log, py=py, proc=p)
    yield start
    for p in procs:
        p.stdin.close()
        p.wait(10)


def calls(log):
    return [json.loads(ln) for ln in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []


def bridge_argv(side, cpp, gen, port, hdr, out, lock, broker_port, *extra):
    common = ["run", "--host", "127.0.0.1", "--port", str(port), "--header", str(hdr), "--broker", "127.0.0.1:%d" % broker_port,
              "--out", str(out), "--lock", str(lock), "--gen", str(gen)] + list(extra)
    if side == "cpp":
        return [str(cpp[BINARY])] + common
    return [sys.executable, "-B", str(BRIDGE_DIR / "bridge_sources.py")] + common


def run_both(cpp, gen, tmp_path, cfg, hdr, *extra, py=None, seconds="0.6"):
    mon = Monitor()
    res = {}
    try:
        for side in ("py", "cpp"):
            fb = BROKER(cfg)
            n0 = len(mon.frames)
            d = tmp_path / side
            d.mkdir()
            h = d / "header.json"
            h.write_text(json.dumps(hdr), encoding="utf-8")
            env = dict(os.environ, SDV_SCENARIO_LOCK_MUST_EXIST="0", PYTHONDONTWRITEBYTECODE="1")
            argv = bridge_argv(side, cpp, gen, mon.port, h, d / "run", d / "s.lock", fb.port, "--seconds", seconds, *extra)
            if side == "py":
                argv[0] = py
            r = subprocess.run(argv, capture_output=True, text=True, timeout=60, env=env)
            res[side] = types.SimpleNamespace(rc=r.returncode, out=r.stdout, err=r.stderr, calls=calls(fb.log), run=d / "run",
                                        frames=list(mon.frames[n0:]))
    finally:
        mon.stop.set()
    return res


BROKER = None
# How long each side of a tier 3 case that compares write-back calls runs: long enough for both to publish the connect
# record and a replied one on a loaded host (each side starts its own interpreter or binary, one after the other).
T3_SECONDS = "2.0"


def test_t3_both_bridges_ask_the_databroker_the_same_and_write_back_the_same(cpp, gen, C, broker, tmp_path):
    global BROKER
    BROKER = broker
    py = grpc_python()
    t = time.time_ns()
    notes = [{p: [v, t] for p, v in zip(C.SLOT_PATHS[:4], (5.0, 0.0, 0.0, 0.0))}]
    l_mm = vehicle(C, nominal(C))["wheelbase_mm"]
    types_ = dict(zip(C.SLOT_PATHS, C.SLOT_DATATYPES), **monitor_types(C))
    res = run_both(cpp, gen, tmp_path, {"types": types_, "wheelbase": l_mm, "notes": notes}, header(C), py=py, seconds=T3_SECONDS)
    for side in ("py", "cpp"):
        assert res[side].rc == 0, (side, res[side].err[-1500:])
    pyc, cc = res["py"].calls, res["cpp"].calls
    one = lambda cs, k: [c["bytes"] for c in cs if c["call"] == k]  # noqa: E731
    assert one(cc, "Subscribe") == one(pyc, "Subscribe") and len(one(cc, "Subscribe")) == 1
    assert one(cc, "GetValue") == one(pyc, "GetValue")
    pub_py, pub_cc = one(pyc, "PublishValue"), one(cc, "PublishValue")
    # the connect record: eight leaves, no reply yet, published first by each; what each published after it depends on how
    # far its run got, so the rest is held to the leaves the reference can write, not to the other side's list
    assert len(pub_py) >= 8 and len(pub_cc) >= 8 and pub_cc[:8] == pub_py[:8]
    paths = lambda pubs: {bytes.fromhex(b)[4:4 + bytes.fromhex(b)[3]] for b in pubs}  # noqa: E731 -- signal_id.path
    leaves = {p.encode() for p in vb.writeback_paths(C).values()}
    assert paths(pub_cc) <= leaves and paths(pub_py) <= leaves
    for side in ("py", "cpp"):
        s = json.loads((res[side].run / "summary.json").read_text())
        assert s["identity"]["holds"] and s["counters"]["replied"] >= 1 and s["writeback"]["failed"] == 0, s
        assert s["threads"] == FIXED_THREADS, (side, s["threads"])          # every thread of each ended within the stop's bounds
    for name in ("wheelbase", "source", "start"):
        a = [{k: v for k, v in r.items() if k != "t_mono"} for r in map(json.loads, (res["py"].run / "bridge.jsonl").read_text().splitlines())
             if r["event"] == name]
        b = [{k: v for k, v in r.items() if k != "t_mono"} for r in map(json.loads, (res["cpp"].run / "bridge.jsonl").read_text().splitlines())
             if r["event"] == name]
        assert a == b, name
    srcs = [json.loads((res[s].run / "source.json").read_text()) for s in ("py", "cpp")]
    assert srcs[0]["mode"] == srcs[1]["mode"] == "broker" and srcs[0]["buffer_size"] == srcs[1]["buffer_size"] == 1000


def test_t3_the_age_is_the_datapoints_own_timestamp_nanoseconds_included(cpp, gen, C, broker, tmp_path):
    """The age source is the datapoint's timestamp as the databroker served it (seconds and nanoseconds), not the receipt:
    the fake serves instants 2 to 3 s back with a nanosecond part of 0.9 s, and each bridge's frames carry the age the
    monitor's own clock gives for them (tolerance 300 ms: a nanosecond part dropped is 900 ms out)."""
    global BROKER
    BROKER = broker
    py = grpc_python()
    notes = [{p: [v, [3 * 10 ** 9]] for p, v in zip(C.SLOT_PATHS[:4], (5.0, 0.0, 0.0, 0.0))}]
    l_mm = vehicle(C, nominal(C))["wheelbase_mm"]
    types_ = dict(zip(C.SLOT_PATHS, C.SLOT_DATATYPES), **monitor_types(C))
    res = run_both(cpp, gen, tmp_path, {"types": types_, "wheelbase": l_mm, "notes": notes}, header(C), py=py, seconds="0.8")
    for side in ("py", "cpp"):
        r = res[side]
        assert r.rc == 0, (side, r.err[-1500:])
        stamps = [c["ts"] for c in r.calls if c["call"] == "Stamp"]
        assert stamps and len(set(s % 10 ** 9 for s in stamps)) == 1 and stamps[0] % 10 ** 9 == 900_000_000
        ages = [(int.from_bytes(f[57:59], "little"), (t - stamps[0]) // 1_000_000) for t, f in r.frames if int.from_bytes(f[57:59], "little")]
        assert ages, (side, "no frame carried an age")
        for got, want in ages:
            assert abs(got - want) <= 300, (side, got, want)


def test_t3_a_float_and_a_double_monitor_leaf_are_published_in_the_served_type(cpp, gen, C, broker, tmp_path):
    """The write-back publishes each leaf as the databroker's datatype says: with two leaves served as float and double the
    first record's PublishValue requests are the reference's byte for byte (a float is not written as a double)."""
    global BROKER
    BROKER = broker
    py = grpc_python()
    paths = vb.writeback_paths(C)
    types_ = dict(zip(C.SLOT_PATHS, C.SLOT_DATATYPES), **monitor_types(C))
    types_[paths["Packed"]], types_[paths["Replied"]] = "float", "double"
    notes = [{p: [v, time.time_ns()] for p, v in zip(C.SLOT_PATHS[:4], (5.0, 0.0, 0.0, 0.0))}]
    res = run_both(cpp, gen, tmp_path, {"types": types_, "wheelbase": vehicle(C, nominal(C))["wheelbase_mm"], "notes": notes},
                   header(C), py=py, seconds=T3_SECONDS)
    for side in ("py", "cpp"):
        assert res[side].rc == 0, (side, res[side].err[-1500:])
    pub = {s: [c["bytes"] for c in res[s].calls if c["call"] == "PublishValue"] for s in ("py", "cpp")}
    assert len(pub["py"]) >= 8 and len(pub["cpp"]) >= 8 and pub["cpp"][:8] == pub["py"][:8]


# The connect record's eight leaves (Verdict, Reason and LastSeq are None until a reply), each served in a datatype of its
# own, so every typed_value case the write-back can write is one leaf's: signed (int8, int16, int32: int32), int64, unsigned
# (uint16: uint32), uint64, float, double, boolean.
SERVED_AS = {"Packed": "int8", "Replied": "int16", "Accepted": "int32", "Rejected": "int64", "Dropped": "uint16",
             "LostOnReconnect": "uint64", "Reconnects": "float", "IsConnected": "boolean"}
CASE_OF = {"Packed": {"int32"}, "Replied": {"int32"}, "Accepted": {"int32"}, "Rejected": {"int64"}, "Dropped": {"uint32"},
           "LostOnReconnect": {"uint64"}, "Reconnects": {"float"}, "IsConnected": {"bool"}}
REPLY_LEAVES = ("Verdict", "Reason", "LastSeq")          # None until a reply: published from the first replied record on


def test_t3_every_write_back_leaf_is_published_in_the_typed_value_case_of_its_served_type(cpp, gen, C, broker, tmp_path):
    """The write-back calls equal, per typed_value case: the fake databroker records the case of each PublishValue
    request. The connect record's eight leaves, served as int8, int16, int32, int64, uint16, uint64, float and boolean, are
    published by both bridges in the case of their served type (an int32 leaf written as an int64, which a real databroker
    refuses, differs here). Verdict, Reason and LastSeq (served as double) come with a reply: each side publishes each at
    least once, in one case, the two sides' the same. Neither side is held to how many records it got through: that is
    timing."""
    global BROKER
    BROKER = broker
    py = grpc_python()
    paths = vb.writeback_paths(C)
    types_ = dict(zip(C.SLOT_PATHS, C.SLOT_DATATYPES), **monitor_types(C))
    types_.update({paths[leaf]: dt for leaf, dt in SERVED_AS.items()})
    types_[paths["LastSeq"]] = "double"
    notes = [{p: [v, time.time_ns()] for p, v in zip(C.SLOT_PATHS[:4], (5.0, 0.0, 0.0, 0.0))}]
    res = run_both(cpp, gen, tmp_path, {"types": types_, "wheelbase": vehicle(C, nominal(C))["wheelbase_mm"], "notes": notes},
                   header(C), py=py, seconds=T3_SECONDS)
    cases = {}
    for side in ("py", "cpp"):
        assert res[side].rc == 0, (side, res[side].err[-1500:])
        cases[side] = {}
        for c in res[side].calls:
            if c["call"] == "Published":
                cases[side].setdefault(c["path"], set()).add(c["case"])
    for side in ("py", "cpp"):
        assert {leaf: cases[side].get(paths[leaf]) for leaf in SERVED_AS} == CASE_OF, side
        for leaf in REPLY_LEAVES:
            assert len(cases[side].get(paths[leaf]) or ()) == 1, (side, leaf, cases[side].get(paths[leaf]))
    assert {leaf: cases["cpp"][paths[leaf]] for leaf in REPLY_LEAVES} == {leaf: cases["py"][paths[leaf]] for leaf in REPLY_LEAVES}
    assert cases["py"][paths["LastSeq"]] == {"double"}
    assert set(cases["cpp"]) == set(cases["py"]) == set(paths.values())


@pytest.mark.parametrize("cfg_change, why", [
    ({"wheelbase": 1}, "the databroker serves Vehicle.Chassis.Wheelbase = 1, not the profile's L"),
    ({"slot_type": "double"}, "the databroker's catalogue is not the contract's"),
])
def test_t3_the_wheelbase_and_datatype_refusals_are_the_references(cpp, gen, C, broker, tmp_path, cfg_change, why):
    global BROKER
    BROKER = broker
    py = grpc_python()
    types_ = dict(zip(C.SLOT_PATHS, C.SLOT_DATATYPES), **monitor_types(C))
    if "slot_type" in cfg_change:
        types_[C.SLOT_PATHS[0]] = cfg_change["slot_type"]
    cfg = {"types": types_, "wheelbase": cfg_change.get("wheelbase", vehicle(C, nominal(C))["wheelbase_mm"]), "notes": []}
    res = run_both(cpp, gen, tmp_path, cfg, header(C), py=py)
    assert res["py"].rc == res["cpp"].rc == 2
    assert res["cpp"].err == res["py"].err and why in res["cpp"].err
    assert not (res["cpp"].run).exists() and not (res["py"].run).exists()


# ======================================================================== the command line's refusals

def cli(side, cpp, argv, env=None, cwd=None):
    e = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", **(env or {}))
    head = [str(cpp[BINARY])] if side == "cpp" else [grpc_python(), "-B", str(BRIDGE_DIR / "bridge_sources.py")]
    return subprocess.run(head + argv, capture_output=True, text=True, timeout=60, env=e, cwd=cwd)


def test_the_cpp_bridge_refuses_can_and_replay_with_exit_2_and_its_fixed_text(cpp, gen, C, tmp_path):
    for mode in ("can", "replay"):
        h = tmp_path / ("%s.json" % mode)
        h.write_text(json.dumps(header(C, bridge_mode=mode)), encoding="utf-8")
        r = cli("cpp", cpp, ["run", "--port", "7160", "--header", str(h), "--gen", str(gen), "--out", str(tmp_path / mode)])
        assert (r.returncode, r.stdout) == (2, "")
        assert r.stderr == "bridge_sources: refused to start: " + REFUSE_CAN % mode + "\n"
        assert not (tmp_path / mode).exists()


@pytest.mark.parametrize("case", ["item-flags-with-header", "no-items", "missing-key", "bad-profile", "must-exist-other-lock",
                                  "must-exist-missing", "lock-dev-null", "dbc-in-broker", "script-unreadable", "script-bad",
                                  "out-not-empty", "demo-odd-one-value", "demo-odd-not-a-number", "demo-odd-empty", "demo-odd-inf",
                                  "demo-odd-past-the-clock", "header-empty-with-items",
                                  "header-empty-alone", "out-empty", "name-empty"])
def test_the_command_lines_refusals_are_the_references_word_for_word(cpp, gen, C, broker, tmp_path, case):
    """Each refusal on stdout, stderr and exit status equal. An empty --header, --out or --name is absent, as the reference's
    `if a.header`, `if out` and `name or "bridge"` read it: the item flags are then the run items, and the run directory is
    <SDV_RUNS>/<day>-<name or bridge> (made non-empty here, for both days around the run, so that both refuse it there). Both
    run from a non-empty working directory, which an empty --out taken as given would name."""
    h = tmp_path / "h.json"
    h.write_text(json.dumps(header(C)), encoding="utf-8")
    lock = tmp_path / "s.lock"
    out = tmp_path / "out"
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    (cwd / "x").write_text("", encoding="ascii")
    target = "127.0.0.1:9"                     # refused before the databroker is asked: nothing listens there
    if case in ("must-exist-other-lock", "must-exist-missing", "lock-dev-null", "out-not-empty", "out-empty", "name-empty"):
        fb = broker({"types": dict(zip(C.SLOT_PATHS, C.SLOT_DATATYPES), **monitor_types(C)), "wheelbase": None, "notes": []})
        target = "127.0.0.1:%d" % fb.port      # past open_source: both bridges ask a fake databroker first
    base = ["run", "--port", "7160", "--gen", str(gen), "--out", str(out), "--broker", target]
    env = {"SDV_SCENARIO_LOCK_MUST_EXIST": "0"}
    items = ["--mode", "broker", "--profile", str(nominal(C)), "--profile-source", "scenario", "--vehicle", "v", "--wheelbase-mm",
             str(vehicle(C, nominal(C))["wheelbase_mm"])]
    if case == "item-flags-with-header":
        argv = base + ["--header", str(h), "--profile", "1", "--lock", str(lock)]
    elif case == "no-items":
        argv = base + ["--mode", "broker", "--lock", str(lock)]
    elif case == "missing-key":
        h.write_text(json.dumps({"bridge_mode": "broker"}), encoding="utf-8")
        argv = base + ["--header", str(h), "--lock", str(lock)]
    elif case == "bad-profile":
        h.write_text(json.dumps(header(C, profile_id=0)), encoding="utf-8")
        argv = base + ["--header", str(h), "--lock", str(lock)]
    elif case == "must-exist-other-lock":
        argv = base + ["--header", str(h), "--lock", str(lock)]
        env["SDV_SCENARIO_LOCK_MUST_EXIST"] = "1"
    elif case == "must-exist-missing":
        argv = base + ["--header", str(h)]
        env["SDV_SCENARIO_LOCK_MUST_EXIST"] = "1"
        if Path(vb.DEFAULT_LOCK).exists():
            pytest.skip("this host has the designated lock file: the missing-file refusal cannot be shown here")
    elif case == "lock-dev-null":
        argv = base + ["--header", str(h), "--lock", "/dev/null"]
    elif case == "dbc-in-broker":
        argv = base + ["--header", str(h), "--lock", str(lock), "--dbc", "x.dbc"]
    elif case == "script-unreadable":
        argv = base + ["--header", str(h), "--lock", str(lock), "--script", str(tmp_path / "missing.json")]
    elif case == "script-bad":
        (tmp_path / "s.json").write_text(json.dumps({"format": 1, "steps": [{"at_ns": -1, "call": "end"}]}), encoding="utf-8")
        argv = base + ["--header", str(h), "--lock", str(lock), "--script", str(tmp_path / "s.json")]
    elif case == "out-not-empty":
        out.mkdir()
        (out / "x").write_text("", encoding="ascii")
        argv = base + ["--header", str(h), "--lock", str(lock)]
    elif case == "demo-odd-one-value":
        argv = base + items + ["--demo-odd", "5", "--lock", str(lock)]
    elif case == "demo-odd-not-a-number":
        argv = base + items + ["--demo-odd", "a,1", "--lock", str(lock)]
    elif case in ("demo-odd-empty", "demo-odd-inf", "demo-odd-past-the-clock"):
        window = {"demo-odd-empty": "", "demo-odd-inf": "inf,1", "demo-odd-past-the-clock": "9223372037,1"}[case]
        items[3] = str(demo_pid(C)) if "--profile" == items[2] else items[3]
        argv = base + items + ["--demo-odd", window, "--lock", str(lock)]
    elif case == "header-empty-with-items":          # the items are the run's: refused later, at broker mode's --dbc
        argv = base + ["--header", ""] + items + ["--lock", str(lock), "--dbc", "x.dbc"]
    elif case == "header-empty-alone":
        argv = base + ["--header", "", "--lock", str(lock)]
    else:                                            # out-empty, name-empty: the run directory under SDV_RUNS
        runs = tmp_path / "runs"
        today = datetime.date.today()
        for day in (today, today + datetime.timedelta(days=1)):
            for name in ("bridge", ""):          # <day>- too: a binary taking the empty name as given refuses, not runs
                d = runs / ("%s-%s" % (day.strftime("%Y%m%d"), name))
                d.mkdir(parents=True)
                (d / "x").write_text("", encoding="ascii")
        env["SDV_RUNS"] = str(runs)
        where = ["--out", ""] if case == "out-empty" else ["--name", ""]
        argv = ["run", "--port", "7160", "--gen", str(gen), "--broker", target] + where + ["--header", str(h), "--lock", str(lock)]
    rp, rc = cli("py", cpp, argv, env, cwd), cli("cpp", cpp, argv, env, cwd)
    assert (rc.returncode, rc.stdout, rc.stderr) == (rp.returncode, rp.stdout, rp.stderr), case
    assert rc.returncode == 2
    if case.startswith("demo-odd"):
        assert not out.exists() and ("start_s" if case in ("demo-odd-inf", "demo-odd-past-the-clock") else "") in rc.stderr, rc.stderr


@pytest.mark.parametrize("address", ["nohost", ":55555", "h:", "h:x", "h:5x", "", "127.0.0.1:70000"])
def test_a_broker_address_that_is_not_host_port_is_refused_and_creates_nothing(cpp, gen, C, tmp_path, address):
    """The reference's words for each shape. A port past 65535 is refused by each side's gRPC in words of its own."""
    h = tmp_path / "h.json"
    h.write_text(json.dumps(header(C)), encoding="utf-8")
    got = {}
    for side in ("py", "cpp"):
        r = cli(side, cpp, ["run", "--port", "9", "--header", str(h), "--gen", str(gen), "--out", str(tmp_path / side), "--broker",
                            address, "--lock", str(tmp_path / "l"), "--seconds", "1"], {"SDV_SCENARIO_LOCK_MUST_EXIST": "0"}, tmp_path)
        assert r.returncode == 2 and not (tmp_path / side).exists(), (side, r)
        got[side] = (r.stdout, r.stderr)
    assert got["cpp"] == got["py"] or address.endswith(":70000"), got


@pytest.mark.parametrize("argv", [[], ["check", "--bogus"], ["run"], ["run", "--port", "7160", "--bogus"],
                                  ["run", "--port", "7160", "--name", "a", "--out", "/tmp/x"],
                                  ["run", "--port", "7160", "--out", "/tmp/x", "--name", "a"]])
def test_a_usage_error_exits_2_with_the_references_last_line(cpp, argv):
    """argparse's usage block is the reference's own and not copied; its exit status (2) and the reason on its error line (the
    program's name apart) are."""
    rp, rc = cli("py", cpp, argv), cli("cpp", cpp, argv)
    assert rp.returncode == rc.returncode == 2 and rc.stdout == rp.stdout == ""
    why = lambda r: r.stderr.splitlines()[-1].partition(": error: ")[2]  # noqa: E731
    assert why(rc) == why(rp) != ""


def test_a_run_directory_reached_through_a_link_into_the_recordings_is_refused(cpp, gen, C, broker, tmp_path):
    """--out names a link that ends inside ~/sdv-recordings: the real path is what counts, in both."""
    home = tmp_path / "home"
    (home / "sdv-recordings").mkdir(parents=True)
    (tmp_path / "way").symlink_to(home / "sdv-recordings")
    (tmp_path / "h.json").write_text(json.dumps(header(C)), encoding="utf-8")
    argv = ["run", "--port", "7160", "--header", str(tmp_path / "h.json"), "--broker", "127.0.0.1:%d" % broker(_c_cfg(C)).port,
            "--lock", str(tmp_path / "s.lock"),
            "--gen", str(gen), "--out", str(tmp_path / "way" / "new")]
    got = [cli(side, cpp, argv, {"SDV_SCENARIO_LOCK_MUST_EXIST": "0", "HOME": str(home)}) for side in ("py", "cpp")]
    assert [(r.returncode, r.stdout, r.stderr) for r in got[1:]] == [(got[0].returncode, got[0].stdout, got[0].stderr)]
    assert got[1].returncode == 2 and " is inside ~/sdv-recordings" in got[1].stderr, got[1].stderr
    assert list((home / "sdv-recordings").iterdir()) == []


@pytest.mark.parametrize("where", ["recordings", "app"])
def test_a_run_directory_inside_the_recordings_or_the_repo_is_refused(cpp, gen, C, broker, tmp_path, where):
    """--out inside ~/sdv-recordings is refused as the reference refuses it; inside the image's tree (/app, the C++ bridge's
    repo) with the same text but for the root's name. Refused before anything is created."""
    h = tmp_path / "h.json"
    h.write_text(json.dumps(header(C)), encoding="utf-8")
    out = "~/sdv-recordings/cppb-refused-run" if where == "recordings" else "/app/cppb-refused-run"
    fb = broker({"types": dict(zip(C.SLOT_PATHS, C.SLOT_DATATYPES), **monitor_types(C)), "wheelbase": None, "notes": []})
    argv = ["run", "--port", "7160", "--header", str(h), "--broker", "127.0.0.1:%d" % fb.port, "--lock", str(tmp_path / "s.lock"),
            "--gen", str(gen), "--out", out]
    env = {"SDV_SCENARIO_LOCK_MUST_EXIST": "0", "HOME": str(tmp_path / "home")}
    rc = cli("cpp", cpp, argv, env)
    assert (rc.returncode, rc.stdout) == (2, "")
    root = "~/sdv-recordings" if where == "recordings" else "the repo"
    d = os.path.join(env["HOME"], out[2:]) if where == "recordings" else out
    assert rc.stderr == "bridge_sources: refused: the run directory %s is inside %s\n" % (d, root)
    if where == "recordings":
        rp = cli("py", cpp, argv, env)
        assert (rp.returncode, rp.stdout, rp.stderr) == (rc.returncode, rc.stdout, rc.stderr)
    assert not Path(d).exists()


def test_check_prints_the_contract_and_the_writeback_paths_as_the_reference_does(cpp, gen, C):
    r = cli("cpp", cpp, ["check", "--gen", str(gen)])
    assert r.returncode == 0, r.stderr
    rec = json.loads(r.stdout)
    assert rec["contract"] == {"digest": "0x%08X" % C.CATALOG_DIGEST, "sha256": vb.contract_sha256(C),
                               "slot_paths": list(C.SLOT_PATHS)}
    assert rec["writeback_paths"] == sorted(vb.writeback_paths(C).values())
    assert rec["impl"] == "cpp" and re.fullmatch(r"[0-9a-f]{64}", rec["sources_sha256"])
    bad = cli("cpp", cpp, ["check", "--gen", str(gen), "--dbc", "x.dbc"])
    assert bad.returncode == 2 and bad.stderr == "bridge_sources: check: " + REFUSE_CAN % "can" + "\n"


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGINT])
def test_a_signal_ends_a_cpp_run_with_its_drain_summary_and_source_json(cpp, gen, C, broker, tmp_path, sig):
    fb = broker({"types": dict(zip(C.SLOT_PATHS, C.SLOT_DATATYPES), **monitor_types(C)), "wheelbase": None,
                 "notes": [{p: [5.0, time.time_ns()] for p in C.SLOT_PATHS[:1]}]})
    mon = Monitor()
    h = tmp_path / "h.json"
    h.write_text(json.dumps(header(C)), encoding="utf-8")
    argv = bridge_argv("cpp", cpp, gen, mon.port, h, tmp_path / "run", tmp_path / "s.lock", fb.port)
    p = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                         env=dict(os.environ, SDV_SCENARIO_LOCK_MUST_EXIST="0"))
    try:
        end = time.monotonic() + 10
        while time.monotonic() < end and not (tmp_path / "run" / "replies.jsonl").exists():
            time.sleep(0.05)
        time.sleep(0.4)
        p.send_signal(sig)
        out, err = p.communicate(timeout=10)
    finally:
        mon.stop.set()
        if p.poll() is None:
            p.kill()
    assert p.returncode == 0, err
    assert "bridge_sources: " + bs.WHEELBASE_NOTE in err
    s = json.loads((tmp_path / "run" / "summary.json").read_text())
    assert s["identity"]["holds"] and s["fatal"] is None and s["in_flight"] == {"outstanding": None, "queued": None}
    assert s["threads"] == FIXED_THREADS, s["threads"]                   # the subscription's Read was cancelled, its thread ended
    assert json.loads((tmp_path / "run" / "source.json").read_text())["mode"] == "broker"
    ev = [json.loads(ln)["event"] for ln in (tmp_path / "run" / "bridge.jsonl").read_text().splitlines()]
    assert ev[:3] == ["wheelbase", "source", "start"] and "signal" in ev and ev[-1] == "stop"
    logged = [json.loads(ln) for ln in (tmp_path / "run" / "bridge.jsonl").read_text().splitlines()]
    assert [r["signal"] for r in logged if r["event"] == "signal"] == [sig.name]          # the signal's own name
    assert json.loads(out.splitlines()[-1])["identity"]["holds"]


def test_a_stop_drains_the_outstanding_frame_before_it_closes(cpp, gen, C, broker, tmp_path):
    """A monitor that answers each frame after 300 ms keeps one outstanding; the stop (SIGTERM) comes 150 ms after a frame
    reached it, so a later tick's frame (ticks every 100 ms) is queued behind the outstanding one, whatever the tick's phase.
    The drain waits for the reply and sends the queued frame, which the monitor receives and answers: nothing is dropped at
    the close (vss_claim_bridge.py, Bridge._drain)."""
    fb = broker({"types": dict(zip(C.SLOT_PATHS, C.SLOT_DATATYPES), **monitor_types(C)), "wheelbase": None,
                 "notes": [{p: [5.0, time.time_ns()] for p in C.SLOT_PATHS[:1]}]})
    mon = Monitor(delay=0.3)
    h = tmp_path / "h.json"
    h.write_text(json.dumps(header(C)), encoding="utf-8")
    argv = bridge_argv("cpp", cpp, gen, mon.port, h, tmp_path / "run", tmp_path / "s.lock", fb.port)
    p = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                         env=dict(os.environ, SDV_SCENARIO_LOCK_MUST_EXIST="0"))
    try:
        end = time.monotonic() + 15
        while time.monotonic() < end and len(mon.frames) < 2:
            time.sleep(0.01)
        n0 = len(mon.frames)
        time.sleep(0.15)
        at_stop = len(mon.frames)
        p.send_signal(signal.SIGTERM)
        _out, err = p.communicate(timeout=30)
    finally:
        mon.stop.set()
        if p.poll() is None:
            p.kill()
    assert p.returncode == 0, err
    assert n0 >= 2 and at_stop == n0          # the stop fell inside the outstanding frame's 300 ms, not at a reply
    s = json.loads((tmp_path / "run" / "summary.json").read_text())
    assert s["counters"]["lost_on_reconnect"] == 0 and s["counters"]["reply_timeouts"] == 0, s
    assert s["in_flight"] == {"outstanding": None, "queued": None}
    # the frame queued behind the outstanding one at the stop is sent by the drain, not dropped at the close
    recs = [json.loads(ln) for ln in (tmp_path / "run" / "bridge.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [r for r in recs if "dropped" in r.values() and r.get("why") == "stop"] == [], recs[-6:]
    assert len(mon.frames) == at_stop + 1 and s["counters"]["replied"] == len(mon.frames), (at_stop, len(mon.frames), s["counters"])


def test_a_stale_contract_json_is_refused(cpp, gen, tmp_path):
    """The JSON beside vss_contract.py carries the sha256 of the file it was made from: another vss_contract.py is refused."""
    g = tmp_path / "gen"
    shutil.copytree(gen, g)
    with open(g / "vss_contract.py", "a", encoding="utf-8") as f:
        f.write("# changed after the JSON was written\n")
    r = subprocess.run([str(cpp[BINARY]), "check", "--gen", str(g)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 1 and "is not the JSON of the vss_contract.py beside it (a stale JSON)" in r.stderr, r.stderr


def test_a_contract_json_whose_digest_is_not_of_its_slot_uids_is_refused(cpp, gen, C, tmp_path):
    """Both files edited by hand, the JSON's source digest right again: the digest of the catalogue still has to be FNV-1 32
    of the five slot ids, as the reference's loader holds it."""
    g = tmp_path / "gen"
    shutil.copytree(gen, g)
    other = C.CATALOG_DIGEST ^ 1
    doc = json.loads((g / "vss_contract.json").read_text(encoding="ascii"))
    doc["module"]["CATALOG_DIGEST"] = other
    (g / "vss_contract.json").write_text(json.dumps(doc), encoding="ascii")
    r = subprocess.run([str(cpp[BINARY]), "check", "--gen", str(g)], capture_output=True, text=True, timeout=60)
    assert (r.returncode, r.stdout) == (1, "") and r.stderr.startswith("bridge_sources: check: "), r.stderr
    assert "CATALOG_DIGEST is not FNV-1 32 of its SLOT_UIDS" in r.stderr, r.stderr


def test_a_contract_json_with_a_key_that_is_no_number_is_refused_not_aborted(cpp, gen, C, tmp_path):
    """A vss_contract.json not written by contract_json.py (its source digest right, an ATTRIBUTION_SPREAD_MS key that is
    no integer) is refused as a contract error: check exits 1 and run exits 2, each with one line, never an abort."""
    g = tmp_path / "gen"
    shutil.copytree(gen, g)
    doc = json.loads((g / "vss_contract.json").read_text(encoding="ascii"))
    doc["module"]["ATTRIBUTION_SPREAD_MS"] = dict(doc["module"]["ATTRIBUTION_SPREAD_MS"], x=1)
    (g / "vss_contract.json").write_text(json.dumps(doc), encoding="ascii")
    why = "ATTRIBUTION_SPREAD_MS has a key that is not an integer: 'x'"
    r = subprocess.run([str(cpp[BINARY]), "check", "--gen", str(g)], capture_output=True, text=True, timeout=60)
    assert (r.returncode, r.stdout) == (1, "") and r.stderr.startswith("bridge_sources: check: ") and why in r.stderr, r.stderr
    h = tmp_path / "h.json"
    h.write_text(json.dumps(header(C)), encoding="utf-8")
    r = subprocess.run([str(cpp[BINARY]), "run", "--port", "9", "--header", str(h), "--gen", str(g), "--out", str(tmp_path / "run")],
                       capture_output=True, text=True, timeout=60, env=dict(os.environ, SDV_SCENARIO_LOCK_MUST_EXIST="0"))
    assert (r.returncode, r.stdout) == (2, "") and r.stderr.startswith("bridge_sources: ") and why in r.stderr, r.stderr
    assert r.stderr.count("\n") == 1 and not (tmp_path / "run").exists()


# ======================================================================== the deployed claim loop beside the reference
# Tier 2 drives the two cores through the same calls on one schedule; the binary's own loop (main.cpp's Run: the tick, the
# waits, the timeouts, the drain, the script runner, the stop) is held here: sdv-claim-bridge and bridge_sources.py run as
# processes side by side against one fake databroker and one monitor, and what each run writes is compared (times masked
# by key name). Counts that depend on the scheduler are compared within a small bound, never as a figure.

TIMES = ("t_mono", "t_wall", "due_ns", "done_ns", "origin_ns")


class SilentMonitor(threading.Thread):
    """A monitor on loopback that takes every frame and never answers."""

    def __init__(self):
        super().__init__(daemon=True)
        self.srv = socket.socket()
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(8)
        self.port = self.srv.getsockname()[1]
        self.stop = threading.Event()
        self.conns = []
        self.start()

    def run(self):
        self.srv.settimeout(0.1)
        while not self.stop.is_set():
            try:
                c, _ = self.srv.accept()
            except OSError:
                continue
            self.conns.append(c)


def closed_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def side_by_side(cpp, gen, C, broker, tmp_path, port, *extra, seconds="2", stamp=None):
    """Both bridges, one after the other, each against a fresh fake databroker serving one update of the four values, stamped
    just before the bridge starts, or as `stamp` says."""
    py = grpc_python()
    res = {}
    types_ = dict(zip(C.SLOT_PATHS, C.SLOT_DATATYPES), **monitor_types(C))
    for side in ("py", "cpp"):
        notes = [{p: [v, stamp or time.time_ns()] for p, v in zip(C.SLOT_PATHS[:4], (5.0, 0.0, 0.0, 0.0))}]
        fb = broker({"types": types_, "wheelbase": vehicle(C, nominal(C))["wheelbase_mm"], "notes": notes})
        d = tmp_path / side
        d.mkdir()
        h = d / "header.json"
        h.write_text(json.dumps(header(C)), encoding="utf-8")
        argv = bridge_argv(side, cpp, gen, port, h, d / "run", d / "s.lock", fb.port, "--seconds", seconds, *extra)
        if side == "py":
            argv[0] = py
        r = subprocess.run(argv, capture_output=True, text=True, timeout=120,
                           env=dict(os.environ, SDV_SCENARIO_LOCK_MUST_EXIST="0", PYTHONDONTWRITEBYTECODE="1"))
        log = d / "run" / "bridge.jsonl"
        res[side] = types.SimpleNamespace(
            rc=r.returncode, out=r.stdout, err=r.stderr, calls=calls(fb.log),
            ev=[json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()] if log.exists() else [],
            s=json.loads((d / "run" / "summary.json").read_text(encoding="utf-8")) if (d / "run" / "summary.json").exists() else None)
    for side in res:
        assert res[side].s is not None, (side, res[side].rc, res[side].err[-1500:])
    return res


def untimed(recs, names):
    return [{k: v for k, v in r.items() if k not in TIMES} for r in recs if r["event"] in names]


def test_a_script_played_through_the_binary_gives_the_references_records(cpp, gen, C, broker, tmp_path):
    """--script through both bridges: the script, script-origin, script-step, pause, resume and inject records event for
    event, summary.script equal but its origin, the run ended by the script's end, the tick paused between its steps. The
    steps start 3 s after the origin, the first held update's datapoint timestamp, which the databroker takes as it serves the
    update: however long a bridge needs to start, it is running when the first step falls due."""
    mon = Monitor()
    script = tmp_path / "script.json"
    script.write_text(json.dumps({"format": 1, "steps": [
        {"at_ns": 3000 * MS, "call": "pause_tick"}, {"at_ns": 3500 * MS, "call": "resume_tick"},
        {"at_ns": 3700 * MS, "call": "inject", "mode": "nan", "frames": 1},
        {"at_ns": 3900 * MS, "call": "pause_intake"}, {"at_ns": 4100 * MS, "call": "resume_intake"},
        {"at_ns": 4500 * MS, "call": "end"}]}), encoding="utf-8")
    try:
        res = side_by_side(cpp, gen, C, broker, tmp_path, mon.port, "--script", str(script), seconds="20", stamp="served")
    finally:
        mon.stop.set()
    names = ("script", "script-origin", "script-step", "pause", "resume", "inject", "script-failed", "signal")
    assert res["py"].rc == res["cpp"].rc == 0, (res["py"].err[-800:], res["cpp"].err[-800:])
    assert untimed(res["cpp"].ev, names) == untimed(res["py"].ev, names)
    sp, sc = dict(res["py"].s["script"]), dict(res["cpp"].s["script"])
    sp.pop("origin_ns")
    sc.pop("origin_ns")
    assert sc == sp and sc["ended_run"] is True and sc["done"] == 6
    for side in res:
        assert res[side].s["counters"]["ticks_paused"] >= 2, side            # the 500 ms pause holds about five ticks
    assert set(json.loads(res["cpp"].out.splitlines()[-1])) == set(json.loads(res["py"].out.splitlines()[-1]))


def test_writeback_off_publishes_nothing_in_either_bridge(cpp, gen, C, broker, tmp_path):
    mon = Monitor()
    try:
        res = side_by_side(cpp, gen, C, broker, tmp_path, mon.port, "--writeback", "off", seconds="1")
    finally:
        mon.stop.set()
    for side in res:
        assert res[side].rc == 0, (side, res[side].err[-800:])
        assert [c for c in res[side].calls if c["call"] == "PublishValue"] == [], side
        assert res[side].s["writeback"] is None, side
    assert untimed(res["cpp"].ev, ("source",)) == untimed(res["py"].ev, ("source",))
    assert untimed(res["cpp"].ev, ("source",))[0]["writeback"] is False
    ends = [(tmp_path / side / "run" / "summary.json").read_bytes()[-2:] for side in ("py", "cpp")]
    assert ends == [b"}\n"] * 2, ends


def test_a_monitor_that_never_answers_times_out_and_reconnects_in_both(cpp, gen, C, broker, tmp_path):
    mon = SilentMonitor()
    try:
        res = side_by_side(cpp, gen, C, broker, tmp_path, mon.port, seconds="2.2")
    finally:
        mon.stop.set()
    for side in res:
        c = res[side].s["counters"]
        assert c["reply_timeouts"] >= 2 and c["lost_on_reconnect"] >= 2 and res[side].s["identity"]["holds"], (side, c)
    why = {side: sorted({r["why"] for r in res[side].ev if r["event"] == "closed"}) for side in res}
    assert why["cpp"] == why["py"] and "reply-timeout" in why["cpp"]
    assert abs(res["py"].s["counters"]["reply_timeouts"] - res["cpp"].s["counters"]["reply_timeouts"]) <= 1


def test_no_monitor_gives_the_references_backoff_series(cpp, gen, C, broker, tmp_path):
    """Nothing listens: each bridge's connect-failed records carry the backoff 100, 200, 400, 800, 1600, then 2000 ms."""
    res = side_by_side(cpp, gen, C, broker, tmp_path, closed_port(), seconds="4.5")
    bo = {side: [(r["error"], r["backoff_ms"]) for r in res[side].ev if r["event"] == "connect-failed"] for side in res}
    n = min(len(bo["py"]), len(bo["cpp"]))
    assert n >= 5 and bo["cpp"][:n] == bo["py"][:n]
    assert [b for _e, b in bo["cpp"][:6]] == [100, 200, 400, 800, 1600, 2000][:min(6, n)]
    assert abs(len(bo["py"]) - len(bo["cpp"])) <= 1
    assert res["py"].rc == res["cpp"].rc


def test_the_binary_ticks_every_100_ms_as_the_reference(cpp, gen, C, broker, tmp_path):
    """A 3 s run ticks about 30 times in each (the design period, TICK_NS): the two counts within 3 of each other."""
    mon = Monitor()
    try:
        res = side_by_side(cpp, gen, C, broker, tmp_path, mon.port, seconds="3")
    finally:
        mon.stop.set()
    tp, tc = res["py"].s["counters"]["ticks"], res["cpp"].s["counters"]["ticks"]
    assert abs(tp - tc) <= 3 and tc >= 25, (tp, tc)


# ======================================================================== the deployed binary's failure paths beside the reference

def start_side(side, cpp, gen, C, d, port, broker_port, *extra):
    """One bridge started as a process on the nominal header, in its own new directory d, and not waited for."""
    d.mkdir()
    h = d / "header.json"
    h.write_text(json.dumps(header(C)), encoding="utf-8")
    argv = bridge_argv(side, cpp, gen, port, h, d / "run", d / "s.lock", broker_port, *extra)
    if side == "py":
        argv[0] = grpc_python()
    return subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                            env=dict(os.environ, SDV_SCENARIO_LOCK_MUST_EXIST="0", PYTHONDONTWRITEBYTECODE="1"))


def finish(p, timeout):
    """(exit status, stdout, stderr); a process still there after `timeout` s is killed and fails the test."""
    try:
        out, err = p.communicate(timeout=timeout)
    finally:
        if p.poll() is None:
            p.kill()
            p.communicate()
    return p.returncode, out, err


class LockBreaker(Monitor):
    """Answers one frame, puts a directory where the bridge's scenario lock file was, and closes the connection."""

    def __init__(self, lock):
        self.lock = lock
        super().__init__()

    def serve(self, c):
        with c:
            data = c.recv(64, socket.MSG_WAITALL)
            if len(data) < 64:
                return
            self.frames.append((time.time_ns(), data))
            self.lock.unlink()
            self.lock.mkdir()
            c.sendall(data)


def test_a_fatal_run_of_the_binary_exits_1_with_the_references_fatal_text(cpp, gen, C, broker, tmp_path):
    """The lock file becomes a directory while the bridge is connected and the monitor closes: the reconnect cannot open
    the lock, which ends the run by itself (--seconds is far off). Exit status 1 in both (the stack reads it), the same
    `fatal` in summary.json, in the last stdout line, in bridge.jsonl's stop record and on stderr, the last line's source that
    of source.json, and the books balanced."""
    types_ = dict(zip(C.SLOT_PATHS, C.SLOT_DATATYPES), **monitor_types(C))
    seen = {}
    for side in ("py", "cpp"):
        d = tmp_path / side
        mon = LockBreaker(d / "s.lock")
        notes = [{p: [v, time.time_ns()] for p, v in zip(C.SLOT_PATHS[:4], (5.0, 0.0, 0.0, 0.0))}]
        fb = broker({"types": types_, "wheelbase": vehicle(C, nominal(C))["wheelbase_mm"], "notes": notes})
        try:
            rc, out, err = finish(start_side(side, cpp, gen, C, d, mon.port, fb.port, "--seconds", "40"), 30)
        finally:
            mon.stop.set()
        s = json.loads((d / "run" / "summary.json").read_text(encoding="utf-8"))
        here = lambda text, d=d: text.replace(str(d), "<d>")  # noqa: E731
        stop = json.loads((d / "run" / "bridge.jsonl").read_text(encoding="utf-8").splitlines()[-1])
        assert (stop["event"], stop["fatal"]) == ("stop", s["fatal"]), (side, stop)
        source = json.loads((d / "run" / "source.json").read_text(encoding="utf-8"))
        assert source and json.loads(out.splitlines()[-1])["source"] == source, (side, out)
        seen[side] = {"rc": rc, "err": here(err), "fatal": here(s["fatal"]), "said": here(json.loads(out.splitlines()[-1])["fatal"]),
                      "threads": s["threads"], "books": [s[k]["holds"] for k in ("identity", "ticks_identity", "seq_partition")]}
    fatal = "IsADirectoryError: [Errno 21] Is a directory: '<d>/s.lock'"
    assert seen["cpp"] == seen["py"]
    assert seen["cpp"] == {"rc": 1, "err": "vss_claim_bridge: fatal: %s\n" % fatal, "fatal": fatal, "said": fatal,
                           "threads": FIXED_THREADS, "books": [True, True, True]}


def test_a_databroker_that_never_answers_is_refused_at_the_start_checks_deadline(cpp, gen, C, tmp_path):
    """A listener that accepts and says nothing: the first start check's deadline (bridge_sources.py, BROKER_TIMEOUT_S) ends
    the start in both with exit 2 and the datatypes named, nothing created. A start with no deadline never ends: it is
    killed at three times the deadline and fails here. The gRPC error's own wording is the reference's client's; the C++
    bridge gives the code's name (bridge.hpp)."""
    silent = SilentMonitor()
    started = {}
    try:
        for side in ("py", "cpp"):
            started[side] = start_side(side, cpp, gen, C, tmp_path / side, 9, silent.port, "--seconds", "1")
        got = {side: finish(p, 3 * bs.BROKER_TIMEOUT_S) for side, p in started.items()}
    finally:
        silent.stop.set()
        for p in started.values():
            if p.poll() is None:
                p.kill()
                p.communicate()
        for c in silent.conns:
            c.close()
    assert silent.conns                                     # they did reach the listener
    said = "bridge_sources: the datatypes of %s: " % ", ".join(C.SLOT_PATHS)
    for side in ("py", "cpp"):
        rc, out, err = got[side]
        assert (rc, out) == (2, "") and err.startswith(said) and err.count("\n") == 1, (side, rc, err)
        assert sorted(x.name for x in (tmp_path / side).iterdir()) == ["header.json"], side          # no run directory, no lock
    assert got["cpp"][2] == said + "DEADLINE_EXCEEDED\n"
    assert "deadline exceeded" in got["py"][2]


def test_a_databroker_killed_mid_run_ends_the_intake_and_not_the_run(cpp, gen, C, broker, tmp_path):
    """The fake databroker is killed once a frame has reached the monitor: both bridges log intake-failed (the
    subscription's UNAVAILABLE) and then intake-ended, go on sending the values they hold, and end at --seconds with exit 0
    and the books balanced."""
    types_ = dict(zip(C.SLOT_PATHS, C.SLOT_DATATYPES), **monitor_types(C))
    for side in ("py", "cpp"):
        mon = Monitor()
        notes = [{p: [v, time.time_ns()] for p, v in zip(C.SLOT_PATHS[:4], (5.0, 0.0, 0.0, 0.0))}]
        fb = broker({"types": types_, "wheelbase": vehicle(C, nominal(C))["wheelbase_mm"], "notes": notes})
        d = tmp_path / side
        p = start_side(side, cpp, gen, C, d, mon.port, fb.port, "--seconds", "3")
        try:
            end = time.monotonic() + 30
            while time.monotonic() < end and not mon.frames and p.poll() is None:
                time.sleep(0.01)
            fb.proc.kill()
            fb.proc.wait(10)
            at_kill = len(mon.frames)
            rc, _out, err = finish(p, 30)
        finally:
            mon.stop.set()
            if p.poll() is None:
                p.kill()
                p.communicate()
        assert rc == 0 and at_kill >= 1, (side, rc, err[-1500:])
        ev = [json.loads(x) for x in (d / "run" / "bridge.jsonl").read_text(encoding="utf-8").splitlines()]
        ended = [r for r in ev if r["event"].startswith("intake-")]
        assert [r["event"] for r in ended] == ["intake-failed", "intake-ended"], (side, ended)
        assert ended[0]["error"].startswith("BrokerError: the subscription: UNAVAILABLE"), (side, ended)
        s = json.loads((d / "run" / "summary.json").read_text(encoding="utf-8"))
        assert s["fatal"] is None and [s[k]["holds"] for k in ("identity", "ticks_identity", "seq_partition")] == [True] * 3, (side, s)
        assert len(mon.frames) > at_kill + 1, side                           # the tick went on without the databroker


def test_a_publish_the_databroker_never_answers_is_failed_at_its_deadline_and_the_next_is_written(cpp, gen, C, broker, tmp_path):
    """The fake databroker holds the first PublishValue until its caller gives up: the write-back's own deadline
    (bridge_sources.py, WRITEBACK_RPC_TIMEOUT_S) ends that call in both bridges, its record is counted failed, and later
    records are written. With no deadline the write-back thread stays in the first call for the whole run."""
    global BROKER
    BROKER = broker
    types_ = dict(zip(C.SLOT_PATHS, C.SLOT_DATATYPES), **monitor_types(C))
    notes = [{p: [v, time.time_ns()] for p, v in zip(C.SLOT_PATHS[:4], (5.0, 0.0, 0.0, 0.0))}]
    res = run_both(cpp, gen, tmp_path, {"types": types_, "wheelbase": vehicle(C, nominal(C))["wheelbase_mm"], "notes": notes,
                                        "hold_first_publish": True}, header(C), py=grpc_python(),
                   seconds=str(bs.WRITEBACK_RPC_TIMEOUT_S + 2))
    for side in ("py", "cpp"):
        assert res[side].rc == 0, (side, res[side].err[-1500:])
        s = json.loads((res[side].run / "summary.json").read_text(encoding="utf-8"))
        assert s["writeback"]["failed"] == 1 and s["writeback"]["written"] >= 1, (side, s["writeback"])
        assert s["threads"] == FIXED_THREADS, (side, s["threads"])


def test_the_loaded_check_holds_the_cpp_images_sources_label_to_the_pin(bundle_kit, capsys):
    tb, kit = bundle_kit  # noqa: F811 -- the fixture's value
    pin = _cpp_pin_in_the_daemon(tb, kit)
    kit.edit_json(kit.images_file, lambda d: d.update(bridgecpp={"arm64": pin, "labels": kit.labels}))
    out = kit.root / "out"
    assert tb.bundle.main(kit.build_args(out)) == 0, capsys.readouterr().err
    tb.one_record(capsys)
    st = kit.get_state()
    st["images"][pin["id"]]["Config"] = {"Labels": dict(kit.labels, **{"sdv.cpp.sources_sha256": "4" * 64, "sdv.cpp.binary_sha256": "2" * 64})}
    kit.put_state(st)
    rc = tb.bundle.main(["verify", "--in", str(out), "--loaded", "--bridgecpp"])
    assert rc == 1 and [x for x in tb.one_record(capsys)["problems"] if x.startswith("bridgecpp: ") and "labels differ from the pin's" in x]


# ======================================================================== more behaviours of the binary

def _w_stop(at):
    return [{"at": at, "op": "stop"}, {"at": at + MS, "op": "pass"}, {"at": at + 600 * MS, "op": "pass"}]


def test_w_the_attribution_edge_a_spread_equal_to_the_profiles_is_not_attributed_one_ms_more_is(cpp, gen, C, tmp_path):
    (tmp_path / "gen").symlink_to(gen)
    pid = nominal(C)
    s = C.ATTRIBUTION_SPREAD_MS[pid]
    ev = []
    for k, spread in enumerate((s, s + 1)):
        at, src = T0 + k * TICK, SRC0 + k * TICK
        ev += [{"at": at - 1, "op": "updates", "items": [[0, 5.0, src], [2, 0.0, src - spread * MS], [3, 0.0, src]]}] + passes(at, 1, src=src)
    run_drive(cpp, {"header": header(C, pid), "port": 7160, "events": ev + _w_stop(T0 + 3 * TICK),
                    "peer": {"answers": [["reject", 26], ["reject", 26]]}}, tmp_path, "edge", C)
    reps = [json.loads(x) for x in (tmp_path / "edge" / "cpp" / "run" / "replies.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [r["attributed"] for r in reps] == [False, True]


def test_w_a_stop_in_the_backoff_never_reconnects(cpp, gen, C, tmp_path):
    (tmp_path / "gen").symlink_to(gen)
    up = {"at": T0 - 1, "op": "updates", "items": held(C, SRC0, **HONEST)}
    s = run_drive(cpp, {"header": header(C), "port": 7160, "events": [up, {"at": T0, "op": "pass", "src": SRC0}] + _w_stop(T0 + 150 * MS),
                        "peer": {"connects": ["refused", "ok"]}}, tmp_path, "stop", C)
    assert s["counters"]["connects"] == 0 and s["counters"]["drop"] == 1


def _w_broker_run(cpp, gen, C, broker, tmp_path, notes, *extra, seconds="1.5"):
    global BROKER
    BROKER = broker
    types_ = dict(zip(C.SLOT_PATHS, C.SLOT_DATATYPES), **monitor_types(C))
    res = run_both(cpp, gen, tmp_path, {"types": types_, "wheelbase": None, "notes": notes}, header(C), *extra, py=grpc_python(), seconds=seconds)
    return {k: (r, json.loads((r.run / "summary.json").read_text(encoding="utf-8")),
                json.loads((r.run / "source.json").read_text(encoding="utf-8"))) for k, r in res.items()}


def test_w_an_untimed_datapoint_is_never_held(cpp, gen, C, broker, tmp_path):
    res = _w_broker_run(cpp, gen, C, broker, tmp_path, [{p: [5.0, None] for p in C.SLOT_PATHS[:4]}])
    assert res["cpp"][2] == res["py"][2] and res["cpp"][2]["untimed"] == 4
    assert res["cpp"][1]["counters"]["packed"] == res["py"][1]["counters"]["packed"] == 0


def test_w_a_refused_publish_is_counted_failed_not_written(cpp, gen, C, broker, tmp_path, monkeypatch):
    old = "        return v2.PublishValueResponse()"
    assert FAKE_BROKER.count(old) == 1
    monkeypatch.setattr(sys.modules[__name__], "FAKE_BROKER",
                        FAKE_BROKER.replace(old, '        ctx.abort(grpc.StatusCode.PERMISSION_DENIED, "no")'))
    t = time.time_ns()
    res = _w_broker_run(cpp, gen, C, broker, tmp_path, [{p: [0.0, t] for p in C.SLOT_PATHS[:4]}])
    for k in ("py", "cpp"):
        w = res[k][1]["writeback"]
        assert w["written"] == 0 and w["failed"] >= 1, (k, w)


def test_w_the_scripts_origin_is_the_oldest_timestamp_of_the_first_batch(cpp, gen, C, broker, tmp_path):
    t = time.time_ns()
    sc = tmp_path / "s.json"
    sc.write_text(json.dumps({"format": 1, "steps": [{"at_ns": 0, "call": "end"}]}), encoding="utf-8")
    notes = [{p: [0.0, t - i * 7 * MS] for i, p in enumerate(C.SLOT_PATHS[:4])}]
    res = _w_broker_run(cpp, gen, C, broker, tmp_path, notes, "--script", str(sc), seconds="20")
    assert res["cpp"][1]["script"] == res["py"][1]["script"] and res["cpp"][1]["script"]["origin_ns"] == t - 21 * MS


def test_w_a_generation_of_another_dbc_builds_no_labels(bb, tmp_path):
    shutil.copytree(GEN, tmp_path / "g")
    m = json.loads((tmp_path / "g" / "manifest.json").read_text(encoding="utf-8"))
    assert bb.kind4_labels(tmp_path / "g")
    m["inputs"]["slice.dbc"] = "4" * 64
    (tmp_path / "g" / "manifest.json").write_text(json.dumps(m), encoding="utf-8")
    with pytest.raises(bb.BuildError, match="regenerate first"):
        bb.kind4_labels(tmp_path / "g")


def test_w_a_cached_binary_that_is_a_symlink_is_not_taken(bb, monkeypatch, tmp_path):
    monkeypatch.setattr(bb, "CACHE", tmp_path / "cache")
    monkeypatch.setattr(bb.bi, "present", lambda ref, arch, what, want_id=None: ref)
    monkeypatch.setattr(bb, "sources_sha256", lambda: "c" * 64)
    real = tmp_path / "real"
    real.write_bytes(b"x")
    link = tmp_path / "cache" / "amd64" / bb.BINARY / ("c" * 64) / bb.BINARY
    link.parent.mkdir(parents=True)
    link.symlink_to(real)

    def reached(gen):
        raise RuntimeError("took the symlink")
    monkeypatch.setattr(bb, "kind4_labels", reached)
    with pytest.raises(bb.BuildError, match="build it first"):
        bb.image("amd64", GEN)


# --- the run record's failures, the lock between two bridges, and the socket's and databroker's odd answers -----------------

def _files_at_most(n):
    """In the child: no file it writes may pass n bytes, so a write fails with EFBIG. SIGXFSZ is at its default here, which
    ends a process that does not ignore it: each bridge ignores it by itself."""
    def pre():
        signal.signal(signal.SIGXFSZ, signal.SIG_DFL)
        resource.setrlimit(resource.RLIMIT_FSIZE, (n, n))
    return pre


def _c_side(side, cpp, gen, C, d, port, broker_port, *extra, pre=None, lock=None):
    d.mkdir()
    h = d / "header.json"
    h.write_text(json.dumps(header(C)), encoding="utf-8")
    argv = bridge_argv(side, cpp, gen, port, h, d / "run", lock or d / "s.lock", broker_port, *extra)
    if side == "py":
        argv[0] = grpc_python()
    return subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, preexec_fn=pre,
                            env=dict(os.environ, SDV_SCENARIO_LOCK_MUST_EXIST="0", PYTHONDONTWRITEBYTECODE="1"))


def _c_cfg(C, **more):
    t = time.time_ns()
    return dict({"types": dict(zip(C.SLOT_PATHS, C.SLOT_DATATYPES), **monitor_types(C)), "wheelbase": vehicle(C, nominal(C))["wheelbase_mm"],
                 "notes": [{p: [v, t] for p, v in zip(C.SLOT_PATHS[:4], (5.0, 0.0, 0.0, 0.0))}]}, **more)


def _c_summary(d):
    return json.loads((d / "run" / "summary.json").read_text(encoding="utf-8"))


def test_c_a_reply_log_that_cannot_be_written_is_fatal_and_exits_1(cpp, gen, C, broker, tmp_path):
    """replies.jsonl reaches the size no file may pass: the run ends by itself (--seconds is far off) with exit 1 and the
    same fatal text in both. A bridge that goes on reports a whole run beside a torn reply log, and the stack takes it."""
    for side in ("py", "cpp"):
        mon = Monitor()
        fb = broker(_c_cfg(C))
        rc, _out, err = finish(_c_side(side, cpp, gen, C, tmp_path / side, mon.port, fb.port, "--seconds", "20", pre=_files_at_most(6000)), 40)
        mon.stop.set()
        s = _c_summary(tmp_path / side)
        assert rc == 1 and s["fatal"] == "OSError: [Errno 27] File too large", (side, rc, s["fatal"], s["counters"]["replied"])
        assert err.startswith("vss_claim_bridge: fatal: OSError: [Errno 27] File too large\n"), (side, err)
        # ended by replies.jsonl and not later, by bridge.jsonl at the same limit: that log still takes the fatal and the stop
        log = [json.loads(x) for x in (tmp_path / side / "run" / "bridge.jsonl").read_text(encoding="utf-8").splitlines()]
        assert log[-1]["event"] == "stop" and [r["error"] for r in log if r["event"] == "fatal"] == [s["fatal"]], (side, log[-1])
        # the connection was still open: its closed record names the fatal end, not a stop
        assert [r["why"] for r in log if r["event"] == "closed"] == ["fatal"], (side, log[-3:])


def test_c_a_summary_that_cannot_be_written_exits_1(cpp, gen, C, broker, tmp_path):
    for side in ("py", "cpp"):
        mon = Monitor()
        fb = broker(_c_cfg(C))
        rc, _out, _err = finish(_c_side(side, cpp, gen, C, tmp_path / side, mon.port, fb.port, "--seconds", "1", pre=_files_at_most(1600)), 40)
        mon.stop.set()
        assert rc == 1, side


def test_c_two_bridges_on_one_scenario_lock_never_send_at_once(cpp, gen, C, broker, tmp_path):
    lock = tmp_path / "shared.lock"
    lock.touch()
    fb = broker(_c_cfg(C))
    for first, second in (("cpp", "cpp"), ("cpp", "py"), ("py", "cpp")):
        d = tmp_path / (first + "-" + second)
        d.mkdir()
        m1, m2 = Monitor(), Monitor()
        a = _c_side(first, cpp, gen, C, d / "a", m1.port, fb.port, "--seconds", "4", lock=lock)
        end = time.monotonic() + 20
        while not m1.frames and time.monotonic() < end:
            time.sleep(0.02)
        rc, _out, err = finish(_c_side(second, cpp, gen, C, d / "b", m2.port, fb.port, "--seconds", "1", lock=lock), 30)
        assert a.poll() is None and m1.frames, (first, second)
        assert finish(a, 30)[0] == 0
        m1.stop.set()
        m2.stop.set()
        s = _c_summary(d / "b")
        assert rc == 0 and not m2.frames and s["counters"]["sends"] == 0 and s["counters"]["lock_busy"] >= 1, (first, second, err)


class _Pieces(Monitor):
    """Answers each frame in three pieces."""

    def serve(self, c):
        with c:
            while True:
                try:
                    data = c.recv(64, socket.MSG_WAITALL)
                except OSError:
                    return
                if len(data) < 64:
                    return
                self.frames.append((time.time_ns(), data))
                for a, b in ((0, 1), (1, 40), (40, 64)):
                    c.sendall(data[a:b])
                    time.sleep(0.01)


def test_c_a_reply_in_pieces_is_one_reply(cpp, gen, C, broker, tmp_path):
    for side in ("py", "cpp"):
        mon = _Pieces()
        fb = broker(_c_cfg(C))
        rc, _out, err = finish(_c_side(side, cpp, gen, C, tmp_path / side, mon.port, fb.port, "--seconds", "1.5"), 30)
        mon.stop.set()
        n = _c_summary(tmp_path / side)["counters"]
        assert rc == 0 and n["replied"] >= 3 and (n["reply_invalid"], n["connects"]) == (0, 1), (side, n, err)


class _Resets(Monitor):
    """Resets every connection once a frame has come (SO_LINGER 0): the bridge's recv fails with ECONNRESET."""

    def serve(self, c):
        if len(c.recv(64, socket.MSG_WAITALL)) == 64:
            self.frames.append((time.time_ns(), b""))
        c.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        c.close()


def test_c_a_reset_connection_is_closed_with_the_references_words(cpp, gen, C, broker, tmp_path):
    seen = {}
    for side in ("py", "cpp"):
        mon = _Resets()
        fb = broker(_c_cfg(C))
        rc, _out, err = finish(_c_side(side, cpp, gen, C, tmp_path / side, mon.port, fb.port, "--seconds", "1.5"), 30)
        mon.stop.set()
        ev = [json.loads(x) for x in (tmp_path / side / "run" / "bridge.jsonl").read_text(encoding="utf-8").splitlines()]
        assert rc == 0, err
        seen[side] = next((e["why"], e["outstanding"]) for e in ev if e["event"] == "closed")
    assert seen["cpp"] == seen["py"] and seen["cpp"][0].startswith("recv failed: ") and seen["cpp"][1] == 1, seen


def test_c_a_databroker_silent_on_the_wheelbase_is_refused_at_the_deadline(cpp, gen, C, broker, tmp_path, monkeypatch):
    old = '        rec("GetValue", req)\n'
    assert FAKE_BROKER.count(old) == 1
    monkeypatch.setattr(sys.modules[__name__], "FAKE_BROKER",
                        FAKE_BROKER.replace(old, old + "        while ctx.is_active():\n            time.sleep(0.02)\n"))
    fb = broker(_c_cfg(C))
    p = {side: _c_side(side, cpp, gen, C, tmp_path / side, 9, fb.port, "--seconds", "1") for side in ("py", "cpp")}
    try:
        for side in ("py", "cpp"):
            rc, out, err = finish(p[side], 3 * bs.BROKER_TIMEOUT_S)
            assert (rc, out) == (2, "") and "Vehicle.Chassis.Wheelbase" in err, (side, rc, err)
            assert sorted(x.name for x in (tmp_path / side).iterdir()) == ["header.json"], side
    finally:
        for x in p.values():
            if x.poll() is None:
                x.kill()
                x.communicate()


def test_c_an_injected_frame_inside_the_demo_window_counts_as_injected(cpp, gen, C, tmp_path):
    (tmp_path / "gen").symlink_to(gen)
    demo = next(r["id"] for r in C.PROFILES if r.get("run_window_max_ms"))
    up = {"at": T0 - 1, "op": "updates", "items": held(C, SRC0, **HONEST)}
    ev = [up] + passes(T0, 1, src=SRC0) + [{"at": T0 + TICK - 1, "op": "inject", "mode": "nan", "frames": 1}] + passes(T0 + TICK, 2, src=SRC0 + TICK)
    s = run_drive(cpp, {"header": header(C, demo_odd_window={"profile_id": demo, "start_s": 0, "duration_s": 5}), "port": 7160,
                        "events": ev + _w_stop(T0 + 4 * TICK),
                        "peer": {"answers": [["reject", 26], ["reject", 20], ["reject", 26]]}}, tmp_path, "inj", C)
    assert s["rejected_by_origin"] == {"demo_odd": 2, "injected": 1}


def _c_idle(side, cpp, gen, C, broker, d, seconds):
    """A bridge with nothing to send (the databroker serves no value), once its start record is in bridge.jsonl."""
    p = _c_side(side, cpp, gen, C, d, 9, broker(_c_cfg(C, notes=[])).port, "--seconds", seconds, pre=_files_at_most(resource.RLIM_INFINITY))
    log = d / "run" / "bridge.jsonl"
    end = time.monotonic() + 20
    while time.monotonic() < end and not (log.exists() and '"event":"start"' in log.read_text(encoding="utf-8")):
        time.sleep(0.02)
    return p, log


@pytest.mark.parametrize("name", ["summary.json", "source.json"])
def test_c_a_run_file_on_a_full_disk_exits_1(cpp, gen, C, broker, tmp_path, name):
    """One run file alone fails (/dev/full: it opens, and the write is ENOSPC); the claim thread's logs are whole, so no
    fatal hides it."""
    for side in ("py", "cpp"):
        p, log = _c_idle(side, cpp, gen, C, broker, tmp_path / side, "3")
        (log.parent / name).symlink_to("/dev/full")
        rc, _out, err = finish(p, 40)
        assert rc == 1, (side, err)
        if side == "cpp":
            assert err.endswith("bridge_sources: a file of the run directory %s could not be written whole\n" % log.parent), err


@pytest.mark.parametrize("seconds", ["-1e300", "-inf", "0"])
def test_c_a_run_of_no_length_ends_at_once_as_the_reference(cpp, gen, C, broker, tmp_path, seconds):
    """A length that is no int64 of nanoseconds is not cast: a build with -fsanitize=float-cast-overflow says so."""
    for side in ("py", "cpp"):
        d = tmp_path / side
        rc, out, err = finish(_c_side(side, cpp, gen, C, d, 9, broker(_c_cfg(C, notes=[])).port, "--seconds=" + seconds), 20)
        assert (rc, err) == (0, ""), (side, out)


def test_c_a_stop_record_that_cannot_be_written_exits_1(cpp, gen, C, broker, tmp_path):
    """The last record of bridge.jsonl alone is torn, after the claim thread's end: no file may grow past four bytes more than
    the log holds, and the summary and source.json go to /dev/null, which no such limit binds."""
    for side in ("py", "cpp"):
        p, log = _c_idle(side, cpp, gen, C, broker, tmp_path / side, "3")
        time.sleep(0.3)
        for name in ("summary.json", "source.json"):
            (log.parent / name).symlink_to("/dev/null")
        n = log.stat().st_size + 4
        resource.prlimit(p.pid, resource.RLIMIT_FSIZE, (n, n))
        rc, _out, err = finish(p, 40)
        assert rc == 1 and log.stat().st_size == n, (side, rc, err)
        assert "fatal:" not in err, (side, err)


def test_c_a_publish_still_held_at_the_stop_leaves_a_whole_run_and_exit_0(cpp, gen, C, broker, tmp_path):
    """The write-back thread is still in its first PublishValue when the stop's bound for it ends: the run says so in its
    summary, and its exit status and stderr are a whole run's."""
    for side in ("py", "cpp"):
        mon = Monitor()
        fb = broker(_c_cfg(C, hold_first_publish=True))
        rc, _out, err = finish(_c_side(side, cpp, gen, C, tmp_path / side, mon.port, fb.port, "--seconds", "1"), 40)
        mon.stop.set()
        s = _c_summary(tmp_path / side)
        assert (rc, s["threads"], s["fatal"]) == (0, dict(FIXED_THREADS, writeback_stopped=False), None), (side, rc, err)
        assert "fatal" not in err and (tmp_path / side / "run" / "source.json").stat().st_size > 0, (side, err)


def test_c_the_lock_option_holds_for_a_run_given_by_item_flags(cpp, gen, C, broker, tmp_path):
    """Without --header, --lock still names the lock and not SDV_SCENARIO_LOCK: /dev/null is refused by name in both."""
    fb = broker(_c_cfg(C))
    got = {}
    for side in ("py", "cpp"):
        argv = ["run", "--port", "9", "--gen", str(gen), "--out", str(tmp_path / side), "--broker", "127.0.0.1:%d" % fb.port, "--seconds", "1",
                "--mode", "broker", "--profile", str(nominal(C)), "--profile-source", "scenario", "--vehicle", "v", "--wheelbase-mm",
                str(vehicle(C, nominal(C))["wheelbase_mm"]), "--lock", "/dev/null"]
        r = cli(side, cpp, argv, {"SDV_SCENARIO_LOCK_MUST_EXIST": "0", "SDV_SCENARIO_LOCK": str(tmp_path / "other.lock")}, tmp_path)
        got[side] = (r.returncode, r.stdout, r.stderr)
    assert got["cpp"] == got["py"] and got["cpp"][0] == 2 and "scenario lock /dev/null" in got["cpp"][2], got


class _OneReply(_Resets):
    """Answers the first frame, then resets every connection at its next one: one verdict, and no reply record after it."""

    def serve(self, c):
        if not self.frames:
            data = c.recv(64, socket.MSG_WAITALL)
            self.frames.append((time.time_ns(), data))
            c.sendall(data)
        super().serve(c)


def test_c_nothing_is_written_to_a_log_after_its_first_failed_write(cpp, gen, C, broker, tmp_path):
    """bridge.jsonl may grow by four bytes more, so its next record is torn and ends the run. The limit is lifted at the
    fatal line, while the stop still waits for a held publish: the stop record could be written then, and behind a torn
    record it would be no line of its own. The C++ bridge alone: the reference's file object still
    holds the torn record's rest, and its close completes the line."""
    mon = _OneReply()
    p = _c_side("cpp", cpp, gen, C, tmp_path / "cpp", mon.port, broker(_c_cfg(C, hold_first_publish=True)).port, "--seconds", "20",
                pre=_files_at_most(resource.RLIM_INFINITY))
    run = tmp_path / "cpp" / "run"
    end = time.monotonic() + 20
    while len(mon.frames) < 2 and time.monotonic() < end:
        time.sleep(0.005)
    n = (run / "bridge.jsonl").stat().st_size + 4
    assert len(mon.frames) >= 2 and (run / "replies.jsonl").stat().st_size < n
    resource.prlimit(p.pid, resource.RLIMIT_FSIZE, (n, resource.RLIM_INFINITY))
    said = p.stderr.readline()
    resource.prlimit(p.pid, resource.RLIMIT_FSIZE, (resource.RLIM_INFINITY, resource.RLIM_INFINITY))
    rc, _out, err = finish(p, 40)
    mon.stop.set()
    s = _c_summary(tmp_path / "cpp")
    assert said == "vss_claim_bridge: fatal: OSError: [Errno 27] File too large\n" and rc == 1, (said, rc, err)
    assert s["fatal"] == "OSError: [Errno 27] File too large" and s["threads"]["writeback_stopped"] is False, s["threads"]
    assert (run / "bridge.jsonl").stat().st_size == n


def test_c_the_intakes_end_is_in_the_log_while_an_idle_run_goes_on(cpp, gen, C, broker, tmp_path):
    """The claim thread has nothing of its own to write (no value ever came), and the intake thread's last records still
    reach bridge.jsonl before the run ends: a process killed later leaves them behind."""
    for side in ("py", "cpp"):
        fb = broker(_c_cfg(C, notes=[]))
        p = _c_side(side, cpp, gen, C, tmp_path / side, 9, fb.port, "--seconds", "40")
        log = tmp_path / side / "run" / "bridge.jsonl"
        end = time.monotonic() + 20
        while time.monotonic() < end and not (log.exists() and '"event":"start"' in log.read_text(encoding="utf-8")):
            time.sleep(0.02)
        time.sleep(0.3)
        fb.proc.kill()
        end = time.monotonic() + 10
        while time.monotonic() < end and '"event":"intake-ended"' not in log.read_text(encoding="utf-8"):
            time.sleep(0.02)
        text, alive = log.read_text(encoding="utf-8"), p.poll() is None
        p.send_signal(signal.SIGTERM)
        rc, _out, err = finish(p, 40)
        assert alive and rc == 0 and '"event":"intake-ended"' in text, (side, alive, rc, text[-600:], err)




def test_c_an_event_log_that_cannot_be_written_ends_the_run_with_a_fatal_summary(cpp, gen, C, broker, tmp_path):
    """bridge.jsonl alone reaches the size no file may pass (every connection is reset, so replies.jsonl stays empty): the
    claim thread stops there, long before --seconds, and the summary the stack reads says why."""
    mon = _Resets()
    fb = broker(_c_cfg(C))
    t = time.monotonic()
    rc, _out, err = finish(_c_side("cpp", cpp, gen, C, tmp_path / "cpp", mon.port, fb.port, "--seconds", "20", pre=_files_at_most(7000)), 40)
    took = time.monotonic() - t
    mon.stop.set()
    s = _c_summary(tmp_path / "cpp")
    assert rc == 1 and s["fatal"] == "OSError: [Errno 27] File too large" and s["identity"]["holds"], (rc, s["fatal"], err)
    assert took < 18 and s["counters"]["replied"] == 0, (took, s["counters"])


def test_c_no_frame_is_sent_in_the_pass_whose_log_record_failed(cpp, gen, C, broker, tmp_path):
    """Every frame's value is over the age limit, so each is preceded by its age-over-max record. bridge.jsonl may grow by four
    bytes more from the second frame on: the record that is torn is the last thing the run does, its frame is never sent."""
    for side in ("py", "cpp"):
        mon = Monitor()
        t = time.time_ns() - 5000 * MS
        fb = broker(_c_cfg(C, notes=[{p: [v, t] for p, v in zip(C.SLOT_PATHS[:4], (5.0, 0.0, 0.0, 0.0))}]))
        p = _c_side(side, cpp, gen, C, tmp_path / side, mon.port, fb.port, "--seconds", "20", pre=_files_at_most(resource.RLIM_INFINITY))
        run = tmp_path / side / "run"
        end = time.monotonic() + 20
        while len(mon.frames) < 2 and time.monotonic() < end:
            time.sleep(0.002)
        n = (run / "bridge.jsonl").stat().st_size + 4
        assert len(mon.frames) >= 2 and (run / "replies.jsonl").stat().st_size + 400 < n, side        # room for one more reply
        resource.prlimit(p.pid, resource.RLIMIT_FSIZE, (n, n))
        rc, _out, err = finish(p, 40)
        mon.stop.set()
        whole = [json.loads(x) for x in (run / "bridge.jsonl").read_text(encoding="utf-8").splitlines(keepends=True) if x.endswith("\n")]
        logged = [r["seq"] for r in whole if r["event"] == "age-over-max"]
        assert rc == 1 and "OSError: [Errno 27] File too large\n" in err, (side, rc, err)          # the reference by a traceback
        assert len(mon.frames) == len(logged), (side, len(mon.frames), logged)


def test_c_a_last_line_that_cannot_be_written_to_stdout_is_no_exit_0(cpp, gen, C, broker, tmp_path):
    """stdout on a full device: the run's files are whole, and the exit says that the last line never came (1; the
    reference's interpreter ends with 120)."""
    mon = Monitor()
    try:
        for side, want in (("py", 120), ("cpp", 1)):
            d = tmp_path / side
            d.mkdir()
            (d / "header.json").write_text(json.dumps(header(C)), encoding="utf-8")
            argv = bridge_argv(side, cpp, gen, mon.port, d / "header.json", d / "run", d / "s.lock", broker(_c_cfg(C)).port, "--seconds", "1")
            if side == "py":
                argv[0] = grpc_python()
            with open("/dev/full", "w", encoding="utf-8") as full:
                r = subprocess.run(argv, stdout=full, stderr=subprocess.PIPE, text=True, timeout=60,
                                   env=dict(os.environ, SDV_SCENARIO_LOCK_MUST_EXIST="0", PYTHONDONTWRITEBYTECODE="1"))
            assert r.returncode == want and _c_summary(d)["fatal"] is None, (side, r.returncode, r.stderr)
            assert side == "py" or r.stderr == "bridge_sources: the last line could not be written to stdout\n", r.stderr
    finally:
        mon.stop.set()


class _Late(Monitor):
    """Answers each frame 350 ms after it came: inside the reply timeout, after a stop signalled at the frame."""

    def serve(self, c):
        with c:
            data = c.recv(64, socket.MSG_WAITALL)
            self.frames.append((time.time_ns(), data))
            time.sleep(0.35)
            c.sendall(data)
            c.recv(1)


def test_c_a_reply_the_drain_waits_for_that_cannot_be_logged_is_fatal(cpp, gen, C, broker, tmp_path):
    """No file may grow from just before the stop signal on: the outstanding frame's reply comes in the drain and its record
    cannot be written. The summary goes to /dev/null, so the last stdout line carries the fatal."""
    mon = _Late()
    fb = broker(_c_cfg(C))
    p = _c_side("cpp", cpp, gen, C, tmp_path / "cpp", mon.port, fb.port, "--seconds", "20", pre=_files_at_most(resource.RLIM_INFINITY))
    end = time.monotonic() + 20
    while not mon.frames and time.monotonic() < end:
        time.sleep(0.005)
    (tmp_path / "cpp" / "run" / "summary.json").symlink_to("/dev/null")
    resource.prlimit(p.pid, resource.RLIMIT_FSIZE, (0, 0))
    p.send_signal(signal.SIGTERM)
    rc, out, err = finish(p, 30)
    mon.stop.set()
    last = json.loads(out)
    assert rc == 1 and last["fatal"] == "OSError: [Errno 27] File too large" and last["identity"]["replied"] == 1, (rc, last, err)


def test_c_the_host_option_holds_for_a_run_given_by_item_flags(cpp, gen, C, broker, tmp_path):
    """Without --header, --host still names the monitor's host: the run items' target is the reference's."""
    got = {}
    for side in ("py", "cpp"):
        fb = broker(_c_cfg(C))
        argv = ["run", "--host", "localhost", "--port", "9", "--gen", str(gen), "--out", str(tmp_path / side), "--broker",
                "127.0.0.1:%d" % fb.port, "--seconds", "0.3", "--mode", "broker", "--profile", str(nominal(C)), "--profile-source", "scenario",
                "--vehicle", "v", "--wheelbase-mm", str(vehicle(C, nominal(C))["wheelbase_mm"]), "--lock", str(tmp_path / "s.lock")]
        r = cli(side, cpp, argv, {"SDV_SCENARIO_LOCK_MUST_EXIST": "0"}, tmp_path)
        assert r.returncode == 0, (side, r.stderr)
        got[side] = json.loads((tmp_path / side / "summary.json").read_text(encoding="utf-8"))["run_items"]["target"]
    assert got["cpp"] == got["py"] and got["cpp"]["host"] == "localhost", got
