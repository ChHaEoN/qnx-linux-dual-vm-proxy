"""vehicle_watch.py -- which part that ended is started again, and when (sdv/vehicle): the rules of vehicle.py's part `watch`.

A part that ended is started again at once, then after waits that double from 1 s to 16 s, ten tries in all: the budget that
sdv-stack-keeper gives each of its containers (sdv/cpp/keeper). A part that has run for a minute since has its tries anew. After the
tenth it stays down until the next `up`, and `status` says so. An end that costs no try doubles the wait all the same. The connector's
container waits longer between two starts, since it refuses one within limits.START_SPACING_S of the last (sdv/connector/startstamp.py).

A part that needs a board which does not answer, or which adb does not reach, is not started, and no try is spent; its tries begin when
that is over, and are not spent before the board has answered for a while, as it answers before its boot is complete. Once they are spent,
a board that goes and comes again gives them anew. The drive needs vcan0 in the same way, and an end of it that came with a loss of vcan0
costs it no try.

A part that runs and does not work is said, not mended (Hangs). sdv-fault-watch makes records of these lines (sdv/cpp/faultlog): one of a
loss and one of its end.

vehicle.py knows the parts (Parts below): whether one runs, how it is started again with nothing left of the one before, and when it is up. A part
that cannot be told to have ended (Docker gives no answer, another's unit) is left alone.

vehicle.py keeps the notes in run/watch.json: {part: {"word": "" | "again" | "waits" | "spent", "tries": n, "times": n}}, `times` counting every start
made again in this run, and with "waits" also "why", what is away. `status` reads them, and asks no board itself.
"""
from __future__ import annotations

import threading
import time
from typing import Any, Callable, Dict, List, Optional, Protocol, Sequence, Set

AGAIN, WAITS, SPENT = "again", "waits", "spent"

# Design values: the keeper's (TRIES, WAIT_MAX_NS, SETTLED_NS)
TRIES = 10
WAIT_MAX_S = 16.0
SETTLED_S = 60.0
LOOK_S = 0.5                         # between two looks
BOARD_LOOK_S = 5.0                   # between two questions to a board that is away
LOOKS = {"drive": LOOK_S}            # vcan0 is this host's own
SPACED = {"connector": 125.0}        # START_SPACING_S and a moment
# of a part that runs and does not work
HANG_LOOK_S = 10.0                   # between two looks
HANG_LOOKS = 3                       # so many in a row are a loss
HANG_HELD_S = 60.0                   # a part that has worked so long is back


class Parts(Protocol):
    asked: List[int]                 # not empty: end, and start nothing more
    left_out: Set[str]

    def there(self, part: str) -> Optional[bool]: ...
    def ended(self, part: str) -> str: ...
    def final(self, part: str) -> str: ...
    def board_away(self, part: str) -> str: ...
    def early(self, part: str) -> float: ...          # how many seconds it may not start yet
    def not_its_own(self, part: str) -> bool: ...
    def went(self, part: str) -> None: ...
    def restart(self, part: str) -> None: ...
    def clear(self, part: str) -> None: ...
    def is_up(self, part: str, age: float) -> bool: ...


Notes = Dict[str, Dict[str, Any]]


class Tries:
    """One part's."""

    def __init__(self, note: Dict[str, Any]) -> None:
        self.word, self.tries, self.times = str(note.get("word", "")), int(note.get("tries", 0)), int(note.get("times", 0))
        self.next = self.since = 0.0
        self.row = 0                 # the starts since it last held for a minute: the waits double with these
        self.board = float("-inf")   # since when its board answers, for one that was away
        self.why = str(note.get("why", ""))
        self.told: Set[str] = set()  # the reasons of this loss that were said
        self.starting = False


class Watch:
    def __init__(self, v: Parts, parts: Sequence[str], noted: Notes, keep: Callable[[Notes], None], say: Callable[[str], None],
                 ready_s: float, board_s: float, clock: Callable[[], float] = time.monotonic) -> None:
        self.v, self.noted, self.keep, self.say, self.clock = v, noted, keep, say, clock
        self.ready_s, self.board_s = ready_s, board_s
        self.said_away: Set[str] = set()          # parts whose board was said to be away while they ran (Hangs)
        self.runs_again: Callable[[str], None] = lambda _part: None          # told of each part that is up again
        self.of = {p: Tries(self.noted.get(p, {})) for p in parts}
        for t in self.of.values():
            if t.word == AGAIN:      # `up` left it after a first start that failed: its board had just begun to answer
                t.board = clock()

    def look(self) -> None:
        """One look at every part; one start at most for each."""
        for part, t in self.of.items():
            if self.v.asked:
                return
            try:
                self.one(part, t)
            except Exception as exc:          # one part's fault ends the watch of no other
                self.say("%s: %s" % (part, str(exc) or type(exc).__name__))
            self.note()

    def note(self) -> None:
        self.v.left_out = {p for p, t in self.of.items() if t.word == SPENT}
        doc = {p: {"word": t.word, "tries": t.tries, "times": t.times, **({"why": t.why} if t.word == WAITS and t.why else {})}
               for p, t in self.of.items() if t.word or t.times}
        if doc != self.noted:
            self.keep(doc)
            self.noted = doc

    def one(self, part: str, t: Tries) -> None:
        there, now = self.v.there(part), self.clock()
        if there is None:
            return
        if there:
            self.runs(part, t, now)
            return
        if t.word == SPENT:
            if now >= t.next:
                t.why = self.v.board_away(part)
                t.next = self.clock() + LOOKS.get(part, BOARD_LOOK_S)
                if t.why:                        # its tries begin anew when the board comes again
                    t.word, t.tries, t.row, t.board = WAITS, 0, 0, float("inf")
            return
        board: Optional[str] = None
        if t.word == "" or t.starting:
            board, blameless = self.v.board_away(part), self.v.not_its_own(part)
            self.say(("%s ended for a cause outside it: %s" if board or blameless else "%s has ended: %s") % (part, self.v.ended(part)))
            t.word, t.starting = AGAIN, False
            if blameless:
                t.tries = 0
            self.v.went(part)
        if now < t.next:
            return
        early = self.v.early(part)
        if early > 0:
            t.next = now + early
            return
        why = self.v.final(part)
        if not why and t.tries >= TRIES and now - t.board >= self.board_s:
            why = "the tries are spent"
        if why:
            t.word = SPENT
            self.say("%s: %s, it stays down" % (part, why))
            return
        board = self.v.board_away(part) if board is None else board
        if board:
            if t.word != WAITS:
                t.told.clear()
            if board not in t.told:          # the first reason makes the loss's record
                self.say(("%s: now %s" if t.told or part in self.said_away else "%s: %s, it is started when that is over") % (part, board))
                t.told.add(board)
            # a question may take seconds: the other parts are looked at for as long before the next one
            t.word, t.why, t.tries, t.next, t.board = WAITS, board, 0, self.clock() + LOOKS.get(part, BOARD_LOOK_S), float("inf")
            return
        if t.word == WAITS:
            self.say("%s: that is over" % part)
            t.word, t.board = AGAIN, now
        t.tries, t.row = min(t.tries + 1, TRIES), t.row + 1
        t.times += 1
        self.note()
        self.say("%s is started again, try %d of %d" % (part, t.tries, TRIES))
        try:
            self.v.restart(part)
            t.starting = True
        finally:                     # a start may take a while: the waits count from its end
            t.since = self.clock()
            t.next = t.since + max(SPACED.get(part, 0.0), min(WAIT_MAX_S, 2.0 ** min(t.row - 1, 10)))

    def runs(self, part: str, t: Tries, now: float) -> None:
        if t.starting:
            if self.v.is_up(part, now - t.since):
                t.starting, t.word = False, ""
                self.say("%s runs again" % part)
                self.runs_again(part)
            elif now - t.since > self.ready_s:
                self.say("%s runs but did not come up: it is ended" % part)
                self.v.clear(part)
        elif t.word:                 # it came back with the drive (Vehicle.went)
            t.word = ""
            self.say("%s runs again" % part)
            self.runs_again(part)
        if t.row and not t.starting and now - t.since > SETTLED_S:
            t.tries = t.row = 0


class Hangs:
    """What runs and does not work: said after HANG_LOOKS looks, and its end when it has worked for HANG_HELD_S. So one that hangs now and then
    is said once."""

    def __init__(self, say: Callable[[str], None], clock: Callable[[], float] = time.monotonic) -> None:
        self.say, self.clock = say, clock
        self.bad: Dict[str, int] = {}
        self.good: Dict[str, float] = {}          # since when
        self.told: Set[str] = set()
        self.away: Set[str] = set()               # of those, the ones whose board is away
        self.lock = threading.Lock()              # drop() comes from the watch, look() from a thread of its own

    def drop(self, part: str) -> None:
        """The loss is over by another's word. If it goes on, it is another one, and is said again."""
        with self.lock:
            self.told.discard(part)
            self.away.discard(part)
            self.bad.pop(part, None)
            self.good.pop(part, None)

    def look(self, found: Dict[str, str]) -> None:
        """`found`: of each part that can be judged now "" or what is wrong with it. One that is not there has its fault elsewhere."""
        with self.lock:
            self._look(found, self.clock())

    def _look(self, found: Dict[str, str], now: float) -> None:
        self.bad = {p: self.bad.get(p, 0) + 1 for p, why in found.items() if why}
        self.good = {p: self.good.get(p, now) for p, why in found.items() if not why}
        for part, n in self.bad.items():
            if n >= HANG_LOOKS and part not in self.told:
                self.told.add(part)
                if found[part].startswith("is away"):
                    self.away.add(part)
                self.say("%s %s" % (part, found[part]))
        for part in [p for p, since in self.good.items() if p in self.told and now - since >= HANG_HELD_S]:
            self.told.discard(part)
            self.away.discard(part)
            self.say("%s works again" % part)
