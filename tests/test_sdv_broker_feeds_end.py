"""What the opt-in broker tests hold of a replay's end (test_sdv_connector_broker.py, assert_the_feeds_end), on made-up runs:
the end the interface asks for passes and each other end is refused; and the stack's own order gives the limit time to pass.

Does not demonstrate: the connector, a databroker or a broker; those are the opt-in tests'.
"""
import json
import re
from types import SimpleNamespace

import pytest

import test_sdv_connector_broker as B

SPEED, GEAR = "Vehicle.Speed", "Vehicle.Powertrain.Transmission.CurrentGear"
LIMITS = SimpleNamespace(VALUE_MAX_AGE_S=1.5, VALUE_MAX_AGE_PATHS=frozenset({SPEED, GEAR}))
T0 = 1_700_000_000_000


def run(tmp_path, rows, last, limits=LIMITS):
    """The feed's last write of both is 200 ms after T0: 7.5 and gear 2."""
    events = [(SPEED, 9.0, -800), (GEAR, 2, -800), (SPEED, 7.5, 200), (GEAR, 2, 200)]
    lines = [{"event": "start", "t_wall": 1.0}] + [{"event": "value", "path": p, "value": v, "t_wall": (T0 + t) / 1000} for p, v, t in events]
    (tmp_path / "vss-witness.jsonl").write_text("".join(json.dumps(rec) + "\n" for rec in lines), encoding="utf-8")
    batches = [{"paths": [GEAR, SPEED], "rows": [[T0 + t, gear, speed]]} for t, speed, gear in rows]
    return B.assert_the_feeds_end(batches, tmp_path, last, limits)


GONE = {SPEED: None, GEAR: None}
ROWS = [(0, 9.0, 2), (1000, 7.5, 2), (2000, None, None)]


@pytest.mark.parametrize("rows", [ROWS, ROWS[:2]])
def test_the_last_value_sampled_and_then_null_is_the_end_asked_for(tmp_path, rows):
    assert run(tmp_path, rows, GONE) == {SPEED: 7.5, GEAR: 2}


@pytest.mark.parametrize("rows, last, words", [
    (ROWS, {SPEED: 7.5, GEAR: None}, "holds a value whose writer is gone"),
    (ROWS, {GEAR: None}, "absent from the stop's document"),
    ([(0, 9.0, 2), (1000, None, 2)], GONE, "not the databroker's last value"),
    ([(0, 9.0, 2), (1000, 7.4, 2)], GONE, "not the databroker's last value"),
    (ROWS[:2] + [(2000, 7.5, None)], GONE, "past its age limit"),
    ([(0, None, 2), (1000, None, 2)], GONE, "no sample of Vehicle.Speed"),
])
def test_another_end_is_refused(tmp_path, rows, last, words):
    with pytest.raises(AssertionError, match=words):
        run(tmp_path, rows, last)


def test_a_feed_of_other_paths_than_the_ones_with_an_age_limit_is_refused(tmp_path):
    with pytest.raises(AssertionError, match="not the ones with an age limit"):
        run(tmp_path, ROWS, GONE, SimpleNamespace(VALUE_MAX_AGE_S=1.5, VALUE_MAX_AGE_PATHS=frozenset({SPEED})))


def test_the_stack_stops_the_connector_later_after_the_feeds_writer_than_the_age_limit():
    text = (B.STACK_DIR / "stack.py").read_text(encoding="utf-8")
    settle = re.search(r"^SETTLE_S = ([0-9.]+)", text, re.M)
    assert settle is not None and float(settle.group(1)) > B.connector_module("limits").VALUE_MAX_AGE_S
    body = text.split("def stop_containers(", 1)[1].split("\ndef ", 1)[0]
    order = [body.index(part) for part in ("NAMES[attr.CAN_PROVIDER]", "time.sleep(SETTLE_S)", "CONNECTOR_CONTAINER, check")]
    assert order == sorted(order)
