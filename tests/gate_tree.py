"""A tree of a test's own for the claims gate's end-to-end tests: the files the gate reads, copied, so that a test can
plant a false sentence or rewrite README without touching the tree every other test reads."""
import ast
import io
import os
import shutil
import subprocess
import sys

import claims_gate as G
import claims_lib as C

GATE = os.path.join("scripts", "ci", "claims_gate.py")

# The files the gate reads by name (its --readme, --denylist and --description
# defaults); its globbed surfaces are read from its source by gate_globs().
NAMED = ("README.md", os.path.join("scripts", "ci", "claim-denylist.txt"),
         os.path.join("docs", "repo-description.md"))


def run_gate(repo_root, tree, readme_rel="README.md"):
    """repo_root's gate, run over `tree`, with no network."""
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    return subprocess.run(
        [sys.executable, os.path.join(repo_root, GATE), "--repo", tree, "--readme", readme_rel,
         "--no-network"],
        cwd=tree, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        stdin=subprocess.DEVNULL, env=env,
    )


def gate_globs(repo_root):
    """The gate's globbed surfaces as its source writes them: every list of glob
    strings in claims_gate.py, so a surface the gate gains is one the own tree
    holds."""
    with io.open(os.path.join(repo_root, GATE), "r", encoding="utf-8") as fh:
        tree = ast.parse(fh.read())
    globs = []
    for node in ast.walk(tree):
        if isinstance(node, ast.List) and node.elts and all(
                isinstance(e, ast.Constant) and isinstance(e.value, str) and "**" in e.value for e in node.elts):
            globs += [e.value for e in node.elts if isinstance(e, ast.Constant)]
    return globs


def own_tree(src, dest, globs):
    """A tree under `dest` holding the files of `src` the gate reads: its named
    files and every file its own discovery finds over `globs`."""
    rels = {p.replace(os.sep, "/") for p in NAMED + tuple(G.OVERWRITE_ONLY)
            if os.path.isfile(os.path.join(src, p))}
    rels |= set(C.prose_files(src, globs, exclude=C.LOCAL_ONLY))
    for rel in sorted(rels):
        target = os.path.join(str(dest), *rel.split("/"))
        os.makedirs(os.path.dirname(target), exist_ok=True)
        shutil.copyfile(os.path.join(src, *rel.split("/")), target)
    return str(dest)
