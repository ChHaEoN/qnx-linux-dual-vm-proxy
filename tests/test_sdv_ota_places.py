"""test_sdv_ota_places.py -- two applications side by side, each in a place of its own (sdv/ota).

The manifest's `places` names the applications that have one. The hazard application here is in the first place, the overspeed
application in its own: two updaters, one spool, one status directory, against the stand-ins of test_sdv_ota.py.

Does not demonstrate: the two real images beside each other (sdv/drill/README.md's run does), or anything on a board.
"""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any, Dict, List

import pytest

import test_sdv_ota as base
import test_sdv_ota_lite_release as rl
from test_sdv_ota import APP, Host

HERE = Path(__file__).resolve().parent
OTA_DIR = HERE.parent / "sdv" / "ota"
OVER = "overspeed-warning"
FIRST_BOX, OVER_BOX = "sdv-ota-app", "sdv-ota-app-" + OVER


@pytest.fixture(scope="module")
def ota() -> Any:
    import types
    return types.SimpleNamespace(**{n: base._import(OTA_DIR, "ota_" + n) for n in ("lite", "manifest", "docker", "health", "update")})


class OneApp(base.FakeSource):
    """The databroker's leaves of one application: what its own containers publish, whatever the other's do."""

    def __init__(self, host: Any, app: str) -> None:
        super().__init__(host)
        self.app, self.fields = app, host.ota.health.leaf_fields(app)[1]

    def record(self) -> Any:
        every, self.host.docker.history = self.host.docker.history, [c for c in self.host.docker.history if c.labels["sdv.ota.app"] == self.app]
        try:
            return super().record()
        finally:
            self.host.docker.history = every

    def read(self, paths: Any) -> Dict[str, Any]:
        if list(paths) == ["Vehicle.Speed"]:
            raise self.host.ota.health.NotServed("no such leaf")
        rec = self.record() or {}
        return {p: rec.get(self.fields[p]) for p in paths}


class Two(Host):
    def __init__(self, ota: Any, where: Path) -> None:
        super().__init__(ota, where)
        self.w1, self.w2 = base.make_image("w1"), base.make_image("w2")
        self.versions.update({self.w1.image_id: "1.0.0", self.w2.image_id: "1.1.0"})
        for img in (self.v2, self.w1, self.w2):
            self.docker.store[img.store_id] = img.blobs()
        self.over_state = where / "over-state"
        self.over_state.mkdir()
        m = self.manifest_dict()
        m["components"] = [c for c in m["components"] if c["image_id"] != self.v3.image_id]
        m["components"][1]["pull"] = {"via": "local-build", "store_id": self.v2.store_id}
        m["components"] += [{"name": OVER, "class": "app", "form": "container", "image_id": i.image_id, "added": "2099-01-01",
                             "pull": {"via": "local-build", "store_id": i.store_id}, "app_version": self.versions[i.image_id],
                             "allowed_scenarios": [base.S42, base.S43]} for i in (self.w1, self.w2)]
        self.m = dict(m, places=[OVER])
        self.write_manifest(self.m)

    def pair(self) -> Any:
        first = self.updater(source_factory=lambda: OneApp(self, APP))
        state, self.state = self.state, self.over_state
        over = self.updater(source_factory=lambda: OneApp(self, OVER), place=OVER)
        self.state = state
        return first, over

    def runs(self) -> Dict[str, str]:
        return {n: c.image_id for n, c in self.docker.containers.items() if self.docker.status_of(c) == "running"}

    def app_file(self) -> Dict[str, Any]:
        return json.loads((self.status_dir / "app-state.json").read_bytes())


@pytest.fixture
def two(ota: Any, tmp_path_factory: Any) -> Two:
    return Two(ota, tmp_path_factory.mktemp("ota"))


def both(us: Any) -> List[Any]:
    return [u.poll_once() for u in us]


def ask(two: Two, us: Any, img: Any) -> List[Any]:
    two.spool(img.image_id)
    return both(us)


def seq(two: Two, app: str) -> int:
    return int(OneApp(two, app).record()["seq"])


def test_each_is_updated_and_rolled_back_while_the_others_heartbeat_goes_on(two):
    us = two.pair()
    assert ask(two, us, two.v1) == ["applied", None] and ask(two, us, two.w1) == [None, "applied"]
    assert two.runs() == {FIRST_BOX: two.v1.image_id, OVER_BOX: two.w1.image_id}
    for new, old, box, other, other_app in ((two.v2, two.v1, FIRST_BOX, OVER_BOX, OVER), (two.w2, two.w1, OVER_BOX, FIRST_BOX, APP)):
        same, beat = two.docker.containers[other], seq(two, other_app)
        two.behaviour[new.image_id] = "degraded"
        assert [r for r in ask(two, us, new) if r] == ["rolled-back"]
        assert two.runs()[box] == old.image_id and two.docker.containers[other] is same and seq(two, other_app) > beat
        assert two.status() == {"image_id": old.image_id, "scenario": None, "result": "rolled-back"}
        beat = seq(two, other_app)
        two.behaviour.pop(new.image_id)
        two.spool(raw=json.dumps({"scenario": None, "image_id": new.image_id}, indent=3).encode())       # other bytes: a request of its own
        assert [r for r in both(us) if r] == ["applied"]
        assert two.runs()[box] == new.image_id and two.docker.containers[other] is same and seq(two, other_app) > beat
        assert two.status() == {"image_id": new.image_id, "scenario": None, "result": "applied"}


def test_a_restart_of_the_board_brings_both_back_each_by_its_own_journal(two):
    us = two.pair()
    ask(two, us, two.v1)
    ask(two, us, two.w1)
    for c in two.docker.containers.values():
        c.stopped_at = two.clock.t
    two.clock.sleep(30)
    assert [u.reconcile() for u in two.pair()] == ["started", "started"]
    assert two.runs() == {FIRST_BOX: two.v1.image_id, OVER_BOX: two.w1.image_id}


def test_after_a_reboot_the_last_answer_of_any_place_stands(two):
    us = two.pair()
    ask(two, us, two.v1)
    ask(two, us, two.w1)
    last = two.status()
    for order in ((0, 1), (1, 0)):
        (two.status_dir / "status.json").unlink()
        us = two.pair()
        for k in order:
            us[k].restore_status()
        assert two.status() == last


def test_a_record_nobody_can_place_is_answered_once_by_the_first_place(two):
    us = two.pair()
    for raw in (b"{", json.dumps({"image_id": two.stranger.image_id, "scenario": None}, separators=(",", ":")).encode(),
                json.dumps({"image_id": None, "scenario": "no-such"}, separators=(",", ":")).encode()):
        two.spool(raw=raw)
        assert both(us) == ["refused", None]
    assert not two.docker.containers


def test_a_manifest_with_no_place_leaves_everything_as_it_was(two):
    two.write_manifest({k: v for k, v in two.m.items() if k != "places"})
    u = two.updater()
    two.spool(two.v1.image_id)
    assert u.poll_once() == "applied"
    two.spool(two.w1.image_id)
    u.source_factory = lambda: OneApp(two, OVER)
    u.poll_once()
    assert set(two.docker.containers) == {FIRST_BOX}, "one application at a time"
    assert "at" not in json.loads((two.state / "status-kept.json").read_bytes())["status"]


def test_the_driver_is_told_of_the_missing_one(two):
    us = two.pair()
    ask(two, us, two.v1)
    ask(two, us, two.w1)
    two.docker.containers[OVER_BOX].stopped_at = two.clock.t
    two.clock.sleep(60)
    for u in reversed(us):
        u._say_app()
    assert json.loads((two.status_dir / ("app-state.%s.json" % OVER)).read_bytes()) == {"name": OVER, "state": "missing"}
    assert two.app_file() == {"name": OVER, "state": "missing"}


def test_worst_app_first(ota):
    run, miss, wait = ("a", "running", 100.0), ("b", "missing", 1.0), ("c", "missing-until-parked", 100.0)
    old = ("d", "running", 100.0 - ota.lite.APP_STATE_OLD_S - 1)
    for apps, want in (((run, miss, wait, old), miss), ((run, old, wait), wait), ((run, old), old), ((run, run), run)):
        assert ota.lite.worst_app(apps, 100.0) == want


def test_the_same_application_never_runs_in_two_places(two):
    """After an application was given a place of its own, its container of the first place still runs."""
    two.write_manifest({k: v for k, v in two.m.items() if k != "places"})
    u = two.updater(source_factory=lambda: OneApp(two, OVER))
    two.spool(two.w1.image_id)
    assert u.poll_once() == "applied"
    two.write_manifest(two.m)
    us = two.pair()
    assert ask(two, us, two.w2) == [None, "refused"] and set(two.docker.containers) == {FIRST_BOX}
    two.docker.stop(FIRST_BOX)
    assert us[0].reconcile() != "started", "the first place no longer starts it"
    two.spool(two.w1.image_id)
    assert both(us) == [None, "applied"]


def test_a_place_takes_no_scenario_and_repeats_the_one_in_force(two):
    us = two.pair()
    two.marker.write_bytes(b"")
    two.spool(two.v1.image_id, base.S42)
    assert both(us) == ["applied", None]
    two.spool(two.w1.image_id, base.S43)
    assert both(us) == [None, "refused"]
    two.spool(two.w1.image_id, base.S42)
    assert both(us) == [None, "applied"]
    assert two.status() == {"image_id": two.w1.image_id, "scenario": base.S42, "result": "applied"}


@pytest.mark.parametrize("ends", [0, 1])
def test_one_places_end_of_a_switch_leaves_the_others_request_not_to_drive(two, ota, ends):
    """Both ask in one second, so the file has the same bytes from either; or the one that ends renewed it last."""
    us = two.pair()
    path = two.status_dir / ota.update.DRIVE_REQUEST_FILE
    for asks in ((1 - ends, ends), (ends, 1 - ends)):
        for k in asks:
            us[k]._request_inhibit()
        us[ends]._allow_driving()
        assert path.exists() and ota.update.drive_requested(two.status_dir, two.clock.time())
        us[1 - ends]._allow_driving()
        assert not ota.update.drive_requested(two.status_dir, two.clock.time() + ota.update.DRIVE_REQUEST_MAX_AGE_S + 1), "it ends by its age"


def _old_vehicle(two, listed=True):
    """One updater from before `places`, with the hazard application; then the manifest gets `places` and the place's updater starts."""
    before = {k: v for k, v in two.m.items() if k != "places"}
    if not listed:
        before["components"] = [c for c in before["components"] if c["name"] != OVER]
    two.write_manifest(before)
    app = [APP]
    first = two.updater(source_factory=lambda: OneApp(two, app[0]))
    two.spool(two.v1.image_id)
    assert first.poll_once() == "applied"
    app[0] = OVER
    two.write_manifest(two.m)
    return first, two.pair()[1]


@pytest.mark.parametrize("listed", [True, False])
@pytest.mark.parametrize("order", [(0, 1), (1, 0)])
def test_an_updater_from_before_places_leaves_the_hazard_application_where_it_is(two, order, listed):
    us = _old_vehicle(two, listed)
    two.spool(two.w1.image_id)
    got = {k: us[k].poll_once() for k in order}
    assert got == {0: None, 1: "applied"}
    assert two.runs() == {FIRST_BOX: two.v1.image_id, OVER_BOX: two.w1.image_id} and two.status()["result"] == "applied"
    two.spool(two.v2.image_id)
    assert [us[k].poll_once() for k in (0, 1)] == ["refused", None], "its own application too, until it is started again"
    assert "start every updater again" in [x["reason"] for x in two.log() if x["event"] == "refused"][-1]
    two.spool(two.w2.image_id)
    assert both(two.pair()) == [None, "applied"]


@pytest.mark.parametrize("order", [(0, 1), (1, 0)])
@pytest.mark.parametrize("again", [0, 1])
def test_places_taken_out_while_the_place_still_runs_end_no_application(two, order, again):
    """`again` 1: the first updater was started again on the new manifest, 0: neither was."""
    us = two.pair()
    ask(two, us, two.v1)
    ask(two, us, two.w1)
    was = two.runs()
    two.write_manifest({k: v for k, v in two.m.items() if k != "places"})
    if again:
        us = (two.updater(source_factory=lambda: OneApp(two, OVER)), us[1])
    two.spool(two.w2.image_id)
    got = {k: us[k].poll_once() for k in order}
    assert got == {0: "refused", 1: None} and two.runs() == was


def test_a_manifest_that_cannot_be_read_now_is_no_change_of_places(two):
    us = two.pair()
    for bad in ("{", "[]", '{"components": 1}'):
        two.manifest_path.write_text(bad, encoding="utf-8")
        assert us[0]._places_now() == [OVER]
    two.manifest_path.unlink()
    assert ask(two, us, two.v1) == ["applied", None]


def test_teardown_asks_which_when_an_application_has_a_place_of_its_own(two, ota, capsys):
    us = two.pair()
    ask(two, us, two.v1)
    ask(two, us, two.w1)
    where = ["--status-dir", str(two.status_dir)]
    assert ota.lite.main(["teardown", *where], docker=two.docker) == 2
    said = capsys.readouterr().err
    assert FIRST_BOX + ", " + OVER_BOX in said and "--place NAME" in said and "--all" in said and set(two.runs()) == {FIRST_BOX, OVER_BOX}
    assert ota.lite.main(["teardown", "--place", APP, *where], docker=two.docker) == 0
    assert set(two.runs()) == {OVER_BOX} and two.app_file() == {"name": APP, "state": "missing"}
    assert ota.lite.main(["teardown", *where], docker=two.docker) == 2, "the first place is empty: the word is still asked for"
    ask(two, us, two.v2)
    assert ota.lite.main(["teardown", "--place", OVER, *where], docker=two.docker) == 0 and set(two.runs()) == {FIRST_BOX}
    assert json.loads((two.status_dir / ("app-state.%s.json" % OVER)).read_bytes())["state"] == "missing"
    ask(two, us, two.w2)
    assert ota.lite.main(["teardown", "--all", *where], docker=two.docker) == 0 and not two.docker.containers


@pytest.mark.parametrize("change", [["no-such-app"], ["vss-claim-bridge"], [OVER, OVER], [], "x", [APP + "\n"]])
def test_places_name_applications_of_the_manifest(two, ota, change):
    two.write_manifest(dict(two.m, places=change))
    with pytest.raises(ota.manifest.ManifestRefused):
        ota.manifest.load(two.manifest_path, "pc", "amd64")


def test_a_state_directory_serves_one_place(two, ota):
    first, over = two.pair()
    over.claim_state_dir()
    ask(two, (first, over), two.v1)
    say = ota.lite.place_problems
    assert say(OVER, [OVER], two.over_state) == [] and say(None, [OVER], two.state) == []
    assert say(None, [OVER], two.over_state) and say(OVER, [OVER], two.state)
    assert say(APP, [OVER], two.over_state) == ["--place names no application of the manifest's places"]


def test_the_boot_unit_of_a_place_lies_beside_the_first_ones(tmp_path):
    import time
    env = dict(os.environ, SDV_RECONCILE_ROOT=str(tmp_path / "root"), SDV_SYSTEMCTL="/bin/true")
    (tmp_path / "root").mkdir()
    py = tmp_path / "python"
    py.write_text("#!/bin/sh\nexit 0\n")
    py.chmod(0o755)

    def do(*words: str) -> int:
        return subprocess.run(["bash", str(OTA_DIR / "install-reconcile.sh"), *words], env=env, timeout=60).returncode
    args = ["--manifest", "/m/m.json", "--host-role", "pc", "--arch", "amd64", "--wait-databroker", "1", "--valid-until",
            time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 3600)), "--state"]
    units, envs = (tmp_path / "root/etc" / d for d in ("systemd/system", "sdv-local"))
    assert do("install", "--python", str(py), "--", *args, "/m/one") == 0
    plain = (units / "ota-reconcile.service").read_bytes()
    assert plain == (OTA_DIR / "ota-reconcile.service").read_bytes()
    assert do("install", "--python", str(py), "--", *args, "/m/two", "--place", OVER) == 0
    text = (units / ("ota-reconcile-%s.service" % OVER)).read_text()
    assert "\nEnvironmentFile=/etc/sdv-local/ota-reconcile-%s.env\n" % OVER in text
    assert "--place " + OVER in (envs / ("ota-reconcile-%s.env" % OVER)).read_text()
    assert (units / "ota-reconcile.service").read_bytes() == plain and OVER not in (envs / "ota-reconcile.env").read_text()
    assert do("install", "--python", str(py), "--", *args, "/m/two", "--place", "../x") == 2
    assert do("remove", "--place", OVER) == 0
    assert sorted(p.name for p in units.iterdir()) == ["ota-reconcile.service"] and sorted(p.name for p in envs.iterdir()) == ["ota-reconcile.env"]


# ============================================================ releases: what each place counts (test_sdv_ota_lite_release.py's stand-ins)

class Speed(OneApp):
    def read(self, paths: Any) -> Dict[str, Any]:
        return {"Vehicle.Speed": 0} if list(paths) == ["Vehicle.Speed"] else super().read(paths)


class Signed(rl.Rel):
    """Rel over two places: statements for either application, whose images no manifest lists."""

    def __init__(self, ota: Any, host: Any, tmp: Path) -> None:
        super().__init__(ota, host, tmp)
        self.o4, self.o5, self.o6 = (base.make_image("o%d" % k, "arm64") for k in (4, 5, 6))
        for img, ver in ((self.o4, "2.0.0"), (self.o5, "2.1.0"), (self.o6, "2.2.0")):
            host.versions[img.image_id] = self.versions[img.image_id] = ver
            host.docker.pullable["%s/sdv-twin/%s@%s" % (base.REGISTRY, OVER, img.store_id)] = img.blobs()

    def write(self, role: str = "orin", arch: str = "arm64", section: Any = "default") -> None:
        m = self.h.manifest_dict(role, arch)
        w = base.make_image("w0", "arm64")
        m["components"].append({"name": OVER, "class": "app", "form": "container", "image_id": w.image_id, "added": "2099-01-01",
                                "app_version": "1.0.0",
                                "pull": {"via": "local-build", "store_id": w.store_id},
                                "allowed_scenarios": [base.S42, base.S43]})
        self.h.write_manifest(dict(m, ota=self.section(), places=[OVER]))

    def pair(self, over_state: Path) -> Any:
        first = self.updater(source_factory=lambda: Speed(self.h, APP))
        mine, self.h.state = self.h.state, over_state
        over = self.updater(source_factory=lambda: Speed(self.h, OVER), place=OVER)
        self.h.state = mine
        return first, over

    def ask(self, us: Any, img: Any, seq: int, **over: Any) -> List[Any]:
        """A statement and a request for it, in other bytes each time: two requests in a row are two."""
        self.asked = getattr(self, "asked", 0) + 1
        self.put(img, seq, **over)
        self.h.spool(raw=json.dumps({"image_id": img.image_id, "scenario": None}).encode() + b" " * self.asked)
        return both(us)


@pytest.fixture
def signed(tmp_path_factory: Any) -> Any:
    if rl.MISSING:
        pytest.skip("openssl Ed25519: " + rl.MISSING)
    import types
    mods = {n: base._import(OTA_DIR, "ota_" + n) for n in ("lite", "manifest", "docker", "health", "update")}
    ota = types.SimpleNamespace(release=base._import(OTA_DIR, "release"), **mods)
    host = Host(ota, tmp_path_factory.mktemp("ota"))
    over = host.state.parent / "over-state"
    over.mkdir()
    return Signed(ota, host, tmp_path_factory.mktemp("rel")), over


def _why(state: Path) -> List[Any]:
    return [(x["step"], x["reason"]) for x in map(json.loads, (state / "ota-lite.jsonl").read_text().splitlines()) if x["event"] == "refused"]


@pytest.mark.parametrize("test", [True, False])
def test_each_place_refuses_an_older_release_of_its_own_application(signed, test):
    """One ledger numbers the releases of both: 1 and 3 are the hazard application's, 2 and 4 the overspeed warning's."""
    s, over_state = signed
    us = s.pair(over_state)
    assert [s.ask(us, s.v4, 1, test=test), s.ask(us, s.o4, 2, app=OVER, test=test)] == [["applied", None], [None, "applied"]]
    assert [s.ask(us, s.v5, 3, test=test), s.ask(us, s.o5, 4, app=OVER, test=test)] == [["applied", None], [None, "applied"]]
    runs = {n: c.image_id for n, c in s.h.docker.containers.items()}
    assert runs == {FIRST_BOX: s.v5.image_id, OVER_BOX: s.o5.image_id}
    kind = "test" if test else "release"
    installed = [json.loads((d / "release.json").read_bytes())[kind]["sequence"] for d in (s.h.state, over_state)]
    assert installed == [3, 4], "each place counts what it installed"
    assert s.ask(us, s.v4, 1, test=test) == ["refused", None] and s.ask(us, s.o4, 2, app=OVER, test=test) == [None, "refused"]
    assert _why(s.h.state)[-1][0] == _why(over_state)[-1][0] == "anti-rollback"
    assert {n: c.image_id for n, c in s.h.docker.containers.items()} == runs
    assert s.ask(us, s.v6, 5, test=test) == ["applied", None], "the other place's higher sequence stops no release of this one"


def test_a_place_takes_no_release_with_a_payload_for_the_cockpit(signed):
    s, over_state = signed
    us = s.pair(over_state)
    assert s.ask(us, s.o4, 1, app=OVER, companions=["sha256:" + "7" * 64]) == [None, "refused"]
    assert "payload for the Pi 5" in _why(over_state)[-1][1] and not s.h.docker.containers


def test_a_new_places_first_release_is_held_to_no_sequence(signed):
    """The limit that README.md names ("A place of its own"): what the first place installed of the application before does not count."""
    s, over_state = signed
    m = json.loads(s.h.manifest_path.read_text(encoding="utf-8"))
    s.h.write_manifest({k: v for k, v in m.items() if k != "places"})
    u = s.updater()
    s.put(s.o5, 4, app=OVER)
    s.h.spool(s.o5.image_id)
    u.source_factory = lambda: Speed(s.h, OVER)
    assert u.poll_once() == "applied"
    s.h.write_manifest(m)
    assert s.ask(s.pair(over_state), s.o4, 2, app=OVER)[1] == "refused", "it still runs in the first place"
    s.ota.lite.main(["teardown", "--status-dir", str(s.h.status_dir)], docker=s.h.docker)
    assert s.ask(s.pair(over_state), s.o4, 2, app=OVER) == [None, "applied"]
