"""The last security event of each cause on its way to the operator: status.read_security, the connector's report, the page.

The notice is what sdv-fault-watch writes (tests/test_sdv_faultlog.py holds its side); the connector runs on the fake uplink and shadow
of test_sdv_connector.py, and the page is made from that shadow.

Does not demonstrate: anything against the real service, or that somebody looks at the page.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict

import pytest

import test_sdv_cloud_twin_view as V
import test_sdv_connector as T
from test_sdv_connector import frozen, gate, twin  # noqa: F401 -- the fixtures

AT = 1800000000000
ALL: Dict[str, Any] = {"release": {"at": AT, "times": 1}, "token": {"at": AT + 60000, "times": 7}, "sender": {"at": AT + 120000, "times": 2}}


def put(rig: Any, notice: Any) -> None:
    (rig.spool / "security.json").write_bytes(notice if isinstance(notice, bytes) else json.dumps(notice).encode("ascii"))


def rig_of(twin: Any, frozen: Any, tmp_path: Path, consent: Any = None) -> Any:  # noqa: F811
    if consent is not None:
        (tmp_path / "consent").mkdir()
        (tmp_path / "consent" / "consent.json").write_bytes(twin.consent.encode({p: ("given", 1) for p in consent}))
    return T.Rig(twin, frozen, tmp_path, T.normal_values(frozen), consent_dir=None if consent is None else tmp_path / "consent")


def test_each_of_the_three_causes_reaches_the_page_once(twin, frozen, tmp_path):  # noqa: F811
    rig = rig_of(twin, frozen, tmp_path)
    rig.start().run(3)
    assert "security" not in rig.reports()[-1]
    seen: Dict[str, Any] = {}
    for n, cause in enumerate(ALL, 1):
        seen[cause] = ALL[cause]
        put(rig, seen)
        rig.run(30)                                          # read at each tick, reported when it changed
        assert len(rig.reports()) == 1 + n and rig.reports()[-1]["security"] == seen
    rows = V.TV.security_rows({"state": rig.shadow.docs["config"]})
    assert rows == [("A release statement was refused", "security.release", "2027-01-15 08:00 UTC", "1"),
                    ("An access token was refused", "security.token", "2027-01-15 08:01 UTC", "7"),
                    ("A message of an unknown sender was refused", "security.sender", "2027-01-15 08:02 UTC", "2")]
    page = V.TV.build_page([], [], [], security=rows)
    assert all(row[0] in page and row[2] in page for row in rows)
    assert str(AT) not in rig.out.getvalue()                 # the log names no value


def test_with_the_users_record_only_the_updates_own_event_is_sent(twin, frozen, tmp_path):  # noqa: F811
    rig = rig_of(twin, frozen, tmp_path, consent=twin.consent.PURPOSES)
    put(rig, ALL)
    rig.start().run(30)
    assert [r["security"] for r in rig.reports()] == [{"release": ALL["release"]}]
    sent = b"".join(p.payload for p in rig.fake.published)
    assert b'"token"' not in sent and b'"sender"' not in sent
    assert twin.consent.SECURITY not in twin.consent.PURPOSES, "it can be asked for now: the texts of sdv/vehicle say what it covers"


def test_a_cause_the_shadow_shows_and_the_car_does_not_say_is_cleared(twin, frozen, tmp_path):  # noqa: F811
    rig = rig_of(twin, frozen, tmp_path)
    put(rig, ALL)
    rig.start().run(3)
    put(rig, {"release": ALL["release"]})
    rig.run(30)
    assert rig.reports()[-1]["security"] == {"release": ALL["release"], "token": None, "sender": None} and len(rig.reports()) == 2
    assert rig.shadow.docs["config"]["reported"]["security"] == {"release": ALL["release"]}


@pytest.mark.parametrize("data, why", [
    (b"", "not-json"), (b"[]", "not-object"), (b'{"door":{"at":1,"times":1}}', "keys"), (b'{"token":null}', "event"),
    (b'{"token":{"at":1}}', "event"), (b'{"token":{"at":1,"times":0}}', "event"), (b'{"token":{"at":"1","times":1}}', "event"),
    (b'{"token":{"at":1,"times":true}}', "event"), (b'{"token":{"at":1,"times":1,"from":"203.0.113.7"}}', "event"),
    (json.dumps(ALL).encode("ascii") + b" " * 256, "too-large"),
])
def test_a_notice_off_its_form_is_refused_whole_and_nothing_of_it_is_sent(twin, frozen, tmp_path, data, why):  # noqa: F811
    rig = rig_of(twin, frozen, tmp_path)
    put(rig, data)
    rig.start().run(3)
    assert twin.status.read_security(rig.spool) == (None, why) and why in twin.status.REASONS
    assert "security" not in rig.reports()[-1] and T._no_t(rig.log("status")) == [{"event": "status", "ok": False, "why": why, "record": "security"}]


def test_the_page_takes_only_its_own_words_a_time_and_a_count(twin):  # noqa: F811
    assert tuple(V.TV.SECURITY_LABELS) == twin.status.SECURITY_CAUSES
    for bad in ({"token": "<b>"}, {"token": {"at": 5, "times": 1}}, {"token": {"at": AT, "times": "<b>"}}, {"x": ALL["token"]}, "no", None):
        assert V.TV.security_rows({"state": {"reported": {"security": bad}}}) == []
