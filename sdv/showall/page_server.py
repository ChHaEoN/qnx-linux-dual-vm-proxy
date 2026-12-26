#!/usr/bin/env python3
"""page_server.py -- the one page of the whole vehicle on this PC, and the reading of every tile (sdv/showall).

Standard library only. Started by showall.py:

    page_server.py WORK

It listens on 127.0.0.1 only, answers GET only, and changes nothing: /, /show.css, /show.js; /status.json (every tile live
or missing, and what the page draws); /cluster.png (the cluster program's newest frame)
and /street.png (the street's, which lies under it while the cluster's picture is open); /twin (sdv/cloud/twin_view.py's
page as it was written). The Display's tile is a frame of sdv/display's own service, which `up` starts with this page as
its --frame-origin.

A tile is live only when its own part runs now: a process of this run that is alive and output that is younger than
its bound. The bounds are design values for a page a person looks at, not timings of anything.

Does not demonstrate: any board, network or screen; TILES says per tile what is missing against the real one.
"""
from __future__ import annotations

import http.client
import importlib.util
import json
import math
import os
import re
import struct
import subprocess
import sys
import threading
import time
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Mapping, NamedTuple, Optional, Tuple

HERE = Path(__file__).resolve().parent
STATIC = {"/": ("index.html", "text/html; charset=utf-8"), "/show.css": ("show.css", "text/css; charset=utf-8"),
          "/show.js": ("show.js", "text/javascript; charset=utf-8")}


def _consent() -> Any:
    """sdv/connector/consent.py by its file: that directory's module names are common ones."""
    spec = importlib.util.spec_from_file_location("sdv_consent_words", Path(__file__).resolve().parents[1] / "connector" / "consent.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


CONSENT = _consent()


class Tile(NamedTuple):
    id: str
    title: str
    what: str
    missing: str          # what it does not show against the real boards
    procs: Tuple[str, ...]
    bound_s: float
    stamp: str = ""       # what the age beside "live" is the age of; none: the tile shows no age


# design: the connector's minute between two `vss` reports, and its window for shadow messages, which a setting's round can fill
TWIN_BOUND_S = 60.0 + 300.0
TILES: Tuple[Tile, ...] = (
    Tile("drive", "Recorded drive", "CAN frames of a simulated drive, played in a loop on a virtual CAN bus",
         "No car, no CAN hardware, no Autoware driving: the frames are a file.", ("player",), 6.0, "last value"),
    Tile("signals", "Vehicle signals", "Eclipse KUKSA databroker: the CAN frames as VSS signals, in the Orin's container stack",
         "Runs on this PC's processor, not on the Orin.", (), 6.0, "last value"),
    Tile("cluster", "Instrument cluster", "The QNX cluster program's own frames, built for this PC and fed live from the databroker",
         "Drawn by the CPU: no QNX, no hypervisor, no Pi 4. The driving mode, the takeover and the street "
         "are made up for this drive.", ("cluster", "feed-cluster"), 6.0, "frame"),
    Tile("cockpit", "Cockpit (stand-in)", "What the vehicle bridge and the cockpit agent wrote and read over adb",
         "A stand-in answers adb: no Android, no cockpit app, no Pi 5 screen or touch.", ("bridge", "agent"), 30.0, "last write"),
    Tile("display", "Display dashboard", "The read-only Display service's page, fed from the same cluster feed",
         "Not the Orin's own egress, no second machine. The driving mode and the takeover are "
         "made up for this drive.", ("display", "view-feed", "feed-view"), 5.0, "record"),
    Tile("app", "Hazard app and updates", "The updater runs the app as a container and changes its version when the twin asks",
         "Images from this PC's store: no registry, no signed release, no pull.", ("updater",), 0.0),
    Tile("telemetry", "Received by the twin", "Speed and hazard lights in the connector's batches, over mutual TLS to a local MQTT broker",
         "No AWS: the broker, the names and the certificates are made for this run.", ("twin",), 45.0, "last batch"),
    Tile("twin", "Digital twin", "The vehicle's last reported state as its twin holds it, in short",
         "The shadow is a local stand-in: no cloud service, history, alarm or login.", ("twin",), TWIN_BOUND_S, "values"),
    Tile("setting", "Setting from the twin", "The twin writes a wish; the cockpit agent decides it and the connector clears it",
         "No cloud account, no Android: the write ends in the stand-in.", ("twin", "agent"), 0.0),
)


class Setting(NamedTuple):
    key: str              # sdv/aaos/cockpit_table.py's
    label: str
    words: Mapping[str, int]          # an enum's codes by their words; none: a temperature


SETTINGS: Dict[str, Setting] = {"distance": Setting("0x11400600", "Distance unit", {"km": 0x23, "miles": 0x24}),
                                "temperature": Setting("0x15600503:0x1", "Driver temperature", {})}
BY_KEY = {s.key: s for s in SETTINGS.values()}
ANSWERS = {"applied": "applied", "same": "it was so already", "superseded_local": "not applied: the cockpit's own change wins",
           "expired": "not applied: no longer valid",
           "busy_scenario": "refused: a test runs",
           "not_standing": "refused: the car was moving"}   # cockpit_rule.py's; any other is said by its name
STREET_FILE = "street.ppm"          # the street program's newest picture, in the frames' directory
SETTING_NOTE = "No setting is taken while the car drives, so the car parks for each change."


# --- reading the run -----------------------------------------------------------------------------------------------

def read_json(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def age_s(path: Path) -> Optional[float]:
    try:
        return max(0.0, time.time() - path.stat().st_mtime)
    except OSError:
        return None


def start_time(pid: int) -> Optional[str]:
    """/proc's start time of pid, which with the pid names one process; None when it is gone or a zombie."""
    try:
        rest = Path("/proc/%d/stat" % pid).read_text(encoding="ascii", errors="replace").rpartition(")")[2].split()
    except OSError:
        return None
    return None if rest[0] == "Z" else rest[19]


def alive(proc: Any) -> bool:
    return isinstance(proc, dict) and start_time(proc["pid"]) == proc["start"]


def last_values(log: Path, tail: int = 65536) -> Dict[str, Any]:
    """The witness log's last value of each path, read from the file's end."""
    try:
        with open(log, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - tail))
            lines = f.read().split(b"\n")[1:]
    except OSError:
        return {}
    out: Dict[str, Any] = {}
    for line in lines:
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if isinstance(rec, dict) and rec.get("event") == "value":
            out[rec["path"]] = rec["value"]
    return out


def last_line(log: Path, word: str) -> str:
    """The last line of a part's own log that holds `word`, or ""."""
    try:
        lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    return next((ln for ln in reversed(lines) if word in ln), "")


def cluster_problem(shows: str) -> str:
    """From the cluster program's last `shows MODE` line: a frame that says NO DATA is fresh too, and is not the drive."""
    if not shows:
        return "it has shown nothing yet"
    return "it shows no data" if "NO-DATA" in shows or "BOOT" in shows else ""


def cockpit_problem(link: Any, set_age: Optional[float], bound_s: float, refused: str) -> str:
    """The agent and the vehicle bridge each by its own output: the bridge's is a value set within the bound."""
    if set_age is None or set_age > bound_s:
        return "the vehicle bridge sets no values" + (" (%s)" % refused.partition("refused: ")[2][:60] if refused else "")
    return "" if link == "up" else "the agent has no link yet"


WINDOW_S, WINDOW_MAX = 300.0, 10          # sdv/connector/limits.py: at most so many shadow messages in any such window
KEPT, WAIT_MAX_S, STATE_GAP_S = 2, 120.0, 60.0          # and the places a state document leaves free, how long at most, and its spacing
UNCLEARED = "decided, not yet cleared in the twin"
CLEAR_BOUND_S = TWIN_BOUND_S + 60.0          # design: from the wish; the decision takes its part of it
WAITS = "waiting for the connector's next report"
TWIN_NOTE = "Sent at most once a minute: a short hazard can fall between two."


def cluster_note(hazard: Any) -> str:
    """What the cluster's feed says of the hazard lights, for a person who sees the lamp in one of its dark halves."""
    if hazard is None:
        return "The cluster's feed holds no hazard value."
    return "Hazard lights in its feed: %s" % ("on. The lamp blinks: dark half of the time." if hazard else "off.")


def app_state(image: Optional[str], ota: Any, asked: Optional[str], versions: Dict[str, str]) -> Tuple[Dict[str, Any], str]:
    """(what the app's tile draws, what is wrong): the updater's result counts only for the image that runs now, so that the
    last update's "applied" is never shown for one that is still being started and checked."""
    running, told = versions.get(image or ""), (ota or {}).get("image_id")
    settled = running is not None and told == image
    problem = "" if settled else "the updater has not started the app yet" if told is None else "the updater is changing the app"
    result = ota.get("result") if settled else None if told is None else "being applied"
    if settled and result == "applied" and asked not in (None, running):
        result = "on its way"
    return {"running": running, "asked": asked, "result": result}, problem


LINKS = {"online": "online", "ended": "offline: it ended its connection", "lost": "offline: the link was lost"}          # twin_local.link_of()'s
LINK_OLD_S = 15.0          # design: twin_local.py writes link.json each second; an older one is no word on the link any more


def link_said(doc: Any, now: float) -> Tuple[str, str]:
    """(the link's word, what the tile shows) of link.json: a file that is missing, old or not in its form is an unknown link, never the
    last word it held. Unknown is said with its age."""
    doc = doc if isinstance(doc, dict) else {}
    word, since, at = doc.get("link"), doc.get("since"), doc.get("at")
    if not isinstance(since, (int, float)) or not isinstance(at, (int, float)):
        return "unknown", "unknown"
    if now - at > LINK_OLD_S:
        word, since = "unknown", at
    if word in LINKS:
        return str(word), LINKS[str(word)]
    return "unknown", "unknown for %d s" % max(0, int(now - since))


def twin_short(vss: Any, config: Any, versions: Dict[str, str], rows: Any, now: float, link: str = "unknown") -> Dict[str, Any]:
    """The twin's two documents in the few values the tile has room for, and when a batch last held the hazard lights on."""
    def side(doc: Any, name: str) -> Dict[str, Any]:
        got = ((doc or {}).get("state") or {}).get(name)
        return got if isinstance(got, dict) else {}
    seen, asked, told = side(vss, "reported"), side(config, "desired").get("image_id"), side(config, "reported")
    on = [r[0] for r in rows or [] if len(r) > 2 and r[2]]
    return {"speed": seen.get("Vehicle.Speed"), "hazard": seen.get("Vehicle.Body.Lights.Hazard.IsSignaling"),
            "asked": versions.get(asked or ""), "running": versions.get(told.get("image_id") or ""), "result": told.get("result"),
            "hazard_seen_s": max(0.0, now - on[-1] / 1000.0) if on else None, "link": link}


def played(play: Any, now: float) -> float:
    """How much of the present play is over, 0 to 1, by the clock that wrote its start: a browser's may differ."""
    return ((now - play["at"]) % play["span"]) / play["span"] if play else 0.0


def held_s(sent: Any, now: float) -> Optional[float]:
    """The seconds until the connector may send its next shadow message, from when its last ones came; None when it may now."""
    last = list(sent or [])[-WINDOW_MAX:]
    left = last[0] + WINDOW_S - now if len(last) == WINDOW_MAX else 0.0
    return left if left > 0 else None


def state_waits_s(sent: Any, state_at: Any, now: float) -> Optional[float]:
    """The seconds until the state document that is due may go, while the connector keeps the window's last places for the
    settings; None when none is due or it may go now. Whether the state changed at all is not known here."""
    if not state_at or now < state_at + STATE_GAP_S:
        return None
    last = [t for t in sent or [] if now - t <= WINDOW_S][-WINDOW_MAX:]
    over = len(last) - (WINDOW_MAX - KEPT)          # so many must leave the window, and one more
    if over < 0:
        return None
    waited = state_at + STATE_GAP_S + WAIT_MAX_S
    if len(last) == WINDOW_MAX:
        waited = max(waited, last[0] + WINDOW_S)
    left = min(last[over] + WINDOW_S, waited) - now
    return left if left > 0 else None


def state_waits_note(left: float) -> str:
    return "Connector keeps its last places for settings: next in about %d s." % (10 * math.ceil(left / 10))


def held_note(left: float) -> str:
    return "Connector at its limit of ten in 5 min: next in about %d s." % (10 * math.ceil(left / 10))


def said(key: str, value: Any) -> Optional[str]:
    """A setting's value in words, or None when there is none."""
    if value is None or key not in BY_KEY:
        return None
    words = {code: word for word, code in BY_KEY[key].words.items()}
    return "%.1f \u00b0C" % value if not words else words.get(value, str(value))


def cockpit_value(vhal: Any, key: str) -> Any:
    """What the stand-in holds for a setting's key (`0xID` or `0xID:0xAREA`)."""
    prop, _sep, area = key.partition(":")
    return ((((vhal or {}).get("props") or {}).get(prop) or {}).get("areas") or {}).get(str(int(area or "0", 16)))


def setting_state(wish: Any, in_car: Any, outcome: Any, config: Any, vhal: Any, parked: bool) -> Tuple[Dict[str, Any], str, str]:
    """(what the setting's tile draws, what is wrong, the note), each step from the file of the part that made it: the twin's wish with its
    stamp, the connector's desired.json, the agent's outcome.json, the twin's `config` document, the stand-in's value."""
    note = "The car is parked for this change." if parked else SETTING_NOTE
    if not wish:
        return {"asked": None}, "" if in_car else "the connector has given the agent no wishes yet", note
    key, ts = wish["key"], wish["ts"]

    def entry(doc: Any) -> Dict[str, Any]:
        got = ((doc or {}).get("keys") or {}).get(key) or {}
        return got if got.get("desired_ts") == ts else {}
    state = (config or {}).get("state") or {}
    word = entry(outcome).get("outcome")
    cleared = word is not None and key not in (state.get("desired") or {})
    now, told = cockpit_value(vhal, key), (state.get("reported") or {}).get(key)
    drawn = {"asked": "%s: %s" % (BY_KEY[key].label, said(key, wish["value"])), "arrived": word is not None or bool(entry(in_car)), "outcome": word,
             "answer": None if word is None else ANSWERS.get(word, "refused: " + word.replace("_", " ")), "cleared": cleared,
             "now": said(key, now), "reported": said(key, told)}
    if cleared and word == "applied" and now != wish["value"]:
        note = "Changed in the cockpit since: that later change stays."
    problem = "" if cleared else UNCLEARED if word else "in the car, not decided yet" if drawn["arrived"] \
        else "on its way to the car"
    return drawn, problem, note


def consent_words(consent_dir: Path) -> Dict[str, str]:
    """What the user said of each purpose: given, withdrawn, never asked, or not readable."""
    entries, _why = CONSENT.read_entries(consent_dir)
    return dict(CONSENT.said(entries, CONSENT.PURPOSES))


def consent_problems(words: Dict[str, str]) -> Dict[str, str]:
    """{tile: why it shows nothing} for the tiles whose data needs a consent that is not given: no fault of a part or a link."""
    needs = {"signals": "recorder", "telemetry": "drive", "twin": "drive", "setting": "remote"}
    return {tile: "no consent (%s): showall.py consent give" % words[p] for tile, p in needs.items() if words[p] != "given"}


def judge(tile: Tile, procs: Dict[str, Any], age: Optional[float], problem: str = "") -> Tuple[bool, str]:
    """(live, why not) of one tile: its processes first, then what the reading found wrong, then the output's age."""
    for name in tile.procs:
        if not alive(procs.get(name)):
            return False, "%s is not running" % name
    if problem:
        return False, problem
    if tile.bound_s and age is None:
        return False, "no output yet"
    if tile.bound_s and age is not None and age > tile.bound_s:
        return False, "its last output is old"
    return True, ""


class Run:
    def __init__(self, work: Path) -> None:
        self.work = work
        self.run = read_json(work / "run.json", {})
        self.png = b""
        self.png_at = 0.0
        self.street = b""
        self.image: Optional[str] = None
        self.lock = threading.Lock()

    def display_ok(self) -> str:
        try:
            c = http.client.HTTPConnection("127.0.0.1", self.run["ports"]["display"], timeout=3)
            c.request("GET", "/telemetry")
            r = c.getresponse()
            r.read()
            c.close()
        except OSError:
            return "the service does not answer"
        return "" if r.status == 200 else "the service has no fresh record"

    def status(self) -> Dict[str, Any]:
        w = self.work
        procs = read_json(w / "procs.json", {})
        witness = Path(self.run["stack_run"]) / "up" / "vss-witness.jsonl"
        vhal = read_json(w / "cockpit" / "vhal.json", {})
        report = read_json(w / "cockpit" / "report" / self.run["cockpit_report"], {})
        ota = read_json(w / "ota" / "status" / "status.json", {})
        telemetry = read_json(w / "twin" / "telemetry.json", {})
        play = read_json(w / "play.json", {})
        config = read_json(w / "twin" / "in" / "config.json", {})
        feed = read_json(w / "display" / "feed.json", {})
        parked = alive(read_json(w / "parked.json"))
        setting, setting_problem, setting_note = setting_state(
            read_json(w / "twin" / "setting.json"), read_json(w / "cockpit" / "desired" / "desired.json"),
            read_json(w / "cockpit" / "report" / "outcome.json"), config, vhal, parked)
        now = time.time()
        drive_age = min((a for a in map(age_s, (witness, witness.with_name(witness.name + ".1"))) if a is not None), default=None)
        with self.lock:
            png_age = max(0.0, now - self.png_at) if self.png_at else None
            image = self.image
        versions = self.run["versions"]
        desired = (config.get("state") or {}).get("desired") or {}
        app, app_problem = app_state(image, ota, versions.get(desired.get("image_id", "")), versions)
        set_age = max(0.0, now - vhal["set_at"]) if vhal.get("set_at") else None
        bound = {t.id: t.bound_s for t in TILES}
        ages: Dict[str, Optional[float]] = {
            "drive": drive_age, "signals": drive_age, "cluster": png_age, "cockpit": set_age,
            "display": age_s(w / "display" / "telemetry.json"), "app": None, "setting": None,
            "telemetry": max(0.0, now - telemetry["at"]) if telemetry.get("at") else None,
            "twin": max(0.0, now - telemetry["vss_at"]) if telemetry.get("vss_at") else None}
        hazard = feed.get("hazard") if feed.get("at", 0.0) > now - bound["cluster"] else None
        fresh = ages["telemetry"] is not None and ages["telemetry"] <= bound["telemetry"]          # else the connector or its path is gone
        held = held_s(telemetry.get("sent"), now) if fresh else None
        waiting = state_waits_s(telemetry.get("sent"), telemetry.get("vss_at"), now) if fresh else None
        notes = {"cluster": cluster_note(hazard), "twin": held_note(waiting or held) if held is not None
                 else TWIN_NOTE if waiting is None else state_waits_note(waiting)}
        waits = fresh and setting_problem == UNCLEARED and now - read_json(w / "twin" / "setting.json", {}).get("ts", 0) <= CLEAR_BOUND_S
        if waits:          # the usual course: the clear goes with a later report, and is missing only when none came for long
            setting_problem = ""
            setting_note = setting_note if held is None else held_note(held)
        link, link_words = link_said(read_json(w / "twin" / "link.json"), now)
        offline = "the vehicle is " + link_words if link in ("ended", "lost") else ""
        problems = {"telemetry": offline, "twin": offline, "display": self.display_ok(), "app": app_problem, "setting": setting_problem,
                    "cluster": cluster_problem(last_line(w / "log" / "cluster.log", " shows ")),
                    "cockpit": cockpit_problem(report.get("cockpit_link"), set_age, bound["cockpit"],
                                               last_line(w / "log" / "bridge.log", "refused: "))}
        consent = consent_words(w / "consent")
        problems.update(consent_problems(consent))
        tiles = []
        for t in TILES:
            live, why = judge(t, procs, ages[t.id], problems.get(t.id, ""))
            tiles.append({"id": t.id, "title": t.title, "what": t.what, "missing": t.missing, "live": live, "why": why,
                          "waiting": WAITS if live and waits and t.id == "setting" else "", "stamp": t.stamp,
                          "age": ages[t.id] if t.stamp else None, "note": setting_note if t.id == "setting" else notes.get(t.id, "") if live else ""})
        return {"tiles": tiles, "consent": consent, "signals": last_values(witness), "play": played(play, now),
                "app": app, "setting": setting,
                "cockpit": {"distance": said(SETTINGS["distance"].key, cockpit_value(vhal, SETTINGS["distance"].key)),
                            "props": vhal.get("props", {}), "app": {k: versions.get(v, v) if k == "image_id" else v
                                                                    for k, v in vhal.get("app", {}).items()}},
                "twin": twin_short(read_json(w / "twin" / "in" / "vss.json", {}), config, versions, telemetry.get("rows"), now, link_words),
                "telemetry": telemetry.get("rows", []), "street": bool(self.street), "display_port": self.run["ports"]["display"]}

    # the threads

    def frames(self) -> None:
        """The cluster's newest whole frame as a PNG, with the time it was drawn; the frames before it are deleted (each is
        several megabytes). The file's time says which is the newest: a cluster that was started again counts from 0."""
        def drawn(path: Path) -> Tuple[int, str]:
            try:
                return path.stat().st_mtime_ns, path.name
            except OSError:
                return 0, path.name
        d = Path(self.run["frames"])
        while True:
            names = sorted(d.glob("frame-*.ppm"), key=drawn)
            for path in reversed(names[-2:]):          # the last one may still be being written: then the one before
                try:
                    at, data = path.stat().st_mtime, path.read_bytes()
                    if at <= self.png_at:
                        break
                    png = png_of_ppm(data, clear=bool(self.run.get("street")))
                except (OSError, ValueError):
                    continue
                with self.lock:
                    self.png, self.png_at = png, at
                break
            for path in names[:-2]:
                path.unlink(missing_ok=True)
            time.sleep(0.02)

    def street_frames(self) -> None:
        """The street's newest picture as a PNG, while the cluster program says that its own is open over it; else none."""
        path, last = Path(self.run["frames"]) / STREET_FILE, 0.0
        while True:
            try:
                if not last_line(self.work / "log" / "cluster.log", "cluster: scene ").endswith(" open"):
                    self.street, last = b"", 0.0
                elif path.stat().st_mtime != last:
                    last = path.stat().st_mtime
                    self.street = png_of_ppm(path.read_bytes())
            except (OSError, ValueError):
                pass
            time.sleep(0.02)

    def app_image(self) -> None:
        while True:
            try:
                p = subprocess.run(["docker", "ps", "--filter", "name=^sdv-ota-app$", "--format", '{{.Label "sdv.ota.image"}}'],
                                   capture_output=True, text=True, timeout=60, check=False)
                image = p.stdout.strip() or None
            except (OSError, subprocess.TimeoutExpired):          # a slow Docker: nothing is known now, and it is asked again
                image = None
            with self.lock:
                self.image = image
            time.sleep(2.0)


def png_of_ppm(data: bytes, clear: bool = False) -> bytes:
    """A binary PPM (P6, 8 bits) as a PNG, its pixels unchanged. `clear`: black is transparent, as the cluster program leaves
    the middle of its picture for the street, and a PPM has no alpha."""
    fields = data.split(None, 4)
    if len(fields) != 5 or fields[0] != b"P6" or fields[3] != b"255":
        raise ValueError("not an 8-bit P6")
    w, h = int(fields[1]), int(fields[2])
    # the header's own end: a width or a height may hold "255", and the first pixels may be bytes split() takes for blanks
    header = re.match(rb"P6\s+\d+\s+\d+\s+255\s", data)
    if header is None or len(data) - header.end() != 3 * w * h:
        raise ValueError("not a whole frame")
    head = header.end()
    raw = b"".join(b"\0" + data[head + y * 3 * w:head + (y + 1) * 3 * w] for y in range(h))

    def chunk(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + (chunk(b"tRNS", bytes(6)) if clear else b"") + chunk(b"IDAT", zlib.compress(raw, 1)) + chunk(b"IEND", b""))


# --- the listener ---------------------------------------------------------------------------------------------------

class Quiet(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 20.0             # design: a connection that says nothing for so long is closed
    port = 0

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 -- the base class's name
        pass

    def host_ok(self) -> bool:
        return self.headers.get("Host") in ("127.0.0.1:%d" % self.port, "localhost:%d" % self.port)

    def give(self, code: int, kind: str, body: bytes, headers: Optional[List[Tuple[str, str]]] = None) -> None:
        self.send_response(code)
        for k, v in headers or [("Cache-Control", "no-store"), ("X-Content-Type-Options", "nosniff")]:
            self.send_header(k, v)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


TWIN_CSP = "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"


def page_handler(run: Run, port: int) -> type:
    csp = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; "
           "frame-src 'self' http://127.0.0.1:%d; base-uri 'none'; form-action 'none'" % run.run["ports"]["display"])

    class Page(Quiet):
        def do_GET(self) -> None:
            path = self.path.partition("?")[0]
            if not self.host_ok():
                self.give(421, "text/plain", b"not this host\n")
            elif path in STATIC:
                name, kind = STATIC[path]
                self.give(200, kind, (HERE / "static" / name).read_bytes(), [("Cache-Control", "no-store"), ("Content-Security-Policy", csp)])
            elif path == "/status.json":
                self.give(200, "application/json", json.dumps(run.status()).encode("utf-8"))
            elif path == "/cluster.png" and run.png:
                self.give(200, "image/png", run.png)
            elif path == "/street.png" and run.street:
                self.give(200, "image/png", run.street)
            elif path == "/twin" and (run.work / "twin" / "view.html").is_file():
                self.give(200, "text/html; charset=utf-8", (run.work / "twin" / "view.html").read_bytes(),
                          [("Cache-Control", "no-store"), ("Content-Security-Policy", TWIN_CSP)])
            else:
                self.give(404, "text/plain", b"nothing here\n")
    Page.port = port
    return Page


def main(work: Path) -> int:
    run = Run(work)
    ports = run.run["ports"]
    server = ThreadingHTTPServer(("127.0.0.1", ports["page"]), page_handler(run, ports["page"]))
    for t in (run.frames, run.street_frames, run.app_image):
        threading.Thread(target=t, daemon=True).start()
    server.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1])))
