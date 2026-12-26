"""The pins of the Pi 4's programs and sets (sdv/cluster/pi4-pins.json).

The programs are built with qcc on the PC and stay out of the repository. The file says which build belongs to this tree: each
program's sha256 with the digest of the sources it was built from, and each set's name on the card.

Held here: a pin is of this tree's sources, the list of sources is complete by the Makefiles and by the includes, and a set's
name follows from its files as the loader computes it. What this does NOT show: the programs themselves, which no test here has.
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, Set

import pytest

REPO = Path(__file__).resolve().parents[1]
CLUSTER = REPO / "sdv" / "cluster"
SCORE = REPO / "sdv" / "score"
PINS: Dict[str, Any] = json.loads((CLUSTER / "pi4-pins.json").read_text(encoding="utf-8"))
C = "cl_step.c cl_feed.c"
# the first sources of each program, as its Makefile names them
ROOTS = {
    "qnx-cluster": "qnx_cluster.c cl_app.c cl_render.c cl_link.c cl_r2.c cl_r2_static.c cl_budget.c cl_show.c cl_net.c cl_layer.c "
                   "cl_mode.c cl_backup.c ../score/cl_load.c " + C,
    "qnx-cluster-scene": "scene/scene.cpp scene/scene_car.cpp scene/scene_geom.cpp scene/scene_mesh.cpp scene/scene_ui.cpp "
                         "scene/scene_app.cpp scene/scene_screen.cpp cl_qm.c cl_map.c cl_layer.c " + C,
    "cl-super": "cl_super_main.c cl_super.c",
    "cl-sign": "cl_sign.cpp cl_layer.c",
    "qnx-cluster-guest": "qnx_cl_guest.c cl_guest.c cl_link.c " + C,
}
MAKE = {"qnx-cluster-scene": "scene/Makefile", "qnx-cluster-guest": "guest.mk"}
SETS = {"udp": ("qnx-cluster",), "score": ("qnx-cluster", "cl-gw", "libcl_score.so")}


def data(path: Path) -> bytes:
    return path.read_bytes().replace(b"\r\n", b"\n")


def closure(program: str) -> Set[Path]:
    todo = [(CLUSTER / name).resolve() for name in ROOTS[program].split()]
    seen: Set[Path] = set()
    while todo:
        path = todo.pop()
        if path not in seen:
            seen.add(path)
            for name in re.findall(rb'^[ \t]*#[ \t]*include[ \t]+"([^"]+)"', data(path), re.M):
                todo.append((path.parent / name.decode("ascii")).resolve())
    return seen | {(CLUSTER / "Makefile").resolve(), (CLUSTER / MAKE.get(program, "Makefile")).resolve()}


def digest(program: str) -> str:
    names = sorted((p.relative_to(REPO).as_posix(), p) for p in closure(program))
    return hashlib.sha256("".join("%s  %s\n" % (hashlib.sha256(data(p)).hexdigest(), n) for n, p in names).encode()).hexdigest()


def set_name(kind: str) -> str:
    folder = CLUSTER / "pi4" / kind
    files = {p.name: hashlib.sha256(data(p)).hexdigest() for p in folder.iterdir()}
    if kind == "score":
        files["pi4.json"] = hashlib.sha256(data(SCORE / "pi4.json")).hexdigest()
    files.update((name, PINS["programs"][name]["sha256"]) for name in SETS[kind])
    return hashlib.sha256("".join("%s  %s\n" % (files[n], n) for n in sorted(files)).encode("ascii")).hexdigest()[:16]


@pytest.mark.parametrize("program", sorted(ROOTS))
def test_the_pinned_program_was_built_from_this_trees_sources(program: str) -> None:
    assert PINS["programs"][program]["sources_sha256"] == digest(program), "build %s again with qcc and pin it" % program


@pytest.mark.parametrize("program", ["cl-gw", "libcl_score.so"])
def test_the_pinned_score_programs_were_built_from_this_trees_sources(program: str) -> None:
    sys.path.insert(0, str(SCORE))
    try:
        import build_score
    finally:
        sys.path.remove(str(SCORE))
    assert PINS["programs"][program]["sources_sha256"] == build_score.sources_digest()


def test_the_sources_are_the_ones_the_makefiles_name() -> None:
    for program, roots in ROOTS.items():
        text = data(CLUSTER / "Makefile").decode() + data(CLUSTER / MAKE.get(program, "Makefile")).decode()
        for name in roots.split():
            stem = Path(name).stem
            assert re.search(r"(?<![\w-])%s(?![\w-])" % re.escape(stem), text), (program, name)
    make = data(CLUSTER / "Makefile").decode()
    names = set(re.findall(r"\bcl_\w+\.c\b", "\n".join(ln for ln in make.splitlines() if re.match(r"(PORTABLE\w*|SCORE_LOADER) :=", ln))))
    assert names <= {Path(n).name for n in ROOTS["qnx-cluster"].split()}
    scene = data(CLUSTER / "scene" / "Makefile").decode()
    qnx_c, core = (re.search(r"^%s := (.*)$" % v, scene, re.M) for v in ("QNX_C", "CORE"))
    assert qnx_c and core
    assert set((qnx_c[1] + " " + core[1]).split()) <= {Path(n).stem for n in ROOTS["qnx-cluster-scene"].split()}


@pytest.mark.parametrize("kind", sorted(SETS))
def test_a_sets_name_follows_from_its_files(kind: str) -> None:
    assert PINS["sets"][kind] == set_name(kind)


def test_every_pin_is_a_program_that_is_built_and_has_two_digests() -> None:
    assert set(PINS) == {"about", "programs", "sets"} and set(PINS["sets"]) == set(SETS)
    assert set(PINS["programs"]) == set(ROOTS) | {"cl-gw", "libcl_score.so"}
    for pin in PINS["programs"].values():
        assert set(pin) == {"sha256", "sources_sha256"} and all(re.fullmatch("[0-9a-f]{64}", v) for v in pin.values())
