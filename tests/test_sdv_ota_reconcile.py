"""test_sdv_ota_reconcile.py -- ota-lite's boot-time reconcile unit made usable at boot (sdv/ota).

What it holds:
  * reconcile waits for the databroker before any start (--wait-databroker S): one probe, then one every 5 s up to S
    seconds; a databroker that never answers ends it `deferred`: no container removed or started, no start counted,
    no status written, the journal kept, exit 1. The probe comes after the no-journal, running and measurement
    outcomes, and before the old container is removed;
  * a databroker that answers but holds no Vehicle.Speed yet is waited for in the same way, and one that serves no speed is
    not; the real hazard app passes the real health check when the drive starts late;
  * `run` takes no wait: its start-time reconcile probes once, and while a reconcile ends `deferred` or `busy` it
    reconciles again at each poll and processes no spool record; after any other outcome it never reconciles again;
  * the status at boot: the status directory made (root, 0755) before a cut switch's status is written; when it cannot
    be made, `status-error` once and the journal settled with `status_pending`, which a later reconcile writes from
    Docker's running image without touching a container;
  * one reconcile at a time (a flock on <STATE>/reconcile.lock, `busy`), and `unit start` refused while the boot unit
    is active or activating;
  * --valid-until: past it at the start or after the wait, `expired`, nothing touched;
  * the boot unit (Type=exec, RuntimeMaxSec=1200, ExecStart unchanged) and its installer: --wait-databroker and
    --valid-until required, no path the unit reads at boot under /run, /tmp, /dev/shm or /var/tmp and none relative,
    none of the /run options and no --after-start among the arguments, the placement drop-in written and removed,
    and `remove` stopping the unit first.

Stand-ins only: the fake Docker and AppState source of test_sdv_ota.py, a databroker that can be "not answering", the
fake clock, and for the installer a stand-in root and systemctl (SDV_RECONCILE_ROOT, SDV_SYSTEMCTL), with the
volatile directories taken under that root. No test runs git, Docker or systemctl. 900 s, 1200 s, 24 h and 5 s are
design bounds; every path, digest and time here is a stand-in.

Does not demonstrate: the unit on a board, that it starts at boot or that Requisite= holds there, that the probe reads
the real databroker as the stand-in does, a real power cut, or any timing.
"""
from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import time
import types
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import pytest

import test_sdv_ota as base
import test_sdv_ota_lite_release as rel
from test_sdv_ota import OTA_DIR, Host

UNIT_FILE = OTA_DIR / "ota-reconcile.service"
INSTALL = OTA_DIR / "install-reconcile.sh"
posix = pytest.mark.skipif(os.name != "posix", reason="stand-in executables by their shebang, flock and bash")


@pytest.fixture(scope="module")
def ota() -> Any:
    mods = {n: base._import(OTA_DIR, "ota_" + n) for n in ("lite", "manifest", "docker", "health")}
    return types.SimpleNamespace(release=base._import(OTA_DIR, "release"), **mods)


@pytest.fixture
def host(ota: Any, tmp_path_factory: Any) -> Host:
    return Host(ota, tmp_path_factory.mktemp("ota"))


class Broker:
    """The databroker as the probe and the check see it: 'not answering' raises on every read, as kuksa-client's
    read does when no databroker answers within its deadline (ota_kuksa.py); for the first `down` reads, or for ever
    with down=None. Then it answers as `inner` does. `times` holds the fake clock at each read."""

    def __init__(self, host: Host, down: Optional[int] = None) -> None:
        self.inner, self.clock, self.down = host.source, host.clock, down
        self.reads = 0
        self.times: List[float] = []

    def read(self, paths: Sequence[str]) -> Dict[str, Any]:
        self.reads += 1
        self.times.append(self.clock.t)
        if self.down is None or self.reads <= self.down:
            raise ConnectionError("no databroker answers")
        return self.inner.read(paths)


def _files(host: Host) -> Dict[str, Optional[bytes]]:
    """The bytes of what a reconcile that touches nothing must leave as it was."""
    out: Dict[str, Optional[bytes]] = {}
    for p in (host.state / "journal.json", host.state / "state.json", host.status_dir / "status.json",
              host.state / "release.json"):
        out[str(p)] = p.read_bytes() if p.exists() else None
    return out


def _touching(host: Host, before: int) -> List[str]:
    return [c[0][0] for c in host.docker.calls[before:] if c[0][0] not in ("container", "image", "version")]


def _outcomes(host: Host) -> List[Dict[str, Any]]:
    return [e for e in host.log() if e["event"] == "reconcile"]


def _records(host: Host, since: int) -> List[Dict[str, Any]]:
    """The spool records processed after the log's first `since` lines."""
    return [e for e in host.log()[since:] if e["event"] == "record"]


def _args(host: Host, *extra: str) -> List[str]:
    return ["--manifest", str(host.manifest_path), "--host-role", "pc", "--arch", "amd64", "--state", str(host.state),
            "--spool-dir", str(host.spool_dir), "--status-dir", str(host.status_dir), "--runtime-dir", str(host.runtime),
            "--docker-config", str(host.docker_config), "--registry-file", str(host.registry_file), "--home", str(host.home),
            *extra]


def _main(ota: Any, host: Host, argv: List[str], source: Any, sleep: Any = None) -> int:
    return ota.lite.main(argv, docker=host.docker, source_factory=lambda: source, clock=host.clock.mono, wall=host.clock.time,
                         sleep=sleep or host.clock.sleep, hook=host.hook)


def _iso(epoch: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(epoch))


# --- R1-R5: the wait for the databroker ------------------------------------------------------------------------

def _probes(host: Host) -> int:
    return int([e["probes"] for e in host.log() if e["event"] == "databroker"][-1])


def _back_blind(host: Host) -> None:
    """The version that ran before runs, with no databroker to judge it by; the new one was not started."""
    assert _running(host) == host.v1.image_id and _starts_of(host, host.v2) == 0
    assert host.status() == {"image_id": host.v1.image_id, "scenario": None, "result": "rolled-back"}
    j = rel._journal(host)
    assert (j["state"], j["current"]["image_id"], j["rollback"]) == ("settled", host.v1.image_id, None)


def _lost(host: Host, img: Any) -> None:
    """The image is no longer in the store."""
    host.docker.store.pop(img.store_id)


def test_r1_a_databroker_that_never_answers_brings_back_the_version_that_ran(host, ota, capsys):
    rel._switching(host)
    broker = Broker(host)
    assert _main(ota, host, ["reconcile"] + _args(host, "--wait-databroker", "900"), broker) == 0
    assert "started" in capsys.readouterr().out
    _back_blind(host)
    assert host.docker.containers["sdv-ota-app"].t0 - broker.times[0] >= 900        # it waited the whole bound
    assert [e["outcome"] for e in _outcomes(host)] == ["started"]


def test_r1_with_no_version_that_ran_a_dead_databroker_defers_and_touches_nothing(host):
    rel._switching(host)
    _lost(host, host.v1)
    before, files = len(host.docker.calls), _files(host)
    assert host.updater(source_factory=lambda: Broker(host), wait_databroker=900).reconcile() == "deferred"
    assert _touching(host, before) == [] and _files(host) == files and rel._journal(host)["state"] == "switching"


@pytest.mark.parametrize("before_is_there", [True, False], ids=["with-one-before", "with-none"])
def test_r1_a_new_version_whose_check_was_cut_does_not_run_on_without_one(host, before_is_there):
    """ota-lite stopped (not the board) just after the new container started: the journal says switching and the app
    runs. No check can be made, so it is stopped, and the version before starts when there is one."""
    rel._cut_after_the_run(host)
    if not before_is_there:
        _lost(host, host.v1)
    broker = Broker(host)
    u = host.updater(source_factory=lambda: broker)
    assert u.run_start() == ("started" if before_is_there else "deferred")
    assert [e["image_id"] for e in host.log() if e["event"] == "unchecked"] == [host.v2.image_id]
    assert _starts_of(host, host.v2) == 1
    if before_is_there:
        assert _running(host) == host.v1.image_id and host.status()["result"] == "rolled-back"
        return
    assert _running(host) is None and rel._journal(host)["state"] == "switching"
    _polls(host, u, 700)
    assert _running(host) is None and _starts_of(host, host.v2) == 1
    broker.down = 0                                            # now it can be judged
    _polls(host, u, 20)
    assert _running(host) == host.v2.image_id and host.status()["result"] == "applied" and _starts_of(host, host.v2) == 2


@pytest.mark.parametrize("ends", ["exits", "will-not-run"])
def test_a_version_before_that_does_not_stay_up_is_tried_every_ten_minutes_while_no_databroker_answers(host, ends):
    """The hour's starts are not used up by it, and the first answer ends the wait."""
    rel._switching(host)
    broker = Broker(host)
    real = host.docker.run
    if ends == "exits":
        host.behaviour[host.v1.image_id] = "exits"
    else:
        def run(argv: Sequence[str]) -> Any:
            r = real(argv)
            host.docker.containers.clear()
            return type(r)(125, "", "no space left on device")
        host.docker.run = run
    u = host.updater(source_factory=lambda: broker)
    t0, n = host.clock.t, _starts_of(host, host.v1)
    u.run_start()
    _polls(host, u, 3600)
    assert 3 <= _starts_of(host, host.v1) - n <= 7 and _starts_of(host, host.v2) == 0 and _running(host) is None
    assert host.clock.t - t0 >= 3600
    host.docker.run = real
    host.behaviour.pop(host.v1.image_id, None)
    broker.down = 0
    _polls(host, u, 20 if ends == "exits" else 620)             # a `docker run` that itself failed is no matter of the databroker
    assert _running(host) is not None and _starts_of(host, host.v2) <= 1


def test_r2_a_databroker_answering_within_the_wait_lets_the_cut_switch_finish(host, ota):
    rel._switching(host)
    broker = Broker(host, down=3)
    u = host.updater(source_factory=lambda: broker, wait_databroker=900)
    assert u.reconcile() == "started"
    assert host.docker.containers["sdv-ota-app"].image_id == host.v2.image_id
    assert host.status()["result"] == "applied" and host.status()["image_id"] == host.v2.image_id
    assert broker.times[:4] == [broker.times[0] + 5.0 * k for k in range(4)]     # one probe every 5 s (design value)
    assert [e["probes"] for e in host.log() if e["event"] == "databroker"][-1] == 4          # after one for each switch before


def test_r3_a_wait_of_0_is_exactly_one_probe(host):
    rel._switching(host)
    assert host.updater(source_factory=lambda: Broker(host), wait_databroker=0).reconcile() == "started"
    assert _probes(host) == 1


@pytest.mark.parametrize("case", ["no-journal", "running"])
def test_r4_the_probe_comes_after_the_no_journal_and_running_outcomes(host, case):
    if case == "running":
        host.spool(host.v1.image_id)
        assert host.updater().poll_once() == "applied"
    broker = Broker(host)
    assert host.updater(source_factory=lambda: broker, wait_databroker=900).reconcile() == case
    assert broker.reads == 0


def test_r4_the_probe_comes_after_the_measurement_outcome(rh):
    assert rh.apply(rh.h.v1) == "applied"
    rel._cut(rh.h)
    rh.measurement.write_bytes(b"")
    broker = Broker(rh.h)
    assert rh.updater(source_factory=lambda: broker, wait_databroker=900).reconcile() == "measurement"
    assert broker.reads == 0


@pytest.fixture
def rh(ota: Any, host: Host, tmp_path_factory: Any) -> Any:
    if rel.MISSING:
        pytest.skip("openssl Ed25519: " + rel.MISSING)
    return rel.Rel(ota, host, tmp_path_factory.mktemp("rel"))


class _TooLong(BaseException):
    """The wait went on past its bound (a test's guard: the loop would otherwise never end)."""


def test_r5_the_wait_ends_at_its_bound_never_earlier(host):
    rel._switching(host)
    broker = Broker(host)
    t0 = host.clock.t

    def sleep(dt: float) -> None:
        host.clock.sleep(dt)
        if "sdv-ota-app" not in host.docker.containers and host.clock.t > t0 + 900 + 60:
            raise _TooLong()
    assert host.updater(source_factory=lambda: broker, wait_databroker=900, sleep=sleep).reconcile() == "started"
    assert host.docker.containers["sdv-ota-app"].t0 == t0 + 900
    probes = broker.times[:_probes(host)]
    assert probes[0] == t0 and probes[-1] == t0 + 900                   # the last probe at the bound, none after it
    assert all(b - a == 5.0 for a, b in zip(probes, probes[1:]))


def test_the_probe_reads_the_leaves_the_check_reads(host, ota):
    rel._switching(host)
    seen: List[List[str]] = []

    class Seen:
        def read(self, paths: Sequence[str]) -> Dict[str, Any]:
            seen.append(list(paths))
            return host.source.read(paths)
    assert host.updater(source_factory=Seen, wait_databroker=900).reconcile() == "started"
    _branch, fields = ota.health.leaf_fields(base.APP)
    assert seen[0] == sorted(fields)


def test_no_source_at_all_is_a_databroker_not_answering(host):
    rel._switching(host)

    def none() -> Any:
        raise ConnectionError("no channel")
    assert host.updater(source_factory=none, wait_databroker=0).reconcile() == "started"
    _back_blind(host)


def test_a_probe_with_no_answer_closes_its_source_and_the_next_probe_opens_a_fresh_one(host):
    """A source whose read raised is closed and dropped, so a databroker started late in the wait is not missed while a
    failed channel waits out its own reconnect back-off; the source of the probe that answered is the check's."""
    rel._switching(host)
    broker = Broker(host, down=3)
    made: List[Any] = []
    closed: List[Any] = []

    class Fresh:
        def __init__(self) -> None:
            made.append(self)

        def read(self, paths: Sequence[str]) -> Dict[str, Any]:
            return broker.read(paths)

        def close(self) -> None:
            closed.append(self)
    assert host.updater(source_factory=Fresh, wait_databroker=900).reconcile() == "started"
    assert len(made) == 4 and closed == made[:3]


def test_a_source_whose_close_raises_is_dropped_and_the_wait_goes_on(host):
    """A channel that never connected may refuse to close: the wait still opens a fresh source and ends started."""
    rel._switching(host)
    broker = Broker(host, down=2)
    made: List[Any] = []

    class Stuck:
        def __init__(self) -> None:
            made.append(self)

        def read(self, paths: Sequence[str]) -> Dict[str, Any]:
            return broker.read(paths)

        def close(self) -> None:
            raise OSError("a channel that never connected")
    assert host.updater(source_factory=Stuck, wait_databroker=900).reconcile() == "started"
    assert len(made) == 3


def test_reconcile_with_no_wait_given_makes_one_probe(host, ota, capsys):
    """--wait-databroker's default is one probe with no sleep: a boot-time wait is asked for, never assumed."""
    rel._switching(host)
    t0 = host.clock.t

    def sleep(dt: float) -> None:
        if "sdv-ota-app" not in host.docker.containers:
            raise _TooLong()
        host.clock.sleep(dt)
    assert _main(ota, host, ["reconcile"] + _args(host), Broker(host), sleep=sleep) == 0
    assert _probes(host) == 1 and host.docker.containers["sdv-ota-app"].t0 == t0


def test_with_no_candidate_to_start_the_probe_reads_the_first_ones_leaves(host, ota):
    """Every image gone from the store: the probe falls back to the current record's own name."""
    rel._switching(host)
    j = rel._journal(host)
    j["current"]["name"] = "some-other-app"
    (host.state / "journal.json").write_text(json.dumps(j), encoding="utf-8")
    host.docker.store.clear()
    seen: List[List[str]] = []

    class Seen:
        def read(self, paths: Sequence[str]) -> Dict[str, Any]:
            seen.append(list(paths))
            return host.source.read(paths)
    host.updater(source_factory=Seen, wait_databroker=0).reconcile()
    _branch, fields = ota.health.leaf_fields("some-other-app")
    assert seen[0] == sorted(fields) and "sdv-ota-app" not in host.docker.containers


def test_the_probe_reads_the_leaves_of_the_candidate_reconcile_would_start(host, ota):
    """A journal record whose name is not its manifest entry's: the probe reads the leaves the check will read (the
    entry's), not leaves the databroker has no path for."""
    rel._switching(host)
    j = rel._journal(host)
    j["current"]["name"] = "some-other-app"
    (host.state / "journal.json").write_text(json.dumps(j), encoding="utf-8")
    seen: List[List[str]] = []

    class Seen:
        def read(self, paths: Sequence[str]) -> Dict[str, Any]:
            seen.append(list(paths))
            return host.source.read(paths)
    assert host.updater(source_factory=Seen, wait_databroker=0).reconcile() == "started"
    _branch, fields = ota.health.leaf_fields(base.APP)
    assert seen[0] == sorted(fields)
    assert host.docker.containers["sdv-ota-app"].image_id == host.v2.image_id


class Undriven:
    """A databroker that answers from the first read on, whose Vehicle.Speed holds nothing before the clock reads `at`
    (None: never). `serves` False: its catalogue has no speed."""

    def __init__(self, ota: Any, host: Host, at: Optional[float], serves: bool = True) -> None:
        self.ota, self.host, self.at, self.serves = ota, host, at, serves

    def read(self, paths: Sequence[str]) -> Dict[str, Any]:
        if "Vehicle.Speed" not in paths:
            return self.host.source.read(paths)
        if not self.serves:
            raise self.ota.health.NotServed("no such leaf")
        return {p: 12.0 if self.at is not None and self.host.clock.t >= self.at else None for p in paths}


@pytest.mark.parametrize("wait, drive_after, outcome", [(900, 60.0, "applied"), (900, None, "rolled-back"), (0, None, "rolled-back")])
def test_no_new_version_is_started_before_the_drive_has_begun(host, ota, wait, drive_after, outcome):
    rel._switching(host)
    t0 = host.clock.t
    source = Undriven(ota, host, None if drive_after is None else t0 + drive_after)
    assert host.updater(source_factory=lambda: source, wait_databroker=wait).reconcile() == "started" and host.status()["result"] == outcome
    if outcome == "applied":
        assert host.docker.containers["sdv-ota-app"].t0 >= t0 + drive_after
        assert host.docker.containers["sdv-ota-app"].image_id == host.v2.image_id
    else:
        _back_blind(host)
        assert host.docker.containers["sdv-ota-app"].t0 == t0 + wait
        assert "Vehicle.Speed" in [e["reason"] for e in host.log() if e.get("answered") is False][-1]


def test_a_databroker_that_serves_no_speed_is_not_waited_for(host, ota):
    """The Pi 4's guest: its databroker has the app's leaves only."""
    rel._switching(host)
    t0 = host.clock.t
    assert host.updater(source_factory=lambda: Undriven(ota, host, None, serves=False), wait_databroker=900).reconcile() == "started"
    assert host.docker.containers["sdv-ota-app"].t0 == t0


@pytest.mark.parametrize("drive_after", [5.0, 60.0])
def test_a_good_app_passes_its_check_however_late_the_drive_starts(host, ota, drive_after):
    """The real hazard app and the real health check on one made-up clock, from reconcile's wait to the check's word."""
    hazard = base._import(base.REPO / "sdv" / "apps" / "hard-brake-hazard", "hazard")
    image = "sha256:" + "a" * 64
    t0 = host.clock.t
    store: Dict[str, Any] = {}
    app: List[Any] = []
    beat = [0.0]

    def apply(actions: Any) -> None:
        for act in actions:
            if isinstance(act, hazard.Publish):
                store.update({path: value for path, value, _dt in act.leaves})

    def driven() -> bool:
        return host.clock.t >= t0 + drive_after

    def sleep(dt: float) -> None:
        end = host.clock.t + dt
        while host.clock.t < end:
            host.clock.t += 0.02                     # the dynamics message's period
            if app and driven():
                for path in hazard.INPUTS:
                    apply(app[0].on_input(path, 0.0, host.clock.t))
            if app and host.clock.t - beat[0] >= hazard.HEARTBEAT_S:
                apply(app[0].on_heartbeat(host.clock.t))
                beat[0] = host.clock.t

    class Source:
        def read(self, paths: Sequence[str]) -> Dict[str, Any]:
            return {p: (0.0 if driven() else None) if p == "Vehicle.Speed" else store.get(p) for p in paths}
    u = host.updater(source_factory=Source, wait_databroker=900, sleep=sleep)
    u._wait_databroker(hazard.APP_NAME)
    app.append(hazard.App(image_id=image))
    apply(app[0].on_subscribed(host.clock.t))
    ok, why, _beats = ota.health.check(Source(), hazard.APP_NAME, hazard.APP_VERSION, image, lambda: "running", host.clock.mono, sleep)
    assert ok, why


# --- R6: the status at boot ------------------------------------------------------------------------------------

def _gone(host: Host) -> Dict[str, Any]:
    """Every /run path the unit leaves at its defaults, absent: status, spool, runtime, docker config, markers."""
    run = host.base / "run" / "sdv-local"
    return dict(status_dir=run / "status" / "v1", spool_dir=run / "spool" / "v1", runtime_dir=run / "ota",
                docker_config=run / "ota" / "docker", marker=run / "twin-control", lock=host.base / "run" / "lock" / "x",
                armed_marker=run / "ota-armed", measurement_marker=run / "measurement")


def test_r6_with_every_run_path_absent_a_cut_switch_ends_started_and_its_status_is_written(host):
    rel._switching(host)
    gone = _gone(host)
    owned: List[Tuple[str, int, int]] = []
    u = host.updater(wait_databroker=900, chown=lambda p, uid, gid: owned.append((str(p), uid, gid)), **gone)
    assert u.reconcile() == "started"
    d = gone["status_dir"]
    assert d.is_dir() and (d.stat().st_mode & 0o777) == 0o755
    assert owned == [(str(d), 0, 0)]                                         # made root's, as unit start makes it
    assert json.loads((d / "status.json").read_bytes()) == {"image_id": host.v2.image_id, "scenario": None,
                                                             "result": "applied"}
    j = rel._journal(host)
    assert j["state"] == "settled" and "status_pending" not in j


def test_r6b_a_status_directory_that_cannot_be_made_leaves_status_pending_for_the_next_reconcile(host):
    rel._switching(host)
    blocker = host.base / "not-a-directory"
    blocker.write_bytes(b"")
    assert host.updater(status_dir=blocker / "status").reconcile() == "started"     # never raises
    assert [e for e in host.log() if e["event"] == "status-error"] != []
    assert len([e for e in host.log() if e["event"] == "status-error"]) == 1
    j = rel._journal(host)
    assert (j["state"], j["status_pending"], j["current"]["image_id"]) == ("settled", "applied", host.v2.image_id)
    before = len(host.docker.calls)
    kept = rel._journal(host)
    good = host.base / "status-later"
    assert host.updater(status_dir=good).reconcile() == "running"
    after = rel._journal(host)
    assert (after["current"], after["rollback"]) == (kept["current"], kept["rollback"])   # the fallback survives
    assert {k: v for k, v in kept.items() if k != "status_pending"} == after       # only status_pending is gone
    assert _touching(host, before) == []                                     # no docker rm or run
    assert json.loads((good / "status.json").read_bytes())["result"] == "applied"
    assert json.loads((good / "status.json").read_bytes())["image_id"] == host.v2.image_id
    assert "status_pending" not in rel._journal(host)


def test_r6_the_status_directory_is_0755_under_any_umask(host):
    rel._switching(host)
    d = _gone(host)["status_dir"]
    old = os.umask(0o077)
    try:
        assert host.updater(status_dir=d, chown=lambda *_a: None).reconcile() == "started"
    finally:
        os.umask(old)
    assert (d.stat().st_mode & 0o777) == 0o755


def test_r6_the_absent_parents_of_the_status_directory_are_made_0755(host):
    """/run is empty at a boot: the parents are made too, readable by the connector, which runs as another user."""
    rel._switching(host)
    d = _gone(host)["status_dir"]
    assert not d.parent.parent.exists()
    old = os.umask(0o022)
    try:
        assert host.updater(status_dir=d, chown=lambda *_a: None).reconcile() == "started"
    finally:
        os.umask(old)
    assert [p.stat().st_mode & 0o777 for p in (d, d.parent, d.parent.parent)] == [0o755] * 3


def _pending(host: Host) -> Path:
    """A cut switch whose status directory could not be made: v2 started and the journal settled with status_pending
    'applied'; then a power cut. The status directory a later reconcile writes to."""
    rel._switching(host)
    blocker = host.base / "not-a-directory"
    blocker.write_bytes(b"")
    assert host.updater(status_dir=blocker / "status").reconcile() == "started"
    assert rel._journal(host)["status_pending"] == "applied"
    rel._cut(host)
    return host.base / "status-later"


def test_a_pending_result_says_rolled_back_once_the_version_before_runs(host):
    """The journal's current fails its check and its rollback target starts: `applied` would name a version that no longer runs."""
    good = _pending(host)
    host.behaviour[host.v2.image_id] = "silent"
    assert host.updater(status_dir=good).reconcile() == "started"
    st = json.loads((good / "status.json").read_bytes())
    assert (st["result"], st["image_id"]) == ("rolled-back", host.v1.image_id)
    assert "status_pending" not in rel._journal(host)


def test_a_pending_status_is_written_even_when_nothing_can_be_started(host):
    good = _pending(host)
    host.docker.store.clear()                                                # every image gone from the store
    assert host.updater(status_dir=good).reconcile() == "none"
    assert json.loads((good / "status.json").read_bytes())["result"] == "applied"
    j = rel._journal(host)
    assert (j["state"], j["current"]) == ("settled", None) and "status_pending" not in j


def test_a_failed_reconcile_after_a_plain_reboot_writes_no_status_where_none_exists(host):
    host.spool(host.v1.image_id)
    assert host.updater().poll_once() == "applied"
    (host.status_dir / "status.json").unlink()
    rel._cut(host)
    host.behaviour[host.v1.image_id] = "silent"
    assert host.updater().reconcile() == "failed"
    assert host.status_bytes() is None


def test_a_pending_status_on_a_settled_journal_whose_current_does_not_run_is_written_after_its_start(host):
    rel._switching(host)
    blocker = host.base / "not-a-directory"
    blocker.write_bytes(b"")
    assert host.updater(status_dir=blocker / "status").reconcile() == "started"
    rel._cut(host)
    good = host.base / "status-later"
    assert host.updater(status_dir=good).reconcile() == "started"            # the settled branch, unchanged
    assert json.loads((good / "status.json").read_bytes())["result"] == "applied"
    assert "status_pending" not in rel._journal(host)


def test_a_failed_reconcile_of_a_cut_switch_makes_the_status_directory_too(host):
    rel._switching(host)
    host.behaviour[host.v1.image_id] = host.behaviour[host.v2.image_id] = "silent"
    gone = _gone(host)["status_dir"]
    assert host.updater(status_dir=gone, chown=lambda *_a: None).reconcile() == "failed"
    assert json.loads((gone / "status.json").read_bytes())["result"] == "rolled-back"
    assert rel._journal(host)["state"] == "switching"                       # kept for the next start: no pending


@pytest.mark.parametrize("journal", [
    {"state": "switching", "status_pending": "applied"}, {"state": "settled", "status_pending": "refused"},
    {"state": "settled", "status_pending": None}], ids=["pending-while-switching", "pending-refused", "pending-null"])
def test_a_journal_whose_status_pending_is_not_a_settled_cut_result_stops_reconcile(host, journal):
    host.spool(host.v1.image_id)
    assert host.updater().poll_once() == "applied"
    j = dict(rel._journal(host), **journal)
    (host.state / "journal.json").write_text(json.dumps(j), encoding="utf-8")
    with pytest.raises(ValueError):
        host.updater().reconcile()


def test_a_deferred_reconcile_keeps_a_pending_status_unwritten(host):
    rel._switching(host)
    blocker = host.base / "not-a-directory"
    blocker.write_bytes(b"")
    assert host.updater(status_dir=blocker / "status").reconcile() == "started"
    rel._cut(host)
    good = host.base / "status-later"
    host.docker.store.clear()                                                # nothing that could start without a databroker
    assert host.updater(status_dir=good, source_factory=lambda: Broker(host), wait_databroker=0).reconcile() == "deferred"
    assert not (good / "status.json").exists() and rel._journal(host)["status_pending"] == "applied"


# --- R7: run ----------------------------------------------------------------------------------------------------

def test_r7_run_against_a_down_databroker_starts_the_version_before_after_one_probe(host, ota):
    rel._switching(host)
    assert _main(ota, host, ["run", "--once"] + _args(host), Broker(host)) == 0
    assert _outcomes(host)[0]["outcome"] == "started" and _probes(host) == 1
    _back_blind(host)


def test_r7b_run_reconciles_again_at_each_poll_and_processes_no_record_until_a_reconcile_touched_something(host):
    rel._switching(host)
    _lost(host, host.v1)                                                    # no version that could start without a databroker
    broker = Broker(host)
    u = host.updater(source_factory=lambda: broker)
    since = len(host.log())
    assert u.run_start() == "deferred"
    host.spool(host.v3.image_id)
    for _ in range(3):
        assert u.run_poll() is None
    assert [e["outcome"] for e in _outcomes(host)] == ["deferred"] * 4
    assert _records(host, since) == []
    broker.down = 0                                                          # the stack is started by hand
    assert u.run_poll() is None                                              # this poll reconciles, nothing more
    assert _outcomes(host)[-1]["outcome"] == "started"
    assert _records(host, since) == []
    assert u.run_poll() == "applied"                                         # the record, at a later poll
    assert host.docker.containers["sdv-ota-app"].image_id == host.v3.image_id
    assert len(_outcomes(host)) == 5


def test_r7b_after_a_failed_reconcile_run_never_reconciles_again(host):
    rel._switching(host)
    host.behaviour[host.v1.image_id] = host.behaviour[host.v2.image_id] = "silent"
    u = host.updater()
    since = len(host.log())
    assert u.run_start() == "failed"
    host.spool(host.v3.image_id)
    for _ in range(3):
        u.run_poll()
    assert [e["outcome"] for e in _outcomes(host)] == ["failed"]
    assert len(_records(host, since)) == 1


def _none(host: Host) -> Dict[str, Any]:
    """A cut switch whose images are both gone from the store: reconcile can start neither and ends none. Returns the
    store as it was, for the caller to put back."""
    rel._switching(host)
    saved = dict(host.docker.store)
    host.docker.store.clear()
    return saved


def test_r7b_after_a_none_reconcile_run_never_reconciles_again(host):
    saved = _none(host)
    u = host.updater()
    since = len(host.log())
    assert u.run_start() == "none"
    host.docker.store.update(saved)
    host.spool(host.v1.image_id)
    for _ in range(3):
        u.run_poll()
    assert [e["outcome"] for e in _outcomes(host)] == ["none"]              # each poll reconciling would rm the app
    assert len(_records(host, since)) == 1
    assert host.docker.containers["sdv-ota-app"].image_id == host.v1.image_id


def _runs(host: Host) -> int:
    return len([c for c in host.docker.calls if c[0][0] == "run"])


def test_r7b_after_a_failed_reconcile_at_a_poll_run_never_reconciles_again(host):
    """The board day's order: run's start defers (no databroker), the stack comes up, the reconcile retried at a poll
    fails its checks; never again, so no later poll removes the app or starts a candidate."""
    rel._switching(host)
    _lost(host, host.v1)                                                    # no version that could start without a databroker
    host.behaviour[host.v1.image_id] = host.behaviour[host.v2.image_id] = "silent"
    broker = Broker(host)
    u = host.updater(source_factory=lambda: broker)
    since = len(host.log())
    assert u.run_start() == "deferred"
    broker.down = 0
    assert u.run_poll() is None
    assert _outcomes(host)[-1]["outcome"] == "failed"
    n, runs = len(_outcomes(host)), _runs(host)
    for _ in range(3):
        u.run_poll()
    assert len(_outcomes(host)) == n and _runs(host) == runs
    assert [e["outcome"] for e in _outcomes(host)][-2:] == ["deferred", "failed"]
    assert _records(host, since) == []


def test_r7b_after_a_none_reconcile_at_a_poll_run_never_reconciles_again(host):
    rel._switching(host)
    _lost(host, host.v1)                                                    # no version that could start without a databroker
    broker = Broker(host)
    u = host.updater(source_factory=lambda: broker)
    since = len(host.log())
    assert u.run_start() == "deferred"
    saved = dict(host.docker.store)
    host.docker.store.clear()                                               # neither image is in the store
    broker.down = 0
    assert u.run_poll() is None
    host.docker.store.update(saved)
    host.spool(host.v3.image_id)
    for _ in range(3):
        u.run_poll()
    assert [e["outcome"] for e in _outcomes(host)] == ["deferred", "none"]  # each poll reconciling would rm the app
    assert len(_records(host, since)) == 1
    assert host.docker.containers["sdv-ota-app"].image_id == host.v3.image_id


def test_a_second_reconcile_after_none_has_no_candidate_and_makes_no_probe(host):
    _none(host)
    assert host.updater().reconcile() == "none"
    broker = Broker(host, down=0)
    assert host.updater(source_factory=lambda: broker, wait_databroker=900).reconcile() == "none"
    assert broker.reads == 0
    j = rel._journal(host)
    assert (j["state"], j["current"], j["rollback"]) == ("settled", None, None)


@posix
def test_r7b_a_busy_start_is_retried_as_a_deferred_one(host):
    rel._switching(host)
    u = host.updater()
    held = _hold(host)
    try:
        assert _within(10, u.run_start) == "busy"
        host.spool(host.v1.image_id)
        assert u.run_poll() is None
    finally:
        os.close(held)
    assert u.run_poll() is None and _outcomes(host)[-1]["outcome"] == "started"
    assert u.run_poll() == "applied"


# --- the hour's bound: many reboots in an hour ---------------------------------------------------------------------

def _reboots(host: Host, n: int) -> Any:
    """`n` boots, one minute apart: Docker runs no app after each, and a new updater starts. The last one's."""
    for _ in range(n):
        rel._cut(host)
        host.clock.t += 60
        u = host.updater()
        last = u.run_start()
    return u, last


def _applied(host: Host) -> None:
    host.spool(host.v1.image_id)
    assert host.updater().poll_once() == "applied"


def _polls(host: Host, u: Any, seconds: int, step: int = 10) -> None:
    for _ in range(0, seconds, step):
        host.clock.t += step
        u.run_poll()


def test_after_a_dozen_reboots_in_an_hour_the_app_comes_back_by_itself(host):
    """12 starts are spent by the first switch and 11 reboots; the 12th reboot's reconcile ends at the bound. The same
    process starts the app once the first start is an hour old, never earlier, and logs no line per poll until then."""
    _applied(host)
    first = json.loads((host.state / "state.json").read_text(encoding="utf-8"))["starts"][0]
    u, last = _reboots(host, 12)
    assert last == "bounds" and "sdv-ota-app" not in host.docker.containers
    n = len(host.log())
    _polls(host, u, int(first + 3600 - host.clock.time()) - 10)
    assert "sdv-ota-app" not in host.docker.containers and len(host.log()) == n
    _polls(host, u, 30)
    assert host.docker.containers["sdv-ota-app"].image_id == host.v1.image_id
    assert _outcomes(host)[-1]["outcome"] == "started"
    n = len(_outcomes(host))
    _polls(host, u, 7200)
    assert len(_outcomes(host)) == n                                        # and never again after it


def test_a_reconcile_held_at_the_bound_waits_for_room_for_the_rollback_target_too(host):
    """The first candidate fails its check: with room for one start only it would take it each time and the rollback
    target would never run."""
    rel._switching(host)
    host.behaviour[host.v2.image_id] = "silent"
    st = json.loads((host.state / "state.json").read_text(encoding="utf-8"))
    now = host.clock.time()
    st["starts"] = [now - 3000 + 100 * i for i in range(12)]
    (host.state / "state.json").write_text(json.dumps(st), encoding="utf-8")
    u = host.updater()
    assert u.run_start() == "bounds"
    before = _runs(host)
    _polls(host, u, 650)                                                    # the first start has left the hour, no other
    assert _runs(host) == before
    _polls(host, u, 100)
    assert _runs(host) == before + 2
    assert host.docker.containers["sdv-ota-app"].image_id == host.v1.image_id


def test_a_record_is_read_and_refused_while_the_bound_holds_the_reconcile(host):
    _applied(host)
    u, last = _reboots(host, 12)
    assert last == "bounds"
    host.spool(host.v2.image_id)
    assert u.run_poll() == "refused"
    assert [e for e in host.log() if e["event"] == "refused"][-1]["step"] == "bounds"


def test_starts_recorded_by_a_clock_that_was_ahead_leave_the_hour_too(host):
    """A board that starts months back after a cut: its recorded starts are ahead of the clock and must not block the app
    until the clock catches up."""
    _applied(host)
    _u, last = _reboots(host, 12)
    assert last == "bounds"
    behind = host.clock.t
    wall = host.clock.time
    u = host.updater(wall=lambda: wall() - 90 * 86400)
    assert u.run_start() == "bounds"
    _polls(host, u, 3500)
    assert "sdv-ota-app" not in host.docker.containers
    _polls(host, u, 200)
    assert host.clock.t > behind and host.docker.containers["sdv-ota-app"].image_id == host.v1.image_id


# --- Docker not answering, and the bound, before anything is touched ----------

@pytest.mark.parametrize("res", base.UNANSWERED)
@pytest.mark.parametrize("which", ["image", "container"])
def test_an_inspect_that_does_not_answer_defers_the_reconcile_and_drops_no_image(host, res, which):
    """An image that cannot be read was taken for one gone from the store: the journal settled with none, for good."""
    _applied(host)
    rel._cut(host)
    base._answers(host, res, lambda a: a[0] in (which, "version"))
    before, n = _files(host), len(host.docker.calls)
    u = host.updater()
    assert u.run_start() == "deferred"
    assert _files(host) == before and _touching(host, n) == []
    assert u.run_poll() is None and _files(host) == before
    host.docker.no_answer = None
    assert u.run_poll() is None and _outcomes(host)[-1]["outcome"] == "started"
    assert host.docker.containers["sdv-ota-app"].image_id == host.v1.image_id


def test_an_image_docker_says_is_gone_is_still_skipped(host):
    _applied(host)
    rel._cut(host)
    host.docker.store.clear()
    assert host.updater().reconcile() == "none"


def _hour_full(host: Host) -> None:
    st = json.loads((host.state / "state.json").read_text(encoding="utf-8"))
    st["starts"] = [host.clock.time()] * 12
    (host.state / "state.json").write_text(json.dumps(st), encoding="utf-8")


def test_a_reconcile_at_the_bound_stops_a_half_switched_container_that_was_never_checked(host):
    rel._cut_after_the_run(host)
    _hour_full(host)
    u = host.updater()
    assert u.run_start() == "bounds"
    assert "sdv-ota-app" not in host.docker.containers and host.status()["image_id"] is None
    assert rel._journal(host)["state"] == "switching"
    _polls(host, u, 3700)
    assert host.docker.containers["sdv-ota-app"].image_id == host.v2.image_id and host.status()["result"] == "applied"


def test_a_reconcile_at_the_bound_leaves_the_old_app_of_a_switch_cut_before_its_stop(host):
    _applied(host)
    real = host.docker.stop

    def cut(name: str) -> Any:
        raise rel._Cut()
    host.docker.stop = cut
    host.spool(host.v2.image_id)
    with pytest.raises(rel._Cut):
        host.updater().poll_once()
    host.docker.stop = real
    assert rel._journal(host)["state"] == "switching"
    _hour_full(host)
    n = len(host.docker.calls)
    assert host.updater().reconcile() == "bounds"
    assert _touching(host, n) == [] and host.docker.containers["sdv-ota-app"].image_id == host.v1.image_id


# --- one image that cannot be read while Docker answers ----------------------------------------------------------------

BAD = (1, "", "Error response from daemon: unable to read the image's config")


def _unreadable(host: Host, *imgs: Any) -> None:
    refs = {i.store_id for i in imgs}
    base._answers(host, BAD, lambda a: a[0] == "image" and a[-1] in refs)


def test_an_unreadable_image_is_skipped_and_named_in_the_journal_and_the_rollback_target_starts(host):
    rel._switching(host)
    _unreadable(host, host.v2)
    assert host.updater().run_start() == "started"
    assert host.docker.containers["sdv-ota-app"].image_id == host.v1.image_id
    j = rel._journal(host)
    assert j["state"] == "settled" and j["current"]["image_id"] == host.v1.image_id and j["unreadable"] == [host.v2.image_id]
    assert host.status() == {"image_id": host.v1.image_id, "scenario": None, "result": "rolled-back"}
    assert host.updater().reconcile() == "running"                         # the journal with its new key is still read


def test_an_unreadable_only_image_keeps_its_record_blocks_no_spool_and_starts_once_it_can_be_read(host):
    _applied(host)
    rel._cut(host)
    _unreadable(host, host.v1)
    u = host.updater()
    assert u.run_start() == "unreadable"
    j = rel._journal(host)
    assert j["current"]["image_id"] == host.v1.image_id and j["unreadable"] == [host.v1.image_id]
    host.spool(host.bridge.image_id)
    assert u.run_poll() == "refused"                                       # the spool is read
    n = len(_outcomes(host))
    _polls(host, u, 580)
    assert len(_outcomes(host)) == n
    host.docker.no_answer = None
    _polls(host, u, 30)
    assert _outcomes(host)[-1]["outcome"] == "started" and "unreadable" not in rel._journal(host)
    assert host.docker.containers["sdv-ota-app"].image_id == host.v1.image_id


def test_one_failed_inspect_while_docker_answers_skips_nothing(host):
    _applied(host)
    rel._cut(host)
    base._answers(host, BAD, lambda a: a[0] == "image", times=1)
    assert host.updater().reconcile() == "started" and "unreadable" not in rel._journal(host)


# --- an app that exits while `run` polls ---------------------------------------------------------------------------------

def _exit(host: Host) -> None:
    host.docker.containers["sdv-ota-app"].stopped_at = host.clock.t


def _running(host: Host) -> Any:
    c = host.docker.containers.get("sdv-ota-app")
    return c.image_id if c is not None and host.docker.status_of(c) == "running" else None


def _started(host: Host) -> Any:
    u = host.updater()
    u.run_start()
    host.spool(host.v1.image_id)
    assert u.run_poll() == "applied"
    return u


def test_run_starts_an_app_that_exited_again_three_times_and_then_says_it_is_down(host):
    u = _started(host)
    for _ in range(3):
        _exit(host)
        _polls(host, u, 20)
        assert _running(host) == host.v1.image_id
        assert host.status() == {"image_id": host.v1.image_id, "scenario": None, "result": "applied"}
    _exit(host)
    before = _runs(host)
    _polls(host, u, 9000)
    assert _runs(host) == before and _running(host) is None
    assert host.status() == {"image_id": None, "scenario": None, "result": "rolled-back"}
    assert [e["left_down"] for e in host.log() if e["event"] == "app-exited"] == [False, False, False, True]
    host.spool(host.v2.image_id)                                           # a new record still acts, and counts anew
    assert u.run_poll() == "applied"
    _exit(host)
    _polls(host, u, 20)
    assert _running(host) == host.v2.image_id


def test_the_count_starts_again_once_a_restarted_app_has_run_for_an_hour(host):
    u = _started(host)
    for _ in range(5):
        _exit(host)
        _polls(host, u, 3800)
        assert _running(host) == host.v1.image_id


def test_an_app_that_exited_and_fails_its_check_gives_way_to_the_rollback_target_and_the_status_says_so(host):
    u = _started(host)
    host.spool(host.v2.image_id)
    assert u.run_poll() == "applied"
    host.behaviour[host.v2.image_id] = "silent"
    _exit(host)
    _polls(host, u, 20)
    assert _running(host) == host.v1.image_id
    assert host.status() == {"image_id": host.v1.image_id, "scenario": None, "result": "rolled-back"}


@pytest.fixture
def exited(rh) -> Tuple[Any, Any]:
    """v2 applied over v1, then it exits and will not pass its check again, and the vehicle drives."""
    u = rh.updater()
    u.run_start()
    for image in (rh.h.v1, rh.h.v2):
        rh.h.spool(image.image_id)
        assert u.run_poll() == "applied"
    rh.h.behaviour[rh.h.v2.image_id] = "silent"
    rh.h.source.speed = 12.5
    _exit(rh.h)
    return rh.h, u


MISSING, WAITS, RUNS = "missing", "missing-until-parked", "running"


def _said(host: Host) -> Any:
    """What app-state.json says of the app, for the driver; None without the file."""
    p = host.status_dir / "app-state.json"
    if not p.exists():
        return None
    got = json.loads(p.read_bytes())
    assert sorted(got) == ["name", "state"] and got["name"] == base.APP and len(p.read_bytes()) <= 128
    return got["state"]


def _starts_of(host: Host, image: Any) -> int:
    return len([c for c in host.docker.calls if c[0][0] == "run" and "sdv.ota.image=" + image.image_id in c[0]])


def _gave_way(host: Host) -> None:
    """v1 runs, the status says that v2 no longer does, and nothing says that a version waits."""
    assert _running(host) == host.v1.image_id
    assert host.status() == {"image_id": host.v1.image_id, "scenario": None, "result": "rolled-back"}
    assert _said(host) == RUNS and "waiting" not in rel._journal(host)


@pytest.mark.parametrize("speed", [12.5, 0.1, 0, None, RuntimeError("down")], ids=["driving", "crawling", "parked", "no-speed", "unreadable"])
def test_the_version_before_takes_over_from_one_that_exited_at_any_speed(exited, speed):
    host, u = exited
    host.source.speed = speed
    before = _runs(host)
    _polls(host, u, 20)
    _gave_way(host)
    assert _runs(host) == before + 2                           # the same image once more, then the one before


def test_the_same_image_still_starts_again_on_a_driving_vehicle(exited):
    host, u = exited
    host.behaviour.pop(host.v2.image_id)
    _polls(host, u, 20)
    assert _running(host) == host.v2.image_id and host.status()["result"] == "applied" and _said(host) == RUNS


def test_without_an_ota_section_a_bench_goes_back_at_any_speed(host, ota):
    """The drill's bench: no vehicle, so nothing waits for one to park."""
    host.source = rel.SpeedSource(host)
    host.source.speed = 12.5
    u = _started(host)
    host.spool(host.v2.image_id)
    assert u.run_poll() == "applied"
    host.behaviour[host.v2.image_id] = "silent"
    _exit(host)
    _polls(host, u, 20)
    _gave_way(host)


# what a new version that waits for a parked vehicle leaves, and what ends the wait

def _took_over(host: Host) -> None:
    """v2 runs, and nothing says that a version waits."""
    assert _running(host) == host.v2.image_id
    assert host.status() == {"image_id": host.v2.image_id, "scenario": None, "result": "applied"}
    assert _said(host) == RUNS and "waiting" not in rel._journal(host)


@pytest.fixture
def waiting(rh) -> Tuple[Any, Any]:
    """The power was cut before v2's first start, v1 does not start any more, so v2 waits, and the vehicle drives."""
    host = rh.h
    host.source.speed = 0
    _switching_of(rh, rh.updater(), lambda: rel._cut(host), after=False)
    host.behaviour[host.v1.image_id] = "silent"
    host.source.speed = 12.5
    u = rh.updater()
    assert u.run_start() == "not-parked" and _running(host) is None and _said(host) == WAITS
    _polls(host, u, 20)
    return host, u


def test_a_version_that_waits_is_named_in_the_journal_and_the_driver_is_told_until_it_runs(waiting):
    host, u = waiting
    assert rel._journal(host)["waiting"] == host.v2.image_id and rel._journal(host)["state"] == "switching"
    assert host.status() == {"image_id": None, "scenario": None, "result": "applied"}     # its three keys only
    _polls(host, u, 600)
    assert _running(host) is None and _said(host) == WAITS and _starts_of(host, host.v2) == 0
    host.source.speed = 0
    _polls(host, u, 20)
    _took_over(host)


class _Killed(BaseException):
    """ota-lite ended by SIGKILL, or the board's power, at this point."""


@pytest.mark.parametrize("board", [False, True], ids=["ota-lite", "board"])
@pytest.mark.parametrize("starts_late", [False, True], ids=["broker-up", "broker-late"])
def test_ota_lite_or_the_board_restarts_while_the_vehicle_drives_and_the_driver_is_told_the_whole_time(waiting, rh, board, starts_late):
    """A new version waits, ota-lite or the board starts again meanwhile, then the car stops: it starts once, and from the first look on
    nothing says that the app runs while it does not."""
    host, u = waiting
    told: List[Any] = []

    def look() -> None:
        told.append((_said(host), _running(host) is not None))
    for _ in range(2):
        _polls(host, u, 20)
        look()
        if board:
            for p in list(host.status_dir.iterdir()):          # a reboot empties /run
                p.unlink()
            rel._cut(host)
        if starts_late:
            host.behaviour[host.v1.image_id] = "exits"         # ends by itself, so nothing runs unjudged either
        broker = Broker(host, down=15 if starts_late else 0)
        u = rh.updater(source_factory=lambda broker=broker: broker)
        u.run_start()
        look()
        for _ in range(5):
            u.run_poll()
            look()
        _polls(host, u, 200)
        look()
    assert not any(runs or said == RUNS for said, runs in told)
    if not starts_late:
        assert set(told) == {(WAITS, False)} and _starts_of(host, host.v2) == 0
        host.source.speed = 0
        _polls(host, u, 20)
        _took_over(host)
        assert _starts_of(host, host.v2) == 1


def _way_back(host: Host, rh: Any, u: Any, at: int) -> bool:
    """The car stops, and ota-lite is killed at its `at`th sleep or write of the start that waited; the car then drives off. Whether
    it came that far."""
    source: Any = host.source
    n = [0]
    real_sleep, real_put = u.sleep, u._put

    def count() -> None:
        n[0] += 1
        if n[0] == at:
            raise _Killed()

    def sleep(s: float) -> None:
        count()
        real_sleep(s)

    def put(name: str, data: Any) -> bool:
        count()
        return bool(real_put(name, data))
    u.sleep, u._put = sleep, put
    source.speed = 0
    try:
        _polls(host, u, 20)
    except _Killed:
        return True
    finally:
        source.speed = 12.5
    return False


@pytest.mark.parametrize("at", range(1, 40))
def test_a_late_start_that_is_cut_at_any_point_is_not_made_twice(waiting, rh, at):
    """Killed at any step of the start that waited, and the car drives off at once: the version that already runs is judged as it
    runs, never stopped for a second start; one that was not started waits for the next stop."""
    host, u = waiting
    if not _way_back(host, rh, u, at):
        _took_over(host)
        return
    ran = _running(host)
    assert ran in (None, host.v2.image_id)
    assert (_said(host) == RUNS) <= (ran is not None)
    u = rh.updater()
    u.run_start()
    _polls(host, u, 100)
    if ran is None:
        assert _running(host) is None and _said(host) == WAITS and _starts_of(host, host.v2) == 0
        host.source.speed = 0
        _polls(host, u, 20)
    _took_over(host)
    assert _starts_of(host, host.v2) == 1


def test_a_new_version_that_already_runs_and_fails_its_check_is_stopped_and_waits(waiting, rh):
    host, u = waiting
    cut = next(at for at in range(1, 40) if _way_back(host, rh, u, at) and _running(host) is not None)
    assert cut
    host.behaviour[host.v2.image_id] = "silent"
    u = rh.updater()
    u.run_start()
    assert _running(host) is None and _said(host) == WAITS


def test_the_car_that_drives_off_between_the_look_and_the_start_spends_no_start(waiting):
    host, u = waiting
    before = _starts_of(host, host.v2)
    look = u._may_change                                       # at the watch, in the reconcile, and right before the start
    said: List[bool] = []

    def seen(**kw: Any) -> bool:
        said.append(bool(look(**kw)))
        host.source.speed = 12.5
        return said[-1]
    u._may_change = seen
    for _ in range(4):                                         # stop and go: a stop too short to start in costs nothing
        host.source.speed = 0
        _polls(host, u, 10)
    assert said.count(True) == 4 and _starts_of(host, host.v2) == before and _running(host) is None and _said(host) == WAITS
    u._may_change = look
    host.source.speed = 0
    _polls(host, u, 20)
    _took_over(host)


@pytest.mark.parametrize("ends", ["measurement", "expired"])
def test_a_parked_reconcile_that_judges_nothing_does_not_end_the_wait(waiting, rh, monkeypatch, ends):
    host, u = waiting
    host.source.speed = 0
    if ends == "expired":
        u.valid_until = host.clock.time() - 1
    else:                                              # marked between the look at the app and the reconcile
        real = u.reconcile

        def marked() -> str:
            rh.measurement.write_bytes(b"")
            return str(real())
        monkeypatch.setattr(u, "reconcile", marked)
    _polls(host, u, 10)
    assert _outcomes(host)[-1]["outcome"] == ends and _running(host) is None and _said(host) == WAITS
    if ends == "expired":
        u.valid_until = None
    else:
        monkeypatch.undo()
        rh.measurement.unlink()
    _polls(host, u, 20)
    _took_over(host)


def test_a_run_started_during_a_marked_measurement_still_knows_what_waits(waiting, rh):
    host, _u = waiting
    for p in list(host.status_dir.iterdir()):
        p.unlink()
    rh.measurement.write_bytes(b"")
    u = rh.updater()
    assert u.run_start() == "measurement" and _said(host) == WAITS
    rh.measurement.unlink()
    _polls(host, u, 100)
    assert _running(host) is None
    host.source.speed = 0
    _polls(host, u, 20)
    _took_over(host)


def test_an_app_that_fails_after_a_restart_of_run_gives_way_too(exited, rh):
    """It exited with no `run` there to see it: the first reconcile of the next one finds it."""
    host, _u = exited
    assert rh.updater().run_start() == "started"
    _gave_way(host)


def test_a_version_before_that_starts_after_a_restart_ends_the_wait(waiting, rh):
    host, _u = waiting
    host.behaviour.pop(host.v1.image_id)
    assert rh.updater().run_start() == "started"
    _gave_way(host)
    assert _starts_of(host, host.v2) == 0


def test_when_the_new_version_fails_too_the_driver_is_promised_nothing(waiting):
    host, u = waiting
    host.behaviour[host.v2.image_id] = "silent"
    host.source.speed = 0
    _polls(host, u, 20)
    assert _outcomes(host)[-1]["outcome"] == "failed" and _running(host) is None and _said(host) == MISSING


def test_a_switch_that_cannot_read_the_old_container_leaves_the_version_waiting(waiting):
    host, u = waiting
    host.source.speed = 0
    host.spool(host.v3.image_id)
    stop_old = u._stop_old

    def unread() -> bool:
        raise u.docker_error
    u.docker_error = sys.modules[type(u).__module__].ota_docker.DockerError("no answer")
    u._stop_old = unread
    assert u.run_poll() == "refused"
    u._stop_old = stop_old
    assert rel._journal(host)["waiting"] == host.v2.image_id and _said(host) == WAITS
    _polls(host, u, 20)
    _took_over(host)


def test_a_switch_that_is_applied_ends_the_wait_and_its_app_is_looked_after_again(waiting):
    host, u = waiting
    host.source.speed = 0
    host.spool(host.v3.image_id)
    assert u.run_poll() == "applied" and _said(host) == RUNS and "waiting" not in rel._journal(host)
    host.source.speed = 12.5
    _exit(host)
    _polls(host, u, 20)
    assert _running(host) == host.v3.image_id          # the same image: driving or not


# a switch in a vehicle that drives off before it ends

def _drives_off_in_the_check(host: Host, monkeypatch: Any, u: Any) -> None:
    source: Any = host.source
    real = u._start_and_check

    def start(entry: Any, ref: str) -> bool:
        ok = bool(real(entry, ref))
        source.speed = 12.5
        return ok
    monkeypatch.setattr(u, "_start_and_check", start)


def test_a_switchs_rollback_is_made_at_once_when_the_car_drove_off_meanwhile(rh, monkeypatch):
    host = rh.h
    u = rh.updater()
    u.run_start()
    host.spool(host.v1.image_id)
    assert u.run_poll() == "applied"
    host.behaviour[host.v2.image_id] = "silent"
    _drives_off_in_the_check(host, monkeypatch, u)
    host.spool(host.v2.image_id)
    before = _starts_of(host, host.v1)
    assert u.run_poll() == "rolled-back"
    _gave_way(host)
    _polls(host, u, 300)
    _gave_way(host)
    assert _starts_of(host, host.v1) == before + 1


@pytest.mark.parametrize("bad", [False, True], ids=["old-one-good", "old-one-bad"])
def test_a_switch_the_power_cut_brings_the_version_before_back_while_the_car_drives(rh, bad):
    """Neither runs after the cut. The version that ran until the switch may start at any time; the new one never got to start."""
    host = rh.h
    host.source.speed = 0
    u = rh.updater()
    _switching_of(rh, u, lambda: rel._cut(host), after=False)
    if bad:                                                    # the version before does not start: then the new one waits
        host.behaviour[host.v1.image_id] = "silent"
    host.source.speed = 12.5
    u = rh.updater()
    before = _starts_of(host, host.v2)
    assert u.run_start() == ("not-parked" if bad else "started")
    _polls(host, u, 300)
    assert _starts_of(host, host.v2) == before
    if bad:
        assert _running(host) is None and rel._journal(host)["state"] == "switching"
        assert rel._journal(host)["waiting"] == host.v2.image_id
        host.source.speed = 0
        _polls(host, u, 20)
    want = host.v2 if bad else host.v1
    assert _running(host) == want.image_id and _said(host) == RUNS
    assert host.status() == {"image_id": want.image_id, "scenario": None, "result": "applied" if bad else "rolled-back"}
    assert rel._journal(host)["state"] == "settled"


def _switching_of(rh: Any, u: Any, cut: Any, after: bool) -> None:
    """v1 applied, then ota-lite killed at v2's `docker run`: before it, or right `after` it; then `cut`."""
    host = rh.h
    u.run_start()
    host.spool(host.v1.image_id)
    assert u.run_poll() == "applied"
    real = host.docker.run

    def run(argv: Sequence[str]) -> Any:
        if after:
            real(argv)
        raise _Killed()
    host.docker.run = run
    host.spool(host.v2.image_id)
    try:
        with pytest.raises(_Killed):
            u.run_poll()
    finally:
        del host.docker.run
    assert _said(host) == MISSING                              # said before the stop, so a killed ota-lite leaves no `running`
    cut()


@pytest.mark.parametrize("bad", [False, True], ids=["good", "bad"])
def test_a_new_version_that_runs_unjudged_in_a_driving_vehicle_is_judged_as_it_runs(rh, bad):
    host = rh.h
    host.source.speed = 0
    _switching_of(rh, rh.updater(), lambda: None, after=True)
    assert _running(host) == host.v2.image_id
    if bad:
        host.behaviour[host.v2.image_id] = "silent"
    host.source.speed = 12.5
    before = _runs(host)
    u = rh.updater()
    assert u.run_start() == "started"
    assert _runs(host) == before + bad
    if bad:                                                    # the version that ran until the switch comes back
        assert _running(host) == host.v1.image_id and host.status()["result"] == "rolled-back" and _said(host) == RUNS
    else:
        assert _running(host) == host.v2.image_id and host.status()["result"] == "applied" and _said(host) == RUNS


def test_a_started_again_updater_whose_check_has_no_speed_leaves_an_app_running(rh, monkeypatch):
    """The replay ends as its check of the new version begins: that one has not passed, so the version before runs on, unjudged."""
    host = rh.h
    host.source.speed = 0
    _switching_of(rh, rh.updater(), lambda: None, after=True)
    host.source.speed = 12.5
    u = rh.updater()
    check = u._check_started

    def ended(entry: Dict[str, Any]) -> bool:
        host.source.speed = None
        for img in (host.v1, host.v2):
            host.behaviour[img.image_id] = "degraded"
        return bool(check(entry))
    monkeypatch.setattr(u, "_check_started", ended)
    assert u.run_start() == "started"
    assert _running(host) == host.v1.image_id and host.status()["result"] == "rolled-back" and _said(host) == RUNS


def test_a_switch_cut_before_its_stop_leaves_the_old_version_running_in_a_driving_vehicle(rh, monkeypatch):
    host = rh.h
    host.source.speed = 0
    u = rh.updater()
    u.run_start()
    host.spool(host.v1.image_id)
    assert u.run_poll() == "applied"

    def killed() -> bool:
        raise _Killed()
    monkeypatch.setattr(u, "_stop_old", killed)
    host.spool(host.v2.image_id)
    with pytest.raises(_Killed):
        u.run_poll()
    assert rel._journal(host)["state"] == "switching" and _running(host) == host.v1.image_id
    host.source.speed = 12.5
    before = len(host.docker.calls)
    u = rh.updater()
    assert u.run_start() == "running"
    _polls(host, u, 100)
    assert _touching(host, before) == [] and _running(host) == host.v1.image_id and _said(host) == RUNS
    assert host.status() == {"image_id": host.v1.image_id, "scenario": None, "result": "refused"}
    assert rel._journal(host)["state"] == "settled"


# a guest that serves no speed: the vehicle's word that it cannot be driven

@pytest.fixture
def guest(waiting, tmp_path) -> Tuple[Any, Any, Any]:
    host, u = waiting
    word = tmp_path / "vehicle.json"
    u.manifest["serves_no_speed"] = True
    u.ota["vehicle"] = {"file": str(word), "drive_inhibited": True}

    def say(inhibited: Any, age: float = 0.0, source: str = "vehicle") -> None:
        # written while the harness's clock stands: the times are a second behind the look that is to read them
        word.write_text(json.dumps({"source": source, "time": host.clock.time() + 10 - age, "mono": host.clock.mono() + 10 - age,
                                    "boot": sys.modules["ota_update"].boot_id(), "drive_inhibited": inhibited}), encoding="utf-8")
    return host, u, say


@pytest.mark.parametrize("inhibited, age, source", [(False, 0, "vehicle"), (None, 0, "vehicle"), (True, 60, "vehicle"), (True, 0, "stand-in")],
                         ids=["can-drive", "not-known", "old", "a-stand-ins"])
def test_without_a_speed_a_new_version_waits_for_the_vehicles_word(guest, inhibited, age, source):
    host, u, say = guest
    host.source.speed = 0                                      # not asked: this host serves none
    _polls(host, u, 100)
    say(inhibited, age, source)
    _polls(host, u, 10)
    assert _running(host) is None and _said(host) == WAITS
    say(True)
    _polls(host, u, 10)
    _took_over(host)


# app-state.json

def test_the_state_is_said_again_at_each_look_so_that_its_time_is_the_looks(host):
    u = _started(host)
    p = host.status_dir / "app-state.json"
    assert _said(host) == RUNS
    n = 0
    for _ in range(100):
        p.unlink(missing_ok=True)
        host.clock.t += 1
        u.run_poll()
        n += p.exists()
    assert n == 10                                             # every APP_CHECK_S, under the 60 s its reader takes it for


def test_an_app_that_is_down_for_good_is_missing_and_nothing_is_promised(host):
    u = _started(host)
    for _ in range(4):
        _exit(host)
        _polls(host, u, 20)
    assert _running(host) is None and _said(host) == MISSING


def test_another_app_that_waits_does_not_promise_the_one_that_is_missing(waiting):
    host, u = waiting
    j = json.loads((host.state / "journal.json").read_text(encoding="utf-8"))
    j["current"]["name"] = "overspeed-warning"
    (host.state / "journal.json").write_text(json.dumps(j), encoding="utf-8")
    u._say_app()
    assert _said(host) == MISSING


def test_no_state_is_said_before_an_app_was_ever_switched_to_nor_while_docker_does_not_answer(host):
    u = host.updater()
    u.run_start()
    _polls(host, u, 30)
    assert _said(host) is None
    host.spool(host.v1.image_id)
    assert u.run_poll() == "applied" and _said(host) == RUNS
    (host.status_dir / "app-state.json").unlink()
    gone = sys.modules[type(u).__module__].ota_docker.Result(1, "", "Cannot connect to the Docker daemon")
    host.docker.no_answer = lambda _a: gone
    _polls(host, u, 30)
    assert _said(host) is None


def test_a_state_that_cannot_be_written_is_said_once_in_the_log_and_ends_nothing(host, ota, monkeypatch):
    u = _started(host)

    def full(*_a: Any) -> None:
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(ota.lite, "write_app_state", full)
    n = len([e for e in host.log() if e["event"] == "status-error"])
    _polls(host, u, 100)
    assert len([e for e in host.log() if e["event"] == "status-error"]) == n + 1


def test_a_run_that_stops_leaves_the_drivers_word(waiting, rh, ota):
    """A `run` that is stopped in order takes nothing back: the app is still missing."""
    host, _u = waiting

    def sleep(dt: float) -> None:
        host.clock.sleep(dt)
        os.kill(os.getpid(), signal.SIGTERM)
    args = _args(host, "--measurement-marker", str(rh.measurement), "--armed-marker", str(rh.armed), "--time-state", str(rh.time_state),
                 "--cpuset", "3,5")
    args[args.index("pc")], args[args.index("amd64")] = "orin", "arm64"
    before = [(s, signal.getsignal(s)) for s in (signal.SIGTERM, signal.SIGINT)]
    signal.signal(signal.SIGTERM, lambda *_a: None)
    try:
        assert _main(ota, host, ["run"] + args, host.source, sleep) == 0
    finally:
        for sig, h in before:
            signal.signal(sig, h)
    assert _said(host) == WAITS and rel._journal(host)["waiting"] == host.v2.image_id


@pytest.mark.parametrize("runs", [False, True])
def test_teardown_says_that_the_app_is_missing(waiting, runs, ota, monkeypatch):
    host, u = waiting
    if runs:
        host.source.speed = 0
        _polls(host, u, 20)
        assert _said(host) == RUNS
    monkeypatch.setattr(ota.lite, "STATUS_DIR", str(host.status_dir))     # its default place
    assert ota.lite.main(["teardown"], docker=host.docker) == 0
    assert _said(host) == MISSING


# a manifest without an ota section

@pytest.mark.parametrize("role, arch, vehicle", [("orin", "arm64", True), ("pi4-linux", "arm64", True), ("pc", "amd64", False),
                                                 ("a1-metal", "arm64", False), ("g5g-vm", "arm64", False)])
def test_a_manifest_without_an_ota_section_is_refused_outside_the_bench(host, rh, ota, role, arch, vehicle, capsys):
    plain = {k: v for k, v in rh.h.manifest_dict(role, arch).items() if k != "bench"}
    assert ota.manifest.VEHICLE_ROLES == ("orin", "pi4-linux")
    got = ota.manifest.check(plain, role, arch)
    assert len(got) == vehicle and all(p.startswith("/ota: missing") for p in got)
    assert ota.manifest.check(dict(plain, bench=True), role, arch) == []
    assert ota.manifest.check(dict(plain, bench=False), role, arch) != []                 # only true, never no
    assert ota.manifest.check(dict(plain, bench=True, ota=rh.section()), role, arch) == []
    asks = {"file": "/run/sdv-local/vehicle.json", "drive_inhibited": True}
    assert ota.manifest.check(dict(plain, ota=dict(rh.section(), parked="held", vehicle=asks)), role, arch) == []
    for vehicle_section in (None, {"file": asks["file"], "energy_min_pct": 5}):    # nothing would keep the car from driving
        none = dict(rh.section(), parked="held", **({"vehicle": vehicle_section} if vehicle_section else {}))
        got = ota.manifest.check(dict(plain, ota=none), role, arch)
        assert len(got) == vehicle and all(p.startswith("/ota/vehicle/drive_inhibited: missing. Nothing would keep the car") for p in got)
        assert ota.manifest.check(dict(plain, bench=True, ota=none), role, arch) == []
    for half in ({"file": asks["file"]}, {"drive_inhibited": True}, dict(asks, drive_inhibited=False), dict(asks, drive_inhibited=None)):
        for top in ({}, {"bench": True}):                      # half a setting is refused everywhere
            assert ota.manifest.check(dict(plain, ota=dict(rh.section(), parked="held", vehicle=half), **top), role, arch) != []
    stand_in = dict(asks, bench=True)                          # a stand-in's bench: test statements only
    section = {k: v for k, v in rh.section().items() if k != "release_key"}
    assert ota.manifest.check(dict(plain, ota=dict(section, vehicle=stand_in)), role, arch) == []
    assert ota.manifest.check(dict(plain, ota=dict(rh.section(), vehicle=stand_in)), role, arch) != []
    for rule in (None, "speed", "standstill", "secured"):      # a vehicle's manifest that asks for less than parked: held
        less = {**rh.section(), "vehicle": asks, **({} if rule is None else {"parked": rule})}
        got = ota.manifest.check(dict(plain, ota=less), role, arch)
        assert len(got) == vehicle and all(p.startswith('/ota/parked: not "held"') for p in got)
    if vehicle:                                                # and no command of ota-lite takes it: nothing is started
        for m, why in ((plain, "/ota: missing"), (dict(plain, ota=dict(rh.section(), parked="held")), "keep the car from driving during an update")):
            host.write_manifest(m)
            for cmd in ("run", "reconcile"):
                args = _args(host, "--cpuset", "3,5")
                args[args.index("pc")], args[args.index("amd64")] = role, arch
                n = len(host.docker.calls)
                assert _main(ota, host, [cmd] + args, host.source) == 2 and len(host.docker.calls) == n
                assert why in capsys.readouterr().err


def _refused_after(ota, rh, *, reboot: bool = True, cmd: str = "run") -> int:
    """An app applied on a bench, then `cmd` with a vehicle's manifest that has no ota section."""
    u = rh.updater()
    u.run_start()
    rh.h.spool(rh.h.v1.image_id)
    assert u.run_poll() == "applied" and _said(rh.h) == RUNS
    if reboot:
        shutil.rmtree(rh.h.status_dir)                         # the reboot empties /run
        rel._cut(rh.h)
    rh.h.write_manifest({k: v for k, v in rh.h.manifest_dict("orin", "arm64").items() if k != "bench"})
    args = _args(rh.h, "--cpuset", "3,5")
    args[args.index("pc")], args[args.index("amd64")] = "orin", "arm64"
    return _main(ota, rh.h, [cmd] + args, rh.h.source)


@pytest.mark.parametrize("cmd", ["run", "reconcile"])
def test_a_refused_manifest_leaves_the_word_that_the_app_is_missing(host, rh, ota, cmd, capsys):
    """The board starts again, the updater refuses the manifest and ends for good: the driver is told."""
    runs = _runs(rh.h)
    assert _refused_after(ota, rh, cmd=cmd) == 2 and "/ota: missing" in capsys.readouterr().err
    assert _said(rh.h) == MISSING and _running(rh.h) is None and _runs(rh.h) == runs + 1


def test_a_refused_manifest_says_nothing_of_an_app_that_runs(host, rh, ota):
    assert _refused_after(ota, rh, reboot=False) == 2 and _running(rh.h) is not None and _said(rh.h) == RUNS


@pytest.mark.parametrize("journal", [None, b"{", b"[]", b'{"state": "applied", "current": null, "rollback": null}'])
def test_a_refused_manifest_is_still_refused_with_a_journal_of_no_use(host, rh, ota, journal, capsys):
    host.state.mkdir(parents=True, exist_ok=True)
    if journal is not None:
        (host.state / ota.lite.JOURNAL_FILE).write_bytes(journal)
    host.write_manifest({k: v for k, v in host.manifest_dict("orin", "arm64").items() if k != "bench"})
    args = _args(host, "--cpuset", "3,5")
    args[args.index("pc")], args[args.index("amd64")] = "orin", "arm64"
    assert _main(ota, host, ["run"] + args, host.source) == 2 and _said(host) is None
    err = capsys.readouterr().err
    assert "/ota: missing" in err and ("app-state.json is not written" in err) is (journal is not None)


def test_an_app_that_ends_while_an_update_is_loaded_is_told_before_the_load_ends(host, ota, monkeypatch):
    """A pull or a load can take minutes: the look at the app goes on beside it."""
    monkeypatch.setattr(ota.lite, "APP_CHECK_S", 0.01)
    u = _started(host)
    real, told = host.docker.call, []

    def call(args: Any, *a: Any, **k: Any) -> Any:
        if list(args)[:1] == ["load"]:
            _exit(host)
            end = time.monotonic() + 20
            while _said(host) != MISSING and time.monotonic() < end:
                time.sleep(0.01)
            told.append(_said(host))
        return real(args, *a, **k)
    monkeypatch.setattr(host.docker, "call", call)
    host.spool(host.v2.image_id)
    assert u.run_poll() == "applied" and told == [MISSING] and _said(host) == RUNS


@pytest.mark.parametrize("role,arch", [("pc", "amd64"), ("orin", "arm64"), ("c7g-vm", "arm64")])
def test_serves_no_speed_is_refused_on_a_host_that_can_serve_one(host, ota, role, arch):
    m = host.manifest_dict(role, arch)
    assert ota.manifest.check(m, role, arch) == []
    assert any("serves_no_speed" in p for p in ota.manifest.check(dict(m, serves_no_speed=True), role, arch))


def test_the_manifest_takes_serves_no_speed_only_as_true_and_only_without_an_ota_section(host, rh, ota):
    role, arch = "pi4-linux", "arm64"
    m = dict(json.loads(rh.h.manifest_path.read_text(encoding="utf-8")), host_role=role, arch=arch)
    assert "ota" in m and ota.manifest.check(m, role, arch) == []
    assert any("serves_no_speed" in p for p in ota.manifest.check(dict(m, serves_no_speed=True), role, arch))
    plain = dict({k: v for k, v in m.items() if k not in ("ota", "pi5")}, bench=True)
    assert ota.manifest.check(dict(plain, serves_no_speed=True), role, arch) == []
    assert ota.manifest.check(dict(plain, serves_no_speed=False), role, arch) != []


def test_an_app_that_exits_while_the_databroker_is_down_starts_again_and_the_spool_is_read(host):
    _started(host)
    broker = Broker(host, down=None)
    u = host.updater(source_factory=lambda: broker)
    n = _starts_of(host, host.v1)
    _exit(host)
    _polls(host, u, 100)
    assert _running(host) == host.v1.image_id and host.status()["image_id"] == host.v1.image_id and _starts_of(host, host.v1) == n + 1
    host.spool(host.bridge.image_id)
    assert u.run_poll() == "refused"
    assert len([e for e in host.log() if e["event"] == "app-exited"]) == 1


def test_a_torn_down_app_is_not_started_again(host):
    u = _started(host)
    _exit(host)
    del host.docker.containers["sdv-ota-app"]
    n = _runs(host)
    _polls(host, u, 100)
    assert _runs(host) == n


def test_an_app_that_exits_during_a_marked_measurement_is_left_until_the_marker_is_gone(rh):
    u = rh.updater()
    rh.h.spool(rh.h.v1.image_id)
    assert u.run_poll() == "applied"
    rh.measurement.write_bytes(b"")
    _exit(rh.h)
    n = len(rh.h.docker.calls)
    _polls(rh.h, u, 100)
    assert len(rh.h.docker.calls) == n
    rh.measurement.unlink()
    _polls(rh.h, u, 20)
    assert _running(rh.h) == rh.h.v1.image_id


# --- R8: a plain reboot ------------------------------------------------------------------------------------------------

def test_r8_a_plain_reboot_with_the_databroker_up_starts_and_writes_no_status_where_none_exists(host):
    host.spool(host.v1.image_id)
    assert host.updater().poll_once() == "applied"
    (host.status_dir / "status.json").unlink()
    rel._cut(host)
    assert host.updater(wait_databroker=900).reconcile() == "started"
    assert host.docker.containers["sdv-ota-app"].image_id == host.v1.image_id
    assert host.status_bytes() is None


# --- R9: one reconcile at a time ---------------------------------------------------------------------------------

def _hold(host: Host) -> int:
    import fcntl
    fd = os.open(str(host.state / "reconcile.lock"), os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    return fd


class _Blocked(BaseException):
    """Raised by _within's alarm. A BaseException, so no `except Exception` on the way swallows it."""


def _within(seconds: int, call: Any) -> Any:
    """call() under a SIGALRM of SECONDS: a lock that blocks instead of reporting busy fails its test by name, not by
    hanging the run until a job's timeout."""
    import signal

    def ring(signum: int, frame: Any) -> None:
        raise _Blocked("still blocked after %d s: the reconcile lock waited instead of reporting busy" % seconds)
    old = signal.signal(signal.SIGALRM, ring)
    signal.alarm(seconds)
    try:
        return call()
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, old)


@posix
def test_r9_the_lock_held_by_another_reconcile_is_busy_and_touches_nothing(host, ota, capsys):
    assert host.updater().reconcile() == "no-journal"
    lock = host.state / "reconcile.lock"
    assert lock.is_file() and (lock.stat().st_mode & 0o777) == 0o600       # made by reconcile, on disk, kept
    rel._switching(host)
    before, files = len(host.docker.calls), _files(host)
    broker = Broker(host, down=0)
    held = _hold(host)
    try:
        assert _within(10, lambda: _main(ota, host, ["reconcile"] + _args(host, "--wait-databroker", "900"), broker)) == 1
    finally:
        os.close(held)
    assert "busy" in capsys.readouterr().out
    assert _touching(host, before) == [] and _files(host) == files and broker.reads == 0
    assert lock.exists()
    assert host.updater().reconcile() == "started"                          # free again: the lock is never left held


@posix
def test_r9_the_lock_is_held_to_the_reconciles_end_through_the_wait_and_the_start(host):
    """Another reconcile trying the lock on its own descriptor, during the wait (the databroker's read) and during the
    start (Docker's run), finds it held; once reconcile has returned it is free."""
    import fcntl
    rel._switching(host)
    tries: List[str] = []

    def try_lock(when: str) -> None:
        fd = os.open(str(host.state / "reconcile.lock"), os.O_RDWR)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            tries.append(when + ":held")
        else:
            tries.append(when + ":free")
        finally:
            os.close(fd)

    class Trying(Broker):
        def read(self, paths: Sequence[str]) -> Dict[str, Any]:
            try_lock("read")
            return super().read(paths)
    broker = Trying(host, down=2)
    real_run = host.docker.run

    def run(argv: Sequence[str]) -> Any:
        try_lock("run")
        return real_run(argv)
    host.docker.run = run
    assert host.updater(source_factory=lambda: broker, wait_databroker=900).reconcile() == "started"
    assert "read:held" in tries and "run:held" in tries
    assert [t for t in tries if not t.endswith(":held")] == []
    try_lock("after")
    assert tries[-1] == "after:free"


@posix
def test_r9_a_second_reconcile_during_the_first_is_busy(host):
    """The boot unit's reconcile and run's, on one state directory: the second, tried while the first waits for the
    databroker, is busy and touches no Docker; the first still ends started. The second runs under an alarm, so a lock
    that blocks instead of reporting busy fails here by name."""
    rel._switching(host)
    seen: List[Tuple[str, List[str]]] = []

    class Second(Broker):
        def read(self, paths: Sequence[str]) -> Dict[str, Any]:
            if not seen:
                before = len(host.docker.calls)
                other = Broker(host, down=0)
                try:
                    second = _within(10, host.updater(source_factory=lambda: other, wait_databroker=900).reconcile)
                except _Blocked:
                    second = "blocked"
                seen.append((second, _touching(host, before)))
            return super().read(paths)
    broker = Second(host, down=1)
    assert host.updater(source_factory=lambda: broker, wait_databroker=900).reconcile() == "started"
    assert seen == [("busy", [])]
    assert [e["outcome"] for e in _outcomes(host)] == ["busy", "started"]
    assert host.docker.containers["sdv-ota-app"].image_id == host.v2.image_id


@posix
def test_a_lock_that_cannot_be_opened_is_busy_and_never_followed_through_a_link(host):
    rel._switching(host)
    target = host.base / "elsewhere"
    (host.state / "reconcile.lock").unlink()                                # the switch's own
    (host.state / "reconcile.lock").symlink_to(target)
    before, files = len(host.docker.calls), _files(host)
    assert host.updater().reconcile() == "busy"                             # O_NOFOLLOW: no raise, nothing touched
    assert _touching(host, before) == [] and _files(host) == files and not target.exists()


# --- R10: unit start while the boot unit runs --------------------------------------------------------------------

@pytest.mark.parametrize("state", ["activating", "active"])
def test_r10_unit_start_is_refused_while_the_boot_unit_runs(host, ota, tmp_path, monkeypatch, capsys, state):
    unit = tmp_path / "ota-reconcile.service"
    unit.write_text("[Service]\n", encoding="utf-8")
    monkeypatch.setattr(ota.lite, "RECONCILE_UNIT_FILE", str(unit))
    r = base.Runner(["inactive", state])
    assert ota.lite.main(base._unit_args(host, "pc"), runner=r) == 2
    assert "ota-reconcile.service" in capsys.readouterr().err
    assert ["systemctl", "is-active", "ota-reconcile.service"] in r.cmds
    assert [c for c in r.cmds if c[:1] == ["sudo"]] == []                    # nothing made, nothing started


def test_r10_unit_start_goes_on_once_the_boot_unit_is_inactive(host, ota, tmp_path, monkeypatch):
    unit = tmp_path / "ota-reconcile.service"
    unit.write_text("[Service]\n", encoding="utf-8")
    monkeypatch.setattr(ota.lite, "RECONCILE_UNIT_FILE", str(unit))
    r = base.Runner(["inactive", "inactive", "active"])
    assert ota.lite.main(base._unit_args(host, "pc"), runner=r) == 0
    assert [c for c in r.cmds if c[:2] == ["sudo", "-n"] and "systemd-run" in c] != []


def test_r10_with_no_boot_unit_installed_unit_start_reads_only_its_own_unit(host, ota, tmp_path, monkeypatch):
    monkeypatch.setattr(ota.lite, "RECONCILE_UNIT_FILE", str(tmp_path / "absent.service"))
    r = base.Runner(["inactive", "active"])
    assert ota.lite.main(base._unit_args(host, "pc"), runner=r) == 0
    assert [c for c in r.cmds if c[:2] == ["systemctl", "is-active"]] == [["systemctl", "is-active", "ota-lite"]] * 2


# --- R11: --valid-until -------------------------------------------------------------------------------------------

def test_r11_a_bound_in_the_past_is_expired_with_no_probe_and_nothing_touched(host, ota, capsys):
    rel._switching(host)
    before, files = len(host.docker.calls), _files(host)
    broker = Broker(host, down=0)
    past = _iso(host.clock.time() - 60)
    assert _main(ota, host, ["reconcile"] + _args(host, "--wait-databroker", "900", "--valid-until", past), broker) == 1
    assert "expired" in capsys.readouterr().out
    assert broker.reads == 0 and _touching(host, before) == [] and _files(host) == files
    assert [e["outcome"] for e in _outcomes(host)] == ["expired"]


def test_r11_a_bound_passed_during_the_wait_is_expired_before_any_rm(host):
    rel._switching(host)
    broker = Broker(host, down=30)                                          # answers after 150 s
    before, files = len(host.docker.calls), _files(host)
    u = host.updater(source_factory=lambda: broker, wait_databroker=900, valid_until=host.clock.time() + 100)
    assert u.reconcile() == "expired"
    assert broker.reads == 32 and _touching(host, before) == [] and _files(host) == files


def test_r11_the_bound_is_inclusive_at_the_second_and_expired_one_second_later(host):
    rel._switching(host)
    now = host.clock.time()
    assert host.updater(wait_databroker=900, valid_until=now).reconcile() == "started"
    rel._switching(host)
    assert host.updater(wait_databroker=900, valid_until=host.clock.time() - 1).reconcile() == "expired"


def test_a_bound_still_ahead_lets_reconcile_finish(host):
    rel._switching(host)
    assert host.updater(wait_databroker=900, valid_until=host.clock.time() + 3600).reconcile() == "started"


@pytest.mark.parametrize("bad", ["2099-01-01", "2099-01-01T00:00:00", "2099-01-01T00:00:00+00:00", "2099-1-1T0:0:0Z", "tomorrow"])
def test_a_valid_until_not_of_the_utc_form_is_refused(host, ota, bad):
    assert _main(ota, host, ["reconcile", "--check"] + _args(host, "--valid-until", bad), host.source) == 2


@pytest.mark.parametrize("bad", ["-1", "x", "nan", "inf"])
def test_a_wait_that_is_not_a_bound_is_refused(host, ota, bad):
    assert _main(ota, host, ["reconcile", "--check"] + _args(host, "--wait-databroker", bad), host.source) == 2


@pytest.mark.parametrize("cmd", [["run", "--once"], ["unit", "start"]])
@pytest.mark.parametrize("opt", [["--wait-databroker", "900"], ["--valid-until", "2099-01-01T00:00:00Z"]])
def test_run_and_unit_start_take_neither_the_wait_nor_the_bound(host, ota, cmd, opt):
    with pytest.raises(SystemExit) as e:
        ota.lite.main(cmd + _args(host) + opt)
    assert e.value.code == 2


@pytest.mark.parametrize("phrase", [
    "When the journal's current no longer passes and the version before runs, the status says rolled-back.",
    "or the lock cannot be opened",
], ids=["pending-result", "lock-not-opened"])
def test_the_readme_states_what_the_pending_status_and_busy_leave(phrase):
    text = " ".join((OTA_DIR / "README.md").read_text(encoding="utf-8").split()).replace("`", "")
    assert phrase in text


def test_the_new_outcomes_are_none_of_reconciles_ok_ones(ota):
    for word in ("deferred", "busy", "expired"):
        assert word not in ota.lite.RECONCILE_OK
    assert set(ota.lite.RECONCILE_RETRY) == {"deferred", "busy"}


# --- the databroker's tokens (--vss-auth) --------------------------------------------------------------------------

ENDED = 1_750_000_000           # in 2025: before this host's clock and the fake one


def _tokens(host: Host, end: float) -> str:
    auth = Path(base.vss_auth_deployment(host, end))
    (auth / "bin").mkdir(exist_ok=True)
    (auth / "bin" / "token_run.py").write_text("#", encoding="ascii")
    return str(auth)


def test_tokens_that_ended_while_the_host_was_off_and_are_renewed_during_the_wait_are_good(host, ota):
    """At a boot sdv/vehicle renews the tokens before it starts the databroker, and this unit may have begun before that."""
    rel._switching(host)
    auth, broker = _tokens(host, ENDED), Broker(host, down=3)

    def sleep(dt: float) -> None:
        host.clock.sleep(dt)
        if broker.reads == 2:
            _tokens(host, host.clock.time() + 86400)
    assert _main(ota, host, ["reconcile"] + _args(host, "--wait-databroker", "900", "--vss-auth", auth), broker, sleep=sleep) == 0
    assert [e["outcome"] for e in _outcomes(host)] == ["started"]
    assert host.docker.containers["sdv-ota-app"].image_id == host.v2.image_id


def test_tokens_that_nobody_renews_defer_and_touch_nothing(host, ota):
    rel._switching(host)
    before, files = len(host.docker.calls), _files(host)
    assert _main(ota, host, ["reconcile"] + _args(host, "--vss-auth", _tokens(host, ENDED)), host.source) == 1
    assert [e["outcome"] for e in _outcomes(host)] == ["deferred"] and "renew the deployment" in _outcomes(host)[0]["reason"]
    assert _touching(host, before) == [] and _files(host) == files


def test_only_reconcile_leaves_the_tokens_end_for_later(host, ota, capsys):
    """`run` and `unit start` act at once. The installer's check takes what the unit takes, and still refuses what is no token."""
    auth, ran = _tokens(host, ENDED), []
    for cmd in (["run", "--once"], ["unit", "start"]):
        assert ota.lite.main(cmd + _args(host, "--vss-auth", auth), docker=host.docker, runner=ran.append) == 2
        assert "the token has ended" in capsys.readouterr().err
    assert ran == [] and host.docker.calls == []
    check = ["reconcile", "--check"] + _args(host, "--vss-auth", auth)
    assert _main(ota, host, check, host.source) == 0
    (Path(auth) / "ota-lite" / "token").write_text("no token", encoding="ascii")
    assert _main(ota, host, check, host.source) == 2 and "the token cannot be read" in capsys.readouterr().err


# --- the boot unit -------------------------------------------------------------------------------------------------

def _unit() -> Dict[str, List[str]]:
    out: Dict[str, List[str]] = {}
    for line in UNIT_FILE.read_text(encoding="utf-8").splitlines():
        if line and not line.startswith(("#", "[")):
            k, _sep, v = line.partition("=")
            out.setdefault(k, []).append(v)
    return out


def test_i7_the_unit_is_type_exec_bounded_with_its_exec_start_unchanged():
    u = _unit()
    assert u["Type"] == ["exec"] and u["RuntimeMaxSec"] == ["1200"]
    assert u["ExecStart"] == ["/usr/bin/env ${OTA_PYTHON} -B ${OTA_LITE} reconcile $OTA_RECONCILE_ARGS"]
    assert "TimeoutStartSec" not in u and "Restart" not in u and "RemainAfterExit" not in u
    assert u["After"] == ["docker.service"] and u["Requisite"] == ["docker.service"]


# --- the installer -----------------------------------------------------------------------------------------

STUB_SYSTEMCTL = """#!/bin/sh
echo "$*" >> "%(log)s"
case "$1" in
is-active)
	s=$(cat "%(state)s" 2>/dev/null || echo inactive)
	echo "$s"
	[ "$s" = active ] && exit 0
	exit 3 ;;
stop)
	[ -f "%(after)s" ] && cp "%(after)s" "%(state)s"
	exit 0 ;;
esac
exit 0
"""


class Inst:
    """The installer under a stand-in root and a stand-in systemctl that logs each call; is-active answers from a
    file (inactive when there is none), and `stop` copies the after-stop state into it when one is set."""

    def __init__(self, tmp: Path) -> None:
        self.tmp, self.root = tmp, tmp / "root"
        self.root.mkdir()
        self.log, self.state, self.after = tmp / "systemctl.log", tmp / "unit-state", tmp / "unit-after-stop"
        self.stub = tmp / "systemctl"
        self.stub.write_text(STUB_SYSTEMCTL % {"log": self.log, "state": self.state, "after": self.after}, encoding="utf-8")
        self.stub.chmod(0o755)
        self.deploy = tmp / "deploy" / "sdv" / "ota"                        # a copy: a checkout on a Windows drive has no modes
        self.deploy.mkdir(parents=True)
        for f in (p for p in OTA_DIR.iterdir() if p.is_file()):
            shutil.copyfile(str(f), str(self.deploy / f.name))
            (self.deploy / f.name).chmod(0o644)
        for d in (tmp / "deploy", tmp / "deploy" / "sdv", self.deploy):
            d.chmod(0o755)
        self.accept = self.python(tmp / "venv" / "bin" / "python")

    def python(self, where: Path, body: str = "exit 0") -> Path:
        """A stand-in Python that accepts every argument (so `reconcile --check` refuses nothing)."""
        where.parent.mkdir(parents=True, exist_ok=True)
        for d in where.parents:
            if self.tmp in d.parents:
                d.chmod(0o755)
        where.write_text("#!/bin/sh\n%s\n" % body, encoding="utf-8")
        where.chmod(0o755)
        return where

    def run(self, *args: str, script: Optional[Path] = None) -> Tuple[subprocess.CompletedProcess, List[str]]:
        env = dict(os.environ, SDV_RECONCILE_ROOT=str(self.root), SDV_SYSTEMCTL=str(self.stub))
        r = subprocess.run(["bash", str(script or self.deploy / INSTALL.name)] + list(args), capture_output=True, text=True, env=env, timeout=60)
        calls = self.log.read_text(encoding="utf-8").splitlines() if self.log.exists() else []
        self.log.unlink(missing_ok=True)
        return r, calls

    def written(self) -> List[Path]:
        return sorted(p for p in (self.root / "etc").rglob("*")) if (self.root / "etc").exists() else []

    @property
    def unit(self) -> Path:
        return self.root / "etc" / "systemd" / "system" / "ota-reconcile.service"

    @property
    def env(self) -> Path:
        return self.root / "etc" / "sdv-local" / "ota-reconcile.env"

    @property
    def drop_in(self) -> Path:
        return self.root / "etc" / "systemd" / "system" / "ota-reconcile.service.d" / "cpus.conf"


@pytest.fixture
def inst(tmp_path: Path) -> Inst:
    return Inst(tmp_path)


def _vu(hours: float = 1.0) -> str:
    return _iso(time.time() + hours * 3600)


def good(**over: Optional[str]) -> List[str]:
    """Reconcile's arguments as the README's install line gives them (a stand-in Python checks them)."""
    opts: Dict[str, Optional[str]] = {"--manifest": "/home/u/ota/manifest.json", "--host-role": "orin", "--arch": "arm64",
                                      "--state": "/home/u/ota/state", "--cpuset": "3,5", "--vss-gen": "/home/u/ota/gen.json",
                                      "--registry-file": "/root/sdv/registry.json", "--home": "/home/u",
                                      "--wait-databroker": "900", "--valid-until": _vu()}
    opts.update(over)
    out: List[str] = []
    for k, v in opts.items():
        if v is not None:
            out += [k, v]
    return out


@posix
def test_i6_a_good_install_writes_the_bound_and_the_wait_among_the_arguments(inst):
    args = good()
    r, calls = inst.run("install", "--python", str(inst.accept), "--", *args)
    assert r.returncode == 0, r.stderr
    env = inst.env.read_text(encoding="utf-8").splitlines()
    assert env[2] == "OTA_RECONCILE_ARGS=" + " ".join(args)
    words = env[2].split("=", 1)[1].split()
    assert words[words.index("--wait-databroker") + 1] == "900" and "--valid-until" in words
    assert inst.unit.read_bytes() == UNIT_FILE.read_bytes()
    assert calls == ["daemon-reload", "enable ota-reconcile.service"]


@posix
def test_unit_starts_gate_reads_the_unit_file_the_installer_writes(inst, ota):
    assert ota.lite.RECONCILE_UNIT_FILE == "/etc/systemd/system/" + ota.lite.RECONCILE_UNIT
    assert inst.run("install", "--python", str(inst.accept), "--", *good())[0].returncode == 0
    assert inst.root / ota.lite.RECONCILE_UNIT_FILE.lstrip("/") == inst.unit and inst.unit.is_file()


@posix
@pytest.mark.parametrize("missing", ["--wait-databroker", "--valid-until"])
def test_i1_i8_the_wait_and_the_bound_are_required(inst, missing):
    r, calls = inst.run("install", "--python", str(inst.accept), "--", *good(**{missing: None}))
    assert r.returncode == 2 and missing + " is required" in r.stderr, r.stderr
    assert calls == [] and inst.written() == []


VOLATILE = ["run", "tmp", "dev/shm", "var/tmp"]
BOOT_PATHS = ["--manifest", "--state", "--vss-gen", "--registry-file", "--l4t-file", "--home"]


@posix
@pytest.mark.parametrize("where", VOLATILE)
@pytest.mark.parametrize("opt", BOOT_PATHS)
@pytest.mark.parametrize("tail", ["/sdv/x", ""])
def test_i2_a_path_the_unit_reads_at_boot_under_a_volatile_directory_is_refused(inst, opt, where, tail):
    """tail "" is the volatile directory itself (--state /tmp), which a reboot empties as much as anything below it."""
    path = "%s/%s%s" % (inst.root, where, tail)
    r, calls = inst.run("install", "--python", str(inst.accept), "--", *good(**{opt: path}))
    assert r.returncode == 2 and opt in r.stderr and "/" + where in r.stderr, r.stderr
    assert calls == [] and inst.written() == []


@posix
@pytest.mark.parametrize("where", VOLATILE)
def test_i2_the_python_under_a_volatile_directory_is_refused(inst, where):
    py = inst.python(inst.root / where / "venv" / "bin" / "python")
    r, calls = inst.run("install", "--python", str(py), "--", *good())
    assert r.returncode == 2 and "--python" in r.stderr, r.stderr
    assert calls == [] and inst.written() == []


@posix
@pytest.mark.parametrize("where", VOLATILE)
def test_i2_ota_lite_under_a_volatile_directory_is_refused(inst, where):
    deploy = inst.root / where / "deploy" / "sdv" / "ota"
    deploy.mkdir(parents=True)
    for name in ("install-reconcile.sh", "ota-reconcile.service"):
        shutil.copy2(str(OTA_DIR / name), str(deploy / name))
    r, calls = inst.run("install", "--python", str(inst.accept), "--", *good(), script=deploy / "install-reconcile.sh")
    assert r.returncode == 2 and "ota_lite.py" in r.stderr, r.stderr
    assert calls == [] and inst.written() == []


def _others_can_write(inst: Inst, what: str) -> None:
    venv = inst.tmp / "venv"
    if what == "a file of the venv":
        (venv / "pyvenv.cfg").write_text("home = /usr/bin\n", encoding="utf-8")
        site = venv / "lib" / "site-packages"
        site.mkdir(parents=True)
        for d in (venv / "lib", site):
            d.chmod(0o755)
        (site / "x.pth").write_text("", encoding="utf-8")
        (site / "x.pth").chmod(0o666)
        return
    if what == "the bridge beside it":                                       # ota_lite.py puts ../aaos on its path
        (inst.deploy.parent / "aaos").mkdir()
        (inst.deploy.parent / "aaos").chmod(0o777)
        return
    p = {"ota_lite.py": inst.deploy / "ota_lite.py", "a module beside it": inst.deploy / "release.py", "its directory": inst.deploy,
         "a directory above it": inst.tmp / "deploy", "the python": inst.accept, "the python's directory": inst.accept.parent}[what]
    p.chmod(p.stat().st_mode | 0o002)


@posix
@pytest.mark.parametrize("what", ["ota_lite.py", "a module beside it", "its directory", "a directory above it", "the python",
                                  "the python's directory", "a file of the venv", "the bridge beside it"])
def test_code_that_others_can_change_is_never_installed_for_root_to_run(inst, what):
    r, calls = inst.run("install", "--python", str(inst.accept), "--", *good())
    assert r.returncode == 0, r.stderr
    inst.run("remove")
    shutil.rmtree(str(inst.root / "etc"))
    _others_can_write(inst, what)
    r, calls = inst.run("install", "--python", str(inst.accept), "--", *good())
    assert r.returncode == 2 and "chmod" in r.stderr and calls == [] and inst.written() == [], r.stderr


@posix
@pytest.mark.parametrize("what", ["ota_lite.py", "a module beside it", "its directory", "a directory above it", "the python's directory"])
def test_the_refusal_names_the_file_or_directory_to_chmod(inst, what):
    path = {"ota_lite.py": inst.deploy / "ota_lite.py", "a module beside it": inst.deploy / "release.py", "its directory": inst.deploy,
            "a directory above it": inst.tmp / "deploy", "the python's directory": inst.accept.parent}[what]
    _others_can_write(inst, what)
    r, _calls = inst.run("install", "--python", str(inst.accept), "--", *good())
    line = "chmod -R go-w %s" % inst.deploy if what == "a module beside it" else "chmod go-w %s" % path
    assert r.returncode == 2 and str(path) in r.stderr and r.stderr.rstrip().endswith(": " + line), r.stderr


@posix
@pytest.mark.parametrize("opt", ["--docker", "--openssl", "--ip"])
def test_a_program_named_by_its_path_that_others_can_change_is_refused(inst, opt):
    """Root runs these three at every boot too."""
    tool = inst.python(inst.tmp / "tools" / "bin" / "tool")
    args = ["install", "--python", str(inst.accept), "--"] + good() + [opt, str(tool)]
    assert inst.run(*args)[0].returncode == 0
    inst.run("remove")
    shutil.rmtree(str(inst.root / "etc"))
    for path in (tool, tool.parent, tool.parent.parent):
        path.chmod(0o777)
        r, calls = inst.run(*args)
        assert r.returncode == 2 and opt in r.stderr and calls == [] and inst.written() == [], r.stderr
        assert r.stderr.rstrip().endswith("chmod go-w %s" % path), r.stderr
        path.chmod(0o755)
    tool.unlink()
    r, calls = inst.run(*args)
    assert r.returncode == 2 and opt + " cannot be looked at" in r.stderr and calls == [], r.stderr


@posix
def test_a_link_to_a_file_others_can_write_is_refused_with_the_sticky_bit_on_it(inst):
    """The sticky bit protects the names in a directory; on the file itself it protects nothing."""
    tool = inst.python(inst.tmp / "tools" / "bin" / "tool")
    link = inst.tmp / "tools" / "tool"
    link.symlink_to(tool)
    args = ["install", "--python", str(inst.accept), "--"] + good() + ["--docker", str(link)]
    assert inst.run(*args)[0].returncode == 0
    tool.chmod(0o1777)
    r, _calls = inst.run(*args)
    assert r.returncode == 2 and "chmod go-w" in r.stderr, r.stderr


@posix
@pytest.mark.parametrize("body", ["exit 127", "exit 2", "exit 0"])
def test_a_group_that_getent_does_not_show_is_not_private(inst, monkeypatch, body):
    """127 is the shell's answer for a getent that is not there."""
    (inst.deploy / "ota_lite.py").chmod(0o664)
    stubs = inst.tmp / "stubs"
    stubs.mkdir()
    for tool, text in (("getent", body), ("id", 'case "$1" in -gn|-un) echo u ;; *) exec /usr/bin/id "$@" ;; esac')):
        (stubs / tool).write_text("#!/bin/sh\n%s\n" % text, encoding="utf-8")
        (stubs / tool).chmod(0o755)
    monkeypatch.setenv("PATH", "%s:%s" % (stubs, os.environ["PATH"]))
    r, calls = inst.run("install", "--python", str(inst.accept), "--", *good())
    assert r.returncode == 2 and "chmod go-w" in r.stderr and calls == [], r.stderr


@posix
def test_the_login_s_private_group_may_write_and_a_group_with_others_in_it_may_not(inst, monkeypatch):
    """Ubuntu's umask 002 leaves a login's files writable by the group that holds the login alone."""
    lite, gid = inst.deploy / "ota_lite.py", os.getgid()
    lite.chmod(0o664)
    stubs = inst.tmp / "stubs"
    stubs.mkdir()
    for name, members, taken in (("u", "", True), ("u", "u,other", False), ("staff", "", False)):
        for tool, body in (("getent", 'echo "%s:x:%d:%s"' % (name, gid, members)),
                           ("id", 'case "$1" in -gn) echo %s ;; -un) echo u ;; *) exec /usr/bin/id "$@" ;; esac' % name)):
            (stubs / tool).write_text("#!/bin/sh\n%s\n" % body, encoding="utf-8")
            (stubs / tool).chmod(0o755)
        monkeypatch.setenv("PATH", "%s:%s" % (stubs, os.environ["PATH"]))
        r, _calls = inst.run("install", "--python", str(inst.accept), "--", *good())
        assert r.returncode == (0 if taken else 2), (name, members, r.stderr)


@posix
def test_code_of_a_third_user_is_refused_and_the_login_s_own_is_said(inst, monkeypatch):
    """Root runs the unit: the installer says so when the code is not root's own."""
    r, _calls = inst.run("install", "--python", str(inst.accept), "--", *good())
    if os.getuid() != 0:
        assert r.returncode == 0 and "root will run code that" in r.stderr, r.stderr
        monkeypatch.setenv("SUDO_UID", str(os.getuid() + 1))                  # sudo by another login than the files' owner
        r, calls = inst.run("install", "--python", str(inst.accept), "--", *good())
        assert r.returncode == 2 and "owner" in r.stderr and calls == [], r.stderr


@posix
def test_i2_a_path_through_a_link_into_a_volatile_directory_is_refused(inst):
    (inst.root / "run").mkdir()
    link = inst.tmp / "var-run"
    link.symlink_to(inst.root / "run")                                      # as /var/run -> /run
    r, calls = inst.run("install", "--python", str(inst.accept), "--", *good(**{"--state": str(link / "state")}))
    assert r.returncode == 2 and "--state" in r.stderr, r.stderr
    assert calls == [] and inst.written() == []


@posix
def test_i2_a_python_link_under_a_volatile_directory_is_refused_wherever_it_points(inst):
    """A venv's python is a link to the system one: the link is what a reboot empties, so where it lies counts."""
    real = inst.python(inst.tmp / "usr" / "bin" / "python3")
    link = inst.root / "tmp" / "venv" / "bin" / "python"
    link.parent.mkdir(parents=True)
    link.symlink_to(real)
    r, calls = inst.run("install", "--python", str(link), "--", *good())
    assert r.returncode == 2 and "--python" in r.stderr and "/tmp" in r.stderr, r.stderr
    assert calls == [] and inst.written() == []


@posix
@pytest.mark.parametrize("opt", BOOT_PATHS)
def test_i2_a_path_that_is_a_link_under_a_volatile_directory_is_refused_wherever_it_points(inst, opt):
    target = inst.tmp / "home" / "u" / "x"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"")
    link = inst.root / "run" / "x"
    link.parent.mkdir(parents=True)
    link.symlink_to(target)
    r, calls = inst.run("install", "--python", str(inst.accept), "--", *good(**{opt: str(link)}))
    assert r.returncode == 2 and opt in r.stderr and "/run" in r.stderr, r.stderr
    assert calls == [] and inst.written() == []


@posix
def test_i2_a_path_that_is_itself_a_link_into_a_volatile_directory_is_refused(inst):
    """The name lies in a directory that stays, the file in one a reboot empties: the fully resolved form counts."""
    (inst.root / "run" / "state").mkdir(parents=True)
    link = inst.tmp / "home-u" / "state"
    link.parent.mkdir()
    link.symlink_to(inst.root / "run" / "state")
    r, calls = inst.run("install", "--python", str(inst.accept), "--", *good(**{"--state": str(link)}))
    assert r.returncode == 2 and "--state" in r.stderr and "/run" in r.stderr, r.stderr
    assert calls == [] and inst.written() == []


CMD_OPTIONS = ["--docker", "--openssl", "--ip", "--sys-net"]


@posix
@pytest.mark.parametrize("opt", CMD_OPTIONS)
def test_i2_a_command_or_directory_given_as_a_path_under_a_volatile_directory_is_refused(inst, opt):
    r, calls = inst.run("install", "--python", str(inst.accept), "--", *good(), opt, "%s/tmp/x" % inst.root)
    assert r.returncode == 2 and opt in r.stderr and "/tmp" in r.stderr, r.stderr
    assert calls == [] and inst.written() == []


@posix
@pytest.mark.parametrize("opt,value", [("--docker", "docker"), ("--openssl", "openssl"), ("--ip", "ip"),
                                       ("--sys-net", "/sys/class/net")])
def test_a_command_by_name_or_a_path_that_stays_is_accepted(inst, opt, value):
    r, _calls = inst.run("install", "--python", str(inst.accept), "--", *good(), opt, value)
    assert r.returncode == 0, r.stderr


@posix
@pytest.mark.parametrize("opt", BOOT_PATHS)
def test_i3_a_relative_path_the_unit_reads_is_refused(inst, opt):
    r, calls = inst.run("install", "--python", str(inst.accept), "--", *good(**{opt: "ota/x"}))
    assert r.returncode == 2 and opt in r.stderr, r.stderr
    assert calls == [] and inst.written() == []


RUN_OPTIONS = ["--spool-dir", "--status-dir", "--runtime-dir", "--docker-config", "--marker", "--lock", "--armed-marker",
               "--measurement-marker"]


@posix
@pytest.mark.parametrize("opt", RUN_OPTIONS)
def test_i4_a_run_option_among_the_arguments_is_refused(inst, opt):
    r, calls = inst.run("install", "--python", str(inst.accept), "--", *good(), opt, "/home/u/x")
    assert r.returncode == 2 and opt in r.stderr, r.stderr
    assert calls == [] and inst.written() == []


@posix
@pytest.mark.parametrize("word", ["--spool", "--spool-dir=/home/u/x", "--manifest=/home/u/m.json", "--wait"])
def test_i4_an_abbreviated_or_joined_option_is_refused(inst, word):
    """argparse takes a unique prefix and --name=value, so an option the list refuses could pass under another
    spelling: every option word must be one of reconcile's in full."""
    r, calls = inst.run("install", "--python", str(inst.accept), "--", *good(), word, "/home/u/x")
    assert r.returncode == 2, r.stderr
    assert calls == [] and inst.written() == []


@posix
@pytest.mark.parametrize("word", ["-h", "-x"])
def test_i4_a_short_option_is_refused(inst, word):
    """`reconcile --check -h` prints help and exits 0: a single-dash word must not pass the check by that."""
    r, calls = inst.run("install", "--python", str(inst.accept), "--", *good(), word)
    assert r.returncode == 2 and word in r.stderr, r.stderr
    assert calls == [] and inst.written() == []


@posix
def test_i5_after_start_is_refused(inst):
    r, calls = inst.run("install", "--python", str(inst.accept), "--", *good(), "--after-start", "/usr/bin/true")
    assert r.returncode == 2 and "--after-start" in r.stderr, r.stderr
    assert calls == [] and inst.written() == []


@posix
@pytest.mark.parametrize("value,why", [
    ("2099-01-01", "not of the form"), ("2099-01-01T00:00:00", "not of the form"), ("2099-01-01T00:00:00+01:00", "not of the form"),
    ("2099-13-40T25:00:00Z", "not a time"), ("2000-01-01T00:00:00Z", "past"), ("far", "24 h"),
])
def test_i8_a_bound_unparsable_in_the_past_or_more_than_24_h_ahead_is_refused(inst, value, why):
    v = _vu(25) if value == "far" else value
    r, calls = inst.run("install", "--python", str(inst.accept), "--", *good(**{"--valid-until": v}))
    assert r.returncode == 2 and why in r.stderr, r.stderr
    assert calls == [] and inst.written() == []


@posix
def test_i8_a_bound_just_inside_24_h_passes(inst):
    r, _calls = inst.run("install", "--python", str(inst.accept), "--", *good(**{"--valid-until": _vu(23.9)}))
    assert r.returncode == 0, r.stderr


@posix
@pytest.mark.parametrize("value", ["901", "9e2", "x", "0900"])
def test_the_wait_must_be_whole_seconds_within_the_units_bound(inst, value):
    r, calls = inst.run("install", "--python", str(inst.accept), "--", *good(**{"--wait-databroker": value}))
    assert r.returncode == 2 and "--wait-databroker" in r.stderr, r.stderr
    assert calls == [] and inst.written() == []


@posix
def test_a_negative_wait_is_refused_as_a_dash_word_not_among_the_options(inst):
    """-1 starts with a dash, so the option scan refuses it before the wait's own check sees it: refused either way."""
    r, calls = inst.run("install", "--python", str(inst.accept), "--", *good(**{"--wait-databroker": "-1"}))
    assert r.returncode == 2 and "-1" in r.stderr, r.stderr
    assert calls == [] and inst.written() == []


@posix
def test_i9_the_drop_in_places_the_unit_on_the_cpuset_and_remove_deletes_it(inst):
    r, _calls = inst.run("install", "--python", str(inst.accept), "--", *good())
    assert r.returncode == 0, r.stderr
    assert inst.drop_in.read_text(encoding="utf-8") == "[Service]\nAllowedCPUs=3,5\n"
    assert (inst.drop_in.stat().st_mode & 0o777) == 0o644
    r, _calls = inst.run("remove")
    assert r.returncode == 0, r.stderr
    assert not inst.drop_in.exists() and not inst.drop_in.parent.exists()
    assert inst.written() and [p for p in inst.written() if p.is_file()] == []


@posix
def test_i9_off_the_orin_with_no_cpuset_no_drop_in_is_left(inst):
    assert inst.run("install", "--python", str(inst.accept), "--", *good())[0].returncode == 0
    args = good(**{"--host-role": "pc", "--arch": "amd64", "--cpuset": None})
    r, _calls = inst.run("install", "--python", str(inst.accept), "--", *args)
    assert r.returncode == 0, r.stderr
    assert not inst.drop_in.exists()


@posix
@pytest.mark.parametrize("state", ["active", "activating", "deactivating"])
def test_i10_remove_stops_the_unit_first_and_keeps_everything_while_it_still_runs(inst, state):
    assert inst.run("install", "--python", str(inst.accept), "--", *good())[0].returncode == 0
    inst.state.write_text(state + "\n", encoding="utf-8")
    r, calls = inst.run("remove")
    assert r.returncode != 0 and "ota-reconcile.service" in r.stderr, r.stderr
    assert calls == ["stop ota-reconcile.service", "is-active ota-reconcile.service"]
    assert inst.unit.exists() and inst.env.exists() and inst.drop_in.exists()


@posix
def test_i10_remove_after_a_stop_that_worked_removes_every_file(inst):
    assert inst.run("install", "--python", str(inst.accept), "--", *good())[0].returncode == 0
    inst.state.write_text("active\n", encoding="utf-8")
    inst.after.write_text("inactive\n", encoding="utf-8")
    r, calls = inst.run("remove")
    assert r.returncode == 0, r.stderr
    assert calls == ["stop ota-reconcile.service", "is-active ota-reconcile.service", "disable ota-reconcile.service",
                     "daemon-reload"]
    assert [p for p in inst.written() if p.is_file()] == []


@posix
def test_remove_when_disable_fails_exits_1_and_keeps_every_file(inst):
    """A unit still enabled keeps its files: removed ones would leave the enabled link pointing at nothing."""
    assert inst.run("install", "--python", str(inst.accept), "--", *good())[0].returncode == 0
    text = inst.stub.read_text(encoding="utf-8")
    inst.stub.write_text(text.replace("stop)\n", "disable) exit 1 ;;\nstop)\n", 1), encoding="utf-8")
    r, calls = inst.run("remove")
    assert r.returncode == 1 and "disable" in r.stderr, r.stderr
    assert calls[-1] == "disable ota-reconcile.service"
    assert inst.unit.exists() and inst.env.exists() and inst.drop_in.exists()


@posix
def test_remove_with_a_foreign_file_in_the_drop_in_directory_keeps_that_file_and_says_so(inst):
    assert inst.run("install", "--python", str(inst.accept), "--", *good())[0].returncode == 0
    foreign = inst.drop_in.parent / "other.conf"
    foreign.write_text("[Service]\n", encoding="utf-8")
    r, calls = inst.run("remove")
    assert r.returncode == 1 and "drop-in's directory cannot be removed" in r.stderr, r.stderr
    assert foreign.exists() and not inst.unit.exists() and not inst.drop_in.exists()
    assert calls[-2:] == ["disable ota-reconcile.service", "daemon-reload"]      # systemd forgets the unit all the same


@posix
@pytest.mark.parametrize("args,why", [
    (["install", "--python"], "--python needs a value"),
    (["install", "--", "ARGS"], "--python is required: the Python ota-lite runs under"),
    (["install", "--python", "venv/bin/python", "--", "ARGS"], "--python is not an absolute path"),
    (["install", "--python", "PYTHON", "--"], "no reconcile arguments after --"),
    (["install", "--python", "PYTHON"], "no reconcile arguments after --"),
])
def test_each_refusal_of_the_installers_own_options_says_why(inst, args, why):
    """Each is refused later too, for another reason or by the shell: the line tells which check refused."""
    argv: List[str] = []
    for a in args:
        argv += good() if a == "ARGS" else [str(inst.accept) if a == "PYTHON" else a]
    r, calls = inst.run(*argv)
    assert r.returncode == 2 and r.stderr == "install-reconcile.sh: refused: %s\n" % why, (r.stdout, r.stderr)
    assert calls == [] and inst.written() == []


@posix
@pytest.mark.parametrize("state,why", [("/home/u/ota/state-UNRESOLVED", "--state cannot be resolved"),
                                       ("/home/u/UNRESOLVED/state", "--state's directory cannot be resolved")])
def test_a_path_that_realpath_cannot_resolve_is_refused_and_not_taken_as_safe(inst, monkeypatch, state, why):
    """A stand-in `realpath` first on PATH fails for the marked name: an unresolved path would compare as under no
    directory that a reboot empties."""
    real = shutil.which("realpath")
    assert real is not None
    tools = inst.tmp / "tools"
    tools.mkdir()
    (tools / "realpath").write_text('#!/bin/sh\ncase "$*" in *UNRESOLVED) exit 1 ;; esac\nexec %s "$@"\n' % real, encoding="utf-8")
    (tools / "realpath").chmod(0o755)
    monkeypatch.setenv("PATH", "%s%s%s" % (tools, os.pathsep, os.environ["PATH"]))
    r, calls = inst.run("install", "--python", str(inst.accept), "--", *good(**{"--state": state}))
    assert r.returncode == 2 and r.stderr == "install-reconcile.sh: refused: %s\n" % why, (r.stdout, r.stderr)
    assert calls == [] and inst.written() == []


def _failing(inst: Inst, verb: str) -> None:
    """The stand-in systemctl ends `verb` with 1 (still written to its log)."""
    text = inst.stub.read_text(encoding="utf-8")
    inst.stub.write_text(text.replace("stop)\n", "%s) exit 1 ;;\nstop)\n" % verb, 1), encoding="utf-8")


@posix
@pytest.mark.parametrize("what,why,enabled", [
    ("etc is a file", "the unit's directories cannot be made", False),
    ("the unit's directory is read-only", "the unit cannot be installed", False),
    ("a file where the drop-in's directory goes", "the drop-in's directory cannot be made", False),
    ("a directory where the drop-in is written", "the drop-in cannot be written", False),
    ("a directory where the drop-in goes", "the drop-in cannot be put in place", False),
    ("a directory where the environment file is written", "the environment file cannot be written", False),
    ("a directory where the environment file goes", "the environment file cannot be put in place", False),
    ("daemon-reload fails", "systemctl daemon-reload failed", False),
    ("enable fails", "systemctl enable ota-reconcile.service failed", True),
])
def test_a_step_of_the_install_that_fails_ends_it_with_1_and_says_which(inst, what, why, enabled):
    if os.geteuid() == 0:
        pytest.skip("root writes into a read-only directory")
    units = inst.unit.parent
    drop = inst.drop_in.parent
    if what == "etc is a file":
        (inst.root / "etc").write_text("", encoding="utf-8")
    elif what == "the unit's directory is read-only":
        units.mkdir(parents=True)
        inst.env.parent.mkdir(parents=True)
        units.chmod(0o555)
    elif what == "a file where the drop-in's directory goes":
        units.mkdir(parents=True)
        drop.write_text("", encoding="utf-8")
    elif what == "a directory where the drop-in is written":
        (drop / ".cpus.conf.tmp").mkdir(parents=True)
    elif what == "a directory where the drop-in goes":
        (inst.drop_in / ".cpus.conf.tmp" / "kept").mkdir(parents=True)
    elif what == "a directory where the environment file is written":
        (inst.env.parent / ".ota-reconcile.env.tmp").mkdir(parents=True)
    elif what == "a directory where the environment file goes":
        (inst.env / ".ota-reconcile.env.tmp" / "kept").mkdir(parents=True)
    else:
        _failing(inst, what.split()[0])
    try:
        r, calls = inst.run("install", "--python", str(inst.accept), "--", *good())
    finally:
        if units.is_dir():
            units.chmod(0o755)
    assert r.returncode == 1 and r.stderr.splitlines()[-1] == "install-reconcile.sh: " + why, (r.stdout, r.stderr)
    assert "installed and enabled" not in r.stdout
    assert [c for c in calls if c.startswith("enable")] == (["enable ota-reconcile.service"] if enabled else [])
    if "fails" not in what:
        assert calls == []


@posix
@pytest.mark.parametrize("what,why", [("a directory where the drop-in was", "a drop-in left there cannot be removed"),
                                      ("another file beside the drop-in", "the drop-in's directory cannot be removed")])
def test_an_install_with_no_cpuset_that_cannot_take_the_old_drop_in_away_ends_with_1(inst, what, why):
    """Off the orin no CPU list is given: a drop-in left from an install with one would still place the unit."""
    if what == "a directory where the drop-in was":
        (inst.drop_in / "kept").mkdir(parents=True)
    else:
        inst.drop_in.parent.mkdir(parents=True)
        (inst.drop_in.parent / "other.conf").write_text("[Service]\n", encoding="utf-8")
    r, calls = inst.run("install", "--python", str(inst.accept), "--", *good(**{"--host-role": "pc", "--arch": "amd64", "--cpuset": None}))
    assert r.returncode == 1 and r.stderr.splitlines()[-1] == "install-reconcile.sh: " + why, (r.stdout, r.stderr)
    assert calls == [] and "installed and enabled" not in r.stdout


@posix
def test_remove_takes_no_argument_and_then_stops_nothing(inst):
    assert inst.run("install", "--python", str(inst.accept), "--", *good())[0].returncode == 0
    before = inst.written()
    r, calls = inst.run("remove", "ota-reconcile.service")
    assert r.returncode == 2 and r.stderr == "install-reconcile.sh: refused: remove takes no argument but --place NAME\n"
    assert calls == [] and inst.written() == before


@posix
@pytest.mark.parametrize("what,why", [("the environment file is a directory", "the unit's files cannot be removed"),
                                      ("daemon-reload fails", "systemctl daemon-reload failed")])
def test_a_remove_whose_step_fails_ends_with_1_and_does_not_say_removed(inst, what, why):
    assert inst.run("install", "--python", str(inst.accept), "--", *good())[0].returncode == 0
    if what == "daemon-reload fails":
        _failing(inst, "daemon-reload")
    else:
        inst.env.unlink()
        (inst.env / "kept").mkdir(parents=True)
    r, calls = inst.run("remove")
    assert r.returncode == 1 and r.stderr.splitlines()[-1] == "install-reconcile.sh: " + why, (r.stdout, r.stderr)
    assert "removed" not in r.stdout
    assert ("daemon-reload" in calls) == (what == "daemon-reload fails")


@posix
def test_the_installer_runs_reconciles_own_check_on_the_arguments(inst):
    """The stand-in Python logs its argv: the check is `ota_lite.py reconcile --check` on every argument."""
    seen = inst.tmp / "argv"
    py = inst.python(inst.tmp / "logging" / "python", 'printf "%%s\\n" "$@" > "%s"\nexit 0' % seen)
    args = good()
    r, _calls = inst.run("install", "--python", str(py), "--", *args)
    assert r.returncode == 0, r.stderr
    assert seen.read_text(encoding="utf-8").splitlines() == ["-B", str(inst.deploy / "ota_lite.py"), "reconcile", "--check"] + args


def own_python(tmp: Path) -> str:
    """This Python under a name nobody else can write: the installer refuses one that others can, as a hosted runner's is."""
    p = tmp / "own-python"
    p.write_text('#!/bin/sh\nexec "%s" "$@"\n' % sys.executable, encoding="utf-8")
    p.chmod(0o755)
    return str(p)


@posix
def test_the_real_check_accepts_13_3s_install_line(host, inst, tmp_path):
    """`ota_lite.py reconcile --check` on real files with the wait and the bound, as the installer runs it."""
    host.write_manifest(host.manifest_dict("orin", "arm64"))
    args = ["--manifest", str(host.manifest_path), "--host-role", "orin", "--arch", "arm64", "--state", str(host.state),
            "--cpuset", "3,5", "--registry-file", str(host.registry_file), "--home", str(host.home),
            "--wait-databroker", "900", "--valid-until", _vu()]
    r, calls = inst.run("install", "--python", own_python(tmp_path), "--", *args)
    assert r.returncode == 0, r.stderr
    assert calls == ["daemon-reload", "enable ota-reconcile.service"]


def test_the_files_have_no_carriage_return():
    for p in (UNIT_FILE, INSTALL, Path(__file__)):
        assert b"\r" not in p.read_bytes(), p


def test_a_status_lost_with_run_is_written_again_when_the_databroker_answers_only_after_the_start(host):
    host.spool(host.v1.image_id)
    u = host.updater()
    u.run_start()
    assert u.run_poll() == "applied"
    status = host.status_bytes()
    assert status is not None
    for p in list(host.status_dir.iterdir()):                    # /run is empty after the reboot
        p.unlink()
    rel._cut(host)                                               # and the container no longer runs
    broker = Broker(host, down=1)
    u = host.updater(source_factory=lambda: broker)
    assert u.run_start() == "started"
    assert _running(host) == host.v1.image_id
    assert host.status_bytes() == status


# --- a databroker that is up without the installed app's leaves ------------------------------------------------------------

class _Lacks:
    """The host's source, whose databroker has not the leaves `images` publish: a read of leaves while one of them, or no
    app, runs raises what ota_kuksa raises for "not found"; the speed is served."""

    def __init__(self, host: Host, ota: Any, *images: Any) -> None:
        self.host, self.ota, self.inner, self.images = host, ota, host.source, {i.image_id for i in images}

    def read(self, paths: Sequence[str]) -> Dict[str, Any]:
        if list(paths) != ["Vehicle.Speed"] and _running(self.host) in self.images | {None}:
            raise self.ota.health.NotServed("not found")
        return self.inner.read(paths)


def test_a_databroker_without_the_installed_apps_leaves_is_an_answer_and_the_next_record_is_read(host, ota):
    _started(host)
    host.docker.containers.pop("sdv-ota-app")                              # the stack was started again, without the leaves
    u = host.updater(source_factory=lambda: _Lacks(host, ota, host.v1))
    assert u.run_start() == "failed" and _running(host) is None
    assert [(e["answered"], e.get("leaves")) for e in host.log() if e["event"] == "databroker"][-1] == (True, False)
    host.spool(host.v2.image_id)
    assert u.run_poll() == "applied" and _running(host) == host.v2.image_id


def test_an_app_that_ran_starts_again_after_a_cut_with_no_databroker_at_all(host):
    _started(host)
    rel._cut(host)
    u = host.updater(source_factory=lambda: Broker(host))
    assert u.run_start() == "started" and _running(host) == host.v1.image_id
    assert host.status() == {"image_id": host.v1.image_id, "scenario": None, "result": "applied"}


def test_without_the_leaves_the_version_before_takes_over_while_the_car_drives(exited, ota):
    host, _u = exited
    lacks = _Lacks(host, ota, host.v2)
    host.docker.containers.pop("sdv-ota-app")
    u = host.updater(host_role="orin", arch="arm64", source_factory=lambda: lacks)
    assert u.run_start() == "started"
    _gave_way(host)
