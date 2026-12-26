"""app_status.py -- the Orin-to-app status: the Orin's OTA status and the cockpit link state, sent to the Pi 5's cockpit
app as one explicit broadcast over adb (sdv/aaos; the application layer's plan is in the project's design notes).

    python3 sdv/aaos/app_status.py --serial SERIAL [--adb ADB] [--status FILE] [--report FILE] [--app-state FILE]

WHAT IT READS. Four files the Orin already writes, read only:
  status  the OTA status file (sdv/ota/ota_lite.py, STATUS_DIR/status.json, the default): exactly `image_id`,
          `scenario` and `result`, each by ota_lite's rules (an image id `sha256:` and 64 lower-case hex digits or
          null; a scenario of its token form or null; a result of RESULTS), at most STATUS_MAX_BYTES.
  report  the cockpit agent's report file (sdv/aaos/cockpit_agent.py, REPORT_DIR/report.json; no default, as the agent
          has none): `cockpit_link` only, `up` or `down`. The cockpit keys beside it are never read into a broadcast.
  app-state  the updater's word on its app (STATUS_DIR/app-state.json; no default): exactly `name` (APP_NAME_RE) and `state` (one
          of APP_STATES), at most APP_STATE_MAX_BYTES. It is sent as `app_name` and `app_state`. With the option the
          part is always sent: a `running` or `missing-until-parked` more than APP_STATE_MAX_AGE_S old is of an updater that
          has stopped looking and goes as APP_NOT_KNOWN, and no file goes as a null name with APP_NOT_KNOWN.
  refused  the cockpit agent's word on the last cloud wish it refused (WISH_FILE beside the report; no option): the setting and the
          reason, each of a closed set, sent as `wish_key` and `wish_reason`. It is only information, so a file that is missing, off its
          form, more than WISH_MAX_AGE_S old or more than WISH_AHEAD_S ahead of the clock is no part and refuses nothing; a send without
          the part takes it off the screen.
Another file that does not exist is no part, and nothing of it is sent. A status file of any other form than ota_lite's (an
extra or a missing key, a duplicate key, a value off its rule, a non-string, over its size, not JSON), a report that is
not one JSON object of its size with a `cockpit_link` of `up` or `down` (its other keys are not judged: they are never
sent), or a path that names no regular file (a FIFO, a device, a directory: refused before it is opened, so a writer
waiting on a FIFO is not let through) refuses the whole send: nothing is sent, not even the other file's part, so a
wrong value never reaches the device. With no part at all nothing is sent either. A refusal names the file and the
rule, never the value.

The link state sent is the last one the agent wrote. When the adb link itself is down, `down` cannot arrive, and the
app keeps the `up` it had. The agent sets the report's modification time at every poll: a report older than
REPORT_MAX_AGE_S is one of an agent that has stopped; when it still says `up`, that word is
left out of the send and the update status goes alone. An agent that ends in order leaves `down`, sent at any age.

WHAT IT SENDS. One `am broadcast` to the app's explicit component, COMPONENT, with the action ACTION and only the keys
of KEYS: `--es KEY VALUE` for a value, `--esn KEY` for a null (the status file's null image id or scenario). The argv is
built here word by word and given to adb as a list, never through a shell on this side; adb's `shell` joins the words
after it with spaces and the device's shell parses them, so every one of those words is held to WORD_RE (letters, digits
and `._:/-`), and every value is a fixed word or one of the token forms above, checked again where the argv is built.
The OTA part goes whole, its three keys each once, or not at all, as the app's model takes it; the link goes alone or
beside it. The serial is held to the bridge's SERIAL rule (vhal_form.serial_kind: an emulator's or a device's serial, or
HOST:PORT). `--include-stopped-packages` lets the broadcast reach an app that has not been opened since its install.

HOW IT REACHES THE PI 5. On the Orin, `--adb` names sdv/aaos/orin-adb, so the call goes through the adb server of the
Orin form's launcher (vhal_orin.py), which checked the route to the Pi 5 at its start; this sender opens no adb
connection of its own, runs neither `adb connect` nor `adb root`, and adds no route or listener. The receiver is not
exported: a broadcast reaches it only from the app's own uid, the system or root, so the send relies on the root adb
session that launcher opened (read on the emulator only). From WSL on the PC, `--adb` names the SDK's adb and `--serial`
the AVD's serial.

EXIT. 0 when adb exited 0 and `am` printed the completion line with TAKEN, the result code the app's receiver sets only
after it has written the status to its preferences file (a synchronous write; a write that fails answers REFUSED, though
the app's memory may show that status until its process ends: from memory of the platform, not checked). 1 when adb
failed, timed out or printed no completion line; when the code is REFUSED (the receiver ran and the app's model refused
the status); or when it is any other code (no receiver set one: the app not installed, the receiver not reached, or an
app older than the code). A send that timed out exits 1, but only the `docker exec` client is killed: the adb client
it started inside `sdv-aaos-adb` may go on, so the status may still arrive, and such clients add up in a reused server
(not checked, as for the sink). 2 for a refusal before adb runs. That `am` sends the broadcast ordered and prints its
final result code on DONE_RE's line was read on the emulator only; where it does not, no send exits 0.

Standard library only, and sdv/aaos's vhal_form. Every period and size here is a design value. Nothing here is a
result.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import stat
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, TextIO, Tuple

sys.dont_write_bytecode = True     # no __pycache__ beside the modules it imports
import cockpit_rule as cr  # noqa: E402
import vhal_form as vf  # noqa: E402

PACKAGE = "sdv.cockpit"
COMPONENT = PACKAGE + "/.StatusReceiver"
ACTION = "sdv.cockpit.action.STATUS"
OTA_KEYS = ("image_id", "scenario", "result")         # ota_lite's status record, in its order
LINK_KEY = "cockpit_link"                             # cockpit_agent's LINK_KEY
APP_KEYS = ("app_name", "app_state")
WISH_KEYS = ("wish_key", "wish_reason")
KEYS = OTA_KEYS + (LINK_KEY,) + APP_KEYS + WISH_KEYS
WISH_FILE = cr.REFUSED_FILE
WISH_SETTINGS = cr.SETTABLE
WISH_REASONS = cr.REFUSALS
WISH_MAX_BYTES = 128                                  # design: the longest key and reason fit
WISH_MAX_AGE_S = 60.0                                 # design: the report's; the agent sets both times at each poll
WISH_AHEAD_S = 5.0                                    # design: one poll of the agent; further ahead, the clock was set back since
APP_STATES = ("running", "missing", "missing-until-parked")
APP_NOT_KNOWN = "not-known"        # in the broadcast only: no updater has looked lately
RESULTS = ("applied", "rolled-back", "refused")       # ota_lite's RESULTS
LINKS = ("up", "down")                                # cockpit_agent's LINK_UP, LINK_DOWN
IMAGE_ID_RE = re.compile(r"sha256:[0-9a-f]{64}")      # ota_lite's _IMAGE_ID
SCENARIO_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,47}")  # ota_lite's _SCENARIO
APP_NAME_RE = re.compile(r"(?=.{1,32}\Z)[a-z][a-z0-9]*(-[a-z][a-z0-9]*)*")
APP_STATE_MAX_BYTES = 128                             # design: the longest name and state fit
APP_STATE_MAX_AGE_S = 60.0                            # design: several of the updater's looks
STATUS_PATH = "/run/sdv-local/status/v1/status.json"  # ota_lite's STATUS_DIR and STATUS_FILE
STATUS_MAX_BYTES = 256                                # ota_lite's STATUS_MAX_BYTES
REPORT_MAX_BYTES = 4096                               # design: the agent's report holds the table's keys and the link
# design: an `up` of this age is from an agent that has stopped. A running one whose link is up sets the time at each poll, more
# often than this even when every wait of a poll runs to its limit. sdv/vehicle takes this constant. The Display and the connector
# give the same file three polls only, since they show the link as it is now (sdv/display/README.md).
REPORT_MAX_AGE_S = 60.0
WORD_RE = re.compile(r"[A-Za-z0-9._:/-]+\Z")          # each word that reaches the device's shell
ADB_TIMEOUT_S = 4.0                                   # design: with the start and the two files under cockpitpush's STATUS_TIMEOUT_NS
DONE_RE = re.compile(r"Broadcast completed: result=(-?[0-9]+)")   # am's completion line and its final result code
TAKEN = 1                                             # design: the receiver kept the status (StatusChannel.TAKEN)
REFUSED = 2                                           # design: the receiver ran and refused it (StatusChannel.REFUSED)

Runner = Callable[[List[str], float], Tuple[int, str]]
Pairs = List[Tuple[str, Optional[str]]]


class Refused(ValueError):
    """A file, a key, a value or a serial outside the rules: nothing is sent."""


def _no_constant(_name: str) -> Any:
    raise ValueError("NaN and Infinity are not JSON")


def _no_duplicates(pairs: List[Tuple[str, Any]]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for k, v in pairs:
        if k in out:
            raise ValueError("a key stands twice")
        out[k] = v
    return out


def _load(path: Path, what: str, limit: int) -> Optional[Dict[str, Any]]:
    """The file's one JSON object, None when the file does not exist; Refused for anything else. The path is stat-ed and
    refused when it is not a regular file before it is opened (a FIFO, a device or a directory is never opened, so a
    writer waiting on it is not let through); it is then opened without blocking or a controlling terminal, and the
    descriptor is checked again, for a path swapped in between."""
    try:
        st = os.stat(path)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise Refused("the %s file cannot be read (%s)" % (what, exc.strerror or type(exc).__name__)) from None
    if not stat.S_ISREG(st.st_mode):
        raise Refused("the %s file is not a regular file" % what)
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOCTTY", 0)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise Refused("the %s file cannot be read (%s)" % (what, exc.strerror or type(exc).__name__)) from None
    try:
        regular = stat.S_ISREG(os.fstat(fd).st_mode)
    except OSError:
        regular = False
    if not regular:
        os.close(fd)
        raise Refused("the %s file is not a regular file" % what)
    with os.fdopen(fd, "rb") as f:
        try:
            data = f.read(limit + 1)
        except OSError as exc:
            raise Refused("the %s file cannot be read (%s)" % (what, exc.strerror or type(exc).__name__)) from None
    if len(data) > limit:
        raise Refused("the %s file is over %d bytes" % (what, limit))
    try:
        doc = json.loads(data.decode("ascii"), object_pairs_hook=_no_duplicates, parse_constant=_no_constant)
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise Refused("the %s file is not one JSON object in ASCII with each key once" % what) from None
    if not isinstance(doc, dict):
        raise Refused("the %s file is not a JSON object" % what)
    return doc


def value_ok(key: str, value: Optional[str]) -> bool:
    """Whether value is one the key may carry: by ota_lite's rules for the status keys, up or down for the link, a name and a state for the app; never
    for a key outside KEYS (the allowlist)."""
    if key == "image_id":
        return value is None or (isinstance(value, str) and IMAGE_ID_RE.fullmatch(value) is not None)
    if key == "scenario":
        return value is None or (isinstance(value, str) and SCENARIO_RE.fullmatch(value) is not None)
    if key == "result":
        return isinstance(value, str) and value in RESULTS
    if key == LINK_KEY:
        return isinstance(value, str) and value in LINKS
    if key == "app_name":
        return value is None or (isinstance(value, str) and APP_NAME_RE.fullmatch(value) is not None)
    if key == "app_state":
        return isinstance(value, str) and value in APP_STATES + (APP_NOT_KNOWN,)
    if key == "wish_key":
        return isinstance(value, str) and value in WISH_SETTINGS
    if key == "wish_reason":
        return isinstance(value, str) and value in WISH_REASONS
    return False


def read_status(path: Any) -> Optional[Dict[str, Optional[str]]]:
    """The OTA status file's three keys, None when there is no file; Refused when it is not of ota_lite's form."""
    doc = _load(Path(path), "status", STATUS_MAX_BYTES)
    if doc is None:
        return None
    if set(doc) != set(OTA_KEYS):
        raise Refused("the status file does not hold exactly %s" % ", ".join(OTA_KEYS))
    for k in OTA_KEYS:
        if not value_ok(k, doc[k]):
            raise Refused("the status file's %s is off its rule" % k)
    return {k: doc[k] for k in OTA_KEYS}


def read_link(path: Any) -> Optional[str]:
    """The report's cockpit_link, None when there is no file; Refused when the report has no link of its two values. None
    too for an `up` last touched more than REPORT_MAX_AGE_S ago (a time ahead of the clock is not judged)."""
    doc = _load(Path(path), "report", REPORT_MAX_BYTES)
    if doc is None:
        return None
    if LINK_KEY not in doc or not value_ok(LINK_KEY, doc[LINK_KEY]):
        raise Refused("the report file's %s is missing or not one of %s" % (LINK_KEY, ", ".join(LINKS)))
    try:
        age = time.time() - os.stat(path).st_mtime
    except OSError as exc:
        raise Refused("the report file cannot be read (%s)" % (exc.strerror or type(exc).__name__)) from None
    link: str = doc[LINK_KEY]
    return None if link == "up" and age > REPORT_MAX_AGE_S else link


def read_app(path: Any) -> Dict[str, Optional[str]]:
    """The updater's app and its state; APP_NOT_KNOWN for any state but `missing` last touched more than APP_STATE_MAX_AGE_S ago (a
    time ahead of the clock is not judged), and with a null name when there is no file; Refused when the file is not of its form."""
    doc = _load(Path(path), "app-state", APP_STATE_MAX_BYTES)
    if doc is None:
        return {"app_name": None, "app_state": APP_NOT_KNOWN}
    if set(doc) != {"name", "state"}:
        raise Refused("the app-state file does not hold exactly name, state")
    if doc["name"] is None or not value_ok("app_name", doc["name"]):
        raise Refused("the app-state file's name is off its rule")
    if doc["state"] not in APP_STATES:
        raise Refused("the app-state file's state is off its rule")
    try:
        age = time.time() - os.stat(path).st_mtime
    except OSError as exc:
        raise Refused("the app-state file cannot be read (%s)" % (exc.strerror or type(exc).__name__)) from None
    old = doc["state"] != "missing" and age > APP_STATE_MAX_AGE_S
    return {"app_name": doc["name"], "app_state": APP_NOT_KNOWN if old else doc["state"]}


def read_wish(report_path: Any) -> Optional[Dict[str, Optional[str]]]:
    """The last refused wish's setting and reason, from WISH_FILE beside the report; None when there is none to show: no file, one
    off its form or one last touched more than WISH_MAX_AGE_S ago or more than WISH_AHEAD_S ahead of the clock (an agent
    that runs sets the time again at its next poll; one that was killed never does)."""
    path = Path(report_path).parent / WISH_FILE
    try:
        doc = _load(path, "refused wish", WISH_MAX_BYTES)
        if doc is None or set(doc) != {"version", "key", "reason"} or type(doc["version"]) is not int \
                or doc["version"] != cr.REFUSED_VERSION \
                or not -WISH_AHEAD_S <= time.time() - os.stat(path).st_mtime <= WISH_MAX_AGE_S:
            return None
    except (Refused, OSError):
        return None
    out: Dict[str, Optional[str]] = {"wish_key": doc["key"], "wish_reason": doc["reason"]}
    return out if all(value_ok(k, v) for k, v in out.items()) else None


def device_word(word: Any) -> str:
    """word, or Refused when it holds a character outside WORD_RE's set (it reaches the device's shell)."""
    if not (isinstance(word, str) and WORD_RE.match(word)):
        raise Refused("a word for the device's shell holds a character outside its set")
    return word


def broadcast_argv(adb: str, serial: str, pairs: Sequence[Tuple[str, Optional[str]]]) -> List[str]:
    """The adb argv of one explicit broadcast of pairs (each key of KEYS once, each value by its rule, and the OTA part
    whole: all of OTA_KEYS or none, as the app's model takes it); Refused else."""
    try:
        vf.serial_kind(serial)
    except vf.FormRefused:
        raise Refused("the serial is of no adb form (an emulator's or a device's serial, or HOST:PORT)") from None
    if not pairs:
        raise Refused("nothing to send")
    seen = set()
    words = ["am", "broadcast", "-a", ACTION, "-n", COMPONENT, "--include-stopped-packages"]
    for key, value in pairs:
        if key in seen:
            raise Refused("a key given twice")
        seen.add(key)
        if not value_ok(key, value):            # the allowlist: value_ok takes no key outside KEYS
            raise Refused("a key off the allowlist, or its value off its rule")
        words += ["--esn", key] if value is None else ["--es", key, value]
    if seen & set(OTA_KEYS) and not set(OTA_KEYS) <= seen:
        raise Refused("the OTA part is not whole (%s, each once)" % ", ".join(OTA_KEYS))
    if seen & set(APP_KEYS) and not set(APP_KEYS) <= seen:
        raise Refused("the app part is not whole (%s, each once)" % ", ".join(APP_KEYS))
    if seen & set(WISH_KEYS) and not set(WISH_KEYS) <= seen:
        raise Refused("the wish part is not whole (%s, each once)" % ", ".join(WISH_KEYS))
    said = dict(pairs)
    if "app_name" in said and said["app_name"] is None and said["app_state"] != APP_NOT_KNOWN:
        raise Refused("the app part has no name")
    return [adb, "-s", device_word(serial), "shell"] + [device_word(w) for w in words]


def run_adb(argv: List[str], timeout: float) -> Tuple[int, str]:
    """Run argv as a list, no shell; (exit status, stdout and stderr). -1 when it timed out or could not start."""
    try:
        p = subprocess.run(argv, shell=False, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, timeout=timeout, check=False, text=True, errors="replace")
    except (subprocess.TimeoutExpired, OSError):
        return -1, ""
    return p.returncode, p.stdout or ""


def pairs_of(status: Optional[Dict[str, Optional[str]]], link: Optional[str],
             app: Optional[Dict[str, Optional[str]]] = None, wish: Optional[Dict[str, Optional[str]]] = None) -> Pairs:
    out: Pairs = []
    if status is not None:
        out += [(k, status[k]) for k in OTA_KEYS]
    if link is not None:
        out.append((LINK_KEY, link))
    if app is not None:
        out += [(k, app[k]) for k in APP_KEYS]
    if wish is not None:
        out += [(k, wish[k]) for k in WISH_KEYS]
    return out


def send(adb: str, serial: str, status_path: Any, report_path: Any, runner: Runner, err: TextIO,
         app_path: Any = None) -> int:
    """Read the files, send their allowlisted keys in one broadcast; the exit code of the CLI."""
    try:
        status = read_status(status_path)
        link = read_link(report_path) if report_path is not None else None
        app = read_app(app_path) if app_path is not None else None
        wish = read_wish(report_path) if report_path is not None else None
        argv = broadcast_argv(adb, serial, pairs_of(status, link, app, wish))
    except Refused as exc:
        err.write("app_status: refused, nothing sent: %s\n" % exc)
        return 2
    rc, out = runner(argv, ADB_TIMEOUT_S)
    sent = ", ".join(argv[i + 1] for i, w in enumerate(argv) if w in ("--es", "--esn"))
    codes = [int(m.group(1)) for m in (DONE_RE.match(line) for line in out.splitlines()) if m]
    if rc != 0 or not codes:
        err.write("app_status: adb failed or printed no completion line (exit %d); keys %s\n" % (rc, sent))
        return 1
    if codes[0] == REFUSED:
        err.write("app_status: the app refused the status; keys %s\n" % sent)
        return 1
    if codes[0] != TAKEN:
        err.write("app_status: no receiver took the status (result code %d); keys %s\n" % (codes[0], sent))
        return 1
    err.write("app_status: sent and taken by the app: %s\n" % sent)
    return 0


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="app_status.py", description="Send the Orin's OTA status and cockpit link state "
                                 "to the cockpit app as one explicit broadcast over adb.")
    ap.add_argument("--serial", required=True, help="the device's adb serial (HOST:PORT for the Pi 5)")
    ap.add_argument("--adb", default="adb", help="adb's path (on the Orin: sdv/aaos/orin-adb)")
    ap.add_argument("--status", default=STATUS_PATH, help="the OTA status file (default: %s)" % STATUS_PATH)
    ap.add_argument("--report", default=None, help="the cockpit agent's report file (none: no link is sent)")
    ap.add_argument("--app-state", default=None, help="the updater's word on its app (none: nothing is said of it)")
    return ap


def main(argv: Optional[Sequence[str]] = None, runner: Optional[Runner] = None, err: Optional[TextIO] = None) -> int:
    args = parser().parse_args(argv)
    return send(args.adb, args.serial, args.status, args.report, runner if runner is not None else run_adb,
                err if err is not None else sys.stderr, args.app_state)


if __name__ == "__main__":
    sys.exit(main())
