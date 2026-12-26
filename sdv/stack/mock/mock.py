# mock.py -- the actuation behaviour the slice's mock provider serves (sdv/stack)
#
# Project-written. Mounted read-only over the pinned mock-provider image's own /mock/mock.py, so
# the provider mocks exactly one datapoint: the hazard-light actuator. The image's sample file also
# animates Vehicle.Speed, which would make the mock provider a second writer of a signal the CAN
# provider owns; replacing the file is how the one-writer-per-signal rule is kept (the run's
# attribution table lists this file's paths as the mock provider's write set, and sdv/stack's
# tests read the paths from this file).
#
# Behaviour: every actuator target the databroker reports is copied to the current value
# unchanged. Nothing else is mocked. The start value is what is asked for, if the databroker holds
# a request; else the light as the databroker has it; else off. A start value of its own would read
# as somebody's switch-off to an app that holds the light.
#
# The light is written again, unchanged, once in REPEAT_S. The databroker gives back the time a write arrived,
# so a value written on change alone has no age that says anything: a lamp that has been on for a minute and a provider that
# has been dead for a minute look alike. With the repeat, the stamp is the provider's last sign of life. The repeat is made
# in the loop that also carries out the requests: one that hangs stops it, and it never follows a newer value.
#
# A request lasts as long as the application that may make it lives. That one takes its request back itself when it
# is stopped; killed, it leaves the target as it was. So while the light is on by a request, the application's heartbeat is
# looked at: SILENT_S without a new one and the light goes off, by the same way as a request for off. The target is not
# written: only the application may (rule P5 of sdv/vssauth/access.py). The next one that starts finds it and judges it, and the
# light comes on again only when that one asks. A light that is on without a target is the driver's and is left alone.
# The silence is counted from look to look on the monotonic clock, so a time in which this program or the databroker stood
# still counts for next to nothing. Only at the start it comes from the databroker's stamp.
#
# The provider itself keeps running, and serves nothing, once a stream or a write of its own has
# failed. Here it ends then, with status 1, so that whoever started it sees it and starts it again.
#
# The DSL is the mock provider's own (lib.dsl, lib.trigger inside the image); this file is only
# ever imported there.

import functools
import os
import sys
import threading
import time
import traceback

from kuksa_client.grpc import VSSClient  # type: ignore[import-not-found]
from lib.dsl import (  # type: ignore[import-not-found]
    create_behavior,
    create_event_trigger,
    create_set_action,
    mock_datapoint,
)
from lib.trigger import EventType  # type: ignore[import-not-found]
from lib.types import Event  # type: ignore[import-not-found]

LIGHT = "Vehicle.Body.Lights.Hazard.IsSignaling"
REPEAT_S = 1.0           # the apps' heartbeat period; the feeders of the cluster take a light 5 s old as not known
BEAT = "Vehicle.DualVm.AppState.HardBrakeHazard.Seq"     # counted up by each heartbeat, one a second
SILENT_S = 4.0           # design: 5 s after its reason, less a look, a turn of the provider's loop and the calls; three heartbeats may be missed
LOOK_S = 0.25            # design: how often the heartbeat is looked at while the light is on
written = {}             # the last write of the light: its data point and when
beat = {"stamp": None, "silent": 0.0, "looked": 0.0}    # the last heartbeat seen, how long there has been none, the last look


def give_up(why):
    if sys.exc_info()[0] is not None:
        traceback.print_exc()
    print("mock: %s: ending" % why, file=sys.stderr, flush=True)
    os._exit(1)


def stamp_of(point):
    return None if point is None else (point.value, point.timestamp)


def start_value():
    host, _, port = os.environ.get("VDB_ADDRESS", "127.0.0.1:55555").rpartition(":")
    with VSSClient(host, int(port)) as client:
        last = client.get_current_values([BEAT]).get(BEAT)
        beat.update(stamp=stamp_of(last), looked=time.monotonic())
        if last is not None and last.timestamp is not None:
            beat["silent"] = max(0.0, time.time() - last.timestamp.timestamp())
        for read in (client.get_target_values, client.get_current_values):
            held = read([LIGHT]).get(LIGHT)
            if held is not None and held.value is not None:
                asked, held_on = read == client.get_target_values, held.value
                return held_on and not (asked and beat["silent"] >= SILENT_S)       # not for an application that has ended
    return False


def ends_with_its_stream(subscribe):
    @functools.wraps(subscribe)
    def stream(*args, **kwargs):
        try:
            yield from subscribe(*args, **kwargs)
        except Exception:
            give_up("the databroker's stream failed")
        give_up("the databroker's stream ended")
    return stream


def read_and_dropped(subscribe):
    """The provider keeps each event of a stream until a behaviour asks for it, and none asks for the light's own value."""
    @functools.wraps(subscribe)
    def stream(*args, **kwargs):
        for _ in subscribe(*args, **kwargs):
            yield from ()
    return stream


def ends_when_refused(write):
    @functools.wraps(write)
    def checked(client, updates, **kwargs):
        try:
            write(client, updates, **kwargs)
        except Exception:
            give_up("the databroker did not take the light's value")
        if LIGHT in updates:
            written.update(point=updates[LIGHT], at=time.monotonic())
    return checked


def is_silent(client):
    """One look at the application's heartbeat: whether there has been none for SILENT_S."""
    try:
        stamp = stamp_of(client.get_current_values([BEAT]).get(BEAT))
    except Exception:
        give_up("the application's heartbeat cannot be read")
    now = time.monotonic()
    beat["silent"] = 0.0 if stamp != beat["stamp"] else beat["silent"] + min(now - beat["looked"], 2 * LOOK_S)
    beat.update(stamp=stamp, looked=now)
    return beat["silent"] >= SILENT_S


def is_asked_for(client):
    try:
        target = client.get_target_values([LIGHT]).get(LIGHT)
    except Exception:
        give_up("the light's target cannot be read")
    return target is not None and target.value is True


def judge(context):
    """Before the loop looks for a request: the newest one alone counts, and none of an application that has ended."""
    asked = [e for e in list(context.pending_event_list) if e.name == EventType.ACTUATOR_TARGET.value and e.path == LIGHT]
    for old in asked[:-1]:              # the loop would carry the newest out first and the older one after it
        context.pending_event_list.remove(old)
    if asked:
        # "on" of an application that has ended: what the stream begins with is the target as it was left. "off" while the target
        # is on: the older one of two that crossed in the turn before
        if is_silent(context.client) if asked[-1].value else is_asked_for(context.client):
            context.pending_event_list.remove(asked[-1])
        return
    lit = written and written["point"].value is True
    if lit and time.monotonic() - beat["looked"] >= LOOK_S and is_silent(context.client) and is_asked_for(context.client):
        print("mock: no heartbeat of the application for %.0f s: its request ends" % SILENT_S, file=sys.stderr, flush=True)
        context.pending_event_list.append(Event(EventType.ACTUATOR_TARGET.value, LIGHT, False))


def repeat(context):
    """The behaviour's condition, which the provider's loop asks for at each turn: always true."""
    judge(context)
    if written and time.monotonic() - written["at"] >= REPEAT_S:
        context.client.set_current_values({LIGHT: written["point"]})
    return True


VSSClient.subscribe_target_values = ends_with_its_stream(VSSClient.subscribe_target_values)
VSSClient.subscribe_current_values = read_and_dropped(ends_with_its_stream(VSSClient.subscribe_current_values))
VSSClient.set_current_values = ends_when_refused(VSSClient.set_current_values)
threading.excepthook = lambda args: (threading.__excepthook__(args), give_up("a thread of the provider failed"))

mock_datapoint(
    path="Vehicle.Body.Lights.Hazard.IsSignaling",
    initial_value=start_value(),
    behaviors=[
        create_behavior(
            trigger=create_event_trigger(EventType.ACTUATOR_TARGET),
            action=create_set_action("$event.value"),
            condition=repeat,
        )
    ],
)
