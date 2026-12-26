"""The twin-only budget and its spend read-back (twinctl's switch TWIN_BUDGET, the steps operator-budget-policy
and budget, the command spend).

NO AWS CALL IS MADE HERE, AND NO CREDENTIAL IS READ: this file drives tests/test_sdv_cloud.py's rig and its stand-in for the CLI
(tests/twin_stub_aws.py), whose budgets, IAM and Cost Explorer replies are written from the AWS CLI's own service models and
examples as far as they go, and from memory beyond them. The fixture values are tests/test_sdv_cloud.py's, put together when the
tests run: documentation values only. The amounts planted on the stand-in are invented design values of a test, no spend of any
account.

What is held here, by number (each numbered test is named test_<number>_...)
  1  without the switch every render and its hash, the table's order, the commands' outputs (plan's among them) and the operator
     role's inline render are the ones held before the switch existed; TWIN_BUDGET=0 is the same as no key
  2  with the switch the inline render does not move, and the inline-limit test of the fleet passes unchanged under it
  3  the managed render holds its five read actions alone, each on its resource; `*` only for ce:GetCostAndUsage
  4  the managed render is within IAM's limit for a managed policy at the longest names
  5  operator_gaps(): inline and managed together let every call through; inline alone, every new read is a gap, the old as before
  6  the budget's render: the cap, MONTHLY, COST, credits and refunds out, the one tag filter, three ACTUAL alerts to the address,
     no FORECASTED one, and --region us-east-1 on every budgets call
  7  apply budget: printed and the file by hand written (its content never printed) with nothing read; another render's hash, a
     spent approval and another caller refused; verified with the right hash; each field that differs named, never its value
  8  apply operator-budget-policy: verified only with the document and the attachments as rendered; a second attachment by its
     count; a denied read said as not attached
  9  spend: its printed form (SPEND_FORM); refused on a budget not verified, a reply not in USD, an amount that is no decimal
     string, a reply that says there is more; its output holds no identifier; the verdict's four bands at their edges
  10 status says state words and never an amount; teardown names both steps as the owner's by hand and deletes nothing;
     verify-gone reads each (the budget also once printed), records each deleted once read as gone, and then passes
  11 the stop is the same with and without the switch: every call of a trip, reads among them
  12 budget-by-hand.txt lies in the state directory, never in a work tree
  and the key itself: refused before it was known, in its form only, and bound once one of its steps is recorded.

Does not demonstrate: anything of the account (what Budgets, IAM and Cost Explorer answer, whether the tag filter catches the
twin's cost, IAM's evaluation of the managed policy beyond the actions plan matches), any timing, or any spend.
"""
import datetime
import decimal
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import pytest

import test_sdv_cloud as tc
import test_sdv_cloud_fleet as fl

TW = tc.TW
Rig = tc.Rig

POLICY_NAME = tc.ROLE + "-budget-read"
POLICY_ARN = "arn:aws:iam::%s:policy/%s" % (tc.ACCOUNT, POLICY_NAME)
BUDGET_NAME = tc.PREFIX + "-twin"
BUDGET_ARN = "arn:aws:budgets::%s:budget/%s" % (tc.ACCOUNT, BUDGET_NAME)
ROLE_ARN = "arn:aws:iam::%s:role/%s" % (tc.ACCOUNT, tc.ROLE)
E3_STEPS = ["operator-budget-policy", "budget"]
BY_HAND = "budget-by-hand.txt"
TODAY = datetime.date(2026, 11, 28)             # a fixed day of the tests' own: the month spend reads is the one it falls in
UPDATED = "2026-11-28T06:30:00+00:00"          # the stand-in's Budget.LastUpdatedTime ("the last time that you updated this budget")
# IAM'S QUOTA FOR ONE MANAGED POLICY: 6,144 characters, whitespace not counted (from memory of AWS's IAM quotas page, "IAM and AWS
# STS quotas"; not read for these tests, which download nothing). No measured size is pinned.
MANAGED_POLICY_LIMIT = 6144
READ_VERBS = ("View", "Get", "List", "Describe")
NEW_READS = {("budgets", "describe-budget"), ("budgets", "describe-notifications-for-budget"),
             ("budgets", "describe-subscribers-for-notification"), ("iam", "list-attached-role-policies"), ("iam", "get-policy"),
             ("iam", "get-policy-version"), ("ce", "get-cost-and-usage")}


# ================================================================================================= rigs

def e3(rig: Rig) -> Rig:
    rig.extra["TWIN_BUDGET"] = "1"
    return rig


def no_twin_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    fl.no_twin_variables(monkeypatch)


def owner_makes_operator_role(rig: Rig) -> None:
    rig.run("apply", "operator-role", expect=1)                     # rendered; not there yet
    rig.owner_makes("operator-role")
    rig.run("apply", "operator-role", expect=0)


def owner_makes_policy(rig: Rig, document: Optional[Any] = None, attach: bool = True) -> None:
    """The owner makes the managed policy from its render and attaches it to the operator role, by hand."""
    doc = document if document is not None else rig.doc("operator-budget-policy", "operator-budget-policy")

    def add(a: Dict[str, Any]) -> None:
        a.setdefault("managed_policies", {})[POLICY_ARN] = {"document": doc, "default": "v1"}
        if attach:
            a["roles"][tc.ROLE].setdefault("attached", []).append(POLICY_ARN)
    rig.edit(add)


def owner_runs_by_hand(rig: Rig) -> None:
    """The owner runs budget-by-hand.txt's one line under the owner's own identity: here the stand-in, given the profile the shell
    would hold."""
    lines = [x for x in (rig.state / BY_HAND).read_text(encoding="utf-8").split("\n") if x.startswith("aws ")]
    assert len(lines) == 1, lines
    argv = shlex.split(lines[0])[1:]
    log = rig.stub / "log.jsonl"
    before = log.read_bytes() if log.is_file() else b""
    done = subprocess.run([sys.executable, str(tc.STUB)] + argv + ["--profile", tc.PROFILE, "--output", "json"],
                          env=dict(os.environ, STUB_AWS_DIR=str(rig.stub)), capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    # the owner's call is not twinctl's: it goes to a log of its own, and the stand-in's log of the driver's calls stays the driver's
    with (rig.stub / "owner.jsonl").open("ab") as f:
        f.write(log.read_bytes()[len(before):])
    log.write_bytes(before)


def with_policy(rig: Rig) -> Rig:
    """The switch on, the operator role made and read, the managed policy made, attached and read."""
    e3(rig)
    owner_makes_operator_role(rig)
    rig.run("apply", "operator-budget-policy", expect=1)            # rendered; not there yet
    owner_makes_policy(rig)
    rig.run("apply", "operator-budget-policy", expect=0)
    return rig


def with_budget(rig: Rig) -> Rig:
    """with_policy, then the budget printed, made by the owner from the file's line, and read back under the approval."""
    with_policy(rig)
    digest = rig.shown("apply", "budget")
    owner_runs_by_hand(rig)
    rig.run("apply", "budget", "--approve", "budget:" + digest, expect=0)
    return rig


def budget_record(rig: Rig) -> Dict[str, Any]:
    return dict(rig.account()["budgets"][BUDGET_NAME])


def edit_budget(rig: Rig, change: Callable[[Dict[str, Any]], None]) -> None:
    rig.edit(lambda a: change(a["budgets"][BUDGET_NAME]))


def spent(rig: Rig, actual: Optional[str], forecast: Optional[str] = None, unit: str = "USD",
          services: Optional[Dict[str, str]] = None, cost_unit: str = "USD") -> None:
    """Plant what the stand-in's Budgets and Cost Explorer give: invented amounts of a test, no account's spend."""
    def change(a: Dict[str, Any]) -> None:
        b = a["budgets"][BUDGET_NAME]
        b["updated"] = UPDATED
        b.pop("calculated", None)
        if actual is not None:
            b["calculated"] = {"ActualSpend": {"Amount": actual, "Unit": unit}}
            if forecast is not None:
                b["calculated"]["ForecastedSpend"] = {"Amount": forecast, "Unit": unit}
        a["cost"] = {"groups": dict(services or {}), "unit": cost_unit}
    rig.edit(change)


@pytest.fixture(scope="module")
def started(tmp_path_factory: pytest.TempPathFactory) -> Rig:
    """Literals and a baseline, nothing made, with the notice (and so the notice address)."""
    return Rig(tmp_path_factory.mktemp("e3-started") / "twin").start()


@pytest.fixture
def rig(tmp_path: Path, started: Rig) -> Rig:
    return started.copy(tmp_path / "rig", logs=False)


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> Rig:
    """The whole table applied once, with the notice, and no switch: the twin as it stands without the budget."""
    return Rig(tmp_path_factory.mktemp("e3-built") / "twin").build()


@pytest.fixture(scope="module")
def budgeted(tmp_path_factory: pytest.TempPathFactory) -> Rig:
    """The switch on, the managed policy and the budget made and verified, nothing else of the twin made."""
    return with_budget(Rig(tmp_path_factory.mktemp("e3-budgeted") / "twin").start())


@pytest.fixture
def made(tmp_path: Path, budgeted: Rig) -> Rig:
    rig = e3(budgeted.copy(tmp_path / "made"))
    return rig


@pytest.fixture
def today(monkeypatch: pytest.MonkeyPatch) -> datetime.date:
    monkeypatch.setattr(TW, "utc_today", lambda: TODAY)
    return TODAY


def in_process(rig: Rig, monkeypatch: pytest.MonkeyPatch, budget: bool = True) -> Any:
    """A Twin of the rig's state in this process, the switch given or not: no command, no plan and no CLI."""
    no_twin_variables(monkeypatch)
    if budget:
        monkeypatch.setenv("TWIN_BUDGET", "1")
    return TW.Twin(rig.state, rig.render, False)


def statements(doc: Any) -> Dict[str, Any]:
    return {s["Sid"]: s for s in doc["Statement"]}


def calls_of(rig: Rig, since: int = 0) -> List[List[str]]:
    return [e["argv"] for e in rig.log()[since:]]


def ops(argvs: List[List[str]]) -> List[Any]:
    return [(a[0], a[1]) for a in argvs]


# ================================================================================================= the key

def test_twin_budget_is_a_key_of_the_names_file_in_its_form_and_not_bound_with_the_first_write(rig: Rig) -> None:
    assert TW.NAME_KEYS["TWIN_BUDGET"] == (False, r"[01]")
    assert "TWIN_BUDGET" not in TW.BOUND_NAMES and "TWIN_BUDGET" not in TW.STOP_NAMES
    assert TW.BUDGET_BOUND == {"TWIN_BUDGET": tuple(E3_STEPS)}
    rig.extra["TWIN_BUDGET"] = "2"
    ran = rig.run("status", expect=1)
    assert "refused: names-invalid: TWIN_BUDGET does not have the form" in ran.err
    rig.extra["TWIN_BUDGET"] = "1"
    rig.run("plan", "--no-cli", expect=0)                           # a state made before the key stays valid with it


def test_the_key_is_bound_once_one_of_its_steps_is_recorded_and_the_stop_is_not_held_to_it(made: Rig) -> None:
    del made.extra["TWIN_BUDGET"]
    ran = made.run("status", expect=1)
    assert "refused: names-changed" in ran.err and "TWIN_BUDGET" in ran.err
    ran = made.run("trip")
    assert "names-changed" not in ran.text


# ================================================================================================= 1 and 2: what does not move

def outputs_with(rig: Rig, tmp: Path, env: Dict[str, str]) -> Dict[str, str]:
    """tests/test_sdv_cloud.py's outputs_of, with `env` given to every command."""
    copy = rig.copy(tmp, logs=False)
    copy.extra.update(env)
    out = {}
    for name, argv in (("status", ["status"]), ("exit-checks", ["exit-checks", "--capture", copy.base / "capture"]),
                       ("teardown", ["teardown"]), ("verify-gone", ["verify-gone"]), ("plan", ["plan", "--no-cli"]),
                       ("literals", ["literals"])):
        ran = copy.run(*argv)
        text = ran.out + "\0" + ran.err + ("\0" + (copy.state / "literals.json").read_text(encoding="utf-8") if name == "literals" else "")
        out[name] = hashlib.sha256(("%d\0%s" % (ran.rc, text)).encode("utf-8")).hexdigest()[:24]
    return out


@pytest.mark.parametrize("given", [{}, {"TWIN_BUDGET": "0"}], ids=["no-key", "zero"])
def test_1_without_the_switch_every_render_hash_order_and_output_is_as_before(given: Dict[str, str], started: Rig, built: Rig,
                                                                              tmp_path: Path) -> None:
    """Test 1: the pins tests/test_sdv_cloud.py holds since the image transport's baseline (every step's render and its two hashes,
    its reads, its listing, the calls outside the table, the operator role's inline policy among them; the commands' outputs,
    plan's and the teardown's order among them) are what this tree gives, with no key and with TWIN_BUDGET=0."""
    for variant, base in (("started", started), ("built", built)):
        got = tc.renders_of(base, tmp_path / variant, env=given)
        assert {k: v for k, v in got.items() if v != tc.HELD_RENDERS[variant].get(k)} == {} and set(got) == set(tc.HELD_RENDERS[variant])
    got = tc.renders_of(started, tmp_path / "rehearsal", rehearsal=True, env=given)
    assert got == tc.HELD_RENDERS["rehearsal"]
    assert outputs_with(built, tmp_path / "outputs", given) == tc.HELD_OUTPUTS


def test_1_without_the_switch_the_table_holds_no_budget_step_and_with_it_the_two_stand_after_the_operator_role(
        rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    before = [s.id for s in in_process(rig, monkeypatch, budget=False).steps]
    after = [s.id for s in in_process(rig, monkeypatch).steps]
    assert not set(E3_STEPS) & set(before)
    assert after == before[:1] + E3_STEPS + before[1:]
    t = in_process(rig, monkeypatch)
    assert [t.by_id[s].kind for s in E3_STEPS] == ["owner", "owner"] and t.by_id["budget"].needs == ("operator-budget-policy",)
    assert not set(E3_STEPS) & {s.id for s in TW.teardown_order(t)}
    # without the switch OTHER gains none of spend's reads (the calls plan gives the CLI and holds to the inline policy)
    other = [(c.service, c.op) for _m, c in TW.plan_calls(in_process(rig, monkeypatch, budget=False).render(TW.OTHER))]
    assert other and not [c for c in other if c[0] in ("budgets", "ce") or c == ("iam", "get-policy-version")]
    other = [(c.service, c.op) for _m, c in TW.plan_calls(in_process(rig, monkeypatch).render(TW.OTHER))]
    assert {("budgets", "describe-budget"), ("ce", "get-cost-and-usage"), ("iam", "get-policy-version")} <= set(other)


def test_2_with_the_switch_the_operator_roles_inline_render_does_not_move(rig: Rig, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    without = in_process(rig, monkeypatch, budget=False)
    a = without.render(without.step("operator-role")).render.texts["operator-role-policy"]
    with_ = in_process(rig, monkeypatch)
    b = with_.render(with_.step("operator-role")).render.texts["operator-role-policy"]
    assert a == b
    got = tc.renders_of(rig, tmp_path / "copy", env={"TWIN_BUDGET": "1"})
    moved = {k for k, v in got.items() if v != tc.HELD_RENDERS["started"].get(k)}
    assert moved == {"other"} | set(E3_STEPS)                       # spend's reads join OTHER; the two steps are new


def test_2_the_fleets_inline_limit_test_passes_unchanged_with_the_switch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: List[Any] = []

    def with_switch(state: Path, render: Path) -> Any:
        monkeypatch.setenv("TWIN_BUDGET", "1")
        t = TW.Twin(state, render, False)
        assert "operator-budget-policy" in t.by_id
        doc = t.render(t.step("operator-role")).render.obj("operator-role-policy")
        seen.append(doc)
        return doc
    monkeypatch.setattr(fl, "operator_policy", with_switch)
    fl.test_the_operator_policy_with_every_grant_and_the_longest_names_is_within_iams_inline_limit_for_a_role(tmp_path, monkeypatch)
    assert seen


# ================================================================================================= 3 and 4: the managed policy's render

def test_3_the_managed_render_holds_only_the_read_actions_each_on_its_resource(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    t = in_process(rig, monkeypatch)
    doc = t.render(t.step("operator-budget-policy")).render.obj("operator-budget-policy")
    assert doc["Version"] == "2012-10-17"
    by = statements(doc)
    assert {sid: (s["Effect"], sorted(TW._listed(s["Action"])), TW._listed(s["Resource"])) for sid, s in by.items()} == {
        "ReadTheTwinBudget": ("Allow", ["budgets:ViewBudget"], [BUDGET_ARN]),
        "ReadTheOperatorRolesAttachments": ("Allow", ["iam:ListAttachedRolePolicies"], [ROLE_ARN]),
        "ReadThisPolicy": ("Allow", ["iam:GetPolicy", "iam:GetPolicyVersion"], [POLICY_ARN]),
        "ReadCostByService": ("Allow", ["ce:GetCostAndUsage"], ["*"])}
    assert all(set(s) == {"Sid", "Effect", "Action", "Resource"} for s in doc["Statement"])
    actions = [a for s in doc["Statement"] for a in TW._listed(s["Action"])]
    assert all(a.split(":", 1)[1].startswith(READ_VERBS) for a in actions)
    for bad in ("budgets:ModifyBudget", "budgets:*", "budgets:CreateBudgetAction"):
        assert bad not in actions
    assert not [a for a in actions if re.match(r"[a-z-]+:(Create|Update|Delete|Put|Attach)", a)]
    assert [s["Sid"] for s in doc["Statement"] if "*" in TW._listed(s["Resource"])] == ["ReadCostByService"]


@pytest.mark.parametrize("change", [
    lambda d: d["Statement"][0].update(Action=["budgets:ViewBudget", "budgets:ModifyBudget"]),
    lambda d: d["Statement"][0].update(Resource="arn:aws:budgets::%s:budget/*" % tc.ACCOUNT),
    lambda d: d["Statement"][1].update(Resource="*"),
    lambda d: d["Statement"][3].update(Action="ce:*"),
    lambda d: d["Statement"][0].update(Resource=POLICY_ARN),
], ids=["a-write", "every-budget", "a-wildcard-resource", "a-wildcard-action", "another-resource"])
def test_3_a_managed_render_that_gains_a_write_or_a_wildcard_is_refused(rig: Rig, monkeypatch: pytest.MonkeyPatch, change: Any) -> None:
    t = in_process(rig, monkeypatch)
    doc = t.render(t.step("operator-budget-policy")).render.obj("operator-budget-policy")
    change(doc)
    with pytest.raises(TW.TwinError) as e:
        TW.check_document("operator-budget-policy", doc, t.n)
    assert e.value.name == "document-refused:operator-budget-policy"


def test_4_the_managed_render_is_within_iams_limit_for_a_managed_policy_at_the_longest_names(tmp_path: Path,
                                                                                            monkeypatch: pytest.MonkeyPatch) -> None:
    no_twin_variables(monkeypatch)

    def longest(key: str, base: str) -> str:
        value = base
        while re.fullmatch(TW.NAME_KEYS[key][1], value + "0"):
            value += "0"
        return value
    prefix = longest("TWIN_PREFIX", tc.PREFIX)
    names = {"TWIN_NO_NAMES_FILE": "1", "TWIN_ACCOUNT": tc.ACCOUNT, "TWIN_REGION": "ap-southeast-1", "TWIN_PROFILE": tc.PROFILE,
             "TWIN_OPERATOR_ROLE": longest("TWIN_OPERATOR_ROLE", tc.ROLE), "TWIN_PREFIX": prefix, "TWIN_THING": prefix + "-thing",
             "TWIN_BUCKET_SUFFIX": longest("TWIN_BUCKET_SUFFIX", tc.SUFFIX), "TWIN_NOTICE": "1", "TWIN_NOTICE_ADDRESS": tc.ADDRESS,
             "TWIN_BUDGET": "1"}
    for key, value in names.items():
        monkeypatch.setenv(key, value)
    state = tmp_path / "state"
    state.mkdir()
    t = TW.Twin(state, tmp_path / "render", False)
    doc = t.render(t.step("operator-budget-policy")).render.obj("operator-budget-policy")
    assert len("".join(json.dumps(doc).split())) <= MANAGED_POLICY_LIMIT


# ================================================================================================= 5: operator_gaps()

def every_call(t: Any) -> List[Any]:
    out = []
    for step in t.steps + [TW.OTHER]:
        try:
            rd = t.render(step)
        except TW.TwinError:
            continue
        out += [c for _m, c in TW.plan_calls(rd)]
    return out


def test_5_inline_and_managed_together_let_every_call_through_and_inline_alone_leaves_every_new_read_a_gap(
        rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    t = in_process(rig, monkeypatch)
    inline = t.render(t.step("operator-role")).render.obj("operator-role-policy")
    managed = t.render(t.step("operator-budget-policy")).render.obj("operator-budget-policy")
    calls = every_call(t)
    assert NEW_READS <= {(c.service, c.op) for c in calls}
    both = {"Version": inline["Version"], "Statement": list(inline["Statement"]) + list(managed["Statement"])}
    assert TW.operator_gaps(both, calls) == []
    alone = TW.operator_gaps(inline, calls)
    assert alone == sorted({"%s (%s %s) is allowed by no statement" % (a, c.service, c.op)
                            for c in calls if (c.service, c.op) in NEW_READS for a in TW.iam_actions(c)})
    old = [c for c in calls if (c.service, c.op) not in NEW_READS]
    assert TW.operator_gaps(inline, old) == TW.operator_gaps(inline, every_call(in_process(rig, monkeypatch, budget=False))) == []
    assert TW.iam_actions(TW.R("budgets", "describe-subscribers-for-notification")) == ("budgets:ViewBudget",)
    assert TW.iam_actions(TW.R("budgets", "describe-notifications-for-budget")) == ("budgets:ViewBudget",)
    assert TW.iam_actions(TW.R("budgets", "describe-budget")) == ("budgets:ViewBudget",)


def test_5_plan_holds_the_new_calls_to_both_policies_and_gives_them_to_the_cli_offline(rig: Rig) -> None:
    e3(rig)
    ran = rig.run("plan", expect=0)
    assert "gap" not in ran.err and not rig.log("unknown.jsonl") and not rig.log()
    doc = json.loads((rig.render / "plan.json").read_text(encoding="utf-8"))
    assert doc["operator_policy_gaps"] == []
    seen = {(e["argv"][0], e["argv"][1]) for e in rig.log("skeleton.jsonl")}
    assert NEW_READS | {("budgets", "create-budget")} <= seen
    by_id = {s["id"]: s for s in doc["steps"]}
    assert by_id["budget"]["by_hand"][0][:2] == ["budgets", "create-budget"] and by_id["budget"]["creates"] == []


def test_5_plan_says_a_gap_when_the_managed_render_lacks_a_read(rig: Rig, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    e3(rig)
    shown = tmp_path / "templates"
    shown.mkdir()
    for p in tc.TEMPLATES.glob("*.json"):
        (shown / p.name).write_bytes(p.read_bytes())
    doc = json.loads((shown / "operator-budget-policy.json").read_text(encoding="ascii"))
    doc["Statement"] = [s for s in doc["Statement"] if s["Sid"] != "ReadCostByService"]
    (shown / "operator-budget-policy.json").write_text(json.dumps(doc, indent=2) + "\n", encoding="ascii")
    monkeypatch.setattr(TW, "TEMPLATES", shown)
    monkeypatch.setitem(TW.CHECKS, "operator-budget-policy", TW.check_policy)      # its own exact check would refuse it first
    monkeypatch.setitem(TW.ALLOWS, "operator-budget-policy", ("budgets:ViewBudget", "iam:ListAttachedRolePolicies", "iam:GetPolicy",
                                                               "iam:GetPolicyVersion"))
    ran = rig.run("plan", "--no-cli", expect=1)
    assert "the operator role's policy: ce:GetCostAndUsage (ce get-cost-and-usage) is allowed by no statement" in ran.err


# ================================================================================================= 6: the budget's render

def test_6_the_budget_render_is_the_cap_monthly_cost_one_tag_filter_and_three_actual_alerts(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    t = in_process(rig, monkeypatch)
    rd = t.render(t.step("budget"))
    budget, alerts = rd.render.obj("budget"), rd.render.obj("budget-notifications")
    assert budget == {"BudgetName": BUDGET_NAME, "BudgetLimit": {"Amount": "10.0", "Unit": "USD"}, "BudgetType": "COST",
                      "TimeUnit": "MONTHLY", "CostFilters": {"TagKeyValue": ["user:dualvm-twin$" + tc.PREFIX]},
                      "CostTypes": {"IncludeCredit": False, "IncludeRefund": False}}
    assert decimal.Decimal(budget["BudgetLimit"]["Amount"]) == decimal.Decimal(str(TW.DECIDED_CAP_USD))
    assert alerts == [{"Notification": {"NotificationType": "ACTUAL", "ComparisonOperator": "GREATER_THAN", "Threshold": p,
                                        "ThresholdType": "PERCENTAGE"},
                       "Subscribers": [{"SubscriptionType": "EMAIL", "Address": tc.ADDRESS}]} for p in (50, 80, 100)]
    assert "FORECASTED" not in json.dumps(alerts)
    budgets = [c for c in every_call(t) + [TW.c_create_budget(t, rd.render)] if c.service == "budgets"]
    assert len(budgets) >= 6
    for c in budgets:
        assert TW._option(c, "--region") == TW.GLOBAL_REGION == "us-east-1" and TW._option(c, "--account-id") == tc.ACCOUNT, c


def test_6_the_budget_render_needs_the_notice_address(tmp_path: Path) -> None:
    rig = e3(Rig(tmp_path / "quiet", notice=False).start())
    ran = rig.run("apply", "budget", expect=1)
    assert "refused: names-missing: TWIN_NOTICE_ADDRESS" in ran.err


# ================================================================================================= 7: apply budget

def test_7_apply_budget_without_an_approval_prints_writes_the_file_reads_nothing_and_records_shown(rig: Rig) -> None:
    with_policy(rig)
    since = len(rig.log())
    ran = rig.run("apply", "budget", expect=3)
    assert len(rig.log()) == since, "printing the budget's render sent a call"
    digest = tc.HASH.search(ran.out)
    assert digest
    text = (rig.state / BY_HAND).read_text(encoding="utf-8")
    assert text.endswith("\n") and "\r" not in text and all(x.startswith(("aws ", "# ")) for x in text.split("\n")[:-1])
    line, = [x for x in text.split("\n") if x.startswith("aws ")]
    assert shlex.split(line)[:5] == ["aws", "budgets", "create-budget", "--account-id", tc.ACCOUNT]
    assert "--profile" not in line and shlex.split(line)[-2:] == ["--region", "us-east-1"]
    words = shlex.split(line)                                       # the owner's one line names both files of the render
    for flag, name in (("--budget", "budget"), ("--notifications-with-subscribers", "budget-notifications")):
        assert words[words.index(flag) + 1] == "file://" + (rig.render / "budget" / (name + ".json")).as_posix(), flag
    assert line not in ran.text and tc.ACCOUNT not in ran.text and not tc.clean(ran.text)
    assert "budget-by-hand.txt" in ran.out and "its content is not printed" in ran.out
    shown = TW.approvals(_twin_of(rig))
    assert shown[-1]["step"] == "budget" and shown[-1]["event"] == "shown" and shown[-1]["hash"] == digest.group(1)
    assert json.loads((rig.state / "state.json").read_text(encoding="utf-8"))["steps"].get("budget") is None


def _twin_of(rig: Rig) -> Any:
    saved = dict(os.environ)
    try:
        for k in [k for k in os.environ if k.startswith("TWIN_")]:
            del os.environ[k]
        os.environ.update(rig.extra)
        return TW.Twin(rig.state, None, False)
    finally:
        os.environ.clear()
        os.environ.update(saved)


def test_7_apply_budget_with_another_renders_hash_is_refused_and_nothing_is_read(rig: Rig) -> None:
    with_policy(rig)
    rig.shown("apply", "budget")
    since = len(rig.log())
    ran = rig.run("apply", "budget", "--approve", "budget:" + "0" * 64, expect=1)
    assert "refused: approval-for-another-render" in ran.err and len(rig.log()) == since


def test_7_a_spent_approval_is_refused(made: Rig) -> None:
    digest = made.shown("apply", "budget")
    made.run("apply", "budget", "--approve", "budget:" + digest, expect=0)
    since = len(made.log())
    ran = made.run("apply", "budget", "--approve", "budget:" + digest, expect=1)
    assert "refused: approval-spent" in ran.err
    assert not [a for a in calls_of(made, since) if a[0] == "budgets"]


def test_7_with_the_right_hash_and_a_budget_as_rendered_it_is_verified_with_the_approved_hash(made: Rig) -> None:
    state = json.loads((made.state / "state.json").read_text(encoding="utf-8"))["steps"]["budget"]
    assert state["status"] == "verified" and re.fullmatch(r"[0-9a-f]{64}", state["render"])
    digest = made.shown("apply", "budget")
    assert digest == state["render"]
    since = len(made.log())
    ran = made.run("apply", "budget", "--approve", "budget:" + digest, expect=0)
    assert "budget: read, as rendered; recorded" in ran.out
    assert ops(calls_of(made, since)) == [("sts", "get-caller-identity"), ("budgets", "describe-budget"),
                                          ("budgets", "describe-notifications-for-budget")] + [
        ("budgets", "describe-subscribers-for-notification")] * 3
    assert not [e for e in made.log()[since:] if e["w"]]


OTHER_ADDRESS = tc.j("other", "-zz@", "example.com")
FIELDS: List[Any] = [
    ("name", lambda b: b["budget"].update(BudgetName=tc.PREFIX + "-twin2"), tc.PREFIX + "-twin2"),
    ("limit", lambda b: b["budget"]["BudgetLimit"].update(Amount="12.5"), "12.5"),
    ("unit", lambda b: b["budget"]["BudgetLimit"].update(Unit="EUR"), "EUR"),
    ("time unit", lambda b: b["budget"].update(TimeUnit="DAILY"), "DAILY"),
    ("type", lambda b: b["budget"].update(BudgetType="USAGE"), "USAGE"),
    ("filter", lambda b: b["budget"].update(CostFilters={"TagKeyValue": ["user:dualvm-twin$" + tc.j("some", "where", "else")]}),
     tc.j("some", "where", "else")),
    ("cost types", lambda b: b["budget"]["CostTypes"].update(IncludeCredit=True), "IncludeCredit"),
    ("alert 80 %", lambda b: b.update(notifications=[n for n in b["notifications"] if n["Notification"]["Threshold"] != 80]), "GREATER_THAN"),
    ("alert 50 %", lambda b: b.update(notifications=[n for n in b["notifications"] if n["Notification"]["Threshold"] != 50]), "GREATER_THAN"),
    ("alert 100 %", lambda b: b.update(notifications=[n for n in b["notifications"] if n["Notification"]["Threshold"] != 100]), "GREATER_THAN"),
    ("subscriber of alert 80 %", lambda b: b["notifications"][1].update(Subscribers=[{"SubscriptionType": "EMAIL", "Address": OTHER_ADDRESS}]),
     OTHER_ADDRESS),
    ("subscriber of alert 100 %", lambda b: b["notifications"][2].update(Subscribers=[{"SubscriptionType": "EMAIL", "Address": OTHER_ADDRESS}]),
     OTHER_ADDRESS),
    ("alerts", lambda b: b["notifications"].append({"Notification": {"NotificationType": "FORECASTED", "ComparisonOperator": "GREATER_THAN",
                                                                     "Threshold": 100, "ThresholdType": "PERCENTAGE"},
                                                    "Subscribers": [{"SubscriptionType": "EMAIL", "Address": tc.ADDRESS}]}), "FORECASTED"),
    ("subscriber of alert 50 %", lambda b: b["notifications"][0].update(Subscribers=[{"SubscriptionType": "EMAIL", "Address": OTHER_ADDRESS}]),
     OTHER_ADDRESS),
]


@pytest.mark.parametrize("field,change,value", FIELDS, ids=[f[0].replace(" ", "-").replace("%", "pc") for f in FIELDS])
def test_7_each_field_that_differs_is_named_nothing_is_recorded_and_no_value_is_printed(rig: Rig, field: str, change: Any,
                                                                                         value: str) -> None:
    with_policy(rig)
    digest = rig.shown("apply", "budget")
    owner_runs_by_hand(rig)
    edit_budget(rig, change)
    ran = rig.run("apply", "budget", "--approve", "budget:" + digest, expect=1)
    assert "  - differs: %s\n" % field in ran.err, ran.err
    assert len(re.findall(r"  - differs: ", ran.err)) == 1, ran.err
    assert value not in ran.text and not tc.clean(ran.text)
    assert json.loads((rig.state / "state.json").read_text(encoding="utf-8"))["steps"].get("budget") is None
    assert "changed by hand" in ran.err


def test_7_an_alert_with_another_comparison_is_not_the_rendered_one(rig: Rig) -> None:
    """An alert at the rendered threshold with another ComparisonOperator is a difference of that alert."""
    with_policy(rig)
    digest = rig.shown("apply", "budget")
    owner_runs_by_hand(rig)
    edit_budget(rig, lambda b: b["notifications"][1]["Notification"].update(ComparisonOperator="LESS_THAN"))
    ran = rig.run("apply", "budget", "--approve", "budget:" + digest, expect=1)
    assert "  - differs: alert 80 %\n" in ran.err and "  - differs: alerts\n" in ran.err, ran.err
    assert "LESS_THAN" not in ran.text and not tc.clean(ran.text)
    assert json.loads((rig.state / "state.json").read_text(encoding="utf-8"))["steps"].get("budget") is None


def test_7_an_alert_whose_threshold_is_an_absolute_value_is_not_the_rendered_one_and_both_words_are_said(rig: Rig) -> None:
    with_policy(rig)
    digest = rig.shown("apply", "budget")
    owner_runs_by_hand(rig)
    edit_budget(rig, lambda b: b["notifications"][2]["Notification"].update(ThresholdType="ABSOLUTE_VALUE"))
    ran = rig.run("apply", "budget", "--approve", "budget:" + digest, expect=1)
    assert "  - differs: alert 100 %" + chr(10) in ran.err and "  - differs: alerts" + chr(10) in ran.err, ran.err
    assert "ABSOLUTE_VALUE" not in ran.text
    assert json.loads((rig.state / "state.json").read_text(encoding="utf-8"))["steps"].get("budget") is None


def test_7_the_policy_step_alone_binds_the_key_so_a_state_without_it_is_names_changed(rig: Rig) -> None:
    with_policy(rig)
    del rig.extra["TWIN_BUDGET"]
    ran = rig.run("status", expect=1)
    assert "refused: names-changed" in ran.err and "TWIN_BUDGET" in ran.err, ran.err


def test_5_without_the_switch_other_holds_no_budget_cost_or_policy_version_read(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    t = in_process(rig, monkeypatch, budget=False)
    got = [(c.service, c.op) for _m, c in TW.plan_calls(t.render(TW.OTHER))]
    assert got and not [c for c in got if c[0] in ("budgets", "ce") or c == ("iam", "get-policy-version")]


def test_7_a_budget_that_is_not_there_is_said_so_and_nothing_is_recorded(rig: Rig) -> None:
    with_policy(rig)
    digest = rig.shown("apply", "budget")
    ran = rig.run("apply", "budget", "--approve", "budget:" + digest, expect=1)
    assert "budget: not found" in ran.err and "budget-by-hand.txt" in ran.err
    assert json.loads((rig.state / "state.json").read_text(encoding="utf-8"))["steps"].get("budget") is None


def test_7_apply_budget_under_a_caller_that_is_not_the_operator_role_is_refused(rig: Rig) -> None:
    with_policy(rig)
    digest = rig.shown("apply", "budget")
    owner_runs_by_hand(rig)
    rig.edit(lambda a: a.update(identity={"UserId": "AIDAEXAMPLE", "Arn": "arn:aws:iam::%s:user/%s" % (tc.ACCOUNT, tc.j("some", "-user", "-zz"))}))
    since = len(rig.log())
    ran = rig.run("apply", "budget", "--approve", "budget:" + digest, expect=1)
    assert "refused: identity-not-the-operator-role" in ran.err
    assert ops(calls_of(rig, since)) == [("sts", "get-caller-identity")]


def test_7_apply_budget_needs_the_managed_policy_verified(rig: Rig) -> None:
    e3(rig)
    digest = rig.shown("apply", "budget")
    ran = rig.run("apply", "budget", "--approve", "budget:" + digest, expect=1)
    assert "refused: step-needs: the step operator-budget-policy" in ran.err


def test_7_a_denied_read_of_the_budget_is_said_so(rig: Rig) -> None:
    with_policy(rig)
    digest = rig.shown("apply", "budget")
    owner_runs_by_hand(rig)
    rig.edit(lambda a: a.update(denied=["budgets describe-budget"]))
    ran = rig.run("apply", "budget", "--approve", "budget:" + digest, expect=1)
    assert "budget: not read (denied)" in ran.err


# ================================================================================================= 8: apply operator-budget-policy

def test_8_the_managed_policy_is_verified_only_when_its_document_and_the_attachments_read_as_rendered(rig: Rig) -> None:
    e3(rig)
    owner_makes_operator_role(rig)
    ran = rig.run("apply", "operator-budget-policy", expect=1)
    assert "the unredacted documents, to make it from:" in ran.out and "it is not there yet" in ran.err
    assert POLICY_NAME not in ran.text and not tc.clean(ran.text)
    doc = rig.doc("operator-budget-policy", "operator-budget-policy")
    wider = json.loads(json.dumps(doc))
    wider["Statement"][0]["Action"] = ["budgets:ViewBudget", "budgets:ModifyBudget"]
    owner_makes_policy(rig, wider)
    ran = rig.run("apply", "operator-budget-policy", expect=1)
    assert "  - differs: document\n" in ran.err
    rig.edit(lambda a: a["managed_policies"][POLICY_ARN].update(document=doc))
    since = len(rig.log())
    ran = rig.run("apply", "operator-budget-policy", expect=0)
    assert "operator-budget-policy: read, as rendered; recorded." in ran.out
    assert ops(calls_of(rig, since)) == [("sts", "get-caller-identity"), ("iam", "list-attached-role-policies"), ("iam", "get-policy"),
                                         ("iam", "get-policy-version")]
    assert calls_of(rig, since)[-1][2:6] == ["--policy-arn", POLICY_ARN, "--version-id", "v1"]
    assert rig.run("apply", "operator-role", expect=0)                # the role itself still reads as rendered


def test_8_a_document_url_encoded_as_the_api_gives_it_is_read_as_the_document(rig: Rig) -> None:
    e3(rig)
    owner_makes_operator_role(rig)
    rig.run("apply", "operator-budget-policy", expect=1)
    owner_makes_policy(rig)
    rig.edit(lambda a: a["managed_policies"][POLICY_ARN].update(url_encoded=True))
    rig.run("apply", "operator-budget-policy", expect=0)


@pytest.mark.parametrize("default", ["version-1", "v1x"])
def test_8_a_default_version_out_of_iams_form_is_not_read_and_the_document_differs(rig: Rig, default: str) -> None:
    """A DefaultVersionId outside IAM's form v<n> never goes into get-policy-version: the document reads as differing."""
    e3(rig)
    owner_makes_operator_role(rig)
    rig.run("apply", "operator-budget-policy", expect=1)
    owner_makes_policy(rig)
    rig.edit(lambda a: a["managed_policies"][POLICY_ARN].update(default=default))
    since = len(rig.log())
    ran = rig.run("apply", "operator-budget-policy", expect=1)
    assert "  - differs: document\n" in ran.err and ("iam", "get-policy-version") not in ops(calls_of(rig, since))


@pytest.mark.skipif(not hasattr(time, "tzset"), reason="the zone is set with tzset")
@pytest.mark.parametrize("zone", ["AAA-14", "BBB+12"])
def test_today_is_utcs_day_whatever_the_local_zone(monkeypatch: pytest.MonkeyPatch, zone: str) -> None:
    """14 h ahead of UTC and 12 h behind: at every hour one of the two has another local day than UTC."""
    with monkeypatch.context() as m:
        m.setenv("TZ", zone)
        time.tzset()
        before = datetime.datetime.now(datetime.timezone.utc).date()
        got = TW.utc_today()
        after = datetime.datetime.now(datetime.timezone.utc).date()
    time.tzset()
    assert before <= got <= after


def test_8_a_second_attached_policy_is_a_difference_by_its_count_and_no_arn_is_printed(rig: Rig) -> None:
    e3(rig)
    owner_makes_operator_role(rig)
    rig.run("apply", "operator-budget-policy", expect=1)
    owner_makes_policy(rig)
    other = "arn:aws:iam::aws:policy/" + tc.j("Example", "ReadOnly", "Access")
    rig.edit(lambda a: a["roles"][tc.ROLE]["attached"].append(other))
    ran = rig.run("apply", "operator-budget-policy", expect=1)
    assert "  - differs: attachments (1 other managed policy attached to the operator role)\n" in ran.err
    assert other not in ran.text and "arn:" not in ran.text


def test_8_erase_cars_managed_policy_is_no_difference_while_its_key_is_given(rig: Rig) -> None:
    e3(rig)
    owner_makes_operator_role(rig)
    rig.run("apply", "operator-budget-policy", expect=1)
    owner_makes_policy(rig)
    erase = "arn:aws:iam::%s:policy/%s-erase" % (tc.ACCOUNT, tc.ROLE)
    rig.edit(lambda a: a["roles"][tc.ROLE]["attached"].append(erase))
    assert "1 other managed policy attached" in rig.run("apply", "operator-budget-policy", expect=1).err        # left on afterwards
    rig.extra["TWIN_ERASE"] = "1"
    rig.run("apply", "operator-budget-policy", expect=0)


def test_8_the_policy_not_attached_is_a_difference(rig: Rig) -> None:
    e3(rig)
    owner_makes_operator_role(rig)
    rig.run("apply", "operator-budget-policy", expect=1)
    owner_makes_policy(rig, attach=False)
    ran = rig.run("apply", "operator-budget-policy", expect=1)
    assert "  - differs: attachments (this policy is not attached to the operator role)\n" in ran.err


def test_8_a_denied_read_means_not_attached_and_is_said_so(rig: Rig) -> None:
    e3(rig)
    owner_makes_operator_role(rig)
    rig.edit(lambda a: a.update(denied=["iam list-attached-role-policies", "iam get-policy", "iam get-policy-version"]))
    ran = rig.run("apply", "operator-budget-policy", expect=1)
    assert "operator-budget-policy: not read (denied): the policy is not attached to the operator role" in ran.err
    assert "or its document does not grant its own reads" in ran.err                # the other cause of the same answer
    assert json.loads((rig.state / "state.json").read_text(encoding="utf-8"))["steps"].get("operator-budget-policy") is None


# ================================================================================================= 9: spend

SPEND_FORM = [
    r"budget: read, as rendered \(step budget verified; approved render [0-9a-f]{12}\)",
    r"period: 2026-11, monthly; the cap US\$10\.00 \(S10\)",
    r"actual: US\$[0-9]+\.[0-9]{2} \([0-9]+\.[0-9] % of the cap\)",
    r"forecast: (US\$[0-9]+\.[0-9]{2}|none given)",
    r"budget last changed at: [0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z \(Budgets gives no time for its amounts: it follows "
    r"billing data at least once a day, so the actual lags the spend\)",
    r"under the tag, by service, month to date \(Cost Explorer\): (none|[^:,]+: US\$-?[0-9]+\.[0-9]{2}(, [^:,]+: US\$-?[0-9]+\.[0-9]{2})*)",
    r"services of the twin not seen under the tag: (none|[^,]+(, [^,]+)*)",
    r"verdict: (UNDER 50 %|50 % OR MORE|80 % OR MORE|AT OR OVER THE CAP)",
]


def test_9_spend_prints_its_form_and_sends_three_reads(made: Rig, today: datetime.date) -> None:
    spent(made, "3.21", "7.65", services={"Amazon Simple Storage Service": "0.4567", "AWS Lambda": "0.0012"})
    since = len(made.log())
    ran = made.run("spend", expect=0)
    lines = ran.out.rstrip("\n").split("\n")
    assert len(lines) == len(SPEND_FORM) and all(re.fullmatch(p, x) for p, x in zip(SPEND_FORM, lines)), lines
    state = json.loads((made.state / "state.json").read_text(encoding="utf-8"))["steps"]["budget"]
    assert lines[0] == "budget: read, as rendered (step budget verified; approved render %s)" % state["render"][:12]
    assert lines[2:5] == ["actual: US$3.21 (32.1 % of the cap)", "forecast: US$7.65",
                          "budget last changed at: 2026-11-28T06:30:00Z (Budgets gives no time for its amounts: it follows billing data "
                          "at least once a day, so the actual lags the spend)"]
    assert lines[5] == ("under the tag, by service, month to date (Cost Explorer): AWS Lambda: US$0.00, Amazon Simple Storage Service: "
                        "US$0.45")
    assert lines[6].startswith("services of the twin not seen under the tag: ") and "AWS IoT" in lines[6] and "Lambda" not in lines[6]
    assert lines[7] == "verdict: UNDER 50 %"
    sent = calls_of(made, since)
    assert ops(sent) == [("sts", "get-caller-identity"), ("budgets", "describe-budget"), ("ce", "get-cost-and-usage")]
    ce = sent[-1]
    assert TW._option(TW.R(*ce), "--time-period") == "Start=2026-11-01,End=2026-12-01"
    assert TW._option(TW.R(*ce), "--metrics") == "UnblendedCost" and TW._option(TW.R(*ce), "--group-by") == "Type=DIMENSION,Key=SERVICE"
    assert json.loads(str(TW._option(TW.R(*ce), "--filter"))) == {"Tags": {"Key": "dualvm-twin", "Values": [tc.PREFIX]}}
    assert TW._option(TW.R(*ce), "--region") == "us-east-1"
    assert not [e for e in made.log()[since:] if e["w"]]


def test_9_spend_says_none_given_for_no_forecast_and_none_for_no_cost_under_the_tag(made: Rig, today: datetime.date) -> None:
    spent(made, "0", services={})
    out = made.run("spend", expect=0).out.split("\n")
    assert "forecast: none given" in out and "under the tag, by service, month to date (Cost Explorer): none" in out
    assert "actual: US$0.00 (0.0 % of the cap)" in out and "verdict: UNDER 50 %" in out


def test_9_spend_output_holds_no_account_id_no_names_value_and_no_arn(made: Rig, today: datetime.date) -> None:
    spent(made, "9.99", "12.00", services={"AWS IoT": "1.00"})
    ran = made.run("spend", expect=0)
    assert not tc.clean(ran.text) and "arn:" not in ran.text
    for value in (tc.ACCOUNT, tc.PREFIX, tc.ROLE, tc.ADDRESS, BUDGET_NAME, POLICY_NAME, tc.PROFILE):
        assert value not in ran.text


def no_actual(rig: Rig) -> None:
    """A CalculatedSpend that holds a forecast and no actual (its model requires ActualSpend): no amount, not a currency."""
    spent(rig, "1.00")
    edit_budget(rig, lambda b: b.update(calculated={"ForecastedSpend": {"Amount": "2.00", "Unit": "USD"}}))


def more(rig: Rig, call: str, marker: str) -> None:
    """A spend whose one reply says there is more: the stand-in's reply_extra plant."""
    spent(rig, "1.00")
    rig.edit(lambda a: a.update(reply_extra={call: {marker: "more"}}))


@pytest.mark.parametrize("plant,name", [
    (lambda r: spent(r, "1.00", unit="EUR"), "spend-not-usd"),
    (lambda r: spent(r, "1.00", forecast="2.00", unit="USD", services={"AWS IoT": "0.10"}, cost_unit="EUR"), "spend-not-usd"),
    (lambda r: spent(r, "1e-3"), "spend-amount-malformed"),
    (lambda r: spent(r, "1.00", services={"AWS IoT": "0.1.0"}), "spend-amount-malformed"),
    (lambda r: spent(r, "1.00", services={"AWS IoT": "1E+20"}), "spend-amount-malformed"),
    (lambda r: no_actual(r), "spend-amount-malformed"),
    (lambda r: more(r, "ce get-cost-and-usage", "NextPageToken"), "listing-incomplete"),
    (lambda r: more(r, "budgets describe-budget", "NextToken"), "listing-incomplete"),
], ids=["budget-in-eur", "cost-in-eur", "budget-amount", "cost-amount", "cost-out-of-range", "no-actual", "cost-more", "budget-more"])
def test_9_spend_is_refused_by_name_on_another_currency_a_malformed_amount_and_a_more_marker(made: Rig, today: datetime.date, plant: Any,
                                                                                             name: str) -> None:
    plant(made)
    ran = made.run("spend", expect=1)
    assert "refused: %s:" % name in ran.err, ran.err
    assert "EUR" not in ran.text and "1e-3" not in ran.text and "0.1.0" not in ran.text and "1E+20" not in ran.text and "more" not in ran.out
    assert "verdict:" not in ran.out


def test_9_cost_explorers_amounts_in_exponent_form_are_amounts_and_a_cut_to_zero_is_never_negative(made: Rig, today: datetime.date) -> None:
    """Cost Explorer words zero and very small amounts in exponent form (from memory; no model holds a value). Budgets' own
    amounts keep their model's NumericValue form (test_9_spend_is_refused_by_name_..., budget-amount)."""
    spent(made, "0", services={"AWS IoT": "0E-10", "AWS Lambda": "4.2E-7", "Amazon Athena": "-1E-10", "Amazon Simple Storage Service": "1.5E+0"})
    out = made.run("spend", expect=0).out.split("\n")
    assert ("under the tag, by service, month to date (Cost Explorer): AWS IoT: US$0.00, AWS Lambda: US$0.00, Amazon Athena: US$0.00, "
            "Amazon Simple Storage Service: US$1.50") in out


def test_9_spend_is_refused_on_a_forecast_in_another_currency_beside_a_usd_actual(made: Rig, today: datetime.date) -> None:
    """The forecast's unit is held to USD as the actual's is."""
    spent(made, "1.00", forecast="2.00")
    edit_budget(made, lambda b: b["calculated"]["ForecastedSpend"].update(Unit="EUR"))
    ran = made.run("spend", expect=1)
    assert "refused: spend-not-usd:" in ran.err and "forecast" in ran.err, ran.err
    assert "EUR" not in ran.text and "verdict:" not in ran.out


def test_9_spend_is_refused_when_the_render_is_not_the_one_the_budget_was_approved_under(made: Rig, today: datetime.date) -> None:
    """The notice address changed after `verified`: `apply budget` would print another hash, and spend refuses before any
    call instead of saying `read, as rendered`."""
    spent(made, "1.00")
    approved = json.loads((made.state / "state.json").read_text(encoding="utf-8"))["steps"]["budget"]["render"]
    made.extra["TWIN_NOTICE_ADDRESS"] = OTHER_ADDRESS
    made.run("literals", expect=0)
    assert made.shown("apply", "budget") != approved
    since = len(made.log())
    ran = made.run("spend", expect=1)
    assert "refused: budget-render-moved:" in ran.err and "read, as rendered" not in ran.out and len(made.log()) == since
    assert OTHER_ADDRESS not in ran.text and not tc.clean(ran.text)


def test_9_spend_is_refused_on_a_budget_not_recorded_verified_with_nothing_sent(rig: Rig) -> None:
    with_policy(rig)
    since = len(rig.log())
    ran = rig.run("spend", expect=1)
    assert "refused: budget-not-verified:" in ran.err and len(rig.log()) == since


def test_9_spend_is_refused_on_a_budget_that_reads_otherwise_than_rendered(made: Rig, today: datetime.date) -> None:
    spent(made, "1.00")
    edit_budget(made, lambda b: b["budget"]["CostTypes"].update(IncludeCredit=True))
    ran = made.run("spend", expect=1)
    assert "refused: budget-differs:" in ran.err and "cost types" in ran.err


@pytest.mark.parametrize("actual,verdict", [
    ("0", "UNDER 50 %"), ("4.99", "UNDER 50 %"), ("4.9999", "UNDER 50 %"), ("5", "50 % OR MORE"), ("5.00", "50 % OR MORE"),
    ("7.9999", "50 % OR MORE"), ("8.0", "80 % OR MORE"), ("9.9999", "80 % OR MORE"), ("10", "AT OR OVER THE CAP"),
    ("10.0001", "AT OR OVER THE CAP"), ("123.45", "AT OR OVER THE CAP")])
def test_9_the_verdicts_four_bands_at_their_edges(actual: str, verdict: str) -> None:
    assert TW.spend_verdict(decimal.Decimal(actual)) == "verdict: " + verdict
    assert TW.SPEND_BANDS == (50, 80, 100)


def test_9_the_verdict_end_to_end_at_the_cap(made: Rig, today: datetime.date) -> None:
    spent(made, "10.00")
    out = made.run("spend", expect=0).out
    assert "actual: US$10.00 (100.0 % of the cap)" in out and "verdict: AT OR OVER THE CAP" in out


def test_9_an_amount_is_shown_cut_to_its_cents_never_rounded_up_past_a_band(made: Rig, today: datetime.date) -> None:
    spent(made, "4.999")
    out = made.run("spend", expect=0).out
    assert "actual: US$4.99 (49.9 % of the cap)" in out and "verdict: UNDER 50 %" in out


# ================================================================================================= 10: status, teardown, verify-gone

def test_10_status_says_state_words_for_the_two_steps_and_never_an_amount(made: Rig) -> None:
    spent(made, "7.77", "8.88", services={"AWS IoT": "6.66"})
    ran = made.run("status")
    lines = {x.split()[0]: x for x in ran.out.split("\n") if x.startswith("  ") and x.split()}
    assert lines["operator-budget-policy"].endswith("verified   read, as rendered"), lines["operator-budget-policy"]
    assert lines["budget"].endswith("verified   read, as rendered"), lines["budget"]
    for amount in ("7.77", "8.88", "6.66", "US$"):
        assert amount not in ran.text
    edit_budget(made, lambda b: b["budget"].update(TimeUnit="DAILY"))
    made.edit(lambda a: a.update(denied=["iam list-attached-role-policies"]))
    lines = {x.split()[0]: x for x in made.run("status").out.split("\n") if x.startswith("  ") and x.split()}
    assert lines["budget"].endswith("differs (time unit)") and lines["operator-budget-policy"].endswith("not read (denied)")
    made.edit(lambda a: (a.update(denied=[]), a["budgets"].pop(BUDGET_NAME)))
    lines = {x.split()[0]: x for x in made.run("status").out.split("\n") if x.startswith("  ") and x.split()}
    assert lines["budget"].endswith("not found")


def test_10_teardown_names_both_steps_as_the_owners_by_hand_and_deletes_neither(made: Rig) -> None:
    ran = made.run("teardown", expect=0)
    assert ("and the owner removes by hand what the owner made from its render, in this order (twinctl deletes neither): budget, "
            "operator-budget-policy") in ran.out
    assert "adopted" not in ran.out
    since = len(made.log())
    for step in E3_STEPS:
        assert "refused: step-not-torn-down" in made.run("teardown", step, expect=1).err
    assert not made.writes(since)


ALL_DENIED = ["iam list-attached-role-policies", "iam get-policy", "iam get-policy-version", "budgets describe-budget",
              "budgets describe-notifications-for-budget", "budgets describe-subscribers-for-notification"]


def e3_statuses(rig: Rig) -> List[str]:
    steps = json.loads((rig.state / "state.json").read_text(encoding="utf-8"))["steps"]
    return [steps.get(s, {}).get("status", "absent") for s in E3_STEPS]


def owner_removes_the_policy(rig: Rig) -> None:
    """The owner detaches the policy and deletes it: the operator role's reads of the policy and the budget are then denied."""
    rig.edit(lambda a: (a["roles"][tc.ROLE].update(attached=[]), a["managed_policies"].pop(POLICY_ARN), a.update(denied=ALL_DENIED)))


def test_10_verify_gone_reads_each_records_each_gone_and_passes_once_both_are_removed_in_teardowns_order(made: Rig) -> None:
    """The budget read and not found is recorded deleted; the policy, then denied, is recorded deleted too; verify-gone then
    passes, reads neither again, and the key is no longer bound."""
    since = len(made.log())
    ran = made.run("verify-gone", expect=1)
    assert re.search(r"  by name   operator-budget-policy +FOUND", ran.out) and re.search(r"  by name   budget +FOUND", ran.out)
    assert {("budgets", "describe-budget"), ("iam", "get-policy")} <= set(ops(calls_of(made, since)))
    made.edit(lambda a: a["budgets"].pop(BUDGET_NAME))              # the owner removes the budget first, as teardown names them
    ran = made.run("verify-gone", expect=1)
    assert re.search(r"  by name   budget +not found; recorded deleted", ran.out)
    assert re.search(r"  by name   operator-budget-policy +FOUND", ran.out)
    assert e3_statuses(made) == ["verified", "deleted"]
    owner_removes_the_policy(made)
    since = len(made.log())
    ran = made.run("verify-gone", expect=0)
    assert re.search(r"  by name   operator-budget-policy +not read \(denied\): not attached to the operator role, which then reads nothing "
                     r"of it; recorded deleted", ran.out)
    assert re.search(r"  by name   budget +deleted \(read as gone before; not read again\)", ran.out)
    assert not [a for a in calls_of(made, since) if a[0] == "budgets"]
    assert e3_statuses(made) == ["deleted", "deleted"]
    since = len(made.log())
    made.run("verify-gone", expect=0)
    assert not [a for a in calls_of(made, since) if a[0] == "budgets" or a[1] in ("get-policy", "list-attached-role-policies")]
    for given in (None, "0"):                                       # the key binds no more once both are recorded deleted
        made.extra.pop("TWIN_BUDGET", None)
        if given is not None:
            made.extra["TWIN_BUDGET"] = given
        assert "names-changed" not in made.run("status").err


def test_10_a_budget_denied_before_it_was_read_as_gone_is_not_settled_and_the_policy_is_not_recorded(made: Rig) -> None:
    """The owner removes the policy first: the budget can no longer be read, so neither is called gone, and nothing is recorded; once
    the policy is attached again both are found."""
    owner_removes_the_policy(made)
    for _ in range(2):
        ran = made.run("verify-gone", expect=1)
        assert re.search(r"  by name   budget +not read \(denied\): NOT settled: attach operator-budget-policy to read it", ran.out)
        assert re.search(r"  by name   operator-budget-policy +not read \(denied\).*; not recorded while the budget is not settled", ran.out)
        assert e3_statuses(made) == ["verified", "verified"]
    owner_makes_policy(made)
    made.edit(lambda a: a.update(denied=[]))
    ran = made.run("verify-gone", expect=1)
    assert re.search(r"  by name   operator-budget-policy +FOUND", ran.out) and re.search(r"  by name   budget +FOUND", ran.out)


def test_10_verify_gone_counts_a_budget_read_that_fails_without_a_denial_as_not_gone(made: Rig) -> None:
    """A throttled describe-budget is not a denial and not a not-found: the budget is not read, so it is not gone."""
    made.edit(lambda a: (a["roles"][tc.ROLE].update(attached=[]), a["managed_policies"].pop(POLICY_ARN),     # the policy is gone, so that the
                         a["faults"].append({"service": "budgets", "op": "describe-budget", "code": "ThrottlingException", "times": 1})))
    ran = made.run("verify-gone", expect=1)                         # budget's unread count is the only one that fails the run
    assert re.search(r"  by name   operator-budget-policy +not found; not recorded while the budget is not settled", ran.out)
    assert re.search(r"  by name   budget +not read \(", ran.text)
    assert "budget +not found" not in ran.text and e3_statuses(made)[1] == "verified"


def test_month_of_gives_the_month_and_the_first_of_the_next_across_the_years_end() -> None:
    """Cost Explorer's End is the next month's first day, in the next year for December."""
    assert TW.month_of(datetime.date(2026, 11, 28)) == (datetime.date(2026, 11, 1), datetime.date(2026, 12, 1))
    assert TW.month_of(datetime.date(2026, 12, 15)) == (datetime.date(2026, 12, 1), datetime.date(2027, 1, 1))


def test_10_verify_gone_reads_a_budget_whose_render_was_printed_and_never_approved(rig: Rig) -> None:
    """`apply budget` printed, the owner's line run, no approval: nothing records the budget, and verify-gone still reads it
    by name; denied, it is NOT settled; read and not found, it is recorded deleted and not read again."""
    e3(rig)
    rig.shown("apply", "budget")
    owner_runs_by_hand(rig)
    since = len(rig.log())
    ran = rig.run("verify-gone", expect=1)
    assert re.search(r"  by name   budget +FOUND", ran.out) and ("budgets", "describe-budget") in ops(calls_of(rig, since))
    rig.edit(lambda a: a.update(denied=["budgets describe-budget"]))
    ran = rig.run("verify-gone", expect=1)
    assert re.search(r"  by name   budget +not read \(denied\): NOT settled: printed and never read back \(the owner's line may have run; "
                     r"attach operator-budget-policy to read it\)", ran.out)
    rig.edit(lambda a: (a.update(denied=[]), a["budgets"].pop(BUDGET_NAME)))
    ran = rig.run("verify-gone", expect=0)
    assert re.search(r"  by name   budget +not found; recorded deleted", ran.out)
    since = len(rig.log())
    rig.run("verify-gone", expect=0)
    assert not [a for a in calls_of(rig, since) if a[0] == "budgets"]
    rig.shown("apply", "budget")                                    # printed again: read again
    since = len(rig.log())
    rig.run("verify-gone", expect=0)
    assert ("budgets", "describe-budget") in ops(calls_of(rig, since))


# ================================================================================================= 11 and 12: the stop, and where the file lies

def trip_of(rig: Rig) -> Any:
    """A trip's exit code, its file by hand, and EVERY call it sent, reads among them, the base directory taken out."""
    since = len(rig.log())
    ran = rig.run("trip")
    text = (rig.state / tc.HAND_FILE).read_text(encoding="utf-8")
    base = rig.base.as_posix()
    return (ran.rc, re.sub(r"written at [0-9TZ:-]+", "written at <time>", text.replace(base, "<base>")),
            json.loads(json.dumps(calls_of(rig, since)).replace(base, "<base>")), len(rig.writes(since)), ran.out)


def test_11_the_stop_is_the_same_with_and_without_the_switch(built: Rig, tmp_path: Path) -> None:
    assert TW.STOP_NAMES == ("TWIN_ACCOUNT", "TWIN_REGION", "TWIN_PREFIX", "TWIN_THING")
    assert TW.STOP_NOT_HELD == ("TWIN_OPERATOR_ROLE", "TWIN_PROFILE", "TWIN_BUCKET_SUFFIX", "TWIN_NOTICE")
    without = trip_of(built.copy(tmp_path / "without", logs=False))
    with_ = trip_of(e3(built.copy(tmp_path / "with", logs=False)))
    assert without[:4] == with_[:4] and without[3] >= 1
    assert not [a for a in with_[2] if a[0] in ("budgets", "ce") or (a[0], a[1]) in {("iam", "get-policy"), ("iam", "get-policy-version"),
                                                                                    ("iam", "list-attached-role-policies")}]
    lines = {x.split()[0]: x for x in with_[4].split("\n") if x.startswith("  ") and x.split()}
    assert all(lines[s].endswith("not read in a stop's proof") for s in E3_STEPS), with_[4]
    # and a status that is no trip's proof does read them
    copy = e3(built.copy(tmp_path / "status", logs=False))
    since = len(copy.log())
    copy.run("status")
    assert ("budgets", "describe-budget") in ops(calls_of(copy, since))


def test_12_the_file_by_hand_lies_in_the_state_directory_and_never_in_a_work_tree(rig: Rig, tmp_path: Path) -> None:
    with_policy(rig)
    rig.run("apply", "budget", expect=3)
    assert (rig.state / BY_HAND).is_file()
    assert not [p for p in tc.REPO.rglob(BY_HAND)]
    inside = tc.REPO / "tests" / tc.j("not", "-a-", "state")
    ran = tc.twinctl(["--state", str(inside), "apply", "budget"], {"TWIN_AWS": str(tc.STUB), "STUB_AWS_DIR": str(rig.stub),
                                                                   "TWIN_BUDGET": "1"})
    assert ran.rc == 1 and "refused: inside-a-work-tree" in ran.err and not inside.exists()
    # the file holds the account unredacted (and names the render's files, which hold the prefix and the address): as a literal of
    # the state, it is what branch-scan looks for in a work tree
    text = (rig.state / BY_HAND).read_text(encoding="utf-8")
    assert tc.ACCOUNT in text and (rig.render / "budget" / "budget.json").as_posix() in text


def test_the_stand_in_models_the_new_reads_and_their_three_faults(made: Rig) -> None:
    """The stand-in's budgets, IAM and Cost Explorer replies (the budget's three reads, the managed policy's three, Cost Explorer's
    one), and what it plants: a denied read, a reply in another currency, a marker that says there is more."""
    for name, argv in (("describe-budget", ["budgets", "describe-budget", "--account-id", tc.ACCOUNT, "--budget-name", BUDGET_NAME]),
                       ("get-policy", ["iam", "get-policy", "--policy-arn", POLICY_ARN])):
        done = subprocess.run([sys.executable, str(tc.STUB)] + argv + ["--region", "us-east-1", "--profile", tc.PROFILE],
                              env=dict(os.environ, STUB_AWS_DIR=str(made.stub)), capture_output=True, text=True)
        assert done.returncode == 0, (name, done.stderr)
        assert json.loads(done.stdout)
    made.edit(lambda a: a.update(denied=["ce get-cost-and-usage"]))
    done = subprocess.run([sys.executable, str(tc.STUB), "ce", "get-cost-and-usage", "--time-period", "Start=2026-11-01,End=2026-12-01",
                           "--granularity", "MONTHLY", "--metrics", "UnblendedCost", "--profile", tc.PROFILE],
                          env=dict(os.environ, STUB_AWS_DIR=str(made.stub)), capture_output=True, text=True)
    assert done.returncode == 254 and "(AccessDeniedException)" in done.stderr
