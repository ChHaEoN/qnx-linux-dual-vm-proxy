"""The workflows run only what they name by content: each action by a full commit, each pip install by hashes."""
import re
from pathlib import Path

import pytest

WORKFLOWS = Path(__file__).resolve().parent.parent / ".github" / "workflows"
PINNED = re.compile(r"[A-Za-z0-9._/-]+@[0-9a-f]{40}[ ]+# v[0-9]+\.[0-9]+\.[0-9]+")
COMMIT = "0123456789abcdef0123456789abcdef01234567"


def loose(text):
    """The lines that take an action by anything but a commit and its release, or a package with no hash."""
    out = []
    for line in text.splitlines():
        code = line.strip()
        use = re.match(r"(?:-[ ]+)?['\"]?uses['\"]?[ ]*:[ ]*(.*)", code)
        if use and not PINNED.fullmatch(use.group(1)):
            out.append(code)
        if not code.startswith("#") and re.search(r"\bpip3? install\b", code) and "--require-hashes" not in code \
                and not code.endswith("\\"):
            out.append(code)
    return out


def test_every_action_is_a_full_commit_with_its_release_and_every_install_has_hashes():
    files = sorted(p for p in WORKFLOWS.iterdir() if p.suffix in (".yml", ".yaml"))
    assert len(files) >= 4
    for path in files:
        text = path.read_text(encoding="utf-8").replace("\\\n", " ")
        assert loose(text) == [], path.name
        assert "uses:" in text, path.name


def test_one_release_of_an_action_is_one_commit():
    seen = {}
    for path in WORKFLOWS.iterdir():
        for name, commit, release in re.findall(r"uses: (\S+)@(\S+)  # (\S+)", path.read_text(encoding="utf-8")):
            assert seen.setdefault(name, (commit, release)) == (commit, release), (path.name, name)
    assert seen


@pytest.mark.parametrize("line", [
    "- uses: actions/checkout@v4", "- uses: actions/checkout@main", "uses: a/b@%s" % COMMIT, "uses: a/b@%s  # v4.1.0" % COMMIT[:39],
    "uses: 'a/b@v1'", '- "uses": a/b@v1', "uses : a/b@v1", "uses: docker://x:1", "run: python -m pip install ruff==0.16.8"])
def test_a_reference_that_can_move_is_refused(line):
    assert loose("      " + line + "\n") == [line]


def test_a_commit_with_its_release_is_taken():
    assert loose("      - uses: a/b@%s  # v4.1.0\n      # pip install x\n" % COMMIT) == []


def not_plain(text):
    """The `run:` lines YAML refuses or cuts short: a command on the key's own line that holds `: ` or ` #`."""
    return [line.strip() for line in text.splitlines()
            if re.match(r" *(?:- )?run: +[^|>'\"#]", line) and re.search(r": | #", line.split("run: ", 1)[1])]


def test_no_command_on_its_keys_line_breaks_the_workflow():
    for path in WORKFLOWS.iterdir():
        assert not_plain(path.read_text(encoding="utf-8")) == [], path.name
    broken = "run: pip install --only-binary=:all: -r a.lock"
    assert not_plain("      " + broken + "\n") == [broken]
    assert not_plain("      run: |\n        pip install --only-binary=:all: -r a.lock\n") == []
