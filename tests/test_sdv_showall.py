"""test_sdv_showall.py -- sdv/showall, the parts that run without Docker: the tiles' rule, the stand-ins, the twin's
documents, the page's server and what `down` may stop. The whole of it is run by hand (`showall.py up`, `check`, `down`)."""
import contextlib
import http.client
import io
import json
import os
import re
import signal
import socket
import struct
import subprocess
import sys
import threading
import time
import types
import zlib
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Iterator, List

import pytest

REPO = Path(__file__).resolve().parent.parent
SHOWALL = REPO / "sdv" / "showall"
pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="sdv/showall runs on Linux (/proc, flock)")
if sys.platform == "linux":
    sys.path.insert(0, str(SHOWALL))
    sys.path.insert(0, str(REPO / "sdv" / "aaos"))
    sys.path.insert(0, str(REPO / "sdv" / "connector"))
    import cockpit
    import cockpit_agent
    import cockpit_rule
    import cockpit_table
    import page_server as ps
    import shadowdoc
    import showall
    import standin_adb as sa
    import topics
    import twin_local as tl
    import vhal_form as vf
    import car_motion
    import vhal_map as vm
    import vhal_sink
    import view_feed

IMAGE_1, IMAGE_2 = "sha256:" + "1" * 64, "sha256:" + "2" * 64


# --- the shadow stand-in ----------------------------------------------------------------------------------------------

def clock(**own: Any) -> types.SimpleNamespace:
    """The time module for one module under test: a replaced word of the real one reaches every thread of the process, one
    that an earlier test left too."""
    return types.SimpleNamespace(**dict(vars(time), **own))


def test_a_reported_update_merges_and_null_deletes() -> None:
    s = tl.Shadow()
    assert s.update({"state": {"reported": {"a": 1, "b": {"c": 2, "d": 3}}}})
    assert s.update({"state": {"reported": {"a": None, "b": {"c": 4}}}})
    assert s.reported == {"b": {"c": 4, "d": 3}} and s.version == 2


@pytest.mark.parametrize("doc", [None, [], {}, {"state": 1}, {"state": {}}, {"state": {"reported": 1}}, {"state": {"other": {}}}])
def test_a_document_of_another_form_changes_nothing(doc) -> None:
    s = tl.Shadow()
    assert not s.update(doc)
    assert (s.reported, s.desired, s.version) == ({}, {}, 0)


def test_the_desired_version_is_a_delta_until_it_is_reported() -> None:
    twin = tl.Twin()
    ((topic, doc),) = twin.ask({"image_id": IMAGE_1})
    assert topic == topics.Topics(tl.THING, tl.RULE).config_update_delta
    assert doc["state"] == {"image_id": IMAGE_1} and doc["version"] == 1
    assert twin.ask({"image_id": IMAGE_1}) == []                      # asked once, not each second
    names = topics.Topics(tl.THING, tl.RULE)
    ((back, whole),) = twin.take(names.config_get, b"")
    assert back == names.config_get_accepted and whole["state"]["desired"] == {"image_id": IMAGE_1}
    assert twin.take(names.config_update, json.dumps({"state": {"reported": {"image_id": IMAGE_1, "result": "applied"}}}).encode()) == []
    ((_t, second),) = twin.ask({"image_id": IMAGE_2})
    assert second["state"] == {"image_id": IMAGE_2} and second["version"] > whole["version"]


def test_a_telemetry_batch_gives_the_speeds_rows_and_a_bad_one_none() -> None:
    twin = tl.Twin()
    topic = topics.Topics(tl.THING, tl.RULE).telemetry
    twin.take(topic, json.dumps({"v": 1, "batch": 1, "paths": ["Vehicle.X", tl.SPEED], "rows": [[1000, 7, 50.0], [2000, 7, None], [3000, 7, 40.5]],
                                 "appstate": []}).encode())
    assert twin.rows == [(1000, 50.0, False), (3000, 40.5, False)] and twin.batch_at > 0
    for bad in (b"not json", b"[]", b'{"paths": [], "rows": []}'):
        twin.take(topic, bad)
    assert len(twin.rows) == 2
    import envelope
    paths, nodes = [tl.SPEED, tl.HAZARD], {tl.SPEED: ("sensor", "float"), tl.HAZARD: ("actuator", "boolean")}          # the connector's own rows
    sent = [envelope.row(t, paths, {tl.SPEED: v, tl.HAZARD: h}, nodes) for t, v, h in ((4000, 30.0, True), (5000, 20.0, False), (6000, 10.0, None))]
    twin.take(topic, envelope.encode(envelope.batch(2, paths, sent, [])))
    assert twin.rows[2:] == [(4000, 30.0, True), (5000, 20.0, False), (6000, 10.0, False)]


def test_the_twins_short_form_dates_the_state_and_the_last_hazard_of_a_batch() -> None:
    twin = tl.Twin()
    twin.ask({"image_id": IMAGE_2})
    assert twin.vss_at == 0.0
    twin.take(tl.SHADOW + "vss/update", b"{}")
    assert twin.vss_at == 0.0                                          # refused: no state came
    twin.take(tl.SHADOW + "vss/update", json.dumps({"state": {"reported": {tl.SPEED: 54.0, tl.HAZARD: False}}}).encode())
    twin.take(tl.SHADOW + "config/update", json.dumps({"state": {"reported": {"image_id": IMAGE_1, "result": "applied"}}}).encode())
    assert twin.vss_at > 0
    versions = {IMAGE_1: "1.0.0", IMAGE_2: "2.0.0"}
    rows = [(1000, 50.0, False), (4000, 30.0, True), (5000, 20.0, False)]
    got = ps.twin_short(twin.vss.document(), twin.config.document(), versions, rows, 10.0)
    assert got == {"speed": 54.0, "hazard": False, "asked": "2.0.0", "running": "1.0.0", "result": "applied", "hazard_seen_s": 6.0, "link": "unknown"}
    assert set(ps.twin_short({}, None, versions, None, 10.0).values()) == {None, "unknown"}


def test_the_brokers_log_tells_an_ended_connection_from_a_lost_one() -> None:
    """The lines are mosquitto 2.0.22's own, seen in a run; tests/test_sdv_link_lost.py makes them again on the broker."""
    assert tl.link_of("1767225600: New client connected from 192.0.2.1:46238 as example-thing (p2, c1, k60, u'example-thing').") == "online"
    assert tl.link_of("1767225600: Client example-thing disconnected.") == "ended"
    assert tl.link_of("1767225600: Client example-thing closed its connection.") == "lost"
    assert tl.link_of("1767225600: Client example-thing has exceeded timeout, disconnecting.") == "lost"
    for line in ("1767225600: Client example-thing already connected, closing old connection.", "1767225600: Client cloud disconnected.",
                 "1767225600: Client example-thing-2 closed its connection.", "1767225600: New connection from 192.0.2.1:46238 on port 8883.",
                 "1767225600: New client connected from 192.0.2.1:46238 as cloud (p2, c1, k60, u'observer').", "",
                 "1767225600: Outgoing messages are being dropped for client example-thing.",
                 "1767225600: OpenSSL Error[0]: error:0A000126:SSL routines::unexpected eof while reading"):
        assert tl.link_of(line) is None, line
    # two more ends of a connection, by the words in the pinned broker's program
    assert tl.link_of("1767225600: Bad socket read/write on client example-thing: A TLS error occurred.") == "lost"
    assert tl.link_of("1767225600: Client example-thing been disconnected by administrative action.") == "lost"
    assert tl.link_of("1767225600: Bad socket read/write on client cloud: A TLS error occurred.") is None
    # a line about this client that is not known here leaves nothing known
    assert tl.link_of("1767225600: Client example-thing did something new.") == "unknown"
    # a broker that was started again gives its old lines first: they say nothing of the client now
    assert tl.link_of("1767225600: mosquitto version 2.0.22 starting") == "unknown"
    assert tl.link_of("1767225600: mosquitto version 2.0.22 terminating") == "unknown"
    assert tl.link_of("1767225600: mosquitto version 2.0.22 running") is None


@pytest.mark.parametrize("doc, why, said", [
    ({"link": "online", "since": 100, "at": 0}, "", "online"),
    ({"link": "ended", "since": 100, "at": 0}, "the vehicle is offline: it ended its connection", "offline: it ended its connection"),
    ({"link": "lost", "since": 100, "at": 0}, "the vehicle is offline: the link was lost", "offline: the link was lost"),
    ({"link": "unknown", "since": 100, "at": 0}, "", "unknown for 100 s"),
    ({"link": "another word", "since": 100, "at": 0}, "", "unknown for 100 s"),
    # the program that writes the file is gone: its last word is not repeated, and the age is the file's
    ({"link": "online", "since": 100, "at": 40}, "", "unknown for 40 s"), ({"link": "lost", "since": 100, "at": 40}, "", "unknown for 40 s"),
    ({"link": "online"}, "", "unknown"), (None, "", "unknown")])
def test_the_link_is_said_at_once_with_its_kind_and_never_kept(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, doc: Any, why: str,
                                                               said: str) -> None:
    now = 1767225600.0
    monkeypatch.setattr(ps, "time", clock(time=lambda: now))
    monkeypatch.setattr(ps.Run, "display_ok", lambda _s: "")
    monkeypatch.setattr(ps, "alive", lambda p: p is not None)
    if doc is not None:
        doc = dict(doc, **{k: now - doc[k] for k in ("since", "at") if k in doc})
    docs = {"run.json": {"frames": "x", "stack_run": str(tmp_path), "cockpit_report": "report.json", "versions": {}, "ports": {"display": 1}},
            "procs.json": {"twin": 1}, "twin/telemetry.json": {"vss_at": now, "at": now, "sent": []}, "twin/link.json": doc}
    for name, content in docs.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(json.dumps(content), encoding="utf-8")
    (tmp_path / "consent").mkdir()
    showall.owner.change(tmp_path / "consent", "given", showall.owner.consent.PURPOSES)
    got = ps.Run(tmp_path).status()
    tiles = {t["id"]: t for t in got["tiles"]}
    assert [(tiles[t]["live"], tiles[t]["why"]) for t in ("telemetry", "twin")] == [(not why, why)] * 2
    assert got["twin"]["link"] == said
    # and the tile draws it
    js = (SHOWALL / "static" / "show.js").read_text(encoding="utf-8")
    assert 'const w = s.twin' in js and 'body("twin").replaceChildren(list([["Vehicle", w.link' in js


def test_the_page_says_the_connectors_own_interval_for_the_state() -> None:
    import limits
    assert limits.SHADOW_MIN_INTERVAL_S == 60 and "at most once a minute" in ps.TWIN_NOTE
    assert ps.TWIN_BOUND_S == limits.SHADOW_MIN_INTERVAL_S + limits.LIMITER_WINDOW_S


def test_a_full_window_is_said_as_waiting_with_the_time_left() -> None:
    import limits
    assert (ps.WINDOW_S, ps.WINDOW_MAX, tl.KEEP_SENT) == (limits.LIMITER_WINDOW_S, limits.SHADOW_MAX_PER_WINDOW, limits.SHADOW_MAX_PER_WINDOW)
    sent = [100.0 + n for n in range(10)]
    assert ps.held_s(sent, 200.0) == 200.0 and ps.held_s(sent[1:], 200.0) is None and ps.held_s(sent, 400.0) is None and ps.held_s(None, 1.0) is None
    assert ps.held_s([1.0, *sent], 200.0) == 200.0 and "about 200 s" in ps.held_note(191.0)
    twin = tl.Twin()
    for topic in ("config/get", "config/update", "vss/update", "config/update/delta", "config/get/accepted"):
        twin.take(tl.SHADOW + topic, b"{}")
    twin.take(tl.TELEMETRY, b"{}")
    assert len(twin.sent) == 3          # the vehicle's own three topics, as its limiter counts them


def test_a_due_state_that_waits_for_the_kept_places_is_said_with_the_time_left() -> None:
    import limits
    assert (ps.KEPT, ps.WAIT_MAX_S, ps.STATE_GAP_S) == (limits.SHADOW_KEPT, limits.SHADOW_WAIT_MAX_S, limits.SHADOW_MIN_INTERVAL_S)
    eight = [100.0 + n for n in range(8)]
    assert ps.state_waits_s(eight, 107.0, 170.0) == 117.0                       # due at 167, waited for long at 287
    assert ps.state_waits_s(eight, 107.0, 160.0) is None                        # none is due yet
    assert ps.state_waits_s(eight[1:], 107.0, 170.0) is None                    # seven: a place more than the kept ones
    assert ps.state_waits_s(eight, 107.0, 288.0) is None and ps.state_waits_s(eight, None, 170.0) is None
    assert ps.state_waits_s([10.0, *eight[1:]], 107.0, 290.0 - 20.0) == 17.0    # the wait's end before the place's, at 310
    assert ps.state_waits_s([-40.0, *eight[1:]], 107.0, 170.0) == 90.0          # and the place's first, at 260
    assert ps.state_waits_s([95.0, 96.0, *eight], 107.0, 300.0) == 95.0         # full: the first place at 395
    assert ps.state_waits_note(117.0) == "Connector keeps its last places for settings: next in about 120 s."


def test_a_decided_wish_waits_for_its_clear_and_is_missing_only_after_long(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    now = time.time()
    monkeypatch.setattr(ps.Run, "display_ok", lambda _s: "")
    monkeypatch.setattr(ps, "alive", lambda p: p is not None)
    showall.owner.change(tmp_path / "consent", "given", showall.owner.consent.PURPOSES)

    def tile(asked: float, sent: list, batch: float = 1.0, state: float = 0.0) -> dict:
        docs = {"run.json": {"frames": "x", "stack_run": str(tmp_path), "cockpit_report": "report.json", "versions": {}, "ports": {"display": 1}},
                "procs.json": {"twin": 1, "agent": 1}, "twin/telemetry.json": {"vss_at": now - state, "at": now - batch, "sent": sent},
                "twin/setting.json": {"id": "1", "key": DISTANCE, "value": MILES, "ts": int(asked)},
                "cockpit/report/outcome.json": {"keys": {DISTANCE: {"desired_ts": int(asked), "outcome": "applied"}}},
                "twin/in/config.json": {"state": {"desired": {DISTANCE: MILES}}}, "cockpit/vhal.json": {}}
        for name, doc in docs.items():
            (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / name).write_text(json.dumps(doc), encoding="utf-8")
        return {t["id"]: t for t in ps.Run(tmp_path).status()["tiles"]}
    full = tile(now - 60, [now - 100] * 10)
    assert (full["setting"]["live"], full["setting"]["waiting"]) == (True, ps.WAITS)
    assert "about 200 s" in full["setting"]["note"] and "about 200 s" in full["twin"]["note"]
    assert showall.report_of([full["setting"]])[-1] == "live     Setting from the twin, " + ps.WAITS
    room = tile(now - 60, [now - 100])
    assert room["setting"]["waiting"] == ps.WAITS and room["setting"]["note"] == ps.SETTING_NOTE and room["twin"]["note"] == ps.TWIN_NOTE
    kept = tile(now - 60, [now - 100] * 8, state=70.0)          # a state is due and waits, a setting's report does not
    assert "for settings: next in about 110 s" in kept["twin"]["note"] and kept["setting"]["note"] == ps.SETTING_NOTE
    both = tile(now - 60, [now - 290] + [now - 100] * 9, state=70.0)          # full: a place is free soon, and is the settings'
    assert "limit of ten in 5 min: next in about 110 s" in both["twin"]["note"] and "about 10 s" in both["setting"]["note"]
    dead = tile(now - 60, [now - 100] * 10, batch=60.0)          # no batch comes either: the connector or its path is gone
    assert (dead["setting"]["live"], dead["setting"]["why"], dead["setting"]["waiting"]) == (False, ps.UNCLEARED, "")
    assert not dead["telemetry"]["live"] and dead["twin"]["note"] == ps.TWIN_NOTE
    late = tile(now - ps.CLEAR_BOUND_S - 5, [])
    assert (late["setting"]["live"], late["setting"]["why"], late["setting"]["waiting"]) == (False, ps.UNCLEARED, "")


def test_the_feeds_hazard_is_read_by_the_clusters_own_decoder_and_said_under_the_picture() -> None:
    app = view_feed.load_app()
    fields = {"seq": 1, "mono_ns": 1}
    assert view_feed.hazard_of(app, app.clfeed.encode2(hazard=1, **fields)) is True
    assert view_feed.hazard_of(app, app.clfeed.encode2(hazard=0, **fields)) is False
    assert view_feed.hazard_of(app, app.clfeed.encode2(**fields)) is None and view_feed.hazard_of(app, b"x") is None
    assert "blinks" in ps.cluster_note(True) and ps.cluster_note(False).endswith("off.") and "no hazard" in ps.cluster_note(None)


def test_the_brokers_acl_gives_the_vehicle_the_connectors_topics_and_no_other() -> None:
    names = topics.Topics(tl.THING, tl.RULE)
    acl = showall.broker_files()["acl"].split("user %s\n" % tl.THING)[1].splitlines()
    assert sorted(acl) == sorted(["topic write " + t for t in names.publish] + ["topic read " + t for t in names.subscribe])


def test_the_view_renders_the_stand_ins_documents(tmp_path: Path) -> None:
    twin = tl.Twin()
    twin.ask(showall.desired(IMAGE_2))
    twin.take(tl.SHADOW + "vss/update", json.dumps({"state": {"reported": {tl.SPEED: 54.0}}}).encode())
    twin.take(tl.SHADOW + "config/update", json.dumps({"state": {"reported": {"image_id": IMAGE_1, "result": "applied"}}}).encode())
    tl.write_json(tmp_path / "vss.json", twin.vss.document())
    tl.write_json(tmp_path / "config.json", twin.config.document())
    tl.write_json(tmp_path / "releases.json", {"imageIds": []})
    tl.write_json(tmp_path / "literals.json", {"v": 1, "literals": {"thing": [tl.THING]}})
    p = subprocess.run([sys.executable, "-B", str(tl.VIEW), "render", "--in", str(tmp_path), "--out", str(tmp_path / "v.html"), "--state-dir",
                       str(tmp_path)], capture_output=True, text=True, timeout=60)
    assert p.returncode == 0, p.stderr
    page = (tmp_path / "v.html").read_text(encoding="ascii")
    assert "54.0" in page and IMAGE_1 in page and IMAGE_2 in page and tl.THING not in page


# --- the stand-in adb ------------------------------------------------------------------------------------------------

@pytest.fixture()
def adb(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    state = tmp_path / "vhal.json"
    state.write_text(json.dumps(showall.cockpit_state()), encoding="utf-8")
    monkeypatch.setenv(sa.STATE_ENV, str(state))
    exe = tmp_path / "adb"
    exe.write_text("#!/bin/sh\nexec %s -B %s \"$@\"\n" % (sys.executable, SHOWALL / "standin_adb.py"), encoding="utf-8")
    exe.chmod(0o755)
    return exe


def test_the_bridges_forms_take_the_stand_ins_replies(tmp_path: Path) -> None:
    state = showall.cockpit_state()
    form = vf.form_named("emulator")
    for row in form.rows:
        value = 12.5 if row.vhal_type == "FLOAT" else 1
        outcome, _other = form.set_outcome(sa.answer(state, form.set_command(row, value)))
        assert outcome == form.set_outcome([vm.SUCCESS_PREFIX + "x"])[0], row.name
        assert form.get_reply(sa.answer(state, form.get_command(row.prop_id)), row)[0] == "known", row.name
        assert state["props"]["0x%08x" % row.prop_id]["areas"] == {"0": value}
    assert not form.get_outcome(sa.answer(state, form.get_command(0x11400499)))[0]


def test_the_real_sink_device_passes_its_start_checks_on_the_stand_in(adb: Path) -> None:
    for serial in (showall.SERIAL_BRIDGE, showall.SERIAL_AGENT):
        dev = vhal_sink.AdbDevice(str(adb), serial)
        assert dev.get_state() == "device" and dev.root() and dev.boot_completed()
        assert any(sa.SERVICE in s for s in dev.services())
    assert vhal_sink.AdbDevice(str(adb), showall.SERIAL_AGENT).connect()


def test_the_real_cockpit_agent_reads_every_setting_from_the_stand_in(adb: Path, tmp_path: Path, capsys) -> None:
    (tmp_path / "state").mkdir()
    (tmp_path / "report").mkdir()
    rc = cockpit_agent.main(["--serial", showall.SERIAL_AGENT, "--state-dir", str(tmp_path / "state"), "--report-dir", str(tmp_path / "report"),
                             "--adb", str(adb), "--once"])
    report = json.loads((tmp_path / "report" / "report.json").read_text(encoding="utf-8"))
    assert rc == 0 and "cockpit_link up" in capsys.readouterr().err and report["0x15600503:0x1"] == 21.5          # --once ends with it down
    assert set(report) == set(cockpit_agent.ct.BY_KEY) | {"cockpit_link"}


def test_the_status_sender_reaches_the_stand_ins_app(adb: Path, tmp_path: Path) -> None:
    (tmp_path / "s.json").write_text(json.dumps({"image_id": IMAGE_2, "scenario": None, "result": "applied"}), encoding="utf-8")
    p = subprocess.run([sys.executable, "-B", str(REPO / "sdv" / "aaos" / "app_status.py"), "--serial", showall.SERIAL_AGENT, "--adb", str(adb),
                        "--status", str(tmp_path / "s.json")], capture_output=True, text=True, timeout=60)
    assert p.returncode == 0, p.stderr
    assert json.loads((tmp_path / "vhal.json").read_text(encoding="utf-8"))["app"] == {"image_id": IMAGE_2, "scenario": None, "result": "applied"}


def test_an_unknown_command_is_answered_as_unknown_and_never_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state = tmp_path / "vhal.json"
    state.write_text(json.dumps(sa.initial_state({}, {}, "b")), encoding="utf-8")
    monkeypatch.setenv(sa.STATE_ENV, str(state))
    out = io.StringIO()
    assert sa.main(["shell"], io.StringIO("touch %s; echo x\n" % (tmp_path / "made")), out) == 0
    assert out.getvalue() == "touch: inaccessible or not found\nx\n" and not (tmp_path / "made").exists()


# --- a setting from the twin -------------------------------------------------------------------------------------------

DISTANCE = "0x11400600"
KM, MILES = 0x23, 0x24


class Car:
    """The twin's stand-in, the connector's view, clear and report, and the real cockpit agent on the stand-in adb, one step a call.
    The connector's pace and its MQTT are left out."""

    def __init__(self, tmp_path: Path, adb: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.clock = 1000
        monkeypatch.setattr(tl, "time", types.SimpleNamespace(time=lambda: self.clock))
        self.dirs = {n: tmp_path / n for n in ("state", "report", "desired", "proc")}
        for d in self.dirs.values():
            d.mkdir()
        self.vhal, self.adb = tmp_path / "vhal.json", adb
        self.stands = True
        self.twin, self.view = tl.Twin(), cockpit.DesiredView(1, cockpit.boot_id())
        self.names = topics.Topics(tl.THING, tl.RULE)
        self.agent()
        self.report()

    def agent(self) -> None:
        now = time.monotonic() * 1000
        word = (cockpit_agent.cr.STANDS, now + 900) if self.stands else (cockpit_agent.cr.MOVES, now)          # long enough on a slow host
        motion = types.SimpleNamespace(start=lambda: None, stop=lambda: None, word=lambda: word)
        assert cockpit_agent.main(["--serial", showall.SERIAL_AGENT, "--state-dir", str(self.dirs["state"]), "--report-dir",
                                   str(self.dirs["report"]), "--adb", str(self.adb), "--once", "--downlink", "apply", "--desired-dir",
                                   str(self.dirs["desired"])], install_signals=False, proc_root=self.dirs["proc"], motion=motion) == 0

    def report(self) -> None:
        """What the connector sends: the report file's values, the clears of the agent's decisions; then a get's answer."""
        self.clock += 10
        values = cockpit.read_report(self.dirs["report"]).values
        assert values is not None
        clears = cockpit.clears(self.view.keys, cockpit.read_outcome(self.dirs["report"]).keys or {})
        state = shadowdoc.config_state(10, [], None, values, clears)
        self.twin.take(self.names.config_update, shadowdoc.reported(state, {k: None for k in clears}))
        ((_t, doc),) = self.twin.take(self.names.config_get, b"")
        doc = json.loads(json.dumps(doc))
        handed = {k: v for k, v in doc["state"]["desired"].items() if cockpit.is_key(k)}
        now = cockpit_agent.RealClock().boot_ms()
        assert self.view.take_get(doc, handed, now, now) == 0
        self.hand()

    def hand(self) -> None:
        data = self.view.encode()
        assert data is not None
        cockpit.write_atomic(self.dirs["desired"], cockpit.DESIRED_FILE, data)

    def ask(self, key: str, value: object) -> None:
        self.clock += 10
        ((topic, doc),) = self.twin.ask_setting({"id": str(self.clock), "key": key, "value": value})
        assert topic == self.names.config_update_delta
        assert self.view.take_delta(json.loads(json.dumps(doc)), doc["state"], cockpit_agent.RealClock().boot_ms()) == 0
        self.hand()

    def shown(self) -> dict:
        return ps.setting_state(self.twin.setting, ps.read_json(self.dirs["desired"] / "desired.json"),
                                ps.read_json(self.dirs["report"] / "outcome.json"), self.twin.config.document(), ps.read_json(self.vhal), False)[0]


@pytest.fixture()
def car(tmp_path: Path, adb: Path, monkeypatch: pytest.MonkeyPatch) -> Car:
    return Car(tmp_path, adb, monkeypatch)


def test_a_wish_is_applied_reported_and_cleared_and_never_asked_twice(car: Car) -> None:
    assert ps.cockpit_value(ps.read_json(car.vhal), DISTANCE) == KM
    car.ask(DISTANCE, MILES)
    assert (car.shown()["arrived"], car.shown()["answer"], car.shown()["cleared"]) == (True, None, False)
    car.agent()
    assert ps.cockpit_value(ps.read_json(car.vhal), DISTANCE) == MILES and car.shown()["reported"] == "km"
    car.report()
    assert car.shown() == {"asked": "Distance unit: miles", "arrived": True, "outcome": "applied", "answer": "applied", "cleared": True,
                           "now": "miles", "reported": "miles"}
    assert car.twin.config.desired == {} and car.twin.config.reported["cockpit_last"] == {}
    assert car.twin.ask_setting({"id": car.twin.setting["id"], "key": DISTANCE, "value": MILES}) == [] and car.twin.config.desired == {}


def test_a_change_in_the_car_after_the_wish_wins_and_one_after_the_apply_stays(car: Car, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "work" / "cockpit").mkdir(parents=True)
    (tmp_path / "work" / "cockpit" / "vhal.json").symlink_to(car.vhal)
    monkeypatch.setattr(showall, "WORK", tmp_path / "work")
    key = ps.SETTINGS["temperature"].key
    car.ask(key, 24.0)
    sa.with_state(car.vhal, lambda s: [str(sa.set_area(s, "0x15600503", "1", "20.0"))])
    car.agent()
    car.report()
    got = car.shown()
    assert (got["outcome"], got["cleared"], got["now"], got["reported"]) == ("superseded_local", True, "20.0 \u00b0C", "20.0 \u00b0C")
    assert "the cockpit's own change wins" in got["answer"] and car.twin.config.reported["cockpit_last"] == {key: "superseded_local"}
    car.ask(DISTANCE, MILES)
    car.agent()
    car.report()
    sa.with_state(car.vhal, lambda s: [str(sa.set_area(s, DISTANCE, "0", str(KM)))])
    car.agent()
    car.report()
    car.agent()
    assert (car.shown()["now"], car.shown()["reported"], car.twin.config.desired) == ("km", "km", {})


def test_a_wish_while_the_car_drives_is_refused_and_not_tried_again(car: Car) -> None:
    car.stands = False
    car.ask(DISTANCE, MILES)
    car.agent()
    car.report()
    got = car.shown()
    assert (got["outcome"], got["answer"], got["now"], got["cleared"]) == ("not_standing", "refused: the car was moving", "km", True)
    car.stands = True
    car.agent()
    assert car.shown()["now"] == "km"


def test_the_pages_settings_are_the_tables_and_a_value_off_it_is_refused() -> None:
    for s in ps.SETTINGS.values():
        e = cockpit_table.BY_KEY[s.key]
        assert e.settable and set(s.words.values()) == set(e.allowed)
    assert set(ps.ANSWERS) <= set(cockpit_rule.OUTCOMES)
    assert showall.setting_value("distance", "miles") == MILES and showall.setting_value("temperature", "24") == 24.0
    for name, text in (("distance", "leagues"), ("temperature", "24.3"), ("temperature", "40"), ("temperature", "nan"), ("temperature", "x")):
        with pytest.raises(showall.ShowError):
            showall.setting_value(name, text)


def test_the_stand_in_takes_the_agents_set_line_only_where_it_fits() -> None:
    state = showall.cockpit_state()
    e = cockpit_table.BY_KEY[ps.SETTINGS["temperature"].key]
    assert cockpit_agent.set_succeeded(sa.answer(state, cockpit_rule.set_command(e, 24.0)))
    areas = state["props"]["0x15600503"]["areas"]
    assert areas["1"] == 24.0 and areas["4"] == 21.5 and state["set_at"] == 0.0
    for bad in ("0x15600503 2 24.0", "0x11400600 0 36.0", "0x11400699 0 1", "0x11400600 0 x"):
        assert sa.answer(state, "cmd car_service set-property-value " + bad) == ["failed to set property"]


def test_the_settings_tile_names_the_step_that_is_missing() -> None:
    wish, none = {"id": "1", "key": DISTANCE, "value": MILES, "ts": 5}, {"state": {"desired": {DISTANCE: MILES}}}
    entry, told = {"keys": {DISTANCE: {"desired_ts": 5}}}, {"keys": {DISTANCE: {"desired_ts": 5, "outcome": "apply_failed"}}}
    old = {"keys": {DISTANCE: {"desired_ts": 4, "outcome": "applied"}}}
    said = [ps.setting_state(w, d, o, c, {}, False) for w, d, o, c in (
        (None, None, None, {}), (None, entry, None, {}), (wish, {}, old, none), (wish, entry, old, none), (wish, entry, told, none),
        (wish, {}, told, {}))]
    assert [p for _s, p, _n in said] == ["the connector has given the agent no wishes yet", "", "on its way to the car",
                                         "in the car, not decided yet", "decided, not yet cleared in the twin", ""]
    assert said[-1][0]["answer"] == "refused: apply failed" and "parked" in ps.setting_state(None, None, None, {}, {}, True)[2]


# --- the tiles -------------------------------------------------------------------------------------------------------

def me() -> dict:
    return {"pid": os.getpid(), "start": ps.start_time(os.getpid())}


def test_a_tile_is_live_only_with_its_process_and_young_output() -> None:
    t = ps.Tile("x", "X", "", "", ("a",), 5.0)
    assert ps.judge(t, {"a": me()}, 1.0) == (True, "")
    assert ps.judge(t, {}, 1.0) == (False, "a is not running")
    assert ps.judge(t, {"a": dict(me(), start="1")}, 1.0) == (False, "a is not running")          # the pid is another process's now
    assert ps.judge(t, {"a": me()}, None) == (False, "no output yet")
    assert ps.judge(t, {"a": me()}, 5.1) == (False, "its last output is old")
    assert ps.judge(t, {"a": me()}, 1.0, "wrong") == (False, "wrong")


def test_the_cockpit_is_missing_when_only_the_agent_writes() -> None:
    state = showall.cockpit_state()
    sa.answer(state, "am broadcast --es result applied")
    assert state["app"] == {"result": "applied"} and state["set_at"] == 0.0          # the app's news is no value of the bridge
    form = vf.form_named("emulator")
    sa.answer(state, form.set_command(form.rows[0], 12.5))
    assert state["set_at"] > 0
    assert ps.cockpit_problem("up", None, 30.0, "") == "the vehicle bridge sets no values"
    assert ps.cockpit_problem("up", 31.0, 30.0, "vhal_launch: refused: a step-3 run") == "the vehicle bridge sets no values (a step-3 run)"
    assert ps.cockpit_problem("down", 1.0, 30.0, "") == "the agent has no link yet"
    assert ps.cockpit_problem("up", 1.0, 30.0, "vhal_launch: refused: earlier") == ""


@pytest.mark.parametrize("line,problem", [("", "it has shown nothing yet"), ("qnx-cluster: shows BOOT card none", "it shows no data"),
                                          ("qnx-cluster: shows NO-DATA card E01", "it shows no data"), ("qnx-cluster: shows PRIMARY card none", "")])
def test_a_fresh_cluster_frame_with_no_data_is_not_live(line: str, problem: str) -> None:
    assert ps.cluster_problem(line) == problem


def test_the_last_line_with_a_word_is_the_parts_newest(tmp_path: Path) -> None:
    (tmp_path / "l").write_text("a shows 1\nb\nc shows 2\nd\n", encoding="utf-8")
    assert ps.last_line(tmp_path / "l", " shows ") == "c shows 2" and ps.last_line(tmp_path / "none", "x") == ""


def test_the_last_updates_result_is_not_said_of_the_one_under_way() -> None:
    v, one, two = {IMAGE_1: "1.0.0", IMAGE_2: "2.0.0"}, {"image_id": IMAGE_1, "result": "applied"}, {"image_id": IMAGE_2, "result": "applied"}
    said = [ps.app_state(image, ota, asked, v) for image, ota, asked in (
        (None, {}, "1.0.0"), (IMAGE_1, one, "1.0.0"), (IMAGE_1, one, "2.0.0"), (None, one, "2.0.0"), (IMAGE_2, one, "2.0.0"), (IMAGE_2, two, "2.0.0"),
        (IMAGE_1, {"image_id": IMAGE_1, "result": "refused"}, "2.0.0"))]
    assert [s["result"] for s, _p in said] == [None, "applied", "on its way", "being applied", "being applied", "applied", "refused"]
    assert [p for _s, p in said] == ["the updater has not started the app yet", "", "", "the updater is changing the app",
                                     "the updater is changing the app", "", ""]


def test_check_names_every_tile_also_one_the_page_leaves_out() -> None:
    lines = showall.report_of([{"id": t.id, "live": True, "why": ""} for t in ps.TILES[:-1]])
    assert len(lines) == len(ps.TILES) and all(ln.startswith("live") for ln in lines[:-1])
    assert lines[-1].startswith("missing  %s: " % ps.TILES[-1].title)


def test_every_tile_says_what_it_does_not_show_and_the_page_places_it() -> None:
    js, css = (SHOWALL / "static" / "show.js").read_text(encoding="utf-8"), (SHOWALL / "static" / "show.css").read_text(encoding="utf-8")
    readme = (SHOWALL / "README.md").read_text(encoding="utf-8")
    for t in ps.TILES:
        assert t.missing and '["%s", ' % t.id in js and "| %s |" % t.title in readme
        assert "#t-%s { grid-area" % t.id in css or any('"%s"' % t.id in part.rsplit("[", 1)[1] for part in js.split(".includes(t.id)")[:-1])


def test_the_drives_made_up_parts_are_said_on_their_tiles() -> None:
    said = {t.id: t.missing for t in ps.TILES}
    assert "driving mode, the takeover and the street are made up" in said["cluster"]
    assert "driving mode and the takeover are made up" in said["display"]


def test_black_is_transparent_only_over_a_street_and_the_page_asks_for_it() -> None:
    assert "  street = s.street;\n" in (SHOWALL / "static" / "show.js").read_text(encoding="utf-8")
    ppm = b"P6\n1 1\n255\nabc"
    assert b"tRNS" + bytes(6) in ps.png_of_ppm(ppm, clear=True) and b"tRNS" not in ps.png_of_ppm(ppm)


def test_the_bar_follows_the_players_own_clock() -> None:
    assert ps.played({"at": 100.0, "span": 40.0}, 150.0) == 0.25 and ps.played({}, 5.0) == 0.0
    assert "Date.now() / 1000" not in (SHOWALL / "static" / "show.js").read_text(encoding="utf-8")


@pytest.fixture()
def looping(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[[Callable[[], None]], None]]:
    """Starts one of the page server's endless loops, and ends it with the test. Left running, it goes on opening files in
    this process, and test_sdv_connector.py's audit of the whole process takes them for the connector's."""
    stop = threading.Event()
    threads: List[threading.Thread] = []

    def sleep(seconds: float) -> None:
        if stop.wait(seconds):
            raise SystemExit

    def until_stopped(loop: Callable[[], None]) -> None:
        with contextlib.suppress(SystemExit):
            loop()

    def start(loop: Callable[[], None]) -> None:
        threads.append(threading.Thread(target=until_stopped, args=(loop,), daemon=True))
        threads[-1].start()

    monkeypatch.setattr(ps, "time", types.SimpleNamespace(time=time.time, sleep=sleep))
    yield start
    stop.set()
    for t in threads:
        t.join(10)
    assert not [t for t in threads if t.is_alive()]


def test_the_street_is_given_only_while_the_cluster_is_open_over_it(tmp_path: Path, looping: Callable[[Callable[[], None]], None]) -> None:
    (tmp_path / "run.json").write_text(json.dumps({"frames": str(tmp_path), "street": True}), encoding="utf-8")
    (tmp_path / "log").mkdir()
    log, ppm = tmp_path / "log" / "cluster.log", b"P6\n1 1\n255\nabc"
    (tmp_path / ps.STREET_FILE).write_bytes(ppm)
    run = ps.Run(tmp_path)
    looping(run.street_frames)
    for line, want in (("qnx-cluster: scene covered\n", b""), ("qnx-cluster: scene open\n", ps.png_of_ppm(ppm)),
                       ("qnx-cluster: scene covered\n", b"")):
        with open(log, "a", encoding="ascii") as f:
            f.write(line)
        end = time.monotonic() + 10
        while time.monotonic() < end and run.street != want:
            time.sleep(0.02)
        time.sleep(0.1)
        assert run.street == want
    text = (REPO / "sdv" / "cluster" / "cl_show.c").read_text(encoding="utf-8")
    assert 'printf("qnx-cluster: scene %s\\n", s->open ? "open" : "covered")' in text


def test_the_png_holds_the_ppms_pixels() -> None:
    pixels = bytes(range(3 * 3 * 2))
    png = ps.png_of_ppm(b"P6\n3 2\n255\n" + pixels)
    assert png[:8] == b"\x89PNG\r\n\x1a\n" and struct.unpack(">II", png[16:24]) == (3, 2)
    at = png.index(b"IDAT")
    raw = zlib.decompress(png[at + 4:at + 4 + struct.unpack(">I", png[at - 4:at])[0]])
    assert raw == b"\0" + pixels[:9] + b"\0" + pixels[9:]
    for bad in (b"P5\n3 2\n255\n" + pixels, b"P6\n3 2\n255\n" + pixels[:-1], b"P6"):
        with pytest.raises(ValueError):
            ps.png_of_ppm(bad)


@pytest.mark.parametrize("w,h", [(255, 1), (1, 255), (1255, 2)])
def test_a_frame_whose_size_holds_255_is_shown(w: int, h: int) -> None:
    pixels = b" \n\t" + bytes(3 * w * h - 3)                 # the first pixels are bytes that a split() takes for blanks
    png = ps.png_of_ppm(b"P6\n%d %d\n255\n" % (w, h) + pixels)
    at = png.index(b"IDAT")
    raw = zlib.decompress(png[at + 4:at + 4 + struct.unpack(">I", png[at - 4:at])[0]])
    assert raw == b"".join(b"\0" + pixels[y * 3 * w:(y + 1) * 3 * w] for y in range(h))


def test_the_newest_whole_frame_is_shown_with_the_time_it_was_drawn(tmp_path: Path, looping: Callable[[Callable[[], None]], None]) -> None:
    (tmp_path / "run.json").write_text(json.dumps({"frames": str(tmp_path)}), encoding="utf-8")
    whole = b"P6\n1 1\n255\n"
    for n, data in enumerate((whole + b"aaa", whole + b"bbb", whole + b"ccc", whole + b"d")):          # the last is half written
        (tmp_path / ("frame-%06d.ppm" % n)).write_bytes(data)
        os.utime(tmp_path / ("frame-%06d.ppm" % n), (100 + n, 100 + n))
    run = ps.Run(tmp_path)
    looping(run.frames)
    end = time.monotonic() + 10
    while time.monotonic() < end and (run.png_at != 102 or (tmp_path / "frame-000001.ppm").exists()):
        time.sleep(0.02)
    assert run.png_at == 102 and run.png == ps.png_of_ppm(whole + b"ccc")
    assert sorted(p.name for p in tmp_path.glob("frame-*")) == ["frame-000002.ppm", "frame-000003.ppm"]


def test_a_cluster_that_was_started_again_is_shown_at_once(tmp_path: Path, looping: Callable[[Callable[[], None]], None]) -> None:
    """Its frames count from 0 again, beside the last ones of the cluster before it."""
    (tmp_path / "run.json").write_text(json.dumps({"frames": str(tmp_path)}), encoding="utf-8")
    whole = b"P6\n1 1\n255\n"
    for n, at in ((900, 100), (901, 101), (0, 110), (1, 111)):
        (tmp_path / ("frame-%06d.ppm" % n)).write_bytes(whole + b"%03d" % n)
        os.utime(tmp_path / ("frame-%06d.ppm" % n), (at, at))
    run = ps.Run(tmp_path)
    looping(run.frames)
    end = time.monotonic() + 10
    while time.monotonic() < end and (run.png_at != 111 or (tmp_path / "frame-000901.ppm").exists()):
        time.sleep(0.02)
    assert run.png == ps.png_of_ppm(whole + b"001") and sorted(p.name for p in tmp_path.glob("frame-*")) == ["frame-000000.ppm", "frame-000001.ppm"]


def test_the_last_value_of_each_path_is_read_from_a_part_written_log(tmp_path: Path) -> None:
    log = tmp_path / "w.jsonl"
    recs = [{"event": "value", "path": "A", "value": 1}, {"event": "value", "path": "B", "value": 2}, {"event": "value", "path": "A", "value": 3}]
    log.write_text("\n" + "".join(json.dumps(r) + "\n" for r in recs) + '{"event": "val', encoding="utf-8")
    assert ps.last_values(log) == {"A": 3, "B": 2}
    assert ps.last_values(tmp_path / "none") == {}


# --- the servers -----------------------------------------------------------------------------------------------------

def serve(handler_of) -> ThreadingHTTPServer:
    s = ThreadingHTTPServer(("127.0.0.1", 0), ps.Quiet)
    s.RequestHandlerClass = handler_of(s.server_port)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return s


def get(port: int, path: str, host: str = "") -> http.client.HTTPResponse:
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    c.request("GET", path, headers={"Host": host} if host else {})
    return c.getresponse()


def test_the_display_service_lets_this_page_and_no_other_show_it_in_a_frame(tmp_path: Path) -> None:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    p = subprocess.Popen([sys.executable, "-B", str(REPO / "sdv" / "display" / "server.py"), "--port", str(port), "--file", str(tmp_path / "t.json"),
                          "--frame-origin", "http://127.0.0.1:%d" % showall.PAGE_PORT], stdout=subprocess.PIPE, text=True)
    try:
        assert p.stdout is not None and "read only" in p.stdout.readline()
        r = get(port, "/?scale=100")
        assert r.status == 200 and "frame-ancestors http://127.0.0.1:8090" == (r.getheader("Content-Security-Policy") or "").split("; ")[-1]
    finally:
        p.terminate()
        p.wait(timeout=20)
    assert "/?scale=100`" in (SHOWALL / "static" / "show.js").read_text(encoding="utf-8")


def test_the_page_answers_its_files_only(tmp_path: Path) -> None:
    (tmp_path / "run.json").write_text(json.dumps({"ports": {"page": 1, "display": 2}}), encoding="utf-8")
    s = serve(lambda port: ps.page_handler(ps.Run(tmp_path), port))
    try:
        r = get(s.server_port, "/")
        assert r.status == 200 and "frame-src 'self' http://127.0.0.1:2;" in (r.getheader("Content-Security-Policy") or "")
        assert b"Replay on this PC" in r.read()
        (tmp_path / "twin").mkdir()
        assert get(s.server_port, "/twin").status == 404
        (tmp_path / "twin" / "view.html").write_text("<p>x", encoding="ascii")
        assert get(s.server_port, "/twin").getheader("Content-Security-Policy") == ps.TWIN_CSP and "script-src" not in ps.TWIN_CSP
        for path in ("/run.json", "/../run.json", "/cluster.png", "/page_server.py"):
            assert get(s.server_port, path).status == 404, path
        assert get(s.server_port, "/", "example.com").status == 421
    finally:
        s.shutdown()


# --- what is started, and what is stopped ------------------------------------------------------------------------------

@pytest.fixture()
def work(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(showall, "WORK", tmp_path / "work")
    monkeypatch.setattr(showall, "SHM", tmp_path / "shm")
    (tmp_path / "work" / "log").mkdir(parents=True)
    return tmp_path / "work"


def test_stop_ends_this_runs_processes_and_their_children_and_no_other(work: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(showall, "STOP_S", 1.0)
    other = subprocess.Popen(["sleep", "60"], start_new_session=True)
    showall.start("deaf", ["bash", "-c", "trap '' TERM; sleep 60 & echo $!; wait; wait"])
    child = work / "log" / "deaf.log"
    end = time.monotonic() + 10
    while not child.read_text(encoding="ascii").strip() and time.monotonic() < end:
        time.sleep(0.05)
    kid = int(child.read_text(encoding="ascii"))
    procs = json.loads((work / "procs.json").read_text(encoding="utf-8"))
    (work / "procs.json").write_text(json.dumps(dict(procs, reused={"pid": other.pid, "start": "1"})), encoding="utf-8")
    try:
        showall.stop_processes()
        end = time.monotonic() + 10
        while (ps.alive(procs["deaf"]) or ps.start_time(kid)) and time.monotonic() < end:
            time.sleep(0.05)
        assert not ps.alive(procs["deaf"]) and ps.start_time(kid) is None
        assert other.poll() is None
    finally:
        other.kill()
        other.wait()


def test_the_drive_begins_again_when_a_setting_fails_but_not_after_down(work: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    started = []

    def start(name: str, argv: list, env: object = None) -> None:
        started.append(argv[-1])
        real(name, ["sleep", "60"])
    real = showall.start
    monkeypatch.setattr(showall, "start", start)
    monkeypatch.setattr(showall, "stands", lambda: True)
    showall.start_player()

    def pid() -> int:
        return json.loads((work / "procs.json").read_text(encoding="utf-8"))["player"]["pid"]
    first = pid()
    with pytest.raises(showall.ShowError, match="the agent's decision: not within 0 s"):
        with showall.car_parked():
            assert ps.start_time(first) is None and started[-1] == "_park" and ps.alive(ps.read_json(work / "parked.json"))
            parked = pid()
            showall.wait_for(lambda: False, 0.0, "the agent's decision")
    assert started == ["_play", "_park", "_play"] and ps.start_time(parked) is None and ps.start_time(pid()) is not None
    assert not (work / "parked.json").exists()
    monkeypatch.setattr(showall, "stands", lambda: False)
    monkeypatch.setattr(showall, "STAND_S", 0.0)
    with pytest.raises(showall.ShowError, match="does not say that it stands"):
        with showall.car_parked():
            raise AssertionError("nothing is asked before the bridge says that the car stands")
    last = pid()
    assert started[-1] == "_play"
    showall.stop_processes()
    assert ps.start_time(last) is None


def drive_log(rolls: int, gear: int, frames: int = 100) -> str:
    """A drive's end as sigsim writes it: the speed is not 0 for `rolls` frames of 0x100, the gear not 0 for `gear` of them."""
    out = []
    for i in range(frames):
        out.append("(%.6f) vcan0 100#%s000000000000\n" % (i / 50, "FDFF" if i < rolls else "0000"))
        if i % 5 == 0:
            out.append("(%.6f) vcan0 101#%s00000000000000\n" % (i / 50, "FF" if i < gear else "00"))
    return "".join(out)


def still(log: str) -> List[str]:
    """The looped frames of the parked car, each checked: a speed of 0, one value for each id, no pause that ends the standstill."""
    lines = showall.looped(showall.parked_log(log), 3).splitlines()
    frames = [ln.split()[2] for ln in lines]
    speeds = [int.from_bytes(bytes.fromhex(f[4:8]), "little", signed=True) for f in frames if f.startswith("100#")]
    assert speeds and not any(speeds) and len(set(frames)) == len({f[:3] for f in frames})
    at = [float(ln[1:].partition(")")[0]) for ln in lines]
    assert max(b - a for a, b in zip(at, at[1:])) < car_motion.FRESH_S / 2
    return frames


@pytest.mark.parametrize("rolls,gear", [(20, 45), (45, 20), (0, 0)])
def test_the_parked_car_is_the_recordings_still_end(rolls: int, gear: int) -> None:
    frames = still(drive_log(rolls, gear))
    assert len([f for f in frames if f.startswith("100#")]) >= 3 * (99 - max(rolls, gear)) and any(f.startswith("101#") for f in frames)


def test_a_recording_that_ends_while_the_car_rolls_parks_nothing() -> None:
    for log in (drive_log(100, 0), drive_log(100, 100), "(0.000000) vcan0 101#0000000000000000\n"):
        with pytest.raises(showall.ShowError, match="stands still"):
            showall.parked_log(log)


@pytest.mark.skipif(not (showall.RECORDING / "sigsim.log").is_file(), reason="the default recording is not on this machine")
def test_the_default_recordings_parked_car_never_moves_and_outlasts_a_decision() -> None:
    log = (showall.RECORDING / "sigsim.log").read_text(encoding="ascii")
    still(log)
    at = [float(ln[1:].partition(")")[0]) for ln in showall.parked_log(log).splitlines()]
    assert (at[-1] - at[0] + showall.GAP_S) * showall.PARK_PLAYS > showall.STAND_S + showall.DECIDE_S


@pytest.mark.parametrize("speed, gear, want", [(0.0, 1, True), (0, 0, True), (0.5, 1, False), (None, 1, False), (0.0, None, False),
                                               (0.0, 99, False), (False, 1, False)])
def test_the_command_asks_the_databroker_whether_the_car_stands(work: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, speed: Any,
                                                                gear: Any, want: bool) -> None:
    fake = tmp_path / "ota"
    (fake / "ota").mkdir(parents=True)
    (fake / "ota" / "ota_kuksa.py").write_text("class KuksaSource:\n    def __init__(self, at): assert at.startswith('127.0.0.1:')\n"
                                               "    def read(self, paths): return dict(zip(paths, %r))\n" % ((speed, gear),), encoding="ascii")
    (work / "venv" / "bin").mkdir(parents=True)
    (work / "venv" / "bin" / "python").symlink_to(sys.executable)
    (fake / "aaos").symlink_to(showall.SDV / "aaos")
    monkeypatch.setattr(showall, "SDV", fake)
    assert showall.stands() is want


@pytest.mark.parametrize("sig", ["SIGTERM", "SIGHUP"], ids=["15", "1"])          # by name: Windows has no SIGHUP, and collects this file
def test_an_ask_setting_that_is_stopped_lets_the_car_drive_again(work: Path, tmp_path: Path, sig: str) -> None:
    code = ("import sys, time; from pathlib import Path; sys.path.insert(0, %r); import showall as s; s.WORK = Path(%r); s.SHM = s.WORK\n"
            "s.stands = lambda: True; s.start = lambda *_a: None\n"
            "s.start_player = lambda: print('again', flush=True)\n"
            "def ask(*_a):\n    with s.car_parked():\n        print('in', flush=True); time.sleep(60)\n"
            "s.ask_setting = ask; s.main(['ask-setting', 'distance', 'miles'])\n" % (str(SHOWALL), str(work)))
    p = subprocess.Popen([sys.executable, "-B", "-c", code], stdout=subprocess.PIPE, text=True)
    try:
        assert p.stdout is not None
        while p.stdout.readline() != "in\n":
            assert p.poll() is None
        p.send_signal(getattr(signal, sig))
        assert "again\n" in p.stdout.read() and p.wait(timeout=20) == 1 and not (work / "parked.json").exists()
    finally:
        p.kill()


def test_the_drive_state_loops_with_the_replay_and_ends_once() -> None:
    one = '{"t":0,"type":"heartbeat"}\n{"t":900,"type":"mrm","state":2}\n{"t":1000,"type":"end"}\n'
    assert showall.looped_drive(one, 2, 1100).splitlines() == [
        '{"t":0,"type":"heartbeat"}', '{"t":900,"type":"mrm","state":2}', '{"t":1100,"type":"heartbeat"}', '{"t":2000,"type":"mrm","state":2}',
        '{"t":2200,"type":"end"}']


def test_the_street_has_a_new_route_in_each_play() -> None:
    one = '{"t":0,"type":"route","uuid":"%s","goal":[1.0,2.0]}\n{"t":0,"type":"route_state","state":2}\n{"t":1000,"type":"end"}\n' % ("f" * 32)
    got = [json.loads(ln) for ln in showall.looped_drive(one, 3, 1100).splitlines()]
    ids = [r["uuid"] for r in got if r["type"] == "route"]
    assert ids[0] == "f" * 32 and len(set(ids)) == 3 and all(len(i) == 32 for i in ids)
    assert [r["t"] for r in got] == [0, 0, 1100, 1100, 2200, 2200, 3300] and got[-1]["type"] == "end"


def test_no_street_without_its_sender_or_its_build(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    def fails(*_a: object, **_k: object) -> None:
        raise showall.ShowError("no headers")
    monkeypatch.setattr(showall, "step", fails)
    monkeypatch.setattr(showall, "cpp_binary", lambda _n: None)
    assert not showall.make_street() and "sdv-scene-send is not built" in capsys.readouterr().out
    monkeypatch.setattr(showall, "cpp_binary", lambda _n: Path("/x"))
    assert not showall.make_street() and "no street: no headers" in capsys.readouterr().out


def test_anothers_two_words_refuse_up_and_down_removes_only_its_own(work: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    words = (tmp_path / "layout", tmp_path / "beat")
    monkeypatch.setattr(showall, "LAYER", words)
    monkeypatch.setattr(showall, "docker", lambda *a, **_k: "x" if a[0] == "image" else "")
    monkeypatch.setattr(showall, "time", clock(sleep=lambda _s: None))
    assert not any("share it" in w for w in showall.refusals(work, 1))
    words[1].touch(0o600)
    with words[1].open() as held:
        assert [w for w in showall.refusals(work, 1) if "share it" in w][0].startswith("%s is there already, held by " % words[1])
        assert "(%d)" % os.getpid() in " ".join(showall.refusals(work, 1)) and held.fileno() > 0
    assert not any("share it" in w for w in showall.refusals(work, 1))          # nobody holds it: up removes it
    (work / "run.json").write_text(json.dumps({"street": False}), encoding="utf-8")
    assert showall.down() == 0 and words[1].exists()
    work.mkdir()
    (work / "run.json").write_text(json.dumps({"street": True}), encoding="utf-8")
    assert showall.down() == 0 and not words[1].exists()


def test_a_word_is_seen_as_held_by_a_mapping_and_no_word_that_others_may_open_is_taken_for_left(tmp_path: Path) -> None:
    word = tmp_path / "layout"
    word.write_bytes(b"0000")
    word.chmod(0o600)
    code = "import mmap, os, sys; f = os.open(sys.argv[1], os.O_RDWR); m = mmap.mmap(f, 4); os.close(f); print(1, flush=True); sys.stdin.read()"
    p = subprocess.Popen([sys.executable, "-c", code, str(word)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        assert p.stdout is not None and p.stdout.readline() == "1\n"
        assert [u.rpartition(" ")[2] for u in showall.layer_users(word) or ()] == ["(%d)" % p.pid]
    finally:
        p.kill()
        p.communicate()
    assert showall.layer_users(word) == []
    word.chmod(0o644)
    assert showall.layer_users(word) is None


def test_the_bridges_loop_ends_on_sigterm_once_its_child_has_ended(tmp_path: Path) -> None:
    child = "import os, signal, sys, time; signal.signal(signal.SIGTERM, lambda *_a: (time.sleep(0.5), os.write(1, b'ended\\n'), sys.exit(0))); " \
        "os.write(1, b'up\\n'); time.sleep(60)"
    p = subprocess.Popen([sys.executable, "-B", str(SHOWALL / "showall.py"), "_again", sys.executable, "-c", child],
                         stdout=subprocess.PIPE, text=True)
    try:
        assert p.stdout is not None and p.stdout.readline() == "up\n"
        p.terminate()
        assert p.wait(timeout=20) == 0 and p.stdout.read() == "ended\n"
    finally:
        p.kill()


def test_a_second_ask_setting_and_one_without_a_showall_are_refused(work: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with showall.locked("setting.lock"):
        with pytest.raises(showall.ShowError, match="another ask-setting"):
            showall.ask_setting("distance", "miles", None)
    with pytest.raises(showall.ShowError, match="holds no value of it yet"):
        showall.ask_setting("distance", "miles", None)
    (work / "twin" / "in").mkdir(parents=True)
    (work / "twin" / "in" / "config.json").write_text(json.dumps({"state": {"reported": {DISTANCE: MILES}}}), encoding="utf-8")
    with pytest.raises(showall.ShowError, match="has that value already"):
        showall.ask_setting("distance", "miles", None)
    monkeypatch.setattr(showall, "WORK", work / "none")
    with pytest.raises(showall.ShowError, match="no showall runs"):
        showall.ask_setting("distance", "miles", None)


def test_down_removes_by_the_label_until_two_looks_find_none(monkeypatch: pytest.MonkeyPatch) -> None:
    looks, removed = [["a", "b"], [], ["late"], [], []], []

    def fake(*args: str, **_kw: object) -> str:
        if args[0] == "ps":
            assert args == ("ps", "-aq", "--filter", "label=" + showall.LABEL)
            return "\n".join(looks.pop(0))
        removed.append(args)
        return ""
    monkeypatch.setattr(showall, "docker", fake)
    monkeypatch.setattr(showall, "time", clock(sleep=lambda _s: None))
    showall.remove_containers()
    assert removed == [("rm", "-f", "-v", "a", "b"), ("rm", "-f", "-v", "late")] and looks == []


def test_a_port_held_by_ended_connections_is_waited_for_and_a_listeners_is_not(capsys: pytest.CaptureFixture[str]) -> None:
    """The databroker leaves its port to its closed connections for a minute: bound to nobody, and nobody can bind it."""
    with socket.socket() as held:                         # as such a connection has it: no bind, no listener
        held.bind(("127.0.0.1", 0))
        port = held.getsockname()[1]
        assert not showall.ports.free(port, showall.say, 0.1) and "waiting up to" in capsys.readouterr().out
        threading.Timer(0.8, held.close).start()
        assert showall.port_free(port, socket.SOCK_STREAM) and capsys.readouterr().out.count("waiting up to") == 1
    with socket.create_server(("127.0.0.1", 0)) as there:
        at = time.monotonic()
        assert not showall.port_free(there.getsockname()[1], socket.SOCK_STREAM) and time.monotonic() - at < 5.0
    assert capsys.readouterr().out == ""


def test_the_first_request_waits_for_the_drives_first_speed(work: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The updater refuses one that comes before it and does not take the same one again."""
    for d in ("twin", "display"):
        (work / d).mkdir()
    asked, telemetry = work / "twin" / "desired.json", work / "display" / "telemetry.json"
    naps: List[float] = []

    def nap(s: float) -> None:
        naps.append(s)
        assert not asked.exists()
        telemetry.write_text(json.dumps({"gear": "D"} if len(naps) < 3 else {"speed_kmh": 0.0}), encoding="ascii")
    monkeypatch.setattr(showall, "time", clock(sleep=nap))
    showall.first_request("sha256:" + "1" * 64)
    assert len(naps) == 3 and json.loads(asked.read_text(encoding="utf-8")) == showall.desired("sha256:" + "1" * 64)
    showall.first_request("sha256:" + "2" * 64)               # somebody asked meanwhile: theirs stands
    assert json.loads(asked.read_text(encoding="utf-8")) == showall.desired("sha256:" + "1" * 64)


def test_a_showall_that_is_there_refuses_another(work: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(showall, "docker", lambda *a, **k: "x" if a[0] == "image" else "")
    why = showall.refusals(work, 1)
    assert any("is there already" in w for w in why)
    monkeypatch.setattr(showall, "docker", lambda *a, **k: "x")
    assert any("it is not this run's to stop" in w for w in showall.refusals(work, 1))


def test_a_stack_that_came_up_meanwhile_stops_up_before_the_stack_step(work: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    work.joinpath("log").rmdir()
    work.rmdir()
    left = tmp_path / "layout"
    left.touch(0o600)
    steps, looks = [], iter(["", "", "", "", "", "other", "", "", ""])          # refusals' five looks find nothing, the later one a stack
    (tmp_path / "sigsim.log").write_text("(1.0) vcan0 1#00\n", encoding="ascii")
    for name in ("SIM_PY", "WHEELS", "GEN", "RECORDER_SRC"):
        monkeypatch.setattr(showall, name, tmp_path)
    monkeypatch.setattr(showall.shutil, "which", lambda t: "/bin/" + t)
    monkeypatch.setattr(showall, "port_free", lambda *_a: True)
    monkeypatch.setattr(showall, "start_broker", lambda _p: None)
    monkeypatch.setattr(showall, "LAYER", (left,))
    monkeypatch.setattr(showall, "step", lambda name, *_a, **_k: steps.append(name))
    monkeypatch.setattr(showall, "docker", lambda *a, **_k: next(looks) if a[0] == "ps" else "id")
    with pytest.raises(showall.ShowError, match="another run came up meanwhile.*\n.*a stack is there"):
        showall.up(tmp_path, 8090, True)
    assert "cluster-build" in steps and "stack" not in steps and not left.exists()


def test_a_stack_that_came_up_without_its_connector_stops_up_with_the_reason(work: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`stack.py up --standing` goes on without one, for sdv/vehicle, whose `watch` starts it later; here nobody would."""
    (work / "log" / "stack.log").write_text("the databroker answers\nthe stack comes up without the connector: its container ended: bad root\n"
                                            "manifest written\n", encoding="utf-8")
    asked: list[tuple[str, ...]] = []
    runs = [""]

    def docker(*a: str, **_k: object) -> str:
        asked.append(a)
        return runs[0]

    monkeypatch.setattr(showall, "docker", docker)
    with pytest.raises(showall.ShowError, match="without the connector: its container ended: bad root"):
        showall.connector_runs()
    (work / "log" / "stack.log").write_text("nothing of it\n", encoding="utf-8")
    with pytest.raises(showall.ShowError, match="connector does not run"):
        showall.connector_runs()
    runs[0] = "0123456789ab"
    showall.connector_runs()
    assert all(a[0] == "ps" and "name=^/sdv-stack-connector$" in a for a in asked)
    text = (SHOWALL / "showall.py").read_text(encoding="utf-8")
    assert re.search(r'step\("stack", .*?"showall"\], env\)\n    connector_runs\(\)\n', text, re.S), "looked at right after the stack step"


def test_the_stack_of_a_showall_keeps_a_bounded_record() -> None:
    call = re.search(r'"stack\.py", "up".*?\]', (SHOWALL / "showall.py").read_text(encoding="utf-8"), re.S)
    assert call and '"--app", "external", "--standing"' in call.group(0)


def test_the_recorders_source_is_looked_for_where_the_stack_keeps_it() -> None:
    text = (REPO / "sdv" / "stack" / "stack.py").read_text(encoding="utf-8")
    path = json.loads(showall.IMAGES.read_text(encoding="utf-8"))["sources"]["csv-recorder"]["path"]
    assert 'os.environ.get("SDV_CACHE", "~/sdv-cache")' in text and 'CACHE / "csv-recorder-0.4.6"' in text and showall.RECORDER_SRC.name == path


def test_the_caches_move_with_the_variables_of_their_writers(tmp_path: Path) -> None:
    code = ("import sys; sys.path[:0] = [%r, %r]; import build_image, showall; "
            "print(showall.CPP_CACHE == build_image.CACHE / 'amd64', showall.CPP_CACHE, showall.WHEELS, showall.RECORDER_SRC)"
            % (str(REPO / "sdv" / "cpp"), str(REPO / "sdv" / "showall")))
    env = {k: v for k, v in os.environ.items() if k not in ("SDV_CACHE", "SDVCPP_CACHE")}
    for more, cpp, cache in (({}, Path("~/.cache/sdvcpp").expanduser(), Path("~/sdv-cache").expanduser()),
                             ({"SDVCPP_CACHE": str(tmp_path / "cpp"), "SDV_CACHE": str(tmp_path / "c")}, tmp_path / "cpp", tmp_path / "c")):
        p = subprocess.run([sys.executable, "-B", "-c", code], env={**env, **more}, capture_output=True, text=True, timeout=60)
        want = ["True", *map(str, (cpp / "amd64", cache / "app-wheels", cache / "csv-recorder-0.4.6" / "recorder.py"))]
        assert p.stdout.split() == want, p.stderr


def test_a_docker_that_does_not_answer_leaves_the_apps_thread_asking(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "run.json").write_text("{}", encoding="utf-8")
    run, asked = ps.Run(tmp_path), []

    def slow(*_a, **_k):
        asked.append(1)
        if len(asked) == 1:
            raise subprocess.TimeoutExpired("docker", 60)
        return subprocess.CompletedProcess([], 0, stdout=IMAGE_1 + "\n")

    def pause(_s: float) -> None:
        if len(asked) == 2:
            raise SystemExit
    monkeypatch.setattr(ps.subprocess, "run", slow)
    monkeypatch.setattr(ps, "time", clock(sleep=pause))
    with pytest.raises(SystemExit):
        run.app_image()
    assert run.image == IMAGE_1


def test_a_looped_log_is_the_recording_again_with_no_pause() -> None:
    log = "(100.500000) vcan0 100#01\n(102.500000) vcan0 100#02\n"
    out = showall.looped(log, 2).splitlines()
    assert [ln.partition(")")[2] for ln in out] == [" vcan0 100#01", " vcan0 100#02"] * 2
    assert [float(ln[1:].partition(")")[0]) for ln in out] == pytest.approx([0.0, 2.0, 2.0 + showall.GAP_S, 4.0 + showall.GAP_S])


def test_the_span_is_read_from_the_logs_stamps(tmp_path: Path) -> None:
    (tmp_path / "sigsim.log").write_text("(10.500000) vcan0 100#00\n(11.000000) vcan0 100#00\n(16.000000) vcan0 100#00\n", encoding="ascii")
    assert showall.span_s(tmp_path / "sigsim.log") == 5.5


def test_the_docker_shim_never_pulls_and_labels_what_it_makes(tmp_path: Path) -> None:
    real, shim = tmp_path / "real", tmp_path / "docker"
    real.write_text("#!/bin/sh\necho \"$@\" >> %s/calls\n[ \"$3\" != absent ]\n" % tmp_path, encoding="ascii")
    shim.write_text(showall.DOCKER_SHIM % {"docker": real, "label": showall.LABEL}, encoding="ascii")
    for f in (real, shim):
        f.chmod(0o755)
    assert subprocess.run([str(shim), "pull", "there"]).returncode == 0
    assert subprocess.run([str(shim), "pull", "-q", "absent"], capture_output=True).returncode == 1
    subprocess.run([str(shim), "ps", "-a"])
    subprocess.run([str(shim), "run", "-d", "--name", "x y"])
    subprocess.run([str(shim), "network", "create", "n"])
    subprocess.run([str(shim), "network", "rm", "n"])
    assert (tmp_path / "calls").read_text(encoding="ascii").splitlines() == [
        "image inspect there", "image inspect absent", "ps -a", "run --label sdv.showall=1 -d --name x y",
        "network create --label sdv.showall=1 n", "network rm n"]


def test_a_missing_consent_is_named_as_such_on_the_tiles_and_a_given_one_not(tmp_path: Path) -> None:
    owner = showall.owner
    assert set(ps.consent_words(tmp_path).values()) == {"never asked"}
    assert ps.consent_problems(ps.consent_words(tmp_path))["telemetry"] == "no consent (never asked): showall.py consent give"
    owner.change(tmp_path, "given", owner.consent.PURPOSES)
    assert ps.consent_problems(ps.consent_words(tmp_path)) == {}
    owner.change(tmp_path, "withdrawn", ["drive"])
    assert set(ps.consent_problems(ps.consent_words(tmp_path))) == {"telemetry", "twin"}
    (tmp_path / "consent.json").write_text("{")
    assert len(ps.consent_problems(ps.consent_words(tmp_path))) == 4
    assert "no consent" in (REPO / "sdv" / "showall" / "static" / "show.js").read_text(encoding="utf-8")


def test_the_consent_command_writes_the_record_and_refuses_when_nothing_is_up(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                               capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(showall, "WORK", tmp_path / "w")
    monkeypatch.setattr(showall, "docker", lambda *_a, **_k: "")
    assert showall.main(["consent", "give"]) == 1 and "nothing is up" in capsys.readouterr().err
    (tmp_path / "w" / "consent").mkdir(parents=True)
    assert showall.main(["consent", "give"]) == 0 and set(ps.consent_words(tmp_path / "w" / "consent").values()) == {"given"}
    run = tmp_path / "run"
    (run / "up").mkdir(parents=True)
    kept = [run / "up" / n for n in (showall.owner.RECORDER_CSV, showall.owner.WITNESS_LOG, showall.owner.WITNESS_OLD)]
    for f in kept:
        f.write_text("a value\n", encoding="ascii")
    (tmp_path / "w" / "run.json").write_text(json.dumps({"stack_run": str(run)}), encoding="utf-8")
    calls: List[Any] = []

    def docker(*args: Any, **_kw: Any) -> str:
        calls.append(args)
        return "abc\n" if args[0] == "ps" else ""
    monkeypatch.setattr(showall, "docker", docker)
    assert showall.main(["consent", "give"]) == 0 and calls == [] and all(f.stat().st_size for f in kept)
    assert showall.main(["consent", "withdraw"]) == 0 and ("stop", "-t", "3", "abc") in calls
    assert [f.name for f in kept if f.exists() and f.stat().st_size] == []
    assert set(ps.consent_words(tmp_path / "w" / "consent").values()) == {"withdrawn"}
