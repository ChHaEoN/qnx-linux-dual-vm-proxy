"""clmode.py -- the cluster's mode logic: the source and the drive state, the reference (sdv/cluster).

What the instrument cluster shows is decided here, apart from how it is drawn: which source the values come from,
whether the autopilot or a takeover request is shown, and which card and chips. Its C twin is cl_mode.c, whose header
states each rule; tests/test_sdv_cluster_mode.py holds the two to each other by tests/fixtures/cluster/mode-vectors.txt
and by random sequences.

`Mode.step(now, x)` takes one step: now in ms on the caller's clock (an earlier one is taken at the latest seen), x an
`In`. It returns an `Out`. The state of the machine is the source (BOOT, NO DATA, PRIMARY, BACKUP), the drive state
(MANUAL, AUTO, TO1, TO2) and the runs: since when a thing has held without a break.

    S  BOOT ends in NO DATA after BULB_MS, whatever was fresh. PRIMARY is entered once the primary was fresh for HOLD_MS,
       BACKUP likewise while the primary is not fresh. A source that is lost is left at once. The primary is judged by its
       datagrams' own times: STALE_MS or more between two accepted in a row is a loss, though it may be fresh at the steps
       before and after; the input `gap` tells, and where it does not (0 over STALE_MS or more) a loss is taken. A takeover
       request (level 1 or 2, or an ending engagement) ends the primary's hold: PRIMARY is entered at once. Its speed
       and gear wait on for HOLD_MS; until then the backup's are drawn when that has held, or none, and E05 waits too.
    D  only under PRIMARY, from the engagement and the takeover level, each fresh. Engaged with no level is unknown, and
       unknown is MANUAL with the autopilot's chip. Engaged at level 0 is taken from the last datagram alone; a request
       stands as long as its slots are fresh. The time left counts only while the level received is the one shown.
       A bit of the input `policy` adds to this.
       ALERT_AFRESH: the red edges flash for ALERT_MS (`dark` 1 in the dark halves) at each new request, one that comes
       while TO2 still stands included.

`Script` builds a step's inputs as the feed step (cl_step.c) holds them, from the times datagrams were accepted; the
scenarios below use it, one or more for each rule, named by its id: a letter (S the source, D the drive state, H the
hazard, R reverse, Q the QM feed, E the errors shown) and a number.

THE VECTORS. `python3 -B clmode.py vectors OUT` writes the vector file (`vectors_text`); `python3 -B clmode.py check FILE`
compares one with it (exit 0 current, 1 stale). ASCII, LF: `clmode-vectors 1`, the `in` and the `out` line naming the
fields, then per scenario `scenario NAME` and a line per step, its inputs and its output apart by a tab (or `restart` on
both sides: the process began again). Times since a datagram are -1 when there was none; presence and freshness are one
digit per slot, slot 0 first.

Standard library only; nothing here imports another sdv package. Its numbers are sdv/cluster's design values; it holds test
inputs, no result.
"""
from __future__ import annotations

import sys
from typing import Any, Dict, List, NamedTuple, Optional, Sequence, Set, Tuple

BULB_MS = 1500          # design values, cl_mode.h's; STALE_MS is cl_step.h's CL_STALE_MS
HOLD_MS = 1000
STALE_MS = 500
E05_MS = 500
E05_TOL_KMH10 = 50      # 5 km/h
E05_TOL_PCT = 5
ANIM_MS = 1000
ANIM_ONE = 1000
ALERT_MS = 3000
ALERT_HALF_MS = 250

BOOT, NO_DATA, PRIMARY, BACKUP = range(4)
MANUAL, AUTO, TO1, TO2 = range(4)
CARD_NONE, CARD_E01, CARD_E02, CARD_E04 = range(4)
CHIP_E01, CHIP_E02, CHIP_E03, CHIP_E05 = 1, 2, 4, 8
FROM_NONE, FROM_PRIMARY, FROM_BACKUP = range(3)
LINK_NOT_EXPOSED, LINK_UP, LINK_DOWN = range(3)
ENGAGE_MANUAL, ENGAGE_ENGAGED, ENGAGE_ENDING = range(3)
ALERT_AFRESH = 1        # the policy's bit

SLOTS = ("speed", "ax", "steer", "gear", "hazard", "ctl")                                  # cl_state.h's CL_SLOT_*
XSLOTS = ("ay", "odo", "trip", "range", "temp", "engage", "level", "left")                 # and CL_XSLOT_*
MISS = {name: 1 << i for i, name in enumerate(SLOTS + XSLOTS)}
MISS_AUTOPILOT = MISS["engage"]
OPTIONAL = ("ctl", "ay", "odo", "trip", "range", "temp")

FORMAT = "clmode-vectors 1"


class In(NamedTuple):
    """One step's inputs: what cl_mode_in holds and cl_mode_step reads."""
    mode: int               # the feed step's state: 1 live, 0 NO DATA
    acc: int                # ms since the last accepted datagram, -1 for none
    rej: int                # ms since the last rejected one, -1 for none
    gap: int                # the longest time between two accepted in a row since the last step, 0 for none
    present: str
    fresh: str
    speed: int
    gear: int
    hazard: int
    xpresent: str
    xfresh: str
    engage: int
    takeover: int
    b_speed_fresh: int
    b_speed: int
    b_gear_fresh: int
    b_gear: int
    qm: int
    link: int
    policy: int = 0


class Out(NamedTuple):
    source: int
    drive: int
    anim_q: int
    hazard: int
    reverse: int
    qm: int
    card: int
    chips: int
    missing: int
    speed_src: int
    gear_src: int
    countdown: int
    dark: int


IN_FIELDS = "now " + " ".join(In._fields)
OUT_FIELDS = " ".join(Out._fields)
Step = Optional[Tuple[int, In]]         # None: the process began again


class _Run:
    """Since when a thing has held without a break."""

    def __init__(self) -> None:
        self.since: Optional[int] = None

    def held(self, on: bool, now: int) -> int:
        """The ms it has held at now, -1 when it does not hold."""
        if not on:
            self.since = None
            return -1
        if self.since is None:
            self.since = now
        return now - self.since


class Mode:
    def __init__(self) -> None:
        self.now: Optional[int] = None
        self.begun = 0
        self.source, self.drive, self.anim, self.e05, self.unknown = BOOT, MANUAL, 0, False, False
        self.accepted: Optional[int] = None     # when the last datagram known was accepted, while the primary is fresh
        self.primary = _Run()
        self.backup, self.qm, self.differ, self.agree = _Run(), _Run(), _Run(), _Run()
        self.rejected: Optional[int] = None
        self.refusing: Optional[int] = None
        self.had: Set[str] = set()
        self.waits = self.stands_in = False
        self.asked = _Run()                     # level 2 is received: the alert runs from its beginning

    def step(self, now: int, x: In) -> Out:
        if self.now is None:
            self.now = self.begun = now
        now = max(now, self.now)
        elapsed, self.now = now - self.now, now
        if self.source == BOOT:
            if now - self.begun < BULB_MS:
                return Out(*([0] * len(Out._fields)))
            self.source, self.begun = NO_DATA, self.begun + BULB_MS
        unbroken = self._primary(now, x)
        refused = self._refused(now, x)
        fresh = self.primary.since is not None
        back = self.backup.held(x.b_speed_fresh == 1, now)
        qm = self.qm.held(x.qm == 1, now) >= HOLD_MS

        if self.source == PRIMARY:
            if not unbroken:
                self.source = BACKUP if back >= 0 else NO_DATA
        elif fresh and (now - (self.primary.since or 0) >= HOLD_MS or self._request(x)):
            self.source = PRIMARY
        elif self.source == BACKUP:
            if back < 0:
                self.source = NO_DATA
        elif back >= HOLD_MS and not fresh:
            self.source = BACKUP

        # a request brought PRIMARY before the hold: its speed and gear wait on, and the backup's are drawn if it has held
        proven = fresh and now - (self.primary.since or 0) >= HOLD_MS
        self.waits = self.source == PRIMARY and not proven
        self.stands_in = self.waits and back >= HOLD_MS
        self._disagreement(now, x)
        speed_src = self._from(x.fresh[0] == "1", x.b_speed_fresh == 1)
        gear_src = self._from(x.fresh[3] == "1", x.b_gear_fresh == 1)
        self._drive(x, elapsed)
        gear = {FROM_NONE: 0, FROM_PRIMARY: x.gear, FROM_BACKUP: x.b_gear}[gear_src]
        if gear < 0:
            self.anim = 0
        missing = self._missing(x, speed_src, gear_src)
        card, chips = CARD_NONE, (CHIP_E03 if missing else 0) | (CHIP_E05 if self.e05 else 0)
        if x.link == LINK_DOWN:
            card = CARD_E04
        elif self.source == NO_DATA:
            card = CARD_E02 if refused else CARD_E01
        elif self.source == BACKUP:
            chips |= CHIP_E02 if refused else CHIP_E01
        shown = self.source in (PRIMARY, BACKUP)
        level = (self.drive == TO1 and x.takeover == 1) or (self.drive == TO2 and x.takeover >= 2)
        dark = x.policy & ALERT_AFRESH and self.asked.since is not None and now - self.asked.since < ALERT_MS \
            and (now - self.asked.since) // ALERT_HALF_MS % 2
        return Out(source=self.source, drive=self.drive, anim_q=self.anim,
                   hazard=int(shown and fresh and x.present[4] == "1" and x.hazard == 1), reverse=int(gear < 0), qm=int(qm),
                   card=card, chips=chips, missing=missing, speed_src=speed_src, gear_src=gear_src,
                   countdown=int(level and x.xpresent[6:] == "11" and x.xfresh[7] == "1"), dark=int(dark))

    def _primary(self, now: int, x: In) -> bool:
        """Follow the primary's datagrams. True when it is fresh and was all the time since the last step."""
        at = max(now - x.acc, 0) if x.acc >= 0 else 0
        unbroken = False
        if self.accepted is not None:
            at = max(at, self.accepted)
            unbroken = x.gap < STALE_MS and (at - self.accepted < STALE_MS or x.gap > 0)
        if unbroken:
            self.accepted = at
        if x.mode != 1 or not 0 <= x.acc < STALE_MS:
            self._primary_ends()
            self.primary.since = self.accepted = None
            return False
        if not unbroken:
            self._primary_ends()
            self.primary.since, self.accepted = max(at, self.begun), at
        return unbroken

    def _primary_ends(self) -> None:
        """STALE_MS after the last datagram known. A hold met before that made PRIMARY the source, a step then or not."""
        if self.accepted is not None and self.accepted + STALE_MS - 1 - (self.primary.since or 0) >= HOLD_MS:
            self.source = PRIMARY

    def _refused(self, now: int, x: In) -> bool:
        """Datagrams have come and been refused for more than STALE_MS, with none accepted between."""
        if not 0 <= x.rej < STALE_MS:
            self.refusing = None
            return False
        at = max(now - x.rej, 0)
        if (self.refusing is None or (x.acc >= 0 and now - x.acc >= self.refusing)
                or (self.rejected is not None and at - self.rejected >= STALE_MS)):
            self.refusing = at
        self.rejected = at
        return now - self.refusing > STALE_MS

    def _disagreement(self, now: int, x: In) -> None:
        on = self.source == PRIMARY and not self.waits and x.b_speed_fresh == 1
        speed, gear = x.fresh[0] == "1", x.fresh[3] == "1"
        speeds = speed and abs(x.speed - x.b_speed) * 100 > E05_TOL_KMH10 * 100 + E05_TOL_PCT * x.speed
        gears = gear and x.b_gear_fresh == 1 and x.gear != x.b_gear
        differ = self.differ.held(on and (speeds or gears), now)
        same = speed and not speeds and (x.b_gear_fresh == 0 or (gear and not gears))
        agree = self.agree.held(on and same, now)
        if not on:
            self.e05 = False
        elif self.e05:
            self.e05 = agree < HOLD_MS
        else:
            self.e05 = differ >= E05_MS

    def _from(self, primary: bool, backup: bool) -> int:
        if backup and (self.source == BACKUP or self.e05 or self.stands_in):
            return FROM_BACKUP
        return FROM_PRIMARY if primary and self.source == PRIMARY and not self.waits else FROM_NONE

    @staticmethod
    def _request(x: In) -> bool:
        """The driver is asked to take over, by a level that came with its engagement."""
        known = x.xfresh[5] == "1" and x.xfresh[6] == "1" and not (x.xpresent[5] == "1" and x.xpresent[6] == "0")
        return known and (x.engage == ENGAGE_ENDING or (x.engage == ENGAGE_ENGAGED and x.takeover >= 1))

    def _drive(self, x: In, elapsed: int) -> None:
        moved = min(elapsed, ANIM_MS) * ANIM_ONE // ANIM_MS
        self.anim = min(self.anim + moved, ANIM_ONE) if self.drive == AUTO else max(self.anim - moved, 0)
        if self.source != PRIMARY:
            self.drive, self.anim, self.unknown = MANUAL, 0, False
            self.asked.held(False, self.now or 0)
            return
        e_there, e_fresh, l_there, l_fresh = x.xpresent[5] == "1", x.xfresh[5] == "1", x.xpresent[6] == "1", x.xfresh[6] == "1"
        engaged = e_fresh and x.engage in (ENGAGE_ENGAGED, ENGAGE_ENDING)
        asks = False
        if e_fresh and x.engage == ENGAGE_MANUAL:
            if self.drive in (TO1, TO2):
                self.anim = 0
            self.drive, self.unknown = MANUAL, False
        elif not engaged and self.drive == MANUAL:
            pass                                    # no engagement was shown and none is known: a feed v1
        elif not engaged or not l_fresh or (e_there and not l_there) \
                or (not e_there and x.engage == ENGAGE_ENGAGED and x.takeover == 0 and self.drive != TO2):
            self.drive, self.anim, self.unknown = MANUAL, 0, True
        else:
            self.unknown = False
            if x.takeover >= 2:
                self.drive, self.anim, asks = TO2, 0, True
            elif x.takeover == 1 or x.engage == ENGAGE_ENDING:
                if self.drive == MANUAL:
                    self.anim = 0
                if self.drive != TO2:
                    self.drive = TO1
            elif self.drive != TO2:
                self.drive = AUTO
        self.asked.held(asks, self.now or 0)

    def _missing(self, x: In, speed_src: int, gear_src: int) -> int:
        if self.source != PRIMARY:
            self.had = set()
            return 0
        fresh = {n: c == "1" for n, c in zip(SLOTS + XSLOTS, x.fresh + x.xfresh)}
        gone = {n for n in ("ax", "steer") if not fresh[n]}
        gone |= {"speed"} if speed_src == FROM_NONE else set()
        gone |= {"gear"} if gear_src == FROM_NONE else set()
        gone |= {"hazard"} if x.present[4] != "1" else set()
        self.had |= {n for n in OPTIONAL if fresh[n]}
        gone |= {n for n in OPTIONAL if n in self.had and not fresh[n]}
        return sum(MISS[n] for n in gone) | (MISS_AUTOPILOT if self.unknown else 0)


def run(steps: Sequence[Step]) -> List[Any]:
    """Each step's Out from a new Mode (None for a restart)."""
    m, outs = Mode(), []
    for s in steps:
        if s is None:
            m = Mode()
        outs.append(None if s is None else m.step(*s))
    return outs


# --- the text ---------------------------------------------------------------------------------------------------------

def in_line(s: Step) -> str:
    return "restart" if s is None else " ".join(str(v) for v in (s[0],) + tuple(s[1]))


def out_line(o: Optional[Out]) -> str:
    return "restart" if o is None else " ".join(str(v) for v in o)


def parse_out(line: str) -> Out:
    return Out(*(int(v) for v in line.split()))


# --- the scenarios ----------------------------------------------------------------------------------------------------

class Script:
    """The inputs of a sequence of steps. A slot's value is None while the datagrams do not carry it. `feed` 1: a datagram is
    accepted at each step (0: only by `accept`); `bad` 1: one is refused at each step; `rx` and `rj`, the last of each."""

    def __init__(self, **kw: Any) -> None:
        self.steps: List[Step] = []
        self.f: Dict[str, Any] = dict(feed=1, bad=0, speed=500, ax=1, steer=1, gear=3, hazard=0, b_speed=None, b_gear=None, qm=0,
                                      link=LINK_NOT_EXPOSED, policy=0, **{n: None for n in ("ctl",) + XSLOTS})
        self.rx: Optional[int] = None
        self.rj: Optional[int] = None
        self.gap = 0                                    # the longest time between two accepted since the last step
        self.seen: Dict[str, Tuple[int, int]] = {}      # by slot: when it was last carried, and its value
        self.carried: Set[str] = set()                  # the slots the last accepted datagram carried
        self.latest = 0
        self.set(**kw)

    def set(self, **kw: Any) -> None:
        assert set(kw) <= set(self.f), set(kw) - set(self.f)
        self.f.update(kw)

    def accept(self, *times: int) -> None:
        for at in times:
            self._accept(at)

    def _accept(self, at: int) -> None:
        self.gap = 0 if self.rx is None else max(self.gap, at - self.rx)
        self.rx = at
        self.carried = {n for n in SLOTS + XSLOTS if self.f[n] is not None}
        for n in self.carried:
            self.seen[n] = (at, self.f[n])

    def restart(self) -> None:
        """The process begins again, its feed step too."""
        self.steps.append(None)
        self.rx = self.rj = None
        self.gap = 0
        self.seen, self.carried = {}, set()

    def at(self, now: int, **kw: Any) -> None:
        self.set(**kw)
        t = self.latest = max(now, self.latest)
        if self.f["feed"]:
            self.accept(t)
        if self.f["bad"]:
            self.rj = t
        live = self.rx is not None and t - self.rx < STALE_MS
        here = {n for n in self.carried if live}
        fresh = {n: v for n, (when, v) in self.seen.items() if live and (n in here if n == "hazard" else t - when < STALE_MS)}

        def digits(names: Sequence[str], on: Any) -> str:
            return "".join("1" if n in on else "0" for n in names)

        self.steps.append((now, In(
            mode=int(live), acc=-1 if self.rx is None else t - self.rx, rej=-1 if self.rj is None else t - self.rj,
            gap=self.gap, present=digits(SLOTS, here), fresh=digits(SLOTS, fresh), speed=fresh.get("speed", 0), gear=fresh.get("gear", 0),
            hazard=fresh.get("hazard", 0), xpresent=digits(XSLOTS, here), xfresh=digits(XSLOTS, fresh),
            engage=fresh.get("engage", 0), takeover=fresh.get("level", 0),
            b_speed_fresh=int(self.f["b_speed"] is not None), b_speed=self.f["b_speed"] or 0,
            b_gear_fresh=int(self.f["b_gear"] is not None), b_gear=self.f["b_gear"] or 0, qm=self.f["qm"], link=self.f["link"],
            policy=self.f["policy"])))
        self.gap = 0

    def go(self, *times: int, **kw: Any) -> None:
        for t in times:
            self.at(t, **kw)

    def up(self, **kw: Any) -> None:
        """From the start to the first step of PRIMARY, at 2500, with a datagram at each step."""
        self.go(0, 400, 800, 1200, 1500, 1900, 2300, 2499, 2500, **kw)

    def auto(self, **kw: Any) -> None:
        """up, then engaged until the layout has moved whole; the next step is after 3460."""
        self.up(engage=ENGAGE_ENGAGED, level=0, **kw)
        self.go(2900, 3300, 3460)


def scenarios() -> List[Tuple[str, List[Step]]]:
    """Every scenario: (name, steps). The name begins with the id of the rule it is for (module docstring)."""
    out: List[Tuple[str, List[Step]]] = []

    def new(name: str, **kw: Any) -> Script:
        s = Script(**kw)
        out.append((name, s.steps))
        return s

    back = dict(b_speed=520, b_gear=3)
    s = new("S1-bulb-check", hazard=1, gear=-1, qm=1, link=LINK_DOWN, bad=1, **back)
    s.go(0, 400, 800, 1200)
    s = new("S1-any-clock", feed=0)
    s.go(900000, 900400, 901499, 901500)
    s = new("S2-boot-ends-in-no-data", feed=0)
    s.go(0, 700, 1499, 1500)
    s = new("S2-never-straight-to-a-value", **back)
    s.go(0, 9000, 9400, 9800, 9999, 10000)
    s = new("S3-fresh-in-boot-counts-for-nothing", **back)
    s.go(0, 400, 800, 1200, 1499, 1500, 1900, 2300, 2499, 2500)
    s = new("S3-a-datagram-of-boot-begins-no-hold", feed=0)
    s.go(0, 1200)
    s.accept(1490)
    s.go(1500)
    s.go(1900, 2300, 2490, 2500, feed=1)
    s = new("S3-a-late-step-ends-boot-at-its-time", feed=0)
    s.go(0, 1200)
    s.accept(1520)
    s.go(1550)
    s.go(1900, 2300, 2519, 2520, feed=1)
    s = new("S4-primary-after-the-hold", feed=0)
    s.go(0, 1500, 1900)
    s.go(2000, 2400, 2800, 2999, 3000, feed=1)
    s = new("S4-the-hold-begins-at-the-datagram", feed=0)
    s.go(0, 1500)
    s.accept(1990)
    s.go(2000)
    s.go(2400, 2800, 2989, 2990, feed=1)
    s = new("S4-the-hold-goes-on-in-a-late-step", feed=0)
    s.go(0, 1500)
    s.accept(2000)
    s.go(2000)
    s.accept(2400, 2899, 2999)
    s.go(2999)
    s.accept(3000)
    s.go(3000)
    s = new("S4-a-break-begins-the-hold-again", feed=0)
    s.go(0, 1500)
    s.accept(2000)
    s.go(2000, 2200, 2400, 2500, 2560)
    s.go(2600, 3000, 3400, 3599, 3600, feed=1)
    s = new("S5-backup-after-the-hold", feed=0)
    s.go(0, 1500, 1900)
    s.go(2000, 2400, 2999, 3000, **back)
    s = new("S5-a-fresh-primary-holds-the-backup-off", feed=0, **back)
    s.go(0, 1500, 1900, 2300)
    s.go(2400, 2500, 2600, 3000, 3399, 3400, feed=1)
    s = new("S5-a-backup-with-no-speed-is-none", feed=0, b_gear=3)
    s.go(0, 1500, 2500, 4000)
    s = new("S6-primary-wins-on-entry", **back)
    s.up()
    s = new("S7-primary-lost-backup-there", **back)
    s.up(engage=ENGAGE_ENGAGED, level=0)
    s.go(2700, 2999, 3000, feed=0)
    s = new("S7-the-hold-met-between-two-steps")
    s.go(0, 400, 800, 1200, 1500, 1900)
    s.go(2001, **back)
    s.at(2501, feed=0)
    s = new("S7-the-hold-not-met-between-two-steps")
    s.go(0, 400, 800, 1200, 1500, 1900)
    s.go(2000, **back)
    s.at(2500, feed=0)
    s = new("S7-the-hold-met-by-datagrams-between-two-steps", feed=0)
    s.go(0, 1500)
    s.accept(2000)
    s.go(2000)
    s.accept(2400)
    s.go(2400, **back)
    s.accept(2500, 2501)
    s.go(3100)
    s = new("S7-the-hold-not-met-by-datagrams-between-two-steps", feed=0)
    s.go(0, 1500)
    s.accept(2000)
    s.go(2000)
    s.accept(2400)
    s.go(2400, **back)
    s.accept(2500)
    s.go(3100)
    s = new("S8-primary-lost-no-backup")
    s.up(engage=ENGAGE_ENGAGED, level=0)
    s.go(2700, 2999, 3000, feed=0)
    s = new("S8-a-long-step-over-a-silence")
    s.up()
    s.go(3100, 3500, 3900, 4099, 4100)
    s = new("S8-the-shortest-silence")
    s.up()
    s.go(2999, 3499)
    s = new("S8-a-silence-between-two-fresh-steps")
    s.up()
    s.go(2900, feed=0)
    s.accept(3040)
    s.go(3050)
    s = new("S8-a-late-step-over-an-unbroken-feed")
    s.up()
    s.accept(2600, 2700, 3199, 3300, 3500)
    s.go(3540, feed=0)
    s.accept(3600, 4099)
    s.go(4140)
    s = new("S9-return-needs-the-hold", **back)
    s.up()
    s.go(3000, 3600, feed=0)
    s.go(4000, 4400, 4800, 4999, 5000, feed=1)
    s = new("S9-one-good-frame-does-not-return", **back)
    s.up()
    s.go(3000, 3600, feed=0)
    s.at(4000, feed=1)
    s.go(4400, 4600, 5000, feed=0)
    for name, state in (("a-level-1-request", dict(engage=ENGAGE_ENGAGED, level=1)), ("a-level-2-request", dict(engage=ENGAGE_ENGAGED, level=2)),
                        ("an-ending", dict(engage=ENGAGE_ENDING, level=0))):
        s = new("S13-%s-ends-the-hold-from-no-data" % name, feed=0)
        s.go(0, 1500, 1900)
        s.go(2000, 2040, 2400, 2800, 2999, 3000, feed=1, **state)
        s = new("S13-%s-ends-the-hold-from-the-backup" % name, **back)
        s.up()
        s.go(3000, 3600, feed=0)
        s.go(4000, 4040, 4400, 4800, 4999, 5000, feed=1, **state)
    s = new("S13-a-request-that-comes-in-the-hold", feed=0)
    s.go(0, 1500)
    s.go(2000, 2300, feed=1, engage=ENGAGE_ENGAGED, level=0)
    s.go(2340, 2380, level=1)
    s = new("S13-no-request-no-short-way", feed=0)
    s.go(0, 1500)
    s.go(2000, 2400, feed=1, engage=ENGAGE_ENGAGED, level=0)
    s.go(2440, 2480, engage=ENGAGE_MANUAL, level=2)
    s.go(2520, 2560, engage=ENGAGE_ENGAGED, level=None)
    s.go(2999, 3000, level=0)
    s = new("S13-a-request-waits-for-the-bulb-check", engage=ENGAGE_ENGAGED, level=2)
    s.go(0, 1499, 1500)
    s = new("S13-two-old-datagrams-with-a-request-bring-no-speed", feed=0, engage=ENGAGE_ENGAGED, level=2)
    s.go(0, 1500)
    s.go(2000, 2100, feed=1)
    s.go(2400, 2599, 2600, feed=0)
    s = new("S13-a-request-beside-a-backup-that-has-not-held", feed=0)
    s.go(0, 1500)
    s.go(2000, **back)
    s.go(2400, 2800, 2999, 3000, 3399, 3400, 3800, 3900, feed=1, engage=ENGAGE_ENGAGED, level=2, speed=900)
    s = new("S13-a-lost-feed-s-request-opens-nothing", engage=ENGAGE_ENGAGED, level=2)
    s.up()
    s.go(2999, 3000, 3040, feed=0)
    s = new("S10-both-lost", feed=0, **back)
    s.go(0, 1500, 2500, 3400)
    s.at(3500, b_speed=None)
    s = new("S11-backup-lost-in-the-primary-s-hold", feed=0, **back)
    s.go(0, 1500, 2500, 3600)
    s.at(4000, feed=1)
    s.go(4400, 4800, 4999, 5000, b_speed=None, b_gear=None)
    s = new("S12-a-restart-keeps-nothing", hazard=1)
    s.up()
    s.restart()
    s.go(2540, 2900, 3300, 3700, 4039, 4040)

    s = new("D1-engaged")
    s.up(engage=ENGAGE_ENGAGED, level=0)
    s.go(2540, 3000, 3499, 3500, 3900)
    s = new("D1-the-feed-v1-stays-manual")
    s.up()
    s.go(2900, 3300, 3700, 4000)
    s = new("D2-level-1")
    s.auto()
    s.at(3500, level=1, left=9)
    s.go(3540, 3900, 4300, 4500)
    s = new("D2-ending")
    s.auto()
    s.at(3500, engage=ENGAGE_ENDING)
    s = new("D2-ending-with-a-time-of-level-0")
    s.auto()
    s.at(3500, engage=ENGAGE_ENDING, left=7)
    s.at(3540, level=1)
    s = new("D3-level-2-from-auto")
    s.auto()
    s.at(3500, level=2, left=4)
    s = new("D3-level-2-from-takeover-1")
    s.auto()
    s.go(3500, 3700, level=1)
    s.at(3740, level=2)
    s = new("D4-takeover-1-stays")
    s.auto()
    s.go(3500, 3900, 4300, 4500, 4900, level=1, left=9)
    s.at(5000, left=None)
    s = new("D4-a-time-that-came-with-no-level")
    s.auto()
    s.at(3500, level=1, left=9)
    s.at(3540, engage=None, level=None, left=5)
    s = new("D5-back-to-engaged")
    s.auto()
    s.go(3500, 3700, level=1)
    s.go(3740, 3840, level=0)
    s = new("D6-manual-from-takeover-1")
    s.auto()
    s.go(3500, 3700, level=1, left=9)
    s.at(3740, engage=ENGAGE_MANUAL, level=0)
    s = new("D6-manual-from-takeover-2")
    s.auto()
    s.at(3500, level=2)
    s.at(3540, engage=ENGAGE_MANUAL, level=0)
    s = new("D6-takeover-2-stands-until-manual")
    s.auto()
    s.at(3500, level=2, left=4)
    s.at(3540, level=1, left=9)
    s.at(3580, level=0, left=30)
    s.at(3600, level=2, left=3)
    s.at(3620, engage=ENGAGE_MANUAL)
    s = new("D7-manual-from-auto")
    s.auto()
    s.at(3500, engage=ENGAGE_MANUAL)
    s.go(3900, 4300, 4500)
    s = new("D8-engagement-stale")
    s.up(engage=ENGAGE_ENGAGED, level=0)
    s.go(2900, 3100)
    s.go(3300, 3599, 3600, 4000, engage=None, level=None)
    s.at(4040, engage=ENGAGE_MANUAL, level=0)
    s = new("D8-engaged-is-the-last-datagram-s")
    s.auto()
    s.at(3500)
    s.at(3540, feed=0)
    s.go(3600, 3640, feed=1, engage=None, level=None)
    s.go(3680, engage=ENGAGE_ENGAGED, level=0)
    s = new("D8-takeover-2-stands-when-the-engagement-is-not-sent")
    s.auto()
    s.at(3500, level=2)
    s.at(3540, level=0)
    s.go(3580, 4039, 4040, engage=None, level=None)
    s = new("D8-from-takeover-1")
    s.auto()
    s.go(3500, 3700, level=1)
    s.go(4000, 4199, 4200, engage=None, level=None)
    s = new("D8-from-takeover-2")
    s.auto()
    s.go(3500, 3700, level=2)
    s.go(4000, 4199, 4200, engage=None, level=None)
    s = new("D8-engaged-with-no-level")
    s.auto()
    s.at(3500)
    s.at(3540, level=None)
    s.at(3580, level=0)
    s = new("D8-engaged-with-no-level-from-the-start")
    s.up(engage=ENGAGE_ENGAGED)
    s = new("D8-a-stale-level-is-never-guessed")
    s.up(engage=ENGAGE_ENGAGED, level=0)
    s.go(2900, 3300, level=None)
    s.go(3500, 3700, engage=None)
    s = new("D9-takeover-2-leaves-with-the-source", **back)
    s.up(engage=ENGAGE_ENGAGED, level=2, left=4)
    s.go(2999, 3000, feed=0)
    s = new("D10-takeover-1-at-once")
    s.up(engage=ENGAGE_ENGAGED, level=1)
    s.at(2900)
    s = new("D10-takeover-2-at-once")
    s.up(engage=ENGAGE_ENGAGED, level=2)
    s = new("D10-takeover-1-while-the-layout-returns")
    s.auto()
    s.go(3500, 3540, engage=ENGAGE_MANUAL)
    s.at(3580, engage=ENGAGE_ENGAGED, level=1)
    s = new("D10-ending-from-manual")
    s.up(engage=ENGAGE_ENDING, level=0)
    s = new("D11-the-edges-flash-at-a-request", policy=ALERT_AFRESH)
    s.auto()
    s.go(3500, 3749, 3750, 3999, 4000, 4249, 4250, 4600, 5000, 5400, 5800, 6200, 6249, 6250, 6499, 6500, 6750, level=2)
    s = new("D11-a-new-request-while-the-last-one-stands", policy=ALERT_AFRESH)
    s.auto()
    s.go(3500, 3900, 4300, 4700, 5100, 5500, 5900, 6300, 6700, level=2)
    s.go(6900, 7200, level=0)
    s.go(7300, 7550, level=2)
    s = new("D11-steady-without-the-value")
    s.auto()
    s.go(3500, 3750, 4000, 4250, level=2)

    s = new("H1-hazard-on")
    s.up()
    s.at(2540, hazard=1)
    s = new("H1-hazard-under-backup", hazard=1, **back)
    s.up()
    s.go(3000, 3600, feed=0)
    s.at(4000, feed=1)
    s = new("H2-hazard-zero")
    s.up()
    s.at(2540, hazard=1)
    s.at(2580, hazard=0)
    s = new("H2-hazard-absent")
    s.up()
    s.at(2540, hazard=1)
    s.at(2580, hazard=None)
    s = new("H2-hazard-under-no-data", hazard=1)
    s.up()
    s.at(3000, feed=0)

    s = new("R1-reverse")
    s.auto()
    s.at(3500)
    s.go(3540, 3580, gear=-1)
    s.go(3620, 3660, gear=3)
    s = new("R1-a-stale-gear-is-no-reverse")
    s.up()
    s.at(2540, gear=-1)
    s.go(2900, 3039, 3040, gear=None)
    s = new("R1-the-backup-s-gear", b_speed=500, b_gear=-1)
    s.up()
    s.at(3000, feed=0)
    s.at(3040, b_gear=None)
    s = new("R1-the-drawn-gear-under-e05")
    s.up()
    s.go(2540, 2900, 3039, 3040, b_speed=500, b_gear=-1)

    s = new("Q1-qm-lost", qm=1)
    s.up()
    s.at(2540, qm=0)
    s = new("Q2-qm-back-after-the-hold", qm=1)
    s.up()
    s.at(2540, qm=0)
    s.go(2600, 3000, 3400, 3599, 3600, qm=1)

    s = new("E1-rejected-with-none-accepted")
    s.up()
    s.go(2540, 2900, 3000, 3040, 3041, 3400, feed=0, bad=1)
    s.go(3840, 3900, bad=0)
    s = new("E1-an-accepted-one-begins-it-again")
    s.up()
    s.go(2540, 2700, feed=0, bad=1)
    s.accept(2800)
    s.go(2840, 3300, 3340, 3341)
    s = new("E1-an-accepted-one-in-the-first-refusal-s-ms")
    s.up()
    s.at(2540, bad=1)
    s.go(2600, 3040, 3041, 3100, 3101, feed=0, bad=1)
    s = new("E1-rejects-apart-are-no-run", feed=0)
    s.go(0, 1500)
    for t in (2100, 2700, 3200, 3700):
        s.at(t, bad=1)
    s = new("E1-a-chip-under-the-backup", **back)
    s.up()
    s.go(2540, 2900, 3000, 3040, 3041, feed=0, bad=1)
    s = new("E2-link-down-on-top")
    s.up()
    s.go(2540, 2900, 3000, 3041, feed=0, bad=1, link=LINK_DOWN)
    s.at(3080, link=LINK_UP)
    s = new("E2-link-down-under-the-backup", **back)
    s.up()
    s.at(3000, feed=0, link=LINK_DOWN)
    s = new("E3-each-field-by-name")
    s.up()
    s.go(2900, 2999, 3000, speed=None, ax=None, steer=None, gear=None)
    s = new("E3-a-field-once-there", ctl=800, ay=5, odo=7, trip=3, range=4, temp=5)
    s.up()
    s.go(2900, 2999, 3000, ctl=None, ay=None, odo=None, trip=None, range=None, temp=None)

    s = new("E3-a-field-of-the-stay-before", ctl=800)
    s.up()
    s.at(3000, feed=0)
    s.go(3100, 3500, 3900, 4100, feed=1, ctl=None)
    s = new("E4-the-speeds-disagree")
    s.up()
    s.go(2540, 2900, 3039, 3040, b_speed=1000, b_gear=3)
    s = new("E4-within-the-tolerance", speed=1000, b_speed=1100, b_gear=3)
    s.up()
    s.go(2900, 3300, 3700, 4000)
    s = new("E4-one-above-the-tolerance", speed=1000, b_speed=1101, b_gear=3)
    s.up()
    s.go(2900, 2999, 3000)
    s = new("E4-below-by-one-more", speed=1000, b_speed=899, b_gear=3)
    s.up()
    s.go(2900, 2999, 3000)
    s = new("E4-the-gears-disagree", b_speed=500, b_gear=4)
    s.up()
    s.go(2900, 2999, 3000)
    s = new("E4-a-short-disagreement", b_speed=1000, b_gear=3)
    s.up()
    s.at(2900)
    s.at(2940, b_speed=500)
    s.go(3000, 3040, 3400, 3499, b_speed=1000)
    s.at(3500, b_speed=500)
    s = new("E4-no-backup-no-disagreement", b_speed=1000, b_gear=3)
    s.up()
    s.go(2900, 3000)
    s.at(3040, b_speed=None)
    s = new("E5-agreement-for-the-hold", b_speed=1000, b_gear=3)
    s.up()
    s.go(2900, 3000)
    s.go(3040, 3400, 3800, 4039, 4040, b_speed=500)
    s = new("E5-a-missing-primary-speed-is-no-agreement", b_speed=1000, b_gear=3)
    s.up()
    s.go(2900, 3000)
    s.go(3040, 3400, 3500, 3800, 4200, 4600, 4800, speed=None)
    s = new("E5-a-missing-primary-gear-is-no-agreement", b_speed=500, b_gear=4)
    s.up()
    s.go(2900, 3000)
    s.go(3040, 3400, 3500, 3800, 4200, 4600, 4800, gear=None)
    return out


def vectors_text() -> str:
    """The vector file's text (module docstring, THE VECTORS)."""
    lines = [FORMAT, "in\t" + IN_FIELDS, "out\t" + OUT_FIELDS]
    for name, steps in scenarios():
        lines.append("scenario\t" + name)
        lines += ["%s\t%s" % (in_line(s), out_line(o)) for s, o in zip(steps, run(steps))]
    return "\n".join(lines) + "\n"


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) == 2 and args[0] == "vectors":
        text = vectors_text()
        with open(args[1], "w", encoding="ascii", newline="\n") as f:
            f.write(text)
        return 0
    if len(args) == 2 and args[0] == "check":
        with open(args[1], "rb") as f:
            current = f.read() == vectors_text().encode("ascii")
        print("vectors %s: %s" % ("current" if current else "STALE", args[1]))
        return 0 if current else 1
    sys.stderr.write("usage: clmode.py vectors OUT | check FILE\n")
    return 2


if __name__ == "__main__":
    sys.exit(main())
