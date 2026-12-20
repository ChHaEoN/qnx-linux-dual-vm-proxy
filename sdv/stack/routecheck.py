"""The route to a remote vss monitor (the stack's remote-monitor mode).

`ip -j route get ADDR` must name one unicast route through an interface /sys/class/net knows, which is not wireless and
stands on no wireless interface (lower_* and brif/* followed STACK_DEPTH levels down). The rule is the Pi 5's
(sdv/aaos/vhal_orin.py route_device, read as the reference and never imported here), with one difference by role: on a
role in GATEWAY_ROLES (the PC, whose monitor may sit behind its own router) a gateway is allowed and recorded as not
on-link; on a role in ROUTER_ROLES (g5g-vm, the cloud ADAS host) the route leaves by an ENA device (its
device/driver link's name ena) and goes through one gateway at most, the subnet's router: the first host address of the
device's one on-link IPv4 prefix (a link-scope entry of `ip -j -4 route show dev DEV`, a /16 to a /28; the same prefix
listed twice counts once), the address AWS reserves for the VPC router in every subnet (the Amazon VPC User Guide, "Subnet
CIDR blocks"); on every other role (the Orin, on the boards' switch, which has no uplink) the monitor must be on-link. A
`via` route is refused on every role. Every refusal is RouteRefused, naming the check and never the address: a route type
is named only when it is a word, and an interface named like an IPv4 address is refused before it is named.

THE CHECK-ONLY ENTRY: `python3 sdv/stack/routecheck.py --role ROLE --file PATH` reads
REMOTE_MONITOR_ADDR from PATH as the stack reads SDV_REMOTE_MONITOR_FILE, refuses an address that is not IPv4 or is
loopback, unspecified, multicast or link-local, checks the route for ROLE (one of ENTRY_ROLES, the stack's REMOTE_ROLES)
and prints one line, `routecheck: PASS role=...` (exit 0) or `routecheck: REFUSED role=...: why` (exit 1), which never
holds the address. It sends nothing, starts nothing and calls no docker. --sys-net replaces /sys/class/net (a test's).

Standard library only. This file checks a route; it does not demonstrate that the frames reach the monitor over it, that
the route stays the same while a run lasts (the stack checks it again before and after the bridge), that the address is
another machine (an on-link address behind a bridge, veth or tap of this host passes, on orin too), or anything of the
remote machine. On g5g-vm it does not demonstrate that the device is an Elastic Network Adapter beyond its driver's name,
that the gateway is AWS's router beyond the reserved-address rule, or anything of the VPC's route tables; the entry does
not check this host's own addresses (the stack's prepare does).
"""
from __future__ import annotations

import argparse
import ipaddress
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

Runner = Callable[[Sequence[str], float], Tuple[int, str]]

QUERY_S = 10.0                      # design: how long `ip -j route get` may take
STACK_DEPTH = 8                     # design: how far down stacked interfaces (lower_*, brif/*) are followed (vhal_orin's)
DEV_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._@:-]{0,14}\Z")
TYPE_RE = re.compile(r"[a-z_]{1,20}\Z")      # a route type ip names (broadcast, local, ...): only such a word is shown
GATEWAY_ROLES = ("pc",)             # the roles on which the route to the remote monitor may go through a gateway
ROUTER_ROLES = ("g5g-vm",)          # the roles on which it leaves by an ENA device, through the subnet's router at most
ENA_DRIVER = "ena"                  # the Elastic Network Adapter's driver, the name /sys/class/net/<dev>/device/driver points at
SUBNET_PREFIXES = (16, 28)          # AWS's subnet sizes, a /16 to a /28 (the Amazon VPC User Guide, "Subnet CIDR blocks")
ENTRY_ROLES = ("pc", "orin", "g5g-vm")    # the check-only entry's --role: stack.py's REMOTE_ROLES (a test keeps them one list)
ADDR_KEY = "REMOTE_MONITOR_ADDR"    # the address file's key, stack.py's REMOTE_ADDR_KEY


class RouteRefused(Exception):
    """The route to the remote monitor is refused; the text names why, never the address."""


def run_query(argv: Sequence[str], timeout: float) -> Tuple[int, str]:
    """Runs argv; (exit status, stdout)."""
    p = subprocess.run(list(argv), capture_output=True, text=True, timeout=timeout)
    return p.returncode, p.stdout


def below_of(node: Path) -> List[str]:
    """The interfaces node stands on: its lower_* links (VLAN, macvlan, bond) and its bridge ports (brif/*)."""
    names = [p.name[len("lower_"):] for p in node.glob("lower_*")]
    if (node / "brif").is_dir():
        names += [p.name for p in (node / "brif").iterdir()]
    return sorted(set(names))


def route_check(run: Runner, ip: str, addr: str, sys_net: Any, role: str) -> Dict[str, Any]:
    """{"dev": the interface, "dev_wired": True, "on_link": no gateway} for the route `ip -j route get addr` names;
    RouteRefused naming why else (module docstring)."""
    try:
        rc, text = run([ip, "-j", "route", "get", addr], QUERY_S)
    except (OSError, subprocess.SubprocessError) as exc:
        raise RouteRefused("ip route get failed (%s): the route to the remote monitor cannot be checked" % exc.__class__.__name__) from None
    if rc != 0:
        raise RouteRefused("no route to the remote monitor's address (ip exited %d)" % rc)
    try:
        doc = json.loads(text)
    except ValueError:
        doc = None
    if not (isinstance(doc, list) and len(doc) == 1 and isinstance(doc[0], dict)):
        raise RouteRefused("ip route get's answer for the remote monitor's address is not understood: the route cannot be checked")
    entry: Dict[str, Any] = doc[0]
    rtype = entry.get("type", "unicast")
    if rtype != "unicast":
        shown = rtype if isinstance(rtype, str) and TYPE_RE.match(rtype) else "another type"
        raise RouteRefused("the route to the remote monitor's address is not a unicast route (%s)" % shown)
    if "via" in entry:
        raise RouteRefused("the route to the remote monitor's address goes through a gateway given by via: a via route is refused "
                           "on every role")
    if "gateway" in entry and role not in GATEWAY_ROLES + ROUTER_ROLES:
        raise RouteRefused("the route to the remote monitor's address goes through a gateway: on %s the remote monitor must be "
                           "on-link (any gateway is allowed on %s, the subnet's router alone on %s)"
                           % (role, ", ".join(GATEWAY_ROLES), ", ".join(ROUTER_ROLES)))
    dev = entry.get("dev")
    if not isinstance(dev, str) or not DEV_RE.match(dev) or gateway_address(dev) is not None:
        raise RouteRefused("ip route get's answer for the remote monitor's address names an interface that is not understood")
    if not (Path(sys_net) / dev).exists():
        raise RouteRefused("the route to the remote monitor leaves through %s, but /sys/class/net has no such interface" % dev)
    todo, seen = [(dev, 0)], set()
    while todo:
        name, depth = todo.pop()
        if name in seen:
            continue
        seen.add(name)
        node = Path(sys_net) / name
        if not (DEV_RE.match(name) and node.exists()):
            raise RouteRefused("the route to the remote monitor leaves through %s, which stands on an interface that "
                               "/sys/class/net does not know" % dev)
        if (node / "wireless").exists() or (node / "phy80211").exists():
            raise RouteRefused("the route to the remote monitor leaves through %s, %s: the remote monitor is reached over a wire "
                               "only" % (dev, "a wireless interface" if name == dev else "which stands on a wireless interface"))
        below = below_of(node)
        if below and depth >= STACK_DEPTH:
            raise RouteRefused("the route to the remote monitor leaves through %s, stacked more than %d levels deep: it cannot be "
                               "checked" % (dev, STACK_DEPTH))
        todo += [(b, depth + 1) for b in below]
    if role in ROUTER_ROLES:
        if not ena_device(sys_net, dev):
            raise RouteRefused("the route to the remote monitor leaves through %s, which is not an ENA interface: on %s the remote "
                               "monitor is reached by the instance's ENA device only" % (dev, role))
        if "gateway" in entry and gateway_address(entry["gateway"]) != subnet_router(run, ip, dev):
            raise RouteRefused("the route to the remote monitor's address goes through a gateway that is not the subnet's router of "
                               "%s: on %s only the subnet's router is allowed" % (dev, role))
    return {"dev": dev, "dev_wired": True, "on_link": "gateway" not in entry}


def ena_device(sys_net: Any, dev: str) -> bool:
    """Whether dev's device/driver link under sys_net points at the ENA driver (its last path element ena)."""
    try:
        return os.path.basename(os.readlink(str(Path(sys_net) / dev / "device" / "driver"))) == ENA_DRIVER
    except OSError:
        return False


def gateway_address(value: Any) -> Optional[ipaddress.IPv4Address]:
    """The route's gateway as an IPv4 address, or None when it is not one."""
    try:
        return ipaddress.IPv4Address(str(value))
    except ValueError:
        return None


def subnet_router(run: Runner, ip: str, dev: str) -> ipaddress.IPv4Address:
    """The subnet's router for dev: the first host address of the one link-scope IPv4 prefix (a /16 to a /28, its network
    address exact) `ip -j -4 route show dev DEV` names; RouteRefused naming why else, never an address."""
    why = "the subnet's router cannot be read: the route to the remote monitor leaves through %s, and " % dev
    try:
        rc, text = run([ip, "-j", "-4", "route", "show", "dev", dev], QUERY_S)
    except (OSError, subprocess.SubprocessError) as exc:
        raise RouteRefused(why + "ip route show failed (%s)" % exc.__class__.__name__) from None
    if rc != 0:
        raise RouteRefused(why + "ip route show exited %d" % rc)
    try:
        doc = json.loads(text)
    except ValueError:
        doc = None
    if not isinstance(doc, list):
        raise RouteRefused(why + "ip route show's answer is not understood")
    nets = []
    for e in doc:
        if not (isinstance(e, dict) and e.get("scope") == "link" and isinstance(e.get("dst"), str) and "/" in e["dst"]):
            continue
        try:
            net = ipaddress.IPv4Network(e["dst"])
        except ValueError:
            continue
        if SUBNET_PREFIXES[0] <= net.prefixlen <= SUBNET_PREFIXES[1]:
            nets.append(net)
    nets = sorted(set(nets))            # the same prefix listed twice (two addresses of one subnet) is one subnet
    if len(nets) != 1:
        raise RouteRefused(why + "it has %s on-link IPv4 prefix of a subnet's size" % ("no" if not nets else "more than one"))
    return nets[0].network_address + 1


def read_addr_file(path: str) -> str:
    """ADDR_KEY's value in the file path (KEY=VALUE lines; blank lines and # comments skipped; the key once), as stack.py's
    read_remote_addr reads SDV_REMOTE_MONITOR_FILE. Each refusal names the key, never a value."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        raise RouteRefused("--file names no file that can be read") from None
    found = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        if key.strip() == ADDR_KEY:
            found.append(value.strip())
    if len(found) != 1:
        raise RouteRefused("--file holds %s %s line" % ("no" if not found else "more than one", ADDR_KEY))
    return found[0]


def check_only(role: str, path: str, sys_net: Any, run: Runner = run_query) -> str:
    """The check-only entry's line for role and the address file path: a pass, or RouteRefused. Never the address."""
    addr = read_addr_file(path)
    try:
        a = ipaddress.IPv4Address(addr)
    except ValueError:
        raise RouteRefused("%s is not an IPv4 address" % ADDR_KEY) from None
    if a.is_loopback or a.is_unspecified or a.is_multicast or a.is_link_local:
        raise RouteRefused("%s is a loopback, unspecified, multicast or link-local address: the remote monitor is another "
                           "machine, reached over a wire" % ADDR_KEY)
    got = route_check(run, "ip", str(a), sys_net, role)
    how = "on-link" if got["on_link"] else ("through the subnet's router" if role in ROUTER_ROLES else "through a gateway")
    return "routecheck: PASS role=%s dev=%s wired, %s" % (role, got["dev"], how)


def main(argv: Optional[Sequence[str]] = None) -> int:
    """The check-only entry (module docstring): one line on stdout; 0 on a pass, 1 on a refusal, 2 on a usage error."""
    p = argparse.ArgumentParser(prog="routecheck.py", description="Check the route to the remote vss monitor; send nothing.")
    p.add_argument("--role", required=True, choices=ENTRY_ROLES, help="the host role the route is checked for")
    p.add_argument("--file", required=True, help="the file holding %s (never typed)" % ADDR_KEY)
    p.add_argument("--sys-net", default="/sys/class/net", help=argparse.SUPPRESS)
    a = p.parse_args(argv)
    try:
        line = check_only(a.role, a.file, a.sys_net)
    except RouteRefused as exc:
        print("routecheck: REFUSED role=%s: %s" % (a.role, exc))
        return 1
    print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
