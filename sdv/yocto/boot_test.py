#!/usr/bin/env python3
"""boot_test.py -- boot the guest's image under QEMU and check that it is the guest the Raspberry Pi 4 expects.

    boot_test.py --out DIR --work DIR [--databroker TAR --app 1.0.0=TAR --app 1.0.1=TAR --broken 1.0.2=TAR]
    boot_test.py --work DIR --prepare          only makes the SSH key and the data disk, for a later --prepared
    boot_test.py --out DIR --work DIR --prepared ...
    boot_test.py --work DIR --check-disk       only checks the data disk a run has left

--out is build.sh's output (Image, root.squashfs). --work is emptied first; it gets the consoles, a copy of the root image, a
data disk and an SSH key made for this run. The app images are vehicle-view's, as `docker save` tars (sdv/ota/README.md); without
them the updater's checks are printed as NOT RUN and the exit code is not 0.

The machine follows the guest's configuration on the board: two processors, 1536M, GICv2, virtio-mmio disks, the root image
first and the data disk second, the console on hvc0, the address on the kernel's command line. The first disk is /dev/vdb,
as on the board; `root-is-vdb` checks it. The root image is given WRITABLE, so
`image-unchanged` says something about the guest; the board gives it read-only. The network is QEMU's user mode, closed to the
outside, with documentation addresses.

Where the host has KVM or, on an Apple silicon Mac, hvf, the guest runs on the host's processor; elsewhere QEMU emulates one.
Emulation is slow: the updater gives a new app thirty seconds to show its heartbeats, and an emulated guest on a busy host may
miss them, so give the app images where the guest is not emulated. hvf has no GICv2, so there the machine has a GICv3. A Mac
has no mke2fs: make the disk on Linux with --prepare in a folder both can see.

Prints one line per check, `PASS name`, `FAIL name detail` or `NOT RUN name why`, and ends with `BOOT TEST PASS` (exit 0),
`BOOT TEST FAIL n` (1) or `BOOT TEST INCOMPLETE` with the checks that did not run (3).
Does not demonstrate: a boot under the QNX Hypervisor, the Orin's time (its address here never answers), or any timing.
Needs qemu-system-aarch64, e2fsprogs (but for --prepared) and the OpenSSH client. Standard library only; no root.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
GUEST, GATEWAY = "203.0.113.15", "203.0.113.2"
SILENT = "127.0.0.9"    # the time source: nothing answers there, and the updater takes a private or loopback address only
READY = b"G1-READY"
BOOT_S = 1500
# With no time source the gate runs to its end at every boot, and the databroker and the updater start after it. So a wait for the
# app is GATE_S, sdv-time-gate.service's TimeoutStartSec (330), and then APP_S for the databroker, the app and its page (300): 630.
GATE_S, APP_S = 330, 300
# files made, renamed over and counted without an end, some of them synced
WRITER = """mkdir -p /data/w; nohup sh -c 'i=0; while :; do i=$((i+1)); dd if=/dev/urandom of=/data/w/t bs=64k count=8 2>/dev/null
[ $((i%7)) = 0 ] && sync /data/w/t; mv /data/w/t /data/w/f$((i%40))
echo $i >/data/w/c; mv /data/w/c /data/w/count; done' >/dev/null 2>&1 </dev/null &"""
UNITS = ("sshd", "docker", "containerd", "chronyd", "sdv-time-gate", "sdv-time-late", "fake-hwclock", "sdv-hostkey", "sdv-ready", "sdv-seed")


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def run(argv: List[str], timeout: float = 300) -> Tuple[int, str]:
    """(exit code, output with errors); 124 on a timeout."""
    try:
        p = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        return 124, "timed out"
    return p.returncode, p.stdout.decode("utf-8", "replace").strip()


class Checks:
    def __init__(self) -> None:
        self.failed = 0
        self.missing: List[str] = []

    def not_run(self, name: str, why: str) -> None:
        self.missing.append(name)
        print("NOT RUN %s %s" % (name, why), flush=True)

    def end(self) -> int:
        print("BOOT TEST FAIL %d" % self.failed if self.failed else
              "BOOT TEST INCOMPLETE, not run: %s" % ", ".join(self.missing) if self.missing else "BOOT TEST PASS", flush=True)
        return 1 if self.failed else 3 if self.missing else 0

    def __call__(self, name: str, ok: bool, detail: str = "") -> bool:
        self.failed += not ok
        print("PASS %s" % name if ok else "FAIL %s %s" % (name, " ".join(detail.split())[:400]), flush=True)
        return ok


class Guest:
    def __init__(self, image: Path, root: Path, data: Path, work: Path) -> None:
        self.image, self.root, self.data, self.work = image, root, data, work
        self.key = work / "key"
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self.boots = 0
        self.proc: Optional[subprocess.Popen[bytes]] = None

    @property
    def console(self) -> Path:
        return self.work / ("console%d.log" % self.boots)

    def argv(self, system: str = sys.platform, kvm: Optional[bool] = None) -> List[str]:
        kvm = os.access("/dev/kvm", os.R_OK | os.W_OK) if kvm is None else kvm
        mac = system == "darwin"
        cpu = ["-accel", "hvf", "-cpu", "host"] if mac else ["-accel", "kvm", "-cpu", "host"] if kvm else ["-cpu", "cortex-a72"]
        cmdline = ("console=hvc0 earlycon=pl011,0x9000000 nokaslr root=/dev/vdb ro rootfstype=squashfs panic=-1 loglevel=5 "
                   "ip=%s::%s:255.255.255.0::eth0:off" % (GUEST, GATEWAY))
        return ["qemu-system-aarch64", "-M", "virt,gic-version=%d" % (3 if mac else 2)] + cpu + ["-smp", "2", "-m", "1536",
                "-nodefaults", "-display", "none", "-monitor", "none", "-serial", "file:%s" % (self.work / "serial.log"),
                "-kernel", str(self.image), "-append", cmdline,
                "-drive", "if=none,id=root,file=%s,format=raw" % self.root, "-device", "virtio-blk-device,drive=root",
                "-drive", "if=none,id=data,file=%s,format=raw" % self.data, "-device", "virtio-blk-device,drive=data",
                "-netdev", "user,id=n0,net=203.0.113.0/24,host=%s,restrict=on,hostfwd=tcp:127.0.0.1:%d-%s:22" % (GATEWAY, self.port, GUEST),
                "-device", "virtio-net-device,netdev=n0",
                "-device", "virtio-serial-device", "-chardev", "file,id=c0,path=%s" % self.console, "-device", "virtconsole,chardev=c0",
                "-rtc", "base=2001-01-01T00:00:00,clock=vm"]

    def start(self) -> None:
        self.boots += 1
        self.console.write_bytes(b"")
        self.proc = subprocess.Popen(self.argv(), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                     stderr=open(self.work / "qemu.err", "ab"), start_new_session=True)

    def ready(self, count: int = 1) -> bool:
        end = time.monotonic() + BOOT_S
        while time.monotonic() < end:
            if self.console.read_bytes().count(READY) >= count:
                return True
            if self.proc is None or self.proc.poll() is not None:
                return False
            time.sleep(2)
        return False

    def kill(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            os.kill(self.proc.pid, signal.SIGKILL)
        if self.proc is not None:
            self.proc.wait()

    def off(self) -> bool:
        self.sh("systemctl poweroff", 60)
        try:
            assert self.proc is not None
            self.proc.wait(300)
            return True
        except subprocess.TimeoutExpired:
            self.kill()
            return False

    def opts(self) -> List[str]:
        return ["-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=accept-new", "-o", "UserKnownHostsFile=%s" % (self.work / "known_hosts"),
                "-o", "ConnectTimeout=20", "-o", "IdentitiesOnly=yes", "-i", str(self.key)]

    def sh(self, command: str, timeout: float = 300) -> Tuple[int, str]:
        return run(["ssh", "-o", "LogLevel=ERROR"] + self.opts() + ["-p", str(self.port), "root@127.0.0.1", command], timeout)

    def answers(self) -> bool:
        for _ in range(24):
            if self.sh("true", 40)[0] == 0:
                return True
            time.sleep(5)
        return False

    def push(self, source: Path, *args: str) -> Tuple[int, str]:
        return run([sys.executable, "-B", str(source / "sdv/ota/guest/guest_push.py"), args[0], "--guest", "127.0.0.1", "--port", str(self.port),
                    "--identity", str(self.key), "--known-hosts", str(self.work / "known_hosts")] + list(args[1:]), 1500)

    def running(self) -> str:
        """The image ID the updater's label names on the running app container, or an empty string."""
        rc, out = self.sh("docker inspect --format '{{if .State.Running}}{{index .Config.Labels \"sdv.ota.image\"}}{{end}}' sdv-ota-app 2>/dev/null")
        return out if rc == 0 else ""

    def page_version(self) -> str:
        code = "import json,urllib.request as u; print(json.load(u.urlopen('http://127.0.0.1:8080/view.json', timeout=10))['version'])"
        rc, out = self.sh("python3 -c %s 2>/dev/null" % shlex.quote(code))
        return out if rc == 0 else ""

    def gate_ended(self) -> bool:
        return self.sh("for i in $(seq %d); do systemctl is-active -q sdv-time-gate && exit 0; sleep 1; done; exit 1" % GATE_S, GATE_S + 60)[0] == 0

    def wait(self, image_id: str, version: str) -> bool:
        """The app runs and its page answers: at most APP_S of pauses, once the gate has ended."""
        if not self.gate_ended():
            return False
        for _ in range(APP_S // 5):
            if self.running() == image_id and self.page_version() == version:
                return True
            time.sleep(5)
        return False


def make_data(work: Path) -> Path:
    """The data disk as a board day makes it: the key's public half, the time source and nothing else."""
    run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "boot-test", "-f", str(work / "key")])
    stage = work / "stage"
    (stage / "ssh").mkdir(parents=True)
    (stage / "chrony/sources").mkdir(parents=True)
    shutil.copy(work / "key.pub", stage / "ssh/authorized_keys")
    (stage / "chrony/sources/orin.sources").write_text("server %s iburst minpoll 4 maxpoll 6\n" % SILENT)
    os.chmod(stage / "ssh", 0o700)
    os.chmod(stage / "ssh/authorized_keys", 0o600)
    disk = work / "data.img"
    with open(disk, "wb") as f:
        f.truncate(6 << 30)
    rc, out = run(["mke2fs", "-q", "-F", "-t", "ext4", "-L", "sdvdata", "-E", "root_owner=0:0", "-d", str(stage), str(disk)])
    if rc:
        raise SystemExit("mke2fs: " + out)
    # mke2fs copies this user's numbers; sshd wants root's
    paths = ["/ssh", "/ssh/authorized_keys", "/chrony", "/chrony/sources", "/chrony/sources/orin.sources"]
    script = work / "owner.debugfs"
    script.write_text("".join("sif %s uid 0\nsif %s gid 0\n" % (p, p) for p in paths))
    rc, out = run(["debugfs", "-w", "-f", str(script), str(disk)])
    if rc:
        raise SystemExit("debugfs: " + out)
    return disk


def fragment_missing(have: str) -> List[str]:
    """The lines of the layer's kernel fragment a running kernel's configuration does not hold."""
    lines = set(have.splitlines())
    frag = (HERE / "meta-sdv/recipes-kernel/linux/linux-yocto/sdv-guest.cfg").read_text(encoding="utf-8").splitlines()
    set_names = {x.split("=")[0] for x in lines if x.startswith("CONFIG_")}
    return [x for x in frag if (x.startswith("CONFIG_") and x not in lines) or (x.endswith(" is not set") and x.split()[1] in set_names)]


def check_system(g: Guest, check: Checks, source: Path) -> None:
    def out(cmd: str) -> str:
        return g.sh(cmd)[1]

    g.sh("systemctl is-system-running --wait", 600)     # the time gate gives a silent source its time before it says `none`
    console = g.console.read_bytes()
    check("console-root-shell", b"root@sdv-guest" in console and b"Password:" not in console, "no root prompt on the console")
    root, vdb = out("mountpoint -d /"), out("cat /sys/class/block/vdb/dev")
    check("root-is-vdb", bool(re.fullmatch(r"\d+:\d+", root)) and root == vdb, "%s %s" % (root, vdb))
    root = out("findmnt -no FSTYPE,OPTIONS /")
    check("root-read-only", bool(re.match(r"squashfs\s+ro\b", root)), root)
    rc, text = g.sh("touch /etc/x")
    check("root-write-refused", rc != 0 and "Read-only file system" in text, text)
    data = out("findmnt -no SOURCE,FSTYPE,OPTIONS /data")
    check("data-is-vda-ext4", bool(re.match(r"/dev/vda\s+ext4\s+rw\b.*noatime", data)), data)
    check("data-writable", g.sh("echo one >/data/marker && sync")[0] == 0)
    check("var-and-tmp-are-tmpfs", out("findmnt -no FSTYPE /var; findmnt -no FSTYPE /tmp").split() == ["tmpfs", "tmpfs"])
    failed = out("systemctl --failed --no-legend --plain")
    check("no-failed-unit", failed == "" and out("systemctl is-system-running") == "running", failed or out("systemctl list-jobs"))
    for u in UNITS:
        check("active-" + u, out("systemctl is-active %s" % u) == "active", out("systemctl status --no-pager %s" % u))
    other = out("systemctl list-unit-files --no-legend 'systemd-networkd*' 'systemd-resolved*' 'systemd-timesyncd*' 'ntpd*'")
    check("no-second-time-or-network-service", other == "", other)
    check("address-from-the-command-line", GUEST in out("ip -4 -o addr show dev eth0"))
    listening = sorted(set(re.findall(r"[:\]](\d+)\s", "\n".join(re.sub(r"\s+\S+$", " ", x) for x in out("ss -H -tuln").splitlines()))))
    check("only-ssh-listens", listening == ["22"], out("ss -H -tuln"))
    check("hostname", out("hostname") == "sdv-guest")

    text = run(["ssh", "-v"] + g.opts() + ["-o", "PubkeyAuthentication=no", "-p", str(g.port), "root@127.0.0.1", "true"])[1]
    offered = re.findall(r"Authentications that can continue: (\S+)", text)
    check("ssh-by-key-only", bool(offered) and set(offered) == {"publickey"}, str(offered))
    shadow = out("cut -d: -f2 /etc/shadow").split()
    check("no-password", bool(shadow) and all(x[0] in "*!" for x in shadow), "an account has a password field")
    rc, text = g.sh("test -s /data/ssh/ssh_host_ed25519_key && ! ls /etc/ssh/ssh_host_* /var/run/ssh/ssh_host_* 2>/dev/null")
    check("host-key-on-data-only", rc == 0, text)

    conf = (source / "sdv/timesync/guest/chrony.conf.in").read_bytes()
    check("chrony-conf-is-timesync's", out("sha256sum /etc/chrony.conf").split()[0] == hashlib.sha256(conf).hexdigest())
    check("chrony-reads-the-source-on-data", SILENT in out("chronyc -n sources"), out("chronyc -n sources"))
    check("chronyd-is-not-root", out("ps -o user= -C chronyd").split()[:1] == ["chronyd"], out("ps -o user,args -C chronyd"))
    check("time-gate-says-none", out("cat /run/sdv-time/state") == "none")
    for part, name, there in (("guest", "sdv-time-gate.sh", "/usr/local/sbin/sdv-time-gate.sh"),
                              ("guest", "sdv-time-gate.service", "$(systemctl show sdv-time-gate -p FragmentPath --value)"),
                              ("orin", "sdv-time-late.service", "$(systemctl show sdv-time-late -p FragmentPath --value)")):
        have_sum = out("sha256sum %s" % there).split()[0]
        check("%s-is-timesync's" % name, have_sum == sha256(source / "sdv/timesync" / part / name), have_sum)
    check("chronyd-pulls-the-gate-in", "sdv-time-gate.service" in out("systemctl show chronyd -p Wants --value").split())
    gone = g.sh("systemctl stop chrony && ! systemctl is-active -q sdv-time-gate")[0] == 0
    back = g.sh("systemctl start chrony")[0] == 0 and g.gate_ended()
    check("gate-follows-chronyd", gone and back and out("cat /run/sdv-time/state") == "none", "stopped=%s back=%s" % (gone, back))
    before = out("systemctl show sdv-time-gate -p Before --value")
    check("time-gate-before-the-updater", "sdv-ota.service" in before and "sdv-databroker.service" in before, before)

    missing = fragment_missing(out("zcat /proc/config.gz"))
    check("kernel-options", not missing, ", ".join(missing))
    check("no-kernel-module", out("cat /proc/modules") == "" and g.sh("ls -d /lib/modules/*/kernel 2>/dev/null")[0] != 0)
    rc, text = g.sh("ip link add v0 type veth peer name v1 && ip link add b0 type bridge && tc qdisc add dev v0 root netem loss 1% "
                    "&& ip link del v0 && ip link del b0")
    check("veth-bridge-netem", rc == 0, text)
    rc, text = g.sh("strace -V && tcpdump --version && arping -V && ethtool --version && nc -h 2>&1 | grep -q usage")
    check("tools", rc == 0, text)

    info = out("docker info --format '{{.Driver}} {{.CgroupVersion}} {{.CgroupDriver}} {{.LoggingDriver}} {{.DockerRootDir}}'")
    check("docker-as-configured", info == "overlayfs 2 systemd json-file /data/docker", info)
    rc, text = g.sh("PYTHONPATH=/opt/sdv/py python3 -B -c 'from kuksa_client.grpc import VSSClient; import grpc, google.protobuf'")
    check("kuksa-client-imports", rc == 0, text)

    sys.path.insert(0, str(source / "sdv/ota/guest"))
    import guest_push  # noqa: PLC0415
    want = {dst: sha256(source / src) for src, dst in guest_push.INSTALL_FILES}
    have = {}
    for line in out("cd /data/sdv && find . -type f -not -path './state/*' -exec sha256sum {} +").splitlines():
        digest, name = line.split(None, 1)
        have[name[2:]] = digest
    check("seeded-updater-is-the-tree's", have == want, "different: %s" % sorted(k for k in set(want) | set(have) if want.get(k) != have.get(k)))


def check_updater(g: Guest, check: Checks, source: Path, databroker: Path, apps: Dict[str, Path], broken: Tuple[str, Path]) -> Tuple[str, str]:
    """Install, update, roll back and refuse. Returns the image ID and the version that must run at the end."""
    sys.path.insert(0, str(source / "sdv/ota/guest"))
    import guest_push  # noqa: PLC0415
    import ota_docker  # noqa: PLC0415
    rc, text = g.push(source, "install", "--bench", "--databroker-tar", str(databroker),
                      "--databroker-image", ota_docker.tar_manifest_digest(databroker))
    check("updater-install", rc == 0, text)
    last = ("", "")
    for version, tar in sorted(apps.items()):
        rc, text = g.push(source, "push", "--unsigned", "--tar", str(tar), "--version", version)
        last = (guest_push.image_id_of(tar), version)
        check("app-%s-applied" % version, rc == 0 and '"applied"' in text and g.wait(*last), "rc=%d %s running=%s" % (rc, text, g.running()))
    env = g.sh("docker inspect --format '{{json .Config.Env}}' sdv-ota-app")[1]
    check("app-takes-the-feed-from-the-time-source", "VV_FEED_PEER=" + SILENT in env, env)
    rc, text = g.push(source, "push", "--unsigned", "--tar", str(broken[1]), "--version", broken[0])
    check("app-%s-rolled-back" % broken[0], rc == 1 and '"rolled-back"' in text and g.wait(*last), "rc=%d %s running=%s" % (rc, text, g.running()))
    rc, text = g.push(source, "request", "--image-id", "sha256:" + "e" * 64)
    check("unknown-image-refused", rc == 1 and '"refused"' in text and g.running() == last[0], "rc=%d %s" % (rc, text))
    return last


def check_disk(disk: Path, check: Checks) -> None:
    rc, text = run(["e2fsck", "-fn", str(disk)])
    check("data-disk-clean", rc == 0, text)


def version_tar(s: str) -> Tuple[str, Path]:
    version, _, tar = s.partition("=")
    if not tar or not Path(tar).is_file():
        raise argparse.ArgumentTypeError("not VERSION=TAR")
    return version, Path(tar)


def main() -> int:
    p = argparse.ArgumentParser(description="Boot the guest's image under QEMU and check it.")
    p.add_argument("--out", type=Path)
    how = p.add_mutually_exclusive_group()
    how.add_argument("--prepare", action="store_true")
    how.add_argument("--prepared", action="store_true")
    how.add_argument("--check-disk", action="store_true")
    p.add_argument("--work", type=Path, required=True)
    p.add_argument("--source", type=Path, default=REPO)
    p.add_argument("--databroker", type=Path)
    p.add_argument("--app", type=version_tar, action="append", default=[])
    p.add_argument("--broken", type=version_tar)
    a = p.parse_args()
    os.nice(10)
    if a.check_disk:
        check = Checks()
        check_disk(a.work / "data.img", check)
        return 1 if check.failed else 0
    if not a.prepared:
        shutil.rmtree(a.work, ignore_errors=True)
        a.work.mkdir(parents=True)
    work = a.work.resolve()
    data = work / "data.img" if a.prepared else make_data(work)
    if a.prepare:
        print("prepared %s" % work)
        return 0
    if a.out is None:
        p.error("--out is needed")
    image = a.out / "root.squashfs"
    before = sha256(image)
    root = work / "root.squashfs"
    shutil.copyfile(image, root)
    g = Guest(a.out / "Image", root, data, work)
    check = Checks()
    last = ("", "")
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))     # so the machine and the key go too
    try:
        g.start()
        if not check("boots-to-ready", g.ready(), g.console.read_bytes()[-600:].decode("utf-8", "replace")) or not check("ssh-by-key", g.answers()):
            return 1
        check_system(g, check, a.source)
        if a.databroker and a.app and a.broken:
            last = check_updater(g, check, a.source, a.databroker, dict(a.app), a.broken)
        else:
            check.not_run("the-updater", "no app images given")

        clock = int(g.sh("sync; date +%s")[1])
        g.sh("systemctl reboot", 60)
        check("reboot-ready", g.ready(2) and g.answers())
        check("data-kept-over-reboot", g.sh("cat /data/marker")[1] == "one")
        if last[0]:
            check("app-back-after-reboot", g.wait(*last), "running=%s" % g.running())
            check("databroker-back-after-reboot", g.sh("systemctl is-active sdv-databroker")[1] == "active")
        g.sh("echo two >/data/marker; fake-hwclock save; sync")
        g.sh(WRITER)
        time.sleep(5)
        first = g.sh("cat /data/w/count")[1]
        time.sleep(3)
        second = g.sh("cat /data/w/count")[1]
        writing = first.isdigit() and second.isdigit() and int(second) > int(first)
        g.kill()
        check("written-to-when-the-power-went", writing, "%s %s" % (first, second))
        g.start()
        check("ready-after-a-power-cut", g.ready() and g.answers())
        check("data-kept-over-a-power-cut", g.sh("cat /data/marker")[1] == "two")
        rc, text = g.sh("cat /data/w/f* >/dev/null && dmesg | grep -i 'EXT4-fs error'")
        check("no-read-error-after-the-cut", rc == 1 and text == "", text)
        g.sh("rm -rf /data/w")
        check("clock-not-back", int(g.sh("date +%s")[1] or 0) >= clock)
        if last[0]:
            check("app-back-after-a-power-cut", g.wait(*last), "running=%s" % g.running())
        check("no-failed-unit-at-the-end", g.sh("systemctl --failed --no-legend --plain")[1] == "", g.sh("systemctl --failed")[1])
        check("powers-off", g.off())
        if shutil.which("e2fsck"):
            check_disk(g.data, check)
        else:
            check.not_run("data-disk-clean", "no e2fsck here: give --check-disk on a Linux host")
    finally:
        g.kill()
        for f in ("key", "key.pub"):
            (work / f).unlink(missing_ok=True)
    check("image-unchanged", sha256(root) == before == sha256(image))
    result = {"failed": check.failed, "not_run": check.missing, "root_sha256": before}
    (work / "result.json").write_text(json.dumps(result) + "\n")
    return check.end()


if __name__ == "__main__":
    sys.exit(main())
