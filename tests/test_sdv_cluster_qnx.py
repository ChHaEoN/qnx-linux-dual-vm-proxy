"""Instrument cluster QNX back end: the QNX back end qnx-cluster and the cluster's Makefile (sdv/cluster).

What is tested, and how, on Linux with no QNX SDP:

- The back end's source, read as text (qnx_cluster.c, with cl_app.c and cl_app.h, qnx-cluster's portable half):
  - qnx_cluster.c includes <screen/screen.h>, <hyp_shm.h>, POSIX and the cluster's own headers only, and the portable
    half C99, POSIX and the cluster's own headers only; none of them includes a header of monitor.c's, and the Makefile
    names nothing under ipc-test/.
  - Every Screen function, type and constant qnx_cluster.c names is one of the Screen interface names,
    written out here by hand (never read from screen.h), or one of the property accessors and
    handle types by which the properties are set and read; no other file of sdv/cluster names one.
    Both routes are there: the window route posts with flags 0; the pixmap route blits the whole
    pixmap and posts with SCREEN_WAIT_IDLE (the wait means the display shows the post, so the blit has read the one
    pixmap buffer before the next frame writes it); two window buffers; the socket on every address at port 7190.
  - A buffer is drawn into only when its pointer, stride and size fit, and it is the route's own; the window's own
    buffer size is read only without --size, and the bounds are checked before any buffer is made; the stride is
    taken in pixels, the blit and the posts name the window's render buffer, each frame takes that buffer afresh (and
    refuses a handle read as NULL), and the window's and the pixmap's format, usage and size are set before their
    buffers are made; the pixmap's buffer is read as its render buffer, the size kept is width by height in that order,
    the pixmap route blits before it posts, and the posted rectangle is width by height.
  - SIGUSR1 alone is held off while the display is opened and while a frame or a dump is made; SIGTERM and SIGINT are
    never held, and the first of them puts back both signals' default action.
  - The drain loop checks the stop flag and is bounded; the back end's C is integer only and reads CLOCK_MONOTONIC only.
  - The portable sources the two back ends build from are pinned by their sha256; cl_app.c and the guest's C files
    keep their lines within 120 columns at tab 8.
- cl_app.c built here with gcc behind a display written here in place of qnx_cluster.c's Screen calls (a canvas whose
  rows carry padding that a frame must never write), through cl_app_main as qnx_cluster.c's main calls it, on loopback
  and an ephemeral port this file chooses (never 7190):
  - --render-state FILE --dump PATH [--size WxH], as cluster-sim's: each dump golden at 320 x 120, the manifest at the
    default 1920 x 1080, a datagram over the backstop as the frozen golden, every refusal (exit 2, nothing written and
    no display opened), and a dump that cannot be written or whose close fails (a link-time wrap of fclose) (exit 1);
  - --pattern: the test pattern against a reference written here, at --size and at the display's own size, red and
    blue exchanged by --swap-rb, the route handed to the display, SIGUSR1 ignored; cl_app_pattern refuses a canvas
    whose stride is under its width and writes nothing;
  - the cluster: the first frame no data, datagrams to the goldens' frames, the SIGUSR1 dump of a fresh state (the
    needle settled, the blink lit) and of a silent one after STALE_MS (the dump's own cl_tick, with frames far apart),
    without --dump and when it cannot be written or its close fails (the cluster draws on), a burst of SIGUSR1 while
    frames are drawn (a sanity check: nothing here interrupts the test's display), --swap-rb on the frames and never on
    the dump, every drop counted on the counts line;
  - the drain, one pass at a time: at most CL_APP_DRAIN_MAX datagrams, and none once the stop flag is set;
  - the signals: the display checks in its open and in every frame that SIGUSR1 is held and SIGTERM and SIGINT are
    not; a post that waits for a signal is ended by SIGTERM or SIGINT with exit 0 and never by SIGUSR1; a post that
    never returns is ended by a second SIGTERM or SIGINT, by that signal's default action; a signal that lands inside a
    post, or SIGTERM inside the dump (a link-time wrap of fopen), is acted on as that ends, before the next frame; a
    SIGUSR1 inside the dump is taken as the dump ends, so a second dump follows;
  - the live frames: the telltale's two phases, and NO DATA once the feed has been silent (waited for with a
    deadline); after a late frame the next frames come a period apart, never in a burst of the frames it missed;
  - the failures: a display that cannot be opened, buffers outside the renderer's bounds, a frame that cannot be
    drawn or posted, a port that cannot be bound, a clock or a receive that fails (link-time wraps of clock_gettime
    and recv) (exit 1); every refused command line (exit 2, nothing opened).
- The Makefile, with make: `make -n qnx-cluster` names qcc -Vgcc_ntoaarch64le with the design's flags
  (-std=c99 -Wall -Wextra -ffp-contract=off), cl_link.c and -lhyp -lscreen -lsocket -lm, writing to OUT; `make
  cluster-sim` builds with gcc into OUT with no warning, and the binary draws the goldens; an OUT inside the repository
  is refused by its text, and under another spelling (a symbolic link, or another letter case where the file system
  ignores case) by the directory's identity, before anything is made and by `make -n` too; the default OUT is outside
  it, and the qnx-cluster target stops before any compiler without the SDP's environment.

Nothing here is a result: the values are simulated vehicle values a datagram can carry, and every number is a
design value of sdv/cluster.

What this does NOT show: that qnx-cluster builds (the qcc build runs on the PC with the SDP, never in CI) or runs on
QNX; any Screen call (none is executed anywhere: the display here is this file's own); that the CPU can write a window
buffer under the Pi's display driver, which route draws, what the display shows, which channel order it wants, or where the window
sits beside the launcher, all left unchecked here; whether a signal would interrupt a Screen call, or
whether a Screen call returns once a stop has come (the display here stands in for a post that waits and for one that
never returns); any timing (the sleeps are margins, not figures); and any safety property: the cluster judges nothing.

The C half needs gcc on Linux (WSL Ubuntu-24.04 or CI's tooling job), and the Makefile tests make as well; without
them those tests skip, and under SDV_REQUIRE_GEN=1 they fail instead. The sanitizer build alone skips where gcc does not
link and run it, under SDV_REQUIRE_GEN=1 too. The socket and signal tests also need Linux.
"""
import hashlib
import os
import re
import select
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
CLUSTER = REPO / "sdv" / "cluster"
RENDER = HERE / "fixtures" / "cluster" / "render"
MANIFEST = RENDER / "manifest-1920x1080.sha256"
REQUIRE_ENV = "SDV_REQUIRE_GEN"

_saved = sys.dont_write_bytecode
sys.dont_write_bytecode = True
if str(CLUSTER) not in sys.path:
    sys.path.insert(0, str(CLUSTER))
import clfeed as cf  # noqa: E402

sys.dont_write_bytecode = _saved

CL3_FILES = ("cl_app.h", "cl_app.c", "qnx_cluster.c", "Makefile")
PERIOD_MS = 40          # design values: cl_app.h's CL_APP_PERIOD_MS, CL_APP_DRAIN_MAX and CL_APP_PATTERN_EDGE
DRAIN_MAX = 64
PATTERN_EDGE = 40
STALE_MS = 500          # cl_step.h's CL_STALE_MS
SMALL = (320, 120)
FULL = (1920, 1080)
FEED_PORT = 7190
DROPS = 12              # cl_step.h's CL_STEP_DROPS: cl_feed.h's ten rules after CL_FEED_OK, then the order rule

# The portable sources qnx-cluster and cluster-sim are built from, by sha256. The QNX back end includes them and edits
# none: a change to one updates this table with it.
PORTABLE_SHA256 = {
    "cl_state.h": "d1ecd7d482f948a39d9a2000600fddd2be9908cd88bf06f93ab6ced0f9a43c9b",
    "cl_feed.h": "1317a3e7689d609167e363bfd81455b098b57b0ce844c31b7a71f8db71d0b20b",
    "cl_feed.c": "128800f7b2cd5e5f0e0d50d1f6f0a3ad09aca9093cab3b68ccb35fe0697bd1d7",
    "cl_render.h": "57c4ef8d69a37c62d402fe575101e26ca17e276a3ba303afbf2a2168030283dd",
    "cl_render.c": "dddaae41649433510da79b6c7412166eda8b207a7076543882d5db7f69cdad2a",
    "cl_glyphs.h": "910cffad0d56399fcfebbd73b5b141f72c6da1769d1b5b2a8da4f9e40af4d887",
    "cl_sine.h": "da5892ef2fbd088a1f1633d980f44eecaddf8c3c3b1f2e3318342827b0e340ff",
    "cl_step.h": "6e52e2ecd9ad53ef8d05e85223c882aad86ae6dda2c0d0e7e2522b7ffb737bc7",
    "cl_step.c": "95fb27c4b5c3218a2985d658cf83a43f5fa77f891f51aa10b882525bdf8a703e",
    "cluster_sim.c": "9d08e5b8b6181208f0769540ad1e38426d41f44090be8e2580c1cf6df12463e4",
}

# The Screen interface names used by both routes; never read from screen.h.
SPEC_32_CALLS = {"screen_create_context", "screen_create_window", "screen_create_window_buffers", "screen_post_window",
                 "screen_create_pixmap", "screen_create_pixmap_buffer", "screen_blit"}
SPEC_32_CONSTANTS = {"SCREEN_APPLICATION_CONTEXT", "SCREEN_PROPERTY_FORMAT", "SCREEN_FORMAT_RGBX8888",
                     "SCREEN_PROPERTY_USAGE", "SCREEN_USAGE_WRITE", "SCREEN_USAGE_NATIVE", "SCREEN_PROPERTY_BUFFER_SIZE",
                     "SCREEN_PROPERTY_RENDER_BUFFERS", "SCREEN_PROPERTY_POINTER", "SCREEN_PROPERTY_STRIDE",
                     "SCREEN_WAIT_IDLE"}
# --scene gpu's, on the window route alone: the window over the scene's.
SPEC_32_CONSTANTS |= {"SCREEN_FORMAT_RGBA8888", "SCREEN_PROPERTY_TRANSPARENCY", "SCREEN_TRANSPARENCY_SOURCE_OVER",
                      "SCREEN_PROPERTY_ZORDER"}
# The back end sets its properties on a window and a pixmap and reads them from a window, a pixmap and a buffer: these
# accessors are how, and the four handle types are what they take and give.
SPEC_32_ACCESSORS = {"screen_set_window_property_iv", "screen_get_window_property_iv", "screen_get_window_property_pv",
                     "screen_set_pixmap_property_iv", "screen_get_pixmap_property_pv", "screen_get_buffer_property_iv",
                     "screen_get_buffer_property_pv"}
SPEC_32_TYPES = {"screen_context_t", "screen_window_t", "screen_pixmap_t", "screen_buffer_t"}
SPEC_32 = SPEC_32_CALLS | SPEC_32_CONSTANTS | SPEC_32_ACCESSORS | SPEC_32_TYPES

# monitor.c's own headers and the shared ones beside it (ipc-test/common): the cluster includes none of them.
MONITOR_HEADERS = {"frame.h", "frame_io.h", "shm_chan.h", "shm_map.h", "vss_contract.h", "vss_profiles.h", "vss_ctl.h",
                   "console_io.h", "ivshm_client.h"}
POSIX_HEADERS = {"<arpa/inet.h>", "<errno.h>", "<fcntl.h>", "<netinet/in.h>", "<poll.h>", "<signal.h>", "<stddef.h>",
                 "<stdint.h>", "<stdio.h>", "<stdlib.h>", "<string.h>", "<sys/socket.h>", "<sys/stat.h>", "<sys/types.h>",
                 "<time.h>", "<unistd.h>"}
OWN_HEADERS = {'"cl_app.h"', '"cl_feed.h"', '"cl_render.h"', '"cl_state.h"', '"cl_step.h"', '"cl_link.h"', '"cl_super.h"',
               '"cl_backup.h"', '"cl_layer.h"', '"cl_sign.h"', '"cl_show.h"', '"../score/cl_load.h"', '"../score/cl_ends.h"'}

DUMP_GOLDENS = (
    ("parked-n", dict(v=0.0, a_x=0.0, steer=0.0, gear=0, hazard=0)),
    ("moving-d", dict(v=13.5, a_x=0.85, steer=6.5, gear=3, hazard=0)),
    ("reversing-r", dict(v=-1.75, a_x=-0.4, steer=-12.0, gear=-1, hazard=0)),
    ("hazard-lit", dict(v=13.5, a_x=0.85, steer=6.5, gear=3, hazard=1)),
    ("stale-steer", dict(v=13.5, a_x=0.85, gear=3, hazard=0)),
    ("set-speed", dict(v=13.5, a_x=0.85, steer=6.5, gear=3, hazard=0, ctl_v=15.0)),
    ("frozen", dict(hazard=1)),
)
MOVING = DUMP_GOLDENS[1][1]
HAZARD = DUMP_GOLDENS[3][1]
DROP_NAMES = dict((code, name) for name, code in cf.DROP_CODES.items())
DROP_NAMES[DROPS - 1] = "order"


def dg(seq=1, age_ms=0, **slots):
    return cf.encode(seq, 0, age_ms=age_ms, **slots)


def golden(name):
    return (RENDER / (name + ".ppm")).read_bytes()


def manifest():
    return {m.group(2): m.group(1) for m in re.finditer(r"(?m)^([0-9a-f]{64})  ([a-z-]+)-1920x1080\.ppm$",
                                                         MANIFEST.read_text(encoding="ascii"))}


def ppm_pixels(data):
    """A binary PPM's width, height and RGB bytes."""
    m = re.match(rb"P6\n(\d+) (\d+)\n255\n", data)
    assert m, data[:20]
    w, h = int(m.group(1)), int(m.group(2))
    body = data[m.end():]
    assert len(body) == 3 * w * h
    return w, h, body


def swapped(data):
    """The PPM with red and blue exchanged in every pixel: cl_canvas_swap_rb's canvas, written as a PPM."""
    w, h, body = ppm_pixels(data)
    out = bytearray(body)
    out[0::3], out[2::3] = body[2::3], body[0::3]
    return b"P6\n%d %d\n255\n" % (w, h) + bytes(out)


def pattern_ppm(w, h, swap=False):
    """The test pattern as cl_app.h states it, written here apart from cl_app.c: a white border of t = min(w, h) / 40
    pixels at the four edges, a white square from the border to 4t at the top left, and red, green and blue bars from
    left to right between the borders, each a third of the width between them."""
    t = min(w, h) // PATTERN_EDGE
    white = b"\xff\xff\xff"
    bars = [b"\xff\x00\x00", b"\x00\xff\x00", b"\x00\x00\xff"]
    if swap:
        bars = [b[::-1] for b in bars]
    inner = b"".join(bars[(x - t) * 3 // (w - 2 * t)] for x in range(t, w - t))
    plain = white * t + inner + white * t
    marked = white * (4 * t) + inner[3 * (3 * t):] + white * t
    rows = [white * w if y < t or y >= h - t else (marked if y < 4 * t else plain) for y in range(h)]
    return b"P6\n%d %d\n255\n" % (w, h) + b"".join(rows)


def _code(name, strings=False):
    """A C file without its comments and, unless strings, its string literals."""
    text = (CLUSTER / name).read_text(encoding="ascii")
    text = re.sub(r"/\*.*?\*/", " ", text, flags=re.S)
    return text if strings else re.sub(r'"(?:\\.|[^"\\])*"', '""', text)


def _includes(name):
    return set(re.findall(r'^\s*#\s*include\s+(\S+)', (CLUSTER / name).read_text(encoding="ascii"), re.M))


def _function(name, fn, strings=False):
    """The body of fn in a C file, from its opening brace to the closing one in column 0."""
    code = _code(name, strings)
    m = re.search(r"^\w[\w \t*]*\b%s\([^)]*\)\s*\{(.*?)^\}" % re.escape(fn), code, re.S | re.M)
    assert m, fn
    return m.group(1)


# ============================================================ the back end's source

def test_the_back_end_includes_screen_h_posix_and_the_cluster_s_headers_only():
    incs = _includes("qnx_cluster.c")
    assert "<screen/screen.h>" in incs and '"cl_app.h"' in incs
    # <hyp_shm.h>: qnx_cluster.c alone (the link's region), never the portable half below
    assert incs <= {"<screen/screen.h>", "<hyp_shm.h>"} | POSIX_HEADERS | OWN_HEADERS, incs
    for name in ("cl_app.c", "cl_app.h"):
        incs = _includes(name)
        assert incs and incs <= POSIX_HEADERS | OWN_HEADERS, (name, incs)
    assert '"cl_app.h"' in _includes("cl_app.c")


def test_no_file_of_the_back_end_includes_a_header_of_monitor_c_s_or_names_ipc_test():
    for name in ("qnx_cluster.c", "cl_app.c", "cl_app.h"):
        names = {Path(i.strip('<>"')).name for i in _includes(name)}
        assert not names & MONITOR_HEADERS, (name, names & MONITOR_HEADERS)
        assert "monitor" not in _code(name), name
    make = (CLUSTER / "Makefile").read_text(encoding="ascii")
    assert "ipc-test" not in make and "sdv-out" not in make


def test_every_screen_name_the_back_end_uses_is_one_of_the_allowed_names_and_their_property_accessors():
    """The permitted Screen interface names (SPEC_32_CALLS, SPEC_32_CONSTANTS), and the accessors and handle types that
    the property set and read calls take (SPEC_32_ACCESSORS, SPEC_32_TYPES), listed separately below."""
    text = (CLUSTER / "qnx_cluster.c").read_text(encoding="ascii")
    used = set(re.findall(r"\b(?:screen|SCREEN)_\w+", text))
    assert used <= SPEC_32, sorted(used - SPEC_32)
    code = set(re.findall(r"\b(?:screen|SCREEN)_\w+", _code("qnx_cluster.c")))
    assert SPEC_32_CALLS | SPEC_32_CONSTANTS <= code, sorted((SPEC_32_CALLS | SPEC_32_CONSTANTS) - code)


def test_no_other_file_of_sdv_cluster_calls_screen():
    for p in sorted(CLUSTER.iterdir()):
        if p.suffix in (".c", ".h") and p.name != "qnx_cluster.c":
            code = _code(p.name)
            assert not re.search(r"\bscreen_\w+\s*\(|\bSCREEN_\w+", code), p.name
            assert "<screen/" not in p.read_text(encoding="ascii"), p.name


def test_the_routes_post_blit_and_create_their_buffers_as_the_source_contract_says():
    code = _code("qnx_cluster.c")
    for name in re.findall(r"^#define (\w+) 2\b", code, re.M):
        code = re.sub(r"\b%s\b" % name, "2", code)
    posts = re.findall(r"screen_post_window\(([^;]*)\)\s*!=\s*0", code)
    assert len(posts) == 2, posts
    flags = sorted(p.rsplit(",", 1)[1].strip() for p in posts)
    assert flags == ["0", "SCREEN_WAIT_IDLE"], flags
    assert re.search(r"screen_blit\([^;]*,\s*NULL\)", code), "the whole pixmap, with no attribute"
    assert re.search(r"screen_create_window_buffers\(\s*\w+(?:\.\w+|->\w+)*\s*,\s*2\s*\)", code)
    assert re.search(r"void\s*\*\s*\w+\[2\]", code), "storage for one handle per buffer created"
    assert re.search(r"screen_create_context\(\s*&[\w.>-]+\s*,\s*SCREEN_APPLICATION_CONTEXT\s*\)", code)
    assert re.search(r"SCREEN_USAGE_WRITE\s*\|\s*SCREEN_USAGE_NATIVE", code)


def test_the_back_end_draws_only_into_a_buffer_whose_pointer_stride_and_size_fit_and_the_route_s_own():
    """Nothing here runs a Screen call, so these are read from the source: the frame's canvas is the pixmap's buffer on
    the pixmap route and the window's render buffer on the window route, and either is refused unless its pointer is
    set and aligned, its stride a whole number of pixels no less than the width, and its size the size set."""
    canvas = re.sub(r"\s+", " ", _function("qnx_cluster.c", "canvas_of"))
    for check in ("!ptr", "(uintptr_t)ptr % sizeof(uint32_t) != 0", "stride % (int)sizeof(uint32_t) != 0",
                  "stride / (int)sizeof(uint32_t) < b->width", "size[0] != b->width", "size[1] != b->height"):
        assert check in canvas, check
    frame = re.sub(r"\s+", " ", _function("qnx_cluster.c", "frame"))
    assert "b->route == CL_APP_ROUTE_PIXMAP ? b->pbuf : b->wbuf" in frame and "b->wbuf = rb[0];" in frame
    opened = re.sub(r"\s+", " ", _function("qnx_cluster.c", "open_display"))
    assert "if (width == 0 && screen_get_window_property_iv(back.win, SCREEN_PROPERTY_BUFFER_SIZE, size) != 0)" in opened
    for edge in ("size[0] < CL_DESIGN_W", "size[0] > CL_CANVAS_MAX", "size[1] < CL_DESIGN_H", "size[1] > CL_CANVAS_MAX"):
        assert edge in opened, edge
    assert opened.index("CL_CANVAS_MAX") < opened.index("screen_create_window_buffers"), "bounds before any buffer"


def _flat(name, fn):
    """fn's body with its string literals kept and its white space made single spaces."""
    return re.sub(r"\s+", " ", _function(name, fn, strings=True))


def test_the_back_end_reads_the_stride_in_bytes_and_blits_posts_and_rotates_its_buffers_as_the_source_orders_them():
    """Read from the source, as nothing here runs Screen: SCREEN_PROPERTY_STRIDE is a byte count, so the canvas takes
    it in pixels; the pixmap's buffer is read as its render buffer; the size kept is width by height in that order;
    the pixmap route blits the pixmap into the window's render buffer before it posts, and both routes post it whole
    (width by height) and with the buffer of the frame; each frame takes the window's render buffer afresh, refuses a
    handle read as NULL, and is refused, not drawn, when the buffer does not fit."""
    assert "c->stride = stride / (int)sizeof(uint32_t);" in _flat("qnx_cluster.c", "canvas_of")
    opened = _flat("qnx_cluster.c", "open_display")
    assert "screen_get_pixmap_property_pv(back.pix, SCREEN_PROPERTY_RENDER_BUFFERS, &pb)" in opened
    assert "back.width = size[0];" in opened and "back.height = size[1];" in opened
    assert "SCREEN_PROPERTY_RENDER_BUFFERS, &pb) != 0 || !pb)" in opened, "a NULL pixmap buffer is refused"
    show = _flat("qnx_cluster.c", "show")
    assert "screen_blit(b->ctx, b->wbuf, b->pbuf, NULL)" in show
    assert show.index("screen_blit(") < show.index("SCREEN_WAIT_IDLE)"), "the pixmap route blits, then posts"
    assert "rect[0] = 0;" in show and "rect[1] = 0;" in show, "the dirty rectangle starts at the origin"
    assert "rect[2] = b->width;" in show and "rect[3] = b->height;" in show
    posts = re.findall(r"screen_post_window\(([^;]*)\)\s*!=\s*0", show)
    assert len(posts) == 2 and all(p.startswith("b->win, b->wbuf, 1, rect,") for p in posts), posts
    body = _function("qnx_cluster.c", "frame", strings=True)
    assert "\n\tb->wbuf = rb[0];\n" in body, "an unconditional statement at the body's own level"
    assert ('if (canvas_of(b, b->route == CL_APP_ROUTE_PIXMAP ? b->pbuf : b->wbuf, c) != 0) '
            'return fail("the buffer cannot be drawn into");') in re.sub(r"\s+", " ", body)
    assert "SCREEN_PROPERTY_RENDER_BUFFERS, rb) != 0 || !rb[0])" in re.sub(r"\s+", " ", body)


def test_the_back_end_sets_the_format_usage_and_size_of_the_window_and_the_pixmap_before_their_buffers():
    opened = re.sub(r"\s+", " ", _function("qnx_cluster.c", "open_display", strings=True))
    sets = [(m.group(1), m.group(2), m.group(3), m.group(4)) for m in re.finditer(
        r"screen_set_(window|pixmap)_property_iv\(back\.(\w+), (SCREEN_PROPERTY_\w+), (&?\w+)\)", opened)]
    assert [s[:3] for s in sets] == [("window", "win", "SCREEN_PROPERTY_FORMAT"), ("window", "win", "SCREEN_PROPERTY_USAGE"),
                                     ("window", "win", "SCREEN_PROPERTY_BUFFER_SIZE"),
                                     ("window", "win", "SCREEN_PROPERTY_TRANSPARENCY"), ("window", "win", "SCREEN_PROPERTY_ZORDER"),
                                     ("pixmap", "pix", "SCREEN_PROPERTY_FORMAT"), ("pixmap", "pix", "SCREEN_PROPERTY_USAGE"),
                                     ("pixmap", "pix", "SCREEN_PROPERTY_BUFFER_SIZE")], sets
    assert [s[3] for s in sets] == ["&format", "&usage", "size", "&transparency", "&z", "&format", "&usage", "size"], sets
    last = {"window": opened.index("screen_create_window_buffers("), "pixmap": opened.index("screen_create_pixmap_buffer(")}
    for kind in ("window", "pixmap"):
        for m in re.finditer(r"screen_set_%s_property_iv\(" % kind, opened):
            assert m.start() < last[kind], kind
    assert opened.index("screen_create_pixmap(") < opened.index("screen_set_pixmap_property_iv(")
    assert opened.index("screen_create_window(") < opened.index("screen_set_window_property_iv(")


def test_the_back_end_binds_every_address_at_the_feed_s_port_with_the_design_frame_period():
    main = _function("qnx_cluster.c", "main")
    assert re.search(r"\.addr\s*=\s*INADDR_ANY\s*;", main)
    assert re.search(r"\.port\s*=\s*CL_FEED_PORT\s*;", main)
    assert re.search(r"\.period_ms\s*=\s*CL_APP_PERIOD_MS\s*;", main)
    assert re.search(r"\br = cl_app_main\(\s*argc\s*,\s*argv\s*,[^;]*;.*\breturn r;", main, re.S)
    assert re.search(r"#define CL_FEED_PORT %d\b" % FEED_PORT, (CLUSTER / "cl_feed.h").read_text(encoding="ascii"))


def test_the_design_values_are_cl_app_h_s():
    text = (CLUSTER / "cl_app.h").read_text(encoding="ascii")
    for name, value in (("CL_APP_PERIOD_MS", PERIOD_MS), ("CL_APP_DRAIN_MAX", DRAIN_MAX),
                        ("CL_APP_PATTERN_EDGE", PATTERN_EDGE), ("CL_APP_FULL_W", FULL[0]), ("CL_APP_FULL_H", FULL[1])):
        assert re.search(r"^#define %s %d\b" % (name, value), text, re.M), name


def test_the_drain_loop_checks_the_stop_flag_and_is_bounded():
    body = _function("cl_app.c", "cl_app_drain")
    loops = re.findall(r"\b(?:while|for)\s*\(([^{;]*(?:;[^{;]*;[^{]*)?)\)\s*\{", body)
    assert len(loops) == 1, loops
    assert "CL_APP_DRAIN_MAX" in loops[0] and re.search(r"!\s*\*\s*stop\b", loops[0]), loops[0]
    assert "cl_app_take(" in body and "recv_of(" in body and "cl_feed_step_live(" in _function("cl_app.c", "cl_app_take")
    assert re.search(r"cl_app_drain\([^;]*&stop_flag, peer, &feed\.foreign\)", _function("cl_app.c", "feed_take"))
    assert _code("cl_app.c").count("cl_app_drain(") == 2, "feed_take alone calls it"
    backup = _function("cl_app.c", "drain_backup")
    assert re.search(r"while \([^;{]*n < CL_APP_DRAIN_MAX && !stop_flag\)", backup) and "r2ops->backup(" in backup
    live = _function("cl_app.c", "cluster_loop")
    assert re.search(r"while\s*\(\s*!\s*stop_flag\s*\)", live) and live.count("feed_take(") == 1
    assert live.count("drain_backup(") == 1 and live.index("drain_backup(") < live.index("mono_ms(") < live.index("draw(")


def test_sigusr1_alone_is_held_while_the_display_is_opened_and_a_frame_or_a_dump_is_made():
    """SIGUSR1 never cuts a Screen call or the dump short: the open, each frame and each SIGUSR1 dump are made between
    hold_signals(1) and hold_signals(0), over SIGUSR1 alone. SIGTERM and SIGINT are never held, so that a stop reaches a
    Screen call that waits, and the first of them puts back both signals' default action, so that a second one ends a
    process whose Screen call does not return even then."""
    for fn, works in (("draw", ("d->frame(d->impl, &c)", "d->show(d->impl)")),
                      ("dump_now", ("write_dump(o->dump, state, d->width, d->height, o->level_id)",)),
                      ("cl_app_main", ("platform->open(&d, o.route_id, o.width, o.height)",))):
        body = re.sub(r"\s+", " ", _function("cl_app.c", fn))
        assert body.count("hold_signals(1);") == 1 and body.count("hold_signals(0);") == 1, fn
        for work in works:
            assert body.index("hold_signals(1);") < body.index(work) < body.index("hold_signals(0);"), (fn, work)
    signals = re.sub(r"\s+", " ", _function("cl_app.c", "set_signals"))
    assert re.findall(r"sigaddset\(&held, (\w+)\)", signals) == ["SIGUSR1"], signals
    assert "dfl.sa_handler = SIG_DFL;" in signals and "sigemptyset(&dfl.sa_mask)" in signals
    assert re.search(r"sigprocmask\(on \? SIG_BLOCK : SIG_UNBLOCK, &held, NULL\)", _code("cl_app.c"))
    stop = re.sub(r"\s+", " ", _function("cl_app.c", "on_stop"))
    assert "stop_flag = 1;" in stop
    for sig in ("SIGTERM", "SIGINT"):
        assert "sigaction(%s, &dfl, NULL)" % sig in stop, sig
    for fn in ("cluster_loop", "run_pattern"):
        assert "stop_flag ? 0 : 1" in re.sub(r"\s+", " ", _function("cl_app.c", fn)), "a frame a stop cuts short: " + fn


def test_the_back_end_is_integer_only_and_every_rule_is_on_clock_monotonic():
    """The one read of the time of day is local_min's, for --clock's digits: nothing else takes it."""
    for name in ("qnx_cluster.c", "cl_app.c", "cl_app.h"):
        code = _code(name)
        assert not re.search(r"\b(float|double)\b|<math\.h>|\b\d+\.\d*f?\b|\b\d+e\d+\b", code), name
        assert not re.search(r"\b(gettimeofday|time|clock|sleep|usleep|nanosleep)\s*\(", code), name
    assert sorted(re.findall(r"clock_gettime\s*\(\s*(\w+)", _code("cl_app.c"))) == ["CLOCK_MONOTONIC", "CLOCK_REALTIME"]
    assert "CLOCK_REALTIME" in _function("cl_app.c", "local_min") and _code("cl_app.c").count("local_min") == 2
    assert "clock_gettime" not in _code("qnx_cluster.c")
    assert not re.search(r"\b(MSG_DONTWAIT|SO_REUSE\w+)\b", _code("cl_app.c")), "POSIX: O_NONBLOCK by fcntl"


def test_the_portable_sources_are_feed_renderer_and_step_byte_for_byte():
    for name, digest in sorted(PORTABLE_SHA256.items()):
        assert hashlib.sha256((CLUSTER / name).read_bytes()).hexdigest() == digest, name


def test_sdv_cluster_holds_qnx_files_and_no_binary_or_object():
    names = {p.name for p in CLUSTER.iterdir()}
    assert set(CL3_FILES) <= names and "__init__.py" not in names
    assert not names & {"qnx-cluster", "cluster-sim", "out", "build"}, names
    assert not [n for n in names if n.endswith((".o", ".so", ".a", ".bin", ".ppm", ".map", ".lst"))]


def test_qnx_files_and_this_one_are_ascii_with_lf_only():
    for p in [CLUSTER / n for n in CL3_FILES] + [Path(__file__)]:
        data = p.read_bytes()
        assert b"\r" not in data, p.name
        data.decode("ascii")


def test_cl_app_c_and_the_guest_s_c_files_keep_their_lines_within_120_columns_at_tab_8():
    for name in ("cl_app.c", "cl_guest.c", "cl_guest.h", "qnx_cl_guest.c"):
        lines = (CLUSTER / name).read_text(encoding="ascii").split("\n")
        wide = [i + 1 for i, ln in enumerate(lines) if len(ln.expandtabs(8)) > 120]
        assert not wide, (name, wide)


def _sections(text):
    out = []
    for ln in text.split("\n"):
        if ln.startswith("## "):
            out.append((ln[3:], []))
        elif out:
            out[-1][1].append(ln)
    return out


def test_the_readme_lists_qnx_files_after_step_and_its_section_comes_before_what_is_portable():
    text = (CLUSTER / "README.md").read_text(encoding="utf-8")
    rows = [ln for ln in text.split("## ", 1)[0].rstrip("\n").split("\n") if ln.startswith("| `")]
    at = next(i for i, ln in enumerate(rows) if ln.startswith("| `cluster_sim.c` |"))
    assert rows[at + 1].startswith("| `cl_app.h`, `cl_app.c` |"), rows[at + 1:]
    assert rows[at + 2].startswith("| `qnx_cluster.c` |") and rows[at + 3].startswith("| `Makefile` |")
    assert len(rows) == at + 4, "QNX back end's rows end the table"
    heads = [h for h, _b in _sections(text)]
    i = heads.index("What is portable")
    assert heads[i - 1] == "The QNX back end: qnx-cluster" and heads[i - 2] == "The feed step and cluster-sim", heads
    assert heads[i + 1:] == ["Tests", "The feeder", "What this does not demonstrate"], heads


def test_the_readme_states_the_back_end_s_rules_and_what_its_tests_do_not_show():
    secs = dict(_sections((CLUSTER / "README.md").read_text(encoding="utf-8")))
    words = " ".join(" ".join(secs["The QNX back end: qnx-cluster"]).split())
    for rule in ("`--render-state FILE --dump PATH [--size WxH]`", "`--route window|pixmap`", "`--pattern`",
                 "`--swap-rb`", "SIGUSR1", "`qnx-cluster: dump written`", "`qnx-cluster: ready`", "port 7190",
                 "`CL_APP_DRAIN_MAX` (64)", "`CL_APP_PERIOD_MS` (40)", "`SCREEN_WAIT_IDLE`", "from 320 x 120 to 16384 x 16384",
                 "`make qnx-cluster`", "`make cluster-sim`", "`qcc -Vgcc_ntoaarch64le`", "`-lhyp -lscreen -lsocket -lm`",
                 "is never committed", "`OUT` inside the repository is refused before anything is made",
                 "tests/test_sdv_cluster_qnx.py", "What these tests do not show"):
        assert rule in words, rule
    portable = " ".join(" ".join(secs["What is portable"]).split())
    for rule in ("`qnx_cluster.c` is the one file here that is not portable", "`cl_app.c` and `cl_app.h`",
                 "`cl_step.c` and `cl_step.h` are plain C99", "`cluster_sim.c` is the Linux back end"):
        assert rule in portable, rule


def test_the_readme_states_the_signals_and_the_out_guard_as_the_code_keeps_them():
    words = " ".join(" ".join(dict(_sections((CLUSTER / "README.md").read_text(encoding="utf-8")))[
        "The QNX back end: qnx-cluster"]).split())
    for rule in ("SIGUSR1 is held off while the display is opened and while a frame or a dump is made",
                 "SIGTERM and SIGINT are never held", "the run still ends as the stop does, with exit 0",
                 "a second SIGTERM or SIGINT ends the process at once, by that signal's default action",
                 "by identity", "`test -ef`", "even by `make -n`", "a stop while a post waits",
                 "a post that never returns"):
        assert rule in words, rule
    for stale in ("SIGTERM, SIGINT and SIGUSR1 are held off",
                  "the signals are held off while a frame or a dump is made",
                  "and an `OUT` inside the repository is refused."):
        assert stale not in words, stale


def test_qnx_cluster_sets_no_window_size_position_or_z_order_and_the_readme_says_so():
    """Window placement is not checked here: the window and the pixmap get the format, the usage and the buffer size
    alone, but for --scene gpu's two under back.over, and the README states the limit."""
    code = _code("qnx_cluster.c")
    code, n = re.subn(r"\(back\.over\s*&&\s*\(screen_set_window_property_iv\(back\.win, SCREEN_PROPERTY_TRANSPARENCY, &transparency\) != 0\s*\|\|"
                      r"\s*screen_set_window_property_iv\(back\.win, SCREEN_PROPERTY_ZORDER, &z\) != 0\)\)", "0", code)
    assert n == 1 and "back.over = scene == CL_SCENE_GPU;" in code
    for kind in ("window", "pixmap"):
        props = sorted(re.findall(r"screen_set_%s_property_iv\([^,]+,\s*(\w+)" % kind, code))
        assert props == ["SCREEN_PROPERTY_BUFFER_SIZE", "SCREEN_PROPERTY_FORMAT", "SCREEN_PROPERTY_USAGE"], props
    words = " ".join(" ".join(dict(_sections((CLUSTER / "README.md").read_text(encoding="utf-8")))[
        "The QNX back end: qnx-cluster"]).split())
    assert "`qnx-cluster` sets no window size, position or z-order" in words


# ============================================================ the C build

CFLAGS = ("-std=c99", "-Wall", "-Wextra", "-ffp-contract=off")       # the design's
STRICT = ("-Werror", "-Wpedantic")
SAN = ("-O1", "-fsanitize=address,undefined", "-fno-sanitize-recover=all")

# The tests' qnx-cluster: cl_app_main behind a display written here, in place of qnx_cluster.c's Screen calls.
#   app run PORT PERIOD_MS DIR WxH MAX FAIL [qnx-cluster's arguments]
#       cl_app_main on 127.0.0.1:PORT with frames each PERIOD_MS; the display's own size is WxH (0x0: it cannot be
#       opened); each frame is written to DIR/frame-NNNNNN.ppm ("-": nowhere), up to MAX; the post of frame FAIL (from
#       0; -1: none) fails. Opening prints "driver: open ROUTE WxH" with the size asked (0x0: the display's own).
#       FAIL may begin with a letter: wN, the post of frame N prints "driver: post N waits" and waits for a signal,
#       then fails (as a post a stop cuts short); hN, it prints the same line and never returns (as a post no signal
#       ends); fN, at frame N the frame call writes the canvas and then fails (a buffer that cannot be drawn into). The
#       open, each frame and each post first check cl_app.h's signal mask (SIGUSR1 held, SIGTERM and SIGINT not) and
#       fail with a line when it is not that.
#   Environment hooks, read once (none set: none acts):
#       DRV_SLOW_SHOW=N:MS     the post of frame N prints "driver: post N slow" and takes MS ms (a late frame)
#       DRV_RAISE_IN_SHOW=SIG  the post of frame 0 raises TERM, INT or USR1 (a signal that lands inside a post)
#   With -DWRAPS and -Wl,--wrap=fopen,--wrap=fclose,--wrap=clock_gettime,--wrap=recvfrom (the wrapped build) each of these
#   can fail or raise a signal in the calls cl_app.c makes:
#       DRV_DUMP=PATH, DRV_RAISE_IN_DUMP=SIG   the dump's fopen of PATH prints whether the signal mask is cl_app.h's,
#                                              then, in the first dump only, raises TERM, INT or USR1 (a signal that
#                                              lands inside the dump)
#       DRV_DUMP=PATH, DRV_FCLOSE_FAIL_FILE=F  the dump's fclose closes PATH, then fails (EIO) while F exists
#       DRV_CLOCK_FAIL_FILE=PATH               CLOCK_MONOTONIC fails (EIO) while PATH exists
#       DRV_RECV_FAIL_FILE=PATH                recv() fails (EIO) while PATH exists
#   app drain
#       one socket on loopback and cl_app_drain on it, from stdin: "send HEX" sends a datagram to it, "stop V" sets
#       the stop flag, "drain" runs one pass and prints how many it read and the step's accepted count, "wait MS" waits.
#   app pattern W H STRIDE
#       cl_app_pattern on a canvas of W x H at STRIDE words a row, every word of its buffer SENTINEL first: prints
#       "R N", its return and how many words it changed.
DRIVER_C = r"""
#define _POSIX_C_SOURCE 200809L

#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/types.h>
#include <time.h>
#include <unistd.h>

#include "cl_app.h"
#include "cl_feed.h"
#include "cl_render.h"
#include "cl_step.h"

#define PAD 7
#define SENTINEL 0x5A5A5A5Au

static struct fake {
	/* 'x' the post fails, 'w' it waits for a signal first, 'h' it never returns, 'f' the frame call fails */
	int own_w, own_h, fail_how, raise_sig;
	const char *dir;
	long max_frames, fail_at, shown, slow_at, slow_ms;
	cl_canvas c;
} fake;

static int sig_named(const char *s)
{
	if (s && strcmp(s, "TERM") == 0)
		return SIGTERM;
	if (s && strcmp(s, "INT") == 0)
		return SIGINT;
	if (s && strcmp(s, "USR1") == 0)
		return SIGUSR1;
	return 0;
}

static void nap(long ms)
{
	struct timespec t, left;

	t.tv_sec = ms / 1000;
	t.tv_nsec = (ms % 1000) * 1000000L;
	while (nanosleep(&t, &left) != 0 && errno == EINTR)
		t = left;
}

#ifdef WRAPS
FILE *__real_fopen(const char *path, const char *mode);
int __real_fclose(FILE *f);
int __real_clock_gettime(clockid_t id, struct timespec *ts);
ssize_t __real_recvfrom(int fd, void *buf, size_t len, int flags, struct sockaddr *from, socklen_t *flen);
FILE *__wrap_fopen(const char *path, const char *mode);
int __wrap_fclose(FILE *f);
int __wrap_clock_gettime(clockid_t id, struct timespec *ts);
ssize_t __wrap_recvfrom(int fd, void *buf, size_t len, int flags, struct sockaddr *from, socklen_t *flen);

static FILE *dump_file;	/* the dump's stream, from its fopen to its fclose */

/*
 * The dump's fopen: whether the mask is cl_app.h's (SIGUSR1 held, SIGTERM and SIGINT not), then, in the first dump
 * only, a signal raised; the stream is kept for the dump's fclose.
 */
FILE *__wrap_fopen(const char *path, const char *mode)
{
	const char *dump = getenv("DRV_DUMP");
	static int raised;

	if (dump && path && strcmp(path, dump) == 0) {
		sigset_t cur;
		int ok = sigprocmask(SIG_BLOCK, NULL, &cur) == 0 && sigismember(&cur, SIGUSR1) == 1 &&
			sigismember(&cur, SIGTERM) == 0 && sigismember(&cur, SIGINT) == 0;

		printf("driver: dump open, the signal mask is %scl_app.h's\n", ok ? "" : "NOT ");
		fflush(stdout);
		if (!raised && sig_named(getenv("DRV_RAISE_IN_DUMP"))) {
			raised = 1;
			raise(sig_named(getenv("DRV_RAISE_IN_DUMP")));
		}
		dump_file = __real_fopen(path, mode);
		return dump_file;
	}
	return __real_fopen(path, mode);
}

/* True while the file named by the environment variable exists. */
static int flagged(const char *name)
{
	const char *path = getenv(name);

	return path && access(path, F_OK) == 0;
}

/* The dump's fclose: the real one, then EIO while the file DRV_FCLOSE_FAIL_FILE names exists. Others: the real one. */
int __wrap_fclose(FILE *f)
{
	int r;

	if (!f || f != dump_file)
		return __real_fclose(f);
	dump_file = NULL;
	r = __real_fclose(f);
	if (flagged("DRV_FCLOSE_FAIL_FILE")) {
		errno = EIO;
		return EOF;
	}
	return r;
}

int __wrap_clock_gettime(clockid_t id, struct timespec *ts)
{
	if (id == CLOCK_MONOTONIC && flagged("DRV_CLOCK_FAIL_FILE")) {
		errno = EIO;
		return -1;
	}
	return __real_clock_gettime(id, ts);
}

ssize_t __wrap_recvfrom(int fd, void *buf, size_t len, int flags, struct sockaddr *from, socklen_t *flen)
{
	if (flagged("DRV_RECV_FAIL_FILE")) {
		errno = EIO;
		return -1;
	}
	return __real_recvfrom(fd, buf, len, flags, from, flen);
}
#endif

/* cl_app.h's mask for the open and every frame: SIGUSR1 held, SIGTERM and SIGINT not. 1, or 0 after a line. */
static int mask_ok(const char *where)
{
	sigset_t cur;
	int ok;

	ok = sigprocmask(SIG_BLOCK, NULL, &cur) == 0 && sigismember(&cur, SIGUSR1) == 1;
	ok = ok && sigismember(&cur, SIGTERM) == 0 && sigismember(&cur, SIGINT) == 0;
	if (!ok)
		fprintf(stderr, "driver: the signal mask is not cl_app.h's in %s\n", where);
	return ok;
}

/*
 * A post that waits: "driver: post N waits", then sigsuspend() in the mask the post was called with, once ('w') or for
 * ever ('h'). SIGTERM and SIGINT are blocked from before the line until the wait, so none that comes between is missed.
 */
static void fk_wait(struct fake *f)
{
	sigset_t stop, called;

	sigemptyset(&stop);
	sigaddset(&stop, SIGTERM);
	sigaddset(&stop, SIGINT);
	sigprocmask(SIG_BLOCK, &stop, &called);
	printf("driver: post %ld waits\n", f->shown);
	fflush(stdout);
	do
		sigsuspend(&called);
	while (f->fail_how == 'h');
	sigprocmask(SIG_SETMASK, &called, NULL);
}

static int fk_frame(void *impl, cl_canvas *c)
{
	struct fake *f = impl;
	int x, y;

	if (!mask_ok("frame"))
		return -1;
	*c = f->c;
	if (f->fail_how == 'f' && f->shown == f->fail_at) {
		for (y = 0; y < c->height; y++)
			for (x = 0; x < c->width; x++)
				c->pixels[(size_t)y * (size_t)c->stride + (size_t)x] = 0x11223344u;
		return -1;
	}
	return 0;
}

static int fk_show(void *impl)
{
	struct fake *f = impl;
	char path[4096];
	FILE *out;
	int x, y, r;

	if (!mask_ok("show"))
		return -1;
	for (y = 0; y < f->c.height; y++)
		for (x = f->c.width; x < f->c.stride; x++)
			if (f->c.pixels[(size_t)y * (size_t)f->c.stride + (size_t)x] != SENTINEL) {
				fprintf(stderr, "driver: a frame wrote the padding\n");
				return -1;
			}
	if (f->shown == f->slow_at) {
		printf("driver: post %ld slow\n", f->shown);
		fflush(stdout);
		nap(f->slow_ms);
	}
	if (f->shown == 0 && f->raise_sig)
		raise(f->raise_sig);
	if (f->fail_how != 'f' && f->shown == f->fail_at) {
		if (f->fail_how != 'x')
			fk_wait(f);
		return -1;
	}
	if (strcmp(f->dir, "-") != 0 && f->shown < f->max_frames) {
		if (snprintf(path, sizeof path, "%s/frame-%06ld.ppm", f->dir, f->shown) >= (int)sizeof path)
			return -1;
		out = fopen(path, "wb");
		if (!out)
			return -1;
		r = cl_ppm_write(out, &f->c);
		if (fclose(out) != 0 || r != 0)
			return -1;
	}
	f->shown++;
	return 0;
}

static int fk_open(cl_app_display *d, int route, int width, int height)
{
	struct fake *f = &fake;
	int w = width ? width : f->own_w, h = width ? height : f->own_h;
	const char *name = route == CL_APP_ROUTE_WINDOW ? "window" : route == CL_APP_ROUTE_PIXMAP ? "pixmap" : "unknown";
	size_t i, n;

	printf("driver: open %s %dx%d\n", name, width, height);
	fflush(stdout);
	if (!mask_ok("open"))
		return -1;
	if (w <= 0 || h <= 0) {
		fprintf(stderr, "qnx-cluster: the display cannot be opened\n");
		return -1;
	}
	n = (size_t)(w + PAD) * (size_t)h;
	f->c.pixels = malloc(n * sizeof *f->c.pixels);
	if (!f->c.pixels)
		return -1;
	for (i = 0; i < n; i++)
		f->c.pixels[i] = SENTINEL;
	f->c.width = w;
	f->c.height = h;
	f->c.stride = w + PAD;
	d->width = w;
	d->height = h;
	d->frame = fk_frame;
	d->show = fk_show;
	d->impl = f;
	return 0;
}

static int hexval(int c)
{
	if (c >= '0' && c <= '9')
		return c - '0';
	if (c >= 'a' && c <= 'f')
		return c - 'a' + 10;
	return -1;
}

static int drain_mode(void)
{
	static unsigned char buf[65536];
	char line[512];
	struct sockaddr_in sa;
	socklen_t len = sizeof sa;
	volatile sig_atomic_t stop = 0;
	uint64_t gap = 0;
	cl_step ctx;
	int rx, tx, fl, i, size = 1 << 20;

	rx = socket(AF_INET, SOCK_DGRAM, 0);
	tx = socket(AF_INET, SOCK_DGRAM, 0);
	memset(&sa, 0, sizeof sa);
	sa.sin_family = AF_INET;
	sa.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
	if (rx < 0 || tx < 0 || setsockopt(rx, SOL_SOCKET, SO_RCVBUF, &size, sizeof size) != 0)
		return 98;
	if (bind(rx, (struct sockaddr *)&sa, sizeof sa) != 0 || getsockname(rx, (struct sockaddr *)&sa, &len) != 0)
		return 98;
	fl = fcntl(rx, F_GETFL);
	if (fl < 0 || fcntl(rx, F_SETFL, fl | O_NONBLOCK) != 0)
		return 98;
	cl_step_init(&ctx);
	while (fgets(line, sizeof line, stdin)) {
		if (strncmp(line, "send ", 5) == 0) {
			unsigned char d[CL_FEED_BYTES];

			for (i = 0; i < CL_FEED_BYTES; i++) {
				int hi = hexval(line[5 + 2 * i]), lo = hexval(line[6 + 2 * i]);

				if (hi < 0 || lo < 0)
					return 97;
				d[i] = (unsigned char)(hi * 16 + lo);
			}
			if (sendto(tx, d, sizeof d, 0, (struct sockaddr *)&sa, sizeof sa) != (ssize_t)sizeof d)
				return 96;
			printf("sent\n");
		} else if (strncmp(line, "stop ", 5) == 0) {
			stop = line[5] == '1';
			printf("stop %d\n", (int)stop);
		} else if (strncmp(line, "wait ", 5) == 0) {
			struct timespec t;

			t.tv_sec = 0;
			t.tv_nsec = atol(line + 5) * 1000000L;
			nanosleep(&t, NULL);
			printf("waited\n");
		} else if (strcmp(line, "drain\n") == 0) {
			int n = cl_app_drain(rx, &ctx, &gap, buf, sizeof buf, 0, &stop, 0, NULL);

			printf("%d %llu\n", n, (unsigned long long)ctx.accepted);
		} else {
			return 95;
		}
		fflush(stdout);
	}
	return 0;
}

static int pattern_mode(int w, int h, int stride)
{
	size_t i, n = (size_t)(w + PAD) * (size_t)h, changed = 0;
	uint32_t *p = malloc(n * sizeof *p);
	cl_canvas c;
	int r;

	if (w <= 0 || h <= 0 || !p)
		return 98;
	for (i = 0; i < n; i++)
		p[i] = SENTINEL;
	c.pixels = p;
	c.width = w;
	c.height = h;
	c.stride = stride;
	r = cl_app_pattern(&c);
	for (i = 0; i < n; i++)
		changed += p[i] != SENTINEL;
	printf("%d %lu\n", r, (unsigned long)changed);
	free(p);
	return 0;
}

int main(int argc, char **argv)
{
	static char name[] = "qnx-cluster";
	cl_app_platform p;
	char *args[64];
	int i, n;

	if (argc == 2 && strcmp(argv[1], "drain") == 0)
		return drain_mode();
	if (argc == 5 && strcmp(argv[1], "pattern") == 0)
		return pattern_mode(atoi(argv[2]), atoi(argv[3]), atoi(argv[4]));
	if (argc < 8 || argc > 60 || strcmp(argv[1], "run") != 0)
		return 99;
	memset(&p, 0, sizeof p);
	p.open = fk_open;
	p.addr = INADDR_LOOPBACK;
	p.port = (uint16_t)atoi(argv[2]);
	p.period_ms = atoi(argv[3]);
	fake.dir = argv[4];
	if (sscanf(argv[5], "%dx%d", &fake.own_w, &fake.own_h) != 2)
		return 99;
	fake.max_frames = atol(argv[6]);
	fake.fail_how = argv[7][0] == 'w' || argv[7][0] == 'h' || argv[7][0] == 'f' ? argv[7][0] : 'x';
	fake.fail_at = atol(argv[7] + (fake.fail_how != 'x'));
	fake.slow_at = -1;
	if (getenv("DRV_SLOW_SHOW") && sscanf(getenv("DRV_SLOW_SHOW"), "%ld:%ld", &fake.slow_at, &fake.slow_ms) != 2)
		return 99;
	fake.raise_sig = sig_named(getenv("DRV_RAISE_IN_SHOW"));
	args[0] = name;
	for (n = 1, i = 8; i < argc; i++, n++)
		args[n] = argv[i];
	args[n] = NULL;
	return cl_app_main(n, args, &p);
}
"""


def _missing(what):
    """An input is not there: skip, or fail under SDV_REQUIRE_GEN=1 (read strictly: 1, or off)."""
    value = os.environ.get(REQUIRE_ENV)
    if value == "1":
        pytest.fail("%s=1 and an input of the cluster's QNX back end tests is missing: %s" % (REQUIRE_ENV, what),
                    pytrace=False)
    if value not in (None, "", "0"):
        pytest.fail("%s is %r: it is 1, or unset (a mistyped switch must not read as off)" % (REQUIRE_ENV, value),
                    pytrace=False)
    pytest.skip(what)


def _gcc():
    gcc = shutil.which("gcc")
    if gcc is None or not sys.platform.startswith("linux"):
        _missing("needs gcc on Linux: runs in WSL and in CI's tooling job")
    return gcc


def _make():
    make = shutil.which("make")
    if make is None or not sys.platform.startswith("linux"):
        _missing("needs make on Linux: runs in WSL and in CI's tooling job")
    return make


def _compile(args):
    return subprocess.run(args, capture_output=True, text=True, timeout=300)


def _sanitizers_run(gcc, d):
    """Whether gcc here links a program under SAN and it runs clean: the runtimes are not on every machine."""
    src, exe = d / "san-probe.c", d / "san-probe"
    src.write_text("#include <stdlib.h>\n\nint main(void)\n{\n\tchar *p = malloc(4);\n\n\tif (!p)\n\t\treturn 1;\n"
                   "\tp[0] = 0;\n\tfree(p);\n\treturn 0;\n}\n", encoding="ascii")
    if _compile([gcc, *CFLAGS, *SAN, "-o", str(exe), str(src)]).returncode != 0:
        return False
    r = subprocess.run([str(exe)], capture_output=True, text=True, timeout=60)
    return r.returncode == 0 and not r.stderr


def build_app(gcc, d, *opts):
    src = d / "app-driver.c"
    src.write_text(DRIVER_C, encoding="ascii")
    out = d / "qnx-cluster-test"
    r = _compile([gcc, *CFLAGS, *STRICT, *opts, "-I", str(CLUSTER), "-o", str(out), str(src), str(CLUSTER / "cl_app.c"),
                  str(CLUSTER / "cl_step.c"), str(CLUSTER / "cl_feed.c"), str(CLUSTER / "cl_render.c"),
                  str(CLUSTER / "cl_link.c"), str(CLUSTER / "cl_layer.c"), "-lm", "-lrt"])
    assert r.returncode == 0 and not r.stderr, r.stderr
    return str(out)


@pytest.fixture(scope="module", params=["-O2", "san"])
def app(request, tmp_path_factory):
    gcc = _gcc()
    d = tmp_path_factory.mktemp("clapp-" + request.param.lstrip("-"))
    if request.param == "san":
        if not _sanitizers_run(gcc, d):
            pytest.skip("gcc here does not link and run -fsanitize=address,undefined")
        return build_app(gcc, d, *SAN)
    return build_app(gcc, d, request.param)


@pytest.fixture(scope="module")
def app_o2(tmp_path_factory):
    """The -O2 build alone, for the tests that run it live over UDP and by signals."""
    if not sys.platform.startswith("linux"):
        _missing("the socket and signal tests need Linux")
    return build_app(_gcc(), tmp_path_factory.mktemp("clapp-live"), "-O2")


@pytest.fixture(scope="module")
def app_wrap(tmp_path_factory):
    """The -O2 build with link-time wraps of fopen, fclose, clock_gettime and recv (the driver's DRV_* hooks), for the
    signal that lands inside the dump, the dump's close that fails, and the clock and the socket that fail."""
    if not sys.platform.startswith("linux"):
        _missing("the socket and signal tests need Linux")
    return build_app(_gcc(), tmp_path_factory.mktemp("clapp-wrap"), "-O2", "-DWRAPS",
                     "-Wl,--wrap=fopen,--wrap=fclose,--wrap=clock_gettime,--wrap=recvfrom")


def free_port():
    """An ephemeral UDP port on loopback, chosen here; never the feed's 7190."""
    while True:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        if port != FEED_PORT:
            return port


def one_shot(exe, *args, own="320x120", env=None):
    """cl_app_main once, to its end: (exit status, stdout, stderr)."""
    r = subprocess.run([exe, "run", "0", str(PERIOD_MS), "-", own, "0", "-1", *map(str, args)], capture_output=True,
                       timeout=300, env=dict(os.environ, **env) if env else None)
    return r.returncode, r.stdout.decode("ascii"), r.stderr.decode("ascii")


class App:
    """The tests' qnx-cluster in the cluster or the pattern mode, on 127.0.0.1 and a port of its own, until stop()."""

    def __init__(self, exe, *args, own="320x120", period=PERIOD_MS, frames=None, max_frames=200, fail_at=-1,
                 port=None, ready=True, env=None):
        self.port = port if port is not None else free_port()
        # unbuffered, so select() sees every line still to be read: a buffered readline can take two at once
        self.p = subprocess.Popen([exe, "run", str(self.port), str(period), str(frames or "-"), own, str(max_frames),
                                   str(fail_at), *map(str, args)], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  bufsize=0, env=dict(os.environ, **env) if env else None)
        self.lines = []
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        if ready:
            self.expect("qnx-cluster: ready")

    def expect(self, text, timeout=60, keep=None):
        """Read stdout until a line equals text; with keep, a datagram from keep() each 50 ms meanwhile, so the state
        stays fresh however this machine is loaded."""
        assert self.p.stdout is not None
        deadline = time.monotonic() + timeout
        while True:
            left = max(0.0, deadline - time.monotonic())
            ready, _w, _x = select.select([self.p.stdout], [], [], min(left, 0.05) if keep is not None else left)
            if not ready and keep is not None and left > 0:
                self.send(keep())
                continue
            line = self.p.stdout.readline() if ready else b""
            if not line:
                self.kill()
                pytest.fail("no line %r: %r" % (text, self.lines))
            self.lines.append(line.decode("ascii").rstrip("\n"))
            if self.lines[-1] == text:
                return

    def send(self, buf):
        self.sock.sendto(buf, ("127.0.0.1", self.port))

    def bring_up(self, *seqs, **slots):
        """Datagrams far enough apart for the cluster to take the run; all but the first are shown."""
        for k, seq in enumerate(seqs):
            time.sleep(0.12 if k else 0)
            self.send(dg(seq=seq, **slots))

    def send_signal(self, sig):
        self.p.send_signal(sig)

    def stop(self, keep=None, sig=signal.SIGTERM):
        """SIGTERM (or sig), and with keep a datagram from keep() each 50 ms until the program has exited."""
        self.p.send_signal(sig)
        deadline = time.monotonic() + 60
        while keep is not None and self.p.poll() is None and time.monotonic() < deadline:
            self.send(keep())
            time.sleep(0.05)
        self.sock.close()
        out, err = self.p.communicate(timeout=60)
        self.lines += out.decode("ascii").split("\n")[:-1]
        return self.p.returncode, err.decode("ascii")

    def kill(self):
        if self.p.poll() is None:
            self.p.kill()
            self.p.communicate(timeout=30)


def counts(lines):
    found = [m for m in (re.match(r"qnx-cluster: accepted (\d+) restarts (\d+) dropped (.*)$", ln) for ln in lines) if m]
    assert len(found) == 1, lines
    m = found[0]
    pairs = m.group(3).split()
    return int(m.group(1)), int(m.group(2)), dict(zip(pairs[::2], (int(x) for x in pairs[1::2])))


def frames_of(d):
    names = sorted(p.name for p in d.iterdir())
    assert names == ["frame-%06d.ppm" % i for i in range(len(names))], names
    return [(d / n).read_bytes() for n in names]


def _wait_for(done, what, a, within=30):
    """Poll done() each 20 ms until it is true; fail after within seconds, or as soon as the run has ended."""
    deadline = time.monotonic() + within
    while not done():
        assert a.p.poll() is None, "the run ended before %s" % what
        assert time.monotonic() < deadline, "no %s within %d s" % (what, within)
        time.sleep(0.02)


# ============================================================ --render-state, the one shot

@pytest.mark.parametrize("name,slots", DUMP_GOLDENS, ids=[g[0] for g in DUMP_GOLDENS])
def test_render_state_dumps_each_golden_at_320x120_and_by_default_at_1920x1080(app, tmp_path, name, slots):
    f = tmp_path / "state.bin"
    f.write_bytes(dg(seq=1, **slots))
    small = tmp_path / "small.ppm"
    rc, out, err = one_shot(app, "--render-state", f, "--dump", small, "--size", "320x120")
    assert (rc, out, err) == (0, "", ""), err
    assert small.read_bytes() == golden(name), name
    full = tmp_path / "full.ppm"
    rc, out, err = one_shot(app, "--dump", full, "--render-state", f)
    assert (rc, out, err) == (0, "", ""), err
    data = full.read_bytes()
    assert data.startswith(b"P6\n1920 1080\n255\n")
    assert hashlib.sha256(data).hexdigest() == manifest()[name], name


def test_render_state_draws_a_datagram_over_the_backstop_as_the_frozen_golden_at_any_size_in_bounds(app, tmp_path):
    f = tmp_path / "s.bin"
    f.write_bytes(dg(seq=9, age_ms=501, **HAZARD))
    out = tmp_path / "o.ppm"
    assert one_shot(app, "--render-state", f, "--dump", out, "--size", "320x120")[0] == 0
    assert out.read_bytes() == golden("frozen")
    for size in ("321x121", "640x120", "16384x120"):
        assert one_shot(app, "--size", size, "--render-state", f, "--dump", out)[0] == 0, size
        assert out.read_bytes().startswith(("P6\n%s\n255\n" % size.replace("x", " ")).encode()), size


def _refused(exe, tmp_path, *args):
    out = tmp_path / "never.ppm"
    rc, so, se = one_shot(exe, *[out if a == "OUT" else a for a in args])
    assert rc == 2 and so == "" and se.startswith("qnx-cluster: "), (args, rc, so, se)
    assert not out.exists(), args
    return se


@pytest.mark.parametrize("size", ["319x120", "320x119", "16385x120", "320x16385", "0x0", "x120", "320x", "320",
                                  "320x120x1", "+320x120", "-320x120", "320 x120", "99999999999x120", "320X120",
                                  "32a0x120", "0000000000000000320x120", ""])
def test_render_state_refuses_a_size_out_of_bounds_or_malformed_and_draws_nothing(app, tmp_path, size):
    f = tmp_path / "s.bin"
    f.write_bytes(dg(**MOVING))
    err = _refused(app, tmp_path, "--render-state", f, "--dump", "OUT", "--size", size)
    assert "--size" in err and (not size or size not in err.replace("--size", "")), err


def test_render_state_refuses_a_file_that_is_not_one_accepted_datagram_and_names_the_rule(app, tmp_path):
    for name, data in (("short", dg()[:47]), ("long", dg() + b"\x00"), ("empty", b""),
                       ("magic", b"QCF2" + dg()[4:]), ("seq0", bytes(bytearray(dg())[:8]) + bytes(8) + dg()[16:])):
        f = tmp_path / ("s-%s.bin" % name)
        f.write_bytes(data)
        err = _refused(app, tmp_path, "--render-state", f, "--dump", "OUT")
        if name in ("magic", "seq0"):
            assert ("dropped (%s)" % ("magic" if name == "magic" else "seq-zero")) in err, err
    err = _refused(app, tmp_path, "--render-state", tmp_path / "no-such-file", "--dump", "OUT")
    assert "no-such-file" not in err


@pytest.mark.parametrize("args", [
    ("--render-state",), ("--render-state", "S"), ("--render-state", "S", "--dump"),
    ("--render-state", "S", "--dump", "OUT", "--render-state", "S"), ("--render-state", "S", "--dump", "OUT", "x"),
    ("--render-state", "S", "--dump", "OUT", "--size", "320x120", "--size", "320x120"),
    ("--render-state", "S", "--dump", "OUT", "--pattern"), ("--render-state", "S", "--dump", "OUT", "--swap-rb"),
    ("--render-state", "S", "--dump", "OUT", "--route", "window"), ("--render-state=S", "--dump", "OUT"),
    ("--render", "S", "--dump", "OUT"), ("-h",), ("--help",), ("--listen", "127.0.0.1"), ("--port", "1"),
    ("--route",), ("--route", "screen"), ("--route", "Window"), ("--route", ""), ("--route", "window", "--route", "pixmap"),
    ("--pattern", "--pattern"), ("--swap-rb", "--swap-rb"), ("--pattern", "--dump", "OUT"), ("--dump",),
    ("--dump", "OUT", "--dump", "OUT"), ("--size", "319x120"), ("--pattern", "--size", "320x16385"), ("x",), ("--",),
    ("--dump", "OUT", "--render-state", "S", "--dump", "OUT"), ("--pattern", "extra-word")])
def test_qnx_cluster_refuses_a_command_line_that_is_not_one_of_its_modes_and_opens_nothing(app, tmp_path, args):
    s = tmp_path / "s.bin"
    s.write_bytes(dg(**MOVING))
    err = _refused(app, tmp_path, *[s if a == "S" else a for a in args])
    for a in args:
        if a not in ("S", "OUT") and not a.startswith("-") and len(a) >= 3:
            assert a not in err.replace("window|pixmap", ""), (a, err)


def test_render_state_exits_1_when_the_dump_cannot_be_written(app, tmp_path):
    f = tmp_path / "s.bin"
    f.write_bytes(dg(**MOVING))
    if os.path.exists("/dev/full"):
        rc, out, err = one_shot(app, "--render-state", f, "--dump", "/dev/full", "--size", "320x120")
        assert rc == 1 and out == "" and err.startswith("qnx-cluster: "), err
    rc, out, err = one_shot(app, "--render-state", f, "--dump", tmp_path / "no-dir" / "o.ppm")
    assert rc == 1 and out == "" and "no-dir" not in err


# ============================================================ --pattern

def test_the_reference_pattern_has_its_border_its_corner_square_and_its_bars_where_cl_app_h_says():
    w, h, px = ppm_pixels(pattern_ppm(*SMALL))
    t = min(w, h) // PATTERN_EDGE

    def at(x, y):
        return px[3 * (y * w + x):3 * (y * w + x) + 3]
    for x, y in ((0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1), (w // 2, 0), (w // 2, h - 1), (0, h // 2),
                 (w - 1, h // 2), (t, t), (4 * t - 1, 4 * t - 1)):
        assert at(x, y) == b"\xff\xff\xff", (x, y)
    assert at(4 * t, 4 * t) == at(w // 6, h // 2) == b"\xff\x00\x00"
    assert at(w // 2, h // 2) == b"\x00\xff\x00" and at(5 * w // 6, h // 2) == b"\x00\x00\xff"
    assert at(w - t - 1, h // 2) == b"\x00\x00\xff" and at(w - t, h // 2) == b"\xff\xff\xff"
    assert set(px) <= {0, 255}, "every channel 0 or 255: no printable byte, no UTF-8 lead byte"
    assert pattern_ppm(*SMALL, swap=True) == swapped(pattern_ppm(*SMALL))


@pytest.mark.parametrize("args,own,size", [
    (("--pattern", "--size", "320x120"), "1920x1080", SMALL),
    (("--size", "641x357", "--pattern"), "320x120", (641, 357)),
    (("--pattern",), "400x150", (400, 150)),
    (("--pattern", "--route", "pixmap"), "333x777", (333, 777)),
    (("--pattern", "--size", "16384x120"), "320x120", (16384, 120)),
    (("--pattern", "--size", "320x16384"), "320x120", (320, 16384))],
    ids=["small", "odd", "own", "pixmap-tall", "widest", "tallest"])
def test_pattern_draws_the_test_pattern_every_frame_at_the_buffers_size(app, tmp_path, args, own, size):
    frames = tmp_path / "frames"
    frames.mkdir()
    a = App(app, *args, own=own, period=20, frames=frames, max_frames=4)
    try:
        _wait_for(lambda: (frames / "frame-000001.ppm").exists(), "second frame", a)
        rc, err = a.stop()
    finally:
        a.kill()
    assert rc == 0 and err == "", err
    route = "pixmap" if "pixmap" in args else "window"
    asked = "%dx%d" % size if "--size" in args else "0x0"
    assert a.lines[0] == "driver: open %s %s" % (route, asked) and a.lines[1] == "qnx-cluster: ready", a.lines
    assert not any(ln.startswith("qnx-cluster: accepted") for ln in a.lines), "the pattern takes no datagram"
    pix = frames_of(frames)
    assert len(pix) >= 2 and set(pix) == {pattern_ppm(*size)}


def test_the_pattern_refuses_a_canvas_whose_stride_is_under_its_width_and_writes_nothing(app):
    """cl_app_pattern on a buffer of sentinel words: at a stride one under the width it returns -1 and every word is as
    it was; at the width itself it draws, and the words it changes are width x height."""
    w, h = SMALL
    for stride, want in ((w - 1, "-1 0"), (w, "0 %d" % (w * h))):
        r = subprocess.run([app, "pattern", str(w), str(h), str(stride)], capture_output=True, text=True, timeout=60)
        assert (r.returncode, r.stdout, r.stderr) == (0, want + "\n", ""), (stride, r.returncode, r.stdout, r.stderr)


def test_pattern_with_swap_rb_exchanges_red_and_blue_in_every_frame(app, tmp_path):
    frames = tmp_path / "frames"
    frames.mkdir()
    a = App(app, "--pattern", "--swap-rb", "--size", "320x120", period=20, frames=frames, max_frames=3)
    try:
        time.sleep(0.3)
        rc, err = a.stop(sig=signal.SIGINT)
    finally:
        a.kill()
    assert rc == 0 and err == ""
    pix = frames_of(frames)
    assert pix and set(pix) == {pattern_ppm(*SMALL, swap=True)}


def test_pattern_ignores_sigusr1_and_ends_at_sigterm(app_o2, tmp_path):
    a = App(app_o2, "--pattern", "--size", "320x120", period=20)
    try:
        a.send_signal(signal.SIGUSR1)
        time.sleep(0.4)
        assert a.p.poll() is None, "SIGUSR1 ended the pattern"
        rc, err = a.stop()
    finally:
        a.kill()
    assert rc == 0 and err == ""
    assert not [ln for ln in a.lines if "dump" in ln], a.lines


# ============================================================ the cluster: UDP, frames, the SIGUSR1 dump

def _keep(slots):
    seq = [1000]

    def keep():
        seq[0] += 1
        return dg(seq=seq[0], **slots)
    return keep


def test_the_cluster_s_first_frame_is_no_data_and_a_datagram_draws_its_golden(app_o2, tmp_path):
    frames = tmp_path / "frames"
    frames.mkdir()
    a = App(app_o2, "--size", "320x120", period=50, frames=frames, max_frames=100)
    try:
        time.sleep(0.3)
        for seq in range(1, 6):
            a.send(dg(seq=seq, **MOVING))
            time.sleep(0.1)
        rc, err = a.stop(keep=_keep(MOVING))
    finally:
        a.kill()
    assert rc == 0 and err == "", err
    assert a.lines[:2] == ["driver: open window 320x120", "qnx-cluster: ready"], a.lines
    pix = frames_of(frames)
    assert pix[0] == golden("no-data") and golden("moving-d") in pix
    acc, rs, dr = counts(a.lines)
    assert acc >= 4 and rs == 0 and sum(dr.values()) == 0


def test_sigusr1_dumps_a_fresh_state_with_the_needle_settled_and_the_blink_lit(app_o2, tmp_path):
    out = tmp_path / "d.ppm"
    a = App(app_o2, "--size", "320x120", "--dump", out, period=50)
    keep = _keep(HAZARD)
    try:
        for _ in range(4):
            a.send(keep())
            time.sleep(0.05)
        a.send_signal(signal.SIGUSR1)
        a.expect("qnx-cluster: dump written", keep=keep)
        rc, err = a.stop(keep=keep)
    finally:
        a.kill()
    assert rc == 0 and err == "", err
    assert out.read_bytes() == golden("hazard-lit")


def test_sigusr1_dumps_the_state_as_it_then_is_after_its_own_cl_tick(app_o2, tmp_path):
    """The dump is the state after a cl_tick at the dump's time, never old values redrawn as fresh (the dump, as
    cluster-sim's live dump reads it). Frames a minute apart, so no frame's tick ages the state between the datagram and
    the dump."""
    frames, out = tmp_path / "frames", tmp_path / "d.ppm"
    frames.mkdir()
    a = App(app_o2, "--size", "320x120", "--dump", out, period=60000, frames=frames)
    try:
        time.sleep(0.2)
        a.bring_up(1, 2, **MOVING)
        time.sleep(2 * STALE_MS / 1000 + 0.5)
        a.send_signal(signal.SIGUSR1)
        a.expect("qnx-cluster: dump written")
        rc, err = a.stop()
    finally:
        a.kill()
    assert rc == 0 and err == ""
    assert frames_of(frames) == [golden("no-data")], "one frame only, before the datagram"
    assert out.read_bytes() == golden("no-data"), "over STALE_MS since the datagram: NO DATA at the dump's own tick"
    assert counts(a.lines)[0] == 1


def test_sigusr1_without_dump_or_with_a_dump_that_cannot_be_written_says_so_and_the_cluster_draws_on(app_o2, tmp_path):
    for args, says in (((), "qnx-cluster: SIGUSR1: no --dump was given\n"),
                       (("--dump", tmp_path / "no-dir" / "d.ppm"), "qnx-cluster: --dump: the dump cannot be written\n")):
        frames = tmp_path / ("frames-%d" % len(args))
        frames.mkdir()
        a = App(app_o2, "--size", "320x120", *args, period=20, frames=frames, max_frames=1000)
        try:
            a.send(dg(seq=1, **MOVING))
            time.sleep(0.2)
            a.send_signal(signal.SIGUSR1)
            time.sleep(0.2)
            before = len(list(frames.iterdir()))
            time.sleep(0.4)
            assert a.p.poll() is None and len(list(frames.iterdir())) > before, "the cluster draws on"
            rc, err = a.stop()
        finally:
            a.kill()
        assert rc == 0 and err == says, err
        assert "qnx-cluster: dump written" not in a.lines


def test_a_burst_of_sigusr1_while_frames_are_drawn_writes_dumps_and_the_cluster_draws_on(app_o2, tmp_path):
    out = tmp_path / "d.ppm"
    a = App(app_o2, "--size", "320x120", "--dump", out, period=1)
    keep = _keep(MOVING)
    try:
        for _ in range(20):
            a.send(keep())
            a.send_signal(signal.SIGUSR1)
            time.sleep(0.01)
        a.expect("qnx-cluster: dump written", keep=keep)
        time.sleep(0.2)
        assert a.p.poll() is None, "the cluster draws on"
        rc, err = a.stop(keep=keep)
    finally:
        a.kill()
    assert rc == 0 and err == "", err
    assert out.read_bytes() == golden("moving-d")


def test_swap_rb_exchanges_red_and_blue_in_the_frames_and_never_in_the_dump(app_o2, tmp_path):
    frames, out = tmp_path / "frames", tmp_path / "d.ppm"
    frames.mkdir()
    a = App(app_o2, "--swap-rb", "--size", "320x120", "--dump", out, period=50, frames=frames)
    keep = _keep(MOVING)
    try:
        time.sleep(0.2)
        for _ in range(4):
            a.send(keep())
            time.sleep(0.05)
        a.send_signal(signal.SIGUSR1)
        a.expect("qnx-cluster: dump written", keep=keep)
        rc, err = a.stop(keep=keep)
    finally:
        a.kill()
    assert rc == 0 and err == ""
    pix = frames_of(frames)
    assert pix[0] == swapped(golden("no-data")) and swapped(golden("moving-d")) in pix
    assert golden("moving-d") not in pix
    assert out.read_bytes() == golden("moving-d"), "the dump is the renderer's own canvas, never the display's buffer"


def test_the_cluster_counts_each_drop_on_its_counts_line_and_draws_no_counter(app_o2, tmp_path):
    good = dg(seq=7, **MOVING)
    haz = dg(seq=7, hazard=1)

    def patch(buf, at, value):
        b = bytearray(buf)
        b[at] = value
        return bytes(b)
    seq0 = bytearray(good)
    seq0[8:16] = bytes(8)
    bad = {1: [good[:47], good + b"\x00", b""], 2: [b"QCF2" + good[4:]], 3: [patch(good, 4, 2)],
           4: [patch(good, 5, good[5] | 0x40)], 5: [patch(good, 47, 1)], 6: [patch(haz, 40, 1)], 7: [patch(haz, 6, 5)],
           8: [cf.pack_bits(7, 0, v_bits=0x7F800000)], 9: [patch(haz, 41, 2)], 10: [bytes(seq0)]}
    a = App(app_o2, "--size", "320x120", period=50)
    want = {DROP_NAMES[c]: 0 for c in range(1, DROPS)}
    try:
        a.bring_up(9, 10, **MOVING)
        for code, bufs in bad.items():
            for buf in bufs:
                assert cf.drop_reasons(buf)[:1] == [DROP_NAMES[code]], code
                a.send(buf)
                want[DROP_NAMES[code]] += 1
        a.send(dg(seq=10, **MOVING))
        want["order"] += 1
        time.sleep(0.5)
        rc, err = a.stop()
    finally:
        a.kill()
    assert rc == 0 and err == ""
    acc, rs, dr = counts(a.lines)
    assert acc == 1 and rs == 0 and dr == want, a.lines
    assert list(dr) == [DROP_NAMES[c] for c in range(1, DROPS)], "in cl_feed.h's order, then order"


def test_a_sigint_ends_the_cluster_with_one_counts_line_and_exit_0(app_o2):
    a = App(app_o2, "--route", "pixmap", "--size", "320x120", period=50)
    try:
        a.bring_up(1, 2, **MOVING)
        time.sleep(0.2)
        rc, err = a.stop(sig=signal.SIGINT)
    finally:
        a.kill()
    assert rc == 0 and err == ""
    assert a.lines[0] == "driver: open pixmap 320x120" and counts(a.lines)[0] == 1


# ============================================================ the stop against a post that waits

@pytest.mark.parametrize("mode,stop", [("cluster", signal.SIGTERM), ("pattern", signal.SIGINT)],
                         ids=["cluster-sigterm", "pattern-sigint"])
def test_a_stop_while_a_post_waits_ends_either_mode_with_exit_0_and_sigusr1_never_ends_the_wait(app_o2, tmp_path, mode,
                                                                                               stop):
    """A post that waits, as a Screen post may for a window the display never shows, is ended by SIGTERM or SIGINT,
    which are never held: the frame fails with its line, and the run ends as the stop does, with exit 0. SIGUSR1, held
    while a frame is made, never ends the wait, and once the stop has come no dump is written."""
    out = tmp_path / "d.ppm"
    args = ("--size", "320x120", "--dump", out) if mode == "cluster" else ("--pattern", "--size", "320x120")
    a = App(app_o2, *args, period=20, fail_at="w2")
    try:
        a.expect("driver: post 2 waits")
        a.send_signal(signal.SIGUSR1)
        time.sleep(0.3)
        assert a.p.poll() is None, "SIGUSR1 ended a post that waits"
        a.send_signal(stop)
        rest, err = a.p.communicate(timeout=20)
    finally:
        a.kill()
        a.sock.close()
    lines = a.lines + rest.decode("ascii").split("\n")[:-1]
    assert a.p.returncode == 0, (a.p.returncode, err)
    assert err.decode("ascii") == "qnx-cluster: a frame cannot be posted\n", err
    assert "qnx-cluster: dump written" not in lines and not out.exists()
    if mode == "cluster":
        assert counts(lines)[0] == 0
    else:
        assert not [ln for ln in lines if ln.startswith("qnx-cluster: accepted")], lines


@pytest.mark.parametrize("mode,first,second", [("cluster", signal.SIGTERM, signal.SIGINT),
                                               ("pattern", signal.SIGINT, signal.SIGTERM),
                                               ("cluster", signal.SIGTERM, signal.SIGTERM)],
                         ids=["cluster-term-int", "pattern-int-term", "cluster-term-term"])
def test_a_post_that_never_returns_is_ended_by_a_second_sigterm_or_sigint(app_o2, mode, first, second):
    """Should a Screen call not return even after the stop, the first SIGTERM or SIGINT has put back both signals'
    default action, so a second one, of either, ends the process at once by it, with no counts line and no SIGKILL."""
    args = ("--size", "320x120") if mode == "cluster" else ("--pattern", "--size", "320x120")
    a = App(app_o2, *args, period=20, fail_at="h2")
    try:
        a.expect("driver: post 2 waits")
        a.send_signal(first)
        time.sleep(0.5)
        assert a.p.poll() is None, "the post never returns, so the first stop cannot end the run"
        a.send_signal(second)
        rest, err = a.p.communicate(timeout=20)
    finally:
        a.kill()
        a.sock.close()
    assert a.p.returncode == -second, a.p.returncode
    assert err == b"" and b"qnx-cluster: accepted" not in rest, (err, rest)


def _ends(a, within=10):
    """The run's end within a few seconds: (stdout lines read so far and after, stderr). A run that does not end in
    time fails the test, and the finally clause of the caller kills it."""
    try:
        rest, err = a.p.communicate(timeout=within)
    except subprocess.TimeoutExpired:
        pytest.fail("the run did not end within %d s: %r" % (within, a.lines), pytrace=False)
    return a.lines + rest.decode("ascii").split("\n")[:-1], err.decode("ascii")


def test_the_live_frames_blink_the_telltale_on_the_clock_and_go_to_no_data_when_the_feed_falls_silent(app_o2, tmp_path):
    """Each frame is drawn at its own time (the telltale blinks on the Pi's clock, so a hazard state shows both
    its phases) and after the tick of its time (a feed that stops is NO DATA after STALE_MS): hazard datagrams for
    about 1.6 s, then silence until a frame is NO DATA (waited for, with a deadline), and the last frame is NO DATA."""
    frames = tmp_path / "frames"
    frames.mkdir()
    a = App(app_o2, "--size", "320x120", period=20, frames=frames, max_frames=100000)
    keep = _keep(HAZARD)
    no_data = golden("no-data")
    try:
        end = time.monotonic() + 1.6
        while time.monotonic() < end:
            a.send(keep())
            time.sleep(0.05)
        _wait_for(lambda: any((frames / n).read_bytes() == no_data for n in sorted(os.listdir(frames))[-2:]),
                  "NO DATA frame after the feed fell silent", a)
        rc, err = a.stop()
    finally:
        a.kill()
    assert rc == 0 and err == "", err
    pix = frames_of(frames)
    assert golden("hazard-lit") in pix and golden("hazard-dark") in pix, "both phases of the blink"
    assert pix[-1] == no_data, "the feed fell silent: NO DATA"


def test_after_a_late_frame_the_next_frames_come_a_period_apart_not_in_a_burst_of_the_frames_it_missed(app_o2, tmp_path):
    """Frame 1's post takes a second at a 20 ms period. The frames after it are not the burst of the fifty or so
    frames the slow post missed, drawn back to back: of frames 2 to 22, those written within 100 ms of frame 2 (five
    periods) are at most ten. That bound is all this holds; when exactly each frame after the late one comes is not
    timed here. Read from the frames' own write times, so a loaded machine can slow the frames down but not crowd them
    together."""
    frames = tmp_path / "frames"
    frames.mkdir()
    a = App(app_o2, "--size", "320x120", period=20, frames=frames, max_frames=100000, env={"DRV_SLOW_SHOW": "1:1000"})
    try:
        a.expect("driver: post 1 slow")
        _wait_for(lambda: (frames / "frame-000022.ppm").exists(), "frame 22", a)
        rc, err = a.stop()
    finally:
        a.kill()
    assert rc == 0 and err == "", err
    t = [(frames / ("frame-%06d.ppm" % i)).stat().st_mtime_ns for i in range(2, 23)]
    near = [x for x in t if x < t[0] + 100 * 1000000]
    assert len(near) <= 10, (len(near), [(x - t[0]) // 1000000 for x in t])


@pytest.mark.parametrize("args,counts", [(("--size", "320x120"), 1), (("--pattern", "--size", "320x120"), 0)],
                         ids=["cluster", "pattern"])
def test_a_frame_that_cannot_be_drawn_exits_1_posts_nothing_and_leaves_no_frame_after_it(app_o2, tmp_path, args, counts):
    """A buffer the back end refuses (frame() fails) is never drawn into or posted, even if the canvas it was left
    holds a drawing: the run ends with exit 1 and its line, the counts line in the cluster mode only."""
    frames = tmp_path / "frames"
    frames.mkdir()
    a = App(app_o2, *args, period=20, frames=frames, fail_at="f2")
    try:
        lines, err = _ends(a, 60)
    finally:
        a.kill()
        a.sock.close()
    assert a.p.returncode == 1 and err == "qnx-cluster: a frame cannot be drawn\n", (a.p.returncode, err)
    assert len([ln for ln in lines if ln.startswith("qnx-cluster: accepted")]) == counts
    assert sorted(p.name for p in frames.iterdir()) == ["frame-000000.ppm", "frame-000001.ppm"], "none at or after 2"


@pytest.mark.parametrize("mode,sig", [("cluster", "TERM"), ("pattern", "INT"), ("cluster", "USR1")],
                         ids=["cluster-sigterm", "pattern-sigint", "cluster-sigusr1"])
def test_a_signal_that_lands_inside_a_post_is_acted_on_as_the_post_ends_not_a_frame_period_later(app_o2, tmp_path, mode,
                                                                                                  sig):
    """With frames a minute apart, a SIGTERM or SIGINT that runs its handler inside the first post ends the run, and a
    SIGUSR1 raised there (held until the post is out) writes the dump, within a few seconds and with no further frame:
    the loop reads its flags again as the frame ends, and does not wait for the next frame first."""
    frames, out = tmp_path / "frames", tmp_path / "d.ppm"
    frames.mkdir()
    args = ("--size", "320x120", "--dump", out) if mode == "cluster" else ("--pattern", "--size", "320x120")
    a = App(app_o2, *args, period=60000, frames=frames, env={"DRV_RAISE_IN_SHOW": sig})
    try:
        if sig == "USR1":
            a.expect("qnx-cluster: dump written", timeout=10)
            assert out.read_bytes() == golden("no-data")
            rc, err = a.stop()
            lines = a.lines
        else:
            lines, err = _ends(a)
            rc = a.p.returncode
    finally:
        a.kill()
        a.sock.close()
    assert rc == 0 and err == "", (rc, err)
    assert len(frames_of(frames)) == 1, "no further frame"
    if mode == "cluster":
        assert counts(lines)[0] == 0


def test_a_stop_that_lands_inside_the_dump_ends_the_cluster_before_the_frame_that_was_already_due(app_wrap, tmp_path):
    """SIGUSR1 comes while a slow post holds it, so the dump and the next frame are both due as the post ends. SIGTERM
    runs its handler inside the dump's fopen (the mask there is the held one: SIGUSR1 alone): the dump is written, and
    the run ends without drawing the frame that was due."""
    frames, out = tmp_path / "frames", tmp_path / "d.ppm"
    frames.mkdir()
    a = App(app_wrap, "--size", "320x120", "--dump", out, period=20, frames=frames, max_frames=1000,
            env={"DRV_SLOW_SHOW": "1:300", "DRV_DUMP": str(out), "DRV_RAISE_IN_DUMP": "TERM"})
    try:
        a.expect("driver: post 1 slow")
        a.send_signal(signal.SIGUSR1)
        lines, err = _ends(a)
    finally:
        a.kill()
        a.sock.close()
    assert a.p.returncode == 0 and err == "", (a.p.returncode, err)
    assert "driver: dump open, the signal mask is cl_app.h's" in lines and "qnx-cluster: dump written" in lines, lines
    assert out.read_bytes() == golden("no-data")
    assert len(frames_of(frames)) == 2, "frames 0 and 1 only: the stop came inside the dump, before the next frame"
    assert counts(lines)[0] == 0


@pytest.mark.parametrize("source", [(), ("--source", "link", "--link", "udp", "--bind", "127.0.0.1", "--peer",
                                          "127.0.0.1")], ids=["feed", "link"])
def test_a_sigusr1_that_lands_inside_the_dump_is_taken_as_the_dump_ends_and_writes_a_second_dump(app_wrap, tmp_path,
                                                                                                source):
    """With frames a minute apart, SIGUSR1 writes the dump, and a SIGUSR1 raised inside that dump's fopen (held there,
    as through the whole dump) is taken as the hold ends: its flag outlives the dump it came in, so a second dump
    follows, and no third; SIGTERM then ends the run with exit 0. Both loops hold it, the feed's and the link's (on
    udp, its socket on the driver's link_port 0, an ephemeral port, and no datagram sent)."""
    out = tmp_path / "d.ppm"
    a = App(app_wrap, *source, "--size", "320x120", "--dump", out, period=60000,
            env={"DRV_DUMP": str(out), "DRV_RAISE_IN_DUMP": "USR1"})
    try:
        a.send_signal(signal.SIGUSR1)
        a.expect("qnx-cluster: dump written", timeout=10)
        a.expect("qnx-cluster: dump written", timeout=10)
        rc, err = a.stop()
    finally:
        a.kill()
        a.sock.close()
    assert rc == 0 and err == "", (rc, err)
    assert a.lines.count("qnx-cluster: dump written") == 2, a.lines
    assert a.lines.count("driver: dump open, the signal mask is cl_app.h's") == 2, a.lines
    assert out.read_bytes() == golden("no-data")


def test_a_dump_whose_close_fails_is_not_written_in_the_one_shot_nor_at_sigusr1_and_the_cluster_draws_on(app_wrap,
                                                                                                         tmp_path):
    """The dump's fclose failing (EIO after the real close, while a flag file exists) is a dump that cannot be
    written: the one shot exits 1 with its line, and a SIGUSR1 dump says the same, writes no 'dump written' line, and
    the cluster draws on."""
    f, out, flag = tmp_path / "s.bin", tmp_path / "d.ppm", tmp_path / "fclose-fails"
    f.write_bytes(dg(**MOVING))
    flag.write_text("")
    env = {"DRV_DUMP": str(out), "DRV_FCLOSE_FAIL_FILE": str(flag)}
    rc, _so, err = one_shot(app_wrap, "--render-state", f, "--dump", out, "--size", "320x120", env=env)
    assert rc == 1 and err == "qnx-cluster: --dump: the dump cannot be written\n", (rc, err)
    frames = tmp_path / "frames"
    frames.mkdir()
    a = App(app_wrap, "--size", "320x120", "--dump", out, period=20, frames=frames, max_frames=1000, env=env)
    try:
        a.send(dg(seq=1, **MOVING))
        a.send_signal(signal.SIGUSR1)
        a.expect("driver: dump open, the signal mask is cl_app.h's", timeout=10)
        before = len(list(frames.iterdir()))
        _wait_for(lambda: len(list(frames.iterdir())) > before + 2, "frame after the dump", a)
        rc, err = a.stop()
    finally:
        a.kill()
    assert rc == 0 and err == "qnx-cluster: --dump: the dump cannot be written\n", err
    assert "qnx-cluster: dump written" not in a.lines


def _wait_for_frame_0(frames):
    deadline = time.monotonic() + 10
    while not (frames / "frame-000000.ppm").exists():
        assert time.monotonic() < deadline, "no first frame"
        time.sleep(0.02)


@pytest.mark.parametrize("mode,when", [("cluster", "start"), ("pattern", "start"), ("pattern", "loop"),
                                       ("cluster", "datagram"), ("cluster", "signal")],
                         ids=["cluster-start", "pattern-start", "pattern-loop", "cluster-drain", "cluster-loop"])
def test_a_clock_that_cannot_be_read_exits_1_with_its_line_at_the_start_and_in_the_loop(app_wrap, tmp_path, mode, when):
    """CLOCK_MONOTONIC failing (here from a flag file: the clock fails while it exists) ends either mode with exit 1
    and one line, never a clock read as zero: before the run starts (no ready line), in the pattern's loop, in the
    cluster's loop (woken by SIGUSR1) and in its drain (woken by a datagram, so after recv() read it)."""
    frames, flag = tmp_path / "frames", tmp_path / "clock-fails"
    frames.mkdir()
    args = ("--size", "320x120") if mode == "cluster" else ("--pattern", "--size", "320x120")
    if when == "start":
        flag.write_text("")
    a = App(app_wrap, *args, period=20 if mode == "pattern" else 60000, frames=frames, max_frames=3,
            ready=when != "start", env={"DRV_CLOCK_FAIL_FILE": str(flag)})
    try:
        if when != "start":
            _wait_for_frame_0(frames)
            flag.write_text("")
            if when == "datagram":
                a.send(dg(seq=1, **MOVING))
            elif when == "signal":
                a.send_signal(signal.SIGUSR1)
        lines, err = _ends(a)
    finally:
        a.kill()
        a.sock.close()
    loop = mode == "cluster" and when != "start"
    assert a.p.returncode == 1, (a.p.returncode, err)
    assert err == ("qnx-cluster: the socket or the clock failed\n" if loop else "qnx-cluster: the clock cannot be read\n")
    assert ("qnx-cluster: ready" in lines) == (when != "start"), lines
    assert len([ln for ln in lines if ln.startswith("qnx-cluster: accepted")]) == (1 if loop else 0), lines


def test_a_receive_that_fails_exits_1_with_the_socket_line_and_the_counts_line(app_wrap, tmp_path):
    """recv() failing with EIO (a flag file: it fails while the file exists) is not read as an empty queue."""
    frames, flag = tmp_path / "frames", tmp_path / "recv-fails"
    frames.mkdir()
    a = App(app_wrap, "--size", "320x120", period=60000, frames=frames, max_frames=3,
            env={"DRV_RECV_FAIL_FILE": str(flag)})
    try:
        _wait_for_frame_0(frames)
        flag.write_text("")
        a.send(dg(seq=1, **MOVING))
        lines, err = _ends(a)
    finally:
        a.kill()
        a.sock.close()
    assert a.p.returncode == 1 and err == "qnx-cluster: the socket or the clock failed\n", (a.p.returncode, err)
    assert counts(lines)[:2] == (0, 0)


# ============================================================ the drain, one pass at a time: a flood starves no frame or stop

def drain_run(exe, lines):
    r = subprocess.run([exe, "drain"], input="".join(ln + "\n" for ln in lines), capture_output=True, text=True,
                       timeout=120)
    assert r.returncode == 0 and r.stderr == "", (r.returncode, r.stderr)
    out = r.stdout.split("\n")
    assert out[-1] == "" and len(out) == len(lines) + 1, r.stdout[-300:]
    return [ln for ln, cmd in zip(out, lines) if cmd in ("drain",)]


def test_each_pass_of_the_drain_reads_at_most_drain_max_and_none_once_the_stop_flag_is_set(app):
    n = 2 * DRAIN_MAX + 9
    lines = ["send " + dg(seq=s, **MOVING).hex() for s in range(1, n + 1)] + ["drain"] * 4
    lines += ["stop 1"] + ["send " + dg(seq=s, **MOVING).hex() for s in range(n + 1, n + 4)] + ["drain", "drain"]
    lines += ["stop 0", "drain", "drain"]
    assert [ln.split()[0] for ln in drain_run(app, lines)] == ["%d" % DRAIN_MAX, "%d" % DRAIN_MAX, "9", "0", "0", "0", "3", "0"]


def test_datagrams_that_wait_for_one_pass_of_the_drain_are_read_and_none_is_taken(app):
    """A run that is read at once has not lasted: they may be old ones."""
    assert drain_run(app, ["send " + dg(seq=s, **MOVING).hex() for s in range(1, 16)] + ["drain"]) == ["15 0"]


def test_a_drained_datagram_is_stepped_as_cl_feed_step_live_takes_it_drops_and_order_included(app):
    lines = ["send " + dg(seq=4, **MOVING).hex(), "drain", "wait 60", "send " + dg(seq=5, **MOVING).hex(), "send " + dg(seq=5, **MOVING).hex(),
             "send " + (b"QCF2" + dg(seq=6)[4:]).hex(), "send " + dg(seq=6, **MOVING).hex(), "drain", "drain"]
    assert drain_run(app, lines) == ["1 0", "4 2", "0 2"], "one held, then four read, two accepted: an order drop and a magic drop"


# ============================================================ the failures

def test_a_display_that_cannot_be_opened_exits_1_with_its_own_line_only(app_o2):
    rc, out, err = one_shot(app_o2, own="0x0")
    assert rc == 1 and out == "driver: open window 0x0\n" and err == "qnx-cluster: the display cannot be opened\n"
    rc, out, err = one_shot(app_o2, "--pattern", "--route", "pixmap", own="0x0")
    assert rc == 1 and out == "driver: open pixmap 0x0\n"


@pytest.mark.parametrize("own", ["319x120", "320x119", "16385x200", "100x50"])
def test_buffers_outside_the_renderer_s_bounds_exit_1_before_any_frame(app_o2, own):
    for args in ((), ("--pattern",)):
        rc, out, err = one_shot(app_o2, *args, own=own)
        assert rc == 1 and out == "driver: open window 0x0\n", (own, args, out)
        assert err == "qnx-cluster: the display's buffers are outside the canvas bounds: give --size\n", err


def test_a_frame_that_cannot_be_posted_exits_1(app_o2):
    for args in (("--size", "320x120"), ("--pattern", "--size", "320x120")):
        a = App(app_o2, *args, period=20, fail_at=2)
        try:
            out, err = a.p.communicate(timeout=60)
        finally:
            a.kill()
        assert a.p.returncode == 1 and err.decode("ascii") == "qnx-cluster: a frame cannot be posted\n", err
        assert out.decode("ascii").count("qnx-cluster: accepted") == (0 if "--pattern" in args else 1)


def test_a_port_that_cannot_be_bound_exits_1_and_says_so(app_o2):
    held = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    held.bind(("127.0.0.1", 0))
    try:
        a = App(app_o2, "--size", "320x120", port=held.getsockname()[1], ready=False)
        try:
            out, err = a.p.communicate(timeout=60)
        finally:
            a.kill()
    finally:
        held.close()
    assert a.p.returncode == 1 and err.decode("ascii") == "qnx-cluster: the socket cannot be opened\n"
    assert out.decode("ascii") == "driver: open window 320x120\n"


# ============================================================ the Makefile

def make_run(*args, env=None):
    return subprocess.run([_make(), "--no-print-directory", "-C", str(CLUSTER), *args], capture_output=True, text=True,
                          timeout=300, env=env)


def _env(**extra):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("QNX_", "MAKE"))}
    env.update(extra)
    return env


def _command(stdout, tool):
    lines = [ln for ln in stdout.split("\n") if ln.split()[:1] == [tool]]
    assert len(lines) == 1, stdout
    return lines[0].split()


def test_the_makefile_s_qnx_cluster_target_names_qcc_and_the_specification_s_flags(tmp_path):
    out = tmp_path / "out"
    r = make_run("-n", "qnx-cluster", "OUT=%s" % out, env=_env())
    assert r.returncode == 0 and r.stderr == "", r.stderr
    words = _command(r.stdout, "qcc")
    assert words[1] == "-Vgcc_ntoaarch64le"
    for flag in ("-std=c99", "-Wall", "-Wextra", "-ffp-contract=off"):
        assert flag in words, flag
    assert words[-4:] == ["-lhyp", "-lscreen", "-lsocket", "-lm"], words
    assert words[words.index("-o") + 1].strip('"') == "%s/qnx-cluster" % out
    srcs = [Path(w).name for w in words if w.endswith(".c")]
    assert srcs == ["qnx_cluster.c", "cl_app.c", "cl_step.c", "cl_feed.c", "cl_render.c", "cl_link.c",
                    "cl_r2.c", "cl_r2_static.c", "cl_budget.c", "cl_show.c", "cl_net.c", "cl_layer.c", "cl_mode.c", "cl_backup.c", "cl_load.c"], srcs
    assert all(Path(w).resolve().parent == (REPO / "sdv" / "score" if w.endswith("/cl_load.c") else CLUSTER)
               for w in words if w.endswith(".c"))


def test_the_makefile_s_cluster_sim_target_builds_with_no_warning_into_out_and_draws_the_goldens(tmp_path):
    _gcc()
    out = tmp_path / "out"
    before = sorted(p.name for p in CLUSTER.iterdir())
    r = make_run("cluster-sim", "OUT=%s" % out, env=_env())
    assert r.returncode == 0 and r.stderr == "", r.stderr
    words = _command(r.stdout, "gcc")
    for flag in ("-std=c99", "-Wall", "-Wextra", "-ffp-contract=off"):
        assert flag in words, flag
    assert words[-1] == "-lm" and words[words.index("-o") + 1].strip('"') == "%s/cluster-sim" % out
    assert [Path(w).name for w in words if w.endswith(".c")] == ["cluster_sim.c", "cl_step.c", "cl_feed.c",
                                                                 "cl_render.c"]
    assert sorted(p.name for p in CLUSTER.iterdir()) == before, "the build writes nothing into the tree"
    assert sorted(p.name for p in out.iterdir()) == ["cluster-sim"]
    f = tmp_path / "s.bin"
    f.write_bytes(dg(seq=1, **MOVING))
    dump = tmp_path / "d.ppm"
    p = subprocess.run([str(out / "cluster-sim"), "--render-state", str(f), "--dump", str(dump), "--size", "320x120"],
                       capture_output=True, timeout=120)
    assert p.returncode == 0 and dump.read_bytes() == golden("moving-d")


TEXT_REFUSAL = "*** OUT is inside the repository: the binaries are built outside the tree"   # make's own $(error)
SPELLING_REFUSAL = "OUT is inside the repository, under another spelling: the binaries are built outside the tree"


@pytest.mark.parametrize("where", ["tree", "cluster", "nested", "dotdot"])
def test_the_makefile_refuses_an_out_inside_the_repository(tmp_path, where):
    """By its text, as make reads the Makefile: the refusal is make's own error, before any recipe."""
    out = {"tree": str(REPO), "cluster": str(CLUSTER), "nested": str(CLUSTER / "out" / "x"),
           "dotdot": str(CLUSTER) + "/../../sdv/cluster/out"}[where]
    for target in ("cluster-sim", "qnx-cluster"):
        r = make_run("-n", target, "OUT=%s" % out, env=_env())
        assert r.returncode != 0 and TEXT_REFUSAL in r.stderr, (where, target, r.stderr)
        assert "gcc" not in r.stdout and "qcc" not in r.stdout


def _refused_with_nothing_made(out, tmp_path):
    """Both targets refuse OUT in the shell, under `make -n` and in a run whose compilers would only fail, before
    mkdir and before them; nothing is made inside the repository."""
    before = sorted(p.name for p in CLUSTER.iterdir())
    for target in ("cluster-sim", "qnx-cluster"):
        r = make_run("-n", target, "OUT=%s" % out, env=_env())
        assert r.returncode != 0 and SPELLING_REFUSAL in r.stderr, (out, target, r.returncode, r.stderr)
        assert "gcc" not in r.stdout and "qcc" not in r.stdout, r.stdout
        r = make_run(target, "OUT=%s" % out, "GCC=false", "QCC=false", env=_env(QNX_TARGET=str(tmp_path / "no-sdp")))
        assert r.returncode != 0 and SPELLING_REFUSAL in r.stderr, (out, target, r.returncode, r.stderr)
        assert "false " not in r.stdout and "mkdir" not in r.stdout, r.stdout
    assert sorted(p.name for p in CLUSTER.iterdir()) == before, "nothing made inside the repository"


@pytest.mark.parametrize("how", ["link-to-cluster", "below-a-link-to-the-tree", "new-below-a-link"])
def test_the_makefile_refuses_an_out_that_reaches_the_repository_by_a_symbolic_link(tmp_path, how):
    """The shell's refusal: OUT's nearest directory that exists, resolved, and each of its parents are compared with
    the repository by identity, so an OUT through a symbolic link into the repository is refused, a new one too."""
    link = tmp_path / "link"
    link.symlink_to(REPO if how == "below-a-link-to-the-tree" else CLUSTER, target_is_directory=True)
    out = {"link-to-cluster": link, "below-a-link-to-the-tree": link / "sdv" / "cluster",
           "new-below-a-link": link / "zz-never" / "x"}[how]
    _refused_with_nothing_made(out, tmp_path)
    assert not (CLUSTER / "zz-never").exists()


def test_the_makefile_refuses_another_letter_case_of_the_repository_where_the_file_system_ignores_case(tmp_path):
    """The repository's own name in another letter case: one directory where the file system ignores case (the PC's,
    and WSL's /mnt drives), so it is refused as the repository; elsewhere another directory, which is taken (by
    `make -n` alone here, so that nothing is made beside the repository)."""
    variant = REPO.parent / REPO.name.swapcase() / CLUSTER.relative_to(REPO)
    assert REPO.name.swapcase() != REPO.name
    try:
        same = os.path.samefile(variant, CLUSTER)
    except OSError:
        same = False
    if same:
        _refused_with_nothing_made(variant, tmp_path)
        return
    for target, tool in (("cluster-sim", "gcc"), ("qnx-cluster", "qcc")):
        r = make_run("-n", target, "OUT=%s" % variant, env=_env())
        assert r.returncode == 0 and r.stderr == "" and _command(r.stdout, tool), (target, r.stderr)
    assert not variant.exists()


def test_the_makefile_read_through_a_symbolic_link_refuses_the_tree_s_own_spelling_by_identity(tmp_path):
    """The repository the Makefile knows is the spelling it was read by (here a symbolic link to the tree), so the
    tree's own spelling passes the text check and only the identity check refuses it."""
    link = tmp_path / "tree"
    link.symlink_to(REPO, target_is_directory=True)
    for target in ("cluster-sim", "qnx-cluster"):
        r = subprocess.run([_make(), "--no-print-directory", "-f", str(link / "sdv" / "cluster" / "Makefile"), "-C",
                            str(tmp_path), "-n", target, "OUT=%s" % CLUSTER], capture_output=True, text=True,
                           timeout=300, env=_env())
        assert r.returncode != 0 and SPELLING_REFUSAL in r.stderr, (target, r.returncode, r.stderr)
        assert "gcc" not in r.stdout and "qcc" not in r.stdout, r.stdout


def test_the_makefile_takes_an_out_outside_the_repository_reached_by_a_symbolic_link(tmp_path):
    """Taken, and written where make's abspath of OUT names: a `..` after a link into the tree is resolved by its
    text, so the binary goes beside the link, never through it into the tree."""
    (tmp_path / "real").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "real", target_is_directory=True)
    (tmp_path / "into").symlink_to(CLUSTER, target_is_directory=True)
    for out, at in ((tmp_path / "link" / "out", tmp_path / "link" / "out"),
                    ("%s/into/../zz-out" % tmp_path, tmp_path / "zz-out")):
        for target, tool in (("cluster-sim", "gcc"), ("qnx-cluster", "qcc")):
            r = make_run("-n", target, "OUT=%s" % out, env=_env())
            assert r.returncode == 0 and r.stderr == "", (out, target, r.stderr)
            words = _command(r.stdout, tool)
            assert words[words.index("-o") + 1].strip('"') == "%s/%s" % (at, target), words
    assert not (tmp_path / "real" / "out").exists() and not (CLUSTER / ".." / "zz-out").exists(), "make -n made nothing"


def test_the_makefile_refuses_an_empty_out_and_a_default_with_no_home(tmp_path):
    r = make_run("-n", "cluster-sim", "OUT=", env=_env())
    assert r.returncode != 0 and "OUT is empty" in r.stderr, r.stderr
    env = _env()
    env.pop("HOME", None)
    r = make_run("-n", "cluster-sim", env=env)
    assert r.returncode != 0 and "HOME is not set" in r.stderr, r.stderr


def test_the_makefile_s_default_out_is_under_home_outside_the_repository(tmp_path):
    r = make_run("-n", "cluster-sim", env=_env(HOME=str(tmp_path)))
    assert r.returncode == 0, r.stderr
    words = _command(r.stdout, "gcc")
    target = Path(words[words.index("-o") + 1].strip('"'))
    assert target.parent == tmp_path / ".cache" / "sdv-cluster" and target.name == "cluster-sim"
    assert REPO not in target.parents


def test_the_qnx_cluster_target_stops_before_any_compiler_without_the_sdp_s_environment(tmp_path):
    out = tmp_path / "out"
    r = make_run("qnx-cluster", "OUT=%s" % out, env=_env())
    assert r.returncode != 0 and "source the SDP's environment first" in r.stderr, r.stderr
    assert not out.exists(), "nothing made, not even OUT"
