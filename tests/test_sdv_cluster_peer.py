"""The cluster's feed and backup sockets with --feed-peer and --feed-bind (sdv/cluster): a datagram of another address moves
nothing. One program for each socket, built as its own test file builds it: qnx-cluster behind test_sdv_cluster_show.py's
display (the renderer v2, both sockets) and qnx-cluster-guest behind test_sdv_cluster_guest.py's region.

- A foreign sender with a sequence far ahead, the case that takes the cluster over without the option: with it nothing of
  the foreign values is shown or published, the real sender's datagrams are not dropped by the order rule, and the foreign
  ones are counted.
- Without the option: the same foreign sender is taken, and the line of foreign counts is not printed.
- --feed-bind: the named address alone is served.
- --feed-ends: both from the file the host wrote at its start; one that does not hold them starts nothing.
- The Pi 4's sets (sdv/cluster/pi4): their own line, run as the card's loader gives it, takes the named sender alone.
- The refused command lines, without the value they were given.

Does not demonstrate: the QNX build, the boards' network, or any protection against a sender that writes the peer's address
as its own: the option is a filter, not authentication. Linux only (the whole of 127.0.0.0/8 is local there).
"""
import os
import re
import signal
import socket
import subprocess
import time

import pytest

import test_sdv_cluster_guest as tg
import test_sdv_cluster_show as ts
from test_sdv_cluster_guest import guest_o2  # noqa: F401 -- a fixture
from test_sdv_cluster_show import app, live  # noqa: F401 -- fixtures

PEER, FOREIGN, OTHER = "127.0.0.1", "127.0.0.7", "127.0.0.9"
FAR = 1_000_000                                          # a sequence far ahead of the real sender's
FALSE = dict(ts.AUTOPILOT, v=55.0, gear=5)               # the foreign sender's values: a drive with the autopilot on
RIGHT = dict(ts.V2)
PI4 = ts.CLUSTER / "pi4"                                 # the option files of the Pi 4's sets
NET = "/tmp/sdv-net"                                     # where the Pi 4's host writes its address and the Orin's


class ForeignSocket(socket.socket):
    """A socket whose datagrams leave from FOREIGN."""

    def __init__(self, *args):
        super().__init__(*args)
        self.bind((FOREIGN, 0))


def foreign(live, monkeypatch, port, make):  # noqa: F811
    """A Sender of test_sdv_cluster_show.py whose every datagram, the first too, leaves from FOREIGN."""
    with monkeypatch.context() as m:
        m.setattr(ts.socket, "socket", ForeignSocket)
        return live.send(port, make)


def ends_file(tmp_path, text="HOST_ADDR=%s\nPEER_ADDR=%s\n" % (PEER, PEER)):
    """The file the host writes at its start, as the host's script writes it."""
    f = tmp_path / "net"
    f.write_bytes(text.encode("ascii"))
    return str(f)


def set_line(name, tmp_path):
    """The words of a set's option file, with the test's file in the place of the host's."""
    words = (PI4 / name).read_text(encoding="ascii").split()
    assert words.count(NET) == 1
    return [ends_file(tmp_path) if w == NET else w for w in words]


def foreign_line(out):
    found = re.findall(r"^qnx-cluster(?:-guest)?: foreign feed (\d+)(?: backup (\d+))?$", out, re.M)
    assert len(found) == 1, out
    return [int(x) for x in found[0] if x]


def test_a_foreign_sender_moves_neither_the_feed_nor_the_backup(live, monkeypatch):  # noqa: F811
    a = live.start(*ts.V2_ARGS, "--feed-peer", PEER)
    # The foreign ones first and alone: nothing of them is shown.
    foreign(live, monkeypatch, a.port, lambda n: ts.cf.encode2(FAR + n, 0, **FALSE))
    foreign(live, monkeypatch, a.backup_port, lambda n: ts.cb.encode(FAR + n, 0, 0, 40000, 5))
    a.shows("no data under the foreign senders", source=ts.NO_DATA, card=ts.E01)
    posts = a.posts()
    a.wait(lambda: a.posts() > posts + 20, "frames go on")
    live.send(a.port, lambda n: ts.cf.encode2(2 * FAR + n, 0, **RIGHT))
    a.shows("the real feeder beside them", source=ts.PRIMARY, chips=0, speed_src=1)
    posts = a.posts()
    a.wait(lambda: a.posts() > posts + 20, "frames go on")
    assert a.modes()[-1]["source"] == ts.PRIMARY and {m["drive"] for m in a.modes()} == {ts.MANUAL}
    assert not [m for m in a.modes() if m["source"] == ts.BACKUP]
    rc, out, err = a.stop()
    assert rc == 0 and err == ""
    feed, backup = foreign_line(out)
    assert feed > 20 and backup > 20 and out.splitlines()[-1].startswith("qnx-cluster: foreign feed ")


def test_without_the_option_every_sender_is_taken_and_nothing_is_said_of_it(live, monkeypatch):  # noqa: F811
    a = live.start(*ts.V2_ARGS)
    foreign(live, monkeypatch, a.port, lambda n: ts.cf.encode2(FAR + n, 0, **FALSE))
    a.shows("the foreign sender's values", source=ts.PRIMARY, drive=ts.AUTO)
    rc, out, err = a.stop()
    assert rc == 0 and err == "" and "foreign" not in out


def test_feed_bind_serves_the_named_address_alone_on_both_sockets(live):  # noqa: F811
    a = live.start(*ts.V2_ARGS, "--feed-bind", OTHER)
    a.wait(lambda: a.posts() > 0, "it runs")
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        for port in (a.port, a.backup_port):
            s.connect((PEER, port))
            s.send(b"x")
            with pytest.raises(ConnectionRefusedError):  # nobody is bound to the back end's own address
                end = time.monotonic() + 5
                while time.monotonic() < end:
                    s.send(b"x")
                    time.sleep(0.01)
        s.close()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        for k in range(1, 200):
            s.sendto(ts.cf.encode2(k, 0, **RIGHT), (OTHER, a.port))
            s.sendto(ts.cb.encode(k, 0, 0, 20000, 3), (OTHER, a.backup_port))
            time.sleep(0.02)
    rc, out, err = a.stop()
    assert rc == 0 and err == "" and "foreign" not in out
    assert re.search(r"^qnx-cluster: accepted [1-9]", out, re.M) and re.search(r"^qnx-cluster: backup accepted [1-9]", out, re.M)


def test_a_set_s_own_line_takes_the_named_sender_alone(live, monkeypatch, tmp_path):  # noqa: F811
    """udp/args as the loader passes it, under the pipe cl-super gives: a foreign sender far ahead, then the real feeder."""
    r, w = os.pipe()
    a = live.start(*set_line("udp/args", tmp_path), fd3=w)
    os.close(w)
    foreign(live, monkeypatch, a.port, lambda n: ts.cf.encode2(FAR + n, 0, **FALSE))
    foreign(live, monkeypatch, a.backup_port, lambda n: ts.cb.encode(FAR + n, 0, 0, 40000, 5))
    a.shows("no data under the foreign senders", source=ts.NO_DATA, card=ts.E01)
    live.send(a.port, lambda n: ts.cf.encode2(n, 0, **RIGHT))
    a.shows("the real feeder beside them", source=ts.PRIMARY, chips=0, speed_src=1)
    rc, out, err = a.stop()
    os.close(r)
    assert rc == 0 and err == "" and {m["drive"] for m in a.modes()} == {ts.MANUAL}
    feed, backup = foreign_line(out)
    assert feed > 0 and backup > 0


def test_every_set_of_the_pi4_names_the_host_s_file_and_no_address():
    """What the loader of the card takes: one line of plain characters, passed on as it stands. No word of it is a sender's or
    this host's address, and none opens the feed's port to every address."""
    assert sorted(p.relative_to(PI4).as_posix() for p in PI4.rglob("*") if p.is_file()) == ["score/args", "score/gw.args", "udp/args"]
    for name, option in (("udp/args", "--feed-ends"), ("score/args", "--feed-ends"), ("score/gw.args", "--ends")):
        text = (PI4 / name).read_bytes().decode("ascii")
        assert re.fullmatch(r"[A-Za-z0-9 ./_=:,-]+\n", text), name
        words = text.split()
        assert words.count(option) == 1 and words[words.index(option) + 1] == NET, name
        assert not {"--feed-bind", "--feed-peer", "--bind", "--peer"} & set(words) and not re.search(r"\d\.\d+\.\d", text), name


@pytest.mark.parametrize("text", [
    None, "", "HOST_ADDR=127.0.0.1\n", "PEER_ADDR=127.0.0.1\n", "HOST_ADDR=127.0.0.1\nPEER_ADDR=127.0.0.1",
    "HOST_ADDR=127.0.0.1\nPEER_ADDR=127.0.0.1\nMORE=1\n", "HOST_ADDR=127.0.0.1\nHOST_ADDR=127.0.0.1\nPEER_ADDR=127.0.0.1\n",
    "HOST_ADDR=127.0.0.1\nPEER_ADDR=\n", "HOST_ADDR=127.0.0.1\r\nPEER_ADDR=127.0.0.1\r\n", "HOST_ADDR=127.0.0.1\nPEER_ADDR=192.0.2.77\n",
    "HOST_ADDR=0.0.0.0\nPEER_ADDR=127.0.0.1\n", "HOST_ADDR=orin.example\nPEER_ADDR=127.0.0.1\n", "HOST_ADDR=127.0.0.1\nPEER_ADDR=127.0.0.1 \n",
    "HOST_ADDR=127.0.0.1\nPEER_ADDR=127.0.0.1" + "0" * 40 + "\n"])
def test_a_file_that_does_not_hold_the_two_addresses_starts_nothing(app, tmp_path, text):  # noqa: F811
    """No file, a line cut or missing, one too many, an address of another kind: exit 2 and one line, which is what makes the
    loader of the card go on to the next set and say so. The feed is never taken without the filter that was asked for."""
    path = str(tmp_path / "absent") if text is None else ends_file(tmp_path, text)
    a = ts.App(app, tmp_path, *ts.V2_ARGS, "--feed-ends", path)
    try:
        assert a.p.wait(timeout=60) == 2
        assert a.err.read_text(encoding="ascii") == ("qnx-cluster: --feed-ends: the file does not give HOST_ADDR and PEER_ADDR, each an "
                                                     "IPv4 literal in loopback or RFC 1918\n") and a.out.read_text(encoding="ascii") == ""
    finally:
        a.close()


@pytest.mark.parametrize("args, words", [
    (["--feed-ends", NET, "--feed-peer", PEER], "--feed-ends takes the place of --feed-bind and --feed-peer"),
    (["--feed-bind", PEER, "--feed-ends", NET], "--feed-ends takes the place of --feed-bind and --feed-peer"),
    (["--feed-ends"], "--feed-ends needs a value"),
    (["--source", "link", "--feed-ends", NET], "--feed-ends is taken with --source feed or score only"),
    (["--pattern", "--feed-ends", NET], "--feed-ends is taken with --source feed or score only"),
    (["--budget-check", "all", "--feed-ends", NET], "--budget-check takes --renderer v2, --route, --size and --swap-rb only"),
    (["--feed-peer", "192.0.2.77"], "--feed-peer: not an IPv4 literal in loopback or RFC 1918"),
    (["--feed-bind", "orin.example"], "--feed-bind: not an IPv4 literal in loopback or RFC 1918"),
    (["--feed-peer", "0.0.0.0"], "--feed-peer: not an IPv4 literal in loopback or RFC 1918"),
    (["--feed-peer"], "--feed-peer needs a value"), (["--feed-peer", PEER, "--feed-peer", PEER], "--feed-peer is given twice"),
    (["--source", "link", "--feed-peer", PEER], "--feed-bind and --feed-peer are taken with --source feed or score only"),
    (["--pattern", "--feed-bind", PEER], "--feed-bind and --feed-peer are taken with --source feed or score only"),
    (["--budget-check", "all", "--feed-peer", PEER], "--budget-check takes --renderer v2, --route, --size and --swap-rb only")])
def test_the_cluster_refuses(app, tmp_path, args, words):  # noqa: F811
    a = ts.App(app, tmp_path, *args)
    try:
        assert a.p.wait(timeout=60) == 2
        assert a.err.read_text(encoding="ascii") == "qnx-cluster: %s\n" % words and a.out.read_text(encoding="ascii") == ""
    finally:
        a.close()


# ============================================================ the guest

def test_the_guest_drops_a_foreign_sender_before_the_step(guest_o2):  # noqa: F811
    name, g = tg.shm_name(), None
    try:
        g = tg.Guest(guest_o2, "--feed-peer", PEER, shm=name)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.bind((FOREIGN, 0))
            for k in range(5):
                s.sendto(tg.dg(seq=FAR + k, **tg.MOVING), (tg.FEED_ADDR, g.feed_port))
        for k in range(1, 4):
            g.send(tg.dg(seq=k, **tg.MOVING))            # far behind the foreign ones: an order drop if those had been taken
        time.sleep(0.5)
        rc, err = g.stop(signal.SIGTERM)
    finally:
        if g is not None:
            g.kill()
        tg.shm_gone(name)
    assert rc == 0 and err == ""
    _published, accepted, restarts, drops = tg.counts(g.lines)
    assert (accepted, restarts, sum(drops.values())) == (3, 0, 0) and foreign_line("\n".join(g.lines)) == [5]


def test_without_the_option_the_guest_takes_every_sender_and_with_feed_bind_the_named_address(guest_o2):  # noqa: F811
    for args, to in (([], tg.FEED_ADDR), (["--feed-bind", OTHER], OTHER)):
        name, g = tg.shm_name(), None
        try:
            g = tg.Guest(guest_o2, *args, shm=name)
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.bind((FOREIGN, 0))
                s.sendto(tg.dg(seq=1, **tg.MOVING), (to, g.feed_port))
                s.sendto(tg.dg(seq=2, **tg.MOVING), (PEER, g.feed_port))      # bound to neither
            time.sleep(0.5)
            rc, err = g.stop(signal.SIGTERM)
        finally:
            if g is not None:
                g.kill()
            tg.shm_gone(name)
        assert rc == 0 and err == "" and tg.counts(g.lines)[1] == 1 and "foreign" not in "\n".join(g.lines)


@pytest.mark.parametrize("args, words", [
    (["--feed-peer", "192.0.2.77"], "--feed-peer: not an IPv4 literal in loopback or RFC 1918"),
    (["--feed-bind", "0.0.0.0"], "--feed-bind: not an IPv4 literal in loopback or RFC 1918"),
    (["--feed-peer"], "--feed-peer needs a value"),
    (["--selftest", "--feed-peer", PEER], "--selftest does not take --feed-bind or --feed-peer")])
def test_the_guest_refuses(guest_o2, args, words):  # noqa: F811
    r = subprocess.run([guest_o2, "guest", str(tg.free_port()), "0", str(tg.TEST_PERIOD), *args], capture_output=True, text=True, timeout=30)
    assert (r.returncode, r.stdout, r.stderr) == (2, "", "qnx-cluster-guest: %s\n" % words)
