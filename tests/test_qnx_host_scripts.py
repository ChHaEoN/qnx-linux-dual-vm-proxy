"""No script of this tree that runs on a QNX host asks for every mounted file system (the rule: tests/qnx_host_scripts.py).

A script counts when it is a shell script, a start script or an image's build file and names QNX's own places or shell. One
for bash runs on Linux: the QNX hosts here have none.
"""
import re
from pathlib import Path

import pytest
import qnx_host_scripts as qhs

ROOT = Path(__file__).resolve().parent.parent

NAMES = re.compile(r"\.(sh|ksh|custom|build)(\.in)?$")
QNX = re.compile(r"/proc/boot|/bin/ksh|\b(slay|pidin|procnto|io-sock)\b")
FOLDERS = ("sdv/cluster/host/",)                            # everything here is for the QNX host


def scripts():
    for top in ("sdv", "orin-native", "ipc-test", "scripts"):
        for p in sorted((ROOT / top).rglob("*")):
            rel = p.relative_to(ROOT).as_posix()
            if not NAMES.search(p.name) or not p.is_file():
                continue
            text = p.read_text(encoding="utf-8", errors="replace")
            if rel.startswith(FOLDERS) or (QNX.search(text) and "bash" not in text.split("\n", 1)[0]):
                yield rel, text


def test_no_script_for_a_qnx_host_asks_for_every_mount():
    found = dict(scripts())
    known = {"sdv/cluster/host/sdv-set.sh", "sdv/cluster/host/sdv-host.sh", "orin-native/startup/s1.build.in", "scripts/qhv/post_start.custom"}
    assert known <= set(found), "the search finds the scripts at all"
    assert {rel: hits for rel, text in found.items() for hits in [qhs.bare(text)] if hits} == {}


@pytest.mark.parametrize("line", [
    "mount", "mount;", "  mount 2>/dev/null", "/bin/mount | grep qnx6", 'case "$(mount 2>/dev/null)" in', 'case "$(mount)" in',
    "df", "df -h", "df -k | grep tmp_discovery", "a=`df`", 'echo "`mount`"', 'echo "$(df -k "")$(mount)"', "x && df",
    "if mount | grep -q x; then", "then mount; fi",
    "[ -d /a ] || df -P > /tmp/x", "for i in 1 2; do df -k; done", "found() { mount; }", "! df", "mount \\\n | grep x", "ls # a\nmount # b",
])
def test_the_bare_forms_are_found(line):
    assert len(qhs.bare(line)) == 1


@pytest.mark.parametrize("line", [
    "df /tmp_discovery", "df -k /tmp_discovery 2>/dev/null", 'case "$(df -k /tmp_discovery 2>/dev/null)" in', 'df "$d"', "df $d",
    "mount -t qnx6 /dev/sd0t179 /", "mount -uw /", 'mount "$dev" /x', "umount /", "# mount", "ls   # then mount",
    'echo "sc-start: mount rc=$?"', "echo 'mount'", "/bin/mount=mount", "/bin/df=df", "waitfor /dev/x; mount -t qnx6 /dev/x /y",
    "mount_x", "sdf", 'echo "kb=$(df -Pk "$KD" | tail -1)"', "[ -x /bin/mount ]", 'why="/tmp_discovery is no mount"', "df \\\n /tmp",
])
def test_a_question_about_one_path_and_a_word_in_a_text_are_not(line):
    assert qhs.bare(line) == []


def test_by_hand_it_prints_the_line_and_fails(tmp_path, capsys):
    p = tmp_path / "a.sh"
    p.write_text("ls\nmount | grep x\n", encoding="ascii")
    assert qhs.main([str(p)]) == 1 and capsys.readouterr().out == "a.sh:2: mount | grep x\n"
    p.write_text("df /x\n", encoding="ascii")
    assert qhs.main([str(p)]) == 0
