"""sdv-cockpit-push (sdv/cpp/cockpitpush): the Orin's loop that keeps the cockpit app's view current.

Everywhere: the channel's words, keys, result codes and expiry times against the app's Kotlin (LiveModel.kt,
LiveReceiver.kt, the manifest). In WSL, against the amd64 binaries of this tree's sources: the refused command lines and
serial files, and the loop itself, one step at a time on the virtual clock, with test_sdv_carstate's fake databroker, a
stand-in adb and a stand-in sdv-app-status that log their argv.

Every value is a design value or a made-up one; nothing is a result. What this does not show: adb, a device, the Orin, a
connection to the cloud (its word is a file the test writes), any timing.
"""
import base64
import json
import os
import re
import signal
import socket
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List

import pytest

import test_sdv_carstate as cs
from test_sdv_carstate import bi, broker, grpc_python  # noqa: F401  (fixtures)
from test_sdv_overspeed import BRANCH, LIMIT, WARNING, Run, Stepper, binaries
from test_sdv_overspeed import TARGET as OVERSPEED

REPO = Path(__file__).resolve().parent.parent
_saved, sys.dont_write_bytecode = sys.dont_write_bytecode, True
sys.path.insert(0, str(REPO / "sdv" / "ota"))
import ota_update  # noqa: E402
sys.dont_write_bytecode = _saved

PKG = REPO / "sdv" / "cpp" / "cockpitpush"
MAIN = REPO / "sdv" / "aaos" / "cockpit-app" / "app" / "src" / "main"
KT = MAIN / "kotlin" / "sdv" / "cockpit"
TARGET = "sdv-cockpit-push"
SERIAL = "emulator-5554"


@pytest.fixture(scope="module")
def cpp(bi):                                                                                                 # noqa: F811
    return binaries(bi, TARGET)


# --- the channel's two ends ------------------------------------------------------------------------------------------------

def test_the_app_takes_what_the_sender_sends():
    src = (PKG / "cockpitpush.cpp").read_text(encoding="utf-8")
    hpp = (PKG / "cockpitpush.hpp").read_text(encoding="utf-8")
    model = (KT / "LiveModel.kt").read_text(encoding="utf-8")
    const = dict(re.findall(r'^    const val ([A-Z_]+) = "?([^"\n]+?)"?$', model, re.M))
    assert 'ACTION = "%s"' % const["ACTION"] in src and const["ACTION"] == "sdv.cockpit.action.LIVE"
    assert 'COMPONENT = "sdv.cockpit/.LiveReceiver"' in src
    assert re.findall(r'"--es", "(\w+)"', src) == [const["OVERSPEED"], const["LIMIT_KMH"], const["CLOUD"], "update", "nonce"]
    assert 'val OVERSPEEDS: List<String> = listOf("on", "off", "no-data")' in model
    assert 'val CLOUDS: List<String> = listOf("up", "down", "no-data")' in model
    assert "LIMIT_MIN_KMH = %s, LIMIT_MAX_KMH = %s" % (const["LIMIT_MIN"], const["LIMIT_MAX"]) in hpp
    assert "TAKEN = 1, REFUSED = 2" in hpp

    def ns(name):
        return int(re.search(r"%s = (\d+);" % name, hpp).group(1)) // 10 ** 6

    def ms(name):
        return int(const[name].rstrip("L").replace("_", ""))
    # one hung adb call blanks nothing: the refresh is due, a pass begins late, reads the databroker three times and hangs
    # to its end, and the next pass still has a second for the send that is taken
    a_pass = ns("STEP_NS") + 3 * ns("CALL_TIMEOUT_NS")
    late = a_pass + ns("LIVE_TIMEOUT_NS") + a_pass + 1000
    assert ns("REFRESH_WARNING_NS") + late <= ms("WARNING_MAX_MS")
    # a hung status call beside it: while it warns only right after a taken send, else at any time
    assert ns("STATUS_TIMEOUT_NS") <= ns("REFRESH_WARNING_NS")
    # sdv-app-status ends its own adb call, and has a second for its start and the two files, before it is ended itself
    core = (PKG.parent / "appstatus" / "appstatus_core.hpp").read_text(encoding="utf-8")
    own = [float(re.search(r"ADB_TIMEOUT_S = ([\d.]+)", t).group(1)) * 1000                # type: ignore[union-attr]
           for t in (core, (REPO / "sdv" / "aaos" / "app_status.py").read_text(encoding="utf-8"))]
    assert own[0] == own[1] and own[0] + 1000 <= ns("STATUS_TIMEOUT_NS")
    assert ns("REFRESH_NS") + ns("STATUS_TIMEOUT_NS") + late <= ms("LINK_MAX_MS")
    # an update's call takes the status's place in a pass, so it is no longer than one
    assert ns("UPDATE_TIMEOUT_NS") <= ns("STATUS_TIMEOUT_NS")
    assert "&& !step_status()) step_update();" in (PKG / "sdv_cockpit_push.cpp").read_text(encoding="utf-8")


def test_the_update_channels_two_ends_and_ota_lites_bounds_are_equal():
    src = (PKG / "cockpitpush.cpp").read_text(encoding="utf-8")
    model = (KT / "UpdateModel.kt").read_text(encoding="utf-8")
    assert 'UPDATE_ACTION = "%s"' % re.findall(r'const val ACTION = "([^"]+)"', model)[0] in src
    assert 'UPDATE_COMPONENT = "sdv.cockpit/.UpdateReceiver"' in src and '"--es", "update", ' in src
    single = re.search(r"val SINGLE: List<String> = listOf\((.*?)\n    \)", model, re.S).group(1)
    lists = re.search(r"val LISTS: List<String> = listOf\((.*?)\)", model).group(1)
    keys = set(re.findall(r'put(?:_int|_all)?\(lines, "(\w+)"', src)) | {"confirm"}
    assert keys == set(re.findall(r'"(\w+)"', single + lists))
    states = re.search(r"val STATES: List<String> = listOf\((.*?)\)", model).group(1)
    assert tuple(re.findall(r'"([\w-]+)"', states)) == ota_update.STATES
    schema = json.loads((REPO / "sdv" / "ota" / "release.schema.json").read_text(encoding="utf-8"))
    kinds = re.search(r"val KINDS: List<String> = listOf\((.*?)\)", model).group(1)
    assert re.findall(r'"(\w+)"', kinds) == schema["$defs"]["information"]["properties"]["kind"]["enum"]
    answers = re.search(r"enum class Answer\(val word: String\) \{(.*?)\}", model).group(1)
    assert tuple(re.findall(r'"(\w+)"', answers)) == ("none",) + ota_update.ANSWERS
    assert "UPDATE_MAX_BYTES = %d;" % ota_update.UPDATE_MAX_BYTES in (PKG / "cockpitpush.hpp").read_text(encoding="utf-8")
    assert int(re.search(r"MAX_CHARS = ([\d_]+)", model).group(1).replace("_", "")) >= ota_update.UPDATE_MAX_BYTES * 4 / 3


def test_the_receiver_is_not_exported_and_reads_only_the_three_keys():
    android = "{http://schemas.android.com/apk/res/android}"
    receivers = {r.get(android + "name"): r for r in ET.parse(str(MAIN / "AndroidManifest.xml")).getroot().iter("receiver")}
    r = receivers[".LiveReceiver"]
    assert r.attrib == {android + "name": ".LiveReceiver", android + "exported": "false"} and not list(r)
    src = (KT / "LiveReceiver.kt").read_text(encoding="utf-8")
    assert "if (intent.action != LiveChannel.ACTION) return" in src and "for (k in LiveChannel.KEYS)" in src
    assert re.findall(r"extras\.(\w+)\(([^)]*)\)", src) == [("containsKey", "k"), ("getString", "k")]
    assert src.index("LiveStore.keep(") < src.index("resultCode = StatusChannel.TAKEN")


def test_the_cloud_file_is_the_connectors_and_outlives_a_few_of_its_writes():
    hpp = (PKG / "cockpitpush.hpp").read_text(encoding="utf-8")
    conn = (REPO / "sdv" / "connector" / "connector.py").read_text(encoding="utf-8")
    limits = (REPO / "sdv" / "connector" / "limits.py").read_text(encoding="utf-8")
    every = float(re.search(r"^LINK_EVERY_S = ([\d.]+)", conn, re.M).group(1))                                # type: ignore[union-attr]
    connect = float(re.search(r"^CONNECT_WAIT_S = ([\d.]+)", limits, re.M).group(1))                          # type: ignore[union-attr]
    assert int(re.search(r"LINK_MAX_AGE_NS = (\d+);", hpp).group(1)) / 1e9 >= 2 * (every + connect)            # type: ignore[union-attr]


# --- the refused starts ------------------------------------------------------------------------------------------------------

STUB = """#!/bin/sh
printf '%s\\n' "$*" >> "$0.log"
[ -e "$0.hang" ] && rm "$0.hang" && exec sleep 60
case "$*" in *action.UPDATE*)
    [ -e "$0.during" ] && mv "$0.during" "$(dirname "$0")/update.json"
    exec sed "s/@NONCE@/${*##* nonce }/" "$0.update" ;;
esac
cat "$0.out"
exit "$(cat "$0.rc")"
"""


class Stub:
    """A program that logs its argv and answers what the test wrote."""

    def __init__(self, path, out="", rc=0):
        self.path = path
        path.write_text(STUB, encoding="utf-8")
        path.chmod(0o755)
        self.answer(out, rc)

    def answer(self, out, rc=0):
        Path(str(self.path) + ".out").write_text(out, encoding="utf-8")
        Path(str(self.path) + ".rc").write_text("%d\n" % rc, encoding="utf-8")

    def hang_once(self):
        """The next call never ends by itself, as adb does while its far end is gone."""
        Path(str(self.path) + ".hang").write_text("", encoding="utf-8")

    def calls(self):
        log = Path(str(self.path) + ".log")
        got = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
        log.unlink(missing_ok=True)
        return got


def done(code):
    return "Broadcasting: Intent { }\nBroadcast completed: result=%d\n" % code


@pytest.fixture
def world(tmp_path):
    d = {"serial": tmp_path / "serial", "adb": Stub(tmp_path / "adb", done(1)), "app": Stub(tmp_path / "app-status"),
         "status": tmp_path / "status.json", "report": tmp_path / "report.json"}
    d["serial"].write_text(SERIAL + "\n", encoding="utf-8")
    d["serial"].chmod(0o600)
    return d


def argv_of(cpp, world, target, variant="real", **over):
    args = {"--serial-file": world["serial"], "--adb": world["adb"].path, "--app-status": world["app"].path,
            "--status": world["status"], "--report": world["report"], "--databroker": target}
    args.update(over)
    return [str(cpp[variant]), "run"] + [str(x) for k, v in args.items() if v is not None for x in (k, v)]


@pytest.mark.parametrize("over, rc", [
    ({"--adb": "adb"}, 2), ({"--serial-file": None}, 2), ({"--app-status": None}, 2), ({"--status": "status.json"}, 2),
    ({"--cloud": "x"}, 2), ({"--update": "/x"}, 2), ({"--answer": "/x"}, 2), ({"--update": "/x", "--answer": "y"}, 2),
    ({"--databroker": "192.0.2.1:55555"}, 2), ({"--databroker": "localhost:55555"}, 2), ({"--other": "/x"}, 2),
    ({"--adb": "/nonexistent"}, 1), ({"--app-status": "/nonexistent"}, 1), ({"--serial-file": "/nonexistent"}, 1),
])
def test_a_bad_command_line_starts_nothing(cpp, world, over, rc):
    r = subprocess.run(argv_of(cpp, world, "127.0.0.1:1", **over), capture_output=True, text=True, timeout=60, env=cs.ENV)
    assert r.returncode == rc and r.stdout == "" and "192.0.2.1" not in r.stderr, r
    assert world["adb"].calls() == [] and world["app"].calls() == []


@pytest.mark.parametrize("body, mode", [(SERIAL, 0o640), ("two words", 0o600), ("", 0o600), (SERIAL + "\nx", 0o600),
                                        ("x;reboot", 0o600)])
def test_a_serial_file_off_its_rules_is_refused_and_not_shown(cpp, world, body, mode):
    world["serial"].write_text(body, encoding="utf-8")
    world["serial"].chmod(mode)
    r = subprocess.run(argv_of(cpp, world, "127.0.0.1:1"), capture_output=True, text=True, timeout=60, env=cs.ENV)
    assert r.returncode == 1 and "the serial file" in r.stderr and (not body or body not in r.stderr), r


# --- the loop ----------------------------------------------------------------------------------------------------------------

class PushStepper(Stepper):
    STEP_NS = 500 * cs.MS


class Push:
    def __init__(self, cpp, broker, world, tmp_path):                                                       # noqa: F811
        self.b, self.w = broker, world
        self.sim = PushStepper(argv_of(cpp, world, broker.target, "test"), broker, {}, tmp_path)

    def warn(self, on, limit=50, age_ms=0, state="running"):
        stamp = self.sim.next_wall() - age_ms * cs.MS
        self.b.set(WARNING, on, stamp, kind="bool")
        self.b.set(LIMIT, limit, stamp, kind="uint32")
        self.b.set(BRANCH + ".State", state, stamp, kind="string")

    def live(self):
        """The live broadcasts since the last call, as (overspeed, limit, cloud)."""
        out = []
        for line in self.w["adb"].calls():
            m = re.fullmatch(r"-s %s shell am broadcast -a sdv\.cockpit\.action\.LIVE -n sdv\.cockpit/\.LiveReceiver "
                             r"--include-stopped-packages --es overspeed (\S+)(?: --es limit_kmh (\d+))? --es cloud (\S+)" % SERIAL, line)
            assert m, line
            out.append(m.groups())
        return out

    def step(self, n=1, on=None):
        for _ in range(n):
            if on is not None:
                self.warn(on)
            self.sim.step()
        return self.live()


@pytest.fixture
def push(cpp, broker, world, tmp_path):                                                                      # noqa: F811
    p = Push(cpp, broker, world, tmp_path)
    yield p
    if p.sim.proc is not None and p.sim.proc.poll() is None:
        p.sim.kill()


def test_a_change_is_sent_at_once_and_the_same_again_before_the_app_forgets_it(push):
    push.warn(False)
    push.sim.start()
    assert [r[:2] for r in push.live()] == [("off", "50")]
    assert push.step(19, on=False) == []                            # 9.5 s
    assert [r[:2] for r in push.step(1, on=False)] == [("off", "50")]
    assert [r[:2] for r in push.step(1, on=True)] == [("on", "50")]
    assert push.step(9, on=True) == []
    assert [r[:2] for r in push.step(1, on=True)] == [("on", "50")]  # 5 s while it warns
    assert push.step(6) == []                                       # the app's values stand still for 3 s: still taken
    assert [r[:2] for r in push.step(1)] == [("no-data", None)]
    push.b.down(True)
    assert push.step(3) == []


def test_a_limit_off_its_range_or_a_missing_value_is_no_data(push):
    push.warn(True, limit=251)
    push.sim.start()
    assert [r[:2] for r in push.live()] == [("no-data", None)]
    push.warn(True, limit=30)
    push.sim.step()
    assert [r[:2] for r in push.live()] == [("on", "30")]
    push.b.unset(LIMIT)
    push.sim.step()
    assert [r[:2] for r in push.live()] == [("no-data", None)]


@pytest.mark.parametrize("state", ["degraded", "starting", "stopping", "", None])
def test_a_warning_of_an_app_that_is_not_running_is_no_data(push, state):
    push.warn(False)
    push.sim.start()
    assert [r[:2] for r in push.live()] == [("off", "50")]
    push.warn(False, state=state or "")
    if state is None:
        push.b.unset(BRANCH + ".State")
    push.sim.step()
    assert [r[:2] for r in push.live()] == [("no-data", None)]


def test_a_speed_that_goes_away_reaches_the_app_as_no_data_never_as_off(bi, push, tmp_path):                  # noqa: F811
    """The two programs on one databroker: what overspeed-warning publishes is what the push reads."""
    kinds = {"IsWarning": "bool", "LimitKmh": "uint32", "State": "string"}
    app = Run(binaries(bi, OVERSPEED), push.b, tmp_path)

    def both(kmh, n):
        """n steps of the push, five of the app in each, and what the push sent."""
        for _ in range(n):
            for _ in range(5):
                if kmh is None:
                    push.b.unset("Vehicle.Speed")
                else:
                    app.speed(kmh)
                hand_on(app.sim.step())
            push.sim.step()
        return [r[:2] for r in push.live()]

    def hand_on(published):
        for r in published:
            kind = kinds.get(r["path"].rsplit(".", 1)[1])
            if kind:
                push.b.set(r["path"], r["value"], app.sim.wall, kind=kind)
    try:
        app.speed(80.0)
        app.sim.start()
        hand_on(push.b.new())
        push.sim.start()
        push.live()
        assert both(80.0, 3)[-1] == ("on", "50")
        assert both(None, 1) == [("no-data", None)]
        assert set(both(None, 30)) == {("no-data", None)}
        assert both(40.0, 1) == [("off", "50")]
    finally:
        if app.sim.proc is not None and app.sim.proc.poll() is None:
            app.sim.kill()


def test_one_hung_adb_call_is_ended_and_the_warning_sent_again_in_the_next_pass(push):
    """The stand-in adb hangs on the host's clock, so the pass is held to the sender's own bound, not to a figure."""
    push.warn(True)
    push.sim.start()
    assert [r[:2] for r in push.live()] == [("on", "50")]
    assert push.step(9, on=True) == []
    push.w["adb"].hang_once()
    assert [r[:2] for r in push.step(1, on=True)] == [("on", "50")]      # the refresh, which hangs
    assert [r[:2] for r in push.step(1, on=True)] == [("on", "50")]      # and again at once, not after RETRY_NS
    assert push.step(9, on=True) == []
    assert [e["event"] for e in push.sim.events if e["event"].startswith("live")] == ["live-sent", "live-failed", "live-sent"]


def test_while_it_warns_the_status_goes_only_right_after_a_taken_send(push):
    push.warn(True)
    push.sim.start()
    push.live()
    push.w["app"].calls()
    push.w["report"].write_text('{"cockpit_link": "up"}', encoding="utf-8")
    push.step(9, on=True)
    assert push.w["app"].calls() == []
    assert len(push.step(1, on=True)) == 1 and len(push.w["app"].calls()) == 1


def test_a_failed_send_waits_and_then_sends_the_status_again_too(push):
    push.w["status"].write_text("{}", encoding="utf-8")
    push.warn(False)
    push.sim.start()
    assert len(push.live()) == 1 and len(push.w["app"].calls()) == 1
    for out, rc in ((done(0), 0), ("error: closed\n", 1)):
        push.w["adb"].answer(out, rc)
        assert len(push.step(1, on=True)) == 1                       # a change
        assert len(push.step(1, on=False)) == 1                      # the first failure is tried again at once
        assert push.step(19, on=False) == []                         # the second in a row: not within 10 s
        push.w["adb"].answer(done(1))
        assert [r[:2] for r in push.step(1, on=False)] == [("off", "50")]
        assert len(push.w["app"].calls()) == 1                       # the Pi 5 may have booted: the status again
    assert [e["why"] for e in push.sim.named("live-failed")] == ["no receiver", "adb"]


def test_the_status_is_sent_when_a_file_changes_and_a_refused_one_waits_for_a_change(push):
    app = push.w["app"]
    push.warn(False)
    push.sim.start()
    push.step(4, on=False)
    assert len(app.calls()) == 1                                     # no file is there: the application is not known, once
    push.w["report"].write_text('{"cockpit_link": "up"}', encoding="utf-8")
    push.step(4, on=False)
    assert app.calls() == ["--serial %s --adb %s --status %s --app-state %s --report %s"
                           % (SERIAL, push.w["adb"].path, push.w["status"], push.w["status"].parent / "app-state.json", push.w["report"])]
    app.answer("", 2)
    push.w["status"].write_text("bad", encoding="utf-8")
    push.step(30, on=False)
    assert len(app.calls()) == 1
    app.answer("", 1)
    push.w["status"].write_text("other", encoding="utf-8")
    push.step(20, on=False)
    assert len(app.calls()) == 1                                     # any other failure: again after 10 s
    push.step(1, on=False)
    assert len(app.calls()) == 1
    assert push.sim.stop(signal.SIGTERM) == 0
    text = json.dumps(push.sim.events) + push.sim.stderr()
    assert SERIAL not in text and push.sim.events[-1]["event"] == "stop"


def _say(push, state, age_s=0.0):
    """ota-lite's app-state.json, written at the loop's time less `age_s`."""
    p = push.w["status"].parent / "app-state.json"
    p.write_text(json.dumps({"name": "sdv-scenario-app", "state": state}), encoding="utf-8")
    t = push.sim.next_wall() - int(age_s * 1e9)
    os.utime(p, ns=(t, t))


@pytest.mark.parametrize("word", ["missing", "missing-until-parked"])
def test_a_missing_app_is_told_at_the_next_step_and_while_it_warns_at_its_next_send(push, word):
    app = push.w["app"]
    push.warn(False)
    push.sim.start()
    app.calls()                                                      # no file at the start: not known
    _say(push, "running")
    push.step(1, on=False)
    assert len(app.calls()) == 1
    _say(push, word)
    push.step(1, on=False)
    assert len(app.calls()) == 1                                     # half a second
    _say(push, "running")
    push.step(1, on=True)
    push.step(1, on=True)
    app.calls()
    _say(push, word)
    push.step(10, on=True)
    assert len(app.calls()) == 1


def test_a_running_app_is_sent_once_while_it_is_looked_at_and_again_after_a_silence(push):
    """Each look sets the file's time and nothing is sent of it. Past 60 s it is not known, which is sent, and so is the next look."""
    app = push.w["app"]
    push.w["status"].write_text("{}", encoding="utf-8")
    push.warn(False)
    push.sim.start()
    for _ in range(10):
        _say(push, "running")
        push.step(20, on=False)
    assert len(app.calls()) == 2                                     # the status at the start, then the app's first word
    _say(push, "running", age_s=59)
    push.step(1, on=False)
    _say(push, "running")
    push.step(1, on=False)
    assert app.calls() == []                                         # 59 s: known the whole time
    _say(push, "running", age_s=59)
    push.step(4, on=False)
    assert len(app.calls()) == 1                                     # it went old: not known
    _say(push, "running")
    push.step(1, on=False)
    assert len(app.calls()) == 1


def test_a_promise_to_come_back_is_sent_again_once_nobody_looks_any_more(push):
    push.warn(False)
    push.sim.start()
    push.w["app"].calls()
    _say(push, "missing-until-parked", age_s=59)
    push.step(1, on=False)
    assert len(push.w["app"].calls()) == 1
    push.step(4, on=False)
    assert len(push.w["app"].calls()) == 1                           # past 60 s: not known
    push.step(200, on=False)
    assert push.w["app"].calls() == []


def _refused(push, age_s=0.0):
    """The agent's refused.json beside its report, its time set `age_s` before the loop's."""
    p = push.w["report"].parent / "refused.json"
    p.write_text('{"version":1,"key":"0x11400600","reason":"not_standing"}', encoding="utf-8")
    t = push.sim.next_wall() - int(age_s * 1e9)
    os.utime(p, ns=(t, t))
    return p


def test_a_refused_wish_is_sent_once_and_again_when_it_goes_or_grows_old(push):
    app = push.w["app"]
    push.warn(False)
    push.sim.start()
    app.calls()
    for _ in range(3):                                               # the agent sets the time at each poll
        _refused(push)
        push.step(10, on=False)
    assert len(app.calls()) == 1
    _refused(push).unlink()
    push.step(10, on=False)
    assert len(app.calls()) == 1
    _refused(push, age_s=59)
    push.step(1, on=False)
    assert len(app.calls()) == 1
    push.step(10, on=False)                                          # past 60 s: its agent is gone
    assert len(app.calls()) == 1


def test_the_same_refusal_again_is_sent_again(push):
    """The agent's file then differs by its last newline (test_sdv_cockpit_rule.py), and the app counts its time from the new arrival."""
    app = push.w["app"]
    push.warn(False)
    push.sim.start()
    app.calls()
    for again in (b"", b"\n", b""):
        p = _refused(push)
        t = p.stat().st_mtime_ns
        p.write_bytes(p.read_bytes() + again)
        os.utime(p, ns=(t, t))
        push.step(4, on=False)
        assert len(app.calls()) == 1


def test_a_refused_wish_from_ahead_of_the_clock_is_an_old_one_and_an_app_state_is_not(push):
    """The clock was set back and the agent is dead: the file would stay young for as long."""
    app = push.w["app"]
    push.warn(False)
    push.sim.start()
    app.calls()
    _refused(push)
    push.step(1, on=False)
    assert len(app.calls()) == 1
    _refused(push, age_s=-3600)
    push.step(1, on=False)
    assert len(app.calls()) == 1                                     # sent again: sdv-app-status leaves the wish out
    push.step(10, on=False)
    assert app.calls() == []
    _say(push, "running")
    push.step(1, on=False)
    assert len(app.calls()) == 1
    _say(push, "running", age_s=-3600)
    push.step(1, on=False)
    assert app.calls() == []


def test_a_missing_app_is_told_at_any_age(push):
    push.warn(False)
    push.sim.start()
    push.w["app"].calls()
    _say(push, "missing", age_s=86400)
    push.step(1, on=False)
    assert len(push.w["app"].calls()) == 1
    push.step(200, on=False)
    assert push.w["app"].calls() == []


class Cloud:
    """The push with the connector's file, its time set by the loop's clock."""

    def __init__(self, cpp, broker, world, tmp_path):                                                        # noqa: F811
        self.file = tmp_path / "cloud-link.json"
        self.p = Push.__new__(Push)
        self.p.b, self.p.w = broker, world
        self.p.sim = PushStepper(argv_of(cpp, world, broker.target, "test", **{"--cloud": self.file}), broker, {}, tmp_path)

    def says(self, text, age_s=0.0):
        self.file.write_text(text, encoding="utf-8")
        t = self.p.sim.next_wall() - int(age_s * 1e9)
        os.utime(self.file, ns=(t, t))

    def words(self, n=1):
        return [r[2] for r in self.p.step(n, on=False)]


@pytest.fixture
def cloud(cpp, broker, world, tmp_path):                                                                     # noqa: F811
    c = Cloud(cpp, broker, world, tmp_path)
    c.p.warn(False)
    yield c
    if c.p.sim.proc is not None and c.p.sim.proc.poll() is None:
        c.p.sim.kill()


UP, DOWN = '{"version":1,"up":true}', '{"version":1,"up":false}'


def test_the_cloud_word_is_the_connectors_and_an_old_one_is_not_known(cloud):
    cloud.p.sim.start()
    assert [r[2] for r in cloud.p.live()] == ["no-data"]                # no connector ever ran
    cloud.says(UP)
    assert cloud.words() == ["up"]
    cloud.says(DOWN)
    assert cloud.words() == ["down"]
    cloud.says(UP, age_s=29)
    assert cloud.words() == ["up"]
    assert cloud.words(6) == ["no-data"]                                # past 30 s: killed, or it hangs
    cloud.says(UP, age_s=-3600)
    assert cloud.words() == []                                          # the clock was set back: still not known
    cloud.says(DOWN)
    assert cloud.words() == ["down"]
    cloud.file.unlink()
    assert cloud.words() == ["no-data"]                                 # it stopped


@pytest.mark.parametrize("text", ["", "{}", "[]", '{"up":true}', '{"version":2,"up":true}', '{"version":1,"up":1}', '{"version":1,"up":"true"}',
                                  '{"version":1,"up":true,"more":1}', UP + " " * 300])
def test_a_cloud_file_of_another_form_says_nothing(cloud, text):
    cloud.says(DOWN)
    cloud.p.sim.start()
    assert [r[2] for r in cloud.p.live()] == ["down"]
    cloud.says(text)
    assert cloud.words() == ["no-data"]


def test_a_connection_of_another_program_to_the_brokers_port_is_no_cloud_link(cloud):
    """The word came from the kernel's table once: a listener of one's own on that port was enough."""
    with socket.socket() as s:
        try:
            s.bind(("127.0.0.1", 8883))
        except OSError:
            cs.skip_or_fail("port 8883 is taken on this host")
        s.listen(1)
        with socket.create_connection(("127.0.0.1", 8883)):
            cloud.says(DOWN)
            cloud.p.sim.start()
            assert [r[2] for r in cloud.p.live()] == ["down"]


def test_without_the_file_named_the_cloud_is_not_known(push):
    push.warn(False)
    push.sim.start()
    assert [r[2] for r in push.live()] == ["no-data"]


# --- the update ----------------------------------------------------------------------------------------------------------------

DIGEST = "sha256:" + "ab" * 32
UPDATE: Dict[str, Any] = {"version": 1, "state": "offered", "step": None, "ask": 7, "statement": DIGEST, "image_id": "sha256:" + "cd" * 32,
          "app": "hard-brake-hazard", "app_version": "2.1.0", "confirm": True,
          "information": {"purpose": "Why; $(reboot) \"it\"", "kind": "safety", "changes": ["One", "Two"], "duration_min": 2,
                          "unavailable": ["The lamp"], "instructions": ["Park"], "function": "Hazard lights"}}
LINES = ("state=offered\nask=7\nstatement=%s\napp=hard-brake-hazard\nversion=2.1.0\nconfirm=yes\nkind=safety\n"
         "purpose=Why; $(reboot) \"it\"\nchange=One\nchange=Two\nminutes=2\nunavailable=The lamp\ninstruction=Park\n"
         "function=Hazard lights\n" % DIGEST)


class Offer:
    """The push with an update file, and a stand-in app whose answer is the completion line's data for every broadcast."""

    def __init__(self, cpp, broker, world, tmp_path):                                                        # noqa: F811
        self.w, self.file, self.answer = world, tmp_path / "update.json", tmp_path / "update-answer.json"
        self.nonces: List[str] = []
        world["--update"], world["--answer"] = self.file, self.answer
        self.p = Push.__new__(Push)
        self.p.b, self.p.w = broker, world
        self.p.sim = PushStepper(argv_of(cpp, world, broker.target, "test", **{"--update": self.file, "--answer": self.answer}),
                                 broker, {}, tmp_path)

    def put(self, **over):
        self.file.write_bytes(ota_update.dump(dict(UPDATE, **over)))

    def result(self, text):
        Path(str(self.w["adb"].path) + ".update").write_text(text, encoding="utf-8")

    def say(self, word, ask=7, statement=DIGEST, nonce="@NONCE@ "):
        """What the app answers from now on; the stand-in adb puts each call's own nonce in."""
        self.result('Broadcast completed: result=1, data="%d %s %s%s"\n' % (ask, statement, nonce, word))

    def step(self, n=1, on=False):
        """The update broadcasts of n steps, each as its decoded lines."""
        got = []
        for _ in range(n):
            self.p.warn(on)
            if self.p.sim.proc is None:
                self.p.sim.start()
            else:
                self.p.sim.step()
            for line in self.w["adb"].calls():
                if "action.UPDATE" in line:
                    m = re.fullmatch(r"-s %s shell am broadcast -a sdv\.cockpit\.action\.UPDATE -n sdv\.cockpit/\.UpdateReceiver "
                                     r"--include-stopped-packages --es update ([A-Za-z0-9_-]+) --es nonce ([0-9a-f]{32})" % SERIAL, line)
                    assert m and m.group(2) not in self.nonces, line        # a fresh one for each call
                    self.nonces.append(m.group(2))
                    got.append(base64.urlsafe_b64decode(m.group(1) + "=" * (-len(m.group(1)) % 4)).decode("ascii"))
        return got


@pytest.fixture
def offer(cpp, broker, world, tmp_path):                                                                     # noqa: F811
    o = Offer(cpp, broker, world, tmp_path)
    yield o
    if o.p.sim.proc is not None and o.p.sim.proc.poll() is None:
        o.p.sim.kill()


def test_an_offer_reaches_the_app_and_the_users_word_reaches_ota_lite(offer):
    offer.put()
    offer.say("none")
    assert offer.step() == [] and offer.step() == [LINES]               # the first pass went to the app's state
    assert offer.step(3) == [] and offer.step() == [LINES]              # asked again after 2 s, while nothing is said
    assert not offer.answer.exists()
    offer.say("shown")
    assert offer.step(4) == [LINES]
    assert ota_update.read_answer(offer.answer.parent, DIGEST, 7) == "shown"
    offer.say("yes")
    assert offer.step(4) == [LINES]                                     # seen is not a yes: still asked
    assert ota_update.read_answer(offer.answer.parent, DIGEST, 7) == "yes"
    assert offer.step(12) == []                                         # answered: never asked again
    offer.put(state="running")
    assert offer.step(8) == [LINES.replace("offered", "running")]       # one word per change
    offer.file.unlink()
    assert offer.step(8) == ["state=none\n"]
    assert [e["event"] for e in offer.p.sim.events if e["event"].startswith(("update", "answer"))] == [
        "update-sent", "answer", "answer", "update-sent", "update-sent"]


def test_an_offer_that_wants_no_yes_ends_with_being_shown(offer):
    offer.put(confirm=False)
    offer.say("shown")
    assert len(offer.step(8)) == 2 and ota_update.read_answer(offer.answer.parent, DIGEST, 7) == "shown"


def said(offer):
    return [(e["event"], e.get("answer")) for e in offer.p.sim.events if e["event"].startswith("answer")]


def test_the_call_that_puts_a_question_brings_no_answer(offer):
    offer.put()
    offer.say("yes")
    assert len(offer.step(4)) == 1 and not offer.answer.exists()        # nobody can have read it yet
    assert len(offer.step(4)) == 1 and said(offer) == [("answer", "yes")]
    got = next(e for e in offer.p.sim.events if e["event"] == "answer")
    assert got["ask"] == "7" and abs(int(got["wall_s"]) - offer.p.sim.wall / 1e9) <= 4


@pytest.mark.parametrize("nonce", ["", "0" * 32 + " "], ids=["none", "another call's"])
def test_an_answer_without_this_calls_nonce_is_not_taken_and_is_said_once(offer, nonce):
    offer.put()
    offer.say("yes", nonce=nonce)
    assert len(offer.step(12)) == 3 and not offer.answer.exists() and said(offer) == [("answer-refused", None)]
    offer.say("none")                                                   # the app was renewed, and nothing is answered yet
    offer.step(4)
    offer.say("no")
    assert len(offer.step(4)) == 1 and said(offer)[1:] == [("answer-heard", None), ("answer", "no")]


def test_an_older_apps_answers_are_said_again_while_the_question_is_open(offer):
    """vehicle.py reads the end of the log, and the live record writes a line there every ten seconds."""
    offer.put()
    offer.say("yes", nonce="")
    offer.step(1190)                                                    # 595 s
    assert said(offer) == [("answer-refused", None)]
    offer.step(20)
    assert said(offer) == [("answer-refused", None)] * 2


def test_an_answer_to_a_question_that_went_meanwhile_is_not_taken(offer):
    offer.put()
    offer.say("yes")
    offer.step(4)
    offer.put(ask=8)
    Path(str(offer.w["adb"].path) + ".during").write_bytes(offer.file.read_bytes())
    offer.put()                                                         # the next call asks 7, and meanwhile 8 is asked
    assert offer.step(4) == [LINES, LINES.replace("ask=7", "ask=8")] and not offer.answer.exists()


def test_a_second_answer_to_one_question_is_not_taken(offer):
    offer.put()
    offer.say("yes")
    offer.step(8)
    offer.say("no")
    offer.w["adb"].answer("error: closed\n", 1)                         # the Pi 5 went and came back: the update goes to it again
    offer.step(2, on=True)
    offer.w["adb"].answer(done(1))
    assert LINES in offer.step(40, on=False)
    assert ota_update.read_answer(offer.answer.parent, DIGEST, 7) == "yes" and said(offer) == [("answer", "yes")]
    offer.put(ask=8)
    offer.say("no", ask=8)
    offer.step(8)
    assert ota_update.read_answer(offer.answer.parent, DIGEST, 8) == "no"


@pytest.mark.parametrize("word, over", [("yes", {"ask": 6}), ("yes", {"statement": "sha256:" + "ef" * 32}), ("maybe", {}), ("yes no", {})])
def test_an_answer_to_another_offer_or_of_another_form_is_not_written(offer, word, over):
    offer.put()
    offer.say(word, **over)
    assert len(offer.step(8)) == 2 and not offer.answer.exists()


@pytest.mark.parametrize("over", [{"version": 2}, {"state": 1}, {"ask": "7"}, {"confirm": None}, {"information": None}, {"app": "a\nstate=applied"},
                                  {"information": dict(UPDATE["information"], purpose="\u00fc")},
                                  {"information": dict(UPDATE["information"], function="x" * 41)},
                                  {"information": dict(UPDATE["information"], changes=["x"] * 5)}])
def test_an_update_file_off_its_form_is_not_sent(offer, over):
    offer.put(**over)
    assert offer.step(8) == [] and [e["by"] for e in offer.p.sim.events if e["event"] == "update-refused"] == ["form"]


def test_an_app_that_refuses_or_has_no_receiver_is_not_asked_every_two_seconds(offer):
    offer.put()
    offer.result(done(2))
    assert len(offer.step(12)) == 1                                     # refused: again when the file changes
    offer.put(ask=8)
    offer.result(done(0))
    assert len(offer.step(20)) == 1 and len(offer.step(2)) == 1         # an app without the receiver: again after 10 s
    assert not offer.answer.exists()


def test_while_it_warns_an_update_goes_only_right_after_a_taken_send(offer):
    offer.say("none")
    offer.step(on=True)
    offer.put()
    assert offer.step(9, on=True) == [] and offer.step(1, on=True) == [LINES]
