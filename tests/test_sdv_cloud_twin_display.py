"""sdv/cloud/twin_display.py: the twin's collected vss shadow as the Display's telemetry record.

Known answers on synthetic documents; the record is fed to the Display's own reader (sdv/display/telemetry.py, loaded
by file, not changed) and held to its schema's field table. Nothing here opens a socket or starts the service.

Does not demonstrate: the Display's pages in a browser, a live view, or anything of the account.
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List

import pytest

REPO = Path(__file__).resolve().parents[1]
CLOUD = REPO / "sdv" / "cloud"
DISPLAY = REPO / "sdv" / "display"


def _load(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, str(path))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    saved = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
    finally:
        sys.dont_write_bytecode = saved
    return mod


TD = _load("sdv_cloud_twin_display_under_test", CLOUD / "twin_display.py")
TEL = _load("sdv_display_telemetry_for_twin_display", DISPLAY / "telemetry.py")

SPEED, GEAR, STEER = TD.SPEED, TD.GEAR, TD.STEERING
HAZARD = "Vehicle.Body.Lights.Hazard.IsSignaling"
T0 = 1798076520                                    # 2026-12-24 01:42:00 UTC, a synthetic collect time
REPORTED = {SPEED: 42.5, GEAR: 3, STEER: -12.25, "Vehicle.Chassis.Wheelbase": 2875,
            HAZARD: True}


def doc(reported: Any = None, at: Any = T0, **top: Any) -> Dict[str, Any]:
    """A shadow reply whose leaves the car reported at `at`."""
    held = dict(REPORTED) if reported is None else reported
    stamps = {k: {"timestamp": at} for k in held} if isinstance(held, dict) else {}
    return dict({"state": {"reported": held}, "metadata": {"reported": stamps}}, **top)


def put(directory: Path, document: Any, mtime: float = T0, local: bool = False) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    p = directory / "vss.json"
    p.write_text(document if isinstance(document, str) else json.dumps(document), encoding="utf-8")
    os.utime(str(p), (mtime, mtime))
    if local:
        (directory / "local-run.json").write_text('{"local": true}\n', encoding="ascii")
    return directory


class Clock:
    def __init__(self, t: float = T0 + 600.0) -> None:
        self.t, self.slept = t, []                 # type: ignore[var-annotated]

    def wall(self) -> float:
        return self.t

    def mono(self) -> float:
        return self.t - T0

    def sleep(self, s: float) -> None:
        self.slept.append(s)
        self.t += s


# ---------------------------------------------------------------------------------------------- the fields

def test_the_fields_come_from_their_leaves_by_the_displays_own_mapping() -> None:
    assert TD.fields_of(doc()) == {"speed_kmh": 42.5, "gear": "D", "hazard": "on", "steering_deg": -12.25}
    assert list(TD.fields_of(doc())) == ["speed_kmh", "gear", "hazard", "steering_deg"]
    rows: dict[str, dict[str, str]] = {}  # mapping.yaml, as test_sdv_display_pages.py reads it: two levels
    name = None
    for line in (DISPLAY / "mapping.yaml").read_text(encoding="utf-8").splitlines():
        if line and not line.startswith((" ", "#")) and line.endswith(":"):
            name = line[:-1]
            rows[name] = {}
        elif name and line.startswith("  ") and ":" in line:
            k, v = line.strip().split(":", 1)
            rows[name][k] = v.strip()
    twin = json.loads((REPO / "sdv" / "connector" / "twin_allowlist.json").read_text(encoding="utf-8"))
    held = set(re.findall(r'"(Vehicle\.[A-Za-z0-9.]+)"', json.dumps(twin)))
    # every row with a source in the stack whose leaf the twin holds, and no other
    assert TD.LEAVES == {field: row["vss"] for field, row in rows.items() if row["status"] in ("confirmed", "on-change") and row["vss"] in held}
    for field, (low, high) in TD.RANGES.items():
        assert (low, high) == TEL.NUMBERS[field]


@pytest.mark.parametrize("gear, want", [(1, "D"), (127, "D"), (-1, "R"), (-128, "R"), (0, None), (128, None), (-129, None),
                                        (1.0, None), (True, None), ("1", None), (None, None)])
def test_the_gear_is_d_above_zero_r_below_and_left_out_at_zero_or_outside_its_type(gear: Any, want: Any) -> None:
    assert TD.fields_of(doc({GEAR: gear})).get("gear") == want
    assert set(TD.fields_of(doc({GEAR: gear}))) <= {"gear"}


@pytest.mark.parametrize("value, want", [(True, "on"), (False, "off"), (None, None), (1, None), (0, None), ("true", None)])
def test_the_hazard_lights_are_on_or_off_by_a_bool_and_left_out_otherwise(value: Any, want: Any) -> None:
    assert TD.fields_of(doc({HAZARD: value})) == ({} if want is None else {"hazard": want})


@pytest.mark.parametrize("leaf, field, value, kept", [
    (SPEED, "speed_kmh", 0, True), (SPEED, "speed_kmh", 300, True), (SPEED, "speed_kmh", 300.5, False),
    (SPEED, "speed_kmh", -0.5, False), (SPEED, "speed_kmh", True, False), (SPEED, "speed_kmh", "42", False),
    (SPEED, "speed_kmh", None, False), (SPEED, "speed_kmh", [42], False), (SPEED, "speed_kmh", float("inf"), False),
    (STEER, "steering_deg", -90, True), (STEER, "steering_deg", 90.0, True), (STEER, "steering_deg", 90.5, False),
    (STEER, "steering_deg", -400, False), (STEER, "steering_deg", False, False), (STEER, "steering_deg", float("nan"), False),
])
def test_a_value_outside_its_rule_is_left_out_and_never_written_as_zero(leaf: str, field: str, value: Any, kept: bool) -> None:
    got = TD.fields_of(doc({leaf: value, GEAR: 1}))
    assert (field in got) is kept and got["gear"] == "D"
    if kept:
        assert got[field] == value and type(got[field]) is type(value)


@pytest.mark.parametrize("document", [None, [], "x", {}, {"state": None}, {"state": {"reported": []}}, {"state": {"desired": REPORTED}},
                                      {"reported": REPORTED}])
def test_a_document_without_a_reported_state_gives_no_field(document: Any) -> None:
    assert TD.fields_of(document) == {}


# ---------------------------------------------------------------------------------------------- the source

def test_the_source_says_snapshot_or_local_run_and_the_utc_minute_and_is_one_the_display_shows_as_a_replay() -> None:
    assert TD.source_of(T0, False) == "replay:twin-snapshot=20261224T0142Z"
    assert TD.source_of(T0 + 59, True) == "replay:local-run=20261224T0142Z"
    for local in (False, True):
        s = TD.source_of(T0, local)
        assert TEL.SOURCE_RE.fullmatch(s) and s.startswith("replay:") and not s.startswith("replay:seed=")
    js = (DISPLAY / "static" / "display.js").read_text(encoding="utf-8")
    assert "st.source.startsWith('replay:') ? 'replay'" in js, "the pages no longer label a replay: source as replayed data"


def test_the_collect_time_is_the_replys_own_timestamp_else_the_files_time(tmp_path: Path) -> None:
    assert TD.collected_at(doc(timestamp=T0 + 120), T0) == T0 + 120
    assert TD.collected_at(doc(), T0 + 0.9) == T0
    assert TD.collected_at(doc(timestamp="1798076520"), T0 + 60) == T0 + 60          # no int: the file's time
    assert TD.collected_at(doc(timestamp=True), T0 + 60) == T0 + 60
    for bad in (0, 5, TD.TIME_MAX, 10 ** 15, -T0):
        with pytest.raises(TD.DisplayError):
            TD.collected_at(doc(timestamp=bad), T0)
    with pytest.raises(TD.DisplayError):
        TD.collected_at(doc(), float("nan"))
    assert TD.load(put(tmp_path / "b", doc(), mtime=T0 + 60, local=True))[1] == "replay:local-run=20261224T0143Z"


def test_a_twins_snapshot_carries_the_time_the_car_reported_its_oldest_value_not_that_of_the_read(tmp_path: Path) -> None:
    old = doc(timestamp=T0 + 3 * 86400)
    old["metadata"]["reported"][SPEED]["timestamp"] = T0 + 180
    old["metadata"]["reported"]["Vehicle.Chassis.Wheelbase"]["timestamp"] = T0 - 86400                # not shown: not counted
    assert TD.load(put(tmp_path / "a", old, mtime=T0 + 3 * 86400)) == (
        {"speed_kmh": 42.5, "gear": "D", "hazard": "on", "steering_deg": -12.25}, "replay:twin-snapshot=20261224T0142Z")


# ---------------------------------------------------------------------------------------------- the record

def test_the_record_is_one_the_displays_reader_accepts_with_every_field_fresh_and_labelled() -> None:
    fields = TD.fields_of(doc())
    rec = TD.record(fields, TD.source_of(T0, False), 1, T0 + 600.0)
    assert rec == {"schema_version": 2, "seq": 1, "source": "replay:twin-snapshot=20261224T0142Z", "timestamp": T0 + 600.0,
                   "speed_kmh": 42.5, "gear": "D", "hazard": "on", "steering_deg": -12.25,
                   "sampled_at": {"speed_kmh": T0 + 600.0, "gear": T0 + 600.0, "hazard": T0 + 600.0, "steering_deg": T0 + 600.0},
                   "origin": {"speed_kmh": "twin:" + SPEED, "gear": "twin:" + GEAR, "hazard": "twin:" + HAZARD,
                              "steering_deg": "twin:" + STEER}}
    assert "heartbeat" not in rec, "a snapshot proves no board alive"
    schema = json.loads((DISPLAY / "schema" / "telemetry-v2.schema.json").read_text(encoding="utf-8"))
    assert set(rec) <= set(schema["properties"]) and set(schema["then"]["required"]) <= set(rec)
    tel = TEL.Telemetry()
    assert tel.ingest(json.dumps(rec).encode("ascii"), T0 + 600.0, 100.0) == "accepted"
    code, shown = tel.snapshot(100.1, T0 + 600.1)
    assert code == 200 and shown["source"] == rec["source"] and shown["stale"] == [] and shown["invalid"] == []
    assert {k: shown[k] for k in fields} == fields and shown["origin"] == rec["origin"] and shown["heartbeat"] == {}
    for label in rec["origin"].values():
        assert TEL.ORIGIN_RE.fullmatch(label)


def test_the_hold_keeps_the_displays_reader_fresh_and_each_record_is_a_new_one(tmp_path: Path) -> None:
    src = put(tmp_path / "in", doc(timestamp=T0))
    out = tmp_path / "telemetry.json"
    clock, tel, seen = Clock(), TEL.Telemetry(), []          # type: ignore[var-annotated]

    def sleep(s: float) -> None:
        if s == TD.WRITE_S:                         # the reader looks once between two writes
            seen.append(tel.ingest(out.read_bytes(), clock.wall(), clock.mono()))
            assert tel.snapshot(clock.mono() + s * 0.99, clock.wall() + s * 0.99)[0] == 200, "a value went stale between two writes"
        clock.sleep(s)
    source, written = TD.run(src, out, 5.0, clock.wall, clock.mono, sleep)
    assert source == "replay:twin-snapshot=20261224T0142Z" and written == 11 and seen == ["accepted"] * 10
    assert TD.WRITE_S * 2 < TEL.MAX_AGE_S
    last = json.loads(out.read_bytes())
    assert last["seq"] == 11 and last["speed_kmh"] == 42.5 and last["timestamp"] == T0 + 600.0 + 5.0
    assert sorted(p.name for p in tmp_path.iterdir()) == ["in", "telemetry.json"], "a temporary file was left"
    # after the hold nothing is written, and the reader clears the values by its own rule: no stale snapshot stands
    assert tel.ingest(out.read_bytes(), clock.wall(), clock.mono()) == "accepted"
    assert tel.snapshot(clock.mono() + TEL.MAX_AGE_S, clock.wall() + TEL.MAX_AGE_S)[0] == 503


def test_hold_zero_writes_one_record_and_a_wall_clock_that_steps_back_never_writes_an_older_one(tmp_path: Path) -> None:
    src = put(tmp_path / "in", doc())
    out = tmp_path / "t.json"
    assert TD.run(src, out, 0.0, lambda: T0 + 600.0, lambda: 0.0, lambda s: None)[1] == 1
    assert json.loads(out.read_bytes())["seq"] == 1
    walls = iter([T0 + 700.0, T0 + 650.0, T0 + 650.0])
    monos = iter([0.0, 0.1, 0.6, 1.2])
    stamps: List[float] = []

    def sleep(s: float) -> None:
        stamps.append(json.loads(out.read_bytes())["timestamp"])
    TD.run(src, out, 1.0, lambda: next(walls), lambda: next(monos), sleep)
    stamps.append(json.loads(out.read_bytes())["timestamp"])
    assert stamps == sorted(stamps) and len(set(stamps)) == 3 and stamps[0] == T0 + 700.0


# ---------------------------------------------------------------------------------------------- refusals

@pytest.mark.parametrize("text, said", [
    ("{", "not one JSON document"), ("[]", "not a JSON object"), ('{"state": {"reported": {}}}', "none of the Display's fields"),
    ('{"a": 1, "a": 2}', "not one JSON document"), ('{"state": {"reported": {"Vehicle.Speed": NaN}}}', "not one JSON document"),
    (json.dumps(doc({SPEED: "planted-917", GEAR: 0})), "none of the Display's fields"),
    (json.dumps(doc(at=7)), "does not say when"), (json.dumps(doc(at=10 ** 400)), "does not say when"),
    (json.dumps(dict(doc(), metadata={"reported": {SPEED: {"timestamp": T0}}})), "does not say when"),
    (json.dumps({"state": {"reported": REPORTED}, "timestamp": T0}), "does not say when"),
    (json.dumps(doc({SPEED: 10 ** 400})), "none of the Display's fields"),
])
def test_a_document_the_tool_cannot_use_is_refused_with_nothing_written_and_no_value_said(tmp_path: Path, capsys: Any, text: str,
                                                                                          said: str) -> None:
    src = put(tmp_path / "in", text)
    out = tmp_path / "telemetry.json"
    assert TD.main(["--in", str(src), "--file", str(out), "--hold", "0"]) == 2
    err = capsys.readouterr().err
    assert err.startswith("twin_display: refused: ") and said in err and "planted" not in err and str(tmp_path) not in err
    assert not out.exists() and sorted(p.name for p in tmp_path.iterdir()) == ["in"]


def test_the_command_line_refuses_what_is_not_its_form_and_a_file_inside_a_work_tree(tmp_path: Path, capsys: Any) -> None:
    src = put(tmp_path / "in", doc())
    for argv in (["--in", str(src)], ["--file", "x"], ["--in", str(src), "--file", str(tmp_path / "t.json"), "--hold", "soon"],
                 ["--in", str(src), "--file", str(tmp_path / "t.json"), "--planted-flag"]):
        assert TD.main(argv) == 2
        err = capsys.readouterr().err
        assert "usage: twin_display.py --in DIR --file telemetry.json" in err and "planted" not in err and "soon" not in err
    for hold in ("-1", "nan", "inf", "86401"):
        assert TD.main(["--in", str(src), "--file", str(tmp_path / "t.json"), "--hold", hold]) == 2
        assert "--hold is not a number of seconds" in capsys.readouterr().err
    assert TD.main(["--in", str(src), "--file", str(REPO / "sdv" / "cloud" / "telemetry.json"), "--hold", "0"]) == 2
    assert "outside every work tree" in capsys.readouterr().err and not (REPO / "sdv" / "cloud" / "telemetry.json").exists()
    assert TD.main(["--in", str(src), "--file", str(tmp_path / "none" / "t.json"), "--hold", "0"]) == 2
    assert TD.main(["--in", str(tmp_path / "none"), "--file", str(tmp_path / "t.json"), "--hold", "0"]) == 2
    assert "vss.json cannot be read" in capsys.readouterr().err
    big = put(tmp_path / "big", json.dumps(doc()) + " " * TD.INPUT_MAX_BYTES)
    assert TD.main(["--in", str(big), "--file", str(tmp_path / "t.json"), "--hold", "0"]) == 2
    assert "larger than a shadow document" in capsys.readouterr().err and not (tmp_path / "t.json").exists()


def test_one_record_from_the_command_line_and_what_it_prints(tmp_path: Path, capsys: Any) -> None:
    src = put(tmp_path / "in", doc(timestamp=T0), local=True)
    out = tmp_path / "telemetry.json"
    assert TD.main(["--in", str(src), "--file", str(out), "--hold", "0"]) == 0
    said = capsys.readouterr()
    assert said.err == "" and "a snapshot, not a live view" in said.out
    assert "replay:local-run=20261224T0142Z: 1 records written" in said.out
    rec = json.loads(out.read_bytes())
    assert rec["source"] == "replay:local-run=20261224T0142Z" and rec["gear"] == "D" and out.read_bytes().endswith(b"\n")


def test_the_tool_imports_nothing_of_the_display_and_nothing_that_reaches_a_network() -> None:
    text = (CLOUD / "twin_display.py").read_text(encoding="utf-8")
    imports = re.findall(r"^(?:import|from) ([a-z_.]+)", text, re.M)
    assert set(imports) <= {"__future__", "argparse", "importlib.util", "json", "math", "os", "sys", "time", "pathlib", "typing"}
    for word in ("socket", "urllib", "http", "boto", "subprocess"):
        assert word not in text, word
    assert "| `twin_display.py` |" in (CLOUD / "README.md").read_text(encoding="utf-8")


# ---------------------------------------------------------------------------------------------- the marks, another writer's record

def test_the_mark_is_read_by_its_form_and_a_fleet_cars_collect_is_named(tmp_path: Path, capsys: Any) -> None:
    out = tmp_path / "t.json"
    car = put(tmp_path / "car", doc(timestamp=T0))
    (car / "car.json").write_text('{"car": 3}', encoding="ascii")
    assert TD.load(car)[1] == "replay:twin-snapshot=20261224T0142Z/car=3"
    assert TEL.SOURCE_RE.fullmatch(TD.load(car)[1])
    assert TD.source_of(T0, False, 0) == "replay:twin-snapshot=20261224T0142Z"
    for name, text, said in (("local-run.json", "", "local-run.json"), ("local-run.json", '{"local": false}', "not the mark"),
                             ("local-run.json", '{"local": 1}', "not the mark"), ("local-run.json", '{"local": true, "x": 1}', "not the mark"),
                             ("car.json", '{"car": 0}', "names no fleet car"), ("car.json", '{"car": 9}', "names no fleet car"),
                             ("car.json", '{"car": true}', "names no fleet car"), ("car.json", '[2]', "names no fleet car"),
                             ("car.json", '{"car": 2, "planted": 1}', "names no fleet car"), ("car.json", "x" * 300, "car.json")):
        d = put(tmp_path / ("d%d" % len(list(tmp_path.iterdir()))), doc())
        (d / name).write_text(text, encoding="ascii")
        assert TD.main(["--in", str(d), "--file", str(out), "--hold", "0"]) == 2, (name, text)
        err = capsys.readouterr().err
        assert said in err and "planted" not in err and not out.exists(), (name, text)
    both = put(tmp_path / "both", doc(), local=True)
    (both / "car.json").write_text('{"car": 2}', encoding="ascii")
    assert TD.main(["--in", str(both), "--file", str(out), "--hold", "0"]) == 2
    assert "lie together" in capsys.readouterr().err and not out.exists()


def test_the_marks_forms_are_the_writers_own() -> None:
    LT = _load("sdv_cloud_local_twin_for_twin_display", CLOUD / "local_twin.py")
    assert json.loads(LT.MARK_BYTES) == TD.LOCAL_MARK and LT.MARK == TD.LOCAL_FILE
    view = (CLOUD / "twin_view.py").read_text(encoding="utf-8")
    cars = re.search(r"^CARS: [^=]*= \{([^\n]*)\}$", view, re.M)
    assert cars is not None and tuple(int(k) for k in re.findall(r"(\d+): \(", cars.group(1)) if k != "0") == TD.FLEET_CARS
    assert 'CAR_FILE = "car.json"' in view and TD.CAR_FILE == "car.json"


def test_another_writers_record_and_any_other_file_is_never_written_over(tmp_path: Path, capsys: Any) -> None:
    src = put(tmp_path / "in", doc())
    for i, text in enumerate(('{"source": "vss:orin", "timestamp": 1, "seq": 9, "speed_kmh": 1.0}', '{"source": "replay:seed=7"}',
                              "not json", '["replay:twin-snapshot=x"]', '{"source": 5}', "")):
        out = tmp_path / ("other%d.json" % i)
        out.write_text(text, encoding="utf-8")
        assert TD.main(["--in", str(src), "--file", str(out), "--hold", "0"]) == 2, text
        assert "another writer's record is never written over" in capsys.readouterr().err
        assert out.read_text(encoding="utf-8") == text, "the file was written over"
    own = tmp_path / "own.json"
    assert TD.main(["--in", str(src), "--file", str(own), "--hold", "0"]) == 0
    assert TD.main(["--in", put(tmp_path / "in2", doc(), local=True).as_posix(), "--file", str(own), "--hold", "0"]) == 0
    assert json.loads(own.read_bytes())["source"].startswith("replay:local-run=")   # its own record is replaced
