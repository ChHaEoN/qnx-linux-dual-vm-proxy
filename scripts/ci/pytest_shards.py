#!/usr/bin/env python3
"""pytest_shards.py -- the hosted tooling run's pytest in shards, and the merge job's check (.github/workflows/tooling.yml).

The suite runs in a matrix of jobs, each on its own runner, each running a fixed share of the test files. The share is
planned from a serial run's per-test durations, which are seconds a run produced and stay private; only the plan's
result is committed: scripts/ci/pytest-shards.txt, a list of files and test ids per shard with no time in it.

    pytest_shards.py plan DURATIONS_JSON OUT_TXT --shards N
        DURATIONS_JSON maps test node ids to seconds. Groups the tests by file and gives the files, largest first, each
        to the lightest shard; a file whose own total is more than the even share (the total over N) is split by test
        instead, its tests placed the same way. Writes the list; prints only counts of files and tests per shard.
    pytest_shards.py select SHARD_TXT --shard K --of N
        Reads `pytest --collect-only -q`'s output on stdin and prints shard K's pytest arguments, one per line (for
        pytest's @file): its listed files and test ids that are still collected. The last shard also takes every
        collected file and test the list does not name, so a new test is never left out. A listed file or test that is
        no longer collected is skipped with a warning on stderr. A test id whose parameters hold '::' is passed as it
        is: pytest (CI's pin) reads an id's brackets before it splits the id at '::'.
    pytest_shards.py check SHARD_TXT --collected IDS_TXT --junit DIR
        The merge check: DIR holds pytest-K.xml for each shard K. Every collected test ran in exactly one shard's
        report (passed, failed, skipped or errored all count as ran); none in two; none that was not collected. Exit
        1 naming each problem.
    pytest_shards.py strip JUNIT_XML OUT_XML
        Writes a copy of the report with every time, timestamp and hostname attribute removed to OUT_XML (its directory
        made if needed), the only file that leaves the job. A report it cannot read leaves no OUT_XML, and OUT_XML may
        not be JUNIT_XML itself.
    pytest_shards.py merge OUT_XML JUNIT_XML...
        One report holding every test case of the given ones, for tests/twin_gate.py.

The list's format: `# shard K` headers, K from 1 in order, each followed by one test file path or one node id per
line. A file is either listed whole or split by test, never both, and nothing is listed twice.
Exit status: 0 done, 1 the check found a problem, 2 an input that cannot be read or used.

Does not demonstrate: that the shards take equal time on a hosted runner (the plan reads the PC's times); that a test
passed (pytest's own exit status in each shard says that); anything of the system's timing.
"""
from __future__ import annotations

import argparse
import heapq
import json
import math
import os
import re
import sys
import xml.etree.ElementTree as ET
from typing import Dict, List, Optional, Sequence, Tuple

HEADER = re.compile(r"# shard ([0-9]+)")
ENTRY = re.compile(r"\S+\.py(::.+)?")
REPORT = re.compile(r"pytest-([0-9]+)\.xml")


class ShardError(Exception):
    """An input the tool cannot plan, select or check from."""


def file_of(entry: str) -> str:
    return entry.split("::", 1)[0]


# --- plan --------------------------------------------------------------------------------------------------------------

def plan(durations: Dict[str, float], n: int) -> List[List[str]]:
    """The shards' entries (files whole, or test ids of a split file), each shard's sorted."""
    if n < 1:
        raise ShardError("a plan needs at least one shard, not %d" % n)
    if not durations:
        raise ShardError("the durations hold no test")
    files: Dict[str, List[Tuple[str, float]]] = {}
    for nid in sorted(durations):
        sec = durations[nid]
        if "::" not in nid:
            raise ShardError("%r is not a test node id" % nid)
        if isinstance(sec, bool) or not isinstance(sec, (int, float)):
            raise ShardError("the duration of %s is not a number" % nid)
        if not math.isfinite(sec):
            raise ShardError("the duration of %s is not a finite number" % nid)
        if sec < 0:
            raise ShardError("the duration of %s is negative" % nid)
        files.setdefault(file_of(nid), []).append((nid, float(sec)))
    share = math.fsum(durations.values()) / n
    units: List[Tuple[float, str]] = []
    for f, tests in files.items():
        total = math.fsum(s for _i, s in tests)
        if total > share and len(tests) > 1:
            units += [(s, i) for i, s in tests]
        else:
            units.append((total, f))
    shards: List[List[str]] = [[] for _ in range(n)]
    heap = [(0.0, k) for k in range(n)]
    for cost, entry in sorted(units, key=lambda u: (-u[0], u[1])):
        load, k = heapq.heappop(heap)
        shards[k].append(entry)
        heapq.heappush(heap, (load + cost, k))
    return [sorted(s) for s in shards]


def format_shards(shards: Sequence[Sequence[str]]) -> str:
    return "".join("# shard %d\n" % (k + 1) + "".join(e + "\n" for e in s) for k, s in enumerate(shards))


def counts(shard: Sequence[str], durations: Dict[str, float]) -> Tuple[int, int]:
    """(files, tests) of one planned shard, counted from the durations' ids."""
    whole = set(e for e in shard if "::" not in e)
    ids = set(e for e in shard if "::" in e)
    tests = [i for i in durations if i in ids or file_of(i) in whole]
    return len(set(file_of(i) for i in tests)), len(tests)


# --- the list ----------------------------------------------------------------------------------------------------------

def read_shards(text: str) -> List[List[str]]:
    """The list's shards; refuses one that could drop or repeat a test."""
    shards: List[List[str]] = []
    seen: Dict[str, int] = {}
    for n, raw in enumerate(text.split("\n"), 1):
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#"):
            m = HEADER.fullmatch(line)
            if m is None:
                raise ShardError("line %d is a comment, not a shard header: %r" % (n, line))
            if int(m.group(1)) != len(shards) + 1:
                raise ShardError("line %d: shard %s is out of order (expected shard %d)" % (n, m.group(1), len(shards) + 1))
            shards.append([])
            continue
        if not shards:
            raise ShardError("line %d stands before the first shard header: %r" % (n, line))
        if ENTRY.fullmatch(line) is None:
            raise ShardError("line %d is not a test file or node id: %r" % (n, line))
        if line in seen:
            raise ShardError("%s is listed twice (shards %d and %d)" % (line, seen[line], len(shards)))
        seen[line] = len(shards)
        shards[-1].append(line)
    if not shards:
        raise ShardError("the list holds no shard header")
    whole = set(e for e in seen if "::" not in e)
    for e in seen:
        if "::" in e and file_of(e) in whole:
            raise ShardError("%s is listed whole and by test (%s)" % (file_of(e), e))
    return shards


# --- select ------------------------------------------------------------------------------------------------------------

def collected_ids(text: str) -> List[str]:
    """The node ids of `pytest --collect-only -q`'s output, in its order, up to its first section line."""
    out: List[str] = []
    seen = set()
    for line in text.split("\n"):
        if line.startswith("="):
            break
        line = line.rstrip("\r")
        if not line or line[0].isspace() or "::" not in line or line in seen:
            continue
        seen.add(line)
        out.append(line)
    return out


def select(shards: Sequence[Sequence[str]], collected: Sequence[str], k: int, n: int) -> Tuple[List[str], List[str]]:
    """(shard K's pytest arguments, warnings). The last shard also takes what the list does not name."""
    if n != len(shards):
        raise ShardError("the list has %d shard(s), not %d" % (len(shards), n))
    if not 1 <= k <= n:
        raise ShardError("there is no shard %d of %d" % (k, n))
    ids = set(collected)
    files = set(file_of(i) for i in collected)
    args: List[str] = []
    warnings: List[str] = []
    for e in shards[k - 1]:
        if e in ids or ("::" not in e and e in files):
            args.append(e)
        else:
            warnings.append("warning: %s is listed for shard %d and is not collected: skipped" % (e, k))
    if k == n:
        named = set(e for s in shards for e in s)
        split = set(file_of(e) for e in named if "::" in e)
        added = set()
        for i in collected:
            f = file_of(i)
            if f in named or i in named:
                continue
            arg = i if f in split else f
            if arg not in added:
                added.add(arg)
                args.append(arg)
    return args, warnings


# --- check, strip, merge -----------------------------------------------------------------------------------------------

def junit_key(nid: str) -> Tuple[str, str]:
    """(classname, name) pytest's junit report gives a node id (its mangle_test_address)."""
    path, bracket, params = nid.partition("[")
    names = path.split("::")
    names[0] = re.sub(r"\.py$", "", names[0].replace("/", "."))
    names[-1] += bracket + params
    return ".".join(names[:-1]), names[-1]


def report_cases(xml_text: str) -> List[Tuple[str, str]]:
    return [(tc.get("classname") or "", tc.get("name") or "") for tc in ET.fromstring(xml_text).iter("testcase")]


def check(shards: Sequence[Sequence[str]], collected: Sequence[str], junits: Dict[int, str]) -> List[str]:
    """The merge check's problems ([] when every collected test ran in exactly one shard's report)."""
    if not collected:
        return ["no test was collected"]
    n = len(shards)
    problems: List[str] = []
    by_key: Dict[Tuple[str, str], List[str]] = {}
    for nid in collected:
        by_key.setdefault(junit_key(nid), []).append(nid)
    ran: Dict[str, List[int]] = {}
    for k in range(1, n + 1):
        if k not in junits:
            problems.append("no report: shard %d of %d" % (k, n))
    for k in sorted(junits):
        if not 1 <= k <= n:
            problems.append("extra report: shard %d is not one of %d" % (k, n))
        here = set()
        for key in report_cases(junits[k]):
            if key not in by_key:
                problems.append("extra: %s::%s ran in shard %d and was not collected" % (key[0], key[1], k))
                continue
            here.update(by_key[key])
        for nid in here:
            ran.setdefault(nid, []).append(k)
    for nid in collected:
        where = ran.get(nid, [])
        if not where:
            problems.append("missing: %s ran in no shard" % nid)
        elif len(where) > 1:
            names = [str(k) for k in where]
            problems.append("twice: %s ran in shards %s and %s" % (nid, ", ".join(names[:-1]), names[-1]))
    return problems


def strip(xml_text: str) -> str:
    """The report with every time, timestamp and hostname attribute removed; every element, its text and other attribute kept."""
    root = ET.fromstring(xml_text)
    for el in root.iter():
        el.attrib.pop("time", None)
        el.attrib.pop("timestamp", None)
        el.attrib.pop("hostname", None)
    return '<?xml version="1.0" encoding="utf-8"?>\n' + ET.tostring(root, encoding="unicode") + "\n"


def merge(xml_texts: Sequence[str]) -> str:
    """One <testsuites> report holding every test suite of the given reports."""
    out = ET.Element("testsuites", name="pytest shards")
    for text in xml_texts:
        root = ET.fromstring(text)
        out.extend(list(root) if root.tag == "testsuites" else [root])
    return '<?xml version="1.0" encoding="utf-8"?>\n' + ET.tostring(out, encoding="unicode") + "\n"


# --- the command line --------------------------------------------------------------------------------------------------

def read(path: str) -> str:
    with open(path, encoding="utf-8") as f:
        return f.read()


def write(path: str, text: str) -> None:
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="pytest_shards.py", description="the hosted tooling run's pytest in shards")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("plan")
    p.add_argument("durations")
    p.add_argument("out")
    p.add_argument("--shards", type=int, required=True)
    p = sub.add_parser("select")
    p.add_argument("shard_txt")
    p.add_argument("--shard", type=int, required=True)
    p.add_argument("--of", type=int, required=True)
    p = sub.add_parser("check")
    p.add_argument("shard_txt")
    p.add_argument("--collected", required=True)
    p.add_argument("--junit", required=True)
    p = sub.add_parser("strip")
    p.add_argument("junit_xml")
    p.add_argument("out")
    p = sub.add_parser("merge")
    p.add_argument("out")
    p.add_argument("junit_xml", nargs="+")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "plan":
            durations = json.loads(read(a.durations))
            if not isinstance(durations, dict):
                raise ShardError("%s is not a JSON object of test ids" % a.durations)
            shards = plan(durations, a.shards)
            write(a.out, format_shards(shards))
            for k, s in enumerate(shards, 1):
                print("shard %d: %d file(s), %d test(s)" % ((k,) + counts(s, durations)))
            return 0
        if a.cmd == "select":
            collected = collected_ids(sys.stdin.read())
            if not collected:
                raise ShardError("stdin holds no test id: no test was collected")
            args, warnings = select(read_shards(read(a.shard_txt)), collected, a.shard, a.of)
            for w in warnings:
                print(w, file=sys.stderr)
            if not args:
                print("warning: shard %d of %d selects no test" % (a.shard, a.of), file=sys.stderr)
            sys.stdout.write("".join(x + "\n" for x in args))
            return 0
        if a.cmd == "check":
            shards = read_shards(read(a.shard_txt))
            collected = collected_ids(read(a.collected))
            junits: Dict[int, str] = {}
            names: Dict[int, str] = {}
            for name in sorted(os.listdir(a.junit)):
                m = REPORT.fullmatch(name)
                if m is None:
                    continue
                k = int(m.group(1))
                if k in names:
                    raise ShardError("%s and %s are both shard %d's report" % (names[k], name, k))
                names[k] = name
                junits[k] = read(os.path.join(a.junit, name))
            for k in junits:
                report_cases(junits[k])
            problems = check(shards, collected, junits)
            for line in problems:
                print("check: %s" % line)
            if problems:
                return 1
            print("check: %d collected test(s) ran in exactly one of %d shard(s)" % (len(collected), len(shards)))
            return 0
        if a.cmd == "strip":
            if os.path.realpath(a.out) == os.path.realpath(a.junit_xml):
                raise ShardError("strip writes to %s, the report itself: a failure would leave its times there" % a.out)
            text = strip(read(a.junit_xml))
            os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
            write(a.out, text)
            return 0
        write(a.out, merge([read(x) for x in a.junit_xml]))
        return 0
    except (OSError, ValueError, OverflowError, ET.ParseError, ShardError) as exc:
        print("pytest_shards: %s" % exc, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
