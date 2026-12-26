"""Static checks of the Display's pages (sdv/display/static) against the service and its rules.

The pages' tables (fields, ranges, enums, boards, age limits) must equal telemetry.py's; the pages must run under the
service's CSP (no inline script, style or handler), load nothing from another origin, send nothing but GET /telemetry,
and write values through textContent. mapping.yaml must name every field. The pages' own behaviour (expiry, watchdog,
recovery) was checked by hand in a browser; tests here read the files only.

What this does NOT show: how a browser renders the pages, the 800x480 layout on a real panel, or any vehicle signal.
"""
import json
import re
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
DISPLAY = HERE.parent / "sdv" / "display"
STATIC = DISPLAY / "static"

_saved = sys.dont_write_bytecode
sys.dont_write_bytecode = True
if str(DISPLAY) not in sys.path:
    sys.path.insert(0, str(DISPLAY))
import server as srv  # noqa: E402
import telemetry as tm  # noqa: E402

sys.dont_write_bytecode = _saved

JS = {p.name: p.read_text(encoding="utf-8") for p in STATIC.glob("*.js")}
HTML = {p.name: p.read_text(encoding="utf-8") for p in STATIC.glob("*.html")}
CSS = {p.name: p.read_text(encoding="utf-8") for p in STATIC.glob("*.css")}
DISPLAY_JS = JS["display.js"]


def js_const(name):
    m = re.search(r"\b" + name + r" = (\{[^\n]*\}|\[[^\n]*\])", DISPLAY_JS)
    assert m, name
    text = re.sub(r"(\w+):", r'"\1":', m.group(1)).replace("'", '"')
    return json.loads(text)


def js_number(name):
    m = re.search(r"\b" + name + r" = (\d+)", DISPLAY_JS)
    assert m, name
    return int(m.group(1))


# --- the page's tables equal telemetry.py's ------------------------------------------------------------------------

def test_fields_boards_ranges_and_enums_match():
    assert tuple(js_const("FIELDS")) == tm.V2_FIELDS
    assert tuple(js_const("BOARDS")) == tm.BOARDS
    assert {k: tuple(v) for k, v in js_const("NUMBERS").items()} == {k: tuple(v) for k, v in tm.NUMBERS.items()}
    assert {k: tuple(v) for k, v in js_const("ENUMS").items()} == {k: tuple(v) for k, v in tm.ENUMS.items()}


def test_age_limits_match():
    assert js_number("MAX_AGE_MS") == round(tm.MAX_AGE_S * 1000)
    assert js_number("BEAT_MAX_AGE_MS") == round(tm.HEARTBEAT_MAX_AGE_S * 1000)
    assert js_number("V1_MODE_MAX") == tm.V1_MODE_MAX
    assert js_number("WATCHDOG_MS") == 2000


def test_the_page_drops_a_value_before_its_age_limit():
    # until = t0 + limit - age - one render tick: a value never stays on screen past its limit
    assert "until: t0 + MAX_AGE_MS - a - TICK_MS" in DISPLAY_JS
    assert "until: t0 + BEAT_MAX_AGE_MS - a - TICK_MS" in DISPLAY_JS
    assert "now - st.lastOk > WATCHDOG_MS - TICK_MS" in DISPLAY_JS


def test_the_formal_page_never_falls_back_to_the_demo():
    assert "const demo = location.protocol === 'file:' || params.has('demo')" in DISPLAY_JS
    # the demo is started in one place only, under `if (demo)`; nothing else calls it
    assert len(re.findall(r"demoTick\(\);", DISPLAY_JS)) == 1
    assert DISPLAY_JS.count("setInterval(demoTick") == 1
    assert "if (demo) { demoTick(); setInterval(demoTick, TICK_MS) } else poll()" in DISPLAY_JS


# --- CSP, origins, and what the pages send --------------------------------------------------------------------------

@pytest.mark.parametrize("name", sorted(HTML))
def test_no_inline_script_style_or_handler(name):
    html = HTML[name]
    for tag in re.findall(r"<script\b[^>]*>", html):
        assert re.search(r'\bsrc="[a-z]+\.js"', tag), tag
    assert re.findall(r"<script\b[^>]*>([^<]+)</script>", html) == []
    assert "<style" not in html
    assert not re.search(r"\sstyle=", html)
    assert not re.search(r"\son[a-z]+=", html, re.I)
    assert "javascript:" not in html


@pytest.mark.parametrize("name", sorted({**JS, **HTML, **CSS}))
def test_nothing_is_loaded_from_another_origin(name):
    text = {**JS, **HTML, **CSS}[name]
    assert not re.search(r"https?:|//[a-z0-9.-]+\.[a-z]{2,}/", text, re.I), name
    assert "@import" not in text and "@font-face" not in text
    assert re.findall(r"url\(([^)]*)\)", text) == ["#sky"] * text.count("url(")  # only the cover's own gradient


def test_the_only_request_is_get_telemetry():
    calls = re.findall(r"\bfetch\(([^)]*)\)", "\n".join(JS.values()))
    assert calls == ["'/telemetry', {cache: 'no-store', credentials: 'omit', signal: ctl.signal}"]
    every = "\n".join(JS.values())
    for word in ("XMLHttpRequest", "WebSocket", "EventSource", "sendBeacon", "method:", "localStorage", "sessionStorage",
                 "document.cookie", "postMessage", "eval(", "new Function"):
        assert word not in every, word


def test_values_reach_the_page_through_text_only():
    every = "\n".join(JS.values())
    for word in ("outerHTML", "insertAdjacentHTML", "document.write", "createContextualFragment"):
        assert word not in every, word
    # one innerHTML: the laptop gauge's scale, built from numbers in laptop.js before any telemetry arrives
    assert every.count("innerHTML") == 1
    assert "$('gauge').innerHTML = svg" in JS["laptop.js"]


def test_the_laptop_page_names_the_dial_s_end_in_every_state_and_draws_it_by_the_same_number():
    js = JS["laptop.js"]
    assert "const scale = DS.scale\n" in js
    hint = js[js.index("set($('hint')"):js.index("set($('speed')")]
    assert hint.rstrip().endswith(") + ' · 速度刻度上限 ' + scale + ' km/h')")          # after the choice of the state's own words
    assert "(i / 5) * scale / 10" in js and "100 * x.speed_kmh / scale" in js


def test_the_laptop_page_prints_a_snapshot_s_source_and_time_and_never_as_live():
    js = JS["laptop.js"]
    status = js[js.index("status.className ="):js.index("set($('hint')")]
    assert "v.kind === 'snapshot' ? 'replay' : 'live'" in status                        # not the live colour
    # the snapshot's words come before, and in place of, the connection's quality
    assert status.index("DS.KIND.snapshot + ' · ' + v.snapshot") < status.index("DS.QUALITY[v.quality]")
    assert "snapshot: '快照（非即時、非車端） · ' + v.snapshot" in js
    assert "v.snapshot || ''" in JS["cluster.js"] and "#src.snapshot" in CSS["cluster.css"]


def test_the_cluster_page_has_no_entertainment_or_input():
    html = HTML["cluster.html"]
    for word in ("<audio", "<video", "<input", "<form", "<a ", "<iframe"):
        assert word not in html, word
    assert html.count("<button") == 1  # the diagnostic view


def test_the_cluster_screen_is_800_by_480_and_never_scrolls():
    css = CSS["cluster.css"]
    assert re.search(r"#screen\{[^}]*width:800px;height:480px;overflow:hidden", css)
    assert re.search(r"html,body\{[^}]*overflow:hidden", css)


def test_the_cluster_button_is_at_least_48_px():
    m = re.search(r"\nbutton\{[^}]*min-width:(\d+)px;min-height:(\d+)px", CSS["cluster.css"])
    assert m and int(m.group(1)) >= 48 and int(m.group(2)) >= 48


def test_both_pages_say_unknown_when_there_is_no_estop():
    assert "無有效狀態，不代表安全" in JS["cluster.js"] and "無有效狀態，不代表安全" in JS["laptop.js"]
    assert "無有效狀態，不代表安全" in HTML["cluster.html"] and "無有效狀態，不代表安全" in HTML["index.html"]
    assert "狀態未知" in JS["cluster.js"] and "急停狀態未知" in JS["laptop.js"]


def test_both_pages_draw_a_takeover_in_the_alarm_colour_and_say_when_it_is_old():
    for page in ("cluster", "laptop"):
        assert "#mode.takeover{background:#d6332a" in CSS[page + ".css"] and "#hazard.on{" in CSS[page + ".css"]
        assert "v.takeoverOld ? DS.OLD" in JS[page + ".js"]
        assert 'id="hazard"' in HTML[{"cluster": "cluster.html", "laptop": "index.html"}[page]]


def test_a_missing_value_is_a_dash_never_zero():
    assert "if (v === undefined || v === null) return '—'" in DISPLAY_JS


def test_the_demo_badge_is_always_drawn_in_demo():
    assert "document.body.classList.toggle('demo', DS.demo)" in JS["cluster.js"]
    assert "document.body.classList.toggle('demo', DS.demo)" in JS["laptop.js"]
    assert "body.demo #demoMark{display:block}" in CSS["cluster.css"]
    assert "body.demo #demoBanner{display:block}" in CSS["laptop.css"]


# --- the service serves exactly these files -------------------------------------------------------------------------

def test_every_static_file_is_served_and_nothing_else():
    served = {rel for rel, _ in srv.ASSETS.values()}
    on_disk = {"static/" + p.name for p in STATIC.iterdir()}
    assert on_disk <= served
    assert served - on_disk == {"schema/telemetry-v2.schema.json"}


# --- mapping.yaml ---------------------------------------------------------------------------------------------------

def read_mapping():
    out, cur = {}, None
    for line in (DISPLAY / "mapping.yaml").read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if not line.startswith(" "):
            assert line.endswith(":"), line
            cur = line[:-1]
            out[cur] = {}
        else:
            assert line.startswith("  ") and not line.startswith("   "), line
            k, _, v = line.strip().partition(": ")
            out[cur][k] = v
    return out


def test_mapping_names_every_field_and_board_once():
    m = read_mapping()
    top = [ln for ln in (DISPLAY / "mapping.yaml").read_text(encoding="utf-8").splitlines() if ln[:1].isalpha()]
    assert len(top) == len(m)
    assert set(m) == set(tm.V2_FIELDS) | {"heartbeat." + b for b in tm.BOARDS}
    for name, row in m.items():
        assert set(row) == {"status", "vss", "unit", "convert", "sampled", "never"}, name
        assert row["status"] in ("confirmed", "on-change", "option", "by-design", "no-source"), name


def test_mapping_confirms_only_what_the_stack_writes():
    m = read_mapping()
    confirmed = {k for k, r in m.items() if r["status"] == "confirmed"}
    assert confirmed == {"speed_kmh", "gear", "steering_deg", "steering_target_deg"}
    assert {k for k, r in m.items() if r["status"] == "by-design"} == {"heartbeat.orin"}
    assert {k for k, r in m.items() if r["status"] == "on-change"} == {"hazard"}
    assert {k for k, r in m.items() if r["status"] == "option"} == {"mode", "heartbeat.pi5", "heartbeat.pi4", "heartbeat.cluster"}
    assert m["steering_target_deg"]["unit"].startswith("rad")
    for k in confirmed:
        assert m[k]["vss"].startswith("Vehicle."), k
