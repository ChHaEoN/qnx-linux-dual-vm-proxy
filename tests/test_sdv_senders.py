"""test_sdv_senders.py -- every sender of a value the twin connector gives an age (VALUE_MAX_AGE_PATHS, sdv/connector/limits.py)
writes it at least once a second while it has one, the gear of a whole drive included: a writer that wrote only on a change would
leave a value that is old and right, and the connector would send null for it.

The databroker's access list names the writers: the CAN provider, which forwards the frames of slice.dbc, and the ROS feeder. So the
senders are these two, and what puts frames on the bus: the model's log, the send policy the CARLA and Autoware recordings are
written with, the live CARLA feeder, and a recording that is played over and over.

Does not demonstrate: that a running provider forwards every frame, that Autoware's topics come at their rate, or any timing.
"""
import json
import re
import sys
from pathlib import Path

import test_sdv_carla as tsc
import test_sdv_feeder as tsf
import test_sdv_rosvss as tsr
import test_sdv_sim as tss

REPO = Path(__file__).resolve().parents[1]
for _d in ("vssauth", "connector", "vehicle", "showall"):
    if str(REPO / "sdv" / _d) not in sys.path:
        sys.path.append(str(REPO / "sdv" / _d))
import access  # noqa: E402
import limits  # noqa: E402
import showall  # noqa: E402
import vehicle  # noqa: E402

AGED = limits.VALUE_MAX_AGE_PATHS
SECOND_MS = 1000
MESSAGES = ("SliceDynamics", "SliceGear")          # slice.dbc's two


def gap(times, end):
    """The longest time without a frame, from 0 to `end`."""
    at = [0, *times, end]
    return max(b - a for a, b in zip(at, at[1:]))


def test_the_only_writers_of_these_values_are_the_two_below():
    assert set(access.SLOTS) | {access.SPEED} == AGED and len(AGED) == 6
    writers = {name for name, rights in access.ACCESS.items() if AGED & set(rights.get("provide", ()))}
    assert writers == {"kuksa-can-provider", "ros-vss-feeder"}, "a new writer needs a test here"
    assert all(AGED <= set(access.ACCESS[name]["provide"]) for name in writers)


def test_the_can_provider_forwards_every_frame_of_each_of_them_and_not_only_a_change():
    text = (REPO / "sdv" / "vss" / "overlay.vspec").read_text(encoding="utf-8")
    dbc = (REPO / "sdv" / "vss" / "slice.dbc").read_text(encoding="utf-8")
    message = {}
    for block in re.split(r"(?m)^(?=BO_ )", dbc)[1:]:
        for signal in re.findall(r"(?m)^ SG_ (\w+)", block):
            message[signal] = int(block.split()[1])
    for path in AGED:
        block = re.search(r"(?ms)^%s:\n(.*?)(?=^\S|\Z)" % re.escape(path), text)
        assert block, path
        mapping = block.group(1).partition("dbc2vss:")[2]
        assert re.findall(r"interval_ms: (\S+)", mapping) == ["0"] and re.findall(r"on_change: (\S+)", mapping) == ["false"], path
        period = re.search(r'(?m)^BA_ "GenMsgCycleTime" BO_ %d (\d+);' % message[re.findall(r"signal: (\w+)", mapping)[0]], dbc)
        assert period and 0 < int(period.group(1)) < SECOND_MS, path


@tss.NEEDS_CONTRACT
def test_the_models_log_repeats_both_messages_all_the_drive():
    trip = tss.trip(7)
    messages = tss.sigsim.model_messages(trip)
    assert {name for _t, name, _v in messages} == set(MESSAGES)
    for name in MESSAGES:
        assert gap([t for t, m, _v in messages if m == name], messages[-1][0]) < SECOND_MS
    held = max(b - a for a, b in zip(*(lambda c: (c, c[1:]))([0] + [t for t in range(1, len(trip.gear)) if trip.gear[t] != trip.gear[t - 1]])))
    assert held > 2 * SECOND_MS, "the drive holds a gear for longer than the bound, so the case is in it"


@tsc.NEEDS_CONTRACT
def test_the_send_policy_of_the_carla_and_autoware_recordings_repeats_both_messages():
    pol = tsc.policy()
    steps = tsc.times([i * pol.step_ms for i in range(200)])
    frames = tsc.sendpolicy.schedule(steps, pol)
    for name in (pol.dyn_msg, pol.gear_msg):
        assert gap([t for t, m, _i in frames if m == name], steps[-1][1] // tsc.MS) < SECOND_MS
    for name in ("carla/encode.py", "carla/encode010.py", "carla10/encode10.py"):
        assert "sendpolicy.schedule(" in (REPO / "sdv" / name).read_text(encoding="utf-8"), name


@tsc.NEEDS_CONTRACT
def test_the_live_feeder_sends_a_gear_that_holds_still():
    pol, sent, now = tsc.policy(), [], [0]
    s = tsf.live.Sender(pol, lambda cid, data: sent.append((now[0], cid)), clock_ns=lambda: now[0], realtime_ns=lambda: 0)
    frames = {pol.dyn_msg: (0x100, b"d" * 8), pol.gear_msg: (0x101, b"g" * 8)}          # the same values, step after step
    for ms in range(5 * SECOND_MS):
        now[0] = ms * tsc.MS
        if ms % pol.step_ms == 0:
            s.current(ms // pol.step_ms, now[0], frames, [])
        s.pump(now[0])
    for cid in (0x100, 0x101):
        assert gap([t // tsc.MS for t, c in sent if c == cid], 5 * SECOND_MS) < SECOND_MS


def test_a_replay_that_is_played_over_and_over_leaves_no_second_without_a_frame():
    log = "".join("(%.6f) vcan0 %s#00\n" % (100 + ms / 1000.0, cid) for ms in range(0, 2000, 10)
                  for cid, every in (("100", 20), ("101", 50)) if ms % every == 0)
    for module in (vehicle, showall):
        lines = module.looped(log, 3).splitlines()
        for cid in ("100", "101"):
            at = [float(ln[1:].partition(")")[0]) * 1000 for ln in lines if " %s#" % cid in ln]
            assert len(at) > 100 and gap(at, at[-1]) < SECOND_MS
    assert vehicle.PAUSE_S < 1


def test_the_ros_feeder_writes_every_message_though_nothing_changed():
    w, sink, _log = tsr._writer()
    for _ in range(3):
        for update in tsr._vehicle_updates():
            w.handle(update)
    written = json.loads(json.dumps(sink.paths()))
    assert {path: written.count(path) for path in AGED} == {path: 3 for path in AGED}
