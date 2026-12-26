"""The twin connector's cockpit part and its two hand-off files (sdv/connector/cockpit.py, connector.py, config.py,
shadowdoc.py).

Fakes only, as tests/test_sdv_connector.py (whose Rig, fake shadow and fixtures this file takes): a fake source,
a fake uplink, the fake shadow with its metadata stamps (our reading of the service's documentation), a clock the test
moves, and report files the tests write in the agent's form (sdv/aaos/cockpit_agent.py, THE REPORT). The values are the AAOS
emulator image's defaults the specification names, or a documentation choice; nothing here is a result.

  * the copy: cockpit.py's twelve keys, kinds, codes, directions and grid equal sdv/aaos/cockpit_table.py's;
  * report.json: every refusal of the whole file (a key outside the twelve and cockpit_link, a code as a bool, a bool as a
    code, a temperature off the grid or not a float, a link that is neither up nor down, too large, no JSON, no object,
    a duplicate key, not ASCII), counted and logged by its reason, nothing published from it, no value in the log;
  * up: off without SDV_TWIN_COCKPIT_REPORT, byte for byte; only a key whose value differs from the shadow's reported as
    the connector last knew it goes up, alone and once; a link flip sends cockpit_link alone; nothing is re-sent on
    resume; a get's reported view suppresses an equal value; nothing goes before a get's answer on the connection;
    no two reports with cockpit keys closer than the design interval, and every shadow publish in the one window;
  * down: desired.json only with SDV_TWIN_COCKPIT_DOWNLINK=1; replaced whole by a get, merged by a delta, a stale
    version dropped; only the eight settable keys of their kind; temp-then-rename; no value in any log line; the
    on-demand get at most once per cockpit report;
  * config's four keys as before beside the cockpit keys, which are not counted as ignored; the worst-case `config`
    update under the shadow cap;
  * desired.json version 3 (the reported value beside its stamp, both null when not of the key's kind; when the wish was made, on
    the host's time since its boot, for a car that was offline, parked or suspended and for slow messages); the stale
    rule (a key due, touched or carried since the answer written with no reported view until the next answer taken);
    one get per report that carried an undecided key; touched keys (A->B->A) sent again; outcome.json read whole or
    refused by its reason; the clear (desired null and cockpit_last's reason in the next config report, never
    would_apply, once per stamp until an answer, paced, not taken as sent when refused, failed or rejected);
    desired.json removed at a new connection; the encoder through a real get and delta taken by the cockpit rule's parser; the
    agent (its fakes) and the connector (the Rig) on shared directories.

Does not demonstrate: the shadow service's metadata, delta, nested merge of cockpit_last or a device's desired null (the
fake shadow is our reading), the agent writing report.json on the board (the agent's tests), or the stack mounting the two
directories (later).
"""
from __future__ import annotations

import importlib.util
import io
import json
import os
import re
import shutil
import signal
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pytest

import test_sdv_connector as TC
import test_sdv_cockpit_rule as TR          # the cockpit agent on its fakes, for the cross and loop tests
frozen, gate, twin = TC.frozen, TC.gate, TC.twin          # the connector tests' own fixtures, used as they are
BOOT = TR.BOOT


@pytest.fixture(autouse=True)
def this_boot(twin, tmp_path_factory, monkeypatch):
    """The kernel's id of the boot, the agent's and the connector's."""
    path = tmp_path_factory.mktemp("boot") / "boot_id"
    path.write_text(BOOT + "\n", encoding="ascii")
    monkeypatch.setattr(twin.cockpit, "BOOT_ID_PATH", str(path))
    return path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
TABLE_FILE = REPO / "sdv" / "aaos" / "cockpit_table.py"
UNITS_SCRIPT = REPO / "sdv" / "aaos" / "device" / "car_units_persist.sh"
CONNECTOR_README = REPO / "sdv" / "connector" / "README.md"

LINK = "cockpit_link"
TEMP_L, TEMP_R, DISTANCE, FUEL, BOOL_KEY, SPEED, REAR = ("0x15600503:0x1", "0x15600503:0x4", "0x11400600", "0x11400601", "0x11200604",
                                                       "0x11400605", "0x15600503:0x10")
# The Pi 5's temperature range as the connector's copy of the table must hold it: its own constant, not the table's.
PI5_TEMP_GRID = (175, 325, 5)
# The emulator image's defaults the specification lists, in the agent's key form, with the link up; the temperatures are
# the Pi 5's boot value, since the emulator's 17.0 is off the table.
REPORT = {"0x1140050e": 0x31, "0x11400600": 0x24, "0x11400601": 0x42, "0x11400602": 0x71, "0x11400603": 0x65, "0x11200604": True,
          "0x11400605": 0x90, "0x15600503:0x1": 18.5, "0x15600503:0x4": 18.5, "0x15600503:0x10": 18.5, "0x15600503:0x40": 18.5,
          "0x15600503:0x20": 18.5, LINK: "up"}


def _load(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, str(path))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    saved = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
    finally:
        sys.dont_write_bytecode = saved
    return mod


TABLE = _load("sdv_aaos_cockpit_table_for_the_link", TABLE_FILE)


def encode(doc: Dict[str, Any]) -> bytes:
    """A report file as the agent writes one (cockpit_agent.encode_report): compact, keys sorted, ASCII, one newline."""
    return (json.dumps(doc, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii")


def put(directory: Path, doc: Dict[str, Any]) -> None:
    (directory / "report.json").write_bytes(encode(doc))


def ck_rig(twin: Any, frozen: Any, tmp_path: Path, downlink: bool = False, report: Optional[Dict[str, Any]] = None,
           shadow: bool = True, wish: bool = False) -> TC.Rig:
    rdir, ddir = tmp_path / "cockpit-report", tmp_path / "cockpit-desired"
    rdir.mkdir()
    ddir.mkdir()
    if report is not None:
        put(rdir, report)
    rig = TC.Rig(twin, frozen, tmp_path, TC.normal_values(frozen), shadow=shadow, cockpit_report=rdir,
                 cockpit_desired=ddir if downlink else None, wish=wish)
    rig.rdir, rig.ddir = rdir, ddir          # type: ignore[attr-defined]
    return polled_by_an_agent(rig)


def polled_by_an_agent(rig: TC.Rig) -> TC.Rig:
    """The report file is touched before every step, as a running agent's, until rig.agent_polls is False."""
    rig.agent_polls = True                   # type: ignore[attr-defined]
    step = rig.conn.step

    def polled() -> None:
        if rig.agent_polls:                  # type: ignore[attr-defined]
            touch(rig)
        step()

    rig.conn.step = polled
    return rig


def touch(rig: TC.Rig, wall_ms: Optional[int] = None) -> None:
    """The agent's sign of life: the report file's time set to the rig's wall clock."""
    ns = (rig.clock.wall_ms() if wall_ms is None else wall_ms) * 1_000_000
    try:
        os.utime(str(rig.rdir / "report.json"), ns=(ns, ns))          # type: ignore[attr-defined]
    except FileNotFoundError:
        pass


def cockpit_keys(twin: Any) -> List[str]:
    return list(twin.cockpit.KEYS) + [LINK]


def sent(rig: TC.Rig) -> List[Dict[str, Any]]:
    """Of each `config` report, the cockpit part it carried (empty when none)."""
    keys = cockpit_keys(rig.twin)
    return [{k: v for k, v in r.items() if k in keys} for r in rig.reports()]


def carrying(rig: TC.Rig) -> List[Dict[str, Any]]:
    return [part for part in sent(rig) if part]


def desired_doc(rig: TC.Rig) -> Optional[Dict[str, Any]]:
    path = rig.ddir / "desired.json"          # type: ignore[attr-defined]
    return json.loads(path.read_bytes().decode("ascii")) if path.exists() else None


def cloud(rig: TC.Rig, desired: Dict[str, Any]) -> None:
    rig.shadow.cloud("config", desired)


def reported_by_hand(rig: TC.Rig, reported: Dict[str, Any]) -> None:
    """What an earlier connection left in `config` reported."""
    rig.shadow._update("config", json.dumps({"state": {"reported": reported}}).encode("utf-8"))


# ============================================================ the copy

def test_the_connectors_copy_of_the_table_equals_cockpit_table(twin):
    C = twin.cockpit
    want = tuple((e.key, e.kind, tuple(e.allowed), e.settable) for e in TABLE.ENTRIES)
    assert tuple(C.ENTRIES) == want
    assert C.KEYS == tuple(e.key for e in TABLE.ENTRIES) and len(C.KEYS) == 12
    assert C.SETTABLE == tuple(e.key for e in TABLE.ENTRIES if e.settable) and len(C.SETTABLE) == 8
    assert C.TEMP_GRID == tuple(TABLE.TEMP_GRID) == PI5_TEMP_GRID and C.KINDS == tuple(TABLE.KINDS)
    for entry in TABLE.ENTRIES:
        for value in (True, False, 0, 0x30, 0x31, 0x23, 0x71, 0x73, 0x90, 0x91, 145, 15.5, 16.0, 17.0, 17.25, 17.5, 18.5, 21.5, 28.0,
                      28.5, 32.0, 32.5, 33.0, 17, float("nan")):
            assert C.allowed(entry.key, value) == TABLE.allowed_value(entry, value), (entry.key, value)
    assert C.LINK_KEY == LINK and C.LINKS == ("up", "down")


# ============================================================ report.json

def _refusals() -> List[Any]:
    def without(key: str) -> Dict[str, Any]:
        return {k: v for k, v in REPORT.items() if k != key}

    return [
        ("key", dict(REPORT, **{"0x15600503:0x2": 17.0})),                    # an area the table does not hold
        ("key", dict(REPORT, rate_hz=1)),                                     # config's own key: not the agent's
        ("key", dict(REPORT, seq=3)),
        ("value", dict(REPORT, **{"0x11400600": True})),                      # a code as a bool
        ("value", dict(REPORT, **{"0x11400605": True})),                      # ... where True == 1 is one of the codes (0x01)
        ("value", dict(REPORT, **{"0x11200604": 1})),                         # a bool as a code
        ("value", dict(REPORT, **{"0x15600503:0x1": 17.25})),                 # off the grid: never rounded
        ("value", dict(REPORT, **{"0x15600503:0x1": 33.0})),                  # just above the top
        ("value", dict(REPORT, **{"0x15600503:0x1": 17.0})),                  # just below the bottom (the emulator's boot value)
        ("value", dict(REPORT, **{"0x15600503:0x4": 32.75})),
        ("value", dict(REPORT, **{"0x15600503:0x4": 17})),                    # a temperature that is no float
        ("value", dict(REPORT, **{"0x11400602": 0x73})),                      # a code outside the configArray
        ("value", dict(REPORT, **{"0x11400605": "144"})),
        ("link", dict(REPORT, cockpit_link="half")),
        ("link", dict(without(LINK), cockpit_link=True)),
    ]


@pytest.mark.parametrize("why,doc", _refusals())
def test_a_report_file_with_one_wrong_entry_is_refused_whole(twin, tmp_path, why, doc):
    put(tmp_path, doc)
    got = twin.cockpit.read_report(tmp_path)
    assert (got.values, got.why) == (None, why)


@pytest.mark.parametrize("why,data", [
    ("too-large", encode(REPORT)[:-1] + b" " * (1024 - len(encode(REPORT)) + 2) + b"\n"),
    ("not-json", b"{\"0x11400600\": 36,"),
    ("not-json", b""),
    ("not-object", b"[1, 2]\n"),
    ("duplicate-key", b"{\"0x11400600\": 36, \"0x11400600\": 35}\n"),
    ("not-ascii", "{\"cockpit_link\": \"upé\"}\n".encode("utf-8")),
])
def test_a_report_file_that_is_no_small_ascii_json_object_is_refused(twin, tmp_path, why, data):
    (tmp_path / "report.json").write_bytes(data)
    got = twin.cockpit.read_report(tmp_path)
    assert (got.values, got.why) == (None, why)


def test_a_report_file_in_ck1s_form_is_taken_as_it_is_and_no_file_is_missing(twin, tmp_path):
    C = twin.cockpit
    assert C.read_report(tmp_path) == (None, "missing")
    assert C.read_report(tmp_path / "no-such-directory") == (None, "missing")
    put(tmp_path, REPORT)
    got = C.read_report(tmp_path)
    assert got.why is None and got.values == REPORT and all(type(got.values[k]) is type(v) for k, v in REPORT.items())
    put(tmp_path, {LINK: "down"})                                            # a link alone, or values alone, are a report too
    assert C.read_report(tmp_path) == ({LINK: "down"}, None)
    put(tmp_path, {})
    assert C.read_report(tmp_path) == ({}, None)
    (tmp_path / "report.json").unlink()
    (tmp_path / "report.json").mkdir()
    assert C.read_report(tmp_path) == (None, "unreadable")


def test_the_table_the_connector_and_the_units_script_agree_on_the_temperature_range(twin):
    """Each of the three takes the same temperatures from 16.0 to 34.0 in 0.5 steps: exactly 17.5 to 32.5."""
    tenths = list(range(160, 341, 5))
    want = [t for t in tenths if 175 <= t <= 325]
    assert want[0] == 175 and want[-1] == 325 and len(want) == 31
    entry = TABLE.BY_KEY[TEMP_L]
    assert [t for t in tenths if TABLE.allowed_value(entry, t / 10)] == want
    assert [t for t in tenths if twin.cockpit.allowed(TEMP_L, t / 10)] == want
    if os.name != "posix" or shutil.which("sh") is None:
        return                                                         # the script runs under a POSIX sh only
    code = UNITS_SCRIPT.read_text(encoding="ascii")
    found = re.search(r"^grid\(\) \{\n.*?^\}\n", code, re.S | re.M)
    assert found is not None
    values = " ".join("%d.%d" % (t // 10, t % 10) for t in tenths)
    prog = found.group(0) + "for v in %s; do if grid \"$v\"; then echo \"$v $CANON\"; fi; done\n" % values
    out = subprocess.run(["sh", "-c", prog], capture_output=True, check=True, text=True).stdout.split("\n")
    taken = [line.split()[0] for line in out if line]
    assert taken == ["%d.%d" % (t // 10, t % 10) for t in want]
    assert all(line.split()[0] == line.split()[1] for line in out if line)       # the canonical form is the value itself
    for odd in ("17", "17.0", "33", "32.75", "017.5", "-18", "1e1", "18.50", "18.", ".5"):
        refused = subprocess.run(["sh", "-c", found.group(0) + 'grid "$1"', "sh", odd]).returncode
        assert refused == (0 if odd == "18.50" else 1), odd


@pytest.mark.parametrize("value", [17.5, 18.0, 28.5, 32.0, 32.5])
def test_a_report_file_takes_a_temperature_from_the_pi5s_bottom_to_its_top(twin, tmp_path, value):
    put(tmp_path, dict(REPORT, **{TEMP_L: value}))
    got = twin.cockpit.read_report(tmp_path)
    assert got.why is None and got.values is not None and got.values[TEMP_L] == value


def test_a_refused_report_file_publishes_nothing_is_counted_once_and_logs_its_reason_and_no_value(twin, frozen, tmp_path):
    rig = ck_rig(twin, frozen, tmp_path, report=dict(REPORT, **{"0x15600503:0x1": 23.25})).start().run(200)
    assert carrying(rig) == [] and len(rig.reports()) == 1                    # the rate and the path set, once, and nothing else
    assert rig.conn.counters["cockpit_refused"] == 1
    assert [(r["ok"], r["why"]) for r in rig.log("cockpit")] == [(False, "value")]
    text = rig.out.getvalue()
    assert "23.25" not in text and "0x15600503" not in text
    put(rig.rdir, REPORT)                                                   # made good: its keys go, the reason changes once more
    rig.run(70)
    assert carrying(rig) == [REPORT] and [(r["ok"], r["why"]) for r in rig.log("cockpit")] == [(False, "value"), (True, None)]


# ============================================================ up

def test_without_the_report_directory_the_connector_publishes_byte_for_byte_what_it_published_before(twin, frozen, tmp_path):
    """The cockpit part is off: a report file beside it changes nothing, every `config` report is the rate and the path
    set as the base wrote them, and no cockpit key is ever in a payload."""
    beside = tmp_path / "cockpit-report"
    beside.mkdir()
    put(beside, REPORT)
    rig = TC.Rig(twin, frozen, tmp_path, TC.normal_values(frozen)).start()
    reported_by_hand(rig, {k: v for k, v in REPORT.items() if k != DISTANCE})
    cloud(rig, {"rate_hz": 10, TEMP_L: 21.5})
    rig.run(200)
    configs = rig.at(TC.CONFIG_UPDATE)
    want = [b'{"state":{"reported":{"rate_hz":1,"paths":%s}}}' % json.dumps(list(frozen.PATHS), separators=(",", ":")).encode("ascii"),
            b'{"state":{"reported":{"rate_hz":10,"paths":%s}}}' % json.dumps(list(frozen.PATHS), separators=(",", ":")).encode("ascii")]
    assert [p.payload for p in configs] == want
    assert not [p for p in rig.fake.published if b"0x1" in p.payload or LINK.encode("ascii") in p.payload]
    assert rig.conn.counters["ignored"] == 0 and not [r for r in rig.log() if r["event"] in ("cockpit", "desired")]


def test_a_changed_key_goes_up_alone_and_once(twin, frozen, tmp_path):
    rig = ck_rig(twin, frozen, tmp_path, report=REPORT).start().run(5)
    assert carrying(rig) == [REPORT]                                         # no shadow yet (the get was rejected): all of it, once
    put(rig.rdir, dict(REPORT, **{DISTANCE: 0x23}))
    rig.run(300)
    assert carrying(rig) == [REPORT, {DISTANCE: 0x23}]
    assert rig.shadow.docs["config"]["reported"][DISTANCE] == 0x23 and rig.conn.counters["cockpit_keys_sent"] == 14
    assert [r.get("cockpit") for r in rig.log("config")] == [13, 1]


def test_a_flip_of_the_link_sends_cockpit_link_alone(twin, frozen, tmp_path):
    rig = ck_rig(twin, frozen, tmp_path, report=REPORT).start().run(5)
    put(rig.rdir, dict(REPORT, cockpit_link="down"))
    rig.run(120)
    put(rig.rdir, REPORT)
    rig.run(120)
    assert carrying(rig) == [REPORT, {LINK: "down"}, {LINK: "up"}]


def test_the_bound_on_a_reports_age_is_the_displays(twin):
    assert twin.cockpit.REPORT_MAX_AGE_S == 15          # the tests below write it out
    assert "constexpr int REPORT_MAX_AGE_S = 15;" in (REPO / "sdv" / "cpp" / "display" / "cockpit.hpp").read_text(encoding="utf-8")


def test_a_stopped_agents_report_takes_the_link_down_and_a_new_poll_brings_it_back(twin, frozen, tmp_path):
    """The file stays with its `up` when the agent stops: its time is the sign of life."""
    rig = ck_rig(twin, frozen, tmp_path, report=REPORT).start().run(100)
    assert carrying(rig) == [REPORT]
    rig.agent_polls = False
    rig.run(14.5)
    assert carrying(rig) == [REPORT] and rig.conn.counters["cockpit_refused"] == 0
    rig.run(2)                                                               # the next tick, and one to spare
    assert carrying(rig) == [REPORT, {LINK: "down"}] and rig.conn.counters["cockpit_refused"] == 1
    assert [r["why"] for r in rig.log("cockpit") if not r["ok"]] == ["stale"]
    rig.run(300)
    assert carrying(rig) == [REPORT, {LINK: "down"}]
    rig.agent_polls = True
    rig.run(2)
    assert carrying(rig) == [REPORT, {LINK: "down"}, {LINK: "up"}]


def test_a_connector_started_beside_an_old_report_says_down_and_none_of_its_settings(twin, frozen, tmp_path):
    rig = ck_rig(twin, frozen, tmp_path, report=REPORT)
    rig.agent_polls = False
    touch(rig, rig.clock.wall_ms() - 3_600_000)
    rig.start().run(30)
    assert carrying(rig) == [{LINK: "down"}]


def test_no_report_takes_down_an_up_the_shadow_shows_and_invents_no_link(twin, frozen, tmp_path):
    """A report that is gone says nothing of the link, but an `up` from before must not stand for ever: the agent did not come
    back after a host's restart, or its directory was emptied."""
    def rig_of(name, **kw):
        (tmp_path / name).mkdir()
        return ck_rig(twin, frozen, tmp_path / name, **kw)

    none = rig_of("none").start().run(200)                                      # no file, and a shadow without a link
    assert carrying(none) == [] and none.conn.counters["cockpit_refused"] == 0
    again = rig_of("again")
    reported_by_hand(again, REPORT)                                             # what an earlier process had reported
    again.start().run(14)
    assert carrying(again) == []                                                # an agent that is only being started has its time
    again.run(200)
    assert carrying(again) == [{LINK: "down"}]
    assert again.shadow.docs["config"]["reported"][DISTANCE] == REPORT[DISTANCE]          # and the settings stand as they were
    put(again.rdir, REPORT)
    again.run(70)
    assert carrying(again) == [{LINK: "down"}, {LINK: "up"}]
    gone = rig_of("gone", report=REPORT).start().run(100)
    (gone.rdir / "report.json").unlink()
    gone.run(14)
    assert carrying(gone) == [REPORT]
    gone.run(200)
    assert carrying(gone) == [REPORT, {LINK: "down"}]


def test_a_step_of_the_wall_clock_neither_ends_nor_prolongs_an_agents_life(twin, tmp_path):
    """Known answers over (wall s, monotonic s, the file's time s): the first sight by the wall clock, the rest by change."""
    C, wall = twin.cockpit, 1_800_000_000
    put(tmp_path, REPORT)

    def alive(watch, wall_s, mono, mtime):
        os.utime(str(tmp_path / "report.json"), ns=(int(mtime * 1e9), int(mtime * 1e9)))
        got = watch.read(tmp_path, int(wall_s * 1000), mono)
        assert got in (C.Report(REPORT, None), C.Report({LINK: "down"}, "stale"))
        return got.why is None

    w = C.Watch()
    assert alive(w, wall, 100.0, wall - 5) and alive(w, wall + 10, 110.0, wall - 5)          # 15 s after the poll: the bound itself
    assert not alive(w, wall + 11, 111.0, wall - 5)
    w = C.Watch()
    assert alive(w, wall, 100.0, wall)
    assert alive(w, wall + 86400, 104.0, wall)                                  # a day forward between two polls
    assert alive(w, wall + 86401, 105.0, wall + 86401)
    assert alive(w, wall - 86400, 106.0, wall + 86401)                          # and back: the file's time is ahead now ...
    assert not alive(w, wall - 86380, 121.0, wall + 86401)                      # ... which prolongs nothing for an agent that stopped
    assert alive(w, wall - 86379, 122.0, wall - 86379)
    w = C.Watch()
    assert not alive(w, wall, 100.0, wall + 3600)                               # first seen ahead of the clock: no sign of life
    assert not alive(w, wall + 3600, 3700.0, wall + 3600)                       # nor when the clock has reached it
    assert alive(w, wall + 3605, 3705.0, wall + 3605)
    w = C.Watch()
    assert not alive(w, wall, 100.0, wall - 15.5) and alive(w, wall, 100.5, wall)
    (tmp_path / "report.json").write_bytes(b"[]")                               # a refused file is refused as before, old or not
    assert C.Watch().read(tmp_path, 0, 0.0) == C.Report(None, "not-object")
    (tmp_path / "report.json").unlink()
    assert C.Watch().read(tmp_path, 0, 0.0) == C.Report(None, "missing")


def test_nothing_is_re_sent_on_resume_and_a_gets_reported_view_holds_back_an_equal_value(twin, frozen, tmp_path):
    rig = ck_rig(twin, frozen, tmp_path, report=REPORT)
    reported_by_hand(rig, dict(REPORT, **{DISTANCE: 0x23}))                   # an earlier run's report: one key differs
    rig.start().run(100)
    assert carrying(rig) == [{DISTANCE: 0x24}]
    before = len(rig.reports())
    rig.fake.resume()
    rig.run(300)
    assert rig.conn.counters["resumed"] == 1 and len(rig.reports()) == before + 1          # the settings once more ...
    assert sent(rig)[-1] == {}                                                              # ... and no cockpit key with them
    assert carrying(rig) == [{DISTANCE: 0x24}]


def test_no_cockpit_key_goes_up_on_a_connection_before_a_gets_answer(twin, frozen, tmp_path):
    rig = ck_rig(twin, frozen, tmp_path, report=REPORT, shadow=False).start().run(200)
    assert len(rig.reports()) == 1 and carrying(rig) == []                  # the get went unanswered: the defaults, and no cockpit key
    rig.fake.deliver(TC.CONFIG_GET + "/rejected", json.dumps({"code": 404, "message": "No shadow exists"}).encode("utf-8"))
    rig.run(70)
    assert carrying(rig) == [REPORT]


def test_no_cockpit_key_goes_up_on_a_resumed_connection_before_its_own_gets_answer(twin, frozen, tmp_path):
    rig = ck_rig(twin, frozen, tmp_path, report=REPORT).start().run(5)
    assert carrying(rig) == [REPORT]
    answer = rig.fake.on_publish
    rig.fake.on_publish = lambda topic, payload: None if topic.endswith("/get") else answer(topic, payload)          # the get goes unanswered
    rig.fake.resume()
    put(rig.rdir, dict(REPORT, **{DISTANCE: 0x23}))
    rig.run(150)                                                            # far past the design interval and the get's wait
    assert rig.conn.counters["resumed"] == 1 and carrying(rig) == [REPORT]
    rig.fake.on_publish = answer
    rig.fake.deliver(TC.CONFIG_GET + "/rejected", json.dumps({"code": 404, "message": "No shadow exists"}).encode("utf-8"))
    rig.run(70)
    assert carrying(rig) == [REPORT, dict(REPORT, **{DISTANCE: 0x23})]          # a 404 answer: nothing was reported, so all of it goes


def test_reports_with_cockpit_keys_keep_the_design_interval_and_every_shadow_publish_shares_one_window(twin, frozen, tmp_path):
    rig = ck_rig(twin, frozen, tmp_path, report=REPORT).start()
    rdir: Path = rig.rdir
    seen = {"s": -1}
    moving = next(p for p in frozen.PATHS if frozen.NODES[p][1] == "float" and "S" in frozen.CHANNELS[p])

    def each(r: TC.Rig) -> None:          # the file changes every second, and a value of the source every tick
        s = int(r.clock.monotonic())
        r.src.values[moving] = 1.25 + (r.clock.monotonic() % 7)
        if s != seen["s"]:
            seen["s"] = s
            put(rdir, dict(REPORT, **{TEMP_L: 17.5 + 0.5 * (s % 20)}))

    rig.run(900, each)
    times = [p.t - rig.t0 for p in rig.at(TC.CONFIG_UPDATE) if any(k in json.loads(p.payload)["state"]["reported"] for k in cockpit_keys(twin))]
    assert len(times) >= 5 and TC.smallest_gap_ms(times) >= twin.cockpit.MIN_INTERVAL_S * 1000
    shadow_times = [p.t - rig.t0 for p in rig.fake.published if p.topic != TC.TELEMETRY_TOPIC]
    assert TC.most_in_a_closed_window(shadow_times) <= twin.limits.SHADOW_MAX_PER_WINDOW


def test_the_worst_case_config_update_stays_under_the_shadow_cap(twin, frozen):
    S = twin.shadowdoc
    status = {"image_id": "sha256:" + "f" * 64, "scenario": "a" + "-" * 47, "result": "rolled-back"}
    longest = {"0x1140050e": 0x31, "0x11400600": 0x24, "0x11400601": 0x42, "0x11400602": 0x72, "0x11400603": 0x65, "0x11200604": False,
               "0x11400605": 0x91, "0x15600503:0x1": 27.5, "0x15600503:0x4": 27.5, "0x15600503:0x10": 27.5, "0x15600503:0x40": 27.5,
               "0x15600503:0x20": 27.5, LINK: "down"}
    assert sorted(longest) == sorted(cockpit_keys(twin))
    payload = S.reported(S.config_state(10, frozen.PATHS, status, longest))
    assert len(frozen.PATHS) == 16 and len(payload) <= twin.limits.SHADOW_MAX_BYTES
    assert json.loads(payload)["state"]["reported"] == dict({"rate_hz": 10, "paths": list(frozen.PATHS)}, **status, **longest)
    assert len(encode(longest)) <= twin.cockpit.REPORT_MAX_BYTES


# ============================================================ down

def _entry_run(twin: Any, frozen: Any, tmp_path: Path, env_over: Dict[str, Optional[str]], seconds: float = 10.0) -> Any:
    """connector.main on fakes with a fake shadow behind the fake uplink, stopped by SIGTERM after `seconds`."""
    clock = twin.connector.ManualClock(t=1000.0, wall_ms=TC.T0_MS)
    fake = twin.uplink.FakeUplink(clock=clock)
    shadow = TC.FakeShadow(fake)
    shadow.cloud("config", {TEMP_L: 21.5})
    handlers: Dict[int, Any] = {}

    def end(c: Any) -> None:
        if signal.SIGTERM in handlers and c.monotonic() - 1000.0 >= seconds:
            handlers[signal.SIGTERM](signal.SIGTERM, None)
            path = Path(env.get("SDV_TWIN_COCKPIT_DESIRED") or tmp_path) / "desired.json"
            fake.desired_at_the_end = json.loads(path.read_bytes()) if path.exists() else None     # the stop removes it

    clock.on_sleep.append(end)
    out = io.StringIO()
    (tmp_path / "spool").mkdir(parents=True)
    given: Dict[str, Optional[str]] = dict(SDV_TWIN_THING=TC.THING, SDV_TWIN_RULE=TC.RULE, SDV_TWIN_SPOOL=str(tmp_path / "spool"),
                                           SDV_TWIN_SCHEMA=str(TC.SCHEMA_FILE), SDV_TWIN_STATUS=str(tmp_path / "no-status"),
                                           SDV_TWIN_CONSENT="bench-without-consent-record")
    given.update(env_over)
    env = {k: v for k, v in given.items() if v is not None}
    saved = twin.connector.signal.signal
    twin.connector.signal.signal = lambda signum, handler: handlers.__setitem__(signum, handler)
    try:
        rc = twin.connector.main([], env=env, make_uplink=lambda e, topics: fake, make_source=lambda target: twin.source.FakeSource(
            TC.normal_values(frozen)), clock=clock, out=out, frozen=frozen)
    finally:
        twin.connector.signal.signal = saved
    return rc, fake, out


def test_desired_json_is_written_only_with_the_downlink_switch_on(twin, frozen, tmp_path, capsys):
    rdir, ddir = tmp_path / "r", tmp_path / "d"
    rdir.mkdir()
    ddir.mkdir()
    put(rdir, REPORT)
    base = {"SDV_TWIN_COCKPIT_REPORT": str(rdir), "SDV_TWIN_COCKPIT_DESIRED": str(ddir)}
    clock = twin.connector.ManualClock(t=1000.0, wall_ms=TC.T0_MS)
    env = {"SDV_TWIN_THING": TC.THING, "SDV_TWIN_RULE": TC.RULE, "SDV_TWIN_SPOOL": str(tmp_path / "assembled-spool"),
           "SDV_TWIN_SCHEMA": str(TC.SCHEMA_FILE), "SDV_TWIN_STATUS": str(tmp_path / "no-status"), "SDV_TWIN_COCKPIT_REPORT": "",
           "SDV_TWIN_CONSENT": "bench-without-consent-record"}
    off = twin.connector._assemble(env, lambda e, topics: twin.uplink.FakeUplink(clock=clock), lambda target: twin.source.FakeSource(
        TC.normal_values(frozen)), clock, io.StringIO(), frozen)
    assert off.cockpit_report_dir is None and off.cockpit_desired_dir is None          # an empty setting is no setting
    for n, switch in enumerate((None, "", "0")):
        rc, _fake, out = _entry_run(twin, frozen, tmp_path / ("off%d" % n), dict(base, SDV_TWIN_COCKPIT_DOWNLINK=switch))
        assert rc == 0 and list(ddir.iterdir()) == [] and '"desired"' not in out.getvalue()
    rc, fake, out = _entry_run(twin, frozen, tmp_path / "on", dict(base, SDV_TWIN_COCKPIT_DOWNLINK="1"))
    doc = fake.desired_at_the_end
    assert rc == 0 and sorted(doc["keys"]) == [TEMP_L] and doc["keys"][TEMP_L]["desired"] == 21.5
    capsys.readouterr()
    for n, (over, why) in enumerate((({"SDV_TWIN_COCKPIT_DOWNLINK": "yes"}, "switch"),
                                     ({"SDV_TWIN_COCKPIT_DESIRED": None, "SDV_TWIN_COCKPIT_DOWNLINK": "1"}, "dir"),
                                     ({"SDV_TWIN_COCKPIT_REPORT": None, "SDV_TWIN_COCKPIT_DOWNLINK": "1"}, "dir"))):
        rc, fake, out = _entry_run(twin, frozen, tmp_path / ("bad%d" % n), dict(base, **over))
        err = capsys.readouterr().err
        assert rc == 2 and fake.connects == 0 and err == "connector: %s\n" % twin.connector.REFUSALS["cockpit"], (why, err)
        assert str(tmp_path) not in err


def test_desired_json_is_replaced_whole_by_a_get_and_merged_key_by_key_by_a_delta(twin, frozen, tmp_path):
    rig = ck_rig(twin, frozen, tmp_path, downlink=True)
    reported_by_hand(rig, {DISTANCE: 0x23})
    cloud(rig, {DISTANCE: 0x23, TEMP_L: 21.5})                               # the distance equals reported: in no delta
    rig.start().run(3)
    stamps = rig.shadow.docs["config"]["stamps"]
    doc = desired_doc(rig)
    assert doc is not None and doc["version"] == 3 and doc["connection"] == 1
    made = {k: doc["keys"][k].pop("made") for k in doc["keys"]}
    assert made[TEMP_L] <= made[DISTANCE]                                    # a delta dated the temperature too: the earlier time stands
    assert doc["keys"] == {DISTANCE: {"desired": 0x23, "desired_ts": stamps["desired"][DISTANCE], "reported_ts": stamps["reported"][DISTANCE],
                                      "reported": 0x23},
                           TEMP_L: {"desired": 21.5, "desired_ts": stamps["desired"][TEMP_L], "reported_ts": None, "reported": None}}
    cloud(rig, {FUEL: 0x41})                                                 # a delta of the temperature and the fuel volume
    rig.run(3)
    doc = desired_doc(rig)
    assert doc is not None and sorted(doc["keys"]) == sorted([DISTANCE, TEMP_L, FUEL])
    assert doc["keys"][DISTANCE]["reported_ts"] == stamps["reported"][DISTANCE] and doc["shadow_version"] == rig.shadow.docs["config"]["version"]
    cloud(rig, {TEMP_L: None})                                               # gone from desired: a delta does not say so ...
    rig.run(3)
    doc = desired_doc(rig)
    assert doc is not None and TEMP_L in doc["keys"]
    rig.fake.resume()                                                        # ... the next get's answer does
    rig.run(3)
    doc = desired_doc(rig)
    assert doc is not None and sorted(doc["keys"]) == sorted([DISTANCE, FUEL]) and doc["connection"] == 2


def test_a_message_older_than_the_last_applied_version_leaves_desired_json_as_it_was(twin, frozen, tmp_path):
    rig = ck_rig(twin, frozen, tmp_path, downlink=True)
    cloud(rig, {TEMP_L: 21.5})
    rig.start().run(3)
    before = (rig.ddir / "desired.json").read_bytes()
    stale = rig.conn.counters["stale"]
    late = {"state": {TEMP_R: 26.5}, "metadata": {TEMP_R: {"timestamp": 1}}, "version": 1, "timestamp": 1}
    rig.fake.deliver(TC.CONFIG_DELTA, json.dumps(late).encode("utf-8"))
    rig.run(3)
    assert (rig.ddir / "desired.json").read_bytes() == before and rig.conn.counters["stale"] == stale + 1


@pytest.mark.parametrize("bad", [2 ** 64, -1, 2 ** 40], ids=["over", "under", "later"])
def test_one_impossible_stamp_does_not_have_the_agent_refuse_the_wishes_after_it(twin, frozen, tmp_path, bad):
    """Found by sdv/fuzz/py_connector.py: a delta merges, so a key with such a stamp stayed in desired.json and the agent
    refused the whole file, the good wishes of later messages with it, until the next get's answer."""
    rig = ck_rig(twin, frozen, tmp_path, downlink=True)
    reported_by_hand(rig, {UNIT: 0x31})
    rig.start().run(3)
    now, version = 1_800_000_000, rig.shadow.docs["config"]["version"]

    def send(keys, stamp, n, timestamp):
        doc = {"state": keys, "metadata": {k: {"timestamp": stamp} for k in keys}, "version": version + n, "timestamp": timestamp}
        rig.fake.deliver(TC.CONFIG_DELTA, json.dumps(doc).encode("utf-8"))
        rig.run(2)

    def taken():
        parsed, why = TR.cr.parse_desired((rig.ddir / "desired.json").read_bytes(), TR.cr.APPLY, BOOT)
        assert why is None and parsed is not None
        return {k: w.desired for k, w in parsed.keys.items()}

    send({TEMP_L: 21.5}, bad, 1, now)
    send({TEMP_R: 26.5}, now + 1, 2, now + 1)
    assert taken() == {TEMP_R: 26.5}
    send({TEMP_L: 22.0}, 2 ** 40, 3, 2 ** 40)                                 # a key and its message ahead together ...
    assert taken() == {TEMP_L: 22.0, TEMP_R: 26.5}
    gets = rig.conn.counters["sent_get"]
    rig.shadow.now_s, rig.shadow.docs["config"]["version"] = now + 1, version + 3
    cloud(rig, {TEMP_R: 26.5, FUEL: 0x41})                                    # ... and a good one after them: the service's time went back,
    rig.run(3)                                                                # so a get's answer gives the times anew
    assert taken() == {TEMP_R: 26.5, FUEL: 0x41} and rig.conn.counters["sent_get"] > gets


def test_a_stamp_a_little_after_its_message_is_taken_and_a_refused_one_leaves_the_earlier_wish(twin, frozen, tmp_path):
    rig = ck_rig(twin, frozen, tmp_path, downlink=True)
    reported_by_hand(rig, {UNIT: 0x31})
    rig.start().run(3)
    now, version = 1_800_000_000, rig.shadow.docs["config"]["version"]

    def send(topic, keys, n, timestamp):
        meta = {k: {"timestamp": ts} for k, (_v, ts) in keys.items()}
        state = {k: v for k, (v, _ts) in keys.items()}
        delta = topic == TC.CONFIG_DELTA
        doc = {"state": state if delta else {"desired": state}, "metadata": meta if delta else {"desired": meta},
               "version": version + n, "timestamp": timestamp}
        rig.fake.deliver(topic, json.dumps(doc).encode("utf-8"))
        rig.run(2)
        parsed, why = TR.cr.parse_desired((rig.ddir / "desired.json").read_bytes(), TR.cr.APPLY, BOOT)
        assert why is None and parsed is not None
        return {k: (w.desired, w.desired_ts) for k, w in parsed.keys.items()}

    good = {TEMP_L: (21.5, now + 5)}
    assert send(TC.CONFIG_DELTA, good, 1, now) == good                         # the lead's end is taken
    both = dict(good, **{TEMP_R: (26.5, now)})
    assert send(TC.CONFIG_DELTA, {TEMP_R: (26.5, now)}, 2, now) == both        # and the next message leaves it
    late = {TEMP_L: (19.0, now + 7), FUEL: (0x41, now + 1)}
    both[FUEL] = (0x41, now + 1)
    assert send(TC.CONFIG_DELTA, late, 3, now + 1) == both                     # one second over: the earlier wish stays
    late = {TEMP_L: (19.0, 2 ** 64), TEMP_R: (26.5, now), FUEL: (0x41, now + 1)}
    assert send(TC.CONFIG_GET + "/accepted", late, 4, now + 2) == both         # so in a get's answer


def test_only_the_eight_settable_keys_of_their_kind_reach_desired_json(twin, frozen, tmp_path):
    rig = ck_rig(twin, frozen, tmp_path, downlink=True)
    cloud(rig, {SPEED: 0x91, REAR: 20.0, "0x15600503:0x2": 20.0, DISTANCE: "0x23", BOOL_KEY: 1, TEMP_R: True, LINK: "up",
                TEMP_L: 21.5, FUEL: 0x99})
    rig.start().run(3)
    doc = desired_doc(rig)
    assert doc is not None and {k: e["desired"] for k, e in doc["keys"].items()} == {TEMP_L: 21.5, FUEL: 0x99}
    # speed, a rear area, a string, an int and a bool, in the get's answer and in every delta after it (a delta repeats them)
    assert rig.conn.counters["cockpit_dropped"] == 5 * (1 + rig.conn.counters["deltas"])
    cloud(rig, {TEMP_R: 22})                                                 # a whole number of degrees is a temperature, as a float
    rig.run(3)
    doc = desired_doc(rig)
    assert doc is not None and doc["keys"][TEMP_R]["desired"] == 22.0 and type(doc["keys"][TEMP_R]["desired"]) is float
    assert set(doc) == {"version", "boot", "connection", "shadow_version", "timestamp", "keys"}
    assert all(set(e) == {"desired", "desired_ts", "reported_ts", "reported", "made"} for e in doc["keys"].values())
    assert set(doc["keys"]) <= set(twin.cockpit.SETTABLE)
    dropped = rig.conn.counters["cockpit_dropped"]
    cloud(rig, {TEMP_R: 10 ** 400})                                          # an integer no float holds: dropped like any other, no error
    rig.run(3)
    assert rig.conn.counters["cockpit_dropped"] > dropped and not rig.conn._stopped and desired_doc(rig) is not None


def test_desired_json_is_written_temp_then_rename_and_only_when_its_bytes_change(twin, frozen, tmp_path):
    rig = ck_rig(twin, frozen, tmp_path, downlink=True)
    cloud(rig, {TEMP_L: 21.5})
    TC.FileAudit.start()
    try:
        rig.start().run(3)
        rig.conn.step()
        rig.run(130)                                                         # deltas repeat it: the bytes do not change
    finally:
        audit = TC.FileAudit.stop()
    target = str((rig.ddir / "desired.json").resolve())
    inside = [(e, p, w) for e, p, w in audit if any(TC.under(x, rig.ddir) for x in p)]
    writes = [(e, p) for e, p, w in inside if w]
    assert writes[0] == ("os.remove", [target])                             # an earlier process's file, at the start
    writes = writes[1:]
    # the fake service's clock goes a second on at the car's report, with no time passed: the wish is that much older, once
    assert len(writes) == 4 and rig.conn.counters["desired_written"] == 2
    for made, renamed in (writes[:2], writes[2:]):
        assert made[0] == "open" and made[1][0] != target and renamed == ("os.rename", [made[1][0], target])
    assert not [p for e, p, w in audit if w and any(TC.under(x, rig.rdir) for x in p)]          # the report directory: read only


def test_no_desired_or_reported_value_and_no_key_is_in_any_log_line(twin, frozen, tmp_path):
    rig = ck_rig(twin, frozen, tmp_path, downlink=True, report=dict(REPORT, **{TEMP_L: 23.5}))
    cloud(rig, {TEMP_R: 26.5, DISTANCE: 0x23})
    rig.start().run(130)
    assert desired_doc(rig) is not None and carrying(rig)
    rig.stop()
    text = rig.out.getvalue()
    assert "23.5" not in text and "26.5" not in text and "0x1" not in text and LINK not in text
    desired = rig.log("desired")
    assert desired and all(set(r) <= {"event", "t", "ok", "keys", "error"} and isinstance(r.get("keys", 0), int) for r in desired)
    assert all(k.islower() and "0x" not in k for k in rig.conn.counters)


def test_the_on_demand_get_goes_once_per_cockpit_report_and_carries_the_reports_stamp(twin, frozen, tmp_path):
    rig = ck_rig(twin, frozen, tmp_path, downlink=True, report=REPORT).start().run(5)
    assert carrying(rig) == [REPORT] and rig.conn.counters["sent_get"] == 1
    cloud(rig, {DISTANCE: 0x23})                                             # a cockpit key in a delta, after a cockpit report: one get
    rig.run(5)
    assert rig.conn.counters["sent_get"] == 2 and rig.conn.counters["cockpit_gets"] == 1
    doc = desired_doc(rig)
    stamps = rig.shadow.docs["config"]["stamps"]
    assert doc is not None and doc["keys"][DISTANCE]["reported_ts"] == stamps["reported"][DISTANCE]
    cloud(rig, {TEMP_L: 21.5})                                               # no cockpit report since that answer: no get
    cloud(rig, {"rate_hz": 10})                                              # a report follows; its delta repeats the cockpit keys
    rig.run(170)
    assert rig.conn.counters["sent_get"] == 2


# ============================================================ further cases of the report and the desired file

def test_a_get_rejected_other_than_as_no_shadow_keeps_the_known_view_and_asks_again(twin, frozen, tmp_path):
    rig = ck_rig(twin, frozen, tmp_path, report=REPORT).start().run(5)
    assert carrying(rig) == [REPORT] and rig.conn.counters["sent_get"] == 1
    cloud(rig, {DISTANCE: 0x23})                                             # a delta naming a cockpit key
    rig.run(1)
    rig.fake.deliver(TC.CONFIG_GET + "/rejected", json.dumps({"code": 429, "message": "Too Many Requests"}).encode("utf-8"))
    rig.run(65)
    assert carrying(rig) == [REPORT]                                         # the known view stands: nothing re-sent
    assert rig.conn.counters["sent_get"] == 2 and rig.conn.counters["cockpit_gets"] == 1          # asked again, a minute on


def test_a_get_with_no_answer_is_asked_once_more_soon_and_then_a_spacing_apart_until_an_answer(twin, frozen, tmp_path):
    rig = ck_rig(twin, frozen, tmp_path, report=REPORT, shadow=False).start().run(600)
    assert rig.times(TC.CONFIG_GET) == [0.0, 5.0, 185.0, 365.0, 545.0] and carrying(rig) == []
    assert rig.conn.counters["cockpit_gets"] == 4


def test_a_setting_and_an_update_in_one_window_a_decided_wish_is_cleared_and_the_new_version_shown_at_once(twin, frozen, tmp_path):
    """Values that move, so that a document is due every minute; a setting turned in the car, a wish decided by the agent,
    then an update: neither the clear nor the new version waits for the window to move on."""
    rig = ck_rig(twin, frozen, tmp_path, downlink=True, report=REPORT)
    rig.start().run(130, TC._moving)
    put(rig.rdir, dict(REPORT, **{TEMP_L: 20.0}))                            # the setting's report
    rig.run(60, TC._moving)
    cloud(rig, {DISTANCE: 0x23})
    rig.run(10, TC._moving)
    put(rig.rdir, dict(REPORT, **{TEMP_L: 20.0, DISTANCE: 0x23}))
    outcome_file(rig, {DISTANCE: (stamp(rig, "desired", DISTANCE), "applied")})
    rig.run(62, TC._moving)
    assert DISTANCE not in rig.shadow.docs["config"]["desired"]
    TC.put_status(rig.status_dir, TC.status_bytes())
    rig.run(2, TC._moving)
    assert rig.shadow.docs["config"]["reported"]["image_id"] is not None
    assert not any(v for k, v in rig.conn.counters.items() if k.startswith("refused_"))
    shadow = [p.t for p in rig.fake.published if p.topic != TC.TELEMETRY_TOPIC]
    assert TC.most_in_a_closed_window(shadow) <= twin.limits.SHADOW_MAX_PER_WINDOW


def test_settings_written_before_a_connection_whose_first_two_gets_were_lost_still_arrive(twin, frozen, tmp_path):
    rig = ck_rig(twin, frozen, tmp_path, downlink=True, report=REPORT)
    reported_by_hand(rig, REPORT)
    cloud(rig, {FUEL: 0x41})                                                 # wished for before the car was there
    answers, rig.fake.on_publish = rig.fake.on_publish, None                 # no answer and no delta comes
    rig.start().run(100)
    assert rig.conn.counters["sent_get"] == 2 and not (rig.ddir / "desired.json").exists()
    rig.fake.on_publish = answers                                            # the link is good again
    rig.run(90)
    assert rig.conn.counters["sent_get"] == 3
    assert json.loads((rig.ddir / "desired.json").read_text(encoding="utf-8"))["keys"][FUEL]["desired"] == 0x41
    rig.run(170)
    assert rig.conn.counters["sent_get"] == 3
    shadow = [p.t for p in rig.fake.published if p.topic != TC.TELEMETRY_TOPIC]
    assert TC.most_in_a_closed_window(shadow) <= twin.limits.SHADOW_MAX_PER_WINDOW


def test_a_report_the_service_rejected_is_not_taken_as_known_and_its_keys_go_again(twin, frozen, tmp_path):
    rig = ck_rig(twin, frozen, tmp_path, report=REPORT)
    taken = rig.fake.on_publish
    rejected: List[bytes] = []

    def reject_one(topic: str, payload: bytes) -> None:          # the service throttles the first report with cockpit keys
        if topic == TC.CONFIG_UPDATE and LINK.encode("ascii") in payload and not rejected:
            rejected.append(payload)
            rig.fake.deliver(rig.topics.config_update_rejected, json.dumps({"code": 429, "message": "Too Many Requests"}).encode("utf-8"))
            return
        taken(topic, payload)

    rig.fake.on_publish = reject_one
    rig.start().run(130)
    assert len(rejected) == 1 and rig.conn.counters["rejected_config"] == 1
    assert carrying(rig) == [REPORT, REPORT]
    assert {k: rig.shadow.docs["config"]["reported"][k] for k in REPORT} == REPORT


def test_a_whole_number_temperature_in_the_shadow_is_the_same_temperature_and_is_not_sent_again(twin, frozen, tmp_path):
    whole = {k: (19.0 if type(v) is float else v) for k, v in REPORT.items()}
    rig = ck_rig(twin, frozen, tmp_path, report=whole)
    reported_by_hand(rig, {k: (int(v) if type(v) is float else v) for k, v in whole.items()})
    rig.start().run(100)
    rig.fake.resume()
    rig.run(100)
    assert rig.conn.counters["resumed"] == 1 and carrying(rig) == []
    C = twin.cockpit
    assert C.known_same(TEMP_L, 19, 19.0) and not C.known_same(TEMP_L, True, 1.0) and not C.known_same(DISTANCE, 36.0, 0x24)


def test_a_key_a_delta_brings_takes_its_reported_stamp_from_the_gets_answer(twin, frozen, tmp_path):
    rig = ck_rig(twin, frozen, tmp_path, downlink=True)
    reported_by_hand(rig, {DISTANCE: 0x23})
    rig.start().run(3)
    cloud(rig, {DISTANCE: 0x24})                                             # an operator's write while the car is online
    rig.run(3)
    doc = desired_doc(rig)
    stamps = rig.shadow.docs["config"]["stamps"]
    assert doc is not None and dict(doc["keys"][DISTANCE], made=0) == {
        "desired": 0x24, "desired_ts": stamps["desired"][DISTANCE], "reported_ts": stamps["reported"][DISTANCE], "reported": 0x23, "made": 0}
    assert rig.conn.counters["sent_get"] == 1


def test_desired_json_of_an_earlier_process_is_removed_at_the_start_with_the_switch_on(twin, frozen, tmp_path):
    rig = ck_rig(twin, frozen, tmp_path, downlink=True, shadow=False)
    (rig.ddir / "desired.json").write_bytes(b'{"connection":2,"keys":{},"shadow_version":9,"timestamp":1,"version":1}\n')
    rig.start().run(300)
    assert not (rig.ddir / "desired.json").exists() and rig.conn.counters["desired_failed"] == 0
    other = tmp_path / "other"
    other.mkdir()
    rig = ck_rig(twin, frozen, other, downlink=True, shadow=False)
    (rig.ddir / "desired.json").mkdir()                                      # it cannot be removed: logged once, no value
    rig.start().run(3)                                                       # tried at the start and once a second, counted each time
    assert rig.conn.counters["desired_failed"] == 5 and [r["ok"] for r in rig.log("desired")] == [False]


def test_with_the_switch_off_a_desired_file_left_in_the_directory_is_not_touched(twin, frozen, tmp_path):
    rdir, ddir = tmp_path / "r", tmp_path / "d"
    rdir.mkdir()
    ddir.mkdir()
    left = b'{"connection":1,"keys":{},"shadow_version":3,"timestamp":1,"version":1}\n'
    (ddir / "desired.json").write_bytes(left)
    rc, _fake, _out = _entry_run(twin, frozen, tmp_path / "off", {"SDV_TWIN_COCKPIT_REPORT": str(rdir), "SDV_TWIN_COCKPIT_DESIRED": str(ddir)})
    assert rc == 0 and (ddir / "desired.json").read_bytes() == left


def test_a_desired_directory_that_cannot_be_written_is_logged_when_the_error_changes(twin, frozen, tmp_path):
    rig = ck_rig(twin, frozen, tmp_path, downlink=True)
    cloud(rig, {TEMP_L: 21.5})
    rig.ddir.rmdir()
    rig.start().run(120)
    failed = [r for r in rig.log("desired") if not r["ok"]]
    assert rig.conn.counters["desired_failed"] >= 100 and len(failed) == 1 and failed[0]["error"] == "FileNotFoundError"
    rig.ddir.mkdir()
    rig.run(3)
    assert rig.conn.counters["desired_written"] == 1 and [r["ok"] for r in rig.log("desired")] == [False, True]


def test_an_enum_code_outside_32_bits_does_not_reach_desired_json(twin, frozen, tmp_path):
    rig = ck_rig(twin, frozen, tmp_path, downlink=True)
    cloud(rig, {DISTANCE: 2 ** 32, "0x1140050e": -1, FUEL: 0xFFFFFFFF, TEMP_L: 21.5})
    rig.start().run(3)
    doc = desired_doc(rig)
    assert doc is not None and sorted(doc["keys"]) == sorted([FUEL, TEMP_L]) and rig.conn.counters["cockpit_dropped"] >= 2


def test_the_readme_and_cockpit_py_say_a_withdrawn_key_stays_until_a_gets_answer(twin):
    for said in (" ".join(CONNECTOR_README.read_text(encoding="utf-8").split()), " ".join(twin.cockpit.__doc__.split())):
        assert "withdrawn" in said.lower() and "removes one" in said and "connection" in said and "from 1" in said


# ============================================================ config beside the cockpit

def test_configs_four_keys_behave_as_before_with_cockpit_keys_beside_them(twin, frozen, tmp_path):
    for downlink in (False, True):
        base = tmp_path / ("downlink-%s" % downlink)
        base.mkdir()
        rig = ck_rig(twin, frozen, base, downlink=downlink)
        cloud(rig, {"rate_hz": 10, "paths": [frozen.PATHS[0]], TEMP_L: 21.5, SPEED: 0x91, "image_id": TC.IMAGE_ID})
        rig.start().run(3)
        assert (rig.conn.rate_hz, rig.conn.effective) == (10, (frozen.PATHS[0],))
        assert rig.conn.counters["ignored"] == 0 and rig.conn.counters["spool_written"] == 1
        assert rig.reports()[-1] == {"rate_hz": 10, "paths": [frozen.PATHS[0]]}
        doc = desired_doc(rig)
        if downlink:
            assert doc is not None and sorted(doc["keys"]) == [TEMP_L]
            assert rig.conn.counters["cockpit_dropped"] == 1 + rig.conn.counters["deltas"]          # the speed, in each message
        else:
            assert doc is None and rig.conn.counters["cockpit_dropped"] == 0
    C = twin.config.Config(frozen.PATHS)
    out = C.apply({"rate_hz": 10, TEMP_L: 21.5, "0x15600503:0x2": 1, LINK: "up"}, full=False)
    assert (out.changed, out.ignored, out.cockpit) == (True, 2, {TEMP_L: 21.5})


def test_the_readme_and_the_docstrings_say_what_the_cockpit_part_does(twin):
    text = CONNECTOR_README.read_text(encoding="utf-8")
    assert "\n## The cockpit part\n" in text and text.index("## The cockpit part") < text.index("## What it is not")
    for word in ("SDV_TWIN_COCKPIT_REPORT", "SDV_TWIN_COCKPIT_DESIRED", "SDV_TWIN_COCKPIT_DOWNLINK", "report.json", "desired.json",
                 "cockpit_refused", "temp-then-rename", "byte for byte"):
        assert word in text, word
    doc = twin.connector.__doc__
    assert "SDV_TWIN_COCKPIT_REPORT" in doc and "cockpit" in doc and "Does not demonstrate" in twin.cockpit.__doc__
    assert "cockpit.py" in TC._load("sdv_connector_build_image_for_the_link", REPO / "sdv" / "connector" / "build_image.py").MODULES


# ============================================================ desired.json version 2, the stale view, touched keys, the clear

UNIT = "0x1140050e"
TIRE = "0x11400602"
ARC = "0x11400603"
DOWN = dict(REPORT, cockpit_link="down")
REJECTED = json.dumps({"code": 429, "message": "Too Many Requests"}).encode("utf-8")
NO_SHADOW = json.dumps({"code": 404, "message": "No shadow exists"}).encode("utf-8")


def mk(twin: Any, frozen: Any, tmp_path: Path, name: str, **kw: Any) -> TC.Rig:
    base = tmp_path / name
    base.mkdir()
    return ck_rig(twin, frozen, base, **kw)


def entry(rig: TC.Rig, key: str) -> Any:
    doc = desired_doc(rig)
    assert doc is not None
    e = doc["keys"][key]
    return (e["reported_ts"], e["reported"])


def stamp(rig: TC.Rig, section: str, key: str) -> int:
    return rig.shadow.docs["config"]["stamps"][section][key]


def outcome_file(rig: TC.Rig, keys: Dict[str, Any]) -> None:
    """outcome.json in the agent's form (cockpit_rule.encode_outcome): {key: (desired_ts, outcome)}."""
    doc = {"version": 1, "keys": {k: {"desired_ts": ts, "outcome": o} for k, (ts, o) in keys.items()}}
    (rig.rdir / "outcome.json").write_bytes(encode(doc))          # type: ignore[attr-defined]


def updates(rig: TC.Rig) -> List[Dict[str, Any]]:
    """Each `config` update's state, whole."""
    return [json.loads(p.payload)["state"] for p in rig.at(TC.CONFIG_UPDATE)]


def clears(rig: TC.Rig) -> List[Dict[str, Any]]:
    """Of each `config` update that carried a clear: its desired part and its cockpit_last."""
    return [{"desired": s["desired"], "last": s["reported"].get("cockpit_last")} for s in updates(rig) if "desired" in s]


def run_until(rig: TC.Rig, cond: Any, limit: int = 600) -> None:
    """The rig run a second at a time until cond() holds (at most `limit` seconds)."""
    for _ in range(limit):
        if cond():
            return
        rig.run(1)
    raise AssertionError("not met in %d s" % limit)


def hold_all(rig: TC.Rig) -> None:
    """The service takes nothing more: no get answered, no update applied, no delta (a connection whose replies are lost)."""
    rig.fake.on_publish = lambda topic, payload: None


def hold_gets(rig: TC.Rig) -> Any:
    """The service answers no get until the returned function is called (a get in flight)."""
    answer = rig.fake.on_publish
    rig.fake.on_publish = lambda topic, payload: None if topic.endswith("/get") else answer(topic, payload)

    def release() -> None:
        rig.fake.on_publish = answer
    return release


def answer_now(rig: TC.Rig) -> None:
    rig.shadow._get("config")


def captured_answer(rig: TC.Rig) -> bytes:
    """The get's answer as the shadow stands now, not delivered."""
    got: List[Dict[str, Any]] = []
    emit = rig.shadow._emit
    rig.shadow._emit = lambda name, suffix, doc: got.append(doc)
    try:
        rig.shadow._get("config")
    finally:
        rig.shadow._emit = emit
    return json.dumps(got[0]).encode("utf-8")


def test_desired_json_is_version_3_with_the_reported_value_beside_its_stamp(twin, frozen, tmp_path):
    rig = ck_rig(twin, frozen, tmp_path, downlink=True)
    reported_by_hand(rig, {DISTANCE: 0x23, TEMP_L: 18, FUEL: True, UNIT: 0x31})
    rig.shadow.docs["config"]["stamps"]["reported"].pop(UNIT)                # a reported value with no stamp of it
    cloud(rig, {DISTANCE: 0x24, TEMP_L: 21.5, FUEL: 0x41, BOOL_KEY: False, UNIT: 0x30})
    rig.start().run(3)
    doc = desired_doc(rig)
    assert doc is not None and doc["version"] == twin.cockpit.DESIRED_VERSION == 3
    assert all(set(e) == {"desired", "desired_ts", "reported_ts", "reported", "made"} for e in doc["keys"].values())
    assert doc["keys"][DISTANCE] == {"desired": 0x24, "desired_ts": stamp(rig, "desired", DISTANCE),
                                     "reported_ts": stamp(rig, "reported", DISTANCE), "reported": 0x23,
                                     "made": doc["keys"][DISTANCE]["made"]}
    left = doc["keys"][TEMP_L]
    assert left["reported_ts"] == stamp(rig, "reported", TEMP_L) and left["reported"] == 18.0 and type(left["reported"]) is float
    for key in (FUEL, BOOL_KEY, UNIT):          # not of its kind (a bool for a code), none reported, no stamp: both null
        assert entry(rig, key) == (None, None), key


def test_a_key_a_delta_brings_takes_its_reported_value_from_the_gets_answer(twin, frozen, tmp_path):
    rig = ck_rig(twin, frozen, tmp_path, downlink=True)
    reported_by_hand(rig, {DISTANCE: 0x23, TEMP_L: 20})
    rig.start().run(3)
    cloud(rig, {DISTANCE: 0x24, TEMP_L: 22.5})                               # an operator's write while the car is online
    rig.run(3)
    assert entry(rig, DISTANCE) == (stamp(rig, "reported", DISTANCE), 0x23)
    left = entry(rig, TEMP_L)
    assert left == (stamp(rig, "reported", TEMP_L), 20.0) and type(left[1]) is float
    assert rig.conn.counters["sent_get"] == 1


def test_a_key_due_or_reported_since_the_answer_is_written_with_no_reported_view(twin, frozen, tmp_path):
    rig = ck_rig(twin, frozen, tmp_path, downlink=True, report=REPORT)
    reported_by_hand(rig, REPORT)
    cloud(rig, {DISTANCE: 0x23, FUEL: 0x41})
    rig.start().run(3)
    assert entry(rig, DISTANCE) == (stamp(rig, "reported", DISTANCE), 0x24) and entry(rig, FUEL)[1] == 0x42
    put(rig.rdir, DOWN)                                                      # a report of a key outside the view: the interval starts
    rig.run(2)
    assert carrying(rig) == [{LINK: "down"}]
    put(rig.rdir, dict(DOWN, **{DISTANCE: 0x23}))                            # due, held back by the interval
    rig.run(2)
    assert entry(rig, DISTANCE) == (None, None) and entry(rig, FUEL)[0] is not None
    put(rig.rdir, DOWN)                                                      # back to the known value: touched, still unknown
    rig.run(2)
    assert entry(rig, DISTANCE) == (None, None)
    release = hold_gets(rig)
    rig.run(60)                                                              # the touched key goes again; the get it asks is held
    assert carrying(rig)[-1] == {DISTANCE: 0x24}
    assert entry(rig, DISTANCE) == (None, None) and entry(rig, FUEL)[0] is not None
    assert rig.conn._view.keys[DISTANCE]["reported_ts"] is not None         # the nulls are written, never kept in the view
    version = desired_doc(rig)["shadow_version"]
    cloud(rig, {"rate_hz": 1})                                               # a delta that repeats the cockpit keys: it moves nothing
    rig.run(2)
    assert desired_doc(rig)["shadow_version"] == version and entry(rig, DISTANCE) == (None, None)
    gets, stale = rig.conn.counters["sent_get"], rig.conn.counters["stale"]
    old = captured_answer(rig)
    cloud(rig, {"rate_hz": 1})                                               # a delta overtakes that answer
    rig.run(1)
    asked = rig.conn.counters["cockpit_gets"]
    rig.fake.deliver(TC.CONFIG_GET + "/accepted", old)
    rig.run(2)
    assert rig.conn.counters["stale"] == stale + 1 and entry(rig, DISTANCE) == (None, None)          # dropped: the marks stand
    assert rig.conn.counters["sent_get"] == gets + 1                                                  # and one get more is asked
    assert rig.conn.counters["cockpit_gets"] == asked + 1                                             # counted as a cockpit get
    release()
    answer_now(rig)
    rig.run(2)
    assert entry(rig, DISTANCE) == (stamp(rig, "reported", DISTANCE), 0x24) and entry(rig, FUEL) == (stamp(rig, "reported", FUEL), 0x42)


def test_a_key_made_due_by_a_dropped_answer_while_another_is_carried_is_written_with_no_reported_view_at_once(twin, frozen, tmp_path):
    """The due part of the stale rule holds beside carried keys: a dropped answer replaces the known view, so a key whose
    file value now differs is due before the next tick marks it touched, and the step that reads that answer writes it null."""
    rig = ck_rig(twin, frozen, tmp_path, downlink=True, report=REPORT)
    reported_by_hand(rig, REPORT)
    cloud(rig, {DISTANCE: 0x23})
    rig.start().run(3)
    assert entry(rig, DISTANCE) == (stamp(rig, "reported", DISTANCE), 0x24)
    release = hold_gets(rig)
    put(rig.rdir, DOWN)                                                      # a report of a key outside the view: LINK is carried
    rig.run(2)
    assert carrying(rig) == [{LINK: "down"}] and rig.conn._ck_carried == {LINK}
    assert entry(rig, DISTANCE) == (stamp(rig, "reported", DISTANCE), 0x24)
    reported_by_hand(rig, dict(REPORT, **{DISTANCE: 0x25}))                  # the shadow's value of the key moves
    old = captured_answer(rig)
    cloud(rig, {"rate_hz": 1})                                               # a delta overtakes that answer
    rig.run(2)
    stale = rig.conn.counters["stale"]
    rig.fake.deliver(TC.CONFIG_GET + "/accepted", old)
    rig.run(0.1)                                                             # the one step that reads the dropped answer
    assert rig.conn.counters["stale"] == stale + 1 and rig.conn._ck_carried == {LINK}
    assert entry(rig, DISTANCE) == (None, None)
    release()


def touched_then_resend_with_a_get_in_flight(rig: TC.Rig, held: List[str]) -> int:
    """A -> B -> A of DISTANCE inside the interval; an operator's write of FUEL just before the paced re-send asks a get,
    which the service holds (`held`) and answers as the shadow stood before the re-send, delivered at the re-send (the get
    processed first). Returns the reported stamp the re-send gave."""
    rdir = rig.rdir                                                          # type: ignore[attr-defined]
    put(rdir, DOWN)                                                          # the interval starts
    rig.run(2)
    put(rdir, dict(DOWN, **{DISTANCE: 0x23}))
    rig.run(1)
    put(rdir, DOWN)
    rig.run(1)
    assert carrying(rig)[-1] == {LINK: "down"} and rig.conn._ck_touched == {DISTANCE}
    before = stamp(rig, "reported", DISTANCE)
    taken = rig.fake.on_publish
    old: List[bytes] = []

    def service(topic: str, payload: bytes) -> None:
        if topic.endswith("/get"):
            held.append(topic)                                               # in flight: answered by hand
            return
        if topic == TC.CONFIG_UPDATE and DISTANCE.encode("ascii") in payload and old:
            rig.fake.deliver(TC.CONFIG_GET + "/accepted", old.pop())          # the held get was processed before the re-send
        taken(topic, payload)

    rig.fake.on_publish = service
    n = len(carrying(rig))
    while len(carrying(rig)) == n:
        if not held and not old and rig.conn._ck_t is not None and rig.clock.monotonic() - rig.conn._ck_t >= 59.5:
            cloud(rig, {FUEL: 0x41})                                         # its delta asks the get
            rig.run(0.1)
            old.append(captured_answer(rig))
        rig.run(0.1)
        assert rig.now() < 300
    assert carrying(rig)[-1] == {DISTANCE: 0x24} and len(held) == 1 and not old
    after = stamp(rig, "reported", DISTANCE)
    assert after > before
    return after


def test_an_answer_of_a_get_sent_before_the_report_is_written_with_no_reported_view_and_asks_one_get(twin, frozen, tmp_path):
    """A get in flight when a report with cockpit keys goes may have been answered before the report; its answer
    shows the reported view from before it, ends no mark and asks the get once more; the next answer ends them."""
    rig = ck_rig(twin, frozen, tmp_path, downlink=True, report=REPORT)
    reported_by_hand(rig, REPORT)
    rig.start().run(3)
    held: List[str] = []
    after = touched_then_resend_with_a_get_in_flight(rig, held)
    gets, asked = rig.conn.counters["sent_get"], rig.conn.counters["cockpit_gets"]
    rig.run(2)                                                               # the pre-report answer is taken, then the delta
    assert rig.conn.counters["sent_get"] == gets + 1 and rig.conn.counters["cockpit_gets"] == asked + 1 and len(held) == 2
    cloud(rig, {DISTANCE: 0x23})                                             # an operator's write of the key, after the re-send
    rig.run(2)
    assert entry(rig, DISTANCE) == (None, None) and rig.conn.counters["sent_get"] == gets + 1
    answer_now(rig)                                                          # the answer of the get asked after the report
    rig.run(2)
    assert entry(rig, DISTANCE) == (after, 0x24)
    rig.run(120)
    assert rig.conn.counters["sent_get"] == gets + 1                         # one get, not more


def test_a_second_dropped_answer_asks_no_get_at_once_and_the_paced_get_a_minute_later(twin, frozen, tmp_path):
    """An answer dropped as older asks the get once; while that one's answer is dropped too (a shadow made anew with a
    lower version), the get goes again only cockpit.MIN_INTERVAL_S later, so the window keeps room for vss and config."""
    rig = ck_rig(twin, frozen, tmp_path, downlink=True, report=REPORT)
    reported_by_hand(rig, REPORT)
    cloud(rig, {DISTANCE: 0x23})
    rig.start().run(3)
    gets, stale = rig.conn.counters["sent_get"], rig.conn.counters["stale"]
    rig.conn._version += 1000                                                # every answer is older than what was applied
    answer_now(rig)
    rig.run(2)                                                               # dropped; its get's answer dropped too
    assert rig.conn.counters["stale"] == stale + 2 and rig.conn.counters["sent_get"] == gets + 1
    rig.run(50)
    assert rig.conn.counters["sent_get"] == gets + 1
    rig.run(15)
    assert rig.conn.counters["sent_get"] == gets + 2 and rig.conn.counters["stale"] == stale + 3
    rig.conn._version -= 1000                                                # the next answer is taken: the bound ends
    rig.run(65)
    assert rig.conn.counters["sent_get"] == gets + 3 and rig.conn.counters["stale"] == stale + 3
    rig.conn._version += 1000
    answer_now(rig)
    rig.run(0.1)
    rig.run(0.1)
    assert rig.conn.counters["sent_get"] == gets + 4                         # a dropped answer asks at once again


def in_flight(rig: TC.Rig) -> bytes:
    """One `config` get sent, which the service (hold_gets) does not answer; the answer it would have had now."""
    n = rig.conn.counters["sent_get"]
    rig.conn._get_due = True
    rig.run(0.1)
    assert rig.conn.counters["sent_get"] == n + 1
    return captured_answer(rig)


def touched_rig(twin: Any, frozen: Any, tmp_path: Path, decided: bool) -> TC.Rig:
    """DISTANCE wanted at the value the car holds, changed and changed back inside the interval: touched, so it goes
    again when the interval is over. `decided`: outcome.json decides it, so its report asks no get."""
    rig = ck_rig(twin, frozen, tmp_path, downlink=True, report=REPORT)
    rdir = rig.rdir                                                          # type: ignore[attr-defined]
    reported_by_hand(rig, REPORT)
    cloud(rig, {DISTANCE: 0x24})                                             # equal to the reported value: no delta
    rig.start().run(3)
    if decided:
        outcome_file(rig, {DISTANCE: (stamp(rig, "desired", DISTANCE), "would_apply")})
    put(rdir, DOWN)                                                      # the interval starts
    rig.run(1)
    rig.conn._get_due = True                                                 # an answer after it: no mark stands
    rig.run(1)
    put(rdir, dict(DOWN, **{DISTANCE: 0x23}))
    rig.run(1)
    put(rdir, DOWN)
    rig.run(1)
    assert carrying(rig) == [{LINK: "down"}] and rig.conn._ck_carried == set() and rig.conn._ck_touched == {DISTANCE}
    return rig


def re_send(rig: TC.Rig, before: int) -> int:
    """The rig run until the touched key went again; the reported stamp it has now, a new one."""
    run_until(rig, lambda: len(carrying(rig)) == 2, limit=70)
    assert carrying(rig)[1] == {DISTANCE: 0x24} and stamp(rig, "reported", DISTANCE) > before
    return stamp(rig, "reported", DISTANCE)


@pytest.mark.parametrize("lost", [False, True], ids=["every-get-answered", "one-get-unanswered"])
def test_a_lost_get_answer_does_not_hold_the_stale_marks_for_the_connection(twin, frozen, tmp_path, lost):
    """A get whose answer never came is counted lost, so it does not make every later answer of the connection
    count as of a get sent before the report."""
    rig = ck_rig(twin, frozen, tmp_path, downlink=True, report=REPORT)
    reported_by_hand(rig, REPORT)
    cloud(rig, {FUEL: 0x41})                                                 # undecided: its report asks a get
    if lost:
        release = hold_gets(rig)
        rig.start().run(twin.limits.CONFIG_GET_WAIT_S - 1)
        release()                                                            # the first get has no answer; the second has
        rig.run(4)
        assert rig.conn.counters["sent_get"] == 2
    else:
        rig.start().run(3)
    assert entry(rig, FUEL) == (stamp(rig, "reported", FUEL), 0x42)
    put(rig.rdir, dict(REPORT, **{FUEL: 0x41}))
    rig.run(3)
    assert carrying(rig) == [{FUEL: 0x41}]
    rig.run(70)
    assert entry(rig, FUEL) == (stamp(rig, "reported", FUEL), 0x41)
    rig.run(60)                                                              # the lost get is forgotten: the next report is as any other
    gets = rig.conn.counters["sent_get"]
    put(rig.rdir, REPORT)
    rig.run(3)
    assert carrying(rig)[1:] == [{FUEL: 0x42}]
    assert entry(rig, FUEL) == (stamp(rig, "reported", FUEL), 0x42) and rig.conn.counters["sent_get"] == gets + 1


@pytest.mark.parametrize("how", ["never-answered", "dropped-by-the-inbox"])
def test_a_reports_get_whose_answer_is_lost_is_asked_again_once_a_minute_later(twin, frozen, tmp_path, how):
    """A get counted lost while a mark stands, with none after it, goes again MIN_INTERVAL_S after it went."""
    rig = ck_rig(twin, frozen, tmp_path, downlink=True, report=REPORT)
    reported_by_hand(rig, REPORT)
    cloud(rig, {FUEL: 0x41})
    rig.start().run(3)
    release = hold_gets(rig)
    put(rig.rdir, dict(REPORT, **{FUEL: 0x41}))
    run_until(rig, lambda: rig.conn.counters["sent_get"] == 2, limit=3)
    if how == "dropped-by-the-inbox":
        rig.fake.deliver(TC.CONFIG_GET + "/accepted", captured_answer(rig))
        for _ in range(twin.limits.INBOX_MAX):
            rig.fake.deliver(rig.topics.vss_update_rejected, REJECTED)
        rig.run(0.2)
        assert rig.conn.counters["inbox_overflow"] == 1
    release()
    asked = rig.conn.counters["cockpit_gets"]
    rig.run(55)
    assert rig.conn.counters["sent_get"] == 2 and entry(rig, FUEL) == (None, None)
    rig.run(10)
    assert rig.conn.counters["sent_get"] == 3 and rig.conn.counters["cockpit_gets"] == asked + 1
    assert entry(rig, FUEL) == (stamp(rig, "reported", FUEL), 0x41)
    rig.run(160)
    assert rig.conn.counters["sent_get"] == 3


def test_a_lost_get_or_a_late_answer_with_no_mark_standing_asks_no_get(twin, frozen, tmp_path):
    rig = ck_rig(twin, frozen, tmp_path, downlink=True, report=REPORT)
    reported_by_hand(rig, REPORT)
    cloud(rig, {FUEL: 0x41})
    rig.start().run(3)
    release = hold_gets(rig)
    old = in_flight(rig)
    release()
    rig.run(100)
    assert rig.conn.counters["sent_get"] == 2                                # lost, and nothing waits for it
    for _ in range(2):                                                       # its late answer, then one of no get counted
        rig.fake.deliver(TC.CONFIG_GET + "/accepted", old)
        rig.run(35)
    assert rig.conn.counters["sent_get"] == 2 and entry(rig, FUEL) == (stamp(rig, "reported", FUEL), 0x42)


def test_a_resumed_connections_unanswered_first_get_keeps_its_own_rule_beside_a_mark(twin, frozen, tmp_path):
    """The re-ask of a connection's unanswered first get (after CONFIG_GET_WAIT_S, then CONFIG_REASK_S apart) is not put off by the lost get's
    paced one, though a mark of the connection before still stands."""
    rig = ck_rig(twin, frozen, tmp_path, downlink=True, report=REPORT)
    reported_by_hand(rig, REPORT)
    rig.start().run(3)
    put(rig.rdir, DOWN)
    rig.run(2)
    assert rig.conn._ck_carried == {LINK} and rig.conn.counters["sent_get"] == 1
    hold_all(rig)
    rig.fake.resume()
    rig.run(4)
    assert rig.conn.counters["sent_get"] == 2
    rig.run(3)
    assert rig.conn.counters["sent_get"] == 3
    rig.run(170)
    assert rig.conn.counters["sent_get"] == 3
    rig.run(30 + twin.limits.SHADOW_WAIT_MAX_S)                              # it may have to wait for room in the window
    assert rig.conn.counters["sent_get"] == 4


def test_a_lost_get_does_not_shorten_a_rejected_gets_pace(twin, frozen, tmp_path):
    rig = ck_rig(twin, frozen, tmp_path, downlink=True, report=REPORT)
    reported_by_hand(rig, REPORT)
    rig.start().run(3)
    put(rig.rdir, DOWN)                                                      # a mark stands
    rig.run(2)
    release = hold_gets(rig)
    in_flight(rig)
    in_flight(rig)
    rig.run(4)
    rig.fake.deliver(TC.CONFIG_GET + "/rejected", REJECTED)                  # one throttled; the other is counted lost after it
    rig.run(0.1)
    release()
    gets = rig.conn.counters["sent_get"]
    rig.run(twin.cockpit.MIN_INTERVAL_S - 1)
    assert rig.conn.counters["sent_get"] == gets
    rig.run(2)
    assert rig.conn.counters["sent_get"] == gets + 1


def test_a_late_answer_of_a_lost_get_ends_no_mark_and_the_next_gets_answer_does(twin, frozen, tmp_path):
    """A get counted lost before the report, its answer late while the report's own get is in flight: not taken for that
    get's answer. It holds and asks nothing; the report's get's answer ends the mark."""
    rig = touched_rig(twin, frozen, tmp_path, decided=False)
    before = stamp(rig, "reported", DISTANCE)
    release = hold_gets(rig)
    rig.run(45)
    old = in_flight(rig)                                                     # lost long before the re-send
    after = re_send(rig, before)
    gets = rig.conn.counters["sent_get"]
    rig.fake.deliver(TC.CONFIG_GET + "/accepted", old)
    rig.run(1)
    assert entry(rig, DISTANCE) == (None, None) and rig.conn.counters["sent_get"] == gets
    release()
    answer_now(rig)                                                          # the report's get, in time
    rig.run(1)
    assert entry(rig, DISTANCE) == (after, 0x24)
    rig.run(200)
    assert rig.conn.counters["sent_get"] == gets


def test_an_answer_that_may_be_a_lost_gets_holds_and_one_paced_get_settles_it(twin, frozen, tmp_path):
    """The same lost get, its answer never come: the report's get's answer may be the lost one's, so it holds; the get goes
    once more a minute later, by when the lost one is forgotten, and that answer ends the mark."""
    rig = touched_rig(twin, frozen, tmp_path, decided=False)
    before = stamp(rig, "reported", DISTANCE)
    release = hold_gets(rig)
    rig.run(45)
    in_flight(rig)
    rig.run(1)
    release()
    after = re_send(rig, before)
    rig.run(1)
    gets = rig.conn.counters["sent_get"]
    assert entry(rig, DISTANCE) == (None, None)
    rig.run(50)
    assert rig.conn.counters["sent_get"] == gets and entry(rig, DISTANCE) == (None, None)
    rig.run(15)                                                              # the window is nearly full: a mark's get does not wait
    assert rig.conn.counters["sent_get"] == gets + 1 and entry(rig, DISTANCE) == (after, 0x24)
    rig.run(160)
    assert rig.conn.counters["sent_get"] == gets + 1


@pytest.mark.parametrize("how", ["of-a-lost-get", "of-a-forgotten-get", "with-no-get-sent"])
def test_a_late_answer_with_no_get_in_flight_holds_and_asks_one_paced_get(twin, frozen, tmp_path, how):
    """No get is in flight when the answer comes, so it is of one sent before the report, or of none the connector counts:
    it ends no mark, the count stays at none, and the get goes once a minute later."""
    rig = touched_rig(twin, frozen, tmp_path, decided=True)
    before = stamp(rig, "reported", DISTANCE)
    release = hold_gets(rig)
    rig.run(30 if how == "of-a-forgotten-get" else 45)
    old = captured_answer(rig) if how == "with-no-get-sent" else in_flight(rig)
    after = re_send(rig, before)
    rig.run(40 if how == "of-a-forgotten-get" else 1)
    release()
    gets, asked = rig.conn.counters["sent_get"], rig.conn.counters["cockpit_gets"]
    rig.fake.deliver(TC.CONFIG_GET + "/accepted", old)
    rig.run(50)
    assert entry(rig, DISTANCE) == (None, None) and rig.conn.counters["sent_get"] == gets
    rig.run(15)
    assert entry(rig, DISTANCE) == (after, 0x24)
    assert rig.conn.counters["sent_get"] == gets + 1 and rig.conn.counters["cockpit_gets"] == asked + 1
    rig.run(160)
    assert rig.conn.counters["sent_get"] == gets + 1


def test_a_late_early_answer_beside_a_lost_get_of_the_report_asks_the_paced_get(twin, frozen, tmp_path):
    """Both the get before the report and the report's own are lost; the first one's answer comes late. The report's own
    get, lost, settles nothing, so the get goes once more a minute later and its answer ends the mark."""
    rig = touched_rig(twin, frozen, tmp_path, decided=False)
    before = stamp(rig, "reported", DISTANCE)
    release = hold_gets(rig)
    rig.run(45)
    old = in_flight(rig)
    after = re_send(rig, before)
    rig.run(8)                                                               # the report's own get is lost too
    gets = rig.conn.counters["sent_get"]
    release()
    rig.fake.deliver(TC.CONFIG_GET + "/accepted", old)
    rig.run(1)
    assert entry(rig, DISTANCE) == (None, None) and rig.conn.counters["sent_get"] == gets
    rig.run(70)                                                              # the window is nearly full: a mark's get does not wait
    assert entry(rig, DISTANCE) == (after, 0x24) and rig.conn.counters["sent_get"] == gets + 1


def test_a_get_lost_after_a_clear_alone_is_asked_again(twin, frozen, tmp_path):
    rig = ck_rig(twin, frozen, tmp_path, downlink=True, report=REPORT)
    reported_by_hand(rig, REPORT)
    cloud(rig, {DISTANCE: 0x23})
    rig.start().run(3)
    release = hold_gets(rig)
    in_flight(rig)
    outcome_file(rig, {DISTANCE: (stamp(rig, "desired", DISTANCE), "expired")})
    rig.run(1)
    release()
    assert len(clears(rig)) == 1 and rig.conn._ck_carried == set() and rig.conn._ck_cleared != set()
    gets = rig.conn.counters["sent_get"]
    rig.run(70)
    assert rig.conn.counters["sent_get"] == gets + 1 and rig.conn._ck_cleared == set() and desired_doc(rig)["keys"] == {}
    assert len(clears(rig)) == 1


def test_every_get_in_flight_at_the_report_is_of_before_it(twin, frozen, tmp_path):
    """Two gets with no answer yet when the report goes: neither one's answer, the shadow before the report, ends the
    mark; the answer of the get sent after the report does."""
    rig = touched_rig(twin, frozen, tmp_path, decided=False)
    before = stamp(rig, "reported", DISTANCE)
    release = hold_gets(rig)
    run_until(rig, lambda: rig.clock.monotonic() - rig.conn._ck_t >= 57)
    old = [in_flight(rig), in_flight(rig)]
    after = re_send(rig, before)
    for answer in old:
        rig.fake.deliver(TC.CONFIG_GET + "/accepted", answer)
        rig.run(1.5)
        assert entry(rig, DISTANCE) == (None, None)
    release()
    answer_now(rig)                                                          # the report's own get
    rig.run(1.5)
    assert entry(rig, DISTANCE) == (after, 0x24)


def test_a_clear_goes_once_while_only_an_earlier_gets_answer_came(twin, frozen, tmp_path):
    rig = ck_rig(twin, frozen, tmp_path, downlink=True, report=REPORT)
    reported_by_hand(rig, REPORT)
    cloud(rig, {DISTANCE: 0x23})
    rig.start().run(3)
    release = hold_gets(rig)
    old = in_flight(rig)
    outcome_file(rig, {DISTANCE: (stamp(rig, "desired", DISTANCE), "expired")})
    rig.run(1)
    assert len(clears(rig)) == 1
    rig.fake.deliver(TC.CONFIG_GET + "/accepted", old)                       # the shadow before the clear; no later answer yet
    rig.run(70)
    assert len(clears(rig)) == 1
    release()


def test_an_early_answer_asks_no_get_while_the_reports_own_is_in_flight(twin, frozen, tmp_path):
    rig = touched_rig(twin, frozen, tmp_path, decided=False)
    before = stamp(rig, "reported", DISTANCE)
    release = hold_gets(rig)
    run_until(rig, lambda: rig.clock.monotonic() - rig.conn._ck_t >= 58)
    old = in_flight(rig)                                                     # in flight, not lost, at the re-send
    after = re_send(rig, before)
    gets = rig.conn.counters["sent_get"]                                     # the report's own get with it
    rig.fake.deliver(TC.CONFIG_GET + "/accepted", old)
    rig.run(1)
    assert entry(rig, DISTANCE) == (None, None) and rig.conn.counters["sent_get"] == gets
    release()
    answer_now(rig)
    rig.run(1)
    assert entry(rig, DISTANCE) == (after, 0x24)
    rig.run(200)
    assert rig.conn.counters["sent_get"] == gets


def test_a_resumed_connection_counts_no_get_of_the_one_before(twin, frozen, tmp_path):
    """A get in flight when the connection drops is never answered: after the resume the first report's get's answer ends
    its mark at once."""
    rig = ck_rig(twin, frozen, tmp_path, downlink=True, report=REPORT)
    reported_by_hand(rig, REPORT)
    cloud(rig, {FUEL: 0x41})
    rig.start().run(3)
    release = hold_gets(rig)
    in_flight(rig)
    release()
    rig.fake.resume()
    rig.run(1)
    gets = rig.conn.counters["sent_get"]
    assert entry(rig, FUEL) == (stamp(rig, "reported", FUEL), 0x42)
    put(rig.rdir, dict(REPORT, **{FUEL: 0x41}))
    rig.run(3)
    assert carrying(rig) == [{FUEL: 0x41}] and rig.conn.counters["sent_get"] == gets + 1
    assert entry(rig, FUEL) == (stamp(rig, "reported", FUEL), 0x41)


def test_an_answer_not_taken_into_the_view_is_written_with_no_reported_view_still(twin, frozen, tmp_path):
    """Only an answer taken into the view ends the marks; one take_get does not take (no version) ends none."""
    rig = ck_rig(twin, frozen, tmp_path, downlink=True, report=REPORT)
    reported_by_hand(rig, REPORT)
    cloud(rig, {DISTANCE: 0x23})
    rig.start().run(3)
    release = hold_gets(rig)
    put(rig.rdir, dict(REPORT, **{FUEL: 0x41, DISTANCE: 0x23}))
    rig.run(3)
    assert entry(rig, DISTANCE) == (None, None)
    shadow_version = rig.conn._view.shadow_version
    doc = json.loads(captured_answer(rig))
    doc.pop("version")
    rig.fake.deliver(TC.CONFIG_GET + "/accepted", json.dumps(doc).encode("utf-8"))
    rig.run(3)
    assert rig.conn._view.shadow_version == shadow_version                  # not taken
    assert entry(rig, DISTANCE) == (None, None) and rig.conn._ck_carried == {FUEL, DISTANCE}
    release()
    rig.conn._get_due = True                                                 # a get of its own, answered whole
    rig.run(2)
    assert entry(rig, DISTANCE) == (stamp(rig, "reported", DISTANCE), 0x23) and rig.conn._ck_carried == set()


def test_an_answer_from_before_a_report_does_not_send_its_change_a_second_time(twin, frozen, tmp_path):
    """One in-car change, reported once. The late answer of a get sent before that report shows the old value: the key is
    not sent again with a newer stamp, which would make an operator's write in between older than the car's."""
    rig = ck_rig(twin, frozen, tmp_path, downlink=True, report=REPORT)
    reported_by_hand(rig, REPORT)
    cloud(rig, {FUEL: 0x42})                                                 # equal to the reported value: no delta of its own
    rig.start().run(3)
    release = hold_gets(rig)
    old = in_flight(rig)
    put(rig.rdir, dict(REPORT, **{DISTANCE: 0x23}))
    run_until(rig, lambda: len(carrying(rig)) == 1, limit=5)
    rig.run(8)                                                               # the get is lost
    release()
    rig.fake.deliver(TC.CONFIG_GET + "/accepted", old)
    rig.run(3)
    cloud(rig, {DISTANCE: 0x24})                                             # the operator, after the car's one report
    write = stamp(rig, "desired", DISTANCE)
    rig.run(200)
    assert carrying(rig) == [{DISTANCE: 0x23}]
    assert entry(rig, DISTANCE) == (stamp(rig, "reported", DISTANCE), 0x23) and entry(rig, DISTANCE)[0] < write


def test_a_no_shadow_answer_from_before_the_first_report_does_not_send_it_a_second_time(twin, frozen, tmp_path):
    """A connection's first get and its one re-ask, both answered 404 late, the second one after the report the first let
    go: the report made the shadow, so its keys stand as known, and a delta after it still asks the get."""
    rig = ck_rig(twin, frozen, tmp_path, downlink=True, report=REPORT)
    release = hold_gets(rig)
    rig.start().run(twin.limits.CONFIG_GET_WAIT_S + 1)
    assert rig.conn.counters["sent_get"] == 2
    rig.fake.deliver(TC.CONFIG_GET + "/rejected", NO_SHADOW)
    rig.run(1)
    assert len(carrying(rig)) == 1 and rig.conn._ck_known == REPORT
    rig.fake.deliver(TC.CONFIG_GET + "/rejected", NO_SHADOW)
    release()
    rig.run(100)
    assert len(carrying(rig)) == 1 and rig.conn.counters["sent_get"] == 2
    cloud(rig, {DISTANCE: 0x23})
    rig.run(2)
    assert rig.conn.counters["sent_get"] == 3 and entry(rig, DISTANCE) == (stamp(rig, "reported", DISTANCE), 0x24)


@pytest.mark.parametrize("bad", ["no-object", "too-large", "no-version", "no-timestamp"])
def test_an_unusable_answer_of_the_reports_get_is_asked_again_once_a_minute_later(twin, frozen, tmp_path, bad):
    """An answer nothing can be taken from spends its get: while a mark stands the get goes again MIN_INTERVAL_S later."""
    rig = ck_rig(twin, frozen, tmp_path, downlink=True, report=REPORT)
    reported_by_hand(rig, REPORT)
    cloud(rig, {FUEL: 0x41})
    rig.start().run(3)
    release = hold_gets(rig)
    put(rig.rdir, dict(REPORT, **{FUEL: 0x41}))
    run_until(rig, lambda: rig.conn.counters["sent_get"] == 2, limit=3)
    payload = {"no-object": b"[]", "too-large": b'{"state":{}}' + b" " * twin.limits.INBOUND_MAX_BYTES}.get(bad)
    if payload is None:
        doc = json.loads(captured_answer(rig))
        doc.pop(bad[3:])
        payload = json.dumps(doc).encode("utf-8")
    rig.fake.deliver(TC.CONFIG_GET + "/accepted", payload)
    rig.run(1)
    release()
    asked = rig.conn.counters["cockpit_gets"]
    assert rig.conn.counters["bad_messages"] == (1 if bad in ("no-object", "too-large") else 0)
    rig.run(55)
    assert rig.conn.counters["sent_get"] == 2 and entry(rig, FUEL) == (None, None)
    rig.run(10)
    assert rig.conn.counters["sent_get"] == 3 and rig.conn.counters["cockpit_gets"] == asked + 1
    assert entry(rig, FUEL) == (stamp(rig, "reported", FUEL), 0x41)
    rig.run(160)
    assert rig.conn.counters["sent_get"] == 3


def test_an_unusable_answer_with_nothing_waiting_asks_no_get(twin, frozen, tmp_path):
    rig = ck_rig(twin, frozen, tmp_path, downlink=True, report=REPORT)
    reported_by_hand(rig, REPORT)
    rig.start().run(3)
    rig.fake.deliver(TC.CONFIG_GET + "/accepted", b"[]")
    rig.run(200)
    assert rig.conn.counters["bad_messages"] == 1 and rig.conn.counters["sent_get"] == 1


def test_a_first_get_answered_unusably_is_asked_again_by_its_own_rule(twin, frozen, tmp_path):
    """Before a connection's first readable answer the rule asks: once more, after CONFIG_GET_WAIT_S, not a minute later,
    though a mark of the connection before still stands."""
    rig = ck_rig(twin, frozen, tmp_path, downlink=True, report=REPORT)
    reported_by_hand(rig, REPORT)
    rig.start().run(3)
    put(rig.rdir, DOWN)
    rig.run(2)
    assert rig.conn._ck_carried == {LINK}
    release = hold_gets(rig)
    rig.fake.resume()
    rig.run(1)
    gets = rig.conn.counters["sent_get"]
    rig.fake.deliver(TC.CONFIG_GET + "/accepted", b"[]")
    release()
    rig.run(twin.limits.CONFIG_GET_WAIT_S + 1)
    assert rig.conn.counters["bad_messages"] == 1 and rig.conn.counters["sent_get"] == gets + 1
    assert rig.conn._ck_answered and rig.conn._ck_carried == set()


@pytest.mark.parametrize("first", ["dropped", "no-timestamp"])
def test_a_lost_get_is_asked_again_while_the_view_has_taken_no_answer(twin, frozen, tmp_path, first):
    """The connection's first answer is not taken into the view (a delta overtook it, or it has no timestamp) and the get
    asked for it is lost: no mark stands, yet the get goes again a minute later, until an answer is taken."""
    rig = ck_rig(twin, frozen, tmp_path, downlink=True, report=REPORT)
    reported_by_hand(rig, REPORT)
    release = hold_gets(rig)
    rig.start()
    doc = json.loads(captured_answer(rig))
    cloud(rig, {FUEL: 0x41})                                                 # an operator's write: its delta comes first
    rig.run(0.2)
    if first == "no-timestamp":
        doc = json.loads(captured_answer(rig))
        doc.pop("timestamp")
    rig.fake.deliver(TC.CONFIG_GET + "/accepted", json.dumps(doc).encode("utf-8"))
    rig.run(2)
    assert rig.conn.counters["sent_get"] == 2 and desired_doc(rig)["keys"] == {}          # the wish has no time before an answer
    assert rig.conn._ck_answered and not rig.conn._view.answered and rig.conn._ck_carried == set()
    rig.run(62)                                                              # the next one goes, and is lost too
    assert rig.conn.counters["sent_get"] == 3 and desired_doc(rig)["keys"] == {}
    release()
    rig.run(62)
    assert rig.conn._view.answered and entry(rig, FUEL) == (stamp(rig, "reported", FUEL), 0x42)
    gets = rig.conn.counters["sent_get"]
    rig.run(110)
    assert rig.conn.counters["sent_get"] == gets


def test_a_get_lost_after_a_dropped_answer_is_asked_again_though_the_view_took_one_before(twin, frozen, tmp_path):
    """With no mark standing and an answer taken earlier on the connection, a dropped answer's get still has to be answered."""
    rig = ck_rig(twin, frozen, tmp_path, downlink=True, report=REPORT)
    reported_by_hand(rig, REPORT)
    rig.start().run(3)
    release = hold_gets(rig)
    old = captured_answer(rig)
    cloud(rig, {FUEL: 0x41})
    rig.run(1)
    rig.fake.deliver(TC.CONFIG_GET + "/accepted", old)
    rig.run(1)
    release()
    assert rig.conn.counters["sent_get"] == 2 and rig.conn._view.answered and rig.conn._ck_carried == set()
    rig.run(65)
    assert rig.conn.counters["sent_get"] == 3
    rig.run(110)
    assert rig.conn.counters["sent_get"] == 3


@pytest.mark.parametrize("reply", ["accepted", "rejected"])
def test_an_old_connections_get_answer_in_the_inbox_at_a_resume_is_dropped(twin, frozen, tmp_path, reply):
    """A get in flight at the re-send, the connection lost, and its answer, the shadow before the re-send, still in the
    inbox when the resume is handled: not taken for the new get's. Every other message of the inbox is taken."""
    rig = touched_rig(twin, frozen, tmp_path, decided=False)
    before = stamp(rig, "reported", DISTANCE)
    release = hold_gets(rig)
    run_until(rig, lambda: rig.clock.monotonic() - rig.conn._ck_t >= 58)
    old = in_flight(rig)
    after = re_send(rig, before)
    stale, rejected, vss = (rig.conn.counters[c] for c in ("stale", "get_rejected", "rejected_vss"))
    rig.fake.resume()
    rig.fake.deliver(TC.CONFIG_GET + "/" + reply, old if reply == "accepted" else NO_SHADOW)
    rig.fake.deliver(rig.topics.vss_update_rejected, REJECTED)
    rig.run(1.5)
    assert desired_doc(rig) is None and not rig.conn._ck_answered and DISTANCE in rig.conn._ck_carried
    assert (rig.conn.counters["stale"], rig.conn.counters["get_rejected"], rig.conn.counters["rejected_vss"]) == (stale + 1, rejected, vss + 1)
    release()
    answer_now(rig)                                                          # the new connection's own get
    rig.run(1.5)
    assert entry(rig, DISTANCE) == (after, 0x24) and rig.conn._ck_carried == set()


def test_a_key_due_when_the_answer_comes_is_written_with_no_reported_view_at_once(twin, frozen, tmp_path):
    """The step that takes the answer writes desired.json before its tick marks anything touched: a key the report file
    already holds otherwise is due, so written stale, at once."""
    rig = ck_rig(twin, frozen, tmp_path, downlink=True, report=dict(REPORT, **{DISTANCE: 0x23}))
    reported_by_hand(rig, REPORT)
    cloud(rig, {DISTANCE: 0x23, FUEL: 0x41})
    release = hold_gets(rig)
    rig.start().run(10)                                                      # ticks read the file; no answer, nothing touched
    assert desired_doc(rig) is None and rig.conn._ck_touched == set()
    release()
    answer_now(rig)
    rig.run(0.1)                                                             # the one step that takes the answer
    assert entry(rig, DISTANCE) == (None, None) and entry(rig, FUEL) == (stamp(rig, "reported", FUEL), 0x42)


def test_a_report_that_carried_an_undecided_key_asks_the_get_once(twin, frozen, tmp_path):
    # undecided, and no delta after the report
    rig = mk(twin, frozen, tmp_path, "undecided", downlink=True, report=REPORT)
    reported_by_hand(rig, REPORT)
    cloud(rig, {FUEL: 0x41})
    rig.start().run(3)
    assert rig.conn.counters["sent_get"] == 1
    deltas = len(rig.shadow.deltas())
    put(rig.rdir, dict(REPORT, **{FUEL: 0x41}))
    rig.run(3)
    assert carrying(rig) == [{FUEL: 0x41}] and len(rig.shadow.deltas()) == deltas
    assert rig.conn.counters["sent_get"] == 2 and rig.conn.counters["cockpit_gets"] == 1
    rig.run(170)
    assert rig.conn.counters["sent_get"] == 2
    # undecided, and the service's delta after the report repeats it: one get, not two
    rig = mk(twin, frozen, tmp_path, "with-delta", downlink=True, report=REPORT)
    reported_by_hand(rig, REPORT)
    cloud(rig, {DISTANCE: 0x24, FUEL: 0x41})
    rig.start().run(3)
    deltas = len(rig.shadow.deltas())
    put(rig.rdir, dict(REPORT, **{DISTANCE: 0x23}))
    rig.run(3)
    assert carrying(rig) == [{DISTANCE: 0x23}] and len(rig.shadow.deltas()) > deltas
    assert rig.conn.counters["sent_get"] == 2
    rig.run(170)
    assert rig.conn.counters["sent_get"] == 2
    # decided (outcome.json holds the view's stamp): no get
    rig = mk(twin, frozen, tmp_path, "decided", downlink=True, report=REPORT)
    reported_by_hand(rig, REPORT)
    cloud(rig, {DISTANCE: 0x23})
    rig.start().run(3)
    outcome_file(rig, {DISTANCE: (stamp(rig, "desired", DISTANCE), "would_apply")})
    put(rig.rdir, dict(REPORT, **{DISTANCE: 0x23}))
    rig.run(3)
    assert carrying(rig) == [{DISTANCE: 0x23}] and rig.conn.counters["sent_get"] == 1
    rig.run(170)
    assert rig.conn.counters["sent_get"] == 1
    # a decision of an older stamp than the view's decides nothing: the key is still undecided, one get
    rig = mk(twin, frozen, tmp_path, "older", downlink=True, report=REPORT)
    reported_by_hand(rig, REPORT)
    cloud(rig, {DISTANCE: 0x23})
    rig.start().run(3)
    outcome_file(rig, {DISTANCE: (stamp(rig, "desired", DISTANCE) - 1, "would_apply")})
    put(rig.rdir, dict(REPORT, **{DISTANCE: 0x23}))
    rig.run(3)
    assert carrying(rig) == [{DISTANCE: 0x23}] and rig.conn.counters["sent_get"] == 2 and rig.conn.counters["cockpit_gets"] == 1
    rig.run(170)
    assert rig.conn.counters["sent_get"] == 2


def test_a_key_that_changed_and_came_back_is_reported_again(twin, frozen, tmp_path):
    rig = mk(twin, frozen, tmp_path, "abba", report=REPORT)
    reported_by_hand(rig, REPORT)
    rig.start().run(3)
    assert carrying(rig) == []
    put(rig.rdir, DOWN)                                                      # the interval starts
    rig.run(2)
    before = stamp(rig, "reported", DISTANCE)
    put(rig.rdir, dict(DOWN, **{DISTANCE: 0x23}))                            # A -> B -> A inside the interval
    rig.run(1)
    put(rig.rdir, DOWN)
    rig.run(70)
    assert carrying(rig) == [{LINK: "down"}, {DISTANCE: 0x24}] and stamp(rig, "reported", DISTANCE) > before
    # a mark set before a resume survives it: A -> B -> A before the resume, the re-send after it
    put(rig.rdir, dict(DOWN, **{DISTANCE: 0x23}))
    rig.run(1)
    put(rig.rdir, DOWN)
    rig.run(1)
    assert rig.conn._ck_touched == {DISTANCE}
    rig.fake.resume()
    rig.run(70)
    assert rig.conn.counters["resumed"] == 1 and carrying(rig)[2:] == [{DISTANCE: 0x24}]
    # the re-send rejected by the service goes again
    taken = rig.fake.on_publish
    rejected: List[bytes] = []

    def reject_once(topic: str, payload: bytes) -> None:
        if topic == TC.CONFIG_UPDATE and DISTANCE.encode("ascii") in payload and not rejected:
            rejected.append(payload)
            rig.fake.deliver(rig.topics.config_update_rejected, REJECTED)
            return
        taken(topic, payload)

    rig.fake.on_publish = reject_once
    put(rig.rdir, dict(DOWN, **{DISTANCE: 0x23}))
    rig.run(1)
    put(rig.rdir, DOWN)
    run_until(rig, lambda: rejected)
    rig.run(1)
    assert len(rejected) == 1 and carrying(rig)[3:] == [{DISTANCE: 0x24}]
    rig.run(300)                                                             # the limiter's window may hold it a while
    assert carrying(rig)[3:] == [{DISTANCE: 0x24}, {DISTANCE: 0x24}]
    # the re-send the limiter refused goes again
    publish = rig.conn.uplink.publish
    refused: List[str] = []

    def refuse_once(topic: str, payload: bytes, qos: int = 1) -> None:
        if topic == TC.CONFIG_UPDATE and DISTANCE.encode("ascii") in payload and not refused:
            refused.append(topic)
            raise twin.limiter.LimitRefused("window", 5.0)
        publish(topic, payload, qos)

    rig.conn.uplink.publish = refuse_once
    put(rig.rdir, dict(DOWN, **{DISTANCE: 0x23}))
    rig.run(1)
    put(rig.rdir, DOWN)
    run_until(rig, lambda: refused)
    rig.run(1)
    assert len(refused) == 1 and carrying(rig)[5:] == []
    rig.run(300)
    assert carrying(rig)[5:] == [{DISTANCE: 0x24}]


def test_nothing_is_touched_before_a_gets_answer_on_the_connection(twin, frozen, tmp_path):
    rig = ck_rig(twin, frozen, tmp_path, report=REPORT)
    reported_by_hand(rig, REPORT)
    release = hold_gets(rig)
    rig.start().run(30)                                                      # the get's wait is over: ticks with no known view
    release()
    answer_now(rig)
    rig.run(70)
    assert rig.conn.counters["sent_get"] == 2 and carrying(rig) == []          # the answer shows every value: nothing goes


def test_a_change_made_and_undone_before_a_resumed_connections_answer_goes_again(twin, frozen, tmp_path):
    """Once this process took an answer, a transition is marked against the known view it keeps over a resume, also
    before the new connection's answer."""
    rig = ck_rig(twin, frozen, tmp_path, report=REPORT)
    reported_by_hand(rig, REPORT)
    rig.start().run(3)
    release = hold_gets(rig)
    rig.fake.resume()
    rig.run(1)
    put(rig.rdir, dict(REPORT, **{DISTANCE: 0x23}))                          # A -> B -> A before the new connection's answer
    rig.run(2)
    put(rig.rdir, REPORT)
    rig.run(2)
    assert rig.conn._ck_touched == {DISTANCE}
    release()
    answer_now(rig)
    rig.run(70)
    assert carrying(rig) == [{DISTANCE: 0x24}]


def _outcome_refusals() -> List[Any]:
    good = {"desired_ts": 1790000005, "outcome": "superseded_local"}

    def keys(k: Dict[str, Any]) -> bytes:
        return encode({"version": 1, "keys": k})

    return [
        ("too-large", encode({"version": 1, "keys": {DISTANCE: good}})[:-1] + b" " * 2100 + b"\n"),
        ("not-ascii", "{\"version\": 1, \"keys\": {}, \"x\": \"é\"}".encode("utf-8")),
        ("not-json", b"{\"version\": 1,"),
        ("not-json", b""),
        ("duplicate-key", b"{\"version\": 1, \"version\": 1, \"keys\": {}}"),
        ("not-object", b"[1]"),
        ("fields", encode({"version": 1})),
        ("fields", encode({"version": 1, "keys": {}, "values": {}})),
        ("fields", encode({"version": 1, "keys": [good]})),
        ("version", encode({"version": 2, "keys": {}})),
        ("version", encode({"version": True, "keys": {}})),
        ("key", keys({"0x15600503:0x2": good})),                              # not one of the table's keys
        ("key", keys({LINK: good})),
        ("report-only", keys({SPEED: good})),                                 # a key the cloud may not set
        ("report-only", keys({REAR: good})),
        ("entry-fields", keys({DISTANCE: {"desired_ts": 1790000005}})),
        ("entry-fields", keys({DISTANCE: dict(good, value=35)})),              # a value beside them
        ("entry-fields", keys({DISTANCE: [1790000005, "same"]})),
        ("mark", keys({DISTANCE: dict(good, value_sha256="0" * 63)})),
        ("mark", keys({DISTANCE: dict(good, value_sha256="G" * 64)})),
        ("mark", keys({DISTANCE: dict(good, value_sha256="0" * 64 + "\n")})),
        ("mark", keys({DISTANCE: dict(good, value_sha256=None)})),
        ("stamp", keys({DISTANCE: dict(good, desired_ts=-1)})),
        ("stamp", keys({DISTANCE: dict(good, desired_ts=2 ** 63)})),
        ("stamp", keys({DISTANCE: dict(good, desired_ts="1790000005")})),
        ("stamp", keys({DISTANCE: dict(good, desired_ts=True)})),
        ("stamp", keys({DISTANCE: dict(good, desired_ts=1790000005.0)})),
        ("outcome", keys({DISTANCE: dict(good, outcome="done")})),
        ("outcome", keys({DISTANCE: dict(good, outcome=3)})),
    ]


@pytest.mark.parametrize("why,data", _outcome_refusals())
def test_outcome_json_is_read_whole_or_refused_by_its_reason(twin, tmp_path, why, data):
    (tmp_path / "outcome.json").write_bytes(data)
    got = twin.cockpit.read_outcome(tmp_path)
    assert (got.keys, got.why) == (None, why)


def test_outcome_json_in_the_agents_form_is_taken_and_its_refusals_counted_once_per_reason(twin, frozen, tmp_path):
    C = twin.cockpit
    assert C.read_outcome(tmp_path) == (None, "missing")
    worst = {k: {"desired_ts": C.STAMP_MAX, "outcome": "superseded_local", "value_sha256": "f" * 64} for k in C.SETTABLE}
    (tmp_path / "outcome.json").write_bytes(encode({"version": 1, "keys": worst}))          # eight keys, the largest stamp
    got = C.read_outcome(tmp_path)
    assert got.why is None and got.keys == {k: (C.STAMP_MAX, "superseded_local", "f" * 64) for k in C.SETTABLE}
    assert len(encode({"version": 1, "keys": worst})) <= C.OUTCOME_MAX_BYTES
    assert C.read_outcome(tmp_path / "no-such-directory") == (None, "missing")
    rig = mk(twin, frozen, tmp_path, "rig", downlink=True, report=REPORT)
    reported_by_hand(rig, REPORT)
    cloud(rig, {DISTANCE: 0x23})
    rig.start().run(3)
    ts = stamp(rig, "desired", DISTANCE)
    (rig.rdir / "outcome.json").write_bytes(encode({"version": 1, "keys": {DISTANCE: {"desired_ts": ts, "outcome": "dropped"}}}))
    rig.run(70)
    (rig.rdir / "outcome.json").write_bytes(b"{\"version\": 1, \"version\": 1, \"keys\": {}}")
    rig.run(70)
    (rig.rdir / "outcome.json").unlink()                                     # no file: not counted
    rig.run(70)
    assert rig.conn.counters["outcome_refused"] == 2 and clears(rig) == []    # nothing cleared from a refused file
    lines = [(r["ok"], r["why"]) for r in rig.log("cockpit") if r.get("part") == "outcome"]
    assert lines == [(False, "outcome"), (False, "duplicate-key"), (False, "missing")]
    text = rig.out.getvalue()
    assert "dropped" not in text and str(ts) not in text and "0x1" not in text


@pytest.mark.parametrize("replaced_by", ["refused", "removed"])
def test_a_valid_outcome_file_replaced_by_a_refused_or_missing_one_before_its_clear_goes_clears_nothing(twin, frozen, tmp_path, replaced_by):
    rig = ck_rig(twin, frozen, tmp_path, downlink=True, report=REPORT)
    reported_by_hand(rig, REPORT)
    cloud(rig, {DISTANCE: 0x23, FUEL: 0x41})
    rig.start().run(3)
    put(rig.rdir, DOWN)                                                      # a report with cockpit content: the interval starts
    rig.run(2)
    outcome_file(rig, {DISTANCE: (stamp(rig, "desired", DISTANCE), "expired")})
    rig.run(3)                                                               # read and taken, the clear held back by the interval
    assert clears(rig) == []
    if replaced_by == "refused":
        (rig.rdir / "outcome.json").write_bytes(b"{\"version\": 1, \"version\": 1, \"keys\": {}}")
    else:
        (rig.rdir / "outcome.json").unlink()
    rig.run(120)                                                             # well past the interval
    assert clears(rig) == [] and rig.shadow.docs["config"]["desired"][DISTANCE] == 0x23


@pytest.mark.parametrize("reason", ["superseded_local", "not_allowed", "out_of_range", "expired", "apply_failed", "busy_scenario", "not_standing"])
def test_a_decided_key_is_cleared_with_its_reason_in_the_next_config_report(twin, frozen, tmp_path, reason):
    rig = ck_rig(twin, frozen, tmp_path, downlink=True, report=REPORT)
    reported_by_hand(rig, REPORT)
    cloud(rig, {DISTANCE: 0x23, FUEL: 0x41, TEMP_L: 21.5, BOOL_KEY: False})
    rig.start().run(3)
    outcome_file(rig, {DISTANCE: (stamp(rig, "desired", DISTANCE), reason), FUEL: (stamp(rig, "desired", FUEL), "applied"),
                       TEMP_L: (stamp(rig, "desired", TEMP_L), "same")})
    before = len(updates(rig))
    rig.run(2)
    assert updates(rig)[before:] == [{"reported": {"rate_hz": 1, "paths": list(frozen.PATHS),
                                                   "cockpit_last": {DISTANCE: reason, FUEL: None, TEMP_L: None}},
                                      "desired": {DISTANCE: None, FUEL: None, TEMP_L: None}}]
    shadow = rig.shadow.docs["config"]
    assert shadow["desired"] == {BOOL_KEY: False} and shadow["reported"]["cockpit_last"] == {DISTANCE: reason}
    assert rig.conn.counters["cockpit_cleared"] == 3 and [r.get("cleared") for r in rig.log("config")][-1] == 3
    # FUEL written again, expired, then written again and applied: its clear writes no reason, which deletes the earlier one
    cloud(rig, {FUEL: 0x41})
    rig.run(3)
    outcome_file(rig, {FUEL: (stamp(rig, "desired", FUEL), "expired")})
    rig.run(70)
    assert rig.shadow.docs["config"]["reported"]["cockpit_last"] == {DISTANCE: reason, FUEL: "expired"}
    cloud(rig, {FUEL: 0x41})
    rig.run(3)
    outcome_file(rig, {FUEL: (stamp(rig, "desired", FUEL), "applied")})
    rig.run(70)
    assert rig.shadow.docs["config"]["reported"]["cockpit_last"] == {DISTANCE: reason}
    assert clears(rig)[-1] == {"desired": {FUEL: None}, "last": {FUEL: None}}


def test_the_first_writes_outcome_does_not_clear_a_second_wish_of_the_same_second(twin, frozen, tmp_path):
    """The service stamps in seconds. Only the decision of the value that stands clears it, and it does so although a decision
    of the same stamp went before it."""
    C, mark = twin.cockpit, TR.cr.value_mark
    assert [C.value_mark(v) for v in (35, 35.0, True, "x", None, [1], {})] == [mark(v) for v in (35, 35.0, True, "x", None, [1], {})]
    view = {DISTANCE: {"desired": 0x24, "desired_ts": 1000, "reported_ts": None, "reported": None}}
    first, second = (C.Decided(1000, "applied", mark(v)) for v in (0x23, 0x24))
    assert C.clears(view, {DISTANCE: first}) == {} and not C.names(view[DISTANCE], first)
    assert C.clears(view, {DISTANCE: second}, {C.wish(DISTANCE, dict(view[DISTANCE], desired=0x23))}) == {DISTANCE: None}
    assert C.clears(view, {DISTANCE: second}, {C.wish(DISTANCE, view[DISTANCE])}) == {}
    assert C.clears(view, {DISTANCE: C.Decided(1000, "applied")}) == {DISTANCE: None}          # an older agent's: by the stamp alone
    rig = ck_rig(twin, frozen, tmp_path, downlink=True, report=REPORT)
    reported_by_hand(rig, REPORT)
    cloud(rig, {DISTANCE: 0x24})
    rig.start().run(3)
    ts = stamp(rig, "desired", DISTANCE)
    entry_ = {"desired_ts": ts, "outcome": "applied", "value_sha256": mark(0x23)}
    (rig.rdir / "outcome.json").write_bytes(encode({"version": 1, "keys": {DISTANCE: entry_}}))
    rig.run(70)
    assert clears(rig) == [] and rig.shadow.docs["config"]["desired"][DISTANCE] == 0x24
    (rig.rdir / "outcome.json").write_bytes(encode({"version": 1, "keys": {DISTANCE: dict(entry_, value_sha256=mark(0x24))}}))
    rig.run(70)
    assert clears(rig) == [{"desired": {DISTANCE: None}, "last": {DISTANCE: None}}]


def test_would_apply_is_never_cleared(twin, frozen, tmp_path):
    rig = ck_rig(twin, frozen, tmp_path, downlink=True, report=REPORT)
    reported_by_hand(rig, REPORT)
    cloud(rig, {DISTANCE: 0x23})
    rig.start().run(3)
    outcome_file(rig, {DISTANCE: (stamp(rig, "desired", DISTANCE), "would_apply")})
    rig.run(200)
    assert clears(rig) == [] and rig.shadow.docs["config"]["desired"] == {DISTANCE: 0x23}
    assert "cockpit_last" not in rig.shadow.docs["config"]["reported"]


def test_a_clear_needs_the_answer_and_the_views_desired_stamp(twin, frozen, tmp_path):
    rig = mk(twin, frozen, tmp_path, "stamps", downlink=True, report=REPORT)
    reported_by_hand(rig, REPORT)
    cloud(rig, {DISTANCE: 0x23})
    rig.start().run(3)
    old = stamp(rig, "desired", DISTANCE)
    cloud(rig, {DISTANCE: 0x23})                                             # a newer write of the operator's reaches the view
    rig.run(3)
    assert desired_doc(rig)["keys"][DISTANCE]["desired_ts"] > old
    outcome_file(rig, {DISTANCE: (old, "expired"), FUEL: (old, "expired")})   # the older stamp, and a key not in the view
    rig.run(200)
    assert clears(rig) == []
    rig = mk(twin, frozen, tmp_path, "no-answer", downlink=True, report=REPORT)
    reported_by_hand(rig, REPORT)
    release = hold_gets(rig)
    rig.start().run(3)
    cloud(rig, {DISTANCE: 0x23})                                             # a delta, before any get's answer
    rig.run(3)
    assert desired_doc(rig)["keys"] == {} and DISTANCE in rig.conn._view.keys          # held, with no time yet
    outcome_file(rig, {DISTANCE: (stamp(rig, "desired", DISTANCE), "expired")})
    rig.run(200)
    assert clears(rig) == [] and len(updates(rig)) >= 1
    release()
    answer_now(rig)
    rig.run(3)
    assert clears(rig) == [{"desired": {DISTANCE: None}, "last": {DISTANCE: "expired"}}]


def test_a_clear_goes_once_and_again_only_when_an_answer_still_shows_the_key(twin, frozen, tmp_path):
    rig = ck_rig(twin, frozen, tmp_path, downlink=True, report=REPORT)
    reported_by_hand(rig, REPORT)
    cloud(rig, {DISTANCE: 0x23})
    rig.start().run(3)
    taken = rig.fake.on_publish
    rig.fake.on_publish = lambda topic, payload: None if topic == TC.CONFIG_UPDATE and b'"desired"' in payload else taken(topic, payload)
    outcome_file(rig, {DISTANCE: (stamp(rig, "desired", DISTANCE), "expired")})
    rig.run(300)                                                             # the clear is lost on its way: the connector cannot tell
    assert len(clears(rig)) == 1 and rig.shadow.docs["config"]["desired"] == {DISTANCE: 0x23}
    rig.fake.on_publish = taken
    answer_now(rig)                                                          # an answer that still shows the key
    rig.run(70)
    assert len(clears(rig)) == 2 and rig.shadow.docs["config"]["desired"] == {}
    answer_now(rig)                                                          # one that no longer does
    rig.run(200)
    assert len(clears(rig)) == 2


def test_a_clear_is_paced_and_a_refused_failed_or_rejected_one_is_not_taken_as_sent(twin, frozen, tmp_path):
    rig = ck_rig(twin, frozen, tmp_path, downlink=True, report=REPORT)
    reported_by_hand(rig, REPORT)
    cloud(rig, {DISTANCE: 0x23, FUEL: 0x41, TEMP_L: 21.5})
    rig.start().run(3)
    put(rig.rdir, DOWN)                                                      # a report with cockpit content: the interval starts
    rig.run(2)
    outcome_file(rig, {DISTANCE: (stamp(rig, "desired", DISTANCE), "expired")})
    rig.run(30)
    assert clears(rig) == []                                                 # held back by the interval
    taken = rig.fake.on_publish
    rejected: List[bytes] = []

    def reject_once(topic: str, payload: bytes) -> None:
        if topic == TC.CONFIG_UPDATE and b'"desired"' in payload and not rejected:
            rejected.append(payload)
            rig.fake.deliver(rig.topics.config_update_rejected, REJECTED)
            return
        taken(topic, payload)

    rig.fake.on_publish = reject_once
    rig.run(40)
    times = [p.t - rig.t0 for p in rig.at(TC.CONFIG_UPDATE) if b"cockpit" in p.payload]
    assert len(rejected) == 1 and len(clears(rig)) == 1 and TC.smallest_gap_ms(times) >= twin.cockpit.MIN_INTERVAL_S * 1000
    rig.run(70)
    assert len(clears(rig)) == 2 and DISTANCE not in rig.shadow.docs["config"]["desired"]        # rejected: it went again
    outcome_file(rig, {FUEL: (stamp(rig, "desired", FUEL), "expired")})
    publish = rig.conn.uplink.publish
    refused: List[str] = []

    def refuse_once(topic: str, payload: bytes, qos: int = 1) -> None:
        if topic == TC.CONFIG_UPDATE and b'"desired"' in payload and not refused:
            refused.append(topic)
            raise twin.limiter.LimitRefused("window", 5.0)
        publish(topic, payload, qos)

    rig.conn.uplink.publish = refuse_once
    rig.run(70)
    assert len(refused) == 1 and len(clears(rig)) == 2
    rig.run(70)
    assert len(clears(rig)) == 3 and FUEL not in rig.shadow.docs["config"]["desired"]            # refused: it went later
    outcome_file(rig, {TEMP_L: (stamp(rig, "desired", TEMP_L), "expired")})
    failed: List[str] = []
    rig.fake.fail_publish = lambda topic, payload: (failed.append(topic) or "lost") if (
        topic == TC.CONFIG_UPDATE and b'"desired"' in payload and not failed) else None
    rig.run(70)
    assert len(failed) == 1 and TEMP_L in rig.shadow.docs["config"]["desired"]
    rig.run(70)
    assert TEMP_L not in rig.shadow.docs["config"]["desired"]                                    # failed: it went later


def test_the_answer_of_a_get_sent_before_a_clear_does_not_send_the_clear_again(twin, frozen, tmp_path):
    """A report that carries a clear alone is one with cockpit content: the answer of a get in flight when it
    went still shows the key, ends no clear's mark, and asks the get once more."""
    rig = ck_rig(twin, frozen, tmp_path, downlink=True, report=REPORT)
    reported_by_hand(rig, REPORT)
    cloud(rig, {DISTANCE: 0x23})
    rig.start().run(3)
    release = hold_gets(rig)
    old = in_flight(rig)
    outcome_file(rig, {DISTANCE: (stamp(rig, "desired", DISTANCE), "expired")})
    rig.run(1)
    assert len(clears(rig)) == 1 and carrying(rig) == [] and DISTANCE not in rig.shadow.docs["config"]["desired"]
    gets = rig.conn.counters["sent_get"]
    release()
    rig.fake.deliver(TC.CONFIG_GET + "/accepted", old)                       # the shadow before the clear: the key, its stamp
    rig.run(1)
    assert rig.conn.counters["sent_get"] == gets + 1
    rig.run(200)
    assert len(clears(rig)) == 1 and rig.conn.counters["sent_get"] == gets + 1
    assert desired_doc(rig)["keys"] == {}


def _clear_lost(twin: Any, frozen: Any, tmp_path: Path, name: str) -> Tuple[TC.Rig, Any]:
    """DISTANCE written and decided `expired`; its clear goes and is lost on its way. Returns the rig and the service's take."""
    rig = mk(twin, frozen, tmp_path, name, downlink=True, report=REPORT)
    reported_by_hand(rig, REPORT)
    cloud(rig, {DISTANCE: 0x23})
    rig.start().run(3)
    taken = rig.fake.on_publish
    rig.fake.on_publish = lambda topic, payload: None if topic == TC.CONFIG_UPDATE and b'"desired"' in payload else taken(topic, payload)
    outcome_file(rig, {DISTANCE: (stamp(rig, "desired", DISTANCE), "expired")})
    rig.run(5)
    assert len(clears(rig)) == 1
    return rig, taken


def test_a_clear_whose_rejection_comes_after_a_settings_report_goes_again(twin, frozen, tmp_path):
    """Only a report that carries cockpit keys or a clear stands for a rejection: a settings report sent in between
    leaves the clear's mark, so the rejection that follows takes it back."""
    rig, taken = _clear_lost(twin, frozen, tmp_path, "settings-between")
    rig.fake.on_publish = taken
    before = len(updates(rig))
    cloud(rig, {"rate_hz": 10})                                            # a settings report goes after the lost clear
    rig.run(15)
    assert len(updates(rig)) > before and len(clears(rig)) == 1
    rig.fake.deliver(rig.topics.config_update_rejected, REJECTED)
    rig.run(400)
    assert len(clears(rig)) == 2 and DISTANCE not in rig.shadow.docs["config"]["desired"]


def test_a_rejected_report_with_keys_does_not_send_an_accepted_clear_again(twin, frozen, tmp_path):
    """A report with cockpit keys sent after a clear stands for the next rejection: the clear, taken by the service, is
    not marked unsent by it and goes no second time before an answer shows the key."""
    rig = mk(twin, frozen, tmp_path, "keys-after", downlink=True, report=REPORT)
    reported_by_hand(rig, REPORT)
    cloud(rig, {DISTANCE: 0x23})
    rig.start().run(3)
    outcome_file(rig, {DISTANCE: (stamp(rig, "desired", DISTANCE), "expired")})
    rig.run(5)
    assert len(clears(rig)) == 1 and DISTANCE not in rig.shadow.docs["config"]["desired"]        # accepted
    put(rig.rdir, DOWN)                                                      # a later report with keys only
    rig.run(70)
    assert carrying(rig) == [{LINK: "down"}]
    rig.fake.deliver(rig.topics.config_update_rejected, REJECTED)
    rig.run(400)
    assert len(clears(rig)) == 1


def test_no_clear_and_no_outcome_read_without_the_downlink_switch(twin, frozen, tmp_path):
    rig = ck_rig(twin, frozen, tmp_path, report=REPORT)
    reported_by_hand(rig, REPORT)
    cloud(rig, {DISTANCE: 0x23})
    (rig.rdir / "outcome.json").write_bytes(b"{")
    rig.start().run(200)
    assert rig.conn.counters["outcome_refused"] == 0 and clears(rig) == []
    assert [r for r in rig.log("cockpit") if r.get("part") == "outcome"] == []


def test_desired_json_is_removed_at_a_new_connection(twin, frozen, tmp_path):
    rig = mk(twin, frozen, tmp_path, "resume", downlink=True)
    cloud(rig, {TEMP_L: 21.5})
    rig.start().run(3)
    assert desired_doc(rig)["connection"] == 1
    taken = rig.fake.on_publish
    hold_all(rig)                                                            # no answer and no delta on the new connection yet
    rig.fake.resume()
    rig.run(3)
    assert desired_doc(rig) is None and rig.conn.counters["desired_failed"] == 0         # the agent reads `missing` until the answer
    rig.fake.on_publish = taken
    answer_now(rig)
    rig.run(3)
    assert desired_doc(rig)["connection"] == 2
    # a write still throttled at the resume is never written after it
    rig = mk(twin, frozen, tmp_path, "pending", downlink=True)
    cloud(rig, {TEMP_L: 21.5})
    rig.start().run(3)
    cloud(rig, {TEMP_R: 26.5})
    rig.run(0.1)
    cloud(rig, {FUEL: 0x41})
    rig.run(0.1)
    assert sorted(desired_doc(rig)["keys"]) == sorted([TEMP_L, TEMP_R])        # the fuel volume's write waits for its second
    hold_all(rig)
    rig.fake.resume()
    rig.run(5)
    assert desired_doc(rig) is None


def test_the_worst_case_config_update_with_a_clear_stays_under_the_shadow_cap(twin, frozen):
    S, C = twin.shadowdoc, twin.cockpit
    status = {"image_id": "sha256:" + "f" * 64, "scenario": "a" + "-" * 47, "result": "rolled-back"}
    longest = {"0x1140050e": 0x31, "0x11400600": 0x24, "0x11400601": 0x42, "0x11400602": 0x72, "0x11400603": 0x65, "0x11200604": False,
               "0x11400605": 0x91, "0x15600503:0x1": 27.5, "0x15600503:0x4": 27.5, "0x15600503:0x10": 27.5, "0x15600503:0x40": 27.5,
               "0x15600503:0x20": 27.5, LINK: "down"}
    last = {k: "superseded_local" for k in C.SETTABLE}
    payload = S.reported(S.config_state(10, frozen.PATHS, status, longest, last), {k: None for k in C.SETTABLE})
    assert len(frozen.PATHS) == 16 and len(payload) <= twin.limits.SHADOW_MAX_BYTES
    doc = json.loads(payload)
    assert doc == {"state": {"reported": dict({"rate_hz": 10, "paths": list(frozen.PATHS)}, **status, **longest, cockpit_last=last),
                             "desired": {k: None for k in C.SETTABLE}}}
    assert list(doc["state"]) == ["reported", "desired"]
    assert S.reported({"rate_hz": 1}) == b'{"state":{"reported":{"rate_hz":1}}}'          # no desired part: the form as before


def test_the_connectors_outcome_words_and_reasons_equal_cockpit_rules(twin):
    C, cr = twin.cockpit, TR.cr
    assert C.OUTCOMES == cr.OUTCOMES and C.OUTCOME_VERSION == cr.OUTCOME_VERSION and C.STAMP_MAX == cr.STAMP_MAX
    assert C.CLEAR_REASONS == tuple(o for o in cr.OUTCOMES if o not in ("applied", "same", "would_apply"))
    assert C.OUTCOME_FILE == cr.OUTCOME_FILE and C.DESIRED_VERSION == cr.CONNECTOR_DESIRED_VERSION


def test_ck2s_encoder_through_a_real_get_and_a_delta_is_taken_by_ck3s_parser(twin, frozen, tmp_path):
    cr, ct = TR.cr, TR.ct
    rig = ck_rig(twin, frozen, tmp_path, downlink=True)
    reported_by_hand(rig, {DISTANCE: 0x24, TEMP_L: 18, BOOL_KEY: True, FUEL: 0x42})
    cloud(rig, {DISTANCE: 0x23, TEMP_L: 21, FUEL: 0x99, UNIT: 2 ** 32, TIRE: True, BOOL_KEY: False})
    rig.start().run(3)
    data = (rig.ddir / "desired.json").read_bytes()
    got, why = cr.parse_desired(data, cr.APPLY, BOOT)
    assert why is None and got is not None and got.version == 3 and set(got.keys) == {DISTANCE, TEMP_L, FUEL, BOOL_KEY}
    assert (got.keys[DISTANCE].desired, got.keys[DISTANCE].reported, got.keys[DISTANCE].reported_ts) == (
        0x23, 0x24, stamp(rig, "reported", DISTANCE))
    assert got.keys[DISTANCE].desired_ts == stamp(rig, "desired", DISTANCE) and got.keys[DISTANCE].has_reported
    left = got.keys[TEMP_L]
    assert type(left.desired) is float and left.desired == 21.0 and type(left.reported) is float and left.reported == 18.0
    assert got.keys[FUEL].desired == 0x99                                     # of its kind, outside the table's set: row 4's
    outcome = cr.decide(cr.APPLY, True, True, ct.BY_KEY[FUEL], got, 0x42, cr.KeyState(), lambda: False, lambda: TR.cr.STANDS, True,
                        rig.clock.boot_ms()).outcome
    assert outcome == "out_of_range" and outcome in twin.cockpit.CLEAR_REASONS
    cloud(rig, {TEMP_R: 22, ARC: 2 ** 32, TEMP_L: float("nan")})
    rig.run(3)
    got, why = cr.parse_desired((rig.ddir / "desired.json").read_bytes(), cr.APPLY, BOOT)
    assert why is None and got is not None and set(got.keys) == {DISTANCE, TEMP_L, FUEL, BOOL_KEY, TEMP_R}
    assert type(got.keys[TEMP_R].desired) is float and got.keys[TEMP_R].desired == 22.0 and got.keys[TEMP_L].desired == 21.0
    assert (got.keys[TEMP_R].reported_ts, got.keys[TEMP_R].reported) == (None, None)
    old = json.loads(data)
    old["version"] = 1
    for e in old["keys"].values():
        del e["reported"], e["made"]
    del old["boot"]
    assert cr.parse_desired(TR.raw(old), cr.APPLY, BOOT) == (None, "apply-needs-version-3")
    assert cr.parse_desired(TR.raw(old), cr.DRY, BOOT)[1] is None


# --- the loop: the agent on its fakes and the connector on the Rig, the two directories shared

def loop_rig(twin: Any, frozen: Any, tmp_path: Path) -> TC.Rig:
    for d in ("state", "report", "desired"):
        (tmp_path / d).mkdir(exist_ok=True)
    rig = TC.Rig(twin, frozen, tmp_path, TC.normal_values(frozen), cockpit_report=tmp_path / "report",
                 cockpit_desired=tmp_path / "desired")
    rig.rdir, rig.ddir = tmp_path / "report", tmp_path / "desired"          # type: ignore[attr-defined]
    return polled_by_an_agent(rig)


def one_host(agent: Any, rig: TC.Rig) -> None:
    """The agent and the connector run on one host: one time since its boot."""
    agent._boot_ms = rig.clock.boot_ms
    agent.boot = BOOT


def set_line(key: str, text: str) -> str:
    e = TR.ct.BY_KEY[key]
    return "cmd car_service set-property-value 0x%08x %d %s" % (e.prop_id, e.area, text)


def test_loop_a_cloud_write_after_the_agents_own_write_applies(twin, frozen, tmp_path):
    cr = TR.cr
    agent, dev, _logs, _docker = TR.agent_with(tmp_path, cr.APPLY)          # settled: the ledger, the report, downlink.json
    rig = loop_rig(twin, frozen, tmp_path)
    one_host(agent, rig)
    rig.start().run(3)                                                       # no shadow yet: the car's values go up
    cloud(rig, {DISTANCE: 0x23})
    rig.run(3)
    agent.poll()
    assert dev.vhal.values[DISTANCE] == 0x23 and TR.outcomes(tmp_path) == {DISTANCE: "applied"}
    rig.run(70)                                                              # the car's report goes, with the clear
    assert rig.shadow.docs["config"]["reported"][DISTANCE] == 0x23 and DISTANCE not in rig.shadow.docs["config"]["desired"]
    rig.shadow.now_s += 65                                                   # the service's clock went on with the rig's
    cloud(rig, {DISTANCE: 0x24})                                             # the operator writes after the car's report reached the shadow
    rig.run(0.1)
    window = desired_doc(rig)
    assert window is not None and window["keys"][DISTANCE]["desired"] == 0x24 and window["keys"][DISTANCE]["reported_ts"] is None
    agent.poll()                                                             # between the delta's merge and the get's answer: held
    assert len(dev.sets) == 1
    rig.run(2)
    agent.poll()
    assert dev.sets[1:] == [set_line(DISTANCE, "36")] and dev.vhal.values[DISTANCE] == 0x24
    assert TR.decision_of(tmp_path, DISTANCE) == {"desired_ts": stamp(rig, "desired", DISTANCE), "outcome": "applied"}


def test_loop_a_cloud_write_after_case_a_applies(twin, frozen, tmp_path):
    cr = TR.cr
    agent, dev, _logs, _docker = TR.agent_with(tmp_path, cr.APPLY)
    rig = loop_rig(twin, frozen, tmp_path)
    one_host(agent, rig)
    rig.start().run(3)
    agent.poll()
    dev.vhal.values[DISTANCE] = 0x23                                         # case A: the user, in the car
    agent.poll()
    rig.run(2)
    cloud(rig, {DISTANCE: 0x24})                                             # before the car's report went: the key is due
    rig.run(2)
    assert desired_doc(rig) is None or entry(rig, DISTANCE) == (None, None)          # the shadow's reported equals it: no delta
    agent.poll()
    assert dev.sets == [] and not (tmp_path / "report" / cr.OUTCOME_FILE).exists()          # held, nothing decided
    release = hold_gets(rig)
    rig.run(70)                                                              # the car's report goes; its get is in flight
    assert rig.shadow.docs["config"]["reported"][DISTANCE] == 0x23
    cloud(rig, {DISTANCE: 0x24})                                             # the operator writes again, after the car's report
    rig.run(2)
    agent.poll()
    assert dev.sets == [] and desired_doc(rig)["keys"] == {}
    release()
    answer_now(rig)
    rig.run(2)
    agent.poll()
    assert dev.sets == [set_line(DISTANCE, "36")] and dev.vhal.values[DISTANCE] == 0x24
    assert TR.decision_of(tmp_path, DISTANCE) == {"desired_ts": stamp(rig, "desired", DISTANCE), "outcome": "applied"}


def test_loop_a_change_taken_with_the_switch_off_and_undone_is_not_overwritten(twin, frozen, tmp_path):
    cr, ca = TR.cr, TR.ca
    vhal, clock = TR.settle(tmp_path)                                        # the agent with the switch off
    rig = loop_rig(twin, frozen, tmp_path)
    rig.start().run(3)                                                       # the car's values go up: the interval starts
    dev = TR.FakeDevice(vhal, clock)
    off = ca.Agent(dev, dev.clock, lambda m: None, state_dir=tmp_path / "state", report_dir=tmp_path / "report")
    vhal.values[DISTANCE] = 0x23                                             # A -> B, taken with the switch off ...
    off.poll()
    rig.run(2)
    vhal.values[DISTANCE] = 0x24                                             # ... and back, inside the interval
    off.poll()
    off.close()
    rig.run(2)
    cloud(rig, {DISTANCE: 0x23})                                             # the operator writes B before the re-send
    rig.run(70)                                                              # the touched key goes again, with a new stamp
    assert carrying(rig)[-1] == {DISTANCE: 0x24}
    agent, sdev, _logs, _docker = TR.agent_with(tmp_path, cr.APPLY, dev=TR.SetDevice(vhal, clock))
    one_host(agent, rig)
    agent.poll()
    assert sdev.sets == [] and TR.outcomes(tmp_path) == {DISTANCE: "superseded_local"}
    cloud(rig, {DISTANCE: 0x23})                                             # a write after the re-send applies
    rig.run(3)
    agent.poll()
    assert sdev.sets == [set_line(DISTANCE, "35")] and TR.outcomes(tmp_path) == {DISTANCE: "applied"}


def test_loop_a_change_undone_with_a_get_in_flight_at_the_re_send_is_not_overwritten(twin, frozen, tmp_path):
    """As above, with the operator's write just before the re-send: its delta's get is in flight when the re-send goes, and
    its answer, the shadow before the re-send, must not show the old reported stamp as current."""
    cr, ca = TR.cr, TR.ca
    vhal, clock = TR.settle(tmp_path)
    rig = loop_rig(twin, frozen, tmp_path)
    rig.start().run(3)
    dev = TR.FakeDevice(vhal, clock)
    off = ca.Agent(dev, dev.clock, lambda m: None, state_dir=tmp_path / "state", report_dir=tmp_path / "report")
    vhal.values[DISTANCE] = 0x23                                             # A -> B -> A, taken with the switch off
    off.poll()
    rig.run(2)
    vhal.values[DISTANCE] = 0x24
    off.poll()
    off.close()
    rig.run(2)
    taken = rig.fake.on_publish
    held: List[str] = []
    old: List[bytes] = []

    def service(topic: str, payload: bytes) -> None:
        if topic.endswith("/get"):
            held.append(topic)
            return
        if topic == TC.CONFIG_UPDATE and DISTANCE.encode("ascii") in payload and old:
            rig.fake.deliver(TC.CONFIG_GET + "/accepted", old.pop())          # the get was processed before the re-send
        taken(topic, payload)

    rig.fake.on_publish = service
    n = len(carrying(rig))
    while len(carrying(rig)) == n:
        if not held and not old and rig.conn._ck_t is not None and rig.clock.monotonic() - rig.conn._ck_t >= 59.5:
            cloud(rig, {DISTANCE: 0x23})                                     # the operator writes B just before the re-send
            rig.run(0.1)
            old.append(captured_answer(rig))
        rig.run(0.1)
        assert rig.now() < 300
    assert carrying(rig)[-1] == {DISTANCE: 0x24} and not old
    rig.run(1.5)
    agent, sdev, _logs, _docker = TR.agent_with(tmp_path, cr.APPLY, dev=TR.SetDevice(vhal, clock))
    one_host(agent, rig)
    agent.poll()
    assert sdev.sets == []                                                   # held: the reported view is unknown
    rig.fake.on_publish = taken
    answer_now(rig)
    rig.run(2)
    agent.poll()
    assert sdev.sets == [] and TR.outcomes(tmp_path) == {DISTANCE: "superseded_local"}


def test_loop_a_first_run_beside_a_shadow_that_holds_the_cars_values_applies_a_later_write(twin, frozen, tmp_path):
    cr = TR.cr
    rig = loop_rig(twin, frozen, tmp_path)
    cloud(rig, {DISTANCE: 0x23})                                             # an operator's write of an earlier day
    reported_by_hand(rig, REPORT)                                            # and the car's values, reported after it
    rig.start().run(3)
    agent, dev, _logs, _docker = TR.agent_with(tmp_path, cr.APPLY, settled=False)          # a new state directory: a first run
    one_host(agent, rig)
    agent.poll()
    assert dev.sets == [] and TR.outcomes(tmp_path) == {DISTANCE: "superseded_local"}
    rig.run(70)
    assert carrying(rig) == []                                               # the car's values are the shadow's: nothing re-sent
    cloud(rig, {DISTANCE: 0x23})
    rig.run(3)
    agent.poll()
    assert dev.sets == [set_line(DISTANCE, "35")] and TR.outcomes(tmp_path) == {DISTANCE: "applied"}


# --- a wish is valid for ten minutes from when it was made in the cloud

def made_of(rig: TC.Rig, key: str = DISTANCE) -> int:
    doc = desired_doc(rig)
    assert doc is not None
    return doc["keys"][key]["made"]


@pytest.mark.parametrize("age,outcome", [(540, "applied"), (610, "expired"), (3 * 86400, "expired")])
def test_loop_a_car_that_comes_back_takes_a_wish_of_the_last_ten_minutes_only(twin, frozen, tmp_path, age, outcome):
    """The wish was made while the car was off: three days ago is long before this host's boot."""
    agent, dev, _logs, _docker = TR.agent_with(tmp_path, TR.cr.APPLY)
    rig = loop_rig(twin, frozen, tmp_path)
    one_host(agent, rig)
    reported_by_hand(rig, REPORT)
    cloud(rig, {DISTANCE: 0x23})
    rig.shadow.now_s += age
    rig.start().run(3)
    assert (made_of(rig) < 0) == (age > 1000)
    agent.poll()
    assert TR.outcomes(tmp_path) == {DISTANCE: outcome} and len(dev.sets) == (outcome == "applied")
    rig.run(70)
    assert DISTANCE not in rig.shadow.docs["config"]["desired"]
    assert rig.shadow.docs["config"]["reported"].get("cockpit_last", {}).get(DISTANCE) == (None if outcome == "applied" else "expired")


def test_loop_a_wish_that_waited_for_the_gets_answer_while_the_car_drove_is_not_applied_at_the_next_stop(twin, frozen, tmp_path):
    agent, dev, _logs, _docker = TR.agent_with(tmp_path, TR.cr.APPLY)
    rig = loop_rig(twin, frozen, tmp_path)
    one_host(agent, rig)
    reported_by_hand(rig, {UNIT: 0x31})
    rig.start().run(0.2)
    release = hold_gets(rig)
    rig.run(3)                                                               # the car's values go up: the reported stamps are not known
    cloud(rig, {DISTANCE: 0x23})
    rig.run(2)
    assert entry(rig, DISTANCE) == (None, None)
    parked = agent.motion
    agent.motion = TR.Motion()
    agent.motion.clock = dev.clock
    agent.motion.moves()
    agent.poll()
    assert TR.outcomes(tmp_path) == {DISTANCE: "not_standing"}
    release()
    answer_now(rig)
    agent.motion = parked
    rig.run(2)
    agent.poll()
    assert dev.sets == [] and TR.outcomes(tmp_path) == {DISTANCE: "not_standing"}


def test_a_step_of_the_wall_clock_moves_no_wishs_age_and_a_suspend_counts(twin, frozen, tmp_path):
    rig = ck_rig(twin, frozen, tmp_path, downlink=True)
    cloud(rig, {DISTANCE: 0x23})
    rig.start().run(3)
    made = made_of(rig)
    assert 0 <= rig.clock.boot_ms() - made <= 10_000
    rig.clock._wall0 += 86_400_000
    rig.clock.suspended_ms += 900_000                                        # the monotonic clock stood
    rig.run(3)
    assert made_of(rig) == made and rig.clock.boot_ms() - made > TR.cr.TTL_S * 1000


def test_a_message_that_was_long_under_way_makes_no_wish_younger(twin, frozen, tmp_path):
    rig = ck_rig(twin, frozen, tmp_path, downlink=True)
    reported_by_hand(rig, {DISTANCE: 0x24})
    rig.start().run(3)
    late = {"state": {DISTANCE: 0x23}, "metadata": {DISTANCE: {"timestamp": rig.shadow.now_s}}, "version": 50, "timestamp": rig.shadow.now_s}
    then = rig.clock.boot_ms()
    rig.run(80)
    assert rig.fake.deliver(TC.CONFIG_UPDATE + "/delta", json.dumps(late).encode("ascii"))
    gets = rig.conn.counters["sent_get"]
    rig.run(1)
    assert desired_doc(rig)["keys"] == {} and rig.conn.counters["sent_get"] > gets          # held until an answer gives its time
    rig.shadow.docs["config"]["version"] = 50
    rig.shadow.now_s += 80
    rig.shadow.docs["config"]["desired"][DISTANCE] = 0x23
    rig.shadow.docs["config"]["stamps"]["desired"][DISTANCE] = rig.shadow.now_s - 80
    answer_now(rig)
    rig.run(2)
    assert made_of(rig) <= then


def test_an_answer_counts_from_when_its_get_was_asked(twin, frozen, tmp_path):
    """How long that answer was under way is not known, so a wish may look older by all of it, and never younger."""
    rig = ck_rig(twin, frozen, tmp_path, downlink=True)
    cloud(rig, {DISTANCE: 0x23})
    release = hold_gets(rig)
    rig.start()
    sent_at = rig.clock.boot_ms()
    rig.run(4)
    release()
    answer_now(rig)
    rig.run(1.5)
    assert made_of(rig) == sent_at - 1000


def view_of(twin: Any) -> Any:
    return twin.cockpit.DesiredView(1, BOOT)


def said(ts: int, stamp_: int, flat: bool = False) -> Dict[str, Any]:
    meta: Dict[str, Any] = {DISTANCE: {"timestamp": stamp_}}
    return {"version": ts, "timestamp": ts, "metadata": meta if flat else {"desired": meta}, "state": {}}


def made_in(view: Any, key: str = DISTANCE) -> Optional[int]:
    e = json.loads(view.encode())["keys"].get(key)
    return None if e is None else e["made"]


def test_the_time_of_a_wish_is_the_earliest_ever_given_and_a_slow_delta_gives_none(twin):
    view, want = view_of(twin), {DISTANCE: 0x23}
    view.take_get(said(500, 400), want, 9_000, 7_000)
    assert made_in(view) == 7_000 - 101_000
    view.take_get(said(520, 400), want, 90_000, 80_000)                        # by this answer it is younger: the earlier time stands
    assert made_in(view) == 7_000 - 101_000
    slack = twin.cockpit.CLOCK_SLACK_MS
    view.take_delta(said(530, 530, True), want, 90_000 + slack)                # the offset is 80000 - 520000
    assert made_in(view) == -440_000 + 529_000 and not view.unsure
    view.take_delta(said(531, 531, True), want, 91_001 + slack)                # later than the slack allows: nobody can say
    assert made_in(view) is None and view.unsure
    view.take_get(said(540, 531), want, 200_000, 150_000)
    assert made_in(view) == min(91_001 + slack, 150_000 - 10_000) and not view.unsure


def test_a_lost_gets_answer_keeps_no_later_one_behind(twin):
    """The answer of the second get is taken for the first's: older by the time between them, and not by more from then on."""
    view, want = view_of(twin), {DISTANCE: 0x23}
    view.take_get(said(100, 90), want, 61_000, 1_000, False)
    assert made_in(view) == 1_000 - 11_000
    view.take_get(said(1000, 990), want, 961_000, 60_000, False)               # asked 15 minutes before its answer, by the count
    assert made_in(view) == 1_000 - 100_000 + 989_000


@pytest.mark.parametrize("kind", ["suspend", "frozen", "late"])
@pytest.mark.parametrize("hours", [8, 0.3, 80 / 3600])
def test_loop_an_answer_that_lay_unread_over_a_pause_applies_no_wish_older_than_ten_minutes(twin, frozen, tmp_path, kind, hours):
    """The get was answered at once, and the host slept, or the process stood, before the connector read the answer."""
    agent, dev, _logs, _check = TR.agent_with(tmp_path, TR.cr.APPLY)
    rig = loop_rig(twin, frozen, tmp_path)
    one_host(agent, rig)
    reported_by_hand(rig, REPORT)
    cloud(rig, {DISTANCE: 0x23})
    rig.shadow.now_s += 30
    hold_gets(rig)
    rig.start()
    answer = captured_answer(rig)
    before, ms = rig.clock.boot_ms(), int(hours * 3600_000)
    if kind == "suspend":
        rig.clock.suspended_ms += ms                                         # the monotonic clock stood
    elif kind == "frozen":
        rig.clock.advance(ms / 1000)
    else:
        rig.run(ms / 1000)
    rig.shadow.now_s += ms // 1000
    hold_all(rig)
    rig.fake.deliver(TC.CONFIG_GET + "/accepted", answer)
    rig.run(1.5)
    doc = desired_doc(rig)
    assert doc is None or DISTANCE not in doc["keys"] or doc["keys"][DISTANCE]["made"] <= before - 30_000
    agent.poll()
    if ms > 500_000:
        assert dev.sets == [] and (not (tmp_path / "report" / "outcome.json").exists() or TR.outcomes(tmp_path) == {DISTANCE: "expired"})


def test_loop_a_delta_that_lay_unread_over_a_suspend_is_not_applied(twin, frozen, tmp_path):
    agent, dev, _logs, _check = TR.agent_with(tmp_path, TR.cr.APPLY)
    rig = loop_rig(twin, frozen, tmp_path)
    one_host(agent, rig)
    reported_by_hand(rig, REPORT)
    rig.start().run(3)
    now = rig.shadow.now_s + 1
    delta = {"state": {DISTANCE: 0x23}, "metadata": {DISTANCE: {"timestamp": now}}, "version": 50, "timestamp": now}
    release = hold_gets(rig)
    rig.clock.suspended_ms += 8 * 3600_000
    gets = rig.conn.counters["sent_get"]
    assert rig.fake.deliver(TC.CONFIG_UPDATE + "/delta", json.dumps(delta).encode("ascii"))
    rig.run(3)
    assert desired_doc(rig)["keys"] == {} and rig.conn.counters["sent_get"] == gets + 1          # not in the file, and the get asked at once
    agent.poll()
    assert dev.sets == [] and not (tmp_path / "report" / "outcome.json").exists()
    release()
    cloud(rig, {DISTANCE: 0x23})                                             # the service still holds it, from before the suspend
    rig.shadow.now_s += 8 * 3600
    rig.shadow.docs["config"]["version"] = 60
    answer_now(rig)
    rig.run(3)
    agent.poll()
    assert dev.sets == [] and TR.outcomes(tmp_path) == {DISTANCE: "expired"}


@pytest.mark.parametrize("step", [-3600, 3600, 700, "a glitch"])
def test_loop_a_step_of_the_services_clock_neither_ends_the_wishes_after_it_nor_makes_one_younger(twin, frozen, tmp_path, step):
    agent, dev, _logs, _check = TR.agent_with(tmp_path, TR.cr.APPLY)
    rig = loop_rig(twin, frozen, tmp_path)
    one_host(agent, rig)
    reported_by_hand(rig, dict(REPORT, **{BOOL_KEY: True}))
    release = hold_gets(rig)
    release()
    rig.start().run(3)
    cloud(rig, {FUEL: 0x41})                                                 # a wish from before the step
    rig.run(2)
    before = made_of(rig, FUEL)
    if step == "a glitch":                                                   # one message far ahead, then right again
        rig.shadow.now_s += 700
        cloud(rig, {BOOL_KEY: False})
        rig.run(2)
        rig.shadow.now_s -= 700
    else:
        rig.shadow.now_s += step
    at = rig.clock.boot_ms()
    cloud(rig, {DISTANCE: 0x23})
    rig.run(3)
    assert at - 20_000 <= made_of(rig) <= at + 1000
    assert FUEL not in desired_doc(rig)["keys"] or made_of(rig, FUEL) <= before
    for _ in range(3):
        agent.poll()
    assert TR.outcomes(tmp_path).get(DISTANCE) in ("applied", "superseded_local") and "expired" != TR.outcomes(tmp_path).get(DISTANCE)


def test_a_new_connection_makes_no_wish_younger_after_a_step_back_of_the_services_clock(twin, frozen, tmp_path):
    rig = ck_rig(twin, frozen, tmp_path, downlink=True)
    cloud(rig, {DISTANCE: 0x23})
    rig.start().run(3)
    first = made_of(rig)
    rig.run(400)
    rig.shadow.now_s += 100                                                  # 300 s short of what passed
    rig.fake.resume()
    rig.run(70)
    assert made_of(rig) <= first


def test_a_wish_that_stands_is_not_forgotten_however_many_others_come(twin):
    view, wish = view_of(twin), twin.cockpit.wish
    view.take_get(said(100, 100), {DISTANCE: 0x23}, 5000, 4000)
    first = made_in(view)
    for i in range(3 * twin.cockpit.MADE_KEPT):
        t = 101 + i
        doc = {"version": t, "timestamp": t, "metadata": {FUEL: {"timestamp": t}}, "state": {}}
        view.take_delta(doc, {FUEL: 0x41 + i % 2}, 5000 + 1000 * i)
        assert made_in(view) == first and made_in(view, FUEL) is not None
    assert len(view.made) == twin.cockpit.MADE_KEPT and view.dated <= set(view.made)
    assert {wish(k, e) for k, e in view.keys.items()} <= view.dated


def given_up(rig: TC.Rig) -> List[Dict[str, Any]]:
    return [r for r in rig.log("cockpit") if r["why"] == "given-up"]


@pytest.mark.parametrize("through", ["deltas", "shadow"])
def test_the_connector_outlives_a_hundred_changes_beside_a_wish_no_delta_names(twin, frozen, tmp_path, through):
    """Found in review: the distance's wish equals the car's value, no agent decides it, and another setting goes to and fro."""
    rig = loop_rig(twin, frozen, tmp_path)
    reported_by_hand(rig, dict(REPORT, **{DISTANCE: 0x23}))
    cloud(rig, {DISTANCE: 0x23})
    rig.start().run(3)
    made = made_of(rig)
    now, version = rig.shadow.now_s, rig.shadow.docs["config"]["version"]
    for i in range(110):
        if through == "shadow":
            rig.shadow.now_s += 5
            cloud(rig, {TEMP_L: 19.5 + i % 2})                               # never the car's value: each is in a delta
            rig.run(5)
        else:
            t = now + 1 + i
            delta = {"state": {FUEL: 0x41 + i % 2}, "metadata": {FUEL: {"timestamp": t}}, "version": version + 1 + i, "timestamp": t}
            rig.fake.deliver(TC.CONFIG_UPDATE + "/delta", json.dumps(delta).encode("ascii"))
            rig.run(1)
    assert made_of(rig) <= made and rig.conn._view is not None and given_up(rig) == []


@pytest.mark.parametrize("where", ["encode", "take_delta", "unsure", "clears", "read_outcome"])
def test_an_error_of_the_cockpit_part_costs_its_file_and_not_the_link(twin, frozen, tmp_path, monkeypatch, where):
    rig = loop_rig(twin, frozen, tmp_path)
    reported_by_hand(rig, REPORT)
    cloud(rig, {DISTANCE: 0x23})
    rig.start().run(3)
    assert DISTANCE in desired_doc(rig)["keys"]

    def broken(*_a: Any, **_k: Any) -> Any:
        raise KeyError("a value no log may show")
    with monkeypatch.context() as m:
        if where in ("clears", "read_outcome"):
            m.setattr(twin.cockpit, where, broken)
            outcome_file(rig, {DISTANCE: (stamp(rig, "desired", DISTANCE), "expired")})
        else:
            m.setattr(twin.cockpit.DesiredView, where, property(broken) if where == "unsure" else broken)
        cloud(rig, {FUEL: 0x41, "rate_hz": 10})
        rig.run(130)
        assert desired_doc(rig) is None and rig.conn.rate_hz == 10          # the other orders go on
        cloud(rig, {FUEL: 0x42, "rate_hz": 1})
        rig.fake.resume()                                                    # a new view meets the same error
        rig.run(130)
        assert desired_doc(rig) is None and rig.conn.rate_hz == 1
        told = given_up(rig)
        assert told and len({json.dumps(r["where"]) for r in told}) == len(told) <= 2 and "no log may show" not in json.dumps(told)
        sent = rig.conn.counters["sent_telemetry"]
        rig.run(130)
        assert rig.conn.counters["sent_telemetry"] > sent
    (tmp_path / "report" / "outcome.json").unlink(missing_ok=True)
    rig.fake.resume()
    rig.run(5)
    assert DISTANCE in desired_doc(rig)["keys"]                              # mended, a new connection has the wishes again


def test_the_get_for_a_wish_with_no_time_goes_again_a_minute_after_a_lost_one(twin, frozen, tmp_path):
    rig = loop_rig(twin, frozen, tmp_path)
    reported_by_hand(rig, REPORT)
    put(rig.rdir, REPORT)                                                    # nothing to report, so no mark asks a get
    rig.start().run(130)
    release = hold_gets(rig)
    rig.shadow.now_s += 30                                                   # 100 s short of what passed: the delta has no time
    cloud(rig, {DISTANCE: 0x23})
    gets = rig.conn.counters["sent_get"]
    rig.run(10)
    assert rig.conn.counters["sent_get"] == gets + 1 and desired_doc(rig)["keys"] == {}
    rig.run(60)
    assert rig.conn.counters["sent_get"] == gets + 2
    release()
    rig.run(62)
    assert DISTANCE in desired_doc(rig)["keys"]


def late_order(rig: TC.Rig) -> Path:
    """An order of the cloud whose write fails: the spool directory is away, as long as the returned one is not renamed back."""
    away = rig.spool.with_name("away")
    rig.spool.rename(away)
    cloud(rig, {"scenario": TC.SCENARIO})
    return away


def config_gets(rig: TC.Rig) -> int:
    return len(rig.at(TC.CONFIG_GET))


def test_a_late_order_whose_answer_is_lost_is_asked_for_again_and_written(twin, frozen, tmp_path):
    rig = loop_rig(twin, frozen, tmp_path)
    reported_by_hand(rig, REPORT)
    put(rig.rdir, REPORT)
    rig.start().run(130)
    away, gets = late_order(rig), config_gets(rig)
    release = hold_gets(rig)
    rig.run(70)
    assert config_gets(rig) == gets + 1
    away.rename(rig.spool)
    release()
    rig.run(70)
    assert config_gets(rig) == gets + 2 and (rig.spool / "desired.json").exists()


def test_a_late_order_with_no_answer_at_all_is_given_up_with_a_line(twin, frozen, tmp_path):
    rig = loop_rig(twin, frozen, tmp_path)
    reported_by_hand(rig, REPORT)
    put(rig.rdir, REPORT)
    rig.start().run(130)
    late_order(rig)
    gets = config_gets(rig)
    hold_gets(rig)
    rig.run(3000)
    assert config_gets(rig) == gets + twin.limits.SPOOL_ASKS and rig.log("spool")[-1]["error"] == "given-up"


def test_a_late_order_and_a_wish_with_no_time_share_their_gets_and_leave_the_kept_places(twin, frozen, tmp_path):
    """Neither floods the other: every get is for both, the limiter refuses none, and two places stay for a new connection."""
    L = twin.limits
    rig = loop_rig(twin, frozen, tmp_path)
    reported_by_hand(rig, REPORT)
    put(rig.rdir, REPORT)
    rig.start().run(130)
    away, gets = late_order(rig), config_gets(rig)
    release = hold_gets(rig)
    rig.shadow.now_s -= 100
    cloud(rig, {DISTANCE: 0x23})
    rig.run(290)
    assert config_gets(rig) - gets <= 6                                      # once a minute, not once a minute for each
    rig.run(3300)
    assert config_gets(rig) - gets <= L.GET_MAX_PER_WINDOW - L.GET_KEPT
    assert rig.conn.uplink.get_room() >= L.GET_KEPT and rig.conn.counters["refused_get"] == 0
    away.rename(rig.spool)
    release()
    rig.run(L.GET_PLACE_S + 70)
    assert DISTANCE in desired_doc(rig)["keys"]


def test_a_late_orders_get_that_waits_for_a_place_does_not_hold_back_a_wish_with_no_time(twin, frozen, tmp_path):
    rig = loop_rig(twin, frozen, tmp_path)
    reported_by_hand(rig, REPORT)
    put(rig.rdir, REPORT)
    rig.start().run(130)
    while rig.conn.uplink.get_room() > twin.limits.GET_KEPT:
        rig.conn.uplink.publish(TC.CONFIG_GET, b"")
    late_order(rig)
    rig.run(64)
    assert rig.conn._get_due and rig.conn.uplink.get_room() == twin.limits.GET_KEPT
    rig.shadow.now_s -= 100
    cloud(rig, {DISTANCE: 0x23})
    rig.run(3)
    assert DISTANCE in desired_doc(rig)["keys"]


def test_the_file_names_this_boot(twin, frozen, tmp_path, this_boot):
    rig = ck_rig(twin, frozen, tmp_path, downlink=True)
    cloud(rig, {DISTANCE: 0x23})
    rig.start().run(3)
    doc = desired_doc(rig)
    assert doc is not None and doc["boot"] == BOOT == twin.cockpit.boot_id()
    this_boot.write_bytes(b"\xff")
    assert twin.cockpit.boot_id() == ""
    this_boot.unlink()
    assert twin.cockpit.boot_id() == ""


def test_the_two_programs_read_one_clock(twin):
    a, b = twin.connector.SystemClock().boot_ms(), TR.ca.RealClock().boot_ms()
    assert type(a) is int and 0 <= b - a < 10_000


# --- what the downlink's gets and reports leave behind

def test_a_report_lost_with_its_connection_goes_again_on_the_next(twin, frozen, tmp_path):
    """The report was taken by the broker, not by the shadow, and its rejection was lost with the connection: the new
    connection's answer shows the old value, so the key is due again."""
    rig = ck_rig(twin, frozen, tmp_path, downlink=True, report=REPORT)
    reported_by_hand(rig, REPORT)
    rig.start().run(3)
    service = rig.fake.on_publish
    rig.fake.on_publish = lambda topic, payload: None
    put(rig.rdir, dict(REPORT, **{DISTANCE: 0x23}))
    rig.run(3)
    assert carrying(rig) == [{DISTANCE: 0x23}]
    rig.fake.on_publish = service
    rig.fake.resume()
    rig.run(70)
    assert carrying(rig) == [{DISTANCE: 0x23}] * 2 and rig.shadow.docs["config"]["reported"][DISTANCE] == 0x23


def test_one_undecided_key_among_the_reports_keys_asks_the_get_with_no_delta(twin, frozen, tmp_path):
    """The connector does not lean on the service's delta after a reported-only update: none comes here, and a key with no desired
    value goes in the same report."""
    rig = ck_rig(twin, frozen, tmp_path, downlink=True, report=REPORT)
    reported_by_hand(rig, REPORT)
    cloud(rig, {FUEL: 0x41})
    rig.start().run(3)
    emit = rig.shadow._emit
    rig.shadow._emit = lambda name, suffix, doc: None if suffix == "update/delta" else emit(name, suffix, doc)
    gets = rig.conn.counters["sent_get"]
    put(rig.rdir, dict(REPORT, **{FUEL: 0x41, DISTANCE: 0x23}))
    rig.run(5)
    assert carrying(rig) == [{FUEL: 0x41, DISTANCE: 0x23}] and rig.conn.counters["sent_get"] == gets + 1
    assert entry(rig, FUEL) == (stamp(rig, "reported", FUEL), 0x41)


def test_a_later_answers_value_not_of_its_kind_is_null_though_an_earlier_one_held_one(twin, frozen, tmp_path):
    rig = ck_rig(twin, frozen, tmp_path, downlink=True)
    reported_by_hand(rig, REPORT)
    cloud(rig, {DISTANCE: 0x23})
    rig.start().run(3)
    assert entry(rig, DISTANCE) == (stamp(rig, "reported", DISTANCE), 0x24)
    reported_by_hand(rig, {DISTANCE: "far"})
    rig.conn._get_due = True
    rig.run(3)
    assert entry(rig, DISTANCE) == (None, None)


def test_a_refused_or_failed_get_counts_no_get_in_flight(twin, frozen, tmp_path):
    """Only a get that went is waited for: one counted without having gone would take a later answer for its own."""
    rig = ck_rig(twin, frozen, tmp_path, downlink=True, report=REPORT)
    reported_by_hand(rig, REPORT)
    rig.start().run(3)
    waiting = len(rig.conn._ck_gets)
    publish = rig.conn.uplink.publish

    def refuse(topic: str, payload: bytes, qos: int = 1) -> None:
        if topic.endswith("/get"):
            raise twin.limiter.LimitRefused("window", 5.0)
        publish(topic, payload, qos)

    rig.conn.uplink.publish = refuse
    sent = rig.conn.counters["sent_get"]
    rig.conn._get_due = True
    rig.run(3)
    assert rig.conn.counters["sent_get"] == sent and len(rig.conn._ck_gets) == waiting


def test_at_most_one_desired_json_write_a_second(twin, frozen, tmp_path):
    rig = ck_rig(twin, frozen, tmp_path, downlink=True)
    cloud(rig, {TEMP_L: 17.5})
    rig.start().run(1.5)
    written = rig.conn.counters["desired_written"]

    def each(r: TC.Rig) -> None:          # a new desired value every tick
        cloud(r, {TEMP_L: 17.5 + 0.5 * (int(round(r.clock.monotonic() * 10)) % 20)})

    rig.run(10, each)
    assert 9 <= rig.conn.counters["desired_written"] - written <= 11


@pytest.mark.skipif(not hasattr(__import__("os"), "mkfifo"), reason="a FIFO needs os.mkfifo")
def test_a_fifo_in_the_place_of_the_report_or_the_outcome_file_is_refused_without_waiting(twin, tmp_path):
    import os
    os.mkfifo(str(tmp_path / "report.json"))
    os.mkfifo(str(tmp_path / "outcome.json"))
    assert twin.cockpit.read_report(tmp_path) == (None, "unreadable")
    assert twin.cockpit.read_outcome(tmp_path) == (None, "unreadable")


def test_a_deltas_stamp_is_taken_from_the_nested_metadata_when_the_flat_one_is_missing(twin, frozen, tmp_path):
    rig = ck_rig(twin, frozen, tmp_path, downlink=True)
    reported_by_hand(rig, {UNIT: 0x31})
    rig.start().run(3)
    v = rig.shadow.docs["config"]["version"]
    delta = {"state": {TEMP_L: 21.5}, "metadata": {"desired": {TEMP_L: {"timestamp": 1790000100}}}, "version": v + 3,
             "timestamp": 1790000101}
    rig.fake.deliver(TC.CONFIG_DELTA, json.dumps(delta).encode("utf-8"))
    rig.run(3)
    doc = desired_doc(rig)
    assert doc is not None and doc["keys"][TEMP_L]["desired_ts"] == 1790000100


def test_desired_json_is_synced_before_its_rename(twin, frozen, tmp_path, monkeypatch):
    order: List[str] = []
    real_fsync, real_replace = twin.cockpit.os.fsync, twin.cockpit.os.replace
    monkeypatch.setattr(twin.cockpit.os, "fsync", lambda fd: (order.append("fsync"), real_fsync(fd))[1])
    monkeypatch.setattr(twin.cockpit.os, "replace", lambda a, b: (order.append("replace"), real_replace(a, b))[1])
    twin.cockpit.write_atomic(tmp_path, "desired.json", b"{}\n")
    assert order == ["fsync", "replace"] and (tmp_path / "desired.json").read_bytes() == b"{}\n"


def test_no_value_and_no_key_in_any_log_line(twin, frozen, tmp_path):
    rig = ck_rig(twin, frozen, tmp_path, downlink=True, report=dict(REPORT, **{TEMP_L: 23.5}))
    reported_by_hand(rig, REPORT)
    cloud(rig, {TEMP_R: 26.5, DISTANCE: 0x23})
    rig.start().run(3)
    (rig.rdir / "outcome.json").write_bytes(b"{\"version\": 1, \"keys\": {\"0x15600503:0x2\": {}}}")
    rig.run(70)
    outcome_file(rig, {DISTANCE: (stamp(rig, "desired", DISTANCE), "out_of_range"),
                       TEMP_R: (stamp(rig, "desired", TEMP_R), "superseded_local")})
    rig.run(130)
    rig.stop()
    assert clears(rig) and rig.conn.counters["cockpit_cleared"] == 2 and rig.conn.counters["outcome_refused"] == 1
    text = rig.out.getvalue()
    for word in ("23.5", "26.5", "0x1", LINK, "out_of_range", "superseded_local", "cockpit_last", str(stamp(rig, "reported", DISTANCE))):
        assert word not in text, word
    assert all(isinstance(r.get("cleared", 0), int) for r in rig.log("config"))
    assert all(k.islower() and "0x" not in k for k in rig.conn.counters)


def test_the_readme_and_the_docstrings_name_version_3_the_clear_and_the_stale_rule(twin):
    text = " ".join(CONNECTOR_README.read_text(encoding="utf-8").split("## The cockpit part", 1)[1].split("## What it is not", 1)[0].split())
    for word in ("version 3", "ten minutes", "outcome.json", "cockpit_last", "outcome_refused", "cockpit_cleared", "would_apply", "touched",
                 "until the next get's answer", "removed at a new connection", "an answer is unusable", "unverified on the account"):
        assert word in text, word
    for doc in (twin.connector.__doc__, twin.cockpit.__doc__):
        said = " ".join(doc.split())
        assert "version 3" in said and "cockpit_last" in said and "outcome.json" in said, doc[:60]
    shadow = " ".join(twin.shadowdoc.__doc__.split())
    assert "No desired value" not in shadow and "cockpit_last" in shadow and "desired" in shadow and "null" in shadow


# ============================================================ a link lost and opened again, and a wish taken back

def outage(rig: TC.Rig, seconds: float) -> Dict[str, Any]:
    """The link is lost, and nobody tells the connector. Nothing arrives; a publish fails for `seconds`; the first one after
    that opens the new connection, subscribes, says that it resumed, and then goes on it (uplink_aws.py, _usable)."""
    fake, until = rig.fake, rig.clock.monotonic() + seconds
    publish, deliver = fake.publish, fake.deliver
    line: Dict[str, Any] = {"down": True, "at": None}

    def lazily(topic: str, payload: bytes, qos: int = 1) -> None:
        if line["down"]:
            if rig.clock.monotonic() < until:
                raise rig.twin.uplink.UplinkError("not connected")
            line.update(down=False, at=len(fake.published))
            fake.resume()
        publish(topic, payload, qos)

    fake.publish, fake.linked = lazily, lambda: not line["down"]
    fake.deliver = lambda topic, payload: False if line["down"] else deliver(topic, payload)
    return line


@pytest.mark.parametrize("opened_by", ["a-batch", "the-report-itself"])
@pytest.mark.parametrize("newer", [True, False], ids=["wished-again-meanwhile", "the-same-wish"])
def test_a_clear_decided_in_an_outage_waits_for_the_new_connections_answer(twin, frozen, tmp_path, opened_by, newer):
    """A decided wish is not cleared by the publish that opens the next connection: the operator may have written the key anew
    while the link was down, and a null deletes whatever stands there."""
    rig = ck_rig(twin, frozen, tmp_path, downlink=True, report=REPORT)
    reported_by_hand(rig, REPORT)
    cloud(rig, {DISTANCE: 0x23})
    rig.start().run(3)
    if opened_by == "the-report-itself":
        rig.src.values = {}                                                  # no batch and no document of its own
        rig.run(70)
    line = outage(rig, 100)
    decided = stamp(rig, "desired", DISTANCE)
    if newer:
        cloud(rig, {DISTANCE: 0x23})
    if opened_by == "a-batch":                                               # decided in the last second before that batch goes
        tried: List[float] = []
        failing = rig.fake.publish
        rig.fake.publish = lambda *a, **k: (tried.append(rig.clock.monotonic()), failing(*a, **k))[1]
        rig.run(100)
        rig.run(round(tried[0] + 60 - rig.clock.monotonic() - 0.5, 1))
        assert line["at"] is None
    outcome_file(rig, {DISTANCE: (decided, "expired")})
    rig.run(300)
    assert line["at"] is not None
    new = rig.fake.published[line["at"]:]
    first_get = [p.topic for p in new].index(TC.CONFIG_GET)
    assert not [p for p in new[:first_get] if b"cockpit_last" in p.payload or b'"desired"' in p.payload]
    if newer:
        assert clears(rig) == [] and rig.shadow.docs["config"]["desired"] == {DISTANCE: 0x23}
        assert desired_doc(rig)["keys"][DISTANCE]["desired_ts"] == stamp(rig, "desired", DISTANCE)
    else:
        assert clears(rig) == [{"desired": {DISTANCE: None}, "last": {DISTANCE: "expired"}}]
        assert rig.shadow.docs["config"]["desired"] == {}


def test_a_setting_changed_in_an_outage_goes_up_after_the_new_connections_answer(twin, frozen, tmp_path):
    rig = ck_rig(twin, frozen, tmp_path, report=REPORT)
    reported_by_hand(rig, REPORT)
    rig.src.values = {}
    rig.start().run(70)
    line = outage(rig, 100)
    put(rig.rdir, dict(REPORT, **{DISTANCE: 0x23}))
    rig.run(300)
    new = rig.fake.published[line["at"]:]
    assert new[0].topic == TC.CONFIG_GET and carrying(rig) == [{DISTANCE: 0x23}]


def decide_as_the_agent(rig: Any, key: str, car: Any) -> str:
    """What the agent's rule says, under `apply`, of `key` in the desired.json that stands (`missing` without a file)."""
    path = rig.ddir / "desired.json"
    if not path.exists():
        return "missing"
    got, why = TR.cr.parse_desired(path.read_bytes(), TR.cr.APPLY, BOOT)
    assert why is None
    return TR.cr.decide(TR.cr.APPLY, True, True, TR.ct.BY_KEY[key], got, car, TR.cr.KeyState(), lambda: False, lambda: TR.cr.STANDS, True,
                           rig.clock.boot_ms()).kind


@pytest.mark.parametrize("word", [None, "would_apply"])
def test_a_wish_taken_back_in_the_cloud_leaves_the_agents_file(twin, frozen, tmp_path, word):
    """No delta says that a key was taken back, so while the agent has not finally decided a wish the get goes again."""
    rig = ck_rig(twin, frozen, tmp_path, downlink=True, report=REPORT)
    reported_by_hand(rig, REPORT)
    cloud(rig, {TEMP_L: 21.5})
    rig.start().run(3)
    if word is not None:
        outcome_file(rig, {TEMP_L: (stamp(rig, "desired", TEMP_L), word)})
    assert decide_as_the_agent(rig, TEMP_L, 18.5) == TR.cr.WRITE
    cloud(rig, {TEMP_L: None})
    rig.run(3)
    assert decide_as_the_agent(rig, TEMP_L, 18.5) == TR.cr.WRITE             # nothing told the car yet
    rig.run(twin.limits.WISH_REASK_S)
    assert decide_as_the_agent(rig, TEMP_L, 18.5) == TR.cr.NOTHING
    gets = rig.conn.counters["sent_get"]
    rig.run(600)
    assert rig.conn.counters["sent_get"] == gets                             # no wish stands: no get


def test_the_get_of_an_open_wish_holds_no_document_back_and_its_file_gets_older(twin, frozen, tmp_path):
    rig = ck_rig(twin, frozen, tmp_path, downlink=True, report=REPORT)
    reported_by_hand(rig, REPORT)
    cloud(rig, {TEMP_L: 21.5})
    rig.start().run(3)
    first = desired_doc(rig)
    rig.shadow.now_s += 8 * 86400                                            # the service's clock, eight days on
    rig.run(6000, TC._moving)
    gets, docs = rig.times(TC.CONFIG_GET), rig.times(TC.VSS_UPDATE)
    assert len(gets) == 11 and 599 <= min(b - a for a, b in zip(gets, gets[1:])) <= 602
    assert max(b - a for a, b in zip(docs, docs[1:])) < 61.5                  # every document at its minute
    shadow = [p.t for p in rig.fake.published if p.topic != TC.TELEMETRY_TOPIC]
    assert TC.most_in_a_closed_window(shadow) <= 10
    last = desired_doc(rig)
    assert last["timestamp"] - first["timestamp"] >= 8 * 86400
    got, _why = TR.cr.parse_desired((rig.ddir / "desired.json").read_bytes(), TR.cr.APPLY, BOOT)
    assert TR.cr.decide(TR.cr.APPLY, True, True, TR.ct.BY_KEY[TEMP_L], got, 18.5, TR.cr.KeyState(), lambda: False, lambda: TR.cr.STANDS,
                        True, rig.clock.boot_ms()).outcome == "expired"


def test_an_open_wish_no_answer_confirms_is_taken_from_the_agent_until_one_does(twin, frozen, tmp_path):
    rig = ck_rig(twin, frozen, tmp_path, downlink=True, report=REPORT)
    reported_by_hand(rig, REPORT)
    cloud(rig, {TEMP_L: 21.5})
    rig.start().run(3)
    release = hold_gets(rig)
    age = twin.connector.cockpit.DESIRED_MAX_AGE_S
    assert age == 960 == twin.limits.WISH_REASK_S + 2 * twin.limits.CONFIG_REASK_S          # two answers may be lost
    rig.run(age - 40)
    assert decide_as_the_agent(rig, TEMP_L, 18.5) == TR.cr.DECIDED           # the file stands; its wish is too old by then
    rig.run(60)
    assert decide_as_the_agent(rig, TEMP_L, 18.5) == "missing"
    release()
    rig.run(190)
    assert decide_as_the_agent(rig, TEMP_L, 18.5) == TR.cr.DECIDED


def test_a_stopped_connector_leaves_no_desired_file(twin, frozen, tmp_path):
    rig = ck_rig(twin, frozen, tmp_path, downlink=True, report=REPORT)
    cloud(rig, {TEMP_L: 21.5})
    rig.start().run(3)
    assert desired_doc(rig) is not None
    rig.stop()
    assert desired_doc(rig) is None


def test_the_stop_removes_the_desired_file_before_its_last_publishes(twin, frozen, tmp_path):
    """A publish on a dead link can wait longer than the container is given to stop."""
    rig = ck_rig(twin, frozen, tmp_path, downlink=True, report=REPORT)
    cloud(rig, {TEMP_L: 21.5})
    rig.start().run(30)
    assert desired_doc(rig) is not None
    seen, publish = [], rig.fake.publish
    rig.fake.publish = lambda *a, **k: (seen.append(desired_doc(rig)), publish(*a, **k))[1]
    rig.stop()
    assert seen and all(doc is None for doc in seen)


def test_a_start_refused_for_its_spacing_removes_a_killed_connectors_desired_file(twin, frozen, tmp_path):
    rig = ck_rig(twin, frozen, tmp_path, downlink=True, report=REPORT)
    cloud(rig, {TEMP_L: 21.5})
    rig.start().run(3)
    assert desired_doc(rig) is not None                                      # and it is killed: nothing removes the file
    nxt = TC.Rig(twin, frozen, tmp_path / "next", TC.normal_values(frozen), cockpit_report=rig.rdir, cockpit_desired=rig.ddir)
    nxt.conn.spool_dir = rig.conn.spool_dir
    assert nxt.conn.run() == 4 and desired_doc(rig) is None


def test_a_removal_that_failed_goes_again_until_the_file_is_gone(twin, frozen, tmp_path, monkeypatch):
    rig = ck_rig(twin, frozen, tmp_path, downlink=True, report=REPORT)
    reported_by_hand(rig, REPORT)
    cloud(rig, {TEMP_L: 21.5})
    rig.start().run(3)
    hold_gets(rig)
    real, refused = os.remove, []

    def remove(path, *a, **k):
        if str(path).endswith("desired.json") and len(refused) < 3:
            refused.append(rig.now())
            raise PermissionError(13, "planted")
        real(path, *a, **k)

    monkeypatch.setattr(twin.connector.os, "remove", remove)
    rig.run(twin.connector.cockpit.DESIRED_MAX_AGE_S + 5)
    assert len(refused) == 3 and desired_doc(rig) is None and rig.conn.counters["desired_failed"] == 3
    assert refused[2] - refused[1] >= 0.99                                   # at most one try a second
