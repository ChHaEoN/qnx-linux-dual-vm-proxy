"""The cluster says when the network link itself is down, apart from a feed that is silent (sdv/cluster/cl_net.c,
qnx-cluster's --feed-link and the card CL-E04).

- cl_net_read and cl_net_step over an interface list the test writes, built twice: as on Linux (IFF_RUNNING) and by the branch for
  QNX, against headers of the test's own that name the same fields: up, down, taken down, a driver that gives no link state, a list
  that cannot be read, a name that never was, and one that goes.
- The program itself, cluster-pc, in a network namespace of its own with a pair of virtual interfaces: the feed plays, then stops
  with the link up (CL-E01), the other end is taken down (CL-E04) and put back (CL-E01), and a feed that plays has no card however
  the link is.
- The command line, and that both of the Pi 4's start lines name the interface.

It needs gcc on Linux; the second group also unshare and ip, and a user who may make a namespace. What this does NOT show: a
cable, a switch, or what a QNX driver says of its link.
"""
import os
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
CLUSTER = REPO / "sdv" / "cluster"
CFLAGS = ("-std=c99", "-Wall", "-Wextra", "-Werror", "-ffp-contract=off", "-O2")
NOT_EXPOSED, UP, DOWN = 0, 1, 2
IF_UP, RUNNING = 1, 2                                           # the driver's words, turned into the headers' own

DRIVER_C = r"""
#ifndef __QNXNTO__
#define _DEFAULT_SOURCE
#endif
#include <sys/types.h>
#include <sys/socket.h>
#include <net/if.h>
#include <ifaddrs.h>
#include <stdio.h>
#include <string.h>
#include "cl_net.h"

static struct ifaddrs list[8];
static struct sockaddr addr[8];
static char name[8][32];
static int n, fails, reads;
#ifdef __QNXNTO__
static struct if_data data[8];
#endif

int getifaddrs(struct ifaddrs **all)
{
	reads++;
	*all = n ? list : NULL;
	return fails ? -1 : 0;
}

void freeifaddrs(struct ifaddrs *all)
{
	(void)all;
}

/* Lines: `if NAME LINKENTRY FLAGS STATE` adds an entry, `none`, `fail 0|1`, `at MS` steps and prints the state and the reads. */
int main(int argc, char **argv)
{
	cl_net net;
	char op[16];
	int entry, flags, state;
	unsigned long long ms;

	memset(&net, 0, sizeof net);
	net.name = argc > 1 ? argv[1] : NULL;
	while (scanf("%15s", op) == 1) {
		if (strcmp(op, "none") == 0) {
			n = 0;
		} else if (strcmp(op, "fail") == 0) {
			if (scanf("%d", &fails) != 1)
				return 3;
		} else if (strcmp(op, "at") == 0) {
			if (scanf("%llu", &ms) != 1)
				return 3;
			state = cl_net_step(&net, ms);
			printf("%d %d\n", state, reads);
		} else {
			if (n == 8 || scanf("%31s %d %d %d", name[n], &entry, &flags, &state) != 4)
				return 3;
			memset(&list[n], 0, sizeof list[n]);
			list[n].ifa_name = name[n];
			list[n].ifa_flags = (flags & 1 ? IFF_UP : 0);
			addr[n].sa_family = AF_INET;
			list[n].ifa_addr = &addr[n];
#ifdef __QNXNTO__
			if (entry) {
				addr[n].sa_family = AF_LINK;
				data[n].ifi_link_state = (unsigned char)state;
				list[n].ifa_data = &data[n];
			}
#else
			list[n].ifa_flags |= flags & 2 ? IFF_RUNNING : 0;
#endif
			if (n)
				list[n - 1].ifa_next = &list[n];
			n++;
		}
	}
	return 0;
}
"""
FAKE_IF = """#ifndef FAKE_IF
#define FAKE_IF
#define IFF_UP 1
#define AF_LINK 18
#define LINK_STATE_DOWN 1
#define LINK_STATE_UP 2
struct if_data { unsigned char ifi_link_state; };
#endif
"""
FAKE_IFADDRS = """#ifndef FAKE_IFADDRS
#define FAKE_IFADDRS
struct ifaddrs { struct ifaddrs *ifa_next; char *ifa_name; unsigned int ifa_flags; struct sockaddr *ifa_addr; void *ifa_data; };
int getifaddrs(struct ifaddrs **all);
void freeifaddrs(struct ifaddrs *all);
#endif
"""


def _gcc():
    gcc = shutil.which("gcc")
    if gcc is None or not sys.platform.startswith("linux"):
        if os.environ.get("SDV_REQUIRE_GEN") == "1":
            pytest.fail("SDV_REQUIRE_GEN=1 and the cluster's link tests need gcc on Linux", pytrace=False)
        pytest.skip("needs gcc on Linux")
    return gcc


@pytest.fixture(scope="module", params=["linux", "qnx"])
def net(request, tmp_path_factory):
    d = tmp_path_factory.mktemp("net")
    opts = []
    if request.param == "qnx":
        (d / "net").mkdir()
        (d / "net" / "if.h").write_text(FAKE_IF, encoding="ascii")
        (d / "ifaddrs.h").write_text(FAKE_IFADDRS, encoding="ascii")
        opts = ["-D__QNXNTO__", "-I", str(d)]
    (d / "drv.c").write_text(DRIVER_C, encoding="ascii")
    cp = subprocess.run([_gcc(), *CFLAGS, *opts, "-I", str(CLUSTER), "-o", str(d / "drv"), str(d / "drv.c"),
                         str(CLUSTER / "cl_net.c")], capture_output=True, text=True, timeout=300)
    assert cp.returncode == 0, cp.stderr

    def run(text, name="n0"):
        cp = subprocess.run([str(d / "drv"), *([name] if name else [])], input=text, capture_output=True, text=True, timeout=60)
        assert cp.returncode == 0, cp.stderr
        return [tuple(map(int, ln.split())) for ln in cp.stdout.splitlines()]
    run.qnx = request.param == "qnx"
    return run


def test_the_state_is_the_named_interface_s_link(net):
    others = "if b0 1 3 2 if b0 0 3 0 "                         # another interface that is up, the bridge: it says nothing here
    assert net(others + "if n0 0 3 0 if n0 1 3 2 at 0") == [(UP, 1)]
    assert net(others + "if n0 0 1 0 if n0 1 1 1 at 0") == [(DOWN, 1)]
    assert net(others + "if n0 1 0 2 at 0") == [(DOWN, 1)]      # taken down by hand
    if net.qnx:                                                 # its driver gives no link state
        assert net(others + "if n0 1 3 0 at 0") == [(NOT_EXPOSED, 1)]


def test_what_is_not_known_is_not_down_and_what_was_there_and_is_gone_is(net):
    assert net("if b0 1 3 2 at 0 at 1000") == [(NOT_EXPOSED, 1), (NOT_EXPOSED, 2)]
    assert net("if n0 1 3 2 fail 1 at 0") == [(NOT_EXPOSED, 1)]
    assert net("if n0 1 3 2 at 0 none at 1000 if n0 1 3 2 at 2000") == [(UP, 1), (DOWN, 2), (UP, 3)]
    assert net("if n0 1 1 1 at 0", name="") == [(NOT_EXPOSED, 0)]


def test_the_link_is_read_once_a_period_and_again_when_the_clock_ran_back(net):
    assert net("if n0 1 3 2 at 5000 at 5199 at 5200 at 5399 at 100") == [(UP, 1), (UP, 1), (UP, 2), (UP, 2), (UP, 3)]


# ------------------------------------------------------------ the program

@pytest.fixture(scope="module")
def cluster_pc(tmp_path_factory):
    _gcc()
    d = tmp_path_factory.mktemp("pc")
    cp = subprocess.run(["make", "-s", "-C", str(CLUSTER), "cluster-pc", "OUT=%s" % d], capture_output=True, text=True, timeout=600)
    assert cp.returncode == 0, cp.stderr
    return d / "cluster-pc"


SCENE = textwrap.dedent("""
    import socket, subprocess, sys, time
    sys.dont_write_bytecode = True
    sys.path.insert(0, sys.argv[1])
    import clfeed as cf
    def ip(*w):
        subprocess.run(["ip", "link", *w], check=True)
    ip("set", "lo", "up")
    ip("add", "n0", "type", "veth", "peer", "name", "n1")
    ip("set", "n0", "up"), ip("set", "n1", "up")
    p = subprocess.Popen([*sys.argv[2:]], stdout=subprocess.PIPE, text=True)
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    seq = 0
    def run(seconds, feed=False):
        global seq
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            seq += 1
            if feed:
                s.sendto(cf.encode2(seq, 0, v=20.0, gear=3, engage=0, takeover=0), ("127.0.0.1", cf.PORT))
            time.sleep(0.04)
    def say(what):
        print("#", what, flush=True)
    assert p.stdout.readline() == "qnx-cluster: ready\\n"
    run(5, feed=True)
    ip("set", "n1", "down"); run(1.5, feed=True)
    ip("set", "n1", "up"); run(1.5)
    ip("set", "n1", "down"); run(1.5)
    ip("set", "n1", "up"); run(1.5)
    p.terminate()
    print(p.stdout.read(), end="")
    sys.exit(p.wait())
""")


def shown(cluster_pc, tmp_path, *args):
    wrap = [shutil.which("unshare") or "unshare", "-rn"]
    if shutil.which("ip") is None or subprocess.run([*wrap, "true"], capture_output=True).returncode != 0:
        pytest.skip("needs ip, and a user who may make a network namespace")
    cp = subprocess.run([*wrap, sys.executable, "-c", SCENE, str(CLUSTER), str(cluster_pc), str(tmp_path), "1000", "0",
                         "--renderer", "v2", "--size", "1920x1080", *args], capture_output=True, text=True, timeout=120)
    assert cp.returncode == 0, cp.stderr
    return [ln[len("qnx-cluster: shows "):] for ln in cp.stdout.splitlines() if ln.startswith("qnx-cluster: shows ")]


def test_a_link_that_is_down_is_its_own_card_and_a_silent_feed_keeps_its(cluster_pc, tmp_path):
    got = shown(cluster_pc, tmp_path, "--feed-link", "n0")
    # the link goes down once while the feed still comes in, by another way: a value that is live has no card over it
    assert got[got.index("PRIMARY card none"):] == ["PRIMARY card none", "NO-DATA card E01", "NO-DATA card E04", "NO-DATA card E01"]


def test_without_the_option_a_lost_link_is_a_silent_feed(cluster_pc, tmp_path):
    got = shown(cluster_pc, tmp_path)
    assert got[got.index("PRIMARY card none"):] == ["PRIMARY card none", "NO-DATA card E01"]


@pytest.mark.parametrize("args, why", [
    ("--feed-link n0", "--renderer v2 only"), ("--renderer v1 --feed-link n0", "--renderer v2 only"),
    ("--renderer v2 --feed-link", "once, an interface's name"), ("--renderer v2 --feed-link n0 --feed-link n0", "once, an interface's name"),
    ("--renderer v2 --feed-link a-name-of-16-letters", "once, an interface's name")])
def test_the_option_s_refusals(cluster_pc, tmp_path, args, why):
    cp = subprocess.run([str(cluster_pc), str(tmp_path), "1", "1", *args.split()], capture_output=True, text=True, timeout=60)
    assert (cp.returncode, cp.stdout) == (2, "") and why in cp.stderr


def test_the_pi_4_s_start_lines_name_the_cable_s_interface_and_not_the_bridge():
    for name in ("udp", "score"):
        words = (CLUSTER / "pi4" / name / "args").read_text(encoding="ascii").split()
        assert words[words.index("--feed-link") + 1] == "genet0", name
