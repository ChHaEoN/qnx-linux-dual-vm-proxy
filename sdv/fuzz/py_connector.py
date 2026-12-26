#!/usr/bin/env python3
"""py_connector.py -- random runs of the twin connector's loop against a bad cloud and a bad databroker (sdv/fuzz).

    python3 sdv/fuzz/py_connector.py --runs N [--seed S]        N runs, from the first number S on
    python3 sdv/fuzz/py_connector.py --seconds T [--seed S]     as many as fit into T seconds

One run is a list of steps made from one number: messages on every topic the connector reads (a good one, one with a part changed,
one with bytes changed), values of the databroker, lost connections, publishes that fail, and time. The clock is the connector's
ManualClock and the far end its FakeUplink, so a run waits for nothing. What must hold:

    the loop       no step raises
    the wire       at most ten shadow publishes in any closed 300 s; telemetry's gap, count and sizes; only the four topics; every
                   payload is JSON, and no text of a message or of the databroker is in one
    the car        the rate is 1 or 10, the paths are members of the list; what is spooled, the updater reads; what desired.json asks
                   for, the agent would write only when its table allows it
    the log        JSON lines without a topic, a name, a directory or a text of a message
    afterwards     good messages, numbered as the service numbers them, are taken: the settings, the request and the wish arrive,
                   and the document and the batches go again

A run that breaks a rule is made as short as it still breaks it and printed. Standard library only.

Does not demonstrate: the service, the SDK, a real databroker, or that no other input breaks a rule.
"""
from __future__ import annotations

import argparse
import io
import json
import os
import random
import shutil
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Sequence, Tuple

SDV = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
for _part in ("ota", "aaos", "connector"):
    sys.path.insert(0, str(SDV / _part))
import appstate  # noqa: E402
import cockpit  # noqa: E402
import cockpit_rule  # noqa: E402
import cockpit_table  # noqa: E402
import connector  # noqa: E402
import limits  # noqa: E402
import ota_lite  # noqa: E402
import source  # noqa: E402
import topics  # noqa: E402
import uplink  # noqa: E402

THING, RULE = "example-thing", "example_rule"
CANARY = "cANaRy"                                                    # in every text a bad message or the databroker brings
APP = "Vehicle.DualVm.AppState.HardBrakeHazard"
IMAGE, IMAGE_2 = "sha256:" + "ab" * 32, "sha256:" + "cd" * 32
FUEL, TEMP = "0x11400601", "0x15600503:0x1"
REPORT = {"0x1140050e": 0x31, FUEL: 0x42, "0x11200604": True, TEMP: 18.5, "cockpit_link": "up"}
_SIGNALS = {"Vehicle.Speed": ("float", 12.5), "Vehicle.Powertrain.Transmission.CurrentGear": ("int8", 1),
            "Vehicle.Body.Lights.Hazard.IsSignaling": ("boolean", False), "Vehicle.Chassis.Wheelbase": ("uint16", 2700)}
_LEAVES = {"SchemaVersion": ("schema_version", "uint8", 1), "App": ("app", "string", "hard-brake-hazard"),
           "AppVersion": ("app_version", "string", "1.0.0"), "ImageId": ("image_id", "string", IMAGE), "Seq": ("seq", "uint32", 1),
           "State": ("state", "string", "running"), "IsHazardRequested": ("hazard_requested", "boolean", False),
           "ActuateResult": ("actuate_result", "string", "none")}
VALUES: Dict[str, Any] = dict({p: v for p, (_t, v) in _SIGNALS.items()}, **{APP + "." + k: v for k, (_p, _t, v) in _LEAVES.items()})
PATHS = tuple(VALUES)
FROZEN = SimpleNamespace(
    VERSION=1, DIGEST=0, CATALOGUE_SHA256="0" * 64, PATHS=PATHS, APPSTATE_BRANCHES=(APP,), CHANNELS=dict.fromkeys(PATHS, ("S", "T")),
    NODES=dict({p: ("sensor", t, None) for p, (t, _v) in _SIGNALS.items()},
               **{APP + "." + k: ("sensor", t, None) for k, (_p, t, _v) in _LEAVES.items()}),
    APPSTATE_FIELDS={APP + "." + k: p for k, (p, _t, _v) in _LEAVES.items()})
SCHEMA = appstate.load_schema(SDV / "apps" / "hard-brake-hazard" / "appstate.schema.json")
T = topics.Topics(THING, RULE)
T0 = 1_790_000_000
VERSION_MAX = 2 ** 31 - 1            # a number the service could have counted to; a message with one above it is a bad one

Step = Tuple[str, Any, Any]          # what, and its two arguments


def check(rule: bool, what: str) -> None:
    if not rule:
        raise AssertionError(what)


# --- the making of a run ----------------------------------------------------------------------------------------------------

class Raw(str):
    """JSON text put into a message as it stands."""


def dumps(doc: Any) -> str:
    """JSON with Raw parts as they stand; a list of pairs under the key "" is an object with a name in it twice."""
    if isinstance(doc, Raw):
        return str(doc)
    if isinstance(doc, dict):
        return "{%s}" % ",".join("%s:%s" % (json.dumps(k), dumps(v)) for k, v in doc.items())
    if isinstance(doc, list):
        return "[%s]" % ",".join(dumps(v) for v in doc)
    return json.dumps(doc)


def odd(rng: random.Random) -> Any:
    return rng.choice((
        None, True, False, 0, -1, 1, 10, 1.0, 10.0, 0.5, -0.0, 2 ** 31, 2 ** 63 - 1, 2 ** 63, 2 ** 64, -2 ** 63, 10 ** 400, -10 ** 400,
        "", CANARY, "10", "\ud800" + CANARY, "\x00" + CANARY, "../" + CANARY, CANARY * 200, [], {}, [CANARY], {CANARY: CANARY}, [[]], [{}],
        Raw("NaN"), Raw("Infinity"), Raw("-Infinity"), Raw("1e999"), Raw("9" * 4300), Raw("9" * 5000), Raw("[" * 200 + "]" * 200),
        Raw('{"a":' * 900 + "1" + "}" * 900), Raw("[" * 3000 + "]" * 3000), Raw('{"timestamp":1,"timestamp":"%s"}' % CANARY)))


def desired(rng: random.Random) -> Dict[str, Any]:
    all_ = {"rate_hz": rng.choice((1, 10)), "paths": rng.choice((list(PATHS), [PATHS[0], CANARY], [], list(PATHS[4:]), [PATHS[1]] * 3)),
            "image_id": rng.choice((IMAGE, IMAGE_2)), "scenario": rng.choice(("cut-in", "hard-brake")), FUEL: rng.choice((0x41, 0x42, 0x77)),
            TEMP: rng.choice((18.5, 21, 99.5)), "0x11200604": rng.choice((True, False)), "0x11400605": 0x90, CANARY: CANARY}
    return {k: all_[k] for k in rng.sample(sorted(all_), rng.randrange(len(all_) + 1))}


def message(rng: random.Random, topic: str, version: int) -> Dict[str, Any]:
    """A message as the service would send it on `topic`."""
    want, now = desired(rng), T0 + version
    if topic.endswith("/rejected"):
        return {"code": rng.choice((400, 404, 404, 413, 429, 500)), "message": CANARY, "timestamp": now}
    if topic.endswith("/delta"):
        return {"state": want, "metadata": {k: {"timestamp": now} for k in want}, "version": version, "timestamp": now}
    shown = dict(REPORT, rate_hz=1, image_id=IMAGE, scenario=None, result="applied", cockpit_last={FUEL: "expired"})
    return {"state": {"desired": want, "reported": shown}, "version": version, "timestamp": now,
            "metadata": {"desired": {k: {"timestamp": now} for k in want}, "reported": {k: {"timestamp": now - 1} for k in shown}}}


def spoiled(rng: random.Random, doc: Any) -> Any:
    """`doc` with one part, at any depth, changed, removed or added."""
    if not isinstance(doc, dict) or not doc or rng.random() < 0.05:
        return odd(rng)
    doc, key = dict(doc), rng.choice(sorted(doc))
    how = rng.randrange(8)
    if how == 0:
        del doc[key]
    elif how == 1:
        doc[rng.choice((CANARY, "desired", "reported", "state", "version", "__proto__", FUEL, "cockpit_link", "rate_hz"))] = odd(rng)
    else:
        doc[key] = spoiled(rng, doc[key]) if how > 3 else odd(rng)
    return doc


def garbled(rng: random.Random, data: bytes) -> bytes:
    x = bytearray(data)
    for _ in range(rng.randrange(1, 5)):
        i = rng.randrange(len(x) + 1)
        how = rng.randrange(4)
        if how == 0:
            x[i:i + 1] = bytes((rng.randrange(256),))
        elif how == 1:
            del x[i:i + rng.choice((1, 8, 200))]
        elif how == 2:
            x[i:i] = x[:rng.choice((3, 40))]
        else:
            x = x[:i]
    return bytes(x)


def make(number: int) -> List[Step]:
    rng = random.Random(number)
    steps: List[Step] = []
    version = 100          # above the small numbers of odd()
    heard = T.subscribe + (T.config_update + "/accepted", T.vss_update, CANARY)
    sent: List[Tuple[str, bytes]] = []
    for _ in range(rng.choice((3, 12, 40))):
        what = rng.random()
        if what < 0.55:
            topic = rng.choice(heard)
            version += rng.choice((0, 1, 1, 1))
            doc: Any = message(rng, topic, max(0, version - rng.choice((0, 0, 0, 1, 5))))
            how = rng.random()
            for _again in range(0 if how < 0.25 else rng.choice((1, 1, 2, 4))):
                doc = spoiled(rng, doc)
            data = dumps(doc).encode("utf-8", "surrogatepass")
            if how > 0.85:
                data = garbled(rng, data)
            if how > 0.98:
                data = data + b" " * limits.INBOUND_MAX_BYTES
            sent.append((topic, data))
            steps += [("message", topic, data)] * rng.choice((1, 1, 1, 2, 40))
            if rng.random() < 0.2:
                steps.append(("message",) + rng.choice(sent))                 # an old one again
        elif what < 0.75:
            path = rng.choice(PATHS + (CANARY,))
            value = rng.choice((odd(rng), float("nan"), float("inf"), -float("inf"),
                                CANARY.encode(), SimpleNamespace(values=[CANARY]), rng.randrange(300), rng.random(), VALUES.get(path)))
            steps.append(("value", path, value if not isinstance(value, Raw) else str(value)[:9] + CANARY))
        elif what < 0.80:
            steps.append(("resume", None, None))
        elif what < 0.85:
            steps.append(("fails", rng.random() < 0.5, None))
        elif what < 0.88:
            steps.append(("decided", rng.choice(("applied", "expired", "would_apply")), None))
        else:
            steps.append(("time", rng.choice((0.1, 1, 1, 5, 61, 130)), None))
    steps.append(("last", version, rng.random() < 0.5))
    return steps


# --- the playing ------------------------------------------------------------------------------------------------------------

class Run:
    def __init__(self, top: Path) -> None:
        self.dirs = {k: top / (CANARY + k) for k in ("spool", "status", "report", "desired")}
        for d in self.dirs.values():
            shutil.rmtree(d, ignore_errors=True)
            d.mkdir()
        (self.dirs["report"] / cockpit.REPORT_FILE).write_text(json.dumps(REPORT), encoding="ascii")
        self.clock = connector.ManualClock(1000.0, T0 * 1000)
        self.far, self.src, self.out = uplink.FakeUplink(self.clock), source.FakeSource(VALUES), io.StringIO()
        self.fails = False
        self.tries: List[Tuple[float, str, bytes]] = []
        self.far.fail_publish = self._publish
        self.conn = connector.build(self.far, self.src, self.clock, T, FROZEN, SCHEMA, self.dirs["spool"], self.out, status_dir=self.dirs["status"],
                                    cockpit_report_dir=self.dirs["report"], cockpit_desired_dir=self.dirs["desired"])
        self.polled()
        self.conn.start()

    def _publish(self, topic: str, payload: bytes) -> Optional[str]:
        self.tries.append((self.clock.monotonic(), topic, payload))
        return CANARY if self.fails else None

    def polled(self) -> None:
        """The cockpit agent's sign of life: its report's time, on the run's clock."""
        ns = self.clock.wall_ms() * 1_000_000
        os.utime(self.dirs["report"] / cockpit.REPORT_FILE, ns=(ns, ns))

    def wait(self, seconds: float) -> None:
        end = self.clock.monotonic() + seconds
        while self.clock.monotonic() < end - 1e-6:
            self.clock.advance(min(1.0, end - self.clock.monotonic()))
            self.polled()
            self.conn.step()
            self.settings()

    def settings(self) -> None:
        check(type(self.conn.rate_hz) is int and self.conn.rate_hz in limits.RATES_HZ, "a rate outside the two")
        check(tuple(p for p in PATHS if p in self.conn.effective) == self.conn.effective, "a path set wider than the list")

    def wishes(self) -> Tuple[Optional[Any], Optional[str]]:
        """What the agent makes of desired.json, whatever the car's values are."""
        f = self.dirs["desired"] / cockpit.DESIRED_FILE
        if not f.exists():
            return None, "missing"
        doc, why = cockpit_rule.parse_desired(f.read_bytes(), cockpit_rule.APPLY, cockpit.boot_id())
        for entry in cockpit_table.ENTRIES:
            for car in (REPORT.get(entry.key), None if doc is None or entry.key not in doc.keys else doc.keys[entry.key].reported):
                got = cockpit_rule.decide(cockpit_rule.APPLY, True, True, entry, doc, car, cockpit_rule.KeyState(), lambda: False,
                                          lambda: cockpit_rule.STANDS, True, self.clock.boot_ms())
                if got.kind == cockpit_rule.WRITE and got.state.intent is not None:
                    check(entry.settable and cockpit_table.allowed_value(entry, got.state.intent.value), "a value outside the table is written")
        return doc, why

    def one(self, what: str, a: Any, b: Any) -> None:
        if what == "message":
            if not self.far.deliver(a, b):
                self.conn._on_message(a, b)                                      # a topic the connector did not ask for
        elif what == "value":
            self.src.set(a, b)
        elif what == "resume":
            self.far.resume()
        elif what == "fails":
            self.fails = a
        elif what == "decided":
            doc, _why = self.wishes()
            keys = {k: {"desired_ts": w.desired_ts, "outcome": a} for k, w in (doc.keys if doc is not None else {}).items()}
            (self.dirs["report"] / cockpit.OUTCOME_FILE).write_text(json.dumps({"version": 1, "keys": keys}), encoding="ascii")
        elif what == "time":
            self.wait(a)
            self.wishes()

    def spooled(self) -> Dict[str, Any]:
        f = self.dirs["spool"] / "desired.json"
        return ota_lite.parse_spool(f.read_bytes()) if f.exists() else {}

    def dated(self, key: str, answer: Dict[str, Any], since: int) -> Tuple[Optional[Any], Optional[str]]:
        """wishes(), once `key` is there: a wish a message could not date waits for a get, which the service answers with `answer`."""
        for _ in range(limits.GET_WINDOW_S + 60):
            doc, why = self.wishes()
            if doc is not None and key in doc.keys:
                break
            if any(topic == T.config_get for _t, topic, _p in self.tries[since:]):
                since = len(self.tries)
                self.one("message", T.config_get_accepted, json.dumps(answer).encode())
            self.wait(1)
        return doc, why

    def afterwards(self, version: int, answered: bool) -> None:
        """The service goes on as it does: a get's answer or a delta, then a delta, each one number higher."""
        seen = self.conn._version
        version = max(version, seen if seen is not None and seen < VERSION_MAX - 1 else 0)
        self.fails = False
        for path, value in VALUES.items():
            self.src.set(path, value)
        self.src.values.pop(CANARY, None)
        self.wait(1)
        now = T0 + version + 1
        want: Dict[str, Any] = {"rate_hz": 10, "paths": list(PATHS), "image_id": IMAGE_2, "scenario": "cut-in", FUEL: 0x41}
        answer: Dict[str, Any] = {"state": {"desired": want, "reported": REPORT}, "version": version + 1, "timestamp": now,
                  "metadata": {"desired": {k: {"timestamp": now} for k in want}, "reported": {k: {"timestamp": now - 1} for k in REPORT}}}
        first = {"state": want, "metadata": {k: {"timestamp": now} for k in want}, "version": version + 1, "timestamp": now}
        since = len(self.tries)
        self.one("message", T.config_get_accepted if answered else T.config_update_delta, json.dumps(answer if answered else first).encode())
        self.wait(3)
        check(self.conn.rate_hz == 10 and self.conn.effective == PATHS, "a good message's settings are not taken")
        check(self.spooled() == {"image_id": IMAGE_2, "scenario": "cut-in"}, "a good message's request is not spooled")
        doc, why = self.dated(FUEL, answer, since)
        check(doc is not None and FUEL in doc.keys and doc.keys[FUEL].desired == 0x41, "a good message's wish does not reach the agent: %s" % why)
        delta: Dict[str, Any] = {"state": {"rate_hz": 1, TEMP: 21.5}, "metadata": {"rate_hz": {"timestamp": now + 1}, TEMP: {"timestamp": now + 1}},
                 "version": version + 2, "timestamp": now + 1}
        since = len(self.tries)
        self.one("message", T.config_update_delta, json.dumps(delta).encode())
        self.wait(3)
        want.update(delta["state"])
        meta = answer["metadata"]
        meta["desired"].update(delta["metadata"])
        doc, why = self.dated(TEMP, dict(answer, version=version + 2, timestamp=now + 1), since)
        check(self.conn.rate_hz == 1, "a good delta's rate is not taken")
        check(doc is not None and FUEL in doc.keys and TEMP in doc.keys and doc.keys[TEMP].desired == 21.5,
              "a good delta's wish does not reach the agent: %s" % why)
        if self.conn.uplink._wait("rejected", self.clock.monotonic())[0] is not None:
            self.clock.advance(limits.GET_WINDOW_S)          # after that many rejections the updates wait for the hour to end
        begun = self.clock.monotonic()
        self.src.set("Vehicle.Speed", 77.0)
        self.wait(limits.LIMITER_WINDOW_S + limits.SHADOW_WAIT_MAX_S)
        late = [(topic, json.loads(p)) for t, topic, p in self.tries if t > begun and topic != T.config_get]
        check(any(topic == T.vss_update and d["state"]["reported"]["Vehicle.Speed"] == 77.0 for topic, d in late), "no document goes any more")
        check(any(topic == T.telemetry and d["rows"] and d["appstate"] for topic, d in late), "no batch goes any more")

    def wire(self) -> None:
        for kind, most, size in (("shadow", limits.SHADOW_MAX_PER_WINDOW, limits.SHADOW_MAX_BYTES),
                                 ("telemetry", limits.TELEMETRY_MAX_PER_WINDOW, limits.TELEMETRY_MAX_BYTES)):
            sent = [(round(t * 1000), p, topic) for t, topic, p in self.tries if (topic == T.telemetry) is (kind == "telemetry")]
            for i, (t, payload, topic) in enumerate(sent):
                check(len(payload) <= size, "a %s publish over its size" % kind)
                check(i < most or t - sent[i - most][0] > limits.LIMITER_WINDOW_S * 1000, "more %s publishes than the window takes" % kind)
                check(topic != T.config_get or len([1 for u, name, _p in self.tries if name == topic and 0 <= t - round(u * 1000) <= 3600000])
                      <= limits.GET_MAX_PER_WINDOW, "more gets than the hour takes")
                check(kind == "shadow" or i == 0 or t - sent[i - 1][0] >= limits.TELEMETRY_MIN_GAP_S * 1000, "telemetry too close")
        for _t, topic, payload in self.tries:
            check(topic in T.publish, "a publish to another topic")
            check(CANARY.encode() not in payload, "a text of a message or of the databroker goes up")
            if topic != T.config_get:
                json.loads(payload, parse_constant=lambda name: check(False, "%s goes up" % name))
        check(all(set(paths) <= set(PATHS) for paths in self.src.calls), "a subscription outside the list")

    def log(self) -> None:
        for line in self.out.getvalue().splitlines():
            json.loads(line, parse_constant=lambda name: check(False, "%s in the log" % name))
            for word in (CANARY, THING, RULE, "$aws", IMAGE, IMAGE_2, "cut-in", "hard-brake", FUEL):
                check(word not in line, "the log holds a name, a topic or a value")


def play(steps: Sequence[Step], top: Path) -> None:
    run = Run(top)
    try:
        for what, a, b in steps:
            if what == "last":
                run.afterwards(a, b)
            else:
                run.one(what, a, b)
        run.conn.stop()
    finally:
        run.conn._close()
    run.wire()
    run.log()


def fault(steps: Sequence[Step], top: Path) -> Optional[str]:
    """Which rule the run breaks, or None."""
    try:
        play(steps, top)
    except AssertionError as exc:
        return str(exc)
    except Exception as exc:  # noqa: BLE001 -- every one is a finding
        tb = exc.__traceback__
        while tb is not None and tb.tb_next is not None:
            tb = tb.tb_next
        return "%s at %s:%s" % (type(exc).__name__, Path(tb.tb_frame.f_code.co_filename).name if tb else "", tb.tb_lineno if tb else "")
    return None


def shorter(steps: List[Step], why: str, top: Path) -> List[Step]:
    """The run without what it does not need to break the same rule."""
    n = max(1, len(steps) // 2)
    while True:
        i = 0
        while i < len(steps):
            less = steps[:i] + steps[i + n:]
            if fault(less, top) == why:
                steps = less
            else:
                i += n
        if n == 1:
            return steps
        n //= 2


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Random runs of the twin connector's loop.")
    how = ap.add_mutually_exclusive_group(required=True)
    how.add_argument("--runs", type=int)
    how.add_argument("--seconds", type=float)
    ap.add_argument("--seed", type=int, default=0)
    a = ap.parse_args(argv)
    top = Path(tempfile.mkdtemp(prefix="sdv-py-connector-"))
    found: Dict[str, int] = {}
    number, end = a.seed, time.monotonic() + (a.seconds or 0)
    try:
        while number < a.seed + a.runs if a.runs is not None else time.monotonic() < end:
            steps = make(number)
            why = fault(steps, top)
            if why is not None:
                if why not in found:
                    print("run %d: %s" % (number, why))
                    for step in shorter(steps, why, top):
                        print("    %s" % repr(step)[:4000], flush=True)
                found[why] = found.get(why, 0) + 1
            number += 1
    finally:
        shutil.rmtree(top, ignore_errors=True)
    print("runs %d, faults %s" % (number - a.seed, json.dumps(found, sort_keys=True)))
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
