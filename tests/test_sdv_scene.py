"""The QM feed's sender sdv-scene-send and its core (sdv/cpp/scene).

The sender turns recorded Autoware messages into QCQ1 datagrams for the cluster, which shows them as the truth; the rules are
the table in sdv/cpp/scene/README.md and the tests name them by its ids (S1 to C1). The wire and the map pack are
sdv/cluster's (QM-FEED.md), and its Python references clqm.py and clmap.py and its C decoder cl_qm.c are the judges here.

- Everywhere: the package directory, its two targets and build_image.py's digest of them; what scene_core may include; the
  port's and the limits' agreement with cl_qm.h; LF and ASCII.
- In WSL, with the amd64 binaries of this tree's sources (~/.cache/sdvcpp/amd64/<target>/<sources_sha256>/, SDVCPP_CACHE
  moves it): the pack reader on every vector of qcm1-vectors.txt; the encoder on every sound vector of qcq1-vectors.txt;
  the cut rule's order; the map and route ids against hashlib and an FNV written here. Then the sender itself in its -test
  variant, whose clock this file owns, replaying recordings to loopback sockets: each rule by hand-worked numbers, and
  Model, the rules written again here, held to it tick by tick on a seeded corpus of random drives. Every datagram any
  replay sends must pass clqm's rules, and a run of them goes through cl_qm_step in C. A closed second destination, a late
  destination, the command line's refusals, the recording's malformed lines, and the deployed binary on the real clock.

A test that needs the binaries skips with the reason without them; with SDVCPP_REQUIRED=1 such a skip is a failure. Hosted CI
builds no C++ and skips those tests. The C half needs gcc.

Every value is a design value or made up; nothing is a result. What this does NOT show: a live node, the Orin or the arm64
binary running; that a real recording or map gives the right turns (the converter's tests read the real maps); any timing.
"""
import cmath
import hashlib
import importlib.util
import json
import math
import os
import random
import re
import select
import shutil
import signal
import socket
import struct
import subprocess
import sys
import threading
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
CPP = REPO / "sdv" / "cpp"
SCENE = CPP / "scene"
CLUSTER = REPO / "sdv" / "cluster"
FIXTURES = HERE / "fixtures" / "cluster"
REQUIRED = os.environ.get("SDVCPP_REQUIRED") == "1"
CACHE_ROOT = Path(os.environ.get("SDVCPP_CACHE", "~/.cache/sdvcpp")).expanduser()
TARGETS = ("sdv-scene-send", "scene_vectors")
FILES = ["README.md", "scene_core.cpp", "scene_core.hpp", "scene_vectors.cpp", "sdv_scene_send.cpp", "targets.cmake",
         "targets.json"]
ENV = {"PATH": "/usr/bin:/bin", "LANG": "C"}
PORT = 7194
# Loopback addresses of this process's own, since the port is fixed and two runs of this file may overlap.
BIND, TO, TO2 = ("127.71.%d.%d" % (os.getpid() % 250, i) for i in (1, 2, 3))
MAP_ID_AT = 8                                           # the map id's place in a pack's head
WALL0 = 1_700_000_000 * 10**9 + 123                     # a wall clock in ns: 22:13:20 UTC on some day
UUID = "000102030405060708090a0b0c0d0e0f"
SET, ARRIVED = 2, 3
# The converter's packs of the two real maps and their routes are not in the repository: a directory that holds
# <map id>.qcm files, and the routes' file ({map: {route: {"lanes": [...]}}}). Without both, that one test skips.
ENV_PACKS, ENV_ROUTES = "SDV_CLQ2_REAL_PACKS", "SDV_CLQ2_REAL_ROUTES"

_saved = sys.dont_write_bytecode
sys.dont_write_bytecode = True
if str(CLUSTER) not in sys.path:
    sys.path.insert(0, str(CLUSTER))
import clmap  # noqa: E402
import clqm  # noqa: E402

sys.dont_write_bytecode = _saved


def skip_or_fail(why):
    if REQUIRED:
        pytest.fail("SDVCPP_REQUIRED=1, so this does not skip: " + why)
    pytest.skip(why)


def scene_sources_sha256():
    """sha256sum's lines over CMakeLists.txt, the protos and every file under lib/ and scene/, in path order."""
    files = [CPP / "CMakeLists.txt"] + sorted((CPP / "proto").glob("*.proto"))
    files += [p for d in ("lib", "scene") for p in (CPP / d).rglob("*") if p.is_file()]
    rels = sorted((p.relative_to(REPO).as_posix(), p) for p in files)
    lines = "".join("%s  %s\n" % (hashlib.sha256(p.read_bytes()).hexdigest(), r) for r, p in rels)
    return hashlib.sha256(lines.encode("utf-8")).hexdigest()


@pytest.fixture(scope="module")
def bi():
    spec = importlib.util.spec_from_file_location("_sdv_cpp_build_image_scene", str(CPP / "build_image.py"))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    saved = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.dont_write_bytecode = saved
    return mod


@pytest.fixture(scope="module")
def cpp():
    """{name: path} of both targets, their -test variants and link maps, amd64, of this tree's sources."""
    if not sys.platform.startswith("linux"):
        skip_or_fail("the C++ binaries run in WSL Ubuntu-24.04 only")
    out = {}
    for t in TARGETS:
        d = CACHE_ROOT / "amd64" / t / scene_sources_sha256()
        for name in (t, t + "-test", t + ".map", t + "-test.map"):
            if not (d / name).is_file():
                skip_or_fail("no %s in %s: build it with `python3 sdv/cpp/build_image.py build --arch amd64 --extract`" % (name, d))
            out[name] = d / name
    return out


def vectors(cpp, cases):
    p = subprocess.run([str(cpp["scene_vectors"])], input="".join(json.dumps(c) + "\n" for c in cases).encode("ascii"),
                       capture_output=True, timeout=120, env=ENV)
    assert p.returncode == 0, p.stderr
    got = [json.loads(ln) for ln in p.stdout.splitlines()]
    assert len(got) == len(cases)
    return got


# ============================================================ everywhere

def test_the_package_declares_two_targets_and_build_image_digests_them(bi):
    assert sorted(p.name for p in SCENE.iterdir()) == FILES
    assert json.loads((SCENE / "targets.json").read_text(encoding="utf-8")) == {"targets": list(TARGETS)}
    lines = [ln for ln in (SCENE / "targets.cmake").read_text(encoding="utf-8").splitlines() if ln and not ln.startswith("#")]
    assert lines == ["sdvcpp_target(sdv-scene-send SOURCES sdv_scene_send.cpp scene_core.cpp)",
                     "sdvcpp_target(scene_vectors SOURCES scene_vectors.cpp scene_core.cpp)"]
    found = bi.discover_targets()
    for t in TARGETS:
        assert found.get(t) == "scene" and bi.sources_sha256(t) == scene_sources_sha256()


def test_the_core_holds_no_ros_file_socket_or_clock():
    allowed = {"scene_core.hpp", "algorithm", "cmath", "limits", "cstddef", "cstdint", "optional", "string", "utility", "vector"}
    for name in ("scene_core.hpp", "scene_core.cpp"):
        src = (SCENE / name).read_text(encoding="utf-8")
        assert set(re.findall(r'^\s*#\s*include\s*[<"]([^>"]+)[>"]', src, re.M)) <= allowed, name


def test_the_constants_are_the_decoders():
    src = (SCENE / "scene_core.hpp").read_text(encoding="utf-8") + (SCENE / "sdv_scene_send.cpp").read_text(encoding="utf-8")
    qm, cm = (CLUSTER / "cl_qm.h").read_text(encoding="utf-8"), (CLUSTER / "cl_map.h").read_text(encoding="utf-8")
    for ours, theirs, text in (("MAX_BYTES = ", "CL_QM_MAX_BYTES", qm), ("PATH_MIN = ", "CL_QM_PATH_MIN", qm),
                               ("PATH_MAX = ", "CL_QM_PATH_MAX", qm), ("OBJECTS_MAX = ", "CL_QM_OBJ_MAX", qm),
                               ("SECTIONS_MAX = ", "CL_QM_MAX_SECTIONS", qm), ("STREET_MAX = ", "CL_QM_STREET_MAX", qm),
                               ("PORT = ", "CL_QM_PORT", qm), ("PACK_MAX_BYTES = ", "CL_MAP_MAX_BYTES", cm)):
        want = re.search(r"#define %s (\d+)" % theirs, text)
        assert want is not None and re.search(r"\b%s%s\b" % (ours, want.group(1)), src), ours


def test_the_files_are_lf_and_ascii():
    for p in list(SCENE.iterdir()) + [Path(__file__)]:
        raw = p.read_bytes()
        assert b"\r" not in raw and all(b < 0x80 for b in raw), p


def test_the_readmes_recording_is_one_the_parser_here_writes_too():
    """The README's example lines are the ones rec() below writes for the same messages, so its form is the tested one."""
    text = (SCENE / "README.md").read_text(encoding="utf-8")
    shown = [json.loads(ln) for ln in text.splitlines() if ln.startswith('    {"t":')]
    assert shown == [route([100, 101], goal=(12.0, 38.0)), state(SET), pose(-50, 0, speed=8.0),
                     path([(-50.0, 0.0), (0.0, 0.0)]), objects([(1, -20.0, 3.5, 0.0, 4.5, 1.8, 1.5)]), remaining(95.0, 14.0),
                     clock(0), drive_of("0123456789abcdef" * 4), end(1000)]


# ============================================================ the binaries

def test_each_binary_prints_the_digest_and_needs_glibc_only(cpp, bi):
    if shutil.which("readelf") is None:
        skip_or_fail("no readelf on PATH")
    for t in TARGETS:
        for v in (t, t + "-test"):
            p = subprocess.run([str(cpp[v]), "--sources"], capture_output=True, text=True, timeout=30, env=ENV)
            assert (p.returncode, p.stdout, p.stderr) == (0, scene_sources_sha256() + "\n", ""), v
            text = subprocess.run(["readelf", "-d", "-V", "--wide", str(cpp[v])], capture_output=True, text=True, timeout=60).stdout
            assert "libc.so.6" in bi.check_elf(text, "amd64")["needed"], v
        bi.check_link_maps(cpp[t + ".map"].read_text(encoding="utf-8", errors="replace"),
                           cpp[t + "-test.map"].read_text(encoding="utf-8", errors="replace"))


def vector_file(name):
    rows = [ln.split("\t", 2) for ln in (FIXTURES / name).read_text(encoding="ascii").splitlines()]
    n = next(int(r[1]) for r in rows if r[0] == "records")
    assert len(rows[4:]) == n
    return [(r[0], bytes.fromhex(r[1]), r[2]) for r in rows[4:]]


def test_the_pack_reader_gives_every_vectors_result(cpp):
    recs = vector_file("qcm1-vectors.txt")
    got = vectors(cpp, [{"op": "pack", "hex": data.hex()} for _n, data, _r in recs])
    wrong = [n for (n, _d, want), g in zip(recs, got) if g["result"] != want]
    assert wrong == []


def test_the_pack_reader_holds_the_size_bound_and_refuses_each_truncation(cpp):
    base = clmap.sample_pack()
    sizes = list(range(0, len(base), 7)) + [len(base) - 1]
    cases = [base[:n] for n in sizes] + [clmap.refile(base[:n]) for n in sizes if n >= 64]
    fill = clmap.MAX_BYTES - len(clmap.encode(1, "c")) + 1
    cases += [clmap.encode(1, "c" * fill)]
    cases += [clmap.refile(cases[-1] + b"c")]
    got = vectors(cpp, [{"op": "pack", "hex": c.hex()} for c in cases])
    assert [g["result"] for g in got] == [clmap.result_line(c) for c in cases]
    assert got[-2]["result"].startswith("ok") and got[-1]["result"] == "drop\t1"


def encode_case(buf):
    """The encoder's input that a sound datagram stands for, read by offsets here and not through clqm."""
    flags, = struct.unpack_from("<H", buf, 6)
    seq, mono = struct.unpack_from("<QQ", buf, 8)
    c = {"op": "encode", "seq": "%x" % seq, "mono": "%x" % mono, "sim": bool(flags & 0x100), "cut": bool(flags & 0x200)}
    if flags & 1:
        c["pose"] = list(struct.unpack_from("<iiHhhH", buf, 32))
    if flags & 2:
        c["map"], = struct.unpack_from("<I", buf, 24)
    if flags & 4:
        c["route"], = struct.unpack_from("<I", buf, 28)
    if flags & 8:
        c["turn"] = [buf[64], struct.unpack_from("<I", buf, 48)[0]]
    if flags & 16:
        c["remaining"] = list(struct.unpack_from("<II", buf, 52)) + [struct.unpack_from("<H", buf, 62)[0]]
    if flags & 32:
        c["arrival"], = struct.unpack_from("<H", buf, 60)
    if flags & 64:
        c["street"] = buf[68:68 + buf[66]].hex()
    if flags & 128:
        c["limit"] = buf[65]
    pos = 128
    for _ in range(buf[5]):
        typ, cnt, blen, age, _z = struct.unpack_from("<BBHHH", buf, pos)
        body = buf[pos + 8:pos + 8 + blen]
        pos += 8 + blen
        if typ == 1:
            c["path"] = [age, [list(struct.unpack_from("<hh", body, 4 * i)) for i in range(cnt)]]
        elif typ == 2:
            c["objects"] = [age, [list(struct.unpack_from("<BxhhHBBBx", body, 12 * i)) for i in range(cnt)]]
        else:
            c.setdefault("extra", []).append([typ, cnt, body.hex(), age])
    return c


def test_the_encoder_gives_every_sound_vectors_bytes(cpp):
    recs = [(n, d) for n, d, r in vector_file("qcq1-vectors.txt") if r.startswith("ok\t")]
    assert len(recs) > 40
    got = vectors(cpp, [encode_case(d) for _n, d in recs])
    assert [n for (n, d), g in zip(recs, got) if bytes.fromhex(g["hex"]) != d] == []


def test_c1_what_is_cut_goes_in_the_fixed_order_and_sets_b9(cpp):
    """Later types first, the highest first; then the farthest objects; then the path's far end; never the head; and a list
    cut to nothing is not there at all."""
    objs = [[1, 100 * i, 0, 0, 40, 18, 15] for i in range(1, 41)]
    pts = [[200 * i, 0] for i in range(10)]
    base = {"op": "encode", "seq": "1", "mono": "0", "pose": [0, 0, 0, 0, 0, 0], "path": [1, pts]}

    def cut(**kw):
        return clqm.decode(bytes.fromhex(vectors(cpp, [dict(base, **kw)])[0]["hex"]))

    def extra(*sizes):
        return [[3 + i, i, "00" * n, 0] for i, n in enumerate(sizes)]

    q = cut(objects=[2, objs[:32]])
    assert not q.flags & clqm.F_CUT and len(q.objects) == 32 and len(q.path) == 10
    q = cut(objects=[2, objs])
    assert q.flags & clqm.F_CUT and [o.x for o in q.objects] == [100 * i for i in range(1, 33)] and len(q.path) == 10
    q = cut(extra=extra(400, 400, 400))                  # 128 + 48 + 3 * 408 is over 1200: the highest type goes
    assert q.flags & clqm.F_CUT and q.nsections == 3 and len(q.path) == 10
    q = cut(extra=extra(*[0] * 8))                       # a ninth section
    assert q.flags & clqm.F_CUT and q.nsections == 8
    # with a smaller bound, the rest of the order: extras, objects one by one, then the path's far end
    assert (lambda q: (q.nsections, len(q.objects), len(q.path)))(cut(objects=[2, objs[:5]], extra=extra(8), max_bytes=244)) == (2, 5, 10)
    q = cut(objects=[2, objs[:5]], extra=extra(8), max_bytes=243)
    assert (q.nsections, [o.x for o in q.objects], len(q.path)) == (2, [100, 200, 300, 400], 10) and q.flags & clqm.F_CUT
    q = cut(objects=[2, objs[:5]], max_bytes=195)        # no room for one object: no section, not a count of 0
    assert not q.has_objects and len(q.path) == 10 and q.flags & clqm.F_CUT
    q = cut(objects=[2, objs[:5]], max_bytes=160)
    assert not q.has_objects and q.path == [(200 * i, 0) for i in range(6)]
    q = cut(objects=[2, objs[:5]], max_bytes=143)        # no room for two points
    assert not q.has_objects and not q.has_path and q.flags & clqm.F_POSE and q.flags & clqm.F_CUT


def fnv(data):
    h = 0x811C9DC5
    for b in data:
        h = (h ^ b) * 0x01000193 % 2**32
    return h


def test_the_map_id_and_the_route_id(cpp):
    digests = [hashlib.sha256(b"a map").hexdigest(), "78563412" + "0" * 56, "0" * 64, "00" * 63, "zz" * 32]
    got = [g["id"] for g in vectors(cpp, [{"op": "map-id", "sha256": d} for d in digests])]
    assert got == [int.from_bytes(hashlib.sha256(b"a map").digest()[:4], "little"), 0x12345678, 1, 0, 0]
    cases = [(UUID, [1, 2, 3]), (UUID, []), (UUID, [1, 3, 2]), ("ff", [2**40 + 5])]
    got = [g["id"] for g in vectors(cpp, [{"op": "route-id", "key": k, "lanes": ls} for k, ls in cases])]
    assert got == [fnv(bytes.fromhex(k) + b"".join(struct.pack("<Q", x) for x in ls)) for k, ls in cases]


# ============================================================ the recording and the replay

def pose(x, y, yaw=0.0, speed=0.0, yaw_rate=0.0, t=0, frame="map"):
    return {"t": t, "type": "pose", "frame": frame, "x": x, "y": y, "yaw": yaw, "speed": speed, "yaw_rate": yaw_rate}


def route(lanes, goal=(0.0, 0.0), uuid=UUID, t=0, frame="map"):
    return {"t": t, "type": "route", "frame": frame, "uuid": uuid, "lanes": lanes, "goal": list(goal)}


def state(s, t=0):
    return {"t": t, "type": "route_state", "state": s}


def path(points, t=0, frame="map"):
    return {"t": t, "type": "path", "frame": frame, "points": [list(p) for p in points]}


def objects(items, t=0, frame="map"):
    return {"t": t, "type": "objects", "frame": frame, "objects": [list(o) for o in items]}


def remaining(distance, time, t=0):
    return {"t": t, "type": "remaining", "distance": distance, "time": time}


def end(t):
    return {"t": t, "type": "end"}


def drive_of(digest, t=0):
    return {"t": t, "type": "drive", "id": digest}


def clock(sim, t=0):
    return {"t": t, "type": "clock", "sim": sim}


def clocks(rate, t0, t1, every=50, sim0=10**12):
    """/clock from t0 to t1 [ms], a simulator's date in its first message."""
    return [clock(sim0 + round(rate * (t - t0)), t) for t in range(t0, t1 + 1, every)]


MAP_FILE = b"<osm>a made-up map file</osm>\n"
MAP_ID = int.from_bytes(hashlib.sha256(MAP_FILE).digest()[:4], "little")


def make_pack(lanes, map_id=MAP_ID):
    """A pack of lanes (id, [(x, y) m], turn, limit, name)."""
    pts, out = [], []
    for lid, line, turn, limit, name in lanes:
        out.append(dict(id=lid, first_point=len(pts), count=len(line), turn=turn, limit=limit, length=1, name=name))
        pts += [(round(x * 100), round(y * 100)) for x, y in line]
    return clmap.encode(map_id, "\u00a9 a made-up map", lanes=sorted(out, key=lambda d: d["id"]), points=pts)


# East 150 m in two lanes, a left turn, north 100 m, a right turn, east 100 m. The second lane bends nothing and turns nothing.
TOWN = [(10, [(0, 0), (60, 0), (100, 0)], 0, 50, "Alpha"), (11, [(100, 0), (150, 0)], 0, 0, "Alpha"),
        (20, [(150, 0), (160, 0), (160, 10)], 1, 30, "Linksweg"), (21, [(160, 10), (160, 110)], 0, 50, "Linksweg"),
        (30, [(160, 110), (160, 120), (170, 120)], 2, 0, ""), (31, [(170, 120), (270, 120)], 0, 50, "Omega")]
TOWN_ROUTE = [10, 11, 20, 21, 30, 31]
GOAL = (250.0, 121.0)


class Sink:
    """The receivers: one socket per address that is open, drained at each of the sender's sleeps."""

    def __init__(self, addresses):
        self.got = {a: [] for a in addresses}
        self.socks = {}
        for a in addresses:
            self.open(a)

    def open(self, a):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.bind((a, PORT))
        s.setblocking(False)
        self.socks[a] = s
        self.got.setdefault(a, [])

    def drain(self, ms):
        for a, s in self.socks.items():
            while True:
                try:
                    data, _from = s.recvfrom(4096)
                except BlockingIOError:
                    break
                self.got[a].append((ms, data))

    def close(self):
        for s in self.socks.values():
            s.close()


def args_of(tmp, events, pack, to2=None, offset="0"):
    (tmp / "map.osm").write_bytes(MAP_FILE)
    (tmp / "pack.qcm").write_bytes(pack)
    (tmp / "rec.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events), encoding="ascii")
    return ["--map-file", str(tmp / "map.osm"), "--pack", str(tmp / "pack.qcm"), "--recording", str(tmp / "rec.jsonl"),
            "--bind", BIND, "--to", TO, "--utc-offset-min", offset] + (["--to2", to2] if to2 else [])


def replay(cpp, tmp, events, pack=None, *, more=(), to2=None, offset="0", clock="synced", wall0=WALL0, addresses=(TO,), on_sleep=None):
    """Run the -test variant on a clock this function moves. Returns ({address: [(ms since the start, datagram)]}, the line of
    counts as a dict). Each datagram is checked by clqm's rules, its seq, its sender's clock and S1."""
    tmp.mkdir(parents=True, exist_ok=True)
    args = args_of(tmp, sorted(events, key=lambda e: e["t"]), pack if pack is not None else make_pack(TOWN), to2, offset) + list(more)
    ours, theirs = socket.socketpair()
    sink = Sink(addresses)
    start = 5_000_000_000_000
    now = [start]

    def serve():
        f = ours.makefile("rwb", buffering=0)
        for line in f:
            if line == b"now\n":
                f.write(b"%d %d\n" % (now[0], wall0 + now[0] - start))
                continue
            sink.drain((now[0] - start) // 10**6)
            ns = int(line.split()[1])
            now[0] += ns if on_sleep is None else on_sleep((now[0] - start) // 10**6, ns, sink)
            f.write(b"ok\n")

    th = threading.Thread(target=serve, daemon=True)
    th.start()
    try:
        p = subprocess.run([str(cpp["sdv-scene-send-test"])] + args, capture_output=True, text=True, timeout=120,
                           env=dict(ENV, SDVCPP_CLOCK_FD=str(theirs.fileno()), SDV_SCENE_TEST_CLOCK=clock), pass_fds=(theirs.fileno(),))
        theirs.close()
        th.join(10)
        sink.drain((now[0] - start) // 10**6)
    finally:
        ours.close()
        sink.close()
    assert p.returncode == 0 and p.stderr == "", p.stderr
    assert "127." not in p.stdout and str(tmp) not in p.stdout
    for rows in sink.got.values():
        for ms, d in rows:
            assert clqm.drop_reasons(d) == [], (ms, d.hex())
            q = clqm.decode(d)
            assert q.mono_ns == start + ms * 10**6 and q.flags & clqm.F_SIM and q.map_id == clmap.decode(
                (tmp / "pack.qcm").read_bytes()).map_id
    m = re.fullmatch(r"sdv-scene-send: ((?:[a-z0-9 -]+ \d+(?:, )?)+)\n", p.stdout)
    assert m is not None, p.stdout
    counts = {}
    for part in m.group(1).split(", "):
        words = part.split()
        if words[0].startswith("--"):
            counts[words[0]] = (int(words[2]), int(words[4]))
        else:
            counts[" ".join(words[:-1])] = int(words[-1])
    return sink.got, counts


def sent(cpp, tmp, events, pack=None, **kw):
    """[(ms, decoded datagram)] at --to, and the counts; every tick of 50 ms is there once."""
    got, counts = replay(cpp, tmp, events, pack, **kw)
    rows = [(ms, clqm.decode(d)) for ms, d in got[TO]]
    assert [ms for ms, _q in rows] == list(range(0, 50 * len(rows), 50)) and [q.seq for _ms, q in rows] == list(range(1, len(rows) + 1))
    assert counts["datagrams"] == len(rows) and counts["--to"] == (len(rows), 0) and counts["ticks missed"] == 0
    return rows, counts


def drive(cpp, tmp, poses, extra=(), lanes=TOWN_ROUTE, goal=GOAL, every=50, **kw):
    """One pose every `every` ms on a route that is set; the decoded datagram of each pose's own tick."""
    ev = [route(lanes, goal), state(SET)] + [dict(pose(*p), t=every * i) for i, p in enumerate(poses)] + list(extra)
    rows, counts = sent(cpp, tmp, ev, **kw)
    return [q for ms, q in rows if ms % every == 0], counts


N, W, S = math.pi / 2, math.pi, -math.pi / 2


# --- the route and the next turn ------------------------------------------------------------------------------------------

def test_n5_n6_m2_the_next_turn_its_distance_street_and_limit_along_a_drive(cpp, tmp_path):
    """Worked out by hand on TOWN: the left turn's lane starts at 150 m, the right one's at 270 m, the goal's nearest point on
    the last lane is at 370 m of arc (290 + 80)."""
    where = [((0, 0, 0), (1, 1500, "Linksweg", 50)), ((50, 1, 0.1), (1, 1000, "Linksweg", 50)),
             ((120, -2, 0), (1, 300, "Linksweg", 0)), ((149.96, 0, 0), (1, 0, "Linksweg", 0)),
             ((155, 0, 0.3), (2, 1150, "", 30)), ((160, 60, N), (2, 500, "", 50)), ((163, 109, N), (2, 10, "", 50)),
             ((160, 115, N), (4, 950, "", 0)), ((200, 120, 0), (4, 500, "", 50)), ((249, 120, 0), (4, 10, "", 50)),
             ((255, 120, 0), (4, 0, "", 50))]
    got, counts = drive(cpp, tmp_path, [p for p, _w in where], every=2000)
    assert [(q.turn, q.turn_dist, q.street.decode(), q.limit) for q in got] == [w for _p, w in where]
    assert counts["off the route"] == 0 and all(q.route_id == fnv(bytes.fromhex(UUID) + b"".join(
        struct.pack("<Q", x) for x in TOWN_ROUTE)) for q in got)


def test_n3_the_place_on_the_route_never_goes_back(cpp, tmp_path):
    got, counts = drive(cpp, tmp_path, [(50, 0), (48, 0), (45, 0), (44.9, 0), (49, 0), (51, 0)])
    assert [(q.turn, q.turn_dist) for q in got] == [(1, 1000), (1, 1000), (1, 1000), (0, 0), (1, 1000), (1, 990)]
    assert counts["off the route"] == 1


def test_n3_n5_the_place_at_the_very_end_of_the_route_stays_there(cpp, tmp_path):
    """The last lane's pieces do not sum up to a binary number, and the car stands past the end: arrive at 0, tick after tick."""
    for i in range(12):
        line = [(0, 0), (0.1 + i / 7, 0), (10.07, 1 / 3), (20.03, 0.7 + i / 9)]
        pack = make_pack([(1, line, 0, 30, "")])
        got, counts = drive(cpp, tmp_path / str(i), [(19, 1), (21, 1), (21, 1), (23, 1)], lanes=[1], goal=(20, 1), pack=pack)
        assert [(q.turn, q.limit) for q in got] == [(4, 30)] * 4 and counts["off the route"] == 0
        assert [q.turn_dist for q in got[1:]] == [0] * 3


def test_n4_five_metres_is_on_the_route_and_more_is_not(cpp, tmp_path):
    got, counts = drive(cpp, tmp_path, [(50, 5), (50, 5.01), (50, -5), (50, -5.01), (50, 0)])
    assert [bool(q.flags & clqm.F_TURN) for q in got] == [True, False, True, False, True]
    assert [bool(q.flags & clqm.F_LIMIT) for q in got] == [True, False, True, False, True]
    assert all(q.flags & clqm.F_ROUTE for q in got) and counts["off the route"] == 2


def test_n3_a_piece_of_the_route_counts_only_along_the_cars_heading(cpp, tmp_path):
    deg = math.pi / 180
    got, _c = drive(cpp, tmp_path, [(50, 0, 59 * deg), (50, 0, 61 * deg), (50, 0, -59 * deg), (50, 0, -61 * deg), (50, 0, W),
                                    (50, 0, 2 * math.pi)])
    assert [q.turn_dist for q in got] == [1000, 0, 1000, 0, 0, 1000]


# A route that runs east over (50, 0), round a block, and north over the same point; then round again and east a second
# time, 3 m beside the first pass.
LOOP = [(1, [(0, 0), (100, 0)], 0, 0, ""), (2, [(100, 0), (110, 0), (110, -10)], 2, 0, "A"), (3, [(110, -10), (110, -60)], 0, 0, ""),
        (4, [(110, -60), (110, -70), (100, -70)], 2, 0, "B"), (5, [(100, -70), (60, -70)], 0, 0, ""),
        (6, [(60, -70), (50, -70), (50, -60)], 2, 0, "C"), (7, [(50, -60), (50, 60)], 0, 0, ""),
        (8, [(50, 60), (50, 70), (40, 70)], 1, 0, "D"), (9, [(40, 70), (-20, 70), (-20, 3), (0, 3)], 0, 0, ""),
        (10, [(0, 3), (100, 3)], 0, 0, ""), (11, [(100, 3), (120, 3)], 0, 0, "")]


def test_n3_a_route_that_crosses_itself_keeps_the_pass_the_car_is_on(cpp, tmp_path):
    """At the crossing the other pass's centre line is nearer than the car's own, and the later parallel pass is nearer too."""
    pack = make_pack(LOOP)
    poses = [(40, 1, 0.0), (50, 1, 0.0), (50, 1.9, 0.6), (60, 2.5, 0.0), (99, 2.9, 0.0)]
    got, counts = drive(cpp, tmp_path, poses, lanes=list(range(1, 12)), goal=(120, 3), pack=pack)
    assert [(q.turn, q.street, q.turn_dist) for q in got] == [(2, b"A", 600), (2, b"A", 500), (2, b"A", 500), (2, b"A", 400), (2, b"A", 10)]
    assert counts["off the route"] == 0


def test_n3_a_later_pass_never_takes_the_place_of_the_one_the_car_is_on(cpp, tmp_path):
    """At the route's start the later parallel pass is the nearer one; then a swerve of one tick to where only that pass is
    within 5 m; then a stray pose far ahead. None of them moves the place on."""
    pack = make_pack(LOOP)
    poses = [(40, 1.6), (41, 5.5), (42, 2.5), (45, 0)]
    got, counts = drive(cpp, tmp_path / "loop", poses, lanes=list(range(1, 12)), goal=(120, 3), pack=pack)
    assert [(q.turn, q.street, q.turn_dist) for q in got] == [(2, b"A", 600), (0, b"", 0), (2, b"A", 580), (2, b"A", 550)]
    got, counts = drive(cpp, tmp_path / "stray", [(10, 0), (200, 120), (12, 0)])
    assert [(q.turn, q.turn_dist) for q in got] == [(1, 1400), (0, 0), (1, 1380)] and counts["off the route"] == 1


def test_n3_a_gap_in_the_poses_is_made_up_for_by_looking_at_the_rest_of_the_route(cpp, tmp_path):
    ev = [route(TOWN_ROUTE, GOAL), state(SET), pose(10, 0), pose(160, 100, N, t=10000), end(10000)]
    rows, _c = sent(cpp, tmp_path, ev)
    assert rows[0][1].turn_dist == 1400 and rows[100][1].turn == 0
    assert (rows[-1][1].turn, rows[-1][1].turn_dist) == (2, 100)


def test_n3_a_change_of_preferred_lane_and_a_doubled_point(cpp, tmp_path):
    lanes = [(1, [(0, 0), (40, 0), (40, 0), (100, 0)], 0, 40, ""), (2, [(100, 3.5), (200, 3.5)], 0, 60, ""),
             (3, [(200, 3.5), (210, 3.5), (210, 13.5)], 1, 0, "Z")]
    got, counts = drive(cpp, tmp_path, [(40, 0), (99, 1), (102, 2), (120, 3.5)], lanes=[1, 2, 3], goal=(210, 13), pack=make_pack(lanes), every=1000)
    assert [(q.turn, q.turn_dist, q.limit) for q in got] == [(1, 1600, 40), (1, 1010, 40), (1, 980, 60), (1, 800, 60)]
    assert counts["off the route"] == 0


def test_n5_the_first_lanes_own_turn_is_not_announced(cpp, tmp_path):
    """The car starts on the left turn's lane, at its start, in it and at its end: what comes next is the right turn."""
    poses = [(150.5, 0, 0.0), (159, 0, 0.0), (160, 9.9, N)]
    for i, p in enumerate(poses):
        got, counts = drive(cpp, tmp_path / str(i), [p], lanes=TOWN_ROUTE[2:])
        assert (got[0].turn, got[0].street, counts["off the route"]) == (2, b"", 0), p


def test_n5_the_routes_lanes_decide_and_never_the_packs_successors(cpp, tmp_path):
    """A pack whose links lead from lane 10 to lanes the route does not take: the datagrams are those of the pack without links."""
    p = clmap.decode(make_pack(TOWN))
    lanes = [dict(id=ln.id, first_point=ln.first_point, count=ln.count, turn=ln.turn, limit=ln.limit, length=1, name=p.name(ln).decode(),
                  succs=[4, 5] if ln.id == 10 else []) for ln in p.lanes]
    linked = clmap.encode(MAP_ID, "x", lanes=lanes, points=p.points)
    assert linked != make_pack(TOWN) and clmap.result_line(linked).startswith("ok")
    poses = [(10 * i, 0) for i in range(16)]
    ev = [route(TOWN_ROUTE, GOAL), state(SET)] + [pose(x, y, t=50 * i) for i, (x, y) in enumerate(poses)]
    with_links, without = (replay(cpp, tmp_path / n, ev, p)[0][TO] for n, p in (("a", linked), ("b", make_pack(TOWN))))
    assert with_links == without and len(without) == 16


def test_n4_a_route_lane_that_is_not_in_the_pack(cpp, tmp_path):
    for i, lanes in enumerate(([10, 11, 12, 21], [9, 10], [10, 2**33], [10, -1], [])):
        got, counts = drive(cpp, tmp_path / str(i), [(50, 0)], lanes=lanes)
        assert got[0].flags & (clqm.F_ROUTE | clqm.F_TURN | clqm.F_LIMIT | clqm.F_STREET) == clqm.F_ROUTE, lanes
        assert counts["off the route"] == 1


def test_n5_a_goal_that_is_no_place_gives_no_arrive_but_the_turns_before_it_stand(cpp, tmp_path):
    for i, ev in enumerate((route(TOWN_ROUTE, (0, "nan")), route(TOWN_ROUTE, GOAL, frame="odom"), route(TOWN_ROUTE, (1e6, 0)))):
        rows, counts = sent(cpp, tmp_path / str(i), [ev, state(SET), pose(50, 0), pose(200, 120, t=5000)])
        assert [(q.turn, q.turn_dist, q.limit) for _ms, q in (rows[0], rows[-1])] == [(1, 1000, 50), (0, 0, 50)]
        assert counts["wrong frame"] + counts["out of range"] == 1


def test_n6_a_long_street_is_cut_at_a_character_and_a_broken_one_is_absent(cpp, tmp_path):
    names = [("x" * 40, b"x" * 40), ("x" * 41, b"x" * 40), ("x" * 39 + "\u00df", b"x" * 39), ("\u20ac" * 14, "\u20ac".encode() * 13),
             ("x" * 37 + "\U0001F697", b"x" * 37), ("a\x07b", None), ("a\x7f", None)]
    for i, (name, want) in enumerate(names):
        lanes = [(1, [(0, 0), (50, 0)], 0, 0, ""), (2, [(50, 0), (60, 0), (60, 10)], 1, 0, name)]
        got, counts = drive(cpp, tmp_path / str(i), [(0, 0)], lanes=[1, 2], pack=make_pack(lanes))
        assert got[0].turn_dist == 500 and got[0].street == (want or b"") and counts["out of range"] == (want is None), name
    lanes = [(1, [(0, 0), (50, 0)], 0, 0, ""), (2, [(50, 0), (60, 0), (60, 10)], 1, 0, "QQQQ")]
    for i, bad in enumerate((b"\xff", b"\x80", b"\xc0\xaf", b"\xed\xa0\x80", b"\xf4\x90\x80\x80", b"\xe2\x82", b"\xe0\x80\x80", b"\xc3A")):
        pack = clmap.rehash(make_pack(lanes).replace(b"QQQQ", b"Q" * (4 - len(bad)) + bad))
        got, counts = drive(cpp, tmp_path / ("b%d" % i), [(0, 0)], lanes=[1, 2], pack=pack)
        assert got[0].turn == 1 and not got[0].flags & clqm.F_STREET and counts["out of range"] == 1, bad


NAV = clqm.F_ROUTE | clqm.F_TURN | clqm.F_REMAIN | clqm.F_ARRIVAL | clqm.F_STREET | clqm.F_LIMIT


def test_n1_n2_the_route_state_gates_every_navigation_field(cpp, tmp_path):
    ev = [route(TOWN_ROUTE, GOAL), pose(50, 0), remaining(320, 40)]
    ev += [state(s, t=50 * (i + 1)) for i, s in enumerate((SET, 4, SET, 1, SET, ARRIVED, 0, SET))]
    rows, _c = sent(cpp, tmp_path, ev)
    flags = [q.flags & NAV for _ms, q in rows]
    assert flags == [0, NAV, 0, NAV, 0, NAV, clqm.F_ROUTE | clqm.F_TURN, 0, NAV]
    assert (rows[6][1].turn, rows[6][1].turn_dist) == (4, 0)
    assert all(q.flags & (clqm.F_POSE | clqm.F_MAP) == clqm.F_POSE | clqm.F_MAP for _ms, q in rows)


def test_n2_arrived_is_said_only_of_a_route_that_was_there(cpp, tmp_path):
    """An ARRIVED left over from the last route is not the new route's; the same route sent again is no new one; with no pose
    ARRIVED stands."""
    other = "ff" * 16
    ev = [route(TOWN_ROUTE, GOAL), state(ARRIVED), route(TOWN_ROUTE, GOAL, t=50), route(TOWN_ROUTE, GOAL, uuid=other, t=100),
          state(SET, t=150), state(ARRIVED, t=200)]
    rows, _c = sent(cpp, tmp_path, ev)
    assert [(bool(q.flags & clqm.F_ROUTE), q.turn) for _ms, q in rows] == [(True, 4), (True, 4), (False, 0), (True, 0), (True, 4)]


def test_n3_a_new_route_starts_anew_and_the_same_one_does_not(cpp, tmp_path):
    ev = [route(TOWN_ROUTE, GOAL), state(SET), pose(90, 0), pose(50, 0, t=50), route(TOWN_ROUTE, GOAL, t=100),
          route(TOWN_ROUTE, GOAL, uuid="ab" * 16, t=150)]
    rows, _c = sent(cpp, tmp_path, ev)
    assert [q.turn_dist for _ms, q in rows] == [600, 0, 0, 1000]


# --- the remaining values and the arrival -------------------------------------------------------------------------------------

def test_r1_remaining_is_the_messages_with_its_age_and_never_another_routes(cpp, tmp_path):
    ev = [remaining(1, 1), route(TOWN_ROUTE, GOAL, t=10), state(SET, t=10), remaining(123.44, 59.6, t=60), remaining(0, 0, t=220),
          remaining(-1, 5, t=260), remaining(5, 5, t=310), remaining(5, "nan", t=360), remaining(429496729.5, 4294967295.0, t=410),
          remaining(429496729.6, 1, t=460), route(TOWN_ROUTE, GOAL, uuid="cd" * 16, t=510), remaining(7, 7, t=560), end(600)]
    rows, counts = sent(cpp, tmp_path, ev)
    got = [(q.remain_dm, q.remain_s, q.remain_age) if q.flags & clqm.F_REMAIN else None for _ms, q in rows]
    assert got == [None, None, (1234, 60, 40), (1234, 60, 90), (1234, 60, 140), (0, 0, 30), None, (50, 5, 40), None,
                   (2**32 - 1, 2**32 - 1, 40), None, None, (70, 7, 40)]
    assert counts["out of range"] == 3


def test_s2_an_age_grows_and_stays_at_65535(cpp, tmp_path):
    ev = [route(TOWN_ROUTE, GOAL), state(SET), remaining(5, 5), path([(0, 0), (100, 0)]), objects([])]
    ev += [pose(50, 0, t=t) for t in (0, 65500, 70000)] + [end(70000)]
    rows, _c = sent(cpp, tmp_path, ev)
    by = dict(rows)
    for t in (0, 65500, 65550, 70000):
        want = min(t, 65535)
        assert (by[t].remain_age, by[t].path_age, by[t].obj_age) == (want, want, want), t


def test_r2_the_arrival_is_the_wall_clock_at_the_message_plus_its_time_and_the_offset(cpp, tmp_path):
    # WALL0 is 22:13:20
    base = [route(TOWN_ROUTE, GOAL), state(SET)]
    for i, (offset, time, want) in enumerate((("0", 0, 22 * 60 + 13), ("0", 39, 22 * 60 + 13), ("0", 40, 22 * 60 + 14),
                                              ("60", 0, 23 * 60 + 13), ("120", 0, 13), ("-720", 0, 10 * 60 + 13), ("-0", 0, 22 * 60 + 13),
                                              ("840", 6400, 14 * 60), ("0", 86399, 22 * 60 + 13))):
        rows, _c = sent(cpp, tmp_path / str(i), base + [remaining(5, time), end(2000)], offset=offset)
        assert {q.arrival for _ms, q in rows} == {want}, "the arrival does not creep while one message is held"
        assert all(q.flags & clqm.F_ARRIVAL for _ms, q in rows)
    rows, _c = sent(cpp, tmp_path / "day", base + [remaining(5, 86400)])
    assert rows[0][1].flags & NAV == clqm.F_ROUTE | clqm.F_REMAIN, "a day ahead or more a time of day says nothing"
    for i, kw in enumerate((dict(clock="unsynced"), dict(clock=""))):
        rows, _c = sent(cpp, tmp_path / ("u%d" % i), base + [remaining(5, 5)], **kw)
        assert rows[0][1].flags & NAV == clqm.F_ROUTE | clqm.F_REMAIN
    rows, _c = sent(cpp, tmp_path / "none", base + [end(0)])
    assert rows[0][1].flags & NAV == clqm.F_ROUTE


# --- the pose -------------------------------------------------------------------------------------------------------------------

def test_p1_the_pose_is_there_up_to_500_ms_and_everything_that_needs_it_goes_with_it(cpp, tmp_path):
    for late, last in ((0, 500), (1, 450)):
        ev = [route(TOWN_ROUTE, GOAL), state(SET), remaining(5, 5), path([(0, 0), (100, 0)]), objects([])]
        ev = [dict(e, t=1) for e in ev] + [pose(50, 0, t=50 - late), end(1000)]
        rows, counts = sent(cpp, tmp_path / str(late), ev)
        have = [ms for ms, q in rows if q.flags & clqm.F_POSE]
        assert have == list(range(50, last + 51, 50))
        for ms, q in rows:
            if ms in have:
                assert q.pose_age == ms - 50 + late and q.has_path and q.has_objects and q.turn and q.limit
            elif ms:
                assert not (q.has_path or q.has_objects)
                assert q.flags & (NAV | clqm.F_MAP) == clqm.F_MAP | clqm.F_ROUTE | clqm.F_REMAIN | clqm.F_ARRIVAL
        assert counts["off the route"] == 0


def test_the_poses_values_and_their_ranges(cpp, tmp_path):
    good = [(pose(1.234, -5.678, 0.1, 12.345, -0.5), (123, -568, 573, 1235, -500)),
            (pose(-100000, 100000, -0.1, -327.68, 32.767), (-10**7, 10**7, 35427, -32768, 32767)),
            (pose(0, 0, -1e-9), (0, 0, 0, 0, 0)), (pose(0, 0, 5 * math.pi), (0, 0, 18000, 0, 0)),
            (pose(0, 0, 2 * math.pi - 1e-5), (0, 0, 0, 0, 0))]
    rows, counts = sent(cpp, tmp_path / "good", [dict(p, t=50 * i) for i, (p, _w) in enumerate(good)])
    assert [(q.x, q.y, q.heading, q.speed, q.yaw) for _ms, q in rows] == [w for _p, w in good] and counts["out of range"] == 0
    bad = [pose(100000.01, 0), pose(0, -100000.01), pose("nan", 0), pose(0, "inf"), pose(0, 0, "nan"), pose(0, 0, "-inf"),
           pose(0, 0, 0, 327.68), pose(0, 0, 0, "nan"), pose(0, 0, 0, 0, 32.768), pose(0, 0, 0, 0, -32.769)]
    ev = [pose(1, 1)] + [dict(p, t=50 * (i + 1)) for i, p in enumerate(bad)]
    rows, counts = sent(cpp, tmp_path / "bad", ev)
    assert [bool(q.flags & clqm.F_POSE) for _ms, q in rows] == [True] + [False] * len(bad) and counts["out of range"] == len(bad)
    rows, counts = sent(cpp, tmp_path / "frame", [pose(1, 1), pose(2, 2, t=50, frame="odom"), pose(3, 3, t=100, frame="")])
    assert [q.x for _ms, q in rows] == [100] * 3 and [q.pose_age for _ms, q in rows] == [0, 50, 100] and counts["wrong frame"] == 2


# --- the lists -------------------------------------------------------------------------------------------------------------------

def test_l1_the_path_starts_nearest_the_car_and_has_a_point_every_2_m(cpp, tmp_path):
    line = [(0, 0), (3, 0), (10, 0), (10, 5)]
    for i, (p, want) in enumerate((((0, 0), [(0, 0), (200, 0), (400, 0), (600, 0), (800, 0), (1000, 0), (1000, 200), (1000, 400)]),
                                   ((4, 1), [(0, -100), (200, -100), (400, -100), (600, -100), (600, 100), (600, 300)]),
                                   ((4, 1, N), [(-100, 0), (-100, -200), (-100, -400), (-100, -600), (100, -600), (300, -600)]),
                                   ((10, 3), [(0, 0), (0, 200)]), ((10, 3.5), None), ((20, 20), None))):
        rows, counts = sent(cpp, tmp_path / str(i), [pose(*p), path(line)])
        q = rows[0][1]
        assert (q.path if q.has_path else None) == want and counts["out of range"] == 0 and not q.flags & clqm.F_CUT


def test_l1_the_horizon_of_60_points_is_no_cut_and_what_gives_no_path(cpp, tmp_path):
    rows, counts = sent(cpp, tmp_path / "long", [pose(0.5, 0), path([(i / 3, 0) for i in range(900)])])
    q = rows[0][1]
    assert q.path == [(200 * i, 0) for i in range(60)] and not q.flags & clqm.F_CUT and counts["cut"] == 0
    for i, (pts, bad) in enumerate((([], 0), ([(0, 0)], 0), ([(0, 0), (0, 0)], 0), ([(0, 0), (1.9, 0)], 0), ([(0, 0), ("nan", 0)], 1),
                                    ([(0, 0), (10, 1e9)], 1), ([(400, 0), (500, 0)], 1))):
        rows, counts = sent(cpp, tmp_path / str(i), [path([(0, 0), (50, 0)]), pose(0, 0), path(pts, t=50)])
        assert rows[0][1].has_path and not rows[1][1].has_path and counts["out of range"] == bad, pts
    rows, counts = sent(cpp, tmp_path / "frame", [path([(0, 0), (50, 0)]), pose(0, 0), path([(9, 9), (20, 20)], t=50, frame="base_link")])
    assert rows[1][1].path == rows[0][1].path and rows[1][1].path_age == 50 and counts["wrong frame"] == 1


def test_l2_the_crowd_of_40_gives_the_32_nearest_and_b9(cpp, tmp_path):
    rng = random.Random(20261219)
    crowd = [(1, rng.uniform(-100, 100), rng.uniform(-100, 100), 0, 4, 2, 1.5) for _ in range(40)]
    rows, counts = sent(cpp, tmp_path / "40", [pose(5, -7, 1.0), objects(crowd)])
    q = rows[0][1]
    near = sorted(crowd, key=lambda o: math.hypot(o[1] - 5, o[2] + 7))[:32]
    back = [complex(o.x, o.y) * cmath.exp(1j * math.radians(q.heading / 100)) + complex(q.x, q.y) for o in q.objects]
    assert all(abs(b - complex(100 * o[1], 100 * o[2])) < 2 for b, o in zip(back, near)) and len(back) == 32
    assert q.flags & clqm.F_CUT and counts["cut"] == 1
    rows, counts = sent(cpp, tmp_path / "32", [pose(5, -7, 1.0), objects(crowd[:32])])
    assert len(rows[0][1].objects) == 32 and not rows[0][1].flags & clqm.F_CUT and counts["cut"] == 0


def test_l2_l3_an_objects_place_heading_size_and_class(cpp, tmp_path):
    items = [(1, 10, 2, 0, 4.5, 1.8, 1.5), (2, 10, 3, N, 30, 2.55, 3.5), (3, 10, 4, W, 12.04, 2.5, 0.04), (5, 10, 5, S, 0, -1, 1)]
    items += [(label, 20 + label, 0, 0, 1, 1, 1) for label in (0, 4, 6, 7, 8, 99, -1)]
    items += [(1, 150, 0, 0, 4, 2, 1), (1, 150.01, 0, 0, 4, 2, 1), (1, 0, -151, 0, 4, 2, 1)]
    rows, counts = sent(cpp, tmp_path / "a", [pose(0, 0), objects(items)])
    q = rows[0][1]
    got = {(o.x, o.y): (o.cls, o.heading, o.length, o.width, o.height) for o in q.objects}
    assert got[(1000, 200)] == (1, 0, 45, 18, 15) and got[(1000, 300)] == (2, 9000, 255, 26, 35)
    assert got[(1000, 400)] == (3, 18000, 120, 25, 1) and got[(1000, 500)] == (4, 27000, 1, 1, 10)
    assert [got[(100 * (20 + k), 0)][0] for k in (4, 6, 7, 8, 99, -1)] == [0, 5, 0, 0, 0, 0]
    assert [o.x for o in q.objects if o.x > 11900] == [15000] and not q.flags & clqm.F_CUT and counts["out of range"] == 0
    rows, _c = sent(cpp, tmp_path / "b", [pose(0, 0, N), objects([(1, 10, 2, 0, 4.5, 1.8, 1.5)])])
    assert [(o.x, o.y, o.heading) for o in rows[0][1].objects] == [(200, -1000, 27000)]


def test_l2_sees_nothing_is_said_only_by_an_empty_message(cpp, tmp_path):
    car = (1, 5, 0, 0, 4, 2, 1)
    ev = [pose(0, 0), objects([car], t=50), objects([], t=100), objects([("x", 0, 0, 0, 0, 0, 0)][:0], t=150, frame="base_link"),
          objects([car, (1, "nan", 0, 0, 4, 2, 1)], t=200), objects([(1, 5, 0, 0, "inf", 2, 1)], t=250), objects([(1, 500, 0, 0, 4, 2, 1)], t=300),
          objects([(1, 500, 0, 0, 4, 2, 1), (1, 5, 0, "nan", 4, 2, 1)], t=350)]
    rows, counts = sent(cpp, tmp_path, ev)
    assert [(q.has_objects, len(q.objects), q.obj_age) for _ms, q in rows] == [
        (False, 0, 0), (True, 1, 0), (True, 0, 0), (True, 0, 50), (True, 1, 0), (False, 0, 0), (True, 0, 0), (False, 0, 0)]
    assert [bool(q.flags & clqm.F_CUT) for _ms, q in rows] == [False] * 4 + [True, True, False, True], "a lost object is told"
    assert counts["wrong frame"] == 1 and counts["out of range"] == 3


def test_a_recording_that_began_before_the_sender_is_entered_where_it_is_by_now(cpp, tmp_path):
    """The run starts at 5e12 ns of the test's clock, 1230 ms after the recording's beginning: from its first datagram on each is what
    the same recording gives at that time, and the ticks before it are no missed ones."""
    ev = [route(TOWN_ROUTE, GOAL), state(SET)] + [dict(pose(t / 100, 0), t=t) for t in range(0, 3001, 50)]
    got, counts = replay(cpp, tmp_path, ev, more=("--began-ns", str(5 * 10**12 - 1230 * 10**6)))
    rows = [(ms, clqm.decode(d)) for ms, d in got[TO]]
    # the tick that was due at 1200 is sent at once, the next at 1250, which is 20 ms later
    assert [ms for ms, _q in rows] == [0] + list(range(20, 1771, 50)) and counts["ticks missed"] == 0
    assert [(q.x, q.pose_age) for _ms, q in rows] == [(1200, 30)] + [(t, 0) for t in range(1250, 3001, 50)]
    args = args_of(tmp_path, ev, make_pack(TOWN))
    assert refused(cpp, args + ["--began-ns", str(9 * 10**17)]) == (1, "sdv-scene-send: --began-ns is later than now\n")
    for wrong in ("", "-1", "1.5", "1" * 19, "x"):
        rc, err = refused(cpp, args + ["--began-ns", wrong])
        assert rc == 2 and err.endswith("--began-ns: not a time in ns\n"), wrong


# --- T1: whose seconds ------------------------------------------------------------------------------------------------------

def paced(cpp, tmp, clock_lines, lasts=5000):
    """{ms: (speed, yaw rate, whether there is an arrival)} of a car at 10 m/s and 0.1 rad/s with a remaining time."""
    ev = [route(TOWN_ROUTE, GOAL), state(SET), remaining(370.0, 600.0)] + clock_lines
    ev += [dict(pose(t / 200, 0, speed=10.0, yaw_rate=0.1), t=t) for t in range(0, lasts + 1, 50)]
    rows, _counts = sent(cpp, tmp, ev)
    assert all(q.flags & clqm.F_REMAIN and q.remain_s == 600 and q.x == ms // 2 for ms, q in rows if ms <= lasts)
    # the car's own speed is always there: in the head, or in a section of its own while the head's is 0
    assert all(q.car == 1000 and q.nsections == (q.speed == 0) for ms, q in rows if ms <= lasts)
    return {ms: (q.speed, q.yaw, bool(q.flags & clqm.F_ARRIVAL)) for ms, q in rows if ms <= lasts}


ON, OFF = (1000, 100, True), (0, 0, False)


def test_t1_speed_and_arrival_only_while_the_simulated_seconds_are_the_walls(cpp, tmp_path):
    def run_of(name, lines):
        return paced(cpp, tmp_path / name, lines)

    assert set(run_of("no clock", []).values()) == {ON}
    # a simulator at half speed, a quick one, one that is paused, one 3 % slow: never
    for rate in (0.5, 2, 0, 0.97):
        assert set(run_of("rate %g" % rate, clocks(rate, 0, 5000)).values()) == {OFF}, rate
    # with the wall: from the end of the first whole window on
    got = run_of("wall", clocks(1, 0, 5000))
    assert {v for ms, v in got.items() if ms < 2000} == {OFF} and {v for ms, v in got.items() if ms >= 2000} == {ON}
    # it slows down to half at 3000: 50 ms behind at 3100, and never again
    got = run_of("slows", clocks(1, 0, 3000) + [clock(10**12 + 3000 + (t - 3000) // 2, t) for t in range(3050, 5001, 50)])
    assert {v for ms, v in got.items() if 2000 <= ms < 3100} == {ON} and {v for ms, v in got.items() if ms >= 3100} == {OFF}
    # its last message at 3000: over 200 ms later nothing says how it runs
    got = run_of("silent", clocks(1, 0, 3000))
    assert {v for ms, v in got.items() if 2000 <= ms <= 3200} == {ON} and {v for ms, v in got.items() if ms > 3200} == {OFF}
    # a jump back, a simulation started again: a new window
    got = run_of("again", clocks(1, 0, 2500) + clocks(1, 2550, 5000, sim0=0))
    assert [got[ms] for ms in (2500, 2550, 4500, 4550)] == [ON, OFF, OFF, ON]


# ============================================================ the model

class Model:
    """The README's rules written again: complex numbers, the route as one list of pieces, every age from the recording's
    own ms. expect() gives the fields a datagram must decode to."""

    def __init__(self, pack, offset):
        p = clmap.decode(pack)
        self.map_id = p.map_id
        self.lanes = {}
        for ln in p.lanes:
            pts = [complex(*p.points[ln.first_point + i]) for i in range(ln.count)]
            self.lanes[ln.id] = (pts, ln.turn, ln.limit, p.name(ln))
        self.offset = offset
        self.pose = self.route = self.state = self.path = self.objects = self.remaining = None
        self.clocks, self.whole = [], None               # /clock's (t, sim) since the window began; how the last window ended

    def feed(self, e):
        kind = e["type"]
        if kind == "route":
            key = bytes.fromhex(e["uuid"]) + b"".join(struct.pack("<Q", x) for x in e["lanes"])
            if self.route is not None and self.route["key"] == key:
                return
            r = {"key": key, "t": e["t"], "pieces": [], "start": [], "at": None, "lanes": e["lanes"], "goal": None}
            arc = 0.0
            if all(x in self.lanes for x in e["lanes"]):
                for i, x in enumerate(e["lanes"]):
                    r["start"].append(arc)
                    pts = self.lanes[x][0]
                    for a, b in zip(pts, pts[1:]):
                        if a != b:
                            r["pieces"].append((i, arc, a, b))
                            arc += abs(b - a)
                last = [p for p in r["pieces"] if p[0] == len(e["lanes"]) - 1]
                goal = 100 * complex(*e["goal"])
                r["goal"] = min((self.foot(p, goal, 0.0) for p in last), key=lambda f: f[0])[1]
            self.route = r
        elif kind == "clock":
            self.clocks.append((e["t"], e["sim"]))
            offsets = [sim - t for t, sim in self.clocks]
            if abs(offsets[-1] - offsets[0]) > 40:
                self.whole, self.clocks = False, self.clocks[-1:]
            elif e["t"] - self.clocks[0][0] >= 2000:
                self.whole, self.clocks = True, self.clocks[-1:]
        elif kind in ("pose", "route_state", "path", "objects", "remaining"):
            setattr(self, {"route_state": "state"}.get(kind, kind), e)

    @staticmethod
    def foot(piece, z, floor):
        """(distance, arc, lane) of the piece's point nearest z at an arc of floor or more."""
        i, arc, a, b = piece
        along = (b - a) / abs(b - a)
        s = min(max(((z - a) * along.conjugate()).real, floor - arc, 0.0), abs(b - a))
        return abs(z - a - along * s), arc + s, i

    def place(self, z, yaw, now):
        r = self.route
        lane, floor = r["at"] or (0, 0.0)
        def within(lane, floor, top):
            feet = []
            for p in r["pieces"]:
                if p[0] < lane or p[1] > top or p[1] + abs(p[3] - p[2]) < floor - 1e-6:
                    continue
                if abs(cmath.phase((p[3] - p[2]) * cmath.exp(-1j * yaw))) > math.pi / 3:
                    continue
                d, s, i = self.foot(p, z, floor)
                if s > top:
                    s = top
                    d = abs(z - p[2] - (p[3] - p[2]) / abs(p[3] - p[2]) * (s - p[1]))
                feet.append((d, s, i))
            return feet

        def nearest(feet):
            least = min((f[0] for f in feet), default=math.inf)
            return next((f for f in feet if f[0] <= least + 1e-5), None) if least <= 500 else None

        got = nearest(within(lane, floor, floor + 5000)) if r["at"] else None
        if got is None:
            # no further on than 250 km/h since the last place allows; the first stretch within 5 m, not the nearest
            top = floor + 5000 + (now - r["seen"]) * 250 / 36 if r["at"] else math.inf
            first = next((f for f in within(lane, floor, top) if f[0] <= 500), None)
            if first is None:
                return None
            got = nearest(within(first[2], first[1], first[1] + 5000))
        r["at"], r["seen"] = (got[2], got[1]), now
        return r["at"]

    def expect(self, now, wall_s, synced):
        out = {"flags": clqm.F_MAP | clqm.F_SIM, "map_id": self.map_id}
        wall = not self.clocks or bool(self.whole and now - self.clocks[-1][0] <= 200)
        e = self.pose
        fresh = e is not None and now - e["t"] <= 500
        if fresh:
            out["flags"] |= clqm.F_POSE
            out.update(x=e["x"] * 100, y=e["y"] * 100, heading=math.degrees(e["yaw"]) * 100 % 36000, speed=e["speed"] * 100 * wall,
                       car=e["speed"] * 100, yaw=e["yaw_rate"] * 1000 * wall, pose_age=now - e["t"])
            exact = complex(out["x"], out["y"])
            # the car frame is that of the pose as the datagram carries it, rounded
            car, turn_back = complex(round(out["x"]), round(out["y"])), cmath.exp(-1j * math.radians(round(out["heading"]) / 100))
            if self.path is not None:
                out["path_age"] = min(now - self.path["t"], 65535)
                out["path"] = self.resampled(car, turn_back)
            if self.objects is not None:
                items = []
                for label, x, y, yaw, ln, w, h in self.objects["objects"]:
                    z = (100 * complex(x, y) - car) * turn_back
                    items.append((abs(z), {1: 1, 2: 2, 3: 3, 5: 4, 6: 5}.get(label, 0), z, math.degrees(yaw - e["yaw"]) * 100 % 36000,
                                  [min(max(v * 10, 1), 255) for v in (ln, w, h)]))
                items = sorted((i for i in items if i[0] <= 15000), key=lambda i: i[0])
                out["obj_age"], out["objects"] = min(now - self.objects["t"], 65535), items[:32]
                if len(items) > 32:
                    out["flags"] |= clqm.F_CUT
        r, st = self.route, self.state
        if r is None or st is None:
            return out
        if st["state"] == ARRIVED and st["t"] >= r["t"]:
            out["flags"] |= clqm.F_ROUTE | clqm.F_TURN
            out.update(route_id=fnv(r["key"]), turn=4, turn_dist=0)
        if st["state"] != SET:
            return out
        out["flags"] |= clqm.F_ROUTE
        out["route_id"] = fnv(r["key"])
        m = self.remaining
        if m is not None and m["t"] >= r["t"]:
            out["flags"] |= clqm.F_REMAIN
            out.update(remain_dm=m["distance"] * 10, remain_s=m["time"], remain_age=min(now - m["t"], 65535))
            if synced and wall and round(m["time"]) < 86400:
                out["flags"] |= clqm.F_ARRIVAL
                out["arrival"] = int((wall_s - (now - m["t"]) / 1000 + round(m["time"])) // 60 + self.offset) % 1440
        at = self.place(exact, e["yaw"], e["t"]) if fresh and r["pieces"] else None
        if at is None:
            return out
        lane, arc = at
        if self.lanes[r["lanes"][lane]][2]:
            out["flags"] |= clqm.F_LIMIT
            out["limit"] = self.lanes[r["lanes"][lane]][2]
        out["flags"] |= clqm.F_TURN
        out.update(turn=4, turn_dist=max(0.0, r["goal"] - arc) / 10)
        for i in range(lane + 1, len(r["lanes"])):
            _pts, turn, _limit, name = self.lanes[r["lanes"][i]]
            if turn:
                out.update(turn=turn, turn_dist=(r["start"][i] - arc) / 10)
                if name:
                    out["flags"] |= clqm.F_STREET
                    out["street"] = name
                break
        return out

    def resampled(self, car, turn_back):
        pts = [100 * complex(*p) for p in self.path["points"]]
        pieces, arc = [], 0.0
        for a, b in zip(pts, pts[1:]):
            if a != b:
                pieces.append((0, arc, a, b))
                arc += abs(b - a)
        if not pieces:
            return None
        first = min((self.foot(p, car, 0.0) for p in pieces), key=lambda f: f[0])[1]
        out = []
        for k in range(60):
            s = first + 200 * k
            if s > arc + 1e-6:
                break
            _i, s0, a, b = [p for p in pieces if p[1] <= s + 1e-6][-1]
            out.append((a + (b - a) / abs(b - a) * (s - s0) - car) * turn_back)
        return out if len(out) >= 2 else None


def agree(q, want):
    """The decoded datagram against the model's, to the wire's last digit."""
    assert q.flags == want["flags"], (hex(q.flags), hex(want["flags"]))
    for k in ("map_id", "route_id", "pose_age", "remain_age", "arrival", "turn", "limit"):
        assert getattr(q, k) == want.get(k, 0), k
    assert q.street == want.get("street", b"")
    for k in ("x", "y", "speed", "car", "yaw", "turn_dist", "remain_dm", "remain_s"):
        assert abs(getattr(q, k) - want.get(k, 0)) <= 0.5001, (k, getattr(q, k), want.get(k, 0))

    def around(a, b):
        return abs((a - b + 18000) % 36000 - 18000)

    assert around(q.heading, want.get("heading", 0)) <= 0.5001

    def close(x, y, z):
        return abs(x - z.real) <= 0.5001 and abs(y - z.imag) <= 0.5001

    assert q.has_path == (want.get("path") is not None)
    if q.has_path:
        assert q.path_age == want["path_age"] and len(q.path) == len(want["path"])
        assert all(close(x, y, z) for (x, y), z in zip(q.path, want["path"]))
    assert q.has_objects == ("objects" in want)
    if q.has_objects:
        assert q.obj_age == want["obj_age"] and len(q.objects) == len(want["objects"])
        for o, (_d, cls, z, heading, size) in zip(q.objects, want["objects"]):
            assert o.cls == cls and close(o.x, o.y, z) and around(o.heading, heading) <= 1.0001
            assert all(abs(a - b) <= 0.5001 for a, b in zip((o.length, o.width, o.height), size))


def random_drive(seed):
    """A random chain of lanes, a car that follows it with a wobble, stops, gaps, jumps and turns away, and the other messages
    at times of their own."""
    rng = random.Random(seed)
    lanes, z, yaw = [], complex(rng.uniform(-500, 500), rng.uniform(-500, 500)), rng.uniform(-3, 3)
    line = []                                            # (place, heading) every 0.5 m
    for i in range(rng.randint(2, 9)):
        turn = rng.choice([0, 0, 1, 2, 3])
        pts = [z]
        for _ in range(rng.randint(1, 5)):
            yaw += rng.uniform(-0.3, 0.3) + {0: 0, 1: 0.5, 2: -0.5, 3: 0.9}[turn]
            step = rng.uniform(2, 30)
            line += [(z + cmath.rect(k / 2, yaw), yaw) for k in range(int(step * 2))]
            z += cmath.rect(step, yaw)
            z = complex(round(z.real, 2), round(z.imag, 2))
            pts.append(z)
        if rng.random() < 0.2:
            z += cmath.rect(3.5, yaw + math.pi / 2)      # the next preferred lane is the one beside
            z = complex(round(z.real, 2), round(z.imag, 2))
        lanes.append((100 + 7 * i, [(p.real, p.imag) for p in pts], turn, rng.choice([0, 30, 50, 250]),
                      rng.choice(["", "Weg %d" % i, "Stra\u00dfe"])))
    ids = [ln[0] for ln in lanes]
    goal = lanes[-1][1][-1]
    ev = []
    at, t, lasts = rng.choice([0, 0, rng.randrange(len(line))]), 0, rng.randint(2000, 5000)
    while t <= lasts:
        here, heading = line[min(max(at, 0), len(line) - 1)]
        here += cmath.rect(rng.choice([0, 0.3, 2, 4.9, 5.2, 8]) * rng.random(), rng.uniform(-3.1, 3.1))
        heading += rng.choice([0, 0.05, 0.9, 1.2, 3]) * rng.uniform(-1, 1)
        ev.append(pose(here.real, here.imag, heading, rng.uniform(-5, 20), rng.uniform(-1, 1), t=t))
        at += rng.choice([0, 1, 2, 5, 12, -2])
        if rng.random() < 0.03:
            at += rng.randint(-100, 300)
        t += rng.choice([20, 30, 50, 50, 70, 70, 510, 700] if rng.random() < 0.1 else [20, 30, 50])
    uuids = [UUID, "ee" * 16]
    for k in range(rng.randint(1, 3)):
        ev.append(route(ids if rng.random() < 0.9 else ids + [5], goal, uuid=rng.choice(uuids), t=0 if k == 0 else rng.randint(0, lasts)))
    ev.append(state(SET, t=rng.randint(0, 100)))
    ev += [state(rng.choice([0, 1, SET, SET, SET, ARRIVED, 4]), t=rng.randint(0, lasts)) for _ in range(rng.randint(0, 4))]
    for _ in range(rng.randint(0, 5)):
        ev.append(remaining(rng.uniform(0, 5000), rng.uniform(0, 90000), t=rng.randint(0, lasts)))
    for _ in range(rng.randint(0, 8)):
        k = rng.randrange(len(line))
        ev.append(path([(p.real, p.imag) for p, _h in line[k:k + rng.randint(0, 400)]], t=rng.randint(0, lasts)))
    for _ in range(rng.randint(0, 8)):
        c = line[rng.randrange(len(line))][0]
        ev.append(objects([(rng.randint(0, 8), c.real + rng.uniform(-150, 150), c.imag + rng.uniform(-150, 150), rng.uniform(-7, 7),
                            rng.uniform(0, 30), rng.uniform(0, 4), rng.uniform(0, 4)) for _ in range(rng.choice([0, 3, 20, 60]))],
                          t=rng.randint(0, lasts)))
    if seed % 2:                                         # a /clock: with the wall, near it, far from it; changes, jitter and a gap
        sim, t, rate, end_, jitter = rng.randrange(10**12), rng.randint(0, 300), rng.choice([1, 1, 1.01, 0.5]), lasts + 1500, rng.choice([0, 15, 30])
        while t < end_:
            ev.append(clock(round(sim) + rng.randint(0, jitter), t))
            step = 500 if rng.random() < 0.01 else 50
            t, sim = t + step, sim + rate * step
            if rng.random() < 0.01:
                rate = rng.choice([0, 0.9, 1, 1, 2])
    return make_pack(lanes), ev


def test_the_sender_agrees_with_the_model_tick_by_tick_on_random_drives(cpp, tmp_path):
    seen, cut, compared, turns, off, paces = 0, 0, 0, set(), 0, set()
    for seed in range(40):
        pack, ev = random_drive(seed)
        offset, clock = random.Random(seed).choice([-300, 0, 60, 120]), "synced" if seed % 5 else "unsynced"
        rows, counts = sent(cpp, tmp_path / str(seed), ev, pack, offset=str(offset), clock=clock)
        model, todo = Model(pack, offset), sorted(ev, key=lambda e: e["t"])
        for ms, q in rows:
            while todo and todo[0]["t"] <= ms:
                model.feed(todo.pop(0))
            try:
                agree(q, model.expect(ms, (WALL0 + ms * 10**6) / 10**9, clock == "synced"))
            except AssertionError as e:
                raise AssertionError("seed %d at %d ms: %s" % (seed, ms, e)) from e
            if model.clocks and model.pose and round(100 * model.pose["speed"]) and q.flags & clqm.F_POSE:
                paces.add(bool(q.speed))
            seen |= q.flags
            cut += bool(q.flags & clqm.F_CUT)
            turns.add(q.turn)
            compared += 1
        assert todo == []
        off += counts["off the route"]
    assert seen == 0x3FF and cut and turns == {0, 1, 2, 3, 4} and off, "the corpus reaches every bit, turn and the off-route case"
    assert compared > 2000 and paces == {True, False}, "with a /clock, speeds that were sent and speeds that were not"


def test_the_real_packs_along_their_routes(cpp, tmp_path):
    """Each real route driven down its lanes' middle: the model holds tick by tick, the car is on the route all the way, and
    the turns said are the pack's turns of the route's lanes after the first, in order, and then arrive."""
    packs, routes = os.environ.get(ENV_PACKS), os.environ.get(ENV_ROUTES)
    if not packs or not routes:
        pytest.skip("the real packs are not in the repository: give %s and %s" % (ENV_PACKS, ENV_ROUTES))
    found = [(f, f.read_bytes()) for f in sorted(Path(packs).glob("*.qcm"))]
    assert len(found) == 2
    got = vectors(cpp, [{"op": "pack", "hex": b.hex()} for _f, b in found])
    assert [g["result"] for g in got] == [clmap.result_line(b) for _f, b in found] and all(g["result"].startswith("ok") for g in got)
    named = {name: rt["lanes"] for m in json.loads(Path(routes).read_text(encoding="utf-8")).values() for name, rt in m.items()}
    driven = []
    for f, real in found:
        # the map file is not here either: the pack goes under the id of the stand-in this file writes
        pack = clmap.rehash(clmap.patched(real, (MAP_ID_AT, struct.pack("<I", MAP_ID))))
        p = clmap.decode(pack)
        lanes = {ln.id: ln for ln in p.lanes}
        for name, ids in sorted(named.items()):
            if not all(i in lanes for i in ids):
                continue
            ev, t = [state(SET)], 0
            for i in ids:
                pts = [complex(*p.points[lanes[i].first_point + k]) / 100 for k in range(lanes[i].count)]
                for a, b in zip(pts, pts[1:]):
                    for k in range(max(1, int(abs(b - a) / 2))):
                        z = a + (b - a) * k / max(1, int(abs(b - a) / 2))
                        ev.append(pose(z.real, z.imag, cmath.phase(b - a) if a != b else 0.0, t=t))
                        t += 50
            goal = pts[-1]
            ev.append(route(ids, (goal.real, goal.imag)))
            rows, counts = sent(cpp, tmp_path / (f.stem + name), ev, pack)
            model, todo, said = Model(pack, 0), sorted(ev, key=lambda e: e["t"]), []
            for ms, q in rows:
                while todo and todo[0]["t"] <= ms:
                    model.feed(todo.pop(0))
                agree(q, model.expect(ms, (WALL0 + ms * 10**6) / 10**9, True))
                at = model.route["at"][0]
                if (at, q.turn) not in said:
                    said.append((at, q.turn))
            assert counts["off the route"] == 0, name
            turns = [lanes[i].turn for i in ids]
            assert said == [(k, next((x for x in turns[k + 1:] if x), 4)) for k in range(len(ids))], name
            driven.append(name)
    assert sorted(driven) == sorted(named)


# ============================================================ the C reader, the sockets, the clock, the refusals

READER_C = r"""
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "cl_qm.h"
int main(int argc, char **argv)
{
	static char line[8192];
	static cl_qm_ctx c;
	unsigned char buf[2048];
	(void)argc;
	cl_qm_init(&c);
	cl_qm_set_pack(&c, (uint32_t)strtoul(argv[1], NULL, 10));
	while (fgets(line, sizeof line, stdin)) {
		char *hex;
		size_t n = 0;
		unsigned v;
		unsigned long now = strtoul(line, &hex, 10);
		for (hex++; sscanf(hex, "%2x", &v) == 1; hex += 2)
			buf[n++] = (unsigned char)v;
		printf("%d", cl_qm_step_live(&c, now, 1, buf, n));
		printf(" %d %d %d %u", c.qm_fresh, c.map_ok, c.view.turn, (unsigned)c.view.turn_dist_dm);
		printf(" %s %d\n", (char *)c.view.street, c.view.path_count);
	}
	return 0;
}
"""


def test_a_replay_over_loopback_into_the_c_decoder(cpp, tmp_path):
    if shutil.which("gcc") is None:
        skip_or_fail("no gcc on PATH")
    (tmp_path / "reader.c").write_text(READER_C, encoding="ascii")
    subprocess.run(["gcc", "-std=c99", "-Wall", "-Wextra", "-Werror", "-I", str(CLUSTER), "-o", str(tmp_path / "reader"),
                    str(tmp_path / "reader.c"), *(str(CLUSTER / n) for n in ("cl_qm.c", "cl_step.c", "cl_feed.c")), "-lm"], check=True, timeout=120)
    ev = [route(TOWN_ROUTE, GOAL), state(SET), path([(0, 0), (150, 0)])] + [pose(i, 0, speed=20.0, t=50 * i) for i in range(21)]
    got, _c = replay(cpp, tmp_path / "r", ev)
    text = "".join("%d %s\n" % (ms, d.hex()) for ms, d in got[TO])
    p = subprocess.run([str(tmp_path / "reader"), str(MAP_ID)], input=text, capture_output=True, text=True, timeout=60, check=True)
    assert p.stdout.splitlines() == ["19 0 0 0 0  0"] + ["0 1 1 1 %d Linksweg 60" % (1500 - 10 * i) for i in range(1, 21)], "held, then taken"


def test_a_second_destination_gets_the_same_bytes(cpp, tmp_path):
    got, counts = replay(cpp, tmp_path, [pose(0, 0), end(500)], to2=TO2, addresses=(TO, TO2))
    assert len(got[TO]) == 11 and got[TO2] == got[TO] and counts["--to"] == counts["--to2"] == (11, 0)


def test_a_closed_destination_is_counted_and_holds_nothing_back(cpp, tmp_path):
    """--to2 has no listener for its first n datagrams; from then on it misses none. An odd n and an even one: a sender that
    lost the datagram on which it hears of a refusal would lose every second one."""
    for n in (9, 10):
        def on_sleep(ms, ns, sink, last=50 * (n - 1)):
            if ms == last:
                sink.open(TO2)
            return ns

        got, counts = replay(cpp, tmp_path / str(n), [pose(0, 0), end(1000)], to2=TO2, addresses=(TO,), on_sleep=on_sleep)
        assert len(got[TO]) == 21 and counts["--to"] == (21, 0)
        assert got[TO2] == got[TO][n:] and counts["--to2"] == (21 - n, n)
    got, counts = replay(cpp, tmp_path / "first", [pose(0, 0), end(1000)], to2=TO2, addresses=(TO2,))
    assert len(got[TO2]) == 21 and counts["--to2"] == (21, 0) and counts["--to"] == (1, 20), "--to closed holds --to2 back no more"


def test_a_late_tick_is_counted_and_not_made_up_for(cpp, tmp_path):
    def on_sleep(ms, ns, sink):
        return ns + 130 * 10**6 if ms == 100 else ns     # the tick due at 150 ms wakes at 280 ms

    got, counts = replay(cpp, tmp_path, [pose(0, 0)] + [pose(1, 0, t=260), end(400)], on_sleep=on_sleep)
    rows = [(ms, clqm.decode(d)) for ms, d in got[TO]]
    assert [ms for ms, _q in rows] == [0, 50, 100, 280, 300, 350, 400] and counts["ticks missed"] == 2
    assert [q.seq for _ms, q in rows] == list(range(1, 8)) and [q.pose_age for _ms, q in rows][3:5] == [20, 40]


def test_the_deployed_binary_on_the_real_clock_and_on_sigterm(cpp, tmp_path):
    sink = Sink((TO,))
    try:
        args = args_of(tmp_path, [pose(0, 0), end(150)], make_pack(TOWN))
        p = subprocess.run([str(cpp["sdv-scene-send"])] + args, capture_output=True, text=True, timeout=60,
                           env=dict(ENV, SDV_SCENE_TEST_CLOCK="synced"))
        assert p.returncode == 0 and p.stdout.startswith("sdv-scene-send: datagrams ") and p.stderr == ""
        sink.drain(0)
        assert sink.got[TO] and clqm.decode(sink.got[TO][0][1]).seq == 1
        n = len(sink.got[TO])
        args = args_of(tmp_path, [pose(0, 0), end(86400000)], make_pack(TOWN))
        q = subprocess.Popen([str(cpp["sdv-scene-send"])] + args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=ENV)
        try:
            assert select.select([sink.socks[TO]], [], [], 30)[0], "the first datagram"
            q.send_signal(signal.SIGTERM)
            out, err = q.communicate(timeout=30)
        finally:
            q.kill()
        assert q.returncode == 0 and out.startswith(b"sdv-scene-send: datagrams ") and err == b"" and n
    finally:
        sink.close()


def refused(cpp, args):
    p = subprocess.run([str(cpp["sdv-scene-send"])] + args, capture_output=True, text=True, timeout=30, env=ENV)
    assert p.stdout == ""
    return p.returncode, p.stderr


def test_it_does_not_start_on_another_map_or_a_broken_pack(cpp, tmp_path):
    ev = [pose(0, 0)]
    assert refused(cpp, args_of(tmp_path, ev, make_pack(TOWN, MAP_ID ^ 1))) == (
        1, "sdv-scene-send: the pack was not made from this map file\n")
    assert refused(cpp, args_of(tmp_path, ev, make_pack(TOWN)[:-1])) == (1, "sdv-scene-send: the pack: refused by rule 6\n")
    assert refused(cpp, args_of(tmp_path, ev, bytes(clmap.MAX_BYTES + 1))) == (1, "sdv-scene-send: the pack: too-large\n")
    for name, what in (("map.osm", "the map file"), ("pack.qcm", "the pack"), ("rec.jsonl", "the recording")):
        args = args_of(tmp_path, ev, make_pack(TOWN))
        (tmp_path / name).unlink()
        assert refused(cpp, args) == (1, "sdv-scene-send: %s: missing\n" % what)


def test_the_command_line_takes_only_its_form_and_echoes_nothing(cpp, tmp_path):
    good = args_of(tmp_path, [pose(0, 0)], make_pack(TOWN))

    def swap(option, value):
        out = list(good)
        out[out.index(option) + 1] = value
        return out

    over = ".".join(["172", "32", "0", "1"]), ".".join(["172", "15", "0", "1"]), ".".join(["11", "0", "0", "1"])
    bad = [swap("--to", v) for v in ("localhost", "", "127.0.0", "127.0.0.1.1", "127.0.0.01", "127.0.0." + "256", " 127.0.0.1", "127.0.0.1 ",
                                     "203.0.113.7", "192.169" + ".0.1", "::1", "127.0..1", "+127.0.0.1", "0.0.0.0") + over]
    bad += [swap("--bind", "203.0.113.7"), good + ["--to2", "203.0.113.7"], good + ["--to2", TO], good + ["--to2"], good + ["--to", TO],
            good + ["--port", "1"], good[:-2], good[2:], [], ["--help"]]
    bad += [swap("--utc-offset-min", v) for v in ("", "-", "x", "841", "-721", "1.5", "+60", "060", "99999999999")]
    for args in bad:
        rc, err = refused(cpp, args)
        lines = err.splitlines()
        assert rc == 2 and len(lines) == 2 and lines[0].startswith("usage: sdv-scene-send --map-file F"), (args, err)
        assert not re.search(r"\d\.\d|99999|841|721|localhost|" + re.escape(str(tmp_path)), err), err
    # a bind address this host does not have: nothing can be opened
    assert refused(cpp, swap("--bind", ".".join(["192", "168", "255", "254"]))) == (
        1, "sdv-scene-send: no destination's socket could be opened from --bind\n")


def test_the_name_of_the_drive_in_a_recording_changes_no_datagram(cpp, tmp_path):
    ev = [pose(i, 0, speed=20.0, t=50 * i) for i in range(5)]
    plain, _ = sent(cpp, tmp_path / "plain", ev)
    named, _ = sent(cpp, tmp_path / "named", [drive_of("ab" * 32), *ev])
    assert [q for _ms, q in named] == [q for _ms, q in plain] and len(plain) >= 5


def test_a_recording_with_a_wrong_line_is_refused_whole(cpp, tmp_path):
    ok = json.dumps(pose(0, 0))
    bad = ["", "[]", "{", '{"t":0}', '{"t":0,"type":"walk"}', '{"t":0,"type":"end","x":1}', '{"t":-1,"type":"end"}', '{"t":0.5,"type":"end"}',
           '{"t":86400001,"type":"end"}', ok[:-1] + ',"z":0}', ok.replace('"x": 0, ', ""), ok.replace('"x": 0', '"x": "zero"'),
           ok.replace('"x": 0', '"x": null'), ok.replace('"map"', "7"), json.dumps(route([1.5])), json.dumps(route([1], (1,))),
           json.dumps(route([1], uuid="")), json.dumps(route([1], uuid="abc")), json.dumps(route([1], uuid="XY")), json.dumps(state(256)),
           json.dumps(state(True)), json.dumps(path([(1,)])), json.dumps(path([(1, 2, 3)])), json.dumps(objects([(1, 2, 3)])),
           json.dumps(objects([(1.5, 0, 0, 0, 0, 0, 0)])), json.dumps(remaining(True, 1)), json.dumps(clock(-1)), json.dumps(clock(0.5)),
           json.dumps(clock(2**42 + 1)), '{"t":0,"type":"clock"}', json.dumps(route([1] * 4097)),
           '{"t":0,"type":"drive"}', '{"t":0,"type":"drive","id":"%s"}' % ("ab" * 31), '{"t":0,"type":"drive","id":"%s"}' % ("XY" * 32)]
    args = args_of(tmp_path, [pose(0, 0)], make_pack(TOWN))
    for line in bad:
        (tmp_path / "rec.jsonl").write_text(ok + "\n" + line + "\n" + ok + "\n", encoding="ascii")
        assert refused(cpp, args) == (1, "sdv-scene-send: the recording: line 2 is not a message of the README's form\n"), line
    (tmp_path / "rec.jsonl").write_text(json.dumps(end(5)) + "\n" + ok + "\n", encoding="ascii")
    assert refused(cpp, args) == (1, "sdv-scene-send: the recording: line 2 is earlier than the line before it\n")
    (tmp_path / "rec.jsonl").write_bytes(b"")
    assert refused(cpp, args) == (1, "sdv-scene-send: the recording holds no message\n")
