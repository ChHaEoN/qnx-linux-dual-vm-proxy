"""How long the clients of the databroker wait between two tries to reach it (gRPC's own wait grows to two minutes).

A client that began before the databroker, or that lost it, tries again and again; the longest gap between two tries is the time for which
it may stay empty once the databroker answers. The databroker here is a socket that ends every connection at once, so each try is seen.
By itself gRPC passes GAP_S within WATCHED_S; a client with the bound does not. A growing wait has no other effect after ten minutes than
after one, so the length of an outage is not tried here.

Runs in WSL, with a Python that has grpcio and kuksa-client (SDVCPP_GRPC_PYTHON, or ~/sdv-cache/probe-venv); the C++ needs this tree's build. Most C++
programs make a new client after each failure and never had the wait; sdv-ota-pi5 keeps one, and only its channel's bound is read here.

Does not show: a databroker, a value, or any time on a board.
"""
from __future__ import annotations

import os
import re
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_sdv_carstate as tsc  # noqa: E402
from test_sdv_carstate import bi  # noqa: E402,F401

REPO = Path(__file__).resolve().parent.parent
SDV = REPO / "sdv"
WATCHED_S = 14.0          # the default's fifth gap begins before this and is longer than GAP_S
GAP_S = 3.5               # the bound of 2 s, gRPC's jitter of a fifth, a client's own second

SOURCE = "import sys, time; sys.path.insert(0, sys.argv[1]); import source; s = source.KuksaSource(source.GrpcStream(sys.argv[2])); " \
    "s.subscribe(['Vehicle.Speed']); time.sleep(60)"
WRITER = """
import sys, time
sys.path.insert(0, sys.argv[1])
import kuksa_out
k = kuksa_out.KuksaOut("127.0.0.1", int(sys.argv[2].split(":")[1]))
while True:
    try:
        k.publish([("Vehicle.Speed", 1.0, "float")])
    except Exception:
        time.sleep(0.05)
"""


def client(name: str, at: str, py: str) -> List[str]:
    return {"tap": [py, "-B", str(SDV / "aaos" / "vhal_tap.py"), at],
            "connector": [py, "-B", "-c", SOURCE, str(SDV / "connector"), at],
            "writer": [py, "-B", "-c", WRITER, str(SDV / "rosvss"), at],
            "app": [py, "-B", str(SDV / "apps" / "hard-brake-hazard" / "app.py")]}[name]


def longest_gap(argv: List[str], server: socket.socket, env: Dict[str, str]) -> float:
    """The longest time without a try of argv within WATCHED_S."""
    tries: List[float] = []

    def serve() -> None:
        while True:
            try:
                c, _peer = server.accept()
            except OSError:
                return
            tries.append(time.monotonic())
            c.close()
    threading.Thread(target=serve, daemon=True).start()
    p = subprocess.Popen(argv, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        end = time.monotonic() + 30
        while not tries and time.monotonic() < end:
            time.sleep(0.01)
        assert tries, "it never tried"
        time.sleep(WATCHED_S)
        assert p.poll() is None, "it has ended"
    finally:
        p.kill()
        p.wait()
        server.close()
    seen = [*tries, time.monotonic()]
    return max(b - a for a, b in zip(seen, seen[1:]))


@pytest.fixture
def server() -> Any:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen(16)
    yield s
    s.close()


@pytest.fixture(scope="module")
def py() -> str:
    given = os.environ.get("SDVCPP_GRPC_PYTHON")
    for cand in [given] if given else [sys.executable, str(tsc.PROBE_VENV_PY)]:
        if Path(cand).exists() and subprocess.run([cand, "-I", "-c", "import grpc, kuksa_client, kuksa.val.v2.val_pb2"], capture_output=True,
                                                  timeout=120, check=False).returncode == 0:
            return cand
    tsc.skip_or_fail("no Python with grpcio and kuksa-client")
    raise AssertionError


def environ(at: str, tmp: Path) -> Dict[str, str]:
    return dict(os.environ, KUKSA_ADDRESS=at, APP_IMAGE_ID="sha256:" + "a" * 64, HBH_LOG=str(tmp / "app.jsonl"), PYTHONDONTWRITEBYTECODE="1")


@pytest.mark.skipif(sys.platform != "linux", reason="the clients run on Linux")
@pytest.mark.parametrize("name", ["tap", "connector", "writer", "app"])
def test_a_client_tries_again_within_its_bound_however_long_the_databroker_is_away(name: str, server: Any, py: str, tmp_path: Path) -> None:
    at = "127.0.0.1:%d" % server.getsockname()[1]
    assert longest_gap(client(name, at, py), server, environ(at, tmp_path)) < GAP_S


@pytest.mark.skipif(sys.platform != "linux", reason="the clients run on Linux")
def test_a_cpp_program_does_too(server: Any, bi: Any, tmp_path: Path) -> None:  # noqa: F811
    f = Path(tsc.CACHE_ROOT / "amd64" / "sdv-car-state" / bi.sources_sha256("sdv-car-state") / "sdv-car-state")
    if not f.is_file():
        tsc.skip_or_fail("no build of sdv-car-state from this tree")
    (tmp_path / "state").mkdir(mode=0o700)
    at = "127.0.0.1:%d" % server.getsockname()[1]
    assert longest_gap([str(f), "run", "--state-dir", str(tmp_path / "state"), "--databroker", at], server, environ(at, tmp_path)) < GAP_S


def test_every_lasting_client_of_the_databroker_bounds_the_wait_of_its_channel() -> None:
    """By itself gRPC waits up to two minutes between two tries, so after a long outage a reader stays empty as long. A client either
    bounds that wait or opens a channel of its own subchannels anew after each failure. The rest makes one call and ends."""
    once = {"sdv/stack/mock/mock.py", "sdv/cpp/drivestate/drive_clear.cpp",          # the first ends with its stream
            "sdv/apps/vehicle-view/app.py",                                          # a new client, and channel, after each failure
            "sdv/stack/ageclock_probe.py", "sdv/stack/catalogue_probe.py", "sdv/connector/probes/canary_writer.py",
            "sdv/connector/probes/subscribe_probe.py", "sdv/vssauth/token_run.py"}
    opens, bound = set(), set()
    for d in sorted((REPO / "sdv").rglob("*")):
        if d.suffix not in (".py", ".cpp"):
            continue
        text = d.read_text(encoding="utf-8")
        if re.search(r"insecure_channel\(|VSSClient\(|CreateCustomChannel\(|CreateChannel\(", text):
            name = d.relative_to(REPO).as_posix()
            opens.add(name)
            if re.search(r"max_reconnect_backoff_ms|use_local_subchannel_pool|MAX_RECONNECT_BACKOFF_MS|USE_LOCAL_SUBCHANNEL_POOL", text):
                bound.add(name)
    assert opens - bound == once and {"sdv/cpp/lib/kuksa.cpp", "sdv/aaos/vhal_tap.py", "sdv/connector/source.py"} <= bound
