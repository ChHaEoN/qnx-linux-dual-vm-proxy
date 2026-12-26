"""ota_update.py -- what ota-lite exchanges with the vehicle's user and the vehicle around an update (sdv/ota).

Files only, one JSON object each, read without following a link and never past a bound:

  update.json         status directory, ota-lite's: the update that is offered, runs or has ended, with the signed statement's
                      `information` (purpose, changes, minutes, what does not work, instructions). A display shows it.
  update-answer.json  spool directory, the display side's: {"statement", "ask", "answer"}. It counts only for the offer whose
                      statement digest and `ask` it repeats. `shown`: the text was on the screen; `yes` / `no`: the user's.
  the vehicle's file  the manifest's ota.vehicle.file, the vehicle side's: {"time", "energy_pct", "parked", "drive_inhibited",
                      "source"}. Its energy and its words that the vehicle is parked and cannot be driven are conditions of an update. A value that is
                      missing, old, from the future or of another form refuses: unknown is never enough.
  drive-request.json  status directory, ota-lite's: there while an update asks the vehicle to prevent driving. Its `time` is
                      renewed every DRIVE_REQUEST_EVERY_S while that is meant. The vehicle side obeys it only while that
                      time is at most DRIVE_REQUEST_MAX_AGE_S old (drive_requested): a request nobody renews has ended.
  identity.json       state directory, ota-lite's: the statement and signature each kept image was admitted by, so that
                      sw_ident.py can verify them again.

An answer is the user's decision, not an authority: the signature and the may-run gate decide after it as before.

Does not demonstrate: that a user read or understood the text, that a value in the vehicle's file is true, or that anything
prevents driving. No vehicle writes the file here; vehicle_standin.py and sdv-hold (sdv/cpp/hold) are stand-ins, and their word counts
only where the manifest says ota.vehicle.bench.
"""
from __future__ import annotations

import base64
import json
import os
import stat
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

UPDATE_FILE, UPDATE_TMP = "update.json", ".update.json.tmp"
ANSWER_FILE = "update-answer.json"
ASK_FILE = "update-ask"                                      # in the state directory: the last question's number
DRIVE_REQUEST_FILE, DRIVE_REQUEST_TMP = "drive-request.json", ".drive-request.json.tmp"
IDENTITY_FILE = "identity.json"
STATES = ("offered", "waiting", "running", "applied", "rolled-back", "refused", "failed")
ENDED = ("applied", "rolled-back", "refused")        # `failed`: no version runs; a later repair can still end it as one of these
ANSWERS = ("shown", "yes", "no")
SMALL_MAX_BYTES = 512                # an answer, or the vehicle's file
UPDATE_MAX_BYTES = 8192              # above a statement of the largest size with its few fields
YES_VALID_S = 600.0                  # design: how long a yes waits for the vehicle's conditions before the user is asked again
CONDITIONS_EVERY_S = 5.0             # design: how often they are looked at meanwhile
VEHICLE_MAX_AGE_S = 5.0              # design: the oldest vehicle file that counts
WORD_MAX_AGE_S = 1.5                 # design: the oldest word "parked" or "cannot be driven" that counts
HOLD_KEPT_S = WORD_MAX_AGE_S + 0.5   # how long a car keeps its hold after the last line that asks for it, so that no word outlives it: the
#                                      word's age counts from before its line, and a line is written every 0.1 s, or 0.3 s with a slow databroker
VEHICLE_WAIT_S = 10.0                # design: how long the vehicle may take to prevent driving after the request
DRIVE_REQUEST_EVERY_S = 2.0          # design: how often the request's time is renewed while it is meant
DRIVE_REQUEST_MAX_AGE_S = 15.0       # design: the oldest request the vehicle side obeys
DRIVE_REQUEST_GAP_S = DRIVE_REQUEST_MAX_AGE_S - 1    # past this the vehicle may have let go: the file's time is in whole seconds
DRIVE_REQUEST_HOLD_S = 7200.0        # design: past this no request is renewed, whatever ota-lite waits for
TIME_MAX = 2 ** 53                   # above any time in seconds, and exact in a float
STAND_IN = "stand-in"                # the source vehicle_standin.py and sdv-hold name


def read_small(path: Any, limit: int) -> Optional[Dict[str, Any]]:
    """The JSON object in a regular file of at most `limit` bytes, else None: a link, a FIFO, a longer file, no JSON."""
    try:
        fd = os.open(str(path), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        data = b""
        while len(data) <= limit:
            chunk = os.read(fd, limit + 1 - len(data))
            if not chunk:
                break
            data += chunk
        value = json.loads(data) if len(data) <= limit else None
    except (OSError, ValueError, RecursionError):
        return None
    finally:
        os.close(fd)
    return value if isinstance(value, dict) else None


def dump(value: Mapping[str, Any]) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def _int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def age(value: Any, now: float) -> Optional[float]:
    """How old the time `value` is, None when it is no time at all: another type, not finite, or outside a time's range."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= TIME_MAX:
        return None
    return now - value


def drive_requested(status_dir: Any, now: float) -> bool:
    """The vehicle side's rule: whether ota-lite asks now that the vehicle cannot be driven. A request of another form, from
    the future or not renewed for DRIVE_REQUEST_MAX_AGE_S asks nothing."""
    r = read_small(Path(status_dir) / DRIVE_REQUEST_FILE, SMALL_MAX_BYTES)
    old = age(r.get("time"), now) if r is not None and r.get("prevent_driving") is True else None
    return old is not None and 0 <= old <= DRIVE_REQUEST_MAX_AGE_S


class Renewed:
    """`write` called every DRIVE_REQUEST_EVERY_S by a thread until stop(), for DRIVE_REQUEST_HOLD_S at most. After stop() has
    returned it is not called again. The thread ends with the process, so a request nobody holds is not renewed.

    kept() says whether it was renewed since `since` (the time of the first write, by each of `clocks`) without a gap in which
    the vehicle could have let go: the process was suspended, the writes failed, or the longest hold is over."""

    def __init__(self, write: Callable[[], None], every: float = DRIVE_REQUEST_EVERY_S, hold: float = DRIVE_REQUEST_HOLD_S,
                 clocks: Sequence[Callable[[], float]] = (time.monotonic, time.time), since: Optional[Sequence[float]] = None) -> None:
        self._write, self._every, self._times = write, every, int(hold / every)
        self._end, self._lock = threading.Event(), threading.Lock()
        self._clocks, self._gap = clocks, False
        self._last = list(since) if since is not None else [c() for c in clocks]
        threading.Thread(target=self._run, name="drive-request", daemon=True).start()

    def _run(self) -> None:
        for _ in range(self._times):
            if self._end.wait(self._every):
                return
            with self._lock:
                if self._end.is_set():
                    return
                now = self._look()
                try:
                    self._write()
                    self._last = now
                except OSError:                              # one that was not renewed in time ends: kept() says it
                    pass

    def _look(self) -> List[float]:
        now = [c() for c in self._clocks]
        self._gap = self._gap or any(n - last > DRIVE_REQUEST_GAP_S for n, last in zip(now, self._last))
        return now

    def kept(self) -> bool:
        with self._lock:
            self._look()
            return not self._gap

    def stop(self) -> None:
        with self._lock:
            self._end.set()


def parse_update(data: Optional[bytes]) -> Optional[Dict[str, Any]]:
    """The update record as ota-lite wrote it, None when there is none or it is of another form."""
    try:
        u = json.loads(data) if data is not None and len(data) <= UPDATE_MAX_BYTES else None
    except (ValueError, RecursionError):
        return None
    keys = {"version", "state", "step", "ask", "statement", "image_id", "app", "app_version", "confirm", "information"}
    said = u.get("said") if isinstance(u, dict) else None
    ok = (isinstance(u, dict) and set(u) in (keys, keys | {"said"}) and u["version"] == 1 and u["state"] in STATES and _int(u["ask"])
          and all(isinstance(u[k], str) for k in ("statement", "image_id", "app", "app_version"))
          and isinstance(u["confirm"], bool) and isinstance(u["information"], dict)
          and (u["step"] is None or isinstance(u["step"], str)) and (said is None or isinstance(said, dict) and set(said) == {"answer", "time"}
                                                                     and said["answer"] in ANSWERS and _int(said["time"])))
    return u if ok else None


def answer_stamp(directory: Any) -> Optional[Tuple[int, ...]]:
    """Which answer file is there, None for none: one that is there when a question is put cannot answer it."""
    try:
        s = os.lstat(str(Path(directory) / ANSWER_FILE))
    except OSError:
        return None
    return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns


def read_answer(directory: Any, statement: str, ask: int) -> Optional[str]:
    """The answer to this offer, None when there is none or it answers another."""
    a = read_small(Path(directory) / ANSWER_FILE, SMALL_MAX_BYTES)
    if a is None or set(a) != {"statement", "ask", "answer"} or a["statement"] != statement or not _int(a["ask"]) or a["ask"] != ask:
        return None
    return a["answer"] if a["answer"] in ANSWERS else None


def boot_id() -> str:
    """This start of the kernel, by its own random id; "" when it cannot be read, which no word matches."""
    if sys.platform != "linux":                              # a developer's PC: no vehicle's word is there
        return "not-linux"
    try:
        return Path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip()
    except (OSError, ValueError):
        return ""


def vehicle_problem(path: Any, now: float, energy_min_pct: Optional[int], drive_inhibited: bool, bench: bool = False,
                    parked: bool = False, mono: Optional[float] = None) -> Tuple[Optional[str], str]:
    """(why the vehicle's file does not allow an update, None when it does; the source it names). `energy_min_pct` None,
    `drive_inhibited` False and `parked` False: that condition is not asked. `bench`: a stand-in's word counts. A vehicle that is
    parked can be driven: neither word stands for the other. Each of the two counts for WORD_MAX_AGE_S by both clocks and only in the
    start of the kernel it was written in; `mono` is time.monotonic() unless a test sets it."""
    word = parked or drive_inhibited
    v = read_small(path, SMALL_MAX_BYTES)
    if v is None:
        return "the vehicle's state cannot be read", ""
    source = v.get("source")
    if not isinstance(source, str) or not 0 < len(source) <= 32:
        return "the vehicle's state names no source", ""
    if source == STAND_IN and not bench:
        return "the vehicle's state is a stand-in's, and the manifest names no bench", source
    old = age(v.get("time"), now)
    if old is None or not 0 <= old <= (WORD_MAX_AGE_S if word else VEHICLE_MAX_AGE_S):
        return "the vehicle's state is old, from the future or carries no time", source
    if word:
        old, boot = age(v.get("mono"), time.monotonic() if mono is None else mono), boot_id()
        if not boot or v.get("boot") != boot or old is None or not 0 <= old <= WORD_MAX_AGE_S:
            return "the vehicle's word is from an earlier start, or old by the clock that nobody sets", source
    if energy_min_pct is not None:
        e = v.get("energy_pct")
        if isinstance(e, bool) or not isinstance(e, (int, float)) or not 0 <= e <= 100:
            return "the vehicle's energy is not known", source
        if e < energy_min_pct:
            return "the vehicle's energy is below the least an update needs", source
    if parked and v.get("parked") is not True:
        return "the vehicle does not say that it is parked", source
    if drive_inhibited and v.get("drive_inhibited") is not True:
        return "the vehicle does not say that it cannot be driven", source
    return None, source


def parse_identity(data: Optional[bytes]) -> Dict[str, Tuple[bytes, bytes]]:
    """{image_id: (statement, signature)} from identity.json's bytes; an entry of another form is left out, and the readout
    then says that this image's statement is not kept."""
    out: Dict[str, Tuple[bytes, bytes]] = {}
    try:
        got = json.loads(data) if data is not None else None
    except (ValueError, RecursionError):
        return out
    images = got.get("images") if isinstance(got, dict) and got.get("version") == 1 else None
    for img, e in (images.items() if isinstance(images, dict) else ()):
        try:
            out[img] = (base64.b64decode(e["statement"], validate=True), base64.b64decode(e["signature"], validate=True))
        except (KeyError, TypeError, ValueError):
            continue
    return out


def identity_bytes(images: Mapping[str, Tuple[bytes, bytes]]) -> bytes:
    return dump({"version": 1, "images": {k: {"statement": base64.b64encode(d).decode("ascii"),
                                             "signature": base64.b64encode(s).decode("ascii")} for k, (d, s) in images.items()}})
