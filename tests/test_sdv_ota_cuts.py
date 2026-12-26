"""ota-lite stopped, or its state directory full, at any moment of a record: what stands after it (sdv/ota/ota_lite.py).

  1  a switch cut (a kill, or a power cut with /run emptied) before every Docker call and every state write, for a
     new image that passes and one that fails its check: after the restart one app runs, the state, the installed sequence
     and the status say so, the record is answered, and the next record is taken;
  2  the hand-over to the Pi 5: made once after a stop between the switch and it, never twice, its end said;
  3  the state directory full, from each of its writes on, for a while or until a restart: `run` does not end, an app runs, and
     once there is room the disk, the status and the log say what happened;
  4  a reconcile beside a switch ends busy, and a record beside a reconcile waits;
  5  a cut switch found while a measurement is marked is finished when the marker goes;
  6  the ecr source steps over the statements of images this host was not given, a bounded number at a time;
  7  a replaced signing key reaches the board, signer to board.

Uses the stand-ins of test_sdv_ota.py and test_sdv_ota_lite_release.py. Does not demonstrate: a real power cut or file system,
Docker's own answer to a full disk, or the Pi 5's side of a push that was stopped.
"""
from __future__ import annotations

import datetime
import errno
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import pytest

import test_sdv_ota as base
import test_sdv_ota_lite_release as rel
from test_sdv_ota_lite_release import hk, host, ota, rh  # noqa: F401  (fixtures)

pytestmark = pytest.mark.skipif(bool(rel.MISSING), reason=str(rel.MISSING))


class Cut(BaseException):
    """ota-lite stopped here: no handler of its own catches it."""


class Points:
    """Every Docker call, image save and state write counted; Cut raised at point `at`, before or after the real one."""

    def __init__(self, ota: Any, h: Any, at: int, when: str) -> None:  # noqa: F811
        self.ota, self.h, self.at, self.when = ota, h, at, when
        self.names: List[str] = []
        self.named: Optional[Tuple[str, int]] = None       # (point, nth): `at` is where it is met
        self.real_call, self.real_save, self.real_write = h.docker.call, h.docker.save_blobs, ota.lite._atomic_write
        self.real_unlink = os.unlink

    def _point(self, what: str, real: Callable[..., Any], *a: Any) -> Any:
        if (what, self.names.count(what)) == self.named:
            self.at = len(self.names)
        self.names.append(what)
        here = len(self.names) - 1 == self.at
        if here and self.when == "before":
            raise Cut()
        out = real(*a)
        if here:
            raise Cut()
        return out

    def __enter__(self) -> "Points":
        d = self.h.docker
        d.call = lambda args, env=None, timeout=120.0: self._point("docker " + args[0], self.real_call, args, env, timeout)
        d.save_blobs = lambda ref: self._point("docker save", self.real_save, ref)
        self.ota.lite._atomic_write = lambda *a: self._point("write " + a[1], self.real_write, *a)
        self.ota.lite.os.unlink = self._unlink
        return self

    def _unlink(self, path: Any, **kw: Any) -> None:
        if os.path.dirname(str(path)) == str(self.h.state):
            self._point("unlink " + os.path.basename(str(path)), self.real_unlink, path)
        else:
            self.real_unlink(path, **kw)

    def __exit__(self, *exc: Any) -> None:
        del self.h.docker.call
        del self.h.docker.save_blobs
        self.ota.lite._atomic_write = self.real_write
        self.ota.lite.os.unlink = self.real_unlink


_KEYS: Dict[str, List[bytes]] = {}
_SIGNED: Dict[bytes, bytes] = {}


def _keys(real: Callable[[Path, str], Any]) -> Callable[[Path, str], Any]:
    """A key pair made once per name and copied after: the sweeps set up hundreds of hosts."""
    def keypair(d: Path, name: str) -> Any:
        if name not in _KEYS:
            _KEYS[name] = [p.read_bytes() for p in real(d, name)]
            return d / (name + ".pem"), d / (name + ".pub.pem")
        d.mkdir(parents=True, exist_ok=True)
        out = d / (name + ".pem"), d / (name + ".pub.pem")
        for path, data in zip(out, _KEYS[name]):
            path.write_bytes(data)
            os.chmod(str(path), 0o600)
        return out
    return keypair


def _new(ota: Any, tmp: Path) -> Any:  # noqa: F811
    (tmp / "h").mkdir(parents=True)
    (tmp / "r").mkdir()
    with pytest.MonkeyPatch.context() as m:
        m.setattr(rel, "_keypair", _keys(rel._keypair))
        r: Any = rel.Rel(ota, base.Host(ota, tmp / "h"), tmp / "r")
    real = r.sign

    def sign(st: Dict[str, Any], key: Optional[Path] = None) -> Any:
        data = ota.release.canonical(st)
        if data not in _SIGNED:
            _SIGNED[data] = real(st, key)[1]
        return data, _SIGNED[data]
    r.sign = sign
    return r


def _running(h: Any) -> List[str]:
    return [c.image_id for c in h.docker.containers.values() if h.docker.status_of(c) == "running"]


def _polls(r: Any, u: Any, n: int) -> List[str]:
    out = []
    for _ in range(n):
        got = u.run_poll()
        if got is not None:
            out.append(got)
        r.h.clock.sleep(1.0)
    return out


def _v4_then_v5(r: Any, **kw: Any) -> None:
    """v4 (sequence 1) applied, and v5's record (sequence 2) in the spool."""
    r.put(r.v4, seq=1)
    assert r.apply(r.v4) == "applied"
    r.put(r.v5, seq=2, **kw)
    r.h.spool(r.v5.image_id)


def _power_cut(h: Any) -> None:
    rel._cut(h)
    for p in list(h.status_dir.iterdir()):
        p.unlink()


def _journal(h: Any) -> Dict[str, Any]:
    return json.loads((h.state / "journal.json").read_text(encoding="utf-8"))


def _whole(r: Any, last: bool = True) -> None:
    """One app runs and every record of it says the same; the record in hand is answered; and v6 is taken next."""
    h = r.h
    run = _running(h)
    assert len(run) == 1 and run[0] in (r.v4.image_id, r.v5.image_id)
    new = run[0] == r.v5.image_id
    assert json.loads((h.state / "state.json").read_text())["current"]["image_id"] == run[0]
    j = _journal(h)
    assert j["state"] == "settled" and j["current"]["image_id"] == run[0] and "status_pending" not in j
    assert r.release_state()["test"] == {"sequence": 2 if new else 1, "image_id": run[0]}
    st = h.status()
    assert st["image_id"] == run[0] and (st["result"] == "applied") == new, st
    assert not (h.state / "record.json").exists()
    if last:
        r.put(r.v6, seq=3)
        h.spool(r.v6.image_id)
        assert _polls(r, r.updater(), 2) == ["applied"] and _running(h) == [r.v6.image_id]


# --- 1: a cut at every point ----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("ends", ["passes", "fails"])
@pytest.mark.parametrize("power", [False, True], ids=["kill", "power-cut"])
def test_1_a_switch_cut_at_any_point_is_whole_after_the_restart(ota, tmp_path, power, ends):  # noqa: F811
    """Cut before each point: what a cut after one leaves is what a cut before the next one leaves."""
    at = 0
    while True:
        r = _new(ota, tmp_path / str(at))
        _v4_then_v5(r)
        if ends == "fails":
            r.h.behaviour[r.v5.image_id] = "silent"
        points = Points(ota, r.h, at, "before")
        try:
            with points:
                assert r.updater().poll_once() == ("applied" if ends == "passes" else "rolled-back")
        except Cut:
            pass
        else:
            break
        where = "%d %s" % (at, points.names[-1])
        if power:
            _power_cut(r.h)
        marked = (r.h.state / "processed").exists() and (r.h.state / "record.json").exists()
        u = r.updater()
        u.run_start()
        _polls(r, u, 5)
        result = r.h.status()["result"]
        try:
            _whole(r)
            false = ends == "fails" and r.v5.image_id in r.h.started() and result != "rolled-back"
            assert not false, "a false answer: %s" % result
            assert marked or r.v5.image_id in r.h.started(), "a record not marked is taken after the restart"
        except AssertionError as exc:
            raise AssertionError("%s: %s" % (where, exc)) from exc
        at += 1
    assert at > 25 and {"write record.json", "unlink record.json", "write processed", "write journal.json", "docker stop",
                        "docker run"} <= set(points.names)


def _cut_at(ota: Any, r: Any, name: str, nth: int, when: str, u: Any) -> None:  # noqa: F811
    """The record in the spool cut at the nth point called `name`."""
    points = Points(ota, r.h, -1, when)
    points.named = (name, nth)
    with pytest.raises(Cut):
        with points:
            u.poll_once()


def test_1_a_record_stopped_before_its_act_is_answered_refused_and_not_made_again(ota, rh):  # noqa: F811
    _v4_then_v5(rh)
    _cut_at(ota, rh, "docker pull", 0, "before", rh.updater())
    u = rh.updater()
    assert u.run_start() == "running"
    assert rh.h.status() == {"image_id": rh.v4.image_id, "scenario": None, "result": "refused"}
    assert base.refusals(rh.h)[-1][0] == "cut"
    assert _polls(rh, u, 5) == [] and rh.pulled_app() == [rh.app_ref(rh.v4)]


def test_1_a_status_that_cannot_be_written_is_written_once_it_can(rh):  # noqa: F811
    _v4_then_v5(rh)
    kept = rh.h.base / "kept"
    rh.h.status_dir.rename(kept)
    rh.h.status_dir.write_bytes(b"")                                        # no directory
    u = rh.updater()
    assert u.run_poll() == "applied"
    _polls(rh, u, 3)
    assert len([e for e in rh.h.log() if e["event"] == "status-error"]) == 1 and _journal(rh.h)["status_pending"] == "applied"
    rh.h.status_dir.unlink()
    kept.rename(rh.h.status_dir)
    assert rh.h.status()["image_id"] == rh.v4.image_id
    u.run_poll()
    _whole(rh)


def test_1_a_scenario_whose_hand_off_was_renamed_before_the_stop_is_applied(ota, host):  # noqa: F811
    host.spool(host.v1.image_id)
    assert host.updater().poll_once() == "applied"
    scenario = host.manifest_dict()["scenarios"][0]["name"]
    host.marker.write_bytes(b"")
    host.lock.write_bytes(b"")
    host.spool(None, scenario)
    u = host.updater()
    _cut_at(ota, type("R", (), {"h": host})(), "write state.json", 0, "before", u)
    assert json.loads((host.runtime / "scenario.json").read_text())["scenario"] == scenario
    u = host.updater()
    assert u.run_start() == "running"
    assert host.status() == {"image_id": host.v1.image_id, "scenario": scenario, "result": "applied"}
    assert json.loads((host.state / "state.json").read_text())["scenario"] == scenario


# --- 2: the hand-over ------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("power", [False, True], ids=["kill", "power-cut"])
@pytest.mark.parametrize("name,nth,when", [("docker run", 0, "after"), ("write journal.json", 1, "after"), ("write status.json", 0, "after"),
                                           ("write record.json", 2, "before"), ("write record.json", 2, "after")])
def test_2_the_hand_over_is_made_once_after_a_stop_before_it(ota, rh, hk, name, nth, when, power):  # noqa: F811
    _v4_then_v5(rh, companions=[hk.digest])
    hk.write()
    _cut_at(ota, rh, name, nth, when, rh.updater(**hk.kw()))
    assert hk.spawns() == []
    if power:
        _power_cut(rh.h)
    assert rh.updater(**hk.kw()).reconcile() in ("started", "running") and hk.spawns() == []      # reconcile alone: never
    u = rh.updater(**hk.kw())
    u.run_start()
    _polls(rh, u, 3)
    assert len(hk.spawns()) == 1 and rel._seen(rh) == {"image_id": rh.v5.image_id, "result": "applied"}
    u = rh.updater(**hk.kw())
    u.run_start()
    _polls(rh, u, 3)
    assert len(hk.spawns()) == 1 and len(hk.events()) == 1
    _whole(rh, last=False)


@pytest.mark.parametrize("left", [None, "refused", "applied"])
def test_2_a_hand_over_ota_lite_was_stopped_in_is_not_made_again_and_its_end_is_said(ota, rh, hk, monkeypatch, left):  # noqa: F811
    _v4_then_v5(rh, companions=[hk.digest])
    hk.write()

    def spawn(*_a: Any, **_k: Any) -> Any:
        if left is not None:
            (rh.h.state / "pi5-status.json").write_text(json.dumps(
                {"image_id": rh.v5.image_id, "payload": hk.digest, "result": left}), encoding="ascii")
        raise Cut()
    with monkeypatch.context() as m:
        m.setattr(ota.lite, "pi5_spawn", spawn)
        with pytest.raises(Cut):
            rh.updater(**hk.kw()).poll_once()
    u = rh.updater(**hk.kw())
    u.run_start()
    _polls(rh, u, 3)
    assert hk.spawns() == []
    assert rel._seen(rh) == (None if left is None else {"image_id": rh.v5.image_id, "result": left})
    assert [(e["event"], e.get("result"), e.get("error")) for e in hk.events()] == [
        ("pi5-error", None, "interrupted") if left is None else ("pi5", left, None)]
    _whole(rh, last=False)


def test_2_no_hand_over_when_another_image_runs_by_then(ota, rh, hk):  # noqa: F811
    _v4_then_v5(rh, companions=[hk.digest])
    hk.write()
    _cut_at(ota, rh, "write status.json", 0, "after", rh.updater(**hk.kw()))
    _power_cut(rh.h)
    rh.h.behaviour[rh.v5.image_id] = "silent"                               # v5 does not start any more: v4 does
    u = rh.updater(**hk.kw())
    assert u.run_start() == "started" and _running(rh.h) == [rh.v4.image_id]
    _polls(rh, u, 3)
    assert hk.spawns() == [] and hk.events() == []


# --- 3: a full state directory ------------------------------------------------------------------------------------------------

class Full:
    """From the nth write on, while `on`: every write into the state directory fails as a full disk's does (the log's too)."""

    def __init__(self, ota: Any, h: Any, monkeypatch: Any, at: int) -> None:  # noqa: F811
        self.n, self.at, self.on, self.names = 0, at, True, []  # type: ignore[var-annotated]
        real_tmp, real_all, state = ota.lite._write_tmp, ota.lite._write_all, str(h.state)

        def full(what: str) -> bool:
            self.names.append(what)
            self.n += 1
            return self.on and self.n > self.at

        def write_tmp(directory: Path, tmp: str, data: bytes, mode: int) -> Path:
            if str(directory) == state and full(tmp):
                raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
            return real_tmp(directory, tmp, data, mode)

        def write_all(fd: int, data: bytes) -> None:
            if os.path.dirname(os.readlink("/proc/self/fd/%d" % fd)) == state and data.startswith(b'{"event"'):
                if full("log"):
                    os.write(fd, data[:5])                                  # the part that still fitted
                    raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
            real_all(fd, data)
        monkeypatch.setattr(ota.lite, "_write_tmp", write_tmp)
        monkeypatch.setattr(ota.lite, "_write_all", write_all)


@pytest.mark.parametrize("ends", ["passes", "fails"])
@pytest.mark.parametrize("restart", [False, True], ids=["room-again", "restart"])
def test_3_a_state_directory_full_from_any_write_on_leaves_an_app_and_then_the_truth(ota, tmp_path, monkeypatch, restart, ends):  # noqa: F811
    at, seen = 0, set()
    while True:
        r = _new(ota, tmp_path / str(at))
        _v4_then_v5(r)
        if ends == "fails":
            r.h.behaviour[r.v5.image_id] = "silent"
        with monkeypatch.context() as m:
            full = Full(ota, r.h, m, at)
            u = r.updater()
            got = _polls(r, u, 1)
            done = full.n <= at
            if not done:
                seen.add(full.names[at])
                assert len(_running(r.h)) == 1, (at, full.names[at])
                _polls(r, u, 15)
                assert len(_running(r.h)) == 1, (at, full.names[at])
            full.on = False                                                 # room again
            if restart and not done:
                u = r.updater()
                u.run_start()
            got += _polls(r, u, 3)
        if done:
            break
        where = (at, full.names[at])
        lines = (r.h.state / "ota-lite.jsonl").read_text(encoding="utf-8").splitlines()
        assert all(json.loads(ln)["event"] for ln in lines), where          # no half line
        if not restart:
            events = [json.loads(ln) for ln in lines]
            said = [e["file"] for e in events if e["event"] == "state-error" and e["error"] == "No space left on device"]
            assert said or full.names[at] == "log", where
        assert _running(r.h) == [r.v5.image_id] or ends == "fails" or r.h.status()["result"] == "refused", where
        try:
            _whole(r)
        except AssertionError as exc:
            raise AssertionError("%s: %s" % (where, exc)) from exc
        at += 1
    assert {"log", ".processed.tmp", ".journal.json.tmp", ".state.json.tmp"} <= seen


def test_3_a_nearly_full_disk_refuses_the_record_before_the_stop(ota, rh, monkeypatch):  # noqa: F811
    _v4_then_v5(rh)
    monkeypatch.setattr(ota.lite, "free_bytes", lambda _d: ota.lite.ROOM_BYTES - 1)
    before = rh.h.docker.containers["sdv-ota-app"]
    assert rh.updater().run_poll() == "refused"
    assert base.refusals(rh.h)[-1][0] == "state" and rh.h.docker.containers["sdv-ota-app"] is before
    assert rh.h.status()["result"] == "refused"


def test_3_a_journal_that_cannot_be_written_with_room_free_refuses_before_the_stop(ota, rh, monkeypatch):  # noqa: F811
    _v4_then_v5(rh)
    before, real = rh.h.docker.containers["sdv-ota-app"], ota.lite._atomic_write

    def write(directory: Path, name: str, *a: Any) -> Any:
        if name == "journal.json":
            raise OSError(errno.EIO, os.strerror(errno.EIO))
        return real(directory, name, *a)
    u = rh.updater()
    with monkeypatch.context() as m:
        m.setattr(ota.lite, "_atomic_write", write)
        assert u.run_poll() == "refused"
    assert base.refusals(rh.h)[-1][0] == "state" and rh.h.docker.containers["sdv-ota-app"] is before
    _polls(rh, u, 2)
    _whole(rh)


def test_3_every_state_write_is_followed_by_its_directorys_sync_before_anything_else(ota, rh, monkeypatch):  # noqa: F811
    _v4_then_v5(rh)
    seen: List[str] = []
    real_write, real_sync, real_call = ota.lite._atomic_write, ota.lite._sync_dir, rh.h.docker.call

    def write(directory: Path, name: str, *a: Any) -> Any:
        if directory == rh.h.state:
            seen.append(name)
        return real_write(directory, name, *a)

    def sync(directory: Path) -> None:
        if directory == rh.h.state:
            seen.append("sync")
        real_sync(directory)
    monkeypatch.setattr(ota.lite, "_atomic_write", write)
    monkeypatch.setattr(ota.lite, "_sync_dir", sync)
    monkeypatch.setattr(rh.h.docker, "call", lambda *a, **k: (seen.append("docker"), real_call(*a, **k))[1])
    assert rh.updater().poll_once() == "applied"
    writes = [i for i, what in enumerate(seen) if what not in ("sync", "docker")]
    assert {"record.json", "processed", "journal.json", "state.json", "release.json"} <= {seen[i] for i in writes}
    assert all(seen[i + 1] == "sync" for i in writes), seen


def test_3_a_reconcile_by_itself_that_could_not_write_ends_1(ota, host, monkeypatch, capsys):  # noqa: F811
    host.spool(host.v1.image_id)
    assert host.updater().poll_once() == "applied"
    j = json.loads((host.state / "journal.json").read_text())
    (host.state / "journal.json").write_text(json.dumps(dict(j, status_pending="applied")))
    host.write_manifest(host.manifest_dict())
    args = ["reconcile"] + base._unit_args(host, "pc")[2:]
    with monkeypatch.context() as m:
        Full(ota, host, m, 0)
        assert ota.lite.main(args, docker=host.docker) == 1
    assert "cannot be written" in capsys.readouterr().err
    assert ota.lite.main(args, docker=host.docker) == 0
    assert "status_pending" not in json.loads((host.state / "journal.json").read_text())


def test_3_an_app_docker_could_not_start_again_is_tried_again(ota, rh):  # noqa: F811
    """docker run itself fails for both images (its own disk full): no app runs, and `run` reconciles until one does."""
    _v4_then_v5(rh)
    real = rh.h.docker.run
    rh.h.docker.run = lambda argv: ota.docker.Result(125, "", "no space left on device")
    u = rh.updater()
    assert u.run_poll() == "rolled-back" and _running(rh.h) == []
    _polls(rh, u, 700)
    assert _running(rh.h) == []
    rh.h.docker.run = real
    _polls(rh, u, 700)
    _whole(rh)


def test_3_lines_lost_beyond_the_bound_are_counted(ota, rh, monkeypatch, capsys):  # noqa: F811
    monkeypatch.setattr(ota.lite, "LOG_KEEP", 3)
    u = rh.updater()
    with monkeypatch.context() as m:
        Full(ota, rh.h, m, 0)
        for n in range(5):
            u.log("n", n=n)
    u.run_poll()
    assert [(e["event"], e.get("n"), e.get("lines")) for e in rh.h.log()] == [("n", 0, None), ("n", 1, None), ("n", 2, None), ("log-lost", None, 2)]
    assert capsys.readouterr().err.count("the log cannot be written") == 1


def test_3_the_unit_comes_back_after_a_failure_and_not_after_a_refusal_of_its_arguments(ota, host):  # noqa: F811
    r = base.Runner(["inactive", "active"])
    assert ota.lite.main(base._unit_args(host, "pc"), runner=r) == 0
    props = [w.split("=", 1)[1] for w in r.cmds[5] if w.startswith("--property=")]
    assert {"Restart=on-failure", "RestartSec=5", "RestartPreventExitStatus=2 3"} <= set(props)


@pytest.mark.parametrize("text", ["{}", "no json"])
@pytest.mark.parametrize("name", ["state.json", "release.json", "journal.json"])
def test_3_a_state_file_of_another_form_stops_for_a_person(ota, host, capsys, name, text):  # noqa: F811
    host.spool(host.v1.image_id)
    assert host.updater().poll_once() == "applied"
    (host.state / name).write_text(text)
    host.write_manifest(host.manifest_dict())
    lines, before = len(host.log()), host.docker.containers["sdv-ota-app"]
    assert ota.lite.main(["run", "--once"] + base._unit_args(host, "pc")[2:], docker=host.docker) == ota.lite.EXIT_STATE == 3
    faults = [e for e in host.log()[lines:] if e["event"] == "state-fault"]
    assert [e["file"] for e in faults] == [name] and "then unit start" in faults[0]["todo"]
    assert "put the file right" in capsys.readouterr().err
    assert (host.state / name).read_text() == text and host.docker.containers["sdv-ota-app"] is before


def test_3_the_guests_unit_does_not_come_back_after_those_two_either():
    unit = (base.OTA_DIR.parent / "yocto/meta-sdv/recipes-sdv/sdv-ota/files/sdv-ota.service").read_text(encoding="utf-8")
    assert "\nRestart=on-failure\n" in unit and "\nRestartPreventExitStatus=2 3\n" in unit


def test_3_a_log_that_is_a_link_is_an_argument_refused(ota, host, capsys):  # noqa: F811
    (host.state / "ota-lite.jsonl").symlink_to(host.base / "elsewhere")
    host.write_manifest(host.manifest_dict())
    a = [w for w in base._unit_args(host, "pc")[2:]]
    assert ota.lite.main(["run", "--once"] + a, docker=host.docker) == 2
    assert "not a regular file" in capsys.readouterr().err and not (host.base / "elsewhere").exists()


# --- 4: beside a reconcile ------------------------------------------------------------------------------------------------------

def test_4_a_reconcile_during_a_switchs_health_check_ends_busy(rh):  # noqa: F811
    _v4_then_v5(rh)
    real, other = rh.h.clock.sleep, []  # type: ignore[var-annotated]

    def sleep(s: float) -> None:
        real(s)
        if not other and _running(rh.h) == [rh.v5.image_id]:
            other.append(rh.updater().reconcile())
    rh.h.clock.sleep = sleep
    u = rh.updater()
    assert u.poll_once() == "applied"
    rh.h.clock.sleep = real
    assert other == ["busy"] and rh.h.started().count(rh.v5.image_id) == 1
    _whole(rh)


def test_4_a_record_beside_a_reconcile_waits_and_then_sees_what_it_did(ota, rh):  # noqa: F811
    _v4_then_v5(rh)
    u = rh.updater()
    fd = ota.lite.take_reconcile_lock(rh.h.state)
    assert _polls(rh, u, 5) == [] and _running(rh.h) == [rh.v4.image_id]
    assert len([e for e in rh.h.log() if e["event"] == "record-waits"]) == 1
    st = json.loads((rh.h.state / "state.json").read_text())
    st["starts"] = [u.wall()] * 12                                       # the other process's starts count
    (rh.h.state / "state.json").write_text(json.dumps(st))
    os.close(fd)
    assert _polls(rh, u, 1) == ["refused"] and base.refusals(rh.h)[-1][0] == "bounds"


# --- 5: a marked measurement ------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("name", ["docker run", "docker rm"])
def test_5_a_cut_switch_under_a_marked_measurement_is_finished_when_the_marker_goes(ota, rh, name):  # noqa: F811
    _v4_then_v5(rh)
    _cut_at(ota, rh, name, 0, "before", rh.updater())
    _power_cut(rh.h)
    rh.measurement.write_bytes(b"")
    u = rh.updater()
    assert u.run_start() == "measurement"
    rh.put(rh.v6, seq=3, compat={"l4t": "R1.0.0"})                          # a record refused meanwhile, its sequence spent
    rh.h.spool(rh.v6.image_id)
    assert _polls(rh, u, 20) == ["refused"] and _running(rh.h) == []
    rh.measurement.unlink()
    _polls(rh, u, 2)
    assert _running(rh.h) == [rh.v5.image_id] and rh.h.status() == {"image_id": rh.v5.image_id, "scenario": None, "result": "applied"}
    assert rh.release_state()["test"] == {"sequence": 2, "image_id": rh.v5.image_id}


def test_5_a_container_that_could_not_be_removed_is_tried_again(rh):  # noqa: F811
    _v4_then_v5(rh)
    rel._cut(rh.h)
    u = rh.updater()
    real = u._stop_old
    u._stop_old = lambda: False
    assert u.run_start() == "stuck"
    u._stop_old = real
    rh.h.spool(rh.v4.image_id)
    (rh.h.state / "processed").write_text("sha256:" + __import__("hashlib").sha256((rh.h.spool_dir / "desired.json").read_bytes()).hexdigest())
    _polls(rh, u, 700)
    assert _running(rh.h) == [rh.v4.image_id]


# --- 6: statements of other images --------------------------------------------------------------------------------------------------

def test_6_a_host_that_was_off_for_a_release_takes_the_next_one(rh):  # noqa: F811
    rel._ecr(rh, ("release",))
    for seq, img in ((1, rh.v4), (2, rh.v5), (3, rh.v6)):
        rel._push(rh, img, seq, False, "rel-%04d" % seq)
    assert rh.apply(rh.v4) == "applied"
    assert rh.apply(rh.v6) == "applied" and _running(rh.h) == [rh.v6.image_id]
    assert rh.release_state()["release"] == {"sequence": 3, "image_id": rh.v6.image_id} and rel._spent_of(rh, "release") == 3
    assert rh.apply(rh.v5) == "refused"                                     # stepped over: a way back is a newer statement
    rel._push(rh, rh.v5, 4, False, "rel-0004")
    (rh.h.state / "processed").unlink()                                     # reprocess
    assert rh.apply(rh.v5) == "applied"


def test_6_a_record_that_comes_before_its_statement_takes_no_others(rh):  # noqa: F811
    rel._ecr(rh, ("release",))
    rel._push(rh, rh.v5, 1, False, "rel-0001")
    assert rh.apply(rh.v6) == "refused" and rel._spent_of(rh, "release") is None
    assert rh.apply(rh.v5) == "applied"


@pytest.mark.parametrize("bad", ["key", "sequence", "kind"])
def test_6_only_a_statement_that_verifies_and_fits_its_tag_is_stepped_over(rh, bad):  # noqa: F811
    rel._ecr(rh, ("release",))
    rel._push(rh, rh.v5, 7 if bad == "sequence" else 1, bad == "kind", "rel-0001", key=rh.other_key if bad == "key" else None)
    rel._push(rh, rh.v6, 2, False, "rel-0002")
    assert rh.apply(rh.v6) == "refused" and rel._statement_pulls(rh) == [rel._tag_ref("rel-0001")]
    assert rel._spent_of(rh, "release") is None and rh.pulled_app() == []


def _far(rh: Any, monkeypatch: Any, ota: Any) -> None:  # noqa: F811
    """Two looked at in one poll; v5 named by 1 to 4 (2 expired), v6 by 5."""
    monkeypatch.setattr(ota.lite, "STATEMENT_LOOKUPS", 2)
    rel._ecr(rh, ("release",))
    for seq in range(1, 5):
        rel._push(rh, rh.v5, seq, False, "rel-%04d" % seq, not_after="2001-01-01T00:00:00Z" if seq == 2 else "2099-12-31T00:00:00Z")
    rel._push(rh, rh.v6, 5, False, "rel-0005")


@pytest.mark.parametrize("stop", [None, "kill", "power-cut"])
def test_6_a_host_far_behind_goes_on_at_the_next_poll(ota, rh, monkeypatch, stop):  # noqa: F811
    _far(rh, monkeypatch, ota)
    rh.h.spool(rh.v6.image_id)
    u = rh.updater()
    assert u.run_poll() is None and len(rel._statement_pulls(rh)) == 2 and rel._spent_of(rh, "release") is None
    assert json.loads((rh.h.state / "record.json").read_text())["looked"] == {"kind": "release", "sequence": 2}
    if stop is not None:
        if stop == "power-cut":
            _power_cut(rh.h)
            (rh.h.spool_dir / "desired.json").unlink()
        u = rh.updater()
        u.run_start()
        assert rh.h.status_bytes() is None                                  # not answered yet
    assert u.run_poll() is None and rel._spent_of(rh, "release") is None
    assert u.run_poll() == "applied" and rel._spent_of(rh, "release") == 5 and _running(rh.h) == [rh.v6.image_id]
    assert [r.rsplit(":", 1)[1] for r in rel._statement_pulls(rh)] == ["rel-%04d" % n for n in range(1, 6)]
    assert not (rh.h.state / "record.json").exists() and _polls(rh, u, 3) == []


def test_6_a_stop_in_the_act_after_a_long_lookup_is_answered_and_not_looked_up_again(ota, rh, monkeypatch):  # noqa: F811
    _far(rh, monkeypatch, ota)
    rh.h.spool(rh.v6.image_id)
    u = rh.updater()
    assert _polls(rh, u, 2) == []
    real = rh.h.docker.call

    def call(args: Any, *a: Any, **k: Any) -> Any:
        if args[0] == "pull" and "releases:" not in args[-1]:
            raise Cut()
        return real(args, *a, **k)
    monkeypatch.setattr(rh.h.docker, "call", call)
    with pytest.raises(Cut):
        u.run_poll()
    monkeypatch.setattr(rh.h.docker, "call", real)
    u = rh.updater()
    u.run_start()
    assert base.refusals(rh.h)[-1][0] == "cut" and _polls(rh, u, 4) == [] and not (rh.h.state / "record.json").exists()


def test_6_a_record_whose_image_no_statement_names_costs_no_pending_release(ota, rh, monkeypatch):  # noqa: F811
    _far(rh, monkeypatch, ota)
    rh.h.spool(rh.v4.image_id)
    u = rh.updater()
    assert _polls(rh, u, 4) == ["refused"] and rel._spent_of(rh, "release") is None
    assert rh.h.status()["result"] == "refused"
    assert rh.apply(rh.v5) == "applied" and rh.release_state()["release"] == {"sequence": 1, "image_id": rh.v5.image_id}


def test_6_a_new_record_takes_the_place_of_one_still_looked_up(ota, rh, monkeypatch):  # noqa: F811
    _far(rh, monkeypatch, ota)
    rh.h.spool(rh.v6.image_id)
    u = rh.updater()
    assert u.run_poll() is None
    rh.h.spool(rh.v5.image_id)
    assert _polls(rh, u, 3) == ["applied"] and _running(rh.h) == [rh.v5.image_id] and rel._spent_of(rh, "release") == 1


# --- 7: a replaced key ------------------------------------------------------------------------------------------------------------------

def _signer() -> Any:
    name = "sdv_cuts_sign_release"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, str(base.OTA_DIR / "sign_release.py"))
        assert spec is not None and spec.loader is not None
        sys.modules[name] = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(sys.modules[name])
    return sys.modules[name]


def test_7_a_replaced_test_key_reaches_the_board_and_an_old_statement_left_in_the_way_is_passed_by_the_directory(ota, rh, tmp_path):  # noqa: F811
    """README, Changing a key: the board installed 1, the old key's 2 was pushed and never taken. The new key's first statement
    is 3, by the directory; from 4 on the registry again. The old key's statements are taken no more."""
    rel._ecr(rh)
    rel._push(rh, rh.v4, 1, True, "test-0001")
    rel._push(rh, rh.v5, 2, True, "test-0002")
    assert rh.apply(rh.v4) == "applied"
    sr, now = _signer(), datetime.datetime.now(datetime.timezone.utc)
    ledger = tmp_path / "new-key.jsonl"
    os.chmod(str(rh.other_key), 0o600)

    def sign(img: Any, seq: int, **kw: Any) -> List[bytes]:
        out = tmp_path / ("out%d" % seq)
        out.mkdir()
        st = tmp_path / ("st%d.json" % seq)
        st.write_bytes(ota.release.canonical(rh.statement(img, seq=seq)))
        return [p.read_bytes() for p in sr.sign(st, None, rh.other_key, ledger, out, now, test=True, release_pub=rh.rel_pub, **kw)]

    def manifest(statements: Optional[Dict[str, str]]) -> None:
        sec = rh.section()
        del sec["release_key"]
        sec["statements"] = statements or {"via": "ecr"}
        sec["test_key"] = {"pub": str(rh.other_pub), "pin": rh.pins["other"]}
        rh.write(section=sec)
    third = sign(rh.v6, 3, continue_from=2)
    manifest(None)
    assert rh.apply(rh.v6) == "refused"                                     # the old key's test-0002 stands in the way
    manifest(rh.section()["statements"])
    for ext, data in zip((".json", ".sig"), third):
        (rh.sdir / (rh.v6.image_id.split(":")[1] + ext)).write_bytes(data)
    assert rh.apply(rh.v5) == "refused"
    assert rh.apply(rh.v6) == "applied" and rh.release_state()["test"]["sequence"] == 3
    manifest(None)
    data, sig = sign(rh.v5, 4)
    rh.h.docker.pullable[rel._tag_ref("test-0004")] = rel.statement_image({"statement.json": data, "statement.sig": sig})
    assert rh.apply(rh.v5) == "applied" and rh.release_state()["test"]["sequence"] == 4


def test_the_unit_properties_are_ones_systemd_run_takes():
    """systemd-analyze reads them in a unit file: a name it does not know is said on stderr."""
    import shutil
    import tempfile
    if shutil.which("systemd-analyze") is None:
        pytest.skip("no systemd-analyze")
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "x.service"
        p.write_text("[Service]\nType=exec\nExecStart=/bin/true\nRestart=on-failure\nRestartSec=5\nRestartPreventExitStatus=2 3\n")
        done = subprocess.run(["systemd-analyze", "verify", str(p)], capture_output=True, text=True, timeout=60)
    assert "x.service" not in done.stderr, done.stderr
