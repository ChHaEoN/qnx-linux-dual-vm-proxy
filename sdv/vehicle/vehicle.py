#!/usr/bin/env python3
"""vehicle.py -- one command starts, stops and reports the vehicle's programs on the Orin (sdv/vehicle).

Standard library only; Linux only; run as the login that may use Docker, never as root:

    python3 sdv/vehicle/vehicle.py up --board-free [--config F] [--without PART]... [--connector] [--wait S]
    python3 sdv/vehicle/vehicle.py status
    python3 sdv/vehicle/vehicle.py down
    python3 sdv/vehicle/vehicle.py enable [--yes] [--config F] [--without PART]... [--connector]
    python3 sdv/vehicle/vehicle.py disable
    python3 sdv/vehicle/vehicle.py consent show | give PURPOSE...|all | withdraw PURPOSE...|all
    python3 sdv/vehicle/vehicle.py hand-over [--yes] [--cockpit] [--config F] [--board-free]

It calls the programs that exist, each by its own start line, and changes none of them. PARTS is the order `up` takes;
`down` takes it backwards. README.md has the config file's keys.

WHAT IS THIS RUN'S. `up` draws a random word and writes it to STATE/run.json before it starts anything. Every process it
starts carries the word in its environment (RUN_ENV), and the stack's containers carry it in their run label. The adb server
and the bridge's tap take no such word, so their container IDs are written down, and the agent's unit by its invocation ID. A
vcan0 that is not there is made with an interface index drawn and written down first; `down` deletes only that index.
`down` stops what these name and nothing else. A `down` that leaves something says what, keeps the file, and may be run again.

UP. Every refusal comes before anything starts: a config off its rules, a missing file, another run's stack, tap, agent,
feeder, page or CAN sender, or a measuring run (measuring()). On the Orin --board-free must be given too: the person's word
that nothing measures there, since a run that shows none of measuring()'s signs is not seen. Each part must then be up
before the next one starts. One that ends or does not come up is a failed start: its reason is printed and all of it is
taken down again; so does an interrupted `up`. Then `up` waits, --wait seconds at most, for every part to show output. Exit
0: all live. 3: every part runs, and one shows nothing yet, or a board does not answer; it is left running. 1: refused or undone.

STATUS. A part is `live` only when its process runs AND something outside its start shows that it works now: an answer, a
fresh value, an open connection. `failed` is a part that was asked for and is not live, `off` one that was not asked for.
Exit 0 when something is up and nothing has failed, else 1.

THE CONNECTOR to the cloud starts only with --connector; a config that describes one starts nothing by itself.

CONSENT, THE RECORDER AND A NEW OWNER (owner.py). Until somebody said yes with `consent give`, the connector sends nothing but what the
update needs and the drive is not recorded: never asked is a state of its own, and `status` says it as such, not as a fault. A change
is followed within a second or so, also while the vehicle is up. What the drive's recorder keeps lies in the run's directory
until `down`; a withdrawal deletes it at once.
`hand-over` refuses while a vehicle is up, says what it would do, and does it with --yes.

AT BOOT nothing starts unless `enable` was run (vehicle_boot.py: a user unit of the login, no root). The unit runs `up --boot`:
one attempt per boot, with every refusal of `up` by hand, after a bounded wait for Docker, the network and the clock. How it ended is in
STATE/boot.json and in `status`. MARKERS are the files that say a measuring session is on.

A POWER CUT leaves run.json of an earlier boot. The next `up` sees that by the boot's ID and takes what is left down first.

THE UPDATER'S BOOT UNIT (sdv/ota, ota-reconcile.service) starts the app once the databroker answers and judges its health by
it. The two hold different containers. A databroker taken away meanwhile would make it roll a good app back, so taking down
waits for that unit's end first (let_reconcile_end), but not while it still waits for a first speed: it has touched nothing then.

THE DATABROKER'S TOKENS (sdv/vssauth) are off unless the config names a deployment (vss_auth). Then every start renews them
first, for as long as they were last given, so tokens that ended while the vehicle was off stop no start. The keeper renews them
again at half of their life, and `status` says when the last ones end. The
updater's boot unit must be installed with the same deployment, or `up` and `enable` refuse. With vss_auth_required both also
refuse a config that names no deployment; VSS_AUTH_REQUIRED is what holds when the config does not say.

No line printed holds an address or a path of the config, but `enable`'s, which shows the file it writes; a part's own words
are cleaned of both (redact). The cockpit agent is a transient unit of the login, made by sdv-cockpit-orin.

A PART THAT ENDS IS STARTED AGAIN. The keeper (sdv/cpp/keeper) does it for the stack's databroker, the lamp's stand-in, the CAN provider
and the witness; the part `watch` (vehicle_watch.py) for every other one, the keeper too. Each has ten tries. One whose tries are spent stays
down, and `status` says so. Nobody starts `watch` again. The updater, its boot unit and its app are not this program's: it ends and
starts none of them.

A LOSS OF VCAN0 ends the drive, however short it was. It is started again once vcan0 is up, and the scene and the recorded state with it.

A BOARD THAT IS NOT THERE keeps down only what cannot start without it: the bridge without the Pi 5, and `watch` starts that when the
Pi 5 answers and adb reaches it. The senders to the Pi 4, the agent and the push start and go on by themselves. `status` names the board.

Does not demonstrate: a board, what a screen shows, or any timing.
"""
from __future__ import annotations

import argparse
import contextlib
import ctypes
import fcntl
import hashlib
import http.client
import ipaddress
import json
import os
import platform
import pwd
import re
import secrets
import shlex
import shutil
import signal
import socket
import ssl
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, NamedTuple, NoReturn, Optional, Sequence, Set, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "aaos"))
import app_status  # noqa: E402
import vhal_launch  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
import owner  # noqa: E402
import ports  # noqa: E402
import vehicle_boot  # noqa: E402
import vehicle_watch  # noqa: E402

REPO, SELF = Path(__file__).resolve().parents[2], Path(__file__).resolve()
SDV = REPO / "sdv"
STATE = Path("~/.local/state/sdv-vehicle").expanduser()          # run.json, the lock, the run's files, the last run's logs
RUN, LAST_LOG = STATE / "run", STATE / "last-log"
CONFIG = Path("~/.config/sdv-vehicle.json").expanduser()
FEEDER_LOCK = Path("~/.sdv-feeder.lock").expanduser()            # feeder-start.sh's and score-start.sh's
FINISH = "once Docker answers, `vehicle.py consent withdraw recorder` finishes it"
LEFT_AFTER = "files of the drive are left after the consent was withdrawn: `vehicle.py consent withdraw recorder` deletes them"
CONSENT = STATE / "consent"                                       # the user's consent record's directory (owner.py)
COCKPIT_REPORT = Path("/run/sdv-local/cockpit/report")           # sdv-cockpit-orin's REPORT_DIR; its DESIRED_DIR lies beside it
USER_UNITS = Path("~/.config/systemd/user").expanduser()
CONNECTOR_STARTS = Path("~/.local/state/sdv-local/twin").expanduser()          # stack.py, connector_state_dir: env() drops what would move it
MEASURING_HERE = STATE / "measuring"                              # a person's or a queue's: it stays over a reboot until removed


def quiesce_markers(state_home: Optional[str]) -> Tuple[Path, ...]:
    """Where platform-quiesce.sh's marker is looked for: ~/.local/state and, when this process has an XDG_STATE_HOME, there. The
    script writes one of the two, by the variable of the login that runs it. A marker below an XDG_STATE_HOME that this process does
    not have is not seen: whoever sets the variable gives it to both (README.md)."""
    homes = [Path("~/.local/state").expanduser(), *([Path(state_home)] if state_home and state_home.startswith("/") else [])]
    return tuple(dict.fromkeys(h / "platform-quiesce.active" for h in homes))


MARKERS = (MEASURING_HERE, Path("/run/sdv-local/measurement"),    # the second is sdv/ota's MEASUREMENT_MARKER
           *quiesce_markers(os.environ.get("XDG_STATE_HOME")))
TIME_STATE = Path("/run/sdv-time/state")                          # sdv-time-gate.sh's, there once the gate has ended
# What the clock's word means here (sdv/timesync/README.md). The start waits for the gate's end, not for `network`: every word
# lets it through, since the boards share the Orin's clock with any of them. The updater alone asks for `network`.
CLOCK = {"network": "checked against the network's time",
         "own": "the Orin's own time, common to the boards but not checked: the updater refuses every signed statement",
         "own-step": "the Orin's own time, and known to be off: the updater refuses every signed statement until a boot with the network",
         "unsynced": "not in step with the source it follows"}
TIME_GATE, RECONCILE = "sdv-time-gate.service", "ota-reconcile.service"
RECONCILE_ENV = Path("/etc/sdv-local/ota-reconcile.env")          # its arguments, by sdv/ota/install-reconcile.sh; every login may read it.
# An application with a place of its own has such a unit too, ota-reconcile-NAME.service with ota-reconcile-NAME.env (reconcile_units)
PROC, NET, HOSTS = Path("/proc"), Path("/sys/class/net"), Path("/etc/hosts")
RUN_ENV, PART_ENV = "SDV_VEHICLE_RUN", "SDV_VEHICLE_PART"
APP_CONTAINER = "sdv-ota-app"      # and -NAME, for an application with a place of its own
APP_LABEL = "sdv.ota.app"          # sdv/ota's, on the app container
STACK_LABEL, TAP_LABEL, ADB_LABEL, ADB_NAME = "sdv.stack.run", "sdv.aaos.tap", "sdv.aaos.adb", "sdv-aaos-adb"
MOTION_LABEL = "sdv.aaos.motion"          # car_motion.LABEL: the cockpit agent's own reader of the speed and the gear
AGENT_UNIT = "sdv-cockpit-agent"
VCAN = "vcan0"
BROKER_PORT, FEED_PORT, BACKUP_PORT, SCENE_PORT, DISPLAY_PORT = 55555, 7190, 7193, 7194, 8080
PC_BRIDGE_SERIAL = "emulator-5554"          # role pc: vhal_launch.py takes an emulator's serial, not a board's

# Design values, all of them: bounds for a person who waits and reads, not timings of anything.
FRESH_S = 6.0               # the age of the witness's last value
SET_BACK_S = -2.0           # a file further ahead of the clock than this was written before the clock was set back
PUSH_S = 45.0               # sdv-cockpit-push's last line: it sends at least every 10 s
SETTLE_S = 1.5              # a part with no answer of its own must run so long
READY_S = 120.0             # a part's answer after its start
STACK_S = 1200.0            # the stack's own start
STOP_S = 45.0               # a part's end after SIGTERM
TURN_S = 0.6                # a sender's loop turns more than once in it
GAP_S = 0.1                 # between two plays of the drive
PLAYER_S = 20.0             # a player younger than this may not have sent its first frame yet
BOOT_S = 900.0              # a boot's wait for Docker, the network and the clock, all together
BOOT_LOOK_S = 5.0           # between two looks of that wait
BRIDGE_S = 180.0            # the bridge's tries are not spent before the Pi 5 has answered for so long: it opens its port before its boot is complete
ADB_S = 5.0                 # one short word of adb's
LEFT_S = 5.0                # what a part that ended left running has so long to end after SIGTERM, before a new one is started
SLOW_LOOK_S = 5.0           # `watch` asks Docker and systemd no more often
VSS_AUTH_REQUIRED = False                         # without vss_auth_required in the config a start needs no token deployment
VSS_LAUNCHER = "/vss-auth/token_run.py"          # sdv/vssauth/vss_auth.py's IN_LAUNCHER: there only with the token check
NO_VALUE = 3                # sdv/stack/witness.py --has
RECONCILE_S = 1200.0        # the updater's boot unit ends in it (its RuntimeMaxSec)
PLAYS = 40                  # the plays of one start of the player, so that a loop has no pause of a start
QUIET_S = 0.3               # vcan0 with no frame for so long: the player is between two starts. Longer than GAP_S
PAUSE_S = 0.5               # between two starts of a looped program, so vcan0's silence there. Longer than QUIET_S, with room for a late look
STATE_WAITS = "drive-state.waits"   # the same for the drive's state
STREET_WAITS = "scene.waits"  # in RUN: the scene's wrapper watches vcan0 and has seen it silent, so the player may start
PLAY_BEGAN = "play.began"     # in RUN: when the player that plays now sent its first frame, on the monotonic clock in ns, by a wrapper that saw it
BUS_LOST = 75                    # a wrapper's exit status: vcan0 went from under its program (sysexits.h's EX_TEMPFAIL)
BEAT_MAX_MS = 300                # sdv-drive-state's HEARTBEAT_MAX_NS: a longer silence of the heartbeat ends what was said before it
AT_WORK = "an `up` or a `down` is at work: look again when it has ended"
STARTED_AGAIN = "vehicle: ---- started again"          # in a part's log: what stands before it is another process's word
STREET_MAX_BYTES = 256 << 20     # sdv-scene-send's bound for its recording (FILE_MAX_BYTES)

# The drive comes as soon as the stack is up: the updater's boot unit judges the app by then, and an app without inputs fails.
# Only the scene and the drive's state come before it: they may wait for a start of the player, which plays the log PLAYS times before
# the next. The drive's state (whether the automation has the car) is a needed part: without it nobody knows that the car is parked.
# `watch` is the last: it starts the others again when they end, so it comes when all are there, and `down` ends it before any of them.
PARTS = ("stack", "connector", "keeper", "scene", "drive-state", "drive", "car-state", "feed", "backup", "display", "adb-server", "bridge", "agent",
         "push", "watch")
COCKPIT_PARTS = ("adb-server", "bridge", "agent", "push")
# Rows that tell of the values' source or of the CAN provider, not of the part itself (Vehicle.hangs)
NO_VALUES = "no fresh values reach the databroker"
NO_FRAMES = "no CAN frames come in, so it sends empty ones"
NO_FRESH_PAGE = "its page answers, but it has no fresh values"
SET_BACK = "the clock was set back, so the age of"
TOO_EARLY = "its start waits, as the last one was less than %d s ago" % owner.startstamp.limits.START_SPACING_S
LOST_PI5 = "it lost the Pi 5 and tries again"
NO_TWIN = ("it cannot reach the twin yet and tries again", "it has no connection to the twin")
LINK_FILE, LINK_MAX_AGE_S = "cloud-link.json", 30.0          # sdv/connector/connector.py writes it; sdv-cockpit-push takes the same age
HOST_NET = "its databroker has the host's network, so after an end its port is held for a minute"          # stack.py, own_net
OPTIONAL = ("car-state", "feed", "backup", "scene", "display", "cockpit", "drive")
# The databroker's token switch: the clients started here with no start script of their own, by the switch's names.
TOKEN_CLIENTS = {"drive-state": "drive-state", "display": "display-egress", "push": "cockpit-push"}

# A measuring run's own programs, by the names this repo gives them; Linux's numbers of the real-time policies looked for.
MEASURING = re.compile(r"cyclictest|chrt|latency_probe\.py|ipcbench_client\.py|run-[a-z0-9-]+\.sh")
REAL_TIME = {1: "SCHED_FIFO", 2: "SCHED_RR", 6: "SCHED_DEADLINE"}
# The Orin's own real-time threads outside the kernel, as program/thread: they run at all times and belong to no measurement.
# Both names must fit, and the thread must not be the program's main one: a program that only calls itself so is no exception.
# The config's `standing` adds pairs, a main thread's too.
STANDING = {"rtkit-daemon/rtkit-daemon": "the system service that gives audio programs their priority: the thread that watches them",
            "pipewire/pw-data-loop": "the sound server of the login's desktop session",
            "pipewire-pulse/pw-data-loop": "the same, for PulseAudio's programs",
            "wireplumber/pw-data-loop": "the same session's manager of sound devices"}

WRAP = ('b=$1; shift; "$@" >>"$b.log" 2>&1 </dev/null & c=$!; echo "$c" >"$b.new"; mv "$b.new" "$b.pid"; '
        'wait "$c"; echo "$?" >"$b.rc"')          # /bin/sh -c: it keeps the part's exit status once `up` has ended


class VehicleError(Exception):
    """The command cannot go on; the message says why and holds no value of the config."""


class State(NamedTuple):
    name: str
    word: str          # live, off or failed
    why: str


# --- the config file -------------------------------------------------------------------------------------------------

def _path(v: Any) -> bool:
    return isinstance(v, str) and v.startswith("/") and "\0" not in v and ":" not in v and "," not in v


def _address(v: Any) -> bool:
    try:
        a = ipaddress.IPv4Address(v) if isinstance(v, str) else None
    except ValueError:
        return False
    return a is not None and (a.is_loopback or any(a in ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))


def _cpus(v: Any) -> bool:
    return isinstance(v, str) and re.fullmatch(r"(0|[1-9][0-9]*)(,(0|[1-9][0-9]*))*", v) is not None


def one_of(*words: str) -> Callable[[Any], bool]:
    return lambda v: isinstance(v, str) and v in words


Rule = Tuple[bool, Callable[[Any], bool], str]          # needed, the check, what it must be
SUPERVISORS = ("cl-super", "lifecycle")     # score-start.sh's FEED_SUPER, the default first; lifecycle is S-CORE's launch manager
PATH, NEED_PATH = (False, _path, "an absolute path"), (True, _path, "an absolute path")
SECTIONS: Dict[str, Dict[str, Rule]] = {
    "": {"format": (True, lambda v: v == 1 and v is not True, "1"), "role": (True, one_of("orin", "pc"), "orin or pc"),
         "cpus": (True, _cpus, "a CPU list N[,N...]"), "bin": NEED_PATH,
         "vss_auth": (False, lambda v: isinstance(v, str) and re.fullmatch(r"(?:/[A-Za-z0-9_.@-]+)+", v) is not None,
                      "an absolute path of letters, digits and _ . @ -"),          # as stack.py and ota_lite.py take it
         "vss_auth_required": (False, lambda v: isinstance(v, bool), "true or false"),
         "standing": (False, lambda v: isinstance(v, list)
                      and all(isinstance(n, str) and re.fullmatch(r"[\w.:+-]{1,15}/[\w.:+-]{1,15}", n) for n in v),
                      "a list of PROGRAM/THREAD, each name 15 characters at most")},
    "addresses": {"orin": (True, _address, "a loopback or private IPv4 address"),
                  "pi4": (True, _address, "a loopback or private IPv4 address"),
                  "pi4_guest": (False, _address, "a loopback or private IPv4 address"),
                  "laptops": (False, lambda v: isinstance(v, list) and 1 <= len(v) <= 4 and all(map(_address, v)),
                              "one to four private IPv4 addresses")},
    "stack": {"venv": NEED_PATH, "recording": NEED_PATH, "images": (True, one_of("loaded", "build"), "loaded or build"), "cache": PATH,
              "after_start": (False, lambda v: isinstance(v, str) and v.startswith("/"), "a command that begins with an absolute path"),
              "app_signals": (False, lambda v: isinstance(v, str) and re.fullmatch(r"[a-z0-9-]+(,[a-z0-9-]+)*", v) is not None,
                              "app names with commas")},
    "feed": {"kind": (True, one_of("python", "score"), "python or score"), "venv": PATH, "score_dir": PATH,
             "supervisor": (False, one_of(*SUPERVISORS), " or ".join(SUPERVISORS)),
             "drive_state": (False, lambda v: isinstance(v, bool), "true or false")},
    "drive_state": {"recording": PATH, "node": PATH},
    "car_state": {"state_dir": NEED_PATH, "simulate": (False, one_of("range", "temp", "range,temp"), "range, temp or range,temp")},
    "scene": {"map_file": NEED_PATH, "pack": NEED_PATH, "recording": NEED_PATH,
              "utc_offset_min": (True, lambda v: type(v) is int and -720 <= v <= 840, "whole minutes in -720..840")},
    "cockpit": {"serial_file": NEED_PATH, "state_dir": NEED_PATH, "adb": PATH, "status_file": PATH, "answer_dir": PATH,
                "wishes": (False, lambda v: isinstance(v, bool), "true or false")},
    "connector": {"device_dir": NEED_PATH, "spool_dir": PATH, "status_dir": PATH},
}
NEEDED = ("addresses", "stack", "feed", "drive_state")


def check_config(doc: Any) -> Dict[str, Any]:
    """The document when it is right; VehicleError naming every fault by its key, never by its value."""
    if not isinstance(doc, dict):
        raise VehicleError("the config is not one JSON object")
    bad: List[str] = []
    for name, rules in SECTIONS.items():
        part = {k: v for k, v in doc.items() if k not in SECTIONS} if name == "" else doc.get(name)
        if part is None:
            if name in NEEDED:
                bad.append("%s is missing" % name)
            continue
        if not isinstance(part, dict):
            bad.append("%s is not an object" % name)
            continue
        dot = name + "." if name else ""
        unknown = len(set(part) - set(rules))
        if unknown:
            bad.append("%s holds %d unknown key%s" % (name or "the config", unknown, "" if unknown == 1 else "s"))
        for key, (needed, ok, what) in rules.items():
            if key not in part:
                if needed:
                    bad.append("%s%s is missing" % (dot, key))
            elif not ok(part[key]):
                bad.append("%s%s is not %s" % (dot, key, what))
    if not bad:
        if doc["feed"]["kind"] == "python" and "venv" not in doc["feed"]:
            bad.append("feed.venv is missing: the python feeder's")
        if doc["feed"]["kind"] == "score" and "score_dir" not in doc["feed"]:
            bad.append("feed.score_dir is missing: the S-CORE feeder's deploy set")
        if doc["feed"]["kind"] != "score" and "supervisor" in doc["feed"]:
            bad.append("feed.supervisor is for feed.kind score: the python feeder has none")
        if len(doc["drive_state"]) != 1:
            bad.append("drive_state names one source: recording, sdv-drive-state's lines of this drive, or node, the start line beside Autoware")
        if "cockpit" in doc and (doc["role"] == "pc") != ("adb" in doc["cockpit"]):
            bad.append("cockpit.adb is for role pc, and needed there: on the Orin adb is sdv/aaos/orin-adb")
        if "answer_dir" in doc.get("cockpit", {}) and "status_file" not in doc["cockpit"]:
            bad.append("cockpit.answer_dir needs cockpit.status_file: the update to answer lies beside it")
        if ("spool_dir" in doc.get("connector", {})) != ("status_dir" in doc.get("connector", {})):
            bad.append("connector.spool_dir and connector.status_dir go together")
        if doc["addresses"].get("pi4_guest") == doc["addresses"]["pi4"]:          # the feeder takes no address twice
            bad.append("addresses.pi4_guest is addresses.pi4: the guest has an address of its own")
    if bad:
        raise VehicleError("the config is refused: " + "; ".join(bad))
    return dict(doc)


def _once(pairs: List[Tuple[str, Any]]) -> Dict[str, Any]:
    if len({k for k, _ in pairs}) != len(pairs):
        raise ValueError("a key twice")
    return dict(pairs)


def read_config(path: Path) -> Dict[str, Any]:
    """The config of a file that is this login's only and lies outside the repo."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as exc:
        raise VehicleError("the config file cannot be opened (%s)" % (exc.strerror or "error")) from None
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
            raise VehicleError("the config file must be a regular file of this login's only (mode 0600)")
        if REPO in path.resolve().parents:
            raise VehicleError("the config file lies inside the repo: it holds addresses, so it stays outside")
        try:
            doc = json.loads(f.read(1 << 20).decode("utf-8"), object_pairs_hook=_once)
        except (ValueError, RecursionError):
            raise VehicleError("the config file is not JSON, or holds a key twice") from None
    return check_config(doc)


# --- words that are safe to print --------------------------------------------------------------------------------------

def _strings(v: Any) -> Iterator[str]:
    if isinstance(v, dict):
        for x in v.values():
            yield from _strings(x)
    elif isinstance(v, list):
        for x in v:
            yield from _strings(x)
    elif isinstance(v, str):
        yield v


def _hosts() -> Iterator[str]:
    """The names this host knows hosts by: its own, and /etc/hosts' but the ones every host has."""
    yield socket.gethostname()
    try:
        for ln in HOSTS.read_text(encoding="utf-8", errors="replace").splitlines():
            yield from ln.partition("#")[0].split()[1:]
    except OSError:
        pass


def _colons(m: "re.Match[str]") -> str:
    """A word with colons: an address when it is an IPv6 one or a MAC, else as it was (a time of day, a::b)."""
    text = m.group(0)
    word = text.rstrip(":") if not text.endswith("::") else text
    try:
        ipaddress.IPv6Address(word.partition("%")[0])
    except ValueError:
        if word.count(":") < 3:
            return text
    return "<address>" + text[len(word):]


def redact(text: str, conf: Optional[Dict[str, Any]] = None) -> str:
    """text without the config's addresses and paths, any other address but 127.*, any other absolute path, this login and the
    hosts' names. A path with spaces goes as far as it can be told from the words after it: to its quote, or to the last word
    with a slash or a file's ending."""
    for v in sorted(set(_strings(conf or {})), key=len, reverse=True):
        if v.startswith("/"):
            text = text.replace(v, "/<path>/")
        elif _address(v):
            text = re.sub(r"(?<![\d.])%s(?!\d)" % re.escape(v), "<address>", text)
    text = re.sub(r"""(["'])(?:~|[A-Za-z]:)?[/\\][^"']*\1""", r"\1<path>\1", text)
    text = re.sub(r"(?<![\w.])[A-Za-z]:\\\S+", "<path>", text)
    word = r"[\w.@+~<>-]"
    text = re.sub(r"(?<![\w.<])~?/(?:%s+/+)+%s*(?: (?:%s+(?:/%s*)+|[\w-]+\.[a-z0-9]{1,5}\b))*" % (word, word, word, word), "<path>", text)
    text = re.sub(r"(?<![\d.])(?!127\.)\d{1,3}(?:\.\d{1,3}){3}(?!\d)", "<address>", text)
    text = re.sub(r"(?i)(?<![\w:])[0-9a-f]{0,4}:[0-9a-f]{0,4}:[0-9a-f:.]*(?:%[\w.-]+)?(?!\w)", _colons, text)
    text = re.sub(r"[\w.-]+@[\w-][\w.-]*", "<host>", text)
    text = re.sub(r"(?i)\b[\w-]+(?:\.[\w-]+)*\.(?:lan|local|localdomain|home|internal|box)\b", "<host>", text)
    for name in sorted({h for h in _hosts() if h and not re.match(r"localhost|ip6-", h)}, key=len, reverse=True):
        text = re.sub(r"(?<![\w-])%s(?![\w-])" % re.escape(name), "<host>", text)
    login = pwd.getpwuid(os.getuid()).pw_name
    return re.sub(r"(?<![\w./-])%s(?![\w./-])" % re.escape(login), "<login>", text)


def say(text: str, conf: Optional[Dict[str, Any]] = None) -> None:
    print("vehicle: " + redact(text, conf), flush=True)


# --- the run's file ---------------------------------------------------------------------------------------------------

def write_json(path: Path, doc: Any) -> None:
    new = path.with_name(path.name + ".new")
    fd = os.open(new, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(doc, f, indent=1)
        f.flush()
        os.fsync(f.fileno())
    os.replace(new, path)
    fd = os.open(path.parent, os.O_RDONLY)          # the name too must be on the disk before what it speaks of starts
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def read_run() -> Optional[Dict[str, Any]]:
    """run.json, or None when there is none. One that cannot be read is an error: what it named may still run."""
    if not (STATE / "run.json").exists():
        return None
    run = read_json(STATE / "run.json")
    if not isinstance(run, dict) or not re.fullmatch(r"[0-9a-f]{12}", str(run.get("word"))) or not isinstance(run.get("config"), dict):
        raise VehicleError("the run's file cannot be read, so what the run started is not known: nothing is touched")
    return run


def save_run(run: Dict[str, Any]) -> None:
    write_json(STATE / "run.json", run)


def boot_id() -> str:
    try:
        return (PROC / "sys/kernel/random/boot_id").read_text(encoding="ascii").strip()
    except OSError:
        return ""


def boot() -> vehicle_boot.Boot:
    return vehicle_boot.Boot(USER_UNITS, STATE, pwd.getpwuid(os.getuid()).pw_name, quiet)


def lock() -> Any:
    """One up or down at a time. The parts do not inherit the lock."""
    STATE.mkdir(parents=True, exist_ok=True, mode=0o700)
    f = open(STATE / "lock", "a", encoding="ascii")
    for again_s in (0.1, 0.1, None):          # `status` takes it for a moment, to see whether it is held
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return f
        except OSError:
            if again_s is not None:
                time.sleep(again_s)
    f.close()
    raise VehicleError("another up or down is at work")


# --- processes and containers -------------------------------------------------------------------------------------------

def own_processes(word: str, part: Optional[str] = None) -> Set[int]:
    """The processes that carry this run's word in their environment, of one part or of all, and what they started: S-CORE's launch
    manager gives its programs an environment of their own. A zombie has none. What `watch` started again is not `watch`: it is a part of
    its own."""
    want = {("%s=%s" % (RUN_ENV, word)).encode()} | ({("%s=%s" % (PART_ENV, part)).encode()} if part else set())
    found: Set[int] = set()
    children: Dict[int, List[int]] = {}
    for d in PROC.iterdir():
        if d.name.isdigit() and int(d.name) != os.getpid():
            stat = stat_of(d / "stat")
            if len(stat) > 1 and stat[0] != "Z":
                children.setdefault(int(stat[1]), []).append(int(d.name))
            try:
                if want <= set((d / "environ").read_bytes().split(b"\0")):
                    found.add(int(d.name))
            except OSError:
                pass
    look = list(found) if part != "watch" else []
    while look:
        new = [pid for pid in children.get(look.pop(), []) if pid not in found]
        found.update(new)
        look += new
    return found


def send(pids: Set[int], sig: int) -> None:
    for pid in pids:
        try:
            os.kill(pid, sig)
        except (ProcessLookupError, PermissionError):          # gone, or its number is another's by now
            pass


def quiet(argv: Sequence[Any], timeout: float = 30.0, env: Optional[Dict[str, str]] = None) -> Tuple[int, str]:
    """(exit status, stdout) of a short command; (-1, "") when it cannot be run or gives no answer in time."""
    try:
        p = subprocess.run([str(a) for a in argv], stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace",
                           timeout=timeout, check=False, env=env)
    except (OSError, subprocess.TimeoutExpired):
        return -1, ""
    return p.returncode, p.stdout


def containers(*filters: str) -> List[Dict[str, str]]:
    """Every container, running or not, that the filters take. VehicleError when Docker gives no answer: silence is not `none`."""
    fields = ("id", "name", "state", "run", "adb", "launcher", "net")
    fmt = "\t".join(["{{.ID}}", "{{.Names}}", "{{.State}}", '{{.Label "%s"}}' % STACK_LABEL, '{{.Label "%s"}}' % ADB_LABEL,
                     '{{.Label "%s"}}' % vhal_launch.LAUNCHER_LABEL, "{{.Networks}}"])
    rc, out = quiet(["docker", "ps", "-a", "--no-trunc", *[w for f in filters for w in ("--filter", f)], "--format", fmt], 60)
    if rc != 0:
        raise VehicleError("Docker does not answer")
    return [dict(zip(fields, ln.split("\t"))) for ln in out.splitlines() if ln]


def own_stack(word: str) -> List[Dict[str, str]]:
    """The stack's containers of this run: the label is <date>-vehicle-<word>/up."""
    return [c for c in containers("label=" + STACK_LABEL) if ("-vehicle-%s/" % word) in c["run"]]


def witness_of(stack: Sequence[Dict[str, str]]) -> Optional[Dict[str, str]]:
    return next((c for c in stack if "witness" in c["name"] and c["state"] == "running"), None)


def adb_server() -> Optional[Dict[str, str]]:
    return next((c for c in containers("name=^%s$" % ADB_NAME)), None)


def invocation() -> str:
    """The agent unit's invocation ID: one start of it, and no later one."""
    return quiet(["systemctl", "show", "-p", "InvocationID", "--value", AGENT_UNIT])[1].strip()


# --- what shows that a part works ---------------------------------------------------------------------------------------

def sockets_of(pids: Set[int]) -> Set[str]:
    out = set()
    for pid in pids:
        try:
            files = list((PROC / str(pid) / "fd").iterdir())
        except OSError:
            continue
        for f in files:
            try:
                link = os.readlink(f)
            except OSError:          # this one was closed since the list was read; the others count
                continue
            if link.startswith("socket:["):
                out.add(link[8:-1])
    return out


def connected(pids: Set[int], kind: str, port: int, host: str = "") -> bool:
    """One of pids holds a `kind` (tcp or udp) socket connected to that remote port, on `host` when given (state 01 for both)."""
    mine = sockets_of(pids)
    there = socket.inet_aton(host)[::-1].hex().upper() + ":" if host else ""          # as /proc/net writes it on the little-endian hosts
    for table in (kind, kind + "6"):
        try:
            lines = (PROC / "net" / table).read_text(encoding="ascii").splitlines()[1:]
        except OSError:
            continue
        for f in map(str.split, lines):
            if f[3] == "01" and f[9] in mine and int(f[2].rpartition(":")[2], 16) == port and f[2].startswith(there):
                return True
    return False


def owners(pids: Set[int], port: int) -> Set[int]:
    """Those of pids that hold the UDP socket to that remote port."""
    return {pid for pid in pids if connected({pid}, "udp", port)}


def comm_of(pid: int) -> str:
    """The program's name, "" when it is gone."""
    try:
        return (PROC / str(pid) / "comm").read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


def watch_notes() -> vehicle_watch.Notes:
    """What `watch` has written down about the parts, or `up` for it."""
    try:
        doc = json.loads((RUN / "watch.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def keep_notes(doc: vehicle_watch.Notes) -> None:
    new = RUN / "watch.new"
    new.write_text(json.dumps(doc), encoding="utf-8")
    os.replace(new, RUN / "watch.json")


def born_of(pid: int) -> str:
    """The start of a process, which with its number names it; "" when it is gone."""
    s = stat_of(PROC / str(pid) / "stat")
    return s[19] if len(s) > 19 and s[0] != "Z" else ""


def stat_of(path: Path) -> List[str]:
    """/proc's stat from its third field on (the state), [] when the process is gone."""
    try:
        return path.read_text(encoding="utf-8", errors="replace").rpartition(")")[2].split()
    except OSError:
        return []


def turns(pid: int) -> int:
    """How often the main thread of pid has run and waited again, -1 when it cannot be told."""
    try:
        text = (PROC / str(pid) / "task" / str(pid) / "status").read_text(encoding="utf-8", errors="replace")
        return int(text.partition("\nvoluntary_ctxt_switches:")[2].split()[0])
    except (OSError, ValueError, IndexError):
        return -1


def standing(pids: Set[int]) -> bool:
    """One of pids does not go on: its main thread has not run for TURN_S. A sender leaves no output that can be seen from here."""
    before = {pid: turns(pid) for pid in pids}
    time.sleep(TURN_S)
    return any(turns(pid) <= n for pid, n in before.items())


def measuring(orin: bool, standing_too: Sequence[str] = ()) -> List[str]:
    """The signs of a run that must not be disturbed. Everywhere: sdv/aaos's rule (vhal_launch.scan_processes). On the Orin
    also a program of this repo's measuring harnesses by its name, and a program with a real-time thread. Kernel threads
    are passed over (PF_KTHREAD), and so are the threads STANDING or the config names. Only /proc is read."""
    out = {why for _, why in vhal_launch.scan_processes(PROC)}
    usual = quiesce_markers(None)[0]          # the other place is said in words: redact() takes a path out
    out |= {"a measuring session's marker (%s%s)" % (m.name, ", in XDG_STATE_HOME" if m.name == usual.name and m != usual else "")
            for m in MARKERS if os.path.lexists(m)}
    if orin:
        for d in PROC.iterdir():
            head = stat_of(d / "stat") if d.name.isdigit() and int(d.name) != os.getpid() else []
            if len(head) < 39 or int(head[6]) & 0x00200000:
                continue
            try:
                argv = (d / "cmdline").read_bytes().decode("utf-8", "replace").split("\0")
                program = (d / "comm").read_text(encoding="utf-8", errors="replace").strip()
                tasks = [(t.name != d.name, (t / "comm").read_text(encoding="utf-8", errors="replace").strip(), stat_of(t / "stat"))
                         for t in (d / "task").iterdir()]
            except OSError:
                continue
            named = next((n for n in map(os.path.basename, argv[:4]) if MEASURING.fullmatch(n)), None)
            if named:
                out.add("a measuring program (%s)" % named)
            for further, name, t in tasks:
                pair = "%s/%s" % (program, name)
                if len(t) > 38 and int(t[38]) in REAL_TIME and not (further and pair in STANDING) and pair not in standing_too:
                    out.add("a program with a real-time thread (%s, thread %s, %s)" % (program, name, REAL_TIME[int(t[38])]))
    return ["a run that must not be disturbed: " + why for why in sorted(out)]


def vcan_index() -> Optional[int]:
    try:
        return int((NET / VCAN / "ifindex").read_text())
    except (OSError, ValueError):
        return None


def broker_answers(auth: Optional[str] = None) -> bool:
    """The databroker speaks: HTTP/2's first words get a SETTINGS frame back. No value is read and no call is made. With a token
    deployment (auth) it is the databroker only when it holds the key of that deployment's certificate (sdv/vssauth)."""
    try:
        with contextlib.ExitStack() as open_:
            s = open_.enter_context(socket.create_connection(("127.0.0.1", BROKER_PORT), timeout=3))
            if auth is not None:
                tls = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)          # it asks for a certificate and for the address in it
                tls.load_verify_locations(auth + "/broker/tls.pem")
                tls.set_alpn_protocols(["h2"])
                s = open_.enter_context(tls.wrap_socket(s, server_hostname="127.0.0.1"))
            s.sendall(b"PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n\0\0\0\x04\0\0\0\0\0")
            head = s.recv(9)
        return len(head) >= 4 and head[3] == 4
    except OSError:
        return False


def value_age(word: str) -> Optional[float]:
    """The seconds since the stack's witness last wrote (below 0: its file is ahead of the clock): it writes each value the CAN
    frames bring. At a size it renames its file and begins a new one, so for a moment only the renamed one is there."""
    for name in ("vss-witness.jsonl", "vss-witness.jsonl.1"):
        for log in (RUN / "runs").glob("*-vehicle-%s/up/%s" % (word, name)):
            try:
                return time.time() - log.stat().st_mtime
            except OSError:
                pass
    return None


def fresh(word: str) -> str:
    """"" when the databroker is getting values now, or why not."""
    age = value_age(word)
    if age is not None and age < SET_BACK_S:
        return SET_BACK + " its values is not known"
    return "" if age is not None and age <= FRESH_S else NO_VALUES


def frames_seen(wait: float = 0.5) -> bool:
    def count() -> int:
        try:
            return int((NET / VCAN / "statistics" / "rx_packets").read_text())
        except (OSError, ValueError):
            return -1
    before = count()
    time.sleep(wait)
    return before >= 0 and count() > before


def player_age(word: str) -> Optional[float]:
    """The seconds since the drive's player was started: its loop starts another one after PLAYS plays. None when there is none."""
    pids = own_processes(word, "drive")
    loop = main_pid("drive", pids)
    try:
        up = float((PROC / "uptime").read_text().split()[0])
        stats = [stat_of(PROC / str(pid) / "stat") for pid in pids]
        return next((up - int(s[19]) / os.sysconf("SC_CLK_TCK") for s in stats if len(s) > 19 and int(s[1]) == loop), None)
    except (OSError, ValueError, IndexError):
        return None


def player_is_new(word: str) -> bool:
    age = player_age(word)
    return age is not None and age < PLAYER_S


def play_began(word: str) -> Optional[int]:
    """When the play that goes on now began, by the file of the wrapper that saw its first frame. None when that was an earlier player's."""
    try:
        began = int((RUN / PLAY_BEGAN).read_text(encoding="ascii"))
    except (OSError, ValueError):
        return None
    age = player_age(word)
    return began if age is not None and age >= time.monotonic() - began / 1e9 else None


def frames_come(word: str) -> bool:
    """Whether the drive plays: six short looks, as the player pauses for a moment before it begins the log again, and more of them
    while the player is new."""
    end = time.monotonic() + PLAYER_S
    looks = 0
    while not frames_seen():
        looks += 1
        if looks >= 6 and (time.monotonic() >= end or not player_is_new(word)):
            return False
    return True


def display_code() -> int:
    """The Display's own answer: 200 with a fresh record, 503 with none, 0 when nothing answers."""
    c = http.client.HTTPConnection("127.0.0.1", DISPLAY_PORT, timeout=3)
    try:
        c.request("GET", "/telemetry")
        return c.getresponse().status
    except (OSError, http.client.HTTPException):
        return 0
    finally:
        c.close()


def log_lines(name: str) -> List[str]:
    """The end of a part's own log, of its last start only."""
    try:
        with open(RUN / "log" / (name + ".log"), "rb") as f:
            f.seek(max(0, f.seek(0, os.SEEK_END) - 65536))
            return [ln.strip() for ln in f.read().decode("utf-8", "replace").rpartition(STARTED_AGAIN)[2].splitlines() if ln.strip()]
    except OSError:
        return []


def utc(t: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


def last_with(lines: Sequence[str], *words: str) -> str:
    return next((ln for ln in reversed(lines) if any(w in ln for w in words)), "")


def ended(name: str) -> str:
    """Why a part's process is gone: its exit status and its last words."""
    try:
        rc = int((RUN / "log" / (name + ".rc")).read_text())
    except (OSError, ValueError):
        return "its process is gone and left no exit status"
    how = "it was ended by signal %d" % (rc - 128) if rc > 128 else "it ended with exit status %d" % rc
    words = log_lines(name)[-1:]
    return how + (": " + words[0][:200] if words and rc <= 128 else "")


def main_pid(name: str, pids: Set[int]) -> Optional[int]:
    """The part's own program: the process its wrapper wrote down, while it is one of this run's."""
    try:
        pid = int((RUN / "log" / (name + ".pid")).read_text())
    except (OSError, ValueError):
        return None
    return pid if pid in pids else None


# --- the parts ------------------------------------------------------------------------------------------------------------

class Vehicle:
    """One run: its config, its word, and per part the start line and the reading."""

    def __init__(self, run: Dict[str, Any]) -> None:
        self.run, self.word, self.conf = run, str(run["word"]), run["config"]
        self.orin = self.conf["role"] == "orin"
        self.bin = Path(self.conf["bin"])
        self.at = self.conf["addresses"]
        self.cockpit = self.conf.get("cockpit", {})
        self.adb = Path(self.cockpit.get("adb", SDV / "aaos" / "orin-adb"))
        self.report = COCKPIT_REPORT if self.orin else RUN / "report"
        self.desired = self.report.with_name("desired")               # the cloud's wishes for the cockpit, with cockpit.wishes
        self.wishes = self.cockpit.get("wishes", False)
        self._stack: Optional[List[Dict[str, str]]] = None
        self.asked: List[int] = []                                   # `watch` was asked to end: no start of it goes on
        self.left_out: Set[str] = set()                              # the parts whose tries are spent: a new start of the drive leaves them
        self.mains: Dict[str, Tuple[int, str]] = {}                  # per part its own program, by its number and its start
        self.trees: Dict[int, str] = {}                              # what the feed's supervisor started, the same way
        self.looked: Dict[str, Tuple[float, Optional[bool]]] = {}    # the last answers of Docker and systemd
        self.came = False                                            # frames have come on vcan0 (hangs)

    def say(self, text: str) -> None:
        say(text, self.conf)

    # the start lines

    def env(self, part: str) -> Dict[str, str]:
        """A part's environment: the caller's without anything that steers the vehicle's programs, then what the config says."""
        drop = ("SDV_", "FEED_", "SCORE_", "CARSTATE_", "DRIVE_", "ANDROID_", "PYTHON", "GRPC_")
        env = {k: v for k, v in os.environ.items() if not k.startswith(drop)}
        env.update({RUN_ENV: self.word, PART_ENV: part, "SDV_CONTAINER_CPUSET": self.conf["cpus"], "PYTHONDONTWRITEBYTECODE": "1",
                    "PYTHONUNBUFFERED": "1"})
        env.update(self.token_env(part))
        return env

    def token_env(self, part: str) -> Dict[str, str]:
        """The databroker's token switch, in this one place: every part gets the deployment's directory (vss_auth), and a client
        with no start script of its own its token's file. No vss_auth: nothing is set, and every program starts as before."""
        auth = self.conf.get("vss_auth")
        if auth is None:
            return {}
        out = {"SDV_VSS_AUTH": auth}
        if tokens_required(self.conf):
            out["SDV_VSS_AUTH_REQUIRED"] = "1"
        if part in TOKEN_CLIENTS:
            out["SDV_VSS_TOKEN_FILE"] = "%s/%s/token" % (auth, TOKEN_CLIENTS[part])
        return out

    def stack_env(self) -> Dict[str, str]:
        s, env = self.conf["stack"], self.env("stack")
        env.update(SDV_HOST_ROLE=self.conf["role"], SDV_RECORDING=s["recording"], SDV_SIM_VENV=s["venv"], SDV_RUNS=str(RUN / "runs"))
        env["SDV_CONSENT_DIR"] = str(owner.make_dir(CONSENT))
        if self.orin:
            env["SDV_AFTER_START"] = "/bin/true"
        for key, name in (("cache", "SDV_CACHE"), ("after_start", "SDV_AFTER_START"), ("app_signals", "SDV_APP_SIGNALS")):
            if key in s:
                env[name] = s[key]
        if "connector" in self.run["parts"]:
            c, pins = self.conf["connector"], json.loads((SDV / "stack" / "images.json").read_text(encoding="utf-8"))
            env.update(SDV_CONNECTOR_IMAGE=pins["connector"]["arm64" if self.orin else "amd64"]["id"], SDV_DEVICE_DIR=c["device_dir"])
            if "spool_dir" in c:
                env.update(SDV_SPOOL_DIR=c["spool_dir"], SDV_STATUS_DIR=c["status_dir"])
            if "agent" in self.run["parts"]:
                env["SDV_COCKPIT_REPORT_DIR"] = str(self.report)          # the connector sends of it what the consent lets through
                if self.wishes:
                    env.update(SDV_COCKPIT_DESIRED_DIR=str(self.desired), SDV_COCKPIT_DOWNLINK="1")
        return env

    def make_report_dir(self) -> None:
        """The agent's report directory, and with cockpit.wishes the wishes', before the stack: the connector mounts them, and the
        agent starts later. On the Orin they are under /run, empty after a boot; they are made as sdv-cockpit-orin makes them, which
        then finds them there."""
        dirs = [self.report] + ([self.desired] if self.wishes else [])
        if not self.orin:
            for d in dirs:
                d.mkdir(parents=True, exist_ok=True)
            return
        for d in (self.report.parent, *dirs):
            argv = ["sudo", "-n", "install", "-d", "-m", "0700", "-o", str(os.getuid()), "-g", str(os.getgid()), str(d)]
            if quiet(argv)[0] != 0:
                raise VehicleError("the cockpit agent's directories could not be made (sudo -n install -d)")

    def stack_argv(self) -> List[str]:
        s = self.conf["stack"]
        return ([s["venv"] + "/bin/python", str(SDV / "stack" / "stack.py"), "up", "--feed", "vcan", "--app", "external", "--standing", "--images",
                 s["images"], "--name", "vehicle-" + self.word] + (["--connector"] if "connector" in self.run["parts"] else []))

    def line(self, part: str) -> Tuple[List[str], Dict[str, str]]:
        """(argv, environment) of a part that is a process of this run's."""
        env, at = self.env(part), self.at
        pin = ["taskset", "-c", self.conf["cpus"]]
        here = [sys.executable, "-B", str(SELF)]
        if part == "keeper":
            (label,) = {c["run"] for c in own_stack(self.word)}
            after = shlex.split(self.stack_env().get("SDV_AFTER_START", ""))
            return [*pin, str(self.bin / "sdv-stack-keeper"), "--run", label, "--databroker", "127.0.0.1:%d" % BROKER_PORT, "--can", VCAN,
                    *(["--auth", self.conf["vss_auth"], "--renew", str(SDV / "vssauth" / "vss_auth.py")] if "vss_auth" in self.conf else []),
                    *(["--after-start", *after] if after else [])], env
        if part == "drive-state":
            c, program = self.conf["drive_state"], str(self.bin / "sdv-drive-state")
            if "node" in c:                               # its stdout is the pipe; the end of either ends the part
                env["DRIVE_BIN"] = program
                return ["sh", "-c", '"$1" | sh "$2"', "drive-state", c["node"], str(SDV / "cpp" / "drivestate" / "drive-state-start.sh")], env
            played = "drive" in self.run["parts"]
            return [*here, *(["_beside", "--untimed", str(RUN / STATE_WAITS)] if played else ["_again"]), *pin, program, "replay", "--recording",
                    str(RUN / "drive-state.jsonl") if played else c["recording"], "--databroker", "127.0.0.1:%d" % BROKER_PORT], env
        if part == "car-state":
            c = self.conf["car_state"]
            env.update(CARSTATE_BIN=str(self.bin / "sdv-car-state"), CARSTATE_STATE_DIR=c["state_dir"], CARSTATE_SIMULATE=c.get("simulate", ""))
            return ["sh", str(SDV / "cpp" / "carstate" / "car-state-start.sh")], env
        if part == "feed":
            f = self.conf["feed"]
            env.update(FEED_BIND=at["orin"], FEED_TO=at["pi4"])
            if "pi4_guest" in at:                         # its vehicle view listens for the same feed
                env["FEED_TO2"] = at["pi4_guest"]
            if f["kind"] == "score":
                env.update({"SCORE_DRIVE_STATE": "1"} if f.get("drive_state") else {}, FEED_SUPER=f.get("supervisor", SUPERVISORS[0]))
                return ["sh", f["score_dir"] + "/score-start.sh"], env
            env["FEED_VENV"] = f["venv"]
            return (["sh", str(SDV / "cluster" / "feeder-start.sh"), "--feed", "v2"] + (["--drive-state"] if f.get("drive_state") else [])), env
        if part == "backup":
            return [*pin, str(self.bin / "sdv-cluster-backup"), "--can", VCAN, "--bind", at["orin"], "--to", at["pi4"]], env
        if part == "scene":
            c = self.conf["scene"]
            played = "drive" in self.run["parts"]          # with no drive here the street goes by itself
            return [*here, *(["_beside", str(RUN / STREET_WAITS)] if played else ["_again"]), *pin, str(self.bin / "sdv-scene-send"),
                    "--map-file", c["map_file"], "--pack", c["pack"], "--recording", str(RUN / "scene.jsonl") if played else c["recording"],
                    "--bind", at["orin"], "--to", at["pi4"], "--utc-offset-min", str(c["utc_offset_min"])], env
        if part == "display":
            to = [w for a in at["laptops"] for w in ("--client", a)] if "laptops" in at else []
            return [*pin, str(self.bin / "sdv-display-egress"), "--pages", str(SDV / "display"), "--port", str(DISPLAY_PORT), "--drive-state",
                    *(["--pi4-echo", at["pi4"]] if self.orin else []),      # the board alone: its cluster is not known without cl-sign
                    *(["--cockpit-report", str(self.report / "report.json")] if "agent" in self.run["parts"] else []),
                    *(["--bind", at["orin"], *to] if to else [])], env
        serial = ["--serial-file", self.cockpit.get("serial_file", "")]
        if part == "bridge":
            if self.orin:
                return ["python3", "-B", str(SDV / "aaos" / "vhal_orin.py"), "--beside", "demo", *serial], env
            return ["python3", "-B", str(SDV / "aaos" / "vhal_launch.py"), "--beside", "demo", "--serial", PC_BRIDGE_SERIAL, "--adb",
                    str(self.adb)], env
        if part == "agent" and not self.orin:
            return ["python3", "-B", str(SDV / "aaos" / "cockpit_agent.py"), *serial, "--state-dir", self.cockpit["state_dir"], "--report-dir",
                    str(self.report), "--adb", str(self.adb),
                    *(["--downlink", "apply", "--desired-dir", str(self.desired)] if self.wishes else [])], env
        if part == "push":
            status = ["--status", self.cockpit["status_file"]] if "status_file" in self.cockpit else []
            if "connector" in self.run["parts"] and "spool_dir" in self.conf["connector"]:         # the connector's own word on its link
                status += ["--cloud", self.conf["connector"]["spool_dir"] + "/" + LINK_FILE]
            if "answer_dir" in self.cockpit:              # the user is told of an update, and the answer goes to the updater
                status += ["--update", str(Path(self.cockpit["status_file"]).with_name("update.json")), "--answer",
                           self.cockpit["answer_dir"] + "/update-answer.json"]
            return [*pin, str(self.bin / "sdv-cockpit-push"), "run", *serial, "--adb", str(self.adb), "--app-status",
                    str(self.bin / "sdv-app-status"), "--report", str(self.report / "report.json"), *status], env
        if part == "drive":
            return [*here, "_again", "--plays", *pin, self.conf["stack"]["venv"] + "/bin/python", "-B", str(SDV / "vehicle" / "play.py"), VCAN,
                    str(RUN / "drive.log")], env
        if part == "watch":
            return [*here, "_watch"], env
        raise AssertionError(part)

    def cockpit_orin(self, *words: str) -> List[str]:
        reads = words[1] == "start" or words == ("server", "status")     # these read this tree's sdv/aaos; `bin` may be elsewhere
        return [str(self.bin / "sdv-cockpit-orin"), *words, *(["--tree", str(REPO)] if reads else [])]

    # starting

    def step(self, part: str, argv: Sequence[str], env: Dict[str, str], timeout: float) -> None:
        """Run a start line that ends by itself, its output in the part's log."""
        with open(RUN / "log" / (part + ".log"), "ab") as f:
            p = subprocess.Popen(list(argv), stdin=subprocess.DEVNULL, stdout=f, stderr=subprocess.STDOUT, env=env, cwd=str(REPO),
                                 start_new_session=True)
        end = time.monotonic() + timeout
        while (rc := p.poll()) is None:
            if self.asked or time.monotonic() >= end:
                raise VehicleError("%s: its start was cut off" % part if self.asked else "%s gave no answer in time" % part)
            time.sleep(0.05)
        if rc != 0:
            raise VehicleError("%s did not start, exit status %d: %s" % (part, rc, " | ".join(log_lines(part)[-4:])[-600:]))

    def launch(self, part: str, joins: Optional[int] = None) -> None:
        """The part's process, under a wrapper that writes down its number and its exit status. joins: play_began(), for one that
        goes with a play under way."""
        argv, env = self.line(part)
        if joins is not None:
            at = argv.index("_beside") + 1
            argv[at:at] = ["--join", str(joins)]
        subprocess.Popen(["/bin/sh", "-c", WRAP, "sdv-vehicle", str(RUN / "log" / part), *argv], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env, cwd=str(REPO), start_new_session=True)
        end = time.monotonic() + LEFT_S
        while not any((RUN / "log" / (part + e)).exists() for e in (".pid", ".rc")) and time.monotonic() < end:
            time.sleep(0.01)                              # until then nothing tells that it runs

    def spawn(self, part: str) -> None:
        self.launch(part)
        began = time.monotonic()
        while not self.is_up(part, time.monotonic() - began):
            if (RUN / "log" / (part + ".rc")).exists():
                raise VehicleError("%s did not start: %s" % (part, ended(part)))
            if time.monotonic() - began > READY_S:
                raise VehicleError("%s runs but did not come up: %s" % (part, (log_lines(part) or ["it said nothing"])[-1][:200]))
            time.sleep(0.25)

    def is_up(self, part: str, age: float) -> bool:
        """The start of a part is over: what it makes is there, or it has run for SETTLE_S."""
        if part == "bridge":                              # the tap comes only after the sink's checks on the Pi 5
            tap = containers("label=" + TAP_LABEL, "status=running")
            if tap:
                self.run["tap"] = tap[0]["id"]
                save_run(self.run)
            return bool(tap)
        if part == "display":
            return display_code() != 0
        if part == "agent":
            return (self.report / "report.json").exists()
        if part in ("connector", "adb-server"):           # `watch` asks: a container that runs, as there() has found
            return True
        return age >= SETTLE_S and main_pid(part, own_processes(self.word, part)) is not None

    def make_vcan(self) -> None:
        """vcan0 when there is none, with an index of this run's own, written down before it is made: stack.py finds it there."""
        if (NET / VCAN).exists():
            return
        self.run["vcan"] = 1_000_000 + secrets.randbelow(1_000_000_000)
        save_run(self.run)
        quiet(["sudo", "-n", "modprobe", "vcan"])
        quiet(["sudo", "-n", "ip", "link", "add", "dev", VCAN, "index", self.run["vcan"], "type", "vcan"])
        quiet(["sudo", "-n", "ip", "link", "set", "up", VCAN])
        if vcan_index() != self.run["vcan"]:
            raise VehicleError("%s could not be made (sudo -n ip link add)" % VCAN)

    def renew_tokens(self) -> None:
        """New tokens for this run, for as long as the deployment's were last given."""
        auth = self.conf["vss_auth"]
        issued, ends = token_times(auth)
        self.step("stack", [sys.executable, "-B", str(SDV / "vssauth" / "vss_auth.py"), "renew", auth, "--hours", repr((ends - issued) / 3600)],
                  self.env("stack"), READY_S)
        self.run["tokens_end"] = token_times(auth)[1]
        save_run(self.run)

    def tokens_end(self) -> Optional[int]:
        """When the run's tokens end: the deployment's last ones, which the keeper renews; not to be read, the ones the run began with."""
        end: Optional[int] = self.run.get("tokens_end")
        if end is None:
            return None
        try:
            return token_times(self.conf["vss_auth"])[1]
        except VehicleError:
            return end

    def start(self, part: str) -> None:
        if part == "connector":                           # the stack's own start brings it, or says why not
            if self.ask(part) is False:
                self.say("connector: %s: the vehicle starts without it, and `watch` starts it when it may" % self.fault(part))
                self.leave_to_watch(part, vehicle_watch.AGAIN)
            return
        self.say("starting %s" % part)
        if part == "stack":
            # asked again: stack.py up removes every stack it finds
            there = others_stack() + measuring(self.orin, self.conf.get("standing", ()))
            if there:
                raise VehicleError("; ".join(there))
            if "vss_auth" in self.conf:
                self.renew_tokens()
            self.make_vcan()
            if {"connector", "agent"} <= set(self.run["parts"]):
                self.make_report_dir()
            self.step(part, self.stack_argv(), self.stack_env(), STACK_S)
        elif part == "adb-server":
            found = adb_server()
            self.run["adb"] = None if found else "starting"
            save_run(self.run)
            self.step(part, self.cockpit_orin("server", "start", "--serial-file", self.cockpit["serial_file"]), self.env(part), READY_S)
            server = adb_server()
            if self.run["adb"] and server:
                self.run.update(adb=server["id"], adb_label=server["adb"])
                save_run(self.run)
        elif part == "agent" and self.orin:
            self.run["agent"] = "starting"
            save_run(self.run)
            self.step(part, self.cockpit_orin("agent", "start", "--serial-file", self.cockpit["serial_file"], "--state-dir",
                                              self.cockpit["state_dir"], "--cpus", self.conf["cpus"],
                                              *(["--downlink", "apply"] if self.wishes else [])), self.env(part), READY_S)
            self.run["agent"] = invocation()
            save_run(self.run)
        else:
            away = self.board_away(part) if part == "bridge" else ""
            if away:
                self.say("%s: bridge is started when that is over" % away)
                self.leave_to_watch(part, vehicle_watch.WAITS, why=away)
                return
            if part == "drive":
                for name, mark in self.beside():
                    self.waits(name, mark)
                (RUN / "drive.log").write_text(looped(can_log(self.conf).read_text(encoding="ascii"), PLAYS), encoding="ascii")
            if part == "drive-state" and "drive" in self.run["parts"] and "recording" in self.conf["drive_state"]:
                (RUN / STATE_WAITS).unlink(missing_ok=True)
                (RUN / "drive-state.jsonl").write_text(looped_state(self.conf, PLAYS), encoding="ascii")
            if part == "scene" and "drive" in self.run["parts"]:
                (RUN / STREET_WAITS).unlink(missing_ok=True)
                (RUN / "scene.jsonl").write_text(looped_scene(self.conf, PLAYS), encoding="ascii")
                if not scene_drive(self.conf):
                    self.say("scene.recording names no drive: only its length says that it is of the CAN log's")
            try:
                self.spawn(part)
            except VehicleError as exc:
                if part != "bridge" or not self.run.get("at_boot"):
                    raise
                self.say("%s: it is tried again" % exc)          # the Pi 5 may not have booted to the end yet
                self.clear(part)
                self.leave_to_watch(part, vehicle_watch.AGAIN)

    def beside(self) -> List[Tuple[str, str]]:
        """The parts that go with the player's start, each with the mark that says it waits for that."""
        if "drive" not in self.run["parts"]:
            return []
        return [(p, mark) for p, mark in (("scene", STREET_WAITS), ("drive-state", STATE_WAITS))
                if p in self.run["parts"] and (p == "scene" or "recording" in self.conf["drive_state"])]

    def waits(self, part: str, mark: str) -> None:
        """The street and the drive's state start with the player's first frame, so they must be watching by then. That takes two halves:
        PARTS starts them before the drive, and here the drive waits until the part's wrapper has said that it watches."""
        end = time.monotonic() + READY_S
        while not (RUN / mark).exists():
            if (RUN / "log" / (part + ".rc")).exists():
                raise VehicleError("the drive is not started: the %s, which waits for its first frame, is gone: %s" % (part, ended(part)))
            if time.monotonic() > end or self.asked:
                raise VehicleError("the drive is not started: the %s does not say that it waits for the first frame on %s" % (part, VCAN))
            time.sleep(0.05)

    # starting again: what vehicle_watch.Watch asks

    def leave_to_watch(self, part: str, word: str, **more: str) -> None:
        """`up` goes on without the part, and `watch` starts it."""
        keep_notes({**watch_notes(), part: {"word": word, "tries": 0, "times": 0, **more}})

    def board_waits(self) -> bool:
        """The bridge was left to `watch`."""
        return "bridge" in watch_notes()

    def board_away(self, part: str) -> str:
        """"" or what the part cannot start without and is away now. The senders to the Pi 4 start without it, and the agent and the push
        run on without the Pi 5 and try again by themselves: the bridge alone ends. The drive has vcan0 for its board."""
        if part == "drive":
            return "" if bus_is_up() else "%s is down" % VCAN
        serial = serial_of(self.cockpit["serial_file"]) if part == "bridge" else ""
        if ":" not in serial:
            return ""
        if not port_answers(serial, 1.0):
            return "the Pi 5 does not answer"
        return "adb does not reach the Pi 5" if adb_refuses(self.adb, serial) else ""

    def early(self, part: str) -> float:
        """How many seconds the connector may not start yet, by the stamp of this host's last start of one, whichever `up` that was of."""
        if part != "connector":
            return 0.0
        try:
            last = owner.startstamp.parse((CONNECTOR_STARTS / owner.startstamp.FILE).read_bytes())
        except OSError:
            return 0.0
        passed = time.time() - (last or 0) / 1000
        return max(0.0, vehicle_watch.SPACED[part] - passed) if passed >= 0 else 0.0          # one from the future: the stamp's own rule

    def not_its_own(self, part: str) -> bool:
        """The part's end came with a loss of vcan0."""
        if part != "drive":
            return False
        rc, end = RUN / "log" / (part + ".rc"), time.monotonic() + 1.0
        while not rc.exists() and time.monotonic() < end:
            time.sleep(0.01)                              # its wrapper writes it a moment after the end
        try:
            return int(rc.read_text()) == BUS_LOST
        except (OSError, ValueError):
            return False

    def there(self, part: str) -> Optional[bool]:
        """Whether the part runs; None when that cannot be told, or when it is another's by now."""
        if part not in ("connector", "adb-server") and not (part == "agent" and self.orin):
            return self.runs(part)
        at, word = self.looked.get(part, (0.0, None))
        if time.monotonic() - at >= SLOW_LOOK_S:
            word = self.ask(part)
            self.looked[part] = (time.monotonic(), word)
        return word

    def ask(self, part: str) -> Optional[bool]:
        if part == "agent":
            rc, out = quiet(["systemctl", "show", "-p", "InvocationID", "--value", AGENT_UNIT])
            return None if rc != 0 or out.strip() not in ("", self.run.get("agent")) else bool(out.strip())
        try:
            c = adb_server() if part == "adb-server" else self.connector()
        except VehicleError:
            return None
        return c is not None and c["state"] == "running"

    def connector(self) -> Optional[Dict[str, str]]:
        return next((c for c in own_stack(self.word) if "connector" in c["name"]), None)

    def runs(self, part: str) -> bool:
        try:
            pid = int((RUN / "log" / (part + ".pid")).read_text())
        except (OSError, ValueError):
            return False
        born = born_of(pid)
        if not born:
            return False
        if self.mains.get(part) != (pid, born):
            if pid not in own_processes(self.word, part):
                return False
            self.mains[part] = (pid, born)
        if part == "feed" and self.conf["feed"]["kind"] == "score" and time.monotonic() - self.looked.get(part, (0.0, None))[0] >= SLOW_LOOK_S:
            # S-CORE's launch manager gives its programs an environment of their own: once it is gone, nothing tells whose they are
            self.looked[part] = (time.monotonic(), None)
            self.trees = {p: born_of(p) for p in own_processes(self.word, part)}
        return True

    def ended(self, part: str) -> str:
        return ("its container ended" if part in ("connector", "adb-server") else "its unit ended" if part == "agent" and self.orin else ended(part))

    def final(self, part: str) -> str:
        """Why the part is not to be started again, "" for one that is: the keeper says itself when it gave up or has nothing left to keep."""
        last = "".join(log_lines(part)[-1:]) if part == "keeper" else ""
        return "it gave the databroker up" if "the tries are spent: the databroker" in last else (
            "the stack's containers were removed" if "containers were removed" in last else "")

    def clear(self, part: str) -> None:
        """Nothing of an ended part is left before the next one starts; VehicleError when something is."""
        def left() -> Set[int]:
            tree = self.trees if part == "feed" else {}
            return own_processes(self.word, part) | {p for p, born in tree.items() if born and born_of(p) == born}
        for sig, wait in ((0, 1.0), (signal.SIGTERM, LEFT_S), (signal.SIGKILL, 1.0)):          # first its wrapper writes down how it ended
            pids, end = left(), time.monotonic() + wait
            if sig:
                send(pids, sig)
            while pids and time.monotonic() < end:
                time.sleep(0.05)
                pids = left()
        if pids:
            raise VehicleError("%s: a process of the one before is left and does not end, so no second one is started" % part)
        if part == "bridge" and self.run.get("tap"):          # a launcher that was killed leaves its tap, and a new one would be taken for up by it
            quiet(["docker", "rm", "-f", self.run["tap"]], 60)
            if any(c["id"] == self.run["tap"] for c in containers("label=" + TAP_LABEL)):
                raise VehicleError("bridge: its tap is left and cannot be removed, so no second one is started")
            self.run["tap"] = None
            save_run(self.run)
        for ending in (".rc", ".pid"):
            (RUN / "log" / (part + ending)).unlink(missing_ok=True)
        with open(RUN / "log" / (part + ".log"), "a", encoding="utf-8") as f:
            f.write("\n%s\n" % STARTED_AGAIN)

    def went(self, part: str) -> None:
        """A part has ended. The drive takes the street and the recorded state with it: they go play by play with the player they saw
        begin, so without it they would tell of a drive that is over. They wait for the next one from now on."""
        if part != "drive":
            return
        (RUN / PLAY_BEGAN).unlink(missing_ok=True)
        for p, mark in self.beside():
            self.clear(p)
            if p not in self.left_out:
                (RUN / mark).unlink(missing_ok=True)
                self.launch(p)

    def restart(self, part: str) -> None:
        """Start an ended part again; whether it comes up is for there() and is_up() to tell. The street or the recorded state alone goes on in
        the play that is under way."""
        self.run = read_run() or self.run
        self.looked.pop(part, None)
        if part == "adb-server":
            left = self.stop_adb()
            if left:
                raise VehicleError("adb-server: the ended one cannot be removed")
            self.start(part)
        elif part == "agent" and self.orin:
            self.start(part)
        elif part == "connector":
            c = self.connector()
            try:
                CONNECTOR_STARTS.mkdir(parents=True, exist_ok=True)
                owner.startstamp.mark(CONNECTOR_STARTS, time.time_ns() // 1_000_000)
            except (OSError, owner.startstamp.StartRefused) as exc:
                raise VehicleError("connector: the stamp of its last start refuses this one: %s" % exc) from None
            if c is None or quiet(["docker", "start", c["id"]], 60)[0] != 0:
                raise VehicleError("connector: its container cannot be started")
            after = shlex.split(self.stack_env().get("SDV_AFTER_START", ""))
            if after:
                quiet([*after, c["name"]])
        else:
            self.clear(part)
            names = dict(self.beside())
            if part == "drive":
                for p, mark in names.items():
                    try:
                        if p not in self.left_out:
                            self.waits(p, mark)
                    except VehicleError:          # it has tries of its own, and does not keep the drive back
                        if self.asked:
                            raise
            elif part in names:
                (RUN / names[part]).unlink(missing_ok=True)
            self.launch(part, play_began(self.word) if part in names else None)

    # reading

    def recorder_container(self) -> Optional[Dict[str, str]]:
        return next((c for c in self.stack_containers() if "recorder" in c["name"]), None)

    def recorder(self) -> State:
        """What keeps the drive's values: the stack's witness, while the record permits it. The recorder runs at a start only;
        one that is there without a consent is stopped here."""
        withdrawn = owner.state_of(CONSENT, owner.consent.RECORDER) == owner.consent.WITHDRAWN
        try:
            c = self.recorder_container()
            if c is not None and c["state"] == "running" and owner.state_of(CONSENT, owner.consent.RECORDER) != owner.consent.GIVEN:
                why = self.follow_consent()
                if why:
                    return State("recorder", "failed", "it runs without a consent: " + why)
            running = witness_of(self.stack_containers()) is not None
        except VehicleError as exc:
            return State("recorder", "failed", str(exc) + ("; " + LEFT_AFTER if withdrawn and owner.drive_left(kept_runs()) else ""))
        if withdrawn and owner.drive_left(kept_runs()):
            return State("recorder", "failed", LEFT_AFTER)
        return recorder_state(running)

    def follow_consent(self) -> str:
        """After a change of the record, which the witness reads itself: without a consent a recorder that still runs is stopped,
        and after a withdrawal what this run kept is deleted, whatever still runs and whether or not Docker answers. "" or why not."""
        state = owner.state_of(CONSENT, owner.consent.RECORDER)
        if state == owner.consent.GIVEN:
            return ""
        why, c = "", None
        try:
            c = self.recorder_container()
        except VehicleError as exc:
            why = "%s, so a recorder that still runs was not stopped" % exc
            if state == owner.consent.WITHDRAWN:
                why += " and may leave files; " + FINISH
        if c is not None and c["state"] == "running" and quiet(["docker", "stop", "-t", "3", c["id"]], 60)[0] != 0:
            why = "the recorder did not stop"
        if state == owner.consent.WITHDRAWN:
            failed = owner.forget_drive(kept_runs())
            why = "; ".join(w for w in (why, failed and "%s; %s" % (failed, FINISH)) if w)
        return why

    def linked(self) -> Optional[bool]:
        """The connector's own word on its connection to the twin; None when there is none, or it is old."""
        spool = self.conf["connector"].get("spool_dir")
        for f in [Path(spool) / LINK_FILE] if spool else (RUN / "runs").glob("*-vehicle-%s/up/spool/%s" % (self.word, LINK_FILE)):
            doc = read_json(f)
            try:
                young = abs(time.time() - f.stat().st_mtime) <= LINK_MAX_AGE_S
            except OSError:
                return None
            up = doc.get("up") if isinstance(doc, dict) else None
            return up if young and isinstance(up, bool) else None
        return None

    def stack_containers(self) -> List[Dict[str, str]]:
        if self._stack is None:
            self._stack = own_stack(self.word)
        return self._stack

    def read(self, part: str) -> State:
        """One part's state now. Nothing here comes from the fact that it was started."""
        try:
            why = self.fault(part)
        except VehicleError as exc:
            why = str(exc)
        good, ends = GOOD[part], self.tokens_end()
        if part == "stack" and not why and any(c.get("net") == "host" and "databroker" in c["name"] for c in self.stack_containers()):
            good += "; " + HOST_NET
        if part == "stack" and ends is not None:
            good += "; its tokens end %s, and are renewed before" % utc(ends)
        if part == "connector" and owner.state_of(CONSENT, "drive") != owner.consent.GIVEN:
            good = "it runs for the update only: consent to the drive data %s" % owner.state_of(CONSENT, "drive")
        if part == "connector" and not why:
            good = "; ".join([good, *self.capped()])
        if part in AGED and not why and witness_of(self.stack_containers()) is None:
            good = "it runs; how old the databroker's values are is not known, since the stack's witness does not run"
        note = watch_notes()
        if part == "watch":
            good += "".join("; %s started again %d time%s" % (p, n["times"], "" if n["times"] == 1 else "s") for p, n in note.items() if n["times"])
        elif why and part in note:
            why = self.what_next(part, why, note[part])
        return State(part, "failed" if why else "live", why or good)

    def what_next(self, part: str, why: str, note: Dict[str, Any]) -> str:
        """The fault of a part that ended, with what `watch` does about it."""
        if note["word"] == vehicle_watch.SPENT:
            return why + "; the tries to start it again are spent, so it stays down"
        if note["word"] not in (vehicle_watch.WAITS, vehicle_watch.AGAIN):
            return why
        if main_pid("watch", own_processes(self.word, "watch")) is None:
            return why + "; nothing starts it again, as `watch` does not run"
        if note["word"] == vehicle_watch.WAITS:
            return str(note.get("why") or why) + ": it is started when that is over"
        return why + "; it is started again, try %d of %d" % (min(note["tries"] + 1, vehicle_watch.TRIES), vehicle_watch.TRIES)

    def capped(self) -> List[str]:
        """What an hour's cap of the connector's limiter holds back now, by the connector's last line on each (sdv/connector)."""
        there = next((c for c in self.stack_containers() if "connector" in c["name"]), None)
        lines = quiet(["docker", "logs", "--since", CAP_SINCE, there["id"]])[1].splitlines() if there else []
        begun = max((i for i, ln in enumerate(lines) if '"event":"start"' in ln), default=0)          # a new process says its own
        caps = [ln for ln in lines[begun:] if '"event":"cap"' in ln]
        return [said for what, said in CAPPED.items() if '"held":true' in last_with(caps, '"what":"%s"' % what)]

    def fault(self, part: str) -> str:
        """"" when the part works now, or why not."""
        if part == "stack":
            mine = [c for c in self.stack_containers() if "connector" not in c["name"] and "recorder" not in c["name"]]
            # of the two CAN providers one waits to take the other's place (sdv/cpp/keeper)
            one = any("can-provider" in c["name"] and c["state"] == "running" for c in mine)
            down = sorted(c["name"] for c in mine if c["state"] != "running" and not (one and "can-provider" in c["name"]))
            if not mine:
                return "its containers are gone"
            ends = self.tokens_end()
            if ends is not None and time.time() >= ends:
                return "its tokens ended at %s, so the databroker refuses its clients: `down`, then `up`" % utc(ends)
            if down:
                return "not running: %s" % ", ".join(down)
            if not broker_answers(self.conf.get("vss_auth")):
                return "its containers run, but the databroker does not answer"
            return self.can_provider()
        if part == "connector":
            mine = [c for c in self.stack_containers() if "connector" in c["name"]]
            if not mine or mine[0]["state"] != "running":
                return TOO_EARLY if mine and mine[0]["state"] == "created" else "its container is not running"
            state = owner.state_of(CONSENT, "drive")
            if state != owner.consent.GIVEN:              # it has nothing to send for the drive: silence is no fault, a lost link is one
                rc, out = quiet(["docker", "logs", "--tail", "50", mine[0]["id"]])
                last = last_with(out.splitlines(), '"event":"config"', '"event":"config-get"', '"event":"connect-failed"', '"event":"publish-failed"')
                return NO_TWIN[1] if "-failed" in last else ""
            rc, out = quiet(["docker", "logs", "--tail", "50", "--since", "3m", mine[0]["id"]])
            sent = last_with(out.splitlines(), '"event":"batch"', '"event":"shadow"', '"event":"publish-failed"', '"event":"connect-failed"')
            if "connect-failed" in sent:
                return NO_TWIN[0]
            why = "it has sent nothing for three minutes" if not sent else "its last send failed" if "publish-failed" in sent else ""
            return NO_TWIN[1] if why and self.linked() is False else why          # a twin that is away is no fault of the connector's
        if part == "adb-server":
            rc, out = quiet(self.cockpit_orin("server", "status"), 60)
            return "" if rc == 0 and "on a socket of its own" in out else "it does not run with its socket"
        if part == "agent" and self.orin:
            if invocation() != self.run.get("agent"):
                return "its unit has ended; its journal says why"
        else:
            pids = own_processes(self.word, part)
            if main_pid(part, pids) is None:
                return ended(part)
            lines = log_lines(part)
            if any(stat_of(PROC / str(pid) / "stat")[:1] in (["T"], ["t"]) for pid in pids):
                return "it is there, but it was halted (SIGSTOP)"
        if part == "watch":
            return ""
        if part == "keeper":
            return keeper_gave_up(lines)
        if part == "drive-state":
            if '"publish-failed"' in last_with(lines, '"publish-failed"', '"publish-ok"'):
                return "the databroker does not take what it says"
            said = last_with(lines, '"event":"state"', '"event":"no-value"')
            return ("" if '"event":"state"' in said and connected(pids, "tcp", BROKER_PORT) else
                    "whether the automation has the car is not known: nothing takes this car for parked")
        if part == "car-state":
            said = last_with(lines, '"event":"databroker"')
            if '"lost"' in said or not connected(pids, "tcp", BROKER_PORT):
                return "it runs, but has no connection to the databroker"
            return ("the odometer is not published: its store is missing or bad (sdv-car-state init makes one)"
                    if last_with(lines, "distance-paths-") and "resumed" not in last_with(lines, "distance-paths-") else self.stale())
        if part == "feed" and self.conf["feed"]["kind"] == "score":
            # two programs under a supervisor: cl-gw alone keeps the socket to the Pi 4 when the reader, cl-feed, is down
            if last_with(lines, "are spent"):
                return "its supervisor gave a program up: " + last_with(lines, "are spent")
            if not {"cl-gw", "cl-feed"} <= {comm_of(pid) for pid in pids}:
                return "one of its two programs, cl-gw and cl-feed, does not run"
        if part in ("feed", "backup", "scene"):
            port = {"feed": FEED_PORT, "backup": BACKUP_PORT, "scene": SCENE_PORT}[part]
            if not connected(pids, "udp", port, self.at["pi4"]):
                return ("it waits for the drive to begin, or holds no socket to the Pi 4" if part == "scene" and "drive" in self.run["parts"]
                        else "it runs, but holds no socket to the Pi 4")
            if standing(owners(pids, port)):
                return "it is there, but its loop stands still"
            if part == "feed" and "read failed" in last_with(lines, "read failed", "read ok again"):
                return "its reads of the databroker fail, so it sends nothing"
            if part == "backup":
                return "" if frames_come(self.word) else NO_FRAMES
            return self.stale() if part == "feed" else ""
        if part == "display":
            code = display_code()
            return "" if code == 200 else NO_FRESH_PAGE if code == 503 else "its page does not answer"
        if part == "bridge":
            tap = [c for c in containers("label=" + TAP_LABEL, "status=running") if c["id"] == self.run.get("tap")]
            if not tap:
                return "its tap on the databroker is not running"
            said = last_with(lines, "shell lost: ", "reconnect: ", "reconnected to ")
            return LOST_PI5 if said and "reconnected to " not in said else self.stale()
        if part == "agent":
            return self.link()
        if part == "push":
            said = last_with(lines, '"live-sent"', '"live-failed"')
            if '"live-sent"' not in said:
                return "its last send to the cockpit app failed" if said else "it has sent nothing yet"
            age = time.time() - (RUN / "log" / "push.log").stat().st_mtime
            if age < SET_BACK_S:
                return SET_BACK + " its last send is not known"
            return "" if age <= PUSH_S else "it has sent nothing for a while"
        if part == "drive":
            return self.stale() if frames_come(self.word) else "it runs, but no frames appear on %s" % VCAN
        raise AssertionError(part)

    def hangs(self) -> Dict[str, str]:
        """Of each part that runs, what `status` says is wrong with it, or "" (vehicle_watch.Hangs). A part that fails because another does
        is left out: with vcan0 down or no databroker nothing is judged, as sdv-stack-keeper says those two. A source that sends no frames
        is one loss, the drive's or `can`'s, and so is a Pi 5 that is away."""
        if not bus_is_up() or not broker_answers(self.conf.get("vss_auth")):
            return {}
        found: Dict[str, str] = {}
        notes = watch_notes()
        cockpit = {p: "" for p in ("bridge", "agent", "push") if p in self.run["parts"]}
        for part in self.run["parts"]:
            if part in ("stack", "watch") or notes.get(part, {}).get("word") or self.there(part) is not True:
                cockpit.pop(part, None)
                continue
            if part in ("scene", "drive-state") and notes.get("drive", {}).get("word"):          # they wait for the player
                continue
            try:
                why = self.fault(part)
            except VehicleError:                              # Docker does not answer: nothing is known
                cockpit.pop(part, None)
                continue
            # another's fault, or the keeper's own line, which is recorded as it is
            if why in (NO_VALUES, NO_FRAMES, NO_FRESH_PAGE) or why.startswith((SET_BACK, "sdv-stack-keeper: ")):
                cockpit.pop(part, None)
            elif part in cockpit:
                cockpit[part] = why
            elif why in NO_TWIN:
                found[part] = "is away: %s" % why
            else:
                found[part] = "does not work: %s" % why if why else ""
        found.update(self.cockpit_hangs(cockpit, notes))
        if "drive" not in self.run["parts"]:
            come = frames_come(self.word)
            self.came = self.came or come
            if self.came:                                     # one that never sent is no loss
                found["can"] = "" if come else "is silent: no frames come on %s" % VCAN
        return found

    def cockpit_hangs(self, whys: Dict[str, str], notes: vehicle_watch.Notes) -> Dict[str, str]:
        """hangs() of the parts that talk to the Pi 5: its loss is one, and `watch` has said it once the bridge waits for it."""
        if any(whys.values()):
            serial = serial_of(self.cockpit["serial_file"])
            if notes.get("bridge", {}).get("word") or notes.get("adb-server", {}).get("word"):
                return {}
            if ":" in serial and not port_answers(serial, 1.0):
                return {next(iter(whys)): "is away: the Pi 5 does not answer"}
            if whys.get("bridge") == LOST_PI5:
                return {"bridge": "is away: the bridge lost it"}
        return {p: "does not work: %s" % why if why else "" for p, why in whys.items()}

    def stale(self) -> str:
        """fresh(), but without the witness, which writes the file it reads, the values' age is not known: no part's fault."""
        if witness_of(self.stack_containers()) is None:
            return "" if broker_answers(self.conf.get("vss_auth")) else "the databroker does not answer"
        return fresh(self.word)

    def can_provider(self) -> str:
        """"" unless frames come and none of their values reaches the databroker: its container runs on when its reader has ended."""
        if witness_of(self.stack_containers()) is None or not fresh(self.word) or not frames_seen():
            return ""
        end = time.monotonic() + PLAYER_S                    # the first frames after a pause are on their way
        while time.monotonic() < end:
            time.sleep(0.25)
            if not fresh(self.word):
                return ""
        return "frames come on %s, but the CAN provider writes no value of them" % VCAN

    def link(self) -> str:
        """The Pi 5 by the agent's report: "" when its VHAL answered in the last minute."""
        path = self.report / "report.json"
        report = read_json(path)
        if not isinstance(report, dict):
            return "the cockpit agent has written no report yet"
        if time.time() - path.stat().st_mtime > app_status.REPORT_MAX_AGE_S:
            return "the cockpit agent's report is old"
        return "" if report.get("cockpit_link") == "up" else "the cockpit agent gets no answer from the Pi 5 over adb"

    def boards(self) -> List[State]:
        """The boards as seen from here, each with its clock in time-check.sh's words."""
        words = self.clock_words()
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.bind((self.at["orin"], 0))
            here = ""
        except OSError:
            here = "its address on the switch is on no interface"
        out = [State("Orin", "failed" if here else "live", (here or "this program runs on it, and its switch address is up") + words["orin"])]
        for name, key, good in (("Pi 4", "pi4", "it answers a ping; what its screen shows is not seen from here"),
                                ("Pi 4 guest", "pi4_guest", "it answers a ping")):
            if key in self.at:
                there = answers_ping(self.at[key])
                out.append(State(name, "live" if there else "failed", (good if there else "it does not answer a ping") + words[key]))
        if "agent" in self.run["parts"]:
            why = self.link()
            out.append(State("Pi 5", "failed" if why else "live", (why or "its vehicle service answers over adb") + words["pi5"]))
        else:
            out.append(State("Pi 5", "off", "not looked at: the cockpit is not started"))
        return out

    def clock_words(self) -> Dict[str, str]:
        env, argv = self.env("status"), ["sh", str(SDV / "timesync" / "time-check.sh"), "--orin"]
        del env[RUN_ENV]
        if "pi4_guest" in self.at:
            argv += ["--guest", self.at["pi4_guest"]]
        if "agent" in self.run["parts"]:
            serial = serial_of(self.cockpit["serial_file"])
            if serial:
                env["SDV_TIME_ORIN_ADB"] = str(self.adb)
                argv += ["--pi5", "--serial", serial]
        _, out = quiet(argv, 60, env)
        got = dict(ln.split(": ", 1) for ln in out.splitlines() if re.fullmatch(r"[a-z0-9]+: [a-z-]+", ln))
        word = got.get("orin", "not known")
        return {"orin": "; clock: " + word + (" (%s)" % CLOCK[word] if word in CLOCK else ""), "pi4": "; clock: not seen from here",
                "pi4_guest": "; clock: " + got.get("guest", "not known"), "pi5": "; clock: " + got.get("pi5", "not known")}

    # stopping

    def stop(self) -> List[str]:
        """Stop what this run started, the last part first; what is left of it, [] for nothing."""
        for part in reversed(PARTS):
            pids = own_processes(self.word, part)
            if pids:
                self.stop_processes(part, pids)
            if part == "watch":                           # from here on nothing is started, and what it started last is in the run's file
                run = read_run()
                self.run = run if run is not None and run["word"] == self.word else self.run
        left: List[str] = []
        for what in (self.stop_agent, self.stop_adb, self.stop_containers):
            try:
                left += what()
            except VehicleError as exc:
                left.append(str(exc))
        if self.run.get("vcan") and vcan_index() == self.run["vcan"] and quiet(["sudo", "-n", "ip", "link", "del", VCAN])[0] != 0:
            left.append(VCAN)
        still = own_processes(self.word)
        if still:
            left.append("%d process%s" % (len(still), "" if len(still) == 1 else "es"))
        return left

    def stop_processes(self, part: str, pids: Set[int]) -> None:
        main_one = main_pid(part, pids)
        send({main_one} if main_one is not None else pids, signal.SIGTERM)
        end = time.monotonic() + STOP_S
        while time.monotonic() < end and pids:
            time.sleep(0.1)
            pids = own_processes(self.word, part)
            if main_one is not None and main_one not in pids:
                main_one, end = None, min(end, time.monotonic() + 3.0)          # the program has ended: its children get a moment
        if pids:
            self.say("%s did not end after SIGTERM: killed" % part)
            send(pids, signal.SIGKILL)
            time.sleep(0.2)

    def stop_agent(self) -> List[str]:
        mine = self.run.get("agent")
        if not self.orin or not mine:
            return []
        if mine != "starting" and invocation() not in ("", mine):
            self.say("the agent's unit was started again by someone else: it is left alone")
            return []
        return [] if quiet(self.cockpit_orin("agent", "stop"), 150)[0] == 0 else ["the unit " + AGENT_UNIT]

    def stop_adb(self) -> List[str]:
        mine = self.run.get("adb")
        if not self.orin or not mine:
            return []
        server = adb_server()
        if server is None and mine != "starting":
            return []
        if server is not None and mine not in ("starting", server["id"]):
            self.say("the adb server is another one than this run's: it is left alone")
            return []
        rc = quiet(self.cockpit_orin("server", "stop"), 60)[0]
        server = adb_server()
        if server is None:
            return []
        if server["id"] == mine and server["adb"] and server["adb"] == self.run.get("adb_label"):
            # sdv-cockpit-orin forgets its server at a reboot (its word file is under /run), and the container stays
            quiet(["docker", "rm", "-f", mine], 60)
            server = adb_server()
            return ["the container " + ADB_NAME] if server is not None and server["id"] == mine else []
        if rc != 0:
            return ["the container " + ADB_NAME]
        self.say("an adb server is there that cannot be told to be this run's: it is left alone")
        return []

    def stop_containers(self) -> List[str]:
        """The connector by SIGTERM, for its last flush; then all of them removed, until two looks in a row find none: a start
        that was under way when it was cut off may still be coming."""
        for c in own_stack(self.word):
            if "connector" in c["name"] and c["state"] == "running":
                quiet(["docker", "stop", "-t", "30", c["id"]], 60)
        clean, end = 0, time.monotonic() + 60
        while clean < 2 and time.monotonic() < end:
            ids = [c["id"] for c in own_stack(self.word)] + [c["id"] for c in containers("label=" + TAP_LABEL) if c["id"] == self.run.get("tap")]
            ids += [c["id"] for c in containers("label=" + MOTION_LABEL) if vhal_launch.launcher_gone(c["launcher"], PROC)]
            clean = 0 if ids else clean + 1
            if ids:
                quiet(["docker", "rm", "-f", "-v", *ids], 120)
            time.sleep(0.5)
        left = ["the container " + c["name"] for c in own_stack(self.word)]
        if not left:
            # the databroker's (stack.py, own_net)
            _, nets = quiet(["docker", "network", "ls", "--filter", "label=" + STACK_LABEL, "--format",
                             '{{.ID}} {{.Label "%s"}}' % STACK_LABEL])
            for net in [ln.split()[0] for ln in nets.splitlines() if "-vehicle-%s/" % self.word in ln]:
                if quiet(["docker", "network", "rm", net])[0] != 0:
                    left.append("the databroker's network")
        return left


CAPPED = {"rejected": "its reports to the twin wait: the service refused too many in the last hour",
          "gets": "it asks the twin for new orders less often for now: too many connections in the last hour"}
CAP_SINCE = "61m"           # longer than either cap can hold (sdv/connector/limits.py, GET_WINDOW_S)
GOOD = {"stack": "its containers run and the databroker answers", "connector": "it sent to the twin within three minutes",
        "keeper": "it watches the databroker, and starts it again when it ends",
        "drive-state": "it tells the databroker whether the automation has the car",
        "car-state": "it is connected to the databroker, which gets fresh values",
        "feed": "it is connected towards the Pi 4 and the databroker gets fresh values",
        "backup": "it is connected towards the Pi 4 and CAN frames come in", "scene": "it is connected towards the Pi 4",
        "display": "its page answers with a fresh record", "adb-server": "it runs from the pinned image, with its socket",
        "bridge": "it is connected to the Pi 5 and to the databroker, which gets fresh values",
        "agent": "the Pi 5 answered it within a minute", "push": "the cockpit app took its last send",
        "drive": "frames appear on %s and their values reach the databroker" % VCAN, "watch": "it starts a part again that ends"}
AGED = ("car-state", "feed", "bridge", "drive")          # their GOOD speaks of fresh values


def answers_ping(address: str) -> bool:
    return quiet(["ping", "-n", "-c", "1", "-W", "2", address], 5)[0] == 0


def serial_of(path: str) -> str:
    try:
        return Path(path).read_text(encoding="ascii").strip()
    except (OSError, ValueError):
        return ""


# --- the drive ------------------------------------------------------------------------------------------------------------

def can_log(conf: Dict[str, Any]) -> Path:
    """The recording's one CAN log, by stack.py's two names."""
    d = Path(conf["stack"]["recording"])
    return next((d / n for n in ("sigsim.log", "carla.log") if (d / n).is_file()), d / "sigsim.log")


def frames_of(log: str) -> Tuple[List[Tuple[float, str]], float]:
    """A candump log's (time, rest) and the time from one play of it to the next."""
    frames = [(float(ln[1:].partition(")")[0]), ln.partition(")")[2]) for ln in log.splitlines() if ln.startswith("(")]
    if not frames:
        raise VehicleError("the recording holds no frames")
    return frames, frames[-1][0] - frames[0][0] + GAP_S


def looped(log: str, plays: int) -> str:
    """A candump log as `plays` copies of itself, one after the other."""
    frames, period = frames_of(log)
    first = frames[0][0]
    return "".join("(%.6f)%s\n" % (t - first + n * period, rest) for n in range(plays) for t, rest in frames)


def looped_state(conf: Dict[str, Any], plays: int) -> str:
    """The drive's state as `plays` copies, each with a play of the CAN log; a copy is cut where the next begins."""
    period = 1000 * frames_of(can_log(conf).read_text(encoding="ascii"))[1]
    try:
        recs = [json.loads(ln) for ln in Path(conf["drive_state"]["recording"]).read_text(encoding="ascii").splitlines()]
        first = recs[0]["t"]
        out = [dict(r, t=r["t"] - first + round(n * period)) for n in range(plays) for r in recs if r["type"] != "end" and r["t"] - first < period]
    except (OSError, ValueError, KeyError, TypeError, IndexError):
        raise VehicleError("drive_state.recording is not a recording of sdv-drive-state's") from None
    return "".join(json.dumps(r, separators=(",", ":")) + "\n" for r in out)


def scene_drive(conf: Dict[str, Any]) -> str:
    """The id of the drive the scene's recording says it is of: the SHA-256 of its CAN log. "" from a recording made before the id."""
    for ln in Path(conf["scene"]["recording"]).read_text(encoding="ascii").splitlines():
        rec = json.loads(ln)
        if rec["type"] == "drive":
            return str(rec["id"])
    return ""


def looped_scene(conf: Dict[str, Any], plays: int) -> str:
    """The scene's recording as `plays` copies, each with a play of the CAN log, ending with the last frame of the last. A route gets
    an id of its own in each copy: along the same route the sender never looks for the car behind the place it had."""
    period = frames_of(can_log(conf).read_text(encoding="ascii"))[1]
    try:
        recs = [json.loads(ln) for ln in Path(conf["scene"]["recording"]).read_text(encoding="ascii").splitlines()]
        last = max(r["t"] for r in recs)
        if scene_drive(conf) not in ("", hashlib.sha256(can_log(conf).read_bytes()).hexdigest()):
            raise VehicleError("scene.recording is of another drive than stack.recording's CAN log")
        if last > 1000 * period:
            raise VehicleError("scene.recording lasts longer than stack.recording's CAN log: the two are not of one drive")
        out = [dict(r, t=r["t"] + round(1000 * n * period), **({"uuid": "%032x" % ((int(r["uuid"], 16) + n) % (1 << 128))} if "uuid" in r else {}))
               for n in range(plays) for r in recs if r["type"] not in ("drive", "end")]
    except (ValueError, KeyError, TypeError):
        raise VehicleError("scene.recording is not a recording of sdv-scene-send's") from None
    out = [r for r in out if r["t"] <= round(1000 * (plays * period - GAP_S))]
    return "".join(json.dumps(r, separators=(",", ":")) + "\n" for r in [*out, {"t": round(1000 * (plays * period - GAP_S)), "type": "end"}])


class Player:
    """The player's starts, by the count of frames on vcan0."""

    def __init__(self) -> None:
        self.count, self.since = self.read(), time.monotonic()

    @staticmethod
    def read() -> str:
        try:
            return (NET / VCAN / "statistics" / "rx_packets").read_text()
        except OSError:
            return ""

    def quiet(self) -> bool:
        """The next frame will count as a start."""
        return time.monotonic() - self.since >= QUIET_S

    def begins(self) -> bool:
        """A frame came after a silence, just now (`since`). Asked all the time, also while no start is of use: only so is the silence known.
        An interface that goes, or is made anew and counts from 0, is no frame."""
        count, now = self.read(), time.monotonic()
        if count == self.count:
            return False
        self.count = count
        if count.strip() in ("", "0"):
            return False
        silent, self.since = now - self.since, now
        return silent >= QUIET_S


def keeper_gave_up(lines: Sequence[str]) -> str:
    """The keeper's word that it gave a container up, unless it said later that the same one was started or works again; or that the
    tokens' last renewal failed, which it tries again."""
    given_up: Dict[str, str] = {}
    for line in lines:
        said = line.partition(": ")[2]
        if said.startswith("the tokens "):
            given_up.pop("tokens", None)
            if "could not" in said:
                given_up["tokens"] = line
        if "the tries are spent" in said:
            given_up[said.partition(": ")[0]] = line
        elif " started again, try " in said or said.endswith(" works again"):
            given_up.pop(said.partition(" ")[0], None)
    return next(iter(given_up.values()), "")


def bus_is_up() -> bool:
    try:
        return bool(int((NET / VCAN / "flags").read_text(), 16) & 1)          # IFF_UP
    except (OSError, ValueError):
        return False


class BusWatch:
    """Whether vcan0 went down or was removed since this was made, however short that was: the kernel leaves the word on every socket that
    is bound to it, as it does on the player's."""

    def __init__(self) -> None:
        self.sock: Optional[socket.socket] = None
        try:
            self.sock = socket.socket(socket.AF_CAN, socket.SOCK_RAW, socket.CAN_RAW)
            self.sock.setsockopt(socket.SOL_CAN_RAW, socket.CAN_RAW_FILTER, b"")          # no frame: only the word is wanted
            self.sock.bind((VCAN,))
        except OSError:                                     # it is away now, which bus_is_up() says
            self.close()

    def went(self) -> bool:
        return self.sock is not None and self.sock.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR) != 0

    def close(self) -> None:
        if self.sock is not None:
            self.sock.close()
        self.sock = None


def with_parent() -> None:
    """In a child: it ends when the program that started it does, however that one ended."""
    ctypes.CDLL(None).prctl(1, signal.SIGTERM)                               # PR_SET_PDEATHSIG


def rest_of(lines: str, at_ms: int) -> str:
    """sdv-drive-state's recording from at_ms on, for one that starts in the middle of a play. It begins with what a live one would be told
    as it starts: the last word on each topic, but none from before a silence of the heartbeat, which ends it (drive_core.cpp, D2)."""
    recs = [json.loads(ln) for ln in lines.splitlines()]
    held: Dict[str, Dict[str, Any]] = {}
    beat: Optional[int] = None

    def silent_until(t: int) -> None:
        if beat is not None and t - beat > BEAT_MAX_MS:
            for kind in [k for k, r in held.items() if k != "control" and r["t"] - beat <= BEAT_MAX_MS]:
                del held[kind]
    for r in recs:
        if r["t"] > at_ms:
            break
        if r["type"] == "heartbeat":
            silent_until(r["t"])
            beat = r["t"]
        else:
            held.pop(r["type"], None)                     # the newest last, as they came
            held[r["type"]] = r
    silent_until(at_ms)
    rest = [*(dict(r, t=at_ms) for r in held.values()), *(r for r in recs if r["t"] > at_ms)]
    return "".join(json.dumps(r, separators=(",", ":")) + "\n" for r in rest)


def joined(argv: Sequence[str], began_ns: int, timed: bool) -> List[str]:
    """argv for a start in the middle of the play that began then."""
    if timed:
        return [*argv, "--began-ns", str(began_ns)]
    at = argv.index("--recording") + 1
    rest = Path(argv[at]).with_suffix(".rest")
    rest.write_text(rest_of(Path(argv[at]).read_text(encoding="ascii"), (time.monotonic_ns() - began_ns) // 1_000_000), encoding="ascii")
    return [*argv[:at], str(rest), *argv[at + 1:]]


def again(argv: Sequence[str], beside: Optional[Path] = None, timed: bool = True, plays: bool = False, join: Optional[int] = None) -> int:
    """argv over and over until SIGTERM; its exit status when it fails. `plays`: it sends on vcan0, and when it ends because that went
    down or was removed, for however short a time, the status is BUS_LOST. `beside`: each time with a start of the player, whose time
    the program is given (`timed`), since it still has its recording to read. The file `beside` is there from the moment the next frame counts as a
    start: a player that starts earlier is missed, and with it all its plays. `join`: the first time at once, in the play that began then."""
    asked: List[int] = []
    signal.signal(signal.SIGTERM, lambda sig, _frame: asked.append(sig))
    player = Player() if beside else None
    while not asked:
        while player and join is None and not player.begins() and not asked:
            if beside and player.quiet():
                beside.touch()
            time.sleep(0.01)
        if beside:
            beside.unlink(missing_ok=True)                  # a player that starts now would be missed
        if asked:
            break
        bus = BusWatch() if plays else None
        line = list(argv)
        if join is not None:
            line, join = joined(argv, join, timed), None
        elif player and beside:
            began = str(int(player.since * 1e9))
            new = beside.with_suffix(".began")
            new.write_text(began, encoding="ascii")
            os.replace(new, beside.with_name(PLAY_BEGAN))
            line += ["--began-ns", began] if timed else []
        child = subprocess.Popen(line, preexec_fn=with_parent)
        while child.poll() is None and not asked:          # no wait() here: a handler cannot end one
            time.sleep(0.02 if player else 0.1)
            if player:
                player.begins()
        if asked and child.poll() is None:
            child.terminate()
            child.wait()
        elif child.returncode and bus and (bus.went() or not bus_is_up()):
            print("%s went away" % VCAN, flush=True)
            return BUS_LOST
        elif child.returncode:
            return child.returncode if child.returncode > 0 else 128 - child.returncode
        if bus:
            bus.close()
        if not player:
            time.sleep(PAUSE_S)
    return 0


# --- at boot ----------------------------------------------------------------------------------------------------------------

def docker_ready() -> bool:
    """docker.service runs and answers. Asked in this order: a word to its socket would start a Docker that is kept stopped."""
    return quiet(["systemctl", "is-active", "docker.service"])[1].strip() == "active" and quiet(["docker", "ps", "-q"])[0] == 0


def clock_ready() -> bool:
    """The time gate has ended, with any of its words (CLOCK says what each means for the updater); where there is
    no gate, the clock is synchronised."""
    if TIME_STATE.exists():
        return True
    if quiet(["systemctl", "show", "-p", "LoadState", "--value", TIME_GATE])[1].strip() == "loaded":
        return False
    return quiet(["timedatectl", "show", "-p", "NTPSynchronized", "--value"])[1].strip() == "yes"


def address_here(address: str) -> bool:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.bind((address, 0))
        return True
    except OSError:
        return False


def port_answers(serial: str, timeout: float = 3.0) -> bool:
    host, _, port = serial.rpartition(":")
    try:
        socket.create_connection((host, int(port)), timeout=timeout).close()
        return True
    except (OSError, ValueError):
        return False


def adb_refuses(adb: Path, serial: str) -> bool:
    """adb says that it has no use of the device: offline, not authorised, not found, also after a `connect`. No answer of adb's, or
    another one, is no refusal: the bridge's start tells."""
    def refused() -> bool:
        try:
            p = subprocess.run([str(adb), "-s", serial, "get-state"], stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace",
                               timeout=ADB_S, check=False)
        except (OSError, subprocess.TimeoutExpired):
            return False
        return p.returncode != 0 and any(ln.startswith("error: device ") for ln in p.stderr.splitlines())
    if not refused():
        return False
    quiet([adb, "connect", serial], ADB_S)
    return refused()


def wait_ready(v: Vehicle) -> None:
    """Wait for what `up` needs from the rest of the boot, one after the other; VehicleError names the first that does not come. No other
    board is among it: what needs one is started when that board answers (Vehicle.board_away)."""
    looks: List[Tuple[str, Callable[[], bool]]] = [
        ("Docker is not running", docker_ready), ("the Orin's address on the switch is not there", lambda: address_here(v.at["orin"])),
        ("the clock is not set", clock_ready)]
    end = time.monotonic() + BOOT_S
    for what, ready in looks:
        while not ready():
            if time.monotonic() >= end:
                raise VehicleError("refused, nothing started: %s, and the wait for it is over" % what)
            time.sleep(BOOT_LOOK_S)


def speed_came(word: str) -> bool:
    """Whether the databroker holds a Vehicle.Speed now, asked in the witness's container, which has a client and its token. Only
    the answer comes back, never the value, so this hangs on no consent. Not known counts as yes: the unit's work is then
    waited for."""
    try:
        w = witness_of(own_stack(word))
    except VehicleError:
        w = None
    if w is None:
        return True
    launcher = [VSS_LAUNCHER] if quiet(["docker", "exec", w["id"], "test", "-f", VSS_LAUNCHER])[0] == 0 else []
    ask = ["docker", "exec", w["id"], "python", *launcher, "/witness.py", "--has", "127.0.0.1:%d" % BROKER_PORT, "Vehicle.Speed"]
    return quiet(ask, 30)[0] != NO_VALUE


def let_reconcile_end(word: str, auth: Optional[str] = None) -> None:
    """Before the databroker goes: the updater's boot unit, once it sees the databroker and a speed, judges the app's health by it.
    Before the first speed it has stopped and started nothing, and ends `deferred` by itself without the databroker. Not at a
    shutdown: that unit is stopped too, and the login's manager may have only seconds (vehicle_boot.py)."""
    if quiet(["systemctl", "is-system-running"])[1].strip() == "stopping":
        return
    end, said = time.monotonic() + RECONCILE_S, False

    def at_work() -> bool:
        return any(quiet(["systemctl", "is-active", u])[1].strip() in ("active", "activating") for u in reconcile_units())
    while at_work() and broker_answers(auth) and speed_came(word) and time.monotonic() < end:
        if not said:
            say("waiting for the updater's boot unit to end, so that it does not lose the databroker")
        said = True
        time.sleep(2.0)


def up_at_boot(config: Path, without: Sequence[str], connector: bool, wait: float) -> int:
    """The unit's `up`: one attempt per boot, and its end written down for `status`."""
    note, here = boot().last, boot_id()
    if boot().read(note).get("boot") == here:
        raise VehicleError("refused: this boot has had its one attempt; run `up` by hand")

    def write(result: str, why: str = "") -> None:
        write_json(note, {"boot": here, "result": result, "why": why})
    STATE.mkdir(parents=True, exist_ok=True, mode=0o700)
    write("started")
    said: List[str] = []
    try:
        rc = up(config, without, connector, wait, True, said)
    except VehicleError as exc:
        write("refused", redact(str(exc)))
        raise
    except BaseException as exc:
        write("failed", type(exc).__name__)
        raise
    write("failed" if rc == 1 else "up", "; ".join(said))
    return rc


def places() -> List[str]:
    """The applications with a place of their own whose updater's boot unit is installed (sdv/ota/install-reconcile.sh --place)."""
    pre = RECONCILE_ENV.stem + "-"
    try:
        return sorted(f.stem[len(pre):] for f in RECONCILE_ENV.parent.iterdir() if f.name.startswith(pre) and f.suffix == ".env")
    except OSError:
        return []


def reconcile_units() -> List[str]:
    """The updaters' boot units, the first place's first."""
    return [RECONCILE] + [RECONCILE.replace(".service", "-%s.service" % p) for p in places()]


def app_states() -> List[State]:
    """app_state() of the first place, then of each application with a place of its own: installed for the boot, or running now."""
    pre = APP_CONTAINER + "-"
    try:
        run = {c["name"][len(pre):] for c in containers("label=" + APP_LABEL, "status=running") if c["name"].startswith(pre)}
    except VehicleError:
        run = set()                                          # app_state() says it
    return [app_state()] + [app_state(p) for p in sorted(run | set(places()))]


def app_state(place: Optional[str] = None) -> State:
    """An updater's app, which this program neither starts nor stops: a boot whose stack came too late has none."""
    part, unit_name = ("app", RECONCILE) if place is None else ("app " + place, RECONCILE.replace(".service", "-%s.service" % place))
    try:
        running = containers("label=" + APP_LABEL, "status=running")
        if any(c["name"] == (APP_CONTAINER if place is None else "%s-%s" % (APP_CONTAINER, place)) for c in running):
            return State(part, "live", "the updater's app container runs; whether it is healthy is the updater's to say")
    except VehicleError as exc:
        return State(part, "failed", str(exc))
    out = quiet(["systemctl", "show", "-p", "LoadState,ActiveState", unit_name])[1]
    unit = dict(ln.split("=", 1) for ln in out.splitlines() if "=" in ln)
    if unit.get("LoadState") != "loaded":
        return State(part, "off", "none runs: it is the updater's, whose boot unit is not installed")
    if unit.get("ActiveState") in ("active", "activating"):
        return State(part, "off", "the updater's boot unit is at work: it waits for the databroker and a speed, or checks the app")
    if unit.get("ActiveState") == "failed":
        return State(part, "failed", "none runs: the updater's boot unit ended without it (why: journalctl -u %s). If the databroker or "
                     "the first speed came after its wait, once stack and drive are live: sudo systemctl start %s" % (unit_name, unit_name))
    return State(part, "off", "none runs: the updater's boot unit has not run in this boot, or had nothing to start")


def update_answer(conf: Dict[str, Any]) -> str:
    """The last answer to an update that ota-lite took, with its time, "" for none. It says no more of who gave it than ota-lite knows."""
    c = conf.get("cockpit", {})
    u = read_json(Path(c["status_file"]).with_name("update.json")) if "answer_dir" in c else None
    if not isinstance(u, dict):
        return ""
    said = u.get("said")
    if not isinstance(said, dict) or said.get("answer") not in ("shown", "yes", "no") or type(said.get("time")) is not int:
        return ""
    return "the update %s %s, now %s: the cockpit's answer was `%s`, at %s" % (
        u.get("app"), u.get("app_version"), u.get("state"), said["answer"], utc(min(max(said["time"], 0), 2 ** 32)))


def cloud_note(v: Vehicle) -> str:
    """"" unless this run's connector says its link where the cockpit's sender cannot find it."""
    if not {"connector", "push"} <= set(v.run["parts"]) or "spool_dir" in v.conf["connector"]:
        return ""
    return "the cockpit will not know whether the cloud is connected (NO DATA): the config names no connector.spool_dir"


def app_note(v: Vehicle) -> str:
    """"" unless the cockpit app drops the nonce of the question that is open: no answer of the driver's then gets through."""
    if "push" not in v.run["parts"] or "answer_dir" not in v.cockpit:
        return ""
    said = last_with(log_lines("push"), '"answer-refused"', '"answer-heard"', '"answer"', '"update-sent"')
    return ("" if '"answer-refused"' not in said else
            "the driver's answers to an update are refused: the cockpit app is older than sdv-cockpit-push. Renew the app on the Pi 5")


def boot_state(run: Optional[Dict[str, Any]]) -> State:
    """The start at boot, for `status`: off, or how this boot's one attempt ended."""
    b, here = boot(), boot_id()
    if not b.file.exists():
        return State("at boot", "off", "not enabled: nothing starts by itself")
    last = b.read(b.last)
    if last.get("boot") != here:
        if b.read(b.note).get("boot") == here:
            return State("at boot", "off", "enabled since this boot began: the next boot is the first")
        return State("at boot", "failed", "enabled, but it has not run in this boot")
    result, why = str(last.get("result")), str(last.get("why"))
    if result == "up":
        return State("at boot", "live", "it brought the vehicle up in this boot")
    if result == "started":
        return (State("at boot", "off", "it is at work: waiting for the boot, or starting") if b.active()
                else State("at boot", "failed", "it was cut off"))
    if run is not None:
        return State("at boot", "off", "it ended without a vehicle, and one was started by hand since: " + why)
    return State("at boot", "failed", why)


def enable(config: Path, without: Sequence[str], connector: bool, yes: bool) -> int:
    if os.geteuid() == 0:
        raise VehicleError("refused: run it as the login, never as root")
    config = Path(os.path.abspath(config))
    conf = read_config(config)
    if (conf["role"] == "orin") != (platform.machine() == "aarch64"):
        raise VehicleError("refused: the config's role is not this machine's")
    parts = asked_parts(conf, without, connector)
    why = missing_files(Vehicle({"word": "0" * 12, "config": conf, "parts": parts}), parts)
    # the files other programs make anew at each boot may lie under /run
    anew = {*(conf.get("cockpit", {}).get(k) for k in ("status_file", "answer_dir")),
            *(conf.get("connector", {}).get(k) for k in ("spool_dir", "status_dir"))}
    if any(p.startswith("/") and p not in anew and vehicle_boot.lost_at_boot(p.split()[0]) for p in _strings(conf)):
        why.append("a path of the config lies where a reboot empties it")
    if why:
        raise VehicleError(redact("refused, nothing written: " + "; ".join(why), conf))
    b = boot()
    text = vehicle_boot.unit_text(sys.executable, str(Path(__file__).resolve()), str(config), without, connector)
    print(b.plan(text), flush=True)
    print("\nAt each boot this gives --board-free for you: whoever measures over a reboot must first make the file %s,\n"
          "and remove it afterwards." % MEASURING_HERE, flush=True)
    if not yes:
        say("nothing is written yet: give --yes to do it")
        return 1
    with lock():
        b.enable(text, boot_id())
    say("enabled: the next boot is the first; nothing is started now")
    return 0


def disable() -> int:
    b = boot()
    with lock():
        if not b.file.exists() and not b.note.exists():
            say("it is not enabled")
            return 0
        if b.active() and read_run() is not None:
            raise VehicleError("refused: the unit's vehicle is up: run `down` first")
        busy = b.read(b.last)
        if b.active() and busy.get("boot") == boot_id() and busy.get("result") == "started":
            raise VehicleError("refused: the unit is at work: stop it first (systemctl --user stop %s)" % vehicle_boot.UNIT)
    b.disable()          # without the lock: stopping the unit runs `down`
    say("disabled, and nothing of it is left")
    return 0


# --- the commands ---------------------------------------------------------------------------------------------------------

def asked_parts(conf: Dict[str, Any], without: Sequence[str], connector: bool) -> List[str]:
    """The parts of this run, in order: what the config describes, less --without; the connector only when named."""
    if connector and "connector" not in conf:
        raise VehicleError("--connector needs the config's connector section")
    skip = set(without) | ({"scene"} if "scene" not in conf else set()) | ({"car-state"} if "car_state" not in conf else set())
    skip |= set(COCKPIT_PARTS) if "cockpit" in without or "cockpit" not in conf else set()
    skip |= set() if connector else {"connector"}
    skip |= {"adb-server"} if conf["role"] == "pc" else set()
    return [p for p in PARTS if p not in skip]


NOT_YET = "not started yet, or being started now"


def why_off(part: str, run: Optional[Dict[str, Any]]) -> str:
    if run is None:
        return "nothing was started"
    conf = run["config"]
    if part == "connector":
        return "not named on the command line, so nothing goes to the cloud"
    if part == "adb-server" and conf["role"] == "pc":
        return "a PC has none"
    section = "cockpit" if part in COCKPIT_PARTS else {"car-state": "car_state", "scene": "scene"}.get(part)
    return "the config does not describe it" if section and section not in conf else "left out by --without"


def others_stack() -> List[str]:
    return ["another run's stack is there, and it is not this program's to stop"] if containers("label=" + STACK_LABEL) else []


def lock_held(path: Path) -> bool:
    try:
        with open(path, "rb") as f:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return False
    except FileNotFoundError:
        return False
    except OSError:
        return True


def port_taken(port: int) -> bool:
    return not ports.free(port, say)


def token_times(auth: str) -> Tuple[int, int]:
    """When the deployment's tokens were issued and when they end, by its deployment.json, which holds nothing secret."""
    doc = read_json(Path(auth) / "deployment.json")
    if not isinstance(doc, dict) or doc.get("feed") != "vcan" or not all(type(doc.get(k)) is int for k in ("issued", "ends")):
        raise VehicleError("vss_auth names no token deployment for the vcan feed (sdv/vssauth/vss_auth.py make DIR --feed vcan)")
    return doc["issued"], doc["ends"]


def unit_arguments(place: Optional[str] = None) -> Optional[List[str]]:
    """The arguments of the updater's installed boot unit, None when none is installed; [] for a file that cannot be read."""
    f = RECONCILE_ENV
    try:
        text = (f if place is None else f.with_name("%s-%s.env" % (f.stem, place))).read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return []
    return last_with(text.splitlines(), "OTA_RECONCILE_ARGS=").partition("=")[2].split()


def tokens_required(conf: Dict[str, Any]) -> bool:
    return bool(conf.get("vss_auth_required", VSS_AUTH_REQUIRED))


def token_faults(conf: Dict[str, Any]) -> List[str]:
    """What keeps the vehicle or the updater's app from running with these tokens, or with none (no vss_auth). A unit without them gets
    no answer from the databroker: its app never runs. A unit with tokens that no start renews ends deferred once they have ended."""
    auth = conf.get("vss_auth")
    units: List[Tuple[Optional[str], Optional[List[str]]]] = [(p, unit_arguments(p)) for p in (None, *places())]
    if auth is None and tokens_required(conf):
        return ["the databroker's token checks are required and the config names no token deployment: make one (sdv/vssauth/vss_auth.py make DIR "
                "--feed vcan --hours 168) and name it as vss_auth"]
    if auth is None:
        return ["the updater's boot unit names tokens that no start renews, as the config has no vss_auth: name that directory there, or take "
                "the unit away: sudo bash sdv/ota/install-reconcile.sh remove" + ("" if p is None else " --place " + p)
                for p, args in units if args is not None and "--vss-auth" in args]
    out = [] if shutil.which("openssl") else ["openssl is not on PATH: the tokens are renewed with it"]
    try:
        token_times(auth)
    except VehicleError as exc:
        out.append(str(exc))
    out += ["the updater's boot unit%s does not name the tokens of vss_auth: install it again with --vss-auth, or remove it "
            "(sdv/ota/install-reconcile.sh)" % ("" if p is None else " of the place " + p)
            for p, args in units if args is not None and ("--vss-auth", auth) not in zip(args, args[1:])]
    return out


def missing_files(v: Vehicle, parts: Sequence[str]) -> List[str]:
    c = v.conf
    need: List[Tuple[Path, str, int]] = [
        (Path(c["stack"]["venv"]) / "bin" / "python", "stack.venv's python", os.X_OK), (can_log(c), "stack.recording's CAN log", os.R_OK),
        (REPO / "sdv-out" / "gen" / "manifest.json", "sdv-out beside this tree (sdv/vss/generate.py)", os.R_OK)]
    if "feed" in parts:
        score = c["feed"]["kind"] == "score"
        need.append((Path(c["feed"]["score_dir"]) / "score-start.sh", "feed.score_dir's score-start.sh", os.R_OK) if score
                    else (Path(c["feed"]["venv"]) / "bin" / "python", "feed.venv's python", os.X_OK))
    for part, names in (("car-state", ["sdv-car-state"]), ("backup", ["sdv-cluster-backup"]), ("scene", ["sdv-scene-send"]),
                        ("keeper", ["sdv-stack-keeper"]), ("drive-state", ["sdv-drive-state"]), ("display", ["sdv-display-egress"]),
                        ("adb-server", ["sdv-cockpit-orin"]),
                        ("push", ["sdv-cockpit-push", "sdv-app-status"])):
        need += [(v.bin / n, "bin's " + n, os.X_OK) for n in names if part in parts]
    if "bridge" in parts:
        need += [(Path(v.cockpit["serial_file"]), "cockpit.serial_file", os.R_OK), (v.adb, "adb", os.X_OK)]
    if "scene" in parts:
        need += [(Path(c["scene"][k]), "scene." + k, os.R_OK) for k in ("map_file", "pack", "recording")]
    need += [(Path(p), "drive_state." + k, os.X_OK if k == "node" else os.R_OK) for k, p in c["drive_state"].items() if "drive-state" in parts]
    if "connector" in parts:
        need.append((Path(c["connector"]["device_dir"]), "connector.device_dir", os.X_OK))
    out = [what + " is not there" for path, what, mode in need if not os.access(path, mode)]
    if "scene" in parts and "drive" in parts and not out:
        try:
            if len(looped_scene(c, PLAYS)) > STREET_MAX_BYTES:
                out.append("scene.recording is too long: %d plays of it are more than sdv-scene-send reads" % PLAYS)
        except VehicleError as exc:
            out.append(str(exc))
    if "drive-state" in parts and "drive" in parts and "recording" in c["drive_state"] and not out:
        try:
            looped_state(c, 1)
        except VehicleError as exc:
            out.append(str(exc))
    out += [t + " is not on PATH" for t in ("docker", "taskset", "flock", "ping") if shutil.which(t) is None]
    return out + token_faults(c)


def others_running(v: Vehicle, parts: Sequence[str]) -> List[str]:
    """What another run holds that these parts would take from it."""
    out = others_stack()
    if not out and port_taken(BROKER_PORT):
        out.append("something else already listens on the databroker's port")
    if "feed" in parts and lock_held(FEEDER_LOCK):
        out.append("another feeder sends to the cluster")
    if "backup" in parts and containers("name=^sdv-backup-node$"):
        out.append("the backup's node (ros-node-start.sh backup) sends to the cluster")
    if "display" in parts and port_taken(DISPLAY_PORT):
        out.append("something else already listens on the Display's port")
    if (NET / VCAN).exists() and frames_seen(1.0):
        out.append("something else already sends on %s" % VCAN)
    if "bridge" in parts and containers("label=" + TAP_LABEL):
        out.append("another run's vehicle bridge is there")
    if "agent" in parts and v.orin and quiet(["systemctl", "is-active", AGENT_UNIT])[1].strip() not in ("inactive", "unknown"):
        out.append("a cockpit agent's unit is there already")
    return out


def up(config: Path, without: Sequence[str], connector: bool, wait: float, board_free: bool = False,
       at_boot: Optional[List[str]] = None) -> int:
    """at_boot: the start at boot, which waits for the boot first; the reason of a start that was undone is put into it."""
    if os.geteuid() == 0:
        raise VehicleError("refused: run it as the login, never as root")
    conf = read_config(config)
    if (conf["role"] == "orin") != (platform.machine() == "aarch64"):
        raise VehicleError("refused: the config's role is not this machine's")
    supervisor = conf["feed"].get("supervisor", SUPERVISORS[0])
    if os.environ.get("FEED_SUPER", supervisor) != supervisor:
        raise VehicleError("refused: FEED_SUPER is set to another supervisor than the config's; feed.supervisor names it")
    if conf["role"] == "orin" and not board_free:
        raise VehicleError("refused: give --board-free once you know that nothing measures on the Orin; not every run can be seen from here")
    with lock():
        renew_consent()
        finish_withdrawal()
        old = read_run()
        if old is not None and old.get("boot", boot_id()) == boot_id():
            raise VehicleError("refused: a vehicle is up already, or its last `down` left something: run `down` first")
        run: Dict[str, Any] = {"word": secrets.token_hex(6), "config": conf, "parts": asked_parts(conf, without, connector),
                               "boot": boot_id(), "at_boot": at_boot is not None,
                               "vcan": None, "tap": None, "adb": None, "adb_label": None, "agent": None, "started": []}
        v = Vehicle(run)
        why = measuring(v.orin, conf.get("standing", ())) or missing_files(v, run["parts"])
        if at_boot is not None and not why:
            wait_ready(v)
            why = measuring(v.orin, conf.get("standing", ()))
        if old is not None and not why:
            v.say("the last run ended with its boot: what is left of it is taken down first")
            if take_down(Vehicle(old)) != 0:
                raise VehicleError("refused, nothing started: what an earlier boot's run left cannot be taken down")
        why = why or others_running(v, run["parts"])
        if why:
            raise VehicleError(redact("refused, nothing started: " + "; ".join(why), conf))

        def cut(_sig: int, _frame: Any) -> NoReturn:
            raise VehicleError("interrupted")
        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            signal.signal(sig, cut)
        try:
            save_run(run)
            shutil.rmtree(RUN, ignore_errors=True)
            for d in ("log", "runs", "report"):
                (RUN / d).mkdir(parents=True, mode=0o700)
            for part in run["parts"]:
                v.start(part)
                run["started"].append(part)
                save_run(run)
            states = wait_live(v, wait)
            pi4 = answers_ping(v.at["pi4"])
        except BaseException as exc:
            for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
                signal.signal(sig, signal.SIG_IGN)          # the way back is walked to its end
            because = str(exc) if isinstance(exc, VehicleError) else type(exc).__name__
            v.say("%s; all of it is taken down again" % because)
            if at_boot is not None:
                at_boot.append(redact(because, conf))
            take_down(v)
            if isinstance(exc, (VehicleError, OSError)):
                return 1
            raise
    show(states, conf)
    late = [s.name for s in states if s.word != "live"]
    if not pi4:
        late.append("Pi 4")
        v.say("the Pi 4 does not answer a ping: what is sent to it goes out all the same")
    if v.board_waits():
        v.say("the Pi 5 does not answer, or not as a cockpit yet: what needs it is started, or goes on, when it does")
    if cloud_note(v):
        v.say(cloud_note(v))
    v.say("%s: up, but nothing seen yet" % ", ".join(late) if late else "up")
    return 3 if late else 0


def wait_live(v: Vehicle, wait: float) -> List[State]:
    """Every part's state once all are live or `wait` is over; nothing waits for what a missing Pi 5 keeps back, nor for a connector
    that was left to `watch`. A part that ended meanwhile is a failed start."""
    end = time.monotonic() + wait
    while True:
        v._stack = None
        states = [v.read(p) for p in v.run["parts"]]
        for s in states:
            if (RUN / "log" / (s.name + ".rc")).exists():
                raise VehicleError("%s has ended: %s" % (s.name, ended(s.name)))
        late = {s.name for s in states if s.word != "live"} - ({"connector"} if "connector" in watch_notes() else set())
        if not late - (set(COCKPIT_PARTS) if v.board_waits() else set()) or time.monotonic() >= end:
            return states
        time.sleep(1.0)


class HangLooks:
    """The looks at the parts that run (vehicle_watch.Hangs), in a thread of `watch`'s own."""

    def __init__(self, hangs: vehicle_watch.Hangs) -> None:
        self.hangs, self.bus = hangs, BusWatch()
        self.came = self.failed = False

    def run(self) -> None:
        while True:
            time.sleep(vehicle_watch.HANG_LOOK_S)
            self.look()

    def look(self) -> None:
        found: Dict[str, str] = {}
        if self.bus.sock is None or self.bus.went():          # sdv-stack-keeper says when vcan0 is up again, and that ends `can`'s loss
            self.hangs.drop("can")
            self.bus.close()
            self.bus = BusWatch()
        try:
            run = read_run()
            if run is not None and not lock_held(STATE / "lock"):          # `up` or `down` is at work
                v = Vehicle(run)                              # anew, as `watch` changes the run's file
                v.came = self.came
                found, self.came = v.hangs(), v.came
                if lock_held(STATE / "lock"):
                    found = {}
            self.failed = False
        except Exception as exc:                              # one look that failed ends no other
            if not self.failed:
                self.hangs.say("a look at the parts failed: %s" % (str(exc) or type(exc).__name__))
            self.failed = True
        self.hangs.look(found)


def watch() -> int:
    """The part `watch`: it looks after the other parts of this run until SIGTERM (vehicle_watch.py). While an `up` or a `down` is at work it
    starts nothing: a part that ends during an `up` is a failed start, and `down` ends this program before any other."""
    run = read_run()
    if run is None:
        raise VehicleError("no vehicle is up")
    alone = open(RUN / "watch.lock", "a", encoding="ascii")          # held until this program ends; no part inherits it
    try:
        fcntl.flock(alone, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        raise VehicleError("another `watch` watches this vehicle already") from None
    v = Vehicle(run)
    signal.signal(signal.SIGTERM, lambda sig, _frame: v.asked.append(sig))
    parts = [p for p in run["parts"] if p not in ("stack", "watch")]          # the stack's containers have the keeper
    w = vehicle_watch.Watch(v, parts, watch_notes(), keep_notes, v.say, READY_S, BRIDGE_S)
    hangs = vehicle_watch.Hangs(v.say)
    w.said_away, w.runs_again = hangs.away, hangs.drop
    threading.Thread(target=HangLooks(hangs).run, daemon=True).start()          # it takes seconds, and a part that ended waits for none
    while not v.asked:
        if not lock_held(STATE / "lock"):
            w.look()
        time.sleep(vehicle_watch.LOOK_S)
    return 0


def take_down(v: Vehicle) -> int:
    let_reconcile_end(v.word, v.conf.get("vss_auth"))
    left = v.stop()
    if left:
        v.say("left behind: %s; run `down` again" % ", ".join(left))
        return 1
    if (RUN / "log").is_dir():                              # kept for a look: the logs of the last run only
        shutil.rmtree(LAST_LOG, ignore_errors=True)
        os.replace(RUN / "log", LAST_LOG)
    shutil.rmtree(RUN, ignore_errors=True)
    if RUN.exists():
        v.say("left behind: files of the run; run `down` again")
        return 1
    (STATE / "run.json").unlink()
    v.say("stopped, and nothing of this run is left")
    return 0


def down() -> int:
    with lock():
        run = read_run()
        if run is None:
            say("nothing of this program's is up")
            return 0
        return take_down(Vehicle(run))


def show(states: Sequence[State], conf: Optional[Dict[str, Any]]) -> None:
    for s in states:
        print("%-11s %-7s %s" % (s.name, s.word, redact(s.why, conf)), flush=True)


def kept_runs() -> List[Path]:
    """The directories in which a run of the vehicle keeps the drive's values."""
    return sorted((RUN / "runs").glob("*-vehicle-*/up"))


def finish_withdrawal() -> None:
    """At a start: what a withdrawal could not delete goes now, and it is said."""
    if owner.state_of(CONSENT, owner.consent.RECORDER) == owner.consent.WITHDRAWN and owner.drive_left(kept_runs()):
        failed = owner.forget_drive(kept_runs())
        say("%s: %s" % (LEFT_AFTER, failed) if failed else "values of a drive were left after the consent was withdrawn: they are deleted now")


def recorder_state(running: Optional[bool]) -> State:
    """The record's word, and whether the witness runs; None when no vehicle is up."""
    state = owner.state_of(CONSENT, owner.consent.RECORDER)
    if state != owner.consent.GIVEN:
        return State("recorder", "off", "consent %s: no value of the drive is kept" % state)
    if running is None:
        return State("recorder", "off", "consent given: it runs with the vehicle")
    return State("recorder", "live", "the drive's values are kept on this computer until `down`") if running else State(
        "recorder", "failed", "the stack's witness, which keeps the values, is not running")


def consent_state() -> State:
    return State("consent", *owner.summary(CONSENT))


def renew_consent() -> None:
    """A yes to an older text of a purpose counts as not asked (owner.py, THE TEXT)."""
    old = owner.renew(CONSENT)
    if old:
        say("what these purposes cover is said differently since the user's yes, so they count as not asked: %s. To give them: "
            "sdv/vehicle/vehicle.py consent give %s" % (", ".join(old), " ".join(old)))


def consents(words: str, purposes: Sequence[str]) -> int:
    """`consent show`, `consent give P...` and `consent withdraw P...`."""
    if os.geteuid() == 0:
        raise VehicleError("refused: run it as the login, never as root")
    renew_consent()
    if words != "show":
        if not purposes:
            raise VehicleError("name the purposes: " + ", ".join(owner.consent.PURPOSES))
        owner.change(CONSENT, owner.consent.GIVEN if words == "give" else owner.consent.WITHDRAWN, purposes)
        run = read_run()
        if run is not None and "stack" in run["parts"]:
            why = Vehicle(run).follow_consent()
            if why:
                raise VehicleError("the record is written, and the connector follows it; " + why)
    elif purposes:
        raise VehicleError("show takes no purpose")
    for purpose, word, why in owner.rows(CONSENT):
        print("%-8s %-12s %s" % (purpose, word, why), flush=True)
    return 0


def hand_over(config: Path, cockpit: bool, yes: bool, board_free: bool) -> int:
    """The vehicle's side back to a new owner's state (owner.py): said first, done only with --yes."""
    if os.geteuid() == 0:
        raise VehicleError("refused: run it as the login, never as root")
    conf = read_config(config)
    orin = conf["role"] == "orin"
    if orin != (platform.machine() == "aarch64"):
        raise VehicleError("refused: the config's role is not this machine's")
    if cockpit and "cockpit" not in conf:
        raise VehicleError("--cockpit needs the config's cockpit section")
    if yes and orin and not board_free:
        raise VehicleError("refused: give --board-free once you know that nothing measures on the Orin; not every run can be seen from here")
    v = Vehicle({"word": "0" * 12, "config": conf, "parts": []})
    with lock():
        if read_run() is not None:
            raise VehicleError("refused, nothing changed: a vehicle is up, or its last run left something: run `down` first")
        why = measuring(orin, conf.get("standing", ())) or others_stack()
        if why:
            raise VehicleError(redact("refused, nothing changed: " + "; ".join(why), conf))
        todo = owner.steps(conf, CONSENT, COCKPIT_REPORT.parent, [LAST_LOG], v.bin, quiet)
        if cockpit:
            todo.append(owner.Step("clear our own app's data on the Pi 5 (the app then asks for its permissions again; an assistant's "
                                   "model file goes too)", lambda: clear_cockpit(v)))
        failed = 0
        for step in todo:
            said = step.do() if yes else ""
            failed += bool(said)
            v.say(("NOT done, %s: " % said if said else "done: " if yes else "would ") + step.what)
        if not cockpit:
            v.say("left: our own app's data on the Pi 5 (give --cockpit, with the Pi 5 on)")
        for what in owner.LEFT:
            v.say("left: " + what)
        if not yes:
            v.say("nothing is changed yet: give --yes to do it")
        elif failed:
            v.say("%d of %d steps are not done: run it again" % (failed, len(todo)))
        else:
            v.say("handed over: nobody was asked yet, so nothing is sent or kept until the new owner says so")
        return 1 if failed or not yes else 0


def clear_cockpit(v: Vehicle) -> str:
    """Our app's data through the adb server, one that runs already or one started for this and stopped again."""
    own = False
    if v.orin and adb_server() is None:
        if quiet(v.cockpit_orin("server", "start", "--serial-file", v.cockpit["serial_file"]), READY_S)[0] != 0:
            return "the adb server did not start"
        own = True
    try:
        return owner.clear_app(v.adb, serial_of(v.cockpit["serial_file"]), quiet)
    finally:
        if own:
            quiet(v.cockpit_orin("server", "stop"), 60)


def status() -> int:
    run = read_run()
    if run is not None and run.get("boot", boot_id()) != boot_id():
        say("the last run was cut off with its boot: nothing of it runs, and the next `up` clears it away first")
        run = None
    under_way = lock_held(STATE / "lock")
    if run is None:
        show([State(p, "off", why_off(p, None)) for p in PARTS] + [
            recorder_state(None), consent_state(), *app_states(), boot_state(None)], None)
        for note in others_stack():
            say(note)
        if under_way:                                     # it has written no run yet: it waits for a port, or for the boot
            say(AT_WORK)
        return 1
    later = [p for p in run["parts"] if p not in run.get("started", run["parts"])] if under_way else []
    v = Vehicle(dict(run, parts=[p for p in run["parts"] if p not in later]))
    states = [v.read(p) if p in v.run["parts"] else State(p, "off", NOT_YET if p in later else why_off(p, run)) for p in PARTS]
    states += [v.recorder(), consent_state(), *app_states(), boot_state(run)] + v.boards()
    show(states, v.conf)
    for note in (update_answer(v.conf), app_note(v), cloud_note(v)):
        if note:
            v.say(note)
    if under_way:
        say(AT_WORK)
    return 1 if any(s.word == "failed" for s in states) else 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="vehicle.py", description="Start, stop and report the vehicle's programs on the Orin.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    u = sub.add_parser("up", help="start the parts the config describes, in order")
    u.add_argument("--config", type=Path, default=CONFIG, help="the config file, outside the repo (default: sdv-vehicle.json in ~/.config)")
    u.add_argument("--without", action="append", choices=OPTIONAL, default=[], metavar="PART", help="leave a part out: " + ", ".join(OPTIONAL))
    u.add_argument("--connector", action="store_true", help="start the connector to the cloud too")
    u.add_argument("--wait", type=float, default=90.0, metavar="S", help="wait so long for every part to show output (default 90)")
    u.add_argument("--board-free", action="store_true",
                   help="nothing measures on the Orin now: needed there, and a run that is seen still refuses")
    sub.add_parser("status", help="every part and board: live, off or failed, with the reason")
    sub.add_parser("down", help="stop what up started, and nothing else")
    u.add_argument("--boot", action="store_true", help="the unit's: wait for the boot first, and one attempt per boot")
    e = sub.add_parser("enable", help="run `up` once at each boot, by a user unit; prints what it writes and needs --yes")
    e.add_argument("--yes", action="store_true", help="write it")
    e.add_argument("--config", type=Path, default=CONFIG, help="as for up")
    e.add_argument("--without", action="append", choices=OPTIONAL, default=[], metavar="PART", help="as for up")
    e.add_argument("--connector", action="store_true", help="start the connector to the cloud at each boot too")
    c = sub.add_parser("consent", help="the user's consent for each purpose the car sends data for: show, give or withdraw")
    c.add_argument("words", choices=("show", "give", "withdraw"))
    c.add_argument("purposes", nargs="*", metavar="PURPOSE", help="all, or " + ", ".join(owner.consent.PURPOSES))
    h = sub.add_parser("hand-over", help="the vehicle's side back to a new owner's state; prints what it would do and needs --yes")
    h.add_argument("--yes", action="store_true", help="do it")
    h.add_argument("--cockpit", action="store_true", help="also our own app's data on the Pi 5, which must be on")
    h.add_argument("--config", type=Path, default=CONFIG, help="as for up")
    h.add_argument("--board-free", action="store_true", help="as for up")
    sub.add_parser("disable", help="take that unit away again")
    a = sub.add_parser("_again")
    a.add_argument("--plays", action="store_true")
    a.add_argument("argv", nargs=argparse.REMAINDER)
    b = sub.add_parser("_beside")
    b.add_argument("--untimed", action="store_true")
    b.add_argument("--join", type=int)
    b.add_argument("mark", type=Path)
    b.add_argument("argv", nargs=argparse.REMAINDER)
    sub.add_parser("_watch")
    args = ap.parse_args(argv)
    try:
        if args.cmd in ("_again", "_beside"):
            return again(args.argv, args.mark if args.cmd == "_beside" else None, not getattr(args, "untimed", False),
                         getattr(args, "plays", False), getattr(args, "join", None))
        if sys.platform != "linux":
            raise VehicleError("it runs on Linux")
        if args.cmd == "_watch":
            return watch()
        if args.cmd == "enable":
            return enable(args.config, args.without, args.connector, args.yes)
        if args.cmd == "consent":
            if args.purposes == ["all"]:
                args.purposes = list(owner.consent.PURPOSES)
            if set(args.purposes) - set(owner.consent.PURPOSES):
                raise VehicleError("no such purpose; there are " + ", ".join(owner.consent.PURPOSES))
            return consents(args.words, args.purposes)
        if args.cmd == "hand-over":
            return hand_over(args.config, args.cockpit, args.yes, args.board_free)
        if args.cmd == "disable":
            return disable()
        if args.cmd == "up" and args.boot:
            return up_at_boot(args.config, args.without, args.connector, args.wait)
        if args.cmd == "up":
            return up(args.config, args.without, args.connector, args.wait, args.board_free)
        return down() if args.cmd == "down" else status()
    except (VehicleError, vehicle_boot.BootError, owner.OwnerError) as exc:
        print("vehicle: " + redact(str(exc)), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
