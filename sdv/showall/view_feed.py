#!/usr/bin/env python3
"""view_feed.py -- the cluster's feed as the Display's telemetry.json, by vehicle-view's own core (sdv/showall).

Standard library only (vehicle-view's core and the feed's decoder are). Started by showall.py:

    view_feed.py PORT DIR        reads the feed on 127.0.0.1:PORT and writes DIR/telemetry.json, and DIR/feed.json:
                                 the hazard lights as the feed has them, for the page's line under the cluster

sdv/apps/vehicle-view runs from its container image on the Orin, where it also serves a page and publishes a heartbeat.
Here only its View class is used, so the Display's service gets the records it would get, and `Lights` adds what the
Display shows and vehicle-view does not write: the hazard lights and the driving mode, by the Display's own rule
(telemetry.py's mode_of). The feed holds the drive state only when its feeder was started with --drive-state. There is no page,
no container and no heartbeat of vehicle-view here.
"""
from __future__ import annotations

import importlib.util
import json
import os
import socket
import sys
import time
from pathlib import Path
from typing import Any, Optional

APP = Path(__file__).resolve().parent.parent / "apps" / "vehicle-view" / "app.py"


def load_app() -> Any:
    spec = importlib.util.spec_from_file_location("showall_vehicle_view", str(APP))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def hazard_of(app: Any, data: bytes) -> Optional[bool]:
    """The feed's hazard lights in one datagram: on, off, or None when it says nothing of them."""
    try:
        feed = app.clfeed.decode2(data)
    except app.clfeed.FeedDrop:
        return None
    value = feed.value("hazard")
    return None if value is None else bool(value)


class Lights:
    """vehicle-view's record with the hazard lights and the mode added."""

    def __init__(self, app: Any, view: Any) -> None:
        self.app, self.view, self._mode_at = app, view, 0.0

    def on_datagram(self, data: bytes, wall: float, mono: float, sender: Any = None) -> Optional[bytes]:
        accepted = self.view.accepted
        raw = self.view.on_datagram(data, wall, mono, sender)
        if self.view.accepted == accepted:
            return None                                        # dropped
        try:
            feed = self.app.clfeed.decode2(data)
        except self.app.clfeed.FeedDrop:
            return raw                                         # a v1 datagram
        tm = self.app.tm
        if raw is not None:
            rec = json.loads(raw)
        else:                                                  # it held none of vehicle-view's fields
            self.view._last_ts = max(wall, self.view._last_ts + 1e-6)
            self.view.seq += 1
            rec = {"schema_version": tm.SCHEMA_VERSION, "timestamp": self.view._last_ts, "seq": self.view.seq,
                   "source": self.view.source(), "sampled_at": {}, "origin": {}}
        ts = rec["timestamp"]
        hazard = feed.value("hazard")
        fresh = feed.age_ms <= self.app.clfeed.FEED_AGE_MAX_MS
        engage, level = (None if not fresh or v is None else (int(v), ts) for v in (feed.value("engage"), feed.value("takeover")))
        mode = tm.mode_of(engage, level, ts)
        if mode is not None:
            # its one age is the datagram's oldest slot's; a mode sent again is a new sample, as in vehicle-view
            self._mode_at = min(max(ts - feed.age_ms / 1000.0, self._mode_at + 1e-6), ts)
            rec["mode"], rec["sampled_at"]["mode"] = mode[0], self._mode_at
        if hazard is not None:
            rec["hazard"], rec["sampled_at"]["hazard"] = ("on" if hazard else "off"), ts
        for name in ("mode", "hazard"):
            if name in rec:
                rec["origin"][name] = self.app.FEED_LABEL % 2
        if not rec["sampled_at"]:
            return None
        return json.dumps(rec, separators=(",", ":"), allow_nan=False).encode("ascii")


def main(port: int, out: Path) -> int:
    app = load_app()
    lights = Lights(app, app.View("1.0.0"))
    shown: Optional[bool] = None
    shown_at = 0.0
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", port))
        while True:
            data, sender = s.recvfrom(2048)
            rec = lights.on_datagram(data, time.time(), time.monotonic(), sender)
            if rec is not None:
                app.write_telemetry(out / app.TELEMETRY_FILE, rec)
            hazard, now = hazard_of(app, data), time.time()
            if hazard != shown or now - shown_at > 0.5:
                shown, shown_at = hazard, now
                tmp = out / ".feed.json.tmp"
                tmp.write_text(json.dumps({"hazard": hazard, "at": now}), encoding="ascii")
                os.replace(tmp, out / "feed.json")


if __name__ == "__main__":
    sys.exit(main(int(sys.argv[1]), Path(sys.argv[2])))
