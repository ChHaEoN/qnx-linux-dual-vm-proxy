"""AAOS display-unit persistence on the Pi 5: the init service's script and .rc (sdv/aaos/device; the package's
specification is in the project's design notes).

What is tested, and how:

- The property list: the seven unit properties and HVAC_TEMPERATURE_SET, held here as a copy of
  VehicleProperty.aidl's expressions (IDS below; the aidl itself is not in this tree and is never read), equal to the
  ids the script reads in one round, with areas 0x1 and 0x4 for the temperature and none for the others.
- The script under `sh` (dash in WSL; Android's mksh has not run it) with stub `cmd`, `getprop`, `setprop`, `log`,
  `mv` and `sleep` on PATH and a temp directory standing for /data/vendor/car_units. The stub `cmd` keeps one value
  per property and area and prints a get in the AVD's `HalPropValue{...}` line shape (named enum `NAME(0x..)`, a bare
  decimal, TRUE or FALSE, `18.5 CELSIUS`), with the Pi 5's boot values as defaults (DEFAULTS below); the stub `sleep`
  applies a change the test queued, as the Settings UI would between two polls.
- The parse: every get shape becomes the state file's canonical value (a decimal unit code, true or false, a
  temperature as `NN.0` or `NN.5`); a reply for another property or area, an unavailable status, or a value outside
  the allowed set is not saved, and the line saved before is kept.
- The validation of the restore: each line is `key value`, the key one of the list, the value one of the property's
  allowed values (ALLOWED below, the AVD's configArrays), the temperature on the Pi 5's 17.5 to 32.5 grid in 0.5 steps and
  never rounded; anything else is skipped and logged, the property left at its default, and the valid lines of the
  same file still restored.
- The order: nothing before `sys.boot_completed` is 1 and car_service answers a get; the restore before any save
  (the state file at every set is the file as it was before the run); the marker `vendor.sdv.units_restored` set to 1
  once, after the last set; no marker while car_service is silent; the save written to a temp file
  and renamed, and only on a change.
- A restore car_service does not take: each set is read back; a key the stub refuses, or sets only at the next sleep,
  or that reads unavailable just after its set, keeps its saved line in the file (never the boot default) and logs
  `restore of KEY failed`, until it reads the saved value or another value (a change the user made).
- A VHAL that restarts without a reboot, by its process id (a stub `dumpsys`; with none nothing is saved): its defaults are never saved,
  the marker goes to 0, the file is restored, the marker goes to 1, and a
  later change is saved.
- The .rc: a disabled oneshot and its trigger, as user and group root, and the header naming the SELinux limit; the
  README section naming its own limits.

The script tests need a POSIX `sh` and stubs run through PATH, so they are skipped where os.name is not posix
(Windows); the id copy, the text checks and the .rc checks run everywhere.
"""

from __future__ import annotations

import os
import re
import shutil
import signal
import subprocess
from pathlib import Path
from typing import Dict, List, Optional

import pytest

ROOT = Path(__file__).resolve().parents[1]
DEVICE = ROOT / "sdv" / "aaos" / "device"
SCRIPT = DEVICE / "car_units_persist.sh"
RC = DEVICE / "init.car_units_persist.rc"

MARKER = "vendor.sdv.units_restored"

# A copy of VehicleProperty.aidl's expressions (group SYSTEM + area + type), as the file writes them.
IDS: Dict[str, int] = {
    "HVAC_TEMPERATURE_DISPLAY_UNITS": 0x050E + 0x10000000 + 0x01000000 + 0x00400000,
    "DISTANCE_DISPLAY_UNITS": 0x0600 + 0x10000000 + 0x01000000 + 0x00400000,
    "FUEL_VOLUME_DISPLAY_UNITS": 0x0601 + 0x10000000 + 0x01000000 + 0x00400000,
    "TIRE_PRESSURE_DISPLAY_UNITS": 0x0602 + 0x10000000 + 0x01000000 + 0x00400000,
    "EV_BATTERY_DISPLAY_UNITS": 0x0603 + 0x10000000 + 0x01000000 + 0x00400000,
    "FUEL_CONSUMPTION_UNITS_DISTANCE_OVER_VOLUME": 0x0604 + 0x10000000 + 0x01000000 + 0x00200000,
    "VEHICLE_SPEED_DISPLAY_UNITS": 0x0605 + 0x10000000 + 0x01000000 + 0x00400000,
    "HVAC_TEMPERATURE_SET": 0x0503 + 0x10000000 + 0x05000000 + 0x00600000,
}


def _hex(name: str) -> str:
    return "0x%08x" % IDS[name]


HVAC_UNITS = _hex("HVAC_TEMPERATURE_DISPLAY_UNITS")
DISTANCE = _hex("DISTANCE_DISPLAY_UNITS")
FUEL_VOLUME = _hex("FUEL_VOLUME_DISPLAY_UNITS")
TIRE = _hex("TIRE_PRESSURE_DISPLAY_UNITS")
EV_BATTERY = _hex("EV_BATTERY_DISPLAY_UNITS")
FUEL_CONS = _hex("FUEL_CONSUMPTION_UNITS_DISTANCE_OVER_VOLUME")
SPEED = _hex("VEHICLE_SPEED_DISPLAY_UNITS")
TEMP = _hex("HVAC_TEMPERATURE_SET")
TEMP_L = TEMP + ":0x1"
TEMP_R = TEMP + ":0x4"

# The state file's keys, in the script's order.
KEYS: List[str] = [HVAC_UNITS, DISTANCE, FUEL_VOLUME, TIRE, EV_BATTERY, FUEL_CONS, SPEED, TEMP_L, TEMP_R]

# The allowed values: the AVD's configArrays (unit codes, decimal), a boolean, and the temperature grid.
ALLOWED: Dict[str, List[str]] = {
    HVAC_UNITS: ["49", "48"],
    DISTANCE: ["35", "36"],
    FUEL_VOLUME: ["65", "66"],
    TIRE: ["112", "113", "114"],
    EV_BATTERY: ["96", "100", "101"],
    SPEED: ["1", "144", "145"],
    FUEL_CONS: ["true", "false"],
    TEMP_L: ["%d.%d" % (h // 2, 5 * (h % 2)) for h in range(35, 66)],
    TEMP_R: ["%d.%d" % (h // 2, 5 * (h % 2)) for h in range(35, 66)],
}

# The AVD's values at boot, in the get's own shapes (the stub's file key is id@area; a global's area is 0x0).
DEFAULTS: Dict[str, str] = {
    HVAC_UNITS: "FAHRENHEIT(0x31)",
    DISTANCE: "MILE(0x24)",
    FUEL_VOLUME: "US_GALLON(0x42)",
    TIRE: "PSI(0x71)",
    EV_BATTERY: "KILOWATT_HOUR(0x65)",
    FUEL_CONS: "TRUE",
    SPEED: "144",
    TEMP_L: "18.5 CELSIUS",
    TEMP_R: "18.5 CELSIUS",
}

# The defaults as the state file writes them.
DEFAULTS_CANON: Dict[str, str] = {
    HVAC_UNITS: "49",
    DISTANCE: "36",
    FUEL_VOLUME: "66",
    TIRE: "113",
    EV_BATTERY: "101",
    FUEL_CONS: "true",
    SPEED: "144",
    TEMP_L: "18.5",
    TEMP_R: "18.5",
}

# A saved set that differs from the defaults in every key.
SAVED: Dict[str, str] = {
    HVAC_UNITS: "48",
    DISTANCE: "35",
    FUEL_VOLUME: "65",
    TIRE: "112",
    EV_BATTERY: "96",
    FUEL_CONS: "false",
    SPEED: "145",
    TEMP_L: "22.5",
    TEMP_R: "17.5",
}

STUB_CMD = r"""#!/bin/sh
# STUB_EAT_STDIN: this cmd reads its stdin to the end, as a service handed the fd might.
[ -n "$STUB_EAT_STDIN" ] && cat > /dev/null
echo "cmd $*" >> "$STUB_CALLS"
[ "$1" = car_service ] || exit 1
id=$3
case $2 in
get-property-value)
  [ -n "$STUB_SILENT" ] && exit 0
  # STUB_SILENT_TEXT: car_service answers, but with an error text and no value, as before it is ready.
  if [ -n "$STUB_SILENT_TEXT" ]; then echo "$STUB_SILENT_TEXT"; exit 0; fi
  area=${4:-0x0}
  f="$STUB_VHAL/$id@$area"
  if [ ! -f "$f" ]; then echo "No property $id"; exit 0; fi
  v=$(cat "$f")
  st='AVAILABLE(0x0)'
  if [ -f "$f.unavail" ]; then st='UNAVAILABLE(0x1)'; v=$(cat "$f.unavail"); fi
  if [ -f "$f.other" ]; then id=0x11400699; v=$(cat "$f.other"); fi
  if [ -f "$f.otherarea" ]; then area=0x10; v=$(cat "$f.otherarea"); fi
  printf 'HalPropValue{Property ID: P(%s), Area ID: A(%s), ElapsedRealtimeNanos: 1, Status: %s, Value: %s}\n' \
    "$id" "$area" "$st" "$v"
  # STUB_EXTRA_LINE: the reply carries a second line after the HalPropValue line.
  [ -n "$STUB_EXTRA_LINE" ] && echo "second line of the reply"
  ;;
set-property-value)
  printf 'STATE %s\n' "$(cat "$STUB_STATE" 2>/dev/null | tr '\n' '|')" >> "$STUB_CALLS"
  area=$4
  [ "$area" = 0 ] && area=0x0
  f="$STUB_VHAL/$id@$area"
  [ -f "$f" ] || exit 0
  if [ -n "$STUB_REFUSE" ] || [ -f "$f.refuse" ]; then
    echo "java.lang.IllegalArgumentException: refused"
    exit 255
  fi
  case $5 in
  true) v=TRUE ;;
  false) v=FALSE ;;
  *.*) v="$5 CELSIUS" ;;
  *) v=$(printf 'U(0x%x)' "$5") ;;
  esac
  # STUB_LATE: the set takes effect only at the next sleep, as a slow car_service would.
  if [ -n "$STUB_LATE" ]; then printf '%s' "$v" > "$f.next"; else printf '%s' "$v" > "$f"; fi
  ;;
esac
exit 0
"""

# The VHAL's process id: the file STUB_VHAL/pid; none, and the image gives no pid (the text is dumpsys's own).
STUB_DUMPSYS = r"""#!/bin/sh
[ "$1" = --pid ] || exit 1
if [ -s "$STUB_VHAL/pid" ]; then cat "$STUB_VHAL/pid"; echo; else echo "Can't find service: $2"; fi
"""

STUB_SYNC = r"""#!/bin/sh
echo "sync $(cat "$CAR_UNITS_DIR/units.txt.tmp" 2>/dev/null | wc -l)" >> "$STUB_CALLS"
"""

STUB_GETPROP = r"""#!/bin/sh
echo "getprop $*" >> "$STUB_CALLS"
case $1 in
sys.boot_completed) echo "${STUB_BOOT-1}" ;;
*) echo "" ;;
esac
"""

STUB_SETPROP = r"""#!/bin/sh
echo "setprop $*" >> "$STUB_CALLS"
"""

# The settings of Android, one file per name; STUB_SETTINGS_FAIL: while that file exists, a put fails and removes it.
STUB_SETTINGS = r"""#!/bin/sh
echo "settings $*" >> "$STUB_CALLS"
case "$1 $2" in
"get global") cat "$STUB_VHAL/global.$3" 2>/dev/null || echo null ;;
"put global")
  if [ -n "$STUB_SETTINGS_FAIL" ] && [ -f "$STUB_SETTINGS_FAIL" ]; then rm -f "$STUB_SETTINGS_FAIL"; exit 255; fi
  echo "$4" > "$STUB_VHAL/global.$3" ;;
esac
"""

STUB_LOG = r"""#!/bin/sh
echo "log $*" >> "$STUB_CALLS"
"""

# Between rounds: a value the test queued (id@area.next) becomes the VHAL's, as a change in the UI would; a flag the
# test marked with .drop is removed.
STUB_SLEEP = r"""#!/bin/sh
echo "sleep $*" >> "$STUB_CALLS"
for f in "$STUB_VHAL"/*.next; do
  [ -f "$f" ] || continue
  cat "$f" > "${f%.next}"
  rm -f "$f"
done
# id@area.next2: a value that lands only at the second sleep.
for f in "$STUB_VHAL"/*.next2; do
  [ -f "$f" ] || continue
  /bin/mv "$f" "${f%2}"
done
for f in "$STUB_VHAL"/*.drop; do
  [ -f "$f" ] || continue
  rm -f "${f%.drop}" "$f"
done
# STUB_NOSLEEP: the sleep itself is skipped (a test that keeps the script's own period).
[ -n "$STUB_NOSLEEP" ] && exit 0
exec /bin/sleep "$@"
"""

# STUB_MV_FAIL: while that file exists, the next mv fails and removes it.
STUB_MV = r"""#!/bin/sh
echo "mv $*" >> "$STUB_CALLS"
if [ -n "$STUB_MV_FAIL" ] && [ -f "$STUB_MV_FAIL" ]; then
  rm -f "$STUB_MV_FAIL"
  exit 1
fi
exec /bin/mv "$@"
"""

posix_only = pytest.mark.skipif(
    os.name != "posix" or shutil.which("sh") is None,
    reason="the script runs under a POSIX sh with stubs on PATH; Windows has neither",
)


class Rig:
    """The stubs, the stand-in VHAL and the stand-in /data/vendor/car_units of one run."""

    def __init__(self, tmp: Path) -> None:
        self.tmp = tmp
        self.bin = tmp / "bin"
        self.vhal = tmp / "vhal"
        self.state_dir = tmp / "data" / "vendor" / "car_units"
        self.state = self.state_dir / "units.txt"
        self.calls_file = tmp / "calls.txt"
        for d in (self.bin, self.vhal):
            d.mkdir(parents=True)
        for name, body in (("cmd", STUB_CMD), ("getprop", STUB_GETPROP), ("setprop", STUB_SETPROP),
                           ("log", STUB_LOG), ("mv", STUB_MV), ("sleep", STUB_SLEEP), ("dumpsys", STUB_DUMPSYS),
                           ("sync", STUB_SYNC), ("settings", STUB_SETTINGS)):
            p = self.bin / name
            p.write_bytes(body.encode())
            p.chmod(0o755)
        (self.vhal / "pid").write_text("409")
        (self.vhal / "global.boot_count").write_text("42\n")
        for key, value in DEFAULTS.items():
            self.put(key, value)

    def _vfile(self, key: str) -> Path:
        prop, _, area = key.partition(":")
        return self.vhal / ("%s@%s" % (prop, area or "0x0"))

    def put(self, key: str, shown: str) -> None:
        self._vfile(key).write_text(shown)

    def put_next(self, key: str, shown: str) -> None:
        Path(str(self._vfile(key)) + ".next").write_text(shown)

    def shown(self, key: str) -> str:
        return self._vfile(key).read_text()

    def flag(self, key: str, what: str, shown: str) -> None:
        """From now on a get of key replies `what` (unavail: an unavailable status; other: another property's id;
        otherarea: another area; refuse: a set of key is refused), showing `shown`."""
        Path(str(self._vfile(key)) + "." + what).write_text(shown)

    def flag_at_sleep(self, key: str, what: str, shown: str) -> None:
        """As flag, from the first sleep on."""
        Path(str(self._vfile(key)) + "." + what + ".next").write_text(shown)

    def drop_at_sleep(self, key: str, what: str) -> None:
        """The flag `what` of key is removed at the first sleep."""
        Path(str(self._vfile(key)) + "." + what + ".drop").write_text("")

    def write_state(self, text: str) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.state.write_bytes(text.encode())

    def env(self, rounds: Optional[int], poll: str, extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
        env = dict(os.environ)
        env.update({
            "PATH": "%s:%s" % (self.bin, env.get("PATH", "/usr/bin:/bin")),
            "STUB_CALLS": str(self.calls_file),
            "STUB_VHAL": str(self.vhal),
            "STUB_STATE": str(self.state),
            "CAR_UNITS_DIR": str(self.state_dir),
            "CAR_UNITS_POLL_S": poll,
        })
        if rounds is not None:
            env["CAR_UNITS_ROUNDS"] = str(rounds)
        env.update(extra or {})
        return env

    def run(self, rounds: int = 1, extra: Optional[Dict[str, str]] = None, cwd: Optional[Path] = None) -> None:
        proc = subprocess.run(["sh", str(SCRIPT)], env=self.env(rounds, "0", extra), capture_output=True,
                              timeout=60, cwd=str(cwd or self.tmp))
        assert proc.returncode == 0, proc.stderr.decode(errors="replace")

    def run_bounded(self, seconds: float, extra: Optional[Dict[str, str]] = None) -> None:
        """Run with no round limit and stop it after `seconds` (the script waits forever by design)."""
        proc = subprocess.Popen(["sh", str(SCRIPT)], env=self.env(None, "1", extra), stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, start_new_session=True)
        try:
            proc.wait(timeout=seconds)
        except subprocess.TimeoutExpired:
            pass
        finally:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait(timeout=10)

    def calls(self) -> List[str]:
        if not self.calls_file.exists():
            return []
        return self.calls_file.read_text().splitlines()

    def sets(self) -> List[str]:
        return [c for c in self.calls() if c.startswith("cmd car_service set-property-value ")]

    def saved(self) -> Dict[str, str]:
        out: Dict[str, str] = {}
        for line in self.state.read_text().splitlines():
            k, v = line.split(" ")
            out[k] = v
        return out


def _state_text(values: Dict[str, str]) -> str:
    return "".join("%s %s\n" % (k, values[k]) for k in KEYS if k in values)


def _set_call(key: str, value: str) -> str:
    prop, _, area = key.partition(":")
    return "cmd car_service set-property-value %s %s %s" % (prop, area or "0", value)


@pytest.fixture
def rig(tmp_path: Path) -> Rig:
    return Rig(tmp_path)


# --- the files as text ---------------------------------------------------------------------------------------------


def test_ids_copy_is_the_aidls() -> None:
    # The copy's own sums, against the hex the specification's property table names.
    assert [_hex(n) for n in IDS] == ["0x1140050e", "0x11400600", "0x11400601", "0x11400602", "0x11400603",
                                      "0x11200604", "0x11400605", "0x15600503"]


@pytest.mark.parametrize("path", [SCRIPT, RC], ids=["sh", "rc"])
def test_files_are_lf_only(path: Path) -> None:
    assert b"\r" not in path.read_bytes()


def test_script_has_no_bash_only_syntax() -> None:
    text = SCRIPT.read_text()
    code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    for bashism in ("[[", "local ", "function ", "$'", "<<<", "declare ", "${!", "source "):
        assert bashism not in code, bashism


def test_marker_is_set_in_one_place_to_one_or_zero() -> None:
    code = [line for line in SCRIPT.read_text().splitlines() if not line.lstrip().startswith("#")]
    marks = [line for line in code if "setprop" in line]
    assert len(marks) == 1
    assert marks[0].split() == ["setprop", '"$MARKER"', '"$1"']
    assert {line.split()[1] for line in code if line.split()[:1] == ["mark"]} == {"0", "1"}
    assert any(line.strip() == "MARKER=%s" % MARKER for line in code)


def test_defaults_are_the_state_path_and_the_poll() -> None:
    code = [line.strip() for line in SCRIPT.read_text().splitlines() if not line.lstrip().startswith("#")]
    assert "STATE_DIR=${CAR_UNITS_DIR:-/data/vendor/car_units}" in code
    assert "STATE=$STATE_DIR/units.txt" in code
    assert "POLL_S=${CAR_UNITS_POLL_S:-5}" in code


@posix_only
def test_script_parses_under_sh() -> None:
    proc = subprocess.run(["sh", "-n", str(SCRIPT)], capture_output=True)
    assert proc.returncode == 0, proc.stderr


def test_rc_starts_the_vendor_script_as_root_on_boot_completed() -> None:
    lines = [line.strip() for line in RC.read_text().splitlines() if line.strip() and not line.lstrip().startswith("#")]
    assert lines[0] == "service car_units_persist /system/bin/sh /vendor/bin/car_units_persist.sh"
    service = lines[1:lines.index("on property:sys.boot_completed=1")]
    assert "user root" in service
    assert "group root" in service
    assert "oneshot" in service
    assert "disabled" in service
    assert "seclabel u:r:shell:s0" in service
    assert lines[lines.index("on property:sys.boot_completed=1") + 1] == "start car_units_persist"


def test_rc_header_names_the_selinux_limit_of_the_avd_rehearsal() -> None:
    header = " ".join(line.lstrip("# ").strip() for line in RC.read_text().splitlines() if line.startswith("#"))
    assert "enforcing" in header
    assert "permissive" in header
    assert "not read" in header


def _readme_section() -> str:
    text = (ROOT / "sdv" / "aaos" / "README.md").read_text()
    start = text.index("## The units service (Pi 5)")
    end = text.index("\n## ", start + 1)
    return " ".join(text[start:end].split())


def test_readme_section_names_its_limits() -> None:
    section = _readme_section()
    assert "the script tests are skipped on windows" in section.lower()
    assert "set forms car_service accepts" in section
    assert "refused" in section
    assert "second start" in section
    assert "enforcing" in section
    # No figure: the poll period is named by its variable, not stated.
    assert not re.search(r"\b\d+ ?s\b", section)


# --- the parse and the save ----------------------------------------------------------------------------------------


@posix_only
def test_reads_every_key_once_per_round(rig: Rig) -> None:
    rig.run(rounds=1)
    gets = [c for c in rig.calls() if c.startswith("cmd car_service get-property-value ")]
    # The wait's one get, then one per key.
    wanted = ["cmd car_service get-property-value %s" % k.replace(":", " ") for k in KEYS]
    assert gets == ["cmd car_service get-property-value %s" % HVAC_UNITS] + wanted


@posix_only
def test_no_state_file_saves_the_defaults_canonical(rig: Rig) -> None:
    rig.run(rounds=1)
    assert rig.state.read_text() == _state_text(DEFAULTS_CANON)
    assert rig.sets() == []


@posix_only
def test_save_writes_a_temp_file_then_renames(rig: Rig) -> None:
    rig.run(rounds=1)
    tmp = str(rig.state) + ".tmp"
    moves = [c for c in rig.calls() if c.startswith("mv ")]
    assert moves and moves[-1].split()[-2:] == [tmp, str(rig.state)]
    assert not Path(tmp).exists()
    assert sorted(p.name for p in rig.state_dir.iterdir()) == ["units.txt"]


@posix_only
def test_save_on_change_between_rounds(rig: Rig) -> None:
    rig.put_next(DISTANCE, "KILOMETER(0x23)")
    rig.put_next(TEMP_R, "25.5 CELSIUS")
    rig.run(rounds=2)
    assert rig.saved() == dict(DEFAULTS_CANON, **{DISTANCE: "35", TEMP_R: "25.5"})
    assert len([c for c in rig.calls() if c.startswith("mv ")]) == 2


@posix_only
def test_no_rewrite_without_a_change(rig: Rig) -> None:
    rig.run(rounds=3)
    assert len([c for c in rig.calls() if c.startswith("mv ")]) == 1


@posix_only
def test_no_rewrite_after_a_restore_that_changed_nothing(rig: Rig) -> None:
    rig.write_state(_state_text(SAVED))
    rig.run(rounds=2)
    assert not any(c.startswith("mv ") for c in rig.calls())
    assert rig.state.read_text() == _state_text(SAVED)


@posix_only
def test_poll_period_defaults_to_five_seconds(rig: Rig) -> None:
    env = rig.env(2, "0", {"STUB_NOSLEEP": "1"})
    del env["CAR_UNITS_POLL_S"]
    proc = subprocess.run(["sh", str(SCRIPT)], env=env, capture_output=True, timeout=60, cwd=str(rig.tmp))
    assert proc.returncode == 0, proc.stderr.decode(errors="replace")
    assert [c for c in rig.calls() if c.startswith("sleep ")] == ["sleep 5"]


@posix_only
def test_a_bad_poll_period_falls_back_to_five(rig: Rig) -> None:
    env = rig.env(2, "abc", {"STUB_NOSLEEP": "1"})
    proc = subprocess.run(["sh", str(SCRIPT)], env=env, capture_output=True, timeout=60, cwd=str(rig.tmp))
    assert proc.returncode == 0, proc.stderr.decode(errors="replace")
    assert [c for c in rig.calls() if c.startswith("sleep ")] == ["sleep 5"]


@posix_only
def test_only_the_first_line_of_a_reply_is_read(rig: Rig) -> None:
    rig.run(rounds=1, extra={"STUB_EXTRA_LINE": "1"})
    assert rig.saved() == DEFAULTS_CANON


@posix_only
@pytest.mark.parametrize("key,shown,canon", [
    (HVAC_UNITS, "CELSIUS(0x30)", "48"),
    (SPEED, "1", "1"),
    (SPEED, "MILES_PER_HOUR(0x90)", "144"),
    (FUEL_CONS, "FALSE", "false"),
    (TEMP_L, "32.5 CELSIUS", "32.5"),
    (TEMP_L, "17.5 CELSIUS", "17.5"),
    (TEMP_L, "28.5 CELSIUS", "28.5"),
], ids=["named-hex", "bare-decimal", "named-hex-speed", "false", "temp-top", "temp-bottom", "temp-half"])
def test_parse_of_each_get_shape(rig: Rig, key: str, shown: str, canon: str) -> None:
    rig.put(key, shown)
    rig.run(rounds=1)
    assert rig.saved()[key] == canon


@posix_only
@pytest.mark.parametrize("key,shown", [
    (HVAC_UNITS, "KELVIN(0x32)"),
    (SPEED, "3"),
    (FUEL_CONS, "1"),
    (TEMP_L, "22.3 CELSIUS"),
    (TEMP_L, "33.0 CELSIUS"),
    (TEMP_L, "17.0 CELSIUS"),
    (TEMP_L, "22.5 FAHRENHEIT"),
    (TIRE, ""),
    (HVAC_UNITS, "WIDE(0x100000030)"),
], ids=["enum-outside", "speed-outside", "bool-as-int", "temp-off-grid", "temp-above", "temp-below", "temp-not-celsius", "empty",
        "hex-nine-digits"])
def test_invalid_current_value_is_not_saved(rig: Rig, key: str, shown: str) -> None:
    rig.put(key, shown)
    rig.run(rounds=1)
    assert key not in rig.saved()
    assert rig.saved() == {k: v for k, v in DEFAULTS_CANON.items() if k != key}


@posix_only
@pytest.mark.parametrize("key,what,shown", [
    (EV_BATTERY, "unavail", "KILOWATT_HOUR(0x65)"),
    (EV_BATTERY, "other", "KILOWATT_HOUR(0x65)"),
    (TEMP_L, "otherarea", "25.0 CELSIUS"),
], ids=["unavailable", "reply-for-another-property", "reply-for-another-area"])
def test_unreadable_key_keeps_the_line_saved_before(rig: Rig, key: str, what: str, shown: str) -> None:
    rig.write_state(_state_text(SAVED))
    # The reply shows an allowed value other than the saved one: only the status, the id or the area makes it
    # unreadable.
    # The flag is raised at the first sleep, after the restore has read every key back, so the key is not held.
    rig.flag_at_sleep(key, what, shown)
    rig.run(rounds=2)
    assert not any(" failed: " in c for c in _logs(rig))
    assert rig.saved() == SAVED


# --- the restore -----------------------------------------------------------------------------------------------------


@posix_only
def test_restore_sets_every_saved_value(rig: Rig) -> None:
    rig.write_state(_state_text(SAVED))
    rig.run(rounds=1)
    assert rig.sets() == [_set_call(k, SAVED[k]) for k in KEYS]
    assert rig.shown(HVAC_UNITS) == "U(0x30)"
    assert rig.shown(FUEL_CONS) == "FALSE"
    assert rig.shown(TEMP_L) == "22.5 CELSIUS"
    assert rig.saved() == SAVED


@posix_only
@pytest.mark.parametrize("key,value", [(k, v) for k in KEYS for v in ALLOWED[k]])
def test_every_allowed_value_is_restored(rig: Rig, key: str, value: str) -> None:
    rig.write_state("%s %s\n" % (key, value))
    rig.run(rounds=1)
    assert rig.sets() == [_set_call(key, value)]


@posix_only
def test_restore_comes_before_any_save(rig: Rig) -> None:
    text = _state_text(SAVED)
    rig.write_state(text)
    rig.run(rounds=2)
    states = [c for c in rig.calls() if c.startswith("STATE ")]
    assert len(states) == len(KEYS)
    # At every set the file is still the file as it was before the run: no save came first.
    assert set(states) == {"STATE " + text.replace("\n", "|")}
    assert rig.saved() == SAVED


@posix_only
def test_marker_set_once_after_the_last_set(rig: Rig) -> None:
    rig.write_state(_state_text(SAVED))
    rig.run(rounds=2)
    calls = rig.calls()
    marks = [i for i, c in enumerate(calls) if c.startswith("setprop ")]
    assert [calls[i] for i in marks] == ["setprop %s 1" % MARKER]
    last_set = max(i for i, c in enumerate(calls) if c.startswith("cmd car_service set-property-value "))
    assert marks[0] > last_set
    # Before round one: the first get of the first key after the last set (and its read back) is round one's.
    units_gets = [i for i, c in enumerate(calls) if c == "cmd car_service get-property-value %s" % HVAC_UNITS]
    round_one = min(i for i in units_gets if i > last_set)
    assert marks[0] < round_one


def _told(rig: Rig) -> List[str]:
    """What the app was told of the restore pass, in order."""
    return [c.split()[-1] for c in rig.calls() if c.startswith("settings put global sdv_units_restored ")]


@posix_only
def test_the_app_is_told_not_restored_before_the_first_set_and_the_boot_after_the_last(rig: Rig) -> None:
    rig.write_state(_state_text(SAVED))
    (rig.vhal / "global.sdv_units_restored").write_text("42\n")      # left by a script that ran before in this boot
    rig.run(rounds=3)
    calls = rig.calls()
    sets = [i for i, c in enumerate(calls) if c.startswith("cmd car_service set-property-value ")]
    assert _told(rig) == ["0", "42"]
    assert calls.index("settings put global sdv_units_restored 0") < sets[0]
    assert calls.index("settings put global sdv_units_restored 42") > sets[-1]


@posix_only
@pytest.mark.parametrize("boot", ["", "null", "0", "x1"])
def test_without_a_boot_count_the_app_is_never_told_restored(rig: Rig, boot: str) -> None:
    (rig.vhal / "global.boot_count").write_text(boot + "\n")
    rig.run(rounds=2)
    assert set(_told(rig)) == {"0"} and _marks(rig) == ["1"]


@posix_only
def test_a_telling_that_failed_is_done_again_at_the_next_round(rig: Rig) -> None:
    fail = rig.tmp / "fail"
    fail.write_text("")
    rig.run(rounds=2, extra={"STUB_SETTINGS_FAIL": str(fail)})
    assert _told(rig)[-1] == "42" and _marks(rig) == ["1"]
    assert (rig.vhal / "global.sdv_units_restored").read_text() == "42\n"


@posix_only
def test_marker_set_with_no_state_file(rig: Rig) -> None:
    rig.run(rounds=1)
    assert [c for c in rig.calls() if c.startswith("setprop ")] == ["setprop %s 1" % MARKER]


@posix_only
@pytest.mark.parametrize("bad", [
    "0x11400699 48",
    HVAC_UNITS + " 50",
    HVAC_UNITS + " 0x30",
    HVAC_UNITS + " 048",
    HVAC_UNITS,
    HVAC_UNITS + " 48 48",
    "",
    "   ",
    HVAC_UNITS + " 48\r",
    FUEL_CONS + " 1",
    FUEL_CONS + " TRUE",
    TEMP_L + " 22.3",
    TEMP_L + " 33.0",
    TEMP_L + " 17.0",
    TEMP_L + " 16.5",
    TEMP_L + " 33.5",
    TEMP_L + " -18.0",
    TEMP_L + " 017.5",
    TEMP_L + " 22.5.5",
    TEMP + " 22.5",
    TEMP + ":0x10 22.5",
    SPEED + " 3",
    SPEED + " 0",
    "* 48",
    DISTANCE + " 37",
    FUEL_VOLUME + " 67",
    TIRE + " 115",
    EV_BATTERY + " 97",
    TEMP_L + " 22.",
    TEMP_L + " .5",
], ids=["unknown-id", "enum-outside", "hex-value", "leading-zero", "truncated", "three-fields", "empty", "blank",
        "carriage-return", "bool-as-int", "bool-upper", "temp-off-grid", "temp-above", "temp-below", "temp-16-5", "temp-33-5",
        "temp-negative", "temp-leading-zero", "temp-two-dots", "temp-no-area", "temp-row-2", "speed-outside",
        "speed-zero", "glob", "distance-outside", "fuel-volume-outside", "tire-outside", "ev-outside",
        "temp-trailing-dot", "temp-leading-dot"])
def test_bad_line_is_skipped_and_the_rest_restored(rig: Rig, bad: str) -> None:
    good = DISTANCE + " 35"
    rig.write_state("%s\n%s\n" % (bad, good))
    rig.run(rounds=1)
    assert rig.sets() == [_set_call(DISTANCE, "35")]
    assert rig.shown(HVAC_UNITS) == DEFAULTS[HVAC_UNITS]
    assert rig.shown(TEMP_L) == DEFAULTS[TEMP_L]
    assert any(c.startswith("log -t car_units_persist ") and "skip" in c for c in rig.calls())


@posix_only
@pytest.mark.parametrize("key", [HVAC_UNITS, DISTANCE, FUEL_VOLUME, TIRE, EV_BATTERY, SPEED])
def test_every_code_outside_the_allowed_set_is_skipped(rig: Rig, key: str) -> None:
    rig.write_state("".join("%s %d\n" % (key, n) for n in range(0, 301) if str(n) not in ALLOWED[key]))
    rig.run(rounds=1)
    assert rig.sets() == []


@posix_only
def test_duplicate_key_first_line_wins(rig: Rig) -> None:
    rig.write_state("%s 48\n%s 49\n" % (HVAC_UNITS, HVAC_UNITS))
    rig.run(rounds=1)
    assert rig.sets() == [_set_call(HVAC_UNITS, "48")]


@posix_only
def test_last_line_without_newline_is_restored(rig: Rig) -> None:
    rig.write_state("%s 35\n%s 48" % (DISTANCE, HVAC_UNITS))
    rig.run(rounds=1)
    assert rig.sets() == [_set_call(DISTANCE, "35"), _set_call(HVAC_UNITS, "48")]


@posix_only
def test_temperature_in_other_spellings_set_on_the_grid(rig: Rig) -> None:
    rig.write_state("%s 22\n%s 21.50\n" % (TEMP_L, TEMP_R))
    rig.run(rounds=1)
    assert rig.sets() == [_set_call(TEMP_L, "22.0"), _set_call(TEMP_R, "21.5")]


@posix_only
def test_a_glob_in_the_file_is_not_expanded(rig: Rig) -> None:
    # The working directory holds one file named as an allowed value: an expanded `*` would read as that value.
    cwd = rig.tmp / "cwd"
    cwd.mkdir()
    (cwd / "48").write_text("")
    rig.write_state(HVAC_UNITS + " *\n")
    rig.run(rounds=1, cwd=cwd)
    assert rig.sets() == []
    assert rig.shown(HVAC_UNITS) == DEFAULTS[HVAC_UNITS]


@posix_only
def test_failed_save_is_tried_again_next_round(rig: Rig) -> None:
    flag = rig.tmp / "mv-fail"
    flag.write_text("")
    rig.run(rounds=2, extra={"STUB_MV_FAIL": str(flag)})
    assert not flag.exists()
    assert rig.saved() == DEFAULTS_CANON
    assert any(c == "log -t car_units_persist save failed" for c in rig.calls())


# --- a restore that car_service does not take ------------------------------------------------------------------------


def _logs(rig: Rig) -> List[str]:
    return [c for c in rig.calls() if c.startswith("log -t car_units_persist ")]


@posix_only
def test_refused_set_keeps_the_saved_line_and_logs_failed(rig: Rig) -> None:
    rig.write_state(_state_text(SAVED))
    rig.flag(FUEL_CONS, "refuse", "")
    rig.run(rounds=3)
    assert rig.shown(FUEL_CONS) == DEFAULTS[FUEL_CONS]
    assert rig.saved() == SAVED
    logs = _logs(rig)
    assert any(("restore of %s failed" % FUEL_CONS) in c for c in logs)
    assert not any(("restored %s " % FUEL_CONS) in c for c in logs)
    assert any(c.endswith("restored %s 48" % HVAC_UNITS) for c in logs)


@posix_only
def test_every_set_refused_leaves_the_file_as_it_was(rig: Rig) -> None:
    text = _state_text(SAVED)
    rig.write_state(text)
    rig.run(rounds=3, extra={"STUB_REFUSE": "1"})
    assert rig.state.read_text() == text
    assert not any(c.startswith("mv ") for c in rig.calls())
    assert len([c for c in _logs(rig) if " failed: " in c]) == len(KEYS)
    # The marker still ends the pass, so a reader of it is never held up by a refused set.
    assert [c for c in rig.calls() if c.startswith("setprop ")] == ["setprop %s 1" % MARKER]


@posix_only
@pytest.mark.parametrize("rounds", [1, 2, 3])
def test_late_set_keeps_the_saved_file(rig: Rig, rounds: int) -> None:
    # Each set shows only at the next sleep: the read just after it, and round one's, still show the boot default.
    text = _state_text(SAVED)
    rig.write_state(text)
    rig.run(rounds=rounds, extra={"STUB_LATE": "1"})
    assert rig.state.read_text() == text
    assert not any(c.startswith("mv ") for c in rig.calls())
    if rounds > 1:
        assert rig.shown(TEMP_L) == "22.5 CELSIUS"
        assert any(c.endswith("restored %s 22.5 (late)" % TEMP_L) for c in _logs(rig))


@posix_only
def test_restore_survives_a_cmd_that_reads_its_stdin(rig: Rig) -> None:
    # A cmd that reads its stdin must not eat the rest of the state file (the loop reads the file on fd 3).
    rig.write_state(_state_text(SAVED))
    rig.run(rounds=2, extra={"STUB_EAT_STDIN": "1"})
    assert rig.sets() == [_set_call(k, SAVED[k]) for k in KEYS]
    assert rig.saved() == SAVED


@posix_only
def test_late_release_then_a_pick_of_the_default_is_saved(rig: Rig) -> None:
    # TIRE is refused at the restore, reads the saved value at the first sleep (a late release), and the user then
    # picks the boot default at the second: the change must be saved, so the key is no longer held.
    rig.write_state(_state_text(SAVED))
    rig.flag(TIRE, "refuse", "")
    rig.put_next(TIRE, "PSI(0x70)")
    Path(str(rig._vfile(TIRE)) + ".next2").write_text(DEFAULTS[TIRE])
    rig.run(rounds=3)
    assert rig.saved()[TIRE] == "113"


@posix_only
def test_change_after_a_failed_restore_then_the_default_is_saved(rig: Rig) -> None:
    # TIRE is refused at the restore (held on the boot default); the user picks BAR at the first sleep and the boot
    # default at the second: both changes must be saved, so the key is no longer held after the first.
    rig.write_state(_state_text(SAVED))
    rig.flag(TIRE, "refuse", "")
    rig.put_next(TIRE, "BAR(0x72)")
    Path(str(rig._vfile(TIRE)) + ".next2").write_text(DEFAULTS[TIRE])
    rig.run(rounds=3)
    assert rig.saved()[TIRE] == "113"


@posix_only
def test_held_key_released_by_a_real_change(rig: Rig) -> None:
    rig.write_state(_state_text(SAVED))
    rig.flag(TIRE, "refuse", "")
    rig.put_next(TIRE, "BAR(0x72)")
    rig.run(rounds=2)
    assert rig.saved() == dict(SAVED, **{TIRE: "114"})


@posix_only
def test_held_key_unreadable_after_the_set_holds_the_first_value_read(rig: Rig) -> None:
    # The set is refused and the key reads unavailable until the first sleep; then it reads the boot default.
    rig.write_state(_state_text(SAVED))
    rig.flag(TIRE, "refuse", "")
    rig.flag(TIRE, "unavail", DEFAULTS[TIRE])
    rig.drop_at_sleep(TIRE, "unavail")
    rig.run(rounds=3)
    assert rig.shown(TIRE) == DEFAULTS[TIRE]
    assert rig.saved() == SAVED
    assert any(("restore of %s failed: set 112, reads nothing" % TIRE) in c for c in _logs(rig))


@posix_only
def test_unreadable_held_key_released_by_a_real_change(rig: Rig) -> None:
    # TIRE is refused and reads unavailable until the first sleep (held with nothing read), then reads the boot
    # default, and the user picks BAR at the second sleep: the change must be saved.
    rig.write_state(_state_text(SAVED))
    rig.flag(TIRE, "refuse", "")
    rig.flag(TIRE, "unavail", DEFAULTS[TIRE])
    rig.drop_at_sleep(TIRE, "unavail")
    Path(str(rig._vfile(TIRE)) + ".next2").write_text("BAR(0x72)")
    rig.run(rounds=3)
    assert rig.saved() == dict(SAVED, **{TIRE: "114"})


# --- the waits -------------------------------------------------------------------------------------------------------


@posix_only
@pytest.mark.parametrize("boot", ["0", ""], ids=["zero", "empty"])
def test_nothing_before_boot_completed(rig: Rig, boot: str) -> None:
    # Android's sys.boot_completed is empty until the boot is done, not 0.
    rig.write_state(_state_text(SAVED))
    rig.run_bounded(2.5, {"STUB_BOOT": boot})
    calls = rig.calls()
    assert any(c == "getprop sys.boot_completed" for c in calls)
    assert not any(c.startswith("cmd ") or c.startswith("setprop ") for c in calls)
    assert rig.state.read_text() == _state_text(SAVED)


@posix_only
@pytest.mark.parametrize("silent", [{"STUB_SILENT": "1"}, {"STUB_SILENT_TEXT": "Failure calling service car_service"}],
                         ids=["no-output", "error-text"])
def test_no_restore_and_no_marker_while_car_service_is_silent(rig: Rig, silent: Dict[str, str]) -> None:
    rig.write_state(_state_text(SAVED))
    rig.run_bounded(2.5, silent)
    calls = rig.calls()
    assert any(c.startswith("cmd car_service get-property-value ") for c in calls)
    assert rig.sets() == []
    assert not any(c.startswith("setprop ") or c.startswith("mv ") for c in calls)
    assert rig.state.read_text() == _state_text(SAVED)


@posix_only
def test_state_directory_created(rig: Rig) -> None:
    assert not rig.state_dir.exists()
    rig.run(rounds=1)
    assert rig.state.is_file()


# --- a VHAL that restarts without a reboot ----------------------------------------------------------------------------

def _marks(rig: Rig) -> List[str]:
    return [c.split()[-1] for c in rig.calls() if c.startswith("setprop ")]


def _defaults_at_sleep(rig: Rig, nth: str) -> None:
    for key, shown in DEFAULTS.items():
        Path(str(rig._vfile(key)) + nth).write_text(shown)


@posix_only
@pytest.mark.parametrize("down_between", [False, True])
def test_a_restarted_vhal_is_restored_and_its_defaults_are_never_saved(rig: Rig, down_between: bool) -> None:
    rig.write_state(_state_text(SAVED))
    (rig.vhal / "pid").write_text("409")
    if down_between:                                     # the first sleep: no pid; the second: a new one
        (rig.vhal / "pid.next").write_text("")
        (rig.vhal / "pid.next2").write_text("977")
    else:
        (rig.vhal / "pid.next").write_text("977")
    _defaults_at_sleep(rig, ".next")
    rig.run(rounds=5)
    assert rig.saved() == SAVED
    assert not any(c.startswith("mv ") for c in rig.calls())
    assert _marks(rig) == ["1", "0", "1"]
    assert _told(rig) == ["0", "42", "0", "42"]
    assert len(rig.sets()) == 2 * len(KEYS)
    assert {k: rig.shown(k) for k in (DISTANCE, SPEED)} == {DISTANCE: "U(0x23)", SPEED: "U(0x91)"}


@posix_only
@pytest.mark.parametrize("saved", [True, False])
def test_without_a_process_id_nothing_is_saved(rig: Rig, saved: bool) -> None:
    (rig.vhal / "pid").write_text("")
    if saved:
        rig.write_state(_state_text(SAVED))
    _defaults_at_sleep(rig, ".next")                     # a restart inside one round: every read answers
    rig.run(rounds=5)
    assert (rig.saved() == SAVED) if saved else not rig.state.exists()
    assert _marks(rig) == ["1"] and not any(c.startswith("mv ") for c in rig.calls())
    assert len([ln for ln in _logs(rig) if "no process id" in ln]) == 1


@posix_only
@pytest.mark.parametrize("text", ["", "\n", "\0\0\0\0"])
def test_an_empty_saved_file_is_no_saved_state_until_a_change(rig: Rig, text: str) -> None:
    rig.write_state(text)
    rig.run(rounds=2)
    assert rig.state.read_text() == text                 # the boot defaults are not made the saved state
    assert any("not a saved state" in ln for ln in _logs(rig))
    rig.put_next(DISTANCE, "KILOMETER(0x23)")
    rig.run(rounds=3)
    assert rig.saved() == dict(DEFAULTS_CANON, **{DISTANCE: "35"})


@posix_only
def test_the_temp_file_is_synced_before_the_rename(rig: Rig) -> None:
    rig.run(rounds=1)
    got = [c.split()[0:2] if c.startswith("sync") else ["mv"] for c in rig.calls() if c.startswith(("sync ", "mv "))]
    assert got == [["sync", str(len(KEYS))], ["mv"], ["sync", "0"]]


@posix_only
def test_a_change_after_a_restart_is_saved(rig: Rig) -> None:
    rig.write_state(_state_text(SAVED))
    (rig.vhal / "pid").write_text("409")
    (rig.vhal / "pid.next").write_text("977")
    _defaults_at_sleep(rig, ".next")
    Path(str(rig._vfile(TEMP_L)) + ".next2").write_text("30.0 CELSIUS")
    rig.run(rounds=5)
    assert rig.saved() == dict(SAVED, **{TEMP_L: "30.0"})


@posix_only
def test_one_unanswered_question_for_the_process_id_restores_nothing(rig: Rig) -> None:
    rig.write_state(_state_text(SAVED))
    (rig.vhal / "pid").write_text("409")
    (rig.vhal / "pid.next").write_text("")
    (rig.vhal / "pid.next2").write_text("409")
    rig.run(rounds=5)
    assert len(rig.sets()) == len(KEYS) and _marks(rig) == ["1", "0", "1"]
