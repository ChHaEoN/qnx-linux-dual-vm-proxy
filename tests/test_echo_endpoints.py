"""The TCP echo endpoints (server.c, sweep.c) against clients that leave early, and the console client (client.c)
against a peer whose sentinel bounce comes late. Built with gcc on Linux.

What this does NOT show: anything about the qcc builds or a QNX guest. client.c's two QNX headers are stand-ins here.
"""
import os
import select
import shutil
import signal
import socket
import struct
import subprocess
import time

import pytest

IPC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "ipc-test")
COMMON = os.path.join(IPC, "common")
GCC = shutil.which("gcc")
pytestmark = pytest.mark.skipif(GCC is None or not hasattr(os, "openpty"), reason="needs gcc on Linux: runs in CI's tooling job")
SENTINEL = b"\xff" * 8


def _build(out, *args):
    r = subprocess.run([str(GCC), "-O2", "-std=gnu99", "-Wall", "-Wextra", "-Werror", *args, "-I", COMMON, "-o", str(out)],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return str(out)


@pytest.fixture(params=["server.c", "sweep.c"])
def endpoint(request, tmp_path):
    exe = _build(tmp_path / "echo", os.path.join(IPC, "qnx-server-net", request.param))
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    with open(str(tmp_path / "log"), "wb") as log:
        p = subprocess.Popen([exe, str(port)], stderr=log)
    try:
        yield p, port, tmp_path / "log"
    finally:
        p.kill()
        p.wait(timeout=10)


def _connect(port):
    for _ in range(100):
        try:
            return socket.create_connection(("127.0.0.1", port), timeout=30)
        except ConnectionRefusedError:
            time.sleep(0.05)
    raise AssertionError("no listener")


def _frame(seq):
    return struct.pack("<Q", seq) + bytes(54) + struct.pack("<H", 64)     # sweep.c reads the length at [62..63]


def _echoed(port):
    with _connect(port) as c:
        c.sendall(_frame(7))
        got = b""
        while len(got) < 64:
            part = c.recv(64 - len(got))
            assert part, "closed after %d bytes" % len(got)
            got += part
    return got == _frame(7)


def test_a_client_that_leaves_before_its_echoes_does_not_end_the_server(endpoint):
    p, port, _log = endpoint
    for _ in range(20):
        c = _connect(port)
        c.sendall(b"".join(_frame(i) for i in range(200)))
        c.close()                       # unread echoes: the kernel resets, and a later write() is EPIPE
    assert _echoed(port), "a later client is served"
    assert p.poll() is None


def test_sigterm_ends_the_server_while_a_client_is_idle(endpoint):
    p, port, log = endpoint
    with _connect(port) as c:
        c.sendall(_frame(1))
        assert c.recv(64)
        time.sleep(0.2)                 # the server is back in read()
        p.send_signal(signal.SIGTERM)
        assert p.wait(timeout=30) == 0
    assert "stop" in log.read_text() or "shutdown" in log.read_text()


@pytest.fixture
def console_client(tmp_path):
    """client.c with stand-in QNX headers and its 10 s read timeout cut to 2 s."""
    inc = tmp_path / "inc" / "sys"
    inc.mkdir(parents=True)
    (inc / "neutrino.h").write_text(
        "#include <time.h>\n#include <stdint.h>\nstatic inline uint64_t ClockCycles(void)\n"
        "{ struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return t.tv_sec * 1000000000ull + t.tv_nsec; }\n")
    (inc / "syspage.h").write_text(
        "struct qtime_stub { uint64_t cycles_per_sec; };\nstatic struct qtime_stub qtime_stub = { 1000000000ull };\n"
        "#define SYSPAGE_ENTRY(x) (&qtime_stub)\n")
    with open(os.path.join(IPC, "qnx-host-client", "client.c"), encoding="utf-8") as f:
        src = f.read()
    old = "#define CLIENT_READ_TIMEOUT_DS 100\n"
    assert src.count(old) == 1
    (tmp_path / "client.c").write_text(src.replace(old, "#define CLIENT_READ_TIMEOUT_DS 20\n"), encoding="utf-8")
    return _build(tmp_path / "client", "-D_GNU_SOURCE", "-I", str(tmp_path / "inc"), str(tmp_path / "client.c"))


def _read64(fd):
    got = b""
    while len(got) < 64:
        assert select.select([fd], [], [], 60)[0], "no frame within 60 s (%d bytes)" % len(got)
        got += os.read(fd, 64 - len(got))
    return got


@pytest.mark.parametrize("copies,ok", [(1, True), (6, False)])   # one recovery sends at most 5: a sixth is not one
def test_a_late_sentinel_bounce_is_not_read_as_the_next_echo(console_client, tmp_path, copies, ok):
    master, slave = os.openpty()
    p = subprocess.Popen([console_client, "4", os.ttyname(slave), "0"], cwd=str(tmp_path),
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        os.write(master, _read64(master))               # the priming frame
        os.write(master, _read64(master))               # iteration 0
        stalled = _read64(master)                       # iteration 1: hold the echo until the kick
        kick = _read64(master)
        assert kick[:8] == SENTINEL
        os.write(master, stalled)                       # the real echo first, its bounce still on the way
        third = _read64(master)
        os.write(master, kick * copies)
        if ok:
            os.write(master, third)
            os.write(master, _read64(master))           # iteration 3
        out, err = p.communicate(timeout=60)
    finally:
        p.kill()
        p.wait(timeout=10)
        os.close(slave)
        os.close(master)
    if ok:
        assert p.returncode == 0, err
        assert "samples=2 " in out and "sentinel_recoveries=1 sentinel_bounces=1" in out, out
    else:
        assert p.returncode == 1 and "echo seq mismatch" in err, err
