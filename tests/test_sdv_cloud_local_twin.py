"""The local fold of a connector's shadow updates into the documents the twin view reads (sdv/cloud/local_twin.py).

NO AWS CALL, NO BROKER, NO SOCKET: every capture here is text a test writes, with placeholder names (example-thing).

What is held here
  the fold     updates merge key by key in the capture's order; a null deletes a key; an object merges into an object
               and an emptied object is gone; the two shadows and the two sides are kept apart; a side that holds
               nothing is left out of the document; messages of another thing, of another topic (telemetry, get, delta,
               rejected) and lines of another form are passed over; an update that is not JSON, not an object, holds a
               key twice, a NaN, a `state` or a side that is no object, or is over 8 KB is refused whole and counted.
  the series   the telemetry batches give time, speed, gear and hazard by the batch's own header, in the order of their
               times and each time once; test traffic and another thing's batches are passed over; a batch off the
               form is refused whole; the paths and the bound are the view's and the connector's.
  the files    four files, renamed into place; releases.json lists nothing; --out inside a work tree, or that is no
               directory, is refused and nothing is written; a thing's name that cannot stand in a topic is refused;
               a stray command line is not echoed.
  the view     a capture in the connector's own form (a whole `vss` document each time, nulls where absent), folded
               and rendered by twin_view.py, shows the last values and none that a later null took away.

Does not demonstrate: the shadow service's own merge (the fold is our reading of its documentation); anything of the
account; a connector or a broker running (the opt-in run is tests/test_sdv_local_twin_broker.py).
"""
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
THING = "example-thing"
VSS = "$aws/things/%s/shadow/name/vss/update" % THING
CONFIG = "$aws/things/%s/shadow/name/config/update" % THING
APP = "Vehicle.DualVm.AppState.HardBrakeHazard."
IMAGE = "sha256:" + "6b5a49382716f5e4" * 4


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


LT = _load("sdv_cloud_local_twin_under_test", REPO / "sdv" / "cloud" / "local_twin.py")
TV = _load("sdv_cloud_twin_view_for_the_local_twin", REPO / "sdv" / "cloud" / "twin_view.py")


def up(topic: str, doc: Any) -> Tuple[str, bytes]:
    return topic, json.dumps(doc, separators=(",", ":")).encode("ascii")


def line(topic: str, payload: bytes) -> str:
    return "%s %s" % (topic, payload.hex())


# ------------------------------------------------------------------------------------------------ the fold

def test_updates_merge_in_order_and_a_null_deletes() -> None:
    docs, counts = LT.fold([
        up(VSS, {"state": {"reported": {"Vehicle.Speed": 10.5, "Vehicle.Powertrain.Transmission.CurrentGear": 1, "a": None}}}),
        up(VSS, {"state": {"reported": {"Vehicle.Speed": 12.25, "Vehicle.Powertrain.Transmission.CurrentGear": None}}}),
        up(VSS, {"state": {"reported": {"Vehicle.Body.Lights.Hazard.IsSignaling": False}}}),
    ], THING)
    assert docs["vss"] == {"state": {"reported": {"Vehicle.Speed": 12.25, "Vehicle.Body.Lights.Hazard.IsSignaling": False}}}
    assert docs["config"] == {"state": {}}
    assert counts == {"vss": 3, "config": 0, "refused": 0, "other": 0}


def test_the_two_shadows_and_the_two_sides_are_kept_apart() -> None:
    docs, counts = LT.fold([
        up(CONFIG, {"state": {"reported": {"rate_hz": 1, "paths": ["Vehicle.Speed"]}}}),
        up(CONFIG, {"state": {"desired": {"image_id": IMAGE, "0x1140050e": 48}}}),
        up(VSS, {"state": {"reported": {"Vehicle.Speed": 3.0}}}),
        up(CONFIG, {"state": {"reported": {"0x1140050e": 49}, "desired": {"0x1140050e": None}}}),
    ], THING)
    assert docs["config"] == {"state": {"reported": {"rate_hz": 1, "paths": ["Vehicle.Speed"], "0x1140050e": 49},
                                        "desired": {"image_id": IMAGE}}}
    assert docs["vss"] == {"state": {"reported": {"Vehicle.Speed": 3.0}}}
    assert counts == {"vss": 1, "config": 3, "refused": 0, "other": 0}


def test_an_object_merges_into_an_object_and_an_emptied_one_is_gone() -> None:
    docs, _counts = LT.fold([
        up(CONFIG, {"state": {"reported": {"cockpit_last": {"0x1140050e": "stale", "0x11400600": "invalid"}}}}),
        up(CONFIG, {"state": {"reported": {"cockpit_last": {"0x1140050e": None}}}}),
    ], THING)
    assert docs["config"] == {"state": {"reported": {"cockpit_last": {"0x11400600": "invalid"}}}}
    docs, _counts = LT.fold([
        up(CONFIG, {"state": {"reported": {"cockpit_last": {"0x1140050e": "stale"}, "rate_hz": 1}}}),
        up(CONFIG, {"state": {"reported": {"cockpit_last": {"0x1140050e": None}}}}),
    ], THING)
    assert docs["config"] == {"state": {"reported": {"rate_hz": 1}}}
    docs, _counts = LT.fold([
        up(CONFIG, {"state": {"reported": {"paths": ["a", "b"], "k": {"x": 1}}}}),
        up(CONFIG, {"state": {"reported": {"paths": ["c"], "k": 5}}}),          # an array and a scalar replace whole
    ], THING)
    assert docs["config"] == {"state": {"reported": {"paths": ["c"], "k": 5}}}


def test_other_things_and_other_topics_are_passed_over() -> None:
    other = "$aws/things/other-thing/shadow/name/vss/update"
    docs, counts = LT.fold([
        up(other, {"state": {"reported": {"Vehicle.Speed": 99.0}}}),
        up("$aws/rules/example_rule/%s" % THING, {"v": 1, "rows": [[0, 50.0]]}),
        ("$aws/things/%s/shadow/name/config/get" % THING, b""),
        up("$aws/things/%s/shadow/name/config/update/delta" % THING, {"state": {"scenario": "x"}}),
        up("$aws/things/%s/shadow/name/vss/update/rejected" % THING, {"code": 400}),
        up("$aws/things/%s/shadow/name/other/update" % THING, {"state": {"reported": {"Vehicle.Speed": 98.0}}}),
        up("$aws/things/%s/shadow/update" % THING, {"state": {"reported": {"Vehicle.Speed": 97.0}}}),
        up(VSS, {"state": {"reported": {"Vehicle.Speed": 1.5}}}),
    ], THING)
    assert docs["vss"] == {"state": {"reported": {"Vehicle.Speed": 1.5}}} and docs["config"] == {"state": {}}
    assert counts == {"vss": 1, "config": 0, "refused": 0, "other": 7}


@pytest.mark.parametrize("payload", [
    b"", b"not json", b"[1]", b'"text"', b"{}", b'{"state": 1}', b'{"state": []}', b'{"state": {"reported": 1}}',
    b'{"state": {"reported": {"a": 1}, "desired": []}}', b'{"state": {"reported": {"a": 1, "a": 2}}}',
    b'{"state": {"reported": {"a": NaN}}}', b'{"state": {"reported": {"a": Infinity}}}', b"\xff\xfe",
    b'{"state": {"reported": {"a": "' + b"x" * 8192 + b'"}}}', b'{"state": {"reported": {"a": 1e999}}}',
    b'{"state": {"reported": {"a": ' + b"9" * 400 + b"}}}", b'{"state": {"desired": {"a": [-' + b"9" * 400 + b"]}}}",
    b'{"state": {"reported": ' + b'{"a":' * 7 + b"1" + b"}" * 9, b'{"state": {"reported": ' + b'{"a":' * 1100 + b"1" + b"}" * 1102,
])
def test_an_update_off_the_form_is_refused_whole_and_changes_nothing(payload: bytes) -> None:
    docs, counts = LT.fold([up(VSS, {"state": {"reported": {"Vehicle.Speed": 7.5}}}), (VSS, payload)], THING)
    assert docs["vss"] == {"state": {"reported": {"Vehicle.Speed": 7.5}}}
    assert counts == {"vss": 1, "config": 0, "refused": 1, "other": 0}


def test_an_update_of_exactly_the_bound_is_folded() -> None:
    head, tail = b'{"state":{"reported":{"a":"', b'"}}}'
    payload = head + b"x" * (LT.DOC_MAX_BYTES - len(head) - len(tail)) + tail
    assert len(payload) == LT.DOC_MAX_BYTES == 8192
    _docs, counts = LT.fold([(VSS, payload)], THING)
    assert counts["vss"] == 1 and counts["refused"] == 0


def test_an_update_of_exactly_the_levels_the_connector_may_send_is_folded() -> None:
    limits = _load("sdv_connector_limits_for_the_local_twins_depth", REPO / "sdv" / "connector" / "limits.py")
    assert LT.DOC_MAX_DEPTH == limits.SHADOW_DOC_MAX_DEPTH == 8
    payload = b'{"state": {"reported": ' + b'{"a":' * 6 + b"1" + b"}" * 8
    docs, counts = LT.fold([(VSS, payload)], THING)
    assert counts["vss"] == 1 and counts["refused"] == 0 and docs["vss"] == json.loads(payload)


def test_an_update_with_no_side_is_folded_and_changes_nothing() -> None:
    docs, counts = LT.fold([up(VSS, {"state": {}})], THING)
    assert docs["vss"] == {"state": {}} and counts["vss"] == 1


def test_the_shadows_are_the_connectors_two_and_the_topics_its_update_topics() -> None:
    topics = _load("sdv_connector_topics_for_the_local_twin", REPO / "sdv" / "connector" / "topics.py")
    t = topics.Topics(THING, "example_rule")
    assert LT.SHADOWS == topics.SHADOWS
    assert LT.update_topics(THING) == {t.vss_update: "vss", t.config_update: "config"} == {VSS: "vss", CONFIG: "config"}
    assert LT._THING.pattern == topics._THING.pattern


@pytest.mark.parametrize("thing", ["", "a/b", "a+b", "#", "$aws", "a b", "x" * 129, None, 7])
def test_a_name_that_cannot_stand_in_a_topic_is_refused(thing: Any) -> None:
    with pytest.raises(LT.FoldError):
        LT.fold([], thing)


def test_the_capture_is_read_line_by_line_and_other_lines_are_passed_over() -> None:
    a, b = up(VSS, {"state": {"reported": {"Vehicle.Speed": 4.5}}}), up(CONFIG, {"state": {"reported": {"rate_hz": 1}}})
    text = "\r\n".join(["Client observer sending CONNECT", "Subscribed (mid: 1): 1", line(*a), "", "$aws/x zz", "$aws/y 0",
                        "$aws/things/%s/shadow/name/config/get " % THING, "$aws/things/%s/shadow/name/config/get" % THING,
                        "other/topic 00", "%s %s" % (b[0], b[1].hex().upper()), line(*b) + " 00"]) + "\r\n"
    got = LT.parse_capture(text)          # hex in either case is hex; a line with a third word is not of the form
    assert got == [a, ("$aws/things/%s/shadow/name/config/get" % THING, b""), ("$aws/things/%s/shadow/name/config/get" % THING, b""), b]


# ------------------------------------------------------------------------------------------------ the files

def run(argv: List[Any], capsys: Any) -> Tuple[int, str]:
    rc = LT.main([str(a) for a in argv])
    got = capsys.readouterr()
    return rc, got.out + got.err


def capture_of(base: Path, messages: List[Tuple[str, bytes]]) -> Path:
    f = base / "capture.txt"
    f.write_text("\n".join(line(t, p) for t, p in messages) + "\n", encoding="ascii")
    return f


def test_fold_writes_the_four_files_and_the_mark_and_says_the_counts(tmp_path: Path, capsys: Any) -> None:
    cap = capture_of(tmp_path, [up(VSS, {"state": {"reported": {"Vehicle.Speed": 4.5}}}), (VSS, b"junk"),
                                up(CONFIG, {"state": {"reported": {"rate_hz": 1}}})])
    out = tmp_path / "docs"
    out.mkdir()
    rc, said = run(["fold", "--capture", cap, "--thing", THING, "--out", out], capsys)
    assert rc == 0 and said.strip() == ("local_twin: fold: vss 1, config 1, refused 1; telemetry batches 0, refused 0; the "
                                         "four files and the local run's mark are written")
    assert sorted(p.name for p in out.iterdir()) == ["config.json", "local-run.json", "releases.json", "series.json", "vss.json"]
    assert (out / "local-run.json").read_bytes() == b'{"local": true}\n' == LT.MARK_BYTES and LT.MARK == TV.LOCAL_FILE
    assert json.loads(LT.MARK_BYTES) == TV.LOCAL_MARK
    assert json.loads((out / "vss.json").read_text(encoding="ascii")) == {"state": {"reported": {"Vehicle.Speed": 4.5}}}
    assert json.loads((out / "config.json").read_text(encoding="ascii")) == {"state": {"reported": {"rate_hz": 1}}}
    assert json.loads((out / "releases.json").read_text(encoding="ascii")) == {"imageIds": []}
    assert b"\r" not in (out / "vss.json").read_bytes()


def test_out_inside_a_work_tree_is_refused_and_nothing_is_written(tmp_path: Path, capsys: Any) -> None:
    cap = capture_of(tmp_path, [up(VSS, {"state": {"reported": {"Vehicle.Speed": 4.5}}})])
    tree = tmp_path / "tree"
    (tree / ".git").mkdir(parents=True)
    (tree / "docs").mkdir()
    rc, said = run(["fold", "--capture", cap, "--thing", THING, "--out", tree / "docs"], capsys)
    assert rc == 2 and "outside every work tree" in said and str(tmp_path) not in said
    assert list((tree / "docs").iterdir()) == []


def test_out_that_is_no_directory_and_a_capture_that_is_not_there_are_refused(tmp_path: Path, capsys: Any) -> None:
    cap = capture_of(tmp_path, [])
    rc, said = run(["fold", "--capture", cap, "--thing", THING, "--out", tmp_path / "nowhere"], capsys)
    assert rc == 2 and "not a directory" in said and str(tmp_path) not in said
    out = tmp_path / "docs"
    out.mkdir()
    rc, said = run(["fold", "--capture", tmp_path / "no-capture", "--thing", THING, "--out", out], capsys)
    assert rc == 2 and "cannot be read" in said and str(tmp_path) not in said and list(out.iterdir()) == []
    rc, said = run(["fold", "--capture", cap, "--thing", "a/b", "--out", out], capsys)
    assert rc == 2 and "a/b" not in said and list(out.iterdir()) == []


@pytest.mark.parametrize("argv", [[], ["fold"], ["unfold", "--capture", "c", "--thing", "t", "--out", "o"],
                                  ["fold", "--capture", "c", "--thing", "t", "--out", "o", "stray-word-zz"], ["--help"]])
def test_a_command_line_off_the_form_gets_one_fixed_line(capsys: Any, argv: List[str]) -> None:
    rc, said = run(argv, capsys)
    assert rc == 2 and said.strip() == "local_twin: refused: usage: local_twin.py fold --capture FILE --thing NAME --out DIR"


def test_a_failed_rename_leaves_no_temporary_file(tmp_path: Path, capsys: Any, monkeypatch: Any) -> None:
    cap = capture_of(tmp_path, [up(VSS, {"state": {"reported": {"Vehicle.Speed": 4.5}}})])
    out = tmp_path / "docs"
    out.mkdir()

    def no_rename(_src: str, _dst: str) -> None:
        raise OSError(13, "Permission denied")

    monkeypatch.setattr(LT.os, "replace", no_rename)
    rc, said = run(["fold", "--capture", cap, "--thing", THING, "--out", out], capsys)
    assert rc == 2 and "cannot be written" in said and list(out.iterdir()) == []


def test_the_module_imports_the_standard_library_only() -> None:
    import ast
    tree = ast.parse((REPO / "sdv" / "cloud" / "local_twin.py").read_text(encoding="utf-8"))
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            names.add((node.module or "").split(".")[0])
    assert names == {"__future__", "argparse", "importlib", "json", "os", "re", "sys", "pathlib", "typing"}
    assert "socket" not in names and "subprocess" not in names


# ------------------------------------------------------------------------------------------------ the series

TELEMETRY = "$aws/rules/example_rule/%s" % THING
SPEED, GEAR, HAZARD = TV.SERIES_PATHS
T0 = 1767225600000                                  # 2026-01-01 00:00 UTC


def series_of(*docs: Any) -> Tuple[Dict[str, Any], Dict[str, int]]:
    got: Tuple[Dict[str, Any], Dict[str, int]] = LT.series([d if isinstance(d, tuple) else up(TELEMETRY, d) for d in docs], THING)
    return got


def test_the_series_reads_each_batch_by_its_own_header_and_in_the_order_of_time() -> None:
    late = {"v": 1, "batch": 2, "paths": [HAZARD, "Vehicle.Acceleration.Longitudinal", SPEED], "appstate": [],
            "rows": [[T0 + 2000, 1, -6.5, 18.0], [T0 + 3000, None, 0.5, None]]}
    early = {"v": 1, "batch": 1, "paths": [SPEED, GEAR, HAZARD], "rows": [[T0, 36.0, 2, 0], [T0 + 1000, 30.5, None, 0]], "appstate": []}
    doc, counts = series_of(late, early, early, dict(early, v=0, rows=[[T0 + 9000, 99.0, 1, 1]]),
                            up("$aws/rules/example_rule/other-thing", dict(early, rows=[[T0 + 8000, 99.0, 1, 1]])),
                            up(TELEMETRY + "/more", early), up(VSS, {"state": {"reported": {SPEED: 77.0}}}))
    assert doc == {"v": 1, "local": True, "car": 0, "paths": [SPEED, GEAR, HAZARD],
                   "rows": [[T0, 36.0, 2, 0], [T0 + 1000, 30.5, None, 0], [T0 + 2000, 18.0, None, 1]]}
    assert counts == {"batches": 3, "refused": 0}


@pytest.mark.parametrize("payload", [
    b"", b"[]", b"{}", b'{"v": 2, "paths": [], "rows": []}', b'{"v": true, "paths": [], "rows": []}',
    b'{"v": 1, "paths": "Vehicle.Speed", "rows": []}',
    b'{"v": 1, "paths": ["Vehicle.Speed", "Vehicle.Speed"], "rows": []}',
    b'{"v": 1, "paths": ["Vehicle.Speed"], "rows": [[1767225600000, 2.0, 3.0]]}',
    b'{"v": 1, "paths": ["Vehicle.Speed"], "rows": [[1.5, 2.0]]}', b'{"v": 1, "paths": ["Vehicle.Speed"], "rows": [[1767225600000, "2"]]}',
    b'{"v": 1, "paths": ["Vehicle.Speed"], "rows": [[1767225600000, true]]}',
    b'{"v": 1, "paths": ["Vehicle.Speed"], "rows": [[1767225600000, 1e999]]}',
    b'{"v": 1, "paths": ["Vehicle.Speed"], "rows": [[1767225600000, ' + b"9" * 400 + b"]]}",
    b'{"v": 1, "paths": ["Vehicle.Speed"], "rows": [[1767225600000, NaN]]}',
    b'{"v": 1, "paths": ["Vehicle.Speed"], "rows": [[1767225600000, 2.0], 5]}',
    b'{"v": 1, "paths": [], "rows": []}' + b" " * 16384,
    b'{"v": 1, "paths": ["Vehicle.Speed"], "rows": [[86400000, 2.0]]}',      # a sender's clock that was not set
])
def test_a_batch_off_the_form_is_refused_whole(payload: bytes) -> None:
    good = {"v": 1, "paths": [SPEED], "rows": [[T0, 7.5]]}
    doc, counts = series_of(good, (TELEMETRY, payload))
    assert doc["rows"] == [[T0, 7.5, None, None]] and counts == {"batches": 1, "refused": 1}


def test_the_series_paths_are_the_views_and_its_bound_the_connectors() -> None:
    limits = _load("sdv_connector_limits_for_the_local_twin", REPO / "sdv" / "connector" / "limits.py")
    assert LT.SERIES_PATHS == TV.SERIES_PATHS and LT.BATCH_MAX_BYTES == limits.TELEMETRY_MAX_BYTES and LT.T_RANGE == TV.T_RANGE


def test_a_drive_in_the_connectors_own_batches_is_shown_by_the_view(tmp_path: Path, capsys: Any) -> None:
    env = _load("sdv_connector_envelope_for_the_local_twin", REPO / "sdv" / "connector" / "envelope.py")
    allow = json.loads((REPO / "sdv" / "connector" / "twin_allowlist.json").read_text(encoding="utf-8"))["entries"]
    nodes = {e["path"]: (e["type"], e["datatype"]) for e in allow}
    paths = [e["path"] for e in allow if "T" in e["channels"] and "AppState" not in e["path"]]
    rows = [env.row(T0 + k * 1000, paths, {SPEED: 36.0 if k < 20 else 0.0, GEAR: 1, HAZARD: k >= 15}, nodes) for k in range(30)]
    cap = capture_of(tmp_path, [up(VSS, whole({SPEED: 0.0})), (TELEMETRY, env.encode(env.batch(1, paths, rows[:16], []))),
                                (TELEMETRY, env.encode(env.batch(2, paths, rows[16:], [])))])
    docs = tmp_path / "docs"
    docs.mkdir()
    rc, said = run(["fold", "--capture", cap, "--thing", THING, "--out", docs], capsys)
    assert rc == 0 and "telemetry batches 2, refused 0" in said
    state = tmp_path / "state"
    state.mkdir()
    (state / "literals.json").write_text(json.dumps({"v": 1, "literals": {"thing": [THING]}}), encoding="ascii")
    out = tmp_path / "twin.html"
    assert TV.main(["render", "--in", str(docs), "--out", str(out), "--state-dir", str(state), "--series", str(docs / "series.json")]) == 0
    page = out.read_text(encoding="utf-8")
    assert table(page, "history") == {"length": ["0:29"], "top-speed": ["36.0"], "gears": ["1"], "hazard-on": ["0:15 to 0:29"]}
    assert "THE LAST DRIVE OF THE LOCAL RUN" in page and "2026-01-01 00:00 UTC" in page


# ------------------------------------------------------------------------------------------------ into the view

def whole(values: Dict[str, Any]) -> Dict[str, Any]:
    """A `vss` document in the connector's form: every channel-S leaf of the allowlist, null where it has no value."""
    doc = json.loads((REPO / "sdv" / "connector" / "twin_allowlist.json").read_text(encoding="utf-8"))
    return {"state": {"reported": {e["path"]: values.get(e["path"]) for e in doc["entries"] if "S" in e["channels"]}}}


def table(page: str, section: str) -> Dict[str, List[str]]:
    import re
    body = page.split('<section id="%s">' % section, 1)[1].split("</section>", 1)[0]
    rows = re.findall(r'<tr><td class="l">[^<]*</td><td class="k">([^<]*)</td>((?:<td class="v">[^<]*</td>)+)</tr>', body)
    return {k: re.findall(r'<td class="v">([^<]*)</td>', cells) for k, cells in rows}


def test_a_folded_capture_renders_as_the_last_values_in_the_twin_view(tmp_path: Path, capsys: Any) -> None:
    first = {"Vehicle.Speed": 36.0, "Vehicle.DualVm.Motion.LongitudinalVelocity": 10.0, "Vehicle.Powertrain.Transmission.CurrentGear": 1,
             "Vehicle.Body.Lights.Hazard.IsSignaling": False, "Vehicle.Chassis.Wheelbase": 2750,
             APP + "SchemaVersion": 1, APP + "App": "hard-brake-hazard", APP + "AppVersion": "1.0.0", APP + "ImageId": IMAGE, APP + "Seq": 5,
             APP + "State": "running", APP + "IsHazardRequested": False, APP + "ActuateResult": "none"}
    last = dict(first, **{"Vehicle.Speed": 18.0, "Vehicle.DualVm.Motion.LongitudinalVelocity": 5.0, "Vehicle.Acceleration.Longitudinal": -6.5,
                          "Vehicle.Body.Lights.Hazard.IsSignaling": True, APP + "Seq": 9, APP + "IsHazardRequested": True,
                          APP + "ActuateResult": "ok"})
    del last["Vehicle.Powertrain.Transmission.CurrentGear"]          # a leaf that lost its value: the connector sends null
    cap = capture_of(tmp_path, [up(CONFIG, {"state": {"reported": {"rate_hz": 1, "paths": ["Vehicle.Speed"]}}}), up(VSS, whole(first)),
                                up("$aws/rules/example_rule/%s" % THING, {"v": 1}), up(VSS, whole(last))])
    docs = tmp_path / "docs"
    docs.mkdir()
    assert run(["fold", "--capture", cap, "--thing", THING, "--out", docs], capsys)[0] == 0
    state = tmp_path / "state"
    state.mkdir()
    (state / "literals.json").write_text(json.dumps({"v": 1, "literals": {"thing": [THING]}}), encoding="ascii")
    page_file = tmp_path / "twin.html"
    rc = TV.main(["render", "--in", str(docs), "--out", str(page_file), "--state-dir", str(state)])
    assert rc == 0, capsys.readouterr()
    page = page_file.read_text(encoding="utf-8")
    assert table(page, "vss") == {"Vehicle.DualVm.Motion.LongitudinalVelocity": ["5.0"], "Vehicle.Speed": ["18.0"],
                                  "Vehicle.Acceleration.Longitudinal": ["-6.5"], "Vehicle.Body.Lights.Hazard.IsSignaling": ["true"],
                                  "Vehicle.Chassis.Wheelbase": ["2750"]}
    assert table(page, "app") == {APP + "App": ["hard-brake-hazard"], APP + "AppVersion": ["1.0.0"], APP + "ImageId": [IMAGE],
                                  APP + "State": ["running"], APP + "IsHazardRequested": ["true"], APP + "ActuateResult": ["ok"]}
    assert table(page, "config") == {} and table(page, "releases") == {}
    assert THING not in page and "rate_hz" not in page and "Seq" not in page
    assert page.count("LOCAL RUN, NOT THE ACCOUNT") == 2 and "<h1>A local run's car A</h1>" in page
    assert "THE TWIN, READ BACK" not in page and "as one collect read them" not in page


# ------------------------------------------------------------------------------------------------ never over the account's

@pytest.mark.parametrize("left", ["vss.json", "config.json", "car.json", "local-run.json", "notes.txt", ".hidden", "a-directory"])
def test_fold_refuses_an_out_directory_that_holds_anything_and_touches_nothing_there(tmp_path: Path, capsys: Any, left: str) -> None:
    """A collect's replies from the account, or an earlier fold, are never written over or mixed with."""
    cap = capture_of(tmp_path, [up(VSS, {"state": {"reported": {"Vehicle.Speed": 4.5}}})])
    out = tmp_path / "docs"
    out.mkdir()
    if left == "a-directory":
        (out / left).mkdir()
    else:
        (out / left).write_bytes(b'{"state": {"reported": {"Vehicle.Speed": 99.0}}}\n')
    rc, said = run(["fold", "--capture", cap, "--thing", THING, "--out", out], capsys)
    assert rc == 2 and "--out is not empty" in said and "nothing was written" in said and str(tmp_path) not in said
    assert [p.name for p in out.iterdir()] == [left]
    if left != "a-directory":
        assert b"99.0" in (out / left).read_bytes()


def _account_docs(base: Path) -> Path:
    docs = base / "docs"
    docs.mkdir()
    (docs / "vss.json").write_text(json.dumps({"state": {"reported": {"Vehicle.Speed": 36.0}}}), encoding="ascii")
    (docs / "config.json").write_text("{}", encoding="ascii")
    (docs / "releases.json").write_text('{"imageIds": []}', encoding="ascii")
    return docs


def _render(base: Path, docs: Path, capsys: Any) -> Tuple[int, str, str]:
    state = base / "state"
    state.mkdir(exist_ok=True)
    (state / "literals.json").write_text(json.dumps({"v": 1, "literals": {"thing": [THING]}}), encoding="ascii")
    page_file = base / "twin.html"
    if page_file.exists():
        page_file.unlink()
    rc = TV.main(["render", "--in", str(docs), "--out", str(page_file), "--state-dir", str(state)])
    got = capsys.readouterr()
    return rc, page_file.read_text(encoding="utf-8") if page_file.exists() else "", got.out + got.err


def test_a_page_of_the_accounts_replies_never_says_local_and_one_with_the_mark_always_does(tmp_path: Path, capsys: Any) -> None:
    docs = _account_docs(tmp_path)
    rc, page, _said = _render(tmp_path, docs, capsys)
    assert rc == 0 and "LOCAL RUN" not in page and "local run" not in page
    assert '<div class="kicker">THE TWIN, READ BACK ON THIS PC</div>' in page and "<h1>The twin's car A</h1>" in page
    assert "as one collect read them" in page
    (docs / "local-run.json").write_bytes(LT.MARK_BYTES)
    rc, local, _said = _render(tmp_path, docs, capsys)
    assert rc == 0 and '<div class="kicker">LOCAL RUN, NOT THE ACCOUNT</div>' in local
    assert '<p class="lead">LOCAL RUN, NOT THE ACCOUNT. ' in local and "nothing here was read from the account" in local
    assert local.split("</p>", 1)[1] == page.split("</p>", 1)[1], "the mark changed more than the head"


@pytest.mark.parametrize("mark", [b"{}", b'{"local": false}', b'{"local": 1}', b'{"local": "true"}', b"[]", b"true", b"",
                                  b'{"local": true, "car": 2}', b'{"local": true, "local": true}'])
def test_a_mark_that_is_not_the_folds_own_is_refused_and_no_page_is_written(tmp_path: Path, capsys: Any, mark: bytes) -> None:
    docs = _account_docs(tmp_path)
    (docs / "local-run.json").write_bytes(mark)
    rc, page, said = _render(tmp_path, docs, capsys)
    assert rc != 0 and page == "" and str(tmp_path) not in said


def test_a_mark_beside_a_fleet_cars_file_is_refused(tmp_path: Path, capsys: Any) -> None:
    docs = _account_docs(tmp_path)
    (docs / "local-run.json").write_bytes(LT.MARK_BYTES)
    (docs / "car.json").write_text('{"car": 2}', encoding="ascii")
    rc, page, said = _render(tmp_path, docs, capsys)
    assert rc != 0 and page == "" and "local-run.json is not the mark of one local run" in said


def test_a_collects_write_takes_an_earlier_folds_mark_away(tmp_path: Path) -> None:
    out = tmp_path / "docs"
    out.mkdir()
    (out / "local-run.json").write_bytes(LT.MARK_BYTES)
    TV.write_replies(out, {"vss.json": b"{}\n", "config.json": b"{}\n", "releases.json": b"{}\n"})
    assert sorted(p.name for p in out.iterdir()) == ["config.json", "releases.json", "vss.json"]
