"""The local static twin view (sdv/cloud/twin_view.py).

NO AWS CALL IS MADE HERE, AND NO CREDENTIAL IS READ. `render` runs on the fixtures under tests/fixtures/cloud/twin_view/
(documentation values only) and on copies of them a test changes. `collect` runs only on the cloud tests' stand-in for
the CLI (tests/twin_stub_aws.py), through twinctl loaded by file, with every TWIN_ and AWS_ variable of the caller taken
away first. Each state directory is a temporary one the test writes, literals included; the names in it are put
together when the test runs and stand in no file as written.

What is held here
  render     the page holds each allowlisted fixture value and none of the planted fields (a counter, rate_hz, paths,
             an ARN, an endpoint host, an account-shaped run, an HTML tag in a string, a cockpit code off the table, a
             timestamp, a version, a push time, a size, a vss desired side); each value is checked by its own rule (a
             non-finite number, a number or a gear outside its design range, a gear that is no int, a hazard that is no
             bool, a tag of another form are not shown; a whole-number temperature is shown as its float); the input is
             redacted before it is parsed and refused over its size bound; the whole page is held to redact's scanner
             (an account-shaped run included) and nothing is written on a refusal; the page is renamed into place, so a
             failed write leaves the earlier one; every value is HTML-escaped; the page has no script, no form and no
             external URL; --out is required, refused in a work tree and refused when it is a directory; encoded text
             in an input refuses the render (redact's rule: refused, never masked); a duplicate release row is listed
             once.
  collect    reads only (the caller's identity, the two shadows, the release repository's listing), the operator check
             before any of them, the state's names held first, the runner disarmed for every read, no call that writes
             sent, no older reply standing where a shadow read writes its own, the raw replies under the state directory
             only (a link out of it included), TWIN_STATE when --state-dir is not given; replies that cannot be written
             whole leave no temporary file and are said so. --car K reads fleet car K's two shadows, each car's values under
             its own label on the page; a car without a thing in the names file, or not one of twinctl's, reads nothing.
  refusals   a stray word on the command line is not echoed; a refusal's line is held to the redactor once the
             literals are loaded; the last net names the error's type, never its text, and says only what is true.
  render's half loads no twinctl and imports the standard library only; no other module of the tree is named twin_view.

Does not demonstrate: what a real reply holds (the stand-in's replies are the cloud tests' reading of the service's
documentation, and the fixtures are written by hand in that form); anything of the account.
"""
import ast
import importlib.util
import json
import math
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
FIXTURES = HERE / "fixtures" / "cloud" / "twin_view"
STUB = HERE / "twin_stub_aws.py"
MODULE = REPO / "sdv" / "cloud" / "twin_view.py"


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


TV = _load("sdv_cloud_twin_view_under_test", MODULE)
COCKPIT = _load("sdv_connector_cockpit_beside_the_view", REPO / "sdv" / "connector" / "cockpit.py")


def j(*parts: str) -> str:
    """A stand-in name, put together here so that no file holds it whole."""
    return "".join(parts)


LITERAL = j("example", "viewthing", "zz")           # a render test's one literal: in no fixture

# The values each fixture's allowlisted fields hold, as the page shows them.
VSS_SHOWN = {
    "Vehicle.DualVm.Motion.LongitudinalVelocity": ["13.125"],
    "Vehicle.Speed": ["47.25"],
    "Vehicle.Acceleration.Longitudinal": ["-0.75"],
    "Vehicle.Chassis.Axle.Row1.SteeringAngle": ["-3.5"],
    "Vehicle.AngularVelocity.Yaw": ["2.625"],
    "Vehicle.Powertrain.Transmission.CurrentGear": ["3"],
    "Vehicle.Body.Lights.Hazard.IsSignaling": ["true"],
    "Vehicle.Chassis.Wheelbase": ["2875"],
}
APP_ID = "sha256:" + "5c4d3e2f1a0b9687" * 4
APP = "Vehicle.DualVm.AppState.HardBrakeHazard."
APP_SHOWN = {                                       # the fixture's App is planted text and its State null: neither is shown
    APP + "AppVersion": ["1.0.2"],
    APP + "ImageId": [APP_ID],
    APP + "IsHazardRequested": ["true"],
    APP + "ActuateResult": ["ok"],
}
ABSENT_SHOWN = {"cluster": ["nothing is sent"], "guest": ["nothing is sent"], "monitor": ["never sent, by rule"],
                "control": ["never sent, by rule"]}
DESIRED_ID = "sha256:" + "1a2b3c4d5e6f7081" * 4
REPORTED_ID = "sha256:" + "9e8d7c6b5a4f3021" * 4
CONFIG_SHOWN = {                                    # [desired, reported]
    "image_id": [DESIRED_ID, REPORTED_ID],
    "scenario": ["-", "urban-loop-2"],
    "result": ["-", "applied"],
    "pi5_image_id": ["-", REPORTED_ID],
    "pi5_result": ["-", "rolled-back"],
    "0x1140050e": ["0x30", "0x31"],
    "0x11400600": ["-", "0x23"],
    "0x11400601": ["-", "0x42"],
    "0x11400602": ["-", "0x71"],
    "0x11400603": ["-", "0x64"],
    "0x11200604": ["-", "true"],
    "0x11400605": ["-", "0x91"],
    "0x15600503:0x1": ["21.5", "22.0"],
    "0x15600503:0x4": ["-", "22.5"],
    "0x15600503:0x10": ["-", "20.0"],
    "0x15600503:0x40": ["-", "20.5"],
    "0x15600503:0x20": ["-", "19.5"],
    "cockpit_link": ["-", "up"],
}
RELEASES_SHOWN = {
    "rel-0001": ["sha256:" + "0f1e2d3c4b5a6978" * 4],
    "rel-0007": ["sha256:" + "e9e9e9e9f0f0f0f0" * 4],
    "rel-10003": ["sha256:" + "c0ffee00" * 8],
    "test-0002": ["sha256:" + "a0b1c2d3e4f5a6b7" * 4],
}
# What the fixtures plant beside the allowlisted fields: none of it may stand on the page.
PLANTED = (
    "918273", "planted", "SchemaVersion", ".Seq", ".App<", "<b>", "<script", "rate_hz", "paths", "cockpit_last",
    "not_allowed", "arn:", "<arn>", "amazonaws", "aexample", "<endpoint>", "123456789012", "<account>", "0x99", "153",
    "21.25", "424242", "424243", "1767225", "09:08", "31415926", "latest", "rel-12<", "v1.2.3", "prod-0004",
    "rel-0005x", "d1d1d1d1", "d2d2d2d2", "d3d3d3d3", "d4d4d4d4", "d5d5d5d5", "d6d6d6d6", "D7D7D7D7", "rel-0006",
    "timestamp", "version", "metadata", "desired-scenario", "61.75", "pi5_payload", "77777777",
)

ROW = re.compile(r'<tr><td class="l">[^<]*</td><td class="k">([^<]*)</td>((?:<td class="v">[^<]*</td>)+)</tr>')
CELL = re.compile(r'<td class="v">([^<]*)</td>')


def table(page: str, section: str) -> Dict[str, List[str]]:
    """{key: the value cells} of one section's table, as the page writes them (escaped)."""
    head = '<section id="%s">' % section
    assert page.count(head) == 1, section
    body = page.split(head, 1)[1].split("</section>", 1)[0]
    rows = ROW.findall(body)
    keys = [k for k, _cells in rows]
    assert len(keys) == len(set(keys)), "a key twice in %s" % section
    return {k: CELL.findall(cells) for k, cells in rows}


def state_with(base: Path, literals: Optional[Dict[str, List[str]]] = None) -> Path:
    state = base / "state"
    state.mkdir(parents=True)
    lits = {"thing": [LITERAL]} if literals is None else literals
    (state / "literals.json").write_text(json.dumps({"v": 1, "literals": lits}), encoding="ascii")
    return state


def inputs(base: Path, change: Any = None) -> Path:
    """A copy of the fixtures, the documents changed by `change(docs)` when given (docs by file name)."""
    d = base / "in"
    d.mkdir(parents=True)
    docs = {name: json.loads((FIXTURES / name).read_text(encoding="ascii")) for name in ("vss.json", "config.json", "releases.json")}
    if change is not None:
        change(docs)
    for name, doc in docs.items():
        (d / name).write_text(json.dumps(doc, indent=1), encoding="ascii")
    return d


def run(argv: List[Any], capsys: Any) -> Tuple[int, str]:
    rc = TV.main([str(a) for a in argv])
    got = capsys.readouterr()
    return rc, got.out + got.err


def render(tmp_path: Path, capsys: Any, in_dir: Optional[Path] = None, state: Optional[Path] = None,
           expect: int = 0) -> Tuple[str, str]:
    state = state if state is not None else state_with(tmp_path)
    out = tmp_path / "view" / "twin.html"
    out.parent.mkdir(parents=True, exist_ok=True)
    rc, said = run(["render", "--in", in_dir if in_dir is not None else FIXTURES, "--out", out, "--state-dir", state], capsys)
    assert rc == expect, said
    return (out.read_text(encoding="utf-8") if out.exists() else ""), said


# ------------------------------------------------------------------------------------------------ render: what is shown

def test_render_from_the_fixtures_shows_each_allowlisted_value(tmp_path: Path, capsys: Any) -> None:
    page, said = render(tmp_path, capsys)
    assert table(page, "vss") == VSS_SHOWN
    assert table(page, "app") == APP_SHOWN
    assert table(page, "absent") == ABSENT_SHOWN
    assert table(page, "config") == CONFIG_SHOWN
    assert table(page, "releases") == RELEASES_SHOWN
    assert list(table(page, "vss")) == [p for p, *_rest in TV.VSS_FIELDS]          # the allowlist's order
    assert "<h1>The twin's car A</h1>" in page and "Orin" not in page
    assert said.strip() == "twin_view: render: the page is written"


def test_render_shows_none_of_the_planted_fields_and_says_none(tmp_path: Path, capsys: Any) -> None:
    page, said = render(tmp_path, capsys)
    for planted in PLANTED:
        assert planted not in page, planted
        assert planted not in said, planted
    assert str(tmp_path) not in said and str(FIXTURES) not in said


@pytest.mark.parametrize("car,name,thing", [(2, "car B", "fleet car 2"), (3, "car C", "fleet car 3")])
def test_render_labels_the_page_by_the_car_collect_read(tmp_path: Path, capsys: Any, car: int, name: str, thing: str) -> None:
    d = inputs(tmp_path)
    (d / "car.json").write_text('{"car": %d}\n' % car, encoding="ascii")
    page, _said = render(tmp_path, capsys, d)
    assert "<title>The twin view: %s</title>" % name in page and "<h1>The twin's %s</h1>" % name in page
    assert "holds of %s (%s):" % (name, thing) in page and "car A" not in page and not re.search("@[A-Z]+@", page)
    assert table(page, "vss") == VSS_SHOWN and table(page, "config") == CONFIG_SHOWN and table(page, "releases") == RELEASES_SHOWN


@pytest.mark.parametrize("data", [b'{"car": 0}', b'{"car": 1}', b'{"car": 4}', b'{"car": "3"}', b'{"car": 3.0}', b'{"car": true}', b'{}',
                                  b'{"car": 3, "note": 1}', b'{"car": [3]}', b'3', b''])
def test_a_car_file_of_another_form_refuses_the_render(tmp_path: Path, capsys: Any, data: bytes) -> None:
    d = inputs(tmp_path)
    (d / "car.json").write_bytes(data)
    page, said = render(tmp_path, capsys, d, expect=2)
    assert page == "" and "refused" in said and "car.json" in said and str(tmp_path) not in said


def test_a_car_file_that_cannot_be_read_refuses_the_render(tmp_path: Path, capsys: Any) -> None:
    d = inputs(tmp_path)
    (d / "car.json").mkdir()
    page, said = render(tmp_path, capsys, d, expect=2)
    assert page == "" and "car.json cannot be read" in said


def test_a_car_file_that_is_a_link_to_nowhere_refuses_the_render(tmp_path: Path, capsys: Any) -> None:
    d = inputs(tmp_path)
    try:
        os.symlink(str(tmp_path / "gone"), str(d / "car.json"))
    except (OSError, NotImplementedError):
        pytest.skip("this platform refuses the link")
    page, said = render(tmp_path, capsys, d, expect=2)
    assert page == "" and "car.json cannot be read" in said


@pytest.mark.parametrize("there,error", [(True, FileNotFoundError), (False, PermissionError)])
def test_a_car_file_is_absent_only_when_not_found_and_not_there(tmp_path: Path, capsys: Any, monkeypatch: Any, there: bool, error: Any) -> None:
    """The link to nowhere, where the platform makes none (the name stands there, its reading finds nothing), and a name
    that cannot be looked at: neither is car A."""
    d = inputs(tmp_path)
    if there:
        (d / "car.json").write_bytes(b"{}")
    real = Path.read_bytes

    def nowhere(self: Path) -> bytes:
        if self.name == "car.json":
            raise error(2, "refused here")
        return real(self)
    monkeypatch.setattr(Path, "read_bytes", nowhere)
    page, said = render(tmp_path, capsys, d, expect=2)
    assert page == "" and "car.json cannot be read" in said


def replies_of(car: int) -> Dict[str, bytes]:
    """What collect hands to write_replies for a car: its scenario names the car."""
    docs = {name: json.loads((FIXTURES / name).read_text(encoding="ascii")) for name in ("vss.json", "config.json", "releases.json")}
    docs["config.json"]["state"]["reported"]["scenario"] = "car-%d-loop" % car
    data = {name: json.dumps(doc).encode("ascii") for name, doc in docs.items()}
    if car:
        data["car.json"] = json.dumps({"car": car}).encode("ascii")
    return data


class Stopped(BaseException):
    """A kill: no handler of the module's takes it."""


def stop_at(m: Any, stop: int, how: Any) -> List[str]:
    """Raise `how` at step `stop` (from 0) of the renames and of car.json's removal; the list names each step reached."""
    steps: List[str] = []
    real_replace, real_unlink = os.replace, os.unlink

    def step(name: str) -> None:
        steps.append(name)
        if len(steps) == stop + 1:
            raise how("stopped here")

    def replace(src: Any, dst: Any) -> None:
        step(Path(dst).name)
        real_replace(src, dst)

    def unlink(path: Any, *rest: Any, **kw: Any) -> None:
        if Path(path).name == "car.json":
            step("car.json")
        real_unlink(path, *rest, **kw)
    m.setattr(TV.os, "replace", replace)
    m.setattr(TV.os, "unlink", unlink)
    return steps


@pytest.mark.parametrize("how", [OSError, Stopped])
@pytest.mark.parametrize("new", [0, 2, 3])
@pytest.mark.parametrize("earlier", [0, 2, 3])
def test_a_write_stopped_at_any_step_never_shows_a_car_under_anothers_name(tmp_path: Path, capsys: Any, monkeypatch: Any, earlier: int,
                                                                         new: int, how: Any) -> None:
    """Five steps put the files in place: the mark, the three replies, the car's file or its removal. Stopped at the
    first, the earlier collect stands whole; at any later one, render refuses; not stopped, the new one stands."""
    state = state_with(tmp_path)
    for stop in range(6):
        out = tmp_path / ("in-%d" % stop)
        out.mkdir()
        TV.write_replies(out, replies_of(earlier))
        with monkeypatch.context() as m:
            steps = stop_at(m, stop, how)
            if stop < 5:
                with pytest.raises(TV.ViewError if how is OSError else Stopped):
                    TV.write_replies(out, replies_of(new))
            else:
                TV.write_replies(out, replies_of(new))
        assert steps == ["car.json", "vss.json", "config.json", "releases.json", "car.json"][:stop + 1]
        if how is OSError or stop == 5:
            assert not [p.name for p in out.iterdir() if p.name.endswith(".tmp")]
        (tmp_path / "view" / "twin.html").unlink(missing_ok=True)
        stands = {0: earlier, 5: new}.get(stop)
        page, said = render(tmp_path, capsys, out, state, expect=2 if stands is None else 0)
        if stands is None:
            assert page == "" and "collect again" in said, stop
        else:
            assert "<h1>The twin's %s</h1>" % {0: "car A", 2: "car B", 3: "car C"}[stands] in page
            assert table(page, "config")["scenario"] == ["-", "car-%d-loop" % stands]


def test_the_cars_are_twinctls(rig: "Rig") -> None:
    assert tuple(k for k in TV.CARS if k) == TV.twinctl().FLEET_CARS and 0 in TV.CARS


def test_the_vss_set_is_the_seven_simulated_values_and_the_wheelbase_each_on_channel_s_with_its_unit() -> None:
    doc = json.loads((REPO / "sdv" / "connector" / "twin_allowlist.json").read_text(encoding="utf-8"))
    entries = {e["path"]: e for e in doc["entries"]}
    paths = [p for p, _label, _unit, _kind in TV.VSS_FIELDS]
    assert paths == ["Vehicle.DualVm.Motion.LongitudinalVelocity", "Vehicle.Speed", "Vehicle.Acceleration.Longitudinal",
                     "Vehicle.Chassis.Axle.Row1.SteeringAngle", "Vehicle.AngularVelocity.Yaw",
                     "Vehicle.Powertrain.Transmission.CurrentGear", "Vehicle.Body.Lights.Hazard.IsSignaling",
                     "Vehicle.Chassis.Wheelbase"]
    for path, label, unit, kind in TV.VSS_FIELDS:
        assert "S" in entries[path]["channels"], path
        assert unit == (entries[path]["unit"] or ""), path
        assert kind == {"float": "number", "int8": "gear", "boolean": "bool", "uint16": "whole"}[entries[path]["datatype"]], path
        assert (unit in label) if unit else ("(" not in label), path


def test_the_app_fields_are_six_appstate_leaves_on_channel_s_and_the_enums_are_the_schemas() -> None:
    doc = json.loads((REPO / "sdv" / "connector" / "twin_allowlist.json").read_text(encoding="utf-8"))
    entries = {e["path"]: e for e in doc["entries"]}
    schema = json.loads((REPO / "sdv" / "apps" / "hard-brake-hazard" / "appstate.schema.json").read_text(encoding="utf-8"))
    props = schema["properties"]
    assert [leaf for leaf, _label, _kind in TV.APP_FIELDS] == ["App", "AppVersion", "ImageId", "State", "IsHazardRequested", "ActuateResult"]
    for leaf, _label, kind in TV.APP_FIELDS:
        entry = entries[TV.APP_BRANCH + leaf]
        assert "S" in entry["channels"] and kind in TV.APP_RULES, leaf
        assert (kind == "bool") == (entry["datatype"] == "boolean"), leaf
    assert TV.APP_STATES == tuple(props["state"]["enum"]) and TV.APP_ACTUATE == tuple(props["actuate_result"]["enum"])
    assert "^" + TV.APP_VERSION.pattern + "$" == props["app_version"]["pattern"]
    assert re.fullmatch(props["app"]["pattern"].strip("^$"), TV.APP_NAME)
    assert "".join(w.capitalize() for w in TV.APP_NAME.split("-")) + "." == TV.APP_BRANCH.rsplit(".", 2)[1] + "."
    # the heartbeat counter and the schema's version are allowlisted leaves of the branch and no field of the page
    assert {TV.APP_BRANCH + "Seq", TV.APP_BRANCH + "SchemaVersion"} <= set(entries) and not {"Seq", "SchemaVersion"} & {f[0] for f in TV.APP_FIELDS}


def test_a_whole_app_record_is_shown_field_by_field(tmp_path: Path, capsys: Any) -> None:
    def change(docs: Dict[str, Any]) -> None:
        docs["vss.json"]["state"]["reported"].update({APP + "App": "hard-brake-hazard", APP + "State": "degraded"})
    page, _said = render(tmp_path, capsys, inputs(tmp_path, change))
    assert table(page, "app") == dict({APP + "App": ["hard-brake-hazard"], APP + "State": ["degraded"]}, **APP_SHOWN)
    assert list(table(page, "app")) == [APP + leaf for leaf, _label, _kind in TV.APP_FIELDS]


@pytest.mark.parametrize("leaf,value", [
    ("App", "other-app"), ("App", "Hard-Brake-Hazard"), ("App", 1), ("App", None),
    ("AppVersion", "1.0"), ("AppVersion", "1.0.0-rc1"), ("AppVersion", "1.0.1234"), ("AppVersion", "01.0.0"), ("AppVersion", 1.0),
    ("ImageId", "sha256:" + "A" * 64), ("ImageId", "sha256:" + "a" * 63), ("ImageId", "a" * 64), ("ImageId", 7),
    ("State", "idle"), ("State", "Running"), ("State", "running "), ("State", True),
    ("IsHazardRequested", 1), ("IsHazardRequested", "true"), ("IsHazardRequested", None),
    ("ActuateResult", "failed"), ("ActuateResult", "OK"), ("ActuateResult", 0),
])
def test_an_app_value_off_its_rule_is_not_shown(tmp_path: Path, capsys: Any, leaf: str, value: Any) -> None:
    page, _said = render(tmp_path, capsys, inputs(tmp_path, _set("vss.json", "reported", APP + leaf, value)))
    assert APP + leaf not in table(page, "app")
    assert {k: v for k, v in table(page, "app").items() if k != APP + leaf} == {k: v for k, v in APP_SHOWN.items() if k != APP + leaf}


def test_the_app_is_read_from_the_reported_side_only(tmp_path: Path, capsys: Any) -> None:
    def change(docs: Dict[str, Any]) -> None:
        docs["vss.json"]["state"]["desired"][APP + "State"] = "running"
        docs["vss.json"]["state"]["reported"] = {}
    page, _said = render(tmp_path, capsys, inputs(tmp_path, change))
    assert table(page, "app") == {} and table(page, "vss") == {}


def test_the_absent_rows_are_fixed_and_name_no_allowlisted_leaf(tmp_path: Path, capsys: Any) -> None:
    def change(docs: Dict[str, Any]) -> None:
        docs["vss.json"]["state"]["reported"] = {}
        docs["config.json"]["state"] = {}
    page, _said = render(tmp_path, capsys, inputs(tmp_path, change))
    assert table(page, "absent") == ABSENT_SHOWN == {key: [why] for _label, key, why in TV.ABSENT}
    doc = json.loads((REPO / "sdv" / "connector" / "twin_allowlist.json").read_text(encoding="utf-8"))
    paths = [e["path"] for e in doc["entries"]]
    assert len(paths) == 16
    for word in ("Monitor", "ControlCommand", "Cluster", "Guest"):
        assert not [p for p in paths if word.lower() in p.lower()], word


def test_the_link_names_are_the_cockpit_agents_and_the_table_is_its_table() -> None:
    """render does not load cockpit_agent.py (it imports subprocess); the copies must equal the agent's."""
    saved = list(sys.path)
    sys.path.insert(0, str(REPO / "sdv" / "aaos"))
    try:
        agent = _load("_tv_agent_ref", REPO / "sdv" / "aaos" / "cockpit_agent.py")
    finally:
        sys.path[:] = saved
    assert (TV.COCKPIT.LINK_KEY, TV.COCKPIT.LINK_UP, TV.COCKPIT.LINK_DOWN) == (agent.LINK_KEY, agent.LINK_UP, agent.LINK_DOWN)
    assert [e.key for e in TV.COCKPIT.ct.ENTRIES] == [e.key for e in agent.ct.ENTRIES]


def test_the_config_keys_are_the_status_the_cockpit_table_and_the_link() -> None:
    cockpit = [e.key for e in TV.COCKPIT.ct.ENTRIES]
    assert len(cockpit) == 12
    assert TV.CONFIG_REPORTED == (("image_id", "scenario", "result", "pi5_image_id", "pi5_result") + tuple(cockpit)
                                  + ("cockpit_link",))
    assert TV.STATUS.PI5_KEYS == ("pi5_image_id", "pi5_result") and not set(TV.STATUS.PI5_KEYS) & set(TV.CONFIG_DESIRED)
    assert TV.CONFIG_DESIRED == ("image_id",) + tuple(cockpit) + ("cockpit_link",)
    assert TV.STATUS.KEYS == ("image_id", "scenario", "result")
    assert TV.COCKPIT.LINK_KEY == "cockpit_link" and (TV.COCKPIT.LINK_UP, TV.COCKPIT.LINK_DOWN) == ("up", "down")
    for never in ("rate_hz", "paths", "cockpit_last"):
        assert never not in TV.CONFIG_REPORTED + TV.CONFIG_DESIRED


NUMBERS = [p for p, _label, _unit, kind in TV.VSS_FIELDS if kind == "number"]


@pytest.mark.parametrize("path", NUMBERS)
@pytest.mark.parametrize("raw", ["NaN", "Infinity", "-Infinity", "1e999"])
def test_a_non_finite_number_is_not_shown(tmp_path: Path, capsys: Any, path: str, raw: str) -> None:
    d = inputs(tmp_path)
    text = (d / "vss.json").read_text(encoding="ascii")
    fixture = json.loads((FIXTURES / "vss.json").read_text(encoding="ascii"))["state"]["reported"][path]
    old = '"%s": %s' % (path, json.dumps(fixture))
    assert text.count(old) == 1
    (d / "vss.json").write_text(text.replace(old, '"%s": %s' % (path, raw)), encoding="ascii")
    page, _said = render(tmp_path, capsys, d)
    shown = table(page, "vss")
    assert path not in shown
    assert shown == {k: v for k, v in VSS_SHOWN.items() if k != path}
    assert not re.search(r"(?i)\b(nan|inf|infinity)\b", page)


def _set(doc_name: str, side: str, key: str, value: Any) -> Any:
    def change(docs: Dict[str, Any]) -> None:
        docs[doc_name]["state"][side][key] = value
    return change


@pytest.mark.parametrize("doc_name,side,key,value", [
    ("vss.json", "reported", "Vehicle.Powertrain.Transmission.CurrentGear", 3.0),
    ("vss.json", "reported", "Vehicle.Powertrain.Transmission.CurrentGear", True),
    ("vss.json", "reported", "Vehicle.Powertrain.Transmission.CurrentGear", "3"),
    ("vss.json", "reported", "Vehicle.Body.Lights.Hazard.IsSignaling", 1),
    ("vss.json", "reported", "Vehicle.Body.Lights.Hazard.IsSignaling", "true"),
    ("vss.json", "reported", "Vehicle.Speed", "47.25"),
    ("vss.json", "reported", "Vehicle.Speed", True),
    ("vss.json", "reported", "Vehicle.Speed", None),
    ("config.json", "reported", "image_id", "sha256:" + "9E8D7C6B5A4F3021" * 4),
    ("config.json", "reported", "image_id", "sha256:" + "9e8d7c6b5a4f3021" * 3),
    ("config.json", "reported", "scenario", "urban/loop"),
    ("config.json", "reported", "scenario", 7),
    ("config.json", "reported", "result", "done"),
    ("config.json", "reported", "cockpit_link", "UP"),
    ("config.json", "reported", "0x1140050e", True),
    ("config.json", "reported", "0x1140050e", 0x99),
    ("config.json", "reported", "0x11200604", 1),
    ("config.json", "reported", "0x15600503:0x1", 22.25),
    ("config.json", "reported", "0x15600503:0x1", 33),
    ("config.json", "reported", "0x15600503:0x1", 10 ** 400),
    ("vss.json", "reported", "Vehicle.Powertrain.Transmission.CurrentGear", 128),
    ("vss.json", "reported", "Vehicle.Powertrain.Transmission.CurrentGear", -129),
    ("vss.json", "reported", "Vehicle.Powertrain.Transmission.CurrentGear", 1767225699),
    ("vss.json", "reported", "Vehicle.Powertrain.Transmission.CurrentGear", 123456789012),
    ("vss.json", "reported", "Vehicle.Speed", 123456789012.0),
    ("vss.json", "reported", "Vehicle.Chassis.Wheelbase", 0),
    ("vss.json", "reported", "Vehicle.Chassis.Wheelbase", 10000),
    ("vss.json", "reported", "Vehicle.Chassis.Wheelbase", 1767225699),
    ("vss.json", "reported", "Vehicle.Chassis.Wheelbase", 2875.0),
    ("vss.json", "reported", "Vehicle.Chassis.Wheelbase", True),
    ("vss.json", "reported", "Vehicle.Chassis.Wheelbase", "2875"),
    ("vss.json", "reported", "Vehicle.Speed", 400.5),
    ("vss.json", "reported", "Vehicle.DualVm.Motion.LongitudinalVelocity", -100.5),
    ("vss.json", "reported", "Vehicle.Acceleration.Longitudinal", 1767225699),
    ("vss.json", "reported", "Vehicle.Chassis.Axle.Row1.SteeringAngle", 1080.5),
    ("vss.json", "reported", "Vehicle.AngularVelocity.Yaw", -1000.5),
    ("config.json", "reported", "0x15600503:0x1", 17.0),
    ("config.json", "reported", "0x11400600", 0x24 + 1),
    ("config.json", "reported", "0x11400602", 0x73),
    ("config.json", "reported", "0x11400603", 0x61),
    ("config.json", "reported", "0x11400605", 0x02),
    ("config.json", "reported", "0x11400601", "0x42"),
    ("config.json", "reported", "0x15600503:0x10", 15.5),
    ("config.json", "reported", "0x15600503:0x20", True),
    ("config.json", "reported", "cockpit_link", None),
    ("config.json", "reported", "scenario", "-starts-with-dash"),
    ("config.json", "reported", "scenario", "a" * 49),
    ("config.json", "reported", "result", None),
    ("vss.json", "reported", "Vehicle.Chassis.Axle.Row1.SteeringAngle", [1.0]),
    ("vss.json", "reported", "Vehicle.AngularVelocity.Yaw", {"v": 1.0}),
])
def test_a_value_off_its_rule_is_not_shown(tmp_path: Path, capsys: Any, doc_name: str, side: str, key: str, value: Any) -> None:
    page, _said = render(tmp_path, capsys, inputs(tmp_path, _set(doc_name, side, key, value)))
    section = "vss" if doc_name == "vss.json" else "config"
    shown = table(page, section)
    if section == "vss":
        assert key not in shown
    else:
        assert shown.get(key, ["-", "-"])[1] == "-"
        assert CONFIG_SHOWN[key][1] not in shown.get(key, [])


def test_the_vss_ranges_cover_each_number_the_gear_and_the_wheelbase_and_the_gear_is_int8() -> None:
    assert set(TV.VSS_RANGE) == {p for p, _label, _unit, kind in TV.VSS_FIELDS if kind in ("number", "gear", "whole")}
    assert TV.VSS_RANGE["Vehicle.Powertrain.Transmission.CurrentGear"] == (-128, 127)
    assert TV.VSS_RANGE["Vehicle.Chassis.Wheelbase"] == (1, 9999)          # a length: never zero or below
    for path, (low, high) in TV.VSS_RANGE.items():
        assert low < high and abs(low) < 10 ** 4 and abs(high) < 10 ** 4, path
        assert low < 0 or path == "Vehicle.Chassis.Wheelbase", path


@pytest.mark.parametrize("key,value,cell", [
    ("Vehicle.Powertrain.Transmission.CurrentGear", -128, "-128"),
    ("Vehicle.Powertrain.Transmission.CurrentGear", 127, "127"),
    ("Vehicle.Speed", -400.0, "-400.0"),
    ("Vehicle.Speed", 400, "400"),
    ("Vehicle.Chassis.Axle.Row1.SteeringAngle", 1080.0, "1080.0"),
    ("Vehicle.Chassis.Wheelbase", 1, "1"),
    ("Vehicle.Chassis.Wheelbase", 9999, "9999"),
])
def test_a_value_at_the_edge_of_its_range_is_shown(tmp_path: Path, capsys: Any, key: str, value: Any, cell: str) -> None:
    page, _said = render(tmp_path, capsys, inputs(tmp_path, _set("vss.json", "reported", key, value)))
    assert table(page, "vss")[key] == [cell]


def test_a_whole_temperature_is_shown_as_its_float(tmp_path: Path, capsys: Any) -> None:
    def change(docs: Dict[str, Any]) -> None:
        docs["config.json"]["state"]["desired"]["0x15600503:0x1"] = 21
        docs["config.json"]["state"]["reported"]["0x15600503:0x1"] = 22
        docs["config.json"]["state"]["reported"]["0x15600503:0x20"] = 28
    page, _said = render(tmp_path, capsys, inputs(tmp_path, change))
    shown = table(page, "config")
    assert shown["0x15600503:0x1"] == ["21.0", "22.0"] and shown["0x15600503:0x20"] == ["-", "28.0"]


def test_the_page_scan_refuses_an_account_shaped_run() -> None:
    lits = TV.REDACT.Literals({"thing": [LITERAL]})
    page = TV.build_page([("Current gear", "Vehicle.Powertrain.Transmission.CurrentGear", "123456789012")], [], [])
    assert TV.page_findings(page, lits)
    assert TV.page_findings(TV.build_page([], [], []), lits) == []


def test_a_config_row_with_neither_side_is_not_shown(tmp_path: Path, capsys: Any) -> None:
    def change(docs: Dict[str, Any]) -> None:
        del docs["config.json"]["state"]["reported"]["result"]
        docs["config.json"]["state"]["reported"]["cockpit_link"] = None
        docs["config.json"]["state"]["desired"] = "not an object"
    page, _said = render(tmp_path, capsys, inputs(tmp_path, change))
    shown = table(page, "config")
    assert "result" not in shown and "cockpit_link" not in shown
    assert shown["image_id"] == ["-", REPORTED_ID] and shown["0x1140050e"] == ["-", "0x31"]


def test_only_tags_of_the_two_forms_with_a_sha256_digest_are_listed(tmp_path: Path, capsys: Any) -> None:
    def change(docs: Dict[str, Any]) -> None:
        docs["releases.json"]["imageIds"] += [{"imageDigest": "sha256:" + "ab" * 32, "imageTag": t}
                                              for t in ("rel-001", "test-12", "Rel-0009", "rel_0009", "test-0009-1", "release-0009",
                                                        "rel-0009\n", " test-0009", 9, None)]
        docs["releases.json"]["imageIds"] += [{"imageDigest": d, "imageTag": "test-0010"} for d in ("sha256:" + "ab" * 31, "sha512:" + "ab" * 32, 5,
                                                                          "sha256:" + "ab" * 32 + "0", "sha256:" + "ab" * 32 + " 2026-01-01")]
        docs["releases.json"]["imageIds"] += ["rel-0011", None, {"imageTag": "rel-0012"}]
    page, _said = render(tmp_path, capsys, inputs(tmp_path, change))
    assert table(page, "releases") == RELEASES_SHOWN


def test_a_release_listed_twice_is_listed_once(tmp_path: Path, capsys: Any) -> None:
    def change(docs: Dict[str, Any]) -> None:
        docs["releases.json"]["imageIds"] += [dict(i) for i in docs["releases.json"]["imageIds"] if i.get("imageTag") == "rel-0007"]
    page, _said = render(tmp_path, capsys, inputs(tmp_path, change))
    assert table(page, "releases") == RELEASES_SHOWN


def test_an_input_over_its_size_bound_is_refused(tmp_path: Path, capsys: Any) -> None:
    d = inputs(tmp_path)
    text = (d / "vss.json").read_text(encoding="ascii")
    (d / "vss.json").write_text(text + " " * (TV.INPUT_MAX_BYTES + 1 - len(text)), encoding="ascii")
    page, said = render(tmp_path, capsys, d, expect=2)
    assert page == "" and "larger than an input" in said


def test_an_input_that_lists_nothing_gives_empty_tables(tmp_path: Path, capsys: Any) -> None:
    def change(docs: Dict[str, Any]) -> None:
        docs["vss.json"] = {"state": {}}
        docs["config.json"] = {"state": {"reported": None}}
        docs["releases.json"] = {"imageIds": "none"}
    page, _said = render(tmp_path, capsys, inputs(tmp_path, change))
    assert table(page, "vss") == {} and table(page, "config") == {} and table(page, "releases") == {}


# ------------------------------------------------------------------------------------------------ render: the order of the rules

def test_redaction_comes_before_the_allowlist(tmp_path: Path, capsys: Any) -> None:
    secret = j("examplezz", "scenario")                 # a name of the scenario's form that is also a literal
    state = state_with(tmp_path, {"thing": [LITERAL], "scenario-name": [secret]})
    page, said = render(tmp_path, capsys, inputs(tmp_path, _set("config.json", "reported", "scenario", secret)), state)
    assert secret not in page and secret not in said
    assert "scenario" not in table(page, "config")
    assert table(page, "config")["image_id"] == CONFIG_SHOWN["image_id"]


def test_a_page_the_scanner_still_refuses_is_not_written(tmp_path: Path, capsys: Any) -> None:
    state = state_with(tmp_path, {"thing": ["twin's car"]})      # a literal the page's own heading spells
    out = tmp_path / "view" / "twin.html"
    out.parent.mkdir(parents=True)
    out.write_bytes(b"the page of an earlier render\n")
    rc, said = run(["render", "--in", FIXTURES, "--out", out, "--state-dir", state], capsys)
    assert rc == 2, said
    assert "refused" in said and "twin's car" not in said
    assert out.read_bytes() == b"the page of an earlier render\n"
    assert sorted(p.name for p in out.parent.iterdir()) == ["twin.html"]
    fresh = tmp_path / "view" / "new.html"
    rc, said = run(["render", "--in", FIXTURES, "--out", fresh, "--state-dir", state], capsys)
    assert rc == 2 and not fresh.exists()


def test_encoded_text_in_an_input_refuses_the_render_and_nothing_is_written(tmp_path: Path, capsys: Any) -> None:
    block = ("U29tZSBwbGFudGVkIGJ5dGVzIHRoYXQgbm8gcnVsZSByZWFkcywgaW4gYSBmaWVsZCBvdXRzaWRlIHRoZSBhbGxvd2xpc3Q" * 2)
    page, said = render(tmp_path, capsys, inputs(tmp_path, _set("config.json", "reported", "note", block)), expect=2)
    assert page == "" and "undecoded data" in said and block[:16] not in said


def test_a_refusal_line_the_redactor_refuses_is_not_printed(tmp_path: Path, capsys: Any, monkeypatch: Any) -> None:
    block = ("U29tZSBwbGFudGVkIGJ5dGVzIHRoYXQgbm8gcnVsZSByZWFkcywgaW4gYSBmaWVsZCBvdXRzaWRlIHRoZSBhbGxvd2xpc3Q" * 2)

    def boom(texts: Any, literals: Any) -> str:
        raise TV.ViewError(block)
    monkeypatch.setattr(TV, "page_of", boom)
    page, said = render(tmp_path, capsys, expect=2)
    assert page == "" and "is not printed" in said and block[:16] not in said


def test_every_value_is_html_escaped() -> None:
    hostile = '<script>x()</script>&"\''
    page = TV.build_page([(hostile, hostile, hostile)], [(hostile, hostile, hostile, hostile)], [(hostile, hostile, hostile)])
    assert "<script" not in page and hostile not in page
    assert page.count("&lt;script&gt;x()&lt;/script&gt;&amp;&quot;&#x27;") == 10
    assert TV.esc(hostile) == "&lt;script&gt;x()&lt;/script&gt;&amp;&quot;&#x27;"


def test_a_long_value_may_break_inside_its_cell_and_is_there_whole(tmp_path: Path, capsys: Any) -> None:
    page, _said = render(tmp_path, capsys)              # the look itself was read in a browser at 1280 and 390 px
    assert "td.v { overflow-wrap: anywhere; }" in page and '<meta name="viewport"' in page
    assert "@media (max-width: 760px)" in page and '">%s</td>' % APP_ID in page


@pytest.mark.parametrize("history", [False, True])
def test_the_page_is_one_self_contained_file(tmp_path: Path, capsys: Any, history: bool) -> None:
    page = history_page(tmp_path, capsys, DRIVE)[0] if history else render(tmp_path, capsys)[0]
    assert ('<section id="history">' in page) is history
    low = page.lower()
    for never in ("<script", "<form", "<input", "<iframe", "<link", "<img", "<object", "<embed", "<base", "src=", "href=", "action=",
                  "url(", "@import", "http:", "https:", "ftp:", "file:", "//", "javascript:", "data:"):
        assert never not in low, never
    assert not re.search(r"\son[a-z]+\s*=", low)
    assert low.startswith("<!doctype html>") and low.rstrip().endswith("</html>")
    assert "content-security-policy" in low and "default-src 'none'" in low
    assert page.isascii() and "\r" not in page


# ------------------------------------------------------------------------------------------------ render: the last drive

T0 = 1767225600000                                  # 2026-01-01 00:00 UTC
S = 1000
#: a drive of a minute: gear 1 then 2, the hazard on from 0:40 to 0:45, the car at rest from 0:50
DRIVE: List[List[Any]] = [[T0 + k * S, 36.5 if k < 30 else 54.0 if k < 50 else 0.0, 1 if k < 30 else 2, 1 if 40 <= k < 45 else 0] for k in range(61)]


def stored(rows: Any, **other: Any) -> Dict[str, Any]:
    return dict({"v": 1, "local": False, "car": 0, "paths": list(TV.SERIES_PATHS), "rows": rows}, **other)


def history_page(tmp_path: Path, capsys: Any, rows: Any, expect: int = 0, in_dir: Any = FIXTURES, **other: Any) -> Tuple[str, str]:
    f = tmp_path / "stored-series.json"
    f.write_text(rows if isinstance(rows, str) else json.dumps(stored(rows, **other)), encoding="ascii")
    out = tmp_path / "history.html"
    state = tmp_path / "state"
    rc, said = run(["render", "--in", in_dir, "--out", out, "--state-dir", state if state.is_dir() else state_with(tmp_path),
                    "--series", f], capsys)
    assert rc == expect, said
    return out.read_text(encoding="ascii") if out.exists() else "", said


def history(page: str) -> Dict[str, List[str]]:
    return table(page, "history")


def test_the_last_drive_is_shown_in_words_and_as_a_chart(tmp_path: Path, capsys: Any) -> None:
    page, _said = history_page(tmp_path, capsys, DRIVE)
    assert history(page) == {"length": ["1:00"], "top-speed": ["54.0"], "gears": ["1, 2"], "hazard-on": ["0:40 to 0:45"]}
    assert page.count('<polyline class="speed"') == 1 and page.count('<path class="gear"') == 2 and page.count('<rect class="on"') == 1
    assert "0:40: 54.0 km/h, gear 2, hazard lights on" in page
    # x runs from 96 to 984 over the minute: the bar stands at 40/60 of it and is 5/60 wide
    assert '<rect class="on" x="688.0" y="386.0" width="74.0"' in page
    plain, _said = render(tmp_path, capsys, state=tmp_path / "state")
    start, end = page.index('<section id="history">'), page.index('<section id="app">')
    assert page[:start] + page[end:] == plain, "the section changed the rest of the page"


def test_the_page_says_how_old_the_data_is_and_that_it_is_sampled(tmp_path: Path, capsys: Any, monkeypatch: Any) -> None:
    monkeypatch.setattr(TV, "now_ms", lambda: T0 + 60 * S + 3 * 3600 * S + 59 * S)
    page, _said = history_page(tmp_path, capsys, DRIVE)
    assert "The last sample shown with a speed is of 2026-01-01 00:01 UTC by the sender&#x27;s clock. " \
           "It was about 3 hours old when this page was made, at 2026-01-01 03:01 UTC" in page
    assert "between two samples, such as a short hazard, can be missing" in page and "samples of a simulated drive" in page


@pytest.mark.parametrize("age_s,words", [
    (0, "less than two minutes old"), (119, "less than two minutes old"), (120, "about 2 minutes old"), (7199, "about 119 minutes old"),
    (7200, "about 2 hours old"), (172799, "about 47 hours old"), (172800, "about 2 days old"), (-60, "less than two minutes old"),
    (-61, "how old it is cannot be said"),
])
def test_the_age_in_words(age_s: int, words: str) -> None:
    assert words in TV.age_text(T0, T0 + age_s * S)


def test_only_the_last_drive_is_shown_with_a_minute_on_either_side(tmp_path: Path, capsys: Any) -> None:
    first = [[T0 + k * S, 90.0, 5, 1] for k in range(30)]
    second = [[T0 + (400 + k) * S, 20.0 if 100 <= k < 130 else 0.0, 1, 0] for k in range(400)]
    page, _said = history_page(tmp_path, capsys, first + second)
    assert history(page) == {"length": ["2:29"], "top-speed": ["20.0"], "gears": ["1"], "hazard-on": ["in no sample"]}
    near = [[T0 + k * S, 90.0, 5, 0] for k in range(30)] + [[T0 + (29 + 300 + k) * S, 20.0, 1, 0] for k in range(30)]
    assert history(history_page(tmp_path, capsys, near)[0])["length"] == ["5:58"], "a pause of just five minutes is inside one drive"


def test_a_break_in_the_samples_breaks_the_lines(tmp_path: Path, capsys: Any) -> None:
    rows = [r for r in DRIVE if not 10 * S <= r[0] - T0 < 20 * S]                       # nothing stored for ten seconds
    page, _said = history_page(tmp_path, capsys, rows)
    assert page.count('<polyline class="speed"') == 2 and page.count('<path class="gear"') == 3
    rows = [r[:1] + [None] + r[2:] if r[0] == T0 + 10 * S else r for r in DRIVE]        # one sample without a speed
    page, _said = history_page(tmp_path, capsys, rows)
    assert page.count('<polyline class="speed"') == 2 and page.count('<path class="gear"') == 2


def test_spans_hold_a_value_to_the_next_sample_and_never_over_a_break() -> None:
    def lamp(*pairs: Any) -> List[Any]:
        return [(t * S, 0.0, 0, v) for t, v in pairs]
    assert TV.spans(lamp((0, True), (1, True), (2, False), (9, False), (10, None), (11, True)), 3) == [
        (True, 0, 2 * S), (False, 2 * S, 2 * S), (False, 9 * S, 10 * S), (True, 11 * S, 11 * S)]


def test_a_long_drive_keeps_its_peak_and_stays_small(tmp_path: Path, capsys: Any) -> None:
    rows = [[T0 + k * 100, 131.3 if k == 40001 else 50.0 + k % 7, 5, 1 if k % 1000 < 20 else 0] for k in range(72000)]
    page, _said = history_page(tmp_path, capsys, rows)
    got = history(page)
    assert got["length"] == ["2:00:00"] and got["top-speed"] == ["131.3"] and got["hazard-on"][0].endswith("; and later, see the chart")
    assert len(page) < 200000
    top = min(float(p.split(",")[1]) for p in re.findall(r'<polyline class="speed" points="([^"]*)"', page)[0].split())
    assert top == pytest.approx(194 - 160 * 131.3 / 150, abs=0.06)


@pytest.mark.parametrize("cells", [
    lambda k: [50.0, k % 2, 0], lambda k: [50.0, 1, k % 2], lambda k: [50.0 if k % 2 else None, 1, 0],
    lambda k: [None if k % 5 == 4 else 50.0, k % 3, k % 2],
])
def test_a_long_series_that_changes_at_every_sample_stays_a_small_page(cells: Any) -> None:
    samples = TV.series_samples(stored([[T0 + k * 100] + cells(k) for k in range(72000)]), False, 0)
    assert len(TV.history_section(samples, False, T0)) < 600000


def test_a_peak_among_short_runs_of_a_long_drive_is_drawn() -> None:
    drive = [(T0 + k * 100, None if k % 3 == 2 else 131.0 if k == 40000 else 50.0, 1, False) for k in range(72000)]
    marks = [float(v) for v in re.findall(r'<circle class="dot" cx="[^"]*" cy="([^"]*)"', TV.chart(drive))]
    assert min(marks) == pytest.approx(194 - 160 * 131.0 / 150, abs=0.06)


def test_no_value_is_said_inside_a_break() -> None:
    drive = [(T0 + k * S, 20.0, 1, False) for k in range(61) if not 20 < k < 40]
    at = [float(x) for x in re.findall(r'<rect class="hover" x="([^"]*)"', TV.chart(drive))]
    left, right = 96 + 888 * 20 / 60, 96 + 888 * 40 / 60
    assert at and not [x for x in at if left < x and x + 7.4 < right]
    assert len([x for x in at if x + 7.4 <= left + 0.1]) == 40 and len([x for x in at if x >= right - 0.1]) == 40


def test_a_hazard_shorter_than_a_second_is_said_at_one_time_and_no_speed_is_minus_nothing(tmp_path: Path, capsys: Any) -> None:
    page, _said = history_page(tmp_path, capsys, [[T0 + k * 100, 20.0 if k < 80 else -0.04, 1, 1 if k == 50 else 0] for k in range(100)])
    assert history(page)["hazard-on"] == ["at 0:05"]
    assert "-0.0" not in page and ": 0.0 km/h" in page


def test_a_drive_whose_gear_is_always_0_has_no_known_gear(tmp_path: Path, capsys: Any) -> None:
    rows = [[T0 + k * S, 15.0, None if k == 5 else 0, 0] for k in range(30)]
    page, _said = history_page(tmp_path, capsys, rows)
    assert history(page)["gears"] == ["not known: 0 in every sample, though the car moves"]
    assert '<path class="gear"' not in page and "Gear: not known" in page and "gear not known" in page and "gear 0" not in page
    page, _said = history_page(tmp_path, capsys, rows + [[T0 + 30 * S, 15.0, 1, 0]])        # one known gear: 0 is neutral again
    assert history(page)["gears"] == ["0, 1"] and '<path class="gear"' in page and "gear 0" in page and "not known (" not in page


def test_the_shadows_one_gear_of_0_is_not_called_neutral() -> None:
    label = TV.vss_rows({"state": {"reported": {TV.SPEED: 15.0, TV.GEAR: 0}}})[1]
    assert label == ("Current gear, 0 for neutral or not known", TV.GEAR, "0")


def test_a_drive_in_reverse_and_a_single_sample_are_drawn(tmp_path: Path, capsys: Any) -> None:
    page, _said = history_page(tmp_path, capsys, [[T0 + k * S, -7.5, -1, None] for k in range(20)])
    assert history(page) == {"length": ["0:19"], "top-speed": ["-7.5"], "gears": ["-1"], "hazard-on": ["no value stored"]}
    page, _said = history_page(tmp_path, capsys, [[T0, 12.0, None, 1]])
    assert '<circle class="dot"' in page and history(page)["gears"] == ["no value stored"] and history(page)["hazard-on"] == ["at 0:00"]


@pytest.mark.parametrize("rows,words", [
    ([], "the series holds no sample"), ([[T0, 0.0, 0, 0], [T0 + S, 1.0, 0, 0]], "in no stored sample does the car move")])
def test_a_series_with_no_drive_says_so(tmp_path: Path, capsys: Any, rows: Any, words: str) -> None:
    page, _said = history_page(tmp_path, capsys, rows)
    assert words in page and history(page) == {} and "<svg" not in page
    assert ("The last sample stored with a speed is of" in page) is bool(rows)


def test_a_speed_that_ends_ends_the_drive_though_other_values_go_on(tmp_path: Path, capsys: Any, monkeypatch: Any) -> None:
    """The feed died at 0:20: the connector sends no speed from then on, and the hazard light still stands."""
    monkeypatch.setattr(TV, "now_ms", lambda: T0 + 1200 * S)
    rows = [[T0 + k * S, 50.0 if k <= 20 else None, 1 if k <= 20 else None, 1] for k in range(1200)]
    page, _said = history_page(tmp_path, capsys, rows)
    assert TV.LEAD_MS == 60 * S and history(page)["length"] == ["1:20"]          # the page shows a minute past the last sample that moves
    assert "The last sample shown with a speed is of 2026-01-01 00:00 UTC" in page and "about 19 minutes old" in page
    page, _said = history_page(tmp_path, capsys, [[T0, None, None, 1]])
    assert "The last sample stored is of" in page


@pytest.mark.parametrize("cells", [[401.0, 200, 2], ["36.5", "1", "1"], [True, True, True], [None, 1.0, 1.0]])
def test_a_cell_off_its_rule_is_no_value(tmp_path: Path, capsys: Any, cells: Any) -> None:
    page, _said = history_page(tmp_path, capsys, [[T0, 10.0, 1, 0], [T0 + S] + cells])
    assert history(page) == {"length": ["0:01"], "top-speed": ["10.0"], "gears": ["1"], "hazard-on": ["in no sample"]}


@pytest.mark.parametrize("change", [
    {"v": 2}, {"v": True}, {"paths": ["Vehicle.Speed"]}, {"rows": {}}, {"rows": [[T0, 1.0, 1]]}, {"rows": [5]}, {"rows": [[1.5, 1.0, 1, 0]]},
    {"rows": [[1767225600, 1.0, 1, 0]]}, {"note": "planted"}, {"local": 0}, {"car": False}, {"local": True}, {"car": 2},
])
def test_a_series_of_another_form_source_or_car_is_refused_and_nothing_is_written(tmp_path: Path, capsys: Any, change: Any) -> None:
    page, said = history_page(tmp_path, capsys, json.dumps(dict(stored(DRIVE), **change)), expect=2)
    assert page == "" and "--series" in said and "planted" not in said and str(tmp_path) not in said


def test_a_fleet_cars_series_goes_on_that_cars_page_only(tmp_path: Path, capsys: Any) -> None:
    d = inputs(tmp_path)
    (d / "car.json").write_text('{"car": 2}', encoding="ascii")
    page, _said = history_page(tmp_path, capsys, DRIVE, in_dir=d, car=2)
    assert "car B" in page and history(page)["length"] == ["1:00"]
    (tmp_path / "history.html").unlink()
    assert history_page(tmp_path, capsys, DRIVE, expect=2, in_dir=d)[0] == ""


def test_a_series_that_cannot_be_read_or_parsed_is_refused_and_no_path_is_said(tmp_path: Path, capsys: Any) -> None:
    out = tmp_path / "x.html"
    rc, said = run(["render", "--in", FIXTURES, "--out", out, "--state-dir", state_with(tmp_path), "--series", tmp_path / "none.json"], capsys)
    assert rc == 2 and "--series cannot be read" in said and str(tmp_path) not in said and not out.exists()
    for text in ("[]", "{", '{"v": 1, "v": 1}'):
        assert history_page(tmp_path, capsys, text, expect=2)[0] == ""


# ------------------------------------------------------------------------------------------------ render: where it reads and writes

def test_out_inside_a_work_tree_is_refused(tmp_path: Path, capsys: Any) -> None:
    tree = tmp_path / "checkout"
    (tree / ".git").mkdir(parents=True)
    (tree / "docs").mkdir()
    state = state_with(tmp_path)
    for out in (tree / "twin.html", tree / "docs" / "twin.html"):
        rc, said = run(["render", "--in", FIXTURES, "--out", out, "--state-dir", state], capsys)
        assert rc == 2 and "work tree" in said, said
        assert not out.exists()
        assert str(tree) not in said


def test_out_that_is_a_directory_or_has_no_directory_is_refused(tmp_path: Path, capsys: Any) -> None:
    state = state_with(tmp_path)
    (tmp_path / "adir").mkdir()
    for out in (tmp_path / "adir", tmp_path / "none" / "twin.html"):
        rc, said = run(["render", "--in", FIXTURES, "--out", out, "--state-dir", state], capsys)
        assert rc == 2 and "not a file in a directory that exists" in said, said
    assert list((tmp_path / "adir").iterdir()) == [] and not (tmp_path / "none").exists()


def test_a_page_that_cannot_be_renamed_into_place_leaves_the_earlier_one(tmp_path: Path, capsys: Any, monkeypatch: Any) -> None:
    out = tmp_path / "view" / "twin.html"
    out.parent.mkdir()
    out.write_bytes(b"the page of an earlier render\n")

    def no_rename(_src: str, _dst: str) -> None:
        raise PermissionError(13, "refused here")
    monkeypatch.setattr(TV.os, "replace", no_rename)
    rc, said = run(["render", "--in", FIXTURES, "--out", out, "--state-dir", state_with(tmp_path)], capsys)
    assert rc == 2 and "cannot be written" in said, said
    assert out.read_bytes() == b"the page of an earlier render\n"
    assert sorted(p.name for p in out.parent.iterdir()) == ["twin.html"]


def test_a_stray_word_on_the_command_line_is_not_echoed(tmp_path: Path, capsys: Any) -> None:
    stray = tmp_path / j("stray", "-word-zz")
    with pytest.raises(SystemExit) as e:
        TV.main(["render", "--in", str(FIXTURES), "--out", str(tmp_path / "x.html"), "--state-dir", str(tmp_path), str(stray)])
    assert e.value.code == 2
    got = capsys.readouterr()
    said = got.out + got.err
    assert "refused" in said and str(stray) not in said and "stray-word" not in said


def test_a_refusal_holding_a_literal_is_redacted(tmp_path: Path, capsys: Any, monkeypatch: Any) -> None:
    def refuse(_texts: Any, _literals: Any) -> str:
        raise TV.ViewError("a refusal that quotes %s" % LITERAL)
    monkeypatch.setattr(TV, "page_of", refuse)
    page, said = render(tmp_path, capsys, expect=2)
    assert page == "" and "refused" in said and LITERAL not in said


def test_the_last_net_names_the_type_only_and_says_nothing_was_written(tmp_path: Path, capsys: Any, monkeypatch: Any) -> None:
    where = str(tmp_path / j("secret", "-path-zz"))

    def boom(_texts: Any, _literals: Any) -> str:
        raise RuntimeError("stopped at %s" % where)
    monkeypatch.setattr(TV, "page_of", boom)
    page, said = render(tmp_path, capsys, expect=2)
    assert page == "" and "(RuntimeError): nothing was written" in said
    assert where not in said and "secret-path" not in said


def test_out_and_the_state_directory_are_required(tmp_path: Path, capsys: Any) -> None:
    state = state_with(tmp_path)
    for argv in (["render", "--in", FIXTURES, "--state-dir", state], ["render", "--in", FIXTURES, "--out", tmp_path / "x.html"],
                 ["render", "--out", tmp_path / "x.html", "--state-dir", state], ["collect"]):
        with pytest.raises(SystemExit) as e:
            TV.main([str(a) for a in argv])
        assert e.value.code == 2
    capsys.readouterr()
    assert not (tmp_path / "x.html").exists() and not list(Path.cwd().glob("*.html"))


def test_a_state_directory_inside_a_work_tree_is_refused(tmp_path: Path, capsys: Any) -> None:
    tree = tmp_path / "checkout"
    (tree / ".git").mkdir(parents=True)
    state = state_with(tree)
    out = tmp_path / "twin.html"
    rc, said = run(["render", "--in", FIXTURES, "--out", out, "--state-dir", state], capsys)
    assert rc == 2 and "work tree" in said and not out.exists()


@pytest.mark.parametrize("name,data", [
    ("vss.json", None), ("config.json", None), ("releases.json", None),
    ("vss.json", b"{\"state\": "), ("config.json", b"[1, 2]"), ("releases.json", b"\xff\xfe"),
    ("vss.json", b"{\"a\": 1, \"a\": 2}"),
])
def test_a_missing_or_malformed_input_is_refused_and_nothing_is_written(tmp_path: Path, capsys: Any, name: str, data: Any) -> None:
    d = inputs(tmp_path)
    if data is None:
        (d / name).unlink()
    else:
        (d / name).write_bytes(data)
    page, said = render(tmp_path, capsys, d, expect=2)
    assert page == "" and "refused" in said and str(tmp_path) not in said


def test_render_loads_no_twinctl_and_runs_offline(tmp_path: Path) -> None:
    state = state_with(tmp_path)
    out = tmp_path / "twin.html"
    code = ("import importlib.util, sys\n"
            "spec = importlib.util.spec_from_file_location('tv', sys.argv[1])\n"
            "mod = importlib.util.module_from_spec(spec); sys.modules['tv'] = mod; spec.loader.exec_module(mod)\n"
            "rc = mod.main(['render', '--in', sys.argv[2], '--out', sys.argv[3], '--state-dir', sys.argv[4]])\n"
            "names = sorted(m for m, v in list(sys.modules.items()) if 'twinctl' in str(getattr(v, '__file__', '') or '') or m in "
            "('socket', 'ssl', 'urllib.request', 'http.client', 'subprocess', 'boto3', 'botocore'))\n"
            "print('rc', rc, 'loaded', names)\n")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("TWIN_", "AWS_"))}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    done = subprocess.run([sys.executable, "-I", "-B", "-c", code, str(MODULE), str(FIXTURES), str(out), str(state)], capture_output=True,
                          text=True, timeout=120, env=env)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip().endswith("rc 0 loaded []"), done.stdout
    assert out.is_file()


def test_twin_view_is_the_one_module_of_its_name() -> None:
    found = []
    for root, dirs, names in os.walk(str(REPO)):
        dirs[:] = [d for d in dirs if d not in (".git", "__pycache__", ".mypy_cache", ".ruff_cache", ".pytest_cache", "sdv-out")]
        found += [os.path.relpath(os.path.join(root, n), str(REPO)).replace(os.sep, "/") for n in names if n.startswith("twin_view.")]
    assert found == ["sdv/cloud/twin_view.py"]


def test_the_module_imports_the_standard_library_only() -> None:
    tree = ast.parse(MODULE.read_text(encoding="utf-8"))
    top = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            top |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0
            top.add((node.module or "").split(".")[0])
    assert top and top <= set(sys.stdlib_module_names) | {"__future__"}, sorted(top - set(sys.stdlib_module_names))
    text = MODULE.read_text(encoding="utf-8")
    assert "\r" not in text and text.isascii()


# ------------------------------------------------------------------------------------------------ collect, on the stand-in

ACCOUNT = "123456789012"
REGION = "eu-west-1"
PREFIX = j("exampleview", "yy")
THING = j(PREFIX, "-thing")
SUFFIX = j("9f8e7d", "6c5b4a")
ROLE = j("example", "-viewer-role", "-yy")
PROFILE = j("example", "-viewer", "-yy")
READS = [("sts", "get-caller-identity"), ("iot-data", "get-thing-shadow"), ("iot-data", "get-thing-shadow"), ("ecr", "list-images")]


class Rig:
    """A state directory with its names and literals, and the stand-in's account holding the fixtures' documents."""

    def __init__(self, base: Path, monkeypatch: Any) -> None:
        self.state = base / "state"
        self.stub = base / "stub"
        self.state.mkdir(parents=True)
        self.stub.mkdir()
        names = {"TWIN_ACCOUNT": ACCOUNT, "TWIN_REGION": REGION, "TWIN_PROFILE": PROFILE, "TWIN_OPERATOR_ROLE": ROLE,
                 "TWIN_PREFIX": PREFIX, "TWIN_THING": THING, "TWIN_BUCKET_SUFFIX": SUFFIX, "TWIN_NOTICE": "0"}
        (self.state / "names.env").write_text("".join("%s=%s\n" % kv for kv in sorted(names.items())), encoding="ascii")
        lits = {"prefix": [PREFIX], "thing": [THING], "bucket-suffix": [SUFFIX], "account": [ACCOUNT], "operator-role": [ROLE],
                "profile": [PROFILE]}
        (self.state / "literals.json").write_text(json.dumps({"v": 1, "literals": lits}), encoding="ascii")
        self.docs = {name: json.loads((FIXTURES / name).read_text(encoding="ascii")) for name in ("vss.json", "config.json", "releases.json")}
        images = [{"imageDigest": i["imageDigest"], "imageTags": [i["imageTag"]] if "imageTag" in i else []}
                  for i in self.docs["releases.json"]["imageIds"]]
        self.put({"account": ACCOUNT, "region": REGION, "profile": PROFILE, "faults": [],
                  "identity": {"UserId": j("AROA", "EXAMPLEVIEWEXAMP", ":session"),
                               "Arn": "arn:aws:sts::%s:assumed-role/%s/session" % (ACCOUNT, ROLE)},
                  "things": {THING: {"shadows": {"vss": self.docs["vss.json"], "config": self.docs["config.json"]}, "principals": {}}},
                  "repositories": {"sdv-twin/releases": {"images": images}}})
        for k in list(os.environ):
            if k.startswith(("TWIN_", "AWS_")) or k == "STUB_AWS_DIR":
                monkeypatch.delenv(k)
        monkeypatch.setenv("TWIN_AWS", str(STUB))                  # the stand-in, never the CLI
        monkeypatch.setenv("STUB_AWS_DIR", str(self.stub))

    def account(self) -> Dict[str, Any]:
        return dict(json.loads((self.stub / "account.json").read_text(encoding="utf-8")))

    def put(self, account: Dict[str, Any]) -> None:
        (self.stub / "account.json").write_text(json.dumps(account, indent=1, sort_keys=True), encoding="utf-8")

    def log(self) -> List[Dict[str, Any]]:
        p = self.stub / "log.jsonl"
        return [json.loads(x) for x in p.read_text(encoding="utf-8").split("\n") if x.strip()] if p.is_file() else []

    def ops(self) -> List[Tuple[str, str]]:
        return [(e["argv"][0], e["argv"][1]) for e in self.log()]

    def collect(self, capsys: Any, out: Optional[Path] = None, expect: int = 0) -> Tuple[Path, str]:
        out = out if out is not None else self.state / "view-in"
        rc, said = run(["collect", "--out", out, "--state-dir", self.state], capsys)
        assert rc == expect, said
        return out, said


@pytest.fixture
def rig(tmp_path: Path, monkeypatch: Any) -> Rig:
    return Rig(tmp_path / "twin", monkeypatch)


def test_collect_on_the_stand_in_reads_only_and_writes_the_three_replies_under_the_state(rig: Rig, capsys: Any) -> None:
    out, said = rig.collect(capsys)
    assert rig.ops() == READS
    assert not [e for e in rig.log() if e["w"]]
    assert [e["argv"][5] for e in rig.log() if e["argv"][1] == "get-thing-shadow"] == ["vss", "config"]
    assert ["--repository-name", "sdv-twin/releases"] == rig.log()[3]["argv"][2:4]
    assert sorted(p.name for p in out.iterdir()) == ["config.json", "releases.json", "vss.json"]
    for name in ("vss.json", "config.json"):
        assert json.loads((out / name).read_text(encoding="utf-8")) == rig.docs[name]
    listed = json.loads((out / "releases.json").read_text(encoding="utf-8"))["imageIds"]
    assert {(i["imageTag"] if "imageTag" in i else None, i["imageDigest"]) for i in listed} == \
        {(i.get("imageTag"), i["imageDigest"]) for i in rig.docs["releases.json"]["imageIds"]}
    assert said.strip() == "twin_view: collect: the three replies are written under the state directory"
    for value in (ACCOUNT, PREFIX, THING, ROLE, PROFILE, str(rig.state)):
        assert value not in said
    assert not (rig.state / "state.json").exists()


def test_collect_then_render_shows_the_twin(rig: Rig, capsys: Any, tmp_path: Path) -> None:
    out, _said = rig.collect(capsys)
    page_file = tmp_path / "page" / "twin.html"
    page_file.parent.mkdir()
    rc, said = run(["render", "--in", out, "--out", page_file, "--state-dir", rig.state], capsys)
    assert rc == 0, said
    page = page_file.read_text(encoding="utf-8")
    assert table(page, "vss") == VSS_SHOWN and table(page, "config") == CONFIG_SHOWN and table(page, "releases") == RELEASES_SHOWN
    assert table(page, "absent") == ABSENT_SHOWN
    for value in (ACCOUNT, PREFIX, THING, ROLE, PROFILE) + PLANTED:
        assert value not in page, value


def fleet(rig: Rig) -> Dict[int, str]:
    """Cars B and C in the names file, the literals and the stand-in's account: each car's speed and scenario its own."""
    things = {2: j(PREFIX, "-car-b"), 3: j(PREFIX, "-car-c")}
    with (rig.state / "names.env").open("a", encoding="ascii") as f:
        f.write("".join("TWIN_FLEET_THING_%d=%s\n" % kv for kv in things.items()))
    lits = json.loads((rig.state / "literals.json").read_text(encoding="ascii"))
    lits["literals"]["fleet-thing"] = list(things.values())
    (rig.state / "literals.json").write_text(json.dumps(lits), encoding="ascii")
    a = rig.account()
    for k, thing in things.items():
        docs = json.loads(json.dumps(rig.docs))
        docs["vss.json"]["state"]["reported"]["Vehicle.Speed"] = float(k)
        docs["config.json"]["state"]["reported"]["scenario"] = "car-%d-loop" % k
        docs["config.json"]["state"]["reported"]["seen_by"] = thing
        a["things"][thing] = {"shadows": {"vss": docs["vss.json"], "config": docs["config.json"]}, "principals": {}}
    rig.put(a)
    return things


def moved(rig: Rig, wish: Any, reported: Dict[str, Any]) -> None:
    """The rig's twin with its `wish-shadow` step made, `wish` as that shadow (None: not there), `reported` added to config's."""
    (rig.state / "state.json").write_text(json.dumps({"v": 1, "steps": {"wish-shadow": {"status": "created"}}, "facts": {}}), encoding="ascii")
    with (rig.state / "names.env").open("a", encoding="ascii") as f:
        f.write("TWIN_WISH=1\n")
    account = rig.account()
    if wish is not None:
        account["things"][THING]["shadows"]["wish"] = wish
    account["things"][THING]["shadows"]["config"]["state"]["reported"].update(reported)
    rig.put(account)


def page_after(rig: Rig, capsys: Any, tmp_path: Path) -> Tuple[Dict[str, Any], str]:
    out, _said = rig.collect(capsys)
    page = tmp_path / "wish-page" / "twin.html"
    page.parent.mkdir()
    rc, said = run(["render", "--in", out, "--out", page, "--state-dir", rig.state], capsys)
    assert rc == 0, said
    return json.loads((out / "config.json").read_text(encoding="utf-8")), page.read_text(encoding="utf-8")


def settable_codes(count: int) -> Dict[str, int]:
    """The first `count` settable enum keys, each with a value its rule takes."""
    keys = [e.key for e in TV.CT.ENTRIES if e.settable and e.kind == "enum"][:count]
    return {k: next(v for v in range(256) if TV.CT.allowed_value(TV.CT.BY_KEY[k], v)) for k in keys}


def mark(key: str, stamp: int, value: Any) -> str:
    """The connector's own word for a decided wish."""
    out: str = COCKPIT.decided_mark(COCKPIT.wish_of(key, stamp, value))
    return out


def test_the_page_makes_the_connectors_mark_of_every_kind_of_value() -> None:
    for e in TV.CT.ENTRIES:
        for value in (0, 1, 21, 21.5, True, False, "x", None, [1], {"a": 1}):
            assert TV.decided_mark(e.key, 1790000000, value) == mark(e.key, 1790000000, value) != mark(e.key, 1790000001, value)
        assert TV.decided_mark(e.key, None, 1) is None


def test_with_the_orders_in_wish_the_page_shows_that_shadow_and_tells_open_from_decided(rig: Rig, capsys: Any, tmp_path: Path) -> None:
    """What `config` desired holds, which the device can write, is not shown as an order."""
    codes = settable_codes(3)
    a, b, c = codes
    image = "sha256:" + "7" * 64
    wish = {"state": {"desired": dict(codes, image_id=image)}, "version": 3, "metadata": {"desired": {k: {"timestamp": 50} for k in codes}}}
    decided = {a: mark(a, 50, codes[a]), b: mark(b, 49, codes[b]), c: mark(c, 50, codes[c] + 1)}          # b another second's, c another value's
    moved(rig, wish, {"orders": "wish", "cockpit_decided": decided, "cockpit_last": {a: "expired", b: "expired"}})
    got, page = page_after(rig, capsys, tmp_path)
    assert got["state"]["desired"] == dict(codes, image_id=image)
    assert {k: v for k, v in got.items() if k not in ("state", "orders")} == {k: v for k, v in rig.docs["config.json"].items() if k != "state"}
    assert got["orders"] == {"read": True, "changed_over": True, "wishes": {a: "decided: expired", b: "open", c: "open"}}
    shown = table(page, "config")
    assert [shown[k][0] for k in codes] == ["0x%02x, %s" % (codes[k], w) for k, w in zip(codes, ("decided: expired", "open", "open"))]
    assert shown["image_id"][0] == image
    assert "CONFIGURATION: DESIRED IN THE WISH SHADOW" in page and not [text for _f, text in TV.ORDERS_NOTES if text in page]


@pytest.mark.parametrize("wish,reported,said", [(None, {"orders": "wish"}, [0]), ({"state": {}}, {}, [1]), (None, {}, [0, 1])])
def test_the_page_says_that_wish_was_not_read_and_that_a_car_is_not_changed_over(rig: Rig, capsys: Any, tmp_path: Path, wish: Any,
                                                                                 reported: Dict[str, Any], said: List[int]) -> None:
    moved(rig, wish, reported)
    _got, page = page_after(rig, capsys, tmp_path)
    assert [i for i, (_field, text) in enumerate(TV.ORDERS_NOTES) if TV.esc(text) in page] == said


def test_the_words_of_a_wish_are_twinctls_reasons_and_no_other_word_is_shown() -> None:
    assert TV.WISH_WORDS == ("open", "decided") + tuple("decided: " + why for why in TV.twinctl().COCKPIT_REASONS)
    [(key, code)] = settable_codes(1).items()
    config = {"state": {"reported": {"cockpit_decided": {key: mark(key, 5, code)}, "cockpit_last": {key: "<b>"}}}}
    wish = {"state": {"desired": {key: code, "other": 1}}, "metadata": {"desired": {key: {"timestamp": 5}}}}
    assert TV.orders_of(config, wish, False)["wishes"] == {key: "decided"}
    doc = {"state": {"desired": {key: code}}, "orders": {"wishes": {key: "<b>"}}}
    assert [row[2] for row in TV.config_rows(doc)] == ["0x%02x" % code]


@pytest.mark.parametrize("car,name", [(2, "car B"), (3, "car C")])
def test_collect_of_a_fleet_car_reads_that_cars_shadows_and_the_page_says_so(rig: Rig, capsys: Any, tmp_path: Path, car: int,
                                                                           name: str) -> None:
    things = fleet(rig)
    out, page_file = rig.state / "view-in", tmp_path / "twin.html"
    rc, said = run(["collect", "--out", out, "--state-dir", rig.state, "--car", car], capsys)
    assert rc == 0, said
    assert rig.ops() == READS and not [e for e in rig.log() if e["w"]]
    shadows = [e["argv"] for e in rig.log() if e["argv"][1] == "get-thing-shadow"]
    assert [(a[3], a[5]) for a in shadows] == [(things[car], "vss"), (things[car], "config")]
    assert sorted(p.name for p in out.iterdir()) == ["car.json", "config.json", "releases.json", "vss.json"]
    assert json.loads((out / "car.json").read_text(encoding="ascii")) == {"car": car}
    assert said.strip() == "twin_view: collect: the three replies of %s (fleet car %d) are written under the state directory" % (name, car)
    rc, said = run(["render", "--in", out, "--out", page_file, "--state-dir", rig.state], capsys)
    assert rc == 0, said
    page = page_file.read_text(encoding="utf-8")
    assert "<h1>The twin's %s</h1>" % name in page
    assert table(page, "vss")["Vehicle.Speed"] == ["%d.0" % car] and table(page, "config")["scenario"] == ["-", "car-%d-loop" % car]
    for value in (ACCOUNT, PREFIX, THING, ROLE, PROFILE) + tuple(things.values()) + PLANTED:
        assert value not in page and value not in said, value


def test_a_later_collect_of_car_a_leaves_no_fleet_cars_label(rig: Rig, capsys: Any, tmp_path: Path) -> None:
    fleet(rig)
    out, page_file = rig.state / "view-in", tmp_path / "twin.html"
    rc, said = run(["collect", "--out", out, "--state-dir", rig.state, "--car", 3], capsys)
    assert rc == 0, said
    rig.collect(capsys, out)
    assert sorted(p.name for p in out.iterdir()) == ["config.json", "releases.json", "vss.json"]
    rc, said = run(["render", "--in", out, "--out", page_file, "--state-dir", rig.state], capsys)
    assert rc == 0, said
    page = page_file.read_text(encoding="utf-8")
    assert "<h1>The twin's car A</h1>" in page and table(page, "vss") == VSS_SHOWN


def test_collect_of_a_car_the_names_file_gives_no_thing_reads_nothing(rig: Rig, capsys: Any) -> None:
    out = rig.state / "view-in"
    rc, said = run(["collect", "--out", out, "--state-dir", rig.state, "--car", 3], capsys)
    assert rc == 2 and "gives no thing for that car (TWIN_FLEET_THING_3)" in said and "nothing was read" in said
    assert rig.ops() == [] and not out.exists()


@pytest.mark.parametrize("car", ["0", "1", "4", "C"])
def test_a_car_that_is_not_one_of_twinctls_is_refused_at_the_command_line(rig: Rig, capsys: Any, car: str) -> None:
    fleet(rig)
    with pytest.raises(SystemExit) as e:
        TV.main(["collect", "--out", str(rig.state / "view-in"), "--state-dir", str(rig.state), "--car", car])
    assert e.value.code == 2 and "not one of the forms" in capsys.readouterr().err
    assert rig.ops() == []


@pytest.mark.parametrize("arn", [
    "arn:aws:sts::%s:assumed-role/%s/session" % (ACCOUNT, j("example", "-other-role", "-yy")),
    "arn:aws:iam::%s:user/%s" % (ACCOUNT, j("example", "-user")),
    "arn:aws:sts::%s:assumed-role/%s/session" % ("111122223333", j("example", "-viewer-role", "-yy")),
])
def test_collect_checks_the_operator_role_before_any_read(rig: Rig, capsys: Any, arn: str) -> None:
    a = rig.account()
    a["identity"]["Arn"] = arn
    if "111122223333" in arn:
        a["identity"]["Account"] = "111122223333"
    rig.put(a)
    out, said = rig.collect(capsys, expect=2)
    assert rig.ops() == READS[:1]
    assert not out.exists() and "refused" in said
    assert not (rig.state / "replies" / "shadow-read-vss.json").exists()


def test_collect_sends_every_read_with_the_runner_disarmed(rig: Rig, capsys: Any, monkeypatch: Any) -> None:
    TW = TV.twinctl()
    seen: List[Tuple[str, bool, bool]] = []
    real = TW.Aws.run

    def spy(self: Any, call: Any, label: str = "") -> Any:
        seen.append((call.op, self.armed, call.write))
        return real(self, call, label)
    monkeypatch.setattr(TW.Aws, "run", spy)
    rig.collect(capsys)
    assert [op for op, _armed, _write in seen] == [op for _service, op in READS]
    assert [armed for _op, armed, _write in seen[1:]] == [False, False, False]
    assert not [w for _op, _armed, w in seen if w]


def test_collect_refuses_an_out_outside_the_state_directory(rig: Rig, capsys: Any, tmp_path: Path) -> None:
    tree = tmp_path / "checkout"
    (tree / ".git").mkdir(parents=True)
    for out in (tmp_path / "elsewhere", rig.state, tree / "replies", rig.state / ".." / "beside",
                rig.state.parent / (rig.state.name + "2") / "x"):
        _o, said = rig.collect(capsys, out, expect=2)
        assert "refused" in said and str(tmp_path) not in said
        assert not (out / "vss.json").exists()
    assert rig.ops() == []


def test_collect_refuses_a_state_directory_inside_a_work_tree(tmp_path: Path, capsys: Any, monkeypatch: Any) -> None:
    rig = Rig(tmp_path / "checkout" / "twin", monkeypatch)
    (tmp_path / "checkout" / ".git").mkdir()
    _o, said = rig.collect(capsys, expect=2)
    assert "work tree" in said and rig.ops() == []


def test_collect_refuses_an_out_that_a_link_takes_out_of_the_state(rig: Rig, capsys: Any, tmp_path: Path) -> None:
    away = tmp_path / "away"
    away.mkdir()
    try:
        os.symlink(str(away), str(rig.state / "link"), target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("this platform refuses the link")
    _o, said = rig.collect(capsys, rig.state / "link" / "view", expect=2)
    assert "refused" in said and str(tmp_path) not in said
    assert rig.ops() == [] and list(away.iterdir()) == []


def test_collect_under_other_names_than_the_state_was_made_under_is_refused(rig: Rig, capsys: Any) -> None:
    TW = TV.twinctl()
    TW.salt(rig.state)
    (rig.state / "state.json").write_text(json.dumps({"v": 1, "steps": {}, "facts": {}, "names": {k: "0" * 32 for k in TW.BOUND_NAMES}}),
                                          encoding="ascii")
    out, said = rig.collect(capsys, expect=2)
    assert "names-changed" in said and rig.ops() == [] and not out.exists()


def test_collect_with_twin_state_alone_uses_it(rig: Rig, capsys: Any, monkeypatch: Any) -> None:
    monkeypatch.setenv("TWIN_STATE", str(rig.state))
    rc, said = run(["collect", "--out", rig.state / "view-in"], capsys)
    assert rc == 0, said
    assert sorted(p.name for p in (rig.state / "view-in").iterdir()) == ["config.json", "releases.json", "vss.json"]
    assert rig.ops() == READS
    monkeypatch.delenv("TWIN_STATE")
    rc, said = run(["collect", "--out", rig.state / "view-2"], capsys)
    assert rc == 2 and "no state directory" in said and not (rig.state / "view-2").exists()


def test_collect_sends_no_call_that_writes(rig: Rig, capsys: Any, monkeypatch: Any) -> None:
    real = TV.collect_calls

    def as_writes(TW: Any, t: Any) -> Any:
        return [(name, call._replace(write=True)) for name, call in real(TW, t)]
    monkeypatch.setattr(TV, "collect_calls", as_writes)
    out, said = rig.collect(capsys, expect=2)
    assert "a call that changes the account was reached" in said
    assert rig.ops() == READS[:1] and not [e for e in rig.log() if e["w"]] and not out.exists()


def test_no_older_reply_stands_where_a_shadow_read_writes_its_own(rig: Rig, capsys: Any, monkeypatch: Any) -> None:
    rig.collect(capsys)
    TW = TV.twinctl()
    standing: List[bool] = []
    real = TW.Aws.read

    def spy(self: Any, call: Any, *rest: Any, **kw: Any) -> Any:
        if call.op == "get-thing-shadow":
            standing.append(Path(call.args[-1]).exists())
        return real(self, call, *rest, **kw)
    monkeypatch.setattr(TW.Aws, "read", spy)
    rig.collect(capsys, rig.state / "view-2")
    assert standing == [False, False]


def test_collect_replies_not_written_whole_are_said_so_and_no_temporary_file_stays(rig: Rig, capsys: Any) -> None:
    out = rig.state / "view-in"
    out.mkdir()
    (out / "vss.json").write_bytes(b"an earlier collect's reply\n")
    (out / "config.json").mkdir()
    _o, said = rig.collect(capsys, out, expect=2)
    assert "could not be written whole" in said and "two collects" in said and "nothing was written" not in said
    assert str(rig.state) not in said
    assert sorted(p.name for p in out.iterdir()) == ["car.json", "config.json", "vss.json"]      # car.json: render refuses them


def test_the_last_net_of_collect_names_the_type_only_and_does_not_say_nothing_was_written(rig: Rig, capsys: Any,
                                                                                        monkeypatch: Any) -> None:
    where = str(rig.state / j("secret", "-path-zz"))

    def boom(_out: Any, _data: Any) -> None:
        raise RuntimeError("stopped at %s" % where)
    monkeypatch.setattr(TV, "write_replies", boom)
    _o, said = rig.collect(capsys, expect=2)
    assert "(RuntimeError)" in said and "the reads may have gone out" in said and "nothing was written" not in said
    assert where not in said and "secret-path" not in said


def test_collect_refuses_an_out_inside_a_work_tree_that_sits_in_the_state(rig: Rig, capsys: Any) -> None:
    (rig.state / "nested" / ".git").mkdir(parents=True)
    out = rig.state / "nested" / "in"
    _o, said = rig.collect(capsys, out, expect=2)
    assert "work tree" in said and rig.ops() == [] and not out.exists()


def test_collect_refuses_when_the_literals_file_is_behind_the_names(rig: Rig, capsys: Any) -> None:
    names = rig.state / "names.env"
    names.write_text(names.read_text(encoding="ascii").replace("TWIN_THING=" + THING, "TWIN_THING=" + THING + "-moved"), encoding="ascii")
    out, said = rig.collect(capsys, expect=2)
    assert "literals-behind" in said and rig.ops() == [] and not out.exists()


def test_collect_names_the_type_when_the_out_cannot_be_made_and_no_path(rig: Rig, capsys: Any) -> None:
    afile = rig.state / "afile"
    afile.write_text("x", encoding="ascii")
    _o, said = rig.collect(capsys, afile, expect=2)
    assert "FileExistsError" in said and str(rig.state) not in said and "afile" not in said


def test_collect_refuses_when_a_shadow_is_not_there_and_writes_nothing(rig: Rig, capsys: Any) -> None:
    a = rig.account()
    del a["things"][THING]["shadows"]["config"]
    rig.put(a)
    out, said = rig.collect(capsys, expect=2)
    assert "refused" in said and not out.exists()
    assert rig.ops() == READS[:3]


def test_the_number_rule_takes_finite_numbers_only() -> None:
    good: Tuple[Any, ...] = (0.0, -0.0, 1, -3.5, 1e308)
    bad: Tuple[Any, ...] = (math.nan, math.inf, -math.inf, 10**400, True, False, "1", None, [1])
    assert [TV.number_ok(v) for v in good] == [True] * len(good)
    assert [TV.number_ok(v) for v in bad] == [False] * len(bad)


@pytest.mark.parametrize("key, value", [
    ("pi5_result", "done"), ("pi5_result", "APPLIED"), ("pi5_result", 1), ("pi5_result", None), ("pi5_result", ["applied"]),
    ("pi5_image_id", "sha256:" + "9" * 63), ("pi5_image_id", "sha256:" + "A" * 64), ("pi5_image_id", "rel-0001"),
    ("pi5_image_id", None), ("pi5_image_id", 7),
])
def test_a_pi5_outcome_outside_its_rule_is_not_shown_and_the_other_key_still_is(key: str, value: Any) -> None:
    good = {"pi5_image_id": REPORTED_ID, "pi5_result": "unreachable"}
    rows = TV.config_rows({"state": {"reported": dict(good, **{key: value})}})
    other = [k for k in good if k != key][0]
    assert [(r[1], r[2], r[3]) for r in rows] == [(other, "-", good[other])]


def test_every_pi5_result_is_shown_by_its_word_and_a_desired_pi5_key_never() -> None:
    assert TV.STATUS.PI5_RESULTS == ("applied", "rolled-back", "refused", "unreachable")
    for word in TV.STATUS.PI5_RESULTS:
        rows = TV.config_rows({"state": {"reported": {"pi5_result": word}}})
        assert rows == [("Pi 5 update", "pi5_result", "-", word)]
    doc = {"state": {"desired": {"pi5_result": "applied", "pi5_image_id": REPORTED_ID}}}
    assert TV.config_rows(doc) == []
    assert TV.config_rows({"state": {"reported": {"pi5_image_id": REPORTED_ID}}}) == [
        ("Pi 5 update for image", "pi5_image_id", "-", REPORTED_ID)]


def test_the_page_says_that_a_consent_is_missing_and_shows_only_the_connectors_words() -> None:
    consent = _load("consent_for_view", REPO / "sdv" / "connector" / "consent.py")
    assert TV.CONSENT_STATES == consent.STATES and tuple(TV.CONSENT_LABELS) == consent.SENT
    for word in consent.STATES:
        doc = {"state": {"reported": {"consent": {"drive": word, "cockpit": "<b>", "x": "given"}}}}
        assert TV.consent_rows(doc) == [("Consent: drive data", "consent.drive", "-", word)]
        assert (word in TV.consent_note(doc)) is (word != "given")
    assert "not a fault" in TV.consent_note({"state": {"reported": {"consent": {"drive": "never asked"}}}})
    left = TV.consent_note({"state": {"reported": {"consent": {"drive": "withdrawn", "uncleared": "<i>drive"}}}})
    assert "could not clear" in left and "erase-car" in left and "<i>" not in left
    assert "could not clear" not in TV.consent_note({"state": {"reported": {"consent": {"drive": "withdrawn", "uncleared": None}}}})
    other: List[Any] = [{}, {"state": {"reported": {"consent": "given"}}}, {"state": {"reported": {"consent": {"drive": 7}}}}]
    for doc in other:
        assert TV.consent_rows(doc) == [] and TV.consent_note(doc) == ""


# ---------------------------------------------------------------------------------------------- the age of the shadows' values

DAY = 1767225600                                    # 2026-01-01 00:00 UTC, in seconds


def _texts(vss_at: Dict[str, int], config_at: Dict[str, int], read: Any) -> Dict[str, bytes]:
    def reply(values: Dict[str, Any], at: Dict[str, int]) -> bytes:
        doc: Dict[str, Any] = {"state": {"reported": values}, "metadata": {"reported": {k: {"timestamp": t} for k, t in at.items()}}}
        return json.dumps(doc if read is None else dict(doc, timestamp=read)).encode("ascii")
    return {"vss.json": reply({"Vehicle.Speed": 47.25, "Vehicle.Powertrain.Transmission.CurrentGear": 3}, vss_at),
            "config.json": reply({"scenario": "urban-loop-2", "cockpit_link": "up"}, config_at), "releases.json": b'{"imageIds": []}'}


def _notes(texts: Dict[str, bytes]) -> Dict[str, List[str]]:
    page = TV.page_of(texts, TV.REDACT.Literals({}))
    return {sid: re.findall(r'<p class="note">([^<]*)</p>', page.split('<section id="%s">' % sid)[1].split("</section>")[0])
            for sid in ("vss", "app", "config")}


def test_the_page_says_how_old_the_reported_values_were_when_they_were_read() -> None:
    gear = "Vehicle.Powertrain.Transmission.CurrentGear"
    got = _notes(_texts({"Vehicle.Speed": DAY, gear: DAY}, {"scenario": DAY, "cockpit_link": DAY + 9 * 86400}, DAY + 9 * 86400 + 30))
    assert len(got["vss"]) == 1 and got["app"] == []                             # no value of the app is shown: nothing to date
    assert got["vss"][0].startswith("The newest of these reported values is of 2026-01-01 00:00 UTC, by the service&#x27;s clock. "
                                    "It was about 9 days old when it was read. A car sends them only when something changes")
    assert "2026-01-10 00:00 UTC" in got["config"][0] and "It was less than two minutes old when it was read" in got["config"][0]
    assert "The oldest of these reported values is of 2026-01-01 00:00 UTC" in got["config"][0]


def test_a_value_of_no_known_time_is_never_given_an_age() -> None:
    unknown = "When the car reported these values is not known."
    for at in ({}, {"Vehicle.Speed": 7}, {"Vehicle.Speed": DAY + 86400}):         # none, no time, later than the read
        assert _notes(_texts(at, {}, DAY))["vss"][0].startswith(unknown)
    some = _notes(_texts({"Vehicle.Speed": DAY}, {}, DAY + 7200))["vss"][0]
    assert "It was about 2 hours old" in some and "For at least one of them the time is not known." in some
    none = _notes(_texts({"Vehicle.Speed": DAY}, {}, None))["vss"][0]
    assert "by the service&#x27;s clock. How old it was when it was read is not known. For" in none
