"""sdv/sim/onedrive.py: one made-up drive for every screen, from one sigsim CAN log.

- A log written here by hand-worked parts (straight, a quarter turn, straight, hard brake, a way backward), whose distances, end
  place and moments are known in closed form; then logs of sigsim's own trips for several seeds (they need the generated contract).
- THE KNOWN ANSWER: every pose of the scene has its CAN frame's speed, and its place and the distance driven equal the integral of
  the log's speed and yaw rate, worked out here by another rule on another step, within onedrive.PLACE_BOUND_M; the remaining distance
  is that integral's rest. The takeover is asked in the hard brake's first frame.
- The road: the car's lane under its track, a left turn of the route with its street, the limit; the other cars keep clear of the car.
- With the binaries built from this tree's sources (skipped without them, failed under SDVCPP_REQUIRED=1): the real sender's
  datagrams, by its test clock, against the CAN log; the rules of sdv-drive-state on the drive recording.
- The files are the same twice, say that they are made up, and lie outside the repository; what is refused; wait-can on a vcan of
  its own namespace.

What this does NOT show: Autoware, a real road or perception, the cluster's picture, the boards, or how close together a shell
starts the senders.
"""
import bisect
import cmath
import hashlib
import json
import math
import re
import shutil
import struct
import subprocess
import sys
from pathlib import Path

import pytest

import test_sdv_drivestate as tsd
import test_sdv_scene as tss
from test_sdv_carstate import bi  # noqa: F401 -- a fixture tsd.cpp needs

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "sdv" / "sim" / "onedrive.py"

_saved = sys.dont_write_bytecode
sys.dont_write_bytecode = True
for _d in ("sim", "frame", "mappack", "cluster"):
    if str(REPO / "sdv" / _d) not in sys.path:
        sys.path.insert(0, str(REPO / "sdv" / _d))
import clmap  # noqa: E402
import clqm  # noqa: E402
import onedrive as od  # noqa: E402
import sigsim  # noqa: E402
import vssframe  # noqa: E402

sys.dont_write_bytecode = _saved

scene_cpp, drive_cpp = tss.cpp, tsd.cpp                  # both modules' fixtures of their binaries
try:
    CONTRACT = vssframe.load_contract()
except vssframe.ContractError:
    CONTRACT = None
SEEDS = (0, 1, 2, 3, 7)


# ------------------------------------------------------------------------------------------------------------------ the logs

def candump(t, can_id, data):
    return "(%010d.%06d) vcan0 %03X#%s\n" % (t // 1000, t % 1000 * 1000, can_id, data.hex().upper())


def dynamics(t, v, a, steer, yaw):
    """SliceDynamics written by struct, by slice.dbc's layout: four little-endian int16 of 0.01, 0.001, 0.01 and 0.01."""
    return candump(t, 0x100, struct.pack("<4h", round(v * 100), round(a * 1000), round(steer * 100), round(yaw * 100)))


# (seconds, acceleration, yaw rate at the end [deg/s]); the yaw rate moves in a line. By hand: 25 m, 40 m, 21 m; 5.5 s at 4 m/s through
# 90 degrees; 21 m, 40 m, 10 m. The turn is the same from both ends, so its way in x and in y are one length.
PARTS = [(1.5, 0, 0), (5, 2, 0), (4, 0, 0), (3, -2, 0), (1, 0, 20), (3.5, 0, 20), (1, 0, 0), (3, 2, 0), (4, 0, 0), (2, -5, 0),
         (1.5, 0, 0), (2, -1, 0), (1, 0, 0), (2, 1, 0), (0.5, 0, 0)]
BRAKE, STAND, NEUTRAL, REVERSE, END = 26000, 28000, 28500, 29500, 35000
TO_TURN, IN_TURN, AFTER = 86.0, 22.0, 71.0


def by_hand(parts=PARTS, neutral=NEUTRAL):
    out, t, v, yaw = [], 0, 0.0, 0.0
    for seconds, a, to in parts:
        n, v0, y0 = round(seconds * 50), v, yaw
        for k in range(n):
            turned = y0 + (to - y0) * k / n
            out.append((t, 0, dynamics(t, v0 + a * k / 50, a, turned / 2, turned)))
            t += 20
        v, yaw = v0 + a * seconds, float(to)
    out.append((t, 0, dynamics(t, v, 0, 0, 0)))
    for g in range(0, t + 1, 50):
        gear = 0 if g < 1000 or neutral <= g < REVERSE - 200 or g >= t - 300 else 1 if g < neutral else -1
        out.append((g, 1, candump(g, 0x101, struct.pack("<b7x", gear))))
    return "".join(x[2] for x in sorted(out, key=lambda x: x[:2]))


def of_sigsim(seed):
    trip = sigsim.simulate(seed, CONTRACT)
    return "".join(dynamics(t, *vals) if len(vals) == 4 else candump(t, 0x101, struct.pack("<b7x", vals[0]))
                   for t, _name, vals in sigsim.model_messages(trip))


def log_of(which):
    if which == "hand":
        return by_hand()
    if CONTRACT is None:
        pytest.skip("needs the generated contract (sdv/vss/README.md)")
    return of_sigsim(which)


class Drive:
    def __init__(self, tmp, which):
        self.dir, self.log = tmp / "drive", tmp / "sigsim.log"
        self.log.write_text(log_of(which), encoding="ascii", newline="\n")
        self.about = od.make(self.log, self.dir)
        self.scene = [json.loads(x) for x in (self.dir / "scene.jsonl").read_text(encoding="ascii").splitlines()]
        self.states = (self.dir / "drive.jsonl").read_text(encoding="ascii").splitlines()
        self.poses = self.of("pose")
        self.pack = clmap.decode((self.dir / self.about["pack"]).read_bytes())
        self.can = [(int(m[1]) * 1000 + int(m[2]) // 1000,
                     *(k * x for k, x in zip((0.01, 0.001, 0.01, 0.01), struct.unpack("<4h", bytes.fromhex(m[3])))))
                    for m in re.finditer(r"\((\d+)\.(\d{6})\) vcan0 100#([0-9A-F]{16})\n", self.log.read_text(encoding="ascii"))]
        self.places = integral(self.can)

    def of(self, kind):
        return [x for x in self.scene if x["type"] == kind]


def integral(can):
    """[(place as a complex number, distance driven)] at each frame: twenty short steps between two frames, each by its own middle."""
    z, s, yaw, out = 0j, 0.0, 0.0, [(0j, 0.0)]
    for (t0, v0, _a, _d, y0), (t1, v1, _b, _e, y1) in zip(can, can[1:]):
        h = (t1 - t0) / 1000 / 20
        for k in range(20):
            v, rate = (a + (b - a) * (k + 0.5) / 20 for a, b in ((v0, v1), (math.radians(y0), math.radians(y1))))
            z += v * h * cmath.exp(1j * (yaw + rate * h / 2))
            yaw += rate * h
            s += abs(v) * h
        out.append((z, s))
    return out


@pytest.fixture(scope="module", params=["hand", *SEEDS])
def drive(request, tmp_path_factory):
    return Drive(tmp_path_factory.mktemp("onedrive"), request.param)


@pytest.fixture(scope="module")
def hand(tmp_path_factory):
    return Drive(tmp_path_factory.mktemp("hand"), "hand")


# ---------------------------------------------------------------------------------------------------------- the known answer

def test_the_scenes_speed_and_place_are_the_can_files(drive):
    assert [p["t"] for p in drive.poses] == [c[0] for c in drive.can]
    driven = 0.0
    for i, (p, c, (z, s)) in enumerate(zip(drive.poses, drive.can, drive.places)):
        assert abs(p["speed"] - c[1]) < 1e-9 and abs(p["yaw_rate"] - math.radians(c[4])) < 1e-6
        assert abs(complex(p["x"], p["y"]) - z) <= od.PLACE_BOUND_M, c[0]
        driven += math.dist((p["x"], p["y"]), (drive.poses[i - 1]["x"], drive.poses[i - 1]["y"])) if i else 0.0
        assert abs(driven - s) <= 0.2, "the poses' own steps, each rounded to a millimetre"
    stand = drive.about["moments_ms"]["standstill"]
    whole = drive.places[[c[0] for c in drive.can].index(stand)][1]
    at = {c[0]: s for c, (_z, s) in zip(drive.can, drive.places)}
    remaining = drive.of("remaining")
    assert [r["t"] for r in remaining] == list(range(0, drive.about["moments_ms"]["arrived"], 100))
    for r in remaining:
        assert abs(r["distance"] - max(0.0, whole - at[r["t"]])) <= od.PLACE_BOUND_M and r["time"] == max(0, stand - r["t"]) / 1000


def test_the_drive_worked_by_hand(hand):
    assert hand.about["moments_ms"] == {"engaged": 7000, "turn_in": 13500, "turn_out": 19000, "takeover": BRAKE, "standstill": STAND,
                                        "arrived": NEUTRAL, "end": END}
    at = {p["t"]: p for p in hand.poses}
    assert (at[13500]["x"], at[13500]["y"]) == (TO_TURN, 0.0)
    stand, out = at[STAND], at[19000]
    across = out["x"] - TO_TURN
    assert abs(across - out["y"]) <= od.PLACE_BOUND_M and 10 < across < IN_TURN
    assert abs(stand["yaw"] - math.pi / 2) < 1e-5 and abs(stand["y"] - out["y"] - AFTER) <= od.PLACE_BOUND_M
    assert abs(hand.of("remaining")[0]["distance"] - (TO_TURN + IN_TURN + AFTER)) <= od.PLACE_BOUND_M
    assert hand.of("route")[0]["goal"] == [stand["x"], stand["y"]]
    assert abs(at[END]["y"] - (stand["y"] - 6.0)) <= od.PLACE_BOUND_M             # 2 m, 2 m and 2 m backward


def test_the_takeover_lies_at_the_hard_brake(drive):
    hard = [t for t, v, a, _d, _y in drive.can if v > 0 and a <= -od.HARD_MPS2]
    lines = [json.loads(x) for x in drive.states]
    asked = [x["t"] for x in lines if x["type"] == "mrm" and x["state"] == od.OPERATING]
    assert asked == [hard[0]] == [drive.about["moments_ms"]["takeover"]]
    engaged = [x["t"] for x in lines if x["type"] == "mode" and x["mode"] == od.AUTONOMOUS and not x["transition"]]
    assert len(engaged) == 1 and engaged[0] < hard[0]
    by_hand = [x["t"] for x in lines if x["type"] == "control" and x["report"] == od.BY_HAND]
    assert by_hand == [0, drive.about["moments_ms"]["arrived"]], "without the vehicle's report the request would stand for ever"
    beats = [x["t"] for x in lines if x["type"] == "heartbeat"]
    assert beats == list(range(0, lines[-1]["t"] + 1, 100)) and lines[-1] == {"t": drive.can[-1][0], "type": "end"}


# ------------------------------------------------------------------------------------------------------------ the made-up road

def test_the_road_lies_under_the_car_and_turns_with_it(drive):
    lanes = {ln.id: ln for ln in drive.pack.lanes}
    route = drive.of("route")[0]["lanes"]
    assert route == [101, 103, 107] and set(route) <= set(lanes)
    line = []
    for a, b in zip(route, route[1:] + [None]):
        ln = lanes[a]
        line += drive.pack.points[ln.first_point:ln.first_point + ln.count]
        assert b is None or b in [drive.pack.lanes[i].id for i in drive.pack.succs[ln.first_succ:ln.first_succ + ln.succ_count]]
    m = drive.about["moments_ms"]
    for p in drive.poses:
        if p["t"] <= m["standstill"]:
            z = (p["x"] * 100, p["y"] * 100)
            assert min(tss_distance(z, a, b) for a, b in zip(line, line[1:]) if a != b) <= 30.0, p["t"]
    turned = math.degrees(next(p["yaw"] for p in drive.poses if p["t"] == m["turn_out"]))
    assert lanes[103].turn == (0 if abs(turned) < 45 else 1 if turned > 0 else 2)
    top = max(c[1] for c in drive.can) * 3.6
    assert top <= lanes[101].limit < top + 10 and lanes[103].limit == 0


def tss_distance(p, a, b):
    z, u = complex(*p) - complex(*a), complex(*b) - complex(*a)
    k = min(1.0, max(0.0, (z * u.conjugate()).real / abs(u) ** 2))
    return abs(z - k * u)


def corners(x, y, yaw, length, width):
    return [complex(x, y) + cmath.exp(1j * yaw) * complex(i * length / 2, j * width / 2) for i in (-1, 0, 1) for j in (-1, 1)]


def test_the_other_cars_keep_clear_and_one_stands_in_front_at_the_end(drive):
    poses = {p["t"]: p for p in drive.poses}
    m = drive.about["moments_ms"]
    nearest, last = [], {}
    for x in drive.of("objects"):
        p = poses[x["t"]]
        turn = cmath.exp(-1j * p["yaw"])
        for i, o in enumerate(x["objects"]):
            assert o[0] in (od.CAR, od.TRUCK)
            here = [(c - complex(p["x"], p["y"])) * turn for c in corners(*o[1:4], *o[4:6])]
            assert not any(-1.0 <= c.real <= 4.0 and abs(c.imag) <= 0.95 for c in here), "inside the car itself"
            if i == 0:                                   # the one in front is always there
                assert 0 <= math.dist(o[1:3], last.get("at", o[1:3])) <= od.LEAD_MPS * 0.1 + 0.01
                last["at"] = o[1:3]
        ahead = (complex(*x["objects"][0][1:3]) - complex(p["x"], p["y"])) * turn
        if m["turn_out"] <= x["t"] <= m["arrived"]:
            nearest.append((ahead.real, abs(ahead.imag)))
    assert min(a for a, _side in nearest) >= od.LEAD_GAP_M - 0.05 and max(side for _a, side in nearest) < 0.1
    assert abs(nearest[-1][0] - od.LEAD_GAP_M) < 0.05


def test_the_path_runs_from_the_car_to_the_goal(drive):
    poses, goal = {p["t"]: p for p in drive.poses}, drive.of("route")[0]["goal"]
    paths = drive.of("path")
    assert [x["t"] for x in paths] == [x["t"] for x in drive.of("remaining")]
    for x, r in zip(paths, drive.of("remaining")):
        p, pts = poses[x["t"]], x["points"]
        assert math.dist(pts[0], (p["x"], p["y"])) < 0.1
        assert all(math.dist(a, b) <= od.PATH_STEP_M + 0.01 for a, b in zip(pts, pts[1:]))
        if abs(r["distance"] - od.PATH_MAX_M) > 0.1:
            assert (pts[-1] == goal) == (r["distance"] < od.PATH_MAX_M), x["t"]


# ------------------------------------------------------------------------------------------------------------ the real programs

@pytest.fixture
def sent(drive, scene_cpp, tmp_path, monkeypatch):
    monkeypatch.setattr(tss, "MAP_FILE", (drive.dir / "map.osm").read_bytes())
    return tss.sent(scene_cpp, tmp_path, drive.scene, (drive.dir / drive.about["pack"]).read_bytes())


def test_the_senders_datagrams_are_the_can_log(drive, sent):
    rows, counts = sent
    assert {k: counts[k] for k in ("wrong frame", "out of range", "off the route", "cut")} == {
        "wrong frame": 0, "out of range": 0, "off the route": 0, "cut": 0}
    stamps, m = [c[0] for c in drive.can], drive.about["moments_ms"]
    turns = set()
    for ms, q in rows:
        i = bisect.bisect_right(stamps, ms) - 1
        assert abs(q.speed / 100 - drive.can[i][1]) <= 0.005 + 1e-9
        assert abs(complex(q.x, q.y) / 100 - drive.places[i][0]) <= od.PLACE_BOUND_M + 0.01
        assert q.flags & clqm.F_SIM and q.route_id
        if ms < m["turn_in"]:
            assert q.limit == {ln.id: ln for ln in drive.pack.lanes}[101].limit
            turns.add((q.turn, q.street.decode()))
        if m["turn_out"] < ms < m["arrived"]:
            assert q.turn == 4 and abs(q.turn_dist - q.remain_dm) <= 20, (ms, q.turn_dist, q.remain_dm)
        if ms >= m["arrived"]:
            assert (q.turn, q.turn_dist, q.flags & clqm.F_REMAIN) == (4, 0, 0)
    kind = next(ln.turn for ln in drive.pack.lanes if ln.id == 103)
    assert turns == ({(kind, od.STREET)} if kind else {(4, "")})


def test_sdv_drive_state_says_manual_engaged_takeover_manual(drive, drive_cpp):
    m = drive.about["moments_ms"]
    end = m["end"]
    steps = [x for t in range(0, end + 1, 20) for x in [*(ln for ln in drive.states if json.loads(ln)["t"] in range(t, t + 20)), "?%d" % (t + 19)]]
    got = tsd.rules(drive_cpp, [steps])[0]
    want = [tsd.MANUAL if t + 19 < m["engaged"] or t + 19 >= m["arrived"] else tsd.ENGAGED if t + 19 < m["takeover"] else tsd.ENDING
            for t in range(0, end + 1, 20)]
    assert got == want


# --------------------------------------------------------------------------------------------------- the files and the refusals

def test_the_files_are_the_same_twice_and_say_that_they_are_made_up(hand, tmp_path):
    again = od.make(hand.log, tmp_path / "again")
    assert again == hand.about
    names = sorted(p.name for p in hand.dir.iterdir())
    assert names == sorted(["map.osm", "scene.jsonl", "drive.jsonl", "drive.json", hand.about["pack"]])
    for name in names:
        data = (hand.dir / name).read_bytes()
        assert data == (tmp_path / "again" / name).read_bytes(), name
        if name != "drive.json":
            assert hand.about["files"][name] == hashlib.sha256(data).hexdigest()
        if not name.endswith(".qcm"):
            assert data.isascii() and b"\r" not in data and data.endswith(b"\n") and str(tmp_path).encode() not in data
    assert hand.about["made_up"] is True and "made-up" in hand.about["about"]
    assert hand.about["log_sha256"] == hashlib.sha256(hand.log.read_bytes()).hexdigest()
    assert hand.scene[0] == {"t": 0, "type": "drive", "id": hand.about["log_sha256"]} and len(hand.of("drive")) == 1
    assert od.CREDIT.encode() in hand.pack.text and od.STREET.encode() in hand.pack.text and "Made-up" in od.STREET
    assert b"made-up" in (hand.dir / "map.osm").read_bytes()


def soft(parts):
    return [(s if a != -5 else 4, a if a != -5 else -2.5, y) for s, a, y in parts]


@pytest.mark.parametrize("text, why", [
    ("", "no drive"),
    ("(0000000000.000000) vcan0 7DF#0201000000000000\n", "line 1 is not a frame"),
    ("(0000000000.000000) vcan0 100#00\n", "line 1 is not a frame"),
    (by_hand(soft(PARTS)), "no brake"),
    (by_hand(neutral=END + 1).replace("101#FF", "101#01").replace("101#00", "101#01"), "does not leave D"),
    (by_hand([p for p in PARTS if p[2] == 0 and p != PARTS[6]]), "not one turn"),
    ("".join(ln for i, ln in enumerate(by_hand().splitlines(True)) if not 300 < i < 320), "not a steady stream"),
    ("".join(reversed(by_hand().splitlines(True))), "earlier than the line before"),
])
def test_a_log_that_is_no_trip_is_refused_and_writes_nothing(tmp_path, text, why):
    (tmp_path / "x.log").write_text(text, encoding="ascii", newline="\n")
    with pytest.raises(od.DriveError, match=why):
        od.make(tmp_path / "x.log", tmp_path / "out")
    assert not (tmp_path / "out").exists()


def run(*args):
    return subprocess.run([sys.executable, "-B", str(SCRIPT), *map(str, args)], capture_output=True, text=True, timeout=120, check=False)


def test_the_command_line(hand, tmp_path):
    p = run("make", "--log", hand.log, "--out", tmp_path / "d")
    assert p.returncode == 0 and json.loads(p.stdout) == {"made_up": True, "pack": hand.about["pack"], "moments_ms": hand.about["moments_ms"]}
    for out, why in ((tmp_path / "d", "never rewritten"), (REPO / "sdv" / "sim" / "drive", "outside it")):
        p = run("make", "--log", hand.log, "--out", out)
        assert p.returncode == 1 and why in p.stderr and str(tmp_path) not in p.stderr
    assert not (REPO / "sdv" / "sim" / "drive").exists()
    assert run("make", "--log", tmp_path / "none", "--out", tmp_path / "e").returncode == 1


def test_wait_can_ends_with_the_first_frame_and_not_before(tmp_path):
    """In a network namespace of its own: the interface comes late, then a frame."""
    if not sys.platform.startswith("linux") or shutil.which("ip", path="/usr/sbin:/sbin:/usr/bin") is None:
        pytest.skip("needs Linux and ip")
    have = subprocess.run(["unshare", "-rn", "sh", "-c", "/usr/sbin/ip link add dev vcan0 type vcan"], capture_output=True, check=False)
    if have.returncode != 0:
        pytest.skip("no namespace with a vcan here")
    (tmp_path / "in.py").write_text("""
import socket, subprocess, sys, time
w = [sys.executable, "-B", %r, "wait-can", "--can", "vcan0", "--seconds"]
print(subprocess.run(w + ["0.3"], stderr=subprocess.DEVNULL).returncode)
p = subprocess.Popen(w + ["60"])
time.sleep(0.5)
subprocess.run("ip link add dev vcan0 type vcan && ip link set up vcan0", shell=True, check=True)
time.sleep(1.0)
print(p.poll())
s = socket.socket(socket.AF_CAN, socket.SOCK_RAW, socket.CAN_RAW)
s.bind(("vcan0",))
s.send(bytes.fromhex("00010000" "08000000" "0000000000000000"))
print(p.wait(30))
print(subprocess.run(w + ["0.3"], stderr=subprocess.DEVNULL).returncode)
""" % str(SCRIPT), encoding="ascii")
    p = subprocess.run(["unshare", "-rn", sys.executable, "-B", str(tmp_path / "in.py")], capture_output=True, text=True, timeout=120, check=False,
                       env={"PATH": "/usr/sbin:/sbin:/usr/bin:/bin"})
    assert p.stdout.split() == ["1", "None", "0", "1"], p.stderr


def test_the_readme_names_it_and_its_limits():
    text = " ".join((REPO / "sdv" / "sim" / "README.md").read_text(encoding="utf-8").split())
    for words in ("onedrive.py", "wait-can", "scene.jsonl", "drive.jsonl", "made up", "%g m" % od.PLACE_BOUND_M):
        assert words in text, words
