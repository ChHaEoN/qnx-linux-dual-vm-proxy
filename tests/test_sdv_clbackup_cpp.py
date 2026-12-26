"""The cluster's backup sender on the Orin, sdv-cluster-backup (sdv/cpp/clbackup): the speed and the gear off the CAN bus,
out as QCB1 datagrams. The receiver and the datagram are tests/test_sdv_cluster_backup.py's.

What is tested, and how:

- Everywhere: the package directory, build_image.py's discovery of the two targets, images.json's cppbuild.binaries pins of
  both arches, LF and ASCII, that no route sends on the CAN socket.
- In WSL, on the amd64 binaries of this tree's sources (~/.cache/sdvcpp/amd64/<target>/<sources_sha256>/, SDVCPP_CACHE
  moves it):
  6. clbackup_vectors, the driver of the sender's core, gives the sender cases of qcb1-vectors.txt and clbackup.encode's
     bytes;
  7. the code's CAN ids, offsets and factor are what generate.py's parse_dbc reads from slice.dbc, and the age bound and
     the tick are profiles.toml's and feed.py's;
  8. by hand: the presence edge at 250 ms, a stamp ahead of now, the older age of two, malformed and unstamped frames;
  9. every refusal of the command line, with no argument's value printed, the addresses taken being feed.py's;
  10. the deployed binary live, in a network namespace of its own (`unshare -rn`) with a vcan interface and loopback:
     frames in and datagrams out, the flags at 0 once the frames stop, the process held by SIGSTOP and continued sending
     the held frames' true ages, the interface going away and coming back, no listener, SIGTERM, SIGINT and --seconds, and the datagrams
     going from --bind to --to and nowhere else, on --port or, with none given, on 7193 (that port is fixed only inside
     the namespace, where no other process is);
  11. --sources, NEEDED and the highest GLIBC_ version, the link maps, the bytes against the pin.

WHEN IT RUNS. A test that needs the binaries skips with the reason; with SDVCPP_REQUIRED=1 every such skip is a failure. A
tree whose sources digest names no cache entry skips, so a stale binary is never tested as the current code. The live tests
skip with their reason, under SDVCPP_REQUIRED=1 too, where the kernel refuses the namespace or has no vcan module loaded:
they never use sudo, a module load or an interface of the host's namespace. Hosted CI builds no C++ and skips all of these.

Every wait below bounds when an event may come and is wide, since many processes may run beside it; nothing is timed.
Every value is a design value or a simulated one; nothing is a result.

What this does NOT show: the Orin (the arm64 binary is pinned, never run here), a real CAN bus or the stack's player, the
boards' network, the cluster taking the datagrams, any timing.
"""
import hashlib
import importlib.util
import ipaddress
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
CPP = REPO / "sdv" / "cpp"
PKG = CPP / "clbackup"
CLUSTER = REPO / "sdv" / "cluster"
VECTORS = HERE / "fixtures" / "cluster" / "qcb1-vectors.txt"
IMAGES_FILE = REPO / "sdv" / "stack" / "images.json"
REQUIRED = os.environ.get("SDVCPP_REQUIRED") == "1"
CACHE_ROOT = Path(os.environ.get("SDVCPP_CACHE", "~/.cache/sdvcpp")).expanduser()
SENDER, DRIVER = "sdv-cluster-backup", "clbackup_vectors"
TARGETS = [SENDER, DRIVER]
NAMES = ["can_source.cpp", "can_source.hpp", "clbackup_core.cpp", "clbackup_core.hpp", "clbackup_vectors.cpp",
         "sdv_cluster_backup.cpp", "targets.cmake", "targets.json"]
BIN_ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C"}
MS = 1_000_000
WALL, MONO = 1_800_000_000_000_000_000, 5_000_000_000_000
EFF, RTR = 0x80000000, 0x40000000


def skip_or_fail(why):
    """Every skip for a missing binary goes through here: under SDVCPP_REQUIRED=1 it is a failure."""
    if REQUIRED:
        pytest.fail("SDVCPP_REQUIRED=1, so this does not skip: " + why)
    pytest.skip(why)


def sources_sha256():
    """sha256sum's lines over CMakeLists.txt, the protos and every file under lib/ and clbackup/, in path order."""
    files = [CPP / "CMakeLists.txt"] + sorted((CPP / "proto").glob("*.proto"))
    files += [p for d in ("lib", "clbackup") for p in (CPP / d).rglob("*") if p.is_file()]
    rels = sorted((p.relative_to(REPO).as_posix(), p) for p in files)
    lines = "".join("%s  %s\n" % (hashlib.sha256(p.read_bytes()).hexdigest(), r) for r, p in rels)
    return hashlib.sha256(lines.encode("utf-8")).hexdigest()


def by_path(path, name):
    """A module by its file, under a name of this module's own, with no bytecode written."""
    spec = importlib.util.spec_from_file_location(name, str(path))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    saved = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    sys.modules[name] = mod                               # a dataclass looks its module up
    sys.path.insert(0, str(path.parent))
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.path.remove(str(path.parent))
        sys.dont_write_bytecode = saved
    return mod


@pytest.fixture(scope="module")
def bi():
    return by_path(CPP / "build_image.py", "_sdv_cpp_build_image_clbackup")


@pytest.fixture(scope="module")
def cb():
    return by_path(CLUSTER / "clbackup.py", "_sdv_clbackup_for_cpp")


@pytest.fixture(scope="module")
def cpp():
    """{name: path} of the two targets, their -test variants and the link maps, amd64, of this tree's sources."""
    if not sys.platform.startswith("linux"):
        skip_or_fail("the C++ binaries run in WSL Ubuntu-24.04 only")
    out = {}
    for t in TARGETS:
        d = CACHE_ROOT / "amd64" / t / sources_sha256()
        for name in (t, t + "-test", t + ".map", t + "-test.map"):
            out[name] = d / name
            if not out[name].is_file():
                skip_or_fail("no %s in %s: build it with `python3 sdv/cpp/build_image.py build --arch amd64 --extract`" % (name, d))
    return out


def ask(cpp, *cases):
    """The driver's reply to each case, in order."""
    text = "".join(json.dumps(c) + "\n" for c in cases)
    p = subprocess.run([str(cpp[DRIVER])], input=text, capture_output=True, text=True, timeout=60, env=BIN_ENV)
    assert p.returncode == 0 and p.stderr == "", (p.returncode, p.stderr)
    got = [json.loads(ln) for ln in p.stdout.splitlines()]
    assert len(got) == len(cases)
    return got


# ============================================================ everywhere

def test_the_package_directory_declares_its_two_targets_and_touches_no_shared_file_of_sdv_cpp():
    assert sorted(p.name for p in PKG.iterdir()) == NAMES
    assert json.loads((PKG / "targets.json").read_text(encoding="utf-8")) == {"targets": TARGETS}
    lines = [ln for ln in (PKG / "targets.cmake").read_text(encoding="utf-8").splitlines() if ln.strip() and not ln.startswith("#")]
    assert lines == ["sdvcpp_target(sdv-cluster-backup SOURCES sdv_cluster_backup.cpp clbackup_core.cpp can_source.cpp)",
                     "sdvcpp_target(clbackup_vectors SOURCES clbackup_vectors.cpp clbackup_core.cpp)"], lines
    assert "clbackup" not in (CPP / "CMakeLists.txt").read_text(encoding="utf-8")


def test_build_image_knows_the_targets_and_digests_them_as_these_tests_do(bi):
    for t in TARGETS:
        assert bi.discover_targets().get(t) == "clbackup"
        assert {"sdv/cpp/clbackup/%s" % n for n in NAMES} <= set(bi.project_sources(t))
        assert bi.sources_sha256(t) == sources_sha256()


def test_the_cppbuild_binaries_pin_this_trees_sources_for_both_arches():
    pins = json.loads(IMAGES_FILE.read_text(encoding="utf-8"))["cppbuild"]["binaries"]
    for arch in ("amd64", "arm64"):
        for t in TARGETS:
            assert sorted(pins[arch][t]) == ["sha256", "sources_sha256"], (arch, t)
            assert pins[arch][t]["sources_sha256"] == sources_sha256(), (arch, t, "the pin is not this tree's")
            assert re.fullmatch(r"[0-9a-f]{64}", pins[arch][t]["sha256"]), (arch, t)
    for t in TARGETS:
        assert pins["amd64"][t]["sha256"] != pins["arm64"][t]["sha256"]


def test_the_sources_are_lf_only_ascii_and_hold_no_address():
    for p in list(PKG.iterdir()) + [Path(__file__)]:
        raw = p.read_bytes()
        assert b"\r" not in raw and all(b < 0x80 for b in raw), p
    for p in PKG.iterdir():
        assert not re.search(rb"(?<![0-9.])(?:10|172|192)\.[0-9.]+[0-9]", p.read_bytes()), p


def test_the_can_socket_is_only_read_and_no_shell_or_name_lookup_is_in_the_sources():
    text = {n: (PKG / n).read_text(encoding="ascii") for n in NAMES}
    assert not re.search(r"\b(send|sendto|sendmsg|sendmmsg|write|writev)\s*\(", text["can_source.cpp"] + text["can_source.hpp"])
    assert "SOCK_RAW" not in text["sdv_cluster_backup.cpp"] and "AF_CAN" not in text["sdv_cluster_backup.cpp"]
    for n, src in text.items():
        for word in ("system(", "popen", "/bin/sh", "execv", "fork(", "getaddrinfo", "gethostby", "getenv", "#include \"cl_"):
            assert word not in src, (n, word)


# ============================================================ 11: the binaries

def test_each_binary_prints_this_trees_sources_digest(cpp):
    for t in TARGETS:
        for v in (t, t + "-test"):
            p = subprocess.run([str(cpp[v]), "--sources"], capture_output=True, text=True, timeout=30, env=BIN_ENV)
            assert (p.returncode, p.stdout, p.stderr) == (0, sources_sha256() + "\n", ""), v


def test_each_binary_needs_glibc_only_at_most_2_39_and_its_maps_differ_in_the_clock_alone(cpp, bi):
    if shutil.which("readelf") is None:
        skip_or_fail("no readelf on PATH")
    for t in TARGETS:
        for v in (t, t + "-test"):
            text = subprocess.run(["readelf", "-d", "-V", "--wide", str(cpp[v])], capture_output=True, text=True, timeout=60).stdout
            got = bi.check_elf(text, "amd64")
            assert "libc.so.6" in got["needed"], v
            assert tuple(int(x) for x in got["glibc_max"].split(".")[:2]) <= (2, 39), v
        dm = cpp[t + ".map"].read_text(encoding="utf-8", errors="replace")
        bi.check_link_maps(dm, cpp[t + "-test.map"].read_text(encoding="utf-8", errors="replace"))
        assert [ln for ln in dm.splitlines() if re.match(r"^\S*lib(grpc|protobuf|ssl|crypto)\S*\.a\(", ln)] == []


def test_the_cached_amd64_binaries_are_the_pinned_ones(cpp):
    pins = json.loads(IMAGES_FILE.read_text(encoding="utf-8"))["cppbuild"]["binaries"]["amd64"]
    for t in TARGETS:
        assert hashlib.sha256(cpp[t].read_bytes()).hexdigest() == pins[t]["sha256"], t


# ============================================================ 6: the vectors

def sender_cases():
    """The vector file's sender cases: [(name, events for the driver, the replies the file holds, the counts)]."""
    out = []
    for ln in VECTORS.read_text(encoding="ascii").split("\n"):
        f = ln.split("\t")
        if f[0] == "sender":
            out.append((f[1], [], [], []))
        elif f[0] == "empty":
            out[-1][1].append(["empty", int(f[1]), int(f[2])])
        elif f[0] == "frame":
            data = f[2].replace("-", "")
            out[-1][1].append(["frame", int(f[1], 16), data, None if f[3] == "-" else int(f[3]), int(f[4]), int(f[5])])
            out[-1][2].append(f[6])
        elif f[0] == "send":
            out[-1][1].append(["send", int(f[1])])
            out[-1][2].append(f[2])
        elif f[0] == "counts":
            out[-1][3].extend(int(x) for x in f[1:])
    return out


def test_the_core_gives_the_sender_cases_of_the_vector_file(cpp):
    cases = sender_cases()
    assert len(cases) >= 8
    got = ask(cpp, *({"op": "sender", "events": ev} for _n, ev, _w, _c in cases))
    for (name, _ev, want, counts), g in zip(cases, got):
        assert g == {"out": want, "counts": counts}, name


def test_the_encoder_gives_clbackups_bytes(cpp, cb):
    i32 = (-(1 << 31), -327680, -1, 0, 1, 327670, 0x01020304, (1 << 31) - 1)
    cases = [(s, m, a, v, g) for s, m in ((1, 0), (0x0102030405060708, 0x1112131415161718), ((1 << 63) - 1, (1 << 63) - 1))
             for a in (0, 1, 250, 0x0102, 0xFFFF) for v in (None,) + i32 for g in (None, -128, -1, 0, 3, 127)]
    got = ask(cpp, *({"op": "encode", "seq": s, "mono_ns": m, "age_ms": a, "v_mms": v, "gear": g} for s, m, a, v, g in cases))
    for c, r in zip(cases, got):
        s, m, a, v, g = c
        assert r["hex"] == cb.encode(s, m, age_ms=a if (v, g) != (None, None) else 0, v_mms=v, gear=g).hex(), c
    over = ask(cpp, {"op": "encode", "seq": 1, "mono_ns": 2, "age_ms": 0x10001, "v_mms": 5, "gear": None})[0]["hex"]
    assert over == cb.encode(1, 2, age_ms=0xFFFF, v_mms=5).hex(), "an age beyond the field is saturated"


# ============================================================ 7: the constants against their sources

def test_the_codes_constants_are_slice_dbcs_and_the_age_bound_is_profiles_tomls(cpp, cb):
    c = ask(cpp, {"op": "constants"})[0]
    gen = by_path(REPO / "sdv" / "vss" / "generate.py", "_sdv_vss_generate_clbackup")
    dbc = gen.parse_dbc((REPO / "sdv" / "vss" / "slice.dbc").read_text(encoding="utf-8"))
    found = {n: dbc["messages"][dbc["signal_message"][n]] for n in ("LongVel", "CurrentGear")}
    vel, gear = found["LongVel"]["signals"]["LongVel"], found["CurrentGear"]["signals"]["CurrentGear"]
    assert (c["speed_id"], c["gear_id"]) == (found["LongVel"]["id"], found["CurrentGear"]["id"])
    assert found["LongVel"]["dlc"] == found["CurrentGear"]["dlc"] == c["can_length"]
    assert (vel["start"], vel["length"], vel["little_endian"], vel["signed"], vel["offset"], vel["unit"]) \
        == (8 * c["speed_offset"], 16, True, True, 0.0, "m/s")
    assert (gear["start"], gear["length"], gear["signed"], gear["factor"], gear["offset"]) == (8 * c["gear_offset"], 8, True, 1.0, 0.0)
    assert round(vel["factor"] * 1000, 9) == c["mms_per_raw"], "mm/s per raw step, exact"
    ages = re.findall(r"^age_max_ms = (\d+)$", (REPO / "sdv" / "vss" / "profiles.toml").read_text(encoding="utf-8"), re.M)
    assert ages == [str(c["age_max_ms"])] == [str(cb.AGE_MAX_MS)]
    feed = by_path(CLUSTER / "feed.py", "_sdv_cluster_feed_for_clbackup")
    assert (c["tick_ms"], c["port"], c["bytes"]) == (feed.TICK_MS, cb.PORT, cb.BACKUP_BYTES)
    assert (cb.SPEED_ID, cb.GEAR_ID, cb.MMS_PER_RAW) == (c["speed_id"], c["gear_id"], c["mms_per_raw"])


# ============================================================ 8: the ages and the frames, by hand

def speed(raw, at_ms, read_ms=None, **kw):
    """A speed frame stamped at_ms after WALL and read at read_ms (at_ms when none), both clocks at the same pace."""
    r = at_ms if read_ms is None else read_ms
    data = kw.get("data", raw.to_bytes(2, "little", signed=True) + b"\x01\x02\x03\x04\x05\x06")
    return ["frame", kw.get("id", 0x100), data.hex(), kw.get("stamp", WALL + at_ms * MS), WALL + r * MS, MONO + r * MS]


def gear(n, at_ms, read_ms=None, **kw):
    return speed(0, at_ms, read_ms, **{"id": 0x101, "data": n.to_bytes(1, "little", signed=True) + bytes(7), **kw})


def send(ms, ns=0):
    return ["send", MONO + ms * MS + ns]


def play(cpp, cb, *events):
    """The events through the core: (each datagram decoded, the frames' words, the counts speed, gear, malformed, unstamped)."""
    r = ask(cpp, {"op": "sender", "events": [["empty", WALL, MONO], *events]})[0]
    grams = [cb.decode(bytes.fromhex(x)) for e, x in zip(events, r["out"]) if e[0] == "send"]
    return grams, [x for e, x in zip(events, r["out"]) if e[0] == "frame"], r["counts"]


def test_a_value_is_present_to_250_ms_of_age_and_not_after(cpp, cb):
    for make, flag in ((speed, 1), (gear, 2)):
        got, _w, _c = play(cpp, cb, make(5, 0), send(0), send(249), send(250), send(250, 1), send(251), send(1000))
        assert [(g.flags, g.age_ms) for g in got] == [(flag, 0), (flag, 249), (flag, 250), (0, 0), (0, 0), (0, 0)]
    got, _w, _c = play(cpp, cb, speed(5, 0), send(10, 1))
    assert got[0].age_ms == 11, "an age is rounded up: never younger than it is"


def test_the_stamp_is_the_kernels_not_the_reads(cpp, cb):
    got, _w, _c = play(cpp, cb, speed(700, 0, 200), send(200), send(250), send(251), speed(800, 0, 400), send(400))
    assert [(g.flags, g.age_ms, g.v_mms) for g in got] == [(1, 200, 7000), (1, 250, 7000), (0, 0, 0), (0, 0, 0)]


def test_a_stamp_ahead_of_now_is_as_old_as_the_socket_was_not_empty(cpp, cb):
    got, _w, _c = play(cpp, cb, speed(1, 90, 50), send(50), send(60), send(250), send(251))
    assert [(g.flags, g.age_ms) for g in got] == [(1, 50), (1, 60), (1, 250), (0, 0)]


def test_the_age_is_the_older_of_the_two_present_and_an_old_slot_leaves_it(cpp, cb):
    got, _w, _c = play(cpp, cb, gear(2, 0), speed(100, 200), send(240), send(260), speed(100, 300), gear(-1, 390), send(400))
    assert [(g.flags, g.age_ms, g.v_mms, g.gear) for g in got] == [(3, 240, 1000, 2), (1, 60, 1000, 0), (3, 100, 1000, -1)]


def test_what_a_source_missed_and_sends_at_once_is_not_shown(cpp, cb):
    """A frame is new when it comes, but not what it says: more frames at once than the age bound holds, and no value goes out until the
    source sends at its own pace again."""
    pace = [speed(7, 1000 + 20 * k) for k in range(1, 40)]
    for frames, held in ((12, False), (13, True), (222, True), (2000, True)):
        burst = [speed(100, 1000) for _ in range(frames)]
        got, _w, _c = play(cpp, cb, speed(7, 980), gear(3, 980), *burst, send(1000), send(1010), *pace[:39], send(1790))
        assert [g.flags for g in got[:2]] == ([0, 0] if held else [3, 3]), frames
        assert (got[2].flags, got[2].v_mms) == (1, 70), "it is over within a second"
    # the reader was held, the source was not
    got, _w, _c = play(cpp, cb, *(speed(7, 20 * k, 1000) for k in range(1, 50)), send(1000))
    assert (got[0].flags, got[0].age_ms) == (1, 20)


def test_each_tick_sends_one_datagram_seq_from_1_and_an_empty_one_is_flags_0(cpp, cb):
    got, _w, counts = play(cpp, cb, send(0), send(100), speed(-32768, 150), gear(-128, 150), send(200), send(900))
    assert [(g.seq, g.mono_ns, g.flags, g.age_ms, g.v_mms, g.gear) for g in got] \
        == [(1, MONO, 0, 0, 0, 0), (2, MONO + 100 * MS, 0, 0, 0, 0), (3, MONO + 200 * MS, 3, 50, -327680, -128), (4, MONO + 900 * MS, 0, 0, 0, 0)]
    assert counts == [1, 1, 0, 0]


BAD_FRAMES = [speed(9, 100, data=bytes(n)) for n in (0, 2, 7)] + [gear(9, 100, data=bytes([9] + [0] * (n - 1))) for n in (1, 7)] \
    + [gear(9, 100, data=bytes([9] + [int(k == i) for k in range(1, 8)])) for i in range(1, 8)] \
    + [speed(9, 100, id=i) for i in (0x0FF, 0x102, 0x100 | EFF, 0x100 | RTR, 0x101 | EFF, 0x20000000)]


def test_a_malformed_frame_is_counted_and_refreshes_nothing(cpp, cb):
    for bad in BAD_FRAMES:
        got, words, counts = play(cpp, cb, speed(100, 0), gear(3, 0), bad, send(100), send(251))
        assert words == ["speed", "gear", "malformed"] and counts == [1, 1, 1, 0], bad
        assert [(g.flags, g.age_ms, g.v_mms, g.gear) for g in got] == [(3, 100, 1000, 3), (0, 0, 0, 0)], bad


def test_a_frame_without_a_stamp_is_counted_and_not_used(cpp, cb):
    got, words, counts = play(cpp, cb, speed(100, 0), speed(200, 100, stamp=None), gear(3, 100, stamp=None), send(100))
    assert words == ["speed", "unstamped", "unstamped"] and counts == [1, 0, 0, 2]
    assert (got[0].flags, got[0].age_ms, got[0].v_mms) == (1, 100, 1000)


# ============================================================ 9: the command line

NO_IF = "sdvnoif0"                                       # no interface has this name: an accepted command line ends with 1
GOOD = ["--can", NO_IF, "--bind", "127.0.0.1", "--to", "127.0.0.1"]


def cli(cpp, args):
    p = subprocess.run([str(cpp[SENDER])] + args, capture_output=True, text=True, timeout=30, env=BIN_ENV)
    return p.returncode, p.stdout, p.stderr


def with_value(option, value):
    if option in GOOD:
        k = GOOD.index(option) + 1
        return GOOD[:k] + [value] + GOOD[k + 1:]
    return GOOD + [option, value]


REFUSED = (
    [[], ["--help"], ["play"], ["--sources", "x"], GOOD + ["stray"], GOOD + ["--verbose", "1"], GOOD + ["--port"], GOOD + ["--por", "7193"],
     GOOD[2:], GOOD[:2] + GOOD[4:], GOOD[:4], ["--can=" + NO_IF] + GOOD[2:]]
    + [GOOD + GOOD[k:k + 2] for k in (0, 2, 4)] + [GOOD + ["--port", "7193"] * 2, GOOD + ["--seconds", "9"] * 2]
    + [with_value("--can", v) for v in ("", "a" * 16, "a/b", "a b", "a\tb", "--bind", "caf\u00e9", ".", "..")]
    + [with_value("--port", v) for v in ("", "0", "65536", "-1", "+7193", "7193 ", "0x1c19", "99999999999999999999", "70a")]
    + [with_value("--seconds", v) for v in ("", "0", "-1", "1.5", "1e3", "nan", "99999999999999999999", "9 ")]
)


def test_a_wrong_command_line_exits_two_and_prints_none_of_it(cpp):
    for args in REFUSED:
        rc, out, err = cli(cpp, args)
        assert rc == 2 and out == "" and err.startswith("sdv-cluster-backup: ") and err.count("\n") == 1, (args, rc, out, err)
        for a in args:
            if len(a) > 3 and a not in ("--can", "--bind", "--to", "--port", "--seconds", "--help", "--sources"):
                assert a not in err, (args, err)


# Each network's first and last address, then the two just outside it. Those and the multicast one are made when the test
# runs: written out, they would be public addresses in this file (tests/test_no_real_identifiers.py).
NETS = [ipaddress.IPv4Network(n) for n in ("127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")]
ADDRESSES = [str(a) for n in NETS for a in (n[0], n[-1], n[0] - 1, n[-1] + 1)] \
    + [str(ipaddress.IPv4Address(0xE0000001))] \
    + ["127.0.0.1", "0.0.0.0", "255.255.255.255", "169.254.0.1", "203.0.113.5", "localhost", "::1", "", "127.1", "127.0.0.01",
             "127.0.0.1 ", " 127.0.0.1", "127.0.0.256", "0x7f.0.0.1", "2130706433", "127.0.0.1:7193", "127.0.0.1.", "127.0.0"]


def test_the_addresses_taken_are_feed_pys_and_a_refused_one_is_not_printed(cpp):
    feed = by_path(CLUSTER / "feed.py", "_sdv_cluster_feed_for_clbackup")
    assert len(set(ADDRESSES)) == len(ADDRESSES)
    taken = 0
    for option in ("--bind", "--to"):
        for value in ADDRESSES:
            rc, out, err = cli(cpp, with_value(option, value))
            assert rc == (2 if feed.host_problem(value) else 1), (option, value, err)
            assert out == "" and (option in err) == (rc == 2), (option, value, err)
            assert not value.strip() or value.strip() not in err, (option, value, err)
            taken += rc == 1
    assert taken == 2 * (2 * len(NETS) + 1), "the two ends of each network, and 127.0.0.1"


def test_a_missing_interface_exits_one_and_the_port_and_seconds_edges_are_taken(cpp):
    for more in ([], ["--port", "1"], ["--port", "65535"], ["--seconds", "1"], ["--port", "7193", "--seconds", "86400"]):
        rc, out, err = cli(cpp, more + GOOD)
        assert rc == 1 and out == "" and "interface" in err and NO_IF not in err and "127.0.0.1" not in err, (more, rc, err)


# ============================================================ 10: live, in a network namespace of its own

# Run as `unshare -rn python -I harness.py BINARY SCENARIO`: makes the interface and loopback, runs the scenario and prints
# one JSON line, {"ok": true} or what went wrong. Its one child dies with it.
HARNESS = r'''
import ctypes, json, os, re, select, signal, socket, struct, subprocess, sys, time, traceback

BIN, SCENARIO = sys.argv[1], sys.argv[2]
IF = "clbk0"
MS = 1_000_000
LIMIT = 60.0                                             # s: how long any one event may take
kids = []


def ip(*args):
    subprocess.run(["ip"] + list(args), check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=LIMIT)


def with_parent():
    ctypes.CDLL(None).prctl(1, signal.SIGKILL)           # PR_SET_PDEATHSIG


class Gram:
    def __init__(self, b):
        assert len(b) == 32, len(b)
        magic, version, self.flags, self.age, self.seq, self.mono, self.v, self.gear, rest = struct.unpack("<4sBBHQQib3s", b)
        assert (magic, version, rest) == (b"QCB1", 1, bytes(3)), b.hex()


def listen(host="127.0.0.1", port=0):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind((host, port))
    s.settimeout(LIMIT)
    return s


def bus():
    s = socket.socket(socket.AF_CAN, socket.SOCK_RAW, socket.CAN_RAW)
    s.bind((IF,))
    return s


def frame(can_id, data):
    return struct.pack("=IB3x8s", can_id, len(data), data)


def speed(raw):
    return frame(0x100, struct.pack("<hhhh", raw, 1, 2, 3))


def gear(n):
    return frame(0x101, struct.pack("<b7x", n))


def start(port, *more, bind="127.0.0.1", to="127.0.0.1"):
    """The sender on the interface; port None gives no --port."""
    p = subprocess.Popen([BIN, "--can", IF, "--bind", bind, "--to", to] + ([] if port is None else ["--port", str(port)]) + list(more),
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, preexec_fn=with_parent)
    kids.append(p)
    return p


def end(p, sig=None):
    """The process ended by sig: (exit status, stdout, stderr)."""
    if sig is not None:
        p.send_signal(sig)
    out, err = p.communicate(timeout=LIMIT)
    return p.returncode, out, err


def counts(out):
    """The one line of counts, as a dict."""
    assert out.count("\n") == 1 and out.startswith("sdv-cluster-backup: "), repr(out)
    return {k: int(n) for k, n in re.findall(r"(\w+) (\d+)", out)}


def grams(rx):
    while True:
        yield Gram(rx.recv(2048))


def paced(rx):
    """Five datagrams in a row inside 600 ms by the sender's own stamps: four ticks are 400 ms, and at half the pace they take more
    than 600 ms however late any of them is."""
    seen = []
    for _ in range(50):
        seen.append(Gram(rx.recv(2048)).mono)
        if len(seen) >= 5 and seen[-1] - seen[-5] < 600 * MS:
            return
    raise AssertionError("no five datagrams four ticks apart")


def until(rx, want, send=None):
    """Datagrams until one that `want` takes, a frame of `send` before each wait; all of them."""
    got, t0 = [], time.monotonic()
    while time.monotonic() - t0 < LIMIT:
        if send is not None:
            send()
            rx.settimeout(0.02)
        else:
            rx.settimeout(LIMIT)
        try:
            got.append(Gram(rx.recv(2048)))
        except (socket.timeout, TimeoutError):
            continue
        if want(got[-1]):
            return got
    raise AssertionError("no such datagram in %d" % len(got))


def flow():
    """Frames in, datagrams out; other frames shown nowhere; the frames stop and the flags go to 0; SIGTERM."""
    rx, tx, watch = listen(), bus(), bus()
    watch.setblocking(False)
    p = start(rx.getsockname()[1])
    until(rx, lambda g: True)                            # up: its CAN socket is bound before its first datagram
    sent = {"speed": 0, "gear": 0, "malformed": 0, "all": 0}

    def put(kind, b):
        tx.send(b)
        sent["all"] += 1
        if kind:
            sent[kind] += 1

    def send():
        put("speed", speed(-1389))
        put("gear", gear(-1))
        put("malformed", frame(0x100, b"\x01\x00\x00\x00\x00\x00\x00"))
        put("malformed", frame(0x101, b"\x05\x00\x00\x00\x00\x00\x00\x01"))
        put(None, frame(0x102, bytes(8)))
        put(None, frame(0x100 | socket.CAN_EFF_FLAG, bytes(8)))
        put(None, frame(0x100 | socket.CAN_RTR_FLAG, bytes(8)))
    got = []
    for _ in range(5):
        got += until(rx, lambda g: g.flags == 3, send)
    got += until(rx, lambda g: g.flags == 0)
    last = Gram(rx.recv(2048))
    assert last.flags == 0 and last.age == 0 and last.v == 0 and last.gear == 0
    for a, b in zip(got, got[1:]):
        assert b.seq == a.seq + 1 and b.mono > a.mono, (a.seq, b.seq)
    for g in got:
        assert g.age <= 250 and g.v in (0, -13890) and g.gear in (0, -1) and (g.flags & 1 or g.v == 0) and (g.flags or g.age == 0)
        assert not g.flags & 1 or g.v == -13890
        assert not g.flags & 2 or g.gear == -1
    rc, out, err = end(p, signal.SIGTERM)
    n = counts(out)
    assert (rc, err) == (0, ""), (rc, err)
    assert {k: n[k] for k in ("speed", "gear", "malformed", "unstamped")} \
        == {"speed": sent["speed"], "gear": sent["gear"], "malformed": sent["malformed"], "unstamped": 0}, (n, sent)
    assert n["sent"] >= last.seq and n["failed"] == 0, n
    seen = 0
    while True:
        try:
            watch.recv(16)
            seen += 1
        except BlockingIOError:
            break
    assert seen <= sent["all"], "a frame on the bus that this test did not send"


def held():
    """Frames queued while the process is stopped show their true age, or nothing: never the time they were read at."""
    rx, tx = listen(), bus()
    p = start(rx.getsockname()[1])
    until(rx, lambda g: True)

    def hold(raw, seconds, also=()):
        p.send_signal(signal.SIGSTOP)
        t0 = time.monotonic()
        while open("/proc/%d/stat" % p.pid).read().rpartition(")")[2].split()[0] != "T":
            assert time.monotonic() - t0 < LIMIT, "not stopped"
            time.sleep(0.001)
        tx.send(speed(raw))
        sent = time.monotonic_ns()
        for r in also:
            tx.send(speed(r))
        time.sleep(seconds)
        rx.setblocking(False)                            # what came before the stop
        while True:
            try:
                rx.recv(2048)
            except BlockingIOError:
                break
        go = time.monotonic_ns()
        p.send_signal(signal.SIGCONT)
        return sent, until(rx, lambda g: g.mono >= go + 300 * MS), go
    shown = 0
    for k in range(40):
        sent, got, _go = hold(1000 + k, 0.12)
        for g in got:
            if g.v == 10 * (1000 + k):
                shown += 1
                assert g.age >= (g.mono - sent) // MS >= 119, (g.age, (g.mono - sent) // MS)
        if shown >= 3:
            break
    assert shown, "no held frame was ever shown"
    gaps = []
    for k in range(3):
        _sent, got, go = hold(2000 + k, 0.6)
        gaps += [b.mono - a.mono for a, b in zip(got[:1], got[1:2])]
        assert got and all(g.flags == 0 for g in got), [(g.flags, g.v, g.age) for g in got]
        assert len([g for g in got if g.mono < go + 90 * MS]) <= 2, "the ticks of the hold were sent after it"
    assert gaps and min(gaps) < 300 * MS, "no tick soon after the hold's late one"
    for k in range(3):                                   # two queued: the process sees both before it sends
        _sent, got, go = hold(3000 + 10 * k, 0.15, (3001 + 10 * k,))
        for g in got:
            assert g.mono < go or g.v != 10 * (3000 + 10 * k), "the older of two queued frames was sent first"
    assert end(p, signal.SIGTERM)[0] == 0


def gone():
    """The interface goes down and comes up, is removed and made again: empty datagrams meanwhile, then its frames once more."""
    back = [["link", "set", IF, "up"]]
    for how, back in ((["link", "set", IF, "down"], back), (["link", "del", IF], [["link", "add", IF, "type", "vcan"]] + back)):
        rx, can = listen(), bus()
        p = start(rx.getsockname()[1])
        until(rx, lambda g: g.flags == 3, lambda: (can.send(speed(500)), can.send(gear(2))))
        ip(*how)
        until(rx, lambda g: g.flags == 0)
        paced(rx)
        for step in back:
            ip(*step)
        can = bus()
        last = until(rx, lambda g: g.flags == 3, lambda: (can.send(speed(700)), can.send(gear(3))))[-1]
        assert (last.v, last.gear) == (7000, 3), (how, last.v, last.gear)
        rc, out, err = end(p, signal.SIGTERM)
        lines = err.splitlines()
        assert rc == 0 and counts(out)["sent"] > 0 and IF not in err, (how, rc, out, err)
        assert len(lines) == 2 and "interface" in lines[0] and "read again" in lines[1], (how, err)
    rc, _out, err = end(subprocess.Popen([BIN, "--can", "lo", "--bind", "127.0.0.1", "--to", "127.0.0.1", "--seconds", "30"],
                                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, preexec_fn=with_parent))
    assert rc == 1 and "interface" in err, ("no CAN interface", rc, err)


def ends():
    """SIGINT and --seconds: exit 0 and the counts; each start's seq begins at 1; an address that is not here: exit 1."""
    rx = listen()
    p = start(rx.getsockname()[1])
    assert until(rx, lambda g: True)[0].seq == 1
    paced(rx)
    rc, out, err = end(p, signal.SIGINT)
    assert (rc, err) == (0, "") and counts(out)["sent"] >= 1, (rc, out, err)
    rx = listen()
    p = start(rx.getsockname()[1], "--seconds", "1")
    assert until(rx, lambda g: True)[0].seq == 1
    rc, out, err = end(p)
    n = counts(out)
    assert (rc, err) == (0, "") and 1 <= n["sent"] <= 11 and n["speed"] == n["gear"] == 0, (rc, out, err)
    p = subprocess.Popen([BIN, "--can", IF, "--bind", "10.0.0.1", "--to", "127.0.0.1", "--seconds", "30"], stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, text=True, preexec_fn=with_parent)
    kids.append(p)
    rc, out, err = end(p)
    assert rc == 1 and out == "" and "10.0.0.1" not in err and "127.0.0.1" not in err, (rc, out, err)


def alone():
    """Nobody listens: the refused sends are counted and it goes on, and a listener that comes later is sent to."""
    rx = listen()
    port = rx.getsockname()[1]
    rx.close()
    p = start(port)
    time.sleep(1.0)
    assert p.poll() is None
    rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    rx.bind(("127.0.0.1", port))
    first = until(rx, lambda g: True)[0]
    rc, out, err = end(p, signal.SIGTERM)
    n = counts(out)
    assert (rc, err) == (0, "") and first.seq > 1 and n["failed"] >= 1 and n["sent"] >= 1, (rc, n, err)


def route():
    """From --bind, to --to and to no other address: on --port, and on 7193 when none is given."""
    here, there = "127.0.0.3", "127.0.0.2"
    for given in (True, False):
        rx = listen(there, 0 if given else 7193)
        port = rx.getsockname()[1]
        others = [listen(a, port) for a in (here, "127.0.0.1")]
        p = start(port if given else None, bind=here, to=there)
        for k in range(1, 4):
            ready = select.select([rx] + others, [], [], LIMIT)[0]
            assert ready == [rx], ("port given", given, "datagram", k, "came to", [s.getsockname()[0] for s in ready])
            b, (source, _port) = rx.recvfrom(2048)
            assert (Gram(b).seq, source) == (k, here), (k, source)
        rc, out, err = end(p, signal.SIGTERM)
        n = counts(out)
        assert (rc, err) == (0, "") and n["sent"] >= 3 and n["failed"] == 0, (rc, out, err)
        assert select.select(others, [], [], 0)[0] == [], "a datagram to another address"
        for s in [rx] + others:
            s.close()


try:
    ip("link", "set", "lo", "up")
    ip("link", "add", IF, "type", "vcan")
    ip("link", "set", IF, "up")
except (OSError, subprocess.SubprocessError) as e:
    print(json.dumps({"refused": "%s %s" % (e, (getattr(e, "stderr", None) or b"").decode("ascii", "replace").strip())}))
    sys.exit(0)
try:
    {"flow": flow, "held": held, "gone": gone, "ends": ends, "alone": alone, "route": route}[SCENARIO]()
    print(json.dumps({"ok": True}))
except BaseException:
    print(json.dumps({"ok": False, "why": traceback.format_exc()}))
finally:
    for k in kids:
        if k.poll() is None:
            k.kill()
        k.wait()
'''


@pytest.mark.parametrize("scenario", ["flow", "held", "gone", "ends", "alone", "route"])
def test_the_sender_live_in_a_namespace_of_its_own(cpp, tmp_path, scenario):
    for tool in ("unshare", "ip"):
        if shutil.which(tool) is None:
            pytest.skip("no %s on PATH" % tool)
    if subprocess.run(["unshare", "-rn", "true"], capture_output=True, timeout=60).returncode != 0:
        pytest.skip("this kernel refuses an unprivileged user and network namespace")
    if not any(ln.startswith("vcan ") for ln in Path("/proc/modules").read_text(encoding="ascii").splitlines()):
        pytest.skip("the vcan module is not loaded")
    script = tmp_path / "harness.py"
    script.write_text(HARNESS, encoding="ascii")
    p = subprocess.run(["unshare", "-rn", sys.executable, "-I", "-B", str(script), str(cpp[SENDER]), scenario], capture_output=True, text=True,
                       timeout=600, env=BIN_ENV)
    assert p.returncode == 0 and p.stderr == "", (p.returncode, p.stderr)
    got = json.loads(p.stdout)
    if "refused" in got:
        pytest.skip("no vcan interface can be made in a namespace here: " + got["refused"])
    assert got == {"ok": True}, got.get("why")
