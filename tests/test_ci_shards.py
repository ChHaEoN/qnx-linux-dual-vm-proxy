"""Tests for scripts/ci/pytest_shards.py and the hosted tooling run that uses it (.github/workflows/tooling.yml).

The hosted run's pytest is split over six jobs by a list planned from a serial run (scripts/ci/pytest-shards.txt,
no seconds in it); a last job checks that every collected test ran in exactly one shard and runs the twin gate on the
merged report. A wrong split would drop tests from CI without a red line, so the splitter, the selection, the merge check
and the workflow's wiring each have tests here. Every duration below is invented.

Does not demonstrate: a hosted run (no GitHub call is made here: the workflow is read as text), that the planned shards
take equal time on a hosted runner (the balance is not tested), or that any test passed.
"""
import json
import os
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

import pytest_shards as S

REPO = Path(__file__).resolve().parent.parent
TOOL = REPO / "scripts" / "ci" / "pytest_shards.py"
SHARDS_TXT = REPO / "scripts" / "ci" / "pytest-shards.txt"
TOOLING = REPO / ".github" / "workflows" / "tooling.yml"

# CI's selection flags as tooling.yml had them before the split: every pytest run and collection keeps them
CI_FLAGS = [
    "-o", "addopts=", "-p", "no:cacheprovider",
    "--ignore=tests/test_sdv_connector_probe.py",
    "--ignore=tests/test_sdv_connector_broker.py",
    "--ignore=tests/test_sdv_burst_broker.py",
    "--ignore=tests/test_sdv_fleet_broker.py",
    "--ignore=tests/test_sdv_local_twin_broker.py",
    "--deselect=tests/test_sdv_cloud.py::test_docker_path_reads_a_drive_path_for_a_prefix_whose_first_word_is_wsl_and_for_no_other",
]
PINS = "python -m pip install --disable-pip-version-check --require-hashes --no-deps --only-binary=:all: -r scripts/ci/requirements-tooling.lock"


def tool(*args, stdin=None, cwd=None):
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    return subprocess.run([sys.executable, "-B", str(TOOL), *[str(a) for a in args]], input=stdin, capture_output=True, text=True,
                          cwd=cwd, env=env)


def shard_text(*shards):
    return "".join("# shard %d\n" % (k + 1) + "".join(e + "\n" for e in s) for k, s in enumerate(shards))


# =====================================================================================================================
# plan
# =====================================================================================================================

def test_plan_puts_files_largest_first_into_the_lightest_shard():
    durations = {"tests/test_a.py::t1": 5.0, "tests/test_a.py::t2": 4.0,     # a: 9
                 "tests/test_b.py::t": 8.0,                                    # b: 8
                 "tests/test_c.py::t": 6.0,                                    # c: 6
                 "tests/test_d.py::t1": 2.0, "tests/test_d.py::t2": 1.0,      # d: 3
                 "tests/test_e.py::t": 1.0}                                    # e: 1; total 27, share 9
    # a -> 1 (9), b -> 2 (8), c -> 3 (6), d -> 3 (9), e -> 2 (9)
    assert S.plan(durations, 3) == [["tests/test_a.py"], ["tests/test_b.py", "tests/test_e.py"], ["tests/test_c.py", "tests/test_d.py"]]


def test_plan_splits_a_file_over_the_even_share_by_test():
    durations = {"tests/test_big.py::t%d" % i: 3.0 for i in range(4)}         # big: 12
    durations.update({"tests/test_s.py::t": 2.0, "tests/test_r.py::t": 1.0})  # total 15, share 7.5
    shards = S.plan(durations, 2)
    entries = [e for s in shards for e in s]
    assert "tests/test_big.py" not in entries
    assert sorted(e for e in entries if e.startswith("tests/test_big.py::")) == sorted(i for i in durations if "test_big" in i)
    assert ["tests/test_big.py::t0", "tests/test_big.py::t2", "tests/test_s.py"] == shards[0]
    assert ["tests/test_big.py::t1", "tests/test_big.py::t3", "tests/test_r.py"] == shards[1]


def test_plan_keeps_a_file_at_exactly_the_share_whole():
    durations = {"tests/test_a.py::t1": 2.0, "tests/test_a.py::t2": 2.0, "tests/test_b.py::t": 4.0}   # share 4: a is not over it
    assert S.plan(durations, 2) == [["tests/test_a.py"], ["tests/test_b.py"]]


def test_plan_names_every_test_once():
    durations = {"tests/test_%s.py::t%d" % (f, i): float((i * 7 + len(f)) % 5 + 1) for f in "abcdefg" for i in range(6)}
    durations.update({"tests/test_huge.py::t%d" % i: 9.0 for i in range(12)})
    shards = S.plan(durations, 4)
    covered = []
    for s in shards:
        for e in s:
            covered += [i for i in durations if i == e or i.split("::")[0] == e]
    assert sorted(covered) == sorted(durations)


def test_plan_is_deterministic_whatever_the_input_order():
    durations = {"tests/test_%02d.py::t%d" % (f, i): float((f * 3 + i) % 4 + 1) for f in range(12) for i in range(5)}
    durations.update({"tests/test_huge.py::t%d" % i: 4.0 for i in range(20)})
    first = S.plan(durations, 6)
    reversed_order = dict(reversed(list(durations.items())))
    assert S.plan(reversed_order, 6) == first
    assert S.plan(dict(sorted(durations.items(), key=lambda kv: kv[1])), 6) == first


def test_plan_breaks_equal_loads_by_shard_number_and_equal_files_by_name():
    durations = {"tests/test_b.py::t": 1.0, "tests/test_a.py::t": 1.0, "tests/test_c.py::t": 1.0}
    assert S.plan(durations, 3) == [["tests/test_a.py"], ["tests/test_b.py"], ["tests/test_c.py"]]


def test_plan_lists_each_shard_s_entries_by_name():
    assert S.plan({"tests/test_b.py::t": 5.0, "tests/test_a.py::t": 1.0}, 1) == [["tests/test_a.py", "tests/test_b.py"]]


def test_plan_keeps_a_file_of_one_test_whole_even_over_the_share():
    assert S.plan({"tests/test_a.py::t": 10.0, "tests/test_b.py::t": 1.0}, 2) == [["tests/test_a.py"], ["tests/test_b.py"]]


def test_plan_leaves_a_shard_empty_when_there_are_fewer_files_than_shards():
    assert S.plan({"tests/test_a.py::t": 1.0}, 3) == [["tests/test_a.py"], [], []]


@pytest.mark.parametrize("durations, why", [
    ({}, "no test"),
    ({"tests/test_a.py::t": -1.0}, "negative"),
    ({"tests/test_a.py::t": "3"}, "not a number"),
    ({"tests/test_a.py::t": True}, "not a number"),
    ({"tests/test_a.py::t": float("nan")}, "not a finite number"),
    ({"tests/test_a.py": 1.0}, "not a test node id"),
])
def test_plan_refuses_durations_it_cannot_plan_from(durations, why):
    with pytest.raises(S.ShardError, match=why):
        S.plan(durations, 2)


def test_plan_refuses_fewer_than_one_shard():
    with pytest.raises(S.ShardError, match="at least one shard"):
        S.plan({"tests/test_a.py::t": 1.0}, 0)


def test_plan_command_writes_the_list_and_prints_counts_but_no_seconds(tmp_path):
    durations = {"tests/test_a.py::t1": 13.25, "tests/test_a.py::t2": 17.5, "tests/test_b.py::t": 29.75, "tests/test_c.py::t": 11.125}
    src = tmp_path / "durations.json"
    src.write_text(json.dumps(durations), encoding="utf-8")
    out = tmp_path / "shards.txt"
    r = tool("plan", src, out, "--shards", 2)
    assert r.returncode == 0, r.stdout + r.stderr
    text = out.read_text(encoding="utf-8")
    assert text == shard_text(["tests/test_a.py"], ["tests/test_b.py", "tests/test_c.py"])
    assert b"\r" not in out.read_bytes()
    for printed in (r.stdout, r.stderr, text):
        for sec in ("13.25", "17.5", "29.75", "11.125", "30.75", "40.875", "71.625", "35.8"):
            assert sec not in printed
        assert not re.search(r"\d\s*s\b|\bsec", printed)
    assert re.search(r"^shard 1: 1 file\(s\), 2 test\(s\)$", r.stdout, re.M), r.stdout
    assert re.search(r"^shard 2: 2 file\(s\), 2 test\(s\)$", r.stdout, re.M), r.stdout


def test_plan_command_counts_the_files_of_a_shard_that_holds_a_split_file_s_ids_once(tmp_path):
    # test_a.py is over the share and split by test: shard 1 takes two of its ids (one file), shard 2 the third and b
    durations = {"tests/test_a.py::t1": 10.0, "tests/test_a.py::t2": 10.0, "tests/test_a.py::t3": 10.0, "tests/test_b.py::t": 1.0}
    src = tmp_path / "durations.json"
    src.write_text(json.dumps(durations), encoding="utf-8")
    out = tmp_path / "shards.txt"
    r = tool("plan", src, out, "--shards", 2)
    assert r.returncode == 0, r.stdout + r.stderr
    assert out.read_text(encoding="utf-8") == shard_text(["tests/test_a.py::t1", "tests/test_a.py::t3"],
                                                         ["tests/test_a.py::t2", "tests/test_b.py"])
    assert re.search(r"^shard 1: 1 file\(s\), 2 test\(s\)$", r.stdout, re.M), r.stdout
    assert re.search(r"^shard 2: 2 file\(s\), 2 test\(s\)$", r.stdout, re.M), r.stdout


def test_plan_command_refuses_a_file_it_cannot_read(tmp_path):
    src = tmp_path / "durations.json"
    src.write_text("{not json", encoding="utf-8")
    r = tool("plan", src, tmp_path / "out.txt", "--shards", 2)
    assert r.returncode == 2
    assert not (tmp_path / "out.txt").exists()


def test_plan_command_refuses_an_integer_too_large_for_a_float_with_one_line(tmp_path):
    src = tmp_path / "durations.json"
    src.write_text('{"tests/test_a.py::t": 1%s}' % ("0" * 400), encoding="utf-8")
    r = tool("plan", src, tmp_path / "out.txt", "--shards", 2)
    assert r.returncode == 2 and r.stderr.startswith("pytest_shards: ") and "Traceback" not in r.stderr, r.stderr
    assert not (tmp_path / "out.txt").exists()


# =====================================================================================================================
# the shard list
# =====================================================================================================================

def test_read_shards_reads_headers_files_and_ids():
    text = "# shard 1\ntests/test_a.py\ntests/test_b.py::t[x y]\n\n# shard 2\n# shard 3\ntests/test_c.py\n"
    assert S.read_shards(text) == [["tests/test_a.py", "tests/test_b.py::t[x y]"], [], ["tests/test_c.py"]]


def test_read_shards_reads_a_list_written_with_crlf_the_same():
    text = "# shard 1\ntests/test_a.py\ntests/test_b.py::t[x y]\n# shard 2\ntests/test_c.py\n"
    assert S.read_shards(text.replace("\n", "\r\n")) == S.read_shards(text) == [["tests/test_a.py", "tests/test_b.py::t[x y]"],
                                                                                ["tests/test_c.py"]]


@pytest.mark.parametrize("text, why", [
    ("", "no shard"),
    ("tests/test_a.py\n# shard 1\n", "before the first"),
    ("# shard 2\ntests/test_a.py\n", "out of order"),
    ("# shard 1\n# shard 1\n", "out of order"),
    ("# shard 1\n# a comment\n", "not a shard header"),
    ("# shard 1\ntests/test_a.py 12.5\n", "not a test file or node id"),
    ("# shard 1\ntests/test_a.py\n# shard 2\ntests/test_a.py\n", "twice"),
    ("# shard 1\ntests/test_a.py::t\ntests/test_a.py::t\n", "twice"),
    ("# shard 1\ntests/test_a.py\n# shard 2\ntests/test_a.py::t\n", "whole and by test"),
])
def test_read_shards_refuses_a_list_that_could_drop_or_repeat_a_test(text, why):
    with pytest.raises(S.ShardError, match=why):
        S.read_shards(text)


def test_the_committed_list_has_six_shards_and_no_number_that_reads_as_seconds():
    text = SHARDS_TXT.read_text(encoding="utf-8")
    assert "\r" not in text and text.endswith("\n")
    shards = S.read_shards(text)
    assert len(shards) == 6
    assert all(shards), "a shard the plan left empty"
    for line in text.splitlines():
        if line.startswith("#"):
            assert re.fullmatch(r"# shard [1-6]", line), line
            continue
        assert re.fullmatch(r"tests/[A-Za-z0-9_/]+\.py(::\S.*)?", line), line
        # a time after a test id or file: "12", "12.5", "12.5s", "0:12" at the line's end, outside the brackets of an id
        assert not re.search(r"(\.py|\])\s*[\s,:=]\s*\d+([.:]\d+)?\s*s?$", line), line
        assert not re.search(r"\s\d+(\.\d+)?\s*s?$", line), line


# =====================================================================================================================
# select
# =====================================================================================================================

COLLECTED = [
    "tests/test_a.py::t1", "tests/test_a.py::t2",
    "tests/test_big.py::t1", "tests/test_big.py::t2", "tests/test_big.py::t3[x y]", "tests/test_big.py::TestK::t4",
    "tests/test_new.py::t1", "tests/test_new.py::t2",
    "tests/test_b.py::t",
]
LISTED = [["tests/test_a.py", "tests/test_big.py::t1"], ["tests/test_big.py::t2", "tests/test_b.py"],
          ["tests/test_big.py::t3[x y]"]]


def test_select_gives_a_shard_its_listed_files_and_test_ids():
    assert S.select(LISTED, COLLECTED, 1, 3) == (["tests/test_a.py", "tests/test_big.py::t1"], [])
    assert S.select(LISTED, COLLECTED, 2, 3) == (["tests/test_big.py::t2", "tests/test_b.py"], [])


def test_select_gives_the_last_shard_every_collected_file_and_test_the_list_does_not_name():
    args, warnings = S.select(LISTED, COLLECTED, 3, 3)
    assert args == ["tests/test_big.py::t3[x y]", "tests/test_big.py::TestK::t4", "tests/test_new.py"]
    assert warnings == []


def test_select_shards_together_cover_every_collected_test_once():
    ran = []
    for k in (1, 2, 3):
        for a in S.select(LISTED, COLLECTED, k, 3)[0]:
            ran += [i for i in COLLECTED if i == a or i.split("::")[0] == a]
    assert sorted(ran) == sorted(COLLECTED)


def test_select_skips_a_listed_file_or_test_that_is_no_longer_collected_with_a_warning():
    listed = [["tests/test_gone.py", "tests/test_a.py"], ["tests/test_big.py::gone", "tests/test_b.py"], []]
    args, warnings = S.select(listed, COLLECTED, 1, 3)
    assert args == ["tests/test_a.py"]
    assert len(warnings) == 1 and "tests/test_gone.py" in warnings[0]
    args, warnings = S.select(listed, COLLECTED, 2, 3)
    assert args == ["tests/test_b.py"]
    assert len(warnings) == 1 and "tests/test_big.py::gone" in warnings[0]


def test_select_refuses_a_shard_count_the_list_does_not_have():
    with pytest.raises(S.ShardError, match="3 shard"):
        S.select(LISTED, COLLECTED, 1, 6)
    with pytest.raises(S.ShardError, match="shard 4"):
        S.select(LISTED, COLLECTED, 4, 3)
    with pytest.raises(S.ShardError, match="shard 0"):
        S.select(LISTED, COLLECTED, 0, 3)


def test_collected_ids_reads_pytest_s_quiet_collection_and_stops_at_its_first_section():
    text = ("tests/test_a.py::t1\ntests/test_a.py::t2[a b]\ntests/test_b.py::TestK::t\n\n"
            "3 tests collected in 0.01s\n"
            "=============================== warnings summary ===============================\n"
            "tests/test_a.py::t1\n  /x/y.py:3: DeprecationWarning: z\ntests/test_z.py::t_after_the_section\n")
    assert S.collected_ids(text) == ["tests/test_a.py::t1", "tests/test_a.py::t2[a b]", "tests/test_b.py::TestK::t"]


def test_collected_ids_reads_a_collection_written_with_crlf_the_same():
    text = ("tests/test_a.py::t1\ntests/test_a.py::t2[a b]\ntests/test_b.py::TestK::t\n\n3 tests collected in 0.01s\n"
            "=============================== warnings summary ===============================\ntests/test_z.py::t\n")
    assert S.collected_ids(text.replace("\n", "\r\n")) == S.collected_ids(text) == [
        "tests/test_a.py::t1", "tests/test_a.py::t2[a b]", "tests/test_b.py::TestK::t"]


def test_collected_ids_skips_an_indented_line_even_when_it_reads_as_an_id():
    # pytest indents what it prints under an id (a warning's location, a traceback); none of it is a collected test
    text = "tests/test_a.py::t1\n  tests/test_a.py::t_quoted\n\ttests/test_b.py::t_tab\ntests/test_b.py::t\n"
    assert S.collected_ids(text) == ["tests/test_a.py::t1", "tests/test_b.py::t"]


def test_select_command_reads_the_collection_on_stdin_and_prints_one_argument_per_line(tmp_path):
    listed = tmp_path / "shards.txt"
    listed.write_text(shard_text(*LISTED), encoding="utf-8")
    stdin = "\n".join(COLLECTED) + "\n\n9 tests collected in 0.02s\n"
    r = tool("select", listed, "--shard", 3, "--of", 3, stdin=stdin)
    assert r.returncode == 0, r.stderr
    assert r.stdout == "tests/test_big.py::t3[x y]\ntests/test_big.py::TestK::t4\ntests/test_new.py\n"
    r = tool("select", listed, "--shard", 1, "--of", 6, stdin=stdin)
    assert r.returncode == 2 and r.stdout == ""


def test_select_command_warns_on_stderr_for_a_listed_file_that_is_gone(tmp_path):
    listed = tmp_path / "shards.txt"
    listed.write_text(shard_text(["tests/test_gone.py", "tests/test_a.py"], ["tests/test_b.py"]), encoding="utf-8")
    r = tool("select", listed, "--shard", 1, "--of", 2, stdin="\n".join(COLLECTED) + "\n")
    assert r.returncode == 0
    assert r.stdout == "tests/test_a.py\n"
    assert "tests/test_gone.py" in r.stderr and "warning" in r.stderr.lower()


def test_select_command_warns_when_a_shard_selects_no_test(tmp_path):
    listed = tmp_path / "shards.txt"
    listed.write_text(shard_text(["tests/test_gone.py"], ["tests/test_a.py"]), encoding="utf-8")
    r = tool("select", listed, "--shard", 1, "--of", 2, stdin="\n".join(COLLECTED) + "\n")
    assert r.returncode == 0 and r.stdout == ""
    assert "warning: shard 1 of 2 selects no test" in r.stderr


def test_select_command_refuses_an_empty_collection(tmp_path):
    listed = tmp_path / "shards.txt"
    listed.write_text(shard_text(["tests/test_a.py"]), encoding="utf-8")
    r = tool("select", listed, "--shard", 1, "--of", 1, stdin="no tests ran in 0.01s\n")
    assert r.returncode == 2 and r.stdout == ""
    assert "no test" in r.stderr


# =====================================================================================================================
# check, strip and merge
# =====================================================================================================================

def junit(*cases, suite="pytest"):
    """A junit report of (classname, name, outcome) cases, in pytest's layout (testsuites > testsuite > testcase)."""
    body = ""
    for classname, name, outcome in cases:
        inner = {"passed": "", "failed": '<failure message="boom">x</failure>', "skipped": '<skipped message="s" />',
                 "error": '<error message="e">x</error>'}[outcome]
        body += '<testcase classname="%s" name="%s" time="1.250">%s</testcase>' % (classname, name, inner)
    return ('<?xml version="1.0" encoding="utf-8"?><testsuites name="pytest tests"><testsuite name="%s" errors="0" failures="0" '
            'skipped="0" tests="%d" time="3.500" timestamp="2099-01-01T00:00:00.000000+00:00" hostname="h">%s</testsuite>'
            '</testsuites>' % (suite, len(cases), body))


CHECK_COLLECTED = ["tests/test_a.py::t1", "tests/test_a.py::t2[x.y-1]", "tests/sub/test_c.py::TestK::t3", "tests/test_b.py::t"]
CHECK_LISTED = [["tests/test_a.py"], ["tests/test_b.py"], []]


def good_junits():
    return {1: junit(("tests.test_a", "t1", "passed"), ("tests.test_a", "t2[x.y-1]", "failed")),
            2: junit(("tests.test_b", "t", "skipped")),
            3: junit(("tests.sub.test_c.TestK", "t3", "error"))}


def test_check_passes_when_every_collected_test_ran_once_whatever_its_outcome():
    assert S.check(CHECK_LISTED, CHECK_COLLECTED, good_junits()) == []


def test_check_names_a_collected_test_that_ran_in_no_shard():
    j = good_junits()
    j[3] = junit()
    problems = S.check(CHECK_LISTED, CHECK_COLLECTED, j)
    assert problems == ["missing: tests/sub/test_c.py::TestK::t3 ran in no shard"]


def test_check_names_a_test_that_ran_in_two_shards():
    j = good_junits()
    j[3] = junit(("tests.sub.test_c.TestK", "t3", "passed"), ("tests.test_b", "t", "passed"))
    problems = S.check(CHECK_LISTED, CHECK_COLLECTED, j)
    assert problems == ["twice: tests/test_b.py::t ran in shards 2 and 3"]


def test_check_counts_a_test_reported_twice_in_one_shard_as_one_run():
    # pytest writes a test that passed and then failed in teardown as two testcases of one report
    j = good_junits()
    j[2] = junit(("tests.test_b", "t", "passed"), ("tests.test_b", "t", "error"))
    assert S.check(CHECK_LISTED, CHECK_COLLECTED, j) == []


def test_check_names_a_test_that_ran_but_was_not_collected():
    j = good_junits()
    j[2] = junit(("tests.test_b", "t", "passed"), ("tests.test_b", "t_extra", "passed"))
    problems = S.check(CHECK_LISTED, CHECK_COLLECTED, j)
    assert problems == ["extra: tests.test_b::t_extra ran in shard 2 and was not collected"]


def test_check_names_a_shard_whose_report_is_missing_and_a_report_of_no_shard():
    j = good_junits()
    del j[2]
    j[4] = junit()
    problems = S.check(CHECK_LISTED, CHECK_COLLECTED, j)
    assert "no report: shard 2 of 3" in problems
    assert "extra report: shard 4 is not one of 3" in problems
    assert "missing: tests/test_b.py::t ran in no shard" in problems


def test_check_names_the_last_shard_s_report_when_it_is_the_one_missing():
    j = good_junits()
    del j[3]
    problems = S.check(CHECK_LISTED, CHECK_COLLECTED, j)
    assert "no report: shard 3 of 3" in problems
    # and when the last shard held no test, its missing report is the only problem named
    collected = [c for c in CHECK_COLLECTED if not c.startswith("tests/sub/")]
    assert S.check(CHECK_LISTED, collected, j) == ["no report: shard 3 of 3"]


def test_check_counts_every_collected_id_of_one_junit_key_as_ran_by_its_case():
    # tests/test_a.py::TestK::t and tests/test_a/TestK.py::t are both (tests.test_a.TestK, t) in a junit report: the
    # report cannot tell them apart, so its one case counts for both rather than naming the second missing
    collected = ["tests/test_a.py::TestK::t", "tests/test_a/TestK.py::t"]
    assert S.junit_key(collected[0]) == S.junit_key(collected[1])
    assert S.check([["tests/test_a.py"], []], collected, {1: junit(("tests.test_a.TestK", "t", "passed")), 2: junit()}) == []


def test_check_refuses_an_empty_collection():
    assert S.check(CHECK_LISTED, [], {1: junit(), 2: junit(), 3: junit()}) == ["no test was collected"]


def test_check_command_reads_the_reports_from_a_directory_and_exits_1_naming_each_problem(tmp_path):
    listed = tmp_path / "shards.txt"
    listed.write_text(shard_text(*CHECK_LISTED), encoding="utf-8")
    collected = tmp_path / "collected.txt"
    collected.write_text("\n".join(CHECK_COLLECTED) + "\n\n4 tests collected in 0.01s\n", encoding="utf-8")
    d = tmp_path / "junit"
    d.mkdir()
    for k, text in good_junits().items():
        (d / ("pytest-%d.xml" % k)).write_text(text, encoding="utf-8")
    r = tool("check", listed, "--collected", collected, "--junit", d)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "4 collected test(s) ran in exactly one of 3 shard(s)" in r.stdout
    (d / "pytest-3.xml").write_text(junit(), encoding="utf-8")
    r = tool("check", listed, "--collected", collected, "--junit", d)
    assert r.returncode == 1
    assert "missing: tests/sub/test_c.py::TestK::t3 ran in no shard" in r.stdout
    (d / "pytest-3.xml").write_text("<testsuites><testcase", encoding="utf-8")
    r = tool("check", listed, "--collected", collected, "--junit", d)
    assert r.returncode == 2


def test_strip_removes_every_time_and_timestamp_and_keeps_every_case(tmp_path):
    text = junit(("tests.test_a", "t1", "passed"), ("tests.test_a", "t2", "failed"), ("tests.test_b", "t", "skipped"))
    out = S.strip(text)
    assert "time=" not in out and "timestamp=" not in out
    before, after = ET.fromstring(text), ET.fromstring(out)
    cases = [(tc.get("classname"), tc.get("name"), [(c.tag, c.attrib, c.text) for c in tc]) for tc in before.iter("testcase")]
    assert cases == [(tc.get("classname"), tc.get("name"), [(c.tag, c.attrib, c.text) for c in tc]) for tc in after.iter("testcase")]
    assert ('failure', {'message': 'boom'}, 'x') in cases[1][2]
    # the runner's name goes too: the report leaves its job with outcomes only
    assert after.find("testsuite").get("tests") == "3" and "hostname=" not in out
    raw, f = tmp_path / "pytest-1.xml", tmp_path / "stripped" / "pytest-1.xml"
    raw.write_text(text, encoding="utf-8")
    r = tool("strip", raw, f)
    assert r.returncode == 0, r.stderr
    assert f.read_text(encoding="utf-8") == out
    assert not re.search(r"\b(time|timestamp|hostname)=", f.read_text(encoding="utf-8"))


def test_strip_command_never_leaves_a_report_with_its_times_at_the_path_it_writes(tmp_path):
    # the stripped copy is the only file the job uploads: a report strip cannot read leaves no file there
    raw, out = tmp_path / "pytest-1.xml", tmp_path / "stripped" / "pytest-1.xml"
    cut = junit(("tests.test_a", "t1", "passed"))[:186]
    assert 'time="' in cut
    raw.write_text(cut, encoding="utf-8")
    r = tool("strip", raw, out)
    assert r.returncode == 2 and "pytest_shards:" in r.stderr
    assert not out.exists()
    # nor may it write over the report it reads: a failure would leave the times in place
    raw.write_text(junit(("tests.test_a", "t1", "passed")), encoding="utf-8")
    for same in (raw, str(tmp_path) + "/./pytest-1.xml"):
        r = tool("strip", raw, same)
        assert r.returncode == 2 and "itself" in r.stderr
        assert 'time="1.250"' in raw.read_text(encoding="utf-8")


def test_merge_keeps_a_report_whose_root_is_a_lone_testsuite():
    lone = '<testsuite name="pytest" tests="1"><testcase classname="tests.test_a" name="t1" /></testsuite>'
    merged = ET.fromstring(S.merge([lone, junit(("tests.test_b", "t", "passed"))]))
    assert [(tc.get("classname"), tc.get("name")) for tc in merged.iter("testcase")] == [("tests.test_a", "t1"), ("tests.test_b", "t")]


def test_check_command_refuses_two_reports_for_one_shard_and_reads_no_other_name(tmp_path):
    listed = tmp_path / "shards.txt"
    listed.write_text(shard_text(*CHECK_LISTED), encoding="utf-8")
    collected = tmp_path / "collected.txt"
    collected.write_text("\n".join(CHECK_COLLECTED) + "\n", encoding="utf-8")
    d = tmp_path / "junit"
    d.mkdir()
    for k, text in good_junits().items():
        (d / ("pytest-%d.xml" % k)).write_text(text, encoding="utf-8")
    # a name that is not pytest-K.xml is no report
    (d / "pytest-3.xml.orig").write_text(junit(), encoding="utf-8")
    (d / "old-pytest-2.xml").write_text(junit(), encoding="utf-8")
    r = tool("check", listed, "--collected", collected, "--junit", d)
    assert r.returncode == 0, r.stdout + r.stderr
    # two files for one shard number: which one counts is not the check's to guess
    (d / "pytest-01.xml").write_text(good_junits()[1], encoding="utf-8")
    r = tool("check", listed, "--collected", collected, "--junit", d)
    assert r.returncode == 2 and "pytest-01.xml" in r.stderr and "pytest-1.xml" in r.stderr, r.stdout + r.stderr


def test_merge_keeps_every_case_of_every_report_for_the_twin_gate(tmp_path):
    import twin_gate
    j = good_junits()
    j[2] = junit(("tests.test_b", "t", "skipped"), ("tests.test_twin_allowlist", "test_x", "passed"))
    merged = S.merge([j[1], j[2], j[3], junit()])
    root = ET.fromstring(merged)
    assert root.tag == "testsuites"
    assert len(list(root.iter("testcase"))) == 5
    assert [c.name for c in twin_gate.junit_cases(merged, ["tests/test_twin_allowlist.py"])] == ["test_x"]
    files = []
    for k, text in j.items():
        files.append(tmp_path / ("pytest-%d.xml" % k))
        files[-1].write_text(text, encoding="utf-8")
    r = tool("merge", tmp_path / "pytest.xml", *files)
    assert r.returncode == 0, r.stderr
    assert len(list(ET.parse(str(tmp_path / "pytest.xml")).getroot().iter("testcase"))) == 5


# =====================================================================================================================
# end to end on a small tree with real pytest: plan, select, run, strip, check, merge
# =====================================================================================================================

SMALL_TREE = {
    "tests/test_one.py": "def test_a():\n    pass\n\n\ndef test_b():\n    pass\n",
    "tests/test_two.py": ("import pytest\n\n\n@pytest.mark.parametrize('v', ['x y', 'a.b', 'c/d'])\ndef test_p(v):\n    pass\n\n\n"
                          "class TestK:\n    def test_m(self):\n        pass\n"),
    "tests/sub/test_three.py": "import pytest\n\n\ndef test_s():\n    pytest.skip('s')\n\n\ndef test_f():\n    assert False\n",
    "tests/test_new.py": "def test_n():\n    pass\n",
}


def run_pytest(root, *args):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTEST_", "GIT_"))}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return subprocess.run([sys.executable, "-m", "pytest", "-o", "addopts=", "-p", "no:cacheprovider", "--rootdir", str(root),
                           *[str(a) for a in args]], cwd=root, capture_output=True, text=True, env=env)


def test_the_shards_of_a_small_tree_run_every_test_once_under_real_pytest(tmp_path):
    root = tmp_path / "tree"
    for rel, text in SMALL_TREE.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    (root / "pytest.ini").write_text("[pytest]\ntestpaths = tests\n", encoding="utf-8")
    col = run_pytest(root, "--collect-only", "-q")
    assert col.returncode == 0, col.stdout + col.stderr
    collected = S.collected_ids(col.stdout)
    assert len(collected) == 9
    # durations of an older run that did not know test_new.py: it goes to the catch-all
    durations = {i: 1.0 for i in collected if "test_new" not in i}
    durations["tests/test_two.py::test_p[x y]"] = 6.0
    durations["tests/test_gone.py::test_g"] = 1.0
    (tmp_path / "d.json").write_text(json.dumps(durations), encoding="utf-8")
    r = tool("plan", tmp_path / "d.json", tmp_path / "shards.txt", "--shards", 3)
    assert r.returncode == 0, r.stdout + r.stderr
    (tmp_path / "collected.txt").write_text(col.stdout, encoding="utf-8")
    jdir = tmp_path / "junit"
    jdir.mkdir()
    for k in (1, 2, 3):
        sel = tool("select", tmp_path / "shards.txt", "--shard", k, "--of", 3, stdin=col.stdout)
        assert sel.returncode == 0, sel.stderr
        (tmp_path / ("args-%d" % k)).write_text(sel.stdout, encoding="utf-8")
        raw, out = tmp_path / "raw" / ("pytest-%d.xml" % k), jdir / ("pytest-%d.xml" % k)
        run = run_pytest(root, "-q", "--junitxml", raw, "@" + str(tmp_path / ("args-%d" % k)))
        assert run.returncode in (0, 1), run.stdout + run.stderr
        assert tool("strip", raw, out).returncode == 0
        assert "time=" not in out.read_text(encoding="utf-8")
    chk = tool("check", tmp_path / "shards.txt", "--collected", tmp_path / "collected.txt", "--junit", jdir)
    assert chk.returncode == 0, chk.stdout + chk.stderr
    assert tool("merge", tmp_path / "pytest.xml", *sorted(jdir.glob("*.xml"))).returncode == 0
    assert len(list(ET.parse(str(tmp_path / "pytest.xml")).getroot().iter("testcase"))) == 9
    # a shard that silently ran nothing is caught
    (jdir / "pytest-2.xml").write_text(junit(), encoding="utf-8")
    chk = tool("check", tmp_path / "shards.txt", "--collected", tmp_path / "collected.txt", "--junit", jdir)
    assert chk.returncode == 1 and "missing: " in chk.stdout


# =====================================================================================================================
# the workflow
# =====================================================================================================================

def workflow_jobs():
    """{job name: its text} of tooling.yml's jobs (the lines indented by two spaces under `jobs:`)."""
    text = TOOLING.read_text(encoding="utf-8")
    body = text[text.index("\njobs:\n") + len("\njobs:\n"):]
    jobs, name = {}, None
    for line in body.split("\n"):
        m = re.match(r"^  ([A-Za-z0-9_-]+):\s*$", line)
        if m:
            name = m.group(1)
            jobs[name] = ""
        elif name is not None:
            jobs[name] += line + "\n"
    return jobs


def commands(job_text):
    """Every shell command line of a job, its backslash continuations joined."""
    out, cur = [], ""
    for line in job_text.split("\n"):
        s = line.strip()
        if s.startswith("run: "):
            s = s[len("run: "):]
        if cur:
            cur += " " + s.rstrip("\\").strip()
        else:
            cur = s.rstrip("\\").strip()
        if not s.endswith("\\"):
            out.append(cur)
            cur = ""
    return [c for c in out if c]


def pytest_flags(cmd):
    words = cmd.split()
    flags = []
    for i, w in enumerate(words):
        if w.startswith(("--ignore=", "--deselect=")):
            flags.append(w)
        if w in ("-o", "-p") and i + 1 < len(words):
            flags += [w, words[i + 1]]
    return flags


def test_the_workflow_runs_pytest_in_a_matrix_of_six_matching_the_list():
    jobs = workflow_jobs()
    assert set(jobs) == {"python", "pytest", "pytest-merge"}
    shard = jobs["pytest"]
    assert re.search(r"^      fail-fast: false$", shard, re.M)
    m = re.search(r"^        shard: \[([0-9, ]+)\]$", shard, re.M)
    assert m is not None
    assert [int(x) for x in m.group(1).split(",")] == [1, 2, 3, 4, 5, 6]
    assert len(S.read_shards(SHARDS_TXT.read_text(encoding="utf-8"))) == 6
    select = [c for c in commands(shard) if "pytest_shards.py select" in c]
    assert select == ["python -B scripts/ci/pytest_shards.py select scripts/ci/pytest-shards.txt --shard ${{ matrix.shard }} "
                      "--of ${{ strategy.job-total }} < sdv-out/collected.txt > sdv-out/shard.args"]


def test_the_merge_job_needs_all_six_and_checks_merges_and_gates():
    merge = workflow_jobs()["pytest-merge"]
    assert re.search(r"^    needs: pytest$", merge, re.M)
    assert re.search(r"^    if: \$\{\{ !cancelled\(\) \}\}$", merge, re.M)
    cmds = commands(merge)
    order = [next(i for i, c in enumerate(cmds) if c.startswith(p)) for p in (
        "pytest --collect-only -q",
        "python -B scripts/ci/pytest_shards.py check scripts/ci/pytest-shards.txt --collected sdv-out/collected.txt --junit sdv-out/junit",
        "python -B scripts/ci/pytest_shards.py merge sdv-out/pytest.xml sdv-out/junit/pytest-*.xml",
        "python -B tests/twin_gate.py sdv-out/pytest.xml",
        "if find .github tests -type f")]
    assert order == sorted(order)
    # each wiring line is exactly this, so nothing (an `|| true`, a flag) can follow it and neutralise it
    for line in ("python -B scripts/ci/pytest_shards.py check scripts/ci/pytest-shards.txt --collected sdv-out/collected.txt"
                 " --junit sdv-out/junit",
                 "python -B scripts/ci/pytest_shards.py merge sdv-out/pytest.xml sdv-out/junit/pytest-*.xml",
                 "python -B tests/twin_gate.py sdv-out/pytest.xml"):
        assert line in cmds, line
    assert re.search(r"uses: actions/download-artifact@[0-9a-f]{40}  # v[0-9.]+\n\s+with:\n\s+pattern: pytest-\*\n\s+path: sdv-out/junit\n"
                     r"\s+merge-multiple: true\n", merge)


def test_the_shard_jobs_and_the_merge_s_collection_keep_ci_s_flags_ignores_and_deselect():
    jobs = workflow_jobs()
    runs = [c for c in commands(jobs["pytest"]) if c.startswith("pytest ")]
    collects = [c for c in commands(jobs["pytest-merge"]) if c.startswith("pytest ")]
    assert len(runs) == 2 and len(collects) == 1
    for c in runs + collects:
        assert pytest_flags(c) == CI_FLAGS, c
    # each command is exactly its text, so a selection flag (-k, -x, --ignore-glob, ...) added to all three cannot pass
    ignores = " ".join(f for f in CI_FLAGS if f.startswith(("--ignore=", "--deselect=")))
    collect = "pytest --collect-only -q -o addopts= -p no:cacheprovider " + ignores + " > sdv-out/collected.txt"
    run = ("pytest -q -rfEs -o addopts= -p no:cacheprovider --junitxml=sdv-out/pytest-${{ matrix.shard }}.xml " + ignores
           + " @sdv-out/shard.args")
    assert runs == [collect, run]
    assert collects == [collect]
    assert not any(c.startswith("pytest ") for c in commands(jobs["python"]))


RAW = "sdv-out/pytest-${{ matrix.shard }}.xml"
STRIPPED = "sdv-out/stripped/pytest-${{ matrix.shard }}.xml"


def test_each_shard_strips_its_report_before_uploading_it_for_one_day():
    shard = workflow_jobs()["pytest"]
    # pytest's report, times and all, never stands at the uploaded path: only strip writes there
    assert [c for c in commands(shard) if "pytest_shards.py strip" in c] == [
        "python -B scripts/ci/pytest_shards.py strip %s %s" % (RAW, STRIPPED)]
    assert shard.count(STRIPPED) == 2
    assert " --junitxml=%s " % RAW in shard and "echo '<testsuites />' > %s\n" % RAW in shard
    strip = shard.index("strip %s %s\n" % (RAW, STRIPPED))
    upload = shard.index("uses: actions/upload-artifact@")
    assert strip < upload
    block = shard[upload:]
    assert re.search(r"^\s+name: pytest-\$\{\{ matrix.shard \}\}$", block, re.M)
    assert re.search(r"^          path: %s$" % re.escape(STRIPPED), block, re.M)
    assert re.search(r"^          retention-days: 1$", block, re.M)
    assert re.search(r"^          if-no-files-found: error$", block, re.M)
    assert block.count("if: ${{ !cancelled() }}") == 0          # its own `if` precedes `uses`
    assert shard.count("if: ${{ !cancelled() }}") == 2


def test_no_job_or_step_can_be_switched_off_or_let_fail_green():
    text = TOOLING.read_text(encoding="utf-8")
    assert "continue-on-error" not in text
    # the only conditions: the strip and upload steps and the merge job run after a failed shard too
    assert re.findall(r"^ *if:.*$", text, re.M) == ["        if: ${{ !cancelled() }}", "        if: ${{ !cancelled() }}",
                                                     "    if: ${{ !cancelled() }}"]
    assert re.search(r"\n      - name: Strip every time from the report\n(        # .*\n)+        if: \$\{\{ !cancelled\(\) \}\}\n"
                     r"        run: python -B scripts/ci/pytest_shards.py strip ", text)
    assert re.search(r"\n      - name: Hand the stripped report to the merge job\n        if: \$\{\{ !cancelled\(\) \}\}\n"
                     r"        uses: actions/upload-artifact@[0-9a-f]{40}  # v[0-9.]+\n", text)
    assert re.search(r"\n  pytest-merge:\n    # .*\n    needs: pytest\n    if: \$\{\{ !cancelled\(\) \}\}\n", text)


def test_every_run_block_of_more_than_one_command_stops_at_its_first_failure():
    text = TOOLING.read_text(encoding="utf-8")
    assert "set +e" not in text and "|| true" not in text
    blocks = 0
    for name, job in workflow_jobs().items():
        for m in re.finditer(r"^        run: \|\n((?:          .*\n|\n)+)", job, re.M):
            cmds = commands(m.group(1))
            if len(cmds) > 1:
                blocks += 1
                assert cmds[0] == "set -euo pipefail", (name, cmds[:2])
    assert blocks == 7          # mypy; the shard's generation, selection and pytest; the merge's generation, check and No-QNX


def test_an_empty_shard_writes_an_empty_report_and_runs_no_pytest():
    shard = workflow_jobs()["pytest"]
    guard = ("          set -euo pipefail\n"
             "          if [ ! -s sdv-out/shard.args ]; then\n"
             "            echo '<testsuites />' > sdv-out/pytest-${{ matrix.shard }}.xml\n"
             "            exit 0\n"
             "          fi\n"
             "          pytest -q -rfEs ")
    assert shard.count(guard) == 1
    assert re.search(r"^    strategy:\n      fail-fast: false\n      matrix:\n        shard: \[1, 2, 3, 4, 5, 6\]\n    steps:\n", shard, re.M)
    assert "include:" not in shard and "exclude:" not in shard


def test_every_job_keeps_the_runner_the_env_the_pins_and_the_pinned_actions():
    jobs = workflow_jobs()
    allowed = {"actions/checkout", "actions/setup-python", "actions/cache", "actions/upload-artifact", "actions/download-artifact"}
    for name, text in jobs.items():
        assert re.search(r"^    runs-on: ubuntu-24.04$", text, re.M), name
        assert re.search(r"^      PYTHONDONTWRITEBYTECODE: '1'$", text, re.M), name
        assert re.search(r"^      SDV_REQUIRE_GEN: '1'$", text, re.M), name
        assert PINS in text, name
        assert "python-version: '3.12'" in text, name
        assert set(re.findall(r"uses: ([^\s@]+)@", text)) <= allowed, name
    gen = re.compile(r"      - name: Read the VSS archive pin\n.*?\"\$HOME/sdv-venv/bin/python\" -B sdv/connector/gen_allowlist.py --check\n",
                     re.S)
    in_shard, in_merge = gen.search(jobs["pytest"]), gen.search(jobs["pytest-merge"])
    assert in_shard is not None and in_merge is not None
    assert in_shard.group(0) == in_merge.group(0)
    assert "ruff check" in jobs["python"] and "mypy --no-incremental" in jobs["python"]
    assert "ruff check" not in jobs["pytest"] + jobs["pytest-merge"]


# The steps as tooling.yml held them in its one job before the split: the lint job keeps its own, and both pytest
# jobs open with the same setup, so a change to one copy, or to every copy, is a change this test names.
COMMON_STEPS = r"""    steps:
      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262  # v4.4.0

      - uses: actions/setup-python@a26af69be951a213d495a4c3e4e4022e16d87065  # v5.6.0
        with:
          python-version: '3.12'

      # Pinned so a new release cannot turn a green PR red without a commit.
      - name: Install tooling
        run: |
          python -m pip install --disable-pip-version-check --require-hashes --no-deps --only-binary=:all: -r scripts/ci/requirements-tooling.lock

"""
LINT_STEPS = r"""      # The rule selection and its rationale are in pyproject.toml.
      - name: ruff
        run: ruff check --output-format=github tests sdv orin-native scripts/ci scripts/aws scripts/twin

      - name: mypy
        # Non-strict: a regression guard against syntax-level and obvious call errors.
        # These standalone image builders share a module name. Check each
        # separately so mypy reaches all of them without a duplicate module.
        # sdv/cpp joins the call above once it holds a .py file beside its build_image.py.
        run: |
          set -euo pipefail
          mypy --no-incremental --exclude '^sdv/((connector|rosvss|carlaif|carla10)/build_image|cpp/build_image)\.py$' \
            scripts/ci scripts/aws scripts/twin tests \
            sdv/connector sdv/cloud sdv/ota sdv/carla sdv/feeder sdv/ctl sdv/lane sdv/aaos \
            sdv/rosvss sdv/steershim sdv/drill sdv/carlaif sdv/cluster sdv/carla10 \
            sdv/display sdv/cpp sdv/score sdv/mappack sdv/scenenode/scenepeer.py sdv/fuzz sdv/sbom sdv/showall sdv/yocto sdv/vehicle \
            sdv/vssauth sdv/arm64/awscan.py sdv/sim/carla010_iso.py sdv/sim/carla10_iso.py sdv/sim/onedrive.py
          for f in sdv/connector/build_image.py sdv/rosvss/build_image.py sdv/carlaif/build_image.py sdv/carla10/build_image.py; do
            mypy --no-incremental "$f"
          done
          mypy --no-incremental sdv/cpp/build_image.py
          mypy --no-incremental sdv/scenenode/build_image.py

"""
VSS_STEPS = r"""      - name: Read the VSS archive pin
        id: vss-source
        run: |
""" + (
    "          python -c 'import ast; from pathlib import Path; t = ast.parse(Path(\"sdv/vss/generate.py\").read_text()); "
    "print(\"sha256=\" + next(ast.literal_eval(n.value) for n in t.body if isinstance(n, ast.Assign) and any(isinstance(x, ast.Name) "
    "and x.id == \"ARCHIVE_SHA256\" for x in n.targets)))' >> \"$GITHUB_OUTPUT\"\n") + r"""
      - name: Cache the pinned VSS archive and wheels
        uses: actions/cache@0057852bfaa89a56745cba8c7296529d2fc39830  # v4.3.0
        with:
          path: |
            ~/sdv-cache/vss-v6.0.tar.gz
            ~/.cache/pip
          key: ${{ runner.os }}-py312-vss-${{ steps.vss-source.outputs.sha256 }}-${{ hashFiles('sdv/vss/requirements.lock') }}

      - name: Generate the VSS contracts and twin allowlist
        # The generator checks the source-tag archive's SHA and embedded
        # commit before extraction. Dependencies come only from the hash lock.
        run: |
          set -euo pipefail
          python -m venv "$HOME/sdv-venv"
          "$HOME/sdv-venv/bin/python" -m pip install --disable-pip-version-check \
            --require-hashes --no-deps --only-binary=:all: -r sdv/vss/requirements.lock
          "$HOME/sdv-venv/bin/python" -B sdv/vss/generate.py
          "$HOME/sdv-venv/bin/python" -B sdv/connector/gen_allowlist.py
          "$HOME/sdv-venv/bin/python" -B sdv/connector/gen_allowlist.py --check

"""
NO_QNX_STEP = r"""      - name: No QNX artefact may enter CI or fixtures
        # A licence check, enforced rather than promised. If a QNX-derived
        # binary is ever added under .github/ or tests/, this fails the build.
        run: |
          set -euo pipefail
          if find .github tests -type f \
               \( -name '*.ifs' -o -name '*.bin' -o -name '*.sym' -o -name '*.kimg' \
                  -o -name '*.so' -o -name '*.a' -o -name '*.o' \) | grep . ; then
            echo "::error::a binary artefact was found under .github/ or tests/"
            exit 1
          fi
          echo "ok: no binary or QNX-derived artefact under .github/ or tests/"
"""


def test_the_lint_job_and_the_shared_setup_keep_their_text_from_before_the_split():
    jobs = workflow_jobs()
    steps = {name: text[text.index("    steps:\n"):] for name, text in jobs.items()}
    assert steps["python"] == COMMON_STEPS + LINT_STEPS
    for name in ("pytest", "pytest-merge"):
        assert steps[name].startswith(COMMON_STEPS + VSS_STEPS), name
    assert steps["pytest-merge"].endswith("\n" + NO_QNX_STEP + "\n")
    assert TOOLING.read_text(encoding="utf-8").count(NO_QNX_STEP) == 1


def test_the_workflow_keeps_its_header_claims_and_stays_ascii_with_lf():
    data = TOOLING.read_bytes()
    assert b"\r" not in data and all(ch < 128 for ch in data)
    text = data.decode("ascii")
    for claim in ("# Lint and native tests only. No QNX compiler, binary, header or guest runs here.",
                  "# KVM elsewhere boots a startup-qemu-virt that is ours, not a QNX-supported configuration;",
                  "# no timing claim attaches to that boot."):
        assert claim in text
    assert "--durations" not in text


def test_the_workflow_keeps_its_triggers_and_its_read_only_permissions():
    # every push and every pull request runs it, and its token can read the repository and do nothing else
    text = TOOLING.read_text(encoding="utf-8")
    assert "\n\non:\n  push:\n  pull_request:\n\npermissions:\n  contents: read\n\njobs:\n" in text
    assert len(re.findall(r"^on:", text, re.M)) == 1 and text.count("permissions:") == 1     # no job widens its token
    assert "timeout-minutes" not in text


def test_the_tool_and_the_list_are_lf_only():
    for p in (TOOL, SHARDS_TXT, Path(__file__)):
        assert b"\r" not in p.read_bytes(), p
