"""The Display's telemetry checks and ages (sdv/display/telemetry.py), and the schema that states them.

Every value is a hand case or a sample under sdv/display/samples; times are on fake clocks passed in by the test.

What this does NOT show: the HTTP service (test_sdv_display_server.py), the pages (checked by hand in a browser),
any real vehicle signal, or a clock shared between two hosts (the writer and reader here run on one host).
"""
import json
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
DISPLAY = HERE.parent / "sdv" / "display"
SAMPLES = DISPLAY / "samples"
SCHEMA = DISPLAY / "schema" / "telemetry-v2.schema.json"

_saved = sys.dont_write_bytecode
sys.dont_write_bytecode = True
if str(DISPLAY) not in sys.path:
    sys.path.insert(0, str(DISPLAY))
import telemetry as tm  # noqa: E402

sys.dont_write_bytecode = _saved

T = 1800000000.0


def rec(**kw):
    r = {"schema_version": 2, "seq": 1, "source": "test", "timestamp": T}
    r.update(kw)
    return json.dumps(r).encode()


def fresh(now=T + 0.1, mono=100.0, **kw):
    s = tm.Telemetry()
    assert s.ingest(rec(**kw), now, mono) == "accepted"
    return s


# --- the samples ---

@pytest.mark.parametrize("path", sorted((SAMPLES / "valid").glob("*.json")), ids=lambda p: p.name)
def test_valid_sample_accepted_whole(path):
    s = tm.Telemetry()
    assert s.ingest(path.read_bytes(), T + 0.2, 10.0) == "accepted"
    status, body = s.snapshot(10.0)
    assert status == 200
    assert body["invalid"] == []
    assert body["stale"] == []


EXPECT = json.loads((SAMPLES / "invalid" / "expect.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("name", sorted(EXPECT))
def test_invalid_sample(name):
    s = tm.Telemetry()
    got = s.ingest((SAMPLES / "invalid" / name).read_bytes(), T + 0.2, 10.0)
    assert got == EXPECT[name]["result"]
    if got == "accepted":
        assert s._invalid == EXPECT[name]["invalid"]
        status, body = s.snapshot(10.0)
        for field in EXPECT[name]["invalid"]:
            assert field not in body
    else:
        assert s.snapshot(10.0)[0] == 503


def test_every_invalid_sample_is_listed():
    files = {p.name for p in (SAMPLES / "invalid").glob("*.json")} - {"expect.json"}
    assert files == set(EXPECT)
    assert {e["result"] for e in EXPECT.values()} <= set(tm.REFUSALS) | {"accepted"}


def test_origin_with_markup_is_dropped():
    s = tm.Telemetry()
    s.ingest((SAMPLES / "invalid" / "origin-markup.json").read_bytes(), T + 0.2, 10.0)
    body = s.snapshot(10.0)[1]
    assert body["speed_kmh"] == 1.0
    assert "speed_kmh" not in body["origin"]


def test_v1_prototype_record_reads_as_before():
    s = tm.Telemetry()
    s.ingest((SAMPLES / "valid" / "v1-prototype.json").read_bytes(), T + 0.5, 10.0)
    body = s.snapshot(10.0)[1]
    assert body["input_version"] == 1
    assert {k: body[k] for k in tm.V1_FIELDS} == {"speed_kmh": 3.7, "battery_pct": 82, "steering_deg": -8,
                                                    "orin_c": 47.5, "mode": "手動"}
    assert "seq" not in body and "source" not in body


def test_v1_record_ignores_v2_only_fields():
    s = tm.Telemetry()
    s.ingest(json.dumps({"timestamp": T, "speed_kmh": 1.0, "estop": "released", "gear": "D"}).encode(), T + 0.1, 1.0)
    body = s.snapshot(1.0)[1]
    assert "estop" not in body and "gear" not in body


# --- the schema states the code's table ---

def test_schema_numbers_match_code():
    props = json.loads(SCHEMA.read_text(encoding="utf-8"))["properties"]
    for name, (lo, hi) in tm.NUMBERS.items():
        assert (props[name]["minimum"], props[name]["maximum"]) == (lo, hi), name


def test_schema_enums_match_code():
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    props = schema["properties"]
    assert tuple(props["gear"]["enum"]) == tm.ENUMS["gear"]
    assert tuple(props["estop"]["enum"]) == tm.ENUMS["estop"]
    assert tuple(schema["then"]["properties"]["mode"]["enum"]) == tm.ENUMS["mode"]
    assert props["mode"]["maxLength"] == tm.V1_MODE_MAX
    assert tuple(props["heartbeat"]["propertyNames"]["enum"]) == tm.BOARDS
    assert tuple(schema["$defs"]["field"]["enum"]) == tm.V2_FIELDS
    assert schema["$defs"]["time"]["maximum"] == tm.TIME_MAX
    assert props["seq"]["maximum"] == tm.SEQ_MAX
    assert props["source"]["pattern"] == "^" + tm.SOURCE_RE.pattern + "$"
    assert props["origin"]["additionalProperties"]["pattern"] == "^" + tm.ORIGIN_RE.pattern + "$"
    assert set(props) == {"schema_version", "seq", "source", "timestamp", "sampled_at", "origin", "heartbeat"} | set(tm.V2_FIELDS)


# --- the refusals and the field checks ---

@pytest.mark.parametrize("raw,code", [
    (b"\xff\xfe{}", "not-utf8"),
    (b"", "not-json"),
    (b"[" * 4000 + b"]" * 4000, "too-deep"),
    (b'{"timestamp": 1800000000, "x": [[[[1]]]]}', "too-deep"),
    (b'{"timestamp": 1e400}', "bad-timestamp"),
    (b'{"timestamp": -1}', "bad-timestamp"),
    (b'{"timestamp": 100000000001.5}', "bad-timestamp"),
    (b'{"timestamp": ' + b"9" * 500 + b"}", "bad-timestamp"),
    (b'{"timestamp": 1800000000, "speed_kmh": ' + b"9" * 5000 + b"}", "not-json"),
    (b'{"timestamp": 1800000000, "x": {"y": NaN}}', "non-finite"),
    (b'{"timestamp": 1800000000, "a": {"b": 1, "b": 2}}', "duplicate-key"),
    (b"null", "not-object"),
], ids=["bom", "empty", "deep", "deep-5", "inf", "negative", "too-late", "huge-int", "too-many-digits", "nested-nan", "nested-dup", "null"])
def test_refused_bytes(raw, code):
    assert tm.Telemetry().ingest(raw, T + 1, 1.0) == code


def test_exactly_max_bytes_is_read_and_one_more_refused():
    body = b'{"timestamp": 1800000000, "pad": "'
    tail = b'"}'
    ok = body + b"x" * (tm.MAX_BYTES - len(body) - len(tail)) + tail
    assert len(ok) == tm.MAX_BYTES
    assert tm.Telemetry().ingest(ok, T + 0.1, 1.0) == "accepted"
    assert tm.Telemetry().ingest(ok[:-2] + b'x"}', T + 0.1, 1.0) == "too-large"


def test_huge_int_value_is_a_dropped_field_not_a_crash():
    s = tm.Telemetry()
    assert s.ingest(rec(speed_kmh=10 ** 300, gear="D"), T + 0.1, 1.0) == "accepted"
    assert s._invalid == ["speed_kmh"]


def test_heartbeat_huge_negative_is_dropped():
    s = tm.Telemetry()
    assert s.ingest(rec(speed_kmh=1.0, heartbeat={"orin": -10 ** 400}), T + 0.1, 1.0) == "accepted"
    assert s._invalid == ["heartbeat.orin"]


@pytest.mark.parametrize("name,value", [
    ("speed_kmh", 0), ("speed_kmh", 300), ("battery_pct", 0), ("battery_pct", 100), ("steering_deg", -90),
    ("steering_deg", 90), ("steering_target_deg", -90), ("orin_c", -40), ("orin_c", 150),
])
def test_range_edges_inclusive(name, value):
    assert tm.check_value(name, value, 2)


@pytest.mark.parametrize("name,value", [
    ("speed_kmh", -0.01), ("speed_kmh", 300.01), ("battery_pct", -1e-9), ("steering_deg", 90.0001), ("orin_c", 150.5),
    ("speed_kmh", float("nan")), ("speed_kmh", float("inf")), ("speed_kmh", None), ("speed_kmh", [1]),
    ("mode", "auto"), ("mode", ""), ("gear", "Reverse"), ("estop", True), ("unknown_field", 1),
])
def test_value_refused(name, value):
    assert not tm.check_value(name, value, 2)


def test_v1_mode_text_rules():
    assert tm.check_value("mode", "D / 手動", 1)
    assert tm.check_value("mode", "m" * 24, 1)
    assert not tm.check_value("mode", "m" * 25, 1)
    assert not tm.check_value("mode", "   ", 1)
    assert not tm.check_value("mode", "a\nb", 1)
    assert not tm.check_value("mode", "a​b", 1)


# --- time: future, order, duplicates, restarts ---

def test_future_record_refused_within_tolerance_kept():
    assert tm.Telemetry().ingest(rec(speed_kmh=1.0, timestamp=T + 0.19), T, 1.0) == "accepted"
    assert tm.Telemetry().ingest(rec(speed_kmh=1.0, timestamp=T + 0.21), T, 1.0) == "future"


def test_future_heartbeat_dropped():
    s = tm.Telemetry()
    s.ingest(rec(speed_kmh=1.0, heartbeat={"pi5": T + 5}), T, 1.0)
    assert s._invalid == ["heartbeat.pi5"]
    assert s.snapshot(1.0)[1]["heartbeat"] == {}


def test_out_of_order_record_refused_and_older_value_kept_out():
    s = tm.Telemetry()
    assert s.ingest(rec(seq=2, timestamp=T + 1, speed_kmh=5.0), T + 1.1, 1.0) == "accepted"
    assert s.ingest(rec(seq=1, timestamp=T + 0.5, speed_kmh=9.0), T + 1.2, 1.1) == "out-of-order"
    assert s.snapshot(1.1)[1]["speed_kmh"] == 5.0


def test_duplicate_record_refreshes_nothing():
    s = tm.Telemetry()
    raw = rec(speed_kmh=5.0)
    assert s.ingest(raw, T + 0.125, 10.0) == "accepted"
    assert s.ingest(raw, T + 1.0, 10.875) == "duplicate"
    assert s.ingest(raw, T + 0.125, 11.25) == "duplicate"
    assert s.snapshot(11.37)[0] == 200
    assert s.snapshot(11.375)[0] == 503


def test_poll_time_is_not_a_sample_time():
    """A writer that bumps timestamp and seq but keeps a field's sampled_at refreshes nothing for that field."""
    s = tm.Telemetry()
    s.ingest(rec(seq=1, timestamp=T, speed_kmh=5.0, battery_pct=80, sampled_at={"battery_pct": T}), T + 0.05, 10.0)
    for i in range(1, 30):
        s.ingest(rec(seq=1 + i, timestamp=T + 0.1 * i, speed_kmh=5.0, battery_pct=80, sampled_at={"battery_pct": T}),
                 T + 0.1 * i + 0.05, 10.0 + 0.1 * i)
    body = s.snapshot(10.0 + 2.9)[1]
    assert "battery_pct" not in body and "battery_pct" in body["stale"]
    assert body["speed_kmh"] == 5.0


def test_the_last_record_restamped_is_refused():
    s = tm.Telemetry()
    s.ingest(rec(seq=7, timestamp=T, speed_kmh=5.0), T + 0.1, 1.0)
    assert s.ingest(rec(seq=7, timestamp=T + 0.2, speed_kmh=5.0), T + 0.3, 1.2) == "restamped"
    assert s.snapshot(2.5)[0] == 503  # the value aged from its first arrival (re-stamped, it would be 1.4 s old)


def test_the_same_seq_with_new_content_is_a_restarted_writer():
    """replay.py --once run again (always seq 1, the same source) is accepted each time its values differ."""
    s = tm.Telemetry()
    assert s.ingest(rec(seq=1, timestamp=T, speed_kmh=5.0), T + 0.1, 1.0) == "accepted"
    assert s.ingest(rec(seq=1, timestamp=T + 0.2, speed_kmh=6.0), T + 0.3, 1.2) == "accepted"
    assert s.snapshot(1.2)[1]["speed_kmh"] == 6.0


def test_restamped_counts_only_for_the_same_source():
    s = tm.Telemetry()
    s.ingest(rec(seq=7, timestamp=T, speed_kmh=5.0), T + 0.1, 1.0)
    assert s.ingest(rec(seq=7, source="other", timestamp=T + 0.2, speed_kmh=5.0), T + 0.3, 1.2) == "accepted"


def test_a_change_of_record_version_clears_what_was_kept():
    """A v1 free-text mode is never served beside a v2 record (nor a v2 field beside a v1 one)."""
    s = tm.Telemetry()
    v1 = json.dumps({"timestamp": T, "speed_kmh": 5.0, "mode": "Cruise"}).encode()
    assert s.ingest(v1, T + 0.1, 1.0) == "accepted"
    assert s.ingest(rec(seq=1, timestamp=T + 0.2, steering_deg=3.0), T + 0.3, 1.2) == "accepted"
    body = s.snapshot(1.2)[1]
    assert "mode" not in body and "speed_kmh" not in body and body["steering_deg"] == 3.0
    assert body["input_version"] == 2


def test_unknown_heartbeat_boards_are_named_once_and_never_echoed():
    junk = {f"k{i}": T for i in range(100)}
    junk.update({"<b>": T, "\u202e": T})
    s = tm.Telemetry()
    assert s.ingest(rec(speed_kmh=1.0, heartbeat=dict(junk, orin=T)), T + 0.1, 1.0) == "accepted"
    assert s._invalid == ["heartbeat.?"]
    assert s.snapshot(1.0)[1]["heartbeat"] == {"orin": "ok"}


def test_writer_restart_with_seq_from_one_accepted():
    s = tm.Telemetry()
    s.ingest(rec(seq=900, timestamp=T, speed_kmh=5.0), T + 0.1, 1.0)
    assert s.ingest(rec(seq=1, timestamp=T + 0.5, speed_kmh=6.0), T + 0.6, 1.5) == "accepted"
    assert s.snapshot(1.5)[1]["seq"] == 1


def test_older_field_sample_in_newer_record_ignored():
    s = tm.Telemetry()
    s.ingest(rec(seq=1, timestamp=T + 1, steering_deg=5.0), T + 1.1, 1.0)
    s.ingest(rec(seq=2, timestamp=T + 1.2, steering_deg=-5.0, sampled_at={"steering_deg": T + 0.5}), T + 1.25, 1.15)
    assert s.snapshot(1.15)[1]["steering_deg"] == 5.0


# --- ages ---

def test_field_cleared_at_exactly_max_age():
    s = fresh(now=T, mono=50.0, speed_kmh=5.0)
    assert s.snapshot(51.4999)[0] == 200
    status, body = s.snapshot(51.5)
    assert status == 503
    assert body == {"schema_version": 2, "error": "no-fresh-data", "stale": ["speed_kmh"]}


def test_age_at_arrival_counts():
    s = fresh(now=T + 1.0, mono=50.0, speed_kmh=5.0)
    body = s.snapshot(50.0)[1]
    assert body["age_ms"]["speed_kmh"] == 1000
    assert s.snapshot(50.5)[0] == 503


def test_sample_already_stale_on_arrival_is_listed_stale():
    s = tm.Telemetry()
    assert s.ingest(rec(speed_kmh=5.0, battery_pct=50, sampled_at={"battery_pct": T - 2}), T + 0.1, 1.0) == "accepted"
    body = s.snapshot(1.0)[1]
    assert "battery_pct" not in body and body["stale"] == ["battery_pct"]


def test_each_field_ages_on_its_own():
    s = fresh(now=T + 0.1, mono=0.0, speed_kmh=5.0, orin_c=40.0, sampled_at={"orin_c": T - 1.0})
    assert s.snapshot(0.3)[1]["orin_c"] == 40.0
    body = s.snapshot(0.5)[1]
    assert body["speed_kmh"] == 5.0 and "orin_c" not in body and body["stale"] == ["orin_c"]


def test_wall_clock_step_back_does_not_refresh():
    """The reader's wall clock steps back 10 s; the same record re-read is refused as from the future and the value
    kept ages on its monotonic clock."""
    s = tm.Telemetry()
    raw = rec(speed_kmh=5.0)
    s.ingest(raw, T + 0.125, 0.0)
    assert s.ingest(raw, T - 9.875, 1.0) == "future"
    assert s.snapshot(1.37)[0] == 200
    assert s.snapshot(1.375)[0] == 503


def test_an_age_is_never_less_than_the_wall_clocks():
    """A suspend: the monotonic clock stood still and the wall clock moved 1.9 s. Nothing held is served."""
    s = fresh(now=T + 0.1, mono=10.0, speed_kmh=5.0)
    assert s.snapshot(10.2, now=T + 0.3)[0] == 200
    assert s.snapshot(10.2, now=T + 2.0)[0] == 503


def test_a_wall_clock_step_back_does_not_make_a_value_younger():
    s = fresh(now=T + 0.125, mono=10.0, speed_kmh=5.0)
    assert s.snapshot(10.5, now=T - 100.0)[1]["age_ms"]["speed_kmh"] == 625
    assert s.snapshot(11.375, now=T - 100.0)[0] == 503


def test_monotonic_going_backwards_does_not_shrink_an_age():
    s = fresh(now=T + 0.5, mono=10.0, speed_kmh=5.0)
    assert s.snapshot(9.0)[1]["age_ms"]["speed_kmh"] == 500


def test_missing_field_is_absent_never_zero():
    s = fresh(speed_kmh=5.0)
    body = s.snapshot(100.0)[1]
    for name in ("battery_pct", "orin_c", "steering_deg", "estop", "gear", "mode"):
        assert name not in body


def test_heartbeats_ok_late_and_unknown():
    s = fresh(now=T + 0.1, mono=0.0, speed_kmh=5.0, heartbeat={"orin": T, "pi5": T - 2.0})
    body = s.snapshot(0.0)[1]
    assert body["heartbeat"] == {"orin": "ok", "pi5": "ok"}
    body = s.snapshot(1.2)[1]
    assert body["heartbeat"] == {"orin": "ok", "pi5": "late"}
    assert "pi5" not in body["heartbeat_age_ms"]
    assert "pi4" not in body["heartbeat"]


def test_snapshot_keys_and_newest_timestamp():
    s = fresh(now=T + 0.1, mono=0.0, speed_kmh=5.0, gear="D", sampled_at={"gear": T - 0.5}, origin={"gear": "vss:x"})
    body = s.snapshot(0.0)[1]
    assert body["timestamp"] == T
    assert body["origin"] == {"gear": "vss:x"}
    assert set(body) == {"schema_version", "input_version", "timestamp", "seq", "source", "speed_kmh", "gear", "age_ms",
                         "origin", "heartbeat", "heartbeat_age_ms", "stale", "invalid"}


# --- the driving mode -----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("engagement,level,want", [
    # README.md's rules; a value is (value, age in seconds) or None, the stamp is given as an age too
    ((2, 0.1), (2, 0.0), ("takeover", 0.0)), ((2, 0.1), (0, 0.0), ("takeover", 0.0)), ((2, 0.1), None, ("takeover", 0.1)),      # M1
    ((1, 0.1), (2, 0.0), ("takeover", 0.0)), ((0, 0.1), (2, 0.0), ("takeover", 0.0)), (None, (2, 0.0), ("takeover", 0.0)),
    ((2, 900.0), (2, 901.0), ("takeover", 900.0)), ((2, 900.0), None, ("takeover", 900.0)), (None, (2, 900.0), ("takeover", 900.0)),
    ((2, None), None, ("takeover", 0.0)), ((2, -5.0), (2, -5.0), ("takeover", 0.0)), ((0, 0.1), (2, 0.1), ("takeover", 0.1)),
    ((0, 0.0), (2, 0.1), ("manual", 0.0)), ((0, 2.0), (2, 2.1), None),                                                         # a request that ended
    ((1, 0.1), (0, 0.0), ("autonomous", 0.0)), ((1, 0.1), (0, 1.49), ("autonomous", 0.1)),                                     # M2
    ((1, 0.1), (0, 1.5), ("takeover", 0.1)), ((1, 0.1), None, ("takeover", 0.1)), ((1, 0.1), (0, None), ("takeover", 0.0)),
    ((1, 0.1), (0, -0.5), ("takeover", 0.0)), ((1, 0.1), (1, 0.0), ("takeover", 0.0)), ((1, 0.1), (3, 0.0), ("takeover", 0.0)),
    ((0, 0.1), (0, 0.0), ("manual", 0.0)), ((0, 0.1), None, ("manual", 0.1)), ((0, 0.1), (0, 9.0), ("manual", 0.1)),           # M3
    (None, None, None), (None, (0, 0.0), None), ((1, 1.5), (0, 0.0), None), ((1, 1.5), None, None), ((0, 1.5), (0, 0.0), None),    # M4
    ((1, -0.5), (0, 0.0), None), ((0, None), (0, 0.0), None), ((3, 0.0), (0, 0.0), None)])
def test_the_mode_of_the_two_drive_state_values(engagement, level, want):
    def at(v):
        return None if v is None else (v[0], None if v[1] is None else 1000 - v[1])
    got = tm.mode_of(at(engagement), at(level), 1000)
    assert got == (None if want is None else (want[0], pytest.approx(1000 - want[1])))


def test_a_takeover_stands_past_its_age_and_is_named_as_old():
    s = fresh(now=T + 0.1, mono=0.0, mode="takeover", speed_kmh=5.0)
    assert s.snapshot(1.0)[1]["stale"] == []
    for mono in (1.5, 60.0, 86400.0):
        status, body = s.snapshot(mono)
        assert status == 200 and body["mode"] == "takeover" and "speed_kmh" not in body
        assert body["stale"] == ["speed_kmh", "mode"] and body["age_ms"] == {"mode": pytest.approx(mono * 1000 + 100, abs=1)}


@pytest.mark.parametrize("mode", ["manual", "autonomous"])
def test_every_other_mode_ends_at_its_age(mode):
    s = fresh(now=T + 0.1, mono=0.0, mode=mode, speed_kmh=5.0)
    assert s.snapshot(1.3)[1]["mode"] == mode
    assert s.snapshot(1.5) == (503, {"schema_version": 2, "error": "no-fresh-data", "stale": ["speed_kmh", "mode"]})


def test_only_a_newer_mode_ends_a_takeover():
    s = fresh(now=T, mono=0.0, mode="takeover")

    def then(dt, **fields):
        assert s.ingest(rec(seq=int(dt * 100) + 2, timestamp=T + dt, **fields), T + dt, dt) == "accepted"
        return s.snapshot(dt)[1]
    assert then(5.0, speed_kmh=1.0)["mode"] == "takeover"                                 # a record that says nothing of it
    assert then(5.1, mode="Manual")["mode"] == "takeover"                                 # one of no known word
    assert then(5.2, mode="autonomous", sampled_at={"mode": T - 1})["mode"] == "takeover"    # an older one
    assert then(5.3, mode="autonomous", sampled_at={"mode": T})["mode"] == "takeover"     # one of the same time
    assert then(5.4, mode="manual")["mode"] == "manual"
    assert then(5.5, mode="takeover", sampled_at={"mode": T + 5.4})["mode"] == "takeover"    # a takeover wins the same time


def test_the_first_forms_free_text_has_no_takeover():
    s = tm.Telemetry()
    assert s.ingest(json.dumps({"timestamp": T, "mode": "takeover"}).encode(), T, 0.0) == "accepted"
    assert s.snapshot(1.5)[0] == 503


def test_counts_kept_per_outcome():
    s = tm.Telemetry()
    raw = rec(speed_kmh=1.0)
    s.ingest(raw, T + 0.1, 0.0)
    s.ingest(raw, T + 0.1, 0.0)
    s.ingest(b"x", T + 0.1, 0.0)
    assert s.counts == {"accepted": 1, "duplicate": 1, "not-json": 1}


def test_depth_counts_brackets_outside_strings_only():
    assert tm._depth('{"a": "[[[[[{{{{"}') == 1
    assert tm._depth('{"a": "\\"[[[[[", "b": [1]}') == 2
    assert tm._depth('{"a": {"b": [[1]]}}') == tm.MAX_DEPTH
    ok = b'{"timestamp": 1800000000, "x": {"y": [[1]]}}'
    assert tm.Telemetry().ingest(ok, T + 1, 1.0) == "accepted"
