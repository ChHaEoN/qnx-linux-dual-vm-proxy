"""The cost alarms, the device policies' conditions, the pull certificate's own cut, and what comes back after a trip.

NO AWS CALL IS MADE HERE, AND NO CREDENTIAL IS READ: this file drives tests/test_sdv_cloud.py's rig and its stand-in for the CLI.

What is held here
  the thresholds  `publish-rest` and `connects` over the worst hour of three cars that sdv/connector's limiter lets through, driven
                  over restarts, for the cases the README names, and the case it names as over them.
  the expression  worked over series with missing data points as the CloudWatch guide's FILL and arithmetic read them: a flood
                  of rejected publishes alone is counted, and honest telemetry and accepted updates are not.
  the documents   each alarm refused when a metric, a dimension, a period, a threshold, an expression or a target is another.
  the policy      a publish with no thing name (HTTPS) and a connect with a last will are refused by the conditions, in every
                  template a device's certificate can carry.
  the steps       the statements before the alarms, half-made states judged, go-live and pull-active waiting for them.
  the pulls' cut  the alarm sets the pull certificate INACTIVE and touches no car; every other trip cuts it too; no restore
                  brings it back, and none waits for its alarm; `pull-active` and `status` hold it to its cut.
  coming back     an hour's alarm in ALARM is judged by its metrics since its change, and nothing else is.
  in place        `update-policy` forward, back and done, with a reply that is lost; `update-alarms` for each step; `update-rule`
                  forward and back, inside a planned cut and nowhere else.

Does not demonstrate: that CloudWatch evaluates an expression as it is read here, that ECR counts a pull once or twice, that IoT
refuses an HTTPS publish under this policy, or any cost.
"""
import copy
import datetime
import json
import re
import time
import types
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pytest

import test_sdv_cloud as tc
import test_sdv_cloud_fleet as fl

TW = tc.TW
topics = tc.TOPICS
limits = tc._load("sdv_connector_limits_for_the_cost_alarms", tc.REPO / "sdv" / "connector" / "limits.py")
Rig = tc.Rig
FUNCTION = tc.PREFIX + "-breaker"
HOUR = 3600


# --------------------------------------------------------------------------------------------------- the thresholds

def every(spacing_s: float, window_s: int = HOUR) -> int:
    """How many events a closed window holds when each comes `spacing_s` after the one before."""
    return int(window_s // spacing_s) + 1


def connects_after_starts() -> int:
    """One start every START_SPACING_S, each process's link dropped the moment it is up: the connects in one spacing."""
    at, wait, n = 0.0, float(limits.RECONNECT_MIN_S), 0
    while at < limits.START_SPACING_S:
        n, at, wait = n + 1, at + wait, min(wait * 2, float(limits.RECONNECT_MAX_S))
    return n


def worst_drops(window_s: int = HOUR) -> int:
    """One process, its link dropped as it costs most: the most connects in a closed window. A connection that lived RECONNECT_MAX_S
    makes the next wait the shortest again, any other doubles it (uplink_aws.py, _give_up)."""
    lo, hi = limits.RECONNECT_MIN_S, limits.RECONNECT_MAX_S
    best: Dict[Tuple[int, int], int] = {}

    def most(left: int, wait: int) -> int:                          # connects from a connect that is made with `left` seconds to go
        if left < 0:
            return 0
        if (left, wait) not in best:
            best[(left, wait)] = 1 + max(most(left - wait, min(wait * 2, hi)), most(left - hi - lo, lo * 2))
        return best[(left, wait)]

    for left in range(0, window_s + 1, 5):                          # in order, so that the recursion stays shallow
        for wait in (5, 10, 20, 40, 60):
            most(left, wait)
    return max(most(window_s, w) for w in (5, 10, 20, 40, 60))


def test_the_drops_model_is_the_uplinks_back_off() -> None:
    assert (limits.RECONNECT_MIN_S, limits.RECONNECT_MAX_S) == (5, 60)
    assert connects_after_starts() == 5                             # at 0, 5, 15, 35 and 75 s
    assert worst_drops(60) == 4 and worst_drops(0) == 1             # at 0, 5, 15, 35 s
    assert every(limits.START_SPACING_S) == 31 and every(limits.RECONNECT_MIN_S + limits.RECONNECT_MAX_S) == 56


RESTARTED = every(limits.START_SPACING_S)                           # a crash loop: one connect and one get a start
DROPPED = every(limits.RECONNECT_MIN_S + limits.RECONNECT_MAX_S)     # a link that lives a minute and drops, all hour
BOTH = RESTARTED * connects_after_starts()                          # a crash loop on a link that drops at once
# one minute whose accepted updates and matches are not in the metrics yet, for three cars: a batch and a document at each car's rate
LATE = 3 * (60 // limits.BATCH_INTERVAL_S[10] + 60 // limits.SHADOW_MIN_INTERVAL_S)
# a get is never accepted as an update and never matches the rule, and a rejected update neither: `publish-rest` counts these in an honest hour
REST = 3 * limits.rest_per_hour()
# a car whose link holds, with an open wish: `wish` each WISH_REASK_S, and a connect's pair with its first repeat
OPEN_WISH = every(limits.WISH_REASK_S) + 2 * 2
CONNECTS = {"three cars restarted without end": 3 * RESTARTED, "three cars whose link lives a minute": 3 * DROPPED,
            "three cars with the worst pattern of drops": 3 * worst_drops(),
            "one car restarted without end on a dropping link, two with the worst pattern of drops": BOTH + 2 * worst_drops()}


@pytest.mark.parametrize("life_s", [10 ** 6, limits.START_SPACING_S, 7 * limits.START_SPACING_S + 1], ids=["one process", "a crash loop", "restarts"])
def test_no_closed_hour_of_a_car_holds_more_than_the_limits_say(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, life_s: int) -> None:
    """A connector that asks and reports whenever the limiter lets it, and whose every update is rejected before the next: one process,
    and processes one after the other on one spool directory."""
    monkeypatch.syspath_prepend(str(tc.REPO / "sdv" / "connector"))
    limiter = tc._load("sdv_connector_limiter_for_the_cost_alarms", tc.REPO / "sdv" / "connector" / "limiter.py")
    t, clock = topics.Topics(tc.THING, "example_rule", wish=True), types.SimpleNamespace(now=0.0, boot=0.0)
    clock.monotonic, clock.wall_ms = lambda: clock.now - clock.boot, lambda: 1_790_000_000_000 + int(clock.now * 1000)
    told: Dict[str, Any] = {}
    rest: List[float] = []

    def publish(topic: str, *_a: Any) -> None:
        rest.append(clock.now)
        if topic == t.config_update:
            told[t.config_update_rejected](t.config_update_rejected, b"{}")

    wire = types.SimpleNamespace(publish=publish, subscribe=lambda topic, callback: told.update({topic: callback}))
    while clock.now <= 2.5 * HOUR:
        clock.boot, end = clock.now, clock.now + life_s                    # a process: its monotonic clock and its limiter are new
        gate = limiter.Limiter(wire, t, clock)
        gate.restore(tmp_path)
        gate.subscribe(t.config_update_rejected, lambda *_a: None)
        while clock.now < min(end, 2.5 * HOUR + 1):
            for topic in (t.wish_get, t.config_get, t.config_update):
                try:
                    gate.publish(topic, b"")
                except limiter.LimitRefused:
                    pass
            gate.keep()
            clock.now += 1.0
    most = max(sum(1 for x in rest if at <= x <= at + HOUR) for at in rest)
    assert most == limits.GET_MAX_PER_WINDOW + limits.REJECTED_MAX_PER_WINDOW == limits.rest_per_hour() - 1
    assert rest[-1] > 2 * HOUR, "it goes on when the hour lets it"


def test_an_open_wish_of_a_car_whose_link_holds_leaves_room_in_the_hour() -> None:
    assert OPEN_WISH + 2 * limits.GET_KEPT <= limits.GET_MAX_PER_WINDOW
    assert limits.GET_KEPT == 2 and limits.CLEAR_TRIES <= limits.REJECTED_MAX_PER_WINDOW and limits.GET_WINDOW_S == HOUR


def test_publish_rest_and_connects_stand_a_little_over_the_worst_hour_of_three_cars() -> None:
    each = 1 + len(topics.Topics(tc.THING, "example_rule", wish=True).subscribe)
    rest, connects = TW.MATH_ALARMS["publish-rest"][2], TW.MATH_ALARMS["connects"][2]
    assert (REST + LATE) * 1.05 <= rest <= (REST + LATE) * 1.1 and rest >= REST * 1.1
    assert each == 8 and max(CONNECTS.values()) * each * 1.1 <= connects <= max(CONNECTS.values()) * each * 1.15, CONNECTS


def test_the_case_the_readme_names_as_over_them_is() -> None:
    assert 3 * BOTH * 8 >= TW.MATH_ALARMS["connects"][2]
    readme = re.sub(r"\s+", " ", (tc.REPO / "sdv" / "cloud" / "README.md").read_text(encoding="utf-8"))
    assert "Three cars that all restart without end on links that drop at once pass `connects`, and the twin is cut" in readme
    assert "that is %d a car" % limits.rest_per_hour() in readme
    assert "each car runs the connector image that has them before the alarm is made" in readme


def test_a_days_pulls_stand_over_three_hosts_with_two_releases_of_two_images_each_counted_twice() -> None:
    hosts, releases, images, counted = 3, 2, 2, 2                   # an index and its manifest
    assert hosts * releases * images * counted == 24 < TW.MATH_ALARMS["pulls"][2] / 1.5


# --------------------------------------------------------------------------------------------------- the expressions

def worked(expression: str, series: Dict[str, List[Optional[int]]]) -> List[Optional[int]]:
    """The one form the alarms use, one data point at a time: a term that is missing counts 0, FILL(a, 0) is never missing where any
    series has a point, and a point no term has is missing."""
    out: List[Optional[int]] = []
    terms = re.findall(r"([+-]?)\s*(?:FILL\((m\d), 0\)|(m\d))", expression)
    assert re.sub(r"[\s+-]", "", expression) == "".join("FILL(%s,0)" % a if a else b for _s, a, b in terms), expression
    for i in range(len(next(iter(series.values())))):
        total, seen = 0, False
        for sign, filled, bare in terms:
            value = series[filled or bare][i]
            seen = seen or value is not None
            total += (-1 if sign == "-" else 1) * (value or 0)
        out.append(total if seen else None)
    return out


def test_publish_rest_counts_what_neither_the_rule_nor_a_shadow_took() -> None:
    expression = TW.MATH_ALARMS["publish-rest"][0]
    #           honest  rejected alone  nothing  only gets
    series = {"m1": [75, 500, None, 7], "m2": [60, None, None, None], "m3": [13, None, None, 0]}
    assert worked(expression, series) == [2, 500, None, 7]


def test_connects_and_pulls_are_sums() -> None:
    assert worked(TW.MATH_ALARMS["connects"][0], {"m1": [2, 9, None], "m2": [10, None, None]}) == [12, 9, None]
    assert worked(TW.MATH_ALARMS["pulls"][0], {"m1": [1, 4], "m2": [2, None]}) == [3, 4]


@pytest.mark.parametrize("key", sorted(TW.MATH_ALARMS))
def test_the_signs_a_count_is_made_with_are_the_expressions(key: str) -> None:
    signs = TW.MATH_SIGNS[key]
    for i, sign in enumerate(signs):
        series: Dict[str, List[Optional[int]]] = {"m%d" % (j + 1): [int(i == j)] for j in range(len(signs))}
        assert worked(TW.MATH_ALARMS[key][0], series) == [sign]
    assert "m%d" % len(signs) in TW.MATH_ALARMS[key][0] and "m%d" % (len(signs) + 1) not in TW.MATH_ALARMS[key][0]


# --------------------------------------------------------------------------------------------------- the documents

@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> Rig:
    return Rig(tmp_path_factory.mktemp("built") / "twin").build()


@pytest.fixture
def twin(tmp_path: Path, built: Rig) -> Rig:
    return built.copy(tmp_path / "twin")


@pytest.fixture(scope="module")
def names(built: Rig) -> Any:
    return TW.Names(built.names())


def set_dimension(doc: Any, alarm: int, metric: int, value: str) -> None:
    doc[alarm]["Metrics"][metric]["MetricStat"]["Metric"]["Dimensions"][0]["Value"] = value


ALARM_MUTANTS: List[Tuple[str, Any]] = [
    ("another rule", lambda d: set_dimension(d, 0, 1, "another_rule")),
    ("the other protocol", lambda d: set_dimension(d, 1, 0, "HTTP")),
    ("a metric left out", lambda d: d[1]["Metrics"].pop(1)),
    ("another metric", lambda d: d[0]["Metrics"][0]["MetricStat"]["Metric"].update(MetricName="PublishIn.AuthError")),
    ("a shorter period", lambda d: d[0]["Metrics"][0]["MetricStat"].update(Period=60)),
    ("an average", lambda d: d[0]["Metrics"][0]["MetricStat"].update(Stat="Average")),
    ("another expression", lambda d: d[0]["Metrics"][3].update(Expression="m1 - m2 - m3")),
    ("a higher threshold", lambda d: d[0].update(Threshold=107)),
    ("no function", lambda d: d[0].update(AlarmActions=[])),
    ("no actions", lambda d: d[1].update(ActionsEnabled=False)),
    ("two of two", lambda d: d[0].update(EvaluationPeriods=2)),
    ("missing data breaching", lambda d: d[0].update(TreatMissingData="breaching")),
    ("an alarm left out", lambda d: d.pop()),
]


@pytest.mark.parametrize("what, change", ALARM_MUTANTS, ids=[w for w, _c in ALARM_MUTANTS])
def test_a_cost_alarm_that_is_not_the_design_is_refused(twin: Rig, names: Any, what: str, change: Any) -> None:
    good = twin.doc("cost-alarms", "alarms-cost")
    TW.CHECKS["alarms-cost"]("alarms-cost", good, names)
    bad = copy.deepcopy(good)
    change(bad)
    with pytest.raises(TW.TwinError) as e:
        TW.CHECKS["alarms-cost"]("alarms-cost", bad, names)
    assert e.value.name == "document-refused:alarms-cost"


def test_the_pull_alarm_counts_every_repository_that_holds_an_image(names: Any) -> None:
    doc = json.loads((tc.REPO / "sdv" / "cloud" / "templates" / "alarm-pulls.json").read_text(encoding="ascii"))
    watched = [m["MetricStat"]["Metric"]["Dimensions"][0]["Value"] for m in doc[0]["Metrics"] if "MetricStat" in m]
    assert watched == ["%s/%s" % (TW.ECR_NAMESPACE, x) for x in TW.ECR_APPS + TW.ECR_OTA if x != "releases"]      # a statement is small


# --------------------------------------------------------------------------------------------------- the device policy

def allowed(policy: Any, action: str, resource: str, context: Dict[str, Any]) -> bool:
    """The one reading of a policy these tests need: an Allow whose resource matches (`*` at an end) and whose conditions hold, where
    a key that is not in the request fails StringEquals and Bool, and ForAllValues holds for no value at all."""
    def holds(op: str, key: str, value: Any) -> bool:
        if op == "ForAllValues:StringEquals":
            return set(context.get(key, [])) <= set(value)
        return key in context and str(context[key]).lower() == str(value).lower()
    return any(st["Effect"] == "Allow" and st["Action"] == action
               and any(r == resource or (r.endswith("*") and resource.startswith(r[:-1])) for r in TW._listed(st["Resource"]))
               and all(holds(op, k, v) for op, body in st.get("Condition", {}).items() for k, v in body.items())
               for st in policy["Statement"])


def test_a_publish_by_https_and_a_last_will_are_refused(twin: Rig) -> None:
    policy = twin.doc("policy", "device-policy")
    base = "arn:aws:iot:%s:%s:" % (tc.REGION, tc.ACCOUNT)
    t = topics.Topics(tc.THING, tc.PREFIX + "_telemetry")
    mqtt = {"iot:Connection.Thing.ThingName": tc.THING}
    for topic in t.publish:
        assert allowed(policy, "iot:Publish", base + "topic/" + topic, mqtt), topic
        assert not allowed(policy, "iot:Publish", base + "topic/" + topic, {}), topic
    attached = {"iot:Connection.Thing.IsAttached": "true"}
    client = base + "client/" + tc.THING
    assert allowed(policy, "iot:Connect", client, attached) and not allowed(policy, "iot:Connect", client, {})
    for feature in ("LastWill", "PersistentConnect"):
        assert not allowed(policy, "iot:Connect", client, dict(attached, **{"iot:ConnectAttributes": [feature]}))
    for topic in t.subscribe:
        assert allowed(policy, "iot:Subscribe", base + "topicfilter/" + topic, {}) and allowed(policy, "iot:Receive", base + "topic/" + topic, {})
    assert not allowed(policy, "iot:Receive", base + "topic/$aws/things/another/shadow/name/config/get/accepted", {})
    assert not allowed(policy, "iot:Receive", base + "topic/$aws/things/%s/shadow/name/vss/update/documents" % tc.THING, {})


def test_every_policy_a_devices_certificate_can_carry_refuses_a_publish_with_no_thing_name() -> None:
    """Every template is walked, so that a policy that comes later is held too: an iot:Publish is granted by a device's policy alone,
    and only with the condition on the MQTT connection's thing name."""
    carried = set()
    for path in sorted((tc.REPO / "sdv" / "cloud" / "templates").glob("*.json")):
        doc = json.loads(path.read_text(encoding="ascii"))
        for st in doc.get("Statement", []) if isinstance(doc, dict) else []:
            actions = [a for a in TW._listed(st.get("Action", [])) if a.lower() in ("iot:publish", "iot:retainpublish", "iot:*", "*")]
            if st["Effect"] == "Allow" and actions:
                carried.add(path.name)
                assert st["Condition"] == {"StringEquals": {"iot:Connection.Thing.ThingName": "@@THING@@"}}, (path.name, st.get("Sid"))
    assert carried == {"device-policy.json", "device-wish-policy.json"}


@pytest.mark.parametrize("sid, condition", [
    ("Publish", None), ("Publish", {"StringEquals": {"iot:Connection.Thing.ThingName": "another"}}),
    ("Publish", {"StringEqualsIfExists": {"iot:Connection.Thing.ThingName": tc.THING}}),
    ("ConnectAsTheThing", {"Bool": {"iot:Connection.Thing.IsAttached": "true"}}),
    ("ConnectAsTheThing", {"Bool": {"iot:Connection.Thing.IsAttached": "true"},
                           "ForAllValues:StringEquals": {"iot:ConnectAttributes": ["LastWill"]}})])
def test_a_device_policy_with_another_condition_is_refused(twin: Rig, names: Any, sid: str, condition: Any) -> None:
    policy = twin.doc("policy", "device-policy")
    TW.CHECKS["device-policy"]("device-policy", policy, names)
    st, = [s for s in policy["Statement"] if s["Sid"] == sid]
    st.pop("Condition")
    if condition is not None:
        st["Condition"] = condition
    with pytest.raises(TW.TwinError) as e:
        TW.CHECKS["device-policy"]("device-policy", policy, names)
    assert e.value.name == "document-refused:device-policy"


# --------------------------------------------------------------------------------------------------- the steps

def line_of(ran: tc.Ran, step: str) -> str:
    return [x for x in ran.out.split("\n") if x.split()[:1] == [step]][0]


def test_the_statements_are_made_before_the_alarms_and_removed_after_them(twin: Rig) -> None:
    step, = [s for s in twin.plan() if s["id"] == "cost-alarms"]
    assert [c[1] for c in step["creates"]] == ["add-permission"] * 2 + ["put-metric-alarm"] * 2
    assert [c[1] for c in step["deletes"]] == ["delete-alarms"] + ["remove-permission"] * 2
    for call in step["creates"][2:]:
        assert "--metrics" in call and not {"--metric-name", "--namespace", "--period", "--statistic", "--dimensions"} & set(call)
    made = twin.account()["alarms"]["%s-publish-rest" % tc.PREFIX]
    assert made["Threshold"] == 106.0 and len(made["Metrics"]) == 4 and made["AlarmActions"][0].endswith(":function:" + FUNCTION)


@pytest.mark.parametrize("key", tc.COST)
def test_each_cost_alarm_invokes_the_breaker(twin: Rig, key: str) -> None:
    before = twin.account()["alarm_invokes"]
    twin.go("apply", "alarm-test-" + key)
    assert twin.account()["alarm_invokes"] == before + 1 and twin.account()["certs"][tc.CERT_1]["status"] == "INACTIVE"


def test_status_says_a_missing_statement_an_alarm_in_alarm_and_another_threshold(twin: Rig) -> None:
    assert "as rendered" in line_of(twin.run("status", expect=0), "cost-alarms")
    kept = twin.account()
    twin.edit(lambda a: a["functions"][FUNCTION].update(statements=[s for s in a["functions"][FUNCTION]["statements"]
                                                                  if s["Sid"] != "alarm-connects"]))
    assert "DIFFERS: the function's policy does not hold a statement" in line_of(twin.run("status"), "cost-alarms")
    twin.edit(lambda a: (a.clear(), a.update(kept), a["alarms"]["%s-connects" % tc.PREFIX].update(StateValue="ALARM")))
    ran = twin.run("status")
    assert "DIFFERS: the alarm connects is in ALARM" in line_of(ran, "cost-alarms")
    twin.edit(lambda a: a["alarms"]["%s-connects" % tc.PREFIX].update(StateValue="OK", Threshold=5000.0))
    assert "DIFFERS: the alarm connects is not the render" in line_of(twin.run("status"), "cost-alarms")
    twin.edit(lambda a: a["alarms"].pop("%s-connects" % tc.PREFIX))
    assert "DIFFERS: the alarm connects is not there" in line_of(twin.run("status"), "cost-alarms")


def test_go_live_waits_for_the_cost_alarms_and_a_missing_one_disarms(twin: Rig) -> None:
    twin.go("teardown", "go-live-certificate")
    twin.edit(lambda a: a["alarms"].pop("%s-connects" % tc.PREFIX))
    since = len(twin.log())
    ran = twin.go("apply", "go-live-certificate", expect=1)
    assert "1 are not there" in ran.err and twin.writes(since) == []


# --------------------------------------------------------------------------------------------------- the pull certificate's own cut

PULLS = "%s-pulls" % tc.PREFIX


def remake_operator(rig: Rig) -> None:
    rig.run("apply", "operator-role")
    rig.owner_makes("operator-role")
    rig.run("apply", "operator-role", expect=0)


def pull_cert(rig: Rig) -> str:
    return str(tc.facts(rig)["pull_certificate_id"])


def live(rig: Rig) -> Dict[str, Any]:
    """What makes car A live: its certificate, its policies and the rule."""
    a = rig.account()
    return {"cert": a["certs"][tc.CERT_1], "rule": a["rules"][TOPIC_RULE]["ruleDisabled"], "connections": a.get("connections")}


TOPIC_RULE = tc.PREFIX + "_telemetry"


def restored(rig: Rig) -> Rig:
    """`restore`, then its calls as the owner runs them by hand."""
    rig.run("restore", expect=0)

    def by_hand(a: Dict[str, Any]) -> None:
        for line in (rig.render / "restore.txt").read_text(encoding="utf-8").split("\n"):
            words = line.split()
            if "attach-policy" in words:
                cert = a["certs"][words[words.index("--target") + 1].strip("'\"").rsplit("/", 1)[-1]]
                name = words[words.index("--policy-name") + 1].strip("'\"")
                cert["policies"] += [] if name in cert["policies"] else [name]
        a["certs"][tc.CERT_1]["status"] = "ACTIVE"
        a["rules"][TOPIC_RULE]["ruleDisabled"] = False
    rig.edit(by_hand)
    return rig


def with_pull(rig: Rig, cars: Any = ()) -> Rig:
    """The rig with the image transport built up to the pull certificate's attachment, which changes the breaker's set."""
    fl.with_fleet(rig, cars)
    tc.with_keys(rig)
    return tc.build_phase6(rig)


def covered(rig: Rig) -> Rig:
    """What the owner and the operator do after a change of the set: the two roles, the function's configuration, the runs again."""
    remake_operator(rig)
    fl.remake_role(rig)
    fl.configure(rig)
    fl.rerun(rig)
    return rig


@pytest.fixture(scope="module")
def pulled_once(tmp_path_factory: pytest.TempPathFactory, built: Rig) -> Rig:
    """The live twin with the pull steps and their proven cut; the pull certificate is not made ACTIVE."""
    rig = restored(covered(with_pull(built.copy(tmp_path_factory.mktemp("pulled") / "twin"))))
    for step in ("pull-alarm", "pull-trip", "alarm-test-pulls"):
        rig.go("apply", step)
    return rig


@pytest.fixture
def pulled(tmp_path: Path, pulled_once: Rig) -> Rig:
    rig = pulled_once.copy(tmp_path / "pulled")
    rig.extra.update({k: v.replace(str(pulled_once.base), str(rig.base)) for k, v in pulled_once.extra.items()})
    return fl.with_fleet(rig, ())


def test_the_pull_certificate_is_no_cars_and_a_pull_cut_touches_no_car(pulled: Rig) -> None:
    cert, env = pull_cert(pulled), fl.env_of(pulled)
    assert env["TWIN_CERTIFICATE_ARNS"] == fl.arn(tc.CERT_1) and env[TW.PULL_VARIABLE] == fl.arn(cert) and env["TWIN_POLICY"] == fl.POLICY
    assert fl.fn_config(pulled)["Timeout"] == 30 >= TW.breaker_counted_s(env)
    before = live(pulled)
    assert before["cert"] == {"status": "ACTIVE", "policies": [fl.POLICY]} and before["rule"] is False      # three pull cuts so far, and live
    pulled.go("apply", "pull-active")
    assert pulled.account()["certs"][cert]["status"] == "ACTIVE"
    assert "the pull certificate is ACTIVE: active: a board day" in pulled.run("status", expect=0).out
    ran = pulled.go("apply", "pull-trip")
    assert "pull-trip: the function's record of its writes: the pull certificate: deactivate ok" in ran.out
    assert pulled.account()["certs"][cert] == {"status": "INACTIVE", "policies": [tc.PREFIX + "-ecr-pull"]} and live(pulled) == before


def test_the_pull_certificate_is_made_active_only_on_a_cut_that_was_seen_and_once_for_a_printing(pulled: Rig) -> None:
    record = pulled.state / "replies" / TW.PULL_TRIP_PAYLOAD
    seen = record.read_text(encoding="utf-8")
    record.write_text('{"mode": "pull-trip", "pull": {"write": "ok", "state": "ACTIVE"}}', encoding="utf-8")
    since = len(pulled.log())
    assert "the pull cut's record does not show the certificate INACTIVE" in pulled.go("apply", "pull-active", expect=1).err
    assert pulled.writes(since) == []
    record.write_text(seen, encoding="utf-8")
    digest = pulled.shown("apply", "pull-active")
    pulled.run("apply", "pull-active", "--approve", "pull-active:" + digest, expect=0)
    assert "refused: approval-spent:" in pulled.run("apply", "pull-active", "--approve", "pull-active:" + digest, expect=1).err


def test_status_fails_on_an_active_certificate_outside_both_sets_and_on_the_pull_certificate_among_the_cars(pulled: Rig) -> None:
    pulled.go("apply", "pull-active")
    out = pulled.run("status", expect=0).out
    assert "ok: no ACTIVE certificate of the account is outside the twin's set and the pull certificate (2 listed)" in out
    assert "ok: the function's environment names exactly the twin's 1 certificate(s)" in out
    pull, other = pull_cert(pulled), "0" * 64
    outside = "FAIL: 1 ACTIVE certificate(s) of the account are outside the twin's set%s: the breaker does not act on them"
    pulled.edit(lambda a: a["certs"].update({other: {"status": "ACTIVE", "policies": []}}))
    assert outside % " and the pull certificate" in pulled.run("status", expect=1).err
    pulled.edit(lambda a: (a["certs"].pop(other), a["functions"][FUNCTION]["config"]["Environment"]["Variables"].update(
        TWIN_CERTIFICATE_ARNS=fl.arn(tc.CERT_1) + "," + fl.arn(pull))))
    assert "FAIL: the certificates in the function's environment are not exactly the twin's" in pulled.run("status", expect=1).err
    fl.mark(pulled, "pull-certificate", "deleted")                   # the pull set is the certificate while its step stands
    assert outside % "" in pulled.run("status", expect=1).err


def test_a_pulls_alarm_in_alarm_holds_back_nothing_of_the_twin(pulled: Rig) -> None:
    pulled.edit(lambda a: a["alarms"][PULLS].update(StateValue="ALARM"))
    pulled.run("restore", expect=0)
    status = pulled.run("status")
    assert "FAIL" not in status.err and re.search(r"alarm pulls +ALARM; actions enabled", status.out)
    pulled.run("trip", expect=0)
    restored(pulled)
    # and the certificate it cut waits, with the reason
    since = len(pulled.log())
    ran = pulled.go("apply", "pull-active", expect=1)
    assert "the alarm pulls is in ALARM" in ran.err and pulled.writes(since) == []
    # until the data since its change let it pass, which the state's log holds with the reason
    at = datetime.datetime.fromtimestamp(time.time() - 1500, datetime.timezone.utc).isoformat()
    pulled.edit(lambda a: (a["alarms"][PULLS].update(StateTransitionedTimestamp=at), a.update(metric_data={"RepositoryPullCount": []})))
    pulled.go("apply", "pull-active")
    assert pulled.account()["certs"][pull_cert(pulled)]["status"] == "ACTIVE"
    kept = tc.state_of(pulled)["passed_alarms"][-1]
    assert kept["for"] == "pull-active" and "0 counted from" in kept["alarms"]["pulls"]


def test_a_trip_of_the_twin_cuts_the_pull_certificate_and_no_restore_brings_it_back(pulled: Rig) -> None:
    cert = pull_cert(pulled)
    pulled.go("apply", "pull-active")
    ran = pulled.run("trip", expect=0)
    assert "the pull certificate: deactivate ok" in ran.out
    assert pulled.account()["certs"][cert] == {"status": "INACTIVE", "policies": [tc.PREFIX + "-ecr-pull"]}
    said = restored(pulled).said[-1]
    assert cert not in said.text and "the pull certificate stays INACTIVE" in said.out
    assert pulled.account()["certs"][cert]["status"] == "INACTIVE"
    pulled.go("apply", "pull-active")                                # its own action alone brings it back
    assert pulled.account()["certs"][cert]["status"] == "ACTIVE"


@pytest.mark.parametrize("what, change, said", [
    ("the alarm is gone", lambda a: a["alarms"].pop(PULLS), "the alarm pulls is not there"),
    ("its actions are off", lambda a: a["alarms"][PULLS].update(ActionsEnabled=False), "the alarm pulls has its actions disabled"),
    ("the function does not name it", lambda a: a["functions"][FUNCTION]["config"]["Environment"]["Variables"].pop(TW.PULL_VARIABLE),
     "the function's environment does not name the pull certificate"),
    ("the role does not allow it", lambda a: a["roles"][tc.ROLES["breaker-role"]]["policies"].update(
        {k: json.loads(json.dumps(v).replace("iot:UpdateCertificate", "iot:CancelJob"))
         for k, v in a["roles"][tc.ROLES["breaker-role"]]["policies"].items()}), "does not allow the pull certificate")])
def test_pull_active_and_status_hold_the_pull_certificate_to_its_cut(pulled: Rig, what: str, change: Any, said: str) -> None:
    pulled.edit(change)
    since = len(pulled.log())
    ran = pulled.go("apply", "pull-active", expect=1)
    assert said in ran.err and pulled.writes(since) == [], what
    pulled.edit(lambda a: a["certs"][pull_cert(pulled)].update(status="ACTIVE"))
    ran = pulled.run("status", expect=1)
    assert re.search("FAIL: the pull certificate is ACTIVE and .*" + re.escape(said), ran.err), what


def test_pull_active_waits_for_the_alarm_the_pull_cut_and_its_test(twin: Rig) -> None:
    rig = with_pull(twin)
    ids = tc.step_ids(rig)
    assert ids.index("pull-attachment") < ids.index("pull-alarm") < ids.index("pull-trip") < ids.index("alarm-test-pulls") < ids.index("pull-active")
    since = len(rig.log())
    assert "refused: step-needs" in rig.go("apply", "pull-active", expect=1).err
    assert "refused: step-needs" in rig.go("apply", "pull-trip", expect=1).err and rig.writes(since) == []
    # and a record of the cut that does not show it INACTIVE is none
    path = rig.state / "replies" / TW.PULL_TRIP_PAYLOAD
    for text in ("", "[]", '{"mode": "trip", "pull": {"state": "INACTIVE"}}', '{"mode": "pull-trip", "pull": {"state": "ACTIVE"}}',
                 '{"mode": "pull-trip"}'):
        path.write_text(text, encoding="utf-8")
        assert not TW.pull_cut_shown(path), text
    path.write_text('{"mode": "pull-trip", "pull": {"write": "ok", "state": "INACTIVE"}}', encoding="utf-8")
    assert TW.pull_cut_shown(path)


def test_the_attachment_changes_the_breakers_set_as_a_cars_does(twin: Rig) -> None:
    rig = with_pull(twin)
    for step in ("function-status", "dry-trip", "breaker-role"):
        assert fl.status_of(rig, step) == "stale", step
    since = len(rig.log())
    remake_operator(rig)
    assert "refused: breaker-role-short" in fl.configure(rig, expect=1).err and rig.writes(since) == []
    ran = rig.run("status")
    assert "FAIL: the pull certificate in the function's environment is not the twin's" in ran.err


def test_status_after_a_trip_fails_on_a_pull_certificate_that_is_still_active(pulled: Rig) -> None:
    pulled.go("apply", "pull-active")
    pulled.edit(lambda a: a["functions"][FUNCTION]["config"]["Environment"]["Variables"].pop(TW.PULL_VARIABLE))
    ran = pulled.run("trip", expect=1)
    assert "FAIL: the pull certificate is ACTIVE and the trip's cut did not reach it" in ran.err


def test_the_pull_certificate_is_not_torn_down_while_the_function_names_it(pulled: Rig) -> None:
    cert = pull_cert(pulled)
    for step in ("alarm-test-pulls", "pull-alarm", "pull-attachment"):
        if step != "alarm-test-pulls":
            pulled.go("teardown", step)
    ran = pulled.go("teardown", "pull-certificate", expect=1)
    assert "the function's environment names the pull certificate" in ran.err and cert in pulled.account()["certs"]
    fl.remake_role(pulled)
    fl.configure(pulled)
    assert TW.PULL_VARIABLE not in fl.env_of(pulled)
    pulled.go("teardown", "pull-certificate")
    assert cert not in pulled.account()["certs"]


def test_three_cars_and_the_pull_certificate_fit_the_functions_time(twin: Rig) -> None:
    rig = with_pull(twin, cars=(2, 3))
    fl.join(rig, 2)
    fl.join(rig, 3)
    covered(rig)
    env = fl.env_of(rig)
    assert len(env["TWIN_CERTIFICATE_ARNS"].split(",")) == 3 == len(env["TWIN_POLICY"].split(",")) and env[TW.PULL_VARIABLE] == fl.arn(pull_cert(rig))
    assert fl.fn_config(rig)["Timeout"] == 60 >= TW.breaker_counted_s(env)


def test_the_pull_steps_need_no_repository_and_the_table_keeps_them_while_they_stand(pulled: Rig) -> None:
    for key in ("TWIN_ECR", "TWIN_PULL_ROLE"):
        ids = tc.step_ids(pulled)
        assert "pull-alarm" in ids and "pull-trip" in ids, key
    for ecr in (True, False):
        rig = Rig(pulled.base.parent / ("ecr-%s" % ecr)).start()
        tc.with_keys(rig, ecr=ecr, pull=not ecr)
        assert ("pull-alarm" in tc.step_ids(rig)) is not ecr


# --------------------------------------------------------------------------------------------------- coming back after a cut

def cut_by(rig: Rig, key: str, ago_s: int, counts: Dict[str, Any]) -> Rig:
    """The twin cut by the alarm `key`, which changed `ago_s` ago and stands in ALARM; `counts` is what its metrics hold."""
    rig.run("trip", expect=0)
    at = datetime.datetime.fromtimestamp(time.time() - ago_s, datetime.timezone.utc).isoformat()
    rig.edit(lambda a: (a["alarms"]["%s-%s" % (tc.PREFIX, key)].update(StateValue="ALARM", StateTransitionedTimestamp=at),
                        a.update(metric_data=counts)))
    return rig


def a_minute(value: int, minutes: int, first: int = 180) -> List[List[int]]:
    return [[first + 60 * i, value] for i in range(minutes)]


QUIET = {"PublishIn.Success": a_minute(9, 25), "TopicMatch": a_minute(6, 25), "UpdateThingShadow.Accepted": a_minute(1, 25)}


def test_restore_comes_back_by_the_data_since_the_cut_and_logs_why(twin: Rig) -> None:
    cut_by(twin, "publish-rest", 1500, dict(QUIET, **{"PublishIn.Success": a_minute(1, 20) + [[1460, 9000], [1600, 9000]]}))      # before: no matter
    since = len(twin.log())
    ran = twin.run("restore", expect=0)
    assert twin.writes(since) == [] and "set-alarm-state" not in ran.text
    assert "the alarm publish-rest stands in ALARM; its metrics since its change: " in ran.out
    assert "under the threshold's share of that time; it acts on a change alone, so until it reads OK again it cuts nothing" in ran.out
    kept, = tc.state_of(twin)["passed_alarms"]
    assert kept["for"] == "restore" and "counted from" in kept["alarms"]["publish-rest"] and kept["at"]
    read, = [e["argv"] for e in twin.log()[since:] if e["argv"][:2] == ["cloudwatch", "get-metric-data"]]
    assert "--start-time" in read


@pytest.mark.parametrize("what, ago_s, counts, plant, said", [
    ("the cause goes on", 1500, {"PublishIn.Success": a_minute(20, 25)}, {}, "at or over the threshold's share of that time"),
    ("too early", 700, QUIET, {}, "less than 10 minutes of data can be read since its change"),
    ("a partial reply", 1500, QUIET, {"status": "PartialData"}, "the metrics' reply is not complete")])
def test_restore_waits_while_the_data_do_not_show_it_over(twin: Rig, what: str, ago_s: int, counts: Any, plant: Any, said: str) -> None:
    cut_by(twin, "publish-rest", ago_s, counts)
    twin.edit(lambda a: a.update(metric_data_reply=plant))
    ran = twin.run("restore", expect=1)
    assert "refused: restore-refused" in ran.err and said in ran.out and "passed_alarms" not in tc.state_of(twin), what


def test_a_reply_with_a_second_page_is_not_judged(twin: Rig) -> None:
    cut_by(twin, "publish-rest", 1500, QUIET)
    twin.edit(lambda a: a.update(metric_data_reply={"next_token": True}))
    assert "refused: listing-incomplete: cloudwatch get-metric-data" in twin.run("restore", expect=1).err
    assert "passed_alarms" not in tc.state_of(twin)


def test_the_share_of_the_threshold_is_the_times(twin: Rig) -> None:
    """25 minutes less the two graces hold 20 or 21 whole minutes: 35 to 37 of the 106 are the share. A count under it passes and one
    over it does not."""
    for each, rc in ((1, 0), (2, 1)):
        cut_by(twin.copy(twin.base.parent / str(each)), "publish-rest", 1500, {"PublishIn.Success": a_minute(each, 25, first=150)}).run(
            "restore", expect=rc)


def test_a_five_minute_alarm_is_never_judged_by_data_and_a_twin_that_is_not_cut_is_not_restored_over_one(twin: Rig) -> None:
    rig = cut_by(twin.copy(twin.base.parent / "five"), "shadow", 1500, QUIET)
    assert "1 are in ALARM" in rig.run("restore", expect=1).err and "its metrics since" not in rig.said[-1].text
    cut_by(twin, "connects", 1500, QUIET)
    twin.edit(lambda a: a["certs"][tc.CERT_1].update(status="ACTIVE"))
    ran = twin.run("restore", expect=1)
    assert "the twin is not read as cut" in ran.err and "passed_alarms" not in tc.state_of(twin)


def test_go_live_is_never_judged_by_data(twin: Rig) -> None:
    twin.go("teardown", "go-live-certificate")
    at = datetime.datetime.fromtimestamp(time.time() - 1500, datetime.timezone.utc).isoformat()
    twin.edit(lambda a: (a["alarms"]["%s-connects" % tc.PREFIX].update(StateValue="ALARM", StateTransitionedTimestamp=at),
                         a.update(metric_data=QUIET)))
    assert "1 are in ALARM" in twin.go("apply", "go-live-certificate", expect=1).err


# --------------------------------------------------------------------------------------------------- what makes status red

def test_a_live_twin_without_the_cost_alarms_is_red_and_one_that_was_never_live_is_not(twin: Rig, tmp_path: Path) -> None:
    before_the_cost_alarms(twin)
    assert "FAIL: the twin was made live without them" in line_of(twin.run("status", expect=1), "cost-alarms")
    early = Rig(tmp_path / "early").build(until="cost-alarms")
    assert "FAIL" not in line_of(early.run("status"), "cost-alarms")


def old_policy(rig: Rig, name: str = fl.POLICY) -> str:
    """The account's policy as an earlier version of the file made it: without the condition on a publish. Its text."""
    doc = json.loads(rig.account()["policies"][name]["document"])
    for st in doc["Statement"]:
        if st["Action"] == "iot:Publish":
            del st["Condition"]
    text = json.dumps(doc)
    rig.edit(lambda a: a["policies"][name].update(document=text))
    return text


def update_policy(rig: Rig, step: str, *flags: str, expect: int = 0) -> tc.Ran:
    ran = rig.run("update-policy", step, *flags, expect=3)
    found = tc.HASH.search(ran.out)
    assert found, ran.text
    return rig.run("update-policy", step, *flags, "--approve", "%s:%s" % (step, found.group(1)), expect=expect)


def test_a_device_policy_that_is_not_its_render_is_red_and_is_replaced_in_place_while_the_twin_stays_up(twin: Rig) -> None:
    old = old_policy(twin)
    assert "FAIL: what the render refuses a device is not refused: `twinctl update-policy policy`" in line_of(twin.run("status", expect=1), "policy")
    before, since = live(twin), len(twin.log())
    ran = update_policy(twin, "policy")
    assert [c[:2] for c in twin.writes(since)] == [["iot", "create-policy-version"]] and "--set-as-default" in twin.writes(since)[0]
    assert "is kept until `--done`" in ran.out and live(twin) == before
    policy = twin.account()["policies"][fl.POLICY]
    assert policy["default"] == "2" and policy["versions"]["1"] == old and json.loads(policy["document"]) == twin.doc("policy", "device-policy")
    line = line_of(twin.run("status", expect=0), "policy")
    assert "as rendered" in line and "the version before is kept" in line
    # a second one, or the step's teardown, waits for the end of this one
    assert "refused: policy-version-standing" in twin.run("update-policy", "policy", expect=1).err
    update_policy(twin, "policy", "--done")
    assert sorted(twin.account()["policies"][fl.POLICY]["versions"]) == ["2"] and "versions" not in tc.state_of(twin)["steps"]["policy"]
    assert "refused: nothing-to-update" in twin.run("update-policy", "policy", expect=1).err
    for flag in ("--done", "--back"):
        assert "refused: no-policy-version" in twin.run("update-policy", "policy", flag, expect=1).err


def test_the_version_before_comes_back_in_two_calls(twin: Rig) -> None:
    old = old_policy(twin)
    update_policy(twin, "policy")
    since = len(twin.log())
    update_policy(twin, "policy", "--back")
    assert [c[1] for c in twin.writes(since)] == ["set-default-policy-version", "delete-policy-version"]
    policy = twin.account()["policies"][fl.POLICY]
    assert policy["document"] == old and sorted(policy["versions"]) == ["1"]
    twin.run("status", expect=1)
    update_policy(twin, "policy")                                    # and forward again
    assert twin.account()["policies"][fl.POLICY]["default"] == "3"


def test_a_version_call_that_failed_or_whose_reply_was_lost_is_settled_by_the_next_read(twin: Rig) -> None:
    old_policy(twin)
    twin.edit(lambda a: a["faults"].append({"service": "iot", "op": "create-policy-version", "code": "InternalFailureException"}))
    assert "call 1 of 1 failed" in update_policy(twin, "policy", expect=1).err
    assert tc.state_of(twin)["steps"]["policy"]["versions"] == {"from": "1", "to": None}
    twin.edit(lambda a: a["faults"].clear())
    line = line_of(twin.run("status", expect=1), "policy")          # no version was made, so none is kept
    assert "no new version of it was read: `twinctl update-policy policy` settles it" in line and "version before is kept" not in line
    update_policy(twin, "policy")                                    # the default is still the first: sent again
    # and the other way about: made in the account, its reply lost
    fl.edit_state(twin, lambda s: s["steps"]["policy"].update(versions={"from": "1", "to": None}))
    assert "refused: policy-version-standing" in twin.run("update-policy", "policy", expect=1).err
    assert tc.state_of(twin)["steps"]["policy"]["versions"] == {"from": "1", "to": "2"}
    twin.edit(lambda a: a["policies"][fl.POLICY].update(document="{}"))
    assert "refused: policy-differs" in twin.run("update-policy", "policy", "--done", expect=1).err


def test_a_version_that_is_answered_and_not_read_back_is_not_recorded_as_the_render(twin: Rig) -> None:
    old_policy(twin)
    twin.edit(lambda a: a.update(policy_version_not_taken=True))
    assert "what is read back is not the render" in update_policy(twin, "policy", expect=1).err
    assert tc.state_of(twin)["steps"]["policy"]["versions"] == {"from": "1", "to": None}


def test_update_policy_refuses_what_is_not_made_and_every_device_policy_has_its_way(twin: Rig) -> None:
    assert TW.DEVICE_POLICY_STEPS == ("policy", "fleet-policy-2", "fleet-policy-3", "wish-policy", "wish-policy-2", "wish-policy-3")
    fl.with_fleet(twin, (2,))
    assert "refused: policy-not-made" in twin.run("update-policy", "fleet-policy-2", expect=1).err
    for step in ("fleet-thing-2", "fleet-certificate-2", "fleet-policy-2"):
        twin.go("apply", step)
    old_policy(twin, fl.POLICIES[2])
    fl.edit_state(twin, lambda s: s["steps"]["fleet-policy-2"].update(versions={"from": "1", "to": None}))      # sent, and never read
    assert "refused: policy-version-unsettled" in twin.run("teardown", "fleet-policy-2", expect=1).err
    update_policy(twin, "fleet-policy-2")
    assert json.loads(twin.account()["policies"][fl.POLICIES[2]]["document"]) == twin.doc("fleet-policy-2", "device-policy")
    assert "refused: policy-version-standing" in twin.run("teardown", "fleet-policy-2", expect=1).err
    update_policy(twin, "fleet-policy-2", "--done")
    twin.go("teardown", "fleet-policy-2")


# --------------------------------------------------------------------------------------------------- the storage rule's SQL in place

OLD_SQL = "SELECT *, topic(1) AS thing, timestamp() AS rx_ms"


def old_rule(rig: Rig) -> Rig:
    """The account's rule as an earlier version of the file made it: every key of the payload."""
    rig.edit(lambda a: a["rules"][TOPIC_RULE].update(sql=OLD_SQL))
    return rig


def in_the_cut(rig: Rig) -> Rig:
    rig.go("apply", "dry-trip")
    return rig


def rule_of(rig: Rig) -> Dict[str, Any]:
    return copy.deepcopy(rig.account()["rules"][TOPIC_RULE])


def update_rule(rig: Rig, *flags: str, expect: int = 0) -> tc.Ran:
    found = tc.HASH.search(rig.run("update-rule", *flags, expect=3).out)
    assert found
    return rig.run("update-rule", *flags, "--approve", "rule:%s" % found.group(1), expect=expect)


def test_the_rules_new_sql_goes_in_inside_the_cut_and_the_former_one_comes_back(twin: Rig) -> None:
    line = line_of(old_rule(twin).run("status"), "rule")
    assert "it is not the render" in line and "`twinctl update-rule`, inside a planned cut" in line
    shown = twin.run("update-rule", expect=3).out                   # printed at any time, with both texts
    want = twin.doc("rule", "rule-payload")
    assert "the SQL as read:     " + OLD_SQL in shown and "the SQL it will have: " + want["sql"] in shown
    old, since = rule_of(in_the_cut(twin)), len(twin.log())
    update_rule(twin)
    assert [c[:2] for c in twin.writes(since)] == [["iot", "replace-topic-rule"]]
    assert rule_of(twin) == dict(old, sql=want["sql"]) and old["ruleDisabled"] is True          # its tags and its action are as they were
    assert "it is not the render" not in line_of(twin.run("status"), "rule")
    assert "refused: nothing-to-update" in twin.run("update-rule", expect=1).err
    update_rule(twin, "--back")
    assert rule_of(twin) == old and "sql_before" not in tc.state_of(twin)["steps"]["rule"]
    assert "refused: no-rule-before" in twin.run("update-rule", "--back", expect=1).err
    update_rule(twin)                                               # and forward again; the twin comes back with it
    restored(twin)
    line = line_of(twin.run("status", expect=0), "rule")
    assert "as rendered" in line
    # on the live twin the way back waits for a cut too
    before = rule_of(twin)
    assert "refused: not-in-a-planned-cut" in update_rule(twin, "--back", expect=1).err and rule_of(twin) == before


def certificate_active(rig: Rig) -> None:
    rig.edit(lambda a: a["certs"][tc.CERT_1].update(status="ACTIVE"))


@pytest.mark.parametrize("what, change, said", [
    ("the twin is live", lambda rig: restored(rig), "the twin is not read as cut"),
    ("the certificate alone is live", certificate_active, "the twin is not read as cut"),
    ("the rule alone is live", lambda rig: rig.edit(lambda a: a["rules"][TOPIC_RULE].update(ruleDisabled=False)), "the twin is not read as cut"),
    ("the dry trip is stale", lambda rig: set_status(rig, "dry-trip", "stale"), "no dry trip of the function as it stands"),
    ("an alarm made the cut", lambda rig: rig.edit(lambda a: a["alarms"][tc.PREFIX + "-publish"].update(StateValue="ALARM")), "1 are in ALARM")])
def test_the_rule_is_replaced_in_a_planned_cut_and_nowhere_else(twin: Rig, what: str, change: Any, said: str) -> None:
    change(in_the_cut(old_rule(twin)))
    before, since = rule_of(twin), len(twin.log())
    ran = update_rule(twin, expect=1)
    assert "refused: not-in-a-planned-cut" in ran.err and said in ran.err, what
    assert twin.writes(since) == [] and rule_of(twin) == before and "sql_before" not in tc.state_of(twin)["steps"]["rule"]


@pytest.mark.parametrize("change", [
    dict(errorAction={"sns": {}}), dict(awsIotSqlVersion="2015-10-08"), dict(actions=[]), dict(actions=[{"firehose": {}}, {"sns": {}}])])
def test_a_rule_that_differs_in_more_than_its_sql_is_not_replaced(twin: Rig, change: Any) -> None:
    in_the_cut(old_rule(twin)).edit(lambda a: a["rules"][TOPIC_RULE].update(change))
    since = len(twin.log())
    assert "refused: rule-differs" in twin.run("update-rule", expect=1).err and twin.writes(since) == []


def test_a_rule_that_is_not_made_or_not_found_is_not_replaced(twin: Rig) -> None:
    in_the_cut(old_rule(twin)).edit(lambda a: a["rules"].pop(TOPIC_RULE))
    assert "refused: rule-not-found" in twin.run("update-rule", expect=1).err
    set_status(twin, "rule", None)
    assert "refused: rule-not-made" in twin.run("update-rule", expect=1).err


def test_a_rules_approval_is_for_the_sql_it_was_printed_over(twin: Rig) -> None:
    found = tc.HASH.search(in_the_cut(old_rule(twin)).run("update-rule", expect=3).out)
    assert found
    twin.edit(lambda a: a["rules"][TOPIC_RULE].update(sql="SELECT rows, topic(1) AS thing"))
    since = len(twin.log())
    assert "refused: approval-for-another-render" in twin.run("update-rule", "--approve", "rule:" + found.group(1), expect=1).err
    assert twin.writes(since) == []


def test_a_rule_call_that_failed_or_whose_reply_was_lost_is_settled_by_the_next_read(twin: Rig) -> None:
    in_the_cut(old_rule(twin)).edit(lambda a: a["faults"].append({"service": "iot", "op": "replace-topic-rule", "code": "InternalFailureException"}))
    assert "the call failed (InternalFailureException)" in update_rule(twin, expect=1).err
    assert rule_of(twin)["sql"] == OLD_SQL and tc.state_of(twin)["steps"]["rule"]["sql_before"] == OLD_SQL
    twin.edit(lambda a: a.update(reply_dies={"iot replace-topic-rule": 255}))
    update_rule(twin, expect=1)                                      # it went through, and the reply never came
    twin.edit(lambda a: a.pop("reply_dies"))
    since = len(twin.log())
    assert "read back, the rule has its render's SQL" in twin.run("update-rule", expect=0).out and twin.writes(since) == []
    assert tc.state_of(twin)["steps"]["rule"]["status"] == "created"
    twin.edit(lambda a: a.update(rule_replace_not_taken=True))      # answered, and not taken
    assert "read back is not the one sent" in update_rule(twin, "--back", expect=1).err
    assert tc.state_of(twin)["steps"]["rule"]["sql_before"] == OLD_SQL


def test_a_rule_that_is_deleted_leaves_no_former_sql() -> None:
    t: Any = types.SimpleNamespace(state=types.SimpleNamespace(data={"steps": {"rule": {"sql_before": OLD_SQL}}}, record=lambda *a, **k: None))
    held, TW.take_back = TW.take_back, lambda *a: None
    try:
        TW.record_deleted(t, "rule")
    finally:
        TW.take_back = held
    assert t.state.data["steps"]["rule"] == {}


@pytest.mark.parametrize("step, key, old", [("cost-alarms", "publish-rest", 120.0), ("pull-alarm", "pulls", 500.0)])
def test_update_alarms_replaces_a_steps_threshold_and_sends_no_statement(pulled: Rig, step: str, key: str, old: float) -> None:
    name = "%s-%s" % (tc.PREFIX, key)
    pulled.edit(lambda a: a["alarms"][name].update(Threshold=old))
    digest = tc.HASH.search(pulled.run("update-alarms", step, expect=3).out)
    assert digest
    since = len(pulled.log())
    pulled.run("update-alarms", step, "--approve", "%s:%s" % (step, digest.group(1)), expect=0)
    assert [c[1] for c in pulled.writes(since)] == ["put-metric-alarm"]
    assert pulled.account()["alarms"][name]["Threshold"] == float(TW.MATH_ALARMS[key][2])
    assert "as rendered" in line_of(pulled.run("status", expect=0), step)


def before_the_cost_alarms(rig: Rig) -> Rig:
    """The live twin as one made before the step was there: neither its state nor its account knows it."""
    def without(a: Dict[str, Any]) -> None:
        for k in tc.COST:
            a["alarms"].pop("%s-%s" % (tc.PREFIX, k))
        fn = a["functions"][FUNCTION]
        fn["statements"] = [x for x in fn["statements"] if x["Sid"] not in ["alarm-" + k for k in tc.COST]]
    rig.edit(without)
    path = rig.state / "state.json"
    state = json.loads(path.read_text(encoding="utf-8"))
    for step in ["cost-alarms"] + ["alarm-test-" + k for k in tc.COST]:
        state["steps"].pop(step)
    path.write_text(json.dumps(state), encoding="utf-8")
    return rig


def test_a_live_twin_made_before_the_cost_alarms_gains_them_beside_what_stands(twin: Rig) -> None:
    before_the_cost_alarms(twin)
    ran = twin.run("status", expect=1)
    assert "not found" in line_of(ran, "cost-alarms") and "as rendered" in line_of(ran, "function-policy")
    twin.run("restore", expect=0)                                    # not held up by a step the twin lacks
    old, since = twin.account(), len(twin.log())
    twin.go("apply", "cost-alarms")
    assert [c[:2] for c in twin.writes(since)] == [["lambda", "add-permission"]] * 2 + [["cloudwatch", "put-metric-alarm"]] * 2
    now = twin.account()
    assert {k: v for k, v in now["alarms"].items() if k in old["alarms"]} == old["alarms"] and now["rules"] == old["rules"]
    assert now["certs"][tc.CERT_1]["status"] == "ACTIVE"
    ran = twin.run("status", expect=0)
    assert all("as rendered" in line_of(ran, step) for step in ("cost-alarms", "function-policy", "alarms"))
    twin.edit(lambda a: a["alarms"]["%s-connects" % tc.PREFIX].update(StateValue="ALARM"))
    assert "1 are in ALARM" in twin.run("restore", expect=1).err


def test_a_half_made_step_is_torn_down_past_go_live_alone(twin: Rig) -> None:
    before_the_cost_alarms(twin)
    twin.go("apply", "cost-alarms")
    twin.edit(lambda a: [a["alarms"].pop("%s-%s" % (tc.PREFIX, k)) for k in tc.COST])
    said = line_of(twin.run("status"), "cost-alarms")               # its statements alone: made in part, and not "not found"
    assert "DIFFERS: the alarm publish-rest is not there" in said and "the alarm connects is not there" in said
    ran = twin.run("teardown", "cost-alarms", expect=1)
    assert "2 later step(s) still stand (go-live-rule, go-live-certificate)" in ran.err


def set_status(rig: Rig, step: str, status: Optional[str]) -> None:
    path = rig.state / "state.json"
    state = json.loads(path.read_text(encoding="utf-8"))
    if status is None:
        state["steps"].pop(step)
    else:
        state["steps"][step]["status"] = status
    path.write_text(json.dumps(state), encoding="utf-8")


@pytest.mark.parametrize("step, missing, status", [
    ("reattach-policy", "alarm-test-publish-rest", "stale"), ("reattach-policy", "alarm-test-connects", "stale"),
    ("go-live-rule", "cost-alarms", None)])
def test_go_live_and_the_policy_wait_for_the_step_and_its_two_tests(twin: Rig, step: str, missing: str, status: Optional[str]) -> None:
    for later in ("go-live-certificate", "go-live-rule"):
        twin.go("teardown", later)
    set_status(twin, missing, status)
    since = len(twin.log())
    ran = twin.go("apply", step, expect=1)
    assert "refused: step-needs" in ran.err and missing in ran.err and twin.writes(since) == []
