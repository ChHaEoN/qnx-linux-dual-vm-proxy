"""twinctl export-car and erase-car (sdv/cloud/car_data.py): everything held about one car, given out or erased.

NO AWS CALL IS MADE HERE, AND NO CREDENTIAL IS READ: this file drives tests/test_sdv_cloud.py's rig and its stand-in for the CLI
(tests/twin_stub_aws.py). Every row is made up here.

Does not demonstrate: anything of the account (what the storage answers, the operator role's grant), or that nothing else holds a car's data.
"""
import base64
import csv
import hashlib
import io
import json
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, Optional

import pytest

import test_sdv_cloud as tc

TW = tc.TW
CD = TW.CAR_DATA
Rig = tc.Rig
MINE, OTHER = tc.THING, tc.j(tc.PREFIX, "-car-b")
WISH = {"state": {"desired": {"0x1140050e": 1}}}
UNTIL = "2026-01-02T00:00:00Z"          # after the stub's stamp of an object that is planted
PURE, MIXED, THEIRS = ("telemetry/dt=2025-12-31/%s" % n for n in ("pure", "mixed", "theirs"))
ERRORS, RESULT = "errors/iot/dt=2025-12-31/e", "athena-results/q.csv"
BROKEN = b"{not a row\n"
KEY_2 = "TWIN_FLEET_THING_2"


def row(thing: str, batch: int, speed: Any = 12.5) -> bytes:
    doc = {"v": 1, "batch": batch, "paths": ["Vehicle.Speed", "Vehicle.X"],
           "rows": [[1000 * batch, speed, None], [1000 * batch + 100, 13, 1]], "thing": thing, "rx_ms": 5000 + batch}
    return (json.dumps(doc) + "\n").encode("ascii")


def error(thing: str) -> bytes:
    return (json.dumps({"attemptsMade": 1, "errorCode": "X", "rawData": base64.b64encode(row(thing, 9)).decode("ascii")}) + "\n").encode("ascii")


BODIES = {PURE: row(MINE, 1) + row(MINE, 2), MIXED: row(OTHER, 1) + row(MINE, 3) + BROKEN + row(OTHER, 2).rstrip(b"\n"), THEIRS: row(OTHER, 3),
          ERRORS: error(OTHER) + error(MINE), RESULT: b"\"13\"\n"}


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> Rig:
    rig: Rig = Rig(tmp_path_factory.mktemp("built") / "twin").build()
    return rig


@pytest.fixture
def held(tmp_path: Path, built: Rig) -> Rig:
    """The twin with rows of two cars in its bucket, both cars' shadows, and raw replies on this PC."""
    rig: Rig = built.copy(tmp_path / "twin")
    rig.extra["TWIN_FLEET_THING_2"] = OTHER
    rig.run("literals", expect=0)

    def plant(a: Dict[str, Any]) -> None:
        b, = a["buckets"].values()
        b["objects"] = sorted(BODIES)
        b["bodies"] = {k: base64.b64encode(v).decode("ascii") for k, v in BODIES.items()}
        a["things"].setdefault(OTHER, {"principals": {}})["shadows"] = {"vss": {"state": {"reported": {"s": 1}}}, "config": {"state": {}}}
        a["things"][MINE]["shadows"] = {"vss": {"state": {"reported": {"s": 2}}}, "config": {"state": {"desired": {"rate_hz": 1}}}, "wish": WISH}
    rig.edit(plant)
    state = json.loads((rig.state / "state.json").read_text(encoding="utf-8"))
    state["steps"]["fleet-thing-2"] = {"status": "created"}
    state["names"][KEY_2] = TW.fingerprint(TW.salt(rig.state), KEY_2, OTHER)          # as bind_late() records it with the step
    (rig.state / "state.json").write_text(json.dumps(state), encoding="utf-8")
    return rig


def bodies(rig: Rig) -> Dict[str, bytes]:
    b, = rig.account()["buckets"].values()
    return {k: base64.b64decode(b["bodies"][k]) for k in b["objects"]}


def go(rig: Rig, step: str, *more: str, expect: int = 0) -> Any:
    """The plan, then the run it names."""
    shown = rig.run(step, "--until", UNTIL, *more, expect=3)
    found = tc.HASH.search(shown.out)
    assert found and not tc.clean(shown.text) and "--approve %s:%s" % (step, found.group(1)) in shown.out
    ran = rig.run(step, "--until", UNTIL, *more, "--approve", "%s:%s" % (step, found.group(1)), expect=expect)
    assert not tc.clean(ran.text) and MINE not in ran.text and OTHER not in ran.text
    return ran


def digest_of(ran: Any) -> str:
    found = tc.HASH.search(ran.out)
    assert found, ran.text
    return str(found.group(1))


def test_whose_a_line_is() -> None:
    assert CD.whose(row(MINE, 1), MINE, False) is True and CD.whose(row(OTHER, 1), MINE, False) is False
    assert CD.whose(error(MINE), MINE, True) is True and CD.whose(error(OTHER), MINE, True) is False
    assert CD.whose(BROKEN, MINE, False) is None and CD.whose(b'{"thing": "%s", cut' % MINE.encode(), MINE, False) is True
    assert CD.whose(row(MINE + "x", 1), MINE, False) is False and CD.whose(b'cut "%sx"' % MINE.encode(), MINE, False) is None
    for odd in (b"[]", b"7", b"null", b'{"thing": 7}', b'{"rawData": 7}', b"\xff\xfe"):
        assert CD.whose(odd, MINE, False) is None and CD.whose(odd, MINE, True) is None


# The ids are given: pytest would write each body into the test's id, and the bodies hold the rig's thing names. A list
# of the collected tests kept in the work tree (hosted CI's sdv-out/collected.txt, a report) would then hold a literal of
# every rig, and `twinctl literals` refuses a value the tree holds: each test that builds a twin would end in an error.
_SPLIT_CASES = list(BODIES.values()) + [b"", b"\n\n", b"\r\n" + row(MINE, 1), row(MINE, 1).rstrip(b"\n")]


@pytest.mark.parametrize("data", _SPLIT_CASES, ids=["body-%d" % i for i in range(len(_SPLIT_CASES))])
def test_no_byte_is_lost_between_the_cars_lines_and_the_rest(data: bytes) -> None:
    got = CD.sort_lines(data, MINE, False)
    assert len(got.rest) + sum(map(len, got.mine)) == len(data)
    assert CD.sort_lines(got.rest, MINE, False).mine == []


def test_the_export_holds_the_cars_own_data_and_changes_nothing(held: Rig) -> None:
    before, since = held.account(), len(held.log())
    ran = go(held, "export-car")
    assert held.writes(since) == [] and held.account() == before
    out, = (held.state / "exports" / "car-1").iterdir()
    files = {f.name: f.read_bytes() for f in out.iterdir()}
    assert set(files) == {"telemetry.jsonl", "telemetry.csv", "errors.jsonl", "shadow-vss.json", "shadow-config.json", "shadow-wish.json",
                          "fields.json", "manifest.json"}
    assert json.loads(files["shadow-wish.json"]) == WISH and set(json.loads(files["fields.json"])) >= {f for f in files if "shadow" in f}
    assert files["telemetry.jsonl"] == row(MINE, 3) + row(MINE, 1) + row(MINE, 2) and files["errors.jsonl"] == error(MINE)
    table = list(csv.DictReader(io.StringIO(files["telemetry.csv"].decode("utf-8"))))
    assert len(table) == 6 and table[0] == {"t_ms": "1000", "rx_ms": "5001", "batch": "1", "Vehicle.Speed": "12.5", "Vehicle.X": ""}
    assert json.loads(files["shadow-vss.json"]) == {"state": {"reported": {"s": 2}}}
    manifest = json.loads(files.pop("manifest.json"))
    assert manifest["files"] == {n: {"bytes": len(d), "sha256": hashlib.sha256(d).hexdigest()} for n, d in files.items()}
    assert manifest["lines_not_readable"] == 1 and "1 stored line(s) could not be read" in ran.out
    assert not any(OTHER.encode() in d for d in files.values()) and not (held.state / "car-work").exists()


def test_the_erasure_takes_this_cars_rows_and_no_byte_of_another(held: Rig) -> None:
    held.extra["TWIN_ERASE"] = "1"
    since = len(held.log())
    ran = go(held, "erase-car")
    assert bodies(held) == {THEIRS: BODIES[THEIRS], MIXED: row(OTHER, 1) + BROKEN + row(OTHER, 2).rstrip(b"\n"), ERRORS: error(OTHER)}
    things = held.account()["things"]
    assert things[MINE]["shadows"] == {} and set(things[OTHER]["shadows"]) == {"vss", "config"}
    ops = [c[:2] for c in held.writes(since)]
    assert ops == [["s3api", "put-object"]] * 2 + [["s3api", "delete-objects"]] + [["iot-data", "delete-thing-shadow"]] * 3
    assert "done and read back" in ran.out and "left: " in ran.out
    replies = [f.read_bytes() for f in (held.state / "replies").iterdir() if "shadow" in f.name and "read-vss" in f.name]
    assert not replies and not (held.state / "car-work").exists()
    record, = json.loads((held.state / "state.json").read_text(encoding="utf-8"))["car_erasures"]
    assert record["status"] == "erased" and record["deleted"] == 2 and record["written_back"] == 2
    # again: nothing of the car is there, and the other car's objects are not touched
    held.run("erase-car", "--until", UNTIL, expect=3)
    assert "0 stored line(s) of this car" in held.run("erase-car", expect=3).out


def test_a_fleet_car_is_erased_and_the_twins_own_stays(held: Rig) -> None:
    held.extra["TWIN_ERASE"] = "1"
    go(held, "erase-car", "--car", "2")
    assert bodies(held) == {PURE: BODIES[PURE], MIXED: row(MINE, 3) + BROKEN, ERRORS: error(MINE)}
    things = held.account()["things"]
    assert things[OTHER]["shadows"] == {} and set(things[MINE]["shadows"]) == {"vss", "config", "wish"}


@pytest.mark.parametrize("wish", [True, False])
def test_the_plan_holds_each_cars_own_calls_with_and_without_the_orders_shadow(held: Rig, wish: bool) -> None:
    held.extra.update({"TWIN_WISH": "1"} if wish else {})
    held.run("plan")
    other = json.loads((held.render / "plan.json").read_text(encoding="utf-8"))["other"]
    for thing in (MINE, OTHER):
        for kind, op in (("creates", "delete-thing-shadow"), ("reads", "get-thing-shadow")):
            assert any(c[1] == op and thing in c and "wish" in c for c in other[kind]), (thing, op)


def test_a_mixed_object_without_the_grant_ends_the_plan(held: Rig) -> None:
    before, since = held.account(), len(held.log())
    ran = held.run("erase-car", "--until", UNTIL, expect=1)
    assert "erase-needs-grant" in ran.err and "2 object(s)" in ran.err and not tc.HASH.search(ran.out)
    assert held.writes(since) == [] and held.account() == before


def test_what_came_later_is_in_neither_the_plan_nor_the_run(held: Rig) -> None:
    held.extra["TWIN_ERASE"] = "1"
    digest = digest_of(held.run("erase-car", "--until", UNTIL, expect=3))

    def later(a: Dict[str, Any]) -> None:
        b, = a["buckets"].values()
        b["objects"] = sorted(b["objects"] + ["telemetry/dt=2026-01-03/new"])
        b["bodies"]["telemetry/dt=2026-01-03/new"] = base64.b64encode(row(MINE, 7)).decode("ascii")
        b["modified"] = {"telemetry/dt=2026-01-03/new": "2026-01-03T00:00:00+00:00"}
    held.edit(later)
    held.run("erase-car", "--until", UNTIL, "--approve", "erase-car:" + digest, expect=0)
    assert bodies(held)["telemetry/dt=2026-01-03/new"] == row(MINE, 7)


def test_an_approval_is_for_what_was_shown_once_and_for_that_car(held: Rig) -> None:
    held.extra["TWIN_ERASE"] = "1"
    since = len(held.log())
    digest = digest_of(held.run("erase-car", "--until", UNTIL, expect=3))
    assert "approval-for-another-step" in held.run("erase-car", "--until", UNTIL, "--approve", "export-car:" + digest, expect=1).err
    assert "approval-for-another-render" in held.run("erase-car", "--until", UNTIL, "--car", "2", "--approve", "erase-car:" + digest, expect=1).err
    assert "approval-for-another-render" in held.run("erase-car", "--until", "2026-01-02T00:00:01Z", "--approve", "erase-car:" + digest, expect=1).err

    def other_row(a: Dict[str, Any]) -> None:
        b, = a["buckets"].values()
        b["bodies"][PURE] = base64.b64encode(row(MINE, 1) + row(OTHER, 8)).decode("ascii")
    held.edit(other_row)
    assert "approval-for-another-render" in held.run("erase-car", "--until", UNTIL, "--approve", "erase-car:" + digest, expect=1).err
    assert held.writes(since) == []


@pytest.mark.parametrize("op, code", [("put-object", "AccessDenied"), ("delete-objects", "SlowDown"),
                                      ("delete-thing-shadow", "InternalFailureException")])
def test_a_refused_call_ends_it_and_is_on_record(held: Rig, op: str, code: str) -> None:
    held.extra["TWIN_ERASE"] = "1"
    service = "iot-data" if "shadow" in op else "s3api"
    held.edit(lambda a: a["faults"].append({"service": service, "op": op, "code": code}))
    ran = go(held, "erase-car", expect=1)
    assert "erase-failed" in ran.err and code in ran.err and "done and read back" not in ran.out
    if op == "put-object":                          # the grant is not attached: nothing was changed yet, and the refusal says what to look at
        assert bodies(held) == BODIES and "operator-erase-policy" in ran.err
    assert json.loads((held.state / "state.json").read_text(encoding="utf-8"))["car_erasures"][-1]["status"] == "failed"
    assert not (held.state / "car-work").exists()


def test_the_refusals_before_any_call(held: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    since = len(held.log())
    for args, name in ((["--car", "3"], "car-unknown"), (["--until", "2026-01-02"], "car-until-form"),
                       (["--until", "2999-01-01T00:00:00Z"], "car-until-form")):
        for step in ("export-car", "erase-car"):
            assert "refused: %s" % name in held.run(step, *args, expect=1).err
    assert "refused: car-rehearsal" in held.run("--rehearsal", "erase-car", expect=1).err
    assert len(held.log()) == since
    held.edit(lambda a: a.update(identity={"UserId": "AIDAEXAMPLE", "Arn": "arn:aws:iam::%s:user/someone" % tc.ACCOUNT}))
    assert "identity-not-the-operator-role" in held.run("export-car", expect=1).err


def test_the_bound_is_a_refusal() -> None:
    class T:
        class n:
            rehearsal, thing, fleet = False, "t", {}          # type: ignore[var-annotated]
        state_dir = Path("x")

        class state:
            @staticmethod
            def status(_s: str) -> str:
                return "created"

    class Refused(Exception):
        pass

    class Tw:
        OURS = ("created",)

        @staticmethod
        def now() -> str:
            return "2026-01-02T00:00:00Z"

        @staticmethod
        def refuse(name: str, _detail: str) -> None:
            raise Refused(name)
    car = CD.Car(Tw, T, None, None)
    one = [CD.Item("telemetry/%d" % i, "", 1) for i in range(CD.MAX_OBJECTS)]
    assert len(car.rows(one + [CD.Item("athena-results/x", "", CD.MAX_BYTES + 1)])) == CD.MAX_OBJECTS
    for items in (one + [CD.Item("errors/x", "", 1)], [CD.Item("telemetry/x", "", CD.MAX_BYTES + 1)]):
        with pytest.raises(Refused, match="car-too-much"):
            car.rows(items)


def _state(rig: Rig) -> Dict[str, Any]:
    out: Dict[str, Any] = json.loads((rig.state / "state.json").read_text(encoding="utf-8"))
    return out


def _put(rig: Rig, state: Dict[str, Any]) -> None:
    (rig.state / "state.json").write_text(json.dumps(state), encoding="utf-8")


def test_the_erasure_takes_the_orders_values_out_of_the_state(held: Rig) -> None:
    held.extra["TWIN_ERASE"] = "1"
    state = _state(held)
    state["cockpit_desired"] = [{"key": "k", "value": 217, "car": None, "status": "written", "at": "x"},
                                {"key": "k", "value": 218, "car": 2, "status": "written", "at": "x"}]
    _put(held, state)
    assert "the value taken out of 1 recorded order(s)" in held.run("erase-car", "--until", UNTIL, expect=3).out
    go(held, "erase-car")
    assert _state(held)["cockpit_desired"] == [{"key": "k", "car": None, "status": "written", "at": "x"}, state["cockpit_desired"][1]]
    assert not [f.name for f in held.state.iterdir() if f.is_file() and b'"value": 217' in f.read_bytes()]          # the copy beside it too


def test_what_a_person_collected_is_listed_and_not_deleted(held: Rig) -> None:
    held.extra["TWIN_ERASE"] = "1"
    for name, mark in (("view-a", None), ("deep/view-b", '{"car": 2}'), ("view-cut", "{}")):
        d = held.state / name
        d.mkdir(parents=True)
        (d / "vss.json").write_text("{}")
        if mark:
            (d / "car.json").write_text(mark)
    (held.state / "page.html").write_text("x")
    (held.state / "view-a" / "series.json").write_text("{}")
    before = {p for p in held.state.rglob("*") if "view" in str(p) or p.suffix == ".html"}
    mine, theirs = go(held, "erase-car").out, go(held, "erase-car", "--car", "2").out
    assert "4 collected cop(ies)" in mine and all(w in mine for w in ("view-a/", "view-cut/", "page.html", "series.json")) and "view-b" not in mine
    assert "view-b/" in theirs and "view-a/," not in theirs
    assert before == {p for p in held.state.rglob("*") if "view" in str(p) or p.suffix == ".html"}


@pytest.mark.parametrize("how", ["torn down", "out of the names file", "its number given to another car"])
def test_a_car_that_is_gone_is_exported_and_erased_by_its_name(held: Rig, how: str) -> None:
    held.extra["TWIN_ERASE"] = "1"
    state = _state(held)
    state["steps"]["fleet-thing-2"]["status"] = "deleted"
    if how == "its number given to another car":
        state["former_things"] = {KEY_2: [state["names"][KEY_2]]}
        held.extra[KEY_2] = tc.j(tc.PREFIX, "-car-new")
        state["names"][KEY_2] = TW.fingerprint(TW.salt(held.state), KEY_2, held.extra[KEY_2])
        state["steps"]["fleet-thing-2"]["status"] = "created"
    elif how == "out of the names file":
        held.extra.pop(KEY_2)
    _put(held, state)
    held.edit(lambda a: a["things"].pop(OTHER))
    held.run("literals", expect=0)
    since = len(held.log())
    if how != "its number given to another car":
        ran = held.run("erase-car", "--car", "2", expect=1)
        assert "--thing NAME" in ran.err and len(held.log()) == since
    for wrong in (OTHER + "x", MINE, ""):
        assert "refused: car-name-not-on-record" in held.run("erase-car", "--car", "2", "--thing", wrong, expect=1).err
    assert "refused: car-name-not-on-record" in held.run("erase-car", "--thing", OTHER, expect=1).err          # it is not the twin's own
    assert len(held.log()) == since
    go(held, "export-car", "--car", "2", "--thing", OTHER)
    out, = (held.state / "exports" / "car-2").iterdir()
    assert (out / "telemetry.jsonl").read_bytes().count(OTHER.encode()) == 3 and not (out / "shadow-vss.json").exists()
    go(held, "erase-car", "--car", "2", "--thing", OTHER)
    assert bodies(held) == {PURE: BODIES[PURE], MIXED: row(MINE, 3) + BROKEN, ERRORS: error(MINE)}


def test_a_cars_earlier_name_stays_on_record_when_its_number_is_given_again(held: Rig) -> None:
    state = _state(held)
    was = state["names"][KEY_2]
    state["steps"]["fleet-thing-2"]["status"] = "deleted"
    _put(held, state)
    held.extra[KEY_2] = tc.j(tc.PREFIX, "-car-new")
    held.run("literals", expect=0)
    held.go("apply", "fleet-thing-2")
    now = _state(held)
    assert now["former_things"] == {KEY_2: [was]} and now["names"][KEY_2] != was


def _documents(rig: Rig, given: Optional[str]) -> Dict[str, Any]:
    rig.extra.pop("TWIN_ERASE", None)
    if given is not None:
        rig.extra["TWIN_ERASE"] = given
    for old in rig.render.rglob("operator-*-policy.json"):
        old.unlink()
    ran = rig.run("plan")
    assert "0 gap(s) in the operator role's policy" in ran.out, ran.text
    return {p.name: json.loads(p.read_text(encoding="utf-8")) for p in rig.render.rglob("operator-*-policy.json")}


def test_the_grant_is_a_managed_policy_of_its_own_and_the_roles_inline_policy_never_moves(held: Rig) -> None:
    plain = _documents(held, None)
    assert "operator-erase-policy.json" not in plain and _documents(held, "0") == plain
    given = _documents(held, "1")
    grant = given.pop("operator-erase-policy.json")
    assert given == plain and "/telemetry/*" not in json.dumps(plain) and "/errors/*" not in json.dumps(plain)
    arn = "arn:aws:s3:::%s" % next(iter(held.account()["buckets"]))
    assert grant == {"Version": "2012-10-17", "Statement": [
        {"Sid": "EraseCar", "Effect": "Allow", "Action": "s3:PutObject", "Resource": [arn + "/telemetry/*", arn + "/errors/*"]}]}
    said = held.run("apply", "operator-role")
    assert "operator-erase-policy.json is a managed policy" in said.out and "NOT read back" in said.out


def test_no_collected_id_of_the_twin_tests_holds_a_value_the_rig_writes_as_a_literal() -> None:
    """A list of the collected tests is text that hosts keep inside the work tree. One id holding the rig's prefix, a
    name, the address or a certificate id there makes `twinctl literals` refuse in every test that builds a twin."""
    here = Path(__file__).resolve().parent
    files = sorted(p.name for p in here.glob("test_*.py")
                   if p.name == "test_sdv_cloud.py" or "import test_sdv_cloud as" in p.read_text(encoding="utf-8"))
    assert "test_sdv_cloud_car_data.py" in files and len(files) >= 9
    ran = subprocess.run([sys.executable, "-B", "-m", "pytest", "--collect-only", "-q", "-o", "addopts=", "-p", "no:cacheprovider", *files],
                         cwd=str(here), capture_output=True, check=False)
    assert ran.returncode == 0, ran.stdout[-2000:] + ran.stderr[-2000:]
    listed = ran.stdout.decode("utf-8", "replace")
    assert listed.count("test_no_byte_is_lost_between_the_cars_lines_and_the_rest[") == len(_SPLIT_CASES)
    for value in (tc.PREFIX, tc.SUFFIX, tc.ACCOUNT, tc.ROLE, tc.PROFILE, tc.ADDRESS, tc.CERT_1):
        assert len(value) >= TW.MIN_LITERAL and value not in listed
