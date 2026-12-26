"""The connector with its orders in the `wish` shadow (sdv/connector/wish.py, SDV_TWIN_ORDERS=wish), on fakes.

With `wish` nothing in `config` is an order: whatever stands in `config` desired changes nothing, while the same orders in
`wish` are taken as before. No message of the connector holds a desired part; a decided wish is acknowledged by its stamp
and is not handed to the agent again, also after a new start that knows nothing. A get is a pair: one half alone decides
nothing. The control runs the same with the orders in `config`.

Does not demonstrate: the shadow service (the tests' fake shadow is our reading of its documentation), its policy (the
grants are held in test_sdv_cloud_wish.py), or the agent.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

import pytest

import test_sdv_cockpit_link as CL
import test_sdv_connector as TC

frozen, gate, twin = TC.frozen, TC.gate, TC.twin

WISH = TC.SHADOW_PREFIX + "wish/"
NOT_THERE = json.dumps({"code": 404, "message": "No shadow exists"}).encode("ascii")
BUSY = json.dumps({"code": 429, "message": "Too Many Requests"}).encode("ascii")


def published(rig: TC.Rig) -> List[Dict[str, Any]]:
    return [json.loads(p.payload) for p in rig.fake.published if p.payload]


def keys_handed(rig: TC.Rig) -> Dict[str, Any]:
    doc = CL.desired_doc(rig)
    return {} if doc is None else {k: e["desired"] for k, e in doc["keys"].items()}


def test_the_topics_the_wish_shadow_adds_let_the_device_read_it_and_not_write_it(twin):
    old, t = twin.topics.Topics(TC.THING, TC.RULE), twin.topics.Topics(TC.THING, TC.RULE, wish=True)
    base = "$aws/things/%s/shadow/name/wish" % TC.THING
    assert t.wish_publish == (base + "/get",)
    assert t.wish_subscribe == (base + "/get/accepted", base + "/get/rejected", base + "/update/delta")
    assert set(t.publish) == set(old.publish) | {base + "/get"}
    assert set(t.subscribe) == (set(old.subscribe) - {old.config_update_delta}) | set(t.wish_subscribe)
    # the finding's own rule: no shadow the device may update is one whose desired part the connector acts on
    written = {topic[:-len("/update")] for topic in t.publish if topic.endswith("/update")}
    heard = {topic[:-len("/update/delta")] for topic in t.subscribe if topic.endswith("/update/delta")}
    assert heard == {base} and not written & heard
    assert {topic[:-len("/update")] for topic in old.publish if topic.endswith("/update")} & {old.config_update_delta[:-len("/update/delta")]}


ORDERS = {"rate_hz": 10, "paths": [], "image_id": TC.IMAGE_ID, "scenario": TC.SCENARIO, CL.UNIT: 0x30}


@pytest.mark.parametrize("wish", (False, True))
def test_orders_in_config_are_taken_from_config_and_are_none_with_wish(twin, frozen, tmp_path, wish):
    rig = CL.ck_rig(twin, frozen, tmp_path, downlink=True, report=CL.REPORT, wish=wish)
    rig.shadow.cloud("config", ORDERS)                    # standing at the start: the get's answer holds it
    rig.start().run(5)
    rig.shadow.cloud("config", dict(ORDERS, **{CL.FUEL: 0x41}))          # and written while it runs
    rig.run(5)
    spooled = (rig.spool / "desired.json").exists() or any(p.is_file() and TC.SCENARIO in p.read_text("ascii") for p in rig.spool.iterdir())
    if wish:
        assert rig.conn.rate_hz == 1 and rig.conn.effective == tuple(frozen.PATHS)
        assert not spooled and rig.conn.counters["spool_written"] == 0 and keys_handed(rig) == {}
    else:
        assert rig.conn.rate_hz == 10 and rig.conn.effective == () and spooled
        assert keys_handed(rig) == {CL.UNIT: 0x30, CL.FUEL: 0x41}


def mark(twin: Any, key: str, stamp: int, value: Any) -> str:
    """What the connector reports of a decided wish: its stamp and its value's digest."""
    return twin.connector.cockpit.decided_mark(twin.connector.cockpit.wish(key, {"desired_ts": stamp, "desired": value}))


def test_orders_in_the_wish_shadow_are_taken_from_the_get_and_from_a_delta(twin, frozen, tmp_path):
    rig = CL.ck_rig(twin, frozen, tmp_path, downlink=True, report=CL.REPORT, wish=True)
    rig.shadow.cloud("wish", {"rate_hz": 10, CL.UNIT: 0x30})
    rig.start().run(3)
    assert rig.conn.rate_hz == 10 and keys_handed(rig) == {CL.UNIT: 0x30}
    e = CL.desired_doc(rig)["keys"][CL.UNIT]
    assert e["desired_ts"] == rig.shadow.docs["wish"]["stamps"]["desired"][CL.UNIT]
    rig.shadow.cloud("wish", {"image_id": TC.IMAGE_ID, CL.FUEL: 0x41, "rate_hz": 1})
    rig.run(3)
    assert rig.conn.rate_hz == 1 and rig.conn.counters["spool_written"] == 1
    assert keys_handed(rig) == {CL.UNIT: 0x30, CL.FUEL: 0x41}
    assert rig.log("start")[0]["orders"] == "wish"
    rig.stop()
    assert rig.conn.uplink.counters.get("refused_topic") is None


def test_a_decided_wish_is_acknowledged_by_its_stamp_and_never_handed_again(twin, frozen, tmp_path):
    rig = CL.mk(twin, frozen, tmp_path, "one", downlink=True, report=CL.REPORT, wish=True)
    rig.shadow.cloud("wish", {CL.UNIT: 0x30, CL.FUEL: 0x41})
    rig.start().run(3)
    stamp = rig.shadow.docs["wish"]["stamps"]["desired"][CL.UNIT]
    CL.outcome_file(rig, {CL.UNIT: (stamp, "superseded_local")})
    rig.run(200)
    acked = [u["reported"] for u in CL.updates(rig) if "cockpit_decided" in u["reported"]]
    assert [(u["cockpit_decided"], u["cockpit_last"]) for u in acked] == [
        ({CL.UNIT: mark(twin, CL.UNIT, stamp, 0x30)}, {CL.UNIT: "superseded_local"})]
    assert all(set(doc.get("state", {})) <= {"reported"} for doc in published(rig))
    assert rig.shadow.docs["wish"]["desired"] == {CL.UNIT: 0x30, CL.FUEL: 0x41}          # it stands until the operator clears it
    # another order: its delta names the decided wish again
    rig.shadow.cloud("wish", {"rate_hz": 10})
    rig.run(3)
    assert rig.conn.counters["cockpit_cleared"] == 1

    # a new process and an agent that lost its record: the wish is not handed again, the other one is
    after = CL.mk(twin, frozen, tmp_path, "two", downlink=True, report=CL.REPORT, wish=True)
    after.shadow.docs, after.shadow.now_s = rig.shadow.docs, rig.shadow.now_s
    after.start().run(3)
    assert keys_handed(after) == {CL.FUEL: 0x41}
    after.shadow.cloud("wish", {CL.UNIT: 0x31})          # a new wish of the same key
    after.run(3)
    assert keys_handed(after) == {CL.FUEL: 0x41, CL.UNIT: 0x31}
    after.shadow.cloud("wish", {CL.UNIT: None, CL.FUEL: None})          # withdrawn by the operator: gone with the next answer
    after.conn._on_resumed()
    after.run(3)
    assert keys_handed(after) == {}


@pytest.mark.parametrize("key, first, second", ((CL.UNIT, 0x30, 0x31), (CL.TEMP_L, 21, 22)))
def test_a_delta_that_repeats_a_decided_wish_is_no_new_one_and_another_value_of_the_same_second_is(
        twin, frozen, tmp_path, key, first, second):
    """Decided and reported, with no answer since that shows it. A temperature is written as a whole number here and is kept
    as a float in the view: the same wish all the same."""
    rig = CL.ck_rig(twin, frozen, tmp_path, downlink=True, report=CL.REPORT, wish=True)
    rig.shadow.cloud("wish", {key: first})
    rig.start().run(3)
    stamp = rig.shadow.docs["wish"]["stamps"]["desired"][key]
    CL.outcome_file(rig, {key: (stamp, "applied")})
    CL.run_until(rig, lambda: rig.conn.counters["cockpit_cleared"] == 1)
    (gone,) = rig.conn._ck_cleared
    assert gone == twin.cockpit.wish_of(key, stamp, first) and gone[:2] == (key, stamp)
    t, join = rig.conn.topics, rig.conn._join
    version = rig.shadow.docs["wish"]["version"] if "version" in rig.shadow.docs["wish"] else 9

    def left(value: Any) -> Dict[str, Any]:
        delta = {"state": {key: value}, "metadata": {key: {"timestamp": stamp}}, "version": version, "timestamp": stamp}
        ((_topic, body),) = join.take(t.wish_update_delta, json.dumps(delta).encode("ascii"))
        return json.loads(body)["state"]

    assert left(first) == {} and left(second) == {key: second}


@pytest.mark.parametrize("restart", (False, True))
def test_a_second_value_of_the_second_a_decided_one_was_written_in_is_handed_over(twin, frozen, tmp_path, restart):
    """The service stamps in whole seconds. The second value is written after the first was decided; the car meets it in a delta,
    or in a new process's first answer."""
    rig = CL.mk(twin, frozen, tmp_path, "one", downlink=True, report=CL.REPORT, wish=True)
    rig.shadow.cloud("wish", {CL.UNIT: 0x30})
    rig.start().run(3)
    wish = rig.shadow.docs["wish"]
    stamp = wish["stamps"]["desired"][CL.UNIT]
    CL.outcome_file(rig, {CL.UNIT: (stamp, "applied")})
    CL.run_until(rig, lambda: rig.conn.counters["cockpit_cleared"] == 1)
    assert rig.shadow.docs["config"]["reported"]["cockpit_decided"] == {CL.UNIT: mark(twin, CL.UNIT, stamp, 0x30)}
    if restart:
        now = rig.shadow.now_s
        wish["desired"][CL.UNIT] = 0x31                              # the same key, the same stamp
        wish["version"] += 1
        after = CL.mk(twin, frozen, tmp_path, "two", downlink=True, report=CL.REPORT, wish=True)
        after.shadow.docs, after.shadow.now_s = rig.shadow.docs, now
        rig = after.start().run(3)
    else:
        rig.shadow.now_s = stamp - 1                                 # which the write counts up
        rig.shadow.cloud("wish", {CL.UNIT: 0x31})
        assert wish["stamps"]["desired"][CL.UNIT] == stamp
        rig.run(3)
    assert keys_handed(rig) == {CL.UNIT: 0x31}


def test_a_mark_that_is_no_mark_of_this_wish_marks_nothing(twin, frozen, tmp_path):
    stamp = None
    for name, form in (("a", "stamp"), ("b", "other"), ("c", "text"), ("d", "right")):
        rig = CL.mk(twin, frozen, tmp_path, name, downlink=True, report=CL.REPORT, wish=True)
        rig.shadow.cloud("wish", {CL.UNIT: 0x30})
        stamp = rig.shadow.docs["wish"]["stamps"]["desired"][CL.UNIT]
        right = mark(twin, CL.UNIT, stamp, 0x30)
        said = {"stamp": stamp, "other": mark(twin, CL.UNIT, stamp, 0x31), "text": right[:-1], "right": right}[form]
        rig.shadow._update("config", json.dumps({"state": {"reported": {"cockpit_decided": {CL.UNIT: said}}}}).encode("ascii"))
        rig.start().run(3)
        assert keys_handed(rig) == ({} if form == "right" else {CL.UNIT: 0x30}), form


def test_an_open_wish_asks_for_the_wish_shadow_alone_and_a_new_connection_for_the_pair(twin, frozen, tmp_path):
    rig = CL.ck_rig(twin, frozen, tmp_path, downlink=True, report=CL.REPORT, wish=True)
    rig.shadow.cloud("wish", {CL.UNIT: 0x30})
    rig.start().run(3)
    pairs = len(rig.at(TC.CONFIG_GET))
    asked = len(rig.at(WISH + "get"))
    rig.run(twin.limits.WISH_REASK_S + 5)
    assert (len(rig.at(TC.CONFIG_GET)), len(rig.at(WISH + "get"))) == (pairs, asked + 1)
    # the answer to `wish` alone brings an order that has no delta, and takes nothing for reported
    rig.shadow.docs["wish"]["desired"][CL.FUEL] = 0x41
    rig.shadow.docs["wish"]["stamps"]["desired"][CL.FUEL] = rig.shadow.now_s
    rig.shadow.docs["wish"]["version"] += 1
    rig.run(twin.limits.WISH_REASK_S + 5)
    assert keys_handed(rig) == {CL.UNIT: 0x30, CL.FUEL: 0x41} and len(rig.at(TC.CONFIG_GET)) == pairs
    assert CL.desired_doc(rig)["keys"][CL.UNIT]["desired"] == 0x30
    rig.conn._on_resumed()
    rig.run(3)
    assert len(rig.at(TC.CONFIG_GET)) == pairs + 1 and len(rig.at(WISH + "get")) == asked + 3


def test_a_pair_is_not_begun_with_one_place_left_in_the_hour(twin, frozen, tmp_path):
    rig = CL.ck_rig(twin, frozen, tmp_path, downlink=True, report=CL.REPORT, wish=True)
    rig.start().run(3)
    sent = rig.conn.uplink._sent["get"]
    while rig.conn.uplink.get_room() > 1:
        sent.append(rig.clock.monotonic())
    before = len(rig.at(WISH + "get")), len(rig.at(TC.CONFIG_GET))
    rig.conn._on_resumed()
    rig.run(400)
    assert (len(rig.at(WISH + "get")), len(rig.at(TC.CONFIG_GET))) == before
    rig.run(3300)
    assert len(rig.at(WISH + "get")) == before[0] + 1 and len(rig.at(TC.CONFIG_GET)) == before[1] + 1


def test_an_open_wish_leaves_the_hours_last_places_to_a_new_connection(twin, frozen, tmp_path):
    rig = CL.ck_rig(twin, frozen, tmp_path, downlink=True, report=CL.REPORT, wish=True)
    rig.shadow.cloud("wish", {CL.UNIT: 0x30})
    rig.start().run(3)
    sent = rig.conn.uplink._sent["get"]
    while rig.conn.uplink.get_room() > twin.limits.GET_KEPT:
        sent.append(rig.clock.monotonic())
    before = len(rig.at(WISH + "get")), len(rig.at(TC.CONFIG_GET))
    rig.run(twin.limits.WISH_REASK_S + 5)
    assert (len(rig.at(WISH + "get")), len(rig.at(TC.CONFIG_GET))) == before
    rig.conn._on_resumed()
    rig.run(3)
    assert (len(rig.at(WISH + "get")), len(rig.at(TC.CONFIG_GET))) == (before[0] + 1, before[1] + 1)


def test_the_answer_to_an_open_wishs_get_sends_no_setting_up_again(twin, frozen, tmp_path):
    rig = CL.ck_rig(twin, frozen, tmp_path, downlink=True, report=CL.REPORT, wish=True)
    rig.shadow.cloud("wish", {CL.UNIT: 0x30})
    rig.start().run(3)
    CL.put(rig.rdir, dict(CL.REPORT, **{CL.DISTANCE: 0x23}))          # changed in the car after the pair's answer
    CL.run_until(rig, lambda: any(part.get(CL.DISTANCE) == 0x23 for part in CL.sent(rig)))
    parts, asked = len(CL.carrying(rig)), len(rig.at(WISH + "get"))
    rig.run(twin.limits.WISH_REASK_S + 90)
    assert len(rig.at(WISH + "get")) == asked + 1 and len(CL.carrying(rig)) == parts


def test_a_rejected_acknowledgement_goes_again(twin, frozen, tmp_path):
    rig = CL.ck_rig(twin, frozen, tmp_path, downlink=True, report=CL.REPORT, wish=True)
    rig.shadow.cloud("wish", {CL.UNIT: 0x30})
    rig.start().run(3)
    CL.outcome_file(rig, {CL.UNIT: (rig.shadow.docs["wish"]["stamps"]["desired"][CL.UNIT], "applied")})
    CL.run_until(rig, lambda: rig.conn.counters["cockpit_cleared"] == 1)
    rig.fake.deliver(TC.SHADOW_PREFIX + "config/update/rejected", BUSY)
    CL.run_until(rig, lambda: rig.conn.counters["cockpit_cleared"] == 2)


def test_no_shadow_at_all_means_the_defaults_and_a_first_report(twin, frozen, tmp_path):
    rig = CL.ck_rig(twin, frozen, tmp_path, downlink=True, report=CL.REPORT, wish=True).start().run(3)
    assert [g["outcome"] for g in rig.log("config-get")] == ["accepted"] and rig.now() < 4
    assert rig.conn.rate_hz == 1 and rig.reports() and rig.reports()[0]["rate_hz"] == 1
    rig.shadow.cloud("wish", {CL.UNIT: 0x30})          # the shadow made later: its delta is taken
    rig.run(3)
    assert keys_handed(rig) == {CL.UNIT: 0x30}


def test_a_spool_record_from_config_is_gone_after_the_change_over_and_an_order_of_wish_is_written_again(twin, frozen, tmp_path):
    old = CL.mk(twin, frozen, tmp_path, "old", downlink=True, report=CL.REPORT)
    old.shadow.cloud("config", {"image_id": TC.IMAGE_ID, "scenario": TC.SCENARIO})
    old.start().run(5)
    old.stop()
    left = (old.spool / "desired.json").read_bytes()
    assert json.loads(left) == {"image_id": TC.IMAGE_ID, "scenario": TC.SCENARIO}

    def after(name: str, wish: bool, orders: Dict[str, Any]) -> TC.Rig:
        rig = CL.mk(twin, frozen, tmp_path, name, downlink=True, report=CL.REPORT, wish=wish)
        (rig.spool / "desired.json").write_bytes(left)
        rig.shadow.cloud("wish", orders)
        connect = rig.fake.connect

        def seen(*args: Any) -> None:
            assert (rig.spool / "desired.json").exists() is not wish          # gone before anything is opened
            connect(*args)

        rig.fake.connect = seen
        return rig.start().run(400)

    assert (after("as-before", False, {}).spool / "desired.json").read_bytes() == left
    assert not (after("changed", True, {"rate_hz": 1}).spool / "desired.json").exists()
    again = after("given-again", True, {"image_id": TC.IMAGE_ID})
    assert json.loads((again.spool / "desired.json").read_bytes()) == {"image_id": TC.IMAGE_ID, "scenario": None}


def test_a_start_that_comes_too_soon_removes_the_spool_record_all_the_same(twin, frozen, tmp_path):
    first = CL.mk(twin, frozen, tmp_path, "one", downlink=True, report=CL.REPORT)
    first.shadow.cloud("config", {"image_id": TC.IMAGE_ID})
    first.start().run(5)
    assert (first.spool / "desired.json").exists()
    soon = CL.mk(twin, frozen, tmp_path, "two", downlink=True, report=CL.REPORT, wish=True)
    for name in ("desired.json", "started.json"):
        (soon.spool / name).write_bytes((first.spool / name).read_bytes())
    assert soon.conn.run() == 4 and not soon.fake.published
    assert not (soon.spool / "desired.json").exists()


def test_a_spool_record_that_cannot_be_removed_ends_the_start(twin, frozen, tmp_path):
    rig = CL.ck_rig(twin, frozen, tmp_path, downlink=True, report=CL.REPORT, wish=True)
    (rig.spool / "desired.json").mkdir()
    assert rig.conn.run() == 3
    assert rig.log("error") and not rig.fake.published


def test_the_report_says_who_reads_wish_and_a_connector_set_back_takes_it_out(twin, frozen, tmp_path):
    rig = CL.mk(twin, frozen, tmp_path, "one", downlink=True, report=CL.REPORT, wish=True).start().run(200)
    assert rig.reports() and all(r["orders"] == "wish" for r in rig.reports())
    back = CL.mk(twin, frozen, tmp_path, "two", downlink=True, report=CL.REPORT)
    back.shadow.docs, back.shadow.now_s = rig.shadow.docs, rig.shadow.now_s
    back.start().run(200)
    assert back.reports()[0]["orders"] is None and "orders" not in back.shadow.docs["config"]["reported"]
    fresh = CL.mk(twin, frozen, tmp_path, "three", downlink=True, report=CL.REPORT).start().run(200)
    assert fresh.reports() and not any("orders" in r for r in fresh.reports())


def test_a_mark_taken_away_with_the_devices_key_gives_the_running_connector_nothing(twin, frozen, tmp_path):
    rig = CL.mk(twin, frozen, tmp_path, "one", downlink=True, report=CL.REPORT, wish=True)
    rig.shadow.cloud("wish", {CL.UNIT: 0x30})
    rig.start().run(3)
    stamp = rig.shadow.docs["wish"]["stamps"]["desired"][CL.UNIT]
    CL.outcome_file(rig, {CL.UNIT: (stamp, "applied")})
    CL.run_until(rig, lambda: rig.conn.counters["cockpit_cleared"] == 1)
    for forged in (None, {CL.UNIT: 2 ** 62}):                    # taken away; and another stamp in its place
        rig.shadow._update("config", json.dumps({"state": {"reported": {"cockpit_decided": forged}}}).encode("ascii"))
        rig.conn._on_resumed()
        rig.run(400)                                             # past the shadow window: the pair went and was answered
        assert CL.desired_doc(rig) is not None and keys_handed(rig) == {}
    rig.shadow.cloud("wish", {"rate_hz": 10})                    # a delta names the wish again
    rig.run(3)
    assert rig.conn.rate_hz == 10 and keys_handed(rig) == {}
    # what is left: a new process whose agent has no record is handed the wish the operator gave, and nothing else
    rig.shadow._update("config", json.dumps({"state": {"reported": {"cockpit_decided": None}}}).encode("ascii"))
    after = CL.mk(twin, frozen, tmp_path, "two", downlink=True, report=CL.REPORT, wish=True)
    after.shadow.docs, after.shadow.now_s = rig.shadow.docs, rig.shadow.now_s
    after.start().run(3)
    assert keys_handed(after) == {CL.UNIT: 0x30}
    after.shadow.cloud("wish", {CL.UNIT: None})                  # cleared by the operator: it cannot come back
    after.conn._on_resumed()
    after.run(3)
    assert keys_handed(after) == {}


def test_a_mark_the_service_refused_is_reported_again(twin, frozen, tmp_path):
    rig = CL.mk(twin, frozen, tmp_path, "one", downlink=True, report=CL.REPORT, wish=True)
    rig.shadow.cloud("wish", {CL.UNIT: 0x30})
    rig.start().run(3)
    stamp = rig.shadow.docs["wish"]["stamps"]["desired"][CL.UNIT]
    CL.outcome_file(rig, {CL.UNIT: (stamp, "applied")})
    CL.run_until(rig, lambda: rig.conn.counters["cockpit_cleared"] == 1)
    rig.shadow.docs["config"]["reported"].pop("cockpit_decided")          # refused: the shadow never took it
    rig.fake.deliver(rig.topics.config_update_rejected, BUSY)
    rig.run(1)
    rig.conn._on_resumed()
    CL.run_until(rig, lambda: rig.conn.counters["cockpit_cleared"] == 2)
    assert rig.shadow.docs["config"]["reported"]["cockpit_decided"] == {CL.UNIT: mark(twin, CL.UNIT, stamp, 0x30)}


@pytest.mark.parametrize("taken", (False, True))
def test_a_new_connection_joins_nothing_of_the_old_one(twin, frozen, tmp_path, taken):
    """One half of the old connection's pair, waiting in the inbox or already taken; the new connection's other half comes."""
    rig = CL.ck_rig(twin, frozen, tmp_path, downlink=True, report=CL.REPORT, wish=True).start().run(3)
    rig.shadow._get = lambda name: None                          # from here on the service answers nothing by itself
    rig.conn._on_message(rig.topics.wish_get_accepted, _answer(1, {"rate_hz": 10}))
    if taken:
        rig.run(1)
    rig.conn._on_resumed()
    rig.run(1)
    rig.conn._on_message(rig.topics.config_get_accepted, _answer(1))
    rig.run(1)
    assert rig.conn.rate_hz == 1
    rig.conn._on_message(rig.topics.wish_get_accepted, _answer(1, {"rate_hz": 10}))          # the new connection's own
    rig.run(1)
    assert rig.conn.rate_hz == 10


def test_a_wish_shadow_made_anew_is_obeyed_after_a_new_connection_though_its_versions_start_low(twin, frozen, tmp_path):
    """What the old connection saw of the versions is forgotten with it."""
    rig = CL.ck_rig(twin, frozen, tmp_path, downlink=True, report=CL.REPORT, wish=True).start().run(3)
    rig.shadow._get = lambda name: None                          # the answers of this test are given by hand
    rig.conn._on_message(rig.topics.wish_update_delta, json.dumps({"state": {"rate_hz": 10}, "version": 500, "timestamp": 60}).encode("ascii"))
    rig.run(1)
    assert rig.conn.rate_hz == 10
    rig.conn._on_resumed()                                       # the shadow was deleted meanwhile
    rig.run(1)
    rig.conn._on_message(rig.topics.wish_get_rejected, NOT_THERE)
    rig.conn._on_message(rig.topics.config_get_accepted, _answer(9))
    rig.run(1)
    assert rig.conn.rate_hz == 1
    rig.conn._on_message(rig.topics.wish_update_delta, json.dumps({"state": {"rate_hz": 10}, "version": 1, "timestamp": 70}).encode("ascii"))
    rig.run(1)
    assert rig.conn.rate_hz == 10


def test_a_pair_whose_second_get_failed_goes_on_with_it_and_begins_anew_on_a_new_connection(twin, frozen, tmp_path):
    def cut(name: str) -> TC.Rig:
        rig = CL.mk(twin, frozen, tmp_path, name, downlink=True, report=CL.REPORT, wish=True)
        rig.shadow.cloud("wish", {"rate_hz": 10})
        send = rig.fake.publish
        failed: List[str] = []

        def publish(topic: str, payload: bytes, qos: int = 1) -> None:
            if topic == TC.CONFIG_GET and not failed:
                failed.append(topic)
                raise twin.uplink.UplinkError("lost")
            send(topic, payload, qos)

        rig.fake.publish = publish
        rig.start()
        assert failed and len(rig.at(WISH + "get")) == 1 and not rig.at(TC.CONFIG_GET)
        return rig

    rig = cut("same")
    CL.run_until(rig, lambda: rig.conn.rate_hz == 10)
    assert len(rig.at(WISH + "get")) == len(rig.at(TC.CONFIG_GET)) == 1          # the first half is not asked twice
    rig = cut("new")
    rig.conn._on_resumed()
    CL.run_until(rig, lambda: rig.conn.rate_hz == 10)
    assert len(rig.at(WISH + "get")) == 2 and len(rig.at(TC.CONFIG_GET)) == 1    # a whole pair for the new connection


@pytest.mark.parametrize("lost", ("wish", "config"))
def test_one_half_of_the_pair_decides_nothing_and_the_pair_is_asked_again(twin, frozen, tmp_path, lost):
    rig = CL.ck_rig(twin, frozen, tmp_path, downlink=True, report=CL.REPORT, wish=True)
    rig.shadow.cloud("wish", {"rate_hz": 10, CL.UNIT: 0x30})
    answer = rig.shadow._get
    dropped: List[str] = []

    def once_lost(name: str) -> None:
        if name == lost and not dropped:
            dropped.append(name)
        else:
            answer(name)

    rig.shadow._get = once_lost
    rig.start().run(4)
    assert rig.conn.rate_hz == 1 and CL.desired_doc(rig) is None and not rig.at(TC.CONFIG_UPDATE)
    rig.run(10)
    assert dropped == [lost] and rig.conn.rate_hz == 10 and keys_handed(rig) == {CL.UNIT: 0x30}
    pairs = len(rig.at(WISH + "get"))
    assert pairs == len(rig.at(TC.CONFIG_GET)) and pairs == gets_after_a_lost_answer(twin, frozen, tmp_path)


def gets_after_a_lost_answer(twin: Any, frozen: Any, tmp_path: Path) -> int:
    """How many gets a connector with its orders in `config` sends in the same case: the rule for asking again is one."""
    rig = CL.mk(twin, frozen, tmp_path, "as-before", downlink=True, report=CL.REPORT)
    rig.shadow.cloud("config", {"rate_hz": 10, CL.UNIT: 0x30})
    answer = rig.shadow._get
    dropped: List[str] = []
    rig.shadow._get = lambda name: answer(name) if dropped else dropped.append(name)
    rig.start().run(14)
    return len(rig.at(TC.CONFIG_GET))


def test_the_window_holds_and_a_normal_start_waits_for_nothing(twin, frozen, tmp_path):
    rig = CL.ck_rig(twin, frozen, tmp_path, downlink=True, report=CL.REPORT, wish=True).start().run(900)
    times = sorted(p.t for p in rig.fake.published if p.topic != TC.TELEMETRY_TOPIC)
    assert all(len([t for t in times if s <= t <= s + 300]) <= 10 for s in times)
    assert rig.conn.counters["refused_get"] == rig.conn.counters["refused_vss"] == rig.conn.counters["refused_config"] == 0


def test_a_wish_taken_back_leaves_the_agents_file_with_the_next_pair(twin, frozen, tmp_path):
    rig = CL.ck_rig(twin, frozen, tmp_path, downlink=True, report=CL.REPORT, wish=True)
    rig.shadow.cloud("wish", {CL.UNIT: 0x30})
    rig.start().run(3)
    rig.shadow.cloud("wish", {CL.UNIT: None})
    rig.run(3)
    assert keys_handed(rig) == {CL.UNIT: 0x30}             # no delta says so
    rig.run(twin.limits.WISH_REASK_S)
    assert keys_handed(rig) == {}


def test_the_pairs_of_an_open_wish_stay_in_the_window_beside_a_document_a_minute(twin, frozen, tmp_path):
    rig = CL.ck_rig(twin, frozen, tmp_path, downlink=True, report=CL.REPORT, wish=True)
    rig.shadow.cloud("wish", {CL.UNIT: 0x30})
    rig.start().run(1800, TC._moving)
    limits = twin.limits
    wishes, halves, docs = rig.times(WISH + "get"), rig.times(TC.CONFIG_GET), rig.times(TC.VSS_UPDATE)
    assert len(halves) == 2 and all(0 <= b - a < 2 for a, b in zip(wishes, halves))          # the start's pair and its repeat
    longest = max(b - a for a, b in zip(wishes, wishes[1:]))
    assert limits.WISH_REASK_S - 1 <= longest <= limits.WISH_REASK_S + limits.SHADOW_WAIT_MAX_S + 2 and len(wishes) == 4
    assert max(b - a for a, b in zip(docs, docs[1:])) <= 60 + limits.SHADOW_WAIT_MAX_S + 2
    assert TC.most_in_a_closed_window([p.t for p in rig.fake.published if p.topic != TC.TELEMETRY_TOPIC]) <= 10
    assert keys_handed(rig) == {CL.UNIT: 0x30}             # confirmed often enough to stay with the agent


# ============================================================ the join alone

def _answer(version: int, desired: Dict[str, Any] = {}, reported: Dict[str, Any] = {}, stamp: int = 50) -> bytes:  # noqa: B006
    return json.dumps({"state": {"desired": desired, "reported": reported}, "version": version, "timestamp": 60,
                       "metadata": {"desired": {k: {"timestamp": stamp} for k in desired},
                                    "reported": {k: {"timestamp": 40} for k in reported}}}).encode("ascii")


@pytest.fixture
def join(twin):
    t = twin.topics.Topics(TC.THING, TC.RULE, wish=True)
    return t, twin.wish.Join(t)


def test_the_join_takes_the_orders_from_wish_and_the_report_from_config(join):
    t, j = join
    assert j.take(t.config_get_accepted, _answer(90, {"rate_hz": 10}, {CL.UNIT: 0x31})) == []
    [(topic, body)] = j.take(t.wish_get_accepted, _answer(3, {CL.UNIT: 0x30}, {CL.UNIT: 0x99}))
    doc = json.loads(body)
    assert topic == t.config_get_accepted and doc["version"] == 3
    assert doc["state"] == {"desired": {CL.UNIT: 0x30}, "reported": {CL.UNIT: 0x31}}
    assert doc["metadata"] == {"desired": {CL.UNIT: {"timestamp": 50}}, "reported": {CL.UNIT: {"timestamp": 40}}}


@pytest.mark.parametrize("wish_half,config_half", [
    (b"no json", _answer(1, {"rate_hz": 10})), (b"[]", _answer(1, {"rate_hz": 10})), (b'{"state": 1}', _answer(1, {"rate_hz": 10})),
    (_answer(2 ** 31, {"rate_hz": 10}), _answer(1)), (b'{"state": {"desired": {"rate_hz": 10}}}', _answer(1)),
    (_answer(1, {"rate_hz": 10}), b"no json")])
def test_a_bad_half_gives_an_answer_nothing_is_taken_from(join, wish_half, config_half):
    t, j = join
    assert j.take(t.wish_get_accepted, wish_half) == []
    assert j.take(t.config_get_accepted, config_half) == [(t.config_get_accepted, b"")]


def test_a_late_half_of_an_earlier_pair_is_not_joined_with_a_new_one(join):
    t, j = join
    assert j.take(t.config_get_accepted, _answer(1, {}, {CL.UNIT: 0x31})) == []
    j.asked()
    assert j.take(t.wish_get_accepted, _answer(1, {"rate_hz": 10})) == []
    assert len(j.take(t.config_get_accepted, _answer(2))) == 1


def test_an_acknowledged_wish_is_left_out_of_a_delta_and_a_rejected_one_is_not(twin, join):
    t, j = join
    j.take(t.wish_get_accepted, _answer(1))
    j.take(t.config_get_accepted, _answer(1))
    delta = json.dumps({"state": {CL.UNIT: 0x30, CL.FUEL: 0x41}, "version": 2, "timestamp": 55,
                        "metadata": {CL.UNIT: {"timestamp": 55}, CL.FUEL: {"timestamp": 55}}}).encode("ascii")

    def handed() -> List[str]:
        [(_topic, body)] = j.take(t.wish_update_delta, delta)
        return sorted(json.loads(body)["state"])

    assert handed() == sorted([CL.UNIT, CL.FUEL])
    wish = twin.cockpit.wish_of
    j.acknowledged({wish(CL.UNIT, 55, 0x30), wish(CL.FUEL, 54, 0x41)})          # the other one's mark is of an earlier write
    assert handed() == [CL.FUEL]
    j.reset()
    j.take(t.wish_get_accepted, _answer(1))
    j.take(t.config_get_accepted, _answer(1))
    assert handed() == [CL.FUEL]
    j.rejected({wish(CL.UNIT, 55, 0x30)})
    assert handed() == sorted([CL.UNIT, CL.FUEL])


def test_a_delta_before_the_first_answer_waits_for_it_and_a_config_delta_is_no_order(join):
    t, j = join
    early = json.dumps({"state": {"rate_hz": 10}, "metadata": {"rate_hz": {"timestamp": 55}}, "version": 4, "timestamp": 55}).encode("ascii")
    assert j.take(t.config_update_delta, early) == [("", early)]
    assert j.take(t.wish_update_delta, early) == []
    j.take(t.wish_get_accepted, _answer(3))
    got = j.take(t.config_get_rejected, NOT_THERE)
    assert [topic for topic, _body in got] == [t.config_get_accepted, t.config_update_delta]
    assert json.loads(got[1][1])["state"] == {"rate_hz": 10}
    j.reset()
    assert j.take(t.wish_get_rejected, BUSY) == [(t.config_get_rejected, BUSY)]


def test_the_setting_is_wish_config_or_unset(twin, frozen, tmp_path, capsys):
    env = {"SDV_TWIN_THING": TC.THING, "SDV_TWIN_RULE": TC.RULE, "SDV_TWIN_SCHEMA": str(TC.SCHEMA_FILE), "SDV_TWIN_SPOOL": str(tmp_path),
           "SDV_TWIN_CONSENT": "bench-without-consent-record"}
    seen: List[Any] = []

    def uplink(_env: Any, topics: Any) -> Any:
        seen.append(topics.wish)
        raise ImportError

    for value, want in ((None, False), ("", False), ("config", False), ("wish", True)):
        given = env if value is None else dict(env, SDV_TWIN_ORDERS=value)
        assert twin.connector.main([], env=given, make_uplink=uplink, frozen=frozen) == 2
        assert seen.pop() is want
    capsys.readouterr()
    assert twin.connector.main([], env=dict(env, SDV_TWIN_ORDERS="both-of-them"), make_uplink=uplink, frozen=frozen) == 2
    err = capsys.readouterr().err
    assert "SDV_TWIN_ORDERS" in err and "both-of-them" not in err and not seen


def test_the_image_and_the_readme_know_the_module():
    build = TC._load("sdv_connector_build_image_for_the_wish", TC.CONNECTOR_DIR / "build_image.py")
    assert "wish.py" in build.MODULES
    text = (Path(TC.CONNECTOR_DIR) / "README.md").read_text(encoding="utf-8")
    assert "SDV_TWIN_ORDERS" in text and "cockpit_decided" in text
