"""consent.py -- which purposes the vehicle's user agreed to, read from the vehicle's own record (sdv/connector).

Standard library only. sdv/vehicle/vehicle.py loads this file too and is the one writer; the connector only reads.

THE PURPOSES
  drive     the telemetry batches and the `vss` shadow: speed, lights, the apps' state
  cockpit   the cockpit settings reported up
  remote    wishes from the cloud to the car: the cockpit's desired settings, the desired scenario. It needs `cockpit`:
            a wish cannot be judged without the reported setting
  recorder  keeping the drive's values on the vehicle's own computer. Nothing of it is sent, so the connector passes it over;
            sdv/stack/stack.py and witness.py act on it
  update    the connection itself, the config get, rate, path set, update status and the image asked for. What the
            update chain needs for safety and security: no consent covers it and no record switches it off

THE RECORD  consent.json in the consent directory:
    {"format": 1, "purposes": {"drive": {"state": "given", "at": <Unix ms>}, ...}}
  `state` is `given` or `withdrawn`; `at` is when the user said so. A purpose with no entry was NEVER ASKED about: a state of
  its own, in which nothing is sent or kept, as DEFAULT_GIVEN says. A record that cannot be read or is not in this form
  permits `update` only: when what the user said is not known, nothing is sent.

Does not demonstrate: that a user was informed, or that the one who set the record is the one who drives.
"""
from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from typing import Any, Dict, FrozenSet, List, NamedTuple, Optional, Tuple

DEFAULT_GIVEN = False            # THE ONE DEFAULT: whether a purpose nobody was asked about counts as agreed to
FILE = "consent.json"
FORMAT = 1
MAX_BYTES = 4096                 # design
RECORDER = "recorder"
SENT: Tuple[str, ...] = ("drive", "cockpit", "remote")          # the ones that are about the cloud
PURPOSES: Tuple[str, ...] = SENT + (RECORDER,)          # the ones a record holds
UPDATE = "update"
SECURITY = "security"            # events that are not the update's (connector.py, `security`). Nobody can be asked for it yet, so with a record
                                 # none is sent; to ask, it goes into SENT, and into the texts the user reads (sdv/vehicle)
GIVEN, WITHDRAWN = "given", "withdrawn"
NEVER, UNREADABLE = "never asked", "not readable"          # never in a record: what is said of a purpose without an entry, of all in a refused one
STATES = (GIVEN, WITHDRAWN, NEVER, UNREADABLE)
NEEDS = {"remote": "cockpit"}
AT_MAX = 2 ** 53                 # design: a whole number every JSON reader keeps


class Consent(NamedTuple):
    allowed: FrozenSet[str]      # the purposes to act for; `update` is always one
    withdrawn: FrozenSet[str]    # the ones the record says were withdrawn, or whose need was
    why: Optional[str]           # why the record was refused, or None
    states: Tuple[Tuple[str, str], ...] = ()          # (purpose, one of STATES) of SENT, for the twin; none without a switch


EVERYTHING = Consent(frozenset(PURPOSES + (UPDATE, SECURITY)), frozenset(), None)          # no consent directory: no switch


def _no_duplicates(pairs: List[Tuple[str, Any]]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("a key twice")
        out[key] = value
    return out


def parse(data: bytes) -> Dict[str, Tuple[str, int]]:
    """{purpose: (state, at)} of the entries a record holds. ValueError, with no value of it, when it is not one."""
    if len(data) > MAX_BYTES:
        raise ValueError("too large")
    try:
        doc = json.loads(data.decode("ascii"), object_pairs_hook=_no_duplicates)
    except RecursionError:
        raise ValueError("not JSON") from None
    if not isinstance(doc, dict) or set(doc) != {"format", "purposes"} or type(doc["format"]) is not int or doc["format"] != FORMAT:
        raise ValueError("not a consent record of format %d" % FORMAT)
    if not isinstance(doc["purposes"], dict):
        raise ValueError("purposes is not an object")
    out: Dict[str, Tuple[str, int]] = {}
    for purpose, entry in doc["purposes"].items():
        if purpose not in PURPOSES:
            raise ValueError("a purpose that is none")
        if not isinstance(entry, dict) or set(entry) != {"state", "at"} or entry["state"] not in (GIVEN, WITHDRAWN) \
                or type(entry["at"]) is not int or not 0 <= entry["at"] <= AT_MAX:
            raise ValueError("an entry that is no state and time")
        out[purpose] = (entry["state"], entry["at"])
    return out


def encode(entries: Dict[str, Tuple[str, int]]) -> bytes:
    """The record of these entries; parse() reads the same back."""
    data = (json.dumps({"format": FORMAT, "purposes": {p: {"state": s, "at": at} for p, (s, at) in entries.items()}},
                       sort_keys=True, separators=(",", ":")) + "\n").encode("ascii")
    if parse(data) != entries:
        raise ValueError("these entries are no record")
    return data


def judge(entries: Dict[str, Tuple[str, int]], default: Optional[bool] = None) -> Consent:
    """What the entries permit; `default` stands for DEFAULT_GIVEN in a test."""
    given = DEFAULT_GIVEN if default is None else default
    allowed = {p for p in PURPOSES if (entries[p][0] == GIVEN if p in entries else given)}
    withdrawn = {p for p in entries if entries[p][0] == WITHDRAWN}
    for purpose, need in NEEDS.items():
        if need not in allowed:
            allowed.discard(purpose)
        if need in withdrawn:
            withdrawn.add(purpose)
    return Consent(frozenset(allowed | {UPDATE}), frozenset(withdrawn), None, said(entries))


def said(entries: Optional[Dict[str, Tuple[str, int]]], purposes: Tuple[str, ...] = SENT) -> Tuple[Tuple[str, str], ...]:
    """What the user said of each purpose; None is a record that was refused."""
    return tuple((p, UNREADABLE if entries is None else entries[p][0] if p in entries else NEVER) for p in purposes)


def read_entries(directory: Any) -> Tuple[Optional[Dict[str, Tuple[str, int]]], Optional[str]]:
    """(the entries, None); ({}, None) with no record; (None, why) for one that is refused. A regular file only."""
    try:
        fd = os.open(str(Path(directory) / FILE), os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0))
    except FileNotFoundError:
        return ({}, None) if os.path.isdir(str(directory)) else (None, "no-directory")
    except OSError:
        return None, "unreadable"
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None, "unreadable"
        data = b""
        while len(data) <= MAX_BYTES:
            chunk = os.read(fd, MAX_BYTES + 1 - len(data))
            if not chunk:
                break
            data += chunk
    except OSError:
        return None, "unreadable"
    finally:
        os.close(fd)
    try:
        return parse(data), None
    except ValueError:
        return None, "malformed"


def read(directory: Any) -> Consent:
    """What the vehicle's record permits now. With no directory given (None) there is no switch: everything."""
    if directory is None:
        return EVERYTHING
    entries, why = read_entries(directory)
    return Consent(frozenset({UPDATE}), frozenset(), why, said(None)) if entries is None else judge(entries)
