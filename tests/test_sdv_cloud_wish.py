"""The orders' shadow (sdv/cloud/twinctl.py, TWIN_WISH): the policy that lets a device read `wish`, the shadow, and the commands
that write it. Driven through tests/test_sdv_cloud.py's rig and its stand-in for the CLI: no AWS call, no credential.

  the key        without it, or with 0, every render, hash and output is as before; bound once a wish step is recorded
  the grants     both policies of a car together, judged as IoT's documentation describes: a device with its certificate can
                 publish to no topic that writes `wish`, and holds what the connector's topics need, in either form
  the steps      made in order beside a live twin, whose device policy and breaker are not touched; torn down car by car
  the orders     cockpit-desired and select go to `config` before the step, to `wish` after it, back to `config` once it is torn
                 down, and nowhere while it is half made; what stood in `config` is not copied
  the reads      the operator role's policy lets every new call through; exit-checks' row; the page's desired column

Does not demonstrate: IoT's evaluation of the policies, the named shadow service, or any time either takes.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Set, Tuple

import pytest

import test_sdv_cloud as tc
import test_sdv_cloud_fleet as fl
import test_sdv_cloud_select as sl

TW = tc.TW
Rig = tc.Rig
KEY = "0x1140050e"
WISH_POLICY = tc.PREFIX + "-device-wish"


def wish(rig: Rig) -> Rig:
    rig.extra["TWIN_WISH"] = "1"
    fl.with_fleet(rig, ())                      # its stand-in has the function's configuration update, which the policy step asks for
    return rig


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> Rig:
    rig = Rig(tmp_path_factory.mktemp("wish-built") / "twin").build()
    sl.plant(rig)
    return rig


@pytest.fixture
def twin(tmp_path: Path, built: Rig) -> Rig:
    return wish(built.copy(tmp_path / "twin"))


@pytest.fixture(scope="module")
def moved(tmp_path_factory: pytest.TempPathFactory, built: Rig) -> Rig:
    """The twin with its orders in `wish`."""
    rig = wish(built.copy(tmp_path_factory.mktemp("wish-moved") / "twin"))
    rig.go("apply", "wish-policy")
    rig.go("apply", "wish-shadow")
    return rig


@pytest.fixture
def after(tmp_path: Path, moved: Rig) -> Rig:
    return wish(moved.copy(tmp_path / "after"))


def shadows(rig: Rig, thing: str = tc.THING) -> Dict[str, Any]:
    return dict(rig.account()["things"][thing]["shadows"])


def grants(*documents: Any) -> Set[Tuple[str, str]]:
    """What the policies on one certificate allow together: (action, topic). Exact resources, so no matching rule is assumed; the one that
    is not, the device policy's receive on every topic of `config`, is taken as the topics the connector reads there."""
    out = set()
    for doc in documents:
        for st in doc["Statement"]:
            assert st["Effect"] == "Allow" and isinstance(st["Action"], str)
            for res in st["Resource"] if isinstance(st["Resource"], list) else [st["Resource"]]:
                topic = res.split(":", 5)[5]
                config = topic.endswith("/shadow/name/config/*") and st["Action"] == "iot:Receive"
                for one in [topic[:-1] + end for end in ("get/accepted", "get/rejected", "update/delta", "update/rejected")] if config else [topic]:
                    assert "*" not in one and "?" not in one and "${" not in one
                    out.add((st["Action"], one))
    return out


# ================================================================================================= the key

def test_without_the_key_or_with_zero_every_render_and_output_is_as_before(built: Rig, tmp_path: Path) -> None:
    plain = tc.renders_of(built, tmp_path / "plain", env={})
    assert tc.renders_of(built, tmp_path / "zero", env={"TWIN_WISH": "0"}) == plain
    assert not [s for s in plain if "wish" in str(s)]
    before = built.copy(tmp_path / "before")
    out = before.run("status", expect=0).out
    assert "wish" not in out and "wish" not in before.run("teardown", expect=0).out


def test_the_key_is_bound_once_a_step_is_recorded_and_the_stop_is_not_held_to_it(after: Rig) -> None:
    assert TW.NAME_KEYS["TWIN_WISH"] == (False, r"[01]") and TW.WISH_BOUND == {"TWIN_WISH": TW.WISH_STEPS}
    assert TW.WISH_STEPS == ("wish-policy", "wish-shadow", "wish-policy-2", "wish-shadow-2", "wish-policy-3", "wish-shadow-3")
    del after.extra["TWIN_WISH"]
    ran = after.run("status", expect=1)
    assert "refused: names-changed" in ran.err and "TWIN_WISH" in ran.err
    assert "names-changed" not in after.run("trip").text


# ================================================================================================= the grants

def test_a_devices_certificate_can_write_no_topic_of_the_orders_shadow(after: Rig) -> None:
    account = after.account()["policies"]
    first, second = (json.loads(d) if isinstance(d, str) else d for d in (account[tc.j(tc.PREFIX, "-device")]["document"],
                                                                         account[WISH_POLICY]["document"]))
    both = grants(first, second)
    base = "topic/$aws/things/%s/shadow/name/wish/" % tc.THING
    assert {t for a, t in both if a == "iot:Publish" and "/wish/" in t} == {base + "get"}
    assert {a for a, _t in grants(second)} == {"iot:Publish", "iot:Subscribe", "iot:Receive"}
    # what the connector uses in either form is granted, and `wish` adds nothing but the reading
    for form in (False, True):
        t = TW.TOPICS.Topics(tc.THING, tc.PREFIX + "_telemetry", wish=form)
        need = {("iot:Publish", "topic/" + x) for x in t.publish} | {("iot:Subscribe", "topicfilter/" + x) for x in t.subscribe}
        need |= {("iot:Receive", "topic/" + x) for x in t.subscribe}
        assert need <= both
        assert (need <= grants(first)) is not form
    assert len(grants(second)) == 7


@pytest.mark.parametrize("change", ["update", "delete", "connect", "other-thing"])
def test_a_wish_policy_that_grants_more_is_refused(twin: Rig, monkeypatch: pytest.MonkeyPatch, change: str) -> None:
    fl.no_twin_variables(monkeypatch)
    monkeypatch.setenv("TWIN_WISH", "1")
    t = TW.Twin(twin.state, twin.render, False)
    good = t.render(t.step("wish-policy")).render.obj("device-wish-policy")
    TW.CHECKS["device-wish-policy-0"]("x", good, t.n)
    bad = json.loads(json.dumps(good))
    if change == "connect":
        bad["Statement"].append({"Sid": "C", "Effect": "Allow", "Action": "iot:Connect", "Resource": t.n.arn("iot", "client/" + t.n.thing)})
    else:
        one = bad["Statement"][0]["Resource"][0]
        bad["Statement"][0]["Resource"].append(one.replace(tc.THING, tc.THING + "x") if change == "other-thing" else one[:-3] + change)
    with pytest.raises(TW.TwinError) as exc:
        TW.CHECKS["device-wish-policy-0"]("x", bad, t.n)
    assert "document-refused" in exc.value.name


# ================================================================================================= the steps

def test_the_steps_leave_the_live_twin_as_it_is_and_need_their_order(twin: Rig) -> None:
    before = twin.account()
    digest = twin.shown("apply", "wish-shadow")
    ran = twin.run("apply", "wish-shadow", "--approve", "wish-shadow:" + digest, expect=1)
    assert "step-needs" in ran.err and "wish" not in shadows(twin)
    twin.go("apply", "wish-policy")
    now = twin.account()
    cert = str(tc.facts(twin)["certificate_id"])
    assert now["policies"][tc.j(tc.PREFIX, "-device")] == before["policies"][tc.j(tc.PREFIX, "-device")]
    assert now["certs"][cert]["status"] == before["certs"][cert]["status"] == "ACTIVE"
    assert now["functions"] == before["functions"] and now["things"] == before["things"]
    assert sl.sel(twin, expect=3).out.count("--shadow-name config") == 1          # the policy alone moves no order
    twin.go("apply", "wish-shadow")
    assert shadows(twin)["wish"] == {"state": {"desired": {"rate_hz": 1}}}
    out = twin.run("status", expect=1).out                          # red until the breaker knows the second policy
    assert [line.split()[-2:] for line in out.split("\n") if line.strip().startswith("wish-")] == [["as", "rendered"]] * 2


def test_the_breaker_takes_the_second_policy_and_a_restore_brings_both_back(after: Rig) -> None:
    assert fl.status_of(after, "breaker-role") == fl.status_of(after, "dry-trip") == "stale"
    after.run("apply", "operator-role")
    after.owner_makes("operator-role")
    after.run("apply", "operator-role", expect=0)
    fl.remake_role(after)
    fl.configure(after)
    device = tc.j(tc.PREFIX, "-device")
    assert fl.env_of(after)["TWIN_POLICY"] == "%s:%s" % (device, WISH_POLICY)
    after.run("status", expect=0)
    fl.rerun(after, ["function-status", "dry-trip"])
    cert = str(tc.facts(after)["certificate_id"])
    assert after.account()["certs"][cert] == {"status": "INACTIVE", "policies": []}
    text = after.run("restore", expect=0).out
    calls = (after.render / "restore.txt").read_text(encoding="utf-8")
    assert "The owner runs these four" in text and [w for w in calls.split() if w in (device, WISH_POLICY)] == [device, WISH_POLICY]


def test_what_stands_in_config_is_not_copied(twin: Rig) -> None:
    twin.edit(lambda a: a["things"][tc.THING]["shadows"].update(config={"state": {"desired": {"rate_hz": 10, KEY: 49}}}))
    twin.go("apply", "wish-policy")
    twin.go("apply", "wish-shadow")
    assert shadows(twin)["wish"] == {"state": {"desired": {"rate_hz": 1}}}


def test_the_teardown_order_is_each_cars_own(tmp_path: Path) -> None:
    rig = fl.with_fleet(Rig(tmp_path / "twin", notice=False).build())
    fl.join(rig, 2)
    wish(rig)
    for step in ("wish-policy", "wish-shadow", "wish-policy-2", "wish-shadow-2"):
        rig.go("apply", step)
    assert set(shadows(rig, fl.THINGS[2])) == {"wish"}
    attached = grants(*[json.loads(d["document"]) if isinstance(d["document"], str) else d["document"]
                        for name, d in rig.account()["policies"].items() if name.startswith(tc.PREFIX + "-device-2")])
    assert all(fl.THINGS[2] in topic for _a, topic in attached)
    ran = rig.run("teardown", "fleet-attachments-2", expect=1)
    assert "teardown-order" in ran.err and "2 later step(s)" in ran.err          # car 2's own two, not car A's
    ran = rig.run("teardown", "wish-policy", expect=1)
    assert "teardown-order" in ran.err and "(wish-shadow)" in ran.err
    rig.go("teardown", "wish-shadow")                                             # car A goes back alone
    rig.go("teardown", "wish-policy")
    rig.go("teardown", "wish-shadow-2")
    rig.go("teardown", "wish-policy-2")
    rig.go("teardown", "fleet-attachments-2")
    assert not [p for p in rig.account()["policies"] if p.endswith("-wish")] and not shadows(rig, fl.THINGS[2])
    assert re.search(r"by name +wish-policy +not found", rig.run("verify-gone", "wish-policy").out)          # the cars' own policies stand


# ================================================================================================= the orders

def cockpit(rig: Rig, *more: str) -> tc.Ran:
    args = ("cockpit-desired", "--key", KEY, "--value", "0x30") + more
    digest = tc.HASH.search(rig.run(*args, expect=3).out)
    assert digest
    return rig.run(*args, "--approve", "cockpit-desired:" + digest.group(1), expect=0)


def test_the_orders_follow_the_step(after: Rig) -> None:
    cockpit(after)
    assert shadows(after)["wish"] == {"state": {"desired": {KEY: 0x30}}} and "config" not in shadows(after)
    shown = sl.sel(after, expect=3)
    assert "--shadow-name wish" in shown.out and "SDV_TWIN_ORDERS=wish" in shown.out and "config" not in shown.out
    after.go("teardown", "wish-shadow")
    cockpit(after)
    assert shadows(after) == {"config": {"state": {"desired": {KEY: 0x30}}}}


@pytest.mark.parametrize("status", ["creating", "partial", "unverified", "deleting"])
def test_an_unsettled_step_refuses_an_order(after: Rig, status: str) -> None:
    fl.mark(after, "wish-shadow", status)
    sent = len(after.log())
    for ran in (after.run("cockpit-desired", "--key", KEY, "--value", "0x30", expect=1), sl.sel(after, expect=1)):
        assert "refused: orders-shadow-unsettled" in ran.err
    assert not [e for e in after.log()[sent:] if e["argv"][1] == "update-thing-shadow"]


# ================================================================================================= the reads

def test_the_operator_roles_policy_lets_every_new_call_through(twin: Rig) -> None:
    ran = twin.run("plan")
    assert ran.rc == 0, ran.text
    assert {"wish-policy", "wish-shadow"} <= {s["step"] if "step" in s else s["id"] for s in twin.plan()}


def exit_rows(rig: Rig, capture: Path) -> List[Any]:
    rig.run("exit-checks", "--capture", capture)
    summary = json.loads((capture / "exit-checks.json").read_text(encoding="utf-8"))
    return [r for r in summary["checks"] if r["check"].startswith("the orders")]


def test_the_exit_row_fails_on_a_reported_part_and_on_a_key_that_is_no_order(after: Rig, tmp_path: Path) -> None:
    assert exit_rows(after, tmp_path / "good")[0]["result"] == "pass"
    for i, doc in enumerate(({"desired": {"rate_hz": 1}, "reported": {"x": 1}}, {"desired": {"seat": 1}}, {"reported": {"x": 1}})):
        after.edit(lambda a, d=doc: a["things"][tc.THING]["shadows"].update(wish={"state": d}))
        assert exit_rows(after, tmp_path / ("bad-%d" % i))[0]["result"] == "FAIL", doc


@pytest.mark.parametrize("config,verdict,over,left", [
    (None, "FAIL", False, 0),                                                                    # nothing was ever reported
    ({"reported": {"rate_hz": 1}}, "FAIL", False, 0),                                            # a connector that does not read `wish`
    ({"reported": {"rate_hz": 1, "orders": "config"}}, "FAIL", False, 0),
    ({"reported": {"rate_hz": 1, "orders": "wish"}}, "pass", True, 0),
    ({"reported": {"rate_hz": 1, "orders": "wish"}, "desired": {"rate_hz": 10, KEY: 49}}, "FAIL", True, 2),   # left there
])
def test_the_exit_row_of_the_change_over(after: Rig, tmp_path: Path, config: Any, verdict: str, over: bool, left: int) -> None:
    if config is not None:
        after.edit(lambda a: a["things"][tc.THING]["shadows"].update(config={"state": config}))
    _first, second = exit_rows(after, tmp_path / "c")
    assert second["result"] == verdict
    assert second["shape"] == {"read": config is not None, "changed_over": over, "orders_left_in_config": left}


def test_the_exit_check_admits_the_acknowledgement_in_its_form_alone_and_only_with_the_key() -> None:
    def outside(reported: Any) -> int:
        return TW.config_outside(reported, True)

    mark = "1790000000-0123456789abcdef"
    assert outside({"cockpit_decided": {KEY: mark}, "orders": "wish"}) == 0 == outside({"cockpit_decided": {}})
    assert outside({"cockpit_decided": {KEY: "x"}}) == outside({"cockpit_decided": {"seat": mark}}) == 1
    for form in (1790000000, "1790000000", "1790000000-0123456789ABCDEF", "1790000000-0123456789abcdef0",
                 "1790000000-0123456789abcdef\n"):
        assert outside({"cockpit_decided": {KEY: form}}) == 1, form
    assert outside({"cockpit_decided": 7}) == outside({"orders": "config"}) == outside({"orders": 1}) == 1
    assert TW.config_outside({"cockpit_decided": {KEY: mark}, "orders": "wish"}) == 2          # TWIN_WISH unset: as before the change


def test_a_wish_policy_that_is_not_attached_is_a_finding_and_wish_is_a_known_shadow(after: Rig) -> None:
    def judged(step: str) -> str:
        return next(line for line in after.run("status").out.split("\n") if line.strip().startswith(step + " "))

    after.edit(lambda a: a["things"][tc.THING]["shadows"].update(config={"state": {}}, vss={"state": {}}))
    assert "differs" not in judged("wish-policy") and "outside the twin's own" not in after.run("status").text
    cert = str(tc.facts(after)["certificate_id"])
    after.edit(lambda a: a["certs"][cert]["policies"].remove(WISH_POLICY))
    assert "it is not attached to the car's certificate" in judged("wish-policy")
    after.edit(lambda a: a["things"][tc.THING]["shadows"].update(other={"state": {}}))
    assert "1 named shadow(s) outside the twin's own" in after.run("status").text


def test_the_first_order_is_the_connectors_own_default() -> None:
    limits = tc.TW._by_file("_sdv_connector_limits_for_the_wish", tc.REPO / "sdv" / "connector" / "limits.py")
    doc = json.loads((TW.TEMPLATES / "wish-shadow.json").read_text("ascii"))
    assert doc == {"state": {"desired": {"rate_hz": limits.DEFAULT_RATE_HZ}}}
