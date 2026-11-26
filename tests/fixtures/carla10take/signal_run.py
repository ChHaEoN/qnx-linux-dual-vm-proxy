"""signal_run.py -- runs follow10.py's take or npc10.py's place in this process against fake_carla10_take.py, and sends this
process a signal from inside the fake project client's tick K, as `docker stop` (SIGTERM) or a Ctrl-C (SIGINT) reaches the
tool in its container (the take side's tests, tests/test_sdv_carla10_take.py; SDV Phase 9's CARLA 1.0 switch).

    python3 -B signal_run.py follow|npc TERM|INT K DIR

The take goes to DIR/NAME, the NPC's lines to DIR/npc.jsonl. The exit code is the tool's, or the signal's when it kills the
process. No CARLA, network or Docker is used.
"""
import importlib.util
import os
import signal
import sys
import types
from pathlib import Path
from typing import Any, List

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
NAME = "20261119-carla10-7"
SIGNALS = {"TERM": signal.SIGTERM, "INT": signal.SIGINT}
# The test file's CONTRACT, held equal to it there.
CONTRACT = types.SimpleNamespace(
    CARLA_STEP_MS=50, FEEDER_PACING_INTERVAL_MS=50, FEEDER_REPEAT_CAP_MS=70, RULE26_DBC_MESSAGE="SliceDynamics",
    SLOT_DBC_MESSAGES=("SliceDynamics", "SliceDynamics", "SliceDynamics", "SliceDynamics", "SliceGear"),
    DBC_PERIOD_MS={"SliceDynamics": 20, "SliceGear": 50})


def _load(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, str(path))
    assert spec is not None and spec.loader is not None, path
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def main(argv: List[str]) -> int:
    tool, sig, k, out = argv[0], SIGNALS[argv[1]], int(argv[2]), Path(argv[3])
    # Python's own Ctrl-C handler, as the tool's container process has it: Python sets it at startup only when SIGINT did not
    # come in ignored, and a shell's background job (a sharded test run) starts with SIGINT ignored.
    signal.signal(signal.SIGINT, signal.default_int_handler)
    fake = _load("fake_carla10_take", HERE / "fake_carla10_take.py")

    def at_k(sim: Any, n: int) -> None:
        if n == k:
            os.kill(os.getpid(), sig)
    carla = fake.make(on_frame=at_k)
    if tool == "follow":
        follow = _load("signal_run_follow10", REPO / "sdv" / "carla10" / "follow10.py")
        return int(follow.main(["take", "--name", NAME], carla=carla, take_root=out, linux=True, listeners=lambda: [],
                               clock_ns=carla.clock, sleep=carla.clock.sleep, contract=CONTRACT))
    npc = _load("signal_run_npc10", REPO / "sdv" / "carla10" / "npc10.py")
    return int(npc.main(["place", "--spawn", "5", "--out", str(out / "npc.jsonl")], carla=carla, clock=carla.clock.seconds,
                        sleep=carla.clock.sleep))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
