"""limiter.py -- the twin connector's hard caps, the last thing before the wire (sdv/connector).

Standard library and this directory's modules only.

The cloud side's breaker acts minutes after a leak begins, and an IoT policy cannot bound a publish's size or rate.
What bounds the honest connector, and a connector with a bug in its batching or its shadow logic, is this: a wrapper
around the uplink that every publish goes through and that refuses whatever is over a cap. The entry point builds the
uplink inside it, and the connector refuses to be built on anything else (connector.py).

WHAT IT HOLDS (the values are limits.py's; gap s)
    a topic    Only the connector's own four publish topics pass, and only its five subscribe topics (topics.py; five
               and seven with the orders in the `wish` shadow). Anything else is refused, whatever asked for it.
    telemetry  The Basic Ingest topic: at most one publish a second, at most 60 in any 300 s, each of at most 16 KiB.
    shadow     The other topics together (both shadows' updates and the gets): at most 10 in any
               300 s, each of at most 4 KB.
    the hour   Of the shadow class, the gets of either shadow: at most 20 in any 3600 s, and those spread: 8 at once at the most, then
               one place back every 300 s, so that the hour is never spent in its first minutes. And after 5 rejected updates in any
               3600 s no further update: the limiter sees the two update/rejected topics pass and counts them. What the service
               takes neither as telemetry nor as an accepted update is so bounded per car (limits.rest_per_hour).
    "In any 300 s" is a closed window: a publish counts until it is MORE than 300 s old, so no interval of 300 s,
    ends included, ever holds more than the cap.

ROUNDING, always to the side that keeps the cap. The clock's readings are floats, and a float can stand a little off
the instant it means: 2222.3 - 1922.3 is 300.0000000000002. Compared as it stands, a publish exactly 300 s old would
count as "more than 300 s old" and one more would pass into the closed window. So a publish leaves the window only
when it is more than 300 s and half a millisecond old (_GUARD_S): rounding can make the window that much longer and
never shorter, and on a clock of whole milliseconds the window is exact. The one-second gap needs no guard: rounding
moves a difference by some 1e-13 s, far less than a step of any clock, so two instants a clock step less than a
second apart still differ by less than 1.0 as floats and no publish passes early. One that comes exactly a second
after the last may be refused, when the difference rounds to just under 1.0; it is dropped like anything else the
limiter refuses.

A refusal raises LimitRefused (an UplinkError, so a caller that knows only the seam still sees a failed publish) with
`why` (topic, payload, bytes, rate, window, gets or rejected) and `retry_after_s`: how long until a publish of that class could pass
again, or None when waiting does not help (a payload that is too large stays too large). The connector drops what was
refused, counts it, and does not try that class again before then: nothing is queued here or there.

A publish the uplink itself failed keeps its place in the window: it may have reached the wire. A refused publish
takes none.

ACROSS STARTS. The telemetry window is new in every process: what bounds a sequence of starts there is the start
spacing (startstamp.py on one spool directory, the stack's rule across them; limits.py says who holds what). The shadow
class's three windows go on: their times stand in DIRECTORY/window.json, in wall-clock milliseconds, written before each
publish and read back by restore(), and beside them `get_full`, the time at which all 8 places for gets are back. The
clock's steps, each to the side that keeps the cap where the file can tell:
    a time ahead of the clock       (set back since) counts as this moment: a full window from now, and no longer.
    a clock set forward             between two processes makes the times look older: one more window's worth, once a step; of
                                    the gets 8 at once and then one every 300 s.
    a file that is no record        counts as every window full from now: nothing for 300 s, no get and no update for an hour.
    no file                         empty windows: the first start, or the first after a boot where the directory is a tmpfs.
    a file that cannot be written   is counted (`window_unwritten`) and the publish goes: the windows of this process hold, and
                                    the next start is refused by the start stamp, which lies in the same directory.
Within a process the monotonic clock alone counts.

ONE PUBLISH. A publish is counted once, when the uplink is asked to send it: whatever an uplink does underneath is not seen here. An
uplink that sent an unacknowledged QoS 1 publish again after a reconnect, or sent later one it had reported as failed,
would put a message on the wire that no window counted. The SDK does both by default; uplink_aws.py says how it keeps
it from either (a clean session, no publish handed over without a connection, a lost connection given up for good,
the SDK's own reconnect timer held far beyond the uplink's waits, and nothing handed to a connection that has shown
no life for a fraction of that hold) and what that rests on, and the opt-in broker tests hold the real SDK to it.
What a new connection costs below this seam is not a publish and is not counted here: one CONNECT and five SUBSCRIBE (seven),
at most once per reconnect back-off (limits.py).

THE UPLINK'S OWN COUNTERS pass through here to the connector's stop line and to nothing else (below()): the connector
holds the limiter and never the uplink, and a record has to show what the uplink counted (connections opened, lost,
given up and found without life, an SDK that came back by itself). Counts only: an entry that is no int under a plain lower-case name
is left out, so nothing an uplink keeps there can put a name, a topic or a text into the log.

Does not demonstrate: anything about a connector that is not built through the entry point, a second process, an
uplink other than uplink_aws.py, or what the service bills.
"""
from __future__ import annotations

import collections
import json
import math
import os
import re
from pathlib import Path
from typing import Any, Callable, Deque, Dict, List, Optional, Tuple

import limits
from cockpit import write_atomic
from uplink import Callback, UplinkError

_EPSILON_S = 0.001          # past the window's closed end: retry_after_s names a moment at which the publish passes
_GUARD_S = _EPSILON_S / 2   # how far past the window's end a publish still counts: above any float rounding, below _EPSILON_S
RECORD = "window.json"
KEPT = ("shadow", "get", "rejected")          # the windows that outlive the process
FULL = "get_full"          # beside them: one time, at which every place for a get is back
MEMBERS = ("shadow", "get", "rejected", "get_full")
_PLACES_S = float(limits.GET_AT_ONCE * limits.GET_PLACE_S)          # from no place to all of them
_COUNTER = re.compile(r"[a-z][a-z0-9_]{0,39}")          # a counter's name, as below() passes one on


class LimitRefused(UplinkError):
    """The limiter refused a publish or a subscription; nothing reached the uplink."""

    def __init__(self, why: str, retry_after_s: Optional[float] = None) -> None:
        super().__init__("refused by the limiter: %s" % why)
        self.why = why
        self.retry_after_s = retry_after_s


def _cap(kind: str) -> Tuple[int, int, str]:
    """(the window in seconds, how many it holds, the word of a refusal)."""
    return {"telemetry": (limits.LIMITER_WINDOW_S, limits.TELEMETRY_MAX_PER_WINDOW, "window"),
            "shadow": (limits.LIMITER_WINDOW_S, limits.SHADOW_MAX_PER_WINDOW, "window"),
            "get": (limits.GET_WINDOW_S, limits.GET_MAX_PER_WINDOW, "gets"),
            "rejected": (limits.GET_WINDOW_S, limits.REJECTED_MAX_PER_WINDOW, "rejected")}[kind]


def parse(data: bytes) -> Optional[Dict[str, List[int]]]:
    """The times a record's bytes hold, or None when they are no record."""
    if len(data) > limits.WINDOW_RECORD_MAX_BYTES:
        return None
    try:
        doc = json.loads(data.decode("ascii"))
    except (ValueError, RecursionError):
        return None
    if not isinstance(doc, dict) or set(doc) != set(MEMBERS):
        return None
    if not all(isinstance(times, list) and all(type(t) is int and t >= 0 for t in times) for times in doc.values()) or len(doc[FULL]) != 1:
        return None
    return doc


class Limiter:
    """The uplink seam, with the caps in front of `inner`."""

    def __init__(self, inner: Any, topics: Any, clock: Any) -> None:
        self.inner = inner
        self.topics = topics
        self.clock = clock
        self.counters: Dict[str, int] = {}
        self._sent: Dict[str, Deque[float]] = {kind: collections.deque() for kind in ("telemetry",) + KEPT}
        self._full = -math.inf                # when every place for a get is back (monotonic)
        self._directory: Any = None           # where the record stands, from restore() on
        self._unsaved = False                 # a rejection came since the record was written

    # --- the seam ---------------------------------------------------------------------------------

    def connect(self, on_resumed: Optional[Callable[[], None]] = None) -> None:
        self.inner.connect(on_resumed)

    def subscribe(self, topic: str, callback: Callback) -> None:
        if topic not in self.topics.subscribe:
            raise self._refuse("topic")
        if topic in (self.topics.vss_update_rejected, self.topics.config_update_rejected):
            def counted(name: str, payload: bytes) -> None:          # on the uplink's thread: the record is keep()'s to write
                self._sent["rejected"].append(self.clock.monotonic())
                self._unsaved = True
                callback(name, payload)
            self.inner.subscribe(topic, counted)
            return
        self.inner.subscribe(topic, callback)

    def linked(self) -> bool:
        return self.inner.linked()

    def close(self) -> None:
        self.inner.close()

    def below(self) -> Dict[str, int]:
        """The uplink's own counters, copied, for the connector's stop line: {} for an uplink that keeps none. Counts
        under plain names and nothing else (the module's docstring says why)."""
        counters = getattr(self.inner, "counters", None)
        if not isinstance(counters, dict):
            return {}
        return {k: v for k, v in counters.items() if isinstance(k, str) and _COUNTER.fullmatch(k) and type(v) is int}

    def shadow_room(self) -> int:
        """How many shadow publishes would pass now. Changes no cap: the connector reads it to let what matters go first."""
        self._wait("shadow", self.clock.monotonic())          # drops what has left the window
        return limits.SHADOW_MAX_PER_WINDOW - len(self._sent["shadow"])

    def get_room(self) -> int:
        """How many gets would pass now."""
        now = self.clock.monotonic()
        self._wait("get", now)
        return max(min(limits.GET_MAX_PER_WINDOW - len(self._sent["get"]), self._places(now)), 0)

    def _places(self, now: float) -> int:
        """The places for gets that are back. The hair taken off is float rounding; the hour's own window is exact."""
        return limits.GET_AT_ONCE - math.ceil(max(self._full - now, 0.0) / limits.GET_PLACE_S - 1e-6)

    # --- the record -------------------------------------------------------------------------------

    def restore(self, directory: Any) -> None:
        """Take up the windows the process before left in `directory`, and keep them there from now on."""
        self._directory = directory
        now, wall_ms = self.clock.monotonic(), self.clock.wall_ms()
        try:
            fd = os.open(str(Path(directory) / RECORD), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
            try:
                times = parse(os.read(fd, limits.WINDOW_RECORD_MAX_BYTES + 1))
            finally:
                os.close(fd)
        except FileNotFoundError:
            return
        except OSError:
            times = None
        if times is None:
            self.counters["window_refused"] = self.counters.get("window_refused", 0) + 1
            times = {FULL: [wall_ms], **{kind: [wall_ms] * _cap(kind)[1] for kind in KEPT}}
        self._full = now + min((times[FULL][0] - wall_ms) / 1000.0, _PLACES_S)          # a clock set back: no more than all
        for kind in KEPT:
            self._sent[kind].extend(sorted(now - max(wall_ms - t, 0) / 1000.0 for t in times[kind]))
            self._wait(kind, now)             # drops what has left the window
        self._save()

    def keep(self) -> None:
        """Write the record when a rejection came since: once a turn of the connector's loop."""
        if self._unsaved:
            self._save()

    def _save(self) -> None:
        if self._directory is None:
            return
        self._unsaved = False
        now, wall_ms = self.clock.monotonic(), self.clock.wall_ms()
        doc = {FULL: [max(wall_ms + math.ceil(max(self._full - now, 0.0) * 1000), 0)]}
        doc.update({kind: [max(wall_ms - int((now - t) * 1000), 0) for t in list(self._sent[kind])[-_cap(kind)[1]:]] for kind in KEPT})
        try:
            write_atomic(self._directory, RECORD, json.dumps(doc, separators=(",", ":")).encode("ascii"))
        except OSError:
            self.counters["window_unwritten"] = self.counters.get("window_unwritten", 0) + 1

    def publish(self, topic: str, payload: bytes, qos: int = limits.QOS) -> None:
        kind = self.kind(topic)
        if kind is None:
            raise self._refuse("topic")
        if not isinstance(payload, (bytes, bytearray)):
            raise self._refuse("payload")
        cap = limits.TELEMETRY_MAX_BYTES if kind == "telemetry" else limits.SHADOW_MAX_BYTES
        if len(payload) > cap:
            raise self._refuse("bytes")
        now = self.clock.monotonic()
        get = topic in (self.topics.config_get, self.topics.wish_get)
        for of in ((kind,) if kind == "telemetry" else ("get" if get else "rejected", kind)):
            wait, why = self._wait(of, now)
            if wait is not None:
                raise self._refuse(why, wait)
        self._sent[kind].append(now)          # before the uplink is asked: a publish it fails may still have gone out
        if get:
            self._sent["get"].append(now)
            self._full = max(self._full, now) + limits.GET_PLACE_S
        if kind != "telemetry":
            self._save()
        self.inner.publish(topic, bytes(payload), qos)

    # --- the caps ---------------------------------------------------------------------------------

    def kind(self, topic: Any) -> Optional[str]:
        """telemetry, shadow, or None for a topic that is not one of the connector's own."""
        if not isinstance(topic, str) or topic not in self.topics.publish:
            return None
        return "telemetry" if topic == self.topics.telemetry else "shadow"

    def _wait(self, kind: str, now: float) -> Any:
        """(None, "") when a publish of this class may go now; else (how long until one may, which cap)."""
        sent = self._sent[kind]
        window, cap, why = _cap(kind)
        while sent and now - sent[0] > window + _GUARD_S:          # see ROUNDING: exactly 300 s old still counts
            sent.popleft()
        if kind == "telemetry" and sent and now - sent[-1] < limits.TELEMETRY_MIN_GAP_S:
            return limits.TELEMETRY_MIN_GAP_S - (now - sent[-1]), "rate"
        wait = sent[len(sent) - cap] + window - now + _EPSILON_S if len(sent) >= cap else None
        if kind == "get" and self._places(now) < 1:
            wait = max(wait or 0.0, self._full - now - _PLACES_S + limits.GET_PLACE_S + _EPSILON_S)
        return (None, "") if wait is None else (wait, why)

    def _refuse(self, why: str, retry_after_s: Optional[float] = None) -> LimitRefused:
        self.counters["refused_" + why] = self.counters.get("refused_" + why, 0) + 1
        return LimitRefused(why, retry_after_s)
