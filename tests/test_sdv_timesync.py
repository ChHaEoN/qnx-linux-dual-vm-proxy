"""Static and stand-in tests of sdv/timesync (no QEMU, Docker or chrony needed).

The gate runs here against a stand-in `chronyc` that only records its calls.
Addresses are documentation values (192.0.2.0/24).
"""
from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
TS = ROOT / "sdv" / "timesync"
GATE = TS / "guest" / "sdv-time-gate.sh"
SH = shutil.which("sh")
needs_sh = pytest.mark.skipif(SH is None, reason="needs a POSIX sh")


def _conf_lines(path: Path) -> list[str]:
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            out.append(line)
    return out


def _words(path: Path) -> list[str]:
    return [ln.split()[0] for ln in _conf_lines(path)]


# --- the confs -------------------------------------------------------------------

def test_guest_conf_has_no_step_and_serves_nobody() -> None:
    lines = _conf_lines(TS / "guest" / "chrony.conf.in")
    words = [ln.split()[0] for ln in lines]
    for banned in ("makestep", "allow", "local", "pool", "rtcsync"):
        assert banned not in words
    assert "sourcedir /data/chrony/sources" in lines
    assert "maxchange 1000 1 3" in lines
    assert "maxslewrate 200" in lines
    assert "port 0" in lines
    assert "cmdport 0" in lines
    assert "driftfile /data/chrony/drift" in lines


def test_guest_conf_holds_no_address_and_no_placeholder() -> None:
    text = (TS / "guest" / "chrony.conf.in").read_text(encoding="utf-8")
    words = _words(TS / "guest" / "chrony.conf.in")
    assert "@" not in text
    for banned in ("server", "peer", "pool"):
        assert banned not in words
    assert not re.search(r"\b\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}\b", text)


# --- the unit ----------------------------------------------------------------------

def test_unit_orders_before_the_services_that_read_the_clock() -> None:
    text = (TS / "guest" / "sdv-time-gate.service").read_text(encoding="utf-8")
    assert re.search(r"^After=chrony\.service$", text, re.M)
    assert re.search(r"^PartOf=chrony\.service$", text, re.M)
    before = re.search(r"^Before=(.*)$", text, re.M)
    assert before is not None
    for unit in ("ota-reconcile.service", "sdv-databroker.service", "sdv-ota.service"):
        assert unit in before.group(1).split()
    assert "Type=oneshot" in text
    assert "RemainAfterExit=yes" in text
    assert re.search(r"^TimeoutStartSec=\d+$", text, re.M)
    # no hard dependency from the services on the gate is made here, and none on the gate failing
    assert "Requires=" not in text


# --- the gate against a stand-in chronyc --------------------------------------------

STUB = """#!/bin/sh
echo "$*" >>"$STUB_LOG"
case "$1" in
    waitsync) exit "${STUB_WAITSYNC_RC:-0}" ;;
    makestep) exit "${STUB_MAKESTEP_RC:-0}" ;;
esac
exit 0
"""


def _gate(tmp_path: Path, args: list[str], *, waitsync: int = 0, makestep: int = 0,
          state: str | None = None) -> tuple[subprocess.CompletedProcess[str], list[str], str | None]:
    stub = tmp_path / "chronyc"
    stub.write_text(STUB, encoding="utf-8", newline="\n")
    stub.chmod(stub.stat().st_mode | stat.S_IXUSR)
    log = tmp_path / "calls.log"
    log.write_text("", encoding="utf-8")
    sdir = tmp_path / "run"
    if state is not None:
        sdir.mkdir(exist_ok=True)
        (sdir / "state").write_text(state + "\n", encoding="utf-8")
    env = dict(os.environ)
    env.update({
        "SDV_TIME_CHRONYC": stub.as_posix(),
        "SDV_TIME_STATE_DIR": sdir.as_posix(),
        "STUB_LOG": log.as_posix(),
        "STUB_WAITSYNC_RC": str(waitsync),
        "STUB_MAKESTEP_RC": str(makestep),
    })
    assert SH is not None
    cp = subprocess.run([SH, GATE.as_posix(), *args], env=env, capture_output=True, text=True, timeout=60)
    calls = [ln for ln in log.read_text(encoding="utf-8").splitlines() if ln]
    sf = sdir / "state"
    word = sf.read_text(encoding="utf-8").strip() if sf.exists() else None
    return cp, calls, word


SERVER = ["--server", "192.0.2.3", "192.0.2.5"]


@needs_sh
def test_server_with_a_source_steps_once_then_serves(tmp_path: Path) -> None:
    cp, calls, word = _gate(tmp_path, SERVER)
    assert cp.returncode == 0
    assert word == "network"
    verbs = [c.split()[0] for c in calls]
    assert verbs == ["waitsync", "makestep", "local", "allow", "allow"]
    # nothing is served before the step
    assert verbs.index("makestep") < verbs.index("allow")
    assert calls[2] == "local stratum 10"
    assert calls[3:] == ["allow 192.0.2.3", "allow 192.0.2.5"]
    assert "allow all" not in " ".join(calls)


@needs_sh
def test_server_without_a_source_does_not_step_and_serves(tmp_path: Path) -> None:
    cp, calls, word = _gate(tmp_path, SERVER, waitsync=1)
    assert cp.returncode == 0
    assert word == "own"
    verbs = [c.split()[0] for c in calls]
    assert "makestep" not in verbs
    assert verbs == ["waitsync", "local", "allow", "allow"]


@needs_sh
def test_server_failed_step_is_not_network(tmp_path: Path) -> None:
    cp, calls, word = _gate(tmp_path, SERVER, makestep=1)
    assert cp.returncode == 0
    assert word == "own"


@needs_sh
def test_server_restart_serves_again_without_a_step(tmp_path: Path) -> None:
    cp, calls, word = _gate(tmp_path, SERVER, state="network")
    assert cp.returncode == 0
    assert word == "network"
    verbs = [c.split()[0] for c in calls]
    assert verbs == ["local", "allow", "allow"]


@needs_sh
def test_server_restart_after_own_never_steps(tmp_path: Path) -> None:
    cp, calls, word = _gate(tmp_path, SERVER, state="own")
    assert word == "own"
    assert "makestep" not in [c.split()[0] for c in calls]
    assert "waitsync" not in [c.split()[0] for c in calls]


@needs_sh
def test_follower_steps_once_and_serves_nobody(tmp_path: Path) -> None:
    cp, calls, word = _gate(tmp_path, ["--follower"])
    assert cp.returncode == 0
    assert word == "orin"
    verbs = [c.split()[0] for c in calls]
    assert verbs == ["waitsync", "makestep"]


@needs_sh
def test_follower_without_the_orin_ends_with_none_and_exit_0(tmp_path: Path) -> None:
    cp, calls, word = _gate(tmp_path, ["--follower"], waitsync=1)
    assert cp.returncode == 0
    assert word == "none"
    assert "makestep" not in [c.split()[0] for c in calls]


@needs_sh
def test_follower_restart_does_not_step_but_again_does(tmp_path: Path) -> None:
    cp, calls, word = _gate(tmp_path, ["--follower"], state="none")
    assert word == "none"
    assert calls == []
    cp, calls, word = _gate(tmp_path, ["--follower", "--again"], state="none")
    assert word == "orin"
    assert [c.split()[0] for c in calls] == ["waitsync", "makestep"]


@needs_sh
def test_gate_survives_a_missing_chronyc(tmp_path: Path) -> None:
    env = dict(os.environ)
    env["SDV_TIME_CHRONYC"] = (tmp_path / "no-such-chronyc").as_posix()
    env["SDV_TIME_STATE_DIR"] = (tmp_path / "run").as_posix()
    assert SH is not None
    cp = subprocess.run([SH, GATE.as_posix(), "--follower"], env=env, capture_output=True, text=True, timeout=60)
    assert cp.returncode == 0
    assert (tmp_path / "run" / "state").read_text(encoding="utf-8").strip() == "none"


@needs_sh
@pytest.mark.parametrize("args", [
    [], ["--server"], ["--server", "192.0.2.3"], ["--server", "name", "192.0.2.5"],
    ["--follower", "--server", "x"], ["--again"], ["--server", "192.0.2.3", "192.0.2.5", "--again"], ["--bogus"],
])
def test_gate_refuses_a_wrong_command_line(tmp_path: Path, args: list[str]) -> None:
    cp, calls, word = _gate(tmp_path, args)
    assert cp.returncode == 2
    assert calls == []
    assert word is None


def test_gate_prints_no_digits_of_a_clock() -> None:
    # words only: the script has no date, no offset print
    text = GATE.read_text(encoding="utf-8")
    assert "date " not in text and "tracking" not in text


# --- the other confs ---------------------------------------------------------------

def test_orin_conf_has_no_step_and_no_serving() -> None:
    lines = _conf_lines(TS / "orin" / "chrony.conf.in")
    words = [ln.split()[0] for ln in lines]
    for banned in ("makestep", "allow", "local", "server", "peer"):
        assert banned not in words
    for must in ("rtcsync", "maxslewrate 200", "bindaddress @SWITCH_ADDR@", "cmdport 0"):
        assert must in lines
    assert any(w == "pool" for w in words)
    # the link may be absent when chronyd starts: SO_BINDTODEVICE would fail then
    assert "binddevice" not in words and "@SWITCH_IF@" not in (TS / "orin" / "chrony.conf.in").read_text(encoding="utf-8")


def test_orin_daemon_options() -> None:
    lines = _conf_lines(TS / "orin" / "chronyd.default")
    assert lines == ['DAEMON_OPTS="-F 1"']
    # none of these may set the clock at a chronyd start: the gate is the only step
    opts = lines[0].split("=", 1)[1].strip('"').split()
    for banned in ("-s", "-q", "-Q"):
        assert banned not in opts


def test_qnx_conf() -> None:
    lines = _conf_lines(TS / "qnx" / "ntp.conf.in")
    assert "server @ORIN_ADDR@ iburst minpoll 4 maxpoll 6" in lines
    assert "tinker panic 600" in lines
    assert "interface ignore all" in lines
    assert "interface listen @HOST_ADDR@" in lines
    assert "restrict default ignore" in lines
    assert "restrict @ORIN_ADDR@ nomodify notrap noquery" in lines
    assert "restrict 127.0.0.1" in lines
    assert sum(1 for ln in lines if ln.startswith("server ")) == 1


def test_package_files_hold_no_address_or_status_words() -> None:
    ip = re.compile(r"\b\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}\b")
    for p in TS.rglob("*"):
        if not p.is_file():
            continue
        text = p.read_text(encoding="utf-8")
        for m in ip.findall(text):
            assert m in ("127.0.0.1",), (p, m)
        assert "\r" not in text, p


def test_readme_is_short_and_says_what_it_does_not_show() -> None:
    text = (TS / "README.md").read_text(encoding="utf-8")
    assert len(text.splitlines()) < 80
    assert "What it does not show" in text
    lowered = text.lower()
    assert "public" not in lowered and "private" not in lowered


def test_scripts_are_posix_and_executable_in_git_sense() -> None:
    for p in (GATE, TS / "aaos-time.sh", TS / "time-check.sh", TS / "install-orin.sh"):
        first = p.read_text(encoding="utf-8").splitlines()[0]
        assert first == "#!/bin/sh"
        body = p.read_text(encoding="utf-8")
        assert "bash" not in body.split("\n", 1)[1] or "bash" in "# "  # no bashisms named
        assert "[[ " not in body
        assert "date -s" not in body and "hwclock" not in body


# --- stand-ins for aaos-time.sh and time-check.sh ------------------------------------

def _exe(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8", newline="\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


def _run(script: Path, args: list[str], env_extra: dict[str, str], stdin: str = "") -> subprocess.CompletedProcess[str]:
    assert SH is not None
    env = dict(os.environ)
    env.update(env_extra)
    return subprocess.run([SH, script.as_posix(), *args], env=env, input=stdin, capture_output=True, text=True, timeout=60)


ADB = """#!/bin/sh
echo "serial=$ANDROID_SERIAL $*" >>"$ADB_LOG"
case "$1 $2" in
    "shell date") [ -n "$ADB_DOWN" ] && exit 1; cat "$ADB_CLOCK" ;;
    "shell cmd") if [ -n "$ADB_SETS" ]; then echo $5 | sed 's/000$//' >"$ADB_CLOCK"; fi ;;
esac
exit 0
"""
DATE = "#!/bin/sh\necho 1800000000\n"


def _aaos(tmp_path: Path, args: list[str], *, device: str = "1800000001", state: bool = True, sink: bool = False,
          sets: bool = True, down: bool = False) -> tuple[subprocess.CompletedProcess[str], str]:
    adb = _exe(tmp_path / "adb", ADB)
    date = _exe(tmp_path / "date", DATE)
    ps = _exe(tmp_path / "ps", "#!/bin/sh\n" + ("echo python vhal_sink.py\n" if sink else "echo init\n"))
    (tmp_path / "clock").write_text(device + "\r\n", encoding="utf-8")
    (tmp_path / "adb.log").write_text("", encoding="utf-8")
    sdir = tmp_path / "run"
    sdir.mkdir(exist_ok=True)
    if state:
        (sdir / "state").write_text("network\n", encoding="utf-8")
    env = {
        "SDV_TIME_ORIN_ADB": adb.as_posix(), "SDV_TIME_DATE": date.as_posix(), "SDV_TIME_PS": ps.as_posix(),
        "SDV_TIME_STATE_DIR": sdir.as_posix(), "ADB_LOG": (tmp_path / "adb.log").as_posix(),
        "ADB_CLOCK": (tmp_path / "clock").as_posix(), "ADB_SETS": "1" if sets else "", "ADB_DOWN": "1" if down else "",
    }
    cp = _run(TS / "aaos-time.sh", args, env)
    return cp, (tmp_path / "adb.log").read_text(encoding="utf-8")


@needs_sh
def test_aaos_time_within_two_seconds_changes_nothing(tmp_path: Path) -> None:
    cp, log = _aaos(tmp_path, ["--serial", "S1"])
    assert cp.stdout.strip() == "near" and cp.returncode == 0
    assert "cmd alarm" not in log
    assert "serial=S1" in log


@needs_sh
def test_aaos_time_sets_the_clock_when_far_and_reads_back(tmp_path: Path) -> None:
    cp, log = _aaos(tmp_path, ["--serial", "S1"], device="1700000000")
    assert cp.stdout.strip() == "near" and cp.returncode == 0
    assert "shell cmd alarm set-time 1800000000000" in log
    assert "auto_time" not in log and "settings" not in log
    assert log.count("shell date") == 2


@needs_sh
def test_aaos_time_says_far_when_the_set_does_not_take(tmp_path: Path) -> None:
    cp, log = _aaos(tmp_path, ["--serial", "S1"], device="1700000000", sets=False)
    assert cp.stdout.strip() == "far" and cp.returncode == 1


@needs_sh
def test_aaos_time_unreachable(tmp_path: Path) -> None:
    cp, log = _aaos(tmp_path, ["--serial", "S1"], down=True)
    assert cp.stdout.strip() == "unreachable" and cp.returncode == 1


@needs_sh
@pytest.mark.parametrize("kw,args", [
    ({}, []), ({"state": False}, ["--serial", "S1"]), ({"sink": True}, ["--serial", "S1"]),
])
def test_aaos_time_refusals_touch_nothing(tmp_path: Path, kw: dict[str, bool], args: list[str]) -> None:
    cp, log = _aaos(tmp_path, args, device="1700000000", **kw)
    assert cp.returncode == 2
    assert "refused" in cp.stderr or "usage" in cp.stderr
    assert log == ""


TRACK_OK = "C0000201,192.0.2.1,3,1800000000.0,0.000010,0.000001,0.0001,1.0,0.0,0.01,0.001,0.01,16.0,Normal\n"
TRACK_LOCAL = "7F7F0101,,10,1800000000.0,0.000010,0.000001,0.0001,1.0,0.0,0.01,0.001,0.01,16.0,Normal\n"
TRACK_SLEWING = "C0000201,192.0.2.1,3,1800000000.0,2.5,0.000001,0.0001,1.0,0.0,0.01,0.001,0.01,16.0,Normal\n"
TRACK_NONE = "00000000,,0,0.0,0.0,0.0,0.0,0.0,0.0,0.0,0.0,0.0,0.0,Not synchronised\n"


def _check(tmp_path: Path, args: list[str], *, track: str = TRACK_OK, state: str | None = "network",
           ssh: str | None = None, stdin: str = "", device: str = "1800000000", down: bool = False
           ) -> subprocess.CompletedProcess[str]:
    chronyc = _exe(tmp_path / "chronyc", "#!/bin/sh\ncat \"$TRACK_FILE\"\n")
    (tmp_path / "track").write_text(track, encoding="utf-8")
    sshx = _exe(tmp_path / "ssh", "#!/bin/sh\n[ -n \"$SSH_DOWN\" ] && exit 255\ncat \"$TRACK_FILE\"\n")
    adb = _exe(tmp_path / "adb", ADB)
    date = _exe(tmp_path / "date", DATE)
    (tmp_path / "clock").write_text(device + "\n", encoding="utf-8")
    (tmp_path / "adb.log").write_text("", encoding="utf-8")
    sdir = tmp_path / "run"
    sdir.mkdir(exist_ok=True)
    (sdir / "state").unlink(missing_ok=True)
    if state is not None:
        (sdir / "state").write_text(state + "\n", encoding="utf-8")
    env = {
        "SDV_TIME_CHRONYC": chronyc.as_posix(), "SDV_TIME_SSH": sshx.as_posix(), "SDV_TIME_ORIN_ADB": adb.as_posix(),
        "SDV_TIME_DATE": date.as_posix(), "SDV_TIME_STATE_DIR": sdir.as_posix(), "TRACK_FILE": (tmp_path / "track").as_posix(),
        "ADB_LOG": (tmp_path / "adb.log").as_posix(), "ADB_CLOCK": (tmp_path / "clock").as_posix(),
        "SSH_DOWN": "1" if down else "",
    }
    return _run(TS / "time-check.sh", args, env, stdin)


@needs_sh
def test_check_orin_words(tmp_path: Path) -> None:
    assert _check(tmp_path, ["--orin"]).stdout.strip() == "orin: network"
    assert _check(tmp_path, ["--orin"]).returncode == 0
    cp = _check(tmp_path, ["--orin"], track=TRACK_SLEWING)
    assert cp.stdout.strip() == "orin: unsynced" and cp.returncode == 1
    cp = _check(tmp_path, ["--orin"], track=TRACK_NONE)
    assert cp.stdout.strip() == "orin: unsynced"
    cp = _check(tmp_path, ["--orin"], state=None)
    assert cp.stdout.strip() == "orin: unsynced"
    # a local reference is not a network source
    cp = _check(tmp_path, ["--orin"], track=TRACK_LOCAL)
    assert cp.stdout.strip() == "orin: unsynced"
    cp = _check(tmp_path, ["--orin"], track=TRACK_LOCAL, state="own")
    assert cp.stdout.strip() == "orin: own" and cp.returncode == 1
    assert _check(tmp_path, ["--orin", "--allow-own"], track=TRACK_LOCAL, state="own").returncode == 0


@needs_sh
def test_check_guest_words(tmp_path: Path) -> None:
    assert _check(tmp_path, ["--guest", "g"]).stdout.strip() == "guest: synced"
    cp = _check(tmp_path, ["--guest", "g"], track=TRACK_SLEWING)
    assert cp.stdout.strip() == "guest: unsynced" and cp.returncode == 1
    cp = _check(tmp_path, ["--guest", "g"], down=True)
    assert cp.stdout.strip() == "guest: unreachable" and cp.returncode == 1


@needs_sh
def test_check_pi4_host_reads_ntpq_from_stdin(tmp_path: Path) -> None:
    good = "     remote  refid  st t when poll reach\r\n*192.0.2.1  .GPS.  2 u 5 16 377 0.2 0.1 0.0\r\n"
    bad = " 192.0.2.1  .INIT.  16 u - 16 0 0 0 0\n"
    assert _check(tmp_path, ["--pi4-host"], stdin=good).stdout.strip() == "pi4-host: synced"
    cp = _check(tmp_path, ["--pi4-host"], stdin=bad)
    assert cp.stdout.strip() == "pi4-host: unsynced" and cp.returncode == 1
    assert _check(tmp_path, ["--pi4-host"], stdin="").stdout.strip() == "pi4-host: unreachable"


@needs_sh
def test_check_pi5_two_second_rule(tmp_path: Path) -> None:
    assert _check(tmp_path, ["--pi5", "--serial", "S"], device="1800000002").stdout.strip() == "pi5: near"
    assert _check(tmp_path, ["--pi5", "--serial", "S"], device="1799999997").stdout.strip() == "pi5: far"
    assert _check(tmp_path, ["--pi5", "--serial", "S"], device="1799999997").returncode == 1
    assert _check(tmp_path, ["--pi5"]).returncode == 2
    assert _check(tmp_path, []).returncode == 2


@needs_sh
def test_check_prints_words_only(tmp_path: Path) -> None:
    cp = _check(tmp_path, ["--orin", "--guest", "g", "--pi5", "--serial", "S"], track=TRACK_SLEWING)
    for line in cp.stdout.splitlines():
        assert re.fullmatch(r"(orin|guest|pi4-host|pi5): [a-z]+", line), line
    # the remaining correction (2.5) and the time never appear
    assert "2.5" not in cp.stdout and "1800000000" not in cp.stdout


# --- install-orin.sh against stand-ins ------------------------------------------------

# a small dpkg: $DB/NAME holds "<status word> <version>"; a .deb's fields are the text lines of the file itself.
# Like the real one, -s gives 0 for a removed package whose configuration files stay, and -i takes a conflicting package
# off only when its selection says deinstall.
DPKG = r'''#!/bin/sh
echo "dpkg $*" >>"$CALLS"
while :; do case $1 in --force-*) shift ;; *) break ;; esac; done
verb=$1
[ $# -eq 0 ] || shift
base() { b=${1##*/}; echo "${b%%_*}"; }
case $verb in
    -s) [ -f "$DB/$1" ] || exit 1
        read -r st v <"$DB/$1"
        case $st in ii) echo "Status: install ok installed" ;; rc) echo "Status: deinstall ok config-files" ;; esac
        echo "Version: $v" ;;
    -f) sed -n "s/^$2: //p" "$1" ;;
    --compare-versions) case $2 in =) [ "$1" = "$3" ] ;; *) [ "$(printf '%s\n' "$1" "$3" | sort -V | head -n 1)" = "$3" ] ;; esac ;;
    --set-selections) cat >>"$DB/.sel" ;;
    -r) [ -f "$DB/$1" ] && { read -r st v <"$DB/$1"; echo "rc $v" >"$DB/$1"; } ;;
    -i) for f in "$@"; do
            p=$(base "$f")
            [ "$p" != "${DPKG_BREAKS:-}" ] || exit 1
            case $p in chrony) o=systemd-timesyncd ;; systemd-timesyncd) o=chrony ;; *) o= ;; esac
            if [ -n "$o" ] && grep -q '^ii' "$DB/$o" 2>/dev/null; then
                grep "^$o " "$DB/.sel" 2>/dev/null | tail -n 1 | grep -q deinstall || exit 1
                read -r st v <"$DB/$o"; echo "rc $v" >"$DB/$o"
            fi
            echo "ii $(sed -n 's/^Version: //p' "$f")" >"$DB/$p"
        done ;;
esac
'''
SYSCTL = r'''#!/bin/sh
echo "systemctl $*" >>"$CALLS"
case "$1 $2" in
    "is-active ota-reconcile.service") echo "${RECONCILE:-inactive}" ;;
    "is-active systemd-timesyncd.service") grep -q '^ii' "$DB/systemd-timesyncd" && echo active ;;
    "restart chrony.service") exit "${CHRONY_RC:-0}" ;;
esac
exit 0
'''
CHRONY_DEB = b"Version: 4.5\nPre-Depends: init-system-helpers (>= 1.54~)\nDepends: tzdata-legacy, libcap2 (>= 1:2.10)\n"
TS16 = b"Version: 8.16\nDepends: libsystemd-shared (= 8.16)\n"
TS19 = b"Version: 8.19\nDepends: libsystemd-shared (= 8.19)\n"
ORIN_DB = {"systemd-timesyncd": "ii 8.16", "libsystemd-shared": "ii 8.16", "init-system-helpers": "ii 1.66",
           "tzdata-legacy": "ii 2024a", "libcap2": "ii 1:2.66"}


def _db(tmp_path: Path, name: str) -> str:
    f = tmp_path / "db" / name
    return f.read_text(encoding="utf-8").strip() if f.exists() else ""


def _install(tmp_path: Path, args: list[str], *, files: dict[str, bytes] | None = None, sums: dict[str, str] | None = None,
             ps_lines: str = "init", reconcile: str = "inactive", unlisted: str | None = None,
             db: dict[str, str] | None = None, extra: dict[str, str] | None = None) -> tuple[subprocess.CompletedProcess[str], str, Path]:
    import hashlib
    debs = tmp_path / "debs"
    debs.mkdir(exist_ok=True)
    files = files if files is not None else {"chrony_4.5_arm64.deb": CHRONY_DEB, "systemd-timesyncd_255_arm64.deb": TS16}
    dbdir = tmp_path / "db"
    if not dbdir.exists() or db is not None:
        dbdir.mkdir(exist_ok=True)
        for n, line in (ORIN_DB if db is None else db).items():
            (dbdir / n).write_text(line + "\n", encoding="utf-8", newline="\n")
    for n, b in files.items():
        (debs / n).write_bytes(b)
    lst = {n: hashlib.sha256(b).hexdigest() for n, b in files.items()}
    if sums:
        lst.update(sums)
    if unlisted:
        del lst[unlisted]
    sumfile = tmp_path / "sums"
    sumfile.write_text("".join("%s  %s\n" % (h, n) for n, h in lst.items()), encoding="utf-8", newline="\n")
    root = tmp_path / "root"
    root.mkdir(exist_ok=True)
    (tmp_path / "calls").write_text("", encoding="utf-8")
    env = {
        "SDV_TIME_ROOT": root.as_posix(), "SDV_TIME_DPKG": _exe(tmp_path / "dpkg", DPKG).as_posix(),
        "SDV_TIME_SYSTEMCTL": _exe(tmp_path / "systemctl", SYSCTL).as_posix(),
        "SDV_TIME_PS": _exe(tmp_path / "ps", "#!/bin/sh\necho '%s'\n" % ps_lines).as_posix(),
        "CALLS": (tmp_path / "calls").as_posix(), "RECONCILE": reconcile, "DB": dbdir.as_posix(),
    }
    env.update(extra or {})
    full = [a.replace("DEBS", debs.as_posix()).replace("SUMS", sumfile.as_posix()) for a in args]
    cp = _run(TS / "install-orin.sh", full, env)
    return cp, (tmp_path / "calls").read_text(encoding="utf-8"), root


INSTALL = ["install", "--debs", "DEBS", "--sums", "SUMS", "--switch-addr", "192.0.2.1",
           "--client", "192.0.2.3", "--client", "192.0.2.5"]


@needs_sh
def test_install_renders_and_orders_its_calls(tmp_path: Path) -> None:
    cp, calls, root = _install(tmp_path, INSTALL)
    assert cp.returncode == 0, cp.stderr
    conf = (root / "etc/chrony/chrony.conf").read_text(encoding="utf-8")
    assert "bindaddress 192.0.2.1" in conf and "@" not in conf
    assert not re.search(r"^\s*(makestep|allow|local|binddevice)\b", conf, re.M)
    assert (root / "etc/default/sdv-time-gate").read_text(encoding="utf-8").strip() == \
        "SDV_TIME_GATE_ARGS=--server 192.0.2.3 192.0.2.5"
    assert (root / "usr/local/sbin/sdv-time-gate.sh").is_file()
    inst = [ln for ln in calls.splitlines() if " -i " in ln]
    assert len(inst) == 1 and "systemd-timesyncd_255" not in inst[0]
    # one dpkg run swaps the two: there is no removal of its own before it
    assert "dpkg -r" not in calls
    assert _db(tmp_path, "chrony").startswith("ii") and _db(tmp_path, "systemd-timesyncd").startswith("rc")
    assert calls.splitlines()[-1] == "systemctl restart sdv-time-gate.service"


@needs_sh
@pytest.mark.parametrize("what", ["missing-listed", "unlisted", "changed", "no-timesyncd", "busy", "reconcile", "no-client"])
def test_install_refuses_and_writes_nothing(tmp_path: Path, what: str) -> None:
    files = None
    sums = None
    ps_lines = "init"
    reconcile = "inactive"
    args = list(INSTALL)
    if what == "missing-listed":
        sums = {"libfoo_1_arm64.deb": "0" * 64}
    elif what == "unlisted":
        pass
    elif what == "changed":
        sums = {"chrony_4.5_arm64.deb": "f" * 64}
    elif what == "no-timesyncd":
        files = {"chrony_4.5_arm64.deb": b"a"}
    elif what == "busy":
        ps_lines = "python stack.py up"
    elif what == "reconcile":
        reconcile = "active"
    elif what == "no-client":
        args = args[:-2]
    if what == "unlisted":
        cp, calls, root = _install(tmp_path, args, files={"chrony_4.5_arm64.deb": b"a", "systemd-timesyncd_255_arm64.deb": b"b",
                                                         "extra_1_all.deb": b"c"}, unlisted="extra_1_all.deb")
    else:
        cp, calls, root = _install(tmp_path, args, files=files, sums=sums, ps_lines=ps_lines, reconcile=reconcile)
    assert cp.returncode == 2, (what, cp.stderr)
    assert " -i " not in calls and "dpkg -r" not in calls
    assert not (root / "etc").exists() or not any((root / "etc").rglob("*"))


@needs_sh
def test_remove_installs_timesyncd_from_the_folder(tmp_path: Path) -> None:
    cp, calls, root = _install(tmp_path, ["remove", "--debs", "DEBS", "--sums", "SUMS"])
    assert cp.returncode == 0, cp.stderr
    inst = [ln for ln in calls.splitlines() if " -i " in ln]
    assert len(inst) == 1 and "systemd-timesyncd_255" in inst[0]
    assert "systemctl enable --now systemd-timesyncd.service" in calls
    assert _db(tmp_path, "systemd-timesyncd") == "ii 8.16"


@needs_sh
def test_check_mode_is_read_only(tmp_path: Path) -> None:
    cp, calls, root = _install(tmp_path, ["--check"])
    assert all(ln.startswith("FAIL") or ln.startswith("ok") for ln in cp.stdout.splitlines())
    assert not any(ln.startswith("dpkg -i") or ln.startswith("dpkg -r") for ln in calls.splitlines())
    assert not any(" restart" in ln or " enable" in ln for ln in calls.splitlines())


@needs_sh
def test_remove_with_several_timesyncd_files_needs_the_name(tmp_path: Path) -> None:
    files = {"chrony_4.5_arm64.deb": CHRONY_DEB, "systemd-timesyncd_255.4-1ubuntu8.16_arm64.deb": b"Version: 1\n",
             "systemd-timesyncd_255.4-1ubuntu8.19_arm64.deb": b"Version: 2\n"}
    cp, calls, root = _install(tmp_path, ["remove", "--debs", "DEBS", "--sums", "SUMS"], files=files)
    assert cp.returncode == 2 and "dpkg -r chrony" not in calls and " -i " not in calls
    cp, calls, root = _install(tmp_path, ["remove", "--debs", "DEBS", "--sums", "SUMS", "--timesyncd",
                                          "systemd-timesyncd_255.4-1ubuntu8.16_arm64.deb"], files=files)
    assert cp.returncode == 0, cp.stderr
    assert "ubuntu8.16" in [ln for ln in calls.splitlines() if " -i " in ln][0]


BOTH_TS = {"chrony_4.5_arm64.deb": CHRONY_DEB, "systemd-timesyncd_8.16_arm64.deb": TS16, "systemd-timesyncd_8.19_arm64.deb": TS19}
REMOVE = ["remove", "--debs", "DEBS", "--sums", "SUMS"]


@needs_sh
@pytest.mark.parametrize("change", [{"tzdata-legacy": "rc 2024a"}, {"libcap2": "ii 1:2.05"}, {"libsystemd-shared": "ii 8.20"}])
def test_install_changes_nothing_when_a_dependency_or_the_way_back_is_missing(tmp_path: Path, change: dict[str, str]) -> None:
    cp, calls, root = _install(tmp_path, INSTALL, db={**ORIN_DB, **change})
    assert cp.returncode == 2, cp.stderr
    assert " -i " not in calls and "dpkg -r" not in calls
    assert _db(tmp_path, "systemd-timesyncd") == "ii 8.16" and not (root / "etc").exists()


@needs_sh
def test_install_takes_a_missing_package_but_replaces_no_installed_library(tmp_path: Path) -> None:
    files = {"chrony_4.5_arm64.deb": CHRONY_DEB, "systemd-timesyncd_8.16_arm64.deb": TS16,
             "libcap2_2.50_arm64.deb": b"Version: 1:2.50\n", "tzdata-legacy_2026f_all.deb": b"Version: 2026f\n"}
    db = {**ORIN_DB}
    del db["tzdata-legacy"]
    cp, calls, root = _install(tmp_path, INSTALL, files=files, db=db)
    assert cp.returncode == 0, cp.stderr
    assert _db(tmp_path, "libcap2") == "ii 1:2.66" and _db(tmp_path, "tzdata-legacy") == "ii 2026f"


@needs_sh
@pytest.mark.parametrize("extra", [{"DPKG_BREAKS": "chrony"}, {"CHRONY_RC": "1"}])
def test_a_failed_install_ends_with_timesyncd_installed_and_enabled(tmp_path: Path, extra: dict[str, str]) -> None:
    cp, calls, root = _install(tmp_path, INSTALL, extra=extra)
    assert cp.returncode == 1
    assert _db(tmp_path, "systemd-timesyncd") == "ii 8.16" and not _db(tmp_path, "chrony").startswith("ii")
    assert "systemctl enable --now systemd-timesyncd.service" in calls
    assert not (root / "etc/systemd/system/sdv-time-gate.service").exists()


@needs_sh
def test_install_and_remove_can_be_repeated_and_the_fitting_timesyncd_is_found(tmp_path: Path) -> None:
    for _ in range(2):
        cp, calls, root = _install(tmp_path, INSTALL, files=BOTH_TS)
        assert cp.returncode == 0, cp.stderr
        assert _db(tmp_path, "chrony") == "ii 4.5"
    for _ in range(2):
        cp, calls, root = _install(tmp_path, REMOVE, files=BOTH_TS)
        assert cp.returncode == 0, cp.stderr
        assert _db(tmp_path, "systemd-timesyncd") == "ii 8.16" and _db(tmp_path, "chrony").startswith("rc")


@needs_sh
def test_remove_refuses_a_timesyncd_that_does_not_fit_and_keeps_chrony(tmp_path: Path) -> None:
    assert _install(tmp_path, INSTALL, files=BOTH_TS)[0].returncode == 0
    cp, calls, root = _install(tmp_path, [*REMOVE, "--timesyncd", "systemd-timesyncd_8.19_arm64.deb"], files=BOTH_TS)
    assert cp.returncode == 2
    assert _db(tmp_path, "chrony") == "ii 4.5" and (root / "etc/systemd/system/sdv-time-gate.service").is_file()


@needs_sh
def test_check_knows_a_removed_package_from_an_installed_one(tmp_path: Path) -> None:
    _install(tmp_path, INSTALL)
    out = _install(tmp_path, ["--check"])[0].stdout
    assert "ok timesyncd gone" in out and "ok chrony installed" in out
    _install(tmp_path, REMOVE)
    out = _install(tmp_path, ["--check"])[0].stdout
    assert "FAIL timesyncd gone" in out and "FAIL chrony installed" in out


@needs_sh
@pytest.mark.parametrize("addr", ["192.0.2.300", "192.0.2", "192.0.2.1.5", "..."])
def test_install_refuses_an_address_chronyd_would_not_start_on(tmp_path: Path, addr: str) -> None:
    cp, calls, root = _install(tmp_path, [addr if a == "192.0.2.1" else a for a in INSTALL])
    assert cp.returncode == 2 and " -i " not in calls


@needs_sh
def test_check_orin_reads_through_sudo_or_says_unreadable(tmp_path: Path) -> None:
    # chronyc for an ordinary user: the socket is root's and the UDP port is closed
    env = {"SDV_TIME_CHRONYC": _exe(tmp_path / "chronyc", "#!/bin/sh\n[ -n \"$AS_ROOT\" ] || { echo '506 Cannot talk to daemon'; exit 1; }\n"
                                    "echo '%s'\n" % TRACK_OK.strip()).as_posix(),
           "SDV_TIME_SUDO": _exe(tmp_path / "sudo", "#!/bin/sh\n[ -z \"$NO_SUDO\" ] || exit 1\nshift\nAS_ROOT=1 exec \"$@\"\n").as_posix(),
           "SDV_TIME_STATE_DIR": tmp_path.as_posix()}
    (tmp_path / "state").write_text("network\n", encoding="utf-8")
    cp = _run(TS / "time-check.sh", ["--orin"], env)
    assert cp.stdout.strip() == "orin: network" and cp.returncode == 0
    cp = _run(TS / "time-check.sh", ["--orin"], {**env, "NO_SUDO": "1"})
    assert cp.stdout.strip() == "orin: unreadable" and cp.returncode == 1


@needs_sh
def test_check_guest_with_an_old_last_answer_is_unsynced(tmp_path: Path) -> None:
    cp = _check(tmp_path, ["--guest", "g"], track=TRACK_OK.replace("1800000000.0", "1799999000.0"))
    assert cp.stdout.strip() == "guest: unsynced" and cp.returncode == 1


@needs_sh
def test_check_pi4_host_still_far_off_is_unsynced(tmp_path: Path) -> None:
    far = "*192.0.2.1  .GPS.  2 u 5 16 377 0.2 -300000.1 0.0\n"
    cp = _check(tmp_path, ["--pi4-host"], stdin=far)
    assert cp.stdout.strip() == "pi4-host: unsynced" and cp.returncode == 1
