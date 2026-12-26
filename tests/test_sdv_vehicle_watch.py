"""test_sdv_vehicle_watch.py -- which ended part of the vehicle is started again, and when (sdv/vehicle/vehicle_watch.py), on a clock of the test's
own. Whole runs, with the part `watch` as a process: tests/test_sdv_vehicle.py."""
import importlib.util
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

import pytest

REPO = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("sdv_vehicle_watch", REPO / "sdv" / "vehicle" / "vehicle_watch.py")
assert _spec is not None and _spec.loader is not None
vw: Any = importlib.util.module_from_spec(_spec)
sys.modules["sdv_vehicle_watch"] = vw
_spec.loader.exec_module(vw)


class Fake:
    """The vehicle's parts: which run, and what becomes of a start."""

    def __init__(self, *parts: str) -> None:
        self.now = 1000.0
        self.up: Dict[str, Optional[bool]] = {p: True for p in parts}
        self.asked: List[int] = []
        self.left_out: Set[str] = set()
        self.starts: List[Any] = []
        self.gone: List[str] = []
        self.dies: Set[str] = set()          # it starts and has ended by the next look
        self.raises: Set[str] = set()
        self.silent: Set[str] = set()        # it runs and never comes up
        self.away: Dict[str, str] = {}
        self.last: Dict[str, str] = {}
        self.early_until: Dict[str, float] = {}
        self.blameless: Set[str] = set()
        self.asks = 0.0                      # how long a question to a board takes
        self.questions: List[float] = []

    def there(self, part: str) -> Optional[bool]:
        return self.up[part]

    def ended(self, part: str) -> str:
        return "it ended with exit status 1"

    def final(self, part: str) -> str:
        return self.last.get(part, "")

    def board_away(self, part: str) -> str:
        self.questions.append(self.now)
        self.now += self.asks
        return self.away.get(part, "")

    def early(self, part: str) -> float:
        return max(0.0, self.early_until.get(part, 0.0) - self.now)

    def not_its_own(self, part: str) -> bool:
        return part in self.blameless

    def went(self, part: str) -> None:
        self.gone.append(part)

    def restart(self, part: str) -> None:
        self.starts.append((part, self.now))
        if part in self.raises:
            raise RuntimeError("no")
        self.up[part] = part not in self.dies

    def clear(self, part: str) -> None:
        self.up[part] = False

    def is_up(self, part: str, age: float) -> bool:
        return part not in self.silent


class Run:
    def __init__(self, *parts: str, noted: Optional[Dict[str, Any]] = None) -> None:
        self.v, self.notes = Fake(*parts), dict(noted or {})
        self.said: List[str] = []
        self.w = vw.Watch(self.v, parts, dict(self.notes), self.keep, self.said.append, 120.0, 180.0, lambda: self.v.now)

    def keep(self, doc: Dict[str, Any]) -> None:
        self.notes = doc

    def go(self, seconds: float) -> None:
        for _ in range(int(seconds / 0.5)):
            self.w.look()
            self.v.now += 0.5

    def times(self, part: str) -> List[float]:
        return [t for p, t in self.v.starts if p == part]

    def word(self, part: str) -> str:
        return str(self.notes.get(part, {}).get("word", ""))


def test_a_part_that_ended_is_started_at_once_and_no_other() -> None:
    r = Run("feed", "backup")
    r.go(5)
    assert r.v.starts == [] and r.notes == {}
    r.v.up["feed"] = False
    r.go(5)
    assert r.v.starts == [("feed", 1005.0)] and r.v.gone == ["feed"]
    assert r.notes == {"feed": {"word": "", "tries": 1, "times": 1}}
    assert r.said[0] == "feed has ended: it ended with exit status 1" and r.said[-1] == "feed runs again"


@pytest.mark.parametrize("how", ["dies", "raises"])
def test_one_that_ends_at_every_start_has_ten_tries_and_stays_down(how: str) -> None:
    r = Run("feed", "backup")
    getattr(r.v, how).add("feed")
    r.v.up["feed"] = False
    r.go(600)
    t = r.times("feed")
    assert [b - a for a, b in zip(t, t[1:])] == [1.0, 2.0, 4.0, 8.0, 16.0, 16.0, 16.0, 16.0, 16.0]
    assert r.notes["feed"] == {"word": "spent", "tries": 10, "times": 10} and r.v.left_out == {"feed"}
    assert sum("stays down" in ln for ln in r.said) == 1
    r.v.up["backup"] = False                                  # the watch of the others goes on
    r.go(2)
    assert len(r.times("backup")) == 1


def test_a_minute_that_held_gives_the_tries_anew_and_a_shorter_one_does_not() -> None:
    r = Run("feed")
    for _ in range(3):
        r.v.up["feed"] = False
        r.go(50)
    assert r.notes["feed"]["tries"] == 3
    r.go(20)
    assert r.notes["feed"] == {"word": "", "tries": 0, "times": 3}
    r = Run("feed")
    for _ in range(12):
        r.v.up["feed"] = False
        r.go(40)
    assert r.word("feed") == "spent" and len(r.v.starts) == 10


def test_what_cannot_be_told_to_have_ended_is_left_alone() -> None:
    r = Run("agent")
    r.v.up["agent"] = None
    r.go(60)
    assert r.v.starts == [] and r.said == []


def test_a_part_whose_board_is_away_waits_without_a_try() -> None:
    r = Run("bridge")
    r.v.up["bridge"], r.v.away["bridge"] = False, "the Pi 5 does not answer"
    r.go(3600)
    assert r.v.starts == [] and r.word("bridge") == "waits" and sum("does not answer" in ln for ln in r.said) == 1
    del r.v.away["bridge"]
    r.v.dies.add("bridge")                                    # its port is open, and its boot is not complete
    r.go(170)
    assert len(r.v.starts) > 10 and r.word("bridge") == "again"
    r.v.dies.clear()
    r.go(30)
    assert r.word("bridge") == "" and r.v.up["bridge"]
    r.v.dies.add("bridge")
    r.v.up["bridge"] = False
    r.go(600)
    assert r.word("bridge") == "spent", "a board that has answered for long excuses nothing"


def test_a_board_that_goes_and_comes_again_gives_a_spent_part_its_tries_anew() -> None:
    r = Run("bridge", "feed")
    r.v.dies.update(("bridge", "feed"))                       # the port answers, and the bridge never comes up
    r.v.up.update(bridge=False, feed=False)
    r.go(600)
    n = len(r.times("bridge"))
    assert r.word("bridge") == r.word("feed") == "spent"
    r.v.away["bridge"] = "the Pi 5 does not answer"
    r.go(30)
    assert r.word("bridge") == "waits" and len(r.times("bridge")) == n
    r.v.away.clear()
    r.v.dies.clear()
    r.go(30)
    assert r.v.up["bridge"] and r.word("bridge") == "" and len(r.times("bridge")) == n + 1
    assert r.word("feed") == "spent" and not r.v.up["feed"], "a part that needs no board stays down"


def test_an_end_that_is_not_the_parts_own_costs_it_no_try() -> None:
    r = Run("drive")
    r.v.blameless.add("drive")
    for _ in range(40):
        r.v.up["drive"] = False
        r.go(20)
    assert r.v.up["drive"] and len(r.v.starts) == 40
    r.v.blameless.clear()
    r.v.dies.add("drive")
    r.v.up["drive"] = False
    r.go(300)
    assert r.word("drive") == "spent" and len(r.v.starts) == 49


def test_a_board_that_flaps_makes_no_flood_of_starts_or_lines() -> None:
    """An end that costs no try still doubles the wait: the wait begins anew when the part has held for a minute, like its tries."""
    for part in ("drive", "bridge"):
        r = Run(part)
        r.v.dies.add(part)
        r.v.up[part] = False
        r.v.blameless.add(part)
        for n in range(1800):
            r.v.away = {part: "it is down"} if n % 2 else {}
            r.go(2)
        assert 3600 / 16 / 2 < len(r.v.starts) <= 3600 / 16 + 5 and len(r.said) < 8 * len(r.v.starts), part
        r.v.dies.clear()
        r.v.away.clear()
        r.go(120)
        assert r.v.up[part] and r.word(part) == ""
        at = r.v.now
        r.v.up[part] = False
        r.go(3)
        assert r.times(part)[-1] == at, "the first end after a minute that held is mended at once"


def test_each_reason_of_one_loss_is_said_once_and_the_note_has_the_last() -> None:
    r = Run("bridge")
    r.v.up["bridge"] = False
    for why in ("the Pi 5 does not answer", "adb does not reach the Pi 5", "the Pi 5 does not answer"):
        r.v.away["bridge"] = why
        r.go(30)
        assert r.notes["bridge"] == {"word": "waits", "tries": 0, "times": 0, "why": why}
    assert [ln for ln in r.said if ln.endswith("it is started when that is over")] == [
        "bridge: the Pi 5 does not answer, it is started when that is over"], "one loss, one fault"
    assert [ln for ln in r.said if "adb does not reach" in ln] == ["bridge: now adb does not reach the Pi 5"]


def test_an_end_that_comes_of_a_board_is_no_fault_of_the_parts() -> None:
    r = Run("bridge", "drive", "feed")
    r.v.up.update(bridge=False, drive=False, feed=False)
    r.v.away["bridge"] = "the Pi 5 does not answer"
    r.v.blameless.add("drive")                                # vcan0 went, and is there again
    r.go(2)
    assert [ln for ln in r.said if " has ended: " in ln] == ["feed has ended: it ended with exit status 1"]
    assert sum(" ended for a cause outside it: " in ln for ln in r.said) == 2


class Hangs:
    def __init__(self) -> None:
        self.now, self.said = 0.0, []  # type: ignore[var-annotated]
        self.w = vw.Hangs(self.said.append, lambda: self.now)

    def go(self, looks: int, **found: str) -> None:
        for _ in range(looks):
            self.w.look(found)
            self.now += vw.HANG_LOOK_S


def test_a_part_that_hangs_is_said_once_after_three_looks_and_its_return_after_a_minute() -> None:
    h = Hangs()
    h.go(10, feed="", backup="")
    h.go(2, feed="does not work: it was halted", backup="")
    h.go(1, feed="", backup="")
    assert h.said == [], "two looks are none"
    h.go(100, feed="does not work: it was halted", backup="")
    assert h.said == ["feed does not work: it was halted"] and h.w.told == {"feed"}
    h.go(5, feed="", backup="")
    assert len(h.said) == 1
    h.go(2, feed="", backup="")
    assert h.said[1:] == ["feed works again"] and h.w.told == set()


def test_a_part_that_hangs_now_and_then_makes_no_flood() -> None:
    h = Hangs()
    for _ in range(100):
        h.go(3, feed="does not work: x")
        h.go(3, feed="")
    assert h.said == ["feed does not work: x"]


def test_a_look_that_judges_nothing_neither_begins_nor_ends_a_loss() -> None:
    h = Hangs()
    h.go(2, feed="does not work: x")
    h.go(5)                                                   # the databroker is down: that has its own record
    h.go(2, feed="does not work: x")
    assert h.said == []
    h.go(1, feed="does not work: x")
    h.go(20)
    assert h.said == ["feed does not work: x"]


def test_a_loss_that_comes_again_after_a_start_is_said_again() -> None:
    """`runs again` ends the loss on record, so one that goes on in the new process is another."""
    h, r = Hangs(), Run("feed")
    r.w.runs_again = h.w.drop
    h.go(5, feed="does not work: x")
    r.v.up["feed"] = False
    r.go(5)
    assert r.said[-1] == "feed runs again" and h.w.told == set()
    h.go(2, feed="does not work: x")
    assert h.said == ["feed does not work: x"]
    h.go(1, feed="does not work: x")
    assert h.said == ["feed does not work: x"] * 2
    h.go(3, bridge="is away: x")
    h.w.drop("bridge")
    assert h.w.away == set()


def test_a_loss_that_was_said_while_the_part_ran_is_not_said_again_at_its_end() -> None:
    r = Run("bridge")
    r.w.said_away.add("bridge")
    r.v.up["bridge"], r.v.away["bridge"] = False, "the Pi 5 does not answer"
    r.go(30)
    assert not any(ln.endswith("it is started when that is over") for ln in r.said) and r.word("bridge") == "waits"


def test_the_wait_to_the_next_question_counts_from_the_end_of_the_last() -> None:
    r = Run("bridge")
    r.v.up["bridge"], r.v.away["bridge"], r.v.asks = False, "adb does not reach the Pi 5", 7.0
    r.go(40)
    q = r.v.questions
    assert len(q) > 5 and all(b - a >= 7.0 + vw.BOARD_LOOK_S for a, b in zip(q, q[1:]))


def test_what_up_left_is_taken_over() -> None:
    for word in ("waits", "again"):
        r = Run("bridge", noted={"bridge": {"word": word, "tries": 0, "times": 0}})
        r.v.up["bridge"] = False
        r.go(3)
        assert len(r.v.starts) == 1 and r.word("bridge") == ""


def test_the_connectors_starts_are_spaced() -> None:
    source = (REPO / "sdv" / "connector" / "limits.py").read_text(encoding="utf-8")
    (spacing,) = re.findall(r"^START_SPACING_S\b[^=\n]*= (\d+)", source, re.M)
    assert vw.SPACED["connector"] > int(spacing)
    r = Run("connector")
    r.v.dies.add("connector")
    r.v.up["connector"] = False
    r.go(600)
    t = r.times("connector")
    assert len(t) == 5 and min(b - a for a, b in zip(t, t[1:])) >= vw.SPACED["connector"]


def test_the_budget_is_the_keepers() -> None:
    source = (REPO / "sdv" / "cpp" / "keeper" / "sdv_stack_keeper.cpp").read_text(encoding="utf-8")
    want = {"TRIES": vw.TRIES, "WAIT_MAX_NS": vw.WAIT_MAX_S, "SETTLED_NS": vw.SETTLED_S}
    for name, value in want.items():
        (got,) = re.findall(r"constexpr [\w:]+ %s = (\d+)" % name, source)
        assert int(got) == value, name


def test_a_part_that_says_it_is_over_is_not_started() -> None:
    r = Run("keeper")
    r.v.up["keeper"], r.v.last["keeper"] = False, "it gave the databroker up"
    r.go(60)
    assert r.v.starts == [] and r.word("keeper") == "spent" and "it gave the databroker up, it stays down" in r.said[-1]


def test_one_that_runs_and_does_not_come_up_is_ended_and_tried_again() -> None:
    r = Run("display")
    r.v.up["display"] = False
    r.v.silent.add("display")
    r.go(119)
    assert len(r.v.starts) == 1
    r.go(10)
    assert len(r.v.starts) == 2


def test_nothing_is_started_once_it_was_asked_to_end() -> None:
    r = Run("feed")
    r.v.up["feed"] = False
    r.v.asked.append(15)
    r.go(10)
    assert r.v.starts == []


def test_a_part_that_may_not_start_yet_waits_in_silence_and_spends_no_try() -> None:
    r = Run("connector", noted={"connector": {"word": vw.AGAIN, "tries": 0, "times": 0}})
    r.v.up["connector"] = False
    r.v.early_until["connector"] = r.v.now + 90
    for _ in range(80):
        r.v.now += 1
        r.w.look()
    assert not r.v.starts and not r.said
    for _ in range(12):
        r.v.now += 1
        r.w.look()
    assert len(r.v.starts) == 1 and r.said == ["connector is started again, try 1 of 10", "connector runs again"], r.said
