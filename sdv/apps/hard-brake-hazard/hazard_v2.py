"""hazard_v2.py -- hard-brake-hazard v2 (2.0.0): v1's hazard.py with a lower switch-on threshold.

Standard library only. v2 is made the way the drill's versions are (sdv/drill/build_drill.py's EDITS):
the app's own hazard.py, left as it is for v1, edited on a copy in exactly two whole lines (EDITS). Nothing else of
the app changes: app.py, the AppState schema, the inputs, the hysteresis rule and DECEL_OFF_MPS2 are v1's.

    edited_source(text)  v1's hazard.py text with EDITS applied; each old line must stand exactly once
    load(path)           the edited source compiled into a module of its own (named hazard_v2_core), for the
                         PC replay and the tests; it stands in sys.modules only while it is executed, and v1's
                         `hazard` module is left untouched
    stage(directory)     writes the edited copy as hazard.py into a directory outside the repo (an image build's
                         context; the image is built by sdv/drill/build_drill.py, not here)

THE CHANGE (the OTA demo's story)
  DECEL_ON_MPS2 4.0 -> 3.5 m/s^2. v1 switches the hazard lights on only above 4.0, the midpoint between the slice's
    ordinary braking (at most 2.0) and sigsim's hard brake (6.0). v2 also flags a moderate stop: anything above 3.5.
    The value keeps v1's hysteresis (DECEL_OFF_MPS2 stays 3.0, 0.5 below), keeps 1.5 m/s^2 above the ordinary braking
    (so the slice's approach, turn and reverse stops still never switch the lights on) and leaves 0.5 below v1's
    value, so a stop between the two (the PC replay's 3.75) is flagged by v2 and not by v1. All three margins are
    orders of magnitude above LongAccel's resolution (0.001 m/s^2 in slice.dbc) and float32 rounding.
  APP_VERSION "1.0.0" -> "2.0.0". A version of its own: the drill's 1.1.0 and 1.2.0 (sdv/drill/drill-images.json) are
    other images, and v2's AppState records name it.
  The module docstring's sentence about 4.0 is v1's and stays in the copy (the edits match whole assignment lines
  only, as the drill's do).

Does not demonstrate: that v2 runs in an image (no image is built here); that the lights switch on a
bus, in the twin or on the Pi 5; any timing.
"""
from __future__ import annotations

import sys
import types
from pathlib import Path
from typing import Tuple

HERE = Path(__file__).resolve().parent
HAZARD = HERE / "hazard.py"
REPO = HERE.parents[2]

V1_VERSION = "1.0.0"
V2_VERSION = "2.0.0"
V1_DECEL_ON_MPS2 = 4.0
V2_DECEL_ON_MPS2 = 3.5
MODULE_NAME = "hazard_v2_core"

EDITS: Tuple[Tuple[str, str], ...] = (       # (old line, new line), each a whole line without its line end
    ('APP_VERSION = "%s"' % V1_VERSION, 'APP_VERSION = "%s"' % V2_VERSION),
    ("DECEL_ON_MPS2 = %r" % V1_DECEL_ON_MPS2, "DECEL_ON_MPS2 = %r" % V2_DECEL_ON_MPS2),
)


class EditError(ValueError):
    """hazard.py does not hold an edit's old line exactly once."""


def edited_source(text: str) -> str:
    """v1's hazard.py text with EDITS applied: each old line must stand exactly once as a whole line (counted line by
    line, so two adjacent copies count as two); every other byte, line ends included, is kept."""
    lines = text.splitlines(keepends=True)
    for old, new in EDITS:
        hits = [i for i, line in enumerate(lines) if line.rstrip("\r\n") == old]
        if len(hits) != 1:
            raise EditError("v2's edit: %r stands %d time(s) in hazard.py, not once" % (old, len(hits)))
        i = hits[0]
        lines[i] = new + lines[i][len(old):]
    return "".join(lines)


def load(path: Path = HAZARD) -> types.ModuleType:
    """v2's core as a module of its own, compiled from the edited copy of `path` (v1's hazard.py by default)."""
    source = edited_source(path.read_bytes().decode("utf-8"))
    mod = types.ModuleType(MODULE_NAME)
    mod.__file__ = str(path) + " (v2 edits)"
    # dataclasses resolves the module's string annotations through sys.modules while each class is made, so the module
    # stands there for the exec only and is taken out again (left out, it never shadows a module of that name).
    if MODULE_NAME in sys.modules:
        raise EditError("a module named %s is already loaded" % MODULE_NAME)
    sys.modules[MODULE_NAME] = mod
    try:
        exec(compile(source, mod.__file__, "exec"), mod.__dict__)
    finally:
        del sys.modules[MODULE_NAME]
    return mod


def _inside_repo(path: Path) -> bool:
    try:
        path.resolve().relative_to(REPO)
    except ValueError:
        return False
    return True


def stage(directory: Path, path: Path = HAZARD) -> Path:
    """Write the edited copy as `directory`/hazard.py; the directory must exist and lie outside the repo."""
    if _inside_repo(directory):
        raise EditError("v2's copy is staged outside the repo, never inside it: %s" % directory)
    if not directory.is_dir():
        raise EditError("not a directory: %s" % directory)
    out = directory / "hazard.py"
    out.write_bytes(edited_source(path.read_bytes().decode("utf-8")).encode("utf-8"))
    return out
