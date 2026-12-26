"""The pages' shared client (sdv/display/static/display.js) run under Node.js against a scripted /telemetry.

The harness gives display.js a fake monotonic clock (performance.now), a fake wall clock (Date.now), fake timers and a
fake fetch, steps them 10 ms at a time and records what the page's render callback is given (every 100 ms tick, after
the page's own expiry), which is what a reader of the page sees. The tests assert what a
reader of the page sees: no value past its 1.5 s age, the 2 s watchdog, a 503 or an error clearing at once, recovery,
a suspend that only the wall clock sees, and the labels. Skipped where Node.js is not installed.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

DISPLAY_JS = Path(__file__).resolve().parent.parent / "sdv" / "display" / "static" / "display.js"
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="Node.js is not on this host")

HARNESS = r"""
'use strict'
const fs = require('fs'), vm = require('vm')
const src = fs.readFileSync(process.argv[2], 'utf8'), sc = JSON.parse(fs.readFileSync(process.argv[3], 'utf8'))
let perf = 0, wall = 1.7e12, id = 0, delivered = null
const timers = []
const later = (f, d, every) => { const t = {id: ++id, at: perf + d, f, every}; timers.push(t); return t.id }
const phase = t => { let p = null; for (const x of sc.phases) if (x.from <= t) p = x; return p }
function answer(t0, signal) {
  const p = phase(t0), w0 = wall
  if (!p || p.kind === 'refuse') return Promise.reject(new Error('refused'))
  return new Promise((res, rej) => {
    signal.addEventListener('abort', () => rej(new Error('aborted')))
    if (p.kind === 'hang') return
    const reply = () => res({status: p.status, json: async () => {
      if (p.status === 200) delivered = {t0, w0, age: (p.body.age_ms || {}).speed_kmh}
      return p.body
    }})
    if (p.delay) later(reply, p.delay); else reply()
  })
}
const ctx = {location: {search: sc.search || '', protocol: 'http:'}, URLSearchParams, AbortController, console,
  performance: {now: () => perf}, Date: {now: () => wall},
  setTimeout: (f, d) => later(f, d), setInterval: (f, d) => later(f, d, d),
  clearTimeout: i => { const k = timers.findIndex(t => t.id === i); if (k >= 0) timers.splice(k, 1) },
  fetch: (url, o) => {
    if (url !== '/telemetry' || (o.method && o.method !== 'GET')) throw new Error('bad request ' + url)
    return answer(perf, o.signal)
  }}
vm.createContext(ctx)
const DS = vm.runInContext(src + '\n;DS', ctx)
;(async () => {
  const out = []
  DS.start(v => {
    const keys = Object.keys(v.values).sort()
    out.push({t: perf, status: v.status, quality: v.quality, kind: v.kind, snapshot: v.snapshot, demo: v.demo, keys, beats: v.beats,
      trueAge: keys.length && delivered && typeof delivered.age === 'number' ? delivered.age + perf - delivered.t0 : null,
      trueWallAge: keys.length && delivered && typeof delivered.age === 'number' ? delivered.age + wall - delivered.w0 : null,
      mode: DS.fmt('mode', v.values.mode), speed: DS.fmt('speed_kmh', v.values.speed_kmh), old: v.takeoverOld, stale: v.stale,
      hazard: DS.fmt('hazard', v.values.hazard), estop: DS.fmt('estop', v.values.estop)})
  })
  while (perf < sc.run) {
    perf += 10
    for (const e of sc.events || []) if (e.at === perf) wall += e.wall
    if (!sc.frozenWall) wall += 10
    for (const t of timers.slice().sort((a, b) => a.at - b.at)) {
      if (t.at > perf || !timers.includes(t)) continue
      if (t.every) t.at += t.every; else timers.splice(timers.indexOf(t), 1)
      t.f()
    }
    for (let i = 0; i < 3; i++) await new Promise(r => setImmediate(r))
  }
  process.stdout.write(JSON.stringify(sc.scale ? DS.scale : out))
})()
"""

T = 1.7e9


def body(age: int = 300, **extra: Any) -> Dict[str, Any]:
    """A 200 answer of the service's form with speed (and whatever else is given) at the same age."""
    values = {"speed_kmh": 12.5, **extra}
    b: Dict[str, Any] = {"schema_version": 2, "input_version": 2, "timestamp": T, "seq": 1, "source": "replay:seed=1",
                         "age_ms": {k: age for k in values}, "origin": {}, "heartbeat": {}, "heartbeat_age_ms": {},
                         "stale": [], "invalid": []}
    b.update(values)
    return b


def ok(start: int, age: int = 300, delay: int = 0, **extra: Any) -> Dict[str, Any]:
    return {"from": start, "kind": "ok", "status": 200, "body": body(age, **extra), "delay": delay}


def run(tmp_path: Path, phases: List[Dict[str, Any]], run_ms: int, events: Optional[List[Dict[str, int]]] = None,
        search: str = "", scale: bool = False) -> Any:
    harness, scenario = tmp_path / "harness.js", tmp_path / "scenario.json"
    harness.write_text(HARNESS, encoding="utf-8")
    scenario.write_text(json.dumps({"phases": phases, "run": run_ms, "events": events or [], "search": search, "scale": scale}),
                        encoding="utf-8")
    out = subprocess.run([NODE or "node", str(harness), str(DISPLAY_JS), str(scenario)], capture_output=True,
                         encoding="utf-8", timeout=120)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def between(samples: List[Dict[str, Any]], lo: int, hi: int) -> List[Dict[str, Any]]:
    return [s for s in samples if lo <= s["t"] < hi]


# --- the dial's end -------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("search,want", [
    ("", 100), ("?demo", 100), ("?scale=10", 10), ("?demo&scale=20", 20), ("?scale=60", 60), ("?scale=200", 200),
    ("?scale=", 100), ("?scale=0", 100), ("?scale=-10", 100), ("?scale=15", 100), ("?scale=1e9", 100), ("?scale=x", 100), ("?scale=NaN", 100)])
def test_the_dial_ends_at_road_speeds_unless_another_end_is_asked_for(tmp_path, search, want):
    assert run(tmp_path, [ok(0)], 10, search=search, scale=True) == want


@pytest.mark.parametrize("speed,want", [(0, "0.0"), (12.5, "12.5"), (31.04, "31.1"), (50.1, "50.1"), (0.01, "0.1"), (300, "300.0")])
def test_the_speed_is_never_shown_below_the_one_received(tmp_path, speed, want):
    """UN R39, 5.4: up to the next tenth."""
    assert {s["speed"] for s in run(tmp_path, [ok(0, 100, speed_kmh=speed)], 500) if s["keys"]} == {want}


# --- age limits ------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("age", [0, 300, 1200, 1499])
def test_no_value_is_shown_at_or_past_its_age_limit(tmp_path, age):
    samples = run(tmp_path, [ok(0, age), {"from": 1000, "kind": "refuse"}], 4000)
    shown = [s for s in samples if s["keys"]]
    for s in shown:
        assert s["trueAge"] < 1500, s
    if age <= 1200:
        assert between(shown, 0, 1000)
    assert not [s for s in samples if s["t"] >= 2600 and s["keys"]]


def test_the_watchdog_clears_the_page_within_two_seconds(tmp_path):
    samples = run(tmp_path, [ok(0, 100), {"from": 1000, "kind": "refuse"}], 4000)
    lost = [s["t"] for s in samples if s["status"] == "lost"]
    assert lost and lost[0] <= 1000 + 2000
    assert all(s["status"] == "lost" and not s["keys"] for s in samples if s["t"] >= lost[0])


def test_a_request_that_never_answers_is_aborted_and_the_page_goes_lost(tmp_path):
    samples = run(tmp_path, [ok(0, 100), {"from": 500, "kind": "hang"}], 4000)
    assert not [s for s in samples if s["t"] >= 500 + 1500 and s["keys"]]
    assert [s for s in between(samples, 500, 500 + 2100) if s["status"] == "lost"]


def test_no_lost_flash_while_the_first_answer_is_slow(tmp_path):
    samples = run(tmp_path, [ok(0, 100, delay=600)], 1500)
    assert not [s for s in between(samples, 0, 700) if s["status"] == "lost"]
    assert [s for s in samples if s["status"] == "live" and s["keys"]]


# --- answers other than 200 ------------------------------------------------------------------------------------------

def test_a_503_clears_every_value_at_once(tmp_path):
    no_data = {"from": 500, "kind": "ok", "status": 503,
               "body": {"schema_version": 2, "error": "no-fresh-data", "stale": ["speed_kmh"]}}
    samples = run(tmp_path, [ok(0, 100), no_data], 2000)
    assert between(samples, 0, 500)[-1]["keys"] == ["speed_kmh"]
    for s in between(samples, 700, 2000):
        assert s["keys"] == [] and s["status"] == "nodata" and s["quality"] != "lost", s


def test_an_error_answer_clears_at_once_and_is_never_good(tmp_path):
    """After 3 s of good answers the window is still mostly good; the first error must not read as a good link."""
    error = {"from": 3000, "kind": "ok", "status": 500, "body": {}}
    samples = run(tmp_path, [ok(0, 100), error], 4000)
    assert between(samples, 2800, 3000)[-1]["quality"] == "good"
    for s in between(samples, 3200, 4000):
        assert s["keys"] == [] and s["quality"] != "good", s


def test_the_page_recovers_by_itself(tmp_path):
    samples = run(tmp_path, [ok(0, 100), {"from": 500, "kind": "refuse"}, ok(3000, 100)], 5000)
    assert [s for s in between(samples, 2500, 3000) if s["status"] == "lost" and not s["keys"]]
    assert [s for s in between(samples, 3000, 3500) if s["status"] == "live" and s["keys"] == ["speed_kmh"]]


# --- the wall clock ---------------------------------------------------------------------------------------------------

def test_a_suspend_seen_only_by_the_wall_clock_clears_the_page(tmp_path):
    """The monotonic clock stands still across a 5 s suspend; the wall clock jumps. Nothing held from before is shown."""
    samples = run(tmp_path, [ok(0, 100), {"from": 1000, "kind": "refuse"}], 2000, events=[{"at": 1000, "wall": 5000}])
    for s in between(samples, 1000 + 110, 2000):
        assert s["keys"] == [] and s["status"] == "lost", s


def test_a_short_suspend_drops_values_by_their_wall_deadline(tmp_path):
    """A 1.2 s suspend: shorter than the watchdog, longer than what is left of the values' 1.5 s."""
    samples = run(tmp_path, [ok(0, 300), {"from": 1000, "kind": "refuse"}], 2000, events=[{"at": 1000, "wall": 1200}])
    for s in samples:
        if s["keys"]:
            assert s["trueWallAge"] < 1500, s
    assert [s for s in between(samples, 1000, 1200) if s["keys"] == [] and s["status"] != "lost"]


def test_a_wall_clock_step_back_keeps_the_monotonic_limit(tmp_path):
    samples = run(tmp_path, [ok(0, 300), {"from": 1000, "kind": "refuse"}], 4000, events=[{"at": 1000, "wall": -60000}])
    for s in samples:
        if s["keys"]:
            assert s["trueAge"] < 1500, s
    assert [s for s in between(samples, 1000, 3000) if s["status"] == "lost"]


# --- the driving mode ---------------------------------------------------------------------------------------------------

TAKE_OVER = "請立即接手"


@pytest.mark.parametrize("after", [{"kind": "refuse"}, {"kind": "hang"}, {"kind": "ok", "status": 500, "body": {}},
                                   {"kind": "ok", "status": 503, "body": {"error": "no-fresh-data", "stale": []}},
                                   {"kind": "ok", "status": 200, "body": body(100)}, {"kind": "ok", "status": 200, "body": body(100, mode="?")},
                                   {"kind": "ok", "status": 200, "body": dict(body(100, mode="autonomous"), age_ms={"mode": 1500})}])
def test_a_takeover_stays_on_the_page_whatever_is_lost(tmp_path, after):
    samples = run(tmp_path, [ok(0, 100, mode="takeover"), {"from": 1000, **after}], 6000)
    assert between(samples, 200, 1000)[0]["mode"] == TAKE_OVER and not between(samples, 200, 1000)[0]["old"]
    assert all(s["mode"] == TAKE_OVER for s in between(samples, 200, 6001))
    late = between(samples, 3200, 6001)
    assert late and all(s["old"] and "mode" in s["stale"] for s in late)


@pytest.mark.parametrize("mode,shown", [("manual", "手動"), ("autonomous", "駕駛輔助")])
def test_only_another_mode_ends_a_takeover_and_that_one_ages_out(tmp_path, mode, shown):
    samples = run(tmp_path, [ok(0, 100, mode="takeover"), {"from": 1000, "kind": "refuse"}, ok(4000, 100, mode=mode),
                             {"from": 5000, "kind": "refuse"}], 8000)
    assert between(samples, 3800, 4000)[0]["mode"] == TAKE_OVER
    assert {s["mode"] for s in between(samples, 4300, 5000)} == {shown} and not between(samples, 4300, 5000)[0]["old"]
    assert {s["mode"] for s in between(samples, 7000, 8000)} == {"—"}


def test_a_takeover_that_is_old_already_is_shown_as_old(tmp_path):
    samples = run(tmp_path, [ok(0, 90000, mode="takeover")], 600)
    late = between(samples, 200, 600)
    assert late and all(s["mode"] == TAKE_OVER and s["old"] and s["keys"] == ["mode"] for s in late)


@pytest.mark.parametrize("hazard,shown", [("on", "警示燈 開"), ("off", "警示燈 關"), (None, "警示燈 —"), (True, "警示燈 —")])
def test_the_hazard_lights_are_on_off_or_unknown(tmp_path, hazard, shown):
    samples = run(tmp_path, [ok(0, 100, **({} if hazard is None else {"hazard": hazard})), {"from": 1000, "kind": "refuse"}], 4000)
    assert {s["hazard"] for s in between(samples, 200, 1000)} == {shown}
    assert {s["hazard"] for s in between(samples, 3200, 4000)} == {"警示燈 —"}


# --- heartbeats --------------------------------------------------------------------------------------------------------

def test_a_heartbeat_turns_late_at_its_own_limit(tmp_path):
    b = ok(0, 100)
    b["body"]["heartbeat"], b["body"]["heartbeat_age_ms"] = {"orin": "ok"}, {"orin": 2500}
    samples = run(tmp_path, [b, {"from": 50, "kind": "refuse"}], 1500)
    assert [s for s in samples if s["t"] < 400 and s["beats"]["orin"] == "ok"]
    assert all(s["beats"]["orin"] != "ok" for s in samples if s["t"] >= 500)


@pytest.mark.parametrize("sent,shown", [
    ({"pi4": "ok", "cluster": "ok"}, ("ok", "ok")), ({"pi4": "ok", "cluster": "late"}, ("ok", "gone")), ({"pi4": "ok"}, ("ok", "unknown")),
    ({"pi4": "late", "cluster": "late"}, ("late", "unknown")), ({"pi4": "late", "cluster": "ok"}, ("late", "unknown")), ({}, ("unknown", "unknown"))])
def test_the_page_names_the_cluster_or_the_board_never_both(tmp_path, sent, shown):
    b = ok(0, 100)
    b["body"]["heartbeat"], b["body"]["heartbeat_age_ms"] = sent, {k: 100 for k, v in sent.items() if v == "ok"}
    samples = run(tmp_path, [b], 1000)
    assert {(s["beats"]["pi4"], s["beats"]["cluster"]) for s in between(samples, 200, 1000)} == {shown}


# --- the formal mode and the labels ------------------------------------------------------------------------------------

def test_the_formal_mode_never_shows_the_demo(tmp_path):
    samples = run(tmp_path, [{"from": 0, "kind": "refuse"}], 3000)
    assert all(not s["demo"] and s["keys"] == [] and s["kind"] is None for s in samples)
    assert samples[-1]["status"] == "lost"


@pytest.mark.parametrize("source,kind", [("replay:seed=1", "sim"), ("replay:run.jsonl", "replay"),
                                         ("orin:databroker", "vehicle"), ("orin", "unlabelled"),
                                         ("carla", "unlabelled"), (None, "unlabelled")])
def test_each_source_is_labelled_by_its_prefix(tmp_path, source, kind):
    b = ok(0, 100)
    if source is None:
        del b["body"]["source"]
    else:
        b["body"]["source"] = source
    samples = run(tmp_path, [b], 300)
    assert {s["kind"] for s in samples if s["keys"]} == {kind}


@pytest.mark.parametrize("source,want", [
    ("replay:twin-snapshot=20261224T0142Z", "雲端分身 2026-12-24 01:42 UTC"), ("replay:local-run=20261224T2359Z", "本機執行 2026-12-24 23:59 UTC"),
    ("replay:twin-snapshot=20261224T0142Z/car=3", "雲端分身 2026-12-24 01:42 UTC · 車 3"),
    ("replay:twin-snapshot=20261224T0142Z/car=4", "雲端分身 時間不明"),
    ("replay:twin-snapshot=", "雲端分身 時間不明"), ("replay:local-run=20261324T0142Z", "本機執行 時間不明"),
    ("replay:twin-snapshot=20261224T0142Z1", "雲端分身 時間不明"), ("replay:twin-snapshot=20261224T2442Z", "雲端分身 時間不明"),
    ("replay:twin-snapshots", None), ("replay:seed=1", None), ("orin:databroker", None), ("twin-snapshot=20261224T0142Z", None)])
def test_a_snapshot_says_whose_it_is_and_when_and_is_never_the_vehicle_s(tmp_path, source, want):
    b = ok(0, 100)
    b["body"]["source"] = source
    shown = [s for s in run(tmp_path, [b], 300) if s["keys"]]
    assert shown and {s["snapshot"] for s in shown} == {want}
    assert {s["kind"] == "snapshot" for s in shown} == {want is not None}


def test_an_absent_or_unknown_estop_is_never_released(tmp_path):
    for estop in (None, "off", "Released"):
        extra = {} if estop is None else {"estop": estop}
        samples = run(tmp_path, [ok(0, 100, **extra)], 300)
        assert all("estop" not in s["keys"] and s["estop"] == "—" for s in samples), estop


def test_a_v1_mode_named_like_an_object_property_is_shown_as_text(tmp_path):
    b = ok(0, 100, mode="constructor")
    b["body"]["input_version"] = 1
    samples = run(tmp_path, [b], 300)
    assert {s["mode"] for s in samples if "mode" in s["keys"]} == {"constructor"}


def test_a_v1_mode_with_a_format_character_is_dropped(tmp_path):
    b = ok(0, 100, mode="manual‮")
    b["body"]["input_version"] = 1
    samples = run(tmp_path, [b], 300)
    assert all("mode" not in s["keys"] for s in samples)
