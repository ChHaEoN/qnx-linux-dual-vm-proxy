"""sdv/orinboot: the Orin's network steps at boot.

The link tests run the real script and the real `ip` in a network namespace of their own (skipped where the system gives
an ordinary user none), with dummy interfaces and a stand-in `nmcli`. The installer runs under a stand-in root and a
stand-in systemctl. Addresses are documentation values.

Does not demonstrate: the units on the Orin, NetworkManager's own behaviour, or that a board answers on the switch.
"""
from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PKG = ROOT / "sdv" / "orinboot"
LINK = PKG / "sdv-link.sh"
INSTALL = PKG / "install-orinboot.sh"
HOOK = PKG / "sdv-link.dispatcher"
BRIDGE = ROOT / "scripts" / "orin" / "setup-bridge-orin.sh"
CONF = "LINK_IF=eth9\r\nLINK_PREFIX=24\r\nORIN_LINK_ADDR=192.0.2.1\r\nPI_LINK_ADDR=192.0.2.3\r\n"
IP4 = re.compile(r"\b\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}\b")
posix = pytest.mark.skipif(os.name != "posix", reason="POSIX sh and file modes")


def _netns() -> bool:
    if os.name != "posix" or shutil.which("unshare") is None or shutil.which("ip") is None:
        return False
    cp = subprocess.run(["unshare", "-Urnm", "sh", "-c", "mount -t sysfs s /sys && ip link add d0 type dummy"], capture_output=True, timeout=60)
    return cp.returncode == 0


needs_netns = pytest.mark.skipif(not _netns(), reason="needs a network namespace without root")

# NetworkManager for one device: its state is a file; `managed no` takes effect unless NM_DEAF is set
NMCLI = r'''#!/bin/sh
echo "$*" >>"$W/nmcli.log"
case "$*" in
    "-t -f RUNNING general") echo "${NM_RUN:-running}" ;;
    "-t -f DEVICE,STATE device status") echo "wlan9:connected"; [ ! -f "$W/nm" ] || echo "eth9:$(cat "$W/nm")" ;;
    "device set eth9 managed no") [ -n "$NM_DEAF" ] || echo unmanaged >"$W/nm" ;;
    "device set eth9 managed yes") echo disconnected >"$W/nm" ;;
    *) exit 9 ;;
esac
'''
# a board as it boots: the Wi-Fi holds the default route, the Ethernet interface is down
WORLD = """set -e
mount -t sysfs s /sys
ip link set lo up
ip link add wlan9 type dummy
ip link set wlan9 up
ip addr add 198.51.100.7/24 dev wlan9
ip route add default via 198.51.100.1 dev wlan9
"""
ETH = "ip link add eth9 type dummy\n"
RUN = 'rc=0; sh "$L" up || rc=$?; echo "rc=$rc"\n'


def _world(tmp_path: Path, script: str, *, conf: str = CONF, nm: str | None = "disconnected", env: dict[str, str] | None = None,
           ) -> subprocess.CompletedProcess[str]:
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    f = bindir / "nmcli"
    f.write_text(NMCLI, encoding="utf-8", newline="\n")
    f.chmod(0o755)
    (tmp_path / "link.conf").write_bytes(conf.encode())
    if nm is not None:
        (tmp_path / "nm").write_text(nm + "\n", encoding="utf-8")
    e = dict(os.environ, PATH="%s:%s:/usr/sbin:/sbin" % (bindir, os.environ["PATH"]), W=str(tmp_path), L=str(LINK), SDV_LINK_WAIT="0",
             SDV_LINK_CONF=str(tmp_path / "link.conf"), SDV_LINK_RUN=str(tmp_path / "run"))
    e.update(env or {})
    return subprocess.run(["unshare", "-Urnm", "sh", "-c", WORLD + script], env=e, capture_output=True, text=True, timeout=120)


SHOW = 'echo "== $1"; ip -4 -o addr show | sed "s/  */ /g"; ip -4 route show; ip -o link show dev eth9 2>/dev/null | cut -d" " -f3\n'
SHOW_FN = "show() { " + SHOW.strip() + "; }\n"


def _part(out: str, name: str) -> str:
    return out.split("== %s\n" % name, 1)[1].split("== ", 1)[0]


def _net(out: str, name: str) -> list[str]:
    """The addresses, routes and eth9's flags of one `show`, without what the script said after it."""
    return [ln for ln in _part(out, name).splitlines() if not ln.startswith(("sdv-link:", "rc="))]


@needs_netns
def test_up_sets_the_address_and_leaves_the_wifi_as_it_was(tmp_path: Path) -> None:
    cp = _world(tmp_path, SHOW_FN + ETH + "show before\n" + RUN + "show after\nip route get 192.0.2.3 | head -n 1\nsh \"$L\" check\n")
    assert cp.returncode == 0, cp.stdout + cp.stderr
    after = _part(cp.stdout, "after")
    assert "rc=0" in cp.stdout and "eth9 inet 192.0.2.1/24" in after and "<BROADCAST,NOARP,UP" in after
    before = _part(cp.stdout, "before")
    for line in before.splitlines():
        if "wlan9" in line:
            assert line in after, line
    assert re.search(r"^192\.0\.2\.3 dev eth9 ", after, re.M)
    assert after.rstrip().endswith("sdv-link: ok")
    said = "\n".join(ln for ln in cp.stdout.splitlines() if ln.startswith("sdv-link:"))
    assert said and not IP4.search(said)
    assert "wlan9" not in (tmp_path / "nmcli.log").read_text(encoding="utf-8")


@needs_netns
def test_a_second_up_changes_nothing_and_down_takes_all_of_it_away(tmp_path: Path) -> None:
    cp = _world(tmp_path, SHOW_FN + ETH + "show clean\n" + RUN + "show one\n" + RUN + 'show two\nsh "$L" down; show gone\n')
    assert cp.stdout.count("rc=0") == 2, cp.stdout + cp.stderr
    assert _net(cp.stdout, "one") == _net(cp.stdout, "two") != _net(cp.stdout, "clean")
    assert _net(cp.stdout, "gone")[:-1] == _net(cp.stdout, "clean")[:-1]     # the last line, the link's flags, stays up
    assert (tmp_path / "nm").read_text(encoding="utf-8").strip() == "disconnected"


@needs_netns
def test_with_the_interface_down_nothing_for_the_boards_leaves_by_the_wifi(tmp_path: Path) -> None:
    cp = _world(tmp_path, ETH + "ip route get 192.0.2.3 | head -n 1 | sed 's/^/bare: /'\n" + RUN
                + "ip link set eth9 down\nip route get 192.0.2.3 2>&1 | sed 's/^/down: /'\n"
                + "ip link set eth9 up\nip route get 192.0.2.3 | sed 's/^/up: /'\n")
    assert "bare: 192.0.2.3 via 198.51.100.1 dev wlan9" in cp.stdout
    down = "".join(ln for ln in cp.stdout.splitlines() if ln.startswith("down: "))
    assert "No route to host" in down and "wlan9" not in down
    assert "up: 192.0.2.3 dev eth9" in cp.stdout


@needs_netns
def test_a_missing_interface_is_no_fault_and_changes_nothing(tmp_path: Path) -> None:
    cp = _world(tmp_path, SHOW_FN + "show before\n" + RUN + "show after\n")
    assert "rc=0" in cp.stdout and "nothing done" in cp.stdout
    assert _net(cp.stdout, "before") == _net(cp.stdout, "after")
    assert not (tmp_path / "nmcli.log").exists()


@needs_netns
def test_an_interface_that_comes_late_is_waited_for(tmp_path: Path) -> None:
    cp = _world(tmp_path, "(sleep 2; ip link add eth9 type dummy) &\n" + RUN, env={"SDV_LINK_WAIT": "20"})
    assert "rc=0" in cp.stdout and "sdv-link: ok on eth9" in cp.stdout, cp.stdout + cp.stderr


@needs_netns
@pytest.mark.parametrize("what", ["default-route", "bridge-port", "overlap", "overlap-around", "other-address", "nm-unknown"])
def test_up_refuses_and_changes_nothing(tmp_path: Path, what: str) -> None:
    setup = {
        "default-route": "ip link set eth9 up; ip addr add 203.0.113.7/24 dev eth9; ip route add default dev eth9 metric 50\n",
        "bridge-port": "ip link add br9 type bridge; ip link set eth9 master br9\n",
        "overlap": "ip addr add 192.0.2.130/25 dev wlan9\n",
        "overlap-around": "ip addr add 192.0.2.130/22 dev wlan9\n",
        "other-address": "ip addr add 203.0.113.7/24 dev eth9\n",
        "nm-unknown": "",
    }[what]
    cp = _world(tmp_path, SHOW_FN + ETH + setup + "show before\n" + RUN + "show after\n", nm=None if what == "nm-unknown" else "disconnected")
    assert "rc=2" in cp.stdout, cp.stdout + cp.stderr
    assert _net(cp.stdout, "before") == _net(cp.stdout, "after")
    if what != "nm-unknown":
        assert (tmp_path / "nm").read_text(encoding="utf-8").strip() == "disconnected"


# the Wi-Fi of a board that has just started: no address yet; then it joins a network
NO_WIFI = "ip addr flush dev wlan9\n"
JOIN = "ip addr add %s dev wlan9 metric 600; ip route add default via %s dev wlan9 metric 600\n"
CHECK = 'rc=0; sh "$L" check || rc=$?; echo "check rc=$rc"\n'


@needs_netns
def test_a_wifi_that_comes_after_up_with_the_links_subnet_gets_its_network_back(tmp_path: Path) -> None:
    cp = _world(tmp_path, SHOW_FN + NO_WIFI + ETH + RUN + JOIN % ("192.0.2.130/24", "192.0.2.254") + CHECK
                + "ip route get 192.0.2.50 | sed 's/^/before: /'\n" + 'sh "$L" yield; echo "yield rc=$?"; show gone\n'
                + "ip route get 192.0.2.50 | sed 's/^/after: /'; ip route get 192.0.2.254 | sed 's/^/gateway: /'\n"
                + "ip addr flush dev wlan9\n" + RUN + CHECK)
    assert "check rc=2" in cp.stdout and "refused: the link's subnet overlaps another interface's" in cp.stdout, cp.stdout + cp.stderr
    assert "before: 192.0.2.50 dev eth9" in cp.stdout                # the fault: the Wi-Fi's hosts would be looked for on the switch
    assert "yield rc=0" in cp.stdout and "taken away" in cp.stdout
    gone = _part(cp.stdout, "gone")
    assert "eth9 inet" not in gone and "unreachable" not in gone and "wlan9 inet 192.0.2.130/24" in gone
    assert "after: 192.0.2.50 dev wlan9" in cp.stdout and "gateway: 192.0.2.254 dev wlan9" in cp.stdout
    assert cp.stdout.rstrip().endswith("sdv-link: ok\ncheck rc=0")    # the overlap gone, a start brings the link back
    assert not IP4.search("\n".join(ln for ln in cp.stdout.splitlines() if ln.startswith("sdv-link:")))


@needs_netns
def test_a_wifi_that_comes_after_up_with_another_subnet_changes_nothing(tmp_path: Path) -> None:
    cp = _world(tmp_path, SHOW_FN + NO_WIFI + ETH + RUN + JOIN % ("203.0.113.7/24", "203.0.113.1") + "show one\n"
                + 'sh "$L" yield; echo "yield rc=$?"\nshow two\n' + CHECK)
    assert _part(cp.stdout, "one").splitlines()[:-1] == _part(cp.stdout, "two").splitlines()[:len(_part(cp.stdout, "one").splitlines()) - 1]
    assert "yield rc=0" in cp.stdout and "taken away" not in cp.stdout and "check rc=0" in cp.stdout


@needs_netns
def test_a_default_route_that_comes_onto_the_link_is_refused_by_check(tmp_path: Path) -> None:
    cp = _world(tmp_path, NO_WIFI + ETH + RUN + "ip route add default via 192.0.2.254 dev eth9\n" + CHECK + 'sh "$L" yield\n' + CHECK)
    assert "refused: eth9 carries the default route\ncheck rc=2" in cp.stdout and "taken away: eth9" in cp.stdout


@needs_netns
def test_an_overlap_that_comes_while_up_runs_is_seen_at_its_end(tmp_path: Path) -> None:
    # the stand-in NetworkManager takes the interface only when the Wi-Fi's address has come
    late = ("(n=0; until [ -s \"$W/nmcli.log\" ] || [ $n -ge 200 ]; do sleep 0.1; n=$((n + 1)); done; "
            "ip addr add 192.0.2.130/24 dev wlan9; echo unmanaged >\"$W/nm\") &\n")
    cp = _world(tmp_path, SHOW_FN + NO_WIFI + ETH + late + RUN + "show end\n", env={"NM_DEAF": "1"})
    assert "rc=2" in cp.stdout and "overlaps" in cp.stdout and "eth9 inet" not in _part(cp.stdout, "end")


@needs_netns
def test_yield_leaves_a_link_that_is_not_up_alone(tmp_path: Path) -> None:
    cp = _world(tmp_path, ETH + "ip addr add 192.0.2.130/24 dev wlan9\n" + 'sh "$L" yield; echo "yield rc=$?"\n')
    assert cp.stdout.strip() == "yield rc=0" and not (tmp_path / "nmcli.log").exists()


@posix
@pytest.mark.parametrize("action,called", [("up", True), ("dhcp4-change", True), ("reapply", True), ("down", False), ("hostname", False)])
def test_networkmanagers_hook_calls_yield_when_an_address_can_have_changed(tmp_path: Path, action: str, called: bool) -> None:
    text = HOOK.read_text(encoding="utf-8")
    assert "exec /usr/local/sbin/sdv-link.sh yield\n" in text
    copy = tmp_path / "hook"
    copy.write_text(text.replace("/usr/local/sbin/sdv-link.sh", "echo"), encoding="utf-8", newline="\n")
    cp = subprocess.run(["sh", str(copy), "wlan9", action], capture_output=True, text=True, timeout=30)
    assert cp.returncode == 0 and cp.stdout == ("yield\n" if called else "")


@needs_netns
def test_a_hold_that_does_not_take_is_undone(tmp_path: Path) -> None:
    cp = _world(tmp_path, ETH + RUN + "ip -4 -o addr show dev eth9 | sed 's/^/left: /'\n", env={"NM_DEAF": "1"})
    assert "rc=1" in cp.stdout and "left:" not in cp.stdout


@needs_netns
def test_without_networkmanager_it_works_too(tmp_path: Path) -> None:
    cp = _world(tmp_path, ETH + RUN, env={"NM_RUN": "stopped"})
    assert "rc=0" in cp.stdout and "managed" not in (tmp_path / "nmcli.log").read_text(encoding="utf-8")


@posix
@pytest.mark.parametrize("bad", ["LINK_IF=$(x)", "LINK_IF=lo", "LINK_IF=../x", "LINK_IF=", "ORIN_LINK_ADDR=192.0.2.300", "ORIN_LINK_ADDR=192.0.2.0",
                                 "ORIN_LINK_ADDR=192.0.2.255", "ORIN_LINK_ADDR=192.0.2", "LINK_PREFIX=31", "LINK_PREFIX=4", "LINK_PREFIX=x",
                                 "LINK_IF=" + "e" * 16])
def test_values_that_are_no_link_are_refused(tmp_path: Path, bad: str) -> None:
    conf = tmp_path / "c"
    conf.write_text(CONF.replace("\r", "") + bad + "\n", encoding="utf-8")
    cp = subprocess.run(["sh", str(LINK), "up"], env=dict(os.environ, SDV_LINK_CONF=str(conf), SDV_LINK_SYS=str(tmp_path), SDV_LINK_WAIT="0"),
                        capture_output=True, text=True, timeout=60)
    assert cp.returncode == 2 and "refused" in cp.stdout and not IP4.search(cp.stdout + cp.stderr)


def _stand_in(tmp_path: Path, conf: str | None, *sys_entries: str) -> subprocess.CompletedProcess[str]:
    """`up` with a stand-in /sys/class/net and an `ip` and `nmcli` that only write down what they are asked."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("ip", "nmcli"):
        (bindir / name).write_text('#!/bin/sh\necho "%s $*" >>"%s/tools.log"\n' % (name, tmp_path), encoding="utf-8", newline="\n")
        (bindir / name).chmod(0o755)
    (tmp_path / "tools.log").write_text("", encoding="utf-8")
    for e in sys_entries:
        (tmp_path / "sys" / e).mkdir(parents=True)
    if conf is not None:
        (tmp_path / "c").write_text(conf, encoding="utf-8", newline="\n")
    env = dict(os.environ, PATH="%s:%s" % (bindir, os.environ["PATH"]), SDV_LINK_CONF=str(tmp_path / "c"), SDV_LINK_SYS=str(tmp_path / "sys"),
               SDV_LINK_RUN=str(tmp_path / "run"), SDV_LINK_WAIT="0")
    return subprocess.run(["sh", str(LINK), "up"], env=env, capture_output=True, text=True, timeout=60)


@posix
@pytest.mark.parametrize("mark", ["wireless", "phy80211"])
def test_a_wireless_interface_is_refused_before_any_tool_is_asked(tmp_path: Path, mark: str) -> None:
    cp = _stand_in(tmp_path, CONF.replace("\r", ""), "eth9/" + mark)
    assert cp.returncode == 2 and cp.stdout == "sdv-link: refused: eth9 is wireless\n"
    assert (tmp_path / "tools.log").read_text(encoding="utf-8") == "" and not (tmp_path / "run").exists()


@posix
def test_a_link_conf_that_cannot_be_read_is_refused_as_that(tmp_path: Path) -> None:
    cp = _stand_in(tmp_path, None, "eth9")
    assert cp.returncode == 2 and cp.stdout == "sdv-link: refused: link.conf cannot be read\n"
    assert (tmp_path / "tools.log").read_text(encoding="utf-8") == ""


@posix
def test_an_interface_name_of_15_characters_is_one_and_of_16_is_none(tmp_path: Path) -> None:
    """IFNAMSIZ leaves 15. With no such interface and no wait, `up` ends with 0 and nothing done."""
    cp = _stand_in(tmp_path, CONF.replace("\r", "").replace("eth9", "e" * 15))
    assert cp.returncode == 0 and "no interface " + "e" * 15 in cp.stdout
    cp = subprocess.run(["sh", str(LINK), "up"], capture_output=True, text=True, timeout=60,
                        env=dict(os.environ, SDV_LINK_CONF=str(tmp_path / "c2"), SDV_LINK_SYS=str(tmp_path / "sys"), SDV_LINK_WAIT="0"))
    assert cp.returncode == 2                                    # c2 is not there
    (tmp_path / "c2").write_text(CONF.replace("\r", "").replace("eth9", "e" * 16), encoding="utf-8", newline="\n")
    cp = subprocess.run(["sh", str(LINK), "up"], capture_output=True, text=True, timeout=60,
                        env=dict(os.environ, SDV_LINK_CONF=str(tmp_path / "c2"), SDV_LINK_SYS=str(tmp_path / "sys"), SDV_LINK_WAIT="0"))
    assert cp.returncode == 2 and cp.stdout == "sdv-link: refused: LINK_IF is no interface name\n"


# --- the installer and the units -------------------------------------------------------------------------------------

def _install(tmp_path: Path, *args: str, link: str = CONF, rc: int = 0, at: str = "disable --now",
             env: dict[str, str] | None = None, script: Path = INSTALL) -> tuple[subprocess.CompletedProcess[str], Path, list[str]]:
    """The installer under a stand-in root, with a systemctl that writes its calls down and ends with `rc` on a call that
    begins with `at`."""
    root = tmp_path / "root"
    root.mkdir(exist_ok=True)
    f = tmp_path / "systemctl"
    f.write_text('#!/bin/sh\necho "$*" >>"%s/calls"\ncase "$*" in "%s"*) exit %d ;; esac\n' % (tmp_path, at, rc), encoding="utf-8", newline="\n")
    f.chmod(0o755)
    (tmp_path / "calls").write_text("", encoding="utf-8")
    (tmp_path / "link.env").write_bytes(link.encode())
    argv = [str(tmp_path / "link.env") if a == "FILE" else a for a in args]
    cp = subprocess.run(["sh", str(script), *argv], env=dict(os.environ, SDV_BOOT_ROOT=str(root), SDV_BOOT_SYSTEMCTL=str(f), **(env or {})),
                        capture_output=True, text=True, timeout=60)
    return cp, root, (tmp_path / "calls").read_text(encoding="utf-8").splitlines()


def _files(root: Path) -> list[str]:
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())


@posix
def test_install_takes_three_values_and_starts_nothing(tmp_path: Path) -> None:
    import pwd
    me = pwd.getpwuid(os.getuid()).pw_name
    if me == "root":
        pytest.skip("an ordinary login is needed as the tap's owner")
    cp, root, calls = _install(tmp_path, "install", "--link", "FILE", "--bridge-user", me)
    assert cp.returncode == 0, cp.stderr
    conf = root / "etc/sdv-local/link.conf"
    assert conf.read_bytes() == b"LINK_IF=eth9\nORIN_LINK_ADDR=192.0.2.1\nLINK_PREFIX=24\n"
    assert stat.S_IMODE(conf.stat().st_mode) == 0o600
    assert (root / "etc/sdv-local/bridge.env").read_text(encoding="utf-8") == "SUDO_USER=%s\n" % me
    assert (root / "usr/local/sbin/sdv-setup-bridge.sh").read_bytes() == BRIDGE.read_bytes()
    for n in ("sdv-link.sh", "sdv-setup-bridge.sh"):
        assert stat.S_IMODE((root / "usr/local/sbin" / n).stat().st_mode) == 0o755
    assert calls == ["daemon-reload", "enable sdv-link.service sdv-bridge.service"]
    assert not IP4.search(cp.stdout + cp.stderr)
    cp, root, calls = _install(tmp_path, "remove")
    assert cp.returncode == 0 and _files(root) == []
    assert "disable --now sdv-link.service" in calls and "disable --now sdv-bridge.service" in calls


@posix
def test_install_without_the_bridge(tmp_path: Path) -> None:
    cp, root, calls = _install(tmp_path, "install", "--link", "FILE")
    assert cp.returncode == 0, cp.stderr
    hook = root / "etc/NetworkManager/dispatcher.d/50-sdv-link"
    assert stat.S_IMODE(hook.stat().st_mode) == 0o755 and hook.read_bytes() == HOOK.read_bytes()
    assert _files(root) == ["etc/NetworkManager/dispatcher.d/50-sdv-link", "etc/sdv-local/link.conf",
                            "etc/systemd/system/sdv-link.service", "usr/local/sbin/sdv-link.sh"]


@posix
@pytest.mark.parametrize("args,link", [(("install",), CONF), (("install", "--link", "FILE", "--bridge-user", "root"), CONF),
                                       (("install", "--link", "FILE", "--bridge-user", "no-such-login"), CONF),
                                       (("install", "--link", "FILE"), "LINK_IF=eth9\nLINK_PREFIX=24\n"),
                                       (("install", "--link", "FILE"), CONF.replace("192.0.2.1", "192.0.2.0")), (("x",), CONF)])
def test_install_refuses_before_it_writes(tmp_path: Path, args: tuple[str, ...], link: str) -> None:
    cp, root, calls = _install(tmp_path, *args, link=link)
    assert cp.returncode == 2 and _files(root) == [] and calls == []


@posix
@pytest.mark.parametrize("args,link,why", [
    ((), CONF, "usage: install --link FILE [--bridge-user NAME] | remove | check"),
    (("install", "--link"), CONF, "--link needs a file"),
    (("install", "--link", "FILE", "--bridge-user"), CONF, "--bridge-user needs a login"),
    (("install", "--link", "FILE", "--force"), CONF, "unknown argument --force"),
    (("install", "--link", "FILE", "extra"), CONF, "unknown argument extra"),
    (("install", "--link", "NO-FILE"), CONF, "--link needs a file"),
    (("install", "--link", "FILE"), "LINK_IF=eth9\nLINK_PREFIX=24\n", "ORIN_LINK_ADDR is not in the file"),
    (("install", "--link", "FILE"), "ORIN_LINK_ADDR=192.0.2.1\nLINK_PREFIX=24\n", "LINK_IF is not in the file"),
    (("install", "--link", "FILE"), "LINK_IF=eth9\nORIN_LINK_ADDR=192.0.2.1\n", "LINK_PREFIX is not in the file"),
])
def test_each_refusal_of_the_installer_says_why_and_writes_nothing(tmp_path: Path, args: tuple[str, ...], link: str, why: str) -> None:
    """The exit alone does not tell them apart: the shell's own `shift` with nothing left ends with 2 as well."""
    cp, root, calls = _install(tmp_path, *[str(tmp_path / "none") if a == "NO-FILE" else a for a in args], link=link)
    assert cp.returncode == 2 and cp.stderr == "refused: %s\n" % why and cp.stdout == ""
    assert _files(root) == [] and calls == []


@posix
def test_the_bridge_is_refused_where_its_script_is_not_beside_the_package(tmp_path: Path) -> None:
    import pwd
    me = pwd.getpwuid(os.getuid()).pw_name
    if me == "root":
        pytest.skip("an ordinary login is needed as the tap's owner")
    alone = tmp_path / "a" / "b" / "orinboot"                     # the package with no scripts/orin two levels up
    shutil.copytree(str(PKG), str(alone))
    cp, root, calls = _install(tmp_path, "install", "--link", "FILE", "--bridge-user", me, script=alone / "install-orinboot.sh")
    assert cp.returncode == 2 and cp.stderr == "refused: scripts/orin/setup-bridge-orin.sh is not beside this package\n"
    assert _files(root) == [] and calls == []
    cp, root, calls = _install(tmp_path, "install", "--link", "FILE", script=alone / "install-orinboot.sh")
    assert cp.returncode == 0 and "sdv-bridge.service" not in calls[-1]       # without the bridge it needs no such script


@posix
@pytest.mark.parametrize("what,why", [("no-tmp", "mktemp"), ("etc-is-a-file", "mkdir"), ("conf-dir-read-only", "link.conf"),
                                      ("units-dir-read-only", "sdv-link.service"), ("reload", "enable"), ("enable", "enable")])
def test_a_step_of_the_install_that_fails_ends_it_with_1_and_enables_nothing(tmp_path: Path, what: str, why: str) -> None:
    if os.getuid() == 0:
        pytest.skip("root writes into a read-only directory")
    root = tmp_path / "root"
    root.mkdir()
    env, at = {}, "no call"
    if what == "no-tmp":
        env = {"TMPDIR": str(tmp_path / "none")}
    elif what == "etc-is-a-file":
        (root / "etc").write_text("", encoding="utf-8")
    elif what == "conf-dir-read-only":
        (root / "etc" / "sdv-local").mkdir(parents=True)
        (root / "etc" / "sdv-local").chmod(0o555)
    elif what == "units-dir-read-only":
        (root / "etc" / "systemd" / "system").mkdir(parents=True)
        (root / "etc" / "systemd" / "system").chmod(0o555)
    else:
        at = {"reload": "daemon-reload", "enable": "enable"}[what]
    try:
        cp, root, calls = _install(tmp_path, "install", "--link", "FILE", rc=1, at=at, env=env)
    finally:
        for d in ("sdv-local", "systemd/system"):
            if (root / "etc").is_dir() and (root / "etc" / d).is_dir():
                (root / "etc" / d).chmod(0o755)
    assert cp.returncode == 1 and cp.stderr.splitlines()[-1] == "failed: " + why and "installed" not in cp.stdout
    assert [c for c in calls if c.startswith("enable")] == ([] if what != "enable" else ["enable sdv-link.service"])
    if what not in ("reload", "enable"):
        assert calls == []


@posix
def test_remove_keeps_a_unit_that_does_not_stop(tmp_path: Path) -> None:
    _install(tmp_path, "install", "--link", "FILE")
    cp, root, _calls = _install(tmp_path, "remove", rc=1)
    assert cp.returncode == 1 and "etc/systemd/system/sdv-link.service" in _files(root)


def test_the_units_run_what_the_installer_writes() -> None:
    link = (PKG / "sdv-link.service").read_text(encoding="utf-8")
    bridge = (PKG / "sdv-bridge.service").read_text(encoding="utf-8")
    assert "ExecStart=/usr/local/sbin/sdv-link.sh up\n" in link and "ExecStop=/usr/local/sbin/sdv-link.sh down\n" in link
    assert "Type=exec\n" in link and "RemainAfterExit=yes\n" in link            # a boot without the interface is not held
    after = re.search(r"^After=(.*)$", link, re.M)
    assert after is not None and set(after.group(1).split()) == {"NetworkManager.service", "network-online.target", "sdv-bridge.service"}
    assert "Wants=network-online.target\n" in link                               # After= alone orders, but starts nothing
    assert "ExecStart=/usr/local/sbin/sdv-setup-bridge.sh\n" in bridge and "EnvironmentFile=/etc/sdv-local/bridge.env\n" in bridge
    for text in (link, bridge):
        assert "WantedBy=multi-user.target\n" in text and "Requires" not in text
    # the bridge script takes its user from SUDO_USER, and what exists already is kept
    assert 'target_user="${SUDO_USER:-' in BRIDGE.read_text(encoding="utf-8")


def test_package_files_hold_no_address_and_no_carriage_return() -> None:
    for p in PKG.iterdir():
        text = p.read_bytes().decode("utf-8")
        assert not IP4.search(text) and "\r" not in text, p
