"""The lamp's stand-in (sdv/stack/mock/mock.py), with stand-ins for the mock provider's DSL and kuksa-client: what it
starts with, that it writes the light again every second, that it ends when it can no longer serve the light, and that a
request ends with the application that made it.

Does not demonstrate: the provider's image, which has its own copies of both; tests/test_sdv_vssauth.py kills the real
application beside it, on request.
"""
from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

import pytest

MOCK = Path(__file__).resolve().parents[1] / "sdv" / "stack" / "mock" / "mock.py"
LIGHT = "Vehicle.Body.Lights.Hazard.IsSignaling"

STANDS_IN = '''
import runpy, sys, threading, time, types
target, current, reachable, then = %r
class Client:
    def __init__(self, host, port): assert (host, port) == ("127.0.0.1", 55561)
    def __enter__(self):
        if not reachable: raise ConnectionError("no databroker")
        return self
    def __exit__(self, *a): pass
    def get_target_values(self, paths): return {p: target for p in paths}
    def get_current_values(self, paths): return {p: current if p.endswith("IsSignaling") else None for p in paths}
    def subscribe_target_values(self, points):
        yield "one"
        if then == "failed": raise ConnectionError("gone")
    def subscribe_current_values(self, points):
        yield "one"
    def set_current_values(self, values):
        if then == "refused" or (then == "refused later" and writes): raise ConnectionError("no")
        writes.append(dict(values))
def module(name, **what):
    m = types.ModuleType(name); m.__dict__.update(what); sys.modules[name] = m
made, writes, clock = [], [], [100.0]
time.monotonic = lambda: clock[0]
module("kuksa_client"); module("kuksa_client.grpc", VSSClient=Client)
module("lib"); module("lib.trigger", EventType=types.SimpleNamespace(ACTUATOR_TARGET=types.SimpleNamespace(value="actuator_target")))
module("lib.types", Event=lambda *a: a)
module("lib.dsl", create_behavior=lambda **k: k, create_event_trigger=lambda x: x, create_set_action=lambda x: x,
       mock_datapoint=lambda **k: made.append(k))
runpy.run_path(%r)
print("start", made[0]["path"], made[0]["initial_value"], flush=True)
c = Client("127.0.0.1", 55561)
if then in ("ended", "failed"):
    print("got", next(c.subscribe_target_values([])), flush=True)
    list(c.subscribe_target_values([]))
if then == "refused": c.set_current_values({})
if then == "thread":
    t = threading.Thread(target=lambda: 1 / 0); t.start(); t.join()
if then.startswith("lit") or then == "refused later":
    turn, context = made[0]["behaviors"][0]["condition"], types.SimpleNamespace(client=c, pending_event_list=[])
    assert turn(context) and not writes, "nothing to repeat yet"
    c.set_current_values({%r: types.SimpleNamespace(value="off")})
    for at, new in ((100.5, "on"), (101.4, None), (101.5, None), (102.4, None), (109.0, None)):
        clock[0] = at
        if new: c.set_current_values({%r: types.SimpleNamespace(value=new)})
        assert turn(context) is True
        print("%%.1f" %% at, [v.value for w in writes for v in w.values()], flush=True)
    print("held", list(c.subscribe_current_values([])), flush=True)
print("still here", flush=True)
'''


class _Held:
    def __init__(self, value):
        self.value = value

    def __repr__(self):
        return "types.SimpleNamespace(value=%r)" % (self.value,)


def run(target=None, current=None, reachable=True, then=""):
    code = STANDS_IN % ((target, current, reachable, then), str(MOCK), LIGHT, LIGHT)
    return subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60,
                          env={"VDB_ADDRESS": "127.0.0.1:55561", "SYSTEMROOT": "C:\\Windows"})


@pytest.mark.parametrize("target, current, starts", [
    (None, None, False), (_Held(None), _Held(None), False), (None, _Held(True), True), (None, _Held(False), False),
    (_Held(True), _Held(False), True), (_Held(False), _Held(True), False)],
    ids=["empty", "no-values", "lit", "dark", "asked-on", "asked-off"])
def test_the_light_starts_as_it_was_asked_for_or_as_it_is(target, current, starts):
    """On the old file it started off over a light that an app held on, which that app read as the driver's switch-off."""
    out = run(target, current)
    assert out.returncode == 0 and out.stdout.splitlines() == ["start %s %s" % (LIGHT, starts), "still here"], out.stderr


@pytest.mark.parametrize("then", ["ended", "failed", "refused", "thread"])
def test_the_provider_ends_when_it_can_no_longer_serve_the_light(then):
    out = run(then=then)
    assert out.returncode == 1 and "still here" not in out.stdout and "mock: " in out.stderr
    assert ("Traceback" in out.stderr) is (then != "ended")


def test_the_light_is_written_again_every_second_in_the_providers_own_loop():
    """The databroker's stamp is the arrival of the last write. The current value's stream ends the provider here
    (it has no more items), after which nothing of it is left for the provider to keep."""
    out = run(then="lit")
    assert out.stdout.splitlines()[1:] == [
        "100.5 ['off', 'on']", "101.4 ['off', 'on']", "101.5 ['off', 'on', 'on']", "102.4 ['off', 'on', 'on']",
        "109.0 ['off', 'on', 'on', 'on']"], out.stderr
    assert out.returncode == 1 and "stream ended" in out.stderr


def test_a_repeat_that_is_refused_ends_the_provider_too():
    out = run(then="refused later")
    assert out.returncode == 1 and "did not take the light's value" in out.stderr and "101" not in out.stdout


def test_the_provider_does_not_start_without_a_databroker():
    out = run(reachable=False)
    assert out.returncode == 1 and "start" not in out.stdout


# --- a request ends with the application that made it ---------------------------------------------------------

LIFE = r'''
import datetime, runpy, sys, time, types
from collections import namedtuple
mock, steps, until = %r
LIGHT, BEAT = "Vehicle.Body.Lights.Hazard.IsSignaling", "Vehicle.DualVm.AppState.HardBrakeHazard.Seq"
Event = namedtuple("Event", "name path value")
Point = namedtuple("Point", "value timestamp")
now = [1000.0]                          # a wall clock and a monotonic one that go together, but for "step"
step = [0.0]
time.monotonic = lambda: round(now[0], 3)
time.time = lambda: round(now[0] + step[0], 3)
held = {"target": None, "light": None, "beat": None}
pending, lamp = [], {"value": None}
def point(value): return Point(value, datetime.datetime.fromtimestamp(time.time(), datetime.timezone.utc))
class Client:
    def __init__(self, host, port): pass
    def __enter__(self): return self
    def __exit__(self, *a): pass
    def get_target_values(self, paths): return {p: held["target"] for p in paths}
    def get_current_values(self, paths): return {p: held["beat" if p == BEAT else "light"] for p in paths}
    def subscribe_target_values(self, points): yield {}
    def subscribe_current_values(self, points): yield {}
    def set_current_values(self, values): held["light"] = point(values[LIGHT].value)
def module(name, **what):
    m = types.ModuleType(name); m.__dict__.update(what); sys.modules[name] = m
made = []
module("kuksa_client"); module("kuksa_client.grpc", VSSClient=Client); module("lib")
module("lib.types", Event=Event)
module("lib.trigger", EventType=types.SimpleNamespace(ACTUATOR_TARGET=types.SimpleNamespace(value="actuator_target")))
module("lib.dsl", create_behavior=lambda **k: k, create_event_trigger=lambda x: x, create_set_action=lambda x: x,
       mock_datapoint=lambda **k: made.append(k))
def feed(value):                        # upstream's DataPoint.set_value and _set_datapoint
    if lamp["value"] != value:
        lamp["value"] = value
        client.set_current_values({LIGHT: Point(value, None)})
def start():
    global client, turn
    made.clear(); pending.clear()
    runpy.run_path(mock)
    client, turn = Client("", 0), made[0]["behaviors"][0]["condition"]
    pending.extend([Event("actuator_target", LIGHT, held["target"].value)] if held["target"] else [])     # the stream's first response
    lamp["value"] = None
    feed(made[0]["initial_value"])
def ask(value):
    held["target"] = point(value); pending.append(Event("actuator_target", LIGHT, value))
start()
app, seq, frozen, shown, t, late = True, 0, False, None, 0.0, False
while t <= until + 1e-6:
    for what in [w for at, w in steps if abs(at - t) < 0.01]:
        if what == "kill": app = False
        elif what == "start": app, seq = True, 1; held["beat"] = point(seq)
        elif what == "ask": ask(True)
        elif what == "ask off": ask(False)
        elif what == "provider": start()
        elif what == "late on": late = True
        elif what == "driver": held["light"] = point(True); held["target"] = None; start()
        elif what == "hold": frozen = True
        elif what == "go on": frozen = False
        elif what == "clock": step[0] += 3600.0
    if app and abs(t - round(t)) < 0.01 and not (frozen and t %% 1):
        seq += 1; held["beat"] = point(seq)
    if not frozen:                      # one turn of upstream's main loop: the last event first, one a turn
        assert turn(types.SimpleNamespace(client=client, pending_event_list=pending)) is True
        if late: ask(True); late = False                        # between the condition and the trigger
        mine = [e for e in pending if e.name == "actuator_target"]
        if mine: pending.remove(mine[-1]); feed(mine[-1].value)
    if held["light"].value != shown:
        shown = held["light"].value; print(round(t, 1), shown, flush=True)
    t = round(t + 0.1, 1); now[0] += 0.1
'''


def life(*steps, until=20.0):
    """[(when, the light)] of the provider's loop beside a databroker and an application that beats at each whole second."""
    out = subprocess.run([sys.executable, "-c", LIFE % ((str(MOCK), list(steps), until),)], capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    return [(float(a), ast.literal_eval(b)) for a, b in (line.split() for line in out.stdout.splitlines())]


def test_the_request_of_a_killed_application_ends_within_five_seconds():
    for killed in (4.0, 4.1, 4.5, 4.9):
        got = life((2.3, "ask"), (killed, "kill"))
        assert [v for _t, v in got] == [False, True, False] and got[1][0] == 2.3, got
        assert 3.0 < got[2][0] - killed < 5.0, got


def test_a_request_stands_as_long_as_its_application_beats():
    assert life((2.3, "ask"), until=60.0) == [(0.0, False), (2.3, True)]
    assert life((2.3, "ask"), (30.0, "ask off"), until=60.0) == [(0.0, False), (2.3, True), (30.0, False)]


def test_an_application_that_is_soon_back_keeps_the_light_on():
    """Killed and started again: the next one finds the request and judges it; the light does not go out meanwhile."""
    assert life((2.3, "ask"), (4.5, "kill"), (7.0, "start")) == [(0.0, False), (2.3, True)]


def test_after_the_end_the_light_comes_on_for_a_new_request_alone():
    got = life((2.3, "ask"), (4.5, "kill"), (12.0, "start"), (15.2, "ask"))
    assert [v for _t, v in got] == [False, True, False, True] and got[3][0] == 15.2


def test_a_provider_that_starts_meanwhile_counts_from_the_heartbeats_own_time():
    """The keeper starts the provider again at each renewal of the tokens. The target still says on, and its stream begins with it."""
    got = life((2.3, "ask"), (4.5, "kill"), (7.0, "provider"))
    assert got[:2] == [(0.0, False), (2.3, True)] and got[2][1] is False and got[2][0] - 4.5 < 5.0 and len(got) == 3
    got = life((2.3, "ask"), (4.5, "kill"), (12.0, "provider"))
    assert [v for _t, v in got] == [False, True, False], "the ended request came back"
    assert life((2.3, "ask"), (7.5, "provider"), until=30.0) == [(0.0, False), (2.3, True)]


def test_a_time_that_nobody_saw_is_no_silence():
    """The provider, the databroker or the whole computer stood still, or the clock was set: no heartbeat is missed by that."""
    assert life((2.3, "ask"), (5.3, "hold"), (14.4, "go on"), until=30.0) == [(0.0, False), (2.3, True)]
    assert life((2.3, "ask"), (5.3, "clock"), until=30.0) == [(0.0, False), (2.3, True)]


def test_the_drivers_light_is_left_alone():
    assert life((0.0, "kill"), (3.0, "driver"), until=30.0)[-1][1] is True


def test_of_two_requests_in_one_turn_the_newest_holds():
    assert life((2.3, "ask"), (4.2, "ask off"), (4.2, "ask"), until=10.0) == [(0.0, False), (2.3, True)]
    assert life((4.2, "ask"), (4.2, "ask off"), until=10.0) == [(0.0, False)]


def test_an_on_that_comes_while_an_off_is_taken_is_not_lost():
    """The trigger takes the newest request, and the older one is left for the next turn."""
    assert life((2.3, "ask"), (4.2, "ask off"), (4.2, "late on"), until=10.0) == [(0.0, False), (2.3, True)]
    for k in range(80, 95):                             # and in the turn in which the provider ends the request itself
        assert life((2.3, "ask"), (4.5, "kill"), (k / 10, "start"), (k / 10, "late on"), until=16.0)[-1][1] is True, k
