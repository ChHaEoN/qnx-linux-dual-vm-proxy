"""The boards' record of their own faults (sdv/cpp/faultlog): sdv-fault-log writes and reads it, sdv-fault-watch sees the Orin's faults.

The programs are built here with the machine's own compiler and run on a directory of the test; Docker is a stand-in.

Does not show: a loss of power on a board's own storage (the test cuts the file instead), the QNX host's build, Docker, or any timing.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import zlib
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import pytest

REPO = Path(__file__).resolve().parents[1]
CPP = REPO / "sdv" / "cpp"
SRC = CPP / "faultlog"
CXX = shutil.which("g++") or shutil.which("clang++")
pytestmark = pytest.mark.skipif(sys.platform != "linux" or CXX is None, reason="the fault record's programs are built and run on Linux")
FILE_MAX, HOLD_MS = 128 * 1024, 600 * 1000
KEYS = ["v", "seq", "t", "up", "boot", "board", "part", "code", "kind", "n", "crc"]


@pytest.fixture(scope="module")
def programs(tmp_path_factory: Any) -> Dict[str, str]:
    out = tmp_path_factory.mktemp("faultlog")
    flags = ["-std=c++17", "-O2", "-Wall", "-Wextra", "-Werror", "-I", str(CPP / "lib" / "include"), "-I", str(SRC), '-DSDVCPP_SOURCES="here"']
    common = [str(SRC / "record.cpp"), str(SRC / "lines.cpp")]
    for name, more in (("log", []), ("watch", [str(CPP / "lib" / "clock_real.cpp")])):
        subprocess.run([str(CXX), *flags, str(SRC / ("sdv_fault_%s.cpp" % name)), *common, *more, "-o", str(out / name)], check=True, timeout=300)
    return {name: str(out / name) for name in ("log", "watch")}


class Log:
    def __init__(self, program: str, directory: Path) -> None:
        self.program, self.dir = program, directory
        directory.mkdir(exist_ok=True)

    def run(self, *words: str, stdin: str = "") -> "subprocess.CompletedProcess[str]":
        return subprocess.run([self.program, words[0], "--dir", str(self.dir), *words[1:]], input=stdin, capture_output=True, text=True, timeout=60)

    def add(self, code: str, part: str = "connector", board: str = "orin", *more: str) -> int:
        return self.run("add", "--board", board, "--part", part, "--code", code, *more).returncode

    def records(self) -> List[Dict[str, Any]]:
        got = self.run("show", "--raw")
        assert got.returncode == 0, got.stderr
        return [checked(line) for line in got.stdout.splitlines()]

    def show(self) -> str:
        return self.run("show").stdout


@pytest.fixture()
def log(programs: Dict[str, str], tmp_path: Path) -> Log:
    return Log(programs["log"], tmp_path / "record")


def checked(line: str) -> Dict[str, Any]:
    """The form, read by another program than the one that wrote it."""
    rec = json.loads(line)
    body, crc = line[:line.index(',"crc":')], rec["crc"]
    assert list(rec) == KEYS and rec["v"] == 1 and crc == "%08x" % zlib.crc32(body.encode("ascii"))
    return dict(rec)


def made(seq: int, code: str, boot: str = "0a0b0c0d", up: int = 5000, t: int = 1800000000000, part: str = "connector", board: str = "orin",
         kind: str = "fault", n: int = 1) -> str:
    body = ('{"v":1,"seq":%d,"t":%d,"up":%d,"boot":"%s","board":"%s","part":"%s","code":"%s","kind":"%s","n":%d'
            % (seq, t, up, boot, board, part, code, kind, n))
    return body + ',"crc":"%08x"}\n' % zlib.crc32(body.encode("ascii"))


def test_a_record_holds_the_time_the_start_the_part_and_the_cause(log: Log) -> None:
    before = time.time() * 1000
    assert log.add("ended") == 0 and log.add("release-refused", "ota-lite", "orin", "--kind", "security", "--times", "3") == 0
    first, second = log.records()
    assert before - 1 <= first["t"] <= time.time() * 1000 and first["up"] > 0
    assert first["boot"] == Path("/proc/sys/kernel/random/boot_id").read_text()[:8] == second["boot"]
    assert (first["seq"], first["board"], first["part"], first["code"], first["kind"], first["n"]) == (1, "orin", "connector", "ended", "fault", 1)
    assert (second["seq"], second["part"], second["kind"], second["n"]) == (2, "ota-lite", "security", 3)


def test_after_a_loss_of_power_at_any_byte_the_records_before_are_there_and_the_next_one_too(log: Log) -> None:
    file = log.dir / "faults.jsonl"
    whole = made(1, "one") + made(2, "two") + made(3, "three")
    start = len(made(1, "one") + made(2, "two"))
    for cut in range(start, len(whole)):
        file.write_text(whole[:cut], encoding="ascii")
        (log.dir / "held").unlink(missing_ok=True)
        assert log.add("after") == 0
        got = [(r["seq"], r["code"]) for r in log.records()]
        three = cut == len(whole) - 1                        # only the line's end is missing
        assert got == [(1, "one"), (2, "two")] + ([(3, "three"), (4, "after")] if three else [(3, "after")]), cut
        torn = "torn or altered" in log.show()
        assert torn is (not three and cut > start), cut


def test_an_altered_line_is_passed_over_and_said(log: Log) -> None:
    altered = made(2, "two").replace("two", "too")
    (log.dir / "faults.jsonl").write_text(made(1, "one") + altered + "\x00\x00\x00\n" + made(3, "three"), encoding="ascii")
    assert [r["code"] for r in log.records()] == ["one", "three"] and "2 lines are torn or altered" in log.show()


def test_the_faults_of_the_run_before_are_shown_with_their_times(log: Log) -> None:
    (log.dir / "faults.jsonl").write_text(made(1, "early", up=2000, t=0) + made(2, "ended", up=62000, t=1800000000000), encoding="ascii")
    assert log.add("ended") == 0
    early, late, now = log.show().splitlines()
    assert early.startswith("about 2027-01-15 07:59:00Z") and "2 s after the start, start 0a0b0c0d" in early          # its clock was set later
    assert late.startswith("2027-01-15 08:00:00Z") and late.endswith("start 0a0b0c0d") and "start 0a0b0c0d" not in now
    (log.dir / "faults.jsonl").write_text(made(1, "early", up=2000, t=0), encoding="ascii")
    assert log.show().startswith("time not known")


def test_the_same_cause_again_is_counted_and_not_written(log: Log) -> None:
    assert all(log.add("ended") == 0 for _ in range(5)) and log.add("ended", "bridge") == 0
    assert [(r["part"], r["n"]) for r in log.records()] == [("connector", 1), ("bridge", 1)]
    assert "x4      since its last record" in log.show()
    # ten minutes later in the same start of the board
    boot, up = log.records()[0]["boot"], log.records()[0]["up"]
    if up > HOLD_MS + 1000:
        (log.dir / "faults.jsonl").write_text(made(7, "ended", boot=boot, up=up - HOLD_MS), encoding="ascii")
        assert log.add("ended") == 0
        assert [(r["seq"], r["n"]) for r in log.records()] == [(7, 1), (8, 5)] and "since its last record" not in log.show()


def test_a_flood_of_lines_is_one_record_and_goes_through_unchanged(log: Log) -> None:
    flood = "No auth token provided\n" * 20000
    got = log.run("follow", "--board", "orin", "--part", "databroker", stdin="up\n" + flood)
    assert got.stdout == "up\n" + flood and got.returncode == 0
    assert [(r["code"], r["n"]) for r in log.records()] == [("token-refused", 1)] and "x19999  since its last record" in log.show()


def test_the_record_is_bounded_and_loses_its_oldest_only(log: Log) -> None:
    lines = [made(i, "code-%d" % i) for i in range(1, 3000)]
    size, first = 0, len(lines)
    while size + len(lines[first - 1]) <= FILE_MAX:
        first -= 1
        size += len(lines[first])
    (log.dir / "faults.1.jsonl").write_text(made(1, "the-oldest"), encoding="ascii")
    (log.dir / "faults.jsonl").write_text("".join(lines[first:]), encoding="ascii")
    assert log.add("the-newest") == 0
    files = sorted(p for p in log.dir.iterdir() if p.name.startswith("faults"))
    assert [p.name for p in files] == ["faults.1.jsonl", "faults.jsonl"] and all(p.stat().st_size <= FILE_MAX for p in files)
    codes = [r["code"] for r in log.records()]
    assert codes[-1] == "the-newest" and codes[-2] == "code-2999" and "the-oldest" not in codes and len(codes) > 600
    assert log.records()[-1]["seq"] == 3000


@pytest.mark.parametrize("word", ["203.0.113.7",
                                  ":".join(["00", "11", "22", "33", "44", "55"]), "Name", "a b", "-a", "a-", "x" * 49, "a_b", "\u00e9"])
def test_no_address_name_or_text_fits_a_record(log: Log, word: str) -> None:
    assert log.add(word) != 0 and log.add("ended", word) != 0 and not (log.dir / "faults.jsonl").exists()


def test_the_directory_is_never_made_and_a_link_is_not_followed(programs: Dict[str, str], log: Log, tmp_path: Path) -> None:
    gone = tmp_path / "gone"
    got = subprocess.run([programs["log"], "add", "--dir", str(gone), "--board", "orin", "--part", "a", "--code", "b"],
                         capture_output=True, text=True, timeout=60)
    assert got.returncode == 1 and "directory" in got.stderr and not gone.exists()
    other = tmp_path / "other"
    other.write_text("", encoding="ascii")
    (log.dir / "faults.jsonl").symlink_to(other)
    assert log.add("ended") == 1 and other.read_text() == ""


def test_programs_that_write_at_once_lose_nothing(log: Log) -> None:
    all_at_once = [subprocess.Popen([log.program, "add", "--dir", str(log.dir), "--board", "orin", "--part", "p%d" % i, "--code", "ended"])
                   for i in range(24)]
    assert [p.wait(60) for p in all_at_once] == [0] * 24
    got = log.records()
    assert sorted(r["seq"] for r in got) == list(range(1, 25)) and len({r["part"] for r in got}) == 24


def test_another_boards_record_is_taken_once_and_only_its_own_and_whole_lines(log: Log) -> None:
    theirs = made(1, "sender-refused", board="pi4-guest", kind="security") + made(2, "ended", board="pi4-guest")
    stdin = theirs + made(3, "ended", board="orin") + made(4, "ended", board="pi4-guest").replace('"n":1', '"n":9') + "what\n"
    assert log.add("ended") == 0
    got = log.run("take", "--board", "pi4-guest", stdin=stdin)
    assert got.returncode == 0 and got.stdout == "2 new records of pi4-guest, 3 lines passed over\n"
    assert log.run("take", "--board", "pi4-guest", stdin=theirs).stdout.startswith("0 new")
    assert [(r["board"], r["code"]) for r in log.records()] == [("orin", "ended"), ("pi4-guest", "sender-refused"), ("pi4-guest", "ended")]


def test_the_cockpits_record_is_of_the_same_form(log: Log) -> None:
    app = REPO / "sdv" / "aaos" / "cockpit-app" / "app" / "src"
    test = (app / "test" / "kotlin" / "sdv" / "cockpit" / "FaultRecordTest.kt").read_text(encoding="utf-8")
    said = test.split("assertEquals(", 1)[1].split("file().readText()", 1)[0]
    line = "".join(re.findall(r'"((?:[^"\\]|\\.)*)"', said)).replace('\\"', '"').replace("\\n", "\n")
    assert log.run("take", "--board", "pi5", stdin=line).stdout.startswith("1 new records of pi5, 0 lines")
    assert [(r["board"], r["part"], r["code"]) for r in log.records()] == [("pi5", "cockpit-app", "ended")]
    model = (app / "main" / "kotlin" / "sdv" / "cockpit" / "FaultRecord.kt").read_text(encoding="utf-8")
    assert "FILE_MAX = 128 * 1024" in model and "HOLD_MS = 600_000L" in model


def test_a_command_line_of_no_form_writes_nothing(log: Log) -> None:
    for words in (["add"], ["add", "--board", "orin"], ["show", "--what", "x"], ["add", "--board", "o", "--part", "p", "--code", "c",
                                                                                  "--times", "-1"],
                  ["add", "--board", "o", "--part", "p", "--code", "c", "--part", "q"], ["what"]):
        assert log.run(*words).returncode == 2, words
    assert list(log.dir.iterdir()) == []
    assert subprocess.run([log.program, "--sources"], capture_output=True, text=True, timeout=60).stdout == "here\n"


LINES = [
    ("2026-01-01T00:00:00Z DEBUG databroker::grpc::server: No auth token provided", ("p", "token-refused", "security", 1)),
    ("sdv-drive-state: the databroker: UNAUTHENTICATED", ("p", "token-refused", "security", 1)),
    ('{"event":"feed-refused","why":"from another address than VV_FEED_PEER"}', ("p", "sender-refused", "security", 1)),
    ("sdv-hold: a datagram of another sender is refused", ("p", "sender-refused", "security", 1)),
    ("qnx-cluster: foreign feed 3 backup 2", ("p", "sender-refused", "security", 5)),
    ("qnx-cluster: foreign feed 0 backup 0", None),
    ("qnx-cluster-scene: a datagram of another sender is refused", ("p", "sender-refused", "security", 1)),
    ("qnx-cluster-scene: accepted 9 dropped 3 another-sender 3 foreign 0", None),
    ("cl-gw: in received 9 published 7 flushed 0 oversize 0 failed 0 foreign 2", ("p", "sender-refused", "security", 2)),
    ("cl-gw: in received 9 published 9 flushed 0 oversize 0 failed 0 foreign 0", None),
    ("cl-super: panel: signal 11; start 2 in 500 ms", ("panel", "ended", "fault", 1)),
    ("cl-super: panel: no heartbeat, signal 15; down: 5 starts in 60000 ms are spent", ("panel", "stays-down", "fault", 1)),
    ("cl-super: cannot wait for its children, error 4", None),
    ("sdv-stack-keeper: sdv-stack-witness: the tries are spent, it stays as it is", ("sdv-stack-witness", "stays-down", "fault", 1)),
    ("sdv-stack-keeper: the tries are spent: the databroker does not come back", ("sdv-stack-databroker", "stays-down", "fault", 1)),
    ("sdv-stack-keeper: the tokens could not be renewed: the key is not the deployment's", ("tokens", "not-renewed", "fault", 1)),
    ("sdv-stack-keeper: the tokens were renewed, they end 2026-01-01T00:00:00Z", None),
    ("sdv-stack-keeper: sdv-stack-witness holds a stream of an older token: it is started again", None),
    ('{"event":"stream-ended"}', None),
    ("vehicle: feed has ended: status 1: no databroker at 203.0.113.7", ("feed", "ended", "fault", 1)),
    ("vehicle: connector has ended: its container ended", None),
    ("vehicle: connector has ended: the stack started without it", ("sdv-stack-connector", "ended", "fault", 1)),
    ("vehicle: connector: the tries are spent, it stays down", ("sdv-stack-connector", "stays-down", "fault", 1)),
    ("vehicle: connector is away: it cannot reach the twin yet", ("sdv-stack-connector", "away", "fault", 1)),
    ("vehicle: connector does not work: x", ("sdv-stack-connector", "not-working", "fault", 1)),
    ("vehicle: adb-server has ended: its container ended", ("adb-server", "ended", "fault", 1)),
    ("vehicle: feed: the tries are spent, it stays down", ("feed", "stays-down", "fault", 1)),
    ("vehicle: all parts are up", None),
    # what does not end, and what is away
    ("sdv-stack-keeper: the databroker stands still", ("sdv-stack-databroker", "stands-still", "fault", 1)),
    ("sdv-stack-keeper: the databroker has ended", None),                                                         # Docker tells of it
    ("sdv-stack-keeper: the CAN interface is missing or down", ("can", "away", "fault", 1)),
    ("vehicle: drive: vcan0 is down, it is started when that is over", None),                                    # the keeper tells of it
    ("vehicle: drive ended for a cause outside it: it ended with exit status 75", None),
    ("vehicle: bridge: the Pi 5 does not answer, it is started when that is over", ("bridge", "away", "fault", 1)),
    ("vehicle: bridge is away: the Pi 5 does not answer", ("bridge", "away", "fault", 1)),
    ("vehicle: can is silent: no frames come on vcan0", ("can", "silent", "fault", 1)),
    ("vehicle: feed does not work: it is there, but it was halted (SIGSTOP)", ("feed", "not-working", "fault", 1)),
    ("another: feed does not work: it is there", None),
]
OVER = [("sdv-stack-keeper: the CAN interface is up again", "can"), ("sdv-stack-keeper: the databroker answers", "sdv-stack-databroker"),
        ("sdv-stack-keeper: sdv-stack-witness works again", "sdv-stack-witness"), ("vehicle: feed runs again", "feed"),
        ("vehicle: bridge works again", "bridge")]


@pytest.mark.parametrize("line, cause", LINES, ids=[str(i) for i in range(len(LINES))])
def test_which_line_of_a_programs_output_is_a_fault(log: Log, line: str, cause: Any) -> None:
    assert log.run("follow", "--board", "pi4-host", "--part", "p", stdin=line + "\n").returncode == 0
    got = [(r["part"], r["code"], r["kind"], r["n"]) for r in log.records()]
    assert got == ([] if cause is None else [cause])


@pytest.mark.parametrize("line, part", OVER, ids=[str(i) for i in range(len(OVER))])
def test_the_end_of_a_loss_is_a_record_and_without_a_loss_none(log: Log, line: str, part: str) -> None:
    def got() -> List[Any]:
        return [(r["part"], r["code"], r["kind"]) for r in log.records()]
    assert log.run("follow", "--board", "orin", "--part", "p", stdin=line + "\n").returncode == 0 and got() == []
    log.add("ended", part)
    for _ in range(2):                                       # another program than the one that wrote the loss; the second end has none
        assert log.run("follow", "--board", "orin", "--part", "p", stdin=(line + "\n") * 2).returncode == 0
        assert got() == [(part, "ended", "fault"), (part, "back", "fault")]


def test_a_start_that_failed_is_no_end_of_a_loss(log: Log) -> None:
    log.add("ended", "sdv-stack-databroker")
    said = "sdv-stack-keeper: sdv-stack-databroker started again, try 1 of 10\n" \
           "sdv-stack-keeper: sdv-stack-witness could not be started, try 1 of 10: x\n"
    log.run("follow", "--board", "orin", "--part", "p", stdin=said)
    assert [r["code"] for r in log.records()] == ["ended"], "a databroker is back when it answers"
    log.add("ended", "sdv-stack-witness")
    log.run("follow", "--board", "orin", "--part", "p", stdin="sdv-stack-keeper: sdv-stack-witness started again, try 9 of 10\n")
    assert [r["code"] for r in log.records()] == ["ended", "ended"], "and another container when it has held for a minute"


def test_the_order_of_losses_and_ends_that_were_counted_is_kept(log: Log) -> None:
    end = "vehicle: bridge runs again\n"
    for code in ("away", "back", "away", "back", "away"):
        log.add(code, "bridge")
        time.sleep(0.02)
    log.add("ended", "feed")
    log.add("back", "feed")
    log.add("ended", "feed")
    time.sleep(0.02)
    log.add("back", "feed")
    held = [ln for ln in log.show().splitlines() if "since its last record" in ln]
    assert len(held) == 4 and all(re.match(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\dZ ", ln) for ln in held)

    def backs(part: str) -> int:
        return sum(int(ln.split(" x")[1].split()[0]) for ln in log.show().splitlines() if " %s " % part in ln and " back " in ln)
    for _ in range(2):
        log.run("follow", "--board", "orin", "--part", "p", stdin=end + end.replace("bridge", "feed"))
        assert (backs("bridge"), backs("feed")) == (3, 2), "the bridge was away at the end of the record, and the feed was not"


def test_the_lines_are_those_the_programs_print() -> None:
    def said(path: str, text: str) -> bool:
        return text in (REPO / path).read_text(encoding="utf-8")
    assert said("sdv/apps/vehicle-view/app.py", '"event": "feed-refused"')
    assert said("sdv/cluster/cl_app.c", "qnx-cluster: foreign feed %llu backup %llu")
    assert said("sdv/cluster/scene/scene_app.cpp", "qnx-cluster-scene: a datagram of another sender is refused\\n")
    assert said("sdv/cluster/cl_super.c", '"cl-super: %s: %s\\n", c->spec->name, c->last')
    assert said("sdv/cluster/cl_super.c", 'c->last, "%s%s %d; down: %d starts')
    assert said("sdv/cluster/cl_super.c", "cl-super: %s: %s%s %d; start ")
    assert said("sdv/cpp/keeper/sdv_stack_keeper.cpp", ": the tries are spent, it stays as it is") and said("sdv/score/cl_gw.cpp", "foreign ")
    assert said("sdv/cpp/keeper/tokens.cpp", '"the tokens could not be renewed: "')
    assert said("sdv/cpp/keeper/tokens.cpp", '"the tokens were renewed, ')
    assert said("sdv/stack/stack.py", 'CONNECTOR_CONTAINER = "sdv-stack-connector"')
    assert said("sdv/vehicle/vehicle.py", '"its container ended" if part in ("connector",')
    for text in ("the databroker stands still", "the CAN interface is missing or down", "the CAN interface is up again", "the databroker answers",
                 '" works again"'):
        assert said("sdv/cpp/keeper/sdv_stack_keeper.cpp", text), text
    for text in ('"%s: %s, it is started when that is over"', '"%s ended for a cause outside it: %s"', '"%s runs again"', '"%s works again"',
                 '"%s %s"'):
        assert said("sdv/vehicle/vehicle_watch.py", text), text
    for text in ('"is away: %s"',  '"is silent: no frames come on %s"', '"does not work: %s"'):
        assert said("sdv/vehicle/vehicle.py", text), text


DOCKER = """#!/bin/sh
case $1 in
ps) echo sdv-stack-databroker; echo sdv-stack-witness;;
events) exec tail -n +1 -f %(at)s/events;;
logs) [ "$5" = sdv-stack-databroker ] && exec tail -n +1 -f %(at)s/broker;;
esac
"""


def until(what: Callable[[], bool], seconds: float = 30.0) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if what():
            return True
        time.sleep(0.05)
    return False


class Watch:
    def __init__(self, program: str, log: Log, at: Path) -> None:
        self.at, self.log, self.program = at, log, program
        self.proc: Optional["subprocess.Popen[bytes]"] = None
        for d in ("bin", "logs", "status", "notice"):
            (at / d).mkdir()
        for f in ("events", "broker"):
            (at / f).write_text("", encoding="ascii")
        (at / "bin" / "docker").write_text(DOCKER % {"at": at}, encoding="ascii")
        (at / "bin" / "docker").chmod(0o755)
        (at / "logs" / "feed.log").write_text("vehicle: feed has ended: before this watch\n", encoding="ascii")

    def start(self) -> None:
        self.proc = subprocess.Popen([self.program, "--dir", str(self.log.dir), "--board", "orin", "--run", "r/up", "--logs", str(self.at / "logs"),
                                      "--status", str(self.at / "status"), "--notice", str(self.at / "notice")],
                                     env={"PATH": "%s:/usr/bin:/bin" % (self.at / "bin")}, stderr=subprocess.DEVNULL)
        assert until(lambda: (self.at / "notice" / "security.json").exists())

    def stop(self) -> int:
        assert self.proc is not None
        self.proc.send_signal(signal.SIGTERM)
        return self.proc.wait(30)

    def say(self, file: str, line: str) -> None:
        with open(self.at / file, "a", encoding="ascii") as f:
            f.write(line + "\n")

    def causes(self) -> List[Any]:
        return sorted((r["part"], r["code"]) for r in self.log.records())

    def notice(self) -> Dict[str, Any]:
        return dict(json.loads((self.at / "notice" / "security.json").read_text(encoding="ascii")))


@pytest.fixture()
def watch(programs: Dict[str, str], log: Log, tmp_path: Path) -> Any:
    w = Watch(programs["watch"], log, tmp_path)
    w.start()
    yield w
    if w.proc is not None and w.proc.poll() is None:
        w.proc.kill()
        w.proc.wait()


def test_the_watch_records_an_end_nobody_asked_for_and_no_other(watch: Watch) -> None:
    watch.say("events", "kill sdv-stack-witness")
    watch.say("events", "die sdv-stack-witness")
    watch.say("events", "die sdv-stack-can-provider")
    watch.say("logs/connector.log", "vehicle: connector has ended: status 1")
    (watch.at / "status" / "app-state.json").write_text('{"name":"hard-brake-hazard","state":"missing"}', encoding="ascii")
    want = [("ota-app", "ended"), ("sdv-stack-can-provider", "ended"), ("sdv-stack-connector", "ended")]
    assert until(lambda: watch.causes() == want), watch.causes()
    assert watch.stop() == 0 and watch.causes() == want and watch.notice() == {}          # what the log held before the watch is no new fault


def test_an_application_that_runs_again_has_its_return_and_one_that_was_never_lost_has_none(watch: Watch) -> None:
    said = watch.at / "status" / "app-state.json"
    said.write_text('{"name":"hard-brake-hazard","state":"running"}', encoding="ascii")
    watch.say("events", "die sdv-stack-witness")
    witness = ("sdv-stack-witness", "ended")
    assert until(lambda: watch.causes() == [witness])
    for state in ("missing", "missing-until-parked"):                                   # it waits: no return
        said.write_text('{"name":"hard-brake-hazard","state":"%s"}' % state, encoding="ascii")
        assert until(lambda: ("ota-app", "ended") in watch.causes())
    assert not until(lambda: ("ota-app", "back") in watch.causes(), 2.5)
    said.write_text('{"name":"hard-brake-hazard","state":"running"}', encoding="ascii")
    want = [("ota-app", "back"), ("ota-app", "ended"), witness]
    assert until(lambda: watch.causes() == want), watch.causes()
    assert watch.stop() == 0 and watch.causes() == want


def test_an_application_that_came_back_while_the_watch_was_down_has_its_return(watch: Watch) -> None:
    said = watch.at / "status" / "app-state.json"
    said.write_text('{"name":"hard-brake-hazard","state":"missing"}', encoding="ascii")
    assert until(lambda: watch.causes() == [("ota-app", "ended")]) and watch.stop() == 0
    said.write_text('{"name":"hard-brake-hazard","state":"running"}', encoding="ascii")
    watch.start()
    assert until(lambda: watch.causes() == [("ota-app", "back"), ("ota-app", "ended")]), watch.causes()
    assert watch.stop() == 0


def test_one_end_of_the_connectors_container_is_one_fault(watch: Watch) -> None:
    """Docker tells of it, and so does the watch over the vehicle's parts."""
    watch.say("events", "die sdv-stack-connector")
    watch.say("logs/watch.log", "vehicle: connector has ended: its container ended")
    watch.say("logs/watch.log", "vehicle: feed has ended: status 1")
    want = [("feed", "ended"), ("sdv-stack-connector", "ended")]
    assert until(lambda: len(watch.causes()) >= 2 and ("feed", "ended") in watch.causes()) and watch.stop() == 0
    assert watch.causes() == want


def test_an_end_of_the_connectors_container_that_docker_told_of_has_its_return(watch: Watch) -> None:
    watch.say("events", "die sdv-stack-connector")
    assert until(lambda: watch.causes() == [("sdv-stack-connector", "ended")])
    watch.say("logs/watch.log", "vehicle: connector runs again")
    assert until(lambda: ("sdv-stack-connector", "back") in watch.causes()) and watch.stop() == 0 and len(watch.causes()) == 2


def test_one_return_ends_every_loss_of_the_connector(watch: Watch) -> None:
    watch.say("logs/watch.log", "vehicle: connector is away: it cannot reach the twin yet and tries again")
    assert until(lambda: len(watch.causes()) == 1)
    watch.say("events", "die sdv-stack-connector")
    assert until(lambda: len(watch.causes()) == 2)
    watch.say("logs/watch.log", "vehicle: connector runs again")
    assert until(lambda: len(watch.causes()) == 3) and watch.stop() == 0
    assert watch.causes() == [("sdv-stack-connector", "away"), ("sdv-stack-connector", "back"), ("sdv-stack-connector", "ended")]


def test_a_renewal_of_the_tokens_leaves_nothing_and_a_failed_one_its_fault_and_its_end(watch: Watch) -> None:
    """The keeper kills what holds an older token and starts it again: no end that nobody asked for, and so no return either."""
    def renewal() -> None:
        for name in ("sdv-stack-can-provider-2", "sdv-stack-can-provider", "sdv-stack-witness", "sdv-stack-mock-provider"):
            watch.say("events", "kill " + name)
            watch.say("events", "die " + name)
        for line in ("the tokens were renewed, they end 2026-01-01T00:00:00Z", "sdv-stack-can-provider-2 started again, try 1 of 10",
                     "sdv-stack-can-provider-2 has the values: it writes now",
                     "sdv-stack-witness holds a stream of an older token: it is started again",
                     "sdv-stack-witness killed", "sdv-stack-witness started again, try 1 of 10", "sdv-stack-mock-provider killed",
                     "sdv-stack-mock-provider started again, try 1 of 10", "sdv-stack-witness works again"):
            watch.say("logs/keeper.log", "sdv-stack-keeper: " + line)
        watch.say("logs/connector.log", '{"event":"stream-ended"}')
    renewal()
    time.sleep(3)
    assert watch.causes() == []
    watch.say("logs/keeper.log", "sdv-stack-keeper: the tokens could not be renewed: no room")
    assert until(lambda: watch.causes() == [("tokens", "not-renewed")])
    renewal()
    assert until(lambda: watch.causes() == [("tokens", "back"), ("tokens", "not-renewed")]) and watch.stop() == 0 and len(watch.causes()) == 2


def test_three_ends_of_the_databroker_read_as_three(watch: Watch) -> None:
    keeper = "logs/keeper.log"
    for _ in range(3):
        watch.say("events", "die sdv-stack-databroker")
        assert until(lambda: ("sdv-stack-databroker", "ended") in watch.causes())
        watch.say(keeper, "sdv-stack-keeper: the databroker has ended")
        watch.say(keeper, "sdv-stack-keeper: sdv-stack-databroker started again, try 1 of 10")
        watch.say(keeper, "sdv-stack-keeper: the databroker answers")
        assert until(lambda: ("sdv-stack-databroker", "back") in watch.causes())
        time.sleep(1.5)                                     # a look: the events and the files are read in turn
    assert watch.stop() == 0
    assert watch.causes() == [("sdv-stack-databroker", "back"), ("sdv-stack-databroker", "ended")], "no flood"
    shown = watch.log.show().splitlines()
    counts = {code: sum(int(ln.split("x")[-1].split()[0]) for ln in shown if " %s " % code in ln) for code in ("ended", "back")}
    assert counts == {"ended": 3, "back": 3}


def test_each_of_the_three_security_causes_gives_one_notice_and_a_repetition_none(watch: Watch) -> None:
    began = int(time.time() * 1000)
    for _ in range(50):
        watch.say("broker", "DEBUG databroker::grpc::server: No auth token provided")
    watch.say("logs/hold.log", "sdv-hold: a datagram of another sender is refused")
    (watch.at / "status" / "fault.json").write_text('{"at":%d,"code":"release-refused"}' % began, encoding="ascii")
    assert until(lambda: set(watch.notice()) == {"release", "token", "sender"}), watch.causes()
    first = watch.notice()
    assert all(e["at"] % 60000 == 0 and began - 60000 <= e["at"] <= began + 60000 and e["times"] == 1 for e in first.values())
    for _ in range(50):
        watch.say("broker", "DEBUG databroker::grpc::server: No auth token provided")
    assert watch.stop() == 0                                 # what waited is counted, and no record more
    assert watch.causes() == [("databroker", "token-refused"), ("hold", "sender-refused"), ("ota-lite", "release-refused")]
    assert watch.notice() == first and len(json.dumps(first)) < 256
    watch.start()                                            # the updater's word is still there, and is not a new one
    time.sleep(1.5)
    assert watch.stop() == 0 and len(watch.causes()) == 3
    assert not [x for x in watch.log.show().splitlines() if "since its" in x and "ota-lite" in x]


def test_a_databroker_of_another_name_is_followed_after_the_one_before_it_ended(watch: Watch) -> None:
    docker = watch.at / "bin" / "docker"
    docker.with_suffix(".new").write_text(DOCKER.replace("-stack-databroker", "-other-databroker") % {"at": watch.at}, encoding="ascii")
    docker.with_suffix(".new").chmod(0o755)
    docker.with_suffix(".new").replace(docker)
    ours = "tail -n +1 -f %s/broker" % watch.at
    assert until(lambda: subprocess.run(["pkill", "-x", "-f", re.escape(ours)]).returncode == 0)
    watch.say("broker", "DEBUG databroker::grpc::server: No auth token provided")
    assert until(lambda: watch.causes() == [("databroker", "token-refused")])


def test_a_release_that_could_not_be_checked_is_a_fault_and_stays_in_the_car(watch: Watch) -> None:
    (watch.at / "status" / "fault.json").write_text('{"at":%d,"code":"release-unchecked"}' % (time.time() * 1000), encoding="ascii")
    assert until(lambda: watch.causes() == [("ota-lite", "release-unchecked")])
    assert watch.log.records()[0]["kind"] == "fault" and watch.stop() == 0 and watch.notice() == {}


def test_the_unit_starts_the_watch_with_options_it_knows() -> None:
    unit = (SRC / "sdv-fault-watch.service.in").read_text(encoding="utf-8")
    words = next(x for x in unit.splitlines() if x.startswith("ExecStart=")).split("=", 1)[1].split()
    source = (SRC / "sdv_fault_watch.cpp").read_text(encoding="utf-8")
    assert words[0] == "@BIN@/sdv-fault-watch" and all('"%s"' % w in source for w in words if w.startswith("--"))
    vehicle, ota = ((REPO / p).read_text(encoding="utf-8") for p in ("sdv/vehicle/vehicle.py", "sdv/ota/ota_lite.py"))
    given = dict(zip(words[1::2], words[2::2]))
    assert given["--logs"] == "%h/.local/state/sdv-vehicle/run/log" and 'Path("~/.local/state/sdv-vehicle")' in vehicle
    assert 'STATUS_DIR = "%s"' % given["--status"] in ota and 'SPOOL_DIR = "%s"' % given["--notice"] in ota


def test_the_notice_takes_another_boards_event_too(watch: Watch) -> None:
    theirs = made(1, "sender-refused", board="pi4-guest", kind="security", part="vehicle-view", t=1700000012345, n=7)
    assert watch.log.run("take", "--board", "pi4-guest", stdin=theirs).returncode == 0
    watch.say("logs/x.log", "vehicle: x has ended: status 1")
    assert until(lambda: watch.notice() == {"sender": {"at": 1699999980000, "times": 7}}), watch.notice()


def test_a_clock_that_was_ahead_or_not_set_hides_no_event(watch: Watch) -> None:
    ahead = "".join(made(i, code, board="pi4-guest", kind="security", t=t) for i, (code, t) in enumerate(
        (("sender-refused", 4102444800000), ("token-refused", 9999999999999999), ("release-refused", 4102444800000)), 1))
    assert watch.log.run("take", "--board", "pi4-guest", stdin=ahead).returncode == 0
    began = int(time.time() * 1000)
    watch.say("logs/hold.log", "sdv-hold: a datagram of another sender is refused")
    assert until(lambda: "sender" in watch.notice() and watch.notice()["sender"]["at"] <= began + 60000), watch.notice()
    assert set(watch.notice()) == {"sender"}
    # a refusal before the clock was set has its time from a later record of the same start
    early = made(4, "token-refused", board="pi4-host", kind="security", up=2000, t=0) + made(5, "ended", board="pi4-host", up=62000, t=1700000040000)
    assert watch.log.run("take", "--board", "pi4-host", stdin=early).returncode == 0
    watch.say("logs/x.log", "vehicle: x has ended: status 1")
    assert until(lambda: watch.notice().get("token") == {"at": 1699999980000, "times": 1}), watch.notice()


def test_many_causes_drop_no_security_event(watch: Watch) -> None:
    for i in range(70):
        watch.say("logs/feed.log", "vehicle: a%d has ended: x" % i)
    assert until(lambda: len(watch.causes()) >= 64)
    watch.say("logs/hold.log", "sdv-hold: a datagram of another sender is refused")
    watch.say("broker", "DEBUG databroker::grpc::server: No auth token provided")
    assert until(lambda: set(watch.notice()) == {"sender", "token"}), watch.notice()
    # and a flood of made-up names does not turn the record over: 64 of them, and the notice stays
    (watch.at / "logs" / "bridge.log").write_text("".join("vehicle: b%d has ended: x\n" % i for i in range(2000)), encoding="ascii")
    watch.say("logs/bridge.log", "sdv-hold: a datagram of another sender is refused")
    assert until(lambda: ("bridge", "sender-refused") in watch.causes()) and set(watch.notice()) == {"sender", "token"}
    assert len([c for c in watch.causes() if c[1] == "ended"]) == 64


def test_the_watch_needs_its_record_and_docker(programs: Dict[str, str], tmp_path: Path) -> None:
    def run(*words: str) -> int:
        return subprocess.run([programs["watch"], *words], env={"PATH": str(tmp_path)}, capture_output=True, timeout=60).returncode
    assert run("--dir", str(tmp_path / "no"), "--board", "orin") == 1 and run("--dir", str(tmp_path), "--board", "orin", "--run", "r") == 1
    assert run("--dir", str(tmp_path)) == 2 and run("--dir", str(tmp_path), "--board", "O") == 2 and run("--what", "x") == 2
    assert os.listdir(str(tmp_path)) == []
