"""scripts/qhv's gates and its interactive launcher, on synthetic logs and files: no QNX image, no QEMU.

What this does NOT show: anything about a real boot. The logs hold only the lines the gates look for.
"""
import hashlib
import os
import shutil
import socket
import subprocess
import sys

import pytest

from test_aws_tooling import BASH, _path_with, needs_bash

QHV = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts", "qhv")
POWERSHELL = shutil.which("powershell") or shutil.which("pwsh")
RMGRS = ("slogger2", "PCI Services", "fsevmgr", "Networking", "sshd")


def _sh(script, *args):
    r = subprocess.run([x.replace("\\", "/") for x in [BASH, os.path.join(QHV, script)] + [str(a) for a in args]], capture_output=True,
                       encoding="utf-8", env=dict(os.environ, PATH=_path_with()), timeout=120)
    return r.returncode, r.stdout + r.stderr


def _marker():
    """The line post_start.custom prints before it starts the guest: the log's host part ends there."""
    with open(os.path.join(QHV, "post_start.custom"), encoding="utf-8") as f:
        return next(ln.split('"')[1] for ln in f if ln.startswith('echo "=== AUTO-START'))


def _bringup(tmp_path, host, guest=("sshd",)):
    log = tmp_path / "boot.log"
    lines = ["---> Starting %s" % x for x in host] + [_marker()] + ["---> Starting %s" % x for x in guest] + ["VIRTIO"]
    log.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    return _sh("verify-bringup.sh", "--log", log, "--smp", "1")


@needs_bash
def test_a_full_host_part_is_nominal(tmp_path):
    rc, out = _bringup(tmp_path, RMGRS)
    assert rc == 0 and "RESULT: PASS" in out, out


@needs_bash
@pytest.mark.parametrize("absent,word,code", [
    ("Networking", "FLAG", 3), ("sshd", "FLAG", 3),
    ("slogger2", "BLOCK", 1), ("PCI Services", "BLOCK", 1), ("fsevmgr", "BLOCK", 1)])
def test_an_absent_manager_gets_the_policy_its_table_row_says(tmp_path, absent, word, code):
    rc, out = _bringup(tmp_path, [x for x in RMGRS if x != absent], guest=())
    assert rc == code, out
    assert [ln.split()[0] for ln in out.splitlines() if "rmgr '%s'" % absent in ln] == [word], out


@needs_bash
def test_the_guests_sshd_does_not_stand_for_the_hosts(tmp_path):
    rc, out = _bringup(tmp_path, [x for x in RMGRS if x != "sshd"], guest=("sshd",))
    assert rc == 3 and "rmgr 'sshd' did not arm" in out and "rmgr 'sshd' started" not in out, out


def _artefacts(tmp_path):
    d = tmp_path / "out"
    d.mkdir()
    lines = []
    for name in ("ifs.bin", "disk-qemu.vmdk", "disk-qemu"):
        (d / name).write_bytes(name.encode())
        lines.append("%s  %s" % (hashlib.sha256(name.encode()).hexdigest(), name))
    return d, lines


@needs_bash
@pytest.mark.parametrize("keep,code,msg", [
    (3, 0, "PASS"), (0, 1, "lists no artefact"), (None, 1, "lists no artefact"), (2, 1, "UNLISTED artefact: disk-qemu ")])
def test_verify_passes_only_when_every_artefact_was_checked(tmp_path, keep, code, msg):
    d, lines = _artefacts(tmp_path)
    m = tmp_path / "manifest.sha256"
    m.write_text("# a comment\n\n" if keep is None else "".join(ln + "\n" for ln in lines[:keep]), encoding="utf-8", newline="\n")
    rc, out = _sh("artifact-manifest.sh", "verify", d, m)
    assert rc == code and msg in out and ("PKG-GATE: PASS" in out) is (code == 0), out


@needs_bash
def test_verify_takes_the_manifest_gen_writes(tmp_path):
    d, _ = _artefacts(tmp_path)
    rc, text = _sh("artifact-manifest.sh", "gen", d)
    assert rc == 0, text
    m = tmp_path / "manifest.sha256"
    m.write_text(text, encoding="utf-8", newline="\n")
    rc, out = _sh("artifact-manifest.sh", "verify", d, m)
    assert rc == 0 and "3 artefact(s) verified" in out, out


def _launcher(tmp_path, port):
    """The launcher, copied beside stand-in images, with Python in QEMU's place: given QEMU's arguments it exits at once."""
    d = tmp_path / "scripts" / "qhv"
    d.mkdir(parents=True)
    img = tmp_path / "qhv" / "host" / "output"
    img.mkdir(parents=True)
    for name in ("ifs.bin", "disk-qemu"):
        (img / name).write_bytes(b"x")
    with open(os.path.join(QHV, "launch-qhv-tcg-interactive.ps1"), encoding="utf-8", newline="") as f:
        text = f.read()
    qemu = "C:\\Program Files\\qemu\\qemu-system-aarch64.exe"
    assert text.count(qemu) == 1
    (d / "launch.ps1").write_text(text.replace(qemu, sys.executable), encoding="utf-8", newline="")
    r = subprocess.run([POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(d / "launch.ps1"), "-Port", str(port),
                        "-CaptureSeconds", "1"], capture_output=True, text=True, errors="replace", timeout=120)
    return r.returncode, " ".join((r.stdout + r.stderr).split())


@pytest.mark.skipif(POWERSHELL is None, reason="needs PowerShell")
def test_the_launcher_refuses_a_port_something_already_listens_on(tmp_path):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen(1)
        rc, out = _launcher(tmp_path, s.getsockname()[1])
    assert rc != 0 and "already has a listener" in out and "Booting" not in out, out


@pytest.mark.skipif(POWERSHELL is None, reason="needs PowerShell")
def test_the_launcher_says_when_its_own_qemu_ended(tmp_path):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    rc, out = _launcher(tmp_path, port)
    assert rc != 0 and "qemu exited with code" in out and "exited with code before" not in out, out
