"""Instrument cluster guest: qnx-cluster-guest, the QNX guest's half of the cluster link (sdv/cluster).

What is tested, and how, on Linux with no QNX SDP:

- The source, read as text: cl_guest.c and cl_guest.h include C99, POSIX and the cluster's own headers only (cl_app.h
  not among them); qnx_cl_guest.c alone includes <qvm/guest_shm.h>; no file of the guest names Screen or includes a
  header of monitor.c's; CLOCK_MONOTONIC is the only clock and the guest's C is integer only; the design values are
  cl_guest.h's (the period 40, the drain bound 64, the region cl-qcs1 of one page); the drain loop is bounded and checks
  the stop flag; qnx_cl_guest.c's main hands cl_guest_main every address at the feed's port 7190, the link's port 7192
  and the period, and its factory is the one the monitor guest's code uses, at 0x1c050000, named by the header's own
  names (none of them redefined here); sdv/cluster holds no binary.
- cl_guest.c built here with gcc (the design's flags with no warning, and -Werror -Wpedantic at -O0 and -O2),
  behind a platform this file's C driver writes in place of qnx_cl_guest.c: the region a POSIX shared-memory object,
  loopback addresses and ephemeral ports (never 7190 or 7192), the same command line as on the Pi:
  - the command line: every refusal (an unknown word, --link not shmem or udp, udp without --to, --to with shmem, an
    address that is not an IPv4 literal in loopback or RFC 1918, an option twice or without its value) exits 2, opens
    no region and prints no argument's value; each address range's ends are taken. These runs are of a build whose
    clock fails before the first publish and whose sends leave no host, so nothing is sent to any address they name;
  - the drain, one pass at a time: at most CL_GUEST_DRAIN_MAX datagrams, none once the stop flag is set, each stepped
    with its own length;
  - the shmem form, the default (no --link): a record each period read by the link's reader (cl_link_rx_shm), NO DATA
    while no feed comes, live states while one does, and NO DATA again after the feed falls silent, each record's
    mono_ms held as the UDP form's are; a region smaller than CL_LINK_SHM_BYTES exits 1;
  - the UDP form: one CL_LINK_BYTES datagram per period to --to at the link port, the seq from 1 and up by 1, each one
    the link's reader (cllink.LinkRx.udp) accepts, the same states; the count of records over the drive and their median
    spacing within wide margins of the period on both sides, and each record's mono_ms never falling and inside the
    test's own CLOCK_MONOTONIC in ms before the start and after the stop;
  - the loop, under link-time wraps of poll() and recv: with no feed no poll() has a timeout of 0 and there are a few
    calls per publish at most; a flood that outruns the drain (each datagram taken made slow) starves neither the
    publishes nor the stop; a receive that fails with EIO ends the loop with exit 1 after the counts line; a
    platform's period outside 1..60000 exits 1 before anything opens; the UDP link socket is
    non-blocking (read as text); qnx_cl_guest.c hands on the region's size asked for and says so (read as text);
  - feed.py play (a short play file written here, simulated values) -> cl_guest_main -> the link's reader on both forms:
    the play's states in order, then NO DATA;
  - --selftest on both forms: the moving-d golden's state in every record, live after many CL_STALE_MS, with the feed's
    port held by another socket (no feed socket is opened), and its dumps (cl_dump_ppm, drawn here from the state read)
    equal to the moving-d golden and the 1920 x 1080 manifest's moving-d;
  - the lines: "qnx-cluster-guest: ready"; SIGTERM and SIGINT end it with exit 0 and one counts line, the drop names
    cluster-sim's; a feed port that cannot be bound exits 1.
- guest.mk, with make: `make -n -f guest.mk qnx-cluster-guest` names qcc -Vgcc_ntoaarch64le with the design's
  flags, the guest's sources and -lsocket -lm, writing to OUT; the target stops before any compiler without the SDP's
  environment; an OUT inside the repository is refused (the Makefile's guard, which guest.mk includes); the default goal
  is still cluster-sim; guest.mk holds the one target.

Nothing here is a result: the values are simulated vehicle values a datagram can carry, and every number is a
design value of sdv/cluster.

What this does NOT show: that qnx-cluster-guest builds (the qcc build runs on the PC with the SDP, never in CI) or runs
on QNX; the factory, the region's layout (its data after a control page), its caching attributes or a host's attach to
it under the QNX Hypervisor (qnx_cl_guest.c is read here, never run); the guest under the hypervisor's virtio-net; the
host's drawing or the two together; any timing (the sleeps are margins, not figures); and any safety property: the
cluster judges nothing, and the link's checks are input validation, not integrity protection.

The C half needs gcc on Linux (WSL Ubuntu-24.04 or CI's tooling job), and the guest.mk tests make as well; without them
those tests skip, and under SDV_REQUIRE_GEN=1 they fail instead. The sanitizer build alone skips where gcc does not
link and run it, under SDV_REQUIRE_GEN=1 too. The socket, shared-memory and signal tests also need Linux.
"""
import dataclasses
import hashlib
import json
import os
import re
import select
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
CLUSTER = REPO / "sdv" / "cluster"
RENDER = HERE / "fixtures" / "cluster" / "render"
MANIFEST = RENDER / "manifest-1920x1080.sha256"
FEED = CLUSTER / "feed.py"
REQUIRE_ENV = "SDV_REQUIRE_GEN"

_saved = sys.dont_write_bytecode
sys.dont_write_bytecode = True
if str(CLUSTER) not in sys.path:
    sys.path.insert(0, str(CLUSTER))
import clfeed as cf  # noqa: E402
import cllink as cl  # noqa: E402

sys.dont_write_bytecode = _saved

GUEST_FILES = ("cl_guest.h", "cl_guest.c", "qnx_cl_guest.c", "guest.mk")
PERIOD_MS = 40          # design values: cl_guest.h's CL_GUEST_PERIOD_MS and CL_GUEST_DRAIN_MAX
DRAIN_MAX = 64
REGION = "cl-qcs1"      # the region's name and size in pages
REGION_PAGES = 1
FACTORY = "0x1c050000"  # the vdev shmem location of the monitor guest's code
STALE_MS = 500          # cl_step.h's CL_STALE_MS
FEED_PORT = 7190        # cl_feed.h's CL_FEED_PORT
LINK_PORT = 7192        # cl_link.h's CL_LINK_PORT
TEST_PERIOD = 20        # the tests' frame period: a design value of this file
FEED_ADDR = "127.0.0.2"  # the test platform's feed address: the guest binds it alone, not every loopback address
DROP_ORDER = ("length", "magic", "version", "flags-reserved", "reserved-nonzero", "absent-nonzero",
              "age-without-periodic", "not-finite", "hazard-range", "seq-zero", "order")   # cluster-sim's names

MONITOR_HEADERS = {"frame.h", "frame_io.h", "shm_chan.h", "shm_map.h", "vss_contract.h", "vss_profiles.h", "vss_ctl.h",
                   "console_io.h", "ivshm_client.h"}
POSIX_HEADERS = {"<arpa/inet.h>", "<errno.h>", "<fcntl.h>", "<netinet/in.h>", "<poll.h>", "<signal.h>", "<stddef.h>",
                 "<stdint.h>", "<stdio.h>", "<stdlib.h>", "<string.h>", "<sys/socket.h>", "<sys/types.h>", "<time.h>",
                 "<unistd.h>"}
OWN_HEADERS = {'"cl_guest.h"', '"cl_step.h"', '"cl_feed.h"', '"cl_link.h"', '"cl_state.h"'}

MOVING = dict(v=13.5, a_x=0.85, steer=6.5, gear=3, hazard=0)           # test_sdv_cluster_qnx.py's DUMP_GOLDENS
REVERSING = dict(v=-1.75, a_x=-0.4, steer=-12.0, gear=-1, hazard=0)


def dg(seq=1, **slots):
    return cf.encode(seq, 0, **slots)


def expected(slots):
    """The cl_state cl_state_from_feed makes of a datagram with these slots, as cllink's State."""
    s = cf.state_from_feed(cf.decode(dg(**slots)))
    return cl.State(present=tuple(int(x) for x in s.present), fresh=tuple(int(x) for x in s.fresh),
                    speed_kmh10=s.speed_kmh10, ctl_kmh10=s.ctl_kmh10, ax_cms2=s.ax_cms2, steer_d10=s.steer_d10,
                    gear=s.gear, hazard=s.hazard, needle_kmh10=s.needle_kmh10, mode=s.mode)


MOVING_STATE = expected(MOVING)
REVERSING_STATE = expected(REVERSING)


def golden(name):
    return (RENDER / (name + ".ppm")).read_bytes()


def manifest():
    return {m.group(2): m.group(1) for m in re.finditer(r"(?m)^([0-9a-f]{64})  ([a-z-]+)-1920x1080\.ppm$",
                                                         MANIFEST.read_text(encoding="ascii"))}


def _text(name):
    return (CLUSTER / name).read_text(encoding="ascii")


def _code(name, strings=False):
    """A C file without its comments and, unless strings, its string literals."""
    text = re.sub(r"/\*.*?\*/", " ", _text(name), flags=re.S)
    return text if strings else re.sub(r'"(?:\\.|[^"\\])*"', '""', text)


def _includes(name):
    return set(re.findall(r'^\s*#\s*include\s+(\S+)', _text(name), re.M))


def _function(name, fn, strings=False):
    """The body of fn in a C file, from its opening brace to the closing one in column 0."""
    m = re.search(r"^\w[\w \t*]*\b%s\([^)]*\)\s*\{(.*?)^\}" % re.escape(fn), _code(name, strings), re.S | re.M)
    assert m, fn
    return m.group(1)


def _flat(name, fn, strings=False):
    return re.sub(r"\s+", " ", _function(name, fn, strings))


# ============================================================ the source

def test_the_design_values_are_cl_guest_h_s_and_it_does_not_include_cl_app_h():
    text = _text("cl_guest.h")
    for name, value in (("CL_GUEST_PERIOD_MS", PERIOD_MS), ("CL_GUEST_DRAIN_MAX", DRAIN_MAX),
                        ("CL_GUEST_REGION_PAGES", REGION_PAGES)):
        assert re.search(r"^#define %s %d\b" % (name, value), text, re.M), name
    assert re.search(r'^#define CL_GUEST_REGION "%s"' % REGION, text, re.M)
    for name in GUEST_FILES[:3]:
        assert "cl_app.h" not in _includes(name) and "CL_APP_" not in _code(name), name


def test_the_portable_half_includes_c99_posix_and_the_cluster_s_own_headers_only():
    for name in ("cl_guest.c", "cl_guest.h"):
        incs = _includes(name)
        assert incs and incs <= POSIX_HEADERS | OWN_HEADERS, (name, sorted(incs - POSIX_HEADERS - OWN_HEADERS))
    assert {'"cl_guest.h"', '"cl_step.h"', '"cl_link.h"'} <= _includes("cl_guest.c")


def test_qnx_cl_guest_c_alone_includes_the_factory_header():
    incs = _includes("qnx_cl_guest.c")
    assert "<qvm/guest_shm.h>" in incs and '"cl_guest.h"' in incs
    assert incs <= {"<qvm/guest_shm.h>", "<sys/mman.h>"} | POSIX_HEADERS | OWN_HEADERS, incs
    for p in sorted(CLUSTER.iterdir()):
        if p.suffix in (".c", ".h") and p.name != "qnx_cl_guest.c":
            assert "qvm/" not in p.read_text(encoding="ascii") and "guest_shm" not in _code(p.name), p.name
    for name in ("cl_guest.c", "cl_guest.h"):
        assert "hyp_shm" not in _code(name) and "mmap" not in _code(name), name


def test_no_file_of_the_guest_names_screen_or_a_header_of_monitor_c_s():
    for name in GUEST_FILES:
        text = _text(name)
        assert "<screen/" not in text and not re.search(r"\bscreen_\w+|\bSCREEN_\w+", text), name
        assert "ipc-test" not in text, name
    for name in GUEST_FILES[:3]:
        assert "monitor" not in _code(name), name
        names = {Path(i.strip('<>"')).name for i in _includes(name)}
        assert not names & MONITOR_HEADERS, (name, names & MONITOR_HEADERS)


def test_the_guest_reads_clock_monotonic_only_and_is_integer_only():
    for name in GUEST_FILES[:3]:
        code = _code(name)
        assert not re.search(r"\b(float|double)\b|<math\.h>|\b\d+\.\d*f?\b|\b\d+e\d+\b", code), name
        assert not re.search(r"\b(gettimeofday|time|clock|sleep|usleep|nanosleep)\s*\(|CLOCK_REALTIME", code), name
    assert re.findall(r"clock_gettime\s*\(\s*(\w+)", _code("cl_guest.c")) == ["CLOCK_MONOTONIC"]
    assert "clock_gettime" not in _code("qnx_cl_guest.c")


def test_the_drain_loop_checks_the_stop_flag_and_is_bounded_and_steps_each_datagram_by_its_length():
    body = _function("cl_guest.c", "cl_guest_drain")
    loops = re.findall(r"\b(?:while|for)\s*\(([^{;]*(?:;[^{;]*;[^{]*)?)\)\s*\{", body)
    assert len(loops) == 1, loops
    assert "CL_GUEST_DRAIN_MAX" in loops[0] and re.search(r"!\s*\*\s*stop\b", loops[0]), loops[0]
    assert re.search(r"r\s*=\s*peer \? recvfrom\([^;]*\) : recv\(", body), "no source is looked at without a peer"
    assert body.index("(*foreign)++") < body.index("cl_feed_step("), "a foreign datagram never reaches the step"
    assert re.search(r"cl_feed_step\(ctx,\s*now\s*-\s*start_ms,\s*buf,\s*\(size_t\)r\)", body), "its own length"


def test_qnx_main_hands_every_address_the_feed_s_port_the_link_s_port_and_the_period():
    main = _function("qnx_cl_guest.c", "main")
    for field, value in (("feed_addr", "INADDR_ANY"), ("feed_port", "CL_FEED_PORT"), ("link_port", "CL_LINK_PORT"),
                         ("period_ms", "CL_GUEST_PERIOD_MS"), ("open_region", "open_region")):
        assert re.search(r"\.%s\s*=\s*%s\s*;" % (field, value), main), field
    assert re.search(r"return\s+cl_guest_main\(\s*argc\s*,\s*argv\s*,", main)
    assert re.search(r"#define CL_FEED_PORT %d\b" % FEED_PORT, _text("cl_feed.h"))
    assert re.search(r"#define CL_LINK_PORT %d\b" % LINK_PORT, _text("cl_link.h"))


def test_the_factory_is_the_monitor_guest_s_and_is_named_by_its_header_s_names():
    """Read as text, as nothing here runs on QNX: the factory's address is the .qvmconf's, its registers are the
    header's struct (never redefined here), the region is CL_GUEST_REGION of CL_GUEST_REGION_PAGES, created by the
    header's call after its name is written, its status checked against GSS_OK and its signature against the header's."""
    code = _code("qnx_cl_guest.c")
    assert re.search(r"#define \w+ %su?\b" % FACTORY, code, re.I), "the factory's address"
    for name in ("struct guest_shm_factory", "GUEST_SHM_SIGNATURE", "GUEST_SHM_MAX_NAME", "GSS_OK", "CL_GUEST_REGION",
                 "CL_GUEST_REGION_PAGES", "mmap_device_memory"):
        assert name in code, name
    assert not re.search(r"struct guest_shm_\w+\s*\{", code), "the header's struct, not a copy"
    assert not re.search(r"#define\s+(GUEST_SHM_|GSS_|PCI_)", code), "the header's constants, not copies"
    opened = _flat("qnx_cl_guest.c", "open_region")
    assert re.search(r"guest_shm_create\(\s*f\s*,\s*CL_GUEST_REGION_PAGES\s*\)", opened)
    assert opened.index("->name") < opened.index("guest_shm_create(") < opened.index("GSS_OK")
    assert opened.index("GUEST_SHM_SIGNATURE") < opened.index("guest_shm_create(")


def test_sdv_cluster_holds_the_guest_s_files_and_no_binary_or_object():
    names = {p.name for p in CLUSTER.iterdir()}
    assert set(GUEST_FILES) <= names and "__init__.py" not in names
    assert not names & {"qnx-cluster-guest", "qnx-cluster", "cluster-sim", "out", "build"}, names
    assert not [n for n in names if n.endswith((".o", ".so", ".a", ".bin", ".ppm", ".map", ".lst", ".exe"))]
    for p in sorted(CLUSTER.iterdir()):
        if p.is_file():
            assert b"\0" not in p.read_bytes(), p.name


def test_guest_files_and_this_one_are_ascii_with_lf_only():
    for p in [CLUSTER / n for n in GUEST_FILES] + [CLUSTER / "README.md", Path(__file__)]:
        data = p.read_bytes()
        assert b"\r" not in data, p.name
        if p.name != "README.md":
            data.decode("ascii")


def _sections(text):
    out = []
    for ln in text.split("\n"):
        if ln.startswith("## "):
            out.append((ln[3:], []))
        elif out:
            out[-1][1].append(ln)
    return out


def test_the_readme_lists_the_guest_s_files_after_the_renderer_and_its_section_before_the_feed_step():
    text = (CLUSTER / "README.md").read_text(encoding="utf-8")
    rows = [ln for ln in text.split("## ", 1)[0].rstrip("\n").split("\n") if ln.startswith("| `")]
    at = next(i for i, ln in enumerate(rows) if ln.startswith("| `cl_render.h`, `cl_render.c` |"))
    assert rows[at + 1].startswith("| `cl_guest.h`, `cl_guest.c` |"), rows[at + 1]
    assert rows[at + 2].startswith("| `qnx_cl_guest.c` |") and rows[at + 3].startswith("| `guest.mk` |")
    heads = [h for h, _b in _sections(text)]
    i = heads.index("The guest: qnx-cluster-guest")
    assert heads[i + 1] == "The feed step and cluster-sim", heads


def test_the_readme_states_the_guest_s_rules_and_what_its_tests_do_not_show():
    text = (CLUSTER / "README.md").read_text(encoding="utf-8")
    words = " ".join(" ".join(dict(_sections(text))["The guest: qnx-cluster-guest"]).split())
    for rule in ("`qnx-cluster-guest [--link shmem|udp] [--to ADDR] [--selftest]`", "shmem by default",
                 "port 7190", "`CL_GUEST_DRAIN_MAX` (64)", "`CL_GUEST_PERIOD_MS` (40)", "`cl_tick`",
                 "`cl_link_shm_publish`", "`cl-qcs1`", "`0x1c050000`", "`qvm/guest_shm.h`", "port 7192",
                 "the seq from 1", "CLOCK_MONOTONIC", "NO DATA", "`--selftest`", "moving-d",
                 "`qnx-cluster-guest: ready`", "exits 2, opens nothing", "no argument's value is printed",
                 "SIGTERM or SIGINT", "`make -f guest.mk qnx-cluster-guest OUT=DIR`", "`qcc -Vgcc_ntoaarch64le`",
                 "`-lsocket -lm`", "is never committed", "the guest draws nothing", "tests/test_sdv_cluster_guest.py",
                 "What these tests do not show", "not checked"):
        assert rule in words, rule
    table = text.split("## ", 1)[0]
    for name in GUEST_FILES:
        assert "`%s`" % name in table, name


# ============================================================ the C build

CFLAGS = ("-std=c99", "-Wall", "-Wextra", "-ffp-contract=off")       # the design's
STRICT = ("-Werror", "-Wpedantic")
SAN = ("-O1", "-fsanitize=address,undefined", "-fno-sanitize-recover=all")
# Every live build: a sendto outside 127/8 is refused by the driver, so nothing can leave the host. The clock wrap
# is inert while DRV_CLOCK_FAIL_FILE is unset.
SEND_WRAP = ("-DWRAPS", "-Wl,--wrap=clock_gettime,--wrap=sendto")

# The tests' qnx-cluster-guest: cl_guest_main behind a platform written here, in place of qnx_cl_guest.c.
#   drv guest FEED_PORT LINK_PORT PERIOD_MS [qnx-cluster-guest's arguments]
#       cl_guest_main with the feed socket on 127.0.0.2:FEED_PORT, the UDP form's link port LINK_PORT and frames each
#       PERIOD_MS. The region: the POSIX shared-memory object named by DRV_SHM, made DRV_SHM_BYTES long (default one
#       page); opening it prints "driver: region NAME" with the name cl_guest_main asked for.
#       With -DWRAPS and -Wl,--wrap=clock_gettime,--wrap=sendto: any clock fails (EIO) while the file
#       DRV_CLOCK_FAIL_FILE names exists, and a send to an address outside loopback fails (ENETUNREACH).
#       With -DWRAP_LOOP and -Wl,--wrap=poll,--wrap=recv: each datagram received costs DRV_RECV_NAP_US microseconds
#       when that is set, any recv fails (EIO) while the file DRV_RECV_FAIL_FILE names exists, and once cl_guest_main
#       returns "polls N zero N" (every poll() and those with timeout 0) is written to the file DRV_POLL_FILE names,
#       when that is set.
#   drv drain
#       one socket on loopback and cl_guest_drain on it, from stdin: "send HEX" sends a datagram to it, "stop V" sets
#       the stop flag, "drain" runs one pass and prints how many it read and the step's accepted count.
#   drv shmread NAME POLL_MS
#       the link's reader on the object NAME (waited for): cl_link_rx_shm each POLL_MS on CLOCK_MONOTONIC, a line per
#       record taken: "rec MODE PRESENT FRESH SPEED CTL AX STEER GEAR HAZARD NEEDLE MONO_MS" (the bits b0 first). From
#       stdin: "dump PATH W H" writes cl_dump_ppm of the last state taken and prints "dumped"; "quit" prints
#       "reader: taken N" and ends.
DRIVER_C = r"""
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
#include <time.h>
#include <unistd.h>

#include "cl_feed.h"
#include "cl_guest.h"
#include "cl_link.h"
#include "cl_render.h"
#include "cl_step.h"

static void nap(long ms)
{
	struct timespec t, left;

	t.tv_sec = ms / 1000;
	t.tv_nsec = (ms % 1000) * 1000000L;
	while (nanosleep(&t, &left) != 0 && errno == EINTR)
		t = left;
}

#ifdef WRAPS
int __real_clock_gettime(clockid_t id, struct timespec *ts);
int __wrap_clock_gettime(clockid_t id, struct timespec *ts);
ssize_t __real_sendto(int fd, const void *buf, size_t len, int flags, const struct sockaddr *to, socklen_t tolen);
ssize_t __wrap_sendto(int fd, const void *buf, size_t len, int flags, const struct sockaddr *to, socklen_t tolen);

/* Any clock fails while the file DRV_CLOCK_FAIL_FILE names exists. */
int __wrap_clock_gettime(clockid_t id, struct timespec *ts)
{
	const char *path = getenv("DRV_CLOCK_FAIL_FILE");

	if (path && access(path, F_OK) == 0) {
		errno = EIO;
		return -1;
	}
	return __real_clock_gettime(id, ts);
}

/* Nothing leaves the host: a send to an address outside loopback fails (ENETUNREACH) and says so. */
ssize_t __wrap_sendto(int fd, const void *buf, size_t len, int flags, const struct sockaddr *to, socklen_t tolen)
{
	const struct sockaddr_in *in = (const struct sockaddr_in *)(const void *)to;

	if (!to || to->sa_family != AF_INET || (ntohl(in->sin_addr.s_addr) >> 24) != 127u) {
		fprintf(stderr, "driver: a send outside loopback refused\n");
		errno = ENETUNREACH;
		return -1;
	}
	return __real_sendto(fd, buf, len, flags, to, tolen);
}
#endif

#ifdef WRAP_LOOP
int __real_poll(struct pollfd *fds, nfds_t nfds, int timeout);
int __wrap_poll(struct pollfd *fds, nfds_t nfds, int timeout);
ssize_t __real_recv(int fd, void *buf, size_t len, int flags);
ssize_t __wrap_recv(int fd, void *buf, size_t len, int flags);

static unsigned long long polls, polls_zero;

/* Counts each poll() and each one that may not wait. */
int __wrap_poll(struct pollfd *fds, nfds_t nfds, int timeout)
{
	polls++;
	if (timeout == 0)
		polls_zero++;
	return __real_poll(fds, nfds, timeout);
}

/*
 * Each datagram taken costs DRV_RECV_NAP_US microseconds, so a sender can outrun the drain; any recv fails (EIO) while
 * the file DRV_RECV_FAIL_FILE names exists.
 */
ssize_t __wrap_recv(int fd, void *buf, size_t len, int flags)
{
	const char *us = getenv("DRV_RECV_NAP_US");
	const char *fail = getenv("DRV_RECV_FAIL_FILE");
	ssize_t r;
	int saved;

	if (fail && access(fail, F_OK) == 0) {
		errno = EIO;
		return -1;
	}
	r = __real_recv(fd, buf, len, flags);
	saved = errno;

	if (r >= 0 && us) {
		struct timespec t, left;
		long n = atol(us);

		t.tv_sec = n / 1000000L;
		t.tv_nsec = (n % 1000000L) * 1000L;
		while (nanosleep(&t, &left) != 0 && errno == EINTR)
			t = left;
	}
	errno = saved;
	return r;
}

/* "polls N zero N" into the file DRV_POLL_FILE names, once cl_guest_main has returned. */
static void report_polls(void)
{
	const char *path = getenv("DRV_POLL_FILE");
	FILE *f;

	if (!path)
		return;
	f = fopen(path, "w");
	if (f) {
		fprintf(f, "polls %llu zero %llu\n", polls, polls_zero);
		fclose(f);
	}
}
#endif

static int drv_open_region(const char *name, void **data, size_t *bytes)
{
	const char *shm = getenv("DRV_SHM");
	const char *size = getenv("DRV_SHM_BYTES");
	size_t n = size ? (size_t)strtoul(size, NULL, 10) : 4096;
	void *p;
	int fd;

	printf("driver: region %s\n", name);
	fflush(stdout);
	if (!shm) {
		fprintf(stderr, "driver: no DRV_SHM\n");
		return -1;
	}
	fd = shm_open(shm, O_CREAT | O_RDWR, 0600);
	if (fd < 0 || ftruncate(fd, (off_t)n) != 0) {
		fprintf(stderr, "driver: the region cannot be made\n");
		return -1;
	}
	p = mmap(NULL, n, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
	close(fd);
	if (p == MAP_FAILED) {
		fprintf(stderr, "driver: the region cannot be mapped\n");
		return -1;
	}
	*data = p;
	*bytes = n;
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
		} else if (strcmp(line, "drain\n") == 0) {
			int n = cl_guest_drain(rx, &ctx, buf, sizeof buf, 0, &stop, 0, NULL);

			printf("%d %llu\n", n, (unsigned long long)ctx.accepted);
		} else {
			return 95;
		}
		fflush(stdout);
	}
	return 0;
}

static uint64_t now_ms(void)
{
	struct timespec ts;

	clock_gettime(CLOCK_MONOTONIC, &ts);
	return (uint64_t)ts.tv_sec * 1000u + (uint64_t)ts.tv_nsec / 1000000u;
}

static void bits(const uint8_t *v, char *out)
{
	int s;

	for (s = 0; s < CL_SLOT_COUNT; s++)
		out[s] = v[s] ? '1' : '0';
	out[CL_SLOT_COUNT] = '\0';
}

static int command(char *line, const cl_state *last)
{
	char path[4096];
	int w, h, r;
	FILE *f;

	if (strcmp(line, "quit") == 0)
		return 1;
	if (sscanf(line, "dump %4095s %d %d", path, &w, &h) != 3)
		return -1;
	f = fopen(path, "wb");
	if (!f)
		return -1;
	r = cl_dump_ppm(f, last, w, h);
	if (fclose(f) != 0 || r != 0)
		return -1;
	printf("dumped\n");
	fflush(stdout);
	return 0;
}

static int shmread_mode(const char *name, int poll_ms)
{
	static char in[8192];
	size_t have = 0;
	struct pollfd pfd;
	struct stat sb;
	cl_link_rx rx;
	cl_state last;
	unsigned long long taken = 0;
	void *region;
	int fd = -1, i;

	for (i = 0; i < 4000 && fd < 0; i++) {
		fd = shm_open(name, O_RDONLY, 0);
		if (fd < 0)
			nap(5);
	}
	if (fd < 0 || fstat(fd, &sb) != 0 || sb.st_size < (off_t)CL_LINK_SHM_BYTES)
		return 90;
	region = mmap(NULL, CL_LINK_SHM_BYTES, PROT_READ, MAP_SHARED, fd, 0);
	close(fd);
	if (region == MAP_FAILED)
		return 91;
	cl_link_rx_init(&rx);
	memset(&last, 0, sizeof last);
	printf("reader: ready\n");
	fflush(stdout);
	pfd.fd = 0;
	pfd.events = POLLIN;
	for (;;) {
		int r = poll(&pfd, 1, poll_ms);
		char *nl;

		if (r < 0 && errno != EINTR)
			return 92;
		if (cl_link_rx_shm(&rx, now_ms(), region) == CL_LINK_OK) {
			char p[CL_SLOT_COUNT + 1], f[CL_SLOT_COUNT + 1];

			last = rx.state;
			taken++;
			bits(last.present, p);
			bits(last.fresh, f);
			printf("rec %d %s %s %ld %ld ", (int)last.mode, p, f, (long)last.speed_kmh10, (long)last.ctl_kmh10);
			printf("%ld %ld %d ", (long)last.ax_cms2, (long)last.steer_d10, (int)last.gear);
			printf("%d %ld %llu\n", (int)last.hazard, (long)last.needle_kmh10, (unsigned long long)rx.held.mono_ms);
			fflush(stdout);
		}
		if (r > 0 && (pfd.revents & (POLLIN | POLLHUP))) {
			ssize_t got = read(0, in + have, sizeof in - 1 - have);

			if (got <= 0)
				break;
			have += (size_t)got;
			while ((nl = memchr(in, '\n', have)) != NULL) {
				int c;

				*nl = '\0';
				c = command(in, &last);
				have -= (size_t)(nl + 1 - in);
				memmove(in, nl + 1, have);
				if (c < 0)
					return 93;
				if (c > 0) {
					printf("reader: taken %llu\n", taken);
					return 0;
				}
			}
		}
	}
	printf("reader: taken %llu\n", taken);
	return 0;
}

int main(int argc, char **argv)
{
	static char name[] = "qnx-cluster-guest";
	cl_guest_platform p;
	char *args[64];
	int i, n, rc;

	if (argc == 2 && strcmp(argv[1], "drain") == 0)
		return drain_mode();
	if (argc == 4 && strcmp(argv[1], "shmread") == 0)
		return shmread_mode(argv[2], atoi(argv[3]));
	if (argc < 5 || argc > 60 || strcmp(argv[1], "guest") != 0)
		return 99;
	p.open_region = drv_open_region;
	p.feed_addr = 0x7F000002u;	/* 127.0.0.2: the feed socket on that address alone */
	p.feed_port = (uint16_t)atoi(argv[2]);
	p.link_port = (uint16_t)atoi(argv[3]);
	p.period_ms = atoi(argv[4]);
	args[0] = name;
	for (n = 1, i = 5; i < argc; i++, n++)
		args[n] = argv[i];
	args[n] = NULL;
	rc = cl_guest_main(n, args, &p);
#ifdef WRAP_LOOP
	report_polls();
#endif
	return rc;
}
"""


def _missing(what):
    """An input is not there: skip, or fail under SDV_REQUIRE_GEN=1 (read strictly: 1, or off)."""
    value = os.environ.get(REQUIRE_ENV)
    if value == "1":
        pytest.fail("%s=1 and an input of the cluster guest's tests is missing: %s" % (REQUIRE_ENV, what), pytrace=False)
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


def build_guest(gcc, d, *opts):
    src = d / "guest-driver.c"
    src.write_text(DRIVER_C, encoding="ascii")
    out = d / "qnx-cluster-guest-test"
    r = _compile([gcc, *CFLAGS, *STRICT, *opts, "-I", str(CLUSTER), "-o", str(out), str(src),
                  *(str(CLUSTER / n) for n in ("cl_guest.c", "cl_step.c", "cl_feed.c", "cl_link.c", "cl_render.c")),
                  "-lm"])
    assert r.returncode == 0 and not r.stderr, r.stderr
    return str(out)


@pytest.mark.parametrize("opt", ["-O0", "-O2"])
def test_cl_guest_c_builds_with_the_specification_s_flags_and_no_warning_and_strictly(tmp_path, opt):
    gcc = _gcc()
    for flags in ((*CFLAGS, "-O2"), (*CFLAGS, *STRICT, opt)):
        r = _compile([gcc, *flags, "-I", str(CLUSTER), "-c", "-o", str(tmp_path / "g.o"), str(CLUSTER / "cl_guest.c")])
        assert r.returncode == 0 and r.stderr == "", (flags, r.stderr)


@pytest.fixture(scope="module", params=["-O2", "san"])
def guest(request, tmp_path_factory):
    gcc = _gcc()
    if not sys.platform.startswith("linux"):
        _missing("the socket, shared-memory and signal tests need Linux")
    d = tmp_path_factory.mktemp("clguest-" + request.param.lstrip("-"))
    if request.param == "san":
        if not _sanitizers_run(gcc, d):
            pytest.skip("gcc here does not link and run -fsanitize=address,undefined")
        return build_guest(gcc, d, *SAN, *SEND_WRAP)
    return build_guest(gcc, d, request.param, *SEND_WRAP)


@pytest.fixture(scope="module")
def guest_o2(tmp_path_factory):
    """The -O2 build alone, for the tests that run it live for seconds."""
    if not sys.platform.startswith("linux"):
        _missing("the socket, shared-memory and signal tests need Linux")
    return build_guest(_gcc(), tmp_path_factory.mktemp("clguest-live"), "-O2", *SEND_WRAP)


@pytest.fixture(scope="module")
def guest_wrap(tmp_path_factory):
    """The -O2 build with link-time wraps of clock_gettime (DRV_CLOCK_FAIL_FILE), sendto (loopback only), poll()
    (counted, DRV_POLL_FILE) and recv (DRV_RECV_NAP_US)."""
    if not sys.platform.startswith("linux"):
        _missing("the socket, shared-memory and signal tests need Linux")
    return build_guest(_gcc(), tmp_path_factory.mktemp("clguest-wrap"), "-O2", "-DWRAPS", "-DWRAP_LOOP",
                       "-Wl,--wrap=clock_gettime,--wrap=sendto,--wrap=poll,--wrap=recv")


def free_port():
    """An ephemeral UDP port on loopback, chosen here; never the feed's 7190 or the link's 7192."""
    while True:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        if port not in (FEED_PORT, LINK_PORT):
            return port


_SHM_SEQ = [0]


def shm_name():
    _SHM_SEQ[0] += 1
    return "/cl-guest-test-%d-%d" % (os.getpid(), _SHM_SEQ[0])


def shm_gone(name):
    path = Path("/dev/shm") / name.lstrip("/")
    if path.exists():
        path.unlink()


class Guest:
    """The tests' qnx-cluster-guest, its feed socket on FEED_ADDR at a port of its own, until stop()."""

    def __init__(self, exe, *args, period=TEST_PERIOD, feed_port=None, link_port=0, shm=None, env=None, ready=True):
        self.feed_port = feed_port if feed_port is not None else free_port()
        self.shm = shm
        e = dict(os.environ, **(env or {}))
        if shm:
            e["DRV_SHM"] = shm
        self.p = subprocess.Popen([exe, "guest", str(self.feed_port), str(link_port), str(period), *args],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0, env=e)
        self.lines = []
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        if ready:
            self.expect("qnx-cluster-guest: ready")

    def expect(self, text, timeout=60):
        assert self.p.stdout is not None
        deadline = time.monotonic() + timeout
        while True:
            ready, _w, _x = select.select([self.p.stdout], [], [], max(0.0, deadline - time.monotonic()))
            line = self.p.stdout.readline() if ready else b""
            if not line:
                self.kill()
                pytest.fail("no line %r: %r" % (text, self.lines))
            self.lines.append(line.decode("ascii").rstrip("\n"))
            if self.lines[-1] == text:
                return

    def send(self, buf):
        self.sock.sendto(buf, (FEED_ADDR, self.feed_port))

    def stop(self, sig=signal.SIGTERM):
        self.p.send_signal(sig)
        out, err = self.p.communicate(timeout=60)
        self.sock.close()
        self.lines += out.decode("ascii").split("\n")[:-1]
        return self.p.returncode, err.decode("ascii")

    def kill(self):
        if self.p.poll() is None:
            self.p.kill()
            self.p.communicate(timeout=30)
        self.sock.close()


def counts(lines):
    found = [m for m in (re.match(r"qnx-cluster-guest: published (\d+) accepted (\d+) restarts (\d+) dropped (.*)$", ln)
                         for ln in lines) if m]
    assert len(found) == 1, lines
    m = found[0]
    pairs = m.group(4).split()
    assert pairs[::2] == list(DROP_ORDER), pairs
    return int(m.group(1)), int(m.group(2)), int(m.group(3)), dict(zip(pairs[::2], (int(x) for x in pairs[1::2])))


def rec_state(line):
    """A reader's "rec" line as cllink's State."""
    w = line.split()
    assert w[0] == "rec" and len(w) == 12, line
    return cl.State(present=tuple(int(c) for c in w[2]), fresh=tuple(int(c) for c in w[3]), speed_kmh10=int(w[4]),
                    ctl_kmh10=int(w[5]), ax_cms2=int(w[6]), steer_d10=int(w[7]), gear=int(w[8]), hazard=int(w[9]),
                    needle_kmh10=int(w[10]), mode=int(w[1]))


class ShmReader:
    """The link's reader (cl_link_rx_shm) on the guest's region, in the driver, until quit()."""

    def __init__(self, exe, name, poll_ms=5):
        self.p = subprocess.Popen([exe, "shmread", name, str(poll_ms)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, bufsize=0)
        self.monos = []
        assert self.p.stdout is not None
        ready, _w, _x = select.select([self.p.stdout], [], [], 60)
        assert ready and self.p.stdout.readline() == b"reader: ready\n"

    def quit(self, *commands):
        """Each command, then quit: (the states taken, in order, and every other line); each record's mono_ms in
        self.monos."""
        out, err = self.p.communicate(input="".join(c + "\n" for c in commands + ("quit",)).encode("ascii"), timeout=60)
        assert self.p.returncode == 0 and err == b"", (self.p.returncode, err)
        lines = out.decode("ascii").split("\n")[:-1]
        self.monos = [int(ln.split()[11]) for ln in lines if ln.startswith("rec ")]
        return [rec_state(ln) for ln in lines if ln.startswith("rec ")], [ln for ln in lines if not ln.startswith("rec ")]

    def kill(self):
        if self.p.poll() is None:
            self.p.kill()
            self.p.communicate(timeout=30)


def drive(seconds, sends=(), rx=None):
    """For seconds: each (at_s, datagram, to) of sends at its time, and with rx (a bound UDP socket) every datagram it
    receives meanwhile, returned with the time it came."""
    start = time.monotonic()
    pending = sorted(sends, key=lambda s: s[0])
    got = []
    if rx is not None:
        rx.settimeout(0.005)
    while True:
        t = time.monotonic() - start
        if t >= seconds:
            break
        while pending and pending[0][0] <= t:
            _at, buf, send = pending.pop(0)
            send(buf)
        if rx is None:
            time.sleep(0.005)
            continue
        try:
            got.append((time.monotonic() - start, rx.recv(4096)))
        except socket.timeout:
            pass
    return got


def mono_now():
    """CLOCK_MONOTONIC in ms, as the guest reads it (time.monotonic is CLOCK_MONOTONIC on Linux)."""
    return int(time.monotonic() * 1000)


def udp_records(got, bracket):
    """The datagrams of the UDP form through the link's reader (cllink.LinkRx.udp): every one CL_LINK_BYTES long and
    accepted, the seqs from 1 up by 1, and each mono_ms CLOCK_MONOTONIC in ms at its publish: never falling, and
    inside bracket, the test's own CLOCK_MONOTONIC in ms before the guest started and after it stopped. Their records."""
    rx = cl.LinkRx()
    recs = []
    for at, data in got:
        assert len(data) == cl.LINK_BYTES, len(data)
        assert rx.udp(int(at * 1000), data) == cl.OK
        recs.append(cl.decode(data))
    seqs, monos = [r.seq for r in recs], [r.mono_ms for r in recs]
    assert seqs == list(range(1, len(seqs) + 1)), seqs[:8]
    assert monos == sorted(monos), "mono_ms never falls"
    assert all(bracket[0] <= m <= bracket[1] for m in monos), (bracket, monos[:2], monos[-2:])
    return recs


def shm_monos(monos, bracket):
    """The shmem form's mono_ms, as udp_records holds the UDP form's: CLOCK_MONOTONIC in ms at each publish, never
    falling, and inside bracket."""
    assert monos, "no record taken"
    assert monos == sorted(monos), "mono_ms never falls"
    assert all(bracket[0] <= m <= bracket[1] for m in monos), (bracket, monos[:2], monos[-2:])


def udp_states(got, bracket):
    return [r.state for r in udp_records(got, bracket)]


def silent_live_silent(states, live):
    """NO DATA, then the live state, then NO DATA again: at least three records of each, nothing else between."""
    lives = [i for i, s in enumerate(states) if s.mode == cl.MODE_LIVE]
    assert lives, states[:5]
    first, last = lives[0], lives[-1]
    assert first >= 3 and all(s == cl.ZERO_STATE for s in states[:first]), states[:first + 1]
    assert all(s == live for s in states[first:last + 1]), [s for s in states[first:last + 1] if s != live][:3]
    assert len(states) - last - 1 >= 3 and all(s == cl.ZERO_STATE for s in states[last + 1:]), states[last:]


# ============================================================ the command line

REFUSED = [
    (["stray-word"], "stray-word"),
    (["--bogus"], None),
    (["--link", "tcp"], "tcp"),
    (["--link", "SHMEM"], "SHMEM"),
    (["--link", "udp"], None),
    (["--to", "127.0.0.9"], "127.0.0.9"),
    (["--link", "shmem", "--to", "10.9.8.7"], "10.9.8.7"),
    (["--link"], None),
    (["--link", "udp", "--to"], None),
    (["--selftest", "--selftest"], None),
    (["--link", "shmem", "--link", "shmem"], None),
    (["--link", "udp", "--to", "10.1.2.3", "--to", "10.1.2.3"], "10.1.2.3"),
    (["--selftest", "extra"], "extra"),
]


def _clock_fails(tmp_path):
    """The wrapped build's clock fails while this file exists: a command line that is taken (wrongly or not) ends at
    exit 1 before its first publish, so these tests send nothing to any address they hand the guest."""
    flag = tmp_path / "clock-fails"
    flag.write_text("")
    return {"DRV_CLOCK_FAIL_FILE": str(flag)}


@pytest.mark.parametrize("args,value", REFUSED, ids=[" ".join(a) for a, _v in REFUSED])
def test_a_refused_command_line_exits_2_opens_nothing_and_prints_no_value(guest_wrap, tmp_path, args, value):
    name = shm_name()
    try:
        r = subprocess.run([guest_wrap, "guest", str(free_port()), "0", str(TEST_PERIOD), *args], capture_output=True,
                           timeout=20, env=dict(os.environ, DRV_SHM=name, **_clock_fails(tmp_path)))
    finally:
        made = Path("/dev/shm/" + name.lstrip("/")).exists()
        shm_gone(name)
    out, err = r.stdout.decode("ascii"), r.stderr.decode("ascii")
    assert r.returncode == 2 and out == "" and err.startswith("qnx-cluster-guest: "), (r.returncode, out, err)
    assert not made, "no region made"
    if value is not None:
        assert value not in err, err


def ip(*parts):
    """An address put together when the test runs: the ranges' outer neighbours are routable, and written out they
    would be findings of tests/test_no_real_identifiers.py, which reads this file as captured data."""
    return ".".join(str(p) for p in parts)


BAD_ADDRESSES = ["203.0.113.7", ip(9, 255, 255, 255), ip(11, 0, 0, 0), ip(126, 255, 255, 255), ip(128, 0, 0, 1),
                 ip(172, 15, 255, 255), ip(172, 32, 0, 0), ip(192, 167, 255, 255), ip(192, 169, 0, 0), "0.0.0.0",
                 "255.255.255.255", "127.0.0.01", ip("010", 0, 0, 1), "127.0.0.256", "127.0.0", "127.0.0.1.1",
                 "127.0.0.1 ", " 127.0.0.1", "127..0.1", "1270.0.0.1", "localhost", "", "+127.0.0.1", "127.0.0.1/8",
                 "0x7f.0.0.1", ip(172, 32, 255, 255), ip(192, 167, 0, 0), ip(11, 255, 255, 255), ip(172, 15, 0, 0),
                 ip(127, 0, 0, 2 ** 32 + 1)]   # ten digits that wrap a 32-bit part to 1


@pytest.mark.parametrize("addr", BAD_ADDRESSES)
def test_a_to_that_is_not_an_ipv4_literal_in_loopback_or_rfc_1918_is_refused(guest_wrap, tmp_path, addr):
    name = shm_name()
    r = subprocess.run([guest_wrap, "guest", str(free_port()), "0", str(TEST_PERIOD), "--link", "udp", "--to", addr],
                       capture_output=True, timeout=20, env=dict(os.environ, DRV_SHM=name, **_clock_fails(tmp_path)))
    shm_gone(name)
    err = r.stderr.decode("ascii")
    assert r.returncode == 2 and r.stdout == b"" and err.startswith("qnx-cluster-guest: "), (r.returncode, err)
    if addr.strip():
        assert addr.strip() not in err, err


GOOD_ADDRESSES = ["127.0.0.1", "127.255.255.254", "10.0.0.0", "10.255.255.255", "172.16.0.0", "172.31.255.255",
                  "192.168.0.0", "192.168.255.255", "10.0.10.1", "127.0.0.0", "172.16.255.255", "172.20.1.1"]


@pytest.mark.parametrize("addr", GOOD_ADDRESSES)
def test_a_to_in_loopback_or_rfc_1918_is_taken(guest_wrap, tmp_path, addr):
    """Taken, and the run then ends at a clock that fails before the first publish: exit 1, not 2, nothing sent."""
    r = subprocess.run([guest_wrap, "guest", str(free_port()), str(free_port()), str(TEST_PERIOD), "--link", "udp",
                        "--to", addr], capture_output=True, timeout=20, env=dict(os.environ, **_clock_fails(tmp_path)))
    assert r.returncode == 1 and r.stdout == b"", (r.returncode, r.stdout, r.stderr)
    assert r.stderr == b"qnx-cluster-guest: the clock cannot be read\n", r.stderr


# ============================================================ the drain, one pass at a time

def drain_run(exe, lines):
    r = subprocess.run([exe, "drain"], input="".join(ln + "\n" for ln in lines), capture_output=True, text=True,
                       timeout=120)
    assert r.returncode == 0 and r.stderr == "", (r.returncode, r.stderr)
    out = r.stdout.split("\n")
    assert out[-1] == "" and len(out) == len(lines) + 1, r.stdout[-300:]
    return [ln for ln, cmd in zip(out, lines) if cmd == "drain"]


def test_each_pass_of_the_drain_reads_at_most_drain_max_and_none_once_the_stop_flag_is_set(guest):
    n = 2 * DRAIN_MAX + 9
    lines = ["send " + dg(seq=s, **MOVING).hex() for s in range(1, n + 1)] + ["drain"] * 4
    lines += ["stop 1"] + ["send " + dg(seq=s, **MOVING).hex() for s in range(n + 1, n + 4)] + ["drain", "drain"]
    lines += ["stop 0", "drain", "drain"]
    assert drain_run(guest, lines) == ["%d %d" % (DRAIN_MAX, DRAIN_MAX), "%d %d" % (DRAIN_MAX, 2 * DRAIN_MAX),
                                       "9 %d" % n, "0 %d" % n, "0 %d" % n, "0 %d" % n, "3 %d" % (n + 3), "0 %d" % (n + 3)]


def test_a_drained_datagram_is_stepped_as_cl_feed_step_takes_it_drops_and_order_included(guest):
    lines = ["send " + dg(seq=5, **MOVING).hex(), "send " + dg(seq=5, **MOVING).hex(),
             "send " + (b"QCF2" + dg(seq=6)[4:]).hex(), "send " + dg(seq=6, **MOVING).hex(), "drain", "drain"]
    assert drain_run(guest, lines) == ["4 2", "0 2"], "four read, two accepted: an order drop and a magic drop"


# ============================================================ the shmem form, the default

def feed_sends(g, start_s, stop_s, slots, every_s=0.05):
    n = int(round((stop_s - start_s) / every_s))
    return [(start_s + k * every_s, dg(seq=k + 1, **slots), g.send) for k in range(n)]


def test_the_default_link_is_shmem_and_a_record_each_period_is_no_data_then_live_then_no_data(guest_o2):
    """No --link: the region, named cl-qcs1, gets a record each period whether or not a datagram came: NO DATA before
    the feed, the feed's state while it comes (each period, more often than the feed's own datagrams), and NO DATA once
    it has been silent for CL_STALE_MS (cl_tick before each publish), never its last values."""
    name = shm_name()
    g = r = None
    try:
        t0 = mono_now()
        g = Guest(guest_o2, shm=name)
        assert g.lines[0] == "driver: region %s" % REGION
        r = ShmReader(guest_o2, name)
        sends = feed_sends(g, 0.3, 1.3, MOVING, every_s=0.1)
        drive(1.3 + 3 * STALE_MS / 1000.0, sends)
        states, _other = r.quit()
        rc, err = g.stop()
        shm_monos(r.monos, (t0, mono_now()))
    finally:
        for p in (g, r):
            if p is not None:
                p.kill()
        shm_gone(name)
    assert rc == 0 and err == "", err
    silent_live_silent(states, MOVING_STATE)
    live = sum(1 for s in states if s.mode == cl.MODE_LIVE)
    assert live >= 2 * len(sends), ("a record each period, not each datagram", live, len(sends))
    published, accepted, restarts, drops = counts(g.lines)
    assert accepted == len(sends) and restarts == 0 and not any(drops.values()), g.lines[-1]
    assert published >= len(states), (published, len(states))


def test_a_region_smaller_than_the_link_s_layout_exits_1_before_ready(guest_o2):
    name = shm_name()
    try:
        r = subprocess.run([guest_o2, "guest", str(free_port()), "0", str(TEST_PERIOD)], capture_output=True, timeout=20,
                           env=dict(os.environ, DRV_SHM=name, DRV_SHM_BYTES=str(cl.SHM_BYTES - 1)))
    finally:
        shm_gone(name)
    assert r.returncode == 1 and r.stdout.decode("ascii") == "driver: region %s\n" % REGION, r.stdout
    assert r.stderr == b"qnx-cluster-guest: the region is smaller than the link's layout\n", r.stderr


def test_a_region_of_exactly_the_link_s_layout_is_taken(guest_o2):
    name = shm_name()
    g = None
    try:
        g = Guest(guest_o2, shm=name, env={"DRV_SHM_BYTES": str(cl.SHM_BYTES)})
        rc, err = g.stop()
    finally:
        if g is not None:
            g.kill()
        shm_gone(name)
    assert rc == 0 and err == "", (rc, err)
    assert g.lines[:2] == ["driver: region %s" % REGION, "qnx-cluster-guest: ready"], g.lines[:3]


def test_a_send_that_fails_is_not_counted_as_published(guest_o2):
    """--to 10.0.0.1 is outside loopback: the build's sendto refuses it (ENETUNREACH), so nothing leaves the host and
    every publish fails; the clock works, the loop runs its periods, and the counts line says published 0."""
    name = shm_name()
    g = None
    try:
        g = Guest(guest_o2, "--link", "udp", "--to", "10.0.0.1", shm=name)
        drive(0.4)
        rc, _err = g.stop()
    finally:
        if g is not None:
            g.kill()
        shm_gone(name)
    assert rc == 0, rc
    assert counts(g.lines)[0] == 0, g.lines[-1]


def test_a_region_that_cannot_be_opened_exits_1_with_the_platform_s_line_only(guest_o2):
    r = subprocess.run([guest_o2, "guest", str(free_port()), "0", str(TEST_PERIOD)], capture_output=True, timeout=20,
                       env={k: v for k, v in os.environ.items() if k != "DRV_SHM"})
    assert r.returncode == 1 and r.stdout.decode("ascii") == "driver: region %s\n" % REGION
    assert r.stderr == b"driver: no DRV_SHM\n", r.stderr


# ============================================================ the UDP form

def test_the_udp_form_sends_one_record_each_period_to_to_the_seq_from_1_no_data_then_live_then_no_data(guest_o2):
    """A record each period, held from both sides: over the drive the count of records is within half and one and a
    half times the drive's periods (the test's clock), and the median spacing of their mono_ms within three quarters
    and one and a half periods (the guest's): margins, not figures. The records go to --to's address, 127.0.0.2 here
    (the receiver is bound there alone), not to any address the test's other sockets use."""
    rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    rx.bind(("127.0.0.2", 0))
    name = shm_name()
    g = None
    seconds = 1.3 + 3 * STALE_MS / 1000.0
    try:
        t0 = mono_now()
        g = Guest(guest_o2, "--link", "udp", "--to", "127.0.0.2", link_port=rx.getsockname()[1], shm=name)
        assert not any(ln.startswith("driver: region") for ln in g.lines), "no region on the UDP form"
        got = drive(seconds, feed_sends(g, 0.3, 1.3, MOVING, every_s=0.1), rx=rx)
        during = len(got)
        rc, err = g.stop()
        t1 = mono_now()
        while True:
            try:
                got.append((99.0, rx.recv(4096)))
            except socket.timeout:
                break
    finally:
        rx.close()
        if g is not None:
            g.kill()
        assert not Path("/dev/shm/" + name.lstrip("/")).exists()
        shm_gone(name)
    assert rc == 0 and err == ""
    recs = udp_records(got, (t0, t1))
    states = [r.state for r in recs]
    silent_live_silent(states, MOVING_STATE)
    published, accepted, _r, _d = counts(g.lines)
    assert published == len(states) and accepted == 10, (published, len(states), accepted)
    periods = seconds * 1000 / TEST_PERIOD
    assert 0.5 * periods <= during <= 1.5 * periods, ("a record each period", during, periods)
    gaps = sorted(b.mono_ms - a.mono_ms for a, b in zip(recs, recs[1:]))
    assert 0.75 * TEST_PERIOD <= gaps[len(gaps) // 2] <= 1.5 * TEST_PERIOD, ("a period apart", gaps[len(gaps) // 2])


# ============================================================ the loop: poll() waits, and a flood starves no publish

def test_with_no_feed_poll_waits_for_the_next_publish_and_never_spins(guest_wrap, tmp_path):
    """No datagram comes: every poll() has a timeout above 0 (the next publish is ahead of it), and there are a few
    poll() calls per publish at most, not a busy loop."""
    name = shm_name()
    polls_file = tmp_path / "polls"
    g = None
    try:
        g = Guest(guest_wrap, shm=name, env={"DRV_POLL_FILE": str(polls_file)})
        drive(0.6)
        rc, err = g.stop()
    finally:
        if g is not None:
            g.kill()
        shm_gone(name)
    assert rc == 0 and err == "", (rc, err)
    published, _a, _r, _d = counts(g.lines)
    m = re.fullmatch(r"polls (\d+) zero (\d+)\n", polls_file.read_text(encoding="ascii"))
    assert m, polls_file.read_text(encoding="ascii")
    polls, zero = int(m.group(1)), int(m.group(2))
    assert published >= 5, published
    assert zero == 0, ("a poll() that may not wait, with no feed", zero, polls)
    assert polls <= 4 * published + 4, ("a few poll() calls per publish", polls, published)


FLOOD_NAP_US = 500      # each datagram the guest takes costs this much: a full pass is longer than TEST_PERIOD
FLOOD_GAP_MS = 250      # the longest gap between records the flood test lets pass: a margin, not a figure


def test_a_flood_starves_neither_the_publishes_nor_the_stop(guest_wrap):
    """A sender outruns the drain (each datagram taken costs FLOOD_NAP_US, so every pass is full): the records keep
    coming, no two further apart than FLOOD_GAP_MS on the guest's clock and the last one within it of the stop, and
    SIGTERM in the middle of the flood ends it with exit 0 and the counts line. No feeder counts seq up this fast: what the
    socket lost in between makes the next datagram none of this run's, dropped by the order rule, and it cost a take too."""
    rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    rx.bind(("127.0.0.1", 0))
    name = shm_name()
    halt = threading.Event()
    sent = [0]
    g = sender = None

    def flood(port):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            while not halt.is_set():
                sent[0] += 1
                s.sendto(dg(seq=sent[0], **MOVING), (FEED_ADDR, port))
        except OSError:
            pass
        finally:
            s.close()

    try:
        t0 = mono_now()
        g = Guest(guest_wrap, "--link", "udp", "--to", "127.0.0.1", link_port=rx.getsockname()[1], shm=name,
                  env={"DRV_RECV_NAP_US": str(FLOOD_NAP_US)})
        got = drive(0.2, rx=rx)
        sender = threading.Thread(target=flood, args=(g.feed_port,), daemon=True)
        sender.start()
        got += drive(1.0, rx=rx)
        t_stop = mono_now()
        rc, err = g.stop()
        t1 = mono_now()
        rx.settimeout(0.2)
        while True:
            try:
                got.append((99.0, rx.recv(4096)))
            except socket.timeout:
                break
    finally:
        halt.set()
        if sender is not None:
            sender.join(timeout=30)
        rx.close()
        if g is not None:
            g.kill()
        shm_gone(name)
    assert rc == 0 and err == "", (rc, err)
    published, accepted, _r, drops = counts(g.lines)
    assert g.lines[-1].startswith("qnx-cluster-guest: published "), g.lines[-2:]
    recs = udp_records(got, (t0, t1))
    monos = [r.mono_ms for r in recs]
    assert accepted > 0 and sent[0] > 2 * (accepted + drops["order"]), ("the flood outran the drain", sent[0], accepted, drops)
    assert not [k for k, n in drops.items() if n and k != "order"], drops
    assert max(b - a for a, b in zip(monos, monos[1:])) <= FLOOD_GAP_MS, "records all through the flood"
    assert t_stop - monos[-1] <= FLOOD_GAP_MS, ("records up to the stop", t_stop - monos[-1])
    assert published == len(recs)


# ============================================================ feed.py play -> the guest -> the link's reader

PLAY = [dict(hold_ms=1500, v=13.5, a_x=0.85, steer=6.5, gear=3, hazard=False),
        dict(hold_ms=1500, v=-1.75, a_x=-0.4, steer=-12.0, gear=-1, hazard=False)]


def _play(tmp_path, port):
    f = tmp_path / "play.jsonl"
    f.write_text("# simulated values: moving-d's and reversing-r's datagrams\n" +
                 "".join(json.dumps(s) + "\n" for s in PLAY), encoding="ascii")
    return subprocess.Popen([sys.executable, "-I", "-B", str(FEED), "play", str(f), "--bind", "127.0.0.1", "--to",
                             FEED_ADDR, "--port", str(port)], stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def play_walk(states):
    """NO DATA, moving-d's state, reversing-r's (its needle easing down from moving-d's speed first, from where it was
    when the first of reversing-r's datagrams came), NO DATA."""
    assert MOVING_STATE in states and REVERSING_STATE in states
    i, j = states.index(MOVING_STATE), states.index(REVERSING_STATE)
    assert 0 < i < j and all(s == cl.ZERO_STATE for s in states[:i]), states[:i + 1]
    lives = [k for k, s in enumerate(states) if s.mode == cl.MODE_LIVE]
    for s in states[lives[0]:lives[-1] + 1]:
        easing = dataclasses.replace(s, needle_kmh10=REVERSING_STATE.needle_kmh10) == REVERSING_STATE and \
            REVERSING_STATE.needle_kmh10 < s.needle_kmh10 <= MOVING_STATE.needle_kmh10
        assert s in (MOVING_STATE, REVERSING_STATE) or easing, s
    assert len(states) - lives[-1] - 1 >= 3 and all(s == cl.ZERO_STATE for s in states[lives[-1] + 1:])


@pytest.mark.parametrize("form", ["shmem", "udp"])
def test_feed_py_play_through_the_guest_reaches_qc1_s_reader_as_the_play_s_states(guest_o2, tmp_path, form):
    name = shm_name()
    rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    rx.bind(("127.0.0.1", 0))
    g = r = play = None
    try:
        args = ("--link", "udp", "--to", "127.0.0.1") if form == "udp" else ("--link", "shmem")
        t0 = mono_now()
        g = Guest(guest_o2, *args, link_port=rx.getsockname()[1], shm=name)
        if form == "shmem":
            r = ShmReader(guest_o2, name)
        got = drive(0.3, rx=rx if form == "udp" else None)
        play = _play(tmp_path, g.feed_port)
        got += drive(3.0 + 0.5 + 3 * STALE_MS / 1000.0, rx=rx if form == "udp" else None)
        _out, err = play.communicate(timeout=60)
        assert play.returncode == 0 and b" sent=%d " % (sum(s["hold_ms"] for s in PLAY) // 100) in err, err
        if form == "udp":
            states = udp_states(got, (t0, mono_now()))
        else:
            assert r is not None
            states, _other = r.quit()
            shm_monos(r.monos, (t0, mono_now()))
        rc, gerr = g.stop()
    finally:
        rx.close()
        for p in (g, r):
            if p is not None:
                p.kill()
        if play is not None and play.poll() is None:
            play.kill()
            play.communicate(timeout=30)
        shm_gone(name)
    assert rc == 0 and gerr == ""
    play_walk(states)
    _p, accepted, restarts, drops = counts(g.lines)
    assert accepted == sum(s["hold_ms"] for s in PLAY) // 100 and restarts == 0 and not any(drops.values()), g.lines[-1]


# ============================================================ --selftest

@pytest.mark.parametrize("form", ["shmem", "udp"])
def test_selftest_publishes_moving_d_s_state_live_each_period_with_no_feed_socket(guest_o2, tmp_path, form):
    """The feed's port is held by another socket all along: a guest that opened a feed socket would exit 1. The state
    stays moving-d's, live, long after CL_STALE_MS (never through cl_tick), and its dumps are moving-d's."""
    held = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    held.bind((FEED_ADDR, 0))
    rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    rx.bind(("127.0.0.1", 0))
    name = shm_name()
    small, full = tmp_path / "small.ppm", tmp_path / "full.ppm"
    g = r = None
    try:
        args = ("--link", "udp", "--to", "127.0.0.1") if form == "udp" else ()
        t0 = mono_now()
        g = Guest(guest_o2, *args, "--selftest", feed_port=held.getsockname()[1], link_port=rx.getsockname()[1],
                  shm=name)
        if form == "shmem":
            r = ShmReader(guest_o2, name)
        got = drive(3 * STALE_MS / 1000.0, rx=rx if form == "udp" else None)
        if form == "udp":
            states = udp_states(got, (t0, mono_now()))
        else:
            assert r is not None
            states, other = r.quit("dump %s 320 120" % small, "dump %s 1920 1080" % full)
            assert other[:2] == ["dumped", "dumped"], other
        rc, err = g.stop()
    finally:
        held.close()
        rx.close()
        for p in (g, r):
            if p is not None:
                p.kill()
        shm_gone(name)
    assert rc == 0 and err == ""
    assert len(states) >= 10 and all(s == MOVING_STATE for s in states), [s for s in states if s != MOVING_STATE][:2]
    published, accepted, _r, drops = counts(g.lines)
    assert accepted == 0 and not any(drops.values()) and published >= len(states)
    if form == "shmem":
        assert small.read_bytes() == golden("moving-d")
        assert hashlib.sha256(full.read_bytes()).hexdigest() == manifest()["moving-d"]


def test_selftest_s_state_is_the_one_the_moving_d_golden_draws(guest):
    """The short run under each build (the sanitizers' too): every record is moving-d's state."""
    name = shm_name()
    g = r = None
    try:
        g = Guest(guest, "--selftest", shm=name)
        r = ShmReader(guest, name)
        drive(0.4)
        states, _o = r.quit()
        rc, err = g.stop()
    finally:
        for p in (g, r):
            if p is not None:
                p.kill()
        shm_gone(name)
    assert rc == 0 and err == "" and states and all(s == MOVING_STATE for s in states), states[:2]


# ============================================================ the lines, the stop and the failures

@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGINT], ids=["SIGTERM", "SIGINT"])
def test_sigterm_and_sigint_end_it_with_exit_0_and_one_counts_line_last(guest, sig):
    name = shm_name()
    g = None
    try:
        g = Guest(guest, shm=name)
        g.send(dg(seq=1, **MOVING))
        g.send(b"QCF1" + bytes(43))                          # a length drop
        g.send(b"QCF2" + dg(seq=2, **MOVING)[4:])            # a magic drop
        g.send(dg(seq=1, **MOVING))                          # an order drop
        g.send(dg(seq=9, **MOVING) + b"\0")                  # 49 bytes: its own length, not the buffer's, is judged
        g.sock.sendto(dg(seq=50, **MOVING), ("127.0.0.1", g.feed_port))   # not FEED_ADDR: never reaches the guest
        drive(0.3)
        rc, err = g.stop(sig)
    finally:
        if g is not None:
            g.kill()
        shm_gone(name)
    assert rc == 0 and err == "", (rc, err)
    assert g.lines[:2] == ["driver: region %s" % REGION, "qnx-cluster-guest: ready"], g.lines[:3]
    assert g.lines[-1].startswith("qnx-cluster-guest: published ") and len(g.lines) == 3, g.lines
    published, accepted, restarts, drops = counts(g.lines)
    assert published >= 1 and accepted == 1 and restarts == 0
    assert drops == dict({n: 0 for n in DROP_ORDER}, length=2, magic=1, order=1), drops


def test_a_feed_port_that_cannot_be_bound_exits_1_and_says_so(guest_o2):
    held = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    held.bind((FEED_ADDR, 0))
    name = shm_name()
    try:
        r = subprocess.run([guest_o2, "guest", str(held.getsockname()[1]), "0", str(TEST_PERIOD)], capture_output=True,
                           timeout=20, env=dict(os.environ, DRV_SHM=name))
    finally:
        held.close()
        shm_gone(name)
    assert r.returncode == 1 and r.stdout.decode("ascii") == "driver: region %s\n" % REGION
    assert r.stderr == b"qnx-cluster-guest: the feed socket cannot be opened\n", r.stderr


def test_a_receive_that_fails_otherwise_than_eagain_or_eintr_ends_the_loop_with_exit_1_after_the_counts_line(
        guest_wrap, tmp_path):
    """recv fails with EIO from the moment the flag file exists: the loop ends by itself, exit 1, with the counts line
    last on stdout and the socket's line on stderr; it does not go on as if no datagram had come."""
    name = shm_name()
    flag = tmp_path / "recv-fails"
    g = None
    try:
        g = Guest(guest_wrap, shm=name, env={"DRV_RECV_FAIL_FILE": str(flag)})
        g.send(dg(seq=1, **MOVING))
        drive(0.2)
        flag.write_text("")
        out, err = g.p.communicate(timeout=20)
        g.lines += out.decode("ascii").split("\n")[:-1]
    finally:
        if g is not None:
            g.kill()
        shm_gone(name)
    assert g.p.returncode == 1, g.p.returncode
    assert err == b"qnx-cluster-guest: the socket or the clock failed\n", err
    assert g.lines[-1].startswith("qnx-cluster-guest: published "), g.lines[-2:]
    assert counts(g.lines)[1] == 1, "the datagram before the failure was taken"


@pytest.mark.parametrize("period", [0, -1, 60001])
def test_a_platform_period_outside_1_to_60000_exits_1_before_anything_opens(guest_wrap, tmp_path, period):
    """A period of 0 would publish every pass with a zero poll() timeout; the platform's period is refused instead."""
    name = shm_name()
    try:
        r = subprocess.run([guest_wrap, "guest", str(free_port()), "0", str(period)], capture_output=True, timeout=20,
                           env=dict(os.environ, DRV_SHM=name, **_clock_fails(tmp_path)))
    finally:
        made = Path("/dev/shm/" + name.lstrip("/")).exists()
        shm_gone(name)
    assert r.returncode == 1 and r.stdout == b"" and not made, (r.returncode, r.stdout)
    assert r.stderr == b"qnx-cluster-guest: the frame period is not 1..60000 ms\n", r.stderr


@pytest.mark.parametrize("period", [1, 60000])
def test_a_platform_period_of_1_or_60000_is_taken(guest_wrap, tmp_path, period):
    """Taken, and the run then ends at a clock that fails before ready: exit 1 with the clock's line."""
    name = shm_name()
    try:
        r = subprocess.run([guest_wrap, "guest", str(free_port()), "0", str(period)], capture_output=True, timeout=20,
                           env=dict(os.environ, DRV_SHM=name, **_clock_fails(tmp_path)))
    finally:
        shm_gone(name)
    assert r.returncode == 1 and r.stderr == b"qnx-cluster-guest: the clock cannot be read\n", r.stderr


def test_the_udp_link_socket_is_non_blocking_as_the_feed_s_is():
    """A send that would block is then a failed send (not counted, the guest goes on), never a held loop."""
    body = _flat("cl_guest.c", "open_link")
    assert re.search(r"l->fd = socket\(AF_INET, SOCK_DGRAM, 0\);", body)
    assert re.search(r"fcntl\(l->fd, F_SETFL, fl \| O_NONBLOCK\) != 0", body), body


def test_the_region_s_size_on_the_pi_is_the_size_asked_for_and_says_so():
    """qnx_cl_guest.c hands cl_guest_main the size it asked the factory for (the header documents the size register as
    the size requested only): the smaller-region rule is held on Linux here, and on the Pi by that constant; a region
    of another size made first by a host is not checked on the board, and the README says so too."""
    opened = _flat("qnx_cl_guest.c", "open_region")
    assert re.search(r"\*bytes = CL_GUEST_REGION_PAGES \* \(size_t\)FACTORY_PAGE;", opened)
    assert "f->size" not in opened, "not read back: what the register reads after a creation is not checked"
    comment = " ".join(_text("qnx_cl_guest.c").split("*/", 1)[0].replace("*", " ").split())
    for words in ("the size asked for, not read back", "smaller than CL_LINK_SHM_BYTES", "is not checked",
                  "another size"):
        assert words in comment, words
    words = " ".join(" ".join(dict(_sections((CLUSTER / "README.md").read_text(encoding="utf-8")))
                              ["The guest: qnx-cluster-guest"]).split())
    assert "the size asked for, not read back" in words and "another size" in words


# ============================================================ guest.mk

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


def test_guest_mk_s_target_names_qcc_the_specification_s_flags_the_guest_s_sources_and_libraries(tmp_path):
    out = tmp_path / "out"
    r = make_run("-n", "-f", "guest.mk", "qnx-cluster-guest", "OUT=%s" % out, env=_env())
    assert r.returncode == 0 and r.stderr == "", r.stderr
    words = _command(r.stdout, "qcc")
    assert words[1] == "-Vgcc_ntoaarch64le"
    for flag in ("-std=c99", "-Wall", "-Wextra", "-ffp-contract=off", "-O2"):
        assert flag in words, flag
    assert words[-2:] == ["-lsocket", "-lm"], words
    assert words[words.index("-o") + 1].strip('"') == "%s/qnx-cluster-guest" % out
    srcs = [Path(w).name for w in words if w.endswith(".c")]
    assert srcs == ["qnx_cl_guest.c", "cl_guest.c", "cl_step.c", "cl_feed.c", "cl_link.c"], srcs
    assert all(Path(w).parent == CLUSTER for w in words if w.endswith(".c"))
    assert not out.exists(), "make -n made nothing"


def test_guest_mk_holds_the_one_target_includes_the_makefile_and_keeps_cluster_sim_the_default_goal(tmp_path):
    text = _text("guest.mk")
    assert re.findall(r"^([\w.-]+)\s*:(?!=)", text, re.M) == [".PHONY", "qnx-cluster-guest"], text
    assert re.findall(r"^include\s+(.*)$", text, re.M) == ["$(dir $(lastword $(MAKEFILE_LIST)))Makefile"], text
    assert not re.search(r"\$\(GCC\)|\bgcc\b", text), "no Linux binary"
    r = make_run("-n", "-f", "guest.mk", "OUT=%s" % (tmp_path / "out"), env=_env())
    assert r.returncode == 0 and r.stderr == "", r.stderr
    assert _command(r.stdout, "gcc") and "qcc" not in r.stdout


def test_guest_mk_s_target_stops_before_any_compiler_without_the_sdp_s_environment(tmp_path):
    out = tmp_path / "out"
    r = make_run("-f", "guest.mk", "qnx-cluster-guest", "OUT=%s" % out, env=_env())
    assert r.returncode != 0 and "source the SDP's environment first" in r.stderr, r.stderr
    assert not out.exists(), "nothing made, not even OUT"


@pytest.mark.parametrize("where", ["tree", "cluster", "nested"])
def test_guest_mk_refuses_an_out_inside_the_repository(tmp_path, where):
    out = {"tree": str(REPO), "cluster": str(CLUSTER), "nested": str(CLUSTER / "out" / "x")}[where]
    r = make_run("-n", "-f", "guest.mk", "qnx-cluster-guest", "OUT=%s" % out, env=_env())
    assert r.returncode != 0 and "OUT is inside the repository" in r.stderr, (where, r.stderr)
    assert "qcc" not in r.stdout


def test_guest_mk_refuses_an_out_that_reaches_the_repository_by_a_symbolic_link(tmp_path):
    link = tmp_path / "link"
    link.symlink_to(CLUSTER, target_is_directory=True)
    before = sorted(p.name for p in CLUSTER.iterdir())
    r = make_run("-n", "-f", "guest.mk", "qnx-cluster-guest", "OUT=%s" % link, env=_env())
    assert r.returncode != 0 and "under another spelling" in r.stderr, r.stderr
    r = make_run("-f", "guest.mk", "qnx-cluster-guest", "OUT=%s" % link, "QCC=false",
                 env=_env(QNX_TARGET=str(tmp_path / "no-sdp")))
    assert r.returncode != 0 and "under another spelling" in r.stderr and "mkdir" not in r.stdout, r.stderr
    assert sorted(p.name for p in CLUSTER.iterdir()) == before
