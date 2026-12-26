"""Tests that results_guard.py fails when a result is on its way into the tree.

Every repo here is a throwaway one made under tmp_path, with synthetic text only:
no figure below was measured by anything.
"""
import os
import re
import subprocess
import sys

import pytest

import claims_lib
import results_guard as G

KNOWN_HEADER = """#!/usr/bin/env bash
# run-x.sh -- a synthetic harness.
#
# WHAT IS KNOWN. The question comes from record 20990101T-a6-x.
{known}
#
# THE RUN. n = 1000 at 2 ms spacing.
#   P1 median <= -5 us.
"""


def _git(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "r"
    r.mkdir()
    _git(r, "init", "-q")
    _git(r, "config", "user.email", "guard@example.invalid")
    _git(r, "config", "user.name", "guard test")
    _git(r, "config", "commit.gpgsign", "false")
    return r


def _commit(repo, files, message="test: a change"):
    for rel, text in files.items():
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8", newline="\n")
        _git(repo, "add", "-f", rel)
    _git(repo, "commit", "-q", "-m", message)
    return subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True,
                          check=True).stdout.strip()


def _guard(repo, *args, allowlist=None):
    return G.main(["--repo", str(repo), "--allowlist", str(allowlist or os.devnull), *args])


def test_figures_are_numbers_with_units_not_glued_to_words():
    got = [f for _s, _e, f in G.figures("at 2 ms, +71.9 us, 44.5µs, 5%, 3.75×, 555 mW")]
    assert got == ["2 ms", "71.9 us", "44.5µs", "5%", "3.75×", "555 mW"]
    assert G.figures("arms t2ms and D200us, register 0x5A, v8.0, sha 8cad8299, k=12") == []


def test_what_is_known_ends_at_a_blank_comment_or_the_next_heading():
    text = KNOWN_HEADER.format(known="# It cost +71.9 us there.")
    lines = [line for _n, line in G.known_sections(text)]
    assert lines[0].startswith("# WHAT IS KNOWN.")
    assert "# It cost +71.9 us there." in lines
    assert not any("THE RUN" in x or "P1" in x for x in lines), "the design and predictions are not in it"
    text2 = "# WHAT IS KNOWN. A.\n# still known 3 ms\n# THE RUN. 2 ms\n"
    assert [line for _n, line in G.known_sections(text2)] == ["# WHAT IS KNOWN. A.", "# still known 3 ms"]


def test_a_figure_added_to_what_is_known_fails_and_the_design_below_it_does_not(repo, capsys):
    base = _commit(repo, {"h/run-x.sh": KNOWN_HEADER.format(known="# It is in the record.")})
    _commit(repo, {"h/run-x.sh": KNOWN_HEADER.format(known="# It cost +71.9 us there.")})
    assert _guard(repo, "--base", base) == 1
    out = capsys.readouterr().out
    assert "KNOWN  h/run-x.sh" in out and "'71.9 us'" in out
    assert "'2 ms'" not in out and "'5 us'" not in out, "THE RUN and P1 are outside the section"


def test_the_reviewed_baseline_passes_and_only_additions_are_questioned(repo, capsys):
    base = _commit(repo, {"docs/a.md": "The board has 8 GB of RAM.\n"})
    _commit(repo, {"docs/a.md": "The board has 8 GB of RAM.\nIt ran 8 GB in a sentence twice: 8 GB.\n"})
    assert _guard(repo, "--base", base) == 1
    out = capsys.readouterr().out
    assert out.count("FAIL DOCS") == 2, "one 8 GB was there before; the two new ones are not"
    head2 = _commit(repo, {"docs/a.md": "The board has 8 GB of RAM.\n"})
    assert _guard(repo, "--base", head2) == 0


def test_the_root_readme_is_claims_gates_and_a_sub_readme_is_guarded(repo, capsys):
    base = _commit(repo, {"README.md": "x\n", "tools/README.md": "x\n"})
    _commit(repo, {"README.md": "p50 701 us\n", "tools/README.md": "p50 702 us\n"})
    assert _guard(repo, "--base", base) == 1
    out = capsys.readouterr().out
    assert "tools/README.md" in out and "FAIL DOCS  README.md" not in out


def test_an_allowlist_entry_clears_only_its_literal(repo, tmp_path, capsys):
    base = _commit(repo, {"docs/a.md": "x\n"})
    _commit(repo, {"docs/a.md": "halt_poll_ns 5000000, a 5 ms window. It saved 705 us.\n"})
    allow = tmp_path / "allow.txt"
    allow.write_text("docs/*.md\ta 5 ms window\tconfigured, not measured\n", encoding="utf-8")
    assert _guard(repo, "--base", base, allowlist=allow) == 1
    out = capsys.readouterr().out
    assert "'705 us'" in out and "'5 ms'" not in out


def test_an_allowlist_entry_without_a_reason_is_refused(tmp_path):
    allow = tmp_path / "allow.txt"
    allow.write_text("docs/*.md\t5 ms\n", encoding="utf-8")
    with pytest.raises(ValueError):
        G.load_allowlist(str(allow))


def test_evaluation_output_in_the_tree_fails_even_without_a_base(repo, capsys):
    _commit(repo, {"results/orin-native-port/20990101T-a6-x/results.md": "x\n",
                   "logs/sample-boot/boot.log": "x\n",
                   "results/cloud/cloud-ipc-latest.csv": "x\n",
                   "results/gicv3-nisv-debug/20990101T000000Z/summary.md": "x\n",
                   "results/orin-native-port/20260909T1100Z/m3-design.md": "a design\n"})
    assert _guard(repo) == 1
    out = capsys.readouterr().out
    assert out.count("FAIL PATHS") == 4, "the four output paths; the design folder is not one"
    assert "m3-design.md" not in out


def test_a_figure_in_a_commit_message_fails(repo, capsys):
    base = _commit(repo, {"a.txt": "x\n"})
    _commit(repo, {"a.txt": "y\n"}, message="a6: record the ladder -- arm X is 706 us ahead")
    assert _guard(repo, "--commits", base + "..HEAD") == 1
    assert "COMMIT" in capsys.readouterr().out
    base2 = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True,
                           check=True).stdout.strip()
    _commit(repo, {"a.txt": "z\n"}, message="a6: pre-register the doorbell test (record names only)")
    assert _guard(repo, "--commits", base2 + "..HEAD") == 0


def test_the_pre_push_hook_calls_the_guard_and_parses():
    hook = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "scripts", "githooks", "pre-push")
    text = open(hook, encoding="utf-8").read()
    assert "results_guard.py" in text and "--base" in text and "--commits" in text
    if sys.platform != "win32":
        assert subprocess.run(["sh", "-n", hook]).returncode == 0


@pytest.mark.parametrize("text", ["The drive took 5 s on the board.\nsampled every 5 s\n",
                                  "sampled every 5 s\nThe drive took 5 s on the board.\n"])
def test_an_allowlisted_figure_lends_no_credit_to_a_new_one_above_or_below_it(repo, tmp_path, capsys, text):
    allow = tmp_path / "allow.txt"
    allow.write_text("docs/*.md\tsampled every 5 s\tconfigured\n", encoding="utf-8")
    base = _commit(repo, {"docs/a.md": "sampled every 5 s\n"})
    assert _guard(repo, "--base", base, allowlist=allow) == 0
    _commit(repo, {"docs/a.md": text})
    assert _guard(repo, "--base", base, allowlist=allow) == 1
    out = capsys.readouterr().out
    assert out.count("FAIL DOCS") == 1 and "The drive took" in out


def test_every_markdown_file_but_the_root_readme_is_guarded(repo, capsys):
    base = _commit(repo, {"sdv/x/prereg-1.md": "x\n", "NOTES.md": "x\n", "README.md": "x\n"})
    _commit(repo, {f: "The p99 was 412 us.\n" for f in ("sdv/x/prereg-1.md", "NOTES.md", "README.md")})
    assert _guard(repo, "--base", base) == 1
    out = capsys.readouterr().out
    assert out.count("FAIL DOCS") == 2 and "sdv/x/prereg-1.md:1" in out and "NOTES.md:1" in out


def test_the_guard_and_the_claims_gate_share_one_figure_with_the_common_units():
    assert G.FIGURE is claims_lib.FIGURE
    for fig in ("30 fps", "250 Hz", "2 kHz", "15 tokens/s", "412 usec", "3 msec", "12 seconds", "4 sec", "7 W",
                "555 mW", "512 MiB", "4 KiB", ".5 ms", "9 \u00b5s", "9 \u03bcs"):
        assert [f for _s, _e, f in G.figures("it is %s here" % fig)] == [fig]
        assert len(claims_lib.extract_figures("it is %s here" % fig)) == 1, fig
    assert G.figures("12 m/s, R36.4.7 s, 3 sections, 4 Hzz") == []


def test_markup_a_hyphen_or_a_cells_edge_does_not_hide_a_figure(repo, capsys):
    for text, fig in (("**412** us", "412 us"), ("_412 us_", "412 us"), ("_25.0 %_", "25.0 %"), ("`412` us", "412 us"),
                      ("p99_412us", "412us"), ("...412 us", "412 us"), ("4.1e2 us", "4.1e2 us"), ("412-us", "412-us"),
                      ("| 412 | us |", "412 | us"), ("7 minutes", "7 minutes"), ("30 percent", "30 percent")):
        assert [f for _s, _e, f in G.figures("it is %s here" % text)] == [fig], text
    assert G.figures("v4.1e2 us, D200us, R36.4.7 s, v1.2.412 us, 2-step") == []
    # Emphasis on a reviewed figure is no new figure; a second one beside it is.
    base = _commit(repo, {"docs/a.md": "It took 413 us there.\n"})
    _commit(repo, {"docs/a.md": "It took **413** us there.\n"})
    assert _guard(repo, "--base", base) == 0
    _commit(repo, {"docs/a.md": "It took **413**\nus there.\n"})
    assert _guard(repo, "--base", base) == 0
    _commit(repo, {"docs/a.md": "It took **413** us there.\n\n| 414 | us |\n"})
    capsys.readouterr()
    assert _guard(repo, "--base", base) == 1
    out = capsys.readouterr().out
    assert out.count("  FAIL ") == 1 and "docs/a.md:3  '414 | us'" in out


def test_a_figure_split_from_its_unit_by_a_line_wrap_is_found(repo, tmp_path, capsys):
    known = "# It took 412\n# us there."
    base = _commit(repo, {"docs/a.md": "x\n", "h/run-x.sh": KNOWN_HEADER.format(known="# In the record.")})
    _commit(repo, {"docs/a.md": "It took 413\nus there, twice.\n", "h/run-x.sh": KNOWN_HEADER.format(known=known)},
            message="test: a change\n\nThe rate was 30\nfps in the end.")
    assert _guard(repo, "--base", base, "--commits", base + "..HEAD") == 1
    out = capsys.readouterr().out
    assert "docs/a.md:1  '413 us'" in out and "KNOWN  h/run-x.sh:5  '412 us'" in out and "'30 fps'" in out
    assert out.count("  FAIL ") == 3
    # An allowlist literal covers the joined text, and wrapping a reviewed figure anew is no new figure.
    allow = tmp_path / "allow.txt"
    allow.write_text("docs/*.md\ttook 413 us there\tsynthetic\nh/*\ttook 412 us\tsynthetic\n", encoding="utf-8")
    assert _guard(repo, "--base", base, allowlist=allow) == 0
    base = _commit(repo, {"docs/a.md": "It took 413 us there.\n"})
    _commit(repo, {"docs/a.md": "It took 413\nus there.\n"})
    assert _guard(repo, "--base", base) == 0
    # A number and a unit in two paragraphs are no figure.
    _commit(repo, {"docs/a.md": "It took 413 us there.\nThere were 7\n\ns is a letter.\n"})
    assert _guard(repo, "--base", base) == 0


def test_a_wrapped_line_that_starts_with_an_acronym_does_not_end_what_is_known():
    text = "# WHAT IS KNOWN. x\n# QEMU, on core 0, cost 71.9 us there.\n# and 7 ms more\n%s\n# 2 ms\n"
    for end in ("# THE RUN. One boot.", "# FEASIBILITY, before this.", "# CHANGED AFTER THE SMOKE RUN, BEFORE.", "#"):
        got = [fig for _n, line in G.known_sections(text % end) for _s, _e, fig in G.figures(line)]
        assert got == ["71.9 us", "7 ms"], end


ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _workflow(name):
    with open(os.path.join(ROOT, ".github", "workflows", name), encoding="utf-8") as fh:
        return fh.read()


def _guard_step():
    """(the results guard's step in claims-gate.yml, its run script)."""
    text = _workflow("claims-gate.yml")
    step = text[text.index("      - name: No measured result in the tree"):]
    step = step[:step.index("\n\n")]
    script = step[step.index("        run: |\n") + len("        run: |\n"):]
    return step, "\n".join(line[10:] for line in script.splitlines()) + "\n"


def test_the_guard_step_runs_after_a_failed_gate_and_may_read_the_runs():
    assert "        if: ${{ !cancelled() }}\n" in _guard_step()[0]
    assert re.search(r"^permissions:\n  contents: read\n  actions: read\b", _workflow("claims-gate.yml"), re.M)


@pytest.mark.skipif(sys.platform == "win32", reason="runs the workflow's own shell script")
def test_a_push_is_compared_with_the_last_ancestor_that_passed(repo, tmp_path):
    """The step itself, with a stub `gh` that lists the passed push runs."""
    good = _commit(repo, {"docs/a.md": "x\n"})
    red = _commit(repo, {"docs/a.md": "It took 41 ms.\n"})
    _commit(repo, {"b.txt": "unrelated\n"})
    tools = tmp_path / "bin"
    tools.mkdir()
    (tools / "gh").write_text('#!/bin/sh\necho "$@" >> "$GH_LOG"\n[ -z "$GH_FAIL" ] || exit 1\nprintf "%s\\n" $PASSED\n')
    (tools / "python").write_text('#!/bin/sh\nshift\nexec "%s" -B "%s/scripts/ci/results_guard.py" "$@"\n'
                                  % (sys.executable, ROOT))
    for t in tools.iterdir():
        t.chmod(0o755)

    def step(passed="", before=red, event="push", **more):
        env = dict(os.environ, PATH="%s:%s" % (tools, os.environ["PATH"]), EVENT=event, BEFORE=before, PR_BASE=good,
                   GITHUB_REPOSITORY="o/r", GH_LOG=str(tmp_path / "gh.log"), PASSED=passed, **more)
        r = subprocess.run(["bash", "-e", "-c", _guard_step()[1]], cwd=repo, env=env, capture_output=True, text=True)
        return r.returncode, r.stdout + r.stderr

    other = "1" * 40  # a run on another branch, not in this clone
    rc, out = step(passed=other + " " + good)
    assert rc == 1 and "'41 ms'" in out and "base: " + good in out, out
    assert "event=push&status=success" in (tmp_path / "gh.log").read_text()
    assert step(passed=red)[0] == 0, "a run that passed is the baseline"
    rc, out = step()
    assert rc == 0 and "base: " + red in out, "with no passed ancestor, the commit before the push"
    rc, out = step(passed=good, before="0" * 40)
    assert rc == 1 and "'41 ms'" in out, "a new branch is compared too"
    rc, out = step(passed=good, GH_FAIL="1")
    assert rc != 0 and "RESULT" not in out, "no answer from the API is not a pass"
    assert step(event="pull_request")[0] == 1
    rc, out = step(event="schedule")
    assert rc == 0 and "paths only" in out


def test_the_measure_workflow_does_not_reset_a_governor_it_never_pinned():
    text = _workflow("measure.yml")
    code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    assert "scaling_governor" in code, "the precondition still reads it"
    assert "sudo" not in code and "tee" not in code.split() and "always()" not in code
