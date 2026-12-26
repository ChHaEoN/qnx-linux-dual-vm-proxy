"""hard-brake-hazard v2 (sdv/apps/hard-brake-hazard/hazard_v2.py) and its PC replay (tests/fixtures/ota5-replay).

v2 is v1's hazard.py edited in two whole lines (APP_VERSION 1.0.0 -> 2.0.0, DECEL_ON_MPS2 4.0 -> 3.5), the way the
drill makes its versions; v1's file is untouched, so the drill and the manifest's v1 pin hold as they were.

The PC replay is the fixture moderate-stop.candump: sigsim's seed-1 drive with its hard brake replaced by a stop at
3.75 m/s^2 (make_replay.py's docstring gives the transform). It is decoded here with the standard library (slice.dbc's
two signals are little-endian int16 at fixed offsets) and fed to each version's App event by event, as app.py feeds the
core (every value through float32, as the databroker stores it; a heartbeat every second; every Actuate answered ok),
and to sdv/stack/replaycheck.py's predict, the decision function a stack replay is judged by. PASS: under v1 the
hazard leaf stays false for the whole replay; under v2 it turns true inside the moderate stop and false again once the vehicle stands.

Three groups: the pure tests (v2's edit and decision, the replay through both versions) need nothing beyond the
standard library; the trip tests need the generated contract (sdv-out/gen) and regenerate the replay's model values
and segments with sigsim; the sim-venv test regenerates the log with cantools and compares it byte for byte.

A fourth group: make_replay.py record writes the replay as a sigsim recording directory marked
source.params.hazard_window "none"; its refusals are pure tests, its files are checked under the generated contract,
and the sim-venv test writes it twice and checks it.

Every number asserted is a design value of the app or of the transform, or a simulated vehicle value of the fixture;
none is a measurement. Does not demonstrate: an image of v2, the replay on a real stack, the twin or a board;
the Pi 5's HAZARD_LIGHTS_STATE; any timing.
"""
from __future__ import annotations

import difflib
import hashlib
import json
import math
import os
import re
import struct
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
APP_DIR = REPO / "sdv" / "apps" / "hard-brake-hazard"
STACK_DIR = REPO / "sdv" / "stack"
REPLAY_DIR = HERE / "fixtures" / "ota5-replay"
LOG = REPLAY_DIR / "moderate-stop.candump"
META = json.loads((REPLAY_DIR / "replay.json").read_text(encoding="utf-8"))
SIM_PY = Path(os.environ.get("SDV_SIM_VENV", "~/sdv-sim-venv")).expanduser() / "bin" / "python"

_saved = sys.dont_write_bytecode
sys.dont_write_bytecode = True
for _d in (str(APP_DIR), str(STACK_DIR), str(REPLAY_DIR)):
    if _d not in sys.path:
        sys.path.insert(0, _d)
import hazard  # noqa: E402
import hazard_v2  # noqa: E402
import make_replay  # noqa: E402
import replaycheck as rc  # noqa: E402
import vssframe as vf  # noqa: E402  (on sys.path through make_replay's sigsim import)

sys.dont_write_bytecode = _saved

V2 = hazard_v2.load()
IMG = "sha256:" + "ab" * 32

try:
    CONTRACT = vf.load_contract()
    _WHY = ""
except vf.ContractError as err:
    CONTRACT = None
    _WHY = str(err)
NEEDS_CONTRACT = pytest.mark.skipif(CONTRACT is None, reason="needs the generated contract: %s" % _WHY)
NEEDS_SIM_VENV = pytest.mark.skipif(
    not SIM_PY.exists(),
    reason="needs the sim venv ~/sdv-sim-venv built from sdv/sim/requirements.lock (sdv/sim/README.md; WSL Ubuntu-24.04)")

# slice.dbc's SliceDynamics (BO_ 256): LongVel at bit 0 and LongAccel at bit 16, both little-endian signed 16 bits,
# scales 0.01 and 0.001. A pin on purpose: the trip test checks the decode against the model through the contract.
DYN_ID, GEAR_ID = 0x100, 0x101
V_SIG, A_SIG = "LongVel", "LongAccel"
V_SCALE, A_SCALE = 0.01, 0.001
_LINE = re.compile(r"\((\d{10})\.(\d{6})\) vcan0 ([0-9A-F]{3})#([0-9A-F]{16})")


def _frames() -> List[Tuple[int, str, Dict[str, float]]]:
    """The fixture's dynamics frames as (t_ms, message, {signal: value}), the form replaycheck.predict takes."""
    out = []
    for line in LOG.read_text(encoding="ascii").splitlines():
        m = _LINE.fullmatch(line)
        assert m, line
        t_ms = int(m.group(1)) * 1000 + int(m.group(2)) // 1000
        can_id, data = int(m.group(3), 16), bytes.fromhex(m.group(4))
        assert can_id in (DYN_ID, GEAR_ID)
        if can_id == DYN_ID:
            v_raw, a_raw = struct.unpack_from("<hh", data, 0)
            out.append((t_ms, "SliceDynamics", {V_SIG: v_raw * V_SCALE, A_SIG: a_raw * A_SCALE}))
    return out


FRAMES = _frames()


def _window(label: str) -> Tuple[int, int]:
    rows = [s for s in META["segments"] if s[0] == label]
    assert len(rows) == 1
    return rows[0][1], rows[0][2]


def _replay(core: Any, after_stop: str = "end") -> Dict[str, Any]:
    """Feed the replay to one version's App as app.py does: subscribed, then each dynamics frame's velocity then
    acceleration (float32), a heartbeat at every whole second, every Actuate answered ok. Returns the actuations
    (t_ms, value) and the heartbeats' IsHazardRequested leaf (t_s, value)."""
    app = core.App(image_id=IMG, after_stop=after_stop)
    app.on_subscribed(0.0)
    acts: List[Tuple[int, bool]] = []
    leaf: List[Tuple[float, Any]] = []
    path = core.BRANCH + ".IsHazardRequested"
    beat = 1.0

    def heartbeat(t: float) -> None:
        for a in app.on_heartbeat(t):
            if isinstance(a, core.Publish):
                leaf.extend((t, val) for p, val, _dt in a.leaves if p == path)

    for t_ms, _name, dec in FRAMES:
        t = t_ms / 1000.0
        while beat < t:
            heartbeat(beat)
            beat += 1.0
        for p, val in ((core.INPUT_V, dec[V_SIG]), (core.INPUT_A, dec[A_SIG])):
            for a in app.on_input(p, rc.f32(val), t):
                if isinstance(a, core.Actuate):
                    acts.append((t_ms, a.value))
                    app.on_actuated(a.value, "ok", t)
    heartbeat(beat)
    return {"acts": acts, "leaf": leaf, "app": app}


# --- v2's edit ------------------------------------------------------------------------------------------

def test_v2_is_v1s_hazard_py_with_exactly_two_lines_changed():
    v1 = Path(hazard.__file__).read_text(encoding="utf-8")
    v2 = hazard_v2.edited_source(v1)
    changed = [d for d in difflib.ndiff(v1.splitlines(), v2.splitlines()) if d[:2] in ("- ", "+ ")]
    assert changed == ['- APP_VERSION = "1.0.0"', '+ APP_VERSION = "2.0.0"', "- DECEL_ON_MPS2 = 4.0", "+ DECEL_ON_MPS2 = 3.5"]


def test_v2s_constants_and_v1s_untouched():
    assert (V2.APP_VERSION, V2.DECEL_ON_MPS2, V2.DECEL_OFF_MPS2) == ("2.0.0", 3.5, 3.0)
    assert (hazard.APP_VERSION, hazard.DECEL_ON_MPS2, hazard.DECEL_OFF_MPS2) == ("1.0.0", 4.0, 3.0)
    assert V2.DECEL_OFF_MPS2 < V2.DECEL_ON_MPS2 < hazard.DECEL_ON_MPS2     # hysteresis kept, below v1's value
    for name in ("INPUTS", "HAZARD", "LEAF_PATHS", "WRITES", "ACTUATES", "INPUT_DEADLINE_S", "HEARTBEAT_S", "SCHEMA_VERSION",
                 "APP_NAME", "BRANCH", "LEAVES", "MONITOR_DISPLAY"):
        assert getattr(V2, name) == getattr(hazard, name), name
    assert V2 is not hazard and hazard_v2.MODULE_NAME not in sys.modules and sys.modules["hazard"] is hazard


def test_v1s_file_still_holds_the_drills_edit_lines_once():
    """The drill makes its 1.1.0 from v1's hazard.py (sdv/drill/build_drill.py's EDITS); v2 changes no line of it."""
    text = Path(hazard.__file__).read_text(encoding="utf-8")
    for old in ('\nAPP_VERSION = "1.0.0"\n', "\nDECEL_OFF_MPS2 = 3.0\n", "\nDECEL_ON_MPS2 = 4.0\n"):
        assert text.count(old) == 1 and text.splitlines().count(old.strip()) == 1, old


@pytest.mark.parametrize("mutate", ["missing", "doubled"])
def test_an_edit_line_that_does_not_stand_exactly_once_is_refused(tmp_path, mutate):
    text = Path(hazard.__file__).read_text(encoding="utf-8")
    line = "\nDECEL_ON_MPS2 = 4.0\n"
    bad = text.replace(line, "\nDECEL_ON_MPS2 = 4.5\n") if mutate == "missing" else text.replace(line, line + "DECEL_ON_MPS2 = 4.0\n")
    f = tmp_path / "hazard.py"
    f.write_text(bad, encoding="utf-8")
    with pytest.raises(hazard_v2.EditError, match="DECEL_ON_MPS2 = 4.0"):
        hazard_v2.load(f)


def test_stage_writes_the_edited_copy_outside_the_repo_and_refuses_inside(tmp_path):
    out = hazard_v2.stage(tmp_path)
    assert out == tmp_path / "hazard.py"
    assert out.read_bytes() == hazard_v2.edited_source(Path(hazard.__file__).read_text(encoding="utf-8")).encode("utf-8")
    with pytest.raises(hazard_v2.EditError, match="outside the repo"):
        hazard_v2.stage(REPLAY_DIR)
    with pytest.raises(hazard_v2.EditError, match="not a directory"):
        hazard_v2.stage(tmp_path / "absent")


def test_v2s_records_name_2_0_0():
    app = V2.App(image_id=IMG)
    app.on_subscribed(0.0)
    app.on_heartbeat(1.0)
    assert app.record(1.0)["app_version"] == "2.0.0" and app.record(1.0)["app"] == "hard-brake-hazard"


# --- v2's decision ----------------------------------------------------------------------------------

@pytest.mark.parametrize("v_sign", [1.0, -1.0])
def test_the_switch_on_edge_moved_from_4_0_to_3_5_in_both_directions(v_sign):
    v = 10.0 * v_sign

    def on(core: Any, decel: float) -> bool:
        return core.decide(False, core.deceleration(v, -decel * v_sign))

    above = math.nextafter(3.5, math.inf)
    assert (on(V2, 3.5), on(V2, above), on(V2, 3.75), on(V2, 4.0)) == (False, True, True, True)
    assert (on(hazard, 3.75), on(hazard, 4.0), on(hazard, math.nextafter(4.0, math.inf))) == (False, False, True)
    assert on(V2, 2.0) is False and on(hazard, 2.0) is False          # the slice's ordinary braking: neither


def test_v2s_release_is_v1s():
    for decel, kept in ((3.0, True), (math.nextafter(3.0, -math.inf), False), (2.0, False), (0.0, False)):
        assert V2.decide(True, decel) is kept and hazard.decide(True, decel) is kept
    assert V2.decide(True, math.nan) is True and V2.decide(False, math.inf) is False


# --- the replay ---------------------------------------------------------------------------------------

def test_the_fixture_is_the_log_its_metadata_names():
    assert META["log"] == LOG.name
    assert hashlib.sha256(LOG.read_bytes()).hexdigest() == META["log_sha256"]
    assert META["transform"] == {"replaced_segment": "hard brake", "segment": "moderate stop", "decel_mps2": 3.75, "v_target": 0.0}
    labels = [s[0] for s in META["segments"]]
    assert "hard brake" not in labels and labels.count("moderate stop") == 1
    assert hazard_v2.V2_DECEL_ON_MPS2 < make_replay.MODERATE_STOP_DECEL_MPS2 < hazard_v2.V1_DECEL_ON_MPS2


def test_the_replays_only_deceleration_above_ordinary_braking_is_the_moderate_stop():
    t0, t1 = _window("moderate stop")
    decel = [(t, hazard.deceleration(rc.f32(d[V_SIG]), rc.f32(d[A_SIG]))) for t, _n, d in FRAMES]
    outside = [x for t, x in decel if not t0 <= t < t1]
    inside = [x for t, x in decel if t0 <= t < t1]
    assert max(outside) <= 2.0                                    # sigsim's APPROACH_DECEL and REVERSE_BRAKE
    assert max(inside) == rc.f32(3.75) and max(x for _t, x in decel) == rc.f32(3.75)


def test_pass_v1_leaves_the_hazard_off_and_v2_switches_it_on_in_the_moderate_stop():
    t0, t1 = _window("moderate stop")
    r1, r2 = _replay(hazard), _replay(V2)
    # v1: no actuation at all, and every heartbeat's IsHazardRequested is false
    assert r1["acts"] == [] and r1["leaf"] and all(val is False for _t, val in r1["leaf"])
    # v2: on inside the stop, off again once the vehicle stands (at the stop's end, within one dynamics period)
    assert [val for _t, val in r2["acts"]] == [True, False]
    (t_on, _), (t_off, _) = r2["acts"]
    assert t0 <= t_on < t1 and t1 <= t_off <= t1 + 20
    on_beats = [t for t, val in r2["leaf"] if val is True]
    assert on_beats and all(t0 / 1000.0 <= t <= t1 / 1000.0 + 1.0 for t in on_beats)
    assert r2["app"].hazard_requested is False


def test_replaycheck_predict_agrees_with_the_apps():
    t0, t1 = _window("moderate stop")
    assert rc.predict(FRAMES, V_SIG, A_SIG, hazard) == []
    pred = rc.predict(FRAMES, V_SIG, A_SIG, V2)
    assert [(p["hazard"], p["trigger"]) for p in pred] == [(True, A_SIG), (False, V_SIG)]
    assert [p["t_rec_ms"] for p in pred] == [t for t, _v in _replay(V2)["acts"]]
    assert t0 <= pred[0]["t_rec_ms"] < t1


# --- the trip (the generated contract) ----------------------------------------------------------------

@NEEDS_CONTRACT
def test_the_transform_replaces_exactly_the_hard_brake():
    import sigsim
    su = sigsim.setup(CONTRACT)
    base = sigsim.script(sigsim.trip_params(make_replay.SEED, su.env), su.env)
    new = make_replay.segments(CONTRACT)
    diff = [(a, b) for a, b in zip(base, new) if a != b]
    assert len(base) == len(new) and len(diff) == 1
    old, seg = diff[0]
    assert (old.label, old.accel, old.v_target) == ("hard brake", su.env.braking_max, 0.0)
    assert (seg.label, seg.accel, seg.v_target, seg.d_target, seg.gear, seg.hold_ms) == ("moderate stop", 3.75, 0.0, None, None, 0)
    assert su.signals[:2] == (V_SIG, A_SIG)


@NEEDS_CONTRACT
def test_the_fixture_decodes_to_the_regenerated_trip_within_half_an_lsb():
    tr = make_replay.trip(CONTRACT)
    assert [list(s) for s in tr.segments] == META["segments"]
    import sigsim
    times = list(sigsim.sample_times(tr, tr.setup.dyn_msg))
    assert [t for t, _n, _d in FRAMES] == times
    for t, _n, d in FRAMES:
        v, a, _delta, _yaw = tr.sample(t)
        assert abs(d[V_SIG] - v) <= V_SCALE / 2 + 1e-9 and abs(d[A_SIG] - a) <= A_SCALE / 2 + 1e-9, t


# --- the log itself (the sim venv: cantools) -----------------------------------------------------------

@NEEDS_SIM_VENV
@NEEDS_CONTRACT
def test_the_log_regenerates_byte_for_byte_with_cantools():
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    env.pop("GIT_DIR", None)
    env.pop("GIT_WORK_TREE", None)
    out = subprocess.run([str(SIM_PY), "-B", str(REPLAY_DIR / "make_replay.py"), "check", str(REPLAY_DIR)],
                         capture_output=True, text=True, timeout=600, env=env)
    assert out.returncode == 0 and out.stdout.strip().endswith("check ok"), out.stdout + out.stderr


# --- the recording directory (make_replay.py record) ---------------------------------------------

REC_NAME = "20260101-sigsim-1-ota5stop"
REC_FILES = ["manifest-line.json", "sigsim.log", "sigsim.log.sha256", "summary.json"]


def _standin_files(out: Path) -> Dict[str, bytes]:
    """render_recording's stand-in for the pure tests of record: four files that name the directory, no sigsim run."""
    return {n: ("%s of %s\n" % (n, out.name)).encode("ascii") for n in make_replay.RECORDING_FILES}


def _tree(d: Path) -> Dict[str, bytes]:
    return {p.name: p.read_bytes() for p in sorted(d.iterdir())}


def test_the_recording_files_name_the_manifest_line_last():
    assert sorted(make_replay.RECORDING_FILES) == REC_FILES and make_replay.RECORDING_FILES[-1] == "manifest-line.json"


def test_record_writes_the_manifest_line_last_so_a_failed_write_leaves_no_line(tmp_path, monkeypatch):
    """The order of the writes themselves, not only the tuple's: the manifest line is the last file written, so a write
    that fails part way (here the summary's) leaves a directory with no manifest-line.json, which no reader takes for a
    recording."""
    monkeypatch.setattr(make_replay, "render_recording", _standin_files)
    real = Path.write_bytes
    order: List[str] = []

    def spy(self: Path, data: bytes) -> int:
        order.append(self.name)
        return real(self, data)

    monkeypatch.setattr(Path, "write_bytes", spy)
    make_replay.record(tmp_path / "a" / REC_NAME)
    assert order == list(make_replay.RECORDING_FILES) and order[-1] == "manifest-line.json"

    def failing(self: Path, data: bytes) -> int:
        if self.name == "summary.json":
            raise OSError("a write that fails")
        return real(self, data)

    monkeypatch.setattr(Path, "write_bytes", failing)
    out = tmp_path / "b" / REC_NAME
    with pytest.raises(OSError, match="a write that fails"):
        make_replay.record(out)
    assert out.is_dir() and not (out / "manifest-line.json").exists()


def test_record_refuses_an_out_that_exists_and_leaves_it_as_it_was(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(make_replay, "render_recording", _standin_files)
    out = tmp_path / REC_NAME
    out.mkdir()
    (out / "sigsim.log").write_bytes(b"theirs\n")
    assert make_replay.main(["record", str(out)]) == 1
    assert _tree(out) == {"sigsim.log": b"theirs\n"} and "exists" in capsys.readouterr().err
    a_file = tmp_path / "20260101-sigsim-1-afile"
    a_file.write_bytes(b"theirs\n")
    assert make_replay.main(["record", str(a_file)]) == 1 and a_file.read_bytes() == b"theirs\n"
    fresh = tmp_path / "parent" / REC_NAME
    assert make_replay.main(["record", str(fresh)]) == 0
    assert _tree(fresh) == _standin_files(fresh)


@pytest.mark.parametrize("where", ["repo", "sdv-out", "name", "name-tail"])
def test_record_refuses_a_directory_in_the_repo_or_one_whose_name_is_not_a_recordings(tmp_path, monkeypatch, capsys, where):
    """Inside the repository, sdv-out/ included (the repository root a stand-in under tmp_path, so a record that is not
    refused writes nothing into the work tree), and a name that is not [a-z0-9][a-z0-9-]{0,47}: wrong at its first
    character, or right at the start and wrong at the end (the whole name is matched)."""
    monkeypatch.setattr(make_replay, "render_recording", _standin_files)
    if where == "sdv-out":
        monkeypatch.setattr(make_replay, "REPO", tmp_path / "repo")
    out = {"repo": REPLAY_DIR / REC_NAME, "sdv-out": tmp_path / "repo" / "sdv-out" / REC_NAME,
           "name": tmp_path / "Not_A_Name", "name-tail": tmp_path / "20260101-sigsim-1_x"}[where]
    assert make_replay.main(["record", str(out)]) == 1
    assert not out.exists() and ("inside the repository" if where in ("repo", "sdv-out") else "is not") in capsys.readouterr().err


def test_check_on_a_recording_directory_names_every_changed_and_extra_file(tmp_path, monkeypatch, capsys):
    """`check DIR` on a recording directory (one with manifest-line.json), with no sim venv: it is checked against what
    record writes (render_recording, stubbed), never against the fixture's two files (render, stubbed to differ); a file
    changed is DIFFERS, a file more is EXTRA, and either fails the check."""
    monkeypatch.setattr(make_replay, "render_recording", _standin_files)
    monkeypatch.setattr(make_replay, "render", lambda: {make_replay.LOG_NAME: b"the fixture's log\n", make_replay.META_NAME: b"{}\n"})
    out = tmp_path / REC_NAME
    make_replay.record(out)
    capsys.readouterr()
    assert make_replay.main(["check", str(out)]) == 0
    text = capsys.readouterr().out
    assert text.strip().endswith("check ok") and "DIFFERS" not in text, text
    (out / "summary.json").write_bytes(b"{}\n")
    assert make_replay.main(["check", str(out)]) == 1
    text = capsys.readouterr().out
    assert "DIFFERS summary.json" in text and "EXTRA" not in text and text.strip().endswith("check failed"), text
    (out / "summary.json").write_bytes(_standin_files(out)["summary.json"])
    (out / "notes.txt").write_bytes(b"a stray file\n")
    assert make_replay.main(["check", str(out)]) == 1
    text = capsys.readouterr().out
    assert "EXTRA notes.txt" in text and "DIFFERS" not in text and text.strip().endswith("check failed"), text
    (out / "notes.txt").unlink()
    (out / ".hidden").write_bytes(b"a hidden stray file\n")                # a hidden file is EXTRA too
    assert make_replay.main(["check", str(out)]) == 1
    text = capsys.readouterr().out
    assert "EXTRA .hidden" in text and "DIFFERS" not in text and text.strip().endswith("check failed"), text


@pytest.mark.parametrize("name", ["sigsim.log", "sigsim.log.sha256", "summary.json"])
def test_check_on_a_recording_directory_that_lost_a_file_fails_naming_it(tmp_path, monkeypatch, capsys, name):
    """The acceptance is record, then check: a directory with its manifest line and one file gone is DIFFERS, not ok."""
    monkeypatch.setattr(make_replay, "render_recording", _standin_files)
    out = tmp_path / REC_NAME
    make_replay.record(out)
    (out / name).unlink()
    capsys.readouterr()
    assert make_replay.main(["check", str(out)]) == 1
    text = capsys.readouterr().out
    assert "DIFFERS %s" % name in text and text.strip().endswith("check failed"), text


def test_a_render_that_raises_leaves_no_directory_behind(tmp_path, monkeypatch):
    """Every file is rendered before out is made: a failed render (no contract, wrong interpreter) leaves nothing that a
    later record would refuse as existing."""
    def boom(out: Path) -> Dict[str, bytes]:
        raise RuntimeError("no contract")

    monkeypatch.setattr(make_replay, "render_recording", boom)
    out = tmp_path / REC_NAME
    with pytest.raises(RuntimeError, match="no contract"):
        make_replay.record(out)
    assert not out.exists()


def test_check_names_an_extra_subdirectory_and_record_resolves_and_expands_its_out(tmp_path, monkeypatch, capsys):
    """An extra subdirectory is EXTRA; the manifest line's path for a relative out is the resolved one; a quoted ~ out is
    expanded (the home a stand-in under tmp_path), not made literally under the working directory."""
    monkeypatch.setattr(make_replay, "render_recording", _standin_files)
    out = tmp_path / REC_NAME
    make_replay.record(out)
    (out / "sub").mkdir()
    capsys.readouterr()
    assert make_replay.main(["check", str(out)]) == 1
    text = capsys.readouterr().out
    assert "EXTRA sub" in text and "DIFFERS" not in text and text.strip().endswith("check failed"), text
    (tmp_path / "w").mkdir()
    monkeypatch.chdir(tmp_path / "w")
    assert make_replay.recorded_path(Path(REC_NAME)) == str((tmp_path / "w" / REC_NAME).resolve() / "sigsim.log")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    make_replay.record(Path("~/x/" + REC_NAME))
    assert (tmp_path / "x" / REC_NAME / "manifest-line.json").is_file() and not (tmp_path / "~").exists()


def test_record_refuses_a_relative_out_given_from_inside_the_repo(tmp_path, monkeypatch, capsys):
    """Out is resolved before it is held to the repository: a relative sdv-out/NAME given from the repository's
    root (a stand-in under tmp_path) is refused, and nothing is made."""
    monkeypatch.setattr(make_replay, "render_recording", _standin_files)
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.setattr(make_replay, "REPO", repo)
    monkeypatch.chdir(repo)
    assert make_replay.main(["record", "sdv-out/" + REC_NAME]) == 1
    assert "inside the repository" in capsys.readouterr().err and list(repo.iterdir()) == []


@NEEDS_CONTRACT
def test_the_recording_files_are_the_fixtures_log_a_marked_line_and_sigsims_summary(tmp_path):
    tr = make_replay.trip(CONTRACT)
    out = tmp_path / REC_NAME
    files = make_replay.recording_files(tr, LOG.read_bytes(), out)
    assert sorted(files) == REC_FILES
    assert files["sigsim.log"] == LOG.read_bytes() and hashlib.sha256(files["sigsim.log"]).hexdigest() == META["log_sha256"]
    assert files["sigsim.log.sha256"] == ("%s  sigsim.log\n" % META["log_sha256"]).encode("ascii")
    line = json.loads(files["manifest-line.json"])
    assert line["name"] == REC_NAME and files["manifest-line.json"].endswith(b"}\n")
    assert line["recording"] == {"path": str(out.resolve() / "sigsim.log"), "sha256": META["log_sha256"], "format": "candump-log"}
    params = line["source"]["params"]
    assert line["source"]["generator"] == "sigsim" and params["hazard_window"] == "none" and params["seed"] == 1
    # the drill's manifest schema holds a scenario entry's source.params to 8 keys, each an integer or a string of 64 at most
    assert len(params) <= 8 and all(isinstance(v, int) or (isinstance(v, str) and len(v) <= 64) for v in params.values())
    summ = json.loads(files["summary.json"])
    assert summ["name"] == REC_NAME and summ["trip"]["seed"] == 1 and summ["trip"]["segments"] == META["segments"]
    ids = [ln.split()[2].split("#")[0] for ln in LOG.read_text(encoding="ascii").splitlines()]
    assert summ["trip"]["messages"] == {tr.setup.dyn_msg: ids.count("%03X" % DYN_ID), tr.setup.gear_msg: ids.count("%03X" % GEAR_ID)}
    assert summ["replay"]["transform"] == META["transform"] and summ["replay"]["log_sha256"] == META["log_sha256"]
    assert summ["recorded"] is True
    # the line in sigsim's compact form, byte for byte
    assert files["manifest-line.json"] == (json.dumps(line, sort_keys=True, separators=(",", ":")) + "\n").encode()
    # under ~/sdv-recordings the line keeps that ~ form, as sigsim's record does
    home = make_replay.recording_files(tr, LOG.read_bytes(), Path("~/sdv-recordings").expanduser() / REC_NAME)
    assert json.loads(home["manifest-line.json"])["recording"]["path"] == "~/sdv-recordings/%s/sigsim.log" % REC_NAME
    # another parent: the same files but for the line's path
    other = make_replay.recording_files(tr, LOG.read_bytes(), tmp_path / "b" / REC_NAME)
    assert {n: other[n] for n in REC_FILES[1:]} == {n: files[n] for n in REC_FILES[1:]}
    other_line = json.loads(other["manifest-line.json"])
    assert other_line["recording"]["path"] != line["recording"]["path"]
    other_line["recording"]["path"] = line["recording"]["path"]
    assert other_line == line


@NEEDS_SIM_VENV
@NEEDS_CONTRACT
def test_record_writes_the_recording_directory_twice_identically_and_check_reads_it(tmp_path):
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    env.pop("GIT_DIR", None)
    env.pop("GIT_WORK_TREE", None)

    def run(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run([str(SIM_PY), "-B", str(REPLAY_DIR / "make_replay.py"), *args], capture_output=True, text=True,
                              timeout=600, env=env)

    a = tmp_path / "a" / REC_NAME
    out = run("record", str(a))
    assert out.returncode == 0, out.stdout + out.stderr
    first = _tree(a)
    assert sorted(first) == REC_FILES and hashlib.sha256(first["sigsim.log"]).hexdigest() == META["log_sha256"]
    chk = run("check", str(a))
    assert chk.returncode == 0 and chk.stdout.strip().endswith("check ok"), chk.stdout + chk.stderr
    again = run("record", str(a))
    assert again.returncode == 1 and _tree(a) == first, again.stdout + again.stderr
    for p in a.iterdir():
        p.unlink()
    a.rmdir()
    assert run("record", str(a)).returncode == 0 and _tree(a) == first, "written twice, identically"
    b = tmp_path / "b" / REC_NAME
    assert run("record", str(b)).returncode == 0
    same = [n for n in REC_FILES if n != "manifest-line.json"]
    assert {n: _tree(b)[n] for n in same} == {n: first[n] for n in same}
    (a / "summary.json").write_bytes(b"{}\n")
    bad = run("check", str(a))
    assert bad.returncode == 1 and "DIFFERS summary.json" in bad.stdout, bad.stdout + bad.stderr
    (b / "notes.txt").write_bytes(b"a stray file\n")
    stray = run("check", str(b))
    assert stray.returncode == 1 and "EXTRA notes.txt" in stray.stdout and "DIFFERS" not in stray.stdout, stray.stdout + stray.stderr
