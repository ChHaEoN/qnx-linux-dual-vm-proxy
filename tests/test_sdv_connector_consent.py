"""The user's consent per purpose in the connector (sdv/connector/consent.py and connector.py's use of it).

On test_sdv_connector.py's fakes: the uplink, the shadow service, the databroker source and a manual clock.

Does not demonstrate: anything against the real service, that a user was informed, or that a legal basis holds.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

import test_sdv_connector as T
from test_sdv_connector import frozen, gate, twin  # noqa: F401 -- the fixtures

AT = 1_790_000_000_000
GEAR = "0x1140050e"
GIVEN = {"drive": "given", "cockpit": "given", "remote": "given"}


def write(directory: Path, **states: Optional[str]) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    doc = {"format": 1, "purposes": {p: {"state": s, "at": AT} for p, s in states.items()}}
    (directory / "consent.json").write_text(json.dumps(doc), encoding="ascii")


def rig(twin: Any, frozen: Any, tmp_path: Path, link: bool = False, **states: str) -> Any:  # noqa: F811
    write(tmp_path / "consent", **states)
    kw: Dict[str, Any] = {}
    if link:
        for name in ("report", "desired"):
            (tmp_path / name).mkdir()
        kw = {"cockpit_report": tmp_path / "report", "cockpit_desired": tmp_path / "desired"}
    return T.Rig(twin, frozen, tmp_path, T.normal_values(frozen), consent_dir=tmp_path / "consent", **kw)


def report(r: Any, tmp_path: Path, **_kw: Any) -> None:
    """The agent's report, written anew so that its time says it lives."""
    import os
    path = tmp_path / "report" / "report.json"
    path.write_text(json.dumps({GEAR: 0x31, "cockpit_link": "up"}), encoding="ascii")
    ns = r.clock.wall_ms() * 1_000_000
    os.utime(path, ns=(ns, ns))


def nulls(docs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [d for d in docs if d and all(v is None for v in d.values())]


# --- the record -------------------------------------------------------------------------------------------------------

def test_the_default_is_one_constant_and_a_purpose_with_an_entry_ignores_it(twin):  # noqa: F811
    C = twin.consent
    assert C.DEFAULT_GIVEN is False, "nobody asked is no consent: a change of this default is made here and nowhere else"
    everything = {"drive", "cockpit", "remote", "recorder", "update"}
    assert C.judge({}, True).allowed == everything and C.judge({}, False).allowed == {"update"}
    assert C.judge({}, False).withdrawn == set(), "a purpose nobody was asked about was not withdrawn"
    assert C.judge({"drive": ("given", AT)}, False).allowed == {"drive", "update"}
    got = C.judge({"cockpit": ("withdrawn", AT)}, True)
    assert got.allowed == {"drive", "recorder", "update"} and got.withdrawn == {"cockpit", "remote"}
    assert dict(got.states) == {"drive": "never asked", "cockpit": "withdrawn", "remote": "never asked"}, "the recorder's is not for the twin"
    assert {word for _, word in C.said(None) + C.said({"drive": ("given", AT)})} | {"withdrawn"} == set(C.STATES)


@pytest.mark.parametrize("data", [
    b"", b"{", b"[]", b'{"format":1}', b'{"format":2,"purposes":{}}', b'{"format":true,"purposes":{}}', b'{"format":1,"purposes":[]}',
    b'{"format":1,"purposes":{},"x":1}', b'{"format":1,"purposes":{"update":{"state":"withdrawn","at":1}}}',
    b'{"format":1,"purposes":{"drive":"given"}}', b'{"format":1,"purposes":{"drive":{"state":"yes","at":1}}}',
    b'{"format":1,"purposes":{"drive":{"state":"given"}}}', b'{"format":1,"purposes":{"drive":{"state":"given","at":-1}}}',
    b'{"format":1,"purposes":{"drive":{"state":"given","at":1.5}}}',
    b'{"format":1,"purposes":{"drive":{"state":"withdrawn","at":1},"drive":{"state":"given","at":1}}}',
    b'{"format":1,"purposes":{}}' + b" " * 5000, "{\"format\":1,\"purposes\":{\"é\":1}}".encode("utf-8"),
])
def test_a_record_that_is_none_permits_the_update_only(twin, tmp_path, data):  # noqa: F811
    (tmp_path / "consent.json").write_bytes(data)
    got = twin.consent.read(tmp_path)
    assert got[:3] == ({"update"}, set(), "malformed") and {word for _, word in got.states} == {"not readable"}


def test_no_record_takes_the_default_and_no_directory_permits_the_update_only(twin, tmp_path):  # noqa: F811
    C = twin.consent
    assert C.read(tmp_path).allowed == {"update"} and C.read(None) == C.EVERYTHING and C.EVERYTHING.states == ()
    assert C.read(tmp_path / "gone")[:3] == ({"update"}, set(), "no-directory")
    (tmp_path / "consent.json").mkdir()
    assert C.read(tmp_path).why == "unreadable"
    entries = {"drive": ("given", AT), "remote": ("withdrawn", AT + 1)}
    assert C.parse(C.encode(entries)) == entries
    with pytest.raises(ValueError):
        C.encode({"update": ("withdrawn", AT)})


# --- the drive data ---------------------------------------------------------------------------------------------------

def test_a_record_that_permits_everything_changes_no_byte_but_the_word_of_it(twin, frozen, tmp_path):  # noqa: F811
    a, b = tmp_path / "a", tmp_path / "b"
    plain = T.Rig(twin, frozen, a, T.normal_values(frozen)).start().run(130).stop()
    asked = rig(twin, frozen, b, drive="given", cockpit="given", remote="given").start().run(130).stop()
    def docs(r: Any) -> List[Any]:
        out = []
        for p in r.fake.published:
            doc = json.loads(p.payload or b"{}")
            doc.get("state", {}).get("reported", {}).pop("consent", None)
            out.append((p.topic, doc, p.t))
        return out
    assert docs(plain) == docs(asked) and plain.telemetry()
    assert all("consent" not in rep for rep in plain.reports())
    assert asked.reports()[0]["consent"] == {"drive": "given", "cockpit": "given", "remote": "given"}


@pytest.mark.parametrize("record", ["withdrawn", "malformed", "never-asked"])
def test_without_the_consent_no_drive_value_is_read_or_sent_and_the_update_part_works(twin, frozen, tmp_path,  # noqa: F811
                                                                                       record):
    if record == "never-asked":
        r = rig(twin, frozen, tmp_path)
    else:
        r = rig(twin, frozen, tmp_path, drive="withdrawn")
        if record == "malformed":
            (tmp_path / "consent" / "consent.json").write_bytes(b"{")
    r.start().run(130)
    r.shadow.cloud("config", {"image_id": T.IMAGE_ID})
    r.run(3).stop()
    assert r.telemetry() == [] and r.src.latest() == {}, "nothing is asked of the databroker either"
    assert r.vss() == (nulls(r.vss()) if record == "withdrawn" else [])
    assert len(r.vss()) == (1 if record == "withdrawn" else 0), "cleared once after a withdrawal, else not a word"
    assert r.reports() and all(rep["paths"] == [] for rep in r.reports())
    assert r.reports()[-1]["consent"]["drive"] == {"withdrawn": "withdrawn", "malformed": "not readable", "never-asked": "never asked"}[record]
    assert json.loads((r.spool / "desired.json").read_text())["image_id"] == T.IMAGE_ID


def test_a_withdrawal_stops_the_sending_at_the_next_step_and_throws_the_open_batch_away(twin, frozen, tmp_path):  # noqa: F811
    r = rig(twin, frozen, tmp_path, drive="given").start().run(90)
    sent = len(r.telemetry())
    assert sent >= 1 and r.shadow.docs["vss"]["reported"], "a batch is open and the shadow holds values"
    write(tmp_path / "consent", drive="withdrawn")
    r.run(0.1)
    assert r.conn.counters["consent_dropped"] == 1 and r.src.latest() == {}
    r.run(130).stop()
    assert len(r.telemetry()) == sent, "neither the open batch nor the stop's"
    assert r.shadow.docs["vss"]["reported"] == {} and len(nulls(r.vss())) == 1
    assert r.shadow.docs["config"]["reported"]["paths"] == []


def test_a_withdrawal_between_the_read_and_the_publish_still_stops_it(twin, frozen, tmp_path):  # noqa: F811
    r = rig(twin, frozen, tmp_path, drive="given").start().run(30)
    before = len(r.telemetry())
    latest = r.src.latest

    def withdrawn_meanwhile(now_ms: Any) -> Any:
        write(tmp_path / "consent", drive="withdrawn")
        return latest(now_ms)

    r.src.latest = withdrawn_meanwhile
    r.stop()                                   # its last read of the source comes after its look at the record
    assert len(r.telemetry()) == before and r.conn.counters["consent_dropped"] == 2, "the batch and the last document"


def test_a_new_consent_starts_the_sending_again(twin, frozen, tmp_path):  # noqa: F811
    r = rig(twin, frozen, tmp_path, drive="withdrawn").start().run(70)
    assert r.telemetry() == []
    write(tmp_path / "consent", drive="given")
    r.run(130)
    assert r.telemetry() and r.shadow.docs["vss"]["reported"] and r.shadow.docs["config"]["reported"]["paths"] == list(frozen.PATHS)


def test_a_clearing_document_that_fails_stays_due(twin, frozen, tmp_path):  # noqa: F811
    r = rig(twin, frozen, tmp_path, drive="given").start().run(70)
    publish, failed = r.fake.publish, []

    def failing(topic: str, payload: bytes, qos: int = 1) -> None:
        if topic == T.VSS_UPDATE and not failed:
            failed.append(topic)
            raise twin.uplink.UplinkError("planted")
        publish(topic, payload, qos)

    r.fake.publish = failing
    write(tmp_path / "consent", drive="withdrawn")
    r.run(130)
    assert failed and r.shadow.docs["vss"]["reported"] == {}


# --- the cockpit and the wishes ---------------------------------------------------------------------------------------

def cockpit_rig(twin: Any, frozen: Any, tmp_path: Path) -> Any:  # noqa: F811
    r = rig(twin, frozen, tmp_path, link=True, **GIVEN)
    report(r, tmp_path)
    r.start().run(3, each=lambda x: report(x, tmp_path))
    r.shadow.cloud("config", {GEAR: 0x30, "scenario": T.SCENARIO, "image_id": T.IMAGE_ID})
    r.run(70, each=lambda x: report(x, tmp_path))
    assert r.shadow.docs["config"]["reported"][GEAR] == 0x31 and (tmp_path / "desired" / "desired.json").is_file()
    assert json.loads((r.spool / "desired.json").read_text())["scenario"] == T.SCENARIO
    return r


def test_the_withdrawn_wishes_go_at_once_and_none_comes_back(twin, frozen, tmp_path):  # noqa: F811
    r = cockpit_rig(twin, frozen, tmp_path)
    write(tmp_path / "consent", **dict(GIVEN, remote="withdrawn"))
    r.run(0.1)
    assert not (tmp_path / "desired" / "desired.json").exists()
    r.shadow.cloud("config", {GEAR: 0x30, "scenario": "20990102-sigsim-44-brake"})
    r.run(130, each=lambda x: report(x, tmp_path))
    assert not (tmp_path / "desired" / "desired.json").exists()
    record = json.loads((r.spool / "desired.json").read_text())
    assert record["scenario"] is None and record["image_id"] == T.IMAGE_ID, "an image is the update chain's, a scenario is not"
    assert r.shadow.docs["config"]["reported"][GEAR] == 0x31, "the cockpit's own purpose stands"


def test_a_wish_that_cannot_be_removed_is_tried_again(twin, frozen, tmp_path, monkeypatch):  # noqa: F811
    r = cockpit_rig(twin, frozen, tmp_path)
    remove, calls = twin.connector.os.remove, []

    def once_denied(path: str) -> None:
        calls.append(path)
        if len(calls) == 1:
            raise PermissionError("planted")
        remove(path)

    monkeypatch.setattr(twin.connector.os, "remove", once_denied)
    write(tmp_path / "consent", **dict(GIVEN, remote="withdrawn"))
    r.run(0.1)
    assert len(calls) == 2 and not (tmp_path / "desired" / "desired.json").exists()


def test_the_withdrawn_cockpit_settings_leave_the_shadow_and_take_the_wishes_with_them(twin, frozen, tmp_path):  # noqa: F811
    r = cockpit_rig(twin, frozen, tmp_path)
    write(tmp_path / "consent", **dict(GIVEN, cockpit="withdrawn"))
    r.run(130, each=lambda x: report(x, tmp_path)).stop()
    held = r.shadow.docs["config"]["reported"]
    assert not {GEAR, "cockpit_link", "cockpit_last"} & set(held) and held["paths"] == list(frozen.PATHS)
    assert not (tmp_path / "desired" / "desired.json").exists()
    assert r.telemetry(), "the drive's own purpose stands"


def test_the_log_names_purposes_and_no_value(twin, frozen, tmp_path):  # noqa: F811
    r = cockpit_rig(twin, frozen, tmp_path)
    write(tmp_path / "consent", **dict(GIVEN, drive="withdrawn"))
    r.run(2)
    (tmp_path / "consent" / "consent.json").write_bytes(b'{"secret-text"')
    r.run(2)
    assert [{k: v for k, v in e.items() if k not in ("t", "said")} for e in r.log("consent")][-2:] == [
        {"event": "consent", "purposes": ["cockpit", "remote", "update"], "withdrawn": ["drive"], "why": None},
        {"event": "consent", "purposes": ["update"], "withdrawn": [], "why": "malformed"}]
    assert [e["said"]["drive"] for e in r.log("consent")] == ["given", "withdrawn", "not readable"]
    assert "secret-text" not in r.out.getvalue()


def test_the_entry_point_needs_the_directory_or_the_benchs_word(twin, frozen, tmp_path, capsys):  # noqa: F811
    """Unset or empty is no consent to everything: the connector does not start."""
    C = twin.connector
    env = {"SDV_TWIN_THING": T.THING, "SDV_TWIN_RULE": T.RULE, "SDV_TWIN_SPOOL": str(tmp_path), "SDV_TWIN_SCHEMA": str(T.SCHEMA_FILE)}
    made: List[Any] = []

    def link(_env: Any, topics: Any) -> Any:
        made.append(topics)
        return twin.uplink.FakeUplink(clock=None)

    for more in ({}, {"SDV_TWIN_CONSENT": ""}):
        assert C.main([], env=dict(env, **more), make_uplink=link, make_source=lambda _t: twin.source.FakeSource({}),
                      clock=C.ManualClock(), out=None, frozen=frozen) == 2
        err = capsys.readouterr().err
        assert "SDV_TWIN_CONSENT" in err and C.BENCH in err and made == []
    for given, want in ((str(tmp_path / "consent"), str(tmp_path / "consent")), (C.BENCH, None)):
        conn = C._assemble(dict(env, SDV_TWIN_CONSENT=given), link, lambda _t: twin.source.FakeSource({}), C.ManualClock(), None, frozen)
        assert conn.consent_dir == want


# --- a clear the service does not take ----------------------------------------------------------------------------------

def rejecting(r: Any, topic: str, times: Optional[int] = None) -> List[float]:
    """The service rejects the first `times` clears on this topic, or every one. When each came."""
    publish = r.fake.publish
    seen: List[Any] = []
    t = r.topics
    answer = t.vss_update_rejected if topic == T.VSS_UPDATE else t.config_update_rejected

    def service(to: str, payload: bytes, qos: int = 1) -> None:
        reported = json.loads(payload or b"{}").get("state", {}).get("reported", {})
        clear = bool(reported) and all(v is None for v in reported.values()) if to == T.VSS_UPDATE else reported.get(GEAR, 0) is None
        if to == topic and clear and (times is None or len(seen) < times):
            seen.append(r.clock.monotonic())
            r.conn._on_message(answer, b'{"code":429}')
            return
        publish(to, payload, qos)

    r.fake.publish = service
    return seen


@pytest.mark.parametrize("purpose", ["drive", "cockpit"])
def test_a_clear_the_service_rejects_goes_again_until_it_is_taken(twin, frozen, tmp_path, purpose):  # noqa: F811
    r = cockpit_rig(twin, frozen, tmp_path)
    seen = rejecting(r, T.VSS_UPDATE if purpose == "drive" else T.CONFIG_UPDATE, 2)
    write(tmp_path / "consent", **dict(GIVEN, **{purpose: "withdrawn"}))
    r.run(600, each=lambda x: report(x, tmp_path))
    assert len(seen) == 2 and seen[1] - seen[0] >= twin.limits.SHADOW_RETRY_S - 0.01
    held = {name: r.shadow.docs[name]["reported"] for name in ("vss", "config")}
    assert held["vss"] == {} if purpose == "drive" else GEAR not in held["config"]
    assert "uncleared" not in held["config"]["consent"] and r.log("clear-failed") == []


@pytest.mark.parametrize("purpose", ["drive", "cockpit"])
def test_a_clear_that_is_never_taken_ends_and_the_state_says_so(twin, frozen, tmp_path, purpose):  # noqa: F811
    r = cockpit_rig(twin, frozen, tmp_path)
    plain = r.fake.publish
    seen = rejecting(r, T.VSS_UPDATE if purpose == "drive" else T.CONFIG_UPDATE)
    write(tmp_path / "consent", **dict(GIVEN, **{purpose: "withdrawn"}))
    r.run(1500, each=lambda x: report(x, tmp_path))
    assert len(seen) == twin.limits.CLEAR_TRIES == 5
    assert r.shadow.docs["config"]["reported"]["consent"]["uncleared"] == purpose
    assert [e["purposes"] for e in r.log("clear-failed")] == [purpose]
    r.fake.publish = plain                     # the next connection tries again, and the word goes with the values
    r.conn._on_resumed()
    r.run(400, each=lambda x: report(x, tmp_path))
    held = r.shadow.docs["config"]["reported"]
    assert "uncleared" not in held["consent"] and (r.shadow.docs["vss"]["reported"] == {} if purpose == "drive" else GEAR not in held)


def test_the_stamps_of_the_decided_wishes_go_with_the_cockpits_consent(twin, frozen, tmp_path):  # noqa: F811
    """`cockpit_decided` names keys and times of the user's settings, whoever wrote it: an earlier process, or this one."""
    r = cockpit_rig(twin, frozen, tmp_path)
    r.shadow.docs["config"]["reported"].update(cockpit_decided={GEAR: 1_790_000_000}, cockpit_last={GEAR: "expired"})
    write(tmp_path / "consent", **dict(GIVEN, cockpit="withdrawn"))
    r.run(130, each=lambda x: report(x, tmp_path))
    assert not {GEAR, "cockpit_last", "cockpit_decided"} & set(r.shadow.docs["config"]["reported"])


def test_a_withdrawal_while_there_is_no_link_takes_the_wish_away(twin, frozen, tmp_path):  # noqa: F811
    r = rig(twin, frozen, tmp_path, link=True, **GIVEN)
    r.conn._begin()
    r.fake.fail_connect = "planted"
    write(tmp_path / "consent", **dict(GIVEN, remote="withdrawn"))
    (tmp_path / "desired" / "desired.json").write_text("{}")
    with pytest.raises(twin.uplink.UplinkError):
        r.conn._open()
    assert not (tmp_path / "desired" / "desired.json").exists()


def test_the_wish_goes_before_the_stops_publishes(twin, frozen, tmp_path):  # noqa: F811
    """They can outlast the time a container is given to stop."""
    r = cockpit_rig(twin, frozen, tmp_path)
    there, publish = [], r.fake.publish

    def look(topic: str, payload: bytes, qos: int = 1) -> None:
        there.append((tmp_path / "desired" / "desired.json").exists())
        publish(topic, payload, qos)

    r.fake.publish = look
    write(tmp_path / "consent", **dict(GIVEN, drive="withdrawn"))
    r.conn.stop()
    assert there and not any(there)
