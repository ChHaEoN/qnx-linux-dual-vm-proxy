"""test_sdv_ota_reconcile.py -- ota-lite's boot-time reconcile unit made usable at boot (sdv/ota).

What it holds:
  * reconcile waits for the databroker before any start (--wait-databroker S): one probe, then one every 5 s up to S
    seconds; a databroker that never answers ends it `deferred`: no container removed or started, no start counted,
    no status written, the journal kept, exit 1. The probe comes after the no-journal, running and measurement
    outcomes, and before the old container is removed;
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
    return [c[0][0] for c in host.docker.calls[before:] if c[0][0] not in ("container", "image")]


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

def test_r1_a_databroker_that_never_answers_defers_and_touches_nothing(host, ota, capsys):
    rel._switching(host)
    before, files = len(host.docker.calls), _files(host)
    broker = Broker(host)
    assert _main(ota, host, ["reconcile"] + _args(host, "--wait-databroker", "900"), broker) == 1
    assert "deferred" in capsys.readouterr().out
    assert _touching(host, before) == []                                    # no docker stop, rm or run
    assert _files(host) == files                                            # journal, state (no start counted), status
    assert rel._journal(host)["state"] == "switching"
    assert broker.reads >= 2 and host.clock.t - broker.times[0] >= 900      # it waited the whole bound
    assert [e["outcome"] for e in _outcomes(host)] == ["deferred"]


def test_r1_a_deferred_reconcile_never_removes_an_app_container_left_running(host):
    """ota-lite stopped (not the board) just after the new container started: the journal says switching and the app
    runs. A deferred reconcile leaves it as it is."""
    rel._cut_after_the_run(host)
    before, files = len(host.docker.calls), _files(host)
    broker = Broker(host)
    assert host.updater(source_factory=lambda: broker, wait_databroker=900).reconcile() == "deferred"
    assert _touching(host, before) == [] and _files(host) == files
    assert host.docker.containers["sdv-ota-app"].image_id == host.v2.image_id


def test_r2_a_databroker_answering_within_the_wait_lets_the_cut_switch_finish(host, ota):
    rel._switching(host)
    broker = Broker(host, down=3)
    u = host.updater(source_factory=lambda: broker, wait_databroker=900)
    assert u.reconcile() == "started"
    assert host.docker.containers["sdv-ota-app"].image_id == host.v2.image_id
    assert host.status()["result"] == "applied" and host.status()["image_id"] == host.v2.image_id
    assert broker.times[:4] == [broker.times[0] + 5.0 * k for k in range(4)]     # one probe every 5 s (design value)
    assert [e["probes"] for e in host.log() if e["event"] == "databroker"] == [4]


def test_r3_a_wait_of_0_is_exactly_one_probe(host):
    rel._switching(host)
    broker = Broker(host)
    assert host.updater(source_factory=lambda: broker, wait_databroker=0).reconcile() == "deferred"
    assert broker.reads == 1
    assert _outcomes(host)[-1]["probes"] == 1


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
        if host.clock.t > t0 + 900 + 60:
            raise _TooLong()
    assert host.updater(source_factory=lambda: broker, wait_databroker=900, sleep=sleep).reconcile() == "deferred"
    assert broker.times[0] == t0 and broker.times[-1] == t0 + 900       # the last probe at the bound, none after it
    assert all(b - a == 5.0 for a, b in zip(broker.times, broker.times[1:]))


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
    assert host.updater(source_factory=none, wait_databroker=0).reconcile() == "deferred"
    assert "sdv-ota-app" not in host.docker.containers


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


def test_a_pending_result_is_written_as_it_was_with_whichever_image_runs(host):
    """The journal's current fails its check and its rollback target starts: the pending result is written as it was,
    with the image Docker runs, as a plain reboot keeps an existing status's result (the README's Power loss section)."""
    good = _pending(host)
    host.behaviour[host.v2.image_id] = "silent"
    assert host.updater(status_dir=good).reconcile() == "started"
    st = json.loads((good / "status.json").read_bytes())
    assert (st["result"], st["image_id"]) == ("applied", host.v1.image_id)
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
    assert host.updater(status_dir=good, source_factory=lambda: Broker(host), wait_databroker=0).reconcile() == "deferred"
    assert not good.exists() and rel._journal(host)["status_pending"] == "applied"


# --- R7: run ----------------------------------------------------------------------------------------------------

def test_r7_run_against_a_down_databroker_defers_at_its_start_after_one_probe(host, ota):
    rel._switching(host)
    host.spool(host.v1.image_id)
    since = len(host.log())
    broker = Broker(host)
    assert _main(ota, host, ["run", "--once"] + _args(host), broker) == 0
    first = _outcomes(host)[0]
    assert (first["outcome"], first["probes"]) == ("deferred", 1)
    assert _records(host, since) == []                                      # the record is not processed
    assert "sdv-ota-app" not in host.docker.containers


def test_r7b_run_reconciles_again_at_each_poll_and_processes_no_record_until_a_reconcile_touched_something(host):
    rel._switching(host)
    broker = Broker(host)
    u = host.updater(source_factory=lambda: broker)
    since = len(host.log())
    assert u.run_start() == "deferred"
    host.spool(host.v1.image_id)
    for _ in range(3):
        assert u.run_poll() is None
    assert [e["outcome"] for e in _outcomes(host)] == ["deferred"] * 4
    assert _records(host, since) == []
    broker.down = 0                                                          # the stack is started by hand
    assert u.run_poll() is None                                              # this poll reconciles, nothing more
    assert _outcomes(host)[-1]["outcome"] == "started"
    assert _records(host, since) == []
    assert u.run_poll() == "applied"                                         # the record, at a later poll
    assert host.docker.containers["sdv-ota-app"].image_id == host.v1.image_id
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
    broker = Broker(host)
    u = host.updater(source_factory=lambda: broker)
    since = len(host.log())
    assert u.run_start() == "deferred"
    saved = dict(host.docker.store)
    host.docker.store.clear()                                               # neither image is in the store
    broker.down = 0
    assert u.run_poll() is None
    host.docker.store.update(saved)
    host.spool(host.v1.image_id)
    for _ in range(3):
        u.run_poll()
    assert [e["outcome"] for e in _outcomes(host)] == ["deferred", "none"]  # each poll reconciling would rm the app
    assert len(_records(host, since)) == 1
    assert host.docker.containers["sdv-ota-app"].image_id == host.v1.image_id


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
    assert broker.reads == 31 and _touching(host, before) == [] and _files(host) == files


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
    "a pending result is written as it was, with whichever image Docker runs",
    "or the lock cannot be opened",
], ids=["pending-result", "lock-not-opened"])
def test_the_readme_states_what_the_pending_status_and_busy_leave(phrase):
    text = " ".join((OTA_DIR / "README.md").read_text(encoding="utf-8").split()).replace("`", "")
    assert phrase in text


def test_the_new_outcomes_are_none_of_reconciles_ok_ones(ota):
    for word in ("deferred", "busy", "expired"):
        assert word not in ota.lite.RECONCILE_OK
    assert set(ota.lite.RECONCILE_RETRY) == {"deferred", "busy"}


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
        self.accept = self.python(tmp / "venv" / "bin" / "python")

    def python(self, where: Path, body: str = "exit 0") -> Path:
        """A stand-in Python that accepts every argument (so `reconcile --check` refuses nothing)."""
        where.parent.mkdir(parents=True, exist_ok=True)
        where.write_text("#!/bin/sh\n%s\n" % body, encoding="utf-8")
        where.chmod(0o755)
        return where

    def run(self, *args: str, script: Path = INSTALL) -> Tuple[subprocess.CompletedProcess, List[str]]:
        env = dict(os.environ, SDV_RECONCILE_ROOT=str(self.root), SDV_SYSTEMCTL=str(self.stub))
        r = subprocess.run(["bash", str(script)] + list(args), capture_output=True, text=True, env=env, timeout=60)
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
def test_the_installer_runs_reconciles_own_check_on_the_arguments(inst):
    """The stand-in Python logs its argv: the check is `ota_lite.py reconcile --check` on every argument."""
    seen = inst.tmp / "argv"
    py = inst.python(inst.tmp / "logging" / "python", 'printf "%%s\\n" "$@" > "%s"\nexit 0' % seen)
    args = good()
    r, _calls = inst.run("install", "--python", str(py), "--", *args)
    assert r.returncode == 0, r.stderr
    assert seen.read_text(encoding="utf-8").splitlines() == ["-B", str(OTA_DIR / "ota_lite.py"), "reconcile", "--check"] + args


@posix
def test_the_real_check_accepts_13_3s_install_line(host, inst):
    """`ota_lite.py reconcile --check` on real files with the wait and the bound, as the installer runs it."""
    host.write_manifest(host.manifest_dict("orin", "arm64"))
    args = ["--manifest", str(host.manifest_path), "--host-role", "orin", "--arch", "arm64", "--state", str(host.state),
            "--cpuset", "3,5", "--registry-file", str(host.registry_file), "--home", str(host.home),
            "--wait-databroker", "900", "--valid-until", _vu()]
    r, calls = inst.run("install", "--python", sys.executable, "--", *args)
    assert r.returncode == 0, r.stderr
    assert calls == ["daemon-reload", "enable ota-reconcile.service"]


def test_the_files_have_no_carriage_return():
    for p in (UNIT_FILE, INSTALL, Path(__file__)):
        assert b"\r" not in p.read_bytes(), p
