"""Instrument cluster renderer: the portable renderer (sdv/cluster).

What is tested, and how:

- The goldens: each golden state is drawn by cl_render on the 320 x 120 design canvas and held byte for byte to its
  committed PPM under tests/fixtures/cluster/render/, and at 1920 x 1080 by sha256 to the committed manifest, whose lines
  name NAME-1920x1080.ppm so that `sha256sum -c` run beside the goldens checks a board's dumps saved under those names and
  no golden; on a mismatch the new render is written to pytest's temporary directory for viewing. The states are: no
  data, parked in N, moving in D, reversing in R, the hazard telltale's two phases, one stale slot, the set-speed marker,
  and "feeder alive, stack frozen". Each is a fixed state at a fixed t_ms with the needle settled, so none depends on a
  clock. hazard-dark equals moving-d by design (the dark phase draws what hazard 0 draws). Every state but "no data" is
  the state a datagram gives as just accepted (clfeed and cl_feed.c alike), so a feeder can send it;
  tests/fixtures/cluster/render/states.txt lists them with their datagrams and is what this file writes.
- The display rules (cl_state.h): a periodic value is drawn only while its slot is fresh and the mode is live, and
  as "--" in grey otherwise; the needle is drawn at needle_kmh10 only while the speed is fresh and the mode live; the set
  speed only while ctl_v is fresh and the mode live; the hazard telltale lit or not drawn while present and live, by the blink
  phase t_ms selects, and "--" otherwise; NO DATA in NO DATA mode only; SIM always; a present, fresh or hazard byte
  that is not 0 counts as 1, and any mode but live is NO DATA; the set-speed readout is (ctl_kmh10 + 5) / 10 held to
  its range. Each as an equality or a difference of renders (of a region only, where the rest moves too), and where a
  place matters (the needle's and the marker's angle, the bars' sides), as the colour of a pixel at 1920 x 1080
  computed here from the design's geometry.
- t_ms selects only the blink's phase: 1.5 Hz, lit at t_ms 0, lit iff (3 t_ms mod 2000) < 1000, over every ms of two
  seconds.
- The render is a pure function: a canvas filled with anything first gives the same pixels, and the stride's padding is
  never written. The dump is the render with the needle settled at the speed and t_ms 0, into a canvas of its own or
  (cl_render_dump) a caller's canvas with padding, written as a PPM.
- The canvas: drawn from the design canvas, 320 x 120, up to 16384 on a side, and refused below (where a unit is under a
  pixel); at three of the smallest sizes every whole speed and set speed has digits of its own and SIM is whole.
- The PPM writer (P6, 255, R G B per pixel in row order, then a flush): a write that fails, at the header, at a pixel or
  only at the flush, is reported, and a failed header write stops it. The channel swap, the refusal of a canvas that is
  no canvas, and the layout in proportion: one scale for both axes, the design box centred, everything outside it
  background.
- The sine table: sdv/cluster/cl_sine.h is what sdv/cluster/clsine.py writes now; each entry is sin(d degrees) x
  16384 rounded, checked against a reference written here with fractions; the C lookup folds the quadrants and
  interpolates within 2 of the true value everywhere and exactly at whole degrees.
- The glyph table: sdv/cluster/cl_glyphs.h holds the letters the cluster draws (P R N D, km/h, NO DATA, SIM), each
  7 rows of 5 cells drawn as text in the source.
- The build: gcc with the design's flags (-std=c99 -Wall -Wextra -ffp-contract=off, -lm) and -Werror -Wpedantic,
  at -O0, at -O2, and at -O1 under -fsanitize=address,undefined -fno-sanitize-recover=all where gcc links and runs it
  (skipped where it does not), into pytest's temporary directory; every test of the driver runs on all three. Integer
  arithmetic only (no float in the source, and on x86_64 or aarch64 it builds with -mgeneral-regs-only); C99's standard
  headers and the package's own only; no clock, socket or Screen call.
- The fixture files: every golden is a P6 320 x 120 PPM whose pixel bytes hold no printable ASCII and no UTF-8 lead byte
  (the tree's identifier scan reads every file under tests/ as UTF-8) and a NUL byte (so git takes it as binary); every
  text file is ASCII with LF only.

Nothing here is a result: the states are simulated vehicle values a datagram can carry, and every number is a
design value of sdv/cluster.

What this does NOT show: that a display shows these pixels (the stand-in does not drive a display), the channel order
of SCREEN_FORMAT_RGBX8888 on the board, the feed step that makes stale and NO DATA states from a stream, anything
of the QNX build, any timing, and any safety property: the cluster judges nothing.

The C half needs gcc on Linux (WSL Ubuntu-24.04 or CI's tooling job); without it those tests skip, and under
SDV_REQUIRE_GEN=1 they fail instead. The goldens, the states file and the manifest are rewritten, after a deliberate
change of the renderer, with `python3 -B tests/test_sdv_cluster_render.py regold` (gcc on Linux).
"""
import ast
import hashlib
import math
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
from fractions import Fraction
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
CLUSTER = REPO / "sdv" / "cluster"
RENDER = HERE / "fixtures" / "cluster" / "render"
STATES_FILE = RENDER / "states.txt"
MANIFEST = RENDER / "manifest-1920x1080.sha256"
TOOLING = REPO / ".github" / "workflows" / "tooling.yml"
REQUIRE_ENV = "SDV_REQUIRE_GEN"

_saved = sys.dont_write_bytecode
sys.dont_write_bytecode = True
if str(CLUSTER) not in sys.path:
    sys.path.insert(0, str(CLUSTER))
import clfeed as cf  # noqa: E402
import clsine  # noqa: E402

sys.dont_write_bytecode = _saved

SMALL = (320, 120)                  # the design canvas, and the smallest canvas cl_render draws on
FULL = (1920, 1080)                 # the first display size
CANVAS_MAX = 16384                  # cl_render.h's CL_CANVAS_MAX
FULL_SUFFIX = "-1920x1080.ppm"      # a manifest line's name: NAME-1920x1080.ppm, never a golden's NAME.ppm
CL2A_FILES = ("cl_render.h", "cl_render.c", "cl_glyphs.h", "cl_sine.h", "clsine.py")

# The palette, as 0xFFRRGGBB words (cl_render.h). Each channel avoids printable ASCII (32..126) and UTF-8's lead bytes
# (194..244), so no run of pixel bytes reads as a token to the tree's identifier scan.
BG = 0xFF000814
DIM = 0xFF7F858D
GREY = 0xFFA0A0A0
WHITE = 0xFFFAFAFA
NEEDLE = 0xFFFF8C00
CYAN = 0xFF00B4FA
HAZ_LIT = 0xFFFF1818
AMBER = 0xFFFFB000
PALETTE = {BG, DIM, GREY, WHITE, NEEDLE, CYAN, HAZ_LIT, AMBER}
FORBIDDEN_BYTES = set(range(32, 127)) | set(range(194, 245))


# ============================================================ states

SLOTS = ("v", "a_x", "steer", "gear", "hazard", "ctl_v")
V, AX, STEER, GEAR, HAZARD, CTL = range(6)
VALUES = ("speed_kmh10", "ctl_kmh10", "ax_cms2", "steer_d10", "gear", "hazard", "needle_kmh10")


def state(mode=0, present=(0,) * 6, fresh=None, **values):
    """A cl_state as a dict: a zeroed one is NO DATA with nothing present."""
    st = {"mode": mode, "present": tuple(present), "fresh": tuple(present if fresh is None else fresh)}
    for k in VALUES:
        st[k] = values.pop(k, 0)
    assert not values, values
    return st


def replace(st, **kw):
    out = dict(st)
    for k, v in kw.items():
        out[k] = tuple(v) if k in ("present", "fresh") else v
    return out


def with_slot(st, slot, present=None, fresh=None):
    p, f = list(st["present"]), list(st["fresh"])
    if present is not None:
        p[slot] = present
    if fresh is not None:
        f[slot] = fresh
    return replace(st, present=p, fresh=f)


def datagram(**slots):
    return cf.encode(1, 0, **slots)


def feed_state(buf):
    """The state clfeed (and cl_feed.c) gives a datagram as just accepted."""
    s = cf.state_from_feed(cf.decode(buf))
    st = state(mode=s.mode, present=tuple(int(b) for b in s.present), fresh=tuple(int(b) for b in s.fresh))
    for k in VALUES:
        st[k] = getattr(s, k)
    return st


def tokens(st):
    """cl_state's fields in the driver's order: mode, present[6], fresh[6], then the seven values."""
    return [st["mode"], *st["present"], *st["fresh"], *(st[k] for k in VALUES)]


MOVING = dict(v=13.5, a_x=0.85, steer=6.5, gear=3, hazard=0)
# name, t_ms, the datagram's slots (None: the zeroed state, no datagram)
GOLDENS = (
    ("no-data", 0, None),
    ("parked-n", 0, dict(v=0.0, a_x=0.0, steer=0.0, gear=0, hazard=0)),
    ("moving-d", 0, MOVING),
    ("reversing-r", 0, dict(v=-1.75, a_x=-0.4, steer=-12.0, gear=-1, hazard=0)),
    ("hazard-lit", 0, dict(MOVING, hazard=1)),
    ("hazard-dark", 500, dict(MOVING, hazard=1)),
    ("stale-steer", 0, dict(v=13.5, a_x=0.85, gear=3, hazard=0)),
    ("set-speed", 0, dict(MOVING, ctl_v=15.0)),
    ("frozen", 0, dict(hazard=1)),
)
NAMES = tuple(g[0] for g in GOLDENS)


def golden(name):
    """(t_ms, datagram or None, state) of a golden."""
    _n, t, slots = next(g for g in GOLDENS if g[0] == name)
    if slots is None:
        return t, None, state()
    buf = datagram(**slots)
    return t, buf, feed_state(buf)


def states_text():
    """tests/fixtures/cluster/render/states.txt as this file writes it."""
    out = ["# The cluster renderer's golden states, written by tests/test_sdv_cluster_render.py: rewrite them with",
           "# `python3 -B tests/test_sdv_cluster_render.py regold`. Each golden is cl_render of the state at t_ms, with the",
           "# needle settled, on the 320 x 120 design canvas (NAME.ppm here) and at 1920 x 1080 (its sha256 in",
           "# manifest-1920x1080.sha256, named NAME-1920x1080.ppm: a board's 1920 x 1080 dumps saved under those names are",
           "# checked by `sha256sum -c manifest-1920x1080.sha256` beside these files, and overwrite none of them).",
           "# dump: lit when t_ms is 0, where a dump of the state equals the render; - when no dump draws it.",
           "# hazard-dark cannot come from a dump (a dump is at t_ms 0); no-data has no datagram, but a dump of a state under",
           "# NO DATA equals its line. hazard-dark equals moving-d byte for byte by design: the dark phase of hazard 1 draws",
           "# what hazard 0 draws (the phase itself is held by the blink test). datagram: the 48-byte feed v1 datagram (hex)",
           "# whose state as just accepted is this state; - for none. present and fresh: one digit per slot, b0 first",
           "# (v a_x steer gear hazard ctl_v). Simulated values.",
           "# name\tt_ms\tdump\tmode\tpresent\tfresh\t" + "\t".join(VALUES) + "\tdatagram"]
    for name in NAMES:
        t, buf, st = golden(name)
        row = [name, str(t), "lit" if t == 0 else "-", str(st["mode"]), "".join(map(str, st["present"])),
               "".join(map(str, st["fresh"]))] + [str(st[k]) for k in VALUES] + [buf.hex() if buf else "-"]
        out.append("\t".join(row))
    return "\n".join(out) + "\n"


# ============================================================ the sine table

PI = Fraction("3.14159265358979323846264338327950288419716939937510582097494459")


def ref_sin(x):
    """sin of the Fraction x (radians, |x| <= 2) by its Taylor series, to far below 1e-30."""
    term, total, n = x, x, 1
    while abs(term) > Fraction(1, 10 ** 40):
        term = -term * x * x / ((2 * n) * (2 * n + 1))
        total += term
        n += 1
    return total


def test_cl_sine_h_is_what_clsine_writes_now():
    assert (CLUSTER / "cl_sine.h").read_text(encoding="ascii") == clsine.text(), \
        "stale: rewrite it with `python3 -B sdv/cluster/clsine.py write sdv/cluster/cl_sine.h`"


def test_clsine_writes_and_checks_the_file(tmp_path):
    out = tmp_path / "cl_sine.h"
    run = [sys.executable, "-B", str(CLUSTER / "clsine.py")]
    assert subprocess.run(run + ["write", str(out)], capture_output=True, timeout=60).returncode == 0
    assert out.read_bytes() == (CLUSTER / "cl_sine.h").read_bytes()
    assert subprocess.run(run + ["check", str(out)], capture_output=True, timeout=60).returncode == 0
    out.write_bytes(out.read_bytes().replace(b" 286,", b" 287,"))
    assert subprocess.run(run + ["check", str(out)], capture_output=True, timeout=60).returncode == 1
    assert subprocess.run(run + ["nonsense"], capture_output=True, timeout=60).returncode == 2


def test_each_entry_is_sin_rounded_by_a_reference_written_here():
    tab = clsine.table()
    assert clsine.ONE == 16384 and clsine.ENTRIES == 91 and len(tab) == 91
    for d, got in enumerate(tab):
        exact = ref_sin(PI * d / 180) * 16384
        assert got == round(exact), (d, got, float(exact))
        frac = exact - math.floor(exact)
        # far from a half, so a libm's last bit cannot move the rounding (sin 30 = 1/2 makes an integer)
        assert abs(frac - Fraction(1, 2)) > Fraction(1, 10 ** 6), d
    assert tab[0] == 0 and tab[90] == 16384 and tab[30] == 8192
    assert all(a < b for a, b in zip(tab, tab[1:])), "strictly increasing over the quarter wave"


def test_cl_sine_h_holds_the_table_as_c():
    text = (CLUSTER / "cl_sine.h").read_text(encoding="ascii")
    body = re.search(r"static const int16_t cl_sine_q14\[CL_SINE_ENTRIES\] = \{(.*?)\};", text, re.S)
    assert body, "the table's declaration"
    assert [int(x) for x in body.group(1).replace(",", " ").split()] == clsine.table()
    assert "#define CL_SINE_ONE 16384" in text and "#define CL_SINE_ENTRIES 91" in text
    assert "GENERATED by sdv/cluster/clsine.py" in text


# ============================================================ the glyph table

LETTERS = set("PRND") | set("km/h") | set("NODATA") | set("SIM")


def glyphs():
    """cl_glyphs.h's table: {character: 7 rows of 5 cells}, as drawn in the source."""
    text = (CLUSTER / "cl_glyphs.h").read_text(encoding="ascii")
    found = re.findall(r"\{\s*'(.)',\s*\{((?:\s*\"[^\"]*\",?)+)\s*\}\s*\}", text)
    return {ch: re.findall(r"\"([^\"]*)\"", rows) for ch, rows in found}


def test_the_glyph_table_holds_the_letters_the_cluster_draws_drawn_cell_by_cell():
    g = glyphs()
    assert set(g) == LETTERS, sorted(set(g) ^ LETTERS)
    for ch, rows in g.items():
        assert len(rows) == 7 and all(len(r) == 5 and set(r) <= set("#.") for r in rows), ch
        assert any("#" in r for r in rows), ch
    assert len({tuple(r) for r in g.values()}) == len(g), "no two glyphs alike"
    assert "drawn for this project, cell by cell" in " ".join((CLUSTER / "cl_glyphs.h").read_text(encoding="ascii").split())


# ============================================================ the package's own rules

def test_the_c_includes_c99_standard_headers_and_its_own_only():
    allowed = {"<stdint.h>", "<stddef.h>", "<stdio.h>", "<stdlib.h>", "<string.h>", '"cl_state.h"', '"cl_render.h"',
               '"cl_glyphs.h"', '"cl_sine.h"'}
    for name in ("cl_render.h", "cl_render.c", "cl_glyphs.h", "cl_sine.h"):
        text = (CLUSTER / name).read_text(encoding="ascii")
        incs = set(re.findall(r'^\s*#\s*include\s+(\S+)', text, re.M))
        assert incs <= allowed, (name, incs - allowed)
        assert incs or name == "cl_glyphs.h", name


def _code(name):
    """A C file without its comments and string literals."""
    text = (CLUSTER / name).read_text(encoding="ascii")
    text = re.sub(r"/\*.*?\*/", " ", text, flags=re.S)
    return re.sub(r'"(?:\\.|[^"\\])*"', '""', text)


def test_the_renderer_is_integer_only_and_reads_no_clock_socket_or_screen():
    for name in ("cl_render.h", "cl_render.c", "cl_glyphs.h", "cl_sine.h"):
        code = _code(name)
        assert not re.search(r"\b(float|double|long double)\b|<math\.h>|\b\d+\.\d*f?\b|\b\d+e\d+\b", code), name
        assert not re.search(r"\b(clock_gettime|gettimeofday|time|socket|bind|recv|recvfrom|poll|select|screen_\w+|"
                             r"signal|sigaction|fopen|open)\s*\(", code), name


def test_sdv_cluster_holds_no_init_and_clsine_imports_the_standard_library_only():
    names = {p.name for p in CLUSTER.iterdir()}
    assert "__init__.py" not in names and set(CL2A_FILES) <= names
    stdlib = set(sys.stdlib_module_names) if hasattr(sys, "stdlib_module_names") else None
    for node in ast.walk(ast.parse((CLUSTER / "clsine.py").read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            mods = [a.name.split(".")[0] for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            assert not node.level, "a relative import, though sdv/cluster is no package"
            mods = [(node.module or "").split(".")[0]]
        else:
            continue
        for m in mods:
            assert m == "__future__" or stdlib is None or m in stdlib, m


def test_ci_s_mypy_reaches_clsine_and_no_other_module_there_is_named_clsine():
    lines = TOOLING.read_text(encoding="utf-8").split("\n")
    start = next(i for i, ln in enumerate(lines) if ln.strip().startswith("mypy --no-incremental"))
    words = []
    for ln in lines[start:]:
        words += ln.strip().rstrip("\\").split()
        if not ln.rstrip().endswith("\\"):
            break
    paths = [w for w in words if w == "tests" or w.startswith(("scripts/", "sdv/"))]
    assert "sdv/cluster" in paths
    others = set()
    for rel in paths:
        if rel != "sdv/cluster":
            p = REPO / rel
            others |= {p.stem} if p.suffix == ".py" else {q.stem for q in p.rglob("*.py")}
    assert "clsine" not in others


def test_every_text_file_of_the_package_is_ascii_with_lf_only():
    files = [CLUSTER / n for n in CL2A_FILES] + [CLUSTER / "README.md", Path(__file__), STATES_FILE, MANIFEST]
    for p in files:
        data = p.read_bytes()
        assert b"\r" not in data, p.name
        data.decode("utf-8" if p.suffix == ".md" else "ascii")


def test_the_readme_lists_the_renderer_s_files_and_its_rules():
    text = (CLUSTER / "README.md").read_text(encoding="utf-8")
    table = text.split("## ", 1)[0]
    for name in CL2A_FILES:
        assert "`%s`" % name in table, name
    words = " ".join(text.split())
    for rule in ("## The renderer", "cl_render(canvas, state, t_ms)", "320 x 120", "1920 x 1080",
                 "python3 -B tests/test_sdv_cluster_render.py regold", "python3 -B sdv/cluster/clsine.py write",
                 "a width outside 320..16384 or a height outside 120..16384", "`(ctl_kmh10 + 5) / 10` km/h",
                 "byte that is not 0 counts as 1", "any mode but `CL_MODE_LIVE` is NO DATA", "flushes `f`",
                 "checks `fclose`", "`NAME-1920x1080.ppm`", "`sha256sum -c manifest-1920x1080.sha256`",
                 "hazard-dark equals moving-d byte for byte by design", "hazard-dark cannot come from a dump",
                 "-fsanitize=address,undefined"):
        assert rule in words, rule
    assert text.index("## The renderer") < text.index("## What is portable") < text.index("## Tests")


def _comment_words(name):
    """A C file's text with its comment leaders removed, as one line of words."""
    text = (CLUSTER / name).read_text(encoding="ascii")
    return " ".join(re.sub(r"(?m)^\s*(/\*+|\*+/|\*)", " ", text).split())


def test_the_header_states_the_canvas_range_the_readout_s_rounding_the_bytes_rule_and_the_flush():
    words = _comment_words("cl_render.h")
    for rule in ("the width is outside CL_DESIGN_W..CL_CANVAS_MAX or the height outside CL_DESIGN_H..CL_CANVAS_MAX",
                 "a canvas is at least the design canvas", "(ctl_kmh10 + 5) / 10 in whole km/h: a set value, not the speed, so to the nearest",
                 "is read as 1 when it is not 0", "any mode but CL_MODE_LIVE is NO DATA", "Then f is flushed",
                 "a failed header write stops it", "The caller still checks fclose"):
        assert rule in words, rule


# ============================================================ the fixture files

def ppm(data):
    """(width, height, pixel bytes) of a binary PPM with maxval 255."""
    m = re.match(rb"P6\n(\d+) (\d+)\n255\n", data)
    assert m, data[:20]
    w, h = int(m.group(1)), int(m.group(2))
    px = data[m.end():]
    assert len(px) == 3 * w * h
    return w, h, px


def test_the_states_file_is_what_this_file_writes_and_each_datagram_gives_its_state():
    assert STATES_FILE.read_text(encoding="ascii") == states_text(), \
        "stale: rewrite with `python3 -B tests/test_sdv_cluster_render.py regold`"
    for name in NAMES:
        t, buf, st = golden(name)
        assert st["needle_kmh10"] == st["speed_kmh10"], "the needle settled"
        if buf is None:
            assert st == state(), name
        else:
            assert cf.drop_reasons(buf) == [] and feed_state(buf) == st, name


@pytest.mark.parametrize("name", NAMES)
def test_each_golden_is_a_p6_ppm_at_320x120_that_the_identifier_scan_and_git_read_as_binary(name):
    data = (RENDER / (name + ".ppm")).read_bytes()
    assert data.startswith(b"P6\n320 120\n255\n") and len(data) == 15 + 115200
    _w, _h, px = ppm(data)
    assert not (set(px) & FORBIDDEN_BYTES), "pixel bytes in printable ASCII or UTF-8 lead bytes"
    assert b"\x00" in data[:8000], "git's auto text detection must see a NUL"


def test_the_manifest_names_each_golden_once_in_sha256sum_form_under_a_name_no_fixture_has():
    lines = MANIFEST.read_text(encoding="ascii").split("\n")
    assert lines[-1] == ""
    got = [re.fullmatch(r"([0-9a-f]{64})  ([a-z-]+)-1920x1080\.ppm", ln) for ln in lines[:-1]]
    assert all(got), [ln for ln, m in zip(lines, got) if not m]
    assert [m.group(2) for m in got] == list(NAMES)
    named = {m.group(2) + FULL_SUFFIX for m in got}
    assert not named & {p.name for p in RENDER.iterdir()}, "sha256sum -c beside the goldens must check no golden"


def test_hazard_dark_is_moving_d_by_design_and_the_fixtures_say_so():
    """The dark phase of hazard 1 draws what hazard 0 draws, so the two goldens and their manifest lines are equal; the
    phase is held by the blink test, not by this pair."""
    assert (RENDER / "hazard-dark.ppm").read_bytes() == (RENDER / "moving-d.ppm").read_bytes()
    assert manifest()["hazard-dark"] == manifest()["moving-d"]
    words = " ".join(STATES_FILE.read_text(encoding="ascii").replace("#", " ").split())
    assert "hazard-dark equals moving-d byte for byte by design" in words
    assert "hazard-dark cannot come from a dump (a dump is at t_ms 0); no-data has no datagram" in words


def test_the_fixture_directory_holds_the_goldens_the_states_and_the_manifest_only():
    assert sorted(p.name for p in RENDER.iterdir()) == sorted([n + ".ppm" for n in NAMES] + [STATES_FILE.name,
                                                                                               MANIFEST.name])


def test_the_palette_avoids_printable_ascii_and_utf8_lead_bytes():
    for word in PALETTE:
        assert word >> 24 == 0xFF
        assert not ({(word >> s) & 0xFF for s in (16, 8, 0)} & FORBIDDEN_BYTES), hex(word)
    assert BG >> 16 & 0xFF == 0, "the background's red is a NUL byte in every PPM"


# ============================================================ the C build

CFLAGS = ("-std=c99", "-Wall", "-Wextra", "-ffp-contract=off")       # the design's
STRICT = ("-Werror", "-Wpedantic")

# The driver: one command per stdin line, one reply line each. A state is 19 integers: mode, present[6], fresh[6], then
# speed_kmh10 ctl_kmh10 ax_cms2 steer_d10 gear hazard needle_kmh10.
#   render OUT W H STRIDE FILL T STATE   cl_render into a canvas filled with FILL, padding checked; PPM to OUT
#   dump OUT W H STATE                    cl_dump_ppm to OUT
#   feed OUT W H T HEX                    cl_feed_decode and cl_state_from_feed in C, then render as above to OUT
#   crc W H T STATE                       FNV-1a 64 of the visible pixel words
#   box W H T STATE X0 Y0 X1 Y1           FNV-1a 64 of the words of [X0, X1) x [Y0, Y1) only
#   probe W H T STATE N X Y ...           the words at N points
#   colours W H T STATE                   the distinct words, ascending
#   size W H                              cl_render of the zeroed state on a W x H canvas, then cl_dump_ppm at W x H
#   rdump OUT W H STRIDE FILL STATE       cl_render_dump onto a caller's canvas filled with FILL; PPM to OUT
#   rdump-null W H STRIDE                 cl_render_dump with no state onto a caller's canvas
#   devfull W H STATE                     cl_dump_ppm to /dev/full through a buffer larger than the PPM
#   flaky N W H STATE                     cl_dump_ppm to an unbuffered stream whose write N fails (-1: none)
#   swap | ppm OUT | bad                  cl_canvas_swap_rb, cl_ppm_write and the refusals on fixed canvases
DRIVER_C = r"""
#define _GNU_SOURCE	/* fopencookie, for the flaky stream only */
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/types.h>
#include "cl_feed.h"
#include "cl_render.h"
#include "cl_state.h"

#define PAD 0xA5A5A5A5u
#define MAXTOK 512

static char *tok[MAXTOK];
static int ntok, at;

/* A stream whose write number fail (from 0; -1: none) fails, and which takes every other one; taken counts the bytes
 * it took. fopencookie(3): the write function returns 0 on an error, never a negative value. */
typedef struct flaky {
	long calls, fail;
	size_t taken;
} flaky;

static ssize_t flaky_write(void *cookie, const char *buf, size_t size)
{
	flaky *k = cookie;

	(void)buf;
	if (k->calls++ == k->fail)
		return 0;
	k->taken += size;
	return (ssize_t)size;
}

static uint64_t fnv(const cl_canvas *c, int x0, int y0, int x1, int y1)
{
	uint64_t hsh = 0xcbf29ce484222325u;
	int x, y;

	for (y = y0; y < y1; y++)
		for (x = x0; x < x1; x++) {
			hsh ^= c->pixels[(size_t)y * (size_t)c->stride + (size_t)x];
			hsh *= 0x100000001b3u;
		}
	return hsh;
}

static long long num(void)
{
	if (at >= ntok) {
		printf("err missing\n");
		exit(2);
	}
	return strtoll(tok[at++], NULL, 0);
}

static void read_state(cl_state *s)
{
	int i;

	memset(s, 0, sizeof *s);
	s->mode = (uint8_t)num();
	for (i = 0; i < CL_SLOT_COUNT; i++)
		s->present[i] = (uint8_t)num();
	for (i = 0; i < CL_SLOT_COUNT; i++)
		s->fresh[i] = (uint8_t)num();
	s->speed_kmh10 = (int32_t)num();
	s->ctl_kmh10 = (int32_t)num();
	s->ax_cms2 = (int32_t)num();
	s->steer_d10 = (int32_t)num();
	s->gear = (int8_t)num();
	s->hazard = (uint8_t)num();
	s->needle_kmh10 = (int32_t)num();
}

/* A canvas of w x h with the given stride: visible pixels set to fill, the padding to PAD. */
static uint32_t *make(cl_canvas *c, int w, int h, int stride, uint32_t fill)
{
	uint32_t *p = malloc((size_t)stride * (size_t)h * sizeof *p);
	int x, y;

	if (!p)
		exit(3);
	for (y = 0; y < h; y++)
		for (x = 0; x < stride; x++)
			p[(size_t)y * (size_t)stride + (size_t)x] = x < w ? fill : PAD;
	c->pixels = p;
	c->width = w;
	c->height = h;
	c->stride = stride;
	return p;
}

static int padding_ok(const cl_canvas *c)
{
	int x, y;

	for (y = 0; y < c->height; y++)
		for (x = c->width; x < c->stride; x++)
			if (c->pixels[(size_t)y * (size_t)c->stride + (size_t)x] != PAD)
				return 0;
	return 1;
}

static void write_ppm(const char *out, const cl_canvas *c)
{
	FILE *f = fopen(out, "wb");
	int rc;

	if (!f) {
		printf("err write\n");
		return;
	}
	rc = cl_ppm_write(f, c);
	if (fclose(f) != 0 || rc != 0) {
		printf("err write\n");
		return;
	}
	printf(padding_ok(c) ? "ok\n" : "err padding\n");
}

/* How many of the n words at p are PAD: "untouched" (all), "written" (none) or "partly". */
static const char *pad_state(const uint32_t *p, size_t n)
{
	size_t i, k = 0;

	for (i = 0; i < n; i++)
		k += p[i] == PAD;
	return k == n ? "untouched" : k == 0 ? "written" : "partly";
}

static int hexval(int ch)
{
	if (ch >= '0' && ch <= '9')
		return ch - '0';
	if (ch >= 'a' && ch <= 'f')
		return ch - 'a' + 10;
	return -1;
}

static void command(void)
{
	const char *cmd = tok[at++];
	cl_canvas c;
	cl_state s;
	uint32_t *p;

	if (!strcmp(cmd, "render") || !strcmp(cmd, "feed")) {
		const char *out = tok[at++];
		int w = (int)num(), h = (int)num(), stride = w;
		uint32_t fill = 0;
		uint64_t t;
		if (!strcmp(cmd, "render")) {
			stride = (int)num();
			fill = (uint32_t)num();
		}
		t = (uint64_t)strtoull(tok[at++], NULL, 0);
		if (!strcmp(cmd, "render")) {
			read_state(&s);
		} else {
			const char *hex = tok[at++];
			unsigned char buf[64];
			size_t n = strlen(hex) / 2, i;
			cl_feed f;
			for (i = 0; i < n && i < sizeof buf; i++)
				buf[i] = (unsigned char)(hexval(hex[2 * i]) * 16 + hexval(hex[2 * i + 1]));
			if (cl_feed_decode(buf, n, &f) != CL_FEED_OK) {
				printf("err drop\n");
				return;
			}
			cl_state_from_feed(&f, &s);
		}
		p = make(&c, w, h, stride, fill);
		if (cl_render(&c, &s, t) != 0)
			printf("err refused\n");
		else
			write_ppm(out, &c);
		free(p);
	} else if (!strcmp(cmd, "dump")) {
		const char *out = tok[at++];
		int w = (int)num(), h = (int)num(), rc;
		FILE *f = fopen(out, "wb");
		read_state(&s);
		if (!f) {
			printf("err open\n");
			return;
		}
		rc = cl_dump_ppm(f, &s, w, h);
		fclose(f);
		printf(rc == 0 ? "ok\n" : "err refused\n");
	} else if (!strcmp(cmd, "crc") || !strcmp(cmd, "box") || !strcmp(cmd, "probe") || !strcmp(cmd, "colours")) {
		int w = (int)num(), h = (int)num(), x, y;
		uint64_t t = (uint64_t)strtoull(tok[at++], NULL, 0);
		read_state(&s);
		p = make(&c, w, h, w, 0);
		if (cl_render(&c, &s, t) != 0) {
			printf("err refused\n");
		} else if (!strcmp(cmd, "crc")) {
			printf("%016" PRIx64 "\n", fnv(&c, 0, 0, w, h));
		} else if (!strcmp(cmd, "box")) {
			int x0 = (int)num(), y0 = (int)num(), x1 = (int)num(), y1 = (int)num();
			if (x0 < 0 || y0 < 0 || x1 > w || y1 > h || x0 >= x1 || y0 >= y1)
				printf("err box\n");
			else
				printf("%016" PRIx64 "\n", fnv(&c, x0, y0, x1, y1));
		} else if (!strcmp(cmd, "probe")) {
			int n = (int)num(), i;
			for (i = 0; i < n; i++) {
				x = (int)num();
				y = (int)num();
				printf(i ? " %08" PRIx32 : "%08" PRIx32, p[(size_t)y * (size_t)w + (size_t)x]);
			}
			printf("\n");
		} else {
			uint32_t seen[64];
			int ns = 0, i, j;
			for (y = 0; y < h; y++)
				for (x = 0; x < w; x++) {
					uint32_t v = p[(size_t)y * (size_t)w + (size_t)x];
					for (i = 0; i < ns && seen[i] != v; i++)
						;
					if (i == ns && ns < 64)
						seen[ns++] = v;
				}
			for (i = 1; i < ns; i++)
				for (j = i; j > 0 && seen[j - 1] > seen[j]; j--) {
					uint32_t tmp = seen[j];
					seen[j] = seen[j - 1];
					seen[j - 1] = tmp;
				}
			for (i = 0; i < ns; i++)
				printf(i ? " %08" PRIx32 : "%08" PRIx32, seen[i]);
			printf("\n");
		}
		free(p);
	} else if (!strcmp(cmd, "swap")) {
		int i;
		p = make(&c, 3, 2, 4, 0);
		for (i = 0; i < 8; i++)
			if (i % 4 != 3)
				p[i] = 0xFF000000u | (uint32_t)(0x10 * i + 1) << 16 | (uint32_t)(0x10 * i + 2) << 8 | (uint32_t)(0x10 * i + 3);
		p[3] = p[7] = 0x11223344u;	/* padding words the swap would change */
		cl_canvas_swap_rb(&c);
		for (i = 0; i < 8; i++)
			printf(i ? " %08" PRIx32 : "%08" PRIx32, p[i]);
		printf("\n");
		free(p);
	} else if (!strcmp(cmd, "ppm")) {
		int i;
		const char *out = tok[at++];
		p = make(&c, 3, 2, 4, 0);
		for (i = 0; i < 8; i++)
			if (i % 4 != 3)
				p[i] = 0xFF000000u | (uint32_t)(0x10 * i + 1) << 16 | (uint32_t)(0x10 * i + 2) << 8 | (uint32_t)(0x10 * i + 3);
		write_ppm(out, &c);
		free(p);
	} else if (!strcmp(cmd, "bad")) {
		/* Six canvases that are no canvas, then a good one with no state; then the dump's refusals. */
		/* Each is the design canvas but for its one defect, on one buffer of PAD words left untouched. */
		size_t ncell = (size_t)CL_DESIGN_W * CL_DESIGN_H;
		uint32_t *cell = malloc(ncell * sizeof *cell);
		cl_canvas b[7];
		int i, rc[20];
		FILE *f = tmpfile();
		if (!cell)
			exit(3);
		for (i = 0; i < (int)ncell; i++)
			cell[i] = PAD;
		memset(&s, 0, sizeof s);
		for (i = 0; i < 7; i++) {
			b[i].pixels = cell;
			b[i].width = CL_DESIGN_W;
			b[i].height = CL_DESIGN_H;
			b[i].stride = CL_DESIGN_W;
		}
		b[0].pixels = NULL;
		b[1].width = 0;
		b[2].height = -1;
		b[3].stride = CL_DESIGN_W - 1;
		b[4].width = CL_CANVAS_MAX + 1;
		b[4].stride = CL_CANVAS_MAX + 1;
		b[5].height = CL_CANVAS_MAX + 1;
		for (i = 0; i < 6; i++)
			rc[i] = cl_render(&b[i], &s, 0);
		rc[6] = cl_render(NULL, &s, 0);
		rc[7] = cl_render(&b[6], NULL, 0);
		rc[8] = cl_dump_ppm(f, &s, 0, CL_DESIGN_H);
		rc[9] = cl_dump_ppm(f, &s, CL_DESIGN_W, -1);
		rc[10] = cl_dump_ppm(f, &s, CL_CANVAS_MAX + 1, CL_DESIGN_H);
		rc[11] = cl_dump_ppm(NULL, &s, CL_DESIGN_W, CL_DESIGN_H);
		rc[12] = cl_dump_ppm(f, NULL, CL_DESIGN_W, CL_DESIGN_H);
		rc[13] = cl_render_dump(&b[6], NULL);
		rc[14] = cl_render_dump(NULL, &s);
		rc[15] = cl_ppm_write(f, &b[0]);
		rc[16] = cl_ppm_write(f, &b[3]);
		rc[17] = cl_ppm_write(f, &b[1]);
		b[2].height = 0;
		rc[18] = cl_ppm_write(f, &b[2]);
		b[2].height = -1;
		rc[19] = cl_ppm_write(NULL, &b[6]);
		for (i = 0; i < 6; i++)
			cl_canvas_swap_rb(&b[i]);
		cl_canvas_swap_rb(NULL);
		for (i = 0; i < 20; i++)
			printf("%d ", rc[i]);
		printf("%s %ld\n", pad_state(cell, ncell), f ? ftell(f) : -1L);
		if (f)
			fclose(f);
		free(cell);
	} else if (!strcmp(cmd, "size")) {
		/* W, H at least 1: both return codes, whether the canvas was written, and the dump file's length. */
		int w = (int)num(), h = (int)num(), rc, rcd;
		FILE *f = tmpfile();
		if (w < 1 || h < 1 || !f) {
			printf("err size\n");
			if (f)
				fclose(f);
			return;
		}
		memset(&s, 0, sizeof s);
		p = make(&c, w, h, w, PAD);
		rc = cl_render(&c, &s, 0);
		rcd = cl_dump_ppm(f, &s, w, h);
		printf("%d %s %d %ld\n", rc, pad_state(p, (size_t)w * (size_t)h), rcd, ftell(f));
		fclose(f);
		free(p);
	} else if (!strcmp(cmd, "rdump")) {
		const char *out = tok[at++];
		int w = (int)num(), h = (int)num(), stride = (int)num();
		uint32_t fill = (uint32_t)num();
		read_state(&s);
		p = make(&c, w, h, stride, fill);
		if (cl_render_dump(&c, &s) != 0)
			printf("err refused\n");
		else
			write_ppm(out, &c);
		free(p);
	} else if (!strcmp(cmd, "rdump-null")) {
		int w = (int)num(), h = (int)num(), stride = (int)num(), rc;
		p = make(&c, w, h, stride, PAD);
		rc = cl_render_dump(&c, NULL);
		printf("%d %s\n", rc, pad_state(p, (size_t)stride * (size_t)h));
		free(p);
	} else if (!strcmp(cmd, "devfull")) {
		/* The buffer is larger than the PPM, so no byte reaches /dev/full before the writer's own flush. */
		int w = (int)num(), h = (int)num(), rc;
		size_t n = (size_t)w * (size_t)h * 3 + 64;
		char *buf = malloc(n);
		FILE *f = fopen("/dev/full", "wb");
		read_state(&s);
		if (!buf || !f || setvbuf(f, buf, _IOFBF, n) != 0) {
			printf("err open\n");
			if (f)
				fclose(f);
			free(buf);
			return;
		}
		rc = cl_dump_ppm(f, &s, w, h);
		fclose(f);
		free(buf);
		printf("%d\n", rc);
	} else if (!strcmp(cmd, "flaky")) {
		static cookie_io_functions_t io = { NULL, flaky_write, NULL, NULL };
		flaky k;
		FILE *f;
		int w, h, rc;
		k.calls = 0;
		k.fail = (long)num();
		k.taken = 0;
		w = (int)num();
		h = (int)num();
		read_state(&s);
		f = fopencookie(&k, "w", io);
		if (!f || setvbuf(f, NULL, _IONBF, 0) != 0) {
			printf("err open\n");
			if (f)
				fclose(f);
			return;
		}
		rc = cl_dump_ppm(f, &s, w, h);
		fclose(f);
		printf("%d %lu\n", rc, (unsigned long)k.taken);
	} else {
		printf("err command\n");
	}
}

int main(void)
{
	static char line[1 << 16];

	while (fgets(line, sizeof line, stdin)) {
		char *q = strtok(line, " \t\n");
		ntok = 0;
		at = 0;
		while (q && ntok < MAXTOK) {
			tok[ntok++] = q;
			q = strtok(NULL, " \t\n");
		}
		if (ntok)
			command();
		fflush(stdout);
	}
	return 0;
}
"""

# The sine driver includes cl_render.c itself, to reach its static lookup: `a sin_q14(a)` for each tenth of a degree.
SINE_C = r"""
#include <stdio.h>
#include "cl_render.c"

int main(void)
{
	int32_t a;

	for (a = -3600; a < 7200; a++)
		printf("%ld %ld\n", (long)a, (long)sin_d10(a));
	return 0;
}
"""


def _missing(what):
    """An input is not there: skip, or fail under SDV_REQUIRE_GEN=1 (read strictly: 1, or off)."""
    value = os.environ.get(REQUIRE_ENV)
    if value == "1":
        pytest.fail("%s=1 and an input of the cluster render tests is missing: %s" % (REQUIRE_ENV, what), pytrace=False)
    if value not in (None, "", "0"):
        pytest.fail("%s is %r: it is 1, or unset (a mistyped switch must not read as off)" % (REQUIRE_ENV, value),
                    pytrace=False)
    pytest.skip(what)


def _gcc():
    gcc = shutil.which("gcc")
    if gcc is None or not sys.platform.startswith("linux"):
        _missing("needs gcc on Linux: runs in WSL and in CI's tooling job")
    return gcc


def _compile(args):
    return subprocess.run(args, capture_output=True, text=True, timeout=300)


def build_driver(gcc, d, *opts):
    src = d / "driver.c"
    src.write_text(DRIVER_C, encoding="ascii")
    out = d / "driver"
    r = _compile([gcc, *CFLAGS, *STRICT, *opts, "-I", str(CLUSTER), "-o", str(out), str(src),
                  str(CLUSTER / "cl_render.c"), str(CLUSTER / "cl_feed.c"), "-lm"])
    assert r.returncode == 0, r.stderr
    return str(out)


# The third build: AddressSanitizer and UndefinedBehaviorSanitizer, every report fatal, so an overrun or undefined
# behaviour in the renderer, the dump or the writer fails the test that reaches it (run() wants exit 0 and no stderr).
SAN = ("-O1", "-fsanitize=address,undefined", "-fno-sanitize-recover=all")
SAN_PROBE_C = "#include <stdlib.h>\n\nint main(void)\n{\n\tchar *p = malloc(4);\n\n\tif (!p)\n\t\treturn 1;\n" \
              "\tp[0] = 0;\n\tfree(p);\n\treturn 0;\n}\n"


def _sanitizers_run(gcc, d):
    """Whether gcc here links a program under SAN and it runs clean: the runtimes are not on every machine."""
    src, exe = d / "san-probe.c", d / "san-probe"
    src.write_text(SAN_PROBE_C, encoding="ascii")
    if _compile([gcc, *CFLAGS, *SAN, "-o", str(exe), str(src)]).returncode != 0:
        return False
    r = subprocess.run([str(exe)], capture_output=True, text=True, timeout=60)
    return r.returncode == 0 and not r.stderr


@pytest.fixture(scope="module", params=["-O0", "-O2", "san"])
def driver(request, tmp_path_factory):
    gcc = _gcc()
    d = tmp_path_factory.mktemp("clrender-" + request.param.lstrip("-"))
    if request.param == "san":
        if not _sanitizers_run(gcc, d):
            pytest.skip("gcc here does not link and run -fsanitize=address,undefined")
        return build_driver(gcc, d, *SAN)
    return build_driver(gcc, d, request.param)


def run(driver, lines):
    r = subprocess.run([driver], input="".join(ln + "\n" for ln in lines), capture_output=True, text=True, timeout=600)
    assert r.returncode == 0 and not r.stderr, (r.returncode, r.stderr)
    out = r.stdout.split("\n")
    assert out[-1] == "" and len(out) == len(lines) + 1, r.stdout[-500:]
    return out[:-1]


def _words(*xs):
    return " ".join(str(x) for x in xs)


def render(driver, out, st, t=0, size=SMALL, stride=None, fill=0):
    w, h = size
    assert run(driver, [_words("render", out, w, h, stride or w, fill, t, *tokens(st))]) == ["ok"]
    return Path(out).read_bytes()


def crcs(driver, cases, size=SMALL):
    """The FNV-1a of each (state, t_ms) render: equal renders give equal values."""
    w, h = size
    return run(driver, [_words("crc", w, h, t, *tokens(st)) for st, t in cases])


def crc(driver, st, t=0, size=SMALL):
    return crcs(driver, [(st, t)], size)[0]


def boxes(driver, cases, box, size=SMALL):
    """The FNV-1a of the pixels [x0, x1) x [y0, y1) only of each (state, t_ms) render."""
    w, h = size
    return run(driver, [_words("box", w, h, t, *tokens(st), *box) for st, t in cases])


def pixel_box(size, box):
    """The pixels that cover a box of design units at a canvas size, by the renderer's own scale (the smaller of
    width / 320 and height / 120, as num / den) and centring."""
    w, h = size
    num, den = (w, 320) if w * 120 <= h * 320 else (h, 120)
    ox, oy = (w - 320 * num // den) // 2, (h - 120 * num // den) // 2
    x0, y0, x1, y1 = box
    return ox + x0 * num // den, oy + y0 * num // den, ox - (-x1 * num // den), oy - (-y1 * num // den)


# Boxes of design units: the set speed's three small digits (x 153..178, y 83..95), clear of its icon (x 142..150),
# km/h (y 70..76) and the dial's marker; and the SIM tag's frame, which only SIM's letters draw white in.
READOUT_BOX = (151, 82, 183, 98)
SIM_BOX = (286, 3, 313, 16)


def probe(driver, st, points, t=0, size=FULL):
    w, h = size
    flat = [c for pt in points for c in pt]
    return [int(x, 16) for x in run(driver, [_words("probe", w, h, t, *tokens(st), len(points), *flat)])[0].split()]


def colours(driver, st, t=0, size=SMALL):
    w, h = size
    return {int(x, 16) for x in run(driver, [_words("colours", w, h, t, *tokens(st))])[0].split()}


# ============================================================ the goldens and the manifest

def _mismatch(tmp_path_factory, name, data):
    d = tmp_path_factory.mktemp("render-mismatch")
    (d / name).write_bytes(data)
    return str(d / name)


@pytest.mark.parametrize("name", NAMES)
def test_each_golden_is_cl_render_of_its_state_on_the_design_canvas(driver, tmp_path, tmp_path_factory, name):
    t, _buf, st = golden(name)
    got = render(driver, tmp_path / "g.ppm", st, t)
    if got != (RENDER / (name + ".ppm")).read_bytes():
        pytest.fail("%s.ppm differs; the new render is %s" % (name, _mismatch(tmp_path_factory, name + ".ppm", got)))


def test_every_golden_with_a_datagram_is_also_what_the_c_decoder_s_state_draws(driver, tmp_path):
    for name in NAMES:
        t, buf, _st = golden(name)
        if buf is None:
            continue
        out = tmp_path / (name + ".ppm")
        assert run(driver, [_words("feed", out, SMALL[0], SMALL[1], t, buf.hex())]) == ["ok"], name
        assert out.read_bytes() == (RENDER / (name + ".ppm")).read_bytes(), name


def manifest():
    return {m.group(2): m.group(1) for m in re.finditer(r"(?m)^([0-9a-f]{64})  ([a-z-]+)-1920x1080\.ppm$",
                                                         MANIFEST.read_text(encoding="ascii"))}


@pytest.mark.parametrize("name", NAMES)
def test_each_1920x1080_render_is_the_manifest_s(driver, tmp_path, tmp_path_factory, name):
    t, _buf, st = golden(name)
    got = render(driver, tmp_path / "f.ppm", st, t, size=FULL)
    assert got.startswith(b"P6\n1920 1080\n255\n") and len(got) == 17 + 1920 * 1080 * 3
    if hashlib.sha256(got).hexdigest() != manifest()[name]:
        pytest.fail("%s at 1920 x 1080 differs from the manifest; the new render is %s"
                    % (name, _mismatch(tmp_path_factory, name + FULL_SUFFIX, got)))


def test_sha256sum_c_beside_the_goldens_checks_1920x1080_renders_saved_under_the_manifest_s_names(driver, tmp_path):
    """For the dump comparison: the fixture directory's files, and beside them a 1920 x 1080 render of each state saved under its
    manifest name; `sha256sum -c` then passes every line and every golden is left as it was."""
    sha = shutil.which("sha256sum")
    if sha is None:
        _missing("needs sha256sum (coreutils)")
    for p in RENDER.iterdir():
        shutil.copyfile(p, tmp_path / p.name)
    for name in NAMES:
        t, _buf, st = golden(name)
        render(driver, tmp_path / (name + FULL_SUFFIX), st, t, size=FULL)
    r = subprocess.run([sha, "-c", MANIFEST.name], cwd=str(tmp_path), capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.stdout.split("\n") == ["%s%s: OK" % (n, FULL_SUFFIX) for n in NAMES] + [""]
    for p in RENDER.iterdir():
        assert (tmp_path / p.name).read_bytes() == p.read_bytes(), p.name
    for name in NAMES:
        (tmp_path / (name + FULL_SUFFIX)).unlink()


def test_the_sim_tag_is_drawn_alike_in_every_state_no_data_included(driver, tmp_path):
    """SIM sits in its box at the top right (x 286..313, y 3..16 on the design canvas), the same in every state."""
    crops = set()
    for name in NAMES:
        t, _b, st = golden(name)
        _w, _h, px = ppm(render(driver, tmp_path / "s.ppm", st, t))
        crops.add(b"".join(px[(y * 320 + 286) * 3:(y * 320 + 314) * 3] for y in range(3, 17)))
    assert len(crops) == 1
    crop = crops.pop()
    assert bytes([0xFA, 0xFA, 0xFA]) in crop and bytes([0x7F, 0x85, 0x8D]) in crop, "SIM in white, in a dim box"


# ============================================================ the display rules

MOVING_ST = golden("moving-d")[2]
SET_ST = golden("set-speed")[2]
LIT_ST = golden("hazard-lit")[2]


def test_the_needle_is_drawn_at_needle_kmh10_only_while_the_speed_is_fresh_and_the_mode_live(driver):
    a, b = replace(MOVING_ST, needle_kmh10=300), replace(MOVING_ST, needle_kmh10=2400)
    assert crc(driver, a) != crc(driver, b), "the needle moves with needle_kmh10"
    stale_a, stale_b = with_slot(a, V, 0, 0), with_slot(b, V, 0, 0)
    assert crc(driver, stale_a) == crc(driver, stale_b), "hidden while the speed is not fresh"
    present_only = with_slot(a, V, 1, 0)
    assert crc(driver, present_only) == crc(driver, with_slot(b, V, 1, 0)), "freshness, not presence"
    nd_a, nd_b = replace(a, mode=0), replace(b, mode=0)
    assert crc(driver, nd_a) == crc(driver, nd_b), "hidden under NO DATA though the speed is fresh"
    assert NEEDLE not in colours(driver, stale_a) | colours(driver, nd_a)
    assert NEEDLE in colours(driver, a)
    assert crc(driver, with_slot(a, V, 0, 1)) == crc(driver, a), "drawn while fresh, though absent"


def _dial_point(kmh10, r_units):
    """The pixel at radius r (design units) on the dial's ray for kmh10, at 1920 x 1080 (6 px a unit, the design box
    from row 180): the dial's centre is (58, 64), 0 km/h at 210 degrees and 300 km/h at -30, y down."""
    th = math.radians((2100 - kmh10 * 4 / 5) / 10)
    return (int(58 * 6 + r_units * 6 * math.cos(th)), int(180 + 64 * 6 - r_units * 6 * math.sin(th)))


@pytest.mark.parametrize("kmh10", list(range(0, 3001, 200)) + [1, 486, 2999])
def test_the_needle_points_at_its_value_on_a_240_degree_dial(driver, kmh10):
    st = replace(MOVING_ST, needle_kmh10=kmh10)
    on = probe(driver, st, [_dial_point(kmh10, r) for r in (12, 24, 36)])
    assert on == [NEEDLE] * 3, [hex(x) for x in on]
    off = probe(driver, st, [_dial_point(kmh10 + 300 if kmh10 < 1500 else kmh10 - 300, 30)])
    assert off != [NEEDLE]


def test_the_needle_is_never_drawn_below_its_value(driver):
    """UN R39, 5.4: the dial has a tenth of a degree for 1.25 tenths of km/h, and a value between two is drawn at the higher."""
    def at(v):
        return crc(driver, replace(MOVING_ST, needle_kmh10=v), 0, (1920, 1080))
    for v in (400, 1395, 2600):                    # v / 1.25 is a whole angle
        assert at(v + 1) != at(v), "a hair above a place is not drawn at it"


def test_the_dial_has_a_tick_every_10_kmh_and_a_figure_every_30(driver):
    """UN R39, 5.2.1: a dial that ends above 200 km/h has 1, 2, 5 or 10 km/h graduations and figures at most 30 apart."""
    st = replace(MOVING_ST, fresh=(0,) * 6)
    ticks = probe(driver, st, [_dial_point(v, 46) for v in range(0, 3001, 100)])
    assert ticks == [WHITE if v % 300 == 0 else DIM for v in range(0, 3001, 100)]
    assert set(probe(driver, st, [_dial_point(v, 46) for v in range(50, 3000, 100)])) == {BG}
    for v in range(0, 3001, 300):                  # a figure stands on the ray, inside the ticks
        x, y = _dial_point(v, 33)
        rows = [[(x + dx, y + dy) for dx in range(-36, 37, 3)] for dy in range(-16, 17, 4)]
        assert any(WHITE in probe(driver, st, row) for row in rows), v


def test_a_needle_outside_the_display_range_is_drawn_at_its_edge(driver):
    assert crc(driver, replace(MOVING_ST, needle_kmh10=3600)) == crc(driver, replace(MOVING_ST, needle_kmh10=3000))
    assert crc(driver, replace(MOVING_ST, needle_kmh10=-50)) == crc(driver, replace(MOVING_ST, needle_kmh10=0))


VALUE_OF = {V: "speed_kmh10", AX: "ax_cms2", STEER: "steer_d10", GEAR: "gear", CTL: "ctl_kmh10"}
OTHER = {V: (486, 1234), AX: (85, -700), STEER: (65, -400), GEAR: (3, -1), CTL: (540, 900)}


@pytest.mark.parametrize("slot", sorted(VALUE_OF), ids=[SLOTS[s] for s in sorted(VALUE_OF)])
def test_a_periodic_value_is_drawn_only_while_its_slot_is_fresh_and_the_mode_live(driver, slot):
    key = VALUE_OF[slot]
    base = replace(SET_ST, needle_kmh10=0)
    x, y = (replace(base, **{key: v}) for v in OTHER[slot])
    assert crc(driver, x) != crc(driver, y), "drawn while fresh and live"
    assert crc(driver, with_slot(x, slot, 0, 0)) == crc(driver, with_slot(y, slot, 0, 0)), "not drawn when stale"
    assert crc(driver, with_slot(x, slot, 1, 0)) == crc(driver, with_slot(y, slot, 1, 0)), "freshness, not presence"
    assert crc(driver, replace(x, mode=0)) == crc(driver, replace(y, mode=0)), "not drawn under NO DATA"
    assert crc(driver, with_slot(x, slot, 0, 0)) != crc(driver, x), "a stale slot is drawn otherwise: as --"
    assert crc(driver, with_slot(x, slot, 0, 1)) == crc(driver, x), "fresh though absent from the last datagram"


def test_no_data_draws_no_value_and_shows_no_data_and_a_live_state_never_does(driver):
    full = replace(LIT_ST, ctl_kmh10=540, present=(1,) * 6, fresh=(1,) * 6)
    assert crc(driver, replace(full, mode=0)) == crc(driver, state()), "NO DATA hides every value and the telltale"
    assert AMBER in colours(driver, state())
    frozen = golden("frozen")[2]
    for st in (frozen, full, golden("parked-n")[2], replace(state(), mode=1)):
        assert AMBER not in colours(driver, st)
    assert crc(driver, replace(state(), mode=1)) != crc(driver, state())


HAZ_BOX = (147, 1, 174, 23)          # the hazard telltale's place in the design canvas


def _haz_box(driver, st, t=0):
    x0, y0, x1, y1 = HAZ_BOX
    rows = [[(6 * x + 3, 180 + 6 * y + 3) for x in range(x0, x1)] for y in range(y0, y1)]
    return {c for i in range(0, len(rows), 4) for c in probe(driver, st, sum(rows[i:i + 4], []), t)}


def test_the_hazard_telltale_gives_light_only_while_it_is_lit_and_dashes_while_it_is_not_known(driver):
    """UN R121, 5.3.5: no light from a telltale but for its condition; Table 1, item 6: red."""
    r, g, b = (HAZ_LIT >> 16 & 255, HAZ_LIT >> 8 & 255, HAZ_LIT & 255)
    assert HAZ_LIT in colours(driver, LIT_ST, 0) and r > 200 and g < 80 and b < 80
    off = replace(LIT_ST, hazard=0)
    for st, t in ((LIT_ST, 500), (off, 0), (off, 500)):
        assert HAZ_LIT not in colours(driver, st, t)
        assert _haz_box(driver, st, t) == {BG}, "nothing in its place"
    absent = with_slot(LIT_ST, HAZARD, 0, 0)
    for st in (absent, replace(LIT_ST, mode=0), with_slot(LIT_ST, HAZARD, 0, 1)):
        c = colours(driver, st, 0)
        assert HAZ_LIT not in c and GREY in c
        assert GREY in _haz_box(driver, st), "not known is not off"
    assert crc(driver, with_slot(LIT_ST, HAZARD, 1, 0)) == crc(driver, LIT_ST), "presence, not freshness"
    assert crc(driver, absent, 0) == crc(driver, absent, 500), "the dashes are neither phase"


def test_t_ms_selects_only_the_blink_phase_at_1_5_hz_lit_at_zero(driver):
    off = replace(LIT_ST, hazard=0)
    ts = [0, 1, 333, 334, 500, 666, 667, 999, 1000, 123456789, 2 ** 63, 2 ** 64 - 1]
    assert len(set(crcs(driver, [(off, t) for t in ts]))) == 1, "nothing but the blink depends on t_ms"
    assert len(set(crcs(driver, [(golden("frozen")[2], t) for t in ts]) + [crc(driver, golden("frozen")[2])])) == 2
    got = crcs(driver, [(LIT_ST, t) for t in range(2000)])
    lit, dark = got[0], got[500]
    assert HAZ_LIT in colours(driver, LIT_ST, 0) and HAZ_LIT not in colours(driver, LIT_ST, 500), "lit at t_ms 0"
    assert lit != dark and set(got) == {lit, dark}
    want = [lit if (3 * t) % 2000 < 1000 else dark for t in range(2000)]
    assert got == want
    runs = sum(1 for t in range(2000) if got[t] == lit and got[t - 1] == dark)
    assert runs == 3 and got.count(lit) == 1000, "three lit phases in two seconds, half the time lit"
    big = crcs(driver, [(LIT_ST, t) for t in (10 ** 12, 10 ** 12 + 500, 2 ** 64 - 1)])
    assert big[0] == lit and big[1] == dark
    assert big[2] == (lit if (3 * ((2 ** 64 - 1) % 2000)) % 2000 < 1000 else dark)


def test_the_gear_is_n_for_zero_d_for_any_forward_gear_and_r_for_any_reverse_gear(driver):
    g = {k: crc(driver, replace(MOVING_ST, gear=k)) for k in (0, 1, 3, 127, -1, -2, -128)}
    assert g[1] == g[3] == g[127] and g[-1] == g[-2] == g[-128]
    assert len({g[0], g[1], g[-1]}) == 3
    stale = crc(driver, with_slot(MOVING_ST, GEAR, 0, 0))
    assert stale not in (g[0], g[1], g[-1])


def test_the_speed_digits_are_tenths_rounded_up_and_the_range_is_held(driver):
    def sp(v):
        return crc(driver, replace(MOVING_ST, speed_kmh10=v, needle_kmh10=0))
    assert sp(481) == sp(490) != sp(480) == sp(471)
    assert sp(0) != sp(1) == sp(10), "never below the speed (UN R39, 5.4)"
    assert sp(3000) == sp(3600) and sp(0) == sp(-20)
    assert len({sp(0), sp(95), sp(995), sp(3000)}) == 4, "one, two and three digits"


@pytest.mark.parametrize("kmh10", [0, 1, 10, 11, 90, 91, 99, 100, 101, 990, 991, 999, 1000, 2990, 2991, 3000])
def test_the_speed_digits_are_clfeed_s_speed_digits(driver, kmh10):
    assert crc(driver, replace(MOVING_ST, speed_kmh10=kmh10, needle_kmh10=0)) == crc(
        driver, replace(MOVING_ST, speed_kmh10=10 * cf.speed_digits(kmh10), needle_kmh10=0))


# The seven-segment forms of 0..9, bit 0 a (top) to bit 6 g (middle), in the order cl_render.c's comment gives.
SEVEN = (0x3F, 0x06, 0x5B, 0x4F, 0x66, 0x6D, 0x7D, 0x07, 0x7F, 0x6F)


def _segment_pixels(x, y, w, h, t):
    """The 1920 x 1080 pixels (6 px a unit, the design box from row 180) at the centres of segments a..g of a digit
    whose box is at (x, y), w x h, its segments t thick, all in design units."""
    xl, xr, xm = x + t / 2, x + w - t / 2, x + w / 2
    yt, ym, yb = y + t / 2, y + h / 2, y + h - t / 2
    pts = [(xm, yt), (xr, (yt + ym) / 2), (xr, (ym + yb) / 2), (xm, yb), (xl, (ym + yb) / 2), (xl, (yt + ym) / 2),
           (xm, ym)]
    return [(int(u * 6), int(180 + v * 6)) for u, v in pts]


@pytest.mark.parametrize("d", range(10))
def test_each_digit_is_its_seven_segment_form_in_the_speed_and_the_readout(driver, d):
    """The speed's ones place (box x 177, y 24, 22 x 42, segments 5 thick) and the readout's (x 171, y 83, 7 x 12, 2
    thick) light exactly d's segments, so no digit can be drawn as a shape it is not."""
    st = replace(SET_ST, speed_kmh10=10 * d, needle_kmh10=0, ctl_kmh10=10 * d)
    got = probe(driver, st, _segment_pixels(177, 24, 22, 42, 5) + _segment_pixels(171, 83, 7, 12, 2))
    want = [bool(SEVEN[d] >> i & 1) for i in range(7)]
    assert [c == WHITE for c in got[:7]] == want, (d, [hex(c) for c in got[:7]])
    assert [c == CYAN for c in got[7:]] == want, (d, [hex(c) for c in got[7:]])


@pytest.mark.parametrize("d", range(10))
def test_each_digit_is_its_seven_segment_form_in_the_tens_and_the_hundreds_places(driver, d):
    """The tens places (the speed's box at x 149, the readout's at x 162) light exactly d's segments at 1d0 km/h, and
    the hundreds places (x 121 and x 153) exactly those of d at d00 km/h for d 1..3, so no place draws a digit as a
    shape it is not."""
    cases = [(100 + 10 * d, 149, 162)] + ([(100 * d, 121, 153)] if 1 <= d <= 3 else [])
    want = [bool(SEVEN[d] >> i & 1) for i in range(7)]
    for kmh, big_x, small_x in cases:
        st = replace(SET_ST, speed_kmh10=10 * kmh, needle_kmh10=0, ctl_kmh10=10 * kmh)
        got = probe(driver, st, _segment_pixels(big_x, 24, 22, 42, 5) + _segment_pixels(small_x, 83, 7, 12, 2))
        assert [c == WHITE for c in got[:7]] == want, (d, kmh, [hex(c) for c in got[:7]])
        assert [c == CYAN for c in got[7:]] == want, (d, kmh, [hex(c) for c in got[7:]])


def test_the_bars_are_signed_steering_positive_left_and_acceleration_positive_forward(driver):
    """At 1920 x 1080 (6 px a unit, the design box from row 180): the steering bar's zero is x 260 on row 70, the
    acceleration bar's zero is row 68 on x 303; each fills from its zero, 27 and 35 units at full scale."""
    left, right = (255 * 6, 180 + 70 * 6), (265 * 6, 180 + 70 * 6)
    up, down = (303 * 6, 180 + 60 * 6), (303 * 6, 180 + 76 * 6)
    pos = replace(MOVING_ST, steer_d10=450, ax_cms2=1000)
    assert probe(driver, pos, [left, up]) == [WHITE, WHITE]
    assert WHITE not in probe(driver, pos, [right, down])
    neg = replace(MOVING_ST, steer_d10=-450, ax_cms2=-1000)
    assert probe(driver, neg, [right, down]) == [WHITE, WHITE]
    assert WHITE not in probe(driver, neg, [left, up])
    zero = replace(MOVING_ST, steer_d10=0, ax_cms2=0)
    assert WHITE not in probe(driver, zero, [left, right, up, down])
    edge = replace(MOVING_ST, steer_d10=900, ax_cms2=2000)
    assert crc(driver, edge) == crc(driver, replace(edge, steer_d10=1500, ax_cms2=2600))
    assert crc(driver, replace(edge, steer_d10=-900, ax_cms2=-2000)) == crc(driver, replace(edge, steer_d10=-1500,
                                                                                          ax_cms2=-2600))


def test_the_bars_fill_27_and_35_units_at_the_display_range_s_edges(driver):
    """At 1920 x 1080 (6 px a unit, the design box from row 180), on row 70 and on column 303: at +-900 the steering
    bar ends 27 units from its zero (x 233 and x 287), and at +-2000 the acceleration bar 35 units (rows 33 and 103)."""
    row, col = 180 + 70 * 6, 303 * 6
    pos = replace(MOVING_ST, steer_d10=900, ax_cms2=2000)
    assert probe(driver, pos, [(233 * 6, row), (col, 180 + 33 * 6)]) == [WHITE, WHITE]
    assert WHITE not in probe(driver, pos, [(233 * 6 - 1, row), (col, 180 + 33 * 6 - 1)])
    neg = replace(MOVING_ST, steer_d10=-900, ax_cms2=-2000)
    assert probe(driver, neg, [(287 * 6 - 1, row), (col, 180 + 103 * 6 - 1)]) == [WHITE, WHITE]
    assert WHITE not in probe(driver, neg, [(287 * 6, row), (col, 180 + 103 * 6)])


@pytest.mark.parametrize("kmh10", [0, 200, 540, 1000, 1500, 2000, 2800, 3000])
def test_the_set_speed_marker_is_on_the_dial_at_ctl_only_while_ctl_is_fresh_and_live(driver, kmh10):
    st = replace(SET_ST, ctl_kmh10=kmh10, needle_kmh10=0)
    assert probe(driver, st, [_dial_point(kmh10, 53.5)]) == [CYAN]
    for hidden in (with_slot(st, CTL, 0, 0), replace(st, mode=0)):
        assert probe(driver, hidden, [_dial_point(kmh10, 53.5)]) != [CYAN] and CYAN not in colours(driver, hidden)


def test_the_set_speed_readout_is_whole_km_h_rounded_half_up_and_held_to_its_range(driver):
    """The readout alone (READOUT_BOX at 320 x 120: the marker on the dial moves with the unrounded ctl_kmh10, so a
    whole-render crc cannot isolate it) is (ctl_kmh10 + 5) / 10, as the speed's digits; a value outside 0..3000 reads
    as the range's edge, and the marker sits at that edge too."""
    base = replace(SET_ST, needle_kmh10=0)
    ks = (544, 545, 550, 554, 555, 0, 4, 5, -50, 2994, 2995, 3000, 3600)
    r = dict(zip(ks, boxes(driver, [(replace(base, ctl_kmh10=k), 0) for k in ks], READOUT_BOX)))
    assert r[545] == r[550] == r[554] != r[544], "54.5 to 55.4 km/h read 55, 54.4 reads 54"
    assert r[555] != r[554] and r[0] == r[4] != r[5]
    assert r[2995] == r[3000] != r[2994], "300 from 299.5 km/h"
    assert r[3600] == r[3000] and r[-50] == r[0], "held to 0..300 km/h"
    whole = crcs(driver, [(replace(base, ctl_kmh10=k), 0) for k in (3600, 3000, -50, 0)])
    assert whole[0] == whole[1] and whole[2] == whole[3], "the marker is held to the range as the readout is"
    assert len(set(boxes(driver, [(replace(base, ctl_kmh10=10 * v), 0) for v in (0, 9, 10, 99, 100, 300)],
                         READOUT_BOX))) == 6, "the box holds the digits"


def test_a_nonzero_byte_counts_as_1_and_any_mode_but_live_is_no_data(driver):
    """cl_state.h holds present, fresh and hazard at 0 or 1 and the mode at CL_MODE_NO_DATA or CL_MODE_LIVE; a byte
    outside those is read in the safe direction for the mode: any mode but live draws NO DATA, never a value."""
    full = replace(LIT_ST, ctl_kmh10=540, present=(1,) * 6, fresh=(1,) * 6)
    for t in (0, 500):
        nd = crc(driver, replace(full, mode=0), t)
        assert nd == crc(driver, state(), t)
        for mode in (2, 3, 128, 255):
            assert crc(driver, replace(full, mode=mode), t) == nd, mode
        want = crc(driver, full, t)
        for b in (2, 7, 128, 255):
            assert crc(driver, replace(full, fresh=(b,) * 6), t) == want, ("fresh", b)
            assert crc(driver, replace(full, present=(b,) * 6, fresh=(b,) * 6), t) == want, ("present", b)
            assert crc(driver, replace(full, hazard=b), t) == want, ("hazard", b)


def test_the_frozen_stack_shows_every_periodic_slot_as_dashes_the_hazard_held_and_no_no_data(driver):
    frozen = golden("frozen")[2]
    assert frozen["present"] == (0, 0, 0, 0, 1, 0) and frozen["mode"] == 1 and frozen["hazard"] == 1
    kept = replace(frozen, speed_kmh10=486, needle_kmh10=486, ax_cms2=85, steer_d10=65, gear=3, ctl_kmh10=540)
    assert crc(driver, kept) == crc(driver, frozen), "values that are not fresh are not drawn"
    c = colours(driver, frozen)
    assert HAZ_LIT in c and GREY in c and not ({NEEDLE, CYAN, AMBER} & c)


# ============================================================ purity, the dump, the canvas

def test_the_render_covers_every_visible_pixel_and_never_the_padding(driver, tmp_path):
    for name in ("moving-d", "no-data"):
        t, _b, st = golden(name)
        clean = render(driver, tmp_path / "a.ppm", st, t)
        assert render(driver, tmp_path / "b.ppm", st, t, fill=0xDEADBEEF) == clean
        assert render(driver, tmp_path / "c.ppm", st, t, stride=SMALL[0] + 7, fill=0x12345678) == clean
        odd = render(driver, tmp_path / "d.ppm", st, t, size=(333, 125), stride=341, fill=0xDEADBEEF)
        assert odd.startswith(b"P6\n333 125\n255\n") and odd == render(driver, tmp_path / "e.ppm", st, t, size=(333, 125))


def test_the_dump_is_the_render_with_the_needle_settled_and_the_blink_lit(driver, tmp_path):
    for name in NAMES:
        t, _b, st = golden(name)
        moved = replace(st, needle_kmh10=st["speed_kmh10"] // 2 + 700)
        for size in (SMALL, (640, 360)):
            out = tmp_path / "dump.ppm"
            assert run(driver, [_words("dump", out, size[0], size[1], *tokens(moved))]) == ["ok"]
            assert out.read_bytes() == render(driver, tmp_path / "r.ppm", st, 0, size=size), (name, size)
    out = tmp_path / "lit.ppm"
    assert run(driver, [_words("dump", out, 640, 360, *tokens(LIT_ST))]) == ["ok"]
    assert out.read_bytes() != render(driver, tmp_path / "r.ppm", LIT_ST, 500, size=(640, 360)), "lit, not dark"


def test_cl_render_dump_on_a_caller_s_padded_canvas_is_the_settled_lit_render_and_refuses_no_state(driver, tmp_path):
    """cl_render_dump is what the feed step and the QNX back end call on a canvas of their own (a Screen buffer whose stride can be padded):
    over any prior fill it draws the render at t_ms 0 with the needle at the speed, and never the padding; with no
    state it returns -1 and writes nothing."""
    for name in NAMES:
        t, _b, st = golden(name)
        moved = replace(st, needle_kmh10=st["speed_kmh10"] // 2 + 700)
        for size, stride in ((SMALL, SMALL[0] + 5), ((333, 125), 341)):
            out = tmp_path / "rd.ppm"
            assert run(driver, [_words("rdump", out, size[0], size[1], stride, 0x12345678, *tokens(moved))]) == ["ok"]
            got = out.read_bytes()
            assert got == render(driver, tmp_path / "r.ppm", st, 0, size=size), (name, size)
            if size == SMALL and t == 0:
                assert got == (RENDER / (name + ".ppm")).read_bytes(), "a dump of a lit-phase golden's state is the golden"
    for size, stride in ((SMALL, SMALL[0]), (SMALL, SMALL[0] + 5), ((1920, 1080), 1936)):
        assert run(driver, [_words("rdump-null", size[0], size[1], stride)]) == ["-1 untouched"], size


def test_the_ppm_writer_writes_p6_rgb_in_row_order_without_the_padding(driver, tmp_path):
    out = tmp_path / "p.ppm"
    assert run(driver, [_words("ppm", out)]) == ["ok"]
    want = b"P6\n3 2\n255\n" + bytes(b for i in (0, 1, 2, 4, 5, 6) for b in (0x10 * i + 1, 0x10 * i + 2, 0x10 * i + 3))
    assert out.read_bytes() == want


def test_a_write_that_fails_only_when_the_stream_is_flushed_is_reported(driver):
    """Through a buffer larger than the PPM, no byte reaches /dev/full until the writer flushes: the dump must see that
    failure, not report a file that holds nothing (the back end still checks fclose)."""
    for size in (SMALL, (333, 125)):
        assert run(driver, [_words("devfull", size[0], size[1], *tokens(MOVING_ST))]) == ["-1"], size


def test_a_failed_write_is_reported_and_a_failed_header_write_stops_the_writer(driver):
    """An unbuffered stream that takes every write but one: the header's write failing returns -1 with no byte more; a
    pixel's write failing returns -1 though every later write and the flush succeed; none failing writes the PPM."""
    w, h = SMALL
    ppm_len = len(b"P6\n320 120\n255\n") + 3 * w * h
    assert run(driver, [_words("flaky", -1, w, h, *tokens(MOVING_ST))]) == ["0 %d" % ppm_len]
    assert run(driver, [_words("flaky", 0, w, h, *tokens(MOVING_ST))]) == ["-1 0"], "the header failed: nothing more"
    for n in (1, 1000, ppm_len - 16):
        rc, taken = run(driver, [_words("flaky", n, w, h, *tokens(MOVING_ST))])[0].split()
        assert rc == "-1" and 0 < int(taken) < ppm_len, n


def test_the_channel_swap_exchanges_red_and_blue_and_leaves_the_padding(driver):
    got = run(driver, ["swap"])[0].split()
    want = []
    for i in range(8):
        if i % 4 == 3:
            want.append("%08x" % 0x11223344)
        else:
            want.append("ff%02x%02x%02x" % (0x10 * i + 3, 0x10 * i + 2, 0x10 * i + 1))
    assert got == want


def test_a_canvas_that_is_no_canvas_is_refused_and_nothing_is_written(driver):
    assert run(driver, ["bad"]) == ["-1 " * 20 + "untouched 0"]


@pytest.mark.parametrize("size,drawn", [
    ((320, 120), True), ((CANVAS_MAX, 120), True), ((320, CANVAS_MAX), True), ((321, 121), True),
    ((319, 120), False), ((320, 119), False), ((319, 119), False), ((160, 60), False), ((32, 12), False), ((1, 1), False),
    ((CANVAS_MAX, 119), False), ((319, CANVAS_MAX), False), ((CANVAS_MAX + 1, 120), False), ((320, CANVAS_MAX + 1), False)])
def test_a_canvas_is_drawn_from_the_design_canvas_up_to_16384_on_a_side_and_refused_outside(driver, size, drawn):
    """Below 320 x 120 a unit is under a pixel, so SIM and the small digits are no longer drawn whole (and two set
    speeds can share their digits' pixels): cl_render and the dump refuse such a canvas and write nothing."""
    w, h = size
    want = "0 written 0 %d" % (len("P6\n%d %d\n255\n" % (w, h)) + 3 * w * h) if drawn else "-1 untouched -1 0"
    assert run(driver, [_words("size", w, h)]) == [want]


@pytest.mark.parametrize("size", [(320, 120), (321, 121), (400, 150)])
def test_at_the_smallest_canvases_each_whole_speed_and_set_speed_has_digits_of_its_own_and_sim_is_whole(driver, tmp_path,
                                                                                                      size):
    base = replace(SET_ST, needle_kmh10=0)
    speeds = crcs(driver, [(replace(base, speed_kmh10=10 * v), 0) for v in range(301)], size)
    assert len(set(speeds)) == 301, "only the speed's digits change"
    sets = boxes(driver, [(replace(base, ctl_kmh10=10 * v), 0) for v in range(301)], pixel_box(size, READOUT_BOX), size)
    assert len(set(sets)) == 301
    _w, _h, px = ppm(render(driver, tmp_path / "s.ppm", base, 0, size=size))
    x0, y0, x1, y1 = pixel_box(size, SIM_BOX)
    white = sum(px[3 * (y * size[0] + x):3 * (y * size[0] + x) + 3] == b"\xfa\xfa\xfa" for y in range(y0, y1)
                for x in range(x0, x1))
    cells = sum(row.count("#") for ch in "SIM" for row in glyphs()[ch])
    assert white >= cells, "each of SIM's cells has a pixel of its own"


def test_every_pixel_is_a_palette_word_0xffrrggbb(driver):
    seen = set()
    for name in NAMES:
        t, _b, st = golden(name)
        seen |= colours(driver, st, t)
        seen |= colours(driver, st, t, size=(1280, 1024))
    assert seen <= PALETTE, sorted(hex(x) for x in seen - PALETTE)
    assert {BG, DIM, GREY, WHITE, NEEDLE, CYAN, HAZ_LIT, AMBER} == seen, "each colour is used"


@pytest.mark.parametrize("size,box", [((320, 120), (0, 0, 320, 120)), ((1920, 1080), (0, 180, 1920, 720)),
                                      ((1920, 720), (0, 0, 1920, 720)), ((1920, 480), (320, 0, 1280, 480)),
                                      ((1280, 1024), (0, 272, 1280, 480)), ((400, 400), (0, 125, 400, 150))])
def test_the_layout_is_in_proportion_one_scale_the_design_box_centred(driver, tmp_path, size, box):
    """The scale is the smaller of width/320 and height/120, the same on both axes; the design box is centred and
    everything outside it is background. The box's rows and columns each hold more than background."""
    w, h = size
    bx, by, bw, bh = box
    s = Fraction(bw, 320)
    assert Fraction(bh, 120) == s
    _w, _h, px = ppm(render(driver, tmp_path / "l.ppm", golden("set-speed")[2], 0, size=size))
    bg = bytes([0x00, 0x08, 0x14])
    rows = [px[y * w * 3:(y + 1) * w * 3] for y in range(h)]
    for y in list(range(0, by)) + list(range(by + bh, h)):
        assert rows[y] == bg * w, ("row", y)
    lit = [y for y in range(h) if rows[y] != bg * w]
    assert lit[0] - by <= 6 * s, "the SIM tag's box begins 3 units from the top"
    cols = set()
    for y in lit[::3]:
        xs = [x for x in range(w) if rows[y][3 * x:3 * x + 3] != bg]
        cols |= {xs[0], xs[-1]}
    assert bx <= min(cols) and max(cols) < bx + bw, "nothing outside the box"
    assert min(cols) - bx <= 12 * s and bx + bw - 1 - max(cols) <= 12 * s, "the dial and the bars reach its sides"


# ============================================================ the C build itself

def test_the_c_lookup_folds_the_quadrants_and_interpolates_the_table(tmp_path):
    gcc = _gcc()
    src = tmp_path / "sine.c"
    src.write_text(SINE_C, encoding="ascii")
    r = _compile([gcc, *CFLAGS, "-Wno-unused-function", "-I", str(CLUSTER), "-o", str(tmp_path / "sine"), str(src)])
    assert r.returncode == 0, r.stderr
    out = subprocess.run([str(tmp_path / "sine")], capture_output=True, text=True, timeout=60).stdout.split("\n")
    s = {int(a): int(v) for a, v in (ln.split() for ln in out if ln)}
    assert len(s) == 10800
    tab = clsine.table()
    for a in range(-3600, 7200):
        assert abs(s[a] - 16384 * math.sin(math.radians(a / 10))) <= 2, a
    for a in range(0, 3600):
        assert s[a + 3600] == s[a] and s[a - 3600] == s[a] and s[a + 1800] == -s[a] and s[-a] == -s[a], a
        if a <= 1800:
            assert s[1800 - a] == s[a], a
    for d in range(91):
        assert s[10 * d] == tab[d] and s[1800 - 10 * d] == tab[d] and s[1800 + 10 * d] == -tab[d]


def test_the_headers_compile_alone_and_the_renderer_is_integer_only_on_this_machine(tmp_path):
    gcc = _gcc()
    for h in ("cl_render.h",):
        one = tmp_path / "alone.c"
        one.write_text('#include "%s"\n#include "%s"\nint cl_alone;\n' % (h, h), encoding="ascii")
        r = _compile([gcc, *CFLAGS, *STRICT, "-I", str(CLUSTER), "-c", "-o", str(tmp_path / "alone.o"), str(one)])
        assert r.returncode == 0, (h, r.stderr)
    if platform.machine() not in ("x86_64", "AMD64", "aarch64", "arm64"):
        pytest.skip("-mgeneral-regs-only is checked on x86_64 and aarch64 only")
    r = _compile([gcc, *CFLAGS, *STRICT, "-mgeneral-regs-only", "-O2", "-I", str(CLUSTER), "-c", "-o",
                  str(tmp_path / "r.o"), str(CLUSTER / "cl_render.c")])
    assert r.returncode == 0, r.stderr


# ============================================================ rewriting the fixtures

def regold():
    """Rewrite the goldens, the states file and the manifest from the renderer as it stands (gcc on Linux)."""
    gcc = shutil.which("gcc")
    if gcc is None:
        print("regold: needs gcc", file=sys.stderr)
        return 2
    RENDER.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as d:
        drv = build_driver(gcc, Path(d), "-O2")
        lines = []
        for name in NAMES:
            t, _buf, st = golden(name)
            render(drv, RENDER / (name + ".ppm"), st, t)
            full = render(drv, Path(d) / "full.ppm", st, t, size=FULL)
            lines.append("%s  %s%s\n" % (hashlib.sha256(full).hexdigest(), name, FULL_SUFFIX))
    MANIFEST.write_text("".join(lines), encoding="ascii", newline="\n")
    STATES_FILE.write_text(states_text(), encoding="ascii", newline="\n")
    print("regold: wrote %d goldens, %s and %s" % (len(NAMES), STATES_FILE.name, MANIFEST.name))
    return 0


if __name__ == "__main__":
    if sys.argv[1:] != ["regold"]:
        print("usage: python3 -B tests/test_sdv_cluster_render.py regold", file=sys.stderr)
        sys.exit(2)
    sys.exit(regold())
