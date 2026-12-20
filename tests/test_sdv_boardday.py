"""sdv/boardday/pf-cloud-day.sh: the cloud-on board-day preflight.

The script is fed to bash on stdin, as the board day feeds it (`bash -s -- --shape out`), with stubs first on PATH for
every command it may call (ip, ss, sudo, iptables, ip6tables, nft, sysctl, getent) and for three it must never call
(nmcli, iw, hostname), and a scratch sysfs root in PF_SYSFS, its only test seam. Each stub logs its call and answers
from a file named after its argv; an argv with no answer fails. sudo is a pass-through (it insists on -n), a refusal,
or a pass-through that first reads its stdin and logs how much it found.
Every value is a documentation value: RFC 5737 and 2001:db8:: addresses, .invalid hosts, the documentation account id.
The link shape's Ethernet address alone is an RFC 1918 /24, as PF-3 requires there.

Does not demonstrate: that the board's ip, ss, iptables, nft and getent print what the stubs print (the stubs' forms are
written from iproute2's, ss's and iptables' usual output, not read on the board); anything a board day shows.
"""
import collections
import os
import re
import shutil
import subprocess

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
SCRIPT = os.path.join(REPO, "sdv", "boardday", "pf-cloud-day.sh")
README = os.path.join(REPO, "sdv", "boardday", "README.md")


def _find_bash():
    """A bash that can read this checkout and leaves PATH alone (test_aws_tooling.py's screening: the WindowsApps WSL
    alias cannot open a drive-letter path, and Git's bin\\bash.exe puts its own directories ahead of the stubs)."""
    pf = os.environ.get("ProgramFiles", r"C:\Program Files")
    marker = HERE
    for c in (os.path.join(pf, "Git", "usr", "bin", "bash.exe"), shutil.which("bash")):
        if not c or not os.path.exists(c):
            continue
        r = subprocess.run([c, "-c", 'test -r "$1" && echo ok', "_", __file__], capture_output=True, text=True)
        if r.returncode != 0 or r.stdout.strip() != "ok":
            continue
        e = dict(os.environ, PATH=marker + os.pathsep + os.environ.get("PATH", ""))
        r = subprocess.run([c, "-c", 'printf %s "${PATH%%:*}"'], capture_output=True, text=True, env=e)
        if r.stdout.strip().rstrip("/").replace("\\", "/").lower().endswith("/" + os.path.basename(marker).lower()):
            return c
    return None


BASH = _find_bash()
pytestmark = pytest.mark.skipif(BASH is None, reason="no bash here that reads this checkout and keeps PATH as given")

W, E = "wlP1p1s0", "enP8p1s0"
EP = "iot-endpoint.example.invalid"
REG = "123456789012.dkr.ecr.us-east-1.amazonaws.com"
API = "api.ecr.us-east-1.amazonaws.com"
S3 = "s3.us-east-1.amazonaws.com"
W4, GW4, W6 = "192.0.2.10", "192.0.2.1", "2001:db8::10"
EP4A, EP4B = "198.51.100.7", "198.51.100.8"
REG4, API4, S34 = "203.0.113.20", "203.0.113.21", "203.0.113.22"
BR4, DK4 = "203.0.113.1", "198.51.100.1"
E4 = "172.31.254.2"
SSID, MAC, BOARD = "pf-ssid-example", "02:00:5e:00:53:01", "orin-board.invalid"
CANNED = [W4, GW4, W6, EP4A, EP4B, REG4, API4, S34, BR4, DK4, E4, "fe80::", EP, REG, API, S3, "123456789012", SSID,
          MAC, BOARD, "example.invalid", "us-east-1"]
IPV4_RE = re.compile(r"(?<![\d.])\d{1,3}(?:\.\d{1,3}){3}(?![\d.])")
MAC_RE = re.compile(r"(?i)\b[0-9a-f]{2}(?::[0-9a-f]{2}){5}\b")
TBO4 = ("the Ethernet goes in only on the owner's word, with the Orin off; this script cannot see when it went "
        "in")
STUBBED = ("ip", "ss", "sudo", "iptables", "ip6tables", "nft", "sysctl", "getent")
NEVER = ("nmcli", "iw", "hostname")

STUB = r"""#!/bin/bash
n=${0##*/}
{ printf '%s' "$n"; printf ' %s' "$@"; printf '\n'; } >> "$STUB_LOG"
k=$n
for a in "$@"; do k="${k}_$a"; done
k=$(printf '%s' "$k" | tr -c 'A-Za-z0-9._-' '_')
f=$STUB_DIR/answers/$k
if [ -f "$f.out" ]; then
	cat "$f.out"
	rc=0
	[ -f "$f.rc" ] && rc=$(cat "$f.rc")
	exit "$rc"
fi
echo "stub $n: no answer" >&2
exit 2
"""
SUDO = r"""#!/bin/bash
{ printf 'sudo'; printf ' %s' "$@"; printf '\n'; } >> "$STUB_LOG"
if [ "${STUB_SUDO:-pass}" = refuse ]; then
	echo "sudo: a password is required" >&2
	exit 1
fi
[ "${1:-}" = -n ] || { echo "stub sudo: not -n" >&2; exit 97; }
shift
if [ "${STUB_SUDO:-pass}" = eat ]; then    # a sudo that reads its stdin, as a pty-relaying one may
	wc -c >> "$STUB_LOG.stdin"
fi
exec "$@"
"""


def key(argv):
    return re.sub(r"[^A-Za-z0-9._-]", "_", "_".join(argv))


def addr_line(i, dev, fam, addr, extra):
    return "%d: %s    %s %s %s %s\\       valid_lft forever preferred_lft forever\n" % (i, dev, fam, addr, extra, dev)


def route_get(a, dev=W):
    return "%s via %s dev %s src %s uid 1000 \n    cache \n" % (a, GW4, dev, W4)


def ahosts(host, *addrs):
    out = ""
    for i, a in enumerate(addrs):
        out += "%-15s STREAM %s\n%-15s DGRAM  \n%-15s RAW    \n" % (a, host if i == 0 else "", a, a)
    return out


IPTABLES_DOCKER = """-P INPUT ACCEPT
-P FORWARD DROP
-P OUTPUT ACCEPT
-N DOCKER
-N DOCKER-ISOLATION-STAGE-1
-N DOCKER-ISOLATION-STAGE-2
-N DOCKER-USER
-A FORWARD -j DOCKER-USER
-A FORWARD -j DOCKER-ISOLATION-STAGE-1
-A FORWARD -o docker0 -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT
-A FORWARD -o docker0 -j DOCKER
-A FORWARD -i docker0 ! -o docker0 -j ACCEPT
-A FORWARD -i docker0 -o docker0 -j ACCEPT
-A DOCKER-ISOLATION-STAGE-1 -i docker0 ! -o docker0 -j DOCKER-ISOLATION-STAGE-2
-A DOCKER-ISOLATION-STAGE-1 -j RETURN
-A DOCKER-ISOLATION-STAGE-2 -o docker0 -j DROP
-A DOCKER-ISOLATION-STAGE-2 -j RETURN
-A DOCKER-USER -j RETURN
"""
NFT = """table ip filter {
	chain DOCKER {
	}
	chain FORWARD {
		type filter hook forward priority filter; policy drop;
		counter packets 0 bytes 0 jump DOCKER-USER
		oifname "docker0" ct state related,established counter packets 0 bytes 0 accept
	}
	chain DOCKER-USER {
		counter packets 0 bytes 0 return
	}
}
table ip nat {
	chain POSTROUTING {
		type nat hook postrouting priority srcnat; policy accept;
		oifname != "docker0" ip saddr 198.51.100.0/24 counter packets 0 bytes 0 masquerade comment "%s %s"
	}
}
""" % (SSID, BOARD)
SS = """tcp   LISTEN 0      128           0.0.0.0:22         0.0.0.0:*    users:(("sshd",pid=801,fd=3),("systemd",pid=1,fd=58))
tcp   LISTEN 0      128              [::]:22            [::]:*    users:(("sshd",pid=801,fd=4),("systemd",pid=1,fd=59))
udp   UNCONN 0      0     0.0.0.0%%%s:68         0.0.0.0:*    users:(("NetworkManager",pid=700,fd=25))
udp   UNCONN 0      0       127.0.0.53%%lo:53         0.0.0.0:*    users:(("systemd-resolve",pid=600,fd=13))
tcp   LISTEN 0      4096        127.0.0.1:631        0.0.0.0:*    users:(("cupsd",pid=900,fd=7))
tcp   LISTEN 0      4096            [::1]:631           [::]:*    users:(("cupsd",pid=900,fd=6))
tcp   LISTEN 0      16         %s:7100        0.0.0.0:*    users:(("monitor-bridge",pid=950,fd=3))
tcp   LISTEN 0      4096       %s:55555       0.0.0.0:*    users:(("docker-proxy",pid=990,fd=4))
""" % (W, BR4, DK4)


def base_answers(shape):
    a = {
        ("ip", "-o", "addr", "show", "dev", W): addr_line(3, W, "inet", W4 + "/24", "brd 192.0.2.255 scope global dynamic")
        + addr_line(3, W, "inet6", W6 + "/64", "scope global dynamic") + addr_line(3, W, "inet6", "fe80::10/64", "scope link"),
        ("ip", "-4", "route", "show", "table", "all", "default"):
            "default via %s dev %s proto dhcp src %s metric 600 \n" % (GW4, W, W4),
        ("ip", "-6", "route", "show", "table", "all", "default"): "default via fe80::1 dev %s proto ra metric 600 pref medium\n" % W,
        ("getent", "ahosts", EP): ahosts(EP, EP4A, EP4B),
        ("ip", "route", "get", EP4A): route_get(EP4A),
        ("ip", "route", "get", EP4B): route_get(EP4B),
        ("getent", "ahosts", REG): ahosts(REG, REG4),
        ("getent", "ahosts", API): ahosts(API, API4),
        ("getent", "ahosts", S3): ahosts(S3, S34),
        ("ip", "route", "get", REG4): route_get(REG4),
        ("ip", "route", "get", API4): route_get(API4),
        ("ip", "route", "get", S34): route_get(S34),
        ("ip", "-o", "addr", "show", "dev", E): "",
        ("sysctl", "-n", "net.ipv4.ip_forward"): "1\n",
        ("sysctl", "-n", "net.ipv4.conf.%s.forwarding" % W): "1\n",
        ("sysctl", "-n", "net.ipv4.conf.%s.forwarding" % E): "1\n",
        ("sysctl", "-n", "net.ipv6.conf.all.forwarding"): "0\n",
        ("iptables", "-S"): IPTABLES_DOCKER,
        ("ip6tables", "-S"): "-P INPUT ACCEPT\n-P FORWARD DROP\n-P OUTPUT ACCEPT\n",
        ("nft", "list", "ruleset"): NFT,
        ("ip", "-br", "link", "show", "master", "br0"): "tap-qnx          UNKNOWN        %s <BROADCAST,MULTICAST,UP,LOWER_UP> \n" % MAC,
        ("ip", "-o", "addr", "show", "dev", "br0"): addr_line(5, "br0", "inet", BR4 + "/24", "brd 203.0.113.255 scope global"),
        ("ip", "-o", "addr", "show", "dev", "docker0"): addr_line(6, "docker0", "inet", DK4 + "/24", "brd 198.51.100.255 scope global"),
        ("ss", "-Hltunp"): SS,
    }
    if shape == "link":
        a[("ip", "-o", "addr", "show", "dev", E)] = (addr_line(2, E, "inet", E4 + "/24", "brd 172.31.254.255 scope global noprefixroute")
                                                    + addr_line(2, E, "inet6", "fe80::2/64", "scope link noprefixroute"))
        a[("ip", "-4", "route", "show", "table", "all", "dev", E)] = (
            "172.31.254.0/24 proto kernel scope link src %s metric 100 \n"
            "local %s table local proto kernel scope host src %s \n"
            "broadcast 172.31.254.255 table local proto kernel scope link src %s \n" % (E4, E4, E4, E4))
        a[("ip", "-6", "route", "show", "table", "all", "dev", E)] = (
            "fe80::/64 proto kernel metric 1024 pref medium\n"
            "local fe80::2 table local proto kernel metric 0 pref medium\n"
            "multicast ff00::/8 table local proto kernel metric 256 pref medium\n")
        a[("ss", "-Hltunp")] = SS + 'tcp   LISTEN 0      16       %s:7300        0.0.0.0:*    users:(("vss-bridge",pid=960,fd=3))\n' % E4
    return a


def base_net(shape):
    n = {
        "lo": {"operstate": "unknown", "carrier": "1"},
        W: {"wireless": True, "operstate": "up", "carrier": "1"},
        E: {"operstate": "down", "carrier": None},
        "br0": {"operstate": "up", "carrier": "1"},
        "docker0": {"operstate": "down", "carrier": "0"},
    }
    if shape == "link":
        n[E] = {"operstate": "up", "carrier": "1", "carrier_down_count": "0"}
    return n


Result = collections.namedtuple("Result", "rc out err lines calls")


class Board:
    def __init__(self, tmp, shape="out"):
        self.tmp = tmp
        self.shape = shape
        self.answers = base_answers(shape)
        self.rcs = {}
        self.net = base_net(shape)
        self.registry = REG
        self.registry_json = None                     # registry.json's whole text, when not {"registry": registry}
        self.connector = "SDV_TWIN_THING=thing-example\nSDV_TWIN_ENDPOINT=%s\nSDV_TWIN_RULE=rule_example\n" % EP

    def answer(self, argv, out, rc=0):
        self.answers[tuple(argv)] = out
        if rc:
            self.rcs[tuple(argv)] = rc

    def _write(self):
        t = self.tmp
        bindir, ans = t / "bin", t / "answers"
        for d in (bindir, ans):
            if d.exists():
                shutil.rmtree(str(d))
            d.mkdir(parents=True)
        for name in STUBBED + NEVER:
            p = bindir / name
            p.write_bytes((SUDO if name == "sudo" else STUB).encode())
            p.chmod(0o755)
        for argv, out in self.answers.items():
            (ans / (key(argv) + ".out")).write_bytes(out.encode())
        for argv, rc in self.rcs.items():
            (ans / (key(argv) + ".rc")).write_bytes(str(rc).encode())
        net = t / "sys" / "class" / "net"
        if net.exists():
            shutil.rmtree(str(net))
        net.mkdir(parents=True)
        for name, attrs in self.net.items():
            d = net / name
            d.mkdir()
            (d / "address").write_bytes((MAC + "\n").encode())
            for f in ("operstate", "carrier", "carrier_down_count"):
                if attrs.get(f) is not None:
                    (d / f).write_bytes((attrs[f] + "\n").encode())
            if attrs.get("wireless"):
                (d / "wireless").mkdir()
            if attrs.get("master"):
                (d / "master").write_bytes(b"")
        (t / "connector.env").write_bytes(self.connector.encode())
        (t / "registry.json").write_bytes((self.registry_json or '{"registry": "%s"}\n' % self.registry).encode())
        log = t / "calls.log"
        log.write_bytes(b"")
        (t / "calls.log.stdin").write_bytes(b"")
        return bindir, log

    def run(self, *extra, args=None, sudo="pass", ota=False, check_clean=True, src=None):
        bindir, log = self._write()
        if args is None:
            args = ["--shape", self.shape, "--connector-env", (self.tmp / "connector.env").as_posix()]
            if ota:
                args += ["--registry-file", (self.tmp / "registry.json").as_posix()]
        env = dict(os.environ, PATH=str(bindir) + os.pathsep + os.environ.get("PATH", ""),
                   PF_SYSFS=(self.tmp / "sys").as_posix(), STUB_DIR=self.tmp.as_posix(), STUB_LOG=log.as_posix(),
                   STUB_SUDO=sudo, LC_ALL="C")
        whole = src is None
        if whole:
            with open(SCRIPT, "rb") as f:
                src = f.read()
        r = subprocess.run([BASH, "-s", "--"] + list(args) + list(extra), input=src, env=env, capture_output=True,
                           timeout=60)
        out, err = r.stdout.decode(), r.stderr.decode()
        calls = [c for c in log.read_bytes().decode().splitlines() if c]
        res = Result(r.returncode, out, err, out.splitlines(), calls)
        if check_clean:
            assert_clean(res)
        if r.returncode != 3 and whole:
            assert res.err == "", res.err             # nothing but a usage error ever reaches stderr
        return res


def assert_clean(res):
    text = res.out + res.err
    for v in CANNED:
        assert v not in text, "the output holds a canned value"
    assert not IPV4_RE.search(text), "the output holds an IPv4 address"
    assert not MAC_RE.search(text), "the output holds a MAC"
    assert "\r" not in text


def line_of(res, n):
    found = [ln for ln in res.lines if ln.startswith("PF-%d " % n)]
    assert len(found) == 1, (n, res.out)
    return found[0]


def assert_all_pass(res):
    assert res.rc == 0, res.out + res.err
    for n in range(1, 9):
        assert line_of(res, n).startswith("PF-%d PASS " % n), res.out
    assert res.lines[-1] == "pf: ALL PASS"
    assert not [ln for ln in res.lines if " NOT " in ln]


def assert_not(res, n, words):
    ln = line_of(res, n)
    assert ln.startswith("PF-%d NOT " % n), res.out
    assert words in ln, (words, ln)
    count = len([x for x in res.lines if re.match(r"PF-[1-8] NOT ", x)])
    assert count >= 1
    assert res.lines[-1] == "pf: NOT %d of 8" % count, res.out
    assert res.rc == 2


@pytest.fixture
def board(tmp_path):
    return Board(tmp_path)


@pytest.fixture
def link(tmp_path):
    return Board(tmp_path, "link")


# --- one PASS per shape --------------------------------------------------------------------------------------------

def test_out_shape_passes(board):
    res = board.run()
    assert_all_pass(res)
    assert line_of(res, 7) == "PF-7 PASS " + TBO4
    assert line_of(res, 8) == "PF-8 PASS links: wifi %s uplink; ethernet %s out (no uplink)" % (W, E)
    assert len(res.lines) == 9


def test_link_shape_with_docker_forwarding_and_drop_policy_passes(link):
    res = link.run()
    assert_all_pass(res)
    assert line_of(res, 7) == "PF-7 PASS %s; carrier_down_count of %s: zero (observed, no verdict)" % (TBO4, E)
    assert line_of(res, 8) == "PF-8 PASS links: wifi %s uplink; ethernet %s link (no uplink)" % (W, E)
    assert "sudo -n iptables -S" in res.calls       # ip_forward is 1 (Docker's): the rules were read


def test_link_shape_carrier_down_count_not_zero_is_observed_without_a_verdict(link):
    link.net[E]["carrier_down_count"] = "3"
    res = link.run()
    assert_all_pass(res)
    assert line_of(res, 7).endswith("carrier_down_count of %s: not zero (observed, no verdict)" % E)
    assert "3" not in line_of(res, 7)


def test_ota_day_routes_the_registry_the_ecr_api_and_s3_hosts(board):
    res = board.run(ota=True)
    assert_all_pass(res)
    assert "sudo -n cat -- " + (board.tmp / "registry.json").as_posix() in res.calls
    for h in (EP, REG, API, S3):
        assert "getent ahosts " + h in res.calls
    for a in (EP4A, EP4B, REG4, API4, S34):
        assert "ip route get " + a in res.calls


def forwarding_off(b):
    for k in ("net.ipv4.ip_forward", "net.ipv4.conf.%s.forwarding" % W, "net.ipv4.conf.%s.forwarding" % E):
        b.answer(["sysctl", "-n", k], "0\n")


def test_forwarding_off_needs_no_rules(board):
    forwarding_off(board)
    res = board.run()
    assert_all_pass(res)
    assert not [c for c in res.calls if c.startswith(("sudo -n iptables", "sudo -n ip6tables", "sudo -n nft"))]


# --- one NOT per check ---------------------------------------------------------------------------------------------

def test_pf1_a_default_route_on_the_ethernet(board):
    board.answer(["ip", "-4", "route", "show", "table", "all", "default"],
                 "default via %s dev %s proto dhcp metric 600 \ndefault via 192.0.2.254 dev %s metric 100 \n" % (GW4, W, E))
    assert_not(board.run(), 1, "an IPv4 default route names " + E)


def test_pf1_an_ipv6_default_via_the_ethernet(board):
    board.answer(["ip", "-6", "route", "show", "table", "all", "default"],
                 "default via fe80::1 dev %s proto ra metric 600 pref medium\n"
                 "default via fe80::99 dev %s proto ra metric 100 pref medium\n" % (W, E))
    assert_not(board.run(), 1, "an IPv6 default route names " + E)


def test_pf1_a_multipath_default_with_a_hop_on_the_ethernet(board):
    board.answer(["ip", "-4", "route", "show", "table", "all", "default"],
                 "default proto static metric 50 \n\tnexthop via %s dev %s weight 1 \n\tnexthop via 192.0.2.254 dev %s weight 1 \n"
                 % (GW4, W, E))
    assert_not(board.run(), 1, "an IPv4 default route names " + E)


def test_pf1_no_ipv4_default_route(board):
    board.answer(["ip", "-4", "route", "show", "table", "all", "default"], "")
    assert_not(board.run(), 1, "no IPv4 default route")


def test_pf1_no_wireless_interface(board):
    board.net[W]["wireless"] = False
    res = board.run()
    assert_not(res, 1, "no wireless interface")
    assert line_of(res, 8).startswith("PF-8 NOT ")


def test_pf1_two_wireless_interfaces(board):
    board.net["wlan1"] = {"wireless": True, "operstate": "up", "carrier": "1"}
    assert_not(board.run(), 1, "more than one wireless interface")


def test_pf1_wifi_without_an_ipv4_address(board):
    board.answer(["ip", "-o", "addr", "show", "dev", W], addr_line(3, W, "inet6", "fe80::10/64", "scope link"))
    assert_not(board.run(), 1, "holds no IPv4 address")


def test_pf1_wifi_without_carrier(board):
    board.net[W]["carrier"] = "0"
    assert_not(board.run(), 1, "has no carrier")


def test_pf1_wifi_not_up(board):
    board.net[W]["operstate"] = "dormant"
    assert_not(board.run(), 1, W + " is not up")


def test_pf1_a_default_route_naming_no_device(board):
    board.answer(["ip", "-4", "route", "show", "table", "all", "default"], "default nhid 5 proto static metric 20 \n")
    assert_not(board.run(), 1, "an IPv4 default route names no device")


def test_pf2_an_endpoint_routed_via_the_ethernet(board):
    board.answer(["ip", "route", "get", EP4B], "%s via 192.0.2.254 dev %s src %s uid 1000 \n    cache \n" % (EP4B, E, W4))
    res = board.run()
    assert_not(res, 2, "an address of the IoT endpoint routes via " + E)


def test_pf2_an_ipv6_address_of_the_endpoint_routed_via_the_ethernet(board):
    v6 = "2001:db8:7::7"
    board.answer(["getent", "ahosts", EP], ahosts(EP, EP4A, v6))
    board.answer(["ip", "route", "get", v6], "%s from :: via fe80::1 dev %s proto ra src 2001:db8:5::7 metric 1024 pref medium\n" % (v6, E))
    assert_not(board.run(), 2, "an address of the IoT endpoint routes via " + E)


def test_pf2_an_endpoint_that_does_not_resolve(board):
    board.answer(["getent", "ahosts", EP], "", rc=2)
    assert_not(board.run(), 2, "the IoT endpoint does not resolve")


def test_pf2_an_address_with_no_route(board):
    board.answer(["ip", "route", "get", EP4A], "", rc=2)
    assert_not(board.run(), 2, "an address of the IoT endpoint has no route")


@pytest.mark.parametrize("addr,role", [(REG4, "the registry host"), (API4, "the ECR API host"), (S34, "the S3 host")])
def test_pf2_an_ota_host_routed_via_the_ethernet(board, addr, role):
    board.answer(["ip", "route", "get", addr], route_get(addr, E))
    assert_not(board.run(ota=True), 2, "an address of %s routes via %s" % (role, E))


@pytest.mark.parametrize("host,role", [(REG, "the registry host"), (API, "the ECR API host"), (S3, "the S3 host")])
def test_pf2_an_ota_host_that_does_not_resolve(board, host, role):
    board.answer(["getent", "ahosts", host], "", rc=2)
    assert_not(board.run(ota=True), 2, role + " does not resolve")


def test_pf2_a_registry_file_whose_registry_is_not_an_ecr_host(board):
    board.registry = "registry.example.invalid"
    assert_not(board.run(ota=True), 2, "the registry file's registry is not an ECR registry host")


def test_pf2_the_registry_file_unread(board):
    res = board.run(ota=True, sudo="refuse")
    assert_not(res, 2, "the registry file unread")


def test_pf2_no_endpoint_in_connector_env(board):
    board.connector = "SDV_TWIN_THING=thing-example\n"
    assert_not(board.run(), 2, "connector.env holds no SDV_TWIN_ENDPOINT")


def test_pf2_connector_env_unreadable(board):
    res = board.run(args=["--shape", "out", "--connector-env", (board.tmp / "absent.env").as_posix()])
    assert_not(res, 2, "connector.env unread")


def test_pf2_two_endpoint_lines_in_connector_env(board):
    board.connector += "SDV_TWIN_ENDPOINT=other-endpoint.example.invalid\n"
    assert_not(board.run(), 2, "connector.env holds no SDV_TWIN_ENDPOINT, or more than one")


def test_pf2_an_endpoint_not_in_a_host_names_form(board):
    """The endpoint is held to a host name's form before it is resolved."""
    board.connector = "SDV_TWIN_THING=thing-example\nSDV_TWIN_ENDPOINT=iot endpoint.example.invalid\n"
    res = board.run()
    assert_not(res, 2, "connector.env's SDV_TWIN_ENDPOINT is not a host name's form")
    assert not [c for c in res.calls if c.startswith("getent")], res.calls


@pytest.mark.parametrize("first", ["mirror", "mirror_registry"])
def test_pf2_a_registry_file_with_another_key_before_the_registry(board, first):
    """The registry is read from its own key, not from the first key of the file nor from a key that ends in registry."""
    board.registry_json = '{"%s": "registry.example.invalid", "registry": "%s"}\n' % (first, REG)
    assert_all_pass(board.run(ota=True))


def test_pf3_carrier_on_the_ethernet_in_the_out_shape(board):
    board.net[E] = {"operstate": "up", "carrier": "1"}
    assert_not(board.run(), 3, E + " has carrier")


def test_pf3_an_ipv4_address_on_the_ethernet_in_the_out_shape(board):
    board.answer(["ip", "-o", "addr", "show", "dev", E], addr_line(2, E, "inet", "192.0.2.77/24", "scope global"))
    assert_not(board.run(), 3, E + " holds an IPv4 address")


def test_pf3_a_global_ipv6_address_on_the_ethernet_in_the_out_shape(board):
    board.answer(["ip", "-o", "addr", "show", "dev", E], addr_line(2, E, "inet6", "2001:db8:5::7/64", "scope global dynamic"))
    assert_not(board.run(), 3, E + " holds a global IPv6 address")


def test_pf3_a_global_ipv6_address_on_the_ethernet_in_the_link_shape(link):
    link.answer(["ip", "-o", "addr", "show", "dev", E], addr_line(2, E, "inet", E4 + "/24", "scope global")
                + addr_line(2, E, "inet6", "2001:db8:5::7/64", "scope global dynamic"))
    assert_not(link.run(), 3, E + " holds a global IPv6 address")


def test_pf3_a_gateway_on_the_ethernet_in_the_link_shape(link):
    link.answer(["ip", "-4", "route", "show", "table", "all", "dev", E],
                "172.31.254.0/24 proto kernel scope link src %s metric 100 \n198.51.100.0/24 via 172.31.254.1 metric 100 \n" % E4)
    assert_not(link.run(), 3, "a route on %s has a gateway" % E)


def test_pf3_a_default_on_the_ethernet_in_the_link_shape(link):
    link.answer(["ip", "-6", "route", "show", "table", "all", "dev", E], "default proto static metric 1024 pref medium\n")
    assert_not(link.run(), 3, "a default route on " + E)


def test_pf3_no_carrier_in_the_link_shape(link):
    link.net[E] = {"operstate": "down", "carrier": None}
    assert_not(link.run(), 3, E + " has no carrier")


def test_pf3_an_address_outside_rfc1918_in_the_link_shape(link):
    link.answer(["ip", "-o", "addr", "show", "dev", E], addr_line(2, E, "inet", "192.0.2.77/24", "scope global"))
    assert_not(link.run(), 3, "not inside an RFC 1918 /24")


def test_pf3_a_prefix_other_than_24_in_the_link_shape(link):
    link.answer(["ip", "-o", "addr", "show", "dev", E], addr_line(2, E, "inet", "10.0.0.2/16", "scope global"))
    assert_not(link.run(), 3, "not inside an RFC 1918 /24")


# 172.15 and 172.32 are the bounds just outside 172.16/12, built from their octets: range bounds, not identifiers.
@pytest.mark.parametrize("addr,ok", [("172.%d.0.2" % 15, False), ("172.16.0.2", True), ("172.31.0.2", True),
                                     ("172.%d.0.2" % 32, False)])
def test_pf3_the_bounds_of_the_172_16_range_in_the_link_shape(link, addr, ok):
    link.answer(["ip", "-o", "addr", "show", "dev", E], addr_line(2, E, "inet", addr + "/24", "scope global"))
    res = link.run()
    if ok:
        assert line_of(res, 3).startswith("PF-3 PASS "), res.out
    else:
        assert_not(res, 3, "not inside an RFC 1918 /24")


def test_pf3_two_ipv4_addresses_in_the_link_shape(link):
    link.answer(["ip", "-o", "addr", "show", "dev", E], addr_line(2, E, "inet", E4 + "/24", "scope global")
                + addr_line(2, E, "inet", "172.31.254.3/24", "scope global secondary"))
    assert_not(link.run(), 3, "more than one IPv4 address")


def test_pf3_the_ethernet_absent(board):
    del board.net[E]
    assert_not(board.run(), 3, E + " is not present")


def test_pf3_carrier_unread_in_the_out_shape(board):
    board.net[E] = {"operstate": "unknown", "carrier": None}
    assert_not(board.run(), 3, E + "'s carrier unread")


def test_pf3_an_ipv6_gateway_on_the_ethernet_in_the_link_shape(link):
    link.answer(["ip", "-6", "route", "show", "table", "all", "dev", E],
                "fe80::/64 proto kernel metric 1024 pref medium\n2001:db8:9::/64 via fe80::1 metric 1024 pref medium\n")
    assert_not(link.run(), 3, "a route on %s has a gateway" % E)


def test_pf3_and_pf8_eth_naming_the_wifi_interface(board):
    res = board.run("--eth", W)
    assert_not(res, 3, "--eth names the Wi-Fi interface")
    assert line_of(res, 8).startswith("PF-8 NOT ")
    assert "--eth names the Wi-Fi interface" in line_of(res, 8)


def test_pf4_forward_policy_accept(board):
    board.answer(["iptables", "-S"], IPTABLES_DOCKER.replace("-P FORWARD DROP", "-P FORWARD ACCEPT"))
    assert_not(board.run(), 4, "iptables: the FORWARD policy is not DROP")


@pytest.mark.parametrize("rule", ["-A FORWARD -i %s -o %s -j ACCEPT" % (W, E),
                                  "-A FORWARD -i %s -o %s -j ACCEPT" % (E, W),
                                  "-A DOCKER-USER -i %s -o %s -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT" % (E, W),
                                  "-A DOCKER-FORWARD -o %s -i %s -j ACCEPT" % (E, W)])
def test_pf4_an_accept_rule_between_the_links(board, rule):
    board.answer(["iptables", "-S"], IPTABLES_DOCKER + rule + "\n")
    assert_not(board.run(), 4, "iptables: an ACCEPT rule forwards between the links")


@pytest.mark.parametrize("rule", ["-A FORWARD -j ACCEPT", "-A DOCKER-USER -i %s -j ACCEPT" % W, "-A FORWARD -o wl+ -j ACCEPT"])
def test_pf4_an_unqualified_accept_rule(board, rule):
    board.answer(["iptables", "-S"], IPTABLES_DOCKER + rule + "\n")
    assert_not(board.run(), 4, "iptables: an ACCEPT rule forwards between the links")


@pytest.mark.parametrize("rule", ["-A FORWARD -i %s ! -o docker0 -j ACCEPT" % W,
                                  "-A FORWARD -i %s -m conntrack --ctstate NEW,ESTABLISHED -j ACCEPT" % E,
                                  "-A FORWARD -o %s -m conntrack ! --ctstate RELATED,ESTABLISHED -j ACCEPT" % W])
def test_pf4_a_negated_docker0_or_a_new_state_is_no_qualifier(board, rule):
    board.answer(["iptables", "-S"], IPTABLES_DOCKER + rule + "\n")
    assert_not(board.run(), 4, "iptables: an ACCEPT rule forwards between the links")


@pytest.mark.parametrize("rule", ["-A FORWARD -i %s -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT" % W,
                                  "-A DOCKER-USER -i br-0123abcd -o %s -j ACCEPT" % W,
                                  "-A FORWARD -i %s -o %s -j DROP" % (W, E),
                                  "-A INPUT -i %s -j ACCEPT" % W])
def test_pf4_rules_that_carry_nothing_between_the_links_pass(board, rule):
    board.answer(["iptables", "-S"], IPTABLES_DOCKER + rule + "\n")
    assert_all_pass(board.run())


def test_pf4_ip6_forwarding_with_an_accept_policy(board):
    board.answer(["sysctl", "-n", "net.ipv6.conf.all.forwarding"], "1\n")
    board.answer(["ip6tables", "-S"], "-P INPUT ACCEPT\n-P FORWARD ACCEPT\n-P OUTPUT ACCEPT\n")
    assert_not(board.run(), 4, "ip6tables: the FORWARD policy is not DROP")


def test_pf4_a_native_forward_hook_outside_iptables_nft(board):
    native = "table inet mine {\n\tchain fwd {\n\t\ttype filter hook forward priority 0; policy accept;\n\t}\n}\n"
    board.answer(["nft", "list", "ruleset"], NFT + native)
    assert_not(board.run(), 4, "unread ruleset")


def test_pf4_rules_unreadable(board):
    board.answer(["iptables", "-S"], "", rc=4)
    assert_not(board.run(), 4, "iptables: the rules unread")


def test_pf4_forwarding_unreadable(board):
    board.answer(["sysctl", "-n", "net.ipv4.ip_forward"], "", rc=255)
    assert_not(board.run(), 4, "forwarding unread")


def test_sudo_refused_is_not_never_pass(board):
    res = board.run(sudo="refuse")
    assert_not(res, 4, "unread")
    assert_not(res, 6, "unread")
    assert "pf: ALL PASS" not in res.out


@pytest.mark.parametrize("rule", [
    '-A FORWARD -i %s -o %s -m comment --comment "was -i docker0 only" -j ACCEPT' % (W, E),
    '-A FORWARD -m comment --comment "old --ctstate ESTABLISHED rule" -j ACCEPT',
    '-A DOCKER-USER -m comment --comment "see -o docker0" -j ACCEPT',
    '-A FORWARD -i %s -o %s -m comment --comment "a \\"quoted\\" -o docker0" -j ACCEPT' % (E, W),
    "-A FORWARD -i %s -o %s -m comment --comment -i -j ACCEPT" % (W, E)])
def test_pf4_a_comments_words_are_not_read_as_options(board, rule):
    board.answer(["iptables", "-S"], IPTABLES_DOCKER + rule + "\n")
    assert_not(board.run(), 4, "iptables: an ACCEPT rule forwards between the links")


@pytest.mark.parametrize("option", ["--string", "--hex-string"])
def test_pf4_a_string_matchs_value_is_not_read_as_options(board, option):
    """--string's and --hex-string's values are dropped as a comment's is: their '-o docker0' does not move the rule's output
    side."""
    board.answer(["iptables", "-S"], IPTABLES_DOCKER + "-A FORWARD -i %s -o %s -m string %s -o docker0 --algo bm -j ACCEPT\n"
                 % (W, E, option))
    assert_not(board.run(), 4, "iptables: an ACCEPT rule forwards between the links")


def test_pf4_a_comment_on_a_docker_rule_still_passes(board):
    board.answer(["iptables", "-S"], IPTABLES_DOCKER.replace(
        "-A FORWARD -i docker0 -o docker0 -j ACCEPT",
        '-A FORWARD -i docker0 -o docker0 -m comment --comment "bridge -i %s -o %s" -j ACCEPT' % (W, E)))
    assert_all_pass(board.run())


def test_pf4_an_unbalanced_quote_is_not(board):
    board.answer(["iptables", "-S"], IPTABLES_DOCKER + '-A FORWARD -i docker0 -m comment --comment "open -j ACCEPT\n')
    assert_not(board.run(), 4, "iptables: a rule's quoting unread")


@pytest.mark.parametrize("rules", [
    ["-N OPEN", "-A FORWARD -i %s -o %s -j OPEN" % (W, E), "-A OPEN -j ACCEPT"],
    ["-N OPEN", "-A FORWARD -j OPEN", "-A OPEN -j ACCEPT"],
    ["-N OPEN", "-N DEEP", "-A DOCKER-USER -g OPEN", "-A OPEN -j DEEP", "-A DEEP -i %s -j ACCEPT" % E],
    ["-N OPEN", "-A FORWARD -j OPEN", "-A OPEN -j OPEN", "-A OPEN -o %s -j ACCEPT" % W]])
def test_pf4_a_chain_reached_by_a_jump_is_read(board, rules):
    board.answer(["iptables", "-S"], IPTABLES_DOCKER + "".join(r + "\n" for r in rules))
    assert_not(board.run(), 4, "iptables: an ACCEPT rule forwards between the links")


def test_pf4_a_chain_not_reached_from_forward_is_not_judged(board):
    board.answer(["iptables", "-S"], IPTABLES_DOCKER + "-N SSH-IN\n-A INPUT -j SSH-IN\n-A SSH-IN -j ACCEPT\n")
    assert_all_pass(board.run())


IPTABLES_DOCKER_28 = """-P INPUT ACCEPT
-P FORWARD DROP
-P OUTPUT ACCEPT
-N DOCKER
-N DOCKER-BRIDGE
-N DOCKER-CT
-N DOCKER-FORWARD
-N DOCKER-ISOLATION-STAGE-1
-N DOCKER-ISOLATION-STAGE-2
-N DOCKER-USER
-A FORWARD -j DOCKER-USER
-A FORWARD -j DOCKER-FORWARD
-A DOCKER -d 198.51.100.2/32 ! -i docker0 -o docker0 -p tcp -m tcp --dport 8080 -j ACCEPT
-A DOCKER ! -i docker0 -o docker0 -j DROP
-A DOCKER-BRIDGE -o docker0 -j DOCKER
-A DOCKER-CT -o docker0 -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT
-A DOCKER-FORWARD -j DOCKER-CT
-A DOCKER-FORWARD -j DOCKER-ISOLATION-STAGE-1
-A DOCKER-FORWARD -j DOCKER-BRIDGE
-A DOCKER-FORWARD -i docker0 -j ACCEPT
-A DOCKER-ISOLATION-STAGE-1 -i docker0 ! -o docker0 -j DOCKER-ISOLATION-STAGE-2
-A DOCKER-ISOLATION-STAGE-2 -o docker0 -j DROP
-A DOCKER-USER -j RETURN
"""


def test_pf4_dockers_chained_form_passes(board):
    """The chained form of later Docker releases (DOCKER-FORWARD, -CT, -BRIDGE), written from its usual output."""
    board.answer(["iptables", "-S"], IPTABLES_DOCKER_28)
    assert_all_pass(board.run())


@pytest.mark.parametrize("dev", [W, E])
def test_pf4_an_interfaces_own_ipv4_switch_on(board, dev):
    forwarding_off(board)
    board.answer(["sysctl", "-n", "net.ipv4.conf.%s.forwarding" % dev], "1\n")
    board.answer(["iptables", "-S"], IPTABLES_DOCKER.replace("-P FORWARD DROP", "-P FORWARD ACCEPT"))
    assert_not(board.run(), 4, "iptables: the FORWARD policy is not DROP")


def test_pf4_an_interfaces_own_ipv4_switch_unread(board):
    forwarding_off(board)
    board.answer(["sysctl", "-n", "net.ipv4.conf.%s.forwarding" % E], "", rc=255)
    assert_not(board.run(), 4, "forwarding unread")


def test_pf4_nft_unread(board):
    board.answer(["nft", "list", "ruleset"], "", rc=1)
    assert_not(board.run(), 4, "unread ruleset")


def test_pf4_a_native_forward_hook_in_an_ip_table(board):
    native = "table ip mine {\n\tchain fwd {\n\t\ttype filter hook forward priority 0; policy accept;\n\t}\n}\n"
    board.answer(["nft", "list", "ruleset"], NFT + native)
    assert_not(board.run(), 4, "unread ruleset")


def test_pf4_ipv6_only_forwarding_with_a_native_inet_forward_hook(board):
    forwarding_off(board)
    board.answer(["sysctl", "-n", "net.ipv6.conf.all.forwarding"], "1\n")
    board.answer(["ip6tables", "-S"], "-P INPUT ACCEPT\n-P FORWARD DROP\n-P OUTPUT ACCEPT\n")
    native = "table inet mine {\n\tchain f {\n\t\ttype filter hook forward priority 0; policy accept;\n\t}\n}\n"
    board.answer(["nft", "list", "ruleset"], NFT + native)
    assert_not(board.run(), 4, "unread ruleset")


def test_pf4_ip6_forwarding_with_a_drop_policy_and_an_accept_rule(board):
    board.answer(["sysctl", "-n", "net.ipv6.conf.all.forwarding"], "1\n")
    board.answer(["ip6tables", "-S"], "-P INPUT ACCEPT\n-P FORWARD DROP\n-P OUTPUT ACCEPT\n"
                 "-A FORWARD -i %s -o %s -j ACCEPT\n" % (W, E))
    assert_not(board.run(), 4, "ip6tables: an ACCEPT rule forwards between the links")


def test_pf5_the_ethernet_under_br0(board):
    board.answer(["ip", "-br", "link", "show", "master", "br0"],
                 "tap-qnx          UNKNOWN        %s <BROADCAST> \n%s          DOWN           %s <NO-CARRIER> \n" % (MAC, E, MAC))
    assert_not(board.run(), 5, E + " is in br0")


def test_pf5_the_ethernet_has_a_master(board):
    board.net[E]["master"] = True
    assert_not(board.run(), 5, E + " has a master")


def test_pf5_br0_ports_unread(board):
    board.answer(["ip", "-br", "link", "show", "master", "br0"], "", rc=1)
    assert_not(board.run(), 5, "br0's ports unread")


def test_pf5_no_br0_needs_no_read(board):
    del board.net["br0"]
    board.answer(["ss", "-Hltunp"], "".join(ln + "\n" for ln in SS.splitlines() if ":7100 " not in ln))
    res = board.run()
    assert_all_pass(res)
    assert not [c for c in res.calls if "br0" in c]


@pytest.mark.parametrize("line,words", [
    ('udp   UNCONN 0      0           *:5353          *:*    users:(("avahi-daemon",pid=500,fd=12))', "avahi-daemon udp 5353"),
    ('tcp   LISTEN 0      128   0.0.0.0:2222    0.0.0.0:*    users:(("sshd",pid=801,fd=5))', "sshd tcp 2222"),
    ('tcp   LISTEN 0      128   0.0.0.0:22      0.0.0.0:*    users:(("dropbear",pid=802,fd=5))', "dropbear tcp 22"),
    ('udp   UNCONN 0      0     0.0.0.0:68      0.0.0.0:*    users:(("dhclient",pid=803,fd=6))', "dhclient udp 68"),
    ('tcp   LISTEN 0      4096     [::]:8080      [::]:*    users:(("python3",pid=804,fd=3))', "python3 tcp 8080"),
    ('udp   UNCONN 0      0       0.0.0.0:5353      0.0.0.0:*    users:(("systemd-resolve",pid=600,fd=14))',
     "systemd-resolve udp 5353"),
    ('tcp   LISTEN 0      128     0.0.0.0:22      0.0.0.0:*    users:(("systemd",pid=1,fd=60))', "systemd tcp 22"),
    ('udp   UNCONN 0      0     [fe80::10]%%%s:546      [::]:*    users:(("NetworkManager",pid=700,fd=26))' % W,
     "NetworkManager udp 546"),
])
def test_pf6_a_wildcard_listener_not_in_the_allowlist(board, line, words):
    board.answer(["ss", "-Hltunp"], SS + line + "\n")
    assert_not(board.run(), 6, words)


def test_pf6_a_listener_on_the_wifi_address(board):
    board.answer(["ss", "-Hltunp"], SS + 'tcp   LISTEN 0      16   %s:8443   0.0.0.0:*    users:(("web",pid=805,fd=3))\n' % W4)
    assert_not(board.run(), 6, "web tcp 8443")


def test_pf6_a_listener_on_the_wifi_ipv6_address(board):
    board.answer(["ss", "-Hltunp"], SS + 'tcp   LISTEN 0      16   [%s]:8443   [::]:*    users:(("web",pid=805,fd=3))\n' % W6)
    assert_not(board.run(), 6, "web tcp 8443")


def test_pf6_a_listener_on_another_interface(board):
    board.answer(["ss", "-Hltunp"], SS + 'udp   UNCONN 0      0   192.0.2.200%usb0:67   0.0.0.0:*    users:(("dnsmasq",pid=806,fd=3))\n')
    assert_not(board.run(), 6, "dnsmasq udp 67")


def test_pf6_a_listener_on_the_ethernet_address_is_fine_in_the_link_shape_only(link):
    assert_all_pass(link.run())


def test_pf6_a_listener_on_br0s_address_without_br0(board):
    del board.net["br0"]
    assert_not(board.run(), 6, "monitor-bridge tcp 7100")


def test_pf6_ss_unread(board):
    board.answer(["ss", "-Hltunp"], "", rc=1)
    assert_not(board.run(), 6, "unread")


def test_pf6_a_listener_on_the_ethernet_in_the_out_shape(board):
    board.answer(["ss", "-Hltunp"], SS + 'tcp   LISTEN 0      16   0.0.0.0%%%s:9000   0.0.0.0:*    users:(("srv",pid=807,fd=3))\n' % E)
    assert_not(board.run(), 6, "srv tcp 9000")


def test_pf6_another_process_on_udp_68_on_the_wifi(board):
    board.answer(["ss", "-Hltunp"], SS + 'udp   UNCONN 0      0     0.0.0.0%%%s:68      0.0.0.0:*    users:(("python3",pid=808,fd=3))\n' % W)
    assert_not(board.run(), 6, "python3 udp 68")


@pytest.mark.parametrize("name,addr,port", [("192.0.2.77", "0.0.0.0", "8080"), ("2001:db8::77", "[::]", "8081")])
def test_pf6_a_process_name_in_an_addresss_form_is_not_printed(board, name, addr, port):
    board.answer(["ss", "-Hltunp"], SS + 'tcp   LISTEN 0      16   %s:%s   0.0.0.0:*    users:(("%s",pid=809,fd=3))\n'
                 % (addr, port, name))
    res = board.run()
    assert_not(res, 6, "? tcp " + port)
    assert name not in res.out


@pytest.mark.parametrize("name", ["my srv", "srv@1"], ids=["a-space", "an-at-sign"])
def test_pf6_a_process_name_with_a_space_is_not_printed(board, name):
    """A name outside NAME_RE (one with a space, one with another character NAME_RE leaves out) prints as ?."""
    board.answer(["ss", "-Hltunp"], SS + 'tcp   LISTEN 0      16   0.0.0.0:8090   0.0.0.0:*    users:(("%s",pid=810,fd=3))\n' % name)
    res = board.run()
    assert_not(res, 6, "? tcp 8090")
    assert name not in res.out


# --- fed on stdin ----------------------------------------------------------------------------------------------------

def test_a_child_that_reads_stdin_cannot_eat_the_script(board):
    res = board.run(sudo="eat")
    assert_all_pass(res)
    assert "sudo -n iptables -S" in res.calls


def test_a_child_that_reads_stdin_cannot_eat_the_script_on_a_not(board):
    board.net[E] = {"operstate": "up", "carrier": "1"}
    res = board.run(sudo="eat")
    assert_not(res, 3, E + " has carrier")
    assert res.lines[-1] == "pf: NOT 1 of 8"


def test_no_child_reads_what_follows_the_group(board):
    with open(SCRIPT, "rb") as f:
        src = f.read()
    res = board.run(sudo="eat", src=src + b"# a line after the group\n")
    assert_all_pass(res)
    read = (board.tmp / "calls.log.stdin").read_bytes().decode().split()
    assert read and set(read) == {"0"}, read           # every sudo found its stdin empty


@pytest.mark.parametrize("cut", ['\nif [ "$NOTS" = 0 ]', "\n# --- PF-4 ", "\nTBO4="])
def test_a_feed_cut_short_runs_nothing(board, cut):
    with open(SCRIPT, "rb") as f:
        src = f.read()
    assert src.count(cut.encode()) == 1
    res = board.run(src=src.split(cut.encode())[0] + b"\n")
    assert res.rc != 0
    assert res.out == "", res.out
    assert res.calls == []


# --- exit codes ------------------------------------------------------------------------------------------------------

def test_several_nots_are_counted(board):
    board.net[E] = {"operstate": "up", "carrier": "1"}
    board.answer(["iptables", "-S"], IPTABLES_DOCKER.replace("-P FORWARD DROP", "-P FORWARD ACCEPT"))
    res = board.run()
    assert res.rc == 2
    assert res.lines[-1] == "pf: NOT 2 of 8"


@pytest.mark.parametrize("args", [[], ["--shape"], ["--shape", "both"], ["--shape", "out", "--bogus"],
                                  ["--shape", "out", "--shape", "link"], ["--shape", "out", "--eth", "bad name"],
                                  ["--shape", "out", "--eth", "-x"], ["--shape", "out", "--registry-file", ""]])
def test_usage_errors_exit_3_and_read_nothing(board, args):
    res = board.run(args=args)
    assert res.rc == 3, res.out + res.err
    assert res.calls == []
    assert "PASS" not in res.out and "pf: ALL" not in res.out


def test_eth_is_overridable(board):
    board.net["eth9"] = board.net.pop(E)
    board.answer(["ip", "-o", "addr", "show", "dev", "eth9"], "")
    board.answer(["sysctl", "-n", "net.ipv4.conf.eth9.forwarding"], "1\n")
    res = board.run("--eth", "eth9")
    assert_all_pass(res)
    assert line_of(res, 8).endswith("ethernet eth9 out (no uplink)")


def test_default_connector_env_is_under_home(board, monkeypatch):
    d = board.tmp / "home" / "sdv-device"
    d.mkdir(parents=True)
    (d / "connector.env").write_bytes(board.connector.encode())
    monkeypatch.setenv("HOME", (board.tmp / "home").as_posix())
    assert_all_pass(board.run(args=["--shape", "out"]))


# --- read-only -------------------------------------------------------------------------------------------------------

def _writes(calls):
    bad = []
    for c in calls:
        argv = c.split()
        name = argv[0]
        if name in NEVER or name not in STUBBED:
            bad.append(c)
        elif name == "sudo" and (len(argv) < 3 or argv[1] != "-n"):
            bad.append(c)
        elif name == "ip" and set(argv[1:]) & {"add", "del", "delete", "set", "change", "replace", "flush", "append"}:
            bad.append(c)
        elif name == "sysctl" and ("-w" in argv or any("=" in a for a in argv[1:])):
            bad.append(c)
        elif name in ("iptables", "ip6tables") and set(argv[1:]) & {"-A", "-D", "-I", "-P", "-F", "-X", "-N", "-R", "-Z", "-E"}:
            bad.append(c)
        elif name == "nft" and argv[1:2] != ["list"]:
            bad.append(c)
    return bad


@pytest.mark.parametrize("shape,sudo,ota", [("out", "pass", True), ("link", "pass", False), ("out", "refuse", True)])
def test_runs_no_write_command(tmp_path, shape, sudo, ota):
    b = Board(tmp_path, shape)
    b.answer(["sysctl", "-n", "net.ipv6.conf.all.forwarding"], "1\n")
    res = b.run(sudo=sudo, ota=ota)
    assert res.calls
    assert _writes(res.calls) == []
    assert not [c for c in res.calls if c.split()[0] in ("iptables", "ip6tables", "nft", "ss", "cat")
                and not any(p.startswith("sudo -n " + c) for p in res.calls)], "a root read without sudo -n"


def test_the_write_check_sees_writes():
    assert _writes(["ip addr add 192.0.2.1/24 dev x", "sysctl -w a=1", "iptables -P FORWARD ACCEPT", "nmcli dev",
                    "sudo iptables -S", "nft flush ruleset", "ip -o addr show dev x"]) == [
        "ip addr add 192.0.2.1/24 dev x", "sysctl -w a=1", "iptables -P FORWARD ACCEPT", "nmcli dev", "sudo iptables -S",
        "nft flush ruleset"]


def test_script_header_and_form():
    with open(SCRIPT, "rb") as f:
        src = f.read()
    assert src.startswith(b"#!/bin/bash\n")
    assert b"\r" not in src
    head = src.decode()[:3000]
    assert "pf-cloud-day.sh" in head and "preflight" in head
    for word in ("nmcli", "sysctl -w", "iptables -A", "ip addr add"):
        assert word not in src.decode().split("\nset -u", 1)[1], word


def test_readme_states_what_pf_does_not_show():
    with open(README, encoding="utf-8") as f:
        text = f.read()
    assert "\r" not in text
    for words in ("--shape out", "--shape link", "pf: ALL PASS", "pf: NOT", "exit 3", "Does not show"):
        assert words in text, words
