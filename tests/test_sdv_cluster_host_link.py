"""Instrument cluster on the Raspberry Pi 4's QNX host: qnx-cluster --source feed|link (sdv/cluster).

The guest's code (qnx-cluster-guest) runs the feed step and publishes its cl_state as the QCS1 record (cl_link.h);
the QNX host's qnx-cluster reads the record and draws it with the unchanged renderer. --source feed, the default, is
the cluster fed directly (tests/test_sdv_cluster_qnx.py holds it); --source link takes the guest's record.

What is tested, and how, on Linux with no QNX SDP:

- The source, read as text: cl_app.c includes POSIX and the cluster's own headers only, cl_link.h among them, and calls
  no hyp_shm function; qnx_cluster.c alone includes <hyp_shm.h> and alone calls hyp_shm_*, and only hyp_shm_create,
  hyp_shm_attach_ext, hyp_shm_data and hyp_shm_size, by the region's name cl-qcs1, with no poke; its main hands
  cl_app_main the region's attach and CL_LINK_PORT. The link source's frame reads the region once, then ticks, then
  draws rx.state, and its SIGUSR1 dump ticks and then dumps rx.state; the link's drain loop checks the stop flag and is
  bounded.
- The Makefile, with make: `make -n qnx-cluster` names qcc, the design's flags, cl_link.c and
  -lhyp -lscreen -lsocket -lm; the cluster-sim line takes neither.
- cl_app.c built here with gcc (-Werror -Wpedantic, alone at -O0 and -O2, and with a driver written here at -O2 and
  under the sanitizers where gcc links them), through cl_app_main behind a display written here (as
  tests/test_sdv_cluster_qnx.py's driver writes one) and the test's platform: the region a POSIX shared-memory object,
  loopback addresses and ephemeral ports (never 7190 or 7192). The guest is stood in for by this file's writer process
  (cl_link_shm_publish on shmem) and by datagrams it sends (cllink.encode on udp); the walk through both hops is not
  here.
  - every refusal of the command line (exit 2, nothing opened, no value printed), and the address rule of --bind and
    --peer held to feed.py's (an IPv4 literal in loopback or RFC 1918);
  - --source feed, given or by default, is the feed cluster;
  - on both link forms, a SIGUSR1 dump at each golden's record equals that golden in manifest-1920x1080.sha256 (every
    golden a dump can draw: hazard-dark cannot come from a dump, and no-data comes from a NO DATA record);
  - the writer stopped or killed, or the datagrams stopped: the no-data golden after CL_LINK_STALE_MS, in the frames and
    the dump, never the last values; the SIGUSR1 dump after its own tick (frames a minute apart);
  - refused records counted under their rule's name and never drawn; a datagram from another source than --peer
    dropped and counted as foreign; a record left in the region before the host started is not drawn, and the first
    publish after is;
  - each pass of the link's drain reads at most CL_APP_DRAIN_MAX datagrams and none once the stop flag is set;
  - the shmem source opens no socket (the process's descriptors read in /proc), the udp source one; a region smaller
    than CL_LINK_SHM_BYTES, or none, exits 1 before ready; the counts line names cl_link.h's codes 1..14 in order, then
    foreign; SIGTERM ends the link source with exit 0 and one counts line.

Nothing here is a result: every value is simulated, a design value of sdv/cluster or a golden's state.

What this does NOT show: the region under the QNX Hypervisor (that a host process attaches to the region the guest
makes through the factory, hyp_shm.h's argument units and the region's caching attributes are not checked here), any
hyp_shm or Screen call (none is executed here: qnx_cluster.c is read as text only), the qcc build (it runs on the PC
with the SDP, never in CI), the guest's loop and the walk through both hops, any timing (the sleeps are
margins, and the dumps are retried until the record has reached a frame), and any safety property: the link's checks
are input validation, not integrity protection, the source filter is a filter and not authentication, and the cluster
judges nothing.

The C half needs gcc on Linux (WSL Ubuntu-24.04 or CI's tooling job), and the Makefile test make as well; without them
those tests skip, and under SDV_REQUIRE_GEN=1 they fail instead. The sanitizer build alone skips where gcc does not
link and run it, under SDV_REQUIRE_GEN=1 too.
"""
import hashlib
import ipaddress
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
from typing import Callable, Dict, List, Optional

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
CLUSTER = REPO / "sdv" / "cluster"
RENDER = HERE / "fixtures" / "cluster" / "render"
MANIFEST = RENDER / "manifest-1920x1080.sha256"
STATES = RENDER / "states.txt"
REQUIRE_ENV = "SDV_REQUIRE_GEN"

_saved = sys.dont_write_bytecode
sys.dont_write_bytecode = True
if str(CLUSTER) not in sys.path:
    sys.path.insert(0, str(CLUSTER))
import clfeed as cf  # noqa: E402
import cllink as cl  # noqa: E402

sys.dont_write_bytecode = _saved

PERIOD_MS = 40          # design values: cl_app.h's CL_APP_PERIOD_MS and CL_APP_DRAIN_MAX
DRAIN_MAX = 64
FEED_PORT = 7190        # cl_feed.h's CL_FEED_PORT
LINK_PORT = 7192        # cl_link.h's CL_LINK_PORT
LINK_STALE_MS = 500     # cl_link.h's CL_LINK_STALE_MS
SHM_BYTES = 80          # cl_link.h's CL_LINK_SHM_BYTES
REGION_NAME = "cl-qcs1"  # the region's name
SMALL = "320x120"
FULL = "1920x1080"
LINK_NAMES = [n for n, _c in sorted(cl.CODES.items(), key=lambda kv: kv[1])]   # cl_link.h's codes 1..14, in order
HOST_NETS = [ipaddress.IPv4Network(n) for n in ("127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")]

POSIX_HEADERS = {"<arpa/inet.h>", "<errno.h>", "<fcntl.h>", "<netinet/in.h>", "<poll.h>", "<signal.h>", "<stddef.h>",
                 "<stdint.h>", "<stdio.h>", "<stdlib.h>", "<string.h>", "<sys/socket.h>", "<sys/stat.h>", "<sys/types.h>",
                 "<time.h>", "<unistd.h>"}
OWN_HEADERS = {'"cl_app.h"', '"cl_feed.h"', '"cl_render.h"', '"cl_state.h"', '"cl_step.h"', '"cl_link.h"', '"cl_super.h"',
               '"cl_backup.h"', '"cl_layer.h"', '"cl_sign.h"', '"cl_show.h"', '"../score/cl_load.h"', '"../score/cl_ends.h"'}
HYP_CALLS = {"hyp_shm_create", "hyp_shm_attach_ext", "hyp_shm_data", "hyp_shm_size"}


def golden_states() -> Dict[str, "cl.State"]:
    """Each golden a dump draws (states.txt's dump column 'lit'), as its cl_state, in the file's order."""
    out = {}
    for ln in STATES.read_text(encoding="ascii").split("\n"):
        f = ln.split("\t")
        if not ln or ln.startswith("#") or f[2] != "lit":
            continue
        out[f[0]] = cl.State(present=tuple(int(c) for c in f[4]), fresh=tuple(int(c) for c in f[5]),
                             speed_kmh10=int(f[6]), ctl_kmh10=int(f[7]), ax_cms2=int(f[8]), steer_d10=int(f[9]),
                             gear=int(f[10]), hazard=int(f[11]), needle_kmh10=int(f[12]), mode=int(f[3]))
    return out


GOLDENS = golden_states()


def manifest() -> Dict[str, str]:
    return {m.group(2): m.group(1) for m in re.finditer(r"(?m)^([0-9a-f]{64})  ([a-z-]+)-1920x1080\.ppm$",
                                                         MANIFEST.read_text(encoding="ascii"))}


def golden(name: str) -> bytes:
    return (RENDER / (name + ".ppm")).read_bytes()


def record(name: str, seq: int, mono_ms: int = 0) -> bytes:
    return cl.encode(cl.Rec(state=GOLDENS[name], seq=seq, mono_ms=mono_ms))


def patched(buf: bytes, at: int, data: bytes) -> bytes:
    b = bytearray(buf)
    b[at:at + len(data)] = data
    return bytes(b)


def _code(name: str, strings: bool = False) -> str:
    """A C file without its comments and, unless strings, its string literals."""
    text = (CLUSTER / name).read_text(encoding="ascii")
    text = re.sub(r"/\*.*?\*/", " ", text, flags=re.S)
    return text if strings else re.sub(r'"(?:\\.|[^"\\])*"', '""', text)


def _includes(name: str) -> set:
    return set(re.findall(r'^\s*#\s*include\s+(\S+)', (CLUSTER / name).read_text(encoding="ascii"), re.M))


def _function(name: str, fn: str, strings: bool = False) -> str:
    """The body of fn in a C file, from its opening brace to the closing one in column 0."""
    code = _code(name, strings)
    m = re.search(r"^\w[\w \t*]*\b%s\([^)]*\)\s*\{(.*?)^\}" % re.escape(fn), code, re.S | re.M)
    assert m, fn
    return m.group(1)


def _flat(name: str, fn: str) -> str:
    return re.sub(r"\s+", " ", _function(name, fn, strings=True))


# ============================================================ the source, as text

def test_cl_app_includes_posix_and_the_cluster_s_own_headers_with_cl_link_h_and_calls_no_hyp_shm():
    for name in ("cl_app.c", "cl_app.h"):
        incs = _includes(name)
        assert incs <= POSIX_HEADERS | OWN_HEADERS, (name, incs - POSIX_HEADERS - OWN_HEADERS)
    assert '"cl_link.h"' in _includes("cl_app.h")
    code = _code("cl_app.c")
    assert not re.search(r"\bhyp_shm\w*|\bshm_open\b|\bmmap\b|<hyp_shm\.h>", code)
    assert sorted(re.findall(r"clock_gettime\s*\(\s*(\w+)", code)) == ["CLOCK_MONOTONIC", "CLOCK_REALTIME"], \
        "the time of day is --clock's digits alone (tests/test_sdv_cluster_qnx.py)"


def test_qnx_cluster_c_alone_includes_hyp_shm_h_and_alone_calls_hyp_shm():
    incs = _includes("qnx_cluster.c")
    assert "<hyp_shm.h>" in incs and '"cl_link.h"' in incs
    assert incs - POSIX_HEADERS - OWN_HEADERS == {"<screen/screen.h>", "<hyp_shm.h>"}, incs
    for p in sorted(CLUSTER.iterdir()):
        if p.suffix in (".c", ".h") and p.name != "qnx_cluster.c":
            assert "<hyp_shm.h>" not in p.read_text(encoding="ascii"), p.name
            assert not re.search(r"\bhyp_shm\w*\s*\(|\bstruct\s+hyp_shm\b", _code(p.name)), p.name


def test_qnx_cluster_c_attaches_the_region_by_name_with_no_poke_and_hands_it_to_cl_app_main_with_the_link_port():
    code = _code("qnx_cluster.c")
    used = set(re.findall(r"\b(hyp_shm\w*)\s*\(", code))
    assert used == HYP_CALLS, used
    assert '"%s"' % REGION_NAME in _code("qnx_cluster.c", strings=True)
    main = _function("qnx_cluster.c", "main")
    assert re.search(r"\.link_port\s*=\s*CL_LINK_PORT\s*;", main)
    assert re.search(r"\.link_region\s*=\s*\w+\s*;", main)
    assert re.search(r"\.port\s*=\s*CL_FEED_PORT\s*;", main), "the feed's port is the feed source's, unchanged"


def test_the_link_source_s_frame_reads_the_region_then_ticks_then_draws_rx_state_and_its_dump_ticks_first():
    body = _flat("cl_app.c", "run_link")
    shm, tick, draw = body.index("cl_link_rx_shm("), body.rindex("cl_link_rx_tick("), body.index("draw(o, d, &rx.state, now)")
    assert shm < tick < draw, body
    assert body.count("cl_link_rx_shm(") == 1 and body.count("draw(") == 1
    assert body.index("cl_link_rx_tick(") < body.index("dump_now(o, d, &rx.state)") < shm
    assert "rx.held" not in body
    loop = re.findall(r"\bwhile\s*\(([^)]*)\)", body)
    assert loop == ["!stop_flag"], loop


def test_the_link_drain_loop_checks_the_stop_flag_is_bounded_and_filters_by_source_before_the_link():
    body = _function("cl_app.c", "cl_app_link_drain")
    loops = re.findall(r"\b(?:while|for)\s*\(([^{;]*(?:;[^{;]*;[^{]*)?)\)\s*\{", body)
    assert len(loops) == 1 and "CL_APP_DRAIN_MAX" in loops[0] and re.search(r"!\s*\*\s*stop\b", loops[0]), loops
    flat = re.sub(r"\s+", " ", body)
    assert flat.index("recvfrom(") < flat.index("(*foreign)++") < flat.index("cl_link_rx_udp(")


# ============================================================ the Makefile

def _make():
    make = shutil.which("make")
    if make is None or not sys.platform.startswith("linux"):
        _missing("needs make on Linux: runs in WSL and in CI's tooling job")
    return make


def _env(**extra):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("QNX_", "MAKE"))}
    env.update(extra)
    return env


def test_the_makefile_s_qnx_cluster_line_takes_cl_link_c_and_lhyp_before_lscreen_and_cluster_sim_neither(tmp_path):
    make = (CLUSTER / "Makefile").read_text(encoding="ascii")
    assert re.search(r"^QNX_SOURCES := \$\(addprefix \$\(HERE\)/,qnx_cluster\.c cl_app\.c \$\(PORTABLE\) \$\(PORTABLE_LINK\) "
                     r"\$\(PORTABLE_R2\) \$\(SCORE_LOADER\)\)$", make, re.M)
    assert re.search(r"^PORTABLE_R2 := cl_r2\.c cl_r2_static\.c cl_budget\.c cl_show\.c cl_net\.c cl_layer\.c cl_mode\.c cl_backup\.c$", make, re.M)
    assert re.search(r"^SIM_SOURCES := \$\(addprefix \$\(HERE\)/,cluster_sim\.c \$\(PORTABLE\)\)$", make, re.M)
    out = tmp_path / "out"
    r = subprocess.run([_make(), "--no-print-directory", "-C", str(CLUSTER), "-n", "qnx-cluster", "OUT=%s" % out],
                       capture_output=True, text=True, timeout=120, env=_env())
    assert r.returncode == 0 and r.stderr == "", r.stderr
    lines = [ln.split() for ln in r.stdout.split("\n") if ln.split()[:1] == ["qcc"]]
    assert len(lines) == 1, r.stdout
    words = lines[0]
    assert words[1] == "-Vgcc_ntoaarch64le"
    for flag in ("-std=c99", "-Wall", "-Wextra", "-ffp-contract=off", "-O2"):
        assert flag in words, flag
    assert words[-4:] == ["-lhyp", "-lscreen", "-lsocket", "-lm"], words
    assert [Path(w).name for w in words if w.endswith(".c")] == ["qnx_cluster.c", "cl_app.c", "cl_step.c", "cl_feed.c",
                                                                 "cl_render.c", "cl_link.c", "cl_r2.c", "cl_r2_static.c",
                                                                 "cl_budget.c", "cl_show.c", "cl_net.c", "cl_layer.c", "cl_mode.c", "cl_backup.c",
                                                                 "cl_load.c"]


# ============================================================ the README

def _sections(text: str, level: str = "## "):
    out: List[tuple] = []
    for ln in text.split("\n"):
        if ln.startswith(level):
            out.append((ln[len(level):], []))
        elif out:
            out[-1][1].append(ln)
    return out


def _words(lines: List[str]) -> str:
    return " ".join(" ".join(lines).split())


def test_the_readme_lists_the_link_s_files_after_clfeed_py_and_the_back_end_s_rows_name_the_link():
    text = (CLUSTER / "README.md").read_text(encoding="utf-8")
    rows = [ln for ln in text.split("## ", 1)[0].rstrip("\n").split("\n") if ln.startswith("| `")]
    at = next(i for i, ln in enumerate(rows) if ln.startswith("| `clfeed.py` |"))
    assert rows[at + 1].startswith("| `cl_link.h`, `cl_link.c` |") and rows[at + 2].startswith("| `cllink.py` |")
    assert rows[at + 3].startswith("| `day2-play.jsonl` |"), "the link's rows sit between clfeed.py's and the play file's"
    row = dict((r.split(" | ", 1)[0], " ".join(r.split())) for r in rows)
    for key, phrases in (("| `cl_link.h`, `cl_link.c`", ("`cl_link_encode`", "`cl_link_decode`", "`cl_link_shm_publish`",
                                                          "`cl_link_rx_tick`", "72", "tests/fixtures/cluster/qcs1-vectors.txt")),
                         ("| `cllink.py`", ("reference", "Standard library only")),
                         ("| `cl_app.h`, `cl_app.c`", ("`--source link`", "`cl_app_link_drain`")),
                         ("| `qnx_cluster.c`", ("`hyp_shm.h`", "`cl-qcs1`", "port 7192")),
                         ("| `Makefile`", ("`cl_link.c`", "`-lhyp`"))):
        for p in phrases:
            assert p in row[key], (key, p)


def test_the_readme_has_the_link_s_section_before_the_renderer_and_the_link_source_inside_the_back_end_s():
    text = (CLUSTER / "README.md").read_text(encoding="utf-8")
    secs = _sections(text)
    heads = [h for h, _b in secs]
    i = heads.index("The renderer")
    assert heads[i - 1] == "The cluster link: QCS1", heads
    link = _words(dict(secs)["The cluster link: QCS1"])
    for p in ("72 bytes", "`CL_LINK_STALE_MS` (500)", "`CL_LINK_RESTART_MS` (1000)", "`CL_LINK_SHM_BYTES` (80)",
              "never the last values", "input validation, not integrity protection", "tests/test_sdv_cluster_link.py",
              "`python3 -B sdv/cluster/cllink.py vectors tests/fixtures/cluster/qcs1-vectors.txt`",
              "What these tests do not show"):
        assert p in link, p
    back = dict(secs)["The QNX back end: qnx-cluster"]
    subs = [h for h, _b in _sections("\n".join(back), "### ")]
    assert subs == ["The link source", "Its tests"], subs
    src = _words(dict(_sections("\n".join(back), "### "))["The link source"])
    for p in ("`--source feed|link`", "`--source feed`, the default", "`--link shmem|udp`", "`--bind ADDR`",
              "`--peer ADDR`", "`cl-qcs1`", "`hyp_shm_create`", "`hyp_shm_attach_ext`", "`hyp_shm_data`",
              "opens no socket", "port 7192", "counted as foreign", "a filter, not authentication",
              "`cl_link_rx_tick`", "`qnx-cluster: link accepted N restarts N refused length N ... seq N foreign N`",
              "exits 2, opens nothing", "smaller than `CL_LINK_SHM_BYTES`", "application process",
              "tests/test_sdv_cluster_host_link.py", "`-lhyp -lscreen -lsocket -lm`", "What these tests do not show"):
        assert p in src, p


def test_the_readme_states_what_is_portable_the_tests_and_the_limits_of_the_link():
    secs = dict(_sections((CLUSTER / "README.md").read_text(encoding="utf-8")))
    portable = _words(secs["What is portable"])
    for p in ("`cl_link.c` and `cl_link.h` are plain C99", "`qnx_cluster.c` is the one file here that is not portable",
              "`hyp_shm.h`"):
        assert p in portable, p
    tests = _words(secs["Tests"])
    assert "tests/test_sdv_cluster_link.py" in tests and "tests/test_sdv_cluster_host_link.py" in tests
    limits = _words(secs["What this does not demonstrate"])
    for p in ("input validation, not integrity protection", "a filter, not authentication", "the udp form has not run on the Pi 4",
              "application process"):
        assert p in limits, p


def test_the_package_s_files_are_ascii_with_lf_only():
    for p in [CLUSTER / n for n in ("cl_app.h", "cl_app.c", "qnx_cluster.c", "Makefile")] + [Path(__file__)]:
        data = p.read_bytes()
        assert b"\r" not in data, p.name
        data.decode("ascii")
    assert b"\r" not in (CLUSTER / "README.md").read_bytes()


# ============================================================ the C build

CFLAGS = ("-std=c99", "-Wall", "-Wextra", "-ffp-contract=off")       # the design's
STRICT = ("-Werror", "-Wpedantic")
SAN = ("-O1", "-fsanitize=address,undefined", "-fno-sanitize-recover=all")

# The tests' qnx-cluster and its guest stand-in: cl_app_main behind a display and a platform written here.
#   host run FEEDPORT LINKPORT PERIOD_MS DIR WxH MAX [qnx-cluster's arguments]
#       cl_app_main with the feed's socket on 127.0.0.1:FEEDPORT and the link's port LINKPORT, frames each PERIOD_MS;
#       the display's own size is WxH (0x0: it cannot be opened); each frame is written to DIR/frame-NNNNNN.ppm ("-":
#       nowhere), up to MAX. Opening prints "driver: open ROUTE WxH" and attaching the region "driver: region"; both,
#       and each frame and post, check that SIGUSR1 is held and SIGTERM and SIGINT are not. The region is the POSIX
#       shared-memory object DRV_SHM names (none: it cannot be attached), mapped whole; with DRV_SHM_SKEW set, its data
#       is given from 4 bytes in (a region that is not 8-byte aligned); with DRV_SHM_NULL set, its address is given
#       as NULL with status 0. Built with DRV_COUNT_POLL and -Wl,--wrap=poll, it prints "driver: polls N" at the end.
#   host linkdrain PEER
#       one socket on 127.0.0.1 and cl_app_link_drain on it with PEER, from stdin: "send SRC HEX" sends a datagram to it
#       from SRC (a loopback address), "stop V" sets the stop flag, "drain" runs one pass and prints how many it read,
#       the link's accepted count and the foreign count.
#   host writer NAME PERIOD_MS
#       the guest's stand-in: makes the POSIX shared-memory object NAME of CL_LINK_SHM_BYTES and prints "writer: ready";
#       then from stdin "state HEX" (a QCS1 record) publishes its state by cl_link_shm_publish at once and each
#       PERIOD_MS, "raw HEX" writes the record once under the lock as the next even counter, its seq set to it, and
#       stops publishing, "stop" stops publishing; each answered "writer: ok". It ends at the end of stdin.
HOST_C = r"""
#define _POSIX_C_SOURCE 200809L

#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <poll.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <unistd.h>

#include "cl_app.h"
#include "cl_link.h"
#include "cl_render.h"

#define PAD 7
#define SENTINEL 0x5A5A5A5Au

static struct fake {
	int own_w, own_h;
	const char *dir;
	long max_frames, shown;
	cl_canvas c;
} fake;

/* cl_app.h's mask: SIGUSR1 held, SIGTERM and SIGINT not. 1, or 0 after a line. */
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

static int fk_frame(void *impl, cl_canvas *c)
{
	struct fake *f = impl;

	if (!mask_ok("frame"))
		return -1;
	*c = f->c;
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
	size_t i, n;

	printf("driver: open %s %dx%d\n", route == CL_APP_ROUTE_PIXMAP ? "pixmap" : "window", width, height);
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

/* The link's region: the POSIX shared-memory object DRV_SHM names, mapped whole. */
static int fk_region(void **data, size_t *bytes)
{
	const char *name = getenv("DRV_SHM");
	struct stat st;
	void *p;
	int fd;

	printf("driver: region\n");
	fflush(stdout);
	if (!mask_ok("region"))
		return -1;
	fd = name ? shm_open(name, O_RDWR, 0) : -1;
	if (fd < 0) {
		fprintf(stderr, "qnx-cluster: the link's region cannot be attached\n");
		return -1;
	}
	if (fstat(fd, &st) != 0 || st.st_size <= 0) {
		close(fd);
		fprintf(stderr, "qnx-cluster: the link's region cannot be attached\n");
		return -1;
	}
	p = mmap(NULL, (size_t)st.st_size, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
	close(fd);
	if (p == MAP_FAILED) {
		fprintf(stderr, "qnx-cluster: the link's region cannot be attached\n");
		return -1;
	}
	*data = getenv("DRV_SHM_NULL") ? NULL : (unsigned char *)p + (getenv("DRV_SHM_SKEW") ? 4 : 0);
	*bytes = (size_t)st.st_size - (getenv("DRV_SHM_SKEW") ? 4u : 0u);
	return 0;
}

#ifdef DRV_COUNT_POLL
/* With -Wl,--wrap=poll: every poll() of the process counted, the count printed when cl_app_main returns. */
int __real_poll(struct pollfd *fds, nfds_t n, int timeout);
static unsigned long polls;

int __wrap_poll(struct pollfd *fds, nfds_t n, int timeout)
{
	polls++;
	return __real_poll(fds, n, timeout);
}
#endif

static int hexval(int c)
{
	if (c >= '0' && c <= '9')
		return c - '0';
	if (c >= 'a' && c <= 'f')
		return c - 'a' + 10;
	return -1;
}

/* Hex digits up to the line's end into out (at most max bytes): the count, or -1. */
static long unhex(const char *s, unsigned char *out, size_t max)
{
	size_t n = 0;

	while (*s && *s != '\n') {
		int hi = hexval(s[0]), lo = hexval(s[1]);

		if (hi < 0 || lo < 0 || n >= max)
			return -1;
		out[n++] = (unsigned char)(hi * 16 + lo);
		s += 2;
	}
	return (long)n;
}

static int linkdrain_mode(const char *peer_text)
{
	static unsigned char buf[65536];
	char line[1024];
	struct sockaddr_in sa;
	socklen_t len = sizeof sa;
	volatile sig_atomic_t stop = 0;
	struct in_addr peer;
	cl_link_rx rx;
	uint64_t foreign = 0;
	int fd, fl, size = 1 << 20;

	if (inet_pton(AF_INET, peer_text, &peer) != 1)
		return 98;
	fd = socket(AF_INET, SOCK_DGRAM, 0);
	memset(&sa, 0, sizeof sa);
	sa.sin_family = AF_INET;
	sa.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
	if (fd < 0 || setsockopt(fd, SOL_SOCKET, SO_RCVBUF, &size, sizeof size) != 0)
		return 98;
	if (bind(fd, (struct sockaddr *)&sa, sizeof sa) != 0 || getsockname(fd, (struct sockaddr *)&sa, &len) != 0)
		return 98;
	fl = fcntl(fd, F_GETFL);
	if (fl < 0 || fcntl(fd, F_SETFL, fl | O_NONBLOCK) != 0)
		return 98;
	cl_link_rx_init(&rx);
	while (fgets(line, sizeof line, stdin)) {
		if (strncmp(line, "send ", 5) == 0) {
			unsigned char d[512];
			struct sockaddr_in from;
			char *sp = strchr(line + 5, ' ');
			long n;
			int tx;

			if (!sp)
				return 97;
			*sp = 0;
			n = unhex(sp + 1, d, sizeof d);
			memset(&from, 0, sizeof from);
			from.sin_family = AF_INET;
			if (n < 0 || inet_pton(AF_INET, line + 5, &from.sin_addr) != 1)
				return 97;
			tx = socket(AF_INET, SOCK_DGRAM, 0);
			if (tx < 0 || bind(tx, (struct sockaddr *)&from, sizeof from) != 0)
				return 96;
			if (sendto(tx, d, (size_t)n, 0, (struct sockaddr *)&sa, sizeof sa) != (ssize_t)n)
				return 96;
			close(tx);
			printf("sent\n");
		} else if (strncmp(line, "stop ", 5) == 0) {
			stop = line[5] == '1';
			printf("stop %d\n", (int)stop);
		} else if (strcmp(line, "drain\n") == 0) {
			int n = cl_app_link_drain(fd, &rx, ntohl(peer.s_addr), buf, sizeof buf, 0, &stop, &foreign);

			printf("%d %llu %llu\n", n, (unsigned long long)rx.accepted, (unsigned long long)foreign);
		} else {
			return 95;
		}
		fflush(stdout);
	}
	return 0;
}

/* The record's bytes written under the lock as the next even counter, with that counter as its seq. */
static void raw_write(void *region, unsigned char *rec)
{
	volatile uint64_t *ctr = (volatile uint64_t *)region;
	volatile unsigned char *dst = (volatile unsigned char *)region + CL_LINK_SHM_RECORD;
	uint64_t even = (__atomic_load_n(ctr, __ATOMIC_RELAXED) | 1u) + 1u;
	int i;

	for (i = 0; i < 8; i++)
		rec[CL_LINK_O_SEQ + i] = (unsigned char)((even >> (8 * i)) & 0xffu);
	__atomic_store_n(ctr, even - 1u, __ATOMIC_RELAXED);
	__atomic_thread_fence(__ATOMIC_RELEASE);
	for (i = 0; i < CL_LINK_BYTES; i++)
		dst[i] = rec[i];
	__atomic_store_n(ctr, even, __ATOMIC_RELEASE);
}

static int writer_mode(const char *name, int period_ms)
{
	char line[1024];
	struct pollfd pfd;
	cl_link_rec r;
	uint64_t mono = 0;
	void *region;
	int fd, have = 0;

	memset(&r, 0, sizeof r);

	fd = shm_open(name, O_CREAT | O_EXCL | O_RDWR, 0600);
	if (fd < 0)
		return 90;
	if (ftruncate(fd, CL_LINK_SHM_BYTES) != 0)
		return 91;
	region = mmap(NULL, CL_LINK_SHM_BYTES, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
	close(fd);
	if (region == MAP_FAILED)
		return 92;
	printf("writer: ready\n");
	fflush(stdout);
	pfd.fd = 0;
	pfd.events = POLLIN;
	for (;;) {
		int k = poll(&pfd, 1, period_ms);

		if (k < 0) {
			if (errno == EINTR)
				continue;
			return 93;
		}
		if (k > 0) {
			unsigned char b[CL_LINK_BYTES];

			if (!fgets(line, sizeof line, stdin))
				return 0;
			if (strncmp(line, "state ", 6) == 0) {
				if (unhex(line + 6, b, sizeof b) != CL_LINK_BYTES || cl_link_decode(b, sizeof b, &r) != CL_LINK_OK)
					return 94;
				have = 1;
				cl_link_shm_publish(region, &r.state, mono += (uint64_t)period_ms);
			} else if (strncmp(line, "raw ", 4) == 0) {
				if (unhex(line + 4, b, sizeof b) != CL_LINK_BYTES)
					return 94;
				have = 0;
				raw_write(region, b);
			} else if (strcmp(line, "stop\n") == 0) {
				have = 0;
			} else {
				return 94;
			}
			printf("writer: ok\n");
			fflush(stdout);
			continue;
		}
		if (have)
			cl_link_shm_publish(region, &r.state, mono += (uint64_t)period_ms);
	}
}

int main(int argc, char **argv)
{
	static char name[] = "qnx-cluster";
	cl_app_platform p;
	char *args[64];
	int i, n, rc;

	if (argc == 3 && strcmp(argv[1], "linkdrain") == 0)
		return linkdrain_mode(argv[2]);
	if (argc == 4 && strcmp(argv[1], "writer") == 0)
		return writer_mode(argv[2], atoi(argv[3]));
	if (argc < 8 || argc > 60 || strcmp(argv[1], "run") != 0)
		return 99;
	memset(&p, 0, sizeof p);
	p.open = fk_open;
	p.addr = INADDR_LOOPBACK;
	p.port = (uint16_t)atoi(argv[2]);
	p.link_port = (uint16_t)atoi(argv[3]);
	p.link_region = fk_region;
	p.period_ms = atoi(argv[4]);
	fake.dir = argv[5];
	if (sscanf(argv[6], "%dx%d", &fake.own_w, &fake.own_h) != 2)
		return 99;
	fake.max_frames = atol(argv[7]);
	args[0] = name;
	for (n = 1, i = 8; i < argc; i++, n++)
		args[n] = argv[i];
	args[n] = NULL;
	rc = cl_app_main(n, args, &p);
#ifdef DRV_COUNT_POLL
	printf("driver: polls %lu\n", polls);
	fflush(stdout);
#endif
	return rc;
}
"""


def _missing(what):
    """An input is not there: skip, or fail under SDV_REQUIRE_GEN=1 (read strictly: 1, or off)."""
    value = os.environ.get(REQUIRE_ENV)
    if value == "1":
        pytest.fail("%s=1 and an input of the cluster host's link tests is missing: %s" % (REQUIRE_ENV, what),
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


def build_host(gcc, d, *opts):
    src = d / "host-driver.c"
    src.write_text(HOST_C, encoding="ascii")
    out = d / "qnx-cluster-host"
    r = _compile([gcc, *CFLAGS, *STRICT, *opts, "-I", str(CLUSTER), "-o", str(out), str(src),
                  *[str(CLUSTER / n) for n in ("cl_app.c", "cl_step.c", "cl_feed.c", "cl_render.c", "cl_link.c", "cl_layer.c")],
                  "-lm", "-lrt"])
    assert r.returncode == 0 and not r.stderr, r.stderr
    return str(out)


@pytest.fixture(scope="module", params=["-O2", "san"])
def host(request, tmp_path_factory):
    gcc = _gcc()
    d = tmp_path_factory.mktemp("clhost-" + request.param.lstrip("-"))
    if request.param == "san":
        if not _sanitizers_run(gcc, d):
            pytest.skip("gcc here does not link and run -fsanitize=address,undefined")
        return build_host(gcc, d, *SAN)
    return build_host(gcc, d, request.param)


@pytest.fixture(scope="module")
def host_o2(tmp_path_factory):
    """The -O2 build alone, for the tests that run it live over loopback, shared memory and signals."""
    return build_host(_gcc(), tmp_path_factory.mktemp("clhost-live"), "-O2")


@pytest.mark.parametrize("opt", ["-O0", "-O2"])
def test_cl_app_c_builds_alone_with_the_specification_s_flags_and_no_warning(tmp_path, opt):
    gcc = _gcc()
    for flags in (CFLAGS, CFLAGS + STRICT):
        r = _compile([gcc, *flags, opt, "-I", str(CLUSTER), "-c", "-o", str(tmp_path / "cl_app.o"),
                      str(CLUSTER / "cl_app.c")])
        assert r.returncode == 0 and r.stderr == "", (flags, r.stderr)


_NAMES = [0]


def shm_name() -> str:
    """A POSIX shared-memory object's name, this process's own."""
    _NAMES[0] += 1
    return "/cl-host-test-%d-%d" % (os.getpid(), _NAMES[0])


def unlink(name: str) -> None:
    try:
        os.unlink("/dev/shm" + name)
    except FileNotFoundError:
        pass


def free_port() -> int:
    """An ephemeral UDP port on loopback, chosen here; never the feed's 7190 or the link's 7192."""
    while True:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        if port not in (FEED_PORT, LINK_PORT):
            return port


def one_shot(exe, *args, own="0x0", shm=None, skew=False, null=False):
    """cl_app_main once, to its end: (exit status, stdout, stderr). The display's own size 0x0 cannot be opened, so a
    command line that is not refused ends at once with exit 1."""
    env = {k: v for k, v in os.environ.items() if k not in ("DRV_SHM", "DRV_SHM_SKEW", "DRV_SHM_NULL")}
    if shm:
        env["DRV_SHM"] = shm
    if skew:
        env["DRV_SHM_SKEW"] = "1"
    if null:
        env["DRV_SHM_NULL"] = "1"
    r = subprocess.run([exe, "run", str(free_port()), str(free_port()), str(PERIOD_MS), "-", own, "0", *map(str, args)],
                       capture_output=True, timeout=120, env=env)
    return r.returncode, r.stdout.decode("ascii"), r.stderr.decode("ascii")


class Host:
    """The tests' qnx-cluster on 127.0.0.1 with ports of its own, until stop()."""

    def __init__(self, exe, *args, own=SMALL, period=PERIOD_MS, frames=None, max_frames=600, shm=None, ready=True):
        self.port, self.link_port = free_port(), free_port()
        env = dict(os.environ, DRV_SHM=shm) if shm else {k: v for k, v in os.environ.items() if k != "DRV_SHM"}
        self.p = subprocess.Popen([exe, "run", str(self.port), str(self.link_port), str(period), str(frames or "-"), own,
                                   str(max_frames), *map(str, args)], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  bufsize=0, env=env)
        self.lines: List[str] = []
        if ready:
            self.expect("qnx-cluster: ready")

    def expect(self, text, timeout=60, keep: Optional[Callable[[], None]] = None):
        """Read stdout until a line equals text; with keep, keep() each 20 ms meanwhile."""
        assert self.p.stdout is not None
        deadline = time.monotonic() + timeout
        while True:
            left = max(0.0, deadline - time.monotonic())
            ready, _w, _x = select.select([self.p.stdout], [], [], min(left, 0.02) if keep is not None else left)
            if not ready and keep is not None and left > 0:
                keep()
                continue
            line = self.p.stdout.readline() if ready else b""
            if not line:
                self.kill()
                pytest.fail("no line %r: %r" % (text, self.lines))
            self.lines.append(line.decode("ascii").rstrip("\n"))
            if self.lines[-1] == text:
                return

    def dump(self, path: Path, keep=None) -> bytes:
        self.p.send_signal(signal.SIGUSR1)
        self.expect("qnx-cluster: dump written", keep=keep)
        return path.read_bytes()

    def dump_until(self, path: Path, want_sha: str, keep=None, tries=100) -> bool:
        """SIGUSR1 dumps until one's sha256 is want_sha (the record has reached a frame), at most tries."""
        for _ in range(tries):
            if hashlib.sha256(self.dump(path, keep)).hexdigest() == want_sha:
                return True
            pump(0.05, keep)
        return False

    def sockets(self) -> int:
        fds = Path("/proc/%d/fd" % self.p.pid)
        return sum(1 for f in fds.iterdir() if os.readlink(str(f)).startswith("socket:"))

    def stop(self, keep=None, sig=signal.SIGTERM):
        self.p.send_signal(sig)
        deadline = time.monotonic() + 60
        while keep is not None and self.p.poll() is None and time.monotonic() < deadline:
            keep()
            time.sleep(0.02)
        out, err = self.p.communicate(timeout=60)
        self.lines += out.decode("ascii").split("\n")[:-1]
        return self.p.returncode, err.decode("ascii")

    def kill(self):
        if self.p.poll() is None:
            self.p.kill()
            self.p.communicate(timeout=30)


def pump(seconds: float, keep=None) -> None:
    """keep() each 20 ms for seconds, or a plain sleep without keep."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if keep is not None:
            keep()
        time.sleep(0.02)


class Writer:
    """The guest's stand-in on shmem: the driver's writer on a POSIX shared-memory object of its own."""

    def __init__(self, exe, period=20):
        self.name = shm_name()
        self.p = subprocess.Popen([exe, "writer", self.name, str(period)], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0)
        assert self._line() == "writer: ready"

    def _line(self) -> str:
        assert self.p.stdout is not None
        ready, _w, _x = select.select([self.p.stdout], [], [], 60)
        assert ready, "the writer did not answer"
        return self.p.stdout.readline().decode("ascii").rstrip("\n")

    def cmd(self, line: str) -> None:
        assert self.p.stdin is not None
        self.p.stdin.write((line + "\n").encode("ascii"))
        assert self._line() == "writer: ok", line

    def state(self, name: str) -> None:
        self.cmd("state " + record(name, 1).hex())

    def kill(self) -> None:
        if self.p.poll() is None:
            self.p.kill()
            self.p.communicate(timeout=30)

    def close(self) -> None:
        self.kill()
        unlink(self.name)


class Sender:
    """The guest's stand-in on udp: records from src to the host's link port, each with the next seq."""

    def __init__(self, port: int, src: str = "127.0.0.1", to: str = "127.0.0.1", seq: int = 0):
        self.s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.s.bind((src, 0))
        self.to = (to, port)
        self.seq = seq
        self.name: Optional[str] = None

    def send_raw(self, buf: bytes) -> None:
        self.s.sendto(buf, self.to)

    def send(self, name: str) -> None:
        self.seq += 1
        self.send_raw(record(name, self.seq, self.seq * PERIOD_MS))

    def keep(self) -> None:
        if self.name is not None:
            self.send(self.name)

    def close(self) -> None:
        self.s.close()


def link_counts(lines: List[str]):
    found = [m for m in (re.match(r"qnx-cluster: link accepted (\d+) restarts (\d+) refused (.*) foreign (\d+)$", ln)
                         for ln in lines) if m]
    assert len(found) == 1, lines
    m = found[0]
    pairs = m.group(3).split()
    names = pairs[::2]
    assert names == LINK_NAMES, "cl_link.h's codes 1..14 in order: %r" % names
    return int(m.group(1)), int(m.group(2)), dict(zip(names, (int(x) for x in pairs[1::2]))), int(m.group(4))


def frames_of(d: Path) -> List[bytes]:
    names = sorted(p.name for p in d.iterdir())
    assert names == ["frame-%06d.ppm" % i for i in range(len(names))], names
    return [(d / n).read_bytes() for n in names]


UDP = ("--source", "link", "--link", "udp", "--bind", "127.0.0.1", "--peer", "127.0.0.1")
SHM = ("--source", "link")


# ============================================================ the command line

@pytest.mark.parametrize("args", [
    ("--source",), ("--source", "Link"), ("--source", "links"), ("--source", ""), ("--source", "link", "--source", "link"),
    ("--source=link",), ("--link", "shmem"), ("--link", "udp", "--bind", "127.0.0.1", "--peer", "127.0.0.1"),
    ("--bind", "127.0.0.1"), ("--peer", "127.0.0.1"), ("--source", "feed", "--link", "shmem"),
    ("--source", "feed", "--bind", "127.0.0.1"), ("--source", "feed", "--peer", "127.0.0.1"),
    ("--source", "link", "--render-state", "S", "--dump", "OUT"), ("--source", "link", "--pattern"),
    ("--source", "link", "--link", "tcp"), ("--source", "link", "--link", "UDP"), ("--source", "link", "--link"),
    ("--source", "link", "--link", "shmem", "--link", "shmem"), ("--source", "link", "--link", "udp"),
    ("--source", "link", "--link", "udp", "--bind", "127.0.0.1"), ("--source", "link", "--link", "udp", "--peer", "127.0.0.1"),
    ("--source", "link", "--bind", "127.0.0.1"), ("--source", "link", "--peer", "127.0.0.1"),
    ("--source", "link", "--link", "shmem", "--bind", "127.0.0.1", "--peer", "127.0.0.1"),
    ("--source", "link", "--link", "udp", "--bind", "192.0.2.10", "--peer", "127.0.0.1"),
    ("--source", "link", "--link", "udp", "--bind", "127.0.0.1", "--peer", "198.51.100.7"),
    ("--source", "link", "--link", "udp", "--bind", "127.0.0.1", "--peer", "127.0.0.1", "--bind", "127.0.0.1"),
    ("--source", "link", "--link", "udp", "--bind", "127.0.0.1", "--peer", "127.0.0.1", "--peer", "127.0.0.1")])
def test_a_refused_link_command_line_exits_2_opens_nothing_and_prints_no_value(host, tmp_path, args):
    s = tmp_path / "s.bin"
    s.write_bytes(cf.encode(1, 0, v=13.5, a_x=0.85, steer=6.5, gear=3, hazard=0))
    out = tmp_path / "never.ppm"
    rc, so, se = one_shot(host, *[s if a == "S" else out if a == "OUT" else a for a in args])
    assert rc == 2 and so == "" and se.startswith("qnx-cluster: "), (args, rc, so, se)
    assert not out.exists()
    for a in args:
        if a not in ("S", "OUT", "feed", "link", "shmem", "udp") and not a.startswith("-") and len(a) >= 3:
            assert a not in se, (a, se)


def _beside(edge: str, step: int) -> str:
    """The address one step outside a range's edge. Computed, not written: an address outside the documentation,
    private and loopback ranges is somebody's machine, and tests/test_no_real_identifiers.py refuses it in a file."""
    return str(ipaddress.IPv4Address(edge) + step)


# (address, accepted): feed.py's rule, an IPv4 literal in loopback (127.0.0.0/8) or RFC 1918, labelled by hand; each
# range's two edges, and the address just outside each edge.
ADDRESSES = [
    ("127.0.0.1", True), ("127.0.0.0", True), ("127.255.255.255", True), ("10.0.0.0", True), ("10.255.255.255", True),
    ("172.16.0.0", True), ("172.31.255.255", True), ("192.168.0.0", True), ("192.168.255.255", True),
    (_beside("127.0.0.0", -1), False), (_beside("127.255.255.255", 1), False), (_beside("10.0.0.0", -1), False),
    (_beside("10.255.255.255", 1), False), (_beside("172.16.0.0", -1), False), (_beside("172.31.255.255", 1), False),
    (_beside("192.168.0.0", -1), False), (_beside("192.168.255.255", 1), False),
    ("0.0.0.0", False), ("255.255.255.255", False), ("203.0.113.5", False),
    ("", False), ("127.0.0", False), ("127.0.0.1.1", False), ("127.0.0.01", False), ("127.00.0.1", False),
    ("0127.0.0.1", False), ("127.0.0.256", False), ("127.0.0.1000", False), ("127.0.0.1 ", False), (" 127.0.0.1", False),
    ("+127.0.0.1", False), ("127.0.0.-1", False), ("127..0.1", False), ("127.1", False), ("localhost", False),
    ("::1", False), ("127.0.0.1/8", False), ("127.0.0.1:7192", False), ("0x7f.0.0.1", False), ("127.0.0.1.", False),
    (".127.0.0.1", False), ("1270.0.0.1", False), ("127.0.0.1\n", False)]


@pytest.mark.parametrize("addr,ok", ADDRESSES, ids=["%d" % i for i in range(len(ADDRESSES))])
def test_bind_and_peer_take_feed_py_s_addresses_only(host, addr, ok):
    try:
        ip = ipaddress.IPv4Address(addr)
        py = any(ip in n for n in HOST_NETS)
    except ValueError:
        py = False
    assert py == ok, "the hand label is feed.py's rule"
    for args in (("--bind", addr, "--peer", "127.0.0.1"), ("--bind", "127.0.0.1", "--peer", addr)):
        rc, so, se = one_shot(host, "--source", "link", "--link", "udp", *args)
        if ok:
            assert (rc, so, se) == (1, "driver: open window 0x0\n", "qnx-cluster: the display cannot be opened\n"), args
        else:
            assert rc == 2 and so == "" and se.startswith("qnx-cluster: ") and (len(addr.strip()) < 3 or addr not in se), (
                args, rc, so, se)


def test_a_region_smaller_than_cl_link_shm_bytes_unaligned_or_none_exits_1_before_ready(host_o2):
    small = "qnx-cluster: the link's region is smaller than CL_LINK_SHM_BYTES or not 8-byte aligned\n"
    name = shm_name()
    try:
        # (size, skew, a NULL address with status 0, the line)
        for size, skew, null, want in ((SHM_BYTES - 1, False, False, small), (4096, True, False, small),
                                       (4096, False, True, small),
                                       (None, False, False, "qnx-cluster: the link's region cannot be attached\n")):
            if size is not None:
                with open("/dev/shm" + name, "wb") as f:
                    f.write(bytes(size))
            rc, so, se = one_shot(host_o2, *SHM, own=SMALL, shm=name if size is not None else None, skew=skew, null=null)
            assert (rc, so, se) == (1, "driver: open window 0x0\ndriver: region\n", want), (size, null, rc, so, se)
    finally:
        unlink(name)
    w = Writer(host_o2)
    try:
        a = Host(host_o2, *SHM, shm=w.name)
        rc, err = a.stop()
        assert rc == 0 and err == "" and a.lines[:3] == ["driver: open window 0x0", "driver: region", "qnx-cluster: ready"]
    finally:
        w.close()


# ============================================================ --source feed

@pytest.mark.parametrize("args", [(), ("--source", "feed")], ids=["default", "given"])
def test_the_source_is_the_feed_by_default_and_when_given(host_o2, tmp_path, args):
    frames = tmp_path / "frames"
    frames.mkdir()
    a = Host(host_o2, "--size", SMALL, *args, frames=frames)
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    seq = [0]

    def keep():
        seq[0] += 1
        sock.sendto(cf.encode(seq[0], 0, v=13.5, a_x=0.85, steer=6.5, gear=3, hazard=0), ("127.0.0.1", a.port))
    try:
        pump(0.5, keep)
        rc, err = a.stop(keep=keep)
    finally:
        a.kill()
        sock.close()
    assert rc == 0 and err == "", err
    assert a.lines[:2] == ["driver: open window 320x120", "qnx-cluster: ready"], a.lines
    assert golden("moving-d") in frames_of(frames)
    assert [ln for ln in a.lines if ln.startswith("qnx-cluster: accepted ")] and not [ln for ln in a.lines if "link" in ln]


# ============================================================ --source link: each golden on both forms

def test_shmem_each_golden_s_record_dumps_its_manifest_golden_at_1920x1080(host_o2, tmp_path):
    want = manifest()
    out = tmp_path / "d.ppm"
    w = Writer(host_o2)
    a = Host(host_o2, *SHM, "--dump", out, own=FULL, shm=w.name)
    try:
        assert hashlib.sha256(a.dump(out)).hexdigest() == want["no-data"], "nothing published yet: NO DATA"
        for name in GOLDENS:
            w.state(name)
            assert a.dump_until(out, want[name]), name
        rc, err = a.stop()
    finally:
        a.kill()
        w.close()
    assert rc == 0 and err == ""
    acc, rs, counts, foreign = link_counts(a.lines)
    assert acc >= len(GOLDENS) and rs == 0 and foreign == 0
    assert counts["same"] >= 1 and sum(counts.values()) == counts["same"] + counts["torn"] + counts["busy"], counts


def test_udp_each_golden_s_record_dumps_its_manifest_golden_at_1920x1080(host_o2, tmp_path):
    want = manifest()
    out = tmp_path / "d.ppm"
    a = Host(host_o2, *UDP, "--dump", out, own=FULL)
    s = Sender(a.link_port)
    try:
        assert hashlib.sha256(a.dump(out)).hexdigest() == want["no-data"], "nothing sent yet: NO DATA"
        for name in GOLDENS:
            s.name = name
            assert a.dump_until(out, want[name], keep=s.keep), name
        rc, err = a.stop(keep=s.keep)
    finally:
        a.kill()
        s.close()
    assert rc == 0 and err == ""
    acc, rs, counts, foreign = link_counts(a.lines)
    assert acc >= len(GOLDENS) and rs == 0 and foreign == 0 and sum(counts.values()) == 0, (acc, counts)


# ============================================================ --source link: the stale bound

@pytest.mark.parametrize("how", ["shm-stopped", "shm-killed", "udp-stopped"])
def test_the_writer_stopped_or_killed_draws_no_data_after_the_link_stale_bound_never_the_last_values(host_o2, tmp_path, how):
    frames, out = tmp_path / "frames", tmp_path / "d.ppm"
    frames.mkdir()
    w = Writer(host_o2) if how.startswith("shm") else None
    a = Host(host_o2, *(SHM if w else UDP), "--dump", out, frames=frames, shm=w.name if w else None)
    s = Sender(a.link_port)
    try:
        if w:
            w.state("moving-d")
            pump(0.5)
            if how == "shm-stopped":
                w.cmd("stop")
            else:
                w.kill()
        else:
            s.name = "moving-d"
            pump(0.5, s.keep)
        pump(2 * LINK_STALE_MS / 1000 + 0.5)
        assert a.dump(out) == golden("no-data")
        rc, err = a.stop()
    finally:
        a.kill()
        s.close()
        if w:
            w.close()
    assert rc == 0 and err == ""
    pix = frames_of(frames)
    last = max(i for i, f in enumerate(pix) if f == golden("moving-d"))
    assert pix[-1] == golden("no-data") and set(pix[last + 1:]) == {golden("no-data")}, "never the last values"
    assert link_counts(a.lines)[0] >= 1


def test_the_sigusr1_dump_is_the_state_after_its_own_link_tick(host_o2, tmp_path):
    """Frames a minute apart, so no frame's tick ages the state between the record and the dump."""
    frames, out = tmp_path / "frames", tmp_path / "d.ppm"
    frames.mkdir()
    a = Host(host_o2, *UDP, "--dump", out, period=60000, frames=frames)
    s = Sender(a.link_port)
    try:
        pump(0.2)
        s.send("moving-d")
        pump(2 * LINK_STALE_MS / 1000 + 0.5)
        assert a.dump(out) == golden("no-data"), "over CL_LINK_STALE_MS since the record: NO DATA at the dump's own tick"
        # no tick for over CL_LINK_STALE_MS more (the link's clock never goes back, so a receipt time read too early
        # would read as that last tick's), then a record dumped at once: it is aged from its own receipt
        pump(LINK_STALE_MS / 1000 + 0.3)
        s.send("set-speed")
        assert a.dump(out) == golden("set-speed"), "a record after the silence, dumped at once: aged from its own receipt"
        rc, err = a.stop()
    finally:
        a.kill()
        s.close()
    assert rc == 0 and err == ""
    assert frames_of(frames) == [golden("no-data")], "one frame only, before the records"
    assert link_counts(a.lines)[0] == 2


# ============================================================ --source link: what is refused or dropped

def _bad_records(seq: int):
    """One record per refusal rule, each of hazard-lit's state, so that one drawn would show: (name, bytes)."""
    good = record("hazard-lit", seq)
    return [("length", good[:71]), ("magic", patched(good, 0, b"QCS2")), ("version", patched(good, 4, b"\x02")),
            ("mode", patched(good, 5, b"\x02")), ("bits-reserved", patched(good, 6, bytes([good[6] | 0x40]))),
            ("reserved-nonzero", patched(good, 50, b"\x01")), ("range", patched(good, 24, (3001).to_bytes(4, "little"))),
            ("needle", patched(good, 40, (3001).to_bytes(4, "little"))), ("hazard", patched(good, 45, b"\x02"))]


def test_udp_refused_records_are_counted_by_their_rule_s_name_and_never_drawn(host_o2, tmp_path):
    frames = tmp_path / "frames"
    frames.mkdir()
    a = Host(host_o2, *UDP, frames=frames)
    s = Sender(a.link_port)
    try:
        s.name = "moving-d"
        pump(0.3, s.keep)
        bad = _bad_records(10 ** 6)
        for name, buf in bad:
            assert cl.refuse_reasons(buf)[:1] == [name], name
            s.send_raw(buf)
            pump(0.05, s.keep)
        longer = record("hazard-lit", 10 ** 6) + b"\0"      # a valid record and one byte more: its own length is judged
        assert cl.refuse_reasons(longer)[:1] == ["length"]
        s.send_raw(longer)
        pump(0.05, s.keep)
        s.send_raw(record("hazard-lit", 1))
        pump(0.3, s.keep)
        rc, err = a.stop()
    finally:
        a.kill()
        s.close()
    assert rc == 0 and err == ""
    pix = frames_of(frames)
    assert golden("moving-d") in pix and golden("hazard-lit") not in pix
    acc, rs, counts, foreign = link_counts(a.lines)
    want = {n: 0 for n in LINK_NAMES}
    for name, _b in bad:
        want[name] = 1
    want["length"] = 2
    want["order"] = 1
    assert counts == want and rs == 0 and foreign == 0 and acc >= 2, (counts, acc)


def test_shmem_a_refused_record_is_judged_once_counted_and_never_drawn(host_o2, tmp_path):
    frames = tmp_path / "frames"
    frames.mkdir()
    w = Writer(host_o2)
    a = Host(host_o2, *SHM, frames=frames, shm=w.name)
    try:
        w.state("moving-d")
        pump(0.3)
        w.cmd("raw " + patched(record("hazard-lit", 0), 5, b"\x02").hex())
        pump(2 * LINK_STALE_MS / 1000)
        rc, err = a.stop()
    finally:
        a.kill()
        w.close()
    assert rc == 0 and err == ""
    pix = frames_of(frames)
    assert golden("moving-d") in pix and golden("hazard-lit") not in pix and pix[-1] == golden("no-data")
    acc, _rs, counts, _f = link_counts(a.lines)
    assert counts["mode"] == 1 and acc >= 1, counts


def test_shmem_a_record_left_before_the_host_started_is_not_drawn_and_the_first_publish_after_is(host_o2, tmp_path):
    frames, out = tmp_path / "frames", tmp_path / "d.ppm"
    frames.mkdir()
    w = Writer(host_o2)
    try:
        w.state("hazard-lit")
        w.cmd("stop")
        a = Host(host_o2, *SHM, "--dump", out, frames=frames, shm=w.name)
        try:
            pump(0.3)
            assert a.dump(out) == golden("no-data"), "the record found at the start is seen, not drawn"
            w.state("moving-d")
            assert a.dump_until(out, hashlib.sha256(golden("moving-d")).hexdigest())
            rc, err = a.stop()
        finally:
            a.kill()
    finally:
        w.close()
    assert rc == 0 and err == ""
    assert golden("hazard-lit") not in frames_of(frames)
    assert link_counts(a.lines)[2]["same"] >= 1


def test_a_datagram_from_another_source_than_the_peer_or_to_another_address_is_never_drawn(host_o2, tmp_path):
    frames = tmp_path / "frames"
    frames.mkdir()
    a = Host(host_o2, "--source", "link", "--link", "udp", "--bind", "127.0.0.1", "--peer", "127.0.0.2", frames=frames)
    s = Sender(a.link_port, src="127.0.0.2")
    other = Sender(a.link_port, src="127.0.0.1", seq=10 ** 6)
    elsewhere = Sender(a.link_port, src="127.0.0.2", to="127.0.0.3", seq=10 ** 7)
    try:
        s.name = "moving-d"

        def keep():
            s.keep()
            other.send("hazard-lit")
            elsewhere.send("set-speed")
        pump(0.6, keep)
        rc, err = a.stop()
    finally:
        a.kill()
        for x in (s, other, elsewhere):
            x.close()
    assert rc == 0 and err == ""
    pix = frames_of(frames)
    assert golden("moving-d") in pix and golden("hazard-lit") not in pix and golden("set-speed") not in pix
    acc, _rs, counts, foreign = link_counts(a.lines)
    assert foreign >= 5 and foreign <= other.seq - 10 ** 6 and sum(counts.values()) == 0 and acc >= 5, (foreign, acc)


def drain_run(exe, peer, lines):
    r = subprocess.run([exe, "linkdrain", peer], input="".join(ln + "\n" for ln in lines), capture_output=True,
                       text=True, timeout=120)
    assert r.returncode == 0 and r.stderr == "", (r.returncode, r.stderr)
    out = r.stdout.split("\n")
    assert out[-1] == "" and len(out) == len(lines) + 1, r.stdout[-300:]
    return [ln for ln, cmd in zip(out, lines) if cmd == "drain"]


def test_each_pass_of_the_link_drain_reads_at_most_drain_max_and_none_once_the_stop_flag_is_set(host):
    n = 2 * DRAIN_MAX + 9
    lines = ["send 127.0.0.1 " + record("moving-d", s).hex() for s in range(1, n + 1)] + ["drain"] * 4
    lines += ["stop 1"] + ["send 127.0.0.1 " + record("moving-d", s).hex() for s in range(n + 1, n + 4)] + ["drain"] * 2
    lines += ["stop 0", "drain", "drain"]
    assert drain_run(host, "127.0.0.1", lines) == [
        "%d %d 0" % (DRAIN_MAX, DRAIN_MAX), "%d %d 0" % (DRAIN_MAX, 2 * DRAIN_MAX), "9 %d 0" % n, "0 %d 0" % n,
        "0 %d 0" % n, "0 %d 0" % n, "3 %d 0" % (n + 3), "0 %d 0" % (n + 3)]


def test_the_link_drain_drops_and_counts_a_datagram_from_another_source_before_the_link_sees_it(host):
    lines = ["send 127.0.0.2 " + record("moving-d", 5).hex(), "send 127.0.0.1 " + record("moving-d", 6).hex(),
             "send 127.0.0.3 " + record("moving-d", 7).hex(), "send 127.0.0.1 " + record("moving-d", 7).hex(),
             "send 127.0.0.1 " + record("moving-d", 7).hex(), "drain", "drain"]
    assert drain_run(host, "127.0.0.1", lines) == ["5 2 2", "0 2 2"], "two foreign, two accepted, one order refusal"
    assert drain_run(host, "127.0.0.2", lines) == ["5 1 4", "0 1 4"], "the peer is --peer's address alone"


def test_the_shmem_source_opens_no_socket_and_the_udp_source_one(host_o2):
    w = Writer(host_o2)
    try:
        for args, shm, want in ((SHM, w.name, 0), (UDP, None, 1)):
            a = Host(host_o2, *args, shm=shm)
            try:
                assert a.sockets() == want, args
                rc, err = a.stop(sig=signal.SIGINT)
            finally:
                a.kill()
            assert rc == 0 and err == "" and len([ln for ln in a.lines if ln.startswith("qnx-cluster: link ")]) == 1
    finally:
        w.close()


# ============================================================ the loops sleep

POLLS_MAX = 10  # design bound: a loop that sleeps until the next frame polls a few times in a minute-long period


@pytest.fixture(scope="module")
def host_polls(tmp_path_factory):
    """The -O2 build with every poll() counted (a link-time wrap; fortification off, so each call reaches it)."""
    return build_host(_gcc(), tmp_path_factory.mktemp("clhost-polls"), "-O2", "-U_FORTIFY_SOURCE", "-DDRV_COUNT_POLL",
                      "-Wl,--wrap=poll")


@pytest.mark.parametrize("how", ["shm", "udp", "feed"])
def test_each_loop_sleeps_in_poll_until_the_next_frame_and_never_spins(host_polls, how):
    """Frames a minute apart and nothing sent for a second: one frame, then poll() waits until the stop."""
    w = Writer(host_polls) if how == "shm" else None
    try:
        a = Host(host_polls, *(SHM if w else UDP if how == "udp" else ()), period=60000, shm=w.name if w else None)
        try:
            pump(1.0)
            rc, err = a.stop()
        finally:
            a.kill()
    finally:
        if w:
            w.close()
    assert rc == 0 and err == ""
    polls = [int(ln.split()[-1]) for ln in a.lines if re.match(r"driver: polls \d+$", ln)]
    assert len(polls) == 1 and 1 <= polls[0] <= POLLS_MAX, (how, polls)


# ============================================================ the region's attach, as text

def test_qnx_cluster_c_judges_the_attach_failed_unless_0_and_names_each_failed_step_on_its_own_line():
    body = _function("qnx_cluster.c", "open_region", strings=True)
    code = re.sub(r'"(?:\\.|[^"\\])*"', '""', body)
    attach = re.search(r"hyp_shm_attach_ext\s*\((?:[^()]|\([^()]*\))*\)\s*(\S+)\s*(\S+)", code)
    assert attach and attach.groups() == ("!=", "0)"), "a failure under either return convention: success is 0"
    lines = re.findall(r'fail\("([^"]*)"\)', body)
    assert lines == ["the link's region: hyp_shm_create failed", "the link's region: hyp_shm_attach_ext failed",
                     "the link's region: hyp_shm_data gave no address"], lines
