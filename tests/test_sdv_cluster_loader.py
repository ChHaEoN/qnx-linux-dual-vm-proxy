"""The loader of the cluster's sets on the Pi 4's QNX host: sdv/cluster/host/sdv-set.sh.

It runs here as a copy whose folders (/sdv, /proc/boot, /tmp) lie under the test's own, with stand-ins for cl-super (it says
how it was started and ends as the test has it), slay, df and mount. Needs dash or bash and openssl on Linux.

- The image's own set is the last one: when its cl-super gives up it is started again, each time, and only a stop on request
  (exit 0) ends it. A marked set that gives up makes way for the next, as before; that needs a cl-super that does give up.
- The feed's sender is always named, and it is the Orin as long as its address is there and good, after a round that gave up
  too. Else the cluster hears this host alone, on which nothing sends a feed, and says so. A round after one that gave up binds to no
  address, so one that cannot be bound to costs no picture. A set whose options name no sender is refused.
- One loader at a time; a stop is taken in the pause between two rounds as well; a cluster that hangs is ended.
- On this host a script asks about the one path it needs; `mount` with no argument and `df` with no path are not run.
- sdv-host.sh takes only addresses the cluster takes.

What this does NOT show: QNX's shell and tools, Screen, the board.
"""
import hashlib
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

CLUSTER = Path(__file__).resolve().parent.parent / "sdv" / "cluster"
SCRIPT, HOST_SCRIPT = CLUSTER / "host" / "sdv-set.sh", CLUSTER / "host" / "sdv-host.sh"
SHELLS = [s for s in ("dash", "bash", "ksh") if shutil.which(s)]
pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux") or not SHELLS or not shutil.which("openssl"),
                                reason="needs a POSIX shell and openssl on Linux")

STAND = {
    # one line per start; it ends with the next number of $T/ends, 0 (a stop on request) when none is left
    "boot/cl-super": """#!/bin/sh
echo "$*" >> "$T/starts"
[ -f "$T/refuses" ] && case "$*" in *" --feed-ends "*|*" --feed-bind "*) exit 1 ;; esac
[ -f "$T/hold" ] && { echo $$ > "$T/held"; exec tail -f /dev/null; }
echo "a line of cl-super's" >&2
read -r rc < "$T/ends" || rc=0
sed -i 1d "$T/ends"
exit "$rc"
""",
    "bin/slay": '#!/bin/sh\necho "slay $*" >> "$T/calls"\n[ -z "$ASK" ] || [ "$3" != "$ASK" ] || : > "$T/tmp/sdv-set.stop"\n',
    "bin/ifconfig": '#!/bin/sh\nexit 0\n',
    "bin/sleep": '#!/bin/sh\necho "sleep $*" >> "$T/calls"\n',
    "bin/mount": '#!/bin/sh\necho "mount $*" >> "$T/calls"\n',
    "bin/df": '#!/bin/sh\necho "df $*" >> "$T/calls"\n[ -f "$T/ramdisk" ] && echo "/dev/scdisk0 20000 40 19960 1% $2/"\nexit 0\n',
}

MASK = ".".join(["255"] * 3 + ["0"])            # a netmask; written out it would read as an address


class Host:
    def __init__(self, shell, d):
        self.shell, self.d = shell, d
        for sub in ("boot", "bin", "tmp", "sdv/cluster"):
            (d / sub).mkdir(parents=True)
        for name, text in STAND.items():
            (d / name).write_text(text, encoding="ascii")
            (d / name).chmod(0o755)
        for script, name in ((SCRIPT, "loader.sh"), (HOST_SCRIPT, "host.sh")):
            text = script.read_text(encoding="ascii")
            # in one pass: the test's own folder may lie under /tmp, and a path put in must not be read again
            text = re.sub(r"(?<![\w./])(/sdv/|/proc/boot|/tmp/)", lambda m: str(d) + {"/proc/boot": "/boot"}.get(m[1], m[1]), text)
            (d / name).write_text(text, encoding="ascii")
        shutil.copy(d / "host.sh", d / "boot" / "sdv-host.sh")
        (d / "boot" / "sdv-host.sh").chmod(0o755)

    def ends(self, host="127.0.0.2", peer="127.0.0.3", text="HOST_ADDR=%s\nPEER_ADDR=%s\n"):
        """The file that sdv-host.sh net writes."""
        (self.d / "tmp/sdv-net").write_text(text % (host, peer) if "%" in text else text, encoding="ascii")

    def set(self, *names, **args):
        """A whole set with these files besides its program, and the options in args."""
        tmp = self.d / "new"
        tmp.mkdir()
        files = dict({"qnx-cluster": "x\n", "args": args.get("args", "--renderer v2 --feed-ends /tmp/sdv-net")}, **{n: "x\n" for n in names})
        if "gw_args" in args:
            files.update({"gw.args": args["gw_args"], "cl-gw": "x\n"})
        for n, text in files.items():
            (tmp / n).write_text(text + ("" if text.endswith("\n") else "\n"), encoding="ascii")
            (tmp / n).chmod(0o755)
        sums = "".join("%s  %s\n" % (hashlib.sha256((tmp / n).read_bytes()).hexdigest(), n) for n in sorted(files))
        (tmp / "SUMS").write_text(sums, encoding="ascii")
        name = hashlib.sha256(sums.encode("ascii")).hexdigest()[:16]
        tmp.rename(self.d / "sdv" / "cluster" / name)
        return name

    def mark(self, which, name):
        (self.d / "sdv" / "cluster" / which).write_text(name + "\n", encoding="ascii")

    def net(self, text, default="HOST_ADDR=127.0.0.2\nHOST_MASK=%s\nPEER_ADDR=127.0.0.3\n" % MASK):
        """sdv-host.sh net with this net.conf; the two lines it wrote for the loader."""
        (self.d / "sdv/etc").mkdir(exist_ok=True)
        (self.d / "sdv/etc/net.conf").write_text(text, encoding="ascii")
        (self.d / "boot/net.default").write_text(default, encoding="ascii")
        (self.d / "boot/ntp.conf.in").write_text("server @ORIN_ADDR@\n", encoding="ascii")
        env = dict(os.environ, PATH="%s:%s" % (self.d / "bin", os.environ["PATH"]))
        r = subprocess.run([self.shell, str(self.d / "host.sh"), "net"], capture_output=True, text=True, timeout=60, env=env)
        self.said = r.stdout.splitlines()
        return self.lines("tmp/sdv-net")

    def run(self, *args, ends=(), ask=""):
        """ask: the program whose clearing away a stop is asked for at."""
        (self.d / "ends").write_text("".join("%d\n" % e for e in ends), encoding="ascii")
        env = dict(os.environ, T=str(self.d), ASK=ask, PATH="%s:%s" % (self.d / "bin", os.environ["PATH"]))
        r = subprocess.run([self.shell, str(self.d / "loader.sh"), *args], capture_output=True, text=True, timeout=60, env=env)
        self.said = [ln.replace("sdv-set: ", "", 1) for ln in r.stdout.splitlines()]
        return r.returncode

    def lines(self, name):
        p = self.d / name
        return p.read_text(encoding="ascii").splitlines() if p.exists() else []


@pytest.fixture(params=SHELLS)
def host(request, tmp_path):
    return Host(request.param, tmp_path)


def test_the_image_s_set_is_started_again_each_time_its_supervisor_gives_up(host):
    host.ends()
    assert host.run("boot", ends=[1] * 7 + [137, 0]) == 0
    assert len(host.lines("starts")) == 9 and all("%s/boot/qnx-cluster" % host.d in ln for ln in host.lines("starts"))
    assert host.lines("calls") == ["slay -f -Q qnx-cluster", "sleep 1", "slay -f -Q -s 9 qnx-cluster", "sleep 5"] * 8, \
        "a wait before each, and no second cluster, not of one that hangs either"
    assert host.said[-1] == "image stopped on request" and "image is down (cl-super 137): again in 5 s" in host.said
    assert len(host.lines("tmp/qh-cluster.txt")) == len(host.lines("tmp/qh-cluster.txt.1")) == 1, "the log in memory does not grow"


def test_a_second_party_can_read_that_the_display_program_was_given_up(host):
    """cl-super keeps the file; the loader names it for the display program alone, and says what is in it."""
    host.ends()
    (host.d / "ramdisk").touch()
    host.mark("ok", host.set(gw_args="in --ends /tmp/sdv-net"))
    assert host.run("boot", ends=[1, 1, 0]) == 0
    signed = [ln.split(" --child ")[1].split()[0] for ln in host.lines("starts") if ln.startswith("--sign %s/tmp/sdv-set.down " % host.d)]
    assert signed and set(signed) == {"cluster"} and any(ln.startswith("--child gw ") for ln in host.lines("starts"))
    assert host.run("status") == 0 and host.said[-1] == "display not given up"
    (host.d / "tmp/sdv-set.down").write_text("cluster: exit 1; down: 10 starts in 60000 ms are spent\n", encoding="ascii")
    assert host.run("status") == 0
    assert host.said[-1] == "display given up: cluster: exit 1; down: 10 starts in 60000 ms are spent"


def test_a_stop_on_request_starts_nothing_more(host):
    assert host.run("boot", ends=[0, 1, 1]) == 0
    assert len(host.lines("starts")) == 1 and host.lines("calls") == []


def heard(host):
    """Of each start, whom its cluster takes the feed from, and with "bound" whether it binds to an address."""
    out = []
    for ln in host.lines("starts"):
        peer = re.search(r" --feed-peer (\S+)", ln)
        named = "127.0.0.3" if " --feed-ends " in ln else peer and peer[1]
        who = {"127.0.0.3": "the Orin", "127.0.0.1": "nobody"}.get(named, "everybody")
        out.append(who + (", bound" if " --feed-ends " in ln or " --feed-bind 127.0.0.1 " in ln else ""))
    return out


def test_a_cluster_that_gave_up_with_the_orin_s_address_starts_again_with_it(host):
    host.ends()
    assert host.run("boot", ends=[1, 1, 1, 0]) == 0
    assert heard(host) == ["the Orin, bound"] + ["the Orin"] * 3, "a cause that passed costs no value"
    assert host.said.count("until the next boot the image's cluster names its sender and binds to no address") == 1
    assert not any("NO DATA" in ln or "127.0.0" in ln for ln in host.said)
    assert host.run("boot", ends=[1, 0]) == 0 and heard(host)[4] == "the Orin, bound", "the next boot binds again"
    assert "binds to no address" in host.lines("tmp/qh-cluster.txt")[0], "in the log of the round it is true for"


@pytest.mark.parametrize("known, who", [(True, "the Orin"), (False, "nobody")])
def test_an_address_that_cannot_be_bound_to_costs_one_round_and_no_picture(host, known, who):
    """The host's own address, or loopback: cl-super gives up, and the round after it runs."""
    (host.d / "refuses").touch()
    if known:
        host.ends()
    assert host.run("boot", ends=[0]) == 0
    assert heard(host) == [who + ", bound", who]


BAD = ["x\n", "", "HOST_ADDR=127.0.0.2\n", "HOST_ADDR=127.0.0.2\nPEER_ADDR=127.0.0.3", "HOST_ADDR=127.0.0.2\nPEER_ADDR=127.0.0.2\n",
       "HOST_ADDR=127.0.0.2\nPEER_ADDR=203.0.113.3\n", "HOST_ADDR=127.0.0.2\nPEER_ADDR=127.0.0.3\nx\n",
       "HOST_ADDR=127.0.0.2\nHOST_ADDR=127.0.0.4\nPEER_ADDR=127.0.0.3\n", "HOST_ADDR=127.0.0.2\r\nPEER_ADDR=127.0.0.3\r\n",
       "HOST_ADDR=_ADDR\nHOST=127.0.0.2\nPEER_ADDR=127.0.0.3\n", "HOST_ADDR=$(id)\nPEER_ADDR=127.0.0.3\n"]


@pytest.mark.parametrize("text", [None, *BAD])
def test_without_two_good_addresses_the_image_s_cluster_runs_hears_nobody_and_says_so(host, text):
    if text is not None:
        host.ends(text=text)
    assert host.run("boot", ends=[1, 1, 0]) == 0
    assert heard(host) == ["nobody, bound", "nobody", "nobody"]
    assert sum("the image's cluster hears no host and shows NO DATA" in ln for ln in host.said) == 1
    assert sum("hears no host" in ln for ln in host.lines("tmp/qh-cluster.txt")) == 1, "in each round's log"


def test_what_the_loader_takes_for_two_good_addresses_the_cluster_takes_too(host, tmp_path):
    """Else the loader would start it with a file that it refuses, for good."""
    cc = shutil.which("gcc") or pytest.skip("needs gcc")
    (tmp_path / "e.c").write_text('#include "cl_ends.h"\nint main(int c, char **v) { cl_ends e; return c < 2 || cl_ends_read(v[1], &e) != 0; }\n',
                                  encoding="ascii")
    subprocess.run([cc, "-I", str(CLUSTER.parent / "score"), "-o", str(tmp_path / "e"), str(tmp_path / "e.c")], check=True, timeout=60)
    both = []
    for text in ["HOST_ADDR=%s\nPEER_ADDR=%s\n", "PEER_ADDR=127.0.0.3\nHOST_ADDR=127.0.0.2\n"] + BAD:
        host.ends(text=text)
        shell = subprocess.run([host.shell, str(host.d / "host.sh"), "ends"], capture_output=True, text=True, timeout=60)
        assert shell.stdout + shell.stderr == ""
        both.append((shell.returncode, subprocess.run([str(tmp_path / "e"), str(host.d / "tmp/sdv-net")], timeout=60).returncode))
    assert both[:2] == [(0, 0)] * 2 and all(shell == 1 for shell, _c in both[2:]), both


def test_the_file_of_the_addresses_may_come_late(host):
    host.ends()
    (host.d / "tmp/sdv-net").rename(host.d / "late")
    (host.d / "bin/sleep").write_text('#!/bin/sh\n[ "$1" != 5 ] || cp "$T/late" "$T/tmp/sdv-net"\n', encoding="ascii")
    assert host.run("boot", ends=[137, 0]) == 0
    assert heard(host) == ["nobody, bound", "the Orin, bound"]


@pytest.mark.parametrize("args, ok", [
    ("--renderer v2", 0), ("--renderer v2 --feed-ends", 0), ("--renderer v2 --feed-peer --heartbeat", 0), ("--renderer v2 --feed-bind HOST_ADDR", 0),
    ("--renderer v2 --feed-ends /tmp/sdv-net", 1), ("--feed-bind HOST_ADDR --feed-peer PEER_ADDR --renderer v2", 1)])
def test_a_set_that_names_no_sender_is_refused(host, args, ok):
    host.ends()
    name = host.set(args=args)
    host.mark("ok", name)
    assert host.run("boot", ends=[0]) == 0 and len(host.lines("starts")) == 1
    assert (name in host.lines("starts")[0]) == bool(ok) and any("name no sender" in ln for ln in host.said) == (not ok)
    assert "everybody" not in heard(host)


@pytest.mark.parametrize("gw_args, ok", [("in --config pi4.json --ends /tmp/sdv-net", 1), ("in --peer 127.0.0.3", 1), ("in --config pi4.json", 0)])
def test_a_gateway_that_names_no_sender_refuses_its_set(host, gw_args, ok):
    (host.d / "ramdisk").touch()
    assert host.run("check", host.set(gw_args=gw_args)) == 1 - ok
    assert ok or host.said[-1].endswith("its options name no sender for the feed")


def test_a_supervisor_that_was_killed_does_not_cut_off_the_orin(host):
    host.ends()
    assert host.run("boot", ends=[137, 143, 0]) == 0
    assert heard(host) == ["the Orin, bound"] * 3


def test_a_stop_asked_for_between_two_rounds_starts_nothing_more(host):
    assert host.run("boot", ends=[1, 1, 1], ask="qnx-cluster") == 0
    assert len(host.lines("starts")) == 1 and host.said[-1] == "stopped on request"
    good = host.set("a")
    host.mark("ok", good)
    assert host.run("boot", ends=[1, 1], ask="qnx-cluster") == 0 and len(host.lines("starts")) == 2


def test_one_loader_runs_at_a_time_and_stop_ends_it(host):
    (host.d / "hold").touch()
    env = dict(os.environ, T=str(host.d), ASK="", PATH="%s:%s" % (host.d / "bin", os.environ["PATH"]))
    first = subprocess.Popen([host.shell, str(host.d / "loader.sh"), "boot"], env=env, stdout=subprocess.DEVNULL)
    try:
        for _ in range(600):
            if host.lines("held"):
                break
            time.sleep(0.05)
        assert host.run("boot") == 1 and host.said == ["a loader runs already"]
        assert len(host.lines("starts")) == 1 and host.lines("calls") == []
        assert host.run("stop") == 1 and host.said == ["the loader still runs"], "this slay ends nothing"
        os.kill(int(host.lines("held")[0]), signal.SIGTERM)
        assert first.wait(30) == 0 and len(host.lines("starts")) == 1
        assert host.run("stop") == 0 and host.said == ["no loader runs"]
        (host.d / "hold").unlink()
        assert host.run("boot", ends=[0]) == 0 and len(host.lines("starts")) == 2, "a stop holds until the next boot only"
    finally:
        for n in host.lines("held"):
            subprocess.run(["kill", "-9", n], stderr=subprocess.DEVNULL)
        first.kill()
        first.wait()


NET = "HOST_ADDR=%s\nHOST_MASK=" + MASK + "\nPEER_ADDR=%s\n"


@pytest.mark.parametrize("n, ok", [((127, 0, 0, 9), 1), ((10, 0, 0, 9), 1), ((172, 16, 0, 9), 1), ((172, 31, 0, 9), 1), ((192, 168, 0, 9), 1),
                                   ((172, 15, 0, 9), 0), ((172, 32, 0, 9), 0), ((192, 167, 0, 9), 0), ((203, 0, 113, 9), 0),
                                   ((169, 254, 0, 9), 0), ((0, 0, 0, 0), 0), ((10, 0, 0, "09"), 0), ((10, 0, 9), 0)])
def test_the_host_script_takes_only_addresses_the_cluster_takes(host, n, ok):
    addr = ".".join(str(x) for x in n)
    for text in (NET % (addr, "127.0.0.3"), NET % ("127.0.0.2", addr)):
        got = host.net(text)
        assert (addr in "".join(got)) == bool(ok) and len(got) == 2, host.said
        assert host.said[-1] == "sdv-host: address from the %s" % ("card" if ok else "image")
        assert not any(addr in ln for ln in host.said)


def test_every_option_the_loader_passes_is_the_cluster_s():
    """With an option its program does not know the image's cluster would not start."""
    text = SCRIPT.read_text(encoding="ascii")
    passed = set(re.findall(r"--[a-z][a-z0-9-]*", " ".join(re.findall(r'(?:IMG_ARGS|from)="([^"]*)"', text))))
    known = set(re.findall(r'"(--[a-z][a-z0-9-]*)"', (CLUSTER / "cl_app.c").read_text(encoding="utf-8")))
    assert passed == {"--renderer", "--heartbeat", "--size", "--feed-ends", "--feed-bind", "--feed-peer"} and passed <= known, passed - known


def test_a_marked_set_that_is_down_makes_way_and_the_image_s_is_then_kept(host):
    new, good = host.set("a"), host.set("b")
    host.mark("try", new)
    host.mark("ok", good)
    assert host.run("boot", ends=[1, 1, 1, 1, 0]) == 0
    where = [re.search(r"(\w+)/qnx-cluster", ln).group(1) for ln in host.lines("starts")]
    assert where == [new, good, "boot", "boot", "boot"]
    assert not (host.d / "sdv/cluster/try").exists() and (host.d / "sdv/cluster/ok").exists()


def test_a_marked_set_that_is_stopped_on_request_is_not_followed_by_another(host):
    host.mark("ok", host.set("a"))
    assert host.run("boot", ends=[0]) == 0 and len(host.lines("starts")) == 1


def test_an_s_core_set_is_checked_without_mount_and_refused_without_its_ram_disk(host):
    name = host.set(gw_args="in --ends x")
    assert host.run("check", name) == 1 and "/tmp_discovery" in host.said[-1]
    (host.d / "ramdisk").touch()
    assert host.run("check", name) == 0
    assert host.lines("calls") == ["df -k /tmp_discovery"] * 2


def test_no_line_runs_mount_or_a_df_without_a_path():
    code = [ln.split("#")[0] for ln in SCRIPT.read_text(encoding="ascii").splitlines()]
    assert not [ln for ln in code if re.search(r"(^|[^\w/])mount\b(?! as|ed)", re.sub(r'"[^"$]*"', "", ln))]
    assert [ln for ln in code if re.search(r"\bdf\b", ln)] and all("df -k /tmp_discovery" in ln for ln in code if re.search(r"\bdf\b", ln))


def test_a_changed_or_added_file_refuses_the_set(host):
    name = host.set("a")
    assert host.run("check", name) == 0
    (host.d / "sdv/cluster" / name / "a").write_text("y\n", encoding="ascii")
    assert host.run("check", name) == 1 and "a differs" in host.said[-1]
    host.mark("ok", name)
    assert host.run("boot", ends=[0]) == 0 and "boot/qnx-cluster" in host.lines("starts")[0]


@pytest.mark.parametrize("script", [SCRIPT, HOST_SCRIPT], ids=lambda p: p.name)
def test_the_scripts_are_ascii_lf_and_hold_no_address_but_loopback(script):
    raw = script.read_bytes()
    assert b"\r" not in raw and raw.isascii() and set(re.findall(rb"\d+\.\d+\.\d+\.\d+", raw)) <= {b"127.0.0.1"}
    if sys.platform.startswith("linux"):
        assert script.stat().st_mode & stat.S_IRUSR
