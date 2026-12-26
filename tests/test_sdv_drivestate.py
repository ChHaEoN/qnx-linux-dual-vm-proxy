"""sdv-drive-state (sdv/cpp/drivestate): the engagement and the takeover level, from three Autoware AD API topics to
the databroker, and from there to the cluster's own mode logic.

What is tested, and how:

- Everywhere: the package's files, its pins and its catalogue. With a POSIX shell: the start script with a stand-in.
- With the binaries built from this tree's sources (skipped without them, failed under SDVCPP_REQUIRED=1):
  THE RULES (README D1 to D6) through drive_vectors: every mode, control, transition and MRM state from a fresh start; each
  topic missing; the heartbeat at, below and over its bound; the request held, hidden and ended; and a seeded corpus against
  a model written here from the README's text. Lines that are not of the form.
  THE PROGRAM with a virtual clock against test_sdv_carstate.py's fake databroker: the publishes of a recording and of a live
  pipe, their order, an engaged state taken back and else nothing while there is no value, a refused publish, the ends and the refusals.
  THE DISPLAY. The takeover replay below, through the program, feed.py's v2 datagram and the cluster's C step and mode logic
  (gcc): the cluster shows manual, the autopilot, takeover level 2 and manual again.
- With Docker and the pinned databroker image: the same replay in real time through the real databroker on both catalogues and
  `feed.py broker --feed v2 --drive-state` over UDP on loopback; and an engagement whose automation ended, which the databroker then
  serves without a value.

The replay is made up, in the order Autoware's interface describes. The binaries are amd64's.

What this does NOT show: a run beside Autoware (sdv_drive_node, which makes the lines, has its tests in
test_sdv_scenenode.py); what Autoware publishes when a fault ends a drive; the arm64 binary (its pin is read, never run
here); any timing; any safety property.
"""
import hashlib
import itertools
import json
import os
import random
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

import test_sdv_carstate as tsc
from test_sdv_carstate import bi, broker, grpc_python  # noqa: F401 -- fixtures

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
CPP = REPO / "sdv" / "cpp"
PKG = CPP / "drivestate"
CLUSTER = REPO / "sdv" / "cluster"
CATALOGUE = REPO / "sdv" / "vss" / "drive-state.json"
PROGRAM, VECTORS = "sdv-drive-state", "drive_vectors"
P_ENGAGEMENT, P_LEVEL = "Vehicle.DualVm.DriveState.Engagement", "Vehicle.DualVm.DriveState.TakeoverLevel"
MS, TICK = 1_000_000, 100
STOP, AUTONOMOUS, LOCAL, REMOTE = 1, 2, 3, 4
NORMAL, OPERATING, SUCCEEDED, FAILED = 1, 2, 3, 4
BY_AUTOWARE, BY_HAND = 1, 4                            # ControlModeReport's AUTONOMOUS and MANUAL
MANUAL, ENGAGED, ENDING = [0, 0], [1, 0], [2, 2]          # [engagement, level]
skip_or_fail = tsc.skip_or_fail

_saved = sys.dont_write_bytecode
sys.dont_write_bytecode = True
if str(CLUSTER) not in sys.path:
    sys.path.insert(0, str(CLUSTER))
import clfeed as cf  # noqa: E402
import feed as fd  # noqa: E402

sys.dont_write_bytecode = _saved


@pytest.fixture(scope="module")
def cpp(bi):  # noqa: F811
    """The amd64 binaries of this tree's sources, by name."""
    if not sys.platform.startswith("linux"):
        skip_or_fail("the C++ binaries run in WSL Ubuntu-24.04 only")
    out = {}
    for target, names in ((PROGRAM, (PROGRAM, PROGRAM + "-test")), (VECTORS, (VECTORS,))):
        d = tsc.CACHE_ROOT / "amd64" / target / bi.sources_sha256(target)
        for name in names:
            if not (d / name).is_file():
                skip_or_fail("no %s: python3 sdv/cpp/build_image.py build --arch amd64 --image ID --targets %s --extract" % (d / name, target))
            out[name] = d / name
    return out


# ============================================================ the lines

def beat(t):
    return {"t": t, "type": "heartbeat"}


def mode(t, m, control=True, transition=False):
    return {"t": t, "type": "mode", "mode": m, "control": control, "transition": transition}


def mrm(t, state):
    return {"t": t, "type": "mrm", "state": state}


def control(t, report):
    return {"t": t, "type": "control", "report": report}


def takeover_lines():
    """The takeover: a drive that Autoware ends by itself. Manual; the driver engages; an MRM starts, brings the car to a stop
    and changes the mode to STOP by itself; the driver takes the car (the vehicle reports MANUAL,
    then Autoware's control goes off; the fault stays); then Autoware ends. [lines, what is published
    from each time on]"""
    lines = [mode(0, STOP, False), mrm(0, NORMAL), control(0, BY_HAND), control(4000, BY_AUTOWARE),
             mode(4000, AUTONOMOUS, True, True), mode(4500, AUTONOMOUS), mrm(8000, OPERATING), mode(10000, STOP), mrm(11000, SUCCEEDED),
             control(13000, BY_HAND), mode(13000, STOP, False), {"t": 17000, "type": "end"}]
    lines += [beat(t) for t in range(0, 15001, 100)]
    said = [(0, MANUAL), (4500, ENGAGED), (8000, ENDING), (13000, MANUAL), (15400, None)]
    return sorted(lines, key=lambda x: x["t"]), said


def said_at(said, t):
    return [v for at, v in said if at <= t][-1]


# ============================================================ the package

def test_the_package_its_targets_and_its_files():
    assert json.loads((PKG / "targets.json").read_text(encoding="utf-8")) == {"targets": [PROGRAM, VECTORS]}
    calls = [ln for ln in (PKG / "targets.cmake").read_text(encoding="utf-8").splitlines() if ln and not ln.startswith("#")]
    assert calls == ["sdvcpp_target(sdv-drive-state SOURCES sdv_drive_state.cpp drive_core.cpp drive_clear.cpp)",
                     "sdvcpp_target(drive_vectors SOURCES drive_vectors.cpp drive_core.cpp)"]
    for p in [*PKG.iterdir(), CATALOGUE, Path(__file__)]:
        data = p.read_bytes()
        assert b"\r" not in data and data.endswith(b"\n") and data.isascii(), p.name
    for name in ("drive_core.hpp", "drive_core.cpp"):
        text = (PKG / name).read_text(encoding="ascii")
        assert set(re.findall(r"#include (\S+)", text)) <= {"<cstdint>", "<optional>", '"drive_core.hpp"'}, "the core stands alone"
    readme = " ".join((PKG / "README.md").read_text(encoding="utf-8").split())
    for words in ("D1.", "D2.", "D3.", "D4.", "D5.", "D6.", "What this does not show", "not a safety function", "stack.py"):
        assert words in readme, words


def test_images_json_pins_both_targets_for_both_arches_at_this_trees_sources(bi):  # noqa: F811
    for arch, target in itertools.product(("amd64", "arm64"), (PROGRAM, VECTORS)):
        pin = tsc.images()["cppbuild"]["binaries"][arch][target]
        assert sorted(pin) == ["sha256", "sources_sha256"] and re.fullmatch("[0-9a-f]{64}", pin["sha256"])
        assert pin["sources_sha256"] == bi.sources_sha256(target), "rebuild both arches and pin them again"
        built = tsc.CACHE_ROOT / arch / target / pin["sources_sha256"] / target
        if built.is_file():
            assert hashlib.sha256(built.read_bytes()).hexdigest() == pin["sha256"], (arch, target)


def test_the_catalogue_holds_the_paths_of_two_writers_and_no_generated_one_does():
    def leaves(tree, at=""):
        for name, node in tree.items():
            if "children" in node:
                yield from leaves(node["children"], at + name + ".")
            else:
                yield at + name, node
    got = dict(leaves(json.loads(CATALOGUE.read_text(encoding="ascii"))))
    source = got.pop("Vehicle.DualVm.ParkState.Source")        # sdv-hold's
    assert (source["type"], source["datatype"], source["allowed"]) == ("sensor", "string", ["simulated"])
    assert set(got) == {P_ENGAGEMENT, P_LEVEL}
    for node in got.values():
        assert (node["type"], node["datatype"], node["min"], node["max"]) == ("sensor", "uint8", 0, 2)
    assert fd.PATHS_DRIVE[-2:] == (P_ENGAGEMENT, P_LEVEL)
    src = (PKG / "sdv_drive_state.cpp").read_text(encoding="ascii")
    assert '"%s"' % P_ENGAGEMENT in src and '"%s"' % P_LEVEL in src
    for p in tsc.GEN.glob("vss-databroker*.json"):
        assert "DriveState" not in p.read_text(encoding="utf-8"), p.name + ": then --drive-state needs no second catalogue"


# ============================================================ the start script

def start(tmp_path, over, stdin=subprocess.DEVNULL):
    tsc.need_posix()
    stub = tmp_path / "stub-bin"
    stub.write_text('#!/bin/sh\necho "$@"\n', encoding="ascii")
    stub.chmod(0o755)
    env = dict({"PATH": "/usr/bin:/bin", "DRIVE_BIN": str(stub), "SDV_CONTAINER_CPUSET": "3,5"}, **over)
    return subprocess.run(["sh", str(PKG / "drive-state-start.sh")], stdin=stdin, capture_output=True, text=True, timeout=60,
                          env={k: v for k, v in env.items() if v is not None})


def test_the_start_script_runs_the_reader_under_taskset(tmp_path):
    r = start(tmp_path, {})
    assert (r.returncode, r.stdout) == (0, "live --databroker 127.0.0.1:55555\n"), r
    assert start(tmp_path, {"DRIVE_DATABROKER": "127.0.0.1:4711"}).stdout == "live --databroker 127.0.0.1:4711\n"


@pytest.mark.parametrize("over, words", [
    ({"DRIVE_BIN": None}, "DRIVE_BIN is unset"), ({"DRIVE_BIN": "/nonexistent"}, "not an executable file"),
    ({"SDV_CONTAINER_CPUSET": None}, "is unset"), ({"SDV_CONTAINER_CPUSET": ""}, "set but empty"),
    ({"SDV_CONTAINER_CPUSET": "3-5"}, "not a CPU list"), ({"SDV_CONTAINER_CPUSET": "3,,5"}, "not a CPU list"),
    ({"SDV_CONTAINER_CPUSET": "03"}, "leading zero"), ({"SDV_CONTAINER_CPUSET": "3,3"}, "twice"),
    ({"SDV_CONTAINER_CPUSET": "3,0"}, "holds CPU 0"), ({"SDV_CONTAINER_CPUSET": "4"}, "holds CPU 4")])
def test_the_start_script_refuses_and_starts_nothing(tmp_path, over, words):
    r = start(tmp_path, over)
    assert r.returncode == 2 and r.stdout == "" and words in r.stderr, r


# ============================================================ the rules

def rules(cpp, cases):
    """What drive_vectors answers: a case is a list of lines and times asked for (ints)."""
    text = "".join(json.dumps([s if isinstance(s, str) else "?%d" % s if isinstance(s, int) else json.dumps(s) for s in c]) + "\n" for c in cases)
    p = subprocess.run([str(cpp[VECTORS])], input=text, capture_output=True, text=True, timeout=300)
    assert p.returncode == 0, (p.returncode, p.stderr)
    out = [json.loads(ln) for ln in p.stdout.splitlines()]
    assert len(out) == len(cases)
    return out


def test_every_mode_control_transition_and_mrm_state_from_a_fresh_start(cpp):
    combos = list(itertools.product(range(6), (False, True), (False, True), range(6)))
    cases = [order for m, c, x, s in combos for order in ([beat(0), mode(0, m, c, x), mrm(0, s), 0], [mrm(0, s), mode(0, m, c, x), beat(0), 0])]
    want = []
    for m, c, x, s in combos:
        if m in (0, 5) or s in (0, 5):
            v = None                                     # unknown to the messages
        elif m == AUTONOMOUS and s != NORMAL:
            v = ENDING                                   # control off too: nothing says that a driver has the car
        elif m == STOP and s != NORMAL:
            v = None                                     # nobody is known to drive
        elif m == AUTONOMOUS and c and not x:
            v = ENGAGED
        else:
            v = MANUAL
        want += [[v], [v]]
    assert rules(cpp, cases) == want
    assert [ENGAGED] in want and sum(w == [ENGAGED] for w in want) == 2, "one combination engages"


NOT_A_LINE = " is not of the README's form: do the node or the recording and this program come from one tree?"
H, M, N = beat(0), mode(0, AUTONOMOUS), mrm(0, NORMAL)


@pytest.mark.parametrize("name, steps, want", [
    ("nothing came", [0, 100], [None, None]),
    ("no heartbeat", [M, N, 0], [None]),
    ("no operation mode", [H, N, 0], [None]),
    ("no MRM state", [H, M, 0], [None]),
    ("the heartbeat at its bound and past it", [H, M, N, 300, 301], [ENGAGED, None]),
    ("a silence, then a heartbeat alone", [H, M, N, beat(301), 301], [None]),
    ("one heartbeat lost, the next one late", [H, M, N, beat(100), beat(301), 301], [ENGAGED]),
    ("a silence just short of one", [H, M, N, beat(300), 300], [ENGAGED]),
    ("one state comes back, then the other", [H, M, N, beat(900), mode(901, AUTONOMOUS), 901, mrm(902, NORMAL), 902], [None, ENGAGED]),
    ("both came back before the heartbeat", [H, M, N, mode(800, STOP), mrm(801, NORMAL), beat(900), 900], [MANUAL]),
    ("one that came while the heartbeat was fresh is old", [H, M, N, mode(150, STOP), beat(900), mrm(900, NORMAL), 900], [None]),
    ("a request", [H, M, N, 0, mrm(1, OPERATING), 1], [ENGAGED, ENDING]),
    ("the request outlives the stack's own STOP", [H, M, mrm(0, OPERATING), mode(1, STOP), 1, mrm(2, SUCCEEDED), 2, mrm(3, FAILED), 3],
     [ENDING] * 3),
    ("NORMAL ends it", [H, M, mrm(0, OPERATING), mode(1, STOP), mrm(2, NORMAL), 2], [MANUAL]),
    ("NORMAL ends it in AUTONOMOUS", [H, M, mrm(0, OPERATING), 0, mrm(2, NORMAL), 2], [ENDING, ENGAGED]),
    ("the driver in LOCAL ends it", [H, M, mrm(0, OPERATING), mode(1, LOCAL), 1, mode(2, STOP), 2], [MANUAL, None]),
    ("the driver takes the wheel in AUTONOMOUS", [H, M, mrm(0, OPERATING), mrm(1, SUCCEEDED), 1, control(2, BY_HAND), 2,
                                                  mode(3, AUTONOMOUS, False), 3, beat(200), mrm(200, OPERATING), 200, mrm(201, SUCCEEDED), 201],
     [ENDING] + [MANUAL] * 4),
    ("the driver takes the wheel in STOP", [H, M, mrm(0, OPERATING), mode(1, STOP), 1, control(2, BY_HAND), 2, mode(3, STOP, False), 3],
     [ENDING, MANUAL, MANUAL]),
    ("Autoware says so before the vehicle's report comes", [H, M, mrm(0, OPERATING), mode(1, AUTONOMOUS, False), 1, control(2, BY_HAND), 2],
     [ENDING, MANUAL]),
    ("control goes off alone in AUTONOMOUS", [H, M, mrm(0, OPERATING), mode(1, AUTONOMOUS, False), 1, mrm(2, SUCCEEDED), 2], [ENDING] * 2),
    ("control goes off alone in STOP", [H, M, mrm(0, OPERATING), mode(1, STOP), mode(2, STOP, False), 2], [ENDING]),
    ("STOP and control off in one message", [H, M, mrm(0, OPERATING), mode(1, STOP, False), 1], [ENDING]),
    ("control goes off alone, then an MRM", [H, M, N, 0, mode(1, AUTONOMOUS, False), 1, mrm(2, OPERATING), 2], [ENGAGED, MANUAL, ENDING]),
    ("the transition manager alone starts again", [H, M, mrm(0, OPERATING), control(1, BY_AUTOWARE), mode(2, STOP, False), 2,
                                                   mode(3, STOP), 3], [ENDING] * 2),
    ("the vehicle's interface falls silent", [H, M, mrm(0, OPERATING), control(1, BY_AUTOWARE), beat(300), beat(600), 600], [ENDING]),
    ("the driver gives the car back to an MRM", [H, M, mrm(0, OPERATING), control(1, BY_HAND), mode(1, AUTONOMOUS, False), 1,
                                                 control(2, BY_AUTOWARE), 2, mode(3, AUTONOMOUS), 3], [MANUAL, ENDING, ENDING]),
    ("the driver has the car, then its interface is not ready", [H, M, mrm(0, OPERATING), control(1, BY_HAND), 1, control(2, 6), 2],
     [MANUAL, ENDING]),
    ("an older word of Autoware's comes after the report", [H, M, mrm(0, OPERATING), control(1, BY_HAND), 1, mode(2, AUTONOMOUS), 2,
                                                            mode(3, AUTONOMOUS, False), 3], [MANUAL, ENDING, ENDING]),
    ("a MANUAL from before the request does not end it", [H, control(0, BY_HAND), M, mrm(10, OPERATING), 10, mode(20, STOP), 20,
                                                          mode(30, STOP, False), 30], [ENDING] * 3),
    ("the next report undoes it too", [H, M, mrm(0, OPERATING), control(1, BY_HAND), mode(2, AUTONOMOUS), 2, control(3, BY_HAND), 3],
     [ENDING, MANUAL]),
    ("an unknown mode takes nothing from the driver", [H, M, mrm(0, OPERATING), control(1, BY_HAND), mode(2, 0), mode(3, STOP, False), 3], [MANUAL]),
    ("the driver takes the car while Autoware is silent", [H, M, mrm(0, OPERATING), 400, control(500, BY_HAND), 500, beat(900),
                                                           mode(901, STOP, False), mrm(901, OPERATING), 901], [ENDING, None, MANUAL]),
    ("engaged ends with the report", [H, M, N, 0, control(1, BY_HAND), 1], [ENGAGED, MANUAL]),
    ("a report of no driver engages nothing and ends nothing", [H, M, N, control(1, BY_AUTOWARE), 1, control(2, 0), 2], [ENGAGED] * 2),
    ("a new Autoware says off before the vehicle has reported", [H, M, mrm(0, OPERATING), beat(900), mode(901, STOP, False), 901,
                                                                 mrm(902, OPERATING), 902], [ENDING] * 2),
    ("a driver takes the car from the new Autoware", [H, M, mrm(0, OPERATING), beat(900), mode(901, STOP), mrm(901, OPERATING), 901,
                                                      control(902, BY_HAND), 902], [ENDING, MANUAL]),
    ("an MRM that starts under the driver", [H, control(0, BY_HAND), mode(0, AUTONOMOUS, False, True), mrm(0, OPERATING), 0], [MANUAL]),
    ("the same from a source without the report", [H, mode(0, AUTONOMOUS, False, True), mrm(0, OPERATING), 0], [ENDING]),
    ("this program starts while an MRM stands", [H, mode(0, STOP), mrm(0, SUCCEEDED), 0, mrm(1, FAILED), 1, mrm(2, NORMAL), 2],
     [None, None, MANUAL]),
    ("REMOTE ends it", [H, M, mrm(0, FAILED), mode(1, REMOTE), 1], [MANUAL]),
    ("Autoware dies in the middle of it", [H, M, mrm(0, OPERATING), 300, 301, 60000], [ENDING] * 3),
    ("it runs again and still reports it", [H, M, mrm(0, OPERATING), beat(400), 400, mode(400, STOP), mrm(400, OPERATING), 400], [ENDING] * 2),
    ("it runs again and reports NORMAL", [H, M, mrm(0, OPERATING), beat(400), 400, mrm(401, NORMAL), 401, mode(402, STOP), 402],
     [ENDING, None, MANUAL]),
    ("a silence in which the driver took over", [H, M, mrm(0, OPERATING), beat(400), mode(400, LOCAL), mrm(400, OPERATING), 400], [MANUAL]),
    ("an unknown state ends nothing", [H, M, mrm(0, OPERATING), mrm(1, 9), 1, mode(2, 0), 2, mrm(2, OPERATING), 2], [ENDING] * 3),
    ("an unknown MRM state asks for nothing", [H, M, mrm(0, 9), mode(1, STOP), 1, mrm(1, NORMAL), 1], [None, MANUAL]),
    ("the stack's STOP comes before the MRM state", [H, M, N, mode(10, STOP), 10, mrm(310, OPERATING), 310], [MANUAL, ENDING]),
    ("an MRM state long after a STOP", [H, M, N, mode(10, STOP), beat(200), mrm(311, OPERATING), 311], [None]),
    ("a STOP by the driver, then an MRM state", [H, M, N, control(9, BY_HAND), mode(10, STOP, False), mrm(11, OPERATING), 11], [MANUAL]),
    ("the driver takes the car after the STOP", [H, M, N, mode(10, STOP), control(11, BY_HAND), mrm(12, OPERATING), 12, control(13, 0), 13],
     [MANUAL, None]),
    ("STOP, then the driver, then an MRM state", [H, M, N, mode(10, STOP), mode(11, LOCAL), mode(12, STOP), mrm(13, OPERATING), 13], [None]),
    ("a request and no heartbeat ever", [M, mrm(0, OPERATING), 0], [None]),
    ("an MRM state at a start, then AUTONOMOUS", [H, mode(0, STOP), mrm(0, OPERATING), 0, mode(1, AUTONOMOUS), 1], [None, ENDING]),
    ("a request shorter than a tick", [H, M, N, mrm(1, OPERATING), mode(1, STOP), 1], [ENDING]),
], ids=lambda x: x.replace(" ", "-") if isinstance(x, str) else "")
def test_known_answers(cpp, name, steps, want):
    assert rules(cpp, [steps]) == [want], name


def test_no_order_lets_a_report_from_before_the_request_end_it(cpp):
    """Every order of five messages: a request that stands ends only with NORMAL, LOCAL or REMOTE, or with a report MANUAL that is the
    message itself. The rules are asked after each message, so the one that ended it is known."""
    said = [lambda t: control(t, BY_HAND), lambda t: control(t, BY_AUTOWARE), lambda t: control(t, 6), lambda t: mode(t, AUTONOMOUS),
            lambda t: mode(t, AUTONOMOUS, False), lambda t: mode(t, STOP), lambda t: mode(t, STOP, False), lambda t: mode(t, LOCAL),
            lambda t: mrm(t, NORMAL), lambda t: mrm(t, OPERATING), lambda t: beat(t + 400)]
    orders = list(itertools.product(range(len(said)), repeat=5))
    cases = [[H, *(y for n, i in enumerate(order) for y in ((lambda x: (x, x["t"]))(said[i](1 + 500 * n))))] for order in orders]
    ended = 0
    for order, got in zip(orders, rules(cpp, cases)):
        for i, was, now in zip(order[1:], got, got[1:]):
            if was == ENDING != now:
                ended += 1
                assert i in (0, 7, 8), (order, got)
    assert ended > 1000


class Model:
    """README's D1 to D6, on their own terms: it keeps every line and looks back over them."""

    def __init__(self):
        self.lines = []

    def at(self, now):
        beats = [x["t"] for x in self.lines if x["type"] == "heartbeat"]
        if beats and self.requested():
            return ENDING
        if not beats or now - beats[-1] > 300:
            return None
        silences = [(a, b) for a, b in zip(beats, beats[1:]) if b - a > 300]
        held = {}
        for i, x in enumerate(self.lines):               # what a later silence did not take away
            if x["type"] not in ("mode", "mrm"):         # the vehicle's report is not Autoware's: a silence leaves it
                continue
            before = [y["t"] for y in self.lines[:i] if y["type"] == "heartbeat"]
            lost = any(x["t"] - a <= 300 and (not before or before[-1] <= a) for a, _b in silences)
            held[x["type"]] = (x, lost)
        if set(held) != {"mode", "mrm"} or any(lost for _x, lost in held.values()):
            return None
        m, s = held["mode"][0], held["mrm"][0]["state"]
        if not 1 <= m["mode"] <= 4 or not 1 <= s <= 4:
            return None
        if s != NORMAL and not self.driver(self.lines):
            return None
        return ENGAGED if m["mode"] == AUTONOMOUS and m["control"] and not m["transition"] and not self.driver(self.lines) else MANUAL

    @staticmethod
    def driver(lines):
        """Who has the car after these lines: the last mode is LOCAL or REMOTE and no silence took it away, or the last report is
        MANUAL and no mode message after it says that Autoware's control is on."""
        beats = [x["t"] for x in lines if x["type"] == "heartbeat"]
        modes = [(i, x) for i, x in enumerate(lines) if x["type"] == "mode"]
        if modes and modes[-1][1]["mode"] in (LOCAL, REMOTE):
            i, x = modes[-1]
            before = [y["t"] for y in lines[:i] if y["type"] == "heartbeat"]
            if not any(b - a > 300 and x["t"] - a <= 300 and (not before or before[-1] <= a) for a, b in itertools.pairwise(beats)):
                return True
        reports = [(i, x["report"]) for i, x in enumerate(lines) if x["type"] == "control"]
        if not reports or reports[-1][1] != BY_HAND:
            return False
        return not any(x["control"] for i, x in modes if i > reports[-1][0] and 1 <= x["mode"] <= 4)

    def requested(self):
        silences = [(a, b) for a, b in itertools.pairwise([x["t"] for x in self.lines if x["type"] == "heartbeat"]) if b - a > 300]
        m = s = 0
        t_m = t_s = None
        on, last, left = False, None, None
        for i, x in enumerate(self.lines):
            driver = self.driver(self.lines[:i + 1])
            if x["type"] == "heartbeat":
                if (last, x["t"]) in silences:
                    m = 0 if t_m is not None and t_m - last <= 300 else m
                    s = 0 if t_s is not None and t_s - last <= 300 else s
                last = x["t"]
                continue
            if x["type"] == "mode":
                if m == AUTONOMOUS != x["mode"] and not self.driver(self.lines[:i]):
                    left = x["t"]
                m, t_m = x["mode"], x["t"]
            elif x["type"] == "mrm":
                s, t_s = x["state"], x["t"]
            left = None if driver else left
            if s == NORMAL or driver:
                on = False
            elif (m == AUTONOMOUS or (left is not None and x["t"] - left <= 300)) and s in (OPERATING, SUCCEEDED, FAILED):
                on = True
        return on


def test_a_seeded_corpus_against_the_readmes_rules(cpp):
    rng = random.Random(20261224)
    cases, want = [], []
    for _ in range(3000):
        t, steps, answers, model = 0, [], [], Model()
        for _ in range(rng.randrange(4, 40)):
            t += rng.choice([1, 40, 100, 100, 100, 299, 300, 301, 450])
            x = rng.choice([beat(t), beat(t), beat(t), control(t, rng.choice([BY_HAND, BY_HAND, BY_AUTOWARE, 0, 5, 6])),
                            mode(t, rng.choice([1, 2, 2, 2, 3, 4, 0, 7]), rng.random() < 0.8, rng.random() < 0.2),
                            mrm(t, rng.choice([1, 1, 2, 3, 4, 0, 9]))])
            steps.append(x)
            model.lines.append(x)
            for ask in (t, t + 300):
                if ask == t or rng.random() < 0.2:
                    steps.append(ask)
                    answers.append(model.at(ask))
        cases.append(steps)
        want.append(answers)
    got = rules(cpp, cases)
    for c, g, w in zip(cases, got, want):
        assert g == w, c
    seen = [v for w in want for v in w]
    assert all(seen.count(v) > 300 for v in (None, MANUAL, ENGAGED, ENDING)), "each answer is reached"


@pytest.mark.parametrize("line", [
    "", "x", "[]", "{}", '{"t":1}', '{"type":"heartbeat"}', '{"t":1.0,"type":"heartbeat"}', '{"t":-1,"type":"heartbeat"}',
    '{"t":"1","type":"heartbeat"}',
    '{"t":1,"type":"heartbeat","seq":1}', '{"t":1,"type":"beat"}', '{"t":1,"type":"end","x":0}', '{"t":4398046511105,"type":"end"}',
    '{"t":1,"type":"mode","mode":2}', '{"t":1,"type":"mode","mode":2,"control":1,"transition":false}',
    '{"t":1,"type":"mode","mode":256,"control":true,"transition":false}', '{"t":1,"type":"mode","mode":2,"control":true,"transition":null}',
    '{"t":1,"type":"mode","mode":2,"control":true,"transition":false,"x":1}', '{"t":1,"type":"mode","mode":true,"control":true,"transition":false}',
    '{"t":1,"type":"mrm"}', '{"t":1,"type":"mrm","state":-1}', '{"t":1,"type":"mrm","state":65536}', '{"t":1,"type":"mrm","state":1,"behavior":1}',
    '{"t":1,"type":"control"}', '{"t":1,"type":"control","report":256}', '{"t":1,"type":"control","report":true}',
    '{"t":1,"type":"control","report":4,"x":1}', '{"t":1,"t":2,"type":"heartbeat"}', '{"t":1,"type":"heartbeat"}' + " " * 256])
def test_a_line_not_of_the_form_is_refused(cpp, line):
    assert rules(cpp, [[line]]) == [["refused"]]


# ============================================================ the program

class Clock:
    """The virtual clock's other end: time moves at each sleep, and `at` {ms: call} is called when it gets there."""

    def __init__(self, start_ms=5000, at=None):
        self.start, self.ns, self.at = start_ms, start_ms * MS, dict(at or {})
        self.ours, self.theirs = socket.socketpair()
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        with self.ours.makefile("rwb", buffering=0) as f:
            for line in f:
                if line == b"now\n":
                    f.write(b"%d %d\n" % (self.ns, 1_800_000_000 * 1000 * MS + self.ns))
                    continue
                self.ns += int(line.split()[1])
                for t in sorted(t for t in self.at if t * MS <= self.ns):
                    self.at.pop(t)()
                f.write(b"ok\n")


def launch(cpp, args, clock, stdin=subprocess.DEVNULL):
    p = subprocess.Popen([str(cpp[PROGRAM + "-test"]), *args], stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                         env=dict(tsc.ENV, SDVCPP_CLOCK_FD=str(clock.theirs.fileno())), pass_fds=(clock.theirs.fileno(),))
    clock.theirs.close()
    return p


def events(text):
    return [json.loads(ln) for ln in text.splitlines()]


def recording(tmp_path, lines):
    p = tmp_path / "recording.jsonl"
    p.write_text("".join(json.dumps(x) + "\n" for x in lines), encoding="ascii")
    return str(p)


def replayed(cpp, broker, tmp_path, lines):  # noqa: F811
    """The replay's events and its publishes, [path, value] in order; again when the loaded host missed a call's deadline."""
    for _ in range(10):
        broker.new()
        p = launch(cpp, ["replay", "--recording", recording(tmp_path, lines), "--databroker", broker.target], Clock())
        out, err = p.communicate(timeout=300)
        assert (p.returncode, err) == (0, ""), err
        ev, new = events(out), broker.new()
        if ev[-1]["failed"] == 0:
            assert all((r["kind"] == "uint32" or (r["kind"], r["path"]) == (None, P_ENGAGEMENT)) and not r["has_ts"] for r in new)
            return ev, [[r["path"], r["value"]] for r in new]
    pytest.fail("ten replays, and in each a publish to a loopback databroker missed its deadline")


def test_the_takeover_replay_publishes_each_tick_level_engagement_level_and_nothing_without_a_heartbeat(cpp, broker, tmp_path):  # noqa: F811
    lines, said = takeover_lines()
    ev, published = replayed(cpp, broker, tmp_path, lines)
    want = [said_at(said, t) for t in range(0, 17001, TICK)]
    order = []
    for before, v in zip([MANUAL] + want, want):
        if v:                                            # where the level falls, the engagement goes first
            order += [[P_LEVEL, v[1]]] * (v[1] >= before[1]) + [[P_ENGAGEMENT, v[0]], [P_LEVEL, v[1]]]
    assert published == order
    assert [e["event"] for e in ev] == ["start"] + ["state"] * 4 + ["no-value", "stop"]
    assert [[e["engagement"], e["level"]] for e in ev if e["event"] == "state"] == [v for _t, v in said if v]
    assert ev[-1] == {"event": "stop", "published": sum(v is not None for v in want), "failed": 0, "no_value": want.count(None)}
    # what a reader between any two publishes finds
    held = {}
    for path, value in published:
        held[path] = value
        if len(held) == 2:
            assert held[P_ENGAGEMENT] != 2 or held[P_LEVEL] == 2, "a request without its level"


@pytest.mark.parametrize("missing", ["heartbeat", "mode", "mrm"])
def test_a_topic_that_never_comes_means_no_publish_at_all(cpp, broker, tmp_path, missing):  # noqa: F811
    lines = [x for x in takeover_lines()[0] if x["type"] != missing]
    ev, published = replayed(cpp, broker, tmp_path, lines)
    assert published == [] and [e["event"] for e in ev] == ["start", "no-value", "stop"]


def test_a_live_pipe_a_late_line_and_the_nodes_end(cpp, broker):  # noqa: F811
    """The states come at 6 s; the heartbeats stop reaching the program at 7 s, though lines written then name older times; the
    pipe closes at 9 s."""
    launched = threading.Event()                         # a busy PC may ask the clock before launch() has returned here

    def write(*lines):
        def go():
            assert launched.wait(60)
            p.stdin.write("".join(json.dumps(x) + "\n" for x in lines))
            p.stdin.flush()
        return go
    at = {t: write(beat(t)) for t in range(6100, 7000, 100)}
    at[6000] = write(beat(6000), mode(6000, AUTONOMOUS), mrm(6000, NORMAL))
    at[8000] = write(beat(6950), beat(7000))             # they lay in the pipe for a second
    at[9000] = lambda: p.stdin.close()
    clock = Clock(5000, at)
    p = launch(cpp, ["live", "--databroker", broker.target], clock, stdin=subprocess.PIPE)
    launched.set()
    assert p.wait(timeout=300) == 0, p.stderr.read()
    ev = events(p.stdout.read())
    assert [e["event"] for e in ev if not e["event"].startswith("publish")] == ["start", "no-value", "state", "no-value", "stop"]
    assert [[e["engagement"], e["level"]] for e in ev if e["event"] == "state"] == [ENGAGED]
    assert ev[-1]["published"] + ev[-1]["failed"] in range(12, 15) and clock.ns < 9200 * MS
    wrote = [r["value"] for r in broker.new() if r["path"] == P_ENGAGEMENT]
    assert wrote[-1] is None and set(wrote[:-1]) == {1}, "taken back once, when the state is no longer known"


@pytest.mark.parametrize("text, why", [
    ('{"t":5000,"type":"beat"}\n', "line 1" + NOT_A_LINE),
    ('{"t":5000,"type":"heartbeat"}\n{"t":4999,"type":"heartbeat"}\n', "line 2 is earlier than the line before it"),
    ('{"t":99999999,"type":"heartbeat"}\n', "a line is later than this host's monotonic clock"),
    ("x" * 257, "a line is longer than the README's form")])
def test_a_wrong_line_ends_a_live_run_and_publishes_nothing_more(cpp, broker, text, why):  # noqa: F811
    p = launch(cpp, ["live", "--databroker", broker.target], Clock(), stdin=subprocess.PIPE)
    p.stdin.write(text)
    p.stdin.flush()
    assert p.wait(timeout=300) == 1 and p.stderr.read() == "sdv-drive-state: %s\n" % why
    p.stdin.close()
    assert broker.new() == []


def test_a_refused_publish_leaves_out_the_rest_of_its_tick_and_the_paths_come_back(cpp, broker, tmp_path):  # noqa: F811
    broker.refuse([P_ENGAGEMENT])
    lines = [beat(t) for t in range(0, 2001, 100)]
    lines[1:1] = [mode(0, AUTONOMOUS), mrm(0, NORMAL)]
    p = launch(cpp, ["replay", "--recording", recording(tmp_path, lines), "--databroker", broker.target],
               Clock(at={6000: lambda: broker.refuse([])}))
    out, err = p.communicate(timeout=300)
    ev = events(out)
    assert (p.returncode, err) == (0, "")
    assert ev[-1]["failed"] >= 10 and ev[-1]["published"] >= 1 and ev[-1]["failed"] + ev[-1]["published"] == 21
    assert "publish-failed" in [e["event"] for e in ev] and "publish-ok" in [e["event"] for e in ev] and broker.target not in out
    first = [r["path"] for r in broker.new()]
    assert first[:10] == [P_LEVEL] * 10, "the level alone while the engagement was refused"


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGINT])
def test_a_signal_ends_the_deployed_binary_with_its_counts(cpp, sig):
    p = subprocess.Popen([str(cpp[PROGRAM]), "live", "--databroker", "127.0.0.1:1"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, text=True, env=tsc.ENV)
    assert json.loads(p.stdout.readline()) == {"event": "start"}
    p.send_signal(sig)
    out, err = p.communicate(timeout=60)
    assert (p.returncode, err) == (0, "") and events(out)[-1]["event"] == "stop" and events(out)[-1]["published"] == 0


def test_the_command_line_and_the_recording_are_refused_without_their_values(cpp, bi, tmp_path):  # noqa: F811
    def ran(*args):
        p = subprocess.run([str(cpp[PROGRAM]), *args], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60, env=tsc.ENV)
        return p.returncode, p.stdout, p.stderr.splitlines()[-1] if p.stderr else ""
    assert ran("--sources") == (0, bi.sources_sha256(PROGRAM) + "\n", "")
    good = recording(tmp_path, [beat(0)])
    for args in ([], ["play"], ["replay"], ["replay", "--recording"], ["live", "--recording", good], ["live", "--x", "1"],
                 ["live", "--databroker", "127.0.0.1:1", "--databroker", "127.0.0.1:1"], ["live", "--databroker", "192.0.2.1:55555"],
                 ["live", "--databroker", "localhost:55555"], ["live", "--databroker", "127.0.0.1"]):
        code, out, err = ran(*args)
        assert (code, out) == (2, "") and "192.0.2.1" not in err, args
    empty, bad = tmp_path / "empty", tmp_path / "bad"
    empty.write_bytes(b"")
    bad.write_text(json.dumps(beat(0)) + "\n\n", encoding="ascii")
    for path, why in ((empty, "the recording holds no line"), (bad, "line 2" + NOT_A_LINE),
                      (tmp_path / "none", "the recording: missing")):
        assert ran("replay", "--recording", str(path)) == (1, "", "sdv-drive-state: " + why)


# ============================================================ what the cluster shows

SHOWN_C = r"""
#include <inttypes.h>
#include <stdio.h>
#include <string.h>
#include "cl_app.h"
#include "cl_mode.h"
int main(void)
{
	static char hex[400];
	cl_step step;
	cl_mode mode;
	uint64_t now, gap = 0;

	cl_step_init(&step);
	cl_mode_init(&mode);
	while (scanf("%" SCNu64 " %399s", &now, hex) == 2) {
		unsigned char b[200];
		size_t n = strcmp(hex, "-") ? strlen(hex) / 2 : 0, i;
		cl_mode_in in;
		for (i = 0; i < n; i++) {
			unsigned v;
			sscanf(hex + 2 * i, "%2x", &v);
			b[i] = (unsigned char)v;
		}
		if (n) {
			uint64_t since;
			cl_tick(&step, now);
			since = cl_step_since_accepted(&step);
			if (cl_feed_step(&step, now, b, n) == CL_FEED_OK && since > gap)
				gap = since;
		}
		cl_tick(&step, now);
		memset(&in, 0, sizeof in);
		in.primary = step.state;
		in.since_accepted_ms = cl_step_since_accepted(&step);
		in.since_rejected_ms = cl_step_since_rejected(&step);
		in.longest_gap_ms = gap;
		gap = 0;
		mode = cl_mode_step(mode, &in, now);
		printf("%d %d %d\n", mode.source, mode.drive, (mode.missing & CL_MODE_MISS_AUTOPILOT) != 0);
	}
	return 0;
}
"""
PRIMARY = 2
SHOWS_MANUAL, SHOWS_AUTO, SHOWS_TAKEOVER = (0, 0), (1, 0), (3, 0)        # (cl_mode.h's drive, the autopilot named missing)
SHOWS_LOST = (0, 1)


def shown(tmp_path, steps):
    """What the cluster's C shows after each (ms, datagram or None): (source, (drive, the autopilot missing))."""
    if shutil.which("gcc") is None:
        skip_or_fail("no gcc")
    (tmp_path / "shown.c").write_text(SHOWN_C, encoding="ascii")
    r = subprocess.run(["gcc", "-std=c99", "-Wall", "-Wextra", "-Werror", "-ffp-contract=off", "-I", str(CLUSTER), "-o", str(tmp_path / "shown"),
                        str(tmp_path / "shown.c"), *[str(CLUSTER / n) for n in ("cl_step.c", "cl_feed.c", "cl_mode.c")], "-lm"],
                       capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stderr
    p = subprocess.run([str(tmp_path / "shown")], input="".join("%d %s\n" % (t, d.hex() if d else "-") for t, d in steps), capture_output=True,
                       text=True, timeout=300, check=True)
    out = [tuple(map(int, ln.split())) for ln in p.stdout.splitlines()]
    assert len(out) == len(steps)
    return [(s, (d, m)) for s, d, m in out]


def changes(values):
    return [v for v, _ in itertools.groupby(values)]


def fed(ticks):
    """feed.py's datagrams of these ticks: each the [engagement, level] the databroker was last given, and its age in ms."""
    out, now = [], 1_800_000_000 * 1000 * MS
    for seq, (state, age) in enumerate(ticks, 1):
        points = [fd.Point("float", 10.0, now - 10 * MS), fd.Point("float", 0.0, now - 10 * MS), fd.Point("float", 0.0, now - 10 * MS),
                  fd.Point("int32", 1, now - 10 * MS), fd.Point("bool", False, now)] + [fd.Point(None, None, None)] * 6
        points += [fd.Point("uint32" if v is not None else None, v, now - age * MS) for v in state] if state else [fd.Point(None, None, None)] * 2
        out.append(fd.pack2(points, seq, now, seq * TICK * MS))
    return out


def test_the_takeover_replay_drives_the_clusters_takeover_display(cpp, broker, tmp_path):  # noqa: F811
    lines, _said = takeover_lines()
    ev, published = replayed(cpp, broker, tmp_path, lines)
    per_tick = [[e, after] for (path, e), (_level, after) in zip(published, published[1:]) if path == P_ENGAGEMENT]
    ticks = [(v, 10) for v in per_tick]
    ticks += [(per_tick[-1], 10 + TICK * k) for k in range(1, 1 + ev[-1]["no_value"])]          # nothing new: it ages
    steps = [(TICK * k, d) for k, d in enumerate(fed(ticks))]
    got = shown(tmp_path, steps)
    live = [what for source, what in got if source == PRIMARY]
    assert changes(live)[:4] == [SHOWS_MANUAL, SHOWS_AUTO, SHOWS_TAKEOVER, SHOWS_MANUAL], changes(live)
    at = {t: what for (t, _d), (_s, what) in zip(steps, got)}
    assert at[4400] == SHOWS_MANUAL and at[4500] == SHOWS_AUTO and at[7900] == SHOWS_AUTO
    assert all(at[t] == SHOWS_TAKEOVER for t in range(8000, 13000, TICK)), "through the stack's own STOP and MRM_SUCCEEDED"
    assert at[13000] == SHOWS_MANUAL


def test_autoware_ending_while_engaged_is_shown_as_an_autopilot_that_is_not_known(cpp, broker, tmp_path):  # noqa: F811
    lines = [beat(t) for t in range(0, 5001, 100)]
    lines[1:1] = [mode(0, AUTONOMOUS), mrm(0, NORMAL)]
    ev, published = replayed(cpp, broker, tmp_path, lines + [{"t": 8000, "type": "end"}])
    assert published[-1] == [P_ENGAGEMENT, None] and set(map(tuple, published[:-1])) == {(P_LEVEL, 0), (P_ENGAGEMENT, 1)}
    assert ev[-1]["no_value"] == 27
    ticks = [(ENGAGED, 10)] * ev[-1]["published"] + [([None, 0], 10 + TICK * k) for k in range(1, 28)]
    got = shown(tmp_path, [(TICK * k, d) for k, d in enumerate(fed(ticks))])
    assert changes([what for source, what in got if source == PRIMARY]) == [SHOWS_AUTO, SHOWS_LOST]


def test_autoware_dying_in_the_middle_of_a_takeover_request_leaves_it_on_the_cluster(cpp, broker, tmp_path):  # noqa: F811
    lines = [beat(t) for t in range(0, 5001, 100)]
    lines[1:1] = [mode(0, AUTONOMOUS), mrm(0, NORMAL)]
    lines.insert(next(k for k, x in enumerate(lines) if x["t"] == 4000), mrm(4000, OPERATING))
    ev, published = replayed(cpp, broker, tmp_path, lines + [{"t": 20000, "type": "end"}])
    assert ev[-1]["no_value"] == 0 and published[-3:] == [[P_LEVEL, 2], [P_ENGAGEMENT, 2], [P_LEVEL, 2]]
    ticks = [([e, 2 if e == 2 else 0], 10) for path, e in published if path == P_ENGAGEMENT]
    assert len(ticks) == 201
    got = shown(tmp_path, [(TICK * k, d) for k, d in enumerate(fed(ticks))])
    assert changes([what for source, what in got if source == PRIMARY]) == [SHOWS_AUTO, SHOWS_TAKEOVER]


# ============================================================ the pinned databroker

@pytest.fixture
def databroker(tmp_path):
    """The pinned databroker on the planning simulation's generated catalogue and the drive state's beside it."""
    tsc.docker_ok()
    cat = tsc.GEN / "vss-databroker-planning-sim.json"
    if not cat.is_file():
        skip_or_fail("no generated catalogue at %s (python3 sdv/vss/generate.py)" % cat)
    u = tsc.images()["upstream"]["kuksa-databroker"]
    ref = "%s@%s" % (u["repo"], u["index_digest"])
    if subprocess.run(["docker", "image", "inspect", ref], capture_output=True, timeout=60).returncode != 0:
        skip_or_fail("the pinned databroker image is not in the local store (nothing is pulled)")
    stage = tmp_path / "in"
    stage.mkdir()
    shutil.copyfile(cat, stage / "vss-databroker.json")
    shutil.copyfile(CATALOGUE, stage / "drive-state.json")
    name = "sdv-drivestate-test-%d" % os.getpid()
    run = subprocess.run(["docker", "run", "-d", "--rm", "--pull=never", "--name", name, "--read-only", "-v", "%s:/in:ro" % stage, "-p",
                          "127.0.0.1::55555", ref, "--vss", "/in/vss-databroker.json,/in/drive-state.json", "--address", "0.0.0.0", "--insecure"],
                         capture_output=True, text=True, timeout=300)
    assert run.returncode == 0, run.stderr[-1500:]
    try:
        end = time.monotonic() + 120
        while "Listening on" not in "".join(subprocess.run(["docker", "logs", name], capture_output=True, text=True, timeout=30).stdout):
            assert time.monotonic() < end, "the databroker does not listen"
            time.sleep(0.2)
        out = subprocess.run(["docker", "port", name, "55555/tcp"], capture_output=True, text=True, timeout=30).stdout
        yield "127.0.0.1:%s" % re.search(r"127\.0\.0\.1:(\d+)", out).group(1)
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=120)


def test_the_replay_in_real_time_through_the_databroker_and_the_feeder(cpp, grpc_python, databroker, tmp_path):  # noqa: F811
    lines, _said = takeover_lines()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as rx:
        rx.bind(("127.0.0.1", 0))
        rx.settimeout(60)
        feeder = subprocess.Popen([grpc_python, "-I", "-B", str(CLUSTER / "feed.py"), "broker", "--bind", "127.0.0.1", "--to", "127.0.0.1",
                                   "--port", str(rx.getsockname()[1]), "--feed", "v2", "--drive-state", "--databroker", databroker],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            first = cf.decode2(rx.recv(2048))
            assert first.value("engage") is None and first.value("takeover") is None, "no producer: no value"
            program = subprocess.Popen([str(cpp[PROGRAM]), "replay", "--recording", recording(tmp_path, lines), "--databroker", databroker],
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=tsc.ENV)
            got = []
            while program.poll() is None:
                got.append(cf.decode2(rx.recv(2048)))
            out, err = program.communicate(timeout=60)
            assert (program.returncode, err) == (0, ""), err
        finally:
            feeder.send_signal(signal.SIGTERM)
            _out, said = feeder.communicate(timeout=60)
    assert events(out)[-1]["published"] > 0
    states = changes([(f.value("engage"), f.value("takeover")) for f in got])
    # a tick that a loaded host misses may make a value absent for a while: the order is what is held
    known = changes([s for s in states if s != (None, None)])
    assert known == [(0, 0), (1, 0), (2, 2), (0, 0)] and states[-1] == (None, None), states
    assert "read_failed" in said


# The feeder's own reader while the program runs, and once after its end: each change of (engagement, takeover level).
WATCH = """
import json, subprocess, sys, time
sys.path.insert(0, sys.argv[1])
import feed
reader = feed.GetValuesReader(sys.argv[2], deadline_ms=2000, feed=feed.DRIVE)
seen = []
def look():
    now = [p.value for p in reader.read()[-2:]]
    if not seen or seen[-1] != now:
        seen.append(now)
look()
program = subprocess.Popen(sys.argv[3:], stdout=subprocess.PIPE, text=True)
while program.poll() is None:
    look()
    time.sleep(0.02)
look()
print(json.dumps({"rc": program.returncode, "seen": seen, "stop": json.loads(program.stdout.read().splitlines()[-1])}))
"""


def test_the_databroker_takes_an_engagement_back_and_the_feeders_reader_finds_no_value(cpp, grpc_python, databroker, tmp_path):  # noqa: F811
    """The heartbeat ends while engaged. No reader's age bound is in this: a value that is only old would still be read."""
    lines = [beat(t) for t in range(0, 1501, 100)]
    lines[1:1] = [mode(0, AUTONOMOUS), mrm(0, NORMAL)]
    r = subprocess.run([grpc_python, "-I", "-B", "-c", WATCH, str(CLUSTER), databroker, str(cpp[PROGRAM]), "replay", "--recording",
                        recording(tmp_path, lines + [{"t": 4000, "type": "end"}]), "--databroker", databroker],
                       capture_output=True, text=True, timeout=120, env=tsc.ENV)
    assert r.returncode == 0, r.stderr[-1500:]
    got = json.loads(r.stdout)
    assert got["rc"] == 0 and got["stop"]["published"] > 0
    assert got["seen"][0] == [None, None] and got["seen"][-2:] == [[1, 0], [None, 0]], got


def test_without_the_second_catalogue_the_paths_are_unknown_and_the_feeder_says_so():
    """Why --drive-state is an option: feed.py's read fails whole on one unknown path (NOT_FOUND, its docstring)."""
    assert fd.FEED_PATHS["v2"] == fd.PATHS2 and P_LEVEL not in fd.PATHS2
