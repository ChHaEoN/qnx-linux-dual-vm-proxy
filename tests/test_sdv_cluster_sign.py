"""The cluster's sign to the Orin (sdv/cluster/cl_sign.h): cl-sign on the Pi 4's host, sdv-display-egress --pi4 on the Orin.

- cl-sign alone on loopback: what it sends without a cluster, with one that posts pictures, with one whose count another process
  cuts to nothing, and with one that has stopped; what it refuses; that its source only sends.
- The whole way in network namespaces: cl-super with cluster-pc (qnx-cluster's own program, its display in memory) and cl-sign
  on one side of a link, a stub databroker and the egress on the other. The cluster is stopped and /telemetry names the
  cluster; the link is taken off and it names the board. Then the egress with --pi4-echo and no cl-sign: the board is named, and of
  the cluster nothing is said.

It needs gcc, g++ and make on Linux; the whole way also the C++ binary of this tree and the gRPC Python of
tests/test_sdv_display_egress.py. What this does NOT show: QNX, the Pi 4, the real switch, or any timing.
"""
import importlib.util
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
CLUSTER = REPO / "sdv" / "cluster"
DISPLAY = REPO / "sdv" / "display"
RECEIVER = REPO / "sdv" / "cpp" / "display"
NO_PICTURE, PICTURE = b"QCH1\x00\x00\x00\x00", b"QCH1\x01\x00\x00\x00"
WAIT_S = 20.0

_spec = importlib.util.spec_from_file_location("_sdv_display_egress_tests", str(HERE / "test_sdv_display_egress.py"))
assert _spec is not None and _spec.loader is not None
egress_tests = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(egress_tests)
cpp, grpc_python = egress_tests.cpp, egress_tests.grpc_python


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    if not sys.platform.startswith("linux") or any(shutil.which(t) is None for t in ("gcc", "g++", "make", "unshare")):
        pytest.skip("needs gcc, g++, make and unshare on Linux")
    out = tmp_path_factory.mktemp("sign") / "out"
    for target in ("cl-super", "cl-sign", "cluster-pc"):
        r = subprocess.run(["make", "-s", "-C", str(CLUSTER), target, "OUT=%s" % out], capture_output=True, text=True, timeout=600)
        assert r.returncode == 0 and "warning" not in r.stderr, r.stderr
    return out


@pytest.fixture(scope="module")
def private():
    """A command's own user, mount and network namespaces, or a skip."""
    wrap = ["unshare", "-rUnm", "--kill-child"]
    if subprocess.run([*wrap, "sh", "-c", "mount -t tmpfs tmpfs /dev/shm && unshare -n true"], capture_output=True).returncode != 0:
        pytest.skip("no unprivileged namespaces on this host")
    return wrap


# ============================================================ everywhere

def test_both_sides_have_one_layout():
    c = (CLUSTER / "cl_sign.h").read_text(encoding="ascii")
    r = (RECEIVER / "pi4.hpp").read_text(encoding="utf-8")
    for name, pattern in (("CL_SIGN_PORT", r"SIGN_PORT = (\d+);"), ("CL_SIGN_BYTES", r"SIGN_BYTES = (\d+);"),
                          ("CL_SIGN_MAGIC", r'SIGN_MAGIC = "(\w+)";')):
        assert re.search(r"#define %s \"?(\w+)\"?" % name, c).group(1) == re.search(pattern, r).group(1), name


def test_the_sender_only_sends():
    code = re.sub(r"//.*", "", (CLUSTER / "cl_sign.cpp").read_text(encoding="ascii"))
    for word in ("recv", "listen", "accept", "SOCK_STREAM", "system", "popen", "exec", "fork", "fopen", "cl_layer_make", "cl_layer_store"):
        assert word not in code, word


# ============================================================ the sender

ALONE = r"""
import json, os, signal, socket, subprocess, sys, time
out, tmp = sys.argv[1:]
subprocess.run(["mount", "-t", "tmpfs", "tmpfs", "/dev/shm"], check=True)
subprocess.run(["ip", "link", "set", "lo", "up"], check=True)
open(tmp + "/ends", "w").write("HOST_ADDR=127.0.0.1\nPEER_ADDR=127.0.0.2\n")
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
s.bind(("127.0.0.2", 7196)); s.settimeout(10)
sign = subprocess.Popen([out + "/cl-sign", "--ends", tmp + "/ends"])
def until(want):
    for n in range(12):
        d, who = s.recvfrom(100)
        assert who[0] == "127.0.0.1" and d[:4] == b"QCH1" and len(d) == 8, (d, who)
        if d[4] == want: return True
    return False
def cluster(): return subprocess.Popen([out + "/cl-super", "--child", "cluster", "--heartbeat", "5000", "--", out + "/cluster-pc", tmp,
    "1000000", "1", "--renderer", "v2", "--heartbeat", "--size", "1920x1080", ";"],
    stderr=open(tmp + "/said", "a"))
got = {"without": s.recvfrom(100)[0].hex()}
c = cluster()
got["runs"] = until(1)
c.send_signal(signal.SIGTERM); c.wait(20)
got["stopped"] = until(0) and s.recvfrom(100)[0].hex()        # and it stays so, though the count is still there
c = cluster()
got["again"] = until(1)
os.truncate("/dev/shm/cl-picture-count", 0)
time.sleep(3)
got["cut"] = until(1) and until(1)
got["ended by the cut"] = [ln for ln in open(tmp + "/said") if "cluster: " in ln and "start" in ln]
c.send_signal(signal.SIGTERM); c.wait(20)
got["sender"] = sign.poll()
sign.kill()
print(json.dumps(got))
"""


def test_the_sender_says_whether_the_cluster_posts_pictures(built, private, tmp_path):
    p = subprocess.run([*private, sys.executable, "-I", "-c", ALONE, str(built), str(tmp_path)], capture_output=True, text=True, timeout=180)
    assert p.returncode == 0, p.stderr
    assert json.loads(p.stdout.splitlines()[-1]) == {
        "without": NO_PICTURE.hex(), "runs": True, "stopped": NO_PICTURE.hex(), "again": True, "cut": True,
        "ended by the cut": [], "sender": None}
    assert "127.0.0" not in p.stderr


@pytest.mark.parametrize("ends,args,code", [
    (None, (), 1), ("HOST_ADDR=127.0.0.1\n", (), 1), ("HOST_ADDR=127.0.0.1\nPEER_ADDR=203.0.113.5\n", (), 1),
    ("HOST_ADDR=127.0.0.1\nPEER_ADDR=host.test\n", (), 1), ("HOST_ADDR=127.0.0.1\nPEER_ADDR=127.0.0.2\n", ("--port", "0"), 2),
    ("HOST_ADDR=127.0.0.1\nPEER_ADDR=127.0.0.2\n", ("--listen", "1"), 2)])
def test_the_sender_refuses(built, tmp_path, ends, args, code):
    if ends is not None:
        (tmp_path / "ends").write_text(ends, encoding="ascii")
    p = subprocess.run([str(built / "cl-sign"), "--ends", str(tmp_path / "ends"), *args], capture_output=True, text=True, timeout=WAIT_S)
    assert p.returncode == code and "cl-sign: " in p.stderr and "203.0.113" not in p.stderr
    assert subprocess.run([str(built / "cl-sign")], capture_output=True, timeout=WAIT_S).returncode == 2


# ============================================================ the receiver's reading

def test_the_receiver_reads_the_two_datagrams_and_nothing_else(cpp):
    cases = [(PICTURE, 2), (NO_PICTURE, 1), (b"", 0), (PICTURE[:7], 0), (PICTURE + b"\0", 0), (b"QCB1" + PICTURE[4:], 0), (b"QCH1\2\0\0\0", 0),
             (b"QCH1\1\0\0\1", 0), (b"QCH1\1\1\0\0", 0), (b"QCH1\0\0\1\0", 0)]
    got = egress_tests.vectors(cpp, [{"op": "sign", "hex": d.hex()} for d, _ in cases])
    assert [g["sign"] for g in got] == [want for _, want in cases]


# ============================================================ the whole way

CHAIN = r"""
import http.client, json, signal, socket, subprocess, sys, time
out, tmp, egress, pages, grpc_python, broker_py, paths = sys.argv[1:]
def sh(*a): subprocess.run(a, check=True, capture_output=True)
def net(pid): return subprocess.run(["readlink", "/proc/%s/ns/net" % pid], capture_output=True).stdout
sh("mount", "-t", "sysfs", "sysfs", "/sys"); sh("mount", "-t", "tmpfs", "tmpfs", "/dev/shm"); sh("ip", "link", "set", "lo", "up")
held = subprocess.Popen(["unshare", "-n", "sleep", "600"])
while net(held.pid) == net("self"): time.sleep(0.01)
def pi4(*a): return ["nsenter", "-n", "-t", str(held.pid), *a]
sh("ip", "link", "add", "sw0", "type", "veth", "peer", "name", "far"); sh("ip", "link", "set", "far", "netns", str(held.pid))
sh("ip", "addr", "add", "192.168.100.1/24", "dev", "sw0"); sh("ip", "link", "set", "sw0", "up")
for a in ("192.168.100.4/24", "192.168.100.10/24"): sh(*pi4("ip", "addr", "add", a, "dev", "far"))
sh(*pi4("ip", "link", "set", "far", "up")); sh(*pi4("ip", "link", "set", "lo", "up"))
open(tmp + "/ends", "w").write("HOST_ADDR=192.168.100.4\nPEER_ADDR=192.168.100.1\n")
broker = subprocess.Popen([grpc_python, "-I", "-B", broker_py, "0", paths], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1)
port = broker.stdout.readline().strip()
broker.stdin.write(json.dumps({"set": {"Vehicle.Body.Lights.Hazard.IsSignaling": ["bool", False, 0]}}) + "\n"); broker.stdout.readline()
e = subprocess.Popen([egress, "--pages", pages, "--databroker", "127.0.0.1:" + port, "--bind", "192.168.100.1", "--client", "192.168.100.10",
                      "--pi4", "192.168.100.4"], stderr=subprocess.PIPE, text=True)
first = e.stderr.readline()
assert "ready" in first, first
def beats():
    c = http.client.HTTPConnection("127.0.0.1", 8080, timeout=5); c.request("GET", "/telemetry"); r = c.getresponse()
    b = json.loads(r.read()); c.close()
    return b.get("heartbeat") if r.status == 200 else None
def until(pi4, cluster):
    end, got = time.monotonic() + 20, None
    while time.monotonic() < end:
        got = beats()
        if got and got.get("pi4") == pi4 and got.get("cluster") == cluster: return "ok"
        time.sleep(0.05)
    return got
got = {"nobody": until(None, None)}
stranger = "import socket\ns=socket.socket(socket.AF_INET,socket.SOCK_DGRAM)\ns.bind(('192.168.100.10',0))\n"
stranger += "for k in range(20): s.sendto(b'QCH1\\1\\0\\0\\0',('192.168.100.1',7196))"
sh(*pi4(sys.executable, "-I", "-c", stranger)); time.sleep(1)
got["stranger"] = until(None, None)
sign = subprocess.Popen(pi4(out + "/cl-sign", "--ends", tmp + "/ends"))
got["board only"] = until("ok", "late")
c = subprocess.Popen(pi4(out + "/cl-super", "--child", "cluster", "--heartbeat", "5000", "--", out + "/cluster-pc", tmp, "1000000", "1",
                         "--renderer", "v2", "--heartbeat", "--size", "1920x1080", ";"))
got["both"] = until("ok", "ok")
c.send_signal(signal.SIGTERM); c.wait(20)
got["cluster stopped"] = until("ok", "late")
sh(*pi4("ip", "link", "set", "far", "down"))
got["board off"] = until("late", "late")
sh(*pi4("ip", "link", "set", "far", "up"))
got["board back"] = until("ok", "late")
e.terminate(); got["egress"] = e.wait(20); got["words"] = first + e.stderr.read()
sign.kill(); sign.wait()
def echo():
    e = subprocess.Popen([egress, "--pages", pages, "--databroker", "127.0.0.1:" + port, "--pi4-echo", "192.168.100.4"],
                         stderr=subprocess.PIPE, text=True)
    return e, e.stderr.readline()
e, first = echo()                                   # a new namespace lets no group ask
time.sleep(1); got["may not ask"] = until(None, None)
got["said"] = "cannot be asked" in first
with open("/proc/sys/net/ipv4/ping_group_range", "w") as f: f.write("0 0")
got["asked"] = until("ok", None)                    # the same program: it goes on trying
sh(*pi4("ip", "link", "set", "far", "down"))
got["asked, board off"] = until("late", None)
sh(*pi4("ip", "link", "set", "far", "up"))
got["asked, board back"] = until("ok", None)
e.terminate(); e.wait(20); got["words"] += first + e.stderr.read()
sh(*pi4("ip", "link", "set", "far", "down"))
sh("ip", "link", "set", "sw0", "down"); sh("ip", "link", "set", "sw0", "up")          # nothing learnt of the board is left
e, first = echo()
got["off since the start"] = until("late", None)
e.terminate(); e.wait(20); got["words"] += first + e.stderr.read()
for p in (sign, broker, held): p.kill()
print(json.dumps(got))
"""


def test_a_stopped_cluster_and_a_board_that_is_off_are_told_apart(built, private, cpp, grpc_python, tmp_path):
    broker = tmp_path / "broker.py"
    broker.write_text(egress_tests.BROKER, encoding="utf-8")
    t = egress_tests
    p = subprocess.run([*private, sys.executable, "-I", "-c", CHAIN, str(built), str(tmp_path), cpp["sdv-display-egress"], str(DISPLAY), grpc_python,
                        str(broker), ",".join((t.SPEED, t.GEAR, t.STEER, t.TARGET, t.HAZARD))], capture_output=True, text=True, timeout=300)
    assert p.returncode == 0, p.stderr
    got = json.loads(p.stdout.splitlines()[-1])
    assert "192.168.100" not in got.pop("words")
    assert got == {"nobody": "ok", "stranger": "ok", "board only": "ok", "both": "ok", "cluster stopped": "ok", "board off": "ok", "board back": "ok",
                   "egress": 0, "asked": "ok", "asked, board off": "ok", "asked, board back": "ok", "may not ask": "ok", "said": True,
                   "off since the start": "ok"}

