"""The cockpit agent's word on whether the car stands (sdv/aaos/car_motion.py), on fakes: no Docker, no databroker.

Tested: which lines of the tap count (fresh by the databroker's stamp, not a stream's first values); that no value, an old one or a dead
container is never a standstill; the container's line, its restart, its end with the agent, and one left by a killed agent. Not here: a
real databroker or container, and any timing.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "sdv" / "aaos"))
import car_motion as cm  # noqa: E402
import cockpit_rule as cr  # noqa: E402
import vhal_launch as vl  # noqa: E402

WALL, MONO = 1_765_000_000.0, 5000.0


class Host:
    def __init__(self) -> None:
        self.t = 0.0
        self.step = 0.0          # of the wall clock

    def values(self) -> "cm.Values":
        return cm.Values(lambda: MONO + self.t, lambda: WALL + self.t + self.step)


def line(path: str, value: Any, ts: Any, **more: Any) -> str:
    return json.dumps(dict({"event": "value", "initial": False, "path": path, "ts": ts, "value": value}, **more))


def fed(host: Host, speed: Any = 0.0, gear: Any = 1, age: float = 0.0, **more: Any) -> "cm.Values":
    v = host.values()
    v.line(line(cm.GEAR, gear, WALL + host.t - age, **more))
    v.line(line(cm.SPEED, speed, WALL + host.t - age, **more))
    return v


def test_the_age_is_the_updaters() -> None:
    text = (REPO / "sdv" / "ota" / "ota_kuksa.py").read_text(encoding="utf-8")
    table = text[text.index("MAX_AGE_S"):]
    for path in (cm.SPEED, cm.GEAR):
        assert '"%s": %s' % (path, cm.FRESH_S) in table


@pytest.mark.parametrize("gear", [0, 1, -1, 9])
def test_a_fresh_speed_of_0_and_a_known_gear_stand_until_the_older_is_too_old(gear: int) -> None:
    host = Host()
    v = fed(host, gear=gear, age=0.25)
    assert v.word() == (cr.STANDS, (MONO + 0.75) * 1000)
    host.t = 0.74
    assert v.word()[0] == cr.STANDS
    host.t = 0.76
    assert v.word()[0] == cr.UNKNOWN


def test_a_moving_car_moves_and_one_whose_feed_dies_is_not_known_and_never_stands() -> None:
    host = Host()
    v = fed(host, speed=30.0)
    assert v.word()[0] == cr.MOVES
    for _ in range(100):
        host.t += 0.5
        assert v.word()[0] in ((cr.MOVES, cr.UNKNOWN) if host.t <= 1 else (cr.UNKNOWN,))


@pytest.mark.parametrize("speed, gear", [(0.0, 10), (0.0, True), (0.0, None), (0.0, 1.0), (None, 1), ("0", 1), (False, 1)])
def test_an_odd_value_is_no_standstill(speed: Any, gear: Any) -> None:
    assert fed(Host(), speed=speed, gear=gear).word()[0] == cr.UNKNOWN


@pytest.mark.parametrize("more", [{"initial": True}, {"initial": None}, {"event": "stop"}, {"ts": None}, {"ts": "1"}, {"ts": True},
                                  {"ts": WALL - 1.01}, {"ts": WALL + 0.01}])
def test_a_value_with_no_fresh_stamp_or_from_before_the_stream_does_not_count(more: Dict[str, Any]) -> None:
    v = Host().values()
    for path, value in ((cm.SPEED, 0.0), (cm.GEAR, 1)):
        v.line(json.dumps({**json.loads(line(path, value, WALL)), **more}))
    assert v.word()[0] == cr.UNKNOWN


def test_a_line_that_is_no_value_changes_nothing() -> None:
    v = fed(Host())
    for text in ("", "{", "[]", "1", "[" * 100_000, line("Vehicle.Chassis.Axle.Row1.SteeringAngle", 5, WALL), '{"event":"stream-ended"}'):
        v.line(text)
    assert v.word()[0] == cr.STANDS


def test_a_step_of_the_wall_clock_after_the_receipt_keeps_no_value_fresh() -> None:
    host = Host()
    v = fed(host)
    host.step, host.t = -3600.0, 1.01
    assert v.word()[0] == cr.UNKNOWN


# --- the container ----------------------------------------------------------------------------------------------------

class Proc:
    """docker run's client: the lines it is given, then it ends, or stays until it is stopped."""

    def __init__(self, lines: List[str], stays: bool) -> None:
        self.ended = threading.Event()
        self.calls: List[str] = []
        self.stdout = self._out(lines, stays)

    def _out(self, lines: List[str], stays: bool) -> Any:
        yield from lines
        if stays:
            self.ended.wait(30)
        self.ended.set()

    def poll(self) -> Optional[int]:
        return 0 if self.ended.is_set() else None

    def terminate(self) -> None:
        self.calls.append("terminate")
        self.ended.set()

    def wait(self, timeout: Optional[float] = None) -> int:
        assert self.ended.wait(timeout)
        return 0


def until(what: Any) -> None:
    end = time.monotonic() + 20
    while not what():
        assert time.monotonic() < end
        time.sleep(0.01)


class Docker:
    def __init__(self) -> None:
        self.calls: List[List[str]] = []
        self.left: List[str] = []          # what `docker ps` for the label answers

    def __call__(self, argv: Any, _timeout: float) -> Tuple[int, str]:
        self.calls.append(list(argv))
        return 0, "\n".join(self.left) if argv[1] == "ps" and "-q" not in argv else ""


def keeper(docker: Docker, procs: List[Any], logs: List[str], **kw: Any) -> "cm.CarMotion":
    def popen(_argv: List[str], **_kw: Any) -> Any:
        got = procs.pop(0)
        if isinstance(got, Exception):
            raise got
        return got
    return cm.CarMotion(logs.append, "docker", run=docker, popen=popen, line_for=kw.pop("line_for", lambda _r, _d, _n: ["docker", "run"]), **kw)


def test_the_container_is_started_again_when_it_ends_and_goes_with_the_agent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cm, "RETRY_S", 0.01)
    now = time.time()
    last = Proc([line(cm.GEAR, 1, now), line(cm.SPEED, 0, now)], True)
    docker, logs = Docker(), []          # type: Docker, List[str]
    m = keeper(docker, [OSError(2, "x"), Proc([], False), last], logs, wall=lambda: now)          # its own end is not told
    assert m.word()[0] == cr.UNKNOWN
    m.start()
    until(lambda: m.word()[0] == cr.STANDS)
    m.stop()
    m._thread.join(20)
    assert not m._thread.is_alive() and last.calls == ["terminate"]
    assert docker.calls[-1][1:4] == ["ps", "-a", "-q"] and docker.calls[-1][-1] == "label=%s=%s" % (cm.LABEL, m._nonce)
    assert len(logs) == 2 and all("whether the car stands is not known" in x for x in logs)


def test_an_agent_with_no_docker_goes_on_and_knows_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cm, "RETRY_S", 0.01)
    tries: List[int] = []

    def refuse(*_a: Any) -> List[str]:
        tries.append(1)
        raise vl.LaunchRefused("no image")
    logs: List[str] = []
    m = keeper(Docker(), [], logs, line_for=refuse)
    m.start()
    until(lambda: len(tries) > 3)
    m.stop()
    m._thread.join(20)
    assert m.word()[0] == cr.UNKNOWN and len(logs) == 1 and "no image" in logs[0]


def test_only_a_container_whose_agent_has_ended_is_removed(monkeypatch: pytest.MonkeyPatch) -> None:
    docker = Docker()
    gone, lives, other = "a" * 64, "b" * 64, "c" * 64
    docker.left = [gone + " gone", lives + " lives", other]
    monkeypatch.setattr(vl, "launcher_gone", lambda word, _proc: word == "gone")
    keeper(docker, [], [])._clear_left()
    assert [c[1:] for c in docker.calls[1:]] == [["stop", "-t", str(vl.DOCKER_STOP_S), gone], ["rm", "-f", gone]]


@pytest.mark.skipif(os.name != "posix", reason="the host user's ids")
@pytest.mark.parametrize("machine", ["x86_64", "aarch64"])
def test_the_containers_line_is_the_bridges_under_a_name_and_a_label_of_its_own(monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                                                                                machine: str) -> None:
    image = "sha256:" + "d" * 64
    monkeypatch.setattr(cm.platform, "machine", lambda: machine)
    monkeypatch.setattr(vl, "recorder_id", lambda *_a: image)
    monkeypatch.setenv("SDV_CONTAINER_CPUSET", "3,5")
    for name in ("aaos-tap/token", "aaos-tap/broker.pem", "bin/token_run.py"):
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_text("x", encoding="ascii")
    monkeypatch.setenv("SDV_VSS_AUTH", str(tmp_path))
    argv = cm.container(lambda *_a: (0, ""), "docker", "0" * 16)
    want = image
    if machine == "aarch64":
        import vhal_orin
        want = vhal_orin.recorder_arm64_id()
    tap = vl.tap_argv("docker", want, os.getuid(), os.getgid(), 55555, str(vl.TAP_FILE), "0" * 16, str(tmp_path), vl.launcher_word())
    assert "--cpuset-cpus" in argv if machine == "aarch64" else "--cpuset-cpus" not in argv
    if machine == "aarch64":
        i = argv.index("--cpuset-cpus")
        assert argv.pop(i) and argv.pop(i) == "3,5"
    assert argv == [w.replace(vl.TAP_NAME, cm.NAME).replace(vl.TAP_LABEL + "=", cm.LABEL + "=") for w in tap]
    assert vl.TAP_LABEL not in " ".join(argv) and "--read-only" in argv and "token" not in "".join(a for a in argv if a.startswith("--label"))


def test_a_client_that_does_not_end_is_killed(monkeypatch: pytest.MonkeyPatch) -> None:
    class Stuck(Proc):
        def terminate(self) -> None:
            self.calls.append("terminate")

        def wait(self, timeout: Optional[float] = None) -> int:
            if timeout is not None:
                raise subprocess.TimeoutExpired("docker", timeout)
            return super().wait()

        def kill(self) -> None:
            self.calls.append("kill")
            self.ended.set()
    p = Stuck([], True)
    m = keeper(Docker(), [p], [])
    m.start()
    until(lambda: m._proc is not None)
    m.stop()
    m._thread.join(20)
    assert p.calls == ["terminate", "kill"]
