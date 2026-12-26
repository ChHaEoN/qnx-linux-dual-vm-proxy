"""sdv/showall/view_feed.py's records for the Display: vehicle-view's, with the hazard lights and the driving mode added.

The datagrams are the cluster feed's own encoder's, the reader is the Display's telemetry.py. What this does NOT show: the
feeder, the page, or the program's socket.
"""
import json
import sys
from pathlib import Path

import pytest

SHOWALL = Path(__file__).resolve().parent.parent / "sdv" / "showall"
_saved = sys.dont_write_bytecode
sys.dont_write_bytecode = True
if str(SHOWALL) not in sys.path:
    sys.path.insert(0, str(SHOWALL))
import view_feed  # noqa: E402

sys.dont_write_bytecode = _saved
T = 1_800_000_000.0


class Rig:
    def __init__(self):
        self.app = view_feed.load_app()
        self.lights = view_feed.Lights(self.app, self.view())
        self.shown = self.app.tm.Telemetry()
        self.seq = 0

    def view(self):
        """A view whose run is up already: what it makes of a datagram, not when it takes the first."""
        view = self.app.View("1.0.0")
        view._run.now = (None, (0, 0, 0), (0, 0, 0))
        return view

    def send(self, t, age_ms=0, **slots):
        self.seq += 1
        return self.lights.on_datagram(self.app.clfeed.encode2(seq=self.seq, mono_ns=self.seq, age_ms=age_ms, **slots), T + t, t)

    def see(self, t, **slots):
        raw = self.send(t, **slots)
        if raw is not None:
            assert self.shown.ingest(raw, T + t, t) == "accepted"
        body = self.shown.snapshot(t, T + t)[1]
        assert body.get("invalid", []) == []
        return body


@pytest.mark.parametrize("engage,takeover,mode", [(0, 0, "manual"), (1, 0, "autonomous"), (1, 2, "takeover"), (2, 2, "takeover"),
                                                  (2, None, "takeover"), (None, None, None)])
def test_the_feeds_drive_state_is_the_displays_mode(engage, takeover, mode):
    slots = {k: v for k, v in (("engage", engage), ("takeover", takeover)) if v is not None}
    body = Rig().see(0.0, v=10.0, **slots)
    assert body.get("mode") == mode and body["speed_kmh"] == 36.0


def test_a_takeover_stands_when_the_drive_state_stops_and_a_new_mode_ends_it():
    rig = Rig()
    assert rig.see(0.0, v=10.0, engage=2, takeover=2, age_ms=400)["mode"] == "takeover"
    for k in range(1, 40):
        assert rig.see(k / 10, v=10.0)["mode"] == "takeover"
    assert rig.see(4.0, v=10.0, engage=0, takeover=0, age_ms=400)["mode"] == "manual"


def test_the_hazard_lights_come_with_every_datagram_and_alone_too():
    rig = Rig()
    assert rig.see(0.0, v=10.0, hazard=1)["hazard"] == "on"
    for k in range(1, 40):
        body = rig.see(k / 10, hazard=1)
        assert body["hazard"] == "on"
    assert "speed_kmh" not in body
    assert rig.see(4.0, hazard=0)["hazard"] == "off"
    assert "hazard" not in rig.see(6.0, v=1.0)


def test_a_datagram_with_nothing_to_show_or_of_no_form_writes_nothing():
    rig = Rig()
    assert rig.send(0.0) is None and rig.lights.on_datagram(b"x", T, 0.0) is None


def test_a_first_form_datagram_is_vehicle_views_own_record():
    rig = Rig()
    data = rig.app.clfeed.encode(seq=1, mono_ns=1, v=10.0, hazard=1)
    assert json.loads(rig.lights.on_datagram(data, T, 0.0)) == json.loads(rig.view().on_datagram(data, T, 0.0))
