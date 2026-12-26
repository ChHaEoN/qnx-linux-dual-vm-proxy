"""The Display's egress on the Orin, sdv-display-egress (sdv/cpp/display).

Three parts, all with the amd64 binaries of this tree's sources (~/.cache/sdvcpp, SDVCPP_CACHE moves it):

- the rules: telemetry.cpp against telemetry.py, the reference, on sdv/display's samples and on seeded records; the record
  of one read against hand-worked numbers;
- the program on loopback, against a stub databroker this file starts (Python with grpcio and kuksa-client 0.6.0): the
  routes and headers against server.py's own, the values, silence, a dead databroker, and that it only reads;
- the switch: the program in a network namespace of its own with two veth pairs, one the switch and one an uplink. Who is
  answered, and what it refuses to start on.

Without the binaries, the gRPC Python or namespaces a test skips with the reason; SDVCPP_REQUIRED=1 makes that a failure.
What this does NOT show: the Orin, the arm64 binary, the real switch, or any timing.
"""
import hashlib
import http.client
import importlib.util
import ipaddress
import json
import math
import os
import random
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from slow_port import SlowPort

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
CPP = REPO / "sdv" / "cpp"
PKG = CPP / "display"
DISPLAY = REPO / "sdv" / "display"
SAMPLES = DISPLAY / "samples"
REQUIRED = os.environ.get("SDVCPP_REQUIRED") == "1"
CACHE_ROOT = Path(os.environ.get("SDVCPP_CACHE", "~/.cache/sdvcpp")).expanduser()
TARGETS = ("sdv-display-egress", "display_vectors")
ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C"}
LINUX = sys.platform.startswith("linux")

_saved = sys.dont_write_bytecode
sys.dont_write_bytecode = True
if str(DISPLAY) not in sys.path:
    sys.path.insert(0, str(DISPLAY))
import server as srv  # noqa: E402
import telemetry as tm  # noqa: E402

sys.dont_write_bytecode = _saved


def skip_or_fail(why):
    if REQUIRED:
        pytest.fail("SDVCPP_REQUIRED=1, so this does not skip: " + why)
    pytest.skip(why)


def sources_sha256():
    """sha256sum's lines over CMakeLists.txt, the protos and every file under lib/ and display/, in path order."""
    files = [CPP / "CMakeLists.txt"] + sorted((CPP / "proto").glob("*.proto"))
    files += [p for d in ("lib", "display") for p in (CPP / d).rglob("*") if p.is_file()]
    rels = sorted((p.relative_to(REPO).as_posix(), p) for p in files)
    lines = "".join("%s  %s\n" % (hashlib.sha256(p.read_bytes()).hexdigest(), r) for r, p in rels)
    return hashlib.sha256(lines.encode("utf-8")).hexdigest()


@pytest.fixture(scope="module")
def cpp():
    if not LINUX:
        skip_or_fail("the C++ binaries run in WSL Ubuntu-24.04 only")
    out = {}
    for t in TARGETS:
        p = CACHE_ROOT / "amd64" / t / sources_sha256() / t
        if not p.is_file():
            skip_or_fail("no %s: build it with `python3 sdv/cpp/build_image.py build --arch amd64 --extract`" % p)
        out[t] = str(p)
    return out


def vectors(cpp, cases):
    p = subprocess.run([cpp["display_vectors"]], input="".join(json.dumps(c) + "\n" for c in cases).encode("ascii"),
                       capture_output=True, timeout=120, env=ENV)
    assert p.returncode == 0, p.stderr
    got = [json.loads(ln) for ln in p.stdout.splitlines()]
    assert len(got) == len(cases)
    return got


# ============================================================ everywhere

def test_the_package_is_pinned_for_both_arches():
    spec = importlib.util.spec_from_file_location("_sdv_cpp_build_image_display", str(CPP / "build_image.py"))
    bi = importlib.util.module_from_spec(spec)
    saved, sys.dont_write_bytecode = sys.dont_write_bytecode, True
    try:
        spec.loader.exec_module(bi)
    finally:
        sys.dont_write_bytecode = saved
    pins = json.loads((REPO / "sdv" / "stack" / "images.json").read_text(encoding="utf-8"))["cppbuild"]["binaries"]
    for t in TARGETS:
        assert bi.discover_targets()[t] == "display" and bi.sources_sha256(t) == sources_sha256()
        for arch in ("amd64", "arm64"):
            assert pins[arch][t]["sources_sha256"] == sources_sha256()


def test_the_rows_are_the_confirmed_ones_of_the_map():
    rows, cur = {}, None
    for line in (DISPLAY / "mapping.yaml").read_text(encoding="utf-8").splitlines():
        if line[:1].isalpha():
            cur = rows.setdefault(line[:-1], {})
        elif line.startswith("  "):
            k, _, v = line.strip().partition(": ")
            cur[k] = v
    want = {f: r["vss"] for f, r in rows.items() if r["status"] == "confirmed"}
    text = (PKG / "record.cpp").read_text(encoding="utf-8")
    table = text[text.index("TABLE = {{"):text.index("}};")]
    got = dict(part.split('"')[1::2][:2] for part in table.splitlines() if part.count('"') == 4)
    assert got == want


def test_the_program_never_names_a_call_that_writes():
    text = "".join(p.read_text(encoding="utf-8") for p in PKG.iterdir() if p.suffix in (".cpp", ".hpp"))
    for word in ("Publish", "publish_value", "OpenProvider", "Actuate", "BatchActuate"):
        assert word not in text, word


# ============================================================ the rules, against telemetry.py

class Both:
    """One sequence of records and looks, given to telemetry.py and to the driver."""

    def __init__(self):
        self.cases, self.want, self.py = [{"op": "new"}], [{}], tm.Telemetry()

    def ingest(self, raw, now, mono):
        self.cases.append({"op": "ingest", "hex": raw.hex(), "now": now, "mono": mono})
        self.want.append({"r": self.py.ingest(raw, now, mono)})

    def look(self, now, mono):
        status, body = self.py.snapshot(mono, now)
        self.cases.append({"op": "snapshot", "now": now, "mono": mono})
        self.want.append({"status": status, "body": json.dumps(body, ensure_ascii=True, separators=(",", ":"))})

    def check(self, cpp):
        got = vectors(cpp, self.cases)
        for k, (g, w) in enumerate(zip(got, self.want)):
            assert g == w, (k, self.cases[k])


def is_v1(raw):
    try:
        doc = json.loads(raw)
    except ValueError:
        return False
    return isinstance(doc, dict) and "schema_version" not in doc


def test_every_sample_reads_as_the_python_reads_it(cpp):
    names = sorted(p for d in ("valid", "invalid") for p in (SAMPLES / d).glob("*.json") if p.name != "expect.json")
    seen, v1 = set(), 0
    for p in names:
        raw = p.read_bytes()
        try:
            t = json.loads(raw).get("timestamp")
        except (ValueError, AttributeError):
            t = None
        now = t if isinstance(t, (int, float)) and math.isfinite(t) and 0 < t < 1e11 else 1.7e9
        if is_v1(raw):
            v1 += 1
            reason = tm.Telemetry().ingest(raw, now, 5.0)    # a fault of the text keeps its name; any other v1 record is refused by its form
            got = vectors(cpp, [{"op": "ingest", "hex": raw.hex(), "now": now, "mono": 5.0}])[0]["r"]
            assert got == (reason if reason in ("duplicate-key", "non-finite", "not-utf8", "too-deep", "too-large") else "bad-schema-version")
            continue
        for dt in (0.0, 0.25, -1.0):                     # read on time, late, and with the reader's clock behind
            both = Both()
            both.ingest(raw, now + dt, 5.0)
            seen.add(both.want[-1]["r"])
            for later in (0.0, 1.0, 1.24, 1.25, 1.5, 2.9, 3.0):
                both.look(now + dt + later, 5.0 + later)
            both.check(cpp)
    assert v1 >= 1 and len(names) - v1 >= 20
    assert {"accepted", "future", "not-object", "bad-seq"} <= seen


def test_bytes_that_are_no_record(cpp):
    both = Both()
    good = b'{"schema_version":2,"seq":1,"source":"x","timestamp":1000,"speed_kmh":1}'
    pad = good[:-1] + b" " * (tm.MAX_BYTES - len(good)) + b"}"
    cases = [b"", b"{", b"[]", b"1", b"\xff\xfe", b'{"a":"\xc3"}', b"\xef\xbb\xbf{}", b"[[[[[1]]]]]", b"[" * 5000,
             b'{"schema_version":2,"a":"[[[[[["}',
             b'{"a":NaN}', b'{"a":-Infinity}', b'{"a":Infinity}', b'{"a":1,"a":2}', b'{"a":{"b":1,"b":1}}', b'{"schema_version":2}', pad + b" ", pad,
             good.replace(b"2", b"2.0", 1), good.replace(b"2", b"true", 1), good.replace(b"1000", b"-1"), good.replace(b"1000", b"true"),
             good.replace(b'"x"', b'""'), good.replace(b'"x"', b'" x"'), good.replace(b'"x"', b'"' + b"x" * 48 + b'"'),
             good.replace(b'"x"', b'"' + b"x" * 49 + b'"'), good.replace(b'"seq":1', b'"seq":0'), good.replace(b'"seq":1', b'"seq":1.0'),
             good.replace(b'"seq":1', b'"seq":9007199254740991'), good.replace(b'"seq":1', b'"seq":9007199254740992')]
    for raw in cases:
        both.ingest(raw, 1000.0, 1.0)
        both.look(1000.0, 1.0)
    assert {w["r"] for w in both.want if "r" in w} >= {"too-large", "not-utf8", "too-deep", "not-json", "duplicate-key", "non-finite",
                                                      "not-object", "bad-schema-version", "bad-timestamp", "bad-seq", "bad-source",
                                                      "accepted", "duplicate"}
    both.check(cpp)


VALUES = {
    "speed_kmh": [0, 12.5, 300, 300.1, -0.1, "3", True, None], "battery_pct": [0, 55.5, 100, 101], "steering_deg": [-90, 1.25, 90, -91],
    "steering_target_deg": [3, -3.5, 95], "orin_c": [-40, 41.5, 151], "mode": ["manual", "autonomous", "takeover", "Manual", 1],
    "hazard": ["on", "off", True],
    "gear": ["P", "R", "N", "D", "d", 0], "estop": ["engaged", "released", "", None]}


def seeded_record(rng, seq, t):
    r = {"schema_version": 2, "seq": seq, "source": rng.choice(["orin:databroker", "orin:databroker", "other"]), "timestamp": t}
    names = [n for n in VALUES if rng.random() < 0.6]
    r.update({n: rng.choice(VALUES[n]) for n in names})
    if rng.random() < 0.9:
        r["sampled_at"] = {n: rng.choice([t, t - 0.1, t - 0.7, t - 1.4, t - 2, t + 0.05, -1, "x"]) for n in names if rng.random() < 0.9}
    if rng.random() < 0.8:
        r["origin"] = {n: rng.choice(["vss:Vehicle.Speed", "a" * 64, "a" * 65, "<b>", 3, "é"]) for n in names}
    if rng.random() < 0.7:
        r["heartbeat"] = {b: rng.choice([t, t - 1, t - 2.99, t - 3, t + 0.2, t + 5, None]) for b in ("orin", "pi5", "pi4", "cluster", "pc", "x")
                          if rng.random() < 0.5}
    if rng.random() < 0.03:
        r[rng.choice(["sampled_at", "origin", "heartbeat"])] = rng.choice([[], None, 1])
    return r


@pytest.mark.parametrize("seed", range(6))
def test_seeded_drives_agree_record_by_record(cpp, seed):
    rng, both = random.Random(seed), Both()
    now, mono, t, last = 1_700_000_000.0, 50.0, 1_700_000_000.0, None
    for seq in range(1, 400):
        step = rng.choice([0.05, 0.1, 0.1, 0.1, 0.4, 1.6])
        now, mono = now + step + rng.choice([0, 0, 0, -0.3, 2.0]) * (rng.random() < 0.05), mono + step
        t = now - rng.choice([0, 0, 0.01, 0.5]) if rng.random() < 0.95 else now + rng.choice([0.1, 0.3])
        r = seeded_record(rng, seq, t)
        if last is not None and rng.random() < 0.08:
            r = dict(last, timestamp=rng.choice([last["timestamp"], t]))    # the last one again, as it was or restamped
        last = r
        both.ingest(json.dumps(r, ensure_ascii=rng.random() < 0.5).encode("utf-8"), now, mono)
        both.look(now + rng.choice([0, 0.1, 1.0]), mono + rng.choice([0, 0.1, 1.0]))
    codes = {w["r"] for w in both.want if "r" in w}
    assert {"accepted", "duplicate", "restamped", "out-of-order"} <= codes
    assert {w["status"] for w in both.want if "status" in w} == {200, 503}
    both.check(cpp)


# ============================================================ one read into one record

NS = 1_700_000_000 * 10**9


def record_of(cpp, points, read_ns=NS + 5 * 10**8, seq=7, alive=()):
    return json.loads(vectors(cpp, [{"op": "record", "seq": seq, "read_ns": read_ns, "alive": list(alive), "points": points}])[0]["record"])


def test_a_whole_read_by_hand(cpp):
    r = record_of(cpp, [["float", 36.5, NS], ["int32", 1, NS + 10**8], ["float", -4.25, NS + 2 * 10**8], ["float", 0.5, NS + 3 * 10**8]])
    assert r == {
        "schema_version": 2, "seq": 7, "source": "orin:databroker", "timestamp": 1_700_000_000.5, "speed_kmh": 36.5, "gear": "D",
        "steering_deg": -4.25, "steering_target_deg": pytest.approx(28.64788975654116),
        "sampled_at": {"speed_kmh": 1_700_000_000.0, "gear": 1_700_000_000.1, "steering_deg": 1_700_000_000.2,
                       "steering_target_deg": 1_700_000_000.3},
        "origin": {"speed_kmh": "vss:Vehicle.Speed", "gear": "vss:Vehicle.Powertrain.Transmission.CurrentGear",
                   "steering_deg": "vss:Vehicle.Chassis.Axle.Row1.SteeringAngle",
                   "steering_target_deg": "vss:Vehicle.DualVm.ControlCommand.SteeringTireAngle"},
        "heartbeat": {"orin": 1_700_000_000.5}}
    t = tm.Telemetry()
    assert t.ingest(json.dumps(r).encode(), 1_700_000_000.5, 1.0) == "accepted"
    assert t.snapshot(1.0, 1_700_000_000.5)[1]["invalid"] == []


@pytest.mark.parametrize("gear,shown", [(1, "D"), (6, "D"), (-1, "R"), (0, None)])
def test_gear_zero_is_left_out_never_park_or_neutral(cpp, gear, shown):
    assert record_of(cpp, [None, ["int32", gear, NS], None, None]).get("gear") == shown


@pytest.mark.parametrize("point", [None, ["float", 3.0, None], ["nan", 0, NS], ["int32", 3, NS]])
def test_a_point_that_cannot_be_shown_is_left_out_never_zero(cpp, point):
    r = record_of(cpp, [point, None, None, None])
    assert "speed_kmh" not in r and r["sampled_at"] == {} and r["origin"] == {}


def test_an_angle_that_is_finite_in_radians_only_is_left_out_and_the_rest_of_the_record_is_read(cpp):
    r = record_of(cpp, [["float", 36.5, NS], None, None, ["double", 1e307, NS]])
    assert "steering_target_deg" not in r and list(r["sampled_at"]) == ["speed_kmh"]
    assert tm.Telemetry().ingest(json.dumps(r).encode(), 1_700_000_000.5, 1.0) == "accepted"


SPEED, GEAR = "Vehicle.Speed", "Vehicle.Powertrain.Transmission.CurrentGear"
STEER, TARGET = "Vehicle.Chassis.Axle.Row1.SteeringAngle", "Vehicle.DualVm.ControlCommand.SteeringTireAngle"
HAZARD, ENGAGE, LEVEL = ("Vehicle.Body.Lights.Hazard.IsSignaling", "Vehicle.DualVm.DriveState.Engagement",
                         "Vehicle.DualVm.DriveState.TakeoverLevel")


@pytest.mark.parametrize("point,shown", [(["bool", True, NS - 3600 * 10**9], "on"), (["bool", False, NS - 3600 * 10**9], "off"),
                                         (["bool", True, None], "on"), (None, None), (["uint32", 1, NS], None)])
def test_the_hazard_lights_are_sampled_by_the_read_however_long_ago_they_changed(cpp, point, shown):
    r = record_of(cpp, [None] * 4 + [point])
    assert r.get("hazard") == shown
    assert r["sampled_at"] == ({} if shown is None else {"hazard": 1_700_000_000.5})
    assert r["origin"] == ({} if shown is None else {"hazard": "vss:" + HAZARD})


def test_the_mode_and_the_pi5_are_written_into_the_record(cpp):
    r = record_of(cpp, [None] * 5 + [["uint32", 1, NS], ["uint32", 0, NS + 10**8]], alive=("pi5", "pi4", "cluster"))
    assert (r["mode"], r["sampled_at"], r["origin"]) == ("autonomous", {"mode": 1_700_000_000.1}, {"mode": "vss:Vehicle.DualVm.DriveState"})
    assert r["heartbeat"] == {"orin": 1_700_000_000.5, "pi5": 1_700_000_000.5, "pi4": 1_700_000_000.5, "cluster": 1_700_000_000.5}
    said_none = record_of(cpp, [None] * 7, alive=("pi4", "no-picture"))
    assert said_none["heartbeat"] == {"orin": 1_700_000_000.5, "pi4": 1_700_000_000.5, "cluster": 0}, "said to post none: not left out"
    assert record_of(cpp, [None] * 7, alive=("no-pi4",))["heartbeat"] == {"orin": 1_700_000_000.5, "pi4": 0}, "asked, and no answer"
    # a value of another type is none: the level is missing, so an engaged car asks for the driver
    r = record_of(cpp, [None] * 5 + [["uint32", 1, NS], ["int32", 0, NS]])
    assert r["mode"] == "takeover" and list(r["heartbeat"]) == ["orin"]


def test_the_mode_is_mode_ofs_for_every_pair(cpp):
    limit, now = round(tm.MAX_AGE_S * 10**9), NS
    ages = [None, -10**9, 0, 1, 10**8, limit - 1, limit, limit + 1, 10**13]
    one = [None] + [(v, None if a is None else now - a) for v in range(4) for a in ages]
    pairs = [(e, lv) for e in one for lv in one]
    got = vectors(cpp, [{"op": "mode", "now_ns": now, "engagement": e and ["uint32", *e], "level": lv and ["uint32", *lv]} for e, lv in pairs])
    want = [tm.mode_of(e, lv, now, limit) for e, lv in pairs]
    assert [g["mode"] for g in got] == [w and list(w) for w in want]
    for (e, lv), w in zip(pairs, want):                        # never anything else while a request is the last word
        if (e and e[0] == 2) or (lv and lv[0] == 2 and not (e and e[0] == 0)):
            assert w is not None and w[0] == "takeover"
    assert {w and w[0] for w in want} == {None, "manual", "autonomous", "takeover"}


# ============================================================ hostile input, from fixed seeds

HOSTILE = [None, True, False, [], [1], {}, {"a": 1}, "", "x", "takeover", "manual", "on", "\u0000", "<b>", "\u8eca", 0, -1, 1, 2, 2**53, 2**62,
           -0.0, 0.5, 1e-9, 1e11, 1.1e11, 1e300, math.nan, math.inf, -math.inf]


def hostile_bytes(rng, seq, t):
    """One record of the writer's form with some of it missing, added, of another type or at another time."""
    r = seeded_record(rng, seq, t)
    drive = rng.choice(["manual", "autonomous", "takeover", "takeover"])
    r.update({"mode": drive, "hazard": rng.choice(["on", "off"])})
    r.setdefault("sampled_at", {})
    if isinstance(r["sampled_at"], dict):
        times = [t, t, t - 0.2, t - 3, t - 9e8, t + 0.1, t + 9e8, *HOSTILE]
        r["sampled_at"].update({k: rng.choice(times) for k in ("mode", "hazard") if rng.random() < 0.7})
    for _ in range(rng.choice([0, 0, 1, 1, 2, 3])):
        place = rng.choice([r, r, *(r[k] for k in ("sampled_at", "origin", "heartbeat") if isinstance(r.get(k), dict))])
        key = rng.choice(sorted(place) + ["extra", "Mode", "pi5", "mode "])
        if key == "schema_version" or rng.random() < 0.6:       # never without it: a first-form record is refused here by its form
            place[key] = rng.choice(HOSTILE)
        else:
            place.pop(key, None)
    raw = json.dumps(r, ensure_ascii=rng.random() < 0.5).encode("utf-8")
    broken = rng.random()
    if broken < 0.03:
        return raw[:rng.randrange(len(raw))]
    if broken < 0.05:
        return b'{"seq":1,' + json.dumps({"schema_version": 2, "seq": 2, "source": "x", "timestamp": t}).encode()[1:]
    if broken < 0.07:
        k = rng.randrange(raw.index(b","), len(raw))            # not in schema_version's name: the record would be of the first form
        return raw[:k] + bytes([rng.choice(b"\x00\x7f\xc3\xff{}[],:")]) + raw[k:]
    return raw


@pytest.mark.parametrize("seed", range(4))
def test_hostile_records_are_read_as_the_python_reads_them(cpp, seed):
    rng, both = random.Random(1000 + seed), Both()
    now, mono = 1_700_000_000.0, 50.0
    for seq in range(1, 1500):
        step = rng.choice([0.05, 0.1, 0.1, 0.4, 1.6])
        now, mono = now + step + (rng.choice([-3.0, 2.0, 30.0]) if rng.random() < 0.03 else 0.0), mono + step
        both.ingest(hostile_bytes(rng, seq, now + rng.choice([0, 0, 0, 0, 0, -0.05, -5, 0.15, 0.3, 1e6])), now, mono)
        both.look(now + rng.choice([0, 0.1, 1.0, -2.0]), mono + rng.choice([0, 0.1, 1.0]))
    looks = [json.loads(w["body"]) for w in both.want if "body" in w]
    codes = {w["r"] for w in both.want if "r" in w}
    assert codes >= {"accepted", "future", "out-of-order", "non-finite", "not-json", "duplicate-key", "bad-schema-version",
                     "bad-timestamp", "bad-seq", "bad-source", "bad-sampled-at"}
    assert {b.get("mode") for b in looks} == {None, "manual", "autonomous", "takeover"} and any("mode" in b and "mode" in b["stale"] for b in looks)
    both.check(cpp)


def expected_record(points, alive, seq, read_ns):
    """record.cpp's record, written again from mapping.yaml: the plain rows, the hazard lights, and mode_of for the mode."""
    values, sampled, origin = {}, {}, {}

    def put(field, value, at, label):
        values[field], sampled[field], origin[field] = value, at / 1e9, "vss:" + label
    for (field, path), p in zip((("speed_kmh", SPEED), ("gear", GEAR), ("steering_deg", STEER), ("steering_target_deg", TARGET)), points):
        if p is None or p[2] is None:
            continue
        if field == "gear":
            if p[0] == "int32" and p[1] != 0:
                put(field, "D" if p[1] > 0 else "R", p[2], path)
        elif p[0] in ("float", "double"):
            put(field, p[1] * 180.0 / math.pi if field == "steering_target_deg" else p[1], p[2], path)
    drive = [(p[1], p[2]) if p is not None and p[0] == "uint32" else None for p in points[5:]]
    mode = tm.mode_of(*drive, read_ns, round(tm.MAX_AGE_S * 10**9))
    if mode is not None:
        put("mode", mode[0], mode[1], "Vehicle.DualVm.DriveState")
    if points[4] is not None and points[4][0] == "bool":
        put("hazard", "on" if points[4][1] else "off", read_ns, HAZARD)
    return {"schema_version": 2, "seq": seq, "source": "orin:databroker", "timestamp": read_ns / 1e9, **values, "sampled_at": sampled,
            "origin": origin, "heartbeat": {b: read_ns / 1e9 for b in ("orin", *alive)}}


def test_hostile_datapoints_make_the_record_the_map_says(cpp):
    rng = random.Random(7)

    def point():
        kind = rng.choice(["float", "double", "int32", "uint32", "uint32", "bool", "nan"])
        value = {"float": rng.choice([0.0, 12.5, -3.0, 1e30]), "double": rng.choice([0.25, -90.5]), "int32": rng.choice([-1, 0, 1, 2**31 - 1]),
                 "uint32": rng.choice([0, 1, 2, 3, 2**32 - 1]), "bool": rng.random() < 0.5, "nan": 0}[kind]
        stamp = rng.choice([None, 0, -1, NS, NS - 10**8, NS - 10**8, NS - 1_499_999_999, NS - 1_500_000_000, NS + 1, NS + 10**12])
        return None if rng.random() < 0.15 else [kind, value, stamp]

    def drive_point():
        return ["uint32", rng.choice([0, 0, 1, 1, 2]), NS - rng.choice([0, 1, 10**8, 2 * 10**9])] if rng.random() < 0.7 else point()
    cases = [([point() for _ in range(5)] + [drive_point(), drive_point()],
              [w for w in ("pi5", "pi4", "cluster") if rng.random() < 0.5], seq) for seq in range(1, 3001)]
    got = vectors(cpp, [{"op": "record", "seq": seq, "read_ns": NS, "alive": alive, "points": points} for points, alive, seq in cases])
    modes = set()
    for (points, alive, seq), g in zip(cases, got):
        want = expected_record(points, alive, seq, NS)
        assert json.loads(g["record"]) == want, points
        modes.add(want.get("mode"))
    assert modes == {None, "manual", "autonomous", "takeover"}


# ============================================================ the Pi 5, from the cockpit agent's report

UP = b'{"cockpit_link":"up"}'


@pytest.mark.parametrize("data,age_s,alive", [
    (UP, 0, True), (UP, 14.9, True), (UP, 15.1, False), (UP, 86400, False), (UP, -5, False), (b'{"0x11400600":35,"cockpit_link":"up"}', 1, True),
    (b'{"cockpit_link":"down"}', 0, False), (b'{"cockpit_link":true}', 0, False), (b"{}", 0, False), (b"[]", 0, False), (b"", 0, False),
    (b'{"cockpit_link":"up"', 0, False), (b'{"cockpit_link":"up","cockpit_link":"up"}', 0, False), (UP + b" " * 4096, 0, False), (None, 0, False)])
def test_the_pi5_is_alive_only_by_a_fresh_report_that_says_up(cpp, tmp_path, data, age_s, alive):
    report = tmp_path / "report.json"
    if data is not None:
        report.write_bytes(data)
        os.utime(report, ns=(NS - int(age_s * 10**9),) * 2)
    assert vectors(cpp, [{"op": "pi5", "report": str(report), "now_ns": NS}]) == [{"alive": alive}]


def test_a_report_that_is_a_link_or_a_directory_or_a_fifo_is_none(cpp, tmp_path):
    (tmp_path / "real.json").write_bytes(UP)
    (tmp_path / "link.json").symlink_to(tmp_path / "real.json")
    os.mkfifo(tmp_path / "fifo")
    now = time.time_ns() + 10**9
    asked = ["real.json", "link.json", "fifo", "."]
    got = vectors(cpp, [{"op": "pi5", "report": str(tmp_path / n), "now_ns": now} for n in asked])
    assert [g["alive"] for g in got] == [True, False, False, False]


def test_the_report_bound_is_three_of_the_agents_polls():
    poll = next(ln for ln in (REPO / "sdv" / "aaos" / "cockpit_agent.py").read_text(encoding="utf-8").splitlines() if ln.startswith("POLL_S = "))
    assert "REPORT_MAX_AGE_S = %d;" % (3 * float(poll.split()[2])) in (PKG / "cockpit.hpp").read_text(encoding="utf-8")


# ============================================================ the program on loopback

GRPC_PROBE = "import grpc, kuksa.val.v2.val_pb2_grpc\nfrom importlib.metadata import version\nprint(version('kuksa-client'))\n"

BROKER = r'''
import json, sys, threading, time
from concurrent import futures
sys.dont_write_bytecode = True
import grpc
from google.protobuf.timestamp_pb2 import Timestamp
from kuksa.val.v2 import types_pb2, val_pb2, val_pb2_grpc
held, calls, lock = {}, [], threading.Lock()
known = set(sys.argv[2].split(','))

class Broker(val_pb2_grpc.VALServicer):
    def GetValues(self, request, context):
        out = []
        with lock:
            calls.append("GetValues")
            if any(sid.path not in known for sid in request.signal_ids):
                context.abort(grpc.StatusCode.NOT_FOUND, "no such path")
            for sid in request.signal_ids:
                kind, value, ts = held.get(sid.path, (None, None, None))
                dp = types_pb2.Datapoint()
                if kind:
                    setattr(dp.value, kind, value)
                if ts:
                    dp.timestamp.CopyFrom(Timestamp(seconds=ts // 10**9, nanos=ts % 10**9))
                out.append(dp)
        return val_pb2.GetValuesResponse(data_points=out)

class Any(grpc.GenericRpcHandler):
    def service(self, details):
        with lock:
            calls.append(details.method)

server = grpc.server(futures.ThreadPoolExecutor(max_workers=4))
val_pb2_grpc.add_VALServicer_to_server(Broker(), server)
server.add_generic_rpc_handlers((Any(),))
print(server.add_insecure_port("127.0.0.1:%s" % (sys.argv[1])), flush=True)
server.start()
for line in sys.stdin:
    msg = json.loads(line)
    with lock:
        now = time.time_ns()
        for path, (kind, value, age_ms) in msg.get("set", {}).items():
            held[path] = (kind, value, None if age_ms is None else now - age_ms * 10**6)
        print(json.dumps(calls), flush=True)
server.stop(0)
'''


@pytest.fixture(scope="module")
def grpc_python():
    if not LINUX:
        skip_or_fail("the C++ binaries run in WSL Ubuntu-24.04 only")
    given = os.environ.get("SDVCPP_GRPC_PYTHON")
    for py in [given] if given else [sys.executable, str(Path("~/sdv-cache/probe-venv/bin/python").expanduser())]:
        if os.path.exists(py):
            r = subprocess.run([py, "-I", "-c", GRPC_PROBE], capture_output=True, text=True, timeout=120)
            if r.returncode == 0 and r.stdout.strip() == "0.6.0":
                return py
    skip_or_fail("needs a Python with grpcio and kuksa-client 0.6.0 (SDVCPP_GRPC_PYTHON, or WSL's probe venv)")


class Broker:
    def __init__(self, py, tmp_path, wrap=(), port=None, drive_state=False):
        script = tmp_path / "broker.py"
        script.write_text(BROKER, encoding="utf-8")
        self.p = subprocess.Popen([*wrap, py, "-I", "-B", str(script), str(port or 0),
                                   ",".join((SPEED, GEAR, STEER, TARGET, HAZARD) + ((ENGAGE, LEVEL) if drive_state else ()))], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, text=True, bufsize=1)
        self.port = int(self.p.stdout.readline())

    def set(self, **by_name):
        paths = {"speed": SPEED, "gear": GEAR, "steer": STEER, "target": TARGET, "hazard": HAZARD, "engage": ENGAGE, "level": LEVEL}
        self.p.stdin.write(json.dumps({"set": {paths[k]: v for k, v in by_name.items()}}) + "\n")
        self.p.stdin.flush()
        return json.loads(self.p.stdout.readline())

    def fresh(self, speed=36.5):
        return self.set(speed=["float", speed, 0], gear=["int32", 1, 0], steer=["float", 2.5, 0], target=["float", 0.5, 0])

    def close(self):
        if self.p.poll() is None:
            self.p.stdin.close()
            try:
                self.p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.p.kill()
                self.p.wait()


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def request(port, method="GET", path="/telemetry", headers=None, addr="127.0.0.1"):
    c = http.client.HTTPConnection(addr, port, timeout=10)
    try:
        c.request(method, path, headers=headers or {})
        r = c.getresponse()
        return r.status, {k.lower(): v for k, v in r.getheaders()}, r.read()
    finally:
        c.close()


def telemetry(port):
    status, _, body = request(port)
    return status, json.loads(body)


def until(check, within=10.0):
    end = time.monotonic() + within
    while True:
        got = check()
        if got or time.monotonic() > end:
            assert got, "not seen within the bound"
            return got
        time.sleep(0.03)


class Egress:
    def __init__(self, cpp, broker_port, *args, wrap=()):
        self.port = free_port()
        self.p = subprocess.Popen([*wrap, cpp["sdv-display-egress"], "--pages", str(DISPLAY), "--databroker", "127.0.0.1:%d" % broker_port,
                                   "--port", str(self.port), *args], stderr=subprocess.PIPE, env=ENV)
        self.first = self.p.stderr.readline().decode()

    def stop(self, sig=signal.SIGTERM):
        if self.p.poll() is None:
            self.p.send_signal(sig)
        try:
            err = self.p.communicate(timeout=10)[1].decode()
        except subprocess.TimeoutExpired:
            self.p.kill()
            self.p.wait()
            raise
        return self.p.returncode, self.first + err


@pytest.fixture
def live(cpp, grpc_python, tmp_path):
    broker = Broker(grpc_python, tmp_path)
    egress = Egress(cpp, broker.port)
    assert "ready on loopback" in egress.first
    yield broker, egress
    egress.stop(signal.SIGKILL)
    broker.close()


def test_the_values_of_the_databroker_are_served_with_their_ages(live):
    broker, egress = live
    assert telemetry(egress.port)[0] == 503
    broker.fresh()
    body = until(lambda: (lambda g: g[1] if g[0] == 200 else None)(telemetry(egress.port)))
    assert (body["speed_kmh"], body["gear"], body["steering_deg"]) == (36.5, "D", 2.5)
    assert body["steering_target_deg"] == pytest.approx(math.degrees(0.5))
    assert body["source"] == "orin:databroker" and body["heartbeat"] == {"orin": "ok"}
    assert body["invalid"] == [] and set(body["age_ms"]) == {"speed_kmh", "gear", "steering_deg", "steering_target_deg"}
    assert not {"mode", "estop", "battery_pct", "orin_c"} & set(body)


def test_a_silent_source_goes_to_no_value_while_the_others_stay(live):
    broker, egress = live
    broker.fresh()
    until(lambda: telemetry(egress.port)[0] == 200)

    def speed_gone():
        broker.set(gear=["int32", 1, 0], steer=["float", 2.5, 0])
        status, body = telemetry(egress.port)
        return status == 200 and "speed_kmh" not in body and body
    body = until(speed_gone)
    assert "speed_kmh" in body["stale"] and body["gear"] == "D"
    # then every source is silent: 503, with the old values still in the databroker
    status, body = until(lambda: (lambda g: g if g[0] == 503 else None)(telemetry(egress.port)))
    assert body == {"schema_version": 2, "error": "no-fresh-data", "stale": ["speed_kmh", "gear", "steering_deg", "steering_target_deg"]}


def test_a_value_already_old_in_the_databroker_is_never_shown(live):
    broker, egress = live
    broker.set(speed=["float", 50.0, 1600], gear=["int32", 1, 0])
    body = until(lambda: (lambda g: g[1] if g[0] == 200 else None)(telemetry(egress.port)))
    assert "speed_kmh" not in body and "speed_kmh" in body["stale"]


def test_a_stamp_centuries_ahead_is_never_shown_as_fresh(live):
    """2**64 ns is 18446744073709.551616 ms: this stamp is in the year 2611, and in 64 bits it wraps to half a millisecond ago."""
    broker, egress = live

    def look():
        broker.set(speed=["float", 50.0, -18446744073709], gear=["int32", 1, 0])
        status, body = telemetry(egress.port)
        return status == 200 and body.get("gear") == "D" and body
    body = until(look)
    assert "speed_kmh" not in body


def shows(egress, **want):
    """The answer once it has these fields (None: not there)."""
    def look():
        status, body = telemetry(egress.port)
        return status == 200 and all(body.get(k) == v for k, v in want.items()) and body
    return until(look)


@pytest.fixture
def driving(cpp, grpc_python, tmp_path):
    broker = Broker(grpc_python, tmp_path, drive_state=True)
    egress = Egress(cpp, broker.port, "--drive-state", "--cockpit-report", str(tmp_path / "report.json"))
    yield broker, egress, tmp_path / "report.json"
    egress.stop(signal.SIGKILL)
    broker.close()


def test_manual_autonomous_and_the_takeover_that_stands(driving):
    broker, egress, _ = driving
    broker.set(engage=["uint32", 0, 0], level=["uint32", 0, 0])
    shows(egress, mode="manual")
    broker.set(engage=["uint32", 1, 0], level=["uint32", 0, 0])
    shows(egress, mode="autonomous")
    broker.set(level=["uint32", 2, 0])
    broker.set(engage=["uint32", 2, 0])
    shows(egress, mode="takeover")
    # every source silent past the age limit, then the databroker dead: it is served still, and named as old
    old = until(lambda: (lambda b: "mode" in b["stale"] and b)(telemetry(egress.port)[1]))
    assert old["mode"] == "takeover" and old["age_ms"]["mode"] >= 1500
    broker.p.kill()
    broker.p.wait()
    end = time.monotonic() + 2.5
    while time.monotonic() < end:
        status, body = telemetry(egress.port)
        assert status == 200 and body["mode"] == "takeover"
        time.sleep(0.1)


def test_an_autonomous_car_that_loses_its_level_asks_for_the_driver(driving):
    broker, egress, _ = driving
    broker.set(engage=["uint32", 1, 0], level=["uint32", 0, 0])
    shows(egress, mode="autonomous")
    seen = []

    def lost():
        broker.set(engage=["uint32", 1, 0])
        status, body = telemetry(egress.port)
        seen.append(body.get("mode") if status == 200 else None)
        return seen[-1] == "takeover"
    until(lost)
    assert set(seen) == {"autonomous", "takeover"}              # and no look between that showed nothing
    broker.set(engage=["uint32", 1, 0], level=["uint32", 0, 0])
    shows(egress, mode="autonomous")


def test_a_request_older_than_the_program_is_shown_when_it_starts(driving):
    broker, egress, _ = driving
    broker.set(engage=["uint32", 2, 60000], level=["uint32", 2, 60000])
    assert shows(egress, mode="takeover")["stale"] == ["mode"]


def test_the_hazard_lights_stay_with_the_databroker_and_go_with_it(driving):
    broker, egress, _ = driving
    broker.set(hazard=["bool", True, 3600 * 1000])              # changed an hour ago
    shows(egress, hazard="on")
    time.sleep(2.0)
    assert shows(egress, hazard="on")["age_ms"]["hazard"] < 1500
    broker.set(hazard=["bool", False, 0])
    shows(egress, hazard="off")
    broker.p.kill()
    broker.p.wait()
    assert until(lambda: (lambda g: g if g[0] == 503 else None)(telemetry(egress.port)))[1]["stale"] == ["hazard"]


def test_the_pi5s_heartbeat_follows_the_report(driving):
    broker, egress, report = driving
    broker.set(hazard=["bool", False, 0])
    assert "pi5" not in shows(egress, hazard="off")["heartbeat"]   # no file
    report.write_bytes(UP)
    shows(egress, heartbeat={"orin": "ok", "pi5": "ok"})
    report.write_bytes(b'{"cockpit_link":"down"}')
    shows(egress, heartbeat={"orin": "ok", "pi5": "late"})
    report.write_bytes(UP)
    shows(egress, heartbeat={"orin": "ok", "pi5": "ok"})
    os.utime(report, (time.time() - 60,) * 2)
    shows(egress, heartbeat={"orin": "ok", "pi5": "late"})


def test_without_the_option_a_databroker_with_no_drive_state_is_read_and_with_it_every_read_fails(cpp, grpc_python, tmp_path):
    broker = Broker(grpc_python, tmp_path)
    plain, asking = Egress(cpp, broker.port), Egress(cpp, broker.port, "--drive-state")
    try:
        until(lambda: (broker.fresh(), telemetry(plain.port))[1][0] == 200)
        assert "mode" not in telemetry(plain.port)[1] and telemetry(asking.port)[0] == 503
        assert "read failed (NOT_FOUND)" in asking.stop()[1]
    finally:
        plain.stop(signal.SIGKILL)
        asking.stop(signal.SIGKILL)
        broker.close()


def test_a_dead_databroker_clears_it_and_a_new_one_brings_it_back(cpp, grpc_python, tmp_path):
    broker = Broker(grpc_python, tmp_path)
    egress = Egress(cpp, broker.port)
    try:
        broker.fresh()
        until(lambda: telemetry(egress.port)[0] == 200)
        broker.p.kill()
        broker.p.wait()
        until(lambda: telemetry(egress.port)[0] == 503)
        again = Broker(grpc_python, tmp_path, port=broker.port)
        try:
            until(lambda: (again.fresh(12.0), telemetry(egress.port))[1][1].get("speed_kmh") == 12.0)
        finally:
            again.close()
        code, err = egress.stop()
    finally:
        egress.stop(signal.SIGKILL)
        broker.close()
    assert code == 0 and "read failed (UNAVAILABLE)" in err and "is read again" in err and "stopped: accepted=" in err
    assert "127.0.0.1" not in err


def test_a_connection_that_takes_longer_to_open_than_a_read_comes_up(cpp, grpc_python, tmp_path):
    """A TLS handshake need not fit into one read; reads that end meanwhile leave the channel as it is."""
    broker = Broker(grpc_python, tmp_path)
    slow = SlowPort(broker.port, 0.3)
    egress = Egress(cpp, slow.port)
    try:
        until(lambda: (broker.fresh(), telemetry(egress.port))[1][0] == 200, 5.0)
        assert slow.connections == 1
    finally:
        _code, err = egress.stop()
        slow.close()
        broker.close()
    assert "read failed (DEADLINE_EXCEEDED)" in err


def test_the_databroker_is_only_read(live):
    broker, egress = live
    broker.fresh()
    until(lambda: telemetry(egress.port)[0] == 200)
    assert set(broker.set()) == {"GetValues"}


@pytest.fixture(scope="module")
def reference(tmp_path_factory):
    """server.py's own service on loopback, with no record."""
    app = srv.App(srv.State(tmp_path_factory.mktemp("ref") / "none.json"), srv.load_assets(DISPLAY))
    s = srv.make_servers(app, [ipaddress.IPv4Address("127.0.0.1")], 0)[0]
    threading.Thread(target=s.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    yield s.server_port
    s.shutdown()
    s.server_close()


REQUESTS = [("GET", r) for r in sorted(srv.ASSETS)] + [("HEAD", "/"), ("HEAD", "/telemetry"), ("GET", "/telemetry"), ("GET", "/cluster?demo"),
            ("GET", "/telemetry?x=1"), ("GET", "/telemetry.json"), ("GET", "/static/index.html"), ("GET", "/../server.py"),
            ("GET", "/%2e%2e/server.py"), ("GET", "/Telemetry"), ("PROPFIND", "/"), ("get", "/")] + [(m, "/telemetry") for m in srv.REFUSED_METHODS]


def test_every_answer_is_server_pys(live, reference):
    for method, path in REQUESTS:
        mine, ref = request(live[1].port, method, path), request(reference, method, path)
        assert mine[0] == ref[0] and mine[2] == ref[2], (method, path)
        for h in (mine[1], ref[1]):
            for name in ("server", "date", "connection"):
                h.pop(name, None)
        assert mine[1] == ref[1], (method, path)


@pytest.mark.parametrize("host,status", [("127.0.0.1:{p}", 200), ("localhost:{p}", 200), ("LocalHost:{p}", 200), ("127.0.0.1", 403),
                                         ("evil.example:{p}", 403), ("192.0.2.1:{p}", 403), ("", 403)])
def test_only_a_host_it_was_bound_under(live, host, status):
    port = live[1].port
    assert request(port, path="/", headers={"Host": host.format(p=port)})[0] == status


def raw(port, data, wait=True):
    with socket.create_connection(("127.0.0.1", port), timeout=10) as s:
        s.sendall(data)
        out = b""
        while wait:
            part = s.recv(65536)
            if not part:
                break
            out += part
    return out


@pytest.mark.parametrize("data,status", [
    (b"\r\n\r\n", b"400"), (b"GET\r\n\r\n", b"400"), (b"GET / HTTP/2\r\n\r\n", b"400"),
    (b"GET http://x/ HTTP/1.1\r\nHost: localhost:%d\r\n\r\n", b"400"),
    (b"GET / HTTP/1.1\r\nHost: localhost:%d\r\nHost: localhost:%d\r\n\r\n", b"400"),
    (b"GET / HTTP/1.1\r\nHost: localhost:%d\r\n more\r\n\r\n", b"400"),
    (b"GET / HTTP/1.1\r\n\r\n", b"403"), (b"GET / HTTP/1.1\r\nX: " + b"a" * 9000 + b"\r\n\r\n", b"431")])
def test_a_malformed_request_is_answered_with_the_safety_headers(live, data, status):
    port = live[1].port
    out = raw(port, data.replace(b"%d", str(port).encode()))
    assert out.split(b" ")[1] == status
    assert b"\r\nCache-Control: no-store\r\n" in out and b"default-src 'none'" in out


def test_idle_connections_do_not_hold_the_others(live):
    port = live[1].port
    idle = [socket.create_connection(("127.0.0.1", port), timeout=10) for _ in range(31)]
    try:
        for s in idle:
            s.sendall(b"GET / HT")
        assert request(port, path="/")[0] == 200
        idle.append(socket.create_connection(("127.0.0.1", port), timeout=10))   # the table is full: a new one waits
        for s in idle[:-1]:
            s.settimeout(10)
            assert s.recv(10) == b""                     # closed at its deadline, with no answer
        assert request(port, path="/")[0] == 200
    finally:
        for s in idle:
            s.close()


def test_sigint_ends_it_like_sigterm(cpp):
    e = Egress(cpp, 1)
    code, err = e.stop(signal.SIGINT)
    assert code == 0 and "stopped: accepted=0" in err


def frame_ancestors(port, method="GET", path="/"):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        c.request(method, path)
        return c.getresponse().getheader("Content-Security-Policy").split("; ")[-1]
    finally:
        c.close()


def test_a_frame_origin_is_named_in_every_answer_and_none_without_it(cpp):
    origins = ["http://127.0.0.1:8200", "http://localhost:8201"]
    given = ["--frame-origin", origins[0], "--frame-origin", origins[1]]
    for args, want in (([], "frame-ancestors 'none'"), (given, "frame-ancestors " + " ".join(origins))):
        e = Egress(cpp, 1, *args)
        try:
            assert "ready on loopback" in e.first
            for method, path in (("GET", "/"), ("GET", "/telemetry"), ("GET", "/none"), ("POST", "/")):
                assert frame_ancestors(e.port, method, path) == want
        finally:
            e.stop(signal.SIGKILL)


@pytest.mark.parametrize("origin", ["*", "", "'self'", "http://127.0.0.1", "http://127.0.0.1:0", "http://127.0.0.1:65536", "http://127.0.0.1:080",
                                    "http://127.0.0.1:8200/", "http://127.0.0.1:8200 *", "http://127.0.0.1:8200;", "http://127.0.0.1:8200\r\nX: y",
                                    "http://192.0.2.10:8200", "http://localhost.example:8200", "https://127.0.0.1:8200"])
def test_a_frame_origin_of_another_host_or_form_is_refused(cpp, origin):
    r = subprocess.run([cpp["sdv-display-egress"], "--pages", "a", "--frame-origin", origin], capture_output=True, timeout=10, env=ENV)
    assert r.returncode == 2 and b"--frame-origin is not" in r.stderr
    five = [x for k in range(5) for x in ("--frame-origin", "http://localhost:%d" % (8200 + k))]
    r = subprocess.run([cpp["sdv-display-egress"], "--pages", "a", *five], capture_output=True, timeout=10, env=ENV)
    assert r.returncode == 2 and b"more than 4 times" in r.stderr


BAD = [([], "--pages is required"), (["--pages"], "needs a value"), (["--demo", "1"], "usage:"), (["--pages", "a", "--pages", "b"], "given twice"),
       (["--pages", "a", "--port", "0"], "1..65535"), (["--pages", "a", "--port", "65536"], "1..65535"),
       (["--pages", "a", "--port", "8x"], "1..65535"), (["--drive-state"], "--pages is required"), (["--drive-state", "1"], "usage:"),
       (["--pages", "a", "--drive-state", "--drive-state"], "given twice"), (["--pages", "a", "--cockpit-report"], "needs a value"),
       (["--pages", "a", "--cockpit-report", ""], "is empty"),
       (["--pages", "a", "--databroker", "192.0.2.1:55555"], "loopback"), (["--pages", "a", "--databroker", "localhost:55555"], "loopback"),
       (["--pages", "a", "--bind", "192.0.2.1"], "go together"), (["--pages", "a", "--client", "192.0.2.1"], "go together"),
       (["--pages", "a", "--pi4", "192.0.2.4"], "--pi4 needs --bind"), (["--pages", "a", "--pi4-echo", "0.0.0.0"], "every interface"),
       (["--pages", "a", "--pi4-echo", "127.0.0.2"], "loopback"),
       (["--pages", "a", "--pi4", "192.0.2.4", "--pi4-echo", "192.0.2.4"], "do not go together"),
       (["--pages", "a", "--bind", "0.0.0.0"], "every interface"), (["--pages", "a", "--bind", "255.255.255.255"], "multicast"),
       (["--pages", "a", "--bind", str(ipaddress.IPv4Address(0x08080808))], "public"), (["--pages", "a", "--bind", "::1"], "not an IPv4"),
       (["--pages", "a", "--bind", "127.0.0.1"], "always served"), (["--pages", "a", "--client", "0.0.0.0"], "every interface"),
       (["--pages", "a", "--bind", "192.0.2.1"] + ["--client", "192.0.2.9"] * 5, "more than 4")]


@pytest.mark.parametrize("args,why", BAD)
def test_a_bad_command_line_is_refused(cpp, args, why):
    p = subprocess.run([cpp["sdv-display-egress"], *args], capture_output=True, text=True, timeout=20, env=ENV)
    assert p.returncode == 2 and why in p.stderr
    assert not any(a in p.stderr for a in args if a[:1].isdigit() and "." in a and a != "0")


def test_pages_that_are_not_there_stop_it(cpp, tmp_path):
    p = subprocess.run([cpp["sdv-display-egress"], "--pages", str(tmp_path)], capture_output=True, text=True, timeout=20, env=ENV)
    assert p.returncode == 1 and "static/index.html" in p.stderr


# ============================================================ the switch, in network namespaces

# Run as root of a user namespace: this namespace is the Orin, with `sw0` on the switch and `wan0` towards an uplink. The
# peers are the namespaces `switch` and `outside`, each held by a sleeping process. /sys is mounted again, since the host's shows the
# host's interfaces.
WORLD = r'''
import json, subprocess, sys, time
def sh(*a): subprocess.run(a, check=True, capture_output=True)
def ns():
    p = subprocess.Popen(["unshare", "-n", "sleep", "600"])
    def net(pid): return subprocess.run(["readlink", "/proc/%s/ns/net" % pid], capture_output=True).stdout
    while net(p.pid) == net("self"):
        time.sleep(0.01)
    return p
def inside(p, *a): return ["nsenter", "-n", "-t", str(p.pid), *a]
cfg = json.loads(sys.argv[1])
sh("mount", "-t", "sysfs", "sysfs", "/sys")
sh("ip", "link", "set", "lo", "up")
peers = {n: ns() for n in ("switch", "outside")}
try:
    for name, peer, mine, theirs in (("sw0", "switch", "192.0.2.1/24", ["192.0.2.10/24", "192.0.2.11/24"]),
                                     ("wan0", "outside", "198.51.100.1/24", ["198.51.100.9/24"])):
        sh("ip", "link", "add", name, "type", "veth", "peer", "name", "far")
        sh("ip", "link", "set", "far", "netns", str(peers[peer].pid))
        sh("ip", "addr", "add", mine, "dev", name)
        sh("ip", "link", "set", name, "up")
        for a in theirs: sh(*inside(peers[peer], "ip", "addr", "add", a, "dev", "far"))
        sh(*inside(peers[peer], "ip", "link", "set", "far", "up"))
    sh(*inside(peers["outside"], "ip", "route", "add", "192.0.2.0/24", "via", "198.51.100.1"))
    sh("ip", "route", "add", "default", "via", "198.51.100.9")
    for a in cfg.get("setup", []): sh(*a)
    e = subprocess.Popen(cfg["egress"], stderr=subprocess.PIPE, text=True)
    out = {"first": e.stderr.readline(), "got": []}
    if "ready" in out["first"]:
        for where, source, addr in cfg["asks"]:
            code = ("import http.client,json,sys\n"
                    "try:\n c=http.client.HTTPConnection(%r,8080,timeout=2,source_address=(%r,0))\n"
                    " c.request('GET','/'); print(c.getresponse().status)\n"
                    "except OSError as x: print(type(x).__name__)\nexcept http.client.HTTPException as x: print(type(x).__name__)\n") % (addr, source)
            cmd = [sys.executable, "-I", "-c", code]
            out["got"].append(subprocess.run(cmd if where == "orin" else inside(peers[where], *cmd), capture_output=True, text=True).stdout.strip())
        e.terminate()
    out["code"] = e.wait(timeout=20)
    print(json.dumps(out))
finally:
    for p in peers.values(): p.kill()
'''


@pytest.fixture(scope="module")
def world(cpp, tmp_path_factory):
    probe = subprocess.run(["unshare", "-rUnm", "sh", "-c",
                            "mount -t sysfs sysfs /sys && ip link add v0 type veth peer name v1 && unshare -n true"], capture_output=True, env=ENV)
    if probe.returncode != 0:
        skip_or_fail("no unprivileged network namespaces on this host")
    script = tmp_path_factory.mktemp("world") / "world.py"
    script.write_text(WORLD, encoding="utf-8")

    def run(asks=(), setup=(), args=("--bind", "192.0.2.1", "--client", "192.0.2.10")):
        cfg = {"egress": [cpp["sdv-display-egress"], "--pages", str(DISPLAY), "--databroker", "127.0.0.1:1", *args],
               "asks": list(asks), "setup": list(setup)}
        p = subprocess.run(["unshare", "-rUnm", "--kill-child", sys.executable, "-I", str(script), json.dumps(cfg)], capture_output=True,
                           text=True, timeout=120, env=ENV)
        assert p.returncode == 0, p.stderr
        return json.loads(p.stdout)
    return run


def test_only_the_named_laptop_on_the_switch_is_answered(world):
    got = world([("switch", "192.0.2.10", "192.0.2.1"),       # the laptop
                 ("switch", "192.0.2.11", "192.0.2.1"),       # another address on the switch
                 ("outside", "198.51.100.9", "192.0.2.1"),    # the switch's address, asked from the uplink
                 ("outside", "198.51.100.9", "198.51.100.1"),  # the uplink's own address
                 ("orin", "127.0.0.1", "127.0.0.1")])
    assert "ready on loopback and on the switch" in got["first"] and got["code"] == 0
    laptop, other, through, uplink, loopback = got["got"]
    assert laptop == loopback == "200"
    assert other in ("RemoteDisconnected", "ConnectionResetError")
    assert through in ("ConnectionRefusedError", "TimeoutError") and uplink == "ConnectionRefusedError"


def test_the_uplink_is_kept_out_even_when_it_is_the_named_laptop(world):
    """The laptop's address used behind the uplink: the request comes in on another interface and is not taken."""
    got = world([("outside", "192.0.2.10", "192.0.2.1")], setup=[["ip", "route", "add", "192.0.2.10/32", "via", "198.51.100.9", "table", "77"],
                                                                ["sysctl", "-q", "-w", "net.ipv4.conf.all.rp_filter=0"]])
    assert "ready" in got["first"] and got["got"][0] != "200"


@pytest.mark.parametrize("setup,args,why", [
    ([], ("--bind", "192.0.2.1", "--client", "203.0.113.5"), "not on a wired link"),                      # behind the uplink's gateway
    ([], ("--bind", "198.51.100.1", "--client", "198.51.100.9"), "has a default route"),
    ([], ("--bind", "198.51.100.1", "--client", "192.0.2.10"), "is not on the interface"),
    ([], ("--bind", "192.0.2.1", "--client", "192.0.2.10", "--client", "198.51.100.9"), "not on one interface"),
    ([], ("--bind", "192.0.2.1", "--client", "192.0.2.10", "--pi4", "198.51.100.9"), "not on one interface"),
    ([["ip", "route", "add", "default", "dev", "sw0", "table", "9"]], ("--bind", "192.0.2.1", "--client", "192.0.2.10"), "has a default route"),
    ([["ip", "link", "set", "sw0", "down"]], ("--bind", "192.0.2.1", "--client", "192.0.2.10"), "wired link"),
])
def test_it_does_not_start_on_a_link_that_is_not_the_switchs(world, setup, args, why):
    got = world(setup=setup, args=args)
    assert got["code"] == 1 and why in got["first"]
    assert "192.0.2" not in got["first"] and "198.51" not in got["first"]
