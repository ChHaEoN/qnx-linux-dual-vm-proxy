#!/usr/bin/env python3
"""twin_local.py -- the cloud side of the twin on this PC: a shadow stand-in beside the local MQTT broker (sdv/showall).

Standard library only. Started by showall.py, never by hand:

    twin_local.py WORK

The broker (mosquitto) carries messages and nothing more: it has no shadow service and no rules. This program does the
two halves the connector needs, on the connector's own topics (sdv/connector/topics.py):

  shadow    the `vss` and `config` named shadows as one JSON document each: a reported update is merged (null deletes a
            key), a `config/get` is answered on `get/accepted`, and while desired and reported differ a delta is
            published. A delta goes out after a change of either side, as the service does it by its documentation.
            Each key has the time of its last write in `metadata`, in whole seconds: the cockpit's rule reads these stamps.
  desired   WORK/twin/desired.json is what the cloud asks for: `showall.py ask` writes it, and up's first and second
            app version. It is read again each second.
  setting   WORK/twin/ask-setting.json is one wish for a cockpit setting ({"id", "key", "value"}, `showall.py ask-setting`),
            written into `config` desired once per id: the vehicle clears it there, and it is not asked again. What was
            asked and its stamp stay in WORK/twin/setting.json, for the page.
  rule      a telemetry batch is kept as WORK/twin/telemetry.json: the last rows of the speed and the hazard lights, for the
            page's line, with when the last batch and the last `vss` report came.

  link      the vehicle's connection as the broker's own log says it (link_of()): online, ended (the connector said goodbye), lost, or
            unknown (before the first word, once the log ends, and after a line of the vehicle's that is not known). It is kept in
            WORK/twin/link.json with the time of the word and the time of the writing, once a second. The account has the same
            difference from the service's disconnect event (sdv/cloud/twinctl.py, the link-lost notice); no alarm stands here.

Every change is written as WORK/twin/in/{vss,config,releases}.json, and sdv/cloud/twin_view.py's `render` makes
WORK/twin/view.html from them. local-run.json beside them marks them as a local run's, for a twin_view.py that reads it.

Does not demonstrate: the cloud account's twin, its shadow service, rule, table, alarms or limits, or the network.
"""
from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

HERE = Path(__file__).resolve().parent
VIEW = HERE.parent / "cloud" / "twin_view.py"
THING, RULE = "example-thing", "example_rule"
SHADOW = "$aws/things/%s/shadow/name/" % THING
TELEMETRY = "$aws/rules/%s/%s" % (RULE, THING)
SPEED, HAZARD = "Vehicle.Speed", "Vehicle.Body.Lights.Hazard.IsSignaling"
KEEP_SENT = 10             # sdv/connector/limits.py's SHADOW_MAX_PER_WINDOW
KEEP_ROWS = 1200           # design: the page's line, not a store
RENDER_GAP_S = 3.0         # design: the view is made again at most this often
CERTS = ["-h", "localhost", "-p", "8883", "--cafile", "/certs/ca.crt", "--cert", "/certs/observer.crt", "--key", "/certs/observer.key"]


def link_of(line: str, thing: str = THING) -> Optional[str]:
    """What one line of mosquitto's log (2.0.22's words) says of the thing's link: online, ended, lost, unknown for a line about this
    client that is not known here, or None for one that changes nothing: another client's, an old connection closed because the same
    client came back on a new one, or messages dropped for it."""
    said = re.sub(r"^[0-9]+: ", "", line.strip())
    new = re.fullmatch(r"New client connected from \S+ as (.*) \(.*\)\.", said)
    if new:
        return "online" if new.group(1) == thing else None
    if re.fullmatch(r"mosquitto version \S+ (starting|terminating)", said):
        return "unknown"                                   # the lines before it are of a broker that is gone, and no client is on the new one yet
    if said.startswith("Bad socket read/write on client %s:" % thing):
        return "lost"
    if not re.search(r"\bclient %s(?![A-Za-z0-9:_-])" % re.escape(thing), said, re.IGNORECASE):
        return None
    said = said[said.lower().index("client " + thing.lower()) + len("client " + thing):].strip()
    if said == "disconnected.":
        return "ended"
    if said.startswith(("closed its connection", "has exceeded timeout", "disconnected", "been disconnected by administrative action")):
        return "lost"
    return None if said.startswith("already connected, closing old connection") or "dropped for client" in line else "unknown"


def merge(into: Dict[str, Any], change: Dict[str, Any]) -> None:
    """A shadow update's merge: null deletes a key, an object merges, anything else replaces."""
    for key, value in change.items():
        if value is None:
            into.pop(key, None)
        elif isinstance(value, dict) and isinstance(into.get(key), dict):
            merge(into[key], value)
        elif isinstance(value, dict):
            into[key] = {}
            merge(into[key], value)          # so that a null inside a new object is no key either
        else:
            into[key] = value


def stamped(into: Dict[str, Any], change: Dict[str, Any], now: int) -> None:
    """The metadata of the same update: the time of each key it writes, none for one it deletes."""
    for key, value in change.items():
        if value is None:
            into.pop(key, None)
        elif isinstance(value, dict):
            stamped(into.setdefault(key, {}), value, now)
        else:
            into[key] = {"timestamp": now}


class Shadow:
    def __init__(self) -> None:
        self.desired: Dict[str, Any] = {}
        self.reported: Dict[str, Any] = {}
        self.metadata: Dict[str, Dict[str, Any]] = {"desired": {}, "reported": {}}
        self.version = 0

    def delta(self) -> Dict[str, Any]:
        return {k: v for k, v in self.desired.items() if self.reported.get(k) != v}

    def update(self, doc: Any) -> bool:
        """Take one update document ({"state": {"reported"|"desired": {...}}}); False when it is of no such form."""
        state = doc.get("state") if isinstance(doc, dict) else None
        if not isinstance(state, dict) or not state or not set(state) <= {"reported", "desired"}:
            return False
        if not all(isinstance(v, dict) for v in state.values()):
            return False
        for side, change in state.items():
            merge(getattr(self, side), change)
            stamped(self.metadata[side], change, int(time.time()))
        self.version += 1
        return True

    def document(self) -> Dict[str, Any]:
        return {"state": {"desired": self.desired, "reported": self.reported}, "metadata": self.metadata, "version": self.version,
                "timestamp": int(time.time())}

    def delta_message(self) -> Optional[Dict[str, Any]]:
        d = self.delta()
        stamps = {k: self.metadata["desired"][k] for k in d}
        return {"version": self.version, "timestamp": int(time.time()), "state": d, "metadata": stamps} if d else None


class Twin:
    """The two shadows and the telemetry rows. take() returns what must be published in answer, as (topic, document)."""

    def __init__(self) -> None:
        self.vss, self.config = Shadow(), Shadow()
        self.asked: Dict[str, Any] = {}
        self.setting: Dict[str, Any] = {}          # the last wish for a cockpit setting, with its stamp
        self.rows: List[Tuple[int, float, bool]] = []
        self.batch_at = 0.0
        self.vss_at = 0.0
        self.sent: List[float] = []          # when the vehicle's last shadow messages came: the connector sends so many in a window

    def _config_delta(self) -> List[Tuple[str, Dict[str, Any]]]:
        d = self.config.delta_message()
        return [(SHADOW + "config/update/delta", d)] if d else []

    def ask(self, desired: Dict[str, Any]) -> List[Tuple[str, Dict[str, Any]]]:
        """The cloud's desired version and rate: written, and published as a delta, when they are not the last ones asked."""
        if desired == self.asked:
            return []
        self.asked = dict(desired)
        self.config.update({"state": {"desired": self.asked}})
        return self._config_delta()

    def ask_setting(self, wish: Any) -> List[Tuple[str, Dict[str, Any]]]:
        """One wish for a cockpit setting, written once per id."""
        if not isinstance(wish, dict) or set(wish) != {"id", "key", "value"} or wish["id"] == self.setting.get("id"):
            return []
        self.config.update({"state": {"desired": {wish["key"]: wish["value"]}}})
        self.setting = dict(wish, ts=self.config.metadata["desired"][wish["key"]]["timestamp"])
        return self._config_delta()

    def take(self, topic: str, payload: bytes) -> List[Tuple[str, Dict[str, Any]]]:
        if topic in (SHADOW + "config/get", SHADOW + "config/update", SHADOW + "vss/update"):
            self.sent = [*self.sent, time.time()][-KEEP_SENT:]
        if topic == SHADOW + "config/get":
            return [(topic + "/accepted", self.config.document())]
        try:
            doc = json.loads(payload.decode("utf-8"))
        except ValueError:
            return []
        if topic == SHADOW + "vss/update":
            if self.vss.update(doc):
                self.vss_at = time.time()
        elif topic == SHADOW + "config/update":
            if self.config.update(doc):
                return self._config_delta()
        elif topic == TELEMETRY:
            self._batch(doc)
        return []

    def _batch(self, doc: Any) -> None:
        try:
            col = 1 + doc["paths"].index(SPEED)
            # a batch writes a boolean as 0 or 1 (sdv/connector/envelope.py)
            lamp = 1 + doc["paths"].index(HAZARD) if HAZARD in doc["paths"] else 0
            rows = [(int(r[0]), float(r[col]), lamp > 0 and r[lamp] == 1) for r in doc["rows"] if r[col] is not None]
        except (KeyError, IndexError, TypeError, ValueError):
            return
        self.rows = (self.rows + rows)[-KEEP_ROWS:]
        self.batch_at = time.time()


def read_json(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def write_json(path: Path, doc: Any) -> None:
    tmp = path.with_name("." + path.name + ".tmp")
    tmp.write_text(json.dumps(doc), encoding="utf-8")
    os.replace(str(tmp), str(path))


class Program:
    def __init__(self, work: Path) -> None:
        self.dir = work / "twin"
        self.broker = json.loads((work / "run.json").read_text(encoding="utf-8"))["broker"]
        self.twin = Twin()
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.dirty = True
        self.sub: Optional["subprocess.Popen[str]"] = None
        self.logs: Optional["subprocess.Popen[str]"] = None
        self.link, self.link_since = "unknown", time.time()          # link_of()'s last word, and when it came

    def publish(self, messages: List[Tuple[str, Dict[str, Any]]]) -> None:
        for topic, doc in messages:
            p = subprocess.run(["docker", "exec", "-i", self.broker, "mosquitto_pub", *CERTS, "-i", "cloud-pub", "-q", "1", "-t", topic, "-s"],
                               input=json.dumps(doc).encode("utf-8"), capture_output=True, timeout=60, check=False)
            print("published %s: exit %d" % (topic.rsplit("/", 3)[-3:], p.returncode), flush=True)

    def listen(self) -> None:
        """mosquitto_sub inside the broker's container, one hexadecimal line a message; started again when it ends."""
        while not self.stop.is_set():
            self.sub = subprocess.Popen(["docker", "exec", "-t", self.broker, "mosquitto_sub", *CERTS, "-i", "cloud", "-q", "1", "-t", "$aws/#",
                                         "-F", "%t %x"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            assert self.sub.stdout is not None
            for raw in self.sub.stdout:
                topic, _sep, hexed = raw.strip().partition(" ")
                try:
                    payload = bytes.fromhex(hexed)
                except ValueError:
                    continue
                with self.lock:
                    out = self.twin.take(topic, payload)
                    self.dirty = True
                self.publish(out)
            self.stop.wait(1.0)

    def take_link(self, word: str) -> None:
        with self.lock:
            if word != self.link:
                self.link, self.link_since = word, time.time()

    def broker_runs(self) -> bool:
        p = subprocess.run(["docker", "inspect", "-f", "{{.State.Running}}", self.broker], capture_output=True, text=True, timeout=60, check=False)
        return p.stdout.strip() == "true"

    def watch_link(self) -> None:
        """The broker's log from its start, line by line. When `docker logs` ends, the link is unknown until a broker that runs is read
        again: a stopped one would give its old lines once more."""
        while not self.stop.is_set():
            try:
                if self.broker_runs():
                    self.logs = subprocess.Popen(["docker", "logs", "-f", self.broker], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                                 encoding="utf-8", errors="replace")
                    assert self.logs.stdout is not None
                    for line in self.logs.stdout:
                        word = link_of(line)
                        if word is not None:
                            self.take_link(word)
            except (OSError, subprocess.SubprocessError) as e:
                print("the broker's log: %s" % type(e).__name__, flush=True)
            self.take_link("unknown")
            self.stop.wait(1.0)

    def write_link(self) -> None:
        with self.lock:
            doc = {"link": self.link, "since": self.link_since, "at": time.time()}
        write_json(self.dir / "link.json", doc)

    def keep_link(self) -> None:
        """A thread of its own: the page takes an old file for a program that is gone, and a render may take longer than that."""
        while not self.stop.wait(1.0):
            self.write_link()

    def save(self) -> None:
        with self.lock:
            vss, config = self.twin.vss.document(), self.twin.config.document()
            telemetry = {"rows": self.twin.rows, "at": self.twin.batch_at, "vss_at": self.twin.vss_at, "sent": self.twin.sent}
            self.dirty = False
        write_json(self.dir / "in" / "vss.json", vss)
        write_json(self.dir / "in" / "config.json", config)
        write_json(self.dir / "in" / "releases.json", {"imageIds": []})          # no registry here: the page shows none
        write_json(self.dir / "in" / "local-run.json", {"local": True})
        write_json(self.dir / "telemetry.json", telemetry)
        p = subprocess.run([sys.executable, "-B", str(VIEW), "render", "--in", str(self.dir / "in"), "--out", str(self.dir / "view.html"),
                            "--state-dir", str(self.dir / "state")], capture_output=True, text=True, timeout=120, check=False)
        if p.returncode != 0:
            print("twin_view: exit %d: %s" % (p.returncode, (p.stderr or p.stdout).strip()[-300:]), flush=True)

    def run(self) -> int:
        def end(_sig: int, _frame: Any) -> None:
            self.stop.set()
        signal.signal(signal.SIGTERM, end)
        signal.signal(signal.SIGINT, end)
        threading.Thread(target=self.listen, daemon=True).start()
        threading.Thread(target=self.watch_link, daemon=True).start()
        threading.Thread(target=self.keep_link, daemon=True).start()
        last = 0.0
        while not self.stop.wait(1.0):
            desired, wish = read_json(self.dir / "desired.json", {}), read_json(self.dir / "ask-setting.json")
            with self.lock:
                before = self.twin.setting
                out = self.twin.ask(desired) + self.twin.ask_setting(wish)
                setting = self.twin.setting
                self.dirty = self.dirty or bool(out) or setting is not before
            if setting is not before:
                write_json(self.dir / "setting.json", setting)          # before the delta goes: `ask-setting` waits for it
            self.publish(out)
            if self.dirty and time.monotonic() - last >= RENDER_GAP_S:
                last = time.monotonic()
                self.save()
        for child in (self.sub, self.logs):
            if child is not None:
                child.terminate()
        return 0


if __name__ == "__main__":
    sys.exit(Program(Path(sys.argv[1])).run())
