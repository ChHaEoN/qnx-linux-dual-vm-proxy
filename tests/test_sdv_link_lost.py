"""The link-lost notice (twinctl's switch TWIN_LINK_LOST, the steps link-lost-rule and link-lost-alarms, the command update-alarms), and
the difference it stands on, an ended connection against a lost one, on the pinned local broker.

NO AWS CALL IS MADE HERE: the driver's tests use tests/test_sdv_cloud.py's rig and its stand-in for the CLI.
The rule's WHERE clause is judged by a small reader of this file's own, over the disconnect reasons AWS documents.

THE BROKER TESTS ARE OPT-IN: skipped unless SDV_CONNECTOR_BROKER=1, on POSIX with docker. Their one container has no network, no
published port and a name of its own; the clients run inside it. The watcher's own loop is tested with a docker of this file's, too.

Does not demonstrate: anything of the account (that the service sends the event as documented, how late, that the rules engine
reads the SQL as this file does, or that the metric carries these dimensions); that mosquitto's words are the service's.
"""
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, Iterator, List

import pytest

import test_sdv_cloud as tc
import test_sdv_cloud_fleet as fl
from test_sdv_cloud import Rig, built, rig, started, twin  # noqa: F401 -- that file's rig and fixtures, by name

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "sdv" / "showall"))
import twin_local as tl  # noqa: E402

TW = tc.TW
STEPS = ["link-lost-rule", "link-lost-alarms"]
RULE, ALARM, FAILED = tc.PREFIX + "_link_lost", tc.PREFIX + "-link-lost", tc.PREFIX + "-link-lost-failed"
SENDS = ("cloudwatch", "put-metric-alarm")
# every disconnectReason of the service's documentation ("Lifecycle events"), and whether it is a lost link here
REASONS = {"CLIENT_INITIATED_DISCONNECT": False, "DUPLICATE_CLIENTID": False, "API_INITIATED_DISCONNECT": False,
           "CONNECTION_LOST": True, "MQTT_KEEP_ALIVE_TIMEOUT": True, "AUTH_ERROR": True, "CLIENT_ERROR": True, "FORBIDDEN_ACCESS": True,
           "SERVER_ERROR": True, "SERVER_INITIATED_DISCONNECT": True, "THROTTLED": True, "WEBSOCKET_TTL_EXPIRATION": True,
           "CUSTOMAUTH_TTL_EXPIRATION": True}


def priced(rig: Rig, alarms: int, **counts: int) -> None:  # noqa: F811
    """The thresholds file derived for that many alarms, with other counts where they are given."""
    doc = tc.thresholds_doc(True)
    doc["design"]["alarms_priced"] = alarms
    doc["by_hand"] = True
    doc["thresholds"].update({k.replace("__", "."): v for k, v in counts.items()})
    (rig.inputs / "thresholds.json").write_text(json.dumps(doc), encoding="ascii")


def on(rig: Rig) -> Rig:  # noqa: F811
    rig.write_names(TWIN_LINK_LOST="1")
    priced(rig, 14)
    return rig


def admitted(rig: Rig) -> Rig:  # noqa: F811
    """The key given and the owner's part done: the rule role with the trust of its render."""
    on(rig).run("apply", "rule-role", expect=1)
    rig.owner_makes("rule-role")
    rig.run("apply", "rule-role", expect=0)
    return rig


def trust_of(rig: Rig) -> Any:  # noqa: F811
    return rig.account()["roles"][tc.ROLES["rule-role"]]["trust"]["Statement"][0]


def update(rig: Rig, expect: int = 0) -> tc.Ran:  # noqa: F811
    found = tc.HASH.search(rig.run("update-alarms", expect=3).out)
    assert found
    return rig.run("update-alarms", "--approve", "alarms:" + found.group(1), expect=expect)


def takes(sql: str, event: Dict[str, Any]) -> bool:
    """The WHERE clause over one event: terms joined by AND, each `name = false` or `name <> 'WORD'`, and no other form."""
    for term in sql.split(" WHERE ", 1)[1].split(" AND "):
        same = re.fullmatch(r"(\w+) = false", term)
        other = re.fullmatch(r"(\w+) <> '(\w+)'", term)
        assert same or other, term
        if same and event[same.group(1)] is not False:
            return False
        if other and event[other.group(1)] == other.group(2):
            return False
    return True


# ================================================================================================= the driver

@pytest.mark.parametrize("given", [{}, {"TWIN_LINK_LOST": "0"}], ids=["no-key", "zero"])
def test_without_the_key_every_render_and_output_is_as_before(given: Dict[str, str], built: Rig, tmp_path: Path) -> None:  # noqa: F811
    assert tc.renders_of(built, tmp_path / "renders", env=given) == tc.HELD_RENDERS["built"]
    if not given:
        assert tc.outputs_of(built, tmp_path / "outputs") == tc.HELD_OUTPUTS


def test_with_the_key_two_steps_stand_at_the_end_and_the_rule_roles_trust_alone_moves(twin: Rig, tmp_path: Path) -> None:  # noqa: F811
    priced(twin, 14)
    got = tc.renders_of(twin, tmp_path / "renders", env={"TWIN_LINK_LOST": "1"})
    held = tc.HELD_RENDERS["built"]
    assert {k for k in held if got[k] != held[k]} == {"rule-role"} and set(got) - set(held) == set(STEPS)
    assert [k for k in got if k != "other"][-2:] == STEPS
    twin.write_names(TWIN_LINK_LOST="1")
    twin.run("plan", "--no-cli", expect=0)
    old = trust_of(twin)
    new = twin.doc("rule-role", "rule-role-trust")["Statement"][0]
    arn = old["Condition"]["ArnLike"]["aws:SourceArn"]
    assert new["Condition"]["ArnLike"]["aws:SourceArn"] == [arn, arn.rsplit("/", 1)[0] + "/" + RULE]          # exact: no wildcard
    new["Condition"]["ArnLike"]["aws:SourceArn"] = arn
    assert new == old


def test_beside_the_fleet_the_two_steps_are_still_the_last(rig: Rig) -> None:  # noqa: F811
    fl.with_fleet(rig)
    rig.extra["TWIN_LINK_LOST"] = "1"
    priced(rig, 14)
    rig.run("plan", "--no-cli", expect=0)
    ids = [s["id"] for s in rig.plan() if s["kind"] != "update"]
    assert ids[-2:] == STEPS and "fleet-active-3" in ids
    # the fleet's cars are not watched: the rule hears of the twin's own thing alone
    assert not [x for x in fl.THINGS.values() if x in rig.doc("link-lost-rule", "link-lost-rule")["sql"]]


def test_the_key_needs_the_notice_topic_and_its_form(tmp_path: Path, rig: Rig) -> None:  # noqa: F811
    quiet = Rig(tmp_path / "quiet", notice=False)
    assert "refused: names-invalid: TWIN_LINK_LOST=1 needs TWIN_NOTICE=1" in on(quiet).run("plan", "--no-cli", expect=1).err
    rig.write_names(TWIN_LINK_LOST="yes")
    assert "refused: names-invalid: TWIN_LINK_LOST does not have the form" in rig.run("plan", "--no-cli", expect=1).err


@pytest.mark.parametrize("key, alarms, fits", [("0", 12, True), ("0", 14, False), ("1", 12, False), ("1", 13, False), ("1", 14, True)])
def test_the_thresholds_file_has_to_price_the_alarms_that_are_made(rig: Rig, key: str, alarms: int, fits: bool) -> None:  # noqa: F811
    rig.write_names(TWIN_LINK_LOST=key)
    priced(rig, alarms)
    ran = rig.run("apply", "alarms")
    assert ("thresholds-design:alarms_priced" in ran.err) is not fits


def change_trust(change: Any) -> Any:
    return lambda a: change(a["roles"][tc.ROLES["rule-role"]]["trust"]["Statement"][0])


@pytest.mark.parametrize("change", [
    lambda st: st["Condition"]["ArnLike"].update({"aws:SourceArn": st["Condition"]["ArnLike"]["aws:SourceArn"][0]}),
    lambda st: st["Condition"]["ArnLike"].update({"aws:SourceArn": [st["Condition"]["ArnLike"]["aws:SourceArn"][1] + "_2"]}),
    lambda st: st["Condition"]["StringEquals"].update({"aws:SourceAccount": "123456789012"}),
    lambda st: st["Condition"].update({"Bool": {"aws:SecureTransport": "false"}}),
    lambda st: st.update(Effect="Deny"),
    lambda st: st["Principal"].update(Service="firehose.amazonaws.com")],
    ids=["as-before", "another-rule", "another-account", "one-more-condition", "deny", "another-service"])
def test_the_rule_is_refused_while_the_role_as_read_does_not_admit_it(twin: Rig, change: Any) -> None:  # noqa: F811
    admitted(twin).edit(change_trust(change))
    since = len(twin.log())
    ran = twin.go("apply", "link-lost-rule", expect=1)
    assert "refused: rule-role-short" in ran.err and not twin.writes(since) and RULE not in twin.account()["rules"]


def test_the_owner_changes_the_role_first_and_status_says_so_until_then(twin: Rig) -> None:  # noqa: F811
    assert re.search(r"rule-role .*its trust policy is not the render", on(twin).run("status").out)
    assert "refused: rule-role-short" in twin.go("apply", "link-lost-rule", expect=1).err
    assert not re.search(r"rule-role .*its trust policy is not the render", admitted(twin).run("status", expect=0).out)
    twin.go("apply", "link-lost-rule")


def test_each_step_waits_for_what_it_stands_on(twin: Rig) -> None:  # noqa: F811
    ran = admitted(twin).go("apply", "link-lost-alarms", expect=1)
    assert "refused: step-needs: the step link-lost-rule is not recorded" in ran.err
    fl.mark(twin, "thing", "deleted")
    assert "refused: step-needs: the step thing is not recorded" in twin.go("apply", "link-lost-rule", expect=1).err


def test_its_whole_life_in_the_stand_in(twin: Rig) -> None:  # noqa: F811
    on(twin).run("plan", "--no-cli", expect=0)          # plan also holds the operator role's policy to the new calls
    admitted(twin)
    since = len(twin.log())
    twin.go("apply", "link-lost-rule")
    twin.go("apply", "link-lost-alarms")
    assert [c[:2] for c in twin.writes(since)] == [["iot", "create-topic-rule"], list(SENDS), list(SENDS)]
    a = twin.account()
    rule = a["rules"][RULE]
    assert rule["ruleDisabled"] is False and [list(x) for x in rule["actions"]] == [["firehose"]]
    # the role the rule writes with admits this very rule: without it the action is refused and nobody is told
    assert any(RULE == x.rsplit("/", 1)[1] for x in trust_of(twin)["Condition"]["ArnLike"]["aws:SourceArn"])
    assert rule["actions"][0]["firehose"]["roleArn"].endswith("/" + tc.ROLES["rule-role"])
    assert "FROM '$aws/events/presence/disconnected/%s' WHERE " % tc.THING in rule["sql"]
    assert not re.search(r"ipAddress|principal|sessionIdentifier|\*", rule["sql"])          # none of the event's identifiers is stored
    for name, metric in ((ALARM, "Success"), (FAILED, "Failure")):
        alarm = a["alarms"][name]
        assert (alarm["Namespace"], alarm["MetricName"], alarm["Statistic"], alarm["Threshold"]) == ("AWS/IoT", metric, "Sum", 1.0)
        assert alarm["Dimensions"] == [{"Name": "RuleName", "Value": RULE}, {"Name": "ActionType", "Value": "Firehose"}]
        assert alarm["TreatMissingData"] == "notBreaching"          # no car, no event, no data: OK through the night
        assert [x.rsplit(":", 1)[1] for x in alarm["AlarmActions"]] == [tc.PREFIX + "-notice"]          # never the breaker
    ran = twin.run("status", expect=0)
    for key in ("link-lost", "link-lost-failed"):
        assert re.search(r"alarm %s +INSUFFICIENT_DATA; actions enabled; targets: the notice topic\n" % key, ran.out)
    assert all(re.search(r"%s +row 20 +created +as rendered" % s, ran.out) for s in STEPS), ran.out
    # in ALARM: said on the alarm's own line, no difference of the step, and a restore is not held back by it
    twin.edit(lambda x: x["alarms"][ALARM].update(StateValue="ALARM"))
    ran = twin.run("status", expect=0)
    assert re.search(r"alarm link-lost +ALARM;", ran.out) and re.search(r"link-lost-alarms +row 20 +created +as rendered", ran.out)
    twin.run("restore", expect=0)
    twin.edit(lambda x: x["rules"][RULE].update(ruleDisabled=True))
    assert "it is disabled: no lost link is counted" in twin.run("status").out
    # the key taken out: the steps stay while they stand, and go alone
    twin.write_names()
    assert "refused: teardown-order" in twin.run("teardown", "link-lost-rule", expect=1).err
    twin.go("teardown", "link-lost-alarms")
    twin.go("teardown", "link-lost-rule")
    a = twin.account()
    assert RULE not in a["rules"] and not {ALARM, FAILED} & set(a["alarms"])
    priced(twin, 7)
    assert not [s for s in STEPS if s in twin.run("status").out]
    assert not tc.clean("".join(r.text for r in twin.said))


def test_a_rule_nobody_knows_is_seen_by_the_steps_own_verify_gone(twin: Rig) -> None:  # noqa: F811
    admitted(twin).go("apply", "link-lost-rule")
    twin.go("teardown", "link-lost-rule")
    # the telemetry rule still stands, and verify-gone counts every name the baseline lacks
    assert re.search(r"by name +link-lost-rule +not found\n +listing +rules +1 name", twin.run("verify-gone", "link-lost-rule", expect=1).out)
    twin.edit(lambda a: a["rules"].update({"a_stray_rule": dict(a["rules"][tc.PREFIX + "_telemetry"])}))
    assert re.search(r"listing +rules +2 name", twin.run("verify-gone", "link-lost-rule", expect=1).out)


def test_a_trip_leaves_the_rule_enabled_and_the_one_client_it_hears_of_cut(twin: Rig) -> None:  # noqa: F811
    admitted(twin).go("apply", "link-lost-rule")
    twin.run("trip", expect=0)
    a = twin.account()
    assert a["rules"][RULE]["ruleDisabled"] is False and a["rules"][tc.PREFIX + "_telemetry"]["ruleDisabled"] is True
    out = twin.run("status").out
    assert "traffic: the rule is DISABLED" in out and "traffic: the link-lost rule is enabled (a trip leaves it as it is)" in out
    # what closes the rule's path: its topic is the one client's, whose certificate is INACTIVE and holds no policy
    assert re.search(r"traffic: the certificate is INACTIVE; the policy is NOT attached", out)


# ================================================================================================= update-alarms

def test_the_alarms_take_a_new_files_numbers_in_place_and_nothing_else_moves(twin: Rig) -> None:  # noqa: F811
    admitted(twin).go("apply", "link-lost-rule")
    priced(twin, 14, IoT__PublishIn__Success=690)
    # the notice's own alarms wait: the ones that are priced with them come first
    assert "refused: alarms-not-rendered" in twin.go("apply", "link-lost-alarms", expect=1).err
    before, states = twin.account(), json.loads((twin.state / "state.json").read_text(encoding="utf-8"))["steps"]
    since = len(twin.log())
    assert "update-alarms: updated publish; read back" in update(twin).out
    calls = twin.writes(since)
    assert [tuple(c[:2]) for c in calls] == [SENDS] and tc.PREFIX + "-publish" in calls[0]
    after = twin.account()
    assert after["alarms"][tc.PREFIX + "-publish"].pop("Threshold") == 690 and before["alarms"][tc.PREFIX + "-publish"].pop("Threshold") == 700
    assert after == before          # its state and its targets, every other alarm and every other thing
    now = json.loads((twin.state / "state.json").read_text(encoding="utf-8"))["steps"]
    assert {k: v["status"] for k, v in now.items()} == {k: v["status"] for k, v in states.items()}          # nothing is taken back
    twin.run("status", expect=0)
    since = len(twin.log())
    assert "no threshold differed, nothing was sent" in update(twin).out and not twin.writes(since)
    twin.go("apply", "link-lost-alarms")


def test_row_19s_alarm_takes_its_number_with_the_five_while_it_stands(twin: Rig) -> None:  # noqa: F811
    readings = {"TWIN_RULE_COUNT_METRIC": "RulesExecuted", "TWIN_RULE_COUNT_DIMENSIONS": "RuleName=%s_telemetry" % tc.PREFIX,
                "TWIN_RULE_COUNT_READING": "per_execution"}
    name, old = tc.PREFIX + "-rule-count", tc.THRESHOLDS["IoT.RulesExecuted.per_execution"]
    twin.write_names(**readings)
    twin.run("plan", "--no-cli", expect=0)
    twin.go("apply", "rule-count-alarm")
    twin.write_names(TWIN_LINK_LOST="1", **readings)
    twin.run("apply", "rule-role", expect=1)
    twin.owner_makes("rule-role")
    twin.run("apply", "rule-role", expect=0)
    twin.go("apply", "link-lost-rule")
    priced(twin, 14, IoT__RulesExecuted__per_execution=old - 12)          # the five are as rendered: row 19's alone is not
    assert re.search(r"rule-count-alarm +row 19 .*DIFFERS", twin.run("status").out)
    refused = twin.go("apply", "link-lost-alarms", expect=1).err
    assert "refused: alarms-not-rendered" in refused and "rule-count-alarm: the alarm rule-count is not the render" in refused
    # its own refusals hold for it too, before any write
    for change, back, word in (({"StateValue": "ALARM"}, {"StateValue": "OK"}, "breaker-not-armed"),
                               ({"ActionsEnabled": False}, {"ActionsEnabled": True}, "alarm-differs")):
        twin.edit(lambda a, new=change: a["alarms"][name].update(new))
        since = len(twin.log())
        assert "refused: " + word in update(twin, expect=1).err and not twin.writes(since)
        twin.edit(lambda a, new=back: a["alarms"][name].update(new))
    before, since = twin.account(), len(twin.log())
    assert "update-alarms: updated rule-count; read back" in update(twin).out
    calls = twin.writes(since)
    assert [tuple(c[:2]) for c in calls] == [SENDS] and name in calls[0]          # and not its statement in the function's policy again
    after = twin.account()
    assert (before["alarms"][name].pop("Threshold"), after["alarms"][name].pop("Threshold")) == (old, old - 12) and after == before
    assert not re.search(r"alarms? .*DIFFERS", twin.run("status", expect=0).out)
    twin.go("apply", "link-lost-alarms")
    # one number of each: one approval, both sent
    priced(twin, 14, IoT__PublishIn__Success=690, IoT__RulesExecuted__per_execution=old - 20)
    assert "update-alarms: updated publish, rule-count; read back" in update(twin).out
    # with its keys taken out its number is not known: refused, and not left out in silence
    twin.write_names(TWIN_LINK_LOST="1")
    assert "refused: input-unset:" in twin.run("update-alarms", expect=1).err


@pytest.mark.parametrize("change, name", [
    (lambda a: a["alarms"].pop(tc.PREFIX + "-bytes"), "alarms-not-found"),
    (lambda a: a["alarms"][tc.PREFIX + "-bytes"].update(AlarmActions=[]), "alarm-differs"),
    (lambda a: a["alarms"][tc.PREFIX + "-bytes"].update(ActionsEnabled=False), "alarm-differs"),
    (lambda a: a["alarms"][tc.PREFIX + "-bytes"].update(TreatMissingData="missing"), "alarm-differs"),
    (lambda a: a["alarms"][tc.PREFIX + "-failure"].update(StateValue="ALARM"), "breaker-not-armed")])
def test_update_alarms_changes_a_threshold_and_nothing_else(twin: Rig, change: Any, name: str) -> None:  # noqa: F811
    priced(twin, 12, IoT__PublishIn__Success=690)
    twin.edit(change)
    since = len(twin.log())
    assert "refused: " + name in update(twin, expect=1).err and not twin.writes(since)


def test_an_update_that_fails_half_way_is_said_and_goes_on_from_there(twin: Rig, rig: Rig) -> None:  # noqa: F811
    assert "refused: alarms-not-made" in rig.run("update-alarms", expect=1).err
    priced(twin, 12, IoT__PublishIn__Success=690, Firehose__IncomingRecords=590)
    twin.edit(lambda a: a["faults"].append({"service": "cloudwatch", "op": "put-metric-alarm", "code": "ThrottlingException"}))
    assert "was not updated (ThrottlingException)" in update(twin, expect=1).err
    assert re.search(r"alarms +row 16 +unverified", twin.run("status").out)
    twin.edit(lambda a: a["faults"].clear())
    assert "read back, as rendered; recorded" in update(twin).out
    alarms = twin.account()["alarms"]
    assert (alarms[tc.PREFIX + "-publish"]["Threshold"], alarms[tc.PREFIX + "-records"]["Threshold"]) == (690, 590)
    assert "approval-spent" not in "".join(r.err for r in twin.said)


# ================================================================================================= the rule and the templates

@pytest.mark.parametrize("reason", sorted(REASONS))
def test_the_rule_takes_a_lost_link_and_not_a_drives_end(reason: str) -> None:
    event = {"clientInitiatedDisconnect": reason == "CLIENT_INITIATED_DISCONNECT", "disconnectReason": reason}
    assert takes(TW.link_lost_sql("example-thing"), event) is REASONS[reason]


@pytest.mark.parametrize("name, change", [
    ("link-lost-rule", lambda d: d.update(sql=d["sql"].replace("clientInitiatedDisconnect = false AND ", ""))),
    ("link-lost-rule", lambda d: d.update(ruleDisabled=True)),
    ("rule-role-trust", lambda d: d["Statement"][0]["Condition"]["ArnLike"].update({"aws:SourceArn": "@@RULE_ARN@@"})),
    ("rule-role-trust", lambda d: d["Statement"][0]["Condition"].pop("ArnLike")),
    ("alarms-link-lost", lambda d: d.pop()),
    ("alarms-link-lost", lambda d: d[1].update(MetricName="Success")),
    ("alarms-link-lost", lambda d: d[0].update(TreatMissingData="breaching")),
    ("alarms-link-lost", lambda d: d[0].update(Threshold=2)),
    ("alarms-link-lost", lambda d: d[0].update(AlarmActions="@@BREAKER_ACTIONS@@")),
    ("alarms-link-lost", lambda d: d[0]["Dimensions"][0].update(Value="@@RULE@@"))])
def test_a_changed_template_is_refused(rig: Rig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, change: Any) -> None:  # noqa: F811
    tc.tampered(monkeypatch, tmp_path, name, change)
    step = {"alarms-link-lost": "link-lost-alarms", "rule-role-trust": "rule-role"}.get(name, name)
    ran = on(rig).run("apply", step, expect=1)
    assert "refused: document-refused:" + name in ran.err


# ================================================================================================= the watcher's own loop

DOCKER = """#!/bin/sh
# a docker of this test's: the broker's log is the file log, and it runs while the file up is there
cd "$(dirname "$0")"
case $1 in
  inspect) [ -e up ] && echo true || echo false;;
  logs) tail -n +1 -f log & t=$!; trap 'kill $t' TERM; while [ -e up ]; do sleep 0.05; done; sleep 0.2; kill $t;;
  exec) exec sleep 600;;
esac
"""


@pytest.mark.skipif(os.name != "posix", reason="a shell script on PATH")
def test_the_twins_program_keeps_the_link_in_its_file_and_forgets_it_with_the_broker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake, work = tmp_path / "bin", tmp_path / "work"
    fake.mkdir()
    (work / "twin" / "in").mkdir(parents=True)
    (fake / "docker").write_text(DOCKER, encoding="ascii")
    (fake / "docker").chmod(0o755)
    (fake / "log").write_bytes(b"1767225600: mosquitto version 2.0.22 running\n")
    (fake / "up").touch()
    (work / "run.json").write_text(json.dumps({"broker": "b"}), encoding="utf-8")
    monkeypatch.setenv("PATH", "%s:%s" % (fake, os.environ["PATH"]))
    program = tl.Program(work)
    monkeypatch.setattr(program, "save", lambda: setattr(program, "dirty", False))
    seen: List[Any] = []

    def reaches(word: str) -> None:
        end = time.monotonic() + 30
        while (tl.read_json(work / "twin" / "link.json") or {}).get("link") != word:
            assert time.monotonic() < end, (word, tl.read_json(work / "twin" / "link.json"))
            time.sleep(0.05)

    def says(line: bytes, word: str) -> None:
        with open(fake / "log", "ab") as f:
            f.write(b"1767225600: " + line + b"\n")
        reaches(word)

    def drive() -> None:
        try:
            reaches("unknown")
            says(b"New client connected from ::1:1 as example-thing (p2, c1, k60, u'example-thing').", "online")
            says(b"Client \xff\xfe closed its connection.\n1767225600: Client example-thing closed its connection.", "lost")          # not UTF-8
            says(b"New client connected from ::1:2 as example-thing (p2, c1, k60, u'example-thing').", "online")
            (fake / "up").unlink()          # the broker stops: its last word is no word any more, however often its log is asked for
            reaches("unknown")
            time.sleep(2.5)
            reaches("unknown")
            seen.append(tl.read_json(work / "twin" / "link.json"))
        except BaseException as e:
            seen.append(e)
        finally:
            program.stop.set()

    before = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGINT)}
    threading.Thread(target=drive, daemon=True).start()
    try:
        assert program.run() == 0
    finally:
        for s, was in before.items():
            signal.signal(s, was)
    assert isinstance(seen[0], dict), seen[0]
    assert seen[0]["at"] - seen[0]["since"] >= 2 and time.time() - seen[0]["at"] < 30


# ================================================================================================= the pinned broker

PORT = "18931"          # inside a container that has no network
PIN = json.loads((tc.REPO / "sdv" / "stack" / "images.json").read_text(encoding="utf-8"))["test_only"]["eclipse-mosquitto"]
CONF = "persistence false\\nlog_dest stdout\\nlistener %s 127.0.0.1\\nallow_anonymous true\\n" % PORT


def docker(*argv: str) -> str:
    p = subprocess.run(["docker", *argv], capture_output=True, text=True, timeout=60, check=False)
    assert p.returncode == 0, p.stderr[-500:]
    return p.stdout + p.stderr


@pytest.fixture
def broker() -> Iterator[str]:
    if os.environ.get("SDV_CONNECTOR_BROKER") != "1" or os.name != "posix":
        pytest.skip("opt-in: SDV_CONNECTOR_BROKER=1, on POSIX with docker")
    cid = docker("run", "-d", "--pull", "never", "--name", "sdv-link-lost-test-%d" % os.getpid(), "--network", "none", "--entrypoint", "sh",
                 "%s@%s" % (PIN["repo"], PIN["index_digest"]), "-c",
                 'printf "%s" > /tmp/m.conf; exec /usr/sbin/mosquitto -c /tmp/m.conf' % CONF).split()[0]
    try:
        until(cid, lambda lines: any(line.endswith(" running") for line in lines))
        yield cid
    finally:
        docker("rm", "-f", "-v", cid)


def until(cid: str, ok: Any) -> List[str]:
    end = time.monotonic() + 40
    while True:
        lines = docker("logs", cid).splitlines()
        if ok(lines):
            return lines
        assert time.monotonic() < end, lines[-10:]
        time.sleep(0.2)


def links(lines: List[str]) -> List[str]:
    """The words of the log; the first is the broker's own start: unknown."""
    return [word for word in map(tl.link_of, lines) if word]


@pytest.mark.parametrize("how, says", [("INT", "ended"), ("KILL", "lost"), ("STOP", "lost")])
def test_the_broker_tells_a_goodbye_from_a_dead_client_and_a_silent_one(broker: str, how: str, says: str) -> None:
    docker("exec", "-d", broker, "sh", "-c", "echo $$ > /tmp/pid; exec mosquitto_sub -h 127.0.0.1 -p %s -i %s -k 5 -t x" % (PORT, tl.THING))
    until(broker, lambda lines: links(lines) == ["unknown", "online"])
    docker("exec", broker, "sh", "-c", "kill -%s $(cat /tmp/pid)" % how)
    until(broker, lambda lines: links(lines) == ["unknown", "online", says])


def test_the_local_twin_follows_the_brokers_log_and_writes_the_link_down(broker: str, tmp_path: Path) -> None:
    (tmp_path / "twin" / "in").mkdir(parents=True)
    (tmp_path / "run.json").write_text(json.dumps({"broker": broker}), encoding="utf-8")
    program = tl.Program(tmp_path)
    watch = threading.Thread(target=program.watch_link, daemon=True)
    watch.start()

    def drive(how: str, says: str) -> None:
        docker("exec", "-d", broker, "sh", "-c", "echo $$ > /tmp/pid; exec mosquitto_sub -h 127.0.0.1 -p %s -i %s -k 5 -t x" % (PORT, tl.THING))
        reaches("online")
        docker("exec", broker, "sh", "-c", "kill -%s $(cat /tmp/pid)" % how)
        reaches(says)
        program.write_link()
        assert json.loads((tmp_path / "twin" / "link.json").read_text(encoding="utf-8"))["link"] == says

    def reaches(word: str) -> None:
        end = time.monotonic() + 40
        while program.link != word:
            assert time.monotonic() < end, (word, program.link)
            time.sleep(0.1)

    try:
        drive("KILL", "lost")
        drive("INT", "ended")          # and online again in between
    finally:
        program.stop.set()
        assert program.logs is not None
        program.logs.terminate()
        watch.join(20)
    assert not watch.is_alive()
