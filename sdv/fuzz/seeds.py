#!/usr/bin/env python3
"""seeds.py -- the fuzz targets' first inputs, made of the tests' fixtures and of a few hand-made cases (sdv/fuzz).

    python3 sdv/fuzz/seeds.py OUT_DIR

writes OUT_DIR/<target>/<name>, one file an input, in the form each target's header gives. Standard library only. The
databroker's answers of fz_kuksa are written by hand in protobuf's wire form.
"""
from __future__ import annotations

import base64
import copy
import hashlib
import hmac
import importlib.util
import json
import re
import struct
import sys
import zlib
from pathlib import Path
from typing import Any, Dict, Iterator, List, Sequence, Tuple

REPO = Path(__file__).resolve().parents[2]
FIXTURES = REPO / "tests" / "fixtures"
HEADER = {"bridge_mode": "broker", "profile_id": 1, "profile_source": "scenario", "age_max_ms": 250,
          "source_vehicle": {"name": "car", "wheelbase_mm": 2700}}
INT64_MIN, INT64_MAX = -(1 << 63), (1 << 63) - 1
STAMPS = (0, 1, -1, 1700000000, INT64_MAX // 10**9 + 1, INT64_MIN // 10**9 - 1, INT64_MAX, INT64_MIN)


def vectors(name: str) -> List[bytes]:
    """Every byte string of 16 or more in one of the cluster's vector files."""
    text = (FIXTURES / "cluster" / name).read_text(encoding="ascii")
    return sorted({bytes.fromhex(h) for h in re.findall(r"(?<![0-9a-f])(?:[0-9a-f]{2}){16,}(?![0-9a-f])", text)})


def cluster() -> Iterator[Tuple[str, bytes]]:
    for kind, name in ((0, "feed-v1-vectors.txt"), (0, "qcf2-vectors.txt"), (1, "qcb1-vectors.txt"), (2, "qcs1-vectors.txt"),
                       (4, "qcq1-vectors.txt")):
        items = vectors(name)
        records = [struct.pack("<BHH", kind, 20, len(b)) + b for b in items]
        for i, r in enumerate(records):
            yield "%s-%d" % (name[:4], i), r
        for i in range(0, len(records), 12):                     # runs of them, so that order and age rules are met
            yield "%s-run-%d" % (name[:4], i), b"".join(records[i:i + 12])
    for i, b in enumerate(vectors("qcs1-vectors.txt")):
        shm = struct.pack("<Q", 2 * i + 2) + b"\0" * 56 + b
        yield "shm-%d" % i, struct.pack("<BHH", 3, 20, len(shm)) + shm


def draw() -> Iterator[Tuple[str, bytes]]:
    for i, b in enumerate(vectors("qcf2-vectors.txt")):
        yield "feed-%d" % i, b"\x0a" + struct.pack("<BH", 0x40, 20) + b
    for i, b in enumerate(vectors("qcb1-vectors.txt")):
        yield "backup-%d" % i, b"\x0a" + struct.pack("<BH", 0x41, 20) + b
    for how in (0, 1, 5, 9, 0x81, 0x89):                                             # the last two in the opening
        for fill in (0, 1, 0x7F, 0x80, 0xFF):
            yield "bytes-%d-%d" % (how, fill), bytes([how]) + bytes([fill]) * 600


def scene() -> Iterator[Tuple[str, bytes]]:
    readme = (REPO / "sdv" / "cpp" / "scene" / "README.md").read_text(encoding="utf-8")
    lines = [ln.strip() for ln in readme.splitlines() if ln.strip().startswith('{"t":')]
    recordings = ["\n".join(lines) + "\n", "\n".join(reversed(lines)) + "\n"]
    recordings += [ln + "\n" for ln in lines]
    packs = vectors("qcm1-vectors.txt")
    for i, p in enumerate(packs):
        yield "pack-%d" % i, struct.pack("<I", len(p)) + p + recordings[0].encode()
    big = max(packs, key=len)
    for i, r in enumerate(recordings):
        yield "recording-%d" % i, struct.pack("<I", len(big)) + big + r.encode()


def senders() -> Iterator[Tuple[str, bytes]]:
    for i in range(6):
        yield "feed-%d" % i, b"\0" + bytes([i, 0, 0, 0x80, 0x3F, 1, 0, 0, 0, 1]) * 20
    yield "frames", b"\1" + b"\x0d" + struct.pack("<8siiI", bytes(range(8)), 0, 0, 20000000) * 4
    for i, a in enumerate(STAMPS):
        for k, b in enumerate(STAMPS):
            yield "stamps-%d-%d" % (i, k), b"\2" + b"".join(struct.pack("<dqidqi", 10.0, s, 999999999, 5.0, t, -1) for s, t in ((a, b), (b, a)))
    body = {"format": 1, "odo_mm": 1234567, "seq": 7, "trip_mm": 89}
    digest = hashlib.sha256(json.dumps(body, separators=(",", ":")).encode()).hexdigest()
    yield "record", b"\3" + json.dumps(dict(body, sha256=digest), sort_keys=True, separators=(",", ":")).encode() + b"\n"


def ota() -> Iterator[Tuple[str, bytes]]:
    for f in sorted((FIXTURES / "ota" / "release").glob("statement*.json")):
        raw = f.read_bytes()
        yield f.stem, b"\0" + raw
        canonical = json.dumps(json.loads(raw), sort_keys=True, separators=(",", ":")).encode()
        yield f.stem + "-canonical", b"\0" + canonical
        yield f.stem + "-handover", b"\2" + b"sdv-ota-pi5-handover/1 %d 64 %s\n" % (
            len(canonical), hashlib.sha256(canonical).hexdigest().encode()) + canonical + b"s" * 64
    yield "statement-informed", b"\0" + informed()
    source = (REPO / "sdv" / "ota" / "pi5" / "sdv_ota_verify.c").read_text(encoding="utf-8")
    form = re.search(r'#define FORMAT "([^"]+)"', source)
    lines = [form.group(1) if form else "", "fingerprint example/car/car:17/AB1.1/7:userdebug/test-keys", "vhal 0x11600207",
             "vhal 0x21400400", "file " + "a" * 64 + " apply.sh", "file " + "b" * 64 + " run.sh", "run run.sh"]
    yield "list", b"\1" + ("\n".join(lines) + "\n").encode()
    for i in range(len(lines)):
        yield "list-less-%d" % i, b"\1" + ("\n".join(lines[:i] + lines[i + 1:]) + "\n").encode()


def tools() -> Iterator[Tuple[str, bytes]]:
    cid = "0123456789ab" * 5
    cases: Dict[int, Sequence[str]] = {
        0: ["203.0.113.5:5555", "[2001:db8::5]:5555", "3,5", "0,3", "/data/sdv/a.b", "emulator-5554"],
        1: ['[{"dst":"192.0.2.2","dev":"eth0","prefsrc":"192.0.2.1","flags":[]}]', "[]", "{}",
            '[{"dst":"192.0.2.2","gateway":"192.0.2.9","dev":"lo"}]'],
        2: [cid + " sdv-aaos-adb running\n", cid + " sdv-aaos-adb exited\nx y z\n", "\n"],
        3: ["  sl  local_address rem_address   st\n   0: 0100007F:15B3 00000000:0000 0A 00000000:00000000\n"
            "   1: 00000000000000000000000001000000:15B3 00000000000000000000000000000000:0000 0A\n"],
        4: ["Broadcast completed: result=1, data=\"ok\"\n", "Broadcast completed: result=-1\n", "result=99999999999999999999\n"],
        5: ['{"version":1,"link":"up","stamp":1}', "{}", "[]"],
        6: ["36 35 98:0 /mnt1 /mnt\\0402 rw,noatime master:1 - ext3 /dev/root rw\n36 35 98:0 / / rw - x y z\n"],
        7: ['{"format":1,"steps":[{"at_ns":5,"call":"inject","mode":"nan","frames":3},{"at_ns":9223372036854775807,"call":"end"}]}',
            '{"format":1,"steps":[{"at_ns":1e300,"call":"pause_tick"}]}'],
        8: ["1.5", "-inf", "nan", " 1e400 ", "\u3000a\x85b\udcff".encode("utf-8", "surrogateescape").decode("latin-1")]}
    for how, texts in cases.items():
        for i, t in enumerate(texts):
            yield "%d-%d" % (how, i), bytes([how]) + t.encode("utf-8")


def bridge() -> Iterator[Tuple[str, bytes]]:
    demo = dict(HEADER, demo_odd_window={"profile_id": 2, "start_s": 0, "duration_s": 10})
    far = b"".join(struct.pack("<Bqi", 33, s, 999999999) + b"\3" + struct.pack("<d", 5.0) + b"\1" + struct.pack("<II", 1000, 1000)
                   for s in STAMPS)
    near = b"".join(struct.pack("<Bqi", k, i, 5) + b"\3" + struct.pack("<d", 5.0)
                    for i, k in enumerate((0, 66, 129, 192)))                    # kind % 3 == 0 is a batch, kind / 64 its slot
    steps = near + b"\1" + struct.pack("<II", 100000000, 100000000) + b"\2\0" + b"\1" + struct.pack("<II", 100000000, 100000000) + b"\x42\x1a"
    late = dict(HEADER, demo_odd_window={"profile_id": 2, "start_s": 1e300, "duration_s": 10})
    long = dict(HEADER, demo_odd_window={"profile_id": 2, "start_s": 0, "duration_s": 1 << 61})
    for i, h in enumerate((HEADER, demo, dict(HEADER, profile_id=9), late, long)):
        raw = json.dumps(h).encode()
        for k, s in enumerate((steps, far, near + far + steps)):
            for port in (b"\0", b"\1"):
                yield "%d-%d-%d" % (i, k, port[0]), struct.pack("<H", len(raw)) + raw + port + s
    raw = json.dumps(HEADER).encode()
    for i, gear in enumerate((b"\0", b"\1\1", b"\2" + struct.pack("<q", 200), b"\3" + struct.pack("<d", 1.5), b"\4" + b"D" * 8)):
        batch = b"".join(struct.pack("<Bqi", 12, k, 5) + b"\3" + struct.pack("<d", 5.0) + gear for k in range(2))
        yield "gear-%d" % i, struct.pack("<H", len(raw)) + raw + b"\0" + near + batch + steps


def python_file(path: Path) -> Any:
    """A Python file as a module, by its path; no bytecode is written beside it."""
    spec = importlib.util.spec_from_file_location("seed_" + path.stem, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    saved, sys.dont_write_bytecode = sys.dont_write_bytecode, True
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.dont_write_bytecode = saved
    return mod


def ctl_module() -> Dict[str, Any]:
    """The kind 2 contract's "module" object, as sdv/ctlcpp/contract_json.py makes it of the tests' vss_ctl.py."""
    made: Dict[str, Any] = python_file(REPO / "sdv" / "ctlcpp" / "contract_json.py").module_dict(
        python_file(FIXTURES / "ctl-py" / "vss_ctl.py"))
    return made


def texts() -> Iterator[Tuple[str, bytes]]:
    for i, t in enumerate(('{"a":[1,2.5,-0.0,1e308,"\\ud83d\\ude00"],"b":null}', "[" * 40 + "]" * 40, '"\\u0000"', "[1E400]", "-9223372036854775808",
                           "18446744073709551616", '{"a":1,"a":2}', "NaN", json.dumps(HEADER))):
        yield "text-%d" % i, t.encode()
    for f in sorted((FIXTURES / "ota" / "release").glob("*.json")):
        yield f.stem, f.read_bytes()
    if not (REPO / "sdv" / "ctlcpp").is_dir():           # its reader is not built either
        return
    good = ctl_module()
    row = min(good["PROFILES"])
    changed = {name: copy.deepcopy(good) for name in ("contract", "contract-no-row", "contract-float", "contract-uid")}
    del changed["contract-no-row"]["PROFILES"][row]
    changed["contract-float"]["PROFILES"][row]["l_mm"] = float(good["PROFILES"][row]["l_mm"])
    changed["contract-uid"]["SLOT_UIDS"][0] = 1 << 32
    for name, module in changed.items():
        yield name, json.dumps(module).encode()


def varint(n: int) -> bytes:
    n &= (1 << 64) - 1
    out = bytearray()
    while n > 0x7F:
        out.append(n & 0x7F | 0x80)
        n >>= 7
    return bytes(out) + bytes([n])


def field(number: int, body: bytes) -> bytes:
    return varint(number << 3 | 2) + varint(len(body)) + body


def kuksa() -> Iterator[Tuple[str, bytes]]:
    values = (b"\x0a\1a", b"\x10\1", b"\x18\5", b"\x5d\0\0\x80\x3f", b"\x61" + struct.pack("<d", 1.5), b"")
    for i, s in enumerate(STAMPS):
        for k, v in enumerate(values):
            point = field(1, b"\x08" + varint(s) + b"\x10" + varint(999999999)) + field(2, v)
            yield "%d-%d" % (i, k), field(1, field(1, b"Vehicle.Speed") + field(2, point))


def display() -> Iterator[Tuple[str, bytes]]:
    host = "Host: 127.0.0.1:8088\r\n"
    heads = ["GET / HTTP/1.1\r\n" + host, "HEAD /telemetry?x=1 HTTP/1.0\r\n" + host, "GET /none HTTP/1.1\r\n" + host + "Accept: */*\r\n",
             "POST / HTTP/1.1\r\n" + host, "GET / HTTP/1.1\r\n" + host + host, "GET / HTTP/1.1\r\n" + host + " folded\r\n", "GET  HTTP/1.1\r\n", "",
             "GET * HTTP/1.1\r\nhOST:\t127.0.0.1:8088 \r\n"]
    for i, h in enumerate(heads):
        yield "head-%d" % i, b"\0" + h.encode() + b"\r\n"
    now = 1700000000.0
    record = {"schema_version": 2, "seq": 1, "source": "orin:databroker", "timestamp": now, "speed_kmh": 50.5, "gear": "D", "mode": "takeover",
              "sampled_at": {"speed_kmh": now, "mode": now - 1}, "origin": {"speed_kmh": "vss:Vehicle.Speed"}, "heartbeat": {"orin": now, "x": 1}}
    later = dict(record, seq=2, timestamp=now + 0.5, mode="manual", hazard="on", estop="engaged", steering_deg=-90, battery_pct=1e300)
    texts_ = [json.dumps(r) for r in (record, record, later, dict(record, timestamp=1e300), dict(record, seq=1 << 53))]
    texts_ += ["NaN", '{"a":1,"a":2}', "[[[[[]]]]]"]
    steps = [struct.pack("<HHH", 700, 700, len(t)) + t.encode() for t in texts_]
    yield "records", b"\1" + b"".join(steps)
    for i, step in enumerate(steps):
        yield "record-%d" % i, b"\1" + step
    kinds = (7, 3, 7, 8, 2, 5, 5)                                       # record.hpp's points: float, int32, float, double, bool, uint32, uint32
    for i, stamp in enumerate(STAMPS):
        # the last is finite in radians only
        for raw in (struct.pack("<q", 2), b"\xff" * 8) + tuple(struct.pack("<d", v) for v in (5.0, float("inf"), 1e307)):
            point = b"".join(struct.pack("<B8sBqi", k, raw, 1, stamp, 999999999) for k in kinds) + struct.pack("<H", 100)
            yield "points-%d-%s" % (i, raw.hex()), b"\2" + point * 3
    for i, t in enumerate(('{"cockpit_link":"up"}', '{"cockpit_link":"down"}', '{"cockpit_link":["up"]}', "[]", "")):
        yield "report-%d" % i, b"\3" + t.encode()


def client() -> Iterator[Tuple[str, bytes]]:
    def control(op: int = 0) -> bytes:
        return bytes([op]) + struct.pack("<ff", 5.0, 0.1)
    later = b"\1" + struct.pack("<I", 600000000)                          # past the reply's and the connect's time
    full = b"\6" + struct.pack("<qff", 0, 5.0, 0.1) + struct.pack("<fI", 5.0, 1000)       # op 6 is a Control too
    steps = {"accept": control() + b"\2" + control() + b"\2", "reject": control() + b"\x44\x0c",
             "in-two": control() + b"\x20\x1e", "cut": control() + b"\x38\x1e" + later + control(),
             "changed": control() + b"\x80\x03\x07", "stray": control() + b"\2" + b"\3\x04abcd" + control(),
             "closed": control() + b"\4" + control() + control(), "refused": b"\x41" + bytes(4) + b"\x47" + control() + later * 5,
             "odometry": bytes([0x42]) + full[1:] + b"\2", "late": control() + later + b"\2"}
    for name, s in steps.items():
        for how in range(4):
            yield "%s-%d" % (name, how), bytes([how]) + s


def http() -> Iterator[Tuple[str, bytes]]:
    whole = b"GET /telemetry HTTP/1.1\r\nHost: 127.0.0.1:8088\r\n"
    long = whole + b"X: " + b"x" * (8192 - len(whole) - 7) + b"\r\n\r\n"     # one of the most bytes a head may have
    for i, t in enumerate((whole + b"\r\n", whole + b"\r\n" + whole + b"\r\n", whole, b"\r\n\r\n", long, b"y" + long, long[:-1] + b"xx", b"",
                           whole.replace(b"/telemetry", b"/") + b"\r\n", b"HEAD / HTTP/1.0\r\nHost: 127.0.0.1:8088\r\n\r\n")):
        for step in (0, 1, 255):
            yield "%d-%d" % (i, step), bytes([step]) + t


def apps() -> Iterator[Tuple[str, bytes]]:
    config = json.dumps({"app": "overspeed-warning", "app_version": "1.0.0", "limit_kmh": 50, "margin_kmh": 3}).encode()
    for i, stamp in enumerate(STAMPS):
        read = struct.pack("<IfBqi", 300000000, 60.0, 1, stamp, 0)
        yield "speed-%d" % i, b"\0" + bytes([len(config)]) + config + read * 3 + read.replace(struct.pack("<f", 60.0), struct.pack("<f", 45.0))
        for k, text in enumerate((b"Broadcast completed: result=1\n", b"Broadcast completed: result=9999999999",
                                  b"  sl local rem st\n 0: 0100007F:1F90 0100007F:22B3 01 0\n")):
            yield "push-%d-%d" % (i, k), b"\1" + struct.pack("<H", len(text)) + text + b"\1\x17\x32" + struct.pack("<qi", stamp, 0)
    lines = [{"t": 100, "type": "heartbeat"}, {"t": 100, "type": "mode", "mode": 2, "control": True, "transition": False},
             {"t": 110, "type": "mrm", "state": 1}, {"t": 120, "type": "control", "report": 1}, {"t": 200, "type": "heartbeat"},
             {"t": 210, "type": "mrm", "state": 2}, {"t": 1 << 42, "type": "heartbeat"}, {"t": 5, "type": "end"}]
    yield "lines", b"\2" + b"\n".join(json.dumps(x).encode() for x in lines)


def parts(*records: Tuple[int, bytes]) -> bytes:
    return b"".join(struct.pack("<BH", kind, len(b)) + b for kind, b in records)


NINES = "9" * 400                                                       # an integer that no float holds
DEEP = '{"a":' * 1100 + "1" + "}" * 1100                                 # deeper than Python's own calls go


def py_config() -> Iterator[Tuple[str, bytes]]:
    stamps = {"rate_hz": {"timestamp": 1700000000}, "0x1140050e": {"timestamp": 1700000000}, "0x15600503:0x1": {"timestamp": 1700000001}}
    desired = {"rate_hz": 10, "paths": ["Vehicle.Speed", "Vehicle", 1, {}], "image_id": "sha256:" + "a" * 64, "scenario": "town10-1",
               "0x1140050e": 48, "0x15600503:0x1": 21, "0x11400605": 1, "x": None}
    whole = {"state": {"desired": desired, "reported": {"0x1140050e": 49, "0x15600503:0x1": 20.5, "cockpit_link": "up"}},
             "metadata": {"desired": stamps, "reported": stamps}, "version": 7, "timestamp": 1700000002}
    delta = {"version": 8, "timestamp": 1700000003, "state": desired, "metadata": stamps}
    documents = [json.dumps(d) for d in (whole, delta, {"code": 404}, dict(whole, version=-1, timestamp=1 << 70))]
    documents += [json.dumps(delta).replace("21", NINES), json.dumps(whole).replace("20.5", "1e999"), DEEP]
    for i, d in enumerate(documents):
        yield "document-%d" % i, parts((0, d.encode()), (1, d.encode()))
    yield "both", parts((0, documents[0].encode()), (1, documents[1].encode()), (0, documents[3].encode()))


def py_files() -> Iterator[Tuple[str, bytes]]:
    image = "sha256:" + "b" * 64
    entry = {"desired": 48, "desired_ts": 5, "reported_ts": 4, "reported": 49, "made": -4000}
    files: Dict[int, Sequence[str]] = {
        0: ['{"0x1140050e":49,"0x15600503:0x1":20.5,"0x11200604":true,"cockpit_link":"up"}', '{"0x15600503:0x1":%s}' % NINES,
            '{"0x15600503:0x1":1e999}'],
        1: ['{"version":1,"keys":{"0x1140050e":{"desired_ts":5,"outcome":"applied"}}}', '{"version":1,"keys":{"0x11400605":{}}}'],
        2: [json.dumps({"version": 3, "boot": "01234567-89ab-cdef-0123-456789abcdef", "connection": 1, "shadow_version": 7, "timestamp": 9,
                        "keys": {"0x1140050e": entry}}),
            json.dumps({"version": 1, "connection": 1, "shadow_version": 7, "timestamp": 1 << 63, "keys": {}})],
        3: [json.dumps({"image_id": image, "scenario": None, "result": "applied"}), json.dumps({"image_id": None, "scenario": [], "result": {}})],
        4: [json.dumps({"image_id": image, "result": "applied"})]}
    for how, texts_ in files.items():
        for i, t in enumerate(texts_):
            yield "%d-%d" % (how, i), bytes([how]) + t.encode()
        yield "%d-deep" % how, bytes([how]) + b"[" * 1000
    line = ("1-0: VehiclePropValue{timestamp: 1, areaId: %d, prop: %d, status: %s, value: RawPropValues{int32Values: [%s], floatValues: [%s], "
            "int64Values: [], byteValues: [], stringValue: }}")
    replies = [line % (1, 0x15600503, "AVAILABLE", "", "20.500000"), line % (0, 0x1140050E, "AVAILABLE", "49", ""),
               line % (0, 0x11200604, "AVAILABLE", "1", ""),
               line % (4, 0x15600503, "AVAILABLE", "", "99999999999999999999.0"), line % (0, 0x11400600, "ERROR", "35", ""), "VehiclePropValue{"]
    for i, r in enumerate(replies + ["\n".join(replies)]):
        yield "get-%d" % i, b"\5" + r.encode()


def py_cloud() -> Iterator[Tuple[str, bytes]]:
    for name in ("breaker-event-alarm-direct.json", "breaker-event-alarm-sns.json"):
        yield name, b"\0" + (FIXTURES / name).read_bytes()
    deep = json.dumps({"Records": [{"Sns": {"Message": DEEP}}]})
    for i, t in enumerate(('{"manual":"trip"}', '{"manual":"status"}', "[]", '{"Records":[{}]}', deep)):
        yield "event-%d" % i, b"\0" + t.encode()
    now = 1700000000000
    batch = {"v": 1, "paths": ["Vehicle.Speed", "Vehicle.Body.Lights.Hazard.IsSignaling"], "rows": [[now, 5.5, 1], [now + 100, None, 0]]}
    update = {"state": {"reported": {"Vehicle.Speed": 50.5, "Vehicle.Powertrain.Transmission.CurrentGear": 1,
                                     "Vehicle.Chassis.Axle.Row1.SteeringAngle": -3, "nested": {"a": {"b": 1}}}}}
    gone = {"state": {"reported": {"Vehicle.Speed": None, "nested": {"a": {"b": None}}}, "desired": {"rate_hz": 1}}}
    # the topics in the target's order: the config shadow, the vss shadow, a batch
    yield "capture", b"\1" + parts(*[(kind, json.dumps(d).encode()) for kind, d in ((1, update), (0, gone), (2, batch), (1, gone))])
    speed = '{"state":{"reported":{"Vehicle.Speed":%s}}}'
    for i, t in enumerate(('{"state":{"reported":%s}}' % DEEP, speed % "1e999", speed % NINES,
                           json.dumps(batch).replace("5.5", NINES))):
        yield "message-%d" % i, b"\1" + parts((1, t.encode()), (2, t.encode()))
    stamps = {k: {"timestamp": 1700000000} for k in ("Vehicle.Speed", "Vehicle.Powertrain.Transmission.CurrentGear",
                                                     "Vehicle.Chassis.Axle.Row1.SteeringAngle")}
    document = json.dumps(dict(update, metadata={"reported": stamps}, timestamp=1700000000))
    changed = [document.replace(a, b) for a, b in (("1700000000", NINES), ("50.5", NINES), ("50.5", "NaN"))]
    for i, t in enumerate([document] + changed + [DEEP, "[]"]):
        yield "document-%d" % i, b"\2" + t.encode()


def py_release() -> Iterator[Tuple[str, bytes]]:
    for f in sorted((FIXTURES / "ota" / "release").glob("*.json")):
        yield f.stem, (b"\1" if f.stem.startswith("gate") else b"\0") + f.read_bytes()
        yield f.stem + "-canonical", b"\0" + json.dumps(json.loads(f.read_bytes()), sort_keys=True, separators=(",", ":")).encode()
    yield "statement-informed", b"\0" + informed()
    yield "manifest", b"\2" + (FIXTURES / "ota" / "manifest.json").read_bytes()
    for i, t in enumerate(('{"image_id":"sha256:%s","scenario":"town10-1"}' % ("a" * 64), '{"image_id":null,"scenario":null}',
                           '{"image_id":[],"scenario":{}}')):
        yield "spool-%d" % i, b"\3" + t.encode()
    for how, deep in ((0, 1300), (1, 1300), (2, 200000), (3, 80)):         # as deep as each reader's size bound lets a text be
        yield "deep-%d" % how, bytes([how]) + b"[" * deep


def py_sink() -> Iterator[Tuple[str, bytes]]:
    values = [("Vehicle.Speed", 50.5), ("Vehicle.Powertrain.Transmission.CurrentGear", -1), ("Vehicle.Chassis.Axle.Row1.SteeringAngle", 3.25),
              ("Vehicle.Body.Lights.Hazard.IsSignaling", True), ("Vehicle.Speed", None), ("Vehicle.Speed", [1]), ("Vehicle.Other", 1)]
    lines = [json.dumps({"event": "value", "path": p, "value": v, "initial": False, "t": 5.0 + i % 3}) for i, (p, v) in enumerate(values)]
    lines += [json.dumps({"event": e, "code": "UNAVAILABLE", "t": 9}) for e in ("stream-ended", "subscription-error", "stop")] + ["[]", "x"]
    lines += [lines[0].replace("50.5", NINES), lines[0].replace("50.5", "1e999")]
    log = "\n".join(lines).encode()
    props = {"0x1140050e": {"reported": 49, "seq": 3}, "0x15600503:0x1": {"reported": 20.5, "seq": 1}}
    ledger = json.dumps({"version": 1, "boot_id": None, "props": props})
    yield "lines", b"\0" + log
    yield "witness", b"\1" + log
    yield "witness-time", b"\1" + lines[0].replace("5.0", NINES).encode()
    for i, t in enumerate((ledger, ledger.replace("20.5", "1e999"), ledger.replace("3}", NINES + "}"), "{}")):
        yield "ledger-%d" % i, b"\2" + t.encode()
    for how in range(3):
        yield "deep-%d" % how, bytes([how]) + DEEP.encode()


def py_view() -> Iterator[Tuple[str, bytes]]:
    app = "Vehicle.DualVm.AppState.HardBrakeHazard."
    reported = {"Vehicle.Speed": 50.5, "Vehicle.Powertrain.Transmission.CurrentGear": 1, "Vehicle.Body.Lights.Hazard.IsSignaling": True,
                "Vehicle.Chassis.Wheelbase": 2700, app + "App": "hard-brake-hazard", app + "AppVersion": "2.0.0", app + "State": "running",
                "x": "<script>example-literal</script>"}
    at = 1700000000
    vss = json.dumps({"state": {"reported": reported}, "metadata": {"reported": {k: {"timestamp": at - 86400 * i} for i, k in enumerate(reported)}},
                      "timestamp": at + 60})
    config = json.dumps({"state": {"desired": {"image_id": "sha256:" + "a" * 64, "0x15600503:0x1": 21},
                                   "reported": {"scenario": "town10-1", "result": "applied", "0x15600503:0x1": 20.5, "cockpit_link": "up"}},
                         "metadata": {"reported": {"scenario": {"timestamp": at}, "cockpit_link": {"timestamp": at + 86400}}}, "timestamp": at})
    releases = json.dumps({"imageIds": [{"imageTag": "rel-0001", "imageDigest": "sha256:" + "b" * 64}, {"imageTag": "<b>"}, None]})
    t = 1700000000000
    rows = [[t + 1000 * i, speed, 1, i % 2] for i, speed in enumerate((0, 5.5, 50.5, None, 20, 1e300, 0))]
    paths = ["Vehicle.Speed", "Vehicle.Powertrain.Transmission.CurrentGear", "Vehicle.Body.Lights.Hazard.IsSignaling"]
    series = json.dumps({"v": 1, "local": False, "car": 0, "paths": paths, "rows": rows})
    three = [(i, d.encode()) for i, d in enumerate((vss, config, releases))]
    yield "collect", parts(*three)
    yield "series", parts(*three, (3, series.encode()))
    yield "series-local", parts(*three, (3, series.replace("false", "true").encode()), (5, b'{"local": true}'))
    yield "car", parts(*three, (3, series.replace('"car": 0', '"car": 2').encode()), (4, b'{"car": 2}'))
    yield "unfinished", parts(*three, (4, b"{}\n"))
    for i, (kind, text) in enumerate(((0, vss.replace("50.5", NINES)), (0, vss.replace("50.5", "1e999")), (1, config.replace("21", NINES)),
                                      (3, series.replace("50.5", NINES)), (3, series.replace(str(t), NINES)), (0, DEEP))):
        yield "odd-%d" % i, parts(*three, (kind, text.encode()))


def runs(n: int, size: int, whole: Sequence[int]) -> Iterator[Tuple[str, bytes]]:
    """Inputs whose bytes are choices: the first byte from `whole`, then a fixed stream of bytes for each."""
    for first in whole:
        for i in range(n):
            stream = b"".join(hashlib.sha256(b"%d %d %d" % (first, i, k)).digest() for k in range(size // 32 + 1))
            yield "%d-%d" % (first, i), bytes([first]) + stream[:size]


# The third write of a request's first tick fails, and the request ends before the next tick.
LEVEL_LOST = ("04d61a8440ffff2e003e1f73cfa56b1600f9bf561d6021ff1938d41dafe2a32753"
              "bf56f0afe2f0afe2f0afe2ff37a82c011938d41dafe2a3275371f9bf56f0e2f0afe2")


# A takeover request over the backup's picture: its speed stands in for the primary's, which has not held yet.
STANDS_IN = ("ea417aebb23a52f20000d716eb848dca9e72b4442efa04354f32d7149034caa502f35ea5e30f032adbb9e091d53205f37c9675f52f6ee584a634c35fbbdd7578"
             "f3300445c598527d55789a84d61448d79440669a4b76b67a19ef8bb11b2160212121212121336be0db87f15f9daedb3d2195aea4ceb9c280b1936d8867079c62"
             "4fa6828353677640970cfed50d456c432460e8acc7ee61fb4e7c7466caf9ac3aa81968b9319b166d26685cdfa0bd6a4bc7514b3f335b83ec4aeb74177909ddda"
             "3e83611d44b58e3a2e754b8e196f7cd73c1e54d1e6a630254c3ab3da0f7d78f75c55be95e0a32369dad24be8d346e54067ef5cd4e301077ffd3db0c484d259aa"
             "95109e03a1cd928f9e4b3364c12e6e0338b50d44087600")


def feed() -> Iterator[Tuple[str, bytes]]:
    yield "stands-in", bytes.fromhex(STANDS_IN)
    yield from runs(6, 3000, (0, 1, 2))


def drive() -> Iterator[Tuple[str, bytes]]:
    yield from runs(20, 600, (0, 1, 4, 5, 3))
    yield "level-lost", bytes.fromhex(LEVEL_LOST)
    # a heartbeat, AUTONOMOUS without control, NORMAL
    lines: Tuple[Tuple[int, int, int], ...] = ((0, 0, 0), (0, 4, 17), (0, 6, 1), (100, 0, 0), (100, 0, 0))
    yield "no-control", bytes(5) + bytes([len(lines) - 1]) + b"".join(map(bytes, lines))
    lines = ((0, 0, 0), (0, 3, 1), (0, 4, 32), (0, 6, 2), (100, 5, 16), (100, 0, 0), (100, 3, 1), (100, 0, 0))
    # MANUAL, engaged and a request at once, control off: the request stands; then a new MANUAL
    yield "old-report", bytes(5) + bytes([len(lines) - 1]) + b"".join(map(bytes, lines))


def claim_contract() -> Iterator[Tuple[str, bytes]]:
    yield from runs(12, 400, (0, 2, 3))
    for field in range(1, 10):                           # profile 1's row, one field of it 5: a small whole number
        yield "field-%d" % field, b"\0\1" + bytes(20) + bytes([field, 1, 3, 5])


# a map pack with one byte changed in the part of its head that no hash covers
OPEN_HEAD = ("CC16hJZEKdutm8ocai/SE0T/////kpKSkpKSkpKSkpKSkpKSkpKSkpKSkpKSkpKSkpKSkpKSkpKSkpKSkpKSkpKSkpKSkpKSkv////////////+/vyeeWkqS"
             "kpKSkjxbdhIkeK2Cud9K+NCSkpKSkpKSkpKSkpKSkpKSkgAAAAAA/////////////////////////////////////////////7+/Sg==")


def street() -> Iterator[Tuple[str, bytes]]:
    yield from runs(3, 3000, (0, 16, 8, 14, 15))
    yield "open-head", base64.b64decode(OPEN_HEAD)


INFORMATION = {"kind": "safety", "purpose": "The hazard lights go on earlier", "changes": ["A lower limit", "A new text"], "duration_min": 5,
               "unavailable": ["The hazard function"], "instructions": ["Park the vehicle"], "manual": "Chapter 4", "function": "Hazard lights"}


def informed() -> bytes:
    """The statement of the fixtures with the fields that came with ota-lite 1.2.0, in its canonical form."""
    st = json.loads((FIXTURES / "ota" / "release" / "statement.json").read_bytes())
    st["compat"]["ota_lite_min"] = "1.2.0"
    st.update(information=INFORMATION, rxswin=[{"regulation": "R155", "code": ""}, {"regulation": "R79", "code": "AB 1/2-c_d.e"}])
    return json.dumps(st, sort_keys=True, separators=(",", ":")).encode()


def offer(**parts_: Any) -> bytes:
    record = {"version": 1, "state": "offered", "step": None, "ask": 1700000000, "statement": "sha256:" + "a" * 64, "image_id": "sha256:" + "b" * 64,
              "app": "hard-brake-hazard", "app_version": "2.0.0", "confirm": True, "information": INFORMATION}
    return json.dumps(dict(record, **parts_), sort_keys=True, separators=(",", ":")).encode()


def update() -> Iterator[Tuple[str, bytes]]:
    texts_ = ("a" * 200, "a" * 201, 'a "quoted" \\ text', "a\nstate=applied", "caf\u00e9", " ")
    yield "offer", b"\0" + offer()
    yield "running", b"\0" + offer(state="running", step="health", confirm=False)
    yield "ask", b"\0" + offer(ask=INT64_MAX)
    for i, t in enumerate(texts_):
        for key in ("purpose", "function", "manual"):
            info = dict(INFORMATION, **{key: t})
            yield "text-%s-%d" % (key, i), b"\0" + offer(information=info)
            yield "information-%s-%d" % (key, i), b"\1" + json.dumps(info).encode()
    for name, some in (("most", dict(INFORMATION, changes=["c%d" % i for i in range(4)], unavailable=[], duration_min=600)),
                       ("many", dict(INFORMATION, instructions=["i%d" % i for i in range(5)])),
                       ("least", {k: v for k, v in INFORMATION.items() if k not in ("manual", "function")})):
        yield name, b"\1" + json.dumps(some).encode()
    for how in (*range(0, 256, 4), 1, 2, 3):
        yield "answer-%d" % how, struct.pack("<BBq", 2, how, 1700000001) + b"yes" * (how >> 3 & 1)
    yield "answer-after-another", struct.pack("<BBqB", 2, 0, 0, 23) + b"Broadcast completed: 0\n" + b"Broadcast completed: 1\n"


def py_wish() -> Iterator[Tuple[str, bytes]]:
    def shadow(state: Dict[str, Any], at: int, version: Any = 7, key: str = "desired") -> bytes:
        return json.dumps({"state": {key: state}, "metadata": {key: {k: {"timestamp": at} for k in state}}, "version": version,
                           "timestamp": at}).encode()

    def change(state: Dict[str, Any], at: int, version: Any = 8) -> bytes:
        return json.dumps({"state": state, "metadata": {k: {"timestamp": at} for k in state}, "version": version, "timestamp": at}).encode()

    order = {"rate_hz": 10, "image_id": "sha256:" + "a" * 64, "scenario": "town10-1", "0x1140050e": 48, "0x15600503:0x1": 21}
    other = {"rate_hz": 1, "paths": [], "0x1140050e": 49, "0x15600503:0x1": 17.5, "image_id": "sha256:" + "b" * 64}
    wished, stolen = shadow(order, 1700000000), shadow(other, 1700000009, 1 << 40)
    decided = shadow({"cockpit_decided": {"0x1140050e": 1700000000}, "0x1140050e": 48, "orders": "wish"}, 1700000001, key="reported")
    missing = b'{"code":404,"message":"No shadow exists"}'
    yield "get", parts((0, wished), (1, decided))
    yield "stolen", parts((1, stolen), (0, wished), (3, change(other, 1700000009)), (2, change(other, 1700000010)))
    yield "acknowledged", parts((0, wished), (1, stolen), (6, b""), (2, change(order, 1700000000)), (8, b""), (1, stolen), (0, wished))
    yield "early", parts((2, change(order, 1700000000)), (4, missing), (5, missing), (2, change({"0x1140050e": None}, 5)))
    yield "asked-again", parts((0, wished), (7, b""), (1, stolen), (0, shadow(other, 3)), (5, b'{"code":429}'))
    for i, bad in enumerate((b"", b"[]", b'{"state":[]}', wished.replace(b"48", b"NaN"), wished.replace(b": 21", b": 1" + b"0" * 400),
                             shadow({"a": 1}, 1 << 70, 1 << 70), DEEP.encode())):
        yield "bad-%d" % i, parts((0, bad), (1, decided), (2, bad), (6, b""), (2, bad))


def py_update() -> Iterator[Tuple[str, bytes]]:
    a, b = "sha256:" + "a" * 64, "sha256:" + "1" * 64
    st = base64.b64encode(informed()).decode()
    identity = json.dumps({"version": 1, "images": {b: {"statement": st, "signature": "c2ln"}, a: {"statement": "!", "signature": 1}}})
    kept = {"status": {"image_id": a, "result": "applied"}, "pi5": {"image_id": a, "result": "unreachable"}}
    record = {"version": 1, "mark": "m", "image_id": a, "scenario": "town10-1", "result": "applied",
              "pi5": {"statement": st, "signature": "c2ln", "begun": True}, "looked": {"kind": "release", "sequence": 7}}
    entry = {"name": "app", "app_version": "1.0.0", "ref": "r", "allowed_scenarios": ["town10-1"], "sequence": 7, "kind": "release"}
    release_ = {"version": 3, "admitted": {a: entry}, "spent": {"release": 7, "test": None}, "release": {"sequence": 7, "image_id": a},
                "test": {"sequence": None, "image_id": None}}
    vehicle = {"time": 1699999999, "mono": 99, "boot": "b", "energy_pct": 80, "drive_inhibited": True, "source": "vehicle"}
    end = "file %s /etc/example\nsw-ident-end\n" % ("d" * 64)
    ran = "".join("program %s\n" % ln for ln in ("%s binary - bin/a" % ("d" * 64), "%s script 1.2.1 ota_lite.py" % ("e" * 64),
                                                 "%s changed - b.py" % ("e" * 64), "! binary - c", "")) + "looked /opt/example\n"
    qnx = "part %s qnx-cluster\npart ! cl-super\nset %s whole runs\n" % ("d" * 64, "a" * 16)
    orin = "kernel Linux 6.8 aarch64\nidentity %s\ndocker ok\ncontainer /sdv-ota-app %s %s\ncontainer /other %s -\n" % (
        base64.b64encode(identity.encode()).decode(), a, b, a) + ran + end
    wrong = json.dumps({"version": 1, "images": {a: {"statement": st, "signature": "c2ln"}}})
    kept64, wrong64 = (base64.b64encode(t.encode()).decode() for t in (identity, wrong))
    pi5 = "build %s\nslot s1\nstatement.json %s\nstatement.sig c2ln\nverify ok\n" % ("e" * 64, st) + end
    words: Sequence[Any] = ("yes", "no", "shown", "x", [])
    cases: Dict[int, Sequence[str]] = {
        0: [offer().decode(), offer(ask=True).decode(), "{}"],
        1: [json.dumps({"statement": a, "ask": 7, "answer": w}) for w in words] + [
            '{"statement":"%s","ask":7.0,"answer":"yes"}' % a],
        2: [json.dumps(dict(vehicle, **more)) for more in ({}, {"time": 1700000001}, {"time": True}, {"mono": 101}, {"boot": "c"},
                                                            {"source": "stand-in"}, {"energy_pct": 39},
                                                            {"drive_inhibited": 1})] + [json.dumps(vehicle).replace("80", "NaN"), DEEP,
            json.dumps(vehicle).replace("1699999999", NINES), '{"prevent_driving":true,"time":1699999990}'],
        3: [identity, "[]", '{"version":1,"images":{"a":[]}}'],
        4: [json.dumps(kept), json.dumps(record), json.dumps(release_), json.dumps(dict(record, looked=[])), json.dumps(dict(record, pi5=1)),
            json.dumps({"image_id": a, "name": "n", "app_version": "1", "ref": "r"})],
        5: [orin, orin.replace(a + " " + b, a + " " + a).replace(kept64, wrong64), orin.replace(" ok", " !"), orin.replace("/sdv-ota-app", ""),
            "sw-ident-end\n"],
        6: [pi5, pi5.replace("slot s1", "slot -"), pi5.replace("verify ok", "verify no"), pi5.replace("c2ln", "!"),
            "cockpit %s 0.1 runs\n" % ("f" * 64) + pi5, qnx + end, qnx.replace("whole", "refused") + end]}
    for how, items in cases.items():
        for i, t in enumerate(items):
            yield "%d-%d" % (how, i), bytes([how]) + t.encode()


def dense(v: Any) -> bytes:
    return json.dumps(v, separators=(",", ":")).encode()


def sized(b: bytes) -> bytes:
    return struct.pack("<H", len(b)) + b


def hold() -> Iterator[Tuple[str, bytes]]:
    ask = dense({"to": "vehicle", "ask": "0" * 32, "seen": "1" * 32, "prevent": True})
    reply = dense({"to": "guest", "ask": "0" * 32, "n": 3, "next": "2" * 32, "parked": True, "inhibited": True, "age_ms": 120})
    for name, t in (("ask", ask), ("reply", reply)):
        yield name + "-raw", b"\0" + hmac.new(b"k" * 32, t, hashlib.sha256).hexdigest().encode() + b" " + t
        yield name + "-sealed", b"\1" + t
    lines = [dense({"t": 1000 * k, "speed": 0, "park": True, "brake": True, "held": k > 3}) for k in range(8)]
    lines += [dense({"t": 9000 + 100 * k, "release": k % 2 == 0, "pedal": True}) for k in range(8)]
    yield "lines", b"\2" + b"".join(bytes([0x0F, len(ln)]) + ln for ln in lines)
    # parked for ten seconds, held, and let go by the driver's act; then without a request
    steps = [(0x8F, 100, 0)] * 14 + [(0x8F, 100, 8)] * 3 + [(0x8F, 50, 0x38)] * 10 + [(0x8F, 50, 0)] * 3 + [(0x8D, 50, 0)]
    yield "held", b"\2" + b"".join(map(bytes, steps))
    yield "request", b"\3" + struct.pack("<q", 1800000000 * 10**9) + dense({"prevent_driving": True, "time": 1799999995.5})


def faults() -> Iterator[Tuple[str, bytes]]:
    def record(seq: int, part: str, code: str, kind: str = "fault", n: int = 1, up: int = 5000, board: str = "orin") -> bytes:
        body = '{"v":1,"seq":%d,"t":1800000000000,"up":%d,"boot":"0123abcd","board":"%s","part":"%s","code":"%s","kind":"%s","n":%d' % (
            seq, up, board, part, code, kind, n)
        return ('%s,"crc":"%08x"}' % (body, zlib.crc32(body.encode()))).encode()
    yield "line", b"\0" + record(1, "feeder", "ended")
    said = ("cl-super: scene: signal 11; start 2 in 500 ms", "cl-super: scene: exit 1; down: 5 starts in 60 s",
            "sdv-stack-keeper: feeder: the tries are spent", "qnx-cluster: foreign feed 12 backup 3", "vehicle: connector has ended: exit 1",
            "vehicle: feeder: 5 starts, it stays down", "No auth token provided", '{"event":"feed-refused"}',
            "sdv-stack-keeper: the tokens could not be renewed: x")
    for k, line in enumerate(said):
        yield "cause-%d" % k, b"\1" + line.encode()
    own = b"".join(record(k, "feeder", "ended", up=1000 * k) + b"\n" for k in range(1, 4))
    now = record(4, "databroker", "token-refused", "security", 7, 9000) + b"\n"
    held = b"feeder ended 0123abcd 3 4000\n"
    yield "directory", (b"\2" + struct.pack("<HHH", len(own), len(now), len(held)) + own + now + held +
                        record(1, "cluster", "stays-down", board="pi4") + b"\n")


def accepted() -> Iterator[Tuple[str, bytes]]:
    sha = "ab" * 32
    yield "both", b"\0" + sized(("release 7 %s\ntest 3 %s\n" % (sha, sha)).encode()) + sized(b"a\n") + b"a"
    yield "test", b"\0" + sized(("test 12 %s\n" % sha).encode()) + sized(b"") + b"b"
    run = b"#!/system/bin/sh\necho run\n"
    listed = ("sdv-pi5-payload/1\nfingerprint fingerprint/of\nvhal 0x21400001\nvhal 0x21400002\nfile %s run.sh\nrun run.sh\n" %
              hashlib.sha256(run).hexdigest()).encode()
    for name, more in (("slot", '"not_after":"2027-01-01T00:00:00Z","sequence":5,'), ("slot-plain", ""),
                       ("slot-old", '"not_after":"2026-01-01T00:00:00Z","sequence":2,')):
        statement = '{"companions":["sha256:%s"],%s"statement":"sdv-ota-release/1","test":true}' % (hashlib.sha256(listed).hexdigest(), more)
        for how in (1, 2):                                   # its signature is good, or is not
            yield "%s-%d" % (name, how), (bytes([how]) + sized(statement.encode()) + sized(listed) + sized(run) +
                                          ("test 3 %s\n" % sha).encode())


def misc() -> Iterator[Tuple[str, bytes]]:
    def frame(counter: int, engagement: int, level: int) -> bytes:
        p, c = bytes([0x01, 0x5D, counter, engagement, level]), 0xFFFF
        for x in p:
            c ^= x << 8
            for _ in range(8):
                c = (c << 1 ^ (0x3D65 if c & 0x8000 else 0)) & 0xFFFF
        return p + struct.pack("<H", c)
    for on in (0, 1):
        yield "sign-%d" % on, b"\0QCH1" + bytes([on, 0, 0, 0])
    yield "ends", b"\1HOST_ADDR=127.0.0.1\nPEER_ADDR=127.0.0.2\n"
    head, body = (base64.urlsafe_b64encode(b).rstrip(b"=") for b in (b'{"alg":"RS256"}', b'{"exp":1800000000,"sub":"x"}'))
    yield "token", b"\2" + head + b"." + body + b".c2ln"
    says = [(1 if 2 < k < 9 else 0, 0 if k < 9 else 2) for k in range(12)]
    yield "core-frames", b"\3\0" + b"".join(b"\x70" + frame(k, *say) + b"\xaa" for k, say in enumerate(says))
    yield "core-long", b"\3\0" + b"".join(b"\x74" + frame(k, *say) + b"\xaa" for k, say in enumerate(says))
    yield "core-plain", b"\3\1" + b"".join(bytes([1, *say, 0xAA]) for say in ((0, 0), (1, 0), (1, 0), (2, 2), (0, 0), (9, 9)))


SEEDS = {"fz_hold": hold, "fz_fault": faults, "fz_accepted": accepted, "fz_misc": misc,
         "fz_update": update, "py_wish": py_wish, "py_update": py_update,
         "fz_json": texts, "fz_cluster": cluster, "fz_draw": draw, "fz_scene": scene, "fz_senders": senders, "fz_ota": ota,
         "fz_tools": tools, "fz_bridge": bridge, "fz_kuksa": kuksa, "fz_display": display,
         "fz_client": client, "fz_http": http, "fz_apps": apps,
         "fz_feed": feed,
         "fz_look": lambda: runs(1, 1500, (*range(24), 33, 34, 35, 65, 66, 67, 81, 97)),
         "fz_render": lambda: runs(2, 400, (0, 15, 31, 47, 63, 79, 95, *range(128, 137))),
         "fz_street": street, "fz_ctl": lambda: runs(12, 600, (0, 2, 3)),
         "fz_contract": claim_contract, "fz_drive": drive,
         "fz_gw": lambda: runs(6, 600, (0, 4, 2, 3)),
         "py_config": py_config, "py_files": py_files, "py_cloud": py_cloud, "py_release": py_release, "py_sink": py_sink,
         "py_view": py_view}


def main(argv: Sequence[str]) -> int:
    if len(argv) != 1:
        print("usage: seeds.py OUT_DIR", file=sys.stderr)
        return 2
    for target, make in SEEDS.items():
        d = Path(argv[0]) / target
        d.mkdir(parents=True, exist_ok=True)
        n = 0
        for name, data in make():
            (d / name).write_bytes(data)
            n += 1
        print("%s %d" % (target, n))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
