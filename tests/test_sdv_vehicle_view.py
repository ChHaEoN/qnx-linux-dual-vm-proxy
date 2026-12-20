"""test_sdv_vehicle_view.py -- the vehicle-view app (sdv/apps/vehicle-view).

The app's core runs on stand-ins: no databroker, no Docker, no guest. One test opens the app's real servers on loopback
(the page's TCP port and the feed's UDP port, both ephemeral) and drives them with real datagrams and real HTTP requests.

What it holds: the heartbeat's leaves equal the AppState schema's and the signal file's; ota-lite's own health check passes
against the heartbeat; the feed's accepted datagrams become records the Display's telemetry.py accepts, with the Display's
mapping and the receiver's age backstop; a dropped datagram writes nothing; the target speed is fresh or missing; the
configuration's refusals; the page shows the version and shows values as missing once the feed stops.

Does not demonstrate: kuksa-client against the pinned databroker (the publisher is replaced here), the container image, the
guest, or any timing. Every value is a simulated vehicle value or a documentation value.
"""
from __future__ import annotations

import asyncio
import http.client
import importlib.util
import json
import socket
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
APP_DIR = REPO / "sdv" / "apps" / "vehicle-view"
OTA_DIR = REPO / "sdv" / "ota"
IMAGE_ID = "sha256:" + "ab" * 32


def _load(name: str, path: Path, extra_path: Optional[Path] = None) -> Any:
    if extra_path is not None and str(extra_path) not in sys.path:
        sys.path.insert(0, str(extra_path))
    saved = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec = importlib.util.spec_from_file_location(name, str(path))
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
    finally:
        sys.dont_write_bytecode = saved
    return mod


app = _load("vehicle_view_app_under_test", APP_DIR / "app.py")
health = _load("vehicle_view_health_under_test", OTA_DIR / "ota_health.py", OTA_DIR)
clfeed = app.clfeed
tm = app.tm


def write_build(tmp_path: Path, version: str = "1.0.1", mode: str = "run") -> Path:
    p = tmp_path / "build.json"
    p.write_text(json.dumps({"version": version, "mode": mode}), encoding="utf-8")
    return p


def datagram(seq: int = 1, **kw: Any) -> bytes:
    return clfeed.encode(seq, 1_000_000 * seq, **kw)


def datagram2(seq: int = 1, age_ms: int = 0, **kw: Any) -> bytes:
    return clfeed.encode2(seq, 1_000_000 * seq, age_ms, **kw)


# --- the heartbeat -------------------------------------------------------------------------------------------------------

def test_the_leaves_are_the_schemas_and_the_signal_files():
    schema = json.loads((REPO / "sdv" / "apps" / "hard-brake-hazard" / "appstate.schema.json").read_text(encoding="utf-8"))
    props = list(schema["properties"])
    assert [p for p, _l, _t in app.LEAVES] == props == schema["required"]
    for prop, leaf, dtype in app.LEAVES:
        annotation = schema["properties"][prop]["x-vss-leaf"]
        assert annotation.startswith("AppState.<App>.%s (sensor, %s" % (leaf, dtype)), prop
    vss = json.loads((APP_DIR / "appstate.vss.json").read_text(encoding="utf-8"))
    node = vss["Vehicle"]
    for part in app.BRANCH.split(".")[1:]:
        assert node["children"][part]["type"] == "branch"
        node = node["children"][part]
    assert node["type"] == "branch"
    leaves = node["children"]
    assert sorted(leaves) == sorted(leaf for _p, leaf, _t in app.LEAVES) and len(leaves) == 8
    for _prop, leaf, dtype in app.LEAVES:
        assert leaves[leaf]["type"] == "sensor" and leaves[leaf]["datatype"] == dtype, leaf
    # the data is the generated catalogue's HardBrakeHazard branch, leaf for leaf
    gen = json.loads((REPO / "sdv-out" / "gen" / "vss-databroker.json").read_text(encoding="utf-8"))
    hbh = gen["Vehicle"]["children"]["DualVm"]["children"]["AppState"]["children"]["HardBrakeHazard"]["children"]
    assert leaves == hbh


def test_the_branch_is_the_one_the_updaters_health_check_derives():
    branch, fields = health.leaf_fields(app.APP_NAME)
    assert branch == app.BRANCH
    assert sorted(fields) == sorted(p for p, _v, _t in app.Heartbeat("1.0.0", IMAGE_ID).beat())


class _BeatSource:
    """A databroker stand-in that serves the heartbeat's latest leaves."""

    def __init__(self, hb: Any) -> None:
        self.hb, self.state = hb, "running"

    def read(self, paths: List[str]) -> Dict[str, Any]:
        self.hb.state = self.state
        values = {p: v for p, v, _t in self.hb.beat()}
        return {p: values.get(p) for p in paths}


def _check(hb: Any, state: str = "running", **kw: Any) -> Tuple[bool, str, int]:
    src = _BeatSource(hb)
    src.state = state
    t = [0.0]
    return health.check(src, app.APP_NAME, kw.get("version", "1.0.1"), kw.get("image_id", IMAGE_ID), lambda: "running",
                        lambda: t[0], lambda s: t.__setitem__(0, t[0] + s))


def test_ota_lites_health_check_passes_on_the_heartbeat_of_the_started_image():
    ok, why, count = _check(app.Heartbeat("1.0.1", IMAGE_ID))
    assert ok and count >= health.BEATS, why


def test_the_health_check_refuses_another_version_or_image_and_a_starting_app():
    assert not _check(app.Heartbeat("1.0.1", IMAGE_ID), version="1.0.2")[0]
    assert not _check(app.Heartbeat("1.0.1", IMAGE_ID), image_id="sha256:" + "cd" * 32)[0]
    assert not _check(app.Heartbeat("1.0.1", IMAGE_ID), state="starting")[0]


def test_the_heartbeat_counts_from_one_and_never_asks_for_anything():
    hb = app.Heartbeat("1.0.1", IMAGE_ID)
    first = {p.rsplit(".", 1)[1]: v for p, v, _t in hb.beat()}
    assert first["Seq"] == 1 and first["State"] == "starting" and first["IsHazardRequested"] is False
    assert first["ActuateResult"] == "none" and first["App"] == "vehicle-view" and first["SchemaVersion"] == 1
    assert {p.rsplit(".", 1)[1]: v for p, v, _t in hb.beat()}["Seq"] == 2


# --- the feed to telemetry -----------------------------------------------------------------------------------------------

def _telemetry() -> Any:
    return tm.Telemetry()


def test_a_datagram_becomes_a_record_the_display_accepts_with_its_mapping():
    view = app.View("1.0.1")
    t = _telemetry()
    wall, mono = time.time(), time.monotonic()
    raw = view.on_datagram(datagram(v=-5.0, steer=12.5, gear=-1, a_x=0.5, ctl_v=4.0, hazard=1), wall, mono)
    assert raw is not None and t.ingest(raw, wall, mono) == "accepted"
    status, snap = t.snapshot(mono, wall)
    assert status == 200
    assert snap["speed_kmh"] == 18.0 and snap["gear"] == "R" and snap["steering_deg"] == 12.5
    assert snap["source"] == "vehicle-view 1.0.1" and snap["origin"]["speed_kmh"] == "cluster feed v1"
    assert "mode" not in snap and snap["invalid"] == []
    assert view.view(mono)["target_speed"] == {"fresh": True, "kmh": 14.4, "age_ms": 0}


def test_a_v2_datagram_shows_the_main_values_as_v1_does_and_its_added_values_on_view_json():
    view = app.View("1.0.1")
    t = _telemetry()
    wall, mono = time.time(), time.monotonic()
    raw = view.on_datagram(datagram2(v=-5.0, steer=12.5, gear=-1, ctl_v=4.0, a_y=1.5, odo_m=123_456, trip_m=2_340,
                                     range_m=250_000, temp=-3.0, engage=1, takeover=2, takeover_left_ms=12_999), wall, mono)
    assert raw is not None and t.ingest(raw, wall, mono) == "accepted"
    snap = t.snapshot(mono, wall)[1]
    assert snap["speed_kmh"] == 18.0 and snap["gear"] == "R" and snap["steering_deg"] == 12.5 and snap["origin"]["speed_kmh"] == "cluster feed v2"
    assert view.view(mono)["extra"] == {"a_y": 1.5, "odometer_km": 123, "trip_km": 2.3, "range_km": 250, "temp_c": -3,
                                        "engage": "engaged", "takeover": 2, "takeover_s": 12}


def test_a_v2_value_that_is_absent_stale_or_in_a_dropped_datagram_reads_missing_never_zero():
    view = app.View("1.0.1")
    wall, mono = time.time(), time.monotonic()
    assert view.on_datagram(datagram2(v=3.0, odo_m=0, engage=0), wall, mono) is not None
    extra = view.view(mono)["extra"]
    assert extra["odometer_km"] == 0 and extra["engage"] == "manual"           # a present zero is a value
    assert all(extra[k] is None for k in app.EXTRA_NAMES if k not in ("odometer_km", "engage"))
    # a datagram that breaks a v2 drop rule shows nothing and leaves the held values as they were
    bad = bytearray(datagram2(v=9.0, a_y=2.0, engage=1))
    bad[clfeed.SLOT2_SPANS["engage"][0]] = 3                                    # engage-range
    assert clfeed.drop_reasons2(bytes(bad)) == ["engage-range"]
    assert view.on_datagram(bytes(bad), wall, mono) is None and view.drops == {"engage-range": 1}
    assert view.view(mono)["extra"]["a_y"] is None
    # past the age bound the fast slots are absent (the cluster's backstop); the slow ones are still shown
    old = datagram2(2, age_ms=clfeed.FEED_AGE_MAX_MS + 1, v=3.0, a_y=2.0, takeover=1, odo_m=5_000, temp=20.0)
    assert view.on_datagram(old, wall, mono) is None
    extra = view.view(mono)["extra"]
    assert extra["odometer_km"] == 5 and extra["temp_c"] == 20 and extra["a_y"] is None and extra["takeover"] is None
    # a feed that stops: every added value reads missing once the Display's age bound passes
    assert all(v is None for v in view.view(mono + tm.MAX_AGE_S + 1)["extra"].values())


def test_v1_and_v2_are_told_apart_as_the_clusters_step_does_and_the_other_formats_are_dropped():
    view = app.View("1.0.0")
    wall, mono = time.time(), time.monotonic()
    assert view.on_datagram(datagram(v=3.0), wall, mono) is not None
    assert view.on_datagram(datagram2(v=3.0), wall, mono) is not None
    assert view.drops == {} and view.accepted == 2
    wrong_magic = b"QCF3" + datagram2(v=3.0)[4:]
    assert view.on_datagram(wrong_magic, wall, mono) is None and view.drops == {"length": 1}     # not v2, so judged as v1
    assert view.on_datagram(datagram2(v=3.0)[:-1], wall, mono) is None and view.drops == {"length": 2}
    assert view.view(mono)["extra"]["odometer_km"] is None                       # v1 carries none


def test_the_image_carries_the_clusters_own_decoder_and_the_page_has_a_row_for_each_added_value():
    dockerfile = (APP_DIR / "Dockerfile").read_text(encoding="utf-8")
    assert "cluster/clfeed.py" in dockerfile and "clfeed" in str(app.clfeed.__file__)
    html = (APP_DIR / "static" / "index.html").read_text(encoding="utf-8")
    js = (APP_DIR / "static" / "vehicle-view.js").read_text(encoding="utf-8")
    for name in app.EXTRA_NAMES:
        assert 'id="x_%s"' % name in html and "'%s'" % name in js, name


def test_gear_zero_is_left_out_and_speed_is_clamped_to_the_displays_range():
    view = app.View("1.0.0")
    t = _telemetry()
    wall, mono = time.time(), time.monotonic()
    raw = view.on_datagram(datagram(v=500.0, gear=0), wall, mono)
    assert raw is not None and t.ingest(raw, wall, mono) == "accepted"
    snap = t.snapshot(mono, wall)[1]
    assert snap["speed_kmh"] == 300.0 and "gear" not in snap and "steering_deg" not in snap


def test_a_datagram_past_the_age_bound_has_no_periodic_slot_and_writes_nothing():
    view = app.View("1.0.0")
    wall, mono = time.time(), time.monotonic()
    assert view.on_datagram(datagram(v=3.0, ctl_v=2.0, gear=1, age_ms=clfeed.FEED_AGE_MAX_MS + 1), wall, mono) is None
    assert view.view(mono)["target_speed"] == {"fresh": False}
    assert view.on_datagram(datagram(v=3.0, age_ms=clfeed.FEED_AGE_MAX_MS), wall, mono) is not None


def test_a_dropped_datagram_is_counted_by_its_first_reason_and_writes_nothing():
    view = app.View("1.0.0")
    good = datagram(v=1.0)
    bad = b"QCF1" + good[4:46] + b"\x00"                      # 47 bytes: the length rule
    assert view.on_datagram(bad, time.time(), time.monotonic()) is None
    assert view.on_datagram(b"XXXX" + good[4:], time.time(), time.monotonic()) is None
    assert view.drops == {"length": 1, "magic": 1} and view.accepted == 0


def test_record_times_rise_even_when_the_clock_does_not():
    view = app.View("1.0.0")
    t = _telemetry()
    wall, mono = time.time(), time.monotonic()
    for i in range(1, 4):
        raw = view.on_datagram(datagram(i, v=1.0 + i), wall, mono)
        assert raw is not None and t.ingest(raw, wall + 1e-3, mono) == "accepted", i
    assert view.seq == 3


def test_the_target_speed_is_missing_once_it_is_older_than_the_displays_bound():
    view = app.View("1.0.0")
    mono = time.monotonic()
    view.on_datagram(datagram(v=1.0, ctl_v=5.0), time.time(), mono)
    assert view.view(mono + tm.MAX_AGE_S - 0.01)["target_speed"]["fresh"] is True
    assert view.view(mono + tm.MAX_AGE_S + 0.01)["target_speed"] == {"fresh": False}
    view.on_datagram(datagram(2, v=1.0), time.time(), mono + 3)          # a datagram with no ctl_v keeps the old one, aging
    assert view.view(mono + 3)["target_speed"] == {"fresh": False}


# --- configuration -------------------------------------------------------------------------------------------------------

def good_env(**over: str) -> Dict[str, str]:
    env = {"APP_IMAGE_ID": IMAGE_ID, "VV_BIND": "192.0.2.10"}
    env.update(over)
    return env


def test_the_configuration_reads_its_environment_and_the_build_file(tmp_path):
    cfg = app.config_from_env(good_env(), write_build(tmp_path, "2.3.4"))
    assert (cfg.version, cfg.mode, cfg.image_id, str(cfg.bind)) == ("2.3.4", "run", IMAGE_ID, "192.0.2.10")
    assert cfg.kuksa == ("127.0.0.1", 55555) and cfg.port == 8080 and cfg.feed_port == clfeed.PORT and cfg.out_dir == Path("/out")


def test_the_address_comes_from_the_interface_when_none_is_given(tmp_path):
    seen: List[str] = []

    def iface(name: str) -> Optional[str]:
        seen.append(name)
        return "192.0.2.77"

    cfg = app.config_from_env({"APP_IMAGE_ID": IMAGE_ID, "VV_IFACE": "eth7"}, write_build(tmp_path), iface)
    assert str(cfg.bind) == "192.0.2.77" and seen == ["eth7"]
    with pytest.raises(app.Refused, match="no IPv4"):
        app.config_from_env({"APP_IMAGE_ID": IMAGE_ID}, write_build(tmp_path), lambda n: None)


@pytest.mark.parametrize("env", [
    {"APP_IMAGE_ID": ""}, {"APP_IMAGE_ID": "sha256:" + "AB" * 32}, {"APP_IMAGE_ID": "sha256:abc"},
    {"VV_BIND": "0.0.0.0"}, {"VV_BIND": ".".join("8888")}, {"VV_BIND": "224" + ".0.0.1"}, {"VV_BIND": "host.invalid"},
    {"KUKSA_ADDRESS": "127.0.0.1"}, {"KUKSA_ADDRESS": "127.0.0.1:0"}, {"KUKSA_ADDRESS": ":55555"},
    {"VV_PORT": "70000"}, {"VV_PORT": "x"}, {"VV_FEED_PORT": "-1"}, {"VV_IFACE": "eth0; rm"}])
def test_a_wrong_environment_is_refused(env, tmp_path):
    merged = good_env()
    merged.update(env)
    if "VV_IFACE" in env:
        del merged["VV_BIND"]
    with pytest.raises(app.Refused):
        app.config_from_env(merged, write_build(tmp_path), lambda n: "192.0.2.5")


@pytest.mark.parametrize("doc", [
    "not json", '{"version": "1.0.0"}', '{"version": "1.0", "mode": "run"}', '{"version": "1.0.0", "mode": "other"}',
    '{"version": "1.0.0", "mode": "run", "x": 1}', '[]'])
def test_a_wrong_build_file_is_refused(doc, tmp_path):
    p = tmp_path / "build.json"
    p.write_text(doc, encoding="utf-8")
    with pytest.raises(app.Refused):
        app.read_build(p)
    with pytest.raises(app.Refused):
        app.read_build(tmp_path / "missing.json")


def test_the_broken_build_exits_three_at_once_and_a_refusal_exits_two(tmp_path, capsys):
    assert app.main(good_env(), write_build(tmp_path, "1.0.2", "broken")) == 3
    assert "broken" in capsys.readouterr().err
    assert app.main({"VV_BIND": "192.0.2.10"}, write_build(tmp_path)) == 2
    assert "APP_IMAGE_ID" in capsys.readouterr().err


# --- the whole app on loopback ------------------------------------------------------------------------------------------------

class Running:
    """app.serve on 127.0.0.1 with a stand-in publisher; the app's loop runs in a thread."""

    def __init__(self, tmp_path: Path, version: str = "1.0.1") -> None:
        cfg = app.config_from_env({"APP_IMAGE_ID": IMAGE_ID, "VV_BIND": "127.0.0.1", "VV_PORT": "0", "VV_FEED_PORT": "0",
                                   "VV_DIR": str(tmp_path / "out")}, write_build(tmp_path, version))
        self.cfg = cfg
        self.beats: List[Tuple[str, int]] = []
        self.logs: List[Dict[str, Any]] = []
        self.ports: Tuple[int, int] = (0, 0)
        self.ready, self.done = threading.Event(), threading.Event()
        self.loop: Any = None
        self.stop: Any = None
        self.rc: Optional[int] = None
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()
        assert self.ready.wait(10), self.logs

    async def publisher(self, address, hb, stop, log):
        while not stop.is_set():
            self.beats.append((hb.state, hb.seq))
            hb.beat()
            try:
                await asyncio.wait_for(stop.wait(), 0.05)
            except asyncio.TimeoutError:
                pass
        hb.state = "stopping"
        self.beats.append((hb.state, hb.seq))

    def _on_ready(self, page: int, feed: int) -> None:
        self.ports = (page, feed)
        self.ready.set()

    def _run(self) -> None:
        async def main() -> int:
            self.loop, self.stop = asyncio.get_running_loop(), asyncio.Event()
            return await app.serve(self.cfg, self.publisher, self.stop, self._on_ready, self.logs.append)

        self.rc = asyncio.run(main())
        self.done.set()

    def send(self, raw: bytes) -> None:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.sendto(raw, ("127.0.0.1", self.ports[1]))

    def get(self, path: str, method: str = "GET") -> Tuple[int, bytes]:
        c = http.client.HTTPConnection("127.0.0.1", self.ports[0], timeout=5)
        try:
            c.request(method, path)
            r = c.getresponse()
            return r.status, r.read()
        finally:
            c.close()

    def until(self, path: str, status: int, timeout: float = 5.0) -> Tuple[int, bytes]:
        end = time.time() + timeout
        got = (0, b"")
        while time.time() < end:
            got = self.get(path)
            if got[0] == status:
                return got
            time.sleep(0.05)
        raise AssertionError("%s never answered %d (last %d)" % (path, status, got[0]))

    def close(self) -> None:
        if self.loop is not None and not self.done.is_set():
            self.loop.call_soon_threadsafe(self.stop.set)
        assert self.done.wait(15)
        self.thread.join(5)


@pytest.fixture
def running(tmp_path):
    r = Running(tmp_path)
    try:
        yield r
    finally:
        r.close()


def test_the_page_shows_the_feed_and_shows_it_missing_when_the_feed_stops(running):
    status, body = running.get("/")
    assert status == 200 and b"vehicle-view" in body and b"vehicle-view.js" in body
    assert running.get("/vehicle-view.js")[0] == 200 and running.get("/vehicle-view.css")[0] == 200
    assert running.get("/cluster")[0] == 200                       # the Display's own pages are still served
    status, body = running.get("/view.json")
    assert status == 200 and json.loads(body) == {"app": "vehicle-view", "version": "1.0.1", "target_speed": {"fresh": False},
                                                       "extra": dict.fromkeys(app.EXTRA_NAMES)}
    assert running.get("/telemetry")[0] == 503                     # nothing has arrived

    for i in range(1, 6):
        running.send(datagram(i, v=10.0, steer=-3.0, gear=1, ctl_v=8.0))
        time.sleep(0.05)
    status, body = running.until("/telemetry", 200)
    t = json.loads(body)
    assert t["speed_kmh"] == 36.0 and t["gear"] == "D" and t["steering_deg"] == -3.0 and t["source"] == "vehicle-view 1.0.1"
    view = json.loads(running.get("/view.json")[1])
    assert view["target_speed"]["fresh"] is True and view["target_speed"]["kmh"] == 28.8

    running.until("/telemetry", 503, timeout=tm.MAX_AGE_S + 3.0)   # the feed stopped: every value is missing, none is kept
    assert json.loads(running.get("/view.json")[1])["target_speed"] == {"fresh": False}
    assert running.get("/", "POST")[0] == 405                       # read only


def test_a_wrong_datagram_changes_nothing_on_the_page(running):
    running.send(b"not a datagram")
    time.sleep(0.2)
    assert running.get("/telemetry")[0] == 503
    assert not (running.cfg.out_dir / "telemetry.json").exists()


def test_the_heartbeat_runs_while_serving_and_ends_stopping(tmp_path):
    r = Running(tmp_path)
    time.sleep(0.3)
    r.close()
    assert r.rc == 0
    assert r.beats[0][0] == "running" and r.beats[-1][0] == "stopping"
    assert [e["event"] for e in r.logs] == ["start", "stop"]
    assert r.logs[0]["page_port"] == r.ports[0]


def test_a_second_app_on_the_same_ports_is_refused(tmp_path, running):
    cfg = app.config_from_env({"APP_IMAGE_ID": IMAGE_ID, "VV_BIND": "127.0.0.1", "VV_PORT": str(running.ports[0]), "VV_FEED_PORT": "0",
                               "VV_DIR": str(tmp_path / "out2")}, write_build(tmp_path))
    logs: List[Dict[str, Any]] = []
    assert asyncio.run(app.serve(cfg, running.publisher, asyncio.Event(), None, logs.append)) == 2
    assert logs[0]["event"] == "refused"


def test_the_pages_script_and_style_are_the_apps_own_and_send_nothing_but_two_gets():
    js = (APP_DIR / "static" / "vehicle-view.js").read_text(encoding="utf-8")
    assert js.count("x.open('GET'") == 1 and "POST" not in js and "innerHTML" not in js and "eval(" not in js
    assert "'/telemetry'" in js and "'/view.json'" in js
    html = (APP_DIR / "static" / "index.html").read_text(encoding="utf-8")
    assert "<script src=\"vehicle-view.js\">" in html and html.count("<script") == 1 and "style=" not in html


def test_the_image_files_the_dockerfile_copies_exist_and_the_base_is_the_hazard_apps():
    text = (APP_DIR / "Dockerfile").read_text(encoding="utf-8")
    base = (REPO / "sdv" / "apps" / "hard-brake-hazard" / "Dockerfile").read_text(encoding="utf-8")
    from_line = [ln for ln in base.splitlines() if ln.startswith("FROM ")][0]
    assert from_line in text.splitlines()
    for ln in text.splitlines():
        if ln.startswith("COPY "):
            *srcs, _dst = ln.split()[1:]
            for s in srcs:
                assert (REPO / "sdv" / s).exists(), s
    assert "USER 10001:10001" in text and "apps/hard-brake-hazard/requirements.aarch64.lock" in text
