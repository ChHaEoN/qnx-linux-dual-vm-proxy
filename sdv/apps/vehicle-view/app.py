#!/usr/bin/env python3
"""app.py -- the vehicle-view container's entry point: the cluster feed (v1 and v2) in, a read-only web page out (sdv/apps/vehicle-view).

The Linux guest on the Raspberry Pi 4 runs this as its one app container, switched by ota-lite. It listens for the cluster
feed (sdv/cluster/clfeed.py: the feeder on the Orin sends one datagram per tick, 48 bytes in v1 and 96 in v2, `feed.py ... --to <this guest>`),
turns each accepted datagram into a Display telemetry record (sdv/display/telemetry.py's v2 form) in /out/telemetry.json,
and serves the Display's own read-only service (sdv/display/server.py, unchanged) on the guest's address with a page of its
own: the app's version, speed, gear, steering and whether a target speed is arriving. It publishes its AppState heartbeat
to the databroker on loopback, the eight leaves ota-lite's health check reads.

WHAT THE PAGE SHOWS, from the feed (the Display's mapping, sdv/display/mapping.yaml)
  speed     abs(v) x 3.6 km/h, at most 300; the sign is in the gear
  gear      D for a gear above 0, R for one below 0, nothing for 0 (the feed cannot tell neutral from park)
  steering  the measured angle in degrees, positive left, within +-90
  target    abs(ctl_v) x 3.6 km/h while a fresh datagram carries ctl_v; otherwise "missing". It is on GET /view.json, which
            the Display's telemetry record has no field for.
  extra     feed v2 only, on GET /view.json: a_y, odometer, trip, range, outside temperature, engagement, takeover level and
            time left, each by the cluster's own reader (clfeed.decode2, state_from_feed2: its drop rules, the age backstop on
            the fast slots, its display clamps). A slot that is absent, dropped with its datagram or stale reads null, never 0.
  A datagram whose age field exceeds clfeed.FEED_AGE_MAX_MS counts as having no periodic slot (the receiver's backstop). A
  datagram that breaks a drop rule is counted and nothing is written. A value is shown only while telemetry.py holds it
  fresh (its MAX_AGE_S), so a feed that stops reads as missing on the page, never as the last values.

THE APPSTATE HEARTBEAT, one per HEARTBEAT_S, schema version 1 of sdv/apps/hard-brake-hazard/appstate.schema.json
  starting  until the web service and the feed socket are open; running from then on; stopping from a termination request.
  The app is running whether or not a feed arrives: a missing feed is shown on the page, it is not a fault of the app, so the
  state is never degraded. hazard_requested is false and actuate_result is none: this app requests nothing.

CONFIGURATION (environment; nothing else is read)
  APP_IMAGE_ID   required, sha256:<64 hex>: the image ID the starter ran; the app refuses to start without it.
  KUKSA_ADDRESS  host:port of the databroker, default 127.0.0.1:55555.
  VV_BIND        the IPv4 to listen on, for the page (TCP) and the feed (UDP); default the address of VV_IFACE. Loopback is
                 always served too. Never all interfaces, never a public address (the Display service's rule).
  VV_IFACE       the interface whose address is used when VV_BIND is not set, default eth0.
  VV_PORT        the page's TCP port, default 8080 (0 takes a free one, for a test).
  VV_FEED_PORT   the feed's UDP port, default clfeed.PORT (0 likewise).
  VV_DIR         where telemetry.json is written, default /out (the updater's tmpfs).
  The image holds build.json beside this file: {"version": "MAJOR.MINOR.PATCH", "mode": "run" | "broken"}. Mode broken is
  for the updater's rollback test: the app prints one line and exits 3 at once.

Does not demonstrate: that the feed's values are right (they are shown as sent), any timing, or that the page is reachable from
another host (the Display service binds only the addresses named above).
"""
from __future__ import annotations

import asyncio
import importlib.util
import ipaddress
import json
import os
import re
import signal
import socket
import struct
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

HERE = Path(__file__).resolve().parent
SDV = HERE.parent.parent          # sdv/ in the tree; the image has no such level and holds the files beside app.py


def _dir_of(marker: str, *candidates: Path) -> Path:
    for c in candidates:
        if (c / marker).is_file():
            return c
    raise ImportError("%s is in none of %s" % (marker, ", ".join(str(c) for c in candidates)))


DISPLAY_DIR = _dir_of("server.py", HERE / "display", SDV / "display")
CLFEED_DIR = _dir_of("clfeed.py", HERE, SDV / "cluster")
for _d in (str(DISPLAY_DIR), str(CLFEED_DIR)):
    if _d not in sys.path:
        sys.path.insert(0, _d)

import clfeed  # noqa: E402
import telemetry as tm  # noqa: E402


def _load(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, str(path))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


display_server = _load("vehicle_view_display_server", DISPLAY_DIR / "server.py")

APP_NAME = "vehicle-view"
SCHEMA_VERSION = 1
HEARTBEAT_S = 1.0               # the AppState schema's period
RETRY_S = 1.0                   # between two tries to reach the databroker
STOP_PUBLISH_S = 2.0            # the final "stopping" heartbeat is tried this long
FEED_POLL_S = 0.5
KMH_PER_MS = 3.6
FEED_LABEL = "cluster feed v%d"    # the origin shown for each field
BUILD_FILE = HERE / "build.json"
DEFAULT_PORT = 8080
DEFAULT_IFACE = "eth0"
OUT_DIR = "/out"
TELEMETRY_FILE = "telemetry.json"
SIOCGIFADDR = 0x8915

BRANCH = "Vehicle.DualVm.AppState.VehicleView"
# The schema property -> (leaf under BRANCH, VSS datatype), in the schema's `required` order; a test holds it to the schema's
# x-vss-leaf annotations and to appstate.vss.json.
LEAVES: Tuple[Tuple[str, str, str], ...] = (
    ("schema_version", "SchemaVersion", "uint8"),
    ("app", "App", "string"),
    ("app_version", "AppVersion", "string"),
    ("image_id", "ImageId", "string"),
    ("seq", "Seq", "uint32"),
    ("state", "State", "string"),
    ("hazard_requested", "IsHazardRequested", "boolean"),
    ("actuate_result", "ActuateResult", "string"),
)

_IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}")
_VERSION = re.compile(r"(0|[1-9][0-9]{0,2})[.](0|[1-9][0-9]{0,2})[.](0|[1-9][0-9]{0,2})")
MODES = ("run", "broken")


class Refused(Exception):
    """The app cannot start: the message says why and holds no environment value."""


# --- configuration -----------------------------------------------------------------------------------------------------

class Config:
    def __init__(self, image_id: str, kuksa: Tuple[str, int], bind: ipaddress.IPv4Address, port: int, feed_port: int,
                 out_dir: Path, version: str, mode: str) -> None:
        self.image_id, self.kuksa, self.bind, self.port, self.feed_port = image_id, kuksa, bind, port, feed_port
        self.out_dir, self.version, self.mode = out_dir, version, mode


def iface_address(name: str) -> Optional[str]:
    """The IPv4 address of interface `name` (Linux SIOCGIFADDR), or None when it has none or does not exist."""
    import fcntl
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            raw = fcntl.ioctl(s.fileno(), SIOCGIFADDR, struct.pack("256s", name.encode("ascii")[:15]))
        except OSError:
            return None
    return socket.inet_ntoa(raw[20:24])


def _port(env: Mapping[str, str], key: str, default: int) -> int:
    text = env.get(key)
    if text is None:
        return default
    if not re.fullmatch(r"[0-9]{1,5}", text) or int(text) > 65535:
        raise Refused("%s is not a port" % key)
    return int(text)


def read_build(path: Path) -> Tuple[str, str]:
    """(version, mode) of the image's build.json."""
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise Refused("build.json cannot be read") from None
    if not isinstance(doc, dict) or set(doc) != {"version", "mode"}:
        raise Refused("build.json is not {version, mode}")
    version, mode = doc["version"], doc["mode"]
    if not isinstance(version, str) or not _VERSION.fullmatch(version):
        raise Refused("build.json's version is not MAJOR.MINOR.PATCH")
    if mode not in MODES:
        raise Refused("build.json's mode is not one of %s" % ", ".join(MODES))
    return version, mode


def config_from_env(env: Mapping[str, str], build_file: Path = BUILD_FILE,
                    iface: Callable[[str], Optional[str]] = iface_address) -> Config:
    version, mode = read_build(build_file)
    image_id = env.get("APP_IMAGE_ID", "")
    if not _IMAGE_ID.fullmatch(image_id):
        raise Refused("APP_IMAGE_ID is not sha256:<64 hex>")
    host, sep, port = env.get("KUKSA_ADDRESS", "127.0.0.1:55555").rpartition(":")
    if not sep or not host or not re.fullmatch(r"[0-9]{1,5}", port) or not 1 <= int(port) <= 65535:
        raise Refused("KUKSA_ADDRESS is not host:port")
    bind_text = env.get("VV_BIND")
    if bind_text is None:
        name = env.get("VV_IFACE", DEFAULT_IFACE)
        if not re.fullmatch(r"[A-Za-z0-9._-]{1,15}", name):
            raise Refused("VV_IFACE is not an interface name")
        bind_text = iface(name)
        if bind_text is None:
            raise Refused("the interface has no IPv4 address")
    try:
        bind = display_server.check_bind(bind_text)
    except Exception as exc:  # noqa: BLE001 -- argparse.ArgumentTypeError: its text names the rule, never the value's role
        raise Refused("the address to listen on is refused: %s" % exc) from None
    return Config(image_id, (host, int(port)), bind, _port(env, "VV_PORT", DEFAULT_PORT), _port(env, "VV_FEED_PORT", clfeed.PORT),
                  Path(env.get("VV_DIR", OUT_DIR)), version, mode)


# --- the feed -> telemetry core ---------------------------------------------------------------------------------------------

EXTRA_NAMES = ("a_y", "odometer_km", "trip_km", "range_km", "temp_c", "engage", "takeover", "takeover_s")
ENGAGE_TEXT = ("manual", "engaged", "ending")


def extra_values(st: Any) -> Dict[str, Any]:
    """The feed v2's added values the cluster's reader shows, in its display units, by the cluster's own conversion
    (clfeed.state_from_feed2: the backstop, the clamps); only a slot that is present and valid appears, the rest are left out."""
    raw = {"a_y": st.ay_cms2 / 100.0, "odometer_km": st.odo_km, "trip_km": st.trip_hm / 10.0, "range_km": st.range_km,
           "temp_c": st.temp_c, "engage": ENGAGE_TEXT[st.engage], "takeover": st.takeover, "takeover_s": st.takeover_s}
    xs = dict(zip(clfeed.XSLOT_NAMES, st.xpresent))
    # takeover_s comes with the takeover time left (its own slot), takeover with the level
    have = {"a_y": xs["a_y"], "odometer_km": xs["odo_m"], "trip_km": xs["trip_m"], "range_km": xs["range_m"],
            "temp_c": xs["temp"], "engage": xs["engage"], "takeover": xs["takeover"], "takeover_s": xs["takeover_left_ms"]}
    return {k: raw[k] for k in EXTRA_NAMES if have[k]}


class View:
    """What the app holds of the feed: the writer's own seq, the last target speed, the drop counts. No clock of its own:
    every method takes the wall time and the monotonic time it is to judge at."""

    def __init__(self, version: str) -> None:
        self.version = version
        self.seq = 0
        self.accepted = 0
        self.drops: Dict[str, int] = {}
        self._last_ts = 0.0
        self._target: Optional[Tuple[float, float, float]] = None     # (km/h, monotonic time of arrival, age at arrival [s])
        self._extra: Optional[Tuple[Dict[str, Any], float, float]] = None    # (v2's added values, arrival, age at arrival [s])

    def source(self) -> str:
        return "%s %s" % (APP_NAME, self.version)

    def on_datagram(self, buf: bytes, wall: float, mono: float) -> Optional[bytes]:
        """The telemetry record's bytes for one datagram, or None when it is dropped or carries nothing to show. The feed's own
        sequence number is not checked here: a datagram that arrives late is shown as it arrives (clfeed judges its age)."""
        v2 = len(buf) == clfeed.FEED2_BYTES and bytes(buf[:4]) == clfeed.MAGIC2      # the cluster's own dispatch (cl_step.c)
        try:
            feed = clfeed.decode2(buf) if v2 else clfeed.decode(buf)
        except clfeed.FeedDrop as exc:
            first = exc.reasons[0]
            self.drops[first] = self.drops.get(first, 0) + 1
            return None
        self.accepted += 1
        age_s = feed.age_ms / 1000.0
        fresh = feed.age_ms <= clfeed.FEED_AGE_MAX_MS      # past the bound the receiver takes every periodic slot as absent
        fields: Dict[str, Any] = {}
        if fresh:
            if isinstance(feed, clfeed.Feed2):
                v, steer, gear, ctl = feed.value("v"), feed.value("steer"), feed.value("gear"), feed.value("ctl_v")
            else:
                v, steer, gear, ctl = feed.v, feed.steer, feed.gear, feed.ctl_v
            if v is not None:
                fields["speed_kmh"] = round(min(abs(v) * KMH_PER_MS, tm.NUMBERS["speed_kmh"][1]), 2)
            if steer is not None:
                lo, hi = tm.NUMBERS["steering_deg"]
                fields["steering_deg"] = round(max(lo, min(hi, steer)), 2)
            if gear is not None and gear != 0:
                fields["gear"] = "D" if gear > 0 else "R"
            if ctl is not None:
                self._target = (min(abs(ctl) * KMH_PER_MS, tm.NUMBERS["speed_kmh"][1]), mono, age_s)
        if isinstance(feed, clfeed.Feed2):
            self._extra = (extra_values(clfeed.state_from_feed2(feed)), mono, age_s)
        if not fields:
            return None
        ts = max(wall, self._last_ts + 1e-6)               # telemetry.py takes only strictly rising record times
        self._last_ts = ts
        self.seq += 1
        sample = min(wall - age_s, ts)
        rec: Dict[str, Any] = {"schema_version": tm.SCHEMA_VERSION, "timestamp": ts, "seq": self.seq, "source": self.source()}
        rec.update(fields)
        rec["sampled_at"] = {k: sample for k in fields}
        rec["origin"] = {k: FEED_LABEL % (2 if v2 else 1) for k in fields}
        return json.dumps(rec, separators=(",", ":"), allow_nan=False).encode("ascii")

    def view(self, mono: float) -> Dict[str, Any]:
        """GET /view.json: the app's version and whether a target speed is arriving."""
        target: Dict[str, Any] = {"fresh": False}
        if self._target is not None:
            kmh, t, age0 = self._target
            age = age0 + max(0.0, mono - t)
            if age < tm.MAX_AGE_S:
                target = {"fresh": True, "kmh": round(kmh, 2), "age_ms": int(age * 1000)}
        extra = dict.fromkeys(EXTRA_NAMES)                  # None: missing, never 0
        if self._extra is not None:
            values, t, age0 = self._extra
            if age0 + max(0.0, mono - t) < tm.MAX_AGE_S:
                extra.update(values)
        return {"app": APP_NAME, "version": self.version, "target_speed": target, "extra": extra}


class Assets(dict):  # type: ignore[type-arg]
    """The Display service's asset table with this app's page over the Display's own, and /view.json made when asked."""

    def __init__(self, base: Dict[str, Tuple[bytes, str]], own: Dict[str, Tuple[bytes, str]],
                 view: Callable[[], bytes]) -> None:
        super().__init__(base)
        self.update(own)
        self._view = view

    def get(self, key: Any, default: Any = None) -> Any:
        if key == "/view.json":
            return (self._view(), "application/json")
        return super().get(key, default)


def own_assets(root: Path = HERE / "static") -> Dict[str, Tuple[bytes, str]]:
    page = (root / "index.html").read_bytes()
    return {"/": (page, display_server.HTML), "/index.html": (page, display_server.HTML),
            "/vehicle-view.js": ((root / "vehicle-view.js").read_bytes(), "text/javascript; charset=utf-8"),
            "/vehicle-view.css": ((root / "vehicle-view.css").read_bytes(), "text/css; charset=utf-8")}


def write_telemetry(path: Path, data: bytes) -> None:
    """telemetry.json by a temporary file and a rename, the one writer the Display's reader expects."""
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    os.replace(str(tmp), str(path))


# --- the heartbeat ---------------------------------------------------------------------------------------------------------

class Heartbeat:
    def __init__(self, version: str, image_id: str) -> None:
        self.version, self.image_id = version, image_id
        self.seq = 0
        self.state = "starting"

    def beat(self) -> List[Tuple[str, Any, str]]:
        """The next heartbeat as (path, value, VSS datatype) leaves, seq counted from 1."""
        self.seq += 1
        rec: Dict[str, Any] = {"schema_version": SCHEMA_VERSION, "app": APP_NAME, "app_version": self.version, "image_id": self.image_id,
                               "seq": self.seq, "state": self.state, "hazard_requested": False, "actuate_result": "none"}
        return [(BRANCH + "." + leaf, rec[prop], dt) for prop, leaf, dt in LEAVES]


Publisher = Callable[[Tuple[str, int], Heartbeat, "asyncio.Event", Callable[[Dict[str, Any]], None]], Any]


async def _sleep(stop: "asyncio.Event", seconds: float) -> None:
    try:
        await asyncio.wait_for(stop.wait(), seconds)
    except asyncio.TimeoutError:
        pass


async def kuksa_publisher(address: Tuple[str, int], hb: Heartbeat, stop: "asyncio.Event", log: Callable[[Dict[str, Any]], None]) -> None:
    """Publish the heartbeat's leaves to the databroker with kuksa.val.v2 PublishValue until `stop`, then once more (stopping)."""
    from kuksa_client.grpc import DataEntry, Datapoint, DataType, EntryUpdate, Field, Metadata
    from kuksa_client.grpc.aio import VSSClient
    types = {"uint8": DataType.UINT8, "uint32": DataType.UINT32, "string": DataType.STRING, "boolean": DataType.BOOLEAN}

    async def publish(client: Any) -> None:
        updates = [EntryUpdate(DataEntry(p, value=Datapoint(v), metadata=Metadata(data_type=types[dt])), (Field.VALUE,))
                   for p, v, dt in hb.beat()]
        await client.set(updates=updates, try_v2=True)

    failing = False
    while not stop.is_set():
        try:
            async with VSSClient(address[0], address[1], ensure_startup_connection=False) as client:
                while not stop.is_set():
                    await publish(client)
                    if failing:
                        log({"event": "publish-ok"})
                        failing = False
                    await _sleep(stop, HEARTBEAT_S)
                hb.state = "stopping"
                await asyncio.wait_for(publish(client), STOP_PUBLISH_S)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 -- any failure to reach or write the databroker is logged once per streak and retried
            if not failing:
                log({"event": "publish-error", "error": type(exc).__name__})
                failing = True
            await _sleep(stop, RETRY_S)


# --- the process -----------------------------------------------------------------------------------------------------------

class _Feed(asyncio.DatagramProtocol):
    def __init__(self, view: View, out: Path, lock: threading.Lock) -> None:
        self.view, self.out, self.lock = view, out, lock

    def datagram_received(self, data: bytes, addr: Any) -> None:
        with self.lock:
            rec = self.view.on_datagram(data, time.time(), time.monotonic())
        if rec is not None:
            try:
                write_telemetry(self.out, rec)
            except OSError:
                pass     # the page's fields age out; the next datagram writes again


async def serve(cfg: Config, publisher: Publisher = kuksa_publisher, stop: Optional["asyncio.Event"] = None,
                ready: Optional[Callable[[int, int], None]] = None, log: Optional[Callable[[Dict[str, Any]], None]] = None) -> int:
    """Run until `stop` is set (SIGTERM or SIGINT in main). `ready(page port, feed port)` is called once both are open."""
    def emit(rec: Dict[str, Any]) -> None:
        print(json.dumps(rec, sort_keys=True, separators=(",", ":")), flush=True)

    log = log or emit
    stop = stop or asyncio.Event()
    view, hb, lock = View(cfg.version), Heartbeat(cfg.version, cfg.image_id), threading.Lock()
    cfg.out_dir.mkdir(parents=True, exist_ok=True)
    telemetry_path = cfg.out_dir / TELEMETRY_FILE
    state = display_server.State(telemetry_path)

    def view_bytes() -> bytes:
        with lock:
            doc = view.view(time.monotonic())
        return json.dumps(doc, separators=(",", ":")).encode("ascii")

    app = display_server.App(state, Assets(display_server.load_assets(DISPLAY_DIR), own_assets(), view_bytes))
    binds = list(dict.fromkeys([cfg.bind, ipaddress.IPv4Address("127.0.0.1")]))
    try:
        servers = display_server.make_servers(app, binds, cfg.port)
    except OSError:
        log({"event": "refused", "why": "cannot listen"})
        return 2
    loop = asyncio.get_running_loop()
    try:
        transport, _proto = await loop.create_datagram_endpoint(lambda: _Feed(view, telemetry_path, lock), local_addr=(str(cfg.bind), cfg.feed_port))
    except OSError:
        for s in servers:
            s.server_close()
        log({"event": "refused", "why": "cannot open the feed socket"})
        return 2
    threads = [threading.Thread(target=state.run_reader, daemon=True)] + [
        threading.Thread(target=s.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True) for s in servers]
    for t in threads:
        t.start()
    page_port, feed_port = servers[0].server_port, transport.get_extra_info("sockname")[1]
    hb.state = "running"
    log({"event": "start", "app": APP_NAME, "app_version": cfg.version, "image_id": cfg.image_id, "page_port": page_port, "feed_port": feed_port})
    if ready is not None:
        ready(page_port, feed_port)
    task = asyncio.ensure_future(publisher(cfg.kuksa, hb, stop, log))
    await stop.wait()
    hb.state = "stopping"
    try:
        await asyncio.wait_for(task, STOP_PUBLISH_S + HEARTBEAT_S + 1.0)
    except (asyncio.TimeoutError, asyncio.CancelledError):
        task.cancel()
    transport.close()
    state.stop.set()
    for s in servers:
        s.shutdown()
        s.server_close()
    log({"event": "stop"})
    return 0


def main(env: Optional[Mapping[str, str]] = None, build_file: Path = BUILD_FILE) -> int:
    try:
        cfg = config_from_env(os.environ if env is None else env, build_file)
    except Refused as exc:
        print("vehicle-view: refusing to start: %s" % exc, file=sys.stderr)
        return 2
    if cfg.mode == "broken":
        print("vehicle-view: this build is the broken one and exits at once", file=sys.stderr)
        return 3

    async def run() -> int:
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, stop.set)
        return await serve(cfg, stop=stop)

    return asyncio.run(run())


if __name__ == "__main__":
    sys.exit(main())
