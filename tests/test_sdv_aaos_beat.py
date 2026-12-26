"""The AAOS bridge's beat (sdv/aaos/vhal_core.py, THE BEAT): the sink tells the cockpit app which of its rows are current.

The VHAL holds a row's last value for ever and marks it available, so without the beat the app draws the speed, the gear
and the hazard of a sink that has stopped as live. Here: the text of the beat and its two ends (vhal_map.py and the
app's BridgeModel.kt) held equal; which rows it names, when and until when, on test_sdv_aaos's fake device, whose clock is
its own; and how long after a value's stamp the app can still show it, however slow the link is.

Every value is a design value or a made-up one; nothing is a result. What this does not show: that Android delivers the
broadcast to a receiver registered as not exported, or how long that takes.
"""
import json
import re

import pytest

from test_sdv_aaos import BEAT, DRIVE, GEARP, HAZARD, SPEED, SPEED_KMH, REPO, lost_shell, make, vc, vm
import vhal_sink as vs

KT = REPO / "sdv" / "aaos" / "cockpit-app" / "app" / "src" / "main" / "kotlin" / "sdv" / "cockpit"
ALL = "R1.R2.R3.R4.R5.R6"


def feed(sink, values=None, initial=False):
    for path, value in (DRIVE if values is None else values).items():
        sink.offer(path, value, initial=initial)


def names(dev):
    return [rows for _t, rows in dev.beats]


def run(sink, dev, seconds, values=None):
    """The source speaks at each tick for `seconds`; None: it says nothing."""
    for _ in range(round(seconds / vc.TICK_S)):
        dev.clock.t += vc.TICK_S
        if values is not None:
            feed(sink, values)
        sink.tick()


@pytest.fixture
def live():
    sink, dev, clock, logs = make()
    sink.start()
    feed(sink)
    sink.tick()
    return sink, dev, clock, logs


def test_the_two_ends_name_the_same_channel():
    model = (KT / "BridgeModel.kt").read_text(encoding="utf-8")
    const = dict(re.findall(r'^    const val ([A-Z_]+) = "?([^"\n]+?)"?$', model, re.M))
    assert (const["ACTION"], const["ROWS"], const["NONE"]) == (vm.BEAT_ACTION, vm.BEAT_KEY, vm.BEAT_NONE)
    shown = dict(re.findall(r'^        "(R\d)" to VhalRows\.R\d_(\w+),$', model, re.M))
    assert shown == {n: vm.ROW_BY_NAME[n].prop for n in ("R2", "R4", "R5", "R6")}
    assert vm.beat_command(["R6", "R2"], 123) == BEAT + "R2.R6 --el until 123" and vm.beat_command([], 123) == BEAT + "none"
    assert const["UNTIL"] == vm.BEAT_UNTIL
    assert vm.check_shell_text(vm.beat_command([r.name for r in vm.ROWS]))
    # the app refuses an end further ahead than the sink says
    assert int(const["AHEAD_MAX_MS"].rstrip("L").replace("_", "")) == round(vc.VALUE_MAX_S * 1000)


def test_the_design_values_keep_the_two_seconds_and_let_a_beat_be_lost():
    way_in, drawing = 0.1, 0.1                         # design: sdv/aaos/README.md's budget
    assert way_in + vc.VALUE_MAX_S + drawing <= 2.0
    # with a value 0.1 s old at a beat, the next one lost and one more tick, half a second is left for the link
    assert 0.1 + 2 * (vc.BEAT_S + vc.TICK_S) + 0.5 <= vc.VALUE_MAX_S + 1e-9
    # a source that goes quiet leaves the beat, one row for itself, before the end of the others' beat
    assert vc.FRESH_S + vc.BEAT_S <= vc.VALUE_MAX_S


def test_the_beat_follows_the_writes_at_once_and_then_every_beat_s(live):
    sink, dev, clock, _logs = live
    t0 = clock.t
    assert dev.beats == [(t0, ALL)] and "--set" in dev.lines[-1]
    run(sink, dev, 3.0, DRIVE)
    assert set(names(dev)) == {ALL} and len(dev.beats) >= 5
    gaps = [round(b - a, 3) for (a, _), (b, _) in zip(dev.beats, dev.beats[1:])]
    assert all(vc.BEAT_S <= g <= vc.BEAT_S + 2 * vc.TICK_S for g in gaps), gaps


def test_a_source_that_goes_quiet_leaves_the_beat_and_the_hazard_stays(live):
    sink, dev, clock, _logs = live
    t0 = clock.t
    run(sink, dev, vc.FRESH_S + 0.3)
    assert [n for n, m in zip(names(dev), [""] + names(dev)) if n != m] == [ALL, "R6"]
    first = names(dev).index("R6")
    assert vc.FRESH_S < dev.beats[first][0] - t0 <= vc.FRESH_S + 2 * vc.TICK_S
    run(sink, dev, 0.1, {SPEED_KMH: 45.0})             # the same value again: nothing to write, and the row is current
    assert names(dev)[-1] == "R2.R6"


def test_a_stream_that_ended_names_no_row_until_the_source_speaks_again(live):
    sink, dev, clock, logs = live
    feeder = vs.Feed(sink, logs.append, clock, wall=lambda: clock.t)
    feeder.line(b'{"event": "stream-ended"}\n')
    run(sink, dev, 0.1)
    assert names(dev) == [ALL, "none"]
    run(sink, dev, 5.0)
    assert names(dev) == [ALL, "none"] and dev.untils[-1] is None      # nothing to say again
    for path, value in ((SPEED_KMH, 45.0), (HAZARD, False), (GEARP, 1)):
        feeder.line(json.dumps({"event": "value", "initial": True, "path": path, "ts": 0.0, "value": value}).encode() + b"\n")
    run(sink, dev, 0.1)
    assert names(dev)[-1] == "R6"                      # a first value may be old; the hazard's is the databroker's own
    feeder.line(json.dumps({"event": "value", "initial": False, "path": SPEED_KMH, "ts": clock.t, "value": 45.0}).encode() + b"\n")
    run(sink, dev, 0.1)
    assert names(dev)[-1] == "R2.R6"
    # a second loss within FAIL_LOG_S is held out of the log, not out of the beat
    feeder.line(b'{"event": "subscription-error", "code": "UNAVAILABLE"}\n')
    run(sink, dev, 0.1)
    assert names(dev)[-1] == "none"


def test_a_row_whose_write_failed_or_whose_value_was_refused_is_not_current(live):
    sink, dev, _clock, _logs = live
    dev.script[("set", vm.ROW_BY_NAME["R2"].prop_id)] = "silent"
    dev.clock.advance(vc.SPACING_S)                    # its last write is long enough ago
    run(sink, dev, 0.1, {**DRIVE, SPEED_KMH: 50.0})
    assert names(dev)[-1] == "R1.R3.R4.R5.R6"
    run(sink, dev, vc.SET_RETRY_S / 2, {**DRIVE, SPEED_KMH: 50.0})
    assert names(dev)[-1] == "R1.R3.R4.R5.R6"
    dev.script.clear()                                 # the same value is set again by itself, and is then current
    run(sink, dev, vc.SET_RETRY_S, {**DRIVE, SPEED_KMH: 50.0})
    assert names(dev)[-1] == ALL and (sink.counts["R2"].written, sink.counts["R2"].failed) == (2, 1)
    run(sink, dev, 0.1, {**DRIVE, SPEED_KMH: 51.0})
    assert names(dev)[-1] == ALL
    run(sink, dev, 0.1, {**DRIVE, SPEED: float("nan")})    # the VHAL keeps the last valid speed: not the source's now
    assert names(dev)[-1] == "R2.R3.R4.R5.R6"


def test_no_shell_no_beat_and_after_the_reconnect_one_at_once(live):
    sink, dev, clock, _logs = live
    lost_shell(dev)
    n = len(dev.beats)
    run(sink, dev, vc.RECONNECT_S - 0.2, DRIVE)
    assert len(dev.beats) == n
    run(sink, dev, 0.5, DRIVE)
    assert names(dev)[n:] == [ALL]


@pytest.mark.parametrize("reply", ["silent", "fail"])
def test_a_speed_whose_write_fails_right_after_a_reconnect_is_not_named(live, reply):
    """The drive began again from 0 while the shell was gone: the VHAL still holds the speed from before."""
    sink, dev, clock, _logs = live
    speed = vm.ROW_BY_NAME["R2"].prop_id
    end = last_shown(dev)
    lost_shell(dev)
    n = len(dev.beats)
    dev.script[("set", speed)] = reply
    run(sink, dev, vc.RECONNECT_S + 4.0, {**DRIVE, SPEED_KMH: 0.0})
    later = names(dev)[n:]
    assert sink.connected and later and not any("R2" in x for x in later)
    assert last_shown(dev) == end                      # so the old speed goes by its own age, with the link gone and back
    dev.script.clear()
    run(sink, dev, vc.SET_RETRY_S + 0.2, {**DRIVE, SPEED_KMH: 0.0})
    assert names(dev)[-1] == ALL


def test_a_late_write_of_the_killed_shell_is_written_over(live):
    sink, dev, clock, _logs = live
    run(sink, dev, 1.0, DRIVE)
    still = sink.counts["R2"].written
    lost_shell(dev)
    run(sink, dev, 0.2, DRIVE)
    run(sink, dev, vc.RECONNECT_S, DRIVE)
    assert sink.connected
    n = sink.counts["R2"].written
    run(sink, dev, 4.0, DRIVE)                         # nothing changes, and the rows are set again in turn
    assert sink.counts["R2"].written - n >= 4.0 / (7 * 2 * vc.TICK_S) - 1
    run(sink, dev, vc.AGAIN_S - 4.0, DRIVE)
    n = sink.counts["R2"].written
    run(sink, dev, 3.0, DRIVE)
    assert sink.counts["R2"].written == n and still == 1


def test_after_a_reconnect_one_tick_sets_all_rows_and_each_later_one_a_single_one():
    sink, dev, clock, _logs = make()
    sink.start()
    feed(sink)
    sink.tick()
    lost_shell(dev)
    sink.tick()
    clock.advance(vc.RECONNECT_S)
    n = len(dev.lines)
    for _ in range(8):
        feed(sink)
        sink.tick()
        clock.advance(vc.TICK_S)
    set_in = [line.count("--set") for line in dev.lines[n:] if "--set" in line]
    assert set_in == [6] + [1] * 7


def test_a_subscriptions_first_value_is_not_current_whatever_its_stamp():
    sink, dev, _clock, _logs = make()
    sink.start()
    for path, value in DRIVE.items():
        sink.offer(path, value, initial=True, age=0.0)
    sink.tick()
    assert (sink.counts["R2"].written, sink.counts["R3"].written) == (0, 1) and names(dev) == ["R6"]
    sink.offer(SPEED_KMH, DRIVE[SPEED_KMH], age=0.0)
    sink.tick()
    assert names(dev)[-1] == "R2.R6"


def test_the_bridges_running_lines_carry_the_time():
    src = (REPO / "sdv" / "aaos" / "vhal_sink.py").read_text(encoding="utf-8")
    assert "vc.Sink(device, start_clock, dated," in src and "lambda: bool(stopping), dated)" in src


def test_a_beat_the_device_refuses_is_logged_once_per_window_and_stops_no_write(live):
    sink, dev, _clock, logs = live
    dev.beat_reply = "Unknown option: --async"
    run(sink, dev, 5.0, DRIVE)
    assert [x for x in logs if "beat" in x] == ["the beat to the cockpit app was not sent: Unknown option: --async"]
    run(sink, dev, 0.1, {SPEED_KMH: 60.0})
    assert sink.counts["R2"].written == 2 and sink.connected


# --- until when ------------------------------------------------------------------------------------------------------

def last_shown(dev, row="R2"):
    """The last moment, on the sink's clock, at which the app can show `row`, whenever its beats reach it."""
    ends = [u for (_t, rows), u in zip(dev.beats, dev.untils) if row in rows.split(".")]
    return max(ends) / 1000 - dev.booted


@pytest.mark.parametrize("way", [(0.0, 0.0), (0.4, 0.0), (0.0, 0.4), (0.3, 0.5)], ids=["at-once", "late-there", "late-back", "both"])
@pytest.mark.parametrize("age", [0.0, 0.7])
def test_a_value_is_off_the_screen_value_max_s_after_its_stamp_however_slow_the_link_is(way, age):
    sink, dev, clock, _logs = make(uptime_way=way)
    sink.start()
    for _ in range(12):
        for path, value in DRIVE.items():
            sink.offer(path, value, age=age)
        stamp = clock.t - age
        sink.tick()
        clock.t += vc.TICK_S
    run(sink, dev, 5.0)                                # the source has stopped
    end = last_shown(dev)
    assert end <= stamp + vc.VALUE_MAX_S + 1e-6
    assert end >= stamp + vc.VALUE_MAX_S - vc.BEAT_S - vc.TICK_S - 2 * sum(way) - 0.02 or age + sum(way) > vc.FRESH_S
    if way == (0.0, 0.0) and age == 0.0:               # and not much earlier, or a lost beat would blank a live value
        assert end > stamp + 1.1


def test_the_oldest_named_value_ends_the_beat(live):
    sink, dev, clock, _logs = live
    run(sink, dev, 0.6, DRIVE)
    old = clock.t
    run(sink, dev, 0.6, {k: v for k, v in DRIVE.items() if k != GEARP})
    assert names(dev)[-1] == ALL and last_shown(dev, "R4") <= old + vc.VALUE_MAX_S + 1e-6


def test_the_hazard_alone_counts_from_the_beat(live):
    sink, dev, clock, _logs = live
    run(sink, dev, 10.0)
    assert names(dev)[-1] == "R6" and abs(dev.untils[-1] / 1000 - dev.booted - dev.beats[-1][0] - vc.VALUE_MAX_S) < 0.02


@pytest.mark.parametrize("age", [None, vc.FRESH_S + 0.01])
def test_a_value_with_no_age_or_an_old_one_is_not_current(age):
    sink, dev, _clock, _logs = make()
    sink.start()
    for path, value in DRIVE.items():
        sink.offer(path, value, age=age)
    sink.tick()
    assert (sink.counts["R2"].written, sink.counts["R3"].written) == (0, 1) and names(dev) == ["R6"]


def test_the_feed_takes_the_age_from_the_brokers_stamp():
    assert vs.age_of(99.5, 100.0) == 0.5 and vs.age_of(100.0, 100.0) == 0.0
    for bad in (None, "99", True, float("nan"), 100.001):
        assert vs.age_of(bad, 100.0) is None, bad
    got = []

    class Sink:
        def offer(self, path, value, initial=False, age=0.0):
            got.append((path, value, initial, age))
    feeder = vs.Feed(Sink(), print, wall=lambda: 50.0)
    for ts in (49.0, 51.0):
        feeder.line(json.dumps({"event": "value", "initial": False, "path": SPEED_KMH, "ts": ts, "value": 1.0}).encode() + b"\n")
    feeder.line(json.dumps({"event": "value", "initial": False, "path": SPEED_KMH, "value": 1.0}).encode() + b"\n")
    assert [g[3] for g in got] == [1.0, None, None]


def test_with_no_time_from_the_device_no_row_is_named(live):
    sink, dev, _clock, logs = live
    n = len(dev.beats)
    dev.uptime_reply = "cat: /proc/uptime: Permission denied"
    run(sink, dev, 3.0, DRIVE)
    assert len(dev.beats) == n and len([x for x in logs if "since its boot" in x]) == 1 and sink.connected


@pytest.mark.parametrize("text, want", [("12.34 5.60", 12340), ("0.05 0.00", 50), ("12.3 5.6", None), ("", None), ("x12.34 5.60", None),
                                        ("12.34 5.60 7", None)])
def test_the_uptimes_form(text, want):
    assert vm.uptime_ms(["", text, ""]) == want
    assert vm.uptime_ms(["12.34 5.60", "12.34 5.60"]) is None
