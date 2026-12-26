"""hazard.py -- the hard-brake-hazard app's pure core: the decision, the AppState record, the log.

Standard library only, no I/O and no clock: app.py (the container's
entry point) feeds it events with their times and carries out the actions it returns, and the tests
drive it directly. Everything the app decides is decided here.

WHAT THE APP DOES
  It reads two signals of the local databroker, the signed longitudinal velocity v
  (Vehicle.DualVm.Motion.LongitudinalVelocity, m/s, positive forward) and the longitudinal
  acceleration a_x (Vehicle.Acceleration.Longitudinal, m/s^2, positive toward +X). The deceleration
  along the direction of travel is -a_x * sign(v) (the overlay's comment on Acceleration.Longitudinal:
  braking forward gives a negative a_x, braking in reverse a positive one; a standing vehicle, v = 0,
  does not brake). When it exceeds DECEL_ON_MPS2 the app asks for the hazard lights
  (Vehicle.Body.Lights.Hazard.IsSignaling = true); when it falls below DECEL_OFF_MPS2 it asks for them
  off. It decides only from two present, fresh, finite inputs. A value that is not finite is no value: the input stays as
  old as its last good one.

  An input's age is counted from the databroker's stamp of the value, not from its arrival here, and a value past
  INPUT_DEADLINE_S when it arrives is no value. The bus carries no time of its own, so a writer that was held still gets a new
  stamp on every value of its queue. Such a queue shows by its pace: after a break an input is no value until one of these holds:
    - it has come for PACE_S no faster than CATCH_UP_RATE times its pace before the break, or the bus's own;
    - so many values came since the break that at that pace they make up for it, but for INPUT_DEADLINE_S;
    - it has come for CATCH_UP_S and comes no faster than QUEUE_RATE times the bus's own pace: another feed, or a second one;
    - DISTRUST_MAX_S have passed since it first came again.
  A break is longer than INPUT_DEADLINE_S and than twice the pause before it, so a source that is always slow is judged as it
  comes. A hard braking that is still on when the input counts again asks for the lights then; one that is over by then does not.

  A request that stands is taken back when the app can no longer tell whether the car brakes: once either input is older
  than INPUTS_LOST_S, and when the app is stopped. A request the databroker refused is made again at each heartbeat until
  one is taken; "off" only for OFF_ASKED_S, and at a stop once more, STOP_RETRY_S later.

  A request that an app which was killed left in the databroker (the light's target) is found at the start, and is this app's own
  from then on: its first two inputs judge it as they judge a request of its own. It stands while the car still brakes hard or,
  with after_stop "hold", stands after it; else it is taken back, once. It is taken back too when no input tells within
  INPUTS_LOST_S. The light itself is no sign of such a request: the driver's switch may have it on.

  The light's provider ends the request of an app whose heartbeat has not come for ENDED_S: the light goes off, and the target stays.
  An app that comes back later than that asks again for a request that it keeps, so a car that still stands after a hard stop has
  its light again. A light that is off sooner was switched off by somebody else, the driver: the request ends, and so it does when
  the light goes off before the first two inputs. Not told apart is a driver who switched it off within those ENDED_S after the end of
  an app that comes back later: the light comes on once more, and the driver can switch it off again.

  App.after_stop says what follows a hard stop: a hard braking above HOLD_MPS, and the car at or below it no later than
  HARD_STOP_S after. "hold", the default: the request stands, or comes back when the braking had eased before, until the
  car drives faster than HOLD_MPS again or the light is reported off, which the app did not ask for, so the driver did.
  "end": nothing, the request ends with the braking. A braking that begins at or below HOLD_MPS, a parking or a hill
  start, is no hard stop.

  It also reads the Monitor branch, but only to display the last verdict in its own log: the
  display is a separate object whose only output is a log record. No decision, no AppState field and
  no lifecycle state reads it, its value or whether it is fresh or present (the AppState schema's
  hard rule; tests/test_sdv_stack.py drives this core with different Monitor histories and requires
  identical actions).

  Every heartbeat it publishes the AppState record (appstate.schema.json, version 1) as the eight
  leaves under Vehicle.DualVm.AppState.HardBrakeHazard, and nothing else: the actuation request is
  the app's only other write.

DESIGN VALUES (each with its reason)
  DECEL_ON_MPS2 = 4.0 m/s^2. The slice's trip script brakes ordinarily at up to 2.0 m/s^2 (sigsim's
    approach and reverse stop) and hard at the sigsim envelope's braking_max, 6.0 m/s^2. The
    midpoint leaves 2.0 m/s^2 on each side, three orders of magnitude above LongAccel's resolution
    in slice.dbc and float32 rounding in the databroker, so neither ever decides. Compared strictly:
    exactly 4.0 does not switch the lights on.
  DECEL_OFF_MPS2 = 3.0 m/s^2. Hysteresis: a deceleration hovering at the switch-on value cannot
    toggle the lights, and a hard stop that eases into ordinary braking (at most 2.0 here) still
    releases them. Compared strictly: exactly 3.0 keeps them on.
  INPUT_DEADLINE_S = 0.5 s. An input older than this on the app's own clock is stale: no decision is
    made from it, and the app reports itself degraded. Twenty-five periods of the dynamics message
    (20 ms in slice.dbc), so one late write never trips it, and half the heartbeat period, so a dead
    feed shows by the next heartbeat.
  INPUT_PERIOD_S = 0.02 s. The period of SliceDynamics, the message of both inputs, in slice.dbc.
  CATCH_UP_RATE = 1.5. A feed's own unevenness stays below it over PACE_S (ten values), and a queue comes
    out as fast as its writer and the databroker can go.
  QUEUE_RATE = 5.0. Between the most a second sender or a faster one brings, four times the bus's pace, and a queue, which
    comes out faster still. A computer on which it does not is not told from a faster sender after CATCH_UP_S.
  PACE_S = 0.2 s. A hard braking lasts longer, and a queue has shown itself: it comes out as soon as its writer goes on.
  CATCH_UP_S = 0.5 s. A hard braking that matters lasts longer. sdv-stack-keeper (sdv/cpp/keeper) ends a writer that was held for a
    second, so a queue that begins to come out in a vehicle holds little more than that.
  DISTRUST_MAX_S = 2 s. No feed, however it comes, is left out for longer. A feed that comes in stretches under PACE_S, as over a
    loose plug, never shows a pace, and this alone lets a hard braking light. The price: a queue that comes out for longer than this
    after its writer went on is judged from then on, and a hard braking in the rest of it asks for the lights as if it were now, until
    the queue shows its end. sdv-stack-keeper leaves no such queue while it runs. A warning that is missed weighs more than one that is late.
  INPUTS_LOST_S = 2.0 s. With an input older than this the app is blind, and the driver's own switch decides about the
    lights. Looked at with each input and each heartbeat, so a request ends at most INPUTS_LOST_S + HEARTBEAT_S after the
    input did, and one refused "off" later is still within the 5 s of the safety goal for these lights (SG5,
    docs/fusa/three-boards-safety.md). Longer than a subscription takes to break and open again (RETRY_S in app.py), so a
    short break does not make the lights blink.
  OFF_ASKED_S = 5.0 s, SG5's own bound, from the end of the reason for the lights: the braking's end, or the last value of the
    input that is lost. The light is one value for the app and the driver, so an "off" taken later could end lights that
    a person has switched on since.
  STOP_RETRY_S = 0.5 s. A stopped app has a few seconds before it is killed; a databroker that starts anew needs a moment.
  ENDED_S = 4.0 s. The provider's own limit, SILENT_S in sdv/stack/mock/mock.py: no request is ended by it sooner.
  HOLD_MPS = 2.8 m/s, about 10 km/h. Rolling up in a queue stays below it, driving off does not.
  HARD_STOP_S = 3.0 s. A driver eases the brake before the car stands: from 20 km/h down to HOLD_MPS at 1 m/s^2 takes
    just less. A braking that eased longer ago has ended in ordinary traffic.
  HEARTBEAT_S = 1.0 s. The AppState schema's own period (its comment gives the reason).
  SUBSCRIBE_BUFFER = 100 messages. Asked of the databroker's v2 Subscribe, which drops the oldest
    buffered message when a subscriber falls behind (its default keeps only the latest): about a
    second of both inputs at their message rate. The app counts the updates it received, so a drop
    would show in its log.
"""
from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Deque, Dict, List, Optional, Tuple, Union

APP_NAME = "hard-brake-hazard"
APP_VERSION = "1.0.0"
SCHEMA_VERSION = 1

INPUT_V = "Vehicle.DualVm.Motion.LongitudinalVelocity"
INPUT_A = "Vehicle.Acceleration.Longitudinal"
INPUTS = (INPUT_V, INPUT_A)
HAZARD = "Vehicle.Body.Lights.Hazard.IsSignaling"
LIGHT = (HAZARD,)                       # read to hold a request after a hard stop, by "hold" alone
MONITOR_DISPLAY = ("Vehicle.DualVm.Monitor.VssClaim.Verdict", "Vehicle.DualVm.Monitor.VssClaim.Reason")

DECEL_ON_MPS2 = 4.0
DECEL_OFF_MPS2 = 3.0
SPEED_MAX_MPS = 300 / 3.6               # design: more is no speed of this car; the Display and the cluster show none above it either
INPUT_DEADLINE_S = 0.5
INPUT_PERIOD_S = 0.02
CATCH_UP_RATE = 1.5
QUEUE_RATE = 5.0
PACE_S = 0.2
CATCH_UP_S = 0.5
DISTRUST_MAX_S = 2.0
INPUTS_LOST_S = 2.0
OFF_ASKED_S = 5.0
STOP_RETRY_S = 0.5
ENDED_S = 4.0
HOLD_MPS = 2.8
HARD_STOP_S = 3.0
HEARTBEAT_S = 1.0
SUBSCRIBE_BUFFER = 100

AFTER_STOP = ("hold", "end")            # App.after_stop, the default first
LIFECYCLE = ("starting", "running", "degraded", "stopping")
ACTUATE_RESULTS = ("none", "ok", "unavailable", "error")


def app_branch(name: str) -> str:
    """The AppState sub-branch of an app: split the manifest name on '-', upper-case the first letter
    of each part, join (the overlay's rule: hard-brake-hazard -> HardBrakeHazard)."""
    return "Vehicle.DualVm.AppState." + "".join(p[:1].upper() + p[1:] for p in name.split("-"))


BRANCH = app_branch(APP_NAME)

# The schema property -> (leaf under BRANCH, VSS datatype), in the schema's `required` order. The leaf
# names are the schema's x-vss-leaf annotations; tests check both against appstate.schema.json and
# the generated catalogue.
LEAVES: Tuple[Tuple[str, str, str], ...] = (
    ("schema_version", "SchemaVersion", "uint8"),
    ("app", "App", "string"),
    ("app_version", "AppVersion", "string"),
    ("image_id", "ImageId", "string"),
    ("seq", "Seq", "uint32"),
    ("state", "State", "string"),
    ("hazard_requested", "IsHazardRequested", "boolean"),
    ("actuate_result", "ActuateResult", "string"),
)
SEQ = BRANCH + ".Seq"                    # the last one of the app before tells how long it has been gone
LEAF_PATHS = tuple(BRANCH + "." + leaf for _p, leaf, _t in LEAVES)
WRITES = frozenset(LEAF_PATHS)          # every path the app publishes
ACTUATES = frozenset((HAZARD,))         # every actuator it requests


def sign(x: float) -> int:
    return 1 if x > 0.0 else (-1 if x < 0.0 else 0)


def deceleration(v: float, a_x: float) -> float:
    """Deceleration along the direction of travel, m/s^2: -a_x * sign(v); 0 at standstill."""
    s = sign(v)
    return 0.0 if s == 0 else -a_x * s


def decide(hazard_on: bool, decel: float) -> bool:
    """The hazard state after one evaluation: on above DECEL_ON_MPS2, off below DECEL_OFF_MPS2,
    unchanged in between (strict comparisons; a non-finite deceleration changes nothing)."""
    if not math.isfinite(decel):
        return hazard_on
    if not hazard_on and decel > DECEL_ON_MPS2:
        return True
    if hazard_on and decel < DECEL_OFF_MPS2:
        return False
    return hazard_on


# --- actions the shell carries out --------------------------------------------------------------

@dataclass(frozen=True)
class Actuate:
    """Request the hazard lights on or off, after `wait_s`."""
    value: bool
    path: str = HAZARD
    wait_s: float = 0.0


@dataclass(frozen=True)
class Publish:
    """Write these (path, value, datatype) leaves, in order."""
    leaves: Tuple[Tuple[str, Any, str], ...]


@dataclass(frozen=True)
class Note:
    """One record for the app's own log (never written to the databroker)."""
    record: Dict[str, Any]


Action = Union[Actuate, Publish, Note]


class MonitorDisplay:
    """Holds the last Monitor values for the local display. Its only output is a log record; the
    App never reads it back."""

    def __init__(self) -> None:
        self._last: Dict[str, Any] = {}

    def update(self, path: str, value: Any) -> Note:
        self._last[path] = value
        shown = {p.rsplit(".", 1)[1]: self._last.get(p) for p in MONITOR_DISPLAY}
        return Note({"event": "monitor-display", "path": path, "value": value, "shown": shown,
                     "note": "display only; no verdict has been received"
                     if value is None else "display only"})


@dataclass
class _Break:
    """An input that stayed away and came again: what tells a queue from a feed (the head of this file)."""
    last: float                                             # the last value before it
    pace: float                                             # values a second before it, the bus's own at least
    first: float                                            # when it first came again
    again: float                                            # when it last did: it may break off more than once
    count: int = 0                                          # the values since

    def over(self, t: float, pace: float) -> bool:
        back = t - self.again
        pace *= INPUT_DEADLINE_S / min(max(back, PACE_S), INPUT_DEADLINE_S)          # what came before the break counts no more
        return (back >= PACE_S and pace <= CATCH_UP_RATE * self.pace
                or t - self.last - self.count / self.pace <= INPUT_DEADLINE_S
                or back >= CATCH_UP_S and pace <= QUEUE_RATE / INPUT_PERIOD_S
                or t - self.first >= DISTRUST_MAX_S)


@dataclass
class _Input:
    value: Optional[float] = None
    t: Optional[float] = None
    count: int = 0
    came: Deque[float] = field(default_factory=deque)       # the arrivals of the last INPUT_DEADLINE_S
    pause: Optional[float] = None                           # between the last two arrivals
    broke: Optional[_Break] = None                          # until the input is trusted again

    def arrived(self, t: float) -> bool:
        """Count one arrival; whether the input is judged as it comes."""
        before, self.pause = self.pause, t - self.came[-1] if self.came else None
        if self.pause is not None and before is not None and self.pause > max(INPUT_DEADLINE_S, 2 * before):
            if self.broke is None:
                bus = 1 / INPUT_PERIOD_S
                self.broke = _Break(self.came[-1], min(max(self._pace(), bus), QUEUE_RATE * bus), t, t)
            self.broke.again = t
        self.came.append(t)
        while t - self.came[0] > INPUT_DEADLINE_S:
            self.came.popleft()
        if self.broke is not None:
            self.broke.count += 1
            if self.broke.over(t, self._pace()):
                self.broke = None
        return self.broke is None

    def _pace(self) -> float:
        """Values a second over the last INPUT_DEADLINE_S."""
        return (len(self.came) - 1) / INPUT_DEADLINE_S


@dataclass
class App:
    """The app's state machine. Times are seconds on one monotonic clock chosen by the caller."""
    image_id: str
    app_version: str = APP_VERSION
    after_stop: str = AFTER_STOP[0]
    seq: int = 0
    subscribed: bool = False
    stopping: bool = False
    hazard_on: bool = False
    hazard_requested: bool = False
    hard_t: Optional[float] = None          # when the request last stood above HOLD_MPS
    held: bool = False                      # it stands because of the hard stop
    off_t: float = 0.0                      # when the reason for the lights last ended
    off_again: bool = False                 # the stop's second "off" is still to come
    lit: bool = False                       # the light was reported on since the app last asked
    found_t: Optional[float] = None         # when a request was found that no input of this app has judged yet
    ended: bool = False                     # the provider has ended that request, or is about to
    actuate_result: str = "none"
    inputs: Dict[str, _Input] = field(default_factory=lambda: {p: _Input() for p in INPUTS})
    display: MonitorDisplay = field(default_factory=MonitorDisplay)

    def __post_init__(self) -> None:
        if not (isinstance(self.image_id, str) and len(self.image_id) == 71 and self.image_id.startswith("sha256:")
                and all(c in "0123456789abcdef" for c in self.image_id[7:])):
            raise ValueError("image_id must be sha256: and 64 lower-case hex digits (the AppState schema)")
        if self.after_stop not in AFTER_STOP:
            raise ValueError("after_stop must be one of %s" % ", ".join(AFTER_STOP))

    # -- events --------------------------------------------------------------------------------

    def on_subscribed(self, t: float) -> List[Action]:
        """The inputs' stream is open. Opened again, a request that stands is made again: a databroker that started anew has
        none."""
        asks: List[Action] = [Actuate(True)] if self.subscribed and self.hazard_requested else []
        self.subscribed = True
        return [Note({"event": "subscribed", "inputs": list(INPUTS), "t": t})] + asks

    def on_target(self, value: Any, t: float, lit: bool = True, silent: Optional[float] = None) -> List[Action]:
        """What the databroker holds as asked for, read once at the start. Asked for by another, it is this app's from now on.
        `lit`: the light is not off; `silent`: how long ago the app before gave its last heartbeat, None when nothing tells."""
        if value is not True or self.hazard_requested or self.actuate_result != "none":
            return []
        self.hazard_on = self.hazard_requested = True
        self.found_t = self.hard_t = t                      # the stop it may have been made for is a moment ago
        self.ended = silent is not None and silent >= ENDED_S
        found: List[Action] = [Note({"event": "request-found", "t": t})]
        return found if lit or self.ended else found + self._release("light-off", t, t)

    def on_light_subscribed(self) -> None:
        """The light's stream is open: its first value is where the light stands, no change that somebody made."""
        self.lit = False

    def on_input(self, path: str, value: Any, t: float, age: float = 0.0) -> List[Action]:
        """One value that came at `t`, stamped `age` seconds before."""
        if path not in self.inputs:
            raise ValueError("not an input of this app: %s" % path)
        if value is None:
            return []
        slot = self.inputs[path]
        lost = self._release_if_blind(t)                # judged before this value makes its input young again
        slot.count += 1
        out: List[Action] = [Note({"event": "input", "path": path, "value": float(value), "age": age, "t": t})] + lost
        at_pace = slot.arrived(t)
        if not at_pace or age > INPUT_DEADLINE_S or not math.isfinite(value) or (path == INPUT_V and abs(value) > SPEED_MAX_MPS):
            return out
        slot.value, slot.t = float(value), t - max(age, 0.0)
        if not self._fresh(t):
            return out
        v, a = self.inputs[INPUT_V].value, self.inputs[INPUT_A].value
        assert v is not None and a is not None
        decel = deceleration(v, a)
        new = decide(self.hazard_on, decel)
        found, self.found_t = self.found_t is not None, None
        if abs(v) > HOLD_MPS:
            self.hard_t = None if found else self.hard_t    # it drives: no hard stop of which this app knows
            self.held = False
            self.hard_t = t if new else self.hard_t
        elif self.after_stop == "hold" and self.hard_t is not None and t - self.hard_t <= HARD_STOP_S:
            self.held = True
        new = new or self.held
        if new != self.hazard_on:
            self.hazard_on = new
            self.hazard_requested = new
            self.off_t = self.off_t if new else t
            self.lit = False
            out.append(Note({"event": "decision", "hazard": new, "v": v, "a": a, "decel": decel, "trigger": path, "t": t}))
            out.append(Actuate(new))
        elif found and (self.ended or not self.held):       # its own from here, whatever the one who made it still does
            out.append(Actuate(True))
        return out

    def on_actuated(self, value: bool, result: str, t: float) -> List[Action]:
        if result not in ACTUATE_RESULTS or result == "none":
            raise ValueError("not an Actuate outcome: %r" % result)
        self.actuate_result = result
        again = self.off_again and result != "ok"
        self.off_again = False
        note = Note({"event": "actuate", "value": value, "result": result, "t": t})
        return [note, Actuate(False, wait_s=STOP_RETRY_S)] if again else [note]

    def on_light(self, path: str, value: Any, t: float) -> List[Action]:
        """The light as its provider reports it, wanted for after_stop "hold" only: off, after it was on for the held
        request or for one that was found, is the driver's doing, and the next input ends the request."""
        if (self.held or self.found_t is not None) and self.lit and value is False:
            self.held, self.hard_t = False, None
        self.lit = value is True
        return [Note({"event": "light", "path": path, "value": value, "t": t})]

    def on_monitor(self, path: str, value: Any, t: float) -> List[Action]:
        """Display only: the returned record is the sole effect."""
        note = self.display.update(path, value)
        note.record["t"] = t
        return [note]

    def on_heartbeat(self, t: float) -> List[Action]:
        asks = self._release_if_blind(t)
        if not asks and self._refused(t):
            asks = [Actuate(self.hazard_requested)]
        return self._beat(t) + asks

    def on_stop(self, t: float) -> List[Action]:
        """The last heartbeat, after the request is taken back: no other program does it once the app is gone. Refused, it
        is asked for once more before that heartbeat (on_actuated)."""
        self.stopping = True
        asks = self._release("stopping", t, t) if self.hazard_requested or self._refused(t) else []
        self.off_again = bool(asks)
        return asks + self._beat(t)

    # -- derived -------------------------------------------------------------------------------

    def _beat(self, t: float) -> List[Action]:
        self.seq += 1
        rec = self.record(t)
        leaves = tuple((BRANCH + "." + leaf, rec[prop], dt) for prop, leaf, dt in LEAVES)
        counts = {p: self.inputs[p].count for p in INPUTS}
        return [Publish(leaves), Note({"event": "heartbeat", "record": rec, "inputs_received": counts, "t": t})]

    def _refused(self, t: float) -> bool:
        """The last request was refused and is still worth repeating: "off" no longer once OFF_ASKED_S has passed."""
        return self.actuate_result not in ("none", "ok") and (self.hazard_requested or t - self.off_t <= OFF_ASKED_S)

    def _release(self, why: str, t: float, since: float) -> List[Action]:
        self.off_t = since
        self.hazard_on = self.hazard_requested = self.held = False
        self.hard_t = self.found_t = None
        return [Note({"event": "release", "why": why, "t": t}), Actuate(False)]

    def _release_if_blind(self, t: float) -> List[Action]:
        """The standing request taken back once an input is older than INPUTS_LOST_S; else nothing."""
        if not self.hazard_requested:
            return []
        since = t if self.found_t is None else self.found_t          # an input that never came is as old as the finding
        last = min(since if s.t is None else s.t for s in self.inputs.values())
        return self._release("inputs-lost", t, last) if t - last > INPUTS_LOST_S else []

    def _fresh(self, t: float) -> bool:
        for p in INPUTS:
            s = self.inputs[p]
            if s.value is None or s.t is None or t - s.t > INPUT_DEADLINE_S:
                return False
        return True

    def state(self, t: float) -> str:
        """Lifecycle state from the app's own process and its own inputs only."""
        if self.stopping:
            return "stopping"
        if not self.subscribed:
            return "starting"
        if not self._fresh(t) or self.actuate_result not in ("none", "ok"):
            return "degraded"
        return "running"

    def record(self, t: float) -> Dict[str, Any]:
        """The AppState record at the current seq."""
        if self.seq < 1:
            raise ValueError("no heartbeat yet: seq starts at 1")
        return {
            "schema_version": SCHEMA_VERSION,
            "app": APP_NAME,
            "app_version": self.app_version,
            "image_id": self.image_id,
            "seq": self.seq,
            "state": self.state(t),
            "hazard_requested": self.hazard_requested,
            "actuate_result": self.actuate_result,
        }
