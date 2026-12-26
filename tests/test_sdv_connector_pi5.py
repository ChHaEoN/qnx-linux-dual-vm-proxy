"""The Pi 5's update outcome in `config` reported (sdv/connector/status.py's read_pi5, connector.py's pi5 part).

The updater writes pi5-status.json beside its status record after it handed a release's payload to the Pi 5; the
connector reads it at each tick and reports it as pi5_image_id and pi5_result. These tests write the files
themselves, with synthetic image IDs, and run the connector on the fake uplink and shadow of test_sdv_connector.py.

Does not demonstrate: that the updater wrote what is read here (tests/test_sdv_ota_lite_release.py holds its side),
that a Pi 5 took an update, or anything against the real service.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict

import pytest

import test_sdv_connector as T
from test_sdv_connector import frozen, gate, twin  # noqa: F401 -- the fixtures

IMAGE = "sha256:" + "5" * 64
OTHER = "sha256:" + "6" * 64
PI5_NULLS: Dict[str, Any] = {"pi5_image_id": None, "pi5_result": None}


def pi5_bytes(image_id: Any = IMAGE, result: Any = "applied") -> bytes:
    return json.dumps({"image_id": image_id, "result": result}, separators=(",", ":")).encode("ascii")


def put_pi5(directory: Path, data: bytes) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "pi5-status.json").write_bytes(data)


def base(frozen: Any, rate: int = 1) -> Dict[str, Any]:  # noqa: F811
    return {"rate_hz": rate, "paths": list(frozen.PATHS)}


# ---------------------------------------------------------------------------------------------- the record

@pytest.mark.parametrize("result", ["applied", "rolled-back", "refused", "unreachable"])
def test_read_pi5_takes_each_result_and_returns_the_two_reported_keys(twin, tmp_path, result):  # noqa: F811
    S = twin.status
    assert (S.PI5_FILE, S.PI5_KEYS, S.PI5_RESULTS) == ("pi5-status.json", ("pi5_image_id", "pi5_result"),
                                                       ("applied", "rolled-back", "refused", "unreachable"))
    put_pi5(tmp_path, pi5_bytes(IMAGE, result))
    assert S.read_pi5(tmp_path) == ({"pi5_image_id": IMAGE, "pi5_result": result}, None)
    put_pi5(tmp_path, ('\n{ "result": "%s",\n  "image_id": "%s" }\n' % (result, IMAGE)).encode("ascii"))          # another layout
    got = S.read_pi5(tmp_path)
    assert got == ({"pi5_image_id": IMAGE, "pi5_result": result}, None) and list(got.record) == list(S.PI5_KEYS)
    assert S.read(tmp_path) == (None, "missing"), "the Pi 5's file is not the status record"


@pytest.mark.parametrize("data, why", [
    (b"", "not-json"), (b"{", "not-json"), (b"[]", "not-object"), (b'"applied"', "not-object"), (b"\xff\xfe", "not-utf8"),
    (b"\xef\xbb\xbf" + pi5_bytes(), "not-json"), (pi5_bytes() + pi5_bytes(), "not-json"),
    (b'{"image_id":"%s","image_id":"%s","result":"applied"}' % (IMAGE.encode(), OTHER.encode()), "duplicate-key"),
    (b'{"image_id":"%s"}' % IMAGE.encode(), "keys"), (b'{"result":"applied"}', "keys"), (b"{}", "keys"),
    (b'{"image_id":"%s","payload":null,"result":"applied"}' % IMAGE.encode(), "keys"),          # the push's own three-key file
    (b'{"image_id":"%s","result":"applied","cause":"planted"}' % IMAGE.encode(), "keys"),
    (pi5_bytes(None), "image_id"), (pi5_bytes("sha256:" + "5" * 63), "image_id"), (pi5_bytes("sha256:" + "A" * 64), "image_id"),
    (pi5_bytes(5), "image_id"), (pi5_bytes(IMAGE, "done"), "result"), (pi5_bytes(IMAGE, None), "result"),
    (pi5_bytes(IMAGE, ["applied"]), "result"), (pi5_bytes(IMAGE, "Applied"), "result"),
    (pi5_bytes() + b" " * 200, "too-large"),
])
def test_read_pi5_refuses_by_a_reason_that_holds_no_value(twin, tmp_path, data, why):  # noqa: F811
    S = twin.status
    put_pi5(tmp_path, data)
    assert S.read_pi5(tmp_path) == (None, why) and why in S.REASONS


def test_read_pi5_says_missing_or_unreadable_and_takes_the_bound_exactly(twin, tmp_path):  # noqa: F811
    S = twin.status
    assert S.read_pi5(tmp_path) == (None, "missing") and S.read_pi5(tmp_path / "none") == (None, "missing")
    (tmp_path / "pi5-status.json").mkdir()
    assert S.read_pi5(tmp_path) == (None, "unreadable")
    (tmp_path / "pi5-status.json").rmdir()
    one = pi5_bytes()
    put_pi5(tmp_path, one + b" " * (S.MAX_BYTES - len(one)))
    assert S.read_pi5(tmp_path).why is None
    put_pi5(tmp_path, one + b" " * (S.MAX_BYTES - len(one) + 1))
    assert S.read_pi5(tmp_path) == (None, "too-large")


# ---------------------------------------------------------------------------------------------- the report

def test_config_reported_carries_the_pi5_outcome_after_the_status_keys(twin, frozen, tmp_path):  # noqa: F811
    rig = T.Rig(twin, frozen, tmp_path / "a", T.normal_values(frozen))
    T.put_status(rig.status_dir, T.status_bytes(T.STATUS_IMAGE, None, "applied"))
    put_pi5(rig.status_dir, pi5_bytes(T.STATUS_IMAGE, "rolled-back"))
    rig.start().run(3)
    want = dict(base(frozen), image_id=T.STATUS_IMAGE, scenario=None, result="applied", pi5_image_id=T.STATUS_IMAGE,
                pi5_result="rolled-back")
    assert rig.reports() == [want]
    assert list(rig.reports()[0]) == ["rate_hz", "paths", "image_id", "scenario", "result", "pi5_image_id", "pi5_result"]
    assert rig.shadow.docs["config"]["reported"] == {k: v for k, v in want.items() if v is not None}          # a null is deleted
    assert T._no_t(rig.log("config")) == [{"event": "config", "rate_hz": 1, "paths": len(frozen.PATHS), "status": "reported",
                                           "pi5": "reported"}]
    assert T.STATUS_IMAGE not in rig.out.getvalue() and "rolled-back" not in rig.out.getvalue()          # the log names no value
    # the Pi 5's record alone, on a host whose updater has written no status
    alone = T.Rig(twin, frozen, tmp_path / "b", T.normal_values(frozen))
    put_pi5(alone.status_dir, pi5_bytes(OTHER, "unreachable"))
    alone.start().run(3)
    assert alone.reports() == [dict(base(frozen), pi5_image_id=OTHER, pi5_result="unreachable")]
    assert T._no_t(alone.log("status")) == [{"event": "status", "ok": True, "why": None, "record": "pi5"}]
    assert twin.shadowdoc.config_state(1, (frozen.PATHS[0],), None, None, None, {"pi5_image_id": None, "pi5_result": None}) == {
        "rate_hz": 1, "paths": [frozen.PATHS[0]], "pi5_image_id": None, "pi5_result": None}


def test_with_no_pi5_record_every_report_and_log_line_is_what_it_was(twin, frozen, tmp_path):  # noqa: F811
    rig = T.Rig(twin, frozen, tmp_path, T.normal_values(frozen))
    T.put_status(rig.status_dir, T.status_bytes(T.STATUS_IMAGE, T.STATUS_SCENARIO, "applied"))
    rig.start().run(40)
    assert rig.reports() == [dict(base(frozen), image_id=T.STATUS_IMAGE, scenario=T.STATUS_SCENARIO, result="applied")]
    assert T._no_t(rig.log("config")) == [{"event": "config", "rate_hz": 1, "paths": len(frozen.PATHS), "status": "reported"}]
    assert T._no_t(rig.log("status")) == [{"event": "status", "ok": True, "why": None}]
    rig.stop()
    assert "pi5" not in rig.out.getvalue() and set(rig.log("stop")[0]["counters"]) == set(twin.connector.COUNTERS)
    assert "pi5" not in "".join(p.payload.decode("utf-8") for p in rig.fake.published)


def test_a_pi5_outcome_that_alone_changed_is_reported_once(twin, frozen, tmp_path):  # noqa: F811
    rig = T.Rig(twin, frozen, tmp_path, T.normal_values(frozen))
    put_pi5(rig.status_dir, pi5_bytes(IMAGE, "applied"))
    rig.start().run(5)
    assert len(rig.reports()) == 1
    put_pi5(rig.status_dir, pi5_bytes(IMAGE, "rolled-back"))
    rig.run(1)
    assert rig.reports()[1:] == [dict(base(frozen), pi5_image_id=IMAGE, pi5_result="rolled-back")]
    rig.run(30)
    put_pi5(rig.status_dir, b'{"result": "rolled-back", "image_id": "%s"}' % IMAGE.encode())          # the same record, another layout
    rig.run(5)
    assert len(rig.reports()) == 2, "an unchanged outcome, read at every tick, went again"
    put_pi5(rig.status_dir, pi5_bytes(OTHER, "rolled-back"))
    rig.run(1)
    assert len(rig.reports()) == 3 and rig.reports()[-1]["pi5_image_id"] == OTHER
    assert [rec.get("pi5") for rec in rig.log("config")] == ["reported"] * 3


@pytest.mark.parametrize("how", ["removed", "malformed", "the push's own file"])
def test_a_pi5_outcome_gone_or_malformed_after_it_was_reported_is_cleared_once_and_the_status_stays(twin, frozen, tmp_path, how):  # noqa: F811
    rig = T.Rig(twin, frozen, tmp_path, T.normal_values(frozen))
    T.put_status(rig.status_dir, T.status_bytes(T.STATUS_IMAGE, None, "applied"))
    put_pi5(rig.status_dir, pi5_bytes(IMAGE, "applied"))
    rig.start().run(3)
    assert rig.reports()[-1]["pi5_image_id"] == IMAGE
    if how == "removed":
        (rig.status_dir / "pi5-status.json").unlink()
    elif how == "malformed":
        put_pi5(rig.status_dir, b'{"image_id":"%s","result":"appl' % IMAGE.encode())
    else:
        put_pi5(rig.status_dir, b'{"image_id":"%s","payload":null,"result":"applied"}' % IMAGE.encode())
    rig.run(2)
    status = {"image_id": T.STATUS_IMAGE, "scenario": None, "result": "applied"}
    assert rig.reports()[1:] == [dict(base(frozen), **status, **PI5_NULLS)]
    assert rig.shadow.docs["config"]["reported"] == dict(base(frozen), image_id=T.STATUS_IMAGE, result="applied"), \
        "the service deleted the two keys only"
    assert rig.log("config")[-1]["pi5"] == "cleared" and rig.log("config")[-1]["status"] == "reported"
    rig.run(30)
    assert len(rig.reports()) == 2, "cleared once, not at every tick"
    assert rig.conn.counters["status_refused"] == (0 if how == "removed" else 1)
    put_pi5(rig.status_dir, pi5_bytes(OTHER, "refused"))                          # and a valid one goes again
    rig.run(1)
    assert rig.reports()[-1] == dict(base(frozen), **status, pi5_image_id=OTHER, pi5_result="refused")


def test_a_malformed_pi5_record_from_the_start_changes_no_report_and_none_of_it_goes_anywhere(twin, frozen, tmp_path):  # noqa: F811
    rig = T.Rig(twin, frozen, tmp_path, T.normal_values(frozen))
    planted = ("planted-cause-z", "planted-result-q")
    put_pi5(rig.status_dir, json.dumps({"image_id": OTHER, "result": planted[1], "cause": planted[0]}).encode("ascii"))
    rig.start().run(5)
    assert rig.reports() == [base(frozen)], "never shown, nothing to clear: the report as without one"
    assert rig.conn.counters["status_refused"] == 1
    put_pi5(rig.status_dir, pi5_bytes(OTHER, planted[1]))                          # another reason: counted once more
    rig.run(25)
    assert rig.conn.counters["status_refused"] == 2 and len(rig.reports()) == 1
    assert T._no_t(rig.log("status")) == [{"event": "status", "ok": False, "why": "keys", "record": "pi5"},
                                          {"event": "status", "ok": False, "why": "result", "record": "pi5"}]
    (rig.status_dir / "pi5-status.json").unlink()                                 # gone: logged, not counted
    rig.run(2)
    assert rig.conn.counters["status_refused"] == 2
    assert T._no_t(rig.log("status"))[-1] == {"event": "status", "ok": False, "why": "missing", "record": "pi5"}
    T.put_status(rig.status_dir, T.status_bytes(T.STATUS_IMAGE, None, "applied"))          # the Orin's status still goes
    rig.run(2)
    assert rig.reports()[-1] == dict(base(frozen), image_id=T.STATUS_IMAGE, scenario=None, result="applied")
    rig.stop()
    everything = "".join(p.payload.decode("utf-8") for p in rig.fake.published) + rig.out.getvalue()
    for word in planted + (OTHER,):
        assert word not in everything, word


@pytest.mark.parametrize("how", ["restart", "malformed"])
def test_a_pi5_outcome_an_earlier_process_left_in_the_shadow_is_cleared_by_the_next_ones_first_report(twin, frozen, tmp_path, how):  # noqa: F811
    rig = T.Rig(twin, frozen, tmp_path / "a", T.normal_values(frozen))
    put_pi5(rig.status_dir, pi5_bytes(IMAGE, "applied"))
    rig.start().run(3).stop()
    assert rig.shadow.docs["config"]["reported"]["pi5_image_id"] == IMAGE
    if how == "restart":
        (rig.status_dir / "pi5-status.json").unlink()
    else:
        put_pi5(rig.status_dir, b"not json")
    rig.clock.advance(130.0)
    conn, fake, shadow, out = T._next_process(twin, frozen, rig, rig.spool, rig.status_dir)
    reports = [json.loads(p.payload)["state"]["reported"] for p in fake.published if p.topic == T.CONFIG_UPDATE]
    assert reports == [dict(base(frozen), **PI5_NULLS)], reports
    assert shadow.docs["config"]["reported"] == base(frozen), "the stale outcome is gone"
    log = [json.loads(line) for line in out.getvalue().splitlines()]
    assert [(rec.get("status"), rec.get("pi5")) for rec in log if rec["event"] == "config"] == [(None, "cleared")]
    assert IMAGE not in out.getvalue()


def test_a_desired_pi5_key_is_ignored_and_never_written_anywhere(twin, frozen, tmp_path):  # noqa: F811
    rig = T.Rig(twin, frozen, tmp_path, T.normal_values(frozen))
    rig.shadow.cloud("config", {"pi5_result": "applied", "pi5_image_id": IMAGE})
    rig.start().run(5)
    assert rig.reports() == [base(frozen)] and rig.conn.counters["ignored"] >= 2
    assert not (rig.spool / "desired.json").exists() and IMAGE not in rig.out.getvalue()


def test_the_readme_and_the_docstrings_say_what_the_pi5_record_does(twin):  # noqa: F811
    for text in (twin.status.__doc__, twin.connector.__doc__):
        assert "pi5-status.json" in text and "pi5_image_id" in text and "pi5_result" in text
    readme = (Path(T.CONNECTOR_DIR) / "README.md").read_text(encoding="utf-8")
    assert "pi5-status.json" in readme and "pi5_image_id" in readme and "pi5_result" in readme
