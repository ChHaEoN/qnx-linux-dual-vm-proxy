"""The Display's replay source (sdv/display/replay.py) and the seeded drive the pages share with it.

samples/drive-fixture.json holds replay.drive's output for fixed seeds and times. Python must reproduce it, and so must
display.js's drive when Node.js is on the host (the page's demo and a replay must show the same values at one moment).

What this does NOT show: any vehicle signal (every value here is simulated), the pages' rendering, or any timing figure;
the two timed cases below only check that writing stops or keeps its order, not how fast.
"""
import json
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
DISPLAY = HERE.parent / "sdv" / "display"
FIXTURE = DISPLAY / "samples" / "drive-fixture.json"

_saved = sys.dont_write_bytecode
sys.dont_write_bytecode = True
if str(DISPLAY) not in sys.path:
    sys.path.insert(0, str(DISPLAY))
import replay  # noqa: E402
import telemetry as tm  # noqa: E402

sys.dont_write_bytecode = _saved

CASES = json.loads(FIXTURE.read_text(encoding="utf-8"))["cases"]


# --- the seeded drive ---------------------------------------------------------------------------------------------

def test_python_reproduces_the_fixture():
    for c in CASES:
        assert replay.drive(c["seed"], c["t"]) == c["drive"], (c["seed"], c["t"])


NODE_RUNNER = r"""
const fs = require('fs'), vm = require('vm')
const [src, fixture] = process.argv.slice(2)
globalThis.location = {protocol: 'http:', search: ''}
vm.runInThisContext(fs.readFileSync(src, 'utf8') + '\nglobalThis.DS = DS', {filename: 'display.js'})
const cases = JSON.parse(fs.readFileSync(fixture, 'utf8')).cases
process.stdout.write(JSON.stringify(cases.map(c => DS.drive(c.seed, c.t))))
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is not on this host")
def test_the_pages_drive_reproduces_the_fixture(tmp_path):
    runner = tmp_path / "run.js"
    runner.write_text(NODE_RUNNER, encoding="utf-8")
    out = subprocess.run([shutil.which("node") or "node", str(runner), str(DISPLAY / "static" / "display.js"), str(FIXTURE)],
                         capture_output=True, timeout=60, check=True)
    got = json.loads(out.stdout)
    assert len(got) == len(CASES)
    for c, g in zip(CASES, got):
        assert g == c["drive"], (c["seed"], c["t"])


def test_mulberry32_is_unsigned_32_bit_and_repeatable():
    a, b = replay.mulberry32(1), replay.mulberry32(1)
    xs = [a() for _ in range(1000)]
    assert xs == [b() for _ in range(1000)]
    assert all(0 <= x < 1 for x in xs)
    assert replay.mulberry32(2**32 + 1)() == replay.mulberry32(1)()


def test_rounding_is_half_up_like_the_page():
    assert replay._r2(0.125) == 0.13
    assert replay._r2(-0.125) == -0.12


@pytest.mark.parametrize("u,gear,mode,estop", [(0, "P", "manual", "released"), (9.9, "P", "manual", "released"),
                                              (10, "D", "autonomous", "released"), (49.9, "D", "autonomous", "released"),
                                              (50, "D", "takeover", "released"), (54.9, "D", "takeover", "released"),
                                              (55, "D", "manual", "engaged"), (64.9, "D", "manual", "engaged"),
                                              (65, "R", "manual", "released"), (75, "D", "manual", "released")])
def test_the_drive_phases(u, gear, mode, estop):
    v = replay.drive(1, 1800000000 - 1800000000 % 120 + u)["values"]
    assert (v["gear"], v["mode"], v["estop"]) == (gear, mode, estop)
    assert v["hazard"] == ("on" if estop == "engaged" else "off")


def test_the_last_ten_seconds_lose_the_battery_and_the_pi4_with_its_cluster():
    base = 1800000000 - 1800000000 % 120
    for u in (110, 115, 119.9):
        d = replay.drive(1, base + u)
        assert "battery_pct" not in d["values"]
        assert d["boards"] == ["orin", "pi5"]
    assert "battery_pct" in replay.drive(1, base + 109.9)["values"]


def test_every_drive_value_passes_the_checks():
    for s in (0, 1, 99):
        for i in range(2400):
            v = replay.drive(s, i * 0.05)["values"]
            for k, x in v.items():
                assert tm.check_value(k, x, 2), (s, i, k, x)


def test_the_estop_stop_comes_to_rest():
    base = 1800000000 - 1800000000 % 120
    speeds = [replay.drive(1, base + 55 + i * 0.25)["values"]["speed_kmh"] for i in range(40)]
    assert speeds == sorted(speeds, reverse=True)
    assert speeds[-1] == 0


# --- records and the file -----------------------------------------------------------------------------------------

def test_a_seeded_record_is_accepted_with_every_field_fresh():
    t = 1800000000.0
    make = replay.seeded(1, [])
    raw = json.dumps(make(t + 20, 1)).encode()
    s = tm.Telemetry()
    assert s.ingest(raw, t + 20.05, 10.0) == "accepted"
    status, body = s.snapshot(10.0)
    assert status == 200
    assert body["source"] == "replay:seed=1"
    assert set(tm.V2_FIELDS) <= set(body)
    assert set(body["heartbeat"]) == set(replay.BOARDS)


def test_drop_leaves_the_field_and_its_sample_time_out():
    rec = replay.seeded(1, ["speed_kmh", "estop"])(1800000020.0, 3)
    assert "speed_kmh" not in rec and "estop" not in rec
    assert "speed_kmh" not in rec["sampled_at"] and "estop" not in rec["origin"]
    assert rec["seq"] == 3


def test_the_malformed_record_is_refused():
    assert tm.Telemetry().ingest(replay.MALFORMED, 1800000000.0, 1.0) == "not-json"


def test_write_atomic_replaces_and_leaves_no_temporary(tmp_path):
    out = tmp_path / "telemetry.json"
    replay.write_atomic(out, b"one")
    replay.write_atomic(out, b"two")
    assert out.read_bytes() == b"two"
    assert [p.name for p in tmp_path.iterdir()] == ["telemetry.json"]


def test_a_rename_refused_throughout_skips_the_record_and_leaves_no_temporary(tmp_path, monkeypatch):
    out = tmp_path / "telemetry.json"
    replay.write_atomic(out, b"one")

    def refuse(src, dst):
        raise PermissionError("held")
    monkeypatch.setattr(replay, "WRITE_WAIT_S", 0.05)
    monkeypatch.setattr(replay.os, "replace", refuse)
    assert replay.write_atomic(out, b"two") is False
    assert out.read_bytes() == b"one"
    assert [p.name for p in tmp_path.iterdir()] == ["telemetry.json"]


def test_a_rename_refused_for_a_moment_still_writes(tmp_path, monkeypatch):
    out = tmp_path / "telemetry.json"
    real, calls = replay.os.replace, []

    def refuse_twice(src, dst):
        calls.append(1)
        if len(calls) <= 2:
            raise PermissionError("held")
        real(src, dst)
    monkeypatch.setattr(replay.os, "replace", refuse_twice)
    assert replay.write_atomic(out, b"two") is True
    assert out.read_bytes() == b"two" and len(calls) == 3


def test_other_write_errors_are_raised(tmp_path):
    with pytest.raises(OSError):
        replay.write_atomic(tmp_path / "missing" / "telemetry.json", b"x")


def test_the_replay_goes_on_after_a_refused_record(tmp_path, monkeypatch, capsys):
    calls = []

    def flaky(path, data):
        calls.append(data)
        return len(calls) != 2
    monkeypatch.setattr(replay, "write_atomic", flaky)
    assert replay.main(["--out", str(tmp_path / "telemetry.json"), "--rate", "10", "--duration", "0.55"]) == 0
    assert len(calls) >= 4
    assert "record 2 not written" in capsys.readouterr().err


def test_once_reports_a_refused_record(tmp_path, monkeypatch):
    monkeypatch.setattr(replay, "write_atomic", lambda path, data: False)
    assert replay.main(["--out", str(tmp_path / "telemetry.json"), "--once"]) == 1


def test_a_reader_sees_whole_records_only(tmp_path):
    out = tmp_path / "telemetry.json"
    stop = threading.Event()
    seen, bad = [], []

    def reader():
        while not stop.is_set():
            try:
                raw = out.read_bytes()
            except OSError:
                continue
            try:
                seen.append(json.loads(raw)["seq"])
            except ValueError:
                bad.append(raw)

    t = threading.Thread(target=reader)
    t.start()
    try:
        make = replay.seeded(1, [])
        for seq in range(1, 201):
            replay.write_atomic(out, json.dumps(make(1800000000.0 + seq / 10, seq)).encode())
    finally:
        stop.set()
        t.join(10)
    assert bad == []
    assert seen == sorted(seen)


def test_once_writes_one_record_that_is_accepted(tmp_path):
    out = tmp_path / "telemetry.json"
    assert replay.main(["--seed", "3", "--out", str(out), "--once"]) == 0
    rec = json.loads(out.read_bytes())
    assert rec["seq"] == 1 and rec["source"] == "replay:seed=3"
    assert tm.Telemetry().ingest(out.read_bytes(), time.time(), 1.0) == "accepted"


@pytest.mark.parametrize("rate", ["4.9", "10.1", "0"])
def test_the_rate_must_be_5_to_10(rate, tmp_path):
    with pytest.raises(SystemExit) as e:
        replay.main(["--rate", rate, "--out", str(tmp_path / "t.json"), "--once"])
    assert e.value.code == 2


def test_freeze_stops_the_writes(tmp_path):
    out = tmp_path / "telemetry.json"
    replay.main(["--out", str(out), "--rate", "10", "--freeze-after", "0.15", "--duration", "1.0"])
    assert 1 <= json.loads(out.read_bytes())["seq"] <= 3


def test_a_recording_is_replayed_with_its_spacing_and_marked_a_replay(tmp_path):
    src = tmp_path / "drive.jsonl"
    lines = ["# a comment", ""]
    for i in range(3):
        t = 1700000000.0 + i * 0.2
        lines.append(json.dumps({"schema_version": 2, "seq": 90 + i, "source": "vehicle", "timestamp": t, "speed_kmh": 5.0 + i,
                                 "estop": "released", "sampled_at": {"speed_kmh": t - 0.05, "estop": t},
                                 "origin": {"speed_kmh": "vss:Vehicle.Speed", "estop": "x"}, "heartbeat": {"orin": t}}))
    src.write_text("\n".join(lines) + "\n", encoding="utf-8")
    recs = list(replay.recording(src, 1800000000.0, ["estop"]))
    assert [r["seq"] for r in recs] == [1, 2, 3]
    assert [round(r["timestamp"] - 1800000000.0, 6) for r in recs] == [0.0, 0.2, 0.4]
    assert all(r["source"] == "replay:drive.jsonl" for r in recs)
    assert round(recs[1]["sampled_at"]["speed_kmh"] - recs[1]["timestamp"], 6) == -0.05
    assert all("estop" not in r and "estop" not in r["sampled_at"] and "estop" not in r["origin"] for r in recs)
    assert recs[0]["origin"]["speed_kmh"] == "vss:Vehicle.Speed"


def test_a_recording_with_a_v1_record_is_refused(tmp_path):
    src = tmp_path / "old.jsonl"
    src.write_text(json.dumps({"timestamp": 1700000000.0, "speed_kmh": 5.0, "mode": "x"}) + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="old.jsonl:1: not a v2 record"):
        list(replay.recording(src, 1800000000.0, []))


def test_a_recording_name_outside_the_source_alphabet_still_makes_a_valid_source(tmp_path):
    src = tmp_path / "run (1) 試.jsonl"
    src.write_text(json.dumps({"schema_version": 2, "seq": 1, "source": "x", "timestamp": 1700000000.0,
                               "speed_kmh": 5.0}) + "\n", encoding="utf-8")
    rec = next(replay.recording(src, 1800000000.0, []))
    assert rec["source"] == "replay:run__1___.jsonl"
    assert tm.Telemetry().ingest(json.dumps(rec).encode(), 1800000000.1, 1.0) == "accepted"


def test_an_empty_recording_is_refused(tmp_path):
    src = tmp_path / "empty.jsonl"
    src.write_text("# nothing\n", encoding="utf-8")
    with pytest.raises(ValueError):
        list(replay.recording(src, 1800000000.0, []))
