"""The older QEMU launchers of the Orin (scripts/orin/launch-*-on-orin*.sh), run against a stub QEMU: no guest boots.

They show that the guest disk is opened with -snapshot, which accelerator each script asks for, and what the timing
script writes when QEMU exits early, never prints its banner, or runs while the wall clock is stepped. They do not show
that any image boots, nor any time.
"""
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ORIN = Path(__file__).resolve().parents[1] / "scripts" / "orin"
pytestmark = pytest.mark.skipif(os.name != "posix" or shutil.which("bash") is None or not os.path.exists("/proc/uptime"),
                                reason="the board's own form: bash and /proc/uptime")

QEMU = r'''#!/bin/bash
if [ "${1:-}" = --version ]; then echo "QEMU emulator version 0.0 (stub)"; exit 0; fi
printf '%s\n' "$@" > "$STUB/argv"
for a in "$@"; do case "$a" in file:*) log="${a#file:}" ;; esac; done
. "$STUB/body"
'''
# A clock that steps 1000 s forward each time it is read.
DATE = r'''#!/bin/bash
n=$(( $(cat "$STUB/clock" 2>/dev/null || echo 0) + 1000 )); echo "$n" > "$STUB/clock"
case "$*" in *%N*) echo "${n}000000000" ;; *) echo "$n" ;; esac
'''
BANNERS = "=== AUTO-START QNX GUEST UNDER QVM\\n=== launching qvm @g2.conf\\nQNX qnx-guest made up\\n"


@pytest.fixture
def run(tmp_path):
    stub, work = tmp_path / "stub", tmp_path / "work"
    stub.mkdir()
    (work / "output").mkdir(parents=True)
    for name, text in (("qemu-system-aarch64", QEMU), ("ip", "#!/bin/bash\nexit 0\n"), ("date", DATE)):
        (stub / name).write_text(text, encoding="utf-8")
        (stub / name).chmod(0o755)
    for d in (work, work / "output"):
        for name in ("ifs.bin", "disk-qemu", "disk-qemu.vmdk", "SHA256SUMS"):
            (d / name).write_text("made up\n", encoding="utf-8")

    def go(script, *args, body="exit 0\n"):
        (stub / "body").write_text(body, encoding="utf-8")
        env = dict(os.environ, STUB=str(stub), PATH="%s:%s" % (stub, os.environ["PATH"]), QEMU_BIN=str(stub / "qemu-system-aarch64"))
        r = subprocess.run(["bash", str(ORIN / script), *args], cwd=str(work), env=env, capture_output=True, text=True, timeout=60)
        times = work / "qhv-orin-boot-times.txt"
        return r, (stub / "argv").read_text(encoding="utf-8").split("\n"), times.read_text(encoding="utf-8") if times.exists() else ""
    return go


@pytest.mark.parametrize("script, accel", [("launch-qnx-on-orin.sh", "-enable-kvm"), ("launch-qnx-on-orin-tcg.sh", "tcg"),
                                           ("launch-qhv-on-orin-tcg.sh", "tcg")])
def test_each_launcher_discards_the_guests_disk_writes_and_asks_for_its_own_accelerator(run, script, accel):
    _r, argv, _times = run(script)
    assert "-snapshot" in argv and accel in argv
    assert ("-enable-kvm" in argv) == (accel == "-enable-kvm")


def test_the_kvm_launchers_header_does_not_say_it_defaults_to_tcg():
    head = (ORIN / "launch-qnx-on-orin.sh").read_text(encoding="utf-8").split("set -euo pipefail")[0]
    assert "Defaults to TCG" not in head and "Always runs under KVM" in head and "launch-qnx-on-orin-tcg.sh" in head


def test_a_qemu_that_exits_early_is_not_written_as_a_timeout(run):
    r, _argv, times = run("launch-qhv-on-orin-tcg.sh", "1", "30", body="exit 3\n")
    assert r.returncode == 1 and "TIMEOUT" not in times
    assert re.search(r"^run 1: QEMU EXITED \(status 3\) after \d+ ms \(host=no qvm=no guest=no\)$", times, re.M), times


def test_a_boot_that_never_shows_its_banner_is_a_timeout(run):
    r, _argv, times = run("launch-qhv-on-orin-tcg.sh", "1", "1", body="exec sleep 30\n")
    assert r.returncode == 1 and re.search(r"^run 1: TIMEOUT after 1s \(host=no", times, re.M) and "EXITED" not in times, times


def test_a_wall_clock_that_steps_during_a_boot_changes_neither_its_time_nor_its_outcome(run):
    r, _argv, times = run("launch-qhv-on-orin-tcg.sh", "1", "30", body='sleep 0.5; printf "%s" > "$log"; exec sleep 30\n' % BANNERS)
    assert r.returncode == 0, times
    m = re.search(r"^run 1: (\d+) ms$", times, re.M)
    assert m is not None and 400 <= int(m.group(1)) < 30000, times
