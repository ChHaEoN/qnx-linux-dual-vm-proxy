"""test_sdv_connector_fuzz.py -- a bounded part of sdv/fuzz/py_connector.py's random runs, and that they can fail.

The runs are made from fixed numbers, so each test run plays the same ones; the clock and the far end are the connector's own
stand-ins. The databroker's stream is read here through the real KuksaSource, without its thread.

Does not demonstrate: the service, the SDK, gRPC or a real databroker, or that other numbers find nothing.
"""
from __future__ import annotations

import importlib.util
import random
import sys
import time
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any, Iterator

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def fuzz() -> Iterator[ModuleType]:
    """The tool with modules of its own: several directories of sdv/ have a module of one of these names."""
    names = {p.stem for d in ("ota", "aaos", "connector") for p in (ROOT / "sdv" / d).glob("*.py")}
    kept, path = {n: sys.modules.pop(n) for n in names if n in sys.modules}, list(sys.path)
    spec = importlib.util.spec_from_file_location("sdv_fuzz_py_connector", ROOT / "sdv" / "fuzz" / "py_connector.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    try:
        spec.loader.exec_module(mod)
        yield mod
    finally:
        for n in names | {spec.name}:
            sys.modules.pop(n, None)
        sys.modules.update(kept)
        sys.path[:] = path


@pytest.mark.parametrize("first", range(0, 80, 20))
def test_random_runs_break_no_rule(fuzz: ModuleType, tmp_path: Path, first: int) -> None:
    for number in range(first, first + 20):
        assert fuzz.fault(fuzz.make(number), tmp_path) is None, "python3 sdv/fuzz/py_connector.py --runs 1 --seed %d" % number


def _found(fuzz: ModuleType, tmp_path: Path, runs: int = 12) -> set:
    return {why for why in (fuzz.fault(fuzz.make(n), tmp_path) for n in range(runs)) if why is not None}


def test_the_runs_find_a_limiter_without_its_cap(fuzz: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys.modules[fuzz.connector.Limiter.__module__].limits, "SHADOW_MAX_PER_WINDOW", 13)
    monkeypatch.setattr(fuzz, "limits", SimpleNamespace(**dict(vars(fuzz.limits), SHADOW_MAX_PER_WINDOW=10)))
    assert "more shadow publishes than the window takes" in _found(fuzz, tmp_path, 40)


def test_the_runs_find_a_value_that_goes_into_the_log(fuzz: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    handle = fuzz.connector.Connector._handle

    def talks(self: Any, topic: str, payload: Any, now: float) -> None:
        self._log("message", topic=topic)
        handle(self, topic, payload, now)

    monkeypatch.setattr(fuzz.connector.Connector, "_handle", talks)
    assert _found(fuzz, tmp_path) == {"the log holds a name, a topic or a value"}


def test_the_runs_find_a_message_that_ends_the_loop(fuzz: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fuzz.connector.config, "parse", lambda payload: __import__("json").loads(payload))
    assert any(" at " in why for why in _found(fuzz, tmp_path))


def test_the_databroker_s_odd_answers_end_no_stream_reader(fuzz: ModuleType) -> None:
    """Random answers through KuksaSource's reading loop: it reads on, keeps no path that was not asked for, and a good
    answer after them is taken."""
    rng, path = random.Random(7), fuzz.PATHS[0]

    def point(value: Any) -> Any:
        now = time.time_ns()
        return SimpleNamespace(value=SimpleNamespace(ListFields=lambda: [(SimpleNamespace(name="v"), value)], v=value),
                               HasField=lambda name: True, timestamp=SimpleNamespace(seconds=now // 10**9, nanos=now % 10**9))

    odd = [None, SimpleNamespace(), SimpleNamespace(entries=None), SimpleNamespace(entries={path: None}), SimpleNamespace(entries={path: 5}),
           SimpleNamespace(entries={path: SimpleNamespace(value=SimpleNamespace(ListFields=lambda: [(None, 1)]))}),
           SimpleNamespace(entries={None: point(1), fuzz.CANARY: point(2)}), SimpleNamespace(entries={path: point(float("nan"))}),
           SimpleNamespace(entries={path: SimpleNamespace(value=point(3).value, HasField=lambda name: True, timestamp=None)})]
    good = SimpleNamespace(entries={path: point(7.5)})
    calls = [[rng.choice(odd) for _ in range(rng.randrange(1, 4))] for _ in range(60)] + [[good]]
    seen = []

    class Call(list):
        def __iter__(self) -> Iterator[Any]:
            for response in list.__iter__(self):
                yield response
                seen.append(src.latest())
                if response is good:
                    src._generation += 1          # as another subscription ends this one

        def cancel(self) -> None:
            pass

    src = fuzz.source.KuksaSource(SimpleNamespace(open=lambda paths, buffer: Call(calls.pop(0))), sleep=lambda s: None)
    src._generation, src._want = 1, frozenset((path,))
    src._pump(1, (path,))
    assert not calls and seen[-1] == {path: 7.5} and all(set(got) <= {path} for got in seen)
    assert src.counters["failed"] > 0 and src.counters["opened"] == 61
