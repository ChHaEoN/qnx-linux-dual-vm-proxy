"""The Orin's side of the cluster feed over S-CORE: cl-feed (sdv/cpp/clfeed), the start script sdv/score/score-start.sh and
the lock it shares with sdv/cluster/feeder-start.sh. The specification is in the project's design notes, not in this
tree.

What is tested, and how:

- Everywhere: the package's two files and its pins in images.json, and its slot table against feed.py's. On Linux with a
  compiler: cl-feed's function types against sdv/score/cl_score.h. With a POSIX shell: both start scripts with stand-ins for
  taskset, cl-super and the venv's python: the argument list, one table of refused cpusets through both scripts, the missing
  variables, and the lock both ways round, held by the real cl-super and by no child of it, and free after a stop.
- With cl-feed as built for the sources as they are (skipped without it, failed under SDVCPP_REQUIRED=1), against a stub
  databroker over real gRPC and a stand-in libcl_score.so in C that writes down each call:
  THE LOCKSTEP. cl-feed-test, whose clock this file steps, and feed.py's own Feeder and run_loop get the same points and the
  same clocks; every datagram, every count and every sleep must be equal. Each age one ms below, at and above its bound and
  one ns around it, a stamp ahead, absent or beyond an int64 of ns, a value absent, in another field, not finite or out of
  range, late ticks, a library with no free slot, and a seeded corpus; the same with --drive-state and its two
  slots. A read that a loaded host fails is asked again, and feed.py's side is given the same failure.
  THE READ. No databroker, gone, back, a path the catalogue lacks, a reply of another length, a late answer: nothing is
  sent, seq does not move, each kind is logged once a stretch, and the next read comes over a new connection.
  Then the stop during a read that hangs, the blocked signals of every thread, the refused arguments, a library that is not
  there, lacks a function or refuses.
- With S-CORE's binaries too (SDV_SCORE_REQUIRED=1), in test_sdv_score.py's namespace: databroker -> cl-feed -> cl-gw out
  -> UDP under the real cl-super with score-start.sh's own arguments, every byte but seq, the clock and the age equal to
  `feed.py broker --feed v2` on the same points; each child killed and back; nothing left after the stop.

The gRPC stub needs a Python with grpcio and kuksa-client 0.6.0: SDV_FEED_GRPC_PYTHON, SDVCPP_GRPC_PYTHON, the one running
the tests, or ~/sdv-cache/probe-venv.

Every value sent is a simulated vehicle value; every time below is a design value or a margin.

What these tests do NOT show: the feed on a board or on aarch64; the stack's own databroker; any timing (a wait ends on what is
awaited); equality with feed.py beyond the cases here; any safety property.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import random
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

import test_sdv_score as tss
from slow_port import SlowPort
from test_sdv_score import binaries, box, probe  # noqa: F401 -- fixtures

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
CPP = REPO / "sdv" / "cpp"
CLFEED = CPP / "clfeed"
SCORE = REPO / "sdv" / "score"
CLUSTER = REPO / "sdv" / "cluster"
IMAGES_FILE = REPO / "sdv" / "stack" / "images.json"
SCORE_START, FEEDER_START = SCORE / "score-start.sh", CLUSTER / "feeder-start.sh"
CACHE_ROOT = Path(os.environ.get("SDVCPP_CACHE", "~/.cache/sdvcpp")).expanduser()
cf, fd = tss.cf, tss.fd
MS, NS = 1_000_000, 1_000_000_000
WAIT_S = 60.0            # no wait is this long unless the test fails


def sources_sha256():
    """The sdv/cpp README's rule: sha256sum's lines over the common files and the package's, in path order."""
    files = [CPP / "CMakeLists.txt", *(CPP / "proto").glob("*.proto")]
    files += [p for d in (CPP / "lib", CLFEED) for p in d.rglob("*") if p.is_file()]
    rows = sorted((p.relative_to(REPO).as_posix(), hashlib.sha256(p.read_bytes()).hexdigest()) for p in files)
    return hashlib.sha256("".join("%s  %s\n" % (sha, name) for name, sha in rows).encode()).hexdigest()


def pin(arch):
    return json.loads(IMAGES_FILE.read_text(encoding="utf-8"))["cppbuild"]["binaries"][arch]["cl-feed"]


# ============================================================ the package and its pins

def test_the_package_declares_its_one_target_and_both_arches_are_pinned_for_these_sources():
    assert json.loads((CLFEED / "targets.json").read_text(encoding="ascii")) == {"targets": ["cl-feed"]}
    calls = [ln for ln in (CLFEED / "targets.cmake").read_text(encoding="ascii").splitlines() if ln and ln[0] != "#"]
    assert calls == ["sdvcpp_target(cl-feed SOURCES main.cpp feed.cpp)"]
    for arch in ("amd64", "arm64"):
        assert set(pin(arch)) == {"sha256", "sources_sha256"} and re.fullmatch("[0-9a-f]{64}", pin(arch)["sha256"])
        assert pin(arch)["sources_sha256"] == sources_sha256(), "rebuild both arches and pin them again"


def test_the_slot_table_is_feed_py_s_paths_kinds_bits_and_places():
    rows = re.findall(r'\{"([\w.]+)", Kind::(\w+), Age::(\w+), (\d+), (\d+)\}', (CLFEED / "feed.cpp").read_text(encoding="ascii"))
    assert len(rows) == len(fd.PATHS_DRIVE) == 13 and fd.PATHS_DRIVE[:11] == fd.PATHS2
    hpp = (CLFEED / "feed.hpp").read_text(encoding="ascii")
    assert re.findall(r"\b(SLOTS\w*) = (\d+);", hpp) == [("SLOTS", "11"), ("SLOTS_DRIVE", "13")]
    for (path, kind, age, bit, place), want, want_kind, slot in zip(rows, fd.PATHS_DRIVE, fd.KINDS_DRIVE, fd.READ_DRIVE):
        assert (path, kind.lower(), 1 << int(bit), int(place)) == (want, want_kind, cf.F2[slot], cf.SLOT2_SPANS[slot][0])
        assert age == ("Slow" if slot in cf.SLOW_SLOTS + ("hazard",) else "Fast")


def test_the_tick_the_deadline_the_age_bounds_and_the_default_databroker_are_feed_py_s():
    main, hpp = ((CLFEED / name).read_text(encoding="ascii") for name in ("main.cpp", "feed.hpp"))
    (tick,) = re.findall(r"\bTICK_NS = (\d+) \* 1000000LL;", main)
    (deadline,) = re.findall(r"\bREAD_DEADLINE_MS = (\d+);", main)
    (age,), (slow,) = (re.findall(r"\bint %s = (\d+);" % name, hpp) for name in ("AGE_MAX_MS", "SLOW_AGE_MAX_MS"))
    assert (int(tick) * MS, int(deadline), int(age), int(slow)) == (fd.TICK_NS, fd.READ_DEADLINE_MS, fd.FEED_AGE_MAX_MS, fd.SLOW_AGE_MAX_MS)
    assert re.findall(r'\bdatabroker = "([^"]*)";', main) == [fd.DATABROKER], "score-start.sh names none"


def test_the_new_files_are_ascii_with_unix_line_ends_and_both_readmes_name_the_lock():
    for p in [*CLFEED.iterdir(), SCORE_START, FEEDER_START, Path(__file__)]:
        data = p.read_bytes()
        assert b"\r" not in data and data.isascii(), p.name
    for readme in (SCORE / "README.md", CLUSTER / "README.md"):
        words = " ".join(readme.read_text(encoding="utf-8").split())
        assert "score-start.sh" in words and "feeder-start.sh" in words and ".sdv-feeder.lock" in words, readme


API_CC = """#include "score_api.hpp"
#include "cl_score.h"
cl_score_init_fn a = cl_score_init;
cl_score_tx_open_fn b = cl_score_tx_open;
cl_score_send_fn c = cl_score_send;
cl_score_tx_close_fn d = cl_score_tx_close;
"""


def test_cl_feed_s_function_types_are_cl_score_h_s(tmp_path):
    tss._gcc()
    gxx = shutil.which("g++")
    if gxx is None:
        tss._missing(tss.REQUIRE_GCC_ENV, "g++")
    stamp_arg = "std::uint64_t stamp_ns"
    for wrong in (False, True):
        api = (CLFEED / "score_api.hpp").read_text(encoding="ascii")
        assert api.count(stamp_arg) == 1
        if wrong:
            api = api.replace(stamp_arg, "std::uint32_t stamp_ns")
        (tmp_path / "score_api.hpp").write_text(api, encoding="ascii")
        (tmp_path / "api.cpp").write_text(API_CC, encoding="ascii")
        r = subprocess.run([gxx, "-std=c++17", "-Wall", "-Wextra", "-Werror", "-fsyntax-only", "-I", str(tmp_path), "-I", str(SCORE),
                            str(tmp_path / "api.cpp")], capture_output=True, text=True)
        assert (r.returncode != 0) == wrong, r.stderr


# ============================================================ the two start scripts

def script(path, text):
    path.write_text("#!/bin/sh\n" + text, encoding="ascii")
    path.chmod(0o755)


def kids(pid):
    """The pids of pid's children, each with its name."""
    out = {}
    for t in Path("/proc/%d/task" % pid).iterdir():
        for k in (t / "children").read_text().split():
            out[int(k)] = Path("/proc/%s/comm" % k).read_text().strip()
    return out


def alive(pid):
    return Path("/proc/%d" % pid).exists()


class Scripts:
    """Both start scripts as laid out on the Orin, under a HOME of the test's own. The stand-in taskset writes its arguments
    down and runs what follows its -c LIST; the programs and the venv's python are stand-ins that run until they are ended."""

    def __init__(self, tmp_path):
        if not sys.platform.startswith("linux") or shutil.which("sh") is None or shutil.which("flock") is None:
            tss._missing(tss.REQUIRE_GCC_ENV, "sh and flock on Linux")
        self.home, self.set, self.feeder, self.bin = (tmp_path / n for n in ("home", "set", "feeder", "bin"))
        for d in (self.home, self.set, self.feeder, self.bin, tmp_path / "venv" / "bin"):
            d.mkdir(parents=True)
        self.lock, self.argv, self.up, self.procs = self.home / ".sdv-feeder.lock", tmp_path / "argv", tmp_path / "argv.up", []
        shutil.copy(SCORE_START, self.set)
        shutil.copy(FEEDER_START, self.feeder)
        script(self.bin / "taskset", "printf '%s\\n' \"$@\" > \"$ARGV\"\nshift 2\nexec \"$@\"\n")
        for p in (self.set / "cl-super", self.set / "cl-gw", self.set / "cl-feed", tmp_path / "venv" / "bin" / "python"):
            script(p, "echo up >> \"$ARGV.up\"\nexec sleep 300\n")
        for name in ("libcl_score.so", "orin.json"):
            (self.set / name).write_text("a stand-in\n", encoding="ascii")
        self.env = {"PATH": "%s:%s" % (self.bin, os.environ["PATH"]), "HOME": str(self.home), "ARGV": str(self.argv),
                    "FEED_VENV": str(tmp_path / "venv"), "FEED_BIND": "192.0.2.1", "FEED_TO": "192.0.2.2",
                    "SDV_CONTAINER_CPUSET": "3,5"}

    def path(self, which):
        return self.set / "score-start.sh" if which == "score" else self.feeder / "feeder-start.sh"

    def refused(self, which, *args, **env):
        """One start that must be refused: its stderr. Nothing was started, and no address is named."""
        self.argv.unlink(missing_ok=True)
        full = {k: v for k, v in dict(self.env, **env).items() if v is not None}
        r = subprocess.run(["sh", str(self.path(which)), *args], env=full, capture_output=True, text=True, timeout=WAIT_S)
        assert r.returncode == 2 and not self.argv.exists(), r.stderr
        assert "192.0.2" not in r.stderr
        return r.stderr

    def start(self, which, ups=1):
        """One start that must hold: the process, once `ups` of the stand-ins behind it run."""
        self.up.unlink(missing_ok=True)
        p = subprocess.Popen(["sh", str(self.path(which))], env=self.env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.PIPE, text=True)
        self.procs.append(p)
        assert p.stderr is not None
        end = time.monotonic() + WAIT_S
        while not self.up.exists() or len(self.up.read_text().splitlines()) < ups:
            assert p.poll() is None, p.stderr.read()
            assert time.monotonic() < end
            time.sleep(0.005)
        return p

    def stop(self, p):
        p.terminate()
        return p.wait(WAIT_S)

    def held(self):
        return subprocess.run(["flock", "-n", str(self.lock), "true"]).returncode != 0

    def close(self):
        for p in self.procs:
            if p.poll() is None:
                self.stop(p)
            p.stderr.close()


@pytest.fixture
def scripts(tmp_path):
    s = Scripts(tmp_path)
    try:
        yield s
    finally:
        s.close()


def test_score_start_runs_cl_super_on_the_cpuset_with_the_gateway_and_the_feeder_as_its_children(scripts):
    scripts.start("score")
    d = scripts.set
    assert scripts.argv.read_text().splitlines() == [
        "-c", "3,5", "%s/cl-super" % d,
        "--child", "gw", "--", "%s/cl-gw" % d, "out", "--config", "%s/orin.json" % d, "--instance", "sdv/cluster/orin",
        "--bind", "192.0.2.1", "--to", "192.0.2.2", ";",
        "--child", "feed", "--", "%s/cl-feed" % d, "--config", "%s/orin.json" % d, "--instance", "sdv/cluster/orin", ";"]


def test_both_scripts_take_a_second_receiver_and_an_empty_one_is_none(scripts):
    for which in ("score", "feeder"):
        for second, more in (("", []), ("192.0.2.3", ["--to", "192.0.2.3"])):
            scripts.env["FEED_TO2"] = second
            scripts.stop(scripts.start(which))
            argv = scripts.argv.read_text().splitlines()
            at = argv.index("--to")
            assert argv[at + 2:at + 2 + len(more)] == more and argv.count("--to") == 1 + len(more) // 2
            assert which == "feeder" or argv[at + 2 + len(more)] == ";"


@pytest.mark.parametrize("which", ["score", "feeder"])
@pytest.mark.parametrize("cpuset", ["", "0", "1", "2", "4", "3,4", "0,5", "3,3", "03", "3-5", "3 5", " 3", "3,", ",3", "a", "3,,5",
                                    "+3", "3.0", "3;5", "-3", "3,5,3"])
def test_both_scripts_refuse_the_same_cpusets(scripts, which, cpuset):
    assert "SDV_CONTAINER_CPUSET" in scripts.refused(which, SDV_CONTAINER_CPUSET=cpuset)
    assert not scripts.lock.exists()


@pytest.mark.parametrize("which, var", [("score", v) for v in ("HOME", "FEED_BIND", "FEED_TO", "SDV_CONTAINER_CPUSET")]
                         + [("feeder", "HOME")])
def test_a_missing_variable_is_refused_by_the_script_itself(scripts, which, var):
    assert "%s-start: %s is unset" % (which, var) in scripts.refused(which, **{var: None})


def test_score_start_gives_cl_feed_the_drive_state_when_told_and_refuses_another_word(scripts):
    scripts.env["SCORE_DRIVE_STATE"] = "1"
    scripts.start("score")
    assert scripts.argv.read_text().splitlines()[-3:] == ["sdv/cluster/orin", "--drive-state", ";"]
    assert "SCORE_DRIVE_STATE" in scripts.refused("score", SCORE_DRIVE_STATE="yes")


@pytest.mark.parametrize("name", ["cl-super", "cl-gw", "cl-feed", "libcl_score.so", "orin.json"])
def test_score_start_refuses_a_deploy_set_with_a_file_missing(scripts, name):
    """Without it cl-super would start the missing child again and again."""
    (scripts.set / name).unlink()
    assert "%s is not beside this script" % name in scripts.refused("score")
    assert not scripts.lock.exists()


def test_score_start_takes_no_argument(scripts):
    assert "takes no argument" in scripts.refused("score", "--feed")


@pytest.mark.parametrize("first", ["score", "feeder"])
@pytest.mark.parametrize("second", ["score", "feeder"])
def test_one_feeder_at_a_time_either_way_round_and_the_lock_is_free_after_the_stop(scripts, first, second):
    p = scripts.start(first)
    assert scripts.held()
    assert "another feeder holds the lock" in scripts.refused(second)
    assert scripts.held() and p.poll() is None, "the refused start leaves the first one alone"
    scripts.stop(p)
    assert scripts.lock.exists() and not scripts.held()
    scripts.start(second)
    assert scripts.held()


@pytest.fixture(scope="module")
def cl_super(tmp_path_factory):
    tss._gcc()
    out = tmp_path_factory.mktemp("super")
    subprocess.run(["make", "-s", "-C", str(CLUSTER), "cl-super", "OUT=%s" % out], check=True, capture_output=True)
    return out / "cl-super"


def test_the_real_cl_super_holds_the_lock_and_no_child_of_it_does(scripts, cl_super):
    shutil.copy(cl_super, scripts.set / "cl-super")
    p = scripts.start("score", ups=2)
    lock = os.stat(scripts.lock)

    def holds(pid):
        return any(os.path.samestat(os.stat(f), lock) for f in Path("/proc/%d/fd" % pid).iterdir() if f.exists())

    running = kids(p.pid)
    assert len(running) == 2 and holds(p.pid) and not any(holds(k) for k in running)
    assert "another feeder holds the lock" in scripts.refused("feeder")
    assert scripts.stop(p) == 0
    assert not scripts.held() and not any(alive(k) for k in running)
    scripts.start("feeder")


# ============================================================ cl-feed: the rig

def _skip(why):
    if os.environ.get("SDVCPP_REQUIRED") == "1":
        pytest.fail("SDVCPP_REQUIRED=1, so this does not skip: " + why, pytrace=False)
    pytest.skip(why)


@pytest.fixture(scope="module")
def cl_feed():
    """The directory of the cached amd64 build of these sources."""
    if not sys.platform.startswith("linux"):
        _skip("the binaries run on Linux")
    d = CACHE_ROOT / "amd64" / "cl-feed" / sources_sha256()
    if not (d / "cl-feed").is_file():
        _skip("no cached cl-feed of these sources (build_image.py build --arch amd64 --targets cl-feed --extract)")
    return d


def test_the_cached_binary_is_the_pinned_one(cl_feed):
    assert hashlib.sha256((cl_feed / "cl-feed").read_bytes()).hexdigest() == pin("amd64")["sha256"]


@pytest.fixture(scope="module")
def grpc_py():
    cands = [os.environ.get("SDV_FEED_GRPC_PYTHON"), os.environ.get("SDVCPP_GRPC_PYTHON"), sys.executable,
             str(Path.home() / "sdv-cache" / "probe-venv" / "bin" / "python")]
    for py in cands:
        if py and Path(py).exists() and subprocess.run([py, "-I", "-c", "import grpc, kuksa.val.v2.val_pb2_grpc"],
                                                      capture_output=True).returncode == 0:
            return py
    if os.environ.get("SDV_REQUIRE_FEED_GRPC") == "1":
        pytest.fail("SDV_REQUIRE_FEED_GRPC=1 and no Python with grpcio and kuksa-client", pytrace=False)
    _skip("no Python with grpcio and kuksa-client 0.6.0")


# libcl_score.so's four functions, each call written down. While <log>.full is there, no slot is free.
STUB_C = r"""
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>
#include "cl_score.h"

struct cl_score_tx { int x; };
static struct cl_score_tx one;

static FILE *out(void)
{
	return fopen(getenv("CLFEED_STUB"), "a");
}

int cl_score_init(const char *config)
{
	FILE *f = out();

	fprintf(f, "init %s\n", config);
	fclose(f);
	return getenv("CLFEED_NO_INIT") ? -1 : 0;
}

cl_score_tx *cl_score_tx_open(const char *instance)
{
	FILE *f = out();

	fprintf(f, "open %s\n", instance);
	fclose(f);
	return getenv("CLFEED_NO_OFFER") ? NULL : &one;
}

#ifndef NO_SEND
int cl_score_send(cl_score_tx *tx, const unsigned char *buf, size_t len, uint64_t stamp)
{
	char full[4096];
	size_t i;
	FILE *f;

	snprintf(full, sizeof full, "%s.full", getenv("CLFEED_STUB"));
	if (access(full, F_OK) == 0 || tx != &one)
		return -1;
	f = out();
	fprintf(f, "send %llu ", (unsigned long long)stamp);
	for (i = 0; i < len; i++)
		fprintf(f, "%02x", buf[i]);
	fprintf(f, "\n");
	fclose(f);
	return 0;
}
#endif

void cl_score_tx_close(cl_score_tx *tx)
{
	FILE *f = out();

	fprintf(f, "close %d\n", tx == &one);
	fclose(f);
}
"""
STUB_FLAGS = (*tss.CFLAGS, "-D_POSIX_C_SOURCE=200809L", "-shared", "-fPIC", "-I", str(SCORE))


@pytest.fixture(scope="module")
def rig(cl_feed, tmp_path_factory):
    """cl-feed and cl-feed-test beside the stand-in library, which is where they look for it."""
    d = tmp_path_factory.mktemp("rig")
    (d / "stub.c").write_text(STUB_C, encoding="ascii")
    subprocess.run([tss._gcc(), *STUB_FLAGS, "-o", str(d / "libcl_score.so"), str(d / "stub.c")], check=True)
    for name in ("cl-feed", "cl-feed-test"):
        shutil.copy(cl_feed / name, d / name)
    return d


# Runs in the gRPC Python: the stub databroker, and cl-feed-test on a clock stepped here.
DRIVER = r'''
import json, os, signal, socket, subprocess, sys, threading, time
from concurrent import futures
sys.dont_write_bytecode = True
MODE, CLUSTER, RIG, DIR = sys.argv[1:5]
DRIVE = sys.argv[5:]                                      # ["--drive-state"] or nothing
sys.path.insert(0, CLUSTER)
import grpc
from google.protobuf.timestamp_pb2 import Timestamp
from kuksa.val.v2 import types_pb2, val_pb2, val_pb2_grpc
import feed as fd

NS = 1000000000


def datapoint(spec):
    """[field, value, [seconds, nanos]]: field None is no value, "unset" a Value with no typed field; a stamp None is none."""
    field, value, stamp = spec
    dp = types_pb2.Datapoint()
    if stamp is not None:
        dp.timestamp.CopyFrom(Timestamp(seconds=stamp[0], nanos=stamp[1]))
    if field == "unset":
        dp.value.SetInParent()
    elif field == "float_array":
        dp.value.float_array.values.extend(value)
    elif field is not None:
        setattr(dp.value, field, value)
    return dp


class Stub(val_pb2_grpc.VALServicer):
    def __init__(self):
        self.mode, self.points, self.fresh = "ok", [], False
        self.calls, self.hanging, self.go = [], threading.Event(), threading.Event()

    def GetValues(self, request, context):
        mode, go = self.mode, self.go
        self.calls.append([context.peer(), [s.path for s in request.signal_ids]])
        if mode == "notfound":
            context.abort(grpc.StatusCode.NOT_FOUND, "stand-in: a path the catalogue lacks")
        if mode == "hang":
            self.hanging.set()
            go.wait(60)
        points = list(self.points)
        if self.fresh:
            t = time.time_ns()
            points = [[f, v, [t // NS, t % NS]] for f, v, _s in points]
        dps = [datapoint(p) for p in points]
        return val_pb2.GetValuesResponse(data_points=dps[:-1] if mode == "short" else dps + dps[:1] if mode == "long" else dps)


def serve(stub, port=0):
    server = grpc.server(futures.ThreadPoolExecutor(max_workers=16))
    val_pb2_grpc.add_VALServicer_to_server(stub, server)
    got = server.add_insecure_port("127.0.0.1:%d" % port)
    assert got and port in (0, got)
    server.start()
    return server, got


class Sim:
    """The stepped clock: 1 us a reading, a sleep as long as asked, and the next tick's lag at its first reading."""

    def __init__(self, t):
        self.t, self.wall, self.lag = t, 0, 0

    def now(self):
        self.t += 1000 + self.lag
        self.lag = 0
        return self.t, self.wall


class Stepped:
    """cl-feed-test, one tick at a time."""

    def __init__(self, port):
        mine, its = socket.socketpair()
        self.log, self.err = os.path.join(DIR, "calls"), os.path.join(DIR, "err")
        env = {"PATH": "/usr/bin:/bin", "SDVCPP_CLOCK_FD": str(its.fileno()), "CLFEED_STUB": self.log}
        with open(self.err, "wb") as err:
            self.p = subprocess.Popen([os.path.join(RIG, "cl-feed-test"), "--config", "the-config", "--instance", "the-instance",
                                       "--databroker", "127.0.0.1:%d" % port, *DRIVE], env=env, pass_fds=[its.fileno()], stderr=err)
        its.close()
        mine.settimeout(60)
        self.sock, self.buf, self.sleeps, self.seen = mine, b"", [], 0

    def hear(self):
        while b"\n" not in self.buf:
            got = self.sock.recv(4096)
            assert got, "cl-feed-test ended: " + open(self.err).read()
            self.buf += got
        line, self.buf = self.buf.split(b"\n", 1)
        return line.decode().split()

    def say(self, line):
        self.sock.sendall(line.encode() + b"\n")

    def tick(self, sim):
        """Answer its clock to the end of one tick, the sleep, which is left unanswered: the stderr lines it printed."""
        while True:
            line = self.hear()
            if line[0] == "sleep":
                self.sleeps.append(int(line[1]))
                lines = open(self.err).read().splitlines()
                new, self.seen = lines[self.seen:], len(lines)
                return new
            self.say("%d %d" % sim.now())

    def wake(self, sim):
        sim.t += self.sleeps[-1]
        self.say("ok")

    def end(self):
        """SIGTERM while it waits for its sleep's answer, then the answer: it sees the signal before another tick."""
        self.p.send_signal(signal.SIGTERM)
        self.say("ok")
        rc = self.p.wait(60)
        self.sock.close()
        return rc


def replay(steps, start):
    """feed.py's own Feeder and run_loop over the same ticks, each [case, whether its read gave points]: datagrams, counts,
    sleeps."""
    sim, sent, sleeps, at = Sim(start), [], [], {"k": 0}

    class Reader:
        def read(self):
            case, ok = steps[at["k"]]
            if not ok:
                raise fd.ReadFailed("as cl-feed's")
            return [fd.point_of(datapoint(p)) for p in case["points"]]

    def send(datagram):
        if steps[at["k"]][0]["full"]:
            raise OSError("no slot is free")
        sent.append(datagram.hex())

    def begin():
        if at["k"] < len(steps):
            sim.wall, sim.lag = steps[at["k"]][0]["wall"], steps[at["k"]][0]["lag"]

    def sleep(seconds):
        sleeps.append(round(seconds * NS))
        sim.t += sleeps[-1]
        at["k"] += 1
        begin()

    feeder = fd.Feeder(Reader(), send, realtime_ns=lambda: sim.now()[1], monotonic_ns=lambda: sim.now()[0], log=lambda m: None,
                       feed=fd.DRIVE if DRIVE else "v2")
    begin()
    loop = fd.run_loop(feeder.tick, should_stop=lambda: at["k"] == len(steps), clock=lambda: sim.now()[0], sleep=sleep)
    return sent, dict(feeder.n, late=loop["late"]), sleeps


def steps():
    """Each case of stdin's list is ticked until it did what it names: a good one a read that gave points, a bad one the log
    line of its kind of failure, and `ticks` - 1 failed reads more. `again` is a kind this stretch has logged already."""
    cases, start = json.load(sys.stdin), 5 * NS
    stub, sim = Stub(), Sim(start)
    server, port = serve(stub)
    if cases[0]["mode"] == "down":
        server.stop(0).wait()
        server = None
    feeder, done, ticks = Stepped(port), [], []
    for n, case in enumerate(cases):
        mode = case["mode"]
        if mode == "down" and server is not None:
            server.stop(0).wait()
            server = None
        elif mode != "down" and server is None:
            server, _ = serve(stub, port)
        stub.mode, stub.points = mode, case["points"]
        if case["full"]:
            open(feeder.log + ".full", "w").close()
        left, tries, named = case.get("ticks", 1), 0, case.get("again", False)
        while left:
            tries += 1
            assert tries < 600, "case %d: %s" % (n, open(feeder.err).read()[-2000:])
            calls = len(stub.calls)                          # before the wake: the read may come before a clock reading
            if ticks:
                feeder.wake(sim)
            sim.wall, sim.lag, before = case["wall"], case["lag"], sim.t
            new = feeder.tick(sim)
            ok = sim.t - before - case["lag"] >= 3000        # two more readings of the clock after a read that gave points
            ticks.append([n, ok, new, stub.calls[calls:]])
            done.append([case, ok])
            named = named or any("(%s)" % case.get("why") in ln for ln in new)
            if ok if mode == "ok" else named:
                left -= 1
        stub.go.set()
        stub.go = threading.Event()
        if case["full"]:
            os.unlink(feeder.log + ".full")
    rc = feeder.end()
    if server is not None:
        server.stop(0).wait()
    want, counts, sleeps = replay(done, start)
    print(json.dumps({"rc": rc, "ticks": ticks, "calls": open(feeder.log).read().splitlines(), "err": open(feeder.err).read(),
                      "sleeps": feeder.sleeps, "want": want, "want_counts": counts, "want_sleeps": sleeps}))


def held():
    """The stub with stdin's first line of points, stamped at each read, until stdin ends. A line "hang" makes it hang, and is
    answered at the first read that does."""
    stub = Stub()
    stub.points, stub.fresh = json.loads(sys.stdin.readline()), True
    server, port = serve(stub)
    print(port, flush=True)
    while True:
        line = sys.stdin.readline().strip()
        if not line:
            break
        stub.mode = line
        stub.hanging.wait(60)
        print("hanging", flush=True)
    stub.go.set()
    server.stop(0).wait()


{"steps": steps, "held": held}[MODE]()
'''


@pytest.fixture(scope="module")
def driver(grpc_py, rig):
    (rig / "driver.py").write_text(DRIVER, encoding="ascii")
    return [grpc_py, "-I", "-B", str(rig / "driver.py")]


def stepped(driver, rig, directory, cases, *drive):
    directory.mkdir()
    r = subprocess.run([*driver, "steps", str(CLUSTER), str(rig), str(directory), *drive], input=json.dumps(cases),
                       capture_output=True, text=True, timeout=900)
    assert r.returncode == 0, r.stderr[-3000:]
    return json.loads(r.stdout)


# ============================================================ the lockstep with feed.py

WALL = 1_800_000_000 * NS + 123_456_789
VALUES = {"v": 13.5, "a_x": 0.5, "steer": -2.0, "gear": 3, "hazard": True, "ctl_v": 12.0, "a_y": -0.25, "odo_m": 123456, "trip_m": 789,
          "range_m": 321000, "temp": -3.5}
SLOW = cf.SLOW_SLOTS + ("hazard",)
KIND = dict(zip(fd.READ2, fd.KINDS2))
NO_VALUE = [None, None, None]


def stamp(age_ns):
    return list(divmod(WALL - age_ns, NS))


def point(slot, age_ns):
    return [KIND[slot], VALUES[slot], stamp(age_ns)]


def case(age_ns=7 * MS, mode="ok", lag=0, full=False, **over):
    """One tick: the eleven points at one age, a slot's whole point instead where `over` gives one."""
    return {"points": [over.get(s, point(s, age_ns)) for s in fd.READ2], "wall": WALL, "lag": lag, "full": full, "mode": mode}


def rule_cases():
    out = {"all present": case(), "no value at all": case(**{s: NO_VALUE for s in fd.READ2}),
           "every slow one over age": case(**{s: point(s, 5001 * MS) for s in SLOW}),
           "every fast one over age": case(501 * MS, **{s: point(s, 0) for s in SLOW}),
           "a full library": case(full=True), "and the next one": case()}
    for s in fd.READ2:
        bound = 5000 if s in SLOW else 500
        for name, age in (("below", (bound - 1) * MS), ("at", bound * MS), ("last ns at", (bound + 1) * MS - 1), ("above", (bound + 1) * MS),
                          ("ahead by a ns", -1), ("ahead by an hour", -3600 * NS), ("now", 0)):
            out["%s %s" % (s, name)] = case(**{s: point(s, age)})
        out[s + " alone"] = case(**{o: NO_VALUE for o in fd.READ2 if o != s})
        out[s + " no value"] = case(**{s: [None, None, stamp(0)]})
        out[s + " no typed field"] = case(**{s: ["unset", None, stamp(0)]})
        out[s + " no stamp"] = case(**{s: [KIND[s], VALUES[s], None]})
        for t in (10 ** 11, -10 ** 11, 2 ** 63 - 1, -2 ** 63):
            out["%s stamp %d s" % (s, t)] = case(**{s: [KIND[s], VALUES[s], [t, 999_999_999]]})
        for kind, value in (("float", 1.5), ("double", 1.5), ("int32", 1), ("int64", 1), ("uint32", 1), ("uint64", 1), ("bool", True),
                            ("string", "1"), ("float_array", [1.0])):
            if kind != KIND[s]:
                out["%s as %s" % (s, kind)] = case(**{s: [kind, value, stamp(0)]})
        if KIND[s] == "float":
            for value in (math.inf, -math.inf, math.nan, 0.0, -0.0, 1e-45, 3.4028234663852886e38, 0.1):
                out["%s %r" % (s, value)] = case(**{s: ["float", value, stamp(0)]})
            out[s + " not finite and over age"] = case(**{s: ["float", math.nan, stamp(6000 * MS)]})
        if KIND[s] == "uint32":
            for value in (0, 1, 2 ** 31, 2 ** 32 - 1):
                out["%s %d" % (s, value)] = case(**{s: ["uint32", value, stamp(0)]})
    for gear in (-2 ** 31, -129, -128, -1, 0, 127, 128, 259, 2 ** 31 - 1):
        out["gear %d" % gear] = case(gear=["int32", gear, stamp(0)])
        out["gear %d, no stamp" % gear] = case(gear=["int32", gear, None])
    out["hazard off, no stamp"] = case(hazard=["bool", False, None])
    out["hazard very old"] = case(hazard=["bool", True, [0, 0]])
    for lag_ms in (40, 99, 100, 101, 250, 1000):
        out["late by %d ms" % lag_ms] = case(lag=lag_ms * MS)
    return out


def corpus(seed, n):
    rng = random.Random(seed)
    edges = [0, 1, 499, 500, 501, 4999, 5000, 5001]
    out = []
    for _ in range(n):
        over = {}
        for s in fd.READ2:
            value = VALUES[s]
            if KIND[s] == "float":
                value = cf.bits_f32(rng.getrandbits(32)) if rng.random() < 0.5 else cf.f32(rng.uniform(-100, 100))
            elif KIND[s] == "uint32":
                value = rng.getrandbits(32)
            elif s == "gear":
                value = rng.randint(-140, 140)
            elif s == "hazard":
                value = rng.random() < 0.5
            when = None if rng.random() < 0.05 else stamp(rng.choice(edges) * MS + rng.choice([-1, 0, 1, rng.randrange(MS)]))
            over[s] = [KIND[s] if rng.random() < 0.93 else None, value, when]
        out.append(case(lag=rng.choice([0, 0, 0, rng.randrange(400 * MS)]), full=rng.random() < 0.05, **over))
    return out


def sent(run):
    return [ln.split()[1:] for ln in run["calls"] if ln.startswith("send ")]


def counts_of(err):
    (line,) = [ln for ln in err.splitlines() if ln.startswith("cl-feed: stopped: ")]
    return {k: int(v) for k, v in (kv.split("=") for kv in line.split()[2:])}


def same(run, cases, level_rule=False):
    """cl-feed's datagrams, counts and sleeps are feed.py's on the same ticks: each datagram with its case's number."""
    got = sent(run)
    made = [n for n, ok, _log, _calls in run["ticks"] if ok and not cases[n]["full"]]
    assert len(got) == len(made) == len(run["want"])
    out = []
    for (mono, data), want, n in zip(got, run["want"], made):
        assert data == want, (n, cases[n]["points"])
        raw = bytes.fromhex(data)
        assert int(mono) == int.from_bytes(raw[16:24], "little"), "the sample's stamp is the datagram's own clock"
        assert not cf.drop_reasons2(raw), n
        out.append((n, raw))
    want_counts = dict(run["want_counts"])
    assert want_counts.pop("refused") == 0 and bool(want_counts["level_rule"]) == level_rule
    assert counts_of(run["err"]) == want_counts
    assert run["sleeps"] == run["want_sleeps"] and run["rc"] == 0
    return out


def test_each_slot_age_and_grid_rule_gives_feed_py_s_bytes_counts_and_sleeps(driver, rig, tmp_path):
    named = rule_cases()
    cases = list(named.values())
    run = stepped(driver, rig, tmp_path / "run", cases)
    by_name = {list(named)[n]: raw for n, raw in same(run, cases)}
    # that the cases reach what they name
    assert all(run["want_counts"][k] for k in ("send_failed", "valueless", "wrong_type", "untimed", "over_age", "not_finite",
                                               "age_negative", "late"))
    for s in fd.READ2:
        present = {n: bool(int.from_bytes(by_name["%s %s" % (s, n)][6:8], "little") & cf.F2[s])
                   for n in ("now", "at", "last ns at", "above", "ahead by a ns", "ahead by an hour")}
        assert present == {"now": True, "at": True, "last ns at": True, "above": False, "ahead by a ns": False,
                           "ahead by an hour": False}, s
    assert run["calls"][:2] == ["init the-config", "open the-instance"] and run["calls"][-1] == "close 1"
    assert all(paths == list(fd.PATHS2) for _n, _ok, _log, calls in run["ticks"] for _peer, paths in calls)


def test_a_seeded_corpus_gives_feed_py_s_bytes_counts_and_sleeps(driver, rig, tmp_path):
    cases = corpus(20261219, 400)
    same(stepped(driver, rig, tmp_path / "run", cases), cases)


DRIVE_STATES = ("engage", "takeover")


def drive_case(engage, takeover, **more):
    return dict(case(**more), points=case(**more)["points"] + [engage, takeover])


def apart(cases):
    """Each case ten seconds after the one before, its stamps too: a stamp that is read again ages with the feeder's own clock."""
    for n, c in enumerate(cases.values()):
        c["wall"] += 10 * n * NS
        c["points"] = [[k, v, s and [s[0] + 10 * n, s[1]]] for k, v, s in c["points"]]
    return cases


def drive_cases():
    """The two drive states: every value of both at once, each at its age bound, and what no slot takes."""
    def u32(value, age_ns=0):
        return ["uint32", value, stamp(age_ns)]
    out = {"%s %s" % (e, t): drive_case(NO_VALUE if e is None else u32(e), NO_VALUE if t is None else u32(t))
           for e in (None, 0, 1, 2, 3, 2 ** 32 - 1) for t in (None, 0, 1, 2, 3)}
    for age_ms in (fd.DRIVE_AGE_MAX_MS - 1, fd.DRIVE_AGE_MAX_MS, fd.DRIVE_AGE_MAX_MS + 1, 600):
        out["engaged, its level %d ms old" % age_ms] = drive_case(u32(1), u32(0, age_ms * MS))
        out["engaged %d ms ago" % age_ms] = drive_case(u32(1, age_ms * MS), u32(0))
        out["both %d ms old and nothing else" % age_ms] = drive_case(u32(1, age_ms * MS), u32(2, age_ms * MS), age_ns=6000 * MS)
    for bad in (["int32", 1, stamp(0)], ["bool", True, stamp(0)], ["uint32", 1, None], ["float", 1.0, stamp(0)], ["unset", None, stamp(0)]):
        out["engaged as %s" % bad] = drive_case(bad, u32(0))
        out["level as %s" % bad] = drive_case(u32(1), bad)
    return out


def test_with_the_drive_state_both_slots_and_the_producer_s_rule_give_feed_py_s_bytes_and_counts(driver, rig, tmp_path):
    named = apart(drive_cases())
    run = stepped(driver, rig, tmp_path / "run", list(named.values()), "--drive-state")
    by_name = {list(named)[n]: cf.decode2(raw) for n, raw in same(run, list(named.values()), level_rule=True)}
    assert all(paths == list(fd.PATHS_DRIVE) for _n, _ok, _log, calls in run["ticks"] for _peer, paths in calls)
    # that the cases reach what they name
    def sent_as(name):
        return tuple(by_name[name].value(s) for s in DRIVE_STATES)
    assert [sent_as(n) for n in ("None None", "0 0", "1 0", "2 2", "1 None", "1 3", "3 1", "2 None")] == [
        (None, None), (0, 0), (1, 0), (2, 2), (1, 2), (1, 2), (None, 1), (2, None)]
    assert fd.DRIVE_AGE_MAX_MS == 300
    assert sent_as("engaged, its level 300 ms old") == (1, 0) and sent_as("engaged, its level 301 ms old") == (1, 2)
    assert sent_as("engaged 300 ms ago") == (1, 0) and sent_as("engaged 301 ms ago") == (None, 0)


def test_a_seeded_corpus_with_the_drive_state_gives_feed_py_s_bytes_and_counts(driver, rig, tmp_path):
    rng = random.Random(20261224)
    cases = corpus(20261225, 200)
    for c in cases:
        c["points"] = c["points"] + [[rng.choice(["uint32"] * 9 + [None]), rng.randrange(4), stamp(rng.choice([0, 299, 300, 301, 900]) * MS)]
                                     for _ in DRIVE_STATES]
    same(stepped(driver, rig, tmp_path / "run", cases, "--drive-state"), cases, level_rule=True)


# ============================================================ the read

def test_a_failed_read_sends_nothing_keeps_seq_logs_each_kind_once_and_opens_a_new_connection(driver, rig, tmp_path):
    def bad(mode, why, **more):
        return dict(case(mode=mode), why=why, **more)

    cases = [bad("down", "UNAVAILABLE", ticks=3), case(), case(), bad("notfound", "NOT_FOUND", ticks=2), bad("short", "count"),
             bad("notfound", "NOT_FOUND", again=True), case(), bad("hang", "DEADLINE_EXCEEDED"), bad("long", "count"), case(),
             bad("down", "UNAVAILABLE", ticks=2), case(), case()]
    run = stepped(driver, rig, tmp_path / "run", cases)
    good = [int.from_bytes(raw[8:16], "little") for _n, raw in same(run, cases)]
    assert good == list(range(1, 7)), "six good ticks, and no failed one moved seq"
    failing, peers, last, after_failure = set(), set(), set(), False
    for n, ok, log, calls in run["ticks"]:
        assert not ok or cases[n]["mode"] == "ok", "no bad read gives a datagram"
        log = [ln for ln in log if ln != "cl-feed: ready"]
        if ok:
            assert log == (["cl-feed: read ok again"] if failing else [])
            # on a slow host the call of a read that met its deadline may reach the databroker in a later tick
            came = {p for p, _paths in calls}
            now = came - peers if after_failure or not last else came & last
            assert now, "a failed read gives its connection up, a good one keeps it"
            last = now
            failing.clear()
        else:
            assert len(log) <= 1
            for ln in log:
                kind = re.fullmatch(r"cl-feed: read failed \((\w+)\): nothing is sent until a read succeeds", ln).group(1)
                assert kind not in failing, "each kind once a stretch"
                failing.add(kind)
            assert failing
        after_failure = not ok
        peers.update(p for p, _paths in calls)
    assert "127.0.0.1" not in run["err"]


# ============================================================ the program on the real clock

class Held:
    """The stub databroker with the held values, stamped at each read."""

    def __init__(self, driver, rig, directory):
        self.p = subprocess.Popen([*driver, "held", str(CLUSTER), str(rig), str(directory)], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, text=True)
        self.ask(json.dumps(case()["points"]))
        self.target = "127.0.0.1:%d" % int(self.p.stdout.readline())

    def ask(self, line):
        self.p.stdin.write(line + "\n")
        self.p.stdin.flush()

    def hang(self):
        self.ask("hang")
        assert self.p.stdout.readline() == "hanging\n"

    def close(self):
        self.p.stdin.close()
        self.p.wait(WAIT_S)
        self.p.stdout.close()


@pytest.fixture
def broker(driver, rig, tmp_path):
    b = Held(driver, rig, tmp_path)
    try:
        yield b
    finally:
        b.close()


def blocked(pid):
    """For each thread, whether it blocks SIGTERM and SIGINT."""
    out = []
    for t in Path("/proc/%d/task" % pid).iterdir():
        mask = int(re.search(r"SigBlk:\s*(\w+)", (t / "status").read_text()).group(1), 16)
        out.append((bool(mask & 1 << (signal.SIGTERM - 1)), bool(mask & 1 << (signal.SIGINT - 1))))
    return out


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGINT])
def test_a_stop_during_a_read_that_hangs_exits_0_without_the_answer_and_every_thread_blocks_the_signals(rig, broker, tmp_path, sig):
    log = tmp_path / "calls"
    with open(tmp_path / "err", "wb") as err:
        p = subprocess.Popen([str(rig / "cl-feed"), "--config", "c", "--instance", "i", "--databroker", broker.target],
                             env={"CLFEED_STUB": str(log)}, stderr=err)
    try:
        end = time.monotonic() + WAIT_S
        while not log.exists() or "send " not in log.read_text():
            assert p.poll() is None and time.monotonic() < end
            time.sleep(0.01)
        masks = blocked(p.pid)
        assert len(masks) > 1 and set(masks) == {(True, True)}
        broker.hang()
        p.send_signal(sig)
        assert p.wait(WAIT_S / 2) == 0, "the stub still holds its answer back"
    finally:
        if p.poll() is None:
            p.kill()
            p.wait(WAIT_S)
    text = (tmp_path / "err").read_text()
    assert text.splitlines()[0] == "cl-feed: ready"
    assert counts_of(text)["sent"] == log.read_text().count("send ") and log.read_text().endswith("close 1\n")


def test_a_connection_that_takes_longer_to_open_than_a_read_comes_up(rig, broker, tmp_path):
    """A TLS handshake need not fit into one read; reads that end meanwhile leave the channel as it is."""
    log, slow = tmp_path / "calls", SlowPort(int(broker.target.rpartition(":")[2]), 0.3)
    p = subprocess.Popen([str(rig / "cl-feed"), "--config", "c", "--instance", "i", "--databroker", "127.0.0.1:%d" % slow.port],
                         env={"CLFEED_STUB": str(log)}, stderr=subprocess.DEVNULL)
    try:
        end = time.monotonic() + 5.0
        while not log.exists() or "send " not in log.read_text():
            assert p.poll() is None and time.monotonic() < end
            time.sleep(0.01)
        assert slow.connections == 1
    finally:
        p.kill()
        p.wait(WAIT_S)
        slow.close()


SECRET = "sekrit"
GOOD = ["--config", SECRET, "--instance", SECRET]


@pytest.mark.parametrize("argv", [
    [], ["--config", SECRET], ["--instance", SECRET], ["--config", SECRET, "--instance"], ["--config", "", "--instance", SECRET],
    [*GOOD, "--config", SECRET], [*GOOD, "--drive-state", "--drive-state"], [*GOOD, "--drive-state", SECRET],
    [SECRET], [*GOOD, SECRET], [*GOOD, "--feed", "v1"], ["--conf", SECRET, "--instance", SECRET],
    ["--config=" + SECRET], ["--sources", SECRET],
    *([*GOOD, "--databroker", t] for t in (
        SECRET, "", "127.0.0.1", "127.0.0.1:", ":55555", "127.0.0.1:0", "127.0.0.1:65536", "127.0.0.1:5x", "localhost:55555",
        "198.51.100.77:55555", "0.0.0.0:55555", "[::1]:55555", "127.1:55555", "unix:55555", "127.0.0.1:55555/" + SECRET))])
def test_a_refused_argument_exits_2_before_the_library_and_prints_no_value(rig, tmp_path, argv):
    r = subprocess.run([str(rig / "cl-feed"), *argv], env={"CLFEED_STUB": str(tmp_path / "calls")}, capture_output=True, text=True,
                       timeout=WAIT_S)
    assert r.returncode == 2 and r.stdout == "" and r.stderr.startswith("cl-feed: ") and r.stderr.count("\n") == 1
    assert SECRET not in r.stderr and "198.51.100" not in r.stderr and not (tmp_path / "calls").exists()


def test_no_library_one_that_lacks_a_function_and_one_that_refuses_exit_1_with_one_line(rig, tmp_path):
    def run(**env):
        r = subprocess.run([str(tmp_path / "cl-feed"), *GOOD], env=dict(env, CLFEED_STUB=str(tmp_path / "calls")),
                           capture_output=True, text=True, timeout=WAIT_S, cwd=str(rig))
        assert r.returncode == 1 and r.stderr.startswith("cl-feed: ") and r.stderr.count("\n") == 1 and SECRET not in r.stderr
        return r.stderr

    shutil.copy(rig / "cl-feed", tmp_path)
    assert "libcl_score.so cannot be used" in run(), "the one in the working directory is not taken"
    subprocess.run([tss._gcc(), *STUB_FLAGS, "-DNO_SEND", "-o", str(tmp_path / "libcl_score.so"), str(rig / "stub.c")], check=True)
    assert "cl_score_send" in run()
    (tmp_path / "libcl_score.so").unlink()
    shutil.copy(rig / "libcl_score.so", tmp_path)
    line = run(CLFEED_NO_INIT="1")
    assert "--config" in line and "numbers of the service" in line
    line = run(CLFEED_NO_OFFER="1")
    assert all(word in line for word in ("--instance", "already offered", "another user", "guard file", "no room", "README"))


# ============================================================ with S-CORE: the Orin's whole chain

class Wire:
    """The receiver in the Pi's place."""

    def __init__(self, port=0):
        self.addr = tss.loopback()
        self.s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.s.bind((self.addr, port))
        self.s.settimeout(0.2)
        self.port = self.s.getsockname()[1]

    def next(self, good, what):
        """The first datagram from now on that `good` takes, and the port it came from."""
        end = time.monotonic() + WAIT_S
        while time.monotonic() < end:
            try:
                data, peer = self.s.recvfrom(2048)
            except socket.timeout:
                continue
            assert not cf.drop_reasons2(data), data.hex()
            if good(data, peer[1]):
                return data, peer[1]
        raise AssertionError("no datagram " + what())


def masked(data):
    """Without seq, the clock and the age."""
    return data[:8] + data[24:60] + data[62:]


ALL_SLOTS = sum(cf.F2[s] for s in fd.READ2)


def whole(data, _port):
    return int.from_bytes(data[6:8], "little") == ALL_SLOTS


def test_the_chain_under_cl_super_sends_feed_py_s_bytes_survives_each_child_and_leaves_nothing(  # noqa: F811
        box, binaries, cl_feed, cl_super, driver, broker, scripts):  # noqa: F811
    d, wire, ref, bind = scripts.set, Wire(), Wire(), tss.loopback()
    guest = Wire(wire.port)                     # a second receiver, on the same port
    # score-start.sh's own arguments, with this test's ports put in and its directory as the box sees it
    scripts.env.update(FEED_BIND=bind, FEED_TO=wire.addr, FEED_TO2=guest.addr)
    scripts.stop(scripts.start("score"))
    argv = scripts.argv.read_text().splitlines()[2:]
    gw_end = argv.index(";")
    argv[gw_end:gw_end] = ["--port", str(wire.port)]
    argv[-1:-1] = ["--databroker", broker.target]
    argv = [a.replace(str(d), "/srv/" + d.name) for a in argv]
    for src in (cl_super, cl_feed / "cl-feed", binaries / "cl-gw", binaries / "libcl_score.so", SCORE / "orin.json"):
        (d / src.name).unlink(missing_ok=True)
        shutil.copy(src, d / src.name)
    chain = box.start("super", *argv)

    def pids():
        return {name: pid for pid, name in kids(chain.p.pid).items()}

    got, port = wire.next(whole, chain.text)
    there, other = guest.next(lambda data, _p: data[8:16] == got[8:16], chain.text)
    assert there == got and other != port, "the same bytes, from a socket of its own"
    guest.s.close()                             # and from here on it refuses
    first = pids()
    assert set(first) == {"cl-gw", "cl-feed"}
    masks = blocked(first["cl-feed"])
    assert len(masks) > 1 and set(masks) == {(True, True)}, "S-CORE's threads among them"

    py = subprocess.Popen([driver[0], "-I", "-B", str(CLUSTER / "feed.py"), "broker", "--feed", "v2", "--bind", "127.0.0.1", "--to",
                           ref.addr, "--port", str(ref.port), "--databroker", broker.target], stderr=subprocess.DEVNULL)
    try:
        want, _port = ref.next(whole, lambda: "from feed.py")
    finally:
        py.terminate()
        py.wait(WAIT_S)
    assert masked(got) == masked(want)

    wire.next(lambda data, _p: int.from_bytes(data[8:16], "little") > 10, chain.text)
    os.kill(first["cl-feed"], signal.SIGKILL)
    _data, again = wire.next(lambda data, _p: int.from_bytes(data[8:16], "little") <= 10, chain.text)
    assert again == port, "the same gateway, and the new feeder's seq from 1"
    os.kill(first["cl-gw"], signal.SIGKILL)
    wire.next(lambda _d, p: p != port, chain.text)
    last = pids()
    assert set(last) == {"cl-gw", "cl-feed"} and not set(last.values()) & set(first.values())
    assert chain.end(signal.SIGTERM) == 0
    assert not any(alive(k) for k in last.values())
    text = chain.text()
    assert text.count("cl-feed: stopped: ") == 1 and not any(a in text for a in (bind, wire.addr, guest.addr))
    wire.s.close()
    ref.s.close()
