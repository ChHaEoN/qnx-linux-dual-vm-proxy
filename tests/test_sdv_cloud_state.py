"""twinctl's state file under two runs, a cut run and a power cut (sdv/cloud/twinctl.py, class State, settle_update, settle_config).

No AWS call and no stand-in for the CLI: State is used in this process, and a settle gets a hand-written read. Values are a test's own.
"""
import contextlib
import importlib.util
import json
import os
import subprocess
import sys
import types
from pathlib import Path
from typing import Any, Dict, Iterator, List

import pytest

REPO = Path(__file__).resolve().parents[1]


def _load() -> Any:
    spec = importlib.util.spec_from_file_location("twinctl_state_under_test", REPO / "sdv" / "cloud" / "twinctl.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


TW = _load()
OLD, NEW = "a" * 64, "b" * 64


def on_disk(d: Path) -> Dict[str, Any]:
    return json.loads((d / "state.json").read_text(encoding="utf-8"))


def started(d: Path) -> Any:
    s = TW.State(d)
    s.record("dry-trip", status="done")
    s.record("stream", status="created")
    return s


# ------------------------------------------------------------------------------------------------- two runs

def test_a_long_run_keeps_the_records_and_facts_another_run_wrote_meanwhile(tmp_path: Path) -> None:
    started(tmp_path)
    push, trip = TW.State(tmp_path), TW.State(tmp_path)
    push.data.setdefault("pushes", {})["app@1"] = record = {"status": "sending"}
    push.save()
    trip.record("dry-trip", status="stale")
    trip.learn(certificate_id=NEW)
    trip.data.setdefault("pushes", {})["app@2"] = {"status": "sending"}
    trip.drop("stream")
    trip.save()
    record.update(status="pushed")                                  # the caller's own object is still the state's after a merge
    push.save()
    got = on_disk(tmp_path)
    assert got["steps"]["dry-trip"]["status"] == "stale" and "stream" not in got["steps"]
    assert got["facts"] == {"certificate_id": NEW}
    assert got["pushes"] == {"app@1": {"status": "pushed"}, "app@2": {"status": "sending"}}
    assert push.status("dry-trip") == "stale" and push.fact("certificate_id") == NEW            # and the long run knows them from here on


def test_records_two_runs_add_to_one_list_all_stay(tmp_path: Path) -> None:
    first = started(tmp_path)
    first.data["select"] = [{"n": 0}]
    first.save()
    a, b = TW.State(tmp_path), TW.State(tmp_path)
    mine = {"n": 1, "status": "sending"}
    a.data["select"].append(mine)
    a.save()
    b.data["select"].append({"n": 2})
    b.save()
    mine["status"] = "sent"
    a.save()
    assert sorted(on_disk(tmp_path)["select"], key=lambda e: e["n"]) == [{"n": 0}, {"n": 1, "status": "sent"}, {"n": 2}]


@pytest.mark.parametrize("status", ["creating", "updating", "deleting"])
def test_a_step_another_run_changed_is_refused_before_its_first_call(tmp_path: Path, status: str) -> None:
    started(tmp_path)
    a, b = TW.State(tmp_path), TW.State(tmp_path)
    b.record("stream", status=status)
    before = on_disk(tmp_path)
    with pytest.raises(TW.TwinError) as e:
        a.record("stream", status=status)
    assert e.value.name == "state-busy" and on_disk(tmp_path) == before
    a.record("thing", status="creating")                            # another step is not held up
    assert set(on_disk(tmp_path)["steps"]) == {"dry-trip", "stream", "thing"}


def test_a_held_lock_delays_a_write_and_never_refuses_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    s = started(tmp_path)
    monkeypatch.setattr(TW, "STATE_LOCK_S", 0.1)
    with TW.state_lock(s.path):
        s.record("dry-trip", status="stale")
    assert on_disk(tmp_path)["steps"]["dry-trip"]["status"] == "stale"


def test_a_trips_stale_wins_over_the_done_of_a_dry_trip_that_ran_beside_it(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    started(tmp_path)
    dry, trip = TW.State(tmp_path), TW.State(tmp_path)
    trip.record("dry-trip", status="stale", stale_for="trip")
    dry.record("dry-trip", status="done", render="r")
    entry = on_disk(tmp_path)["steps"]["dry-trip"]
    assert entry["status"] == "stale" == dry.status("dry-trip") and entry["stale_for"] == "trip" and "render" not in entry
    assert "another run took this step's record back" in capsys.readouterr().err
    dry.record("dry-trip", status="done")                           # run again with that known: it counts
    assert on_disk(tmp_path)["steps"]["dry-trip"]["status"] == "done"


def failed_trip(state: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(TW, "take_back", lambda *a: None)
    TW.trip_failed(types.SimpleNamespace(state=state))


def test_a_failed_trip_takes_back_a_dry_trip_that_ended_while_the_trip_ran(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    TW.State(tmp_path).record("dry-trip", status="stale")
    trip = TW.State(tmp_path)
    TW.State(tmp_path).record("dry-trip", status="done")
    failed_trip(trip, monkeypatch)
    assert on_disk(tmp_path)["steps"]["dry-trip"]["status"] == "stale"


def test_a_failed_trip_whose_record_cannot_be_written_says_so_and_goes_on(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                         capsys: pytest.CaptureFixture) -> None:
    trip = started(tmp_path)

    def refused(*_a: Any, **_k: Any) -> None:
        raise PermissionError("planted")
    monkeypatch.setattr(TW, "write_atomic", refused)
    failed_trip(trip, monkeypatch)
    assert "could not be taken back (PermissionError)" in capsys.readouterr().err


def test_the_check_for_another_runs_change_and_the_write_are_under_one_lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    s = started(tmp_path)
    seen: List[str] = []
    lock, read, write = TW.state_lock, TW.State.on_disk, TW.write_atomic

    @contextlib.contextmanager
    def noted_lock(path: Path) -> Iterator[None]:
        seen.append("lock")
        with lock(path):
            yield
        seen.append("unlock")

    def noted_read(self: Any) -> Any:
        seen.append("read")
        return read(self)

    def noted_write(path: Path, *a: Any, **k: Any) -> None:
        seen.append("write")
        write(path, *a, **k)
    monkeypatch.setattr(TW, "state_lock", noted_lock)
    monkeypatch.setattr(TW.State, "on_disk", noted_read)
    monkeypatch.setattr(TW, "write_atomic", noted_write)
    s.record("stream", status="deleting")
    assert seen[0] == "lock" and seen[-1] == "unlock" and seen.count("lock") == 1 and "read" in seen and "write" in seen


def test_a_rename_that_is_refused_while_a_reader_has_the_file_is_tried_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    s = started(tmp_path)
    replace, left = os.replace, [3]

    def busy(a: str, b: str) -> None:
        if left[0]:
            left[0] -= 1
            raise PermissionError("planted")
        replace(a, b)
    monkeypatch.setattr(os, "replace", busy)
    s.record("dry-trip", status="stale")
    assert left == [0] and on_disk(tmp_path)["steps"]["dry-trip"]["status"] == "stale"
    monkeypatch.setattr(TW, "RENAME_S", 0.05)
    left[0] = 10 ** 6
    with pytest.raises(PermissionError):                            # and not for ever
        TW.write_atomic(tmp_path / "other", b"x")


def test_every_write_goes_through_beside_a_process_that_keeps_reading(tmp_path: Path) -> None:
    s = started(tmp_path)
    reader = subprocess.Popen([sys.executable, "-c", "import sys\nprint('on', flush=True)\nwhile True:\n    try: open(sys.argv[1], 'rb').read()\n"
                               "    except OSError: pass", str(tmp_path / "state.json")], stdout=subprocess.PIPE)
    try:
        assert reader.stdout is not None and reader.stdout.readline().strip() == b"on"
        for i in range(100):
            s.record("dry-trip", status="done", n=i)
    finally:
        reader.kill()
        reader.communicate()
    assert on_disk(tmp_path)["steps"]["dry-trip"]["n"] == 99


# ------------------------------------------------------------------------------------------------- a power cut

def test_the_state_is_flushed_before_its_rename_and_the_version_before_it_is_kept(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    s = started(tmp_path)
    before = (tmp_path / "state.json").read_bytes()
    order: List[str] = []
    fsync, replace = os.fsync, os.replace

    def noted_fsync(fd: int) -> None:
        order.append("fsync")
        fsync(fd)

    def noted_replace(a: str, b: str) -> None:
        order.append(Path(b).name)
        replace(a, b)
    monkeypatch.setattr(os, "fsync", noted_fsync)
    monkeypatch.setattr(os, "replace", noted_replace)
    s.record("dry-trip", status="stale")
    assert order[-2:] == ["fsync", "state.json"]
    assert (tmp_path / "state.json.bak").read_bytes() == before
    (tmp_path / "state.json").write_bytes(b"")
    with pytest.raises(TW.TwinError) as e:
        TW.State(tmp_path)
    assert e.value.name == "state-unreadable" and "state.json.bak" in e.value.detail


# ------------------------------------------------------------------------------------------------- a settle that is cut

@pytest.mark.parametrize("kind", ["code", "config"])
def test_a_settle_cut_after_any_of_its_writes_settles_again_and_takes_the_runs_back(kind: str, tmp_path: Path,
                                                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    variables = {"K": "v"}
    update = {"from": OLD, "to": NEW, "render": "r", "sent": [0]}
    if kind == "config":
        update.update(kind="config", to=TW.config_hash(45, variables))
    reply = {"Configuration": {"CodeSha256": TW.code_sha256(NEW), "LastUpdateStatus": "Successful", "Timeout": 45,
                               "Environment": {"Variables": variables}}}
    monkeypatch.setattr(TW, "dependents", lambda t, step: [types.SimpleNamespace(id="reattach-policy")])

    def twin(d: Path) -> Any:
        return types.SimpleNamespace(state=TW.State(d), aws=types.SimpleNamespace(read=lambda *a: reply), n=types.SimpleNamespace(function="f"))

    real = TW.State.save
    writes = 0
    while True:                                                     # cut after the first write, after the second, ... until none is cut
        writes += 1
        d = tmp_path / str(writes)
        s = TW.State(d)
        for sid in ("function-status", "dry-trip", "reattach-policy"):
            s.record(sid, status="done")
        s.record("function", status="updating", update=dict(update))
        left = [writes]

        def save(self: Any, left: List[int] = left) -> None:
            if not left[0]:
                raise PermissionError("planted")
            left[0] -= 1
            real(self)
        monkeypatch.setattr(TW.State, "save", save)
        try:
            TW.settle_function(twin(d))
            cut = False
        except PermissionError:
            cut = True
        monkeypatch.setattr(TW.State, "save", real)
        if cut and on_disk(d)["steps"]["function"]["status"] == "updating":
            assert TW.settle_function(twin(d)) == TW.EXIT_OK
        steps = on_disk(d)["steps"]
        assert steps["function"]["status"] == "created" and "update" not in steps["function"], writes
        assert [steps[k]["status"] for k in ("function-status", "dry-trip", "reattach-policy")] == ["stale"] * 3, writes
        if not cut:
            break
    assert writes == 4
