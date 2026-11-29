"""ifs-ctl-p6.build (SDV Phase 9, the CARLA 1.0 switch; the project's local design notes, not in this tree) as
ifs-ctl-p5.build with exactly three lines changed and its own header, as ifs-ctl.build is to ifs-vss-carla.build: the
monitor staged from the profile-6 build of monitor.c (`make ctl-p6`, qnx-safety-monitor-p6), build/ifs.build this file by
its own path, build.date its own file. No start line is added or changed, so the startup-script is ifs-ctl-p5.build's,
which is ifs-ctl.build's. The roots stay ifs-ctl-p5.build's: the monitor and the build file in the SDV worktree (S), every
other staged file in the main checkout (M). Every file in these build files is [+optional], so a wrong path is silent to
mkifs; this pins the lines, line by line against ifs-ctl-p5.build (comments included), and compare-ifs.py must accept
the image against ifs-ctl-p5.bin (nothing here builds or compares it).

The p6 monitor's host name stands in this build file alone: no other build file names qnx-safety-monitor-p6, as a
substring, and this file names none of the ctl, p5, lane, vss and carla monitors' host names, which tests/test_ifs_ctl.py,
tests/test_ifs_ctl_p5.py, tests/test_ifs_lane.py, tests/test_ifs_vss.py and tests/test_ifs_vss_carla.py refuse in every
build file but their own.

What this does NOT show: that the image builds, boots or judges anything (no image is built or read here), or that the
staged binary compiles kind 4's profile 6 and kind 2's profile 1 (the Makefile's guard, tests/test_make_ctl.py)."""
import os
import re
from pathlib import Path

import pytest

HERE = os.path.dirname(__file__)
REPO = Path(HERE).resolve().parent
IFS_DIR = os.path.join(HERE, "..", "ipc-test", "qnx-safety-monitor")
M = "E:/Project/qnx-linux-dual-vm-proxy/"
S = "E:/Project/qnx-linux-dual-vm-proxy-sdv-local/"
MON = "ipc-test/qnx-safety-monitor/"
P6_BIN = "qnx-safety-monitor-p6"
P5_BIN = "qnx-safety-monitor-p5"
RULE = "#" * 79
# The three lines of ifs-ctl-p5.build that change, and what each becomes, in file order.
BUILDFILE_P5 = "[perms=0444] build/ifs.build=" + S + MON + "ifs-ctl-p5.build"
DATE_P5 = "[perms=0444] build.date = output/build/ifs-ctl-p5.build.date"
MONITOR_P5 = "[perms=555] qnx-safety-monitor=" + S + MON + P5_BIN
BUILDFILE_P6 = "[perms=0444] build/ifs.build=" + S + MON + "ifs-ctl-p6.build"
DATE_P6 = "[perms=0444] build.date = output/build/ifs-ctl-p6.build.date"
MONITOR_P6 = "[perms=555] qnx-safety-monitor=" + S + MON + P6_BIN
CHANGED = [(BUILDFILE_P5, BUILDFILE_P6), (DATE_P5, DATE_P6), (MONITOR_P5, MONITOR_P6)]
# ifs-ctl-p5.build's start lines, in its order: none is added, removed or changed here.
STARTS = ["/proc/boot/qnx-safety-monitor &", "/proc/boot/qnx-safety-monitor 7101 udp &",
          "/proc/boot/qnx-safety-monitor 7102 svc 2000 &", "/proc/boot/qnx-safety-monitor 7160 svc 500 &",
          "/proc/boot/qnx-safety-monitor 7161 stamp &", "/proc/boot/qnx-safety-monitor 7150 svc 500 &",
          "/proc/boot/qnx-safety-monitor 7151 stamp &"]
START_7150, START_7151 = STARTS[5], STARTS[6]
# The other monitors' host names: their build files' tests refuse each in every build file but their own.
OTHER_BINS = ("qnx-safety-monitor-ctl", P5_BIN, "qnx-safety-monitor-lane", "qnx-safety-monitor-vss",
              "qnx-safety-monitor-carla")


def _text(name):
    with open(os.path.join(IFS_DIR, name), encoding="utf-8") as f:
        return f.read()


def _split(text):
    """The file's own header (its leading comment block, both rule lines included) and the rest: mkqnximage's
    banner, which starts two lines above "# IFS Build file", and everything after it."""
    lines = text.split("\n")
    at = lines.index("# IFS Build file") - 2
    assert at > 0 and lines[at] == RULE and lines[at - 1] == RULE, lines[max(at - 1, 0):at + 1]
    return lines[:at], lines[at:]


def _expected_body(p5_body):
    """ifs-ctl-p5.build's body with the three lines changed, and nothing added or removed."""
    for old, _new in CHANGED:
        assert p5_body.count(old) == 1, old
    new_of = dict(CHANGED)
    return [new_of.get(ln, ln) for ln in p5_body]


def _check(p5_text, p6_text):
    p5_head, p5_body = _split(p5_text)
    p6_head, p6_body = _split(p6_text)
    assert all(ln.startswith("#") for ln in p6_head), "the header is comment lines only"
    assert p6_head != p5_head, "the header says what this file is"
    want = _expected_body(p5_body)
    assert len(p6_body) == len(want), (len(p6_body), len(want))
    # Line by line, comments and blank lines included: exactly the three changes, each in its place.
    diffs = [(i, a, b) for i, (a, b) in enumerate(zip(want, p6_body)) if a != b]
    assert diffs == [], diffs


def test_ifs_ctl_p6_is_ifs_ctl_p5_with_exactly_the_three_lines():
    _check(_text("ifs-ctl-p5.build"), _text("ifs-ctl-p6.build"))


def test_the_start_lines_are_ifs_ctl_p5_builds_so_startup_script_is_the_same():
    for name in ("ifs-ctl-p5.build", "ifs-ctl-p6.build"):
        body = _split(_text(name))[1]
        assert [ln for ln in body if ln.startswith("/proc/boot/qnx-safety-monitor")] == STARTS, name
    p6, p5 = _split(_text("ifs-ctl-p6.build"))[1], _split(_text("ifs-ctl-p5.build"))[1]
    script = slice(p6.index("[+script] startup-script = {"), p6.index("startup.sh=output/build/startup.sh"))
    assert p6[script] == p5[script] and START_7150 in p6[script] and START_7151 in p6[script]
    assert "/proc/boot/qnx-safety-monitor 7170 svc 500 &" not in p6, "no kind 6 port: the lane image's alone"


def test_both_roots_are_ifs_ctl_p5_builds():
    body = _split(_text("ifs-ctl-p6.build"))[1]
    hosts = [ln[ln.index("E:/"):] for ln in body if "E:/" in ln and not ln.lstrip().startswith("#")]
    assert [h for h in hosts if h.startswith(S)] == [S + MON + "ifs-ctl-p6.build", S + MON + P6_BIN]
    assert [h for h in hosts if not h.startswith(S)] == [M + "ipc-test/qnx-server-net/qnx-echo-server-net"]


def _build_files():
    found = sorted(p for p in list(REPO.glob("ipc-test/*/*.build")) + list(REPO.glob("orin-native/*/*.build")))
    return [p for p in found if p.name != "ifs-ctl-p6.build" or p.parent.name != "qnx-safety-monitor"]


def test_the_p6_monitor_binary_name_is_its_own_and_the_makefiles():
    others = _build_files()
    names = {p.relative_to(REPO).as_posix() for p in others}
    assert {MON + "ifs-ctl-p5.build", MON + "ifs-lane.build", MON + "ifs-ctl.build", MON + "ifs-vss-carla.build",
            MON + "ifs-vss.build", "ipc-test/qnx-dds-monitor/ifs-dds.build", "orin-native/startup/m1.build"} <= names \
        and len(others) > 30, sorted(names)
    for p in others:
        assert P6_BIN not in p.read_text(encoding="utf-8", errors="replace"), p
    # The other build files' tests read these substrings in every build file but their own: this file never names them.
    text = _text("ifs-ctl-p6.build")
    for other in OTHER_BINS:
        assert other not in text, other
    makefile = _text("Makefile")
    assert re.findall(r"^CTL_P6 := (\S+)$", makefile, re.M) == [P6_BIN], "the build file stages what make writes"


def _flat(lines):
    return " ".join(" ".join(ln.lstrip("#").strip() for ln in lines).split())


def test_the_header_names_the_differences_the_build_the_guard_and_the_acceptance_rule_and_no_hash():
    head = _split(_text("ifs-ctl-p6.build"))[0]
    flat = _flat(head)
    for s in ("ifs-ctl-p6.build", "(SDV Phase 9, C5e). Project source only.", "NOT PORTABLE, and not generated",
              "BUILD_DIR as ifs-vss.build describes it", "sha256 values are kept locally only.",
              "so every start line runs it, in its unchanged mode",
              "beside kind 4 with profile 6, the CARLA 1.0 taxi", "it is ifs-ctl-p5.build",
              "as ifs-ctl.build is to ifs-vss-carla.build", P6_BIN, "`make ctl-p6`",
              "ctl-p5's flags exactly (MONITOR_EXT_KINDS=0x14: kinds 2 and 4; no kind 6, which is ifs-lane.build's)",
              "`make ctl-p6` refuses a generation without kind 4's profile 6 or kind 2's profile 1 before any compiler runs",
              "build/ifs.build -> this file", "output/build/ifs-ctl-p6.build.date", "MIXED ROOTS", "[+optional]",
              "never by exit code", "make -B -C ipc-test/qnx-safety-monitor ctl-p6",
              "BUILDFILE=" + S + MON + "ifs-ctl-p6.build", "BUILD_DATE_FILE=output/build/ifs-ctl-p6.build.date",
              "OUT=output/ifs-ctl-p6.bin", "compare-ifs.py", "ifs-ctl-p5.bin", "after C5d's merge compiles profile 6",
              "the start lines (:7100, :7101, :7102, :7160 `svc 500`, :7161 `stamp`, :7150 `svc 500`, :7151 `stamp`), so "
              "startup-script, and every other line below this header are ifs-ctl-p5.build's, byte for byte",
              "(tests/test_ifs_ctl_p6.py pins it)", "no other build file names it (tests/test_ifs_ctl_p6.py)",
              "the monitor and build/ifs.build point into this worktree (" + S[:-1] + "); every other staged file keeps "
              "the main checkout's path (" + M[:-1] + ")",
              "monitor.c's sha256 and commit",
              # The body's inherited WP11 comments say "the vss build"; the header says which build this image stages.
              "The body's WP11 comments, kept byte for byte, call the binary on the :7160 and :7161 lines and the staged "
              "monitor \"the vss build\": in this image it is the ctl-p6 build, which judges kind 4 by the same monitor.c "
              "code as the vss build (MONITOR_EXT_KINDS's 0x10 bit), against its generation's kind 4 profiles, profile 6 "
              "among them, and kind 2 on :7150 and :7151 as the ctl build does."):
        assert s in flat, s
    body = "\n".join(_split(_text("ifs-ctl-p6.build"))[1])
    assert "Both run the vss build." in body and "# WP11 (2026-10-02): the vss build of monitor.c" in body, \
        "the inherited comments the header sentence is about"
    assert head[1] == "# ifs-ctl-p6.build -- the A6 guest image for kind 2, the ctl claim (Autoware's", head[1]
    # sha256 values are kept locally only: no hash-like run in the header.
    assert re.search(r"\b[0-9a-f]{8,}\b", "\n".join(head)) is None


P6_BUILD_CMD = [
    "#   make -B -C ipc-test/qnx-safety-monitor ctl-p6",
    "#   BSP=/e/Project/qnx-linux-dual-vm-proxy/qnx-safety-vm/bsp-overlay/aarch64le/boot/sys \\",
    "#   BUILD_DIR=qnx-safety-vm \\",
    "#   BUILDFILE=" + S + MON + "ifs-ctl-p6.build \\",
    "#   BUILD_DATE_FILE=output/build/ifs-ctl-p6.build.date OUT=output/ifs-ctl-p6.bin \\",
    "#   /usr/bin/bash ipc-test/qnx-dds-monitor/rebuild-ifs-with-dds.sh",
]


def test_the_header_build_command_is_ifs_ctl_p5_builds_and_the_acceptance_rule_is_the_designed_one():
    head = _split(_text("ifs-ctl-p6.build"))[0]
    phead = _split(_text("ifs-ctl-p5.build"))[0]
    at, pat = head.index(P6_BUILD_CMD[0]), phead.index("#   make -B -C ipc-test/qnx-safety-monitor ctl-p5")
    assert head[at:at + 6] == P6_BUILD_CMD, head[at:at + 6]
    # The same command as ifs-ctl-p5.build's, -B included, but for the target and the two names.
    mapped = phead[pat:pat + 6]
    for old, new in (("monitor ctl-p5", "monitor ctl-p6"), ("ifs-ctl-p5.build", "ifs-ctl-p6.build"),
                     ("ifs-ctl-p5.bin", "ifs-ctl-p6.bin")):
        mapped = [ln.replace(old, new) for ln in mapped]
    assert mapped == P6_BUILD_CMD, mapped
    flat = _flat(head)
    for s in ("with make's -B, so that ctl-p6's guards run and the binary is compiled again every time: make tracks no "
              "CTL_P6_GEN value, only times, and a qnx-safety-monitor-p6 newer than its inputs, built against another "
              "generation, would otherwise be staged with no guard run",
              "Accept only if, against ifs-ctl-p5.bin (check its sha256 against its record first; ifs-ctl-p5.bin itself is "
              "never rebuilt for this)",
              "the only files that differ are qnx-safety-monitor, build/ifs.build and build.date (each under proc/boot/; "
              "startup-script is the same), none is added and none removed",
              "(extracted by dumpifs -x) -- not the image as a whole, which embeds this file and so always carries the "
              "phrase -- carries \"ctl rules:\" and holds the loaded bytes of qnx-safety-monitor-p6.",
              "At its first boot, in the replays' run, the console's vss rules: line lists profile 6 and its ctl rules: line "
              "carries the generation's digest"):
        assert s in flat, s


# Each mutant is a list of (old, new) edits applied in turn; every old must occur exactly once.
MUTANTS = {
    "the p5 monitor staged instead": [(MONITOR_P6, MONITOR_P5)],
    "the lane monitor staged instead": [(MONITOR_P6, "[perms=555] qnx-safety-monitor=" + S + MON + "qnx-safety-monitor-lane")],
    "the monitor at M's root": [(MONITOR_P6, "[perms=555] qnx-safety-monitor=" + M + MON + P6_BIN)],
    "the build file named ifs-ctl-p5.build": [(BUILDFILE_P6, BUILDFILE_P5)],
    "the build file at M's root": [(BUILDFILE_P6, "[perms=0444] build/ifs.build=" + M + MON + "ifs-ctl-p6.build")],
    "ifs-ctl-p5's build.date": [(DATE_P6, DATE_P5)],
    "7150 without svc 500": [(START_7150, "/proc/boot/qnx-safety-monitor 7150 svc 2000 &")],
    "7151 not stamp": [(START_7151, "/proc/boot/qnx-safety-monitor 7151 svc 500 &")],
    "the 7151 line missing": [(START_7151 + "\n", "")],
    "lane's two start lines added": [(START_7151 + "\n", START_7151 + "\n/proc/boot/qnx-safety-monitor 7170 svc 500 &\n"
                                      "/proc/boot/qnx-safety-monitor 7171 stamp &\n")],
    "a comment line added": [(START_7151 + "\n", START_7151 + "\n# SDV Phase 9: profile 6\n")],
    "a body comment changed": [("# WP11 (2026-10-02): the vss build", "# ctl-p6: the vss build")],
    "an extra staged file": [(MONITOR_P6 + "\n", MONITOR_P6 + "\n[perms=555] qnx-extra=" + M + "ipc-test/qnx-extra\n")],
    "a staged file dropped": [("lib/libm.so.3\n", "")],
    "the echo server moved to S": [(M + "ipc-test/qnx-server-net/", S + "ipc-test/qnx-server-net/")],
    "build.date doubled": [(DATE_P6 + "\n", DATE_P6 + "\n" + DATE_P6 + "\n")],
}


@pytest.mark.parametrize("name", sorted(MUTANTS))
def test_each_mutant_of_the_build_file_fails_the_pin(name):
    p5, mutant = _text("ifs-ctl-p5.build"), _text("ifs-ctl-p6.build")
    for old, new in MUTANTS[name]:
        assert mutant.count(old) == 1, old
        mutant = mutant.replace(old, new)
    with pytest.raises(AssertionError):
        _check(p5, mutant)


def test_the_header_left_as_ifs_ctl_p5_builds_fails_the_pin():
    p5 = _text("ifs-ctl-p5.build")
    mutant = "\n".join(_split(p5)[0] + _split(_text("ifs-ctl-p6.build"))[1])
    with pytest.raises(AssertionError):
        _check(p5, mutant)


def test_the_file_is_lf_only_and_ascii():
    data = (Path(IFS_DIR) / "ifs-ctl-p6.build").read_bytes()
    assert b"\r" not in data and data.decode("ascii") and data.endswith(b"\n")
