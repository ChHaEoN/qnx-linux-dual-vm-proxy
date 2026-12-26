"""owner.py -- the vehicle's user and its owner (sdv/vehicle): the consent record, and what `vehicle.py hand-over` takes away.

THE CONSENT RECORD  sdv/connector/consent.py is its form and its meaning; this file is its one writer. It lies in a directory
of its own, which stack.py mounts read-only into the connector. A change is a whole new file under the same name, so the
connector never meets half a record, and it reads the record at every step: a withdrawal needs no restart. Of each purpose the
record knows three states: given, withdrawn and never asked. Only the first lets anything be sent or kept.

THE TEXT  What the user says yes to is the purpose's row in README.md. TEXT numbers it, and TEXT_FILE beside the record keeps the
number each yes was given to; the record itself has no place for it. When a row says more than before, its number goes up: a yes to
the older text counts as not asked, and renew() takes it out of the record. A yes without a number is one to text 1.

THE RECORDER  is a purpose too. The stack's witness reads the record itself and keeps the drive's values while it is given; a
withdrawal also deletes what the vehicle's run had kept (forget_drive), whether or not anything still writes there.

THE HAND-OVER  brings the vehicle's side back to a new owner's state: the consent record deleted, so that nobody was asked, the
wishes and reports of the cockpit, the agent's own files, the last run's logs and the trip. The update's state and logs stay
(they belong to the car, not to a person), and so does the odometer. What it does not reach is named in LEFT.

Does not demonstrate: that a user was informed before consenting, that a stack started without vehicle.py meets a renewed
record, or that a deleted file cannot be recovered from the disk.
"""
from __future__ import annotations

import fcntl
import importlib.util
import json
import os
import shutil
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Sequence, Tuple

CONNECTOR = Path(__file__).resolve().parents[1] / "connector"


def _load(name: str) -> Any:
    """A module of the connector's by its file: that directory holds modules with common names, so it stays off sys.path."""
    spec = importlib.util.spec_from_file_location("sdv_" + name, CONNECTOR / (name + ".py"))
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["sdv_" + name] = module
    spec.loader.exec_module(module)
    return module


def _load_startstamp() -> Any:
    before = sys.modules.get("limits")
    sys.modules["limits"] = _load("limits")          # what its `import limits` finds
    try:
        return _load("startstamp")
    finally:
        del sys.modules["limits"]
        if before is not None:
            sys.modules["limits"] = before


consent = _load("consent")
startstamp = _load_startstamp()
TEXT = {"drive": 1, "cockpit": 2, "remote": 1, "recorder": 1}          # cockpit 2 names the link and what became of a wish
TEXT_FILE = "texts.json"
APP_PACKAGE = "sdv.cockpit"          # our own app; nothing else of the Pi 5 is touched
AGENT_FILES = ("ledger.json", "downlink.json")          # cockpit_agent.py's state directory
SPOOL_FILE = "desired.json"          # sdv/connector/spool.py
RECORDER_CSV, WITNESS_LOG = "vss-recorder.csv", "vss-witness.jsonl"          # sdv/stack/stack.py: the drive's values in a run
WITNESS_OLD = WITNESS_LOG + ".1"          # witness.py --keep-bytes renames its full file to this
IN_FLIGHT_S = 0.5            # design: a delivery the witness had judged before the record changed is written by then
HOW = "sdv/vehicle/vehicle.py consent give all"
LEFT = ("the cloud's copy: sdv/cloud/twinctl.py erase-car", "the device key and the car's identity in the cloud",
        "the Android settings outside our app, and Android's own accounts", "the Wi-Fi networks of the boards",
        "bench runs of stack.py kept elsewhere", "the odometer, the update's state and its logs, which stay with the car")


class OwnerError(Exception):
    """The command cannot go on; the message holds no path."""


# --- consent --------------------------------------------------------------------------------------------------------------

def make_dir(directory: Path) -> Path:
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    return directory


def _write(directory: Path, name: str, data: bytes) -> None:
    new = directory / (name + ".new")
    fd = os.open(new, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(new, directory / name)
    at_dir = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(at_dir)
    finally:
        os.close(at_dir)


def _texts(directory: Path) -> Dict[str, int]:
    """The text each yes was given to; a file that cannot be read says nothing."""
    try:
        doc = json.loads((directory / TEXT_FILE).read_text(encoding="ascii"))
        return {p: n for p, n in doc.items() if type(n) is int}
    except (OSError, ValueError, AttributeError, RecursionError):
        return {}


def _outdated(directory: Path, entries: Dict[str, Tuple[str, int]]) -> List[str]:
    texts = _texts(directory)
    return [p for p in consent.PURPOSES if p in entries and entries[p][0] == consent.GIVEN and texts.get(p, 1) != TEXT[p]]


def renew(directory: Path) -> List[str]:
    """Take each yes to an older text out of the record; the purposes that were, for the caller to say."""
    if not (directory / consent.FILE).exists():
        return []
    with open(directory / "lock", "a", encoding="ascii") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        entries, _why = consent.read_entries(directory)
        old = _outdated(directory, entries) if entries else []
        if entries and old:
            _write(directory, consent.FILE, consent.encode({p: e for p, e in entries.items() if p not in old}))
    return old


def change(directory: Path, state: str, purposes: Sequence[str], now_ms: Optional[int] = None) -> None:
    """Write `state` for these purposes. A record that cannot be read counts as everything withdrawn, never as given."""
    make_dir(directory)
    at = time.time_ns() // 1_000_000 if now_ms is None else now_ms
    # a lock of its own: a withdrawal is never refused because an `up` is at work
    with open(directory / "lock", "a", encoding="ascii") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        entries, _why = consent.read_entries(directory)
        if entries is None:
            entries = {p: (consent.WITHDRAWN, at) for p in consent.PURPOSES}
        for p in _outdated(directory, entries):
            del entries[p]
        entries.update({p: (state, at) for p in purposes})
        if state == consent.GIVEN:
            for p in purposes:
                need = consent.NEEDS.get(p)
                if need is not None and need not in consent.judge(entries).allowed:
                    raise OwnerError("refused, nothing changed: %s needs %s, which is not given" % (p, need))
        _write(directory, consent.FILE, consent.encode(entries))
        # After the record: cut off in between, the yes counts as not asked. Every yes left here is one to today's text, and a
        # number does not outlive its yes.
        texts = {p: TEXT[p] for p, (word, _at) in entries.items() if word == consent.GIVEN}
        _write(directory, TEXT_FILE, (json.dumps(texts, sort_keys=True) + "\n").encode("ascii"))


def rows(directory: Path) -> List[Tuple[str, str, str]]:
    """(purpose, one of consent.STATES, when or why) of every purpose, the update's included."""
    entries, why = consent.read_entries(directory) if directory.is_dir() else ({}, None)
    allowed = frozenset() if entries is None else consent.judge(entries).allowed
    out = []
    for p, state in consent.said(entries, consent.PURPOSES):
        said = "nothing is sent or kept for it"
        if entries is None:
            said = "the record is refused (%s): " % why + said
        elif p in entries:
            said = "since " + time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(entries[p][1] // 1000))
            if state == consent.GIVEN and p not in allowed:
                said += ", but it needs %s, which is not given" % consent.NEEDS[p]
        out.append((p, state, said))
    return out + [(consent.UPDATE, "always", "what the car's software update needs for safety and security: no consent covers it")]


def state_of(directory: Path, purpose: str) -> str:
    return next(state for p, state, _ in rows(directory) if p == purpose)


def summary(directory: Path) -> Tuple[str, str]:
    """(word, text) for `status`: live when a purpose is given, off when none is, failed for a refused record."""
    got = rows(directory)[:-1]
    states = {state for _, state, _ in got}
    if states == {consent.UNREADABLE}:
        return "failed", "the record cannot be read, so only the update's data may be sent"
    if states == {consent.NEVER}:
        return "off", "never asked: nothing is sent but the update's data, nothing is kept. To give it: " + HOW
    return "live" if consent.GIVEN in states else "off", ", ".join("%s %s" % (p, state) for p, state, _ in got)


def _holds_a_value(log: Path) -> bool:
    """A line that is not one of the witness's own marks (its start, its subscription, its end) counts as a value."""
    with open(log, encoding="utf-8", errors="replace") as lines:
        for line in lines:
            try:
                event = json.loads(line)["event"]
            except (ValueError, KeyError, TypeError):
                return True
            if event == "value":
                return True
    return False


def drive_left(up_dirs: Sequence[Path]) -> bool:
    """Whether one of these runs still holds values of the drive, or cannot be read."""
    try:
        return any((up / RECORDER_CSV).exists() or any(_holds_a_value(p) for p in (up / WITNESS_OLD, up / WITNESS_LOG) if p.exists())
                   for up in up_dirs)
    except OSError:
        return True


def forget_drive(up_dirs: Sequence[Path]) -> str:
    """After the withdrawal: the values these runs kept go, the recorder's file and the witness's two. "" or why not."""
    time.sleep(IN_FLIGHT_S)
    try:
        for up in up_dirs:
            (up / RECORDER_CSV).unlink(missing_ok=True)
            (up / WITNESS_OLD).unlink(missing_ok=True)
            if (up / WITNESS_LOG).is_file():
                os.truncate(up / WITNESS_LOG, 0)          # it is open for appending there: its next line is the first again
    except OSError as exc:
        return "what was kept is not deleted: " + (exc.strerror or "error")
    return ""


# --- the hand-over ----------------------------------------------------------------------------------------------------------

class Step(NamedTuple):
    what: str
    do: Callable[[], str]          # "" when done, or why not


def _remove(paths: Sequence[Path]) -> str:
    for p in paths:
        try:
            shutil.rmtree(p) if p.is_dir() and not p.is_symlink() else p.unlink(missing_ok=True)
        except OSError as exc:
            return exc.strerror or "error"
    return ""


def _spool(path: Path) -> str:
    """A waiting request keeps the image it asks for (the update's) and loses the scenario (the person's wish)."""
    try:
        record = json.loads(path.read_text(encoding="ascii"))
        image = record["image_id"]
    except FileNotFoundError:
        return ""
    except (OSError, ValueError, KeyError, TypeError):
        image = None
    if not isinstance(image, str):
        return _remove([path])
    try:
        new = path.with_name(".%s.tmp" % path.name)
        new.write_text(json.dumps({"image_id": image, "scenario": None}, sort_keys=True, separators=(",", ":")), encoding="ascii")
        os.replace(new, path)
    except OSError as exc:
        return exc.strerror or "error"
    return ""


def steps(conf: Dict[str, Any], consent_dir: Path, cockpit_run: Path, last: Sequence[Path], bin_dir: Path,
          quiet: Callable[..., Tuple[int, str]]) -> List[Step]:
    """What the hand-over does on this computer, in order. `cockpit_run` holds the agent's report/ and desired/."""
    out = [Step("delete the consent record, so that the new owner is asked anew", lambda: _remove(
        [consent_dir / f for f in (consent.FILE, TEXT_FILE)]))]
    if "spool_dir" in conf.get("connector", {}):
        out.append(Step("take the asked scenario out of the request that waits for the updater",
                        lambda: _spool(Path(conf["connector"]["spool_dir"]) / SPOOL_FILE)))
    out.append(Step("delete the cockpit's reports and the wishes from the cloud", lambda: _remove(
        [f for d in ("report", "desired") if (cockpit_run / d).is_dir() for f in sorted((cockpit_run / d).iterdir())])))
    if "cockpit" in conf:
        out.append(Step("delete the cockpit agent's record of settings and wishes (%s)" % ", ".join(AGENT_FILES),
                        lambda: _remove([Path(conf["cockpit"]["state_dir"]) / f for f in AGENT_FILES])))
    out.append(Step("delete the last run's logs", lambda: _remove(last)))
    if "car_state" in conf:
        out.append(Step("set the trip to 0 (the odometer stays)", lambda: "" if quiet(
            [bin_dir / "sdv-car-state", "reset-trip", "--state-dir", conf["car_state"]["state_dir"]])[0] == 0 else "sdv-car-state refused it"))
    return out


def clear_app(adb: Path, serial: str, quiet: Callable[..., Tuple[int, str]]) -> str:
    """Our own app's data on the Pi 5, by Android's own command. It also takes back the permissions a user granted the app and,
    in a build with the assistant, its model file."""
    if not serial:
        return "the Pi 5's address is not known"
    rc, out = quiet([adb, "-s", serial, "shell", "pm", "clear", "--user", "current", APP_PACKAGE], 60)
    return "" if rc == 0 and out.strip() == "Success" else "Android did not say Success"
