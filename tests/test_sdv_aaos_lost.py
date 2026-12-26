"""The speed and the gear of a lost source, for every reader of the vehicle HAL (sdv/aaos/vhal_core.py, THE GUARD).

The real Sink drives a real `sh`, and the guard it starts runs there as it does on the device. What Android gives it stands
as small commands on the path: getprop and setprop on a folder, a dumpsys whose vehicle HAL is a folder with one file per
property, with the reference VHAL's own defaults (the gear PARK) when it starts, and a car service that starts with no
restriction of use and works them out anew on `enable-uxr true`, as CarUxRestrictionsManagerService does. `reader` is a second reader: it asks the
HAL and knows nothing of the bridge.

Does not demonstrate: CarService's answer to a reader of a property with no value, Android's driving state, SELinux, or adb.
"""
from __future__ import annotations

import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "sdv" / "aaos"))
import vhal_core as vc  # noqa: E402
import vhal_map as vm  # noqa: E402

R = {r.name: r.prop_id for r in vm.ROWS}
DRIVING = {vm.row("R1").source: 13.5, vm.row("R2").source: 48.6, vm.row("R3").source: 10.0, vm.row("R4").source: 1,
           vm.row("R6").source: True}
VALUES = {"R1": 13.5, "R2": 13.5, "R3": -10.0, "R4": 8, "R5": 16, "R6": 1}
GONE = dict.fromkeys(("R1", "R2", "R4", "R5"))
LONG = vc.VALUE_MAX_S + 2.0        # the limit, the guard's look and room for a slow machine

on_linux = pytest.mark.skipif(not sys.platform.startswith("linux") or shutil.which("setsid") is None,
                              reason="the guard runs under a Linux sh with /proc/uptime and setsid")

TOOLS = {
    "getprop": '[ -f "$SDV_FAKE/prop.$1" ] && cat "$SDV_FAKE/prop.$1" || echo',
    "setprop": 'printf "%s\\n" "$2" > "$SDV_FAKE/prop.$1.$$" && mv "$SDV_FAKE/prop.$1.$$" "$SDV_FAKE/prop.$1"',
    "cmd": '''[ "$1" = car_service ] || { echo "Broadcasting: Intent { }"; exit; }
[ "$2 $3" = "enable-uxr true" ] || exit 1
read -r kind value < "$SDV_FAKE/hal.0x11600207"
[ -n "$value" ] && echo by-speed > "$SDV_FAKE/uxr" || echo all > "$SDV_FAKE/uxr"''',
    "dumpsys": '''[ "$1" = --pid ] && { cat "$SDV_FAKE/vhal.pid"; exit; }
f=$SDV_FAKE/hal.$3
case "$2 $4" in
  "--get "*) read -r kind value < "$f"
    [ "$kind" = i ] && echo "1: VehiclePropValue{RawPropValues{int32Values: [$value], floatValues: [], int64Values: [], byteValues: []}}"
    [ "$kind" = f ] && echo "1: VehiclePropValue{RawPropValues{int32Values: [], floatValues: [$value], int64Values: [], byteValues: []}}" ;;
  "--set -a") read -r kind value < "$f"; echo "$kind" > "$f"; echo "Set property: VehiclePropValue{}" ;;
  "--set "*) echo "${4#-} $5" > "$f"; echo "Set property: VehiclePropValue{}" ;;
esac
exit 0''',
}


class Board:
    """The device: its folder, its commands, and the sink's Device over a local sh."""

    serial, adb_path = "emulator-5554", "sh"

    def __init__(self, tmp_path):
        self.at = tmp_path / "device"
        self.at.mkdir()
        bin_ = tmp_path / "bin"
        bin_.mkdir()
        for name, body in TOOLS.items():
            (bin_ / name).write_text("#!/bin/sh\n%s\n" % body, encoding="ascii")
            (bin_ / name).chmod(0o755)
        self.env = {"PATH": "%s:%s" % (bin_, os.environ["PATH"]), "SDV_FAKE": str(self.at)}
        self.bin = bin_
        self.pid = 400
        self.start_vhal()
        self.start_car_service()

    def start_vhal(self):
        """The VHAL starts, or starts again: every property at its own default."""
        self.pid += 1
        for r in vm.ROWS:
            (self.at / ("hal." + vm.format_id(r.prop_id))).write_text(
                {"R4": "i 4", "R5": "i 4", "R6": "i 0"}.get(r.name, "f 0.0") + "\n", encoding="ascii")
        (self.at / "vhal.pid").write_text("%d\n" % self.pid, encoding="ascii")

    def start_car_service(self):
        """CarService starts, or starts again: nothing is restricted until a driving state changes, and unknown is no change."""
        (self.at / "uxr").write_text("none\n", encoding="ascii")

    def restrictions(self):
        return (self.at / "uxr").read_text(encoding="ascii").strip()

    def prop(self, name, value):
        subprocess.run(["setprop", name, value], env=self.env, check=True)

    def reader(self, *names):
        """Each row's value as a second reader has it from the HAL; None: it is not available."""
        got = {}
        for n in names or VALUES:
            line = subprocess.run(["dumpsys", vm.SERVICE, "--get", vm.format_id(R[n])], env=self.env, capture_output=True,
                                  text=True, check=True).stdout
            found = re.findall(r"(?:int32|float)Values: \[([^\]]+)\]", line)
            assert len(found) <= 1, line
            got[n] = float(found[0]) if found else None
        return got

    def guards(self):
        """The process id of each guard of this board: each leads a session of its own."""
        out = []
        for p in Path("/proc").glob("[0-9]*"):
            try:
                if ("SDV_FAKE=%s\0" % self.at).encode() in (p / "environ").read_bytes() \
                        and b"debug.sdv.until" in (p / "cmdline").read_bytes() and (p / "stat").read_text().split()[5] == p.name:
                    out.append(int(p.name))
            except OSError:
                pass
        return out

    def end(self):
        for pid in self.guards():
            os.kill(pid, signal.SIGKILL)

    # --- the sink's Device ---
    def tool_present(self):
        return True

    def get_state(self):
        return "device"

    root = boot_completed = connect = tool_present

    def services(self):
        return ["  " + vm.SERVICE]

    def open_shell(self):
        return LocalShell(subprocess.Popen(["sh"], env=self.env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                           stderr=subprocess.STDOUT))


class LocalShell:
    def __init__(self, proc):
        self.proc = proc
        os.set_blocking(proc.stdout.fileno(), False)
        self.rest = b""

    def send(self, line):
        self.proc.stdin.write(line.encode("ascii"))
        self.proc.stdin.flush()

    def readline(self, timeout):
        end = time.monotonic() + timeout
        while b"\n" not in self.rest:
            got = self.proc.stdout.read()
            if got == b"":
                raise vc.ShellEnded("EOF")
            self.rest += got or b""
            if not got and time.monotonic() >= end:
                return None
            if not got:
                time.sleep(0.002)
        line, self.rest = self.rest.split(b"\n", 1)
        return line.decode("ascii")

    def close(self):
        self.proc.kill()
        self.proc.wait()


class RealClock:
    monotonic = staticmethod(time.monotonic)
    sleep = staticmethod(time.sleep)


@pytest.fixture
def board(tmp_path):
    b = Board(tmp_path)
    yield b
    b.end()


def run(sink, seconds, values=None):
    """The bridge for `seconds`; the source says `values` at each tick, or nothing."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        for path, value in (values or {}).items():
            sink.offer(path, value)
        sink.maybe_tick()
        time.sleep(0.02)


def driving(board, logs):
    sink = vc.Sink(board, RealClock(), logs.append)
    sink.start()
    assert board.reader("R4") == {"R4": 4.0}
    run(sink, vc.VALUE_MAX_S + 1.5, DRIVING)
    assert board.reader() == VALUES, logs     # longer than the limit: a source that speaks keeps its values
    return sink


@on_linux
def test_the_speed_and_the_gear_of_a_lost_source_end_for_every_reader_and_come_back(board):
    logs = []
    sink = driving(board, logs)
    sink.source_down()
    run(sink, LONG)
    assert board.reader() == {**VALUES, **GONE}, logs
    run(sink, 1.5, DRIVING)
    assert board.reader() == VALUES, logs
    sink.close()


@on_linux
@pytest.mark.parametrize("how", ["the shell is cut", "the shell and the bridge are gone at once"])
def test_they_end_when_the_bridge_itself_is_gone(board, how):
    sink = driving(board, [])
    if how == "the shell is cut":
        sink.close()
    else:
        os.kill(sink._shell.proc.pid, signal.SIGKILL)
    time.sleep(LONG)
    assert board.reader() == {**VALUES, **GONE}


@on_linux
def test_a_vhal_that_starts_again_with_no_source_does_not_leave_the_gear_at_its_park_default(board):
    sink = driving(board, [])
    sink.close()
    time.sleep(LONG)
    guard, = board.guards()
    os.kill(guard, signal.SIGSTOP)              # so that the defaults are seen before it looks
    board.start_vhal()
    assert board.reader("R4", "R1") == {"R4": 4.0, "R1": 0.0}
    os.kill(guard, signal.SIGCONT)
    time.sleep(1.5)
    assert board.reader("R4", "R5", "R1", "R2") == GONE


@on_linux
def test_one_guard_runs_and_a_dead_one_is_replaced(board):
    logs = []
    sink = driving(board, logs)
    first = board.guards()
    assert len(first) == 1
    sink.close()
    sink = vc.Sink(board, RealClock(), logs.append)
    sink.start()
    run(sink, 2.0, DRIVING)
    assert board.guards() == first
    os.kill(first[0], signal.SIGKILL)
    run(sink, vm.GUARD_DEAD_CS / 100 + vc.GUARD_START_S + 1.5, DRIVING)
    assert len(board.guards()) == 1 and board.guards() != first and any("no guard looks" in x for x in logs)
    sink.source_down()
    run(sink, LONG)
    assert board.reader() == {**VALUES, **GONE}
    sink.close()


@on_linux
def test_values_that_come_back_just_as_the_guard_takes_them_away_are_written_again(board):
    """The guard's own note makes the sink write them once more, though they are what it wrote last."""
    sink = driving(board, [])
    for p in ("R1", "R4"):
        (board.at / ("hal." + vm.format_id(R[p]))).write_text("i\n", encoding="ascii")
    subprocess.run(["setprop", vm.GUARD_CLEARED, "12345"], env=board.env, check=True)
    run(sink, 1.5, DRIVING)
    assert board.reader() == VALUES
    sink.close()


@on_linux
@pytest.mark.parametrize("what", ["the car service", "the VHAL, and the car service with it"])
def test_a_car_service_that_starts_again_with_no_source_restricts_every_app(board, what):
    sink = driving(board, [])
    sink.close()
    time.sleep(LONG)
    if what != "the car service":
        board.start_vhal()
    board.start_car_service()
    time.sleep(1.5)
    assert board.restrictions() == "all" and board.reader("R1", "R2", "R4", "R5") == GONE


def wait_for(what, *args, seconds=15.0):
    """what(*args)'s first true answer, or its last one after `seconds`."""
    end = time.monotonic() + seconds
    while not (got := what(*args)) and time.monotonic() < end:
        time.sleep(0.05)
    return got


def looked(board, before=(0, 0)):
    """The one living guard and the time of its look, when that is a whole look after `before`; else None."""
    try:
        m = re.fullmatch(r"([0-9]+)\.([0-9]+)\n", (board.at / ("prop." + vm.GUARD_ALIVE)).read_text(encoding="ascii"))
    except OSError:
        return None
    now = (int(m.group(1)), int(m.group(2))) if m else (0, 0)
    return now if now[1] > before[1] + 20 and board.guards() == [now[0]] else None


@on_linux
@pytest.mark.parametrize("name", ["mksh", "bash"])
def test_a_property_s_text_never_runs_and_never_ends_the_guard(board, name):
    """Under a shell that runs a command inside an arithmetic word, as Android's mksh does and dash does not."""
    shell = shutil.which(name)
    if shell is None:
        pytest.skip("no " + name)
    (board.bin / "sh").symlink_to(shell)
    run_it = "$(id>$SDV_FAKE/ran)"
    wrong = []
    for prop in (vm.GUARD_UNTIL, vm.GUARD_ALIVE):
        for word in ("x[%s].1" % run_it, "1.x[%s]" % run_it, run_it + ".1", "1.2.3", "1.", ".1", "a.b", "*.*", "-1.-1"):
            board.prop(prop, word)                          # there at the guard's first look, and again while it runs
            subprocess.run(["sh", "-c", vm.guard_line(1, 3)], env=board.env, stdout=subprocess.DEVNULL, check=True)
            first = wait_for(looked, board)
            board.prop(prop, word)
            after = wait_for(looked, board, first or (0, 0))      # it has looked again with the word there
            if (board.at / "ran").exists():
                wrong.append((prop, word, "ran"))
            if not first or not after or board.guards() != [first[0]]:
                wrong.append((prop, word, "ended", first, after))
            board.end()
            for left in ("ran", "prop." + prop, "prop." + vm.GUARD_ALIVE):
                (board.at / left).unlink(missing_ok=True)
    assert not wrong


@on_linux
def test_a_limit_that_is_no_number_is_over(board):
    sink = driving(board, [])
    sink.close()
    board.prop(vm.GUARD_UNTIL, "x.0.99999999.99999999")
    time.sleep(1.2)
    assert board.reader("R1", "R2", "R4", "R5") == {"R1": None, "R2": 13.5, "R4": 8.0, "R5": 16.0}


@on_linux
def test_a_look_that_lies_ahead_is_of_no_living_guard(board):
    board.prop(vm.GUARD_ALIVE, "1.1999999999")
    sink = driving(board, [])
    assert len(board.guards()) == 1
    sink.close()
    time.sleep(LONG)
    assert board.reader() == {**VALUES, **GONE}
    assert vm.guard_alive(["1.1000"], 10000) and vm.guard_alive(["1.1001"], 10000)
    assert not vm.guard_alive(["1.1999"], 10000) and not vm.guard_alive(["1.1"], 10000)


@on_linux
def test_the_guard_leaves_the_control_group_of_adbd_before_anything_else(board, monkeypatch):
    """init ends every process of adbd's group with it. The group's file is an ordinary one here."""
    assert vm.GUARD_GROUP == "/sys/fs/cgroup/cgroup.procs"
    monkeypatch.setattr(vm, "GUARD_GROUP", str(board.at / "procs"))
    sink = driving(board, [])
    assert [int(x) for x in (board.at / "procs").read_text().split()] == board.guards()
    assert vm.guard_line(7, 3).split("sh -c '")[1].startswith("echo $$ > %s; " % vm.GUARD_GROUP)
    sink.close()


def test_the_guard_touches_the_speed_and_the_gear_only_and_its_text_is_quoted_once():
    line = vm.guard_line(7, 3)
    assert sorted(re.findall(r"0x[0-9a-f]{8}", line.split("sh -c ")[1])) == sorted(vm.format_id(R[n]) for n in GONE)
    assert line.count("'") == 2 and '"' not in line and "\\" not in line and line.count("\n") == 1
    assert "--set $p -a 0" in line and " -i " not in line and " -f " not in line
    with pytest.raises(ValueError):
        vm.guard_line(7, 3, service="x'; reboot '")


def test_the_limits_are_joined_in_the_guards_order():
    assert vm.limits_command({"R5": 5, "R1": 1}) == "setprop debug.sdv.until " + ".".join("1005")
    assert vm.GUARDED == ("R1", "R2", "R4", "R5")
