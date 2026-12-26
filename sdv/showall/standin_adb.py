#!/usr/bin/env python3
"""standin_adb.py -- an `adb` that is no device: it answers sdv/aaos's three programs from a JSON file (sdv/showall).

Standard library only. `showall.py up` names it as `--adb` for the vehicle bridge (vhal_launch.py), the cockpit agent
(cockpit_agent.py) and the app's status sender (app_status.py), so that the project's own code runs unchanged with no
Android behind it. What it is told is kept in SHOWALL_ADB_STATE, which the page's cockpit tile draws.

Answered: connect, get-state, root, wait-for-device; `shell` with a command (id -u, getprop, dumpsys -l, am broadcast);
and `shell` alone, which reads lines of `; `-joined commands as the two programs write them: echo, cat of the boot id,
getprop of the restored marker, dumpsys ... --get ID, dumpsys ... --set ID -f|-i VALUE, and the agent's own write of a
setting, cmd car_service set-property-value ID AREA VALUE. Anything else is answered as Android's shell answers an unknown
command, and nothing is ever run. The bridge's guard (vhal_core.py, THE GUARD) is said to look and never does: a speed and a
gear stay here when their source is lost, and the page's tile goes stale by its own bound.

Does not demonstrate: Android, a VHAL, the end of a lost speed or gear, the cockpit app, adb itself, or any reply text of the real board.
"""
from __future__ import annotations

import fcntl
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, TextIO

STATE_ENV = "SHOWALL_ADB_STATE"
SERVICE = "android.hardware.automotive.vehicle.IVehicle/default"
BOOT_ID_PATH = "/proc/sys/kernel/random/boot_id"
UPTIME_PATH = "/proc/uptime"
READ_UPTIME = "read -r t x < " + UPTIME_PATH
UNTIL = re.compile(r"if \[ \$\{t%\.\*\}\$\{t#\*\.\} -lt ([0-9]+) \]\Z")
GUARD_START = re.compile(r"setsid sh -c '[^']*' > /dev/null 2>&1 < /dev/null &")
ID = re.compile(r"0x[0-9a-fA-F]{8}\Z")
NUMBER = re.compile(r"-?[0-9]+(\.[0-9]+)?\Z")


def initial_state(settings: Dict[str, Any], rows: Dict[str, Any], boot_id: str) -> Dict[str, Any]:
    """props: "0x<id>" -> {"type": "FLOAT" or "INT32", "areas": {"<area>": value}}; app: the last broadcast's keys;
    set_at: when the vehicle bridge last set a value (it alone uses --set)."""
    props: Dict[str, Any] = {}
    for table in (settings, rows):
        props.update(table)
    return {"boot_id": boot_id, "props": props, "app": {}, "set_at": 0.0}


def value_line(n: int, prop: int, area: int, kind: str, value: Any) -> str:
    ints = "" if kind == "FLOAT" else "%d" % value
    floats = "%.6f" % value if kind == "FLOAT" else ""
    return ("1-%d: VehiclePropValue{timestamp: 1, areaId: %d, prop: %d, status: AVAILABLE, value: RawPropValues{"
            "int32Values: [%s], floatValues: [%s], int64Values: [], byteValues: [], stringValue: }}"
            % (n, area, prop, ints, floats))


def set_area(state: Dict[str, Any], prop_id: str, area: str, text: str) -> bool:
    """One area of one property set to the value `text` stands for; False, and nothing changed, when it does not fit."""
    prop = state["props"].get(prop_id.lower())
    if prop is None or area not in prop["areas"]:
        return False
    if text in ("true", "false") and prop["type"] == "INT32":
        text = "1" if text == "true" else "0"
    if not NUMBER.match(text) or (prop["type"] == "INT32" and "." in text):
        return False
    prop["areas"][area] = float(text) if prop["type"] == "FLOAT" else int(text)
    return True


def answer(state: Dict[str, Any], command: str) -> List[str]:
    """The reply lines of one shell command; a --set changes `state`."""
    words = command.split()
    if not words:
        return []
    if words[0] == "echo":
        return [" ".join(words[1:])]
    if words == ["cat", BOOT_ID_PATH]:
        return [state["boot_id"]]
    if words == ["cat", UPTIME_PATH]:
        return ["%.2f 0.00" % time.monotonic()]
    if words == ["id", "-u"]:
        return ["0"]
    if words[0] == "setprop":                               # the limits for the guard
        return []
    if words == ["getprop", "debug.sdv.guard"]:
        return ["1.%d" % (time.monotonic() * 100)]
    if words[0] == "getprop" and len(words) == 2:
        return ["1"] if words[1] in ("sys.boot_completed", "vendor.sdv.units_restored") else [""]
    if words == ["dumpsys", "-l"]:
        return ["Currently running services:", "  " + SERVICE]
    if words[:2] == ["dumpsys", SERVICE] and len(words) >= 4 and ID.match(words[3]):
        prop = state["props"].get(words[3].lower())
        if prop is None:
            return ["No property %s" % words[3]]
        pid = int(words[3], 16)
        if words[2] == "--get" and len(words) == 4:
            return [value_line(n, pid, int(area), prop["type"], v) for n, (area, v) in enumerate(prop["areas"].items())]
        flag = {"FLOAT": "-f", "INT32": "-i"}[prop["type"]]
        if words[2] == "--set" and len(words) == 6 and words[4] == flag and NUMBER.match(words[5]):
            value = float(words[5]) if flag == "-f" else int(float(words[5]))
            prop["areas"] = {area: value for area in prop["areas"]}
            state["set_at"] = time.time()
            return ["Set property: VehiclePropValue{prop: %d}" % pid]
        return ["failed to set property"]
    if words[:3] == ["cmd", "car_service", "set-property-value"] and len(words) == 6 and ID.match(words[3]):
        if set_area(state, *words[3:6]):
            return ["Property %s area ID %s is set to %s successfully" % (words[3], words[4], words[5])]
        return ["failed to set property"]
    if words[:3] == ["cmd", "activity", "broadcast"]:       # the sink's beat: handed over, shown by no page
        return ["Broadcasting: Intent { }"]
    if words[:2] == ["am", "broadcast"]:
        app: Dict[str, Optional[str]] = {}
        i = 2
        while i < len(words):
            if words[i] == "--es" and i + 2 < len(words):
                app[words[i + 1]] = words[i + 2]
                i += 3
            elif words[i] == "--esn" and i + 1 < len(words):
                app[words[i + 1]] = None
                i += 2
            else:
                i += 1
        state["app"].update(app)
        return ["Broadcasting: Intent { }", "Broadcast completed: result=1"]
    return ["%s: inaccessible or not found" % words[0]]


def with_state(path: Path, change: Callable[[Dict[str, Any]], List[str]]) -> List[str]:
    """Read the state, let `change` answer from it, write it back when it changed: one caller at a time."""
    with open(str(path) + ".lock", "a", encoding="ascii") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        before = path.read_text(encoding="utf-8")
        state = json.loads(before)
        out = change(state)
        after = json.dumps(state)
        if after != before:
            tmp = path.with_name(path.name + ".tmp")
            tmp.write_text(after, encoding="utf-8")
            os.replace(str(tmp), str(path))
        return out


def run_line(path: Path, line: str) -> List[str]:
    line = GUARD_START.sub("", line)

    def change(state: Dict[str, Any]) -> List[str]:
        out: List[str] = []
        runs = True
        for part in (p.strip() for p in line.strip().split(";")):
            test = UNTIL.match(part)
            if test:                                         # the agent's guard around its set
                runs = int(time.monotonic() * 100) < int(test.group(1))
            elif part == "fi":
                runs = True
            elif part == READ_UPTIME or (part.startswith("then ") and not runs) or (part.startswith("else ") and runs):
                pass
            elif part:
                out += answer(state, part[5:] if part.startswith(("then ", "else ")) else part)
        return out
    return with_state(path, change)


def main(argv: Sequence[str], stdin: TextIO = sys.stdin, stdout: TextIO = sys.stdout) -> int:
    path = Path(os.environ[STATE_ENV])
    args = list(argv)
    if args[:1] == ["-s"]:
        args = args[2:]

    def say(lines: Sequence[str]) -> None:
        stdout.write("".join(ln + "\n" for ln in lines))
        stdout.flush()

    if args[:1] == ["connect"] and len(args) == 2:
        say(["connected to %s" % args[1]])
    elif args == ["get-state"]:
        say(["device"])
    elif args in (["root"], ["wait-for-device"]):
        pass
    elif args == ["shell"]:
        for line in stdin:
            say(run_line(path, line))
    elif args[:1] == ["shell"]:
        say(run_line(path, " ".join(args[1:])))
    else:
        sys.stderr.write("standin_adb: not answered: %s\n" % " ".join(args[:1]))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
