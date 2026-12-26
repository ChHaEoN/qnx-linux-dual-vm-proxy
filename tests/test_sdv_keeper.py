"""sdv-stack-keeper (sdv/cpp/keeper): the databroker comes back by itself, what waited meanwhile does not come with it, and the tries end.

The program runs with a stand-in for docker, whose containers are processes of the test, and with a databroker that speaks no more of
HTTP/2 than a PING. The C++ needs this tree's build (sdv/cpp/build_image.py).

Does not show: Docker, a databroker's own start, a CAN bus, or any timing.
"""
from __future__ import annotations

import contextlib
import json
import os
import shutil
import signal
import socket
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_sdv_carstate as tsc  # noqa: E402
from test_sdv_carstate import bi  # noqa: E402,F401

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="sdv-stack-keeper runs on Linux")
REPO = Path(__file__).resolve().parents[1]
PROGRAM = "sdv-stack-keeper"
RUN = "20260101-test/up"
BROKER, LAMP, WRITER, WITNESS = ("sdv-stack-databroker", "sdv-stack-mock-provider", "sdv-stack-can-provider", "sdv-stack-witness")

# A container is a file: its name, its run, what it runs, its pid. A `start` of one whose `bad` count is not used up ends at once.
DOCKER = '''#!%(python)s
import json, os, signal, subprocess, sys, time
root = %(root)r
def path(i): return os.path.join(root, i)
def load(i):
    try:
        with open(path(i)) as f: return json.load(f)
    except FileNotFoundError:
        sys.exit("error: no such object: " + i if a[0] == "inspect" else "Error response from daemon: No such container: " + i)
def save(i, c):
    with open(path(i) + "~", "w") as f: json.dump(c, f)
    os.replace(path(i) + "~", path(i))
def lives(c):
    try:
        with open("/proc/%%d/stat" %% c["pid"]) as f: return f.read().rpartition(")")[2].split()[0] not in "ZX"
    except OSError: return False
a = sys.argv[1:]
with open(root + ".log", "a") as f: f.write(" ".join(a) + "\\n")
if a[0] == "ps":
    want = a[a.index("--filter") + 1].partition("sdv.stack.run=")[2]
    for i in sorted(os.listdir(root)):
        if load(i)["run"] == want: print(i, load(i)["name"])
elif a[0] == "inspect":
    c = load(a[-1]); print(c["pid"] if c["pid"] and lives(c) else 0)
elif a[0] == "logs":
    print(load(a[-1]).get("log", ""))
elif a[0] == "kill":
    c = load(a[1])
    if c["pid"] and lives(c): os.kill(c["pid"], signal.SIGKILL); time.sleep(0.05)
elif a[0] == "start":
    c = load(a[1])
    if c["bad"]: c["bad"] -= 1; c["pid"] = 0
    elif not (c["pid"] and lives(c)):
        c["pid"] = subprocess.Popen(c["argv"], start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL).pid
        time.sleep(0.1)
    save(a[1], c)
'''
SPEAKS = '''
import socket, sys, threading
s = socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); s.bind(("127.0.0.1", int(sys.argv[1]))); s.listen()
def one(c):
    def get(n):
        b = b""
        while len(b) < n:
            d = c.recv(n - len(b))
            if not d: raise SystemExit
            b += d
        return b
    assert get(24) == b"PRI * HTTP/2.0\\r\\n\\r\\nSM\\r\\n\\r\\n"
    c.sendall(b"\\0\\0\\0\\4\\0\\0\\0\\0\\0" + b"\\0\\0\\x08\\6\\0\\0\\0\\0\\0" + b"itspings")
    while True:
        h = get(9); body = get(int.from_bytes(h[:3], "big"))
        if h[3] == 6 and not h[4]: c.sendall(h[:4] + b"\\1" + h[5:] + body)
while True: threading.Thread(target=one, args=(s.accept()[0],), daemon=True).start()
'''
# The same over TLS: argv is the port, the certificate, its key.
SPEAKS_TLS = SPEAKS.replace("import socket,", "import socket, ssl,").replace(
    "def one(c):\n", "ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER); ctx.load_cert_chain(sys.argv[2], sys.argv[3]); ctx.set_alpn_protocols(['h2'])\n"
    "def one(c):\n    c = ctx.wrap_socket(c, server_side=True)\n    assert c.selected_alpn_protocol() == 'h2'\n")
WORKS = "import time\nwhile True: time.sleep(0.02)"


class Stack:
    """The containers, the keeper and what it said."""

    def __init__(self, tmp: Path, program: Path) -> None:
        self.dir, self.program = tmp / "containers", program
        self.p: Optional[subprocess.Popen[str]] = None
        self.watched = 4
        self.can = "lo"                           # it stands for the bus: its counter goes on with the PINGs
        self.dir.mkdir()
        (tmp / "bin").mkdir()
        docker = tmp / "bin" / "docker"
        docker.write_text(DOCKER % {"python": sys.executable, "root": str(self.dir)}, encoding="utf-8")
        docker.chmod(0o755)
        self.env = dict(os.environ, PATH="%s:%s" % (tmp / "bin", os.environ["PATH"]))
        self.docker = str(docker)
        self.after = tmp / "after"
        self.after.write_text("#!/bin/sh\necho \"$@\" >> %s.log\n" % self.after, encoding="ascii")
        self.after.chmod(0o755)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self.said: List[str] = []
        self.put("c0", BROKER, [sys.executable, "-c", SPEAKS, str(self.port)])
        for i, name in (("c1", LAMP), ("c2", WRITER), ("c3", WITNESS)):
            self.put(i, name, [sys.executable, "-c", WORKS])
        self.put("d0", BROKER + "-other", [sys.executable, "-c", WORKS], run="another/up")
        for i in ("c0", "c1", "c2", "c3", "d0"):
            self.call("start", i)

    def put(self, i: str, name: str, argv: List[str], run: str = RUN) -> None:
        (self.dir / i).write_text(json.dumps({"name": name, "run": run, "argv": argv, "pid": 0, "bad": 0}), encoding="utf-8")

    def call(self, *a: str) -> None:
        subprocess.run([self.docker, *a], check=True, timeout=20, env=self.env)

    def read(self, i: str) -> Dict[str, Any]:
        return dict(json.loads((self.dir / i).read_text(encoding="utf-8")))

    def spoil(self, i: str, starts: int) -> None:
        c = self.read(i)
        (self.dir / i).write_text(json.dumps(dict(c, bad=starts)), encoding="utf-8")

    def pid(self, i: str) -> int:
        pid = int(self.read(i)["pid"])
        try:
            return pid if pid and Path("/proc/%d/stat" % pid).read_text().rpartition(")")[2].split()[0] not in "ZX" else 0
        except OSError:
            return 0

    def calls(self) -> List[str]:
        return Path(str(self.dir) + ".log").read_text(encoding="utf-8").splitlines()

    def keep(self, *more: str, env: Dict[str, str] = {}, **kw: Any) -> "subprocess.Popen[str]":  # noqa: B006
        said: List[str] = []
        self.said = said
        self.p = p = subprocess.Popen([str(self.program), "--run", RUN, "--databroker", "127.0.0.1:%d" % self.port, "--can", self.can, *more],
                                  stderr=subprocess.PIPE, text=True, env=dict(self.env, **env), **kw)
        threading.Thread(target=lambda: said.extend(ln.rstrip().partition(": ")[2] for ln in p.stderr or ()), daemon=True).start()
        self.until(lambda: any("watches %d" % self.watched in s for s in self.said))
        return p

    def until(self, what: Callable[[], Any], seconds: float = 30.0) -> None:
        end = time.monotonic() + seconds
        while not what():
            assert time.monotonic() < end, self.said
            time.sleep(0.02)

    def all_run(self) -> bool:
        return all(self.pid(i) for i in ("c0", "c1", "c2", "c3"))

    def close(self) -> None:
        if self.p is not None:
            self.p.kill()
            self.p.wait()
        for i in os.listdir(self.dir):
            if self.pid(i):
                os.kill(self.pid(i), signal.SIGKILL)


@pytest.fixture(scope="module")
def program(bi: Any) -> Path:  # noqa: F811
    f = Path(tsc.CACHE_ROOT / "amd64" / PROGRAM / bi.sources_sha256(PROGRAM) / PROGRAM)
    if not f.is_file():
        tsc.skip_or_fail("no %s: python3 sdv/cpp/build_image.py build --arch amd64 --image ID --targets %s --extract" % (f, PROGRAM))
    return f


@pytest.fixture
def stack(tmp_path: Path, program: Path) -> Iterator[Stack]:
    s = Stack(tmp_path, program)
    yield s
    s.close()


def test_a_databroker_that_ends_comes_back_and_the_writer_that_kept_values_is_replaced(stack: Stack) -> None:
    """Two starts fail, as they do while the port is held. The lamp and the witness end with the databroker, as theirs do."""
    stack.keep("--after-start", str(stack.after), "one")
    other, writer = stack.pid("d0"), stack.pid("c2")
    stack.spoil("c0", 2)
    for i in ("c0", "c1", "c3"):
        os.kill(stack.pid(i), signal.SIGKILL)
    stack.until(lambda: not stack.pid("c2"), 2.0)
    assert not stack.pid("c0"), "the writer goes before the databroker is back"
    stack.until(stack.all_run)
    assert stack.pid("c2") != writer and stack.pid("d0") == other
    starts = [c for c in stack.calls()[5:] if c.startswith("start")]
    assert starts == ["start c0"] * 3 + ["start c1", "start c2", "start c3"]
    stack.until(lambda: len(Path(str(stack.after) + ".log").read_text().splitlines()) == 6)
    assert Path(str(stack.after) + ".log").read_text().splitlines() == ["one " + n for n in [BROKER] * 3 + [LAMP, WRITER, WITNESS]]
    assert "the databroker has ended" in stack.said and "the databroker answers" in stack.said


def deployment(d: Path, hours: float = 24) -> Path:
    """A token deployment of sdv/vssauth, made for the test."""
    subprocess.run([sys.executable, "-B", str(REPO / "sdv/vssauth/vss_auth.py"), "make", str(d), "--feed", "vcan", "--hours", repr(hours)],
                   check=True, timeout=60, capture_output=True)
    return d


def over_tls(stack: Stack, d: Path) -> None:
    """The databroker of the stand-in is one with that deployment's certificate."""
    argv = [sys.executable, "-c", SPEAKS_TLS, str(stack.port), str(d / "broker" / "tls.pem"), str(d / "broker" / "tls.key")]
    stack.call("kill", "c0")
    stack.put("c0", BROKER, argv)
    stack.call("start", "c0")
    stack.call("kill", "c2")                      # younger than the databroker
    stack.call("start", "c2")


def test_with_a_token_deployment_the_databroker_is_asked_over_tls(stack: Stack, tmp_path: Path) -> None:
    d = deployment(tmp_path / "dep")
    over_tls(stack, d)
    stack.keep("--auth", str(d))
    broker, writer = stack.pid("c0"), stack.pid("c2")
    time.sleep(2.5)
    assert (stack.pid("c0"), stack.pid("c2")) == (broker, writer) and not any("stands still" in s for s in stack.said)
    os.kill(broker, signal.SIGKILL)
    stack.until(lambda: stack.all_run() and "the databroker answers" in stack.said)
    assert stack.pid("c2") != writer


@pytest.mark.parametrize("false", ["no TLS", "another certificate"])
def test_what_answers_without_the_deployments_certificate_is_no_databroker(stack: Stack, tmp_path: Path, false: str) -> None:
    """The CAN provider beside it is ended as with a databroker that stands still."""
    d = deployment(tmp_path / "dep")
    if false == "another certificate":
        over_tls(stack, deployment(tmp_path / "other"))
    stack.keep("--auth", str(d))
    stack.until(lambda: "the databroker stands still" in stack.said and not stack.pid("c2"), 10.0)
    time.sleep(1.0)
    assert not stack.pid("c2") and "the databroker answers" not in stack.said


TOOL = str(REPO / "sdv/vssauth/vss_auth.py")
SPARE = WRITER + "-next"
# the CAN provider's own words, once it has passed values on
PASSES = "dbcfeeder: Starting to process CAN signals\ndbcfeeder: Update datapoint requests sent to kuksa.val so far: 8, maximum number of queued"


def with_spare(stack: Stack, d: Path, log: str = PASSES) -> None:
    """The stack as stack.py makes it with a deployment: its databroker, and a second CAN provider that waits."""
    over_tls(stack, d)
    stack.put("c4", SPARE, [sys.executable, "-c", WORKS])
    for i in ("c2", "c4"):
        (stack.dir / i).write_text(json.dumps(dict(stack.read(i), log=log)), encoding="utf-8")
    stack.watched = 5


def renew(d: Path, hours: float) -> None:
    subprocess.run([sys.executable, "-B", TOOL, "renew", str(d), "--hours", repr(hours)], check=True, timeout=60, capture_output=True)


def test_a_run_outlives_its_tokens_and_a_can_provider_writes_all_the_time(stack: Stack, tmp_path: Path) -> None:
    """Tokens of twelve seconds, and a run of thirty. There is never a moment without a writer, nor one with an ended token."""
    d = deployment(tmp_path / "dep", 12 / 3600)
    with_spare(stack, d)
    broker, before = stack.pid("c0"), len(stack.calls())
    stack.keep("--auth", str(d), "--renew", TOOL)
    seen: List[Any] = []
    end = time.monotonic() + 30
    while time.monotonic() < end:
        ends = json.loads((d / "deployment.json").read_text())["ends"]
        assert ends > time.time(), stack.said
        writers = tuple(i for i in ("c2", "c4") if stack.pid(i))
        assert writers, stack.said
        if not seen or seen[-1] != writers:
            seen.append(writers)
        time.sleep(0.05)
    first = seen.index(("c2",))                              # a needless handover may come first: the tokens are as young as the CAN provider
    assert seen[first:first + 5] == [("c2",), ("c2", "c4"), ("c4",), ("c2", "c4"), ("c2",)], stack.said
    assert stack.pid("c0") == broker
    ends_of_streams(stack, before, 2)
    assert sum("the tokens were renewed, they end 20" in s for s in stack.said) >= 3
    subprocess.run([sys.executable, "-B", TOOL, "check", str(d)], check=True, timeout=60, capture_output=True)


def ends_of_streams(stack: Stack, before: int, times: int) -> None:
    """The lamp's stand-in and the witness, whose streams end with their token, were each killed and started again with the new one: Docker
    tells of a kill before that end, so it is no fault to sdv-fault-watch."""
    for i in ("c1", "c3"):
        did = [c.split()[0] for c in stack.calls()[before:] if c in ("kill " + i, "start " + i)]
        assert did[:2 * times] == ["kill", "start"] * times, (i, did, stack.said)


def test_a_renewal_by_hand_is_taken_up_too(stack: Stack, tmp_path: Path) -> None:
    d = deployment(tmp_path / "dep")
    time.sleep(2.5)
    with_spare(stack, d)
    before = len(stack.calls())
    stack.keep("--auth", str(d), "--renew", TOOL)
    time.sleep(3)
    assert stack.pid("c2") and not stack.pid("c4")
    seen = len(stack.calls())
    renew(d, 24)
    stack.until(lambda: stack.pid("c4") and not stack.pid("c2"))
    assert "%s passes the values on" % SPARE in stack.said
    assert not {"kill c1", "kill c3"} & set(stack.calls()[seen:stack.calls().index("kill c2", before)]), "not before the values are safe"
    stack.until(lambda: stack.calls()[seen:].count("start c3") == 1)
    time.sleep(1)
    ends_of_streams(stack, seen, 1)
    assert stack.calls()[seen:].count("kill c1") == stack.calls()[seen:].count("kill c3") == 1


def test_a_spare_that_does_not_work_leaves_the_first_one_and_is_tried_again(stack: Stack, tmp_path: Path) -> None:
    d = deployment(tmp_path / "dep")
    time.sleep(2.5)
    with_spare(stack, d)
    stack.keep("--auth", str(d), "--renew", TOOL)
    stack.spoil("c4", 2)
    writer = stack.pid("c2")
    renew(d, 24)
    stack.until(lambda: sum("stays with its older token" in s for s in stack.said) == 2)
    assert stack.pid("c2") == writer
    stack.until(lambda: stack.pid("c4") and not stack.pid("c2"))


def test_without_a_second_can_provider_the_first_is_started_again_with_each_new_token(stack: Stack, tmp_path: Path) -> None:
    """One whose token has ended runs on, and the databroker takes nothing from it."""
    d = deployment(tmp_path / "dep", 12 / 3600)
    over_tls(stack, d)
    ends, before = json.loads((d / "deployment.json").read_text())["ends"], len(stack.calls())
    stack.keep("--auth", str(d), "--renew", TOOL)
    stack.until(lambda: any("were renewed" in s for s in stack.said))
    renewed = time.time()
    stack.until(lambda: any("there is no second one" in s for s in stack.said) and stack.all_run() and time.time() > renewed + 0.5, 5.0)
    assert time.time() < ends and began(stack.pid("c2")) > renewed - 1.5, stack.said
    stack.until(lambda: stack.calls()[before:].count("start c3") >= 1)
    ends_of_streams(stack, before, 1)


def began(pid: int) -> float:
    boot = next(int(ln.split()[1]) for ln in Path("/proc/stat").read_text().splitlines() if ln.startswith("btime"))
    return boot + int(Path("/proc/%d/stat" % pid).read_text().rpartition(")")[2].split()[19]) / os.sysconf("SC_CLK_TCK")


def test_a_second_can_provider_that_was_removed_is_none_and_the_keeper_goes_on(stack: Stack, tmp_path: Path) -> None:
    """`docker container prune` takes a container that does not run."""
    d = deployment(tmp_path / "dep")
    time.sleep(2.5)
    with_spare(stack, d)
    p = stack.keep("--auth", str(d), "--renew", TOOL)
    (stack.dir / "c4").unlink()
    for _ in range(2):
        writer = stack.pid("c2")
        renew(d, 24)
        stack.until(lambda w=writer: stack.pid("c2") not in (0, w))          # type: ignore[misc]
    assert p.poll() is None and sum("%s was removed" % SPARE in s for s in stack.said) == 1, stack.said
    os.kill(stack.pid("c0"), signal.SIGKILL)
    stack.until(lambda: "the databroker answers" in stack.said and stack.all_run())
    for i in ("c0", "c1", "c2", "c3"):
        os.kill(stack.pid(i), signal.SIGKILL)
        (stack.dir / i).unlink()
    assert p.wait(30) == 0 and "the stack's containers were removed" in stack.said


def test_a_second_can_provider_that_never_works_costs_one_start_before_the_token_ends(stack: Stack, tmp_path: Path) -> None:
    d = deployment(tmp_path / "dep", 20 / 3600)
    time.sleep(2.5)
    with_spare(stack, d)
    stack.spoil("c4", 99)
    ends, writer = json.loads((d / "deployment.json").read_text())["ends"], stack.pid("c2")
    stack.keep("--auth", str(d), "--renew", TOOL)
    stack.until(lambda: stack.pid("c2") not in (0, writer))
    assert time.time() < ends and any("which ends: it is started again" in s for s in stack.said), stack.said


def test_a_keeper_that_finds_only_the_second_can_provider_keeps_that_one(stack: Stack, tmp_path: Path) -> None:
    d = deployment(tmp_path / "dep")
    time.sleep(2.5)
    with_spare(stack, d)
    stack.call("start", "c4")
    stack.call("kill", "c2")
    (stack.dir / "c2").unlink()
    stack.watched = 4
    stack.keep("--auth", str(d), "--renew", TOOL)
    writer = stack.pid("c4")
    renew(d, 24)
    stack.until(lambda: stack.pid("c4") not in (0, writer))


def test_the_databroker_ends_during_a_handover_and_one_can_provider_comes_back(stack: Stack, tmp_path: Path) -> None:
    d = deployment(tmp_path / "dep")
    time.sleep(2.5)
    with_spare(stack, d, log="dbcfeeder: Starting CAN feeder")
    stack.keep("--auth", str(d), "--renew", TOOL)
    renew(d, 24)
    stack.until(lambda: stack.pid("c2") and stack.pid("c4"))
    time.sleep(3)
    assert stack.pid("c2"), "a new one that has passed nothing on takes no place"
    os.kill(stack.pid("c0"), signal.SIGKILL)
    stack.until(lambda: not stack.pid("c2") and not stack.pid("c4"), 5.0)
    stack.until(stack.all_run)
    time.sleep(2)
    assert stack.pid("c2") and not stack.pid("c4"), "it began with the new token"


def test_the_writer_ends_during_a_handover_and_the_new_one_is_there(stack: Stack, tmp_path: Path) -> None:
    d = deployment(tmp_path / "dep")
    time.sleep(2.5)
    with_spare(stack, d, log="")
    stack.keep("--auth", str(d), "--renew", TOOL)
    renew(d, 24)
    stack.until(lambda: stack.pid("c4"))
    new = stack.pid("c4")
    os.kill(stack.pid("c2"), signal.SIGKILL)
    stack.until(lambda: "the CAN provider has ended meanwhile" in stack.said)
    time.sleep(1)
    assert stack.pid("c4") == new and not stack.pid("c2")


def test_a_keeper_that_finds_two_can_providers_leaves_the_one_with_the_new_token(stack: Stack, tmp_path: Path) -> None:
    d = deployment(tmp_path / "dep")
    with_spare(stack, d)
    time.sleep(1.1)
    renew(d, 24)
    time.sleep(2.5)
    stack.call("start", "c4")
    stack.keep("--auth", str(d), "--renew", TOOL)
    stack.until(lambda: not stack.pid("c2"))
    time.sleep(2)
    assert stack.pid("c4") and not stack.pid("c2") and not any("the CAN provider holds an older token" in s for s in stack.said)


def test_a_renewal_that_fails_is_said_and_tried_again(stack: Stack, tmp_path: Path) -> None:
    d = deployment(tmp_path / "dep", 20 / 3600)
    with_spare(stack, d)
    (d / "issuer" / "key.pem").chmod(0o644)
    stack.keep("--auth", str(d), "--renew", TOOL)
    stack.until(lambda: sum("the tokens could not be renewed: vss_auth: refused: the key is" in s for s in stack.said) == 2)
    assert str(tmp_path) not in "\n".join(stack.said)
    (d / "issuer" / "key.pem").chmod(0o600)
    stack.until(lambda: any("the tokens were renewed" in s for s in stack.said))


def test_a_deployment_without_a_certificate_is_said_and_nothing_is_kept(stack: Stack, program: Path, tmp_path: Path) -> None:
    r = subprocess.run([str(program), "--run", RUN, "--databroker", "127.0.0.1:%d" % stack.port, "--can", "lo", "--auth", str(tmp_path)],
                       capture_output=True, text=True, timeout=10, env=stack.env)
    assert r.returncode == 1 and r.stderr == "sdv-stack-keeper: the databroker's certificate cannot be used\n"


def test_a_databroker_that_stands_still_costs_the_writer_and_goes_on_by_itself(stack: Stack) -> None:
    stack.keep()
    broker, writer = stack.pid("c0"), stack.pid("c2")
    os.kill(broker, signal.SIGSTOP)
    try:
        stack.until(lambda: not stack.pid("c2"), 5.0)
    finally:
        os.kill(broker, signal.SIGCONT)
    stack.until(stack.all_run)
    assert stack.pid("c0") == broker and stack.pid("c2") != writer and "the databroker stands still" in stack.said


def test_a_writer_that_stands_still_is_replaced_and_one_that_ends_is_started_again(stack: Stack) -> None:
    stack.keep()
    for sig in (signal.SIGSTOP, signal.SIGKILL):
        was = stack.pid("c2")
        os.kill(was, sig)
        stack.until(lambda was=was: stack.pid("c2") not in (0, was))  # type: ignore[misc]
    assert sum("stands still while frames come" in s for s in stack.said) == 1
    assert [c for c in stack.calls()[5:] if c.startswith(("start", "kill"))] == ["kill c2", "start c2", "start c2"]


def hurry(stack: Stack, program: Path) -> "subprocess.Popen[str]":
    """The keeper on the test's clock, forty times as fast as this host's."""
    ours, its = socket.socketpair()
    stack.program = program.with_name(PROGRAM + "-test")
    begun = time.monotonic()

    def clock() -> None:
        with contextlib.suppress(OSError):                  # the keeper was ended meanwhile
            for line in ours.makefile("r"):
                if line == "now\n":
                    now = int((time.monotonic() - begun) * 40e9) + 10 ** 12
                    ours.sendall(b"%d %d\n" % (now, now))
                else:
                    time.sleep(int(line.split()[1]) / 40e9)
                    ours.sendall(b"ok\n")
    threading.Thread(target=clock, daemon=True).start()
    p = stack.keep(env={"SDVCPP_CLOCK_FD": str(its.fileno())}, pass_fds=(its.fileno(),))
    return p


def end(stack: Stack, i: str, bad: int = 0) -> None:
    stack.spoil(i, bad)
    os.kill(stack.pid(i), signal.SIGKILL)


def test_the_tries_end_and_are_reported(stack: Stack, program: Path) -> None:
    p = hurry(stack, program)
    stack.spoil("c0", 99)
    os.kill(stack.pid("c0"), signal.SIGKILL)
    assert p.wait(timeout=60) == 1
    stack.until(lambda: "the tries are spent: the databroker does not come back" in stack.said)
    assert [c for c in stack.calls()[5:] if c == "start c0"] == ["start c0"] * 10 and not stack.pid("c2")


def test_a_port_that_ended_connections_hold_costs_no_try(stack: Stack) -> None:
    """The databroker sets no SO_REUSEADDR, so the kernel keeps its port for a minute after its end. The one start comes when it can."""
    os.kill(stack.pid("c0"), signal.SIGKILL)
    stack.port += 1
    stack.put("c0", BROKER, [sys.executable, "-c", SPEAKS.replace("s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); ", ""), str(stack.port)])
    stack.call("start", "c0")
    stack.keep()
    time.sleep(1.0)
    before = len(stack.calls())
    os.kill(stack.pid("c0"), signal.SIGKILL)
    stack.until(lambda: "the databroker answers" in stack.said, 90.0)
    assert stack.calls()[before:].count("start c0") == 1, stack.said
    assert sum("is still held" in s for s in stack.said) == 1


def test_a_port_that_another_program_has_is_not_waited_for_without_end(stack: Stack, program: Path) -> None:
    p = hurry(stack, program)
    slow = dict(stack.read("c0"), argv=[sys.executable, "-c", "import time; time.sleep(0.3)\n" + SPEAKS, str(stack.port)])
    (stack.dir / "c0").write_text(json.dumps(slow), encoding="utf-8")          # a start lives for a while before it finds the port taken
    end(stack, "c0")
    with socket.socket() as other:
        stack.until(lambda: other.connect_ex(("127.0.0.1", stack.port)) != 0)          # the databroker's own listener is gone
    with socket.create_server(("127.0.0.1", stack.port)):
        stack.until(lambda: any("try 1 of 10" in s for s in stack.said))
        began = time.monotonic()
        assert p.wait(timeout=60) == 1
    assert [c for c in stack.calls()[5:] if c == "start c0"] == ["start c0"] * 10
    assert (time.monotonic() - began) * 40 < 400, "only the first try waits for the port: the others wait for each other, not for a minute each"


def test_a_databroker_that_came_back_has_all_its_tries_again_but_not_for_ever(stack: Stack, program: Path) -> None:
    """Each end comes soon after a return, so none is a minute's peace. The first outages need eight tries each, as many as a port that is
    held costs."""
    p = hurry(stack, program)
    for n in range(1, 6):
        end(stack, "c0", 7 if n < 3 else 0)
        stack.until(lambda n=n: stack.said.count("the databroker answers") == n)  # type: ignore[misc]
    end(stack, "c0")
    assert p.wait(timeout=60) == 1
    stack.until(lambda: any(s.startswith("the tries are spent: the databroker ended within a minute") for s in stack.said))
    assert not stack.pid("c0")


def test_a_container_that_held_for_a_minute_after_its_end_works_again(stack: Stack, program: Path) -> None:
    hurry(stack, program)
    end(stack, "c3")
    stack.until(lambda: any(s.startswith(WITNESS + " started again") for s in stack.said))
    end(stack, "c0")                                          # an outage of the databroker takes nothing from that
    stack.until(lambda: WITNESS + " works again" in stack.said)
    time.sleep(2.0)
    assert stack.said.count(WITNESS + " works again") == 1


def test_a_databroker_that_held_for_a_minute_may_come_back_as_often_again(stack: Stack, program: Path) -> None:
    p = hurry(stack, program)
    for n in range(1, 9):
        end(stack, "c0")
        stack.until(lambda n=n: stack.said.count("the databroker answers") == n)  # type: ignore[misc]
        time.sleep(2.0 if n == 4 else 0.0)                 # over a minute of the keeper's
    assert p.poll() is None


def spend(stack: Stack, i: str, ends: int) -> None:
    for _ in range(ends):
        was = stack.pid(i)
        os.kill(was, signal.SIGKILL)
        stack.until(lambda was=was: stack.pid(i) not in (0, was))  # type: ignore[misc]


def test_a_writer_whose_last_try_held_is_not_ended_for_good_by_the_keeper(stack: Stack, program: Path) -> None:
    """The databroker's outage costs the writer, whatever tries the writer has behind it, and brings it back."""
    hurry(stack, program)
    spend(stack, "c2", 10)
    writer = stack.pid("c2")
    end(stack, "c0")
    stack.until(lambda: stack.said.count("the databroker answers") == 1 and stack.all_run())
    assert stack.pid("c2") != writer and not any("are spent" in s for s in stack.said)


def test_a_writer_that_ends_again_and_again_is_given_up_and_has_new_tries_after_the_next_outage(stack: Stack, program: Path) -> None:
    hurry(stack, program)
    word = WRITER + ": the tries are spent, it stays as it is"
    spend(stack, "c2", 10)
    os.kill(stack.pid("c2"), signal.SIGKILL)
    stack.until(lambda: word in stack.said)
    time.sleep(1.0)
    assert not stack.pid("c2") and stack.said.count(word) == 1 and stack.pid("c0")
    end(stack, "c0")
    stack.until(stack.all_run)


def test_a_writer_that_stands_still_with_no_try_left_is_not_killed(stack: Stack, program: Path) -> None:
    hurry(stack, program)
    spend(stack, "c2", 10)
    writer = stack.pid("c2")
    os.kill(writer, signal.SIGSTOP)
    try:
        stack.until(lambda: any("are spent" in s for s in stack.said))
        time.sleep(3.0)                                    # two of the keeper's minutes: standing is no minute that held
        assert stack.pid("c2") == writer and WRITER + " works again" not in stack.said
    finally:
        os.kill(writer, signal.SIGCONT)
    stack.until(lambda: WRITER + " works again" in stack.said)


def test_what_ended_before_the_keeper_began_is_started(stack: Stack) -> None:
    os.kill(stack.pid("c1"), signal.SIGKILL)
    stack.keep()
    stack.until(stack.all_run)


def test_a_writer_that_is_older_than_the_databroker_is_replaced_at_the_start_and_a_younger_one_is_left(stack: Stack) -> None:
    os.kill(stack.pid("c0"), signal.SIGKILL)
    stack.call("start", "c0")
    writer = stack.pid("c2")
    p = stack.keep()
    stack.until(lambda: stack.pid("c2") not in (0, writer))
    assert "the CAN provider is older than the databroker" in stack.said
    p.terminate()
    p.wait(timeout=10)
    writer = stack.pid("c2")
    stack.keep()
    time.sleep(1.0)
    assert stack.pid("c2") == writer and not any("older" in s for s in stack.said)


def test_the_keeper_ends_when_told_and_when_the_stack_is_taken_down(stack: Stack) -> None:
    p = stack.keep()
    p.terminate()
    assert p.wait(timeout=10) == 0 and stack.all_run()
    p = stack.keep()
    pids = [stack.pid(i) for i in ("c0", "c1", "c2", "c3")]
    for i in ("c0", "c1", "c2", "c3"):
        (stack.dir / i).unlink()
    for pid in pids:
        os.kill(pid, signal.SIGKILL)
    assert p.wait(timeout=10) == 0
    stack.until(lambda: "the stack's containers were removed" in stack.said)


@pytest.mark.parametrize("args", [
    [], ["--run", "r", "--can", "lo"], ["--run", "r", "--databroker", "0.0.0.0:1", "--can", "lo"],
    ["--run", "", "--databroker", "127.0.0.1:1", "--can", "lo"],
    ["--run", "r", "--databroker", "127.0.0.1:0", "--can", "lo"], ["--run", "r", "--databroker", "127.0.0.1:1", "--can", "../x"],
    ["--run", "r", "--run", "r", "--databroker", "127.0.0.1:1", "--can", "lo"],
    ["--run", "r", "--databroker", "127.0.0.1:1", "--can", "lo", "--auth", "relative"],
    ["--run", "r", "--databroker", "127.0.0.1:1", "--can", "lo", "--renew", "/tool"],
    ["--run", "r", "--databroker", "127.0.0.1:1", "--can", "lo", "--after-start", "true"]])
def test_a_command_line_off_its_form_is_refused(program: Path, args: List[str]) -> None:
    r = subprocess.run([str(program), *args], capture_output=True, text=True, timeout=10)
    assert r.returncode == 2 and r.stderr.startswith("usage: ")


def test_a_run_with_no_databroker_is_none_to_keep(stack: Stack, program: Path) -> None:
    r = subprocess.run([str(program), "--run", "nobody/up", "--databroker", "127.0.0.1:1", "--can", "lo"], capture_output=True, text=True,
                       timeout=20, env=stack.env)
    assert r.returncode == 1 and "no databroker" in r.stderr


# --- a bus of the test's own, in a network namespace --------------------------------------------------------------------------

CAN = "keep0"


def ip(*args: str) -> None:
    subprocess.run(["ip", *args], check=True, timeout=30)


def send(frames: int, can_id: int = 0x100, every: float = 0.0) -> None:
    with socket.socket(socket.AF_CAN, socket.SOCK_RAW, socket.CAN_RAW) as s:
        s.bind((CAN,))
        for _ in range(frames):
            s.send(struct.pack("=IB3x8s", can_id, 4, bytes(8)))
            time.sleep(every)


def away(stack: Stack) -> None:
    """The interface goes down and comes up, is removed and made again: each time another writer, and none while it is away."""
    for how, back in ((("set", CAN, "down"), []), (("del", CAN), [("add", CAN, "type", "vcan")])):
        writer, lamp = stack.pid("c2"), stack.pid("c1")
        ip("link", *how)
        stack.until(lambda: "the CAN interface is missing or down" in stack.said)
        os.kill(writer, signal.SIGKILL)
        time.sleep(2.5)
        assert not stack.pid("c2"), "no try is spent on an interface that is away"
        for step in [*back, ("set", CAN, "up")]:
            ip("link", *step)
        stack.until(lambda: "the CAN interface is up again" in stack.said and stack.pid("c2"))
        assert stack.pid("c2") != writer and stack.pid("c1") == lamp
        del stack.said[:]
        time.sleep(1.2)


def deaf(stack: Stack) -> None:
    """The writer's process lives on through it, as the CAN provider's container does."""
    for _ in range(12):                                    # more often than one outage has tries
        writer = stack.pid("c2")
        ip("link", "set", CAN, "down")
        ip("link", "set", CAN, "up")
        stack.until(lambda writer=writer: stack.pid("c2") not in (0, writer))  # type: ignore[misc]


def flood(stack: Stack) -> None:
    """The DBC's own rate and a second sender beside it change nothing, nor does a flood of another id; one of its ids costs the writer, for
    as long as it lasts."""
    writer = stack.pid("c2")
    threading.Thread(target=send, args=(10 ** 6,), kwargs={"every": 1 / 70}, daemon=True).start()      # the car's own go on through it all
    send(100, every=1 / 60)
    send(5000, can_id=0x300)
    time.sleep(0.5)
    assert stack.pid("c2") == writer, stack.said
    end = time.monotonic() + 1.5
    while time.monotonic() < end:
        send(50)
    assert not stack.pid("c2"), "none while the flood lasts"
    stack.until(lambda: stack.pid("c2"))
    assert stack.said.index("more frames come than the CAN provider can pass on") < stack.said.index("the CAN interface is calm again")
    time.sleep(1.0)
    assert stack.calls().count("kill c2") == 1


def beside(stack: Stack) -> None:
    """Two senders of the DBC's own rate, before a flood, through it and after it: together they bring what the writer just follows."""
    for _ in range(2):
        threading.Thread(target=send, args=(10 ** 6,), kwargs={"every": 1 / 70}, daemon=True).start()
    send(5000)
    stack.until(lambda: not stack.pid("c2"))
    stack.until(lambda: stack.pid("c2"), 40)
    time.sleep(5.0)
    assert stack.calls().count("kill c2") == 1


def backlog(stack: Stack) -> None:
    """A source that was held and sends what it missed at once: the writer goes, however much that is and whatever the keeper was busy with.
    What a short pause leaves is no such backlog."""
    threading.Thread(target=send, args=(10 ** 6,), kwargs={"every": 1 / 70}, daemon=True).start()
    time.sleep(0.3)
    writer = stack.pid("c2")
    for _ in range(3):
        send(20)
        time.sleep(0.6)
    assert stack.pid("c2") == writer, stack.said
    for frames in (60, 100, 280, 2000, 20000):
        writer = stack.pid("c2")
        send(frames)
        stack.until(lambda writer=writer: stack.pid("c2") != writer, 1.0)  # type: ignore[misc]
        stack.until(lambda: stack.pid("c2"))
        time.sleep(1.2)


def busy(stack: Stack) -> None:
    """The keeper itself was held for longer than the backlog took: it judges the frames by the kernel's time of each."""
    threading.Thread(target=send, args=(10 ** 6,), kwargs={"every": 1 / 70}, daemon=True).start()
    time.sleep(0.3)
    writer, keeper = stack.pid("c2"), stack.p
    assert keeper is not None
    for frames in (0, 100):
        os.kill(keeper.pid, signal.SIGSTOP)
        time.sleep(1.2)
        send(frames)
        time.sleep(0.8)
        os.kill(keeper.pid, signal.SIGCONT)
        time.sleep(0.5)
        assert (stack.pid("c2") != writer) == bool(frames), (frames, stack.said)


@pytest.mark.parametrize("scenario", [away, deaf, flood, beside, backlog, busy], ids=lambda f: str(f.__name__))
def test_a_writer_that_lost_its_bus_or_got_too_many_frames_is_replaced(program: Path, tmp_path: Path, scenario: Callable[[Stack], None]) -> None:
    if shutil.which("unshare") is None or subprocess.run(["unshare", "-rn", "true"], capture_output=True, timeout=60).returncode != 0:
        pytest.skip("this kernel refuses an unprivileged user and network namespace")
    if not any(ln.startswith("vcan ") for ln in Path("/proc/modules").read_text(encoding="ascii").splitlines()):
        pytest.skip("the vcan module is not loaded")
    r = subprocess.run(["unshare", "-rn", sys.executable, "-B", __file__, str(program), str(tmp_path), scenario.__name__], capture_output=True,
                       text=True, timeout=300)
    assert r.returncode == 0, r.stderr[-3000:]


def main(program: str, tmp: str, scenario: str) -> None:
    ip("link", "set", "lo", "up")
    ip("link", "add", CAN, "type", "vcan")
    ip("link", "set", CAN, "up")
    s = Stack(Path(tmp), Path(program))
    s.can = CAN
    try:
        s.keep()
        {"away": away, "deaf": deaf, "flood": flood, "beside": beside, "backlog": backlog, "busy": busy}[scenario](s)
    except BaseException:
        print(s.said, file=sys.stderr)
        raise
    finally:
        s.close()


if __name__ == "__main__":
    main(*sys.argv[1:])
