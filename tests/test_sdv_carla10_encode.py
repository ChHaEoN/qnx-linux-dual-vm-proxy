"""Kind 4 on CARLA 1.0 (SDV Phase 9's CARLA 1.0 switch): sdv/sim/carla10_iso.py, the one place 1.0's conversion is written,
and sdv/carla10/encode10.py, a passive 1.0 take as a carla10-autoware recording directory, with README.md's section on them
and CI's mypy list (the project's local design notes, not in this tree).

What is tested, and how. No CARLA, GPU, Docker or network is used. Each take is a fake 1.0 take in follow10.py's shape:
follow10.py itself runs in this process against tests/fixtures/carla10take/fake_carla10_take.py (the take side's stand-in for
the `carla` 1.0 module, its project client and its teardown), and a test edits the take's files and sums where it needs a take
the follower would not write. The encoder runs against tests/test_sdv_carla.py's exact stand-ins for cantools' database and
python-can's reader. Its profile is bound through a synthetic contract: the generated contract with the run type
carla10-autoware and a profile 6 stand-in (ROW6 below: the source vehicle carla10-taxi, the fake's own wheelbase, and profile
5's design values), compiled or not. Profile 6 itself is sdv/vss/profiles.toml's; one test holds the real generation to the
names the synthetic contract assumes, and is skipped on a generation without the run type.

Every number asserted here is a design value, a value of the generated contract, a value of the fake simulator, or computed
from them, except the steering law's two coefficients, held once, in PROBED below: fitted locally on CARLA 1.0 takes (the
readings are not published). Takes and recordings are written under pytest's tmp_path only.

What this does NOT show: that a real 1.0 take records (no take of a 1.0 server is read here), that the law or the rules are
right (an ACCEPT shows a take agrees with the rules' own kinematic model through the law), where get_velocity()'s point lies
(INFERRED), anything about the gear (kind 4's gear slot is 0 on every frame and checks nothing), or any timing.
"""
import ast
import hashlib
import importlib
import importlib.util
import json
import math
import os
import re
import subprocess
import sys
import types
from pathlib import Path
from typing import Any, Dict, List

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
CARLA10 = REPO / "sdv" / "carla10"
CARLA_DIR = REPO / "sdv" / "carla"
SIM_DIR = REPO / "sdv" / "sim"
FRAME_DIR = REPO / "sdv" / "frame"
STACK_DIR = REPO / "sdv" / "stack"
FIX = HERE / "fixtures" / "carla10take"
ISO = SIM_DIR / "carla10_iso.py"
ENCODER = CARLA10 / "encode10.py"
README = CARLA10 / "README.md"
TOOLING = REPO / ".github" / "workflows" / "tooling.yml"
SLICE_DBC = REPO / "sdv" / "vss" / "slice.dbc"
NAME = "20261120-carla10-1"
RUN_TYPE = "carla10-autoware"
TEARDOWN = {"synchronous_mode": False, "fixed_delta_seconds": None}     # client10.py's end settings (follow10.TEARDOWN)
MS = 1_000_000
SIM_PY = Path(os.environ.get("SDV_SIM_VENV", "~/sdv-sim-venv")).expanduser() / "bin" / "python"

_saved = sys.dont_write_bytecode
sys.dont_write_bytecode = True
for _d in (str(CARLA_DIR), str(SIM_DIR), str(FRAME_DIR), str(STACK_DIR), str(HERE)):
    if _d not in sys.path:
        sys.path.insert(0, _d)


def _load(name: str, path: Path) -> Any:
    """A file of the tree loaded by path under `name`, no bytecode written; None when it is missing."""
    if name in sys.modules:
        return sys.modules[name]
    if not path.is_file():
        return None
    spec = importlib.util.spec_from_file_location(name, str(path))
    assert spec is not None and spec.loader is not None, path
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    try:
        spec.loader.exec_module(mod)
    except BaseException:
        sys.modules.pop(name, None)
        raise
    return mod


fake = _load("fake_carla10_take", FIX / "fake_carla10_take.py")
iso = _load("carla10_iso", ISO)                       # its own name: encode10.py's `import carla10_iso` finds this module
enc = _load("sdv_carla10_encode10", ENCODER)
follow = _load("follow10", CARLA10 / "follow10.py")    # the name encode10.py imports it under
iso010 = _load("carla10enc_carla010_iso", SIM_DIR / "carla010_iso.py")
sendpolicy = importlib.import_module("sendpolicy")
vf = importlib.import_module("vssframe")
tsc = importlib.import_module("test_sdv_carla")
sys.dont_write_bytecode = _saved

try:
    GEN = vf.load_contract()
    _WHY = ""
except vf.ContractError as err:
    GEN = None
    _WHY = str(err)
NEEDS_CONTRACT = pytest.mark.skipif(GEN is None, reason="needs the generated contract: %s" % _WHY)
NEEDS_SIM_VENV = pytest.mark.skipif(
    not SIM_PY.exists(),
    reason="needs the sim venv ~/sdv-sim-venv built from sdv/sim/requirements.lock (sdv/sim/README.md; WSL Ubuntu-24.04)")

# The steering law's two PROBED coefficients (D.json, a read in the local design notes; the d1 form), each held here and
# once in carla10_iso.py.
PROBED = {"K1": -58.340619992119166, "K2": -0.23773962620256564}
# The synthetic contract's profile 6 stand-in: the source vehicle name carla10-taxi, the fake's own wheelbase (so a fake take
# meets rule 26), and every other value profile 5's design value.
ROW6 = {"id": 6, "source_vehicle": "carla10-taxi", "limit_set": "nominal", "envelope": "carla10", "stand_in": (),
        "l_mm": int(round(fake.FAKE_WHEELBASE_M * 1000)), "v_max": 40.0, "a_max": 10.0, "delta_max": 57.0, "v26_lo": 1.0,
        "v26_hi": 10.0, "ay26_max": 2.0, "tol26": 8.0, "v_tol": 1.0, "live_default_for": (RUN_TYPE,)}


def _sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def synthetic_contract(compiled: bool = False, live_default: int = 6, source_vehicle: str = "carla10-taxi") -> Any:
    """The generated contract with profile 6 as ROW6 (compiled or not) and the carla10-autoware run type's live default (a
    SimpleNamespace; the generated file is never edited)."""
    ns = types.SimpleNamespace(**{k: getattr(GEN, k) for k in dir(GEN) if not k.startswith("_")})
    rows = [r for r in GEN.PROFILES if int(r["id"]) != 6] + [dict(ROW6, compiled=compiled, source_vehicle=source_vehicle)]
    ns.PROFILES = tuple(sorted(rows, key=lambda r: r["id"]))
    ids = [i for i in GEN.COMPILED_PROFILE_IDS if i != 6]
    ns.COMPILED_PROFILE_IDS = tuple(sorted(ids + ([6] if compiled else [])))
    ns.LIVE_DEFAULT_PROFILE = dict(GEN.LIVE_DEFAULT_PROFILE, **{RUN_TYPE: live_default})
    return ns


def no_listener() -> List[Dict[str, Any]]:
    return []


def make_take(tmp_path: Path, name: str = NAME, extra: tuple = (), **faults: Any):
    """Run follow10.py's take in this process on a fresh fake 1.0 world. Returns (exit code, take dir)."""
    carla = fake.make(None, **faults)
    root = tmp_path / "takes"
    root.mkdir(parents=True, exist_ok=True)
    rc = follow.main(["take", "--name", name] + list(extra), carla=carla, take_root=root, linux=True, listeners=no_listener,
                     clock_ns=carla.clock, sleep=carla.clock.sleep, contract=GEN)
    assert (root / name).is_dir()
    return rc, root / name


def read_steps(take: Path) -> List[Dict[str, Any]]:
    return [json.loads(ln) for ln in (take / "steps.jsonl").read_text(encoding="ascii").splitlines()]


def read_capture(take: Path) -> Dict[str, Any]:
    return json.loads((take / "capture.json").read_text(encoding="utf-8"))


def retake(take: Path, edit_capture: Any = None, edit_steps: Any = None) -> None:
    """Rewrite a take's capture.json or steps.jsonl and its take.sha256, so only the edit is wrong."""
    if edit_capture:
        cap = read_capture(take)
        edit_capture(cap)
        (take / "capture.json").write_text(json.dumps(cap, indent=1), encoding="utf-8")
    if edit_steps:
        steps = read_steps(take)
        edit_steps(steps)
        (take / "steps.jsonl").write_text("".join(json.dumps(s, separators=(",", ":")) + "\n" for s in steps), encoding="ascii")
    (take / "take.sha256").write_text("".join("%s  %s\n" % (_sha(take / n), n) for n in ("steps.jsonl", "script.jsonl", "capture.json")),
                                      encoding="ascii")


def policy() -> Any:
    return sendpolicy.Policy.from_contract(GEN)


@pytest.fixture
def stand_ins(monkeypatch):
    """cantools' database and python-can's reader replaced by test_sdv_carla.py's exact stand-ins."""
    monkeypatch.setattr(enc, "load_dbc", lambda contract, path=None: tsc.FakeDb())
    monkeypatch.setattr(enc, "read_log", tsc.fake_read_log)
    return monkeypatch


def record(tmp_path: Path, take: Path, name: str = NAME, contract: Any = None):
    out = tmp_path / "rec" / name
    c = contract if contract is not None else synthetic_contract(compiled=True)
    return enc.record(take, out, name, contract=c), out


def step(v=(5.0, 0.0, 0.0), a=(0.0, 0.0, 0.0), fwd=(1.0, 0.0, 0.0), w=(0.0, 0.0, 0.0), steer=0.0, gear=0, reverse=False):
    """One 1.0 steps.jsonl record (CARLA's axes and units) with what the conversion reads."""
    return {"i": 0, "frame": 1, "elapsed_s": 0.0, "t_vals_ns": 0, "t_cur_ns": 0, "seg": "passive", "gear": gear, "v": list(v),
            "a": list(a), "fwd": list(fwd), "w": list(w), "steer": steer, "throttle": 0.0, "brake": 0.0, "reverse": reverse,
            "transform": [0.0, 0.0, 0.0, 0.0, 0.0, 0.0]}


# =================================================================================================================
# carla10_iso.py: 1.0's conventions, the d1 law with its two PROBED coefficients, the gear
# =================================================================================================================

def _sources() -> Dict[Path, str]:
    files = sorted(CARLA_DIR.glob("*.py")) + sorted(CARLA10.glob("*.py")) + sorted(SIM_DIR.glob("*.py"))
    return {f: f.read_text(encoding="utf-8") for f in files}


@pytest.mark.parametrize("name", sorted(PROBED))
def test_each_coefficient_is_assigned_once_in_carla10_iso_under_a_probed_marker_naming_its_read(name):
    """K1 and K2 (D.json, the d1 form) are assigned exactly once, in carla10_iso.py, right under a PROBED comment that
    names D.json, and held once more in this file's PROBED: a re-read changes those two places and nothing else."""
    hits = []
    for f, text in _sources().items():
        lines = text.splitlines()
        for k, line in enumerate(lines):
            if re.match(r"^%s\s*(?::[^=]*)?=(?!=)" % name, line):
                hits.append((f.name, k, lines))
    assert [h[0] for h in hits] == ["carla10_iso.py"], hits
    _f, k, lines = hits[0]
    block = "\n".join(lines[max(0, k - 4):k])
    assert "PROBED" in block and "D.json" in block, block
    assert getattr(iso, name) == PROBED[name]


def test_the_law_is_d1_k1_s_plus_k2_s_times_the_speed_in_iso_signs():
    """delta [deg, positive left] = K1 x s + K2 x s x |v|, s the applied steer (positive right), v the take's speed along
    the forward vector: the coefficients carry ISO's sign, so a right steer gives a negative angle at every speed."""
    for s in (-1.0, -0.4, 0.0, 0.25, 1.0):
        for v in (-3.0, 0.0, 2.5, 12.0):
            assert iso.delta_iso_deg(s, v) == pytest.approx(PROBED["K1"] * s + PROBED["K2"] * s * abs(v), abs=1e-12)
    assert iso.delta_iso_deg(0.5, 5.0) < 0 < iso.delta_iso_deg(-0.5, 5.0)
    assert iso.delta_iso_deg(0.5, -5.0) == iso.delta_iso_deg(0.5, 5.0)


@pytest.mark.parametrize("steer", [1.0001, -1.5, float("nan"), float("inf"), True, None, "0.1"])
def test_a_steer_out_of_range_or_not_a_finite_number_is_refused(steer):
    with pytest.raises(iso.ConversionError):
        iso.delta_iso_deg(steer, 5.0)


@pytest.mark.parametrize("v", [float("nan"), float("inf"), True, None])
def test_a_speed_that_is_not_a_finite_number_is_refused(v):
    with pytest.raises(iso.ConversionError):
        iso.delta_iso_deg(0.1, v)


def test_convert_gives_the_five_kind_4_values_in_iso_8855():
    """v and a_x along the forward vector (world-frame vectors, C1), delta by the law at that v, psi_dot = -w[2] already in
    deg/s (C1: deg/s, positive right), the gear as get_control()'s (g1)."""
    fwd = (math.cos(0.3), math.sin(0.3), 0.0)
    s = step(v=(4.0 * fwd[0] + 0.5 * fwd[1], 4.0 * fwd[1] - 0.5 * fwd[0], 0.1), a=(0.7 * fwd[0], 0.7 * fwd[1], 0.0), fwd=fwd,
             w=(0.2, -0.1, 9.0), steer=0.2)
    v, ax, delta, psi, gear = iso.convert(s)
    assert v == pytest.approx(4.0) and ax == pytest.approx(0.7)
    assert delta == pytest.approx(PROBED["K1"] * 0.2 + PROBED["K2"] * 0.2 * 4.0)
    # a grade: the forward vector has a z component, and the speed and the acceleration are along all three
    g = (math.cos(0.1) * math.cos(0.3), math.cos(0.1) * math.sin(0.3), math.sin(0.1))
    on_grade = iso.convert(step(v=tuple(4.0 * c for c in g), a=tuple(0.7 * c for c in g), fwd=g))
    assert on_grade[0] == pytest.approx(4.0) and on_grade[1] == pytest.approx(0.7)
    assert psi == -9.0 and gear == 0
    back = iso.convert(step(v=(-2.0, 0.0, 0.0), steer=0.3))
    assert back[0] == -2.0 and back[2] == pytest.approx(PROBED["K1"] * 0.3 + PROBED["K2"] * 0.3 * 2.0)


@pytest.mark.parametrize("gear,reverse", [(0, True), (-1, False), (-2, False), (True, False), (1.0, False), (0, 0)])
def test_a_gear_and_reverse_that_disagree_or_a_gear_that_is_not_an_integer_are_refused(gear, reverse):
    """The gear rule is carla010_iso's for g1: an integer of -1 or more, reverse set exactly when it is -1."""
    with pytest.raises(iso.ConversionError):
        iso.gear_of(gear, reverse)
    assert iso.gear_of(0, False) == 0 and iso.gear_of(-1, True) == -1 and iso.gear_of(1, False) == 1


@pytest.mark.parametrize("key,value", [("fwd", [1.0]), ("fwd", [1.0, 0.0]), ("v", [3.0]), ("a", []), ("w", [0.0, 0.0, 0.0, 0.0]),
                                       ("v", [1.0, "x", 0.0]), ("a", [0.0, float("nan"), 0.0]), ("w", None), ("v", "abc"),
                                       ("fwd", [True, 0.0, 0.0])])
def test_a_vector_that_is_not_three_finite_numbers_is_refused(key, value):
    """v, a, fwd and w are each three finite numbers (follow10.py writes three): a shorter or longer one is refused, never
    truncated by the dot product."""
    s = step(v=(3.0, 4.0, 0.0))
    s[key] = value
    with pytest.raises(iso.ConversionError, match=r"^%s " % key):
        iso.convert(s)


def test_the_conventions_name_1_0_s_reads_and_no_0_10_0_finding():
    """CONVENTIONS names each of 1.0's conventions with READ, LIB or INFERRED and its source: the reads' C1 and the switch's
    probe; the velocity's point INFERRED. None of 0.10.0's E17-E21 is cited for 1.0."""
    conv = iso.CONVENTIONS
    for key in ("angular_velocity_unit", "w_z_turn_sign", "steer", "velocity_frame", "steering_law", "steering_curve", "gear",
                "velocity_point"):
        assert key in conv, key
    for key, (what, how, source) in conv.items():
        assert how in ("READ", "LIB", "INFERRED"), (key, how)
        assert what and source, key
        assert not re.search(r"\bE(1[7-9]|2[01])\b", source), (key, source)
    assert conv["angular_velocity_unit"][1] == "READ" and "C1" in conv["angular_velocity_unit"][2]
    assert "probe" in conv["angular_velocity_unit"][2]
    assert conv["steer"][1] == "READ" and "C1" in conv["steer"][2]
    assert conv["velocity_frame"][1] == "READ" and "C1" in conv["velocity_frame"][2]
    assert conv["velocity_point"][1] == "INFERRED" and "P1" in conv["velocity_point"][2]
    assert "D.json" in conv["steering_law"][2]
    assert iso.CARLA_VERSION == "1.0"
    doc = " ".join((iso.__doc__ or "").split())
    assert not re.search(r"\bE(1[7-9]|2[01])\b", doc)
    for words in ("get_velocity()'s point", "INFERRED", "centripetal", "gear slot is 0", "DOES NOT SHOW"):
        assert words in doc, words


def test_the_curve_is_the_flat_curve_read_whole_with_no_class_default_prefix():
    """1.0's read has no class-default prefix: the curve is checked whole against follow10.py's FLAT_CURVE, and
    carla10_iso.py has no prefix and no own-points reader."""
    assert iso.FLAT_CURVE == follow.FLAT_CURVE == ((0.0, 1.0), (120.0, 1.0))
    assert not hasattr(iso, "CURVE_PREFIX") and not hasattr(iso, "own_curve_points")


def test_carla10_iso_imports_neither_0_9_16_s_nor_0_10_0_s_conversion():
    tree = ast.parse(ISO.read_text(encoding="utf-8"))
    imported = {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    imported |= {n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    assert imported <= {"__future__", "math", "typing"}, imported


def test_1_0_s_law_is_not_0_10_0_s():
    """A right steer of 0.5 at 5 m/s: 0.10.0's -C x s x |s| and 1.0's d1 give different angles (1.0 is near linear in s)."""
    assert abs(iso.delta_iso_deg(0.5, 5.0) - iso010.delta_iso_deg(0.5)) > 1.0


# =================================================================================================================
# encode10.py: a passive 1.0 take as a carla10-autoware recording
# =================================================================================================================

def test_the_encoder_s_names_are_follow10_s_and_its_run_type_is_carla10_autoware():
    assert enc.RUN_TYPE == enc.GENERATOR == RUN_TYPE and enc.SOURCE_VEHICLE == "carla10-taxi"
    assert enc.VERSION == follow.VERSION == "1.0" and enc.ROLE_NAME == follow.ROLE_NAME == "ego"
    assert enc.BLUEPRINT == follow.BLUEPRINT and enc.NAME_RE is follow.NAME_RE
    assert enc.STEP_KEYS == follow.STEP_KEYS and "transform" in enc.STEP_KEYS and enc.TAKE_FILES == follow.TAKE_FILES
    assert enc.OK_TERMS == ("all_frames_accepted", "message_counts", "no_period_errors", "within_half_lsb",
                            "regenerated_identical", "python_can_reader", "gear_agrees")
    assert enc.ENCODER_MODULES == ("sdv/carla10/encode10.py", "sdv/carla/encode.py", "sdv/carla10/follow10.py",
                                   "sdv/carla/sendpolicy.py", "sdv/carla/worldtie.py", "sdv/sim/carla10_iso.py")
    for rel in enc.ENCODER_MODULES:
        assert (REPO / rel).is_file(), rel


def test_the_encoder_reuses_encode_py_read_only_and_never_imports_another_release_s_conversion_or_encoder():
    src = ENCODER.read_text(encoding="utf-8")
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AugAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for t in targets:
                assert not (isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name) and t.value.id == "encode"), ast.dump(t)
    names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    imported = {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    for other in ("carla_iso", "carla010_iso", "follow010", "encode010"):
        assert other not in names and other not in imported, other
    assert "carla10_iso" in imported and "follow10" in imported
    assert enc.encode.__file__ == str(CARLA_DIR / "encode.py") and enc.encode.__name__ not in ("encode", "sdv_carla010_encode")
    assert "--export" not in src and "joined" not in src     # g1 and d1: the take alone


@NEEDS_CONTRACT
def test_a_passive_take_records_and_verifies_with_its_files_in_order_and_the_manifest_line_last(tmp_path, stand_ins):
    rc, take = make_take(tmp_path)
    assert rc == 0
    written: List[str] = []
    real = enc._write_bytes
    stand_ins.setattr(enc, "_write_bytes", lambda p, data: written.append(p.name) or real(p, data))
    res, out = record(tmp_path, take)
    assert res["recorded"] is True and res["verify"]["ok"] is True, res["verify"]["ok_terms"]
    assert written == ["carla.log", "carla.log.sha256", "steps.jsonl", "summary.json", "manifest-line.json"]
    assert (out / "steps.jsonl").read_bytes() == (take / "steps.jsonl").read_bytes()
    assert sorted(p.name for p in out.iterdir()) == sorted(written)
    assert list(res["verify"]["ok_terms"]) == list(enc.OK_TERMS) and all(res["verify"]["ok_terms"].values())
    assert res["verify"]["judge"]["frames"] > 0


def _inject_limits() -> Dict[str, Any]:
    """inject.py's limits on a scenario entry's source.params, read from its source (PARAMS_MAX, PARAM_LEN_MAX,
    REWRITE_PARAMS)."""
    src = (REPO / "sdv" / "inject" / "inject.py").read_text(encoding="utf-8")
    consts = {}
    for node in ast.parse(src).body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            if node.targets[0].id in ("PARAMS_MAX", "PARAM_LEN_MAX", "REWRITE_PARAMS"):
                consts[node.targets[0].id] = ast.literal_eval(node.value)
    return consts


@NEEDS_CONTRACT
def test_the_manifest_line_is_run_type_carla10_autoware_under_profile_6_with_five_params_naming_the_law(tmp_path, stand_ins):
    """generator carla10-autoware, profile 6 (LIVE_DEFAULT_PROFILE["carla10-autoware"]), the taxi with profile 6's L; five
    params: the catalogue digest, the DBC's sha256, the version, the take's own map and the law naming K1, K2 and the flat
    curve, so the injector's three keep the scenario entry's eight."""
    rc, take = make_take(tmp_path)
    res, out = record(tmp_path, take)
    text = (out / "manifest-line.json").read_text(encoding="ascii")
    line = json.loads(text)
    assert text == json.dumps(line, sort_keys=True, separators=(",", ":")) + "\n"
    law = "%g*s%+g*s*|v| deg on the curve (0,1),(120,1)" % (PROBED["K1"], PROBED["K2"])
    assert line == {
        "name": NAME, "profile_id": 6,
        "recording": {"format": "candump-log", "path": str(out / "carla.log"), "sha256": _sha(out / "carla.log")},
        "source": {"generator": RUN_TYPE,
                   "params": {"catalog_digest": "0x%08X" % GEN.CATALOG_DIGEST, "dbc_sha256": _sha(SLICE_DBC),
                              "version": "1.0", "map": fake.MAP_NAME, "steer_law": law},
                   "rtf": read_capture(take)["rtf"],
                   "vehicle": {"name": "vehicle.taxi.ford", "wheelbase_mm": ROW6["l_mm"]}}}
    consts = _inject_limits()
    params = line["source"]["params"]
    assert len(params) + len(consts["REWRITE_PARAMS"]) <= consts["PARAMS_MAX"]
    assert all(isinstance(v, str) and len(v) <= consts["PARAM_LEN_MAX"] for v in params.values())


@NEEDS_CONTRACT
def test_the_manifest_line_names_the_path_record_is_given_and_the_log_itself_when_none_is(tmp_path, stand_ins):
    rc, take = make_take(tmp_path)
    out = tmp_path / "rec" / NAME
    res = enc.record(take, out, NAME, manifest_path="recordings/%s/carla.log" % NAME, contract=synthetic_contract(compiled=True))
    assert res["recorded"] is True, res["verify"]["ok_terms"]
    line = json.loads((out / "manifest-line.json").read_text(encoding="ascii"))
    assert line["recording"]["path"] == "recordings/%s/carla.log" % NAME and line["recording"]["sha256"] == _sha(out / "carla.log")


@NEEDS_CONTRACT
def test_the_trips_duration_is_the_last_frames_time_on_the_logs_clock(tmp_path, stand_ins):
    rc, take = make_take(tmp_path)
    res, out = record(tmp_path, take)
    stamps = [ln.split(")")[0].lstrip("(") for ln in (out / "carla.log").read_text(encoding="ascii").splitlines()]
    last = max(int(sec) * 1000 + int(usec) // 1000 for sec, usec in (t.split(".") for t in stamps))
    assert res["trip"]["duration_ms"] == last and last != len(stamps), (res["trip"]["duration_ms"], last, len(stamps))


@NEEDS_CONTRACT
def test_a_live_default_of_another_id_whose_row_is_the_taxis_names_that_id_in_the_manifest_and_the_trip(tmp_path, stand_ins):
    rc, take = make_take(tmp_path)
    ns = synthetic_contract(compiled=False)
    other = max(int(r["id"]) for r in ns.PROFILES) + 1
    ns.PROFILES = tuple(ns.PROFILES) + (dict(ROW6, id=other, compiled=False),)
    ns.LIVE_DEFAULT_PROFILE = dict(ns.LIVE_DEFAULT_PROFILE, **{RUN_TYPE: other})
    res, out = record(tmp_path, take, contract=ns)
    assert res["recorded"] is True, res["verify"]["ok_terms"]
    assert res["trip"]["profile_id"] == other and res["verify"]["profile_id"] == other
    assert json.loads((out / "manifest-line.json").read_text(encoding="ascii"))["profile_id"] == other


@NEEDS_CONTRACT
def test_the_manifest_line_s_rtf_is_the_capture_s_when_its_mean_is_not_its_max(tmp_path, stand_ins):
    """One tick 60 ms after the last (under the repeat cap, so no gap): the mean RTF falls below the max, and the manifest
    line and the trip carry the capture's min, mean and max, each its own."""
    rc, take = make_take(tmp_path, tick_wall_ns=lambda k: 60 * MS if k == 30 else 50 * MS)
    assert rc == 0
    cap_rtf = read_capture(take)["rtf"]
    assert cap_rtf["min"] < cap_rtf["mean"] < cap_rtf["max"]
    res, out = record(tmp_path, take)
    assert res["recorded"] is True, res["verify"]["ok_terms"]
    assert json.loads((out / "manifest-line.json").read_text(encoding="ascii"))["source"]["rtf"] == cap_rtf == res["trip"]["rtf"]


@NEEDS_CONTRACT
def test_the_trip_and_the_manifest_carry_the_profile_s_wheelbase_not_the_fake_s(tmp_path, stand_ins, monkeypatch):
    """Profile 6's L (a design value here, not profiles.toml's read one) is what the trip and the manifest line's vehicle name."""
    monkeypatch.setitem(ROW6, "l_mm", ROW6["l_mm"] + 10)
    rc, take = make_take(tmp_path)
    res, out = record(tmp_path, take)
    assert res["recorded"] is True, res["verify"]["ok_terms"]
    want = int(round(fake.FAKE_WHEELBASE_M * 1000)) + 10
    assert res["trip"]["wheelbase_mm"] == want
    assert json.loads((out / "manifest-line.json").read_text(encoding="ascii"))["source"]["vehicle"]["wheelbase_mm"] == want


@NEEDS_CONTRACT
def test_the_summary_s_trip_names_the_profile_the_conversion_its_sources_and_the_take(tmp_path, stand_ins):
    rc, take = make_take(tmp_path)
    res, out = record(tmp_path, take)
    summ = json.loads((out / "summary.json").read_text(encoding="utf-8"))
    assert set(summ) == {"dir", "name", "recorded", "trip", "verify"}
    trip = summ["trip"]
    assert tuple(res["trip"]) == enc.TRIP_KEYS and set(trip) == set(enc.TRIP_KEYS)
    assert trip["profile_id"] == 6 and trip["profile_compiled"] is True and trip["wheelbase_mm"] == ROW6["l_mm"]
    assert trip["timestamps"] == "feeder send schedule from zero" and trip["gaps"] == []
    assert trip["segments"][0][0] == "passive" and len(trip["segments"]) == 1
    assert trip["take"] == {"name": NAME, "take_sha256": _sha(take / "take.sha256")}
    assert trip["conversion"] == {"law": "delta = K1 x s + K2 x s x |v|", "K1": PROBED["K1"], "K2": PROBED["K2"],
                                  "curve": [[0.0, 1.0], [120.0, 1.0]], "delta_source": "d1", "gear_source": "g1"}
    assert set(trip["encoder_sha256"]) == set(enc.ENCODER_MODULES)
    for rel, sha in trip["encoder_sha256"].items():
        assert sha == _sha(REPO / rel)
    assert trip["params"] == json.loads((out / "manifest-line.json").read_text(encoding="ascii"))["source"]["params"]


@NEEDS_CONTRACT
def test_each_frame_carries_carla10_iso_s_values_never_0_10_0_s_law(tmp_path, stand_ins):
    """The log's dynamics frames decode, within half an LSB, to carla10_iso's values of their steps: delta by d1 at the
    step's speed, the yaw rate -w[2]; never 0.10.0's -C x s x |s|. The gear frames carry 0 (g1)."""
    rc, take = make_take(tmp_path)
    res, out = record(tmp_path, take)
    assert res["verify"]["cantools_decode"]["within_half_lsb"] is True
    steps = read_steps(take)
    db, pol = tsc.FakeDb(), policy()
    sched = sendpolicy.schedule([(s["t_vals_ns"], s["t_cur_ns"]) for s in steps], pol)
    lines = (out / "carla.log").read_text(encoding="ascii").splitlines()
    dyn, gear = db.get_message_by_name(pol.dyn_msg), db.get_message_by_name(pol.gear_msg)
    turned = gears = 0
    for line, (_t, msg, i) in zip(lines, sched):
        if msg == pol.gear_msg:
            gears += 1
            assert gear.decode(bytes.fromhex(line.split("#")[1]))[GEN.SLOT_DBC_SIGNALS[4]] == 0
            continue
        got = dyn.decode(bytes.fromhex(line.split("#")[1]))
        want = iso.convert(steps[i])
        assert got["SteerAngleRow1"] == pytest.approx(want[2], abs=0.005 + 1e-9)
        assert got["YawRate"] == pytest.approx(want[3], abs=0.005 + 1e-9)
        if abs(steps[i]["steer"]) > 0.2:
            turned += 1
            assert abs(got["SteerAngleRow1"] - iso010.delta_iso_deg(steps[i]["steer"])) > 0.5
    assert turned and gears


@NEEDS_CONTRACT
def test_before_the_freeze_profile_6_is_judged_by_its_row_and_the_recording_says_it_is_not_compiled(tmp_path, stand_ins, capsys):
    """Under a generation that does not compile profile 6 (as before its freeze), a recording is judged by profile 6's own
    row (rules.Tables' extra_ids), says so in its trip and on stderr, and is made again from its take under a generation
    that compiles it."""
    rc, take = make_take(tmp_path)
    capsys.readouterr()
    res, out = record(tmp_path, take, contract=synthetic_contract(compiled=False))
    assert res["recorded"] is True and res["verify"]["ok"] is True, res["verify"]["ok_terms"]
    err = capsys.readouterr().err
    assert res["trip"]["profile_compiled"] is False and "PROFILE-NOT-COMPILED" in err and err.startswith("encode10.py: ")
    assert json.loads((out / "manifest-line.json").read_text(encoding="ascii"))["profile_id"] == 6
    res2, out2 = record(tmp_path / "c", take, contract=synthetic_contract(compiled=True))
    assert res2["trip"]["profile_compiled"] is True and "PROFILE-NOT-COMPILED" not in capsys.readouterr().err
    assert (out2 / "carla.log").read_bytes() == (out / "carla.log").read_bytes()


@NEEDS_CONTRACT
def test_the_judge_is_profile_6_s_row_and_no_other_profile_is_taken(tmp_path, stand_ins):
    """A take whose yaw rate is three times the model's is rejected 26 under profile 6's window and tolerance; a contract
    whose carla10-autoware live default is another vehicle's profile, or that names a 0.10.0 source vehicle, is refused."""
    rc, take = make_take(tmp_path)
    retake(take, edit_steps=lambda steps: [s.update(w=[s["w"][0], s["w"][1], 3.0 * s["w"][2]]) for s in steps])
    res, out = record(tmp_path, take)
    assert res["recorded"] is False and res["verify"]["ok_terms"]["all_frames_accepted"] is False
    assert res["verify"]["judge"]["reasons"].get("26", 0) > 0
    rc, take = make_take(tmp_path / "b")
    with pytest.raises(enc.EncodeError, match="profile"):
        record(tmp_path / "b", take, contract=synthetic_contract(compiled=True, live_default=5))
    with pytest.raises(enc.EncodeError, match="carla10-taxi"):
        record(tmp_path / "b", take, contract=synthetic_contract(compiled=True, source_vehicle="carla010-taxi"))
    assert not (tmp_path / "b" / "rec").exists()


@NEEDS_CONTRACT
def test_a_generation_without_the_carla10_autoware_run_type_is_refused(tmp_path, stand_ins):
    rc, take = make_take(tmp_path)
    ns = synthetic_contract(compiled=True)
    ns.LIVE_DEFAULT_PROFILE = {k: v for k, v in ns.LIVE_DEFAULT_PROFILE.items() if k != RUN_TYPE}
    with pytest.raises(enc.EncodeError, match=RUN_TYPE):
        record(tmp_path, take, contract=ns)
    assert not (tmp_path / "rec").exists()


def _teardown_end(c: Dict[str, Any]) -> None:
    c["world_settings"][-1]["settings"].update(TEARDOWN)


def _teardown_reread(c: Dict[str, Any]) -> None:
    c["world_settings"][1]["settings"].update(TEARDOWN)


TAKE_EDITS = {
    "server-0.10.0": (lambda c: c.update(server_version="0.10.0"), None, "1.0"),
    "client-0.10.0": (lambda c: c.update(client_version="0.10.0"), None, "1.0"),
    "not-passive": (lambda c: c.update(mode="scripted"), None, "passive"),
    "format": (lambda c: c.update(format=2), None, "format"),
    "refused": (lambda c: c.update(refused="two egos"), None, "refused"),
    "incomplete": (lambda c: c.update(completed=False), None, "complete"),
    "errors": (lambda c: c.update(errors=["boom"]), None, "complete"),
    "map-not-a-string": (lambda c: c.update(map=None), None, "map"),
    "map-empty": (lambda c: c.update(map=""), None, "map"),
    "listener-start": (lambda c: c["listeners"].update(start=["0.0.0.0:8000"]), None, "listen"),
    "capture-name": (lambda c: c.update(name="20261120-carla10-2"), None, "name"),
    "key-order": (None, lambda steps: steps.__setitem__(3, dict(reversed(list(steps[3].items())))), "exactly the keys"),
    "map-too-long": (lambda c: c.update(map="x" * 65), None, "map"),
    "map-newline": (lambda c: c.update(map="Carla/Maps/Town10HD_Opt\n"), None, "map"),
    "map-space": (lambda c: c.update(map="Town 10"), None, "map"),
    "map-non-ascii": (lambda c: c.update(map="Town10" + chr(0xE9)), None, "map"),
    "blueprint": (lambda c: c.update(blueprint="vehicle.lincoln.mkz"), None, "blueprint"),
    "role-ego-vehicle": (lambda c: c.update(role_name="ego_vehicle"), None, "role"),
    "async-reread": (lambda c: c["world_settings"][1]["settings"].update(synchronous_mode=False), None, "synchronous"),
    "step": (lambda c: c["world_settings"][0]["settings"].update(fixed_delta_seconds=0.1), None, "fixed_delta_seconds"),
    "no-settings": (lambda c: c.update(world_settings=[]), None, "world settings"),
    "first-read-not-attach": (lambda c: c["world_settings"][0].update(at="reread"), None, "no world settings read at attach"),
    "settings-entry-int": (lambda c: c.update(world_settings=[1]), None, "not objects, each with a settings object"),
    "settings-list": (lambda c: c["world_settings"][0].update(settings=[1]), None, "not objects, each with a settings object"),
    "physics-list": (lambda c: c.update(physics_read=[1]), None, "physics_read is a list, not an object"),
    "curve-0.10.0-prefix": (lambda c: c["physics_read"].update(steering_curve=[[0.0, 1.0], [10.0, 0.5], [0.0, 1.0], [120.0, 1.0]]),
                            None, "flat curve"),
    "curve-shipped": (lambda c: c["physics_read"].update(steering_curve=[list(p) for p in fake.FAKE_SHIPPED]), None, "flat curve"),
    "listener": (lambda c: c["listeners"].update(end=["0.0.0.0:8000"]), None, "listen"),
    "rtf-record": (lambda c: c["rtf"].update(max=0.5), None, "rtf"),
    "steps-record": (lambda c: c.update(steps=c["steps"] + 1), None, "steps"),
    "gaps-record": (lambda c: c.update(gaps=[3]), None, "gaps"),
    "skipped-record": (lambda c: c.update(skipped_frames=[3]), None, "skipped_frames"),
    "end-null": (lambda c: c.update(end=None), None, "take's end"),
    "rereads-stripped": (lambda c: c.update(world_settings=[w for w in c["world_settings"] if w["at"] != "reread"]), None,
                         "settings reads"),
    # the project client's teardown form holds only on a read no frame follows, of a take that ends ego-gone (THE END)
    "teardown-end-of-an-idle-take": (_teardown_end, None, "synchronous"),
    "teardown-at-attach": (lambda c: c["world_settings"][0]["settings"].update(TEARDOWN), None, "synchronous"),
    "teardown-reread-frames-follow": (_teardown_reread, None, "synchronous"),
    "not-current-from-0": (None, lambda steps: [s.update(t_cur_ns=s["t_cur_ns"] + 1) for s in steps], "current at 0"),
    "seg": (None, lambda steps: steps[7].update(seg="route drive"), "passive"),
    "key-transform-missing": (None, lambda steps: steps[3].pop("transform"), "exactly the keys"),
    "key-extra": (None, lambda steps: steps[3].update(wheel_deg=[0.0, 0.0]), "exactly the keys"),
    "frame": (None, lambda steps: [s.update(frame=s["frame"] + 1) for s in steps[20:]], "skipped"),
    "throttle": (None, lambda steps: steps[40].update(throttle=0.4), "throttle"),
    "brake": (None, lambda steps: steps[40].update(brake=0.2), "brake"),
    "gear": (None, lambda steps: steps[40].update(gear=1), "gear"),
    "reverse": (None, lambda steps: steps[40].update(reverse=True), "reverse"),
    "not-increasing": (None, lambda steps: steps[5].update(t_cur_ns=steps[4]["t_cur_ns"]), "increasing order"),
    "near-step": (lambda c: c["world_settings"][0]["settings"].update(fixed_delta_seconds=0.0500001), None,
                  "fixed_delta_seconds"),
    "settings-entries-str": (lambda c: c.update(world_settings=["x", "y"]), None, "not objects, each with a settings object"),
    "settings-last-str": (lambda c: c["world_settings"][-1].update(settings="synchronous"), None,
                          "not objects, each with a settings object"),
    "listener-not-run": (lambda c: c.update(listeners={"start": None, "end": None}), None, "listen"),
    "end-unknown": (lambda c: c.update(end="interrupted"), None, "take's end"),
    "last-read-dropped": (lambda c: c["world_settings"].pop(), None, "settings reads"),
    "reread-after-another-frame": (
        lambda c: c["world_settings"][1].update(after_frame=c["world_settings"][1]["after_frame"] + 1), None, "settings reads"),
    "settings-key-missing": (lambda c: c["world_settings"][-1]["settings"].pop("synchronous_mode"), None, "synchronous"),
    "one-step": (None, lambda steps: steps.__delitem__(slice(1, None)), "sequence of steps"),
    "i-swapped": (None, lambda steps: (steps[3].update(i=4), steps[4].update(i=3)), "sequence of steps"),
}


@NEEDS_CONTRACT
@pytest.mark.parametrize("what", sorted(TAKE_EDITS))
def test_record_refuses_a_take_whose_record_disqualifies_it_and_writes_nothing(tmp_path, stand_ins, what):
    """The encoder holds the take's own record to follow10.py's rules again (it never takes it on trust): another version,
    blueprint or role name; a map not 1 to MAP_LEN_MAX printable characters with no space; world settings off the tie at any
    read but the teardown form on a read of an ego-gone take that no frame follows; a curve not the flat curve read whole; a
    client that listened; a record that disagrees with its steps; a step not passive, of another key set, after a skipped
    frame, or whose control is not the zero control."""
    rc, take = make_take(tmp_path)
    assert rc == 0 and read_capture(take)["end"] == "idle"
    edit_c, edit_s, said = TAKE_EDITS[what]
    retake(take, edit_capture=edit_c, edit_steps=edit_s)
    with pytest.raises(enc.EncodeError, match=said):
        record(tmp_path, take)
    assert not (tmp_path / "rec").exists()


@NEEDS_CONTRACT
def test_a_take_that_ends_ego_gone_with_its_end_read_in_the_teardown_form_records(tmp_path, stand_ins):
    """The project client's end (client10.py's teardown, as the fake orders it): the ego destroyed, one tick, then the world
    asynchronous with no fixed step. The follower's end read lands after it and holds as the teardown form; the encoder takes
    that take by follow10.py's rule (the ego gone, no frame after the read)."""
    rc, take = make_take(tmp_path, teardown_at=230)
    cap = read_capture(take)
    assert rc == 0 and cap["end"] == "ego-gone", cap["refused"]
    assert cap["world_settings"][-1]["held"] == "teardown" and follow.teardown_form(cap["world_settings"][-1]["settings"])
    res, out = record(tmp_path, take)
    assert res["recorded"] is True and res["verify"]["ok"] is True, res["verify"]["ok_terms"]


@NEEDS_CONTRACT
@pytest.mark.parametrize("edit,said", [
    (lambda c: c.update(end="idle"), "synchronous"),
    (lambda c: c.update(end="max-frames"), "synchronous"),
    (_teardown_reread, "synchronous"),
    (lambda c: c["world_settings"][-1]["settings"].update(synchronous_mode=True, fixed_delta_seconds=0.1), "fixed_delta_seconds"),
    (lambda c: c["world_settings"][-1]["settings"].update(fixed_delta_seconds=0.05), "synchronous"),
], ids=["end-idle", "end-max-frames", "reread-frames-follow", "end-another-step", "end-async-at-the-step"])
def test_a_teardown_read_is_refused_unless_the_take_ended_ego_gone_and_no_frame_follows_it(tmp_path, stand_ins, edit, said):
    """On a take that ended ego-gone with its end read in the teardown form: the same take said to end idle or max-frames,
    or with its re-read after frame 200 (frames follow it) in the teardown form, is refused; and so is an end read off the
    tie in any other form (synchronous at another step, or asynchronous with the step still fixed)."""
    rc, take = make_take(tmp_path, teardown_at=230)
    assert rc == 0 and read_capture(take)["end"] == "ego-gone"
    retake(take, edit_capture=edit)
    with pytest.raises(enc.EncodeError, match=said):
        record(tmp_path, take)
    assert not (tmp_path / "rec").exists()


@NEEDS_CONTRACT
def test_a_take_ended_by_max_frames_on_a_re_read_frame_records_with_the_end_read_in_that_re_read_s_place(tmp_path, stand_ins):
    """--max-frames ends the take at its last frame before that frame's re-read, so a take of exactly REREAD_FRAMES frames
    holds the attach and the end reads only, and records."""
    rc, take = make_take(tmp_path, extra=("--max-frames", str(follow.REREAD_FRAMES)))
    cap = read_capture(take)
    assert rc == 0 and cap["end"] == "max-frames"
    assert [[w["at"], w["after_frame"]] for w in cap["world_settings"]] == [
        ["attach", None], ["end", fake.FAKE_START_FRAME + follow.REREAD_FRAMES]]
    res, out = record(tmp_path, take)
    assert res["recorded"] is True and res["verify"]["ok"] is True, res["verify"]["ok_terms"]


@NEEDS_CONTRACT
def test_a_teardown_re_read_on_the_last_frame_of_an_ego_gone_take_records(tmp_path, stand_ins):
    """A re-read after the take's last frame, of a take that ends ego-gone, may hold as the teardown form (follow10.py's
    rule: no frame follows it); the same read before a later frame refuses the take."""
    rc, take = make_take(tmp_path, teardown_at=follow.REREAD_FRAMES)
    cap = read_capture(take)
    assert rc == 0 and cap["end"] == "ego-gone" and len(read_steps(take)) == follow.REREAD_FRAMES
    assert [w["at"] for w in cap["world_settings"]] == ["attach", "reread", "end"]
    retake(take, edit_capture=_teardown_reread)
    res, out = record(tmp_path, take)
    assert res["recorded"] is True and res["verify"]["ok"] is True, res["verify"]["ok_terms"]


@NEEDS_CONTRACT
def test_the_map_is_recorded_not_refused(tmp_path, stand_ins):
    """follow10.py records the level and refuses none (MAP is the probes' level); the manifest line names the take's own."""
    rc, take = make_take(tmp_path)
    retake(take, edit_capture=lambda c: c.update(map="Carla/Maps/Town01_Opt"))
    res, out = record(tmp_path, take)
    assert res["recorded"] is True
    assert json.loads((out / "manifest-line.json").read_text(encoding="ascii"))["source"]["params"]["map"] == "Carla/Maps/Town01_Opt"


@NEEDS_CONTRACT
def test_a_map_of_map_len_max_printable_characters_records_and_the_bound_is_inject_s_param_len_max(tmp_path, stand_ins):
    """The map's bound is the scenario entry's string limit (inject.py's PARAM_LEN_MAX): a map of exactly that length
    records and the manifest line carries it whole."""
    assert enc.MAP_LEN_MAX == _inject_limits()["PARAM_LEN_MAX"]
    name = "Carla/Maps/" + "x" * (enc.MAP_LEN_MAX - len("Carla/Maps/"))
    rc, take = make_take(tmp_path)
    retake(take, edit_capture=lambda c: c.update(map=name))
    res, out = record(tmp_path, take)
    assert res["recorded"] is True, res["verify"]["ok_terms"]
    got = json.loads((out / "manifest-line.json").read_text(encoding="ascii"))["source"]["params"]["map"]
    assert got == name and len(got) == enc.MAP_LEN_MAX


@NEEDS_CONTRACT
@pytest.mark.parametrize("key,value", [("elapsed_s", "x"), ("elapsed_s", None), ("elapsed_s", float("nan")), ("elapsed_s", True),
                                       ("frame", "7"), ("t_cur_ns", None), ("t_vals_ns", 1.5), ("i", True)])
def test_a_step_whose_counters_or_elapsed_time_are_of_another_type_is_a_refusal_with_exit_2(tmp_path, stand_ins, capsys, key,
                                                                                            value):
    """i, frame, t_vals_ns and t_cur_ns are integers (a bool is not one) and elapsed_s a finite number, or the take is
    refused naming the step, before anything is written, and main exits 2 with no traceback."""
    rc, take = make_take(tmp_path)
    retake(take, edit_steps=lambda steps: steps[1].update({key: value}))
    with pytest.raises(enc.EncodeError, match=r"step 1 of steps.jsonl: %s " % key):
        record(tmp_path, take)
    stand_ins.setattr(enc, "load_contract", lambda: synthetic_contract(compiled=True))
    capsys.readouterr()
    assert enc.main(["record", "--take", str(take), "--name", NAME, "--root", str(tmp_path / "recs")]) == 2
    err = capsys.readouterr().err
    assert err.startswith("encode10.py: refused: ") and "Traceback" not in err
    assert not (tmp_path / "rec").exists() and not (tmp_path / "recs").exists()


@NEEDS_CONTRACT
def test_record_refuses_a_step_whose_vector_is_not_three_numbers_and_names_the_step(tmp_path, stand_ins):
    rc, take = make_take(tmp_path)
    retake(take, edit_steps=lambda steps: steps[5].update(fwd=steps[5]["fwd"][:2]))
    with pytest.raises(enc.EncodeError, match=r"step 5\b.*fwd"):
        record(tmp_path, take)
    assert not (tmp_path / "rec").exists()


@NEEDS_CONTRACT
def test_record_refuses_a_take_whose_take_sha256_does_not_hold_or_lists_other_files(tmp_path, stand_ins):
    rc, take = make_take(tmp_path)
    steps = (take / "steps.jsonl").read_text(encoding="ascii")
    (take / "steps.jsonl").write_text(steps.replace('"seg":"passive"', '"seg": "passive"', 1), encoding="ascii")
    with pytest.raises(enc.EncodeError, match="does not hold for steps.jsonl"):
        record(tmp_path, take)
    (take / "steps.jsonl").write_text(steps, encoding="ascii")
    sums = (take / "take.sha256").read_text(encoding="ascii")
    lines = sums.splitlines(True)
    for bad in ("".join([lines[1], lines[0], lines[2]]), "".join(lines[:2])):
        (take / "take.sha256").write_text(bad, encoding="ascii")
        with pytest.raises(enc.EncodeError, match="lists"):
            record(tmp_path, take)
    assert not (tmp_path / "rec").exists()


@NEEDS_CONTRACT
def test_record_refuses_a_take_whose_script_is_not_empty(tmp_path, stand_ins):
    rc, take = make_take(tmp_path)
    (take / "script.jsonl").write_bytes(b'{"seg":"launch","t_s":0.0}\n')
    retake(take)
    with pytest.raises(enc.EncodeError, match="script.jsonl is not empty"):
        record(tmp_path, take)


@NEEDS_CONTRACT
def test_record_refuses_a_refused_take_and_a_0_10_0_take(tmp_path, stand_ins):
    rc, take = make_take(tmp_path, curve_read=fake.FAKE_SHIPPED)
    assert rc == 1
    with pytest.raises(enc.EncodeError, match="refused"):
        record(tmp_path, take)
    rc, take = make_take(tmp_path / "b")
    retake(take, edit_capture=lambda c: c.update(server_version="0.10.0", client_version="0.10.0", role_name="ego_vehicle"),
           edit_steps=lambda steps: [s.pop("transform") for s in steps])
    with pytest.raises(enc.EncodeError):
        record(tmp_path / "b", take)
    assert not (tmp_path / "rec").exists() and not (tmp_path / "b" / "rec").exists()


@NEEDS_CONTRACT
def test_record_refuses_a_value_outside_slice_dbc_s_range_and_names_the_step(tmp_path, stand_ins):
    rc, take = make_take(tmp_path)
    retake(take, edit_steps=lambda steps: steps[12].update(a=[-40.0 * f for f in steps[12]["fwd"]]))
    with pytest.raises(enc.EncodeError, match=r"step 12\b.*LongAccel"):
        record(tmp_path, take)


@NEEDS_CONTRACT
def test_record_refuses_a_step_that_advances_the_simulation_by_other_than_one_step(tmp_path, stand_ins):
    """The encoder holds each step's simulation advance to one step (sendpolicy.step_advance_ns) and names the first step that
    is not; here steps 120 on advance 0.02 s each, with the record's RTF made to agree with the steps, so only the advance is
    wrong."""
    rc, take = make_take(tmp_path)
    steps = read_steps(take)
    for k in range(120, len(steps)):
        steps[k]["elapsed_s"] = steps[119]["elapsed_s"] + 0.02 * (k - 119)
    rtf = sendpolicy.rtf_summary([s["elapsed_s"] for s in steps], [s["t_cur_ns"] for s in steps], policy().step_ns)
    assert rtf["max"] <= 1 and rtf["min"] > 0
    retake(take, edit_capture=lambda c: c.update(rtf=rtf), edit_steps=lambda s: s.__setitem__(slice(None), steps))
    with pytest.raises(enc.EncodeError, match=r"step 120 advances the simulation by 20000000 ns, not one step"):
        record(tmp_path, take)
    assert not (tmp_path / "rec").exists()


@NEEDS_CONTRACT
def test_record_refuses_a_take_with_a_gap(tmp_path, stand_ins):
    rc, take = make_take(tmp_path, tick_wall_ns=lambda k: 80 * MS if k == 30 else 50 * MS)
    assert rc == 0
    with pytest.raises(enc.EncodeError, match="gap"):
        record(tmp_path, take)


@NEEDS_CONTRACT
def test_record_refuses_an_rtf_max_above_1_and_an_rtf_min_not_above_0(tmp_path, stand_ins):
    """The follower's pacing (a step current no sooner than the pacing interval after the last) keeps a take's RTF at or
    under 1, so the max refusal is held with a take whose steps from 100 on became current 10 ms sooner (one step in 40 ms
    of wall time); the min refusal, which no step that advances one step in a positive wall time reaches, with sendpolicy's
    summary standing in."""
    rc, take = make_take(tmp_path)
    retake(take, edit_steps=lambda steps: [s.update(t_cur_ns=s["t_cur_ns"] - 10 * MS) for s in steps[100:]])
    with pytest.raises(enc.EncodeError, match=r"RTF max 1\.25 is above 1"):
        record(tmp_path, take)
    rc, take = make_take(tmp_path / "b")
    stand_ins.setattr(enc.sendpolicy, "rtf_summary", lambda elapsed, t_cur, step_ns: {"min": 0.0, "mean": 1.0, "max": 1.0})
    with pytest.raises(enc.EncodeError, match=r"RTF min 0\.0 is not above 0"):
        record(tmp_path / "b", take)
    assert not (tmp_path / "rec").exists() and not (tmp_path / "b" / "rec").exists()


@NEEDS_CONTRACT
def test_record_refuses_a_take_whose_capture_or_directory_names_another_recording(tmp_path, stand_ins):
    """Both halves of the name rule: the capture's own name, and the take directory's, are each the recording's."""
    rc, take = make_take(tmp_path)
    retake(take, edit_capture=lambda c: c.update(name="20261120-carla10-2"))
    with pytest.raises(enc.EncodeError, match="name"):
        record(tmp_path, take)
    rc, take = make_take(tmp_path / "b")
    moved = take.with_name("20261120-carla10-2")
    take.rename(moved)
    with pytest.raises(enc.EncodeError, match="name"):
        record(tmp_path / "b", moved)
    assert not (tmp_path / "rec").exists() and not (tmp_path / "b" / "rec").exists()


@NEEDS_CONTRACT
def test_record_refuses_a_name_that_is_not_the_take_s_and_an_existing_directory(tmp_path, stand_ins):
    rc, take = make_take(tmp_path)
    with pytest.raises(enc.EncodeError, match="name"):
        enc.record(take, tmp_path / "rec" / "20261120-carla10-2", "20261120-carla10-2", contract=synthetic_contract(compiled=True))
    out = tmp_path / "rec2" / NAME
    out.mkdir(parents=True)
    (out / "mine").write_text("x", encoding="ascii")
    with pytest.raises(FileExistsError):
        enc.record(take, out, NAME, contract=synthetic_contract(compiled=True))
    assert [p.name for p in out.iterdir()] == ["mine"]


@NEEDS_CONTRACT
@pytest.mark.parametrize("fault,term", [("swap", "regenerated_identical"), ("channel", "python_can_reader"),
                                        ("missing-frame", "no_period_errors"), ("gear-frame", "within_half_lsb"),
                                        ("fractional-ms", "no_period_errors")])
def test_verify_fails_the_term_a_damaged_log_breaks(tmp_path, stand_ins, fault, term):
    rc, take = make_take(tmp_path)
    res, out = record(tmp_path, take)
    assert res["verify"]["ok"] is True
    pol, db = policy(), tsc.FakeDb()
    dyn_id = "%03X" % db.get_message_by_name(pol.dyn_msg).frame_id
    gear_id = "%03X" % db.get_message_by_name(pol.gear_msg).frame_id
    log = out / "carla.log"
    lines = log.read_text(encoding="ascii").splitlines(True)
    ids = [ln.split(" ")[2].split("#")[0] for ln in lines]
    if fault == "swap":
        lines[3], lines[4] = lines[4], lines[3]
    elif fault == "channel":
        k = len(lines) // 2
        lines[k] = lines[k].replace(" vcan0 ", " vcan1 ", 1)
    elif fault == "gear-frame":
        k = next(k for k, ln in enumerate(lines) if ids[k] == gear_id and ln.split("#")[1].startswith("00"))
        lines[k] = lines[k].replace("#00", "#01", 1)
    elif fault == "fractional-ms":                          # 0.4 ms late: the same whole millisecond, so only that check sees it
        stamp, rest = lines[10][1:].split(")", 1)
        sec, usec = stamp.split(".")
        lines[10] = "(%s.%06d)%s" % (sec, int(usec) + 400, rest)
    else:
        k = next(k for k in range(20, len(lines)) if ids[k] == dyn_id)
        del lines[k]
    log.write_text("".join(lines), encoding="ascii")
    v = enc.verify(out, synthetic_contract(compiled=True))
    assert v["ok_terms"][term] is False and v["ok"] is False


@NEEDS_CONTRACT
def test_verify_fails_within_half_lsb_on_a_value_three_quarters_of_an_lsb_off(tmp_path, stand_ins):
    """A take with no steer and no yaw rate holds YawRate at zero in every frame, exactly; one frame decoded 0.75 LSB off it
    is past half an LSB and inside a whole one."""
    rc, take = make_take(tmp_path)
    retake(take, edit_steps=lambda steps: [s.update(steer=0.0, w=[0.0, 0.0, 0.0]) for s in steps])
    res, out = record(tmp_path, take)
    assert res["verify"]["ok_terms"]["within_half_lsb"] is True, res["verify"]["cantools_decode"]
    pol = policy()
    db = tsc.FakeDb()
    dyn = db.get_message_by_name(pol.dyn_msg)
    lsb = next(sig.scale for sig in dyn.signals if sig.name == "YawRate")
    seen: List[int] = []

    class OffDb(tsc.FakeDb):
        def decode_message(self, fid, data, decode_choices=False):
            got = tsc.FakeDb.decode_message(self, fid, data, decode_choices)
            if fid == dyn.frame_id:
                seen.append(fid)
                if len(seen) == 3:
                    got = dict(got, YawRate=float(got["YawRate"]) + 0.75 * lsb)
            return got
    stand_ins.setattr(enc, "load_dbc", lambda contract, path=None: OffDb())
    v = enc.verify(Path(res["dir"]), synthetic_contract(compiled=True))
    assert len(seen) > 3 and v["ok_terms"]["within_half_lsb"] is False and v["ok"] is False, v["cantools_decode"]


@NEEDS_CONTRACT
def test_verify_fails_python_can_reader_when_the_reader_passes_over_a_line(tmp_path, stand_ins):
    """A line the reader passes over without an error (python-can's log reader skips what it cannot parse; the stand-in
    here does too) still fails python_can_reader: the frames it read are not the log's lines."""
    rc, take = make_take(tmp_path)
    res, out = record(tmp_path, take)
    log = out / "carla.log"
    lines = log.read_text(encoding="ascii").splitlines(True)
    log.write_text("".join(lines[:5] + ["not a frame\n"] + lines[5:]), encoding="ascii")
    pattern = re.compile(r"\(\d{10}\.\d{6}\) \w+ [0-9A-F]{3}#[0-9A-F]*")

    def skipping_reader(path):
        kept = tmp_path / "kept.log"
        kept.write_text("".join(ln for ln in Path(path).read_text(encoding="ascii").splitlines(True) if pattern.fullmatch(ln.rstrip("\n"))),
                        encoding="ascii")
        return tsc.fake_read_log(kept)
    stand_ins.setattr(enc, "read_log", skipping_reader)
    v = enc.verify(out, synthetic_contract(compiled=True))
    assert v["python_can_reader"]["error"] is None and v["python_can_reader"]["frames"] == len(lines)
    assert v["python_can_reader"]["lines"] == len(lines) + 1
    assert v["ok_terms"]["python_can_reader"] is False and v["ok"] is False


@NEEDS_CONTRACT
def test_verify_regenerates_the_log_from_the_recording_s_steps_alone(tmp_path, stand_ins):
    """Under g1 and d1 the recording is made from the take alone: verify re-makes the log from the recording's steps.jsonl,
    so a step changed there (the steer of one step) fails regenerated_identical."""
    rc, take = make_take(tmp_path)
    res, out = record(tmp_path, take)
    steps = read_steps(out)
    k = next(k for k, s in enumerate(steps) if abs(s["steer"]) > 0.1)
    steps[k]["steer"] = -steps[k]["steer"]
    (out / "steps.jsonl").write_text("".join(json.dumps(s, separators=(",", ":")) + "\n" for s in steps), encoding="ascii")
    v = enc.verify(out, synthetic_contract(compiled=True))
    assert v["ok_terms"]["regenerated_identical"] is False and v["ok"] is False


@NEEDS_CONTRACT
def test_verify_s_gear_term_is_reverse_exactly_in_gear_minus_1(tmp_path, stand_ins):
    """gear_agrees keeps encode010.py's meaning under g1: a recording's step with reverse set in gear 0 fails it."""
    rc, take = make_take(tmp_path)
    res, out = record(tmp_path, take)
    steps = read_steps(out)
    steps[30]["reverse"] = True
    (out / "steps.jsonl").write_text("".join(json.dumps(s, separators=(",", ":")) + "\n" for s in steps), encoding="ascii")
    v = enc.verify(out, synthetic_contract(compiled=True))
    assert v["ok_terms"]["gear_agrees"] is False and v["ok"] is False


@NEEDS_CONTRACT
def test_a_failed_verify_leaves_no_manifest_line_and_renames_the_recording(tmp_path, stand_ins):
    rc, take = make_take(tmp_path)
    retake(take, edit_steps=lambda steps: [s.update(w=[s["w"][0], s["w"][1], 3.0 * s["w"][2]]) for s in steps])
    res, out = record(tmp_path, take)
    assert res["recorded"] is False and not out.exists()
    failed = out.with_name(out.name + ".failed")
    assert sorted(p.name for p in failed.iterdir()) == ["carla.log", "carla.log.sha256", "steps.jsonl", "summary.json"]


@NEEDS_CONTRACT
def test_a_record_that_stops_once_its_directory_exists_is_renamed_failed_with_no_manifest_line(tmp_path, stand_ins):
    """sigsim's rule for any stop but a failed verify: an error in verify, or in writing the manifest line itself, leaves
    <name>.failed with no manifest line and no summary, and the error propagates."""
    rc, take = make_take(tmp_path)

    def stopped(rec_dir, contract=None):
        raise RuntimeError("stopped in verify")
    with stand_ins.context() as m:
        m.setattr(enc, "verify", stopped)
        with pytest.raises(RuntimeError, match="stopped in verify"):
            record(tmp_path, take)
    out = tmp_path / "rec" / NAME
    failed = out.with_name(NAME + ".failed")
    assert not out.exists() and sorted(p.name for p in failed.iterdir()) == ["carla.log", "carla.log.sha256", "steps.jsonl"]
    real = enc._write_bytes

    def full_disk(path, data):
        real(path, data)
        if path.name == "manifest-line.json":
            raise OSError("no space left after the manifest line")
    stand_ins.setattr(enc, "_write_bytes", full_disk)
    with pytest.raises(OSError, match="no space"):
        record(tmp_path / "b", take)
    out = tmp_path / "b" / "rec" / NAME
    failed = out.with_name(NAME + ".failed")
    assert not out.exists() and "manifest-line.json" not in [p.name for p in failed.iterdir()]


@NEEDS_CONTRACT
def test_main_exits_1_and_prints_the_json_when_a_record_or_a_verify_fails(tmp_path, stand_ins, capsys):
    """Exit 1 is a recording that failed verify (a refusal is 2): a take whose yaw rate is three times the model's, through
    record, and a good recording whose log was damaged after, through verify."""
    stand_ins.setattr(enc, "load_contract", lambda: synthetic_contract(compiled=True))
    rc, take = make_take(tmp_path)
    retake(take, edit_steps=lambda steps: [s.update(w=[s["w"][0], s["w"][1], 3.0 * s["w"][2]]) for s in steps])
    capsys.readouterr()
    assert enc.main(["record", "--take", str(take), "--name", NAME, "--root", str(tmp_path / "bad")]) == 1
    res = json.loads(capsys.readouterr().out)
    assert res["recorded"] is False and res["verify"]["ok"] is False and (tmp_path / "bad" / (NAME + ".failed")).is_dir()
    rc, take = make_take(tmp_path / "b")
    assert enc.main(["record", "--take", str(take), "--name", NAME, "--root", str(tmp_path / "ok")]) == 0
    log = tmp_path / "ok" / NAME / "carla.log"
    lines = log.read_text(encoding="ascii").splitlines(True)
    lines[3], lines[4] = lines[4], lines[3]
    log.write_text("".join(lines), encoding="ascii")
    capsys.readouterr()
    assert enc.main(["verify", str(tmp_path / "ok" / NAME)]) == 1
    v = json.loads(capsys.readouterr().out)
    assert v["ok"] is False and v["ok_terms"]["regenerated_identical"] is False


def test_main_refuses_with_exit_2_when_there_is_no_generation(tmp_path, capsys, monkeypatch):
    def no_generation():
        raise vf.ContractError("no generated contract")
    monkeypatch.setattr(enc, "load_contract", no_generation)
    assert enc.main(["verify", str(tmp_path / NAME)]) == 2
    err = capsys.readouterr().err
    assert err.startswith("encode10.py: refused: ") and "no generated contract" in err and "Traceback" not in err


def test_all_frames_accepted_wants_at_least_one_frame():
    good = dict(regenerated_identical=True, per_message={"m": 2}, expected={"m": 2}, period_errors=0, within_half_lsb=True,
                python_can_ok=True, gear_ok=True)
    assert enc.verify_terms(stats=types.SimpleNamespace(frames=0, accepted=0), **good)["all_frames_accepted"] is False
    terms = enc.verify_terms(stats=types.SimpleNamespace(frames=3, accepted=3), **good)
    assert list(terms) == list(enc.OK_TERMS) and all(terms.values())


@NEEDS_CONTRACT
def test_verify_is_not_ok_when_the_log_s_sha256_file_does_not_hold(tmp_path, stand_ins):
    rc, take = make_take(tmp_path)
    res, out = record(tmp_path, take)
    (out / "carla.log.sha256").write_text("%s  carla.log\n" % ("0" * 64), encoding="ascii")
    v = enc.verify(out, synthetic_contract(compiled=True))
    assert all(v["ok_terms"].values()) and v["log_sha256_file_holds"] is False and v["ok"] is False


@NEEDS_CONTRACT
def test_main_refuses_with_exit_2_and_no_traceback(tmp_path, stand_ins, capsys, monkeypatch):
    rc, take = make_take(tmp_path)
    stand_ins.setattr(enc, "load_contract", lambda: synthetic_contract(compiled=True))
    (tmp_path / "recs" / NAME).mkdir(parents=True)
    assert enc.main(["record", "--take", str(take), "--name", NAME, "--root", str(tmp_path / "recs")]) == 2
    err = capsys.readouterr().err
    assert err.startswith("encode10.py: refused: ") and "Traceback" not in err
    for bad in ("20261120-carla010-1", "20261120-carla-1"):
        with pytest.raises(SystemExit) as exc:
            enc.main(["record", "--take", str(take), "--name", bad, "--root", str(tmp_path / "x")])
        assert exc.value.code == 2
    sigsim = importlib.import_module("sigsim")
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.setattr(sigsim, "REPO", repo)
    with pytest.raises(SystemExit) as exc:
        enc.main(["record", "--take", str(take), "--name", NAME, "--root", str(repo / "sdv")])
    assert exc.value.code == 2 and "inside the repository" in capsys.readouterr().err
    assert enc.main(["record", "--take", str(take), "--name", NAME, "--root", str(tmp_path / "ok")]) == 0
    assert enc.main(["verify", str(tmp_path / "ok" / NAME)]) == 0


@NEEDS_CONTRACT
def test_a_capture_json_that_is_not_an_object_is_a_refusal_with_exit_2(tmp_path, stand_ins, capsys):
    rc, take = make_take(tmp_path)
    (take / "capture.json").write_text("[]", encoding="utf-8")
    retake(take)
    stand_ins.setattr(enc, "load_contract", lambda: synthetic_contract(compiled=True))
    capsys.readouterr()
    assert enc.main(["record", "--take", str(take), "--name", NAME, "--root", str(tmp_path / "recs")]) == 2
    err = capsys.readouterr().err
    assert err.startswith("encode10.py: refused: ") and "capture.json is not an object" in err and "Traceback" not in err
    assert not (tmp_path / "recs").exists()


def test_a_recording_under_the_default_root_keeps_the_home_relative_path(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    out = tmp_path / "sdv-recordings" / NAME
    assert enc.log_path_shown(out) == "~/sdv-recordings/%s/carla.log" % NAME


def test_the_encoder_s_docstring_names_its_refusals_its_terms_and_what_it_does_not_show():
    doc = " ".join((enc.__doc__ or "").split())
    for words in ("carla10-autoware", 'LIVE_DEFAULT_PROFILE["carla10-autoware"]', "carla10-taxi", "follow10.STEP_KEYS",
                  "FLAT_CURVE", "ZERO_CONTROL", "TEARDOWN", "ego-gone", "PROFILE-NOT-COMPILED", "regenerated_identical",
                  "gear_agrees", "the take alone", "encode10.py: refused: ", "DOES NOT DEMONSTRATE",
                  "get_velocity()'s point", "gear slot is 0"):
        assert words in doc, words


# --- the real generation (each test skipped on a generation without the run type) -----------------------------------

@NEEDS_CONTRACT
def test_the_real_generation_names_what_the_synthetic_contract_assumes():
    if RUN_TYPE not in GEN.LIVE_DEFAULT_PROFILE:
        pytest.skip("this generation has no %s run type: it is older than profile 6" % RUN_TYPE)
    pid = GEN.LIVE_DEFAULT_PROFILE[RUN_TYPE]
    row = {int(r["id"]): r for r in GEN.PROFILES}[pid]
    assert pid == 6 and row["source_vehicle"] == "carla10-taxi" and row["envelope"] == "carla10"
    assert enc.profile_of(GEN)[:2] == (6, row) and enc.profile_of(GEN)[2] is (6 in GEN.COMPILED_PROFILE_IDS)


@NEEDS_CONTRACT
@NEEDS_SIM_VENV
def test_record_and_verify_with_cantools_and_python_can_against_the_real_generation(tmp_path):
    """End to end in the sim venv on the real generation: recorded and verified, with the
    generated profile's compilation status checked; a damaged log fails regenerated_identical."""
    if RUN_TYPE not in GEN.LIVE_DEFAULT_PROFILE:
        pytest.skip("this generation has no %s run type: it is older than profile 6" % RUN_TYPE)
    rc, take = make_take(tmp_path)
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", SDV_GEN=str(vf.contract_path().parent))

    def run(*args):
        return subprocess.run([str(SIM_PY), str(CARLA10 / "encode10.py")] + [str(a) for a in args], capture_output=True,
                              text=True, env=env, cwd=str(REPO))
    p = run("record", "--take", take, "--name", NAME, "--root", tmp_path / "recs")
    assert p.returncode == 0, p.stderr[-3000:]
    out = tmp_path / "recs" / NAME
    compiled = 6 in GEN.COMPILED_PROFILE_IDS
    assert ("PROFILE-NOT-COMPILED" in p.stderr) is (not compiled)
    v = run("verify", out)
    assert v.returncode == 0 and json.loads(v.stdout)["ok"] is True, v.stdout[-3000:]
    log = out / "carla.log"
    text = log.read_text(encoding="ascii")
    first = text.splitlines()[0]
    log.write_text(text.replace(first, first[:-1] + ("0" if first[-1] != "0" else "1"), 1), encoding="ascii")
    v = run("verify", out)
    assert v.returncode == 1 and json.loads(v.stdout)["ok_terms"]["regenerated_identical"] is False


# =================================================================================================================
# CI and README.md (CI's mypy list; the README's encoder section)
# =================================================================================================================

def test_ci_s_mypy_command_names_carla10_iso_beside_carla010_iso():
    text = TOOLING.read_text(encoding="utf-8")
    lines = text.splitlines()
    start = next(i for i, ln in enumerate(lines) if ln.strip().startswith("mypy --no-incremental --exclude"))
    words: List[str] = []
    for ln in lines[start:]:
        words += ln.strip().rstrip("\\").split()
        if not ln.rstrip().endswith("\\"):
            break
    assert "sdv/carla10" in words and "sdv/sim/carla010_iso.py" in words
    assert words.index("sdv/sim/carla10_iso.py") == words.index("sdv/sim/carla010_iso.py") + 1


def _section(text: str, heading: str) -> str:
    start = text.index("\n## %s\n" % heading) + 1
    nxt = text.find("\n## ", start + 3)
    return text[start:nxt + 1 if nxt >= 0 else len(text)]


def test_the_readme_s_encoder_section_is_its_own_at_the_end_and_names_both_files():
    """One section of its own, after the file's last heading (the take side's test holds that heading right after the take
    side); a table naming both files; the run type, the profile, the law's form, the gear slot, the point, and what it does
    not show; no figure the results guard would question."""
    text = README.read_text(encoding="utf-8")
    heads = re.findall(r"^## (.+)$", text, re.M)
    assert heads[-2:] == ["What this does not show", "The encoder"], heads
    sec = _section(text, "The encoder")
    rows = re.findall(r"^\| ([^|]+) \| ([^|]+) \|$", sec, re.M)
    assert rows[0] == ("file", "what") and [r[0].strip() for r in rows[1:]] == ["`encode10.py`", "`../sim/carla10_iso.py`"]
    flat = " ".join(sec.split())
    for words in ("carla10-autoware", "profile 6", "carla10-taxi", "k1 x s + k2 x s x |v|", "PROBED", "gear slot is 0",
                  "`get_velocity()`'s point", "INFERRED", "teardown form", "`ego-gone`", "PROFILE-NOT-COMPILED",
                  "encode10.py record --take", "encode10.py verify", "the take alone", "does not show", "never compared"):
        assert words in flat, words
    guard = _load("carla10enc_results_guard", REPO / "scripts" / "ci" / "results_guard.py")
    assert [m.group(0) for m in guard.FIGURE.finditer(sec)] == []


def test_the_encoder_s_files_are_ascii_with_lf_line_ends():
    for f in (ISO, ENCODER, README, TOOLING, Path(__file__)):
        data = f.read_bytes()
        assert b"\r" not in data and all(c < 128 for c in data), f
