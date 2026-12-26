"""Unit tests for the claims-gate helpers.

These test the LOGIC, against small synthetic fixtures, never against run
data. A test that asserted a real run's delta would fail the day a new run is
appended, which is the gate's job, not a unit test's -- and since 2026-09-27 no
run data is committed at all (NC QDL v7 4.6(i)). Every value below is invented.
"""
import os
import re
import subprocess

import pytest

import claims_lib as C


# --------------------------------------------------------------------------
# statistics
# --------------------------------------------------------------------------


def test_median_odd_and_even():
    assert C.median([3, 1, 2]) == 2.0
    # The even case is why this is not sorted(v)[len(v)//2].
    assert C.median([1, 2, 3, 4]) == 2.5
    assert C.median([5]) == 5.0


def test_median_does_not_mutate_input():
    values = [3, 1, 2]
    C.median(values)
    assert values == [3, 1, 2]


def test_median_empty_raises():
    with pytest.raises(ValueError):
        C.median([])


def test_pct_delta_basic_and_negative():
    assert C.pct_delta(100, 125) == pytest.approx(25.0)
    assert C.pct_delta(100, 75) == pytest.approx(-25.0)
    assert C.pct_delta(100, 100) == pytest.approx(0.0)


def test_pct_delta_zero_base_matches_delta_awk():
    # delta.awk returns 0 for a zero base rather than dividing; the two
    # implementations must agree on the edge case or CI and the published
    # report could disagree.
    assert C.pct_delta(0, 500) == 0.0


def test_ratio():
    assert C.ratio(2, 5) == pytest.approx(2.5)
    with pytest.raises(ZeroDivisionError):
        C.ratio(0, 5)


def test_span():
    assert C.span([1040, 1000, 1020]) == 40


def test_close_enough_respects_claim_precision():
    # A claim quotes +12.3%; the recomputation is 12.2992...
    assert C.close_enough(12.3, 12.29923, 1)
    # ... but a genuinely different number must not pass at that precision.
    assert not C.close_enough(12.3, 12.8, 1)
    assert C.close_enough(1.25, 1.2526, 2)
    assert not C.close_enough(1.25, 1.29, 2)


# --------------------------------------------------------------------------
# boot-times parsing
# --------------------------------------------------------------------------


def test_parse_boot_times_reads_runs_and_unit(fixtures_dir):
    values, unit = C.parse_boot_times(os.path.join(fixtures_dir, "boot-times-hostA-n5.txt"))
    assert values == [1000, 1010, 1020, 1030, 1040]
    assert unit == "ms"


def test_parse_boot_times_ignores_numbers_in_comments(fixtures_dir):
    """The header quotes 'median 99999 ms' in prose; it must not become data."""
    values, _ = C.parse_boot_times(os.path.join(fixtures_dir, "boot-times-hostA-n5.txt"))
    assert 99999 not in values
    assert len(values) == 5


def test_parse_boot_times_reports_seconds_as_seconds(fixtures_dir):
    """The unit is carried, not assumed -- this is what makes the unit gate real."""
    values, unit = C.parse_boot_times(os.path.join(fixtures_dir, "boot-times-seconds-n3.txt"))
    assert unit == "s"
    assert values == [1000, 1020, 1040]


def test_boot_times_fixture_pair_gives_exact_delta_and_ratio(fixtures_dir):
    a, _ = C.parse_boot_times(os.path.join(fixtures_dir, "boot-times-hostA-n5.txt"))
    b, _ = C.parse_boot_times(os.path.join(fixtures_dir, "boot-times-hostB-n5.txt"))
    assert C.median(a) == 1020
    assert C.median(b) == 1275
    assert C.pct_delta(C.median(a), C.median(b)) == pytest.approx(25.0)
    assert C.ratio(C.median(a), C.median(b)) == pytest.approx(1.25)


@pytest.mark.parametrize("line", ["run 3: 12.5 ms", "  run 3: 300 ms", "run 3: 1,000 ms", "run 3: failed"])
def test_parse_boot_times_refuses_a_run_line_it_cannot_read(tmp_path, line):
    p = tmp_path / "boots.txt"
    p.write_text("# run 9: 9 ms\nrun 1: 100 ms\nrun 2: 200 ms\n%s\n" % line, encoding="utf-8")
    with pytest.raises(ValueError, match="run"):
        C.parse_boot_times(str(p))


def test_parse_boot_times_rejects_a_file_with_no_runs(tmp_path):
    p = tmp_path / "empty.txt"
    p.write_text("# only a header\n", encoding="utf-8")
    with pytest.raises(ValueError):
        C.parse_boot_times(str(p))


# --------------------------------------------------------------------------
# IPC CSV parsing -- the two committed files are structurally asymmetric
# --------------------------------------------------------------------------


def test_parse_ipc_csv_with_header_row(fixtures_dir):
    rows = C.parse_ipc_csv(os.path.join(fixtures_dir, "ipc-with-header.csv"))
    assert len(rows) == 1
    assert rows[0]["samples"] == 15
    assert rows[0]["p50_ns"] == 1000000


def test_parse_ipc_csv_without_header_row(fixtures_dir):
    rows = C.parse_ipc_csv(os.path.join(fixtures_dir, "ipc-headerless.csv"))
    assert len(rows) == 3
    assert rows[0]["samples"] == 100000


def test_last_row_is_the_compared_row(fixtures_dir):
    """Row selection changes the answer, so it is pinned by a test.

    The headerless fixture has the shape the hw CSV had: two large rows
    followed by a small one. diff-results.sh compares the LAST one.
    """
    rows = C.parse_ipc_csv(os.path.join(fixtures_dir, "ipc-headerless.csv"))
    assert C.last_row(rows)["samples"] == 15
    assert C.last_row(rows)["p50_ns"] == 1100000


def test_count_rows_with_samples(fixtures_dir):
    rows = C.parse_ipc_csv(os.path.join(fixtures_dir, "ipc-headerless.csv"))
    assert C.count_rows_with_samples(rows, 100000) == 2
    assert C.count_rows_with_samples(rows, 15) == 1


def test_parse_ipc_csv_rejects_malformed_row(tmp_path):
    p = tmp_path / "bad.csv"
    p.write_text("1,2,3\n", encoding="utf-8")
    with pytest.raises(ValueError):
        C.parse_ipc_csv(str(p))


def test_notes_field_keeps_embedded_commas(tmp_path):
    """notes is free text and the last field; splitting must not truncate it."""
    p = tmp_path / "n.csv"
    p.write_text("1,2,48,3,4,5,1000000000,a,b,c\n", encoding="utf-8")
    rows = C.parse_ipc_csv(str(p))
    assert rows[0]["notes"] == "a,b,c"


# --------------------------------------------------------------------------
# sentence analysis -- the heart of the denylist
# --------------------------------------------------------------------------


def test_split_sentences_reflows_wrapped_prose():
    """A line-based matcher splits this claim from its negation; this must not."""
    text = "Not a reproduction of DRIVE OS, and not a\ncertified hypervisor. Next sentence."
    sentences = C.split_sentences(text)
    assert any("not a certified hypervisor" in s.lower() for s in sentences)


def test_negated_sentences_are_not_assertions():
    for s in [
        "Nothing in it is certified.",
        "No certified Type-1 isolation, no quantified freedom from interference.",
        "This is not DRIVE OS and not a certified hypervisor.",
        "ASIL-D certification | None.",
    ]:
        assert C.classify_sentence(s) == "negated", s


def test_planned_markings_are_not_assertions():
    assert C.classify_sentence("Graviton3 was the design intent.") == "planned"
    assert C.classify_sentence("The Graviton runtime leg was never built.") in ("negated", "planned")


def test_a_real_assertion_is_flagged():
    assert C.classify_sentence("Measured on Graviton under KVM at 1.2 ms.") == "asserted"
    assert C.classify_sentence("The system is ASIL-D certified.") == "asserted"


def test_scan_denylist_ignores_honest_denials_but_catches_claims(tmp_path):
    rules_file = tmp_path / "deny.txt"
    rules_file.write_text(
        "# comment line\n"
        "\\bASIL\\b\tno ASIL claim is supportable\n"
        "\\bGraviton\\b  the Graviton leg was never built\n",
        encoding="utf-8",
    )
    rules = C.load_denylist(str(rules_file))
    assert len(rules) == 2
    assert rules[0][1] == "no ASIL claim is supportable"

    honest = "Nothing here is ASIL-D certified. Graviton3 was the design intent."
    assert C.scan_denylist(honest, rules) == []

    dishonest = "The Safety guest is ASIL-D qualified for production."
    hits = C.scan_denylist(dishonest, rules)
    assert len(hits) == 1
    assert hits[0][0] == "\\bASIL\\b"


def test_a_scoped_exemption_clears_only_its_tagged_rule():
    """FOUND 2026-09-22 by review: an exemption clears a whole sentence, so one
    written for the cloud-IPC rules also cleared the ASIL rule on the same
    sentence. `{tag}` scopes it to the rules whose reason starts `[tag]`."""
    rules = [(r"\bASIL\b", "no ASIL claim is supportable"),
             (r"\ba1\.metal\b[^.]{0,80}\blatency\b", "[cloud-ipc] no such cloud figure")]
    scoped = [(r"{cloud-ipc}\ba1\.metal\b[^\n]*\bladder\b", "the ladder did run")]
    ok = "On a1.metal the ladder measured latency to the guest."
    assert C.scan_denylist(ok, rules) != []
    assert C.scan_denylist(ok, rules, scoped) == []
    bad = "On a1.metal the ladder measured latency and made the guest ASIL-D."
    hits = C.scan_denylist(bad, rules, scoped)
    assert [h[0] for h in hits] == [r"\bASIL\b"], hits
    # An unscoped exemption still clears every rule, as before.
    assert C.scan_denylist(bad, rules, [(r"\ba1\.metal\b", "global")]) == []
    assert C.split_exemption("{cloud-ipc}x") == ("cloud-ipc", "x")
    assert C.split_exemption("x{2}") == (None, "x{2}")
    assert C.rule_tag("[cloud-ipc] why") == "cloud-ipc" and C.rule_tag("why") is None


def test_load_denylist_skips_comments_and_blanks(tmp_path):
    p = tmp_path / "d.txt"
    p.write_text("\n# just a comment\n\n\\bfoo\\b\twhy foo is banned\n", encoding="utf-8")
    assert C.load_denylist(str(p)) == [("\\bfoo\\b", "why foo is banned")]


# --------------------------------------------------------------------------
# log parsing
# --------------------------------------------------------------------------


def test_serial_byte_markers(tmp_path):
    p = tmp_path / "cap.txt"
    p.write_text(
        "### ARM: control\n### serial bytes: 12\nnoise 999\n### ARM: fix\n### serial bytes: 3456\n",
        encoding="utf-8",
    )
    assert C.serial_byte_markers(str(p)) == [12, 3456]


def test_serial_bytes_are_platform_independent(tmp_path):
    """A serial-byte count must not depend on the checkout's line endings.

    This is a regression test for a real CI failure (2026-09-19): the gate
    derived a serial-byte claim from os.path.getsize(), which reads one byte
    more in a CRLF worktree than on a Linux runner for the same commit, because
    .gitattributes normalises the capture to LF. Both spellings below must
    produce the same answer. The capture line is synthetic.
    """
    crlf = tmp_path / "crlf.txt"
    crlf.write_bytes(b"fixture line\r\n")
    lf = tmp_path / "lf.txt"
    lf.write_bytes(b"fixture line\n")

    assert C.serial_bytes_on_the_wire(str(crlf)) == 14
    assert C.serial_bytes_on_the_wire(str(lf)) == 14
    # The naive measure is exactly the trap this replaced.
    assert C.file_size(str(crlf)) != C.file_size(str(lf))


def test_serial_bytes_count_a_byte_that_is_not_utf8_as_one(tmp_path):
    p = tmp_path / "noise.txt"
    p.write_bytes(b"ab\xff\xfe\r\ncd\n")
    assert C.serial_bytes_on_the_wire(str(p)) == 10


def test_serial_bytes_multi_line_capture(tmp_path):
    p = tmp_path / "m.txt"
    p.write_bytes(b"one\ntwo\n")
    # 3 + 2 + 3 + 2 = 10 on the wire, whatever the checkout produced.
    assert C.serial_bytes_on_the_wire(str(p)) == 10


def test_sentinel_counts(tmp_path):
    p = tmp_path / "s.txt"
    p.write_text("sentinel_recoveries=3 sentinel_bounces=0\n", encoding="utf-8")
    assert C.sentinel_counts(str(p)) == (3, 0)


def test_a_figure_ends_where_no_word_character_follows():
    """FOUND 2026-09-27: the unit used to end at \\b, and "%" and the
    multiplication sign are non-word characters, so a percentage or a ratio
    followed by a space, "**" or a full stop was never a figure. Synthetic text."""
    assert C.extract_figures("B is **+12.3%** slower, 2.5\u00d7 at most.") == [
        ("12.3", "%"), ("2.5", "\u00d7")]
    assert C.extract_figures("a 40 ms span, then 7 s.") == [("40", "ms"), ("7", "s")]
    # ... and what the boundary was for still holds: a unit glued to more
    # letters or digits is not a unit.
    assert C.extract_figures("5 msg, 3 samples, 0x5A, SDP 8.0") == []


def test_the_gate_finds_all_it_found_before_and_more():
    """The gate may only become stricter. `before` is its pattern as it was when the guard and the gate came to
    share one; each text it finds a figure in still holds one. Synthetic numbers."""
    before = re.compile(r"(\d+(?:\.\d+)?)\s*(ms|us|\u00b5s|ns|s|%|x|\u00d7|MB|GB|KB|MHz|GHz)(?!\w)", re.I)
    held = ["p99_412us", "v4.1e2 us", "took ...412 us", "v1.2.412 us", "R36.4.7 s", "t2ms", "412us/iter", "1,412 us"]
    for text in held:
        assert before.search(text) and C.extract_figures(text), text
    more = ["**412** us", "_412 us_", "_25.0 %_", "`412` us", "| 412 | us |", "412-us", "412&nbsp;us", "7 minutes",
            "a 7-minute run", "5 min", "2 hours", "30 percent", "30 per cent", "900 Mbit/s", "1.2 Gbps", "70 \u00b0C",
            "30 frames per second", ".5 ms"]
    for text in more:
        assert len(C.extract_figures(text)) == 1, text
    assert C.extract_figures("4.1e2 us, .5 ms") == [("4.1e2", "us"), (".5", "ms")], "the whole number, once"
    for text in ("3 times", "4 cycles", "| 3 | xen |", "2-step", "5 minor", "pages 3-4", "| 412 |\n| s |"):
        assert C.extract_figures(text) == [], text


def test_read_is_utf8_regardless_of_platform_default(tmp_path):
    """The status table carries emoji; a cp950/cp1252 default would break here
    on a Windows box while passing in CI -- the worst failure shape."""
    p = tmp_path / "u.txt"
    p.write_bytes("✅ done \U0001f7e1 in progress\n".encode("utf-8"))
    assert "✅" in C._read(str(p))

# --------------------------------------------------------------------------
# GitHub metadata -- the gate's one network call, and its degradation
# --------------------------------------------------------------------------


def test_repo_slug_from_env_wins(monkeypatch):
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/name")
    assert C.repo_slug_from_git(".") == "owner/name"


@pytest.mark.parametrize("origin", [
    "https://github.com/example-owner/example-repo.git",
    "https://github.com/example-owner/example-repo",
    "https://github.com/example-owner/example-repo/",
    "git@github.com:example-owner/example-repo.git",
])
def test_repo_slug_from_git_remote(tmp_path, monkeypatch, origin):
    # A repository of the test's own: a checkout's origin is whatever it was cloned from, or nothing.
    # No git setting of the session that runs pytest reaches it either. With GIT_DIR in the
    # environment, `git init` and `git remote add` would write into the repository it names.
    monkeypatch.delenv("GITHUB_REPOSITORY", raising=False)
    for name in [k for k in os.environ if k.startswith("GIT_")]:
        monkeypatch.delenv(name)
    fixture = tmp_path / "fixture-repo"
    fixture.mkdir()
    subprocess.run(["git", "init", "-q", str(fixture)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(fixture), "remote", "add", "origin", origin], check=True, capture_output=True)
    assert C.repo_slug_from_git(str(fixture)) == "example-owner/example-repo"


def test_repo_slug_returns_none_outside_a_repo(tmp_path, monkeypatch):
    monkeypatch.delenv("GITHUB_REPOSITORY", raising=False)
    assert C.repo_slug_from_git(str(tmp_path)) is None


def test_github_description_degrades_instead_of_raising():
    """The description check must never be able to fail the gate.

    Network down, rate limited, bad slug -- all return (None, reason) so the
    caller prints "skipped". The gate's real work is offline arithmetic.
    """
    desc, why = C.github_description("this-owner-does-not-exist/nor-does-this", timeout=5)
    assert desc is None
    assert why


def test_denylist_catches_a_bad_description():
    """The exact 2026-09-20 case: the repo description asserted a cloud leg on
    AWS Graviton that README says in three places was never built."""
    rules = C.load_denylist("scripts/ci/claim-denylist.txt")
    bad = ("Digital Twin design of NVIDIA DRIVE OS dual-VM partitioning - QNX SDP 8.0 "
           "+ Linux on AWS Graviton (cloud twin) and Jetson Orin Nano (hardware twin).")
    hits = C.scan_denylist(bad, rules)
    assert any("Graviton" in pattern for pattern, _why, _s in hits)

    good = ("Digital Twin design of NVIDIA DRIVE OS dual-VM partitioning: QNX SDP 8.0 "
            "beside Linux on a Jetson Orin Nano, with QNX as a KVM guest. Nothing is "
            "certified; every limit is documented.")
    assert C.scan_denylist(good, rules) == []


def _arm_files(d, arm, p50s_ms):
    import json
    for r, v in enumerate(p50s_ms, 1):
        (d / ("lat-%s_r%d.json" % (arm, r))).write_text(json.dumps(
            {"summary": {"tag": "%s_r%d" % (arm, r), "n": 1000, "p50_ms": v}}))


def test_paired_p50_is_the_median_of_within_round_differences(tmp_path):
    """Not the difference of the two medians: here those disagree on purpose.
    arm - ref per round = +200, +10, +10 us  -> paired median +10 us,
    while median(arm) - median(ref) = 300 - 200 = +100 us. (A first version of
    this fixture had both estimators at +10 us and so could not tell them apart;
    a mutation check caught it.)"""
    _arm_files(tmp_path, "ref", [0.100, 0.200, 0.300])
    _arm_files(tmp_path, "arm", [0.300, 0.210, 0.310])
    value, k = C.paired_p50_us(str(tmp_path), "arm", "ref")
    assert k == 3 and abs(value - 10.0) < 1e-6


def test_paired_p50_refuses_arms_with_different_rounds(tmp_path):
    """A stalled or missing round must not shrink k in silence."""
    _arm_files(tmp_path, "ref", [0.100, 0.200, 0.300])
    _arm_files(tmp_path, "arm", [0.110, 0.210])
    with pytest.raises(ValueError, match="different rounds"):
        C.paired_p50_us(str(tmp_path), "arm", "ref")


def test_paired_contrast_is_taken_round_by_round(tmp_path):
    """A difference of differences, per round, then the median. Here the per-round
    values of (D - B) - (Du - Bu) are +8, +58, +50 us -> median +50, while the same
    expression built from each arm's own median gives +8 us."""
    _arm_files(tmp_path, "D", [0.200, 0.300, 0.250])
    _arm_files(tmp_path, "B", [0.050, 0.050, 0.050])
    _arm_files(tmp_path, "Du", [0.192, 0.242, 0.300])
    _arm_files(tmp_path, "Bu", [0.050, 0.050, 0.150])
    value, k = C.paired_contrast_us(str(tmp_path), ["D", "Bu"], ["B", "Du"])
    assert k == 3 and abs(value - 50.0) < 1e-6
    one, _ = C.paired_contrast_us(str(tmp_path), ["D"], ["B"])
    two, _ = C.paired_p50_us(str(tmp_path), "D", "B")
    assert abs(one - two) < 1e-9, "one-against-one must agree with paired_p50_us"


def test_paired_contrast_refuses_arms_with_different_rounds(tmp_path):
    _arm_files(tmp_path, "D", [0.2, 0.3, 0.4])
    _arm_files(tmp_path, "B", [0.1, 0.1])
    with pytest.raises(ValueError, match="different rounds"):
        C.paired_contrast_us(str(tmp_path), ["D"], ["B"])
